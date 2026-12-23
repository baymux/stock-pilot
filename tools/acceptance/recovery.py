"""隔离数据库演练。全程禁止外联，只对新临时库执行写入、备份和恢复。"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from backend.db import Database


def balance(db):
    return {
        "cash": db.get_real_account()["cash"],
        "open_qty": sum(p["qty"] for p in db.list_holdings(status="open")),
        "logs": len(db.list_holding_logs()),
        "net": round(sum(p["net_pnl"] or 0 for p in db.list_holding_logs()), 2),
        "rules": [
            [r["raw_prompt"], r["conditions"], r["enabled"]]
            for r in db.list_custom_rules()
        ],
        "alerts": [
            [r["event_type"], r["code"], r["delivered"]] for r in db.list_alert_events()
        ],
        "budget": db.get_risk_config()["usable_budget"],
        "baseline": db.get_pool_baseline("fixture"),
        "snapshot": db.get_kline_cache("fixture")[0],
        "integrity": db._conn.execute("PRAGMA integrity_check").fetchone()[0],
    }


def check(root, parts):
    path = root / "working.db"
    backup = root / "backup.db"
    db = Database(str(path))
    try:
        db.adjust_real_account("set", deposited_capital=20000, cash=20000)
        db.save_pool_baseline("fixture", {"600036": "合成"})
        db.set_kline_cache("fixture", {"id": "sample", "complete": True})
        db.save_custom_rule(
            name="样本",
            raw_prompt="股价低于10元",
            conditions=[{"field": "close", "op": "<", "value": 10}],
            enabled=False,
        )
        db.save_risk_config({"usable_budget": 4321})
        db.add_alert_event(event_type="FIXTURE", code="600036", title="隔离测试")
        h = db.create_or_add_holding(
            code="600036",
            name="合成",
            is_etf=False,
            qty=100 * parts,
            price=10,
            stop_loss=9.7,
            bought_date="2026-01-05",
        )
        before = balance(db)
        db.backup_to(backup)
        try:
            with db.transaction(immediate=True):
                db.save_pool_baseline("fixture", {})
                raise InterruptedError("模拟写入中断")
        except InterruptedError:
            pass
        if balance(db) != before:
            raise AssertionError("事务中断后记录发生变化")
    finally:
        db.close()
    start = monotonic()
    db = Database(str(backup))
    try:
        if before != balance(db) or before["integrity"] != "ok":
            raise AssertionError("恢复数据与备份时点不一致")
        db.backup_to(root / "recovered.db")
    finally:
        db.close()
    db = Database(str(root / "recovered.db"))
    try:
        if before != balance(db):
            raise AssertionError("恢复时状态变化")
        restore_ms = round((monotonic() - start) * 1000, 2)
        for n in range(parts):
            db.record_holding_trade(
                h["id"], "TRIM" if n + 1 < parts else "SELL", 100, 11
            )
        after = balance(db)
        expected = round(100 * parts - 5 - 5.55 * parts, 2)
        return {
            "parts": parts,
            "restore_ms": restore_ms,
            "before": before,
            "after": after,
            "expected_gain": expected,
            "ok": after["cash"] == round(20000 + expected, 2)
            and after["net"] == expected
            and after["open_qty"] == 0
            and after["logs"] == parts + 1
            and after["integrity"] == "ok",
        }
    finally:
        db.close()


def exercise():
    result = []
    with patch("socket.socket.connect", side_effect=AssertionError("禁止外联")):
        for parts in (1, 2, 3):
            with TemporaryDirectory() as tmp:
                result.append(check(Path(tmp), parts))
    return result


if __name__ == "__main__":
    rows = exercise()
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    if not all(r["ok"] for r in rows):
        raise SystemExit(1)
