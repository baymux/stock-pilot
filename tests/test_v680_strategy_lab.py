# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v6.8 策略选股实验室（指标选股 / 多策略漏斗 / 回测 / 一键投研直通）全离线测试。"""

from datetime import date, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import pipeline, server, strategy_lab
from backend.db import Database


def _make_bars(start_price: float = 10.0, daily_step: float = 0.05, n: int = 120) -> list[dict]:
    bars = []
    d = date(2026, 7, 1)
    px = start_price
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        prev = px
        px = max(1.0, px * (1.0 + daily_step * (1.0 if i % 4 != 3 else -0.35)))
        bars.append({
            "time": d.strftime("%Y-%m-%d"),
            "open": round(prev, 3),
            "high": round(max(prev, px) * 1.01, 3),
            "low": round(min(prev, px) * 0.99, 3),
            "close": round(px, 3),
            "volume": 100000.0 + (i % 5) * 20000.0,
            "pct": round((px - prev) / prev * 100.0, 2) if prev > 0 else 0.0,
        })
        d += timedelta(days=1)
    return bars


class TestV680StrategyLab(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.ctx = SimpleNamespace(db=self.db)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_presets_metadata_and_evaluate(self) -> None:
        self.assertEqual(len(strategy_lab.PRESET_STRATEGIES), 8)
        ids = {p["id"] for p in strategy_lab.PRESET_STRATEGIES}
        for need in ("ma_pullback", "macd_golden", "rsi_kdj_oversold", "boll_support", "breakout_20d", "dividend_low_vol", "small_budget_momentum", "chanlun_resonance"):
            self.assertIn(need, ids)

        m = {
            "price": 10.2,
            "ma5": 10.3,
            "ma20": 10.0,
            "ma60": 9.5,
            "bias20": 2.0,
            "vol_ratio": 1.35,
            "dif": 0.15,
            "dea": 0.10,
            "hist": 0.10,
            "hist_expanding": True,
            "macd_recent_cross": True,
            "rsi14": 39.0,
            "kdj_k": 38.0,
            "kdj_d": 35.0,
            "kdj_j_rising": True,
            "boll_lower": 9.6,
            "boll_mid": 10.1,
            "prev20_high": 10.25,
            "vol_20d_pct": 22.0,
            "lot_cost": 1025.0,
            "pct_day": 1.2,
            "pct_5d": 4.2,
            "chanlun_signal": "二买",
            "bull_votes": 5,
            "hard_veto": False,
        }
        for pid in ids:
            ok, sc, rsn = strategy_lab.evaluate_preset(pid, m, budget_cap=3000.0)
            self.assertTrue(ok, f"preset {pid} should match fixture")
            self.assertGreater(sc, 0)
            self.assertTrue(rsn)

    def test_run_strategy_funnel_conservation_ai_fallback_and_history(self) -> None:
        up_bars = _make_bars(8.0, 0.004, 120)
        down_bars = _make_bars(20.0, -0.006, 120)
        fake_universe = [
            {"code": "600028", "name": "中国石化", "is_etf": False, "sources": ["核心池", "统一选股池"]},
            {"code": "512890", "name": "红利低波ETF", "is_etf": True, "sources": ["核心池"]},
            {"code": "600519", "name": "贵州茅台", "is_etf": False, "sources": ["核心池"]},
            {"code": "000999", "name": "弱势股", "is_etf": False, "sources": ["热股榜"]},
        ]

        def fake_fetch(_db, code, *_a, **_kw):
            if code == "600519":
                bars = _make_bars(1500.0, 0.001, 120)
                return {"code": code, "name": "贵州茅台", "is_etf": False, "bars": bars}
            if code == "000999":
                return {"code": code, "name": "弱势股", "is_etf": False, "bars": down_bars}
            return {"code": code, "name": code, "is_etf": code.startswith("5"), "bars": up_bars}

        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 3000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 2000 WHERE id = 1")

        with patch.object(strategy_lab, "_collect_universe", return_value=(fake_universe, {"核心池": 3, "热股榜": 1})), \
             patch.object(strategy_lab.market, "fetch_klines", side_effect=fake_fetch), \
             patch.object(strategy_lab.llm, "call_llm", return_value={"ok": False, "error": "余额不足"}):
            res = strategy_lab.run_strategy_funnel(self.ctx, {
                "mode": "multi",
                "scope": "watchlist",
                "preset_ids": ["ma_pullback", "dividend_low_vol"],
                "match_mode": "any",
                "custom_filters": {"affordable_only": True, "exclude_veto": True},
                "use_ai": True,
                "max_results": 10,
            })

        self.assertTrue(res["ok"])
        run = res["run"]
        self.assertEqual(len(run["steps"]), 4)
        for st in run["steps"]:
            self.assertEqual(st["input_count"] - st["dropped_count"], st["remaining_count"])
        self.assertEqual(run["steps"][0]["input_count"], 4)
        self.assertIn("余额不足", run["ai_note"])
        self.assertFalse(run["ai_used"])
        self.assertNotIn("600519", [r["code"] for r in run["results"]])
        self.assertEqual(len(strategy_lab.list_funnel_runs(self.db)), 1)
        self.assertTrue(strategy_lab.delete_funnel_run(self.db, run["id"]))
        self.assertEqual(len(strategy_lab.list_funnel_runs(self.db)), 0)

    def test_full_market_transparent_funnel_and_checks(self) -> None:
        fake_snap = {
            "ok": True,
            "meta": {"source": "sse_szse_list+tencent_quote", "finished_at": "2026-12-29 16:15:00", "complete": True},
            "rows": [
                {"code": "600001", "name": "*ST退市样本", "is_etf": False, "price": 3.0, "amount": 9e7, "pe_ttm": -5.0, "suspended": False},
                {"code": "600002", "name": "停牌样本", "is_etf": False, "price": 8.0, "amount": 0.0, "pe_ttm": 12.0, "suspended": True},
                {"code": "600003", "name": "低成交样本", "is_etf": False, "price": 8.0, "amount": 8e6, "pe_ttm": 10.0, "suspended": False},
                {"code": "600519", "name": "高价超预算", "is_etf": False, "price": 1500.0, "amount": 5e9, "pe_ttm": 20.0, "suspended": False},
                {"code": "600028", "name": "中国石化", "is_etf": False, "price": 6.0, "amount": 6e8, "pe_ttm": 11.5, "pb": 0.9, "suspended": False},
                {"code": "601398", "name": "工商银行", "is_etf": False, "price": 8.5, "amount": 9e8, "pe_ttm": None, "pb": 0.7, "suspended": False},
            ],
        }
        up_bars = _make_bars(8.0, 0.004, 120)
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 3000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 2000 WHERE id = 1")

        with patch.object(strategy_lab.market_snapshot, "fetch_market_snapshot", return_value=fake_snap), \
             patch.object(strategy_lab.market, "fetch_klines", side_effect=lambda _db, c, *_a, **_kw: {"code": c, "name": c, "is_etf": False, "bars": up_bars}):
            res = strategy_lab.run_strategy_funnel(self.ctx, {
                "mode": "indicator",
                "scope": "ashare",
                "preset_ids": ["ma_pullback"],
                "custom_filters": {"exclude_st": True, "min_amount_wan": 5000, "affordable_only": True},
                "use_ai": False,
            })

        self.assertTrue(res["ok"])
        run = res["run"]
        self.assertEqual(run["steps"][0]["input_count"], 6)
        self.assertTrue(run["steps"][0]["used_full_market"])
        fb = {x["label"]: x["dropped"] for x in run["steps"][1]["filter_breakdown"]}
        self.assertEqual(fb.get("ST/退市风险股"), 1)
        self.assertEqual(fb.get("停牌/无成交/无价"), 1)
        self.assertEqual(fb.get("成交额不足"), 1)
        self.assertEqual(fb.get("1手超预算"), 1)
        for st in run["steps"]:
            self.assertEqual(st["input_count"] - st["dropped_count"], st["remaining_count"])
        self.assertGreaterEqual(len(run["results"]), 1)
        for item in run["results"]:
            self.assertTrue(item["plain_summary"])
            self.assertTrue(item["risk_tip"])
            self.assertTrue(isinstance(item["checks"], list) and len(item["checks"]) >= 5)
            if item["code"] == "601398":
                pe_chk = next(c for c in item["checks"] if "PE" in c["name"])
                self.assertEqual(pe_chk["status"], "missing")

    def test_run_selection_backtest(self) -> None:
        bars_a = _make_bars(10.0, 0.008, 100)
        bars_b = _make_bars(20.0, -0.003, 100)
        bars_idx = _make_bars(4.0, 0.002, 100)

        def fake_fetch(_db, code, *_a, **_kw):
            if code == "510300":
                return {"code": code, "name": "沪深300ETF", "is_etf": True, "bars": bars_idx}
            if code == "600001":
                return {"code": code, "name": "强势样本", "is_etf": False, "bars": bars_a}
            return {"code": code, "name": "弱势样本", "is_etf": False, "bars": bars_b}

        with patch.object(strategy_lab.market, "fetch_klines", side_effect=fake_fetch):
            bt = strategy_lab.run_selection_backtest(self.ctx, ["600001", "600002"], days=60, initial_cash=10000.0)

        self.assertTrue(bt["ok"])
        self.assertEqual(bt["summary"]["stock_count"], 2)
        self.assertEqual(bt["summary"]["days"], 60)
        self.assertEqual(len(bt["curve"]), 60)
        self.assertIsNotNone(bt["summary"]["excess_return_pct"])
        self.assertEqual(bt["summary"]["win_rate_pct"], 50.0)
        self.assertEqual([s["code"] for s in bt["stocks"]], ["600001", "600002"])

    def test_pipeline_accepts_custom_codes(self) -> None:
        with patch.object(pipeline.threading, "Thread") as m_th:
            m_th.return_value.start = Mock()
            job = pipeline.start_pipeline(self.ctx, {
                "custom_codes": ["600028", "600030", "bad", "600028"],
                "custom_source_label": "指标选股·均线多头",
                "scan_mode": "fast_scan",
            })
        self.assertEqual(job["custom_codes"], ["600028", "600030"])
        self.assertEqual(job["custom_source_label"], "指标选股·均线多头")
        self.assertIn("指定候选 2 只", job["summary"])

    def test_routes_and_frontend_anchors(self) -> None:
        handler_cls = server.make_handler(self.ctx)
        req_get = object.__new__(handler_cls)
        req_get.path = "/api/strategy-lab/presets"
        req_get._send_json = Mock()
        req_get.do_GET()
        payload = req_get._send_json.call_args.args[0]
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["presets"]), 8)
        self.assertIn("universe_stats", payload)

        # 防作用域回归：/api/desk 不应出现 local variable 'auto_watch' 报错
        req_desk = object.__new__(handler_cls)
        req_desk.path = "/api/desk"
        req_desk._send_json = Mock()
        req_desk.do_GET()
        desk_payload = req_desk._send_json.call_args.args[0]
        self.assertTrue(desk_payload["ok"])
        self.assertIn("watch_auto", desk_payload)

        html = Path("web/index.html").read_text(encoding="utf-8")
        for needle in (
            'data-rtab="indicators"',
            'data-rtab="funnel"',
            'id="rtab-indicators"',
            'id="rtab-funnel"',
            "/strategy_lab.js",
        ):
            self.assertIn(needle, html)
        sl_js = Path("web/strategy_lab.js").read_text(encoding="utf-8")
        for needle in ("strategyBacktestModal", "送入一键投研", "组合回测", "window.strategyLab"):
            self.assertIn(needle, sl_js)


if __name__ == "__main__":
    unittest.main()
