# -*- coding: utf-8 -*-
from __future__ import annotations

"""常用技术指标计算：MA、量比、BIAS20、MACD(12,26,9)、支撑/压力位。"""

import math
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


def calc_quality_momentum(closes: list[float], window: int = 20) -> dict[str, Any]:
    """计算质量动量 = 对数价格年化回归斜率 × 平滑度 R²。

    暴涨暴跌的妖股 R² 低，稳步缓涨的优质 ETF/蓝筹 R² 高，得分更稳健。
    """
    valid = [float(c) for c in closes if c is not None and float(c) > 0]
    if len(valid) < max(8, window // 2):
        return {
            "score": 0.0,
            "annualized_slope": 0.0,
            "r2": 0.0,
            "ret_window_pct": 0.0,
            "smooth_label": "数据不足",
        }
    seg = valid[-window:] if len(valid) >= window else valid
    m = len(seg)
    xs = list(range(m))
    ys = [math.log(p) for p in seg]
    x_mean = sum(xs) / m
    y_mean = sum(ys) / m
    sxx = sum((x - x_mean) ** 2 for x in xs)
    if sxx <= 1e-12:
        return {"score": 0.0, "annualized_slope": 0.0, "r2": 0.0, "ret_window_pct": 0.0, "smooth_label": "横盘震荡"}
    sxy = sum((xs[i] - x_mean) * (ys[i] - y_mean) for i in range(m))
    slope = sxy / sxx
    intercept = y_mean - slope * x_mean
    ss_tot = sum((y - y_mean) ** 2 for y in ys)
    ss_res = sum((ys[i] - (slope * xs[i] + intercept)) ** 2 for i in range(m))
    r2 = 0.0 if ss_tot <= 1e-12 else max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
    annualized_slope = (math.exp(slope * 250.0) - 1.0) * 100.0
    # 限制极值避免个别跳涨拉爆分数
    annualized_slope = max(-150.0, min(250.0, annualized_slope))
    score = round(annualized_slope * r2, 2)
    ret_pct = round((seg[-1] - seg[0]) / seg[0] * 100.0, 2)
    if score > 15 and r2 >= 0.55:
        smooth_label = "稳步上行（高质量）"
    elif score > 0 and r2 >= 0.30:
        smooth_label = "温和偏多"
    elif score < -10 and r2 >= 0.45:
        smooth_label = "持续走弱"
    else:
        smooth_label = "震荡拉锯"
    return {
        "score": score,
        "annualized_slope": round(annualized_slope, 2),
        "r2": round(r2, 3),
        "ret_window_pct": ret_pct,
        "smooth_label": smooth_label,
    }


def detect_vcp_contraction(bars: list[dict[str, Any]], ind: dict[str, Any] | None = None) -> dict[str, Any]:
    """简化版 VCP（波动收缩形态）识别：右侧趋势 + 振幅收窄 + 成交量萎缩 + 未追高。"""
    n = len(bars)
    if n < 25:
        return {"is_vcp": False, "label": "数据不足", "detail": "K线不足25根", "amp_ratio": 1.0, "vol_ratio_3_20": 1.0}
    ind_d = ind or compute_indicators(bars)
    close = float(bars[-1]["close"])
    ma20 = ind_d["ma20"][-1] if ind_d.get("ma20") else None
    ma20_prev = ind_d["ma20"][-6] if (ind_d.get("ma20") and n >= 6) else None
    pct_5d = float(ind_d.get("pct_5d") or 0.0)

    def _avg_amp(sub: list[dict[str, Any]]) -> float:
        vals = []
        for b in sub:
            lo = float(b["low"])
            if lo > 0:
                vals.append((float(b["high"]) - lo) / lo)
        return sum(vals) / len(vals) if vals else 0.0

    amp_recent = _avg_amp(bars[-5:])
    amp_prev = _avg_amp(bars[-10:-5])
    amp_ratio = round(amp_recent / amp_prev, 2) if amp_prev > 1e-6 else 1.0

    vols = [float(b.get("volume") or 0.0) for b in bars]
    vol_3 = sum(vols[-3:]) / 3.0
    vol_20 = sum(vols[-20:]) / 20.0
    vol_ratio_3_20 = round(vol_3 / vol_20, 2) if vol_20 > 1e-6 else 1.0

    trend_ok = ma20 is not None and close >= ma20 * 0.99 and (ma20_prev is None or ma20 >= ma20_prev * 0.992)
    amp_ok = amp_ratio <= 0.88
    vol_ok = vol_ratio_3_20 <= 0.88
    not_chase = pct_5d <= 4.5
    is_vcp = bool(trend_ok and amp_ok and vol_ok and not_chase)

    if is_vcp:
        return {
            "is_vcp": True,
            "label": "🎯 缩量企稳（VCP）",
            "detail": f"站在20日线上方，近5日振幅收窄至前期的 {int(amp_ratio * 100)}%，成交量缩至20日均量的 {int(vol_ratio_3_20 * 100)}%，抛压轻且不追高。",
            "amp_ratio": amp_ratio,
            "vol_ratio_3_20": vol_ratio_3_20,
        }
    return {
        "is_vcp": False,
        "label": "常规波动",
        "detail": f"振幅比 {amp_ratio:.2f} / 3日量比 {vol_ratio_3_20:.2f}",
        "amp_ratio": amp_ratio,
        "vol_ratio_3_20": vol_ratio_3_20,
    }


def detect_sequoia_signals(bars: list[dict[str, Any]], ind: dict[str, Any] | None = None) -> dict[str, Any]:
    """吸收 Sequoia-X（sngyai/Sequoia-X）稳健形态因子（严格保留不追高防诱多过滤）：
      1. ma_volume：近 3 日内 MA5 上穿 MA20 且当日放量（>20日均量 1.35 倍）且不追高（BIAS20 ≤ 5.5%）
      2. turtle_yang：收盘突破前 20 日最高价 + 真涨阳线防诱多（close>open 且 close>prev_close）+ 流动性过滤
      3. ret_60d_pct：60 日区间涨幅，供候选池横向计算欧奈尔 RPS 百分位（0~100）
    """
    n = len(bars)
    if n < 22:
        return {"ma_volume": False, "turtle_yang": False, "ret_60d_pct": 0.0, "tags": []}

    ind_d = ind or compute_indicators(bars)
    ma5 = ind_d.get("ma5") or []
    ma20 = ind_d.get("ma20") or []
    bias20_list = ind_d.get("bias20") or []

    last = bars[-1]
    prev = bars[-2]
    close = float(last["close"])
    opn = float(last["open"])
    prev_close = float(prev["close"])
    amt = float(last.get("amount") or (close * float(last.get("volume") or 0.0)))
    b20 = float(bias20_list[-1] or 0.0) if bias20_list else 0.0

    vols = [float(b.get("volume") or 0.0) for b in bars]
    vol_ma20 = sum(vols[-20:]) / 20.0 if len(vols) >= 20 else 0.0
    vol_surge = vol_ma20 > 0 and vols[-1] > vol_ma20 * 1.35
    if (ind or {}).get("intraday_volume"):
        vol_surge=False  # 依赖全天成交，盘中不确认

    # 1. 近 3 个交易日内出现 MA5 金叉 MA20 + 温和放量 + 不追高
    ma_cross = False
    for idx in range(max(1, n - 3), n):
        if idx < len(ma5) and idx < len(ma20):
            if ma5[idx - 1] is not None and ma20[idx - 1] is not None and ma5[idx] is not None and ma20[idx] is not None:
                if float(ma5[idx - 1]) <= float(ma20[idx - 1]) and float(ma5[idx]) > float(ma20[idx]):
                    ma_cross = True
                    break
    ma_volume = bool(ma_cross and vol_surge and b20 <= 5.5)

    # 2. 海龟 20 日突破 + 阳线防诱多 + 成交额 ≥ 5000 万 + BIAS20 ≤ 6%
    prev20_high = max(float(b["high"]) for b in bars[max(0, n - 21) : n - 1])
    is_yang = close > opn and close > prev_close
    liquid = amt >= 50_000_000.0
    turtle_yang = bool(close > prev20_high and is_yang and liquid and b20 <= 6.0)

    # 3. 60 日涨幅（H33：不足 61 根 K 线时返回 None，严禁用短窗口冒充 60 日强度参与横向排名）
    if n >= 61:
        base_close = float(bars[-61]["close"])
        ret_60d: float | None = round((close - base_close) / base_close * 100.0, 2) if base_close > 0 else None
        ret_window_days = 60
    else:
        ret_60d = None
        ret_window_days = max(0, n - 1)

    tags: list[str] = []
    if ma_volume:
        tags.append("均线放量")
    if turtle_yang:
        tags.append("海龟阳线")
    return {
        "ma_volume": ma_volume,
        "turtle_yang": turtle_yang,
        "ret_60d_pct": ret_60d,
        "ret_window_days": ret_window_days,
        "tags": tags,
    }
