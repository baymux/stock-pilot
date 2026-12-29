# -*- coding: utf-8 -*-
from __future__ import annotations

"""四步递进智能投研流水线（v4.4.0）。

严格遵循用户指定的层层递进闭环：
  Stage 1 · 行情分析（自动大盘定调，提取环境/仓位上限/聚焦板块/回避板块）
  Stage 2 · 策略选股（承接 Stage 1 结论 + 按北京时段智能过滤或全部执行 + 初筛去芜）
  Stage 3 · 个股分析（承接 Stage 2 精华标的 + K线技术 + 情报 + 专属提示词 AI 复核 + 留精去芜）
  Stage 4 · 交易计划 & 模拟盘自动买卖（通过复核的精华自动写入实盘参考计划与模拟盘条件单）
"""

from concurrent.futures import ThreadPoolExecutor
import re
import threading
import time
from typing import Any
from uuid import uuid4

from . import (
    calendar_cn as cal,
    llm,
    pool_dispatch,
    prompt_runner,
    selection_library as lib,
    selection_pool,
)
from .datasources import fetch_enriched_stock_intel

PIPELINE_JOBS = "selection:pipeline_jobs"
PIPELINE_SCHED_KEY = "pipeline:schedule_cfg"
KEEP_PIPELINES = 30
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RUN_IDS: set[str] = set()
_SCHED_LOCK = threading.Lock()

DEFAULT_SCHEDULE_CFG: dict[str, Any] = {
    "enabled": False,
    "interval_minutes": 30,
    "scan_mode": "fast_scan",
    "mode": "smart_time",
    "pre_open_run": True,
    "post_close_run": True,
    "trading_hours_only": True,
    "max_pick_prompts": 3,
    "max_stock_analyze": 4,
    "add_real_plan": True,
    "add_paper": True,
    "last_intraday_ts": 0.0,
    "last_pre_day": "",
    "last_post_day": "",
}


def _load(db) -> list[dict[str, Any]]:
    rows = (db.read_state(PIPELINE_JOBS) or {}).get("rows", [])
    return rows if isinstance(rows, list) else []


def _recover_stale_running(db, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    changed = False
    now_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    with _ACTIVE_LOCK:
        active_snapshot = set(_ACTIVE_RUN_IDS)
    for r in rows:
        if r.get("status") == "running" and r.get("id") not in active_snapshot:
            r["status"] = "failed"
            r["finished_at"] = r.get("finished_at") or now_s
            r["summary"] = "上次运行因服务重启或中断已自动回收，可重新运行"
            for st in r.get("stages") or []:
                if st.get("status") == "running":
                    st["status"] = "failed"
                    st["summary"] = "中断已自动回收"
            changed = True
    if changed:
        with db.transaction(immediate=True):
            db.save_state(PIPELINE_JOBS, dict(rows=rows[:KEEP_PIPELINES]))
    return rows


def _save(db, job: dict[str, Any]) -> None:
    with db.transaction(immediate=True):
        rows = _load(db)
        rows = [job] + [r for r in rows if r.get("id") != job.get("id")]
        db.save_state(PIPELINE_JOBS, dict(rows=rows[:KEEP_PIPELINES]))


def get_latest(db) -> dict[str, Any] | None:
    rows = _recover_stale_running(db, _load(db))
    return rows[0] if rows else None


def list_history(db, limit: int = 30) -> list[dict[str, Any]]:
    rows = _recover_stale_running(db, _load(db))
    return rows[: max(1, min(100, int(limit or 30)))]


def delete_history(db, pid: str) -> bool:
    clean_id = str(pid or "").strip()
    if not clean_id:
        return False
    with db.transaction(immediate=True):
        rows = _load(db)
        kept = [r for r in rows if r.get("id") != clean_id]
        removed = len(kept) != len(rows)
        if removed:
            db.save_state(PIPELINE_JOBS, dict(rows=kept))
        return removed


def get_status(db, pid: str) -> dict[str, Any] | None:
    for r in _load(db):
        if r.get("id") == pid:
            return r
    return None


def cancel_pipeline(db, pid: str) -> bool:
    with db.transaction(immediate=True):
        rows = _load(db)
        for r in rows:
            if r.get("id") == pid and r.get("status") == "running":
                r["cancelled"] = True
                r["status"] = "cancelled"
                r["finished_at"] = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
                db.save_state(PIPELINE_JOBS, dict(rows=rows))
                return True
    return False


def _is_cancelled(db, pid: str) -> bool:
    j = get_status(db, pid)
    return bool(j and j.get("cancelled"))


def _extract_stage1_signals(md: str, raw_dossier: str, macro_pulse: dict[str, Any] | None = None) -> dict[str, Any]:
    """从 Stage 1 行情分析报告中提炼结构化上下文，并叠加两融/情绪确定性硬闸门。"""
    txt = str(md or "")
    pos_cap = 20
    m_cap = re.search(r"(?:总仓位上限|仓位上限|上限)\s*[:：≤<~]?\s*(\d{1,3})\s*%", txt)
    if m_cap:
        pos_cap = max(0, min(100, int(m_cap.group(1))))
    if any(k in txt for k in ("空仓", "冰点", "退潮", "偏冷", "衰退")):
        regime = "defense"
        regime_label = "防守/偏冷"
        prefer_styles = ["etf", "long", "pullback"]
    elif any(k in txt for k in ("偏暖", "火热", "进攻", "普涨", "主升")):
        regime = "normal"
        regime_label = "偏暖/进攻"
        prefer_styles = ["short", "mid", "pullback"]
    else:
        regime = "caution"
        regime_label = "震荡分化"
        prefer_styles = ["pullback", "long", "etf"]

    macro_gate = ""
    if isinstance(macro_pulse, dict):
        mg = macro_pulse.get("margin") or {}
        em = macro_pulse.get("emotion") or {}
        emo_lbl = str(em.get("emotion_label") or "")
        t5 = float(mg.get("trend_5d_yi") or 0.0) if mg.get("ok") else 0.0
        gates: list[str] = []
        if emo_lbl in ("冰点谨慎", "偏冷防守") and mg.get("ok") and t5 < -50.0:
            pos_cap = min(pos_cap, 30)
            regime = "defense"
            regime_label = "防守/偏冷"
            prefer_styles = ["etf", "long", "pullback"]
            gates.append(f"情绪偏冷+两融5日净流出({t5:.1f}亿)，仓位硬上限收紧至 ≤30%")
        elif emo_lbl == "活跃进攻" and mg.get("ok") and t5 > 50.0:
            gates.append(f"情绪活跃+两融5日净流入(+{t5:.1f}亿)，允许正常进攻")
        yp = em.get("yesterday_premium") or {}
        latest_promo = (em.get("latest") or {}).get("promotion_rate_pct")
        if yp.get("ok"):
            avg_yp = float(yp.get("avg_premium_pct") or 0.0)
            pos_yp = float(yp.get("positive_ratio_pct") or 100.0)
            if avg_yp <= -2.0 or (avg_yp <= -1.0 and pos_yp <= 35.0):
                pos_cap = min(pos_cap, 25)
                regime = "defense"
                regime_label = "防守/偏冷"
                prefer_styles = ["etf", "long", "pullback"]
                gates.append(
                    f"昨日涨停今日均溢价 {avg_yp:+.2f}%（红盘率 {pos_yp:.0f}%，{yp.get('feedback_label') or '亏钱效应'}），仓位硬上限收紧至 ≤25%"
                )
        elif latest_promo is not None and float(latest_promo) < 10.0 and emo_lbl in ("冰点谨慎", "偏冷防守"):
            pos_cap = min(pos_cap, 30)
            regime = "defense"
            regime_label = "防守/偏冷"
            prefer_styles = ["etf", "long", "pullback"]
            gates.append(f"连板晋级率仅 {float(latest_promo):.1f}% 且短线偏冷，仓位硬上限收紧至 ≤30%")
        macro_gate = "；".join(gates)

    # 从领涨/流入文本里粗提行业词
    focus: list[str] = []
    avoid: list[str] = []
    for m in re.finditer(r"行业净流入[：:]\s*([^\n]+)", raw_dossier):
        for seg in re.split(r"[、,，]", m.group(1)):
            nm = re.sub(r"\([^)]*\)", "", seg).strip()
            if nm and nm not in focus:
                focus.append(nm)
    for m in re.finditer(r"行业净流出[：:]\s*([^\n]+)", raw_dossier):
        for seg in re.split(r"[、,，]", m.group(1)):
            nm = re.sub(r"\([^)]*\)", "", seg).strip()
            if nm and nm not in avoid:
                avoid.append(nm)
    return dict(
        regime=regime,
        regime_label=regime_label,
        max_pos_pct=pos_cap,
        prefer_styles=prefer_styles,
        focus_sectors=focus[:5],
        avoid_sectors=avoid[:5],
        macro_gate=macro_gate,
        excerpt=prompt_runner._extract_excerpt(txt, 140),
    )


def _select_stage2_prompts(db, mode: str, prefer_styles: list[str], max_pick_prompts: int | None, now) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    customs = [lib.enrich_custom_prompt(x) for x in (db.list_custom_prompts() or [])]
    originals = lib.effective_originals()
    all_picks = [p for p in [*customs, *originals] if p.get("scope") == "market_pick"]
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for p in all_picks:
        if mode == "smart_time":
            ok, reason = lib.check_prompt_time_eligibility(p, now)
            if not ok:
                skipped.append(dict(key=p["key"], label=p["label"], time_slot_label=p.get("time_slot_label", ""), reason=reason))
                continue
        selected.append(p)
    # 优先排 Stage 1 推荐的风格
    _prio_keys = ("text_1", "text_2", "text_4", "text_9", "builtin_value_leader", "builtin_pullback_low", "builtin_etf_rotation", "builtin_multi_balanced")
    def _rank(p):
        st = str(p.get("style") or "")
        st_rank = prefer_styles.index(st) if st in prefer_styles else 99
        return (0 if p.get("is_custom") else 1, st_rank, 0 if p.get("key") in _prio_keys else 1)
    selected.sort(key=_rank)
    if max_pick_prompts and max_pick_prompts > 0:
        selected = selected[:max_pick_prompts]
    elif mode == "all":
        selected = selected[:8]
    return selected, skipped


def _scan_holdings_buy_sell(ctx) -> dict[str, Any]:
    """实时扫描全部实盘与模拟盘持仓的买卖、止损与缺失保护信号。"""
    db = ctx.db
    raw_positions: list[dict[str, Any]] = []
    try:
        for h in db.list_holdings(status="open") or []:
            if str(h.get("account_type") or "real") != "real":
                continue
            qty = int(h.get("qty") or 0)
            if qty <= 0:
                continue
            raw_positions.append(dict(
                book="real",
                book_label="实盘",
                code=str(h.get("code") or "").strip(),
                name=str(h.get("name") or h.get("code") or ""),
                qty=qty,
                avg_cost=float(h.get("avg_cost") or 0.0),
                stop_loss=float(h.get("stop_loss") or 0.0),
            ))
    except Exception:
        pass
    try:
        for p in db.list_positions() or []:
            qty = int(p.get("qty") or 0)
            if qty <= 0:
                continue
            raw_positions.append(dict(
                book="paper",
                book_label="模拟盘",
                code=str(p.get("code") or "").strip(),
                name=str(p.get("name") or p.get("code") or ""),
                qty=qty,
                avg_cost=float(p.get("avg_cost") or 0.0),
                stop_loss=float(p.get("stop_loss") or 0.0),
            ))
    except Exception:
        pass

    items: list[dict[str, Any]] = []
    sell_alerts: list[dict[str, Any]] = []
    missing_stops: list[dict[str, Any]] = []
    add_candidates: list[dict[str, Any]] = []
    for pos in raw_positions:
        code = pos["code"]
        if not code:
            continue
        last_p = pos["avg_cost"]
        action = "WAIT"
        headline = ""
        kstate = ""
        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            dec = (ana or {}).get("decision") or {}
            last_p = float(dec.get("last_price") or pos["avg_cost"] or 0.0)
            action = str(dec.get("action") or "WAIT").upper()
            headline = str(dec.get("headline") or dec.get("badge") or "")
            kstate = str((((ana or {}).get("kline_studio") or {}).get("current_state") or {}).get("label") or "")
            pos["name"] = str((ana or {}).get("name") or pos["name"])
        except Exception:
            pass
        cost = pos["avg_cost"]
        pnl_pct = round((last_p / cost - 1.0) * 100.0, 2) if cost > 0 and last_p > 0 else 0.0
        sl = pos["stop_loss"]
        if sl > 0 and last_p > 0 and last_p <= sl:
            sig_code, sig_label = "SELL_STOP", "触发止损·建议卖出"
            reason = f"现价 ¥{last_p:.3f} 已跌破止损 ¥{sl:.3f}"
        elif action == "SELL" or ("高位" in kstate or "卖点" in kstate):
            sig_code, sig_label = "SELL_SIGNAL", "技术卖点·建议减仓/止盈"
            reason = headline or kstate or "触发卖出信号"
        elif sl <= 0:
            sig_code, sig_label = "ADD_STOP", "缺失止损·立即补齐"
            reason = "未设置硬止损保护线，建议补设"
        elif action == "BUY" and pnl_pct >= -2.0:
            sig_code, sig_label = "BUY_ADD", "趋势回踩·可考虑低吸"
            reason = headline or "趋势健康出现买入/回踩信号"
        else:
            sig_code, sig_label = "HOLD", "持有观察"
            reason = headline or "暂无急迫买卖动作"

        rec = dict(
            book=pos["book"],
            book_label=pos["book_label"],
            code=code,
            name=pos["name"],
            qty=pos["qty"],
            avg_cost=round(cost, 3),
            last_price=round(last_p, 3),
            pnl_pct=pnl_pct,
            stop_loss=round(sl, 3),
            signal=sig_code,
            signal_label=sig_label,
            reason=reason,
        )
        items.append(rec)
        if sig_code in ("SELL_STOP", "SELL_SIGNAL"):
            sell_alerts.append(rec)
        elif sig_code == "ADD_STOP":
            missing_stops.append(rec)
        elif sig_code == "BUY_ADD":
            add_candidates.append(rec)

    summary = (
        f"扫描持仓 {len(items)} 笔 · 卖出预警 {len(sell_alerts)} · "
        f"缺失止损 {len(missing_stops)} · 低吸关注 {len(add_candidates)}"
        if items
        else "当前空仓，无需持仓卖出处理"
    )
    return dict(
        total=len(items),
        sell_alerts=sell_alerts,
        missing_stops=missing_stops,
        add_candidates=add_candidates,
        items=items,
        summary=summary,
    )


def _is_stock_keep(ana: dict[str, Any], ai_md: str, buyer_audit: dict[str, Any] | None = None) -> tuple[bool, str]:
    dec = ana.get("decision") or {}
    action = str(dec.get("action") or "WAIT").upper()
    if action in ("FORBID", "SELL") or dec.get("hard_veto"):
        return False, str(dec.get("headline") or dec.get("badge") or "触发技术红灯，禁止追高/买入")[:90]
    if isinstance(buyer_audit, dict) and buyer_audit.get("ok"):
        rflags = buyer_audit.get("red_flags") or []
        if buyer_audit.get("grade") == "danger" and rflags:
            return False, f"买方排雷红灯拦截：{str(rflags[0])[:80]}"
    head = str(ai_md or "")[:360]
    if any(k in head for k in ("坚决放弃", "禁止买入", "不建议买", "回避为主", "偏空/回避")):
        return False, "AI 个股复核明确提示回避/放弃"
    stance = prompt_runner._detect_stance(ai_md)
    if stance == "偏空/回避":
        return False, "AI 个股复核立场偏空/回避"
    return True, f"通过复核（AI立场：{stance}）"


def _run_pipeline_worker(ctx, job: dict[str, Any], opts: dict[str, Any]) -> None:
    db = ctx.db
    pid = job["id"]
    mode = opts["mode"]
    scan_mode = opts.get("scan_mode", "full_ai")
    max_pick_prompts = opts["max_pick_prompts"]
    max_stock_analyze = opts["max_stock_analyze"]
    max_dispatch = opts["max_dispatch"]
    add_real_plan = opts["add_real_plan"]
    add_paper = opts["add_paper"]
    custom_codes = list(opts.get("custom_codes") or [])
    custom_source_label = str(opts.get("custom_source_label") or "策略选股").strip()

    def _set_stage(idx: int, status: str, summary: str, **extra):
        st = job["stages"][idx]
        st["status"] = status
        st["summary"] = summary
        for k, v in extra.items():
            st[k] = v
        _save(db, job)

    with _ACTIVE_LOCK:
        _ACTIVE_RUN_IDS.add(pid)
    try:
        now = cal.now_cn()
        now_s = now.strftime("%Y-%m-%d %H:%M:%S")
        # ==================== Stage 1: 行情分析 ====================
        if scan_mode == "fast_scan":
            _set_stage(0, "running", "正在极速采集大盘指数、10日情绪、昨日涨停溢价与两融…", started_at=now_s)
            macro_pulse = None
            hub_snap = None
            try:
                from . import buyer_intel, hub as hub_mod
                macro_pulse = buyer_intel.fetch_market_macro_pulse(db, force_refresh=False)
                hub_snap = hub_mod.build_hub_summary(ctx, force_refresh=False)
            except Exception:
                pass
            br = (hub_snap or {}).get("breadth") or {}
            em = (macro_pulse or {}).get("emotion") or {}
            mg = (macro_pulse or {}).get("margin") or {}
            yp = em.get("yesterday_premium") or {}
            idxs_s = "、".join(
                f"{x.get('name')} {float(x.get('pct') or 0):+.2f}%"
                for x in ((hub_snap or {}).get("indices") or [])[:4]
            ) or "指数待核"
            yp_line = (
                f"{float(yp.get('avg_premium_pct') or 0):+.2f}%（红盘率 {float(yp.get('positive_ratio_pct') or 0):.0f}%）"
                if yp.get("ok")
                else "待积累"
            )
            mg_line = f"{float(mg.get('trend_5d_yi') or 0):+.1f} 亿" if mg.get("ok") else "待核"
            s1_md = (
                f"### 极速行情快照（0 Token · {now_s}）\n"
                f"- **核心指数**：{idxs_s}\n"
                f"- **短线情绪**：{em.get('emotion_label', '--')}（涨停 {(em.get('latest') or {}).get('limit_up', '--')} 家 · 晋级率 {(em.get('latest') or {}).get('promotion_rate_pct', '--')}%）\n"
                f"- **昨日涨停反馈**：{yp_line}\n"
                f"- **两融5日趋势**：{mg_line}\n"
                f"- **涨跌广度**：涨 {br.get('up', '--')} / 跌 {br.get('down', '--')}\n"
            )
            dossier = ""
            pool_map = {}
            data_summary = "极速客观行情快照"
            sig = _extract_stage1_signals("市场震荡，建议仓位上限 40%", "", macro_pulse=macro_pulse)
        else:
            _set_stage(0, "running", "正在采集四大指数、资金流、题材与快讯并调用行情专属提示词…", started_at=now_s)
            dossier, pool_map, data_summary = prompt_runner._collect_market_wide(ctx, {"style": "balanced", "group": "multi"})
            s1_res = llm.ai_analyze_module(ctx, "overview", dossier)
            s1_md = str(s1_res.get("content") or "") if s1_res.get("ok") else ""
            if not s1_res.get("ok"):
                s1_md = f"行情分析调用降级：{s1_res.get('error') or '未知原因'}；使用客观行情数据继续。"
            macro_pulse = None
            try:
                from . import buyer_intel
                macro_pulse = buyer_intel.fetch_market_macro_pulse(db, force_refresh=False)
            except Exception:
                macro_pulse = None
            sig = _extract_stage1_signals(s1_md, dossier, macro_pulse=macro_pulse)
            if s1_res.get("ok"):
                try:
                    db.save_prompt_analysis_record(dict(
                        job_id=f"{pid}_stage1",
                        prompt_key="pipeline_stage1",
                        prompt_label="流水线·行情总览定调",
                        prompt_category="大盘与复盘",
                        scope="market_analysis",
                        target_code="",
                        target_name="",
                        analyzed_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
                        model_summary=str(s1_res.get("model_alias") or s1_res.get("model") or ""),
                        consensus_label=sig["regime_label"],
                        consensus_summary=sig["excerpt"],
                        stance="观望" if sig["regime"] != "normal" else "偏多",
                        data_summary=data_summary,
                        report_markdown=s1_md,
                        model_results=[],
                        cross_validation={},
                    ))
                except Exception:
                    pass
        theme_sig: dict[str, Any] = {}
        try:
            from . import theme_radar
            theme_sig = theme_radar.get_pipeline_theme_signals(db, limit=5)
            fnames = list(theme_sig.get("focus_names") or [])
            if fnames:
                cur_focus = list(sig.get("focus_sectors") or [])
                for fn in fnames:
                    if fn not in cur_focus and len(cur_focus) < 5:
                        cur_focus.append(fn)
                sig["focus_sectors"] = cur_focus
                s1_md = s1_md.rstrip() + "\n- **主线趋势题材**：" + "、".join(fnames[:4]) + "\n"
        except Exception:
            theme_sig = {}
        upcoming_events: list[dict[str, Any]] = []
        try:
            from . import hot_center
            tl_ctx = hot_center.get_upcoming_timeline_context(days_ahead=5, limit=6)
            upcoming_events = list(tl_ctx.get("events") or [])
            if upcoming_events:
                cur_focus = list(sig.get("focus_sectors") or [])
                for sn in (tl_ctx.get("focus_sectors") or []):
                    if sn not in cur_focus and len(cur_focus) < 6:
                        cur_focus.append(sn)
                sig["focus_sectors"] = cur_focus
                ev_brief = "；".join(
                    f"[{e.get('date', '')[5:]}] {e.get('title', '')}"
                    for e in upcoming_events[:4]
                )
                s1_md = s1_md.rstrip() + f"\n- **近期重大催化（5日内）**：{ev_brief}\n"
        except Exception:
            upcoming_events = []
        _set_stage(
            0,
            "done",
            f"{sig['regime_label']} · 建议仓位上限 ≤{sig['max_pos_pct']}% · 主线：{'、'.join(sig['focus_sectors'][:3]) or '待核'}",
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dict(sig, data_summary=data_summary, report_markdown=s1_md, theme_leaders=theme_sig.get("leaders") or [], upcoming_events=upcoming_events, prompt_title="极速客观扫描" if scan_mode == "fast_scan" else ""),
        )
        if _is_cancelled(db, pid):
            return

        # ==================== Stage 2: 策略选股 ====================
        _set_stage(1, "running", "正在承接 Stage 1 行情结论并筛选候选标的…", started_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        selected_prompts: list[dict[str, Any]] = []
        skipped_prompts: list[dict[str, Any]] = []
        pick_candidates: dict[str, dict[str, Any]] = {}
        stage2_prompt_logs: list[dict[str, Any]] = []
        ev_bridge = ""
        if upcoming_events:
            ev_items = "；".join(
                f"[{str(e.get('date') or '')[5:]}] {e.get('title', '')}"
                for e in upcoming_events[:4]
            )
            ev_bridge = f"- 近期重大催化事件：{ev_items}\n"
        stage1_bridge = (
            f"### 【承接第1步·行情分析结论】\n"
            f"- 当前环境：{sig['regime_label']}（建议总仓位上限 ≤{sig['max_pos_pct']}%）\n"
            f"- 优先关注资金主线：{'、'.join(sig['focus_sectors']) or '无明显集中'}\n"
            f"- 注意回避流出/退潮方向：{'、'.join(sig['avoid_sectors']) or '无'}\n"
            f"{ev_bridge}"
            f"- 摘要：{sig['excerpt']}\n"
        )
        if custom_codes:
            for cc in custom_codes:
                pick_candidates[cc] = dict(
                    code=cc,
                    name=cc,
                    reason=f"指定导入（{custom_source_label}）",
                    prompts=[custom_source_label],
                    votes=10,
                    score=95.0,
                )
        elif scan_mode != "fast_scan":
            selected_prompts, skipped_prompts = _select_stage2_prompts(db, mode, sig["prefer_styles"], max_pick_prompts, now)
            if not selected_prompts:
                _set_stage(1, "done", "当前时段无可执行选股策略", skipped_prompts=skipped_prompts, selected_prompts=[])
            models = prompt_runner._list_target_models(db)
            prog_lock = threading.Lock()
            done_cnt = [0]

            def _exec_pick_prompt(p: dict[str, Any]) -> None:
                if _is_cancelled(db, pid):
                    return
                user_msg = f"{stage1_bridge}\n\n{dossier}\n\n---\n### 选股策略指令\n{p['guide']}"
                def _call_m(m):
                    mid_arg = None if m["id"] == "__fallback__" else m["id"]
                    try:
                        rep = llm.call_llm(db, "studio_cross", user_msg, model_id=mid_arg, system_override=prompt_runner._MARKET_PICK_SYS, max_tokens=6144, timeout_limit=45)
                    except Exception as exc:
                        return dict(model_id=m["id"], model_alias=m["alias"], status="failed", reason=str(exc)[:80], picks=[], report_markdown="")
                    if not rep.get("ok"):
                        return dict(model_id=m["id"], model_alias=m["alias"], status="failed", reason=str(rep.get("error") or "失败"), picks=[], report_markdown="")
                    md, m_picks = prompt_runner._extract_picks(str(rep.get("content") or ""), pool_map)
                    return dict(model_id=m["id"], model_alias=str(rep.get("model_alias") or m["alias"]), status="ok", picks=m_picks, report_markdown=md)

                with ThreadPoolExecutor(max_workers=max(1, min(len(models), 4))) as ex:
                    m_res = list(ex.map(_call_m, models))
                xv = prompt_runner._build_cross_validation("market_pick", m_res, pool_map)
                fin_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
                if xv["ok_models"] > 0 and xv["consensus_picks"]:
                    first_ok = next(r for r in m_res if r.get("status") == "ok")
                    db.save_prompt_stock_picks([
                        dict(
                            job_id=f"{pid}_{p['key']}",
                            prompt_key=p["key"],
                            prompt_label=p["label"],
                            prompt_category=str(p.get("category") or ""),
                            prompt_style=str(p.get("style") or ""),
                            code=cp["code"],
                            name=cp["name"],
                            recommended_at=fin_s,
                            snapshot_at=fin_s,
                            rec_price=float(cp.get("price") or 0.0),
                            basis=f"[流水线·{cp['consensus_level']} {cp['vote_count']}/{cp['total_ok_models']}] {cp['reason']}",
                            conclusion=first_ok["report_markdown"][:1000],
                            risks=[cp["risk"]] if cp.get("risk") else [],
                            model_name="、".join(cp["supporters"]),
                        )
                        for cp in xv["consensus_picks"]
                    ])
                with prog_lock:
                    stage2_prompt_logs.append(dict(key=p["key"], label=p["label"], time_slot_label=p.get("time_slot_label", ""), picks_count=len(xv["consensus_picks"]), ok_models=xv["ok_models"], total_models=xv["total_models"]))
                    for cp in xv["consensus_picks"]:
                        c = cp["code"]
                        if c not in pick_candidates:
                            pick_candidates[c] = dict(code=c, name=cp["name"], reason=cp["reason"], prompts=[p["label"]], votes=int(cp["vote_count"]))
                        else:
                            if p["label"] not in pick_candidates[c]["prompts"]:
                                pick_candidates[c]["prompts"].append(p["label"])
                            pick_candidates[c]["votes"] += int(cp["vote_count"])
                    done_cnt[0] += 1
                    _set_stage(
                        1,
                        "running",
                        f"已完成 {done_cnt[0]}/{len(selected_prompts)} 条策略（最新：{p['label']}，候选 {len(pick_candidates)} 只）",
                    )

            if selected_prompts:
                with ThreadPoolExecutor(max_workers=max(1, min(len(selected_prompts), 3))) as ex:
                    list(ex.map(_exec_pick_prompt, selected_prompts))

        # 合并：本轮 AI 选股 + 近期「AI推荐记录」 + 「统一选股池」高分非拦截标的
        merged_map = dict(pick_candidates)
        pruned_map = selection_pool.get_pruned(db) or {}
        ai_rec_codes: set[str] = set()
        ai_rec_rows = []
        if not custom_codes:
            try:
                ai_rec_rows = [
                    pk for pk in (db.list_prompt_stock_picks(limit=40) or [])
                    if str(pk.get("code") or "").strip() and str(pk.get("code") or "").strip() not in pruned_map
                ]
            except Exception:
                ai_rec_rows = []
        for pk in ai_rec_rows:
            c = str(pk.get("code") or "").strip()
            ai_rec_codes.add(c)
            p_lbl = str(pk.get("prompt_label") or "AI推荐记录").strip()
            if c not in merged_map:
                merged_map[c] = dict(
                    code=c,
                    name=str(pk.get("name") or c),
                    reason=str(pk.get("basis") or "近期 AI 推荐记录")[:100],
                    prompts=["AI推荐记录", p_lbl] if p_lbl != "AI推荐记录" else ["AI推荐记录"],
                    votes=1,
                    score=60.0,
                )
            else:
                if "AI推荐记录" not in merged_map[c]["prompts"]:
                    merged_map[c]["prompts"].append("AI推荐记录")
                if p_lbl and p_lbl not in merged_map[c]["prompts"]:
                    merged_map[c]["prompts"].append(p_lbl)
                merged_map[c]["votes"] = int(merged_map[c].get("votes", 0)) + 1

        pool_rows = [] if custom_codes else [
            r for r in ((db.read_state(selection_pool.LATEST) or {}).get("rows") or [])
            if str(r.get("code") or "").strip() and not r.get("blocked") and str(r.get("code") or "").strip() not in pruned_map
        ]
        source_tags: list[str] = []
        if custom_codes:
            source_tags.append(custom_source_label)
        elif pick_candidates:
            source_tags.append("AI选股")
        if ai_rec_codes:
            source_tags.append("AI推荐记录")
        if pool_rows:
            source_tags.append("统一选股池")
        for r in pool_rows:
            c = str(r.get("code") or "").strip()
            if c not in merged_map:
                merged_map[c] = dict(code=c, name=str(r.get("name") or c), reason=str(r.get("reason") or "选股池高分"), prompts=["统一选股池"], votes=0, score=float(r.get("score") or 0))
            else:
                if "统一选股池" not in merged_map[c]["prompts"]:
                    merged_map[c]["prompts"].append("统一选股池")
                merged_map[c]["score"] = float(r.get("score") or 0)

        # 主线题材龙头上浮优先级（仅标注已有候选，冷启动时优先补入）
        theme_leaders = list(theme_sig.get("leaders") or [])
        for tl in theme_leaders:
            tc = str(tl.get("code") or "").strip()
            if tc and tc in merged_map:
                if "主线题材" not in merged_map[tc]["prompts"]:
                    merged_map[tc]["prompts"].append("主线题材")
                merged_map[tc]["votes"] = int(merged_map[tc].get("votes", 0)) + 1

        # 冷启动兜底（0 Token）：选股池与推荐记录均为空时优先补入活跃主线龙头，再补自选/核心 ETF
        if not merged_map:
            added_theme = False
            added_watch = False
            added_etf = False
            for tl in theme_leaders:
                tc = str(tl.get("code") or "").strip()
                if not tc or tc in merged_map:
                    continue
                merged_map[tc] = dict(
                    code=tc,
                    name=str(tl.get("name") or tc),
                    reason=f"活跃趋势主线「{tl.get('theme', '')}」核心龙头",
                    prompts=["主线题材"],
                    votes=1,
                    score=65.0,
                )
                added_theme = True
            if added_theme:
                source_tags.append("主线题材龙头")
            try:
                for w in (db.list_watchlist() or []):
                    wc = str(w.get("code") or "").strip()
                    if not wc or wc in merged_map:
                        continue
                    merged_map[wc] = dict(
                        code=wc,
                        name=str(w.get("name") or wc),
                        reason=str(w.get("note") or "自选/观察池冷启动扫描"),
                        prompts=["自选/观察池极速扫描"],
                        votes=0,
                        score=50.0,
                    )
                    added_watch = True
            except Exception:
                pass
            if len(merged_map) < max_stock_analyze * 2:
                for ec, en in prompt_runner.DEFAULT_ETF_UNIVERSE:
                    if ec in merged_map:
                        continue
                    merged_map[ec] = dict(
                        code=ec,
                        name=en,
                        reason="核心宽基/行业 ETF 冷启动扫描",
                        prompts=["核心ETF极速扫描"],
                        votes=0,
                        score=40.0,
                    )
                    added_etf = True
                    if len(merged_map) >= max(max_stock_analyze * 2, 8):
                        break
            if added_watch and added_etf:
                source_tags.append("自选与核心ETF池")
            elif added_watch:
                source_tags.append("自选/观察池")
            elif added_etf:
                source_tags.append("核心ETF池")
        source_tag = " + ".join(source_tags) if source_tags else "暂无候选"

        ranked_cands = sorted(merged_map.values(), key=lambda x: (-len(x["prompts"]), -int(x.get("votes", 0)), -float(x.get("score", 0))))
        # 快速初筛去芜（预算 / 明显禁追）
        real_cash = float((db.get_real_account() or {}).get("cash") or 0.0)
        paper_cash = float((db.get_account() or {}).get("cash") or 0.0)
        budget_cap = max(real_cash, paper_cash)
        stage2_discarded: list[dict[str, Any]] = []
        stage2_kept: list[dict[str, Any]] = []
        for cand in ranked_cands:
            if len(stage2_kept) >= max_stock_analyze:
                break
            try:
                ana = ctx.analyze_symbol(cand["code"], period="1d", force_refresh=False)
                dec = ana.get("decision") or {}
                last_p = float(dec.get("last_price") or 0.0)
                if str(dec.get("action") or "").upper() in ("FORBID", "SELL") or dec.get("hard_veto"):
                    stage2_discarded.append(dict(code=cand["code"], name=str(ana.get("name") or cand["name"]), reason=str(dec.get("headline") or dec.get("badge") or "风控红灯禁追")[:80]))
                    continue
                if budget_cap > 0 and last_p * 100 > budget_cap:
                    stage2_discarded.append(dict(code=cand["code"], name=str(ana.get("name") or cand["name"]), reason=f"1手约 ¥{last_p*100:.0f} 超出可用资金"))
                    continue
                cand["name"] = str(ana.get("name") or cand["name"])
                cand["price"] = last_p
                stage2_kept.append(cand)
            except Exception as exc:
                stage2_discarded.append(dict(code=cand["code"], name=cand["name"], reason=f"取数失败：{str(exc)[:40]}"))

        if stage2_discarded:
            selection_pool.mark_pruned(db, stage2_discarded)

        stage2_summary = (
            f"极速量化初筛（0 Token · 未调 AI 提示词）· 来源：{source_tag} · 初筛淘汰 {len(stage2_discarded)} 只，输送 {len(stage2_kept)} 只精华"
            if scan_mode == "fast_scan"
            else f"执行 {len(selected_prompts)} 策略（按时段跳过 {len(skipped_prompts)} 条）· 来源：{source_tag} · 初筛淘汰 {len(stage2_discarded)} 只，输送 {len(stage2_kept)} 只精华"
        )
        _set_stage(
            1,
            "done",
            stage2_summary,
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dict(
                executed_prompts=stage2_prompt_logs,
                skipped_prompts=skipped_prompts[:20],
                kept_candidates=stage2_kept,
                discarded=stage2_discarded,
                ai_picked_count=len(pick_candidates),
                ai_record_count=len(ai_rec_codes),
                pool_count=len(pool_rows),
                source_tag=source_tag,
            ),
        )
        if _is_cancelled(db, pid):
            return

        # ==================== Stage 3: 个股深度分析（留精去芜） ====================
        _set_stage(2, "running", f"正在对 {len(stage2_kept)} 只精华标的执行 K 线与 AI 个股深度复核…", started_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        kept_final: list[dict[str, Any]] = []
        discarded_final: list[dict[str, Any]] = []
        for cand in stage2_kept:
            if _is_cancelled(db, pid):
                return
            code = cand["code"]
            try:
                ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
                intel = {}
                if scan_mode != "fast_scan":
                    try:
                        intel = fetch_enriched_stock_intel(db, code, cand["name"])
                    except Exception:
                        intel = {}
                audit_line = ""
                ba = None
                try:
                    from . import buyer_intel
                    ba = buyer_intel.fetch_stock_buyer_audit(db, code, force_refresh=False)
                    if ba.get("ok"):
                        rf = "；".join(ba.get("red_flags") or []) or "无"
                        yf = "；".join(ba.get("yellow_flags") or []) or "无"
                        audit_line = f"\n买方F10排雷：{ba.get('verdict_label')}（拐点：{ba.get('inflection_label')}）｜红灯：{rf}｜黄灯：{yf}"
                        val = ba.get("valuation") or {}
                        if val.get("ok"):
                            audit_line += f"\n买方估值锚（{val.get('framework_label', '')}）：{val.get('valuation_label', '')}｜{val.get('plain_note', '')}"
                except Exception:
                    audit_line = ""
                dec = ana.get("decision") or {}
                ks = ana.get("kline_studio") or {}
                cs = ks.get("current_state") or {}
                con = ks.get("consensus") or {}
                s_dossier = (
                    f"{stage1_bridge}\n"
                    f"【承接第2步·入选来源】{'、'.join(cand['prompts'])}；{cand.get('reason','')}\n"
                    f"标的：{ana.get('name') or cand['name']}（{code}）现价 ¥{dec.get('last_price')}，涨跌 {dec.get('last_pct')}%\n"
                    f"系统信号：{dec.get('badge')}（{dec.get('headline')}）\n"
                    f"K线状态：{cs.get('label', '--')} — {cs.get('reason', '')}\n"
                    f"8指标共振：{con.get('verdict', '--')}（多{con.get('bull',0)}/中{con.get('neutral',0)}/空{con.get('bear',0)}）\n"
                    f"硬雷命中：{','.join(intel.get('hard_risk_hits') or []) or '无'}{audit_line}"
                )
                if scan_mode == "fast_scan":
                    s3_md = ""
                    is_keep, reason_s = _is_stock_keep(ana, "", buyer_audit=ba)
                    if is_keep:
                        reason_s = f"技术+买方排雷+估值锚通过（{((ba or {}).get('valuation') or {}).get('valuation_label') or '已核'}）"
                    s3_ok = False
                else:
                    s3_res = llm.ai_analyze_module(ctx, "chart", s_dossier)
                    s3_md = str(s3_res.get("content") or "") if s3_res.get("ok") else ""
                    s3_ok = bool(s3_res.get("ok"))
                    is_keep, reason_s = _is_stock_keep(ana, s3_md, buyer_audit=ba)
                if s3_ok:
                    try:
                        db.save_prompt_analysis_record(dict(
                            job_id=f"{pid}_s3_{code}",
                            prompt_key="pipeline_stage3",
                            prompt_label="流水线·个股深度复核",
                            prompt_category="缠论与形态",
                            scope="single_stock",
                            target_code=code,
                            target_name=str(ana.get("name") or cand["name"]),
                            analyzed_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
                            model_summary=str(s3_res.get("model_alias") or s3_res.get("model") or ""),
                            consensus_label="精华保留" if is_keep else "已丢弃",
                            consensus_summary=reason_s,
                            stance=prompt_runner._detect_stance(s3_md),
                            data_summary=f"承接第2步：{'/'.join(cand['prompts'][:2])}",
                            report_markdown=s3_md,
                            model_results=[],
                            cross_validation={},
                        ))
                    except Exception:
                        pass
                rec_item = dict(
                    code=code,
                    name=str(ana.get("name") or cand["name"]),
                    price=float(dec.get("last_price") or 0.0),
                    verdict="keep" if is_keep else "discard",
                    reason=reason_s,
                    stance=prompt_runner._detect_stance(s3_md) if s3_md else ("偏多" if is_keep else "偏空/回避"),
                    report_markdown=s3_md,
                    prompts=cand["prompts"],
                )
                if is_keep:
                    kept_final.append(rec_item)
                else:
                    discarded_final.append(rec_item)
            except Exception as exc:
                discarded_final.append(dict(code=code, name=cand["name"], verdict="discard", reason=f"分析异常：{str(exc)[:60]}", stance="失败", report_markdown="", prompts=cand["prompts"]))

        if discarded_final:
            selection_pool.mark_pruned(db, [dict(code=x["code"], name=x["name"], reason=x["reason"]) for x in discarded_final])

        _set_stage(
            2,
            "done",
            f"深度分析 {len(stage2_kept)} 只 · ✅ 留精 {len(kept_final)} 只 · 🗑 丢弃 {len(discarded_final)} 只",
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dict(kept=kept_final, discarded=discarded_final),
        )
        if _is_cancelled(db, pid):
            return

        # ==================== Stage 4: 自动加入交易计划 & 持仓买卖扫描 ====================
        _set_stage(3, "running", "正在实时扫描持仓买卖信号并生成计划/模拟条件单…", started_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        holdings_scan = _scan_holdings_buy_sell(ctx)
        kept_codes = [x["code"] for x in kept_final]
        if kept_codes or add_paper:
            dispatch_res = pool_dispatch.review_and_dispatch(
                ctx,
                max_count=max_dispatch,
                codes=kept_codes if kept_codes else None,
                add_paper=add_paper,
                add_real_plan=add_real_plan and bool(kept_codes),
                prune_unsuitable=True,
            )
        else:
            dispatch_res = dict(ok=True, added_plans=[], added_paper_orders=[], added_paper_sells=[], skipped=[], pruned_count=0, summary="无精华标的进入交易计划")
        added_watch: list[dict[str, Any]] = []
        if kept_final:
            try:
                from . import auto_watch
                added_watch = auto_watch.sync_pipeline_picks(db, kept_final, db.get_risk_config())
            except Exception:
                added_watch = []
        dispatch_res = dict(dispatch_res, holdings_scan=holdings_scan, added_watchlist=added_watch)
        total_pruned = len(stage2_discarded) + len(discarded_final) + int(dispatch_res.get("pruned_count") or 0)
        final_sum = (
            f"实盘计划 +{len(dispatch_res.get('added_plans') or [])} · "
            f"模拟买单 +{len(dispatch_res.get('added_paper_orders') or [])} · "
            f"模拟卖单 +{len(dispatch_res.get('added_paper_sells') or [])} · "
            f"持仓卖警 {len(holdings_scan.get('sell_alerts') or [])} · "
            f"丢弃 {total_pruned} 只"
        )
        if added_watch:
            final_sum += f" · 自选 +{len(added_watch)}"
        _set_stage(
            3,
            "done",
            final_sum,
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dispatch_res,
        )
        job.update(
            status="ok",
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            summary=final_sum,
            total_pruned=total_pruned,
        )
        _save(db, job)
    except Exception as exc:
        msg = f"流水线异常：{str(exc)[:160]}"
        for s in job["stages"]:
            if s["status"] == "running":
                s["status"] = "failed"
                s["summary"] = msg
        job.update(status="failed", summary=msg, finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        _save(db, job)
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_RUN_IDS.discard(pid)


def get_schedule_config(db) -> dict[str, Any]:
    saved = db.read_state(PIPELINE_SCHED_KEY) or {}
    cfg = dict(DEFAULT_SCHEDULE_CFG)
    if isinstance(saved, dict):
        for k in DEFAULT_SCHEDULE_CFG:
            if k in saved and saved[k] is not None:
                cfg[k] = saved[k]
    mode_lbl = "极速买卖扫描" if cfg["scan_mode"] == "fast_scan" else "完整 AI 四步"
    scope_lbl = "交易日盘中" if cfg["trading_hours_only"] else "全天候"
    if cfg["enabled"]:
        cfg["status_label"] = f"已开启 · {scope_lbl}每 {int(cfg['interval_minutes'])} 分钟{mode_lbl}"
    else:
        cfg["status_label"] = "未开启（点击开启后自动定时扫描买卖）"
    return cfg


def save_schedule_config(db, updates: dict[str, Any]) -> dict[str, Any]:
    cur = get_schedule_config(db)
    b = updates if isinstance(updates, dict) else {}
    if "enabled" in b:
        cur["enabled"] = bool(b["enabled"])
    if "interval_minutes" in b:
        cur["interval_minutes"] = max(5, min(240, int(b["interval_minutes"] or 30)))
    if "scan_mode" in b:
        cur["scan_mode"] = "full_ai" if str(b["scan_mode"]) == "full_ai" else "fast_scan"
    if "mode" in b:
        cur["mode"] = "all" if str(b["mode"]) == "all" else "smart_time"
    for bk in ("pre_open_run", "post_close_run", "trading_hours_only", "add_real_plan", "add_paper"):
        if bk in b:
            cur[bk] = bool(b[bk])
    if "max_pick_prompts" in b:
        cur["max_pick_prompts"] = max(0, min(8, int(b["max_pick_prompts"] or 0)))
    if "max_stock_analyze" in b:
        cur["max_stock_analyze"] = max(1, min(8, int(b["max_stock_analyze"] or 4)))
    persist = {k: cur[k] for k in DEFAULT_SCHEDULE_CFG}
    db.save_state(PIPELINE_SCHED_KEY, persist)
    return get_schedule_config(db)


def maybe_run_scheduled(ctx, *, now: Any = None) -> dict[str, Any] | None:
    if not _SCHED_LOCK.acquire(blocking=False):
        return None
    try:
        db = ctx.db
        if db.get_risk_config().get("emergency_stop"):
            return None
        with _ACTIVE_LOCK:
            if _ACTIVE_RUN_IDS:
                return None
        cfg = get_schedule_config(db)
        if not cfg.get("enabled"):
            return None
        cur_now = now or cal.now_cn()
        day_s = str(cur_now.date())
        hm = cur_now.strftime("%H:%M")
        is_td = cal.is_trading_day(cur_now.date())
        trigger_label = ""
        if is_td and cfg.get("pre_open_run") and "09:15" <= hm <= "09:24" and cfg.get("last_pre_day") != day_s:
            cfg["last_pre_day"] = day_s
            trigger_label = "定时·盘前扫描"
        elif is_td and cfg.get("post_close_run") and "15:15" <= hm <= "15:35" and cfg.get("last_post_day") != day_s:
            cfg["last_post_day"] = day_s
            trigger_label = "定时·盘后复盘"
        else:
            in_intraday = (not cfg.get("trading_hours_only")) or (
                is_td and ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00")
            )
            if in_intraday:
                now_ts = time.time()
                interval_sec = max(5, int(cfg.get("interval_minutes") or 30)) * 60
                if (now_ts - float(cfg.get("last_intraday_ts") or 0.0)) >= interval_sec:
                    cfg["last_intraday_ts"] = now_ts
                    trigger_label = f"定时·每{int(cfg['interval_minutes'])}分扫描"
        if not trigger_label:
            return None
        db.save_state(PIPELINE_SCHED_KEY, {k: cfg[k] for k in DEFAULT_SCHEDULE_CFG})
        return start_pipeline(
            ctx,
            dict(
                scan_mode=cfg["scan_mode"],
                mode=cfg["mode"],
                max_pick_prompts=cfg["max_pick_prompts"],
                max_stock_analyze=cfg["max_stock_analyze"],
                add_real_plan=cfg["add_real_plan"],
                add_paper=cfg["add_paper"],
                trigger="scheduled",
                trigger_label=trigger_label,
            ),
        )
    finally:
        _SCHED_LOCK.release()


def start_pipeline(ctx, body: dict[str, Any] | None = None) -> dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    if ctx.db.get_risk_config().get("emergency_stop"):
        raise ValueError("急停已开启，暂停执行全流程自动投研")
    mode = "all" if str(b.get("mode") or "") == "all" else "smart_time"
    scan_mode = "fast_scan" if str(b.get("scan_mode") or "") == "fast_scan" else "full_ai"
    trigger = "scheduled" if str(b.get("trigger") or "") == "scheduled" else "manual"
    trigger_label = str(b.get("trigger_label") or ("定时自动" if trigger == "scheduled" else "手动执行"))
    max_pick_prompts = int(b.get("max_pick_prompts") if b.get("max_pick_prompts") is not None else (0 if mode == "all" else 3))
    max_stock_analyze = max(1, min(8, int(b.get("max_stock_analyze") or 4)))
    max_dispatch = max(1, min(6, int(b.get("max_dispatch") or 3)))
    add_real_plan = bool(b.get("add_real_plan", True))
    add_paper = bool(b.get("add_paper", True))
    raw_custom = b.get("custom_codes") or []
    custom_codes: list[str] = []
    if isinstance(raw_custom, list):
        seen_cc: set[str] = set()
        for item in raw_custom:
            cc = str(item or "").strip()
            if re.fullmatch(r"\d{6}", cc) and cc not in seen_cc:
                seen_cc.add(cc)
                custom_codes.append(cc)
            if len(custom_codes) >= 12:
                break
    custom_source_label = str(b.get("custom_source_label") or ("策略选股导入" if custom_codes else "")).strip()[:40]
    if custom_codes:
        trigger_label = custom_source_label or "策略选股导入"
        max_stock_analyze = min(8, max(max_stock_analyze, len(custom_codes)))
        max_dispatch = min(6, max(max_dispatch, min(len(custom_codes), 6)))
    now = cal.now_cn()
    ms = lib.current_market_slot(now)
    mode_desc = (
        f"指定候选 {len(custom_codes)} 只 · {custom_source_label}"
        if custom_codes
        else ("极速买卖扫描" if scan_mode == "fast_scan" else ("全量AI策略" if mode == "all" else "按时段智能 · " + ms["label"]))
    )
    job = dict(
        id=uuid4().hex,
        status="running",
        mode=mode,
        scan_mode=scan_mode,
        trigger=trigger,
        trigger_label=trigger_label,
        custom_codes=custom_codes,
        custom_source_label=custom_source_label,
        market_slot=ms,
        started_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        finished_at="",
        summary=f"启动{trigger_label}（{mode_desc}）…",
        total_pruned=0,
        cancelled=False,
        stages=[
            dict(id="market", step=1, title="行情分析", status="pending", summary="待执行：大盘定调与宏观闸门", data=None),
            dict(id="select", step=2, title="策略选股", status="pending", summary="待执行：承接行情结论并初筛", data=None),
            dict(id="stock", step=3, title="个股分析", status="pending", summary="待执行：K线/买方排雷/估值锚复核", data=None),
            dict(id="dispatch", step=4, title="交易计划 / 买卖扫描", status="pending", summary="待执行：持仓买卖扫描与条件单", data=None),
        ],
    )
    _save(ctx.db, job)
    opts = dict(
        mode=mode,
        scan_mode=scan_mode,
        max_pick_prompts=max_pick_prompts,
        max_stock_analyze=max_stock_analyze,
        max_dispatch=max_dispatch,
        add_real_plan=add_real_plan,
        add_paper=add_paper,
        custom_codes=custom_codes,
        custom_source_label=custom_source_label,
    )
    threading.Thread(target=_run_pipeline_worker, args=(ctx, job, opts), daemon=True, name="ResearchPipeline").start()
    return job
