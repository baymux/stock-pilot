# -*- coding: utf-8 -*-
"""Stock Pilot 0ff6d7a/3235588 离线回归用例（B01–B08）。
全部使用内存 SQLite 和模拟输入，不联网、不连接真实券商。
"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from backend import decision_tree as tree
from backend.db import Database
from backend.broker import AutoPilot, PaperBroker
from backend.monitor import HoldingMonitor
from backend.recommender import _simulate_symbol_backtest


class Review(TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.broker = PaperBroker(self.db)
        self.stock = dict(code="600036", name="测试标的", is_etf=False)
        self.ctx = SimpleNamespace(
            db=self.db,
            analyze_symbol=Mock(
                return_value={
                    **self.stock,
                    "source": "fixture",
                    "decision": dict(last_price=10, action="BUY", headline="测试信号"),
                }
            ),
        )

    def candidate(self, fail=False):
        with (
            patch.object(
                tree,
                "_collect_5_channels",
                return_value=([], [], {"max_pos_pct": 40}, [self.stock]),
            ),
            patch.object(
                tree,
                "fetch_eastmoney_announcements",
                return_value=[],
                side_effect=TimeoutError if fail else None,
            ),
            patch.object(
                tree, "fetch_tushare_basic", return_value={"risk_flag": False}
            ),
            patch.object(tree, "fetch_eastmoney_longhubang", return_value=[]),
        ):
            result = tree.build_decision_tree(self.ctx, force_refresh=True)
            return result["capital"], result["analyzed"][0]

    def test_zero_cash(self):
        self.db.adjust_real_account("set", deposited_capital=10000, cash=0)
        cap, row = self.candidate()
        self.assertEqual(cap["real_cash"], 0)
        self.assertEqual(row["suggested_qty"], 0)
        self.assertNotEqual(row["leaf_bucket"], "actionable")

    def test_missing_risk(self):
        _, row = self.candidate(fail=True)
        self.assertNotEqual(row["leaf_bucket"], "actionable")

    def test_missing_quote(self):
        self.assertTrue(self.order("BUY", 100)["ok"])
        self.ctx.analyze_symbol.side_effect = TimeoutError
        rep = HoldingMonitor(self.ctx).run_checkup()
        self.assertNotIn("安心持有", rep["summary_text"])
        self.assertEqual(rep["expected_holdings"], 1)
        self.assertEqual(rep["failed_holdings"], 1)

    def test_stale(self):
        self.ctx.analyze_symbol.return_value["source"] = "fixture(旧缓存)"
        with patch.object(self.db, "list_watchlist", return_value=[self.stock]):
            res = AutoPilot(self.db, self.broker).run_once(self.ctx.analyze_symbol)
        self.assertEqual(len(self.db.list_orders()), 0)
        self.assertTrue(any(a["event"] == "STALE" for a in res["actions"]))

    def order(self, side, qty):
        return self.broker.place_order(**self.stock, side=side, qty=qty, price=10)

    def test_partial_exit(self):
        self.db.save_risk_config({"duplicate_cooldown_sec": 0})
        base = self.db.get_account()["cash"]
        self.assertTrue(self.order("BUY", 200)["ok"])
        self.broker.advance_sim_day()
        for _ in range(2):
            self.assertTrue(self.order("SELL", 100)["ok"])
        delta = round(self.db.get_account()["cash"] - base, 2)
        realized = self.broker.get_review_stats()["total_realized_pnl"]
        self.assertAlmostEqual(delta, realized, places=2)

    def test_atomicity(self):
        base = self.db.get_account()["cash"]
        with patch.object(
            self.db, "insert_order", side_effect=RuntimeError("模拟订单写入失败")
        ):
            try:
                self.order("BUY", 100)
            except RuntimeError:
                pass
        self.assertEqual(self.db.get_account()["cash"], base)
        self.assertEqual(len(self.db.list_positions()), 0)

    def test_signal_at_close(self):
        # 第 61 根收盘才确认入场，下一根跳空，不能回填为信号日收盘成交
        bars = [
            dict(
                time=str(i),
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                volume=10000,
                pct=0.0,
            )
            for i in range(65)
        ]
        bars[60].update(close=10.1, high=10.1, pct=1.0)
        for bar in bars[61:]:
            bar.update(open=10.4, high=10.4, low=10.4, close=10.4)
        trades = _simulate_symbol_backtest("600036", "测试", False, bars, "short")
        self.assertFalse(any(t["entry_date"] == "60" for t in trades))

    def test_duplicate_story(self):
        item = dict(
            channel_id="news_7x24",
            channel_name="快讯",
            title="芯片半导体迎重大利好政策",
        )

        def heat(n):
            return tree.aggregate_tree_branches([item] * n, top_n=6)[0]["heat_score"]

        self.assertEqual(heat(1), heat(5))
