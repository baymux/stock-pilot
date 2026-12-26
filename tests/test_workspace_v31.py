"""v3.1 的隔离回归。所有报价、时间和凭据均为本地合成数据。"""
import io
import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from backend import autotrade, calendar_cn, credentials, ledger, llm, market, recap, rotation, schedules
from backend import datasources, market_snapshot, rules_engine, server
from backend.broker import PaperBroker
from backend.db import Database
from backend.reconcile import reconcile_paper_account


def sample(n=85):
    bars = []
    day = datetime(2026, 12, 23).date()
    while len(bars) < n:
        if calendar_cn.is_trading_day(day):
            price = round(10 - len(bars) * .01, 2)
            bars.insert(0, dict(time=str(day), open=price, close=price, high=price+.02, low=price-.02,
                                volume=10000, amount=100000, pct=.1))
        day -= timedelta(days=1)
    return bars


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / "isolated.db")
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(db=self.db, paper=PaperBroker(self.db), paper_only=True,
                                   analyze_symbol=Mock(side_effect=self.position))
        self.now = datetime(2026, 12, 23, 10, 20)
        self.db.update_account(self.db.get_account()["cash"], sim_date="2026-12-23")
        self.db.save_risk_config(dict(auto_pilot_enabled=True, auto_strategy="adaptive",
                                      auto_attach_conditions=False, usable_budget=10))
        self.start(patch("socket.socket.connect", side_effect=AssertionError("禁止外连")))
        for module in (calendar_cn, autotrade, market):
            self.start(patch.object(module, "now_cn", side_effect=lambda: self.now))
        self.engine = autotrade.AutoTradeEngine(self.ctx)
        self.fetch = market.fetch_klines
        self.bench = self.start(patch.object(market, "fetch_klines", return_value=dict(
            self.quote(), code="510300", bars=sample())))
        self.clock=dict(version="same-minute-v1",ratio=1.2)
        self.start(patch("backend.tape.verified_clock",return_value=self.clock))
        self.scores = {rotation.STOCK: 80, rotation.ETF: 80}
        self.screen = self.start(patch.object(rotation, "screen_recommendations", side_effect=self.pool))

    def start(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def quote(self):
        return dict(last_bar_date=str(self.now.date()), market_time=self.now.strftime("%Y-%m-%d %H:%M:%S"),
                    last_price=10, last_volume=1000, depth=dict(ask=10,ask_shares=10000,bid=8,bid_shares=10000))

    def pool(self, ctx, style, **kw):
        self.assertTrue(kw["paper_only"])
        self.assertGreater(kw["max_budget"], 10)
        etf = style == rotation.ETF
        item = dict(self.quote(), code="510300" if etf else "600036", is_etf=etf, name=style,
                    score=self.scores[style], action="BUY", stop_loss=9,same_clock=self.clock)
        return dict(items=[item], failed_count=0)

    def position(self, code, **kw):
        pos = self.db.get_position(code)
        pm = dict(avail_qty=pos["qty"] - pos["locked_qty"], hit_stop=True, net_pnl=-100,
                  net_pnl_pct=-10, stop_loss=9)
        return dict(self.quote(), code=code, bars=[dict(volume=100, close=8, time=str(self.now.date()))],
                    decision=dict(last_price=8, action="SELL", position_metrics=pm), last_price=8)

    def test_auto_entry_restart_lock_exit_and_isolation(self):
        real = self.db.get_real_account()
        self.db.set_kline_cache("manual", dict(test=1))
        result = self.engine.scheduled_tick()
        self.assertTrue(self.db.get_position("600036"), result)
        self.assertIsNone(autotrade.AutoTradeEngine(self.ctx).scheduled_tick())
        self.bench.side_effect = RuntimeError("缺价")
        self.now += timedelta(minutes=6)
        second = self.engine.scheduled_tick()
        self.assertTrue(any("锁仓" in a["detail"] for a in second["actions"]), second)
        self.now += timedelta(days=1)
        third = self.engine.scheduled_tick()
        self.assertTrue(any(a["event"] == "SELL" for a in third["actions"]), third)
        self.assertEqual(self.db.list_positions(), [])
        self.assertTrue(reconcile_paper_account(self.db)["ok"])
        self.assertEqual(real, self.db.get_real_account())
        self.assertEqual(self.db.get_kline_cache("manual")[0], dict(test=1))

    def test_same_clock_cannot_use_estimate(self):
        # v3.4.0: 仅严重缩量 (< 0.5) 或修订不一致时拦截，避免 5 日样本缺失/轻缩量死锁全市场
        self.clock["ratio"] = 0.45
        result = self.engine.scheduled_tick()
        self.assertFalse(self.db.list_positions())
        self.assertIn("同刻量", str(result))

    def test_etf_wins(self):
        self.scores[rotation.ETF] = 94
        result = self.engine.scheduled_tick()
        self.assertTrue(self.db.get_position("510300"), result)
        self.assertFalse(self.db.get_position("600036"))

    def test_no_entry_on_missing_or_stale_quotes(self):
        self.screen.side_effect = None
        self.screen.return_value = dict(items=[], failed_count=1, missing=["512660"])
        result = self.engine.scheduled_tick()
        self.assertIn("512660", str(result))
        self.now += timedelta(minutes=20)
        self.assertIn("基准", str(self.engine.scheduled_tick()))
        self.assertFalse(self.db.list_positions())

    def test_pause_stop_closed_and_budget(self):
        for changes in (dict(auto_pilot_enabled=False), dict(auto_pilot_enabled=True, emergency_stop=True),
                        dict(emergency_stop=False, broker_mode="qmt")):
            self.db.save_risk_config(changes)
            self.assertIsNone(self.engine.scheduled_tick())
        self.db.save_risk_config(dict(broker_mode="paper", max_single_order_yuan=500))
        self.now = self.now.replace(hour=15)
        self.assertIsNone(self.engine.scheduled_tick())
        self.now = self.now.replace(hour=10)
        self.assertIn("不足一手", str(self.engine.scheduled_tick()))
        self.assertFalse(self.db.list_positions())

    def test_switch_needs_confirmation_and_defense_takes_priority(self):
        pools = {k:self.pool(self.ctx, k, paper_only=True, max_budget=5000)["items"] for k in self.scores}
        first = rotation.choose("normal", pools)
        next_one = rotation.choose("caution", pools, first)
        self.assertEqual(next_one["selected"], "")
        self.assertEqual(rotation.choose("caution", pools, next_one)["selected"], rotation.ETF)
        self.assertFalse(rotation.choose("defense", pools, first)["selected"])
        self.assertFalse(rotation.choose(None, pools)["selected"])

    def test_timer_claim_and_persistence(self):
        schedules.save(self.db, {"watch_interval_sec": 90})
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(lambda _: schedules.claim(self.db, "watch", self.now), range(16))), 1)
        self.assertFalse(schedules.claim(self.db, "watch", self.now+timedelta(seconds=89)))
        self.assertTrue(schedules.claim(self.db, "watch", self.now+timedelta(seconds=90)))
        with self.assertRaises(ValueError):
            schedules.save(self.db, {"auto_pilot_enabled": True})

    def test_credential_rotation_and_privacy(self):
        data = dict(id="test", alias="测试", api_key="synthetic-A", provider="openai",
                    base_url="https://example.invalid/v1", model="x")
        self.db.upsert_llm_model(data)
        def state():
            statuses = credentials.statuses(self.db)
            self.assertNotIn("synthetic", str(statuses))
            return statuses[0]["state"]
        self.assertEqual(state(), "unknown")
        for status, expect in [(401, "auth"), (403, "permission"), (429, "limited"), (402, "quota"), (0, "network")]:
            error = HTTPError("https://example.invalid", status, "synthetic-A", {}, io.BytesIO()) if status else TimeoutError()
            with patch("urllib.request.urlopen", side_effect=error):
                result = llm.call_llm(self.db, "test", "test", model_id="test")
            self.assertNotIn("synthetic", str(result))
            self.assertEqual(state(), expect)
        raw = json.dumps({"choices":[{"message":{"content":"verified"}}]}).encode()
        with patch("urllib.request.urlopen", return_value=io.BytesIO(raw)):
            self.assertTrue(llm.call_llm(self.db, "test", "test", model_id="test")["ok"])
        self.assertEqual(state(), "ok")
        for key in ("synthetic-B", "synthetic-A"):
            self.db.upsert_llm_model(dict(data, api_key=key))
            self.assertEqual(state(), "unknown")

    def test_confirmed_deviation_recap(self):
        self.db.adjust_real_account("deposit", 10000)
        self.now = datetime(2026, 12, 25, 16)
        p = self.db.save_operation_plan(dict(code="600036", current_price=9, buy_low=8, buy_high=10,
                                             plan_date="2026-12-25", allow_new_buy=False))
        body = dict(deviation=True, confirmed=True, deviation_plan_id=p["id"], note="实际成交",
                    filled_at="2026-12-25 14:30:00", request_id="only-once", code="600036", price=10, qty=100, fee=5)
        with self.assertRaises(ValueError):
            ledger.register(self.ctx, dict(body, confirmed=False), None)
        ledger.register(self.ctx, body, None)
        ledger.register(self.ctx, body, None)
        with patch.object(market, "fetch_tencent_batch_quotes", return_value={}) as fetch:
            report = recap.refresh(self.db)
            self.assertEqual(report["next_day"], "2026-12-28")
            self.assertEqual(report["fees"], 5)
            self.assertEqual(report["unpriced"], 1)
            self.assertEqual(report["rows"][0]["fills"][0]["deviation"], 1)
            fetch.return_value = {"600036":dict(self.quote(), price=10)}
            self.assertEqual(recap.refresh(self.db)["unpriced"], 0)
            self.now += timedelta(days=3)
            self.assertEqual(recap.refresh(self.db)["unpriced"], 1)
            self.assertEqual(len(recap.history(self.db)), 2)

    def test_verified_unadjusted_and_minute_bars(self):
        self.now = self.now.replace(hour=16)
        qt = ["", "样本", "512660", "10", "9.99"] + [""]*25 + ["20261223150000"]
        rows = [[b["time"], b["open"], b["close"], b["high"], b["low"], 100] for b in sample()]
        item = dict(qt={"sh512660":qt}, day=rows)
        with patch.object(market, "_http_get_json", return_value=dict(data={"sh512660":item})):
            self.assertEqual(market._fetch_tencent_daily_klines("512660", 85)["adjust"], "none")
            qt[4] = "8"
            with self.assertRaises(RuntimeError):
                market._fetch_tencent_daily_klines("512660", 85)
            for period in ("30m", "60m"):
                item["m"+period[:2]] = [[r[0].replace("-", "")+"1500", *r[1:]] for r in rows[-20:]]
                self.assertEqual(len(market._fetch_tencent_minutes("512660", period, 20)["bars"]), 20)
                item["m"+period[:2]][-1][2] = 0
                with self.assertRaises(ValueError):
                    market._fetch_tencent_minutes("512660", period, 20)

    def test_same_window_replay(self):
        book = {c:dict(bars=sample(), is_etf=c=="510300", name=c, code=c) for c in ("510300", "600036")}
        with patch.object(rotation, "evaluate_stock", return_value=dict(action="BUY")), patch.object(
            rotation, "_score_candidate", side_effect=lambda a,*_:dict(code=a["code"], action="BUY", hard_veto=False, score=78)
        ):
            report = rotation.replay(book, 20, 20000, self.db.get_risk_config(), ["600036"])
        self.assertEqual(len(report["rows"]), 4)
        for row in report["rows"]:
            self.assertGreater(row["total_fees"], 0)
            self.assertEqual(len(row["equity_curve"]), 20)
            for day in row["equity_curve"]:
                self.assertAlmostEqual(day["cash"]+day["holdings_mv"], day["equity"], places=2)
            self.assertEqual(row["equity_curve"][-1]["equity"], row["final_equity"])
        self.assertEqual(report["rows"][0]["equity_curve"], report["rows"][1]["equity_curve"])
        book["510300"]["bars"].pop()
        with self.assertRaises(ValueError):
            rotation.replay(book, 20, 20000, self.db.get_risk_config())

    def test_ui_presets_run_locally(self):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text(encoding="utf8")
        sample_rules = [
            "收盘站上20日均线，成交量放大，排除行情过期标的",
            "只看ETF，均线多头，不追高，排除行情过期标的",
            "只看A股，价格小于15元，量比大于1.2，乖离率小于4%",
            "得分大于70，5日涨幅小于6%，排除过期",
        ]
        for prompt in sample_rules:
            self.assertTrue(rules_engine.parse_nl_to_rule_draft(prompt)["ok"])
        questions = re.findall('data-q="([^"]+)"', html.split('id="nlPresetChips"')[1].split("</div>")[0])
        self.assertTrue(set(market_snapshot.PRESETS).issubset(set(questions)))
        for question, (scope, *_) in market_snapshot.PRESETS.items():
            row = dict(code="510300" if scope == "etf" else "600036", name="示例", price=2,
                       pct=1, volume=1000, amount=1e8, is_etf=scope == "etf")
            snap = dict(ok=True, rows=[row, dict(row, amount=9999)], meta=dict(source="test", finished_at=""))
            with patch.object(market_snapshot, "fetch_market_snapshot", return_value=snap) as fetch:
                self.assertEqual(market_snapshot.preset_search(self.db, question)["total"], 1)
                fetch.assert_called_once_with(self.db, scope=scope)

    def test_preset_retries_without_mixing_incomplete_rows(self):
        question = next(k for k in market_snapshot.PRESETS if k.startswith("ETF"))
        row = dict(code="510300", name="样本", price=2, pct=1, volume=1000, amount=1e8, is_etf=True)
        failed = dict(ok=False, rows=[row], error="批次缺行")
        complete = dict(ok=True, rows=[dict(row, code="510500")],
                        meta=dict(source="test", finished_at=""))
        with patch.object(market_snapshot.time, "sleep"), patch.object(
                market_snapshot, "fetch_market_snapshot", side_effect=[failed, complete]) as fetch:
            result = market_snapshot.preset_search(self.db, question)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual([x["code"] for x in result["items"]], ["510500"])
            self.assertIn("重试", result["source_label"])
        with patch.object(market_snapshot.time, "sleep"), patch.object(
                market_snapshot, "fetch_market_snapshot", return_value=failed) as fetch:
            result = market_snapshot.preset_search(self.db, question)
            self.assertEqual(fetch.call_count, 2)
            self.assertFalse(result["ok"])
            self.assertEqual(result["items"], [])
            self.assertIn("批次缺行", result["message"])

    def test_health_updates_after_failure_and_key_change(self):
        self.db.save_datasource_config(dict(bocha_api_key="synthetic"))
        with patch.object(datasources, "_test_datasource", side_effect=HTTPError(
                "https://example.invalid", 401, "synthetic", {}, io.BytesIO())):
            result = datasources.test_datasource(self.db, "bocha")
            self.assertNotIn("synthetic", str(result))
            self.assertEqual(credentials.statuses(self.db)[0]["state"], "auth")
        with patch.object(datasources, "_test_datasource", return_value=dict(ok=True)):
            datasources.test_datasource(self.db, "bocha")
            self.assertEqual(credentials.statuses(self.db)[0]["state"], "ok")
        self.db.save_datasource_config(dict(bocha_api_key="new-key"))
        credentials.record(self.db, "bocha", "synthetic", "ok")
        self.assertEqual(credentials.statuses(self.db)[0]["state"], "unknown")

    def test_manual_tick_cannot_bypass_stop_or_hours(self):
        self.db.save_risk_config(dict(auto_pilot_enabled=False))
        self.assertFalse(self.engine.run_tick()["ok"])
        self.db.save_risk_config(dict(auto_pilot_enabled=True))
        self.now = self.now.replace(hour=16)
        self.assertFalse(self.engine.run_tick(allow_after_hours_demo=True)["ok"])
        self.assertFalse(self.db.list_positions())

    def test_opening_invalidates_yesterday_cache(self):
        cached = dict(self.quote(), bars=sample()[:-1], code="510300", source="eastmoney",
                      market_time="2026-12-22 15:00:00", adjust="qfq")
        self.db.set_kline_cache("510300:1d:120", cached)
        live = dict(self.quote(), bars=sample(), code="510300", source="tencent", adjust="qfq")
        with patch.object(market, "_fetch_eastmoney_klines", return_value=cached), patch.object(
                market, "_fetch_tencent_daily_klines", return_value=live):
            self.assertEqual(self.fetch(self.db, "510300", "1d", 120)["source"], "tencent")

    def test_missing_saved_quote_uses_verified_fallback(self):
        self.now = self.now.replace(hour=16)
        quote = dict(self.quote(), price=10, code="600036")
        with patch.object(server, "fetch_batch_quotes", side_effect=ConnectionResetError()), patch.object(
                server, "fetch_tencent_batch_quotes", return_value={"600036":quote}), patch.object(
                server, "review_plan", side_effect=lambda *args, **kw: kw["quote"]):
            self.assertEqual(server.review_saved(self.ctx, [{"code":"600036"}]), [quote])
            quote["code"] = "510300"
            self.assertEqual(server.review_saved(self.ctx, [{"code":"600036"}]), [None])
