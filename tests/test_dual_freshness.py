"""模拟双池跨批时间边界。隔离账本、冻结交易时钟，禁止外连。"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import unittest
from unittest.mock import patch

from backend import autotrade, market, recommender as rec, rotation, selection_pool, server
import test_workspace_v31 as base


class DualFreshness(unittest.TestCase):
    start = base.Workspace.start
    quote = base.Workspace.quote
    position = base.Workspace.position

    def setUp(self):
        self.pool = None
        self.original_score = rec._score_candidate
        base.Workspace.setUp(self)
        self.screen.side_effect = rec.screen_recommendations
        self.db.save_risk_config(dict(auto_strategy="stock_first", auto_max_daily_buys=1))
        self.codes = ["510300", "600036"]
        self.start(patch.object(selection_pool, "collect", return_value={}))
        self.start(patch.object(rec, "_collect_candidates", side_effect=lambda *a, **kw: (
            [dict(code=c, name=c, is_etf=c.startswith("5")) for c in self.codes], {})))
        self.scoring = self.start(patch.object(rec, "_score_candidate", side_effect=self.score))
        self.ctx.analyze_symbol.side_effect = self.analyze
        self.ages = {}
        self.new_age = {}

    def aged(self, seconds):
        return dict(self.quote(), market_time=(self.now-timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S"))

    def analyze(self, code, period, force_refresh, research):
        age = (self.new_age if force_refresh else self.ages).get(code, 0)
        if age is None:
            raise TimeoutError("不应记录的上游响应")
        return dict(self.aged(age), name=code, code=code, is_etf=code.startswith("5"),
                    indicators={"ma10": [10]}, decision={}, same_clock=self.clock,
                    bars=[{"volume": 1000}], refreshed=force_refresh)

    def score(self, ana, style, *args, **kw):
        return dict(ana, style=style, score=80 if ana["refreshed"] else 40, reasons=[],
                    indicators={}, stop_loss=9, action="BUY" if ana["refreshed"] else "WAIT")

    def scan(self):
        return rotation.dual_scan(self.ctx, 10000, 1, "paired")

    def test_real_cache_and_analysis_path_with_offline_source(self):
        def payload(code, age):
            return dict(self.aged(age), code=code, name=code, is_etf=code.startswith("5"),
                        source="offline", bars=base.sample(), fetched_at=str(self.now), period="1d", decimal=2)

        for code, age in (("510300", 150), ("600036", 294)):
            self.db.set_kline_cache(code+":1d:240", payload(code, age))
        self.ctx.analyze_symbol.side_effect = lambda code, **kw: server.AppContext.analyze_symbol(
            self.ctx, code, paper=True, **kw)
        self.scoring.side_effect = self.original_score
        self.start(patch.object(server, "now_cn", side_effect=lambda: self.now))
        source = self.start(patch.object(market, "_fetch_eastmoney_klines",
                                        side_effect=lambda code, period, limit: payload(code, 1)))
        r = self.scan()
        source.assert_called_once_with("600036", "1d", 240)
        self.assertEqual(r["failed_count"], 0, r["scan_audit"])
        self.assertEqual(r["scan_audit"]["final_quotes"], {"600036": self.aged(1)["market_time"]})
        self.assertEqual(self.scoring.call_count, 12)

    def test_near_expiry_by_market_clock_not_cache_write_time(self):
        self.codes += ["600050", "600036"]
        for code, seconds in (("600050", 269), ("600036", 270), ("510300", 299)):
            self.db.set_kline_cache(code + ":1d:240", self.aged(seconds))
        r = self.scan()
        self.assertEqual(set(r["scan_audit"]["early"]), {"510300", "600036"})
        self.assertEqual(r["scan_audit"]["retry"], {})
        self.assertEqual(sorted(x["code"] for x in r["items"]), ["510300", "600036"])
        self.assertEqual(self.ctx.analyze_symbol.call_count, 3)
        self.assertIn("临期重取 2 只", r["choice"])

    def test_batch_crosses_expiry_replaces_all_six_scores_before_single_order(self):
        self.codes.append("600036")
        self.ages["600036"] = 291
        before = self.db.get_real_account()
        original = rec._dual_batch

        def batch(db, candidates, worker):
            def timed(c, force):
                pair = worker(c, force)
                if c["code"] == "600036" and not force:
                    self.now += timedelta(seconds=9)
                return pair
            return original(db, candidates, timed)

        with patch.object(rec, "_dual_batch", side_effect=batch):
            result = self.engine.scheduled_tick()
        self.assertEqual([r["code"] for r in self.db.list_orders()], ["600036"], result)
        cache = self.db.get_kline_cache("paper:screen")[0]["items"]
        self.assertEqual(len(cache), 1)
        self.assertEqual(list(cache[0]["component_scores"].values()), [80]*6)
        self.assertEqual(cache[0]["action"], "BUY")
        self.assertEqual(self.scoring.call_count, 18)
        job = self.db.strategy_history()[0]
        self.assertEqual(job["dual_scan"]["retry"], {"600036": "2026-12-23 10:15:09"})
        self.assertEqual(job["dual_scan"]["retry_count"], 1)
        self.assertEqual(job["dual_scan"]["recovered_count"], 1)
        self.assertTrue(any("批末补采 1 只，恢复 1 只" in x["detail"] for x in job["actions"]))
        self.assertIsNone(autotrade.AutoTradeEngine(self.ctx).scheduled_tick())
        self.assertEqual(len(self.db.list_orders()), 1)
        self.assertEqual(self.db.get_real_account(), before)

    def test_expired_retry_or_timeout_never_reuses_old_signal(self):
        self.codes += ["600050", "600051"]
        self.ages = {"600036": 300, "600050": 301, "600051": 299}
        self.new_age = {"600036": 300, "600050": None}
        r = self.scan()
        self.assertEqual(r["items"], [])
        self.assertEqual(r["failed_count"], 2)
        self.assertEqual({x["code"] for x in r["observed"]}, {"510300","600051"})
        self.assertIn("300 秒", r["scan_audit"]["missing"]["600036"])
        self.assertIn("失败", r["scan_audit"]["missing"]["600050"])
        self.assertNotIn("不应记录", str(r))
        self.assertEqual(self.ctx.analyze_symbol.call_count, 6)

    def test_recheck_revokes_buy_and_can_age_other_rows_without_loop(self):
        self.codes.append("600050")
        self.ages = {"600036": 300, "600050": 299}
        def rescore(ana, *args, **kw):
            row = self.score(ana, *args, **kw)
            row["action"] = "WAIT" if ana["refreshed"] else "BUY"
            if ana["refreshed"] and row["style"] == "long":
                self.now += timedelta(seconds=1)
            return row
        self.scoring.side_effect = rescore
        r = self.scan()
        self.assertEqual(r["scan_audit"]["retry_count"], 1)
        self.assertIn("600050", r["scan_audit"]["missing"])
        self.assertEqual([row["code"] for row in r["items"]], ["510300"])
        self.assertEqual(self.ctx.analyze_symbol.call_count, 4)

    def test_one_pool_six_workers_bounded_benchmark_first(self):
        self.codes += [str(600100+i) for i in range(72)]
        self.ages = {c: 305 for c in self.codes}
        self.ages["510300"] = 300
        with patch.object(rec, "ThreadPoolExecutor", wraps=ThreadPoolExecutor) as ex:
            result = self.scan()
        ex.assert_called_once_with(max_workers=6)
        audit = result["scan_audit"]
        self.assertIn("510300", audit["retry"])
        self.assertEqual(len(audit["retry"]), 12)
        self.assertEqual(len(audit["missing"]), 62)
        self.assertTrue(all("上限" in msg for msg in audit["missing"].values()))
        self.assertEqual(len(result["items"]), 12)
        calls = Counter(call.args[0] for call in self.ctx.analyze_symbol.call_args_list)
        self.assertEqual(max(calls.values()), 2)
        self.assertEqual(sum(calls.values()), 86)

    def test_invalid_benchmark_after_retry_stops_both_pools(self):
        self.ages = {"510300": 300, "600036": 300}
        self.new_age["510300"] = 301
        result = self.engine.scheduled_tick()
        self.assertFalse(self.db.list_orders(), result)
        self.assertIn("510300", self.db.strategy_history()[0]["dual_scan"]["missing"])
        self.assertIn("基准失效", str(result["actions"]))

    def test_after_assembly_recheck_and_lunch_no_trigger(self):
        self.ages["600036"] = 299
        original = selection_pool.assemble

        def slow(*args):
            run = original(*args)
            self.now += timedelta(seconds=1)
            return run

        with patch.object(selection_pool, "assemble", side_effect=slow):
            result = self.scan()
        self.assertIn("600036", result["scan_audit"]["missing"])
        self.assertEqual([x["code"] for x in result["observed"]], ["510300"])
        self.now = self.now.replace(hour=11, minute=30)
        self.ctx.analyze_symbol.reset_mock()
        self.assertFalse(self.scan()["items"])
        self.ctx.analyze_symbol.assert_not_called()

    def test_research_page_does_not_opt_in(self):
        self.db.set_kline_cache("600036:1d:240", self.aged(299))
        r = rec.screen_recommendations(self.ctx, style="all", paper_only=True, research_codes={}, max_budget=0,
                                       paper_regime=rec.market_trend(base.sample()))
        self.assertNotIn("scan_audit", r)
        self.assertFalse(any(call.kwargs["force_refresh"] for call in self.ctx.analyze_symbol.call_args_list))
        self.assertFalse(self.db.list_orders())
