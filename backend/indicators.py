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

    # ---- v4.0.0 增强指标：BOLL / ATR14 / SuperTrend / VWAP20 / RSI14 / KDJ / OBV ----
    # 1. 布林带 BOLL(20, 2)
    boll_upper: list[float | None] = [None] * n
    boll_mid: list[float | None] = [None] * n
    boll_lower: list[float | None] = [None] * n
    for i in range(19, n):
        win = closes[i - 19 : i + 1]
        mean = sum(win) / 20.0
        var = sum((x - mean) ** 2 for x in win) / 20.0
        std = math.sqrt(var)
        boll_mid[i] = round(mean, 4)
        boll_upper[i] = round(mean + 2.0 * std, 4)
        boll_lower[i] = round(mean - 2.0 * std, 4)

    # 2. 真实波幅 TR & ATR(10 / 14)
    tr = [0.0] * n
    for i in range(n):
        if i == 0:
            tr[i] = max(0.0, highs[i] - lows[i])
        else:
            tr[i] = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )

    def _wilder_atr(period: int) -> list[float | None]:
        out: list[float | None] = [None] * n
        if n < period:
            return out
        avg = sum(tr[:period]) / period
        out[period - 1] = round(avg, 4)
        for i in range(period, n):
            avg = (avg * (period - 1) + tr[i]) / period
            out[i] = round(avg, 4)
        return out

    atr10 = _wilder_atr(10)
    atr14 = _wilder_atr(14)

    # 3. 超级趋势 SuperTrend(10, 2.5)：+1 红线持股 / -1 绿线防守
    st_line: list[float | None] = [None] * n
    st_dir: list[int] = [0] * n
    upper_b = [0.0] * n
    lower_b = [0.0] * n
    mult = 2.5
    for i in range(n):
        a = atr10[i]
        if a is None:
            continue
        hl2 = (highs[i] + lows[i]) / 2.0
        basic_u = hl2 + mult * a
        basic_l = hl2 - mult * a
        if i == 0 or st_dir[i - 1] == 0:
            upper_b[i] = basic_u
            lower_b[i] = basic_l
            st_dir[i] = 1 if closes[i] >= hl2 else -1
        else:
            upper_b[i] = basic_u if (basic_u < upper_b[i - 1] or closes[i - 1] > upper_b[i - 1]) else upper_b[i - 1]
            lower_b[i] = basic_l if (basic_l > lower_b[i - 1] or closes[i - 1] < lower_b[i - 1]) else lower_b[i - 1]
            prev_d = st_dir[i - 1]
            if prev_d == -1 and closes[i] > upper_b[i]:
                st_dir[i] = 1
            elif prev_d == 1 and closes[i] < lower_b[i]:
                st_dir[i] = -1
            else:
                st_dir[i] = prev_d
        st_line[i] = round(lower_b[i] if st_dir[i] == 1 else upper_b[i], 4)

    # 4. 20 周期滚动 VWAP（短期主力成本线）
    vwap20: list[float | None] = [None] * n
    pv = [((highs[i] + lows[i] + closes[i]) / 3.0) * vols[i] for i in range(n)]
    for i in range(n):
        s_idx = max(0, i - 19)
        v_sum = sum(vols[s_idx : i + 1])
        if v_sum > 0:
            vwap20[i] = round(sum(pv[s_idx : i + 1]) / v_sum, 4)

    # 5. RSI(14) Wilder 平滑
    rsi14: list[float | None] = [None] * n
    if n >= 15:
        gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, n)]
        losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, n)]
        avg_g = sum(gains[:14]) / 14.0
        avg_l = sum(losses[:14]) / 14.0
        rs = avg_g / avg_l if avg_l > 1e-12 else 999.0
        rsi14[14] = round(100.0 - 100.0 / (1.0 + rs), 2)
        for i in range(15, n):
            avg_g = (avg_g * 13.0 + gains[i - 1]) / 14.0
            avg_l = (avg_l * 13.0 + losses[i - 1]) / 14.0
            if avg_l <= 1e-12:
                rsi14[i] = 100.0 if avg_g > 0 else 50.0
            else:
                rsi14[i] = round(100.0 - 100.0 / (1.0 + avg_g / avg_l), 2)

    # 6. KDJ(9, 3, 3)
    kdj_k: list[float | None] = [None] * n
    kdj_d: list[float | None] = [None] * n
    kdj_j: list[float | None] = [None] * n
    prev_k = 50.0
    prev_d = 50.0
    for i in range(n):
        s_idx = max(0, i - 8)
        lo_n = min(lows[s_idx : i + 1])
        hi_n = max(highs[s_idx : i + 1])
        rsv = ((closes[i] - lo_n) / (hi_n - lo_n) * 100.0) if (hi_n - lo_n) > 1e-12 else 50.0
        k_val = (2.0 / 3.0) * prev_k + (1.0 / 3.0) * rsv
        d_val = (2.0 / 3.0) * prev_d + (1.0 / 3.0) * k_val
        j_val = 3.0 * k_val - 2.0 * d_val
        prev_k, prev_d = k_val, d_val
        kdj_k[i] = round(k_val, 2)
        kdj_d[i] = round(d_val, 2)
        kdj_j[i] = round(j_val, 2)

    # 7. OBV 能量潮
    obv: list[float] = [0.0] * n
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            obv[i] = obv[i - 1] + vols[i]
        elif closes[i] < closes[i - 1]:
            obv[i] = obv[i - 1] - vols[i]
        else:
            obv[i] = obv[i - 1]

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
        "boll": {"upper": boll_upper, "mid": boll_mid, "lower": boll_lower},
        "atr14": atr14,
        "supertrend": {"line": st_line, "dir": st_dir},
        "vwap20": vwap20,
        "rsi14": rsi14,
        "kdj": {"k": kdj_k, "d": kdj_d, "j": kdj_j},
        "obv": [round(x, 1) for x in obv],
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


def compute_kline_signals(bars: list[dict[str, Any]], ind: dict[str, Any] | None = None) -> dict[str, Any]:
    """生成 v4.0.0 K 线工作台信号：买点/卖点/状态预警标注 + 当前 K 线状态卡 + 8 指标多空共振仪。"""
    n = len(bars or [])
    if n < 5:
        return {
            "current_state": {
                "code": "WAIT",
                "label": "样本不足",
                "tone": "neutral",
                "reason": "K 线根数偏少，暂无法计算完整指标。",
                "action_hint": "建议切换至日 K 或等待更多数据。",
            },
            "state_markers": [],
            "consensus": {"bull": 0, "neutral": 8, "bear": 0, "total": 8, "verdict": "中性观望", "items": []},
        }

    ind = ind or compute_indicators(bars)
    closes = [float(b["close"]) for b in bars]
    opens = [float(b["open"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]

    ma20 = ind.get("ma20") or [None] * n
    bias20 = ind.get("bias20") or [None] * n
    vol_ratio = ind.get("vol_ratio") or [None] * n
    macd = ind.get("macd") or {}
    dif = macd.get("dif") or [0.0] * n
    dea = macd.get("dea") or [0.0] * n
    hist = macd.get("hist") or [0.0] * n
    boll = ind.get("boll") or {}
    b_up = boll.get("upper") or [None] * n
    b_lo = boll.get("lower") or [None] * n
    st = ind.get("supertrend") or {}
    st_dir = st.get("dir") or [0] * n
    vwap20 = ind.get("vwap20") or [None] * n
    rsi14 = ind.get("rsi14") or [None] * n
    kdj = ind.get("kdj") or {}
    k_arr = kdj.get("k") or [None] * n
    d_arr = kdj.get("d") or [None] * n
    j_arr = kdj.get("j") or [None] * n
    obv = ind.get("obv") or [0.0] * n

    state_markers: list[dict[str, Any]] = []
    start_idx = max(20, n - 120)

    for i in range(start_idx, n):
        c = closes[i]
        o = opens[i]
        h = highs[i]
        lo = lows[i]
        prev_c = closes[i - 1]
        day_pct = ((c - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
        m20 = ma20[i]
        m20_prev = ma20[i - 3] if i >= 3 else None
        b20 = bias20[i]
        r = rsi14[i]
        prev_r = rsi14[i - 1] if i > 0 else None
        vr = vol_ratio[i] or 1.0
        up_i = b_up[i]
        d_now = st_dir[i]
        d_prev = st_dir[i - 1] if i > 0 else 0
        t_str = str(bars[i].get("time") or "")

        is_yang = c >= o
        body = abs(c - o)
        upper_shadow = h - max(o, c)

        picked_marker: dict[str, Any] | None = None

        # 卖点与预警优先级：破线卖点 > 止盈卖点 > 顶背离卖 > 大涨别追
        if d_prev == 1 and d_now == -1:
            picked_marker = {
                "kind": "sell",
                "label": "破线卖点",
                "reason": "SuperTrend 由红翻绿，短期趋势转弱，注意控制回撤。",
            }
        elif m20 is not None and prev_c >= (ma20[i - 1] or m20) and c < m20 * 0.99 and vr >= 1.15:
            picked_marker = {
                "kind": "sell",
                "label": "破线卖点",
                "reason": "放量跌破 20 日均线，谨防趋势转空。",
            }
        elif r is not None and r >= 74 and (not is_yang or upper_shadow > body * 1.1) and vr >= 1.1:
            picked_marker = {
                "kind": "sell",
                "label": "止盈卖点",
                "reason": f"RSI 达 {r:.0f} 高位且出现上影/收阴滞涨，适合分批锁利。",
            }
        elif (
            i >= 16
            and h >= max(highs[i - 15 : i])
            and hist[i] > 0
            and hist[i] < hist[i - 1] < hist[i - 2]
            and not is_yang
        ):
            picked_marker = {
                "kind": "sell",
                "label": "顶背离卖",
                "reason": "价格创新高但 MACD 红柱连续缩短并收阴，上涨动能衰竭。",
            }
        elif (
            (b20 is not None and b20 >= 7.5 and is_yang)
            or (day_pct >= 6.5 and r is not None and r >= 72)
            or (up_i is not None and c > up_i and b20 is not None and b20 >= 5.5 and is_yang)
        ):
            picked_marker = {
                "kind": "warn",
                "label": "大涨别追",
                "reason": f"乖离率 {b20 or 0:+.1f}% / 当日 {day_pct:+.1f}%，短线偏热谨防冲高回落。",
            }
        # 买点：翻多买点 > 回踩买点 > 低吸买点
        elif d_prev == -1 and d_now == 1:
            picked_marker = {
                "kind": "buy",
                "label": "翻多买点",
                "reason": "SuperTrend 由绿翻红，趋势信号转强，可结合量能轻仓观察。",
            }
        elif (
            m20 is not None
            and m20_prev is not None
            and m20 >= m20_prev * 0.998
            and c >= m20
            and b20 is not None
            and 0.0 <= b20 <= 3.0
            and lo <= m20 * 1.015
            and is_yang
            and (r is None or r < 66)
        ):
            picked_marker = {
                "kind": "buy",
                "label": "回踩买点",
                "reason": f"均线向上且回踩 20 日线企稳收阳（乖离 {b20:+.1f}%），符合不追高纪律。",
            }
        elif prev_r is not None and prev_r < 32 and is_yang and day_pct >= 0.8:
            picked_marker = {
                "kind": "buy",
                "label": "低吸买点",
                "reason": f"前根 RSI 仅 {prev_r:.0f} 超卖后收阳反抽，属短线左侧企稳信号。",
            }

        if picked_marker is not None:
            state_markers.append(
                {
                    "bar_idx": i,
                    "time": t_str,
                    "price": round(c, 4),
                    "kind": picked_marker["kind"],
                    "label": picked_marker["label"],
                    "reason": picked_marker["reason"],
                }
            )

    # 8 项指标多空共振投票
    last = n - 1
    lc = closes[last]
    lm20 = ma20[last]
    lb20 = bias20[last]
    ldir = st_dir[last]
    l_up, l_lo = b_up[last], b_lo[last]
    l_vwap = vwap20[last]
    l_rsi = rsi14[last]
    lk, ld, lj = k_arr[last], d_arr[last], j_arr[last]
    l_dif, l_dea, l_hist = dif[last], dea[last], hist[last]
    obv_ref = obv[max(0, last - 5)]
    obv_now = obv[last]

    def _vote(key: str, name: str, st_code: str, val_txt: str, tip: str) -> dict[str, str]:
        return {"key": key, "name": name, "state": st_code, "value_text": val_txt, "plain_tip": tip}

    items: list[dict[str, str]] = []
    # 1. MA20
    if lm20 is None:
        items.append(_vote("ma20", "MA20", "neutral", "预热中", "20 周期生命线"))
    elif lc >= lm20 and (lb20 or 0) <= 6.0:
        items.append(_vote("ma20", "MA20", "bull", f"偏离{lb20:+.1f}%", "站稳生命线且未过度偏离"))
    elif lc >= lm20:
        items.append(_vote("ma20", "MA20", "neutral", f"偏高{lb20:+.1f}%", "高于生命线但偏热，忌追高"))
    else:
        items.append(_vote("ma20", "MA20", "bear", f"线下方{lb20:+.1f}%", "跌破 20 日生命线，偏弱防守"))

    # 2. SuperTrend
    if ldir == 1:
        items.append(_vote("supertrend", "趋势线", "bull", "红线看多", "SuperTrend 处于持股区"))
    elif ldir == -1:
        items.append(_vote("supertrend", "趋势线", "bear", "绿线防守", "SuperTrend 处于观望区"))
    else:
        items.append(_vote("supertrend", "趋势线", "neutral", "预热中", "自适应波动趋势线"))

    # 3. MACD
    if l_dif > l_dea and l_hist > 0:
        items.append(_vote("macd", "MACD", "bull", "金叉红柱", "动能偏强，多头占优"))
    elif l_dif < l_dea and l_hist < 0:
        items.append(_vote("macd", "MACD", "bear", "死叉绿柱", "空头动能占优，宜等待"))
    else:
        items.append(_vote("macd", "MACD", "neutral", "震荡转换", "红绿柱收敛，方向待确认"))

    # 4. BOLL
    if l_up is None or l_lo is None:
        items.append(_vote("boll", "BOLL", "neutral", "预热中", "20 周期布林通道"))
    elif lc > l_up:
        items.append(_vote("boll", "BOLL", "bear", "穿出上轨", "短线超买偏热，勿追高"))
    elif lc < l_lo:
        items.append(_vote("boll", "BOLL", "neutral", "触及下轨", "短线超跌，等企稳阳线"))
    else:
        mid_v = (l_up + l_lo) / 2.0
        items.append(_vote("boll", "BOLL", "bull" if lc >= mid_v else "neutral", "通道偏强" if lc >= mid_v else "通道偏弱", "处于布林上下轨之间"))

    # 5. RSI14
    if l_rsi is None:
        items.append(_vote("rsi", "RSI14", "neutral", "预热中", "相对强弱指标"))
    elif l_rsi >= 72:
        items.append(_vote("rsi", "RSI14", "bear", f"{l_rsi:.0f} 超买", "短线情绪过热，谨防回调"))
    elif l_rsi <= 32:
        items.append(_vote("rsi", "RSI14", "neutral", f"{l_rsi:.0f} 超卖", "超跌区间，关注企稳信号"))
    elif l_rsi >= 48:
        items.append(_vote("rsi", "RSI14", "bull", f"{l_rsi:.0f} 偏强", "强弱健康，多头节奏良好"))
    else:
        items.append(_vote("rsi", "RSI14", "bear", f"{l_rsi:.0f} 偏弱", "动能不足 50，反弹谨慎"))

    # 6. KDJ
    if lk is None or ld is None:
        items.append(_vote("kdj", "KDJ", "neutral", "预热中", "随机摆动指标"))
    elif (lj or 50) > 95:
        items.append(_vote("kdj", "KDJ", "bear", f"J={lj:.0f} 高位", "KDJ 高位钝化，勿追高"))
    elif lk > ld:
        items.append(_vote("kdj", "KDJ", "bull", f"K{lk:.0f}>D{ld:.0f}", "KDJ 金叉偏多"))
    else:
        items.append(_vote("kdj", "KDJ", "bear", f"K{lk:.0f}<D{ld:.0f}", "KDJ 死叉偏弱"))

    # 7. VWAP20
    if l_vwap is None:
        items.append(_vote("vwap", "VWAP成本", "neutral", "预热中", "近 20 根成交量加权成本"))
    elif lc >= l_vwap:
        items.append(_vote("vwap", "VWAP成本", "bull", "成本上方", "价格站在短期主力成本线上"))
    else:
        items.append(_vote("vwap", "VWAP成本", "bear", "成本下方", "短期浮亏筹码偏多，上方有压"))

    # 8. OBV
    if obv_now > obv_ref:
        items.append(_vote("obv", "OBV量潮", "bull", "量能向上", "近 5 根资金累积净流入"))
    elif obv_now < obv_ref:
        items.append(_vote("obv", "OBV量潮", "bear", "量能走弱", "近 5 根资金累积净流出"))
    else:
        items.append(_vote("obv", "OBV量潮", "neutral", "量能走平", "能量潮横向震荡"))

    bull_n = sum(1 for x in items if x["state"] == "bull")
    bear_n = sum(1 for x in items if x["state"] == "bear")
    neut_n = len(items) - bull_n - bear_n
    if bull_n >= 6:
        verdict = "偏多共振"
    elif bear_n >= 5:
        verdict = "偏空防守"
    elif bull_n > bear_n:
        verdict = "温和偏强"
    elif bear_n > bull_n:
        verdict = "偏弱谨慎"
    else:
        verdict = "多空分歧"

    # 当前 K 线一句话状态卡（优先使用最近 1 根或最新关键状态）
    last_marker = state_markers[-1] if state_markers and state_markers[-1]["bar_idx"] == last else None
    prev_pct = ((closes[last] - closes[last - 1]) / closes[last - 1] * 100.0) if closes[last - 1] > 0 else 0.0
    if last_marker and last_marker["kind"] == "sell":
        cur_state = {
            "code": "SELL",
            "label": last_marker["label"],
            "tone": "sell",
            "reason": last_marker["reason"],
            "action_hint": "优先保住本金或锁定利润，不抄底扛单。",
        }
    elif last_marker and last_marker["label"] == "大涨别追":
        cur_state = {
            "code": "NO_CHASE",
            "label": "大涨别追",
            "tone": "warn",
            "reason": last_marker["reason"],
            "action_hint": "宁可错过也不追高，耐心等回踩 20 日均线确认。",
        }
    elif last_marker and last_marker["kind"] == "buy":
        cur_state = {
            "code": "BUY",
            "label": last_marker["label"],
            "tone": "buy",
            "reason": last_marker["reason"],
            "action_hint": "仍需核对大盘温度与三关红绿灯，轻仓试错并设好止损。",
        }
    elif (lb20 is not None and lb20 >= 6.5) or (l_rsi is not None and l_rsi >= 72):
        cur_state = {
            "code": "NO_CHASE",
            "label": "偏热防追高",
            "tone": "warn",
            "reason": f"距 20 日均线乖离 {lb20 or 0:+.1f}%，RSI {l_rsi or 0:.0f}。",
            "action_hint": "已有持仓注意分批止盈，空仓先等回踩。",
        }
    elif bull_n >= 5 and lm20 is not None and lc >= lm20:
        cur_state = {
            "code": "HOLD_TREND",
            "label": "趋势持股区",
            "tone": "buy",
            "reason": f"{bull_n}/8 项指标偏多且站稳 20 日线（当日 {prev_pct:+.2f}%）。",
            "action_hint": "顺势轻仓观察，跌破 20 日线或绿线翻空即离场。",
        }
    elif l_rsi is not None and l_rsi <= 35:
        cur_state = {
            "code": "LOW_WAIT",
            "label": "低位待企稳",
            "tone": "info",
            "reason": f"RSI 仅 {l_rsi:.0f} 偏超卖，但尚未出现放量反包确认。",
            "action_hint": "不要急着左手接飞刀，等收阳站稳均线再看。",
        }
    else:
        cur_state = {
            "code": "WAIT",
            "label": "弱势观望",
            "tone": "neutral",
            "reason": f"多 {bull_n} / 空 {bear_n} / 中 {neut_n}，趋势尚未形成清晰共振。",
            "action_hint": "管住手多看少动，重点关注「回踩买点」信号出现。",
        }

    return {
        "current_state": cur_state,
        "state_markers": state_markers[-28:],
        "consensus": {
            "bull": bull_n,
            "neutral": neut_n,
            "bear": bear_n,
            "total": len(items),
            "verdict": verdict,
            "items": items,
        },
    }
