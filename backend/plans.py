# -*- coding: utf-8 -*-
from __future__ import annotations

"""手工交易计划创建与客观试算（无筛选池依赖、无风险偏好仓位锁、无红线拦截）。"""

import math
from typing import Any

from . import market
from .config import calc_fee, is_etf_code
from .profiles import budget_limit, fingerprint
from .strategy import evaluate_plan_live_status, generate_operation_plan


def review_plan(
    ctx: Any,
    code: str,
    regime: dict[str, Any] | None = None,
    *,
    saved: dict[str, Any] | None = None,
    quote: dict[str, Any] | None = None,
    budget: float | None = None,
    analysis: dict[str, Any] | None = None,
    profile: str = "",
    style: str = "",
    asset_type: str = "all",
) -> dict[str, Any]:
    """按客观现价与账户可用现金计算最大可买整手数与手续费，无隐藏过滤。"""
    cfg = ctx.db.get_risk_config()
    today = market.now_cn().date().isoformat()
    checked = market.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    account = ctx.db.get_real_account()
    cash = max(0.0, float(account.get("cash") or 0.0))

    if saved is not None:
        plan = dict(saved)
        qf = market.evaluate_quote_freshness(quote or {})
        price = float((quote or {}).get("price") or plan.get("current_price") or 0.0)
        is_etf = bool(plan.get("is_etf", is_etf_code(code)))
        progress = ctx.db.plan_progress(saved["id"]) if saved.get("id") else {"qty": 0, "amount": 0.0}
    else:
        analysis = analysis or ctx.analyze_symbol(code, period="1d", force_refresh=False)
        qf = market.evaluate_quote_freshness(analysis)
        price = float((analysis.get("decision") or {}).get("last_price") or 0.0)
        if price <= 0 or not math.isfinite(price):
            raise ValueError("缺少有效价格")
        is_etf = bool(analysis.get("is_etf", is_etf_code(code)))
        eff_budget = budget_limit(budget) if budget is not None else cash
        plan = generate_operation_plan({**analysis, "quote_freshness": qf}, eff_budget, cfg)
        plan["plan_date"] = today
        progress = {"qty": 0, "amount": 0.0}

    cap = cash
    if budget is not None and float(budget) > 0:
        cap = min(cap, budget_limit(budget))
    elif saved is not None and float(saved.get("budget_yuan") or 0.0) > 0:
        cap = min(cap, budget_limit(saved["budget_yuan"]))

    lot_cost = price * 100.0
    max_lots = int(cap // lot_cost) if lot_cost > 0 else 0
    while max_lots > 0:
        amt = max_lots * lot_cost
        fee = calc_fee(amt, "BUY", is_etf, risk_cfg=cfg)
        if amt + fee <= cap + 1e-6:
            break
        max_lots -= 1

    allowed_qty = max_lots * 100
    est_amt = round(allowed_qty * price, 2)
    est_fee = round(calc_fee(est_amt, "BUY", is_etf, risk_cfg=cfg), 2) if allowed_qty > 0 else 0.0
    max_amount = round(est_amt + est_fee, 2)

    valid_until = f"{today} 15:00:00"
    dc_id = fingerprint([code, round(price, 4), allowed_qty, round(cap, 2), today])
    blocked_reason = ""
    if price <= 0:
        blocked_reason = "暂无有效现价"
    elif allowed_qty <= 0:
        blocked_reason = f"实盘现金（¥{cash:,.2f}）不足买 1 手（约 ¥{lot_cost:,.2f}）"

    dc = {
        "decision_id": dc_id,
        "code": code,
        "price": round(price, 4),
        "allow_new_buy": bool(price > 0 and allowed_qty > 0),
        "allowed_qty": allowed_qty,
        "fee_yuan": est_fee,
        "max_amount_yuan": max_amount,
        "budget_cap": round(cap, 2),
        "cash": round(cash, 2),
        "profile": str(profile or ""),
        "style": str(style or ""),
        "account_version": account.get("account_version"),
        "risk_version": fingerprint(cfg),
        "valid_until": valid_until,
        "checked_at": checked,
        "blocked_reason": blocked_reason,
        "available": {
            "total": round(cap, 2),
            "single": round(cap, 2),
            "order": round(cap, 2),
        },
    }

    plan["suggested_qty"] = allowed_qty
    plan["estimated_fee"] = est_fee
    plan["decision_contract"] = dc
    plan["quote_freshness"] = qf
    plan["progress"] = progress
    if saved is not None:
        plan["live_status"] = evaluate_plan_live_status(plan, price)
    else:
        plan["creation_snapshot"] = {
            "allowed_qty": allowed_qty,
            "price": round(price, 4),
            "budget_cap": round(cap, 2),
            "account_version": account.get("account_version"),
            "risk_version": fingerprint(cfg),
            "profile": str(profile or ""),
            "style": str(style or ""),
            "created_at": checked,
        }
    return plan
