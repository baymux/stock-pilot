# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.0.1 个股分析进入卡顿性能优化专项测试（全离线）。"""

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from backend import datasources, market, operations, server
from backend.db import Database


def _make_bars(n: int = 80, base: float = 10.0, code: str = "600036") -> dict:
    start = datetime.now() - timedelta(days=n + 10)
    bars = []
    cur = base
    d = start
    while len(bars) < n:
        if d.weekday() < 5:
            o = round(cur, 2)
            c = round(cur * 1.003, 2)
            bars.append(
                {
                    "time": d.strftime("%Y-%m-%d"),
                    "open": o,
                    "close": c,
                    "high": round(max(o, c) * 1.01, 2),
                    "low": round(min(o, c) * 0.99, 2),
                    "volume": 10000.0,
                    "amount": 100000.0,
                    "pct": 0.3,
                }
            )
            cur = c
        d += timedelta(days=1)
    bars[-1]["time"] = datetime.now().strftime("%Y-%m-%d")
    return {
        "code": code,
        "name": "测试标的",
        "is_etf": False,
        "decimal": 2,
        "period": "1d",
        "adjust": "qfq",
        "volume_unit": "hand",
        "bars": bars,
        "source": "tencent",
        "market_time": datetime.now().strftime("%Y-%m-%d 15:00:00"),
        "last_bar_date": bars[-1]["time"],
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


class TestV401ChartPerf(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.db"
        self.db = Database(self.db_path)
        market.reset_kline_source_cooldown()

    def tearDown(self) -> None:
        market.reset_kline_source_cooldown()
        self.db.close() if hasattr(self.db, "close") else None
        self._tmp.cleanup()

    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "4.1.0")

    def test_memory_endpoint_skips_quote_fetch_when_empty_and_uses_price_hint(self) -> None:
        with (
            patch.object(server.AutoTradeEngine, "start", return_value=None),
            patch.object(server.HoldingMonitor, "start", return_value=None),
        ):
            srv = server.create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with patch.object(server, "fetch_batch_quotes") as mock_q:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/memory/000831", timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["ok"])
                self.assertEqual(body["items"], [])
                mock_q.assert_not_called()

                # 写入一条记忆后，传入 ?price= 时不应打外网
                self.db.add_stock_memory(
                    code="000831",
                    name="中国稀土",
                    mode="diag",
                    verdict="WAIT",
                    summary="观察",
                    price_at_time=40.0,
                )
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/memory/000831?price=44.0", timeout=5) as resp:
                    body2 = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body2["ok"])
                self.assertEqual(len(body2["items"]), 1)
                self.assertAlmostEqual(body2["items"][0]["current_price"], 44.0, places=2)
                self.assertAlmostEqual(body2["items"][0]["change_pct"], 10.0, places=2)
                mock_q.assert_not_called()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_analyze_symbol_includes_sim_date(self) -> None:
        with (
            patch.object(server.AutoTradeEngine, "start", return_value=None),
            patch.object(server.HoldingMonitor, "start", return_value=None),
        ):
            ctx = server.AppContext(self.db)
        sample = _make_bars(code="600036")
        with patch.object(server, "fetch_klines", return_value=sample):
            ana = ctx.analyze_symbol("600036", period="1d", force_refresh=False)
        self.assertIn("sim_date", ana)
        self.assertTrue(bool(ana["sim_date"]))

    def test_intel_aggregation_cache_and_concurrency(self) -> None:
        calls = {"news": 0, "ann": 0}
        lock = threading.Lock()

        def fake_news(*args, **kwargs):
            time.sleep(0.12)
            with lock:
                calls["news"] += 1
            return {"items": [{"title": "测试新闻", "date": "2026-12-25", "sentiment": "neutral"}], "risk_alerts": []}

        def fake_ann(*args, **kwargs):
            time.sleep(0.12)
            with lock:
                calls["ann"] += 1
            return [{"title": "正常公告", "date": "2026-12-25", "url": "", "risk_hits": []}]

        def fake_rep(*args, **kwargs):
            time.sleep(0.12)
            return []

        def fake_lhb(*args, **kwargs):
            time.sleep(0.12)
            return []

        with (
            patch.object(datasources, "fetch_stock_news", side_effect=fake_news),
            patch.object(datasources, "fetch_eastmoney_announcements", side_effect=fake_ann),
            patch.object(datasources, "fetch_eastmoney_reports", side_effect=fake_rep),
            patch.object(datasources, "fetch_eastmoney_longhubang", side_effect=fake_lhb),
            patch.object(datasources, "fetch_tushare_basic", return_value=None),
            patch.object(datasources, "fetch_tushare_float", return_value=None),
            patch.object(datasources, "fetch_tushare_fina", return_value=None),
            patch.object(datasources, "fetch_tushare_moneyflow", return_value=None),
            patch.object(datasources, "search_bocha_news", return_value=[]),
            patch.object(datasources, "search_tavily_news", return_value=[]),
        ):
            t0 = time.perf_counter()
            r1 = datasources.fetch_enriched_stock_intel(self.db, "000831", "中国稀土")
            dt1 = time.perf_counter() - t0
            self.assertEqual(r1["code"], "000831")
            self.assertLess(dt1, 0.35, f"并发拉取预期远快于串行 0.48s，实际 {dt1:.3f}s")
            self.assertEqual(calls["news"], 1)
            self.assertEqual(calls["ann"], 1)

            # 第二次命中聚合缓存，不重打子源
            r2 = datasources.fetch_enriched_stock_intel(self.db, "000831", "中国稀土")
            self.assertEqual(r2["code"], "000831")
            self.assertEqual(calls["news"], 1)
            self.assertEqual(calls["ann"], 1)

            # force_refresh=True 强制穿透缓存
            datasources.fetch_enriched_stock_intel(self.db, "000831", "中国稀土", force_refresh=True)
            self.assertEqual(calls["news"], 2)
            self.assertEqual(calls["ann"], 2)

    def test_eastmoney_kline_cooldown_skips_dead_source_and_respects_force_refresh(self) -> None:
        sample = _make_bars(code="600036")
        with (
            patch.object(market, "_fetch_eastmoney_klines", side_effect=ConnectionResetError("disconnect")) as mock_em,
            patch.object(market, "_fetch_tencent_daily_klines", return_value=sample) as mock_tx,
            patch.object(market, "is_stale_quote", return_value=False),
            patch.object(market, "evaluate_quote_freshness", return_value={"state": "closed"}),
        ):
            # 第一次触发东财断连并写入冷却表，自动降级腾讯
            res1 = market.fetch_klines(self.db, "600036", period="1d", limit=80, force_refresh=False)
            self.assertEqual(res1["source"], "tencent")
            self.assertEqual(mock_em.call_count, 1)
            self.assertEqual(mock_tx.call_count, 1)

            # 换一个未缓存的股票，冷却期内应跳过东财直走腾讯
            sample2 = _make_bars(code="000001")
            mock_tx.return_value = sample2
            res2 = market.fetch_klines(self.db, "000001", period="1d", limit=80, force_refresh=False)
            self.assertEqual(res2["source"], "tencent")
            self.assertEqual(mock_em.call_count, 1)

            # force_refresh=True 绕过冷却重新探测东财
            market.fetch_klines(self.db, "000001", period="1d", limit=80, force_refresh=True)
            self.assertEqual(mock_em.call_count, 2)

            # 重置冷却后应重新尝试东财
            market.reset_kline_source_cooldown(str(self.db_path))
            sample3 = _make_bars(code="600519")
            mock_tx.return_value = sample3
            market.fetch_klines(self.db, "600519", period="1d", limit=80, force_refresh=False)
            self.assertEqual(mock_em.call_count, 3)

    def test_frontend_static_optimizations_present(self) -> None:
        app_js = Path("web/app.js").read_text(encoding="utf-8")
        desk_css = Path("web/desk.css").read_text(encoding="utf-8")
        self.assertIn("chartCache: new Map()", app_js)
        self.assertIn("intelCache: new Map()", app_js)
        self.assertIn("if (data.sim_date)", app_js)
        self.assertIn("resizeActiveCharts()", app_js)
        self.assertIn("chart-loading", app_js)
        self.assertIn("#tab-chart.chart-loading .chart-layout", desk_css)
        self.assertIn("flushSeg", app_js)
        self.assertIn('$("chartHoverFloat")?.classList.add("hidden")', app_js)

    def test_etf_and_unrelated_news_do_not_trigger_false_hard_risk(self) -> None:
        noisy_news = {
            "items": [
                {
                    "title": "金科股份锁定面值退市，A股收盘点评",
                    "summary": "沪深300ETF成交活跃，个股方面金科股份退市风险加剧",
                    "date": "2026-12-25",
                    "sentiment": "negative",
                    "risk_hits": ["退市"],
                }
            ],
            "risk_alerts": ["退市"],
        }
        with (
            patch.object(datasources, "fetch_stock_news", return_value=noisy_news),
            patch.object(datasources, "fetch_eastmoney_announcements", return_value=[]),
            patch.object(datasources, "fetch_eastmoney_reports", return_value=[]),
            patch.object(datasources, "fetch_eastmoney_longhubang", return_value=[]),
            patch.object(datasources, "fetch_tushare_basic", return_value=None),
            patch.object(datasources, "fetch_tushare_float", return_value=None),
            patch.object(datasources, "fetch_tushare_fina", return_value=None),
            patch.object(datasources, "fetch_tushare_moneyflow", return_value=None),
            patch.object(datasources, "search_bocha_news", return_value=[]),
            patch.object(datasources, "search_tavily_news", return_value=[]),
        ):
            etf_res = datasources.fetch_enriched_stock_intel(self.db, "510300", "沪深300ETF", force_refresh=True)
            self.assertEqual(etf_res["hard_risk_hits"], [])
            self.assertEqual(etf_res["risk_alerts"], [])

    def test_stock_risk_scan_ignores_unrelated_news_but_keeps_self_and_announcements(self) -> None:
        mixed_news = {
            "items": [
                {
                    "title": "某无关公司因财务造假被立案退市",
                    "summary": "大盘震荡分化",
                    "date": "2026-12-25",
                    "sentiment": "negative",
                }
            ],
            "risk_alerts": [],
        }
        with (
            patch.object(datasources, "fetch_stock_news", return_value=mixed_news),
            patch.object(datasources, "fetch_eastmoney_announcements", return_value=[]),
            patch.object(datasources, "fetch_eastmoney_reports", return_value=[]),
            patch.object(datasources, "fetch_eastmoney_longhubang", return_value=[]),
            patch.object(datasources, "fetch_tushare_basic", return_value=None),
            patch.object(datasources, "fetch_tushare_float", return_value=None),
            patch.object(datasources, "fetch_tushare_fina", return_value=None),
            patch.object(datasources, "fetch_tushare_moneyflow", return_value=None),
            patch.object(datasources, "search_bocha_news", return_value=[]),
            patch.object(datasources, "search_tavily_news", return_value=[]),
        ):
            r_clean = datasources.fetch_enriched_stock_intel(self.db, "000831", "中国稀土", force_refresh=True)
            self.assertEqual(r_clean["hard_risk_hits"], [])

        # 官方公告或提及自身名称的新闻仍必须触发硬排雷
        self_ann = [{"title": "中国稀土：关于收到证监会立案告知书的公告", "date": "2026-12-25", "url": "", "risk_hits": ["立案"]}]
        with (
            patch.object(datasources, "fetch_stock_news", return_value={"items": [], "risk_alerts": []}),
            patch.object(datasources, "fetch_eastmoney_announcements", return_value=self_ann),
            patch.object(datasources, "fetch_eastmoney_reports", return_value=[]),
            patch.object(datasources, "fetch_eastmoney_longhubang", return_value=[]),
            patch.object(datasources, "fetch_tushare_basic", return_value=None),
            patch.object(datasources, "fetch_tushare_float", return_value=None),
            patch.object(datasources, "fetch_tushare_fina", return_value=None),
            patch.object(datasources, "fetch_tushare_moneyflow", return_value=None),
            patch.object(datasources, "search_bocha_news", return_value=[]),
            patch.object(datasources, "search_tavily_news", return_value=[]),
        ):
            r_hit = datasources.fetch_enriched_stock_intel(self.db, "000831", "中国稀土", force_refresh=True)
            self.assertIn("立案", r_hit["hard_risk_hits"])

    def test_intel_endpoint_resolves_chinese_name_from_cache_when_query_is_code(self) -> None:
        self.db.set_kline_cache("510300:1d:240", {"code": "510300", "name": "沪深300ETF", "bars": []})
        captured = {}

        def fake_intel(db, code, name, limit=6, force_refresh=False):
            captured["code"] = code
            captured["name"] = name
            return {"code": code, "name": name, "hard_risk_hits": [], "risk_alerts": []}

        with (
            patch.object(server.AutoTradeEngine, "start", return_value=None),
            patch.object(server.HoldingMonitor, "start", return_value=None),
        ):
            srv = server.create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with patch.object(server, "fetch_enriched_stock_intel", side_effect=fake_intel):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/intel/510300?name=510300", timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertEqual(captured.get("name"), "沪深300ETF")
            self.assertEqual(body["data"]["name"], "沪深300ETF")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
