# -*- coding: utf-8 -*-
from __future__ import annotations

"""A 股 & ETF 智能筛选推荐（含资金预算过滤、稳健 ETF 动量轮动、代码硬排雷与行业桶去重）。"""

import threading
import time
from collections import Counter
from .events import record_pool
from . import profiles, schedules, calendar_cn as cal
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

from .config import (
    CORE_ETF_POOL,
    DEFAULT_WATCHLIST,
    LOW_PRICE_BLUECHIP_POOL,
    calc_fee,
    calc_min_lot_cost,
    estimate_roundtrip_fee,
    is_etf_code,
    normalize_code,
)
from .datasources import HARD_RISK_TERMS, fetch_tushare_basic, search_eastmoney_smart_tag
from .db import Database
from .indicators import calc_quality_momentum, compute_indicators, detect_sequoia_signals
from .market import quote_deadline, evaluate_quote_freshness, fetch_batch_quotes, fetch_klines, is_executable_quote, is_stale_quote, record_data_capability
from .news_analyzer import aggregate_news_opportunities
from .news_review import fetch_hot_stocks, fetch_market_news
from .rules_engine import evaluate_custom_rule
from .strategy import evaluate_holding_coach, generate_operation_plan

STYLE_LABELS: dict[str, str] = {
    "all": "全部 · 综合",
    "etf_rotation": "ETF 轮动",
    "ashare_steady": "A股精选",
    "sequoia": "🌊 红杉放量·RPS（Sequoia）",
    "short": "短线动量（1~8天）",
    "mid": "中线波段（1~5周）",
    "long": "长线稳健（1~3月+）",
    "news": "新闻利好驱动",
}

_ETF_META: dict[str, dict[str, Any]] = {x["code"]: x for x in CORE_ETF_POOL}
_BLUECHIP_META: dict[str, dict[str, Any]] = {x["code"]: x for x in LOW_PRICE_BLUECHIP_POOL}
_DEFENSE_ETF_CODES = {"518880", "511260", "510880", "512890", "512800"}


def market_trend(hs):
    if len(hs) >= 62:
        ind = compute_indicators(hs)
        close = float(hs[-1]["close"])
        ma20 = ind["ma20"][-1]
        ma20_prev = ind["ma20"][-6]
        ma60 = ind["ma60"][-1]
        if ma60 and ma20 and ma20_prev:
            if close < ma60 and ma20 < ma20_prev:
                return {
                    "mode": "defense",
                    "label": "🛡️ 防守模式（大盘偏弱）",
                    "max_pos_pct": 20,
                    "detail": f"沪深300ETF（¥{close:.3f}）跌破60日线（¥{ma60:.3f}）且20日线向下，优先黄金/国债/红利ETF或空仓防守，总仓位建议 ≤ 20%。",
                }
            if close >= ma60 and ma20 >= ma20_prev:
                return {
                    "mode": "normal",
                    "label": "🟢 正常轮动（大盘稳健）",
                    "max_pos_pct": 60,
                    "detail": f"沪深300ETF（¥{close:.3f}）站在60日线（¥{ma60:.3f}）上方且趋势向上，可正常按质量动量轮动，总仓位建议 ≤ 60%。",
                }
            return {
                "mode": "caution",
                "label": "🟡 震荡轻仓（结构分化）",
                "max_pos_pct": 40,
                "detail": f"沪深300ETF（¥{close:.3f}）在60日线（¥{ma60:.3f}）附近震荡，只选不追高的稳健标的，总仓位建议 ≤ 40%。",
            }


def _detect_market_regime(db: Database) -> dict[str, Any]:
    """根据沪深300ETF(510300) 与 60 日/20 日均线判断当前大盘环境（进攻轮动 vs 防守避险）。"""
    try:
        hs = fetch_klines(db, "510300", period="1d", limit=120, force_refresh=False)["bars"]
        result = market_trend(hs)
        if result:
            return result
    except Exception:
        pass
    return {
        "mode": "caution",
        "label": "🟡 震荡轻仓（参考）",
        "max_pos_pct": 40,
        "detail": "未能拉取沪深300基准均线，默认按震荡轻仓处理（总仓位建议 ≤ 40%）。",
    }


_SCREEN_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_SCREEN_CACHE_LOCK = threading.Lock()
_SCREEN_CACHE_TTL_SEC = 45.0


def clear_screen_cache() -> None:
    """清空选股短时内存缓存（供测试或强制刷新调用）。"""
    with _SCREEN_CACHE_LOCK:
        _SCREEN_CACHE.clear()


def _collect_candidates(
    ctx: Any,
    style: str,
    asset_type: str,
    max_budget: float = 0.0,
    shared_news_opp: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """汇聚候选池：CORE_ETF_POOL + 低价蓝筹池 + 指数权重 + 自选池 + 热门榜 + 快讯利好标的。"""
    db: Database = ctx.db
    pool_map: dict[str, dict[str, Any]] = {}

    def _add(code: str, name: str, is_etf: bool | int, tag: str, bucket: str = "", role: str = "offense") -> None:
        c = normalize_code(code)
        if len(c) != 6 or not c.isdigit():
            return
        etf = bool(is_etf) or is_etf_code(c)
        if asset_type == "etf" and not etf:
            return
        if asset_type == "stock" and etf:
            return
        bkt = bucket or (_ETF_META.get(c, {}).get("bucket")) or (_BLUECHIP_META.get(c, {}).get("bucket")) or tag
        rl = role or _ETF_META.get(c, {}).get("role", "offense")
        if c not in pool_map:
            pool_map[c] = {"code": c, "name": name or c, "is_etf": etf, "tags": [tag], "bucket": bkt, "role": rl}
        elif tag not in pool_map[c]["tags"]:
            pool_map[c]["tags"].append(tag)

    if shared_news_opp is None:
        news_items: list[dict[str, Any]] = []
        try:
            news_items = fetch_market_news(db, limit=25, force_refresh=False)
        except Exception:
            pass
        news_opp = aggregate_news_opportunities(news_items)
    else:
        news_opp = shared_news_opp

    if style == "all":
        # 先按代码合并各池，只拉一次快讯、只分析一次行情、做一次资金分配。
        for group in ("etf_rotation", "ashare_steady", "mid", "short", "news"):
            if (group == "etf_rotation" and asset_type == "stock") or (group == "ashare_steady" and asset_type == "etf"):
                continue
            rows, _ = _collect_candidates(ctx, group, asset_type, max_budget, shared_news_opp=news_opp)
            for item in rows:
                for tag in item["tags"]:
                    _add(item["code"], item["name"], item["is_etf"], tag, item["bucket"], item["role"])
        return list(pool_map.values()), news_opp

    code_boost = news_opp.get("code_boost") or {}

    if style == "etf_rotation":
        for item in CORE_ETF_POOL:
            _add(item["code"], item["name"], True, item.get("sector", "ETF"), item.get("bucket", ""), item.get("role", "offense"))
        return list(pool_map.values())[:19], news_opp

    if style == "ashare_steady":
        for item in LOW_PRICE_BLUECHIP_POOL:
            _add(item["code"], item["name"], False, "低价蓝筹", item.get("bucket", "蓝筹"))
        for item in DEFAULT_WATCHLIST:
            if not item.get("is_etf"):
                _add(item["code"], item["name"], False, "指数权重", "权重龙头")
        for w in db.list_watchlist():
            if not bool(w.get("is_etf")) and not is_etf_code(w.get("code", "")):
                _add(w["code"], w["name"], False, "我的自选")
        # 叠加东财妙想全市场盈利低价 A 股（免登录直连）
        try:
            if 0 < max_budget <= 1200:
                max_p = max(3, int(max_budget // 100))
                em_q = f"股价小于{max_p}元 且 市盈率大于0小于25"
            else:
                em_q = "市盈率大于0小于25 且 股息率大于2%"
            em_res = search_eastmoney_smart_tag(db, em_q, page_size=10)
            for it in (em_res.get("items") or []):
                nm = str(it.get("name") or "")
                if it.get("is_etf") or "ST" in nm.upper() or "退" in nm:
                    continue
                _add(it["code"], nm, False, "东财稳健A股", "全市场精选")
        except Exception:
            pass
        return list(pool_map.values())[:22], news_opp

    if style == "news":
        for info in sorted(code_boost.values(), key=lambda x: x["score"], reverse=True)[:10]:
            if info["score"] > 0:
                _add(info["code"], info["name"], info["is_etf"], f"利好:{info['sector']}", info["sector"])

    # 小资金预算时优先把低门槛 ETF 与低价蓝筹排到最前面，确保筛选不空手
    if 0 < max_budget <= 3000:
        for item in CORE_ETF_POOL:
            _add(item["code"], item["name"], True, item.get("sector", "ETF"), item.get("bucket", ""), item.get("role", "offense"))
        for item in LOW_PRICE_BLUECHIP_POOL:
            _add(item["code"], item["name"], False, "低价蓝筹", item.get("bucket", "蓝筹"))
        for item in DEFAULT_WATCHLIST:
            _add(item["code"], item["name"], False, "指数权重", "权重龙头")
    else:
        for item in CORE_ETF_POOL[:14]:
            _add(item["code"], item["name"], True, item.get("sector", "ETF"), item.get("bucket", ""), item.get("role", "offense"))
        for item in LOW_PRICE_BLUECHIP_POOL[:6]:
            _add(item["code"], item["name"], False, "低价蓝筹", item.get("bucket", "蓝筹"))
        for item in DEFAULT_WATCHLIST:
            _add(item["code"], item["name"], False, "指数权重", "权重龙头")

    for w in db.list_watchlist():
        _add(w["code"], w["name"], w["is_etf"], "我的自选")

    if style in ("short", "news"):
        try:
            hot = fetch_hot_stocks(db, mode="rank", force_refresh=False)
            for h in (hot.get("items") or [])[:6]:
                _add(h["code"], h["name"], h["is_etf"], "人气热议", "热门题材")
        except Exception:
            pass

    cands = list(pool_map.values())
    if style == "news":
        cands.sort(key=lambda x: (code_boost.get(x["code"], {}).get("score", 0)), reverse=True)
    return cands[:26], news_opp


def _check_hard_veto(
    name: str,
    boost_info: dict[str, Any] | None,
    ts_basic: dict[str, Any] | None,
) -> tuple[bool, list[str]]:
    """代码级硬排雷（仿 AlphaSift：命中重大利空直接封顶 ≤ 35 分，不给 AI 吹票机会）。"""
    reasons: list[str] = []
    nm = str(name or "")
    if "ST" in nm.upper() or "退" in nm:
        reasons.append("ST/退市风险股")
    if boost_info:
        ntitle = str(boost_info.get("news_title") or "")
        for kw in HARD_RISK_TERMS:
            if kw in ntitle:
                reasons.append(f"新闻命中高危词「{kw}」")
                break
    if ts_basic and ts_basic.get("risk_flag"):
        reasons.append(f"亏损股警示(PE={ts_basic.get('pe_ttm')})")
    return bool(reasons), reasons


def _score_candidate(
    ana: dict[str, Any],
    style: str,
    boost_info: dict[str, Any] | None,
    cand_meta: dict[str, Any],
    regime: dict[str, Any],
    ts_basic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dec = ana["decision"]
    ind = ana["indicators"]
    bars = ana["bars"]
    is_etf = bool(ana["is_etf"])
    close = float(dec["last_price"])
    bias20 = float(dec["bias20"] or 0.0)
    pct_5d = float(dec["pct_5d"] or 0.0)
    vol_ratio = dec.get("vol_ratio")
    ma20 = ind["ma20"][-1] if ind.get("ma20") else None
    ma60 = ind["ma60"][-1] if ind.get("ma60") else None
    dif = ind["macd"]["dif"][-1] if ind["macd"]["dif"] else 0.0
    dea = ind["macd"]["dea"][-1] if ind["macd"]["dea"] else 0.0
    recent_chan = dec.get("recent_chan_signal")
    vcp = dec.get("vcp") or {}
    closes = [float(b["close"]) for b in bars]
    qm = calc_quality_momentum(closes, window=20)
    seq = detect_sequoia_signals(bars, ind)
    lot_cost = calc_min_lot_cost(close, is_etf)

    score = 50.0
    reasons: list[str] = []

    if style in ("etf_rotation", "ashare_steady"):
        # 质量动量分：-50~+100 映射加减分
        mom_contrib = max(-22.0, min(32.0, qm["score"] * 0.45))
        score += mom_contrib
        reasons.append(f"20日质量动量 {qm['score']:+.1f}（平滑度 R²={qm['r2']:.2f}，{qm['smooth_label']}）")
        if bias20 > 6.0:
            score -= 26
            reasons.append(f"偏离20日线 +{bias20:.1f}% 过热，触发不追高红线")
        elif -1.5 <= bias20 <= 3.5:
            score += 8
            reasons.append(f"离20日线 {bias20:+.1f}%，位置温和不追高")
        if vcp.get("is_vcp"):
            score += 8
            reasons.append("缩量企稳（VCP），抛压较轻")
        if style == "etf_rotation":
            role = cand_meta.get("role", "offense")
            if regime.get("mode") == "defense":
                if role == "defense":
                    score += 22
                    reasons.insert(0, "🛡️ 当前大盘防守模式，防守资产加权优先")
                else:
                    score -= 14
                    reasons.append("当前大盘偏弱，进攻型ETF建议轻仓或等企稳")
        else:
            if seq.get("ma_volume") or seq.get("turtle_yang"):
                score += 8
                reasons.append("🌊 触发红杉稳健放量/突破信号")
        if dec["action"] == "FORBID":
            score -= 18
        elif dec["action"] == "BUY":
            score += 10
        if boost_info and boost_info["score"] > 0:
            score += min(8, boost_info["score"] * 3)
            reasons.append(f"快讯利好【{boost_info['sector']}】")
    else:
        if dec["action"] == "BUY":
            score += 24
            reasons.append("已通过 3 关安检并触发右侧买点")
        elif dec["action"] == "WAIT":
            score += 5
        elif dec["action"] == "SELL":
            score -= 22
            reasons.append("近期出现卖出/走弱信号")
        elif dec["action"] == "FORBID":
            score -= 28
            reasons.append("触发不抄底/不追高红线，暂不建议买")

        if vcp.get("is_vcp") and style in ("short", "mid", "sequoia"):
            score += 10
            reasons.append("🎯 缩量企稳（VCP），右侧低吸形态")

        if seq.get("ma_volume"):
            score += 22 if style == "sequoia" else 8
            reasons.append("🌊 均线金叉+温和放量（Sequoia形态）")
        if seq.get("turtle_yang"):
            score += 18 if style == "sequoia" else 6
            reasons.append("🐢 海龟20日突破+真阳线防诱多")

        if style == "sequoia":
            if is_etf:
                score += 6
                reasons.append("ETF 免印花税，适合稳健波段")
            if -1.5 <= bias20 <= 4.5:
                score += 8
                reasons.append(f"偏离20日线 {bias20:+.1f}%，位置不追高")
            if not seq.get("ma_volume") and not seq.get("turtle_yang"):
                score -= 6

        elif style == "short":
            if -1.5 <= bias20 <= 3.0:
                score += 12
                reasons.append(f"离 20 日线很近（{bias20:+.1f}%），位置舒服不追高")
            if is_etf:
                score += 8
                reasons.append("场内 ETF 免印花税，更适合赚小钱快进快出")
            if recent_chan and recent_chan.get("action") == "BUY":
                score += 10
                reasons.append(f"触发{recent_chan['plain_title'].split('（')[0]}")
            if vol_ratio is not None and 0.7 <= float(vol_ratio) <= 1.8:
                score += 4
            if boost_info and boost_info["score"] > 0:
                score += min(12, boost_info["score"] * 4)
                reasons.append(f"快讯利好【{boost_info['sector']}】")

        elif style == "mid":
            if ma20 and ma60 and ma20 >= ma60:
                score += 18
                reasons.append("20 日线站在 60 日线上方，中期趋势偏多")
            elif ma60 and close < ma60:
                score -= 14
                reasons.append("仍在 60 日中期均线下方")
            if dif > dea:
                score += 8
                reasons.append("MACD 金叉多头区间，动能偏强")
            if -2.0 <= bias20 <= 4.0:
                score += 8
                reasons.append("回踩不追高，适合中线波段布局")
            if boost_info and boost_info["score"] > 0:
                score += min(10, boost_info["score"] * 3)

        elif style == "long":
            if is_etf:
                score += 14
                reasons.append("宽基/行业 ETF 分散风险，不易踩个股雷")
            if ma60 and close >= ma60 * 0.98:
                score += 14
                reasons.append("价格站在 60 日长期均线附近或上方，趋势稳健")
            if abs(pct_5d) <= 4.5:
                score += 8
                reasons.append("近期波动温和，适合分批慢布局")
            if bias20 > 6.0:
                score -= 18
                reasons.append("短期偏离均线太大，等回调再看")

        elif style == "news":
            if boost_info and boost_info["score"] > 0:
                score += min(32, 14 + boost_info["score"] * 6)
                reasons.insert(0, f"新闻催化【{boost_info['sector']}】：{boost_info['news_why']}")
            elif boost_info and boost_info["score"] < 0:
                score -= 22
                reasons.insert(0, f"新闻偏利空【{boost_info['sector']}】：注意规避")
            if dec["action"] == "FORBID":
                reasons.append("虽有消息驱动但位置触发红线，等回踩再考虑")

        if boost_info and boost_info["score"] < 0 and style != "news":
            score -= 12
            reasons.append(f"相关行业【{boost_info['sector']}】有偏空消息")

    # Tushare 高股息小幅加分
    if ts_basic and ts_basic.get("dv_ttm") and float(ts_basic["dv_ttm"]) >= 4.0:
        score += 6
        reasons.append(f"高股息 {ts_basic['dv_ttm']}%（Tushare）")

    # 代码级硬排雷封顶 ≤ 35，且强制覆写 action='FORBID' 严禁任何下游买入
    hard_veto, veto_reasons = _check_hard_veto(ana["name"], boost_info, ts_basic)
    score_int = max(0, min(99, int(round(score))))
    action_out = dec["action"]
    badge_out = dec["badge"]
    if hard_veto:
        score_int = min(score_int, 35)
        action_out = "FORBID"
        badge_out = "⛔ 硬排雷禁入"
        reasons.insert(0, f"⛔ 代码硬排雷封顶：{ '、'.join(veto_reasons) }")

    stale_flag = bool(ana.get("is_stale") or is_stale_quote(ana))
    quality_out = "stale" if stale_flag else str(ana.get("quote_quality") or "fresh")
    bars_list = ana.get("bars") or []
    last_bar_date = str(ana.get("last_bar_date") or (bars_list[-1].get("time") if bars_list else ""))[:10]

    plan = dec.get("plan") or {}
    sl_price = float(plan.get("stop_loss") or round(close * 0.97, 3 if is_etf else 2))
    tp_mult = 1.02 if style in ("short", "etf_rotation") else (1.06 if style == "mid" else (1.12 if style == "long" else 1.03))
    target_price = round(close * tp_mult, 3 if is_etf else 2)

    return {
        "code": ana["code"],
        "name": ana["name"],
        "is_etf": is_etf,
        "style": style,
        "style_label": STYLE_LABELS.get(style, style),
        "score": score_int,
        "last_price": close,
        "last_pct": dec["last_pct"],
        "pct_5d": dec["pct_5d"],
        "bias20": dec["bias20"],
        "lot_cost": lot_cost,
        "bucket": cand_meta.get("bucket", ""),
        "role": cand_meta.get("role", "offense"),
        "momentum_score": qm["score"],
        "r2": qm["r2"],
        "ret_20d_pct": qm["ret_window_pct"],
        "smooth_label": qm["smooth_label"],
        "is_vcp": bool(vcp.get("is_vcp")),
        "vcp_label": vcp.get("label", ""),
        "ma_volume": bool(seq.get("ma_volume")),
        "turtle_yang": bool(seq.get("turtle_yang")),
        "ret_60d_pct": seq.get("ret_60d_pct"),
        "sequoia_tags": list(seq.get("tags") or []),
        "rps": 50,
        "hard_veto": hard_veto,
        "veto_reasons": veto_reasons,
        "pe_ttm": ts_basic.get("pe_ttm") if ts_basic else None,
        "dv_ttm": ts_basic.get("dv_ttm") if ts_basic else None,
        "action": action_out,
        "badge": badge_out,
        "headline": dec["headline"],
        "reasons": reasons[:3] if reasons else [dec["headline"]],
        "stop_loss": sl_price,
        "target_price": target_price,
        "news_sector": boost_info["sector"] if boost_info else "",
        "news_direction": boost_info["direction"] if boost_info else "",
        "news_summary": boost_info["news_title"] if boost_info else "",
        "source": ana["source"],
        "adjust": ana.get("adjust", "unknown"),
        "indicators": {**{k: (ana.get("indicators", {}).get(k) or [None])[-1] for k in ("ma5", "ma20", "ma60")},
                       "vol_ratio": dec.get("vol_ratio"), "bias20": dec.get("bias20")},
        "is_stale": stale_flag,
        "quote_quality": quality_out,
        "last_bar_date": last_bar_date,
        "market_time": str(ana.get("market_time") or ""),
        "fetched_at": str(ana.get("fetched_at") or ""),
    }


def apply_budget_and_dedupe(
    items: list[dict[str, Any]],
    max_budget: float,
    limit: int = 12,
    dedupe_sector: bool = True,
    *,
    risk_cfg: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """纯函数：按资金预算硬过滤 1 手门槛，并执行行业桶正交去重（同桶最多 1 只）。"""
    budget = float(max_budget or 0.0)
    affordable: list[dict[str, Any]] = []
    filtered_out: list[str] = []

    for it in items:
        lot_cost = float(
            it.get("lot_cost")
            or calc_min_lot_cost(float(it.get("last_price") or 0.0), bool(it.get("is_etf")), risk_cfg=risk_cfg)
        )
        it["lot_cost"] = round(lot_cost, 2)
        if budget > 0:
            if lot_cost > budget:
                filtered_out.append(f"{it.get('name', it['code'])}(1手约¥{int(round(lot_cost))})")
                continue
            it["affordable_lots"] = int(budget // lot_cost) if lot_cost > 0 else 0
        else:
            it["affordable_lots"] = 0
        affordable.append(it)

    if not any("profile_check" in it for it in affordable):
        affordable.sort(key=lambda x: (x["score"], 1 if x["action"] == "BUY" else 0, x.get("momentum_score", 0.0)), reverse=True)

    deduped_count = 0
    if dedupe_sector:
        seen_buckets: set[str] = set()
        primary: list[dict[str, Any]] = []
        overflow: list[dict[str, Any]] = []
        for it in affordable:
            bkt = str(it.get("bucket") or "").strip()
            if bkt and bkt in seen_buckets:
                deduped_count += 1
                overflow.append(it)
            else:
                if bkt:
                    seen_buckets.add(bkt)
                primary.append(it)
        final_list = primary[:limit]
    else:
        final_list = affordable[:limit]

    return final_list, {
        "filtered_out_count": len(filtered_out),
        "filtered_out_samples": filtered_out[:4],
        "deduped_count": deduped_count,
    }


def build_real_asset_trend_advice(
    total_assets: float,
    deposited_capital: float,
    total_pnl_pct: float,
    position_ratio: float,
    real_cash: float,
    regime: dict[str, Any] | None = None,
) -> dict[str, str]:
    """根据真实总资产、累计浮盈亏与仓位占比，给出通俗直接的资金级操作建议。"""
    max_pos = float((regime or {}).get("max_pos_pct", 40))
    mode_lbl = str((regime or {}).get("label") or "震荡市")
    if deposited_capital <= 0 or total_assets <= 0:
        return {
            "level": "neutral",
            "title": "先设置你的真实入场资金",
            "detail": "点击「存入/取出/校准资金」填写你真正准备投入的本金，系统就会按真实余额帮你算清每天买几手、留多少。",
        }
    if total_pnl_pct <= -3.0:
        return {
            "level": "warn",
            "title": "⚠️ 总资金回撤已超 3%，先管住手进入防守！",
            "detail": f"当前总资产较本金回撤 {total_pnl_pct:.2f}%（仓位 {position_ratio:.1f}%）。先暂停新开仓，严格检查每只持仓的止损线，绝不亏钱补仓摊平，等趋势企稳再恢复。",
        }
    if total_pnl_pct >= 2.0 and position_ratio >= 20.0:
        return {
            "level": "good",
            "title": "🎉 总资金已稳步盈利，记得抬保本锁住利润！",
            "detail": f"当前累计净浮盈 +{total_pnl_pct:.2f}%（仓位 {position_ratio:.1f}%）。赚钱不吐回是第一铁律：优先给盈利持仓点「🛡 抬保本」，跌破保本线就落袋为安。",
        }
    if position_ratio >= max_pos:
        return {
            "level": "caution",
            "title": f"✋ 当前仓位 {position_ratio:.1f}% 已达大盘风控上限（{max_pos:.0f}%）",
            "detail": f"结合当前大盘环境（{mode_lbl}），今天不要再加买新票，手里剩余 ¥{real_cash:,.1f} 现金留作防守底仓或放国债逆回购/货币 ETF 吃息。",
        }
    if position_ratio < 15.0:
        return {
            "level": "neutral",
            "title": "🌱 当前轻仓试水中，耐心等高性价比绿灯再出手",
            "detail": f"当前仓位仅 {position_ratio:.1f}%（现金 ¥{real_cash:,.1f}，浮盈亏 {total_pnl_pct:+.2f}%）。小资金最怕碎单手续费吃利润：下次只买绿灯标的，且尽量单笔 ≥ ¥300（ETF 优先免印花税）。",
        }
    return {
        "level": "good",
        "title": "✅ 总资金与仓位节奏健康，按纪律持有即可",
        "detail": f"当前仓位 {position_ratio:.1f}% / 上限 {max_pos:.0f}%（浮盈亏 {total_pnl_pct:+.2f}%）。有好绿灯可小步补齐上限，没好机会就安心拿着现有持仓与剩余现金。",
    }


def _one_line_holding_action(h: dict[str, Any], coach: dict[str, Any]) -> str:
    etf = bool(h.get("is_etf"))
    prec = 3 if etf else 2
    act = str(coach.get("coach_action") or "HOLD")
    price = float(coach.get("last_price") or h.get("avg_cost") or 0.0)
    sl = float(coach.get("stop_loss") or h.get("stop_loss") or 0.0)
    be = float(coach.get("breakeven_price") or h.get("avg_cost") or 0.0)
    qty = int(h.get("qty") or 0)
    name = str(h.get("name") or h.get("code") or "")
    prefix = f"{name}（{qty}股，现 ¥{price:.{prec}f}）："
    if act == "SELL":
        return f"{prefix}立即止损/卖出离场！已触及纪律线，不要扛单。"
    if act == "TRIM":
        return f"{prefix}建议减仓一半落袋锁利，剩余设保本 ¥{be:.{prec}f}。"
    if act == "ADD":
        return f"{prefix}趋势顺且已盈利，可考虑顺势轻加，止损抬至 ¥{be:.{prec}f}。"
    if act == "PROTECT":
        return f"{prefix}已浮盈，点击「🛡 抬保本」把止损抬到 ¥{be:.{prec}f} 锁住不亏。"
    if sl > 0:
        return f"{prefix}继续拿着不动，守住止损线 ¥{sl:.{prec}f}，不亏钱补仓。"
    return f"{prefix}继续拿着观察，先补设好硬止损线。"


def _is_candidate_quote_blocked(it: dict[str, Any]) -> bool:
    """统一判断候选行情是否过期/不可用于选股与估值（H06/H23/H41 + v2.1 QuoteFreshness）。

    - 显式 stale/expired/invalid/unavailable 或旧缓存一律拦截；
    - 携带 last_bar_date / market_time / bars 时统一走 evaluate_quote_freshness：
      * 允许 live（盘中有效实时）与 closed（午休/盘后当日收盘，绝不误判为过期！）；
      * 拦截 stale（含 H22 日期错配、未来时钟异常）、missing、historical（非当日）、delayed（盘中滞后）。
    """
    if not isinstance(it, dict):
        return True
    if bool(it.get("is_stale")):
        return True
    if str(it.get("quote_quality") or "").lower() in ("stale", "expired", "invalid", "unavailable"):
        return True
    if is_stale_quote(it):
        return True
    if it.get("last_bar_date") or it.get("market_time") or isinstance(it.get("bars"), list):
        qf = evaluate_quote_freshness(it)
        if qf.get("state") in ("live", "closed"):
            return False
        if not qf.get("tradable_for_signal"):
            return True
    return False


def build_daily_capital_plan(
    ctx: Any,
    screen_items: list[dict[str, Any]],
    market_regime: dict[str, Any] | None = None,
    real_holdings_evaluated: list[dict[str, Any]] | None = None,
    *,
    budget_cap: float | None = None,
    continuation=None,
) -> dict[str, Any]:
    """根据真实账户剩余现金、现有持仓、大盘仓位上限与佣金损耗，生成今日明确可执行操作方案。"""
    regime = market_regime or {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
    risk_cfg = ctx.db.get_risk_config()
    real_acc = ctx.db.get_real_account()
    deposited_capital = float(real_acc.get("deposited_capital") or 0.0)
    real_cash = float(real_acc.get("cash") or 0.0)

    # 评估现有实盘持仓（回答「昨天买的今天怎么办？」；H01：缺价标 UNKNOWN，绝不伪造安心持有与零盈亏）
    evaluated_rows: list[dict[str, Any]] = []
    valuation_unknown_count = 0
    if real_holdings_evaluated is not None:
        evaluated_rows = [r for r in real_holdings_evaluated if r.get("account_type", "real") == "real"]
    else:
        open_real = [h for h in ctx.db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
        for h in open_real:
            try:
                ana = ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                if _is_candidate_quote_blocked(ana):
                    raise RuntimeError("行情已过期或非当日有效报价")
                coach = evaluate_holding_coach(h, ana, usable_budget=real_cash, risk_cfg=risk_cfg, budget_known=True)
            except Exception:
                coach = {
                    "coach_action": "UNKNOWN",
                    "coach_badge": "⚠️ 行情暂不可用（估值未知）",
                    "coach_pill": "pill-wait",
                    "last_price": None,
                    "net_pnl": None,
                    "net_pnl_pct": None,
                    "stop_loss": float(h.get("stop_loss") or 0.0),
                    "breakeven_price": float(h.get("avg_cost") or 0.0),
                    "fee_warning": "",
                }
            evaluated_rows.append({**h, "coach": coach})

    holdings_mv = 0.0
    existing_actions: list[dict[str, Any]] = []
    held_map: dict[str, dict[str, Any]] = {}
    for row in evaluated_rows:
        c = row.get("coach") or {}
        raw_lp = c.get("last_price")
        is_unk = (c.get("coach_action") == "UNKNOWN") or (raw_lp is None)
        last_p = None if is_unk else float(raw_lp)
        qty = int(row.get("qty") or 0)
        mv = None if is_unk else round(qty * float(last_p), 2)
        if mv is not None:
            holdings_mv += mv
        else:
            valuation_unknown_count += 1
        code_r = str(row.get("code") or "")
        net_pnl_val = None if is_unk else float(c.get("net_pnl") or 0.0)
        net_pnl_pct_val = None if is_unk else float(c.get("net_pnl_pct") or 0.0)
        held_map[code_r] = {
            "qty": qty,
            "mv": mv,
            "net_pnl": net_pnl_val,
            "coach_action": str(c.get("coach_action") or "HOLD"),
        }
        one_line = (
            "⚠️ 行情暂不可用，请先核对真实价格与止损线，暂不新开仓。"
            if is_unk
            else _one_line_holding_action(row, c)
        )
        existing_actions.append(
            {
                "id": row.get("id"),
                "code": code_r,
                "name": row.get("name"),
                "is_etf": bool(row.get("is_etf")),
                "qty": qty,
                "avg_cost": float(row.get("avg_cost") or 0.0),
                "last_price": last_p,
                "market_value": mv,
                "net_pnl": net_pnl_val,
                "net_pnl_pct": net_pnl_pct_val,
                "coach_action": str(c.get("coach_action") or "HOLD"),
                "coach_badge": str(c.get("coach_badge") or "🟡 安心持有"),
                "coach_pill": str(c.get("coach_pill") or "pill-wait"),
                "one_line_action": one_line,
                "fee_warning": str(c.get("fee_warning") or ""),
            }
        )

    valuation_unknown_count = sum(row["market_value"] is None for row in existing_actions)
    valuation_incomplete = valuation_unknown_count > 0
    prev_snaps = ctx.db.list_real_equity_snapshots(limit=1) if hasattr(ctx.db, "list_real_equity_snapshots") else []
    last_valid_snapshot = prev_snaps[0] if prev_snaps else None

    # 旧筛选缓存的仓位配置不能覆盖本次核验。始终从原始大盘上限重算。
    if "market_cap" in regime:
        regime = {k: v for k, v in regime.items() if k not in ("single_cap", "manual")}
        regime["max_pos_pct"] = regime["market_cap"]
    regime = profiles.limits(regime, regime.get("profile", ""), risk_cfg)
    regime_max_pos_pct = regime["max_pos_pct"]
    budget_cap = profiles.effective_budget(risk_cfg, budget_cap)
    if valuation_incomplete:
        holdings_mv_out: float | None = None
        total_assets_out: float | None = None
        total_pnl_out: float | None = None
        total_pnl_pct_out: float | None = None
        position_ratio_out: float | None = None
        target_max_invest = 0.0
        deployable_cash = 0.0
        # 内部安全默认值仅用于不触发除零
        holdings_mv = round(holdings_mv, 2)
        total_assets = 0.0
        total_pnl_pct = 0.0
        position_ratio = 0.0
    else:
        holdings_mv = round(holdings_mv, 2)
        total_assets = round(real_cash + holdings_mv, 2)
        total_pnl = round(total_assets - deposited_capital, 2)
        total_pnl_pct = round((total_pnl / deposited_capital * 100.0) if deposited_capital > 0 else 0.0, 2)
        position_ratio = round((holdings_mv / total_assets * 100.0) if total_assets > 0 else 0.0, 1)
        holdings_mv_out = holdings_mv
        total_assets_out = total_assets
        total_pnl_out = total_pnl
        total_pnl_pct_out = total_pnl_pct
        position_ratio_out = position_ratio
        target_max_invest = round(total_assets * regime_max_pos_pct / 100.0, 2)
        deployable_cash = round(min(real_cash, max(0.0, target_max_invest - holdings_mv)), 2)
        # H21：若显式传入预算上限，同步约束今日可分配额度
        if budget_cap is not None:
            deployable_cash = round(min(deployable_cash, max(0.0, float(budget_cap))), 2)

    changed = (real_acc.get("account_version") != ctx.db.get_real_account().get("account_version")
               or risk_cfg != ctx.db.get_risk_config())
    if changed or risk_cfg.get("emergency_stop") or total_pnl_pct <= -3:
        deployable_cash = 0
    max_single_pos_pct = min(float(risk_cfg.get("max_single_pos_pct", 0.20)), regime.get("single_cap", 1))
    if regime.get("manual"):
        max_single_pos_pct = regime["single_cap"]
    max_single_pos_pct = min(max_single_pos_pct, regime_max_pos_pct / 100)
    max_single_order_yuan = float(risk_cfg.get("max_single_order_yuan", 20000))

    # 从筛选结果里挑出绿灯可买候选（H04：已持亏损禁止补仓；H06/H23：拦截过期行情）
    green_cands: list[dict[str, Any]] = []
    for it in (screen_items or []):
        if str(it.get("action") or "").upper() != "BUY":
            continue
        if it.get("hard_veto"):
            continue
        if _is_candidate_quote_blocked(it):
            continue
        if (it.get("quote_freshness") or it.get("market_time") or it.get("last_bar_date")) and evaluate_quote_freshness(it)["state"] != "live":
            continue
        lp_it = float(it.get("last_price") or 0.0)
        if lp_it <= 0:
            continue
        c_it = str(it.get("code") or "")
        # H04：同代码已持有时严格遵守「只赢加、绝不亏补」
        if c_it in held_map and c_it != continuation:
            hinfo = held_map[c_it]
            if hinfo["net_pnl"] is None or hinfo["net_pnl"] <= 0 or hinfo["coach_action"] != "ADD_POSITION":
                continue
        lc_it = calc_min_lot_cost(lp_it, bool(it.get("is_etf")), risk_cfg=risk_cfg)
        if lc_it <= 0:
            continue
        green_cands.append({**it, "lot_cost": lc_it})

    # 优先未持有、ETF 免税且得分高
    green_cands.sort(
        key=lambda x: (
            1 if str(x.get("code")) in held_map else 0,
            0 if bool(x.get("is_etf")) else 1,
            -float(x.get("score") or 0),
            float(x.get("lot_cost") or 0),
        )
    )

    suggested_buys: list[dict[str, Any]] = []
    hold_cash_reason = ""
    watch_next: list[dict[str, Any]] = []

    from .execution_book import outstanding, estimate
    from .db import Database as LocalDatabase
    pending_orders = outstanding(ctx.db) if isinstance(ctx.db,LocalDatabase) else []
    extra_limits = ctx.db.read_state("limits:real") if isinstance(ctx.db,LocalDatabase) else {}
    if pending_orders:
        hold_cash_reason = "有未核对委托，占用资金待确认，暂停新增"
    elif changed:
        hold_cash_reason = "账户或配置已变化，请刷新后重新核验"
    elif risk_cfg.get("emergency_stop"):
        hold_cash_reason = "急停中，暂停新增仓位"
    elif valuation_unknown_count > 0:
        hold_cash_reason = (
            f"⚠️ 有 {valuation_unknown_count} 只现有持仓行情暂不可用，无法核实真实仓位与盈亏，"
            "今日暂停分配新开仓金额，请先核对持仓！"
        )
    elif position_ratio >= regime_max_pos_pct:
        hold_cash_reason = (
            f"✋ 今日不用买新票！当前仓位已达 {position_ratio:.1f}%"
            f"（大盘风控上限 {regime_max_pos_pct:.0f}%），管住手守好现有持仓与止损线。"
        )
    elif total_pnl_pct <= -3.0:
        hold_cash_reason = (
            f"🛡 当前总资金回撤 {total_pnl_pct:.2f}%（超 -3% 防守线），今日暂停开新仓，先控风险稳住心态。"
        )
    elif not green_cands:
        hold_cash_reason = "暂不新增。请核对交易时段、行情时间、买入信号与已有持仓。"
    else:
        affordable_greens = [g for g in green_cands if float(g["lot_cost"]) <= deployable_cash]
        if not affordable_greens:
            cheapest = min(green_cands, key=lambda x: float(x["lot_cost"]))
            new_ratio = round(((holdings_mv + float(cheapest["lot_cost"])) / total_assets * 100.0) if total_assets > 0 else 100.0, 1)
            hold_cash_reason = (
                f"✋ 今日最稳做法：暂时不买新票！按当前大盘上限 {regime_max_pos_pct:.0f}%，"
                f"今日建议新增额度仅 ¥{deployable_cash:,.0f}，买不起绿灯标的 {cheapest['name']}"
                f"（1手约 ¥{float(cheapest['lot_cost']):,.0f}，若强买会让总仓位升至 {new_ratio:.1f}% 超过风控线）。"
                f"拿好现有持仓，等更低单价的绿灯机会或回踩再出手！"
            )
            watch_next = [
                {
                    "code": it["code"],
                    "name": it["name"],
                    "badge": it.get("badge", "持有观察"),
                    "lot_cost": float(it.get("lot_cost") or 0.0),
                    "last_price": float(it.get("last_price") or 0.0),
                    "is_etf": bool(it.get("is_etf")),
                }
                for it in (screen_items or [])
                if not it.get("hard_veto") and str(it.get("action") or "").upper() != "FORBID"
                and not _is_candidate_quote_blocked(it)
                and float(it.get("lot_cost") or 0.0) <= real_cash
            ][:3]
        else:
            rem_budget = deployable_cash
            max_picks = 2 if deployable_cash >= 600 else 1
            used_buckets: set[str] = set()
            for idx, cand in enumerate(affordable_greens):
                if len(suggested_buys) >= max_picks:
                    break
                bkt = str(cand.get("bucket") or "")
                if any(b["code"] == cand["code"] for b in suggested_buys) or (bkt and bkt in used_buckets):
                    continue
                price = float(cand["last_price"])
                etf = bool(cand.get("is_etf"))
                c_code = str(cand["code"])
                lot_cost = float(cand["lot_cost"])
                # H05：同步约束单票仓位上限与单笔金额上限
                existing_mv = float((held_map.get(c_code) or {}).get("mv") or 0.0)
                single_pos_room = max(0.0, total_assets * max_single_pos_pct - existing_mv)
                hard_cap = min(rem_budget, single_pos_room, max_single_order_yuan)
                lots = int(hard_cap // (price * 100))
                if extra_limits:
                    stop=float(cand.get("stop_loss") or price*(1-risk_cfg.get("default_stop_loss_pct",3)/100))
                    available=estimate(ctx.db,"real",c_code,price,stop,extra_limits,
                                       {c:h["mv"] for c,h in held_map.items()})
                    remaining=min(available.get("caps",{}).get(k,0) for k in ("可用现金","剩余总仓","当日新增"))
                    remaining-=sum(b["est_cost"] for b in suggested_buys)
                    hard_cap=min(hard_cap,max(0,remaining))
                    lots=min(lots,available["qty"]//100)
                if risk_cfg.get("real_one_lot"):
                    lots = min(lots, 1)
                # H07：全程传入当前 risk_cfg 计算真实手续费
                while lots >= 1:
                    qty = lots * 100
                    amt = qty * price
                    total_need = round(amt + calc_fee(amt, "BUY", etf, risk_cfg=risk_cfg), 2)
                    if total_need <= hard_cap + 1e-6:
                        break
                    lots -= 1
                if lots < 1:
                    continue
                if c_code.startswith("688") and lots < 2:
                    continue
                qty = lots * 100
                amt = qty * price
                buy_fee = calc_fee(amt, "BUY", etf, risk_cfg=risk_cfg)
                est_cost = round(amt + buy_fee, 2)
                rt_fee = estimate_roundtrip_fee(amt, amt, etf, risk_cfg=risk_cfg)
                rt_fee_pct = round((rt_fee / amt * 100.0) if amt > 0 else 0.0, 2)
                suggested_buys.append(
                    {
                        "code": c_code,
                        "name": cand["name"],
                        "is_etf": etf,
                        "price": price,
                        "quote_freshness": evaluate_quote_freshness(cand),
                        "suggested_qty": qty,
                        "lots": lots,
                        "available": dict(cash=real_cash, budget=rem_budget, single=round(single_pos_room, 2),
                                          order=max_single_order_yuan, total=round(target_max_invest-holdings_mv, 2)),
                        "est_cost": est_cost,
                        "buy_fee": buy_fee,
                        "roundtrip_fee": rt_fee,
                        "roundtrip_fee_pct": rt_fee_pct,
                        "fee_tip": "⚠ 金额偏小，最低佣金占比偏高" if rt_fee_pct >= 0.8 else "✅ 费率友好",
                        "stop_loss": float(cand.get("stop_loss") or 0.0),
                        "target_price": float(cand.get("target_price") or 0.0),
                        "tag": "优先建仓" if len(suggested_buys) == 0 else "分散搭配",
                        "reason": (cand.get("reasons") or [cand.get("headline", "")])[0],
                    }
                )
                rem_budget = round(max(0.0, rem_budget - est_cost), 2)
                if bkt:
                    used_buckets.add(bkt)

    if not suggested_buys and not hold_cash_reason:
        hold_cash_reason = "单只仓位或单笔额度不足以买入一手（含手续费）。"
    planned_spend = round(sum(float(b["est_cost"]) for b in suggested_buys), 2)
    remaining_cash_after = round(max(0.0, real_cash - planned_spend), 2)
    if remaining_cash_after <= 0:
        remaining_cash_advice = "当前可用现金已用完，记住不要随意借钱加杠杆，耐心等待现有持仓止盈/止损。"
    elif remaining_cash_after < 300:
        remaining_cash_advice = f"剩余 ¥{remaining_cash_after:,.2f} 现金留作应急备用金，不强行买碎单（避免最低佣金吃利润）。"
    else:
        remaining_cash_advice = (
            f"剩余 ¥{remaining_cash_after:,.2f} 现金别手痒满仓！留作大盘急跌的防守子弹。"
            f"闲置期间可在券商 App 放「国债逆回购（GC001/R-001）」或场内货币 ETF（如 511990 华宝添益 / 511880 银华日利）稳健吃利息，随用随取。"
        )

    if valuation_incomplete:
        trend_advice = (
            f"⚠️ 有 {valuation_unknown_count} 只现有持仓行情暂不可用，当前总资产估值未知（已保留上次有效快照），"
            "暂停计算新开仓股数与调仓比例。"
        )
    else:
        trend_advice = build_real_asset_trend_advice(
            total_assets=total_assets,
            deposited_capital=deposited_capital,
            total_pnl_pct=total_pnl_pct,
            position_ratio=position_ratio,
            real_cash=real_cash,
            regime=regime,
        )

    for b in suggested_buys:
        b["decision_contract"] = {
            "allow_new_buy": not valuation_incomplete,
            "allowed_direction": "BUY" if not valuation_incomplete else "BLOCKED",
            "allowed_qty": int(b.get("suggested_qty") or 0) if not valuation_incomplete else 0,
            "max_amount_yuan": float(b.get("est_cost") or 0.0) if not valuation_incomplete else 0.0,
            "fee_yuan": float(b.get("buy_fee") or 0.0),
            "blocked_reason": "" if not valuation_incomplete else hold_cash_reason,
            "account_version": real_acc.get("account_version"),
            "budget_cap": budget_cap, "regime_cap": regime_max_pos_pct,
            "available": b["available"], "held_qty": held_map.get(b["code"], {}).get("qty", 0),
            "principal": round(b["price"]*b["suggested_qty"], 2),
            "stop_loss": b["stop_loss"], "target_price": b["target_price"], "signal": "BUY",
            "source": b["quote_freshness"]["source"], "adjust": b["quote_freshness"]["adjust"],
            "checked_at": b["quote_freshness"]["checked_at"], "price_date": b["quote_freshness"]["price_date"],
            "price": b["price"], "reason_code": "", "profile": regime.get("profile", ""),
            "quote_time": b["quote_freshness"]["quote_time"],
            "quote_state": b["quote_freshness"]["state"],
            "valid_until": quote_deadline(b["quote_freshness"]),
        }
        profiles.identify(b["decision_contract"], b["code"], risk_cfg)

    return {
        "profile": regime.get("profile", ""),
        "budget_cap": budget_cap,
        "deposited_capital": round(deposited_capital, 2),
        "real_cash": round(real_cash, 2),
        "holdings_mv": holdings_mv_out,
        "total_assets": total_assets_out,
        "total_pnl": total_pnl_out,
        "total_pnl_pct": total_pnl_pct_out,
        "position_ratio": position_ratio_out,
        "valuation_incomplete": valuation_incomplete,
        "failed_holdings": valuation_unknown_count,
        "last_valid_snapshot": last_valid_snapshot,
        "regime_max_pos_pct": regime_max_pos_pct,
        "single_pct": round(max_single_pos_pct * 100, 4),
        "single_yuan": None if valuation_incomplete else round(total_assets * max_single_pos_pct, 2),
        "manual": bool(regime.get("manual")),
        "order_cap": max_single_order_yuan, "one_lot": bool(risk_cfg.get("real_one_lot")),
        "target_max_invest": target_max_invest,
        "deployable_cash": deployable_cash,
        "existing_holdings_actions": existing_actions,
        "suggested_buys": suggested_buys,
        "planned_spend": planned_spend,
        "hold_cash_reason": hold_cash_reason,
        "watch_next": watch_next,
        "remaining_cash_after_plan": remaining_cash_after,
        "remaining_cash_advice": remaining_cash_advice,
        "asset_trend_advice": trend_advice,
    }


def explain_block(item, plan, budget, quote, profile):
    reasons=[]
    if quote["state"]!="live":
        reasons.append("休市仅研究，开盘后重验" if quote["state"]=="closed" else quote.get("reason"))
    if item.get("hard_veto"):
        reasons.extend(item.get("veto_reasons") or ["风险排除"])
    if profile and not item["profile_check"]["passed"]:
        check=item["profile_check"]
        reasons.extend([c["text"] for c in check.get("checks",[]) if not c["ok"]] or [check["reason"]])
    if item["action"]!="BUY":
        reasons.append(item.get("badge") or "未出现买入信号")
    lot=item.get("lot_cost")
    if not (item.get("last_price") or 0)>0:
        reasons.insert(0,"缺少有效报价，等待更新")
    else:
        if lot and plan.get("single_yuan") is not None and lot>plan["single_yuan"]:
            reasons.append(f"一手含费 ¥{lot:.2f}，超过单只上限 ¥{plan['single_yuan']:.2f}")
        if not budget:
            reasons.append("入场预算为零")
        if not plan.get("real_cash"):
            reasons.append("实盘手工账户无可用现金")
        elif lot and lot>plan["real_cash"]:
            reasons.append(f"含费一手还差 ¥{lot-plan['real_cash']:.2f}")
    if "未核对委托" in (plan.get("hold_cash_reason") or ""):
        reasons.insert(0,plan["hold_cash_reason"])
    return " · ".join(dict.fromkeys(filter(None,reasons)))


_DUAL_RECHECK_LIMIT = 12  # 原 6 个线程最多再做两批，不为断网或停牌循环重试。


def _dual_batch(db, candidates, worker):
    """仅模拟双池。按行情时间预取，整批收齐后至多补采一轮，替换完整分析。"""
    pool = {c["code"]: c for c in candidates}
    audit = {"early": {}, "retry": {}, "missing": {}}

    def initial(c):
        try:
            cached = db.get_kline_cache(f'{c["code"]}:1d:240')
            early = ""
            if cached:
                now = cal.now_cn()
                q = evaluate_quote_freshness(cached[0], now_dt=now)
                if q["state"] == "live":
                    age = (now.replace(tzinfo=None) - datetime.fromisoformat(q["quote_time"])).total_seconds()
                    if age >= 270:
                        early = q["quote_time"]
        except Exception:
            return (c["code"], None), ""
        return worker(c, bool(early)), early

    rows = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for (code, row), early in ex.map(initial, pool.values()):
            rows[code] = row
            if early:
                audit["early"][code] = early

        now = cal.now_cn()
        expired = []
        for code, row in rows.items():
            if row is None:
                continue
            q = evaluate_quote_freshness(row, now_dt=now)
            if q["state"] == "delayed":
                expired.append((code, q["quote_time"]))
        # 基准优先。只补采已跨期的候选，不复用旧信号，也不追加第二份结果。
        expired.sort(key=lambda pair: (pair[0] != "510300", pair[1], pair[0]))
        audit["retry"] = dict(expired[:_DUAL_RECHECK_LIMIT])
        futures = [ex.submit(worker, pool[code], True) for code in audit["retry"]]
        for f in as_completed(futures):
            code, row = f.result()
            rows[code] = row

    now = cal.now_cn()
    good = []
    for code, row in rows.items():
        if row is None:
            audit["missing"][code] = "取价或分析失败"
            continue
        q = row["quote_freshness"] = evaluate_quote_freshness(row, now_dt=now)
        if q["state"] == "live":
            good.append(row)
        else:
            audit["missing"][code] = q["reason"]
    for code, _ in expired[_DUAL_RECHECK_LIMIT:]:
        if code in audit["missing"]:
            audit["missing"][code] += "（已达补采上限）"
    return good, audit


def screen_recommendations(
    ctx: Any,
    style: str = "etf_rotation",
    asset_type: str = "all",
    limit: int = 12,
    max_budget: float | None = None,
    dedupe_sector: bool = True,
    profile: str = "",
    paper_only: bool = False,
    paper_regime=None,
    research_codes=None,
    dual_pool: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """按风格、资产类型与用户可用资金预算筛选推荐 A 股与 ETF。"""
    import copy as _copy

    st = style if style in STYLE_LABELS else "etf_rotation"
    if st == "etf_rotation":
        at = "etf"
    elif st == "ashare_steady":
        at = "stock"
    else:
        at = asset_type if asset_type in ("all", "etf", "stock") else "all"

    budget = profiles.budget_limit(max_budget) if paper_only else profiles.effective_budget(ctx.db.get_risk_config(), max_budget)
    use_cache = (
        not force_refresh
        and research_codes is None
        and not paper_only
        and paper_regime is None
        and not dual_pool
    )
    cache_key = (
        str(getattr(ctx.db, "db_path", "")),
        st,
        at,
        int(limit),
        round(float(budget), 2),
        bool(dedupe_sector),
        str(profile or ""),
        bool(paper_only),
        bool(dual_pool),
    )
    if use_cache:
        with _SCREEN_CACHE_LOCK:
            hit = _SCREEN_CACHE.get(cache_key)
            if hit and (time.time() - hit[0] < _SCREEN_CACHE_TTL_SEC):
                return _copy.deepcopy(hit[1])

    batch = time.time_ns()

    regime = paper_regime or _detect_market_regime(ctx.db)
    if not paper_only:
        ctx.db.set_kline_cache("market_regime", regime)
    regime = profiles.limits(regime, profile, None if paper_only else ctx.db.get_risk_config())
    candidates, news_opp = _collect_candidates(ctx, st, at, max_budget=budget)
    research = research_codes is not None
    if research:
        seen = {x["code"] for x in candidates}
        for code, name in sorted(research_codes.items()):
            if code not in seen and len(code)==6 and code.isdigit():
                candidates.append(dict(code=code,name=name,is_etf=is_etf_code(code),tags=["历史与盯盘复核"]))
    boost_map = news_opp.get("code_boost") or {}
    has_tushare = bool(str(ctx.db.get_datasource_config().get("tushare_token") or "").strip())

    risk_cfg = ctx.db.get_risk_config()
    raw_items: list[dict[str, Any]] = []
    failed_codes: list[str] = []

    def _worker(c: dict[str, Any], force=False) -> tuple[str, dict[str, Any] | None]:
        try:
            ana = ctx.analyze_symbol(c["code"], period="1d", force_refresh=force, **({"research": True} if research else {}))
            if not ana.get("name") or ana["name"] == c["code"]:
                ana["name"] = c["name"]
            ts_basic = fetch_tushare_basic(ctx.db, c["code"]) if (has_tushare and not ana.get("is_etf")) else None
            if st == "all":
                base = "etf_rotation" if c["is_etf"] else "ashare_steady"
                parts = [_score_candidate(ana, kind, boost_map.get(c["code"]), c, regime, ts_basic=ts_basic)
                         for kind in (base, "sequoia", "short", "mid", "news")]
                if research:
                    parts.append(_score_candidate(ana,"long",boost_map.get(c["code"]),c,regime,ts_basic=ts_basic))
                scored = dict(parts[0])
                scores = {item["style"]: item["score"] for item in parts}
                scored.update(style=st, style_label=STYLE_LABELS[st], component_scores=scores,
                              score=round(sum(scores.values()) / len(scores), 1))
                scored["reasons"] = list(dict.fromkeys(r for item in parts for r in item["reasons"]))
            else:
                scored = _score_candidate(ana, st, boost_map.get(c["code"]), c, regime, ts_basic=ts_basic)
            if profile:
                scored["profile_check"] = profiles.evaluate(ana, profile, quote=evaluate_quote_freshness(ana))
                scored["profile_history"] = profiles.history(ana, profile, risk_cfg)
                if not scored["profile_check"]["passed"] and scored.get("action") == "BUY":
                    scored.update(action="WAIT", badge="等待条件")
                levels = generate_operation_plan(ana, budget, risk_cfg)
                scored.update(stop_loss=levels["stop_loss"], target_price=levels["take_profit_1"],
                              buy_low=levels["buy_low"], buy_high=levels["buy_high"])
                if scored["action"] == "BUY" and not levels["buy_low"] <= scored["last_price"] <= levels["buy_high"]:
                    scored.update(action="WAIT", badge="等待回到计划区间")
                    scored["reasons"].insert(0, "现价不在计划区间")
            scored.update(same_clock=ana.get("same_clock"),depth=ana.get("depth",{}),last_volume=(ana.get("bars") or [{}])[-1].get("volume"),
                          suspended=ana.get("suspended"), limit_up=ana.get("limit_up"), limit_down=ana.get("limit_down"))
            if research:
                scored["indicators"]["ma10"] = (ana["indicators"].get("ma10") or [None])[-1]
                scored["chan_buy"] = (ana["decision"].get("recent_chan_signal") or {}).get("action") == "BUY"
                scored["news_positive"] = (boost_map.get(c["code"]) or {}).get("score",0)>0
                if not dual_pool:
                    news = boost_map.get(c["code"]) or {}
                    scored.update(news_source=news.get("news_source",""), news_at=news.get("news_at",""))
            scored["pool_tags"] = c.get("tags", [])
            return c["code"], scored
        except Exception:
            return c["code"], None

    audit = None
    if dual_pool and paper_only and research and st == "all":
        raw_items, audit = _dual_batch(ctx.db, candidates, _worker)
        failed_codes = list(audit["missing"])
    else:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(_worker, c) for c in candidates]
            for f in as_completed(futs):
                cc, r = f.result()
                if r is not None:
                    raw_items.append(r)
                else:
                    failed_codes.append(cc)

    stale_count = sum(1 for x in raw_items if _is_candidate_quote_blocked(x))

    # v2.1：为每只候选附加统一 QuoteFreshness
    for it in raw_items:
        if not isinstance(it.get("quote_freshness"), dict):
            it["quote_freshness"] = evaluate_quote_freshness(it)

    # 横向计算欧奈尔 RPS 百分位（H20：仅纳入有效 60 日样本；全部同分或样本不足给中性 50，不发 RPS强势）
    valid_ret_items = [x for x in raw_items if x.get("ret_60d_pct") is not None]
    if len(valid_ret_items) >= 2:
        vals = [float(x["ret_60d_pct"]) for x in valid_ret_items]
        if max(vals) == min(vals):
            for it in raw_items:
                it["rps"] = 50
        else:
            total_n = len(vals)
            for it in valid_ret_items:
                rv = float(it["ret_60d_pct"])
                less_cnt = sum(1 for v in vals if v < rv)
                eq_cnt = sum(1 for v in vals if v == rv)
                rps = int(round((less_cnt + 0.5 * (eq_cnt - 1)) / (total_n - 1) * 100.0))
                it["rps"] = rps
                if rps >= 75 and not it.get("hard_veto") and it.get("action") != "FORBID":
                    tags = list(it.get("sequoia_tags") or [])
                    if "RPS强势" not in tags:
                        tags.append("RPS强势")
                    it["sequoia_tags"] = tags
                    if st == "sequoia":
                        it["score"] = min(99, it["score"] + 14)
                        it["reasons"] = [f"🚀 RPS 相对强度 {rps}（60日 {it['ret_60d_pct']:+.1f}%）"] + list(it["reasons"][:2])
                    elif st != "all" and it["score"] < 96 and not it.get("hard_veto"):
                        it["score"] = min(99, it["score"] + 3)
            for it in raw_items:
                if it.get("ret_60d_pct") is None:
                    it["rps"] = 50
    else:
        for it in raw_items:
            it["rps"] = 50

    # v2.1：多策略四维打分拆解（趋势 / 量能 / 风险 / 资金）+ 反对意见 + 自定义规则匹配
    enabled_custom_rules: list[dict[str, Any]] = []
    if hasattr(ctx.db, "list_custom_rules"):
        try:
            enabled_custom_rules = ctx.db.list_custom_rules(enabled_only=True)
        except Exception:
            enabled_custom_rules = []

    for it in raw_items:
        ind = it.get("indicators") if isinstance(it.get("indicators"), dict) else {}
        act = str(it.get("action") or "WAIT").upper()
        bias20 = ind.get("bias20", it.get("bias20"))
        vol_ratio = ind.get("vol_ratio", it.get("vol_ratio"))
        ma20 = ind.get("ma20")
        ma60 = ind.get("ma60")
        last_p = float(it.get("last_price") or 0.0)
        qf = it.get("quote_freshness") if isinstance(it.get("quote_freshness"), dict) else {}
        opposing: list[str] = []
        matched_strats: list[str] = []
        if it.get("profile_check", {}).get("passed") and not _is_candidate_quote_blocked(it):
            matched_strats.append(it["profile_check"]["label"] + "条件符合")
        for tg in (it.get("sequoia_tags") or []):
            if tg:
                matched_strats.append(str(tg))

        # 趋势维度
        if act == "FORBID" or (ma20 is not None and last_p > 0 and last_p < float(ma20) * 0.96):
            trend_dim = {"status": "fail", "label": "趋势走弱", "detail": "跌破 20 日线或触发红灯"}
            opposing.append("均线趋势走弱/破位")
        elif ma20 is not None and last_p >= float(ma20) and (ma60 is None or float(ma20) >= float(ma60) * 0.985):
            trend_dim = {"status": "pass", "label": "趋势向上", "detail": f"站稳 20 日线 · RPS {it.get('rps', 50)}"}
        else:
            trend_dim = {"status": "warn", "label": "震荡观察", "detail": f"方向待确认 · RPS {it.get('rps', 50)}"}

        # 量能维度
        if vol_ratio is None:
            vol_dim = {"status": "warn", "label": "量能未知", "detail": "缺少量比数据"}
        else:
            vr = float(vol_ratio)
            if 0.85 <= vr <= 2.2:
                vol_dim = {"status": "pass", "label": "量能健康", "detail": f"量比 {vr:.2f}"}
            elif vr > 2.2:
                vol_dim = {"status": "warn", "label": "放量偏急", "detail": f"量比 {vr:.2f}，防追高"}
                opposing.append(f"量比偏高 ({vr:.2f})，谨防放量滞涨")
            else:
                vol_dim = {"status": "warn", "label": "交投偏弱", "detail": f"量比 {vr:.2f}"}

        # 风险维度（乖离 + 硬排雷 + 行情新鲜度）
        if it.get("hard_veto"):
            risk_dim = {"status": "fail", "label": "硬排雷拦截", "detail": "；".join(it.get("veto_reasons") or ["存在硬风险"])[:60]}
            opposing.append(risk_dim["detail"])
        elif qf.get("state") in ("stale", "missing"):
            risk_dim = {"status": "fail", "label": "行情过期", "detail": str(qf.get("reason") or "行情失效")}
            opposing.append("行情已过期或日期错配")
        elif qf.get("state") in ("unknown", "delayed"):
            risk_dim = {"status": "unknown", "label": "报价待核实", "detail": qf.get("reason", "")}
            opposing.append("时间未知或报价延迟")
        elif bias20 is None:
            opposing.append("缺少 20 日均线偏离数据")
            risk_dim = {"status": "unknown", "label": "风险未知", "detail": "缺少 BIAS20"}
        elif bias20 is not None and float(bias20) > 5.0:
            risk_dim = {"status": "fail", "label": "乖离过高", "detail": f"BIAS20 +{float(bias20):.1f}%"}
            opposing.append(f"离 20 日线偏远 (+{float(bias20):.1f}%)，属追高区")
        elif bias20 is not None and float(bias20) > 3.5:
            risk_dim = {"status": "warn", "label": "略偏高", "detail": f"BIAS20 +{float(bias20):.1f}%"}
            opposing.append(f"乖离率略高 (+{float(bias20):.1f}%)")
        else:
            b_txt = f"BIAS20 {float(bias20):+.1f}%" if bias20 is not None else "风险可控"
            risk_dim = {"status": "pass", "label": "偏离在范围内", "detail": f"{b_txt} · {qf.get('label', '')}"}

        # 资金维度（1 手门槛 & ETF 免税）
        lc_it = float(calc_min_lot_cost(last_p, bool(it.get("is_etf")), risk_cfg=risk_cfg) if last_p > 0 else 0.0)
        it["lot_cost"] = lc_it
        if research:
            cap_dim = {"status":"unknown","label":"待账户复核","detail":f"一手含费 ¥{lc_it:.2f}"}
        elif lc_it > budget:
            cap_dim = {"status": "fail", "label": "超预算", "detail": f"1手 ¥{lc_it:.0f} > 预算 ¥{budget:.0f}"}
            opposing.append(f"1 手约 ¥{lc_it:.0f} 超出预算")
        elif bool(it.get("is_etf")):
            cap_dim = {"status": "pass", "label": "ETF低费", "detail": f"1手 ¥{lc_it:.0f} · 免印花税"}
        elif lc_it > 0 and lc_it < 300:
            cap_dim = {"status": "warn", "label": "佣金偏高", "detail": f"1手 ¥{lc_it:.0f}，注意最低佣金"}
            opposing.append("单笔金额偏小，最低佣金占比可能偏高")
        else:
            cap_dim = {"status": "pass", "label": "买得起", "detail": f"1手 ¥{lc_it:.0f}"}

        # 自定义白名单规则求值
        custom_matches: list[dict[str, Any]] = []
        for rule in enabled_custom_rules:
            try:
                ev = evaluate_custom_rule(rule, {**it, "indicators": ind})
                custom_matches.append(ev)
                if ev["matched"]:
                    matched_strats.append(f"规则:{ev['rule_name']}")
            except Exception:
                custom_matches.append(dict(rule_name=rule.get("name","自定义"),matched=False,
                                           failed_conditions=["规则输入缺失或计算异常"]))

        it["dimensions"] = {
            "trend": trend_dim,
            "volume": vol_dim,
            "risk": risk_dim,
            "capital": cap_dim,
        }
        it["matched_strategies"] = list(dict.fromkeys(matched_strats))
        it["opposing_reasons"] = list(dict.fromkeys(opposing))
        it["custom_rule_matches"] = custom_matches

    if st == "all":
        raw_items.sort(key=lambda x: (-x["score"], x["code"]))
    elif profile:
        raw_items.sort(key=lambda x: (_is_candidate_quote_blocked(x), x.get("hard_veto", False), not x["profile_check"]["passed"],
                                      x["action"] != "BUY", -x["score"], x["code"]))
    if research:
        # 不让入场预算或行业去重提前截掉观察池，也不写入实盘计划。
        return dict(items=raw_items, market_regime=regime, missing=sorted(failed_codes),
                    **({"scan_audit": audit} if audit is not None else {}))
    final_items, filter_meta = apply_budget_and_dedupe(
        raw_items,
        max_budget=budget,
        limit=limit,
        dedupe_sector=dedupe_sector,
        risk_cfg=risk_cfg,
    )

    # 模拟选股在此返回，不读取实盘现金、持仓或写入人工计划候选缓存。
    if paper_only:
        return dict(items=final_items, failed_count=len(failed_codes), market_regime=regime,
                    unverified=not raw_items or any(i["quote_freshness"]["state"] != "live" for i in raw_items),
                    missing=sorted(failed_codes + [i["code"] for i in raw_items if i["quote_freshness"]["state"] != "live"]))
    capital_plan = build_daily_capital_plan(
        ctx,
        final_items,
        regime,
        budget_cap=budget,
    )
    # H19：全部候选分析失败时明确提示数据异常，不误称「今日无绿灯信号」
    if len(raw_items) == 0 and len(failed_codes) > 0:
        capital_plan["hold_cash_reason"] = (
            f"⚠️ 本轮候选池 {len(failed_codes)}/{len(candidates)} 只行情拉取失败，无法评估机会，请稍后重试！"
        )

    pool_key = f"{st}:{at}" + (f":{profile}:v1" if profile else "")
    label = STYLE_LABELS[st] + (" · " + regime["profile_label"] if profile else "")
    pool_changes = record_pool(ctx.db, pool_key, label, raw_items, batch)
    allocations = {b["code"]: b["decision_contract"] for b in capital_plan.get("suggested_buys", [])}
    now=cal.now_cn()
    # 手动筛选不会自动重跑，给出下一个可复核时刻，避开午休和休市。
    slot=schedules.policy({"radar_enabled":True},"radar",now)
    retry=schedules.next_time(slot,dict(day=str(now.date()),started=now.timestamp()),now)
    for it in final_items:
        it["next_at"]=retry
        it["decision_contract"] = allocations.get(it["code"], {
            "allow_new_buy": False, "allowed_qty": 0, "allowed_direction": "WAIT",
            "blocked_reason": capital_plan.get("hold_cash_reason") or "未获资金分配",
        })

        dc = it["decision_contract"]
        if not dc.get("decision_id"):
            qf = it.get("quote_freshness") or evaluate_quote_freshness(it)
            dc["blocked_reason"] = explain_block(it,capital_plan,budget,qf,profile) or dc["blocked_reason"]
            dc.update(price=it.get("last_price"), quote_state=qf["state"], quote_time=qf["quote_time"],
                      signal=it.get("action"), profile=profile, budget_cap=budget, reason_code="BLOCKED",
                      max_amount_yuan=0, fee_yuan=0, account_version=ctx.db.get_real_account()["account_version"])
            profiles.identify(dc, it["code"], ctx.db.get_risk_config())
        dc.update(snapshot_id=str(batch), pool_key=pool_key, style=st)
    if st == "all":
        final_items.sort(key=lambda x: (-x["score"], x["code"]))
    elif profile:
        final_items.sort(key=lambda x: x["code"] not in allocations)
    vetoed_count = sum(1 for x in raw_items if x.get("hard_veto"))
    sources_used = sorted({str((x.get("quote_freshness") or {}).get("source") or x.get("source") or "") for x in raw_items if (x.get("quote_freshness") or {}).get("source") or x.get("source")})
    eff_dates = sorted({str((x.get("quote_freshness") or {}).get("price_date") or x.get("last_bar_date") or "") for x in raw_items if (x.get("quote_freshness") or {}).get("price_date") or x.get("last_bar_date")})
    eff_date = ", ".join(eff_dates)
    pool_label = f"{STYLE_LABELS[st]}池"
    cov_status = "unavailable" if not raw_items else ("degraded" if (failed_codes or stale_count or len(eff_dates) > 1) else "ready")
    banner_text = (
        f"当前覆盖{pool_label}：成功 {len(raw_items)}/{len(candidates)}，失败 {len(failed_codes)}，过期 {stale_count}，硬排雷 {vetoed_count}"
        + (f"｜数据日 {eff_date}" if eff_date else "")
    )
    coverage_summary = {
        "pool_label": pool_label, "batch": str(batch),
        "date_counts": dict(Counter(x.get("last_bar_date") or "未知" for x in raw_items)),
        "valid_count": len(raw_items) - stale_count,
        "outcome": "empty" if not candidates else "failed" if not raw_items else "filtered" if not final_items else "scanned",
        "status": cov_status,
        "requested_count": len(candidates),
        "success_count": len(raw_items),
        "failed_count": len(failed_codes),
        "stale_count": stale_count,
        "vetoed_count": vetoed_count,
        "passed_count": len(final_items),
        "failed_codes": failed_codes[:20],
        "sources": sources_used,
        "effective_date": eff_date,
        "banner_text": banner_text if candidates else "候选来源为空，未建立基线",
    }
    if enabled_custom_rules:
        ctx.db.record_review("screen_query","可视化规则",dict(
            at=now.strftime("%Y-%m-%d %H:%M:%S"),style=st,profile=profile,coverage=coverage_summary,
            rules=[{k:r.get(k) for k in ("id","name","conditions","scope","logic")} for r in enabled_custom_rules],
            missing=sorted(failed_codes),rows=[dict(code=x["code"],checks=x["custom_rule_matches"],
            quote=x["quote_freshness"]["state"]) for x in raw_items]))
    record_data_capability(
        "daily_kline",
        status=cov_status,
        source=",".join(sources_used[:2]) if sources_used else "",
        effective_date=eff_date,
        ok_count=len(raw_items),
        fail_count=len(failed_codes),
        detail=banner_text,
    )

    snapshot_id = str(batch)
    snapshot = {
        "id": snapshot_id, "items": final_items, "budget": budget, "regime": regime,
        "risk_flags": {x["code"]: x.get("veto_reasons") for x in raw_items if x.get("hard_veto")},
    }
    ctx.db.record_review("screen", snapshot_id, dict(snapshot, coverage=coverage_summary, pool=pool_key,
                         universe=[x.get("code") for x in candidates], changes=pool_changes))
    if profile:
        cache_key = "manual_screen:" + pool_key
        with ctx.db.transaction(immediate=True):
            previous = ctx.db.get_kline_cache(cache_key)
            if not previous or int(previous[0].get("id", 0)) < batch:
                ctx.db.set_kline_cache(cache_key, snapshot)
    # H42：手动选股同样更新参考卡共享缓存（消费者读取时仍逐条校验行情有效性与实时现金）
    if st in ("etf_rotation", "ashare_steady"):
        ctx.db.set_kline_cache(
            "ths_cards:screener_candidates:v2",
            {"strategy": st, "items": final_items, "capital_plan": capital_plan, "regime": regime, "budget": budget},
        )

    result_payload = {
        "snapshot_id": snapshot_id, "profile": profile,
        "matched_count": sum(it.get("profile_check", {}).get("passed", False) and not it.get("hard_veto") and it["action"] not in ("FORBID", "SELL")
                             and not _is_candidate_quote_blocked(it) for it in final_items),
        "style": st,
        "style_label": STYLE_LABELS[st],
        "asset_type": at,
        "usable_budget": budget,
        "market_regime": regime,
        "candidate_count": len(candidates),
        "scanned_count": len(raw_items),
        "failed_count": len(failed_codes),
        "failed_codes": failed_codes[:20],
        "stale_count": stale_count,
        "vetoed_count": vetoed_count,
        "filtered_out_count": filter_meta["filtered_out_count"],
        "filtered_out_samples": filter_meta["filtered_out_samples"],
        "deduped_count": filter_meta["deduped_count"],
        "coverage_summary": coverage_summary,
        "pool_changes": pool_changes,
        "hot_news_sectors": (news_opp.get("sectors") or [])[:5],
        "items": final_items,
        "capital_plan": capital_plan,
        "source_label": "、".join(sources_used) or "未取得行情",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if use_cache:
        with _SCREEN_CACHE_LOCK:
            _SCREEN_CACHE[cache_key] = (time.time(), _copy.deepcopy(result_payload))
    return result_payload


def _simulate_symbol_backtest(
    code: str,
    name: str,
    is_etf: bool,
    bars: list[dict[str, Any]],
    style: str,
    risk_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """单只标的近 120 根日 K 线无未来数据重放回测（收盘确认信号次日开盘成交、严格 T+1、扣除真实费用）。"""
    n = len(bars)
    if n < 65:
        return []
    ind = compute_indicators(bars)
    ma5 = ind["ma5"]
    ma20 = ind["ma20"]
    ma60 = ind["ma60"]
    bias20 = ind["bias20"]

    if style == "mid":
        tp_pct, sl_pct, max_days = 0.06, 0.05, 25
    elif style == "long":
        tp_pct, sl_pct, max_days = 0.12, 0.07, 60
    else:
        tp_pct, sl_pct, max_days = 0.02, 0.03, 8

    start = max(60, n - 120)
    trades: list[dict[str, Any]] = []
    in_pos = False
    pending_entry = False
    entry_idx = 0
    entry_price = 0.0

    for i in range(start, n):
        b = bars[i]
        close = float(b["close"])
        opn = float(b["open"])
        pct = float(b.get("pct") or 0.0)
        m5 = ma5[i]
        m20 = ma20[i]
        m20_p = ma20[i - 3] if i >= 3 else None
        m60 = ma60[i]
        b20 = bias20[i]

        # 上一根收盘确认的买入信号，在当前可交易日开盘成交（杜绝偷看收盘后跳空收益）
        if not in_pos and pending_entry:
            pending_entry = False
            if opn > 0:
                in_pos = True
                entry_idx = i
                entry_price = opn
                # 严格 T+1：当日买入不可当日卖出，跳过卖出判定
                continue

        if not in_pos:
            if m20 is None or m20_p is None or b20 is None or pct > 4.0:
                continue
            if style == "mid":
                enter = m60 is not None and m20 >= m60 and -2.0 <= b20 <= 3.8 and close > opn
            elif style == "long":
                enter = m60 is not None and close >= m60 * 0.99 and -3.0 <= b20 <= 3.0 and close >= float(bars[i - 1]["close"])
            else:
                enter = m20 >= m20_p * 0.998 and -1.5 <= b20 <= 3.2 and close > opn and pct >= 0.05
            if enter and i < n - 1:
                pending_entry = True
        else:
            hold_days = i - entry_idx
            if hold_days < 1:
                continue
            gross_ret = (close - entry_price) / entry_price
            exit_reason = ""
            if gross_ret <= -sl_pct:
                exit_reason = "硬止损"
            elif gross_ret >= tp_pct:
                exit_reason = "小目标止盈"
            elif style in ("short", "news") and gross_ret > 0.005 and m5 is not None and close < m5:
                exit_reason = "盈利破5日线落袋"
            elif style == "mid" and m20 is not None and close < m20:
                exit_reason = "破20日线离场"
            elif style == "long" and m60 is not None and close < m60 * 0.985:
                exit_reason = "破60日线离场"
            elif hold_days >= max_days or i == n - 1:
                exit_reason = "到期平仓"

            if exit_reason:
                amt_buy = 10000.0
                amt_sell = amt_buy * (1.0 + gross_ret)
                fee = calc_fee(amt_buy, "BUY", is_etf, risk_cfg=risk_cfg) + calc_fee(amt_sell, "SELL", is_etf, risk_cfg=risk_cfg)
                net_ret_pct = (amt_sell - fee - amt_buy) / amt_buy * 100.0
                trades.append(
                    {
                        "code": code,
                        "name": name,
                        "is_etf": is_etf,
                        "entry_date": str(bars[entry_idx]["time"]),
                        "exit_date": str(b["time"]),
                        "entry_price": round(entry_price, 3 if is_etf else 2),
                        "exit_price": round(close, 3 if is_etf else 2),
                        "hold_days": hold_days,
                        "net_return_pct": round(net_ret_pct, 2),
                        "exit_reason": exit_reason,
                    }
                )
                in_pos = False

    return trades


def _run_etf_rotation_backtest(ctx: Any) -> dict[str, Any]:
    """近 120 交易日 ETF 质量动量轮动回测（每 5 个交易日调仓，含大盘防守开关与真实 ETF 费率）。"""
    sample_codes = ["510300", "159915", "510880", "518880", "511260", "512480", "512880", "159928", "512010", "516160"]
    series_map: dict[str, dict[str, Any]] = {}

    def _load(c: str) -> tuple[str, dict[str, Any] | None]:
        try:
            m = fetch_klines(ctx.db, c, period="1d", limit=220, force_refresh=False)
            if len(m["bars"]) >= 80:
                return c, m
        except Exception:
            pass
        return c, None

    with ThreadPoolExecutor(max_workers=5) as ex:
        for c, m in ex.map(_load, sample_codes):
            if m:
                series_map[c] = m

    if "510300" not in series_map or len(series_map) < 3:
        return {
            "style": "etf_rotation",
            "style_label": STYLE_LABELS["etf_rotation"],
            "asset_type": "etf",
            "sample_count": len(series_map),
            "trade_count": 0,
            "win_count": 0,
            "win_rate": None,
            "avg_return_pct": 0.0,
            "total_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "hs300_return_pct": 0.0,
            "excess_return_pct": 0.0,
            "recent_trades": [],
            "source_label": "ETF 质量动量轮动回测（行情样本不足，请稍后重试）",
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # 按日期对齐
    date_sets = [{str(b["time"]) for b in m["bars"]} for m in series_map.values()]
    common_dates = sorted(set.intersection(*date_sets))
    if len(common_dates) < 70:
        common_dates = sorted({str(b["time"]) for b in series_map["510300"]["bars"]})

    open_by_code: dict[str, dict[str, float]] = {
        c: {str(b["time"]): float(b.get("open") or b["close"]) for b in m["bars"]} for c, m in series_map.items()
    }
    close_by_code: dict[str, dict[str, float]] = {
        c: {str(b["time"]): float(b["close"]) for b in m["bars"]} for c, m in series_map.items()
    }
    name_by_code = {c: (m["name"] if m.get("name") else _ETF_META.get(c, {}).get("name", c)) for c, m in series_map.items()}
    hs_closes_full = [close_by_code["510300"].get(d, 0.0) for d in common_dates]

    start_idx = max(60, len(common_dates) - 120)
    rebalance_step = 5
    trades: list[dict[str, Any]] = []
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    risk_cfg = ctx.db.get_risk_config()

    for i in range(start_idx, len(common_dates) - 2, rebalance_step):
        # H25：收盘确定信号后，最早在下一交易日（i + 1）开盘成交，消除同日收盘价选股兼成交
        entry_i = i + 1
        exit_i = min(len(common_dates) - 1, entry_i + rebalance_step)
        if exit_i <= entry_i:
            break
        d_in = common_dates[entry_i]
        d_out = common_dates[exit_i]

        # 大盘择时开关（仅使用截至信号日 i 收盘的历史数据）
        hs_hist = [x for x in hs_closes_full[: i + 1] if x > 0]
        hs_ma60 = sum(hs_hist[-60:]) / 60.0 if len(hs_hist) >= 60 else hs_hist[-1]
        hs_ma20_now = sum(hs_hist[-20:]) / 20.0 if len(hs_hist) >= 20 else hs_hist[-1]
        hs_ma20_prev = sum(hs_hist[-25:-5]) / 20.0 if len(hs_hist) >= 25 else hs_ma20_now
        defense_mode = hs_hist[-1] < hs_ma60 and hs_ma20_now < hs_ma20_prev

        best_code = None
        best_score = -9999.0
        for c in series_map:
            if defense_mode and c not in _DEFENSE_ETF_CODES:
                continue
            hist = [close_by_code[c].get(d, 0.0) for d in common_dates[: i + 1]]
            hist = [x for x in hist if x > 0]
            if len(hist) < 25:
                continue
            ma20 = sum(hist[-20:]) / 20.0
            bias20 = (hist[-1] - ma20) / ma20 * 100.0
            if bias20 > 6.0:
                continue
            qm = calc_quality_momentum(hist, window=20)
            sc = qm["score"] + (12.0 if (defense_mode and c in _DEFENSE_ETF_CODES) else 0.0)
            if sc > best_score:
                best_score = sc
                best_code = c

        if not best_code:
            continue
        p_in = open_by_code[best_code].get(d_in, 0.0)
        p_out = close_by_code[best_code].get(d_out, 0.0)
        if p_in <= 0 or p_out <= 0:
            continue
        # H26：持有期内逐日按收盘价盯市更新峰值与最大回撤，完整反映中途下跌（如 10 -> 8 -> 10）
        for k in range(entry_i, exit_i):
            p_k = close_by_code[best_code].get(common_dates[k], 0.0)
            if p_k > 0:
                mtm_eq = equity * (1.0 + ((p_k - p_in) / p_in) * 0.50)
                peak = max(peak, mtm_eq)
                max_dd = max(max_dd, (peak - mtm_eq) / peak * 100.0)

        gross = (p_out - p_in) / p_in
        amt_b = 10000.0
        amt_s = amt_b * (1.0 + gross)
        fee = calc_fee(amt_b, "BUY", True, risk_cfg=risk_cfg) + calc_fee(amt_s, "SELL", True, risk_cfg=risk_cfg)
        net_ret_pct = (amt_s - fee - amt_b) / amt_b * 100.0
        equity *= 1.0 + (net_ret_pct / 100.0) * 0.50  # 防守仓位假设 50% 滚动
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)

        trades.append(
            {
                "code": best_code,
                "name": name_by_code.get(best_code, best_code),
                "is_etf": True,
                "entry_date": d_in,
                "exit_date": d_out,
                "entry_price": round(p_in, 3),
                "exit_price": round(p_out, 3),
                "hold_days": exit_i - i,
                "net_return_pct": round(net_ret_pct, 2),
                "exit_reason": "🛡️防守轮动" if defense_mode else "5日动量轮动",
            }
        )

    total = len(trades)
    wins = sum(1 for t in trades if t["net_return_pct"] > 0)
    win_rate = round(wins / total * 100.0, 1) if total else None
    avg_ret = round(sum(t["net_return_pct"] for t in trades) / total, 2) if total else 0.0
    total_ret = round((equity - 1.0) * 100.0, 2)

    p0 = close_by_code["510300"].get(common_dates[start_idx], 0.0)
    p1 = close_by_code["510300"].get(common_dates[-1], 0.0)
    hs_ret = round((p1 - p0) / p0 * 100.0, 2) if p0 > 0 else 0.0

    return {
        "style": "etf_rotation",
        "style_label": STYLE_LABELS["etf_rotation"],
        "asset_type": "etf",
        "sample_count": len(series_map),
        "trade_count": total,
        "win_count": wins,
        "win_rate": win_rate,
        "avg_return_pct": avg_ret,
        "total_return_pct": total_ret,
        "max_drawdown_pct": round(max_dd, 2),
        "hs300_return_pct": hs_ret,
        "excess_return_pct": round(total_ret - hs_ret, 2),
        "recent_trades": list(reversed(trades[-15:])),
        "source_label": "ETF 质量动量轮动回测（近120日 · 每5日调仓 · 含大盘防守开关与ETF真实费率）",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def run_historical_backtest(
    ctx: Any,
    style: str = "etf_rotation",
    asset_type: str = "all",
) -> dict[str, Any]:
    """根据策略风格执行近 120 交易日无未来数据历史回归回测。"""
    st = style if style in STYLE_LABELS else "etf_rotation"
    if st == "etf_rotation":
        return _run_etf_rotation_backtest(ctx)

    if st == "ashare_steady":
        at = "stock"
        sample_codes = ["601398", "601288", "600028", "601668", "600019", "601006", "000725", "600036"]
        sample = [{"code": c, "name": _BLUECHIP_META.get(c, {}).get("name", c), "is_etf": False} for c in sample_codes]
    else:
        at = asset_type if asset_type in ("all", "etf", "stock") else "all"
        candidates, _ = _collect_candidates(ctx, st, at)
        sample = candidates[:10]

    risk_cfg = ctx.db.get_risk_config()
    all_trades: list[dict[str, Any]] = []

    def _bt_worker(c: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            mkt = fetch_klines(ctx.db, c["code"], period="1d", limit=220, force_refresh=False)
            nm = mkt["name"] if (mkt.get("name") and mkt["name"] != c["code"]) else c["name"]
            return _simulate_symbol_backtest(c["code"], nm, bool(mkt["is_etf"]), mkt["bars"], st, risk_cfg=risk_cfg)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(_bt_worker, sample):
            all_trades.extend(res)

    all_trades.sort(key=lambda t: t["exit_date"])
    total = len(all_trades)
    wins = sum(1 for t in all_trades if t["net_return_pct"] > 0)
    win_rate = round(wins / total * 100.0, 1) if total else None
    avg_ret = round(sum(t["net_return_pct"] for t in all_trades) / total, 2) if total else 0.0

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for t in all_trades:
        equity *= 1.0 + (t["net_return_pct"] / 100.0) * 0.20
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)
    total_ret = round((equity - 1.0) * 100.0, 2)

    hs300_ret = 0.0
    try:
        hs = fetch_klines(ctx.db, "510300", period="1d", limit=130, force_refresh=False)["bars"]
        if len(hs) >= 2:
            s_idx = max(0, len(hs) - 120)
            p0, p1 = float(hs[s_idx]["close"]), float(hs[-1]["close"])
            if p0 > 0:
                hs300_ret = round((p1 - p0) / p0 * 100.0, 2)
    except Exception:
        pass

    return {
        "style": st,
        "style_label": STYLE_LABELS[st],
        "asset_type": at,
        "sample_count": len(sample),
        "trade_count": total,
        "win_count": wins,
        "win_rate": win_rate,
        "avg_return_pct": avg_ret,
        "total_return_pct": total_ret,
        "max_drawdown_pct": round(max_dd, 2),
        "hs300_return_pct": hs300_ret,
        "excess_return_pct": round(total_ret - hs300_ret, 2),
        "recent_trades": list(reversed(all_trades[-15:])),
        "source_label": "固定样本规则演示（近120日 · 收盘信号次日开盘成交 · T+1 + 当前券商费率）",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def evaluate_tracked_recommendations(ctx: Any) -> dict[str, Any]:
    """仿 go-stock 推荐回测：按当前价计算所有已记录推荐的实际净收益与相对沪深300超额。"""
    db: Database = ctx.db
    recs = db.list_recommendations(limit=100)
    if not recs:
        return {
            "summary": {
                "total": 0,
                "win_count": 0,
                "win_rate": None,
                "avg_net_return_pct": 0.0,
                "avg_excess_pct": 0.0,
                "by_source": {},
            },
            "items": [],
            "source_label": "本机 SQLite 推荐跟踪台账 + 东方财富实时快照对比沪深300ETF(510300)",
        }

    secids = ["1.510300"]
    for r in recs:
        c = normalize_code(r["code"])
        prefix = "1" if c.startswith(("5", "6", "9")) else "0"
        sid = f"{prefix}.{c}"
        if sid not in secids:
            secids.append(sid)

    quotes: dict[str, dict[str, Any]] = {}
    try:
        quotes = fetch_batch_quotes(secids, timeout=8)
    except Exception:
        pass
    hs_now = float((quotes.get("510300") or {}).get("price") or 0.0)

    items: list[dict[str, Any]] = []
    by_src: dict[str, list[float]] = {}
    wins = 0
    valued_count = 0
    excess_count = 0
    unvalued_count = 0
    total_ret = 0.0
    total_excess = 0.0

    risk_cfg = db.get_risk_config()
    for r in recs:
        code = r["code"]
        is_etf = bool(r["is_etf"])
        entry_p = float(r["entry_price"])
        raw_cur = (quotes.get(code) or {}).get("price")
        try:
            cur_p = float(raw_cur) if raw_cur not in (None, "", "-") else None
        except Exception:
            cur_p = None
        src = str(r.get("source") or "screener")
        # H37：缺标的行情时严禁用 entry_price 回填，排除出收益/胜率分母
        if cur_p is None or cur_p <= 0:
            unvalued_count += 1
            items.append(
                {
                    **r,
                    "is_etf": is_etf,
                    "current_price": None,
                    "net_return_pct": None,
                    "hs300_return_pct": None,
                    "excess_pct": None,
                    "status_label": "行情暂不可用",
                }
            )
            continue

        gross = (cur_p - entry_p) / entry_p if entry_p > 0 else 0.0
        amt_b = 10000.0
        amt_s = amt_b * (1.0 + gross)
        fee = calc_fee(amt_b, "BUY", is_etf, risk_cfg=risk_cfg) + calc_fee(amt_s, "SELL", is_etf, risk_cfg=risk_cfg)
        net_ret_pct = round((amt_s - fee - amt_b) / amt_b * 100.0, 2)

        # H38：缺基准行情时保留标的可算收益，但基准与超额收益置 None 并排除出超额分母
        hs_entry = float(r.get("hs300_entry") or 0.0)
        if hs_entry > 0 and hs_now > 0:
            hs_ret_pct: float | None = round((hs_now - hs_entry) / hs_entry * 100.0, 2)
            excess_pct: float | None = round(net_ret_pct - hs_ret_pct, 2)
            excess_count += 1
            total_excess += excess_pct
        else:
            hs_ret_pct = None
            excess_pct = None

        stop_p = float(r.get("stop_loss") or 0.0)
        target_p = float(r.get("target_price") or 0.0)
        if stop_p > 0 and cur_p <= stop_p:
            status_label = "触及止损"
        elif target_p > 0 and cur_p >= target_p:
            status_label = "到达小目标"
        elif net_ret_pct > 0:
            status_label = "浮盈跟踪中"
        else:
            status_label = "观察跟踪中"

        valued_count += 1
        if net_ret_pct > 0:
            wins += 1
        total_ret += net_ret_pct
        by_src.setdefault(src, []).append(net_ret_pct)

        items.append(
            {
                **r,
                "is_etf": is_etf,
                "current_price": round(cur_p, 3 if is_etf else 2),
                "net_return_pct": net_ret_pct,
                "hs300_return_pct": hs_ret_pct,
                "excess_pct": excess_pct,
                "status_label": status_label,
            }
        )

    n = len(items)
    src_stats = {
        s: {
            "count": len(vals),
            "win_rate": round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 1),
            "avg_return_pct": round(sum(vals) / len(vals), 2),
        }
        for s, vals in by_src.items()
    }
    return {
        "summary": {
            "total": n,
            "valued_count": valued_count,
            "unvalued_count": unvalued_count,
            "excess_count": excess_count,
            "win_count": wins,
            "win_rate": round(wins / valued_count * 100.0, 1) if valued_count > 0 else None,
            "avg_net_return_pct": round(total_ret / valued_count, 2) if valued_count > 0 else None,
            "avg_excess_pct": round(total_excess / excess_count, 2) if excess_count > 0 else None,
            "by_source": src_stats,
        },
        "items": items,
        "source_label": "本机 SQLite 推荐跟踪台账 + 东方财富实时快照对比沪深300ETF(510300)",
    }
