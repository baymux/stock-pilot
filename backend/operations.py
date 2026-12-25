"""本地观测与隔离恢复演练。采样记录不能单独证明外部验收通过。"""
from pathlib import Path
import sqlite3
import time
import tempfile

from . import market, observation
from .calendar_cn import get_trading_phase


VERSION = "3.5.1"
STARTED = time.monotonic()


def snapshot_status(db):
    rows = []
    for scope in ("ashare", "etf"):
        attempt = db.get_kline_cache("market_snapshot:last_attempt:v1:"+scope)
        complete = db.get_kline_cache("market_snapshot:complete:v1:"+scope)
        rows.append(dict(scope=scope, latest=attempt[0] if attempt else {},
                         last_complete=complete[0]["meta"] if complete else {}))
    return rows


def observe(db, fault=""):
    now = market.now_cn()
    phase = get_trading_phase(now)
    day = phase["market_date"]
    rows = market.get_data_capability_matrix(db)
    coverage = [{k: r[k] for k in ("purpose", "status", "ok_count", "fail_count", "updated_at")}
                for r in rows if r["updated_at"]]
    with db.transaction(immediate=True):
        today = db.read_state("runtime:"+day)
        state = dict(phase, version=VERSION, uptime_s=int(time.monotonic()-STARTED),
                     sources=coverage, fault=fault, account=db.get_real_account())
        state.update(db.runtime_counts(day))
        state.update(build=observation.BUILD)
        observation.record(db, now, state)
        previous = today.get(phase["phase"], {})
        changed = (previous.get("fault") != fault or previous.get("sources") != coverage
                   or previous.get("build") != observation.BUILD
                   or previous.get("quantity_mismatch") != state["quantity_mismatch"])
        if changed or previous.get("market_time", "")[:15] != phase["market_time"][:15]:
            db.record_review("runtime", day, state)
            today[phase["phase"]] = state
            db.save_state("runtime:"+day, today)
        return today


def _counts(conn):
    tables = ("operation_plans", "user_holdings", "holding_logs", "custom_rules", "ai_pick_history",
              "alert_events", "review_journal", "alert_deliveries", "manual_receipts")
    counts = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=\'observations\'").fetchone():
        counts["observations"] = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    counts["account"] = conn.execute("SELECT cash,deposited_capital,account_version FROM real_account").fetchall()
    counts["batches"] = conn.execute("SELECT cache_key,updated_at FROM kline_cache WHERE cache_key LIKE 'market_snapshot:complete:%' ORDER BY cache_key").fetchall()
    return counts


def verify_backup(path):
    """源文件只读。恢复到临时位置核对账本和完整性，绝不覆盖运行库。"""
    start = time.monotonic()
    if Path(str(path)+"-wal").exists():
        raise ValueError("备份仍有写入，请关闭后再核对")
    uri = Path(path).resolve().as_uri()+"?mode=ro&immutable=1"
    with tempfile.TemporaryDirectory() as folder:
        original = sqlite3.connect(uri, uri=True)
        restored = sqlite3.connect(str(Path(folder)/"restore.db"))
        try:
            original.backup(restored)
            if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or _counts(original) != _counts(restored):
                raise ValueError("隔离恢复核对不通过，请保留上一份备份")
            return dict(integrity="ok", version=VERSION, checked=len(_counts(restored)),
                        elapsed_ms=round((time.monotonic()-start)*1000, 1))
        finally:
            restored.close()
            original.close()
