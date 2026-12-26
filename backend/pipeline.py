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
KEEP_PIPELINES = 30


def _load(db) -> list[dict[str, Any]]:
    rows = (db.read_state(PIPELINE_JOBS) or {}).get("rows", [])
    return rows if isinstance(rows, list) else []


def _save(db, job: dict[str, Any]) -> None:
    with db.transaction(immediate=True):
        rows = _load(db)
        rows = [job] + [r for r in rows if r.get("id") != job.get("id")]
        db.save_state(PIPELINE_JOBS, dict(rows=rows[:KEEP_PIPELINES]))


def get_latest(db) -> dict[str, Any] | None:
    rows = _load(db)
    return rows[0] if rows else None


def list_history(db, limit: int = 30) -> list[dict[str, Any]]:
    return _load(db)[: max(1, min(100, int(limit or 30)))]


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
    originals = lib.originals()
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
    def _rank(p):
        st = str(p.get("style") or "")
        st_rank = prefer_styles.index(st) if st in prefer_styles else 99
        return (0 if p.get("is_custom") else 1, st_rank, 0 if p.get("key") in ("text_1", "text_2", "text_4", "text_9") else 1)
    selected.sort(key=_rank)
    if mode != "all" and max_pick_prompts and max_pick_prompts > 0:
        selected = selected[:max_pick_prompts]
    return selected, skipped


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
    max_pick_prompts = opts["max_pick_prompts"]
    max_stock_analyze = opts["max_stock_analyze"]
    max_dispatch = opts["max_dispatch"]
    add_real_plan = opts["add_real_plan"]
    add_paper = opts["add_paper"]

    def _set_stage(idx: int, status: str, summary: str, **extra):
        st = job["stages"][idx]
        st["status"] = status
        st["summary"] = summary
        for k, v in extra.items():
            st[k] = v
        _save(db, job)

    try:
        now = cal.now_cn()
        now_s = now.strftime("%Y-%m-%d %H:%M:%S")
        # ==================== Stage 1: 行情分析 ====================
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
        # 归档 Stage 1 至分析记录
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
        _set_stage(
            0,
            "done",
            f"{sig['regime_label']} · 建议仓位上限 ≤{sig['max_pos_pct']}% · 主线：{'、'.join(sig['focus_sectors'][:3]) or '待核'}",
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dict(sig, data_summary=data_summary, report_markdown=s1_md, prompt_title=s1_res.get("prompt_title", "")),
        )
        if _is_cancelled(db, pid):
            return

        # ==================== Stage 2: 策略选股 ====================
        _set_stage(1, "running", "正在承接 Stage 1 行情结论并按时段筛选策略…", started_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        selected_prompts, skipped_prompts = _select_stage2_prompts(db, mode, sig["prefer_styles"], max_pick_prompts, now)
        if not selected_prompts:
            _set_stage(1, "done", "当前时段无可执行选股策略", skipped_prompts=skipped_prompts, selected_prompts=[])
        stage1_bridge = (
            f"### 【承接第1步·行情分析结论】\n"
            f"- 当前环境：{sig['regime_label']}（建议总仓位上限 ≤{sig['max_pos_pct']}%）\n"
            f"- 优先关注资金主线：{'、'.join(sig['focus_sectors']) or '无明显集中'}\n"
            f"- 注意回避流出/退潮方向：{'、'.join(sig['avoid_sectors']) or '无'}\n"
            f"- 摘要：{sig['excerpt']}\n"
        )
        models = prompt_runner._list_target_models(db)
        pick_candidates: dict[str, dict[str, Any]] = {}
        stage2_prompt_logs: list[dict[str, Any]] = []

        def _exec_pick_prompt(p: dict[str, Any]) -> None:
            user_msg = f"{stage1_bridge}\n\n{dossier}\n\n---\n### 选股策略指令\n{p['guide']}"
            def _call_m(m):
                mid_arg = None if m["id"] == "__fallback__" else m["id"]
                try:
                    rep = llm.call_llm(db, "studio_cross", user_msg, model_id=mid_arg, system_override=prompt_runner._MARKET_PICK_SYS, max_tokens=6144, timeout_limit=90)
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
            stage2_prompt_logs.append(dict(key=p["key"], label=p["label"], time_slot_label=p.get("time_slot_label", ""), picks_count=len(xv["consensus_picks"]), ok_models=xv["ok_models"], total_models=xv["total_models"]))
            for cp in xv["consensus_picks"]:
                c = cp["code"]
                if c not in pick_candidates:
                    pick_candidates[c] = dict(code=c, name=cp["name"], reason=cp["reason"], prompts=[p["label"]], votes=int(cp["vote_count"]))
                else:
                    if p["label"] not in pick_candidates[c]["prompts"]:
                        pick_candidates[c]["prompts"].append(p["label"])
                    pick_candidates[c]["votes"] += int(cp["vote_count"])

        if selected_prompts:
            with ThreadPoolExecutor(max_workers=max(1, min(len(selected_prompts), 3))) as ex:
                list(ex.map(_exec_pick_prompt, selected_prompts))

        # 合并统一选股池已有高分非拦截标的作为候选补充（保证 Stage 3 有精华可审）
        merged_map = dict(pick_candidates)
        for r in (db.read_state(selection_pool.LATEST) or {}).get("rows") or []:
            c = str(r.get("code") or "").strip()
            if not c or r.get("blocked"):
                continue
            if c not in merged_map:
                merged_map[c] = dict(code=c, name=str(r.get("name") or c), reason=str(r.get("reason") or "选股池高分"), prompts=["统一选股池"], votes=0, score=float(r.get("score") or 0))
            else:
                merged_map[c]["score"] = float(r.get("score") or 0)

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

        _set_stage(
            1,
            "done",
            f"执行 {len(selected_prompts)} 策略（按时段跳过 {len(skipped_prompts)} 条）· 初筛淘汰 {len(stage2_discarded)} 只，输送 {len(stage2_kept)} 只精华",
            finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            data=dict(
                executed_prompts=stage2_prompt_logs,
                skipped_prompts=skipped_prompts[:20],
                kept_candidates=stage2_kept,
                discarded=stage2_discarded,
                ai_picked_count=len(pick_candidates),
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
                s3_res = llm.ai_analyze_module(ctx, "chart", s_dossier)
                s3_md = str(s3_res.get("content") or "") if s3_res.get("ok") else ""
                is_keep, reason_s = _is_stock_keep(ana, s3_md, buyer_audit=ba)
                if s3_res.get("ok"):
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

        # ==================== Stage 4: 自动加入交易计划 & 模拟盘买卖 ====================
        _set_stage(3, "running", "正在将精华标的自动写入实盘参考计划与模拟盘条件单…", started_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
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
        total_pruned = len(stage2_discarded) + len(discarded_final) + int(dispatch_res.get("pruned_count") or 0)
        final_sum = (
            f"实盘计划 +{len(dispatch_res.get('added_plans') or [])} · "
            f"模拟买单 +{len(dispatch_res.get('added_paper_orders') or [])} · "
            f"模拟卖单 +{len(dispatch_res.get('added_paper_sells') or [])} · "
            f"累计丢弃 {total_pruned} 只"
        )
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


def start_pipeline(ctx, body: dict[str, Any] | None = None) -> dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    if ctx.db.get_risk_config().get("emergency_stop"):
        raise ValueError("急停已开启，暂停执行全流程自动投研")
    mode = "all" if str(b.get("mode") or "") == "all" else "smart_time"
    max_pick_prompts = int(b.get("max_pick_prompts") or (0 if mode == "all" else 3))
    max_stock_analyze = max(1, min(8, int(b.get("max_stock_analyze") or 4)))
    max_dispatch = max(1, min(6, int(b.get("max_dispatch") or 3)))
    add_real_plan = bool(b.get("add_real_plan", True))
    add_paper = bool(b.get("add_paper", True))
    now = cal.now_cn()
    ms = lib.current_market_slot(now)
    job = dict(
        id=uuid4().hex,
        status="running",
        mode=mode,
        market_slot=ms,
        started_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        finished_at="",
        summary=f"启动全流程投研（{'全量策略' if mode=='all' else '按时段智能 · ' + ms['label']}）…",
        total_pruned=0,
        cancelled=False,
        stages=[
            dict(id="market", step=1, title="行情分析", status="pending", summary="待执行：大盘定调与资金主线", data=None),
            dict(id="select", step=2, title="策略选股", status="pending", summary="待执行：承接行情结论，按时段选策略并初筛", data=None),
            dict(id="stock", step=3, title="个股分析", status="pending", summary="待执行：K线与 AI 深度复核，留精去芜", data=None),
            dict(id="dispatch", step=4, title="交易计划 / 模拟买卖", status="pending", summary="待执行：自动加入计划与模拟盘条件单", data=None),
        ],
    )
    _save(ctx.db, job)
    opts = dict(
        mode=mode,
        max_pick_prompts=max_pick_prompts,
        max_stock_analyze=max_stock_analyze,
        max_dispatch=max_dispatch,
        add_real_plan=add_real_plan,
        add_paper=add_paper,
    )
    threading.Thread(target=_run_pipeline_worker, args=(ctx, job, opts), daemon=True, name="ResearchPipeline").start()
    return job
