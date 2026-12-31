# -*- coding: utf-8 -*-
from __future__ import annotations

"""实盘记账与风控辅助引擎（独立于模拟盘）：
- 复用 SQLite 既有 real_account / user_holdings(account_type='real') / holding_logs 账本
- 实时行情估值、仓位占比、浮动/已实现盈亏、手续费统计
- 结合动态 14 日 ATR 波动率与板块区间生成同花顺条件单参数（股价条件/反弹买入/止盈止损/回落卖出/浮盈保本）
- 对接最新智能选股批次的「实盘方案」，支持一键带入条件单或登记买入
"""

from datetime import datetime, timedelta
from typing import Any

from . import calendar_cn as cal, market, paper_sim
from .config import is_etf_code, normalize_code
from .db import Database


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        n = float(v)
        return n if n == n else default
    except (TypeError, ValueError):
        return default


def _calc_suggested_valid_days(now: datetime | None = None) -> int:
    """计算覆盖接下来 5 个交易日所需的自然日天数（跨节假日自动拉长，范围 5~15）。"""
    cur = (now or cal.now_cn()).date()
    trading_seen = 0
    cal_days = 0
    # 若已过收盘时间 15:00，同花顺条件单从次日起计第 1 天
    start_offset = 1 if (now or cal.now_cn()).hour >= 15 else 0
    while trading_seen < 5 and cal_days < 15:
        d = cur + timedelta(days=start_offset + cal_days)
        cal_days += 1
        try:
            if cal.is_trading_day(d):
                trading_seen += 1
        except Exception:
            if d.weekday() < 5:
                trading_seen += 1
    return max(5, min(15, cal_days))


def build_condition_order_params(
    code: str,
    name: str,
    is_etf: bool,
    cost_or_ref_price: float,
    *,
    dyn_lines: dict[str, Any],
    custom_stop_price: float = 0.0,
    valid_days: int = 5,
) -> dict[str, Any]:
    """按标的价格与动态 ATR 风控参数生成同花顺条件单可直接照填的参考值。"""
    px = max(0.0, _safe_float(cost_or_ref_price, 0.0))
    digits = 3 if is_etf else 2
    sl_pct = abs(_safe_float(dyn_lines.get("stop_loss_pct"), 6.0))
    tp_pct = abs(_safe_float(dyn_lines.get("take_profit_pct"), 15.0))
    ts_pct = abs(_safe_float(dyn_lines.get("trailing_stop_pct"), 5.0))
    stop_loss_price = round(custom_stop_price, digits) if custom_stop_price > 0 else round(px * (1.0 - sl_pct / 100.0), digits)
    take_profit_price = round(px * (1.0 + tp_pct / 100.0), digits)
    pullback_base_price = round(px * (1.0 + tp_pct * 0.5 / 100.0), digits)
    breakeven_price = round(px * 1.005, digits)
    buy_limit_price = round(px, digits)
    return {
        "code": code,
        "name": name,
        "is_etf": is_etf,
        "ref_price": round(px, digits),
        "risk_profile": str(dyn_lines.get("risk_profile") or "动态ATR"),
        "stop_loss_pct": round(sl_pct, 1),
        "take_profit_pct": round(tp_pct, 1),
        "trailing_stop_pct": round(ts_pct, 1),
        "stop_loss_price": stop_loss_price,
        "take_profit_price": take_profit_price,
        "pullback_base_price": pullback_base_price,
        "pullback_pct": round(ts_pct, 1),
        "breakeven_price": breakeven_price,
        "buy_limit_price": buy_limit_price,
        "rebound_drop_pct": 2.5,
        "rebound_bounce_pct": 1.2,
        "suggested_valid_days": int(valid_days),
    }


def _compute_real_total_equity_no_refresh(db: Database) -> float:
    acc = db.get_real_account()
    cash = _safe_float(acc.get("cash"), 0.0)
    open_rows = [
        h for h in db.list_holdings(status="open")
        if str(h.get("account_type") or "real") == "real"
    ]
    mv = sum(int(h.get("qty") or 0) * _safe_float(h.get("peak_price") or h.get("avg_cost"), 0.0) for h in open_rows)
    return round(cash + mv, 2)


def get_dashboard(
    db: Database,
    *,
    refresh_quotes: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """返回实盘账户完整看板：账户 KPI + 持仓与动态 ATR 条件单参数 + 最新选股实盘方案。"""
    from . import smart_pick

    t_now = now or cal.now_cn()
    now_s = t_now.strftime("%Y-%m-%d %H:%M:%S")
    sess = paper_sim.get_market_session_state(t_now)
    valid_days = _calc_suggested_valid_days(t_now)
    sp_cfg = smart_pick.get_smart_pick_config(db)
    cfg_real_cap = _safe_float((sp_cfg.get("capital") or {}).get("real_capital"), 100000.0)

    acc = db.get_real_account()
    deposited = round(_safe_float(acc.get("deposited_capital"), 0.0), 2)
    cash = round(_safe_float(acc.get("cash"), 0.0), 2)

    raw_holdings = [
        h for h in db.list_holdings(status="open")
        if str(h.get("account_type") or "real") == "real"
    ]
    live_map: dict[str, dict[str, Any]] = {}
    if refresh_quotes and raw_holdings:
        secids = [
            f"{'1' if str(h['code']).startswith(('5', '6', '9')) else '0'}.{h['code']}"
            for h in raw_holdings
        ]
        try:
            live_map = market.fetch_batch_quotes(secids, timeout=5)
        except Exception:
            live_map = {}

    holdings_out: list[dict[str, Any]] = []
    market_value = 0.0
    total_unrealized = 0.0
    for h in raw_holdings:
        code = str(h["code"])
        name = str(h.get("name") or code)
        etf = bool(h.get("is_etf")) or is_etf_code(code)
        qty = int(h.get("qty") or 0)
        avg_cost = _safe_float(h.get("avg_cost"), 0.0)
        q = live_map.get(code)
        cur_price = _safe_float((q or {}).get("price"), _safe_float(h.get("peak_price"), avg_cost))
        if cur_price <= 0:
            cur_price = avg_cost
        day_pct = _safe_float((q or {}).get("pct"), None) if (q and q.get("pct") is not None) else None
        mv = round(qty * cur_price, 2)
        cost_val = round(qty * avg_cost, 2)
        upnl = round(mv - cost_val, 2)
        upnl_pct = round(upnl / cost_val * 100.0, 2) if cost_val > 0 else 0.0
        peak_price = max(_safe_float(h.get("peak_price"), avg_cost), cur_price)
        dd_peak_pct = round((peak_price - cur_price) / peak_price * 100.0, 2) if peak_price > 0 else 0.0

        dyn = paper_sim.compute_dynamic_exit_lines(
            db, code, name, etf, entry_price=avg_cost, use_kline_atr=True,
        )
        custom_sl_px = _safe_float(h.get("stop_loss"), 0.0)
        cond_order = build_condition_order_params(
            code, name, etf, avg_cost,
            dyn_lines=dyn, custom_stop_price=custom_sl_px, valid_days=valid_days,
        )
        breakeven_active = (peak_price >= avg_cost * (1.0 + dyn["take_profit_pct"] * 0.5 / 100.0)) if avg_cost > 0 else False

        market_value += mv
        total_unrealized += upnl
        holdings_out.append({
            "id": int(h["id"]),
            "code": code,
            "name": name,
            "is_etf": etf,
            "qty": qty,
            "avg_cost": round(avg_cost, 3 if etf else 2),
            "last_price": round(cur_price, 3 if etf else 2),
            "peak_price": round(peak_price, 3 if etf else 2),
            "day_pct": round(day_pct, 2) if day_pct is not None else None,
            "market_value": mv,
            "cost_value": cost_val,
            "unrealized_pnl": upnl,
            "unrealized_pnl_pct": upnl_pct,
            "drawdown_from_peak_pct": dd_peak_pct,
            "stop_loss": round(custom_sl_px, 3 if etf else 2),
            "bought_date": str(h.get("bought_date") or ""),
            "note": str(h.get("note") or ""),
            "updated_at": str(h.get("updated_at") or ""),
            "risk_profile": dyn["risk_profile"],
            "breakeven_active": breakeven_active,
            "cond_order": cond_order,
        })

    total_equity = round(cash + market_value, 2)
    for item in holdings_out:
        item["position_weight_pct"] = round(item["market_value"] / total_equity * 100.0, 2) if total_equity > 0 else 0.0
    holdings_out.sort(key=lambda x: -x["position_weight_pct"])

    journal = db.real_journal(limit=100)
    realized_pnl = round(_safe_float(journal.get("realized"), 0.0), 2)
    total_fees = round(_safe_float(journal.get("fees"), 0.0), 2)
    journal_count = int(journal.get("total") or 0)
    total_pnl = round(total_equity - deposited, 2) if deposited > 0 else round(total_unrealized + realized_pnl, 2)
    total_pnl_pct = round(total_pnl / deposited * 100.0, 2) if deposited > 0 else 0.0
    pos_ratio_pct = round(market_value / total_equity * 100.0, 1) if total_equity > 0 else 0.0
    cash_weight_pct = round(cash / total_equity * 100.0, 1) if total_equity > 0 else (100.0 if total_equity == 0 else 0.0)

    # 附带最新智能选股批次的实盘方案（自动附带条件单参考参数）
    latest_run_meta: dict[str, Any] = {}
    latest_real_picks: list[dict[str, Any]] = []
    try:
        runs_resp = smart_pick.list_smart_pick_runs(db, limit=1)
        run_items = (runs_resp or {}).get("items") or []
        if run_items:
            full_resp = smart_pick.get_smart_pick_run(db, run_items[0]["id"])
            full = (full_resp or {}).get("run") if isinstance(full_resp, dict) else None
            if full:
                s3 = full.get("step3") or {}
                s4 = full.get("step4") or {}
                latest_run_meta = {
                    "id": str(full.get("id") or ""),
                    "created_at": str(full.get("created_at") or ""),
                    "market_stance": str(s3.get("market_stance") or ""),
                    "real_capital": _safe_float(s4.get("real_capital"), cfg_real_cap),
                }
                for p in (s4.get("real_picks") or []):
                    pc = str(p.get("code") or "")
                    pn = str(p.get("name") or pc)
                    pe = bool(p.get("is_etf")) or is_etf_code(pc)
                    ref_px = _safe_float(p.get("ref_entry"), _safe_float(p.get("price"), 0.0))
                    if ref_px <= 0:
                        ref_px = _safe_float(p.get("price"), 0.0)
                    dyn = paper_sim.compute_dynamic_exit_lines(
                        db, pc, pn, pe, entry_price=ref_px,
                        ref_stop=_safe_float(p.get("ref_stop"), 0.0),
                        use_kline_atr=True,
                    )
                    cond = build_condition_order_params(
                        pc, pn, pe, ref_px, dyn_lines=dyn, valid_days=valid_days,
                    )
                    latest_real_picks.append({**p, "cond_order": cond})
    except Exception:
        pass

    return {
        "ok": True,
        "updated_at": now_s,
        "session": sess,
        "suggested_valid_days": valid_days,
        "account": {
            "deposited_capital": deposited,
            "cash": cash,
            "cash_weight_pct": cash_weight_pct,
            "market_value": round(market_value, 2),
            "total_equity": total_equity,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
            "unrealized_pnl": round(total_unrealized, 2),
            "realized_pnl": realized_pnl,
            "total_fees": total_fees,
            "position_ratio_pct": pos_ratio_pct,
            "holding_count": len(holdings_out),
            "journal_count": journal_count,
            "config_real_capital": round(cfg_real_cap, 2),
            "updated_at": str(acc.get("updated_at") or ""),
        },
        "holdings": holdings_out,
        "latest_run_meta": latest_run_meta,
        "latest_real_picks": latest_real_picks,
    }


def adjust_account(
    db: Database,
    *,
    mode: str = "set",
    amount: float = 0.0,
    deposited_capital: float | None = None,
    cash: float | None = None,
    sync_smart_pick_capital: bool = False,
) -> dict[str, Any]:
    try:
        res = db.adjust_real_account(
            mode, amount=amount, deposited_capital=deposited_capital, cash=cash,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    synced_cap = False
    if sync_smart_pick_capital:
        from . import smart_pick
        eq = _compute_real_total_equity_no_refresh(db)
        if eq >= 1000.0:
            smart_pick.save_smart_pick_config(db, {"capital": {"real_capital": eq}})
            synced_cap = True
    return {
        "ok": True,
        "account": res,
        "synced_smart_pick_capital": synced_cap,
        "message": "实盘资金账本已更新" + ("（已同步智能选股实盘预算）" if synced_cap else ""),
    }


def record_buy(
    db: Database,
    *,
    code: str,
    shares: int,
    price: float = 0.0,
    name: str = "",
    stop_loss: float = 0.0,
    note: str = "",
) -> dict[str, Any]:
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}
    qty = (max(0, int(_safe_float(shares, 0))) // 100) * 100
    if qty < 100:
        return {"ok": False, "error": "买入股数需至少 100 股（1 手）"}

    exec_price = _safe_float(price, 0.0)
    resolved_name = str(name or "").strip()
    etf_flag = is_etf_code(norm)
    if exec_price <= 0 or not resolved_name:
        lp, ln, le = paper_sim._resolve_live_price(db, norm)
        if exec_price <= 0:
            exec_price = lp
        if not resolved_name:
            resolved_name = ln or norm
        etf_flag = le
    if exec_price <= 0:
        return {"ok": False, "error": f"未能获取 {norm} 最新价，请手动填写成交价"}

    try:
        h = db.create_or_add_holding(
            code=norm,
            name=resolved_name,
            is_etf=etf_flag,
            qty=qty,
            price=exec_price,
            stop_loss=max(0.0, _safe_float(stop_loss, 0.0)),
            account_type="real",
            note=str(note or "实盘登记买入"),
        )
        return {
            "ok": True,
            "holding": h,
            "message": f"已登记实盘买入 {resolved_name}({norm}) {qty} 股 @ ¥{exec_price:.{3 if etf_flag else 2}f}",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def record_trade(
    db: Database,
    *,
    holding_id: int,
    action: str,
    shares: int,
    price: float = 0.0,
    reason: str = "",
) -> dict[str, Any]:
    h = db.get_holding(int(holding_id))
    if not h or str(h.get("account_type") or "real") != "real":
        return {"ok": False, "error": "未找到对应的实盘持仓"}
    act = str(action or "").upper()
    qty = int(_safe_float(shares, 0))
    if qty <= 0:
        return {"ok": False, "error": "股数必须大于 0"}
    exec_price = _safe_float(price, 0.0)
    if exec_price <= 0:
        lp, _, _ = paper_sim._resolve_live_price(db, str(h["code"]))
        exec_price = lp
    if exec_price <= 0:
        return {"ok": False, "error": "未能获取最新价，请手动填写成交价"}

    try:
        res = db.record_holding_trade(
            int(holding_id), act, qty, exec_price, reason=str(reason or f"实盘{act}"),
        )
        lbl = {"ADD": "加仓", "TRIM": "减仓", "SELL": "清仓"}.get(act, act)
        return {"ok": True, **res, "message": f"已登记实盘{lbl} {h['name']}({h['code']}) {qty} 股 @ ¥{exec_price}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def update_stop_loss(db: Database, *, holding_id: int, stop_loss: float) -> dict[str, Any]:
    h = db.get_holding(int(holding_id))
    if not h or str(h.get("account_type") or "real") != "real":
        return {"ok": False, "error": "未找到对应的实盘持仓"}
    sl = max(0.0, _safe_float(stop_loss, 0.0))
    ok = db.update_holding_stop_loss(int(holding_id), sl)
    if not ok:
        return {"ok": False, "error": "更新止损价失败"}
    return {"ok": True, "holding_id": int(holding_id), "stop_loss": sl, "message": f"已更新 {h['name']} 止损价为 ¥{sl:.3f}" if h.get("is_etf") else f"已更新 {h['name']} 止损价为 ¥{sl:.2f}"}


def delete_holding(db: Database, holding_id: int) -> dict[str, Any]:
    h = db.get_holding(int(holding_id))
    if not h or str(h.get("account_type") or "real") != "real":
        return {"ok": False, "error": "未找到对应的实盘持仓"}
    ok = db.delete_holding(int(holding_id))
    if not ok:
        return {"ok": False, "error": "删除失败（该持仓已关联历史计划流水）"}
    return {"ok": True, "message": f"已删除实盘记录 {h['name']}({h['code']})"}


def get_logs(db: Database, limit: int = 200) -> dict[str, Any]:
    j = db.real_journal(limit=max(1, min(1000, int(limit))))
    items = j.get("rows") or j.get("items") or j.get("logs") or []
    return {
        "ok": True,
        "total": int(j.get("total") or len(items)),
        "realized": _safe_float(j.get("realized"), 0.0),
        "fees": _safe_float(j.get("fees"), 0.0),
        "items": items,
    }
