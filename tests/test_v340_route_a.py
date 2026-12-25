# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v3.4.0（方案 1 / 路线 A）专项回归测试（全离线）。"""

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import autotrade, news_review as nr, operations, recommender as rec, tape
from backend.chanlun import analyze_chanlun
from backend.db import Database
from backend.indicators import compute_indicators
from backend.strategy import evaluate_stock


def _make_uptrend_bars(count: int = 80) -> list[dict]:
    bars = []
    price = 10.0
    for i in range(count):
        if i < count - 5:
            price *= 1.003
        elif i < count - 2:
            price *= 0.996
        else:
            price *= 1.004
        o = round(price * 0.997, 2)
        c = round(price, 2)
        h = round(max(o, c) * 1.005, 2)
        l = round(min(o, c) * 0.995, 2)
        vol = 100000 + (i % 5) * 8000 + (15000 if i == count - 1 else 0)
        bars.append(
            {
                "time": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": float(vol),
                "amount": round(vol * c, 2),
                "pct": 0.4 if i == count - 1 else 0.3,
            }
        )
    return bars


class V340RouteATests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "test.db"
        self.db = Database(self.db_path)
        rec.clear_screen_cache()

    def test_version_and_non_blocking_startup(self) -> None:
        self.assertEqual(operations.VERSION, "3.5.1")
        startup_js = Path("web/startup.js").read_text(encoding="utf-8")
        index_html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertNotIn("buildGate", index_html)
        self.assertNotIn("studio.js", index_html)
        self.assertNotIn("local-v320", startup_js)
        self.assertNotIn("window.fetch=", startup_js)
        self.assertNotIn("window.fetch =", startup_js)
        self.assertIn("pilot-ready", startup_js)

    def test_v341_ui_filters_no_pulse_and_styles(self) -> None:
        index_html = Path("web/index.html").read_text(encoding="utf-8")
        radar_js = Path("web/radar.js").read_text(encoding="utf-8")
        desk_css = Path("web/desk.css").read_text(encoding="utf-8")
        overview_css = Path("web/overview.css").read_text(encoding="utf-8")
        self.assertIn('id="mvMinCount"', index_html)
        self.assertNotIn('id="mvFilter"', index_html)
        self.assertNotIn("超过 10 只", index_html)
        self.assertNotIn('data-mtab="pulse"', index_html)
        self.assertNotIn("智能盯盘", index_html)
        self.assertNotIn("rdTen", radar_js)
        self.assertNotIn("＞10 只", radar_js)
        self.assertIn(".watch-choices button", desk_css)
        self.assertIn(".sp-stage", desk_css)
        self.assertIn(".sp-tools", desk_css)
        self.assertIn(".mv-min-filter", overview_css)

    def test_intraday_does_not_deadlock_without_five_day_minutes(self) -> None:
        bars = _make_uptrend_bars(80)
        ind = compute_indicators(bars)
        ind["intraday_volume"] = True
        ind["same_clock_missing"] = True
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, risk_cfg={"usable_budget": 10000})
        self.assertNotEqual(dec.get("headline"), "同刻五日样本不足")
        self.assertTrue(any(c.get("id") == "volume_clock" for c in dec.get("checks", [])))

    def test_profiles_evaluate_falls_back_when_same_clock_missing(self) -> None:
        from backend import profiles

        bars = _make_uptrend_bars(30)
        day = bars[-1]["time"]
        analysis = {"code": "600036", "bars": bars, "same_clock": {}}
        quote = {"state": "live", "quote_time": f"{day} 10:30:00", "price_date": day}
        res = profiles.evaluate(analysis, "normal", quote=quote)
        self.assertNotIn("缺前五交易日同刻量能", res.get("reason", ""))
        self.assertTrue(res.get("same_clock_missing"))
        self.assertIsNotNone(res.get("volume_pace"))

    def test_paper_match_with_and_without_depth(self) -> None:
        # 有盘口 depth：保守吃对手一档
        self.assertEqual(
            autotrade.paper_match({"depth": {"ask": 10.0, "ask_shares": 250}}, "BUY", 500, 10.0),
            200,
        )
        self.assertEqual(
            autotrade.paper_match({"depth": {"ask": 10.05, "ask_shares": 500}}, "BUY", 300, 10.0),
            0,
        )
        # 缺盘口 depth（东财/同花顺常见情况）：退回整数手限价模拟
        self.assertEqual(autotrade.paper_match({}, "BUY", 350, 10.0), 300)
        self.assertEqual(autotrade.paper_match({}, "SELL", 200, 10.0), 200)
        # 停牌 / 涨跌停依然拦截
        self.assertEqual(autotrade.paper_match({"suspended": True}, "BUY", 200, 10.0), 0)
        self.assertEqual(autotrade.paper_match({"limit_up": True}, "BUY", 200, 10.0), 0)
        self.assertEqual(autotrade.paper_match({"limit_down": True}, "SELL", 200, 10.0), 0)

    def test_style_all_dedupes_news_fetches(self) -> None:
        ctx = SimpleNamespace(db=self.db)
        with (
            patch.object(rec, "fetch_market_news", return_value=[]) as mock_news,
            patch.object(rec, "fetch_hot_stocks", return_value={"items": []}),
            patch.object(rec, "search_eastmoney_smart_tag", return_value=[]),
        ):
            rows, _ = rec._collect_candidates(ctx, "all", "all", max_budget=10000)
        self.assertEqual(mock_news.call_count, 1)
        self.assertTrue(len(rows) > 0)

    def test_market_overview_breadth_outage_honest_with_tencent_indices(self) -> None:
        fake_tx = {
            "000001": {"code": "000001", "name": "上证指数", "price": 3500.0, "prev_close": 3510.0, "chg": -10.0, "pct": -0.28, "up_count": 0, "down_count": 0, "flat_count": 0},
            "399001": {"code": "399001", "name": "深证成指", "price": 10300.0, "prev_close": 10350.0, "chg": -50.0, "pct": -0.48, "up_count": 0, "down_count": 0, "flat_count": 0},
        }
        with (
            patch.object(nr, "fetch_batch_quotes", side_effect=ConnectionResetError("em down")),
            patch.object(nr, "fetch_tencent_index_quotes", return_value=fake_tx),
            patch.object(nr, "_http_get_text", side_effect=ConnectionResetError("sector down")),
        ):
            ov = nr.fetch_market_overview(self.db, force_refresh=True)
        br = ov["breadth"]
        self.assertFalse(br["breadth_available"])
        self.assertIsNone(br["temp_score"])
        self.assertNotIn("冰点", br["temp_label"])
        self.assertEqual(len(ov["indices"]), 2)
        self.assertIn("腾讯", ov["source_label"])

    def test_cleanup_bloat_and_record_review_cap(self) -> None:
        with self.db._lock:
            self.db._conn.executemany(
                "INSERT INTO review_journal(created_at, kind, ref, payload) VALUES ('2026-12-01', 'test', 'r', '{}')",
                [() for _ in range(605)],
            )
            self.db._conn.executemany(
                "INSERT INTO observations(topic, subject, at, seen, source, digest, payload) VALUES ('t', ?, '2026-12-01', '2026-12-01', 's', ?, '{}')",
                [(f"s{i}", f"d{i}") for i in range(605)],
            )
            for d in range(1, 11):
                self.db._conn.execute(
                    "INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, '{}')",
                    (f"minutes:600036:2026-12-{d:02d}",),
                )
            self.db._conn.execute(
                "INSERT INTO kline_cache(cache_key, payload, updated_at) VALUES ('manual_screen:x', '{}', ?)",
                (time.time(),),
            )
            self.db._conn.execute(
                "INSERT INTO kline_cache(cache_key, payload, updated_at) VALUES ('stale_k', '{}', ?)",
                (time.time() - 30 * 86400,),
            )
            self.db._conn.execute(
                "INSERT INTO kline_cache(cache_key, payload, updated_at) VALUES ('fresh_k', '{}', ?)",
                (time.time(),),
            )
            self.db._conn.execute(
                "INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('llm_config', '{\"ok\":1}')"
            )
            self.db._conn.commit()
        self.db.add_watchlist("510880", "红利ETF", True, "keep")
        wl_before = len(self.db.list_watchlist())

        report = self.db.cleanup_bloat(kline_max_age_days=7)
        self.assertTrue(report["ok"])
        self.assertEqual(report["review_deleted"], 105)
        self.assertEqual(report["observations_deleted"], 105)
        self.assertEqual(report["minutes_deleted"], 3)
        self.assertEqual(report["kline_deleted"], 2)
        self.assertEqual(len(self.db.list_watchlist()), wl_before)
        self.assertIsNotNone(self.db.get_kline_cache("fresh_k"))
        self.assertIsNone(self.db.get_kline_cache("manual_screen:x"))
        llm_row = self.db._conn.execute("SELECT value FROM kv_settings WHERE key='llm_config'").fetchone()
        self.assertEqual(llm_row[0], '{"ok":1}')

        # tape.save_series 也按标的保留最多 7 天
        self.db.record_review("test", "r", {"n": 1})
        self.assertLessEqual(
            self.db._conn.execute("SELECT COUNT(*) FROM review_journal").fetchone()[0],
            600,
        )


if __name__ == "__main__":
    unittest.main()
