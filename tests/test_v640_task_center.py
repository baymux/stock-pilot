# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v6.4 任务执行中心（分类汇总 + 下次执行时间 + 详细执行日志 + 手动触发）测试。"""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend import schedules, server
from backend.db import Database


class TestV640TaskCenter(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.ctx = SimpleNamespace(
            db=self.db,
            autotrade=SimpleNamespace(run_tick=Mock()),
        )
        self.db.save_state(
            "runs:breadth",
            {"rows": [{"at": "2026-12-28 10:00:00", "state": "ok", "note": "有效资金记录 50", "duration": 2.3}]},
        )
        self.db.add_autotrade_log(event="SELL", code="159928", name="消费ETF", mode="paper", detail="止盈卖出测试")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_status_contains_4_modules_and_10_jobs(self) -> None:
        st = schedules.status(self.db)
        mod_keys = [m["key"] for m in st["modules"]]
        self.assertEqual(mod_keys, ["desk", "watch", "holdings", "review"])
        self.assertEqual(len(st["jobs"]), 10)
        self.assertNotIn("pipeline_schedule", st)
        self.assertNotIn("selection_schedule", st)

    def test_task_logs_all_categories_and_invalid_key(self) -> None:
        with self.assertRaises(ValueError):
            schedules.task_logs(self.db, "pipeline_auto")
        with self.assertRaises(ValueError):
            schedules.task_logs(self.db, "selection_pool")

        st_logs = schedules.task_logs(self.db, "strategy")
        self.assertTrue(st_logs["ok"])
        self.assertGreaterEqual(len(st_logs["trade_logs"]), 1)
        self.assertEqual(st_logs["trade_logs"][0]["code"], "159928")

        b_logs = schedules.task_logs(self.db, "breadth")
        self.assertEqual(b_logs["runs"][0]["note"], "有效资金记录 50")

        with self.assertRaises(ValueError):
            schedules.task_logs(self.db, "not_a_real_task")

    def test_http_routes_and_frontend_registration(self) -> None:
        handler_cls = server.make_handler(self.ctx)

        req_ok = object.__new__(handler_cls)
        req_ok.path = "/api/tasks/logs?key=breadth"
        req_ok._send_json = Mock()
        req_ok.do_GET()
        payload = req_ok._send_json.call_args.args[0]
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["task"]["key"], "breadth")

        req_bad = object.__new__(handler_cls)
        req_bad.path = "/api/tasks/logs?key=unknown_xyz"
        req_bad._send_json = Mock()
        req_bad.do_GET()
        self.assertEqual(req_bad._send_json.call_args.kwargs.get("status"), 400)

        req_run_bad = object.__new__(handler_cls)
        req_run_bad.path = "/api/tasks/run"
        req_run_bad._read_json_body = Mock(return_value={"key": "unknown_xyz"})
        req_run_bad._send_json = Mock()
        req_run_bad.do_POST()
        self.assertEqual(req_run_bad._send_json.call_args.kwargs.get("status"), 400)

        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="tasks"', html)
        self.assertIn('id="tab-tasks"', html)
        self.assertIn('id="taskLogModal"', html)
        self.assertIn('/tasks.js', html)
        app_js = Path("web/app.js").read_text(encoding="utf-8")
        self.assertIn('"tasks"', app_js)
        wb_js = Path("web/workbench_v5.js").read_text(encoding="utf-8")
        self.assertIn('tasks:', wb_js)
        self.assertTrue(Path("web/tasks.js").exists())


if __name__ == "__main__":
    unittest.main()
