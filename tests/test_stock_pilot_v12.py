# -*- coding: utf-8 -*-
"""v1.2 (3235588 -> v1.2.1) 离线行为回归测试（A01–A09）。
全部使用内存库，桥接对象为 Mock。不会启动服务、连接券商或发送通知。
"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from backend.db import Database
from backend.broker import PaperBroker
from backend.autotrade import AutoTradeEngine


class EngineReview(TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.qmt = Mock()
        self.ctx = SimpleNamespace(db=self.db, paper=PaperBroker(self.db), qmt=self.qmt)
        self.engine = AutoTradeEngine(self.ctx)
        self.engine._notify = Mock()
        self.source = "fixture"

    def add(self, code="510300"):
        return self.db.add_condition_order(
            dict(
                code=code,
                name="测试",
                is_etf=True,
                order_type="BUY_LIMIT",
                qty=100,
                trigger_price=4.0,
            )
        )

    def tick(self):
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d")

        def quote(code):
            return dict(
                code=code,
                name="测试",
                is_etf=True,
                source=self.source,
                last_bar_date=today,
                decision=dict(last_price=3.95, action="BUY", headline="测试"),
            )

        return self.engine.run_tick(include_strategy=False, analyze_fn=quote)

    def use_double(self, response):
        self.db.save_risk_config(
            dict(broker_mode="qmt", qmt_bridge_url="https://mock.invalid")
        )
        self.qmt.place_order.return_value = response

    def test_reset_isolation(self):
        self.add()
        self.db.reset_paper_account(5000)
        self.tick()
        self.assertEqual(len(self.db.list_orders()), 0, "旧条件单在重置后执行")

    def test_mode_isolation(self):
        self.add()
        self.use_double(dict(ok=True, dry_run=True))
        self.tick()
        self.assertEqual(
            self.qmt.place_order.call_count, 0, "模拟单进入另一模式的适配器"
        )

    def test_stale_trigger(self):
        self.add()
        self.source = "fixture(旧缓存)"
        self.tick()
        self.assertEqual(len(self.db.list_orders()), 0, "旧缓存触发条件单")

    def test_daily_budget(self):
        self.db.save_risk_config(dict(auto_max_daily_buys=1))
        self.add("510300")
        self.add("510500")
        self.tick()
        self.assertLessEqual(
            len(self.db.list_orders()), 1, "条件单未遵守统一新开仓上限"
        )

    def test_unknown_result(self):
        self.use_double(dict(ok=False, error="调用 QMT 桥接网关失败：timed out"))
        self.add()
        self.tick()
        self.tick()
        self.assertLessEqual(self.qmt.place_order.call_count, 1, "回执未知时再次提交")

    def test_ack_without_fill(self):
        self.use_double(
            dict(ok=True, dry_run=False, detail=dict(order_id=42), message="已报单")
        )
        self.add()
        self.tick()
        exits = [
            c
            for c in self.db.list_condition_orders(status="active")
            if c["side"] == "SELL"
        ]
        self.assertEqual(len(exits), 0, "只收到报单确认即激活卖出保护单")

    def test_dry_run(self):
        self.use_double(dict(ok=True, dry_run=True, message="演练未下单"))
        self.add()
        self.tick()
        self.assertFalse(
            any("成交" in call.args[0] for call in self.engine._notify.call_args_list),
            "演练触发成交通知",
        )

    def check_screener(self, cards):
        from unittest.mock import patch
        from backend.autotrade import build_ths_condition_cards

        # 让 Mock 使用被调函数的真实签名，避免触发任何外部行情调用。
        with patch(
            "backend.autotrade.screen_recommendations",
            autospec=True,
            return_value={"items": []},
        ) as screen:
            if cards:
                build_ths_condition_cards(self.ctx)
            else:
                self.engine.run_tick(include_strategy=True)
            self.assertTrue(screen.called, "推荐引擎未按声明签名执行")
            args, kwargs = screen.call_args
            self.assertIs(args[0], self.ctx)
            self.assertIn("max_budget", kwargs)

    def test_strategy_contract(self):
        self.check_screener(False)

    def test_card_contract(self):
        self.check_screener(True)
