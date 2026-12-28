# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v6.3 趋势题材雷达引擎 + API + 流水线联动 + 前端注册测试（全离线）。"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import pipeline, server, theme_radar
from backend.db import Database


class TestV630ThemeRadar(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        theme_radar.clear_theme_radar_cache()
        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=lambda c, **_: {"code": c, "name": c, "decision": {"action": "WAIT", "last_price": 10.0}})

        # 写入近 2 日涨停池缓存（含应被过滤的噪声概念）
        p1 = {
            "attempt": 1,
            "value": {
                "day": "2026-12-25",
                "rows": [
                    {"code": "002104", "name": "恒宝股份", "time": "09:35:00", "concepts": ["数字经济", "融资融券", "昨日涨停"], "industry": "通信设备", "height": 3, "pattern": "3天3板", "opens": 0},
                    {"code": "002212", "name": "天融信", "time": "09:42:00", "concepts": ["数字经济", "网络安全"], "industry": "软件开发", "height": 2, "pattern": "2连板", "opens": 1},
                    {"code": "600392", "name": "盛和资源", "time": "10:05:00", "concepts": ["稀土永磁"], "industry": "小金属", "height": 1, "pattern": "首板", "opens": 0},
                ],
            },
        }
        p2 = {
            "attempt": 1,
            "value": {
                "day": "2026-12-24",
                "rows": [
                    {"code": "002104", "name": "恒宝股份", "time": "09:31:00", "concepts": ["数字经济"], "industry": "通信设备", "height": 2, "pattern": "2连板", "opens": 0},
                ],
            },
        }
        with self.db.transaction(immediate=True):
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings (key, value) VALUES (?, ?)", ("radar:pool:2026-12-25", json.dumps(p1, ensure_ascii=False)))
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings (key, value) VALUES (?, ?)", ("radar:pool:2026-12-24", json.dumps(p2, ensure_ascii=False)))

    def tearDown(self) -> None:
        theme_radar.clear_theme_radar_cache()
        self._tmp.cleanup()

    def test_build_theme_radar_fusion_and_noise_filter(self) -> None:
        fake_ff = {
            "ok": True,
            "concept": {
                "items": [
                    {"code": "BK0578", "name": "稀土永磁", "net_inflow": 14.2e8, "change_pct": 2.4, "is_noise": False},
                    {"code": "BK0999", "name": "融资融券", "net_inflow": 99e8, "change_pct": 1.0, "is_noise": True},
                ]
            },
            "industry": {
                "items": [
                    {"code": "BK0737", "name": "软件开发", "net_inflow": 9.6e8, "change_pct": 1.8, "is_noise": False},
                ]
            },
        }
        fake_ce = {
            "ok": True,
            "days": [
                {
                    "date": "2026-12-25",
                    "events": [
                        {
                            "title": "数字经济政策催化升温",
                            "heat": 220000.0,
                            "direction": "数字经济",
                            "themes": [{"name": "数字经济"}],
                            "leaders": [{"code": "300001", "name": "创业先锋", "change_pct": 14.5, "board_tag": ""}],
                        }
                    ],
                }
            ],
        }
        with patch("backend.fund_flow.get_fund_flow_overview", return_value=fake_ff), \
             patch("backend.hot_center.fetch_concept_events", return_value=fake_ce):
            rd_1d = theme_radar.build_theme_radar(self.db, sort_by="1d", refresh=True)
            rd_5d = theme_radar.build_theme_radar(self.db, sort_by="5d", refresh=True)

        names = [x["name"] for x in rd_1d["themes"]]
        self.assertIn("数字经济", names)
        self.assertIn("稀土永磁", names)
        self.assertNotIn("融资融券", names)
        self.assertNotIn("昨日涨停", names)
        self.assertEqual(rd_1d["sources_ok"], 3)
        self.assertEqual(rd_1d["themes"][0]["name"], "数字经济")
        self.assertEqual(rd_5d["themes"][0]["name"], "数字经济")
        self.assertEqual(rd_1d["themes"][0]["days_on_list"], 2)
        self.assertEqual(rd_1d["themes"][0]["max_height"], 3)
        self.assertEqual(len(rd_1d["themes"][0]["catalysts"]), 1)

    def test_build_theme_detail_ladder_and_equal_weight_index(self) -> None:
        fake_bars_a = [
            {"time": f"2026-12-{d:02d}", "open": 10 + d * 0.2, "high": 10.5 + d * 0.2, "low": 9.8 + d * 0.2, "close": 10.2 + d * 0.2, "volume": 10000 + d * 100}
            for d in range(1, 16)
        ]
        fake_bars_b = [
            {"time": f"2026-12-{d:02d}", "open": 20 + d * 0.1, "high": 20.5 + d * 0.1, "low": 19.7 + d * 0.1, "close": 20.1 + d * 0.1, "volume": 8000 + d * 50}
            for d in range(1, 16)
        ]
        fake_quotes = {
            "002104": {"code": "002104", "name": "恒宝股份", "price": 13.43, "pct": 9.99, "amount": 1.2e9},
            "002212": {"code": "002212", "name": "天融信", "price": 8.47, "pct": 10.0, "amount": 9.3e8},
            "300001": {"code": "300001", "name": "创业先锋", "price": 22.0, "pct": 12.5, "amount": 5.0e8},
        }
        fake_ce = {
            "ok": True,
            "days": [{"date": "2026-12-25", "events": [{"title": "催化", "heat": 100000, "direction": "数字经济", "themes": [], "leaders": [{"code": "300001", "name": "创业先锋", "change_pct": 12.5}]}]}],
        }
        with patch("backend.fund_flow.get_fund_flow_overview", return_value={"ok": False}), \
             patch("backend.hot_center.fetch_concept_events", return_value=fake_ce), \
             patch("backend.market.fetch_tencent_batch_quotes", return_value=fake_quotes), \
             patch("backend.market.fetch_klines", side_effect=lambda _db, c, **_: {"code": c, "name": c, "bars": fake_bars_a if c != "300001" else fake_bars_b}):
            det = theme_radar.build_theme_detail(self.db, "数字经济", refresh=True)

        self.assertTrue(det["ok"])
        self.assertEqual(det["theme"]["name"], "数字经济")
        regimes = {s["code"]: s["regime"] for s in det["stocks"]}
        self.assertEqual(regimes["002104"], "10cm")
        self.assertEqual(regimes["300001"], "20cm")
        self.assertEqual(det["theme"]["up_count"], 3)
        self.assertEqual(det["theme"]["breadth_pct"], 100)
        self.assertEqual(len(det["leader_klines"]), 15)
        self.assertEqual(len(det["index_data"]["daily"]), 15)
        self.assertGreater(len(det["index_data"]["weekly"]), 0)
        self.assertGreater(len(det["index_data"]["monthly"]), 0)
        self.assertEqual(det["index_data"]["member_count"], 3)

    def test_build_theme_detail_finds_5d_theme_past_top40(self) -> None:
        # 注入 45 个当日强势干扰概念 + 1 个仅在 5日榜靠前的题材
        with self.db.transaction(immediate=True):
            rows_today = [
                {"code": f"60{i:04d}", "name": f"干扰{i}", "time": "09:30:00", "concepts": [f"噪声概念{i}"], "industry": "干扰业", "height": 5, "pattern": "5连板", "opens": 0}
                for i in range(1, 46)
            ]
            self.db._conn.execute(
                "INSERT OR REPLACE INTO kv_settings (key, value) VALUES (?, ?)",
                ("radar:pool:2026-12-25", json.dumps({"attempt": 1, "value": {"day": "2026-12-25", "rows": rows_today}}, ensure_ascii=False)),
            )
            old_rows = [{"code": "002101", "name": "广东鸿图", "time": "09:31:00", "concepts": ["老牌主线"], "industry": "汽车零部", "height": 4, "pattern": "4连板", "opens": 0}]
            for d in ("2026-12-24", "2026-12-23", "2026-12-22", "2026-12-21"):
                self.db._conn.execute(
                    "INSERT OR REPLACE INTO kv_settings (key, value) VALUES (?, ?)",
                    (f"radar:pool:{d}", json.dumps({"attempt": 1, "value": {"day": d, "rows": old_rows}}, ensure_ascii=False)),
                )
        with patch("backend.fund_flow.get_fund_flow_overview", return_value={"ok": False}), \
             patch("backend.hot_center.fetch_concept_events", return_value={"ok": False}), \
             patch("backend.market.fetch_tencent_batch_quotes", return_value={"002101": {"code": "002101", "name": "广东鸿图", "price": 12.0, "pct": 3.0, "amount": 5e8}}), \
             patch("backend.market.fetch_klines", return_value={"code": "002101", "name": "广东鸿图", "bars": []}):
            det = theme_radar.build_theme_detail(self.db, "汽车零部", refresh=True)
        self.assertTrue(det["ok"])
        self.assertEqual(len(det["stocks"]), 1)
        self.assertEqual(det["stocks"][0]["code"], "002101")
        self.assertEqual(det["theme"]["days_on_list"], 4)

    def test_routes_pipeline_signal_and_frontend_registration(self) -> None:
        # 1. Pipeline local signal helper (zero live network)
        sig = theme_radar.get_pipeline_theme_signals(self.db, limit=3)
        self.assertTrue(sig["ok"])
        self.assertIn("数字经济", sig["focus_names"])
        self.assertTrue(any(x["code"] == "002104" for x in sig["leaders"]))

        # 2. HTTP GET routes
        handler_cls = server.make_handler(self.ctx)
        for path, mock_fn in (
            ("/api/themes/radar?sort=5d", "backend.theme_radar.build_theme_radar"),
            ("/api/themes/detail?name=%E6%95%B0%E5%AD%97%E7%BB%8F%E6%B5%8E", "backend.theme_radar.build_theme_detail"),
            ("/api/themes/kline?code=002104", "backend.theme_radar.fetch_theme_stock_kline"),
        ):
            req = object.__new__(handler_cls)
            req.path = path
            req._send_json = Mock()
            with patch(mock_fn, return_value={"ok": True, "stub": True}) as m:
                req.do_GET()
                m.assert_called_once()
                req._send_json.assert_called_once_with({"ok": True, "stub": True})

        # 3. Frontend registration checks
        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="themes"', html)
        self.assertIn('id="tab-themes"', html)
        self.assertIn('/themes.js', html)
        app_js = Path("web/app.js").read_text(encoding="utf-8")
        self.assertIn('"themes"', app_js)
        self.assertTrue(Path("web/themes.js").exists())
        themes_js = Path("web/themes.js").read_text(encoding="utf-8")
        self.assertIn("/api/ai/module-analyze", themes_js)
        pipe_py = Path("backend/pipeline.py").read_text(encoding="utf-8")
        self.assertIn("theme_radar.get_pipeline_theme_signals", pipe_py)

    def test_sqlite_locked_connection_concurrent_stress(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import sqlite3

        errors: list[Exception] = []

        def _worker(tid: int) -> None:
            try:
                for i in range(40):
                    ck = f"stress_{tid}_{i % 5}"
                    self.db.set_kline_cache(ck, {"t": tid, "i": i})
                    _ = self.db.get_kline_cache(ck)
                    self.db.save_state(f"st:{tid}:{i % 3}", {"v": i})
                    _ = self.db.read_state(f"st:{tid}:{i % 3}")
                    # Deliberately bypass db._lock like legacy callers to verify _LockedConnection serializes it
                    _ = self.db._conn.execute(
                        "SELECT key FROM kv_settings WHERE key LIKE 'st:%' LIMIT 10"
                    ).fetchall()
            except Exception as exc:
                errors.append(exc)

        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(_worker, range(8)))

        self.assertEqual(errors, [])
        check = sqlite3.connect(str(self.db.db_path)).execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(check, "ok")


if __name__ == "__main__":
    unittest.main()
