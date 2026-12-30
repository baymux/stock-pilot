# -*- coding: utf-8 -*-
from __future__ import annotations

"""SQLite 线程安全数据库封装。"""

import math
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import (
    DB_PATH,
    DEFAULT_DATASOURCE_CONFIG,
    DEFAULT_INITIAL_CASH,
    DEFAULT_LLM_CONFIG,
    DEFAULT_RISK_CONFIG,
    DEFAULT_WATCHLIST,
    LEGACY_DEFAULT_CODES,
    calc_fee,
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


SCHEMA_VERSION = 23

_REGISTRY_LOCK = threading.Lock()
_ACTIVE_DB_INSTANCES: dict[str, set[str]] = {}


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        # G17：探活异常/不可用时无法证明原进程已死，保守视为可能存活以防误回收 claimed 锁
        return True


class _ThreadLocalConnection:
    """Thread-local sqlite3.Connection proxy: each live thread owns an exclusive C handle.

    Prevents macOS libsqlite3 SIGSEGV (btreeEndTransaction / getAndInitPage) caused by
    sharing one sqlite3* across threads or finalizing cursors on a foreign thread during GC.
    Dead-thread connections are automatically pruned whenever a new thread connects.
    """

    __slots__ = ("_db_path", "_timeout", "_local", "_conns_lock", "_conns", "_closed")

    def __init__(self, db_path: str, timeout: float = 15.0):
        object.__setattr__(self, "_db_path", str(db_path))
        object.__setattr__(self, "_timeout", float(timeout))
        object.__setattr__(self, "_local", threading.local())
        object.__setattr__(self, "_conns_lock", threading.Lock())
        object.__setattr__(self, "_conns", {})
        object.__setattr__(self, "_closed", False)

    def _prune_dead_locked(self) -> None:
        conns = self._conns
        dead_ids = [tid for tid, (_conn, th) in conns.items() if not th.is_alive()]
        for tid in dead_ids:
            conn, _th = conns.pop(tid)
            try:
                conn.close()
            except Exception:
                pass

    def _get_raw(self) -> sqlite3.Connection:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        with self._conns_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            self._prune_dead_locked()
            # check_same_thread=False is used solely so dead-thread cleanup / close() can
            # safely close exited threads' handles; live threads never share a handle.
            conn = sqlite3.connect(self._db_path, check_same_thread=False, timeout=self._timeout)
            conn.row_factory = sqlite3.Row
            busy_ms = max(1000, int(self._timeout * 1000))
            conn.execute(f"PRAGMA busy_timeout={busy_ms};")
            conn.execute("PRAGMA synchronous=NORMAL;")
            self._local.conn = conn
            self._conns[threading.get_ident()] = (conn, threading.current_thread())
            return conn

    def active_connection_count(self) -> int:
        with self._conns_lock:
            self._prune_dead_locked()
            return len(self._conns)

    def execute(self, sql, parameters=()):
        return self._get_raw().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self._get_raw().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script):
        return self._get_raw().executescript(sql_script)

    def cursor(self, *args, **kwargs):
        return self._get_raw().cursor(*args, **kwargs)

    def commit(self):
        return self._get_raw().commit()

    def rollback(self):
        return self._get_raw().rollback()

    def close(self):
        cur_tid = threading.get_ident()
        with self._conns_lock:
            object.__setattr__(self, "_closed", True)
            if hasattr(self._local, "conn"):
                delattr(self._local, "conn")
            to_close: list[sqlite3.Connection] = []
            for tid in list(self._conns.keys()):
                conn, th = self._conns[tid]
                if tid == cur_tid or not th.is_alive():
                    self._conns.pop(tid, None)
                    to_close.append(conn)
        for conn in to_close:
            try:
                conn.close()
            except Exception:
                pass

    def backup(self, target, *args, **kwargs):
        raw_target = target._get_raw() if isinstance(target, _ThreadLocalConnection) else target
        return self._get_raw().backup(raw_target, *args, **kwargs)

    @property
    def in_transaction(self) -> bool:
        return self._get_raw().in_transaction

    def __enter__(self):
        self._get_raw().__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._get_raw().__exit__(exc_type, exc, tb)

    def __getattr__(self, name: str):
        return getattr(self._get_raw(), name)

    def __setattr__(self, name: str, value):
        if name in _ThreadLocalConnection.__slots__:
            object.__setattr__(self, name, value)
        else:
            setattr(self._get_raw(), name, value)


class Database:
    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._resolved_path = str(self.db_path.resolve())
        self._instance_id = f"{os.getpid()}:{uuid.uuid4().hex}"
        with _REGISTRY_LOCK:
            _ACTIVE_DB_INSTANCES.setdefault(self._resolved_path, set()).add(self._instance_id)
        self._lock = threading.RLock()
        self._tx_local = threading.local()
        try:
            self._conn = _ThreadLocalConnection(str(self.db_path), timeout=15.0)
            self._init_schema()
        except BaseException:
            self._unregister_instance()
            raise

    def _get_tx_depth(self) -> int:
        return int(getattr(self._tx_local, "depth", 0))

    def _set_tx_depth(self, val: int) -> None:
        self._tx_local.depth = max(0, int(val))

    @property
    def _tx_depth(self) -> int:
        return self._get_tx_depth()

    @_tx_depth.setter
    def _tx_depth(self, val: int) -> None:
        self._set_tx_depth(val)

    def _unregister_instance(self) -> None:
        with _REGISTRY_LOCK:
            s = _ACTIVE_DB_INSTANCES.get(self._resolved_path)
            if s is not None:
                s.discard(self._instance_id)
                if not s:
                    _ACTIVE_DB_INSTANCES.pop(self._resolved_path, None)

    def _commit_if_outer(self) -> None:
        with self._lock:
            if self._get_tx_depth() == 0:
                self._conn.commit()

    @contextmanager
    def transaction(self, *, immediate=False) -> Iterator[None]:
        """原子事务上下文：支持可重入嵌套，异常时整笔回滚。"""
        with self._lock:
            depth = self._get_tx_depth()
            if immediate and depth == 0 and not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            self._set_tx_depth(depth + 1)
            try:
                yield
            except BaseException:
                self._set_tx_depth(depth)
                if depth == 0:
                    self._conn.rollback()
                raise
            else:
                self._set_tx_depth(depth)
                if depth == 0:
                    self._conn.commit()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("""CREATE TABLE IF NOT EXISTS observations(
                id INTEGER PRIMARY KEY, topic TEXT NOT NULL, subject TEXT NOT NULL, at TEXT NOT NULL,
                seen TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
                UNIQUE(topic,subject,at,source,digest))""")
            cur.execute("CREATE INDEX IF NOT EXISTS observation_time ON observations(topic,at,id)")
            new_watchlist = not cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchlist'").fetchone()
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
                    session_id INTEGER NOT NULL DEFAULT 1,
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
                    remaining_buy_fee REAL,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    peak_price REAL NOT NULL DEFAULT 0,
                    bought_date TEXT NOT NULL,
                    plan_note TEXT NOT NULL DEFAULT '',
                    position_id TEXT NOT NULL DEFAULT '',
                    version INTEGER NOT NULL DEFAULT 1,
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
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_pick_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pick_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    style TEXT NOT NULL DEFAULT 'etf_rotation',
                    style_label TEXT NOT NULL DEFAULT '',
                    asset_type TEXT NOT NULL DEFAULT 'all',
                    budget_yuan REAL NOT NULL DEFAULT 0,
                    model_alias TEXT NOT NULL DEFAULT '',
                    model_name TEXT NOT NULL DEFAULT '',
                    market_regime TEXT NOT NULL DEFAULT '',
                    picks_json TEXT NOT NULL DEFAULT '[]',
                    content TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_holdings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    account_type TEXT NOT NULL DEFAULT 'real',
                    qty INTEGER NOT NULL,
                    avg_cost REAL NOT NULL,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    peak_price REAL NOT NULL DEFAULT 0,
                    bought_date TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS holding_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    holding_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    price REAL NOT NULL,
                    fee REAL NOT NULL DEFAULT 0,
                    net_pnl REAL,
                    reason TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS real_account (
                    id INTEGER PRIMARY KEY,
                    deposited_capital REAL NOT NULL,
                    cash REAL NOT NULL,
                    account_version INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS real_equity_snapshots (
                    snap_date TEXT PRIMARY KEY,
                    deposited_capital REAL NOT NULL,
                    cash REAL NOT NULL,
                    holdings_mv REAL NOT NULL,
                    total_assets REAL NOT NULL,
                    total_pnl REAL NOT NULL,
                    total_pnl_pct REAL NOT NULL,
                    position_ratio REAL NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS kol_watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL DEFAULT 'x',
                    handle TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    last_trust_score INTEGER NOT NULL DEFAULT 0,
                    last_verdict TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(platform, handle)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS kol_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kol_id INTEGER,
                    platform TEXT NOT NULL DEFAULT 'x',
                    handle TEXT NOT NULL,
                    post_id TEXT NOT NULL DEFAULT '',
                    post_time TEXT NOT NULL DEFAULT '',
                    post_url TEXT NOT NULL DEFAULT '',
                    post_text TEXT NOT NULL DEFAULT '',
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    claimed_stance TEXT NOT NULL DEFAULT 'BULL',
                    claimed_price REAL NOT NULL DEFAULT 0,
                    ref_price REAL NOT NULL DEFAULT 0,
                    hindsight_flag INTEGER NOT NULL DEFAULT 0,
                    trust_score INTEGER NOT NULL DEFAULT 50,
                    audit_summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_ai_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'diagnose',
                    verdict TEXT NOT NULL DEFAULT '',
                    confidence INTEGER NOT NULL DEFAULT 0,
                    price_at_time REAL NOT NULL DEFAULT 0,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS condition_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    order_type TEXT NOT NULL,
                    side TEXT NOT NULL,
                    trigger_price REAL NOT NULL DEFAULT 0,
                    trail_pct REAL NOT NULL DEFAULT 0,
                    peak_price REAL NOT NULL DEFAULT 0,
                    qty INTEGER NOT NULL DEFAULT 100,
                    stop_loss REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    note TEXT NOT NULL DEFAULT '',
                    last_price REAL NOT NULL DEFAULT 0,
                    triggered_at TEXT NOT NULL DEFAULT '',
                    result_msg TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'manual',
                    broker_mode TEXT NOT NULL DEFAULT 'paper',
                    session_id INTEGER NOT NULL DEFAULT 1,
                    pending_external_id TEXT NOT NULL DEFAULT '',
                    activated INTEGER NOT NULL DEFAULT 0,
                    activated_at TEXT NOT NULL DEFAULT '',
                    peak_at TEXT NOT NULL DEFAULT '',
                    position_id TEXT NOT NULL DEFAULT '',
                    attempt_no INTEGER NOT NULL DEFAULT 0,
                    claimed_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS autotrade_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event TEXT NOT NULL,
                    code TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'paper',
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS autotrade_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT UNIQUE NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'paper',
                    session_id INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'ok',
                    planned_count INTEGER NOT NULL DEFAULT 0,
                    ok_count INTEGER NOT NULL DEFAULT 0,
                    stale_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    signal_count INTEGER NOT NULL DEFAULT 0,
                    filled_count INTEGER NOT NULL DEFAULT 0,
                    blocked_count INTEGER NOT NULL DEFAULT 0,
                    failed_symbols_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_eval_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    signal_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    direction TEXT NOT NULL DEFAULT 'BULL',
                    entry_price REAL NOT NULL DEFAULT 0,
                    channel_group TEXT NOT NULL DEFAULT 'tech_only',
                    decision_status TEXT NOT NULL DEFAULT 'watch',
                    block_reason TEXT NOT NULL DEFAULT '',
                    strategy_version TEXT NOT NULL DEFAULT 'v1.6',
                    model_version TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL DEFAULT '',
                    discovery_lag_min REAL,
                    api_cost_est REAL NOT NULL DEFAULT 0,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS order_intents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    intent_key TEXT UNIQUE NOT NULL,
                    broker_mode TEXT NOT NULL DEFAULT 'paper',
                    session_id INTEGER NOT NULL DEFAULT 1,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    side TEXT NOT NULL,
                    strategy TEXT NOT NULL DEFAULT '',
                    signal_date TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 0,
                    filled_qty INTEGER NOT NULL DEFAULT 0,
                    remaining_qty INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    external_order_id TEXT NOT NULL DEFAULT '',
                    condition_order_id INTEGER,
                    est_amount REAL NOT NULL DEFAULT 0,
                    account_version INTEGER NOT NULL DEFAULT 0,
                    result_msg TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS api_usage_daily (
                    usage_date TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    call_count INTEGER NOT NULL DEFAULT 0,
                    est_cost_cny REAL NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (usage_date, channel_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS alert_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    source_kind TEXT NOT NULL DEFAULT 'system',
                    code TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL DEFAULT '',
                    rule_name TEXT NOT NULL DEFAULT '',
                    severity TEXT NOT NULL DEFAULT 'info',
                    state TEXT NOT NULL DEFAULT 'triggered',
                    price REAL,
                    ref_price REAL,
                    peak_price REAL,
                    quote_time TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    delivered INTEGER NOT NULL DEFAULT 0,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_events_created ON alert_events(id DESC)"
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    raw_prompt TEXT NOT NULL DEFAULT '',
                    conditions_json TEXT NOT NULL DEFAULT '[]',
                    scope TEXT NOT NULL DEFAULT 'all',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES ('schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (str(SCHEMA_VERSION),),
            )

            cur.execute("""CREATE TABLE IF NOT EXISTS review_journal (
                id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL,
                ref TEXT NOT NULL, payload TEXT NOT NULL)""")
            cur.execute("CREATE INDEX IF NOT EXISTS review_ref ON review_journal(kind, ref)")
            cur.execute("""CREATE TABLE IF NOT EXISTS policy_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                pub_date TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_policy_news_date ON policy_news(pub_date DESC, id DESC)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_policy_news_source ON policy_news(source, pub_date DESC)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS fund_flow_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                net_inflow REAL NOT NULL DEFAULT 0,
                change_pct REAL,
                snap_date TEXT NOT NULL,
                snap_time TEXT NOT NULL,
                UNIQUE(kind, code, snap_date, snap_time))""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_ff_kind_date_time ON fund_flow_snapshots(kind, snap_date, snap_time)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_ff_kind_code_date ON fund_flow_snapshots(kind, code, snap_date, snap_time)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS prompt_stock_picks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                prompt_key TEXT NOT NULL,
                prompt_label TEXT NOT NULL,
                prompt_category TEXT NOT NULL DEFAULT '',
                prompt_style TEXT NOT NULL DEFAULT '',
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                recommended_at TEXT NOT NULL,
                snapshot_at TEXT NOT NULL DEFAULT '',
                rec_price REAL NOT NULL DEFAULT 0,
                basis TEXT NOT NULL DEFAULT '',
                conclusion TEXT NOT NULL DEFAULT '',
                risks_json TEXT NOT NULL DEFAULT '[]',
                model_name TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                prune_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(job_id, code))""")
            pk_cols = {r["name"] for r in cur.execute("PRAGMA table_info(prompt_stock_picks)").fetchall()}
            if "status" not in pk_cols:
                cur.execute("ALTER TABLE prompt_stock_picks ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            if "prune_reason" not in pk_cols:
                cur.execute("ALTER TABLE prompt_stock_picks ADD COLUMN prune_reason TEXT NOT NULL DEFAULT ''")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_prompt_picks_time ON prompt_stock_picks(recommended_at DESC, id DESC)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_prompt_picks_prompt ON prompt_stock_picks(prompt_key, recommended_at DESC)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS custom_prompts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prompt_key TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'pick',
                category TEXT NOT NULL DEFAULT '多维综合',
                group_key TEXT NOT NULL DEFAULT 'multi',
                style TEXT NOT NULL DEFAULT 'balanced',
                purpose TEXT NOT NULL DEFAULT '',
                guide TEXT NOT NULL,
                requires_symbol INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_custom_prompts_updated ON custom_prompts(updated_at DESC, id DESC)""")
            cp_cols = {r["name"] for r in cur.execute("PRAGMA table_info(custom_prompts)").fetchall()}
            if "requires_symbol" not in cp_cols:
                cur.execute("ALTER TABLE custom_prompts ADD COLUMN requires_symbol INTEGER NOT NULL DEFAULT 0")
            cur.execute("""CREATE TABLE IF NOT EXISTS prompt_analysis_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL DEFAULT '',
                prompt_key TEXT NOT NULL,
                prompt_label TEXT NOT NULL DEFAULT '',
                prompt_category TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL DEFAULT 'market_analysis',
                target_code TEXT NOT NULL DEFAULT '',
                target_name TEXT NOT NULL DEFAULT '',
                analyzed_at TEXT NOT NULL,
                model_summary TEXT NOT NULL DEFAULT '',
                consensus_label TEXT NOT NULL DEFAULT '',
                consensus_summary TEXT NOT NULL DEFAULT '',
                stance TEXT NOT NULL DEFAULT '',
                data_summary TEXT NOT NULL DEFAULT '',
                report_markdown TEXT NOT NULL DEFAULT '',
                model_results_json TEXT NOT NULL DEFAULT '[]',
                cross_validation_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_prompt_analysis_at ON prompt_analysis_records(analyzed_at DESC, id DESC)""")
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_prompt_analysis_prompt ON prompt_analysis_records(prompt_key, analyzed_at DESC)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS manual_receipts (
                request_id TEXT PRIMARY KEY, payload TEXT NOT NULL, result TEXT NOT NULL)""")
            log_cols = {r["name"] for r in cur.execute("PRAGMA table_info(holding_logs)")}
            for col, spec in (("plan_id", "INTEGER"), ("buy_fee_part", "REAL"), ("filled_at", "TEXT"),
                              ("source_kind", "TEXT DEFAULT 'manual'"), ("principal_part", "REAL")):
                if col not in log_cols:
                    cur.execute(f"ALTER TABLE holding_logs ADD COLUMN {col} {spec}")

            # 兼容旧库平滑增量迁移（v1.2.1）
            acc_cols = {r["name"] for r in cur.execute("PRAGMA table_info(account)").fetchall()}
            if "session_id" not in acc_cols:
                cur.execute("ALTER TABLE account ADD COLUMN session_id INTEGER NOT NULL DEFAULT 1")

            pos_cols = {r["name"] for r in cur.execute("PRAGMA table_info(positions)").fetchall()}
            if "remaining_buy_fee" not in pos_cols:
                cur.execute("ALTER TABLE positions ADD COLUMN remaining_buy_fee REAL")
            if "position_id" not in pos_cols:
                cur.execute("ALTER TABLE positions ADD COLUMN position_id TEXT NOT NULL DEFAULT ''")
            if "version" not in pos_cols:
                cur.execute("ALTER TABLE positions ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
            cur.execute(
                "UPDATE positions SET position_id = 'pos_legacy_' || code WHERE (position_id IS NULL OR position_id = '') AND qty > 0"
            )

            cond_cols = {r["name"] for r in cur.execute("PRAGMA table_info(condition_orders)").fetchall()}
            if "broker_mode" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN broker_mode TEXT NOT NULL DEFAULT 'paper'")
            if "session_id" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN session_id INTEGER NOT NULL DEFAULT 1")
            if "pending_external_id" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN pending_external_id TEXT NOT NULL DEFAULT ''")
            if "filled_qty" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN filled_qty INTEGER NOT NULL DEFAULT 0")
            if "remaining_qty" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN remaining_qty INTEGER NOT NULL DEFAULT 0")
            if "activated" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN activated INTEGER NOT NULL DEFAULT 0")
            if "activated_at" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN activated_at TEXT NOT NULL DEFAULT ''")
            if "peak_at" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN peak_at TEXT NOT NULL DEFAULT ''")
            if "position_id" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN position_id TEXT NOT NULL DEFAULT ''")
            if "attempt_no" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN attempt_no INTEGER NOT NULL DEFAULT 0")
            if "claimed_by" not in cond_cols:
                cur.execute("ALTER TABLE condition_orders ADD COLUMN claimed_by TEXT NOT NULL DEFAULT ''")

            racc_cols = {r["name"] for r in cur.execute("PRAGMA table_info(real_account)").fetchall()}
            if "account_version" not in racc_cols:
                cur.execute("ALTER TABLE real_account ADD COLUMN account_version INTEGER NOT NULL DEFAULT 1")

            intent_cols = {r["name"] for r in cur.execute("PRAGMA table_info(order_intents)").fetchall()}
            if "est_amount" not in intent_cols:
                cur.execute("ALTER TABLE order_intents ADD COLUMN est_amount REAL NOT NULL DEFAULT 0")
            if "account_version" not in intent_cols:
                cur.execute("ALTER TABLE order_intents ADD COLUMN account_version INTEGER NOT NULL DEFAULT 0")

            plan_cols = {r["name"] for r in cur.execute("PRAGMA table_info(operation_plans)").fetchall()}
            if "allow_new_buy" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN allow_new_buy INTEGER NOT NULL DEFAULT 0")
            if "buy_blocked_reason" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN buy_blocked_reason TEXT NOT NULL DEFAULT ''")
            if "daily_action" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN daily_action TEXT NOT NULL DEFAULT ''")
            if "daily_badge" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN daily_badge TEXT NOT NULL DEFAULT ''")
            if "quote_freshness_json" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN quote_freshness_json TEXT NOT NULL DEFAULT '{}'")

            if "creation_json" not in plan_cols:
                cur.execute("ALTER TABLE operation_plans ADD COLUMN creation_json TEXT NOT NULL DEFAULT '{}'")
            if "verified_version" not in {r["name"] for r in cur.execute("PRAGMA table_info(custom_rules)")}:
                cur.execute("ALTER TABLE custom_rules ADD COLUMN verified_version INTEGER NOT NULL DEFAULT 0")
                cur.execute("UPDATE custom_rules SET enabled=0")
            if "audit_json" not in {r["name"] for r in cur.execute("PRAGMA table_info(ai_pick_history)")}:
                cur.execute("ALTER TABLE ai_pick_history ADD COLUMN audit_json TEXT NOT NULL DEFAULT '{}'")
            cur.execute("""CREATE TABLE IF NOT EXISTS alert_deliveries(
                event_id INTEGER, channel TEXT, attempts INTEGER DEFAULT 0, last_error TEXT,
                next_try REAL, delivered_at TEXT, PRIMARY KEY(event_id, channel))""")

            # M01：升级前缺少峰值实测时间证据的活动回落止盈单，一律暂停自动执行并标为待复核（保留原 peak_price 供查看）
            cur.execute(
                """
                UPDATE condition_orders
                SET status = 'needs_review',
                    result_msg = '旧版本升级迁移：缺少峰值实测时间证据，已暂停自动执行并标记待复核（请核对激活价与原峰值）'
                WHERE order_type = 'TRAIL_PROFIT' AND status = 'active'
                  AND (peak_at IS NULL OR peak_at = '') AND peak_price > 0
                """
            )
            # E03 / F01 / F07：仅回收“所属连接已关闭或所属进程已退出”的孤立 claimed 条件单，
            # 严禁第二连接启动时抢夺活跃连接持有的锁（F01）；且只检查当前轮次意图或未终结在途意图（F07）。
            claimed_rows = cur.execute(
                "SELECT id, broker_mode, session_id, side, attempt_no, claimed_by FROM condition_orders WHERE status = 'claimed'"
            ).fetchall()
            if claimed_rows:
                with _REGISTRY_LOCK:
                    live_ids = set(_ACTIVE_DB_INSTANCES.get(self._resolved_path, set()))
                my_pid = os.getpid()
                for crow in claimed_rows:
                    owner = str(crow["claimed_by"] or "").strip()
                    if owner:
                        if owner in live_ids:
                            # 同一进程内另一个仍打开的 Database 实例持有该认领锁，绝不回收
                            continue
                        if ":" in owner:
                            pid_part = owner.split(":", 1)[0]
                            if pid_part.isdigit():
                                owner_pid = int(pid_part)
                                if owner_pid != my_pid and _is_pid_alive(owner_pid):
                                    # 其他仍在运行的进程持有该认领锁，绝不回收
                                    continue
                    cid = int(crow["id"])
                    bmode = str(crow["broker_mode"] or "paper").lower()
                    esess = 0 if bmode == "qmt" else int(crow["session_id"] or 1)
                    cside = str(crow["side"] or "BUY").upper()
                    cattempt = int(crow["attempt_no"] or 0)
                    cur_ikey = f"cond:{bmode}:{esess}:{cid}:{cside}:a{cattempt}"
                    has_cur_or_inflight = cur.execute(
                        """
                        SELECT 1 FROM order_intents
                        WHERE intent_key = ?
                           OR (condition_order_id = ? AND status IN ('pending', 'submitted', 'partial', 'uncertain'))
                        LIMIT 1
                        """,
                        (cur_ikey, cid),
                    ).fetchone()
                    if has_cur_or_inflight:
                        cur.execute(
                            """
                            UPDATE condition_orders
                            SET status = 'uncertain', claimed_by = '',
                                result_msg = '启动恢复：认领后当前轮次或存在未终结委托意图，已冻结待核对'
                            WHERE id = ? AND status = 'claimed'
                            """,
                            (cid,),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE condition_orders
                            SET status = 'active', claimed_by = '',
                                result_msg = '启动恢复：认领后未生成当前轮次委托意图（确认未发送），已恢复待触发'
                            WHERE id = ? AND status = 'claimed'
                            """,
                            (cid,),
                        )

            # 初始化默认自选池；若仍是未改动过的旧版 6 只默认码则平滑迁移为指数核心权重池
            wl_rows = cur.execute("SELECT code FROM watchlist").fetchall()
            existing_codes = {r["code"] for r in wl_rows}
            # 已清空的自选必须在重启后仍为空。旧版默认池只迁移一次。
            if new_watchlist or (existing_codes == LEGACY_DEFAULT_CODES and not self.read_state("watch:auto")):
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
            else:
                # v7.0 一次性幂等迁移：解除旧版写死的买卖纪律与资金硬门槛（保留 API Key/自选/持仓/账务）
                mig_key = "migration:v700_clear_legacy_rules"
                mig_done = cur.execute("SELECT value FROM kv_settings WHERE key = ?", (mig_key,)).fetchone()
                if mig_done is None:
                    try:
                        loaded_cfg = json.loads(cfg_row["value"]) if cfg_row["value"] else {}
                    except Exception:
                        loaded_cfg = {}
                    if isinstance(loaded_cfg, dict):
                        for k_reset in (
                            "enforce_gate",
                            "max_single_pos_pct",
                            "max_single_order_yuan",
                            "max_daily_loss_pct",
                            "duplicate_cooldown_sec",
                            "auto_attach_conditions",
                            "watch_auto_affordable_only",
                            "watch_auto_from_selection",
                            "default_stop_loss_pct",
                            "min_take_profit_pct",
                            "trail_drawdown_pct",
                            "breakeven_trigger_pct",
                        ):
                            loaded_cfg[k_reset] = DEFAULT_RISK_CONFIG[k_reset]
                        cur.execute(
                            "INSERT INTO kv_settings(key, value) VALUES ('risk_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (json.dumps(loaded_cfg, ensure_ascii=False),),
                        )
                    cur.execute(
                        "INSERT INTO kv_settings(key, value) VALUES (?, '1') ON CONFLICT(key) DO UPDATE SET value='1'",
                        (mig_key,),
                    )

            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._unregister_instance()
            self._conn.close()

    # ---------- 自选池 ----------
    def list_watchlist(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT code, name, is_etf, note, added_at FROM watchlist ORDER BY added_at ASC, code ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def fill_watch_name(self, code, name):
        with self._lock:
            self._conn.execute("UPDATE watchlist SET name=? WHERE code=? AND name=code", (name, code))
            self._commit_if_outer()

    def _manual_watch_edit(self, code, removed):
        from .calendar_cn import now_cn
        state = self.read_state("watch:auto")
        state.setdefault("managed", {}).pop(code, None)
        state.get("ranked", {}).pop(code,None)
        excluded = state.setdefault("excluded", {})
        if removed:
            excluded[code] = str(now_cn().date())
        else:
            excluded.pop(code, None)
        self.save_state("watch:auto", state)

    def add_watchlist(self, code: str, name: str, is_etf: bool | int, note: str = "", *, automatic=False) -> None:
        with self.transaction(immediate=True):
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
            if not automatic:
                self._manual_watch_edit(code, False)

    def remove_watchlist(self, code: str, *, automatic=False) -> bool:
        with self.transaction(immediate=True):
            cur = self._conn.execute("DELETE FROM watchlist WHERE code = ?", (code,))
            if not automatic and cur.rowcount:
                self._manual_watch_edit(code, True)
            return cur.rowcount > 0

    def get_watchlist_item(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT code, name, is_etf, note, added_at FROM watchlist WHERE code = ?",
                (code,),
            ).fetchone()
            return dict(row) if row else None

    def reset_watchlist_to_defaults(self) -> list[dict[str, Any]]:
        with self.transaction(immediate=True):
            self.save_state("watch:auto", {"managed": {}, "excluded": {}})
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
            self._commit_if_outer()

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
            self._commit_if_outer()
            return cfg

    # ---------- 账户 / 持仓 / 委托 ----------
    def get_account(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, initial_cash, cash, sim_date, COALESCE(session_id, 1) AS session_id, updated_at FROM account WHERE id = 1"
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
            self._commit_if_outer()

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
        rem_fee_raw = pos.get("remaining_buy_fee")
        rem_fee_val = None if rem_fee_raw is None else round(max(0.0, float(rem_fee_raw)), 2)
        pos_id = str(pos.get("position_id") or "")
        pos_ver = max(1, int(pos.get("version") or 1))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO positions(code, name, is_etf, qty, locked_qty, avg_cost, remaining_buy_fee, stop_loss, peak_price, bought_date, plan_note, position_id, version, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,
                    is_etf=excluded.is_etf,
                    qty=excluded.qty,
                    locked_qty=excluded.locked_qty,
                    avg_cost=excluded.avg_cost,
                    remaining_buy_fee=excluded.remaining_buy_fee,
                    stop_loss=excluded.stop_loss,
                    peak_price=excluded.peak_price,
                    bought_date=excluded.bought_date,
                    plan_note=excluded.plan_note,
                    position_id=CASE WHEN excluded.position_id != '' THEN excluded.position_id ELSE positions.position_id END,
                    version=excluded.version,
                    updated_at=excluded.updated_at
                """,
                (
                    pos["code"],
                    pos["name"],
                    int(bool(pos["is_etf"])),
                    int(pos["qty"]),
                    int(pos.get("locked_qty", 0)),
                    round(float(pos["avg_cost"]), 4),
                    rem_fee_val,
                    round(float(pos.get("stop_loss", 0)), 4),
                    round(float(pos.get("peak_price", 0)), 4),
                    pos["bought_date"],
                    pos.get("plan_note", ""),
                    pos_id,
                    pos_ver,
                    now_str(),
                ),
            )
            self._commit_if_outer()

    def delete_position(self, code: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM positions WHERE code = ?", (code,))
            self._commit_if_outer()

    def unlock_all_positions(self) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE positions SET locked_qty = 0, updated_at = ?",
                (now_str(),),
            )
            self._commit_if_outer()

    def update_position_peak_if_session(
        self,
        code: str,
        peak_price: float,
        expected_session_id: int,
        *,
        expected_position_id: str | None = None,
    ) -> bool:
        """仅当模拟周期（及可选持仓代次）匹配且持仓仍存在时抬高最高价峰值，绝不新增/复活已清空持仓。"""
        with self._lock:
            if expected_position_id:
                cur = self._conn.execute(
                    """
                    UPDATE positions
                    SET peak_price = MAX(peak_price, ?), updated_at = ?
                    WHERE code = ? AND qty > 0 AND position_id = ?
                      AND EXISTS (SELECT 1 FROM account WHERE id = 1 AND session_id = ?)
                    """,
                    (round(float(peak_price), 4), now_str(), str(code).strip(), str(expected_position_id), int(expected_session_id)),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE positions
                    SET peak_price = MAX(peak_price, ?), updated_at = ?
                    WHERE code = ? AND qty > 0
                      AND EXISTS (SELECT 1 FROM account WHERE id = 1 AND session_id = ?)
                    """,
                    (round(float(peak_price), 4), now_str(), str(code).strip(), int(expected_session_id)),
                )
            self._commit_if_outer()
            return cur.rowcount > 0

    def update_position_stop_loss_if_session(
        self,
        code: str,
        stop_loss: float,
        peak_price: float,
        expected_session_id: int,
        *,
        expected_position_id: str | None = None,
    ) -> bool:
        """仅当模拟周期（及可选持仓代次）匹配且持仓仍存在时抬升保本止损线，绝不新增/复活已清空持仓。"""
        with self._lock:
            if expected_position_id:
                cur = self._conn.execute(
                    """
                    UPDATE positions
                    SET stop_loss = ?, peak_price = MAX(peak_price, ?), updated_at = ?
                    WHERE code = ? AND qty > 0 AND position_id = ?
                      AND EXISTS (SELECT 1 FROM account WHERE id = 1 AND session_id = ?)
                    """,
                    (
                        round(float(stop_loss), 4),
                        round(float(peak_price), 4),
                        now_str(),
                        str(code).strip(),
                        str(expected_position_id),
                        int(expected_session_id),
                    ),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE positions
                    SET stop_loss = ?, peak_price = MAX(peak_price, ?), updated_at = ?
                    WHERE code = ? AND qty > 0
                      AND EXISTS (SELECT 1 FROM account WHERE id = 1 AND session_id = ?)
                    """,
                    (
                        round(float(stop_loss), 4),
                        round(float(peak_price), 4),
                        now_str(),
                        str(code).strip(),
                        int(expected_session_id),
                    ),
                )
            self._commit_if_outer()
            return cur.rowcount > 0

    def cancel_position_protection_orders(self, code: str, position_id: str) -> int:
        """清仓时自动撤销属于该持仓代次（或旧无代次自动挂载）的活动卖出保护单。"""
        c = str(code or "").strip()
        pid = str(position_id or "").strip()
        with self._lock:
            if pid:
                cur = self._conn.execute(
                    """
                    UPDATE condition_orders
                    SET status = 'cancelled', result_msg = '对应持仓已清仓，保护单自动撤销', updated_at = ?
                    WHERE broker_mode = 'paper' AND code = ? AND side = 'SELL'
                      AND status IN ('active', 'needs_review')
                      AND (position_id = ? OR ((position_id IS NULL OR position_id = '') AND source = 'auto_attach'))
                    """,
                    (now_str(), c, pid),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE condition_orders
                    SET status = 'cancelled', result_msg = '对应持仓已清仓，保护单自动撤销', updated_at = ?
                    WHERE broker_mode = 'paper' AND code = ? AND side = 'SELL'
                      AND status IN ('active', 'needs_review') AND source = 'auto_attach'
                    """,
                    (now_str(), c),
                )
            self._commit_if_outer()
            return int(cur.rowcount)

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
            self._commit_if_outer()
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

    def get_real_daily_realized_pnl(self, trade_date: str) -> float:
        """实盘/QMT 独立当日已实现盈亏（仅统计实盘持仓流水，绝不混入模拟盘 orders：G20）。"""
        d_str = str(trade_date or today_str())[:10]
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(l.net_pnl), 0) AS s
                FROM holding_logs l
                JOIN user_holdings h ON h.id = l.holding_id
                WHERE h.account_type = 'real' AND l.trade_date = ? AND l.net_pnl IS NOT NULL
                """,
                (d_str,),
            ).fetchone()
            return float(row["s"]) if row else 0.0

    def reset_paper_account(self, initial_cash: float = DEFAULT_INITIAL_CASH) -> None:
        ts = now_str()
        with self.transaction():
            self._conn.execute("DELETE FROM positions")
            self._conn.execute("DELETE FROM orders")
            self._conn.execute(
                """
                UPDATE account
                SET initial_cash = ?, cash = ?, sim_date = ?, session_id = COALESCE(session_id, 1) + 1, updated_at = ?
                WHERE id = 1
                """,
                (initial_cash, initial_cash, today_str(), ts),
            )
            # 归档旧模拟周期所有未终结条件单及执行意图，避免重置后被错误执行（绝不影响 QMT）
            self._conn.execute(
                """
                UPDATE condition_orders
                SET status = 'archived', result_msg = '模拟盘本金已重置，旧周期条件单已自动归档', updated_at = ?
                WHERE broker_mode = 'paper' AND status IN ('active', 'claimed', 'submitted', 'partial', 'uncertain')
                """,
                (ts,),
            )
            self._conn.execute(
                """
                UPDATE order_intents
                SET status = 'archived', result_msg = '模拟盘本金已重置，旧周期意图已归档', updated_at = ?
                WHERE broker_mode = 'paper' AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                """,
                (ts,),
            )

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

    # ---------- 大模型配置（v0.5 支持多模型 + 无缝迁移旧版单模型 Key） ----------
    def _sync_active_model_top_level(self, cfg: dict[str, Any]) -> dict[str, Any]:
        models = cfg.get("models") or []
        active_id = str(cfg.get("active_model_id") or "")
        active = next((m for m in models if m.get("id") == active_id), None)
        if active is None and models:
            active = models[0]
            cfg["active_model_id"] = active["id"]
        if active:
            cfg["provider"] = active.get("provider", cfg.get("provider", "deepseek"))
            cfg["base_url"] = active.get("base_url", "")
            cfg["api_key"] = active.get("api_key", "")
            cfg["model"] = active.get("model", "")
            cfg["temperature"] = active.get("temperature", 0.3)
            cfg["timeout"] = active.get("timeout", 60)
        return cfg

    def get_llm_config(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key = 'llm_config'").fetchone()
            cfg = json.loads(json.dumps(DEFAULT_LLM_CONFIG))
            cfg["models"] = []
            cfg["active_model_id"] = ""
            cfg["role_routing"] = {"fast_model_id": "", "deep_model_id": "", "bear_model_id": ""}
            if row:
                try:
                    loaded = json.loads(row["value"])
                    if isinstance(loaded, dict):
                        for k, v in loaded.items():
                            if k == "prompts" and isinstance(v, dict):
                                cfg["prompts"] = dict(v)
                            elif k == "models" and isinstance(v, list):
                                cfg["models"] = [dict(m) for m in v if isinstance(m, dict)]
                            elif k == "role_routing" and isinstance(v, dict):
                                rr = dict(cfg["role_routing"])
                                for rk in rr:
                                    if rk in v:
                                        rr[rk] = str(v[rk] or "")
                                cfg["role_routing"] = rr
                            elif k == "active_model_id":
                                cfg["active_model_id"] = str(v or "")
                            elif k in cfg:
                                cfg[k] = v
                except Exception:
                    pass
            # 平滑迁移：如果旧版顶层已有 api_key 或选择了 ollama，但 models 列表为空，自动转成第 1 条模型
            if not cfg["models"] and (cfg.get("api_key") or cfg.get("provider") == "ollama"):
                legacy_alias = f"{cfg.get('provider', 'default')} · {cfg.get('model', 'model')}"
                cfg["models"] = [
                    {
                        "id": "default",
                        "alias": legacy_alias,
                        "provider": cfg.get("provider", "deepseek"),
                        "base_url": cfg.get("base_url", ""),
                        "api_key": cfg.get("api_key", ""),
                        "model": cfg.get("model", ""),
                        "temperature": float(cfg.get("temperature", 0.3)),
                        "timeout": int(cfg.get("timeout", 60)),
                    }
                ]
                cfg["active_model_id"] = "default"
            return self._sync_active_model_top_level(cfg)

    def _write_llm_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        from .credentials import model_key
        with self._lock:
            self._sync_active_model_top_level(cfg)
            current = {m["id"]: model_key(m) for m in cfg.get("models", [])}
            for old in self.get_llm_config().get("models", []):
                if current.get(old["id"]) != model_key(old):
                    self._conn.execute("DELETE FROM kv_settings WHERE key=?", ("health:model:"+old["id"],))
            self._conn.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES ('llm_config', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (json.dumps(cfg, ensure_ascii=False),),
            )
            self._conn.commit()
            return cfg

    def save_llm_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_llm_config()
            if "prompts" in updates and isinstance(updates["prompts"], dict):
                merged = dict(cfg.get("prompts") or {})
                for pk, pv in updates["prompts"].items():
                    if pv is None or str(pv).strip() == "":
                        merged.pop(pk, None)
                    else:
                        merged[pk] = str(pv)
                cfg["prompts"] = merged
            # 若同时更新了顶层连接字段（兼容旧前端/脚本），同步到当前激活模型
            has_conn = any(k in updates for k in ("provider", "base_url", "model", "api_key", "clear_api_key"))
            if has_conn:
                for k in ("provider", "base_url", "model", "temperature", "timeout"):
                    if k in updates and updates[k] is not None:
                        cfg[k] = updates[k]
                if "api_key" in updates:
                    new_key = str(updates.get("api_key") or "").strip()
                    if new_key and "***" not in new_key:
                        cfg["api_key"] = new_key
                    elif updates.get("clear_api_key"):
                        cfg["api_key"] = ""
                models = list(cfg.get("models") or [])
                aid = str(cfg.get("active_model_id") or "")
                target = next((m for m in models if m.get("id") == aid), None)
                if target is None and (cfg.get("api_key") or cfg.get("provider") == "ollama"):
                    new_id = aid or "default"
                    target = {
                        "id": new_id,
                        "alias": str(updates.get("alias") or f"{cfg.get('provider')} · {cfg.get('model')}"),
                        "provider": cfg.get("provider", "deepseek"),
                        "base_url": cfg.get("base_url", ""),
                        "api_key": cfg.get("api_key", ""),
                        "model": cfg.get("model", ""),
                        "temperature": float(cfg.get("temperature", 0.3)),
                        "timeout": int(cfg.get("timeout", 60)),
                    }
                    models.append(target)
                    cfg["models"] = models
                    cfg["active_model_id"] = new_id
                elif target is not None:
                    for k in ("provider", "base_url", "model", "temperature", "timeout"):
                        if k in updates and updates[k] is not None:
                            target[k] = updates[k]
                    if "api_key" in updates:
                        new_key = str(updates.get("api_key") or "").strip()
                        if new_key and "***" not in new_key:
                            target["api_key"] = new_key
                        elif updates.get("clear_api_key"):
                            target["api_key"] = ""
                    if updates.get("alias"):
                        target["alias"] = str(updates["alias"]).strip()
            return self._write_llm_config(cfg)

    def upsert_llm_model(self, model_data: dict[str, Any]) -> dict[str, Any]:
        import uuid

        with self._lock:
            cfg = self.get_llm_config()
            models = list(cfg.get("models") or [])
            mid = str(model_data.get("id") or "").strip()
            existing = next((m for m in models if m.get("id") == mid), None) if mid else None
            provider = str(model_data.get("provider") or (existing.get("provider") if existing else "deepseek")).strip()
            base_url = str(model_data.get("base_url") or (existing.get("base_url") if existing else "")).strip()
            model_name = str(model_data.get("model") or (existing.get("model") if existing else "")).strip()
            alias = str(model_data.get("alias") or (existing.get("alias") if existing else f"{provider} · {model_name}")).strip()
            raw_key = str(model_data.get("api_key") or "").strip()
            if existing:
                api_key = raw_key if (raw_key and "***" not in raw_key) else ("" if model_data.get("clear_api_key") else existing.get("api_key", ""))
                existing.update(
                    {
                        "alias": alias,
                        "provider": provider,
                        "base_url": base_url,
                        "model": model_name,
                        "api_key": api_key,
                        "temperature": float(model_data.get("temperature") or existing.get("temperature", 0.3)),
                        "timeout": int(model_data.get("timeout") or existing.get("timeout", 60)),
                    }
                )
                target_id = existing["id"]
            else:
                target_id = mid or f"m_{uuid.uuid4().hex[:8]}"
                models.append(
                    {
                        "id": target_id,
                        "alias": alias,
                        "provider": provider,
                        "base_url": base_url,
                        "model": model_name,
                        "api_key": raw_key if "***" not in raw_key else "",
                        "temperature": float(model_data.get("temperature") or 0.3),
                        "timeout": int(model_data.get("timeout") or 60),
                    }
                )
            cfg["models"] = models
            if model_data.get("set_active") or not cfg.get("active_model_id") or len(models) == 1:
                cfg["active_model_id"] = target_id
            return self._write_llm_config(cfg)

    def set_active_llm_model(self, model_id: str) -> bool:
        with self._lock:
            cfg = self.get_llm_config()
            if not any(m.get("id") == model_id for m in cfg.get("models") or []):
                return False
            cfg["active_model_id"] = model_id
            self._write_llm_config(cfg)
            return True

    def delete_llm_model(self, model_id: str) -> bool:
        with self._lock:
            cfg = self.get_llm_config()
            models = list(cfg.get("models") or [])
            new_models = [m for m in models if m.get("id") != model_id]
            if len(new_models) == len(models):
                return False
            cfg["models"] = new_models
            if cfg.get("active_model_id") == model_id:
                cfg["active_model_id"] = new_models[0]["id"] if new_models else ""
            rr = dict(cfg.get("role_routing") or {})
            for rk, rv in list(rr.items()):
                if rv == model_id:
                    rr[rk] = ""
            cfg["role_routing"] = rr
            if not new_models:
                cfg["api_key"] = ""
            self._write_llm_config(cfg)
            return True

    def save_llm_role_routing(self, roles: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.get_llm_config()
            rr = dict(cfg.get("role_routing") or {"fast_model_id": "", "deep_model_id": "", "bear_model_id": ""})
            for k in ("fast_model_id", "deep_model_id", "bear_model_id"):
                if k in roles:
                    rr[k] = str(roles.get(k) or "").strip()
            cfg["role_routing"] = rr
            return self._write_llm_config(cfg)

    # ---------- 每日 AI 精选历史归档 ----------
    def add_ai_pick_history(self, rec: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            ts = now_str()
            pick_date = str(rec.get("pick_date") or today_str())
            picks_json = json.dumps(rec.get("picks") or [], ensure_ascii=False)
            cur = self._conn.execute(
                """
                INSERT INTO ai_pick_history(
                    pick_date, created_at, style, style_label, asset_type,
                    budget_yuan, model_alias, model_name, market_regime, picks_json, content
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pick_date,
                    ts,
                    str(rec.get("style") or "etf_rotation"),
                    str(rec.get("style_label") or ""),
                    str(rec.get("asset_type") or "all"),
                    round(float(rec.get("budget_yuan") or 0.0), 2),
                    str(rec.get("model_alias") or ""),
                    str(rec.get("model_name") or ""),
                    str(rec.get("market_regime") or ""),
                    picks_json,
                    str(rec.get("content") or ""),
                ),
            )
            self._conn.execute("UPDATE ai_pick_history SET audit_json=? WHERE id=?",
                               (json.dumps(rec.get("audit") or {}, ensure_ascii=False), cur.lastrowid))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM ai_pick_history WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            return self._row_to_ai_pick(row)

    def _row_to_ai_pick(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["audit"] = json.loads(d.pop("audit_json") or "{}")
        d["origin"] = d["audit"].get("origin", "unknown")
        try:
            d["picks"] = json.loads(d.get("picks_json") or "[]")
        except Exception:
            d["picks"] = []
        return d

    def list_ai_pick_history(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ai_pick_history ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [self._row_to_ai_pick(r) for r in rows]

    def delete_ai_pick_history(self, rec_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM ai_pick_history WHERE id = ?", (int(rec_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- 实盘/自记持仓与加减仓流水 ----------
    def runtime_counts(self, day):
        with self._lock:
            events = self._conn.execute("""SELECT COUNT(*), COALESCE(SUM(delivered),0)
                                      FROM alert_events WHERE substr(created_at,1,10)=?""", (day,)).fetchone()
            mismatch = [h["id"] for h in self.list_holdings() if h["account_type"] == "real"
                        and self.holding_basis(h["id"])[0] != h["qty"]]
            return dict(events=events[0], delivered=events[1], quantity_mismatch=mismatch)

    def record_review(self, kind, ref, payload):
        with self._lock:
            self._conn.execute("INSERT INTO review_journal(created_at,kind,ref,payload) VALUES(?,?,?,?)",
                               (now_str(), kind, str(ref), json.dumps(payload, ensure_ascii=False)))
            cnt = int(self._conn.execute("SELECT COUNT(*) FROM review_journal").fetchone()[0])
            if cnt > 600:
                self._conn.execute(
                    "DELETE FROM review_journal WHERE id NOT IN (SELECT id FROM review_journal ORDER BY id DESC LIMIT 500)"
                )
            self._commit_if_outer()

    def review_page(self,kinds,before=0,limit=30):
        marks=",".join("?" for _ in kinds)
        with self._lock:
            rows=self._conn.execute(f"""SELECT * FROM review_journal WHERE kind IN ({marks})
                AND id<? ORDER BY id DESC LIMIT ?""",(*kinds,before or 2**63-1,limit)).fetchall()
        return [dict(r,payload=json.loads(r["payload"])) for r in rows]

    def strategy_history(self):
        with self._lock:
            rows=self._conn.execute("SELECT payload FROM review_journal WHERE kind='job' AND ref='strategy' ORDER BY id DESC LIMIT 240").fetchall()
        return [json.loads(r[0]) for r in rows]

    def reviews(self, kind, limit=50):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM review_journal WHERE kind=? ORDER BY id DESC LIMIT ?",
                                      (kind, limit)).fetchall()
            return [dict(r, payload=json.loads(r["payload"])) for r in rows]

    def receipt(self, key, payload, result=None):
        data = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self._lock:
            if result is not None:
                self._conn.execute("INSERT INTO manual_receipts VALUES(?,?,?)", (key, data, json.dumps(result)))
                self._commit_if_outer()
                return result
            row = self._conn.execute("SELECT * FROM manual_receipts WHERE request_id=?", (key,)).fetchone()
            if row and row["payload"] != data:
                raise ValueError("此登记编号已使用，请核对原成交")
            return json.loads(row["result"]) if row else None

    def plan_progress(self, pid):
        with self._lock:
            row = self._conn.execute("""SELECT COALESCE(SUM(qty),0), COALESCE(SUM(qty*price+fee),0),
                                     MAX(holding_id) FROM holding_logs WHERE plan_id=?""", (pid,)).fetchone()
            return dict(qty=row[0], amount=round(row[1], 2), holding_id=row[2])

    def available_to_sell(self, holding, day):
        """自记账户保守按隔日可用，排除同日新增部分。"""
        with self._lock:
            frozen = self._conn.execute("""SELECT COALESCE(SUM(qty),0) FROM holding_logs
                WHERE holding_id=? AND trade_date>=? AND action IN ('BUY','ADD')""",
                (holding["id"], day)).fetchone()[0]
        return max(0, holding["qty"]-frozen)

    def holding_basis(self, hid):
        """以分为单位重放真实买入本金和费用，最后一笔卖出结清全部尾差。"""
        qty = principal = fees = 0
        with self._lock:
            for log in self._conn.execute("SELECT * FROM holding_logs WHERE holding_id=? ORDER BY id", (hid,)):
                n = log["qty"]
                if log["action"] in ("BUY", "ADD"):
                    qty += n
                    principal += round(100*n*log["price"])
                    fees += round(100*log["fee"])
                elif qty:
                    principal -= round(principal*n/qty)
                    fees -= round(fees*n/qty)
                    qty -= n
        return qty, principal, fees

    def create_or_add_holding(
        self,
        *,
        code: str,
        name: str,
        is_etf: bool | int,
        qty: int,
        price: float,
        stop_loss: float = 0.0,
        bought_date: str = "",
        account_type: str = "real",
        note: str = "",
        plan_id=None, actual_fee=None, filled_at="", source_kind="manual",
    ) -> dict[str, Any]:
        with self.transaction(immediate=True):
            ts = now_str()
            tdate = str(bought_date or today_str())
            qty_i = int(qty)
            price_f = round(float(price), 4)
            if qty_i <= 0 or price_f <= 0 or not math.isfinite(price_f):
                raise ValueError("成交数量和价格无效")
            etf_flag = int(bool(is_etf))
            acc_t = "paper" if account_type == "paper" else "real"
            risk_cfg = self.get_risk_config()
            fee = calc_fee(qty_i * price_f, "BUY", bool(etf_flag), risk_cfg=risk_cfg) if actual_fee is None else actual_fee
            if not math.isfinite(fee) or fee < 0:
                raise ValueError("费用无效")
            if acc_t == "real":
                self._ensure_real_account_locked()

            existing = self._conn.execute(
                "SELECT * FROM user_holdings WHERE code = ? AND account_type = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                (str(code), acc_t),
            ).fetchone()
            if existing:
                old_qty = int(existing["qty"])
                old_cost = float(existing["avg_cost"])
                new_qty = old_qty + qty_i
                new_cost = (old_qty * old_cost + qty_i * price_f) / new_qty if new_qty > 0 else price_f
                new_sl = float(stop_loss) if float(stop_loss or 0) > 0 else float(existing["stop_loss"])
                hid = int(existing["id"])
                self._conn.execute(
                    """
                    UPDATE user_holdings SET name=?, qty=?, avg_cost=?, stop_loss=?, peak_price=?, note=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        name or existing["name"],
                        new_qty,
                        round(new_cost, 4),
                        round(new_sl, 4),
                        round(max(float(existing["peak_price"]), price_f), 4),
                        note or existing["note"],
                        ts,
                        hid,
                    ),
                )
                act = "ADD"
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO user_holdings(
                        code, name, is_etf, account_type, qty, avg_cost, stop_loss,
                        peak_price, bought_date, note, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
                    """,
                    (
                        str(code),
                        str(name or code),
                        etf_flag,
                        acc_t,
                        qty_i,
                        round(price_f, 4),
                        round(float(stop_loss or 0.0), 4),
                        round(price_f, 4),
                        tdate,
                        str(note or ""),
                        ts,
                        ts,
                    ),
                )
                hid = int(cur.lastrowid)
                act = "BUY"

            self._conn.execute(
                """
                INSERT INTO holding_logs(holding_id, created_at, trade_date, code, name, action, qty, price, fee, net_pnl, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (hid, ts, tdate, str(code), str(name or code), act, qty_i, round(price_f, 4), fee, str(note or ("记录加仓" if act == "ADD" else "记录买入"))),
            )
            self._conn.execute("""UPDATE holding_logs SET plan_id=?, filled_at=?, source_kind=?
                                WHERE id=last_insert_rowid()""", (plan_id, filled_at or ts, source_kind))
            if acc_t == "real":
                self._deduct_real_cash_locked(qty_i * price_f + fee, ts)
            self._commit_if_outer()
            return self.get_holding(hid) or {}

    def list_holdings(self, status: str | None = "open") -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM user_holdings WHERE status = ? ORDER BY updated_at DESC, id DESC",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM user_holdings ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_etf"] = bool(d.get("is_etf"))
                if d["qty"] > 0:
                    qty, principal, fees = self.holding_basis(d["id"])
                    if qty == d["qty"]:
                        d.update(open_principal=principal/100, open_buy_fee=fees/100)
                out.append(d)
            return out

    def get_holding(self, holding_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM user_holdings WHERE id = ?", (int(holding_id),)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["is_etf"] = bool(d.get("is_etf"))
            return d

    def record_holding_trade(self, holding_id: int, action: str, qty: int, price: float, reason: str = "",
                             *, actual_fee=None, filled_at="") -> dict[str, Any]:
        with self.transaction(immediate=True):
            h = self.get_holding(holding_id)
            if not h:
                raise ValueError("未找到该持仓记录")
            act = str(action or "").upper()
            q = int(qty)
            p = round(float(price), 4)
            if h["status"] != "open" or (act in ("SELL", "TRIM") and q > h["qty"]):
                raise ValueError("已平仓或超出持仓数量")
            if act == "SELL" and q != h["qty"]:
                raise ValueError("部分卖出请选择减仓")
            if actual_fee is not None and (not math.isfinite(actual_fee) or actual_fee < 0):
                raise ValueError("费用无效")
            if q <= 0 or p <= 0 or not math.isfinite(p):
                raise ValueError("股数与价格必须大于 0")
            is_etf = bool(h["is_etf"])
            old_qty = int(h["qty"])
            old_cost = float(h["avg_cost"])
            ts = now_str()
            tdate = filled_at[:10] if filled_at else today_str()
            buy_fee_part = principal_part = None
            net_pnl = None

            risk_cfg = self.get_risk_config()
            if act == "ADD":
                fee = calc_fee(q * p, "BUY", is_etf, risk_cfg=risk_cfg) if actual_fee is None else actual_fee
                new_qty = old_qty + q
                new_cost = (old_qty * old_cost + q * p) / new_qty
                self._conn.execute(
                    "UPDATE user_holdings SET qty=?, avg_cost=?, peak_price=?, status='open', updated_at=? WHERE id=?",
                    (new_qty, round(new_cost, 4), round(max(float(h["peak_price"]), p), 4), ts, int(holding_id)),
                )
            elif act in ("TRIM", "SELL"):
                sell_q = q
                fee = calc_fee(q * p, "SELL", is_etf, risk_cfg=risk_cfg) if actual_fee is None else actual_fee
                count, principal, fees = self.holding_basis(holding_id)
                if count == old_qty:
                    buy_fee_part = round(fees*q/old_qty)/100
                    principal_part = round(principal*q/old_qty)/100
                    net_pnl = round(round(q*p, 2) - fee - principal_part - buy_fee_part, 2)
                else:
                    # 旧版外部导入的持仓可能没有对应买入流水，现金可核对，净收益未知。
                    reason = (reason or "") + "（历史买费不全，净收益未知）"
                remain = old_qty - sell_q
                q = sell_q
                new_status = "closed" if remain <= 0 else "open"
                self._conn.execute(
                    "UPDATE user_holdings SET qty=?, status=?, updated_at=? WHERE id=?",
                    (max(0, remain), new_status, ts, int(holding_id)),
                )
            else:
                raise ValueError(f"不支持的操作类型：{act}")

            self._conn.execute(
                """
                INSERT INTO holding_logs(holding_id, created_at, trade_date, code, name, action, qty, price, fee, net_pnl, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (int(holding_id), ts, tdate, h["code"], h["name"], act, q, round(p, 4), fee, net_pnl, str(reason or "")),
            )
            self._conn.execute("""UPDATE holding_logs SET filled_at=?, buy_fee_part=?, principal_part=?
                                  WHERE id=last_insert_rowid()""", (filled_at or ts, buy_fee_part, principal_part))
            if str(h.get("account_type") or "real") == "real":
                if act == "ADD":
                    self._deduct_real_cash_locked(q * p + fee, ts)
                else:
                    self._credit_real_cash_locked(q * p - fee, ts)
            self._commit_if_outer()
            return {"holding": self.get_holding(holding_id), "net_pnl": net_pnl, "fee": fee, "action": act, "qty": q}

    def update_holding_stop_loss(self, holding_id: int, new_stop_loss: float, peak_price: float | None = None) -> bool:
        with self._lock:
            if peak_price is not None:
                cur = self._conn.execute(
                    "UPDATE user_holdings SET stop_loss=?, peak_price=?, updated_at=? WHERE id=?",
                    (round(float(new_stop_loss), 4), round(float(peak_price), 4), now_str(), int(holding_id)),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE user_holdings SET stop_loss=?, updated_at=? WHERE id=?",
                    (round(float(new_stop_loss), 4), now_str(), int(holding_id)),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def real_journal(self, limit: int = 500) -> dict[str, Any]:
        """汇总全部实际登记，先隔离模拟账本，再限制页面返回的明细数量。"""
        with self._lock:
            source = """ FROM holding_logs AS l
                         JOIN user_holdings AS h ON h.id = l.holding_id
                         WHERE h.account_type = 'real'"""
            totals = self._conn.execute(
                """SELECT COUNT(*) AS total_count,
                          COALESCE(SUM(CAST(ROUND(l.net_pnl * 100) AS INTEGER)), 0) AS realized,
                          COALESCE(SUM(CAST(ROUND(l.fee * 100) AS INTEGER)), 0) AS fees,
                          COUNT(CASE WHEN l.action IN ('TRIM', 'SELL') AND l.net_pnl IS NULL
                                     THEN 1 END) AS unknown""" + source
            ).fetchone()
            rows = self._conn.execute(
                "SELECT l.*" + source + " ORDER BY l.id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return dict(total=totals["total_count"], realized=totals["realized"] / 100,
                        fees=totals["fees"] / 100, unknown=totals["unknown"],
                        logs=[dict(row) for row in rows])

    def list_holding_logs(self, holding_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if holding_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM holding_logs WHERE holding_id = ? ORDER BY id DESC LIMIT ?",
                    (int(holding_id), int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM holding_logs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    def delete_holding(self, holding_id: int) -> bool:
        with self._lock:
            if self._conn.execute("SELECT 1 FROM holding_logs WHERE holding_id=? AND plan_id IS NOT NULL",
                                  (holding_id,)).fetchone():
                return False
            self._conn.execute("DELETE FROM holding_logs WHERE holding_id = ?", (int(holding_id),))
            cur = self._conn.execute("DELETE FROM user_holdings WHERE id = ?", (int(holding_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- 实盘真实资金账本与每日浮动资产快照 ----------
    def _ensure_real_account_locked(self) -> dict[str, Any]:
        row = self._conn.execute("SELECT id, deposited_capital, cash, updated_at, account_version FROM real_account WHERE id = 1").fetchone()
        if row:
            return dict(row)
        # 旧账户直接读取原行。新账户不把预算当作用户实际存入的现金。
        usable_budget = 0.0
        spent = 0.0
        hrows = self._conn.execute(
            "SELECT qty, avg_cost, is_etf FROM user_holdings WHERE account_type = 'real' AND status = 'open'"
        ).fetchall()
        risk_cfg = self.get_risk_config()
        for hr in hrows:
            amt = float(hr["qty"]) * float(hr["avg_cost"])
            spent += amt + calc_fee(amt, "BUY", bool(hr["is_etf"]), risk_cfg=risk_cfg)
        # 只对已有实盘持仓、缺少账户行的旧库保留历史迁移口径。
        if hrows:
            usable_budget = float(risk_cfg.get("usable_budget") or 0)
        deposited = round(max(usable_budget, spent), 2)
        cash = round(max(0.0, deposited - spent), 2)
        ts = now_str()
        self._conn.execute(
            "INSERT INTO real_account(id, deposited_capital, cash, updated_at) VALUES (1, ?, ?, ?)",
            (deposited, cash, ts),
        )
        self._commit_if_outer()
        return {"id": 1, "deposited_capital": deposited, "cash": cash, "updated_at": ts, "account_version": 1}

    def _deduct_real_cash_locked(self, cost_total: float, ts: str) -> None:
        acc = self._ensure_real_account_locked()
        deposited = float(acc["deposited_capital"])
        cash = float(acc["cash"])
        need = max(0.0, float(cost_total))
        if cash >= need:
            new_cash = round(cash - need, 2)
            new_dep = deposited
        else:
            shortfall = round(need - cash, 2)
            new_dep = round(deposited + shortfall, 2)
            new_cash = 0.0
        self._conn.execute(
            "UPDATE real_account SET deposited_capital=?, cash=?, account_version=COALESCE(account_version, 1)+1, updated_at=? WHERE id=1",
            (new_dep, new_cash, ts),
        )

    def _credit_real_cash_locked(self, proceed: float, ts: str) -> None:
        acc = self._ensure_real_account_locked()
        new_cash = round(float(acc["cash"]) + float(proceed), 2)
        self._conn.execute(
            "UPDATE real_account SET cash=?, account_version=COALESCE(account_version, 1)+1, updated_at=? WHERE id=1",
            (new_cash, ts),
        )

    def get_real_account(self) -> dict[str, Any]:
        with self._lock:
            return self._ensure_real_account_locked()

    def adjust_real_account(
        self,
        mode: str,
        amount: float = 0.0,
        deposited_capital: float | None = None,
        cash: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            acc = self._ensure_real_account_locked()
            dep = float(acc["deposited_capital"])
            cur_cash = float(acc["cash"])
            m = str(mode or "").lower()
            amt = max(0.0, float(amount or 0.0))
            if m == "deposit":
                dep = round(dep + amt, 2)
                cur_cash = round(cur_cash + amt, 2)
            elif m == "withdraw":
                take = min(amt, cur_cash)
                dep = round(max(0.0, dep - take), 2)
                cur_cash = round(max(0.0, cur_cash - take), 2)
            elif m == "set":
                if deposited_capital is not None:
                    dep = round(max(0.0, float(deposited_capital)), 2)
                if cash is not None:
                    cur_cash = round(max(0.0, float(cash)), 2)
            else:
                raise ValueError(f"不支持的资金调整模式：{mode}")
            ts = now_str()
            self._conn.execute(
                "UPDATE real_account SET deposited_capital=?, cash=?, account_version=COALESCE(account_version, 1)+1, updated_at=? WHERE id=1",
                (dep, cur_cash, ts),
            )
            result = {"id": 1, "account_version": self._get_real_account_version_locked(), "deposited_capital": dep, "cash": cur_cash, "updated_at": ts}
            self.record_review("account", result["account_version"], dict(before=acc, after=result, mode=m))
            return result

    def upsert_real_equity_snapshot(
        self,
        snap_date: str,
        deposited_capital: float,
        cash: float,
        holdings_mv: float,
    ) -> dict[str, Any]:
        with self._lock:
            dep = round(max(0.0, float(deposited_capital)), 2)
            c = round(max(0.0, float(cash)), 2)
            mv = round(max(0.0, float(holdings_mv)), 2)
            total = round(c + mv, 2)
            pnl = round(total - dep, 2)
            pnl_pct = round((pnl / dep * 100.0) if dep > 0 else 0.0, 2)
            pos_ratio = round((mv / total * 100.0) if total > 0 else 0.0, 1)
            ts = now_str()
            sdate = str(snap_date or today_str())
            self._conn.execute(
                """
                INSERT INTO real_equity_snapshots(
                    snap_date, deposited_capital, cash, holdings_mv, total_assets,
                    total_pnl, total_pnl_pct, position_ratio, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snap_date) DO UPDATE SET
                    deposited_capital=excluded.deposited_capital,
                    cash=excluded.cash,
                    holdings_mv=excluded.holdings_mv,
                    total_assets=excluded.total_assets,
                    total_pnl=excluded.total_pnl,
                    total_pnl_pct=excluded.total_pnl_pct,
                    position_ratio=excluded.position_ratio,
                    updated_at=excluded.updated_at
                """,
                (sdate, dep, c, mv, total, pnl, pnl_pct, pos_ratio, ts),
            )
            self._commit_if_outer()
            return {
                "snap_date": sdate,
                "deposited_capital": dep,
                "cash": c,
                "holdings_mv": mv,
                "total_assets": total,
                "total_pnl": pnl,
                "total_pnl_pct": pnl_pct,
                "position_ratio": pos_ratio,
                "updated_at": ts,
            }

    def list_real_equity_snapshots(self, limit: int = 90) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM real_equity_snapshots ORDER BY snap_date DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            out = [dict(r) for r in rows]
            out.reverse()
            return out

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
            from .credentials import SOURCES
            cfg = self.get_datasource_config()
            previous = cfg.copy()
            secret_fields = (
                "tushare_token",
                "bocha_api_key",
                "tavily_api_key",
                "eastmoney_qgqp_bid",
                "iwencai_cookie",
                "x_auth_token",
                "x_ct0",
                "x_bearer_token",
                "weibo_cookie",
                "xueqiu_cookie",
                "notify_webhook_url",
            )
            for field in secret_fields:
                if field in updates:
                    val = str(updates.get(field) or "").strip()
                    if val and "***" not in val:
                        cfg[field] = val
                if updates.get(f"clear_{field}"):
                    cfg[field] = ""
            if "x_rss_base_url" in updates:
                cfg["x_rss_base_url"] = str(updates.get("x_rss_base_url") or "").strip()
            if "notify_type" in updates and updates["notify_type"] in ("feishu", "wecom", "dingtalk"):
                cfg["notify_type"] = str(updates["notify_type"])
            if "notify_enabled" in updates:
                cfg["notify_enabled"] = bool(updates["notify_enabled"])
            for sid, (field, _) in SOURCES.items():
                if previous.get(field) != cfg.get(field):
                    self._conn.execute("DELETE FROM kv_settings WHERE key=?", ("health:"+sid,))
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
        try:
            d["quote_freshness"] = json.loads(d.get("quote_freshness_json") or "{}")
        except Exception:
            d["quote_freshness"] = {}
        # 兼容旧库升级后的守卫一致性（H30-H32）
        d["creation_snapshot"] = json.loads(d.pop("creation_json") or "{}")
        raw_allow = d.get("allow_new_buy") if d["creation_snapshot"].get("version") == 3 else False
        sc_flat = str(d.get("scenario_flat") or "")
        daily_act = str(d.get("daily_action") or "").upper()
        if False:
            d["allow_new_buy"] = False
            if not d.get("buy_blocked_reason"):
                d["buy_blocked_reason"] = "历史计划标记为禁止/卖出方向，仅观察不新买"
        elif raw_allow is not None:
            d["allow_new_buy"] = bool(raw_allow)
        else:
            d["allow_new_buy"] = not (int(d.get("suggested_qty") or 0) <= 0 and ("禁止" in sc_flat or "暂不可" in sc_flat or float(d.get("budget_yuan") or 0) > 0))
        if not d["allow_new_buy"] and int(d.get("suggested_qty") or 0) > 0:
            d["suggested_qty"] = 0
        return d

    def save_operation_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self.transaction(immediate=True):
            code = str(plan["code"])
            plan_date = str(plan.get("plan_date") or today_str())
            checklist_json = json.dumps(plan.get("checklist") or [], ensure_ascii=False)
            qf_json = json.dumps(plan.get("quote_freshness") or {}, ensure_ascii=False)
            daily_action = str(plan.get("daily_action") or "").upper()
            daily_badge = str(plan.get("daily_badge") or "")
            allow_new_buy = bool(plan.get("allow_new_buy", True))
            if False:
                allow_new_buy = False
            buy_blocked_reason = str(plan.get("buy_blocked_reason") or "")
            suggested_qty = int(plan.get("suggested_qty") or 0) if allow_new_buy else 0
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
                suggested_qty,
                str(plan.get("scenario_low") or ""),
                str(plan.get("scenario_flat") or ""),
                str(plan.get("scenario_high") or ""),
                checklist_json,
                str(plan.get("status") or "active"),
                str(plan.get("note") or ""),
                int(allow_new_buy),
                buy_blocked_reason,
                daily_action,
                daily_badge,
                qf_json,
            )
            if existing:
                self.update_operation_plan_status(existing["id"], "cancelled")
            cur = self._conn.execute(
                """
                INSERT INTO operation_plans(
                    created_at, plan_date, code, name, is_etf,
                    current_price, buy_low, buy_high, stop_loss,
                    take_profit_1, take_profit_2, breakeven_trigger,
                    budget_yuan, suggested_qty,
                    scenario_low, scenario_flat, scenario_high,
                    checklist_json, status, note,
                    allow_new_buy, buy_blocked_reason, daily_action, daily_badge, quote_freshness_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                vals,
            )
            plan_id = int(cur.lastrowid)
            creation = dict(plan.get("decision_contract") or {})
            if creation:
                creation.update(plan_id=plan_id, revision=plan_id, confirmed_at=ts)
                self.record_review("plan", plan_id, creation)
            self._conn.execute("UPDATE operation_plans SET creation_json=? WHERE id=?",
                               (json.dumps(creation, ensure_ascii=False), plan_id))
            self._commit_if_outer()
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
        if status not in ("done", "cancelled"):
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE operation_plans SET status = ? WHERE id = ? AND status = 'active'",
                (status, int(plan_id)),
            )
            if cur.rowcount:
                self.record_review("status", plan_id, {"status": status})
            self._commit_if_outer()
            return cur.rowcount > 0

    def delete_operation_plan(self, plan_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM operation_plans WHERE id = ?", (int(plan_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- X / 大V 关注与打假台账 ----------
    def upsert_kol(
        self,
        platform: str,
        handle: str,
        display_name: str = "",
        note: str = "",
        last_trust_score: int | None = None,
        last_verdict: str | None = None,
    ) -> dict[str, Any]:
        plat = str(platform or "x").strip().lower()
        h = str(handle or "").strip().lstrip("@")
        if not h:
            raise ValueError("请输入有效的大V账号名称")
        ts = now_str()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM kol_watchlist WHERE platform = ? AND handle = ?",
                (plat, h),
            ).fetchone()
            if row:
                new_disp = str(display_name or row["display_name"] or h)
                new_note = str(note if note else row["note"])
                new_score = int(last_trust_score) if last_trust_score is not None else int(row["last_trust_score"])
                new_verdict = str(last_verdict) if last_verdict is not None else str(row["last_verdict"])
                new_checked = ts if last_trust_score is not None else str(row["last_checked_at"])
                self._conn.execute(
                    """
                    UPDATE kol_watchlist
                    SET display_name=?, note=?, last_trust_score=?, last_verdict=?, last_checked_at=?
                    WHERE id=?
                    """,
                    (new_disp, new_note, new_score, new_verdict, new_checked, int(row["id"])),
                )
                kol_id = int(row["id"])
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO kol_watchlist(
                        platform, handle, display_name, note, last_trust_score, last_verdict, last_checked_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plat,
                        h,
                        str(display_name or h),
                        str(note or ""),
                        int(last_trust_score or 0),
                        str(last_verdict or ""),
                        ts if last_trust_score is not None else "",
                        ts,
                    ),
                )
                kol_id = int(cur.lastrowid)
            self._conn.commit()
            saved = self._conn.execute("SELECT * FROM kol_watchlist WHERE id = ?", (kol_id,)).fetchone()
            return dict(saved)

    def list_kols(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM kol_watchlist ORDER BY last_checked_at DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_kol(self, kol_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM kol_watchlist WHERE id = ?", (int(kol_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def add_kol_call(self, call: dict[str, Any]) -> int:
        plat = str(call.get("platform") or "x").strip().lower()
        h = str(call.get("handle") or "").strip().lstrip("@")
        code = str(call.get("code") or "").strip()
        post_id = str(call.get("post_id") or "").strip()
        post_time = str(call.get("post_time") or today_str()).strip()
        post_date = post_time[:10] if len(post_time) >= 10 else today_str()
        with self._lock:
            if post_id:
                dup = self._conn.execute(
                    "SELECT id FROM kol_calls WHERE platform=? AND handle=? AND code=? AND post_id=?",
                    (plat, h, code, post_id),
                ).fetchone()
            else:
                dup = self._conn.execute(
                    "SELECT id FROM kol_calls WHERE platform=? AND handle=? AND code=? AND substr(post_time,1,10)=? AND claimed_stance=?",
                    (plat, h, code, post_date, str(call.get("claimed_stance") or "BULL")),
                ).fetchone()
            if dup:
                return int(dup["id"])
            cur = self._conn.execute(
                """
                INSERT INTO kol_calls(
                    kol_id, platform, handle, post_id, post_time, post_url, post_text,
                    code, name, is_etf, claimed_stance, claimed_price, ref_price,
                    hindsight_flag, trust_score, audit_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call.get("kol_id"),
                    plat,
                    h,
                    post_id,
                    post_time,
                    str(call.get("post_url") or ""),
                    str(call.get("post_text") or "")[:400],
                    code,
                    str(call.get("name") or code),
                    int(bool(call.get("is_etf", 0))),
                    str(call.get("claimed_stance") or "BULL"),
                    round(float(call.get("claimed_price") or 0.0), 4),
                    round(float(call.get("ref_price") or 0.0), 4),
                    int(bool(call.get("hindsight_flag", 0))),
                    int(call.get("trust_score") or 50),
                    str(call.get("audit_summary") or "")[:240],
                    now_str(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_kol_calls(self, handle: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            if handle:
                h = str(handle).strip().lstrip("@")
                rows = self._conn.execute(
                    "SELECT * FROM kol_calls WHERE handle = ? ORDER BY id DESC LIMIT ?",
                    (h, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM kol_calls ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_etf"] = bool(d.get("is_etf"))
                d["hindsight_flag"] = bool(d.get("hindsight_flag"))
                out.append(d)
            return out

    def delete_kol_call(self, call_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM kol_calls WHERE id = ?", (int(call_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- 单股隔离 AI 长期记忆（借鉴 jcp/internal/memory） ----------
    def add_stock_memory(
        self,
        *,
        code: str,
        name: str = "",
        mode: str = "diagnose",
        verdict: str = "",
        confidence: int = 0,
        price_at_time: float = 0.0,
        stop_loss: float = 0.0,
        summary: str = "",
    ) -> int:
        c = str(code or "").strip()
        if not c:
            return 0
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO stock_ai_memory(
                    code, name, mode, verdict, confidence, price_at_time, stop_loss, summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c,
                    str(name or c),
                    str(mode or "diagnose"),
                    str(verdict or "")[:40],
                    int(confidence or 0),
                    round(float(price_at_time or 0.0), 4),
                    round(float(stop_loss or 0.0), 4),
                    str(summary or "")[:240],
                    now_str(),
                ),
            )
            # 每只股票最多保留最近 15 条记忆，自动压缩防膨胀
            self._conn.execute(
                """
                DELETE FROM stock_ai_memory
                WHERE code = ? AND id NOT IN (
                    SELECT id FROM stock_ai_memory WHERE code = ? ORDER BY id DESC LIMIT 15
                )
                """,
                (c, c),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_stock_memory(self, code: str, limit: int = 6) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM stock_ai_memory WHERE code = ? ORDER BY id DESC LIMIT ?",
                (str(code or "").strip(), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def clear_stock_memory(self, code: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM stock_ai_memory WHERE code = ?", (str(code or "").strip(),))
            self._conn.commit()
            return cur.rowcount

    # ---------- 条件单与自动交易审计日志（v1.2 / v1.7.1） ----------
    def add_condition_order(self, item: dict[str, Any]) -> int:
        ts = now_str()
        broker_mode = str(item.get("broker_mode") or self.get_risk_config().get("broker_mode") or "paper").lower()
        # QMT 外部委托与模拟盘重置周期彻底解耦，固定使用 session_id = 0
        if broker_mode == "qmt":
            session_id = 0
        else:
            session_id = int(item.get("session_id") if item.get("session_id") is not None else (self.get_account().get("session_id") or 1))
        otype = str(item["order_type"]).upper()
        trig_p = round(float(item.get("trigger_price") or 0.0), 4)
        peak_p = round(float(item.get("peak_price") or 0.0), 4)
        if "activated" in item:
            activated_val = int(bool(item["activated"]))
        elif otype == "TRAIL_PROFIT" and peak_p >= trig_p > 0:
            activated_val = 1
        else:
            activated_val = 0
        activated_at = str(item.get("activated_at") or (ts if activated_val else ""))
        peak_at = str(item.get("peak_at") or (ts if (peak_p > 0 and activated_val) else ""))
        side_val = str(item.get("side") or ("BUY" if otype == "BUY_LIMIT" else "SELL")).upper()
        qty_val = max(100, (int(item.get("qty") or 100) // 100) * 100)
        rem_qty_val = int(item["remaining_qty"]) if "remaining_qty" in item else qty_val
        pos_id_val = str(item.get("position_id") or "")
        if not pos_id_val and broker_mode == "paper" and side_val == "SELL":
            cur_pos = self.get_position(str(item["code"]).strip())
            if cur_pos:
                pos_id_val = str(cur_pos.get("position_id") or "")
        attempt_no = int(item.get("attempt_no") or 0)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO condition_orders(
                    code, name, is_etf, order_type, side, trigger_price, trail_pct, peak_price,
                    qty, remaining_qty, stop_loss, status, note, last_price, triggered_at, result_msg, source,
                    broker_mode, session_id, pending_external_id, activated, activated_at, peak_at,
                    position_id, attempt_no, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(item["code"]).strip(),
                    str(item.get("name") or item["code"]).strip(),
                    int(bool(item.get("is_etf", 0))),
                    otype,
                    side_val,
                    trig_p,
                    round(float(item.get("trail_pct") or 0.0), 2),
                    peak_p,
                    qty_val,
                    rem_qty_val,
                    round(float(item.get("stop_loss") or 0.0), 4),
                    str(item.get("status") or "active"),
                    str(item.get("note") or "")[:200],
                    round(float(item.get("last_price") or 0.0), 4),
                    str(item.get("triggered_at") or ""),
                    str(item.get("result_msg") or "")[:240],
                    str(item.get("source") or "manual"),
                    broker_mode,
                    session_id,
                    str(item.get("pending_external_id") or "")[:64],
                    activated_val,
                    activated_at,
                    peak_at,
                    pos_id_val,
                    attempt_no,
                    ts,
                    ts,
                ),
            )
            self._commit_if_outer()
            return int(cur.lastrowid)

    def list_condition_orders(
        self,
        status: str | None = None,
        limit: int = 500,
        broker_mode: str | None = None,
        session_id: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if broker_mode is not None:
            clauses.append("broker_mode = ?")
            params.append(str(broker_mode).lower())
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(int(session_id))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = "ORDER BY id DESC" if status else "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'submitted' THEN 1 WHEN 'uncertain' THEN 2 ELSE 3 END, id DESC"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM condition_orders {where_sql} {order_sql} LIMIT ?",
                tuple(params),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_condition_order(self, order_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM condition_orders WHERE id = ?", (int(order_id),)).fetchone()
            return dict(row) if row else None

    def update_condition_order(self, order_id: int, updates: dict[str, Any]) -> None:
        allowed = {
            "status", "peak_price", "last_price", "triggered_at", "result_msg",
            "trigger_price", "trail_pct", "qty", "stop_loss", "note", "pending_external_id",
            "filled_qty", "remaining_qty", "activated", "activated_at", "peak_at",
            "position_id", "attempt_no", "claimed_by",
        }
        fields = []
        vals: list[Any] = []
        for k, v in updates.items():
            if k in allowed:
                fields.append(f"{k} = ?")
                vals.append(v)
        if "status" in updates and str(updates["status"]) != "claimed" and "claimed_by" not in updates:
            fields.append("claimed_by = ''")
        if not fields:
            return
        fields.append("updated_at = ?")
        vals.append(now_str())
        vals.append(int(order_id))
        with self._lock:
            self._conn.execute(f"UPDATE condition_orders SET {', '.join(fields)} WHERE id = ?", tuple(vals))
            self._commit_if_outer()

    def cancel_condition_order(self, order_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE condition_orders SET status = 'cancelled', updated_at = ? WHERE id = ? AND status = 'active'",
                (now_str(), int(order_id)),
            )
            self._commit_if_outer()
            return cur.rowcount > 0

    def delete_condition_order(self, order_id: int) -> bool:
        """安全删除条件单：已认领或正在提交/在途的单据拒绝删除，避免宣称取消成功但委托已执行。"""
        with self._lock:
            cur = self._conn.execute(
                """
                DELETE FROM condition_orders
                WHERE id = ? AND status NOT IN ('claimed', 'submitting', 'submitted', 'partial', 'uncertain')
                """,
                (int(order_id),),
            )
            self._commit_if_outer()
            return cur.rowcount > 0

    def add_autotrade_log(
        self,
        *,
        event: str,
        detail: str,
        code: str = "",
        name: str = "",
        mode: str = "paper",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO autotrade_logs(created_at, event, code, name, mode, detail)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now_str(), str(event).upper()[:24], str(code or "")[:12], str(name or "")[:40], str(mode or "paper")[:16], str(detail or "")[:400]),
            )
            # 最多保留最近 300 条自动交易审计日志
            self._conn.execute(
                """
                DELETE FROM autotrade_logs
                WHERE id NOT IN (SELECT id FROM autotrade_logs ORDER BY id DESC LIMIT 300)
                """
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_autotrade_logs(self, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM autotrade_logs ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_today_auto_buys(self, sim_date: str, mode: str = "paper") -> int:
        """按账户模式与交易日统计已占用的新开仓额度（包含 pending/partial/uncertain 在途意图，严防超限）。"""
        m = str(mode or "paper").lower()
        d_str = str(sim_date or today_str())[:10]
        with self._lock:
            if m == "qmt":
                r_int = self._conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM order_intents
                    WHERE broker_mode = 'qmt' AND side = 'BUY' AND signal_date = ?
                      AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                    """,
                    (d_str,),
                ).fetchone()
                r_cond = self._conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM condition_orders
                    WHERE broker_mode = 'qmt' AND side = 'BUY'
                      AND status IN ('claimed', 'triggered', 'submitted', 'partial', 'uncertain')
                      AND (substr(triggered_at, 1, 10) = ? OR (triggered_at = '' AND substr(updated_at, 1, 10) = ?))
                    """,
                    (d_str, d_str),
                ).fetchone()
                return max(int(r_int["cnt"]) if r_int else 0, int(r_cond["cnt"]) if r_cond else 0)
            cur_sess = int(self.get_account().get("session_id") or 1)
            r_int = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM order_intents
                WHERE broker_mode = 'paper' AND session_id = ? AND side = 'BUY' AND signal_date = ?
                  AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                """,
                (cur_sess, d_str),
            ).fetchone()
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM orders WHERE sim_date = ? AND side = 'BUY' AND source IN ('autopilot', 'condition')",
                (d_str,),
            ).fetchone()
            return max(int(r_int["cnt"]) if r_int else 0, int(row["cnt"]) if row else 0)

    # ---------- 一致性在线备份与分页遍历（v1.3） ----------
    def backup_to(self, dest_path: Path | str) -> Path:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dst = sqlite3.connect(str(dest))
            dest.chmod(0o600)
            try:
                self._conn.backup(dst)
                dst.commit()
            finally:
                dst.close()
        return dest

    def iter_active_condition_orders(
        self,
        *,
        broker_mode: str | None = None,
        session_id: int | None = None,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        """按键游标分页拉取全部 active 条件单，彻底避免 >100 条截断。"""
        out: list[dict[str, Any]] = []
        last_id = 0
        ps = max(10, int(page_size))
        with self._lock:
            while True:
                clauses = ["status = 'active'", "id > ?"]
                params: list[Any] = [last_id]
                if broker_mode is not None:
                    clauses.append("broker_mode = ?")
                    params.append(str(broker_mode).lower())
                if session_id is not None:
                    clauses.append("session_id = ?")
                    params.append(int(session_id))
                params.append(ps)
                rows = self._conn.execute(
                    f"SELECT * FROM condition_orders WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?",
                    tuple(params),
                ).fetchall()
                if not rows:
                    break
                for r in rows:
                    d = dict(r)
                    out.append(d)
                    last_id = int(d["id"])
                if len(rows) < ps:
                    break
        return out

    # ---------- 自动托管运行记录（v1.3） ----------
    def insert_autotrade_run(self, run: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO autotrade_runs(
                    run_id, started_at, finished_at, duration_ms, mode, session_id, status,
                    planned_count, ok_count, stale_count, error_count, signal_count,
                    filled_count, blocked_count, failed_symbols_json, summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(run["run_id"]),
                    str(run.get("started_at") or now_str()),
                    str(run.get("finished_at") or now_str()),
                    int(run.get("duration_ms") or 0),
                    str(run.get("mode") or "paper"),
                    int(run.get("session_id") or 1),
                    str(run.get("status") or "ok"),
                    int(run.get("planned_count") or 0),
                    int(run.get("ok_count") or 0),
                    int(run.get("stale_count") or 0),
                    int(run.get("error_count") or 0),
                    int(run.get("signal_count") or 0),
                    int(run.get("filled_count") or 0),
                    int(run.get("blocked_count") or 0),
                    json.dumps(run.get("failed_symbols") or [], ensure_ascii=False),
                    str(run.get("summary") or "")[:400],
                ),
            )
            self._conn.execute(
                "DELETE FROM autotrade_runs WHERE id NOT IN (SELECT id FROM autotrade_runs ORDER BY id DESC LIMIT 200)"
            )
            self._commit_if_outer()

    def _row_to_run(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["failed_symbols"] = json.loads(d.get("failed_symbols_json") or "[]")
        except Exception:
            d["failed_symbols"] = []
        return d

    def list_autotrade_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM autotrade_runs ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def get_last_autotrade_run(self) -> dict[str, Any] | None:
        rows = self.list_autotrade_runs(limit=1)
        return rows[0] if rows else None

    # ---------- 信号可追溯归因与渠道配额（v1.5） ----------
    def add_signal_eval(self, item: dict[str, Any]) -> int:
        sdate = str(item.get("signal_date") or today_str())
        code = str(item.get("code") or "").strip()
        cgroup = str(item.get("channel_group") or "tech_only")
        dstat = str(item.get("decision_status") or "watch")
        with self._lock:
            exists = self._conn.execute(
                """
                SELECT id FROM signal_eval_log
                WHERE signal_date = ? AND code = ? AND channel_group = ? AND decision_status = ?
                ORDER BY id DESC LIMIT 1
                """,
                (sdate, code, cgroup, dstat),
            ).fetchone()
            if exists:
                return int(exists["id"])
            cur = self._conn.execute(
                """
                INSERT INTO signal_eval_log(
                    created_at, signal_date, code, name, is_etf, direction, entry_price,
                    channel_group, decision_status, block_reason, strategy_version, model_version,
                    source_url, published_at, first_seen_at, discovery_lag_min, api_cost_est, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_str(),
                    sdate,
                    code,
                    str(item.get("name") or code),
                    int(bool(item.get("is_etf", 0))),
                    str(item.get("direction") or "BULL"),
                    round(float(item.get("entry_price") or 0.0), 4),
                    cgroup,
                    dstat,
                    str(item.get("block_reason") or "")[:240],
                    str(item.get("strategy_version") or "v1.6"),
                    str(item.get("model_version") or ""),
                    str(item.get("source_url") or "")[:300],
                    str(item.get("published_at") or "")[:32],
                    str(item.get("first_seen_at") or now_str()),
                    None if item.get("discovery_lag_min") is None else round(float(item["discovery_lag_min"]), 1),
                    round(float(item.get("api_cost_est") or 0.0), 4),
                    json.dumps(item.get("meta") or {}, ensure_ascii=False),
                ),
            )
            self._conn.execute(
                "DELETE FROM signal_eval_log WHERE id NOT IN (SELECT id FROM signal_eval_log ORDER BY id DESC LIMIT 1000)"
            )
            self._commit_if_outer()
            return int(cur.lastrowid)

    def list_signal_evals(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM signal_eval_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_etf"] = bool(d.get("is_etf"))
                try:
                    d["meta"] = json.loads(d.get("meta_json") or "{}")
                except Exception:
                    d["meta"] = {}
                out.append(d)
            return out

    def get_channel_usage(self, usage_date: str, channel_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT call_count FROM api_usage_daily WHERE usage_date = ? AND channel_id = ?",
                (str(usage_date), str(channel_id)),
            ).fetchone()
            return int(row["call_count"]) if row else 0

    def increment_channel_usage(self, usage_date: str, channel_id: str, est_cost_cny: float = 0.0) -> int:
        ts = now_str()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO api_usage_daily(usage_date, channel_id, call_count, est_cost_cny, updated_at)
                VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(usage_date, channel_id) DO UPDATE SET
                    call_count = call_count + 1,
                    est_cost_cny = ROUND(est_cost_cny + excluded.est_cost_cny, 4),
                    updated_at = excluded.updated_at
                """,
                (str(usage_date), str(channel_id), float(est_cost_cny or 0.0), ts),
            )
            row = self._conn.execute(
                "SELECT call_count FROM api_usage_daily WHERE usage_date = ? AND channel_id = ?",
                (str(usage_date), str(channel_id)),
            ).fetchone()
            self._commit_if_outer()
            return int(row["call_count"]) if row else 1

    def list_channel_usage_today(self, usage_date: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT usage_date, channel_id, call_count, est_cost_cny, updated_at FROM api_usage_daily WHERE usage_date = ? ORDER BY channel_id ASC",
                (str(usage_date),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- 委托意图幂等与原子条件单认领（v1.6.1 / v1.7.1） ----------
    def claim_condition_order(
        self,
        order_id: int,
        *,
        expected_mode: str,
        expected_session_id: int | None = None,
    ) -> dict[str, Any] | None:
        """跨连接原子认领条件单：在 BEGIN IMMEDIATE 事务内将 active 置为 claimed，防止双执行者/中途取消竞争。"""
        exp_mode = str(expected_mode or "paper").lower()
        with self._lock:
            started_immediate = False
            if self._tx_depth == 0 and not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
                started_immediate = True
            try:
                cur_mode = str(self.get_risk_config().get("broker_mode") or "paper").lower()
                if cur_mode != exp_mode:
                    if started_immediate:
                        self._conn.rollback()
                    return None
                if cur_mode == "paper" and expected_session_id is not None:
                    cur_sess = int(self.get_account().get("session_id") or 1)
                    if cur_sess != int(expected_session_id):
                        if started_immediate:
                            self._conn.rollback()
                        return None
                clauses = ["id = ?", "status = 'active'", "broker_mode = ?"]
                params: list[Any] = [self._instance_id, now_str(), int(order_id), cur_mode]
                if cur_mode == "paper" and expected_session_id is not None:
                    clauses.append("session_id = ?")
                    params.append(int(expected_session_id))
                cur = self._conn.execute(
                    f"UPDATE condition_orders SET status = 'claimed', claimed_by = ?, updated_at = ? WHERE {' AND '.join(clauses)}",
                    tuple(params),
                )
                if cur.rowcount != 1:
                    if started_immediate:
                        self._conn.rollback()
                    return None
                row = self._conn.execute("SELECT * FROM condition_orders WHERE id = ?", (int(order_id),)).fetchone()
                if started_immediate:
                    self._conn.commit()
                return dict(row) if row else None
            except BaseException:
                if started_immediate and self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def release_claimed_condition_order(
        self, order_id: int, result_msg: str = "", *, bump_attempt: bool = False
    ) -> bool:
        """显式风控拒绝或预留失败且确认未发送后，将 claimed 条件单恢复为 active（可选递增 attempt_no）。"""
        with self._lock:
            if bump_attempt:
                cur = self._conn.execute(
                    """
                    UPDATE condition_orders
                    SET status = 'active', claimed_by = '', attempt_no = COALESCE(attempt_no, 0) + 1, result_msg = ?, updated_at = ?
                    WHERE id = ? AND status = 'claimed'
                    """,
                    (str(result_msg or "")[:240], now_str(), int(order_id)),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE condition_orders
                    SET status = 'active', claimed_by = '', result_msg = ?, updated_at = ?
                    WHERE id = ? AND status = 'claimed'
                    """,
                    (str(result_msg or "")[:240], now_str(), int(order_id)),
                )
            self._commit_if_outer()
            return cur.rowcount == 1

    def next_strategy_attempt_no(
        self,
        broker_mode: str,
        session_id: int,
        strategy: str,
        signal_date: str,
        code: str,
        side: str = "BUY",
    ) -> int:
        """统计同策略同日同标的已有委托意图数，供显式拒绝后安全递增 attempt_no 重试（F06）。"""
        m = str(broker_mode or "paper").lower()
        sess = 0 if m == "qmt" else int(session_id or 1)
        sdate = str(signal_date or today_str())[:10]
        c = str(code or "").strip()
        s = str(side or "BUY").upper()
        strat = str(strategy or "")
        with self._lock:
            if m == "qmt":
                row = self._conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM order_intents
                    WHERE broker_mode = 'qmt' AND strategy = ? AND signal_date = ?
                      AND code = ? AND side = ? AND intent_key LIKE 'strat:%'
                    """,
                    (strat, sdate, c, s),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT COUNT(*) AS cnt FROM order_intents
                    WHERE broker_mode = ? AND session_id = ? AND strategy = ? AND signal_date = ?
                      AND code = ? AND side = ? AND intent_key LIKE 'strat:%'
                    """,
                    (m, sess, strat, sdate, c, s),
                ).fetchone()
            return int(row["cnt"]) if row else 0

    def _get_real_account_version_locked(self) -> int:
        row = self._conn.execute("SELECT account_version FROM real_account WHERE id = 1").fetchone()
        return int(row["account_version"] or 1) if row else 1

    def _has_unknown_reserved_buy_locked(self, broker_mode: str = "qmt") -> bool:
        """M02：检查是否存在历史遗留、预留金额未知（NULL/<=0）的在途 QMT 买单意图。"""
        m = str(broker_mode or "qmt").lower()
        if m != "qmt":
            return False
        row = self._conn.execute(
            """
            SELECT 1 FROM order_intents
            WHERE broker_mode = 'qmt' AND side = 'BUY'
              AND status IN ('pending', 'submitted', 'partial', 'uncertain')
              AND qty > 0 AND (est_amount IS NULL OR est_amount <= 0)
            LIMIT 1
            """
        ).fetchone()
        return row is not None

    def has_unknown_reserved_buy(self, broker_mode: str = "qmt") -> bool:
        with self._lock:
            return self._has_unknown_reserved_buy_locked(broker_mode)

    def _get_reserved_buy_amount_locked(self, broker_mode: str, session_id: int = 0) -> float:
        m = str(broker_mode or "paper").lower()
        if m == "qmt":
            cur_ver = self._get_real_account_version_locked()
            # G01 / G02：本地 real_account.cash 未随外部成交自动扣减，因此：
            # 1) 在途/部分成交/未知意图一律按全额 est_amount 预留（不按 remaining_qty 折算）；
            # 2) 自上次 real_account 更新/对账后新增的 filled 买单意图同样全额占用预留，直至账户同步。
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(est_amount), 0.0) AS amt
                FROM order_intents
                WHERE broker_mode = 'qmt' AND side = 'BUY'
                  AND (
                        status IN ('pending', 'submitted', 'partial', 'uncertain')
                        OR (status = 'filled' AND account_version = ?)
                  )
                """,
                (cur_ver,),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(
                    CASE WHEN status = 'partial' AND qty > 0
                         THEN est_amount * (CAST(remaining_qty AS REAL) / qty)
                         ELSE est_amount
                    END
                ), 0.0) AS amt
                FROM order_intents
                WHERE broker_mode = ? AND session_id = ? AND side = 'BUY'
                  AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                """,
                (m, int(session_id or 1)),
            ).fetchone()
        return round(float(row["amt"] or 0.0), 2) if row else 0.0

    def get_reserved_buy_amount(self, broker_mode: str, session_id: int = 0) -> float:
        """汇总在途/待回报/未知（及 QMT 未对账已成交）买入委托占用的预留资金（F17/G01/G02）。"""
        with self._lock:
            return self._get_reserved_buy_amount_locked(broker_mode, session_id)

    def find_blocking_order_intent(
        self,
        *,
        broker_mode: str,
        session_id: int,
        code: str,
        side: str,
        intent_key: str = "",
    ) -> dict[str, Any] | None:
        """查找会阻断重复报单的已有意图（包含 pending 预留状态；QMT 模式忽略模拟盘 session_id）。"""
        m = str(broker_mode or "paper").lower()
        c = str(code or "").strip()
        s = str(side or "BUY").upper()
        with self._lock:
            if intent_key:
                row = self._conn.execute(
                    """
                    SELECT * FROM order_intents
                    WHERE intent_key = ? AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (intent_key,),
                ).fetchone()
                if row:
                    return dict(row)
            if m == "qmt":
                row2 = self._conn.execute(
                    """
                    SELECT * FROM order_intents
                    WHERE broker_mode = 'qmt' AND code = ? AND side = ?
                      AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (c, s),
                ).fetchone()
            else:
                row2 = self._conn.execute(
                    """
                    SELECT * FROM order_intents
                    WHERE broker_mode = ? AND session_id = ? AND code = ? AND side = ?
                      AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (m, int(session_id), c, s),
                ).fetchone()
            return dict(row2) if row2 else None

    def reserve_order_intent(
        self,
        item: dict[str, Any],
        *,
        max_daily_buys: int = 0,
        enforce_cash_cap: bool = False,
    ) -> tuple[bool, dict[str, Any] | None]:
        """发送委托前在 BEGIN IMMEDIATE 短事务内原子复核并预留 pending 意图、实时风控、日上限与在途资金（E02/E24/F01/F06/F16/F17）。"""
        ts = now_str()
        ikey = str(item["intent_key"]).strip()
        m = str(item.get("broker_mode") or "paper").lower()
        sess = 0 if m == "qmt" else int(item.get("session_id") or 1)
        c = str(item.get("code") or "").strip()
        s = str(item.get("side") or "BUY").upper()
        strat = str(item.get("strategy") or "")
        sdate = str(item.get("signal_date") or today_str())[:10]
        cond_oid = item.get("condition_order_id")
        est_amt = max(0.0, round(float(item.get("est_amount") or 0.0), 2))
        with self._lock:
            started_immediate = False
            if self._tx_depth == 0 and not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
                started_immediate = True
            try:
                # 1. 事务内实时复核急停开关（F21 加固）
                risk_cfg = self.get_risk_config()
                if bool(risk_cfg.get("emergency_stop")):
                    if started_immediate:
                        self._conn.rollback()
                    return False, {"status": "emergency_stop"}

                # 2. 若绑定条件单，纵深复核其仍处于本连接 claimed 状态（F01 加固）
                if cond_oid is not None:
                    crow = self._conn.execute(
                        "SELECT status, claimed_by FROM condition_orders WHERE id = ?",
                        (int(cond_oid),),
                    ).fetchone()
                    if not crow or str(crow["status"]) != "claimed":
                        if started_immediate:
                            self._conn.rollback()
                        return False, {"status": "claim_lost"}
                    owner = str(crow["claimed_by"] or "").strip()
                    if owner and owner != self._instance_id:
                        if started_immediate:
                            self._conn.rollback()
                        return False, {"status": "claim_lost"}

                r1 = self._conn.execute(
                    """
                    SELECT * FROM order_intents
                    WHERE intent_key = ? AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (ikey,),
                ).fetchone()
                if r1:
                    if started_immediate:
                        self._conn.rollback()
                    return False, dict(r1)

                # 3. 策略单同日同标的若已有未终结或已成交意图仍阻断（显式 rejected/dry_run 允许递增 attempt 重试：F06）
                if ikey.startswith("strat:") and strat:
                    if m == "qmt":
                        rs = self._conn.execute(
                            """
                            SELECT * FROM order_intents
                            WHERE broker_mode = 'qmt' AND strategy = ? AND signal_date = ?
                              AND code = ? AND side = ?
                              AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                            ORDER BY id DESC LIMIT 1
                            """,
                            (strat, sdate, c, s),
                        ).fetchone()
                    else:
                        rs = self._conn.execute(
                            """
                            SELECT * FROM order_intents
                            WHERE broker_mode = ? AND session_id = ? AND strategy = ? AND signal_date = ?
                              AND code = ? AND side = ?
                              AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                            ORDER BY id DESC LIMIT 1
                            """,
                            (m, sess, strat, sdate, c, s),
                        ).fetchone()
                    if rs:
                        if started_immediate:
                            self._conn.rollback()
                        return False, dict(rs)

                if m == "qmt":
                    r2 = self._conn.execute(
                        """
                        SELECT * FROM order_intents
                        WHERE broker_mode = 'qmt' AND code = ? AND side = ?
                          AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                        ORDER BY id DESC LIMIT 1
                        """,
                        (c, s),
                    ).fetchone()
                else:
                    r2 = self._conn.execute(
                        """
                        SELECT * FROM order_intents
                        WHERE broker_mode = ? AND session_id = ? AND code = ? AND side = ?
                          AND status IN ('pending', 'submitted', 'partial', 'uncertain')
                        ORDER BY id DESC LIMIT 1
                        """,
                        (m, sess, c, s),
                    ).fetchone()
                if r2:
                    if started_immediate:
                        self._conn.rollback()
                    return False, dict(r2)

                # 4. 在同一写锁事务内实时读取并收紧全账户每日新开仓上限（E02 + F16）
                if s == "BUY":
                    live_cap = max(0, int(risk_cfg.get("auto_max_daily_buys", 0)))
                    passed_cap = max(0, int(max_daily_buys or 0))
                    if passed_cap > 0 and live_cap > 0:
                        eff_cap = min(passed_cap, live_cap)
                    else:
                        eff_cap = max(passed_cap, live_cap)
                    if eff_cap > 0:
                        if m == "qmt":
                            r_int = self._conn.execute(
                                """
                                SELECT COUNT(*) AS cnt FROM order_intents
                                WHERE broker_mode = 'qmt' AND side = 'BUY' AND signal_date = ?
                                  AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                                """,
                                (sdate,),
                            ).fetchone()
                            cur_buys = int(r_int["cnt"]) if r_int else 0
                        else:
                            r_int = self._conn.execute(
                                """
                                SELECT COUNT(*) AS cnt FROM order_intents
                                WHERE broker_mode = 'paper' AND session_id = ? AND side = 'BUY' AND signal_date = ?
                                  AND status IN ('pending', 'submitted', 'partial', 'uncertain', 'filled', 'partial_cancelled')
                                """,
                                (sess, sdate),
                            ).fetchone()
                            r_ord = self._conn.execute(
                                "SELECT COUNT(*) AS cnt FROM orders WHERE sim_date = ? AND side = 'BUY' AND source IN ('autopilot', 'condition')",
                                (sdate,),
                            ).fetchone()
                            cur_buys = max(int(r_int["cnt"]) if r_int else 0, int(r_ord["cnt"]) if r_ord else 0)
                        if cur_buys >= eff_cap:
                            if started_immediate:
                                self._conn.rollback()
                            return False, {"status": "daily_cap_reached", "today_buys": cur_buys, "max_daily_buys": eff_cap}

                # 5. M02：存在历史在途 QMT 买单且预留金额未知时，等待对账前拒绝新开仓
                if m == "qmt" and s == "BUY" and self._has_unknown_reserved_buy_locked("qmt"):
                    if started_immediate:
                        self._conn.rollback()
                    return False, {
                        "status": "unknown_reserved_cash",
                        "error": "存在历史在途买入委托但预留金额未知，请先完成实盘账户对账后再新开仓",
                    }

                # 6. QMT 模式下在途与未对账已成交买入资金预留原子校验（绝不调用会 commit 的 _ensure_real_account_locked：F17/G01/G02）
                cur_real_ver = self._get_real_account_version_locked() if m == "qmt" else 0
                if enforce_cash_cap and m == "qmt" and s == "BUY" and est_amt > 0:
                    r_cash = self._conn.execute("SELECT cash FROM real_account WHERE id = 1").fetchone()
                    if r_cash is not None:
                        avail_cash = float(r_cash["cash"] or 0.0)
                        reserved = self._get_reserved_buy_amount_locked("qmt", 0)
                        if reserved + est_amt > avail_cash + 1e-6:
                            if started_immediate:
                                self._conn.rollback()
                            return False, {
                                "status": "insufficient_reserved_cash",
                                "reserved": reserved,
                                "cash": avail_cash,
                                "need": est_amt,
                            }

                self._conn.execute(
                    """
                    INSERT INTO order_intents(
                        intent_key, broker_mode, session_id, code, name, side, strategy, signal_date,
                        qty, filled_qty, remaining_qty, status, external_order_id, condition_order_id,
                        est_amount, account_version, result_msg, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ikey,
                        m,
                        sess,
                        c,
                        str(item.get("name") or c),
                        s,
                        strat,
                        sdate,
                        int(item.get("qty") or 0),
                        0,
                        int(item.get("qty") or 0),
                        cond_oid,
                        est_amt,
                        cur_real_ver,
                        str(item.get("result_msg") or "已预留发送锁（pending），等待网关回报")[:240],
                        ts,
                        ts,
                    ),
                )
                if started_immediate:
                    self._conn.commit()
                return True, None
            except sqlite3.IntegrityError:
                if started_immediate and self._conn.in_transaction:
                    self._conn.rollback()
                ex = self._conn.execute("SELECT * FROM order_intents WHERE intent_key = ?", (ikey,)).fetchone()
                return False, (dict(ex) if ex else {"status": "pending", "intent_key": ikey})
            except BaseException:
                if started_immediate and self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def upsert_order_intent(self, item: dict[str, Any]) -> int:
        ts = now_str()
        ikey = str(item["intent_key"]).strip()
        m = str(item.get("broker_mode") or "paper").lower()
        est_amt = max(0.0, round(float(item.get("est_amount") or 0.0), 2))
        raw_ver = item.get("account_version")
        with self._lock:
            acc_ver = int(raw_ver) if raw_ver not in (None, "") else (self._get_real_account_version_locked() if m == "qmt" else 0)
            self._conn.execute(
                """
                INSERT INTO order_intents(
                    intent_key, broker_mode, session_id, code, name, side, strategy, signal_date,
                    qty, filled_qty, remaining_qty, status, external_order_id, condition_order_id,
                    est_amount, account_version, result_msg, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(intent_key) DO UPDATE SET
                    qty=excluded.qty,
                    filled_qty=excluded.filled_qty,
                    remaining_qty=excluded.remaining_qty,
                    status=excluded.status,
                    external_order_id=CASE WHEN excluded.external_order_id != '' THEN excluded.external_order_id ELSE order_intents.external_order_id END,
                    est_amount=CASE WHEN excluded.est_amount > 0 THEN excluded.est_amount ELSE order_intents.est_amount END,
                    account_version=CASE WHEN excluded.account_version > 0 THEN excluded.account_version ELSE order_intents.account_version END,
                    result_msg=excluded.result_msg,
                    updated_at=excluded.updated_at
                """,
                (
                    ikey,
                    m,
                    int(item.get("session_id") or 1),
                    str(item.get("code") or ""),
                    str(item.get("name") or ""),
                    str(item.get("side") or "BUY").upper(),
                    str(item.get("strategy") or ""),
                    str(item.get("signal_date") or today_str()),
                    int(item.get("qty") or 0),
                    int(item.get("filled_qty") or 0),
                    int(item.get("remaining_qty") or 0),
                    str(item.get("status") or "pending").lower(),
                    str(item.get("external_order_id") or "")[:64],
                    item.get("condition_order_id"),
                    est_amt,
                    acc_ver,
                    str(item.get("result_msg") or "")[:240],
                    ts,
                    ts,
                ),
            )
            row = self._conn.execute("SELECT id FROM order_intents WHERE intent_key = ?", (ikey,)).fetchone()
            self._commit_if_outer()
            return int(row["id"]) if row else 0

    def list_order_intents(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM order_intents ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- v2.1 持久化事件/提醒存储与候选池基线 ----------
    def add_alert_event(
        self,
        *,
        event_type: str,
        source_kind: str = "system",
        code: str = "",
        name: str = "",
        rule_name: str = "",
        severity: str = "info",
        state: str = "triggered",
        price: float | None = None,
        ref_price: float | None = None,
        peak_price: float | None = None,
        quote_time: str = "",
        title: str = "",
        detail: str = "",
        delivered: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> int:
        ts = now_str()
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO alert_events(
                    created_at, event_type, source_kind, code, name, rule_name,
                    severity, state, price, ref_price, peak_price, quote_time,
                    title, detail, delivered, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    str(event_type or "RISK_ALERT").upper(),
                    str(source_kind or "system"),
                    str(code or ""),
                    str(name or ""),
                    str(rule_name or ""),
                    str(severity or "info"),
                    str(state or "triggered"),
                    float(price) if price is not None else None,
                    float(ref_price) if ref_price is not None else None,
                    float(peak_price) if peak_price is not None else None,
                    str(quote_time or ""),
                    str(title or ""),
                    str(detail or ""),
                    1 if delivered else 0,
                    meta_json,
                ),
            )
            self._commit_if_outer()
            return int(cur.lastrowid)

    def mark_alert_event_delivered(self, event_id: int, delivered: bool = True) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE alert_events SET delivered = ?, state = CASE WHEN ? THEN 'delivered' ELSE state END WHERE id = ?",
                (1 if delivered else 0, 1 if delivered else 0, int(event_id)),
            )
            self._commit_if_outer()

    def claim_delivery(self, event_id, channel, now, only_new):
        row = self._conn.execute("SELECT next_try,delivered_at FROM alert_deliveries WHERE event_id=? AND channel=?",
                                 (event_id, channel)).fetchone()
        if row and ((only_new and row["delivered_at"]) or (not row["delivered_at"] and row["next_try"] > now)):
            return False
        self._conn.execute("""INSERT INTO alert_deliveries(event_id, channel, attempts, next_try)
                           VALUES (?,?,1,?) ON CONFLICT(event_id,channel) DO UPDATE SET
                           attempts=attempts+1,next_try=excluded.next_try""", (event_id, channel, now + 60))
        return True

    def finish_delivery(self, event_id, channel, success, error):
        with self.transaction():
            self._conn.execute("""UPDATE alert_deliveries SET last_error=?, next_try=?,
                               delivered_at=COALESCE(?,delivered_at) WHERE event_id=? AND channel=?""",
                               ("" if success else error[:200], time.time() + (1800 if success else 0),
                                now_str() if success else None, event_id, channel))
            if success:
                self.mark_alert_event_delivered(event_id)

    def list_alert_events(
        self,
        *,
        event_type: str | None = None,
        source_kind: str | None = None,
        code: str | None = None,
        limit: int = 80, rule_name="", day="", delivery="", before=None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if event_type and str(event_type).upper() != "ALL":
            clauses.append("event_type = ?")
            params.append(str(event_type).upper())
        if source_kind and str(source_kind).lower() != "all":
            clauses.append("source_kind = ?")
            params.append(str(source_kind))
        if code:
            clauses.append("code = ?")
            params.append(str(code).strip())
        for expr, value in (("rule_name LIKE ?", "%" + rule_name + "%" if rule_name else ""),
                            ("date(created_at)=?", day), ("id < ?", before)):
            if value:
                clauses.append(expr)
                params.append(value)
        if delivery in ("0", "1"):
            clauses.append("delivered=?")
            params.append(int(delivery))
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM alert_events {where_sql} ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(300, int(limit))))
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["delivered"] = bool(d.get("delivered"))
                d["deliveries"] = [dict(x) for x in self._conn.execute(
                    "SELECT * FROM alert_deliveries WHERE event_id=?", (d["id"],))]
                try:
                    d["meta"] = json.loads(d.get("meta_json") or "{}")
                except Exception:
                    d["meta"] = {}
                out.append(d)
            return out

    def read_state(self, key):
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else {}

    def save_state(self, key, value):
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO kv_settings(key,value) VALUES (?,?)",
                               (key, json.dumps(value, ensure_ascii=False)))
            self._commit_if_outer()

    def get_pool_baseline(self, pool_key: str) -> dict[str, str] | None:
        key = f"pool_baseline:{pool_key}"
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return None
            try:
                data = json.loads(row["value"])
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except Exception:
                pass
            return None

    def save_pool_baseline(self, pool_key: str, codes_map: dict[str, str]) -> None:
        key = f"pool_baseline:{pool_key}"
        val = json.dumps({str(k): str(v) for k, v in codes_map.items()}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO kv_settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, val),
            )
            self._commit_if_outer()

    # ---------- v2.1 自定义规则草稿持久化 ----------
    def _row_to_custom_rule(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d.get("enabled"))
        try:
            d["conditions"] = json.loads(d.get("conditions_json") or "[]")
        except Exception:
            d["conditions"] = []
        return d

    def save_custom_rule(
        self,
        *,
        name: str,
        description: str = "",
        raw_prompt: str = "",
        conditions: list[dict[str, Any]],
        scope: str = "all",
        enabled: bool = True,
        rule_id: int | None = None,
    ) -> dict[str, Any]:
        ts = now_str()
        cond_json = json.dumps(conditions, ensure_ascii=False)
        sc = scope if scope in ("all", "etf", "stock") else "all"
        with self._lock:
            if rule_id is not None:
                self._conn.execute(
                    """
                    UPDATE custom_rules SET
                        name=?, description=?, raw_prompt=?, conditions_json=?, scope=?, enabled=?, updated_at=?
                    WHERE id=?
                    """,
                    (str(name).strip()[:80], str(description)[:240], str(raw_prompt)[:500], cond_json, sc, int(bool(enabled)), ts, int(rule_id)),
                )
                rid = int(rule_id)
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO custom_rules(name, description, raw_prompt, conditions_json, scope, enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(name).strip()[:80], str(description)[:240], str(raw_prompt)[:500], cond_json, sc, int(bool(enabled)), ts, ts),
                )
                rid = int(cur.lastrowid)
            self._conn.execute("UPDATE custom_rules SET verified_version=1 WHERE id=?", (rid,))
            self._commit_if_outer()
            row = self._conn.execute("SELECT * FROM custom_rules WHERE id = ?", (rid,)).fetchone()
            return self._row_to_custom_rule(row)

    def list_custom_rules(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if enabled_only:
                rows = self._conn.execute("SELECT * FROM custom_rules WHERE enabled = 1 ORDER BY id DESC").fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM custom_rules ORDER BY id DESC").fetchall()
            return [self._row_to_custom_rule(r) for r in rows]

    def toggle_custom_rule(self, rule_id: int, enabled: bool) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE custom_rules SET enabled = ?, updated_at = ? WHERE id = ? AND verified_version=1",
                (1 if enabled else 0, now_str(), int(rule_id)),
            )
            self._commit_if_outer()
            return cur.rowcount > 0

    def delete_custom_rule(self, rule_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM custom_rules WHERE id = ?", (int(rule_id),))
            self._commit_if_outer()
            return cur.rowcount > 0

    def cleanup_bloat(self, *, kline_max_age_days: int = 7) -> dict[str, Any]:
        """按保留上限瘦身 review_journal / observations / minutes:* / 旧 kline_cache，绝不触碰核心用户数据。"""
        from pathlib import Path as _Path

        db_file = _Path(self.db_path)
        wal_file = _Path(str(db_file) + "-wal")
        before = (db_file.stat().st_size if db_file.exists() else 0) + (wal_file.stat().st_size if wal_file.exists() else 0)
        cutoff = time.time() - max(1, int(kline_max_age_days)) * 86400
        review_deleted = 0
        obs_deleted = 0
        minutes_deleted = 0
        kline_deleted = 0
        policy_deleted = 0
        fund_flow_deleted = 0

        with self._lock:
            tables = {r[0] for r in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "review_journal" in tables:
                cur = self._conn.execute(
                    "DELETE FROM review_journal WHERE id NOT IN (SELECT id FROM review_journal ORDER BY id DESC LIMIT 500)"
                )
                review_deleted = int(cur.rowcount or 0)
            if "observations" in tables:
                cur = self._conn.execute(
                    "DELETE FROM observations WHERE id NOT IN (SELECT id FROM observations ORDER BY id DESC LIMIT 500)"
                )
                obs_deleted = int(cur.rowcount or 0)
            if "policy_news" in tables:
                cur = self._conn.execute(
                    "DELETE FROM policy_news WHERE id NOT IN (SELECT id FROM policy_news ORDER BY pub_date DESC, id DESC LIMIT 2000)"
                )
                policy_deleted = int(cur.rowcount or 0)
            if "fund_flow_snapshots" in tables:
                keep_dates = [
                    r[0]
                    for r in self._conn.execute(
                        "SELECT DISTINCT snap_date FROM fund_flow_snapshots ORDER BY snap_date DESC LIMIT 5"
                    ).fetchall()
                ]
                if keep_dates:
                    ph = ",".join("?" for _ in keep_dates)
                    cur = self._conn.execute(f"DELETE FROM fund_flow_snapshots WHERE snap_date NOT IN ({ph})", keep_dates)
                    fund_flow_deleted = int(cur.rowcount or 0)
            rows = self._conn.execute("SELECT key FROM kv_settings WHERE key LIKE 'minutes:%' ORDER BY key DESC").fetchall()
            by_code: dict[str, list[str]] = {}
            for (k,) in rows:
                parts = str(k).split(":")
                if len(parts) >= 3:
                    by_code.setdefault(parts[1], []).append(k)
            for keys in by_code.values():
                for old_k in keys[7:]:
                    self._conn.execute("DELETE FROM kv_settings WHERE key = ?", (old_k,))
                    minutes_deleted += 1
            cur = self._conn.execute(
                "DELETE FROM kline_cache WHERE updated_at < ? OR cache_key LIKE 'manual_screen:%'",
                (cutoff,),
            )
            kline_deleted = int(cur.rowcount or 0)
            self._conn.commit()
            try:
                self._conn.execute("VACUUM")
            except Exception:
                pass
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass

        after = (db_file.stat().st_size if db_file.exists() else 0) + (wal_file.stat().st_size if wal_file.exists() else 0)
        return {
            "ok": True,
            "review_deleted": review_deleted,
            "observations_deleted": obs_deleted,
            "minutes_deleted": minutes_deleted,
            "kline_deleted": kline_deleted,
            "policy_news_deleted": policy_deleted,
            "fund_flow_deleted": fund_flow_deleted,
            "size_before_mb": round(before / (1024 * 1024), 2),
            "size_after_mb": round(after / (1024 * 1024), 2),
            "reclaimed_mb": round(max(0, before - after) / (1024 * 1024), 2),
        }

    # ---- 政策新闻持久层（v3.6.0） ----

    def upsert_policy_news(self, items: list[dict[str, Any]], max_rows: int = 2500) -> int:
        """批量落库部委政策新闻（按 URL 唯一去重；若旧记录含 showTitle( 脏标题则同步自愈）。"""
        if not items:
            return 0
        now = now_str()
        inserted = 0
        with self._lock:
            for item in items:
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip()
                pub_date = str(item.get("date") or item.get("pub_date") or "").strip()[:10]
                source = str(item.get("source") or "").strip()
                if not url or not title:
                    continue
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO policy_news (title, url, pub_date, source, created_at) VALUES (?, ?, ?, ?, ?)",
                    (title, url, pub_date, source, now),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += 1
                else:
                    self._conn.execute(
                        "UPDATE policy_news SET title = ?, pub_date = CASE WHEN ? != '' THEN ? ELSE pub_date END "
                        "WHERE url = ? AND (title LIKE 'showTitle(%' OR title LIKE '%showTitle(%')",
                        (title, pub_date, pub_date, url),
                    )
            if max_rows > 0:
                self._conn.execute(
                    "DELETE FROM policy_news WHERE id NOT IN (SELECT id FROM policy_news ORDER BY pub_date DESC, id DESC LIMIT ?)",
                    (int(max_rows),),
                )
            self._commit_if_outer()
        return inserted

    def query_policy_news(
        self,
        department: str = "",
        keyword: str = "",
        *,
        departments: list[str] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """按部委、重点部委集合与历史关键词查询政策新闻（按日期倒序），返回 (rows, total)。"""
        clauses: list[str] = []
        params: list[Any] = []
        dept = str(department or "").strip()
        if dept and dept != "全部部门":
            clauses.append("(source = ? OR source LIKE ?)")
            params.extend([dept, f"%{dept}%"])
        elif departments:
            clean_depts = [str(x).strip() for x in departments if str(x).strip()]
            if clean_depts:
                placeholders = ",".join("?" for _ in clean_depts)
                clauses.append(f"source IN ({placeholders})")
                params.extend(clean_depts)
        kw = str(keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            clauses.append("(title LIKE ? OR source LIKE ?)")
            params.extend([like, like])
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        safe_limit = max(1, min(int(limit or 100), 200))
        safe_offset = max(0, int(offset or 0))
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) FROM policy_news{where_sql}", params).fetchone()[0]
            )
            rows = self._conn.execute(
                f"SELECT id, title, url, pub_date, source, created_at FROM policy_news{where_sql} "
                "ORDER BY pub_date DESC, id DESC LIMIT ? OFFSET ?",
                params + [safe_limit, safe_offset],
            ).fetchall()
        return [dict(r) for r in rows], total

    def get_policy_key_depts(self, default_list: list[str]) -> list[str]:
        saved = self.read_state("policy_key_depts")
        if isinstance(saved, list) and saved:
            out: list[str] = []
            seen: set[str] = set()
            for x in saved:
                s = str(x or "").strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
            if out:
                return out
        return list(default_list)

    def save_policy_key_depts(self, depts: list[str], default_list: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for x in depts or []:
            s = str(x or "").strip()
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        if not cleaned:
            cleaned = list(default_list)
        self.save_state("policy_key_depts", cleaned)
        return cleaned

    # ---- 板块/概念资金流向快照（v3.7.0） ----

    def save_fund_flow_snapshot(
        self,
        kind: str,
        items: list[dict[str, Any]],
        snap_date: str,
        snap_time: str,
        *,
        keep_days: int = 7,
    ) -> int:
        if not items:
            return 0
        k = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
        sdate = str(snap_date or "").strip()[:10]
        stime = str(snap_time or "").strip()[:5]
        rows = [
            (
                k,
                str(it.get("code") or "").strip(),
                str(it.get("name") or "").strip(),
                float(it.get("net_inflow") or 0.0),
                float(it["change_pct"]) if it.get("change_pct") is not None else None,
                sdate,
                stime,
            )
            for it in items
            if str(it.get("code") or "").strip() and str(it.get("name") or "").strip()
        ]
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO fund_flow_snapshots "
                "(kind, code, name, net_inflow, change_pct, snap_date, snap_time) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            if keep_days > 0:
                keep_dates = [
                    r[0]
                    for r in self._conn.execute(
                        "SELECT DISTINCT snap_date FROM fund_flow_snapshots ORDER BY snap_date DESC LIMIT ?",
                        (int(keep_days),),
                    ).fetchall()
                ]
                if keep_dates:
                    ph = ",".join("?" for _ in keep_dates)
                    self._conn.execute(f"DELETE FROM fund_flow_snapshots WHERE snap_date NOT IN ({ph})", keep_dates)
            self._commit_if_outer()
        return len(rows)

    def get_fund_flow_dates(self, limit: int = 15) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT snap_date FROM fund_flow_snapshots ORDER BY snap_date DESC LIMIT ?",
                (max(1, int(limit or 15)),),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get_fund_flow_latest_by_date(self, kind: str, snap_date: str = "") -> tuple[list[dict[str, Any]], str, str]:
        k = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
        with self._lock:
            sdate = str(snap_date or "").strip()[:10]
            if not sdate:
                row = self._conn.execute(
                    "SELECT snap_date FROM fund_flow_snapshots WHERE kind = ? ORDER BY snap_date DESC LIMIT 1",
                    (k,),
                ).fetchone()
                sdate = str(row[0]) if row else ""
            if not sdate:
                return [], "", ""
            trow = self._conn.execute(
                "SELECT snap_time FROM fund_flow_snapshots WHERE kind = ? AND snap_date = ? ORDER BY snap_time DESC LIMIT 1",
                (k, sdate),
            ).fetchone()
            stime = str(trow[0]) if trow else ""
            if not stime:
                return [], sdate, ""
            rows = self._conn.execute(
                "SELECT code, name, net_inflow, change_pct FROM fund_flow_snapshots "
                "WHERE kind = ? AND snap_date = ? AND snap_time = ? ORDER BY net_inflow DESC",
                (k, sdate, stime),
            ).fetchall()
        return [dict(r) for r in rows], sdate, stime

    def get_fund_flow_curve(self, kind: str, code: str, snap_date: str = "") -> tuple[list[dict[str, Any]], str]:
        k = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
        c = str(code or "").strip()
        with self._lock:
            sdate = str(snap_date or "").strip()[:10]
            if not sdate:
                row = self._conn.execute(
                    "SELECT snap_date FROM fund_flow_snapshots WHERE kind = ? AND code = ? ORDER BY snap_date DESC LIMIT 1",
                    (k, c),
                ).fetchone()
                sdate = str(row[0]) if row else ""
            if not sdate:
                return [], ""
            rows = self._conn.execute(
                "SELECT snap_time AS time, net_inflow, change_pct FROM fund_flow_snapshots "
                "WHERE kind = ? AND code = ? AND snap_date = ? ORDER BY snap_time ASC",
                (k, c, sdate),
            ).fetchall()
        return [dict(r) for r in rows], sdate

    # ==================== 提示词选股推荐记录 (v4.1.0) ====================
    def save_prompt_stock_picks(self, records: list[dict[str, Any]]) -> int:
        if not records:
            return 0
        now_s = now_str()
        inserted = 0
        with self._lock:
            for rec in records:
                code = str(rec.get("code") or "").strip()
                job_id = str(rec.get("job_id") or "").strip()
                prompt_key = str(rec.get("prompt_key") or "").strip()
                if not code or not job_id or not prompt_key:
                    continue
                risks = rec.get("risks") if isinstance(rec.get("risks"), list) else []
                self._conn.execute(
                    """INSERT OR REPLACE INTO prompt_stock_picks (
                        job_id, prompt_key, prompt_label, prompt_category, prompt_style,
                        code, name, recommended_at, snapshot_at, rec_price,
                        basis, conclusion, risks_json, model_name, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        job_id,
                        prompt_key,
                        str(rec.get("prompt_label") or prompt_key),
                        str(rec.get("prompt_category") or ""),
                        str(rec.get("prompt_style") or ""),
                        code,
                        str(rec.get("name") or code),
                        str(rec.get("recommended_at") or now_s),
                        str(rec.get("snapshot_at") or ""),
                        float(rec.get("rec_price") or 0.0),
                        str(rec.get("basis") or ""),
                        str(rec.get("conclusion") or ""),
                        json.dumps(risks, ensure_ascii=False),
                        str(rec.get("model_name") or ""),
                        now_s,
                    ),
                )
                inserted += 1
            self._commit_if_outer()
        return inserted

    def list_prompt_stock_picks(
        self,
        prompt_key: str = "",
        category: str = "",
        code: str = "",
        limit: int = 200,
        include_pruned: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_pruned:
            clauses.append("COALESCE(status, 'active') = 'active'")
        pk = str(prompt_key or "").strip()
        cat = str(category or "").strip()
        kw = str(code or "").strip()
        if pk:
            clauses.append("prompt_key = ?")
            params.append(pk)
        if cat:
            clauses.append("prompt_category = ?")
            params.append(cat)
        if kw:
            clauses.append("(code LIKE ? OR name LIKE ? OR prompt_label LIKE ?)")
            like = f"%{kw}%"
            params.extend([like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(500, int(limit or 200)))
        params.append(lim)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM prompt_stock_picks {where_sql} ORDER BY recommended_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["risks"] = json.loads(d.pop("risks_json", "[]") or "[]")
            except Exception:
                d["risks"] = []
            out.append(d)
        return out

    def delete_prompt_stock_pick(self, pick_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM prompt_stock_picks WHERE id = ?", (int(pick_id),))
            self._commit_if_outer()
            return cur.rowcount > 0

    def clear_prompt_stock_picks(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM prompt_stock_picks")
            self._commit_if_outer()
            return cur.rowcount

    def prune_prompt_stock_picks(self, codes: list[str], reason: str = "") -> int:
        clean = [str(c).strip() for c in codes if str(c).strip()]
        if not clean:
            return 0
        placeholders = ",".join("?" for _ in clean)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE prompt_stock_picks SET status = 'pruned', prune_reason = ? WHERE code IN ({placeholders}) AND COALESCE(status, 'active') = 'active'",
                [str(reason or "复核未通过")[:160], *clean],
            )
            self._commit_if_outer()
            return cur.rowcount

    def restore_pruned_picks(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE prompt_stock_picks SET status = 'active', prune_reason = '' WHERE status = 'pruned'"
            )
            self._commit_if_outer()
            return cur.rowcount

    # ==================== 用户自定义提示词 (v4.2.0) ====================
    def list_custom_prompts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM custom_prompts ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_custom_prompt(self, prompt_key: str) -> dict[str, Any] | None:
        pk = str(prompt_key or "").strip()
        if not pk:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM custom_prompts WHERE prompt_key = ?",
                (pk,),
            ).fetchone()
        return dict(row) if row else None

    def save_custom_prompt(self, payload: dict[str, Any], prompt_key: str = "") -> dict[str, Any]:
        now_s = now_str()
        pk = str(prompt_key or "").strip()
        with self._lock:
            if pk:
                existing = self._conn.execute(
                    "SELECT prompt_key FROM custom_prompts WHERE prompt_key = ?",
                    (pk,),
                ).fetchone()
                if not existing:
                    raise ValueError("未找到要编辑的自定义提示词")
                self._conn.execute(
                    """UPDATE custom_prompts
                       SET label = ?, kind = ?, category = ?, group_key = ?,
                           style = ?, purpose = ?, guide = ?, requires_symbol = ?, updated_at = ?
                       WHERE prompt_key = ?""",
                    (
                        str(payload["label"]),
                        str(payload["kind"]),
                        str(payload["category"]),
                        str(payload["group_key"]),
                        str(payload["style"]),
                        str(payload["purpose"]),
                        str(payload["guide"]),
                        int(bool(payload.get("requires_symbol"))),
                        now_s,
                        pk,
                    ),
                )
            else:
                pk = f"custom_{uuid.uuid4().hex[:8]}"
                self._conn.execute(
                    """INSERT INTO custom_prompts (
                        prompt_key, label, kind, category, group_key,
                        style, purpose, guide, requires_symbol, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        pk,
                        str(payload["label"]),
                        str(payload["kind"]),
                        str(payload["category"]),
                        str(payload["group_key"]),
                        str(payload["style"]),
                        str(payload["purpose"]),
                        str(payload["guide"]),
                        int(bool(payload.get("requires_symbol"))),
                        now_s,
                        now_s,
                    ),
                )
            self._commit_if_outer()
            row = self._conn.execute(
                "SELECT * FROM custom_prompts WHERE prompt_key = ?",
                (pk,),
            ).fetchone()
        return dict(row)

    def delete_custom_prompt(self, prompt_key: str) -> bool:
        pk = str(prompt_key or "").strip()
        if not pk:
            return False
        with self._lock:
            cur = self._conn.execute("DELETE FROM custom_prompts WHERE prompt_key = ?", (pk,))
            self._commit_if_outer()
            return cur.rowcount > 0

    # ==================== AI 选股 · 分析记录 (v4.3.0) ====================
    def save_prompt_analysis_record(self, rec: dict[str, Any]) -> int:
        now_s = now_str()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO prompt_analysis_records (
                    job_id, prompt_key, prompt_label, prompt_category, scope,
                    target_code, target_name, analyzed_at, model_summary,
                    consensus_label, consensus_summary, stance, data_summary,
                    report_markdown, model_results_json, cross_validation_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(rec.get("job_id") or ""),
                    str(rec.get("prompt_key") or ""),
                    str(rec.get("prompt_label") or ""),
                    str(rec.get("prompt_category") or ""),
                    str(rec.get("scope") or "market_analysis"),
                    str(rec.get("target_code") or ""),
                    str(rec.get("target_name") or ""),
                    str(rec.get("analyzed_at") or now_s),
                    str(rec.get("model_summary") or ""),
                    str(rec.get("consensus_label") or ""),
                    str(rec.get("consensus_summary") or ""),
                    str(rec.get("stance") or ""),
                    str(rec.get("data_summary") or ""),
                    str(rec.get("report_markdown") or ""),
                    json.dumps(rec.get("model_results") or [], ensure_ascii=False),
                    json.dumps(rec.get("cross_validation") or {}, ensure_ascii=False),
                    now_s,
                ),
            )
            self._commit_if_outer()
            return int(cur.lastrowid)

    def list_prompt_analysis_records(
        self,
        *,
        prompt_key: str = "",
        category: str = "",
        query: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if prompt_key:
            clauses.append("prompt_key = ?")
            params.append(prompt_key)
        if category:
            clauses.append("prompt_category = ?")
            params.append(category)
        if query:
            like = f"%{query}%"
            clauses.append("(target_code LIKE ? OR target_name LIKE ? OR prompt_label LIKE ? OR consensus_summary LIKE ?)")
            params.extend([like, like, like, like])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(300, int(limit or 100)))
        params.append(lim)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM prompt_analysis_records{where} ORDER BY analyzed_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["model_results"] = json.loads(d.pop("model_results_json", "[]") or "[]")
            except Exception:
                d["model_results"] = []
            try:
                d["cross_validation"] = json.loads(d.pop("cross_validation_json", "{}") or "{}")
            except Exception:
                d["cross_validation"] = {}
            out.append(d)
        return out

    def delete_prompt_analysis_record(self, record_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM prompt_analysis_records WHERE id = ?", (int(record_id),))
            self._commit_if_outer()
            return cur.rowcount > 0
