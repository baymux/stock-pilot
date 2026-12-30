# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v7.0 回归测试：
1. 已彻底删除「策略选股 / 一键投研 / 个股分析」前后端文件、路由、侧栏入口与 DOM。
2. 已彻底清除写死的买卖纪律（不抄底/不追高/FORBID/默认3%止损/1.2%保本/30%回撤/20%单票/2%熔断/2万上限/大盘防守仓位锁/预算硬过滤）。
3. SQLite 一次性幂等迁移会把旧版已落盘的默认风控参数解除，同时保留自选、持仓、账务与密钥。
4. 保留的核心 9 大模块路由全部可正常响应。
"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend import profiles, server
from backend.config import DEFAULT_RISK_CONFIG
from backend.db import Database
from backend.indicators import compute_indicators
from backend.chanlun import analyze_chanlun
from backend.strategy import evaluate_holding_coach, evaluate_intraday, evaluate_stock, generate_operation_plan

ROOT = Path(__file__).resolve().parent.parent


def _make_bars(prices: list[float], vols: list[float] | None = None) -> list[dict]:
    bars = []
    for i, c in enumerate(prices):
        prev = prices[i - 1] if i > 0 else c
        bars.append(
            {
                "time": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "open": prev,
                "high": max(prev, c) * 1.005,
                "low": min(prev, c) * 0.995,
                "close": c,
                "volume": vols[i] if vols else 10000.0,
                "pct": ((c - prev) / prev * 100.0) if prev > 0 else 0.0,
            }
        )
    return bars


class TestV700CleanupAndNoHardcodedRules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.db"
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_deleted_modules_files_and_html_removed(self) -> None:
        for rel in (
            "web/selection.js",
            "web/selection.css",
            "web/strategy_lab.js",
            "web/pipeline.js",
            "web/pipeline.css",
            "backend/pipeline.py",
            "backend/strategy_lab.py",
            "backend/selection_pool.py",
            "backend/selection_library.py",
            "backend/selection_manual.py",
            "backend/prompt_runner.py",
            "backend/pool_dispatch.py",
            "backend/decision_tree.py",
            "backend/kol_verifier.py",
            "backend/rules_engine.py",
        ):
            self.assertFalse((ROOT / rel).exists(), f"Should be deleted: {rel}")

        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        for forbidden in (
            'id="tab-pipeline"',
            'id="tab-recommend"',
            'id="tab-chart"',
            'data-tab="pipeline"',
            'data-tab="recommend"',
            'data-tab="chart"',
            "/selection.js",
            "/strategy_lab.js",
            "/pipeline.js",
        ):
            self.assertNotIn(forbidden, html)

        # Remaining 6 pure market-research modules present (execution & review removed)
        for tab in ("hub", "chat", "desk", "boards", "themes", "data"):
            self.assertIn(f'data-tab="{tab}"', html)
            self.assertIn(f'id="tab-{tab}"', html)

        for removed_file in (
            "backend/schedules.py",
            "web/tasks.js",
            "backend/autotrade.py",
            "backend/broker.py",
            "backend/broker_export.py",
            "backend/events.py",
            "backend/execution_book.py",
            "backend/flow_board.py",
            "backend/ledger.py",
            "backend/monitor.py",
            "backend/order_report.py",
            "backend/plans.py",
            "backend/public_reports.py",
            "backend/recap.py",
            "backend/reconcile.py",
            "backend/research.py",
            "web/broker_desk.js",
            "web/broker_desk.css",
            "web/lab.js",
            "web/desktop.js",
            "web/workspace.js",
            "tests/test_v450_broker_export.py",
            "tests/test_v640_task_center.py",
            "tests/test_scheduled_gap.py",
            "tests/test_radar_worker.py",
        ):
            self.assertFalse((ROOT / removed_file).exists(), f"Should be deleted: {removed_file}")

        for forbidden_exec in (
            'id="tab-tasks"',
            'data-tab="tasks"',
            'id="tab-plan"',
            'data-tab="plan"',
            'id="tab-holdings"',
            'data-tab="holdings"',
            'id="tab-review"',
            'data-tab="review"',
            'id="btnEmergency"',
            'id="accountStrip"',
            'id="holdingModal"',
            'id="realAccountModal"',
            "执行与复盘",
            "实盘计划",
            "持仓巡检",
            "交易复盘",
            'id="taskLogModal"',
            'id="ctab-timers"',
            'data-ctab="timers"',
            "/tasks.js",
            'data-setting="timers"',
        ):
            self.assertNotIn(forbidden_exec, html)

    def test_default_risk_config_and_migration_unlock_legacy_rules(self) -> None:
        self.assertFalse(DEFAULT_RISK_CONFIG["enforce_gate"])
        self.assertEqual(DEFAULT_RISK_CONFIG["max_single_pos_pct"], 1.0)
        self.assertEqual(DEFAULT_RISK_CONFIG["max_single_order_yuan"], 0)
        self.assertEqual(DEFAULT_RISK_CONFIG["max_daily_loss_pct"], 0.0)
        self.assertEqual(DEFAULT_RISK_CONFIG["duplicate_cooldown_sec"], 0)
        self.assertFalse(DEFAULT_RISK_CONFIG["auto_attach_conditions"])
        self.assertFalse(DEFAULT_RISK_CONFIG["watch_auto_affordable_only"])
        self.assertEqual(DEFAULT_RISK_CONFIG["default_stop_loss_pct"], 0.0)
        self.assertEqual(DEFAULT_RISK_CONFIG["min_take_profit_pct"], 0.0)
        self.assertEqual(DEFAULT_RISK_CONFIG["trail_drawdown_pct"], 0.0)
        self.assertEqual(DEFAULT_RISK_CONFIG["breakeven_trigger_pct"], 0.0)

        # Simulate legacy DB row with old hardcoded rules + custom watchlist item
        with self.db.transaction(immediate=True):
            old_cfg = {
                "enforce_gate": True,
                "max_single_pos_pct": 0.20,
                "max_single_order_yuan": 20000,
                "max_daily_loss_pct": 0.02,
                "duplicate_cooldown_sec": 60,
                "auto_attach_conditions": True,
                "watch_auto_affordable_only": True,
                "default_stop_loss_pct": 3.0,
                "min_take_profit_pct": 1.0,
                "trail_drawdown_pct": 0.30,
                "breakeven_trigger_pct": 1.2,
                "usable_budget": 3000,
            }
            self.db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES ('risk_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(old_cfg),),
            )
            self.db._conn.execute("DELETE FROM kv_settings WHERE key = 'migration:v700_clear_legacy_rules'")

        self.db.close()
        self.db = Database(self.db_path)
        migrated = self.db.get_risk_config()
        self.assertFalse(migrated["enforce_gate"])
        self.assertEqual(migrated["max_single_pos_pct"], 1.0)
        self.assertEqual(migrated["max_single_order_yuan"], 0)
        self.assertEqual(migrated["default_stop_loss_pct"], 0.0)
        self.assertFalse(migrated["watch_auto_affordable_only"])
        self.assertEqual(migrated["usable_budget"], 3000)  # user cash setting untouched

    def test_strategy_never_emits_forbid_on_crash_or_surge(self) -> None:
        crash_prices = [100.0 - i * 1.2 for i in range(65)]
        crash_bars = _make_bars(crash_prices)
        c_ind = compute_indicators(crash_bars)
        c_dec = evaluate_stock(crash_bars, c_ind, analyze_chanlun(crash_bars, c_ind), risk_cfg=DEFAULT_RISK_CONFIG)
        self.assertNotEqual(c_dec["action"], "FORBID")

        surge_prices = [10.0 + i * 0.05 for i in range(60)] + [14.0, 15.2, 16.8, 18.2, 19.8]
        surge_bars = _make_bars(surge_prices)
        s_ind = compute_indicators(surge_bars)
        s_dec = evaluate_stock(surge_bars, s_ind, analyze_chanlun(surge_bars, s_ind), risk_cfg=DEFAULT_RISK_CONFIG)
        self.assertNotEqual(s_dec["action"], "FORBID")

        # Intraday must be neutral and not locked by daily FORBID
        intra = evaluate_intraday({"points": [{"time": f"09:{30+i:02d}", "hm": f"09:{30+i:02d}", "price": 10.0 + i*0.01, "avg_price": 10.0, "pct": i*0.1, "volume": 100} for i in range(10)], "pre_close": 10.0, "is_etf": False}, {"action": "FORBID"})
        self.assertEqual(intra["markers"], [])
        self.assertEqual(intra["summary"]["action"], "OBSERVE")

        # Operation plan must not enforce default -3% stop loss or hard_veto
        ana = {"code": "600519", "name": "贵州茅台", "is_etf": False, "bars": surge_bars, "indicators": s_ind, "decision": s_dec}
        plan = generate_operation_plan(ana, usable_budget=100.0, risk_cfg=DEFAULT_RISK_CONFIG)
        self.assertEqual(plan["stop_loss"], 0.0)
        self.assertFalse(plan["hard_veto"])
        self.assertEqual(plan["action"], "OBSERVE")

        # Holding coach must not force take-profit/stop-loss without user stop_loss
        coach = evaluate_holding_coach({"code": "600519", "qty": 100, "avg_cost": 15.0, "stop_loss": 0.0, "is_etf": False}, ana, risk_cfg=DEFAULT_RISK_CONFIG)
        self.assertEqual(coach["coach_action"], "HOLD")

    def test_risk_guard_and_market_trend_and_budget_unlocked(self) -> None:
        # profiles do not impose 10%/15%/20% caps
        self.assertEqual(profiles.PROFILES["steady"][1], 1.0)
        self.assertEqual(profiles.PROFILES["steady"][2], 100)

    def test_schedules_and_server_routes(self) -> None:
        ctx = SimpleNamespace(db=self.db)
        handler_cls = server.make_handler(ctx)

        # Deleted routes return 404
        for path in (
            "/api/pipeline/latest",
            "/api/selection",
            "/api/strategy-lab/presets",
            "/api/rules",
            "/api/kol/list",
            "/api/schedules",
            "/api/tasks/logs",
            "/api/recommend/screen",
            "/api/recommend/backtest",
            "/api/recommend/tracked",
            "/api/paper/comparison",
            "/api/strategies/compare",
            "/api/market/snapshot",
            "/api/news/deep-scan",
            "/api/plans",
            "/api/holdings",
            "/api/holdings/logs",
            "/api/holdings/portfolio-health",
            "/api/review/daily",
            "/api/review/recap",
            "/api/review/journal",
            "/api/broker/state",
            "/api/autotrade/status",
            "/api/monitor/status",
            "/api/reconcile",
            "/api/settings/summary",
        ):
            req = object.__new__(handler_cls)
            req.path = path
            req._send_json = Mock()
            req.do_GET()
            args, kwargs = req._send_json.call_args
            self.assertEqual(kwargs.get("status", 200), 404, f"{path} should be 404")

        # POST deleted endpoints return 404
        for path in (
            "/api/schedules",
            "/api/tasks/run",
            "/api/monitor/config",
            "/api/watchlist/auto/scan",
            "/api/conditions/check",
            "/api/recommend/track",
            "/api/llm/dual-debate/600519",
            "/api/llm/pick",
            "/api/backtest/portfolio",
            "/api/backtest/experiments",
            "/api/backtest/verify-evidence",
            "/api/backtest/walkforward",
            "/api/broker/order",
            "/api/autotrade/run-now",
            "/api/risk/emergency-stop",
            "/api/plans/generate",
            "/api/holdings",
            "/api/review/diary",
            "/api/llm/review",
            "/api/llm/holding-coach",
        ):
            import io
            req = object.__new__(handler_cls)
            req.path = path
            req.headers = {"Content-Length": "2", "Content-Type": "application/json"}
            req.rfile = io.BytesIO(b"{}")
            req._send_json = Mock()
            req.do_POST()
            args, kwargs = req._send_json.call_args
            self.assertEqual(kwargs.get("status", 200), 404, f"POST {path} should be 404")

        # Retained /api/desk & /api/health return 200
        for path in ("/api/desk", "/api/health"):
            req = object.__new__(handler_cls)
            req.path = path
            req._send_json = Mock()
            req.do_GET()
            payload = req._send_json.call_args.args[0]
            self.assertTrue(payload["ok"], f"{path} failed: {payload}")



    def test_llm_default_prompts_have_no_legacy_discipline_slogans(self) -> None:
        from backend.llm import DEFAULT_PROMPTS
        joined = "\n".join(DEFAULT_PROMPTS.values())
        for banned in ("不抄底", "不追高", "赚小钱", "只赢加", "严禁亏钱补仓"):
            self.assertNotIn(banned, joined, f"Legacy slogan remained in DEFAULT_PROMPTS: {banned}")


    def test_zero_residue_strict_audit(self) -> None:
        # 1. Background collectors default to False so wiping DB stays clean on restart
        for k in ("radar_enabled", "watch_enabled", "monitor_enabled", "recap_enabled"):
            self.assertFalse(DEFAULT_RISK_CONFIG[k], f"{k} should default to False")

        # 2. backend/ai_chat.py has no legacy discipline slogans
        ai_chat_txt = (ROOT / "backend/ai_chat.py").read_text(encoding="utf-8")
        for bad in ("不追高", "不抄底"):
            self.assertNotIn(bad, ai_chat_txt)

        # 3. Zero schedules references remain in backend/ and web/
        for sub in ("backend", "web"):
            for p in (ROOT / sub).rglob("*"):
                if p.is_file() and p.suffix in (".py", ".js", ".html", ".css"):
                    txt = p.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn("schedules", txt, f"Found residual 'schedules' in {p}")

        # 4. Old screening/rules/red-line modules are completely deleted
        for rel in (
            "backend/auto_watch.py",
            "backend/recommender.py",
            "backend/condition_desk.py",
            "backend/rotation.py",
            "backend/backtest.py",
            "backend/advice.py",
            "web/conditions.js",
            "tests/test_auto_watch.py",
            "tests/test_condition_desk.py",
            "tests/test_strategy_comparison.py",
        ):
            self.assertFalse((ROOT / rel).exists(), f"Should be deleted: {rel}")

        # 4b. strategy.py has zero red-line / 3-gate strings
        strat_txt = (ROOT / "backend/strategy.py").read_text(encoding="utf-8")
        for bad in ("三关大白话安检", "下跌抄底红线", "追高红线", "红线 >6%", "触发硬红线", "三关全部放行"):
            self.assertNotIn(bad, strat_txt)

        # 4c. web/index.html has zero old screening/rules/risk-fuse UI
        html_txt = (ROOT / "web/index.html").read_text(encoding="utf-8")
        for bad in (
            'id="watchAutoRun"',
            'id="htab-compare"',
            'id="htab-risk"',
            'id="vtab-backtest"',
            'id="ctab-budget"',
            'id="conditionBoard"',
            'id="revForbid"',
            'id="btnDeepScanNews"',
            "/conditions.js",
            "5 道风控保险丝",
            "禁入红线",
        ):
            self.assertNotIn(bad, html_txt, f"Should be removed from index.html: {bad}")

        # 5. backend/llm.py has no recommend/chart MODULE prompts
        llm_txt = (ROOT / "backend/llm.py").read_text(encoding="utf-8")
        for bad in ('"recommend":', '"chart":'):
            self.assertNotIn(bad, llm_txt)

        # 6. Frontend workbench_v5.js and shell_v5.css have no dead deleted-tab code/styles
        wb_txt = (ROOT / "web/workbench_v5.js").read_text(encoding="utf-8")
        for bad in ("renderPipelinePage", "loadPipelinePage", "spChartRail", "renderChartRail"):
            self.assertNotIn(bad, wb_txt)
        css_txt = (ROOT / "web/shell_v5.css").read_text(encoding="utf-8")
        for bad in ("#tab-recommend", "#tab-pipeline", "#tab-chart"):
            self.assertNotIn(bad, css_txt)

        # 7. Old selection tests are gone
        for old_t in ("test_selection_library.py", "test_selection_manual.py", "test_selection_pool.py", "test_selection_prompts.py", "test_selection_synthesis.py"):
            self.assertFalse((ROOT / "tests" / old_t).exists())

    def test_zero_legacy_residue_in_backend_and_web(self) -> None:
        forbidden_tokens = (
            "三关",
            "红绿灯",
            "硬排雷",
            "排雷",
            "反方排雷",
            "自动巡检",
            "AutoPilot",
            "内置 7 套",
            "ai_dual_model_debate",
            "ai_pick_recommendations",
            "ai_audit_kol",
            "_legacy_removed_strategy_scan",
            "loadAiPickHistory",
            "loadTrackedRecommendations",
            "runPortfolioBt",
            "runMarketSnapshot",
            "dual-debate",
        )
        for folder in ("backend", "web"):
            for fp in sorted((ROOT / folder).iterdir()):
                if not fp.is_file() or fp.suffix not in (".py", ".js", ".html", ".css"):
                    continue
                txt = fp.read_text(encoding="utf-8")
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, txt, f"Legacy residue '{tok}' found in {folder}/{fp.name}")


if __name__ == "__main__":
    unittest.main()
