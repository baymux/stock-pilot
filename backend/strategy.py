# -*- coding: utf-8 -*-
from __future__ import annotations

"""客观技术指标统计与持仓盈亏计算（无硬性红线、无三关拦截、无写死买卖纪律）。"""

from typing import Any

from .config import DEFAULT_RISK_CONFIG, calc_fee

GLOSSARY: list[dict[str, str]] = [
    {
        "key": "ma20",
        "term": "MA20（20日均线）",
        "short": "过去 20 个交易日收盘价的平均值，反映中期价格重心。",
        "usage": "用于观察价格处于中期均值上方还是下方，以及均线自身斜率。",
        "pitfall": "横盘震荡时价格容易反复穿越均线，需结合周期与成交量理解。",
    },
    {
        "key": "bias20",
        "term": "乖离率 BIAS20",
        "short": "当前收盘价偏离 20 日均线的百分比。",
        "usage": "量化价格相对 20 日均线的偏离程度（正值在上方、负值在下方）。",
        "pitfall": "强趋势或大幅波动阶段，乖离率可能持续维持在较高或较低区间。",
    },
    {
        "key": "macd",
        "term": "MACD",
        "short": "反映快慢指数均线差值变化的趋势与动量指标。",
        "usage": "配合 K 线走势观察动量强弱变化。",
        "pitfall": "MACD 属于滞后指标，单一指标不具备预测确定性。",
    },
    {
        "key": "volume",
        "term": "成交量与量比",
        "short": "反映市场交投活跃度。",
        "usage": "结合价格涨跌观察当日成交相对于近期均量的变化。",
        "pitfall": "集合竞价、节假日前后或尾盘成交分布不均。",
    },
    {
        "key": "support_resist",
        "term": "近期高低点（参考位）",
        "short": "近 20/60 个交易日的价格高低区间。",
        "usage": "作为观察近期波动边界的客观参考。",
        "pitfall": "放量突破或跌破后原参考位会失效。",
    },
    {
        "key": "t1_rule",
        "term": "A 股 T+1 交易制度",
        "short": "当日买入的 A 股与大部分股票 ETF，需下一交易日才可卖出。",
        "usage": "持仓记录会区分总持仓与可卖数量。",
        "pitfall": "当日买入存在隔夜波动风险，请独立评估。",
    },
    {
        "key": "etf_fee",
        "term": "场内 ETF 税费差异",
        "short": "场内 ETF 免征印花税，通常佣金门槛低于股票。",
        "usage": "账本计算手续费时会自动按 A 股与 ETF 分别套用费率。",
        "pitfall": "实际成交费用以券商交割单为准。",
    },
]


def _fmt_price(val: float | None, is_etf: bool) -> str:
    if val is None:
        return "--"
    return f"{val:.3f}" if is_etf else f"{val:.2f}"


def _compute_position_metrics(
    position: dict[str, Any] | None,
    last_price: float,
    risk_cfg: dict[str, Any],
) -> dict[str, Any] | None:
    if not position or int(position.get("qty", 0)) <= 0:
        return None
    qty = int(position["qty"])
    locked_qty = int(position.get("locked_qty", 0))
    avail_qty = max(0, qty - locked_qty)
    avg_cost = float(position["avg_cost"])
    is_etf = bool(position.get("is_etf", 0))
    stop_loss = float(position.get("stop_loss") or 0.0)
    peak_price = max(float(position.get("peak_price") or avg_cost), last_price)

    buy_amt = qty * avg_cost
    sell_amt = qty * last_price
    buy_fee = calc_fee(buy_amt, "BUY", is_etf, risk_cfg=risk_cfg)
    est_sell_fee = calc_fee(sell_amt, "SELL", is_etf, risk_cfg=risk_cfg)
    total_cost = buy_amt + buy_fee
    net_proceeds = sell_amt - est_sell_fee
    net_pnl = round(net_proceeds - total_cost, 2)
    net_pnl_pct = round(net_pnl / total_cost * 100.0, 2) if total_cost > 0 else 0.0

    breakeven_price = round((total_cost + est_sell_fee) / qty, 4) if qty > 0 else avg_cost
    peak_pnl_pct = (peak_price - avg_cost) / avg_cost * 100.0 if avg_cost > 0 else 0.0
    drawdown_from_peak = 0.0
    if peak_price > avg_cost:
        drawdown_from_peak = round((peak_price - last_price) / (peak_price - avg_cost), 2)

    hit_stop = stop_loss > 0 and last_price <= stop_loss

    return {
        "code": position["code"],
        "name": position["name"],
        "is_etf": is_etf,
        "qty": qty,
        "locked_qty": locked_qty,
        "avail_qty": avail_qty,
        "avg_cost": round(avg_cost, 4),
        "last_price": round(last_price, 4),
        "market_value": round(sell_amt, 2),
        "est_sell_fee": est_sell_fee,
        "net_pnl": net_pnl,
        "net_pnl_pct": net_pnl_pct,
        "stop_loss": round(stop_loss, 4),
        "breakeven_price": breakeven_price,
        "peak_price": round(peak_price, 4),
        "peak_pnl_pct": round(peak_pnl_pct, 2),
        "drawdown_from_peak": drawdown_from_peak,
        "hit_stop": hit_stop,
        "hit_trail": False,
        "take_profit_ready": net_pnl > 0 and avail_qty > 0,
        "suggest_raise_be": False,
        "bought_date": position.get("bought_date", ""),
        "plan_note": position.get("plan_note", ""),
    }


def evaluate_stock(
    bars: list[dict[str, Any]],
    ind: dict[str, Any],
    chan: dict[str, Any] | None = None,
    position: dict[str, Any] | None = None,
    risk_cfg: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> dict[str, Any]:
    """仅返回客观行情统计与均线位置，不做红线拦截、三关打分或自动买卖判定。"""
    cfg = {**DEFAULT_RISK_CONFIG, **(risk_cfg or {})}
    if not bars:
        return {
            "action": "OBSERVE",
            "badge": "客观数据",
            "pill": "pill-wait",
            "headline": "暂无 K 线数据",
            "trend": "--",
            "last_price": 0.0,
            "last_pct": 0.0,
            "pct_5d": 0.0,
            "bias20": 0.0,
            "vol_ratio": None,
            "ma5": None,
            "ma10": None,
            "ma20": None,
            "ma60": None,
            "support": None,
            "resistance": None,
            "stop_loss": 0.0,
            "take_profit_1": 0.0,
            "hard_veto": False,
            "score": None,
            "reasons": [],
            "rule_checks": [],
            "three_gates": [],
            "position_metrics": None,
        }

    def _last(key: str):
        arr = (ind or {}).get(key) or []
        return arr[-1] if arr else None

    last_bar = bars[-1]
    last_price = float(last_bar.get("close") or 0.0)
    prev_close = float(bars[-2].get("close") or last_price) if len(bars) >= 2 else last_price
    last_pct = round(
        float(last_bar.get("pct"))
        if last_bar.get("pct") is not None
        else ((last_price - prev_close) / prev_close * 100.0 if prev_close > 0 else 0.0),
        2,
    )
    c5 = float(bars[-6].get("close") or last_price) if len(bars) >= 6 else prev_close
    pct_5d = round((last_price - c5) / c5 * 100.0, 2) if c5 > 0 else 0.0

    ma5 = _last("ma5")
    ma10 = _last("ma10")
    ma20 = _last("ma20")
    ma60 = _last("ma60")
    bias20 = round(((last_price - float(ma20)) / float(ma20) * 100.0), 2) if ma20 and float(ma20) > 0 else 0.0
    vol_ratio = _last("vol_ratio")
    if vol_ratio is not None:
        try:
            vol_ratio = round(float(vol_ratio), 2)
        except (TypeError, ValueError):
            vol_ratio = None

    recent20 = bars[-20:]
    support = round(min(float(b.get("low") or last_price) for b in recent20), 3 if is_etf else 2)
    resistance = round(max(float(b.get("high") or last_price) for b in recent20), 3 if is_etf else 2)

    if ma5 and ma10 and ma20 and float(ma5) > float(ma10) > float(ma20):
        trend = "多头排列"
    elif ma5 and ma10 and ma20 and float(ma5) < float(ma10) < float(ma20):
        trend = "空头排列"
    else:
        trend = "震荡"

    pos_metrics = _compute_position_metrics(position, last_price, cfg)
    prec_s = _fmt_price(last_price, is_etf)
    headline = f"现价 {prec_s}（{last_pct:+.2f}%）· 5日 {pct_5d:+.2f}% · 偏离MA20 {bias20:+.2f}%"

    return {
        "action": "OBSERVE",
        "badge": "客观数据",
        "pill": "pill-wait",
        "headline": headline,
        "summary": headline,
        "trend": trend,
        "last_price": round(last_price, 4),
        "last_pct": last_pct,
        "pct_5d": pct_5d,
        "bias20": bias20,
        "vol_ratio": vol_ratio,
        "ma5": round(float(ma5), 4) if ma5 is not None else None,
        "ma10": round(float(ma10), 4) if ma10 is not None else None,
        "ma20": round(float(ma20), 4) if ma20 is not None else None,
        "ma60": round(float(ma60), 4) if ma60 is not None else None,
        "support": support,
        "resistance": resistance,
        "stop_loss": float(pos_metrics["stop_loss"]) if pos_metrics else 0.0,
        "take_profit_1": 0.0,
        "hard_veto": False,
        "score": None,
        "reasons": [],
        "rule_checks": [],
        "three_gates": [],
        "verdict_because": headline,
        "position_metrics": pos_metrics,
        "is_etf": bool(is_etf),
    }


def evaluate_intraday(
    intraday_data: dict[str, Any],
    daily_decision: dict[str, Any] | None = None,
    position_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """仅返回客观分时展示容器，不叠加分时买卖指令。"""
    return {
        "markers": [],
        "summary": {
            "action": "OBSERVE",
            "badge": "分时行情",
            "headline": "仅展示客观分时数据",
            "detail": "",
        },
    }


def generate_operation_plan(
    analysis: dict[str, Any],
    usable_budget: float = 0.0,
    risk_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成纯手工参考计划（不强加默认止损、止盈或红线拦截）。"""
    dec = analysis.get("decision") or {}
    is_etf = bool(analysis.get("is_etf"))
    prec = 3 if is_etf else 2
    price = round(float(dec.get("last_price") or 0.0), prec)
    return {
        "code": str(analysis.get("code") or ""),
        "name": str(analysis.get("name") or analysis.get("code") or ""),
        "is_etf": is_etf,
        "current_price": price,
        "buy_low": price,
        "buy_high": price,
        "stop_loss": 0.0,
        "take_profit_1": 0.0,
        "suggested_qty": 0,
        "estimated_fee": 0.0,
        "budget_yuan": round(float(usable_budget or 0.0), 2),
        "action": "OBSERVE",
        "badge": "手工计划",
        "headline": str(dec.get("headline") or ""),
        "hard_veto": False,
        "note": "仅记录客观现价，买价区间/止损/目标请按个人判断自行设定。",
        "quote_freshness": analysis.get("quote_freshness") or {},
    }


def evaluate_plan_live_status(plan: dict[str, Any], current_price: float) -> dict[str, Any]:
    """仅对比现价与用户自己保存的区间/止损/目标价。"""
    p = float(current_price or 0.0)
    if p <= 0:
        return {"status": "unknown", "badge": "待报价", "pill": "pill-wait", "detail": "暂无有效现价"}
    low = float(plan.get("buy_low") or 0.0)
    high = float(plan.get("buy_high") or 0.0)
    sl = float(plan.get("stop_loss") or 0.0)
    tp = float(plan.get("take_profit_1") or 0.0)
    if sl > 0 and p <= sl:
        return {"status": "below_stop", "badge": "低于自设止损", "pill": "pill-forbid", "detail": f"现价 {p} ≤ 止损 {sl}"}
    if tp > 0 and p >= tp:
        return {"status": "above_tp", "badge": "达到自设目标", "pill": "pill-buy", "detail": f"现价 {p} ≥ 目标 {tp}"}
    if low > 0 and high > 0 and low <= p <= high:
        return {"status": "in_range", "badge": "在参考区间内", "pill": "pill-buy", "detail": f"现价 {p} 处于 {low}~{high}"}
    return {"status": "watching", "badge": "观察中", "pill": "pill-wait", "detail": f"现价 {p}"}


def evaluate_holding_coach(
    holding: dict[str, Any],
    analysis: dict[str, Any],
    usable_budget: float = 0.0,
    risk_cfg: dict[str, Any] | None = None,
    budget_known: bool = True,
) -> dict[str, Any]:
    """客观计算持仓盈亏与手续费；仅当用户自行设置了止损价且跌破时提示。"""
    cfg = {**DEFAULT_RISK_CONFIG, **(risk_cfg or {})}
    dec = analysis.get("decision") or {}
    last_price = float(dec.get("last_price") or 0.0)
    is_etf = bool(holding.get("is_etf", analysis.get("is_etf", False)))
    qty = int(holding.get("qty") or 0)
    avg_cost = float(holding.get("avg_cost") or 0.0)
    stop_loss = float(holding.get("stop_loss") or 0.0)

    buy_amt = qty * avg_cost
    sell_amt = qty * last_price
    buy_fee = calc_fee(buy_amt, "BUY", is_etf, risk_cfg=cfg)
    est_sell_fee = calc_fee(sell_amt, "SELL", is_etf, risk_cfg=cfg)
    total_cost = buy_amt + buy_fee
    net_pnl = round((sell_amt - est_sell_fee) - total_cost, 2)
    net_pnl_pct = round(net_pnl / total_cost * 100.0, 2) if total_cost > 0 else 0.0
    hit_user_stop = stop_loss > 0 and last_price > 0 and last_price <= stop_loss

    if hit_user_stop:
        action, badge, pill = "STOP_LOSS", "触及自设止损", "pill-forbid"
        headline = f"现价 {_fmt_price(last_price, is_etf)} ≤ 你设置的止损线 {_fmt_price(stop_loss, is_etf)}（估算净盈亏 {net_pnl:+.2f} 元 / {net_pnl_pct:+.2f}%）"
    else:
        action, badge, pill = "HOLD", "持有观察", "pill-wait"
        headline = f"现价 {_fmt_price(last_price, is_etf)} · 成本 {_fmt_price(avg_cost, is_etf)} · 估算净盈亏 {net_pnl:+.2f} 元（{net_pnl_pct:+.2f}%）"

    return {
        "last_price": round(last_price, 4),
        "avg_cost": round(avg_cost, 4),
        "qty": qty,
        "market_value": round(sell_amt, 2),
        "est_sell_fee": est_sell_fee,
        "net_pnl": net_pnl,
        "net_pnl_pct": net_pnl_pct,
        "stop_loss": round(stop_loss, 4),
        "coach_action": action,
        "coach_badge": badge,
        "coach_pill": pill,
        "coach_headline": headline,
        "coach_steps": [],
        "fee_warning": "",
        "suggest_raise_be": False,
        "breakeven_price": round((total_cost + est_sell_fee) / qty, 4) if qty > 0 else avg_cost,
        "peak_price": round(max(float(holding.get("peak_price") or avg_cost), last_price), 4),
        "is_etf": is_etf,
    }
