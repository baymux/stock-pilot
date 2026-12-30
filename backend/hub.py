# -*- coding: utf-8 -*-
from __future__ import annotations

"""投研概览聚合引擎（纯 Python 3.9 标准库）。

聚合核心指数、涨跌广度、10日短线情绪与昨日涨停溢价、两融资金、题材涨跌排行，
生成纯市场观察提醒与 AI 市场简报。
"""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import Any

from . import buyer_intel, calendar_cn as cal, fund_flow, llm
from .news_review import fetch_market_overview

HUB_BRIEF_KEY = "hub:latest_brief"
HUB_TTL = 30.0
HUB_TTL_OPEN = 30.0
HUB_TTL_CLOSED = 300.0
_LOCK = threading.RLock()
_HUB_CACHE: tuple[float, dict[str, Any]] | None = None


def _safe(fn, default):
    try:
        return fn()
    except Exception:
        return default


def _build_todos(
    *,
    indices: list[dict[str, Any]],
    macro: dict[str, Any],
) -> list[dict[str, Any]]:
    todos: list[dict[str, Any]] = []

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
                    "detail": "大盘波动加大，注意市场整体情绪变化。",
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
                "detail": f"昨日涨停今日红盘率仅 {pos_r:.0f}%，昨日涨停反馈偏弱，注意短线波动。",
                "target_tab": "boards",
                "target_subtab": "",
                "action_label": "短线连板",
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
                "detail": "杠杆资金偏谨慎，可结合题材资金流持续观察。",
                "target_tab": "desk",
                "target_subtab": "overview",
                "action_label": "看两融",
            }
        )

    todos.sort(key=lambda x: 0 if x["priority"] == "high" else 1)
    return todos


def _build_market_temp(
    breadth: dict[str, Any],
    indices: list[dict[str, Any]],
    emotion: dict[str, Any],
    margin: dict[str, Any],
) -> dict[str, Any]:
    br_ok = bool(breadth.get("breadth_available", False))
    up = int(breadth.get("up") or 0)
    flat = int(breadth.get("flat") or 0)
    down = int(breadth.get("down") or 0)
    idx_up = sum(1 for x in indices if (x.get("pct") or 0) > 0)
    idx_down = sum(1 for x in indices if (x.get("pct") or 0) < 0)

    em_lat = emotion.get("latest") or {}
    yp = emotion.get("yesterday_premium") or {}
    mg_trend5 = float(margin.get("trend_5d_yi") or 0.0) if margin.get("ok") else None
    mg_bal = float(margin.get("balance_yi") or 0.0) if margin.get("ok") else None

    if br_ok and (up + down) > 0 and breadth.get("temp_score") is not None:
        base_score = float(breadth["temp_score"])
        basis = "全市场涨跌广度"
    else:
        parts: list[float] = []
        if indices:
            avg_idx_pct = sum(float(x.get("pct") or 0.0) for x in indices) / len(indices)
            idx_score = max(10.0, min(90.0, 50.0 + avg_idx_pct * 16.0))
            parts.append(idx_score)
        lu = em_lat.get("limit_up")
        if lu is not None:
            lu_score = max(15.0, min(92.0, 20.0 + float(lu) * 0.9))
            parts.append(lu_score)
        if yp.get("ok") and yp.get("avg_premium_pct") is not None:
            yp_score = max(10.0, min(92.0, 50.0 + float(yp["avg_premium_pct"]) * 9.0))
            parts.append(yp_score)
        if mg_trend5 is not None:
            mg_score = max(20.0, min(80.0, 50.0 + mg_trend5 / 12.0))
            parts.append(mg_score)
        base_score = sum(parts) / len(parts) if parts else 50.0
        basis = "情绪/指数/两融综合"

    score = int(round(max(0.0, min(100.0, base_score))))
    if score < 26:
        label, tone = "冰点谨慎", "cold"
    elif score < 44:
        label, tone = "偏冷防守", "cool"
    elif score < 62:
        label, tone = "震荡修复", "neutral"
    elif score < 78:
        label, tone = "偏暖活跃", "warm"
    else:
        label, tone = "情绪亢奋", "hot"

    return {
        "score": score,
        "label": label,
        "tone": tone,
        "basis": basis,
        "breadth_available": br_ok,
        "up": up,
        "flat": flat,
        "down": down,
        "idx_up": idx_up,
        "idx_down": idx_down,
        "limit_up": em_lat.get("limit_up"),
        "promotion_rate_pct": em_lat.get("promotion_rate_pct"),
        "yesterday_premium_pct": yp.get("avg_premium_pct") if yp.get("ok") else None,
        "positive_ratio_pct": yp.get("positive_ratio_pct") if yp.get("ok") else None,
        "emotion_label": str(emotion.get("emotion_label") or ""),
        "margin_balance_yi": round(mg_bal, 1) if mg_bal is not None else None,
        "margin_trend_5d_yi": round(mg_trend5, 1) if mg_trend5 is not None else None,
        "margin_label": "两融净流入" if (mg_trend5 is not None and mg_trend5 > 0) else ("两融净流出" if (mg_trend5 is not None and mg_trend5 < 0) else ""),
    }


_NOISE_THEME_KEYWORDS = (
    "昨日", "连板", "涨停", "跌停", "首板", "一季报", "中报", "三季报", "年报",
    "扭亏", "预增", "预减", "预亏", "社保", "QFII", "保险新进", "机构重仓", "基金重仓",
    "融资融券", "深股通", "沪股通", "转融券", "MSCI", "标普", "富时", "标准普尔",
    "百元股", "破净", "高送转", "次新", "题材股", "反转股", "活跃股", "壳资源", "ST",
)


def _is_meaningful_theme(row: dict[str, Any]) -> bool:
    if row.get("is_noise"):
        return False
    name = str(row.get("name") or "").strip()
    if not name or len(name) < 2:
        return False
    if any(k in name for k in _NOISE_THEME_KEYWORDS):
        return False
    return True


def _build_theme_movers(db: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    ff = _safe(lambda: fund_flow.get_fund_flow_overview(db, limit=60, refresh=force_refresh), {}) or {}
    raw_concept = ((ff.get("concept") or {}).get("items") or []) if isinstance(ff, dict) else []
    raw_industry = ((ff.get("industry") or {}).get("items") or []) if isinstance(ff, dict) else []

    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kind, src_list in (("概念", raw_concept), ("行业", raw_industry)):
        for r in src_list:
            if not isinstance(r, dict):
                continue
            if not _is_meaningful_theme(r):
                continue
            name = str(r.get("name") or "").strip()
            if name in seen:
                continue
            seen.add(name)
            pct = r.get("change_pct")
            if pct is None:
                continue
            try:
                pct_f = round(float(pct), 2)
            except (TypeError, ValueError):
                continue
            net_raw = r.get("net_inflow")
            try:
                net_yi = round(float(net_raw) / 1e8, 2) if net_raw is not None else 0.0
            except (TypeError, ValueError):
                net_yi = 0.0
            clean.append({
                "code": str(r.get("code") or ""),
                "name": name,
                "kind": kind,
                "change_pct": pct_f,
                "net_inflow_yi": net_yi,
            })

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
    ttl = HUB_TTL_OPEN if cal.market_open(cal.now_cn()) else HUB_TTL_CLOSED
    with _LOCK:
        if not force_refresh and _HUB_CACHE and (now_ts - _HUB_CACHE[0]) < ttl:
            return _HUB_CACHE[1]

    db = ctx.db
    now = cal.now_cn()

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_ov = ex.submit(_safe, lambda: fetch_market_overview(db, force_refresh=force_refresh), {})
        f_mp = ex.submit(_safe, lambda: buyer_intel.fetch_market_macro_pulse(db, force_refresh=force_refresh), {})
        f_tm = ex.submit(_safe, lambda: _build_theme_movers(db, force_refresh=force_refresh), {})
        ov = f_ov.result() or {}
        macro = f_mp.result() or {}
        theme_movers = f_tm.result() or {}

    llm_cfg = _safe(lambda: db.get_llm_config(), {}) or {}
    models = [m for m in (llm_cfg.get("models") or []) if isinstance(m, dict) and str(m.get("model") or "").strip()]
    latest_brief = _safe(lambda: db.read_state(HUB_BRIEF_KEY), {}) or {}

    indices = ov.get("indices") or []
    breadth = ov.get("breadth") or {}
    emotion = macro.get("emotion") or {}
    margin = macro.get("margin") or {}
    em_lat = emotion.get("latest") or {}
    yp = emotion.get("yesterday_premium") or {}

    todos = _build_todos(indices=indices, macro=macro)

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
        "active_models_count": len(models),
    }

    market_temp = _build_market_temp(breadth, indices, emotion, margin)

    res = {
        "ok": True,
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase_label,
        "kpis": kpis,
        "indices": indices,
        "breadth": breadth,
        "market_temp": market_temp,
        "theme_movers": theme_movers,
        "emotion": emotion,
        "margin": margin,
        "todos": todos,
        "latest_brief": latest_brief if isinstance(latest_brief, dict) and latest_brief.get("content") else None,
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
        f"## 今日市场总览数据（{snap.get('updated_at')} · {snap.get('phase')}）\n"
        f"- 核心指数：{idx_txt}\n"
        f"- 市场温度：{mt.get('score', '--')} 分（{mt.get('label', '--')}，口径：{mt.get('basis', '--')}）\n"
        f"- 涨跌广度：涨 {br.get('up', '--')} / 平 {br.get('flat', '--')} / 跌 {br.get('down', '--')}，温度 {br.get('temp_label', '--')}\n"
        f"- 题材涨跌：领涨 {gainer_txt}｜领跌 {loser_txt}\n"
        f"- 短线情绪：{k.get('emotion_label')}，涨停 {k.get('limit_up', '--')} 家，连板 {k.get('streak', '--')} 家，最高 {k.get('max_height', '--')} 板，晋级率 {k.get('promotion_rate_pct', '--')}%\n"
        f"- 昨日涨停今日反馈：{yp_line}\n"
        f"- 两融资金：{mg_line}\n"
    )
    sys_prompt = (
        "你是客观的 A 股市场观察分析师。基于给定公开数据，在 300 字以内用 Markdown 输出今日市场简报："
        "1) 一句话概括今日盘面强弱与情绪阶段；2) 最值得关注的主线与资金变化；3) 需留意的波动与分化风险。严禁编造数据。"
    )
    rep = llm.call_llm(ctx.db, "stock_diagnosis", prompt_text, system_override=sys_prompt, max_tokens=1200)
    if not rep.get("ok"):
        return {
            "ok": False,
            "error": str(rep.get("error") or "生成市场简报失败"),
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
