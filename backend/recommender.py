# -*- coding: utf-8 -*-
from __future__ import annotations

"""A 股 & ETF 智能筛选推荐、历史无未来数据回测与推荐收益追踪台账（仿 go-stock）。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

from .config import CORE_ETF_POOL, DEFAULT_WATCHLIST, calc_fee, is_etf_code, normalize_code
from .db import Database
from .indicators import compute_indicators
from .market import fetch_batch_quotes, fetch_klines
from .news_analyzer import aggregate_news_opportunities
from .news_review import fetch_hot_stocks, fetch_market_news

STYLE_LABELS: dict[str, str] = {
    "short": "短线赚小钱（1~8天）",
    "mid": "中线波段（1~5周）",
    "long": "长线稳健（1~3月+）",
    "news": "新闻利好驱动",
}


def _collect_candidates(ctx: Any, style: str, asset_type: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """汇聚候选池：CORE_ETF_POOL + 指数权重 + 自选池 + 热门榜前6 + 快讯利好关联标的。"""
    db: Database = ctx.db
    pool_map: dict[str, dict[str, Any]] = {}

    def _add(code: str, name: str, is_etf: bool | int, tag: str) -> None:
        c = normalize_code(code)
        if len(c) != 6 or not c.isdigit():
            return
        etf = bool(is_etf) or is_etf_code(c)
        if asset_type == "etf" and not etf:
            return
        if asset_type == "stock" and etf:
            return
        if c not in pool_map:
            pool_map[c] = {"code": c, "name": name or c, "is_etf": etf, "tags": [tag]}
        elif tag not in pool_map[c]["tags"]:
            pool_map[c]["tags"].append(tag)

    # 先获取快讯利好汇总
    news_items: list[dict[str, Any]] = []
    try:
        news_items = fetch_market_news(db, limit=25, force_refresh=False)
    except Exception:
        pass
    news_opp = aggregate_news_opportunities(news_items)
    code_boost = news_opp.get("code_boost") or {}

    if style == "news":
        for info in sorted(code_boost.values(), key=lambda x: x["score"], reverse=True)[:10]:
            if info["score"] > 0:
                _add(info["code"], info["name"], info["is_etf"], f"利好:{info['sector']}")

    for item in CORE_ETF_POOL:
        _add(item["code"], item["name"], True, item.get("sector", "ETF"))
    for item in DEFAULT_WATCHLIST:
        _add(item["code"], item["name"], False, "指数权重")
    for w in db.list_watchlist():
        _add(w["code"], w["name"], w["is_etf"], "我的自选")

    if style in ("short", "news"):
        try:
            hot = fetch_hot_stocks(db, mode="rank", force_refresh=False)
            for h in (hot.get("items") or [])[:6]:
                _add(h["code"], h["name"], h["is_etf"], "人气热议")
        except Exception:
            pass

    # 控制单次候选数量 ≤ 18 只，避免高频并发请求导致东财限流
    cands = list(pool_map.values())
    if style == "news":
        cands.sort(key=lambda x: (code_boost.get(x["code"], {}).get("score", 0)), reverse=True)
    return cands[:18], news_opp


def _score_candidate(
    ana: dict[str, Any],
    style: str,
    boost_info: dict[str, Any] | None,
) -> dict[str, Any]:
    dec = ana["decision"]
    ind = ana["indicators"]
    bars = ana["bars"]
    is_etf = bool(ana["is_etf"])
    close = float(dec["last_price"])
    bias20 = float(dec["bias20"] or 0.0)
    pct_5d = float(dec["pct_5d"] or 0.0)
    vol_ratio = float(dec["vol_ratio"] or 1.0)
    ma20 = ind["ma20"][-1] if ind.get("ma20") else None
    ma60 = ind["ma60"][-1] if ind.get("ma60") else None
    dif = ind["macd"]["dif"][-1] if ind["macd"]["dif"] else 0.0
    dea = ind["macd"]["dea"][-1] if ind["macd"]["dea"] else 0.0
    recent_chan = dec.get("recent_chan_signal")

    score = 50
    reasons: list[str] = []

    # 通用红绿灯加减分
    if dec["action"] == "BUY":
        score += 24
        reasons.append("已通过 3 关安检并触发右侧买点")
    elif dec["action"] == "WAIT":
        score += 5
    elif dec["action"] == "SELL":
        score -= 22
        reasons.append("近期出现卖出/走弱信号")
    elif dec["action"] == "FORBID":
        score -= 30
        reasons.append("触发不抄底/不追高红线，暂不建议买")

    if style == "short":
        if -1.5 <= bias20 <= 3.0:
            score += 12
            reasons.append(f"离 20 日线很近（{bias20:+.1f}%），位置舒服不追高")
        if is_etf:
            score += 8
            reasons.append("场内 ETF 免印花税，更适合赚小钱快进快出")
        if recent_chan and recent_chan.get("action") == "BUY":
            score += 10
            reasons.append(f"触发{recent_chan['plain_title'].split('（')[0]}")
        if 0.7 <= vol_ratio <= 1.8:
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

    # 极端风险扣除
    if boost_info and boost_info["score"] < 0 and style != "news":
        score -= 12
        reasons.append(f"相关行业【{boost_info['sector']}】有偏空消息")

    score = max(0, min(99, int(round(score))))
    plan = dec.get("plan") or {}
    sl_price = float(plan.get("stop_loss") or round(close * 0.97, 3 if is_etf else 2))
    tp_mult = 1.02 if style == "short" else (1.06 if style == "mid" else (1.12 if style == "long" else 1.03))
    target_price = round(close * tp_mult, 3 if is_etf else 2)

    return {
        "code": ana["code"],
        "name": ana["name"],
        "is_etf": is_etf,
        "style": style,
        "style_label": STYLE_LABELS.get(style, style),
        "score": score,
        "last_price": close,
        "last_pct": dec["last_pct"],
        "pct_5d": dec["pct_5d"],
        "bias20": dec["bias20"],
        "action": dec["action"],
        "badge": dec["badge"],
        "headline": dec["headline"],
        "reasons": reasons[:3] if reasons else [dec["headline"]],
        "stop_loss": sl_price,
        "target_price": target_price,
        "news_sector": boost_info["sector"] if boost_info else "",
        "news_direction": boost_info["direction"] if boost_info else "",
        "news_summary": boost_info["news_title"] if boost_info else "",
        "source": ana["source"],
    }


def screen_recommendations(
    ctx: Any,
    style: str = "short",
    asset_type: str = "all",
    limit: int = 12,
) -> dict[str, Any]:
    """根据风格（短线/中线/长线/新闻）与标的范围并发筛选推荐 A 股与 ETF。"""
    st = style if style in STYLE_LABELS else "short"
    at = asset_type if asset_type in ("all", "etf", "stock") else "all"
    candidates, news_opp = _collect_candidates(ctx, st, at)

    boost_map = news_opp.get("code_boost") or {}
    items: list[dict[str, Any]] = []

    def _worker(c: dict[str, Any]) -> dict[str, Any] | None:
        try:
            ana = ctx.analyze_symbol(c["code"], period="1d", force_refresh=False)
            if not ana.get("name") or ana["name"] == c["code"]:
                ana["name"] = c["name"]
            scored = _score_candidate(ana, st, boost_map.get(c["code"]))
            scored["pool_tags"] = c.get("tags", [])
            return scored
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_worker, c) for c in candidates]
        for f in as_completed(futs):
            r = f.result()
            if r is not None:
                items.append(r)

    items.sort(key=lambda x: (x["score"], 1 if x["action"] == "BUY" else 0), reverse=True)
    return {
        "style": st,
        "style_label": STYLE_LABELS[st],
        "asset_type": at,
        "scanned_count": len(items),
        "hot_news_sectors": (news_opp.get("sectors") or [])[:5],
        "items": items[:limit],
        "source_label": "东方财富实时日K/热门榜 + 7×24财经快讯 + 本机三关策略引擎",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _simulate_symbol_backtest(
    code: str,
    name: str,
    is_etf: bool,
    bars: list[dict[str, Any]],
    style: str,
) -> list[dict[str, Any]]:
    """单只标的近 120 根日 K 线无未来数据重放回测（严格 T+1、扣除真实费用）。"""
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
        # short / news 默认按赚小钱节奏回测
        tp_pct, sl_pct, max_days = 0.02, 0.03, 8

    start = max(60, n - 120)
    trades: list[dict[str, Any]] = []
    in_pos = False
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
                in_pos = True
                entry_idx = i
                entry_price = close
        else:
            # 严格 T+1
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
                fee = calc_fee(amt_buy, "BUY", is_etf) + calc_fee(amt_sell, "SELL", is_etf)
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


def run_historical_backtest(
    ctx: Any,
    style: str = "short",
    asset_type: str = "all",
) -> dict[str, Any]:
    """对候选池前 10 只代表标的执行近 120 个交易日的无未来数据历史回归回测。"""
    st = style if style in STYLE_LABELS else "short"
    at = asset_type if asset_type in ("all", "etf", "stock") else "all"
    candidates, _ = _collect_candidates(ctx, st, at)
    sample = candidates[:10]

    all_trades: list[dict[str, Any]] = []

    def _bt_worker(c: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            mkt = fetch_klines(ctx.db, c["code"], period="1d", limit=220, force_refresh=False)
            nm = mkt["name"] if (mkt.get("name") and mkt["name"] != c["code"]) else c["name"]
            return _simulate_symbol_backtest(c["code"], nm, bool(mkt["is_etf"]), mkt["bars"], st)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(_bt_worker, sample):
            all_trades.extend(res)

    all_trades.sort(key=lambda t: t["exit_date"])
    total = len(all_trades)
    wins = sum(1 for t in all_trades if t["net_return_pct"] > 0)
    win_rate = round(wins / total * 100.0, 1) if total else 0.0
    avg_ret = round(sum(t["net_return_pct"] for t in all_trades) / total, 2) if total else 0.0

    # 简单等权累计曲线与最大回撤（假设每笔用 20% 仓位）
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for t in all_trades:
        equity *= 1.0 + (t["net_return_pct"] / 100.0) * 0.20
        peak = max(peak, equity)
        dd = (peak - equity) / peak * 100.0
        max_dd = max(max_dd, dd)
    total_ret = round((equity - 1.0) * 100.0, 2)

    # 同期沪深 300 基准涨跌（用 510300 近似代表）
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
        "source_label": "本机历史真实日K回测引擎（近120个交易日 · 无未来数据 · T+1 + 真实费率）",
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
                "win_rate": 0.0,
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
    total_ret = 0.0
    total_excess = 0.0

    for r in recs:
        code = r["code"]
        is_etf = bool(r["is_etf"])
        entry_p = float(r["entry_price"])
        cur_p = float((quotes.get(code) or {}).get("price") or entry_p)
        gross = (cur_p - entry_p) / entry_p if entry_p > 0 else 0.0
        amt_b = 10000.0
        amt_s = amt_b * (1.0 + gross)
        fee = calc_fee(amt_b, "BUY", is_etf) + calc_fee(amt_s, "SELL", is_etf)
        net_ret_pct = round((amt_s - fee - amt_b) / amt_b * 100.0, 2)

        hs_entry = float(r.get("hs300_entry") or 0.0)
        hs_ret_pct = round((hs_now - hs_entry) / hs_entry * 100.0, 2) if (hs_entry > 0 and hs_now > 0) else 0.0
        excess_pct = round(net_ret_pct - hs_ret_pct, 2)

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

        if net_ret_pct > 0:
            wins += 1
        total_ret += net_ret_pct
        total_excess += excess_pct
        src = str(r.get("source") or "screener")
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
            "win_count": wins,
            "win_rate": round(wins / n * 100.0, 1),
            "avg_net_return_pct": round(total_ret / n, 2),
            "avg_excess_pct": round(total_excess / n, 2),
            "by_source": src_stats,
        },
        "items": items,
        "source_label": "本机 SQLite 推荐跟踪台账 + 东方财富实时快照对比沪深300ETF(510300)",
    }
