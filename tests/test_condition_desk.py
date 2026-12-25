"""分时条件单、早盘量能和实盘小额限制。仅用临时数据库与固定报价。"""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import condition_desk, market, profiles, recommender
from backend.calendar_cn import get_trading_phase
from backend.db import Database
from backend.plans import review_plan


def sample(clock, volume=100, code="601668"):
    bars = [dict(time=str((clock-timedelta(days=29-i)).date()), close=4.74, open=4.74, high=4.74,
                 low=4.74, volume=100, pct=0) for i in range(30)]
    bars[-1]["volume"] = volume
    return dict(code=code, name="示例", is_etf=False, bars=bars, indicators={}, source="fixture",
                market_time=str(clock), last_bar_date=str(clock.date()),
                # 独立提供同刻股数，全天线性估算仍按原测试校验，但不作为信号输入。
                same_clock=dict(code=code,trade_date=str(clock.date()),version="same-minute-v1",
                    hm="11:30" if clock.hour==13 and not clock.minute else clock.strftime("%H:%M"),
                    shares=volume*100,baseline=1000 if clock.hour==9 else 6000),
                decision=dict(last_price=4.74, action="BUY", badge="BUY", headline="测试",
                              last_pct=0, vol_ratio=1, bias20=0, pct_5d=0))


class SessionTests(TestCase):
    def test_quote_minutes_skip_lunch_and_history_is_unchanged(self):
        for h, m, mins in [(9,52,22), (11,29,119), (13,0,120), (14,50,230)]:
            now = datetime(2026,12,23,h,m)
            ana = sample(now, 12)
            q = market.evaluate_quote_freshness(ana, now_dt=now)
            check = profiles.evaluate(ana, "normal", quote=q)
            self.assertAlmostEqual(check["volume_pace"]["ratio"], .12*240/mins)
            self.assertEqual(check["passed"], mins == 22)
            self.assertFalse(profiles.evaluate(ana, "normal", 29, quote=q)["passed"])
        now = datetime(2026,12,23,9,34)
        ana = sample(now)
        q = market.evaluate_quote_freshness(ana, now_dt=now)
        self.assertFalse(profiles.evaluate(ana, "normal", quote=q)["passed"])
        self.assertFalse(profiles.evaluate(sample(now,0), "normal", quote=q)["passed"])

    def test_boundaries(self):
        for h,m,phase,live in [(9,15,"opening",False),(9,25,"pre_trade",False),
                               (9,30,"morning",True),(11,30,"lunch",False),
                               (13,0,"afternoon",True),(14,30,"late",True),
                               (14,57,"closing",False),(15,0,"closed",False)]:
            now = datetime(2026,12,23,h,m)
            cal = get_trading_phase(now)
            self.assertEqual(cal["phase"], phase)
            self.assertEqual(cal["in_trading_session"], live)
            self.assertEqual(market.evaluate_quote_freshness(sample(now), now_dt=now)["state"] == "live", live)
        now = datetime(2026,12,23,14,56)
        self.assertEqual(market.quote_deadline(market.evaluate_quote_freshness(sample(now), now_dt=now)), "2026-12-23 14:57:00")
        now = datetime(2026,12,23,9,30)
        self.assertNotEqual(market.evaluate_quote_freshness(sample(now-timedelta(minutes=1)),now_dt=now)["state"], "live")

    def test_overnight_skips_holidays_and_unknown_calendar(self):
        win = condition_desk.windows(get_trading_phase(datetime(2026,9,30,20)))
        self.assertEqual(next(w["date"] for w in win if w["selected"]), "2026-10-08")
        self.assertFalse(any(w["live"] for w in win))
        self.assertFalse(any(w["date"] for w in condition_desk.windows(get_trading_phase(datetime(2035,1,1)))))

    def test_manual_validation(self):
        for val in [0, {},dict(single=True,total=40),dict(single=1,total=101),
                    dict(single=25,total=20),dict(single=0,total=20),dict(single=4.5,total=20)]:
            with self.assertRaises(ValueError):
                profiles.manual_limits(val)


class ConditionTests(TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        db = self.db = Database(str(Path(t.name)/"test.db"))
        self.addCleanup(db.close)
        db.adjust_real_account("set",deposited_capital=3000,cash=3000)
        self.time = datetime(2026,12,23,9,52)
        self.ctx = SimpleNamespace(db=db, analyze_symbol=lambda code, **kw: sample(self.time,12,code))
        self.regime = dict(mode="normal",max_pos_pct=40,label="测试")
        clock = patch.object(market,"now_cn",side_effect=lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)

    def screen(self):
        def score(ana, *a, **kw):
            return dict(code=ana["code"],name=ana["name"],is_etf=False,last_price=4.74,action="BUY",
                        market_time=ana["market_time"],last_bar_date=ana["last_bar_date"],bias20=0,
                        reasons=["测试"],source="fixture",score=80)
        with patch.object(recommender,"_collect_candidates",return_value=([dict(code="601668",name="示例")],{})), \
             patch.object(recommender,"_score_candidate",score), \
             patch.object(recommender,"_detect_market_regime",return_value=self.regime):
            return recommender.screen_recommendations(self.ctx,style="ashare_steady",profile="normal",max_budget=3000)

    def test_per_lot_and_copy_revalidation(self):
        before = self.screen()
        self.assertIn("单只上限",before["items"][0]["decision_contract"]["blocked_reason"])
        self.assertFalse(condition_desk.build(self.ctx,before)["ths_cards"])
        self.db.save_risk_config({"real_position_limits":dict(single=30,total=60)})
        screen = self.screen()
        cp = screen["capital_plan"]
        self.assertEqual((cp["single_yuan"],cp["target_max_invest"]),(900,1200))
        self.assertEqual(self.db.get_risk_config()["max_single_pos_pct"],.2)
        desk = condition_desk.build(self.ctx,screen)
        card = desk["ths_cards"][0]
        self.assertEqual(card["qty"],100)
        self.assertEqual(review_plan(self.ctx,"601668",self.regime,profile="normal",style="ashare_steady")["suggested_qty"],100)
        self.assertEqual(condition_desk.verify(self.ctx,screen,desk,card["key"])["code"],"601668")
        self.assertEqual(len(self.db.reviews("condition_check")),1)
        record = condition_desk.verify(self.ctx,screen,desk,card["key"])
        self.assertEqual(len(self.db.list_operation_plans()),1)
        self.assertEqual(self.db.list_operation_plans()[0]["id"],record["plan_id"])
        self.assertEqual(self.db.get_real_account()["cash"],3000)
        self.assertFalse(self.db.list_holdings())
        self.db.save_risk_config({"real_position_limits":None})
        with self.assertRaises(ValueError):
            condition_desk.verify(self.ctx,screen,condition_desk.build(self.ctx,screen),card["key"])
        self.assertFalse(self.screen()["capital_plan"]["suggested_buys"])

    def test_one_lot_cannot_increase_allocation(self):
        self.db.save_risk_config({"real_position_limits":dict(single=40,total=60)})
        self.assertEqual(self.screen()["capital_plan"]["suggested_buys"][0]["suggested_qty"],200)
        self.db.save_risk_config({"real_one_lot":True})
        self.assertEqual(self.screen()["capital_plan"]["suggested_buys"][0]["suggested_qty"],100)
        self.db.save_risk_config({"real_position_limits":None})
        self.assertFalse(self.screen()["capital_plan"]["suggested_buys"])

    def test_expired_card_cannot_create_plan(self):
        self.db.save_risk_config({"real_position_limits":dict(single=30,total=60)})
        screen = self.screen()
        desk = condition_desk.build(self.ctx,screen)
        self.time += timedelta(minutes=6)
        with self.assertRaises(ValueError):
            condition_desk.verify(self.ctx,screen,desk,desk["ths_cards"][0]["key"])
        self.assertEqual(self.db.list_operation_plans(),[])

    def test_hard_limits_preserved(self):
        self.db.save_risk_config({"real_position_limits":dict(single=60,total=80)})
        for cfg in [dict(max_single_order_yuan=475),dict(usable_budget=478,max_single_order_yuan=5000),
                    dict(usable_budget=3000,emergency_stop=True)]:
            self.db.save_risk_config(cfg)
            self.assertFalse(condition_desk.build(self.ctx,self.screen())["ths_cards"])

    def test_draft_only(self):
        for hour,minute in [(9,17),(9,33),(11,31),(14,58),(16,0)]:
            self.time = self.time.replace(hour=hour,minute=minute)
            desk = condition_desk.build(self.ctx,self.screen())
            self.assertTrue(desk["drafts"])
            self.assertNotIn("qty",desk["drafts"][0])
            self.assertFalse(desk["ths_cards"])

    def test_real_sell_quantity_excludes_today(self):
        for day in ("2026-12-22","2026-12-23"):
            self.db.create_or_add_holding(code="600036",name="持仓",is_etf=False,qty=100,price=4.74,bought_date=day)
        desk = condition_desk.build(self.ctx,self.screen())
        self.assertEqual([c["qty"] for c in desk["ths_cards"] if c["kind"] != "BUY_LIMIT"], [100,100])
