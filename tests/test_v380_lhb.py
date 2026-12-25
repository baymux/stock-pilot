# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.8.0 龙虎榜专项测试（全离线 mock）。"""

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.request

from backend import lhb, llm, operations
from backend.db import Database
from backend.server import create_server


class V380LhbTests(unittest.TestCase):
    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "3.9.0")

    def test_classify_seat(self) -> None:
        self.assertEqual(lhb.classify_seat("机构专用")["seat_type"], "institution")
        self.assertEqual(lhb.classify_seat("深股通专用")["seat_type"], "northbound")
        self.assertEqual(lhb.classify_seat("沪股通专用")["seat_type"], "northbound")
        lasa = lhb.classify_seat("东方财富证券股份有限公司拉萨团结路第二证券营业部")
        self.assertEqual(lasa["seat_type"], "lasa")
        self.assertIn("拉萨", lasa["badge"])
        hm = lhb.classify_seat("中国银河证券股份有限公司大连黄河路证券营业部")
        self.assertEqual(hm["seat_type"], "hot_money")
        self.assertEqual(hm["tag_name"], "陈小群")
        qt = lhb.classify_seat("华鑫证券有限责任公司上海分公司")
        self.assertEqual(qt["seat_type"], "quant")
        self.assertEqual(lhb.classify_seat("普通券商营业部")["seat_type"], "normal")

    def test_shorten_explanation(self) -> None:
        self.assertEqual(lhb.shorten_explanation("连续三个交易日内，涨幅偏离值累计达到20%的证券"), "三日涨幅偏离20%")
        self.assertEqual(lhb.shorten_explanation("日涨幅偏离值达到7%的前5只证券"), "日涨幅偏离7%")

    def test_fetch_lhb_daily_dedupe_and_summary(self) -> None:
        lhb.clear_lhb_cache()
        fake_rows = [
            {
                "SECURITY_CODE": "002017",
                "SECURITY_NAME_ABBR": "东信和平",
                "TRADE_DATE": "2026-12-24 00:00:00",
                "CLOSE_PRICE": 20.88,
                "CHANGE_RATE": 10.01,
                "BILLBOARD_NET_AMT": 188614526.31,
                "BILLBOARD_BUY_AMT": 300000000,
                "BILLBOARD_SELL_AMT": 111385473.69,
                "EXPLAIN": "1家机构买入，成功率42.63%",
                "EXPLANATION": "连续三个交易日内，涨幅偏离值累计达到20%的证券",
                "TURNOVERRATE": 18.5,
            },
            {
                "SECURITY_CODE": "002017",
                "SECURITY_NAME_ABBR": "东信和平",
                "TRADE_DATE": "2026-12-24 00:00:00",
                "CLOSE_PRICE": 20.88,
                "CHANGE_RATE": 10.01,
                "BILLBOARD_NET_AMT": 90000000,
                "BILLBOARD_BUY_AMT": 150000000,
                "BILLBOARD_SELL_AMT": 60000000,
                "EXPLAIN": "",
                "EXPLANATION": "日涨幅偏离值达到7%的前5只证券",
                "TURNOVERRATE": 18.5,
            },
            {
                "SECURITY_CODE": "300001",
                "SECURITY_NAME_ABBR": "样本流出",
                "TRADE_DATE": "2026-12-24 00:00:00",
                "CLOSE_PRICE": 12.0,
                "CHANGE_RATE": -6.5,
                "BILLBOARD_NET_AMT": -80000000,
                "BILLBOARD_BUY_AMT": 20000000,
                "BILLBOARD_SELL_AMT": 100000000,
                "EXPLAIN": "",
                "EXPLANATION": "日跌幅偏离值达到7%的前5只证券",
                "TURNOVERRATE": 9.2,
            },
        ]
        with mock.patch.object(lhb, "fetch_available_lhb_dates", return_value=["2026-12-24"]), \
             mock.patch.object(lhb, "_dc_get", return_value=fake_rows):
            res = lhb.fetch_lhb_daily(refresh=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["total"], 2)
        self.assertEqual(res["summary"]["net_buy_count"], 1)
        self.assertEqual(res["summary"]["net_sell_count"], 1)
        self.assertEqual(res["summary"]["inst_hint_count"], 1)
        self.assertEqual(len(res["items"][0]["reasons"]), 2)

    def test_fetch_lhb_seats_verdict_and_ai_http(self) -> None:
        lhb.clear_lhb_cache()
        fake_buy = [
            {"SECURITY_NAME_ABBR": "东信和平", "OPERATEDEPT_NAME": "机构专用", "BUY": 150000000, "SELL": 10000000, "NET": 140000000},
            {"SECURITY_NAME_ABBR": "东信和平", "OPERATEDEPT_NAME": "中国银河证券股份有限公司大连黄河路证券营业部", "BUY": 60000000, "SELL": 0, "NET": 60000000},
            {"SECURITY_NAME_ABBR": "东信和平", "OPERATEDEPT_NAME": "东方财富证券股份有限公司拉萨团结路第二证券营业部", "BUY": 20000000, "SELL": 5000000, "NET": 15000000},
            {"SECURITY_NAME_ABBR": "东信和平", "OPERATEDEPT_NAME": "东方财富证券股份有限公司拉萨团结路第二证券营业部", "BUY": 10000000, "SELL": 1000000, "NET": 9000000},
        ]
        fake_sell = [
            {"SECURITY_NAME_ABBR": "东信和平", "OPERATEDEPT_NAME": "普通营业部甲", "BUY": 1000000, "SELL": 40000000, "NET": -39000000},
        ]
        with mock.patch.object(lhb, "_dc_get", side_effect=lambda p: fake_buy if "BUY" in p["reportName"] else fake_sell):
            res = lhb.fetch_lhb_seats("002017", "2026-12-24")
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["buy_seats"]), 3)  # 拉萨重复席位已去重
        self.assertEqual(res["verdict"]["lasa_buy_count"], 1)
        self.assertIn("陈小群", res["verdict"]["hot_money_names"])
        self.assertTrue(any("机构净买" in t["text"] for t in res["verdict"]["summary_tags"]))

        self.assertIn("lhb", llm.MODULE_COACH_META)
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            ctx = SimpleNamespace(db=db)
            with mock.patch.object(llm, "call_llm", return_value={"ok": True, "content": "【一句话结论】机构主导。"}):
                ai_res = llm.ai_analyze_module(ctx, "lhb", "东信和平 机构净买")
            self.assertTrue(ai_res["ok"])
            self.assertEqual(ai_res["title"], "龙虎榜")

            server = create_server(host="127.0.0.1", port=0, db=db)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                fake_daily = {"ok": True, "date": "2026-12-24", "available_dates": ["2026-12-24"], "items": [], "summary": {"total": 0}}
                with mock.patch.object(lhb, "fetch_lhb_daily", return_value=fake_daily), \
                     mock.patch.object(lhb, "fetch_lhb_seats", return_value=res):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lhb/daily") as r:
                        d_out = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(d_out["ok"])
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lhb/seats?code=002017&date=2026-12-24") as r:
                        s_out = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(s_out["ok"])
            finally:
                server.shutdown()
                server.server_close()
                db.close()


if __name__ == "__main__":
    unittest.main()
