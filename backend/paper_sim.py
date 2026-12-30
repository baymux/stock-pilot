# -*- coding: utf-8 -*-
from __future__ import annotations

"""模拟盘全功能引擎：账户管理、持仓看板、交割单（含 CSV 导出）、交易动作记录、A 股 T+1 校验与自动买卖。"""

import csv
import io
import json
import math
import threading
from datetime import datetime
from typing import Any

from . import calendar_cn as cal, market
from .config import is_etf_code, normalize_code
from .db import Database

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[int] = set()


def _now_str() -> str:
    return cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return cal.now_cn().strftime("%Y-%m-%d")


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def calc_fees(amount: float, side: str, is_etf: bool) -> dict[str, float]:
    """按 A 股 / ETF 实际费率计算佣金与印花税。"""
    amt = max(0.0, float(amount or 0.0))
    if is_etf:
        commission = max(0.1, round(amt * 0.0001, 2))
        stamp_duty = 0.0
    else:
        commission = max(5.0, round(amt * 0.00025, 2))
        stamp_duty = round(amt * 0.0005, 2) if str(side).upper() == "SELL" else 0.0
    total_fee = round(commission + stamp_duty, 2)
    return {
        "commission": commission,
        "stamp_duty": stamp_duty,
        "total_fee": total_fee,
    }


def ensure_tables(db: Database) -> None:
    """幂等建表并确保默认模拟盘账户行存在。"""
    key = id(db)
    if key in _INITIALIZED_DBS:
        # 防止同一内存地址复用或表被删后漏建
        try:
            db._conn.execute("SELECT 1 FROM sim_account LIMIT 1").fetchone()
            return
        except Exception:
            pass
    with _INIT_LOCK:
        with db.transaction(immediate=True):
            db._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sim_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_cash REAL NOT NULL DEFAULT 100000.0,
                    cash REAL NOT NULL DEFAULT 100000.0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_positions (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL,
                    avg_cost REAL NOT NULL,
                    peak_price REAL NOT NULL,
                    last_price REAL NOT NULL,
                    source_strategy TEXT DEFAULT '',
                    source_run_id TEXT DEFAULT '',
                    last_buy_date TEXT NOT NULL,
                    today_bought_shares INTEGER NOT NULL DEFAULT 0,
                    stop_loss_pct REAL DEFAULT 0.0,
                    take_profit_pct REAL DEFAULT 0.0,
                    opened_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    side TEXT NOT NULL,
                    shares INTEGER NOT NULL,
                    price REAL NOT NULL,
                    amount REAL NOT NULL,
                    commission REAL NOT NULL,
                    stamp_duty REAL NOT NULL,
                    total_fee REAL NOT NULL,
                    net_amount REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    realized_pnl_pct REAL NOT NULL DEFAULT 0.0,
                    trigger_type TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    run_id TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS sim_action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    code TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    detail_json TEXT DEFAULT '{}',
                    run_id TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_sim_deliveries_date ON sim_deliveries(trade_date DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_sim_action_logs_time ON sim_action_logs(id DESC);
                """
            )
            row = db._conn.execute("SELECT id FROM sim_account WHERE id = 1").fetchone()
            if not row:
                db._conn.execute(
                    "INSERT INTO sim_account(id, initial_cash, cash, updated_at) VALUES (1, 100000.0, 100000.0, ?)",
                    (_now_str(),),
                )
        _INITIALIZED_DBS.add(key)


def log_action(
    db: Database,
    action_type: str,
    code: str = "",
    name: str = "",
    status: str = "ok",
    summary: str = "",
    detail: dict[str, Any] | None = None,
    run_id: str = "",
) -> int:
    ensure_tables(db)
    with db.transaction(immediate=True):
        cur = db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _now_str(),
                str(action_type or "INFO"),
                str(code or ""),
                str(name or ""),
                str(status or "ok"),
                str(summary or ""),
                json.dumps(detail or {}, ensure_ascii=False),
                str(run_id or ""),
            ),
        )
        return int(cur.lastrowid or 0)


def sync_initial_cash_if_unused(db: Database, new_initial_cash: float) -> bool:
    """若模拟盘尚无持仓且无交割记录，修改设置里的模拟盘资金时同步更新账户初始资金。"""
    ensure_tables(db)
    cash_val = max(1000.0, _safe_float(new_initial_cash, 100000.0))
    with db.transaction(immediate=True):
        pos_cnt = int(db._conn.execute("SELECT COUNT(*) FROM sim_positions").fetchone()[0] or 0)
        del_cnt = int(db._conn.execute("SELECT COUNT(*) FROM sim_deliveries").fetchone()[0] or 0)
        if pos_cnt > 0 or del_cnt > 0:
            return False
        db._conn.execute(
            "UPDATE sim_account SET initial_cash = ?, cash = ?, updated_at = ? WHERE id = 1",
            (cash_val, cash_val, _now_str()),
        )
    return True


def reset_account(db: Database, initial_cash: float | None = None) -> dict[str, Any]:
    ensure_tables(db)
    with db.transaction(immediate=True):
        row = db._conn.execute("SELECT initial_cash FROM sim_account WHERE id = 1").fetchone()
        target_cash = (
            max(1000.0, _safe_float(initial_cash, 100000.0))
            if initial_cash is not None
            else (float(row["initial_cash"]) if row else 100000.0)
        )
        db._conn.execute("DELETE FROM sim_positions")
        db._conn.execute("DELETE FROM sim_deliveries")
        db._conn.execute("DELETE FROM sim_action_logs")
        db._conn.execute(
            "UPDATE sim_account SET initial_cash = ?, cash = ?, updated_at = ? WHERE id = 1",
            (target_cash, target_cash, _now_str()),
        )
    log_action(
        db,
        "ACCOUNT_RESET",
        status="ok",
        summary=f"模拟盘已重置，初始资金 ¥{target_cash:,.2f}",
        detail={"initial_cash": target_cash},
    )
    return {
        "ok": True,
        "initial_cash": target_cash,
        "dashboard": get_dashboard(db, refresh_quotes=False),
        "message": f"模拟盘账户已重置为 ¥{target_cash:,.2f}",
    }


def _resolve_live_price(db: Database, code: str) -> tuple[float, str, bool]:
    norm = normalize_code(code)
    etf = is_etf_code(norm)
    secid = f"{'1' if norm.startswith(('5', '6', '9')) else '0'}.{norm}"
    try:
        quotes = market.fetch_batch_quotes([secid], timeout=4)
        q = quotes.get(norm)
        if q and _safe_float(q.get("price")) > 0:
            return _safe_float(q.get("price")), str(q.get("name") or norm).strip(), etf
    except Exception:
        pass
    try:
        kd = market.fetch_klines(db, norm, period="1d", limit=5)
        bars = kd.get("bars") or []
        if bars:
            last_p = _safe_float(bars[-1].get("close"))
            if last_p > 0:
                return last_p, str(kd.get("name") or norm).strip(), bool(kd.get("is_etf", etf))
    except Exception:
        pass
    return 0.0, norm, etf


def execute_buy(
    db: Database,
    code: str,
    shares: int,
    *,
    price: float = 0.0,
    name: str = "",
    is_etf: bool | None = None,
    trigger_type: str = "MANUAL",
    reason: str = "",
    source_strategy: str = "",
    run_id: str = "",
    stop_loss_pct: float = 0.0,
    take_profit_pct: float = 0.0,
) -> dict[str, Any]:
    """模拟盘买入（按 100 股整数倍撮合，自动记录交割单与交易动作日志）。"""
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}

    lot_shares = (max(0, int(_safe_float(shares, 0))) // 100) * 100
    if lot_shares < 100:
        msg = f"{norm} 买入数量不足 1 手（100 股）"
        log_action(db, "BUY_SKIPPED", norm, name or norm, "skipped", msg, {"shares": shares, "trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = _safe_float(price, 0.0)
    resolved_name = str(name or "").strip()
    etf_flag = is_etf_code(norm) if is_etf is None else bool(is_etf)
    if exec_price <= 0 or not resolved_name:
        lp, ln, le = _resolve_live_price(db, norm)
        if exec_price <= 0:
            exec_price = lp
        if not resolved_name:
            resolved_name = ln
        if is_etf is None:
            etf_flag = le
    if not resolved_name:
        resolved_name = norm
    if exec_price <= 0:
        msg = f"{resolved_name}({norm}) 无法获取有效买入价格"
        log_action(db, "BUY_SKIPPED", norm, resolved_name, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = round(exec_price, 3 if etf_flag else 2)
    now_s = _now_str()
    today_s = _today_str()

    with db.transaction(immediate=True):
        acc = db._conn.execute("SELECT cash FROM sim_account WHERE id = 1").fetchone()
        avail_cash = float(acc["cash"]) if acc else 0.0

        amount = round(exec_price * lot_shares, 2)
        fees = calc_fees(amount, "BUY", etf_flag)
        net_cost = round(amount + fees["total_fee"], 2)

        if net_cost > avail_cash and str(trigger_type) == "AUTO_SMART_PICK":
            # 自动买入时若因手续费导致差一点，自动向下减手数尝试
            max_lots = int(avail_cash // (exec_price * 100.0))
            while max_lots >= 1:
                try_sh = max_lots * 100
                try_amt = round(exec_price * try_sh, 2)
                try_fee = calc_fees(try_amt, "BUY", etf_flag)
                if round(try_amt + try_fee["total_fee"], 2) <= avail_cash:
                    lot_shares = try_sh
                    amount = try_amt
                    fees = try_fee
                    net_cost = round(try_amt + try_fee["total_fee"], 2)
                    break
                max_lots -= 1

        if net_cost > avail_cash:
            msg = f"{resolved_name}({norm}) 可用现金不足：需 ¥{net_cost:,.2f}，可用 ¥{avail_cash:,.2f}"
            db._conn.execute(
                """
                INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
                VALUES (?, 'BUY_SKIPPED', ?, ?, 'skipped', ?, ?, ?)
                """,
                (
                    now_s, norm, resolved_name, msg,
                    json.dumps({"need": net_cost, "cash": avail_cash, "shares": lot_shares, "price": exec_price, "trigger_type": trigger_type}, ensure_ascii=False),
                    run_id,
                ),
            )
            return {"ok": False, "error": msg}

        existing = db._conn.execute("SELECT * FROM sim_positions WHERE code = ?", (norm,)).fetchone()
        if existing:
            old_sh = int(existing["shares"])
            old_cost_total = float(existing["avg_cost"]) * old_sh
            new_sh = old_sh + lot_shares
            new_avg = (old_cost_total + net_cost) / new_sh
            new_peak = max(float(existing["peak_price"]), exec_price)
            old_today_sh = int(existing["today_bought_shares"]) if str(existing["last_buy_date"]) == today_s else 0
            new_today_sh = old_today_sh + lot_shares
            src_strat = str(existing["source_strategy"] or source_strategy or "")
            db._conn.execute(
                """
                UPDATE sim_positions
                SET name=?, is_etf=?, shares=?, avg_cost=?, peak_price=?, last_price=?,
                    source_strategy=?, source_run_id=?, last_buy_date=?, today_bought_shares=?,
                    stop_loss_pct=?, take_profit_pct=?, updated_at=?
                WHERE code=?
                """,
                (
                    resolved_name, 1 if etf_flag else 0, new_sh, round(new_avg, 4), new_peak, exec_price,
                    src_strat, run_id or str(existing["source_run_id"] or ""), today_s, new_today_sh,
                    float(stop_loss_pct or existing["stop_loss_pct"] or 0.0),
                    float(take_profit_pct or existing["take_profit_pct"] or 0.0),
                    now_s, norm,
                ),
            )
        else:
            new_avg = net_cost / lot_shares
            db._conn.execute(
                """
                INSERT INTO sim_positions(
                    code, name, is_etf, shares, avg_cost, peak_price, last_price,
                    source_strategy, source_run_id, last_buy_date, today_bought_shares,
                    stop_loss_pct, take_profit_pct, opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm, resolved_name, 1 if etf_flag else 0, lot_shares, round(new_avg, 4), exec_price, exec_price,
                    str(source_strategy or ""), str(run_id or ""), today_s, lot_shares,
                    float(stop_loss_pct or 0.0), float(take_profit_pct or 0.0), now_s, now_s,
                ),
            )

        new_cash = round(avail_cash - net_cost, 2)
        db._conn.execute("UPDATE sim_account SET cash = ?, updated_at = ? WHERE id = 1", (new_cash, now_s))

        cur = db._conn.execute(
            """
            INSERT INTO sim_deliveries(
                created_at, trade_date, code, name, is_etf, side, shares, price,
                amount, commission, stamp_duty, total_fee, net_amount,
                realized_pnl, realized_pnl_pct, trigger_type, reason, run_id
            ) VALUES (?, ?, ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, ?, ?, ?)
            """,
            (
                now_s, today_s, norm, resolved_name, 1 if etf_flag else 0, lot_shares, exec_price,
                amount, fees["commission"], fees["stamp_duty"], fees["total_fee"], -net_cost,
                str(trigger_type or "MANUAL"), str(reason or ""), str(run_id or ""),
            ),
        )
        delivery_id = int(cur.lastrowid or 0)
        summary = f"买入 {resolved_name}({norm}) {lot_shares} 股 @ ¥{exec_price:.{3 if etf_flag else 2}f}，费用 ¥{fees['total_fee']:.2f}"
        db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, 'BUY_FILLED', ?, ?, 'ok', ?, ?, ?)
            """,
            (
                now_s, norm, resolved_name, summary,
                json.dumps({
                    "delivery_id": delivery_id, "shares": lot_shares, "price": exec_price,
                    "amount": amount, "total_fee": fees["total_fee"], "net_cost": net_cost,
                    "cash_after": new_cash, "trigger_type": trigger_type, "reason": reason,
                    "source_strategy": source_strategy,
                }, ensure_ascii=False),
                str(run_id or ""),
            ),
        )

    return {
        "ok": True,
        "delivery_id": delivery_id,
        "side": "BUY",
        "code": norm,
        "name": resolved_name,
        "is_etf": etf_flag,
        "shares": lot_shares,
        "price": exec_price,
        "amount": amount,
        "fees": fees,
        "net_cost": net_cost,
        "cash_after": new_cash,
        "trigger_type": trigger_type,
        "message": summary,
    }


def execute_sell(
    db: Database,
    code: str,
    shares: int = 0,
    *,
    price: float = 0.0,
    trigger_type: str = "MANUAL",
    reason: str = "",
    run_id: str = "",
    enforce_t1: bool = True,
) -> dict[str, Any]:
    """模拟盘卖出（含 A 股 T+1 限制、印花税、已实现盈亏计算与交割单/日志落库）。"""
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}

    now_s = _now_str()
    today_s = _today_str()

    row = db._conn.execute("SELECT * FROM sim_positions WHERE code = ?", (norm,)).fetchone()
    if not row:
        msg = f"未持有 {norm}，无法卖出"
        log_action(db, "SELL_SKIPPED", norm, norm, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    pos_name = str(row["name"] or norm)
    etf_flag = bool(row["is_etf"])
    total_sh = int(row["shares"])
    avg_cost = float(row["avg_cost"])
    last_buy_date = str(row["last_buy_date"] or "")
    locked_sh = int(row["today_bought_shares"] or 0) if (enforce_t1 and last_buy_date == today_s) else 0
    sellable_sh = max(0, total_sh - locked_sh)

    req_sh = int(_safe_float(shares, 0))
    if req_sh <= 0:
        sell_sh = sellable_sh
    else:
        sell_sh = req_sh if req_sh == total_sh else (req_sh // 100) * 100

    if sellable_sh <= 0:
        msg = f"{pos_name}({norm}) 触发 A 股 T+1 限制：当日买入 {locked_sh} 股，需次一交易日方可卖出"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"locked_shares": locked_sh, "trigger_type": trigger_type, "reason": reason}, run_id)
        return {"ok": False, "error": msg, "reason_code": "T_PLUS_1_LOCKED"}

    if sell_sh <= 0 or sell_sh > sellable_sh:
        msg = f"{pos_name}({norm}) 可卖数量不足：请求 {sell_sh} 股，当前可卖 {sellable_sh} 股"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"requested": sell_sh, "sellable": sellable_sh, "trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = _safe_float(price, 0.0)
    if exec_price <= 0:
        lp, _ln, _le = _resolve_live_price(db, norm)
        exec_price = lp if lp > 0 else _safe_float(row["last_price"], avg_cost)
    if exec_price <= 0:
        msg = f"{pos_name}({norm}) 无法获取有效卖出价格"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = round(exec_price, 3 if etf_flag else 2)
    amount = round(exec_price * sell_sh, 2)
    fees = calc_fees(amount, "SELL", etf_flag)
    net_proceeds = round(amount - fees["total_fee"], 2)
    cost_basis = avg_cost * sell_sh
    realized_pnl = round(net_proceeds - cost_basis, 2)
    realized_pnl_pct = round(realized_pnl / cost_basis * 100.0, 2) if cost_basis > 0 else 0.0

    with db.transaction(immediate=True):
        acc = db._conn.execute("SELECT cash FROM sim_account WHERE id = 1").fetchone()
        avail_cash = float(acc["cash"]) if acc else 0.0
        new_cash = round(avail_cash + net_proceeds, 2)
        db._conn.execute("UPDATE sim_account SET cash = ?, updated_at = ? WHERE id = 1", (new_cash, now_s))

        rem_sh = total_sh - sell_sh
        if rem_sh <= 0:
            db._conn.execute("DELETE FROM sim_positions WHERE code = ?", (norm,))
        else:
            db._conn.execute(
                "UPDATE sim_positions SET shares = ?, last_price = ?, updated_at = ? WHERE code = ?",
                (rem_sh, exec_price, now_s, norm),
            )

        cur = db._conn.execute(
            """
            INSERT INTO sim_deliveries(
                created_at, trade_date, code, name, is_etf, side, shares, price,
                amount, commission, stamp_duty, total_fee, net_amount,
                realized_pnl, realized_pnl_pct, trigger_type, reason, run_id
            ) VALUES (?, ?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_s, today_s, norm, pos_name, 1 if etf_flag else 0, sell_sh, exec_price,
                amount, fees["commission"], fees["stamp_duty"], fees["total_fee"], net_proceeds,
                realized_pnl, realized_pnl_pct, str(trigger_type or "MANUAL"), str(reason or ""), str(run_id or ""),
            ),
        )
        delivery_id = int(cur.lastrowid or 0)
        act_type = trigger_type if str(trigger_type).startswith("AUTO_") else "SELL_FILLED"
        summary = (
            f"卖出 {pos_name}({norm}) {sell_sh} 股 @ ¥{exec_price:.{3 if etf_flag else 2}f}，"
            f"已实现盈亏 {realized_pnl:+,.2f}（{realized_pnl_pct:+.2f}%），费用 ¥{fees['total_fee']:.2f}"
        )
        db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, ?, ?, ?, 'ok', ?, ?, ?)
            """,
            (
                now_s, act_type, norm, pos_name, summary,
                json.dumps({
                    "delivery_id": delivery_id, "shares": sell_sh, "remaining_shares": rem_sh,
                    "price": exec_price, "amount": amount, "total_fee": fees["total_fee"],
                    "net_proceeds": net_proceeds, "realized_pnl": realized_pnl,
                    "realized_pnl_pct": realized_pnl_pct, "cash_after": new_cash,
                    "trigger_type": trigger_type, "reason": reason,
                }, ensure_ascii=False),
                str(run_id or ""),
            ),
        )

    return {
        "ok": True,
        "delivery_id": delivery_id,
        "side": "SELL",
        "code": norm,
        "name": pos_name,
        "is_etf": etf_flag,
        "shares": sell_sh,
        "remaining_shares": rem_sh,
        "price": exec_price,
        "amount": amount,
        "fees": fees,
        "net_proceeds": net_proceeds,
        "realized_pnl": realized_pnl,
        "realized_pnl_pct": realized_pnl_pct,
        "cash_after": new_cash,
        "trigger_type": trigger_type,
        "message": summary,
    }


def _calc_holding_days(opened_at: str) -> int:
    try:
        dt = datetime.strptime(str(opened_at)[:10], "%Y-%m-%d").date()
        return max(0, (cal.now_cn().date() - dt).days)
    except Exception:
        return 0


def get_dashboard(db: Database, *, refresh_quotes: bool = True) -> dict[str, Any]:
    """返回模拟盘完整看板数据（账户 KPI + 持仓明细 + 成交汇总）。"""
    ensure_tables(db)
    acc = db._conn.execute("SELECT * FROM sim_account WHERE id = 1").fetchone()
    initial_cash = float(acc["initial_cash"]) if acc else 100000.0
    cash = float(acc["cash"]) if acc else 100000.0

    raw_rows = db._conn.execute("SELECT * FROM sim_positions ORDER BY opened_at DESC, code ASC").fetchall()
    live_map: dict[str, dict[str, Any]] = {}
    if refresh_quotes and raw_rows:
        secids = [
            f"{'1' if str(r['code']).startswith(('5', '6', '9')) else '0'}.{r['code']}"
            for r in raw_rows
        ]
        try:
            live_map = market.fetch_batch_quotes(secids, timeout=5)
        except Exception:
            live_map = {}

    today_s = _today_str()
    now_s = _now_str()
    positions: list[dict[str, Any]] = []
    market_value = 0.0
    total_unrealized = 0.0
    updates: list[tuple[float, float, str, str]] = []

    for r in raw_rows:
        code = str(r["code"])
        etf = bool(r["is_etf"])
        shares = int(r["shares"])
        avg_cost = float(r["avg_cost"])
        prev_last = float(r["last_price"] or avg_cost)
        prev_peak = float(r["peak_price"] or avg_cost)
        q = live_map.get(code)
        cur_price = _safe_float((q or {}).get("price"), 0.0)
        if cur_price <= 0:
            cur_price = prev_last if prev_last > 0 else avg_cost
        peak_price = max(prev_peak, cur_price)
        if refresh_quotes and q and _safe_float(q.get("price"), 0.0) > 0:
            updates.append((cur_price, peak_price, now_s, code))

        mv = round(cur_price * shares, 2)
        cost_val = avg_cost * shares
        upnl = round(mv - cost_val, 2)
        upnl_pct = round(upnl / cost_val * 100.0, 2) if cost_val > 0 else 0.0
        dd_peak_pct = round((peak_price - cur_price) / peak_price * 100.0, 2) if peak_price > 0 else 0.0
        locked = int(r["today_bought_shares"] or 0) if str(r["last_buy_date"] or "") == today_s else 0
        sellable = max(0, shares - locked)
        day_pct = _safe_float((q or {}).get("pct"), 0.0) if q else None

        market_value += mv
        total_unrealized += upnl
        positions.append(
            {
                "code": code,
                "name": str(r["name"] or code),
                "is_etf": etf,
                "shares": shares,
                "sellable_shares": sellable,
                "locked_t1_shares": locked,
                "avg_cost": round(avg_cost, 3 if etf else 2),
                "last_price": round(cur_price, 3 if etf else 2),
                "peak_price": round(peak_price, 3 if etf else 2),
                "day_pct": round(day_pct, 2) if day_pct is not None else None,
                "market_value": mv,
                "cost_value": round(cost_val, 2),
                "unrealized_pnl": upnl,
                "unrealized_pnl_pct": upnl_pct,
                "drawdown_from_peak_pct": max(0.0, dd_peak_pct),
                "source_strategy": str(r["source_strategy"] or ""),
                "source_run_id": str(r["source_run_id"] or ""),
                "holding_days": _calc_holding_days(str(r["opened_at"] or "")),
                "opened_at": str(r["opened_at"] or ""),
                "updated_at": now_s if (q and _safe_float(q.get("price"), 0.0) > 0) else str(r["updated_at"] or ""),
            }
        )

    if updates:
        with db.transaction(immediate=True):
            db._conn.executemany(
                "UPDATE sim_positions SET last_price = ?, peak_price = ?, updated_at = ? WHERE code = ?",
                updates,
            )

    total_equity = round(cash + market_value, 2)
    for p in positions:
        p["position_weight_pct"] = round(p["market_value"] / total_equity * 100.0, 2) if total_equity > 0 else 0.0

    del_agg = db._conn.execute(
        """
        SELECT
            COUNT(*) AS total_trades,
            SUM(CASE WHEN side = 'SELL' THEN 1 ELSE 0 END) AS sell_count,
            SUM(CASE WHEN side = 'SELL' AND realized_pnl > 0 THEN 1 ELSE 0 END) AS win_count,
            COALESCE(SUM(realized_pnl), 0.0) AS realized_pnl,
            COALESCE(SUM(total_fee), 0.0) AS total_fees
        FROM sim_deliveries
        """
    ).fetchone()
    total_trades = int(del_agg["total_trades"] or 0) if del_agg else 0
    sell_count = int(del_agg["sell_count"] or 0) if del_agg else 0
    win_count = int(del_agg["win_count"] or 0) if del_agg else 0
    realized_pnl = round(float(del_agg["realized_pnl"] or 0.0), 2) if del_agg else 0.0
    total_fees = round(float(del_agg["total_fees"] or 0.0), 2) if del_agg else 0.0
    action_count = int(db._conn.execute("SELECT COUNT(*) FROM sim_action_logs").fetchone()[0] or 0)

    total_pnl = round(total_equity - initial_cash, 2)
    total_pnl_pct = round(total_pnl / initial_cash * 100.0, 2) if initial_cash > 0 else 0.0
    win_rate_pct = round(win_count / sell_count * 100.0, 1) if sell_count > 0 else 0.0
    pos_ratio_pct = round(market_value / total_equity * 100.0, 1) if total_equity > 0 else 0.0

    return {
        "ok": True,
        "updated_at": now_s,
        "account": {
            "initial_cash": round(initial_cash, 2),
            "cash": round(cash, 2),
            "market_value": round(market_value, 2),
            "total_equity": total_equity,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
            "unrealized_pnl": round(total_unrealized, 2),
            "realized_pnl": realized_pnl,
            "total_fees": total_fees,
            "position_ratio_pct": pos_ratio_pct,
            "position_count": len(positions),
            "delivery_count": total_trades,
            "sell_trade_count": sell_count,
            "win_count": win_count,
            "win_rate_pct": win_rate_pct,
            "action_count": action_count,
        },
        "positions": positions,
    }


def list_deliveries(db: Database, *, side: str = "", code: str = "", limit: int = 200) -> dict[str, Any]:
    ensure_tables(db)
    safe_lim = max(1, min(int(limit or 200), 1000))
    clauses: list[str] = []
    params: list[Any] = []
    s = str(side or "").strip().upper()
    if s in ("BUY", "SELL"):
        clauses.append("side = ?")
        params.append(s)
    c = normalize_code(str(code or "")) if str(code or "").strip() else ""
    if c:
        clauses.append("code = ?")
        params.append(c)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(safe_lim)
    rows = db._conn.execute(
        f"SELECT * FROM sim_deliveries {where_sql} ORDER BY id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    items = [
        {
            "id": int(r["id"]),
            "created_at": str(r["created_at"]),
            "trade_date": str(r["trade_date"]),
            "code": str(r["code"]),
            "name": str(r["name"]),
            "is_etf": bool(r["is_etf"]),
            "side": str(r["side"]),
            "shares": int(r["shares"]),
            "price": float(r["price"]),
            "amount": float(r["amount"]),
            "commission": float(r["commission"]),
            "stamp_duty": float(r["stamp_duty"]),
            "total_fee": float(r["total_fee"]),
            "net_amount": float(r["net_amount"]),
            "realized_pnl": float(r["realized_pnl"]),
            "realized_pnl_pct": float(r["realized_pnl_pct"]),
            "trigger_type": str(r["trigger_type"]),
            "reason": str(r["reason"] or ""),
            "run_id": str(r["run_id"] or ""),
        }
        for r in rows
    ]
    return {"ok": True, "count": len(items), "items": items}


def export_deliveries_csv(db: Database) -> str:
    data = list_deliveries(db, limit=1000)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow([
        "交割单ID", "成交时间", "交易日期", "代码", "名称", "方向", "成交股数", "成交均价",
        "成交金额", "佣金", "印花税", "总费用", "净额", "已实现盈亏", "已实现盈亏%", "触发类型", "备注", "关联批次",
    ])
    for it in data["items"]:
        writer.writerow([
            it["id"], it["created_at"], it["trade_date"], it["code"], it["name"],
            "买入" if it["side"] == "BUY" else "卖出", it["shares"], it["price"],
            it["amount"], it["commission"], it["stamp_duty"], it["total_fee"], it["net_amount"],
            it["realized_pnl"], it["realized_pnl_pct"], it["trigger_type"], it["reason"], it["run_id"],
        ])
    return buf.getvalue()


def list_action_logs(db: Database, *, action_type: str = "", limit: int = 200) -> dict[str, Any]:
    ensure_tables(db)
    safe_lim = max(1, min(int(limit or 200), 1000))
    at = str(action_type or "").strip().upper()
    if at:
        rows = db._conn.execute(
            "SELECT * FROM sim_action_logs WHERE action_type = ? ORDER BY id DESC LIMIT ?",
            (at, safe_lim),
        ).fetchall()
    else:
        rows = db._conn.execute(
            "SELECT * FROM sim_action_logs ORDER BY id DESC LIMIT ?",
            (safe_lim,),
        ).fetchall()
    items = []
    for r in rows:
        try:
            detail = json.loads(str(r["detail_json"] or "{}"))
        except Exception:
            detail = {}
        items.append(
            {
                "id": int(r["id"]),
                "created_at": str(r["created_at"]),
                "action_type": str(r["action_type"]),
                "code": str(r["code"] or ""),
                "name": str(r["name"] or ""),
                "status": str(r["status"]),
                "summary": str(r["summary"]),
                "detail": detail,
                "run_id": str(r["run_id"] or ""),
            }
        )
    return {"ok": True, "count": len(items), "items": items}


def check_positions_for_auto_sell(
    db: Database,
    exit_rules: dict[str, Any],
    *,
    enforce_t1: bool = True,
    run_id: str = "",
    refresh_quotes: bool = True,
) -> dict[str, Any]:
    """根据止损、止盈、移动回撤与来源策略卖出信号自动执行模拟盘卖出。"""
    ensure_tables(db)
    dash = get_dashboard(db, refresh_quotes=refresh_quotes)
    positions = dash.get("positions") or []
    rules = exit_rules or {}

    sl_on = bool(rules.get("stop_loss_enabled", True))
    sl_pct = abs(_safe_float(rules.get("stop_loss_pct"), 6.0))
    tp_on = bool(rules.get("take_profit_enabled", True))
    tp_pct = abs(_safe_float(rules.get("take_profit_pct"), 15.0))
    ts_on = bool(rules.get("trailing_stop_enabled", True))
    ts_pct = abs(_safe_float(rules.get("trailing_stop_pct"), 5.0))
    st_on = bool(rules.get("strategy_sell_enabled", True))

    sold: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for p in positions:
        code = p["code"]
        name = p["name"]
        sellable = int(p["sellable_shares"]) if enforce_t1 else int(p["shares"])
        if sellable <= 0:
            skipped.append({"code": code, "name": name, "reason": "当日买入受 T+1 锁定"})
            continue

        pnl_pct = float(p["unrealized_pnl_pct"])
        dd_peak = float(p["drawdown_from_peak_pct"])
        trigger_type = ""
        reason = ""

        if sl_on and sl_pct > 0 and pnl_pct <= -sl_pct:
            trigger_type = "AUTO_STOP_LOSS"
            reason = f"触发止损：当前浮亏 {pnl_pct:.2f}% ≤ -{sl_pct:.2f}%"
        elif tp_on and tp_pct > 0 and pnl_pct >= tp_pct:
            trigger_type = "AUTO_TAKE_PROFIT"
            reason = f"触发止盈：当前浮盈 {pnl_pct:+.2f}% ≥ +{tp_pct:.2f}%"
        elif ts_on and ts_pct > 0 and p["last_price"] > 0 and p["peak_price"] > p["avg_cost"] and dd_peak >= ts_pct:
            trigger_type = "AUTO_TRAILING_STOP"
            reason = f"触发移动止盈/回撤：自高点 ¥{p['peak_price']} 回撤 {dd_peak:.2f}% ≥ {ts_pct:.2f}%"
        elif st_on and p.get("source_strategy"):
            strat_id = str(p["source_strategy"])
            if not strat_id.startswith("ai_"):
                try:
                    from . import strategy_library
                    kd = market.fetch_klines(db, code, period="1d", limit=120)
                    bars = kd.get("bars") or []
                    if len(bars) >= 35:
                        if strat_id in strategy_library.STRATEGY_MAP:
                            ev = strategy_library.evaluate_strategy(bars, strat_id)
                        elif strat_id in strategy_library.PRESET_COMPOSITE_MAP:
                            ev = strategy_library.evaluate_composite(bars, strategy_library.PRESET_COMPOSITE_MAP[strat_id])
                        else:
                            ev = None
                        if ev and ev.get("actions") and int(ev["actions"][-1]) == -1:
                            trigger_type = "AUTO_STRATEGY_SELL"
                            reason = f"来源策略 {strat_id} 最新 K 线触发卖出信号"
                except Exception:
                    pass

        if trigger_type:
            res = execute_sell(
                db, code, shares=sellable, price=p["last_price"],
                trigger_type=trigger_type, reason=reason, run_id=run_id, enforce_t1=enforce_t1,
            )
            if res.get("ok"):
                sold.append(res)
            else:
                skipped.append({"code": code, "name": name, "reason": res.get("error", "卖出失败")})

    if not sold and positions:
        log_action(db, "EXIT_CHECK", status="ok", summary=f"持仓风控检查完成：{len(positions)} 只持仓未触发自动卖出", detail={"checked": len(positions), "skipped": len(skipped)}, run_id=run_id)

    return {
        "ok": True,
        "checked": len(positions),
        "sold_count": len(sold),
        "sold": sold,
        "skipped": skipped,
        "checked_at": _now_str(),
    }


def auto_trade_from_smart_pick(
    db: Database,
    sim_picks: list[dict[str, Any]],
    cfg: dict[str, Any],
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """智能选股完成后：先检查持仓自动卖出，再按模拟盘入选名单自动买入。"""
    cap_cfg = (cfg or {}).get("capital") or {}
    exit_cfg = (cfg or {}).get("sim_exit_rules") or {}
    enforce_t1 = bool(cap_cfg.get("sim_enforce_t1", True))
    max_positions = max(1, int(_safe_float(cap_cfg.get("sim_max_positions"), 5)))

    sell_res = check_positions_for_auto_sell(db, exit_cfg, enforce_t1=enforce_t1, run_id=run_id, refresh_quotes=False)
    dash = get_dashboard(db, refresh_quotes=False)
    held_codes = {p["code"] for p in (dash.get("positions") or [])}

    buys: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for pick in (sim_picks or []):
        code = normalize_code(str(pick.get("code") or ""))
        name = str(pick.get("name") or code)
        if not code:
            continue
        if code in held_codes:
            skipped.append({"code": code, "name": name, "reason": "已在模拟盘持仓中"})
            continue
        if len(held_codes) >= max_positions:
            skipped.append({"code": code, "name": name, "reason": f"达到模拟盘最大持仓数 {max_positions} 只"})
            continue
        sh = int(_safe_float(pick.get("suggested_shares"), 0))
        if sh < 100:
            skipped.append({"code": code, "name": name, "reason": "建议股数不足 1 手"})
            continue
        res = execute_buy(
            db,
            code,
            sh,
            price=_safe_float(pick.get("price"), 0.0),
            name=name,
            is_etf=bool(pick.get("is_etf")),
            trigger_type="AUTO_SMART_PICK",
            reason=str(pick.get("ai_logic") or pick.get("reason") or "智能选股四步流水线自动买入")[:180],
            source_strategy=str(pick.get("primary_strategy_id") or ""),
            run_id=run_id,
            stop_loss_pct=_safe_float(exit_cfg.get("stop_loss_pct"), 0.0) if exit_cfg.get("stop_loss_enabled") else 0.0,
            take_profit_pct=_safe_float(exit_cfg.get("take_profit_pct"), 0.0) if exit_cfg.get("take_profit_enabled") else 0.0,
        )
        if res.get("ok"):
            held_codes.add(code)
            buys.append(res)
        else:
            skipped.append({"code": code, "name": name, "reason": res.get("error", "买入失败")})

    return {
        "ok": True,
        "run_id": run_id,
        "sells": sell_res.get("sold") or [],
        "buys": buys,
        "skipped": skipped,
        "summary": f"自动卖出 {len(sell_res.get('sold') or [])} 笔 · 自动买入 {len(buys)} 笔 · 跳过 {len(skipped)} 笔",
        "executed_at": _now_str(),
    }
