"""人工计划、筛选、条件卡和重启后状态的联合回归。全部使用合成数据。"""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import market, profiles, recommender
from backend.autotrade import build_ths_condition_cards
from backend.db import Database
from backend.events import record_pool, record_risks
from backend.plans import budget_limit, review_plan
from backend.rules_engine import parse_nl_to_rule_draft

NOW = datetime(2026, 12, 23, 13, 34)
REGIME = dict(mode="normal", max_pos_pct=60, label="测试")
A, B = "510300", "510500"


def sample(code=A, n=50, action="BUY"):
    bars = [dict(time=str((NOW - timedelta(days=n-i-1)).date()), open=2, close=2, low=2, high=2,
                 volume=100, amount=200, pct=0) for i in range(n)]
    return dict(code=code, name="测试" + code, is_etf=True, bars=bars, indicators={},
                same_clock=dict(code=code,trade_date="2026-12-23",hm="13:33",shares=10000,baseline=8000,version="same-minute-v1"),
                market_time="2026-12-23 13:33:00", last_bar_date="2026-12-23", source="fixture",
                decision=dict(last_price=2, action=action, badge=action, headline=action,
                              last_pct=0, vol_ratio=1, bias20=0, pct_5d=0))


class ManualResearch(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for obj in (patch("socket.socket.connect", side_effect=AssertionError("offline")),
                    patch("backend.market.now_cn", return_value=NOW)):
            obj.start()
            self.addCleanup(obj.stop)
        self.open_db()
        self.db.adjust_real_account("set", deposited_capital=10000, cash=10000)

    def open_db(self):
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=lambda code, **kw: sample(code))

    def test_profiles(self):
        q = sample()
        q["bars"][-1]["volume"] = 90
        self.assertTrue(profiles.evaluate(q, "steady")["passed"])
        self.assertFalse(profiles.evaluate(q, "normal")["passed"])
        q["bars"][-1]["volume"] = 130
        self.assertFalse(profiles.evaluate(q, "active")["passed"])
        for b in q["bars"][-5:]:
            b["close"] = 2.06
        self.assertFalse(profiles.evaluate(q, "steady")["passed"])
        self.assertTrue(profiles.evaluate(q, "normal")["passed"])
        self.assertTrue(profiles.evaluate(q, "active")["passed"])
        self.assertEqual(profiles.limits({"max_pos_pct": 20}, "active")["max_pos_pct"], 20)

    def test_history_no_lookahead_and_fees(self):
        q = sample(n=36)
        cfg = self.db.get_risk_config()
        first = profiles.evaluate(q, "steady", 24)
        hist = profiles.history(q, "steady", cfg)
        self.assertEqual(hist["count"], 2)
        self.assertLess(hist["mean"], 0)
        q["bars"][25]["close"] = 0
        self.assertEqual(first, profiles.evaluate(q, "steady", 24))
        self.assertIsNone(profiles.history(sample(n=29), "steady", cfg)["mean"])

    def test_incomplete_or_corrupt_bars_fail_closed(self):
        self.assertFalse(profiles.evaluate(sample(n=24), "steady")["passed"])
        for field, value in [("volume", 0), ("close", float("nan")), ("time", "2026-12-22")]:
            q = sample()
            q["bars"][-1][field] = value
            self.assertFalse(profiles.evaluate(q, "steady")["passed"])

    def test_zero_and_bad_budget(self):
        for val in ["NaN", float("inf"), -1, None, True]:
            with self.assertRaises(ValueError):
                budget_limit(val)
        self.assertFalse(review_plan(self.ctx, A, REGIME, budget=0)["allow_new_buy"])

    def test_quote_clock(self):
        q = sample()
        self.assertEqual(market.quote_deadline(market.evaluate_quote_freshness(q)), "2026-12-23 13:38:00")
        q["market_time"] = "2026-12-23 13:34:01"
        self.assertEqual(market.evaluate_quote_freshness(q)["state"], "stale")
        q["market_time"] = "2026-12-23 13:27:00"
        self.assertFalse(review_plan(self.ctx, A, REGIME, analysis=q)["allow_new_buy"])

    def screen(self):
        def score(ana, *args, **kw):
            return dict(code=ana["code"], name=ana["name"], is_etf=True, last_price=2, action="BUY",
                        market_time=ana["market_time"], last_bar_date=ana["last_bar_date"], bias20=0,
                        reasons=["test"], source="fixture", score=80 if ana["code"] == A else 75)
        with patch.object(recommender, "_collect_candidates",
                          return_value=([dict(code=c, name=c) for c in (A, B)], {})), \
             patch.object(recommender, "_detect_market_regime", return_value=REGIME), \
             patch.object(recommender, "_score_candidate", side_effect=score):
            return recommender.screen_recommendations(self.ctx, style="etf_rotation",
                                                        max_budget=1250, profile="steady")

    def test_second_pick_matches_plan_reference_and_restart(self):
        screen = self.screen()
        first, second = screen["capital_plan"]["suggested_buys"]
        self.assertEqual(second["code"], B)
        self.assertGreater(first["suggested_qty"], second["suggested_qty"])
        self.assertLessEqual(first["est_cost"] + second["est_cost"], 1250)
        card = build_ths_condition_cards(self.ctx, screen=screen)[0]
        self.assertEqual(card["decision_contract"], first["decision_contract"])
        self.assertEqual(card["trigger_price"], first["price"])
        p = review_plan(self.ctx, B, REGIME, profile="steady")
        for k in ("allowed_qty", "fee_yuan", "max_amount_yuan", "price", "valid_until"):
            self.assertEqual(p["decision_contract"][k], second["decision_contract"][k])
        pid = self.db.save_operation_plan(p)["id"]
        self.db.close()
        self.open_db()
        saved = self.db.get_operation_plan_by_id(pid)
        q = dict(price=2, market_time=sample()["market_time"])
        self.assertTrue(review_plan(self.ctx, B, REGIME, saved=saved, quote=q)["allow_new_buy"])
        self.db.adjust_real_account("set", deposited_capital=10000, cash=0)
        self.assertFalse(review_plan(self.ctx, B, REGIME, saved=saved, quote=q)["allow_new_buy"])
        self.assertFalse(build_ths_condition_cards(self.ctx, refresh_screener=False))

    def test_migrate_unverified_plan_and_rule(self):
        pid = self.db.save_operation_plan(review_plan(self.ctx, A, REGIME))["id"]
        rid = self.db.save_custom_rule(name="old", conditions=[], raw_prompt="旧条件")["id"]
        # 构造旧表，保留数据和其他字段。
        for table, col in [("operation_plans", "creation_json"), ("custom_rules", "verified_version"),
                           ("ai_pick_history", "audit_json")]:
            self.db._conn.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
        self.db._conn.commit()
        self.db.close()
        self.open_db()
        self.assertEqual(self.db.get_operation_plan_by_id(pid)["suggested_qty"], 0)
        self.assertFalse(self.db.toggle_custom_rule(rid, True))
        self.assertEqual(self.db.list_custom_rules()[0]["raw_prompt"], "旧条件")
        self.assertFalse(self.db.list_custom_rules(enabled_only=True))

    def test_pool_rollback_and_failure(self):
        def record(action, batch):
            row = dict(code=A, name="测试", action=action, quote_freshness=market.evaluate_quote_freshness(sample()))
            record_pool(self.db, "key", "label", [row], batch)
        record("WAIT", 1)
        with patch.object(self.db, "save_state", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            record("BUY", 2)
        self.assertFalse(self.db.list_alert_events())
        record_pool(self.db, "key", "label", [], 3)
        record("BUY", 4)
        record("SELL", 2)
        self.assertEqual([e["event_type"] for e in self.db.list_alert_events()], ["BUY_SIGNAL"])

    def test_risk_retry_restart_and_recovery(self):
        a = dict(key="real:1:stop", holding="real:1", code=A, name="测试", db_source_kind="real",
                 event_type="SELL_SIGNAL", rule_name="stop", severity="high", price=2, ref_price=2,
                 peak_price=3, quote_time=sample()["market_time"], badge="跌破止损", headline="test")
        def record(alerts, failed=()):
            return record_risks(self.db, alerts, {"real:1": {"last_price": 2}}, failed, str(NOW), "test", True)
        eid = record([a])[0]["event_id"]
        self.db.finish_delivery(eid, "test", False, "模拟失败")
        self.db.close()
        self.open_db()
        record([], {"real:1"})
        self.assertEqual(record([a])[0]["event_id"], eid)
        self.db.finish_delivery(eid, "test", True, "")
        self.assertFalse(record([a]))
        record([])
        self.assertNotEqual(record([a])[0]["event_id"], eid)
        self.assertEqual(len(self.db.list_alert_events()), 3)

    def test_partial_rule_rejected(self):
        self.assertFalse(parse_nl_to_rule_draft("价格小于15元，今天下雨")["ok"])
        self.assertFalse(parse_nl_to_rule_draft("昨日收盘价高于9元", raw_draft=dict(
            name="历史", scope="all", conditions=[dict(field="close", op=">", value=9, offset_days=1)]))["ok"])

    def test_account_adjust_no_placeholder_valuation(self):
        from unittest.mock import Mock
        from backend.server import make_handler
        self.db.create_or_add_holding(code=A, name="test", is_etf=True, qty=100, price=2, stop_loss=1.9)
        self.ctx.analyze_symbol = Mock(side_effect=TimeoutError())
        req = object.__new__(make_handler(self.ctx))
        req.path = "/api/real-account/adjust"
        req._read_json_body = lambda: dict(mode="set", deposited_capital=10000, cash=0)
        req._send_json = Mock()
        req.do_POST()
        result = req._send_json.call_args.args[0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["real_account"]["cash"], 0)
        self.assertTrue(result["snapshot"]["valuation_incomplete"])
        self.assertFalse(self.db.list_real_equity_snapshots())

    def test_snapshot_retries_same_page(self):
        from backend.market_snapshot import fetch_market_snapshot
        data = {"data": {"total": 1, "diff": [dict(f12="600000", f14="test", f2=2, f3=0, f5=100, f6=200)]}}
        with patch("backend.market_snapshot.time.sleep"), patch(
            "backend.market_snapshot._http_get_json", side_effect=[ConnectionResetError(), data]
        ) as request:
            result = fetch_market_snapshot(self.db, scope="ashare")
        self.assertEqual(request.call_args_list[0], request.call_args_list[1])
        self.assertTrue(result["meta"]["complete"])
        self.assertEqual(result["meta"]["retries"], 1)
