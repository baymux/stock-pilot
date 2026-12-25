"""隔离数据库、合成盘口、冻结交易时钟。"""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from backend import selection_pool as pool, pool_rules, pool_tracking, rotation, calendar_cn
import test_workspace_v31 as base
import unittest


class Selection(unittest.TestCase):
    start = base.Workspace.start
    quote = base.Workspace.quote
    position = base.Workspace.position

    def setUp(self):
        self.pool = self.screening
        base.Workspace.setUp(self)
        self.values = self.start(patch.object(pool, "value_screen", return_value={}))
        self.screen.side_effect = self.screening
        self.bench.side_effect=lambda *a,**k:dict(self.quote(),code="510300",bars=base.sample())
        self.db.save_risk_config(dict(auto_strategy="stock_first",auto_max_daily_buys=0))

    def screening(self,*args,**kwargs):
        data=[]
        for code,etf,score in [("510300",True,90),("600036",False,75),("600050",False,71)]:
            data.append(dict(self.quote(),code=code,is_etf=etf,name=code,score=score,action="BUY",
                stop_loss=9,same_clock=self.clock,lot_cost=1005,component_scores={},indicators={},
                quote_freshness=dict(state="live"),last_pct=1,pct_5d=1))
        return dict(items=data,market_regime=dict(mode="normal",max_pos_pct=60),missing=[])

    def test_report_units_and_annual_periods(self):
        from backend.datasources import _parse_eastmoney_smart_tag_rows
        row = {"SECURITY_CODE":"600036", "PETTM{2026-12-24}":"9.01",
               "净资产收益率ROE(加权)[2023-12-31至2025-12-31] 均值":"10.05%"}
        for year in (2023, 2024, 2025):
            for key, v in (("DEDUCT_NETPROFIT","20万"), ("NETPROFIT","1,000亿"),
                           ("NETOPERATECASHFLOW","0.09万亿|年报"), ("营业收入同比增长率(%)", "2.3")):
                row[f"{key}{{{year}-12-31}}"] = v
        facts = _parse_eastmoney_smart_tag_rows([row])[0]["value_info"]
        self.assertTrue(facts["passed"])
        self.assertAlmostEqual(facts["ratio"], .9)
        row["DEDUCT_NETPROFIT{2023-12-31}"] = "-1万"
        self.assertFalse(pool_rules.fundamentals(row)["passed"])
        row["PE_DYNAMIC"] = row.pop("PETTM{2026-12-24}")
        self.assertIsNone(pool_rules.fundamentals(row))

    def test_stale_valuation_not_counted(self):
        row = self.screening()["items"][1]
        row.update(last_bar_date="2026-12-24", fundamentals=dict(day="2026-12-23", passed=True))
        info = pool_rules.evaluate(row, "normal", {}, pool.stamp(self.now))
        self.assertIn("value", info["gaps"])
        self.assertNotIn("value", info["hits"])

    def test_rules_coverage(self):
        self.assertEqual(sorted(i for _,_,ids,_ in pool_rules.GROUPS for i in ids),list(range(1,54)))
        self.assertEqual(len(pool_rules.DUPLICATES),8)
        r=self.screening()["items"][1]
        r.update(pe_ttm=24,indicators=dict(ma5=10,ma10=9.99,ma20=9.98,ma60=9),ma_volume=True)
        info=pool_rules.evaluate(r,"normal",dict(flow=1,count=11),pool.stamp(self.now))
        self.assertTrue(set(["speed","trend","pullback","theme","value","flow","open"])<=info["hits"].keys())
        r.update(pe_ttm=None,hard_veto=True,same_clock=None)
        other=pool_rules.evaluate(r,"normal",{},pool.stamp(self.now))
        self.assertTrue(other["blocked"])
        self.assertTrue(set(["value","open","flow"])<=other["gaps"].keys())
        self.assertNotIn("open",other["hits"])

    def test_daily_schedule_claim_restart_and_break(self):
        with ThreadPoolExecutor(4) as executor:
            claims=list(executor.map(lambda i:pool.claim(self.db,self.now,False),range(4)))
        self.assertEqual(sum(bool(x) for x in claims),1)
        self.assertIsNone(pool.claim(self.db,self.now+timedelta(minutes=23),False))
        self.assertIsNone(pool.claim(self.db,self.now.replace(hour=12),False))
        self.assertIsNone(pool.claim(self.db,self.now+timedelta(days=3),False))
        self.assertTrue(pool.claim(self.db,self.now.replace(hour=15,minute=36),False))

    def test_explicit_validated_config(self):
        for times in ([],["09:40","09:40"],["09:20"],["12:00"],["26:00"],["15:01"]):
            with self.assertRaises(ValueError):
                pool.configure(self.db,dict(pool.DEFAULT,times=times))
        cfg=dict(pool.DEFAULT,times=["10:40"],groups=["trend"])
        pool.configure(self.db,cfg)
        self.assertEqual(pool.settings(self.db),cfg)
        self.assertTrue(pool.next_slot(cfg,self.now).endswith("10:40"))
        self.assertIsNone(pool.claim(self.db,self.now,False))
        self.assertTrue(pool.claim(self.db,self.now,True))

    def test_manual_and_failed_never_trade_or_erase(self):
        old=self.db.get_real_account()
        with patch.object(pool,"screen_recommendations",side_effect=self.screening):
            pool.execute(self.ctx,*pool.claim(self.db,self.now,True))
        d=pool.view(self.db)
        self.assertEqual(d["past"][0]["status"],"已完成",d["past"])
        self.assertEqual(len(d["run"]["rows"]),3)
        self.assertTrue(all(not b["count"] for b in d["books"]["books"].values()))
        with patch.object(pool,"screen_recommendations",side_effect=TimeoutError):
            pool.execute(self.ctx,*pool.claim(self.db,self.now,True))
        self.assertEqual(pool.view(self.db)["run"],d["run"])
        self.assertEqual(old,self.db.get_real_account())
        self.assertEqual(self.db.list_orders(),[])

    def test_shadow_separate_and_defensive(self):
        with patch.object(pool,"screen_recommendations",side_effect=self.screening):
            pool.tick(self.ctx)
        d=pool.view(self.db)
        self.assertEqual(d["past"][0]["status"],"已完成",d["past"])
        books=d["books"]["books"]
        self.assertEqual(set(books["etf"]["positions"]),{"510300"})
        self.assertTrue(books["stock"]["positions"])
        self.assertNotIn("510300",books["stock"]["positions"])
        self.assertFalse(self.db.list_orders())
        self.assertEqual(pool_tracking.duel(d["run"]["rows"],"defense"),[])
        self.assertEqual(pool_tracking.duel(d["run"]["rows"],"normal",True)[0]["code"],"600036")
        self.assertEqual(pool_tracking.duel(d["run"]["rows"],"normal")[0]["code"],"510300")

    def test_actual_engine_dual_global_limit_and_scan(self):
        self.db.save_risk_config(dict(auto_max_daily_buys=1))
        result=self.engine.scheduled_tick()
        self.assertEqual(len(self.db.list_orders()),1,result)
        self.assertEqual(self.db.list_orders()[0]["code"],"600036")
        self.now+=timedelta(minutes=6)
        self.screen.reset_mock()
        self.engine.scheduled_tick()
        self.assertTrue(self.screen.called)
        self.assertEqual(len(self.db.list_orders()),1)

    def test_phase_and_orders(self):
        self.assertEqual([pool_tracking.phase(s) for s in ("09:50","13:15","14:30")],[.55,.8,1])
        self.now=self.now.replace(hour=14,minute=40)
        result=self.engine.scheduled_tick()
        self.assertGreater(len(self.db.list_orders()),2,result)
        self.assertEqual(self.db.get_risk_config()["auto_max_daily_buys"],0)

    def test_never_trade_with_stale_benchmark(self):
        self.bench.side_effect=RuntimeError()
        self.engine.scheduled_tick()
        self.assertFalse(self.db.list_orders())

    def test_dual_history(self):
        universe={c:dict(source="test",bars=base.sample(),is_etf=c=="510300",name=c,code=c) for c in ("510300","600036")}
        with patch.object(rotation, "run_portfolio_backtest", wraps=rotation.run_portfolio_backtest) as replay:
            r=rotation.replay(universe,20,3000,self.db.get_risk_config(),dual=True,expanded=True)
            self.assertTrue(replay.called)
            self.assertTrue(all(c.kwargs["max_positions"] == 0 for c in replay.call_args_list))
        self.assertTrue(set(rotation.DUAL)<=set(x["key"] for x in r["rows"]))
        for row in r["rows"]:
            self.assertEqual(row["stock_entries"]+row["etf_entries"],row["entry_filled_count"])
