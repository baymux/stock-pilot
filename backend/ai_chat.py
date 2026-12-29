# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 对话投研助手引擎（v5.0，纯 Python 3.9 标准库）。

支持多会话持久化、可切换已配置大模型（绝不向前端泄露 API Key）、
一键附带实时客观上下文（大盘/持仓/指定个股 K 线与基本面估值参考）。
"""

import re
from typing import Any
from uuid import uuid4

from . import buyer_intel, calendar_cn as cal, hub, llm
from .config import normalize_code

CHAT_KEY = "chat:sessions"
MAX_SESSIONS = 20
MAX_MESSAGES = 30
MAX_MSG_LEN = 4000


def _load_sessions(db: Any) -> list[dict[str, Any]]:
    raw = db.read_state(CHAT_KEY) or {}
    rows = raw.get("sessions") if isinstance(raw, dict) else []
    if not isinstance(rows, list):
        return []
    out = [s for s in rows if isinstance(s, dict) and s.get("id")]
    out.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    return out


def _save_sessions(db: Any, sessions: list[dict[str, Any]]) -> None:
    sessions.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    db.save_state(CHAT_KEY, {"sessions": sessions[:MAX_SESSIONS]})


def _safe_models(db: Any) -> list[dict[str, Any]]:
    cfg = db.get_llm_config() or {}
    default_id = str(cfg.get("default_model_id") or "")
    out: list[dict[str, Any]] = []
    for m in cfg.get("models") or []:
        if not isinstance(m, dict):
            continue
        model_name = str(m.get("model") or "").strip()
        if not model_name:
            continue
        mid = str(m.get("id") or "")
        out.append(
            {
                "id": mid,
                "alias": str(m.get("alias") or model_name),
                "provider": str(m.get("provider") or ""),
                "model": model_name,
                "is_default": bool(mid and mid == default_id) or bool(m.get("is_default")),
            }
        )
    return out


def list_sessions(db: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "sessions": _load_sessions(db),
        "models": _safe_models(db),
    }


def _build_attached_context(ctx: Any, attach_context: str) -> tuple[str, str]:
    key = str(attach_context or "none").strip()
    if not key or key == "none":
        return "", ""
    if key == "market":
        try:
            snap = hub.build_hub_summary(ctx, force_refresh=False)
            k = snap.get("kpis") or {}
            idxs = "；".join(
                f"{x.get('name')} {x.get('price')}({float(x.get('pct') or 0):+.2f}%)"
                for x in (snap.get("indices") or [])[:5]
            )
            em = snap.get("emotion") or {}
            yp = em.get("yesterday_premium") or {}
            yp_txt = (
                f"昨日涨停均溢价 {float(yp.get('avg_premium_pct') or 0):+.2f}%，红盘率 {float(yp.get('positive_ratio_pct') or 0):.0f}%"
                if yp.get("ok")
                else "待积累"
            )
            txt = (
                f"【附带实时大盘上下文 · {snap.get('updated_at')}】\n"
                f"- 核心指数：{idxs}\n"
                f"- 情绪阶段：{k.get('emotion_label')}，涨停 {k.get('limit_up', '--')} 家，连板 {k.get('streak', '--')} 家，晋级率 {k.get('promotion_rate_pct', '--')}%\n"
                f"- 昨日反馈：{yp_txt}\n"
            )
            return txt, "今日大盘与情绪"
        except Exception:
            return "", ""

    if key == "portfolio":
        try:
            rh = buyer_intel.build_portfolio_health(ctx, book="real")
            ph = buyer_intel.build_portfolio_health(ctx, book="paper")
            rm = rh.get("metrics") or {}
            pm = ph.get("metrics") or {}
            txt = (
                "【附带我的持仓体检上下文】\n"
                f"- 实盘手记：健康分 {rh.get('score')}，仓位 {rm.get('position_pct', 0)}%，持仓 {rm.get('holding_count', 0)} 只，止损覆盖 {rm.get('stop_coverage_pct', 100)}%\n"
                f"- 模拟盘：健康分 {ph.get('score')}，仓位 {pm.get('position_pct', 0)}%，持仓 {pm.get('holding_count', 0)} 只，止损覆盖 {pm.get('stop_coverage_pct', 100)}%\n"
            )
            return txt, "实盘与模拟持仓"
        except Exception:
            return "", ""

    if key.startswith("stock:"):
        code = normalize_code(key.split(":", 1)[1])
        if not re.fullmatch(r"\d{6}", code):
            return "", ""
        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            dec = (ana or {}).get("decision") or {}
            ba = buyer_intel.fetch_stock_buyer_audit(ctx.db, code, force_refresh=False)
            val = (ba or {}).get("valuation") or {}
            m_txt = "、".join(f"{m['label']}={m['value']}" for m in (val.get("metrics") or []))
            rf_txt = "；".join((ba or {}).get("red_flags") or []) or "无"
            txt = (
                f"【附带个股快照 · {ana.get('name') or code}({code})】\n"
                f"- 现价：¥{dec.get('last_price', '--')}（{dec.get('last_pct', '--')}%）｜信号：{dec.get('badge', '--')} — {dec.get('headline', '')}\n"
                f"- 基本面评估：{ba.get('verdict_label', '--')}｜拐点：{ba.get('inflection_label', '--')}｜风险提示：{rf_txt}\n"
                f"- 估值锚（{val.get('framework_label', '')}）：{val.get('valuation_label', '--')}｜{m_txt}\n"
            )
            return txt, f"个股 {code}"
        except Exception:
            return "", ""

    return "", ""


_CHAT_SYS_PROMPT = (
    "你是 Stock Pilot A 股/ETF 客观数据分析助手。仅基于行情、资金流与财务数据做中性分析，不强加写死的买卖纪律；"
    "回答务实清晰、用中文分点输出；若附带了实时客观数据请直接引用，未提供的数字明确标注待核，绝不编造。"
)


def _prepare_session_and_prompt(
    sessions: list[dict[str, Any]],
    session_id: str,
    msg: str,
    now_s: str,
    ctx_text: str,
) -> tuple[dict[str, Any], str]:
    sid = str(session_id or "").strip()
    target = next((s for s in sessions if s.get("id") == sid), None)
    if target is None:
        sid = sid or f"chat_{uuid4().hex[:10]}"
        target = {
            "id": sid,
            "title": msg[:22] + ("…" if len(msg) > 22 else ""),
            "created_at": now_s,
            "updated_at": now_s,
            "messages": [],
        }
        sessions.insert(0, target)

    history = target.get("messages") if isinstance(target.get("messages"), list) else []
    recent_turns = history[-8:]
    parts: list[str] = []
    if ctx_text:
        parts.append(ctx_text)
    if recent_turns:
        parts.append("## 最近对话上下文")
        for turn in recent_turns:
            r_lbl = "用户" if turn.get("role") == "user" else "助手"
            parts.append(f"{r_lbl}：{str(turn.get('content') or '')[:800]}")
    parts.append(f"## 当前用户提问\n{msg}")
    return target, "\n\n".join(parts)


def _persist_turn(
    db: Any,
    session_id: str,
    title: str,
    created_at: str,
    msg: str,
    user_at: str,
    ctx_label: str,
    content: str,
    model_alias: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    user_msg = {"role": "user", "content": msg, "at": user_at, "context_label": ctx_label}
    assistant_msg = {
        "role": "assistant",
        "content": str(content or ""),
        "at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "model_alias": str(model_alias or ""),
    }
    with db.transaction(immediate=True):
        sessions = _load_sessions(db)
        target = next((s for s in sessions if s.get("id") == session_id), None)
        if target is None:
            target = {
                "id": session_id,
                "title": title,
                "created_at": created_at,
                "updated_at": assistant_msg["at"],
                "messages": [],
            }
            sessions.insert(0, target)
        history = target.get("messages") if isinstance(target.get("messages"), list) else []
        history.extend([user_msg, assistant_msg])
        target["messages"] = history[-MAX_MESSAGES:]
        target["updated_at"] = assistant_msg["at"]
        _save_sessions(db, sessions)
    return target, assistant_msg


def send_message(
    ctx: Any,
    *,
    session_id: str = "",
    message: str = "",
    model_id: str | None = None,
    attach_context: str = "none",
) -> dict[str, Any]:
    msg = str(message or "").strip()
    if not msg:
        return {"ok": False, "error": "请输入问题后再发送"}
    if len(msg) > MAX_MSG_LEN:
        msg = msg[:MAX_MSG_LEN]

    db = ctx.db
    now_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    ctx_text, ctx_label = _build_attached_context(ctx, attach_context)

    sessions = _load_sessions(db)
    target, prompt_text = _prepare_session_and_prompt(sessions, session_id, msg, now_s, ctx_text)

    rep = llm.call_llm(
        db,
        "ai_copilot",
        prompt_text,
        model_id=(model_id or None),
        system_override=_CHAT_SYS_PROMPT,
        max_tokens=2400,
    )
    if not rep.get("ok"):
        return {
            "ok": False,
            "error": str(rep.get("error") or "模型调用失败"),
            "need_config": bool(rep.get("need_config")),
        }

    saved_target, assistant_msg = _persist_turn(
        db,
        str(target["id"]),
        str(target["title"]),
        str(target["created_at"]),
        msg,
        now_s,
        ctx_label,
        str(rep.get("content") or ""),
        str(rep.get("model_alias") or rep.get("model") or ""),
    )
    return {"ok": True, "session": saved_target, "reply": assistant_msg}


def stream_message(
    ctx: Any,
    *,
    session_id: str = "",
    message: str = "",
    model_id: str | None = None,
    attach_context: str = "none",
):
    """SSE 流式对话生成器：先推送上下文状态与 meta，再增量推送 thinking/delta，完成后落盘。"""
    msg = str(message or "").strip()
    if not msg:
        yield {"type": "error", "error": "请输入问题后再发送"}
        return
    if len(msg) > MAX_MSG_LEN:
        msg = msg[:MAX_MSG_LEN]

    db = ctx.db
    now_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    attach_key = str(attach_context or "none").strip()
    if attach_key and attach_key != "none":
        yield {"type": "status", "text": "正在整理实时行情上下文…"}
    ctx_text, ctx_label = _build_attached_context(ctx, attach_key)

    sessions = _load_sessions(db)
    target, prompt_text = _prepare_session_and_prompt(sessions, session_id, msg, now_s, ctx_text)
    sid = str(target["id"])
    yield {"type": "meta", "session_id": sid, "context_label": ctx_label, "at": now_s}

    for ev in llm.call_llm_stream(
        db,
        "ai_copilot",
        prompt_text,
        model_id=(model_id or None),
        system_override=_CHAT_SYS_PROMPT,
        max_tokens=2400,
    ):
        etype = ev.get("type")
        if etype == "thinking":
            yield {"type": "thinking", "text": "模型深度思考中…"}
        elif etype == "delta":
            yield ev
        elif etype == "error":
            yield ev
            return
        elif etype == "done":
            full_text = str(ev.get("content") or "").strip()
            if not full_text:
                yield {"type": "error", "error": "大模型返回的内容为空"}
                return
            saved_target, assistant_msg = _persist_turn(
                db,
                sid,
                str(target["title"]),
                str(target["created_at"]),
                msg,
                now_s,
                ctx_label,
                full_text,
                str(ev.get("model_alias") or ev.get("model") or ""),
            )
            yield {"type": "done", "session": saved_target, "reply": assistant_msg}
            return


def delete_session(db: Any, session_id: str) -> dict[str, Any]:
    sid = str(session_id or "").strip()
    if not sid:
        return {"ok": False, "removed": False, "error": "缺少会话 ID"}
    with db.transaction(immediate=True):
        sessions = _load_sessions(db)
        kept = [s for s in sessions if s.get("id") != sid]
        removed = len(kept) != len(sessions)
        if removed:
            _save_sessions(db, kept)
    return {"ok": True, "removed": removed}
