# -*- coding: utf-8 -*-
"""Stock Pilot 0273fd1 增量审查（G01-G26 + M02）。
独立运行，合成行情、隔离数据库、模拟柜台。没有实际下单或联网操作。
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import etf_data as ef
from backend import market
from backend.autotrade import AutoTradeEngine
from backend.broker import PaperBroker
from backend.db import Database

NOW = datetime(2026, 12, 23, 13, 34)
TODAY = "2026-12-23"
A = "600036"
B = "600000"


def stock(c):
    return dict(code=c, name="测试" + c, is_etf=False)


def quote(c, day=TODAY):
    return dict(
        **stock(c),
        source="fixture",
        last_bar_date=day,
        decision=dict(
            last_price=10.0,
            action="BUY",
            headline="test",
            last_pct=0.0,
            bias20=0.0,
            vol_ratio=1.0,
            pct_5d=0.0,
            badge="BUY",
        ),
    )


class V196Review(TestCase):
    def setUp(self):
        for p in (
            patch("socket.socket.connect", side_effect=AssertionError("offline")),
            patch("backend.market.now_cn", return_value=NOW),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "test.sqlite")
        self.qmt = Mock()
        self.qmt.place_order.return_value = dict(
            ok=True, status="submitted", detail={"order_id": 101}
        )
        self.open_db()

    def open_db(self):
        self.db = Database(self.path)
        self.ctx = SimpleNamespace(db=self.db, paper=PaperBroker(self.db), qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()

    def tearDown(self):
        self.db.close()

    def configure(self, cap=5):
        self.db.save_risk_config(
            dict(
                auto_strategy="watchlist",
                auto_max_daily_buys=cap,
                broker_mode="qmt",
                qmt_bridge_url="https://mock.invalid",
            )
        )
        self.db.adjust_real_account("set", cash=20000, deposited_capital=20000)

    def run_scan(self, *codes, fn=quote):
        with patch.object(
            self.db, "list_watchlist", return_value=[stock(c) for c in codes]
        ):
            return self.engine.run_tick(analyze_fn=fn)

    def condition(self, c=A, mode="paper"):
        return self.db.add_condition_order(
            {
                **stock(c),
                "side": "BUY",
                "broker_mode": mode,
                "order_type": "BUY_LIMIT",
                "trigger_price": 10.0,
                "qty": 100,
            }
        )

    def tick(self, fn=quote):
        return self.engine.run_tick(include_strategy=False, analyze_fn=fn)

    def buy(self, price=10):
        self.db.save_risk_config(dict(duplicate_cooldown_sec=0))
        result = self.ctx.paper.place_order(
            **stock(A), side="BUY", qty=100, price=price
        )
        self.assertTrue(result["ok"], str(result))

    def submit(self, label, reply, repeat=1, codes=(A, B)):
        import io

        from backend.broker import QMTBridgeBroker

        self.configure(5)
        self.db.adjust_real_account("set", cash=4000, deposited_capital=20000)
        self.ctx.qmt = QMTBridgeBroker(self.db)
        reqs = []

        def transport(req, timeout):
            payload = json.loads(req.data)
            reqs.append(payload)
            return io.BytesIO(json.dumps(reply(payload, len(reqs))).encode())

        with patch("backend.broker.urllib.request.urlopen", side_effect=transport):
            for _ in range(repeat):
                self.run_scan(*codes)
        sent = sum(o["qty"] * o["price"] for o in reqs)
        print(
            label,
            "requests",
            [(o["code"], o["qty"]) for o in reqs],
            "sum",
            sent,
            "cash",
            self.db.get_real_account()["cash"],
            "reserved",
            self.db.get_reserved_buy_amount("qmt"),
            "intents",
            [
                (i["status"], i["filled_qty"], i["remaining_qty"])
                for i in self.db.list_order_intents()
            ],
        )
        self.assertGreater(len(reqs), 0)
        return reqs, sent

    def test_G01_filled_cash(self):
        _, sent = self.submit(
            "G01",
            lambda p, i: dict(ok=True, dry_run=False, filled_qty=p["qty"], order_id=i),
        )
        self.assertLessEqual(sent, 4000)

    def test_G02_partial_cash(self):
        _, sent = self.submit(
            "G02",
            lambda p, i: dict(
                ok=True, dry_run=False, filled_qty=200 if i == 1 else 0, order_id=i
            ),
        )
        self.assertLessEqual(sent, 4000)

    def test_G03_pending_control(self):
        _, sent = self.submit(
            "G03", lambda p, i: dict(ok=True, dry_run=False, order_id=i)
        )
        self.assertLessEqual(sent, 4000)

    def test_G04_missing_dry_run(self):
        reqs, _ = self.submit("G04", lambda p, i: dict(ok=True, order_id=i), 2, (A,))
        self.assertEqual(len(reqs), 1)
        self.assertEqual(self.db.list_order_intents()[0]["status"], "uncertain")

    def test_G05_empty_response_object(self):
        reqs, _ = self.submit("G05", lambda p, i: {}, 2, (A,))
        self.assertEqual(len(reqs), 1)
        self.assertEqual(self.db.list_order_intents()[0]["status"], "uncertain")

    def test_G06_timeout_control(self):
        def fail(p, i):
            raise TimeoutError("timeout")

        reqs, _ = self.submit("G06", fail, 2, (A,))
        self.assertEqual(len(reqs), 1)
        self.assertEqual(self.db.list_order_intents()[0]["status"], "uncertain")

    def test_G07_cross_close(self):
        self.configure()
        self.condition(mode="qmt")
        phase = [True]

        def fetch(c):
            phase[0] = False
            result = quote(c)
            result["market_time"] = TODAY + " 13:33:00"
            return result

        with patch(
            "backend.autotrade.is_cn_trading_time", side_effect=lambda: phase[0]
        ) as check:
            r = self.engine.run_tick(
                include_strategy=False, analyze_fn=fetch, enforce_trading_hours=True
            )
        print("G07", phase, check.call_count, r["actions"])
        self.assertFalse(phase[0])
        self.qmt.place_order.assert_not_called()

    def test_G08_tencent_daily_time(self):
        from backend.server import AppContext

        rows = [
            [str((NOW - timedelta(days=69 - i)).date()), "10", "10", "10", "10", "1000"]
            for i in range(70)
        ]
        qt = [""] * 31
        qt[1] = "测试"
        qt[30] = "20261223093100"
        fixture = dict(data={"sh600036": {"qfqday": rows, "qt": {"sh600036": qt}}})
        with patch.object(market, "_http_get_json", return_value=fixture):
            data = market._fetch_tencent_daily_klines(A, 240)
        self.condition()
        with (
            patch("backend.server.fetch_klines", return_value=data),
            patch("backend.server.evaluate_stock", return_value=quote(A)["decision"]),
        ):
            q = AppContext.analyze_symbol(self.ctx, A)
            r = self.tick(lambda c: q)
        print(
            "G08",
            qt[30],
            data.get("market_time"),
            q.get("market_time"),
            market.is_executable_quote(q),
            r["actions"],
        )
        self.assertFalse(self.db.list_orders())

    def test_G09_bad_time(self):
        q = quote(A)
        q["market_time"] = "not-a-time"
        print("G09", market.is_executable_quote(q))
        self.assertFalse(market.is_executable_quote(q)[0])

    def test_G10_withdraw_cache(self):
        from backend.autotrade import build_ths_condition_cards

        self.configure()
        item = dict(**stock(A), action="BUY", last_price=10.0)
        with patch(
            "backend.autotrade.screen_recommendations", return_value={"items": [item]}
        ) as screen:
            cards = build_ths_condition_cards(self.ctx)
            self.assertTrue(any(c["kind"] == "BUY_LIMIT" for c in cards), cards)
            self.db.adjust_real_account("set", cash=0, deposited_capital=20000)
            cached = build_ths_condition_cards(self.ctx, refresh_screener=False)
            print(
                "G10",
                screen.call_count,
                self.db.get_real_account()["cash"],
                [(c["code"], c["qty"]) for c in cached],
            )
        self.assertFalse(any(c["kind"] == "BUY_LIMIT" for c in cached))

    def sh(self, label, variant):
        def page(code, date, total):
            return json.dumps(
                dict(
                    pageHelp=dict(total=total, pageCount=2),
                    result=[dict(SEC_CODE=code, STAT_DATE=date, TOT_VOL=200)],
                )
            )

        p = [
            page("510300", TODAY, 2),
            page(
                "510500",
                "2026-12-22" if variant == "date" else TODAY,
                3 if variant == "total" else 2,
            ),
        ]
        with patch.object(ef, "_http_get_text", side_effect=p):
            r = ef.fetch_etf_shares_sh(self.db)
        print(
            label,
            {
                k: r.get(k)
                for k in [
                    "ok",
                    "trade_date",
                    "mixed_dates",
                    "complete",
                    "count",
                    "declared_total",
                ]
            },
        )
        return r["ok"] and r.get("complete")

    def test_G11_sh_mixed(self):
        self.assertFalse(self.sh("G11", "date"))

    def test_G12_sh_count(self):
        self.assertFalse(self.sh("G12", "total"))

    def test_G13_sh_control(self):
        self.assertTrue(self.sh("G13", "normal"))

    def test_G14_sz_missing_metadata(self):
        def block(meta, code):
            return json.dumps(
                [
                    dict(
                        metadata=meta,
                        data=[dict(sys_key=code, dqgm=123, jjjcurl="test")],
                    )
                ]
            )

        with patch.object(
            ef,
            "_http_get_text",
            side_effect=[
                block(dict(subname=TODAY, recordcount=2, pagecount=2), "159915"),
                block({}, "159916"),
            ],
        ):
            r = ef.fetch_etf_shares_sz(self.db)
        print(
            "G14",
            r.get("trade_date"),
            r.get("count"),
            r.get("complete"),
            r.get("error"),
        )
        self.assertFalse(r["ok"] and r.get("complete"))

    def test_G15_pcf_duplicate(self):
        comp = "<Component><InstrumentID>600036</InstrumentID><Quantity>100</Quantity></Component>"
        xml = (
            "<Doc><TradingDay>20261223</TradingDay><FundInstrumentID>510300</FundInstrumentID><RecordNumber>2</RecordNumber>"
            + comp
            + comp
            + "</Doc>"
        )
        with patch.object(ef, "_http_get_text", return_value=xml):
            r = ef.fetch_etf_pcf(self.db, "510300", trade_date=TODAY)
        print("G15", r["ok"], r.get("constituent_count"))
        self.assertFalse(r["ok"])

    def test_G16_pcf_missing_identity_and_date(self):
        with patch.object(
            ef,
            "_http_get_text",
            return_value=json.dumps({"constituents": [{"code": A, "quantity": 100}]}),
        ) as get:
            r = ef.fetch_etf_pcf(self.db, "510300")
            rr = ef.fetch_etf_pcf(self.db, "510300")
        print("G16", r["ok"], r.get("code"), r.get("trade_date"), get.call_count)
        self.assertFalse(rr["ok"])

    def test_G17_unknown_owner_is_not_dead(self):
        import os

        self.condition()
        cid = self.db.list_condition_orders()[0]["id"]
        self.assertIsNotNone(self.db.claim_condition_order(cid, expected_mode="paper"))
        self.db.update_condition_order(
            cid, {"claimed_by": f"{os.getpid() + 100}:other"}
        )
        with patch(
            "backend.db.os.kill", side_effect=OSError("process probe unavailable")
        ) as probe:
            other = Database(self.path)
            try:
                state = other.list_condition_orders()[0]["status"]
                print("G17", probe.call_count, state)
                self.assertNotEqual(state, "active")
            finally:
                other.close()

    def test_G18_existing_holding(self):
        import io

        from backend.broker import QMTBridgeBroker

        self.configure()
        self.db.save_risk_config({"max_single_pos_pct": 0.20})
        self.ctx.qmt = QMTBridgeBroker(self.db)
        self.db.create_or_add_holding(
            **stock(A), qty=400, price=10, account_type="real"
        )
        self.condition(mode="qmt")
        with patch(
            "backend.broker.urllib.request.urlopen",
            return_value=io.BytesIO(b'{"ok":true,"dry_run":false,"order_id":123}'),
        ) as send:
            r = self.tick()
        print(
            "G18",
            self.db.list_holdings()[0]["qty"],
            self.db.get_real_account()["deposited_capital"],
            self.db.get_risk_config()["max_single_pos_pct"],
            r["actions"],
        )
        send.assert_not_called()

    def test_G19_qmt_uses_paper_position(self):
        self.buy()
        self.configure()
        r = self.run_scan(A)
        print(
            "G19", self.db.get_position(A)["qty"], self.db.list_holdings(), r["actions"]
        )
        self.qmt.place_order.assert_called_once()

    def test_G20_paper_loss_isolation(self):
        self.configure()
        self.condition(mode="qmt")
        import io

        from backend.broker import QMTBridgeBroker

        self.ctx.qmt = QMTBridgeBroker(self.db)
        with (
            patch.object(
                self.db, "get_daily_realized_pnl", return_value=-1000
            ) as paper_pnl,
            patch(
                "backend.broker.urllib.request.urlopen",
                return_value=io.BytesIO(b'{"ok":true,"dry_run":false,"order_id":123}'),
            ),
        ):
            r = self.tick()
        print("G20", paper_pnl.call_count, r["actions"])
        paper_pnl.assert_not_called()

    def test_G21_explicit_retry_exact(self):
        self.configure()
        self.qmt.place_order.side_effect = [
            dict(ok=False, status="rejected", error="explicit reject"),
            dict(ok=True, status="submitted", detail={"order_id": 789}),
        ]
        for _ in range(3):
            self.run_scan(A)
        rows = self.db.list_order_intents()
        print("G21", [(i["status"], i["intent_key"]) for i in rows])
        self.assertEqual(self.qmt.place_order.call_count, 2)
        self.assertEqual(sorted(i["status"] for i in rows), ["rejected", "submitted"])
        self.assertEqual(len(set(i["intent_key"] for i in rows)), 2)

    def test_G22_request_types_and_closed(self):
        from backend.server import make_handler

        self.configure()
        self.condition(mode="qmt")
        self.ctx.autotrade = self.engine
        self.engine.get_status = Mock(return_value={})
        self.ctx.analyze_symbol = lambda c, **kw: quote(c)
        for payload in [
            dict(allow_after_hours="false"),
            dict(include_strategy=1),
            dict(include_strategy=False, allow_after_hours=True),
        ]:
            request = object.__new__(make_handler(self.ctx))
            request.path = "/api/autotrade/run-now"
            request._read_json_body = Mock(return_value=payload)
            request._send_json = Mock()
            with patch("backend.autotrade.is_cn_trading_time", return_value=False):
                request.do_POST()
            args, kw = request._send_json.call_args
            print("G22", payload, kw, args[0].get("status_code"))
            if payload.get("allow_after_hours") is True:
                self.assertEqual(args[0]["status_code"], "outside_trading_hours")
            else:
                self.assertEqual(kw.get("status"), 400)
        self.qmt.place_order.assert_not_called()

    def test_G23_post_write_protection(self):
        self.configure()
        self.db.adjust_real_account("set", cash=4000, deposited_capital=20000)
        with patch.object(
            self.db, "upsert_order_intent", side_effect=OSError("post write")
        ):
            self.run_scan(A)
        self.db.close()
        self.open_db()
        self.run_scan(A, B)
        rows = self.db.list_order_intents()
        print(
            "G23",
            [(i["status"], i["est_amount"]) for i in rows],
            self.qmt.place_order.call_count,
        )
        self.assertEqual(len(rows), 1)
        self.assertGreater(self.db.get_reserved_buy_amount("qmt"), 3000)
        self.qmt.place_order.assert_called_once()

    def test_G24_unknown_pcf_date_with_identity(self):
        xml = "<Doc><FundInstrumentID>510300</FundInstrumentID><RecordNumber>1</RecordNumber><Component><InstrumentID>600036</InstrumentID><Quantity>100</Quantity></Component></Doc>"
        with patch.object(ef, "_http_get_text", return_value=xml) as get:
            r = ef.fetch_etf_pcf(self.db, "510300")
            rr = ef.fetch_etf_pcf(self.db, "510300")
        print("G24", r["ok"], r.get("code"), repr(r.get("trade_date")), get.call_count)
        self.assertFalse(rr["ok"])

    def test_G25_reference_card_producer(self):
        from backend.autotrade import build_ths_condition_cards

        self.configure()
        self.db.save_risk_config(
            dict(auto_strategy="ashare_steady", broker_mode="paper")
        )
        item = dict(
            **stock(A),
            source="fixture",
            last_bar_date=TODAY,
            action="BUY",
            last_price=10.0,
        )
        with patch(
            "backend.autotrade.screen_recommendations", return_value={"items": [item]}
        ) as screen:
            self.engine.run_tick(analyze_fn=quote)
            before = screen.call_count
            cards = self.engine.get_status()["ths_cards"]
            self.assertEqual(screen.call_count, before)
            control = build_ths_condition_cards(self.ctx, refresh_screener=True)
            self.assertTrue(any(c["kind"] == "BUY_LIMIT" for c in control))
            print(
                "G25",
                "scan_calls",
                before,
                "status_cards",
                len(cards),
                "direct_refresh",
                len(control),
            )
            self.assertGreater(before, 0)
            self.assertTrue(any(c["kind"] == "BUY_LIMIT" for c in cards))

    def test_G26_screener_no_action_count(self):
        self.configure()
        self.db.save_risk_config(dict(auto_strategy="ashare_steady"))
        items = [
            dict(
                **stock(c),
                source="fixture",
                last_bar_date=TODAY,
                action="WAIT",
                last_price=10.0,
            )
            for c in [A, B]
        ]
        with patch(
            "backend.autotrade.screen_recommendations", return_value={"items": items}
        ):
            self.engine.run_tick(analyze_fn=quote)
        row = self.db.list_autotrade_runs()[0]
        self.qmt.place_order.assert_not_called()
        print("G26", "screen_items", len(items), row["summary"])
        self.assertEqual(row["planned_count"], 2)

    def test_M02_legacy_v19_submitted_unknown_est_amount_blocks_new_buy(self):
        self.configure(5)
        self.db.adjust_real_account("set", cash=4000, deposited_capital=20000)
        # 模拟旧库升级后遗留的 submitted 买单意图（est_amount = 0.0）
        self.db._conn.execute(
            """
            INSERT INTO order_intents(
                intent_key, broker_mode, session_id, code, name, side, strategy, signal_date,
                qty, filled_qty, remaining_qty, status, external_order_id, condition_order_id,
                est_amount, result_msg, created_at, updated_at
            ) VALUES ('strat:qmt:0:watchlist:2026-12-23:600036:BUY:a0', 'qmt', 0, '600036', '测试600036',
                      'BUY', 'watchlist', '2026-12-23', 300, 0, 300, 'submitted', '101', NULL,
                      0.0, 'legacy', '2026-12-23 10:00:00', '2026-12-23 10:00:00')
            """
        )
        self.db._conn.commit()
        self.db.close()
        self.open_db()
        self.assertTrue(self.db.has_unknown_reserved_buy("qmt"))
        ok, blocker = self.db.reserve_order_intent(
            {
                "intent_key": "strat:qmt:0:watchlist:2026-12-23:600000:BUY:a0",
                "broker_mode": "qmt",
                "session_id": 0,
                "code": B,
                "name": "测试" + B,
                "side": "BUY",
                "strategy": "watchlist",
                "signal_date": TODAY,
                "qty": 300,
                "est_amount": 3005.0,
            },
            max_daily_buys=5,
            enforce_cash_cap=True,
        )
        self.assertFalse(ok)
        self.assertEqual((blocker or {}).get("status"), "unknown_reserved_cash")
        self.run_scan(B)
        self.qmt.place_order.assert_not_called()
