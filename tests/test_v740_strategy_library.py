# -*- coding: utf-8 -*-
from __future__ import annotations

"""策略库（25 套经典策略 + 组合器 + A 股回测 + 透明扫描）专项测试（全离线）。"""

from datetime import date, timedelta
import json
import math
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request

from backend import strategy_indicators as ind, strategy_library as sl
from backend.db import Database
from backend.server import create_server

ROOT = Path(__file__).resolve().parent.parent


def _make_bars(n: int = 160, pattern: str = "wave") -> list[dict]:
    bars = []
    d = date(2026, 1, 2)
    price = 10.0
    for i in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        if pattern == "up":
            step = 0.008 + 0.004 * math.sin(i * 0.25)
        elif pattern == "down":
            step = -0.007 + 0.004 * math.cos(i * 0.25)
        else:
            step = 0.025 * math.sin(i * 0.22) + 0.003
        o = price
        c = max(1.0, o * (1.0 + step))
        h = max(o, c) * 1.012
        l = min(o, c) * 0.988
        vol = 10000.0 + (6000.0 if abs(step) > 0.015 else 0.0) + (i % 7) * 500.0
        bars.append(
            {
                "time": d.isoformat(),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": vol,
            }
        )
        price = c
        d += timedelta(days=1)
    return bars


class TestV740StrategyLibrary(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "strat_test.db")
        self.wave_bars = _make_bars(180, "wave")
        self.up_bars = _make_bars(180, "up")
        self.down_bars = _make_bars(180, "down")

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_all_35_strategies_registered_and_run_cleanly(self) -> None:
        cat = sl.get_public_catalog(self.db)
        self.assertTrue(cat["ok"])
        self.assertEqual(len(cat["categories"]), 7)
        self.assertEqual(cat["total_builtin"], 48)
        self.assertEqual(len(sl.STRATEGY_LIST), 48)
        ashare_cnt = sum(1 for x in cat["strategies"] if x["category"] == "ashare")
        etf_cnt = sum(1 for x in cat["strategies"] if x["category"] == "etf")
        t0_cnt = sum(1 for x in cat["strategies"] if x["category"] == "intraday_t")
        instock_cnt = sum(1 for x in cat["strategies"] if x["id"].startswith("instock_"))
        self.assertEqual(ashare_cnt, 13)
        self.assertEqual(etf_cnt, 5)
        self.assertEqual(t0_cnt, 4)
        self.assertEqual(instock_cnt, 9)

        seen: set[str] = set()
        for spec in cat["strategies"]:
            sid = spec["id"]
            self.assertNotIn(sid, seen)
            seen.add(sid)
            for k in ("name", "category", "category_label", "asset_scope", "source_ref", "summary", "formula", "buy_rule", "sell_rule", "best_for", "risk_note", "params"):
                self.assertIn(k, spec)
            for bars in (self.wave_bars, self.up_bars, self.down_bars):
                ev = sl.evaluate_strategy(bars, sid, {})
                self.assertEqual(len(ev["actions"]), len(bars))
                self.assertEqual(len(ev["reasons"]), len(bars))
                self.assertTrue(set(ev["actions"]).issubset({-1, 0, 1}))
                bt = sl.run_backtest_on_bars(bars, ev, is_etf=(spec["asset_scope"] == "etf"), period="1d")
                self.assertTrue(bt["ok"])
                self.assertIn("sharpe_ratio", bt["metrics"])
                self.assertIn("sortino_ratio", bt["metrics"])
                self.assertEqual(len(bt["equity_curve"]), len(bars))

    def test_indicator_math_invariants(self) -> None:
        _, _, h, l, c, v = ind.extract_ohlcv(self.wave_bars)
        n = len(c)
        self.assertEqual(len(ind.sma(c, 20)), n)
        self.assertIsNone(ind.sma(c, 20)[18])
        self.assertIsNotNone(ind.sma(c, 20)[19])
        rv = [x for x in ind.rsi(c, 14) if x is not None]
        self.assertTrue(all(0.0 <= x <= 100.0 for x in rv))
        mv = [x for x in ind.mfi(h, l, c, v, 14) if x is not None]
        self.assertTrue(all(0.0 <= x <= 100.0 for x in mv))
        cm = [x for x in ind.cmf(h, l, c, v, 20) if x is not None]
        self.assertTrue(all(-1.01 <= x <= 1.01 for x in cm))
        wr = [x for x in ind.williams_r(h, l, c, 14) if x is not None]
        self.assertTrue(all(-100.0 <= x <= 0.0 for x in wr))
        slopes, r2s = ind.ols_slope_r2(c, 20)
        self.assertEqual(len(slopes), n)
        valid_r2 = [x for x in r2s if x is not None]
        self.assertTrue(valid_r2 and all(0.0 <= x <= 1.0 for x in valid_r2))
        betas, zs, mods = ind.rsrs_series(h, l, 18, 60)
        self.assertEqual(len(betas), n)
        self.assertTrue(any(x is not None for x in mods))
        hvs = [x for x in ind.historical_volatility(c, 20) if x is not None]
        self.assertTrue(hvs and all(x >= 0.0 for x in hvs))

    def test_composite_modes_and_persistence(self) -> None:
        fake_bars = self.wave_bars[:20]
        # 构造可控子策略返回
        def _fake_eval(_bars, sid, _params=None):
            acts = [0] * 20
            if sid == "ma_cross":
                acts[5], acts[10], acts[15] = 1, 1, -1
            elif sid == "macd_cross":
                acts[5], acts[12], acts[15] = 1, -1, 0
            elif sid == "rsi_reversion":
                acts[5], acts[10], acts[15] = 1, 1, -1
            return {"strategy_id": sid, "strategy_name": sid, "actions": acts, "reasons": [f"r_{sid}"] * 20, "latest_metrics": {}}

        with mock.patch.object(sl, "evaluate_strategy", side_effect=_fake_eval):
            r_and = sl.evaluate_composite(fake_bars, {"name": "t_and", "mode": "AND", "strategy_ids": ["ma_cross", "macd_cross", "rsi_reversion"]})
            self.assertEqual(r_and["actions"][5], 1)   # 全票买
            self.assertEqual(r_and["actions"][10], 0)  # 未全票
            self.assertEqual(r_and["actions"][12], -1) # 任一卖

            r_or = sl.evaluate_composite(fake_bars, {"name": "t_or", "mode": "OR", "strategy_ids": ["ma_cross", "macd_cross", "rsi_reversion"]})
            self.assertEqual(r_or["actions"][10], 1)   # 任一买
            self.assertEqual(r_or["actions"][15], -1)  # 2/3 卖

            r_maj = sl.evaluate_composite(fake_bars, {"name": "t_maj", "mode": "MAJORITY", "strategy_ids": ["ma_cross", "macd_cross", "rsi_reversion"]})
            self.assertEqual(r_maj["actions"][5], 1)   # 三票齐买进入多头共振
            self.assertEqual(r_maj["actions"][10], 0)  # 已处于多头共振状态不重复触发
            self.assertEqual(r_maj["actions"][12], 0)  # 1/3 卖不够过半
            self.assertEqual(r_maj["actions"][15], -1) # 3/3 转空过半卖出

            r_split = sl.evaluate_composite(fake_bars, {"name": "t_sp", "mode": "SPLIT", "buy_strategy_id": "ma_cross", "sell_strategy_id": "macd_cross"})
            self.assertEqual(r_split["actions"][10], 1)
            self.assertEqual(r_split["actions"][12], -1)
            self.assertEqual(r_split["actions"][15], 0)  # macd_cross 在 15 没卖

        # 验证错峰触发时的状态型共振（真实策略极少在同一根 K 线同时金叉）
        def _staggered_eval(_bars, sid, _params=None):
            acts = [0] * 20
            if sid == "ma_cross":
                acts[3], acts[12] = 1, -1
            elif sid == "macd_cross":
                acts[6], acts[14] = 1, -1
            elif sid == "rsi_reversion":
                acts[8], acts[15] = 1, -1
            return {"strategy_id": sid, "strategy_name": sid, "actions": acts, "reasons": [f"r_{sid}"] * 20, "latest_metrics": {}}

        with mock.patch.object(sl, "evaluate_strategy", side_effect=_staggered_eval):
            r_and_st = sl.evaluate_composite(fake_bars, {"name": "s_and", "mode": "AND", "strategy_ids": ["ma_cross", "macd_cross"]})
            self.assertEqual(r_and_st["actions"][3], 0)   # 仅 ma_cross 转多
            self.assertEqual(r_and_st["actions"][6], 1)   # macd_cross 跟进，双多共振
            self.assertEqual(r_and_st["actions"][12], -1) # ma_cross 率先转空

            r_maj_st = sl.evaluate_composite(fake_bars, {"name": "s_maj", "mode": "MAJORITY", "strategy_ids": ["ma_cross", "macd_cross", "rsi_reversion"]})
            self.assertEqual(r_maj_st["actions"][3], 0)   # 1/3 多
            self.assertEqual(r_maj_st["actions"][6], 1)   # 2/3 多，过半共振买
            self.assertEqual(r_maj_st["actions"][8], 0)   # 3/3 多，不重复触发
            self.assertEqual(r_maj_st["actions"][12], 0)  # 1/3 空
            self.assertEqual(r_maj_st["actions"][14], -1) # 2/3 空，过半共振卖

        saved = sl.save_custom_composite(self.db, {"name": "双趋势确认", "mode": "AND", "strategy_ids": ["ma_cross", "macd_cross"]})
        self.assertTrue(saved["ok"])
        cid = saved["item"]["id"]
        self.assertEqual(len(sl.list_custom_composites(self.db)), 1)
        deleted = sl.delete_custom_composite(self.db, cid)
        self.assertTrue(deleted["ok"])
        self.assertEqual(len(sl.list_custom_composites(self.db)), 0)

    def test_backtest_next_open_t1_limit_board_and_fees(self) -> None:
        bars = [
            {"time": "2026-01-05", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 1000},
            {"time": "2026-01-06", "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "volume": 500},  # 一字涨停 10%
            {"time": "2026-01-07", "open": 11.2, "high": 11.5, "low": 11.0, "close": 11.4, "volume": 1200},
            {"time": "2026-01-08", "open": 11.5, "high": 12.0, "low": 11.4, "close": 11.9, "volume": 1300},
            {"time": "2026-01-09", "open": 12.0, "high": 12.2, "low": 11.8, "close": 12.0, "volume": 1100},
        ]
        # 1) 在第 0 根信号买 -> 次日第 1 根一字涨停买不进
        ev_lim = {"strategy_id": "t", "strategy_name": "t", "actions": [1, 0, 0, -1, 0], "reasons": ["b", "", "", "s", ""], "latest_metrics": {}}
        bt_lim = sl.run_backtest_on_bars(bars, ev_lim, execution_timing="next_open", check_limit_board=True)
        self.assertEqual(bt_lim["metrics"]["trade_count"], 0)
        self.assertEqual(len(bt_lim["trades"]), 0)

        # 2) 在第 1 根信号买 -> 第 2 根开盘 11.2 买入；第 3 根信号卖 -> 第 4 根开盘 12.0 卖出（扣佣金+印花税）
        ev_ok = {"strategy_id": "t", "strategy_name": "t", "actions": [0, 1, 0, -1, 0], "reasons": ["", "b", "", "s", ""], "latest_metrics": {}}
        bt_ok = sl.run_backtest_on_bars(bars, ev_ok, execution_timing="next_open", t_plus_1=True, check_limit_board=True)
        self.assertEqual(bt_ok["metrics"]["trade_count"], 1)
        tr = bt_ok["trades"][0]
        self.assertEqual(tr["entry_time"], "2026-01-07")
        self.assertEqual(tr["entry_price"], 11.2)
        self.assertEqual(tr["exit_time"], "2026-01-09")
        self.assertEqual(tr["exit_price"], 12.0)
        # 无手续费毛利为 (12-11.2)*shares，扣手续费与印花税后必小于毛利
        gross = (12.0 - 11.2) * tr["shares"]
        self.assertLess(tr["pnl_yuan"], gross)
        self.assertGreater(tr["pnl_yuan"], 0)

    def test_preset_composites_registered_and_run_cleanly(self) -> None:
        cat = sl.get_public_catalog(self.db)
        self.assertEqual(cat["total_preset"], 12)
        presets = cat["preset_composites"]
        self.assertEqual(len(presets), 12)
        seen: set[str] = set()
        for p in presets:
            pid = p["id"]
            self.assertNotIn(pid, seen)
            seen.add(pid)
            self.assertTrue(p["is_preset"])
            for k in ("name", "mode", "asset_scope", "summary", "best_for", "risk_note", "source_ref", "strategy_ids"):
                self.assertTrue(p.get(k), f"{pid} missing {k}")
            for sid in p["strategy_ids"]:
                self.assertIn(sid, sl.STRATEGY_MAP)
            if p["mode"] == "SPLIT":
                self.assertIn(p["buy_strategy_id"], sl.STRATEGY_MAP)
                self.assertIn(p["sell_strategy_id"], sl.STRATEGY_MAP)
            for bars in (self.wave_bars, self.up_bars, self.down_bars):
                ev = sl.evaluate_composite(bars, p)
                self.assertEqual(len(ev["actions"]), len(bars))
                self.assertTrue(set(ev["actions"]).issubset({-1, 0, 1}))
                bt = sl.run_backtest_on_bars(bars, ev, is_etf=(p["asset_scope"] == "etf"), period="1d")
                self.assertTrue(bt["ok"])
                self.assertIn("total_return_pct", bt["metrics"])

    def test_intraday_t0_strategies_and_t1_vs_t0_semantics(self) -> None:
        bars_15m = []
        d = date(2026, 12, 1)
        slots = [
            "09:45", "10:00", "10:15", "10:30", "10:45", "11:00", "11:15", "11:30",
            "13:15", "13:30", "13:45", "14:00", "14:15", "14:30", "14:45", "15:00",
        ]
        for day_i in range(10):
            while d.weekday() >= 5:
                d += timedelta(days=1)
            base = 20.0 + day_i * 0.05
            day_wave = [0.20, 0.32, 0.10, -0.15, -0.45, -0.75, -0.90, -0.55, -0.10, 0.25, 0.48, 0.35, 0.05, -0.35, 0.10, 0.22]
            for j, hm in enumerate(slots):
                wave = day_wave[j]
                c = round(base + wave, 2)
                o = round(base + (day_wave[j - 1] if j > 0 else wave - 0.05), 2)
                h = round(max(o, c) + 0.06, 2)
                l = round(min(o, c) - 0.06, 2)
                bars_15m.append({"time": f"{d.isoformat()} {hm}", "open": o, "high": h, "low": l, "close": c, "volume": 12000.0})
            d += timedelta(days=1)

        for sid in ("t0_vwap_reversion", "t0_orb_box", "t0_boll_rsi_scalp", "t0_atr_grid"):
            ev = sl.evaluate_strategy(bars_15m, sid, {})
            bt = sl.run_backtest_on_bars(bars_15m, ev, period="15m", execution_timing="close", t_plus_1=False)
            self.assertTrue(bt["ok"])
            self.assertGreaterEqual(bt["metrics"]["trade_count"], 1, f"{sid} produced 0 trades on oscillating 15m bars")

        for pid in ("preset_t0_vwap_boll_majority", "preset_t0_orb_vwap_split"):
            ev = sl.evaluate_composite(bars_15m, sl.PRESET_COMPOSITE_MAP[pid])
            bt = sl.run_backtest_on_bars(bars_15m, ev, period="15m", execution_timing="close", t_plus_1=False)
            self.assertTrue(bt["ok"])
            self.assertGreaterEqual(bt["metrics"]["trade_count"], 1, f"{pid} produced 0 trades on oscillating 15m bars")

        # 严格校验当日 T+1 拦截 vs T+0 放行
        one_day = bars_15m[:6]
        acts = [1, 0, 0, -1, 0, 0]
        ev_one = {"strategy_id": "t", "strategy_name": "t", "actions": acts, "reasons": ["b", "", "", "s", "", ""], "latest_metrics": {}}
        bt_t1 = sl.run_backtest_on_bars(one_day, ev_one, period="15m", execution_timing="close", t_plus_1=True)
        bt_t0 = sl.run_backtest_on_bars(one_day, ev_one, period="15m", execution_timing="close", t_plus_1=False)
        self.assertEqual(bt_t1["metrics"]["trade_count"], 0)
        self.assertEqual(bt_t0["metrics"]["trade_count"], 1)

    def test_instock_9_strategies_behavior(self) -> None:
        # 1) 放量上涨 + 放量跌停
        bars_vs = []
        p = 10.0
        for i in range(28):
            o = p
            c = p * 1.002
            vol = 100000.0
            amt = c * vol * 100.0
            if i == 12:
                c = p * 1.05
                vol = 350000.0
                amt = 4e8
            elif i == 22:
                c = p * 0.90
                vol = 450000.0
                amt = 4e8
            bars_vs.append({"time": f"2026-06-{i + 1:02d}", "open": round(o, 2), "high": round(max(o, c) * 1.005, 2), "low": round(min(o, c) * 0.995, 2), "close": round(c, 2), "volume": vol, "amount": amt})
            p = c
        ev_vs = sl.evaluate_strategy(bars_vs, "instock_vol_surge", {})
        self.assertEqual(ev_vs["actions"][12], 1)
        ev_cl = sl.evaluate_strategy(bars_vs, "instock_climax_limitdown", {})
        self.assertEqual(ev_cl["actions"][22], 1)

        # 2) 停机坪：T-3 涨停创 15 日新高，后 3 日高位窄幅整固
        bars_pa = []
        p = 10.0
        for i in range(25):
            if i == 18:
                o, c = p, round(p * 1.10, 2)
            elif i in (19, 20, 21):
                o, c = round(p * 1.008, 2), round(p * 1.012, 2)
            else:
                o, c = round(p, 2), round(p * 1.002, 2)
            bars_pa.append({"time": f"2026-07-{i + 1:02d}", "open": o, "high": max(o, c) * 1.003, "low": min(o, c) * 0.997, "close": c, "volume": 100000.0})
            p = c
        ev_pa = sl.evaluate_strategy(bars_pa, "instock_parking_apron", {})
        self.assertEqual(ev_pa["actions"][21], 1)

        # 3) MA30 阶梯持续上涨 + 无大幅回撤慢牛
        bars_bull = []
        p = 10.0
        for i in range(90):
            o = p
            c = p * 1.006
            bars_bull.append({"time": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}", "open": round(o, 2), "high": round(c * 1.004, 2), "low": round(o * 0.996, 2), "close": round(c, 2), "volume": 120000.0})
            p = c
        ev_ki = sl.evaluate_strategy(bars_bull, "instock_keep_increasing", {})
        self.assertIn(1, ev_ki["actions"])
        ev_ld = sl.evaluate_strategy(bars_bull, "instock_low_drawdown_rise", {})
        self.assertIn(1, ev_ld["actions"])

        # 4) 所有 9 套 InStock 策略在 320 根模拟 K 线下均可无异常运行
        long_bars = _make_bars(320, "wave")
        for sid in (
            "instock_vol_surge", "instock_climax_limitdown", "instock_low_atr",
            "instock_backtrace_ma250", "instock_platform_breakout", "instock_parking_apron",
            "instock_high_tight_flag", "instock_keep_increasing", "instock_low_drawdown_rise",
        ):
            ev = sl.evaluate_strategy(long_bars, sid, {})
            bt = sl.run_backtest_on_bars(long_bars, ev, period="1d")
            self.assertTrue(bt["ok"], f"{sid} failed")

    def test_compare_scan_and_http_endpoints(self) -> None:
        fake_kd = {"code": "300059", "name": "东方财富", "is_etf": False, "bars": self.wave_bars, "source": "mock"}
        fake_snap = {
            "ok": True,
            "rows": [
                {"code": "300059", "name": "东方财富", "price": 18.0, "volume": 100000, "amount": 5e8, "suspended": False},
                {"code": "600519", "name": "贵州茅台", "price": 1500.0, "volume": 50000, "amount": 8e8, "suspended": False},
                {"code": "000002", "name": "ST测试", "price": 5.0, "volume": 1000, "amount": 1e6, "suspended": False},
            ],
        }
        def _fake_snap(_db, scope="ashare", force_refresh=False):
            if scope == "etf":
                return {
                    "ok": True,
                    "rows": [
                        {"code": "510300", "name": "沪深300ETF", "price": 4.0, "volume": 200000, "amount": 6e8, "suspended": False},
                        {"code": "512480", "name": "半导体ETF", "price": 0.9, "volume": 300000, "amount": 4e8, "suspended": False},
                    ],
                }
            return fake_snap

        with mock.patch.object(sl, "fetch_klines", return_value=fake_kd), \
             mock.patch("backend.market_snapshot.fetch_market_snapshot", side_effect=_fake_snap):
            cmp_res = sl.compare_strategies_for_symbol(self.db, "300059", period="1d")
            self.assertTrue(cmp_res["ok"])
            self.assertEqual(len(cmp_res["rows"]), 60)
            preset_rows = [x for x in cmp_res["rows"] if x["category"] == "preset"]
            self.assertEqual(len(preset_rows), 12)
            # 确认降序排列
            rets = [x["total_return_pct"] for x in cmp_res["rows"]]
            self.assertEqual(rets, sorted(rets, reverse=True))

            scan_all = sl.scan_market_with_strategy(self.db, "rsrs_timing", universe="all_ashare", scan_limit=10, lookback_days=20)
            self.assertTrue(scan_all["ok"])
            self.assertEqual(scan_all["funnel"]["market_total"], 3)
            self.assertEqual(scan_all["funnel"]["total_candidates"], 2)  # ST 被过滤
            self.assertEqual(scan_all["funnel"]["valid_bars"], 2)

            scan_both = sl.scan_market_with_strategy(self.db, "ma_cross", universe="all_market", scan_limit=10, lookback_days=20)
            self.assertTrue(scan_both["ok"])
            self.assertEqual(scan_both["funnel"]["market_total"], 5)  # 3 A股 + 2 ETF
            self.assertEqual(scan_both["funnel"]["total_candidates"], 4)  # ST 被过滤，保留 2 A股 + 2 ETF
            self.assertEqual(scan_both["funnel"]["valid_bars"], 4)
            codes_both = {x["code"] for x in scan_both["items"]}
            self.assertEqual(codes_both, {"300059", "600519", "510300", "512480"})

            scan_preset = sl.scan_market_with_strategy(self.db, "preset_trend_momentum_and", universe="custom", custom_codes=["300059"], lookback_days=20)
            self.assertTrue(scan_preset["ok"])
            self.assertEqual(scan_preset["strategy_name"], "趋势动量双确认")
            self.assertEqual(scan_preset["funnel"]["valid_bars"], 1)

            scan_res = sl.scan_market_with_strategy(self.db, "ma_cross", universe="custom", custom_codes=["300059", "600519"], lookback_days=20)
            self.assertTrue(scan_res["ok"])
            self.assertEqual(scan_res["funnel"]["total_candidates"], 2)
            self.assertEqual(scan_res["funnel"]["valid_bars"], 2)

        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/strategies/catalog", timeout=5) as r:
                body = json.loads(r.read().decode("utf-8"))
            self.assertEqual(body["total_builtin"], 48)
            self.assertEqual(body["total_preset"], 12)
            self.assertEqual(len(body["preset_composites"]), 12)

            with mock.patch("backend.server.fetch_intraday", return_value={"code": "300059", "points": []}):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/intraday/300059?lite=1", timeout=5) as r:
                    lite_body = json.loads(r.read().decode("utf-8"))
                self.assertTrue(lite_body["ok"])
                self.assertEqual(lite_body["data"]["code"], "300059")

            req_save = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/strategies/composites",
                data=json.dumps({"name": "HTTP测试组合", "mode": "AND", "strategy_ids": ["ma_cross", "rsi_reversion"]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_save, timeout=5) as r:
                saved = json.loads(r.read().decode("utf-8"))
            self.assertTrue(saved["ok"])
            cid = saved["item"]["id"]

            req_del = urllib.request.Request(f"http://127.0.0.1:{port}/api/strategies/composites/{cid}", method="DELETE")
            with urllib.request.urlopen(req_del, timeout=5) as r:
                deleted = json.loads(r.read().decode("utf-8"))
            self.assertTrue(deleted["ok"])

            with mock.patch.object(sl, "fetch_klines", return_value=fake_kd):
                for sid in ("ma_cross", "preset_pullback_chandelier_split", "preset_trend_momentum_and"):
                    req_bt = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/strategies/backtest",
                        data=json.dumps({"code": "300059", "strategy_id": sid, "period": "1d"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_bt, timeout=5) as r:
                        bt_body = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(bt_body["ok"])
                    self.assertIn("equity_curve", bt_body)
        finally:
            srv.shutdown()
            srv.server_close()

        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        st_js = (ROOT / "web/strategies.js").read_text(encoding="utf-8")
        self.assertIn('data-tab="strategies"', html)
        self.assertIn('id="tab-strategies"', html)
        self.assertIn('/strategies.js', html)
        self.assertIn('id="deskAutoRefresh"', html)
        self.assertIn("sl-catalog-table", st_js)
        self.assertIn('id="slDrawer"', st_js)
        self.assertNotIn("core_etf", st_js)
        self.assertNotIn("hot_stocks", st_js)
        self.assertIn("all_market", st_js)
        self.assertIn("all_ashare", st_js)
        self.assertIn("all_etf", st_js)


if __name__ == "__main__":
    unittest.main()
