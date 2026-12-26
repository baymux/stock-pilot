# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.2.0 提示词工作台重构 + 自定义提示词 + 全市场/单股执行引擎测试（全离线）。"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import operations, prompt_runner, selection_library as lib, selection_manual as manual, server
from backend.db import Database


def _wait_job(db: Database, jid: str) -> dict:
    for _ in range(200):
        j = prompt_runner.get_job(db, jid)
        if j and j["status"] != "running":
            return j
        time.sleep(0.01)
    raise AssertionError("studio job did not finish in time")


class TestV420CustomPromptsAndRunner(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=Mock())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_version_and_scope_classification(self) -> None:
        self.assertEqual(operations.VERSION, "4.2.0")
        items = lib.originals()
        if not items:
            self.skipTest("local selection_library.json not present")
        by_key = {x["key"]: x for x in items}
        for k in ("text_16", "text_32", "text_33", "text_34", "text_41", "text_42", "text_45"):
            self.assertTrue(by_key[k]["requires_symbol"], f"{k} should require symbol")
            self.assertEqual(by_key[k]["scope"], "single_stock")
        self.assertEqual(by_key["text_1"]["scope"], "market_pick")
        self.assertFalse(by_key["text_1"]["requires_symbol"])
        self.assertEqual(by_key["text_3"]["scope"], "market_analysis")
        self.assertEqual(by_key["text_30"]["scope"], "market_analysis")

    def test_custom_prompt_crud_and_validation(self) -> None:
        with self.assertRaises(ValueError):
            manual.save_custom(self.db, {"label": "", "guide": "内容足够长"})
        with self.assertRaises(ValueError):
            manual.save_custom(self.db, {"label": "太短", "guide": "短"})

        created = manual.save_custom(
            self.db,
            {
                "label": "高股息防御",
                "kind": "pick",
                "category": "价值与财务",
                "style": "long",
                "purpose": "筛选高股息稳健龙头",
                "guide": "请结合全市场资金流与估值筛选高股息低波动龙头标的",
            },
        )
        self.assertTrue(created["key"].startswith("custom_"))
        self.assertTrue(created["is_custom"])
        self.assertEqual(created["scope"], "market_pick")
        self.assertEqual(len(manual.custom_prompts(self.db)), 1)

        updated = manual.save_custom(
            self.db,
            {
                "label": "个股财报深挖",
                "kind": "analysis",
                "category": "我的专题",
                "requires_symbol": True,
                "purpose": "深挖单股财务质量",
                "guide": "请对指定股票的财报、ROE与现金流进行深度分析",
            },
            prompt_key=created["key"],
        )
        self.assertEqual(updated["label"], "个股财报深挖")
        self.assertEqual(updated["scope"], "single_stock")
        self.assertTrue(updated["requires_symbol"])

        # Handler DELETE
        handler_cls = server.make_handler(self.ctx)
        req_del = object.__new__(handler_cls)
        req_del.path = f"/api/selection/custom-prompts/{created['key']}"
        req_del._send_json = Mock()
        req_del.do_DELETE()
        self.assertTrue(req_del._send_json.call_args.args[0]["ok"])
        self.assertEqual(len(manual.custom_prompts(self.db)), 0)

    def test_studio_runner_single_stock_requires_symbol_and_returns_markdown(self) -> None:
        cp = manual.save_custom(
            self.db,
            {
                "label": "机构诊股",
                "kind": "analysis",
                "category": "价值与财务",
                "requires_symbol": True,
                "guide": "请对【股票代码/名称】进行机构级分析",
            },
        )
        with self.assertRaises(ValueError):
            prompt_runner.start(self.ctx, {"key": cp["key"], "symbol": ""})

        self.ctx.analyze_symbol.return_value = {
            "code": "000831",
            "name": "中国稀土",
            "is_etf": False,
            "market_time": "2026-12-25 15:00:00",
            "decision": {"last_price": 42.5, "last_pct": 1.2, "pct_5d": 3.4, "badge": "观察", "trend": "向上", "headline": "震荡偏强"},
            "kline_studio": {"current_state": {"label": "回踩买点", "reason": "缩量回踩20日线"}, "consensus": {"verdict": "偏多", "bull": 5, "neutral": 2, "bear": 1, "items": []}},
            "indicators": {"ma5": [42.0], "ma10": [41.5], "ma20": [41.0], "ma60": [40.0]},
            "chanlun": {"pens": [], "centers": []},
            "quote_freshness": {"label": "收盘"},
        }
        with (
            patch.object(prompt_runner, "fetch_enriched_stock_intel", return_value={"fundamentals": {"pe_ttm": 25.0, "pb": 3.2}, "announcements": [], "reports": [], "longhubang": [], "base_news": []}),
            patch.object(prompt_runner.llm, "call_llm", return_value={"ok": True, "model_alias": "test-llm", "content": "## 分析结论\n\n基本面稳健，关注20日线支撑。"}),
        ):
            job = prompt_runner.start(self.ctx, {"key": cp["key"], "symbol": "000831"})
            done = _wait_job(self.db, job["id"])
        self.assertEqual(done["status"], "ok")
        self.assertEqual(done["target_code"], "000831")
        self.assertIn("基本面稳健", done["report_markdown"])
        self.assertEqual(done["saved_picks_count"], 0)
        self.assertTrue(all(s["status"] == "done" for s in done["steps"]))

    def test_studio_runner_market_pick_archives_picks_with_fallback_parsing(self) -> None:
        cp = manual.save_custom(
            self.db,
            {
                "label": "全市场短线精选",
                "kind": "pick",
                "category": "短线突破",
                "style": "short",
                "guide": "结合全市场资金流和热点选出强势标的",
            },
        )
        fake_reply = (
            "## 市场研判\n\n今日资金回流消费与金融。\n\n"
            "```json\n"
            '{"picks":[{"code":"600519","name":"贵州茅台","reason":"估值修复且资金回流","risk":"消费复苏不及预期"}]}\n'
            "```"
        )
        with (
            patch.object(prompt_runner, "fetch_market_overview", return_value={"indices": [{"name": "上证指数", "price": 3400, "pct": 0.5}], "breadth": {"up": 3000, "down": 1800, "temp_label": "偏暖", "temp_score": 62}, "top_sectors": [], "worst_sectors": []}),
            patch.object(prompt_runner, "get_fund_flow_overview", return_value={"industry": {"inflow": [{"name": "白酒", "net_inflow": 8e8}], "outflow": []}, "concept": {"inflow": []}}),
            patch.object(prompt_runner, "fetch_hot_stocks_cn", return_value={"items": [{"code": "600519", "name": "贵州茅台", "price": 1520.0, "change_pct": 1.8}]}),
            patch.object(prompt_runner, "fetch_hot_stocks", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_lhb_daily", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_concept_events", return_value={"days": []}),
            patch.object(prompt_runner, "fetch_market_news", return_value=[{"time": "15:00", "title": "政策支持内需"}]),
            patch.object(prompt_runner.llm, "call_llm", return_value={"ok": True, "model_alias": "test-llm", "content": fake_reply}),
        ):
            job = prompt_runner.start(self.ctx, {"key": cp["key"]})
            done = _wait_job(self.db, job["id"])
        self.assertEqual(done["status"], "ok")
        self.assertEqual(done["saved_picks_count"], 1)
        self.assertNotIn("```json", done["report_markdown"])
        picks = manual.list_picks(self.db)["items"]
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["code"], "600519")
        self.assertEqual(picks[0]["prompt_key"], cp["key"])
        self.assertEqual(picks[0]["prompt_category"], "短线突破")
        self.assertEqual(picks[0]["rec_price"], 1520.0)

    def test_extract_picks_safe_numbered_fallback_and_fund_flow_items(self) -> None:
        pool_map = {
            "002086": {"code": "002086", "name": "东方海洋", "price": 7.06},
            "002242": {"code": "002242", "name": "九阳股份", "price": 30.0},
            "600690": {"code": "600690", "name": "海尔智家", "price": 26.5},
            "601318": {"code": "601318", "name": "中国平安", "price": 52.1},
        }
        md = (
            "## 说明\n\n"
            "已排除 002086 东方海洋（跌停）与 002242 九阳股份（下跌）。\n\n"
            "### 候选标的\n"
            "1. **600690 海尔智家｜家电龙头，规则分 88.8**\n"
            "2. **601318 中国平安｜综合金融，低估值**\n"
            "3. **002086 东方海洋｜跌停回避**\n"
        )
        _, picks = prompt_runner._extract_picks(md, pool_map)
        self.assertEqual([p["code"] for p in picks], ["600690", "601318"])

        # Fund flow `items` shape (real Eastmoney overview format)
        fake_ff = {
            "industry": {
                "items": [
                    {"name": "软件开发", "net_inflow": 9.6e8, "is_noise": False},
                    {"name": "噪音项", "net_inflow": 5.0e8, "is_noise": True},
                    {"name": "半导体", "net_inflow": -4.7e9, "is_noise": False},
                ]
            },
            "concept": {
                "items": [
                    {"name": "信创", "net_inflow": 6.2e8, "is_noise": False},
                ]
            },
        }
        with (
            patch.object(prompt_runner, "fetch_market_overview", return_value={"indices": [{"name": "上证", "price": 3400, "pct": 0.2}], "breadth": {}}),
            patch.object(prompt_runner, "get_fund_flow_overview", return_value=fake_ff),
            patch.object(prompt_runner, "fetch_hot_stocks_cn", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_hot_stocks", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_lhb_daily", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_concept_events", return_value={"days": []}),
            patch.object(prompt_runner, "fetch_market_news", return_value=[]),
        ):
            dossier, _, summary = prompt_runner._collect_market_wide(self.ctx, {"style": "long", "group": "value"})
        self.assertIn("2 个资金主线", summary)
        self.assertIn("软件开发", dossier)
        self.assertIn("半导体", dossier)
        self.assertIn("信创", dossier)
        self.assertNotIn("噪音项", dossier)

    def test_multi_model_cross_validation_market_pick_and_partial_failure(self) -> None:
        cp = manual.save_custom(
            self.db,
            {
                "label": "三模型交叉选股",
                "kind": "pick",
                "category": "短线突破",
                "style": "short",
                "guide": "请结合全市场资金流和政策选出短线机会标的",
            },
        )
        fake_models = [
            {"id": "m1", "alias": "模型A", "provider": "deepseek", "base_url": "https://api.a.com/v1", "api_key": "k1", "model": "a"},
            {"id": "m2", "alias": "模型B", "provider": "custom", "base_url": "https://api.b.com/v1", "api_key": "k2", "model": "b"},
            {"id": "m3", "alias": "模型C", "provider": "custom", "base_url": "https://api.c.com/v1", "api_key": "k3", "model": "c"},
        ]

        def fake_call_llm(db, prompt_key, user_msg, **kw):
            mid = kw.get("model_id")
            if mid == "m1":
                return {"ok": True, "model_alias": "模型A", "model": "a", "finish_reason": "stop", "content": '## A报告\n看好茅台与平安\n```json\n{"picks":[{"code":"600519","name":"贵州茅台","reason":"A看好估值","risk":"需求"},{"code":"601318","name":"中国平安","reason":"A看好保险","risk":"利率"}]}\n```'}
            if mid == "m2":
                return {"ok": True, "model_alias": "模型B", "model": "b", "finish_reason": "stop", "content": '## B报告\n看好茅台\n```json\n{"picks":[{"code":"600519","name":"贵州茅台","reason":"B看好现金流","risk":"消费"}]}\n```'}
            return {"ok": False, "error": "模型C限流超时"}

        with (
            patch.object(self.db, "get_llm_config", return_value={"active_model_id": "m1", "models": fake_models}),
            patch.object(prompt_runner, "fetch_market_overview", return_value={"indices": [], "breadth": {}}),
            patch.object(prompt_runner, "get_fund_flow_overview", return_value={"industry": {"items": []}, "concept": {"items": []}}),
            patch.object(prompt_runner, "fetch_hot_stocks_cn", return_value={"items": [{"code": "600519", "name": "贵州茅台", "price": 1520.0}]}),
            patch.object(prompt_runner, "fetch_hot_stocks", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_lhb_daily", return_value={"items": []}),
            patch.object(prompt_runner, "fetch_concept_events", return_value={"days": []}),
            patch.object(prompt_runner, "fetch_market_news", return_value=[]),
            patch.object(prompt_runner.llm, "call_llm", side_effect=fake_call_llm),
        ):
            job = prompt_runner.start(self.ctx, {"key": cp["key"]})
            done = _wait_job(self.db, job["id"])

        self.assertEqual(done["status"], "ok")
        self.assertEqual(len(done["model_results"]), 3)
        xv = done["cross_validation"]
        self.assertEqual(xv["total_models"], 3)
        self.assertEqual(xv["ok_models"], 2)
        self.assertEqual(xv["failed_models"], 1)
        self.assertEqual(xv["consensus_label"], "全票共识")
        # 600519 has 2/2 full consensus and ranks first; 601318 has 1/2
        self.assertEqual([p["code"] for p in xv["consensus_picks"]], ["600519", "601318"])
        self.assertEqual(xv["consensus_picks"][0]["vote_count"], 2)
        self.assertEqual(xv["consensus_picks"][0]["consensus_level"], "全票共识")
        self.assertEqual(xv["consensus_picks"][1]["vote_count"], 1)
        # Deduplicated archive: 2 picks saved (not 3)
        picks = manual.list_picks(self.db)["items"]
        self.assertEqual(len(picks), 2)
        self.assertIn("全票共识 2/2", next(x for x in picks if x["code"] == "600519")["basis"])

    def test_module_ai_review_prompts_are_distinct_and_returned(self) -> None:
        from backend import llm
        prompts = llm.MODULE_SYSTEM_PROMPTS
        for key in ("overview", "watch", "boards", "fundflow", "lhb", "hot", "notices", "policy", "recommend", "chart", "plan", "holdings", "review"):
            self.assertIn(key, prompts)
            title, body = prompts[key]
            self.assertTrue(len(title) >= 6)
            self.assertTrue(len(body) >= 120)
        bodies = [b for _, b in prompts.values()]
        self.assertEqual(len(set(bodies)), len(bodies), "each module must have its own dedicated prompt")
        with patch.object(llm, "call_llm", return_value={"ok": True, "model_alias": "test", "content": "结论"}):
            r = llm.ai_analyze_module(self.ctx, "chart", "现价 42.5")
        self.assertTrue(r["ok"])
        self.assertEqual(r["prompt_title"], prompts["chart"][0])
        self.assertEqual(r["prompt_system"], prompts["chart"][1])

    def test_analysis_records_auto_archive_and_api_crud(self) -> None:
        cp = manual.save_custom(
            self.db,
            {
                "label": "机构诊股记录测试",
                "kind": "analysis",
                "category": "价值与财务",
                "requires_symbol": True,
                "guide": "请深度分析【股票代码/名称】估值与护城河",
            },
        )
        self.ctx.analyze_symbol.return_value = {
            "code": "000831",
            "name": "中国稀土",
            "is_etf": False,
            "market_time": "2026-12-26 15:00:00",
            "decision": {"last_price": 42.5, "last_pct": 1.2, "pct_5d": 3.4, "badge": "观察", "trend": "向上", "headline": "震荡偏强"},
            "kline_studio": {"current_state": {"label": "回踩买点", "reason": "缩量回踩"}, "consensus": {"verdict": "偏多", "bull": 5, "neutral": 2, "bear": 1, "items": []}},
            "indicators": {},
            "chanlun": {"pens": [], "centers": []},
            "quote_freshness": {"label": "收盘"},
        }
        with (
            patch.object(prompt_runner, "fetch_enriched_stock_intel", return_value={"fundamentals": {"pe_ttm": 25.0}, "announcements": [], "reports": [], "longhubang": [], "base_news": []}),
            patch.object(prompt_runner.llm, "call_llm", return_value={"ok": True, "model_alias": "test-llm", "content": "## 结论\n建议观望等回踩"}),
        ):
            job = prompt_runner.start(self.ctx, {"key": cp["key"], "symbol": "000831"})
            done = _wait_job(self.db, job["id"])
        self.assertEqual(done["status"], "ok")
        self.assertGreater(done.get("analysis_record_id", 0), 0)

        listing = prompt_runner.list_analysis_records(self.db)
        self.assertEqual(listing["summary"]["total"], 1)
        self.assertEqual(listing["summary"]["single_stock_count"], 1)
        rec_id = listing["items"][0]["id"]
        self.assertEqual(listing["items"][0]["target_code"], "000831")

        # Handler DELETE
        handler_cls = server.make_handler(self.ctx)
        req_del = object.__new__(handler_cls)
        req_del.path = f"/api/selection/analysis-records/{rec_id}"
        req_del._send_json = Mock()
        req_del.do_DELETE()
        self.assertTrue(req_del._send_json.call_args.args[0]["ok"])
        self.assertEqual(prompt_runner.list_analysis_records(self.db)["summary"]["total"], 0)

    def test_pool_dispatch_converges_filters_and_creates_paper_and_real_plan(self) -> None:
        from backend import pool_dispatch, selection_pool
        self.db.save_real_account_cash = getattr(self.db, "save_real_account_cash", None)
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 20000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 50000 WHERE id = 1")
        self.db.save_prompt_stock_picks([
            {"job_id": "j1", "prompt_key": "text_1", "prompt_label": "价值粗选", "code": "510300", "name": "沪深300ETF", "recommended_at": "2026-12-26 10:00:00", "rec_price": 4.0, "basis": "共识看好"},
            {"job_id": "j2", "prompt_key": "text_2", "prompt_label": "短线强攻", "code": "002086", "name": "东方海洋", "recommended_at": "2026-12-26 10:05:00", "rec_price": 7.0, "basis": "大涨追高"},
        ])
        collected = selection_pool.collect(self.db)
        self.assertIn("510300", collected)
        self.assertIn("002086", collected)

        def fake_analyze(code, period="1d", force_refresh=False):
            if code == "002086":
                return {"code": code, "name": "东方海洋", "is_etf": False, "quote_freshness": {"state": "live"},
                        "decision": {"action": "FORBID", "badge": "禁止买入", "headline": "大涨禁止追高", "last_price": 7.06}}
            return {"code": code, "name": "沪深300ETF", "is_etf": True, "quote_freshness": {"state": "live"},
                    "decision": {"action": "BUY", "badge": "建议买入", "headline": "回踩支撑", "last_price": 4.0, "stop_loss": 3.88, "buy_low": 3.96, "buy_high": 4.02},
                    "indicators": {"ma20": [3.95], "atr": [0.06]}}

        self.ctx.analyze_symbol.side_effect = fake_analyze
        res = pool_dispatch.review_and_dispatch(self.ctx, max_count=3)
        self.assertTrue(res["ok"])
        self.assertEqual([p["code"] for p in res["added_plans"]], ["510300"])
        self.assertEqual([o["code"] for o in res["added_paper_orders"]], ["510300"])
        self.assertTrue(any(s["code"] == "002086" for s in res["skipped"]))

        # Deduplication on second run
        res2 = pool_dispatch.review_and_dispatch(self.ctx, max_count=3)
        self.assertEqual(len(res2["added_plans"]), 0)
        self.assertEqual(len(res2["added_paper_orders"]), 0)
        self.assertEqual(len(res2["existing_plans"]), 1)
        self.assertEqual(len(res2["existing_paper_orders"]), 1)

        # Emergency stop guard
        self.db.save_risk_config({"emergency_stop": True})
        res3 = pool_dispatch.review_and_dispatch(self.ctx, max_count=3)
        self.assertFalse(res3["ok"])

    def test_schedules_status_grouped_by_module_with_selection_schedule(self) -> None:
        from backend import schedules
        st = schedules.status(self.db)
        mod_keys = [m["key"] for m in st["modules"]]
        self.assertEqual(mod_keys, ["desk", "selection", "watch", "holdings", "review"])
        for j in st["jobs"]:
            self.assertIn(j["module"], mod_keys)
            self.assertTrue(j["module_label"])
            self.assertTrue(j["what"])
            self.assertTrue(j["window"])
        sel = st["selection_schedule"]
        self.assertIsNotNone(sel)
        self.assertEqual(sel["key"], "selection_pool")
        self.assertEqual(sel["module"], "selection")
        self.assertTrue(sel["what"])
        self.assertIsInstance(sel["times"], list)
        self.assertIsInstance(sel["runs"], list)

        idx_html = Path("web/index.html").read_text(encoding="utf-8")
        ws_js = Path("web/workspace.js").read_text(encoding="utf-8")
        ws_css = Path("web/workspace.css").read_text(encoding="utf-8")
        self.assertNotIn('id="poolSettings"', idx_html)
        self.assertNotIn('class="watch-rules"', idx_html)
        self.assertIn("openTimerHistoryModal", ws_js)
        self.assertIn("data-timer-history", ws_js)
        self.assertIn(".tm-module", ws_css)
        self.assertIn(".tm-h-modal", ws_css)

    def test_nl_screener_ashare_preset_prefers_fast_eastmoney(self) -> None:
        handler_cls = server.make_handler(self.ctx)
        req = object.__new__(handler_cls)
        req.path = "/api/screener/nl"
        req._read_json_body = Mock(return_value={"keyword": "A股价格低于10元，成交额至少1亿元", "only_affordable": False, "run_safety_check": False})
        req._send_json = Mock()
        with (
            patch.object(server, "search_eastmoney_smart_tag", return_value={"ok": True, "source": "eastmoney", "items": [{"code": "600000", "name": "浦发银行", "price": 9.5, "min_lot_cost": 950.0}], "total": 1}) as em_mock,
            patch.object(server.market_snapshot, "preset_search") as snap_mock,
        ):
            req.do_POST()
            em_mock.assert_called_once()
            snap_mock.assert_not_called()
        payload = req._send_json.call_args.args[0]
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["source"], "eastmoney")

        # Fallback when eastmoney fails
        req2 = object.__new__(handler_cls)
        req2.path = "/api/screener/nl"
        req2._read_json_body = Mock(return_value={"keyword": "A股价格低于10元，成交额至少1亿元", "only_affordable": False, "run_safety_check": False})
        req2._send_json = Mock()
        with (
            patch.object(server, "search_eastmoney_smart_tag", return_value={"ok": False, "items": []}) as em_mock2,
            patch.object(server.market_snapshot, "preset_search", return_value={"ok": True, "source": "snapshot", "items": [], "total": 0}) as snap_mock2,
        ):
            req2.do_POST()
            em_mock2.assert_called_once()
            snap_mock2.assert_called_once()

    def test_frontend_static_redesign_present(self) -> None:
        sel_js = Path("web/selection.js").read_text(encoding="utf-8")
        sel_css = Path("web/selection.css").read_text(encoding="utf-8")
        idx_html = Path("web/index.html").read_text(encoding="utf-8")
        coach_js = Path("web/coach.js").read_text(encoding="utf-8")
        self.assertIn('data-rtab="library">AI 选股<', idx_html)
        for keep in ("pool", "library", "picks", "analyses", "nl_screen", "tree", "kol_audit"):
            self.assertIn(f'data-rtab="{keep}"', idx_html)
        for gone in ("trace", "list", "quick", "rules"):
            self.assertNotIn(f'data-rtab="{gone}"', idx_html)
        self.assertIn("pickAffordable", sel_js)
        self.assertIn("selectionAnalyzeSymbol", sel_js)
        self.assertNotIn("提示词与定时", idx_html)
        self.assertNotIn("提示词与定时", coach_js)
        self.assertNotIn("提示词与定时", sel_js)
        self.assertNotIn("pk-studio-top", sel_js)
        self.assertNotIn("「类别」指投资主题方向", sel_js)
        self.assertNotIn("pk-studio-top", sel_css)
        self.assertIn("pk-cat-pills", sel_js)
        self.assertIn("pk-model-tabs", sel_js)
        self.assertIn("pk-xv-card", sel_js)
        self.assertIn("pk-card-grid", sel_js)
        self.assertIn("pk-unified-table", sel_js)
        self.assertIn("data-new-prompt", sel_js)
        self.assertIn("/api/selection/studio-run", sel_js)
        self.assertIn("/api/selection/custom-prompts", sel_js)
        self.assertIn(".pk-card-grid", sel_css)
        self.assertIn(".pk-cat-pills", sel_css)
        self.assertIn(".picks .pk-cat-pill", sel_css)
        self.assertIn(".pk-model-tabs", sel_css)
        self.assertIn(".pk-xv-card", sel_css)
        self.assertIn(".pk-unified-table", sel_css)


if __name__ == "__main__":
    unittest.main()
