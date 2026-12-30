# -*- coding: utf-8 -*-
from __future__ import annotations

"""透明白盒策略库引擎（纯 Python 3.9 标准库）。

架构参考 cinar/indicator 的清晰分类、策略组合器（AND/OR/MAJORITY/SPLIT）与严谨回测框架，
全部指标与策略公式均按公开金融教材原创编写（MIT 许可，无任何 AGPL 代码拷贝）。

包含：
- 5 大类、25 套全透明可调参经典策略（trend / momentum / volatility / volume / ashare）
- 自由组合器（AND / OR / MAJORITY / SPLIT）及 SQLite 自定义组合持久化
- A 股本土化回测引擎（支持 next_open/close、T+1、一字涨跌停过滤、双边佣金+印花税、Sharpe/Sortino）
- 单股全策略横向 PK 与透明漏斗选股扫描器
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
from typing import Any, Callable
import uuid

from . import strategy_indicators as ind
from .config import DEFAULT_WATCHLIST, is_etf_code, normalize_code
from .db import Database
from .market import fetch_klines

COMPOSITES_STATE_KEY = "strategy_library:custom_composites"

CATEGORIES: list[dict[str, str]] = [
    {"key": "ashare", "label": "A股特有"},
    {"key": "etf", "label": "A股ETF特有"},
    {"key": "intraday_t", "label": "日内做T"},
    {"key": "trend", "label": "趋势跟踪"},
    {"key": "momentum", "label": "动量震荡"},
    {"key": "volatility", "label": "波动与通道"},
    {"key": "volume", "label": "量价与资金"},
]

VALID_PERIODS: tuple[str, ...] = ("1d", "1w", "60m", "30m", "15m", "5m")

CAT_LABEL_MAP = {c["key"]: c["label"] for c in CATEGORIES}

StrategyFn = Callable[[list[dict[str, Any]], dict[str, Any]], dict[str, Any]]


def _p_num(params: dict[str, Any], key: str, default: float, *, as_int: bool = False, lo: float | None = None, hi: float | None = None):
    raw = params.get(key, default)
    try:
        val = float(raw)
        if not math.isfinite(val):
            val = float(default)
    except (TypeError, ValueError):
        val = float(default)
    if lo is not None:
        val = max(lo, val)
    if hi is not None:
        val = min(hi, val)
    return int(round(val)) if as_int else val


def _blank(n: int) -> tuple[list[int], list[str]]:
    return [0] * n, [""] * n


def _last_valid(vals: list[Any], ndigits: int = 2) -> Any:
    for v in reversed(vals):
        if v is None:
            continue
        if isinstance(v, (int, bool)):
            return v
        try:
            f = float(v)
            if math.isfinite(f):
                return round(f, ndigits)
        except (TypeError, ValueError):
            return v
    return None


def _pack(actions: list[int], reasons: list[str], metrics: dict[str, Any]) -> dict[str, Any]:
    return {"actions": actions, "reasons": reasons, "latest_metrics": metrics}


def _ma_series(closes: list[float], period: int, ma_type: str) -> list[float | None]:
    t = str(ma_type or "SMA").upper()
    if t == "EMA":
        return ind.ema(closes, period)
    if t == "WMA":
        return ind.wma(closes, period)
    return ind.sma(closes, period)


# ==================== 25 套内置策略评估函数 ====================

def _s_ma_cross(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    fast_n = _p_num(p, "fast", 5, as_int=True, lo=2, hi=60)
    slow_n = _p_num(p, "slow", 20, as_int=True, lo=fast_n + 1, hi=250)
    mt = str(p.get("ma_type") or "SMA").upper()
    f = _ma_series(c, fast_n, mt)
    s = _ma_series(c, slow_n, mt)
    a, r = _blank(n)
    for i in range(1, n):
        if f[i] is None or s[i] is None or f[i - 1] is None or s[i - 1] is None:
            continue
        if f[i - 1] <= s[i - 1] and f[i] > s[i]:
            a[i], r[i] = 1, f"{mt}{fast_n}({f[i]:.2f})上穿{mt}{slow_n}({s[i]:.2f})金叉"
        elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
            a[i], r[i] = -1, f"{mt}{fast_n}({f[i]:.2f})下穿{mt}{slow_n}({s[i]:.2f})死叉"
    return _pack(a, r, {f"{mt}{fast_n}": _last_valid(f), f"{mt}{slow_n}": _last_valid(s)})


def _s_ma_triple(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    n1 = _p_num(p, "short", 5, as_int=True, lo=2, hi=30)
    n2 = _p_num(p, "mid", 20, as_int=True, lo=n1 + 1, hi=90)
    n3 = _p_num(p, "long", 60, as_int=True, lo=n2 + 1, hi=250)
    m1, m2, m3 = ind.sma(c, n1), ind.sma(c, n2), ind.sma(c, n3)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (m1[i], m2[i], m3[i], m1[i - 1], m2[i - 1], m3[i - 1]):
            continue
        bull_now = m1[i] > m2[i] > m3[i]
        bull_prev = m1[i - 1] > m2[i - 1] > m3[i - 1]
        if bull_now and not bull_prev:
            a[i], r[i] = 1, f"均线多头排列成型 MA{n1}({m1[i]:.2f})>MA{n2}({m2[i]:.2f})>MA{n3}({m3[i]:.2f})"
        elif m1[i - 1] >= m2[i - 1] and m1[i] < m2[i]:
            a[i], r[i] = -1, f"MA{n1}({m1[i]:.2f})跌破MA{n2}({m2[i]:.2f})多头走弱"
    return _pack(a, r, {f"MA{n1}": _last_valid(m1), f"MA{n2}": _last_valid(m2), f"MA{n3}": _last_valid(m3)})


def _s_macd_cross(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    fast = _p_num(p, "fast", 12, as_int=True, lo=3, hi=50)
    slow = _p_num(p, "slow", 26, as_int=True, lo=fast + 1, hi=100)
    sig = _p_num(p, "signal", 9, as_int=True, lo=2, hi=40)
    dif, dea, hist = ind.macd(c, fast, slow, sig)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (dif[i], dea[i], dif[i - 1], dea[i - 1]):
            continue
        if dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]:
            pos = "零轴上" if dif[i] >= 0 else "零轴下"
            a[i], r[i] = 1, f"MACD{pos}金叉 DIF({dif[i]:.3f})>DEA({dea[i]:.3f})"
        elif dif[i - 1] >= dea[i - 1] and dif[i] < dea[i]:
            a[i], r[i] = -1, f"MACD死叉 DIF({dif[i]:.3f})<DEA({dea[i]:.3f})"
    return _pack(a, r, {"DIF": _last_valid(dif, 3), "DEA": _last_valid(dea, 3), "MACD柱": _last_valid(hist, 3)})


def _s_supertrend(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 10, as_int=True, lo=3, hi=50)
    mult = _p_num(p, "mult", 3.0, lo=1.0, hi=6.0)
    line, dirs = ind.supertrend(h, l, c, period, mult)
    a, r = _blank(n)
    for i in range(1, n):
        if dirs[i - 1] == -1 and dirs[i] == 1:
            a[i], r[i] = 1, f"SuperTrend转多 收盘({c[i]:.2f})站上轨({line[i]:.2f})"
        elif dirs[i - 1] == 1 and dirs[i] == -1:
            a[i], r[i] = -1, f"SuperTrend转空 收盘({c[i]:.2f})跌破轨({line[i]:.2f})"
    return _pack(a, r, {"SuperTrend": _last_valid(line), "方向": "多头" if dirs and dirs[-1] == 1 else ("空头" if dirs and dirs[-1] == -1 else "暖机")})


def _s_adx_di(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 14, as_int=True, lo=5, hi=50)
    th = _p_num(p, "threshold", 20.0, lo=10.0, hi=50.0)
    adx_l, pdi, mdi = ind.adx(h, l, c, period)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (adx_l[i], pdi[i], mdi[i], pdi[i - 1], mdi[i - 1]):
            continue
        if pdi[i - 1] <= mdi[i - 1] and pdi[i] > mdi[i] and adx_l[i] >= th:
            a[i], r[i] = 1, f"+DI({pdi[i]:.1f})上穿-DI({mdi[i]:.1f})且ADX({adx_l[i]:.1f})≥{th:.0f}"
        elif pdi[i - 1] >= mdi[i - 1] and pdi[i] < mdi[i]:
            a[i], r[i] = -1, f"-DI({mdi[i]:.1f})反超+DI({pdi[i]:.1f})趋势转弱"
    return _pack(a, r, {"ADX": _last_valid(adx_l, 1), "+DI": _last_valid(pdi, 1), "-DI": _last_valid(mdi, 1)})


def _s_aroon_cross(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, _, _ = ind.extract_ohlcv(bars)
    n = len(h)
    period = _p_num(p, "period", 25, as_int=True, lo=5, hi=60)
    up, dn = ind.aroon(h, l, period)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (up[i], dn[i], up[i - 1], dn[i - 1]):
            continue
        if up[i - 1] <= dn[i - 1] and up[i] > dn[i] and up[i] >= 50:
            a[i], r[i] = 1, f"AroonUp({up[i]:.0f})上穿Down({dn[i]:.0f})新趋势启动"
        elif up[i - 1] >= dn[i - 1] and up[i] < dn[i]:
            a[i], r[i] = -1, f"AroonDown({dn[i]:.0f})上穿Up({up[i]:.0f})走弱"
    return _pack(a, r, {"AroonUp": _last_valid(up, 1), "AroonDown": _last_valid(dn, 1)})


def _s_ichimoku(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    t_n = _p_num(p, "tenkan", 9, as_int=True, lo=4, hi=30)
    k_n = _p_num(p, "kijun", 26, as_int=True, lo=t_n + 1, hi=60)
    sb_n = _p_num(p, "senkou_b", 52, as_int=True, lo=k_n + 1, hi=120)
    conv, base, sa, sb = ind.ichimoku(h, l, t_n, k_n, sb_n)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (conv[i], base[i], sa[i], sb[i], conv[i - 1], base[i - 1]):
            continue
        cloud_top = max(sa[i], sb[i])
        cloud_bot = min(sa[i], sb[i])
        if c[i] > cloud_top and conv[i - 1] <= base[i - 1] and conv[i] > base[i]:
            a[i], r[i] = 1, f"价格({c[i]:.2f})在云顶({cloud_top:.2f})上且转换线上穿基准线"
        elif c[i] < cloud_bot or (conv[i - 1] >= base[i - 1] and conv[i] < base[i]):
            a[i], r[i] = -1, f"跌破云底({cloud_bot:.2f})或转换线下穿基准线"
    return _pack(a, r, {"转换线": _last_valid(conv), "基准线": _last_valid(base), "云A": _last_valid(sa), "云B": _last_valid(sb)})


def _s_rsi_reversion(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 14, as_int=True, lo=3, hi=50)
    os_th = _p_num(p, "oversold", 30.0, lo=10.0, hi=48.0)
    ob_th = _p_num(p, "overbought", 70.0, lo=52.0, hi=90.0)
    rv = ind.rsi(c, period)
    a, r = _blank(n)
    for i in range(1, n):
        if rv[i] is None or rv[i - 1] is None:
            continue
        if rv[i - 1] < os_th <= rv[i]:
            a[i], r[i] = 1, f"RSI{period}({rv[i]:.1f})从超卖区向上拐头(阈值{os_th:.0f})"
        elif rv[i - 1] > ob_th >= rv[i]:
            a[i], r[i] = -1, f"RSI{period}({rv[i]:.1f})从超买区向下回落(阈值{ob_th:.0f})"
    return _pack(a, r, {f"RSI{period}": _last_valid(rv, 1)})


def _s_kdj_cross(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    np_ = _p_num(p, "n", 9, as_int=True, lo=3, hi=30)
    k, d, j = ind.kdj(h, l, c, np_, 3, 3)
    os_th = _p_num(p, "buy_k_max", 35.0, lo=15.0, hi=80.0)
    ob_th = _p_num(p, "sell_k_min", 75.0, lo=40.0, hi=95.0)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (k[i], d[i], k[i - 1], d[i - 1]):
            continue
        if k[i - 1] <= d[i - 1] and k[i] > d[i] and k[i] <= os_th:
            a[i], r[i] = 1, f"KDJ低位金叉 K({k[i]:.1f})>D({d[i]:.1f})"
        elif k[i - 1] >= d[i - 1] and k[i] < d[i] and k[i] >= ob_th:
            a[i], r[i] = -1, f"KDJ高位死叉 K({k[i]:.1f})<D({d[i]:.1f})"
    return _pack(a, r, {"K": _last_valid(k, 1), "D": _last_valid(d, 1), "J": _last_valid(j, 1)})


def _s_cci_channel(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=5, hi=60)
    low_th = _p_num(p, "low_th", -100.0, lo=-250.0, hi=-20.0)
    high_th = _p_num(p, "high_th", 100.0, lo=20.0, hi=250.0)
    cv = ind.cci(h, l, c, period)
    a, r = _blank(n)
    for i in range(1, n):
        if cv[i] is None or cv[i - 1] is None:
            continue
        if cv[i - 1] < low_th <= cv[i]:
            a[i], r[i] = 1, f"CCI({cv[i]:.0f})上穿{low_th:.0f}摆脱超卖"
        elif cv[i - 1] > high_th >= cv[i]:
            a[i], r[i] = -1, f"CCI({cv[i]:.0f})下穿{high_th:.0f}动能衰竭"
    return _pack(a, r, {f"CCI{period}": _last_valid(cv, 1)})


def _s_williams_r(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 14, as_int=True, lo=3, hi=50)
    os_th = _p_num(p, "oversold", -80.0, lo=-98.0, hi=-50.0)
    ob_th = _p_num(p, "overbought", -20.0, lo=-50.0, hi=-2.0)
    wr = ind.williams_r(h, l, c, period)
    a, r = _blank(n)
    for i in range(1, n):
        if wr[i] is None or wr[i - 1] is None:
            continue
        if wr[i - 1] < os_th <= wr[i]:
            a[i], r[i] = 1, f"WR({wr[i]:.1f})上穿{os_th:.0f}超卖回升"
        elif wr[i - 1] > ob_th >= wr[i]:
            a[i], r[i] = -1, f"WR({wr[i]:.1f})跌破{ob_th:.0f}超买回落"
    return _pack(a, r, {f"WR{period}": _last_valid(wr, 1)})


def _s_stoch_rsi(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    rp = _p_num(p, "rsi_period", 14, as_int=True, lo=4, hi=40)
    sp = _p_num(p, "stoch_period", 14, as_int=True, lo=4, hi=40)
    k, d = ind.stoch_rsi(c, rp, sp, 3, 3)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (k[i], d[i], k[i - 1], d[i - 1]):
            continue
        if k[i - 1] <= d[i - 1] and k[i] > d[i] and k[i] < 35:
            a[i], r[i] = 1, f"StochRSI低位金叉 K({k[i]:.1f})>D({d[i]:.1f})"
        elif k[i - 1] >= d[i - 1] and k[i] < d[i] and k[i] > 70:
            a[i], r[i] = -1, f"StochRSI高位死叉 K({k[i]:.1f})<D({d[i]:.1f})"
    return _pack(a, r, {"StochK": _last_valid(k, 1), "StochD": _last_valid(d, 1)})


def _s_td_sequential(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    target = _p_num(p, "count", 9, as_int=True, lo=6, hi=13)
    bc, sc = ind.td_sequential(c)
    a, r = _blank(n)
    for i in range(n):
        if bc[i] == target:
            a[i], r[i] = 1, f"神奇低九完成：连续{target}根收盘低于4日前"
        elif sc[i] == target:
            a[i], r[i] = -1, f"神奇高九完成：连续{target}根收盘高于4日前"
    return _pack(a, r, {"低九计数": bc[-1] if bc else 0, "高九计数": sc[-1] if sc else 0})


def _s_boll_reversion(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=5, hi=60)
    mult = _p_num(p, "mult", 2.0, lo=1.0, hi=3.5)
    u, m, l, bw, pb = ind.bollinger_bands(c, period, mult)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (u[i], m[i], l[i], l[i - 1], u[i - 1]):
            continue
        if c[i - 1] <= l[i - 1] and c[i] > l[i]:
            a[i], r[i] = 1, f"收盘({c[i]:.2f})收回布林下轨({l[i]:.2f})上方"
        elif c[i - 1] >= u[i - 1] and c[i] < u[i]:
            a[i], r[i] = -1, f"收盘({c[i]:.2f})跌回布林上轨({u[i]:.2f})下方"
    return _pack(a, r, {"上轨": _last_valid(u), "中轨": _last_valid(m), "下轨": _last_valid(l), "%B": _last_valid(pb, 2), "带宽%": _last_valid(bw, 2)})


def _s_donchian_turtle(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    entry_n = _p_num(p, "entry", 20, as_int=True, lo=5, hi=100)
    exit_n = _p_num(p, "exit", 10, as_int=True, lo=3, hi=60)
    up, dn = ind.donchian_channel(h, l, entry_n, exit_n)
    a, r = _blank(n)
    for i in range(1, n):
        if up[i] is not None and c[i] > up[i]:
            a[i], r[i] = 1, f"突破前{entry_n}日高点({up[i]:.2f})"
        elif dn[i] is not None and c[i] < dn[i]:
            a[i], r[i] = -1, f"跌破前{exit_n}日低点({dn[i]:.2f})"
    return _pack(a, r, {f"{entry_n}日高": _last_valid(up), f"{exit_n}日低": _last_valid(dn)})


def _s_keltner_breakout(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    en = _p_num(p, "ema_period", 20, as_int=True, lo=5, hi=60)
    an = _p_num(p, "atr_period", 14, as_int=True, lo=5, hi=40)
    mult = _p_num(p, "mult", 1.8, lo=0.8, hi=4.0)
    u, m, lo = ind.keltner_channel(h, l, c, en, an, mult)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (u[i], m[i], u[i - 1], m[i - 1]):
            continue
        if c[i - 1] <= u[i - 1] and c[i] > u[i]:
            a[i], r[i] = 1, f"收盘({c[i]:.2f})突破肯特纳上轨({u[i]:.2f})"
        elif c[i - 1] >= m[i - 1] and c[i] < m[i]:
            a[i], r[i] = -1, f"收盘({c[i]:.2f})跌破肯特纳中轨({m[i]:.2f})"
    return _pack(a, r, {"KC上轨": _last_valid(u), "KC中轨": _last_valid(m), "KC下轨": _last_valid(lo)})


def _s_boll_squeeze(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=8, hi=60)
    bw_th = _p_num(p, "squeeze_pct", 10.0, lo=2.0, hi=30.0)
    u, m, lo, bw, _ = ind.bollinger_bands(c, period, 2.0)
    a, r = _blank(n)
    for i in range(3, n):
        if None in (u[i], m[i], bw[i - 1]):
            continue
        recent_bw = [x for x in bw[max(0, i - 5) : i] if x is not None]
        if recent_bw and min(recent_bw) <= bw_th and c[i - 1] <= u[i - 1] and c[i] > u[i]:
            a[i], r[i] = 1, f"布林缩口(带宽{min(recent_bw):.1f}%≤{bw_th:.0f}%)后放量突破上轨({u[i]:.2f})"
        elif c[i - 1] >= m[i - 1] and c[i] < m[i]:
            a[i], r[i] = -1, f"跌破布林中轨({m[i]:.2f})突破失效"
    return _pack(a, r, {"带宽%": _last_valid(bw, 1), "上轨": _last_valid(u), "中轨": _last_valid(m)})


def _s_chandelier_exit(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 22, as_int=True, lo=5, hi=60)
    mult = _p_num(p, "mult", 3.0, lo=1.5, hi=5.0)
    ls, ss = ind.chandelier_exit(h, l, c, period, mult)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (ls[i], ss[i], ls[i - 1], ss[i - 1]):
            continue
        if c[i - 1] <= ss[i - 1] and c[i] > ss[i]:
            a[i], r[i] = 1, f"收盘({c[i]:.2f})突破吊灯空头线({ss[i]:.2f})转强"
        elif c[i - 1] >= ls[i - 1] and c[i] < ls[i]:
            a[i], r[i] = -1, f"收盘({c[i]:.2f})跌破吊灯止损线({ls[i]:.2f})"
    return _pack(a, r, {"吊灯止损": _last_valid(ls), "吊灯反转": _last_valid(ss)})


def _s_obv_trend(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    ma_n = _p_num(p, "ma_period", 20, as_int=True, lo=5, hi=60)
    ov = ind.obv(c, v)
    ov_ma = ind.sma(ov, ma_n)
    a, r = _blank(n)
    for i in range(1, n):
        if ov_ma[i] is None or ov_ma[i - 1] is None:
            continue
        if ov[i - 1] <= ov_ma[i - 1] and ov[i] > ov_ma[i]:
            a[i], r[i] = 1, f"OBV上穿{ma_n}日均线 资金能量转强"
        elif ov[i - 1] >= ov_ma[i - 1] and ov[i] < ov_ma[i]:
            a[i], r[i] = -1, f"OBV下穿{ma_n}日均线 量能走弱"
    return _pack(a, r, {"OBV": _last_valid(ov, 0), f"OBV_MA{ma_n}": _last_valid(ov_ma, 0)})


def _s_vwap_cross(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=5, hi=60)
    vw = ind.rolling_vwap(h, l, c, v, period)
    a, r = _blank(n)
    for i in range(1, n):
        if vw[i] is None or vw[i - 1] is None:
            continue
        if c[i - 1] <= vw[i - 1] and c[i] > vw[i]:
            a[i], r[i] = 1, f"收盘({c[i]:.2f})站上{period}日VWAP({vw[i]:.2f})"
        elif c[i - 1] >= vw[i - 1] and c[i] < vw[i]:
            a[i], r[i] = -1, f"收盘({c[i]:.2f})跌破{period}日VWAP({vw[i]:.2f})"
    return _pack(a, r, {f"VWAP{period}": _last_valid(vw)})


def _s_mfi_flow(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 14, as_int=True, lo=5, hi=40)
    os_th = _p_num(p, "oversold", 25.0, lo=10.0, hi=45.0)
    ob_th = _p_num(p, "overbought", 80.0, lo=55.0, hi=95.0)
    mv = ind.mfi(h, l, c, v, period)
    a, r = _blank(n)
    for i in range(1, n):
        if mv[i] is None or mv[i - 1] is None:
            continue
        if mv[i - 1] < os_th <= mv[i]:
            a[i], r[i] = 1, f"MFI({mv[i]:.1f})自超卖区回升 资金回流"
        elif mv[i - 1] > ob_th >= mv[i]:
            a[i], r[i] = -1, f"MFI({mv[i]:.1f})自超买区回落 资金派发"
    return _pack(a, r, {f"MFI{period}": _last_valid(mv, 1)})


def _s_cmf_flow(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=5, hi=60)
    th = _p_num(p, "threshold", 0.05, lo=0.0, hi=0.3)
    cv = ind.cmf(h, l, c, v, period)
    a, r = _blank(n)
    for i in range(1, n):
        if cv[i] is None or cv[i - 1] is None:
            continue
        if cv[i - 1] <= th < cv[i]:
            a[i], r[i] = 1, f"CMF({cv[i]:+.3f})突破+{th:.2f} 买盘资金占优"
        elif cv[i - 1] >= -th > cv[i]:
            a[i], r[i] = -1, f"CMF({cv[i]:+.3f})跌破-{th:.2f} 卖压占优"
    return _pack(a, r, {f"CMF{period}": _last_valid(cv, 3)})


def _s_ma_pullback(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    fast_n = _p_num(p, "fast", 20, as_int=True, lo=5, hi=60)
    slow_n = _p_num(p, "slow", 60, as_int=True, lo=fast_n + 5, hi=250)
    vol_ratio_max = _p_num(p, "vol_max", 0.9, lo=0.3, hi=1.5)
    mf = ind.sma(c, fast_n)
    ms = ind.sma(c, slow_n)
    vma5 = ind.sma(v, 5)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (mf[i], ms[i], vma5[i]) or vma5[i] <= 0:
            continue
        vr = v[i] / vma5[i]
        near_ma = (l[i] <= mf[i] * 1.015) and (c[i] >= mf[i] * 0.985)
        if mf[i] > ms[i] and near_ma and vr <= vol_ratio_max and c[i] >= c[i - 1]:
            a[i], r[i] = 1, f"多头缩量回踩MA{fast_n}({mf[i]:.2f}) 量比{vr:.2f}"
        elif c[i - 1] >= mf[i - 1] and c[i] < mf[i] * 0.97:
            a[i], r[i] = -1, f"有效跌破MA{fast_n}支撑({mf[i]:.2f})"
    return _pack(a, r, {f"MA{fast_n}": _last_valid(mf), f"MA{slow_n}": _last_valid(ms)})


def _s_volume_breakout(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    lookback = _p_num(p, "lookback", 20, as_int=True, lo=5, hi=120)
    vr_min = _p_num(p, "vol_mult", 1.5, lo=1.0, hi=5.0)
    vma = ind.sma(v, 5)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    for i in range(lookback, n):
        prev_h = max(h[i - lookback : i])
        if vma[i] is None or vma[i] <= 0:
            continue
        vr = v[i] / vma[i]
        if c[i] > prev_h and vr >= vr_min:
            a[i], r[i] = 1, f"放量(量比{vr:.2f})突破前{lookback}日高点({prev_h:.2f})"
        elif ma10[i] is not None and ma10[i - 1] is not None and c[i - 1] >= ma10[i - 1] and c[i] < ma10[i]:
            a[i], r[i] = -1, f"收盘跌破MA10({ma10[i]:.2f})短线止盈/止损"
    return _pack(a, r, {f"前{lookback}日高": _last_valid([max(h[max(0, n - lookback - 1) : n - 1])] if n > 1 else [None]), "MA10": _last_valid(ma10)})


def _s_chanlun_macd(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    win = _p_num(p, "window", 20, as_int=True, lo=10, hi=60)
    dif, dea, hist = ind.macd(c, 12, 26, 9)
    a, r = _blank(n)
    for i in range(win + 2, n):
        if None in (dif[i], dea[i], hist[i], hist[i - 1]):
            continue
        prev_slice = slice(i - win, i - 3)
        prev_low = min(l[prev_slice])
        prev_hist = min((x for x in hist[prev_slice] if x is not None), default=0.0)
        # 简化透明版底/顶背驰：创区间低点但MACD绿柱明显缩短后拐头
        if l[i] <= prev_low * 1.005 and hist[i] > prev_hist * 0.65 and hist[i] > hist[i - 1] and dif[i] < 0:
            a[i], r[i] = 1, f"疑似底背驰：新低({l[i]:.2f})但MACD柱({hist[i]:.3f})优于前低({prev_hist:.3f})"
        elif dif[i - 1] >= dea[i - 1] and dif[i] < dea[i] and dif[i] > 0:
            a[i], r[i] = -1, f"零轴上方MACD死叉 DIF({dif[i]:.3f})<DEA({dea[i]:.3f})"
    return _pack(a, r, {"DIF": _last_valid(dif, 3), "MACD柱": _last_valid(hist, 3)})


# ==================== A 股特有（新增 5 套） ====================

def _s_rsrs_timing(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, _, _ = ind.extract_ohlcv(bars)
    n = len(h)
    reg_n = _p_num(p, "reg_n", 18, as_int=True, lo=8, hi=40)
    z_win = _p_num(p, "z_window", 100, as_int=True, lo=30, hi=240)
    buy_th = _p_num(p, "buy_th", 0.7, lo=0.2, hi=2.0)
    sell_th = _p_num(p, "sell_th", -0.7, lo=-2.0, hi=-0.2)
    betas, _zs, mod_s = ind.rsrs_series(h, l, reg_n, z_win)
    a, r = _blank(n)
    for i in range(1, n):
        if mod_s[i] is None or mod_s[i - 1] is None:
            continue
        if mod_s[i - 1] < buy_th <= mod_s[i]:
            a[i], r[i] = 1, f"RSRS修正分({mod_s[i]:+.2f})上穿+{buy_th:.2f} 支撑强于阻力"
        elif mod_s[i - 1] > sell_th >= mod_s[i]:
            a[i], r[i] = -1, f"RSRS修正分({mod_s[i]:+.2f})跌破{sell_th:.2f} 阻力压制转强"
    return _pack(a, r, {"RSRS修正分": _last_valid(mod_s, 2), "β斜率": _last_valid(betas, 2)})


def _s_ma_adhesion(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    tight_pct = _p_num(p, "tight_pct", 3.5, lo=1.0, hi=10.0)
    vr_min = _p_num(p, "vol_mult", 1.3, lo=1.0, hi=4.0)
    m5, m10, m20 = ind.sma(c, 5), ind.sma(c, 10), ind.sma(c, 20)
    vma5 = ind.sma(v, 5)
    a, r = _blank(n)
    for i in range(2, n):
        if None in (m5[i], m10[i], m20[i], m5[i - 1], m10[i - 1], m20[i - 1], vma5[i]) or c[i - 1] <= 0 or vma5[i] <= 0:
            continue
        prev_vals = (m5[i - 1], m10[i - 1], m20[i - 1])
        spread = (max(prev_vals) - min(prev_vals)) / c[i - 1] * 100.0
        vr = v[i] / vma5[i]
        if spread <= tight_pct and c[i] > max(m5[i], m10[i], m20[i]) and c[i] > c[i - 1] and vr >= vr_min:
            a[i], r[i] = 1, f"三线粘合(极差{spread:.1f}%≤{tight_pct:.1f}%)放量{vr:.2f}倍向上发散"
        elif c[i] < min(m5[i], m10[i], m20[i]) and m5[i] < m10[i]:
            a[i], r[i] = -1, f"跌破粘合均线簇下沿({min(m5[i], m10[i], m20[i]):.2f})"
    last_sp = None
    if n > 0 and None not in (m5[-1], m10[-1], m20[-1]) and c[-1] > 0:
        last_sp = round((max(m5[-1], m10[-1], m20[-1]) - min(m5[-1], m10[-1], m20[-1])) / c[-1] * 100.0, 2)
    return _pack(a, r, {"均线极差%": last_sp, "MA20": _last_valid(m20)})


def _s_limit_up_pullback(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    lookback = _p_num(p, "lookback", 12, as_int=True, lo=5, hi=30)
    lu_pct = _p_num(p, "limit_pct", 9.5, lo=6.0, hi=19.5)
    vol_shrink = _p_num(p, "vol_shrink", 0.65, lo=0.25, hi=0.95)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    last_lu_idx = -999
    last_lu_vol = 0.0
    last_lu_low = 0.0
    for i in range(1, n):
        prev_c = c[i - 1]
        if prev_c > 0 and (c[i] - prev_c) / prev_c * 100.0 >= lu_pct:
            last_lu_idx = i
            last_lu_vol = max(v[i], 1.0)
            last_lu_low = l[i]
            continue
        bars_ago = i - last_lu_idx
        if 2 <= bars_ago <= lookback and ma10[i] is not None:
            near_sup = (l[i] <= ma10[i] * 1.02) and (c[i] >= last_lu_low * 0.97)
            shrink = v[i] <= last_lu_vol * vol_shrink
            if near_sup and shrink and c[i] >= o[i]:
                a[i], r[i] = 1, f"涨停基因({bars_ago}日前)缩量({v[i]/last_lu_vol*100:.0f}%)回踩MA10({ma10[i]:.2f})企稳"
        if last_lu_idx >= 0 and bars_ago >= 2 and bars_ago <= lookback * 2 and c[i] < last_lu_low * 0.95:
            a[i], r[i] = -1, f"跌破涨停启动K低点({last_lu_low:.2f})龙头结构失效"
    return _pack(a, r, {"MA10": _last_valid(ma10), "距涨停日数": (n - 1 - last_lu_idx) if last_lu_idx >= 0 else None})


def _s_one_yang_three_lines(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    min_body = _p_num(p, "min_body_pct", 3.0, lo=1.5, hi=9.0)
    vr_min = _p_num(p, "vol_mult", 1.3, lo=0.9, hi=4.0)
    m5, m10, m20 = ind.sma(c, 5), ind.sma(c, 10), ind.sma(c, 20)
    vma5 = ind.sma(v, 5)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (m5[i], m10[i], m20[i], vma5[i]) or o[i] <= 0 or vma5[i] <= 0:
            continue
        hi_ma = max(m5[i], m10[i], m20[i])
        lo_ma = min(m5[i], m10[i], m20[i])
        body_pct = (c[i] - o[i]) / o[i] * 100.0
        vr = v[i] / vma5[i]
        if o[i] <= lo_ma * 1.005 and c[i] >= hi_ma * 1.002 and body_pct >= min_body and vr >= vr_min:
            a[i], r[i] = 1, f"出水芙蓉：实体+{body_pct:.1f}%一阳穿MA5/10/20 量比{vr:.2f}"
        elif m10[i - 1] is not None and c[i - 1] >= m10[i - 1] and c[i] < m10[i]:
            a[i], r[i] = -1, f"收盘跌破MA10({m10[i]:.2f})短线转弱"
    return _pack(a, r, {"MA5": _last_valid(m5), "MA10": _last_valid(m10), "MA20": _last_valid(m20)})


def _s_n_pattern_rebound(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    surge_pct = _p_num(p, "surge_pct", 7.0, lo=4.0, hi=15.0)
    pull_max = _p_num(p, "pull_days", 6, as_int=True, lo=2, hi=15)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    anchor_idx = -999
    anchor_high = 0.0
    anchor_low = 0.0
    for i in range(1, n):
        if c[i - 1] > 0 and (c[i] - c[i - 1]) / c[i - 1] * 100.0 >= surge_pct:
            anchor_idx = i
            anchor_high = h[i]
            anchor_low = l[i]
            continue
        gap = i - anchor_idx
        if 2 <= gap <= pull_max:
            had_pull = any(c[j] < anchor_high * 0.99 for j in range(anchor_idx + 1, i))
            no_break = all(l[j] >= anchor_low * 0.98 for j in range(anchor_idx + 1, i + 1))
            if had_pull and no_break and c[i] > anchor_high and c[i] > o[i]:
                a[i], r[i] = 1, f"N字反包二波：突破{gap}日前大阳高点({anchor_high:.2f})"
        if anchor_idx >= 0 and gap > 1 and ma10[i] is not None and c[i] < ma10[i] and c[i - 1] >= (ma10[i - 1] or c[i - 1]):
            a[i], r[i] = -1, f"跌破MA10({ma10[i]:.2f})二波转弱"
    return _pack(a, r, {"MA10": _last_valid(ma10), "锚点高点": round(anchor_high, 2) if anchor_high > 0 else None})


# ==================== A 股 ETF 特有（5 套） ====================

def _s_etf_r2_momentum(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 25, as_int=True, lo=10, hi=60)
    r2_min = _p_num(p, "r2_min", 0.55, lo=0.2, hi=0.95)
    buy_score = _p_num(p, "buy_score", 8.0, lo=0.0, hi=50.0)
    slopes, r2s = ind.ols_slope_r2(c, period)
    scores: list[float | None] = [
        (slopes[i] * r2s[i]) if (slopes[i] is not None and r2s[i] is not None) else None for i in range(n)
    ]
    a, r = _blank(n)
    for i in range(1, n):
        if scores[i] is None or scores[i - 1] is None or r2s[i] is None or r2s[i - 1] is None:
            continue
        bull_now = (scores[i] > buy_score) and (r2s[i] >= r2_min)
        bull_prev = (scores[i - 1] > buy_score) and (r2s[i - 1] >= r2_min)
        if bull_now and not bull_prev:
            a[i], r[i] = 1, f"ETF动量得分({scores[i]:.1f})突破{buy_score:.0f}且拟合R²={r2s[i]:.2f}"
        elif scores[i - 1] >= 0 > scores[i]:
            a[i], r[i] = -1, f"ETF动量得分转负({scores[i]:.1f})趋势走弱"
    return _pack(a, r, {"斜率×R²": _last_valid(scores, 1), "R²": _last_valid(r2s, 2), "年化斜率%": _last_valid(slopes, 1)})


def _s_etf_grid_dynamic(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    mid_n = _p_num(p, "mid_period", 20, as_int=True, lo=10, hi=60)
    step_pct = _p_num(p, "step_pct", 3.5, lo=1.5, hi=10.0)
    ma = ind.sma(c, mid_n)
    a, r = _blank(n)
    for i in range(1, n):
        if ma[i] is None or ma[i] <= 0:
            continue
        dev = (c[i] - ma[i]) / ma[i] * 100.0
        prev_dev = (c[i - 1] - ma[i - 1]) / ma[i - 1] * 100.0 if (ma[i - 1] and ma[i - 1] > 0) else 0.0
        if prev_dev > -step_pct >= dev:
            a[i], r[i] = 1, f"ETF网格低吸：偏离中枢MA{mid_n}达{dev:+.2f}%(≤-{step_pct:.1f}%)"
        elif prev_dev < step_pct <= dev:
            a[i], r[i] = -1, f"ETF网格高抛：偏离中枢MA{mid_n}达{dev:+.2f}%(≥+{step_pct:.1f}%)"
    last_dev = round((c[-1] - ma[-1]) / ma[-1] * 100.0, 2) if (n > 0 and ma[-1] and ma[-1] > 0) else None
    return _pack(a, r, {f"MA{mid_n}": _last_valid(ma, 3), "中枢偏离%": last_dev})


def _s_etf_bias_reversion(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    period = _p_num(p, "period", 20, as_int=True, lo=5, hi=60)
    os_bias = _p_num(p, "oversold_pct", -5.0, lo=-15.0, hi=-1.5)
    ob_bias = _p_num(p, "overbought_pct", 5.0, lo=1.5, hi=15.0)
    ma = ind.sma(c, period)
    bias: list[float | None] = [((c[i] - ma[i]) / ma[i] * 100.0) if (ma[i] and ma[i] > 0) else None for i in range(n)]
    a, r = _blank(n)
    for i in range(1, n):
        if bias[i] is None or bias[i - 1] is None:
            continue
        if bias[i - 1] < os_bias <= bias[i]:
            a[i], r[i] = 1, f"ETF乖离率({bias[i]:+.2f}%)从超跌区({os_bias:.1f}%)拐头修复"
        elif bias[i - 1] > ob_bias >= bias[i]:
            a[i], r[i] = -1, f"ETF乖离率({bias[i]:+.2f}%)自高位({ob_bias:.1f}%)回落"
    return _pack(a, r, {f"BIAS{period}%": _last_valid(bias, 2)})


def _s_etf_rsrs_ma_guard(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    reg_n = _p_num(p, "reg_n", 18, as_int=True, lo=8, hi=40)
    ma_n = _p_num(p, "ma_period", 20, as_int=True, lo=10, hi=60)
    _b, _z, mod_s = ind.rsrs_series(h, l, reg_n, 100)
    ma = ind.sma(c, ma_n)
    a, r = _blank(n)
    for i in range(1, n):
        if None in (mod_s[i], mod_s[i - 1], ma[i], ma[i - 1]):
            continue
        bull_now = (c[i] > ma[i]) and (mod_s[i] > 0.3)
        bull_prev = (c[i - 1] > ma[i - 1]) and (mod_s[i - 1] > 0.3)
        if bull_now and not bull_prev:
            a[i], r[i] = 1, f"双护盾转多：站上MA{ma_n}({ma[i]:.3f})且RSRS({mod_s[i]:+.2f})>0.3"
        elif c[i] < ma[i] and mod_s[i] < -0.3:
            a[i], r[i] = -1, f"双护盾防守：破MA{ma_n}({ma[i]:.3f})且RSRS({mod_s[i]:+.2f})<-0.3"
    return _pack(a, r, {"RSRS分": _last_valid(mod_s, 2), f"MA{ma_n}": _last_valid(ma, 3)})


def _s_etf_low_vol_breakout(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    hv_n = _p_num(p, "hv_period", 20, as_int=True, lo=10, hi=60)
    hv_max = _p_num(p, "hv_max_pct", 22.0, lo=8.0, hi=60.0)
    brk_n = _p_num(p, "breakout_n", 15, as_int=True, lo=5, hi=40)
    hv = ind.historical_volatility(c, hv_n)
    ma20 = ind.sma(c, 20)
    a, r = _blank(n)
    for i in range(max(hv_n, brk_n), n):
        if hv[i] is None:
            continue
        prev_hi = max(h[i - brk_n : i])
        if hv[i] <= hv_max and c[i] > prev_hi:
            a[i], r[i] = 1, f"ETF低波突破：HV{hv_n}={hv[i]:.1f}%≤{hv_max:.0f}%且破前{brk_n}日高({prev_hi:.3f})"
        elif ma20[i] is not None and ma20[i - 1] is not None and c[i - 1] >= ma20[i - 1] and c[i] < ma20[i]:
            a[i], r[i] = -1, f"ETF收盘跌破MA20({ma20[i]:.3f})回撤离场"
    return _pack(a, r, {f"HV{hv_n}%": _last_valid(hv, 1), "MA20": _last_valid(ma20, 3)})


# ==================== 日内做 T（4 套） ====================

def _is_intraday_series(bars: list[dict[str, Any]]) -> bool:
    for i in range(1, len(bars)):
        if str(bars[i].get("time") or "")[:10] == str(bars[i - 1].get("time") or "")[:10]:
            return True
    return False


def _s_t0_vwap_reversion(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, h, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    dev_pct = _p_num(p, "dev_pct", 0.4, lo=0.15, hi=4.0)
    eod_close = str(p.get("eod_close") or "是") == "是"
    intraday = _is_intraday_series(bars)
    a, r = _blank(n)

    if intraday:
        vwap_vals: list[float | None] = [None] * n
        cur_day = ""
        cum_pv = 0.0
        cum_v = 0.0
        in_t = False
        for i in range(n):
            day = str(bars[i]["time"])[:10]
            if day != cur_day:
                cur_day = day
                cum_pv = 0.0
                cum_v = 0.0
                in_t = False
            tp = (h[i] + l[i] + c[i]) / 3.0
            wt = v[i] if v[i] > 0 else 1.0
            cum_pv += tp * wt
            cum_v += wt
            vw = cum_pv / cum_v if cum_v > 0 else c[i]
            vwap_vals[i] = vw
            if i == 0 or vw <= 0:
                continue
            is_eod = (i == n - 1) or (str(bars[i + 1]["time"])[:10] != day)
            dev = (c[i] - vw) / vw * 100.0
            if is_eod and eod_close and in_t:
                a[i], r[i] = -1, f"尾盘平T仓还原底仓（均价{vw:.2f}，收盘偏离{dev:+.2f}%）"
                in_t = False
            elif not is_eod and dev <= -dev_pct and (c[i] >= c[i - 1] or c[i] > o[i]):
                a[i], r[i] = 1, f"正T低吸：偏离日内均价线{dev:+.2f}%(≤-{dev_pct:.1f}%)企稳拐头"
                in_t = True
            elif dev >= dev_pct and (c[i] <= c[i - 1] or c[i] < o[i]):
                a[i], r[i] = -1, f"高抛做T：偏离日内均价线{dev:+.2f}%(≥+{dev_pct:.1f}%)回落"
                in_t = False
        last_dev = round((c[-1] - vwap_vals[-1]) / vwap_vals[-1] * 100.0, 2) if (n > 0 and vwap_vals[-1]) else None
        return _pack(a, r, {"日内均价": _last_valid(vwap_vals, 3), "偏离%": last_dev})

    vwap_5 = ind.rolling_vwap(h, l, c, v, 5)
    for i in range(1, n):
        if vwap_5[i] is None or vwap_5[i] <= 0:
            continue
        dev = (c[i] - vwap_5[i]) / vwap_5[i] * 100.0
        if dev <= -max(dev_pct, 1.5) and c[i] >= c[i - 1]:
            a[i], r[i] = 1, f"低吸做T（日线回退）：偏离VWAP5达{dev:+.2f}%企稳"
        elif dev >= max(dev_pct, 1.5) and c[i] <= c[i - 1]:
            a[i], r[i] = -1, f"高抛做T（日线回退）：偏离VWAP5达{dev:+.2f}%回落"
    last_dev = round((c[-1] - vwap_5[-1]) / vwap_5[-1] * 100.0, 2) if (n > 0 and vwap_5[-1]) else None
    return _pack(a, r, {"VWAP5": _last_valid(vwap_5, 3), "偏离%": last_dev})


def _s_t0_orb_box(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    orb_n = _p_num(p, "orb_bars", 2, as_int=True, lo=1, hi=12)
    target_pct = _p_num(p, "target_pct", 0.9, lo=0.3, hi=4.0)
    intraday = _is_intraday_series(bars)
    a, r = _blank(n)

    if intraday:
        cur_day = ""
        idx_in_day = 0
        orb_hi = 0.0
        orb_lo = 0.0
        in_t = False
        for i in range(n):
            day = str(bars[i]["time"])[:10]
            if day != cur_day:
                cur_day = day
                idx_in_day = 0
                orb_hi = h[i]
                orb_lo = l[i]
                in_t = False
            else:
                idx_in_day += 1
            if idx_in_day < orb_n:
                orb_hi = max(orb_hi, h[i])
                orb_lo = min(orb_lo, l[i])
                continue
            orb_mid = (orb_hi + orb_lo) / 2.0
            is_eod = (i == n - 1) or (str(bars[i + 1]["time"])[:10] != day)
            if is_eod and in_t:
                a[i], r[i] = -1, f"尾盘平T仓还原底仓（早盘箱体[{orb_lo:.2f}, {orb_hi:.2f}]）"
                in_t = False
            elif not is_eod and (
                (l[i] <= orb_lo * 1.002 and c[i] > orb_lo and c[i] >= o[i])
                or (i > 0 and c[i - 1] <= orb_hi < c[i])
            ):
                kind = "早盘箱体下沿低吸" if l[i] <= orb_lo * 1.002 else "放量突破早盘高点"
                a[i], r[i] = 1, f"{kind}：箱体[{orb_lo:.2f}, {orb_hi:.2f}]"
                in_t = True
            elif (
                (c[i] >= orb_hi * (1.0 + target_pct / 100.0) and i > 0 and c[i] <= c[i - 1])
                or (in_t and i > 0 and c[i - 1] >= orb_mid > c[i])
            ):
                a[i], r[i] = -1, f"箱体止盈/破中轴平T：中轴{orb_mid:.2f} / 上沿{orb_hi:.2f}"
                in_t = False
        return _pack(a, r, {"早盘高点": round(orb_hi, 3) if orb_hi > 0 else None, "早盘低点": round(orb_lo, 3) if orb_lo > 0 else None})

    for i in range(5, n):
        box_hi = max(h[i - 5 : i])
        box_lo = min(l[i - 5 : i])
        if l[i] <= box_lo * 1.005 and c[i] > box_lo and c[i] >= o[i]:
            a[i], r[i] = 1, f"5日箱体下沿低吸（下沿{box_lo:.2f}）"
        elif c[i] >= box_hi * (1.0 + target_pct / 100.0) and c[i] <= c[i - 1]:
            a[i], r[i] = -1, f"突破5日箱体上沿({box_hi:.2f})后回落高抛"
    return _pack(a, r, {"箱体高点": round(max(h[-5:]), 3) if n >= 5 else None, "箱体低点": round(min(l[-5:]), 3) if n >= 5 else None})


def _s_t0_boll_rsi_scalp(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    bn = _p_num(p, "boll_period", 20, as_int=True, lo=8, hi=40)
    bmult = _p_num(p, "boll_mult", 1.8, lo=1.0, hi=3.0)
    rn = _p_num(p, "rsi_period", 6, as_int=True, lo=3, hi=20)
    os_lv = _p_num(p, "os", 28.0, lo=10.0, hi=45.0)
    ob_lv = _p_num(p, "ob", 72.0, lo=55.0, hi=90.0)
    upper, _mid, lower, _bw, _pb = ind.bollinger_bands(c, bn, bmult)
    rv = ind.rsi(c, rn)
    intraday = _is_intraday_series(bars)
    a, r = _blank(n)
    in_t = False
    for i in range(1, n):
        if None in (upper[i], lower[i], lower[i - 1], rv[i], rv[i - 1]):
            continue
        day = str(bars[i]["time"])[:10]
        is_eod = intraday and ((i == n - 1) or (str(bars[i + 1]["time"])[:10] != day))
        if is_eod and in_t:
            a[i], r[i] = -1, f"尾盘平T仓还原底仓（RSI{rn}={rv[i]:.1f}）"
            in_t = False
        elif not is_eod and (
            ((c[i - 1] <= lower[i - 1] or c[i] <= lower[i] * 1.003) and rv[i] <= os_lv + 10.0 and c[i] > c[i - 1])
            or (rv[i - 1] < os_lv <= rv[i])
        ):
            a[i], r[i] = 1, f"布林下轨+RSI{rn}({rv[i]:.1f})超卖回抽做T买入"
            in_t = True
        elif (c[i] >= upper[i] and rv[i] >= ob_lv - 8.0) or (rv[i - 1] > ob_lv >= rv[i]):
            a[i], r[i] = -1, f"布林上轨+RSI{rn}({rv[i]:.1f})过热回落做T高抛"
            in_t = False
    return _pack(a, r, {f"RSI{rn}": _last_valid(rv, 1), "下轨": _last_valid(lower, 3), "上轨": _last_valid(upper, 3)})


def _s_t0_atr_grid(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    an = _p_num(p, "atr_period", 14, as_int=True, lo=5, hi=40)
    mult = _p_num(p, "mult", 0.9, lo=0.3, hi=3.0)
    atr_s = ind.atr(h, l, c, an)
    ema12 = ind.ema(c, 12)
    intraday = _is_intraday_series(bars)
    a, r = _blank(n)
    in_t = False
    for i in range(1, n):
        if atr_s[i] is None or ema12[i] is None or atr_s[i] <= 0:
            continue
        day = str(bars[i]["time"])[:10]
        is_eod = intraday and ((i == n - 1) or (str(bars[i + 1]["time"])[:10] != day))
        step = mult * atr_s[i]
        anchor = ema12[i]
        if is_eod and in_t:
            a[i], r[i] = -1, f"尾盘平T仓还原底仓（动态中枢{anchor:.2f}）"
            in_t = False
        elif not is_eod and c[i] <= anchor - step and (c[i] >= o[i] or c[i] > l[i] * 1.001):
            a[i], r[i] = 1, f"ATR网格低吸：低于EMA12中枢({anchor:.2f})达{step:.3f}"
            in_t = True
        elif c[i] >= anchor + step:
            a[i], r[i] = -1, f"ATR网格高抛：高于EMA12中枢({anchor:.2f})达{step:.3f}"
            in_t = False
    return _pack(a, r, {f"ATR{an}": _last_valid(atr_s, 3), "EMA12中枢": _last_valid(ema12, 3)})


# ==================== InStock 经典策略吸收（9 套 · Apache-2.0 原创重写） ====================

def _bar_amount_yi(bar: dict[str, Any], close: float, vol: float) -> float:
    raw_amt = float(bar.get("amount") or 0.0)
    if raw_amt > 0:
        return raw_amt / 1e8
    return close * vol * 100.0 / 1e8


def _pct_at(bars: list[dict[str, Any]], c: list[float], i: int) -> float:
    if i <= 0 or c[i - 1] <= 0:
        return 0.0
    return (c[i] - c[i - 1]) / c[i - 1] * 100.0


def _s_instock_vol_surge(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, l, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    min_pct = _p_num(p, "min_pct", 2.0, lo=0.5, hi=10.0)
    vol_mult = _p_num(p, "vol_mult", 2.0, lo=1.1, hi=6.0)
    min_amt_yi = _p_num(p, "min_amt_yi", 2.0, lo=0.0, hi=50.0)
    vol_ma5 = ind.sma(v, 5)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    entry_low = 0.0
    for i in range(6, n):
        if vol_ma5[i - 1] is None or vol_ma5[i - 1] <= 0:
            continue
        pct = _pct_at(bars, c, i)
        vr = v[i] / vol_ma5[i - 1]
        amt_yi = _bar_amount_yi(bars[i], c[i], v[i])
        if c[i] >= o[i] and pct >= min_pct and vr >= vol_mult and amt_yi >= min_amt_yi:
            a[i], r[i] = 1, f"放量上涨：涨{pct:+.2f}%、量比{vr:.2f}、成交额{amt_yi:.1f}亿"
            entry_low = l[i]
        elif (
            (entry_low > 0 and c[i] < entry_low)
            or (ma10[i] is not None and ma10[i - 1] is not None and c[i - 1] >= ma10[i - 1] and c[i] < ma10[i])
        ):
            a[i], r[i] = -1, f"跌破MA10({(ma10[i] or 0):.2f})或放量阳线低点离场"
            entry_low = 0.0
    last_vr = round(v[-1] / vol_ma5[-2], 2) if (n >= 2 and vol_ma5[-2] and vol_ma5[-2] > 0) else None
    last_amt = round(_bar_amount_yi(bars[-1], c[-1], v[-1]), 2) if n > 0 else None
    return _pack(a, r, {"5日量比": last_vr, "成交额亿": last_amt, "MA10": _last_valid(ma10)})


def _s_instock_climax_limitdown(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    drop_pct = _p_num(p, "drop_pct", 9.5, lo=5.0, hi=19.5)
    vol_mult = _p_num(p, "vol_mult", 3.5, lo=1.5, hi=8.0)
    hold_days = _p_num(p, "hold_days", 5, as_int=True, lo=2, hi=15)
    vol_ma5 = ind.sma(v, 5)
    ma5 = ind.sma(c, 5)
    a, r = _blank(n)
    entry_idx = -999
    for i in range(6, n):
        if vol_ma5[i - 1] is None or vol_ma5[i - 1] <= 0:
            continue
        pct = _pct_at(bars, c, i)
        vr = v[i] / vol_ma5[i - 1]
        if pct <= -drop_pct and vr >= vol_mult:
            a[i], r[i] = 1, f"放量跌停宣泄：跌{pct:.2f}%、量比{vr:.2f}，博弈恐慌反抽"
            entry_idx = i
        elif entry_idx >= 0 and (
            (i - entry_idx) >= hold_days
            or (ma5[i] is not None and c[i] > ma5[i] and c[i] < c[i - 1])
        ):
            a[i], r[i] = -1, f"反抽持有{i - entry_idx}日或站上MA5后拐头离场"
            entry_idx = -999
    last_vr = round(v[-1] / vol_ma5[-2], 2) if (n >= 2 and vol_ma5[-2] and vol_ma5[-2] > 0) else None
    return _pack(a, r, {"5日量比": last_vr, "MA5": _last_valid(ma5)})


def _s_instock_low_atr(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    win = _p_num(p, "window", 10, as_int=True, lo=5, hi=30)
    min_gain = _p_num(p, "min_gain_pct", 10.0, lo=3.0, hi=50.0)
    max_avg_chg = _p_num(p, "max_avg_chg", 4.5, lo=1.5, hi=10.0)
    ma20 = ind.sma(c, 20)
    ma30 = ind.sma(c, 30)
    a, r = _blank(n)
    prev_ok = False
    last_amp: float | None = None
    last_avg: float | None = None
    for i in range(max(win, 30), n):
        seg = c[i - win + 1 : i + 1]
        lo_c = min(seg)
        hi_c = max(seg)
        amp_pct = (hi_c - lo_c) / lo_c * 100.0 if lo_c > 0 else 0.0
        avg_abs = sum(abs(_pct_at(bars, c, j)) for j in range(i - win + 1, i + 1)) / win
        last_amp = round(amp_pct, 2)
        last_avg = round(avg_abs, 2)
        ok_now = (
            amp_pct >= min_gain
            and c[i] > c[i - win + 1]
            and avg_abs <= max_avg_chg
            and ma30[i] is not None
            and c[i] > ma30[i]
        )
        if ok_now and not prev_ok:
            a[i], r[i] = 1, f"低ATR稳健成长：{win}日波幅{amp_pct:.1f}%向上、日均波动{avg_abs:.2f}%"
        elif (
            (ma20[i] is not None and ma20[i - 1] is not None and c[i - 1] >= ma20[i - 1] and c[i] < ma20[i])
            or _pct_at(bars, c, i) < -6.0
        ):
            a[i], r[i] = -1, f"跌破MA20({(ma20[i] or 0):.2f})或单日急跌离场"
        prev_ok = ok_now
    return _pack(a, r, {f"{win}日波幅%": last_amp, "日均波动%": last_avg, "MA30": _last_valid(ma30)})


def _s_instock_backtrace_ma250(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    ma_n = _p_num(p, "ma_period", 250, as_int=True, lo=60, hi=250)
    win = _p_num(p, "window", 60, as_int=True, lo=20, hi=120)
    min_pull = _p_num(p, "min_pull_pct", 10.0, lo=3.0, hi=30.0)
    vol_shrink = _p_num(p, "vol_shrink", 1.8, lo=1.1, hi=5.0)
    eff_ma = min(ma_n, max(60, n - win - 5)) if n > 70 else min(ma_n, 60)
    ma_line = ind.sma(c, eff_ma)
    ma20 = ind.sma(c, 20)
    a, r = _blank(n)
    prev_ok = False
    peak_after_buy = 0.0
    for i in range(eff_ma + win, n):
        start = i - win + 1
        if ma_line[start] is None or ma_line[i] is None:
            continue
        hi_idx = max(range(start, i + 1), key=lambda k: c[k])
        ok_now = False
        if hi_idx > start and 5 <= (i - hi_idx) <= 50 and ma_line[hi_idx] is not None:
            broke_up = c[start] < ma_line[start] and c[hi_idx] > ma_line[hi_idx]
            above_all = all((ma_line[k] is not None and c[k] >= ma_line[k] * 0.995) for k in range(hi_idx, i + 1))
            pull_pct = (c[hi_idx] - c[i]) / c[hi_idx] * 100.0 if c[hi_idx] > 0 else 0.0
            v_ratio = v[hi_idx] / v[i] if v[i] > 0 else 0.0
            if broke_up and above_all and pull_pct >= min_pull and v_ratio >= vol_shrink:
                ok_now = True
                if not prev_ok:
                    a[i], r[i] = 1, f"回踩MA{eff_ma}：突破后回调{pull_pct:.1f}%、缩量{v_ratio:.1f}倍企稳"
                    peak_after_buy = c[hi_idx]
        if not ok_now:
            if c[i] < ma_line[i] * 0.97:
                a[i], r[i] = -1, f"有效跌破年线MA{eff_ma}({ma_line[i]:.2f})"
                peak_after_buy = 0.0
            elif peak_after_buy > 0 and c[i] > peak_after_buy and ma20[i] is not None and c[i] < ma20[i]:
                a[i], r[i] = -1, f"突破前高后跌破MA20({ma20[i]:.2f})止盈"
                peak_after_buy = 0.0
        prev_ok = ok_now
    return _pack(a, r, {f"MA{eff_ma}": _last_valid(ma_line), "MA20": _last_valid(ma20)})


def _s_instock_platform_breakout(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, _, c, v = ind.extract_ohlcv(bars)
    n = len(c)
    win = _p_num(p, "window", 40, as_int=True, lo=15, hi=90)
    vol_mult = _p_num(p, "vol_mult", 1.8, lo=1.1, hi=5.0)
    min_pct = _p_num(p, "min_pct", 2.0, lo=1.0, hi=8.0)
    ma60 = ind.sma(c, 60)
    ma10 = ind.sma(c, 10)
    vol_ma5 = ind.sma(v, 5)
    a, r = _blank(n)
    for i in range(max(60, win + 5), n):
        if ma60[i] is None or vol_ma5[i - 1] is None or vol_ma5[i - 1] <= 0:
            continue
        pct = _pct_at(bars, c, i)
        vr = v[i] / vol_ma5[i - 1]
        if o[i] < ma60[i] <= c[i] and pct >= min_pct and vr >= vol_mult:
            start = max(60, i - win)
            tight = True
            for j in range(start, i):
                if ma60[j] is None or ma60[j] <= 0:
                    continue
                dev = (ma60[j] - c[j]) / ma60[j]
                if not (-0.05 <= dev <= 0.20):
                    tight = False
                    break
            if tight:
                a[i], r[i] = 1, f"MA60平台突破：整理后放量({vr:.2f}倍)涨{pct:+.2f}%上穿MA60({ma60[i]:.2f})"
                continue
        if c[i] < ma60[i] * 0.98 or (ma10[i] is not None and ma10[i - 1] is not None and c[i - 1] >= ma10[i - 1] and c[i] < ma10[i]):
            a[i], r[i] = -1, f"跌破MA60支撑或下穿MA10({(ma10[i] or 0):.2f})离场"
    return _pack(a, r, {"MA60": _last_valid(ma60), "MA10": _last_valid(ma10)})


def _s_instock_parking_apron(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    surge_pct = _p_num(p, "surge_pct", 9.0, lo=5.0, hi=19.5)
    max_body = _p_num(p, "max_body_pct", 3.5, lo=1.5, hi=6.0)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    floor_p = 0.0
    for i in range(18, n):
        k = i - 3
        prev_hi15 = max(c[k - 14 : k + 1])
        if _pct_at(bars, c, k) >= surge_pct and c[k] >= prev_hi15 * 0.999:
            anchor = c[k]
            ok = True
            for j in (k + 1, k + 2, k + 3):
                body = abs(c[j] - o[j]) / o[j] * 100.0 if o[j] > 0 else 99.0
                if not (
                    o[j] >= anchor * 0.99
                    and c[j] >= anchor * 0.99
                    and body <= max_body
                    and abs(_pct_at(bars, c, j)) <= 5.5
                ):
                    ok = False
                    break
            if ok:
                a[i], r[i] = 1, f"停机坪中继：涨停/大阳({anchor:.2f})后连续3日高位窄幅整理"
                floor_p = anchor
                continue
        if (floor_p > 0 and c[i] < floor_p) or (
            ma10[i] is not None and ma10[i - 1] is not None and c[i - 1] >= ma10[i - 1] and c[i] < ma10[i]
        ):
            a[i], r[i] = -1, f"跌破停机坪底({floor_p:.2f})或MA10离场"
            floor_p = 0.0
    return _pack(a, r, {"MA10": _last_valid(ma10), "停机坪支撑": round(floor_p, 2) if floor_p > 0 else None})


def _s_instock_high_tight_flag(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, h, l, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    min_rally = _p_num(p, "min_rally_pct", 60.0, lo=30.0, hi=120.0)
    surge_pct = _p_num(p, "surge_pct", 9.0, lo=5.0, hi=19.5)
    ma10 = ind.sma(c, 10)
    a, r = _blank(n)
    prev_ok = False
    peak_c = 0.0
    for i in range(25, n):
        base_seg_h = h[i - 23 : i - 4]
        base_seg_l = l[i - 23 : i - 4]
        lo_p = min(base_seg_l)
        hi_p = max(base_seg_h)
        rally_pct = (hi_p / lo_p - 1.0) * 100.0 if lo_p > 0 else 0.0
        has_double = any(
            _pct_at(bars, c, j) >= surge_pct and _pct_at(bars, c, j - 1) >= surge_pct
            for j in range(i - 22, i - 4)
        )
        tight_hold = all(c[j] >= hi_p * 0.82 for j in range(i - 4, i + 1))
        ok_now = rally_pct >= min_rally and has_double and tight_hold
        if ok_now and not prev_ok:
            a[i], r[i] = 1, f"高而窄旗形：前段大涨{rally_pct:.0f}%含连阳加速后高位紧致整理"
            peak_c = max(c[i - 4 : i + 1])
        elif (
            (peak_c > 0 and c[i] < peak_c * 0.88)
            or (ma10[i] is not None and ma10[i - 1] is not None and c[i - 1] >= ma10[i - 1] and c[i] < ma10[i])
        ):
            a[i], r[i] = -1, f"高位旗形回撤超12%或跌破MA10({(ma10[i] or 0):.2f})"
            peak_c = 0.0
        prev_ok = ok_now
    return _pack(a, r, {"MA10": _last_valid(ma10)})


def _s_instock_keep_increasing(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, _, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    ma_n = _p_num(p, "ma_period", 30, as_int=True, lo=10, hi=60)
    win = _p_num(p, "window", 30, as_int=True, lo=15, hi=60)
    min_slope = _p_num(p, "min_slope_pct", 10.0, lo=3.0, hi=40.0)
    ma = ind.sma(c, ma_n)
    a, r = _blank(n)
    step = max(1, win // 3)
    prev_ok = False
    last_slope: float | None = None
    for i in range(ma_n + win, n):
        m0, m1, m2, m3 = ma[i - win], ma[i - 2 * step], ma[i - step], ma[i]
        if None in (m0, m1, m2, m3) or m0 <= 0:
            continue
        slope = (m3 / m0 - 1.0) * 100.0
        last_slope = round(slope, 2)
        ok_now = (m0 < m1 < m2 < m3) and slope >= min_slope
        if ok_now and not prev_ok:
            a[i], r[i] = 1, f"MA{ma_n}阶梯上行：{win}日斜率{slope:+.1f}%持续多头"
        elif c[i] < m3 or (ma[i - 1] is not None and m3 < ma[i - 1]):
            a[i], r[i] = -1, f"跌破MA{ma_n}({m3:.2f})或均线拐头向下"
        prev_ok = ok_now
    return _pack(a, r, {f"MA{ma_n}": _last_valid(ma), f"{win}日斜率%": last_slope})


def _s_instock_low_drawdown_rise(bars: list[dict[str, Any]], p: dict[str, Any]) -> dict[str, Any]:
    _, o, _, _, c, _ = ind.extract_ohlcv(bars)
    n = len(c)
    win = _p_num(p, "window", 60, as_int=True, lo=20, hi=120)
    min_gain = _p_num(p, "min_gain_pct", 25.0, lo=10.0, hi=80.0)
    max_drop = _p_num(p, "max_day_drop", 7.0, lo=3.0, hi=12.0)
    ma20 = ind.sma(c, 20)
    a, r = _blank(n)
    prev_ok = False
    last_gain: float | None = None
    for i in range(win, n):
        start = i - win + 1
        base_c = c[start]
        if base_c <= 0:
            continue
        gain = (c[i] - base_c) / base_c * 100.0
        last_gain = round(gain, 2)
        bad = 0
        for j in range(start + 1, i + 1):
            pct = _pct_at(bars, c, j)
            prev_pct = _pct_at(bars, c, j - 1)
            intra = (c[j] - o[j]) / o[j] * 100.0 if o[j] > 0 else 0.0
            if pct < -max_drop or intra < -max_drop or (pct + prev_pct) < -10.0:
                bad += 1
                if bad > 1:
                    break
        ok_now = gain >= min_gain and bad <= 1
        if ok_now and not prev_ok:
            a[i], r[i] = 1, f"无大幅回撤慢牛：{win}日累涨{gain:+.1f}%且期间急跌洗盘≤{bad}次"
        elif (ma20[i] is not None and ma20[i - 1] is not None and c[i - 1] >= ma20[i - 1] and c[i] < ma20[i]) or _pct_at(bars, c, i) < -max_drop:
            a[i], r[i] = -1, f"跌破MA20({(ma20[i] or 0):.2f})或出现超-{max_drop:.0f}%急跌"
        prev_ok = ok_now
    return _pack(a, r, {f"{win}日涨幅%": last_gain, "MA20": _last_valid(ma20)})


def _spec(
    sid: str,
    name: str,
    cat: str,
    summary: str,
    formula: str,
    buy_rule: str,
    sell_rule: str,
    best_for: str,
    risk_note: str,
    params: list[dict[str, Any]],
    fn: StrategyFn,
    *,
    asset_scope: str = "all",
    source_ref: str = "经典技术分析 / cinar-indicator",
    default_period: str = "1d",
) -> dict[str, Any]:
    return {
        "id": sid,
        "name": name,
        "category": cat,
        "category_label": CAT_LABEL_MAP[cat],
        "asset_scope": asset_scope,
        "source_ref": source_ref,
        "default_period": default_period,
        "summary": summary,
        "formula": formula,
        "buy_rule": buy_rule,
        "sell_rule": sell_rule,
        "best_for": best_for,
        "risk_note": risk_note,
        "params": params,
        "fn": fn,
    }


STRATEGY_LIST: list[dict[str, Any]] = [
    # --- 趋势跟踪 (7) ---
    _spec(
        "ma_cross", "双均线交叉（SMA/EMA）", "trend",
        "最经典的趋势跟随策略，通过快慢均线交叉捕捉波段拐点。",
        "FastMA(close, fast) 与 SlowMA(close, slow)",
        "快均线上穿慢均线（金叉）",
        "快均线下穿慢均线（死叉）",
        "单边趋势市", "震荡盘整市易反复假信号止损",
        [
            {"key": "fast", "label": "快线周期", "type": "int", "default": 5, "min": 2, "max": 60},
            {"key": "slow", "label": "慢线周期", "type": "int", "default": 20, "min": 5, "max": 250},
            {"key": "ma_type", "label": "均线类型", "type": "select", "default": "SMA", "options": ["SMA", "EMA", "WMA"]},
        ],
        _s_ma_cross,
    ),
    _spec(
        "ma_triple", "三均线多头排列", "trend",
        "短中长三条均线发散多头确认，过滤单次短暂假突破。",
        "MA(short) > MA(mid) > MA(long)",
        "三均线首次形成多头排列",
        "短期均线下穿中期均线",
        "主升浪波段", "入场相对滞后，回撤时吐回部分利润",
        [
            {"key": "short", "label": "短均线", "type": "int", "default": 5, "min": 2, "max": 30},
            {"key": "mid", "label": "中均线", "type": "int", "default": 20, "min": 5, "max": 90},
            {"key": "long", "label": "长均线", "type": "int", "default": 60, "min": 20, "max": 250},
        ],
        _s_ma_triple,
    ),
    _spec(
        "macd_cross", "MACD 金叉死叉", "trend",
        "双指数均线差值（DIF）与信号线（DEA）交叉捕捉趋势动能切换。",
        "DIF = EMA(fast)-EMA(slow), DEA = EMA(DIF, signal)",
        "DIF 上穿 DEA（金叉）",
        "DIF 下穿 DEA（死叉）",
        "中线波段趋势", "横盘小幅震荡时交叉频繁",
        [
            {"key": "fast", "label": "快EMA", "type": "int", "default": 12, "min": 3, "max": 50},
            {"key": "slow", "label": "慢EMA", "type": "int", "default": 26, "min": 10, "max": 100},
            {"key": "signal", "label": "信号EMA", "type": "int", "default": 9, "min": 2, "max": 40},
        ],
        _s_macd_cross,
    ),
    _spec(
        "supertrend", "SuperTrend 超级趋势", "trend",
        "结合 ATR 自适应波动带宽的动态跟踪止损趋势线。",
        "HL2 ± mult × ATR(period)",
        "价格翻越上轨，方向由空转多",
        "价格跌破下轨，方向由多转空",
        "趋势明显、波动适中的股票/ETF", "急涨急跌剧烈反转时易出现大回撤",
        [
            {"key": "period", "label": "ATR周期", "type": "int", "default": 10, "min": 3, "max": 50},
            {"key": "mult", "label": "带宽倍数", "type": "float", "default": 3.0, "min": 1.0, "max": 6.0, "step": 0.2},
        ],
        _s_supertrend,
    ),
    _spec(
        "adx_di", "ADX + DI 趋势强度", "trend",
        "只在 ADX 确认存在足够趋势强度时才跟随 +DI/-DI 方向信号。",
        "DMI(+DI, -DI) + ADX(period)",
        "+DI 上穿 -DI 且 ADX ≥ 阈值",
        "-DI 反超 +DI",
        "强趋势启动阶段", "ADX 偏滞后，可能错过底部第一段",
        [
            {"key": "period", "label": "DMI周期", "type": "int", "default": 14, "min": 5, "max": 50},
            {"key": "threshold", "label": "ADX阈值", "type": "float", "default": 20.0, "min": 10.0, "max": 50.0, "step": 1.0},
        ],
        _s_adx_di,
    ),
    _spec(
        "aroon_cross", "Aroon 阿隆趋势反转", "trend",
        "衡量过去 N 日创出新高/新低的时距，识别新趋势诞生。",
        "AroonUp/Down = (N - 距极值周期) / N × 100",
        "AroonUp 上穿 Down 且 Up ≥ 50",
        "AroonDown 上穿 Up",
        "阶段底部反转与突破", "极窄幅震荡区间信号易失真",
        [
            {"key": "period", "label": "回溯周期", "type": "int", "default": 25, "min": 5, "max": 60},
        ],
        _s_aroon_cross,
    ),
    _spec(
        "ichimoku", "一目均衡表（云图突破）", "trend",
        "日本经典多维趋势系统，无未来函数对齐当前云带判断支撑与阻力。",
        "转换线(9) / 基准线(26) / 先行云带(A, B)",
        "收盘在云顶上方且转换线上穿基准线",
        "收盘跌破云底或转换线下穿基准线",
        "大波段趋势交易", "暖机期较长（约 78 根 K 线）",
        [
            {"key": "tenkan", "label": "转换线", "type": "int", "default": 9, "min": 4, "max": 30},
            {"key": "kijun", "label": "基准线", "type": "int", "default": 26, "min": 10, "max": 60},
            {"key": "senkou_b", "label": "先行B", "type": "int", "default": 52, "min": 28, "max": 120},
        ],
        _s_ichimoku,
    ),

    # --- 动量震荡 (6) ---
    _spec(
        "rsi_reversion", "RSI 超卖反弹", "momentum",
        "Wilder 相对强弱指标，捕捉情绪过度宣泄后的均值修复。",
        "RSI = 100 - 100 / (1 + AvgGain / AvgLoss)",
        "RSI 从超卖线下方上穿回升",
        "RSI 从超买线上方下穿回落",
        "箱体震荡与急跌修复", "单边熊市易过早抄底、牛市易过早下车",
        [
            {"key": "period", "label": "RSI周期", "type": "int", "default": 14, "min": 3, "max": 50},
            {"key": "oversold", "label": "超卖线", "type": "float", "default": 30.0, "min": 10.0, "max": 48.0, "step": 1.0},
            {"key": "overbought", "label": "超买线", "type": "float", "default": 70.0, "min": 52.0, "max": 90.0, "step": 1.0},
        ],
        _s_rsi_reversion,
    ),
    _spec(
        "kdj_cross", "KDJ 低位金叉 / 高位死叉", "momentum",
        "A 股最常用摆动指标，结合位置过滤避免中位噪音交叉。",
        "RSV=(C-L)/(H-L)×100, K/D 平滑, J=3K-2D",
        "K ≤ 买区上限时 K 上穿 D",
        "K ≥ 卖区下限时 K 下穿 D",
        "短线震荡波段", "强趋势中容易钝化产生反手亏损",
        [
            {"key": "n", "label": "RSV周期", "type": "int", "default": 9, "min": 3, "max": 30},
            {"key": "buy_k_max", "label": "买区K上限", "type": "float", "default": 35.0, "min": 15.0, "max": 80.0, "step": 5.0},
            {"key": "sell_k_min", "label": "卖区K下限", "type": "float", "default": 75.0, "min": 40.0, "max": 95.0, "step": 5.0},
        ],
        _s_kdj_cross,
    ),
    _spec(
        "cci_channel", "CCI 顺势指标", "momentum",
        "衡量典型价格偏离均值的程度，识别超跌修复与过热回归。",
        "CCI = (TP - SMA(TP)) / (0.015 × MeanDev)",
        "CCI 自下而上突破 -100",
        "CCI 自上而下跌破 +100",
        "周期股与宽幅震荡标的", "极端消息冲击下偏离值可能长期徘徊",
        [
            {"key": "period", "label": "CCI周期", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "low_th", "label": "低位线", "type": "float", "default": -100.0, "min": -250.0, "max": -20.0, "step": 10.0},
            {"key": "high_th", "label": "高位线", "type": "float", "default": 100.0, "min": 20.0, "max": 250.0, "step": 10.0},
        ],
        _s_cci_channel,
    ),
    _spec(
        "williams_r", "Williams %R 威廉超卖", "momentum",
        "与随机指标互补的反向超买超卖摆动线，灵敏度高。",
        "%R = (HH - Close) / (HH - LL) × -100",
        "%R 从 -80 下方上穿",
        "%R 从 -20 上方下穿",
        "短线反弹与高抛低吸", "单边下跌趋势下容易连续钝化",
        [
            {"key": "period", "label": "回溯周期", "type": "int", "default": 14, "min": 3, "max": 50},
            {"key": "oversold", "label": "超卖线", "type": "float", "default": -80.0, "min": -98.0, "max": -50.0, "step": 5.0},
            {"key": "overbought", "label": "超买线", "type": "float", "default": -20.0, "min": -50.0, "max": -2.0, "step": 5.0},
        ],
        _s_williams_r,
    ),
    _spec(
        "stoch_rsi", "StochRSI 随机强弱", "momentum",
        "对 RSI 再做随机归一化，较传统 RSI 更灵敏捕捉拐点。",
        "Stoch(RSI(rsi_period), stoch_period) 平滑 K/D",
        "K<35 且 K 上穿 D",
        "K>70 且 K 下穿 D",
        "波段切换与短线择时", "噪音较普通 RSI 多，建议搭配趋势过滤",
        [
            {"key": "rsi_period", "label": "RSI周期", "type": "int", "default": 14, "min": 4, "max": 40},
            {"key": "stoch_period", "label": "Stoch周期", "type": "int", "default": 14, "min": 4, "max": 40},
        ],
        _s_stoch_rsi,
    ),
    _spec(
        "td_sequential", "神奇九转（TD Setup）", "momentum",
        "统计连续高于/低于 4 日前收盘价的计数，提示阶段性情绪竭尽。",
        "连续 Close < Close[t-4] 计低九；反之计高九",
        "达成低九（默认 9 根）",
        "达成高九（默认 9 根）",
        "宽基 ETF 与大盘蓝筹拐点辅助", "强趋势中可能出现九转后继续延伸",
        [
            {"key": "count", "label": "触发计数", "type": "int", "default": 9, "min": 6, "max": 13},
        ],
        _s_td_sequential,
    ),

    # --- 波动与通道 (5) ---
    _spec(
        "boll_reversion", "布林带均值回归（BOLL）", "volatility",
        "利用标准差上下轨刻画统计极值，捕捉回归中轨的机会。",
        "Mid = SMA(N), Upper/Lower = Mid ± mult × Std(N)",
        "收盘从下轨外侧重新收回下轨上方",
        "收盘从上轨外侧跌回上轨下方",
        "震荡行情与低波动 ETF", "带口扩张单边行情下逆势风险大",
        [
            {"key": "period", "label": "中轨周期", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "mult", "label": "标准差倍数", "type": "float", "default": 2.0, "min": 1.0, "max": 3.5, "step": 0.1},
        ],
        _s_boll_reversion,
    ),
    _spec(
        "donchian_turtle", "海龟唐奇安通道", "volatility",
        "经典海龟交易法则核心：创 N 日新高追涨，破 M 日新低离场。",
        "Entry = 前 entry 日最高；Exit = 前 exit 日最低（无未来函数）",
        "收盘突破前 N 日最高价",
        "收盘跌破前 M 日最低价",
        "趋势爆发期与商品/行业 ETF", "震荡期假突破止损较多，胜率偏低靠盈亏比",
        [
            {"key": "entry", "label": "突破周期", "type": "int", "default": 20, "min": 5, "max": 100},
            {"key": "exit", "label": "离场周期", "type": "int", "default": 10, "min": 3, "max": 60},
        ],
        _s_donchian_turtle,
    ),
    _spec(
        "keltner_breakout", "肯特纳通道突破", "volatility",
        "以 EMA 为中轴、ATR 为宽度的平滑通道，较布林带更抗毛刺。",
        "Upper/Lower = EMA(ema_period) ± mult × ATR(atr_period)",
        "收盘向上突破上轨",
        "收盘跌破中轨",
        "稳健趋势突破", "通道偏宽时入场略晚",
        [
            {"key": "ema_period", "label": "EMA周期", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "atr_period", "label": "ATR周期", "type": "int", "default": 14, "min": 5, "max": 40},
            {"key": "mult", "label": "ATR倍数", "type": "float", "default": 1.8, "min": 0.8, "max": 4.0, "step": 0.1},
        ],
        _s_keltner_breakout,
    ),
    _spec(
        "boll_squeeze", "布林缩口突破（Squeeze）", "volatility",
        "先等待波动率极度压缩（变盘前兆），再捕捉向上突破第一波。",
        "近 5 日存在 Bandwidth% ≤ squeeze_pct 且上穿 Upper",
        "缩口后收盘突破布林上轨",
        "收盘跌破布林中轨",
        "横盘蓄势后启动的龙头", "需注意向上假突破回落风险",
        [
            {"key": "period", "label": "布林周期", "type": "int", "default": 20, "min": 8, "max": 60},
            {"key": "squeeze_pct", "label": "缩口带宽%", "type": "float", "default": 10.0, "min": 2.0, "max": 30.0, "step": 1.0},
        ],
        _s_boll_squeeze,
    ),
    _spec(
        "chandelier_exit", "吊灯止损跟踪", "volatility",
        "以阶段最高/最低价减去多倍 ATR 动态护住趋势利润。",
        "LongStop = HH(N) - mult×ATR, ShortStop = LL(N) + mult×ATR",
        "收盘突破空头吊灯反转线",
        "收盘跌破多头吊灯止损线",
        "中长线趋势持仓保护", "剧烈回撤股可能触发频繁止损",
        [
            {"key": "period", "label": "ATR/极值周期", "type": "int", "default": 22, "min": 5, "max": 60},
            {"key": "mult", "label": "ATR倍数", "type": "float", "default": 3.0, "min": 1.5, "max": 5.0, "step": 0.2},
        ],
        _s_chandelier_exit,
    ),

    # --- 量价与资金 (4) ---
    _spec(
        "obv_trend", "OBV 能量潮趋势", "volume",
        "将涨跌日成交量累积为能量线，验证价升量增与资金先行。",
        "OBV 累加 ±Volume，对比 SMA(OBV, ma_period)",
        "OBV 上穿自身均线",
        "OBV 下穿自身均线",
        "主力建仓与放量启动股", "除权/天量对倒单日可能扭曲曲线",
        [
            {"key": "ma_period", "label": "均线周期", "type": "int", "default": 20, "min": 5, "max": 60},
        ],
        _s_obv_trend,
    ),
    _spec(
        "vwap_cross", "滚动 VWAP 突破", "volume",
        "以成交量加权的滚动平均成本线作为多空分水岭。",
        "VWAP = Σ(TypicalPrice × Vol) / Σ(Vol)",
        "收盘向上站上滚动 VWAP",
        "收盘跌破滚动 VWAP",
        "机构主导的大盘股与 ETF", "无量阴跌反抽时易反复穿越",
        [
            {"key": "period", "label": "滚动周期", "type": "int", "default": 20, "min": 5, "max": 60},
        ],
        _s_vwap_cross,
    ),
    _spec(
        "mfi_flow", "MFI 资金流量指标", "volume",
        "相当于加入成交量权重的 RSI，捕捉资金超卖回流与派发。",
        "MF = TypicalPrice × Vol, MFI = 100 - 100/(1+Pos/Neg)",
        "MFI 自超卖线下方拐头上穿",
        "MFI 自超买线上方拐头下穿",
        "活跃流动性标的", "成交量极小的小票指标易跳变",
        [
            {"key": "period", "label": "MFI周期", "type": "int", "default": 14, "min": 5, "max": 40},
            {"key": "oversold", "label": "超卖线", "type": "float", "default": 25.0, "min": 10.0, "max": 45.0, "step": 5.0},
            {"key": "overbought", "label": "超买线", "type": "float", "default": 80.0, "min": 55.0, "max": 95.0, "step": 5.0},
        ],
        _s_mfi_flow,
    ),
    _spec(
        "cmf_flow", "CMF 蔡金资金流", "volume",
        "根据收盘在日内高低区间的位置与成交量衡量持续吸筹/派发。",
        "CMF = Σ(MFM × Vol) / Σ(Vol)",
        "CMF 上穿 +threshold",
        "CMF 下穿 -threshold",
        "中线资金趋势跟踪", "一字涨跌停日高低差为 0，权重记 0",
        [
            {"key": "period", "label": "CMF周期", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "threshold", "label": "阈值", "type": "float", "default": 0.05, "min": 0.0, "max": 0.3, "step": 0.01},
        ],
        _s_cmf_flow,
    ),

    # --- A 股特有 (8) ---
    _spec(
        "rsrs_timing", "RSRS 阻力支撑相对强度", "ashare",
        "光大金工经典择时：用最高价对最低价 OLS 回归斜率 β 及 R² 修正分衡量多空支撑/阻力失衡。",
        "High = α + β·Low，RSRS_mod = ZScore(β) × R²",
        "修正分自下而上突破 +buy_th",
        "修正分自上而下跌破 sell_th",
        "A股趋势波段择时", "震荡窄幅期 β 回归拟合 R² 偏低信号较少",
        [
            {"key": "reg_n", "label": "回归窗口", "type": "int", "default": 18, "min": 8, "max": 40},
            {"key": "z_window", "label": "标准化窗", "type": "int", "default": 100, "min": 30, "max": 240},
            {"key": "buy_th", "label": "买入阈值", "type": "float", "default": 0.7, "min": 0.2, "max": 2.0, "step": 0.1},
            {"key": "sell_th", "label": "卖出阈值", "type": "float", "default": -0.7, "min": -2.0, "max": -0.2, "step": 0.1},
        ],
        _s_rsrs_timing,
        asset_scope="ashare", source_ref="光大金工 / hugo2046/QuantsPlaybook",
    ),
    _spec(
        "ma_adhesion", "均线粘合放量发散", "ashare",
        "A股变盘经典战法：短中均线极度收敛后放量站上均线簇上方，捕捉向上启动点。",
        "(max(MA5,10,20)-min)/Close ≤ tight_pct 且放量突破",
        "粘合后放量收于三线之上",
        "跌破均线簇下沿且 MA5<MA10",
        "低位横盘蓄势股启动", "假突破回落时需果断执行跌破离场",
        [
            {"key": "tight_pct", "label": "粘合极差%", "type": "float", "default": 3.5, "min": 1.0, "max": 10.0, "step": 0.5},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 1.3, "min": 1.0, "max": 4.0, "step": 0.1},
        ],
        _s_ma_adhesion,
        asset_scope="ashare", source_ref="WyckoffTradingAgent / A股形态战法",
    ),
    _spec(
        "limit_up_pullback", "涨停基因缩量回踩（龙回头）", "ashare",
        "捕捉强势涨停启动股回调期间缩量回踩 MA10 不破启动低点的低吸机会。",
        "近 N 日有涨停基因 + 缩量 ≤ vol_shrink×涨停量 + 回踩 MA10 收阳",
        "涨停后 2~N 日缩量回踩 MA10 企稳",
        "有效跌破涨停启动K低点 5%",
        "A股主线活跃股分歧低吸", "退潮期强股可能补跌，严控止损",
        [
            {"key": "lookback", "label": "涨停回溯", "type": "int", "default": 12, "min": 5, "max": 30},
            {"key": "limit_pct", "label": "涨停阈值%", "type": "float", "default": 9.5, "min": 6.0, "max": 19.5, "step": 0.5},
            {"key": "vol_shrink", "label": "缩量比例", "type": "float", "default": 0.65, "min": 0.25, "max": 0.95, "step": 0.05},
        ],
        _s_limit_up_pullback,
        asset_scope="ashare", source_ref="wxhui1024 / KHunter",
    ),
    _spec(
        "one_yang_three_lines", "一阳穿三线（出水芙蓉）", "ashare",
        "一根放量实体大阳线同时上穿 MA5/MA10/MA20 三条均线，标志筹码由空转多。",
        "Open ≤ min(MA5,10,20) 且 Close ≥ max(MA5,10,20) 且实体≥阈值",
        "放量大阳同时上穿三均线",
        "收盘跌破 MA10 短线转弱",
        "底部区域或箱体上沿突破", "高位出现的放量大阳警惕诱多派发",
        [
            {"key": "min_body_pct", "label": "最小实体%", "type": "float", "default": 3.0, "min": 1.5, "max": 9.0, "step": 0.5},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 1.3, "min": 0.9, "max": 4.0, "step": 0.1},
        ],
        _s_one_yang_three_lines,
        asset_scope="ashare", source_ref="KHunter / A股经典K线",
    ),
    _spec(
        "n_pattern_rebound", "N 字反包二波启动", "ashare",
        "大阳启动后良性洗盘不破阳线底部，再次放阳突破前高确认二波主升。",
        "大阳(≥surge_pct)后洗盘 2~pull_days 日不破底且反包阳线高点",
        "反包突破首根大阳最高价",
        "跌破 MA10 二波动能转弱",
        "题材龙头与趋势中军二波", "高位双头假突破容易被套",
        [
            {"key": "surge_pct", "label": "首阳涨幅%", "type": "float", "default": 7.0, "min": 4.0, "max": 15.0, "step": 0.5},
            {"key": "pull_days", "label": "最多洗盘日", "type": "int", "default": 6, "min": 2, "max": 15},
        ],
        _s_n_pattern_rebound,
        asset_scope="ashare", source_ref="A股短线二波模型 / KHunter",
    ),
    _spec(
        "ma_pullback", "均线多头缩量回踩", "ashare",
        "A 股经典低吸思路：上升趋势中缩量回踩中期均线且当日企稳。",
        "MA(fast) > MA(slow) 且回踩 MA(fast) ±1.5% 且量比 ≤ vol_max",
        "多头趋势下缩量回踩均线企稳收红",
        "收盘有效跌破 MA(fast) 3%",
        "趋势核心股与行业龙头回调", "趋势末端假企稳可能直接破位",
        [
            {"key": "fast", "label": "回踩均线", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "slow", "label": "趋势均线", "type": "int", "default": 60, "min": 20, "max": 250},
            {"key": "vol_max", "label": "最大量比", "type": "float", "default": 0.9, "min": 0.3, "max": 1.5, "step": 0.05},
        ],
        _s_ma_pullback,
        asset_scope="ashare", source_ref="KHunter / 趋势回调缩量",
    ),
    _spec(
        "volume_breakout", "放量突破前高", "ashare",
        "捕捉资金强力介入突破箱体前高的主升浪起爆点。",
        "Close > HH(lookback) 且 量比 ≥ vol_mult",
        "放量突破前 N 日最高价",
        "收盘跌破 MA10 保护利润",
        "情绪活跃期主线龙头", "高位放巨量滞涨突破易成诱多",
        [
            {"key": "lookback", "label": "前高周期", "type": "int", "default": 20, "min": 5, "max": 120},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 1.5, "min": 1.0, "max": 5.0, "step": 0.1},
        ],
        _s_volume_breakout,
        asset_scope="ashare", source_ref="WAYLON/ashare-quant-strategies",
    ),
    _spec(
        "chanlun_macd", "MACD 底背驰反转", "ashare",
        "简化透明版缠论背驰辅助：创新低但空头绿柱力度显著衰减。",
        "区间新低 + MACD 绿柱优于前低且开始收敛",
        "新低且 MACD 绿柱衰减拐头向上",
        "零轴上方 MACD 死叉",
        "急跌末端与下跌段衰竭点", "左侧信号，若基本面恶化可能二次背驰",
        [
            {"key": "window", "label": "比较窗口", "type": "int", "default": 20, "min": 10, "max": 60},
        ],
        _s_chanlun_macd,
        asset_scope="ashare", source_ref="缠论公开理论",
    ),

    # --- A 股 ETF 特有 (5) ---
    _spec(
        "etf_r2_momentum", "ETF 斜率×R² 质量动量", "etf",
        "GitHub 最高星 ETF 轮动核心因子：用对数价格斜率乘以拟合优度 R² 剔除上蹿下跳伪强势。",
        "Score = AnnualSlope(log(Close), N) × R²",
        "得分突破 buy_score 且 R² ≥ r2_min",
        "得分跌破 0 转负",
        "宽基/行业/跨境 ETF 趋势轮动", "急速V型反转初期评分略滞后",
        [
            {"key": "period", "label": "回归周期", "type": "int", "default": 25, "min": 10, "max": 60},
            {"key": "r2_min", "label": "最小R²", "type": "float", "default": 0.55, "min": 0.2, "max": 0.95, "step": 0.05},
            {"key": "buy_score", "label": "买入得分", "type": "float", "default": 8.0, "min": 0.0, "max": 50.0, "step": 2.0},
        ],
        _s_etf_r2_momentum,
        asset_scope="etf", source_ref="WAYLON / 聚宽 ETF 动量轮动",
    ),
    _spec(
        "etf_grid_dynamic", "ETF 区间动态网格", "etf",
        "以中期均线为动态中枢，跌出网格步长低吸、涨出步长高抛，适配 ETF 低印花税优势。",
        "Dev = (Close - MA(mid_period)) / MA(mid_period) × 100%",
        "偏离中枢下穿 -step_pct%",
        "偏离中枢上穿 +step_pct%",
        "宽基/红利/消费等震荡 ETF", "单边长熊中低吸需防持续回撤",
        [
            {"key": "mid_period", "label": "中枢均线", "type": "int", "default": 20, "min": 10, "max": 60},
            {"key": "step_pct", "label": "网格步长%", "type": "float", "default": 3.5, "min": 1.5, "max": 10.0, "step": 0.5},
        ],
        _s_etf_grid_dynamic,
        asset_scope="etf", source_ref="A股 ETF 免印花税网格模型",
    ),
    _spec(
        "etf_bias_reversion", "ETF 乖离率超跌回归", "etf",
        "场内 ETF 无个股暴雷风险，跌破均线较大乖离率后具备更稳健的均值回归弹性。",
        "BIAS = (Close - MA(N)) / MA(N) × 100%",
        "乖离率自 oversold_pct% 下方拐头上穿",
        "乖离率自 overbought_pct% 上方拐头下穿",
        "沪深300/中证500/红利等 ETF", "系统性下跌阶段应配合仓位分散",
        [
            {"key": "period", "label": "均线周期", "type": "int", "default": 20, "min": 5, "max": 60},
            {"key": "oversold_pct", "label": "超跌阈值%", "type": "float", "default": -5.0, "min": -15.0, "max": -1.5, "step": 0.5},
            {"key": "overbought_pct", "label": "过热阈值%", "type": "float", "default": 5.0, "min": 1.5, "max": 15.0, "step": 0.5},
        ],
        _s_etf_bias_reversion,
        asset_scope="etf", source_ref="yingxincui/moment · BIAS均值回归",
    ),
    _spec(
        "etf_rsrs_ma_guard", "ETF RSRS + 均线双重防护", "etf",
        "结合光大 RSRS 支撑阻力与均线方向，在下跌周期果断空仓避险、回撤大幅收敛。",
        "Close > MA(N) 且 RSRS_mod > 0.3",
        "同时满足站上均线且 RSRS > 0.3",
        "同时跌破均线且 RSRS < -0.3",
        "宽基 ETF 稳健波段配置", "宽幅横盘区间可能出现反复空仓踏空",
        [
            {"key": "reg_n", "label": "RSRS窗口", "type": "int", "default": 18, "min": 8, "max": 40},
            {"key": "ma_period", "label": "保护均线", "type": "int", "default": 20, "min": 10, "max": 60},
        ],
        _s_etf_rsrs_ma_guard,
        asset_scope="etf", source_ref="光大金工 / QuantsPlaybook",
    ),
    _spec(
        "etf_low_vol_breakout", "ETF 低波收缩突破", "etf",
        "ETF 经历低波动蓄势期（年化 HV 处于低位）后向上突破前高，胜率与盈亏比更佳。",
        "HV(N) ≤ hv_max_pct% 且 Close > 前 breakout_n 日高点",
        "低波动状态下突破区间高点",
        "收盘跌破 MA20 保护净值",
        "行业/主题 ETF 启动前夕", "高弹性科技 ETF 需适度放宽 HV 上限",
        [
            {"key": "hv_period", "label": "波动率窗", "type": "int", "default": 20, "min": 10, "max": 60},
            {"key": "hv_max_pct", "label": "HV上限%", "type": "float", "default": 22.0, "min": 8.0, "max": 60.0, "step": 2.0},
            {"key": "breakout_n", "label": "突破周期", "type": "int", "default": 15, "min": 5, "max": 40},
        ],
        _s_etf_low_vol_breakout,
        asset_scope="etf", source_ref="波动率突破公开模型",
    ),

    # --- 日内做 T (4) ---
    _spec(
        "t0_vwap_reversion", "分时均价线（VWAP）偏离做T", "intraday_t",
        "以每日动态累计成交均价线（VWAP）为锚，急跌偏离企稳做正T、急拉偏离回落高抛，尾盘自动还原底仓。",
        "Dev = (Close - VWAP_day) / VWAP_day × 100%",
        "低于日内均价线达 -dev_pct% 且企稳拐头（正T低吸）",
        "高于日内均价线达 +dev_pct% 且拐头回落 / 尾盘平T",
        "宽幅震荡且有底仓的活跃A股与ETF（推荐15分/5分）", "单边强趋势日逆均价线易产生反复T飞或浮亏",
        [
            {"key": "dev_pct", "label": "偏离阈值%", "type": "float", "default": 0.4, "min": 0.15, "max": 4.0, "step": 0.05},
            {"key": "eod_close", "label": "尾盘还原", "type": "select", "default": "是", "options": ["是", "否"]},
        ],
        _s_t0_vwap_reversion,
        asset_scope="all", source_ref="机构日内VWAP均值回归", default_period="15m",
    ),
    _spec(
        "t0_orb_box", "早盘区间（ORB）箱体做T", "intraday_t",
        "以开盘前 N 根分钟 K 线高低点划定当日强弱箱体，下沿低吸/突破上沿做T、冲高或破中轴止盈平T。",
        "ORB_Hi/Lo = 开盘前 orb_bars 根极值，Mid = (Hi+Lo)/2",
        "触及早盘箱体下沿企稳收阳 或 向上突破早盘高点",
        "超上沿 target_pct% 回落 / 跌破中轴 / 尾盘平T",
        "早盘换手活跃、日内波动规律的龙头股与ETF（推荐15分）", "消息突变导致全天单边震荡破位需及时止损",
        [
            {"key": "orb_bars", "label": "早盘K线数", "type": "int", "default": 2, "min": 1, "max": 12},
            {"key": "target_pct", "label": "上沿目标%", "type": "float", "default": 0.9, "min": 0.3, "max": 4.0, "step": 0.1},
        ],
        _s_t0_orb_box,
        asset_scope="all", source_ref="Toby Crabel 开盘区间突破(ORB)", default_period="15m",
    ),
    _spec(
        "t0_boll_rsi_scalp", "短周期布林 + RSI 极值做T", "intraday_t",
        "利用短周期布林带上下轨叠加 RSI(6) 捕捉分钟级情绪过冷/过热差价，适合底仓高频波段做T。",
        "BOLL(boll_period, boll_mult) + RSI(rsi_period)",
        "触及/收回布林下轨且 RSI 超卖拐头向上",
        "触及布林上轨或 RSI 超买回落 / 尾盘平T",
        "震荡箱体个股与行业 ETF（推荐15分/5分）", "连续急跌或主升加速时指标容易钝化",
        [
            {"key": "boll_period", "label": "布林周期", "type": "int", "default": 20, "min": 8, "max": 40},
            {"key": "boll_mult", "label": "标准差倍数", "type": "float", "default": 1.8, "min": 1.0, "max": 3.0, "step": 0.1},
            {"key": "rsi_period", "label": "RSI周期", "type": "int", "default": 6, "min": 3, "max": 20},
            {"key": "os", "label": "超卖线", "type": "float", "default": 28.0, "min": 10.0, "max": 45.0, "step": 2.0},
            {"key": "ob", "label": "超买线", "type": "float", "default": 72.0, "min": 55.0, "max": 90.0, "step": 2.0},
        ],
        _s_t0_boll_rsi_scalp,
        asset_scope="all", source_ref="短周期均值回归做T模型", default_period="15m",
    ),
    _spec(
        "t0_atr_grid", "日内 ATR 动态网格做T", "intraday_t",
        "以分钟级 EMA12 为动态中枢、ATR 自适应波动率作为网格步长，波动大时自动放宽间距、波动小时收窄。",
        "Band = EMA12 ± mult × ATR(atr_period)",
        "价格跌破动态下轨且企稳（低吸网格买）",
        "价格升破动态上轨（高抛网格卖）/ 尾盘平T",
        "高换手个股及免印花税场内 ETF（推荐15分/5分）", "低波动窄幅行情振幅难以覆盖交易摩擦成本",
        [
            {"key": "atr_period", "label": "ATR周期", "type": "int", "default": 14, "min": 5, "max": 40},
            {"key": "mult", "label": "ATR步长倍", "type": "float", "default": 0.9, "min": 0.3, "max": 3.0, "step": 0.1},
        ],
        _s_t0_atr_grid,
        asset_scope="all", source_ref="ATR 自适应日内网格", default_period="15m",
    ),

    # --- myhhub/stock (InStock) 经典策略吸收 (9) ---
    _spec(
        "instock_vol_surge", "放量上涨（InStock）", "volume",
        "吸收自 InStock enter.py：单日收阳涨≥2%、成交额≥2亿且成交量达5日均量2倍以上，捕捉增量资金启动。",
        "Close≥Open 且 涨幅≥min_pct% 且 量比≥vol_mult 且 成交额≥min_amt_yi亿",
        "满足放量收阳与成交额门槛",
        "跌破 MA10 或跌破放量阳线低点",
        "主线启动与机构/游资放量进场", "高位天量长上影阳线需警惕派发",
        [
            {"key": "min_pct", "label": "最小涨幅%", "type": "float", "default": 2.0, "min": 0.5, "max": 10.0, "step": 0.5},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 2.0, "min": 1.1, "max": 6.0, "step": 0.1},
            {"key": "min_amt_yi", "label": "成交额亿", "type": "float", "default": 2.0, "min": 0.0, "max": 50.0, "step": 0.5},
        ],
        _s_instock_vol_surge,
        asset_scope="all", source_ref="myhhub/stock (InStock · enter.py)",
    ),
    _spec(
        "instock_climax_limitdown", "放量跌停反抽（InStock）", "ashare",
        "吸收自 InStock climax_limitdown.py：急跌超9.5%且成交量达5日均量3.5倍以上的恐慌宣泄信号，用于观察短线反抽。",
        "涨幅≤-drop_pct% 且 量比≥vol_mult",
        "放量跌停恐慌盘充分换手释放",
        "持有 hold_days 日到期 或 反抽站上 MA5 后拐头",
        "高辨识度活跃股恐慌错杀反抽", "基本面恶化/连续核按钮存在续跌风险",
        [
            {"key": "drop_pct", "label": "最小跌幅%", "type": "float", "default": 9.5, "min": 5.0, "max": 19.5, "step": 0.5},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 3.5, "min": 1.5, "max": 8.0, "step": 0.5},
            {"key": "hold_days", "label": "持有天数", "type": "int", "default": 5, "min": 2, "max": 15},
        ],
        _s_instock_climax_limitdown,
        asset_scope="ashare", source_ref="myhhub/stock (InStock · climax_limitdown.py)",
    ),
    _spec(
        "instock_low_atr", "低 ATR 稳健成长（InStock）", "volatility",
        "吸收自 InStock low_atr.py：区间波幅显著向上同时日均绝对涨跌幅温和，锁定稳步推升的成长标的。",
        "window 日区间涨幅≥min_gain_pct% 且 日均|涨跌|≤max_avg_chg% 且 站上MA30",
        "低波动温和推进并站上 MA30",
        "跌破 MA20 或出现超 -6% 急跌",
        "机构趋势成长股与慢牛行业龙头", "爆发力较题材连板股偏弱",
        [
            {"key": "window", "label": "观察窗口", "type": "int", "default": 10, "min": 5, "max": 30},
            {"key": "min_gain_pct", "label": "最小波幅%", "type": "float", "default": 10.0, "min": 3.0, "max": 50.0, "step": 1.0},
            {"key": "max_avg_chg", "label": "日均波动上限%", "type": "float", "default": 4.5, "min": 1.5, "max": 10.0, "step": 0.5},
        ],
        _s_instock_low_atr,
        asset_scope="all", source_ref="myhhub/stock (InStock · low_atr.py)",
    ),
    _spec(
        "instock_backtrace_ma250", "回踩年线 MA250（InStock）", "ashare",
        "吸收自 InStock backtrace_ma250.py：先由年线下方突破走强，再缩量回调并守稳年线支撑（样本不足自动适配均线）。",
        "前段突破 MA250 → 后段站稳 MA250 且回调≥min_pull_pct% 缩量≥vol_shrink",
        "突破年线后缩量回踩年线不破",
        "有效跌破年线 3% 或突破前高后破 MA20",
        "困境反转与中长线大底部启动股", "需要较长 K 线历史（日K默认拉取 320 根）",
        [
            {"key": "ma_period", "label": "年线周期", "type": "int", "default": 250, "min": 60, "max": 250},
            {"key": "window", "label": "形态窗口", "type": "int", "default": 60, "min": 20, "max": 120},
            {"key": "min_pull_pct", "label": "最小回调%", "type": "float", "default": 10.0, "min": 3.0, "max": 30.0, "step": 1.0},
            {"key": "vol_shrink", "label": "缩量倍数", "type": "float", "default": 1.8, "min": 1.1, "max": 5.0, "step": 0.1},
        ],
        _s_instock_backtrace_ma250,
        asset_scope="ashare", source_ref="myhhub/stock (InStock · backtrace_ma250.py)",
    ),
    _spec(
        "instock_platform_breakout", "MA60 平台突破（InStock）", "ashare",
        "吸收自 InStock breakthrough_platform.py：股价长期贴近 MA60 窄幅盘整蓄势，随后放量阳线一举上穿季线。",
        "前 window 日偏离 MA60 ∈ [-5%,20%] 且 当日 Open<MA60≤Close 放量上涨",
        "平台蓄势后放量上穿 MA60",
        "收盘跌破 MA60 2% 或下穿 MA10",
        "横盘筑底充分后的二阶段突破", "市场弱势期季线反复缠绕易假突破",
        [
            {"key": "window", "label": "平台周期", "type": "int", "default": 40, "min": 15, "max": 90},
            {"key": "vol_mult", "label": "最小量比", "type": "float", "default": 1.8, "min": 1.1, "max": 5.0, "step": 0.1},
            {"key": "min_pct", "label": "最小涨幅%", "type": "float", "default": 2.0, "min": 1.0, "max": 8.0, "step": 0.5},
        ],
        _s_instock_platform_breakout,
        asset_scope="ashare", source_ref="myhhub/stock (InStock · breakthrough_platform.py)",
    ),
    _spec(
        "instock_parking_apron", "停机坪连涨中继（InStock）", "ashare",
        "吸收自 InStock parking_apron.py：放量大阳/涨停突破阶段新高后，连续 3 日高位小实体紧致横盘如停机坪。",
        "T-3 日涨≥surge_pct%创15日新高，T-2~T 全收于锚点上方且实体≤max_body_pct%",
        "大阳突破后完成 3 日高位强势整固",
        "跌破锚点大阳收盘价或下穿 MA10",
        "A 股强势主线龙头连涨二波前夕", "退潮期高位补跌易直接击穿停机坪底部",
        [
            {"key": "surge_pct", "label": "起飞涨幅%", "type": "float", "default": 9.0, "min": 5.0, "max": 19.5, "step": 0.5},
            {"key": "max_body_pct", "label": "整理实体%", "type": "float", "default": 3.5, "min": 1.5, "max": 6.0, "step": 0.5},
        ],
        _s_instock_parking_apron,
        asset_scope="ashare", source_ref="myhhub/stock (InStock · parking_apron.py)",
    ),
    _spec(
        "instock_high_tight_flag", "高而窄的旗形（InStock）", "ashare",
        "吸收自 InStock high_tight_flag.py（欧奈尔经典强牛形态）：前段连阳暴拉后高位窄幅拒绝深回撤。",
        "前24~5日区间涨幅≥min_rally_pct%且含2连强阳 + 近5日守住高点82%以上",
        "爆发后完成高位紧致旗形整理",
        "较旗形高点回撤超 12% 或跌破 MA10",
        "年度主线超级强势股与连板总龙", "绝对高位博弈波动剧烈，需严格控损",
        [
            {"key": "min_rally_pct", "label": "前段涨幅%", "type": "float", "default": 60.0, "min": 30.0, "max": 120.0, "step": 5.0},
            {"key": "surge_pct", "label": "连阳阈值%", "type": "float", "default": 9.0, "min": 5.0, "max": 19.5, "step": 0.5},
        ],
        _s_instock_high_tight_flag,
        asset_scope="ashare", source_ref="myhhub/stock (InStock · high_tight_flag.py)",
    ),
    _spec(
        "instock_keep_increasing", "MA30 阶梯持续上涨（InStock）", "trend",
        "吸收自 InStock keep_increasing.py：中期均线 MA30 在 4 个等距采样点严格阶梯抬头且斜率强劲。",
        "MA30[t-win] < MA30[t-2s] < MA30[t-s] < MA30[t] 且 斜率≥min_slope_pct%",
        "MA30 呈现严格加速阶梯多头",
        "收盘跌破 MA30 或均线拐头向下",
        "机构抱团与行业景气上行趋势", "入场位置偏右侧，急反转时回撤较快",
        [
            {"key": "ma_period", "label": "均线周期", "type": "int", "default": 30, "min": 10, "max": 60},
            {"key": "window", "label": "阶梯跨度", "type": "int", "default": 30, "min": 15, "max": 60},
            {"key": "min_slope_pct", "label": "最小斜率%", "type": "float", "default": 10.0, "min": 3.0, "max": 40.0, "step": 1.0},
        ],
        _s_instock_keep_increasing,
        asset_scope="all", source_ref="myhhub/stock (InStock · keep_increasing.py)",
    ),
    _spec(
        "instock_low_drawdown_rise", "无大幅回撤慢牛（InStock）", "trend",
        "吸收自 InStock low_backtrace_increase.py：近 60 日稳步累积大涨且期间几乎无单日深跌/两日急杀。",
        "window 日累涨≥min_gain_pct% 且 大阴急杀(<-max_drop%/两日<-10%)≤1次",
        "趋势稳健且回撤受控的慢牛标的",
        "跌破 MA20 或单日跌幅超阈值",
        "低回撤趋势中军、红利成长与强势 ETF", "行情剧烈分化时慢牛股也可能补跌",
        [
            {"key": "window", "label": "回溯窗口", "type": "int", "default": 60, "min": 20, "max": 120},
            {"key": "min_gain_pct", "label": "最小涨幅%", "type": "float", "default": 25.0, "min": 10.0, "max": 80.0, "step": 5.0},
            {"key": "max_day_drop", "label": "急跌阈值%", "type": "float", "default": 7.0, "min": 3.0, "max": 12.0, "step": 0.5},
        ],
        _s_instock_low_drawdown_rise,
        asset_scope="all", source_ref="myhhub/stock (InStock · low_backtrace_increase.py)",
    ),
]

STRATEGY_MAP: dict[str, dict[str, Any]] = {s["id"]: s for s in STRATEGY_LIST}


def _preset_comp(
    pid: str,
    name: str,
    mode: str,
    strategy_ids: list[str],
    *,
    asset_scope: str,
    summary: str,
    best_for: str,
    risk_note: str,
    source_ref: str,
    buy_strategy_id: str = "",
    sell_strategy_id: str = "",
    default_period: str = "1d",
) -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "mode": mode,
        "asset_scope": asset_scope,
        "default_period": default_period,
        "strategy_ids": strategy_ids,
        "buy_strategy_id": buy_strategy_id,
        "sell_strategy_id": sell_strategy_id,
        "params_map": {},
        "summary": summary,
        "best_for": best_for,
        "risk_note": risk_note,
        "source_ref": source_ref,
        "is_preset": True,
    }


PRESET_COMPOSITES: list[dict[str, Any]] = [
    _preset_comp(
        "preset_trend_momentum_and",
        "趋势动量双确认",
        "AND",
        ["macd_cross", "supertrend"],
        asset_scope="all",
        summary="MACD 与 SuperTrend 双向共振，过滤单指标震荡假信号，兼顾趋势延续与动态止损。",
        best_for="中线波段主升行情（个股/ETF 通用）",
        risk_note="双确认入场略晚于单指标，急跌反弹初期易踏空",
        source_ref="经典趋势+ATR双过滤组合",
    ),
    _preset_comp(
        "preset_rsrs_macd_ashare",
        "A股 RSRS + MACD 择时共振",
        "AND",
        ["rsrs_timing", "macd_cross"],
        asset_scope="ashare",
        summary="光大金工 RSRS 支撑阻力择时叠加 MACD 动能金叉，显著收敛 A 股下跌周期回撤。",
        best_for="A 股核心蓝筹、指数成分股与趋势中军",
        risk_note="窄幅横盘阶段信号偏少",
        source_ref="光大金工 RSRS × MACD 经典共振",
    ),
    _preset_comp(
        "preset_pullback_chandelier_split",
        "多头低吸 + 吊灯止损",
        "SPLIT",
        ["ma_pullback", "chandelier_exit"],
        asset_scope="ashare",
        summary="上升趋势缩量回踩均线精准低吸，入场后交由 ATR 吊灯止损动态护住主升利润。",
        best_for="A 股高辨识度趋势股回调买点",
        risk_note="趋势末端假企稳可能触发快速止损",
        source_ref="趋势回踩低吸 × ATR 动态跟踪止损",
        buy_strategy_id="ma_pullback",
        sell_strategy_id="chandelier_exit",
    ),
    _preset_comp(
        "preset_breakout_supertrend_split",
        "放量突破 + SuperTrend 持有",
        "SPLIT",
        ["volume_breakout", "supertrend"],
        asset_scope="ashare",
        summary="放量突破前高捕捉起爆点，持有阶段改用 SuperTrend 自适应带宽跟踪，避免过早卖飞。",
        best_for="情绪活跃期主线突破与成长股",
        risk_note="高位放巨量诱多突破存在回撤风险",
        source_ref="放量突破 × SuperTrend 趋势持有",
        buy_strategy_id="volume_breakout",
        sell_strategy_id="supertrend",
    ),
    _preset_comp(
        "preset_limitup_trailing_split",
        "龙回头低吸 + 吊灯防守",
        "SPLIT",
        ["limit_up_pullback", "chandelier_exit"],
        asset_scope="ashare",
        summary="A 股特色涨停首阴/龙回头低吸博弈反抽二波，配合吊灯止损严格截断退潮亏损。",
        best_for="A 股题材核心股短线反抽与二波",
        risk_note="退潮期核按钮或连续一字跌停时风险较大",
        source_ref="A股涨停回调 × 吊灯止损组合",
        buy_strategy_id="limit_up_pullback",
        sell_strategy_id="chandelier_exit",
    ),
    _preset_comp(
        "preset_etf_r2_rsrs_split",
        "ETF 质量动量 + RSRS 防护",
        "SPLIT",
        ["etf_r2_momentum", "etf_rsrs_ma_guard"],
        asset_scope="etf",
        summary="以斜率×R² 筛选走势平滑的强势 ETF 切入，跌破均线且 RSRS 转负时果断空仓避险。",
        best_for="宽基/行业/跨境 ETF 中线趋势配置",
        risk_note="急速 V 型反转初期入场可能略滞后",
        source_ref="聚宽 ETF 质量动量 × RSRS 双护盾",
        buy_strategy_id="etf_r2_momentum",
        sell_strategy_id="etf_rsrs_ma_guard",
    ),
    _preset_comp(
        "preset_etf_reversion_majority",
        "ETF 超跌均值回归投票",
        "MAJORITY",
        ["etf_bias_reversion", "boll_reversion", "rsi_reversion"],
        asset_scope="etf",
        summary="ETF 乖离率、布林带与 RSI 三重超跌指标多数表决（≥2/3 共振），适配无暴雷风险的场内 ETF 低吸高抛。",
        best_for="沪深300/中证500/红利/消费等震荡 ETF",
        risk_note="单边熊市左侧接飞刀需控制仓位与分批节奏",
        source_ref="BIAS + BOLL + RSI 多数表决均值回归",
    ),
    _preset_comp(
        "preset_triple_vote_majority",
        "三维度多数表决（趋势+动量+量价）",
        "MAJORITY",
        ["ma_cross", "kdj_cross", "obv_trend"],
        asset_scope="all",
        summary="横跨趋势（双均线）、动量（KDJ）、资金量能（OBV）三个正交维度，≥2/3 共振才触发买卖。",
        best_for="全市场个股与 ETF 均衡波段交易",
        risk_note="极端快涨快跌时投票确认略有延迟",
        source_ref="趋势+动量+量价三因子多数投票",
    ),
    _preset_comp(
        "preset_t0_vwap_boll_majority",
        "日内做T · 均价线 + 布林RSI + 网格共振",
        "MAJORITY",
        ["t0_vwap_reversion", "t0_boll_rsi_scalp", "t0_atr_grid"],
        asset_scope="all",
        summary="三套分钟级均值回归做T策略多数表决（≥2/3共振），过滤单次毛刺噪声，默认15分底仓T+0验证。",
        best_for="流动性充裕、振幅规律的底仓个股/ETF（15分/5分）",
        risk_note="单边行情下仍需控制T仓比例并结合盘面趋势",
        source_ref="VWAP × BOLL+RSI × ATR 日内做T共振",
        default_period="15m",
    ),
    _preset_comp(
        "preset_t0_orb_vwap_split",
        "日内做T · 早盘箱体低吸 + 均价线高抛",
        "SPLIT",
        ["t0_orb_box", "t0_vwap_reversion"],
        asset_scope="all",
        summary="以早盘区间箱体识别日内强弱买点，以日内均价线偏离回落或尾盘规则执行高抛平T。",
        best_for="早盘波动明确、成交活跃的A股与ETF（15分/5分）",
        risk_note="低波动缩量日可能难以触发有效差价",
        source_ref="早盘ORB箱体 × VWAP高抛做T",
        buy_strategy_id="t0_orb_box",
        sell_strategy_id="t0_vwap_reversion",
        default_period="15m",
    ),
    _preset_comp(
        "preset_instock_platform_chandelier",
        "平台突破 + 吊灯止损（InStock）",
        "SPLIT",
        ["instock_platform_breakout", "chandelier_exit"],
        asset_scope="ashare",
        summary="InStock MA60 窄幅平台放量突破捕捉起爆买点，持仓期交由 ATR 吊灯止损动态护航。",
        best_for="底部/中继平台蓄势完成后的趋势个股",
        risk_note="弱势市假突破易触发止损",
        source_ref="InStock 平台突破 × 吊灯止损",
        buy_strategy_id="instock_platform_breakout",
        sell_strategy_id="chandelier_exit",
    ),
    _preset_comp(
        "preset_instock_steady_bull_and",
        "慢牛稳健共振（MA30阶梯 + 无大幅回撤）",
        "AND",
        ["instock_keep_increasing", "instock_low_drawdown_rise"],
        asset_scope="all",
        summary="双维度筛选 MA30 持续阶梯抬头且近 60 日无大幅回撤的稳健慢牛标的。",
        best_for="趋势核心股、机构重仓与稳健行业 ETF",
        risk_note="属于右侧强势确认，需防趋势末端加速补跌",
        source_ref="InStock MA30阶梯 × 无大幅回撤共振",
    ),
]

PRESET_COMPOSITE_MAP: dict[str, dict[str, Any]] = {c["id"]: c for c in PRESET_COMPOSITES}


def get_public_catalog(db: Database | None = None) -> dict[str, Any]:
    items = []
    for s in STRATEGY_LIST:
        items.append({k: v for k, v in s.items() if k != "fn"})
    customs = list_custom_composites(db) if db is not None else []
    presets = [dict(p) for p in PRESET_COMPOSITES]
    return {
        "ok": True,
        "categories": list(CATEGORIES),
        "strategies": items,
        "preset_composites": presets,
        "custom_composites": customs,
        "total_builtin": len(items),
        "total_preset": len(presets),
        "total_custom": len(customs),
    }


# ==================== 自定义组合持久化 ====================

def list_custom_composites(db: Database) -> list[dict[str, Any]]:
    raw = db.read_state(COMPOSITES_STATE_KEY) or {}
    items = raw.get("items") if isinstance(raw, dict) else []
    return [x for x in (items or []) if isinstance(x, dict) and x.get("id")]


def _normalize_composite_spec(spec: dict[str, Any]) -> dict[str, Any]:
    mode = str(spec.get("mode") or "AND").upper()
    if mode not in ("AND", "OR", "MAJORITY", "SPLIT"):
        raise ValueError(f"不支持的组合模式：{mode}（可选 AND / OR / MAJORITY / SPLIT）")
    name = str(spec.get("name") or "").strip() or f"{mode} 自定义组合"
    if mode == "SPLIT":
        buy_id = str(spec.get("buy_strategy_id") or "").strip()
        sell_id = str(spec.get("sell_strategy_id") or "").strip()
        if buy_id not in STRATEGY_MAP or sell_id not in STRATEGY_MAP:
            raise ValueError("SPLIT 组合模式需要有效的买入策略与卖出策略 ID")
        strategy_ids = list(dict.fromkeys([buy_id, sell_id]))
    else:
        raw_ids = spec.get("strategy_ids") or []
        strategy_ids = [str(x).strip() for x in raw_ids if str(x).strip() in STRATEGY_MAP]
        strategy_ids = list(dict.fromkeys(strategy_ids))
        if len(strategy_ids) < 2:
            raise ValueError(f"{mode} 组合至少需要勾选 2 套内置策略")
        buy_id = ""
        sell_id = ""
    cid = str(spec.get("id") or "").strip() or f"comp_{uuid.uuid4().hex[:8]}"
    params_map = spec.get("params_map") if isinstance(spec.get("params_map"), dict) else {}
    return {
        "id": cid,
        "name": name[:40],
        "mode": mode,
        "strategy_ids": strategy_ids,
        "buy_strategy_id": buy_id,
        "sell_strategy_id": sell_id,
        "params_map": params_map,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def save_custom_composite(db: Database, spec: dict[str, Any]) -> dict[str, Any]:
    clean = _normalize_composite_spec(spec)
    items = list_custom_composites(db)
    updated = False
    for idx, it in enumerate(items):
        if it.get("id") == clean["id"]:
            items[idx] = clean
            updated = True
            break
    if not updated:
        items.insert(0, clean)
    db.save_state(COMPOSITES_STATE_KEY, {"items": items[:50]})
    return {"ok": True, "item": clean, "items": items[:50]}


def delete_custom_composite(db: Database, comp_id: str) -> dict[str, Any]:
    cid = str(comp_id or "").strip()
    items = list_custom_composites(db)
    nxt = [x for x in items if x.get("id") != cid]
    if len(nxt) == len(items):
        return {"ok": False, "error": "未找到该自定义组合"}
    db.save_state(COMPOSITES_STATE_KEY, {"items": nxt})
    return {"ok": True, "items": nxt}


# ==================== 信号评估（单策略 + 组合器） ====================

def evaluate_strategy(bars: list[dict[str, Any]], strategy_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = STRATEGY_MAP.get(strategy_id)
    if not spec:
        raise ValueError(f"未知策略：{strategy_id}")
    res = spec["fn"](bars, params or {})
    return {
        "strategy_id": strategy_id,
        "strategy_name": spec["name"],
        "actions": res["actions"],
        "reasons": res["reasons"],
        "latest_metrics": res.get("latest_metrics") or {},
    }


def evaluate_composite(bars: list[dict[str, Any]], comp: dict[str, Any]) -> dict[str, Any]:
    clean = _normalize_composite_spec(comp)
    mode = clean["mode"]
    n = len(bars)
    actions, reasons = _blank(n)
    sub_results: list[dict[str, Any]] = []
    for sid in clean["strategy_ids"]:
        sp = clean["params_map"].get(sid) if isinstance(clean["params_map"].get(sid), dict) else {}
        sub_results.append(evaluate_strategy(bars, sid, sp))

    by_id = {sr["strategy_id"]: sr for sr in sub_results}
    m = len(sub_results)

    if mode == "SPLIT":
        bsr = by_id[clean["buy_strategy_id"]]
        ssr = by_id[clean["sell_strategy_id"]]
        for i in range(n):
            if bsr["actions"][i] == 1:
                actions[i] = 1
                reasons[i] = f"买入条件({bsr['strategy_name']})：{bsr['reasons'][i]}"
            elif ssr["actions"][i] == -1:
                actions[i] = -1
                reasons[i] = f"卖出条件({ssr['strategy_name']})：{ssr['reasons'][i]}"
    else:
        states = [0] * m
        for i in range(n):
            prev_bull = sum(1 for x in states if x == 1)
            prev_bear = sum(1 for x in states if x == -1)
            for k, sr in enumerate(sub_results):
                act = sr["actions"][i]
                if act != 0:
                    states[k] = act
            cur_bull = sum(1 for x in states if x == 1)
            cur_bear = sum(1 for x in states if x == -1)
            buy_hits = [sr for sr in sub_results if sr["actions"][i] == 1]
            sell_hits = [sr for sr in sub_results if sr["actions"][i] == -1]
            if mode == "AND":
                if cur_bull == m and prev_bull < m:
                    actions[i] = 1
                    names = "；".join(x["strategy_name"] for x in sub_results)
                    reasons[i] = f"AND 全票共振买入({m}/{m})：{names}"
                elif sell_hits:
                    actions[i] = -1
                    names = "；".join(x["strategy_name"] for x in sell_hits)
                    reasons[i] = f"AND 任一转空卖出({len(sell_hits)}/{m})：{names}"
            elif mode == "OR":
                if buy_hits:
                    actions[i] = 1
                    names = "；".join(x["strategy_name"] for x in buy_hits)
                    reasons[i] = f"OR 触发买入({len(buy_hits)}/{m})：{names}"
                elif sell_hits and cur_bear * 2 >= m:
                    actions[i] = -1
                    names = "；".join(x["strategy_name"] for x in sell_hits)
                    reasons[i] = f"OR 触发卖出({cur_bear}/{m})：{names}"
            elif mode == "MAJORITY":
                if cur_bull > m / 2.0 and prev_bull <= m / 2.0:
                    actions[i] = 1
                    names = "；".join(sub_results[k]["strategy_name"] for k in range(m) if states[k] == 1)
                    reasons[i] = f"多数投票共振买入({cur_bull}/{m})：{names}"
                elif cur_bear > m / 2.0 and prev_bear <= m / 2.0:
                    actions[i] = -1
                    names = "；".join(sub_results[k]["strategy_name"] for k in range(m) if states[k] == -1)
                    reasons[i] = f"多数投票共振卖出({cur_bear}/{m})：{names}"

    merged_metrics: dict[str, Any] = {}
    for sr in sub_results:
        for k, v in (sr.get("latest_metrics") or {}).items():
            merged_metrics[f"{sr['strategy_name'].split('（')[0]}·{k}"] = v
    return {
        "strategy_id": clean["id"],
        "strategy_name": clean["name"],
        "mode": mode,
        "actions": actions,
        "reasons": reasons,
        "latest_metrics": merged_metrics,
        "sub_signals": [
            {
                "id": sr["strategy_id"],
                "name": sr["strategy_name"],
                "latest_action": sr["actions"][-1] if sr["actions"] else 0,
                "latest_reason": next((x for x in reversed(sr["reasons"]) if x), ""),
            }
            for sr in sub_results
        ],
    }


def _resolve_and_eval(
    db: Database | None,
    bars: list[dict[str, Any]],
    strategy_id: str,
    params: dict[str, Any] | None = None,
    composite: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if composite:
        return evaluate_composite(bars, composite)
    if strategy_id in STRATEGY_MAP:
        return evaluate_strategy(bars, strategy_id, params)
    if strategy_id in PRESET_COMPOSITE_MAP:
        return evaluate_composite(bars, PRESET_COMPOSITE_MAP[strategy_id])
    if db is not None:
        for c in list_custom_composites(db):
            if c.get("id") == strategy_id:
                return evaluate_composite(bars, c)
    raise ValueError(f"未找到策略或组合：{strategy_id}")


# ==================== A 股本土化回测引擎 ====================

def _is_limit_board(bar: dict[str, Any], prev_close: float, is_etf: bool) -> tuple[bool, bool]:
    """估算一字涨停/一字跌停（近似：最高==最低 且 涨跌幅达到板幅附近）。"""
    if prev_close <= 0:
        return False, False
    h = float(bar.get("high") or 0.0)
    l = float(bar.get("low") or 0.0)
    c = float(bar.get("close") or 0.0)
    if h <= 0 or l <= 0 or abs(h - l) > 1e-6:
        return False, False
    pct = (c - prev_close) / prev_close * 100.0
    th = 9.6 if not is_etf else 9.6
    return pct >= th, pct <= -th


def run_backtest_on_bars(
    bars: list[dict[str, Any]],
    eval_res: dict[str, Any],
    *,
    is_etf: bool = False,
    period: str = "1d",
    initial_cash: float = 100_000.0,
    execution_timing: str = "next_open",
    t_plus_1: bool = True,
    check_limit_board: bool = True,
    fee_rate: float | None = None,
    stamp_duty: float | None = None,
) -> dict[str, Any]:
    n = len(bars)
    actions = eval_res["actions"]
    reasons = eval_res["reasons"]
    if n < 5:
        return {"ok": False, "error": "K 线数量不足，无法回测"}

    timing = "close" if str(execution_timing).lower() == "close" else "next_open"
    eff_fee = (0.0001 if is_etf else 0.00025) if fee_rate is None else float(fee_rate)
    eff_stamp = (0.0 if is_etf else 0.0005) if stamp_duty is None else float(stamp_duty)
    is_daily = period in ("1d", "1w", "1mo")

    cash = float(initial_cash)
    shares = 0.0
    entry_price = 0.0
    entry_idx = -1
    entry_date = ""
    entry_reason = ""

    pending_action = 0
    pending_reason = ""

    trades: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []

    base_close = float(bars[0]["close"])
    peak_eq = cash
    max_dd = 0.0

    def _exec_buy(i: int, price: float, reason: str) -> None:
        nonlocal cash, shares, entry_price, entry_idx, entry_date, entry_reason
        if shares > 0 or price <= 0 or cash <= 0:
            return
        if check_limit_board and is_daily and i > 0:
            up_lim, _ = _is_limit_board(bars[i], float(bars[i - 1]["close"]), is_etf)
            if up_lim:
                return
        # 预留手续费全仓模拟（整数股 100 股一手）
        max_shares = int(cash / (price * (1.0 + eff_fee)) // 100) * 100
        if max_shares <= 0:
            return
        gross = max_shares * price
        fee = gross * eff_fee
        cash -= gross + fee
        shares = float(max_shares)
        entry_price = price
        entry_idx = i
        entry_date = str(bars[i]["time"])
        entry_reason = reason
        markers.append(
            {
                "time": str(bars[i]["time"]),
                "position": "belowBar",
                "color": "#e11d48",
                "shape": "arrowUp",
                "text": "买",
            }
        )

    def _exec_sell(i: int, price: float, reason: str) -> None:
        nonlocal cash, shares, entry_price, entry_idx, entry_date, entry_reason
        if shares <= 0 or price <= 0:
            return
        cur_day = str(bars[i]["time"])[:10]
        if t_plus_1 and cur_day <= entry_date[:10]:
            return
        if check_limit_board and is_daily and i > 0:
            _, dn_lim = _is_limit_board(bars[i], float(bars[i - 1]["close"]), is_etf)
            if dn_lim:
                return
        gross = shares * price
        fee = gross * (eff_fee + eff_stamp)
        cash += gross - fee
        cost = shares * entry_price * (1.0 + eff_fee)
        pnl = (gross - fee) - cost
        pnl_pct = pnl / cost * 100.0 if cost > 0 else 0.0
        trades.append(
            {
                "entry_time": entry_date,
                "exit_time": str(bars[i]["time"]),
                "entry_price": round(entry_price, 3 if is_etf else 2),
                "exit_price": round(price, 3 if is_etf else 2),
                "shares": int(shares),
                "pnl_yuan": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
                "hold_bars": max(1, i - entry_idx),
                "entry_reason": entry_reason,
                "exit_reason": reason,
                "open": False,
            }
        )
        markers.append(
            {
                "time": str(bars[i]["time"]),
                "position": "aboveBar",
                "color": "#059669",
                "shape": "arrowDown",
                "text": "卖",
            }
        )
        shares = 0.0
        entry_price = 0.0
        entry_idx = -1
        entry_date = ""
        entry_reason = ""

    for i in range(n):
        b = bars[i]
        o_price = float(b["open"])
        c_price = float(b["close"])

        if timing == "next_open" and pending_action != 0:
            if pending_action == 1:
                _exec_buy(i, o_price, pending_reason)
            elif pending_action == -1:
                _exec_sell(i, o_price, pending_reason)
            pending_action = 0
            pending_reason = ""

        sig = int(actions[i]) if i < len(actions) else 0
        rsn = reasons[i] if i < len(reasons) else ""
        if sig != 0:
            if timing == "close":
                if sig == 1:
                    _exec_buy(i, c_price, rsn)
                elif sig == -1:
                    _exec_sell(i, c_price, rsn)
            else:
                if i < n - 1:
                    pending_action = sig
                    pending_reason = rsn

        eq = cash + shares * c_price
        if eq > peak_eq:
            peak_eq = eq
        dd = (peak_eq - eq) / peak_eq * 100.0 if peak_eq > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
        bh_eq = initial_cash * (c_price / base_close) if base_close > 0 else initial_cash
        equity_curve.append(
            {
                "time": str(b["time"]),
                "strategy_pct": round((eq / initial_cash - 1.0) * 100.0, 2),
                "benchmark_pct": round((bh_eq / initial_cash - 1.0) * 100.0, 2),
                "equity": round(eq, 2),
            }
        )

    final_eq = cash + shares * float(bars[-1]["close"])
    if shares > 0:
        last_p = float(bars[-1]["close"])
        cost = shares * entry_price * (1.0 + eff_fee)
        est_net = shares * last_p * (1.0 - eff_fee - eff_stamp)
        pnl = est_net - cost
        trades.append(
            {
                "entry_time": entry_date,
                "exit_time": "持仓中",
                "entry_price": round(entry_price, 3 if is_etf else 2),
                "exit_price": round(last_p, 3 if is_etf else 2),
                "shares": int(shares),
                "pnl_yuan": round(pnl, 2),
                "pnl_pct": round(pnl / cost * 100.0, 2) if cost > 0 else 0.0,
                "hold_bars": max(1, (n - 1) - entry_idx),
                "entry_reason": entry_reason,
                "exit_reason": "期末未平仓浮盈/浮亏",
                "open": True,
            }
        )

    closed = [t for t in trades if not t.get("open")]
    wins = [t for t in closed if t["pnl_yuan"] > 0]
    losses = [t for t in closed if t["pnl_yuan"] <= 0]
    gross_win = sum(t["pnl_yuan"] for t in wins)
    gross_loss = abs(sum(t["pnl_yuan"] for t in losses))
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    win_rate = round(len(wins) / len(closed) * 100.0, 1) if closed else 0.0
    avg_hold = round(sum(t["hold_bars"] for t in closed) / len(closed), 1) if closed else 0.0

    # Sharpe / Sortino（年化因子）
    ann_factor = {"1d": 252.0, "1w": 52.0, "60m": 252.0 * 4.0, "30m": 252.0 * 8.0, "15m": 252.0 * 16.0, "5m": 252.0 * 48.0}.get(period, 252.0)
    eq_vals = [x["equity"] for x in equity_curve]
    rets = [(eq_vals[i] / eq_vals[i - 1] - 1.0) for i in range(1, len(eq_vals)) if eq_vals[i - 1] > 0]
    if len(rets) >= 5:
        mean_r = sum(rets) / len(rets)
        var_r = sum((x - mean_r) ** 2 for x in rets) / len(rets)
        std_r = math.sqrt(var_r)
        down_r = [min(0.0, x) for x in rets]
        down_std = math.sqrt(sum(x ** 2 for x in down_r) / len(down_r))
        sharpe = round(mean_r / std_r * math.sqrt(ann_factor), 2) if std_r > 1e-12 else 0.0
        sortino = round(mean_r / down_std * math.sqrt(ann_factor), 2) if down_std > 1e-12 else 0.0
    else:
        sharpe = 0.0
        sortino = 0.0

    total_ret = (final_eq / initial_cash - 1.0) * 100.0
    bh_ret = (float(bars[-1]["close"]) / base_close - 1.0) * 100.0 if base_close > 0 else 0.0
    years = max(len(bars) / ann_factor, 1.0 / 12.0)
    ann_ret = ((final_eq / initial_cash) ** (1.0 / years) - 1.0) * 100.0 if final_eq > 0 else -100.0

    latest_idx = next((i for i in range(n - 1, -1, -1) if actions[i] != 0), -1)
    latest_action = int(actions[-1]) if n > 0 else 0
    latest_reason = reasons[-1] if (n > 0 and reasons[-1]) else (
        f"最近触发({bars[latest_idx]['time']})：{reasons[latest_idx]}" if latest_idx >= 0 else "样本期内暂无触发"
    )

    return {
        "ok": True,
        "strategy_id": eval_res.get("strategy_id"),
        "strategy_name": eval_res.get("strategy_name"),
        "execution_timing": timing,
        "t_plus_1": bool(t_plus_1),
        "metrics": {
            "total_return_pct": round(total_ret, 2),
            "buy_hold_return_pct": round(bh_ret, 2),
            "excess_return_pct": round(total_ret - bh_ret, 2),
            "annualized_return_pct": round(ann_ret, 2),
            "max_drawdown_pct": round(max_dd, 2),
            "win_rate_pct": win_rate,
            "profit_factor": profit_factor,
            "sharpe_ratio": sharpe,
            "sortino_ratio": sortino,
            "trade_count": len(closed),
            "win_trades": len(wins),
            "loss_trades": len(losses),
            "avg_hold_days": avg_hold,
            "final_equity": round(final_eq, 2),
            "current_signal": latest_action,
            "last_signal_action": int(actions[latest_idx]) if latest_idx >= 0 else 0,
            "last_signal_time": str(bars[latest_idx]["time"]) if latest_idx >= 0 else "",
            "latest_reason": latest_reason,
            "latest_metrics": eval_res.get("latest_metrics") or {},
        },
        "sub_signals": eval_res.get("sub_signals") or [],
        "equity_curve": equity_curve,
        "markers": markers,
        "trades": trades,
    }


def backtest_symbol(
    db: Database,
    code: str,
    strategy_id: str,
    *,
    period: str = "1d",
    limit: int = 320,
    params: dict[str, Any] | None = None,
    composite: dict[str, Any] | None = None,
    execution_timing: str = "next_open",
    t_plus_1: bool = True,
    initial_cash: float = 100_000.0,
) -> dict[str, Any]:
    norm_code = normalize_code(code)
    p = period if period in VALID_PERIODS else "1d"
    safe_lim = max(60, min(int(limit or 240), 480))
    kd = fetch_klines(db, norm_code, period=p, limit=safe_lim)
    bars = kd.get("bars") or []
    eval_res = _resolve_and_eval(db, bars, strategy_id, params=params, composite=composite)
    bt = run_backtest_on_bars(
        bars,
        eval_res,
        is_etf=bool(kd.get("is_etf", is_etf_code(norm_code))),
        period=p,
        initial_cash=initial_cash,
        execution_timing=execution_timing,
        t_plus_1=t_plus_1,
    )
    if not bt.get("ok"):
        return bt
    bt.update(
        {
            "code": norm_code,
            "name": str(kd.get("name") or norm_code),
            "is_etf": bool(kd.get("is_etf", is_etf_code(norm_code))),
            "period": p,
            "bar_count": len(bars),
            "start_date": str(bars[0]["time"]) if bars else "",
            "end_date": str(bars[-1]["time"]) if bars else "",
            "source": str(kd.get("source") or ""),
            "bars": bars,
        }
    )
    return bt


def compare_strategies_for_symbol(
    db: Database,
    code: str,
    *,
    period: str = "1d",
    limit: int = 320,
    execution_timing: str = "next_open",
    t_plus_1: bool = True,
) -> dict[str, Any]:
    norm_code = normalize_code(code)
    p = period if period in VALID_PERIODS else "1d"
    kd = fetch_klines(db, norm_code, period=p, limit=max(80, min(int(limit or 240), 480)))
    bars = kd.get("bars") or []
    if len(bars) < 20:
        return {"ok": False, "error": f"{norm_code} K 线样本不足，无法横向 PK"}
    etf = bool(kd.get("is_etf", is_etf_code(norm_code)))

    rows: list[dict[str, Any]] = []
    for s in STRATEGY_LIST:
        er = evaluate_strategy(bars, s["id"], {})
        bt = run_backtest_on_bars(bars, er, is_etf=etf, period=p, execution_timing=execution_timing, t_plus_1=t_plus_1)
        if not bt.get("ok"):
            continue
        m = bt["metrics"]
        rows.append(
            {
                "id": s["id"],
                "name": s["name"],
                "category": s["category"],
                "category_label": s["category_label"],
                "is_custom": False,
                **m,
            }
        )
    for c in PRESET_COMPOSITES:
        try:
            er = evaluate_composite(bars, c)
            bt = run_backtest_on_bars(bars, er, is_etf=etf, period=p, execution_timing=execution_timing, t_plus_1=t_plus_1)
            if not bt.get("ok"):
                continue
            rows.append(
                {
                    "id": c["id"],
                    "name": f"[精选] {c['name']}",
                    "category": "preset",
                    "category_label": f"精选组合 · {c['mode']}",
                    "is_preset": True,
                    "is_custom": False,
                    **bt["metrics"],
                }
            )
        except Exception:
            continue
    for c in list_custom_composites(db):
        try:
            er = evaluate_composite(bars, c)
            bt = run_backtest_on_bars(bars, er, is_etf=etf, period=p, execution_timing=execution_timing, t_plus_1=t_plus_1)
            if not bt.get("ok"):
                continue
            rows.append(
                {
                    "id": c["id"],
                    "name": f"[组合] {c['name']}",
                    "category": "custom",
                    "category_label": f"组合 · {c['mode']}",
                    "is_custom": True,
                    **bt["metrics"],
                }
            )
        except Exception:
            continue

    rows.sort(key=lambda x: x["total_return_pct"], reverse=True)
    bh = rows[0]["buy_hold_return_pct"] if rows else 0.0
    return {
        "ok": True,
        "code": norm_code,
        "name": str(kd.get("name") or norm_code),
        "is_etf": etf,
        "period": p,
        "bar_count": len(bars),
        "start_date": str(bars[0]["time"]),
        "end_date": str(bars[-1]["time"]),
        "buy_hold_return_pct": bh,
        "execution_timing": execution_timing,
        "rows": rows,
    }


def _resolve_scan_universe(
    db: Database,
    universe: str,
    custom_codes: list[str] | None = None,
    scan_limit: int = 80,
) -> tuple[str, list[dict[str, str]], int]:
    """解析真实扫描范围（彻底移除硬编码核心 ETF 与热股预设）。

    支持 all_market（全部：A股 + ETF）、all_ashare、all_etf、watchlist、custom。
    返回 (范围标签, 待扫描目标列表, 全市场快照原始总数)。
    """
    u = str(universe or "all_market").lower()
    cap = max(10, min(int(scan_limit or 80), 240))

    def _load_scope_rows(scope: str) -> tuple[list[dict[str, Any]], int]:
        from . import market_snapshot as ms
        snap = ms.fetch_market_snapshot(db, scope=scope, force_refresh=False)
        rows = snap.get("rows") or []
        if not rows and snap.get("last_complete_meta"):
            cached = db.get_kline_cache(ms._COMPLETE_KEY.format(scope=scope))
            if cached and isinstance(cached[0], dict):
                rows = cached[0].get("rows") or []
        total = len(rows)
        valid: list[dict[str, Any]] = []
        for r in rows:
            code = normalize_code(str(r.get("code") or ""))
            name = str(r.get("name") or code).strip()
            price = float(r.get("price") or 0.0)
            vol = r.get("volume")
            if len(code) != 6 or not code.isdigit() or price <= 0:
                continue
            if r.get("suspended") or (vol is not None and float(vol) <= 0):
                continue
            if scope == "ashare" and ("ST" in name.upper() or "退" in name):
                continue
            valid.append({"code": code, "name": name, "amount": float(r.get("amount") or 0.0)})
        valid.sort(key=lambda x: x["amount"], reverse=True)
        return valid, total

    if u in ("all_market", "all"):
        with ThreadPoolExecutor(max_workers=2) as ex:
            fa = ex.submit(_load_scope_rows, "ashare")
            fe = ex.submit(_load_scope_rows, "etf")
            valid_a, total_a = fa.result()
            valid_e, total_e = fe.result()
        market_total = total_a + total_e
        etf_cap = min(len(valid_e), max(10, cap // 4)) if valid_a else min(len(valid_e), cap)
        ashare_cap = min(len(valid_a), max(0, cap - etf_cap))
        if ashare_cap < max(0, cap - etf_cap):
            etf_cap = min(len(valid_e), cap - ashare_cap)
        merged: list[dict[str, Any]] = []
        seen_m: set[str] = set()
        for item in valid_a[:ashare_cap] + valid_e[:etf_cap]:
            if item["code"] not in seen_m:
                seen_m.add(item["code"])
                merged.append(item)
        merged.sort(key=lambda x: x["amount"], reverse=True)
        chosen = [{"code": x["code"], "name": x["name"]} for x in merged[:cap]]
        label = (
            f"全部（A股 + ETF）· 活跃前 {len(chosen)} / {market_total}"
            if market_total
            else "全部（A股 + ETF）（暂无快照）"
        )
        return label, chosen, market_total

    if u in ("all_ashare", "all_etf"):
        scope = "etf" if u == "all_etf" else "ashare"
        scope_label = "全市场 ETF" if scope == "etf" else "全市场 A 股"
        valid, market_total = _load_scope_rows(scope)
        chosen = [{"code": x["code"], "name": x["name"]} for x in valid[:cap]]
        label = f"{scope_label} · 成交额前 {len(chosen)} / {market_total}" if market_total else f"{scope_label}（暂无快照）"
        return label, chosen, market_total

    if u == "custom":
        cleaned: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in (custom_codes or []):
            c = normalize_code(raw)
            if len(c) == 6 and c.isdigit() and c not in seen:
                seen.add(c)
                cleaned.append({"code": c, "name": c})
        return f"自定义代码 ({len(cleaned)})", cleaned[:cap], len(cleaned)

    wl = db.list_watchlist()
    if not wl:
        wl = list(DEFAULT_WATCHLIST)
    targets = [{"code": x["code"], "name": x["name"]} for x in wl]
    return f"我的自选 ({len(targets)})", targets, len(targets)


def scan_market_with_strategy(
    db: Database,
    strategy_id: str,
    *,
    universe: str = "all_ashare",
    custom_codes: list[str] | None = None,
    params: dict[str, Any] | None = None,
    composite: dict[str, Any] | None = None,
    signal_filter: str = "all",
    lookback_days: int = 5,
    period: str = "1d",
    scan_limit: int = 80,
) -> dict[str, Any]:
    u_label, targets, market_total = _resolve_scan_universe(db, universe, custom_codes, scan_limit=scan_limit)
    if not targets:
        return {"ok": False, "error": f"{u_label} 暂无可用标的，请稍后重试或切换扫描范围"}

    safe_lb = max(1, min(int(lookback_days or 5), 30))
    p = period if period in VALID_PERIODS else "1d"

    custom_map = {str(c.get("id")): c for c in list_custom_composites(db)}
    if not composite and strategy_id not in STRATEGY_MAP and strategy_id not in PRESET_COMPOSITE_MAP and strategy_id not in custom_map:
        return {"ok": False, "error": f"未找到策略：{strategy_id}"}

    def _scan_one(item: dict[str, str]) -> dict[str, Any] | None:
        code = item["code"]
        try:
            kd = fetch_klines(db, code, period=p, limit=240)
            bars = kd.get("bars") or []
            if len(bars) < 25:
                return None
            etf = bool(kd.get("is_etf", is_etf_code(code)))
            er = _resolve_and_eval(db, bars, strategy_id, params=params, composite=composite)
            bt = run_backtest_on_bars(bars, er, is_etf=etf, period=p, execution_timing="next_open", t_plus_1=True)
            acts = er["actions"]
            rsns = er["reasons"]
            recent_idx = -1
            for idx in range(len(acts) - 1, max(-1, len(acts) - 1 - safe_lb), -1):
                if acts[idx] != 0:
                    recent_idx = idx
                    break
            sig = int(acts[recent_idx]) if recent_idx >= 0 else 0
            sig_time = str(bars[recent_idx]["time"]) if recent_idx >= 0 else ""
            sig_reason = rsns[recent_idx] if recent_idx >= 0 else f"近{safe_lb}根未触发新信号"
            last_c = float(bars[-1]["close"])
            prev_c = float(bars[-2]["close"]) if len(bars) >= 2 else last_c
            pct = (last_c - prev_c) / prev_c * 100.0 if prev_c > 0 else 0.0
            m = bt.get("metrics") or {}
            return {
                "code": code,
                "name": str(kd.get("name") or item["name"] or code),
                "is_etf": etf,
                "price": round(last_c, 3 if etf else 2),
                "pct": round(pct, 2),
                "signal": sig,
                "signal_label": "买入信号" if sig == 1 else ("卖出信号" if sig == -1 else "观望"),
                "signal_time": sig_time,
                "reason": sig_reason,
                "latest_metrics": er.get("latest_metrics") or {},
                "bt_return_pct": m.get("total_return_pct", 0.0),
                "bt_win_rate_pct": m.get("win_rate_pct", 0.0),
                "bt_max_dd_pct": m.get("max_drawdown_pct", 0.0),
            }
        except Exception:
            return None

    scanned_all: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(_scan_one, targets):
            if res is not None:
                scanned_all.append(res)

    buy_cnt = sum(1 for x in scanned_all if x["signal"] == 1)
    sell_cnt = sum(1 for x in scanned_all if x["signal"] == -1)
    hold_cnt = len(scanned_all) - buy_cnt - sell_cnt

    sf = str(signal_filter or "all").lower()
    if sf == "buy":
        filtered = [x for x in scanned_all if x["signal"] == 1]
    elif sf == "sell":
        filtered = [x for x in scanned_all if x["signal"] == -1]
    else:
        filtered = list(scanned_all)
    filtered.sort(key=lambda x: (0 if x["signal"] == 1 else (1 if x["signal"] == -1 else 2), -float(x["bt_return_pct"] or 0.0)))

    st_name = (
        (composite.get("name") if composite else None)
        or (STRATEGY_MAP.get(strategy_id) or {}).get("name")
        or (PRESET_COMPOSITE_MAP.get(strategy_id) or {}).get("name")
        or (custom_map.get(strategy_id) or {}).get("name")
        or strategy_id
    )
    return {
        "ok": True,
        "strategy_id": strategy_id,
        "strategy_name": st_name,
        "universe": universe,
        "universe_label": u_label,
        "period": p,
        "lookback_days": safe_lb,
        "signal_filter": sf,
        "funnel": {
            "market_total": market_total,
            "total_candidates": len(targets),
            "valid_bars": len(scanned_all),
            "buy_count": buy_cnt,
            "sell_count": sell_cnt,
            "hold_count": hold_cnt,
            "shown_count": len(filtered),
        },
        "items": filtered,
        "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
