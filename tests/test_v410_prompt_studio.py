# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.1.0 提示词分类去重表 + 执行过程步骤 + 股票推荐记录专项测试（全离线）。"""

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from backend import operations, selection_library as lib, selection_manual as manual, selection_pool as pool, server
from backend.db import Database
import test_selection_prompts as base


class TestV410PromptStudio(unittest.TestCase):
    def test_version_and_library_metadata(self) -> None:
        self.assertEqual(operations.VERSION, "4.2.0")
        items = lib.originals()
        if not items:
            self.skipTest("local selection_library.json not present")
        self.assertEqual(len(items), 45)
        self.assertEqual(len({x["key"] for x in items}), 45)
        for it in items:
            self.assertTrue(it.get("category"))
            self.assertTrue(it.get("type_label"))
            self.assertTrue(it.get("purpose"))
            self.assertGreaterEqual(int(it.get("category_order") or 0), 1)
            self.assertLessEqual(int(it.get("category_order") or 0), 12)
        summary = lib.dedup_summary()
        self.assertEqual(summary["raw_total"], 53)
        self.assertEqual(summary["exact_duplicates_removed"], 8)
        self.assertEqual(summary["unique_total"], 45)
        self.assertEqual(len(summary["categories"]), 12)
        self.assertEqual(summary["pick_count"], 28)
        self.assertEqual(summary["analysis_count"], 17)
        by_key = {x["key"]: x for x in items}
        self.assertEqual(by_key["text_2"]["near_duplicate_of"], "text_25")

    def test_prompt_stock_picks_archived_only_for_pick_prompts_and_api_crud(self) -> None:
        sp = base.SelectionPrompts("runTest")
        sp.setUp()
        try:
            sp.execute()
            sp.now = sp.now.replace(hour=12)
            records = [
                dict(key="text_4", group="news", category="政策与事件", label="政策短线",
                     kind="pick", style="short", guide="按政策证据筛选"),
                dict(key="text_3", group="market", category="大盘与复盘", label="收盘复盘",
                     kind="analysis", style="", guide="分析市场风险"),
            ]
            with patch("backend.selection_library.originals", return_value=records):
                # 1. 执行选股提示词 -> 步骤完成并写入 prompt_stock_picks
                v_pick = manual.preview(sp.db, key="text_4")
                self.assertTrue(v_pick["ready"])
                cand = v_pick["candidates"][0]
                sp.model.return_value = dict(
                    ok=True,
                    model_alias="deepseek-test",
                    content=json.dumps({
                        "text_4": {
                            "conclusion": "政策催化与量价共振，列为重点跟踪观察。",
                            "codes": [cand["code"]],
                            "risks": ["追高风险"],
                            "evidence": [{"code": cand["code"], "basis": cand["basis"]}],
                        }
                    }),
                )
                job = manual.start(sp.db, {k: v_pick[k] for k in ("key", "at", "token")})
                self.assertEqual(len(job["steps"]), 4)
                finished = None
                for _ in range(250):
                    st = manual.jobs(sp.db)
                    if not st["prompt_running"]:
                        finished = st["prompt_jobs"][0]
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(finished)
                self.assertEqual(finished["status"], "ok")
                self.assertEqual(finished["saved_picks_count"], 1)
                self.assertTrue(all(s["status"] == "done" for s in finished["steps"]))

                # 2. 执行分析提示词 -> 不写入 prompt_stock_picks
                v_ana = manual.preview(sp.db, key="text_3")
                cand_a = v_ana["candidates"][0]
                sp.model.return_value = dict(
                    ok=True,
                    content=json.dumps({
                        "text_3": {
                            "conclusion": "大盘震荡分化，控制仓位。",
                            "codes": [],
                            "risks": ["量能不足"],
                            "evidence": [{"code": cand_a["code"], "basis": cand_a["basis"]}],
                        }
                    }),
                )
                manual.start(sp.db, {k: v_ana[k] for k in ("key", "at", "token")})
                for _ in range(250):
                    if not manual.jobs(sp.db)["prompt_running"]:
                        break
                    time.sleep(0.01)

                # 3. 查询 list_picks & 验证缓存现价涨跌
                sp.db.set_kline_cache(f"{cand['code']}:1d:240", {"bars": [{"close": float(cand["price"]) * 1.1}]})
                picks_res = manual.list_picks(sp.db)
                self.assertEqual(picks_res["summary"]["total_picks"], 1)
                self.assertEqual(picks_res["summary"]["unique_prompts"], 1)
                row = picks_res["items"][0]
                self.assertEqual(row["code"], cand["code"])
                self.assertEqual(row["prompt_key"], "text_4")
                self.assertEqual(row["prompt_label"], "政策短线")
                self.assertEqual(row["model_name"], "deepseek-test")
                self.assertAlmostEqual(row["return_pct"], 10.0, places=1)

                # 4. 直接调用真实 HTTP Handler 测试 GET/DELETE /api/selection/prompt-picks
                from unittest.mock import Mock
                handler_cls = server.make_handler(sp.ctx)
                req_get = object.__new__(handler_cls)
                req_get.path = "/api/selection/prompt-picks?prompt_key=text_4"
                req_get._send_json = Mock()
                req_get.do_GET()
                body = req_get._send_json.call_args.args[0]
                self.assertTrue(body["ok"])
                self.assertEqual(len(body["items"]), 1)
                pick_id = body["items"][0]["id"]

                req_del = object.__new__(handler_cls)
                req_del.path = f"/api/selection/prompt-picks/{pick_id}"
                req_del._send_json = Mock()
                req_del.do_DELETE()
                dbody = req_del._send_json.call_args.args[0]
                self.assertTrue(dbody["ok"])
                self.assertEqual(manual.list_picks(sp.db)["summary"]["total_picks"], 0)
        finally:
            sp.doCleanups()

    def test_frontend_static_structure(self) -> None:
        html = Path("web/index.html").read_text(encoding="utf-8")
        sel_js = Path("web/selection.js").read_text(encoding="utf-8")
        sel_css = Path("web/selection.css").read_text(encoding="utf-8")
        self.assertIn('data-rtab="picks"', html)
        self.assertIn('id="rtab-picks"', html)
        self.assertIn("股票推荐记录", html)
        self.assertIn("pk-unified-table", sel_js)
        self.assertIn("pk-card-grid", sel_js)
        self.assertIn("pk-stepper", sel_js)
        self.assertIn("data-exec-prompt", sel_js)
        self.assertIn("/api/selection/prompt-picks", sel_js)
        self.assertIn(".pk-modal-backdrop", sel_css)
        self.assertIn(".pk-stepper", sel_css)


if __name__ == "__main__":
    unittest.main()
