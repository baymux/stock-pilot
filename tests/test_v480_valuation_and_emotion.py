# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.8.0 分类型买方估值锚 + 近10日短线情绪回填与昨日涨停溢价率测试（全离线）。"""

from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import buyer_intel, pipeline, prompt_runner
from backend.db import Database


class TestV480ValuationAndEmotion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        buyer_intel._AUDIT_CACHE.clear()
        buyer_intel._MACRO_CACHE = None

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            return {
                "code": code,
                "name": {"688100": "科创研发", "600030": "中信证券", "000001": "平安银行", "600888": "成熟白马"}.get(code, code),
                "is_etf": code.startswith(("5", "159")),
                "quote_freshness": {"state": "fresh"},
                "decision": {
                    "action": "BUY",
                    "badge": "建议买入",
                    "trend": "多头",
                    "hard_veto": False,
                    "last_price": 20.0,
                    "last_pct": 1.2,
                    "pct_5d": 2.5,
                    "headline": "回踩支撑",
                },
                "indicators": {},
                "kline_studio": {"current_state": {"label": "回踩买点", "reason": "缩量企稳"}, "consensus": {"verdict": "偏多", "bull": 6, "neutral": 2, "bear": 0}},
                "chanlun": {},
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_growth_rd_stock_uses_ps_ev_sales_and_avoids_negative_pe(self) -> None:
        q = [{"period": "2026三季报", "rev_yoy": 28.0, "profit_yoy": -15.0, "rev_ttm_yi": 100.0}]
        extras = {
            "price": 42.0,
            "pe_ttm": -45.0,
            "pb": 3.5,
            "total_mcap_yi": 420.0,
            "rd_ratio_pct": 18.5,
            "net_cash_yi": 12.0,
            "industry": "电子设备-半导体-集成电路",
        }
        val = buyer_intel._build_buyer_valuation("688100", q, extras, is_etf=False)
        self.assertEqual(val["company_type"], "growth_rd")
        self.assertEqual(val["valuation_grade"], "undervalued")
        self.assertAlmostEqual(val["ps_ttm"], 4.2, places=2)
        self.assertAlmostEqual(val["ev_sales"], 4.08, places=2)
        self.assertIn("PE为负已失效", val["plain_note"])
        self.assertEqual([m["label"] for m in val["metrics"]], ["PS-TTM", "EV/Sales", "研发费用率", "账面净现金"])

    def test_growth_stock_extreme_ps_triggers_overvalued_red_flag_and_veto(self) -> None:
        q = [{"period": "2026三季报", "rev_yoy": 10.0, "profit_yoy": 5.0, "roe": 6.0, "ocf_ps": 0.2, "eps": 0.1, "rev_ttm_yi": 10.0}]
        extras = {
            "price": 100.0,
            "pe_ttm": 180.0,
            "pb": 12.0,
            "total_mcap_yi": 300.0,
            "rd_ratio_pct": 15.0,
            "net_cash_yi": 5.0,
            "industry": "软件服务",
        }
        with patch("backend.buyer_intel._fetch_f10_quarters", return_value=(q, "东财 F10 财报")), \
             patch("backend.buyer_intel._fetch_f10_business", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_pledge", return_value=(None, "")), \
             patch("backend.buyer_intel._fetch_upcoming_lift", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_holder_and_forecast", return_value=({}, "")), \
             patch("backend.buyer_intel._fetch_valuation_extras", return_value=(extras, "腾讯估值 / 东财财务分红")):
            audit = buyer_intel.fetch_stock_buyer_audit(self.db, "688999", force_refresh=True)

        self.assertEqual(audit["valuation"]["company_type"], "growth_rd")
        self.assertEqual(audit["valuation"]["valuation_grade"], "overvalued")
        self.assertEqual(audit["grade"], "danger")
        self.assertTrue(any("买方估值严重透支" in rf for rf in audit["red_flags"]))

        ana = self.ctx.analyze_symbol("688999")
        keep, reason = pipeline._is_stock_keep(ana, "结论：偏多，图形极佳强烈看好。", buyer_audit=audit)
        self.assertFalse(keep)
        self.assertIn("买方排雷红灯拦截", reason)

    def test_financial_value_stock_uses_pb_pe_dividend_framework(self) -> None:
        q = [{"period": "2026三季报", "rev_yoy": 3.0, "profit_yoy": 4.0, "roe": 11.0, "ocf_ps": 1.2, "eps": 0.9, "rev_ttm_yi": 1500.0}]
        extras = {
            "price": 12.06,
            "pe_ttm": 5.38,
            "pb": 0.49,
            "total_mcap_yi": 2340.0,
            "dividend_yield_pct": 5.05,
            "industry": "金融-银行-股份制银行",
        }
        with patch("backend.buyer_intel._fetch_f10_quarters", return_value=(q, "东财 F10 财报")), \
             patch("backend.buyer_intel._fetch_f10_business", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_pledge", return_value=(None, "")), \
             patch("backend.buyer_intel._fetch_upcoming_lift", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_holder_and_forecast", return_value=({}, "")), \
             patch("backend.buyer_intel._fetch_valuation_extras", return_value=(extras, "腾讯估值 / 东财财务分红")):
            audit = buyer_intel.fetch_stock_buyer_audit(self.db, "000001", force_refresh=True)

        self.assertEqual(audit["valuation"]["company_type"], "financial_value")
        self.assertEqual(audit["valuation"]["valuation_grade"], "undervalued")
        self.assertEqual([m["label"] for m in audit["valuation"]["metrics"]], ["PE-TTM", "PB 市净率", "股息率(TTM)", "总市值"])
        self.assertTrue(any("买方估值占优" in g for g in audit["green_highlights"]))

    def test_mature_stock_extreme_pe_triggers_overvalued_red_flag(self) -> None:
        q = [{"period": "2026三季报", "rev_yoy": 5.0, "profit_yoy": 2.0, "roe": 8.0, "ocf_ps": 0.5, "eps": 0.4, "rev_ttm_yi": 50.0}]
        extras = {
            "price": 38.0,
            "pe_ttm": 95.0,
            "pb": 6.5,
            "total_mcap_yi": 180.0,
            "rd_ratio_pct": 1.2,
            "industry": "食品饮料",
        }
        with patch("backend.buyer_intel._fetch_f10_quarters", return_value=(q, "东财 F10 财报")), \
             patch("backend.buyer_intel._fetch_f10_business", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_pledge", return_value=(None, "")), \
             patch("backend.buyer_intel._fetch_upcoming_lift", return_value=([], "")), \
             patch("backend.buyer_intel._fetch_holder_and_forecast", return_value=({}, "")), \
             patch("backend.buyer_intel._fetch_valuation_extras", return_value=(extras, "腾讯估值 / 东财财务分红")):
            audit = buyer_intel.fetch_stock_buyer_audit(self.db, "600888", force_refresh=True)

        self.assertEqual(audit["valuation"]["company_type"], "value_mature")
        self.assertEqual(audit["valuation"]["valuation_grade"], "overvalued")
        self.assertEqual(audit["grade"], "danger")

    def test_ttm_revenue_calculation(self) -> None:
        rows_exact = [
            {"REPORT_DATE": "2026-09-30 00:00:00", "TOTALOPERATEREVE": 600e8},
            {"REPORT_DATE": "2025-12-31 00:00:00", "TOTALOPERATEREVE": 700e8},
            {"REPORT_DATE": "2025-09-30 00:00:00", "TOTALOPERATEREVE": 500e8},
        ]
        self.assertEqual(buyer_intel._compute_ttm_revenue_yi(rows_exact), 800.0)

        rows_ann = [{"REPORT_DATE": "2026-09-30 00:00:00", "TOTALOPERATEREVE": 600e8}]
        self.assertEqual(buyer_intel._compute_ttm_revenue_yi(rows_ann), 800.0)

    def test_emotion_curve_10day_backfill_and_caching(self) -> None:
        days = [f"2026-12-{d:02d}" for d in range(14, 24)]
        # Pre-populate the oldest 2 finalized days so they MUST NOT be re-fetched
        for d in days[:2]:
            self.db.save_state(
                f"radar:pool:{d}",
                {"value": {"day": d, "rows": [{"code": f"00000{i}", "height": 1} for i in range(1, 11)], "fetched": f"{d} 15:10:00"}},
            )
        fetched_calls: list[str] = []

        def _fake_pool(db, day_s: str):
            fetched_calls.append(day_s)
            rows = [{"code": f"0001{i:02d}", "height": 2 if i < 2 else 1} for i in range(10)]
            db.save_state(f"radar:pool:{day_s}", {"value": {"day": day_s, "rows": rows, "fetched": f"{day_s} 15:10:00"}})
            return {"day": day_s, "rows": rows, "fetched": f"{day_s} 15:10:00"}

        with patch("backend.buyer_intel._recent_trading_days", return_value=days), \
             patch("backend.radar.pool", side_effect=_fake_pool), \
             patch("backend.radar.trade_day", return_value=days[-1]), \
             patch("backend.buyer_intel._fetch_tencent_valuation_quotes", return_value={}):
            em = buyer_intel._compute_emotion_curve(self.db, backfill=True)

        self.assertEqual(sorted(fetched_calls), days[2:])
        self.assertEqual(em["days_count"], 10)
        self.assertEqual(len(em["days"]), 10)
        self.assertEqual(em["latest"]["promotion_rate_pct"], 20.0)

    def test_yesterday_limit_up_premium_and_stage1_risk_gate(self) -> None:
        prev_rows = [{"code": f"00000{i}", "height": 1} for i in range(1, 5)]
        fake_qt = {
            "000001": {"pct": -6.0},
            "000002": {"pct": -5.5},
            "000003": {"pct": -2.0},
            "000004": {"pct": 1.5},
        }
        with patch("backend.buyer_intel._fetch_tencent_valuation_quotes", return_value=fake_qt):
            yp = buyer_intel._compute_yesterday_premium("2026-12-24", prev_rows, "2026-12-25")

        self.assertTrue(yp["ok"])
        self.assertEqual(yp["sample_count"], 4)
        self.assertAlmostEqual(yp["avg_premium_pct"], -3.0, places=2)
        self.assertEqual(yp["positive_ratio_pct"], 25.0)
        self.assertEqual(yp["big_loss_count"], 2)
        self.assertEqual(yp["feedback_grade"], "cold")
        self.assertEqual(yp["feedback_label"], "核按钮亏钱效应")

        macro = {
            "margin": {"ok": True, "trend_5d_yi": 10.0},
            "emotion": {"ok": True, "emotion_label": "震荡修复", "latest": {"promotion_rate_pct": 15.0}, "yesterday_premium": yp},
        }
        sig = pipeline._extract_stage1_signals("市场震荡，建议仓位上限 50%", "", macro_pulse=macro)
        self.assertEqual(sig["regime"], "defense")
        self.assertLessEqual(sig["max_pos_pct"], 25)
        self.assertIn("昨日涨停今日均溢价 -3.00%", sig["macro_gate"])

    def test_prompt_runner_dossiers_include_valuation_and_yesterday_premium(self) -> None:
        fake_audit = {
            "ok": True,
            "valuation": {
                "ok": True,
                "framework_label": "高研发/成长股 · PS / EV-Sales / 研发率 / 净现金框架",
                "valuation_label": "成长低估区",
                "metrics": [{"label": "PS-TTM", "value": "4.20x"}],
                "plain_note": "PE为负已失效，改用PS/研发/净现金框架评估。",
            },
        }
        with patch("backend.prompt_runner.fetch_enriched_stock_intel", return_value={}), \
             patch("backend.buyer_intel.fetch_stock_buyer_audit", return_value=fake_audit):
            dossier, _, _ = prompt_runner._collect_single_stock(self.ctx, "688100", "科创研发")
        self.assertIn("买方分类型估值锚", dossier)
        self.assertIn("PS-TTM=4.20x", dossier)

        fake_mp = {
            "margin": {"ok": True, "date": "2026-12-24", "balance_yi": 21800, "net_buy_yi": 12.0, "trend_5d_yi": 30.0, "trend_label": "平稳"},
            "emotion": {
                "ok": True,
                "emotion_label": "震荡修复",
                "latest": {"limit_up": 45, "streak": 8, "max_height": 4, "promotion_rate_pct": 18.0},
                "yesterday_premium": {
                    "ok": True,
                    "prev_day": "2026-12-24",
                    "sample_count": 40,
                    "avg_premium_pct": 2.35,
                    "positive_ratio_pct": 65.0,
                    "big_loss_count": 1,
                    "feedback_label": "接力赚钱效应强",
                },
            },
            "etf_shares": {"ok": False, "items": []},
        }
        with patch("backend.prompt_runner.fetch_market_overview", return_value={}), \
             patch("backend.prompt_runner.get_fund_flow_overview", return_value={}), \
             patch("backend.prompt_runner.fetch_hot_stocks_cn", return_value={}), \
             patch("backend.prompt_runner.fetch_hot_stocks", return_value={}), \
             patch("backend.prompt_runner.fetch_lhb_daily", return_value={}), \
             patch("backend.prompt_runner.fetch_concept_events", return_value={}), \
             patch("backend.prompt_runner.fetch_market_news", return_value=[]), \
             patch("backend.buyer_intel.fetch_market_macro_pulse", return_value=fake_mp):
            mw_dossier, _, _ = prompt_runner._collect_market_wide(self.ctx, {"style": "balanced", "group": "multi"})
        self.assertIn("昨日涨停今日溢价", mw_dossier)
        self.assertIn("+2.35%", mw_dossier)
        self.assertIn("接力赚钱效应强", mw_dossier)


if __name__ == "__main__":
    unittest.main()
