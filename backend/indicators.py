# -*- coding: utf-8 -*-
from __future__ import annotations

"""常用技术指标计算：MA、量比、BIAS20、MACD(12,26,9)、支撑/压力位。"""

from typing import Any


def _sma(values: list[float], window: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if window <= 0 or len(values) < window:
        return out
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= window:
            running -= values[i - window]
        if i >= window - 1:
            out[i] = round(running / window, 4)
    return out


def _ema(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (span + 1.0)
    out = [values[0]]
    for i in range(1, len(values)):
        out.append(values[i] * k + out[-1] * (1.0 - k))
    return out


def compute_indicators(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """根据 K 线序列计算基础技术指标与关键价位。"""
    n = len(bars)
    if n == 0:
        return {
            "ma5": [],
            "ma10": [],
            "ma20": [],
            "ma60": [],
            "vol_ma5": [],
            "vol_ratio": [],
            "bias20": [],
            "macd": {"dif": [], "dea": [], "hist": []},
            "support20": None,
            "resist20": None,
            "support60": None,
            "resist60": None,
            "pct_5d": 0.0,
        }

    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    vols = [float(b.get("volume") or 0.0) for b in bars]

    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    vol_ma5 = _sma(vols, 5)

    vol_ratio: list[float | None] = [None] * n
    bias20: list[float | None] = [None] * n
    for i in range(n):
        vm = vol_ma5[i]
        if vm and vm > 0:
            vol_ratio[i] = round(vols[i] / vm, 2)
        m20 = ma20[i]
        if m20 and m20 > 0:
            bias20[i] = round((closes[i] - m20) / m20 * 100.0, 2)

    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    dif = [ema12[i] - ema26[i] for i in range(n)]
    dea = _ema(dif, 9)
    hist = [(dif[i] - dea[i]) * 2.0 for i in range(n)]

    # 支撑与压力位取前 N 根（不含当根时便于判断是否刚突破，同时给出含当根的区间）
    prev20_highs = highs[max(0, n - 21) : n - 1] if n > 1 else highs
    prev20_lows = lows[max(0, n - 21) : n - 1] if n > 1 else lows
    prev60_highs = highs[max(0, n - 61) : n - 1] if n > 1 else highs
    prev60_lows = lows[max(0, n - 61) : n - 1] if n > 1 else lows

    pct_5d = 0.0
    if n >= 6 and closes[-6] > 0:
        pct_5d = round((closes[-1] - closes[-6]) / closes[-6] * 100.0, 2)
    elif n >= 2 and closes[0] > 0:
        pct_5d = round((closes[-1] - closes[0]) / closes[0] * 100.0, 2)

    return {
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "vol_ma5": vol_ma5,
        "vol_ratio": vol_ratio,
        "bias20": bias20,
        "macd": {
            "dif": [round(x, 4) for x in dif],
            "dea": [round(x, 4) for x in dea],
            "hist": [round(x, 4) for x in hist],
        },
        "support20": round(min(prev20_lows), 4) if prev20_lows else None,
        "resist20": round(max(prev20_highs), 4) if prev20_highs else None,
        "support60": round(min(prev60_lows), 4) if prev60_lows else None,
        "resist60": round(max(prev60_highs), 4) if prev60_highs else None,
        "pct_5d": pct_5d,
    }
