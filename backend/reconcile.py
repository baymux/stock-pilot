# -*- coding: utf-8 -*-
from __future__ import annotations

"""每日三项账务恒等式对账引擎（v1.3）。

校验模拟盘账本的 3 条硬恒等式：
  1. 现金恒等式：期末现金 == 期初本金 + 卖出成交总额 - 买入成交总额 - 累计手续费
  2. 持仓数量恒等式：每只标的 实际持仓 == 累计买入数量 - 累计卖出数量
  3. 清仓损益恒等式（全部空仓时）：累计已实现净损益 == 期末现金 - 期初本金
"""

from datetime import datetime
from typing import Any

from .db import Database

TOLERANCE = 0.02


def reconcile_paper_account(db: Database) -> dict[str, Any]:
    acc = db.get_account()
    positions = db.list_positions()
    orders = db.list_orders(limit=10000)

    initial_cash = float(acc["initial_cash"])
    actual_cash = float(acc["cash"])
    buy_amt = 0.0
    sell_amt = 0.0
    total_fee = 0.0
    realized_pnl_sum = 0.0
    qty_by_code: dict[str, int] = {}

    for o in orders:
        side = str(o.get("side") or "").upper()
        code = str(o.get("code") or "")
        qty = int(o.get("qty") or 0)
        amt = float(o.get("amount") or 0.0)
        fee = float(o.get("fee") or 0.0)
        total_fee += fee
        if side == "BUY":
            buy_amt += amt
            qty_by_code[code] = qty_by_code.get(code, 0) + qty
        elif side == "SELL":
            sell_amt += amt
            qty_by_code[code] = qty_by_code.get(code, 0) - qty
            if o.get("net_pnl") is not None:
                realized_pnl_sum += float(o["net_pnl"])

    # 等式 1：现金恒等式
    expected_cash = round(initial_cash + sell_amt - buy_amt - total_fee, 2)
    cash_diff = round(actual_cash - expected_cash, 2)
    cash_ok = abs(cash_diff) <= TOLERANCE

    # 等式 2：持仓数量恒等式
    pos_map = {str(p["code"]): int(p["qty"]) for p in positions}
    all_codes = sorted(set(qty_by_code.keys()) | set(pos_map.keys()))
    qty_mismatches: list[dict[str, Any]] = []
    for c in all_codes:
        exp_q = qty_by_code.get(c, 0)
        act_q = pos_map.get(c, 0)
        if exp_q != act_q:
            qty_mismatches.append({"code": c, "expected_qty": exp_q, "actual_qty": act_q, "diff": act_q - exp_q})
    qty_ok = len(qty_mismatches) == 0

    # 等式 3：清仓损益恒等式（仅在无在途持仓时严格校验）
    if len(positions) == 0:
        cash_delta = round(actual_cash - initial_cash, 2)
        pnl_diff = round(realized_pnl_sum - cash_delta, 2)
        pnl_ok = abs(pnl_diff) <= TOLERANCE
        pnl_eq = {
            "id": "realized_pnl",
            "label": "清仓损益恒等式",
            "ok": pnl_ok,
            "applicable": True,
            "expected": cash_delta,
            "actual": round(realized_pnl_sum, 2),
            "diff": pnl_diff,
            "detail": (
                f"一致（累计已实现净损益 ¥{realized_pnl_sum:.2f} vs 现金净变化 ¥{cash_delta:.2f}）"
                if pnl_ok
                else f"存在差额 ¥{pnl_diff:+.2f}（已实现 ¥{realized_pnl_sum:.2f} vs 现金变化 ¥{cash_delta:.2f}）"
            ),
        }
    else:
        pnl_ok = True
        pnl_eq = {
            "id": "realized_pnl",
            "label": "清仓损益恒等式",
            "ok": True,
            "applicable": False,
            "expected": None,
            "actual": round(realized_pnl_sum, 2),
            "diff": 0.0,
            "detail": f"当前仍有 {len(positions)} 只在途持仓，暂不适用清仓损益核对（已校验前两项）。",
        }

    discrepancies: list[str] = []
    if not cash_ok:
        discrepancies.append(f"现金差额 ¥{cash_diff:+.2f}（账面 ¥{actual_cash:.2f} vs 应有 ¥{expected_cash:.2f}）")
    for m in qty_mismatches:
        discrepancies.append(f"持仓 {m['code']} 差额 {m['diff']:+d} 股（账面 {m['actual_qty']} vs 流水 {m['expected_qty']}）")
    if pnl_eq["applicable"] and not pnl_ok:
        discrepancies.append(f"清仓损益差额 ¥{pnl_eq['diff']:+.2f}")

    all_ok = cash_ok and qty_ok and pnl_ok
    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    summary = (
        f"✅ 账务对账通过（周期 #{acc.get('session_id', 1)}，共核对 {len(orders)} 笔成交 / {len(positions)} 只持仓，差额 ¥0.00）"
        if all_ok
        else f"⚠️ 发现账务差额（共 {len(discrepancies)} 项）：{'；'.join(discrepancies)}。建议暂停新增模拟买单并复核原始流水。"
    )

    return {
        "ok": all_ok,
        "checked_at": checked_at,
        "session_id": int(acc.get("session_id") or 1),
        "initial_cash": round(initial_cash, 2),
        "actual_cash": round(actual_cash, 2),
        "expected_cash": expected_cash,
        "total_fee": round(total_fee, 2),
        "order_count": len(orders),
        "position_count": len(positions),
        "equations": [
            {
                "id": "cash",
                "label": "现金恒等式",
                "ok": cash_ok,
                "applicable": True,
                "expected": expected_cash,
                "actual": round(actual_cash, 2),
                "diff": cash_diff,
                "detail": (
                    f"一致（¥{actual_cash:.2f}，累计费用 ¥{total_fee:.2f}）"
                    if cash_ok
                    else f"差额 ¥{cash_diff:+.2f}（应有 ¥{expected_cash:.2f}，实际 ¥{actual_cash:.2f}）"
                ),
            },
            {
                "id": "positions",
                "label": "持仓数量恒等式",
                "ok": qty_ok,
                "applicable": True,
                "mismatches": qty_mismatches,
                "detail": (
                    f"一致（{len(positions)} 只持仓与成交流水完全匹配）"
                    if qty_ok
                    else f"{len(qty_mismatches)} 只标的持仓与流水不符"
                ),
            },
            pnl_eq,
        ],
        "discrepancies": discrepancies,
        "summary": summary,
    }


def reconcile_real_account(db: Database) -> dict[str, Any]:
    """生成实盘自记账户核对摘要（提醒与券商 App 对账）。"""
    acc = db.get_real_account()
    holdings = [h for h in db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
    logs = db.list_holding_logs(limit=200)
    cost_basis = round(sum(int(h["qty"]) * float(h["avg_cost"]) for h in holdings), 2)
    return {
        "deposited_capital": round(float(acc.get("deposited_capital") or 0.0), 2),
        "cash": round(float(acc.get("cash") or 0.0), 2),
        "holdings_count": len(holdings),
        "holdings_cost_basis": cost_basis,
        "log_count": len(logs),
        "last_updated_at": str(acc.get("updated_at") or ""),
        "note": "实盘账本为手工登记记录，请定期与券商 App 可用资金和持仓股数核对。",
    }
