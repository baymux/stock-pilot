"""仅用于人工研究和计划。偏好只能收紧已有风控，不能替代日线信号。"""
from __future__ import annotations

import math
import hashlib
import json
from datetime import date, datetime
from typing import Any

from .config import calc_fee

# 单票、总仓、距 20 日均线上限、最低量比、20 日均线斜率下限。
PROFILES = {
    "steady": ("稳健", 0.10, 30, 2.0, 0.8, 0.0),
    "normal": ("正常", 0.15, 45, 3.5, 1.0, 0.0),
    "active": ("激进", 0.20, 60, 5.0, 1.3, 0.5),
}


def budget_limit(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("预算必须为非负金额")
    try:
        amount = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("预算必须为非负金额") from None
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("预算必须为非负金额")
    return round(amount, 2)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:20]


def identify(contract, code, cfg):
    contract.update(code=code, account="real", version=3, risk_version=fingerprint(cfg),
                    market="沪市" if code.startswith(("5", "6", "9")) else "深市")
    fields = ("account_version", "risk_version", "price", "quote_time", "quote_state", "code",
              "profile", "allowed_qty", "fee_yuan", "budget_cap", "regime_cap", "allowed_direction",
              "max_amount_yuan", "reason_code", "version")
    contract["decision_id"] = fingerprint({k: contract.get(k) for k in fields})
    return contract


def effective_budget(cfg, requested=None):
    limit = budget_limit(cfg.get("usable_budget", 0))
    return min(limit, budget_limit(requested)) if requested is not None else limit


def valid_window(rows, calendar=None):
    try:
        dates = [date.fromisoformat(str(row["time"])[:10]) for row in rows]
    except (KeyError, ValueError, TypeError):
        return False
    if not dates or dates != sorted(set(dates)):
        return False
    if calendar is not None:
        expected = [d for d in calendar if dates[0].isoformat() <= d <= dates[-1].isoformat()]
        return [d.isoformat() for d in dates] == expected
    return not any(r.get("trading_day") is False for r in rows)


def manual_limits(value):
    """一次保存一对百分比。None 恢复使用档位，不修改模拟盘。"""
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"single", "total"}
            or any(type(x) is not int for x in value.values())
            or not 1 <= value["single"] <= value["total"] <= 100):
        raise ValueError("实盘仓位须为 1 至 100 的整数，单只不能超过总仓")
    return value


def limits(regime, profile, cfg=None):
    cap = budget_limit(regime.get("max_pos_pct", 40))
    if cap > 100:
        raise ValueError("总仓上限不得超过 100%")
    regime = {**regime, "max_pos_pct": cap}
    override = manual_limits((cfg or {}).get("real_position_limits"))
    if override:
        regime.update(single_cap=override["single"]/100, market_cap=cap, manual=True,
                      max_pos_pct=min(cap, override["total"]))
    if not profile:
        return regime
    if profile not in PROFILES:
        raise ValueError("未知策略偏好")
    label, single, total, *_ = PROFILES[profile]
    if not override:
        regime.update(single_cap=single, max_pos_pct=min(total, cap), market_cap=cap)
    return {**regime, "profile": profile, "profile_label": label}


def volume_pace(bars, quote):
    """仅盘中日线使用报价时间。线性估算，不伪造历史分时量。"""
    if len(bars) < 6 or not quote or quote.get("state") != "live":
        return None
    try:
        stamp = datetime.fromisoformat(quote["quote_time"])
        if str(bars[-1]["time"])[:10] != stamp.date().isoformat():
            return None
        t = stamp.hour * 60 + stamp.minute + stamp.second / 60
        if not (570 <= t < 690 or 780 <= t < 897):
            return None
        minutes = t - 570 if t < 690 else 120 + t - 780
        vols = [float(b["volume"]) for b in bars[-6:]]
        if any(not math.isfinite(v) or v <= 0 for v in vols):
            return None
        ratio = vols[-1] * 5 / sum(vols[:-1])
        return {"minutes": round(minutes, 2), "raw": ratio,
                "ratio": ratio * 240 / minutes if minutes >= 5 else None}
    except (KeyError, TypeError, ValueError):
        return None


def evaluate(analysis, profile, i=-1, *, quote=None):
    """所有特征只取截至 i 的已知行情。量比基准为前五根日线均量。"""
    bars = analysis.get("bars") or []
    current = i < 0
    if current:
        i = len(bars) - 1
        quote = quote or analysis.get("quote_freshness")
    label, single, total, bias_limit, volume_min, slope_min = PROFILES[profile]
    result = {"profile": profile, "label": label, "version": 1, "passed": False,
              "checks": [], "reason": "缺少 25 个交易日的完整价格或成交量", "sample": i + 1}
    if i < 24:
        return result
    window = bars[i-24:i+1]
    if len(window) != 25 or not valid_window(window, analysis.get("trading_dates")):
        return dict(result, reason="日期无效、重复、乱序或交易日不完整")
    try:
        closes = [float(b.get("close") or 0) for b in window]
        volumes = [float(b.get("volume") or 0) for b in window]
    except (TypeError, ValueError):
        return result
    if any(not math.isfinite(v) or v <= 0 for v in closes + volumes):
        return result
    volumes = volumes[-6:]
    ma = sum(closes[-20:]) / 20
    slope = (ma / (sum(closes[:20]) / 20) - 1) * 100
    bias = (closes[-1] / ma - 1) * 100
    ratio = volumes[-1] * 5 / sum(volumes[:-1])
    metric = "成交量是前 5 日均量的"
    if current and quote and quote.get("state") == "live":
        pace = volume_pace(window, quote)
        if not pace:
            return dict(result, reason="日线与盘中报价不一致，等待更新")
        if pace["ratio"] is None:
            return dict(result, reason="开盘未满 5 分钟，等待量能样本")
        result.update(volume_pace=pace,version=2)
        clock=analysis.get("same_clock") or {}
        moment=quote["quote_time"]
        hm=moment[11:16]
        clock_valid = (
            clock.get("version") == "same-minute-v1"
            and clock.get("code") == analysis.get("code")
            and clock.get("trade_date") == moment[:10]
            and clock.get("hm") == ("11:30" if hm == "13:00" else hm)
            and bool(clock.get("baseline")) and clock["baseline"] > 0
            and clock.get("shares", -1) >= 0
            and math.isfinite(clock["shares"] / clock["baseline"])
        )
        if clock_valid:
            ratio = clock["shares"] / clock["baseline"]
            metric = f"{clock['hm']} 同刻成交股数为前五日同刻中位数的"
            result["same_clock"] = clock
        else:
            # 本地尚未攒齐 5 日完整分时时平滑退回盘中估算量速，避免死锁全市场筛选
            ratio = pace["ratio"]
            metric = "盘中估算量速（5日同刻积累中）是前 5 日均量的"
            result["same_clock_missing"] = True
    bias_text = f"{bias:+.2f}"
    if not 0 <= bias <= bias_limit and 0 <= float(bias_text) <= bias_limit:
        bias_text = f"{bias:+.6f}"
    ratio_text=f"{ratio:.2f}" if ratio>=volume_min or round(ratio,2)<volume_min else f"{ratio:.8g}"
    tests = [
        (0 <= bias <= bias_limit, f"相对 20 日均线 {bias_text}%（要求 0 至 {bias_limit:g}%）"),
        (slope >= slope_min, f"20 日均线近 5 日变化 {slope:+.2f}%（至少 {slope_min:g}%）"),
        (ratio >= volume_min, f"{metric} {ratio_text} 倍（至少 {volume_min:g} 倍）"),
    ]
    result.update(passed=all(ok for ok, _ in tests), as_of=window[-1]["time"],
                  checks=[{"ok": ok, "text": text} for ok, text in tests],
                  reason=next((text for ok, text in tests if not ok), "趋势、价格和成交量均符合"))
    return result


def history(analysis, profile, cfg):
    """单标的条件回放，不重叠。信号次日开盘买一手，第五日收盘按费用估算。"""
    bars = analysis.get("bars") or []
    returns = []
    skipped = {}
    i = 24
    while i + 5 < len(bars):
        check = evaluate(analysis, profile, i)
        if not check["passed"] or not valid_window(bars[i:i+6], analysis.get("trading_dates")):
            reason = check["reason"] if not check["passed"] else "回放窗口日期无效"
            skipped[reason] = skipped.get(reason, 0) + 1
            i += 1
            continue
        entry, exit_bar = bars[i+1], bars[i+5]
        buy, sell = float(entry.get("open") or 0)*100, float(exit_bar.get("close") or 0)*100
        times = [str(b.get("time") or "")[:10] for b in bars[i:i+6]]
        if (times == sorted(set(times)) and all(math.isfinite(x) and x > 0 for x in
                (buy, sell, float(entry.get("volume") or 0), float(exit_bar.get("volume") or 0)))):
            cost = buy + calc_fee(buy, "BUY", analysis["is_etf"], cfg)
            net = sell - calc_fee(sell, "SELL", analysis["is_etf"], cfg)
            returns.append((net / cost - 1) * 100)
        i += 6
    return {"skipped": skipped, "count": len(returns), "positive": sum(r > 0 for r in returns),
            "mean": round(sum(returns)/len(returns), 2) if returns else None,
            "worst": round(min(returns), 2) if returns else None}
