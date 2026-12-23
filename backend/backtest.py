# -*- coding: utf-8 -*-
from __future__ import annotations

"""组合级逐日净值回测与小资金/费用/滑点对照实验引擎（v1.4）。

核心保证：
  1. 共享单一资金池：绝不会出现“5000 元本金同时成交两笔 3000 元”。
  2. 确定性排序：同日候选按 (-score, code) 排序，倒序输入结果完全一致。
  3. 无未来数据：收盘确认信号，最早在下一交易日开盘撮合（含滑点与实际券商费率）。
  4. 完整逐日净值与回撤持续期 + 样本内/样本外（OOS）拆分。
  5. 基准缺失时超额收益明确返回 None 与 "不可计算"。
"""

from datetime import datetime
import math
from . import profiles
import hashlib
import json
from typing import Any

from .config import calc_fee, resolve_fee_rates
from .indicators import compute_indicators
from .market import fetch_csi_index_klines, fetch_klines


def _check_bar_tradable(bar: dict[str, Any]) -> tuple[bool, str]:
    """严格检查 K 线是否可撮合：缺失/非法开盘价、成交量缺失（None）或显式零量一律拒撮（H29）。"""
    try:
        price = float(bar.get("open") or 0)
        if not math.isfinite(price) or price <= 0 or bar.get("suspended"):
            return False, "missing_bar"
        if bar.get("volume") is None:
            return False, "missing_volume"
        volume = float(bar["volume"])
        if not math.isfinite(volume) or volume <= 0:
            return False, "zero_volume"
        if (bar.get("limit_up") and price >= float(bar["limit_up"]) or
                bar.get("limit_down") and price <= float(bar["limit_down"])):
            return False, "limit_price"
    except (ValueError, TypeError, OverflowError):
        return False, "missing_bar"
    return True, ""


# 实验室研究策略。参数在对照前固定，退出和仓位限制不依赖未来行情。
TREND_RULES = {"version": 1, "max_round_trip_bps": 80, "cooldown": 2,
               "max_days": 20, "take_profit": 0.06, "stop_loss": 0.03}


def _eval_daily_entry_signal(
    bars: list[dict[str, Any]],
    ind: dict[str, Any],
    i: int,
    style: str,
) -> tuple[bool, float]:
    """统一规则判断第 i 根收盘是否触发买入信号，返回 (enter, score)。"""
    ma20 = ind["ma20"]
    ma60 = ind["ma60"]
    bias20 = ind["bias20"]
    m20 = ma20[i]
    m20_p = ma20[i - 3] if i >= 3 else None
    m60 = ma60[i]
    b20 = bias20[i]
    b = bars[i]
    close = float(b["close"])
    opn = float(b["open"])
    pct = float(b.get("pct") or 0.0)

    if m20 is None or m20_p is None or b20 is None or pct > 4.0:
        return False, 0.0

    if style == "mid":
        enter = m60 is not None and m20 >= m60 and -2.0 <= b20 <= 3.8 and close > opn
    elif style == "long":
        enter = m60 is not None and close >= m60 * 0.99 and -3.0 <= b20 <= 3.0 and close >= float(bars[i - 1]["close"])
    else:
        enter = m20 >= m20_p * 0.998 and -1.5 <= b20 <= 3.2 and close > opn and pct >= 0.05

    if style == "trend":
        # 只在原短线信号上收紧准入，60 日均线向上且 20 日均线居上。
        prior = ma60[i - 5] if i >= 64 else None
        enter = enter and prior is not None and m60 is not None and m20 > m60 > prior > 0
    if not enter:
        return False, 0.0
    # 确定性评分：靠近均线（低乖离）+ 温和趋势更优先
    slope_pct = (m20 - m20_p) / m20_p * 100.0 if m20_p > 0 else 0.0
    score = round(60.0 + max(-10.0, min(20.0, slope_pct * 5.0)) - abs(b20) * 1.5, 4)
    return True, score


def _segment_stats(
    curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    start_equity: float | None = None,
) -> dict[str, Any]:
    if not curve:
        return {"days": 0, "return_pct": 0.0, "max_drawdown_pct": 0.0, "trade_count": 0, "win_rate": None}
    start_eq = float(start_equity) if (start_equity is not None and start_equity > 0) else float(curve[0]["equity"])
    end_eq = float(curve[-1]["equity"])
    ret_pct = round((end_eq - start_eq) / start_eq * 100.0, 2) if start_eq > 0 else 0.0
    peak = start_eq
    max_dd = 0.0
    for pt in curve:
        eq = float(pt["equity"])
        if eq >= peak:
            peak = eq
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    wins = sum(1 for t in trades if float(t["net_pnl"]) > 0)
    win_rate = round(wins / len(trades) * 100.0, 1) if trades else None
    return {
        "days": len(curve),
        "start_date": curve[0]["date"],
        "end_date": curve[-1]["date"],
        "return_pct": ret_pct,
        "max_drawdown_pct": round(max_dd, 2),
        "trade_count": len(trades),
        "win_rate": win_rate,
    }


def run_portfolio_backtest(
    bars_by_code: dict[str, dict[str, Any]],
    *,
    initial_cash: float = 10000.0,
    style: str = "short",
    risk_cfg: dict[str, Any] | None = None,
    slippage_bps: float = 0.0,
    max_pos_pct: float = 0.25,
    max_positions: int = 4,
    benchmark_bars: list[dict[str, Any]] | None = None,
    oos_ratio: float = 0.4,
    warmup_bars: int = 60,
    audit: bool = False,
    profile: str = "",
    entry_universe: dict[str, list[str]] | None = None,
    daily_scores=None, daily_caps=None,
) -> dict[str, Any]:
    """共享资金池的组合级逐日净值回测（严格确定性、次日开盘成交、T+1、买费分摊）。"""
    if style == "trend":
        tp_pct = TREND_RULES["take_profit"]
        sl_pct = TREND_RULES["stop_loss"]
        max_days = TREND_RULES["max_days"]
    elif style == "mid":
        tp_pct, sl_pct, max_days = 0.06, 0.05, 25
    elif style == "long":
        tp_pct, sl_pct, max_days = 0.12, 0.07, 60
    else:
        tp_pct, sl_pct, max_days = 0.02, 0.03, 8

    # 预处理并按代码排序保证完全确定性
    sorted_codes = sorted(bars_by_code.keys())
    total_cap = 1.0
    if profile:
        if profile not in profiles.PROFILES:
            raise ValueError("策略偏好无效")
        _, single, total, *_ = profiles.PROFILES[profile]
        max_pos_pct, total_cap = min(single, max_pos_pct), total / 100
    excluded = {}
    ind_map: dict[str, dict[str, Any]] = {}
    date_idx_map: dict[str, dict[str, int]] = {}
    all_dates_set: set[str] = set()
    for c in sorted_codes:
        bars = bars_by_code[c].get("bars") or []
        if len(bars) < max(20, warmup_bars + 2):
            continue
        if not profiles.valid_window(bars, bars_by_code[c].get("trading_dates")):
            excluded[c] = "日期无效、重复、乱序或交易日不完整"
            continue
        ind_map[c] = compute_indicators(bars)
        dim = {str(b["time"]): idx for idx, b in enumerate(bars)}
        date_idx_map[c] = dim
        for idx, b in enumerate(bars):
            if idx >= warmup_bars:
                all_dates_set.add(str(b["time"]))

    dates = sorted(all_dates_set)
    slip = max(0.0, float(slippage_bps)) / 10000.0
    cash = round(float(initial_cash), 2)
    positions: dict[str, dict[str, Any]] = {}
    ledger = []
    execution_audit = []
    exit_dates = {}
    sold_at = {}

    def trace(side, code, signal_day, date, outcome, **detail):
        if audit:
            execution_audit.append({"side": side, "code": code, "signal_date": signal_day,
                                    "date": date, "outcome": outcome, **detail})
    pending_entries: list[dict[str, Any]] = []
    pending_exits: dict[str, str] = {}
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    total_fees = 0.0
    signal_count = 0
    entry_filled_count = 0
    rejections: dict[str, int] = {
        "insufficient_cash": 0,
        "max_positions": 0,
        "already_held": 0,
        "missing_bar": 0,
        "zero_volume": 0,
    }
    peak_eq = cash
    max_dd = 0.0
    cur_dd_days = 0
    max_dd_days = 0
    util_samples: list[float] = []

    for d_i, d_str in enumerate(dates):
        # 1a. 先在开盘执行上一日收盘确认的卖出挂单（严格避免同收盘偷看成交）
        if pending_exits:
            for c in sorted(list(pending_exits.keys())):
                exit_reason = pending_exits.pop(c)
                pos = positions.get(c)
                if not pos:
                    continue
                idx = date_idx_map[c].get(d_str)
                if idx is None:
                    trace("SELL", c, exit_dates[c], d_str, "defer", reason="missing_bar")
                    # 停牌/缺 bar，顺延到下一个可交易日开盘
                    pending_exits[c] = exit_reason
                    continue
                tradable, reason = _check_bar_tradable(bars_by_code[c]["bars"][idx])
                if not tradable:
                    trace("SELL", c, exit_dates[c], d_str, "defer", reason=reason)
                    pending_exits[c] = exit_reason
                    continue
                raw_open = float(bars_by_code[c]["bars"][idx]["open"])
                fill_exit = round(raw_open * (1.0 - slip), 4)
                amt_sell = round(pos["qty"] * fill_exit, 2)
                sell_fee = calc_fee(amt_sell, "SELL", pos["is_etf"], risk_cfg=risk_cfg)
                amt_buy = round(pos["qty"] * pos["entry_price"], 2)
                net_pnl = round(amt_sell - sell_fee - amt_buy - pos["buy_fee"], 2)
                cost_tot = amt_buy + pos["buy_fee"]
                net_ret_pct = round(net_pnl / cost_tot * 100.0, 2) if cost_tot > 0 else 0.0
                cash = round(cash + amt_sell - sell_fee, 2)
                total_fees += sell_fee
                trace("SELL", c, exit_dates.pop(c), d_str, "fill", reason=exit_reason,
                      raw_open=raw_open, price=fill_exit, qty=pos["qty"], fee=sell_fee, cash=cash)
                trades.append(
                    {
                        "code": c,
                        "name": pos["name"],
                        "is_etf": pos["is_etf"],
                        "signal_date": pos["signal_date"],
                        "entry_date": pos["entry_date"],
                        "exit_date": d_str,
                        "entry_price": round(pos["entry_price"], 3 if pos["is_etf"] else 2),
                        "exit_price": round(fill_exit, 3 if pos["is_etf"] else 2),
                        "qty": pos["qty"],
                        "hold_days": d_i - int(pos["entry_d_i"]),
                        "fee_total": round(pos["buy_fee"] + sell_fee, 2),
                        "net_pnl": net_pnl,
                        "net_return_pct": net_ret_pct,
                        "exit_reason": exit_reason,
                    }
                )
                if style == "trend":
                    sold_at[c] = d_i
                del positions[c]

        # 1b. 再执行上一日收盘确认的买入挂单（严格 T+1：今天开盘买入，今天不可卖）
        if pending_entries:
            pending_entries.sort(key=lambda x: (-float(x["score"]), str(x["code"])))
            opened = 0
            for pe in pending_entries:
                daily_max = int((risk_cfg or {}).get("auto_max_daily_buys", 2))
                if daily_scores is not None and daily_max and opened >= daily_max:
                    trace("BUY", pe["code"], pe["signal_date"], d_str, "reject", reason="daily_max")
                    rejections["daily_max"] = rejections.get("daily_max", 0)+1
                    continue
                c = pe["code"]
                if c in positions:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason="already_held")
                    rejections["already_held"] += 1
                    continue
                if max_positions > 0 and len(positions) >= max_positions:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason="max_positions")
                    rejections["max_positions"] += 1
                    continue
                idx = date_idx_map[c].get(d_str)
                if idx is None:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason="missing_bar")
                    rejections["missing_bar"] += 1
                    continue
                meta = bars_by_code[c]
                is_etf = bool(meta.get("is_etf"))
                bar = meta["bars"][idx]
                tradable, rej_reason = _check_bar_tradable(bar)
                if not tradable:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason=rej_reason)
                    rejections[rej_reason] = rejections.get(rej_reason, 0) + 1
                    continue
                raw_open = float(bar["open"])
                fill_price = round(raw_open * (1.0 + slip), 4)
                cur_mv = 0.0
                for pc, pos in positions.items():
                    pi = date_idx_map[pc].get(d_str)
                    pv = float(bars_by_code[pc]["bars"][pi]["open"]) if pi is not None else float(pos["last_close"])
                    cur_mv += pos["qty"] * pv
                eq_now = cash + cur_mv
                budget = min(cash, eq_now * max_pos_pct, max(0, eq_now * total_cap - cur_mv))
                if daily_scores is not None:
                    cap = (daily_caps or {}).get(pe["signal_date"], 0)
                    budget = min(budget, eq_now * cap - cur_mv, (risk_cfg or {}).get("max_single_order_yuan", 20000))
                one_lot_fee = calc_fee(fill_price * 100.0, "BUY", is_etf, risk_cfg=risk_cfg)
                one_lot_cost = fill_price * 100.0 + one_lot_fee
                if budget < one_lot_cost:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason="insufficient_cash")
                    rejections["insufficient_cash"] += 1
                    continue
                lots = int(budget // (fill_price * 100))
                qty = lots * 100
                while lots >= 1:
                    amt = qty * fill_price
                    fee = calc_fee(amt, "BUY", is_etf, risk_cfg=risk_cfg)
                    if amt + fee <= budget + 1e-9:
                        break
                    lots -= 1
                    qty = lots * 100
                if qty < 100:
                    trace("BUY", c, pe["signal_date"], d_str, "reject", reason="insufficient_cash")
                    rejections["insufficient_cash"] += 1
                    continue
                amt = round(qty * fill_price, 2)
                fee = calc_fee(amt, "BUY", is_etf, risk_cfg=risk_cfg)
                if style == "trend":
                    # 用入场时的原始开盘价估计同价往返，不读取未来卖价。
                    proceeds = round(qty * round(raw_open * (1 - slip), 4), 2)
                    exit_fee = calc_fee(proceeds, "SELL", is_etf, risk_cfg=risk_cfg)
                    cost_bps = round((amt + fee - proceeds + exit_fee) * 10000 / amt, 4)
                    if cost_bps > TREND_RULES["max_round_trip_bps"]:
                        trace("BUY", c, pe["signal_date"], d_str, "reject", reason="cost_limit",
                              estimated_bps=cost_bps)
                        rejections["cost_limit"] = rejections.get("cost_limit", 0) + 1
                        continue
                cash = round(cash - amt - fee, 2)
                total_fees += fee
                trace("BUY", c, pe["signal_date"], d_str, "fill", raw_open=raw_open,
                      price=fill_price, qty=qty, fee=fee, cash=cash)
                opened += 1
                entry_filled_count += 1
                positions[c] = {
                    "code": c,
                    "name": str(meta.get("name") or c),
                    "is_etf": is_etf,
                    "qty": qty,
                    "entry_price": fill_price,
                    "signal_date": pe["signal_date"],
                    "entry_date": d_str,
                    "entry_d_i": d_i,
                    "buy_fee": fee,
                    "last_close": float(bar["close"]),
                }
            pending_entries = []

        # 2. 收盘评估已有持仓退出信号 -> 排队到下一交易日开盘成交（严格 T+1）
        for c in sorted(list(positions.keys())):
            pos = positions[c]
            idx = date_idx_map[c].get(d_str)
            if idx is None:
                continue
            bar = bars_by_code[c]["bars"][idx]
            close = float(bar["close"])
            pos["last_close"] = close
            if c in pending_exits:
                continue
            hold_days = d_i - int(pos["entry_d_i"])
            # 收盘确认信号可从买入日（hold_days=0）开始评估，但实际卖出严格排队至下一交易日开盘成交（严格满足 T+1）
            gross_ret = (close - pos["entry_price"]) / pos["entry_price"]
            m5 = ind_map[c]["ma5"][idx]
            m20 = ind_map[c]["ma20"][idx]
            m60 = ind_map[c]["ma60"][idx]
            exit_reason = ""
            if gross_ret <= -sl_pct:
                exit_reason = "硬止损"
            elif gross_ret >= tp_pct:
                exit_reason = "小目标止盈"
            elif style in ("short", "news") and gross_ret > 0.005 and m5 is not None and close < m5:
                exit_reason = "盈利破5日线落袋"
            elif style in ("mid", "trend") and m20 is not None and close < m20:
                exit_reason = "破20日线离场"
            elif style == "long" and m60 is not None and close < m60 * 0.985:
                exit_reason = "破60日线离场"
            elif hold_days >= max_days:
                exit_reason = "到期平仓"

            if exit_reason and d_i < len(dates) - 1:
                pending_exits[c] = exit_reason
                exit_dates[c] = d_str

        # 3. 收盘记录逐日净值、持仓利用率与最大回撤（净值 == 前高时重置回撤天数）
        holdings_mv = sum(pos["qty"] * float(pos["last_close"]) for pos in positions.values())
        equity = round(cash + holdings_mv, 2)
        if equity >= peak_eq:
            peak_eq = equity
            cur_dd_days = 0
        else:
            cur_dd_days += 1
        dd_pct = round((peak_eq - equity) / peak_eq * 100.0, 2) if peak_eq > 0 else 0.0
        if dd_pct > max_dd:
            max_dd = dd_pct
        if cur_dd_days > max_dd_days:
            max_dd_days = cur_dd_days
        util_pct = (holdings_mv / equity * 100.0) if equity > 0 else 0.0
        util_samples.append(util_pct)
        equity_curve.append(
            {
                "date": d_str,
                "cash": cash,
                "holdings_mv": round(holdings_mv, 2),
                "equity": equity,
                "drawdown_pct": dd_pct,
                "position_count": len(positions),
            }
        )

        if audit:
            ledger.append((d_str, cash, round(total_fees, 2),
                           [(c, p["qty"], p["entry_price"], p["last_close"]) for c, p in sorted(positions.items())]))
        # 4. 收盘扫描下一日待撮合买入信号
        if d_i < len(dates) - 1:
            for c in sorted(ind_map.keys()):
                if c in positions:
                    continue
                idx = date_idx_map[c].get(d_str)
                if idx is None or idx < 3:
                    continue
                if daily_scores is not None:
                    score = daily_scores.get(d_str, {}).get(c)
                    enter = score is not None
                else:
                    enter, score = _eval_daily_entry_signal(bars_by_code[c]["bars"], ind_map[c], idx, style)
                if enter and style == "trend" and c in sold_at:
                    # 卖出当日及其后一个交易日不重建同一持仓。
                    enter = d_i - sold_at[c] >= TREND_RULES["cooldown"]
                if enter and profile:
                    enter = profiles.evaluate(bars_by_code[c], profile, idx)["passed"]
                # 外部逐日证据只能缩小原策略的候选范围，缺日时不得放行。
                if enter and (entry_universe is None or c in entry_universe.get(d_str, ())):
                    signal_count += 1
                    pending_entries.append({"code": c, "score": score, "signal_date": d_str})

    final_eq = equity_curve[-1]["equity"] if equity_curve else float(initial_cash)
    total_ret_pct = round((final_eq - float(initial_cash)) / float(initial_cash) * 100.0, 2) if initial_cash > 0 else 0.0
    wins = sum(1 for t in trades if float(t["net_pnl"]) > 0)
    win_rate = round(wins / len(trades) * 100.0, 1) if trades else None
    total_rejected = sum(rejections.values())
    avg_util = round(sum(util_samples) / len(util_samples), 1) if util_samples else 0.0

    # 基准对照与元数据溯源
    sample_metadata: dict[str, dict[str, Any]] = {}
    adjust_modes: set[str] = set()
    for c in sorted(ind_map.keys()):
        meta_c = bars_by_code[c]
        bs_c = meta_c.get("bars") or []
        adj = str(meta_c.get("adjust") or "unknown")
        if adj != "unknown":
            adjust_modes.add(adj)
        sample_metadata[c] = {
            "source": str(meta_c.get("source") or "custom"),
            "adjust": adj,
            "volume_unit": str(meta_c.get("volume_unit") or "unknown"),
            "bar_count": len(bs_c),
            "start_date": str(bs_c[0]["time"]) if bs_c else "",
            "end_date": str(bs_c[-1]["time"]) if bs_c else "",
        }
    adjust_warning = (
        f"样本混用不同复权口径（{', '.join(sorted(adjust_modes))}），请谨慎横向比较收益率。"
        if len(adjust_modes) > 1
        else ""
    )

    bench_ret: float | None = None
    excess_ret: float | None = None
    bench_status = "不可计算"
    bench_range = ""
    if benchmark_bars and dates and profiles.valid_window(benchmark_bars):
        bmap = {str(b["time"]): float(b["close"]) for b in benchmark_bars if float(b.get("close") or 0) > 0}
        b_start = bmap.get(dates[0])
        b_end = bmap.get(dates[-1])
        if b_start and b_end and b_start > 0:
            bench_ret = round((b_end - b_start) / b_start * 100.0, 2)
            excess_ret = round(total_ret_pct - bench_ret, 2)
            bench_status = "ok"
            bench_range = f"{dates[0]} ~ {dates[-1]}"

    # 样本内 / 样本外拆分
    split_idx = max(1, int(len(equity_curve) * (1.0 - max(0.1, min(0.6, float(oos_ratio)))))) if len(equity_curve) >= 4 else len(equity_curve)
    is_curve = equity_curve[:split_idx]
    oos_curve = equity_curve[split_idx:]
    split_date = is_curve[-1]["date"] if is_curve else ""
    is_trades = [t for t in trades if t["exit_date"] <= split_date]
    oos_trades = [t for t in trades if t["exit_date"] > split_date]

    fp_payload = {
        "rule_version": "v3.0.0", "profile": profile, "total_cap": total_cap,
        "input_digest": hashlib.sha256(json.dumps(
            {"series": {c: [m.get("is_etf"), m["bars"]] for c, m in bars_by_code.items()},
             "benchmark": benchmark_bars, "eligible": entry_universe, "signals": daily_scores, "caps": daily_caps}, sort_keys=True).encode()).hexdigest(),
        "fees": resolve_fee_rates(risk_cfg) if risk_cfg is not None else
                {"etf_rate": 0.0001, "etf_min": 0.5, "stock_min": 5, "stock_rate": 0.00025, "stock_stamp": 0.0005},
        "oos_ratio": oos_ratio,
        "style": style,
        "initial_cash": round(float(initial_cash), 2),
        "slippage_bps": float(slippage_bps),
        "max_pos_pct": float(max_pos_pct),
        "max_positions": int(max_positions),
        "warmup_bars": int(warmup_bars),
        "date_range": f"{dates[0]} ~ {dates[-1]}" if dates else "",
        "fee_profile": str((risk_cfg or {}).get("broker_fee_profile") or "default"),
        "sample_codes": sorted(ind_map.keys()),
        "sources": {c: sample_metadata[c]["source"] for c in sorted(sample_metadata.keys())},
        "adjusts": {c: sample_metadata[c]["adjust"] for c in sorted(sample_metadata.keys())},
    }
    if style == "trend":
        fp_payload["strategy_parameters"] = dict(TREND_RULES)
    fp_sha256 = hashlib.sha256(
        json.dumps(fp_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    credibility_evidence = {
        **fp_payload,
        "fingerprint_sha256": fp_sha256,
        "missing_volume_rejected": int(rejections.get("missing_volume", 0)),
        "zero_volume_rejected": int(rejections.get("zero_volume", 0)),
    }

    gains = [t["net_pnl"] for t in trades if t["net_pnl"] > 0]
    losses = [-t["net_pnl"] for t in trades if t["net_pnl"] < 0]
    turnover = sum(t["qty"]*(t["entry_price"]+t["exit_price"]) for t in trades)
    turnover += sum(p["qty"]*p["entry_price"] for p in positions.values())
    trough = max(equity_curve, key=lambda x: abs(x["drawdown_pct"]), default={})
    return {
        "profile": profile, "excluded_samples": excluded, "drawdown_date": trough.get("date"),
        "profit_loss_ratio": round(sum(gains)/len(gains)/(sum(losses)/len(losses)), 3) if gains and losses else None,
        "turnover_pct": round(100*turnover/initial_cash, 2) if initial_cash > 0 else None,
        "style": style,
        "initial_cash": round(float(initial_cash), 2),
        "final_equity": round(final_eq, 2),
        "total_return_pct": total_ret_pct,
        "max_drawdown_pct": round(max_dd, 2),
        "max_drawdown_days": max_dd_days,
        "avg_utilization_pct": avg_util,
        "trading_days": len(dates),
        "date_range": f"{dates[0]} ~ {dates[-1]}" if dates else "--",
        "signal_count": signal_count,
        "entry_filled_count": entry_filled_count,
        "trade_count": len(trades),
        "open_position_count": len(positions),
        "open_positions": [
            {
                "code": p["code"],
                "name": p["name"],
                "qty": p["qty"],
                "entry_date": p["entry_date"],
                "entry_price": p["entry_price"],
                "last_close": p["last_close"],
                "market_value": round(p["qty"] * float(p["last_close"]), 2),
            }
            for p in positions.values()
        ],
        "win_count": wins,
        "win_rate": win_rate,
        "total_fees": round(total_fees, 2),
        "fee_drag_pct": round(total_fees / float(initial_cash) * 100.0, 2) if initial_cash > 0 else 0.0,
        "slippage_bps": slippage_bps,
        "rejection_counts": rejections,
        "rejected_total": total_rejected,
        "fill_rate_pct": round(entry_filled_count / max(1, signal_count) * 100.0, 1) if signal_count > 0 else 0.0,
        "benchmark_return_pct": bench_ret,
        "excess_return_pct": excess_ret,
        "benchmark_status": bench_status,
        "benchmark_meta": {
            "return_basis": "close_to_close_price_return",
            "date_range": bench_range,
            "status": bench_status,
        },
        "sample_metadata": sample_metadata,
        "adjust_warning": adjust_warning,
        "credibility_evidence": credibility_evidence,
        "execution_rules": "收盘确认信号（含买入日收盘确认止损）-> 下一可交易日开盘成交；严格 T+1；拒绝显式零成交量与缺失成交量撮合",
        "in_sample": _segment_stats(is_curve, is_trades, start_equity=float(initial_cash)),
        "out_of_sample": _segment_stats(
            oos_curve,
            oos_trades,
            start_equity=(float(is_curve[-1]["equity"]) if is_curve else float(initial_cash)),
        ),
        "equity_curve": equity_curve if audit else equity_curve[-120:],
        **({"ledger": ledger, "execution_audit": execution_audit} if audit else {}),
        "trades": list(reversed(trades if audit else trades[-30:])),
        "label": "固定样本组合级逐日回测（共享资金池 · 次日开盘成交 · T+1 · 确定性排序）",
    }


def run_small_capital_experiments(
    bars_by_code: dict[str, dict[str, Any]],
    *,
    style: str = "short",
    profile: str = "",
    benchmark_bars: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """对照实验矩阵：本金规模 / 券商费率（大同免5 vs 国信）/ 滑点敏感性。"""
    capitals = [1000.0, 5000.0, 10000.0, 100000.0]
    rows: list[dict[str, Any]] = []

    for cap in capitals:
        res = run_portfolio_backtest(
            bars_by_code,
            initial_cash=cap,
            style=style, profile=profile,
            risk_cfg={"broker_fee_profile": "datong_etf_free5"},
            slippage_bps=0.0,
            max_pos_pct=0.40 if cap <= 5000 else 0.25,
            benchmark_bars=benchmark_bars,
        )
        rows.append(
            {
                "experiment": f"本金 ¥{int(cap):,}（大同ETF免5）",
                "group": "capital",
                "initial_cash": int(cap),
                "fee_profile": "datong_etf_free5",
                "slippage_bps": 0,
                "trade_count": res["trade_count"],
                "insufficient_cash_rejects": res["rejection_counts"]["insufficient_cash"],
                "avg_utilization_pct": res["avg_utilization_pct"],
                "fee_drag_pct": res["fee_drag_pct"],
                "total_return_pct": res["total_return_pct"],
                "oos_return_pct": res["out_of_sample"]["return_pct"],
                "max_drawdown_pct": res["max_drawdown_pct"],
            }
        )

    # 费用敏感性对照（¥1,000 国信默认 vs 大同免 5）
    r_gs = run_portfolio_backtest(
        bars_by_code,
        initial_cash=1000.0,
        style=style, profile=profile,
        risk_cfg={"broker_fee_profile": "guosen_default"},
        slippage_bps=0.0,
        max_pos_pct=0.40,
        benchmark_bars=benchmark_bars,
    )
    rows.append(
        {
            "experiment": "费用对照 ¥1,000（国信默认·ETF最低¥0.5）",
            "group": "fee",
            "initial_cash": 1000,
            "fee_profile": "guosen_default",
            "slippage_bps": 0,
            "trade_count": r_gs["trade_count"],
            "insufficient_cash_rejects": r_gs["rejection_counts"]["insufficient_cash"],
            "avg_utilization_pct": r_gs["avg_utilization_pct"],
            "fee_drag_pct": r_gs["fee_drag_pct"],
            "total_return_pct": r_gs["total_return_pct"],
            "oos_return_pct": r_gs["out_of_sample"]["return_pct"],
            "max_drawdown_pct": r_gs["max_drawdown_pct"],
        }
    )

    # 滑点敏感性对照（¥10,000 15bps 滑点）
    r_sl = run_portfolio_backtest(
        bars_by_code,
        initial_cash=10000.0,
        style=style, profile=profile,
        risk_cfg={"broker_fee_profile": "datong_etf_free5"},
        slippage_bps=15.0,
        max_pos_pct=0.25,
        benchmark_bars=benchmark_bars,
    )
    rows.append(
        {
            "experiment": "滑点对照 ¥10,000（单边 15 bps 冲击）",
            "group": "slippage",
            "initial_cash": 10000,
            "fee_profile": "datong_etf_free5",
            "slippage_bps": 15,
            "trade_count": r_sl["trade_count"],
            "insufficient_cash_rejects": r_sl["rejection_counts"]["insufficient_cash"],
            "avg_utilization_pct": r_sl["avg_utilization_pct"],
            "fee_drag_pct": r_sl["fee_drag_pct"],
            "total_return_pct": r_sl["total_return_pct"],
            "oos_return_pct": r_sl["out_of_sample"]["return_pct"],
            "max_drawdown_pct": r_sl["max_drawdown_pct"],
        }
    )

    return {
        "style": style,
        "experiments": rows,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": "全部实验使用完全相同的固定样本池与历史信号，仅改变本金/费率/滑点。",
    }


def _load_sample_bars(
    ctx: Any,
    pool: str = "etf",
    benchmark: str = "000300",
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]] | None, dict[str, Any]]:
    if pool == "stock":
        codes = ["601398", "601288", "600028", "601668", "600019", "601006", "000725", "600036"]
    else:
        codes = ["510300", "510500", "159915", "510880", "512890", "518880", "159928", "512010"]
    bars_map: dict[str, dict[str, Any]] = {}
    etf_510300_bars: list[dict[str, Any]] | None = None
    etf_510300_src = ""
    for c in codes:
        try:
            m = fetch_klines(ctx.db, c, period="1d", limit=200, force_refresh=False)
            if len(m.get("bars") or []) >= 65:
                bars_map[c] = {
                    "name": m.get("name") or c,
                    "is_etf": bool(m.get("is_etf")),
                    "source": str(m.get("source") or "unknown"),
                    "adjust": str(m.get("adjust") or "unknown"),
                    "volume_unit": str(m.get("volume_unit") or "unknown"),
                    "bars": m["bars"],
                }
                if c == "510300":
                    etf_510300_bars = m["bars"]
                    etf_510300_src = str(m.get("source") or "unknown")
        except Exception:
            continue

    bench_code = str(benchmark or "000300").strip()
    supported_benchmarks = {"000300", "000905", "510300"}
    if bench_code not in supported_benchmarks:
        return bars_map, None, {
            "code": bench_code,
            "name": f"不支持的基准代码({bench_code})",
            "source": "unsupported",
            "status": "unsupported",
            "return_basis": "close_to_close_price_return",
            "error": f"当前仅支持基准 {', '.join(sorted(supported_benchmarks))}，不支持 {bench_code}",
        }
    bench_bars: list[dict[str, Any]] | None = None
    bench_info: dict[str, Any] = {
        "code": bench_code,
        "name": {"000300":"沪深300指数", "000905":"中证500指数", "510300":"沪深300ETF(510300)"}[bench_code],
        "source": "",
        "return_basis": "close_to_close_price_return",
    }
    if bench_code in ("000300", "000905"):
        try:
            idx_data = fetch_csi_index_klines(ctx.db, bench_code, limit=200)
            bench_bars = idx_data.get("bars")
            bench_info["source"] = str(idx_data.get("source") or "tencent_index")
            bench_info["name"] = str(idx_data.get("name") or bench_info["name"])
        except Exception:
            bench_bars = None
            bench_info["source"] = "unavailable"
    else:
        if etf_510300_bars is not None:
            bench_bars = etf_510300_bars
            bench_info["source"] = etf_510300_src
        else:
            try:
                m_b = fetch_klines(ctx.db, "510300", period="1d", limit=200, force_refresh=False)
                bench_bars = m_b.get("bars")
                bench_info["source"] = str(m_b.get("source") or "unknown")
            except Exception:
                bench_bars = None
                bench_info["source"] = "unavailable"
    return bars_map, bench_bars, bench_info


def run_portfolio_backtest_for_ctx(
    ctx: Any,
    *,
    pool: str = "etf",
    initial_cash: float = 10000.0,
    style: str = "short",
    slippage_bps: float = 0.0,
    benchmark: str = "000300",
    profile: str = "",
) -> dict[str, Any]:
    bars_map, bench, bench_info = _load_sample_bars(ctx, pool=pool, benchmark=benchmark)
    if bench_info.get("status") == "unsupported":
        return {"ok": False, "error": bench_info.get("error") or "不支持的基准代码", "benchmark_meta": bench_info}
    if not bars_map:
        return {"ok": False, "error": "暂未获取到足够的历史 K 线样本"}
    params = dict(
        initial_cash=initial_cash, risk_cfg=ctx.db.get_risk_config(),
        slippage_bps=slippage_bps, max_pos_pct=0.40 if initial_cash <= 5000 else 0.25,
        benchmark_bars=bench, profile=profile, audit=True,
    )
    res = run_portfolio_backtest(bars_map, style=style, **params)
    if style == "trend":
        base = run_portfolio_backtest(bars_map, style="short", **params)
        keys = ("total_return_pct", "max_drawdown_pct", "entry_filled_count",
                "total_fees", "avg_utilization_pct", "trade_count")
        res["short_reference"] = {key: base[key] for key in keys}
    bm = dict(res.get("benchmark_meta") or {})
    bm.update(bench_info)
    res["benchmark_meta"] = bm
    return {"ok": True, "pool": pool, "sample_codes": sorted(bars_map.keys()), **res}


def verify_backtest_no_lookahead(
    bars_by_code: dict[str, dict[str, Any]],
    *,
    style: str = "short",
    initial_cash: float = 10000.0,
    risk_cfg: dict[str, Any] | None = None,
    slippage_bps: float = 0.0,
    warmup_bars: int = 60,
    cut_ratios: tuple[float, ...] = (0.55, 0.75),
    signal_fn: Any = None,
    profile: str = "",
) -> dict[str, Any]:
    """回测防未来数据自检（借鉴 TSP backtest/evidence.py）：
      1. 成交时序核验：每笔成交均满足 signal_date < entry_date < exit_date（或无同根成交）；
      2. 截断一致性检查：在若干切割日删除后续数据，切割日前已发生的信号/入场记录必须完全一致；
      3. 未来扰动一致性检查：切割日之后价格/成交量大幅扰动（×1.45 / ×0.55），切割日前已发生信号/入场必须完全不变。
    """
    sig_eval = signal_fn or _eval_daily_entry_signal
    all_dates_set: set[str] = set()
    for meta in bars_by_code.values():
        for b in meta.get("bars") or []:
            if b.get("time"):
                all_dates_set.add(str(b["time"])[:10])
    all_dates = sorted(all_dates_set)
    if len(all_dates) <= warmup_bars + 10:
        return {
            "ok": False,
            "passed_count": 0,
            "total_checks": 0,
            "checks": [],
            "summary": f"样本交易日不足（{len(all_dates)} 天，需 > {warmup_bars + 10} 天），无法完成防未来数据校验。",
        }

    max_pos_pct = 0.40 if initial_cash <= 5000 else 0.25
    def replay(data):
        return run_portfolio_backtest(data, initial_cash=initial_cash, style=style, risk_cfg=risk_cfg,
                                      slippage_bps=slippage_bps, max_pos_pct=max_pos_pct,
                                      warmup_bars=warmup_bars, audit=True, profile=profile)

    base_res = replay(bars_by_code)

    def history(result, end):
        return ([row for row in result.get("ledger", []) if row[0] <= end],
                [t for t in result.get("trades", []) if t.get("exit_date", "") <= end])

    def _collect_signals_upto(data_map: dict[str, dict[str, Any]], cut_d: str) -> list[tuple[str, str, bool, float]]:
        out: list[tuple[str, str, bool, float]] = []
        for c in sorted(data_map.keys()):
            bs = data_map[c].get("bars") or []
            if len(bs) <= warmup_bars:
                continue
            ind = compute_indicators(bs)
            for i in range(warmup_bars, len(bs)):
                d = str(bs[i].get("time") or "")[:10]
                if d > cut_d:
                    break
                ent, sc = sig_eval(bs, ind, i, style)
                if ent and profile:
                    ent = profiles.evaluate(data_map[c], profile, i)["passed"]
                out.append((c, d, bool(ent), round(float(sc), 4)))
        return out

    checks: list[dict[str, Any]] = []

    # 1. 成交时序严格 T+1 / 次日开盘检查
    trades = base_res.get("trades") or []
    bad = []
    missing = 0
    series = {c: {str(b["time"]): b for b in m.get("bars", [])} for c, m in bars_by_code.items()
              if profiles.valid_window(m.get("bars", []), m.get("trading_dates"))}
    for index, tr in enumerate(trades, 1):
        sd, ed, xd = (tr.get(k) for k in ("signal_date", "entry_date", "exit_date"))
        own = series.get(tr.get("code"), {})
        if not (tr.get("code") and sd and ed and xd):
            missing += 1
            reason = "代码或日期缺失"
        elif not sd < ed < xd:
            reason = "成交顺序错误"
        elif any(d not in own for d in (sd, ed, xd)):
            reason = "该证券缺少对应日期"
        elif not all(_check_bar_tradable(own[d])[0] for d in (ed, xd)):
            reason = "开盘价、成交量或交易状态不支持撮合"
        else:
            continue
        bad.append(dict(tr, index=index, reason=reason))
    checks.append({
        "name": "execution_timing_t1", "label": "成交时序核验（信号日 < 买入日 < 卖出日）",
        "ok": not bad, "total": len(trades), "verified": len(trades)-len(bad), "missing": missing,
        "failures": bad, "covered": bool(trades),
        "detail": f"共 {len(trades)} 笔，异常或不可验证 {len(bad)} 笔，缺字段 {missing} 笔" if trades else "无已平仓交易，时序未覆盖",
    })

    # 2. 截断 & 未来扰动检查
    for ratio in cut_ratios:
        cut_idx = min(len(all_dates) - 3, max(warmup_bars + 2, int(len(all_dates) * float(ratio))))
        cut_d = all_dates[cut_idx]
        base_sigs = _collect_signals_upto(bars_by_code, cut_d)

        # 截断后
        trunc_map: dict[str, dict[str, Any]] = {}
        pert_map: dict[str, dict[str, Any]] = {}
        for c, meta in bars_by_code.items():
            bs = meta.get("bars") or []
            trunc_bs = [dict(b) for b in bs if str(b.get("time") or "")[:10] <= cut_d]
            if trunc_bs:
                trunc_map[c] = {**meta, "bars": trunc_bs}
            pert_bs: list[dict[str, Any]] = []
            for idx_b, b in enumerate(bs):
                nb = dict(b)
                if str(b.get("time") or "")[:10] > cut_d:
                    mult = 1.45 if (idx_b % 2 == 0) else 0.55
                    for fld in ("open", "high", "low", "close"):
                        if nb.get(fld) is not None:
                            nb[fld] = round(float(nb[fld]) * mult, 4)
                    if nb.get("volume") is not None:
                        nb["volume"] = round(float(nb["volume"]) * 2.2, 2)
                pert_bs.append(nb)
            if pert_bs:
                pert_map[c] = {**meta, "bars": pert_bs}

        trunc_sigs = _collect_signals_upto(trunc_map, cut_d)
        pert_sigs = _collect_signals_upto(pert_map, cut_d)

        base_history = history(base_res, cut_d)
        trunc_ok = bool(base_sigs) and trunc_sigs == base_sigs and history(replay(trunc_map), cut_d) == base_history
        pert_ok = bool(base_sigs) and pert_sigs == base_sigs and history(replay(pert_map), cut_d) == base_history
        checks.append(
            {
                "name": f"truncation_{cut_d}",
                "label": f"截断检查（截止 {cut_d} 删除后续 K 线）",
                "ok": trunc_ok,
                "detail": f"共核对 {len(base_sigs)} 个信号点，完全一致" if trunc_ok else "检测到截断后历史信号变化（疑似未来函数！）",
            }
        )
        checks.append(
            {
                "name": f"perturbation_{cut_d}",
                "label": f"未来扰动检查（{cut_d} 后价格剧烈扰动）",
                "ok": pert_ok,
                "detail": f"共核对 {len(base_sigs)} 个信号点，完全不受未来数据影响" if pert_ok else "检测到未来扰动反向影响了历史信号（未来函数！）",
            }
        )

    uncovered = sum(not ch.get("covered", True) for ch in checks)
    passed = sum(1 for ch in checks if ch["ok"] and ch.get("covered", True))
    all_ok = passed == len(checks) and len(checks) > 0
    return {
        "ok": all_ok,
        "fingerprint_sha256": (base_res.get("credibility_evidence") or {}).get("fingerprint_sha256", ""),
        "uncovered_count": uncovered, "failed_count": len(checks)-passed-uncovered,
        "passed_count": passed,
        "total_checks": len(checks),
        "checks": checks,
        "summary": (
            f"✅ 通过全部 {passed}/{len(checks)} 项防未来数据核验（指纹 {(base_res.get('credibility_evidence') or {}).get('fingerprint_sha256', '')}）"
            if all_ok
            else f"无成交，时序未覆盖。通过 {passed}/{len(checks)} 项，失败 {len(checks)-passed-uncovered} 项" if uncovered
            else f"⚠️ 仅通过 {passed}/{len(checks)} 项核验，请排查未来数据泄露或时序异常！"
        ),
    }


def run_walkforward_backtest(
    bars_by_code: dict[str, dict[str, Any]],
    *,
    style: str = "short",
    initial_cash: float = 10000.0,
    risk_cfg: dict[str, Any] | None = None,
    train_days: int = 60,
    test_days: int = 30,
    step_days: int = 30,
    slippage_bps: float = 0.0,
    warmup_bars: int = 60,
    profile: str = "",
) -> dict[str, Any]:
    """滚动样本外（Walk-Forward OOS）验证（借鉴 TSP backtest/walkforward.py）。"""
    all_dates_set: set[str] = set()
    for meta in bars_by_code.values():
        for b in meta.get("bars") or []:
            if b.get("time"):
                all_dates_set.add(str(b["time"])[:10])
    all_dates = sorted(all_dates_set)
    candidate_styles = [style] if style in ("short", "mid", "long", "trend") else ["short"]
    # 对比多风格以观察过拟合风险
    compare_styles = ["short", "mid", "long"] if style == "auto" else candidate_styles
    overlap = step_days < test_days
    if min(step_days, test_days, train_days) <= 0:
        raise ValueError("窗口与步长必须大于零")

    folds: list[dict[str, Any]] = []
    min_need = warmup_bars + max(15, train_days) + max(10, test_days)
    if len(all_dates) < min_need:
        return {
            "ok": False,
            "folds": [],
            "skipped_count": 1,
            "summary": f"可用交易日 {len(all_dates)} 天，不足滚动样本外所需最小长度（{min_need} 天）。",
        }

    max_pos_pct = 0.40 if initial_cash <= 5000 else 0.25
    start_idx = warmup_bars
    fold_no = 0
    compound_eq = 1.0
    max_dd_list: list[float] = []
    pos_folds = 0
    ok_folds = 0
    skipped_folds = 0

    while start_idx + train_days + test_days <= len(all_dates):
        fold_no += 1
        train_start = all_dates[start_idx]
        train_end = all_dates[start_idx + train_days - 1]
        test_start = all_dates[start_idx + train_days]
        test_end = all_dates[start_idx + train_days + test_days - 1]
        test_warmup_start = all_dates[max(0, start_idx + train_days - warmup_bars)]

        # 构造严格截止 train_end 的训练样本（绝不含 test 期数据）
        train_map: dict[str, dict[str, Any]] = {}
        test_map: dict[str, dict[str, Any]] = {}
        for c, meta in bars_by_code.items():
            bs = meta.get("bars") or []
            tr_bs = [b for b in bs if all_dates[max(0, start_idx - warmup_bars)] <= str(b.get("time") or "")[:10] <= train_end]
            te_bs = [b for b in bs if test_warmup_start <= str(b.get("time") or "")[:10] <= test_end]
            if len(tr_bs) > warmup_bars + 5:
                train_map[c] = {**meta, "bars": tr_bs}
            if len(te_bs) > warmup_bars + 5:
                test_map[c] = {**meta, "bars": te_bs}

        if not train_map or not test_map:
            skipped_folds += 1
            folds.append(
                {
                    "fold": fold_no,
                    "train_range": f"{train_start} ~ {train_end}",
                    "test_range": f"{test_start} ~ {test_end}",
                    "selected_style": candidate_styles[0],
                    "test_return_pct": None,
                    "test_max_dd_pct": None,
                    "test_trades": 0,
                    "win_rate": None,
                    "status": "skipped",
                    "skip_reason": "有效样本不足（缺连续预热日线）",
                }
            )
            start_idx += max(5, step_days)
            continue

        # 仅在 train_map 上选择最优风格（避免偷看 test 期）
        best_style = candidate_styles[0]
        best_score = -1e9
        for st_c in compare_styles:
            tr_res = run_portfolio_backtest(
                train_map, profile=profile,
                initial_cash=initial_cash,
                style=st_c,
                risk_cfg=risk_cfg,
                slippage_bps=slippage_bps,
                max_pos_pct=max_pos_pct,
                warmup_bars=warmup_bars,
            )
            sc = float(tr_res.get("total_return_pct") or 0.0) - 0.5 * float(tr_res.get("max_drawdown_pct") or 0.0)
            if sc > best_score:
                best_score = sc
                best_style = st_c

        # 在 test_map 上运行严格样本外验证
        te_res = run_portfolio_backtest(
            test_map, profile=profile,
            initial_cash=initial_cash,
            style=best_style,
            risk_cfg=risk_cfg,
            slippage_bps=slippage_bps,
            max_pos_pct=max_pos_pct,
            warmup_bars=warmup_bars,
        )
        t_ret = float(te_res.get("total_return_pct") or 0.0)
        t_dd = float(te_res.get("max_drawdown_pct") or 0.0)
        t_cnt = int(te_res.get("trade_count") or 0)
        if not overlap:
            compound_eq *= (1.0 + t_ret / 100.0)
        max_dd_list.append(t_dd)
        ok_folds += 1
        if t_ret >= 0:
            pos_folds += 1
        folds.append(
            {
                "fold": fold_no,
                "train_range": f"{train_start} ~ {train_end}",
                "test_range": f"{test_start} ~ {test_end}",
                "selected_style": best_style,
                "test_return_pct": round(t_ret, 2),
                "test_max_dd_pct": round(t_dd, 2),
                "test_trades": t_cnt,
                "win_rate": te_res.get("win_rate"),
                "outcome": "flat" if not te_res.get("entry_filled_count") else "profit" if t_ret > 0 else "loss" if t_ret < 0 else "zero",
                "status": "ok",
                "skip_reason": "" if t_cnt else ("尚未平仓" if te_res.get("entry_filled_count") else "无成交"),
            }
        )
        start_idx += max(5, step_days)

    oos_compound_pct = round((compound_eq - 1.0) * 100.0, 2)
    avg_dd = round(sum(max_dd_list) / len(max_dd_list), 2) if max_dd_list else 0.0
    pos_ratio = round(pos_folds / ok_folds * 100.0, 1) if ok_folds > 0 else 0.0
    counts = {key: sum(f.get("outcome") == key for f in folds) for key in ("flat", "profit", "loss", "zero")}
    traded = ok_folds-counts["flat"]
    return {
        "no_trade_folds": counts["flat"], "traded_folds": traded, "outcomes": counts,
        "profitable_fold_pct": round(100*counts["profit"]/traded, 1) if traded else None,
        "ok": ok_folds > 0,
        "folds": folds,
        "ok_folds": ok_folds,
        "skipped_count": skipped_folds,
        "oos_compound_return_pct": None if overlap or not ok_folds else oos_compound_pct,
        "overlap_policy": "distribution_only" if overlap else "non_overlapping",
        "training": {"styles": compare_styles, "objective": "收益率 - 0.5 × 最大回撤", "warmup": warmup_bars,
                     "reset_positions": True, "train_days": train_days, "test_days": test_days, "step_days": step_days},
        "avg_fold_drawdown_pct": avg_dd,
        "positive_fold_ratio_pct": pos_ratio,
        "summary": (
            f"样本外 {ok_folds} 段，空仓 {counts['flat']} 段，有成交 {traded} 段，未覆盖 {skipped_folds} 段。"
            + (f"交易段胜率 {counts['profit']/traded:.1%}。" if traded else "交易段胜率未知。")
            + ("重叠窗口仅展示分段分布" if overlap else f"拼接收益 {oos_compound_pct:+.2f}%")
            + f" ｜ 段均最大回撤 {avg_dd:.2f}% ｜ 非负段占比 {pos_ratio:.1f}%"
        ),
    }


def verify_backtest_evidence_for_ctx(
    ctx: Any,
    *,
    pool: str = "etf",
    initial_cash: float = 10000.0,
    style: str = "short",
    slippage_bps: float = 0.0,
    profile: str = "",
) -> dict[str, Any]:
    bars_map, _, _ = _load_sample_bars(ctx, pool=pool, benchmark="000300")
    if not bars_map:
        return {"ok": False, "error": "暂未获取到足够的历史 K 线样本"}
    return verify_backtest_no_lookahead(
        bars_map, profile=profile,
        style=style,
        initial_cash=initial_cash,
        risk_cfg=ctx.db.get_risk_config(),
        slippage_bps=slippage_bps,
    )


def run_walkforward_for_ctx(
    ctx: Any,
    *,
    pool: str = "etf",
    initial_cash: float = 10000.0,
    style: str = "short",
    train_days: int = 60,
    test_days: int = 30,
    step_days: int = 30,
    slippage_bps: float = 0.0,
    profile: str = "",
) -> dict[str, Any]:
    bars_map, _, _ = _load_sample_bars(ctx, pool=pool, benchmark="000300")
    if not bars_map:
        return {"ok": False, "error": "暂未获取到足够的历史 K 线样本"}
    return run_walkforward_backtest(
        bars_map, profile=profile,
        style=style,
        initial_cash=initial_cash,
        risk_cfg=ctx.db.get_risk_config(),
        train_days=train_days,
        test_days=test_days,
        step_days=step_days,
        slippage_bps=slippage_bps,
    )


def run_small_capital_experiments_for_ctx(
    ctx: Any,
    *,
    pool: str = "etf",
    style: str = "short",
    profile: str = "",
    benchmark: str = "000300",
) -> dict[str, Any]:
    bars_map, bench, bench_info = _load_sample_bars(ctx, pool=pool, benchmark=benchmark)
    if bench_info.get("status") == "unsupported":
        return {"ok": False, "error": bench_info.get("error") or "不支持的基准代码", "benchmark_meta": bench_info}
    if not bars_map:
        return {"ok": False, "error": "暂未获取到足够的历史 K 线样本"}
    res = run_small_capital_experiments(bars_map, style=style, profile=profile, benchmark_bars=bench)
    res["benchmark_meta"] = bench_info
    return {"ok": True, "pool": pool, "sample_codes": sorted(bars_map.keys()), **res}
