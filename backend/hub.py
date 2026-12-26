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

from . import buyer_intel, calendar_cn as cal, llm, pipeline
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
                "target_tab": "desk",
                "target_subtab": "boards",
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


def build_hub_summary(ctx: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    global _HUB_CACHE
    now_ts = time.time()
    with _LOCK:
        if not force_refresh and _HUB_CACHE and (now_ts - _HUB_CACHE[0]) < HUB_TTL:
            return _HUB_CACHE[1]

    db = ctx.db
    now = cal.now_cn()
    today_s = str(now.date())

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_ov = ex.submit(_safe, lambda: fetch_market_overview(db, force_refresh=force_refresh), {})
        f_mp = ex.submit(_safe, lambda: buyer_intel.fetch_market_macro_pulse(db, force_refresh=force_refresh), {})
        f_rh = ex.submit(_safe, lambda: buyer_intel.build_portfolio_health(ctx, book="real"), {})
        f_ph = ex.submit(_safe, lambda: buyer_intel.build_portfolio_health(ctx, book="paper"), {})
        ov = f_ov.result() or {}
        macro = f_mp.result() or {}
        real_health = f_rh.result() or {}
        paper_health = f_ph.result() or {}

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

    sh_idx = next((x for x in indices if "上证" in str(x.get("name") or "") or str(x.get("code") or "") == "000001"), indices[0] if indices else None)
    phase_info = _safe(lambda: cal.get_trading_phase(now), {}) or {}
    phase_label = str(phase_info.get("label") or phase_info.get("phase") or "A股市场")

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
        "real_cash": round(float(real_acc.get("cash") or 0.0), 2),
        "paper_cash": round(float(paper_acc.get("cash") or 0.0), 2),
        "active_models_count": len(models),
    }

    res = {
        "ok": True,
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase_label,
        "emergency_stop": emergency_stop,
        "kpis": kpis,
        "indices": indices,
        "breadth": breadth,
        "emotion": emotion,
        "margin": margin,
        "todos": todos,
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
    prompt_text = (
        f"## 今日总控数据（{snap.get('updated_at')} · {snap.get('phase')}）\n"
        f"- 核心指数：{idx_txt}\n"
        f"- 涨跌广度：涨 {br.get('up', '--')} / 平 {br.get('flat', '--')} / 跌 {br.get('down', '--')}，温度 {br.get('temp_label', '--')}\n"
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
