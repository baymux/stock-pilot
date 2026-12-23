"""只用临时账本、固定时钟和合成报价的跨入口回归。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import ledger, market, market_snapshot, profiles, server, llm, rules_engine
from backend.db import Database
from backend.plans import review_plan

NOW = datetime(2026, 12, 23, 13, 34)
CODE = "600036"
REG = dict(max_pos_pct=60)


def analysis():
    bars = [dict(time=str((NOW-timedelta(days=29-i)).date()), open=10, close=10, volume=100)
            for i in range(30)]
    return dict(code=CODE, name="合成", is_etf=False, source="fixture", bars=bars, indicators={},
                market_time="2026-12-23 13:33:00", last_bar_date="2026-12-23",
                decision=dict(last_price=10, action="BUY", badge="买点", headline="合成",
                              last_pct=0, vol_ratio=1, bias20=0, pct_5d=0))


class Acceptance(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = Database(str(self.folder / "sample.db"))
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=Mock(return_value=analysis()))
        self.db.adjust_real_account("set", cash=20000, deposited_capital=20000)
        self.db.save_risk_config(dict(usable_budget=20000, max_single_pos_pct=0.3))
        self.db.set_kline_cache("market_regime", REG)
        self.quote = dict(price=10, market_time=analysis()["market_time"])
        for p in (patch("socket.socket.connect", side_effect=AssertionError("offline")),
                  patch.object(market, "now_cn", return_value=NOW),
                  patch.object(server, "fetch_batch_quotes", return_value={CODE: self.quote})):
            p.start()
            self.addCleanup(p.stop)

    def post(self, path, body):
        req = object.__new__(server.make_handler(self.ctx))
        req.path = "/api/" + path
        req._read_json_body = Mock(return_value=body)
        req._send_json = Mock()
        req.do_POST()
        return req._send_json.call_args.args[0]

    def plan(self, cap=1100):
        plan = self.post("plans/generate", dict(code=CODE, budget=cap))["plan"]
        return dict(code=CODE, plan_id=plan["id"], revision=plan["id"], request_id="first",
                    qty=100, price=10, from_plan=True, decision_id=plan["decision_contract"]["decision_id"])

    def test_budget_and_clock(self):
        for amount, expected in [(0, 0), (1004, 0), (1005, 100), (1100, 100), (5000, 400)]:
            dc = review_plan(self.ctx, CODE, REG, budget=amount)["decision_contract"]
            self.assertEqual(dc["allowed_qty"], expected)
            self.assertEqual(dc["max_amount_yuan"], expected*10 + (5 if expected else 0))
        for profile in profiles.PROFILES:
            self.assertFalse(review_plan(self.ctx, CODE, dict(max_pos_pct=0), profile=profile)["allow_new_buy"])
        for seconds in (299, 300, 301):
            with patch.object(market, "now_cn", return_value=NOW + timedelta(seconds=seconds-60)):
                self.assertEqual(review_plan(self.ctx, CODE, REG)["allow_new_buy"], seconds < 300)

    def test_cash_and_replay(self):
        body = self.plan()
        for change in (dict(qty=200), dict(code="600000"), dict(revision=99), dict(account_type="paper"),
                       dict(price=10.01), dict(price=9.5), dict(fee=6)):
            self.assertFalse(self.post("holdings", dict(body, **change))["ok"])
        self.assertFalse(self.db.list_holding_logs())
        first = self.post("holdings", body)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first, self.post("holdings", body))
        self.assertEqual(self.db.get_real_account()["cash"], 18995)
        self.assertEqual(len(self.db.list_holding_logs()), 1)
        self.assertFalse(self.post("holdings", dict(body, request_id="again"))["ok"])
        hid = first["holding"]["id"]
        with patch.object(market, "now_cn", return_value=NOW + timedelta(days=1)):
            self.assertFalse(self.post(f"holdings/{hid}/trade", dict(action="SELL", qty=200, price=11))["ok"])
            sell = dict(action="SELL", qty=100, price=11, request_id="sell", fee=5.55)
            self.assertTrue(self.post(f"holdings/{hid}/trade", sell)["ok"])
            self.assertTrue(self.post(f"holdings/{hid}/trade", sell)["ok"])
        journal = ledger.journal(self.db)
        self.assertEqual((journal["account"]["cash"], journal["realized"], journal["fees"]), (20089.45, 89.45, 10.55))
        self.assertFalse(self.db.list_holdings())
        self.assertEqual(len(self.db.reviews("fill")), 2)

    def test_two_windows(self):
        body = self.plan()
        gate = Barrier(2)
        def submit(key):
            gate.wait(timeout=3)
            return self.post("holdings", dict(body, request_id=key))
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(r["ok"] for r in pool.map(submit, ("one", "two"))), 1)
        self.assertEqual(self.db.get_real_account()["cash"], 18995)

    def test_revision_and_partial_fill(self):
        old = self.plan()
        new = self.plan(2500)
        self.assertNotEqual(old["plan_id"], new["plan_id"])
        self.assertFalse(self.post("holdings", old)["ok"])
        for key, fee in (("part1", 2.51), ("part2", 2.49)):
            r = self.post("holdings", dict(new, fee=fee, request_id=key))
            self.assertTrue(r["ok"], r)
        self.assertEqual(self.db.get_real_account()["cash"], 17995)
        self.assertEqual(self.db.plan_progress(new["plan_id"])["qty"], 200)

    def test_split_sell_fee(self):
        h = self.db.create_or_add_holding(code=CODE, name="样本", is_etf=False, qty=200, price=10)
        for act in ("TRIM", "SELL"):
            self.db.record_holding_trade(h["id"], act, 100, 11)
        self.assertEqual(self.db.get_real_account()["cash"], 20183.90)
        self.assertEqual(ledger.journal(self.db)["realized"], 183.90)
        self.assertEqual([r["buy_fee_part"] for r in self.db.list_holding_logs()[:2]], [2.5, 2.5])
        h = self.db.create_or_add_holding(code=CODE, name="样本", is_etf=False, qty=300, price=10)
        for _ in range(3):
            self.db.record_holding_trade(h["id"], "TRIM", 100, 11)
        self.assertEqual(sum(r["buy_fee_part"] for r in self.db.list_holding_logs()[:3]), 5)

    def test_interrupted_write(self):
        body = self.plan()
        with patch.object(self.db, "record_review", side_effect=ValueError("interrupt")):
            self.assertFalse(self.post("holdings", body)["ok"])
        self.assertFalse(self.db.list_holding_logs())
        self.assertFalse(self.db.list_holdings())
        self.assertEqual(self.db.get_real_account()["cash"], 20000)
        self.assertTrue(self.post("holdings", body)["ok"])

    def test_rule_sessions(self):
        draft = dict(text="仅ETF，股价低于3元", session="one", revision=2)
        a = self.post("rules/draft", draft)["draft"]
        b = self.post("rules/draft", dict(draft, session="two"))["draft"]
        self.assertFalse(self.post("rules/draft", dict(draft, revision=1))["ok"])
        self.assertTrue(self.post("rules", a)["ok"])
        self.assertFalse(self.post("rules", a)["ok"])
        self.assertTrue(self.post("rules", b)["ok"])
        self.assertFalse(rules_engine.evaluate_custom_rule(b, dict(is_etf=True, last_price=3))["matched"])
        long = "最近五天涨幅不超过8%，股价在20日均线上方，成交量放大，MACD刚金叉，排除ST和亏损股票"
        result = self.post("rules/draft", dict(text=long))
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["draft"]["conditions"]), 3)
        self.assertEqual(len(result["unparsed"]), 2)

    def test_snapshot_and_restore(self):
        from backend import operations
        valid = dict(f12=CODE, f2=10, f5=100)
        bad = dict(data=dict(total=2, diff=[valid, valid]))
        good = dict(data=dict(total=1, diff=[valid]))
        with patch.object(market_snapshot, "_http_get_json", side_effect=[good, bad]):
            ok = market_snapshot.fetch_market_snapshot(self.db, scope="ashare", force_refresh=True)
            fail = market_snapshot.fetch_market_snapshot(self.db, scope="ashare", force_refresh=True)
        self.assertTrue(ok["meta"]["complete"])
        self.assertEqual(fail["meta"]["duplicate_count"], 1)
        self.assertFalse(fail["ok"])
        self.assertEqual(operations.snapshot_status(self.db)[0]["last_complete"], ok["meta"])
        self.assertIn("afternoon", operations.observe(self.db))
        backup = self.db.backup_to(self.folder/"copy.db")
        self.assertEqual(operations.verify_backup(backup)["integrity"], "ok")

    def test_models_separate_missing_and_pending(self):
        rows = [dict(origin="model", audit=dict(model_id=model), picks=[dict(change_pct=pct, day5=dict(state=state))])
                for model, pct, state in [("A", None, "pending"), ("B", 5, "missing")]]
        rows.append(dict(origin="unknown", audit={}, picks=[dict(change_pct=10)]))
        a, b = llm.model_performance(rows)
        self.assertIsNone(a["positive_pct"])
        self.assertEqual((a["pending"], b["missing"], b["positive_pct"]), (1, 1, 100))
        rule = rules_engine.parse_nl_to_rule_draft("新鲜行情")["draft"]
        self.assertTrue(rules_engine.evaluate_custom_rule(rule, analysis())["matched"])
