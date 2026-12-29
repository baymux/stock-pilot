# -*- coding: utf-8 -*-
from __future__ import annotations

"""策略选股实验室引擎（v6.8，纯 Python 3.9 标准库）。

提供：
  1. 8 套内置技术指标与小资金预设策略（PRESET_STRATEGIES）
  2. 4 步可视化漏斗选股工作流（候选汇聚 → 行情/风控/预算初筛 → 指标/多策略共振 → AI 复核/综合排序留精）
  3. 完整运行过程与淘汰样本 SQLite 留档（selection:funnel_runs，保留最近 30 条）
  4. 选股组合真实前复权日线等权历史回测（对比沪深300 510300，含费率扣除、净值曲线、回撤、胜率与单票明细）
"""

from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
from typing import Any
from uuid import uuid4

from . import auto_watch, calendar_cn as cal, hot_center, llm, market, market_snapshot, selection_pool, theme_radar
from .chanlun import analyze_chanlun
from .config import calc_fee, calc_min_lot_cost, is_etf_code, normalize_code
from .indicators import compute_indicators
from .strategy import evaluate_stock

FUNNEL_RUNS_KEY = "selection:funnel_runs"
KEEP_RUNS = 30


PRESET_STRATEGIES: list[dict[str, Any]] = [
    {
        "id": "ma_pullback",
        "name": "均线多头回踩",
        "category": "趋势低吸",
        "tone": "buy",
        "desc": "MA5 > MA20 ≥ MA60，股价回踩 20 日生命线附近且不追高",
        "params_hint": "MA多头 · 乖离 -2.5%~+4.5%",
        "recommended_filters": {"ma_mode": "bull", "max_pct_5d": 12},
    },
    {
        "id": "macd_golden",
        "name": "MACD 金叉放量",
        "category": "动量启动",
        "tone": "info",
        "desc": "DIF > DEA 且红柱放大或近 3 日金叉，配合量比 ≥ 1.0",
        "params_hint": "MACD金叉 · 量比 ≥ 1.0",
        "recommended_filters": {"macd_mode": "golden", "min_vol_ratio": 1.0},
    },
    {
        "id": "rsi_kdj_oversold",
        "name": "RSI/KDJ 超卖拐头",
        "category": "反转低吸",
        "tone": "buy",
        "desc": "RSI14 ≤ 46 或 KDJ 低位金叉/J 值拐头向上，博弈超跌修复",
        "params_hint": "RSI14 ≤ 46 或 KDJ低位金叉",
        "recommended_filters": {"max_rsi14": 50},
    },
    {
        "id": "boll_support",
        "name": "布林带支撑低吸",
        "category": "均值回归",
        "tone": "info",
        "desc": "收盘价落在布林下轨至中轨附近，未出现破位大跌",
        "params_hint": "BOLL 下轨~中轨支撑",
        "recommended_filters": {"max_pct_5d": 6},
    },
    {
        "id": "breakout_20d",
        "name": "放量突破 20 日平台",
        "category": "短线突破",
        "tone": "warn",
        "desc": "逼近或突破前 20 日高点，量比 ≥ 1.2 且 5 日未透支",
        "params_hint": "突破20日高点 · 量比 ≥ 1.2",
        "recommended_filters": {"min_vol_ratio": 1.2, "max_pct_5d": 16},
    },
    {
        "id": "dividend_low_vol",
        "name": "低波稳健趋势",
        "category": "防守稳健",
        "tone": "good",
        "desc": "20 日年化波动率 ≤ 32% 且站稳 20 日线附近，适合震荡防守",
        "params_hint": "波动率 ≤ 32% · ≥ MA20",
        "recommended_filters": {"ma_mode": "above20"},
    },
    {
        "id": "small_budget_momentum",
        "name": "小资金低价动量",
        "category": "预算优选",
        "tone": "good",
        "desc": "1 手含费成本在预算内，5 日温和上涨 0.5%~12% 且在 MA20 上方",
        "params_hint": "1手 ≤ 预算 · 5日 +0.5%~+12%",
        "recommended_filters": {"affordable_only": True, "min_pct_5d": 0.5, "max_pct_5d": 12},
    },
    {
        "id": "chanlun_resonance",
        "name": "缠论与多指标共振",
        "category": "综合共振",
        "tone": "info",
        "desc": "缠论出现买点信号（一买/二买/三买）或趋势/动能/量价多项共振偏多",
        "params_hint": "缠论买点 或 多头指标 ≥ 4项",
        "recommended_filters": {"exclude_veto": True},
    },
]

_PRESET_MAP = {p["id"]: p for p in PRESET_STRATEGIES}


def _sf(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return default if not math.isfinite(f) else f
    except (TypeError, ValueError):
        return default


def _compute_rsi_last(closes: list[float], period: int = 6) -> float | None:
    if len(closes) < period + 2:
        return None
    gains = []
    losses = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l <= 1e-12:
        return 100.0 if avg_g > 0 else 50.0
    return round(100.0 - 100.0 / (1.0 + avg_g / avg_l), 2)


def _compute_volatility_20d(closes: list[float]) -> float:
    if len(closes) < 22:
        return 0.0
    rets = []
    for i in range(len(closes) - 20, len(closes)):
        prev = closes[i - 1]
        if prev > 0:
            rets.append((closes[i] - prev) / prev)
    if len(rets) < 10:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / len(rets)
    return round(math.sqrt(var) * math.sqrt(252.0) * 100.0, 1)


def _collect_universe(db, *, limit: int = 65) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """多源汇聚候选池（纯本地缓存优先，无耗时网络阻塞）。"""
    merged: dict[str, dict[str, Any]] = {}
    breakdown: dict[str, int] = {}

    def _add(code_raw: Any, name_raw: Any, source_tag: str, *, is_etf: bool | None = None) -> None:
        c = normalize_code(str(code_raw or ""))
        if not c or len(c) != 6 or not c.isdigit():
            return
        etf_flag = is_etf_code(c) if is_etf is None else bool(is_etf)
        nm = str(name_raw or c).strip() or c
        if c not in merged:
            merged[c] = {"code": c, "name": nm, "is_etf": etf_flag, "sources": [source_tag]}
        else:
            if source_tag not in merged[c]["sources"]:
                merged[c]["sources"].append(source_tag)
            if merged[c]["name"] == c and nm != c:
                merged[c]["name"] = nm

    # 1. 核心池（ETF + 低价蓝筹 + 默认）
    cnt_core = 0
    for c, m in auto_watch.POOL.items():
        _add(c, m.get("name"), "核心池", is_etf=bool(m.get("is_etf")))
        cnt_core += 1
    breakdown["核心池"] = cnt_core

    # 2. 我的自选
    cnt_wl = 0
    try:
        for w in db.list_watchlist() or []:
            _add(w.get("code"), w.get("name"), "我的自选", is_etf=bool(w.get("is_etf")))
            cnt_wl += 1
    except Exception:
        pass
    breakdown["我的自选"] = cnt_wl

    # 3. 统一选股池
    cnt_pool = 0
    try:
        pruned = selection_pool.get_pruned(db) or {}
        rows = ((db.read_state(selection_pool.LATEST) or {}).get("rows") or [])
        for r in rows[:25]:
            c = normalize_code(str(r.get("code") or ""))
            if not c or c in pruned:
                continue
            _add(c, r.get("name"), "统一选股池", is_etf=bool(r.get("is_etf")))
            cnt_pool += 1
    except Exception:
        pass
    breakdown["统一选股池"] = cnt_pool

    # 4. AI 推荐记录
    cnt_ai = 0
    try:
        seen_ai: set[str] = set()
        for pk in db.list_prompt_stock_picks(limit=30) or []:
            c = normalize_code(str(pk.get("code") or ""))
            if not c or c in seen_ai:
                continue
            seen_ai.add(c)
            _add(c, pk.get("name"), "AI推荐记录")
            cnt_ai += 1
            if cnt_ai >= 15:
                break
    except Exception:
        pass
    breakdown["AI推荐记录"] = cnt_ai

    # 5. 趋势题材主线龙头
    cnt_th = 0
    try:
        tsig = theme_radar.get_pipeline_theme_signals(db, limit=5) or {}
        for ld in tsig.get("leaders") or []:
            tname = str(ld.get("theme") or "主线").strip()
            _add(ld.get("code"), ld.get("name"), f"题材:{tname}")
            cnt_th += 1
    except Exception:
        pass
    breakdown["趋势题材龙头"] = cnt_th

    # 6. 同花顺热股（走缓存）
    cnt_hot = 0
    try:
        hot = hot_center.fetch_hot_stocks_cn(limit=15, refresh=False) or {}
        for it in (hot.get("items") or [])[:15]:
            _add(it.get("code"), it.get("name"), "热股榜")
            cnt_hot += 1
    except Exception:
        pass
    breakdown["热股榜"] = cnt_hot

    # 优先保留多源共振标的
    ordered = sorted(merged.values(), key=lambda x: (-len(x["sources"]), x["code"]))[: max(10, int(limit))]
    return ordered, breakdown


def _build_metrics_snapshot(
    code: str,
    name: str,
    is_etf: bool,
    bars: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    ind = compute_indicators(bars)
    chan = analyze_chanlun(bars, ind)
    dec = evaluate_stock(bars, ind, chan, risk_cfg=cfg, is_etf=is_etf)

    closes = [_sf(b.get("close")) for b in bars]
    price = round(closes[-1], 3)
    prev_close = closes[-2] if len(closes) >= 2 else price
    pct_day = round((price - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
    pct_5d = round(_sf(ind.get("pct_5d")), 2)
    lot_cost = round(_sf(calc_min_lot_cost(price, is_etf, cfg)), 2) if price > 0 else 0.0

    def _last(arr):
        return arr[-1] if arr and arr[-1] is not None else None

    ma5 = _last(ind.get("ma5"))
    ma10 = _last(ind.get("ma10"))
    ma20 = _last(ind.get("ma20"))
    ma60 = _last(ind.get("ma60"))
    bias20 = _last(ind.get("bias20"))
    vol_ratio = _last(ind.get("vol_ratio"))

    macd = ind.get("macd") or {}
    difs = macd.get("dif") or []
    deas = macd.get("dea") or []
    hists = macd.get("hist") or []
    dif = difs[-1] if difs else 0.0
    dea = deas[-1] if deas else 0.0
    hist = hists[-1] if hists else 0.0
    hist_prev = hists[-2] if len(hists) >= 2 else hist
    macd_recent_cross = False
    for i in range(max(1, len(difs) - 3), len(difs)):
        if difs[i] > deas[i] and difs[i - 1] <= deas[i - 1]:
            macd_recent_cross = True
            break

    boll = ind.get("boll") or {}
    boll_up = _last(boll.get("upper"))
    boll_mid = _last(boll.get("mid"))
    boll_lo = _last(boll.get("lower"))

    rsi14 = _last(ind.get("rsi14"))
    rsi6 = _compute_rsi_last(closes, 6)
    kdj = ind.get("kdj") or {}
    kdj_k = _last(kdj.get("k"))
    kdj_d = _last(kdj.get("d"))
    kdj_j = _last(kdj.get("j"))
    kdj_j_prev = kdj["j"][-2] if len(kdj.get("j") or []) >= 2 and kdj["j"][-2] is not None else kdj_j

    st_dirs = (ind.get("supertrend") or {}).get("dir") or []
    st_dir = st_dirs[-1] if st_dirs else 0

    prev20 = closes[max(0, len(closes) - 21) : -1] if len(closes) > 1 else closes
    prev20_high = max(prev20) if prev20 else price
    prev20_low = min(prev20) if prev20 else price
    pos_20d_pct = round((price - prev20_low) / (prev20_high - prev20_low) * 100.0, 1) if prev20_high > prev20_low else 50.0
    vol_20d_pct = _compute_volatility_20d(closes)

    chan_sig = ""
    raw_buy = chan.get("buy_signal") or chan.get("signal") or ""
    if isinstance(raw_buy, str):
        chan_sig = raw_buy.strip()
    elif isinstance(raw_buy, dict):
        chan_sig = str(raw_buy.get("label") or raw_buy.get("type") or "").strip()
    if not chan_sig:
        for ev in reversed(chan.get("events") or chan.get("signals") or []):
            if isinstance(ev, dict) and "买" in str(ev.get("label") or ev.get("type") or ""):
                chan_sig = str(ev.get("label") or ev.get("type") or "")
                break

    # 轻量多头指标共振计数（0–6 项）
    bull_votes = 0
    if ma5 is not None and ma20 is not None and ma5 > ma20:
        bull_votes += 1
    if ma20 is not None and price >= ma20:
        bull_votes += 1
    if dif > dea and hist >= 0:
        bull_votes += 1
    if st_dir == 1:
        bull_votes += 1
    if kdj_k is not None and kdj_d is not None and kdj_k > kdj_d:
        bull_votes += 1
    if rsi14 is not None and 45.0 <= rsi14 <= 72.0:
        bull_votes += 1

    action = str(dec.get("action") or "WAIT").upper()
    hard_veto = bool(dec.get("hard_veto")) or action in ("SELL", "FORBID")

    return {
        "code": code,
        "name": name,
        "is_etf": is_etf,
        "price": price,
        "pct_day": pct_day,
        "pct_5d": pct_5d,
        "lot_cost": lot_cost,
        "ma5": round(_sf(ma5), 3) if ma5 is not None else None,
        "ma10": round(_sf(ma10), 3) if ma10 is not None else None,
        "ma20": round(_sf(ma20), 3) if ma20 is not None else None,
        "ma60": round(_sf(ma60), 3) if ma60 is not None else None,
        "bias20": round(_sf(bias20), 2) if bias20 is not None else None,
        "vol_ratio": round(_sf(vol_ratio), 2) if vol_ratio is not None else None,
        "dif": round(_sf(dif), 4),
        "dea": round(_sf(dea), 4),
        "hist": round(_sf(hist), 4),
        "hist_expanding": hist > hist_prev,
        "macd_recent_cross": macd_recent_cross,
        "boll_upper": round(_sf(boll_up), 3) if boll_up is not None else None,
        "boll_mid": round(_sf(boll_mid), 3) if boll_mid is not None else None,
        "boll_lower": round(_sf(boll_lo), 3) if boll_lo is not None else None,
        "rsi14": round(_sf(rsi14), 1) if rsi14 is not None else None,
        "rsi6": rsi6,
        "kdj_k": round(_sf(kdj_k), 1) if kdj_k is not None else None,
        "kdj_d": round(_sf(kdj_d), 1) if kdj_d is not None else None,
        "kdj_j": round(_sf(kdj_j), 1) if kdj_j is not None else None,
        "kdj_j_rising": (kdj_j is not None and kdj_j_prev is not None and kdj_j > kdj_j_prev),
        "st_dir": int(st_dir or 0),
        "prev20_high": round(prev20_high, 3),
        "pos_20d_pct": pos_20d_pct,
        "vol_20d_pct": vol_20d_pct,
        "chanlun_signal": chan_sig,
        "bull_votes": bull_votes,
        "action": action,
        "badge": str(dec.get("badge") or ""),
        "headline": str(dec.get("headline") or ""),
        "hard_veto": hard_veto,
    }


def evaluate_preset(pid: str, m: dict[str, Any], *, budget_cap: float = 0.0) -> tuple[bool, float, str]:
    p = m["price"]
    ma5, ma20, ma60 = m.get("ma5"), m.get("ma20"), m.get("ma60")
    bias20 = m.get("bias20") if m.get("bias20") is not None else 0.0
    vr = m.get("vol_ratio") if m.get("vol_ratio") is not None else 1.0
    pct_day = _sf(m.get("pct_day"))
    pct_5d = _sf(m.get("pct_5d"))

    if pid == "ma_pullback":
        ok = (
            ma5 is not None and ma20 is not None and ma60 is not None
            and ma5 > ma20 >= ma60 * 0.995
            and -2.5 <= bias20 <= 4.5
            and pct_day <= 5.0
        )
        return ok, (18.0 - abs(bias20) * 1.2 if ok else 0.0), f"均线多头·乖离{bias20:+.1f}%"

    if pid == "macd_golden":
        ok = (
            _sf(m.get("dif")) > _sf(m.get("dea"))
            and (bool(m.get("macd_recent_cross")) or bool(m.get("hist_expanding")))
            and vr >= 1.0
        )
        tag = "近3日金叉" if m.get("macd_recent_cross") else "红柱放大"
        return ok, (17.0 if ok else 0.0), f"MACD{tag}·量比{vr:.2f}"

    if pid == "rsi_kdj_oversold":
        rsi14 = m.get("rsi14")
        k, d = m.get("kdj_k"), m.get("kdj_d")
        low_rsi = rsi14 is not None and rsi14 <= 46.0
        low_kdj = k is not None and d is not None and k < 55.0 and (k > d or bool(m.get("kdj_j_rising")))
        ok = low_rsi or low_kdj
        reason = f"RSI14={rsi14}" if low_rsi else (f"KDJ低位拐头(K={k})" if ok else "")
        return ok, (15.0 if ok else 0.0), reason

    if pid == "boll_support":
        lo, mid = m.get("boll_lower"), m.get("boll_mid")
        ok = lo is not None and mid is not None and lo * 0.98 <= p <= mid * 1.02 and pct_day >= -2.5
        return ok, (15.0 if ok else 0.0), f"布林中下轨企稳(乖离{bias20:+.1f}%)"

    if pid == "breakout_20d":
        hi20 = _sf(m.get("prev20_high"))
        ok = hi20 > 0 and p >= hi20 * 0.98 and vr >= 1.2 and pct_5d <= 16.0
        return ok, (19.0 if ok else 0.0), f"逼近/突破20日高点·量比{vr:.2f}"

    if pid == "dividend_low_vol":
        vol = _sf(m.get("vol_20d_pct"), 99.0)
        ok = vol <= 32.0 and ma20 is not None and p >= ma20 * 0.99 and not m.get("hard_veto")
        return ok, (16.0 if ok else 0.0), f"低波{vol:.1f}%·站稳MA20"

    if pid == "small_budget_momentum":
        ref_cap = budget_cap if budget_cap > 0 else 3000.0
        lc = _sf(m.get("lot_cost"))
        ok = (
            (lc <= 0 or lc <= ref_cap)
            and ma20 is not None and p >= ma20 * 0.995
            and 0.5 <= pct_5d <= 12.0
        )
        return ok, (16.0 if ok else 0.0), f"1手¥{lc:.0f}·5日{pct_5d:+.1f}%"

    if pid == "chanlun_resonance":
        cs = str(m.get("chanlun_signal") or "")
        bv = int(m.get("bull_votes") or 0)
        has_buy = "买" in cs
        ok = has_buy or bv >= 4
        rsn = f"缠论{cs}" if has_buy else f"指标多头{bv}/6"
        return ok, (18.0 if ok else 0.0), rsn

    return False, 0.0, ""


def _passes_custom_filters(m: dict[str, Any], cf: dict[str, Any], budget_cap: float) -> tuple[bool, str]:
    asset_type = str(cf.get("asset_type") or "all").lower()
    if asset_type == "stock" and m["is_etf"]:
        return False, "标的类型不符（仅看A股）"
    if asset_type == "etf" and not m["is_etf"]:
        return False, "标的类型不符（仅看ETF）"

    if cf.get("exclude_veto", True) and m.get("hard_veto"):
        return False, f"风控红灯/卖出拦截（{m.get('badge') or m.get('action')}）"

    if cf.get("affordable_only", False) and budget_cap > 0 and _sf(m.get("lot_cost")) > budget_cap:
        return False, f"1手约¥{m['lot_cost']:.0f}，超出预算¥{budget_cap:.0f}"

    ma_mode = str(cf.get("ma_mode") or "any").lower()
    p, ma5, ma20, ma60 = m["price"], m.get("ma5"), m.get("ma20"), m.get("ma60")
    if ma_mode == "bull" and not (ma5 and ma20 and ma60 and ma5 > ma20 >= ma60 * 0.995):
        return False, "未满足均线多头（MA5>MA20≥MA60）"
    if ma_mode == "above20" and not (ma20 and p >= ma20 * 0.995):
        return False, "位于20日均线下方"

    macd_mode = str(cf.get("macd_mode") or "any").lower()
    if macd_mode == "golden" and not (_sf(m.get("dif")) > _sf(m.get("dea"))):
        return False, "MACD 未处于金叉区"
    if macd_mode == "positive" and _sf(m.get("hist")) <= 0:
        return False, "MACD 红柱未形成"

    if cf.get("min_rsi14") not in (None, ""):
        min_r = _sf(cf["min_rsi14"], -1)
        if min_r >= 0 and (m.get("rsi14") is None or _sf(m["rsi14"]) < min_r):
            return False, f"RSI14={m.get('rsi14')} 低于下限 {min_r}"
    if cf.get("max_rsi14") not in (None, ""):
        max_r = _sf(cf["max_rsi14"], 101)
        if max_r <= 100 and (m.get("rsi14") is None or _sf(m["rsi14"]) > max_r):
            return False, f"RSI14={m.get('rsi14')} 高于上限 {max_r}"

    if cf.get("min_vol_ratio") not in (None, ""):
        mvr = _sf(cf["min_vol_ratio"])
        if mvr > 0 and (m.get("vol_ratio") is None or _sf(m["vol_ratio"]) < mvr):
            return False, f"量比 {m.get('vol_ratio')} 低于 {mvr}"

    if cf.get("min_pct_5d") not in (None, ""):
        mn5 = _sf(cf["min_pct_5d"], -999)
        if mn5 > -900 and _sf(m.get("pct_5d")) < mn5:
            return False, f"5日涨跌 {m.get('pct_5d')}% 低于 {mn5}%"
    if cf.get("max_pct_5d") not in (None, ""):
        mx5 = _sf(cf["max_pct_5d"], 999)
        if mx5 < 900 and _sf(m.get("pct_5d")) > mx5:
            return False, f"5日涨跌 {m.get('pct_5d')}% 高于 {mx5}%（防追高）"

    return True, ""


def _parse_json_obj(raw: str) -> dict[str, Any] | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.S)
    cands = [fenced.group(1)] if fenced else []
    lb, rb = txt.find("{"), txt.rfind("}")
    if lb != -1 and rb > lb:
        cands.append(txt[lb : rb + 1])
    cands.append(txt)
    for s in cands:
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
    return None


def list_funnel_runs(db) -> list[dict[str, Any]]:
    data = db.read_state(FUNNEL_RUNS_KEY) or {}
    rows = data.get("rows") if isinstance(data, dict) else []
    return list(rows) if isinstance(rows, list) else []


def _save_funnel_run(db, run: dict[str, Any]) -> None:
    rows = list_funnel_runs(db)
    rows = [r for r in rows if r.get("id") != run.get("id")]
    rows.insert(0, run)
    db.save_state(FUNNEL_RUNS_KEY, {"rows": rows[:KEEP_RUNS]})


def delete_funnel_run(db, run_id: str) -> bool:
    rid = str(run_id or "").strip()
    if not rid:
        return False
    rows = list_funnel_runs(db)
    next_rows = [r for r in rows if r.get("id") != rid]
    if len(next_rows) == len(rows):
        return False
    db.save_state(FUNNEL_RUNS_KEY, {"rows": next_rows})
    return True


def get_universe_stats(db) -> dict[str, Any]:
    """返回本机已缓存的全市场 A 股 / ETF 完整快照统计。"""
    out: dict[str, Any] = {}
    for sc in ("ashare", "etf"):
        hit = db.get_kline_cache(f"market_snapshot:complete:v1:{sc}")
        snap = hit[0] if (hit and isinstance(hit[0], dict)) else {}
        rows = snap.get("rows") if isinstance(snap, dict) else []
        meta = (snap.get("meta") or {}) if isinstance(snap, dict) else {}
        out[sc] = {
            "count": len(rows or []),
            "finished_at": str(meta.get("finished_at") or ""),
            "source": str(meta.get("source") or ""),
            "complete": bool(meta.get("complete") and rows),
        }
    out["total_count"] = out["ashare"]["count"] + out["etf"]["count"]
    return out


def _is_st_name(name: str) -> bool:
    nm = str(name or "").upper()
    return ("ST" in nm) or ("退" in nm)


def _build_transparent_checks(
    m: dict[str, Any],
    cf: dict[str, Any],
    preset_ids: list[str],
    budget_cap: float,
) -> list[dict[str, str]]:
    """生成 Vibe-Research 风格透明逐条核对清单（✅ 满足 / ❌ 不满足 / ⚠ 缺数据）。"""
    checks: list[dict[str, str]] = []
    p = _sf(m.get("price"))
    ma5, ma20, ma60 = m.get("ma5"), m.get("ma20"), m.get("ma60")
    bias20 = m.get("bias20")

    # 1. 均线结构
    if ma5 is not None and ma20 is not None and ma60 is not None:
        is_bull = ma5 > ma20 >= ma60 * 0.995
        above20 = p >= ma20 * 0.995
        ma_mode = str(cf.get("ma_mode") or "any").lower()
        if ma_mode == "bull":
            st = "pass" if is_bull else "fail"
            rule = "要求 MA5>MA20≥MA60"
        elif ma_mode == "above20":
            st = "pass" if above20 else "fail"
            rule = "要求站稳 MA20"
        else:
            st = "pass" if (is_bull or above20) else "fail"
            rule = "参考趋势位置"
        plain = "均线多头排列，趋势向上" if is_bull else ("站稳20日均线，结构偏稳" if above20 else "位于20日均线下方，偏弱")
        checks.append({
            "name": "均线结构",
            "actual": f"MA5 {ma5} / MA20 {ma20} / MA60 {ma60}",
            "rule": rule,
            "status": st,
            "plain": plain,
        })
    else:
        checks.append({"name": "均线结构", "actual": "缺均线数据", "rule": "参考趋势位置", "status": "missing", "plain": "日线样本不足，暂无法核对60日线"})

    # 2. 20日乖离
    if bias20 is not None:
        b = _sf(bias20)
        st = "pass" if -3.5 <= b <= 5.5 else "fail"
        plain = "离20日线较近，不易追高" if st == "pass" else ("短期偏离20日线过高，防回踩" if b > 5.5 else "大幅低于20日线，弱势未企稳")
        checks.append({"name": "20日乖离", "actual": f"{b:+.2f}%", "rule": "-3.5% ~ +5.5%", "status": st, "plain": plain})

    # 3. MACD 动能
    dif, dea, hist = _sf(m.get("dif")), _sf(m.get("dea")), _sf(m.get("hist"))
    macd_mode = str(cf.get("macd_mode") or "any").lower()
    is_gold = dif > dea
    macd_ok = (is_gold if macd_mode == "golden" else (hist > 0 if macd_mode == "positive" else is_gold))
    checks.append({
        "name": "MACD 动能",
        "actual": f"DIF {dif:+.3f} / DEA {dea:+.3f} / 柱 {hist:+.3f}",
        "rule": "要求金叉" if macd_mode == "golden" else ("要求红柱" if macd_mode == "positive" else "参考多空动能"),
        "status": "pass" if macd_ok else "fail",
        "plain": "多头动能占优" if (is_gold and hist > 0) else ("处于金叉区" if is_gold else "空头/调整区间"),
    })

    # 4. RSI14 强弱
    rsi14 = m.get("rsi14")
    if rsi14 is not None:
        r = _sf(rsi14)
        min_r = _sf(cf["min_rsi14"], -1) if cf.get("min_rsi14") not in (None, "") else -1
        max_r = _sf(cf["max_rsi14"], 101) if cf.get("max_rsi14") not in (None, "") else 101
        if min_r >= 0 or max_r <= 100:
            st = "pass" if (r >= min_r and r <= max_r) else "fail"
            rule = f"{max(0, min_r):.0f}~{min(100, max_r):.0f}"
        else:
            st = "pass" if 30 <= r <= 72 else "fail"
            rule = "30~72 合理区间"
        plain = "强弱适中" if 40 <= r <= 68 else ("偏弱超卖区，留意企稳" if r < 40 else "偏热超买区，注意追高风险")
        checks.append({"name": "RSI14 强弱", "actual": f"{r:.1f}", "rule": rule, "status": st, "plain": plain})

    # 5. 量比活跃度
    vr = m.get("vol_ratio")
    if vr is not None:
        v = _sf(vr)
        mvr = _sf(cf.get("min_vol_ratio"), 0) if cf.get("min_vol_ratio") not in (None, "") else 0
        st = "pass" if v >= (mvr if mvr > 0 else 0.7) else "fail"
        checks.append({
            "name": "量比活跃度",
            "actual": f"{v:.2f} 倍",
            "rule": f"≥ {mvr:.1f}" if mvr > 0 else "参考量能",
            "status": st,
            "plain": "放量活跃" if v >= 1.2 else ("量能温和" if v >= 0.8 else "缩量观望"),
        })

    # 6. 5日涨跌幅
    p5 = _sf(m.get("pct_5d"))
    mx5 = _sf(cf.get("max_pct_5d"), 12.0) if cf.get("max_pct_5d") not in (None, "") else 15.0
    mn5 = _sf(cf.get("min_pct_5d"), -999) if cf.get("min_pct_5d") not in (None, "") else -999
    p5_ok = (p5 >= mn5) and (p5 <= mx5)
    checks.append({
        "name": "5日涨跌幅",
        "actual": f"{p5:+.2f}%",
        "rule": (f"{mn5:+.1f}% ~ " if mn5 > -900 else "≤ ") + f"{mx5:+.1f}%",
        "status": "pass" if p5_ok else "fail",
        "plain": "近期涨幅温和未透支" if (p5_ok and p5 <= 8) else ("近期涨势较强，切忌重仓追" if p5 > 8 else "近5日回调偏弱"),
    })

    # 7. PE-TTM 估值（ETF / 缺失严格标 missing）
    if not m.get("is_etf"):
        pe = m.get("pe_ttm")
        if pe is None:
            checks.append({"name": "PE-TTM 估值", "actual": "缺数据", "rule": "按来源核实", "status": "missing", "plain": "行情未提供 PE-TTM，未当作 0 处理"})
        else:
            pe_f = _sf(pe)
            pe_max_raw = cf.get("pe_max")
            if pe_f < 0:
                checks.append({"name": "PE-TTM 估值", "actual": f"{pe_f:.1f}x（亏损）", "rule": "需人工核实盈利", "status": "fail" if pe_max_raw not in (None, "") else "missing", "plain": "公司当前处于亏损状态"})
            else:
                ok_pe = True if pe_max_raw in (None, "") else (pe_f <= _sf(pe_max_raw, 9999))
                checks.append({
                    "name": "PE-TTM 估值",
                    "actual": f"{pe_f:.1f}x",
                    "rule": f"≤ {_sf(pe_max_raw):.0f}x" if pe_max_raw not in (None, "") else "参考估值",
                    "status": "pass" if ok_pe else "fail",
                    "plain": "估值偏低" if pe_f <= 18 else ("估值适中" if pe_f <= 35 else "估值偏高，需增长兑现"),
                })

    # 8. 1手预算门槛
    lc = _sf(m.get("lot_cost"))
    if budget_cap > 0 and lc > 0:
        aff = lc <= budget_cap
        checks.append({
            "name": "1手成本预算",
            "actual": f"约 ¥{lc:.0f}",
            "rule": f"≤ ¥{budget_cap:.0f}",
            "status": "pass" if aff else "fail",
            "plain": "当前资金可直接买入 1 手" if aff else "超出当前可用资金预算",
        })

    # 9. 所选预设策略逐条核对
    for pid in preset_ids:
        ok_p, _, rsn = evaluate_preset(pid, m, budget_cap=budget_cap)
        checks.append({
            "name": f"策略·{_PRESET_MAP[pid]['name']}",
            "actual": rsn or ("符合" if ok_p else "未达标"),
            "rule": _PRESET_MAP[pid]["params_hint"],
            "status": "pass" if ok_p else "fail",
            "plain": _PRESET_MAP[pid]["desc"] if ok_p else "未满足该策略核心条件",
        })

    return checks


def _build_plain_summary(m: dict[str, Any], hit_names: list[str], budget_cap: float) -> tuple[str, str]:
    """用大白话讲清为什么入选 + 主要风险是什么。"""
    parts: list[str] = []
    if hit_names:
        parts.append(f"命中「{'、'.join(hit_names[:2])}」")
    ma5, ma20, bias20 = m.get("ma5"), m.get("ma20"), m.get("bias20")
    if ma5 and ma20 and ma5 > ma20:
        parts.append(f"短期趋势向上（距20日线 {_sf(bias20):+.1f}%）")
    elif ma20 and _sf(m.get("price")) >= ma20:
        parts.append("站稳20日均线")
    if _sf(m.get("dif")) > _sf(m.get("dea")):
        parts.append("MACD偏多")
    amt_yi = _sf(m.get("amount_yi"))
    if amt_yi > 0:
        parts.append(f"成交{amt_yi:.1f}亿活跃")
    lc = _sf(m.get("lot_cost"))
    if budget_cap > 0 and 0 < lc <= budget_cap:
        parts.append(f"1手约¥{lc:.0f}买得起")
    why = "，".join(parts) + "。" if parts else "综合指标得分居前，无明显红灯信号。"

    risks: list[str] = []
    if m.get("pe_ttm") is None and not m.get("is_etf"):
        risks.append("PE-TTM缺数据待核")
    elif not m.get("is_etf") and _sf(m.get("pe_ttm")) < 0:
        risks.append("公司亏损注意基本面")
    elif not m.get("is_etf") and _sf(m.get("pe_ttm")) > 50:
        risks.append(f"PE偏高({_sf(m['pe_ttm']):.0f}x)")
    if _sf(m.get("pct_5d")) > 8:
        risks.append(f"近5日已涨{_sf(m['pct_5d']):.1f}%防追高回踩")
    if m.get("rsi14") is not None and _sf(m["rsi14"]) > 70:
        risks.append("RSI偏热注意兑现")
    if _sf(m.get("vol_ratio"), 1.0) < 0.7:
        risks.append("量能偏弱需等放量确认")
    if not risks:
        risks.append("按纪律设好止损位，控制单票仓位")
    return why, "；".join(risks)


def run_strategy_funnel(ctx, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行真·全市场两阶段 4 步透明漏斗选股并留档记录。"""
    db = ctx.db
    body = payload if isinstance(payload, dict) else {}
    mode = "multi" if str(body.get("mode") or "") == "multi" else "indicator"
    scope = str(body.get("scope") or "ashare").lower()
    if scope not in ("ashare", "etf", "all", "watchlist"):
        scope = "ashare"

    raw_pids = body.get("preset_ids") or []
    preset_ids = [str(x).strip() for x in raw_pids if str(x).strip() in _PRESET_MAP]
    if mode == "multi" and not preset_ids:
        preset_ids = ["ma_pullback", "macd_golden", "small_budget_momentum"]
    match_mode = str(body.get("match_mode") or ("multi" if len(preset_ids) >= 2 else "any")).lower()
    if match_mode not in ("any", "multi", "all"):
        match_mode = "any"
    custom_filters = dict(body.get("custom_filters") or {})
    if "exclude_veto" not in custom_filters:
        custom_filters["exclude_veto"] = True
    if "exclude_st" not in custom_filters:
        custom_filters["exclude_st"] = True
    use_ai = bool(body.get("use_ai", False))
    max_results = max(3, min(25, int(_sf(body.get("max_results"), 12))))
    deep_limit = max(20, min(80, int(_sf(body.get("deep_limit"), 55))))

    cfg = db.get_risk_config() or {}
    budget_cap = auto_watch._compute_budget_cap(db, cfg)
    now = cal.now_cn()
    started_at = now.strftime("%Y-%m-%d %H:%M:%S")

    # ===== Step 1: 全市场快照加载（ashare / etf / all / watchlist） =====
    raw_rows: list[dict[str, Any]] = []
    snap_source = ""
    snap_time = ""
    used_full_market = False
    if scope in ("ashare", "etf", "all"):
        scopes = ["ashare", "etf"] if scope == "all" else [scope]
        src_set: list[str] = []
        for sc in scopes:
            try:
                snap = market_snapshot.fetch_market_snapshot(db, scope=sc, force_refresh=False)
                if isinstance(snap, dict) and snap.get("ok") and snap.get("rows"):
                    raw_rows.extend(snap["rows"])
                    meta = snap.get("meta") or {}
                    s_lbl = str(meta.get("source") or "全市场快照")
                    if s_lbl not in src_set:
                        src_set.append(s_lbl)
                    if not snap_time:
                        snap_time = str(meta.get("finished_at") or "")
            except Exception:
                pass
        if raw_rows:
            used_full_market = True
            snap_source = " + ".join(src_set)
    if not raw_rows:
        universe, source_breakdown = _collect_universe(db, limit=65)
        raw_rows = [
            {
                "code": u["code"],
                "name": u["name"],
                "is_etf": u["is_etf"],
                "price": None,
                "amount": None,
                "suspended": False,
                "sources": u["sources"],
            }
            for u in universe
        ]
        snap_source = "自选与核心观察池" if scope == "watchlist" else "观察池兜底（全市场快照暂不可用）"
    else:
        source_breakdown = {
            "A股": sum(1 for r in raw_rows if not r.get("is_etf")),
            "ETF": sum(1 for r in raw_rows if r.get("is_etf")),
        }

    n0 = len(raw_rows)
    scope_lbl = {"ashare": "全部 A 股", "etf": "全部 ETF", "all": "全市场 A股+ETF", "watchlist": "自选与核心池"}[scope]
    step1 = {
        "step": 1,
        "id": "collect",
        "title": f"数据加载（{scope_lbl}）",
        "input_count": n0,
        "dropped_count": 0,
        "remaining_count": n0,
        "summary": f"已载入 {n0} 只标的 · 口径：{snap_source}" + (f" · 快照 {snap_time[5:16]}" if snap_time else ""),
        "source_breakdown": source_breakdown,
        "used_full_market": used_full_market,
        "snap_source": snap_source,
        "dropped_sample": [],
    }

    # ===== Step 2: 全市场硬条件逐条快筛（纯内存，公开每一项排除数） =====
    exclude_st = bool(custom_filters.get("exclude_st", True))
    affordable_only = bool(custom_filters.get("affordable_only", False))
    asset_type = str(custom_filters.get("asset_type") or "all").lower()
    if used_full_market:
        min_amt_wan = _sf(
            custom_filters.get("min_amount_wan"),
            1000.0 if scope == "etf" else 5000.0,
        )
    else:
        min_amt_wan = 0.0
    pe_max_raw = custom_filters.get("pe_max")
    pe_max = _sf(pe_max_raw, 0.0) if pe_max_raw not in (None, "") else None
    pb_max_raw = custom_filters.get("pb_max")
    pb_max = _sf(pb_max_raw, 0.0) if pb_max_raw not in (None, "") else None

    drop_counts: dict[str, int] = {
        "停牌/无成交/无价": 0,
        "ST/退市风险股": 0,
        "标的类型不符": 0,
        "成交额不足": 0,
        "1手超预算": 0,
        "PE不符/亏损/缺": 0,
        "PB不符": 0,
        "流动性排序截断": 0,
    }
    step2_dropped: list[dict[str, Any]] = []
    hard_passed: list[dict[str, Any]] = []

    for r in raw_rows:
        code = normalize_code(str(r.get("code") or ""))
        if not code or len(code) != 6 or not code.isdigit():
            continue
        name = str(r.get("name") or code).strip()
        is_etf = bool(r.get("is_etf")) or is_etf_code(code)

        if asset_type == "stock" and is_etf:
            drop_counts["标的类型不符"] += 1
            if len(step2_dropped) < 20:
                step2_dropped.append({"code": code, "name": name, "reason": "仅看 A 股"})
            continue
        if asset_type == "etf" and not is_etf:
            drop_counts["标的类型不符"] += 1
            if len(step2_dropped) < 20:
                step2_dropped.append({"code": code, "name": name, "reason": "仅看 ETF"})
            continue

        if used_full_market:
            px = _sf(r.get("price"))
            amt = _sf(r.get("amount"))
            if r.get("suspended") or r.get("zero_volume") or px <= 0 or amt <= 0:
                drop_counts["停牌/无成交/无价"] += 1
                if len(step2_dropped) < 20:
                    step2_dropped.append({"code": code, "name": name, "reason": "停牌或当日无成交"})
                continue
            if exclude_st and not is_etf and _is_st_name(name):
                drop_counts["ST/退市风险股"] += 1
                if len(step2_dropped) < 20:
                    step2_dropped.append({"code": code, "name": name, "reason": "ST/*ST/退市风险股"})
                continue
            if min_amt_wan > 0 and amt < min_amt_wan * 10000.0:
                drop_counts["成交额不足"] += 1
                if len(step2_dropped) < 20:
                    step2_dropped.append({"code": code, "name": name, "reason": f"成交 {amt/10000:.0f}万 < {min_amt_wan:.0f}万"})
                continue
            lc = _sf(calc_min_lot_cost(px, is_etf, cfg))
            if affordable_only and budget_cap > 0 and lc > budget_cap:
                drop_counts["1手超预算"] += 1
                if len(step2_dropped) < 20:
                    step2_dropped.append({"code": code, "name": name, "reason": f"1手约¥{lc:.0f} > 预算¥{budget_cap:.0f}"})
                continue
            pe_val = r.get("pe_ttm") if r.get("pe_ttm") is not None else r.get("pe_dyn")
            if pe_max is not None and pe_max > 0 and not is_etf:
                if pe_val is None or _sf(pe_val) <= 0 or _sf(pe_val) > pe_max:
                    drop_counts["PE不符/亏损/缺"] += 1
                    if len(step2_dropped) < 20:
                        pv_s = "缺数据" if pe_val is None else f"{_sf(pe_val):.1f}x"
                        step2_dropped.append({"code": code, "name": name, "reason": f"PE-TTM {pv_s}（要求 0~{pe_max:.0f}）"})
                    continue
            pb_val = r.get("pb")
            if pb_max is not None and pb_max > 0 and not is_etf:
                if pb_val is None or _sf(pb_val) <= 0 or _sf(pb_val) > pb_max:
                    drop_counts["PB不符"] += 1
                    if len(step2_dropped) < 20:
                        pb_s = "缺数据" if pb_val is None else f"{_sf(pb_val):.2f}x"
                        step2_dropped.append({"code": code, "name": name, "reason": f"PB {pb_s}（要求 0~{pb_max:.1f}）"})
                    continue
            hard_passed.append({
                "code": code,
                "name": name,
                "is_etf": is_etf,
                "amount": amt,
                "pe_ttm": _sf(pe_val) if pe_val is not None else None,
                "pb": _sf(pb_val) if pb_val is not None and _sf(pb_val) > 0 else None,
                "turnover": _sf(r.get("turnover")) if r.get("turnover") is not None else None,
                "sources": [scope_lbl],
            })
        else:
            hard_passed.append({
                "code": code,
                "name": name,
                "is_etf": is_etf,
                "amount": 0.0,
                "pe_ttm": None,
                "pb": None,
                "turnover": None,
                "sources": list(r.get("sources") or ["核心池"]),
            })

    hard_passed.sort(key=lambda x: (-x["amount"], x["code"]))
    hard_passed_count = len(hard_passed)
    if used_full_market and hard_passed_count > deep_limit:
        cut_rows = hard_passed[deep_limit:]
        drop_counts["流动性排序截断"] = len(cut_rows)
        for cr in cut_rows[:6]:
            step2_dropped.append({
                "code": cr["code"],
                "name": cr["name"],
                "reason": f"成交 {cr['amount']/1e8:.2f}亿，排在最活跃前 {deep_limit} 名之外",
            })
        hard_passed = hard_passed[:deep_limit]

    filter_breakdown = [
        {"label": k, "dropped": v}
        for k, v in drop_counts.items()
        if v > 0
    ]
    n1 = len(hard_passed)
    step2_total_drop = n0 - n1
    step2_desc_parts = [f"{x['label']}-{x['dropped']}" for x in filter_breakdown[:4]]
    step2 = {
        "step": 2,
        "id": "screen",
        "title": "硬条件快筛（公开淘汰数）",
        "input_count": n0,
        "dropped_count": step2_total_drop,
        "remaining_count": n1,
        "hard_passed_count": hard_passed_count,
        "filter_breakdown": filter_breakdown,
        "summary": (
            f"快筛 {n0} 只 → 淘汰 {step2_total_drop} 只"
            + (f"（{' · '.join(step2_desc_parts)}）" if step2_desc_parts else "")
            + f"，进入日线深算 {n1} 只"
        ),
        "dropped_sample": step2_dropped[:15],
    }

    # ===== Step 3: 日线指标与多策略逐条核对（彻底打破黑盒） =====
    def _fetch_one(u: dict[str, Any]):
        c = u["code"]
        try:
            kdata = market.fetch_klines(db, c, "1d", limit=160, force_refresh=False, allow_tushare=False)
            bars = (kdata or {}).get("bars") or []
            if len(bars) < 35:
                return (u, None, "日线样本不足35根")
            snap = _build_metrics_snapshot(
                c,
                str(kdata.get("name") or u["name"]),
                bool(kdata.get("is_etf", u["is_etf"])),
                bars,
                cfg,
            )
            snap["sources"] = list(u.get("sources") or [])
            snap["pe_ttm"] = u.get("pe_ttm")
            snap["pb"] = u.get("pb")
            snap["turnover"] = u.get("turnover")
            snap["amount_yi"] = round(_sf(u.get("amount")) / 1e8, 2) if _sf(u.get("amount")) > 0 else 0.0
            return (u, snap, "")
        except Exception as exc:
            return (u, None, f"取数失败：{str(exc)[:30]}")

    with ThreadPoolExecutor(max_workers=8) as ex:
        fetched = list(ex.map(_fetch_one, hard_passed))

    strategy_stats: list[dict[str, Any]] = [
        {"id": pid, "name": _PRESET_MAP[pid]["name"], "hit_count": 0}
        for pid in preset_ids
    ]
    stat_by_id = {x["id"]: x for x in strategy_stats}

    step3_kept: list[dict[str, Any]] = []
    step3_dropped: list[dict[str, Any]] = []
    need_hits = 0
    if preset_ids:
        need_hits = len(preset_ids) if match_mode == "all" else (min(2, len(preset_ids)) if match_mode == "multi" else 1)

    for u, snap, err in fetched:
        if snap is None:
            step3_dropped.append({"code": u["code"], "name": u["name"], "reason": err or "日线缺失", "checks": []})
            continue
        checks = _build_transparent_checks(snap, custom_filters, preset_ids, budget_cap)
        ok_cf, cf_reason = _passes_custom_filters(snap, custom_filters, budget_cap)
        if not ok_cf:
            step3_dropped.append({
                "code": snap["code"],
                "name": snap["name"],
                "reason": cf_reason,
                "checks": checks,
            })
            continue

        hits: list[str] = []
        hit_ids: list[str] = []
        hit_reasons: list[str] = []
        bonus = 0.0
        for pid in preset_ids:
            ok_p, sc, rsn = evaluate_preset(pid, snap, budget_cap=budget_cap)
            if ok_p:
                hit_ids.append(pid)
                hits.append(_PRESET_MAP[pid]["name"])
                if rsn:
                    hit_reasons.append(rsn)
                bonus += sc
                stat_by_id[pid]["hit_count"] += 1

        if preset_ids and len(hit_ids) < need_hits:
            step3_dropped.append({
                "code": snap["code"],
                "name": snap["name"],
                "reason": f"仅命中 {len(hit_ids)}/{need_hits} 条策略" + (f"（{'/'.join(hits)}）" if hits else ""),
                "checks": checks,
            })
            continue

        base_score = 45.0 + snap["bull_votes"] * 5.0 + min(8.0, max(0, len(snap["sources"]) - 1) * 2.5)
        if snap.get("action") == "BUY":
            base_score += 8.0
        total_score = round(min(99.0, base_score + bonus * 0.65), 1)
        plain_summary, risk_tip = _build_plain_summary(snap, hits, budget_cap)
        step3_kept.append({
            **snap,
            "score": total_score,
            "hit_ids": hit_ids,
            "hit_names": hits,
            "hit_reasons": hit_reasons,
            "hit_count": len(hit_ids),
            "checks": checks,
            "plain_summary": plain_summary,
            "risk_tip": risk_tip,
            "ai_verdict": "",
            "ai_reason": "",
        })

    step3_kept.sort(key=lambda x: (-x["hit_count"], -x["score"], x["code"]))
    n2 = len(step3_kept)
    step3_title = "日线指标逐条核对（多策略）" if mode == "multi" else "日线指标逐条核对"
    if preset_ids:
        mm_lbl = {"any": "任一命中", "multi": f"共振≥{need_hits}条", "all": "全部满足"}[match_mode]
        s3_sum = f"核对 {n1} 只（{len(preset_ids)} 条策略·{mm_lbl}）→ 淘汰 {len(step3_dropped)} 只，剩余 {n2} 只"
    else:
        s3_sum = f"核对 {n1} 只技术指标条件 → 淘汰 {len(step3_dropped)} 只，剩余 {n2} 只"
    step3 = {
        "step": 3,
        "id": "strategy",
        "title": step3_title,
        "input_count": n1,
        "dropped_count": len(step3_dropped),
        "remaining_count": n2,
        "summary": s3_sum,
        "strategy_stats": strategy_stats,
        "dropped_sample": step3_dropped[:15],
    }

    # ===== Step 4: AI 复核 / 综合排序留精 =====
    ai_used = False
    ai_model = ""
    ai_note = ""
    step4_dropped: list[dict[str, Any]] = []
    candidates_for_final = list(step3_kept)

    if use_ai and candidates_for_final:
        shortlist = candidates_for_final[:15]
        lines = []
        for r in shortlist:
            lines.append(
                f"- {r['code']} {r['name']}（{'ETF' if r['is_etf'] else 'A股'}）现价¥{r['price']:.3f} "
                f"1手¥{r['lot_cost']:.0f} 得分{r['score']} 命中{r['hit_count']}条[{','.join(r['hit_names']) or '自定义条件'}] "
                f"RSI14={r.get('rsi14')} 量比={r.get('vol_ratio')} 5日{r['pct_5d']:+.1f}%"
            )
        prompt = (
            f"预算上限：¥{budget_cap:.0f}\n模式：{step3_title}\n候选清单：\n"
            + "\n".join(lines)
            + "\n请复核并返回严格 JSON：{\"summary\":\"30字内结论\",\"decisions\":[{\"code\":\"代码\",\"action\":\"keep或drop\",\"reason\":\"24字内理由\"}]}"
        )
        try:
            rep = llm.call_llm(
                db,
                "strategy_funnel_review",
                prompt,
                system_override="你是A股策略投研总监。只输出一个合法JSON对象，禁止编造候选外代码。",
                max_tokens=1400,
                timeout_limit=30,
            )
            if isinstance(rep, dict) and rep.get("ok"):
                parsed = _parse_json_obj(str(rep.get("content") or ""))
                if parsed and isinstance(parsed.get("decisions"), list):
                    ai_used = True
                    ai_model = str(rep.get("model_alias") or rep.get("model") or "")
                    ai_note = str(parsed.get("summary") or "").strip()[:80]
                    dmap = {
                        normalize_code(str(d.get("code") or "")): d
                        for d in parsed["decisions"]
                        if isinstance(d, dict)
                    }
                    kept_after_ai = []
                    for r in candidates_for_final:
                        d = dmap.get(r["code"])
                        if d and str(d.get("action") or "").lower() == "drop":
                            step4_dropped.append({
                                "code": r["code"],
                                "name": r["name"],
                                "reason": f"AI建议放弃：{str(d.get('reason') or '')[:40]}",
                            })
                            continue
                        if d:
                            r["ai_verdict"] = str(d.get("action") or "keep").lower()
                            r["ai_reason"] = str(d.get("reason") or "")[:60]
                        kept_after_ai.append(r)
                    candidates_for_final = kept_after_ai
                else:
                    ai_note = "AI 输出格式无法解析，已自动按规则得分留精"
            else:
                ai_note = f"AI 暂不可用（{(rep or {}).get('error') or '未配置'}），已自动按规则得分留精"
        except Exception as exc:
            ai_note = f"AI 调用异常（{str(exc)[:40]}），已自动按规则得分留精"

    final_results = candidates_for_final[:max_results]
    for r in candidates_for_final[max_results:]:
        step4_dropped.append({"code": r["code"], "name": r["name"], "reason": f"超出留精上限（Top {max_results}）"})

    n3 = len(final_results)
    if ai_used:
        s4_sum = f"AI 复核（{ai_model}）过滤并留精 Top {n3} 只，淘汰 {len(step4_dropped)} 只" + (f" · {ai_note}" if ai_note else "")
    else:
        s4_sum = f"按命中策略数 + 综合分留精 Top {n3} 只，淘汰 {len(step4_dropped)} 只" + (f" · {ai_note}" if ai_note else "")
    step4 = {
        "step": 4,
        "id": "finalize",
        "title": "AI 复核与留精排序" if use_ai else "综合排序留精",
        "input_count": n2,
        "dropped_count": len(step4_dropped),
        "remaining_count": n3,
        "summary": s4_sum,
        "ai_used": ai_used,
        "ai_model": ai_model,
        "ai_note": ai_note,
        "dropped_sample": step4_dropped[:15],
    }

    title = (
        f"多策略漏斗（{len(preset_ids)} 条策略）"
        if mode == "multi"
        else (" · ".join(_PRESET_MAP[p]["name"] for p in preset_ids[:2]) if preset_ids else "自定义指标筛选")
    )
    run = {
        "id": uuid4().hex[:10],
        "mode": mode,
        "title": title,
        "preset_ids": preset_ids,
        "preset_names": [_PRESET_MAP[p]["name"] for p in preset_ids],
        "match_mode": match_mode,
        "custom_filters": custom_filters,
        "budget_cap": budget_cap,
        "use_ai": use_ai,
        "ai_used": ai_used,
        "ai_note": ai_note,
        "started_at": started_at,
        "finished_at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "funnel_path": f"{n0} → {n1} → {n2} → {n3}",
        "steps": [step1, step2, step3, step4],
        "results": final_results,
    }
    _save_funnel_run(db, run)
    return {"ok": True, "run": run}


def run_selection_backtest(
    ctx,
    codes: list[str],
    *,
    days: int = 60,
    initial_cash: float = 10000.0,
) -> dict[str, Any]:
    """对选中股票列表做等权买入持有前复权历史回测（对比沪深300 ETF 510300）。"""
    db = ctx.db
    clean_codes: list[str] = []
    seen: set[str] = set()
    for raw in codes or []:
        c = normalize_code(str(raw or ""))
        if c and len(c) == 6 and c.isdigit() and c not in seen:
            seen.add(c)
            clean_codes.append(c)
        if len(clean_codes) >= 15:
            break
    if not clean_codes:
        return {"ok": False, "error": "请先选择至少 1 只有效的 6 位股票或 ETF 代码"}

    days = max(15, min(240, int(_sf(days, 60))))
    cash0 = max(1000.0, min(10_000_000.0, _sf(initial_cash, 10000.0)))
    fetch_limit = max(days + 25, 100)
    cfg = db.get_risk_config() or {}

    targets = clean_codes + (["510300"] if "510300" not in clean_codes else [])

    def _get(c: str):
        try:
            k = market.fetch_klines(db, c, "1d", limit=fetch_limit, force_refresh=False, allow_tushare=False)
            bars = (k or {}).get("bars") or []
            if len(bars) < 12:
                return c, None, "日线不足12根"
            return c, {"name": str(k.get("name") or c), "is_etf": bool(k.get("is_etf", is_etf_code(c))), "bars": bars}, ""
        except Exception as exc:
            return c, None, str(exc)[:30]

    with ThreadPoolExecutor(max_workers=8) as ex:
        loaded = dict((c, (d, err)) for c, d, err in ex.map(_get, targets))

    bench_entry = loaded.get("510300", (None, ""))[0]
    series_map: dict[str, dict[str, float]] = {}
    meta_map: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, str]] = []

    for c in clean_codes:
        entry, err = loaded.get(c, (None, "拉取失败"))
        if not entry:
            skipped.append({"code": c, "reason": err or "无日线数据"})
            continue
        dt_map = {}
        for b in entry["bars"]:
            dt = str(b.get("time") or "")[:10]
            px = _sf(b.get("close"))
            if dt and px > 0:
                dt_map[dt] = px
        if len(dt_map) >= 12:
            series_map[c] = dt_map
            meta_map[c] = entry
        else:
            skipped.append({"code": c, "reason": "有效收盘价不足"})

    if not series_map:
        return {"ok": False, "error": "所选标的均缺少足够日线数据，无法回测", "skipped": skipped}

    common_dates = sorted(set.intersection(*(set(m.keys()) for m in series_map.values())))
    bench_map: dict[str, float] = {}
    if bench_entry:
        for b in bench_entry["bars"]:
            dt = str(b.get("time") or "")[:10]
            px = _sf(b.get("close"))
            if dt and px > 0:
                bench_map[dt] = px
        if common_dates:
            with_bench = [d for d in common_dates if d in bench_map]
            if len(with_bench) >= 10:
                common_dates = with_bench

    if len(common_dates) < 10:
        # 放宽：以并集日期中最后 days 天，缺值前向填充
        all_dates = sorted(set.union(*(set(m.keys()) for m in series_map.values())))
        common_dates = all_dates[-days:]
    else:
        common_dates = common_dates[-days:]

    if len(common_dates) < 2:
        return {"ok": False, "error": "共同交易日不足，无法计算区间净值", "skipped": skipped}

    # 逐只计算净值与区间统计（含双边估算交易费）
    alloc = cash0 / len(series_map)
    stock_rows: list[dict[str, Any]] = []
    stock_curves: dict[str, list[float]] = {}

    for c, dt_map in series_map.items():
        prices: list[float] = []
        last_valid = None
        for dt in common_dates:
            if dt in dt_map:
                last_valid = dt_map[dt]
            elif last_valid is None:
                # 若首日缺价，取该票最早出现价格
                first_dt = min(dt_map.keys())
                last_valid = dt_map[first_dt]
            prices.append(last_valid)
        p0, p1 = prices[0], prices[-1]
        is_etf = bool(meta_map[c]["is_etf"])
        buy_fee = _sf(calc_fee(alloc, "BUY", is_etf, cfg))
        sell_gross = (alloc - buy_fee) * (p1 / p0) if p0 > 0 else alloc
        sell_fee = _sf(calc_fee(sell_gross, "SELL", is_etf, cfg))
        end_val = sell_gross - sell_fee
        ret_pct = round((end_val - alloc) / alloc * 100.0, 2) if alloc > 0 else 0.0

        peak = prices[0]
        mdd = 0.0
        for px in prices:
            if px >= peak:
                peak = px
            dd = (peak - px) / peak * 100.0 if peak > 0 else 0.0
            if dd > mdd:
                mdd = dd
        max_gain = round((max(prices) - p0) / p0 * 100.0, 2) if p0 > 0 else 0.0

        # 每日组合持仓市值（首日扣除买入费，末日扣除卖出费）
        curve_vals = []
        for idx, px in enumerate(prices):
            v = (alloc - buy_fee) * (px / p0) if p0 > 0 else alloc
            if idx == len(prices) - 1:
                v -= sell_fee
            curve_vals.append(v)
        stock_curves[c] = curve_vals

        stock_rows.append({
            "code": c,
            "name": meta_map[c]["name"],
            "is_etf": is_etf,
            "start_price": round(p0, 3),
            "end_price": round(p1, 3),
            "return_pct": ret_pct,
            "max_drawdown_pct": round(mdd, 2),
            "max_gain_pct": max_gain,
            "win": ret_pct > 0,
        })

    stock_rows.sort(key=lambda x: -x["return_pct"])

    # 汇总组合净值曲线 & 沪深300 基准曲线
    bench_p0 = bench_map.get(common_dates[0]) if bench_map else None
    last_bench = bench_p0
    curve: list[dict[str, Any]] = []
    daily_eq: list[float] = []
    for i, dt in enumerate(common_dates):
        eq = sum(stock_curves[c][i] for c in stock_curves)
        daily_eq.append(eq)
        port_pct = round((eq - cash0) / cash0 * 100.0, 2)
        b_pct = None
        if bench_p0 and bench_p0 > 0:
            if dt in bench_map:
                last_bench = bench_map[dt]
            if last_bench is not None:
                b_pct = round((last_bench - bench_p0) / bench_p0 * 100.0, 2)
        curve.append({"date": dt, "portfolio_pct": port_pct, "benchmark_pct": b_pct})

    final_eq = round(daily_eq[-1], 2)
    total_ret = round((final_eq - cash0) / cash0 * 100.0, 2)
    bench_ret = curve[-1]["benchmark_pct"]
    excess = round(total_ret - bench_ret, 2) if bench_ret is not None else None

    peak_eq = cash0
    port_mdd = 0.0
    for eq in daily_eq:
        if eq >= peak_eq:
            peak_eq = eq
        dd = (peak_eq - eq) / peak_eq * 100.0 if peak_eq > 0 else 0.0
        if dd > port_mdd:
            port_mdd = dd

    daily_rets = []
    for i in range(1, len(daily_eq)):
        if daily_eq[i - 1] > 0:
            daily_rets.append((daily_eq[i] - daily_eq[i - 1]) / daily_eq[i - 1])
    sharpe = None
    if len(daily_rets) >= 5:
        avg_r = sum(daily_rets) / len(daily_rets)
        std_r = math.sqrt(sum((x - avg_r) ** 2 for x in daily_rets) / len(daily_rets))
        if std_r > 1e-9:
            sharpe = round((avg_r / std_r) * math.sqrt(252.0), 2)

    wins = sum(1 for s in stock_rows if s["win"])
    win_rate = round(wins / len(stock_rows) * 100.0, 1) if stock_rows else 0.0
    avg_ret = round(sum(s["return_pct"] for s in stock_rows) / len(stock_rows), 2) if stock_rows else 0.0

    return {
        "ok": True,
        "summary": {
            "days": len(common_dates),
            "start_date": common_dates[0],
            "end_date": common_dates[-1],
            "stock_count": len(stock_rows),
            "initial_cash": round(cash0, 2),
            "final_equity": final_eq,
            "total_return_pct": total_ret,
            "benchmark_return_pct": bench_ret,
            "excess_return_pct": excess,
            "max_drawdown_pct": round(port_mdd, 2),
            "win_rate_pct": win_rate,
            "avg_stock_return_pct": avg_ret,
            "sharpe_approx": sharpe,
        },
        "curve": curve,
        "stocks": stock_rows,
        "skipped": skipped,
    }
