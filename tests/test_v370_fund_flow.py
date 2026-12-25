# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.7.0 资金流向（行业板块 + 概念题材 一页双栏）专项测试（全离线）。"""

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.request

from backend import fund_flow, llm, operations
from backend.db import Database
from backend.server import create_server


class V370FundFlowTests(unittest.TestCase):
    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "4.0.0")

    def test_noise_concept_detection(self) -> None:
        for noisy in ("融资融券", "MSCI中国", "深股通", "沪股通", "HS300_", "昨日涨停", "基金减仓", "机构重仓"):
            self.assertTrue(fund_flow.is_noise_concept(noisy), noisy)
        for clean in ("稀土永磁", "数据安全", "华为鲲鹏", "AI算力", "低空经济"):
            self.assertFalse(fund_flow.is_noise_concept(clean), clean)

    def test_em_flow_merge_and_sina_fallback(self) -> None:
        def fake_em(code_param: str, *, key: str = "f62", timeout: float = 8.0):
            if key == "f62":
                return [
                    {"f12": "BK0578", "f14": "稀土永磁", "f62": 1419444368},
                    {"f12": "BK0596", "f14": "融资融券", "f62": -40924000000},
                ]
            return [
                {"f12": "BK0578", "f14": "稀土永磁", "f3": 235},
                {"f12": "BK0596", "f14": "融资融券", "f3": -68},
            ]

        with mock.patch.object(fund_flow, "_fetch_em_bkzj", side_effect=fake_em):
            items, src = fund_flow.fetch_live_board_flow("concept")
        self.assertEqual(src, "东方财富")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["name"], "稀土永磁")
        self.assertEqual(items[0]["change_pct"], 2.35)
        self.assertFalse(items[0]["is_noise"])
        self.assertTrue(items[1]["is_noise"])

        # 东财异常时自动兜底新浪
        sina_rows = [
            {"category": "new_jrhy", "name": "金融行业", "netamount": "4651881388.55", "avg_changeratio": "0.0131"}
        ]
        with mock.patch.object(fund_flow, "_fetch_em_bkzj", side_effect=RuntimeError("boom")), \
             mock.patch.object(fund_flow, "_http_get_json", return_value=sina_rows):
            items2, src2 = fund_flow.fetch_live_board_flow("industry")
        self.assertEqual(src2, "新浪财经")
        self.assertEqual(items2[0]["name"], "金融行业")
        self.assertAlmostEqual(items2[0]["change_pct"], 1.31, places=2)

    def test_constituents_merge(self) -> None:
        fund_flow.clear_fund_flow_cache()

        def fake_em(code_param: str, *, key: str = "f62", timeout: float = 8.0):
            self.assertEqual(code_param, "b:BK0737")
            if key == "f62":
                return [
                    {"f12": "002439", "f13": 0, "f14": "启明星辰", "f62": 698375968},
                    {"f12": "000001", "f13": 0, "f14": "样本股B", "f62": -120000000},
                ]
            return [
                {"f12": "002439", "f13": 0, "f14": "启明星辰", "f3": 1002},
                {"f12": "000001", "f13": 0, "f14": "样本股B", "f3": -215},
            ]

        with mock.patch.object(fund_flow, "_fetch_em_bkzj", side_effect=fake_em):
            res = fund_flow.fetch_board_constituents("BK0737", limit=10)
        self.assertTrue(res["ok"])
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["inflow_top"][0]["code"], "002439")
        self.assertEqual(res["inflow_top"][0]["change_pct"], 10.02)
        self.assertEqual(res["outflow_top"][0]["code"], "000001")

    def test_db_snapshots_curve_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            try:
                for dt in ("2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21", "2026-12-22", "2026-12-25"):
                    db.save_fund_flow_snapshot(
                        "industry",
                        [{"code": "BK0737", "name": "软件开发", "net_inflow": 1e8, "change_pct": 1.2}],
                        dt,
                        "14:30",
                    )
                db.save_fund_flow_snapshot(
                    "industry",
                    [{"code": "BK0737", "name": "软件开发", "net_inflow": 2.5e8, "change_pct": 2.1}],
                    "2026-12-25",
                    "15:00",
                )
                dates = db.get_fund_flow_dates()
                self.assertEqual(dates[0], "2026-12-25")
                rows, d, t = db.get_fund_flow_latest_by_date("industry", "2026-12-25")
                self.assertEqual((d, t), ("2026-12-25", "15:00"))
                self.assertEqual(rows[0]["name"], "软件开发")
                pts, _ = db.get_fund_flow_curve("industry", "BK0737", "2026-12-25")
                self.assertEqual(len(pts), 2)
                self.assertEqual([p["time"] for p in pts], ["14:30", "15:00"])

                clean = db.cleanup_bloat()
                self.assertGreaterEqual(clean["fund_flow_deleted"], 1)
            finally:
                db.close()

    def test_ai_coach_and_http_routes(self) -> None:
        self.assertIn("fundflow", llm.MODULE_COACH_META)
        fund_flow.clear_fund_flow_cache()
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "test.db")
            ctx = SimpleNamespace(db=db)
            with mock.patch.object(llm, "call_llm", return_value={"ok": True, "content": "【一句话结论】资金聚焦软件。"}):
                ai_res = llm.ai_analyze_module(ctx, "fundflow", "软件开发 +9.65亿")
            self.assertTrue(ai_res["ok"])
            self.assertEqual(ai_res["title"], "资金流向")

            server = create_server(host="127.0.0.1", port=0, db=db)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                fake_ind = [{"code": "BK0737", "name": "软件开发", "net_inflow": 9.65e8, "change_pct": 1.8, "is_noise": False}]
                fake_con = [{"code": "BK0578", "name": "稀土永磁", "net_inflow": 14.19e8, "change_pct": 2.4, "is_noise": False}]
                fake_const = {
                    "ok": True, "bk_code": "BK0737", "total": 1,
                    "items": [{"code": "002439", "name": "启明星辰", "net_inflow": 6.98e8, "change_pct": 10.0}],
                    "inflow_top": [{"code": "002439", "name": "启明星辰", "net_inflow": 6.98e8, "change_pct": 10.0}],
                    "outflow_top": [], "source": "东方财富",
                }
                with mock.patch.object(fund_flow, "fetch_live_board_flow", side_effect=lambda k: (fake_ind, "东方财富") if k == "industry" else (fake_con, "东方财富")), \
                     mock.patch.object(fund_flow, "fetch_board_constituents", return_value=fake_const):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/fund-flow/overview?refresh=1") as r:
                        ov = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(ov["ok"])
                    self.assertEqual(ov["industry"]["items"][0]["name"], "软件开发")
                    self.assertEqual(ov["concept"]["items"][0]["name"], "稀土永磁")

                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/fund-flow/constituents?code=BK0737") as r:
                        co = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(co["ok"])
                    self.assertEqual(co["inflow_top"][0]["name"], "启明星辰")

                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/fund-flow/trend?kind=industry&code=BK0737") as r:
                        tr = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(tr["ok"])
                    self.assertGreaterEqual(len(tr["points"]), 1)
            finally:
                server.shutdown()
                server.server_close()
                db.close()


if __name__ == "__main__":
    unittest.main()
