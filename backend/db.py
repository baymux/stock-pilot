# -*- coding: utf-8 -*-
from __future__ import annotations

"""SQLite 线程安全数据库封装。"""

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import (
    DB_PATH,
    DEFAULT_DATASOURCE_CONFIG,
    DEFAULT_INITIAL_CASH,
    DEFAULT_LLM_CONFIG,
    DEFAULT_RISK_CONFIG,
    DEFAULT_WATCHLIST,
    LEGACY_DEFAULT_CODES,
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


class Database:
    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    added_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS kline_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS account (
                    id INTEGER PRIMARY KEY,
                    initial_cash REAL NOT NULL,
                    cash REAL NOT NULL,
                    sim_date TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS positions (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    qty INTEGER NOT NULL,
                    locked_qty INTEGER NOT NULL DEFAULT 0,
                    avg_cost REAL NOT NULL,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    peak_price REAL NOT NULL DEFAULT 0,
                    bought_date TEXT NOT NULL,
                    plan_note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    sim_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    side TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    price REAL NOT NULL,
                    amount REAL NOT NULL,
                    fee REAL NOT NULL,
                    net_pnl REAL,
                    net_pnl_pct REAL,
                    signal_type TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    discipline_ok INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'manual'
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_reviews (
                    review_date TEXT PRIMARY KEY,
                    no_chase INTEGER NOT NULL DEFAULT 1,
                    no_dip INTEGER NOT NULL DEFAULT 1,
                    focus_codes TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS recommendations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    style TEXT NOT NULL DEFAULT 'short',
                    source TEXT NOT NULL DEFAULT 'screener',
                    entry_price REAL NOT NULL,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    target_price REAL NOT NULL DEFAULT 0,
                    hs300_entry REAL NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL DEFAULT '',
                    news_summary TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'tracking'
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS operation_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    plan_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    current_price REAL NOT NULL,
                    buy_low REAL NOT NULL,
                    buy_high REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    take_profit_1 REAL NOT NULL,
                    take_profit_2 REAL NOT NULL,
                    breakeven_trigger REAL NOT NULL,
                    budget_yuan REAL NOT NULL DEFAULT 0,
                    suggested_qty INTEGER NOT NULL DEFAULT 0,
                    scenario_low TEXT NOT NULL DEFAULT '',
                    scenario_flat TEXT NOT NULL DEFAULT '',
                    scenario_high TEXT NOT NULL DEFAULT '',
                    checklist_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    note TEXT NOT NULL DEFAULT ''
                )
                """
            )

            # 初始化默认自选池；若仍是未改动过的旧版 6 只默认码则平滑迁移为指数核心权重池
            wl_rows = cur.execute("SELECT code FROM watchlist").fetchall()
            existing_codes = {r["code"] for r in wl_rows}
            if len(existing_codes) == 0 or existing_codes == LEGACY_DEFAULT_CODES:
                cur.execute("DELETE FROM watchlist")
                ts = now_str()
                for item in DEFAULT_WATCHLIST:
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO watchlist(code, name, is_etf, note, added_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (item["code"], item["name"], int(item["is_etf"]), item["note"], ts),
                    )

            # 初始化模拟账户（仅首次）
            acc = cur.execute("SELECT id FROM account WHERE id = 1").fetchone()
            if acc is None:
                cur.execute(
                    """
                    INSERT INTO account(id, initial_cash, cash, sim_date, updated_at)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (DEFAULT_INITIAL_CASH, DEFAULT_INITIAL_CASH, today_str(), now_str()),
                )

            # 初始化风控配置
            cfg_row = cur.execute("SELECT value FROM kv_settings WHERE key = 'risk_config'").fetchone()
            if cfg_row is None:
                cur.execute(
                    "INSERT INTO kv_settings(key, value) VALUES ('risk_config', ?)",
                    (json.dumps(DEFAULT_RISK_CONFIG, ensure_ascii=False),),
                )

            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- 自选池 ----------
    def list_watchlist(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT code, name, is_etf, note, added_at FROM watchlist ORDER BY added_at ASC, code ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def add_watchlist(self, code: str, name: str, is_etf: bool | int, note: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO watchlist(code, name, is_etf, note, added_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,
                    is_etf=excluded.is_etf,
                    note=CASE WHEN excluded.note != '' THEN excluded.note ELSE watchlist.note END
                """,
                (code, name, int(bool(is_etf)), note, now_str()),
            )
            self._conn.commit()

    def remove_watchlist(self, code: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM watchlist WHERE code = ?", (code,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_watchlist_item(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT code, name, is_etf, note, added_at FROM watchlist WHERE code = ?",
                (code,),
            ).fetchone()
            return dict(row) if row else None

    def reset_watchlist_to_defaults(self) -> list[dict[str, Any]]:
        with self._lock:
            self._conn.execute("DELETE FROM watchlist")
            ts = now_str()
            for item in DEFAULT_WATCHLIST:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO watchlist(code, name, is_etf, note, added_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (item["code"], item["name"], int(item["is_etf"]), item["note"], ts),
                )
            self._conn.commit()
            return list(DEFAULT_WATCHLIST)

    # ---------- 每日复盘日记 ----------
    def get_daily_review(self, review_date: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM daily_reviews WHERE review_date = ?",
                (review_date,),
            ).fetchone()
            return dict(row) if row else None

    def save_daily_review(
        self,
        review_date: str,
        *,
        no_chase: bool | int = True,
        no_dip: bool | int = True,
        focus_codes: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            ts = now_str()
            self._conn.execute(
                """
                INSERT INTO daily_reviews(review_date, no_chase, no_dip, focus_codes, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(review_date) DO UPDATE SET
                    no_chase=excluded.no_chase,
                    no_dip=excluded.no_dip,
                    focus_codes=excluded.focus_codes,
                    note=excluded.note,
                    updated_at=excluded.updated_at
                """,
                (review_date, int(bool(no_chase)), int(bool(no_dip)), str(focus_codes or "").strip(), str(note or "").strip(), ts),
            )
            self._conn.commit()
            return self.get_daily_review(review_date) or {}

    def list_daily_reviews(self, limit: int = 14) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM daily_reviews ORDER BY review_date DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- K 线缓存 ----------
    def get_kline_cache(self, cache_key: str) -> tuple[dict[str, Any], float] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, updated_at FROM kline_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            return json.loads(row["payload"]), float(row["updated_at"])

    def set_kline_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO kline_cache(cache_key, payload, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (cache_key, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    # ---------- 配置 ----------
    def get_risk_config(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key = 'risk_config'").fetchone()
            cfg = dict(DEFAULT_RISK_CONFIG)
            if row:
                try:
                    loaded = json.loads(row["value"])
                    if isinstance(loaded, dict):
                        cfg.update(loaded)
                except Exception:
                    pass
            return cfg

    def save_risk_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_risk_config()
            for k, v in updates.items():
                if k in DEFAULT_RISK_CONFIG:
                    cfg[k] = v
            self._conn.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES ('risk_config', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (json.dumps(cfg, ensure_ascii=False),),
            )
            self._conn.commit()
            return cfg

    # ---------- 账户 / 持仓 / 委托 ----------
    def get_account(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, initial_cash, cash, sim_date, updated_at FROM account WHERE id = 1"
            ).fetchone()
            return dict(row)

    def update_account(self, cash: float, sim_date: str | None = None) -> None:
        with self._lock:
            if sim_date is None:
                self._conn.execute(
                    "UPDATE account SET cash = ?, updated_at = ? WHERE id = 1",
                    (round(cash, 2), now_str()),
                )
            else:
                self._conn.execute(
                    "UPDATE account SET cash = ?, sim_date = ?, updated_at = ? WHERE id = 1",
                    (round(cash, 2), sim_date, now_str()),
                )
            self._conn.commit()

    def list_positions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM positions WHERE qty > 0 ORDER BY updated_at DESC, code ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_position(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM positions WHERE code = ? AND qty > 0",
                (code,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_position(self, pos: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO positions(code, name, is_etf, qty, locked_qty, avg_cost, stop_loss, peak_price, bought_date, plan_note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,
                    is_etf=excluded.is_etf,
                    qty=excluded.qty,
                    locked_qty=excluded.locked_qty,
                    avg_cost=excluded.avg_cost,
                    stop_loss=excluded.stop_loss,
                    peak_price=excluded.peak_price,
                    bought_date=excluded.bought_date,
                    plan_note=excluded.plan_note,
                    updated_at=excluded.updated_at
                """,
                (
                    pos["code"],
                    pos["name"],
                    int(bool(pos["is_etf"])),
                    int(pos["qty"]),
                    int(pos.get("locked_qty", 0)),
                    round(float(pos["avg_cost"]), 4),
                    round(float(pos.get("stop_loss", 0)), 4),
                    round(float(pos.get("peak_price", 0)), 4),
                    pos["bought_date"],
                    pos.get("plan_note", ""),
                    now_str(),
                ),
            )
            self._conn.commit()

    def delete_position(self, code: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM positions WHERE code = ?", (code,))
            self._conn.commit()

    def unlock_all_positions(self) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE positions SET locked_qty = 0, updated_at = ?",
                (now_str(),),
            )
            self._conn.commit()

    def insert_order(self, order: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO orders(
                    created_at, sim_date, code, name, side, qty, price, amount, fee,
                    net_pnl, net_pnl_pct, signal_type, reason, discipline_ok, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.get("created_at", now_str()),
                    order["sim_date"],
                    order["code"],
                    order["name"],
                    order["side"].upper(),
                    int(order["qty"]),
                    round(float(order["price"]), 4),
                    round(float(order["amount"]), 2),
                    round(float(order["fee"]), 2),
                    None if order.get("net_pnl") is None else round(float(order["net_pnl"]), 2),
                    None if order.get("net_pnl_pct") is None else round(float(order["net_pnl_pct"]), 3),
                    order.get("signal_type", ""),
                    order.get("reason", ""),
                    int(bool(order.get("discipline_ok", 1))),
                    order.get("source", "manual"),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_orders(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_last_order_for_code(self, code: str, side: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            if side:
                row = self._conn.execute(
                    "SELECT * FROM orders WHERE code = ? AND side = ? ORDER BY id DESC LIMIT 1",
                    (code, side.upper()),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM orders WHERE code = ? ORDER BY id DESC LIMIT 1",
                    (code,),
                ).fetchone()
            return dict(row) if row else None

    def get_daily_realized_pnl(self, sim_date: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0) AS s FROM orders WHERE sim_date = ? AND side = 'SELL'",
                (sim_date,),
            ).fetchone()
            return float(row["s"]) if row else 0.0

    def reset_paper_account(self, initial_cash: float = DEFAULT_INITIAL_CASH) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM positions")
            self._conn.execute("DELETE FROM orders")
            self._conn.execute(
                "UPDATE account SET initial_cash = ?, cash = ?, sim_date = ?, updated_at = ? WHERE id = 1",
                (initial_cash, initial_cash, today_str(), now_str()),
            )
            self._conn.commit()

    # ---------- 推荐跟踪台账（仿 go-stock 推荐回测） ----------
    def add_recommendation(self, rec: dict[str, Any]) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO recommendations(
                    created_at, trade_date, code, name, is_etf, style, source,
                    entry_price, stop_loss, target_price, hs300_entry, reason, news_summary, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.get("created_at", now_str()),
                    rec.get("trade_date", today_str()),
                    str(rec["code"]),
                    str(rec.get("name") or rec["code"]),
                    int(bool(rec.get("is_etf", 0))),
                    str(rec.get("style") or "short"),
                    str(rec.get("source") or "screener"),
                    round(float(rec["entry_price"]), 4),
                    round(float(rec.get("stop_loss") or 0.0), 4),
                    round(float(rec.get("target_price") or 0.0), 4),
                    round(float(rec.get("hs300_entry") or 0.0), 4),
                    str(rec.get("reason") or ""),
                    str(rec.get("news_summary") or ""),
                    str(rec.get("status") or "tracking"),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_recommendations(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recommendations ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_recommendation(self, rec_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM recommendations WHERE id = ?", (int(rec_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- 大模型配置 ----------
    def get_llm_config(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key = 'llm_config'").fetchone()
            cfg = json.loads(json.dumps(DEFAULT_LLM_CONFIG))
            if row:
                try:
                    loaded = json.loads(row["value"])
                    if isinstance(loaded, dict):
                        for k, v in loaded.items():
                            if k == "prompts" and isinstance(v, dict):
                                cfg["prompts"] = dict(v)
                            elif k in cfg:
                                cfg[k] = v
                except Exception:
                    pass
            return cfg

    def save_llm_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_llm_config()
            for k in ("provider", "base_url", "model", "temperature", "timeout"):
                if k in updates and updates[k] is not None:
                    cfg[k] = updates[k]
            if "api_key" in updates:
                new_key = str(updates.get("api_key") or "").strip()
                # 防止前端提交脱敏占位符或留空误覆盖已有 Key
                if new_key and "***" not in new_key:
                    cfg["api_key"] = new_key
                elif updates.get("clear_api_key"):
                    cfg["api_key"] = ""
            if "prompts" in updates and isinstance(updates["prompts"], dict):
                merged = dict(cfg.get("prompts") or {})
                for pk, pv in updates["prompts"].items():
                    if pv is None or str(pv).strip() == "":
                        merged.pop(pk, None)
                    else:
                        merged[pk] = str(pv)
                cfg["prompts"] = merged
            self._conn.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES ('llm_config', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (json.dumps(cfg, ensure_ascii=False),),
            )
            self._conn.commit()
            return cfg

    # ---------- 增强数据源与通知推送配置 ----------
    def get_datasource_config(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key = 'datasource_config'").fetchone()
            cfg = dict(DEFAULT_DATASOURCE_CONFIG)
            if row:
                try:
                    loaded = json.loads(row["value"])
                    if isinstance(loaded, dict):
                        for k, v in loaded.items():
                            if k in cfg:
                                cfg[k] = v
                except Exception:
                    pass
            return cfg

    def save_datasource_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_datasource_config()
            secret_fields = ("tushare_token", "bocha_api_key", "tavily_api_key", "notify_webhook_url")
            for field in secret_fields:
                if field in updates:
                    val = str(updates.get(field) or "").strip()
                    if val and "***" not in val:
                        cfg[field] = val
                if updates.get(f"clear_{field}"):
                    cfg[field] = ""
            if "notify_type" in updates and updates["notify_type"] in ("feishu", "wecom", "dingtalk"):
                cfg["notify_type"] = str(updates["notify_type"])
            if "notify_enabled" in updates:
                cfg["notify_enabled"] = bool(updates["notify_enabled"])
            self._conn.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES ('datasource_config', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (json.dumps(cfg, ensure_ascii=False),),
            )
            self._conn.commit()
            return cfg

    # ---------- 盘前作战计划卡 ----------
    def _row_to_plan(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_etf"] = bool(d.get("is_etf"))
        try:
            d["checklist"] = json.loads(d.get("checklist_json") or "[]")
        except Exception:
            d["checklist"] = []
        return d

    def save_operation_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            code = str(plan["code"])
            plan_date = str(plan.get("plan_date") or today_str())
            checklist_json = json.dumps(plan.get("checklist") or [], ensure_ascii=False)
            ts = now_str()
            existing = self._conn.execute(
                "SELECT id FROM operation_plans WHERE code = ? AND plan_date = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                (code, plan_date),
            ).fetchone()
            vals = (
                ts,
                plan_date,
                code,
                str(plan.get("name") or code),
                int(bool(plan.get("is_etf", 0))),
                round(float(plan.get("current_price") or 0.0), 4),
                round(float(plan.get("buy_low") or 0.0), 4),
                round(float(plan.get("buy_high") or 0.0), 4),
                round(float(plan.get("stop_loss") or 0.0), 4),
                round(float(plan.get("take_profit_1") or 0.0), 4),
                round(float(plan.get("take_profit_2") or 0.0), 4),
                round(float(plan.get("breakeven_trigger") or 0.0), 4),
                round(float(plan.get("budget_yuan") or 0.0), 2),
                int(plan.get("suggested_qty") or 0),
                str(plan.get("scenario_low") or ""),
                str(plan.get("scenario_flat") or ""),
                str(plan.get("scenario_high") or ""),
                checklist_json,
                str(plan.get("status") or "active"),
                str(plan.get("note") or ""),
            )
            if existing:
                plan_id = int(existing["id"])
                self._conn.execute(
                    """
                    UPDATE operation_plans SET
                        created_at=?, plan_date=?, code=?, name=?, is_etf=?,
                        current_price=?, buy_low=?, buy_high=?, stop_loss=?,
                        take_profit_1=?, take_profit_2=?, breakeven_trigger=?,
                        budget_yuan=?, suggested_qty=?,
                        scenario_low=?, scenario_flat=?, scenario_high=?,
                        checklist_json=?, status=?, note=?
                    WHERE id=?
                    """,
                    (*vals, plan_id),
                )
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO operation_plans(
                        created_at, plan_date, code, name, is_etf,
                        current_price, buy_low, buy_high, stop_loss,
                        take_profit_1, take_profit_2, breakeven_trigger,
                        budget_yuan, suggested_qty,
                        scenario_low, scenario_flat, scenario_high,
                        checklist_json, status, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    vals,
                )
                plan_id = int(cur.lastrowid)
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM operation_plans WHERE id = ?", (plan_id,)).fetchone()
            return self._row_to_plan(row)

    def list_operation_plans(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM operation_plans WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM operation_plans ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._row_to_plan(r) for r in rows]

    def get_active_plan_for_code(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM operation_plans WHERE code = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                (str(code),),
            ).fetchone()
            return self._row_to_plan(row) if row else None

    def get_operation_plan_by_id(self, plan_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM operation_plans WHERE id = ?", (int(plan_id),)).fetchone()
            return self._row_to_plan(row) if row else None

    def update_operation_plan_status(self, plan_id: int, status: str) -> bool:
        if status not in ("active", "done", "cancelled"):
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE operation_plans SET status = ? WHERE id = ?",
                (status, int(plan_id)),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_operation_plan(self, plan_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM operation_plans WHERE id = ?", (int(plan_id),))
            self._conn.commit()
            return cur.rowcount > 0
