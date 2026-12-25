# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.5.0 UX 大升级与全模块 AI 一键解读专项测试（全离线）。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import llm, operations
from backend.db import Database


class V350UxAiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.ctx = SimpleNamespace(db=self.db)

    def test_version_and_removed_tabs(self) -> None:
        self.assertEqual(operations.VERSION, "3.9.0")
        html = Path("web/index.html").read_text(encoding="utf-8")
        radar_js = Path("web/radar.js").read_text(encoding="utf-8")
        overview_js = Path("web/overview.js").read_text(encoding="utf-8")
        desktop_js = Path("web/desktop.js").read_text(encoding="utf-8")
        coach_js = Path("web/coach.js").read_text(encoding="utf-8")
        self.assertNotIn('data-mtab="universe"', html)
        self.assertNotIn('id="mtab-universe"', html)
        self.assertNotIn('data-mtab="flow"', html)
        self.assertNotIn('data-mtab="themes"', html)
        self.assertNotIn('data-mtab="events"', html)
        self.assertNotIn('id="mvFeedPanel"', html)
        self.assertNotIn('id="deskPlan"', html)
        self.assertNotIn('data-feed="flow"', html)
        self.assertNotIn("盯盘资金", html)
        self.assertIn("涨停与板块", html)
        self.assertIn('/coach.js', html)
        self.assertIn("coachAiModal", coach_js)
        self.assertIn("formatAiMarkdown", coach_js)
        self.assertNotIn("自动执行记录", radar_js)
        self.assertNotIn("触板样本未采集", radar_js)
        self.assertNotIn("data-plot=", radar_js)
        self.assertIn("rdSourceTip", radar_js)
        self.assertIn("今日涨停板块排行", radar_js)
        self.assertNotIn('feed==="flow"', overview_js)
        self.assertNotIn("universeForm", desktop_js)

    def test_ai_analyze_module_all_keys_and_invalid(self) -> None:
        self.assertEqual(len(llm.MODULE_COACH_META), 15)
        self.assertIn("hot", llm.MODULE_COACH_META)
        self.assertIn("notices", llm.MODULE_COACH_META)
        self.assertIn("lhb", llm.MODULE_COACH_META)
        self.assertIn("fundflow", llm.MODULE_COACH_META)
        self.assertIn("policy", llm.MODULE_COACH_META)
        bad = llm.ai_analyze_module(self.ctx, "unknown_mod", "hi")
        self.assertFalse(bad["ok"])
        self.assertIn("不支持", bad["error"])

        fake = {"ok": True, "model": "mock", "model_alias": "MockAI", "content": "【一句话结论】：偏强观察。"}
        with patch.object(llm, "call_llm", return_value=fake) as mocked:
            for key in llm.MODULE_COACH_META:
                res = llm.ai_analyze_module(self.ctx, key, f"{key} 样本数据")
                self.assertTrue(res["ok"], key)
                self.assertEqual(res["module"], key)
            self.assertEqual(mocked.call_count, 15)


if __name__ == "__main__":
    unittest.main()
