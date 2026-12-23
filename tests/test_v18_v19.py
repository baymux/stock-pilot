# -*- coding: utf-8 -*-
"""Stock Pilot v1.8（全市场快照 / 月历校核 / 沪深300基准）与 v1.9（ETF份额 / PCF篮子重合）离线单元测试。"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.backtest import run_portfolio_backtest
from backend.calendar_cn import fetch_szse_month_calendar
from backend.db import Database
from backend.etf_data import (
    calc_etf_basket_overlap,
    fetch_etf_shares_overview,
    fetch_etf_shares_sz,
    parse_pcf_json,
    parse_pcf_xml,
)
from backend.market_snapshot import fetch_market_snapshot, filter_market_snapshot


class _FakeResp:
    def __init__(self, text: str):
        self._raw = text.encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestV18AndV19(TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)

    # ---------- v1.8 深交所月历完整性校核 ----------
    def test_szse_calendar_detects_missing_duplicate_and_bad_flag(self):
        # 缺行（只给 1 天）
        p_short = json.dumps({"data": [{"jyrq": "2026-12-01", "jybz": "1"}]})
        with patch("urllib.request.urlopen", return_value=_FakeResp(p_short)):
            r1 = fetch_szse_month_calendar(2026, 12)
        self.assertFalse(r1["ok"])
        self.assertTrue(any("不完整" in x for x in r1["issues"]))

        # 重复日期 + 缺失交易标志
        rows_dup = [{"jyrq": f"2026-12-{d:02d}", "jybz": "1"} for d in range(1, 32)]
        rows_dup.append({"jyrq": "2026-12-01", "jybz": "1"})
        rows_dup[5]["jybz"] = ""
        with patch("urllib.request.urlopen", return_value=_FakeResp(json.dumps({"data": rows_dup}))):
            r2 = fetch_szse_month_calendar(2026, 12)
        self.assertFalse(r2["ok"])
        self.assertTrue(any("重复日期" in x for x in r2["issues"]))
        self.assertTrue(any("jybz" in x for x in r2["issues"]))

    # ---------- v1.8 全市场快照批次完整性保护 & 分层筛选 ----------
    def test_market_snapshot_complete_and_failed_batch_preserves_old(self):
        p1 = {
            "data": {
                "total": 40,
                "diff": [{"f12": f"600{i:03d}", "f14": f"股{i}", "f2": 5.0, "f3": 1.2, "f5": 10000, "f6": 50000000} for i in range(1, 21)],
            }
        }
        p2 = {
            "data": {
                "total": 40,
                "diff": [{"f12": f"600{i:03d}", "f14": f"股{i}", "f2": 5.0, "f3": 1.5, "f5": 10000, "f6": 60000000} for i in range(21, 41)],
            }
        }
        with patch("backend.market_snapshot._http_get_json", side_effect=[p1, p2]):
            ok_res = fetch_market_snapshot(self.db, scope="ashare", force_refresh=True, page_size=20)
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["meta"]["unique_count"], 40)
        self.assertTrue(ok_res["meta"]["complete"])

        # 第二批在第 2 页超时 -> 绝不能覆盖第 1 批完整快照
        with patch("backend.market_snapshot._http_get_json", side_effect=[p1, TimeoutError("boom")]):
            bad_res = fetch_market_snapshot(self.db, scope="ashare", force_refresh=True, page_size=20)
        self.assertFalse(bad_res["ok"])
        self.assertEqual(bad_res["last_complete_meta"]["batch_id"], ok_res["meta"]["batch_id"])

        cached_complete = self.db.get_kline_cache("market_snapshot:complete:v1:ashare")[0]
        self.assertEqual(cached_complete["meta"]["batch_id"], ok_res["meta"]["batch_id"])

    def test_market_snapshot_layered_filter_reasons(self):
        rows = [
            {"code": "600001", "name": "稳健银行", "is_etf": False, "price": 5.0, "pct": 1.2, "volume": 1000, "amount": 50000000},
            {"code": "600002", "name": "ST风险股", "is_etf": False, "price": 3.0, "pct": 1.0, "volume": 1000, "amount": 50000000},
            {"code": "600003", "name": "停牌股", "is_etf": False, "price": 4.0, "pct": 0.0, "volume": 1000, "amount": 50000000},
            {"code": "600004", "name": "零量股", "is_etf": False, "price": 4.0, "pct": 0.0, "volume": 0, "amount": 50000000},
            {"code": "600519", "name": "高价龙头", "is_etf": False, "price": 1500.0, "pct": 1.0, "volume": 1000, "amount": 90000000},
        ]
        res = filter_market_snapshot(rows, max_budget=1000.0, suspended_codes=["600003"], min_amount=10000000.0)
        self.assertEqual([x["code"] for x in res["items"]], ["600001"])
        self.assertEqual(res["excluded"]["st_or_delist"], 1)
        self.assertEqual(res["excluded"]["suspended"], 1)
        self.assertEqual(res["excluded"]["zero_volume"], 1)
        self.assertEqual(res["excluded"]["unaffordable"], 1)

    # ---------- v1.8 组合回测复权混用警告 ----------
    def test_backtest_metadata_and_mixed_adjust_warning(self):
        d0 = datetime(2026, 1, 1).date()
        bars = [
            {"time": (d0 + timedelta(days=i)).strftime("%Y-%m-%d"), "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 10000}
            for i in range(65)
        ]
        pool = {
            "510300": {"name": "沪深300ETF", "is_etf": True, "source": "tencent", "adjust": "qfq", "volume_unit": "hand", "bars": bars},
            "159915": {"name": "创业板ETF", "is_etf": True, "source": "ths", "adjust": "none", "volume_unit": "share", "bars": bars},
        }
        r = run_portfolio_backtest(pool, initial_cash=10000.0, style="short", benchmark_bars=bars)
        self.assertEqual(r["benchmark_status"], "ok")
        self.assertEqual(r["benchmark_meta"]["return_basis"], "close_to_close_price_return")
        self.assertIn("qfq", r["adjust_warning"])
        self.assertIn("none", r["adjust_warning"])

    # ---------- v1.9 ETF 份额规模（严格分日期 / 深交所拒绝冒充历史日期） ----------
    def test_etf_shares_date_separation_and_sz_rejects_history(self):
        sh_json = json.dumps(
            {
                "result": [
                    {"SEC_CODE": "510300", "SEC_NAME": "沪深300ETF", "TOT_VOL": "5000000.5", "STAT_DATE": "2026-12-22"}
                ]
            }
        )
        sz_json = json.dumps(
            [
                {
                    "metadata": {"subname": "2026-12-23"},
                    "data": [{"sys_key": "159915", "jjjc": "创业板ETF", "dqgm": "3200000"}],
                }
            ]
        )

        def _fake_text(url, headers, timeout=8):
            return sh_json if "sse.com.cn" in url else sz_json

        with patch("backend.etf_data._http_get_text", side_effect=_fake_text):
            ov = fetch_etf_shares_overview(self.db)
        self.assertTrue(ov["ok"])
        self.assertFalse(ov["dates_aligned"])
        self.assertEqual(ov["sh"]["trade_date"], "2026-12-22")
        self.assertEqual(ov["sz"]["trade_date"], "2026-12-23")
        self.assertIn("不等同于资金净流入", ov["disclaimer"])

        # 深交所快照是 2026-12-23，请求 2026-12-10 必须拒绝
        with patch("backend.etf_data._http_get_text", return_value=sz_json):
            bad_hist = fetch_etf_shares_sz(self.db, trade_date="2026-12-10")
        self.assertFalse(bad_hist["ok"])
        self.assertIn("不能用它冒充历史日期", bad_hist["error"])

    # ---------- v1.9 PCF XML/JSON 现金占位剔除与篮子重合度 ----------
    def test_pcf_parse_and_overlap(self):
        xml_a = """
        <PCFFile>
          <TradingDay>20261223</TradingDay>
          <CreationRedemptionUnit>900000</CreationRedemptionUnit>
          <Components>
            <Component><UnderlyingSecurityID>600036</UnderlyingSecurityID><UnderlyingSymbol>招商银行</UnderlyingSymbol><ComponentShare>1000</ComponentShare><SubstituteFlag>1</SubstituteFlag><Weight>30.0</Weight></Component>
            <Component><UnderlyingSecurityID>600519</UnderlyingSecurityID><UnderlyingSymbol>贵州茅台</UnderlyingSymbol><ComponentShare>100</ComponentShare><SubstituteFlag>1</SubstituteFlag><Weight>70.0</Weight></Component>
            <Component><UnderlyingSecurityID>159900</UnderlyingSecurityID><UnderlyingSymbol>申赎现金</UnderlyingSymbol><ComponentShare>0</ComponentShare><SubstituteFlag>0</SubstituteFlag></Component>
          </Components>
        </PCFFile>
        """
        pcf_a = parse_pcf_xml(xml_a, "510300")
        self.assertEqual(pcf_a["constituent_count"], 2)
        self.assertEqual(pcf_a["cash_placeholder_excluded"], 1)

        pcf_b = parse_pcf_json(
            {
                "trade_date": "2026-12-23",
                "constituents": [
                    {"code": "600036", "name": "招商银行", "quantity": 500, "substitute_flag": "1", "weight_pct": 20.0},
                    {"code": "000001", "name": "平安银行", "quantity": 800, "substitute_flag": "1", "weight_pct": 80.0},
                    {"code": "519900", "name": "现金替代", "quantity": 0},
                ],
            },
            "510500",
        )
        self.assertEqual(pcf_b["cash_placeholder_excluded"], 1)
        ov = calc_etf_basket_overlap(pcf_a, pcf_b)
        self.assertEqual(ov["shared_count"], 1)
        self.assertEqual(ov["jaccard_pct"], 33.33)
        self.assertEqual(ov["overlap_by_min_pct"], 50.0)
        self.assertEqual(ov["weight_overlap_pct"], 20.0)
        self.assertIn("不等同于基金实时持仓", ov["disclaimer"])
