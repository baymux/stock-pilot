"""Stock Pilot 5e6ec66 增量审查。目标断言，当前基线预期部分失败。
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


class V193Review(TestCase):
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

    def stop(self, qty=100):
        return self.db.add_condition_order(
            {
                **stock(A),
                "order_type": "STOP_LOSS",
                "side": "SELL",
                "qty": qty,
                "trigger_price": 9.7,
                "source": "auto_attach",
            }
        )

    def at_price(self, price):
        q = quote(A)
        q["decision"].update(action="SELL", last_price=price)
        return self.tick(lambda c: q)

    def test_F01_second_open_cannot_revoke_live_claim(self):
        oid = self.condition()
        reserve = self.db.reserve_order_intent
        deleted = []

        def overlap(item, **kw):
            other = Database(self.path)
            try:
                state = other.get_condition_order(oid)["status"]
                from backend.server import make_handler

                handler = make_handler(SimpleNamespace(db=other))
                request = object.__new__(handler)
                request.path = f"/api/condition-orders/{oid}"
                request._send_json = Mock()
                request.do_DELETE()
                payload = request._send_json.call_args.args[0]
                print("F01 HTTP", request._send_json.call_args.kwargs, payload)
                deleted.append(payload["ok"])
                print("F01 另一连接看到", state, "删除", deleted)
            finally:
                other.close()
            return reserve(item, **kw)

        with patch.object(self.db, "reserve_order_intent", side_effect=overlap):
            r = self.tick()
        print("F01", r["actions"], len(self.db.list_orders()))
        self.assertEqual(len(deleted), 1)
        self.assertFalse(deleted[0] and self.db.list_orders())

    def test_F02_delete_without_reopen(self):
        oid = self.condition()
        self.assertTrue(
            self.db.claim_condition_order(
                oid, expected_mode="paper", expected_session_id=1
            )
        )
        self.assertFalse(self.db.delete_condition_order(oid))

    def test_F03_date_lag_lost_on_analysis(self):
        from backend.server import AppContext

        bars = [
            dict(
                time=str((NOW - timedelta(days=69 - i)).date()),
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                volume=100000.0,
                amount=1000000.0,
                pct=0.0,
            )
            for i in range(70)
        ]
        data = {
            **stock(A),
            "source": "fixture",
            "decimal": 2,
            "period": "1d",
            "fetched_at": TODAY + " 13:34:00",
            "market_time": TODAY + " 09:31:00",
            "bars": bars,
        }
        self.condition()
        with (
            patch("backend.server.fetch_klines", return_value=data),
            patch("backend.server.evaluate_stock", return_value=quote(A)["decision"]),
        ):
            q = AppContext.analyze_symbol(self.ctx, A)
            r = self.tick(lambda c: q)
        print(
            "F03",
            market.is_executable_quote(data),
            q.get("market_time"),
            market.is_executable_quote(q),
            r["actions"],
        )
        self.assertFalse(market.is_executable_quote(data)[0])
        self.assertFalse(self.db.list_orders())

    def test_F04_stale_direct_control(self):
        self.condition()
        self.tick(lambda c: dict(quote(c), market_time=TODAY + " 09:31:00"))
        self.assertFalse(self.db.list_orders())

    def test_F05_readd_after_partial_stop(self):
        self.buy()
        self.db.unlock_all_positions()
        self.buy()
        oid = self.stop(200)
        self.at_price(9.5)
        self.assertEqual(self.db.get_condition_order(oid)["remaining_qty"], 100)
        self.condition()
        self.tick()
        pos = self.db.get_position(A)
        active = [
            o
            for o in self.db.list_condition_orders(status="active")
            if o["order_type"] == "STOP_LOSS"
        ]
        print(
            "F05 加仓后",
            pos["qty"],
            [(o["qty"], o["filled_qty"], o["remaining_qty"]) for o in active],
        )
        self.assertEqual(pos["qty"], 200)
        self.db.unlock_all_positions()
        self.at_price(9.4)
        print(
            "F05 解锁后再次止损",
            self.db.get_position(A),
            self.db.get_condition_order(oid)["status"],
        )
        self.assertIsNone(self.db.get_position(A))

    def test_F06_reject_strategy_retry(self):
        self.configure()
        self.qmt.place_order.side_effect = [
            dict(ok=False, status="rejected", error="explicit reject"),
            dict(ok=True, status="submitted"),
        ]
        first = self.run_scan(A)
        second = self.run_scan(A)
        print("F06", first["actions"], second["actions"])
        self.assertFalse(
            any(
                "rejected" in a["detail"] and "重复" in a["detail"]
                for a in second["actions"]
            )
        )

    def test_F07_old_failure_not_current_claim(self):
        oid = self.condition()
        q = quote(A)
        q["decision"]["action"] = "FORBID"
        self.tick(lambda c: q)
        self.assertEqual(self.db.list_order_intents()[0]["status"], "rejected")
        self.assertTrue(
            self.db.claim_condition_order(
                oid, expected_mode="paper", expected_session_id=1
            )
        )
        self.db.close()
        self.open_db()
        co = self.db.get_condition_order(oid)
        print("F07", co["status"], co["attempt_no"], co["result_msg"])
        self.assertEqual(co["status"], "active")

    def run_manual(self, flag):
        from backend.server import make_handler

        self.configure()
        self.condition(A, "qmt")
        self.ctx.autotrade = self.engine
        self.engine.get_status = Mock(return_value={})
        self.ctx.analyze_symbol = lambda c, **kw: quote(c)
        handler = make_handler(self.ctx)
        request = object.__new__(handler)
        request.path = "/api/autotrade/run-now"
        request._read_json_body = Mock(
            return_value={"include_strategy": False, "allow_after_hours": flag}
        )
        request._send_json = Mock()
        closed = NOW.replace(hour=18)
        with (
            patch("backend.autotrade.is_cn_trading_time", return_value=False),
            patch("backend.market.now_cn", return_value=closed),
            patch("backend.autotrade.now_cn", return_value=closed),
        ):
            request.do_POST()
        print("盘后", repr(flag), "模拟桥调用", self.qmt.place_order.call_count)
        self.assertEqual(self.qmt.place_order.call_count, 0)

    def test_F08_text_false(self):
        self.run_manual("false")

    def test_F09_explicit_after_hours_demo(self):
        self.run_manual(True)

    def test_F10_false_control(self):
        self.run_manual(False)

    def test_F11_weight_104(self):
        d = dict(
            code="510300",
            trade_date=TODAY,
            constituents=[
                dict(code=A, weight_pct=52.0, quantity=100),
                dict(code=B, weight_pct=52.0, quantity=100),
            ],
        )
        r = ef.calc_etf_basket_overlap(d, dict(d, code="510500"))
        print("F11", r["weight_overlap_pct"])
        self.assertLessEqual(r["weight_overlap_pct"] or 0, 100.0)

    def test_F12_sz_changed_day(self):
        def block(when, c):
            return json.dumps(
                [
                    dict(
                        metadata=dict(subname=when, recordcount=2, pagecount=2),
                        data=[dict(sys_key=c, dqgm=123, jjjcurl="test")],
                    )
                ]
            )

        with patch.object(
            ef,
            "_http_get_text",
            side_effect=[block(TODAY, "159915"), block("2026-12-24", "159916")],
        ):
            r = ef.fetch_etf_shares_sz(self.db)
        print("F12", r.get("complete"), r["items"])
        self.assertFalse(r["ok"] and r.get("complete"))

    def test_F13_pcf_declared_count(self):
        xml = "<Doc><TradingDay>20261223</TradingDay><FundInstrumentID>510300</FundInstrumentID><RecordNumber>2</RecordNumber><Component><InstrumentID>600036</InstrumentID><Quantity>100</Quantity></Component></Doc>"
        with patch.object(ef, "_http_get_text", return_value=xml):
            r = ef.fetch_etf_pcf(self.db, "510300", trade_date=TODAY)
        print("F13", r["ok"], r.get("constituent_count"))
        self.assertFalse(r["ok"])

    def test_F14_snapshot_duplicate_suspension(self):
        row = dict(
            SECURITY_CODE=A,
            SUSPEND_START_DATE=TODAY,
            SUSPEND_START_TIME=TODAY + " 09:30:00",
            SUSPEND_END_TIME=None,
        )
        page = {
            "success": True,
            "code": 0,
            "result": {"pages": 2, "count": 2, "data": [row]},
        }
        with patch.object(market, "_http_get_json", side_effect=[page, page]):
            r = market.fetch_suspension_list(self.db, TODAY)
        print("F14", r)
        self.assertFalse(r["ok"])

    def test_F15_sh_missing_date(self):
        p = {
            "pageHelp": {"total": 1, "pageCount": 1},
            "result": [dict(SEC_CODE="510300", TOT_VOL=200)],
        }
        with patch.object(ef, "_http_get_text", return_value=json.dumps(p)):
            r = ef.fetch_etf_shares_sh(self.db, TODAY)
        print("F15", r["trade_date"], r.get("complete"), r["items"])
        self.assertFalse(r["ok"] and r.get("complete"))

    def test_F16_daily_limit_changed_inflight(self):
        self.configure(2)
        self.run_scan(A)

        def lower(code):
            self.db.save_risk_config(dict(auto_max_daily_buys=1))
            return quote(code)

        self.run_scan(B, fn=lower)
        print(
            "F16",
            self.db.get_risk_config()["auto_max_daily_buys"],
            [c.kwargs["code"] for c in self.qmt.place_order.call_args_list],
        )
        self.assertEqual(self.qmt.place_order.call_count, 1)

    def test_F17_pending_cash_real_adapter(self):
        import io

        from backend.broker import QMTBridgeBroker

        self.configure(2)
        self.db.adjust_real_account("set", cash=4000, deposited_capital=20000)
        self.ctx.qmt = QMTBridgeBroker(self.db)
        requests = []

        def transport(req, timeout):
            requests.append(json.loads(req.data))
            return io.BytesIO(
                json.dumps(
                    dict(ok=True, dry_run=False, order_id=100 + len(requests))
                ).encode()
            )

        with patch("backend.broker.urllib.request.urlopen", side_effect=transport):
            r = self.run_scan(A, B)
        sent = sum(q["qty"] * q["price"] for q in requests)
        print(
            "F17",
            [(q["code"], q["qty"], q["price"]) for q in requests],
            sent,
            "现金",
            self.db.get_real_account()["cash"],
            [a["event"] for a in r["actions"]],
        )
        self.assertTrue(requests)
        self.assertLessEqual(sent, 4000.0)

    def test_F18_tightened_budget_control(self):
        self.configure(1)
        self.run_scan(A)
        self.run_scan(B)
        self.assertEqual(self.qmt.place_order.call_count, 1)

    def test_F19_pcf_json_identity(self):
        data = dict(
            code="510500", trade_date=TODAY, components=[dict(code=A, quantity=100)]
        )
        with patch.object(ef, "_http_get_text", return_value=json.dumps(data)):
            r = ef.fetch_etf_pcf(self.db, "510300", trade_date=TODAY)
        print("F19", data["code"], r.get("code"), r["ok"])
        self.assertFalse(r["ok"])

    def test_F20_xml_identity_control(self):
        xml = "<Doc><TradingDay>20261223</TradingDay><FundInstrumentID>510500</FundInstrumentID><RecordNumber>1</RecordNumber><Component><InstrumentID>600036</InstrumentID><Quantity>100</Quantity></Component></Doc>"
        with patch.object(ef, "_http_get_text", return_value=xml):
            r = ef.fetch_etf_pcf(self.db, "510300", trade_date=TODAY)
        self.assertFalse(r["ok"])

    def test_F21_no_trade_during_emergency(self):
        self.condition()

        def stop(c):
            self.db.save_risk_config(dict(emergency_stop=True))
            return quote(c)

        self.tick(stop)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_F22_distinct_symbol_count(self):
        self.configure()
        with patch.object(
            self.db, "upsert_order_intent", side_effect=OSError("post write")
        ):
            self.run_scan(A)
        r = self.db.list_autotrade_runs()[0]
        print("F22", r["summary"])
        self.assertEqual((r["planned_count"], r["error_count"]), (1, 1))

    def test_F23_status_does_not_rerun_screen(self):
        with patch(
            "backend.autotrade.screen_recommendations", return_value={"items": []}
        ) as screen:
            self.engine.get_status()
            self.engine.get_status()
        print("F23 两次状态读取触发筛选调用次数", screen.call_count)
        self.assertEqual(screen.call_count, 0)

    def test_F24_today_pcf_cache(self):
        from backend import etf_data as etf

        today = datetime.now().strftime("%Y%m%d")
        xml = f"<Doc><TradingDay>{today}</TradingDay><FundInstrumentID>510300</FundInstrumentID><RecordNumber>1</RecordNumber><Component><InstrumentID>600036</InstrumentID><Quantity>100</Quantity></Component></Doc>"
        with patch.object(etf, "_http_get_text", return_value=xml) as get:
            r = etf.fetch_etf_pcf(self.db, "510300")
            rr = etf.fetch_etf_pcf(self.db, "510300")
        print("F24", r.get("trade_date"), rr.get("trade_date"), get.call_count)
        self.assertTrue(r["ok"] and rr["ok"])
        self.assertEqual(get.call_count, 1)
