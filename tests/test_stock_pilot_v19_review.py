# -*- coding: utf-8 -*-
"""Stock Pilot v1.9.0 增量复审 E01–E24 + M01 + 双市 PCF XML 离线全量回归测试。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import backtest, market, recommender
from backend import etf_data as ef
from backend import market_snapshot as ms
from backend.autotrade import AutoTradeEngine
from backend.broker import PaperBroker
from backend.db import Database
from backend.indicators import compute_indicators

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


class V19Review(TestCase):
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
        self.qmt.place_order.return_value = dict(ok=True, status="submitted", detail={"order_id": 101})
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
        with patch.object(self.db, "list_watchlist", return_value=[stock(c) for c in codes]):
            return self.engine.run_tick(analyze_fn=fn)

    def condition(self, c=A, mode="paper"):
        return self.db.add_condition_order(
            {**stock(c), "side": "BUY", "broker_mode": mode, "order_type": "BUY_LIMIT", "trigger_price": 10.0, "qty": 100}
        )

    def tick(self, fn=quote):
        return self.engine.run_tick(include_strategy=False, analyze_fn=fn)

    def test_E01_claim_delete(self):
        oid = self.condition()
        orig = self.db.reserve_order_intent
        observations = []

        def delete_then_reserve(item, **kw):
            observations.append((self.db.get_condition_order(oid)["status"], self.db.delete_condition_order(oid)))
            return orig(item, **kw)

        with patch.object(self.db, "reserve_order_intent", side_effect=delete_then_reserve):
            self.tick()
        self.assertEqual(observations, [("claimed", False)])
        self.assertEqual(len(self.db.list_orders()), 1)

    def test_E02_daily_cap_two_connections(self):
        self.configure(1)
        db2 = Database(self.path)
        self.addCleanup(db2.close)
        second = AutoTradeEngine(SimpleNamespace(db=db2, paper=PaperBroker(db2), qmt=self.qmt))
        second._notify = Mock()
        original = self.db.reserve_order_intent

        def interleave(item, **kw):
            with patch.object(db2, "list_watchlist", return_value=[stock(B)]):
                second.run_tick(analyze_fn=quote)
            return original(item, **kw)

        with patch.object(self.db, "reserve_order_intent", side_effect=interleave):
            self.run_scan(A)
        self.assertEqual(self.qmt.place_order.call_count, 1)

    def test_E03_claim_reservation_fault(self):
        oid = self.condition()
        with patch.object(self.db, "reserve_order_intent", side_effect=OSError("write failed")):
            try:
                self.tick()
            except OSError:
                pass
        self.db.close()
        self.open_db()
        self.tick()
        state = self.db.get_condition_order(oid)["status"]
        self.assertFalse(state == "claimed" and not self.db.list_order_intents())

    def test_E04_reject_then_recheck(self):
        oid = self.condition()
        q = quote(A)
        q["decision"]["action"] = "FORBID"
        first = self.tick(lambda c: q)
        second = self.tick()
        self.assertTrue(any(a["event"] == "BLOCKED" for a in first["actions"]))
        self.assertFalse(
            self.db.get_condition_order(oid)["status"] == "active"
            and any("rejected" in a["detail"] for a in second["actions"])
        )
        self.assertEqual(len(self.db.list_orders()), 1)

    def screen(self, age):
        b = [
            dict(
                time=str((NOW - timedelta(days=age + 65 - i)).date()),
                open=10.0, high=10.0, low=10.0, close=10.0,
                volume=100000.0, amount=1000000.0, pct=0.0,
            )
            for i in range(66)
        ]
        q = quote(A, b[-1]["time"])
        q.update(indicators=compute_indicators(b), bars=b)
        self.ctx.analyze_symbol = Mock(return_value=q)
        self.db.save_risk_config(dict(auto_strategy="ashare_steady"))
        with (
            patch.object(recommender, "_collect_candidates", return_value=([stock(A)], {})),
            patch.object(recommender, "_detect_market_regime", return_value={}),
            patch.object(recommender, "build_daily_capital_plan", return_value={}),
        ):
            r = self.engine.run_tick()
        self.assertFalse(any(i["event"] == "ERROR" for i in r["actions"]))
        return self.db.list_orders()

    def test_E05_screen_previous_day(self):
        self.assertEqual(len(self.screen(1)), 0)

    def test_E06_screen_today(self):
        self.assertEqual(len(self.screen(0)), 1)

    def test_E07_missing_time(self):
        q = quote(A)
        del q["last_bar_date"]
        self.condition()
        self.tick(lambda c: q)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_E08_intraday_lag(self):
        q = quote(A)
        q["market_time"] = TODAY + " 09:31:00"
        self.condition()
        self.tick(lambda c: q)
        self.assertEqual(len(self.db.list_orders()), 0)

    def test_E09_suspend_incomplete(self):
        payload = {"success": True, "code": 0, "result": {"pages": 1, "count": 2, "data": [{"SECURITY_CODE": A, "SUSPEND_START_DATE": TODAY}]}}
        with patch.object(market, "_http_get_json", return_value=payload):
            r = market.fetch_suspension_list(self.db, TODAY)
        self.assertFalse(r["ok"])

    def test_E10_missing_snapshot_page(self):
        def fetch(n):
            rows = [dict(f12=str(600000 + i), f14="测试", f2=10) for i in range(n)]
            with patch.object(
                ms,
                "_http_get_json",
                side_effect=[{"data": {"total": 25, "diff": rows[:20]}}, {"data": {"total": 25, "diff": rows[20:]}}],
            ):
                return ms.fetch_market_snapshot(self.db, force_refresh=True, page_size=20)

        good = fetch(25)
        self.assertTrue(good["ok"])
        bad = fetch(20)
        cached = ms.fetch_market_snapshot(self.db)
        self.assertEqual((bad["ok"], len(cached["rows"])), (False, 25))

    def test_E11_snapshot_duplicate(self):
        rows = [{"f12": str(600000 + i), "f14": "测试", "f2": 10.0} for i in range(19)]
        with patch.object(ms, "_http_get_json", return_value={"data": {"total": 20, "diff": rows + [rows[0]]}}):
            r = ms.fetch_market_snapshot(self.db, page_size=20)
        self.assertFalse(r["meta"]["complete"])

    def test_E12_shares_other_day(self):
        payload = {"pageHelp": {"total": 1}, "result": [{"SEC_CODE": "510300", "TOT_VOL": "100", "STAT_DATE": TODAY}]}
        with patch.object(ef, "_http_get_text", return_value=json.dumps(payload)):
            r = ef.fetch_etf_shares_sh(self.db, "2026-12-22")
        self.assertFalse(r["ok"])

    def test_E13_pcf_wrong_day(self):
        xml = "<Doc><TradingDay>20261223</TradingDay><FundID>159915</FundID><Component><UnderlyingSecurityID>600036</UnderlyingSecurityID><ComponentShare>100</ComponentShare></Component></Doc>"
        with patch.object(ef, "_http_get_text", return_value=xml):
            r = ef.fetch_etf_pcf(self.db, "159915", trade_date="2026-12-22")
        self.assertFalse(r["ok"])

    def test_E14_weight_over_100(self):
        a = dict(code="510300", trade_date=TODAY, constituents=[dict(code=A, weight_pct=80, quantity=100), dict(code=B, weight_pct=70, quantity=100)])
        r = ef.calc_etf_basket_overlap(a, dict(a, code="510500"))
        self.assertIsNone(r.get("weight_overlap_pct"))

    def test_E15_bad_benchmark(self):
        with patch.object(backtest, "fetch_klines", return_value={"bars": [dict(time=TODAY, close=10.0)] * 200, "source": "fixture"}):
            with patch.object(backtest, "fetch_csi_index_klines", return_value={"bars": [{"close": 10}]}) as index:
                _, b, info = backtest._load_sample_bars(self.ctx, benchmark="000905")
                self.assertEqual(index.call_args.args[1], "000905")
                self.assertTrue(b)
                self.assertIn("中证500", info["name"])
            self.assertFalse(b and info["code"] == "000905" and "510300" in info["name"])
            _, b, info = backtest._load_sample_bars(self.ctx, benchmark="999999")
        self.assertIsNone(b)
        self.assertEqual(info["status"], "unsupported")

    def test_E16_cross_day_overlap(self):
        a = dict(code="510300", trade_date=TODAY, constituents=[dict(code=A, weight_pct=100, quantity=100)])
        r = ef.calc_etf_basket_overlap(a, dict(a, code="510500", trade_date="2026-12-22"))
        self.assertFalse(r["dates_aligned"])
        self.assertTrue(bool(r.get("warning")))
        self.assertIsNone(r.get("weight_overlap_pct"))

    def test_E17_postwrite_error_visible(self):
        self.configure()
        with patch.object(self.db, "upsert_order_intent", side_effect=OSError("post-write failed")):
            self.run_scan(A)
        r = self.db.list_autotrade_runs()[0]
        self.assertNotEqual(r["status"], "ok")
        self.assertGreaterEqual(r["error_count"], 1)

    def test_E18_reliable_empty_suspend(self):
        with patch.object(market, "_http_get_json", return_value={"success": True, "code": 0, "result": {"pages": 1, "count": 0, "data": []}}):
            r = market.fetch_suspension_list(self.db, TODAY)
        self.assertTrue(r["ok"] and r["codes"] == [])

    def buy(self, price=10):
        self.db.save_risk_config(dict(duplicate_cooldown_sec=0))
        result = self.ctx.paper.place_order(**stock(A), side="BUY", qty=100, price=price)
        self.assertTrue(result["ok"], str(result))

    def stop(self, qty=100):
        return self.db.add_condition_order(
            {**stock(A), "order_type": "STOP_LOSS", "side": "SELL", "qty": qty, "trigger_price": 9.7, "source": "auto_attach"}
        )

    def at_price(self, price):
        q = quote(A)
        q["decision"].update(action="SELL", last_price=price)
        return self.tick(lambda c: q)

    def test_E19_partial_sell_locked(self):
        self.buy()
        self.db.unlock_all_positions()
        self.buy()
        oid = self.stop(200)
        self.at_price(9.5)
        condition = self.db.get_condition_order(oid)
        pos = self.db.get_position(A)
        self.assertEqual(condition["status"], "active")
        self.assertEqual(condition["remaining_qty"], 100)
        self.assertEqual(pos["locked_qty"], 100)
        self.db.unlock_all_positions()
        self.at_price(9.4)
        self.assertIsNone(self.db.get_position(A))

    def test_E20_old_protection_after_exit(self):
        self.buy()
        self.db.unlock_all_positions()
        oid = self.stop()
        self.assertTrue(self.ctx.paper.place_order(**stock(A), side="SELL", qty=100, price=11.0)["ok"])
        self.assertEqual(self.db.get_condition_order(oid)["status"], "cancelled")
        self.buy(9.0)
        self.db.unlock_all_positions()
        self.at_price(9.4)
        self.assertIsNotNone(self.db.get_position(A))

    def test_E21_same_session_position_replaced(self):
        self.buy(12.0)
        self.db.unlock_all_positions()
        self.db.save_risk_config(dict(auto_strategy="watchlist"))

        def change_position(c):
            self.assertTrue(self.ctx.paper.place_order(**stock(A), side="SELL", price=12.0, qty=100)["ok"])
            self.buy(9.0)
            self.db.unlock_all_positions()
            q = quote(c)
            q["decision"].update(
                action="SELL",
                position_metrics=dict(avail_qty=100, hit_stop=True, stop_loss=11.0, net_pnl=-200, net_pnl_pct=-16.7),
            )
            return q

        self.run_scan(fn=change_position)
        self.assertIsNotNone(self.db.get_position(A))

    def test_E22_screen_previous_real_klines(self):
        from backend.server import AppContext

        bars = [
            dict(
                time=str((NOW - timedelta(days=70 - i)).date()),
                open=10.0, high=10.0, low=10.0, close=10.0,
                volume=100000.0, amount=1000000.0, pct=0.0,
            )
            for i in range(70)
        ]
        data = {**stock(A), "source": "ths", "adjust": "none", "volume_unit": "share", "decimal": 2, "period": "1d", "fetched_at": "2026-12-23 13:34:00", "bars": bars}
        self.ctx.analyze_symbol = lambda *args, **kwargs: AppContext.analyze_symbol(self.ctx, *args, **kwargs)
        self.db.save_risk_config(dict(auto_strategy="ashare_steady"))
        with (
            patch.object(market, "_fetch_eastmoney_klines", side_effect=TimeoutError),
            patch.object(market, "_fetch_tencent_daily_klines", side_effect=TimeoutError),
            patch.object(market, "_fetch_ths_daily_klines", return_value=data),
            patch("backend.server.evaluate_stock", return_value=quote(A)["decision"]),
            patch.object(recommender, "_collect_candidates", return_value=([stock(A)], {})),
            patch.object(recommender, "_detect_market_regime", return_value={}),
            patch.object(recommender, "build_daily_capital_plan", return_value={}),
        ):
            r = self.engine.run_tick()
        self.assertFalse([i for i in r["actions"] if i["event"] == "ERROR"])
        self.assertFalse(self.db.list_orders())

    def test_E23_no_manual_run_outside_market(self):
        self.condition()
        from backend.server import make_handler

        self.ctx.autotrade = self.engine
        self.ctx.analyze_symbol = lambda c, **kw: quote(c)
        handler = make_handler(self.ctx)
        request = object.__new__(handler)
        request.path = "/api/autotrade/run-now"
        request._read_json_body = Mock(return_value={"include_strategy": False})
        request._send_json = Mock()
        closed = NOW.replace(hour=18)
        with (
            patch("backend.autotrade.is_cn_trading_time", return_value=False),
            patch("backend.market.now_cn", return_value=closed),
            patch("backend.autotrade.now_cn", return_value=closed),
        ):
            request.do_POST()
        self.assertFalse(self.db.list_orders())

    def test_E24_same_connection_cap_control(self):
        self.configure(1)
        self.run_scan(A, B)
        self.assertEqual(self.qmt.place_order.call_count, 1)

    def test_M01_legacy_unproven_peak_needs_review(self):
        leg_path = Path(self.temp.name) / "m01.db"
        conn = sqlite3.connect(str(leg_path))
        conn.execute(
            """
            CREATE TABLE condition_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', is_etf INTEGER NOT NULL DEFAULT 0,
                order_type TEXT NOT NULL, side TEXT NOT NULL, trigger_price REAL NOT NULL DEFAULT 0,
                trail_pct REAL NOT NULL DEFAULT 0, peak_price REAL NOT NULL DEFAULT 0, qty INTEGER NOT NULL DEFAULT 100,
                stop_loss REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active', note TEXT NOT NULL DEFAULT '',
                last_price REAL NOT NULL DEFAULT 0, triggered_at TEXT NOT NULL DEFAULT '', result_msg TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'manual', broker_mode TEXT NOT NULL DEFAULT 'paper',
                session_id INTEGER NOT NULL DEFAULT 1, pending_external_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO condition_orders(code, name, order_type, side, trigger_price, trail_pct, peak_price, qty, status, created_at, updated_at) "
            "VALUES ('600036', '测试', 'TRAIL_PROFIT', 'SELL', 12.0, 2.0, 13.0, 100, 'active', '2026-12-20 10:00:00', '2026-12-20 10:00:00')"
        )
        conn.commit()
        conn.close()
        upgraded = Database(leg_path)
        self.addCleanup(upgraded.close)
        co = upgraded.get_condition_order(1)
        self.assertEqual(co["status"], "needs_review")
        self.assertEqual(co["peak_price"], 13.0)

    def test_sse_and_szse_real_pcf_xml_schemas(self):
        sse_xml = """
        <PCF>
          <FundInstrumentID>510300</FundInstrumentID>
          <TradingDay>20261223</TradingDay>
          <CreationRedemptionUnit>900000</CreationRedemptionUnit>
          <ComponentList>
            <Component>
              <InstrumentID>600036</InstrumentID>
              <InstrumentName>招商银行</InstrumentName>
              <Quantity>1000</Quantity>
              <SubstitutionFlag>1</SubstitutionFlag>
              <SubstitutionCashAmount>40000.00</SubstitutionCashAmount>
              <UnderlyingSecurityID>101</UnderlyingSecurityID>
            </Component>
          </ComponentList>
        </PCF>
        """
        p_sh = ef.parse_pcf_xml(sse_xml, "510300")
        self.assertEqual(p_sh["constituent_count"], 1)
        self.assertEqual(p_sh["constituents"][0]["code"], "600036")
        self.assertEqual(p_sh["constituents"][0]["creation_cash_substitute"], 40000.0)

        sz_xml = """
        <PCFFile>
          <SecurityID>159915</SecurityID>
          <TradingDay>20261223</TradingDay>
          <Components>
            <Component>
              <UnderlyingSecurityID>300750</UnderlyingSecurityID>
              <UnderlyingSymbol>宁德时代</UnderlyingSymbol>
              <ComponentShare>200</ComponentShare>
              <SubstituteFlag>1</SubstituteFlag>
              <CreationCashSubstitute>50000</CreationCashSubstitute>
              <RedemptionCashSubstitute>48000</RedemptionCashSubstitute>
            </Component>
          </Components>
        </PCFFile>
        """
        p_sz = ef.parse_pcf_xml(sz_xml, "159915")
        self.assertEqual(p_sz["constituent_count"], 1)
        self.assertEqual(p_sz["constituents"][0]["code"], "300750")
        self.assertEqual(p_sz["constituents"][0]["creation_cash_substitute"], 50000.0)
        self.assertEqual(p_sz["constituents"][0]["redemption_cash_substitute"], 48000.0)
