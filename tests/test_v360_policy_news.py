# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.6.0 政策新闻模块专项测试（全离线 mock）。"""

from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request

from backend import operations, policy_news
from backend.db import Database
from backend.llm import MODULE_COACH_META, ai_analyze_module
from backend.server import AppContext, create_server


class PolicyNewsUnitTests(unittest.TestCase):
    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "3.6.0")

    def test_clean_policy_title_strips_showtitle_and_trailing_dates(self) -> None:
        self.assertEqual(
            policy_news.clean_policy_title("showTitle('国管局组织召开《中国机关事务管理概论》教材编写座谈会');"),
            "国管局组织召开《中国机关事务管理概论》教材编写座谈会",
        )
        self.assertEqual(
            policy_news.clean_policy_title("2024年农业农村部社会组织管理工作培训班在京举办12-26"),
            "2024年农业农村部社会组织管理工作培训班在京举办",
        )
        self.assertEqual(
            policy_news.clean_policy_title("<a href='x'>关于推动<b>新能源</b>高质量发展的通知</a> 2026-12-25"),
            "关于推动新能源高质量发展的通知",
        )

    def test_extract_policy_list_items_filters_external_and_nav(self) -> None:
        sample = """
        <html><body>
          <ul>
            <li><a href="/zc/202612/t20261225_1.html">关于加快推动工业互联网高质量发展的若干意见</a><span>2026-12-25</span></li>
            <li><a href="https://www.gov.cn/yaowen/202612/content_1.htm">国务院常务会议研究促消费有关政策措施</a><span>2026-12-25</span></li>
            <li><a href="/gywm/index.html">关于我们联系方式</a><span>2026-12-25</span></li>
            <li><a href="/tz/202612/t20261224_2.html"><script>showTitle('国家数据局发布数字经济创新发展工作要点');</script></a></li>
            <li><a href="/files/report.pdf">关于印发年度统计公报的通知</a><span>2026-12-24</span></li>
          </ul>
        </body></html>
        """
        items = policy_news.extract_policy_list_items(
            sample,
            "https://www.example.gov.cn/list/",
            source="工业和信息化部",
            now=datetime(2026, 12, 25, 16, 0),
        )
        urls = [x["url"] for x in items]
        titles = [x["title"] for x in items]
        self.assertIn("https://www.example.gov.cn/zc/202612/t20261225_1.html", urls)
        self.assertIn("国家数据局发布数字经济创新发展工作要点", titles)
        self.assertFalse(any("www.gov.cn" in u for u in urls))
        self.assertFalse(any("关于我们" in t for t in titles))
        self.assertFalse(any(u.endswith(".pdf") for u in urls))

    def test_extract_gov_departments(self) -> None:
        sample = """
        <html><body>
          <a href="https://www.gov.cn/">首页</a>
          <a href="https://www.ndrc.gov.cn/">国家发展和改革委员会</a>
          <a href="http://www.pbc.gov.cn/">中国人民银行</a>
          <a href="https://beian.miit.gov.cn/">京ICP备05070218号</a>
          <a href="https://www.ndrc.gov.cn/">发改委重复链接</a>
        </body></html>
        """
        depts = policy_news.extract_gov_departments(sample)
        self.assertEqual([d["name"] for d in depts], ["国家发展和改革委员会", "中国人民银行"])

    def test_dedicated_api_parsers(self) -> None:
        # CSRC
        csrc_payload = {
            "data": {
                "results": [
                    {
                        "title": "证监会印发资本市场改革工作方案",
                        "url": "//www.csrc.gov.cn/csrc/c100028/c123/content.shtml",
                        "publishedTime": int(datetime(2026, 12, 24, 12, 0).timestamp() * 1000),
                    },
                    {
                        "title": "证监会附件表格下载",
                        "url": "//www.csrc.gov.cn/csrc/file.xlsx",
                        "publishedTime": int(datetime(2026, 12, 24, 12, 0).timestamp() * 1000),
                    },
                ]
            }
        }
        with mock.patch.object(policy_news, "_http_get_json", return_value=csrc_payload):
            rows = policy_news.fetch_csrc_policy_news(10)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["url"].startswith("https://www.csrc.gov.cn/"))
        self.assertIn("券商金融", rows[0]["sectors"])

        # NFRA
        nfra_payload = {
            "rptCode": 200,
            "data": [
                {
                    "itemId": 915,
                    "docInfoVOList": [
                        {"docId": 1001, "docTitle": "金融监管总局部署银行服务实体经济", "publishDate": "2026-12-23 10:00:00", "isTitleLink": "0", "titleLink": ""},
                        {"docId": 1002, "docTitle": "外链转发国务院会议", "publishDate": "2026-12-23 11:00:00", "isTitleLink": "1", "titleLink": "https://www.gov.cn/x"},
                    ],
                }
            ],
        }
        with mock.patch.object(policy_news, "_http_get_json", return_value=nfra_payload):
            rows = policy_news.fetch_nfra_policy_news(10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["date"], "2026-12-23")

        # NEA
        nea_payload = {
            "datasource": [
                {
                    "title": "<a href='x'>国家能源局关于促进新型储能并网的通知</a>",
                    "publishUrl": "../20261224/abc/c.html",
                    "publishTime": "2026-12-24 15:00:00",
                }
            ]
        }
        nea_rows = policy_news.parse_nea_datasource(nea_payload, "https://www.nea.gov.cn/policy/ds_test.json")
        self.assertEqual(len(nea_rows), 1)
        self.assertEqual(nea_rows[0]["url"], "https://www.nea.gov.cn/20261224/abc/c.html")
        self.assertEqual(nea_rows[0]["title"], "国家能源局关于促进新型储能并网的通知")

        # NDCPA
        ndcpa_html = r'var x=[{"aT":"国家疾控局发布冬季流感疫苗接种指引","aPd":"2026-12-22 14:33","aU":"{\"common\":\"/jbkzzx/c100014/202612/content_1.html\"}"}];'
        ndcpa_rows = policy_news.parse_ndcpa_embedded(ndcpa_html)
        self.assertEqual(len(ndcpa_rows), 1)
        self.assertEqual(ndcpa_rows[0]["date"], "2026-12-22")

    def test_db_persistence_search_self_heal_and_key_depts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            try:
                inserted = db.upsert_policy_news(
                    [
                        {
                            "title": "showTitle('国家数据局推进人工智能算力基础设施建设');",
                            "url": "https://www.nda.gov.cn/a.html",
                            "date": "2026-12-25",
                            "source": "国家数据局",
                        },
                        {
                            "title": "财政部下达新能源汽车以旧换新补贴资金",
                            "url": "https://www.mof.gov.cn/b.html",
                            "date": "2026-12-24",
                            "source": "财政部",
                        },
                    ]
                )
                self.assertEqual(inserted, 2)
                # 自愈脏标题
                inserted2 = db.upsert_policy_news(
                    [
                        {
                            "title": "国家数据局推进人工智能算力基础设施建设",
                            "url": "https://www.nda.gov.cn/a.html",
                            "date": "2026-12-25",
                            "source": "国家数据局",
                        }
                    ]
                )
                self.assertEqual(inserted2, 0)
                rows, total = db.query_policy_news(keyword="人工智能")
                self.assertEqual(total, 1)
                self.assertEqual(rows[0]["title"], "国家数据局推进人工智能算力基础设施建设")

                rows_dept, total_dept = db.query_policy_news(department="财政部")
                self.assertEqual(total_dept, 1)
                self.assertEqual(rows_dept[0]["source"], "财政部")

                # 自定义重点部门与恢复默认
                saved = db.save_policy_key_depts(["财政部", "财政部", "中国人民银行"], policy_news.DEFAULT_KEY_DEPARTMENTS)
                self.assertEqual(saved, ["财政部", "中国人民银行"])
                self.assertEqual(db.get_policy_key_depts(policy_news.DEFAULT_KEY_DEPARTMENTS), ["财政部", "中国人民银行"])
                reset = db.save_policy_key_depts([], policy_news.DEFAULT_KEY_DEPARTMENTS)
                self.assertEqual(reset, policy_news.DEFAULT_KEY_DEPARTMENTS)
            finally:
                db.close()

    def test_scope_key_market_sector_and_etf_mapping(self) -> None:
        self.assertEqual(policy_news.dept_category("中国证券监督管理委员会"), "finance")
        self.assertEqual(policy_news.dept_category("财政部"), "macro")
        self.assertEqual(policy_news.dept_category("国家能源局"), "industry")
        self.assertEqual(policy_news.dept_category("民政部"), "other")

        secs, etfs = policy_news.tag_policy_impacts("全国电动汽车充电基础设施突破两千万个，人工智能赋能能源")
        self.assertIn("AI算力", secs)
        self.assertIn("汽车智驾", secs)
        self.assertTrue(any(e["code"] == "516110" for e in etfs))

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            try:
                db.upsert_policy_news(
                    [
                        {
                            "title": "国家能源局推动电动汽车充电设施建设",
                            "url": "https://www.nea.gov.cn/1.html",
                            "date": "2026-12-25",
                            "source": "国家能源局",
                        },
                        {
                            "title": "民政部举办社区居家养老服务交流活动",
                            "url": "https://www.mca.gov.cn/2.html",
                            "date": "2026-12-25",
                            "source": "民政部",
                        },
                        {
                            "title": "中国证监会召开资本市场深化改革会议",
                            "url": "https://www.csrc.gov.cn/3.html",
                            "date": "2026-12-24",
                            "source": "中国证券监督管理委员会",
                        },
                    ]
                )
                with mock.patch.object(policy_news, "fetch_gov_departments", return_value=[]):
                    v_key = policy_news.get_policy_news_view(db, scope="key")
                    self.assertEqual(v_key["total"], 2)
                    self.assertEqual(v_key["summary"]["total_stored"], 3)
                    self.assertEqual(v_key["summary"]["key_count"], 2)
                    self.assertTrue(any(s["sector"] == "汽车智驾" for s in v_key["summary"]["sector_counts"]))

                    v_mkt = policy_news.get_policy_news_view(db, scope="market")
                    self.assertEqual(v_mkt["total"], 2)
                    self.assertTrue(all(x["sectors"] for x in v_mkt["items"]))

                    v_sec = policy_news.get_policy_news_view(db, scope="all", sector="券商金融")
                    self.assertEqual(v_sec["total"], 1)
                    self.assertEqual(v_sec["items"][0]["etfs"][0]["code"], "512880")
            finally:
                db.close()

    def test_ai_coach_policy_module(self) -> None:
        self.assertIn("policy", MODULE_COACH_META)
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            try:
                ctx = AppContext(db)
                with mock.patch("backend.llm.call_llm", return_value={"ok": True, "content": "【一句话结论】政策偏暖。"}):
                    res = ai_analyze_module(ctx, "policy", "[2026-12-25] [财政部] 以旧换新政策")
                self.assertTrue(res["ok"])
                self.assertEqual(res["module"], "policy")
                self.assertEqual(res["title"], "政策新闻")
            finally:
                db.close()

    def test_http_endpoints_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            policy_news.clear_policy_cache()
            server = create_server(host="127.0.0.1", port=0, db=db)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                fake_depts = [{"name": "国家发展和改革委员会", "url": "https://www.ndrc.gov.cn/"}, {"name": "财政部", "url": "https://www.mof.gov.cn/"}]
                fake_items = [
                    {
                        "title": "国家发展改革委部署新能源储能项目建设",
                        "url": "https://www.ndrc.gov.cn/news/1.html",
                        "date": "2026-12-25",
                        "source": "国家发展和改革委员会",
                    }
                ]
                with mock.patch.object(policy_news, "fetch_gov_departments", return_value=fake_depts), \
                     mock.patch.object(policy_news, "crawl_key_and_active_departments", return_value=fake_items):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/policy/departments") as r:
                        d_res = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(d_res["ok"])
                    self.assertGreaterEqual(len(d_res["key_departments"]), 12)

                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/policy/news?limit=20") as r:
                        n_res = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(n_res["ok"])
                    self.assertEqual(n_res["total"], 1)
                    self.assertEqual(n_res["items"][0]["source_short"], "发改委")
                    self.assertIn("新能源锂电", n_res["items"][0]["sectors"])

                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/policy/key-departments",
                        data=json.dumps({"action": "add", "department": "海关总署"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req) as r:
                        k_res = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(k_res["ok"])
                    self.assertIn("海关总署", k_res["key_departments"])
            finally:
                server.shutdown()
                server.server_close()
                db.close()


if __name__ == "__main__":
    unittest.main()
