"""人工计划的创建快照与实时复核。数量、费用统一由组合资金分配器产生。"""
from __future__ import annotations

import math
import time
from datetime import datetime

from . import market, profiles
from .recommender import build_daily_capital_plan, _check_hard_veto
from .strategy import evaluate_plan_live_status, generate_operation_plan
from .profiles import budget_limit


def review_plan(ctx, code, regime, *, saved=None, quote=None, budget=None, analysis=None, profile="", style="etf_rotation", asset_type="all"):
    original = (saved or {}).get("creation_snapshot") or {}
    progress = ctx.db.plan_progress(saved["id"]) if saved else {"qty": 0, "amount": 0}
    if saved:
        profile = original.get("profile", "")
        style = original.get("style", style)
    screen = {}
    if profile:
        asset_type = {"etf_rotation": "etf", "ashare_steady": "stock"}.get(style, asset_type)
        pool_key = f"{style}:{asset_type}:{profile}:v1"
        if saved:
            pool_key = saved["creation_snapshot"].get("pool_key", pool_key)
        cached = ctx.db.get_kline_cache("manual_screen:" + pool_key)
        if cached and 0 <= time.time() - cached[1] < 300:
            screen = cached[0]
    cfg = ctx.db.get_risk_config()
    regime = profiles.limits(regime or {"max_pos_pct": 20}, profile, cfg)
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
    evidence = []
    remaining = max(0, original.get("allowed_qty", 0)-progress["qty"])
    snapshot_changed = bool(saved and original.get("snapshot_id") != screen.get("id"))
    checked = market.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    account = ctx.db.get_real_account()
    allocation = {}
    member = next((it for it in screen.get("items", []) if it["code"] == code), None)
    if saved and (not saved.get("creation_snapshot") or saved.get("status") != "active"
                  or saved.get("plan_date") != today):
        reason_code, reason = "ARCHIVE", "历史计划仅供查阅，请重新生成"
    elif original.get("advice_id") and ctx.db.read_state("advice:latest").get("id")!=original["advice_id"]:
        reason_code,reason="CHANGED","主动建议已更新，请重新核验"
    elif cfg.get("emergency_stop"):
        reason_code, reason = "STOP", "急停中，暂停新增"
    elif (quote or {}).get("suspended"):
        reason_code, reason = "SUSPENDED", "停牌，暂停新增"
    elif qf["state"] != "live" or not qf["tradable_for_signal"]:
        reason_code, reason = "QUOTE", qf["reason"] or "缺少有效盘中报价"
    elif checked >= market.quote_deadline(qf):
        reason_code, reason = "EXPIRED", "报价已到期，请刷新"
    elif cap <= 0:
        reason_code, reason = "BUDGET", "预算为零，已暂停新增仓位"
    elif saved and (not saved.get("allow_new_buy") or original.get("version") != 3 or
                    checked >= (original.get("valid_until") or "") or not remaining):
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
        aq = market.evaluate_quote_freshness(analysis)
        ap = float(dec.get("last_price") or 0)
        evidence = [dict(aq, code=analysis.get("code", code), price=ap),
                    dict(qf, code=(quote or {}).get("code", code), price=price)]
        if aq["state"] != "live":
            reason_code, reason = "SIGNAL_QUOTE", "策略行情无效，等待重新核验"
        elif (any(e["code"] != code for e in evidence) or not math.isfinite(ap) or
              abs(ap-price) > (0.0005 if plan["is_etf"] else 0.005) or aq["price_date"] != qf["price_date"] or
              abs((datetime.fromisoformat(aq["quote_time"])-datetime.fromisoformat(qf["quote_time"])).total_seconds()) > 60
              or ("hfq" in (aq["adjust"], qf["adjust"]) and aq["adjust"] != qf["adjust"])):
            reason_code, reason = "CONFLICT", "分析与报价不一致，请刷新两处行情"
        elif (analysis.get("suspended") or analysis.get("limit_up") is True or analysis.get("limit_down") is True
              or (analysis.get("bars") and not (analysis["bars"][-1].get("volume") or 0) > 0)):
            reason_code, reason = "TRADING", "停牌、触及价格限制或缺少成交量"
        elif (_check_hard_veto(analysis.get("name"), None, None)[0] or dec.get("action") != "BUY"
              or dec.get("hard_veto") or analysis.get("hard_veto")):
            reason_code, reason = "SIGNAL", "当前信号未满足买入条件"
        elif profile and not (check := profiles.evaluate(analysis, profile, quote=aq))["passed"]:
            reason_code, reason = "PROFILE", check["reason"]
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
            cp = build_daily_capital_plan(ctx, basket, regime, budget_cap=cap,
                                          continuation=code if progress["qty"] else None)
            allocation = next((b for b in cp["suggested_buys"] if b["code"] == code), {})
            if not allocation:
                reason_code = "CAPITAL"
                reason = ("可用现金为零" if not cp["real_cash"] else
                          cp["hold_cash_reason"] or "仓位、费用或持仓条件不满足")
    changes = {}
    if saved:
        latest = allocation.get("decision_contract") or {}
        for key in ("snapshot_id", "allowed_qty", "fee_yuan", "max_amount_yuan", "price", "regime_cap",
                    "budget_cap", "risk_version", "account_version", "signal"):
            value = screen.get("id") if key == "snapshot_id" else latest.get(key)
            if original.get(key) != value:
                changes[key] = [original.get(key), value]
        if allocation and not progress["qty"] and changes.keys()-{"snapshot_id"}:
            allocation = {}
            reason_code, reason = "RECONFIRM", "报价、账户或限制已变化，请重新确认"
        if allocation and progress["qty"]:
            from .config import calc_fee
            n = min(remaining, allocation["suggested_qty"])
            balance = round(original["max_amount_yuan"]-progress["amount"], 2)
            n = min(n, int(balance / price))
            if not n:
                allocation = {}
                reason_code, reason = "LIMIT", "计划含费余额不足"
            else:
                fee = min(calc_fee(n*price, "BUY", plan["is_etf"], cfg), round(balance-n*price, 2))
                allocation.update(suggested_qty=n, buy_fee=fee, est_cost=round(n*price+fee, 2))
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
        "account_version": account["account_version"], "style": style, "budget_cap": cap,
        "regime_cap": regime["max_pos_pct"], "source": qf["source"], "adjust": qf["adjust"],
        "price_date": qf["price_date"], "checked_at": checked, "signal": action,
        "principal": round(price*qty, 2), "stop_loss": plan.get("stop_loss"), "target_price": plan.get("take_profit_1"),
        "creation_snapshot_id": original.get("snapshot_id"), "snapshot_changed": snapshot_changed,
        "remaining_approved": remaining if saved else qty, "changes": changes, "requires_confirmation": reason_code == "RECONFIRM",
        "plan_id": (saved or {}).get("id"), "revision": original.get("revision"), "quotes": evidence,
        "profile": profile, "reason_code": reason_code, "blocked_reason": reason,
        "valid_until": market.quote_deadline(qf),
    }
    if saved and allowed:
        contract["valid_until"] = min(contract["valid_until"], original["valid_until"])
    profiles.identify(contract, code, cfg)
    plan.update(snapshot_changed=snapshot_changed, progress=progress, allow_new_buy=allowed, suggested_qty=qty, buy_blocked_reason=reason,
                live_price=price or None, quote_freshness=qf, decision_contract=contract)
    plan["scenario_flat"] = (f"按现价 {price:g} 元复核，上限 {qty} 股，含费 {allocation['est_cost']:.2f} 元"
                             if allowed else reason)
    plan["scenario_low"] = plan["scenario_high"] = "价格变化后需重新核验" if allowed else reason
    plan["checklist"] = [plan["scenario_flat"]]
    plan["live_status"] = evaluate_plan_live_status(plan, price) if allowed else {
        "code": "FORBID" if action == "FORBID" else reason_code, "label": reason, "pill": "pill-wait"}
    return plan
