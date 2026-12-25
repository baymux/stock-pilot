# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.9.0 公司公告雷达 + 当前热门 5 合 1 中心专项测试（全离线 mock）。"""

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.request

from backend import hot_center, llm, notices, operations
from backend.db import Database
from backend.server import create_server


class V390NoticesHotTests(unittest.TestCase):
    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "3.9.0")

    def test_classify_notice(self) -> None:
        self.assertEqual(notices.classify_notice("公司关于控股股东减持股份预披露公告")["signal"], "risk")
        self.assertEqual(notices.classify_notice("公司收到中国证监会立案告知书")["signal"], "risk")
        self.assertEqual(notices.classify_notice("公司关于中标重大合同的公告")["signal"], "positive")
        self.assertEqual(notices.classify_notice("2026年度业绩预增公告")["signal"], "positive")
        self.assertEqual(notices.classify_notice("第九届董事会第十二次会议决议公告")["signal"], "routine")

    def test_fetch_stock_notices_all_and_watch(self) -> None:
        notices.clear_notices_cache()
        fake_resp = {
            "data": {
                "list": [
                    {
                        "art_code": "AN101",
                        "title": "测试公司A关于回购公司股份的公告",
                        "notice_date": "2026-12-26 00:00:00",
                        "display_time": "2026-12-25 16:30:00:100",
                        "columns": [{"column_name": "股份回购"}],
                        "codes": [{"stock_code": "600036", "short_name": "招商银行"}],
                    },
                    {
                        "art_code": "AN102",
                        "title": "测试公司B收到行政处罚决定书",
                        "notice_date": "2026-12-26 00:00:00",
                        "display_time": "2026-12-25 16:20:00:000",
                        "columns": [{"column_name": "处罚"}],
                        "codes": [{"stock_code": "000001", "short_name": "平安银行"}],
                    },
                ]
            }
        }
        with mock.patch.object(notices, "_http_get_json", return_value=fake_resp):
            res = notices.fetch_stock_notices(refresh=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["total"], 2)
        self.assertEqual(res["summary"]["positive_count"], 1)
        self.assertEqual(res["summary"]["risk_count"], 1)
        self.assertTrue(res["items"][0]["url"].endswith("/600036/AN101.html"))

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "t.db")
            try:
                for w in db.list_watchlist():
                    db.remove_watchlist(w["code"])
                empty_watch = notices.fetch_stock_notices(db, scope="watch", refresh=True)
                self.assertTrue(empty_watch["ok"])
                self.assertEqual(empty_watch["items"], [])
                self.assertTrue(empty_watch.get("empty_hint"))
            finally:
                db.close()

    def test_hot_center_parsers(self) -> None:
        stocks = hot_center.parse_ths_hot_stocks(
            [
                {
                    "order": 1,
                    "market": 33,
                    "code": "002086",
                    "name": "东方海洋",
                    "rate": "794959",
                    "rise_and_fall": -7.23,
                    "hot_rank_chg": 2,
                    "tag": {"popularity_tag": "持续上榜", "concept_tag": ["预制菜"]},
                }
            ]
        )
        self.assertEqual(stocks[0]["exchange"], "SZ")
        self.assertEqual(stocks[0]["popularity_tag"], "持续上榜")

        days = hot_center.parse_concept_events(
            [
                {
                    "date": "2026-12-25",
                    "eventList": [
                        {
                            "eventId": "ev1",
                            "title": "固态电池研发突破",
                            "heat": 279238,
                            "themes": [{"showName": "固态电池", "type": "concept"}],
                            "topStocks": [{"stockCode": "300340", "stockName": "科恒股份", "risePercent": 0.2003, "limitUpDesc": "首板"}],
                        }
                    ],
                }
            ]
        )
        self.assertEqual(days[0]["events"][0]["leaders"][0]["change_pct"], 20.03)

        topics = hot_center.parse_hot_topics(
            [
                {
                    "htid": 12382,
                    "nickname": "宽基ETF放量",
                    "desc": "午后放量显著",
                    "clickNumber": 571283,
                    "postNumber": 4268,
                    "stock_list": [
                        {"qcode": "588000", "name": "科创50ETF", "qmarket": "1", "market": "232"},
                        {"qcode": "000001", "name": "上证指数", "qmarket": "1", "market": "-1"},
                    ],
                }
            ]
        )
        self.assertEqual([s["code"] for s in topics[0]["stocks"]], ["588000"])

        tl = hot_center.parse_invest_timeline(
            [{"date": "2026-12-26", "list": [{"article_id": "a1", "title": "全球人工智能与人形机器人峰会", "content": "特斯拉出席"}]}]
        )
        self.assertTrue(len(tl[0]["events"][0]["sectors"]) >= 1)

        cal = hot_center.parse_cls_calendar(
            [
                {
                    "calendar_day": "2026-12-25",
                    "week": "星期五",
                    "items": [
                        {"id": 1, "calendar_time": "2026-12-25 00:00:00", "mark_red": 0, "event": {"title": "纽交所圣诞节休市一日", "country": "美国"}},
                        {"id": 2, "calendar_time": "2026-12-25 09:30:00", "mark_red": 1, "economic": {"title": "CPI同比", "country": "中国", "star": 3, "previous": "0.2%", "consensus": "0.3%", "actual": ""}},
                    ],
                }
            ]
        )
        self.assertEqual(cal[0]["items"][0]["kind"], "holiday")
        self.assertEqual(cal[0]["items"][1]["kind"], "economic")
        self.assertTrue(cal[0]["items"][1]["important"])

    def test_ai_coach_and_all_6_http_routes(self) -> None:
        self.assertIn("hot", llm.MODULE_COACH_META)
        self.assertIn("notices", llm.MODULE_COACH_META)
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            ctx = SimpleNamespace(db=db)
            with mock.patch.object(llm, "call_llm", return_value={"ok": True, "content": "【一句话结论】理性观察。"}):
                self.assertTrue(llm.ai_analyze_module(ctx, "hot", "热股样本")["ok"])
                self.assertTrue(llm.ai_analyze_module(ctx, "notices", "公告样本")["ok"])

            server = create_server(host="127.0.0.1", port=0, db=db)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                ok_stub = {"ok": True, "items": [], "days": []}
                with mock.patch("backend.server.fetch_stock_notices", return_value=ok_stub), \
                     mock.patch("backend.server.fetch_hot_stocks_cn", return_value=ok_stub), \
                     mock.patch("backend.server.fetch_concept_events", return_value=ok_stub), \
                     mock.patch("backend.server.fetch_hot_topics", return_value=ok_stub), \
                     mock.patch("backend.server.fetch_invest_timeline", return_value=ok_stub), \
                     mock.patch("backend.server.fetch_cls_calendar", return_value=ok_stub):
                    for ep in (
                        "/api/notices",
                        "/api/hot/stocks",
                        "/api/hot/themes",
                        "/api/hot/topics",
                        "/api/hot/timeline",
                        "/api/hot/calendar",
                    ):
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}{ep}") as r:
                            self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"], ep)
            finally:
                server.shutdown()
                server.server_close()
                db.close()


if __name__ == "__main__":
    unittest.main()
