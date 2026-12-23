"""v1.9.9 人工决策辅助审查，按目标行为断言。纯内存，无网络、真实账户或模型调用。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import backtest as bt
from backend import llm, market
from backend import recommender as rec
from backend.autotrade import build_ths_condition_cards
from backend.config import calc_fee
from backend.db import Database
from backend.indicators import compute_indicators
from backend.monitor import HoldingMonitor
from backend.server import make_handler

A, B = "600036", "600000"
NOW = datetime(2026, 12, 23, 13, 34)
TODAY = NOW.date().isoformat()
REG = dict(mode="caution", label="test", max_pos_pct=40)


def item(c=A, **kw):
    return dict(
        dict(
            code=c,
            name="合成" + c,
            is_etf=False,
            last_price=10.0,
            stop_loss=9.7,
            target_price=10.5,
            lot_cost=1005.0,
            score=75,
            action="BUY",
            badge="绿灯",
            reasons=["fixture"],
            source="fixture",
            last_bar_date=TODAY,
            market_time=TODAY + " 13:33:00",
            ret_60d_pct=1.5,
            hard_veto=False,
        ),
        **kw,
    )


def quote(price=10, day=TODAY, pct=0):
    return dict(
        code=A,
        name="合成",
        is_etf=False,
        source="fixture",
        last_bar_date=day,
        market_time=day + " 13:33:00",
        decision=dict(
            last_price=price,
            last_pct=pct,
            bias20=0.0,
            action="WAIT",
            badge="等待",
            headline="等待",
            pct_5d=0.0,
            vol_ratio=1.0,
        ),
        indicators={},
    )


def bars(n=75):
    return [
        dict(
            time=str((NOW - timedelta(days=n - 1 - i)).date()),
            open=10.0,
            close=10.0,
            high=10.0,
            low=10.0,
            volume=1000.0,
            amount=10000.0,
            pct=0.0,
        )
        for i in range(n)
    ]


class Focus(TestCase):
    def setUp(self):
        for p in (
            patch("socket.socket.connect", side_effect=AssertionError("offline")),
            patch("backend.market.now_cn", return_value=NOW),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(
            db=self.db, analyze_symbol=Mock(return_value=quote())
        )
        self.db.adjust_real_account("set", deposited_capital=20000, cash=20000)
        self.db.save_risk_config(
            dict(
                max_single_pos_pct=0.20,
                usable_budget=20000,
                auto_strategy="ashare_steady",
            )
        )

    def hold(self, qty=200):
        self.db.create_or_add_holding(
            code=A,
            name="合成",
            is_etf=False,
            price=10.0,
            qty=qty,
            stop_loss=9.7,
            account_type="real",
        )

    def plan(self, *items):
        return rec.build_daily_capital_plan(self.ctx, list(items), REG)

    def api(self):
        req = object.__new__(make_handler(self.ctx))
        req.path = "/api/holdings"
        req._send_json = Mock()
        with patch("backend.server._detect_market_regime", return_value=REG):
            req.do_GET()
        result = req._send_json.call_args.args[0]
        self.assertTrue(result["ok"], result)
        return result["items"][0]["coach"]

    def test_H01_unknown_mark(self):
        self.hold()
        self.ctx.analyze_symbol.side_effect = TimeoutError()
        r = self.plan(item(B))
        h = r["existing_holdings_actions"][0]
        print(
            "H01",
            h["coach_badge"],
            h["last_price"],
            r["total_assets"],
            r["planned_spend"],
        )
        self.assertFalse(r["suggested_buys"])

    def test_H02_snapshot_overwrite(self):
        self.hold()
        self.ctx.analyze_symbol.return_value = quote(8.0)
        self.api()
        first = self.db.list_real_equity_snapshots()[0]
        self.ctx.analyze_symbol.side_effect = TimeoutError()
        c = self.api()
        second = self.db.list_real_equity_snapshots()[0]
        print("H02", first["total_assets"], second["total_assets"], c["coach_badge"])
        self.assertEqual(first["total_assets"], second["total_assets"])

    def test_H03_cash_zero(self):
        self.hold()
        self.db.adjust_real_account("set", cash=0, deposited_capital=20000)
        self.ctx.analyze_symbol.return_value = quote(10.3)
        c = self.api()
        m = HoldingMonitor(self.ctx).run_checkup()["items"][0]
        print(
            "H03",
            self.db.get_real_account()["cash"],
            c["coach_action"],
            c["coach_detail"],
            m["coach_action"],
        )
        self.assertNotIn("ADD_POSITION", [c["coach_action"], m["coach_action"]])

    def test_H04_losing_position(self):
        self.hold()
        self.ctx.analyze_symbol.return_value = quote(9.9)
        r = self.plan(item(A, last_price=9.9, lot_cost=995))
        h = r["existing_holdings_actions"][0]
        print(
            "H04",
            h["net_pnl"],
            h["one_line_action"],
            [(i["code"], i["suggested_qty"]) for i in r["suggested_buys"]],
        )
        self.assertFalse(r["suggested_buys"])

    def test_H05_position_cap(self):
        r = self.plan(item())
        print(
            "H05",
            r["total_assets"],
            r["planned_spend"],
            r["suggested_buys"][0]["suggested_qty"],
        )
        self.assertLessEqual(r["planned_spend"], 4000)

    def test_H06_stale_buy(self):
        bad = item(is_stale=True, quote_quality="stale")
        r = self.plan(bad)
        with patch(
            "backend.autotrade.screen_recommendations", return_value={"items": [bad]}
        ):
            cards = build_ths_condition_cards(self.ctx)
        print("H06", r["planned_spend"], [(c["kind"], c["qty"]) for c in cards])
        self.assertFalse(
            r["suggested_buys"] or any(c["kind"] == "BUY_LIMIT" for c in cards)
        )

    def test_H07_real_fees(self):
        cfg = dict(broker_fee_profile="custom", stock_min_commission=12.0)
        self.db.save_risk_config(cfg)
        r = self.plan(item())["suggested_buys"][0]
        expected = calc_fee(
            r["suggested_qty"] * r["price"],
            "BUY",
            False,
            risk_cfg=self.db.get_risk_config(),
        )
        print("H07", r["buy_fee"], expected)
        self.assertEqual(r["buy_fee"], expected)

    def test_H08_veto_control(self):
        self.assertEqual(self.plan(item(hard_veto=True))["planned_spend"], 0)

    def test_H09_previous_day_alert(self):
        self.hold()
        self.ctx.analyze_symbol.return_value = quote(9.4, "2026-12-22")
        r = HoldingMonitor(self.ctx).run_checkup()
        print(
            "H09",
            r["checked_holdings"],
            r["failed_holdings"],
            [a["key"] for a in r["alerts"]],
        )
        self.assertEqual(r["failed_holdings"], 1)

    def test_H10_monitor_peak(self):
        self.hold(500)
        m = HoldingMonitor(self.ctx)
        self.ctx.analyze_symbol.return_value = quote(10.40)
        m.run_checkup()
        high = self.db.list_holdings()[0]["peak_price"]
        self.ctx.analyze_symbol.return_value = quote(10.22)
        action = m.run_checkup()["items"][0]["coach_action"]
        self.db.update_holding_stop_loss(
            self.db.list_holdings()[0]["id"], 9.7, peak_price=10.4
        )
        control = m.run_checkup()["items"][0]["coach_action"]
        print("H10", high, action, control)
        self.assertEqual(action, control)

    def test_H11_fresh_stop_control(self):
        self.hold()
        self.ctx.analyze_symbol.return_value = quote(9.6)
        r = HoldingMonitor(self.ctx).run_checkup()
        self.assertEqual(r["items"][0]["coach_action"], "STOP_LOSS")

    def test_H12_alert_reentry(self):
        self.hold()
        m = HoldingMonitor(self.ctx)
        with (
            patch.object(
                self.db,
                "get_datasource_config",
                return_value={"notify_webhook_url": "test"},
            ),
            patch(
                "backend.monitor.send_webhook_notification", return_value={"ok": True}
            ) as send,
        ):
            for px in [9.6, 9.6, 10, 9.3]:
                self.ctx.analyze_symbol.return_value = quote(px)
                m.run_checkup(push_webhook=True, only_new_alerts=True)
            print("H12", send.call_count)
            self.assertEqual(send.call_count, 2)

    def picks(self, content):
        s = dict(
            style="ashare_steady",
            style_label="test",
            asset_type="stock",
            items=[item(), item(B)],
            usable_budget=3000,
        )
        with (
            patch.object(llm, "screen_recommendations", return_value=s),
            patch.object(llm, "call_llm", return_value=dict(ok=True, content=content)),
        ):
            llm.ai_pick_recommendations(self.ctx)
        return [p["code"] for p in self.db.list_ai_pick_history()[0]["picks"]]

    def test_H13_ai_abstains(self):
        saved = self.picks("今日无合格标的，建议空仓。")
        print("H13", saved)
        self.assertEqual(saved, [])

    def test_H14_ai_exclusion(self):
        saved = self.picks("明确排除 600036 。唯一入选 600000 。")
        print("H14", saved)
        self.assertEqual(saved, [B])

    def test_H15_dual_negation(self):
        r = llm.synthesize_dual_consensus(
            "不看多，建议等待。", "风险尚未解除，不予放行。"
        )
        print("H15", r["consensus_action"])
        self.assertNotEqual(r["consensus_action"], "BUY")

    def test_H16_dual_veto_control(self):
        self.assertEqual(
            llm.synthesize_dual_consensus("看多", "放行", hard_veto=True)[
                "consensus_action"
            ],
            "REJECT",
        )

    def test_H17_missing_performance(self):
        self.picks("今日入选 600036 。")
        with patch.object(llm, "fetch_batch_quotes", side_effect=TimeoutError()):
            p = llm.evaluate_ai_pick_history(self.ctx)[0]["picks"][0]
        print("H17", p["entry_price"], p.get("current_price"), p.get("change_pct"))
        self.assertIsNone(p.get("change_pct"))

    def test_H18_ai_negative(self):
        r = llm._postprocess_ai_decision("当前风险过大，不建议试仓买入。")
        print("H18", r["verdict"])
        self.assertNotEqual(r["verdict"], "试仓买入")

    def screen(self, candidates, fail=False, budget=None, style="sequoia"):
        self.ctx.analyze_symbol.side_effect = (
            TimeoutError() if fail else lambda c, **kw: dict(code=c, name="fake")
        )
        with (
            patch.object(
                rec,
                "_collect_candidates",
                return_value=([{"code": c} for c in candidates], {}),
            ),
            patch.object(rec, "_detect_market_regime", return_value=REG),
            patch.object(
                rec,
                "_score_candidate",
                side_effect=lambda a, *args, **kw: item(a["code"]),
            ),
        ):
            return rec.screen_recommendations(self.ctx, style=style, max_budget=budget)

    def test_H19_no_coverage(self):
        r = self.screen([A, B], True)
        print(
            "H19",
            r["scanned_count"],
            r.get("failed_count"),
            r["capital_plan"]["hold_cash_reason"],
        )
        self.assertEqual(r.get("failed_count"), 2)

    def test_H20_ties(self):
        r = self.screen([A, B])
        print("H20", [(i["rps"], i["score"]) for i in r["items"]])
        self.assertFalse(
            any("RPS强势" in i.get("sequoia_tags", []) for i in r["items"])
        )

    def test_H21_explicit_budget(self):
        r = self.screen([A], budget=1500)
        print(
            "H21",
            r["usable_budget"],
            r["items"][0]["affordable_lots"],
            r["capital_plan"]["planned_spend"],
        )
        self.assertLessEqual(r["capital_plan"]["planned_spend"], 1500)

    def test_H22_source_timestamp_mismatch(self):
        qt = [""] * 31
        qt[30] = "20261223133300"
        with patch.object(
            market,
            "_http_get_json",
            return_value={
                "data": {
                    "sh600036": {
                        "qt": {"sh600036": qt},
                        "qfqday": [["2026-12-22", "10", "10", "10", "10", "1000"]],
                    }
                }
            },
        ):
            r = market._fetch_tencent_daily_klines(A, 240)
        print(
            "H22", r["last_bar_date"], r["market_time"], market.is_executable_quote(r)
        )
        self.assertFalse(market.is_executable_quote(r)[0])

    def test_H23_score_stale(self):
        ana = quote()
        ana.update(bars=bars(), indicators=compute_indicators(bars()), is_stale=True)
        ana["decision"].update(action="BUY", badge="绿灯")
        r = rec._score_candidate(ana, "ashare_steady", None, {}, REG)
        print("H23", r["is_stale"], r["action"], self.plan(r)["planned_spend"])
        self.assertFalse(self.plan(r)["suggested_buys"])

    def test_H24_flat_indicator_control(self):
        x = compute_indicators(bars())
        self.assertIsNone(x["ma60"][58])
        self.assertEqual(x["ma60"][59], 10)
        self.assertEqual(x["macd"]["hist"][-1], 0.0)
        self.assertEqual(x["vol_ratio"][-1], 1.0)

    def test_H25_rotation_signal_price(self):
        seq = bars(81)
        with patch.object(
            rec, "fetch_klines", return_value=dict(bars=seq, name="fixture")
        ):
            r = rec._run_etf_rotation_backtest(self.ctx)
        first = min(r["recent_trades"], key=lambda t: t["entry_date"])
        print("H25", seq[60]["time"], first["entry_date"], first["entry_price"])
        self.assertGreater(first["entry_date"], seq[60]["time"])

    def test_H26_rotation_drawdown(self):
        seq = bars(81)
        seq[62].update(low=8.0, open=8.0, close=8.0)
        with patch.object(
            rec, "fetch_klines", return_value=dict(bars=seq, name="fixture")
        ):
            r = rec._run_etf_rotation_backtest(self.ctx)
        print("H26", r["trade_count"], r["max_drawdown_pct"])
        self.assertGreaterEqual(r["max_drawdown_pct"], 9.99)

    def back(self, volume=1000):
        seq = bars()
        seq[60].update(close=10.1, high=10.1, pct=1.0)
        seq[61].update(volume=volume, open=10.3, high=10.3)
        return seq, bt.run_portfolio_backtest(
            {A: dict(name="fixture", is_etf=False, bars=seq)}
        )

    def test_H27_next_open_control(self):
        seq, r = self.back()
        rows = r.get("trades", []) or r.get("recent_trades", []) or r["open_positions"]
        print(
            "H27",
            r["entry_filled_count"],
            rows[0]["entry_date"],
            rows[0]["entry_price"],
        )
        self.assertEqual(
            (rows[0]["entry_date"], rows[0]["entry_price"]), (seq[61]["time"], 10.3)
        )

    def test_H28_halt_control(self):
        _, r = self.back(0)
        self.assertEqual(r["entry_filled_count"], 0)

    def test_H29_volume_missing(self):
        _, r = self.back(None)
        print("H29", r["entry_filled_count"])
        self.assertEqual(r["entry_filled_count"], 0)

    def makeplan(self, action="BUY", budget=500):
        q = quote()
        q["decision"].update(action=action, badge=action)
        self.ctx.analyze_symbol.return_value = q
        req = object.__new__(make_handler(self.ctx))
        req.path = "/api/plans/generate"
        req._send_json = Mock()
        req._read_json_body = Mock(return_value=dict(code=A, budget=budget))
        req.do_POST()
        r = req._send_json.call_args.args[0]
        self.assertTrue(r["ok"], r)
        return r["plan"]

    def test_H30_zero_lot_instruction(self):
        plan = self.makeplan()
        print(
            "H30", plan["suggested_qty"], plan["budget_warning"], plan["scenario_flat"]
        )
        self.assertNotIn("买 100 股", plan["scenario_flat"])

    def test_H31_red_plan(self):
        plan = self.makeplan("FORBID", 5000)
        print("H31", plan["daily_action"], plan["suggested_qty"], plan["live_status"])
        self.assertNotEqual(plan["live_status"]["code"], "IN_BUY_ZONE")

    def test_H32_sell_instruction(self):
        plan = self.makeplan("SELL", 5000)
        print("H32", plan["daily_action"], plan["scenario_flat"])
        self.assertNotIn("按纪律买", plan["scenario_flat"])

    def test_H33_too_short_strength(self):
        from backend.indicators import detect_sequoia_signals

        seq = bars(25)
        seq[0].update(close=8.0, open=8.0, high=8.0, low=8.0)
        r = detect_sequoia_signals(seq)
        print("H33", len(seq), r["ret_60d_pct"])
        self.assertIsNone(r.get("ret_60d_pct"))

    def test_H34_signal_window_control(self):
        seq = bars()
        seq[-1].update(high=12.0, close=11.0)
        ind = compute_indicators(seq)
        self.assertEqual(ind["resist20"], 10.0)
        self.assertEqual(ind["pct_5d"], 10.0)

    def test_H35_drawdown_conflict(self):
        self.db.adjust_real_account("set", cash=18000, deposited_capital=20000)
        green = item()
        plan = self.plan(green)
        self.assertFalse(plan["suggested_buys"])
        with patch(
            "backend.autotrade.screen_recommendations",
            return_value=dict(items=[green], capital_plan=plan),
        ):
            cards = build_ths_condition_cards(self.ctx)
        print("H35", plan["hold_cash_reason"], [(c["kind"], c["qty"]) for c in cards])
        self.assertFalse(any(c["kind"] == "BUY_LIMIT" for c in cards))

    def test_H36_failed_notification_retry_control(self):
        self.hold()
        m = HoldingMonitor(self.ctx)
        self.ctx.analyze_symbol.return_value = quote(9.4)
        with (
            patch.object(
                self.db,
                "get_datasource_config",
                return_value={"notify_webhook_url": "test"},
            ),
            patch(
                "backend.monitor.send_webhook_notification",
                side_effect=[{"ok": False}, {"ok": True}],
            ) as send,
        ):
            for _ in range(3):
                m.run_checkup(push_webhook=True, only_new_alerts=True)
            self.assertEqual(send.call_count, 2)

    def test_H37_tracked_price_gap(self):
        history = [dict(code=A, is_etf=False, entry_price=10.0, hs300_entry=4.0)]
        with (
            patch.object(self.db, "list_recommendations", return_value=history),
            patch.object(rec, "fetch_batch_quotes", side_effect=TimeoutError()),
        ):
            r = rec.evaluate_tracked_recommendations(self.ctx)
        print("H37", r["summary"], r["items"][0].get("current_price"))
        self.assertIsNone(r["items"][0].get("net_return_pct"))

    def test_H38_benchmark_missing(self):
        history = [dict(code=A, is_etf=False, entry_price=10.0, hs300_entry=4.0)]
        with (
            patch.object(self.db, "list_recommendations", return_value=history),
            patch.object(rec, "fetch_batch_quotes", return_value={A: {"price": 11.0}}),
        ):
            r = rec.evaluate_tracked_recommendations(self.ctx)
        print("H38", r["items"][0])
        self.assertIsNone(r["items"][0].get("excess_pct"))

    def test_H39_tracked_control(self):
        history = [dict(code=A, is_etf=False, entry_price=10.0, hs300_entry=4.0)]
        with (
            patch.object(self.db, "list_recommendations", return_value=history),
            patch.object(
                rec,
                "fetch_batch_quotes",
                return_value={A: {"price": 11.0}, "510300": {"price": 4.2}},
            ),
        ):
            p = rec.evaluate_tracked_recommendations(self.ctx)["items"][0]
        print("H39", p["net_return_pct"], p["hs300_return_pct"], p["excess_pct"])
        self.assertEqual(p["hs300_return_pct"], 5.0)
        self.assertAlmostEqual(p["excess_pct"], p["net_return_pct"] - 5.0, places=2)

    def test_H40_live_plan_no_price_control(self):
        from backend.strategy import evaluate_plan_live_status

        self.assertEqual(
            evaluate_plan_live_status(self.makeplan("BUY", 5000), 0)["code"], "UNKNOWN"
        )

    def test_H41_stale_cached_from_scan(self):
        from backend.autotrade import AutoTradeEngine
        from backend.broker import PaperBroker

        self.ctx.paper = PaperBroker(self.db)
        engine = AutoTradeEngine(self.ctx)
        engine._notify = Mock()
        with patch(
            "backend.autotrade.screen_recommendations",
            return_value={"items": [item(is_stale=True, quote_quality="stale")]},
        ):
            r = engine.run_tick(analyze_fn=lambda _: quote())
            cards = engine.get_status()["ths_cards"]
        events = [a["event"] for a in r["actions"]]
        print("H41", events, [(i["kind"], i["qty"]) for i in cards])
        self.assertIn("STALE", events)
        self.assertFalse(any(i["kind"] == "BUY_LIMIT" for i in cards))

    def test_H42_screen_manual_cache(self):
        r = self.screen([A], budget=5000, style="ashare_steady")
        self.assertEqual(r["items"][0]["action"], "BUY")
        cards = build_ths_condition_cards(self.ctx, refresh_screener=False)
        print("H42", r["style"], len(r["items"]), len(cards))
        self.assertTrue(any(i["kind"] == "BUY_LIMIT" for i in cards))
