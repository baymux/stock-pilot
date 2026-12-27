# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v6.0 一键投研历史归档 + 独立短线连板 + 深度信息架构重构测试（全离线）。"""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend import pipeline, server
from backend.db import Database


class TestV600PipelineHistoryAndIA(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.ctx = SimpleNamespace(db=self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pipeline_history_list_and_delete(self) -> None:
        for i in range(1, 4):
            pipeline._save(
                self.db,
                {
                    "id": f"aa{i:06d}",
                    "status": "ok",
                    "mode": "smart_time",
                    "started_at": f"2026-12-2{i} 09:35:00",
                    "finished_at": f"2026-12-2{i} 09:36:12",
                    "summary": f"第 {i} 轮完成",
                    "stages": [{"title": "行情分析", "status": "done", "summary": "偏冷"}],
                },
            )

        rows = pipeline.list_history(self.db)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["id"], "aa000003")  # newest saved first
        self.assertEqual(rows[0]["stages"][0]["summary"], "偏冷")

        removed = pipeline.delete_history(self.db, "aa000002")
        self.assertTrue(removed)
        self.assertEqual([r["id"] for r in pipeline.list_history(self.db)], ["aa000003", "aa000001"])
        self.assertFalse(pipeline.delete_history(self.db, "nonexistent"))

    def test_server_pipeline_history_get_and_delete_routes(self) -> None:
        pipeline._save(
            self.db,
            {
                "id": "abcdef12",
                "status": "ok",
                "mode": "all",
                "started_at": "2026-12-26 15:10:00",
                "summary": "全量投研完成",
                "stages": [],
            },
        )
        handler_cls = server.make_handler(self.ctx)

        req_get = object.__new__(handler_cls)
        req_get.path = "/api/pipeline/history"
        req_get._send_json = Mock()
        req_get.do_GET()
        payload = req_get._send_json.call_args.args[0]
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["rows"]), 1)
        self.assertEqual(payload["rows"][0]["id"], "abcdef12")
        self.assertIn("market_slot", payload)

        req_del = object.__new__(handler_cls)
        req_del.path = "/api/pipeline/history/abcdef12"
        req_del._send_json = Mock()
        req_del.do_DELETE()
        del_payload = req_del._send_json.call_args.args[0]
        self.assertTrue(del_payload["ok"])
        self.assertTrue(del_payload["removed"])
        self.assertEqual(len(pipeline.list_history(self.db)), 0)

    def test_v600_ia_sidebar_and_tabs_preserved(self) -> None:
        html = Path("web/index.html").read_text(encoding="utf-8")
        css = Path("web/shell_v5.css").read_text(encoding="utf-8")
        pipe_js = Path("web/pipeline.js").read_text(encoding="utf-8")
        for needle in (
            "sp-nav-group",
            "投研决策",
            "市场与选股",
            "执行与复盘",
            'data-tab="pipeline"',
            'data-tab="boards"',
            'id="tab-pipeline"',
            'id="tab-boards"',
            'id="tab-hub"',
            'id="tab-chat"',
            'id="spBuyerAuditCard"',
            'id="mvMacroPulse"',
            'id="holdSubtabs"',
            'id="recSubtabs"',
            "Stock Pilot v6.1",
        ):
            self.assertIn(needle, html)
        self.assertIn("#spPipelineBar", css)
        self.assertIn("flex-direction: row !important", css)
        self.assertIn("return false;", pipe_js)


if __name__ == "__main__":
    unittest.main()
