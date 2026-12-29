# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.5.0 券商直用半自动条件单导出、逐格复制、Windows 助手与 QMT 桥接直连测试（全离线）。"""

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import broker_export
from backend.db import Database


class _FakeResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestV450BrokerExport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 20000, deposited_capital = 20000 WHERE id = 1")
        self.ctx = SimpleNamespace(db=self.db)

        # 保存 1 条 ETF 买入计划 + 1 条股票买入计划 + 1 条禁追计划（应被过滤）
        self.db.save_operation_plan({
            "plan_date": "2026-12-26",
            "code": "512890",
            "name": "红利低波ETF",
            "is_etf": True,
            "current_price": 1.250,
            "buy_low": 1.240,
            "buy_high": 1.255,
            "stop_loss": 1.210,
            "take_profit_1": 1.290,
            "suggested_qty": 1000,
            "daily_action": "BUY",
            "status": "active",
            "allow_new_buy": True,
        })
        self.db.save_operation_plan({
            "plan_date": "2026-12-26",
            "code": "600030",
            "name": "中信证券",
            "is_etf": False,
            "current_price": 25.38,
            "buy_low": 25.10,
            "buy_high": 25.50,
            "stop_loss": 24.50,
            "take_profit_1": 26.80,
            "suggested_qty": 100,
            "daily_action": "BUY",
            "status": "active",
            "allow_new_buy": True,
        })
        self.db.save_operation_plan({
            "plan_date": "2026-12-26",
            "code": "600519",
            "name": "贵州茅台",
            "is_etf": False,
            "current_price": 1500.0,
            "buy_low": 1480.0,
            "buy_high": 1510.0,
            "daily_action": "FORBID",
            "status": "active",
            "allow_new_buy": False,
        })

        # 登记 1 笔实盘持仓（生成止盈止损 + 回落卖出保护单）
        self.db.create_or_add_holding(
            code="000001",
            name="平安银行",
            is_etf=False,
            qty=200,
            price=11.00,
            stop_loss=10.50,
            bought_date="2026-12-25",
            account_type="real",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_code_converters(self) -> None:
        self.assertEqual(broker_export.to_tdx_code("600030"), "1600030")
        self.assertEqual(broker_export.to_tdx_code("512890"), "1512890")
        self.assertEqual(broker_export.to_tdx_code("000001"), "0000001")
        self.assertEqual(broker_export.to_tdx_code("159928"), "0159928")
        self.assertEqual(broker_export.to_qmt_code("600030"), "600030.SH")
        self.assertEqual(broker_export.to_qmt_code("512890"), "512890.SH")
        self.assertEqual(broker_export.to_qmt_code("000001"), "000001.SZ")

    def test_build_tickets_all_brokers_and_precision(self) -> None:
        for bid, kw in (("ths", "同花顺"), ("guosen", "国信金太阳"), ("datong", "大同证券")):
            d = broker_export.build_broker_tickets(self.ctx, broker=bid)
            self.assertTrue(d["ok"])
            self.assertEqual(d["broker"], bid)
            self.assertIn(kw, d["broker_profile"]["buy_path"])
            # 已移除 FORBID 红线拦截，所有活跃手工计划均正常生成
            buy_codes = {t["code"] for t in d["buy_tickets"]}
            self.assertEqual(buy_codes, {"600519", "512890", "600030"})
            etf_t = next(t for t in d["buy_tickets"] if t["code"] == "512890")
            stk_t = next(t for t in d["buy_tickets"] if t["code"] == "600030")
            # ETF 3 位小数，A 股 2 位小数
            self.assertEqual(len(etf_t["fields"]["trigger_price"].split(".")[1]), 3)
            self.assertEqual(len(stk_t["fields"]["trigger_price"].split(".")[1]), 2)
            # 实盘持仓生成止盈止损 + 回落止盈 2 张保护单且含互斥提示
            self.assertEqual(len(d["sell_tickets"]), 2)
            self.assertEqual({t["cond_kind"] for t in d["sell_tickets"]}, {"SELL_TP_SL", "SELL_TRAIL"})
            for st in d["sell_tickets"]:
                self.assertIn("二选一", st["mutex_warning"])

    def test_fee_preset_difference(self) -> None:
        self.db.save_risk_config({"broker_fee_profile": "datong_etf_free5", "etf_min_commission": 0.0})
        d_free = broker_export.build_broker_tickets(self.ctx, broker="datong")
        fee_free = next(t for t in d_free["buy_tickets"] if t["code"] == "512890")["est_fee"]

        self.db.save_risk_config({"broker_fee_profile": "guosen_default", "etf_min_commission": 0.5})
        d_min = broker_export.build_broker_tickets(self.ctx, broker="guosen")
        fee_min = next(t for t in d_min["buy_tickets"] if t["code"] == "512890")["est_fee"]

        self.assertLess(fee_free, fee_min)

    def test_exports_and_win_helper_compiles(self) -> None:
        data = broker_export.build_broker_tickets(self.ctx, broker="datong")
        ebk = broker_export.export_tdx_ebk(data).decode("ascii")
        self.assertEqual(ebk.strip().split("\r\n"), ["1600519", "1600030", "1512890", "0000001"])

        txt = broker_export.export_ths_txt(data).decode("gbk")
        self.assertEqual(txt.strip().split("\r\n"), ["600519", "600030", "512890", "000001"])

        csv_text = broker_export.export_basket_csv(data).decode("gbk")
        self.assertTrue(csv_text.startswith("证券代码,市场代码,证券名称,买卖方向,条件类型,触发价,委托价,委托数量,止损价,止盈价,有效期,预计金额,预估费用,备注"))
        self.assertIn("红利低波ETF", csv_text)
        self.assertIn("中信证券", csv_text)

        bundle = json.loads(broker_export.export_qmt_json(data).decode("utf-8"))
        self.assertEqual(bundle["schema"], "stock_pilot_broker_orders_v1")
        self.assertEqual(len(bundle["orders"]), 5)

        helper_src = broker_export.build_windows_helper_script("http://100.64.0.1:8765")
        compile(helper_src, "stock_pilot_win_helper.py", "exec")
        self.assertIn("http://100.64.0.1:8765", helper_src)
        self.assertIn("clip", helper_src)
        self.assertIn("YES", helper_src)

    def test_dispatch_qmt_guardrails_and_success(self) -> None:
        # 1. 未人工二次确认拒绝
        r1 = broker_export.dispatch_ticket_to_qmt(self.ctx, {"code": "512890", "side": "BUY", "qty": 100, "price": 1.25})
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["http_status"], 400)

        # 2. 未配置桥接地址拒绝
        r2 = broker_export.dispatch_ticket_to_qmt(self.ctx, {"confirmed": True, "code": "512890", "side": "BUY", "qty": 100, "price": 1.25})
        self.assertFalse(r2["ok"])
        self.assertIn("尚未配置", r2["error"])

        # 3. 急停拒绝
        self.db.save_risk_config({"qmt_bridge_url": "http://127.0.0.1:18088", "qmt_bridge_token": "sec", "emergency_stop": True})
        r3 = broker_export.dispatch_ticket_to_qmt(self.ctx, {"confirmed": True, "code": "512890", "side": "BUY", "qty": 100, "price": 1.25})
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["http_status"], 403)

        # 4. 超单笔上限拒绝
        self.db.save_risk_config({"emergency_stop": False, "max_single_order_yuan": 1000})
        r4 = broker_export.dispatch_ticket_to_qmt(self.ctx, {"confirmed": True, "code": "600030", "side": "BUY", "qty": 100, "price": 25.5})
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["http_status"], 403)

        # 5. 模拟桥接成功 + 写入审计记录
        self.db.save_risk_config({"max_single_order_yuan": 5000})
        with patch("urllib.request.urlopen", return_value=_FakeResp({"ok": True, "dry_run": True, "order_id": "DRY-1", "message": "[演练] 已记录"})):
            r5 = broker_export.dispatch_ticket_to_qmt(self.ctx, {"confirmed": True, "code": "512890", "name": "红利低波ETF", "side": "BUY", "qty": 100, "price": 1.25})
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["order_id"], "DRY-1")
        self.assertTrue(r5["dry_run"])
        self.assertGreaterEqual(len(self.db.reviews("qmt_semi_dispatch", 5)), 1)


if __name__ == "__main__":
    unittest.main()
