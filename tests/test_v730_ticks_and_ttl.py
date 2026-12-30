# -*- coding: utf-8 -*-
from __future__ import annotations

"""分时逐笔成交明细（Tick）+ 盘中/休市分层 TTL 与防抖缓存专项测试（全离线）。"""

from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request

from backend import data_catalog, fund_flow, hot_center, hub, lhb, market, server
from backend.db import Database

ROOT = Path(__file__).resolve().parent.parent


class TestV730TicksAndTTL(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "ticks_test.db")
        market.clear_ticks_cache()
        server.clear_desk_quotes_cache()
        fund_flow.clear_fund_flow_cache()
        hot_center.clear_hot_center_cache()
        lhb.clear_lhb_cache()

    def tearDown(self) -> None:
        market.clear_ticks_cache()
        server.clear_desk_quotes_cache()
        self.db.close()
        self._tmp.cleanup()

    def test_parse_em_ticks_stock_and_etf(self) -> None:
        stock_payload = {
            "data": {
                "code": "600519",
                "name": "贵州茅台",
                "decimal": 2,
                "prePrice": 1500.0,
                "details": [
                    "09:25:00,1500.00,10,5,4",
                    "09:30:03,1502.50,1,1,1",
                    "09:30:06,1505.00,2,2,2",
                ],
            }
        }
        parsed = market._parse_em_ticks(stock_payload, "600519", limit=10)
        self.assertEqual(parsed["source"], "eastmoney")
        self.assertEqual(parsed["decimal"], 2)
        self.assertEqual(len(parsed["ticks"]), 3)
        # 最新一条倒序在最前
        self.assertEqual(parsed["ticks"][0]["time"], "09:30:06")
        self.assertEqual(parsed["ticks"][0]["side"], "B")
        self.assertEqual(parsed["ticks"][0]["change"], 5.0)
        self.assertTrue(parsed["ticks"][0]["is_big"])  # 1505 * 2 * 100 = 301000 >= 200000
        self.assertEqual(parsed["ticks"][1]["side"], "S")
        self.assertFalse(parsed["ticks"][1]["is_big"])  # 150250 < 200000
        self.assertEqual(parsed["ticks"][2]["side"], "M")

        etf_payload = {
            "data": {
                "code": "510300",
                "name": "沪深300ETF",
                "decimal": 3,
                "prePrice": 3.850,
                "details": [
                    "10:00:01,3.856,600,3,2",
                    "10:00:04,3.855,10,1,1",
                ],
            }
        }
        ep = market._parse_em_ticks(etf_payload, "510300", limit=10)
        self.assertTrue(ep["is_etf"])
        self.assertEqual(ep["decimal"], 3)
        self.assertEqual(ep["ticks"][0]["time"], "10:00:04")
        self.assertFalse(ep["ticks"][0]["is_big"])
        self.assertTrue(ep["ticks"][1]["is_big"])  # 600 手 >= 500 手

    def test_parse_qq_ticks_and_fallback(self) -> None:
        raw_page = 'v_detail_data_sh600519=[0,"1/10:30:00/1510.00/10.00/2/302000/B|2/10:30:03/1509.00/9.00/1/150900/S|3/10:30:06/1509.50/9.50/1/150950/M"];'
        rows = market._parse_qq_ticks_page(raw_page, pre_close=1500.0, dec=2)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["side"], "B")
        self.assertTrue(rows[0]["is_big"])
        self.assertEqual(rows[1]["side"], "S")
        self.assertEqual(rows[2]["side"], "M")

        qq_result = {
            "code": "600519",
            "name": "",
            "is_etf": False,
            "decimal": 2,
            "pre_close": None,
            "trade_date": "2026-12-30",
            "ticks": list(reversed(rows)),
            "source": "tencent",
            "source_label": "腾讯逐笔",
        }
        with mock.patch.object(market, "_fetch_eastmoney_ticks", side_effect=RuntimeError("em down")), \
             mock.patch.object(market, "_fetch_tencent_ticks", return_value=qq_result), \
             mock.patch.object(market, "market_open", return_value=True):
            res = market.fetch_stock_ticks(self.db, "600519", limit=20)
        self.assertEqual(res["source"], "tencent")
        self.assertFalse(res["cached"])
        self.assertEqual(res["summary"]["buy_lots"], 2)
        self.assertEqual(res["summary"]["sell_lots"], 1)
        self.assertEqual(res["summary"]["neutral_lots"], 1)
        self.assertEqual(res["summary"]["big_count"], 1)
        self.assertEqual(res["summary"]["big_net_yuan"], 302000.0)
        self.assertAlmostEqual(res["summary"]["buy_ratio_pct"], 66.7, places=1)

    def test_ticks_cache_ttl_open_vs_closed_and_force_refresh(self) -> None:
        em_res = {
            "code": "600519",
            "name": "贵州茅台",
            "is_etf": False,
            "decimal": 2,
            "pre_close": 1500.0,
            "trade_date": "2026-12-30",
            "ticks": [
                {"time": "10:00:00", "price": 1501.0, "change": 1.0, "vol_lots": 1, "amount_yuan": 150100.0, "deals": 1, "side": "B", "is_big": False}
            ],
            "source": "eastmoney",
            "source_label": "东方财富",
        }
        with mock.patch.object(market, "_fetch_eastmoney_ticks", return_value=em_res) as m_em:
            # 休市期间 TTL = 300s
            with mock.patch.object(market, "market_open", return_value=False):
                r1 = market.fetch_stock_ticks(self.db, "600519", limit=20)
                r2 = market.fetch_stock_ticks(self.db, "600519", limit=20)
                self.assertEqual(r1["ttl_sec"], 300)
                self.assertFalse(r1["cached"])
                self.assertTrue(r2["cached"])
                self.assertEqual(m_em.call_count, 1)
                # force_refresh 强制绕过
                r3 = market.fetch_stock_ticks(self.db, "600519", limit=20, force_refresh=True)
                self.assertFalse(r3["cached"])
                self.assertEqual(m_em.call_count, 2)

            # 盘中 TTL = 10s
            market.clear_ticks_cache()
            with mock.patch.object(market, "market_open", return_value=True):
                r4 = market.fetch_stock_ticks(self.db, "600519", limit=20)
                self.assertEqual(r4["ttl_sec"], 10)

    def test_http_ticks_endpoint_and_desk_quotes_debounce(self) -> None:
        self.db.add_watchlist("600519", "贵州茅台", False)
        fake_ticks = {
            "code": "600519",
            "name": "贵州茅台",
            "is_etf": False,
            "decimal": 2,
            "pre_close": 1500.0,
            "trade_date": "2026-12-30",
            "ticks": [
                {"time": "10:15:00", "price": 1502.0, "change": 2.0, "vol_lots": 2, "amount_yuan": 300400.0, "deals": 1, "side": "B", "is_big": True}
            ],
            "source": "eastmoney",
            "source_label": "东方财富",
            "summary": {"total_count": 1, "buy_lots": 2, "sell_lots": 0, "neutral_lots": 0, "buy_ratio_pct": 100.0, "big_count": 1, "big_net_yuan": 300400.0},
            "ttl_sec": 10,
            "market_open": True,
            "cached": False,
            "is_stale": False,
            "fetched_at": "2026-12-30 10:15:01",
        }
        fake_quotes = {
            "600519": {
                "code": "600519",
                "name": "贵州茅台",
                "price": 1502.0,
                "pct": 0.13,
                "market_time": "2026-12-30 10:15:00",
                "source": "tencent",
            }
        }
        srv = server.create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with mock.patch.object(server, "fetch_stock_ticks", return_value=fake_ticks):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ticks/600519?limit=50", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    body = json.loads(r.read().decode("utf-8"))
                self.assertTrue(body["ok"])
                self.assertEqual(body["data"]["code"], "600519")
                self.assertEqual(len(body["data"]["ticks"]), 1)

            with mock.patch.object(server, "fetch_tencent_batch_quotes", return_value=fake_quotes) as m_q, \
                 mock.patch.object(server, "market_open", return_value=True):
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/desk/quotes", timeout=5).read()
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/desk/quotes", timeout=5).read()
                self.assertEqual(m_q.call_count, 1)
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/desk/quotes?refresh=1", timeout=5).read()
                self.assertEqual(m_q.call_count, 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_tiered_ttl_helpers(self) -> None:
        with mock.patch.object(fund_flow.cal, "market_open", return_value=True):
            self.assertEqual(fund_flow._active_ttl(60.0), 60.0)
        with mock.patch.object(fund_flow.cal, "market_open", return_value=False):
            self.assertEqual(fund_flow._active_ttl(60.0), 1800.0)

        with mock.patch.object(hot_center.cal, "market_open", return_value=True):
            self.assertEqual(hot_center._ttl(90.0, 600.0), 90.0)
        with mock.patch.object(hot_center.cal, "market_open", return_value=False):
            self.assertEqual(hot_center._ttl(90.0, 600.0), 600.0)

        with mock.patch.object(lhb.cal, "is_trading_day", return_value=True), \
             mock.patch.object(lhb.cal, "now_cn", return_value=datetime(2026, 12, 30, 17, 10)):
            self.assertEqual(lhb._daily_ttl_sec(), 300.0)
            self.assertEqual(lhb._seats_ttl_sec(), 600.0)
        with mock.patch.object(lhb.cal, "is_trading_day", return_value=True), \
             mock.patch.object(lhb.cal, "now_cn", return_value=datetime(2026, 12, 30, 10, 30)):
            self.assertEqual(lhb._daily_ttl_sec(), 1800.0)
            self.assertEqual(lhb._seats_ttl_sec(), 3600.0)

        self.assertEqual(hub.HUB_TTL_OPEN, 30.0)
        self.assertEqual(hub.HUB_TTL_CLOSED, 300.0)

    def test_catalog_and_frontend_anchors(self) -> None:
        cat = data_catalog.build_data_catalog(self.db)
        by_id = {x["id"]: x for x in cat["items"]}
        self.assertIn("stock_ticks", by_id)
        self.assertEqual(by_id["stock_ticks"]["update_freq"], "盘中 10 秒 / 休市 5 分钟")
        self.assertEqual(by_id["watchlist_quotes"]["update_freq"], "盘中 8 秒防抖 / 休市 60 秒")
        self.assertEqual(by_id["fund_flow"]["update_freq"], "盘中 60 秒 / 休市 30 分钟（日内累积）")

        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        js = (ROOT / "web/desk.js").read_text(encoding="utf-8")
        self.assertIn('id="deskTicksCard"', html)
        self.assertIn('id="dtFilterGroup"', html)
        self.assertIn('id="dtTableBody"', html)
        self.assertIn('data-k="intraday"', html)
        self.assertIn('id="dtOrderbook"', html)
        self.assertIn('class="desk-terminal-body"', html)
        self.assertIn("/api/ticks/", js)
        self.assertIn("loadStockTicks", js)
        self.assertIn("drawIntradayChart", js)
        self.assertIn("renderOrderbook", js)

    def test_parse_tencent_orderbook_and_name_backfill(self) -> None:
        fields = [""] * 52
        fields[1] = "东方财富"
        fields[2] = "300059"
        fields[3] = "17.93"
        fields[4] = "17.90"
        fields[5] = "17.88"
        fields[6] = "684211"
        fields[7] = "377750"
        fields[8] = "306460"
        for i, (bp, bv) in enumerate([("17.92", "100"), ("17.91", "200"), ("17.90", "300"), ("17.89", "400"), ("17.88", "500")]):
            fields[9 + i * 2] = bp
            fields[10 + i * 2] = bv
        for i, (ap, av) in enumerate([("17.93", "50"), ("17.94", "150"), ("17.95", "250"), ("17.96", "350"), ("17.97", "450")]):
            fields[19 + i * 2] = ap
            fields[20 + i * 2] = av
        fields[30] = "20261230112754"
        fields[31] = "0.03"
        fields[32] = "0.17"
        fields[33] = "18.06"
        fields[34] = "17.84"
        fields[37] = "122790"
        fields[38] = "0.51"
        fields[43] = "1.23"
        fields[49] = "1.24"
        raw = 'v_sz300059="' + "~".join(fields) + '";'
        ob = market._parse_tencent_orderbook(raw, "300059")
        self.assertIsNotNone(ob)
        self.assertEqual(ob["name"], "东方财富")
        self.assertEqual(ob["asks"][0]["level"], "卖5")
        self.assertEqual(ob["asks"][-1]["level"], "卖1")
        self.assertEqual(ob["bids"][0]["level"], "买1")
        self.assertEqual(ob["bid_total"], 1500)
        self.assertEqual(ob["ask_total"], 1250)
        self.assertAlmostEqual(ob["weibi_pct"], round(250 / 2750 * 100, 2), places=2)
        self.assertEqual(ob["vol_ratio"], 1.24)
        self.assertEqual(ob["turnover_pct"], 0.51)

        em_res = {
            "code": "300059",
            "name": "",
            "is_etf": False,
            "decimal": 2,
            "pre_close": None,
            "trade_date": "2026-12-30",
            "ticks": [
                {"time": "11:27:00", "price": 17.93, "change": 0.03, "vol_lots": 100, "amount_yuan": 179300.0, "deals": 1, "side": "B", "is_big": False}
            ],
            "source": "eastmoney",
            "source_label": "东方财富",
        }
        with mock.patch.object(market, "_fetch_eastmoney_ticks", return_value=em_res), \
             mock.patch.object(market, "_fetch_tencent_orderbook", return_value=ob), \
             mock.patch.object(market, "market_open", return_value=True):
            res = market.fetch_stock_ticks(self.db, "300059", limit=20)
        self.assertEqual(res["name"], "东方财富")
        self.assertEqual(res["pre_close"], 17.90)
        self.assertEqual(res["orderbook"]["bid_total"], 1500)


if __name__ == "__main__":
    unittest.main()
