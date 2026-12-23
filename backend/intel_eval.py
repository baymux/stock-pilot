# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 与 A/B/C 情报来源可追溯归因审计 + 渠道预算降级（v1.5）。

功能：
  1. 脱敏敏感凭据（redact_sensitive），防止日志/导出泄露 Key、Token、Webhook。
  2. 渠道每日调用预算控制（check_and_consume_channel_budget），超限仅暂停该渠道不影响主行情。
  3. 记录每次信号（含 actionable / watch / blocked / ai_opposed），按 1/3/5/10/20 日回报与 MAE 归因。
"""

import re
from datetime import datetime
from typing import Any, Callable

from .db import Database, today_str
from .market import fetch_klines

_SECRET_PATTERNS = [
    (re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"), "sk-***"),
    (re.compile(r"(tvly-[A-Za-z0-9_\-]{8,})"), "tvly-***"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]{8,}", re.IGNORECASE), r"\1***"),
    (re.compile(r"(hook/)[A-Za-z0-9_\-]{8,}"), r"\1***"),
    (re.compile(r"(access_token=)[A-Za-z0-9_\-]{6,}", re.IGNORECASE), r"\1***"),
]


def redact_sensitive(text: str) -> str:
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def check_and_consume_channel_budget(
    db: Database,
    channel_id: str,
    est_cost_cny: float = 0.0,
) -> tuple[bool, str]:
    """检查并扣减情报渠道当日请求配额；超限返回 (False, 降级提示)。"""
    cfg = db.get_risk_config()
    limit = int(cfg.get("intel_channel_daily_limit", 50) or 0)
    today = today_str()
    used = db.get_channel_usage(today, channel_id)
    if limit > 0 and used >= limit:
        return False, f"渠道 {channel_id} 今日已达限额（{used}/{limit}），已自动降级暂停（不影响核心行情与持仓预警）。"
    new_cnt = db.increment_channel_usage(today, channel_id, est_cost_cny=est_cost_cny)
    return True, f"渠道 {channel_id} 今日已用 {new_cnt}" + (f"/{limit}" if limit > 0 else "（不限）")


def _calc_lag_minutes(published_at: str, first_seen_at: str) -> float | None:
    if not published_at or not first_seen_at:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            p_dt = datetime.strptime(published_at[: len(fmt) + 2].strip(), fmt)
            s_dt = datetime.strptime(first_seen_at[:19], "%Y-%m-%d %H:%M:%S")
            return round(max(0.0, (s_dt - p_dt).total_seconds() / 60.0), 1)
        except Exception:
            continue
    return None


def record_signal_audit(
    db: Database,
    *,
    code: str,
    name: str,
    is_etf: bool,
    direction: str = "BULL",
    entry_price: float = 0.0,
    channel_group: str = "tech_only",
    decision_status: str = "watch",
    block_reason: str = "",
    strategy_version: str = "v1.6",
    model_version: str = "",
    source_url: str = "",
    published_at: str = "",
    first_seen_at: str = "",
    api_cost_est: float = 0.0,
    signal_date: str = "",
    meta: dict[str, Any] | None = None,
) -> int:
    sdate = signal_date or today_str()
    seen = first_seen_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lag = _calc_lag_minutes(published_at, seen)
    return db.add_signal_eval(
        {
            "signal_date": sdate,
            "code": str(code).strip(),
            "name": str(name or code).strip(),
            "is_etf": bool(is_etf),
            "direction": str(direction or "BULL").upper(),
            "entry_price": float(entry_price or 0.0),
            "channel_group": str(channel_group or "tech_only"),
            "decision_status": str(decision_status or "watch"),
            "block_reason": redact_sensitive(block_reason)[:240],
            "strategy_version": str(strategy_version or "v1.6"),
            "model_version": str(model_version or ""),
            "source_url": str(source_url or "")[:300],
            "published_at": str(published_at or "")[:32],
            "first_seen_at": seen,
            "discovery_lag_min": lag,
            "api_cost_est": float(api_cost_est or 0.0),
            "meta": meta or {},
        }
    )


def evaluate_signal_outcomes(
    ctx: Any,
    *,
    limit: int = 200,
    price_lookup: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """统计所有已记录信号（含被拦截项）在 1/3/5/10/20 日后的表现及 A/B/C 渠道对比。"""
    db: Database = ctx.db
    rows = db.list_signal_evals(limit=limit)
    horizons = (1, 3, 5, 10, 20)
    kline_cache: dict[str, list[dict[str, Any]]] = {}

    def _default_lookup(code: str, signal_date: str) -> dict[str, Any]:
        if code not in kline_cache:
            try:
                m = fetch_klines(db, code, period="1d", limit=120, force_refresh=False)
                kline_cache[code] = m.get("bars") or []
            except Exception:
                kline_cache[code] = []
        bars = kline_cache[code]
        if not bars:
            return {"window_status": "missing_bars"}
        sd = str(signal_date or "")[:10]
        start_idx = next((i for i, b in enumerate(bars) if str(b["time"])[:10] >= sd), None)
        if start_idx is None:
            return {"window_status": "outside_window"}
        # 若信号日早于行情窗口起点（超过 10 个自然日），严禁拿最早可见日冒充信号日
        try:
            sd_d = datetime.strptime(sd, "%Y-%m-%d").date()
            bar_d = datetime.strptime(str(bars[start_idx]["time"])[:10], "%Y-%m-%d").date()
            if (bar_d - sd_d).days > 10:
                return {"window_status": "outside_window"}
        except Exception:
            return {"window_status": "invalid_date"}
        base = float(bars[start_idx]["close"])
        if base <= 0:
            return {}
        out: dict[str, Any] = {}
        min_low = base
        for h in horizons:
            ti = start_idx + h
            if ti < len(bars):
                c = float(bars[ti]["close"])
                out[f"r{h}d"] = round((c - base) / base * 100.0, 2)
                for j in range(start_idx + 1, ti + 1):
                    min_low = min(min_low, float(bars[j]["low"]))
        out["mae_pct"] = round((min_low - base) / base * 100.0, 2)
        return out

    lookup_fn = price_lookup or _default_lookup
    by_group: dict[str, list[dict[str, Any]]] = {}
    by_status: dict[str, list[dict[str, Any]]] = {}
    enriched: list[dict[str, Any]] = []

    for r in rows:
        metrics = lookup_fn(r["code"], r["signal_date"]) or {}
        rec = {**r, "outcomes": metrics}
        enriched.append(rec)
        by_group.setdefault(str(r["channel_group"]), []).append(rec)
        by_status.setdefault(str(r["decision_status"]), []).append(rec)

    def _agg(items: list[dict[str, Any]]) -> dict[str, Any]:
        r5s = [float(x["outcomes"]["r5d"]) for x in items if "r5d" in x["outcomes"] and x["outcomes"]["r5d"] is not None]
        maes = [float(x["outcomes"]["mae_pct"]) for x in items if "mae_pct" in x["outcomes"] and x["outcomes"]["mae_pct"] is not None]
        lags = [float(x["discovery_lag_min"]) for x in items if x.get("discovery_lag_min") is not None]
        avg_r5 = round(sum(r5s) / len(r5s), 2) if r5s else None
        win_5d = round(sum(1 for v in r5s if v > 0) / len(r5s) * 100.0, 1) if r5s else None
        avg_mae = round(sum(maes) / len(maes), 2) if maes else None
        return {
            "count": len(items),
            "evaluated_5d_count": len(r5s),
            "avg_r5d_pct": avg_r5,
            "win_rate_5d": win_5d,
            "avg_mae_pct": avg_mae,
            "avg_lag_min": round(sum(lags) / len(lags), 1) if lags else None,
            "lag_coverage_pct": round(len(lags) / len(items) * 100.0, 1) if items else 0.0,
            "total_api_cost_cny": round(sum(float(x.get("api_cost_est") or 0.0) for x in items), 4),
        }

    group_labels = {
        "tech_only": "A组 · 纯技术指标",
        "tech_news": "B组 · 技术+公告/快讯/热搜",
        "tech_news_x": "C组 · 技术+公告+X/社交",
    }
    status_labels = {
        "actionable": "符合规则待核对",
        "watch": "观察区",
        "blocked": "风控/排雷拦截",
        "ai_opposed": "AI 反方反对",
    }

    return {
        "total_signals": len(enriched),
        "by_channel_group": [
            {"key": k, "label": group_labels.get(k, k), **_agg(v)}
            for k, v in sorted(by_group.items())
        ],
        "by_decision_status": [
            {"key": k, "label": status_labels.get(k, k), **_agg(v)}
            for k, v in sorted(by_status.items())
        ],
        "channel_usage_today": db.list_channel_usage_today(today_str()),
        "recent_items": enriched[:40],
        "note": "含被拦截信号与 AI 反对信号；未经校准的模型评分不显示为获利概率。",
    }
