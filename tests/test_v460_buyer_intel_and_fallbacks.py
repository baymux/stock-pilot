# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.6.0 买方排雷/两融情绪/ETF份额/组合体检 + 腾讯/财联社备胎与科创板成交量口径测试（全离线）。"""

from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import buyer_intel, fund_flow, market, radar
from backend.db import Database


class TestV460BuyerIntelAndFallbacks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 10000, deposited_capital = 10000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 50000 WHERE id = 1")
        buyer_intel._AUDIT_CACHE.clear()
        buyer_intel._MACRO_CACHE = None

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            prices = {"512890": 1.25, "600030": 25.0, "600519": 1500.0, "510300": 4.0}
            return {
                "code": code,
                "name": code,
                "is_etf": code.startswith(("5", "159")),
                "decision": {"last_price": prices.get(code, 10.0)},
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_kcb_tencent_kline_volume_normalized(self) -> None:
        def _fake_json(url: str, timeout: int = 8):
            sym = "sh688981" if "sh688981" in url else "sh600030"
            bars = [
                [f"2026-12-{d:02d}", "10.0", "10.2", "10.5", "9.9", "100000", {}, "0", "102.0"]
                for d in range(10, 22)
            ]
            return {"data": {sym: {"qfqday": bars, "qt": {sym: ["1", sym, sym[2:], "10.2"]}}}}

        with patch("backend.market._http_get_json", side_effect=_fake_json):
            kcb = market._fetch_tencent_daily_klines("688981", limit=10, period="1d")
            main_b = market._fetch_tencent_daily_klines("600030", limit=10, period="1d")

        self.assertEqual(kcb["bars"][-1]["volume"], 1000.0)   # 100000 股 -> 1000 手
        self.assertEqual(main_b["bars"][-1]["volume"], 100000.0)  # 主板保持手不变

    def test_fund_flow_falls_back_to_tencent(self) -> None:
        tx_rows = [
            {"code": "pt01801790", "name": "非银金融", "zdf": "1.2", "zljlr": "54595.90"},
            {"code": "pt01801791", "name": "银行", "zdf": "-0.3", "zljlr": "-12000.0"},
        ]
        with patch("backend.fund_flow._fetch_em_board_flow", side_effect=RuntimeError("push2 blocked")), \
             patch("backend.fund_flow._http_get_json", return_value={"code": 0, "data": {"rank_list": tx_rows}}):
            items, src = fund_flow.fetch_live_board_flow("industry")
        self.assertEqual(src, "腾讯财经")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["name"], "非银金融")
        self.assertAlmostEqual(items[0]["net_inflow"], 545959000.0, places=1)

    def test_radar_falls_back_to_cls_limit_up(self) -> None:
        cls_payload = {
            "code": 200,
            "data": [
                {
                    "secu_code": "sh603232",
                    "secu_name": "格尔软件",
                    "time": "2026-12-25 14:30:12",
                    "up_reason": "量子科技+网络安全|详情",
                    "limit_up_days": 2,
                }
            ],
        }
        with patch("backend.radar._ths", side_effect=RuntimeError("ths down")), \
             patch("backend.radar._read", return_value=cls_payload):
            snap = radar._pool("2026-12-25")
        self.assertEqual(len(snap["rows"]), 1)
        self.assertEqual(snap["rows"][0]["code"], "603232")
        self.assertEqual(snap["rows"][0]["height"], 2)
        self.assertEqual(snap["rows"][0]["source"], "财联社备胎")

    def test_buyer_audit_stock_and_etf(self) -> None:
        etf_res = buyer_intel.fetch_stock_buyer_audit(self.db, "512890", force_refresh=True)
        self.assertTrue(etf_res["ok"])
        self.assertTrue(etf_res["is_etf"])
        self.assertEqual(etf_res["grade"], "pass")

        with patch("backend.buyer_intel._fetch_f10_quarters", return_value=([{"period": "2026三季报", "rev_yoy": 12.0, "profit_yoy": -30.0, "gross_margin": 20.0, "roe": 5.0, "ocf_ps": -0.5, "eps": 0.4}], "东财 F10 财报")), \
             patch("backend.buyer_intel._fetch_f10_business", return_value=([{"item_name": "核心产品", "revenue_pct": 68.5, "gross_margin_pct": 25.0}], "东财 F10 主营")), \
             patch("backend.buyer_intel._fetch_pledge", return_value=({"date": "2026-12-25", "ratio_pct": 35.2}, "中证登质押")), \
             patch("backend.buyer_intel._fetch_upcoming_lift", return_value=([{"date": "2027-01-15", "ratio_pct": 6.5, "market_cap_yi": 12.0, "type": "首发"}], "东财限售解禁")), \
             patch("backend.buyer_intel._fetch_holder_and_forecast", return_value=({"reduce_count_180d": 3, "increase_count_180d": 0, "latest_change": None, "forecast": {"type": "预减", "notice_date": "2026-12-20"}}, "东财股东增减持")), \
             patch("backend.buyer_intel._fetch_valuation_extras", return_value=({}, "")):
            res = buyer_intel.fetch_stock_buyer_audit(self.db, "000999", force_refresh=True)

        self.assertEqual(res["grade"], "danger")
        self.assertGreaterEqual(len(res["red_flags"]), 2)
        self.assertGreaterEqual(len(res["yellow_flags"]), 2)
        self.assertEqual(res["business_mix"][0]["item_name"], "核心产品")

    def test_macro_pulse_margin_etf_and_emotion(self) -> None:
        # 存入 2 天涨停归档用于计算晋级率
        self.db.save_state("radar:pool:2026-12-24", {"value": {"rows": [{"code": f"00000{i}", "height": 1} for i in range(1, 6)]}})
        self.db.save_state("radar:pool:2026-12-25", {"value": {"rows": [{"code": "000010", "height": 2}, {"code": "000011", "height": 1}]}})
        # 存入前一日 ETF 份额快照
        self.db.save_state("macro:etf_shares_hist", {"days": {"2026-12-24": {"510300": 900.0}}})

        def _fake_get(url: str, *, referer: str, timeout: float = 6.0):
            if "RPTA_RZRQ_LSHJ" in url:
                return {"result": {"data": [
                    {"DIM_DATE": "2026-12-25 00:00:00", "RZYE": None, "RZJME": None},
                    {"DIM_DATE": "2026-12-24 00:00:00", "RZYE": 2180000000000, "RZJME": 8000000000},
                ]}}
            if "commonQuery.do" in url:
                return {"result": [{"SEC_CODE": "510300", "SEC_NAME": "沪深300ETF", "TOT_VOL": "9200000"}]}
            if "fund.szse.cn" in url:
                return [{"data": [{"sys_key": "<a>159915</a>", "kzjcurl": "<a>创业板ETF</a>", "dqgm": "300,000"}]}]
            return {}

        with patch("backend.buyer_intel._get_json", side_effect=_fake_get), \
             patch("backend.buyer_intel._backfill_emotion_days", return_value=0), \
             patch("backend.buyer_intel._fetch_tencent_valuation_quotes", return_value={}), \
             patch("backend.calendar_cn.now_cn", return_value=datetime(2026, 12, 25, 16, 0)):
            pulse = buyer_intel.fetch_market_macro_pulse(self.db, force_refresh=True)

        self.assertTrue(pulse["margin"]["ok"])
        self.assertEqual(pulse["margin"]["date"], "2026-12-24")
        self.assertAlmostEqual(pulse["margin"]["net_buy_yi"], 80.0, places=1)
        self.assertTrue(pulse["etf_shares"]["ok"])
        etf300 = next(x for x in pulse["etf_shares"]["items"] if x["code"] == "510300")
        self.assertAlmostEqual(etf300["delta_yi"], 20.0, places=1)
        self.assertTrue(pulse["emotion"]["ok"])
        self.assertEqual(pulse["emotion"]["latest"]["promotion_rate_pct"], 20.0)

    def test_portfolio_health_concentration_and_stoploss(self) -> None:
        # 空仓应返回 100 分
        empty_h = buyer_intel.build_portfolio_health(self.ctx, book="real")
        self.assertEqual(empty_h["score"], 100)
        self.assertEqual(empty_h["grade"], "empty")

        # 登记两只无止损且集中在科技/券商的实盘持仓
        self.db.create_or_add_holding(code="600030", name="中信证券", is_etf=False, qty=200, price=25.0, stop_loss=0.0, bought_date="2026-12-24", account_type="real")
        self.db.create_or_add_holding(code="512880", name="证券ETF", is_etf=True, qty=2000, price=1.0, stop_loss=0.0, bought_date="2026-12-24", account_type="real")
        h = buyer_intel.build_portfolio_health(self.ctx, book="real")
        self.assertLess(h["score"], 80)
        self.assertTrue(any("未设止损" in w for w in h["warnings"]))
        self.assertTrue(h["metrics"]["worst_loss_yuan"] > 0)


if __name__ == "__main__":
    unittest.main()
