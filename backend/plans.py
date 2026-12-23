"""人工计划的创建快照与实时复核。数量、费用统一由组合资金分配器产生。"""
from __future__ import annotations

import math
import time
from typing import Any

from . import market, profiles
from .recommender import build_daily_capital_plan, _check_hard_veto
from .strategy import evaluate_plan_live_status, generate_operation_plan


def budget_limit(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("预算必须为非负金额")
    try:
        amount = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("预算必须为非负金额") from None
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("预算必须为非负金额")
    return round(amount, 2)


def review_plan(ctx, code, regime, *, saved=None, quote=None, budget=None, analysis=None, profile="", style="etf_rotation", asset_type="all"):
    if saved:
        profile = saved.get("creation_snapshot", {}).get("profile", "")
    screen = {}
    if profile:
        asset_type = {"etf_rotation": "etf", "ashare_steady": "stock"}.get(style, asset_type)
        pool_key = f"{style}:{asset_type}:{profile}:v1"
        if saved:
            pool_key = saved["creation_snapshot"].get("pool_key", pool_key)
        cached = ctx.db.get_kline_cache("manual_screen:" + pool_key)
        if cached and 0 <= time.time() - cached[1] < 300:
            screen = cached[0]
    regime = profiles.limits(regime or {"max_pos_pct": 20}, profile)
    cfg = ctx.db.get_risk_config()
    cap = budget_limit(cfg.get("usable_budget", 0))
    if budget is not None:
        cap = min(cap, budget_limit(budget))
    today = market.now_cn().date().isoformat()
    if saved is not None:
        cap = min(cap, budget_limit(saved.get("budget_yuan") or 0))
        plan = dict(saved)
        qf = market.evaluate_quote_freshness(quote or {})
        price = float((quote or {}).get("price") or 0)
    else:
        analysis = analysis or ctx.analyze_symbol(code, period="1d", force_refresh=False)
        qf = market.evaluate_quote_freshness(analysis)
        price = float(analysis["decision"]["last_price"] or 0)
        if price <= 0 or not math.isfinite(price):
            raise ValueError("缺少有效价格")
        plan = generate_operation_plan({**analysis, "quote_freshness": qf}, cap, cfg)
        plan["plan_date"] = today

    reason = reason_code = ""
    allocation = {}
    member = next((it for it in screen.get("items", []) if it["code"] == code), None)
    if saved and (not saved.get("creation_snapshot") or saved.get("status") != "active"
                  or saved.get("plan_date") != today):
        reason_code, reason = "ARCHIVE", "历史计划仅供查阅，请重新生成"
    elif qf["state"] != "live" or not qf["tradable_for_signal"]:
        reason_code, reason = "QUOTE", qf["reason"] or "缺少有效盘中报价"
    elif cap <= 0:
        reason_code, reason = "BUDGET", "预算为零，已暂停新增仓位"
    elif saved and not saved.get("allow_new_buy"):
        reason_code, reason = "RECONFIRM", "原计划未获许可，请重新生成"
    elif code in screen.get("risk_flags", {}) or (member and member.get("action") != "BUY"):
        reason_code, reason = "POOL", "本轮筛选未通过信号或风险检查"
    elif saved and saved["creation_snapshot"].get("basket") and not member:
        reason_code, reason = "POOL_EXPIRED", "原筛选结果已失效，请刷新并重新核验"
    elif not (plan["buy_low"] <= price <= plan["buy_high"]):
        reason_code, reason = "PRICE", "现价不在计划区间"
    else:
        if analysis is None:
            try:
                analysis = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            except Exception:
                analysis = {}
        dec = analysis.get("decision") or {}
        if market.evaluate_quote_freshness(analysis)["state"] != "live":
            reason_code, reason = "SIGNAL_QUOTE", "策略行情无效，等待重新核验"
        elif (_check_hard_veto(analysis.get("name"), None, None)[0] or dec.get("action") != "BUY"
              or dec.get("hard_veto") or analysis.get("hard_veto")):
            reason_code, reason = "SIGNAL", "当前信号未满足买入条件"
        elif profile and not profiles.evaluate(analysis, profile)["passed"]:
            reason_code, reason = "PROFILE", profiles.evaluate(analysis, profile)["reason"]
        else:
            candidate = {**dec, "code": code, "name": plan["name"], "is_etf": plan["is_etf"],
                         "last_price": price, "market_time": qf["quote_time"],
                         "last_bar_date": qf["price_date"], "quote_freshness": qf}
            basket = [candidate]
            if member:
                cap = min(cap, screen["budget"])
                basket = [{**it, **candidate, "score": it.get("score", 0)} if it["code"] == code else it
                          for it in screen["items"]]
            if member:
                plan["name"] = member["name"]
            cp = build_daily_capital_plan(ctx, basket, regime, budget_cap=cap)
            allocation = next((b for b in cp["suggested_buys"] if b["code"] == code), {})
            if not allocation:
                reason_code = "CAPITAL"
                reason = ("可用现金为零" if not cp["real_cash"] else
                          cp["hold_cash_reason"] or "仓位、费用或持仓条件不满足")
    qty = allocation.get("suggested_qty", 0)
    allowed = qty > 0
    action = plan.get("daily_action")
    contract = {
        **allocation.get("decision_contract", {}),
        "allow_new_buy": allowed, "allowed_qty": qty,
        "allowed_direction": "BUY" if allowed else action if action in ("SELL", "FORBID") else "WAIT",
        "max_amount_yuan": allocation.get("est_cost", 0), "fee_yuan": allocation.get("buy_fee", 0),
        "price": price or None, "quote_time": qf["quote_time"], "quote_state": qf["state"],
        "pool_key": pool_key if profile else "", "basket": bool(member),
        "snapshot_id": screen.get("id") if member else None,
        "account_version": allocation.get("decision_contract", {}).get("account_version"),
        "profile": profile, "reason_code": reason_code, "blocked_reason": reason,
        "valid_until": market.quote_deadline(qf),
    }
    plan.update(allow_new_buy=allowed, suggested_qty=qty, buy_blocked_reason=reason,
                live_price=price or None, quote_freshness=qf, decision_contract=contract)
    plan["scenario_flat"] = (f"按现价 {price:g} 元复核，上限 {qty} 股，含费 {allocation['est_cost']:.2f} 元"
                             if allowed else reason)
    plan["scenario_low"] = plan["scenario_high"] = "价格变化后需重新核验" if allowed else reason
    plan["checklist"] = [plan["scenario_flat"]]
    plan["live_status"] = evaluate_plan_live_status(plan, price) if allowed else {
        "code": "FORBID" if action == "FORBID" else reason_code, "label": reason, "pill": "pill-wait"}
    return plan
