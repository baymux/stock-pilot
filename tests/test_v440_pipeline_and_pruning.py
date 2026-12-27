# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.4.0 四步递进投研流水线、按时段智能/全量执行、选股去芜存菁与模拟持仓止损单测试（全离线）。"""

from datetime import datetime
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import (
    pipeline,
    pool_dispatch,
    prompt_runner,
    selection_library as lib,
    selection_manual as manual,
    selection_pool,
)
from backend.db import Database


def _wait_pipeline(db: Database, pid: str) -> dict:
    for _ in range(300):
        j = pipeline.get_status(db, pid)
        if j and j["status"] != "running":
            return j
        time.sleep(0.01)
    raise AssertionError("pipeline did not finish in time")


class TestV440PipelineAndPruning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE account SET cash = 50000 WHERE id = 1")
            self.db._conn.execute("UPDATE real_account SET cash = 30000, deposited_capital = 30000 WHERE id = 1")

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            if code == "600519":
                return {
                    "code": code,
                    "name": "贵州茅台",
                    "is_etf": False,
                    "quote_freshness": {"state": "fresh"},
                    "decision": {"action": "FORBID", "badge": "红灯禁追", "hard_veto": True, "last_price": 1500.0, "last_pct": 1.2, "headline": "高价且风险红灯"},
                    "indicators": {"ma20": [1480.0], "atr": [25.0]},
                    "kline_studio": {"current_state": {"label": "高位禁追"}, "consensus": {"verdict": "偏空", "bull": 1, "neutral": 2, "bear": 5}},
                }
            if code == "000001":
                return {
                    "code": code,
                    "name": "平安银行",
                    "is_etf": False,
                    "quote_freshness": {"state": "fresh"},
                    "decision": {"action": "SELL", "badge": "卖出信号", "hard_veto": False, "last_price": 9.5, "last_pct": -3.1, "headline": "跌破均线触发卖点"},
                    "indicators": {"ma20": [10.2], "atr": [0.22]},
                    "kline_studio": {"current_state": {"label": "破位卖出"}, "consensus": {"verdict": "偏空", "bull": 0, "neutral": 2, "bear": 6}},
                }
            return {
                "code": code,
                "name": {"600030": "中信证券", "000002": "万科A", "000003": "样本坏票"}.get(code, f"股票{code}"),
                "is_etf": code.startswith(("5", "159")),
                "quote_freshness": {"state": "fresh"},
                "decision": {"action": "BUY", "badge": "建议买入", "hard_veto": False, "last_price": 12.0, "last_pct": 0.8, "headline": "回踩确认中"},
                "indicators": {"ma20": [11.8], "atr": [0.25]},
                "kline_studio": {"current_state": {"label": "回踩低吸"}, "consensus": {"verdict": "偏多", "bull": 5, "neutral": 2, "bear": 1}},
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_time_slot_classification_and_eligibility(self) -> None:
        t_morning = datetime(2026, 12, 28, 10, 0)     # 周一早盘
        t_afternoon = datetime(2026, 12, 28, 13, 30)  # 周一午盘
        t_post = datetime(2026, 12, 28, 15, 30)       # 周一盘后

        p_morning = {"label": "早盘选股指标体系", "category": "早盘量价"}
        p_post = {"label": "生成 A 股每日收盘复盘报告", "category": "大盘与复盘"}
        p_intraday = {"label": "超短线交易大师", "category": "短线突破"}
        p_any = {"label": "价值粗选", "category": "价值与财务"}

        with patch("backend.calendar_cn.is_trading_day", return_value=True):
            self.assertTrue(lib.check_prompt_time_eligibility(p_morning, t_morning)[0])
            self.assertFalse(lib.check_prompt_time_eligibility(p_post, t_morning)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_intraday, t_morning)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_any, t_morning)[0])

            self.assertFalse(lib.check_prompt_time_eligibility(p_morning, t_afternoon)[0])
            self.assertFalse(lib.check_prompt_time_eligibility(p_post, t_afternoon)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_intraday, t_afternoon)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_any, t_afternoon)[0])

            self.assertFalse(lib.check_prompt_time_eligibility(p_morning, t_post)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_post, t_post)[0])
            self.assertFalse(lib.check_prompt_time_eligibility(p_intraday, t_post)[0])
            self.assertTrue(lib.check_prompt_time_eligibility(p_any, t_post)[0])

    def test_prune_and_restore_pool_and_picks(self) -> None:
        self.db.save_state(
            selection_pool.LATEST,
            {
                "at": "2026-12-28 13:30:00",
                "mode": "caution",
                "rows": [
                    {"code": "600000", "name": "浦发银行", "etf": False, "score": 80, "action": "WAIT", "price": 9.5, "lot": 950, "state": "live", "hits": {}},
                    {"code": "600030", "name": "中信证券", "etf": False, "score": 85, "action": "WAIT", "price": 20.0, "lot": 2000, "state": "live", "hits": {}},
                ],
            },
        )
        self.db.save_prompt_stock_picks([
            {"job_id": "j1", "prompt_key": "text_1", "prompt_label": "价值粗选", "code": "600000", "name": "浦发银行", "recommended_at": "2026-12-28 13:30:00", "rec_price": 9.5},
            {"job_id": "j1", "prompt_key": "text_1", "prompt_label": "价值粗选", "code": "600030", "name": "中信证券", "recommended_at": "2026-12-28 13:30:00", "rec_price": 20.0},
        ])

        n = selection_pool.mark_pruned(self.db, [{"code": "600000", "name": "浦发银行", "reason": "触发风控红灯"}])
        self.assertEqual(n, 1)

        v = selection_pool.view(self.db)
        self.assertEqual([r["code"] for r in v["run"]["rows"]], ["600030"])
        self.assertEqual(v["pruned_count"], 1)

        active_picks = self.db.list_prompt_stock_picks()
        self.assertEqual([p["code"] for p in active_picks], ["600030"])
        all_picks = self.db.list_prompt_stock_picks(include_pruned=True)
        self.assertEqual(len(all_picks), 2)

        restored = selection_pool.clear_pruned(self.db)
        self.assertEqual(restored, 1)
        self.assertEqual(selection_pool.view(self.db)["pruned_count"], 0)
        self.assertEqual(len(self.db.list_prompt_stock_picks()), 2)

    def test_pool_dispatch_prunes_unsuitable_and_adds_paper_sell(self) -> None:
        # 预置一笔模拟盘持仓（000001 触发卖出信号）
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('000001', '平安银行', 0, 200, 0, 10.5, 5.0, 10.0, 10.8, '2026-12-25', 'test', 'pos1', 1, '2026-12-25 10:00:00')"
            )
        self.db.save_state(
            selection_pool.LATEST,
            {
                "at": "2026-12-28 13:30:00",
                "mode": "caution",
                "rows": [
                    {"code": "600519", "name": "贵州茅台", "etf": False, "score": 90, "action": "WAIT", "price": 1500.0, "lot": 150000, "state": "live", "hits": {}},
                    {"code": "600030", "name": "中信证券", "etf": False, "score": 86, "action": "WAIT", "price": 12.0, "lot": 1200, "state": "live", "hits": {}},
                ],
            },
        )
        res = pool_dispatch.review_and_dispatch(self.ctx, max_count=3, add_paper=True, add_real_plan=True, prune_unsuitable=True)
        self.assertTrue(res["ok"])
        self.assertEqual([x["code"] for x in res["added_paper_sells"]], ["000001"])
        self.assertEqual([x["code"] for x in res["added_plans"]], ["600030"])
        self.assertEqual([x["code"] for x in res["added_paper_orders"]], ["600030"])
        self.assertIn("600519", [x["code"] for x in res["skipped"]])
        self.assertGreaterEqual(res["pruned_count"], 1)
        self.assertIn("600519", selection_pool.get_pruned(self.db))

    def test_batch_resolve_smart_time_vs_all_no_cap(self) -> None:
        # 构造 8 条自定义选股提示词，验证 all 模式不设 6 条上限
        created_keys = []
        for i in range(8):
            item = manual.save_custom(self.db, {
                "label": f"自定义策略{i}",
                "kind": "pick",
                "category": "价值与财务",
                "style": "long",
                "purpose": "test",
                "guide": "请筛选符合条件且资金流健康的优质标的",
            })
            created_keys.append(item["key"])
        t_afternoon = datetime(2026, 12, 28, 13, 30)
        with patch("backend.calendar_cn.is_trading_day", return_value=True):
            sel_all, skip_all = prompt_runner._resolve_batch_prompts(self.db, keys=None, mode="all", now=t_afternoon)
            self.assertGreaterEqual(len(sel_all), 8)
            self.assertEqual(skip_all, [])

            morning_item = manual.save_custom(self.db, {
                "label": "早盘竞价突击",
                "kind": "pick",
                "category": "早盘量价",
                "style": "short",
                "purpose": "早盘",
                "guide": "早盘选股测试提示词内容",
            })
            sel_smart, skip_smart = prompt_runner._resolve_batch_prompts(
                self.db, keys=[morning_item["key"], created_keys[0]], mode="smart_time", now=t_afternoon
            )
            self.assertEqual([x["key"] for x in sel_smart], [created_keys[0]])
            self.assertEqual([x["key"] for x in skip_smart], [morning_item["key"]])

    def test_pipeline_4_stages_progressive_and_pruning(self) -> None:
        manual.save_custom(self.db, {
            "label": "价值低吸精选",
            "kind": "pick",
            "category": "回踩与低吸",
            "style": "pullback",
            "purpose": "test",
            "guide": "筛选回踩确认的优质标的",
        })
        fake_pool = {
            "000002": {"code": "000002", "name": "万科A", "price": 12.0},
            "000003": {"code": "000003", "name": "样本坏票", "price": 12.0},
        }

        def _fake_ai_mod(ctx, mod_key: str, dossier: str) -> dict:
            if mod_key == "overview":
                return {
                    "ok": True,
                    "content": "市场震荡分化，建议总仓位上限 30%，优先低吸。",
                    "model_alias": "mock-model",
                    "prompt_title": "行情定调",
                }
            if "000003" in dossier:
                return {
                    "ok": True,
                    "content": "结论：偏空/回避，坚决放弃该标的。",
                    "model_alias": "mock-model",
                    "prompt_title": "个股复核",
                }
            return {
                "ok": True,
                "content": "结论：偏多，回踩支撑有效，可轻仓低吸。",
                "model_alias": "mock-model",
                "prompt_title": "个股复核",
            }

        def _fake_llm(db, purpose, user_msg, **kwargs) -> dict:
            return {
                "ok": True,
                "model_alias": "mock-m1",
                "content": '筛选结果：\n```json\n{"picks":[{"code":"000002","name":"万科A","reason":"回踩"},{"code":"000003","name":"样本坏票","reason":"待审"}]}\n```',
            }

        with patch("backend.prompt_runner._collect_market_wide", return_value=("行业净流入：券商(+10亿)", fake_pool, "mock dossier")), \
             patch("backend.llm.ai_analyze_module", side_effect=_fake_ai_mod), \
             patch("backend.llm.call_llm", side_effect=_fake_llm), \
             patch("backend.pipeline.fetch_enriched_stock_intel", return_value={"hard_risk_hits": []}), \
             patch("backend.buyer_intel.fetch_market_macro_pulse", return_value={"margin": {"ok": False}, "emotion": {"ok": False}}), \
             patch("backend.buyer_intel.fetch_stock_buyer_audit", return_value={"ok": False}), \
             patch("backend.calendar_cn.is_trading_day", return_value=True):
            started = pipeline.start_pipeline(
                self.ctx,
                {"mode": "smart_time", "max_pick_prompts": 1, "max_stock_analyze": 3, "max_dispatch": 2},
            )
            done = _wait_pipeline(self.db, started["id"])

        self.assertEqual(done["status"], "ok")
        self.assertEqual([s["status"] for s in done["stages"]], ["done", "done", "done", "done"])
        s3 = done["stages"][2]["data"]
        self.assertEqual([x["code"] for x in s3["kept"]], ["000002"])
        self.assertEqual([x["code"] for x in s3["discarded"]], ["000003"])
        self.assertIn("000003", selection_pool.get_pruned(self.db))

        s4 = done["stages"][3]["data"]
        self.assertEqual([x["code"] for x in s4["added_plans"]], ["000002"])
        self.assertEqual([x["code"] for x in s4["added_paper_orders"]], ["000002"])

        analyses = self.db.list_prompt_analysis_records(limit=20)
        keys = {r["prompt_key"] for r in analyses}
        self.assertIn("pipeline_stage1", keys)
        self.assertIn("pipeline_stage3", keys)


if __name__ == "__main__":
    unittest.main()
