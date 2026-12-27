# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v6.1 流水线卡顿修复/自愈 + 极速买卖扫描 + 定时调度 + Markdown/复盘回归测试（全离线）。"""

from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import pipeline, server
from backend.db import Database


class TestV610PipelineScheduleAndRecap(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        with pipeline._ACTIVE_LOCK:
            pipeline._ACTIVE_RUN_IDS.clear()
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE account SET cash = 20000 WHERE id = 1")
        self.db.get_real_account()

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            prices = {"512890": 1.10, "600030": 25.0}
            p = prices.get(code, 10.0)
            return {
                "code": code,
                "name": {"512890": "红利低波ETF", "600030": "中信证券"}.get(code, code),
                "is_etf": code.startswith(("5", "159")),
                "quote_freshness": {"state": "fresh"},
                "decision": {
                    "action": "WAIT",
                    "badge": "观望",
                    "hard_veto": False,
                    "last_price": p,
                    "last_pct": -1.2,
                    "headline": "震荡",
                },
                "kline_studio": {"current_state": {"label": "回踩中"}, "consensus": {"verdict": "中性", "bull": 3, "neutral": 3, "bear": 2}},
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        with pipeline._ACTIVE_LOCK:
            pipeline._ACTIVE_RUN_IDS.clear()
        self._tmp.cleanup()

    def test_stale_running_job_recovered_automatically(self) -> None:
        pipeline._save(
            self.db,
            {
                "id": "dead1234",
                "status": "running",
                "mode": "all",
                "started_at": "2026-12-27 00:11:09",
                "summary": "卡住的运行",
                "stages": [{"title": "策略选股", "status": "running", "summary": "运行中"}],
            },
        )
        rows = pipeline.list_history(self.db)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["stages"][0]["status"], "failed")
        self.assertIn("自动回收", rows[0]["summary"])

    def test_fast_scan_completes_with_holdings_buy_sell_scan_and_zero_llm(self) -> None:
        # 1) 模拟盘持有 512890（现价 1.10 <= 止损 1.15 -> SELL_STOP）
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('512890', '红利低波ETF', 1, 1000, 0, 1.20, 0.2, 1.15, 1.22, '2026-12-24', 't', 'p1', 1, '2026-12-24 10:00:00')"
            )
        # 2) 实盘持有 600030（无止损 -> ADD_STOP）
        self.db.create_or_add_holding(code="600030", name="中信证券", is_etf=False, qty=100, price=25.0, stop_loss=0.0, bought_date="2026-12-24", account_type="real")

        job = {
            "id": "fast0001",
            "status": "running",
            "mode": "smart_time",
            "scan_mode": "fast_scan",
            "started_at": "2026-12-27 10:00:00",
            "stages": [
                {"id": "market", "step": 1, "title": "行情分析", "status": "pending", "summary": "", "data": None},
                {"id": "select", "step": 2, "title": "策略选股", "status": "pending", "summary": "", "data": None},
                {"id": "stock", "step": 3, "title": "个股分析", "status": "pending", "summary": "", "data": None},
                {"id": "dispatch", "step": 4, "title": "交易计划 / 买卖扫描", "status": "pending", "summary": "", "data": None},
            ],
        }
        opts = dict(mode="smart_time", scan_mode="fast_scan", max_pick_prompts=3, max_stock_analyze=2, max_dispatch=2, add_real_plan=False, add_paper=False)

        with patch("backend.buyer_intel.fetch_market_macro_pulse", return_value={"margin": {"ok": False}, "emotion": {"ok": False}}), \
             patch("backend.buyer_intel.fetch_stock_buyer_audit", return_value={"ok": False}), \
             patch("backend.hub.build_hub_summary", return_value={"indices": [], "breadth": {}}), \
             patch("backend.llm.call_llm", side_effect=AssertionError("fast_scan must not call LLM")), \
             patch("backend.llm.ai_analyze_module", side_effect=AssertionError("fast_scan must not call LLM")):
            pipeline._run_pipeline_worker(self.ctx, job, opts)

        saved = pipeline.get_status(self.db, "fast0001")
        self.assertEqual(saved["status"], "ok")
        self.assertIn("极速量化初筛", saved["stages"][1]["summary"])
        self.assertGreater(len(saved["stages"][1]["data"]["kept_candidates"]), 0)
        hs = saved["stages"][3]["data"]["holdings_scan"]
        self.assertEqual(hs["total"], 2)
        sigs = {x["code"]: x["signal"] for x in hs["items"]}
        self.assertEqual(sigs["512890"], "SELL_STOP")
        self.assertEqual(sigs["600030"], "ADD_STOP")

    def test_pipeline_schedule_config_routes_and_triggers(self) -> None:
        handler_cls = server.make_handler(self.ctx)
        req_post = object.__new__(handler_cls)
        req_post.path = "/api/pipeline/schedule"
        req_post._read_json_body = Mock(return_value={"enabled": True, "interval_minutes": 15, "scan_mode": "fast_scan"})
        req_post._send_json = Mock()
        req_post.do_POST()
        cfg = req_post._send_json.call_args.args[0]["schedule"]
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["interval_minutes"], 15)

        req_get = object.__new__(handler_cls)
        req_get.path = "/api/pipeline/schedule"
        req_get._send_json = Mock()
        req_get.do_GET()
        self.assertEqual(req_get._send_json.call_args.args[0]["schedule"]["interval_minutes"], 15)

        # Pre-open trigger fires once
        with patch("backend.calendar_cn.is_trading_day", return_value=True), \
             patch("backend.pipeline.start_pipeline", return_value={"id": "p1"}) as mock_start:
            r1 = pipeline.maybe_run_scheduled(self.ctx, now=datetime(2026, 12, 28, 9, 18))
            r2 = pipeline.maybe_run_scheduled(self.ctx, now=datetime(2026, 12, 28, 9, 20))
            self.assertIsNotNone(r1)
            self.assertIsNone(r2)
            self.assertEqual(mock_start.call_count, 1)

        # Intraday trigger fires and respects emergency stop
        with patch("backend.calendar_cn.is_trading_day", return_value=True), \
             patch("backend.pipeline.start_pipeline", return_value={"id": "p2"}) as mock_start2:
            r3 = pipeline.maybe_run_scheduled(self.ctx, now=datetime(2026, 12, 28, 10, 5))
            self.assertIsNotNone(r3)
            self.assertEqual(mock_start2.call_args.args[1]["trigger"], "scheduled")
            r4 = pipeline.maybe_run_scheduled(self.ctx, now=datetime(2026, 12, 28, 10, 6))
            self.assertIsNone(r4)

        self.db.save_risk_config({"emergency_stop": True})
        with patch("backend.calendar_cn.is_trading_day", return_value=True), \
             patch("backend.pipeline.start_pipeline") as mock_start3:
            self.assertIsNone(pipeline.maybe_run_scheduled(self.ctx, now=datetime(2026, 12, 28, 15, 20)))
            mock_start3.assert_not_called()

    def test_all_mode_prompt_cap_and_coach_markdown_export(self) -> None:
        sel, _ = pipeline._select_stage2_prompts(self.db, "all", ["pullback"], 0, datetime(2026, 12, 28, 10, 0))
        self.assertLessEqual(len(sel), 8)
        coach_js = Path("web/coach.js").read_text(encoding="utf-8")
        self.assertIn("window.formatAiMarkdown = formatAiMarkdown;", coach_js)
        readme = Path("README.md").read_text(encoding="utf-8")
        self.assertTrue(readme.startswith('<div align="center">'))
        self.assertNotIn("file:///Users/", readme)

    def test_builtin_default_prompts_fallback_when_no_local_library(self) -> None:
        from backend import prompt_runner, selection_library as lib, selection_manual as manual
        missing_path = Path(self._tmp.name) / "nonexistent_selection_library.json"
        with patch.object(lib, "PATH", missing_path):
            self.assertEqual(lib.originals(), [])
            eff = lib.effective_originals()
            self.assertEqual(len(eff), 45)
            self.assertEqual(sum(1 for x in eff if x["kind"] == "pick"), 28)
            self.assertEqual(sum(1 for x in eff if x["kind"] == "analysis"), 17)
            self.assertTrue(all(x["key"].startswith("text_") and x.get("is_builtin") for x in eff))
            self.assertEqual({x["scope"] for x in eff}, {"market_pick", "market_analysis", "single_stock"})
            self.assertEqual({x["time_slot"] for x in eff}, {"morning", "intraday", "post_close", "anytime"})
            ds = lib.dedup_summary()
            self.assertEqual(ds["source_mode"], "builtin_default")
            self.assertEqual(ds["raw_total"], 53)
            self.assertEqual(ds["exact_duplicates_removed"], 8)
            self.assertEqual(ds["unique_total"], 45)
            self.assertEqual(len(manual.originals()), 45)
            self.assertEqual(manual._definition("text_1", {}, self.db)["key"], "text_1")
            self.assertEqual(prompt_runner._resolve_prompt(self.db, "text_1")["scope"], "market_pick")
            self.assertEqual(prompt_runner._resolve_prompt(self.db, "text_16")["scope"], "single_stock")
            sel, _ = pipeline._select_stage2_prompts(self.db, "smart_time", ["pullback"], 3, datetime(2026, 12, 28, 10, 0))
            self.assertEqual(len(sel), 3)
            self.assertTrue(all(x["key"].startswith("text_") for x in sel))

    def test_builtin_prompts_quality_hygiene(self) -> None:
        from backend import prompt_runner, selection_library as lib
        import re

        items = lib.builtin_originals()
        self.assertEqual(len(items), 45)
        bad_patterns = (
            r"go-stock",
            r"buy\(|sell\(",
            r"\{\{|\{date\}",
            r"2025年年报",
            r"调用工具|工具调用",
            r"保存股票推荐记录",
            r"复制粘贴到",
            r"确保总数≥150条",
            r"GetMarketData|GlobalStockIndexesReadable",
        )
        for item in items:
            txt = item["guide"]
            self.assertGreaterEqual(len(txt), 80, f"{item['key']} too short")
            for pat in bad_patterns:
                self.assertIsNone(re.search(pat, txt, re.I), f"{item['key']} matched forbidden pattern: {pat}")
        replaced = prompt_runner._replace_symbol_placeholder("分析 {公司名称}（{股票代码}）与【股票代码/名称】", "招商银行", "600036")
        self.assertEqual(replaced, "分析 招商银行（600036）与招商银行（600036）")

    def test_pipeline_merges_ai_recommend_records_and_selection_pool(self) -> None:
        from backend import selection_pool

        self.db.save_prompt_stock_picks([
            dict(
                job_id="j1",
                prompt_key="text_47",
                prompt_label="板块资金与六维选股",
                prompt_category="板块主线",
                prompt_style="short",
                code="002212",
                name="天融信",
                recommended_at="2026-12-27 19:33:00",
                snapshot_at="2026-12-27 19:33:00",
                rec_price=8.47,
                basis="龙虎榜资金集中",
                conclusion="测试",
                risks=[],
                model_name="deepseek",
            )
        ])
        self.db.save_state(
            selection_pool.LATEST,
            dict(
                at="2026-12-27 19:34:16",
                rows=[dict(code="600036", name="招商银行", score=93.2, blocked=False, reason="均线多头")],
            ),
        )
        job = {
            "id": "merge001",
            "status": "running",
            "mode": "smart_time",
            "scan_mode": "fast_scan",
            "started_at": "2026-12-27 19:35:00",
            "stages": [
                {"id": "market", "step": 1, "title": "行情分析", "status": "pending", "summary": "", "data": None},
                {"id": "select", "step": 2, "title": "策略选股", "status": "pending", "summary": "", "data": None},
                {"id": "stock", "step": 3, "title": "个股分析", "status": "pending", "summary": "", "data": None},
                {"id": "dispatch", "step": 4, "title": "交易计划 / 买卖扫描", "status": "pending", "summary": "", "data": None},
            ],
        }
        opts = dict(mode="smart_time", scan_mode="fast_scan", max_pick_prompts=3, max_stock_analyze=4, max_dispatch=2, add_real_plan=False, add_paper=False)
        with patch("backend.buyer_intel.fetch_market_macro_pulse", return_value={"margin": {"ok": False}, "emotion": {"ok": False}}), \
             patch("backend.buyer_intel.fetch_stock_buyer_audit", return_value={"ok": False}), \
             patch("backend.hub.build_hub_summary", return_value={"indices": [], "breadth": {}}):
            pipeline._run_pipeline_worker(self.ctx, job, opts)

        s2 = pipeline.get_status(self.db, "merge001")["stages"][1]["data"]
        kept_codes = {x["code"] for x in s2["kept_candidates"]}
        self.assertIn("002212", kept_codes)
        self.assertIn("600036", kept_codes)
        self.assertIn("AI推荐记录", s2["source_tag"])
        self.assertIn("统一选股池", s2["source_tag"])
        self.assertEqual(s2["ai_record_count"], 1)
        self.assertEqual(s2["pool_count"], 1)

        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertNotIn('id="accountToggle"', html)
        self.assertIn("AI推荐记录", html)
        wb_js = Path("web/workbench_v5.js").read_text(encoding="utf-8")
        self.assertIn("sp_pipe_form_v1", wb_js)

    def test_disclaimer_documents_and_ui_present(self) -> None:
        disc = Path("DISCLAIMER.md").read_text(encoding="utf-8")
        self.assertIn("仅供个人学习与量化研究", disc)
        self.assertIn("不构成任何形式的投资建议", disc)
        self.assertIn("MIT License", disc)
        readme = Path("README.md").read_text(encoding="utf-8")
        self.assertIn("DISCLAIMER.md", readme)
        self.assertIn("免责声明", readme)
        run_py = Path("run.py").read_text(encoding="utf-8")
        self.assertIn("不构成任何投资建议", run_py)
        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertIn('id="btnOpenDisclaimer"', html)
        self.assertIn('id="disclaimerModal"', html)
        self.assertIn("不构成任何投资建议", html)


if __name__ == "__main__":
    unittest.main()
