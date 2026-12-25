# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v4.0.0 K 线分析工作台专项测试（全离线合成 K 线）。"""

import unittest

from backend import operations
from backend.indicators import compute_indicators, compute_kline_signals


def _make_bars(closes: list[float], *, lows_offset: float = 0.2, highs_offset: float = 0.2, vol: float = 100000.0) -> list[dict]:
    bars = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        opn = prev
        lo = min(opn, c) - lows_offset
        hi = max(opn, c) + highs_offset
        bars.append(
            {
                "time": f"2026-11-{i + 1:02d}" if i < 30 else f"2026-12-{i - 29:02d}",
                "open": round(opn, 3),
                "high": round(hi, 3),
                "low": round(max(0.01, lo), 3),
                "close": round(c, 3),
                "volume": vol,
                "amount": vol * c,
            }
        )
    return bars


class V400KlineStudioTests(unittest.TestCase):
    def test_version_bumped(self) -> None:
        self.assertEqual(operations.VERSION, "4.2.0")

    def test_enhanced_indicators_shapes_and_values(self) -> None:
        closes = [10.0 + i * 0.08 + ((i % 3) - 1) * 0.15 for i in range(45)]
        bars = _make_bars(closes)
        ind = compute_indicators(bars)
        n = len(bars)
        self.assertEqual(len(ind["boll"]["upper"]), n)
        self.assertEqual(len(ind["boll"]["mid"]), n)
        self.assertEqual(len(ind["boll"]["lower"]), n)
        self.assertEqual(len(ind["atr14"]), n)
        self.assertEqual(len(ind["supertrend"]["line"]), n)
        self.assertEqual(len(ind["supertrend"]["dir"]), n)
        self.assertEqual(len(ind["vwap20"]), n)
        self.assertEqual(len(ind["rsi14"]), n)
        self.assertEqual(len(ind["kdj"]["k"]), n)
        self.assertEqual(len(ind["obv"]), n)
        self.assertGreater(ind["boll"]["upper"][-1], ind["boll"]["lower"][-1])
        self.assertIn(ind["supertrend"]["dir"][-1], (-1, 1))
        self.assertTrue(0.0 <= ind["rsi14"][-1] <= 100.0)

    def test_consensus_always_totals_8(self) -> None:
        closes = [10.0 + i * 0.12 for i in range(40)]
        bars = _make_bars(closes)
        ks = compute_kline_signals(bars)
        con = ks["consensus"]
        self.assertEqual(con["total"], 8)
        self.assertEqual(len(con["items"]), 8)
        self.assertEqual(con["bull"] + con["neutral"] + con["bear"], 8)
        self.assertIn(ks["current_state"]["tone"], ("buy", "sell", "warn", "info", "neutral"))

    def test_detects_no_chase_and_sell_signals(self) -> None:
        # 构造平稳震荡后连续暴涨 -> 必须触发 大涨别追
        closes = [10.0 + (i % 2) * 0.05 for i in range(30)] + [10.2, 10.6, 11.2, 11.9, 12.8]
        bars = _make_bars(closes)
        ks = compute_kline_signals(bars)
        labels = [m["label"] for m in ks["state_markers"]]
        self.assertIn("大涨别追", labels)
        self.assertEqual(ks["current_state"]["label"], "大涨别追")

        # 再构造放量暴跌破均线 -> 必须触发 破线卖点
        closes_down = [12.0 + i * 0.05 for i in range(30)] + [13.8, 12.5, 11.2, 10.4]
        bars_down = _make_bars(closes_down, vol=100000.0)
        bars_down[-1]["volume"] = 280000.0
        bars_down[-2]["volume"] = 250000.0
        ks_down = compute_kline_signals(bars_down)
        labels_down = [m["label"] for m in ks_down["state_markers"]]
        self.assertIn("破线卖点", labels_down)

    def test_detects_pullback_buy_signal(self) -> None:
        # 构造稳步上升后回踩 20 日线企稳收阳
        closes = [10.0 + i * 0.08 for i in range(30)]
        bars = _make_bars(closes, lows_offset=0.1, highs_offset=0.1)
        ind_pre = compute_indicators(bars)
        ma20_last = ind_pre["ma20"][-1]
        # 追加一根探 MA20 收阳的回踩 K 线
        bars.append(
            {
                "time": "2026-12-01",
                "open": round(ma20_last * 1.005, 3),
                "high": round(ma20_last * 1.022, 3),
                "low": round(ma20_last * 0.995, 3),
                "close": round(ma20_last * 1.018, 3),
                "volume": 110000.0,
                "amount": 110000.0 * ma20_last,
            }
        )
        ks = compute_kline_signals(bars)
        labels = [m["label"] for m in ks["state_markers"]]
        self.assertTrue("回踩买点" in labels or "翻多买点" in labels or "趋势持股区" == ks["current_state"]["label"])


if __name__ == "__main__":
    unittest.main()
