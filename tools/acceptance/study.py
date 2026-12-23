"""独立的偏好过滤对照。只读输入文件，不读取应用数据库或模型凭据。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from itertools import product
from pathlib import Path
from statistics import mean

from backend import backtest, calendar_cn, profiles
from backend.calendar_cn import CN_TZ
from backend.config import calc_fee

CAPITAL = (5000, 20000, 100000)
WARMUP = 60
BENCH = ("000300", "000905", "510300")


def data_key(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def validate(book):
    """固定同一个日期网格，缺行时拒绝通过删除交易日或前填生成成交价。"""
    if not all(book.get(code) for code in BENCH):
        raise ValueError("缺少基准")
    dates = [x["time"] for x in book["000300"]["bars"]]
    if len(dates) < 150 or dates != sorted(set(dates)):
        raise ValueError("样本需至少 150 个严格递增的日期")
    for d in dates:
        if date.fromisoformat(d).isoformat() != d:
            raise ValueError("交易日格式异常")
    first, last = map(date.fromisoformat, (dates[0], dates[-1]))
    if (last - first).days > len(dates) * 3:
        raise ValueError("日期跨度过大")
    given = set(dates)
    d = first
    while d <= last:
        if calendar_cn.is_calendar_known(d) and calendar_cn.is_trading_day(d) != (
            str(d) in given
        ):
            raise ValueError(f"交易日历不匹配 {d}")
        d += timedelta(days=1)
    for c, expected in zip(BENCH, ("index", "index", "etf")):
        if book[c]["pool"] != expected:
            raise ValueError(f"{c} 基准类型不符")
    for code, meta in book.items():
        if not meta or [x["time"] for x in meta["bars"]] != dates:
            raise ValueError(f"{code} 与基准日期不一致，请核对原始数据")
        if meta["pool"] != "index" and meta.get("adjust") != "qfq":
            raise ValueError(f"{code} 缺少前复权口径")
        if (
            meta["pool"] not in ("stock", "index", "etf")
            or (meta["pool"] == "etf") != meta["is_etf"]
        ):
            raise ValueError(f"{code} 资产类型不符")
        for x in meta["bars"]:
            if not (
                x["low"]
                <= min(x["open"], x["close"])
                <= max(x["open"], x["close"])
                <= x["high"]
            ):
                raise ValueError(f"{code} 价格区间不符")
            if not all(
                math.isfinite(x[k]) and x[k] > 0
                for k in ("open", "close", "low", "high")
            ):
                raise ValueError(f"{code} {x['time']} 价格无效")
    if not all(any(m["pool"] == a for m in book.values()) for a in ("stock", "etf")):
        raise ValueError("缺少资产样本或基准")
    return dates


def filters(pool, profile, days):
    return {
        days[i]: [
            c
            for c, m in sorted(pool.items())
            if profiles.evaluate(m, profile, i)["passed"]
        ]
        for i in range(WARMUP, len(days) - 1)
    }


def reviewed(eligible, reviews, key):
    """只接纳逐日留档、收盘后至当日结束前已有的研究意见，不补写缺日。"""
    if not reviews or not any(eligible.values()):
        return None
    result = {}
    models = set()
    evidence = set()
    for day, codes in eligible.items():
        if not codes:
            result[day] = []
            continue
        r = reviews.get(day)
        if not r:
            return None
        ts = datetime.fromisoformat(r["as_of"])
        if ts.tzinfo is None:
            raise ValueError("AI 时点须包含时区")
        local = ts.astimezone(CN_TZ)
        selected = r["selected"]
        if not isinstance(r.get("model"), str) or not isinstance(
            r.get("evidence_id"), str
        ):
            raise TypeError("无效模型或证据标识")
        models.add(r["model"])
        if (
            len(models) != 1
            or r["evidence_id"] in evidence
            or local.date().isoformat() != day
            or local.hour < 15
            or not r.get("model")
            or not r.get("evidence_id")
            or r.get("origin") != "model"
            or r.get("candidates") != codes
            or r.get("configuration") != key
            or r.get("decision") not in ("PICK", "ABSTAIN")
            or not isinstance(selected, list)
            or (r["decision"] == "PICK") != bool(selected)
            or len(set(selected)) != len(selected)
            or not set(selected) <= set(codes)
        ):
            raise ValueError(f"{day} 的 AI 证据与候选配置不匹配")
        evidence.add(r["evidence_id"])
        result[day] = sorted(selected)
    return result


def buy_hold(bars, cash, bps):
    price = bars[0]["close"] * (1 + bps / 10000)
    qty = int(cash / price / 100) * 100
    while qty > 0:
        need = round(qty * price + calc_fee(qty * price, "BUY", True), 2)
        if need <= cash:
            return round((bars[-1]["close"] * qty - need) / cash * 100, 4)
        qty -= 100
    return None


def reconcile(result, pool, initial):
    """按撮合顺序独立复算每笔金额、方向、费用和每个收盘时点的现金及持仓。"""
    cash, paid, held = initial, 0, {}
    events = defaultdict(list)
    for e in result["execution_audit"]:
        if e["date"] <= e["signal_date"]:
            raise ValueError("同日或逆序撮合")
        if e["outcome"] == "fill":
            events[e["date"]].append(e)
    for day, balance, fees, positions in result["ledger"]:
        for e in events.pop(day, []):
            code, qty, side = e["code"], e["qty"], e["side"]
            amount = round(qty * e["price"], 2)
            fee = calc_fee(amount, side, pool[code]["is_etf"])
            if side == "SELL":
                if held.pop(code, None) != qty:
                    raise ValueError("平仓与持仓不符")
                cash = round(cash + amount - fee, 2)
            else:
                if code in held or qty <= 0 or qty % 100:
                    raise ValueError("重复买入或股数不符")
                held[code] = qty
                cash = round(cash - amount - fee, 2)
            paid = round(paid + fee, 2)
            if cash < 0 or cash != e["cash"] or fee != e["fee"]:
                raise ValueError("成交金额或费用不符")
        if balance != cash or paid != fees or held != {v[0]: v[1] for v in positions}:
            raise ValueError("当日持仓、费用或余额不符")
    if events or paid != result["total_fees"]:
        raise ValueError("账外成交或费用不符")


def regimes(ledger, index, cash, events):
    """仅做事后归因。按前一交易日的沪深 300 近 20 日涨幅分组。"""
    buckets = {k: [] for k in ("up", "down", "flat")}
    dates = {k: [] for k in buckets}
    by_day = defaultdict(list)
    for e in events:
        if e["outcome"] == "fill":
            by_day[e["date"]].append(e["code"])
    for i, (day, balance, _, positions) in enumerate(ledger, WARMUP):
        if day != index[i]["time"] or balance < 0:
            raise ValueError("账本日期或现金异常")
        trend = index[i - 1]["close"] / index[i - 21]["close"] - 1
        group = "up" if trend > 0.03 else "down" if trend < -0.03 else "flat"
        equity = round(balance + sum(pos[1] * pos[3] for pos in positions), 2)
        dates[group].append(day)
        buckets[group].append(equity / cash - 1)
        cash = equity
    return {
        k: {
            "days": len(v),
            "dates": dates[k],
            "fills": sum(len(by_day[d]) for d in dates[k]),
            "symbols": sorted({c for d in dates[k] for c in by_day[d]}),
            "mean_daily_pct": round(mean(v) * 100, 6) if v else None,
        }
        for k, v in buckets.items()
    }


def periods(ledger, pool, initial):
    """用逐日账本独立核算换手、最大回撤区间与估算的滑点金额。"""
    opens = {c: {x["time"]: x["open"] for x in m["bars"]} for c, m in pool.items()}
    previous = {}
    peak = initial
    high_day = ledger[0][0]
    worst = traded = equity_total = 0
    drawdown = None
    daily = []
    for day, balance, fees, positions in ledger:
        current = {v[0]: v[1] for v in positions}
        for c in sorted(current.keys() | previous.keys()):
            delta = abs(current.get(c, 0) - previous.get(c, 0))
            traded += delta * opens[c][day]
        previous = current
        equity = round(balance + sum(v[1] * v[3] for v in positions), 2)
        equity_total += equity
        daily.append([day, round(balance, 2), equity, fees])
        if equity >= peak:
            peak, high_day = equity, day
        dd = 1 - equity / peak
        if dd > worst:
            worst, drawdown = dd, [high_day, day]
    return {
        "turnover_over_mean_equity_pct": round(
            traded * len(ledger) / equity_total * 100, 2
        ),
        "notional": round(traded, 2),
        "max_dd_pct": round(worst * 100, 2),
        "drawdown_period": drawdown,
        "daily": daily,
    }


def rolling(pool, allowed, cap, profile, bps, style="short"):
    """固定参数向前滚动，按互斥区间独立重置，不用未来窗口选择参数。"""
    days = len(next(iter(pool.values()))["bars"])
    folds = []
    for offset in range(0, days - WARMUP, 50):
        end = min(offset + WARMUP + 50, days)
        if end - offset - WARMUP < 2:
            folds.append({"status": "too_short", "days": end - offset - WARMUP})
            continue
        sample = {
            code: dict(meta, bars=meta["bars"][offset:end])
            for code, meta in pool.items()
        }
        window = next(iter(sample.values()))["bars"][WARMUP:]
        gate = {bar["time"]: allowed.get(bar["time"], []) for bar in window[:-1]}
        r = backtest.run_portfolio_backtest(
            sample,
            initial_cash=cap,
            style=style,
            audit=True,
            warmup_bars=WARMUP,
            slippage_bps=bps,
            profile=profile,
            entry_universe=gate,
        )
        reconcile(r, sample, cap)
        folds.append(
            {
                "status": "ok",
                "start": window[0]["time"],
                "end": window[-1]["time"],
                "return_pct": r["total_return_pct"],
                "closed": r["trade_count"],
                "entries": r["entry_filled_count"],
                "open": r["open_position_count"],
                "fee": r["total_fees"],
            }
        )
    return folds


def run(snapshot, reviews=None, bps=5.0, style="short"):
    if not math.isfinite(bps) or not (0 <= bps < 10000):
        raise ValueError("滑点需在 [0, 10000) 基点内")
    book = snapshot["instruments"]
    dates = validate(book)
    # 最后 40% 单独冷启动，用此前 60 日预热，不从样本内带入持仓。
    split = int(len(dates) * 0.6)
    train_end = WARMUP + (split - WARMUP) * 2 // 3
    rows, runs, manifests = [], {}, {}
    for asset, profile in product(("stock", "etf"), ("steady", "normal", "active")):
        label, *_ = profiles.PROFILES[profile]
        metrics = {}
        for part, start, end in (
            ("history", 0, train_end),
            ("validation", train_end - WARMUP, split),
            ("holdout", split - WARMUP, len(dates)),
        ):
            pool = {
                k: dict(v, bars=v["bars"][start:end])
                for k, v in book.items()
                if v["pool"] == asset and not v.get("benchmark_only")
            }
            index = {k: book[k]["bars"][start:end] for k in BENCH}
            allowed = filters(pool, profile, dates[start:end])
            for cap, ai in product(CAPITAL, (False, True)):
                key = f"{asset}-{profile}-{cap}"
                if style != "short":
                    key = style + "-" + key
                rowid = key + ("-ai" if ai else "-base")
                row = metrics.setdefault(
                    rowid,
                    {
                        "run": rowid,
                        "asset": asset,
                        "profile": label,
                        "capital": cap,
                        "ai": ai,
                    },
                )
                manifests.setdefault(key, {})[part] = allowed
                gate = (
                    reviewed(allowed, (reviews or {}).get(key, {}), key)
                    if ai
                    else allowed
                )
                if ai and gate is not None:
                    checked = [
                        (reviews or {})[key][d] for d, codes in allowed.items() if codes
                    ]
                    model = checked[0]["model"]
                    if row.setdefault("model", model) != model:
                        raise ValueError(f"{key} 的模型在不同区间发生变化")
                    row[part + "_decisions"] = len(checked)
                    row[part + "_abstain"] = sum(
                        e["decision"] == "ABSTAIN" for e in checked
                    )
                if gate is None:
                    row[part] = "缺历史模型证据"
                    continue
                r = backtest.run_portfolio_backtest(
                    pool,
                    initial_cash=cap,
                    style=style,
                    audit=True,
                    profile=profile,
                    entry_universe=gate,
                    benchmark_bars=index["000300"],
                    slippage_bps=bps,
                    warmup_bars=WARMUP,
                )
                if len(r["ledger"]) != end - start - WARMUP:
                    raise ValueError("日账本覆盖不完整")
                reconcile(r, pool, cap)
                r["regime_stats"] = regimes(
                    r["ledger"], index["000300"], cap, r["execution_audit"]
                )
                r["audit_detail"] = periods(r["ledger"], pool, cap)
                r["audit_detail"]["estimated_slippage"] = round(
                    r["audit_detail"]["notional"] * bps / 10000, 2
                )
                if (
                    abs(r["audit_detail"]["daily"][-1][2] - r["final_equity"]) > 0.01
                    or abs(r["audit_detail"]["max_dd_pct"] - r["max_drawdown_pct"])
                    > 0.011
                ):
                    raise ValueError("账本与回测汇总不符")
                runs.setdefault(rowid, {})[part] = r
                row[part] = "已回放"
                row[part + "_pct"] = r["total_return_pct"]
                if part == "holdout":
                    r["folds"] = rolling(pool, gate, cap, profile, bps, style)
                    row["entries"] = r["entry_filled_count"]
                    row["rejected"] = r["rejected_total"]
                    row["cost_limit"] = r["rejection_counts"].get("cost_limit", 0)
                    row["insufficient_cash"] = r["rejection_counts"][
                        "insufficient_cash"
                    ]
                    row["flat_folds"] = sum(f.get("entries") == 0 for f in r["folds"])
                    row["folds"] = sum(f["status"] == "ok" for f in r["folds"])
                    row["turnover_over_mean_equity_pct"] = r["audit_detail"][
                        "turnover_over_mean_equity_pct"
                    ]
                    row["estimated_slippage"] = r["audit_detail"]["estimated_slippage"]
                    pnl = [x["net_pnl"] for x in r["trades"]]
                    positive = [p for p in pnl if p > 0]
                    negative = [p for p in pnl if p < 0]
                    row.update(
                        fees=r["total_fees"],
                        trades=len(pnl),
                        drawdown=r["max_drawdown_pct"],
                        utilization=r["avg_utilization_pct"],
                        open_positions=r["open_position_count"],
                        win_pct=round(len(positive) * 100 / len(pnl), 2)
                        if pnl
                        else None,
                        profit_loss_ratio=round(mean(positive) / -mean(negative), 4)
                        if positive and negative
                        else None,
                    )
                    for c, bs in index.items():
                        b = (
                            buy_hold(bs[WARMUP:], cap, bps)
                            if c == "510300"
                            else round(
                                (bs[-1]["close"] / bs[WARMUP]["close"] - 1) * 100, 4
                            )
                        )
                        row["bench_" + c] = b
                        row["excess_" + c] = (
                            round(r["total_return_pct"] - b, 4)
                            if b is not None
                            else None
                        )
        for rid, row in metrics.items():
            if row["ai"] and row.get("holdout_pct") is not None:
                row["ai_delta_pct"] = round(
                    row["holdout_pct"] - metrics[rid[:-3] + "-base"]["holdout_pct"], 4
                )
            rows.append(row)
    return {
        "engine_id": data_key(
            {
                p.name: p.read_text(encoding="utf-8")
                for p in [
                    Path(__file__),
                    Path(backtest.__file__),
                    Path(profiles.__file__),
                    *(
                        Path(backtest.__file__).with_name(f)
                        for f in ("config.py", "indicators.py", "calendar_cn.py")
                    ),
                ]
            }
        ),
        "snapshot_id": data_key(snapshot),
        "review_id": data_key(reviews or {}),
        "style": style,
        "slippage_bps": bps,
        "dates": [dates[WARMUP], dates[split - 1], dates[split], dates[-1]],
        "intervals": {
            "history": [dates[WARMUP], dates[train_end - 1]],
            "validation": [dates[train_end], dates[split - 1]],
            "holdout": [dates[split], dates[-1]],
        },
        "profiles": profiles.PROFILES,
        "rows": rows,
        "runs": runs,
        "eligible": manifests,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--bps", type=float, default=5)
    parser.add_argument("--style", choices=("short", "trend"), default="short")
    args = parser.parse_args()
    study = run(
        json.loads(args.snapshot.read_text(encoding="utf-8")),
        json.loads(args.reviews.read_text(encoding="utf-8")) if args.reviews else {},
        args.bps,
        args.style,
    )
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "replay.json").write_text(
        json.dumps(study, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
    with (args.output / "matrix.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(dict.fromkeys(k for row in study["rows"] for k in row))
        )
        writer.writeheader()
        writer.writerows(study["rows"])
    print(
        study["dates"],
        "配置数",
        len(study["rows"]),
        "有样本外证据",
        sum("holdout_pct" in r for r in study["rows"]),
    )


if __name__ == "__main__":
    main()
