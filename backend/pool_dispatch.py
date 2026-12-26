# -*- coding: utf-8 -*-
from __future__ import annotations

"""统一选股池策略复核与自动派发引擎（v4.3.0）。

闭环链路：
  AI 选股推荐记录 + 统一选股池候选 → 策略逐只复核（行情有效性 + 红绿灯 + 止损 + 资金门槛）
  → 自动写入「模拟盘条件单」（broker_mode='paper'）和「实盘交易计划」（人工核对参考草稿）。
严格安全护栏：
  - 绝不向券商发送任何实盘委托；
  - 急停开启时立即拒绝派发；
  - 严禁追高（FORBID/SELL/hard_veto 一律剔除）；
  - 同日同标的去重，不重复生成计划或重复挂模拟条件单。
"""

from typing import Any

from . import calendar_cn as cal, selection_pool
from .config import calc_min_lot_cost
from .strategy import generate_operation_plan

LAST_DISPATCH = "selection:last_dispatch"
POOL_LATEST = "selection:latest"


def get_last_dispatch(db) -> dict[str, Any]:
    data = db.read_state(LAST_DISPATCH)
    return data if isinstance(data, dict) else {}


def _gather_candidates(db, restrict_codes: set[str] | None = None) -> list[dict[str, Any]]:
    """汇聚统一选股池快照与最近 AI 选股推荐记录，按代码去重并标注来源。"""
    merged: dict[str, dict[str, Any]] = {}

    pool_rows = (db.read_state(POOL_LATEST) or {}).get("rows") or []
    for r in pool_rows:
        code = str(r.get("code") or "").strip()
        if not code or (restrict_codes and code not in restrict_codes):
            continue
        merged[code] = {
            "code": code,
            "name": str(r.get("name") or code),
            "etf": bool(r.get("etf")),
            "score": float(r.get("score") or 0.0),
            "pool_blocked": bool(r.get("blocked")),
            "pool_action": str(r.get("action") or ""),
            "pool_price": float(r.get("price") or 0.0),
            "sources": ["统一选股池"],
            "ai_count": 0,
            "ai_labels": [],
        }

    try:
        ai_picks = db.list_prompt_stock_picks(limit=60)
    except Exception:
        ai_picks = []
    for p in ai_picks:
        code = str(p.get("code") or "").strip()
        if not code or (restrict_codes and code not in restrict_codes):
            continue
        lbl = str(p.get("prompt_label") or "AI 选股").strip()
        if code not in merged:
            merged[code] = {
                "code": code,
                "name": str(p.get("name") or code),
                "etf": code.startswith(("5", "159", "51", "56", "58")),
                "score": 68.0,
                "pool_blocked": False,
                "pool_action": "",
                "pool_price": float(p.get("rec_price") or 0.0),
                "sources": [],
                "ai_count": 0,
                "ai_labels": [],
            }
        it = merged[code]
        it["ai_count"] += 1
        if lbl not in it["ai_labels"]:
            it["ai_labels"].append(lbl)
        if "AI选股" not in it["sources"]:
            it["sources"].append("AI选股")

    items = list(merged.values())
    # 优先级：未在池内被拦截 > 有 AI 推荐（多次推荐靠前）> 规则分高
    items.sort(key=lambda x: (bool(x["pool_blocked"]), -int(x["ai_count"]), -float(x["score"]), x["code"]))
    return items


def review_and_dispatch(
    ctx,
    *,
    max_count: int = 3,
    codes: list[str] | None = None,
    add_paper: bool = True,
    add_real_plan: bool = True,
    prune_unsuitable: bool = True,
) -> dict[str, Any]:
    db = ctx.db
    now = cal.now_cn()
    at_str = now.strftime("%Y-%m-%d %H:%M:%S")
    plan_date = str(now.date())
    risk_cfg = db.get_risk_config()

    if risk_cfg.get("emergency_stop"):
        return {"ok": False, "error": "急停已开启，暂停复核并自动加入模拟盘与交易计划"}

    limit_n = max(1, min(8, int(max_count or 3)))
    restrict = {str(c).strip() for c in (codes or []) if str(c).strip()} or None
    candidates = _gather_candidates(db, restrict)
    if not candidates:
        res = {
            "ok": True,
            "at": at_str,
            "converged_count": 0,
            "reviewed_count": 0,
            "added_plans": [],
            "added_paper_orders": [],
            "existing_plans": [],
            "existing_paper_orders": [],
            "skipped": [],
            "summary": "当前选股池与 AI 推荐记录均暂无候选标的",
        }
        db.save_state(LAST_DISPATCH, res)
        return res

    real_acc = db.get_real_account() or {}
    real_cash = float(real_acc.get("cash") or 0.0)
    real_budget = real_cash if real_cash > 0 else float(risk_cfg.get("usable_budget") or 0.0)
    paper_acc = db.get_account() or {}
    paper_cash = float(paper_acc.get("cash") or 0.0)
    paper_single_pct = float(risk_cfg.get("single_max_pct") or 20.0)

    active_plans_codes = {
        str(p.get("code") or "")
        for p in db.list_operation_plans(status="active", limit=200)
        if str(p.get("plan_date") or "") == plan_date
    }
    active_paper_buy_codes = set()
    try:
        for od in db.list_condition_orders(broker_mode="paper"):
            if str(od.get("status") or "") == "active" and str(od.get("side") or "").upper() == "BUY":
                active_paper_buy_codes.add(str(od.get("code") or ""))
    except Exception:
        pass

    added_plans: list[dict[str, Any]] = []
    added_paper: list[dict[str, Any]] = []
    added_paper_sells: list[dict[str, Any]] = []
    existing_plans: list[dict[str, Any]] = []
    existing_paper: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    portfolio_blocked: list[dict[str, Any]] = []
    reviewed = 0
    approved = 0

    from . import buyer_intel

    try:
        paper_health = buyer_intel.build_portfolio_health(ctx, book="paper")
    except Exception:
        paper_health = {}
    try:
        real_health = buyer_intel.build_portfolio_health(ctx, book="real")
    except Exception:
        real_health = {}

    def _portfolio_allows_buy(health: dict[str, Any], bcode: str, bname: str, is_etf_flag: bool) -> tuple[bool, str]:
        if not health or not health.get("ok"):
            return True, ""
        hm = health.get("metrics") or {}
        if int(hm.get("holding_count") or 0) < 1:
            return True, ""
        pos_pct = float(hm.get("position_pct") or 0.0)
        if pos_pct >= 85.0:
            return False, f"组合仓位已达 {pos_pct:.1f}%（≥85%），先减仓再买新票"
        cand_bucket = buyer_intel._guess_theme_bucket(bcode, bname, is_etf_flag)
        if (
            int(hm.get("holding_count") or 0) >= 2
            and str(hm.get("top_bucket") or "") == cand_bucket
            and float(hm.get("top_bucket_pct") or 0.0) >= 60.0
        ):
            return False, f"组合防扎堆：「{cand_bucket}」已占持仓 {float(hm.get('top_bucket_pct') or 0):.1f}%，禁止继续加码同方向"
        return True, ""

    active_paper_sell_codes = set()
    try:
        for od in db.list_condition_orders(broker_mode="paper"):
            if str(od.get("status") or "") == "active" and str(od.get("side") or "").upper() == "SELL":
                active_paper_sell_codes.add(str(od.get("code") or ""))
    except Exception:
        pass

    default_sl_pct = float(risk_cfg.get("default_stop_loss_pct") or 3.0) / 100.0

    # 自动巡检模拟盘现有持仓：触发止损/卖点或缺失止损线时自动挂卖出/止损保护单
    if add_paper:
        try:
            for pos in db.list_positions() or []:
                pcode = str(pos.get("code") or "").strip()
                qty_held = max(0, int(pos.get("qty") or 0) - int(pos.get("locked_qty") or 0))
                if not pcode or qty_held < 100 or pcode in active_paper_sell_codes:
                    continue
                is_pos_etf = bool(pos.get("is_etf"))
                prec_p = 3 if is_pos_etf else 2
                try:
                    pana = ctx.analyze_symbol(pcode, period="1d", force_refresh=False)
                except Exception:
                    pana = {}
                pdec = (pana or {}).get("decision") or {}
                pprice = float(pdec.get("last_price") or 0.0)
                pstop = float(pos.get("stop_loss") or 0.0)
                pcost = float(pos.get("avg_cost") or 0.0)
                paction = str(pdec.get("action") or "").upper()
                should_sell = (paction == "SELL") or (pstop > 0 and pprice > 0 and pprice <= pstop)
                if should_sell and pprice > 0:
                    sell_qty = (qty_held // 100) * 100
                    trig = round(pstop if (pstop > 0 and pprice <= pstop) else pprice, prec_p)
                    reason_s = "触及止损线" if (pstop > 0 and pprice <= pstop) else "日线触发卖出信号"
                    oid = db.add_condition_order({
                        "code": pcode,
                        "name": str(pos.get("name") or pcode),
                        "is_etf": is_pos_etf,
                        "order_type": "STOP_LOSS" if pstop > 0 and pprice <= pstop else "TAKE_PROFIT",
                        "side": "SELL",
                        "trigger_price": trig,
                        "qty": sell_qty,
                        "stop_loss": pstop,
                        "status": "active",
                        "broker_mode": "paper",
                        "source": "pool_dispatch",
                        "note": f"持仓复核自动挂卖（{reason_s}）",
                    })
                    active_paper_sell_codes.add(pcode)
                    added_paper_sells.append({
                        "id": oid,
                        "code": pcode,
                        "name": str(pos.get("name") or pcode),
                        "trigger_price": trig,
                        "qty": sell_qty,
                        "reason": reason_s,
                    })
                elif pstop <= 0 and (pcost > 0 or pprice > 0):
                    sell_qty = (qty_held // 100) * 100
                    base_sl = pcost if pcost > 0 else pprice
                    def_sl = round(base_sl * (1.0 - default_sl_pct), prec_p)
                    oid = db.add_condition_order({
                        "code": pcode,
                        "name": str(pos.get("name") or pcode),
                        "is_etf": is_pos_etf,
                        "order_type": "STOP_LOSS",
                        "side": "SELL",
                        "trigger_price": def_sl,
                        "qty": sell_qty,
                        "stop_loss": def_sl,
                        "status": "active",
                        "broker_mode": "paper",
                        "source": "pool_dispatch",
                        "note": "组合风控自动补齐止损保护单",
                    })
                    active_paper_sell_codes.add(pcode)
                    added_paper_sells.append({
                        "id": oid,
                        "code": pcode,
                        "name": str(pos.get("name") or pcode),
                        "trigger_price": def_sl,
                        "qty": sell_qty,
                        "reason": "缺失止损自动补齐保护",
                    })
        except Exception:
            pass

    scan_limit = max(limit_n * 4, 12)
    for cand in candidates[:scan_limit]:
        if approved >= limit_n:
            break
        code = cand["code"]
        name = cand["name"]
        reviewed += 1

        if cand["pool_blocked"]:
            skipped.append({"code": code, "name": name, "reason": "统一选股池风控拦截"})
            continue

        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
        except Exception as exc:
            skipped.append({"code": code, "name": name, "reason": f"复核取数失败：{str(exc)[:60]}"})
            continue

        name = str(ana.get("name") or name)
        is_etf = bool(ana.get("is_etf", cand["etf"]))
        dec = ana.get("decision") or {}
        qf = ana.get("quote_freshness") or {}
        action = str(dec.get("action") or "WAIT").upper()
        last_price = float(dec.get("last_price") or 0.0)

        if last_price <= 0 or qf.get("state") in ("invalid", "missing"):
            skipped.append({"code": code, "name": name, "reason": "报价缺失或无效"})
            continue
        if action in ("FORBID", "SELL") or dec.get("hard_veto"):
            skipped.append({
                "code": code,
                "name": name,
                "reason": str(dec.get("headline") or dec.get("badge") or "触发风控红灯，禁止追高/买入")[:80],
            })
            continue

        # 买方 F10 / 事件硬排雷（高质押 / 大额解禁 / 业绩大幅下滑）
        if not is_etf:
            try:
                ba = buyer_intel.fetch_stock_buyer_audit(db, code, force_refresh=False)
                if ba.get("ok") and ba.get("grade") == "danger" and ba.get("red_flags"):
                    skipped.append({
                        "code": code,
                        "name": name,
                        "reason": f"买方排雷红灯：{str(ba['red_flags'][0])[:80]}",
                    })
                    continue
            except Exception:
                pass

        real_plan = generate_operation_plan(ana, usable_budget=real_budget, risk_cfg=risk_cfg)
        stop_loss = float(real_plan.get("stop_loss") or round(last_price * 0.96, 3 if is_etf else 2))
        buy_low = float(real_plan.get("buy_low") or round(last_price * 0.99, 3 if is_etf else 2))
        buy_high = float(real_plan.get("buy_high") or last_price)
        trigger_p = round(min(last_price, buy_high) if buy_high > 0 else last_price, 3 if is_etf else 2)
        min_lot = float(calc_min_lot_cost(trigger_p, is_etf, risk_cfg))

        # 计算模拟盘建议股数（单只上限 & 可用现金约束，100 股整数倍）
        paper_cap = min(paper_cash, paper_cash * max(5.0, min(100.0, paper_single_pct)) / 100.0)
        paper_qty = 0
        if trigger_p > 0 and paper_cap >= min_lot > 0:
            raw_lots = int(paper_cap // min_lot)
            paper_qty = max(0, raw_lots) * 100

        real_qty = int(real_plan.get("suggested_qty") or 0)
        real_ok = bool(add_real_plan and real_plan.get("allow_new_buy", True) and (real_qty >= 100 or (real_budget >= min_lot > 0)))
        paper_ok = bool(add_paper and paper_qty >= 100)

        # 组合层防扎堆与高仓位硬护栏（仅拦截新开仓，不把优质标的从选股池永久丢弃）
        port_reasons: list[str] = []
        if real_ok:
            r_allow, r_why = _portfolio_allows_buy(real_health, code, name, is_etf)
            if not r_allow:
                real_ok = False
                port_reasons.append(f"实盘:{r_why}")
        if paper_ok:
            p_allow, p_why = _portfolio_allows_buy(paper_health, code, name, is_etf)
            if not p_allow:
                paper_ok = False
                port_reasons.append(f"模拟:{p_why}")

        if not real_ok and not paper_ok:
            if port_reasons:
                portfolio_blocked.append({
                    "code": code,
                    "name": name,
                    "reason": "；".join(port_reasons),
                })
            else:
                skipped.append({
                    "code": code,
                    "name": name,
                    "reason": f"1手约 ¥{min_lot:.0f}，超出当前实盘/模拟盘单只可用额度",
                })
            continue

        src_parts = []
        if cand["ai_labels"]:
            src_parts.append("AI选股:" + "/".join(cand["ai_labels"][:2]))
        if "统一选股池" in cand["sources"]:
            src_parts.append(f"选股池分{cand['score']:.0f}")
        src_note = "、".join(src_parts) or "统一选股池"

        did_any = False

        if add_real_plan and real_ok:
            if code in active_plans_codes:
                existing_plans.append({"code": code, "name": name})
            else:
                real_plan_payload = dict(real_plan)
                real_plan_payload["plan_date"] = plan_date
                real_plan_payload["status"] = "active"
                real_plan_payload["note"] = f"统一选股池复核自动生成（{src_note}）"
                if real_plan_payload.get("suggested_qty", 0) < 100 and real_budget >= min_lot > 0:
                    real_plan_payload["suggested_qty"] = 100
                    real_plan_payload["allow_new_buy"] = True
                saved = db.save_operation_plan(real_plan_payload)
                active_plans_codes.add(code)
                added_plans.append({
                    "id": saved.get("id"),
                    "code": code,
                    "name": name,
                    "buy_low": buy_low,
                    "buy_high": buy_high,
                    "stop_loss": stop_loss,
                    "qty": saved.get("suggested_qty", 0),
                    "source": src_note,
                })
                did_any = True

        if add_paper and paper_ok:
            has_pos = bool(db.get_position(code))
            if has_pos or code in active_paper_buy_codes:
                existing_paper.append({"code": code, "name": name, "reason": "已有持仓" if has_pos else "已有挂单"})
            else:
                oid = db.add_condition_order({
                    "code": code,
                    "name": name,
                    "is_etf": is_etf,
                    "order_type": "BUY_LIMIT",
                    "side": "BUY",
                    "trigger_price": trigger_p,
                    "qty": paper_qty,
                    "stop_loss": stop_loss,
                    "status": "active",
                    "broker_mode": "paper",
                    "source": "pool_dispatch",
                    "note": f"统一选股池复核自动加入（{src_note}）",
                })
                active_paper_buy_codes.add(code)
                added_paper.append({
                    "id": oid,
                    "code": code,
                    "name": name,
                    "trigger_price": trigger_p,
                    "stop_loss": stop_loss,
                    "qty": paper_qty,
                    "source": src_note,
                })
                did_any = True

        if did_any or code in active_plans_codes or code in active_paper_buy_codes:
            approved += 1

    pruned_count = 0
    if prune_unsuitable and skipped:
        pruned_count = selection_pool.mark_pruned(db, skipped)

    summary = (
        f"汇聚 {len(candidates)} 只候选，复核 {reviewed} 只："
        f"新增实盘计划 {len(added_plans)} 条、模拟买单 {len(added_paper)} 笔、模拟卖单 {len(added_paper_sells)} 笔"
        + (f" · 组合拦截 {len(portfolio_blocked)} 只" if portfolio_blocked else "")
        + (f" · 已丢弃不适标的 {pruned_count} 只" if pruned_count else (f"（跳过 {len(skipped)} 只）" if skipped else ""))
    )
    result = {
        "ok": True,
        "at": at_str,
        "converged_count": len(candidates),
        "reviewed_count": reviewed,
        "added_plans": added_plans,
        "added_paper_orders": added_paper,
        "added_paper_sells": added_paper_sells,
        "existing_plans": existing_plans,
        "existing_paper_orders": existing_paper,
        "portfolio_blocked": portfolio_blocked,
        "skipped": skipped,
        "pruned_count": pruned_count,
        "summary": summary,
    }
    db.save_state(LAST_DISPATCH, result)
    return result
