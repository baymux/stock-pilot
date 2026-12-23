"""仅用于人工研究和计划。偏好只能收紧已有风控，不能替代日线信号。"""
from __future__ import annotations

import math

from .config import calc_fee

# 单票、总仓、距 20 日均线上限、最低量比、20 日均线斜率下限。
PROFILES = {
    "steady": ("稳健", 0.10, 30, 2.0, 0.8, 0.0),
    "normal": ("正常", 0.15, 45, 3.5, 1.0, 0.0),
    "active": ("激进", 0.20, 60, 5.0, 1.3, 0.5),
}


def limits(regime, profile):
    if not profile:
        return regime
    if profile not in PROFILES:
        raise ValueError("未知策略偏好")
    label, single, total, *_ = PROFILES[profile]
    return {**regime, "profile": profile, "profile_label": label, "single_cap": single,
            "max_pos_pct": min(total, regime.get("max_pos_pct", 40))}


def evaluate(analysis, profile, i=-1):
    """所有特征只取截至 i 的已知行情。量比基准为前五根日线均量。"""
    bars = analysis.get("bars") or []
    if i < 0:
        i = len(bars) - 1
    label, single, total, bias_limit, volume_min, slope_min = PROFILES[profile]
    result = {"profile": profile, "label": label, "version": 1, "passed": False,
              "checks": [], "reason": "缺少 25 个交易日的完整价格或成交量", "sample": i + 1}
    if i < 24:
        return result
    window = bars[i-24:i+1]
    closes = [float(b.get("close") or 0) for b in window]
    volumes = [float(b.get("volume") or 0) for b in window[-6:]]
    dates = [str(b.get("time") or "")[:10] for b in window]
    if (any(not math.isfinite(v) or v <= 0 for v in closes + volumes)
            or not dates[0] or dates != sorted(set(dates))):
        return result
    ma = sum(closes[-20:]) / 20
    slope = (ma / (sum(closes[:20]) / 20) - 1) * 100
    bias = (closes[-1] / ma - 1) * 100
    ratio = volumes[-1] * 5 / sum(volumes[:-1])
    tests = [
        (0 <= bias <= bias_limit, f"相对 20 日均线 {bias:+.2f}%（要求 0 至 {bias_limit:g}%）"),
        (slope >= slope_min, f"20 日均线近 5 日变化 {slope:+.2f}%（至少 {slope_min:g}%）"),
        (ratio >= volume_min, f"成交量是前 5 日均量的 {ratio:.2f} 倍（至少 {volume_min:g} 倍）"),
    ]
    result.update(passed=all(ok for ok, _ in tests), as_of=window[-1]["time"],
                  checks=[{"ok": ok, "text": text} for ok, text in tests],
                  reason=next((text for ok, text in tests if not ok), "趋势、价格和成交量均符合"))
    return result


def history(analysis, profile, cfg):
    """单标的条件回放，不重叠。信号次日开盘买一手，第五日收盘按费用估算。"""
    bars = analysis.get("bars") or []
    returns = []
    i = 24
    while i + 5 < len(bars):
        if not evaluate(analysis, profile, i)["passed"]:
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
    return {"count": len(returns), "positive": sum(r > 0 for r in returns),
            "mean": round(sum(returns)/len(returns), 2) if returns else None,
            "worst": round(min(returns), 2) if returns else None}
