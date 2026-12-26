# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.7.0 买方排雷/两融情绪/组合防扎堆与一键调仓全链路联动测试（全离线）。"""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import buyer_intel, pipeline, pool_dispatch, prompt_runner, selection_pool
from backend.db import Database


class TestV470PortfolioIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 20000, deposited_capital = 20000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 200, deposited_capital = 10000 WHERE id = 1") if False else self.db._conn.execute("UPDATE account SET cash = 200 WHERE id = 1")

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            prices = {
                "512800": 0.915,   # 银行ETF华宝
                "512890": 1.250,   # 红利低波ETF
                "159928": 0.728,   # 消费ETF
                "600030": 25.00,   # 中信证券
                "000999": 12.00,   # 红灯雷股
            }
            p = prices.get(code, 10.0)
            return {
                "code": code,
                "name": {"512800": "银行ETF华宝", "512890": "红利低波ETF", "159928": "消费ETF", "600030": "中信证券", "000999": "雷股样本"}.get(code, code),
                "is_etf": code.startswith(("5", "159")),
                "quote_freshness": {"state": "fresh"},
                "decision": {"action": "BUY", "badge": "建议买入", "hard_veto": False, "last_price": p, "last_pct": 0.5, "headline": "回踩支撑"},
                "indicators": {"ma20": [round(p * 0.98, 3)], "atr": [round(p * 0.02, 3)]},
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stage1_macro_gate_tightens_cap_when_cold_and_outflow(self) -> None:
        macro_cold = {
            "margin": {"ok": True, "date": "2026-12-24", "balance_yi": 21800, "net_buy_yi": -20.0, "trend_5d_yi": -120.0, "trend_label": "杠杆资金偏谨慎流出"},
            "emotion": {"ok": True, "emotion_label": "偏冷防守", "latest": {"limit_up": 22, "streak": 5, "max_height": 3, "promotion_rate_pct": 12.0}},
            "etf_shares": {"ok": True, "items": [{"code": "510300", "name": "沪深300ETF", "shares_yi": 681.5, "delta_yi": -2.1}]},
        }
        sig = pipeline._extract_stage1_signals("市场震荡，建议仓位上限 60%", "", macro_pulse=macro_cold)
        self.assertEqual(sig["regime"], "defense")
        self.assertLessEqual(sig["max_pos_pct"], 30)
        self.assertIn("仓位硬上限收紧至 ≤30%", sig["macro_gate"])

    def test_stage3_buyer_audit_red_flag_vetoes_even_bullish_llm(self) -> None:
        ana = self.ctx.analyze_symbol("000999")
        ba_danger = {"ok": True, "grade": "danger", "red_flags": ["高质押雷区：股权质押比例达 42.1%"]}
        keep, reason = pipeline._is_stock_keep(ana, "结论：偏多，图形极佳强烈看好。", buyer_audit=ba_danger)
        self.assertFalse(keep)
        self.assertIn("买方排雷红灯拦截", reason)

    def test_pool_dispatch_vetoes_red_flag_blocks_crowded_and_protects_missing_stop(self) -> None:
        # 模拟盘重仓「红利/金融」2 只（其中 512800 缺失止损）
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('512800', '银行ETF华宝', 1, 6700, 0, 0.916, 0.6, 0.0, 0.92, '2026-12-24', 'test', 'p1', 1, '2026-12-24 10:00:00')"
            )
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('512890', '红利低波ETF', 1, 1600, 0, 1.250, 0.2, 1.200, 1.26, '2026-12-24', 'test', 'p2', 1, '2026-12-24 10:00:00')"
            )
            # 实盘也置空现金以便验证「模拟盘防扎堆拦截但不误删健康股」
            self.db._conn.execute("UPDATE real_account SET cash = 0 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 5000 WHERE id = 1")

        self.db.save_state(
            selection_pool.LATEST,
            {
                "at": "2026-12-26 15:00:00",
                "mode": "caution",
                "rows": [
                    {"code": "000999", "name": "雷股样本", "etf": False, "score": 92, "action": "WAIT", "price": 12.0, "lot": 1200, "state": "live", "hits": {}},
                    {"code": "512890", "name": "红利低波ETF", "etf": True, "score": 88, "action": "WAIT", "price": 1.25, "lot": 125, "state": "live", "hits": {}},
                ],
            },
        )

        def _fake_audit(db, code, force_refresh=False):
            if code == "000999":
                return {"ok": True, "grade": "danger", "red_flags": ["大额解禁：2027-01-10 将解禁总股本 8.50%"]}
            return {"ok": True, "grade": "pass", "red_flags": []}

        with patch("backend.buyer_intel.fetch_stock_buyer_audit", side_effect=_fake_audit):
            res = pool_dispatch.review_and_dispatch(self.ctx, max_count=3, add_paper=True, add_real_plan=False, prune_unsuitable=True)

        self.assertTrue(res["ok"])
        # 1) 缺失止损的 512800 自动补齐了模拟止损保护单
        self.assertTrue(any(o["code"] == "512800" and "止损" in o["reason"] for o in res["added_paper_sells"]))
        # 2) 红灯雷股 000999 被拦截并从选股池丢弃
        self.assertIn("000999", [x["code"] for x in res["skipped"]])
        self.assertIn("000999", selection_pool.get_pruned(self.db))
        # 3) 红利/金融扎堆拦截了 512890，但不会永久丢弃健康 ETF
        self.assertIn("512890", [x["code"] for x in res["portfolio_blocked"]])
        self.assertNotIn("512890", selection_pool.get_pruned(self.db))

    def test_rebalance_plan_and_apply_paper_orders(self) -> None:
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('512800', '银行ETF华宝', 1, 6700, 0, 0.916, 0.6, 0.0, 0.92, '2026-12-24', 'test', 'p1', 1, '2026-12-24 10:00:00')"
            )
            self.db._conn.execute(
                "INSERT INTO positions (code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at) "
                "VALUES ('159928', '消费ETF', 1, 2500, 0, 0.728, 0.2, 0.700, 0.73, '2026-12-24', 'test', 'p2', 1, '2026-12-24 10:00:00')"
            )

        plan = buyer_intel.build_portfolio_rebalance(self.ctx, book="paper")
        self.assertTrue(plan["ok"])
        self.assertGreater(plan["score_gain"], 0)
        self.assertGreater(plan["projected_score"], plan["before_score"])
        self.assertLess(plan["projected_position_pct"], plan["before_position_pct"])
        self.assertTrue(any(a["type"] == "TRIM" and a["code"] == "512800" and a["qty"] % 100 == 0 for a in plan["actions"]))
        self.assertTrue(any(a["type"] == "SET_STOP" and a["code"] == "512800" for a in plan["actions"]))

        # 应用到模拟盘（严格幂等去重）
        ap1 = buyer_intel.apply_paper_rebalance(self.ctx)
        self.assertTrue(ap1["ok"])
        self.assertGreaterEqual(len(ap1["created_orders"]), 2)
        ap2 = buyer_intel.apply_paper_rebalance(self.ctx)
        self.assertEqual(len(ap2["created_orders"]), 0)

        # 急停时拒绝应用
        self.db.save_risk_config({"emergency_stop": True})
        ap3 = buyer_intel.apply_paper_rebalance(self.ctx)
        self.assertFalse(ap3["ok"])


if __name__ == "__main__":
    unittest.main()
