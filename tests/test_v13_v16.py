# -*- coding: utf-8 -*-
"""Stock Pilot v1.3 – v1.6 离线回归测试（全部使用内存库 / 临时目录，零联网）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.autotrade import AutoTradeEngine
from backend.backtest import run_portfolio_backtest, run_small_capital_experiments
from backend.broker import PaperBroker, QMTBridgeBroker
from backend.calendar_cn import get_trading_phase, is_calendar_known, is_cn_trading_time, is_trading_day, next_trading_day
from backend.db import Database
from backend.intel_eval import check_and_consume_channel_budget, evaluate_signal_outcomes, record_signal_audit, redact_sensitive
from backend.reconcile import reconcile_paper_account


def _make_uptrend_bars(count: int = 100, start: float = 10.0, step: float = 0.04, start_idx: int = 0):
    bars = []
    for i in range(count):
        base = start + i * step
        d_str = f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}"
        if i >= 60 and i % 4 == 0:
            bars.append(
                {
                    "time": d_str,
                    "open": round(base - 0.02, 3),
                    "high": round(base + 0.12, 3),
                    "low": round(base - 0.05, 3),
                    "close": round(base + 0.08, 3),
                    "volume": 200000,
                    "pct": 0.8,
                }
            )
        else:
            bars.append(
                {
                    "time": d_str,
                    "open": round(base, 3),
                    "high": round(base + 0.05, 3),
                    "low": round(base - 0.05, 3),
                    "close": round(base + 0.02, 3),
                    "volume": 150000,
                    "pct": 0.2,
                }
            )
    return bars


class TestV13ToV16(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.paper = PaperBroker(self.db)
        self.qmt = QMTBridgeBroker(self.db)
        self.ctx = SimpleNamespace(db=self.db, paper=self.paper, qmt=self.qmt)

    def test_v13_calendar_holidays_and_unknown_year(self):
        # 2026 国庆休市、周末休市、普通周二交易时段
        self.assertFalse(is_trading_day(date(2026, 10, 1)))
        self.assertFalse(is_cn_trading_time(datetime(2026, 10, 1, 10, 0)))
        self.assertTrue(is_trading_day(date(2026, 12, 22)))
        self.assertTrue(is_cn_trading_time(datetime(2026, 12, 22, 10, 0)))
        self.assertFalse(is_cn_trading_time(datetime(2026, 12, 22, 12, 15)))
        self.assertEqual(next_trading_day(date(2026, 9, 30)), date(2026, 10, 8))

        # 未知年份（如 2035）必须保守返回 False / None
        self.assertFalse(is_calendar_known(date(2035, 5, 6)))
        self.assertFalse(is_trading_day(date(2035, 5, 6)))
        self.assertIsNone(next_trading_day(date(2035, 5, 6)))
        ph = get_trading_phase(datetime(2035, 5, 6, 10, 0))
        self.assertEqual(ph["phase"], "calendar_unknown")
        self.assertFalse(ph["in_trading_session"])

    def test_v13_reconcile_equations_and_mismatch_block(self):
        self.db.save_risk_config({"duplicate_cooldown_sec": 0, "reconcile_pause_on_mismatch": True})
        self.assertTrue(self.paper.place_order(code="510300", name="沪深300ETF", is_etf=True, side="BUY", qty=200, price=4.0)["ok"])
        self.paper.advance_sim_day()
        self.assertTrue(self.paper.place_order(code="510300", name="沪深300ETF", is_etf=True, side="SELL", qty=100, price=4.1)["ok"])
        rec_mid = reconcile_paper_account(self.db)
        self.assertTrue(rec_mid["ok"])
        self.assertFalse(rec_mid["equations"][2]["applicable"])  # 仍有在途持仓

        self.assertTrue(self.paper.place_order(code="510300", name="沪深300ETF", is_etf=True, side="SELL", qty=100, price=4.2)["ok"])
        rec_closed = reconcile_paper_account(self.db)
        self.assertTrue(rec_closed["ok"])
        self.assertTrue(rec_closed["equations"][2]["applicable"])  # 清仓后三项全过

        # 人为篡改现金制造差额 -> 对账失败并阻断自动托管执行
        self.db.update_account(float(self.db.get_account()["cash"]) + 50.0)
        rec_bad = reconcile_paper_account(self.db)
        self.assertFalse(rec_bad["ok"])
        eng = AutoTradeEngine(self.ctx)
        res = eng.run_tick(include_strategy=False)
        self.assertFalse(res["ok"])
        self.assertIn("对账异常", res["message"])

    def test_v13_condition_order_pagination_over_100(self):
        ids = []
        for i in range(105):
            oid = self.db.add_condition_order(
                {
                    "code": "510300",
                    "name": f"单{i}",
                    "is_etf": True,
                    "order_type": "BUY_LIMIT",
                    "qty": 100,
                    "trigger_price": 4.0,
                }
            )
            ids.append(oid)
        all_active = self.db.iter_active_condition_orders(broker_mode="paper", session_id=1, page_size=25)
        self.assertEqual(len(all_active), 105)
        self.assertEqual(all_active[0]["id"], ids[0])
        self.assertEqual(all_active[-1]["id"], ids[-1])

        # 验证 run_tick 持久化 run_id，且新建 Engine 实例（模拟重启）仍能看到 last_run
        eng1 = AutoTradeEngine(self.ctx)
        self.db.save_risk_config({"auto_max_daily_buys": 0, "duplicate_cooldown_sec": 0})
        today_d = date.today().strftime("%Y-%m-%d")
        res = eng1.run_tick(
            include_strategy=False,
            analyze_fn=lambda c: {"code": c, "name": "测试", "is_etf": True, "source": "fixture", "last_bar_date": today_d, "decision": {"last_price": 4.5, "action": "WAIT", "headline": "ok"}},
        )
        self.assertTrue(res["ok"])
        eng2 = AutoTradeEngine(self.ctx)
        st = eng2.get_status()
        self.assertIsNotNone(st["last_run"])
        self.assertEqual(st["last_run"]["run_id"], res["run_id"])
        self.assertEqual(st["last_run"]["ok_count"], 1)

    def test_v13_online_sqlite_backup(self):
        self.db.save_risk_config({"usable_budget": 8888})
        self.paper.place_order(code="510300", name="沪深300ETF", is_etf=True, side="BUY", qty=100, price=4.0)
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "backup.db"
            self.db.backup_to(dest)
            self.assertTrue(dest.exists())
            bdb = Database(dest)
            try:
                self.assertEqual(bdb.get_risk_config()["usable_budget"], 8888)
                self.assertEqual(len(bdb.list_positions()), 1)
                self.assertEqual(len(bdb.list_orders()), 1)
            finally:
                bdb.close()

    def test_v14_portfolio_backtest_cash_cap_determinism_and_experiments(self):
        # 5000 元本金面对两只各需约 3000 元（30元/股 × 100股）的标的 -> 最多同时买 1 只，绝不超支
        bars_a = _make_uptrend_bars(90, start=28.0, step=0.05)
        bars_b = _make_uptrend_bars(90, start=28.0, step=0.05)
        pool_fwd = {
            "600001": {"name": "甲", "is_etf": False, "bars": bars_a},
            "600002": {"name": "乙", "is_etf": False, "bars": bars_b},
        }
        pool_rev = {
            "600002": {"name": "乙", "is_etf": False, "bars": bars_b},
            "600001": {"name": "甲", "is_etf": False, "bars": bars_a},
        }
        r_fwd = run_portfolio_backtest(pool_fwd, initial_cash=5000.0, style="short", max_pos_pct=0.90, max_positions=2, benchmark_bars=None)
        r_rev = run_portfolio_backtest(pool_rev, initial_cash=5000.0, style="short", max_pos_pct=0.90, max_positions=2, benchmark_bars=None)

        # 确定性：输入顺序反转后结果完全一致
        self.assertEqual(r_fwd["final_equity"], r_rev["final_equity"])
        self.assertEqual(r_fwd["trades"], r_rev["trades"])
        # 任何一天现金均不为负，最大同时持仓 <= 1
        for pt in r_fwd["equity_curve"]:
            self.assertGreaterEqual(pt["cash"], 0.0)
            self.assertLessEqual(pt["position_count"], 1)
        # 基准缺失 -> 明确不可计算
        self.assertIsNone(r_fwd["benchmark_return_pct"])
        self.assertIsNone(r_fwd["excess_return_pct"])
        self.assertEqual(r_fwd["benchmark_status"], "不可计算")
        # 至少存在样本内与样本外统计
        self.assertGreater(r_fwd["in_sample"]["days"], 0)
        self.assertGreater(r_fwd["out_of_sample"]["days"], 0)

        # 对照实验矩阵（4 个本金 + 费率 + 滑点 = 6 组）
        etf_bars = _make_uptrend_bars(90, start=0.70, step=0.004)
        exp = run_small_capital_experiments({"159928": {"name": "消费ETF", "is_etf": True, "bars": etf_bars}}, benchmark_bars=etf_bars)
        self.assertEqual(len(exp["experiments"]), 6)

    def test_v15_intel_eval_channel_budget_and_redaction(self):
        # 1. 凭据脱敏
        self.assertNotIn("secret123456", redact_sensitive("error sk-secret123456 Bearer tok99999999 hook/abcdef1234"))

        # 2. 渠道日限额触发自动降级
        self.db.save_risk_config({"intel_channel_daily_limit": 2})
        ok1, _ = check_and_consume_channel_budget(self.db, "tavily")
        ok2, _ = check_and_consume_channel_budget(self.db, "tavily")
        ok3, msg3 = check_and_consume_channel_budget(self.db, "tavily")
        self.assertTrue(ok1 and ok2)
        self.assertFalse(ok3)
        self.assertIn("降级暂停", msg3)

        # 3. A/B/C 分组与被拦截信号归因统计
        record_signal_audit(self.db, code="510300", name="沪深300ETF", is_etf=True, entry_price=4.0, channel_group="tech_only", decision_status="actionable")
        record_signal_audit(self.db, code="512480", name="半导体ETF", is_etf=True, entry_price=1.0, channel_group="tech_news_x", decision_status="blocked", block_reason="追高拦截")
        ev = evaluate_signal_outcomes(
            self.ctx,
            price_lookup=lambda c, d: {"r5d": 2.5 if c == "510300" else -4.0, "mae_pct": -0.5 if c == "510300" else -5.2},
        )
        self.assertEqual(ev["total_signals"], 2)
        by_g = {g["key"]: g for g in ev["by_channel_group"]}
        by_s = {s["key"]: s for s in ev["by_decision_status"]}
        self.assertEqual(by_g["tech_only"]["avg_r5d_pct"], 2.5)
        self.assertEqual(by_g["tech_news_x"]["avg_r5d_pct"], -4.0)
        self.assertEqual(by_s["blocked"]["avg_r5d_pct"], -4.0)


if __name__ == "__main__":
    unittest.main()
