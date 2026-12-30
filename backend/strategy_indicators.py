# -*- coding: utf-8 -*-
from __future__ import annotations

"""策略库纯数学技术指标计算库（纯 Python 3.9 标准库，零外部依赖）。

全部公式基于公开金融技术分析教材独立实现（MIT 许可），无任何第三方代码拷贝。
每个指标返回与输入序列等长的 list[float | None]（暖机期不足部分为 None）。
"""

import math
from typing import Any


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def extract_ohlcv(bars: list[dict[str, Any]]) -> tuple[list[str], list[float], list[float], list[float], list[float], list[float]]:
    times: list[str] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    vols: list[float] = []
    for b in bars:
        times.append(str(b.get("time") or ""))
        o = _safe_float(b.get("open"))
        c = _safe_float(b.get("close"))
        h = _safe_float(b.get("high"), max(o, c))
        l = _safe_float(b.get("low"), min(o, c))
        v = max(0.0, _safe_float(b.get("volume")))
        opens.append(o)
        highs.append(h)
        lows.append(l)
        closes.append(c)
        vols.append(v)
    return times, opens, highs, lows, closes, vols


# ==================== 1. 基础均线与平滑 ====================

def sma(values: list[float], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= p:
            running -= values[i - p]
        if i >= p - 1:
            out[i] = running / p
    return out


def ema(values: list[float], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    k = 2.0 / (p + 1.0)
    seed = sum(values[:p]) / p
    out[p - 1] = seed
    prev = seed
    for i in range(p, n):
        cur = values[i] * k + prev * (1.0 - k)
        out[i] = cur
        prev = cur
    return out


def wma(values: list[float], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    denom = p * (p + 1) / 2.0
    for i in range(p - 1, n):
        s = 0.0
        for j in range(p):
            s += values[i - p + 1 + j] * (j + 1)
        out[i] = s / denom
    return out


def rma(values: list[float], period: int) -> list[float | None]:
    """Wilder 平滑均线（SMMA/RMA）。"""
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    seed = sum(values[:p]) / p
    out[p - 1] = seed
    prev = seed
    for i in range(p, n):
        cur = (prev * (p - 1) + values[i]) / p
        out[i] = cur
        prev = cur
    return out


def moving_std(values: list[float], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    if n < p:
        return out
    for i in range(p - 1, n):
        win = values[i - p + 1 : i + 1]
        m = sum(win) / p
        var = sum((x - m) ** 2 for x in win) / p
        out[i] = math.sqrt(max(0.0, var))
    return out


def _ema_optional(values: list[float | None], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    valid_vals: list[float] = []
    valid_idxs: list[int] = []
    for i, v in enumerate(values):
        if v is not None:
            valid_vals.append(float(v))
            valid_idxs.append(i)
    if len(valid_vals) < p:
        return out
    sub = ema(valid_vals, p)
    for idx, sv in zip(valid_idxs, sub):
        out[idx] = sv
    return out


def _sma_optional(values: list[float | None], period: int) -> list[float | None]:
    p = max(1, int(period))
    n = len(values)
    out: list[float | None] = [None] * n
    valid_vals: list[float] = []
    valid_idxs: list[int] = []
    for i, v in enumerate(values):
        if v is not None:
            valid_vals.append(float(v))
            valid_idxs.append(i)
    if len(valid_vals) < p:
        return out
    sub = sma(valid_vals, p)
    for idx, sv in zip(valid_idxs, sub):
        out[idx] = sv
    return out


# ==================== 2. 趋势指标 ====================

def macd(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[list[float | None], list[float | None], list[float | None]]:
    n = len(closes)
    e_fast = ema(closes, fast)
    e_slow = ema(closes, slow)
    dif: list[float | None] = [None] * n
    for i in range(n):
        if e_fast[i] is not None and e_slow[i] is not None:
            dif[i] = e_fast[i] - e_slow[i]
    dea = _ema_optional(dif, signal)
    hist: list[float | None] = [None] * n
    for i in range(n):
        if dif[i] is not None and dea[i] is not None:
            hist[i] = (dif[i] - dea[i]) * 2.0
    return dif, dea, hist


def true_range(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    n = len(closes)
    if n == 0:
        return []
    tr = [max(0.0, highs[0] - lows[0])]
    for i in range(1, n):
        tr.append(
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        )
    return tr


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float | None]:
    return rma(true_range(highs, lows, closes), period)


def supertrend(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 10,
    mult: float = 3.0,
) -> tuple[list[float | None], list[int]]:
    """返回 (super_trend_line, direction)，direction: 1=多头, -1=空头, 0=暖机期。"""
    n = len(closes)
    atr_vals = atr(highs, lows, closes, period)
    line: list[float | None] = [None] * n
    direction: list[int] = [0] * n
    upper_final = 0.0
    lower_final = 0.0
    prev_dir = 0
    started = False
    for i in range(n):
        av = atr_vals[i]
        if av is None:
            continue
        hl2 = (highs[i] + lows[i]) / 2.0
        bu = hl2 + mult * av
        bl = hl2 - mult * av
        if not started:
            upper_final = bu
            lower_final = bl
            cur_dir = 1 if closes[i] >= hl2 else -1
            started = True
        else:
            prev_c = closes[i - 1]
            upper_final = bu if (bu < upper_final or prev_c > upper_final) else upper_final
            lower_final = bl if (bl > lower_final or prev_c < lower_final) else lower_final
            if prev_dir == 1:
                cur_dir = -1 if closes[i] < lower_final else 1
            else:
                cur_dir = 1 if closes[i] > upper_final else -1
        direction[i] = cur_dir
        line[i] = lower_final if cur_dir == 1 else upper_final
        prev_dir = cur_dir
    return line, direction


def adx(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """返回 (adx, plus_di, minus_di)。"""
    n = len(closes)
    p = max(2, int(period))
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        if up > dn and up > 0:
            plus_dm[i] = up
        if dn > up and dn > 0:
            minus_dm[i] = dn
    tr = true_range(highs, lows, closes)
    sm_tr = rma(tr, p)
    sm_p = rma(plus_dm, p)
    sm_m = rma(minus_dm, p)
    plus_di: list[float | None] = [None] * n
    minus_di: list[float | None] = [None] * n
    dx: list[float | None] = [None] * n
    for i in range(n):
        if sm_tr[i] is None or sm_p[i] is None or sm_m[i] is None:
            continue
        if sm_tr[i] <= 0:
            plus_di[i] = 0.0
            minus_di[i] = 0.0
            dx[i] = 0.0
        else:
            pdi = 100.0 * sm_p[i] / sm_tr[i]
            mdi = 100.0 * sm_m[i] / sm_tr[i]
            plus_di[i] = pdi
            minus_di[i] = mdi
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0
    adx_line = _sma_optional(dx, p)
    return adx_line, plus_di, minus_di


def aroon(highs: list[float], lows: list[float], period: int = 25) -> tuple[list[float | None], list[float | None]]:
    p = max(2, int(period))
    n = len(highs)
    up_out: list[float | None] = [None] * n
    dn_out: list[float | None] = [None] * n
    if n < p:
        return up_out, dn_out
    for i in range(p - 1, n):
        hi_win = highs[i - p + 1 : i + 1]
        lo_win = lows[i - p + 1 : i + 1]
        hi_val = max(hi_win)
        lo_val = min(lo_win)
        hi_idx = max(j for j, v in enumerate(hi_win) if v == hi_val)
        lo_idx = max(j for j, v in enumerate(lo_win) if v == lo_val)
        bars_since_hi = (p - 1) - hi_idx
        bars_since_lo = (p - 1) - lo_idx
        up_out[i] = (p - bars_since_hi) / p * 100.0
        dn_out[i] = (p - bars_since_lo) / p * 100.0
    return up_out, dn_out


def ichimoku(
    highs: list[float],
    lows: list[float],
    tenkan: int = 9,
    kijun: int = 26,
    senkou_b: int = 52,
) -> tuple[list[float | None], list[float | None], list[float | None], list[float | None]]:
    """无未来函数版一目均衡表：返回 (conversion, base, span_a, span_b)，云带对齐当前 K 线。"""
    n = len(highs)

    def _mid(p: int) -> list[float | None]:
        out: list[float | None] = [None] * n
        p = max(1, int(p))
        for i in range(p - 1, n):
            out[i] = (max(highs[i - p + 1 : i + 1]) + min(lows[i - p + 1 : i + 1])) / 2.0
        return out

    conv = _mid(tenkan)
    base = _mid(kijun)
    raw_b = _mid(senkou_b)
    span_a: list[float | None] = [None] * n
    span_b: list[float | None] = [None] * n
    shift = max(1, int(kijun))
    for i in range(shift, n):
        pi = i - shift
        if conv[pi] is not None and base[pi] is not None:
            span_a[i] = (conv[pi] + base[pi]) / 2.0
        if raw_b[pi] is not None:
            span_b[i] = raw_b[pi]
    return conv, base, span_a, span_b


# ==================== 3. 动量震荡指标 ====================

def rsi(closes: list[float], period: int = 14) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= p:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains[i] = diff
        elif diff < 0:
            losses[i] = -diff
    avg_g = rma(gains[1:], p)
    avg_l = rma(losses[1:], p)
    for i in range(len(avg_g)):
        ag = avg_g[i]
        al = avg_l[i]
        if ag is None or al is None:
            continue
        if al == 0:
            out[i + 1] = 100.0
        else:
            rs = ag / al
            out[i + 1] = 100.0 - 100.0 / (1.0 + rs)
    return out


def kdj(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    n_period: int = 9,
    m1: int = 3,
    m2: int = 3,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    length = len(closes)
    p = max(2, int(n_period))
    k_out: list[float | None] = [None] * length
    d_out: list[float | None] = [None] * length
    j_out: list[float | None] = [None] * length
    if length < p:
        return k_out, d_out, j_out
    k_prev = 50.0
    d_prev = 50.0
    a1 = 1.0 / max(1, int(m1))
    a2 = 1.0 / max(1, int(m2))
    for i in range(p - 1, length):
        hh = max(highs[i - p + 1 : i + 1])
        ll = min(lows[i - p + 1 : i + 1])
        rsv = (closes[i] - ll) / (hh - ll) * 100.0 if hh > ll else 50.0
        k_val = (1.0 - a1) * k_prev + a1 * rsv
        d_val = (1.0 - a2) * d_prev + a2 * k_val
        j_val = 3.0 * k_val - 2.0 * d_val
        k_out[i] = k_val
        d_out[i] = d_val
        j_out[i] = j_val
        k_prev = k_val
        d_prev = d_val
    return k_out, d_out, j_out


def cci(highs: list[float], lows: list[float], closes: list[float], period: int = 20) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    tp = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(n)]
    tp_sma = sma(tp, p)
    for i in range(p - 1, n):
        m = tp_sma[i]
        if m is None:
            continue
        md = sum(abs(tp[j] - m) for j in range(i - p + 1, i + 1)) / p
        out[i] = (tp[i] - m) / (0.015 * md) if md > 0 else 0.0
    return out


def williams_r(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    for i in range(p - 1, n):
        hh = max(highs[i - p + 1 : i + 1])
        ll = min(lows[i - p + 1 : i + 1])
        out[i] = (hh - closes[i]) / (hh - ll) * -100.0 if hh > ll else -50.0
    return out


def stoch_rsi(
    closes: list[float],
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> tuple[list[float | None], list[float | None]]:
    n = len(closes)
    r = rsi(closes, rsi_period)
    sp = max(2, int(stoch_period))
    raw_k: list[float | None] = [None] * n
    for i in range(n):
        if i < sp - 1:
            continue
        win = [r[j] for j in range(i - sp + 1, i + 1) if r[j] is not None]
        if len(win) < sp:
            continue
        lo = min(win)
        hi = max(win)
        raw_k[i] = (r[i] - lo) / (hi - lo) * 100.0 if hi > lo else 50.0
    k_line = _sma_optional(raw_k, k_smooth)
    d_line = _sma_optional(k_line, d_smooth)
    return k_line, d_line


def td_sequential(closes: list[float]) -> tuple[list[int], list[int]]:
    """神奇九转（TD Setup）：返回 (buy_setup_count, sell_setup_count)。"""
    n = len(closes)
    buy_cnt = [0] * n
    sell_cnt = [0] * n
    for i in range(4, n):
        if closes[i] < closes[i - 4]:
            buy_cnt[i] = buy_cnt[i - 1] + 1
            sell_cnt[i] = 0
        elif closes[i] > closes[i - 4]:
            sell_cnt[i] = sell_cnt[i - 1] + 1
            buy_cnt[i] = 0
        else:
            buy_cnt[i] = 0
            sell_cnt[i] = 0
    return buy_cnt, sell_cnt


# ==================== 4. 波动与通道指标 ====================

def bollinger_bands(
    closes: list[float],
    period: int = 20,
    mult: float = 2.0,
) -> tuple[list[float | None], list[float | None], list[float | None], list[float | None], list[float | None]]:
    """返回 (upper, mid, lower, bandwidth_pct, percent_b)。"""
    n = len(closes)
    mid = sma(closes, period)
    std = moving_std(closes, period)
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    bw: list[float | None] = [None] * n
    pct_b: list[float | None] = [None] * n
    for i in range(n):
        if mid[i] is None or std[i] is None:
            continue
        u = mid[i] + mult * std[i]
        l = mid[i] - mult * std[i]
        upper[i] = u
        lower[i] = l
        bw[i] = (u - l) / mid[i] * 100.0 if mid[i] > 0 else 0.0
        pct_b[i] = (closes[i] - l) / (u - l) if u > l else 0.5
    return upper, mid, lower, bw, pct_b


def donchian_channel(
    highs: list[float],
    lows: list[float],
    entry_period: int = 20,
    exit_period: int = 10,
) -> tuple[list[float | None], list[float | None]]:
    """防未来函数版唐奇安通道：返回 (前 entry_period 日最高价, 前 exit_period 日最低价)。"""
    n = len(highs)
    ep = max(2, int(entry_period))
    xp = max(2, int(exit_period))
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    for i in range(ep, n):
        upper[i] = max(highs[i - ep : i])
    for i in range(xp, n):
        lower[i] = min(lows[i - xp : i])
    return upper, lower


def keltner_channel(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    ema_period: int = 20,
    atr_period: int = 14,
    mult: float = 2.0,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    n = len(closes)
    mid = ema(closes, ema_period)
    av = atr(highs, lows, closes, atr_period)
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    for i in range(n):
        if mid[i] is not None and av[i] is not None:
            upper[i] = mid[i] + mult * av[i]
            lower[i] = mid[i] - mult * av[i]
    return upper, mid, lower


def chandelier_exit(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 22,
    mult: float = 3.0,
) -> tuple[list[float | None], list[float | None]]:
    """吊灯止损线：返回 (long_stop, short_stop)。"""
    n = len(closes)
    p = max(2, int(period))
    av = atr(highs, lows, closes, p)
    long_stop: list[float | None] = [None] * n
    short_stop: list[float | None] = [None] * n
    for i in range(p - 1, n):
        if av[i] is None:
            continue
        hh = max(highs[i - p + 1 : i + 1])
        ll = min(lows[i - p + 1 : i + 1])
        long_stop[i] = hh - mult * av[i]
        short_stop[i] = ll + mult * av[i]
    return long_stop, short_stop


# ==================== 5. 量价与资金指标 ====================

def obv(closes: list[float], vols: list[float]) -> list[float]:
    n = len(closes)
    if n == 0:
        return []
    out = [0.0]
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            out.append(out[-1] + vols[i])
        elif closes[i] < closes[i - 1]:
            out.append(out[-1] - vols[i])
        else:
            out.append(out[-1])
    return out


def rolling_vwap(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    vols: list[float],
    period: int = 20,
) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    tp = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(n)]
    for i in range(p - 1, n):
        v_sum = sum(vols[i - p + 1 : i + 1])
        if v_sum > 0:
            pv = sum(tp[j] * vols[j] for j in range(i - p + 1, i + 1))
            out[i] = pv / v_sum
    return out


def mfi(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    vols: list[float],
    period: int = 14,
) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= p:
        return out
    tp = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(n)]
    mf = [tp[i] * vols[i] for i in range(n)]
    pos = [0.0] * n
    neg = [0.0] * n
    for i in range(1, n):
        if tp[i] > tp[i - 1]:
            pos[i] = mf[i]
        elif tp[i] < tp[i - 1]:
            neg[i] = mf[i]
    for i in range(p, n):
        ps = sum(pos[i - p + 1 : i + 1])
        ns = sum(neg[i - p + 1 : i + 1])
        if ns == 0:
            out[i] = 100.0 if ps > 0 else 50.0
        else:
            ratio = ps / ns
            out[i] = 100.0 - 100.0 / (1.0 + ratio)
    return out


def cmf(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    vols: list[float],
    period: int = 20,
) -> list[float | None]:
    p = max(2, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    mfv = [0.0] * n
    for i in range(n):
        rng = highs[i] - lows[i]
        if rng > 0:
            mfm = ((closes[i] - lows[i]) - (highs[i] - closes[i])) / rng
            mfv[i] = mfm * vols[i]
    for i in range(p - 1, n):
        vs = sum(vols[i - p + 1 : i + 1])
        out[i] = sum(mfv[i - p + 1 : i + 1]) / vs if vs > 0 else 0.0
    return out


# ==================== 6. A 股 / ETF 专属统计指标 ====================

def ols_slope_r2(values: list[float], period: int = 20) -> tuple[list[float | None], list[float | None]]:
    """对 log(price) 做滚动 OLS 线性回归，返回 (年化近似斜率, 决定系数 R²)。"""
    p = max(5, int(period))
    n = len(values)
    slopes: list[float | None] = [None] * n
    r2s: list[float | None] = [None] * n
    if n < p:
        return slopes, r2s
    xs = [float(j) for j in range(p)]
    x_mean = (p - 1) / 2.0
    sxx = sum((x - x_mean) ** 2 for x in xs)
    for i in range(p - 1, n):
        win = values[i - p + 1 : i + 1]
        if any(v <= 0 for v in win):
            continue
        ys = [math.log(v) for v in win]
        y_mean = sum(ys) / p
        sxy = sum((xs[j] - x_mean) * (ys[j] - y_mean) for j in range(p))
        syy = sum((ys[j] - y_mean) ** 2 for j in range(p))
        slope = sxy / sxx if sxx > 0 else 0.0
        r2 = (sxy * sxy) / (sxx * syy) if (sxx > 0 and syy > 1e-18) else 0.0
        # 转为近似年化斜率百分比
        slopes[i] = (math.exp(slope * 250.0) - 1.0) * 100.0
        r2s[i] = max(0.0, min(1.0, r2))
    return slopes, r2s


def rsrs_series(
    highs: list[float],
    lows: list[float],
    reg_n: int = 18,
    z_window: int = 120,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """阻力支撑相对强度（RSRS）：High 对 Low 回归斜率 β、标准化 Z 值与 R² 修正右偏分。"""
    p = max(5, int(reg_n))
    zw = max(20, int(z_window))
    n = len(highs)
    betas: list[float | None] = [None] * n
    r2s: list[float | None] = [None] * n
    zscores: list[float | None] = [None] * n
    mod_scores: list[float | None] = [None] * n
    if n < p:
        return betas, zscores, mod_scores

    for i in range(p - 1, n):
        hs = highs[i - p + 1 : i + 1]
        ls = lows[i - p + 1 : i + 1]
        lx = sum(ls) / p
        hy = sum(hs) / p
        sxx = sum((ls[j] - lx) ** 2 for j in range(p))
        sxy = sum((ls[j] - lx) * (hs[j] - hy) for j in range(p))
        syy = sum((hs[j] - hy) ** 2 for j in range(p))
        if sxx <= 1e-12:
            continue
        b = sxy / sxx
        r2 = (sxy * sxy) / (sxx * syy) if syy > 1e-12 else 0.0
        betas[i] = b
        r2s[i] = max(0.0, min(1.0, r2))

    for i in range(n):
        if betas[i] is None:
            continue
        start = max(0, i - zw + 1)
        hist = [betas[j] for j in range(start, i + 1) if betas[j] is not None]
        if len(hist) < min(20, zw):
            continue
        mean_b = sum(hist) / len(hist)
        var_b = sum((x - mean_b) ** 2 for x in hist) / len(hist)
        std_b = math.sqrt(var_b)
        if std_b <= 1e-9:
            z = 0.0
        else:
            z = (betas[i] - mean_b) / std_b
        zscores[i] = z
        mod_scores[i] = z * (r2s[i] or 0.0)
    return betas, zscores, mod_scores


def historical_volatility(closes: list[float], period: int = 20) -> list[float | None]:
    """滚动对数收益率年化历史波动率（%）。"""
    p = max(5, int(period))
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= p:
        return out
    rets: list[float | None] = [None] * n
    for i in range(1, n):
        if closes[i] > 0 and closes[i - 1] > 0:
            rets[i] = math.log(closes[i] / closes[i - 1])
    for i in range(p, n):
        win = [rets[j] for j in range(i - p + 1, i + 1) if rets[j] is not None]
        if len(win) < p:
            continue
        m = sum(win) / p
        var = sum((x - m) ** 2 for x in win) / p
        out[i] = math.sqrt(max(0.0, var)) * math.sqrt(252.0) * 100.0
    return out
