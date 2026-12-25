# -*- coding: utf-8 -*-
"""Stock Pilot v1.7.0 增量复审 D01–D30 全量回归测试（零联网、临时 SQLite、受控替身）。"""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from backend import decision_tree as tree
from backend.autotrade import AutoTradeEngine
from backend.backtest import run_portfolio_backtest
from backend.broker import PaperBroker, QMTBridgeBroker
from backend.db import Database
from backend.market import fetch_klines, fetch_suspension_list, is_executable_quote, is_stale_quote
from backend.server import make_handler


A = "600036"
B = "600000"


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _day_offset(days: int) -> str:
    return (datetime.now().date() + timedelta(days=days)).strftime("%Y-%m-%d")


def _make_bars(
    closes: list[float],
    opens: list[float] | None = None,
    volumes: list[float] | None = None,
    start_date: str = "2026-10-01",
):
    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    bars = []
    for i, c in enumerate(closes):
        o = float(opens[i]) if opens is not None else float(c)
        v = float(volumes[i]) if volumes is not None else 100000.0
        bars.append(
            {
                "time": (d0 + timedelta(days=i)).strftime("%Y-%m-%d"),
                "open": o,
                "high": max(o, float(c)),
                "low": min(o, float(c)),
                "close": float(c),
                "volume": v,
                "amount": v * float(c),
                "pct": 0.0 if i == 0 else round((float(c) - float(closes[i - 1])) / float(closes[i - 1]) * 100.0, 2),
            }
        )
    return bars


def _fresh_ana(code=A, name=None, price=10.0, action="BUY", stale=False, bar_date: str | None = None, pm=None):
    d = bar_date or _today()
    dec = {
        "last_price": float(price),
        "last_date": d,
        "last_pct": 0.5,
        "pct_5d": 1.0,
        "bias20": 0.5,
        "vol_ratio": 1.2,
        "action": action,
        "badge": "🟢 建议买入" if action == "BUY" else "🟡 观望",
        "headline": "测试信号",
        "plan": {"stop_loss": round(float(price) * 0.97, 2), "target_price": round(float(price) * 1.02, 2)},
    }
    if pm is not None:
        dec["position_metrics"] = pm
    return {
        "code": code,
        "name": name or f"测试{code}",
        "is_etf": False,
        "source": "eastmoney(旧缓存)" if stale else "eastmoney",
        "is_stale": stale,
        "quote_quality": "stale" if stale else "fresh",
        "last_bar_date": d,
        "bars": [{"time": d, "open": float(price), "high": float(price), "low": float(price), "close": float(price), "volume": 1000, "pct": 0.5}],
        "decision": dec,
    }


def _invoke_handler_post(ctx, path: str, body: dict):
    handler_cls = make_handler(ctx, Path("/tmp"))
    h = handler_cls.__new__(handler_cls)
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    h.path = path
    h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json"}
    h.rfile = io.BytesIO(raw)
    sent: dict = {}

    def _send_json(obj, status=200):
        sent["status"] = status
        sent["json"] = obj

    h._send_json = _send_json
    h.do_POST()
    return sent


class V17Review(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "test_v17.db"
        self.db = Database(self.db_path)
        self.addCleanup(self.db.close)
        self.paper = PaperBroker(self.db)
        # 新账户没有预存现金。本组模拟委托回放显式建立独立测试本金。
        self.db.adjust_real_account("set", deposited_capital=10000, cash=10000)
        self.qmt = Mock()
        self.ctx = SimpleNamespace(db=self.db, paper=self.paper, qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()

    def _setup_qmt_watchlist(self, codes=(A,), max_daily=2):
        self.db.save_risk_config(
            dict(
                broker_mode="qmt",
                qmt_bridge_url="https://mock.invalid",
                auto_strategy="watchlist",
                auto_max_daily_buys=max_daily,
                usable_budget=100000,
            )
        )
        self.db._conn.execute("DELETE FROM watchlist")
        for c in codes:
            self.db.add_watchlist(c, f"测试{c}", False, "")

    def _seed_unlocked_paper_pos(self, code=A, qty=100, cost=10.0, stop_loss=9.7):
        res = self.paper.place_order(
            code=code,
            name=f"测试{code}",
            is_etf=False,
            side="BUY",
            qty=qty,
            price=cost,
            stop_loss=stop_loss,
            strategy_action="BUY",
            source="manual",
        )
        self.assertTrue(res["ok"], f"seed buy failed: {res}")
        self.db.unlock_all_positions()
        # 重置冷却时间以免影响随后测试止损/止盈卖出
        self.db.save_risk_config({"duplicate_cooldown_sec": 0})

    def test_D01_clean_reopen(self):
        self._setup_qmt_watchlist([A])
        calls = []
        self.qmt.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": True, "status": "submitted", "detail": {"order_id": 101}})
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.db.close()
        self.db = Database(self.db_path)
        self.paper = PaperBroker(self.db)
        self.ctx = SimpleNamespace(db=self.db, paper=self.paper, qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(calls, [A])

    def test_D02_reset_paper_does_not_reset_qmt(self):
        self._setup_qmt_watchlist([A])
        calls = []
        self.qmt.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": True, "status": "submitted", "detail": {"order_id": 101}})
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.db.reset_paper_account(5000.0)
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(calls, [A])

    def test_D03_lost_persistence(self):
        self._setup_qmt_watchlist([A])
        calls = []
        self.qmt.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": True, "status": "submitted", "detail": {"order_id": 101}})
        with patch.object(self.db, "upsert_order_intent", side_effect=OSError("disk I/O error")):
            self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.db.close()
        self.db = Database(self.db_path)
        self.ctx = SimpleNamespace(db=self.db, paper=PaperBroker(self.db), qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(calls, [A])

    def test_D04_claim_then_delete(self):
        oid = self.db.add_condition_order(
            {"code": A, "name": f"测试{A}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100}
        )
        removed: list[bool] = []
        orig_place = self.paper.place_order

        def _place_with_delete(**kw):
            removed.append(self.db.delete_condition_order(oid))
            return orig_place(**kw)

        with patch.object(self.paper, "place_order", side_effect=_place_with_delete):
            self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertFalse(any(removed) and bool(self.db.list_orders()))

    def test_D05_two_claimants(self):
        oid = self.db.add_condition_order(
            {"code": A, "name": f"测试{A}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100}
        )
        db2 = Database(self.db_path)
        self.addCleanup(db2.close)
        c1 = self.db.claim_condition_order(oid, expected_mode="paper", expected_session_id=1)
        c2 = db2.claim_condition_order(oid, expected_mode="paper", expected_session_id=1)
        self.assertIsNotNone(c1)
        self.assertIsNone(c2)

    def test_D06_partial_consumes_daily_slot(self):
        self._setup_qmt_watchlist([A, B], max_daily=1)
        calls = []
        self.qmt.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": True, "status": "partial", "filled_qty": 100, "detail": {"order_id": 201}})
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(len(calls), 1)

    def test_D07_unknown_condition_reserves_slot(self):
        self.db.save_risk_config(dict(broker_mode="qmt", qmt_bridge_url="https://mock.invalid", auto_max_daily_buys=1))
        self.db.add_condition_order({"code": A, "name": f"测试{A}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100})
        self.db.add_condition_order({"code": B, "name": f"测试{B}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100})
        calls = []
        self.qmt.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": False, "status": "uncertain", "uncertain": True, "error": "timed out"})
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(calls, [A])

    def test_D08_sell_reset_reopened_position(self):
        self._seed_unlocked_paper_pos(A, 100, 12.0, stop_loss=11.0)
        self.db.save_risk_config(dict(auto_strategy="watchlist"))
        self.db._conn.execute("DELETE FROM watchlist")

        def _analyze_with_reset(code):
            self.db.reset_paper_account(100000.0)
            self.paper.place_order(code=A, name=f"测试{A}", is_etf=False, side="BUY", qty=100, price=9.0, strategy_action="BUY")
            self.db.unlock_all_positions()
            pm = {"avail_qty": 100, "hit_stop": True, "stop_loss": 11.0, "net_pnl": -200.0, "net_pnl_pct": -16.7}
            return _fresh_ana(code, price=10.0, action="SELL", pm=pm)

        self.engine.run_tick(include_strategy=True, analyze_fn=_analyze_with_reset)
        self.assertFalse(any(o["side"] == "SELL" for o in self.db.list_orders()))

    def test_D09_write_peak_after_reset(self):
        self._seed_unlocked_paper_pos(A, 100, 9.0, stop_loss=8.5)
        self.db.save_risk_config(dict(auto_strategy="watchlist"))
        self.db._conn.execute("DELETE FROM watchlist")

        def _analyze_and_reset(code):
            self.db.reset_paper_account(100000.0)
            pm = {"avail_qty": 100, "hit_stop": False, "stop_loss": 8.5, "net_pnl": 90.0, "net_pnl_pct": 10.0, "suggest_raise_be": False}
            return _fresh_ana(code, price=10.0, action="HOLD", pm=pm)

        self.engine.run_tick(include_strategy=True, analyze_fn=_analyze_and_reset)
        self.assertIsNone(self.db.get_position(A))

    def test_D10_watchlist_failure_coverage(self):
        self.db.save_risk_config(dict(auto_strategy="watchlist"))
        self.db._conn.execute("DELETE FROM watchlist")
        self.db.add_watchlist(A, f"测试{A}", False, "")
        self.db.add_watchlist(B, f"测试{B}", False, "")

        def _boom(_c):
            raise TimeoutError("network timeout")

        self.engine.run_tick(include_strategy=True, analyze_fn=_boom)
        last = self.db.get_last_autotrade_run()
        self.assertEqual((last["planned_count"], last["error_count"], last["status"]), (2, 2, "partial"))

    def test_D11_previous_close_not_executable(self):
        self.db.add_condition_order({"code": A, "name": f"测试{A}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100})
        yest = _day_offset(-1)
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=10.0, bar_date=yest))
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_D12_future_market_date(self):
        self.db.add_condition_order({"code": A, "name": f"测试{A}", "order_type": "BUY_LIMIT", "side": "BUY", "trigger_price": 10.0, "qty": 100})
        tmr = _day_offset(1)
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=10.0, bar_date=tmr))
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_D13_stale_primary_fallback(self):
        old_d = _day_offset(-40)
        new_d = _today()
        em_stale = {"code": A, "name": f"测试{A}", "is_etf": False, "decimal": 2, "period": "1d", "bars": _make_bars([10.0], start_date=old_d), "source": "eastmoney", "fetched_at": new_d}
        tx_fresh = {"code": A, "name": f"测试{A}", "is_etf": False, "decimal": 2, "period": "1d", "bars": _make_bars([10.5], start_date=new_d), "source": "tencent", "fetched_at": new_d}
        # 盘中只有日期的日线不能视作实时行情。固定报价和核验时间，保留过期主源。
        tx_fresh["market_time"] = new_d + " 10:00:00"
        tx_mock = Mock(return_value=tx_fresh)
        with patch("backend.market.now_cn", return_value=datetime.fromisoformat(tx_fresh["market_time"])), \
                patch("backend.market._fetch_eastmoney_klines", return_value=em_stale), \
                patch("backend.market._fetch_tencent_daily_klines", tx_mock):
            res = fetch_klines(self.db, A, period="1d", limit=10, force_refresh=True)
        self.assertEqual((res["source"], tx_mock.call_count, res["is_stale"]), ("tencent", 1, False))

    def test_D14_suspension_business_error(self):
        err_payload = {"success": False, "code": 9501, "message": "filter参数必须包含DATETIME", "result": None}
        with patch("backend.market._http_get_json", return_value=err_payload):
            r = fetch_suspension_list(self.db, trade_date=_today())
        self.assertFalse(r["ok"])
        self.assertIsNone(self.db.get_kline_cache(f"susp_list:v2:{_today()}"))

    def test_D15_suspension_next_page(self):
        today = _today()
        p1 = {
            "success": True,
            "code": 0,
            "result": {
                "pages": 2,
                "data": [{"SECURITY_CODE": f"600{i:03d}", "SECURITY_NAME_ABBR": f"停{i}", "SUSPEND_START_DATE": today, "SUSPEND_END_TIME": ""} for i in range(1, 3)],
            },
        }
        p2 = {
            "success": True,
            "code": 0,
            "result": {
                "pages": 2,
                "data": [{"SECURITY_CODE": "600200", "SECURITY_NAME_ABBR": "第二页停牌", "SUSPEND_START_DATE": today, "SUSPEND_END_TIME": ""}],
            },
        }
        with patch("backend.market._http_get_json", side_effect=[p1, p2]):
            r = fetch_suspension_list(self.db, trade_date=today)
        self.assertTrue(r["ok"])
        self.assertIn("600200", r["codes"])

    def test_D16_announcement_business_error(self):
        self.ctx.analyze_symbol = lambda c, period="1d", force_refresh=False: _fresh_ana(c, name="平安测试", price=10.0, action="BUY")
        self.db.adjust_real_account("set", deposited_capital=10000.0, cash=10000.0)
        channels = [{"id": "news_7x24", "name": "快讯", "ok": True, "items": []}]
        branches = [{"sector": "银行", "resonance_count": 2, "channel_ids": ["news_7x24", "social_hottrend"], "candidate_codes": [{"code": A, "name": "平安测试", "is_etf": False}]}]
        bad_ann = {"success": False, "code": 500, "message": "server busy", "data": None}
        with (
            patch("backend.decision_tree._collect_5_channels", return_value=(channels, [], {"mode": "normal", "label": "正常", "max_pos_pct": 80}, [])),
            patch("backend.decision_tree.aggregate_tree_branches", return_value=branches),
            patch("backend.datasources._get_json", return_value=bad_ann),
            patch("backend.decision_tree.fetch_tushare_basic", return_value=None),
            patch("backend.decision_tree.fetch_eastmoney_longhubang", return_value=[]),
        ):
            out = tree.build_decision_tree(self.ctx, force_refresh=True)
        row = out["analyzed"][0]
        risk_f = [f for f in row["filters"] if f["key"] == "risk"][0]
        self.assertNotEqual(risk_f["status"], "pass")
        self.assertNotEqual(row["leaf_bucket"], "actionable")

    def test_D17_entry_day_close_stop(self):
        # 60 根平盘预热，第 60 根收涨触发买点 -> 第 61 根开盘 10 买入、收盘 9.5 跌破 -3% 止损 -> 第 62 根开盘 9.6 卖出
        closes = [10.0] * 60 + [10.1, 9.5, 9.6, 10.0, 10.0]
        opens = [10.0] * 60 + [10.0, 10.0, 9.6, 10.0, 10.0]
        bars = _make_bars(closes, opens=opens, start_date="2026-10-01")
        r = run_portfolio_backtest({A: {"name": "测试", "is_etf": False, "bars": bars}}, initial_cash=10000.0, style="short", max_pos_pct=0.5, warmup_bars=60)
        self.assertEqual([t["exit_date"] for t in r["trades"]], [bars[62]["time"]])

    def test_D18_no_volume_entry(self):
        closes = [10.0] * 60 + [10.1, 10.2, 10.3]
        opens = [10.0] * 60 + [10.0, 10.1, 10.2]
        vols = [100000.0] * 61 + [0.0, 100000.0]
        bars = _make_bars(closes, opens=opens, volumes=vols, start_date="2026-10-01")
        r = run_portfolio_backtest({A: {"name": "测试", "is_etf": False, "bars": bars}}, initial_cash=10000.0, style="short", max_pos_pct=0.5, warmup_bars=60)
        self.assertEqual(r["equity_curve"][1]["position_count"], 0)
        self.assertGreaterEqual(r["rejection_counts"]["zero_volume"], 1)

    def test_D19_fresh_veto_without_age_mask(self):
        from backend.recommender import _score_candidate
        ana = _fresh_ana(A, name="ST危险", price=10.0, action="BUY")
        ana["bars"] = _make_bars([9.5 + i * 0.01 for i in range(65)], start_date=_day_offset(-64))
        ana["last_bar_date"] = _today()
        ana["indicators"] = {
            "ma5": [10.0], "ma20": [10.0], "ma60": [10.0], "bias20": [0.0],
            "macd": {"dif": [0.02], "dea": [0.01], "hist": [0.02]},
        }
        scored = _score_candidate(ana, "ashare_steady", None, {"bucket": "银行"}, {"mode": "normal", "max_pos_pct": 80})
        self.assertEqual(scored["action"], "FORBID")

    def test_D20_adapter_and_paper_reset(self):
        self._setup_qmt_watchlist([A])
        self.qmt = QMTBridgeBroker(self.db)
        self.ctx.qmt = self.qmt
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()
        sent = []

        class _Resp:
            def __init__(self, oid):
                self._b = json.dumps({"ok": True, "dry_run": False, "order_id": oid, "filled_qty": 0}).encode("utf-8")

            def read(self):
                return self._b

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_open(req, timeout=8):
            body = json.loads(req.data.decode("utf-8"))
            sent.append((body["code"], body["qty"]))
            return _Resp(str(100 + len(sent)))

        with patch("urllib.request.urlopen", side_effect=_fake_open):
            self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
            self.db.reset_paper_account(5000.0)
            self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(len(sent), 1)

    def test_D21_explicit_bridge_refusal(self):
        self._setup_qmt_watchlist([A])
        self.qmt = QMTBridgeBroker(self.db)
        self.ctx.qmt = self.qmt
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()
        err_body = json.dumps({"ok": False, "error": "桥接二次风控拦截：单笔金额超限"}, ensure_ascii=False).encode("utf-8")
        http_err = urllib.error.HTTPError("https://mock.invalid/order", 403, "Forbidden", {}, io.BytesIO(err_body))
        with patch("urllib.request.urlopen", side_effect=http_err):
            r = self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual([a["event"] for a in r["actions"]], ["BLOCKED"])
        intents = self.db.list_order_intents(limit=5)
        self.assertEqual(intents[0]["status"], "rejected")

    def test_D22_explicit_stale_not_actionable(self):
        self.ctx.analyze_symbol = lambda c, period="1d", force_refresh=False: _fresh_ana(c, price=10.0, action="BUY", stale=True)
        self.db.adjust_real_account("set", deposited_capital=10000.0, cash=10000.0)
        channels = [{"id": "news_7x24", "name": "快讯", "ok": True, "items": []}]
        branches = [{"sector": "银行", "resonance_count": 2, "channel_ids": ["news_7x24", "social_hottrend"], "candidate_codes": [{"code": A, "name": "测试", "is_etf": False}]}]
        with (
            patch("backend.decision_tree._collect_5_channels", return_value=(channels, [], {"mode": "normal", "label": "正常", "max_pos_pct": 80}, [])),
            patch("backend.decision_tree.aggregate_tree_branches", return_value=branches),
            patch("backend.decision_tree.fetch_eastmoney_announcements", return_value=[]),
            patch("backend.decision_tree.fetch_tushare_basic", return_value=None),
            patch("backend.decision_tree.fetch_eastmoney_longhubang", return_value=[]),
        ):
            out = tree.build_decision_tree(self.ctx, force_refresh=True)
        row = out["analyzed"][0]
        self.assertNotEqual(row["leaf_bucket"], "actionable")
        self.assertEqual(row["suggested_qty"], 0)

    def test_D23_price_unavailable(self):
        def _boom(*_a, **_kw):
            raise TimeoutError("quote timeout")

        self.ctx.analyze_symbol = _boom
        self.db.adjust_real_account("set", deposited_capital=10000.0, cash=10000.0)
        channels = [{"id": "news_7x24", "name": "快讯", "ok": True, "items": []}]
        branches = [{"sector": "银行", "resonance_count": 1, "channel_ids": ["news_7x24"], "candidate_codes": [{"code": A, "name": "测试", "is_etf": False}]}]
        with (
            patch("backend.decision_tree._collect_5_channels", return_value=(channels, [], {"mode": "normal", "label": "正常", "max_pos_pct": 80}, [])),
            patch("backend.decision_tree.aggregate_tree_branches", return_value=branches),
        ):
            out = tree.build_decision_tree(self.ctx, force_refresh=True)
        row = out["analyzed"][0]
        self.assertEqual(row["suggested_qty"], 0)
        self.assertEqual(row["leaf_bucket"], "watch")

    def test_D24_interleaved_engines(self):
        self._setup_qmt_watchlist([A])
        db2 = Database(self.db_path)
        self.addCleanup(db2.close)
        qmt2 = Mock()
        ctx2 = SimpleNamespace(db=db2, paper=PaperBroker(db2), qmt=qmt2)
        eng2 = AutoTradeEngine(ctx2)
        eng2._notify = Mock()
        calls = []

        def _place_interleaved(**kw):
            calls.append(kw["code"])
            if len(calls) == 1:
                eng2.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
            return {"ok": True, "status": "submitted", "detail": {"order_id": len(calls)}}

        self.qmt.place_order.side_effect = _place_interleaved
        qmt2.place_order.side_effect = lambda **kw: (calls.append(kw["code"]) or {"ok": True, "status": "submitted", "detail": {"order_id": 999}})
        self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: _fresh_ana(c, price=10.0))
        self.assertEqual(calls, [A])

    def test_D25_transport_fallback(self):
        tx_fresh = {"code": A, "name": f"测试{A}", "is_etf": False, "decimal": 2, "period": "1d", "bars": _make_bars([10.5], start_date=_today()), "source": "tencent", "fetched_at": _today()}
        with patch("backend.market._fetch_eastmoney_klines", side_effect=TimeoutError("timeout")), patch("backend.market._fetch_tencent_daily_klines", return_value=tx_fresh):
            res = fetch_klines(self.db, A, period="1d", limit=10, force_refresh=True)
        self.assertEqual(res["source"], "tencent")

    def _run_trailing_creation_case(self, analyze_fn):
        self._seed_unlocked_paper_pos(A, 100, 10.0, stop_loss=9.0)
        self.ctx.analyze_symbol = analyze_fn
        resp = _invoke_handler_post(
            self.ctx,
            "/api/condition-orders",
            {"code": A, "order_type": "TRAIL_PROFIT", "trigger_price": 12.0, "trail_pct": 2.0, "qty": 100},
        )
        self.assertTrue(resp["json"]["ok"])
        oid = resp["json"]["id"]
        init_co = self.db.get_condition_order(oid)
        init_peak = init_co["peak_price"]
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=10.0, action="HOLD"))
        return oid, init_peak

    def test_D26_trailing_timeout_at_creation(self):
        def _timeout(*_a, **_kw):
            raise TimeoutError("quote timeout")

        oid, init_peak = self._run_trailing_creation_case(_timeout)
        self.assertEqual(init_peak, 0.0)
        co = self.db.get_condition_order(oid)
        self.assertEqual(co["peak_price"], 10.0)
        self.assertEqual(co["activated"], 0)
        self.assertIsNotNone(self.db.get_position(A))

    def test_D27_trailing_stale_peak(self):
        oid, init_peak = self._run_trailing_creation_case(lambda c, **_kw: _fresh_ana(c, price=13.0, action="HOLD", stale=True))
        self.assertEqual(init_peak, 0.0)
        co = self.db.get_condition_order(oid)
        self.assertEqual(co["peak_price"], 10.0)
        self.assertEqual(co["activated"], 0)
        self.assertIsNotNone(self.db.get_position(A))

    def test_D28_trailing_below_activation(self):
        self._run_trailing_creation_case(lambda c, **_kw: _fresh_ana(c, price=10.0, action="HOLD"))
        self.assertIsNotNone(self.db.get_position(A))

    def test_D29_trailing_verified_peak(self):
        self._run_trailing_creation_case(lambda c, **_kw: _fresh_ana(c, price=12.5, action="HOLD"))
        self.assertIsNone(self.db.get_position(A))

    def test_trailing_cross_tick_activation_once(self):
        self._seed_unlocked_paper_pos(A, 100, 10.0, stop_loss=9.0)
        self.ctx.analyze_symbol = lambda c, **_kw: _fresh_ana(c, price=11.0, action="HOLD")
        resp = _invoke_handler_post(
            self.ctx,
            "/api/condition-orders",
            {"code": A, "order_type": "TRAIL_PROFIT", "trigger_price": 12.0, "trail_pct": 2.0, "qty": 100},
        )
        oid = resp["json"]["id"]
        # 第1轮仍低于 12 -> 不激活不卖
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=11.5, action="HOLD"))
        self.assertIsNotNone(self.db.get_position(A))
        self.assertEqual(self.db.get_condition_order(oid)["activated"], 0)
        # 第2轮突破 12.5 -> 激活并记录峰值
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=12.5, action="HOLD"))
        co = self.db.get_condition_order(oid)
        self.assertEqual(co["activated"], 1)
        self.assertEqual(co["peak_price"], 12.5)
        self.assertIsNotNone(self.db.get_position(A))
        # 第3轮回落至 12.0（-4% >= 2%）-> 卖出且只卖一次
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=12.0, action="HOLD"))
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=11.0, action="HOLD"))
        self.assertIsNone(self.db.get_position(A))
        self.assertEqual(len([o for o in self.db.list_orders() if o["side"] == "SELL"]), 1)

    def test_D30_ths_previous_day_chain(self):
        self._seed_unlocked_paper_pos(A, 100, 10.0, stop_loss=9.8)
        self.db.add_condition_order({"code": A, "name": f"测试{A}", "order_type": "STOP_LOSS", "side": "SELL", "trigger_price": 9.8, "qty": 100})
        yest = _day_offset(-1)
        ths_yest = {"code": A, "name": f"测试{A}", "is_etf": False, "decimal": 2, "period": "1d", "adjust": "none", "volume_unit": "share", "bars": _make_bars([9.5], start_date=yest), "source": "ths", "fetched_at": _today()}
        with (
            patch("backend.market._fetch_eastmoney_klines", side_effect=TimeoutError("em timeout")),
            patch("backend.market._fetch_tencent_daily_klines", side_effect=TimeoutError("tx timeout")),
            patch("backend.market._fetch_ths_daily_klines", return_value=ths_yest),
        ):
            kdata = fetch_klines(self.db, A, period="1d", limit=10, force_refresh=True)
            ok_exec, _ = is_executable_quote(kdata)
            self.assertFalse(ok_exec)
            self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: _fresh_ana(c, price=9.5, bar_date=yest))
        self.assertIsNotNone(self.db.get_position(A))

    def test_legacy_trailing_migration_notice(self):
        # 模拟旧库缺少 activated / activated_at / peak_at 列且存在可疑活动回落单
        legacy_path = Path(self._tmp.name) / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.execute(
            """
            CREATE TABLE condition_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', is_etf INTEGER NOT NULL DEFAULT 0,
                order_type TEXT NOT NULL, side TEXT NOT NULL,
                trigger_price REAL NOT NULL DEFAULT 0, trail_pct REAL NOT NULL DEFAULT 0,
                peak_price REAL NOT NULL DEFAULT 0, qty INTEGER NOT NULL DEFAULT 100,
                stop_loss REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
                note TEXT NOT NULL DEFAULT '', last_price REAL NOT NULL DEFAULT 0,
                triggered_at TEXT NOT NULL DEFAULT '', result_msg TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'manual', broker_mode TEXT NOT NULL DEFAULT 'paper',
                session_id INTEGER NOT NULL DEFAULT 1, pending_external_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO condition_orders(code, name, order_type, side, trigger_price, trail_pct, peak_price, status, created_at, updated_at) "
            "VALUES ('600036', '招商银行', 'TRAIL_PROFIT', 'SELL', 12.0, 2.0, 12.0, 'active', '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
        )
        conn.commit()
        conn.close()
        migrated = Database(legacy_path)
        self.addCleanup(migrated.close)
        co = migrated.get_condition_order(1)
        self.assertEqual(co["status"], "needs_review")
        self.assertIn("缺少峰值实测时间", co["result_msg"])
        self.assertEqual(co["activated"], 0)
