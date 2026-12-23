"""Stock Pilot 观察期取证。只读公开数据，以内存库运行，不连接账户或通知渠道。"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from uuid import uuid4

from backend import calendar_cn as cal
from backend import market
from backend.db import Database
from backend.market_snapshot import fetch_market_snapshot
from backend.observation import SLOTS, slot

CODES = ("510300", "159915", "600036")


def check_quotes():
    try:
        quotes = market.fetch_tencent_batch_quotes(list(CODES))
    except (
        OSError,
        HTTPException,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
    ) as exc:
        return {"failure": type(exc).__name__, "requested": len(CODES), "live": 0}
    records = {}
    for c in CODES:
        q = quotes.get(c) or {}
        price = q.get("price")
        f = market.evaluate_quote_freshness(q)
        records[c] = {
            "time": q.get("market_time"),
            "price": price if price and math.isfinite(price) else None,
            "state": f["state"],
        }
    return {
        "requested": len(CODES),
        "live": sum(r["state"] == "live" for r in records.values()),
        "rows": records,
    }


def collect(build, full=False):
    before = cal.now_cn()
    record = {
        "start": before.isoformat(),
        "build": build,
        "source": "tencent",
        "quotes": check_quotes(),
    }
    if full:
        db = Database(":memory:")
        try:
            for scope in ("etf", "ashare"):
                try:
                    result = fetch_market_snapshot(db, scope=scope, force_refresh=True)
                    meta = result["meta"]
                    record[scope] = {
                        k: meta.get(k)
                        for k in (
                            "batch_id",
                            "complete",
                            "started_at",
                            "finished_at",
                            "declared_total",
                            "raw_count",
                            "invalid_count",
                            "unique_count",
                            "pages_fetched",
                            "pages_expected",
                            "retries",
                            "excluded_scope_count",
                            "duplicate_count",
                            "price_dates",
                            "coverage_pct",
                            "source",
                            "priced_count",
                        )
                    }
                    if meta.get("error"):
                        err = str(meta["error"]).lower()
                        record[scope]["failure"] = next(
                            (
                                k
                                for k, pattern in (
                                    ("connection_closed", "remote end closed"),
                                    ("timeout", "timed out"),
                                    ("rate_limit", "429"),
                                    ("invalid_page", "结构"),
                                )
                                if pattern in err
                            ),
                            "incomplete",
                        )
                    record[scope]["ok"] = bool(
                        result["ok"]
                        and meta["complete"]
                        and meta["unique_count"] == len(result["rows"])
                    )
                except (
                    OSError,
                    HTTPException,
                    RuntimeError,
                    ValueError,
                    TypeError,
                    KeyError,
                ) as exc:
                    record[scope] = {"ok": False, "failure": type(exc).__name__}
        finally:
            db.close()
    end = cal.now_cn()
    record["end"] = end.isoformat()
    record["slot"] = (
        slot(before)
        if before.date() == end.date() and slot(before) == slot(end)
        else "boundary"
    )
    return record


def summarize(records, build):
    by_day = defaultdict(set)
    for rec in records:
        if rec["build"] != build:
            continue
        start, end = (datetime.fromisoformat(rec[k]) for k in ("start", "end"))
        if start.tzinfo is None or end.tzinfo is None or end < start:
            raise ValueError("观察时间缺时区或顺序错误")
        day = start.astimezone(cal.CN_TZ).date()
        if (
            day == end.astimezone(cal.CN_TZ).date()
            and rec["slot"] == slot(start) == slot(end)
            and rec["slot"] in SLOTS
        ):
            by_day[day].add(rec["slot"])
    rows = []
    streak = 0
    if not by_day:
        return rows
    day = min(by_day)
    while day <= max(by_day):
        if not cal.is_calendar_known(day):
            streak = 0
        elif cal.is_trading_day(day):
            missed = [k for k in SLOTS if k not in by_day[day]]
            streak = 0 if missed else streak + 1
            rows.append(
                [
                    str(day),
                    len(by_day[day]),
                    " ".join(missed),
                    streak,
                    "待核对故障、账本与投递",
                ]
            )
        day += timedelta(days=1)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--build", required=True, help="候选构建标识，禁止填写账号或令牌")
    p.add_argument(
        "--full", action="store_true", help="在线采集两类市场快照，保留批次汇总"
    )
    p.add_argument("--summary-only", action="store_true", help="仅离线汇总现有证据")
    args = p.parse_args()
    root = args.directory
    root.mkdir(parents=True, exist_ok=True)
    if not args.summary_only:
        record = collect(args.build, args.full)
        ident = record["start"][:19].replace(":", "") + "-" + uuid4().hex[:8]
        tmp = root / (ident + ".tmp")
        tmp.write_text(
            json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        tmp.rename(root / ("probe-" + ident + ".json"))
        print(
            record["slot"],
            record["quotes"].get("live"),
            "实时有效",
            {s: record[s]["ok"] for s in ("etf", "ashare") if s in record},
        )
    records = (
        json.loads(f.read_text(encoding="utf-8"))
        for f in sorted(root.glob("probe-*.json"))
    )
    days = summarize(records, args.build)
    with (root / "coverage.csv").open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(
            [
                [
                    "日期",
                    "有记录时段",
                    "缺少时段",
                    "连续五时段有记录的天数",
                    "人工复核",
                ],
                *days,
            ]
        )
    print(
        "最多连续完整采样",
        max((r[3] for r in days), default=0),
        "天。仅表示有记录，未替代人工签收。",
    )


if __name__ == "__main__":
    main()
