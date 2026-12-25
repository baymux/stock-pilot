# -*- coding: utf-8 -*-
"""Stock Pilot v1.6 复审 C01–C19 专项回归测试 + v1.7 多源行情解析单测。
全部使用内存 SQLite 与可控替身，零联网、不触碰真实账户。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import decision_tree as tree
from backend.autotrade import AutoTradeEngine
from backend.backtest import run_portfolio_backtest
from backend.broker import PaperBroker
from backend.db import Database
from backend.datasources import fetch_eastmoney_announcements
from backend.intel_eval import _calc_lag_minutes, evaluate_signal_outcomes, record_signal_audit
from backend.market import _fetch_tencent_daily_klines, is_stale_quote
from backend.recommender import _score_candidate


def _make_bars(closes: list[float], opens: list[float] | None = None, start_date: str = "2026-01-01"):
    from datetime import timedelta

    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    bars = []
    for i, c in enumerate(closes):
        o = float(opens[i]) if opens else float(c)
        bars.append(
            {
                "time": (d0 + timedelta(days=i)).strftime("%Y-%m-%d"),
                "open": o,
                "high": max(o, float(c)),
                "low": min(o, float(c)),
                "close": float(c),
                "volume": 100000,
                "amount": 100000 * float(c),
                "pct": 0.0 if i == 0 else round((float(c) - float(closes[i - 1])) / float(closes[i - 1]) * 100.0, 2),
            }
        )
    return bars


class V16Review(TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.paper = PaperBroker(self.db)
        # 新账户没有预存现金。本组模拟委托回放显式建立独立测试本金。
        self.db.adjust_real_account("set", deposited_capital=10000, cash=10000)
        self.qmt = Mock()
        self.ctx = SimpleNamespace(db=self.db, paper=self.paper, qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()

    def _fresh_ana(self, code="600036", name="测试", price=10.0, action="BUY", stale=False, last_date: str | None = None):
        ld = last_date or datetime.now().strftime("%Y-%m-%d")
        bars = _make_bars([price] * 30, start_date=ld) if last_date else [{"time": ld, "open": price, "high": price, "low": price, "close": price, "volume": 1000, "pct": 0.5}]
        return {
            "code": code,
            "name": name,
            "is_etf": False,
            "source": "eastmoney(旧缓存)" if stale else "eastmoney",
            "is_stale": stale,
            "quote_quality": "stale" if stale else "fresh",
            "last_bar_date": bars[-1]["time"],
            "bars": bars,
            "indicators": {
                "ma5": [price],
                "ma20": [price],
                "ma60": [price],
                "bias20": [0.0],
                "macd": {"dif": [0.02], "dea": [0.01], "hist": [0.02]},
            },
            "decision": {
                "last_price": price,
                "last_date": bars[-1]["time"],
                "last_pct": 0.5,
                "pct_5d": 1.0,
                "bias20": 0.5,
                "vol_ratio": 1.2,
                "action": action,
                "badge": "🟢 建议买入" if action == "BUY" else "🟡 观望",
                "headline": "测试信号",
                "plan": {"stop_loss": round(price * 0.97, 2)},
                "vcp": {},
            },
        }

    def repeat_signal(self, response):
        self.db.save_risk_config(dict(broker_mode="qmt", qmt_bridge_url="https://mock.invalid", auto_strategy="watchlist"))
        self.qmt.place_order.return_value = response
        with patch.object(self.db, "list_watchlist", return_value=[{"code": "600036", "name": "招商银行", "is_etf": 0}]):
            self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: self._fresh_ana(c, "招商银行", 10.0, "BUY"))
            self.engine.run_tick(include_strategy=True, analyze_fn=lambda c: self._fresh_ana(c, "招商银行", 10.0, "BUY"))
        self.assertEqual(self.qmt.place_order.call_count, 1)

    def test_C01_strategy_unknown(self):
        self.repeat_signal(dict(ok=False, uncertain=True, error="timed out"))

    def test_C02_strategy_submitted(self):
        self.repeat_signal(dict(ok=True, status="submitted", detail=dict(order_id=42)))

    def screen_case(self, stale=False, veto=False):
        self.db.save_risk_config(dict(auto_strategy="ashare_steady", usable_budget=100000, max_single_pos_pct=0.2))
        name = "ST测试" if veto else "测试"
        ana = self._fresh_ana("600036", name, 10.0, "BUY", stale=stale)
        ana["bars"] = _make_bars([9.5 + i * 0.02 for i in range(65)], start_date="2026-10-01")
        ana["last_bar_date"] = datetime.now().strftime("%Y-%m-%d")
        ana["bars"][-1]["time"] = ana["last_bar_date"]
        scored = _score_candidate(ana, "ashare_steady", None, {"bucket": "银行"}, {"mode": "normal", "max_pos_pct": 80})
        if stale:
            self.assertTrue(scored["is_stale"])
        if veto:
            self.assertTrue(scored["hard_veto"])
            self.assertEqual(scored["action"], "FORBID")
        with patch("backend.autotrade.screen_recommendations", return_value={"items": [scored]}):
            self.engine.run_tick(include_strategy=True)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_C03_screener_stale(self):
        self.screen_case(stale=True)

    def test_C04_screener_veto(self):
        self.screen_case(veto=True)

    def test_C05_real_adapter_timeout(self):
        stock = dict(code="600036", name="测试标的", is_etf=False)
        self.ctx.analyze_symbol = Mock(return_value=self._fresh_ana("600036", "测试标的", 10.0, "BUY"))
        with (
            patch.object(tree, "_collect_5_channels", return_value=([], [], {"max_pos_pct": 40}, [stock])),
            patch("backend.datasources._get_json", side_effect=TimeoutError("http timeout")),
            patch.object(tree, "fetch_tushare_basic", return_value={"risk_flag": False}),
        ):
            res = tree.build_decision_tree(self.ctx, force_refresh=True)
            row = res["analyzed"][0]
            self.assertNotEqual(row["leaf_bucket"], "actionable")
            self.assertEqual(res["funnel"]["final_actionable"], 0)

    def test_C06_scan_coverage(self):
        self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5))

        def _boom(code):
            raise TimeoutError("quote down")

        self.engine.run_tick(include_strategy=False, analyze_fn=_boom)
        last = self.db.get_last_autotrade_run()
        self.assertEqual((last["planned_count"], last["error_count"], last["status"]), (1, 1, "partial"))

    def test_C07_stale_peak(self):
        from backend.server import AppContext

        self.paper.place_order(code="600036", name="测试", is_etf=False, side="BUY", qty=100, price=9.0)
        self.assertEqual(self.db.get_position("600036")["peak_price"], 9.0)
        stale_mkt = {
            "code": "600036",
            "name": "测试",
            "is_etf": False,
            "decimal": 2,
            "period": "1d",
            "source": "eastmoney(旧缓存)",
            "is_stale": True,
            "quote_quality": "stale",
            "fetched_at": "2026-12-23 10:00:00",
            "bars": _make_bars([9.0] * 25 + [10.0], start_date="2026-11-25"),
        }
        app = object.__new__(AppContext)
        app.db = self.db
        with patch("backend.server.fetch_klines", return_value=stale_mkt):
            app.analyze_symbol("600036", period="1d")
        self.assertEqual(self.db.get_position("600036")["peak_price"], 9.0)

    def test_C08_inflight_reset(self):
        self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5))

        def _fetch_then_reset(code):
            self.db.reset_paper_account(5000)
            return self._fresh_ana(code, "测试", 10.0, "BUY")

        self.engine.run_tick(include_strategy=False, analyze_fn=_fetch_then_reset)
        self.assertEqual(len(self.db.list_orders()), 0)
        self.assertEqual(self.db.get_account()["cash"], 5000.0)

    def test_C09_no_trade_drawdown(self):
        bars = _make_bars([10.0] * 70, start_date="2026-01-01")
        r = run_portfolio_backtest({"600036": {"name": "平盘", "is_etf": False, "bars": bars}}, initial_cash=10000.0, warmup_bars=64)
        self.assertEqual(r["max_drawdown_days"], 0)

    def test_C10_signal_exit(self):
        # 收盘上涨触发止盈，但下一根开盘低开到 9.70 -> 必须按次日开盘成交，不得按当日收盘偷看卖出
        closes = [10.0] * 61 + [10.0, 10.40, 9.70, 9.70, 9.70]
        opens = [10.0] * 61 + [10.0, 10.00, 9.70, 9.70, 9.70]
        bars = _make_bars(closes, opens=opens, start_date="2026-01-01")
        bars[60]["close"] = 10.10
        bars[60]["pct"] = 1.0
        r = run_portfolio_backtest({"600036": {"name": "测试", "is_etf": False, "bars": bars}}, initial_cash=10000.0, style="short", warmup_bars=60)
        self.assertTrue(r["trades"])
        t = r["trades"][0]
        self.assertGreater(t["exit_date"], bars[62]["time"])
        self.assertAlmostEqual(t["exit_price"], 9.70, places=2)

    def test_C11_unclosed_fill_rate(self):
        # 第 60 根收盘产生买入信号，第 61 根（最后一根）开盘买入并持有至期末
        closes = [10.0] * 60 + [10.10, 10.10]
        opens = [10.0] * 60 + [10.00, 10.10]
        bars = _make_bars(closes, opens=opens, start_date="2026-01-01")
        bars[60]["pct"] = 1.0
        r = run_portfolio_backtest({"600036": {"name": "测试", "is_etf": False, "bars": bars}}, initial_cash=10000.0, style="short", warmup_bars=60)
        self.assertEqual(r["fill_rate_pct"], 100.0)
        self.assertEqual(r["open_position_count"], 1)

    def test_C12_signal_outside_window(self):
        record_signal_audit(
            self.db,
            code="600036",
            name="招行",
            is_etf=False,
            signal_date="2025-01-10",
            entry_price=10.0,
            channel_group="tech_only",
            decision_status="actionable",
        )
        bars_2026 = _make_bars([10.0 + i * 0.1 for i in range(30)], start_date="2026-11-01")
        with patch("backend.intel_eval.fetch_klines", return_value={"bars": bars_2026}):
            ev = evaluate_signal_outcomes(self.ctx)
        group = {g["key"]: g for g in ev["by_channel_group"]}["tech_only"]
        self.assertEqual(group["evaluated_5d_count"], 0)

    def test_C13_partial_state(self):
        self.db.save_risk_config(dict(broker_mode="qmt", qmt_bridge_url="https://mock.invalid"))
        co = self.db.add_condition_order(dict(code="510300", name="沪深300ETF", is_etf=True, order_type="BUY_LIMIT", qty=300, trigger_price=4.0))
        self.qmt.place_order.return_value = dict(ok=True, status="submitted", filled_qty=100, detail=dict(order_id=99))
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: {**self._fresh_ana(c, "沪深300ETF", 3.95, "BUY"), "is_etf": True})
        row = self.db.get_condition_order(co)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["filled_qty"], 100)
        self.assertEqual(row["remaining_qty"], 200)

    def test_C14_cancel_during_fetch(self):
        co = self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5))

        def _fetch_then_cancel(code):
            self.db.cancel_condition_order(co)
            return self._fresh_ana(code, "测试", 10.0, "BUY")

        self.engine.run_tick(include_strategy=False, analyze_fn=_fetch_then_cancel)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_C15_old_bar_live_trigger(self):
        self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5))
        old_ana = self._fresh_ana("600036", "测试", 10.0, "BUY", stale=False, last_date="2020-01-02")
        self.assertTrue(is_stale_quote(old_ana))
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: old_ana)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_C16_protection_resize(self):
        self.db.save_risk_config(dict(duplicate_cooldown_sec=0, auto_max_daily_buys=5, max_single_pos_pct=0.5))
        self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5, stop_loss=9.5))
        self.db.add_condition_order(dict(code="600036", name="测试", is_etf=False, order_type="BUY_LIMIT", qty=100, trigger_price=10.5, stop_loss=9.5))
        self.engine.run_tick(include_strategy=False, analyze_fn=lambda c: self._fresh_ana(c, "测试", 10.0, "BUY"))
        qty = self.db.get_position("600036")["qty"]
        stops = [o["qty"] for o in self.db.list_condition_orders(status="active") if o["order_type"] == "STOP_LOSS" and o["code"] == "600036"]
        self.assertEqual(qty, 200)
        self.assertEqual(sum(stops), qty)

    def test_C17_oos_first_day(self):
        closes = [10.0] * 60 + [10.10, 10.10, 10.20, 10.30, 10.40, 10.50]
        opens = [10.0] * 60 + [10.00, 10.10, 10.20, 10.30, 10.40, 10.50]
        bars = _make_bars(closes, opens=opens, start_date="2026-01-01")
        bars[60]["pct"] = 1.0
        r = run_portfolio_backtest({"600036": {"name": "测试", "is_etf": False, "bars": bars}}, initial_cash=10000.0, style="short", oos_ratio=0.4, warmup_bars=60)
        # 样本内末日与样本外末日连续复合收益率应与总收益率一致（误差 ≤ 0.05%）
        is_r = r["in_sample"]["return_pct"] / 100.0
        oos_r = r["out_of_sample"]["return_pct"] / 100.0
        compounded = round(((1.0 + is_r) * (1.0 + oos_r) - 1.0) * 100.0, 2)
        self.assertAlmostEqual(compounded, r["total_return_pct"], delta=0.05)

    def test_C18_lag(self):
        self.assertEqual(_calc_lag_minutes("2026-12-23 10:00:00", "2026-12-23 10:05:00"), 5.0)
        self.assertIsNone(_calc_lag_minutes("", "2026-12-23 10:05:00"))

    def test_C19_budget_cache(self):
        stock = dict(code="600036", name="测试", is_etf=False)
        self.db.adjust_real_account("set", deposited_capital=10000, cash=10000)
        self.ctx.analyze_symbol = Mock(return_value=self._fresh_ana("600036", "测试", 10.0, "BUY"))
        with (
            patch.object(tree, "_collect_5_channels", return_value=([], [], {"max_pos_pct": 40}, [stock])),
            patch.object(tree, "fetch_eastmoney_announcements", return_value=[]),
            patch.object(tree, "fetch_tushare_basic", return_value={"risk_flag": False}),
            patch.object(tree, "fetch_eastmoney_longhubang", return_value=[]),
        ):
            r1 = tree.build_decision_tree(self.ctx, force_refresh=True)
            self.assertEqual(r1["capital"]["real_cash"], 10000.0)
            self.assertEqual(r1["analyzed"][0]["leaf_bucket"], "actionable")
            # 现金清零后普通刷新（命中热缓存），资金与结论必须立刻更新
            self.db.adjust_real_account("set", deposited_capital=10000, cash=0)
            r2 = tree.build_decision_tree(self.ctx, force_refresh=False)
            self.assertEqual(r2["capital"]["real_cash"], 0.0)
            self.assertEqual(r2["analyzed"][0]["suggested_qty"], 0)
            self.assertNotEqual(r2["analyzed"][0]["leaf_bucket"], "actionable")

    def test_v17_tencent_newfqkline_parser_and_no_unadjusted_fallback(self):
        sample_ok = {
            "data": {
                "sh510300": {
                    "qfqday": [
                        ["2026-12-21", "4.074", "4.065", "4.090", "4.063", "11342234", {}, "1.76", "462113.86"],
                        ["2026-12-22", "4.060", "4.032", "4.072", "4.027", "48409245", {}, "7.19", "1955919.19"],
                        ["2026-12-22", "4.060", "4.032", "4.072", "4.027", "48409245", {}, "7.19", "1955919.19"],
                    ],
                    "qt": {"sh510300": ["1", "沪深300ETF华泰柏瑞", "510300"]},
                }
            }
        }
        with patch("backend.market._http_get_json", return_value=sample_ok):
            res = _fetch_tencent_daily_klines("510300", 2)
            self.assertEqual(len(res["bars"]), 2)  # 已去重
            self.assertEqual(res["name"], "沪深300ETF华泰柏瑞")
            self.assertEqual(res["adjust"], "qfq")
            self.assertAlmostEqual(res["bars"][-1]["amount"], 19559191900.0, places=1)  # 万元 -> 元

        sample_bad = {"data": {"sh510300": {"day": [["2026-12-22", "4.0", "4.0", "4.0", "4.0", "100"]]}}}
        with patch("backend.market._http_get_json", return_value=sample_bad):
            with self.assertRaises(RuntimeError):
                _fetch_tencent_daily_klines("510300", 2)
