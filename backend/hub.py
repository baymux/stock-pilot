# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 总控台聚合引擎（v5.0，纯 Python 3.9 标准库）。

聚合核心指数、涨跌广度、10日短线情绪与昨日涨停溢价、两融资金、组合健康度、
今日实盘计划与最近流水线快照，生成可点击跳转的「需要你处理」行动清单与 AI 总控简报。
"""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import Any

from . import buyer_intel, calendar_cn as cal, fund_flow, llm, market, pipeline, theme_radar
from .news_review import fetch_market_overview

HUB_BRIEF_KEY = "hub:latest_brief"
HUB_TTL = 30.0
_LOCK = threading.RLock()
_HUB_CACHE: tuple[float, dict[str, Any]] | None = None


def _safe(fn, default):
    try:
        return fn()
    except Exception:
        return default


def _build_todos(
    *,
    emergency_stop: bool,
    indices: list[dict[str, Any]],
    macro: dict[str, Any],
    real_health: dict[str, Any],
    paper_health: dict[str, Any],
    today_plans_count: int,
) -> list[dict[str, Any]]:
    todos: list[dict[str, Any]] = []

    if emergency_stop:
        todos.append(
            {
                "id": "emergency_stop",
                "priority": "high",
                "title": "一键急停已开启",
                "detail": "所有模拟下单与自动巡检已暂停，确认安全后再解除。",
                "target_tab": "holdings",
                "target_subtab": "automation",
                "action_label": "去查看",
            }
        )

    for idx in indices or []:
        pct = idx.get("pct")
        if pct is None:
            continue
        try:
            pct_f = float(pct)
        except (TypeError, ValueError):
            continue
        if pct_f <= -1.5:
            nm = str(idx.get("name") or idx.get("code") or "指数")
            todos.append(
                {
                    "id": f"idx_drop_{nm}",
                    "priority": "mid",
                    "title": f"{nm} 下跌 {abs(pct_f):.2f}%",
                    "detail": "大盘走弱，建议检查持仓止损线与总仓位上限。",
                    "target_tab": "desk",
                    "target_subtab": "overview",
                    "action_label": "行情总览",
                }
            )

    yp = ((macro or {}).get("emotion") or {}).get("yesterday_premium") or {}
    if yp.get("ok") and yp.get("feedback_grade") == "cold":
        avg_p = float(yp.get("avg_premium_pct") or 0.0)
        pos_r = float(yp.get("positive_ratio_pct") or 0.0)
        todos.append(
            {
                "id": "cold_relay",
                "priority": "high",
                "title": f"昨日涨停亏钱效应（均溢价 {avg_p:+.2f}%）",
                "detail": f"昨日涨停今日红盘率仅 {pos_r:.0f}%，短线接力风险高，严禁追高。",
                "target_tab": "boards",
                "target_subtab": "",
                "action_label": "短线连板",
            }
        )

    for book_label, h in (("实盘", real_health), ("模拟盘", paper_health)):
        if not isinstance(h, dict) or not h.get("ok"):
            continue
        hm = h.get("metrics") or {}
        if int(hm.get("holding_count") or 0) <= 0:
            continue
        cov = float(hm.get("stop_coverage_pct") if hm.get("stop_coverage_pct") is not None else 100.0)
        if cov < 100.0:
            todos.append(
                {
                    "id": f"missing_sl_{book_label}",
                    "priority": "high",
                    "title": f"{book_label}存在未设止损标的",
                    "detail": f"当前止损覆盖率 {cov:.0f}%，建议立即补齐止损保护线。",
                    "target_tab": "holdings",
                    "target_subtab": "coach",
                    "action_label": "持仓巡检",
                }
            )
        sc = int(h.get("score") if h.get("score") is not None else 100)
        if sc < 75:
            warn_txt = str((h.get("warnings") or ["仓位或行业集中度偏高，建议生成调仓优化方案。"])[0])
            todos.append(
                {
                    "id": f"low_score_{book_label}",
                    "priority": "mid",
                    "title": f"{book_label}组合健康分偏低（{sc} 分）",
                    "detail": warn_txt,
                    "target_tab": "holdings",
                    "target_subtab": "coach",
                    "action_label": "去调仓",
                }
            )

    if today_plans_count > 0:
        todos.append(
            {
                "id": "today_plans",
                "priority": "mid",
                "title": f"今日有 {today_plans_count} 条待核对实盘计划",
                "detail": "点击前往实盘半自动工作台核对并复制条件单参数。",
                "target_tab": "plan",
                "target_subtab": "execute",
                "action_label": "核对计划",
            }
        )

    mg = (macro or {}).get("margin") or {}
    if mg.get("ok") and float(mg.get("trend_5d_yi") or 0.0) < -50.0:
        t5 = float(mg.get("trend_5d_yi") or 0.0)
        todos.append(
            {
                "id": "margin_outflow",
                "priority": "mid",
                "title": f"两融近 5 日净流出 {abs(t5):.1f} 亿",
                "detail": "杠杆资金偏谨慎，建议控制新开仓节奏。",
                "target_tab": "desk",
                "target_subtab": "overview",
                "action_label": "看两融",
            }
        )

    todos.sort(key=lambda x: 0 if x["priority"] == "high" else 1)
    return todos


def _build_book_overviews(
    db: Any,
    real_acc: dict[str, Any],
    paper_acc: dict[str, Any],
    real_health: dict[str, Any],
    paper_health: dict[str, Any],
    today_plans_count: int,
    auto_enabled: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    real_holdings_raw = [
        h for h in (_safe(lambda: db.list_holdings(status="open"), []) or [])
        if str(h.get("account_type") or "real") == "real" and int(h.get("qty") or 0) > 0
    ]
    paper_positions_raw = [
        p for p in (_safe(lambda: db.list_positions(), []) or [])
        if int(p.get("qty") or 0) > 0
    ]
    codes = sorted({
        str(x.get("code") or "").strip()
        for x in [*real_holdings_raw, *paper_positions_raw]
        if str(x.get("code") or "").strip()
    })
    quotes: dict[str, dict[str, Any]] = {}
    if codes:
        quotes = _safe(lambda: market.fetch_tencent_batch_quotes(codes, timeout=5), {}) or {}

    def _enrich(rows: list[dict[str, Any]], cost_key: str) -> tuple[float, list[dict[str, Any]]]:
        total_mv = 0.0
        items: list[dict[str, Any]] = []
        for r in rows:
            c = str(r.get("code") or "").strip()
            qty = int(r.get("qty") or 0)
            cost = float(r.get(cost_key) or r.get("avg_cost") or r.get("cost_price") or 0.0)
            q = quotes.get(c) or {}
            px = float(q.get("price") or 0.0)
            if px <= 0:
                px = cost
            mv = px * qty
            total_mv += mv
            cost_val = cost * qty
            pnl = mv - cost_val if cost > 0 else 0.0
            pnl_pct = ((px - cost) / cost * 100.0) if cost > 0 else 0.0
            items.append({
                "code": c,
                "name": str(q.get("name") or r.get("name") or c),
                "qty": qty,
                "avg_cost": round(cost, 3),
                "price": round(px, 3),
                "pct_day": round(float(q.get("pct") or 0.0), 2),
                "market_value": round(mv, 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
                "stop_loss": round(float(r.get("stop_loss") or 0.0), 3),
            })
        items.sort(key=lambda x: -x["market_value"])
        return round(total_mv, 2), items

    real_mv, real_items = _enrich(real_holdings_raw, "avg_cost")
    real_cash = round(float(real_acc.get("cash") or 0.0), 2)
    real_dep = round(float(real_acc.get("deposited_capital") or real_cash), 2)
    real_eq = round(real_cash + real_mv, 2)
    real_pnl = round(real_eq - real_dep, 2)
    real_pnl_pct = round((real_pnl / real_dep * 100.0), 2) if real_dep > 0 else 0.0
    real_pos_pct = round((real_mv / real_eq * 100.0), 1) if real_eq > 0 else 0.0

    paper_mv, paper_items = _enrich(paper_positions_raw, "avg_cost")
    paper_cash = round(float(paper_acc.get("cash") or 0.0), 2)
    paper_init = round(float(paper_acc.get("initial_cash") or 10000.0), 2)
    paper_eq = round(paper_cash + paper_mv, 2)
    paper_pnl = round(paper_eq - paper_init, 2)
    paper_pnl_pct = round((paper_pnl / paper_init * 100.0), 2) if paper_init > 0 else 0.0
    paper_pos_pct = round((paper_mv / paper_eq * 100.0), 1) if paper_eq > 0 else 0.0

    orders = _safe(lambda: db.list_orders(limit=200), []) or []
    sells = [o for o in orders if str(o.get("side") or "").upper() == "SELL" and o.get("net_pnl") is not None]
    closed_trades = len(sells)
    win_trades = sum(1 for o in sells if float(o.get("net_pnl") or 0.0) > 0)
    win_rate_pct = round((win_trades / closed_trades * 100.0), 1) if closed_trades > 0 else None
    realized_pnl = round(sum(float(o.get("net_pnl") or 0.0) for o in sells), 2)
    recent_orders = [
        {
            "at": str(o.get("created_at") or ""),
            "side": str(o.get("side") or "").upper(),
            "code": str(o.get("code") or ""),
            "name": str(o.get("name") or ""),
            "qty": int(o.get("qty") or 0),
            "price": round(float(o.get("price") or 0.0), 3),
            "net_pnl": round(float(o.get("net_pnl")), 2) if o.get("net_pnl") is not None else None,
            "net_pnl_pct": round(float(o.get("net_pnl_pct")), 2) if o.get("net_pnl_pct") is not None else None,
        }
        for o in orders[:3]
    ]
    conds = _safe(lambda: db.list_condition_orders(), []) or []
    active_conds = sum(1 for c in conds if str(c.get("status") or "") == "active")

    real_ov = {
        "total_equity": real_eq,
        "deposited_capital": real_dep,
        "cash": real_cash,
        "market_value": real_mv,
        "total_pnl": real_pnl,
        "total_pnl_pct": real_pnl_pct,
        "position_pct": real_pos_pct,
        "holding_count": len(real_items),
        "active_plans_count": today_plans_count,
        "health_score": real_health.get("score") if isinstance(real_health, dict) else None,
        "holdings": real_items[:5],
    }
    paper_ov = {
        "total_equity": paper_eq,
        "initial_cash": paper_init,
        "cash": paper_cash,
        "market_value": paper_mv,
        "total_pnl": paper_pnl,
        "total_pnl_pct": paper_pnl_pct,
        "position_pct": paper_pos_pct,
        "holding_count": len(paper_items),
        "active_conditions": active_conds,
        "closed_trades": closed_trades,
        "win_trades": win_trades,
        "win_rate_pct": win_rate_pct,
        "realized_pnl": realized_pnl,
        "health_score": paper_health.get("score") if isinstance(paper_health, dict) else None,
        "auto_enabled": auto_enabled,
        "holdings": paper_items[:5],
        "recent_orders": recent_orders,
    }
    return real_ov, paper_ov


def _build_market_temp(
    breadth: dict[str, Any],
    indices: list[dict[str, Any]],
    emotion: dict[str, Any],
    margin: dict[str, Any],
) -> dict[str, Any]:
    em_lat = (emotion or {}).get("latest") or {}
    yp = (emotion or {}).get("yesterday_premium") or {}
    idx_pcts: list[float] = []
    for x in indices or []:
        raw_p = x.get("pct")
        if raw_p is None:
            continue
        try:
            idx_pcts.append(float(raw_p))
        except (TypeError, ValueError):
            continue
    idx_up = sum(1 for p in idx_pcts if p > 0)
    idx_down = sum(1 for p in idx_pcts if p < 0)
    limit_up = em_lat.get("limit_up")
    promotion_rate_pct = em_lat.get("promotion_rate_pct")
    yp_pct = yp.get("avg_premium_pct") if yp.get("ok") else None
    pos_ratio = yp.get("positive_ratio_pct") if yp.get("ok") else None
    mg_bal = margin.get("balance_yi") if (margin or {}).get("ok") else None
    mg_t5 = margin.get("trend_5d_yi") if (margin or {}).get("ok") else None
    mg_label = str((margin or {}).get("trend_label") or "")

    br_avail = bool((breadth or {}).get("breadth_available"))
    br_score = (breadth or {}).get("temp_score")
    if br_avail and br_score is not None:
        score = int(round(max(0.0, min(100.0, float(br_score)))))
        basis = "全市场涨跌广度"
    else:
        raw_score = 50.0
        if idx_pcts:
            avg_idx = sum(idx_pcts) / len(idx_pcts)
            raw_score += max(-18.0, min(18.0, avg_idx * 9.0))
        if limit_up is not None:
            try:
                raw_score += max(-15.0, min(15.0, (float(limit_up) - 55.0) * 0.35))
            except (TypeError, ValueError):
                pass
        if yp_pct is not None:
            try:
                raw_score += max(-15.0, min(15.0, float(yp_pct) * 5.0))
            except (TypeError, ValueError):
                pass
        if mg_t5 is not None:
            try:
                raw_score += max(-8.0, min(8.0, float(mg_t5) / 60.0))
            except (TypeError, ValueError):
                pass
        score = int(round(max(0.0, min(100.0, raw_score))))
        basis = "情绪/指数/两融综合"

    if score >= 75:
        label, tone = "情绪亢奋", "hot"
    elif score >= 58:
        label, tone = "温和偏暖", "warm"
    elif score >= 42:
        label, tone = "震荡修复", "neutral"
    elif score >= 26:
        label, tone = "偏冷谨慎", "cool"
    else:
        label, tone = "冰点防守", "cold"

    return {
        "score": score,
        "label": label,
        "tone": tone,
        "basis": basis,
        "breadth_available": br_avail,
        "up": int((breadth or {}).get("up") or 0),
        "down": int((breadth or {}).get("down") or 0),
        "flat": int((breadth or {}).get("flat") or 0),
        "idx_up": idx_up,
        "idx_down": idx_down,
        "limit_up": limit_up,
        "promotion_rate_pct": promotion_rate_pct,
        "yesterday_premium_pct": yp_pct,
        "positive_ratio_pct": pos_ratio,
        "margin_balance_yi": mg_bal,
        "margin_trend_5d_yi": mg_t5,
        "margin_label": mg_label,
        "emotion_label": str((emotion or {}).get("emotion_label") or "待积累"),
    }


def _build_theme_movers(db: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    ff = _safe(lambda: fund_flow.get_fund_flow_overview(db, refresh=force_refresh), {}) or {}
    raw_concepts = ((ff.get("concept") or {}).get("items") or []) if isinstance(ff, dict) else []
    raw_industries = ((ff.get("industry") or {}).get("items") or []) if isinstance(ff, dict) else []

    seen: set[str] = set()
    clean: list[dict[str, Any]] = []

    def _ingest(rows: list[dict[str, Any]], kind: str) -> None:
        for it in rows:
            if not isinstance(it, dict) or it.get("is_noise"):
                continue
            name = str(it.get("name") or "").strip()
            if not name or name in seen:
                continue
            if fund_flow.is_noise_concept(name) or theme_radar._is_noise_theme(name):
                continue
            raw_pct = it.get("change_pct")
            if raw_pct is None or raw_pct == "" or raw_pct == "-":
                continue
            try:
                pct = float(raw_pct)
            except (TypeError, ValueError):
                continue
            try:
                net_inflow = float(it.get("net_inflow") or 0.0)
            except (TypeError, ValueError):
                net_inflow = 0.0
            seen.add(name)
            clean.append(
                {
                    "code": str(it.get("code") or ""),
                    "name": name,
                    "kind": kind,
                    "change_pct": round(pct, 2),
                    "net_inflow_yi": round(net_inflow / 1e8, 2),
                }
            )

    _ingest(raw_concepts, "概念")
    if len(clean) < 10:
        _ingest(raw_industries, "行业")

    up_count = sum(1 for x in clean if x["change_pct"] > 0)
    down_count = sum(1 for x in clean if x["change_pct"] < 0)

    pos_items = [x for x in clean if x["change_pct"] > 0]
    neg_items = [x for x in clean if x["change_pct"] < 0]

    gainers = sorted(
        pos_items if pos_items else clean,
        key=lambda x: (-x["change_pct"], -x["net_inflow_yi"]),
    )[:5]
    gainer_names = {x["name"] for x in gainers}
    loser_pool = neg_items if neg_items else [x for x in clean if x["name"] not in gainer_names]
    losers = sorted(
        loser_pool,
        key=lambda x: (x["change_pct"], x["net_inflow_yi"]),
    )[:5]

    updated_at = str(ff.get("updated_at") or "").strip()
    if not updated_at:
        updated_at = f"{ff.get('date') or ''} {ff.get('snap_time') or ''}".strip()

    return {
        "ok": bool(clean),
        "gainers": gainers,
        "losers": losers,
        "up_count": up_count,
        "down_count": down_count,
        "total": len(clean),
        "source": str(ff.get("source") or "东方财富"),
        "updated_at": updated_at,
    }


def build_hub_summary(ctx: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    global _HUB_CACHE
    now_ts = time.time()
    with _LOCK:
        if not force_refresh and _HUB_CACHE and (now_ts - _HUB_CACHE[0]) < HUB_TTL:
            return _HUB_CACHE[1]

    db = ctx.db
    now = cal.now_cn()
    today_s = str(now.date())

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_ov = ex.submit(_safe, lambda: fetch_market_overview(db, force_refresh=force_refresh), {})
        f_mp = ex.submit(_safe, lambda: buyer_intel.fetch_market_macro_pulse(db, force_refresh=force_refresh), {})
        f_rh = ex.submit(_safe, lambda: buyer_intel.build_portfolio_health(ctx, book="real"), {})
        f_ph = ex.submit(_safe, lambda: buyer_intel.build_portfolio_health(ctx, book="paper"), {})
        f_tm = ex.submit(_safe, lambda: _build_theme_movers(db, force_refresh=force_refresh), {})
        ov = f_ov.result() or {}
        macro = f_mp.result() or {}
        real_health = f_rh.result() or {}
        paper_health = f_ph.result() or {}
        theme_movers = f_tm.result() or {}

    risk_cfg = _safe(lambda: db.get_risk_config(), {}) or {}
    real_acc = _safe(lambda: db.get_real_account(), {}) or {}
    paper_acc = _safe(lambda: db.get_account(), {}) or {}
    llm_cfg = _safe(lambda: db.get_llm_config(), {}) or {}
    models = [m for m in (llm_cfg.get("models") or []) if isinstance(m, dict) and str(m.get("model") or "").strip()]
    latest_pipe = _safe(lambda: pipeline.get_latest(db), None)
    latest_brief = _safe(lambda: db.read_state(HUB_BRIEF_KEY), {}) or {}
    active_plans = _safe(lambda: db.list_operation_plans(status="active", limit=50), []) or []
    today_plans = [p for p in active_plans if str(p.get("plan_date") or "") == today_s]

    indices = ov.get("indices") or []
    breadth = ov.get("breadth") or {}
    emotion = macro.get("emotion") or {}
    margin = macro.get("margin") or {}
    em_lat = emotion.get("latest") or {}
    yp = emotion.get("yesterday_premium") or {}
    emergency_stop = bool(risk_cfg.get("emergency_stop"))

    todos = _build_todos(
        emergency_stop=emergency_stop,
        indices=indices,
        macro=macro,
        real_health=real_health,
        paper_health=paper_health,
        today_plans_count=len(today_plans),
    )

    real_ov, paper_ov = _build_book_overviews(
        db,
        real_acc,
        paper_acc,
        real_health,
        paper_health,
        len(today_plans),
        bool(risk_cfg.get("auto_pilot_enabled", True)) and not emergency_stop,
    )

    sh_idx = next((x for x in indices if "上证" in str(x.get("name") or "") or str(x.get("code") or "") == "000001"), indices[0] if indices else None)
    phase_info = _safe(lambda: cal.get_trading_phase(now), {}) or {}
    phase_label = str(phase_info.get("phase_label") or phase_info.get("label") or phase_info.get("phase") or "A股市场").split("（")[0]

    kpis = {
        "todo_count": len(todos),
        "high_todo_count": sum(1 for t in todos if t["priority"] == "high"),
        "sh_index": sh_idx,
        "limit_up": em_lat.get("limit_up"),
        "streak": em_lat.get("streak"),
        "max_height": em_lat.get("max_height"),
        "promotion_rate_pct": em_lat.get("promotion_rate_pct"),
        "emotion_label": str(emotion.get("emotion_label") or "待积累"),
        "yesterday_premium_pct": yp.get("avg_premium_pct") if yp.get("ok") else None,
        "positive_ratio_pct": yp.get("positive_ratio_pct") if yp.get("ok") else None,
        "real_cash": real_ov["cash"],
        "real_equity": real_ov["total_equity"],
        "real_pnl_pct": real_ov["total_pnl_pct"],
        "paper_cash": paper_ov["cash"],
        "paper_equity": paper_ov["total_equity"],
        "paper_pnl_pct": paper_ov["total_pnl_pct"],
        "paper_win_rate_pct": paper_ov["win_rate_pct"],
        "active_models_count": len(models),
    }

    market_temp = _build_market_temp(breadth, indices, emotion, margin)

    res = {
        "ok": True,
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase_label,
        "emergency_stop": emergency_stop,
        "kpis": kpis,
        "indices": indices,
        "breadth": breadth,
        "market_temp": market_temp,
        "theme_movers": theme_movers,
        "emotion": emotion,
        "margin": margin,
        "todos": todos,
        "real_overview": real_ov,
        "paper_overview": paper_ov,
        "latest_pipeline": latest_pipe,
        "latest_brief": latest_brief if isinstance(latest_brief, dict) and latest_brief.get("content") else None,
        "real_health": real_health,
        "paper_health": paper_health,
    }
    with _LOCK:
        _HUB_CACHE = (now_ts, res)
    return res


def generate_hub_brief(ctx: Any) -> dict[str, Any]:
    snap = build_hub_summary(ctx, force_refresh=False)
    k = snap.get("kpis") or {}
    idx_txt = "；".join(
        f"{x.get('name')} {x.get('price')} ({float(x.get('pct') or 0):+.2f}%)"
        for x in (snap.get("indices") or [])[:6]
    ) or "暂无指数快照"
    br = snap.get("breadth") or {}
    mt = snap.get("market_temp") or {}
    tm = snap.get("theme_movers") or {}
    em = snap.get("emotion") or {}
    yp = em.get("yesterday_premium") or {}
    mg = snap.get("margin") or {}
    todo_txt = "\n".join(f"- [{t['priority']}] {t['title']}：{t['detail']}" for t in (snap.get("todos") or [])[:6]) or "- 当前无紧急待办"
    yp_line = (
        f"均溢价 {float(yp.get('avg_premium_pct') or 0):+.2f}%，红盘率 {float(yp.get('positive_ratio_pct') or 0):.0f}%，{yp.get('feedback_label') or ''}"
        if yp.get("ok")
        else "待积累"
    )
    mg_line = (
        f"余额 {mg.get('balance_yi')} 亿，近5日净买入 {mg.get('trend_5d_yi')} 亿"
        if mg.get("ok")
        else "待核"
    )
    gainer_txt = "、".join(f"{x.get('name')}({float(x.get('change_pct') or 0):+.2f}%)" for x in (tm.get("gainers") or [])[:3]) or "暂无"
    loser_txt = "、".join(f"{x.get('name')}({float(x.get('change_pct') or 0):+.2f}%)" for x in (tm.get("losers") or [])[:3]) or "暂无"
    prompt_text = (
        f"## 今日总控数据（{snap.get('updated_at')} · {snap.get('phase')}）\n"
        f"- 核心指数：{idx_txt}\n"
        f"- 市场温度：{mt.get('score', '--')} 分（{mt.get('label', '--')}，口径：{mt.get('basis', '--')}）\n"
        f"- 涨跌广度：涨 {br.get('up', '--')} / 平 {br.get('flat', '--')} / 跌 {br.get('down', '--')}，温度 {br.get('temp_label', '--')}\n"
        f"- 题材涨跌：领涨 {gainer_txt}｜领跌 {loser_txt}\n"
        f"- 短线情绪：{k.get('emotion_label')}，涨停 {k.get('limit_up', '--')} 家，连板 {k.get('streak', '--')} 家，最高 {k.get('max_height', '--')} 板，晋级率 {k.get('promotion_rate_pct', '--')}%\n"
        f"- 昨日涨停今日反馈：{yp_line}\n"
        f"- 两融资金：{mg_line}\n"
        f"- 组合健康分：实盘 {(snap.get('real_health') or {}).get('score', '--')} 分｜模拟盘 {(snap.get('paper_health') or {}).get('score', '--')} 分\n"
        f"## 待办提醒\n{todo_txt}\n"
    )
    sys_prompt = (
        "你是买方投研总控首席策略师。基于给定客观数据，在 350 字以内用 Markdown 输出今日总控简报："
        "1) 一句话定调与建议仓位上限；2) 今日最该盯什么；3) 明确列出今天绝对不要做的 2 件事。严禁编造数据。"
    )
    rep = llm.call_llm(ctx.db, "hub_brief", prompt_text, system_override=sys_prompt, max_tokens=1200)
    if not rep.get("ok"):
        return {
            "ok": False,
            "error": str(rep.get("error") or "生成总控简报失败"),
            "need_config": bool(rep.get("need_config")),
        }
    at_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    brief = {
        "at": at_s,
        "model_alias": str(rep.get("model_alias") or rep.get("model") or ""),
        "content": str(rep.get("content") or ""),
    }
    try:
        ctx.db.save_state(HUB_BRIEF_KEY, brief)
    except Exception:
        pass
    global _HUB_CACHE
    with _LOCK:
        _HUB_CACHE = None
    return {"ok": True, **brief}
