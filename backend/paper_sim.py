# -*- coding: utf-8 -*-
from __future__ import annotations

"""模拟盘全功能引擎：
- 账户管理、持仓看板、交割单（含 CSV 导出）、交易动作记录、A 股 T+1 校验
- 严格开盘时段约束（09:30-11:30 / 13:00-14:57 连续竞价时段）
- 双轨盘中实时监控：
  1. 选股待买监控池（sim_watch_queue）：非开盘或未出信号时等待，开盘后实时检测买入信号并按动态目标仓位自动买入
  2. 已买入持仓监控：实时计算距止损/止盈线距离，开盘时段自动执行止损、止盈、移动回撤与来源策略卖点退出
"""

import csv
import io
import json
import math
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import calendar_cn as cal, market
from .config import is_etf_code, normalize_code
from .db import Database

WATCH_STATE_KV_KEY = "paper_sim:watch_state"
LAST_RESET_KV_KEY = "paper_sim:last_reset_at"

_INIT_LOCK = threading.Lock()
_WATCH_TICK_LOCK = threading.RLock()
_INITIALIZED_DBS: set[int] = set()
_LAST_STRAT_CHECK_TS: dict[int, float] = {}
_ALERT_DEDUP: dict[tuple[int, str, str], float] = {}
_LOG_FILE_LOCK = threading.Lock()


def _resolve_log_dir(db: Database) -> Path:
    raw = getattr(db, "path", None) or getattr(db, "db_path", None)
    if not raw:
        try:
            row = db._conn.execute("PRAGMA database_list").fetchone()
            if row and row[2]:
                raw = str(row[2])
        except Exception:
            raw = None
    base = Path(str(raw)).resolve().parent if raw else Path("data").resolve()
    log_dir = base / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def append_audit_log(
    db: Database,
    stream: str,
    event: str,
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
) -> str:
    """将关键选股/交易/风控事件按月追加写入本地结构化 JSONL 审计日志（失败不阻塞主流程）。"""
    try:
        t = now or cal.now_cn()
        safe_stream = "".join(ch for ch in str(stream or "paper_sim") if ch.isalnum() or ch in ("_", "-")) or "paper_sim"
        log_dir = _resolve_log_dir(db)
        fpath = log_dir / f"{safe_stream}_{t.strftime('%Y-%m')}.jsonl"
        line = json.dumps(
            {
                "ts": t.strftime("%Y-%m-%d %H:%M:%S"),
                "stream": safe_stream,
                "event": str(event or "INFO"),
                **(payload or {}),
            },
            ensure_ascii=False,
        ) + "\n"
        with _LOG_FILE_LOCK:
            with fpath.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return str(fpath)
    except Exception:
        return ""


def _now_str(now: datetime | None = None) -> str:
    return (now or cal.now_cn()).strftime("%Y-%m-%d %H:%M:%S")


def _today_str(now: datetime | None = None) -> str:
    return (now or cal.now_cn()).strftime("%Y-%m-%d")


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def get_market_session_state(now: datetime | None = None) -> dict[str, Any]:
    """返回当前 A 股开盘状态与阶段标签（基于北京时间交易日历）。"""
    ph = cal.get_trading_phase(now)
    return {
        "in_trading_session": bool(ph.get("in_trading_session")),
        "phase": str(ph.get("phase") or ""),
        "phase_label": str(ph.get("phase_label") or ""),
        "market_time": str(ph.get("market_time") or _now_str(now)),
        "is_trading_day": bool(ph.get("is_trading_day")),
        "next_trading_day": ph.get("next_trading_day"),
    }


def calc_fees(amount: float, side: str, is_etf: bool) -> dict[str, float]:
    """按 A 股 / ETF 实际费率计算佣金与印花税。"""
    amt = max(0.0, float(amount or 0.0))
    if is_etf:
        commission = max(0.1, round(amt * 0.0001, 2))
        stamp_duty = 0.0
    else:
        commission = max(5.0, round(amt * 0.00025, 2))
        stamp_duty = round(amt * 0.0005, 2) if str(side).upper() == "SELL" else 0.0
    total_fee = round(commission + stamp_duty, 2)
    return {
        "commission": commission,
        "stamp_duty": stamp_duty,
        "total_fee": total_fee,
    }


DEFAULT_OPEN_RULES: dict[str, Any] = {
    "limit_up_buy_mode": "skip",
    "limit_up_reopen_pos_scale": 0.5,
    "limit_up_hold_lock": True,
    "high_gap_pct": 5.0,
    "high_gap_mode": "wait_pullback",
    "high_gap_pos_scale": 0.6,
    "low_gap_min_pct": -2.5,
    "low_gap_max_pct": -6.5,
    "low_gap_rebound_pct": 1.2,
    "low_gap_pos_scale": 0.8,
    "limit_down_sell_block": True,
    "limit_down_rebound_enabled": False,
    "limit_down_rebound_trigger_pct": 2.0,
    "limit_down_rebound_pos_scale": 0.4,
}

DEFAULT_DAY_T_RULES: dict[str, Any] = {
    "enabled": True,
    "allow_positive_t": True,
    "allow_reverse_t": True,
    "t_ratio_pct": 40.0,
    "min_sellable_shares": 200,
    "max_rounds_per_day": 1,
    "positive_dip_pct": 2.0,
    "positive_profit_pct": 1.5,
    "reverse_surge_pct": 2.5,
    "reverse_pullback_pct": 1.5,
    "close_deadline_hm": "14:45",
    "reverse_eod_buyback": False,
}


def get_price_limit_pct(code: str, name: str = "", is_etf: bool = False) -> float:
    """按 A 股板块与品种返回涨跌幅限制百分比（ST 5% / 主板与常规ETF 10% / 双创 20% / 北交所 30%）。"""
    c = normalize_code(str(code or ""))
    nm = str(name or "").upper()
    if "ST" in nm:
        return 5.0
    if is_etf:
        if c.startswith(("588", "589")) or any(k in nm for k in ("科创", "创业", "双创")):
            return 20.0
        return 10.0
    if c.startswith(("8", "4", "92")):
        return 30.0
    if c.startswith(("300", "301", "688", "689")):
        return 20.0
    return 10.0


def classify_open_scenario(
    code: str,
    name: str,
    is_etf: bool,
    live_price: float,
    live_pct: float | None,
    *,
    open_pct: float | None = None,
    low_pct: float | None = None,
    high_pct: float | None = None,
    vwap: float = 0.0,
    hit_limit_down: bool = False,
    hit_limit_up: bool = False,
    open_rules: dict[str, Any] | None = None,
    overnight_gap_cap: float | None = None,
) -> dict[str, Any]:
    """识别并评估 A 股开盘极端/跳空行情（+10cm/+20cm 涨停、+6cm 高开、-3~4cm 低开、-10cm 跌停与撬板反抽）。"""
    r = {**DEFAULT_OPEN_RULES, **(open_rules or {})}
    limit_pct = get_price_limit_pct(code, name, is_etf)
    scale = max(0.5, min(2.0, limit_pct / 10.0))

    limit_up_th = round(limit_pct - 0.15, 2)
    limit_down_th = -limit_up_th
    high_gap_th = round(_safe_float(r.get("high_gap_pct"), 5.0) * scale, 2)
    if overnight_gap_cap is not None and overnight_gap_cap > 0:
        high_gap_th = min(high_gap_th, round(float(overnight_gap_cap), 2))
    low_gap_min_th = round(_safe_float(r.get("low_gap_min_pct"), -2.5) * scale, 2)
    low_gap_max_th = round(_safe_float(r.get("low_gap_max_pct"), -6.5) * scale, 2)

    eff_open_pct = open_pct if open_pct is not None else live_pct
    low_candidates = [x for x in (low_pct, live_pct) if x is not None]
    eff_low_pct = min(low_candidates) if low_candidates else None
    high_candidates = [x for x in (high_pct, live_pct) if x is not None]
    eff_high_pct = max(high_candidates) if high_candidates else None

    if live_pct is not None and eff_low_pct is not None and live_pct > eff_low_pct:
        rebound_from_low_pct = round(((100.0 + live_pct) / max(1.0, 100.0 + eff_low_pct) - 1.0) * 100.0, 2)
    else:
        rebound_from_low_pct = 0.0

    base = {
        "limit_pct": limit_pct,
        "limit_up_th": limit_up_th,
        "limit_down_th": limit_down_th,
        "high_gap_th": high_gap_th,
        "rebound_from_low_pct": rebound_from_low_pct,
        "eff_open_pct": eff_open_pct,
        "eff_low_pct": eff_low_pct,
        "eff_high_pct": eff_high_pct,
        "trigger_type": "",
        "hold_lock_sell": False,
        "block_sell": False,
        "can_buy": True,
        "buy_signal": False,
        "pos_scale": 1.0,
    }

    # 1. 一字涨停 / 涨停封死
    if live_pct is not None and live_pct >= limit_up_th:
        return {
            **base,
            "scenario_key": "LIMIT_UP_SEALED",
            "scenario_label": f"涨停封死(+{int(limit_pct)}cm)",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": 0.0,
            "hold_lock_sell": bool(r.get("limit_up_hold_lock", True)),
            "analysis": "一字涨停/涨停封死无卖盘承接，严禁虚假成交；持仓端锁仓防卖飞",
        }

    # 2. 一字跌停 / 跌停封死
    if live_pct is not None and live_pct <= limit_down_th:
        return {
            **base,
            "scenario_key": "LIMIT_DOWN_SEALED",
            "scenario_label": f"跌停封死(-{int(limit_pct)}cm)",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": 0.0,
            "block_sell": bool(r.get("limit_down_sell_block", True)),
            "analysis": "跌停封死无买盘承接，买方禁盲接飞刀、持仓禁虚假卖出，持续盯撬板反抽/开板止损",
        }

    # 3. 跌停撬板反抽（如 -10cm → -5cm）
    if (hit_limit_down or (eff_low_pct is not None and eff_low_pct <= limit_down_th + 0.5)) and live_pct is not None and live_pct > limit_down_th + 0.5:
        trig_pct = max(0.5, _safe_float(r.get("limit_down_rebound_trigger_pct"), 2.0))
        reb_on = bool(r.get("limit_down_rebound_enabled", False))
        reb_scale = max(0.2, min(0.8, _safe_float(r.get("limit_down_rebound_pos_scale"), 0.4)))
        low_txt = f"{eff_low_pct:+.2f}%" if eff_low_pct is not None else f"{limit_down_th:+.2f}%"
        if rebound_from_low_pct >= trig_pct:
            if reb_on and limit_pct >= 10.0 and (vwap <= 0 or live_price >= vwap * 0.995 or rebound_from_low_pct >= trig_pct + 1.5):
                return {
                    **base,
                    "scenario_key": "LIMIT_DOWN_REBOUND",
                    "scenario_label": "跌停撬板反抽",
                    "can_buy": True,
                    "buy_signal": True,
                    "trigger_type": "AUTO_REBOUND_BUY",
                    "pos_scale": reb_scale,
                    "analysis": f"跌停撬板有效反抽：自低点({low_txt})反弹 +{rebound_from_low_pct:.2f}% 至 {live_pct:+.2f}%，按极轻博弈仓(×{reb_scale:.1f})介入（注意A股T+1次日方可卖出，防尾盘回封）",
                }
            skip_why = "ST股禁止撬板" if limit_pct < 10.0 else "未开启跌停撬板博弈开关"
            return {
                **base,
                "scenario_key": "LIMIT_DOWN_REBOUND",
                "scenario_label": "跌停撬板反抽",
                "can_buy": False,
                "buy_signal": False,
                "pos_scale": 0.0,
                "analysis": f"跌停已撬板反抽（自低点反弹 +{rebound_from_low_pct:.2f}% 至 {live_pct:+.2f}%），{skip_why}，仅作预警观察",
            }
        return {
            **base,
            "scenario_key": "LIMIT_DOWN_REBOUND",
            "scenario_label": "跌停开板观察",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": 0.0,
            "analysis": f"跌停刚开板（自低点反弹 +{rebound_from_low_pct:.2f}% < 触发线 {trig_pct:.1f}%），谨防假撬板回封，继续观察",
        }

    # 4. 涨停炸板 / 开板
    if (hit_limit_up or (eff_high_pct is not None and eff_high_pct >= limit_up_th)) and live_pct is not None and live_pct < limit_up_th:
        lu_mode = str(r.get("limit_up_buy_mode") or "skip")
        lu_scale = max(0.2, min(1.0, _safe_float(r.get("limit_up_reopen_pos_scale"), 0.5)))
        if lu_mode == "reopen_pullback" and (vwap > 0 and live_price >= vwap * 0.998) and live_pct <= high_gap_th + 3.0:
            return {
                **base,
                "scenario_key": "LIMIT_UP_REOPEN",
                "scenario_label": "涨停炸板回踩",
                "can_buy": True,
                "buy_signal": True,
                "trigger_type": "AUTO_PULLBACK_BUY",
                "pos_scale": lu_scale,
                "analysis": f"涨停炸板回踩分时均价线(¥{vwap:.2f})承接企稳，按 ×{lu_scale:.1f} 降仓介入",
            }
        return {
            **base,
            "scenario_key": "LIMIT_UP_REOPEN",
            "scenario_label": "涨停炸板/开板",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": 0.0,
            "analysis": "曾封涨停现已开板，不追炸板接盘，等待回踩企稳或放弃",
        }

    # 5. 大幅高开（如 +6cm 附近）
    if (eff_open_pct is not None and eff_open_pct >= high_gap_th) or (live_pct is not None and live_pct >= high_gap_th):
        gap_ref = eff_open_pct if (eff_open_pct is not None and eff_open_pct >= high_gap_th) else live_pct
        hg_mode = str(r.get("high_gap_mode") or "wait_pullback")
        hg_scale = max(0.2, min(1.0, _safe_float(r.get("high_gap_pos_scale"), 0.6)))
        lbl = f"大幅高开(+{gap_ref:.1f}%)" if gap_ref is not None else "大幅高开"
        cur_txt = f"{live_pct:+.2f}%" if live_pct is not None else "--"

        if hg_mode == "skip":
            return {
                **base,
                "scenario_key": "HIGH_GAP",
                "scenario_label": lbl,
                "can_buy": False,
                "buy_signal": False,
                "pos_scale": 0.0,
                "analysis": f"高开 {cur_txt} ≥ +{high_gap_th:.1f}%，策略设为高开放弃不追",
            }
        if hg_mode == "reduced_buy":
            if (vwap <= 0 or live_price >= vwap * 0.998) and (eff_open_pct is None or (live_pct is not None and live_pct >= eff_open_pct - 1.5)):
                return {
                    **base,
                    "scenario_key": "HIGH_GAP",
                    "scenario_label": lbl,
                    "can_buy": True,
                    "buy_signal": True,
                    "trigger_type": "AUTO_PULLBACK_BUY",
                    "pos_scale": hg_scale,
                    "analysis": f"大幅高开 {cur_txt} 且站稳承接，按 ×{hg_scale:.1f} 轻仓跟进",
                }
            return {
                **base,
                "scenario_key": "HIGH_GAP",
                "scenario_label": lbl,
                "can_buy": False,
                "buy_signal": False,
                "pos_scale": hg_scale,
                "analysis": f"高开低走跌破承接位（当前 {cur_txt}），暂停介入防诱多",
            }
        # 默认 wait_pullback
        pullback_ok = (
            (vwap > 0 and vwap * 0.996 <= live_price <= vwap * 1.015 and live_pct is not None and live_pct < limit_up_th)
            or (eff_open_pct is not None and live_pct is not None and (eff_open_pct - live_pct) >= 0.8 and (vwap <= 0 or live_price >= vwap * 0.998) and live_pct > 0)
        )
        if pullback_ok:
            return {
                **base,
                "scenario_key": "HIGH_GAP",
                "scenario_label": "高开回踩企稳",
                "can_buy": True,
                "buy_signal": True,
                "trigger_type": "AUTO_PULLBACK_BUY",
                "pos_scale": hg_scale,
                "analysis": f"大幅高开后回踩分时均价线企稳承接（当前 {cur_txt}），按 ×{hg_scale:.1f} 降仓介入",
            }
        return {
            **base,
            "scenario_key": "HIGH_GAP",
            "scenario_label": lbl,
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": hg_scale,
            "analysis": f"大幅高开 {cur_txt}（≥+{high_gap_th:.1f}%），不追开盘脉冲，等待回踩分时均价线承接确认后按 ×{hg_scale:.1f} 降仓买",
        }

    # 6. 中度低开（如 -3cm ~ -4cm）
    in_low_gap = (
        (eff_open_pct is not None and low_gap_max_th <= eff_open_pct <= low_gap_min_th)
        or (eff_open_pct is None and live_pct is not None and low_gap_max_th <= live_pct <= low_gap_min_th)
    )
    if in_low_gap:
        req_reb = max(0.3, _safe_float(r.get("low_gap_rebound_pct"), 1.2))
        lg_scale = max(0.2, min(1.0, _safe_float(r.get("low_gap_pos_scale"), 0.8)))
        open_txt = f"{eff_open_pct:+.2f}%" if eff_open_pct is not None else "--"
        cur_txt = f"{live_pct:+.2f}%" if live_pct is not None else "--"
        if rebound_from_low_pct >= req_reb and (vwap <= 0 or live_price >= vwap * 0.998) and live_pct is not None and eff_low_pct is not None and live_pct > eff_low_pct + 0.5:
            return {
                **base,
                "scenario_key": "LOW_GAP_REBOUND",
                "scenario_label": "低开企稳反抽",
                "can_buy": True,
                "buy_signal": True,
                "trigger_type": "AUTO_LOW_DIP_BUY",
                "pos_scale": lg_scale,
                "analysis": f"中度低开({open_txt})后自日内低点反弹 +{rebound_from_low_pct:.2f}% 且站上均价线，确认错杀企稳，按 ×{lg_scale:.1f} 低吸",
            }
        return {
            **base,
            "scenario_key": "LOW_GAP",
            "scenario_label": f"中度低开({eff_open_pct:.1f}%)" if eff_open_pct is not None else "中度低开",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": lg_scale,
            "analysis": f"中度低开 {cur_txt}（当前自低点反弹 +{rebound_from_low_pct:.2f}% < {req_reb:.1f}% 或仍在均价线下），严禁盲接飞刀，等待放量企稳",
        }

    # 7. 深度低开（介于跌停与中度低开下沿之间）
    if live_pct is not None and limit_down_th < live_pct < low_gap_max_th:
        req_reb = max(_safe_float(r.get("low_gap_rebound_pct"), 1.2) * 1.5, 2.0)
        if rebound_from_low_pct >= req_reb and (vwap > 0 and live_price >= vwap * 0.998):
            return {
                **base,
                "scenario_key": "DEEP_LOW_GAP",
                "scenario_label": "深跌反抽企稳",
                "can_buy": True,
                "buy_signal": True,
                "trigger_type": "AUTO_LOW_DIP_BUY",
                "pos_scale": 0.5,
                "analysis": f"深度低开后强力反抽 +{rebound_from_low_pct:.2f}% 并收复均价线，按 ×0.5 极轻试探",
            }
        return {
            **base,
            "scenario_key": "DEEP_LOW_GAP",
            "scenario_label": "深度低开观察",
            "can_buy": False,
            "buy_signal": False,
            "pos_scale": 0.0,
            "analysis": f"深度低开 {live_pct:+.2f}% 接近跌停区，暂不抄底，严防核按钮杀跌",
        }

    # 8. 常规行情
    return {
        **base,
        "scenario_key": "NORMAL",
        "scenario_label": "常规行情",
        "analysis": "",
    }


SLOT_LABELS: dict[str, str] = {
    "pre_open": "盘前预选",
    "morning": "早盘确认",
    "midday": "午盘扫强",
    "tail": "尾盘潜伏",
    "post_close": "盘后复盘",
    "overnight": "隔夜单",
    "manual": "手动选股",
}


def resolve_slot_metadata(
    trigger_source: str = "manual",
    now: datetime | None = None,
    *,
    execution_mode_override: str = "",
) -> dict[str, str]:
    """根据触发源与当前北京时间解析时段类型、执行模式与有效交易日。"""
    t = now or cal.now_cn()
    d = t.date()
    hm = t.strftime("%H:%M")
    ts = str(trigger_source or "manual").strip()

    slot_type = ""
    if ts.startswith("timer:"):
        parts = ts.split(":")
        if len(parts) >= 2 and parts[1] in SLOT_LABELS:
            slot_type = parts[1]
    elif ts in SLOT_LABELS:
        slot_type = ts

    if not slot_type:
        if ts.startswith("timer:") and hm >= "19:30":
            slot_type = "overnight"
        elif hm < "09:30":
            slot_type = "pre_open"
        elif hm < "11:30":
            slot_type = "morning"
        elif hm < "14:20":
            slot_type = "midday"
        elif hm < "15:00":
            slot_type = "tail"
        else:
            slot_type = "post_close"

    exec_mode = str(execution_mode_override or "").strip().upper()
    if exec_mode not in ("SIGNAL_WATCH", "OVERNIGHT_OPEN"):
        exec_mode = "OVERNIGHT_OPEN" if slot_type == "overnight" else "SIGNAL_WATCH"

    is_td = cal.is_trading_day(d)
    if slot_type in ("post_close", "overnight") or hm >= "15:00" or not is_td:
        nxt = cal.next_trading_day(d)
        valid_until = nxt.strftime("%Y-%m-%d") if nxt else d.strftime("%Y-%m-%d")
    else:
        valid_until = d.strftime("%Y-%m-%d")

    return {
        "slot_type": slot_type,
        "slot_label": SLOT_LABELS.get(slot_type, "手动选股"),
        "execution_mode": exec_mode,
        "valid_until_date": valid_until,
    }


def _ensure_watch_columns(db: Database) -> None:
    try:
        cols = {str(r[1]) for r in db._conn.execute("PRAGMA table_info(sim_watch_queue)").fetchall()}
    except Exception:
        return
    migrations = (
        ("position_tier", "TEXT DEFAULT ''"),
        ("sizing_reason", "TEXT DEFAULT ''"),
        ("last_pct", "REAL DEFAULT NULL"),
        ("strategies_summary", "TEXT DEFAULT ''"),
        ("ai_verdict", "TEXT DEFAULT ''"),
        ("ai_score", "REAL DEFAULT 0.0"),
        ("ai_logic", "TEXT DEFAULT ''"),
        ("last_signal_state", "TEXT DEFAULT ''"),
        ("last_checked_at", "TEXT DEFAULT ''"),
        ("slot_type", "TEXT DEFAULT 'manual'"),
        ("execution_mode", "TEXT DEFAULT 'SIGNAL_WATCH'"),
        ("valid_until_date", "TEXT DEFAULT ''"),
        ("max_open_gap_pct", "REAL DEFAULT 5.0"),
        ("open_scenario", "TEXT DEFAULT ''"),
        ("open_scenario_label", "TEXT DEFAULT ''"),
        ("open_pos_scale", "REAL DEFAULT 1.0"),
        ("intraday_open_pct", "REAL DEFAULT NULL"),
        ("intraday_low_pct", "REAL DEFAULT NULL"),
        ("hit_limit_down", "INTEGER DEFAULT 0"),
        ("hit_limit_up", "INTEGER DEFAULT 0"),
        ("intraday_date", "TEXT DEFAULT ''"),
    )
    for col, col_def in migrations:
        if col not in cols:
            try:
                db._conn.execute(f"ALTER TABLE sim_watch_queue ADD COLUMN {col} {col_def}")
            except Exception:
                pass


def _ensure_delivery_and_position_columns(db: Database) -> None:
    """幂等补齐持仓与交割单的策略归因 / 开盘场景 / 最高浮盈 / 持仓天数扩展字段。"""
    pos_migs = (
        ("open_scenario", "TEXT DEFAULT ''"),
        ("position_tier", "TEXT DEFAULT ''"),
        ("entry_trigger", "TEXT DEFAULT ''"),
        ("trailing_stop_pct", "REAL DEFAULT 0.0"),
        ("risk_mode", "TEXT DEFAULT ''"),
        ("risk_profile", "TEXT DEFAULT ''"),
    )
    del_migs = (
        ("source_strategy", "TEXT DEFAULT ''"),
        ("open_scenario", "TEXT DEFAULT ''"),
        ("position_tier", "TEXT DEFAULT ''"),
        ("entry_price", "REAL DEFAULT 0.0"),
        ("peak_price", "REAL DEFAULT 0.0"),
        ("peak_pnl_pct", "REAL DEFAULT 0.0"),
        ("holding_days", "INTEGER DEFAULT 0"),
    )
    for tbl, migs in (("sim_positions", pos_migs), ("sim_deliveries", del_migs)):
        try:
            cols = {str(r[1]) for r in db._conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        except Exception:
            continue
        for col, col_def in migs:
            if col not in cols:
                try:
                    db._conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
                except Exception:
                    pass


def ensure_tables(db: Database) -> None:
    """幂等建表并确保默认模拟盘账户行与待买监控表存在。"""
    key = id(db)
    if key in _INITIALIZED_DBS:
        try:
            db._conn.execute("SELECT 1 FROM sim_account LIMIT 1").fetchone()
            db._conn.execute("SELECT 1 FROM sim_watch_queue LIMIT 1").fetchone()
            return
        except Exception:
            pass
    with _INIT_LOCK:
        with db.transaction(immediate=True):
            db._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sim_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_cash REAL NOT NULL DEFAULT 100000.0,
                    cash REAL NOT NULL DEFAULT 100000.0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_positions (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL,
                    avg_cost REAL NOT NULL,
                    peak_price REAL NOT NULL,
                    last_price REAL NOT NULL,
                    source_strategy TEXT DEFAULT '',
                    source_run_id TEXT DEFAULT '',
                    last_buy_date TEXT NOT NULL,
                    today_bought_shares INTEGER NOT NULL DEFAULT 0,
                    stop_loss_pct REAL DEFAULT 0.0,
                    take_profit_pct REAL DEFAULT 0.0,
                    opened_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    side TEXT NOT NULL,
                    shares INTEGER NOT NULL,
                    price REAL NOT NULL,
                    amount REAL NOT NULL,
                    commission REAL NOT NULL,
                    stamp_duty REAL NOT NULL,
                    total_fee REAL NOT NULL,
                    net_amount REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    realized_pnl_pct REAL NOT NULL DEFAULT 0.0,
                    trigger_type TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    run_id TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS sim_action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    code TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    detail_json TEXT DEFAULT '{}',
                    run_id TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS sim_watch_queue (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    target_shares INTEGER NOT NULL DEFAULT 100,
                    target_weight_pct REAL NOT NULL DEFAULT 0.0,
                    position_tier TEXT DEFAULT '',
                    sizing_reason TEXT DEFAULT '',
                    signal_price REAL NOT NULL DEFAULT 0.0,
                    ref_entry REAL NOT NULL DEFAULT 0.0,
                    ref_stop REAL NOT NULL DEFAULT 0.0,
                    last_price REAL NOT NULL DEFAULT 0.0,
                    last_pct REAL DEFAULT NULL,
                    source_strategy TEXT DEFAULT '',
                    strategies_summary TEXT DEFAULT '',
                    ai_verdict TEXT DEFAULT '',
                    ai_score REAL DEFAULT 0.0,
                    ai_logic TEXT DEFAULT '',
                    run_id TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'WATCHING',
                    open_scenario TEXT DEFAULT '',
                    open_scenario_label TEXT DEFAULT '',
                    open_pos_scale REAL DEFAULT 1.0,
                    intraday_open_pct REAL DEFAULT NULL,
                    intraday_low_pct REAL DEFAULT NULL,
                    hit_limit_down INTEGER DEFAULT 0,
                    hit_limit_up INTEGER DEFAULT 0,
                    intraday_date TEXT DEFAULT '',
                    last_signal_state TEXT DEFAULT '',
                    last_checked_at TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_daily_snapshots (
                    trade_date TEXT PRIMARY KEY,
                    total_equity REAL NOT NULL,
                    cash REAL NOT NULL,
                    market_value REAL NOT NULL,
                    total_pnl REAL NOT NULL,
                    total_pnl_pct REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    unrealized_pnl REAL NOT NULL,
                    position_ratio_pct REAL NOT NULL,
                    position_count INTEGER NOT NULL,
                    sell_trade_count INTEGER NOT NULL,
                    win_rate_pct REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_day_t_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_date TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_etf INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL,
                    shares INTEGER NOT NULL,
                    open_time TEXT NOT NULL,
                    open_price REAL NOT NULL,
                    open_fee REAL NOT NULL DEFAULT 0.0,
                    open_reason TEXT DEFAULT '',
                    close_time TEXT DEFAULT '',
                    close_price REAL DEFAULT 0.0,
                    close_fee REAL DEFAULT 0.0,
                    close_reason TEXT DEFAULT '',
                    gross_pnl REAL DEFAULT 0.0,
                    net_pnl REAL DEFAULT 0.0,
                    net_pnl_pct REAL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    run_id TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sim_day_t_date_code ON sim_day_t_sessions(trade_date DESC, code);
                CREATE INDEX IF NOT EXISTS idx_sim_deliveries_date ON sim_deliveries(trade_date DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_sim_action_logs_time ON sim_action_logs(id DESC);
                CREATE INDEX IF NOT EXISTS idx_sim_watch_status ON sim_watch_queue(status, updated_at DESC);
                """
            )
            _ensure_watch_columns(db)
            _ensure_delivery_and_position_columns(db)
            row = db._conn.execute("SELECT id FROM sim_account WHERE id = 1").fetchone()
            if not row:
                db._conn.execute(
                    "INSERT INTO sim_account(id, initial_cash, cash, updated_at) VALUES (1, 100000.0, 100000.0, ?)",
                    (_now_str(),),
                )
        _INITIALIZED_DBS.add(key)


def log_action(
    db: Database,
    action_type: str,
    code: str = "",
    name: str = "",
    status: str = "ok",
    summary: str = "",
    detail: dict[str, Any] | None = None,
    run_id: str = "",
) -> int:
    ensure_tables(db)
    with db.transaction(immediate=True):
        cur = db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _now_str(),
                str(action_type or "INFO"),
                str(code or ""),
                str(name or ""),
                str(status or "ok"),
                str(summary or ""),
                json.dumps(detail or {}, ensure_ascii=False),
                str(run_id or ""),
            ),
        )
        row_id = int(cur.lastrowid or 0)
    if str(action_type or "") != "EXIT_CHECK":
        append_audit_log(
            db, "paper_sim", str(action_type or "INFO"),
            {"code": str(code or ""), "name": str(name or ""), "status": str(status or "ok"), "summary": str(summary or ""), "detail": detail or {}, "run_id": str(run_id or "")},
        )
    return row_id


def sync_initial_cash_if_unused(db: Database, new_initial_cash: float) -> bool:
    """若模拟盘尚无持仓且无交割记录，修改设置里的模拟盘资金时同步更新账户初始资金。"""
    ensure_tables(db)
    cash_val = max(1000.0, _safe_float(new_initial_cash, 100000.0))
    with db.transaction(immediate=True):
        pos_cnt = int(db._conn.execute("SELECT COUNT(*) FROM sim_positions").fetchone()[0] or 0)
        del_cnt = int(db._conn.execute("SELECT COUNT(*) FROM sim_deliveries").fetchone()[0] or 0)
        if pos_cnt > 0 or del_cnt > 0:
            return False
        db._conn.execute(
            "UPDATE sim_account SET initial_cash = ?, cash = ?, updated_at = ? WHERE id = 1",
            (cash_val, cash_val, _now_str()),
        )
    return True


def reset_account(db: Database, initial_cash: float | None = None) -> dict[str, Any]:
    ensure_tables(db)
    with db.transaction(immediate=True):
        row = db._conn.execute("SELECT initial_cash FROM sim_account WHERE id = 1").fetchone()
        target_cash = (
            max(1000.0, _safe_float(initial_cash, 100000.0))
            if initial_cash is not None
            else (float(row["initial_cash"]) if row else 100000.0)
        )
        db._conn.execute("DELETE FROM sim_positions")
        db._conn.execute("DELETE FROM sim_deliveries")
        db._conn.execute("DELETE FROM sim_action_logs")
        db._conn.execute("DELETE FROM sim_watch_queue")
        db._conn.execute("DELETE FROM sim_daily_snapshots")
        db._conn.execute("DELETE FROM sim_day_t_sessions")
        now_reset = _now_str()
        db._conn.execute(
            "UPDATE sim_account SET initial_cash = ?, cash = ?, updated_at = ? WHERE id = 1",
            (target_cash, target_cash, now_reset),
        )
        db._conn.execute(
            "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (LAST_RESET_KV_KEY, json.dumps(now_reset, ensure_ascii=False)),
        )
    log_action(
        db,
        "ACCOUNT_RESET",
        status="ok",
        summary=f"模拟盘已重置（含清空待买监控池），初始资金 ¥{target_cash:,.2f}",
        detail={"initial_cash": target_cash},
    )
    return {
        "ok": True,
        "initial_cash": target_cash,
        "dashboard": get_dashboard(db, refresh_quotes=False),
        "message": f"模拟盘账户已重置为 ¥{target_cash:,.2f}",
    }


def _resolve_live_price(db: Database, code: str) -> tuple[float, str, bool]:
    norm = normalize_code(code)
    etf = is_etf_code(norm)
    secid = f"{'1' if norm.startswith(('5', '6', '9')) else '0'}.{norm}"
    try:
        quotes = market.fetch_batch_quotes([secid], timeout=4)
        q = quotes.get(norm)
        if q and _safe_float(q.get("price")) > 0:
            return _safe_float(q.get("price")), str(q.get("name") or norm).strip(), etf
    except Exception:
        pass
    try:
        kd = market.fetch_klines(db, norm, period="1d", limit=5)
        bars = kd.get("bars") or []
        if bars:
            last_p = _safe_float(bars[-1].get("close"))
            if last_p > 0:
                return last_p, str(kd.get("name") or norm).strip(), bool(kd.get("is_etf", etf))
    except Exception:
        pass
    return 0.0, norm, etf


# ==================== 待买实时信号监控池 ====================

def enqueue_watch_candidates(
    db: Database,
    sim_picks: list[dict[str, Any]],
    *,
    run_id: str = "",
    trigger_source: str = "manual",
    execution_mode: str = "",
    max_open_gap_pct: float = 5.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """将智能选股第四步入选标的写入待买实时监控池（跳过已在持仓中的标的）。"""
    ensure_tables(db)
    now_s = _now_str(now)
    meta = resolve_slot_metadata(trigger_source, now, execution_mode_override=execution_mode)
    gap_cap = max(1.0, min(15.0, _safe_float(max_open_gap_pct, 5.0)))
    held_rows = db._conn.execute("SELECT code FROM sim_positions").fetchall()
    held_codes = {str(r["code"]) for r in held_rows}
    enqueued: list[str] = []
    skipped_held: list[str] = []

    if meta["execution_mode"] == "OVERNIGHT_OPEN":
        init_state = f"隔夜单已预埋：将于 {meta['valid_until_date']} 09:30 开盘撮合（高开保护 ≤+{gap_cap:.1f}%）"
    elif meta["slot_type"] == "pre_open":
        init_state = f"盘前预选已入监控池：{meta['valid_until_date']} 09:30 开盘后实时监测买入信号"
    elif meta["slot_type"] == "post_close":
        init_state = f"盘后预选已入监控池：下一交易日 {meta['valid_until_date']} 09:30 自动监测买入信号"
    else:
        init_state = "已纳入盘中实时监控池，等待买入信号触发"

    with db.transaction(immediate=True):
        for pick in (sim_picks or []):
            code = normalize_code(str(pick.get("code") or ""))
            if len(code) != 6 or not code.isdigit():
                continue
            if code in held_codes:
                skipped_held.append(code)
                continue
            name = str(pick.get("name") or code).strip()
            etf = 1 if (pick.get("is_etf") or is_etf_code(code)) else 0
            sig_p = _safe_float(pick.get("price"), 0.0)
            target_sh = max(100, (int(_safe_float(pick.get("suggested_shares"), 100)) // 100) * 100)
            target_wt = round(_safe_float(pick.get("target_weight_pct") or pick.get("weight_pct"), 0.0), 2)
            tier = str(pick.get("position_tier") or "标准主仓")
            sizing_rsn = str(pick.get("sizing_reason") or "")[:200]
            ref_entry = _safe_float(pick.get("ref_entry"), sig_p)
            ref_stop = _safe_float(pick.get("ref_stop"), 0.0)
            src_strat = str(pick.get("primary_strategy_id") or "")
            strats_sum = str(pick.get("strategies_summary") or "")[:160]
            ai_verdict = str(pick.get("ai_verdict") or "")
            ai_score = round(_safe_float(pick.get("ai_score"), 0.0), 1)
            ai_logic = str(pick.get("ai_logic") or "")[:220]

            db._conn.execute(
                """
                INSERT INTO sim_watch_queue(
                    code, name, is_etf, target_shares, target_weight_pct, position_tier, sizing_reason,
                    signal_price, ref_entry, ref_stop, last_price, last_pct,
                    source_strategy, strategies_summary, ai_verdict, ai_score, ai_logic,
                    slot_type, execution_mode, valid_until_date, max_open_gap_pct,
                    run_id, status, last_signal_state, last_checked_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'WATCHING', ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,
                    is_etf=excluded.is_etf,
                    target_shares=excluded.target_shares,
                    target_weight_pct=excluded.target_weight_pct,
                    position_tier=excluded.position_tier,
                    sizing_reason=excluded.sizing_reason,
                    signal_price=excluded.signal_price,
                    ref_entry=excluded.ref_entry,
                    ref_stop=excluded.ref_stop,
                    last_price=CASE WHEN excluded.signal_price > 0 THEN excluded.signal_price ELSE sim_watch_queue.last_price END,
                    source_strategy=excluded.source_strategy,
                    strategies_summary=excluded.strategies_summary,
                    ai_verdict=excluded.ai_verdict,
                    ai_score=excluded.ai_score,
                    ai_logic=excluded.ai_logic,
                    slot_type=excluded.slot_type,
                    execution_mode=excluded.execution_mode,
                    valid_until_date=excluded.valid_until_date,
                    max_open_gap_pct=excluded.max_open_gap_pct,
                    run_id=excluded.run_id,
                    status='WATCHING',
                    last_signal_state=excluded.last_signal_state,
                    updated_at=excluded.updated_at
                """,
                (
                    code, name, etf, target_sh, target_wt, tier, sizing_rsn,
                    sig_p, ref_entry, ref_stop, sig_p,
                    src_strat, strats_sum, ai_verdict, ai_score, ai_logic,
                    meta["slot_type"], meta["execution_mode"], meta["valid_until_date"], gap_cap,
                    str(run_id or ""), init_state, now_s, now_s, now_s,
                ),
            )
            enqueued.append(code)

    if enqueued:
        if meta["execution_mode"] == "OVERNIGHT_OPEN":
            log_action(
                db, "OVERNIGHT_QUEUED", status="ok",
                summary=f"隔夜单已预埋 {len(enqueued)} 只标的，将于 {meta['valid_until_date']} 09:30 开盘校验高开上限(≤+{gap_cap:.1f}%)后按动态仓位撮合",
                detail={"codes": enqueued, "skipped_held": skipped_held, "slot_meta": meta},
                run_id=run_id,
            )
        else:
            log_action(
                db, "WATCH_ENQUEUED", status="ok",
                summary=f"[{meta['slot_label']}] 已将 {len(enqueued)} 只标的纳入实时监控池（有效至 {meta['valid_until_date']}）",
                detail={"codes": enqueued, "skipped_held": skipped_held, "slot_meta": meta},
                run_id=run_id,
            )
    return {"ok": True, "enqueued_count": len(enqueued), "codes": enqueued, "skipped_held": skipped_held, "slot_meta": meta}


def add_watch_candidate(
    db: Database,
    code: str,
    *,
    name: str = "",
    target_shares: int = 100,
    target_weight_pct: float = 0.0,
    position_tier: str = "标准主仓",
    sizing_reason: str = "手动加入实时监控",
    ref_entry: float = 0.0,
    ref_stop: float = 0.0,
    source_strategy: str = "",
    execution_mode: str = "",
    slot_type: str = "manual",
    max_open_gap_pct: float = 5.0,
) -> dict[str, Any]:
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}
    lp, ln, le = _resolve_live_price(db, norm) if (not name or ref_entry <= 0) else (0.0, name, is_etf_code(norm))
    pick = {
        "code": norm,
        "name": name or ln or norm,
        "is_etf": le,
        "price": ref_entry if ref_entry > 0 else lp,
        "ref_entry": ref_entry if ref_entry > 0 else lp,
        "ref_stop": ref_stop,
        "suggested_shares": max(100, (int(_safe_float(target_shares, 100)) // 100) * 100),
        "target_weight_pct": _safe_float(target_weight_pct, 0.0),
        "position_tier": position_tier,
        "sizing_reason": sizing_reason,
        "primary_strategy_id": source_strategy,
    }
    res = enqueue_watch_candidates(
        db, [pick], run_id="manual_watch",
        trigger_source=slot_type or "manual",
        execution_mode=execution_mode,
        max_open_gap_pct=max_open_gap_pct,
    )
    return {
        "ok": True,
        "code": norm,
        "enqueued_count": res["enqueued_count"],
        "message": f"已将 {pick['name']}({norm}) 加入待买实时监控池" if res["enqueued_count"] else f"{norm} 已在持仓中",
    }


def remove_watch_candidate(db: Database, code: str) -> dict[str, Any]:
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    with db.transaction(immediate=True):
        cur = db._conn.execute("DELETE FROM sim_watch_queue WHERE code = ?", (norm,))
        deleted = int(cur.rowcount or 0)
    if deleted:
        log_action(db, "WATCH_REMOVED", norm, norm, "ok", f"已从待买实时监控池移除 {norm}")
    return {"ok": bool(deleted), "deleted": deleted, "message": f"已移除 {norm}" if deleted else f"未找到 {norm}"}


def list_watch_queue(db: Database, *, include_done: bool = True) -> list[dict[str, Any]]:
    ensure_tables(db)
    if include_done:
        rows = db._conn.execute(
            """
            SELECT * FROM sim_watch_queue
            ORDER BY CASE WHEN status = 'WATCHING' THEN 0 ELSE 1 END, target_weight_pct DESC, updated_at DESC
            """
        ).fetchall()
    else:
        rows = db._conn.execute(
            "SELECT * FROM sim_watch_queue WHERE status = 'WATCHING' ORDER BY target_weight_pct DESC, updated_at DESC"
        ).fetchall()
    return [
        {
            "code": str(r["code"]),
            "name": str(r["name"]),
            "is_etf": bool(r["is_etf"]),
            "target_shares": int(r["target_shares"] or 100),
            "target_weight_pct": round(_safe_float(r["target_weight_pct"]), 2),
            "position_tier": str(r["position_tier"] or "标准主仓"),
            "sizing_reason": str(r["sizing_reason"] or ""),
            "signal_price": _safe_float(r["signal_price"]),
            "ref_entry": _safe_float(r["ref_entry"]),
            "ref_stop": _safe_float(r["ref_stop"]),
            "last_price": _safe_float(r["last_price"]),
            "last_pct": round(_safe_float(r["last_pct"]), 2) if r["last_pct"] is not None else None,
            "source_strategy": str(r["source_strategy"] or ""),
            "strategies_summary": str(r["strategies_summary"] or ""),
            "ai_verdict": str(r["ai_verdict"] or ""),
            "ai_score": _safe_float(r["ai_score"]),
            "ai_logic": str(r["ai_logic"] or ""),
            "slot_type": str(r["slot_type"] or "manual"),
            "slot_label": SLOT_LABELS.get(str(r["slot_type"] or "manual"), "手动选股"),
            "execution_mode": str(r["execution_mode"] or "SIGNAL_WATCH"),
            "valid_until_date": str(r["valid_until_date"] or ""),
            "max_open_gap_pct": round(_safe_float(r["max_open_gap_pct"], 5.0), 1),
            "open_scenario": str(r["open_scenario"] or ""),
            "open_scenario_label": str(r["open_scenario_label"] or ""),
            "open_pos_scale": round(_safe_float(r["open_pos_scale"], 1.0), 2),
            "intraday_open_pct": round(_safe_float(r["intraday_open_pct"]), 2) if r["intraday_open_pct"] is not None else None,
            "intraday_low_pct": round(_safe_float(r["intraday_low_pct"]), 2) if r["intraday_low_pct"] is not None else None,
            "hit_limit_down": bool(r["hit_limit_down"]),
            "hit_limit_up": bool(r["hit_limit_up"]),
            "intraday_date": str(r["intraday_date"] or ""),
            "run_id": str(r["run_id"] or ""),
            "status": str(r["status"]),
            "last_signal_state": str(r["last_signal_state"] or ""),
            "last_checked_at": str(r["last_checked_at"] or ""),
            "created_at": str(r["created_at"] or ""),
            "updated_at": str(r["updated_at"] or ""),
        }
        for r in rows
    ]


# ==================== 撮合买卖（含严格开盘时间限制） ====================

def execute_buy(
    db: Database,
    code: str,
    shares: int,
    *,
    price: float = 0.0,
    name: str = "",
    is_etf: bool | None = None,
    trigger_type: str = "MANUAL",
    reason: str = "",
    source_strategy: str = "",
    open_scenario: str = "",
    position_tier: str = "",
    run_id: str = "",
    stop_loss_pct: float = 0.0,
    take_profit_pct: float = 0.0,
    trailing_stop_pct: float = 0.0,
    risk_mode: str = "",
    risk_profile: str = "",
    ref_stop: float = 0.0,
    exit_rules: dict[str, Any] | None = None,
    require_market_open: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """模拟盘买入（按 100 股整数倍撮合，可选严格开盘时段校验，自动记录交割单与交易动作日志）。"""
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}

    if require_market_open:
        sess = get_market_session_state(now)
        if not sess["in_trading_session"]:
            msg = f"当前为{sess['phase_label']}，仅在 A 股开盘时段（09:30-11:30 / 13:00-14:57）允许买入成交"
            log_action(
                db, "BUY_DEFERRED", norm, name or norm, "skipped", msg,
                {"phase": sess["phase"], "trigger_type": trigger_type, "shares": shares}, run_id,
            )
            return {"ok": False, "deferred": True, "reason_code": "MARKET_CLOSED", "error": msg}

    lot_shares = (max(0, int(_safe_float(shares, 0))) // 100) * 100
    if lot_shares < 100:
        msg = f"{norm} 买入数量不足 1 手（100 股）"
        log_action(db, "BUY_SKIPPED", norm, name or norm, "skipped", msg, {"shares": shares, "trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = _safe_float(price, 0.0)
    resolved_name = str(name or "").strip()
    etf_flag = is_etf_code(norm) if is_etf is None else bool(is_etf)
    if exec_price <= 0 or not resolved_name:
        lp, ln, le = _resolve_live_price(db, norm)
        if exec_price <= 0:
            exec_price = lp
        if not resolved_name:
            resolved_name = ln
        if is_etf is None:
            etf_flag = le
    if not resolved_name:
        resolved_name = norm
    if exec_price <= 0:
        msg = f"{resolved_name}({norm}) 无法获取有效买入价格"
        log_action(db, "BUY_SKIPPED", norm, resolved_name, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = round(exec_price, 3 if etf_flag else 2)
    now_s = _now_str(now)
    today_s = _today_str(now)

    with db.transaction(immediate=True):
        acc = db._conn.execute("SELECT cash FROM sim_account WHERE id = 1").fetchone()
        avail_cash = float(acc["cash"]) if acc else 0.0

        amount = round(exec_price * lot_shares, 2)
        fees = calc_fees(amount, "BUY", etf_flag)
        net_cost = round(amount + fees["total_fee"], 2)

        if net_cost > avail_cash and str(trigger_type).startswith("AUTO_"):
            max_lots = int(avail_cash // (exec_price * 100.0))
            while max_lots >= 1:
                try_sh = max_lots * 100
                try_amt = round(exec_price * try_sh, 2)
                try_fee = calc_fees(try_amt, "BUY", etf_flag)
                if round(try_amt + try_fee["total_fee"], 2) <= avail_cash:
                    lot_shares = try_sh
                    amount = try_amt
                    fees = try_fee
                    net_cost = round(try_amt + try_fee["total_fee"], 2)
                    break
                max_lots -= 1

        if net_cost > avail_cash:
            msg = f"{resolved_name}({norm}) 可用现金不足：需 ¥{net_cost:,.2f}，可用 ¥{avail_cash:,.2f}"
            db._conn.execute(
                """
                INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
                VALUES (?, 'BUY_SKIPPED', ?, ?, 'skipped', ?, ?, ?)
                """,
                (
                    now_s, norm, resolved_name, msg,
                    json.dumps({"need": net_cost, "cash": avail_cash, "shares": lot_shares, "price": exec_price, "trigger_type": trigger_type}, ensure_ascii=False),
                    run_id,
                ),
            )
            return {"ok": False, "error": msg}

        eff_sl = float(stop_loss_pct or 0.0)
        eff_tp = float(take_profit_pct or 0.0)
        eff_ts = float(trailing_stop_pct or 0.0)
        eff_mode = str(risk_mode or "").strip()
        eff_prof = str(risk_profile or "").strip()
        if not str(trigger_type or "").startswith("AUTO_DAY_T") and eff_sl <= 0 and eff_tp <= 0:
            use_dyn = True if exit_rules is None else bool(exit_rules.get("dynamic_exit_enabled", True))
            if use_dyn:
                dyn = compute_dynamic_exit_lines(
                    db, norm, resolved_name, etf_flag,
                    entry_price=exec_price, ref_stop=ref_stop, use_kline_atr=True,
                )
                eff_sl = float(dyn["stop_loss_pct"])
                eff_tp = float(dyn["take_profit_pct"])
                eff_ts = float(dyn["trailing_stop_pct"])
                eff_mode = str(dyn["risk_mode"])
                eff_prof = str(dyn["risk_profile"])
            else:
                er = exit_rules or {}
                eff_sl = abs(_safe_float(er.get("stop_loss_pct"), 6.0)) if er.get("stop_loss_enabled", True) else 0.0
                eff_tp = abs(_safe_float(er.get("take_profit_pct"), 15.0)) if er.get("take_profit_enabled", True) else 0.0
                eff_ts = abs(_safe_float(er.get("trailing_stop_pct"), 5.0)) if er.get("trailing_stop_enabled", True) else 0.0
                eff_mode = "fixed"
                eff_prof = "全局固定"
        elif not eff_mode and (eff_sl > 0 or eff_tp > 0):
            eff_mode = "fixed"
            eff_prof = eff_prof or "全局固定"

        existing = db._conn.execute("SELECT * FROM sim_positions WHERE code = ?", (norm,)).fetchone()
        if existing:
            old_sh = int(existing["shares"])
            old_cost_total = float(existing["avg_cost"]) * old_sh
            new_sh = old_sh + lot_shares
            new_avg = (old_cost_total + net_cost) / new_sh
            new_peak = max(float(existing["peak_price"]), exec_price)
            old_today_sh = int(existing["today_bought_shares"]) if str(existing["last_buy_date"]) == today_s else 0
            new_today_sh = old_today_sh + lot_shares
            src_strat = str(existing["source_strategy"] or source_strategy or "")
            ex_mode = str(existing["risk_mode"] or "") if "risk_mode" in existing.keys() else ""
            ex_prof = str(existing["risk_profile"] or "") if "risk_profile" in existing.keys() else ""
            ex_ts = _safe_float(existing["trailing_stop_pct"], 0.0) if "trailing_stop_pct" in existing.keys() else 0.0
            if ex_mode == "manual" or (str(trigger_type or "").startswith("AUTO_DAY_T") and (float(existing["stop_loss_pct"] or 0.0) > 0 or ex_mode)):
                save_sl = float(existing["stop_loss_pct"] or 0.0)
                save_tp = float(existing["take_profit_pct"] or 0.0)
                save_ts = ex_ts
                save_mode = ex_mode
                save_prof = ex_prof
            else:
                save_sl = float(eff_sl or existing["stop_loss_pct"] or 0.0)
                save_tp = float(eff_tp or existing["take_profit_pct"] or 0.0)
                save_ts = float(eff_ts or ex_ts or 0.0)
                save_mode = eff_mode or ex_mode
                save_prof = eff_prof or ex_prof
            db._conn.execute(
                """
                UPDATE sim_positions
                SET name=?, is_etf=?, shares=?, avg_cost=?, peak_price=?, last_price=?,
                    source_strategy=?, source_run_id=?, open_scenario=?, position_tier=?, entry_trigger=?,
                    last_buy_date=?, today_bought_shares=?,
                    stop_loss_pct=?, take_profit_pct=?, trailing_stop_pct=?, risk_mode=?, risk_profile=?, updated_at=?
                WHERE code=?
                """,
                (
                    resolved_name, 1 if etf_flag else 0, new_sh, round(new_avg, 4), new_peak, exec_price,
                    src_strat, run_id or str(existing["source_run_id"] or ""),
                    str(existing["open_scenario"] or open_scenario or "NORMAL"),
                    str(existing["position_tier"] or position_tier or ""),
                    str(existing["entry_trigger"] or trigger_type or "MANUAL"),
                    today_s, new_today_sh,
                    save_sl, save_tp, save_ts, save_mode, save_prof,
                    now_s, norm,
                ),
            )
        else:
            new_avg = net_cost / lot_shares
            db._conn.execute(
                """
                INSERT INTO sim_positions(
                    code, name, is_etf, shares, avg_cost, peak_price, last_price,
                    source_strategy, source_run_id, open_scenario, position_tier, entry_trigger,
                    last_buy_date, today_bought_shares,
                    stop_loss_pct, take_profit_pct, trailing_stop_pct, risk_mode, risk_profile, opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm, resolved_name, 1 if etf_flag else 0, lot_shares, round(new_avg, 4), exec_price, exec_price,
                    str(source_strategy or ""), str(run_id or ""), str(open_scenario or "NORMAL"),
                    str(position_tier or ""), str(trigger_type or "MANUAL"),
                    today_s, lot_shares,
                    eff_sl, eff_tp, eff_ts, eff_mode, eff_prof, now_s, now_s,
                ),
            )

        new_cash = round(avail_cash - net_cost, 2)
        db._conn.execute("UPDATE sim_account SET cash = ?, updated_at = ? WHERE id = 1", (new_cash, now_s))

        cur = db._conn.execute(
            """
            INSERT INTO sim_deliveries(
                created_at, trade_date, code, name, is_etf, side, shares, price,
                amount, commission, stamp_duty, total_fee, net_amount,
                realized_pnl, realized_pnl_pct, trigger_type, reason, run_id,
                source_strategy, open_scenario, position_tier, entry_price, peak_price, peak_pnl_pct, holding_days
            ) VALUES (?, ?, ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0)
            """,
            (
                now_s, today_s, norm, resolved_name, 1 if etf_flag else 0, lot_shares, exec_price,
                amount, fees["commission"], fees["stamp_duty"], fees["total_fee"], -net_cost,
                str(trigger_type or "MANUAL"), str(reason or ""), str(run_id or ""),
                str(source_strategy or ""), str(open_scenario or "NORMAL"), str(position_tier or ""),
                exec_price, exec_price,
            ),
        )
        delivery_id = int(cur.lastrowid or 0)
        act_type = (
            str(trigger_type)
            if str(trigger_type) in ("AUTO_OVERNIGHT_BUY", "AUTO_PULLBACK_BUY", "AUTO_LOW_DIP_BUY", "AUTO_REBOUND_BUY", "AUTO_SIGNAL_BUY", "AUTO_DAY_T_BUY")
            else "BUY_FILLED"
        )
        summary = f"买入 {resolved_name}({norm}) {lot_shares} 股 @ ¥{exec_price:.{3 if etf_flag else 2}f}，费用 ¥{fees['total_fee']:.2f}"
        if reason:
            summary += f" · {reason[:80]}"
        db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, ?, ?, ?, 'ok', ?, ?, ?)
            """,
            (
                now_s, act_type, norm, resolved_name, summary,
                json.dumps({
                    "delivery_id": delivery_id, "shares": lot_shares, "price": exec_price,
                    "amount": amount, "total_fee": fees["total_fee"], "net_cost": net_cost,
                    "cash_after": new_cash, "trigger_type": trigger_type, "reason": reason,
                    "source_strategy": source_strategy,
                }, ensure_ascii=False),
                str(run_id or ""),
            ),
        )

    append_audit_log(
        db, "paper_sim", act_type,
        {
            "delivery_id": delivery_id, "side": "BUY", "code": norm, "name": resolved_name,
            "is_etf": etf_flag, "shares": lot_shares, "price": exec_price, "amount": amount,
            "total_fee": fees["total_fee"], "net_cost": net_cost, "cash_after": new_cash,
            "trigger_type": trigger_type, "source_strategy": str(source_strategy or ""),
            "open_scenario": str(open_scenario or "NORMAL"), "position_tier": str(position_tier or ""),
            "reason": str(reason or ""), "run_id": str(run_id or ""),
        },
        now=now,
    )
    record_daily_snapshot(db, now=now)

    return {
        "ok": True,
        "delivery_id": delivery_id,
        "side": "BUY",
        "code": norm,
        "name": resolved_name,
        "is_etf": etf_flag,
        "shares": lot_shares,
        "price": exec_price,
        "amount": amount,
        "fees": fees,
        "net_cost": net_cost,
        "cash_after": new_cash,
        "trigger_type": trigger_type,
        "message": summary,
    }


def execute_sell(
    db: Database,
    code: str,
    shares: int = 0,
    *,
    price: float = 0.0,
    trigger_type: str = "MANUAL",
    reason: str = "",
    run_id: str = "",
    enforce_t1: bool = True,
    require_market_open: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """模拟盘卖出（含开盘时段约束、A 股 T+1 限制、印花税、已实现盈亏计算与日志落库）。"""
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    if len(norm) != 6 or not norm.isdigit():
        return {"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}

    if require_market_open:
        sess = get_market_session_state(now)
        if not sess["in_trading_session"]:
            msg = f"当前为{sess['phase_label']}，仅在 A 股开盘时段（09:30-11:30 / 13:00-14:57）允许卖出成交"
            log_action(
                db, "SELL_DEFERRED", norm, norm, "skipped", msg,
                {"phase": sess["phase"], "trigger_type": trigger_type, "reason": reason}, run_id,
            )
            return {"ok": False, "deferred": True, "reason_code": "MARKET_CLOSED", "error": msg}

    now_s = _now_str(now)
    today_s = _today_str(now)

    row = db._conn.execute("SELECT * FROM sim_positions WHERE code = ?", (norm,)).fetchone()
    if not row:
        msg = f"未持有 {norm}，无法卖出"
        log_action(db, "SELL_SKIPPED", norm, norm, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    pos_name = str(row["name"] or norm)
    etf_flag = bool(row["is_etf"])
    total_sh = int(row["shares"])
    avg_cost = float(row["avg_cost"])
    last_buy_date = str(row["last_buy_date"] or "")
    locked_sh = int(row["today_bought_shares"] or 0) if (enforce_t1 and last_buy_date == today_s) else 0
    sellable_sh = max(0, total_sh - locked_sh)

    req_sh = int(_safe_float(shares, 0))
    if req_sh <= 0:
        sell_sh = sellable_sh
    else:
        sell_sh = req_sh if req_sh == total_sh else (req_sh // 100) * 100

    if sellable_sh <= 0:
        msg = f"{pos_name}({norm}) 触发 A 股 T+1 限制：当日买入 {locked_sh} 股，需次一交易日方可卖出"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"locked_shares": locked_sh, "trigger_type": trigger_type, "reason": reason}, run_id)
        return {"ok": False, "error": msg, "reason_code": "T_PLUS_1_LOCKED"}

    if sell_sh <= 0 or sell_sh > sellable_sh:
        msg = f"{pos_name}({norm}) 可卖数量不足：请求 {sell_sh} 股，当前可卖 {sellable_sh} 股"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"requested": sell_sh, "sellable": sellable_sh, "trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = _safe_float(price, 0.0)
    if exec_price <= 0:
        lp, _ln, _le = _resolve_live_price(db, norm)
        exec_price = lp if lp > 0 else _safe_float(row["last_price"], avg_cost)
    if exec_price <= 0:
        msg = f"{pos_name}({norm}) 无法获取有效卖出价格"
        log_action(db, "SELL_SKIPPED", norm, pos_name, "skipped", msg, {"trigger_type": trigger_type}, run_id)
        return {"ok": False, "error": msg}

    exec_price = round(exec_price, 3 if etf_flag else 2)
    amount = round(exec_price * sell_sh, 2)
    fees = calc_fees(amount, "SELL", etf_flag)
    net_proceeds = round(amount - fees["total_fee"], 2)
    cost_basis = avg_cost * sell_sh
    realized_pnl = round(net_proceeds - cost_basis, 2)
    realized_pnl_pct = round(realized_pnl / cost_basis * 100.0, 2) if cost_basis > 0 else 0.0
    pos_keys = set(row.keys())
    pos_src_strat = str(row["source_strategy"] or "") if "source_strategy" in pos_keys else ""
    pos_open_scen = str(row["open_scenario"] or "NORMAL") if "open_scenario" in pos_keys else "NORMAL"
    pos_tier = str(row["position_tier"] or "") if "position_tier" in pos_keys else ""
    pos_peak = max(_safe_float(row["peak_price"], avg_cost), exec_price)
    peak_pnl_pct = round((pos_peak - avg_cost) / avg_cost * 100.0, 2) if avg_cost > 0 else 0.0
    hold_days = _calc_holding_days(str(row["opened_at"] or ""), now)

    with db.transaction(immediate=True):
        acc = db._conn.execute("SELECT cash FROM sim_account WHERE id = 1").fetchone()
        avail_cash = float(acc["cash"]) if acc else 0.0
        new_cash = round(avail_cash + net_proceeds, 2)
        db._conn.execute("UPDATE sim_account SET cash = ?, updated_at = ? WHERE id = 1", (new_cash, now_s))

        rem_sh = total_sh - sell_sh
        if rem_sh <= 0:
            db._conn.execute("DELETE FROM sim_positions WHERE code = ?", (norm,))
        else:
            db._conn.execute(
                "UPDATE sim_positions SET shares = ?, last_price = ?, updated_at = ? WHERE code = ?",
                (rem_sh, exec_price, now_s, norm),
            )

        cur = db._conn.execute(
            """
            INSERT INTO sim_deliveries(
                created_at, trade_date, code, name, is_etf, side, shares, price,
                amount, commission, stamp_duty, total_fee, net_amount,
                realized_pnl, realized_pnl_pct, trigger_type, reason, run_id,
                source_strategy, open_scenario, position_tier, entry_price, peak_price, peak_pnl_pct, holding_days
            ) VALUES (?, ?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_s, today_s, norm, pos_name, 1 if etf_flag else 0, sell_sh, exec_price,
                amount, fees["commission"], fees["stamp_duty"], fees["total_fee"], net_proceeds,
                realized_pnl, realized_pnl_pct, str(trigger_type or "MANUAL"), str(reason or ""), str(run_id or ""),
                pos_src_strat, pos_open_scen, pos_tier, round(avg_cost, 4), round(pos_peak, 4), peak_pnl_pct, hold_days,
            ),
        )
        delivery_id = int(cur.lastrowid or 0)
        act_type = trigger_type if str(trigger_type).startswith("AUTO_") else "SELL_FILLED"
        summary = (
            f"卖出 {pos_name}({norm}) {sell_sh} 股 @ ¥{exec_price:.{3 if etf_flag else 2}f}，"
            f"已实现盈亏 {realized_pnl:+,.2f}（{realized_pnl_pct:+.2f}%），费用 ¥{fees['total_fee']:.2f}"
        )
        db._conn.execute(
            """
            INSERT INTO sim_action_logs(created_at, action_type, code, name, status, summary, detail_json, run_id)
            VALUES (?, ?, ?, ?, 'ok', ?, ?, ?)
            """,
            (
                now_s, act_type, norm, pos_name, summary,
                json.dumps({
                    "delivery_id": delivery_id, "shares": sell_sh, "remaining_shares": rem_sh,
                    "price": exec_price, "amount": amount, "total_fee": fees["total_fee"],
                    "net_proceeds": net_proceeds, "realized_pnl": realized_pnl,
                    "realized_pnl_pct": realized_pnl_pct, "cash_after": new_cash,
                    "trigger_type": trigger_type, "reason": reason,
                }, ensure_ascii=False),
                str(run_id or ""),
            ),
        )

    append_audit_log(
        db, "paper_sim", act_type,
        {
            "delivery_id": delivery_id, "side": "SELL", "code": norm, "name": pos_name,
            "is_etf": etf_flag, "shares": sell_sh, "entry_price": round(avg_cost, 4),
            "exit_price": exec_price, "peak_price": round(pos_peak, 4), "peak_pnl_pct": peak_pnl_pct,
            "holding_days": hold_days, "realized_pnl": realized_pnl, "realized_pnl_pct": realized_pnl_pct,
            "total_fee": fees["total_fee"], "cash_after": new_cash,
            "trigger_type": trigger_type, "source_strategy": pos_src_strat,
            "open_scenario": pos_open_scen, "position_tier": pos_tier,
            "reason": str(reason or ""), "run_id": str(run_id or ""),
        },
        now=now,
    )
    record_daily_snapshot(db, now=now)

    return {
        "ok": True,
        "delivery_id": delivery_id,
        "side": "SELL",
        "code": norm,
        "name": pos_name,
        "is_etf": etf_flag,
        "shares": sell_sh,
        "remaining_shares": rem_sh,
        "price": exec_price,
        "amount": amount,
        "fees": fees,
        "net_proceeds": net_proceeds,
        "realized_pnl": realized_pnl,
        "realized_pnl_pct": realized_pnl_pct,
        "peak_pnl_pct": peak_pnl_pct,
        "holding_days": hold_days,
        "cash_after": new_cash,
        "trigger_type": trigger_type,
        "message": summary,
    }


def _calc_holding_days(opened_at: str, now: datetime | None = None) -> int:
    try:
        dt = datetime.strptime(str(opened_at)[:10], "%Y-%m-%d").date()
        return max(0, ((now or cal.now_cn()).date() - dt).days)
    except Exception:
        return 0


_BROAD_ETF_KEYS = (
    "沪深300", "A500", "中证500", "上证50", "中证1000", "中证2000",
    "红利", "黄金", "央企", "国企", "银行", "消费", "医药", "公用", "自由现金流",
)
_HIGH_BETA_ETF_KEYS = (
    "半导体", "芯片", "科创", "创业", "创新药", "人工", "AI",
    "机器人", "算力", "军工", "券商", "恒生科技", "港股科技",
)


def _classify_symbol_risk_profile(code: str, name: str, is_etf: bool) -> dict[str, Any]:
    """按标的类型与涨跌幅限制板块划分动态止盈/止损/回撤区间（min, max, default）。"""
    nm = str(name or "").upper()
    if is_etf:
        is_broad = any(k in nm for k in _BROAD_ETF_KEYS) and not any(k in nm for k in _HIGH_BETA_ETF_KEYS)
        if is_broad:
            return {"profile": "宽基ETF", "sl": (3.0, 4.5, 3.8), "tp": (8.0, 12.0, 10.0), "ts": (2.5, 3.5, 3.0)}
        return {"profile": "主题ETF", "sl": (4.5, 6.5, 5.5), "tp": (12.0, 18.0, 14.5), "ts": (3.5, 4.5, 4.0)}

    lim = get_price_limit_pct(code, name, False)
    if lim >= 29.0:
        return {"profile": "30cm北交所", "sl": (8.0, 12.0, 9.5), "tp": (20.0, 32.0, 25.0), "ts": (6.5, 9.0, 7.5)}
    if lim >= 19.0:
        return {"profile": "20cm成长", "sl": (7.0, 10.0, 8.0), "tp": (18.0, 28.0, 22.0), "ts": (5.5, 8.0, 6.5)}
    return {"profile": "10cm主板", "sl": (5.0, 7.5, 6.0), "tp": (12.0, 20.0, 15.0), "ts": (4.0, 5.5, 4.8)}


def _calc_atr14_pct(db: Database, code: str) -> float | None:
    """计算标的 14 日 ATR 占最新收盘价百分比，数据不足或异常时返回 None。"""
    try:
        kd = market.fetch_klines(db, code, period="1d", limit=30)
        bars = (kd or {}).get("bars") or []
        if len(bars) < 10:
            return None
        trs: list[float] = []
        for i in range(1, len(bars)):
            cur = bars[i]
            prev = bars[i - 1]
            h = _safe_float(cur.get("high"), 0.0)
            lo = _safe_float(cur.get("low"), 0.0)
            pc = _safe_float(prev.get("close"), 0.0)
            if h <= 0 or lo <= 0 or pc <= 0:
                continue
            trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
        if len(trs) < 5:
            return None
        last_close = _safe_float(bars[-1].get("close"), 0.0)
        if last_close <= 0:
            return None
        window = trs[-14:]
        return round((sum(window) / len(window)) / last_close * 100.0, 2)
    except Exception:
        return None


def compute_dynamic_exit_lines(
    db: Database,
    code: str,
    name: str,
    is_etf: bool,
    *,
    entry_price: float = 0.0,
    ref_stop: float = 0.0,
    use_kline_atr: bool = True,
) -> dict[str, Any]:
    """根据 14 日 ATR% 波动率 + 板块区间 + AI 参考止损位计算单只标的动态止盈止损线。"""
    prof = _classify_symbol_risk_profile(code, name, is_etf)
    sl_min, sl_max, sl_def = prof["sl"]
    tp_min, tp_max, tp_def = prof["tp"]
    ts_min, ts_max, ts_def = prof["ts"]
    pname = prof["profile"]

    atr_pct = _calc_atr14_pct(db, code) if use_kline_atr else None
    if atr_pct is not None and atr_pct > 0:
        sl = round(max(sl_min, min(sl_max, 2.0 * atr_pct)), 1)
        tp = round(max(tp_min, min(tp_max, max(4.5 * atr_pct, sl * 2.1))), 1)
        ts = round(max(ts_min, min(ts_max, 1.5 * atr_pct)), 1)
        label = f"{pname}·ATR{atr_pct:.1f}%"
    else:
        sl, tp, ts = sl_def, tp_def, ts_def
        label = f"{pname}·默认"

    if ref_stop > 0 and entry_price > 0 and ref_stop < entry_price:
        ai_sl = round((entry_price - ref_stop) / entry_price * 100.0, 1)
        if sl_min <= ai_sl <= sl_max:
            sl = ai_sl
            tp = round(max(tp_min, min(tp_max, max(tp, sl * 2.1))), 1)
            label += "·AI止损"

    return {
        "stop_loss_pct": sl,
        "take_profit_pct": tp,
        "trailing_stop_pct": ts,
        "risk_mode": "dynamic",
        "risk_profile": label,
        "atr_pct": atr_pct,
    }


def _resolve_position_exit_lines(
    db: Database,
    pos: dict[str, Any],
    exit_rules: dict[str, Any] | None,
    *,
    peak_pnl_pct: float = 0.0,
) -> dict[str, Any]:
    rules = exit_rules or {}
    sl_on = bool(rules.get("stop_loss_enabled", True))
    tp_on = bool(rules.get("take_profit_enabled", True))
    ts_on = bool(rules.get("trailing_stop_enabled", True))
    dyn_on = bool(rules.get("dynamic_exit_enabled", True))
    be_on = bool(rules.get("breakeven_protect_enabled", True))

    g_sl = abs(_safe_float(rules.get("stop_loss_pct"), 6.0))
    g_tp = abs(_safe_float(rules.get("take_profit_pct"), 15.0))
    g_ts = abs(_safe_float(rules.get("trailing_stop_pct"), 5.0))

    p_mode = str(pos.get("risk_mode") or "").strip()
    p_prof = str(pos.get("risk_profile") or "").strip()
    p_sl = abs(_safe_float(pos.get("stop_loss_pct"), 0.0))
    p_tp = abs(_safe_float(pos.get("take_profit_pct"), 0.0))
    p_ts = abs(_safe_float(pos.get("trailing_stop_pct"), 0.0))

    if p_mode == "manual":
        sl_pct = p_sl if p_sl > 0 else g_sl
        tp_pct = p_tp if p_tp > 0 else g_tp
        ts_pct = p_ts if p_ts > 0 else g_ts
        risk_mode = "manual"
        risk_profile = p_prof or "手动自定义"
    elif dyn_on:
        if p_mode == "dynamic" and p_sl > 0 and p_tp > 0:
            sl_pct = p_sl
            tp_pct = p_tp
            ts_pct = p_ts if p_ts > 0 else g_ts
            risk_mode = "dynamic"
            risk_profile = p_prof or "动态ATR"
        else:
            dyn = compute_dynamic_exit_lines(
                db, str(pos.get("code") or ""), str(pos.get("name") or ""),
                bool(pos.get("is_etf")),
                entry_price=_safe_float(pos.get("avg_cost"), 0.0),
                use_kline_atr=True,
            )
            sl_pct = float(dyn["stop_loss_pct"])
            tp_pct = float(dyn["take_profit_pct"])
            ts_pct = float(dyn["trailing_stop_pct"])
            risk_mode = "dynamic"
            risk_profile = str(dyn["risk_profile"])
    else:
        sl_pct = g_sl
        tp_pct = g_tp
        ts_pct = g_ts
        risk_mode = "fixed"
        risk_profile = "全局固定"

    breakeven_active = bool(be_on and sl_on and tp_on and tp_pct > 0 and peak_pnl_pct >= tp_pct * 0.5)
    stop_loss_line_pct = 0.5 if breakeven_active else (-sl_pct if (sl_on and sl_pct > 0) else None)
    return {
        "sl_on": sl_on,
        "tp_on": tp_on,
        "ts_on": ts_on,
        "sl_pct": round(sl_pct, 1),
        "tp_pct": round(tp_pct, 1),
        "ts_pct": round(ts_pct, 1),
        "risk_mode": risk_mode,
        "risk_profile": risk_profile,
        "breakeven_active": breakeven_active,
        "stop_loss_line_pct": round(stop_loss_line_pct, 1) if stop_loss_line_pct is not None else None,
        "take_profit_line_pct": round(tp_pct, 1) if (tp_on and tp_pct > 0) else None,
        "trailing_stop_line_pct": round(ts_pct, 1) if (ts_on and ts_pct > 0) else None,
    }


def update_position_risk(
    db: Database,
    code: str,
    *,
    stop_loss_pct: float | None = None,
    take_profit_pct: float | None = None,
    trailing_stop_pct: float | None = None,
    reset_dynamic: bool = False,
) -> dict[str, Any]:
    """手动调整单只持仓的止盈/止损/移动回撤线，或一键恢复为按 ATR 动态定线。"""
    ensure_tables(db)
    norm = normalize_code(str(code or ""))
    row = db._conn.execute("SELECT * FROM sim_positions WHERE code = ?", (norm,)).fetchone()
    if not row:
        return {"ok": False, "error": f"未找到持仓 {norm}"}
    name = str(row["name"] or norm)
    etf_flag = bool(row["is_etf"])
    avg_cost = _safe_float(row["avg_cost"], 0.0)
    now_s = _now_str()

    if reset_dynamic:
        dyn = compute_dynamic_exit_lines(db, norm, name, etf_flag, entry_price=avg_cost, use_kline_atr=True)
        new_sl = float(dyn["stop_loss_pct"])
        new_tp = float(dyn["take_profit_pct"])
        new_ts = float(dyn["trailing_stop_pct"])
        new_mode = "dynamic"
        new_prof = str(dyn["risk_profile"])
        summary = f"已恢复 {name}({norm}) 为动态定线（{new_prof}）：止损 -{new_sl:.1f}% / 止盈 +{new_tp:.1f}% / 回撤 {new_ts:.1f}%"
    else:
        cur_sl = abs(_safe_float(row["stop_loss_pct"], 6.0)) or 6.0
        cur_tp = abs(_safe_float(row["take_profit_pct"], 15.0)) or 15.0
        cur_ts = abs(_safe_float(row["trailing_stop_pct"], 5.0)) if "trailing_stop_pct" in row.keys() else 5.0
        new_sl = round(max(0.5, min(50.0, abs(_safe_float(stop_loss_pct, cur_sl)))), 1) if stop_loss_pct is not None else round(cur_sl, 1)
        new_tp = round(max(0.5, min(200.0, abs(_safe_float(take_profit_pct, cur_tp)))), 1) if take_profit_pct is not None else round(cur_tp, 1)
        new_ts = round(max(0.5, min(50.0, abs(_safe_float(trailing_stop_pct, cur_ts or 5.0)))), 1) if trailing_stop_pct is not None else round(cur_ts or 5.0, 1)
        new_mode = "manual"
        new_prof = "手动自定义"
        summary = f"手动调整 {name}({norm}) 风控线：止损 -{new_sl:.1f}% / 止盈 +{new_tp:.1f}% / 回撤 {new_ts:.1f}%"

    with db.transaction(immediate=True):
        db._conn.execute(
            """
            UPDATE sim_positions
            SET stop_loss_pct=?, take_profit_pct=?, trailing_stop_pct=?, risk_mode=?, risk_profile=?, updated_at=?
            WHERE code=?
            """,
            (new_sl, new_tp, new_ts, new_mode, new_prof, now_s, norm),
        )
    log_action(
        db, "RISK_UPDATE", norm, name, "ok", summary,
        {"stop_loss_pct": new_sl, "take_profit_pct": new_tp, "trailing_stop_pct": new_ts, "risk_mode": new_mode, "risk_profile": new_prof},
    )
    return {
        "ok": True,
        "code": norm,
        "name": name,
        "stop_loss_pct": new_sl,
        "take_profit_pct": new_tp,
        "trailing_stop_pct": new_ts,
        "risk_mode": new_mode,
        "risk_profile": new_prof,
        "message": summary,
    }


def _build_position_monitor_info(
    upnl_pct: float,
    dd_peak: float,
    peak_price: float,
    avg_cost: float,
    sellable: int,
    locked: int,
    exit_rules: dict[str, Any] | None,
    in_open: bool,
    *,
    resolved: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rules = exit_rules or {}
    if resolved is None:
        sl_on = bool(rules.get("stop_loss_enabled", True))
        sl_pct = abs(_safe_float(rules.get("stop_loss_pct"), 6.0))
        tp_on = bool(rules.get("take_profit_enabled", True))
        tp_pct = abs(_safe_float(rules.get("take_profit_pct"), 15.0))
        ts_on = bool(rules.get("trailing_stop_enabled", True))
        ts_pct = abs(_safe_float(rules.get("trailing_stop_pct"), 5.0))
        resolved = {
            "sl_on": sl_on,
            "tp_on": tp_on,
            "ts_on": ts_on,
            "sl_pct": sl_pct,
            "tp_pct": tp_pct,
            "ts_pct": ts_pct,
            "risk_mode": "fixed",
            "risk_profile": "全局固定",
            "breakeven_active": False,
            "stop_loss_line_pct": -sl_pct if (sl_on and sl_pct > 0) else None,
            "take_profit_line_pct": tp_pct if (tp_on and tp_pct > 0) else None,
            "trailing_stop_line_pct": ts_pct if (ts_on and ts_pct > 0) else None,
        }

    sl_line = resolved["stop_loss_line_pct"]
    tp_line = resolved["take_profit_line_pct"]
    ts_line = resolved["trailing_stop_line_pct"]
    be_active = bool(resolved.get("breakeven_active"))

    dist_sl = round(upnl_pct - sl_line, 2) if sl_line is not None else None
    dist_tp = round(tp_line - upnl_pct, 2) if tp_line is not None else None

    if sl_line is not None and upnl_pct <= sl_line:
        if be_active:
            state_lbl = "触及保本保护预警(T+1锁定)" if sellable <= 0 and locked > 0 else "已触及保本保护线"
        else:
            state_lbl = "触及止损预警(T+1锁定)" if sellable <= 0 and locked > 0 else "已触及止损线"
        alert = True
    elif tp_line is not None and upnl_pct >= tp_line:
        state_lbl = "触及止盈预警(T+1锁定)" if sellable <= 0 and locked > 0 else "已触及止盈线"
        alert = True
    elif ts_line is not None and peak_price > avg_cost and dd_peak >= ts_line:
        state_lbl = "触及回撤预警(T+1锁定)" if sellable <= 0 and locked > 0 else "已触及移动回撤线"
        alert = True
    elif not in_open:
        state_lbl = "休市待开盘（开盘后自动监控止盈/止损）"
        alert = False
    elif sellable <= 0 and locked > 0:
        state_lbl = "T+1 锁定中（监控盈亏，次日可卖）"
        alert = False
    else:
        parts = []
        if dist_sl is not None:
            parts.append(f"距{'保本' if be_active else '止损'} {dist_sl:.1f}%")
        if dist_tp is not None:
            parts.append(f"距止盈 {dist_tp:.1f}%")
        state_lbl = "实时监控中" + (f" · {' / '.join(parts)}" if parts else "")
        alert = False

    return {
        "stop_loss_line_pct": sl_line,
        "take_profit_line_pct": tp_line,
        "trailing_stop_line_pct": ts_line,
        "risk_mode": resolved["risk_mode"],
        "risk_profile": resolved["risk_profile"],
        "breakeven_active": be_active,
        "dist_to_stop_loss_pct": dist_sl,
        "dist_to_take_profit_pct": dist_tp,
        "monitor_status": state_lbl,
        "monitor_alert": alert,
    }


def get_dashboard(
    db: Database,
    *,
    refresh_quotes: bool = True,
    exit_rules: dict[str, Any] | None = None,
    open_rules: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """返回模拟盘完整看板数据（账户 KPI + 持仓明细与仓位占比 + 实时风控距离 + 成交汇总）。"""
    ensure_tables(db)
    sess = get_market_session_state(now)
    in_open = sess["in_trading_session"]

    acc = db._conn.execute("SELECT * FROM sim_account WHERE id = 1").fetchone()
    initial_cash = float(acc["initial_cash"]) if acc else 100000.0
    cash = float(acc["cash"]) if acc else 100000.0

    raw_rows = db._conn.execute("SELECT * FROM sim_positions ORDER BY opened_at DESC, code ASC").fetchall()
    live_map: dict[str, dict[str, Any]] = {}
    if refresh_quotes and raw_rows:
        secids = [
            f"{'1' if str(r['code']).startswith(('5', '6', '9')) else '0'}.{r['code']}"
            for r in raw_rows
        ]
        try:
            live_map = market.fetch_batch_quotes(secids, timeout=5)
        except Exception:
            live_map = {}

    today_s = _today_str(now)
    now_s = _now_str(now)
    positions: list[dict[str, Any]] = []
    market_value = 0.0
    total_unrealized = 0.0
    updates: list[tuple[float, float, str, str]] = []

    for r in raw_rows:
        code = str(r["code"])
        etf = bool(r["is_etf"])
        shares = int(r["shares"])
        avg_cost = float(r["avg_cost"])
        prev_last = float(r["last_price"] or avg_cost)
        prev_peak = float(r["peak_price"] or avg_cost)
        q = live_map.get(code)
        cur_price = _safe_float((q or {}).get("price"), 0.0)
        if cur_price <= 0:
            cur_price = prev_last if prev_last > 0 else avg_cost
        peak_price = max(prev_peak, cur_price)
        if refresh_quotes and q and _safe_float(q.get("price"), 0.0) > 0:
            updates.append((cur_price, peak_price, now_s, code))

        mv = round(cur_price * shares, 2)
        cost_val = avg_cost * shares
        upnl = round(mv - cost_val, 2)
        upnl_pct = round(upnl / cost_val * 100.0, 2) if cost_val > 0 else 0.0
        dd_peak_pct = max(0.0, round((peak_price - cur_price) / peak_price * 100.0, 2)) if peak_price > 0 else 0.0
        locked = int(r["today_bought_shares"] or 0) if str(r["last_buy_date"] or "") == today_s else 0
        sellable = max(0, shares - locked)
        day_pct = _safe_float((q or {}).get("pct"), 0.0) if q else None
        pos_name = str(r["name"] or code)
        price_limit_pct = get_price_limit_pct(code, pos_name, etf)
        pos_sc_key = ""
        pos_sc_lbl = ""
        if day_pct is not None:
            pos_sc = classify_open_scenario(
                code, pos_name, etf, cur_price, day_pct,
                open_pct=_safe_float((q or {}).get("open_pct"), None) if (q or {}).get("open_pct") is not None else None,
                low_pct=_safe_float((q or {}).get("low_pct"), None) if (q or {}).get("low_pct") is not None else None,
                high_pct=_safe_float((q or {}).get("high_pct"), None) if (q or {}).get("high_pct") is not None else None,
                open_rules=open_rules,
            )
            pos_sc_key = pos_sc["scenario_key"]
            pos_sc_lbl = pos_sc["scenario_label"] if pos_sc_key != "NORMAL" else ""
        peak_pnl_pct = ((peak_price - avg_cost) / avg_cost * 100.0) if avg_cost > 0 else 0.0
        row_keys = r.keys()
        pos_risk_ctx = {
            "code": code,
            "name": pos_name,
            "is_etf": etf,
            "avg_cost": avg_cost,
            "stop_loss_pct": _safe_float(r["stop_loss_pct"], 0.0) if "stop_loss_pct" in row_keys else 0.0,
            "take_profit_pct": _safe_float(r["take_profit_pct"], 0.0) if "take_profit_pct" in row_keys else 0.0,
            "trailing_stop_pct": _safe_float(r["trailing_stop_pct"], 0.0) if "trailing_stop_pct" in row_keys else 0.0,
            "risk_mode": str(r["risk_mode"] or "") if "risk_mode" in row_keys else "",
            "risk_profile": str(r["risk_profile"] or "") if "risk_profile" in row_keys else "",
        }
        resolved_risk = _resolve_position_exit_lines(db, pos_risk_ctx, exit_rules, peak_pnl_pct=peak_pnl_pct)
        mon_info = _build_position_monitor_info(
            upnl_pct, dd_peak_pct, peak_price, avg_cost, sellable, locked, exit_rules, in_open,
            resolved=resolved_risk,
        )
        if pos_sc_key == "LIMIT_UP_SEALED" and (open_rules or DEFAULT_OPEN_RULES).get("limit_up_hold_lock", True):
            mon_info["monitor_status"] = f"涨停锁仓保护(+{int(price_limit_pct)}cm)，开板回落再执行止盈"
            mon_info["monitor_alert"] = False
        elif pos_sc_key == "LIMIT_DOWN_SEALED" and (open_rules or DEFAULT_OPEN_RULES).get("limit_down_sell_block", True):
            mon_info["monitor_status"] = f"跌停封死(-{int(price_limit_pct)}cm)无买盘，盯开板后第一时间止损"
            mon_info["monitor_alert"] = True

        market_value += mv
        total_unrealized += upnl
        positions.append(
            {
                "code": code,
                "name": pos_name,
                "is_etf": etf,
                "price_limit_pct": price_limit_pct,
                "open_scenario": pos_sc_key,
                "open_scenario_label": pos_sc_lbl,
                "shares": shares,
                "sellable_shares": sellable,
                "locked_t1_shares": locked,
                "avg_cost": round(avg_cost, 3 if etf else 2),
                "last_price": round(cur_price, 3 if etf else 2),
                "peak_price": round(peak_price, 3 if etf else 2),
                "day_pct": round(day_pct, 2) if day_pct is not None else None,
                "market_value": mv,
                "cost_value": round(cost_val, 2),
                "unrealized_pnl": upnl,
                "unrealized_pnl_pct": upnl_pct,
                "drawdown_from_peak_pct": dd_peak_pct,
                "source_strategy": str(r["source_strategy"] or ""),
                "source_run_id": str(r["source_run_id"] or ""),
                "holding_days": _calc_holding_days(str(r["opened_at"] or ""), now),
                "opened_at": str(r["opened_at"] or ""),
                "updated_at": now_s if (q and _safe_float(q.get("price"), 0.0) > 0) else str(r["updated_at"] or ""),
                **mon_info,
            }
        )

    if updates:
        with db.transaction(immediate=True):
            db._conn.executemany(
                "UPDATE sim_positions SET last_price = ?, peak_price = ?, updated_at = ? WHERE code = ?",
                updates,
            )

    total_equity = round(cash + market_value, 2)
    for p in positions:
        p["position_weight_pct"] = round(p["market_value"] / total_equity * 100.0, 2) if total_equity > 0 else 0.0
    positions.sort(key=lambda x: -x["position_weight_pct"])

    del_agg = db._conn.execute(
        """
        SELECT
            COUNT(*) AS total_trades,
            SUM(CASE WHEN side = 'SELL' THEN 1 ELSE 0 END) AS sell_count,
            SUM(CASE WHEN side = 'SELL' AND realized_pnl > 0 THEN 1 ELSE 0 END) AS win_count,
            COALESCE(SUM(realized_pnl), 0.0) AS realized_pnl,
            COALESCE(SUM(total_fee), 0.0) AS total_fees
        FROM sim_deliveries
        """
    ).fetchone()
    total_trades = int(del_agg["total_trades"] or 0) if del_agg else 0
    sell_count = int(del_agg["sell_count"] or 0) if del_agg else 0
    win_count = int(del_agg["win_count"] or 0) if del_agg else 0
    realized_pnl = round(float(del_agg["realized_pnl"] or 0.0), 2) if del_agg else 0.0
    total_fees = round(float(del_agg["total_fees"] or 0.0), 2) if del_agg else 0.0
    action_count = int(db._conn.execute("SELECT COUNT(*) FROM sim_action_logs").fetchone()[0] or 0)
    watching_count = int(db._conn.execute("SELECT COUNT(*) FROM sim_watch_queue WHERE status = 'WATCHING'").fetchone()[0] or 0)
    raw_last_reset = db.read_state(LAST_RESET_KV_KEY)
    last_reset_at = str(raw_last_reset).strip() if raw_last_reset else ""
    if not last_reset_at:
        rst_row = db._conn.execute(
            "SELECT created_at FROM sim_action_logs WHERE action_type = 'ACCOUNT_RESET' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if rst_row:
            last_reset_at = str(rst_row["created_at"] or "")

    total_pnl = round(total_equity - initial_cash, 2)
    total_pnl_pct = round(total_pnl / initial_cash * 100.0, 2) if initial_cash > 0 else 0.0
    win_rate_pct = round(win_count / sell_count * 100.0, 1) if sell_count > 0 else 0.0
    pos_ratio_pct = round(market_value / total_equity * 100.0, 1) if total_equity > 0 else 0.0
    cash_weight_pct = round(cash / total_equity * 100.0, 1) if total_equity > 0 else 100.0

    return {
        "ok": True,
        "updated_at": now_s,
        "session": sess,
        "account": {
            "initial_cash": round(initial_cash, 2),
            "cash": round(cash, 2),
            "cash_weight_pct": cash_weight_pct,
            "market_value": round(market_value, 2),
            "total_equity": total_equity,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
            "unrealized_pnl": round(total_unrealized, 2),
            "realized_pnl": realized_pnl,
            "total_fees": total_fees,
            "position_ratio_pct": pos_ratio_pct,
            "position_count": len(positions),
            "watching_count": watching_count,
            "delivery_count": total_trades,
            "sell_trade_count": sell_count,
            "win_count": win_count,
            "win_rate_pct": win_rate_pct,
            "action_count": action_count,
            "last_reset_at": last_reset_at,
        },
        "positions": positions,
    }


def list_deliveries(db: Database, *, side: str = "", code: str = "", limit: int = 200) -> dict[str, Any]:
    ensure_tables(db)
    safe_lim = max(1, min(int(limit or 200), 1000))
    clauses: list[str] = []
    params: list[Any] = []
    s = str(side or "").strip().upper()
    if s in ("BUY", "SELL"):
        clauses.append("side = ?")
        params.append(s)
    c = normalize_code(str(code or "")) if str(code or "").strip() else ""
    if c:
        clauses.append("code = ?")
        params.append(c)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(safe_lim)
    rows = db._conn.execute(
        f"SELECT * FROM sim_deliveries {where_sql} ORDER BY id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    items = []
    for r in rows:
        keys = set(r.keys())
        items.append(
            {
                "id": int(r["id"]),
                "created_at": str(r["created_at"]),
                "trade_date": str(r["trade_date"]),
                "code": str(r["code"]),
                "name": str(r["name"]),
                "is_etf": bool(r["is_etf"]),
                "side": str(r["side"]),
                "shares": int(r["shares"]),
                "price": float(r["price"]),
                "amount": float(r["amount"]),
                "commission": float(r["commission"]),
                "stamp_duty": float(r["stamp_duty"]),
                "total_fee": float(r["total_fee"]),
                "net_amount": float(r["net_amount"]),
                "realized_pnl": float(r["realized_pnl"]),
                "realized_pnl_pct": float(r["realized_pnl_pct"]),
                "trigger_type": str(r["trigger_type"]),
                "source_strategy": str(r["source_strategy"] or "") if "source_strategy" in keys else "",
                "open_scenario": str(r["open_scenario"] or "") if "open_scenario" in keys else "",
                "position_tier": str(r["position_tier"] or "") if "position_tier" in keys else "",
                "entry_price": float(r["entry_price"] or 0.0) if "entry_price" in keys else 0.0,
                "peak_price": float(r["peak_price"] or 0.0) if "peak_price" in keys else 0.0,
                "peak_pnl_pct": float(r["peak_pnl_pct"] or 0.0) if "peak_pnl_pct" in keys else 0.0,
                "holding_days": int(r["holding_days"] or 0) if "holding_days" in keys else 0,
                "reason": str(r["reason"] or ""),
                "run_id": str(r["run_id"] or ""),
            }
        )
    return {"ok": True, "count": len(items), "items": items}


def export_deliveries_csv(db: Database) -> str:
    data = list_deliveries(db, limit=1000)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow([
        "交割单ID", "成交时间", "交易日期", "代码", "名称", "方向", "成交股数", "成交均价",
        "成交金额", "佣金", "印花税", "总费用", "净额", "已实现盈亏", "已实现盈亏%",
        "来源策略", "开盘场景", "仓位档位", "买入均价", "最高价", "最高浮盈%", "持仓天数",
        "触发类型", "备注", "关联批次",
    ])
    for it in data["items"]:
        writer.writerow([
            it["id"], it["created_at"], it["trade_date"], it["code"], it["name"],
            "买入" if it["side"] == "BUY" else "卖出", it["shares"], it["price"],
            it["amount"], it["commission"], it["stamp_duty"], it["total_fee"], it["net_amount"],
            it["realized_pnl"], it["realized_pnl_pct"],
            it["source_strategy"], it["open_scenario"], it["position_tier"],
            it["entry_price"], it["peak_price"], it["peak_pnl_pct"], it["holding_days"],
            it["trigger_type"], it["reason"], it["run_id"],
        ])
    return buf.getvalue()


def record_daily_snapshot(
    db: Database,
    dash: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """幂等写入当日模拟盘净值快照（供胜率、回撤与策略复盘追踪）。"""
    try:
        ensure_tables(db)
        d = dash if isinstance(dash, dict) and "account" in dash else get_dashboard(db, refresh_quotes=False, now=now)
        acc = d.get("account") or {}
        t_date = _today_str(now)
        now_s = _now_str(now)
        with db.transaction(immediate=True):
            db._conn.execute(
                """
                INSERT INTO sim_daily_snapshots(
                    trade_date, total_equity, cash, market_value, total_pnl, total_pnl_pct,
                    realized_pnl, unrealized_pnl, position_ratio_pct, position_count,
                    sell_trade_count, win_rate_pct, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    total_equity=excluded.total_equity,
                    cash=excluded.cash,
                    market_value=excluded.market_value,
                    total_pnl=excluded.total_pnl,
                    total_pnl_pct=excluded.total_pnl_pct,
                    realized_pnl=excluded.realized_pnl,
                    unrealized_pnl=excluded.unrealized_pnl,
                    position_ratio_pct=excluded.position_ratio_pct,
                    position_count=excluded.position_count,
                    sell_trade_count=excluded.sell_trade_count,
                    win_rate_pct=excluded.win_rate_pct,
                    updated_at=excluded.updated_at
                """,
                (
                    t_date,
                    _safe_float(acc.get("total_equity")),
                    _safe_float(acc.get("cash")),
                    _safe_float(acc.get("market_value")),
                    _safe_float(acc.get("total_pnl")),
                    _safe_float(acc.get("total_pnl_pct")),
                    _safe_float(acc.get("realized_pnl")),
                    _safe_float(acc.get("unrealized_pnl")),
                    _safe_float(acc.get("position_ratio_pct")),
                    int(_safe_float(acc.get("position_count"))),
                    int(_safe_float(acc.get("sell_trade_count"))),
                    _safe_float(acc.get("win_rate_pct")),
                    now_s,
                ),
            )
        return {"ok": True, "trade_date": t_date}
    except Exception:
        return {"ok": False}


def get_performance_review(db: Database) -> dict[str, Any]:
    """返回模拟盘绩效统计、多维度策略归因、调优诊断建议与本地 JSONL 日志清单。"""
    ensure_tables(db)
    dash = get_dashboard(db, refresh_quotes=False)
    acc = dash.get("account") or {}
    positions = dash.get("positions") or []
    deliveries = list_deliveries(db, limit=1000).get("items") or []

    buys = [d for d in deliveries if d["side"] == "BUY"]
    sells = [d for d in deliveries if d["side"] == "SELL"]
    closed_cnt = len(sells)
    wins = [s for s in sells if s["realized_pnl"] > 0]
    losses = [s for s in sells if s["realized_pnl"] <= 0]
    gross_profit = round(sum(s["realized_pnl"] for s in wins), 2)
    gross_loss = round(sum(abs(s["realized_pnl"]) for s in losses), 2)
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else None
    avg_win_pct = round(sum(s["realized_pnl_pct"] for s in wins) / len(wins), 2) if wins else 0.0
    avg_loss_pct = round(sum(s["realized_pnl_pct"] for s in losses) / len(losses), 2) if losses else 0.0
    payoff_ratio = round(avg_win_pct / abs(avg_loss_pct), 2) if avg_loss_pct < 0 else None
    avg_hold_days = round(sum(s["holding_days"] for s in sells) / closed_cnt, 1) if closed_cnt else 0.0
    avg_giveback = round(
        sum(max(0.0, s["peak_pnl_pct"] - s["realized_pnl_pct"]) for s in sells) / closed_cnt, 2
    ) if closed_cnt else 0.0

    # 每日净值快照与最大回撤
    snap_rows = db._conn.execute(
        "SELECT * FROM sim_daily_snapshots ORDER BY trade_date ASC"
    ).fetchall()
    daily_snaps = [
        {
            "trade_date": str(r["trade_date"]),
            "total_equity": float(r["total_equity"]),
            "cash": float(r["cash"]),
            "market_value": float(r["market_value"]),
            "total_pnl": float(r["total_pnl"]),
            "total_pnl_pct": float(r["total_pnl_pct"]),
            "realized_pnl": float(r["realized_pnl"]),
            "unrealized_pnl": float(r["unrealized_pnl"]),
            "position_ratio_pct": float(r["position_ratio_pct"]),
            "position_count": int(r["position_count"]),
            "sell_trade_count": int(r["sell_trade_count"]),
            "win_rate_pct": float(r["win_rate_pct"]),
            "updated_at": str(r["updated_at"]),
        }
        for r in snap_rows[-90:]
    ]
    peak_eq = _safe_float(acc.get("initial_cash"), 100000.0)
    max_dd_pct = 0.0
    for sn in daily_snaps:
        eq = sn["total_equity"]
        if eq > peak_eq:
            peak_eq = eq
        if peak_eq > 0:
            dd = (peak_eq - eq) / peak_eq * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
    max_dd_pct = round(max_dd_pct, 2)

    # 1. 按来源策略归因（已平仓 + 当前持仓）
    strat_map: dict[str, dict[str, Any]] = {}
    def _ensure_st(name: str) -> dict[str, Any]:
        k = name.strip() or "manual"
        if k not in strat_map:
            strat_map[k] = {
                "strategy": k, "closed_count": 0, "open_count": 0, "win_count": 0,
                "realized_pnl": 0.0, "unrealized_pnl": 0.0, "ret_sum": 0.0, "peak_sum": 0.0,
            }
        return strat_map[k]

    for s in sells:
        g = _ensure_st(s["source_strategy"])
        g["closed_count"] += 1
        if s["realized_pnl"] > 0:
            g["win_count"] += 1
        g["realized_pnl"] += s["realized_pnl"]
        g["ret_sum"] += s["realized_pnl_pct"]
        g["peak_sum"] += s["peak_pnl_pct"]

    for p in positions:
        g = _ensure_st(str(p.get("source_strategy") or ""))
        g["open_count"] += 1
        g["unrealized_pnl"] += _safe_float(p.get("unrealized_pnl"))

    by_strategy = []
    for g in strat_map.values():
        cc = g["closed_count"]
        by_strategy.append({
            "strategy": g["strategy"],
            "closed_count": cc,
            "open_count": g["open_count"],
            "win_count": g["win_count"],
            "win_rate_pct": round(g["win_count"] / cc * 100.0, 1) if cc else 0.0,
            "realized_pnl": round(g["realized_pnl"], 2),
            "unrealized_pnl": round(g["unrealized_pnl"], 2),
            "total_pnl": round(g["realized_pnl"] + g["unrealized_pnl"], 2),
            "avg_return_pct": round(g["ret_sum"] / cc, 2) if cc else 0.0,
            "avg_peak_pct": round(g["peak_sum"] / cc, 2) if cc else 0.0,
        })
    by_strategy.sort(key=lambda x: (-x["total_pnl"], -x["closed_count"], -x["open_count"]))

    # 2. 按买入触发方式
    buy_trig_map: dict[str, dict[str, Any]] = {}
    for b in buys:
        k = b["trigger_type"] or "MANUAL"
        g = buy_trig_map.setdefault(k, {"trigger_type": k, "buy_count": 0, "total_amount": 0.0})
        g["buy_count"] += 1
        g["total_amount"] += b["amount"]
    by_buy_trigger = [
        {**g, "total_amount": round(g["total_amount"], 2)}
        for g in sorted(buy_trig_map.values(), key=lambda x: -x["buy_count"])
    ]

    # 3. 按卖出退出方式
    exit_map: dict[str, dict[str, Any]] = {}
    for s in sells:
        k = s["trigger_type"] or "MANUAL"
        g = exit_map.setdefault(k, {"trigger_type": k, "count": 0, "win_count": 0, "realized_pnl": 0.0, "ret_sum": 0.0, "peak_sum": 0.0})
        g["count"] += 1
        if s["realized_pnl"] > 0:
            g["win_count"] += 1
        g["realized_pnl"] += s["realized_pnl"]
        g["ret_sum"] += s["realized_pnl_pct"]
        g["peak_sum"] += s["peak_pnl_pct"]
    by_exit_trigger = [
        {
            "trigger_type": g["trigger_type"],
            "count": g["count"],
            "win_count": g["win_count"],
            "win_rate_pct": round(g["win_count"] / g["count"] * 100.0, 1) if g["count"] else 0.0,
            "realized_pnl": round(g["realized_pnl"], 2),
            "avg_return_pct": round(g["ret_sum"] / g["count"], 2) if g["count"] else 0.0,
            "avg_peak_pct": round(g["peak_sum"] / g["count"], 2) if g["count"] else 0.0,
        }
        for g in sorted(exit_map.values(), key=lambda x: -x["count"])
    ]

    # 4. 按开盘场景
    scen_map: dict[str, dict[str, Any]] = {}
    for s in sells:
        k = s["open_scenario"] or "NORMAL"
        g = scen_map.setdefault(k, {"scenario": k, "closed_count": 0, "win_count": 0, "realized_pnl": 0.0, "ret_sum": 0.0})
        g["closed_count"] += 1
        if s["realized_pnl"] > 0:
            g["win_count"] += 1
        g["realized_pnl"] += s["realized_pnl"]
        g["ret_sum"] += s["realized_pnl_pct"]
    by_open_scenario = [
        {
            "scenario": g["scenario"],
            "closed_count": g["closed_count"],
            "win_rate_pct": round(g["win_count"] / g["closed_count"] * 100.0, 1) if g["closed_count"] else 0.0,
            "realized_pnl": round(g["realized_pnl"], 2),
            "avg_return_pct": round(g["ret_sum"] / g["closed_count"], 2) if g["closed_count"] else 0.0,
        }
        for g in sorted(scen_map.values(), key=lambda x: -x["closed_count"])
    ]

    # 5. 数据驱动调优诊断建议
    diagnostics: list[dict[str, str]] = []
    if closed_cnt < 5:
        diagnostics.append({
            "level": "info",
            "title": f"样本积累阶段（当前已平仓 {closed_cnt} 笔 / 持仓 {len(positions)} 只）",
            "detail": "系统已开启全链路 JSONL 审计日志与每日净值快照。建议持续积累 ≥10 笔完整平仓样本后再大幅调整参数，避免小样本过拟合。",
        })
    for st_row in by_strategy:
        if st_row["closed_count"] >= 3 and st_row["win_rate_pct"] < 40.0 and st_row["realized_pnl"] < 0:
            diagnostics.append({
                "level": "warn",
                "title": f"策略 {st_row['strategy']} 近期表现偏弱（胜率 {st_row['win_rate_pct']}%）",
                "detail": f"已平仓 {st_row['closed_count']} 笔、累计已实现盈亏 ¥{st_row['realized_pnl']:+,.2f}，建议复盘该策略触发的市场环境，考虑下调权重或增加过滤条件。",
            })
    if closed_cnt >= 3 and avg_giveback >= 4.0:
        diagnostics.append({
            "level": "warn",
            "title": f"最高浮盈回吐偏大（均值 {avg_giveback:.2f}%）",
            "detail": "持仓曾冲出可观浮盈但回吐较多，建议适当收紧「移动止盈/回撤保护线」（trailing_stop_pct）。",
        })
    sl_row = next((x for x in by_exit_trigger if x["trigger_type"] == "AUTO_STOP_LOSS"), None)
    if sl_row and closed_cnt >= 3 and (sl_row["count"] / closed_cnt) > 0.5:
        diagnostics.append({
            "level": "warn",
            "title": f"止损退出占比偏高（{sl_row['count']}/{closed_cnt} 笔）",
            "detail": "超过半数平仓触发固定止损，建议检查入场时机、适当提高共振策略数要求或收紧高开追涨阈值。",
        })
    if closed_cnt >= 5 and _safe_float(acc.get("win_rate_pct")) >= 55.0 and (payoff_ratio or 0.0) >= 1.5:
        diagnostics.append({
            "level": "tip",
            "title": "正期望表现稳健",
            "detail": f"胜率 {acc.get('win_rate_pct')}% 且盈亏比 {payoff_ratio}，建议维持当前仓位与风控纪律并继续观察不同行情周期稳定性。",
        })

    # 6. 日内自动做 T 归因汇总
    dt_rows = db._conn.execute("SELECT * FROM sim_day_t_sessions ORDER BY id DESC LIMIT 100").fetchall()
    dt_sessions = [
        {
            "id": int(r["id"]),
            "trade_date": str(r["trade_date"]),
            "code": str(r["code"]),
            "name": str(r["name"]),
            "is_etf": bool(r["is_etf"]),
            "mode": str(r["mode"]),
            "shares": int(r["shares"]),
            "open_time": str(r["open_time"]),
            "open_price": float(r["open_price"]),
            "open_fee": float(r["open_fee"] or 0.0),
            "open_reason": str(r["open_reason"] or ""),
            "close_time": str(r["close_time"] or ""),
            "close_price": float(r["close_price"] or 0.0),
            "close_fee": float(r["close_fee"] or 0.0),
            "close_reason": str(r["close_reason"] or ""),
            "gross_pnl": float(r["gross_pnl"] or 0.0),
            "net_pnl": float(r["net_pnl"] or 0.0),
            "net_pnl_pct": float(r["net_pnl_pct"] or 0.0),
            "status": str(r["status"]),
            "run_id": str(r["run_id"] or ""),
        }
        for r in dt_rows
    ]
    dt_done = [x for x in dt_sessions if x["status"] in ("COMPLETED", "EOD_CLOSED")]
    dt_wins = [x for x in dt_done if x["net_pnl"] > 0]
    day_t_summary = {
        "total_rounds": len(dt_sessions),
        "open_rounds": sum(1 for x in dt_sessions if x["status"] == "OPEN"),
        "completed_rounds": len(dt_done),
        "abandoned_rounds": sum(1 for x in dt_sessions if x["status"] == "ABANDONED"),
        "win_rounds": len(dt_wins),
        "win_rate_pct": round(len(dt_wins) / len(dt_done) * 100.0, 1) if dt_done else 0.0,
        "total_net_pnl": round(sum(x["net_pnl"] for x in dt_done), 2),
        "avg_net_pct": round(sum(x["net_pnl_pct"] for x in dt_done) / len(dt_done), 2) if dt_done else 0.0,
        "recent_sessions": dt_sessions[:30],
    }

    # 7. 本地 JSONL 审计日志文件清单
    log_dir = _resolve_log_dir(db)
    log_files = []
    for p in sorted(log_dir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        st_info = p.stat()
        log_files.append({
            "name": p.name,
            "size_kb": round(st_info.st_size / 1024.0, 2),
            "updated_at": datetime.fromtimestamp(st_info.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "path": str(p),
        })

    return {
        "ok": True,
        "generated_at": _now_str(),
        "overview": {
            "initial_cash": acc.get("initial_cash", 100000.0),
            "total_equity": acc.get("total_equity", 100000.0),
            "total_pnl": acc.get("total_pnl", 0.0),
            "total_pnl_pct": acc.get("total_pnl_pct", 0.0),
            "realized_pnl": acc.get("realized_pnl", 0.0),
            "unrealized_pnl": acc.get("unrealized_pnl", 0.0),
            "total_fees": acc.get("total_fees", 0.0),
            "buy_count": len(buys),
            "closed_count": closed_cnt,
            "open_positions_count": len(positions),
            "win_count": len(wins),
            "loss_count": len(losses),
            "win_rate_pct": acc.get("win_rate_pct", 0.0),
            "profit_factor": profit_factor,
            "avg_win_pct": avg_win_pct,
            "avg_loss_pct": avg_loss_pct,
            "payoff_ratio": payoff_ratio,
            "avg_holding_days": avg_hold_days,
            "avg_giveback_pct": avg_giveback,
            "max_drawdown_pct": max_dd_pct,
        },
        "by_strategy": by_strategy,
        "by_buy_trigger": by_buy_trigger,
        "by_exit_trigger": by_exit_trigger,
        "by_open_scenario": by_open_scenario,
        "day_t": day_t_summary,
        "daily_snapshots": daily_snaps,
        "diagnostics": diagnostics,
        "log_files": log_files,
    }


def export_review_markdown(db: Database) -> str:
    rep = get_performance_review(db)
    ov = rep["overview"]
    lines = [
        f"# Stock Pilot 模拟盘策略绩效与复盘报告",
        f"> 生成时间：{rep['generated_at']}",
        "",
        "## 一、账户与核心指标",
        "| 指标 | 数值 | 指标 | 数值 |",
        "| --- | ---: | --- | ---: |",
        f"| 总资产 | ¥{ov['total_equity']:,.2f} | 累计盈亏 | ¥{ov['total_pnl']:+,.2f} ({ov['total_pnl_pct']:+.2f}%) |",
        f"| 已实现盈亏 | ¥{ov['realized_pnl']:+,.2f} | 浮动盈亏 | ¥{ov['unrealized_pnl']:+,.2f} |",
        f"| 平仓笔数 / 胜率 | {ov['closed_count']} 笔 / {ov['win_rate_pct']}% | 盈亏比 / 利润因子 | {ov['payoff_ratio'] if ov['payoff_ratio'] is not None else '--'} / {ov['profit_factor'] if ov['profit_factor'] is not None else '--'} |",
        f"| 均盈利 / 均亏损 | {ov['avg_win_pct']:+.2f}% / {ov['avg_loss_pct']:+.2f}% | 最大回撤 | {ov['max_drawdown_pct']:.2f}% |",
        f"| 均持仓天数 | {ov['avg_holding_days']} 天 | 均浮盈回吐 | {ov['avg_giveback_pct']:.2f}% |",
        "",
        "## 二、调优诊断建议",
    ]
    for d in rep["diagnostics"]:
        lines.append(f"- **[{d['level'].upper()}] {d['title']}**：{d['detail']}")
    lines.extend([
        "",
        "## 三、按来源策略归因",
        "| 来源策略 | 已平/持仓 | 胜率 | 已实现盈亏 | 浮动盈亏 | 合计盈亏 | 均收益率 | 均最高浮盈 |",
        "| --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for r in rep["by_strategy"]:
        lines.append(
            f"| {r['strategy']} | {r['closed_count']}/{r['open_count']} | {r['win_rate_pct']}% | "
            f"¥{r['realized_pnl']:+,.2f} | ¥{r['unrealized_pnl']:+,.2f} | ¥{r['total_pnl']:+,.2f} | "
            f"{r['avg_return_pct']:+.2f}% | {r['avg_peak_pct']:+.2f}% |"
        )
    if rep["daily_snapshots"]:
        lines.extend([
            "",
            "## 四、每日净值快照",
            "| 交易日 | 总资产 | 累计盈亏 | 仓位占比 | 持仓数 | 胜率 |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for sn in rep["daily_snapshots"][-30:]:
            lines.append(
                f"| {sn['trade_date']} | ¥{sn['total_equity']:,.2f} | ¥{sn['total_pnl']:+,.2f} ({sn['total_pnl_pct']:+.2f}%) | "
                f"{sn['position_ratio_pct']:.1f}% | {sn['position_count']} | {sn['win_rate_pct']:.1f}% |"
            )
    lines.extend([
        "",
        "## 五、日内自动做 T 统计",
    ])
    dt_s = rep.get("day_t") or {}
    lines.append(
        f"- 累计轮次：{dt_s.get('total_rounds', 0)}（进行中 {dt_s.get('open_rounds', 0)} / 已完成 {dt_s.get('completed_rounds', 0)} / 放弃接回 {dt_s.get('abandoned_rounds', 0)}）"
        f" · 做 T 胜率：{dt_s.get('win_rate_pct', 0.0)}% · 净做 T 收益：¥{_safe_float(dt_s.get('total_net_pnl')):+,.2f}"
    )
    lines.extend([
        "",
        "---",
        "*免责声明：本报告与模拟盘记录仅供量化策略研究与复盘优化，不构成任何投资建议。*",
    ])
    return "\n".join(lines) + "\n"


def list_action_logs(db: Database, *, action_type: str = "", limit: int = 200) -> dict[str, Any]:
    ensure_tables(db)
    safe_lim = max(1, min(int(limit or 200), 1000))
    at = str(action_type or "").strip().upper()
    if at:
        rows = db._conn.execute(
            "SELECT * FROM sim_action_logs WHERE action_type = ? ORDER BY id DESC LIMIT ?",
            (at, safe_lim),
        ).fetchall()
    else:
        rows = db._conn.execute(
            "SELECT * FROM sim_action_logs ORDER BY id DESC LIMIT ?",
            (safe_lim,),
        ).fetchall()
    items = []
    for r in rows:
        try:
            detail = json.loads(str(r["detail_json"] or "{}"))
        except Exception:
            detail = {}
        items.append(
            {
                "id": int(r["id"]),
                "created_at": str(r["created_at"]),
                "action_type": str(r["action_type"]),
                "code": str(r["code"] or ""),
                "name": str(r["name"] or ""),
                "status": str(r["status"]),
                "summary": str(r["summary"]),
                "detail": detail,
                "run_id": str(r["run_id"] or ""),
            }
        )
    return {"ok": True, "count": len(items), "items": items}


# ==================== 双轨盘中实时监控（已买止盈止损 + 待买信号触发） ====================

def _evaluate_realtime_buy_signal(
    db: Database,
    item: dict[str, Any],
    live_price: float,
    live_pct: float | None,
    cfg: dict[str, Any],
) -> tuple[bool, str]:
    """评估待买监控池标的当前是否触发盘中实时买入信号。"""
    if live_price <= 0:
        return False, "等待有效实时行情价格"

    flt = (cfg or {}).get("special_filters") or {}
    max_daily = _safe_float(flt.get("max_daily_pct"), 6.0)
    if flt.get("no_chase_high_enabled", False) and live_pct is not None and live_pct > max_daily:
        return False, f"实时涨幅 {live_pct:+.2f}% 超过不追高阈值 {max_daily:.1f}%，暂不买入"

    code = str(item["code"])
    ref_entry = _safe_float(item.get("ref_entry"), 0.0)
    src_strat = str(item.get("source_strategy") or "")

    # 1. 分时均价线 VWAP（失败安全）
    vwap = 0.0
    try:
        intra = market.fetch_intraday(db, code, force_refresh=False)
        pts = (intra or {}).get("points") or []
        if pts:
            vwap = _safe_float(pts[-1].get("avg_price"), 0.0)
    except Exception:
        vwap = 0.0

    # 2. 15 分钟 K 线策略信号（失败安全）
    try:
        kd15 = market.fetch_klines(db, code, period="15m", limit=60)
        bars15 = (kd15 or {}).get("bars") or []
        if len(bars15) >= 25:
            from . import strategy_library
            ev = None
            if src_strat and src_strat in strategy_library.STRATEGY_MAP:
                ev = strategy_library.evaluate_strategy(bars15, src_strat)
            elif src_strat and src_strat in strategy_library.PRESET_COMPOSITE_MAP:
                ev = strategy_library.evaluate_composite(bars15, strategy_library.PRESET_COMPOSITE_MAP[src_strat])
            else:
                ev = strategy_library.evaluate_strategy(bars15, "ma_cross")
            acts = (ev or {}).get("actions") or []
            if acts:
                if int(acts[-1]) == -1:
                    return False, "盘中 15 分钟出现卖出信号，暂缓买入"
                if any(int(x) == 1 for x in acts[-2:]):
                    return True, f"盘中 15 分钟策略({src_strat or 'ma_cross'})触发买入信号 @ ¥{live_price}"
    except Exception:
        pass

    # 3. 参考入场位 + 分时支撑确认
    if ref_entry > 0 and (ref_entry * 0.985 <= live_price <= ref_entry * 1.02):
        if vwap <= 0 or live_price >= vwap * 0.998:
            return True, f"现价 ¥{live_price} 触及参考入场位 ¥{ref_entry} 且站稳分时均价线"

    # 4. 站上分时均价线 + 温和走强
    upper_cap = max_daily if flt.get("no_chase_high_enabled", False) else 9.0
    if vwap > 0 and live_price >= vwap and live_pct is not None and 0.3 <= live_pct <= upper_cap:
        return True, f"现价 ¥{live_price} 站上分时均价线 ¥{vwap:.2f}（{live_pct:+.2f}%），盘中走强"

    pct_txt = f"{live_pct:+.2f}%" if live_pct is not None else "--"
    vwap_txt = f" · 均价 ¥{vwap:.2f}" if vwap > 0 else ""
    return False, f"实时监控中：现价 ¥{live_price}（{pct_txt}{vwap_txt}），暂未触发买入信号"


def check_positions_for_auto_sell(
    db: Database,
    exit_rules: dict[str, Any],
    *,
    enforce_t1: bool = True,
    run_id: str = "",
    refresh_quotes: bool = True,
    require_market_open: bool = False,
    now: datetime | None = None,
    check_strategy_sell: bool = True,
    open_rules: dict[str, Any] | None = None,
    live_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据止损、止盈、移动回撤与来源策略卖出信号自动执行模拟盘卖出（含涨停锁仓保护与跌停封死防虚假成交）。"""
    ensure_tables(db)
    sess = get_market_session_state(now)
    if require_market_open and not sess["in_trading_session"]:
        return {
            "ok": True,
            "deferred": True,
            "checked": 0,
            "sold_count": 0,
            "sold": [],
            "skipped": [],
            "reason": f"当前为{sess['phase_label']}，休市期间不执行自动卖出",
            "checked_at": _now_str(now),
        }

    op = {**DEFAULT_OPEN_RULES, **(open_rules or {})}
    dash = get_dashboard(db, refresh_quotes=refresh_quotes, exit_rules=exit_rules, open_rules=op, now=now)
    positions = dash.get("positions") or []
    rules = exit_rules or {}
    st_on = bool(rules.get("strategy_sell_enabled", True)) and check_strategy_sell

    sold: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for p in positions:
        code = p["code"]
        name = p["name"]
        etf_flag = bool(p.get("is_etf"))
        pnl_pct = float(p["unrealized_pnl_pct"])
        dd_peak = float(p["drawdown_from_peak_pct"])
        peak_pnl_pct = ((p["peak_price"] - p["avg_cost"]) / p["avg_cost"] * 100.0) if p["avg_cost"] > 0 else 0.0
        trigger_type = ""
        reason = ""

        sl_line = p.get("stop_loss_line_pct")
        tp_line = p.get("take_profit_line_pct")
        ts_line = p.get("trailing_stop_line_pct")
        be_active = bool(p.get("breakeven_active"))
        r_prof = str(p.get("risk_profile") or "全局固定")

        q = (live_map or {}).get(code) or {}
        day_pct = _safe_float(q.get("pct"), None) if q.get("pct") is not None else p.get("day_pct")
        limit_pct = get_price_limit_pct(code, name, etf_flag)
        limit_up_th = round(limit_pct - 0.15, 2)
        limit_down_th = -limit_up_th

        if sl_line is not None and pnl_pct <= float(sl_line):
            if be_active:
                trigger_type = "AUTO_BREAKEVEN_STOP"
                reason = f"触发浮盈保本保护({r_prof})：曾最高浮盈 +{peak_pnl_pct:.2f}%，当前回落至 {pnl_pct:+.2f}% ≤ +{float(sl_line):.1f}%"
            else:
                trigger_type = "AUTO_STOP_LOSS"
                reason = f"触发止损({r_prof})：当前浮亏 {pnl_pct:.2f}% ≤ {float(sl_line):.1f}%"
        elif tp_line is not None and pnl_pct >= float(tp_line):
            trigger_type = "AUTO_TAKE_PROFIT"
            reason = f"触发止盈({r_prof})：当前浮盈 {pnl_pct:+.2f}% ≥ +{float(tp_line):.1f}%"
        elif ts_line is not None and p["last_price"] > 0 and p["peak_price"] > p["avg_cost"] and dd_peak >= float(ts_line):
            trigger_type = "AUTO_TRAILING_STOP"
            reason = f"触发移动止盈/回撤({r_prof})：自高点 ¥{p['peak_price']} 回撤 {dd_peak:.2f}% ≥ {float(ts_line):.1f}%"
        elif st_on and p.get("source_strategy"):
            strat_id = str(p["source_strategy"])
            if not strat_id.startswith("ai_"):
                try:
                    from . import strategy_library
                    kd = market.fetch_klines(db, code, period="1d", limit=120)
                    bars = kd.get("bars") or []
                    if len(bars) >= 35:
                        if strat_id in strategy_library.STRATEGY_MAP:
                            ev = strategy_library.evaluate_strategy(bars, strat_id)
                        elif strat_id in strategy_library.PRESET_COMPOSITE_MAP:
                            ev = strategy_library.evaluate_composite(bars, strategy_library.PRESET_COMPOSITE_MAP[strat_id])
                        else:
                            ev = None
                        if ev and ev.get("actions") and int(ev["actions"][-1]) == -1:
                            trigger_type = "AUTO_STRATEGY_SELL"
                            reason = f"来源策略 {strat_id} 最新 K 线触发卖出信号"
                except Exception:
                    pass

        if not trigger_type:
            continue

        # 涨停封死锁仓保护（防卖飞）
        if trigger_type in ("AUTO_TAKE_PROFIT", "AUTO_TRAILING_STOP", "AUTO_STRATEGY_SELL") and bool(op.get("limit_up_hold_lock", True)):
            if day_pct is not None and day_pct >= limit_up_th:
                msg = f"{name}({code}) {reason}，但涨停封死(+{int(limit_pct)}cm)锁仓保护，暂不卖飞，待开板回落再执行止盈"
                skipped.append({"code": code, "name": name, "reason": msg})
                alert_key = (id(db), code, "LIMIT_UP_LOCK")
                now_mono = time.monotonic()
                if now_mono - _ALERT_DEDUP.get(alert_key, 0.0) >= 300.0:
                    _ALERT_DEDUP[alert_key] = now_mono
                    log_action(db, "WATCH_ALERT", code, name, "skipped", msg, run_id=run_id)
                continue

        # 跌停封死无买盘禁止虚假卖出（盯开板/撬板后第一时间退出）
        if bool(op.get("limit_down_sell_block", True)) and day_pct is not None and day_pct <= limit_down_th:
            msg = f"{name}({code}) {reason}，但跌停封死(-{int(limit_pct)}cm)无买盘无法成交，持续盯开板/撬板后第一时间卖出"
            skipped.append({"code": code, "name": name, "reason": msg})
            alert_key = (id(db), code, "LIMIT_DOWN_BLOCK_SELL")
            now_mono = time.monotonic()
            if now_mono - _ALERT_DEDUP.get(alert_key, 0.0) >= 300.0:
                _ALERT_DEDUP[alert_key] = now_mono
                log_action(db, "WATCH_ALERT", code, name, "skipped", msg, run_id=run_id)
            continue

        sellable = int(p["sellable_shares"]) if enforce_t1 else int(p["shares"])
        if sellable <= 0:
            skipped.append({"code": code, "name": name, "reason": f"{reason}（但受 T+1 锁定，次日可卖）"})
            alert_key = (id(db), code, trigger_type)
            now_mono = time.monotonic()
            if now_mono - _ALERT_DEDUP.get(alert_key, 0.0) >= 300.0:
                _ALERT_DEDUP[alert_key] = now_mono
                log_action(db, "WATCH_ALERT", code, name, "skipped", f"{name}({code}) {reason}，当日买入受 T+1 锁定，次日开盘优先处理", run_id=run_id)
            continue

        res = execute_sell(
            db, code, shares=sellable, price=p["last_price"],
            trigger_type=trigger_type, reason=reason, run_id=run_id,
            enforce_t1=enforce_t1, require_market_open=require_market_open, now=now,
        )
        if res.get("ok"):
            sold.append(res)
        else:
            skipped.append({"code": code, "name": name, "reason": res.get("error", "卖出失败")})

    if not sold and positions and not skipped and check_strategy_sell:
        log_action(db, "EXIT_CHECK", status="ok", summary=f"持仓风控检查完成：{len(positions)} 只持仓未触发自动卖出", detail={"checked": len(positions)}, run_id=run_id)

    return {
        "ok": True,
        "checked": len(positions),
        "sold_count": len(sold),
        "sold": sold,
        "skipped": skipped,
        "checked_at": _now_str(now),
    }


def _persist_watch_state(db: Database, state: dict[str, Any]) -> None:
    try:
        with db.transaction(immediate=True):
            db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (WATCH_STATE_KV_KEY, json.dumps(state, ensure_ascii=False)),
            )
    except Exception:
        pass


def run_day_t_tick(
    db: Database,
    day_t_rules: dict[str, Any] | None = None,
    *,
    live_map: dict[str, dict[str, Any]] | None = None,
    refresh_quotes: bool = True,
    enforce_t1: bool = True,
    require_market_open: bool = True,
    run_id: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """模拟盘底仓日内自动做 T（正 T 先买后卖 / 反 T 先卖后买，严格遵守 A 股 T+1 与涨跌停限制）。"""
    ensure_tables(db)
    r = {**DEFAULT_DAY_T_RULES, **(day_t_rules or {})}
    if not bool(r.get("enabled", True)):
        return {"ok": True, "buys": [], "sells": [], "closed": 0, "opened": 0}
    sess = get_market_session_state(now)
    if require_market_open and not sess["in_trading_session"]:
        return {"ok": True, "buys": [], "sells": [], "closed": 0, "opened": 0}
    lmap = live_map or {}
    if refresh_quotes and not lmap:
        return {"ok": True, "buys": [], "sells": [], "closed": 0, "opened": 0}

    t_now = now or cal.now_cn()
    today_s = _today_str(t_now)
    now_s = _now_str(t_now)
    cur_hm = t_now.strftime("%H:%M")
    deadline_hm = str(r.get("close_deadline_hm") or "14:45")
    allow_pos = bool(r.get("allow_positive_t", True))
    allow_rev = bool(r.get("allow_reverse_t", True))
    t_ratio = max(10.0, min(50.0, _safe_float(r.get("t_ratio_pct"), 40.0)))
    min_sellable = max(200, (int(_safe_float(r.get("min_sellable_shares"), 200)) // 100) * 100)
    max_rounds = max(1, min(3, int(_safe_float(r.get("max_rounds_per_day"), 1))))
    pos_dip = max(0.5, _safe_float(r.get("positive_dip_pct"), 2.0))
    pos_prof = max(0.5, _safe_float(r.get("positive_profit_pct"), 1.5))
    rev_surge = max(0.5, _safe_float(r.get("reverse_surge_pct"), 2.5))
    rev_pull = max(0.5, _safe_float(r.get("reverse_pullback_pct"), 1.5))
    rev_eod = bool(r.get("reverse_eod_buyback", False))

    buys: list[dict[str, Any]] = []
    sells: list[dict[str, Any]] = []
    closed_cnt = 0
    opened_cnt = 0

    def _is_limit_sealed(c: str, nm: str, etf: bool, q: dict[str, Any]) -> bool:
        pct_v = _safe_float(q.get("pct"), None) if q.get("pct") is not None else None
        if pct_v is None:
            return False
        lim = get_price_limit_pct(c, nm, etf)
        th = round(lim - 0.15, 2)
        return pct_v >= th or pct_v <= -th

    # Phase 1: 管理今日已开启但尚未收口的做 T 腿
    open_rows = db._conn.execute(
        "SELECT * FROM sim_day_t_sessions WHERE trade_date = ? AND status = 'OPEN' ORDER BY id ASC",
        (today_s,),
    ).fetchall()
    open_codes: set[str] = set()
    for sr in open_rows:
        code = str(sr["code"])
        open_codes.add(code)
        name = str(sr["name"])
        etf = bool(sr["is_etf"])
        mode = str(sr["mode"])
        sh = int(sr["shares"])
        open_p = float(sr["open_price"])
        open_fee = float(sr["open_fee"] or 0.0)
        q = lmap.get(code) or {}
        live_p = _safe_float(q.get("price"), 0.0)
        if refresh_quotes and live_p <= 0:
            continue
        if live_p <= 0 or _is_limit_sealed(code, name, etf, q):
            continue

        if mode == "POSITIVE_T":
            gain_pct = (live_p - open_p) / open_p * 100.0 if open_p > 0 else 0.0
            is_tp = gain_pct >= pos_prof
            is_eod = cur_hm >= deadline_hm
            if not (is_tp or is_eod):
                continue
            reason = (
                f"正T止盈收口：较买入价 ¥{open_p} 上涨 +{gain_pct:.2f}% ≥ +{pos_prof:.1f}%"
                if is_tp
                else f"正T尾盘({deadline_hm})自动收口还原底仓（收益 {gain_pct:+.2f}%）"
            )
            res = execute_sell(
                db, code, shares=sh, price=live_p,
                trigger_type="AUTO_DAY_T_SELL", reason=reason, run_id=run_id or str(sr["run_id"] or ""),
                enforce_t1=enforce_t1, require_market_open=require_market_open, now=t_now,
            )
            if res.get("ok"):
                close_fee = _safe_float((res.get("fees") or {}).get("total_fee"))
                gross = round((live_p - open_p) * sh, 2)
                net = round(gross - open_fee - close_fee, 2)
                net_pct = round(net / max(1.0, open_p * sh) * 100.0, 2)
                st_done = "COMPLETED" if is_tp else "EOD_CLOSED"
                with db.transaction(immediate=True):
                    db._conn.execute(
                        """
                        UPDATE sim_day_t_sessions
                        SET close_time=?, close_price=?, close_fee=?, close_reason=?,
                            gross_pnl=?, net_pnl=?, net_pnl_pct=?, status=?, updated_at=?
                        WHERE id=?
                        """,
                        (now_s, live_p, close_fee, reason, gross, net, net_pct, st_done, now_s, int(sr["id"])),
                    )
                append_audit_log(db, "paper_sim", "DAY_T_COMPLETED", {"id": int(sr["id"]), "code": code, "name": name, "mode": mode, "shares": sh, "open_price": open_p, "close_price": live_p, "gross_pnl": gross, "net_pnl": net, "net_pnl_pct": net_pct, "status": st_done}, now=t_now)
                sells.append(res)
                closed_cnt += 1
                open_codes.discard(code)
        elif mode == "REVERSE_T":
            drop_pct = (open_p - live_p) / open_p * 100.0 if open_p > 0 else 0.0
            is_pb = drop_pct >= rev_pull
            is_eod = cur_hm >= deadline_hm
            if not (is_pb or is_eod):
                continue
            if is_pb or rev_eod:
                reason = (
                    f"反T回落接回：较高抛价 ¥{open_p} 回落 -{drop_pct:.2f}% ≥ {rev_pull:.1f}%"
                    if is_pb
                    else f"反T尾盘({deadline_hm})自动接回还原底仓（差价 {drop_pct:+.2f}%）"
                )
                res = execute_buy(
                    db, code, sh, price=live_p, name=name, is_etf=etf,
                    trigger_type="AUTO_DAY_T_BUY", reason=reason,
                    open_scenario="DAY_T_REVERSE_CLOSE", position_tier="日内反T",
                    run_id=run_id or str(sr["run_id"] or ""),
                    require_market_open=require_market_open, now=t_now,
                )
                if res.get("ok"):
                    close_fee = _safe_float((res.get("fees") or {}).get("total_fee"))
                    gross = round((open_p - live_p) * sh, 2)
                    net = round(gross - open_fee - close_fee, 2)
                    net_pct = round(net / max(1.0, open_p * sh) * 100.0, 2)
                    st_done = "COMPLETED" if is_pb else "EOD_CLOSED"
                    with db.transaction(immediate=True):
                        db._conn.execute(
                            """
                            UPDATE sim_day_t_sessions
                            SET close_time=?, close_price=?, close_fee=?, close_reason=?,
                                gross_pnl=?, net_pnl=?, net_pnl_pct=?, status=?, updated_at=?
                            WHERE id=?
                            """,
                            (now_s, live_p, close_fee, reason, gross, net, net_pct, st_done, now_s, int(sr["id"])),
                        )
                    append_audit_log(db, "paper_sim", "DAY_T_COMPLETED", {"id": int(sr["id"]), "code": code, "name": name, "mode": mode, "shares": sh, "open_price": open_p, "close_price": live_p, "gross_pnl": gross, "net_pnl": net, "net_pnl_pct": net_pct, "status": st_done}, now=t_now)
                    buys.append(res)
                    closed_cnt += 1
                    open_codes.discard(code)
            else:
                reason = f"尾盘({deadline_hm})未回落至接回位，放弃追高接回，已高抛底仓落袋为安"
                with db.transaction(immediate=True):
                    db._conn.execute(
                        "UPDATE sim_day_t_sessions SET close_time=?, close_reason=?, status='ABANDONED', updated_at=? WHERE id=?",
                        (now_s, reason, now_s, int(sr["id"])),
                    )
                log_action(db, "WATCH_ALERT", code, name, "skipped", f"{name}({code}) {reason}", run_id=run_id)
                closed_cnt += 1
                open_codes.discard(code)

    # Phase 2: 在截止时间前为符合 T+1 条件的底仓开立新做 T 腿
    if cur_hm >= deadline_hm or not (allow_pos or allow_rev):
        return {"ok": True, "buys": buys, "sells": sells, "closed": closed_cnt, "opened": opened_cnt}

    dash = get_dashboard(db, refresh_quotes=False, now=t_now)
    avail_cash = _safe_float((dash.get("account") or {}).get("cash"), 0.0)
    cnt_rows = db._conn.execute(
        "SELECT code, COUNT(*) AS cnt FROM sim_day_t_sessions WHERE trade_date = ? GROUP BY code",
        (today_s,),
    ).fetchall()
    rounds_today = {str(x["code"]): int(x["cnt"] or 0) for x in cnt_rows}

    for p in (dash.get("positions") or []):
        code = str(p["code"])
        name = str(p["name"])
        etf = bool(p["is_etf"])
        sellable = int(p.get("sellable_shares") or 0)
        if code in open_codes or rounds_today.get(code, 0) >= max_rounds or sellable < min_sellable:
            continue
        q = lmap.get(code) or {}
        live_p = _safe_float(q.get("price"), 0.0)
        if (refresh_quotes and live_p <= 0) or live_p <= 0 or _is_limit_sealed(code, name, etf, q):
            continue

        raw_t_sh = max(100, (int(sellable * t_ratio / 100.0) // 100) * 100)
        t_shares = min(raw_t_sh, sellable - 100) if sellable >= 200 else raw_t_sh
        if t_shares < 100:
            continue

        vwap = 0.0
        try:
            intra = market.fetch_intraday(db, code, force_refresh=False)
            pts = (intra or {}).get("points") or []
            if pts:
                vwap = _safe_float(pts[-1].get("avg_price"), 0.0)
        except Exception:
            vwap = 0.0
        if vwap <= 0:
            continue

        dev_pct = (live_p - vwap) / vwap * 100.0
        live_pct = _safe_float(q.get("pct"), None) if q.get("pct") is not None else None
        low_pct = _safe_float(q.get("low_pct"), None) if q.get("low_pct") is not None else None
        high_pct = _safe_float(q.get("high_pct"), None) if q.get("high_pct") is not None else None

        # 正 T：低于分时均价线急跌企稳先买后卖
        if allow_pos and dev_pct <= -pos_dip and avail_cash >= t_shares * live_p * 1.002:
            stabilized = (low_pct is None or live_pct is None or live_pct >= low_pct + 0.3)
            if stabilized:
                o_reason = f"正T低吸：现价 ¥{live_p} 低于分时均价 ¥{vwap:.2f} 达 {dev_pct:.2f}%（≤-{pos_dip:.1f}%）且企稳"
                b_res = execute_buy(
                    db, code, t_shares, price=live_p, name=name, is_etf=etf,
                    trigger_type="AUTO_DAY_T_BUY", reason=o_reason,
                    source_strategy=str(p.get("source_strategy") or ""),
                    open_scenario="DAY_T_POSITIVE", position_tier="日内正T",
                    run_id=run_id or str(p.get("source_run_id") or ""),
                    require_market_open=require_market_open, now=t_now,
                )
                if b_res.get("ok"):
                    avail_cash = _safe_float(b_res.get("cash_after"), avail_cash)
                    fee = _safe_float((b_res.get("fees") or {}).get("total_fee"))
                    with db.transaction(immediate=True):
                        db._conn.execute(
                            """
                            INSERT INTO sim_day_t_sessions(
                                trade_date, code, name, is_etf, mode, shares,
                                open_time, open_price, open_fee, open_reason, status, run_id, updated_at
                            ) VALUES (?, ?, ?, ?, 'POSITIVE_T', ?, ?, ?, ?, ?, 'OPEN', ?, ?)
                            """,
                            (today_s, code, name, 1 if etf else 0, int(b_res["shares"]), now_s, float(b_res["price"]), fee, o_reason, run_id or str(p.get("source_run_id") or ""), now_s),
                        )
                    open_codes.add(code)
                    rounds_today[code] = rounds_today.get(code, 0) + 1
                    buys.append(b_res)
                    opened_cnt += 1
                    continue

        # 反 T：高于分时均价线急拉回落先卖后买
        if allow_rev and dev_pct >= rev_surge:
            pulled_back = (high_pct is None or live_pct is None or (high_pct - live_pct) >= 0.3)
            if pulled_back:
                o_reason = f"反T高抛：现价 ¥{live_p} 高于分时均价 ¥{vwap:.2f} 达 +{dev_pct:.2f}%（≥+{rev_surge:.1f}%）且冲高回落"
                s_res = execute_sell(
                    db, code, shares=t_shares, price=live_p,
                    trigger_type="AUTO_DAY_T_SELL", reason=o_reason,
                    run_id=run_id or str(p.get("source_run_id") or ""),
                    enforce_t1=enforce_t1, require_market_open=require_market_open, now=t_now,
                )
                if s_res.get("ok"):
                    fee = _safe_float((s_res.get("fees") or {}).get("total_fee"))
                    with db.transaction(immediate=True):
                        db._conn.execute(
                            """
                            INSERT INTO sim_day_t_sessions(
                                trade_date, code, name, is_etf, mode, shares,
                                open_time, open_price, open_fee, open_reason, status, run_id, updated_at
                            ) VALUES (?, ?, ?, ?, 'REVERSE_T', ?, ?, ?, ?, ?, 'OPEN', ?, ?)
                            """,
                            (today_s, code, name, 1 if etf else 0, int(s_res["shares"]), now_s, float(s_res["price"]), fee, o_reason, run_id or str(p.get("source_run_id") or ""), now_s),
                        )
                    open_codes.add(code)
                    rounds_today[code] = rounds_today.get(code, 0) + 1
                    sells.append(s_res)
                    opened_cnt += 1

    return {"ok": True, "buys": buys, "sells": sells, "closed": closed_cnt, "opened": opened_cnt}


def run_realtime_watch_tick(
    db: Database,
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    refresh_quotes: bool = True,
    run_id: str = "",
) -> dict[str, Any]:
    """执行一次双轨盘中实时监控（已买持仓止盈止损 + 待买监控池实时信号触发动态仓位买入）。"""
    with _WATCH_TICK_LOCK:
        return _run_realtime_watch_tick_locked(db, cfg, now=now, refresh_quotes=refresh_quotes, run_id=run_id)


def _run_realtime_watch_tick_locked(
    db: Database,
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    refresh_quotes: bool = True,
    run_id: str = "",
) -> dict[str, Any]:
    ensure_tables(db)
    now_s = _now_str(now)
    sess = get_market_session_state(now)
    in_open = sess["in_trading_session"]
    cap_cfg = (cfg or {}).get("capital") or {}
    exit_cfg = (cfg or {}).get("sim_exit_rules") or {}
    open_rules = {**DEFAULT_OPEN_RULES, **((cfg or {}).get("open_rules") or {})}
    require_open = bool(cap_cfg.get("sim_trading_hours_only", True))
    can_trade = in_open or (not require_open)
    auto_on = bool(cap_cfg.get("sim_auto_trade", True))
    enforce_t1 = bool(cap_cfg.get("sim_enforce_t1", True))
    max_positions = max(1, int(_safe_float(cap_cfg.get("sim_max_positions"), 5)))
    etf_exempt = bool(cap_cfg.get("etf_exempt_position_limit", True))
    max_single_pct = max(1.0, min(100.0, _safe_float(cap_cfg.get("sim_max_single_pct"), 30.0)))

    pos_rows = db._conn.execute("SELECT code FROM sim_positions").fetchall()
    watch_items = list_watch_queue(db, include_done=False)

    all_codes = sorted({str(r["code"]) for r in pos_rows} | {str(w["code"]) for w in watch_items})
    live_map: dict[str, dict[str, Any]] = {}
    if refresh_quotes and all_codes:
        secids = [f"{'1' if c.startswith(('5', '6', '9')) else '0'}.{c}" for c in all_codes]
        for attempt in range(2):
            try:
                live_map = market.fetch_batch_quotes(secids, timeout=5)
                if live_map:
                    break
            except Exception:
                live_map = {}
            if attempt == 0:
                time.sleep(0.5)

    # 1. 更新持仓最新价与最高价
    if live_map and pos_rows:
        upd = []
        for r in pos_rows:
            c = str(r["code"])
            q = live_map.get(c)
            p_now = _safe_float((q or {}).get("price"), 0.0)
            if p_now > 0:
                upd.append((p_now, p_now, now_s, c))
        if upd:
            with db.transaction(immediate=True):
                db._conn.executemany(
                    "UPDATE sim_positions SET last_price=?, peak_price=CASE WHEN ?>peak_price THEN ? ELSE peak_price END, updated_at=? WHERE code=?",
                    [(u[0], u[1], u[1], u[2], u[3]) for u in upd],
                )

    # 2. 轨道 A：已买持仓实时风控检查（策略 K 线卖点每 180s 查一次，止盈止损每次实时查）
    sells: list[dict[str, Any]] = []
    skipped_sells: list[dict[str, Any]] = []
    now_mono = time.monotonic()
    last_st_ts = _LAST_STRAT_CHECK_TS.get(id(db), 0.0)
    do_strat_sell = (now_mono - last_st_ts) >= 180.0
    if can_trade and auto_on and pos_rows and ((not refresh_quotes) or bool(live_map)):
        if do_strat_sell:
            _LAST_STRAT_CHECK_TS[id(db)] = now_mono
        exit_res = check_positions_for_auto_sell(
            db, exit_cfg, enforce_t1=enforce_t1, run_id=run_id,
            refresh_quotes=False, require_market_open=require_open, now=now,
            check_strategy_sell=do_strat_sell, open_rules=open_rules, live_map=live_map,
        )
        sells = exit_res.get("sold") or []
        skipped_sells = exit_res.get("skipped") or []

    # 2.5 轨道 C：底仓日内自动做 T（正 T / 反 T，严格遵循 T+1 与涨跌停限制）
    day_t_rules = {**DEFAULT_DAY_T_RULES, **((cfg or {}).get("day_t_rules") or {})}
    dt_buys: list[dict[str, Any]] = []
    dt_sells: list[dict[str, Any]] = []
    if can_trade and auto_on and pos_rows and ((not refresh_quotes) or bool(live_map)):
        dt_res = run_day_t_tick(
            db, day_t_rules, live_map=live_map, refresh_quotes=refresh_quotes,
            enforce_t1=enforce_t1, require_market_open=require_open, run_id=run_id, now=now,
        )
        dt_buys = dt_res.get("buys") or []
        dt_sells = dt_res.get("sells") or []
        sells = sells + dt_sells

    # 3. 轨道 B：待买监控池实时买入信号监测（动态仓位计算 + 开盘极端行情策略）
    dash = get_dashboard(db, refresh_quotes=False, exit_rules=exit_cfg, open_rules=open_rules, now=now)
    acc = dash.get("account") or {}
    held_codes = {p["code"] for p in (dash.get("positions") or [])}
    held_stock_codes = {p["code"] for p in (dash.get("positions") or []) if not p.get("is_etf")}
    avail_cash = _safe_float(acc.get("cash"), 0.0)
    total_equity = max(avail_cash, _safe_float(acc.get("total_equity"), 0.0))

    today_s = _today_str(now)
    buys: list[dict[str, Any]] = list(dt_buys)
    skipped_buys: list[dict[str, Any]] = []

    def _try_dynamic_buy(
        item: dict[str, Any],
        live_price: float,
        trigger_type: str,
        reason_text: str,
        pos_scale: float = 1.0,
        open_scenario: str = "NORMAL",
    ) -> tuple[str, str, dict[str, Any] | None]:
        nonlocal avail_cash
        code = item["code"]
        if code in held_codes:
            return "TRIGGERED_BOUGHT", "已在模拟盘持仓中，跳过重复买入", None
        w_row = db._conn.execute("SELECT status FROM sim_watch_queue WHERE code = ?", (code,)).fetchone()
        if w_row and str(w_row["status"]) != "WATCHING":
            return str(w_row["status"]), "监控状态已变更，跳过重复买入", None
        eff_scale = max(0.2, min(1.0, _safe_float(pos_scale, 1.0)))
        wt_pct = _safe_float(item.get("target_weight_pct"), 0.0)
        base_wt = min(max_single_pct, wt_pct if wt_pct > 0 else max_single_pct * 0.6)
        eff_wt = round(base_wt * eff_scale, 2)
        target_budget = min(avail_cash, total_equity * eff_wt / 100.0)
        lots = int(target_budget // (live_price * 100.0)) if live_price > 0 else 0
        if lots >= 1:
            buy_sh = lots * 100
        else:
            fallback_sh = int(_safe_float(item.get("target_shares"), 0))
            if eff_scale < 0.99 and fallback_sh >= 200:
                buy_sh = max(100, (int(fallback_sh * eff_scale) // 100) * 100)
            else:
                buy_sh = fallback_sh
        if buy_sh < 100 or (buy_sh * live_price > avail_cash * 1.001):
            msg = f"已出买入条件，但可用现金 ¥{avail_cash:,.0f} 不足以按 {eff_wt:.1f}% 建仓"
            return "WATCHING", msg, None
        scale_note = f"·×{eff_scale:.1f}" if eff_scale < 0.99 else ""
        b_res = execute_buy(
            db, code, buy_sh, price=live_price, name=item["name"], is_etf=item["is_etf"],
            trigger_type=trigger_type,
            reason=f"{item.get('position_tier') or '动态仓位'}({eff_wt:.1f}%{scale_note}) · {reason_text}"[:200],
            source_strategy=item.get("source_strategy", ""),
            open_scenario=open_scenario or str(item.get("open_scenario") or "NORMAL"),
            position_tier=str(item.get("position_tier") or ""),
            run_id=run_id or item.get("run_id", ""),
            ref_stop=_safe_float(item.get("ref_stop"), 0.0),
            exit_rules=exit_cfg,
            require_market_open=require_open,
            now=now,
        )
        if b_res.get("ok"):
            avail_cash = _safe_float(b_res.get("cash_after"), avail_cash)
            held_codes.add(code)
            if not item.get("is_etf"):
                held_stock_codes.add(code)
            return "TRIGGERED_BOUGHT", f"已买入 {b_res['shares']}股 @ ¥{b_res['price']}（{reason_text}）", b_res
        return "WATCHING", str(b_res.get("error") or reason_text), None

    def _fetch_vwap_safe(stock_code: str) -> float:
        try:
            intra = market.fetch_intraday(db, stock_code, force_refresh=False)
            pts = (intra or {}).get("points") or []
            if pts:
                return _safe_float(pts[-1].get("avg_price"), 0.0)
        except Exception:
            pass
        return 0.0

    for item in watch_items:
        code = item["code"]
        q = live_map.get(code) or {}
        has_live_quote = (not refresh_quotes) or bool(q and _safe_float(q.get("price"), 0.0) > 0)
        live_price = _safe_float(q.get("price"), _safe_float(item.get("last_price"), _safe_float(item.get("signal_price"), 0.0)))
        live_pct = _safe_float(q.get("pct"), item["last_pct"]) if (q.get("pct") is not None or item.get("last_pct") is not None) else None
        exec_mode = str(item.get("execution_mode") or "SIGNAL_WATCH")
        valid_until = str(item.get("valid_until_date") or "")
        gap_cap = max(1.0, _safe_float(item.get("max_open_gap_pct"), 5.0))

        # 维护当日开盘/最低/触及涨跌停状态（跨交易日自动重置）
        same_day = str(item.get("intraday_date") or "") == today_s
        intra_open_pct = item.get("intraday_open_pct") if same_day else None
        intra_low_pct = item.get("intraday_low_pct") if same_day else None
        hit_ld = bool(item.get("hit_limit_down")) if same_day else False
        hit_lu = bool(item.get("hit_limit_up")) if same_day else False

        q_open_pct = _safe_float(q.get("open_pct"), None) if q.get("open_pct") is not None else None
        q_low_pct = _safe_float(q.get("low_pct"), None) if q.get("low_pct") is not None else None
        q_high_pct = _safe_float(q.get("high_pct"), None) if q.get("high_pct") is not None else None

        if q_open_pct is not None:
            intra_open_pct = q_open_pct
        elif intra_open_pct is None and in_open and live_pct is not None:
            intra_open_pct = live_pct

        low_cands = [x for x in (intra_low_pct, q_low_pct, live_pct) if x is not None]
        if low_cands:
            intra_low_pct = min(low_cands)

        lim_pct = get_price_limit_pct(code, item["name"], item["is_etf"])
        lim_up_th = round(lim_pct - 0.15, 2)
        lim_down_th = -lim_up_th
        if (live_pct is not None and live_pct <= lim_down_th + 0.05) or (intra_low_pct is not None and intra_low_pct <= lim_down_th + 0.05):
            hit_ld = True
        if (live_pct is not None and live_pct >= lim_up_th - 0.05) or (q_high_pct is not None and q_high_pct >= lim_up_th - 0.05):
            hit_lu = True

        new_status = "WATCHING"
        sig_state = ""
        scen_key = str(item.get("open_scenario") or "")
        scen_lbl = str(item.get("open_scenario_label") or "")
        scen_scale = _safe_float(item.get("open_pos_scale"), 1.0)

        if valid_until and valid_until < today_s:
            new_status = "EXPIRED"
            sig_state = f"已超过有效交易日 {valid_until}，自动过期移出监控"
            log_action(db, "WATCH_EXPIRED", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
        elif code in held_codes:
            new_status = "TRIGGERED_BOUGHT"
            sig_state = "已在模拟盘持仓中"
        elif valid_until and valid_until > today_s:
            if exec_mode == "OVERNIGHT_OPEN":
                sig_state = f"隔夜单已预埋：等待 {valid_until} 09:30 开盘撮合（高开保护 ≤+{gap_cap:.1f}%）"
            else:
                sig_state = f"等待 {valid_until} 09:30 开盘实时监测买入信号"
        elif not can_trade:
            if exec_mode == "OVERNIGHT_OPEN":
                sig_state = f"隔夜单等待开盘（{sess['phase_label']}），09:30 自动校验高开保护并撮合"
            else:
                sig_state = f"休市待开盘（{sess['phase_label']}），开盘后实时监测买入信号"
        elif (len(held_stock_codes) >= max_positions if etf_exempt else len(held_codes) >= max_positions) and not (etf_exempt and item.get("is_etf")):
            sig_state = f"已达最大{'股票' if etf_exempt else ''}持仓数 {max_positions} 只，等待腾出仓位"
        elif not has_live_quote:
            sig_state = "本轮未获取到有效实时报价，等待行情就绪（已拦截历史选出价误撮合）"
        else:
            # 先按无需 VWAP 的轻量初筛判断是否属于极端/跳空场景；仅在非 NORMAL 场景下懒加载 VWAP
            pre_sc = classify_open_scenario(
                code, item["name"], item["is_etf"], live_price, live_pct,
                open_pct=intra_open_pct, low_pct=intra_low_pct, high_pct=q_high_pct,
                vwap=0.0, hit_limit_down=hit_ld, hit_limit_up=hit_lu,
                open_rules=open_rules,
                overnight_gap_cap=gap_cap if exec_mode == "OVERNIGHT_OPEN" else None,
            )
            vwap_val = 0.0
            if pre_sc["scenario_key"] in ("HIGH_GAP", "LOW_GAP", "LOW_GAP_REBOUND", "DEEP_LOW_GAP", "LIMIT_UP_REOPEN", "LIMIT_DOWN_REBOUND"):
                vwap_val = _fetch_vwap_safe(code)
            sc = classify_open_scenario(
                code, item["name"], item["is_etf"], live_price, live_pct,
                open_pct=intra_open_pct, low_pct=intra_low_pct, high_pct=q_high_pct,
                vwap=vwap_val, hit_limit_down=hit_ld, hit_limit_up=hit_lu,
                open_rules=open_rules,
                overnight_gap_cap=gap_cap if exec_mode == "OVERNIGHT_OPEN" else None,
            )
            scen_key = sc["scenario_key"]
            scen_lbl = sc["scenario_label"] if scen_key != "NORMAL" else ""
            scen_scale = sc["pos_scale"] if sc["pos_scale"] > 0 else 1.0

            if exec_mode == "OVERNIGHT_OPEN":
                if scen_key == "LIMIT_UP_SEALED":
                    exec_mode = "SIGNAL_WATCH"
                    sig_state = f"隔夜单开盘涨停封死（{live_pct:+.2f}%）无法成交，转为炸板/回踩监控"
                    log_action(db, "WATCH_ALERT", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
                elif scen_key == "LIMIT_DOWN_SEALED":
                    exec_mode = "SIGNAL_WATCH"
                    sig_state = f"隔夜单开盘跌停封死（{live_pct:+.2f}%），暂停开盘买入并转入翘板监控"
                    log_action(db, "WATCH_ALERT", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
                elif (live_pct is not None and live_pct > gap_cap) or scen_key == "HIGH_GAP":
                    exec_mode = "SIGNAL_WATCH"
                    pct_disp = f"{live_pct:+.2f}%" if live_pct is not None else "--"
                    sig_state = f"隔夜单开盘高开 {pct_disp} 超过保护上限 +{gap_cap:.1f}%，已转为盘中信号监控等待回踩"
                    log_action(db, "WATCH_ALERT", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
                elif scen_key in ("LOW_GAP", "DEEP_LOW_GAP"):
                    exec_mode = "SIGNAL_WATCH"
                    pct_disp = f"{live_pct:+.2f}%" if live_pct is not None else "--"
                    sig_state = f"隔夜单开盘低开 {pct_disp}，暂不盲接飞刀，转入企稳反抽监控"
                    log_action(db, "WATCH_ALERT", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
                elif scen_key in ("LOW_GAP_REBOUND", "LIMIT_DOWN_REBOUND"):
                    if sc["buy_signal"] and auto_on:
                        new_status, sig_state, b_res = _try_dynamic_buy(item, live_price, sc["trigger_type"], sc["analysis"], pos_scale=sc["pos_scale"], open_scenario=scen_key)
                        if b_res:
                            buys.append(b_res)
                        elif new_status == "WATCHING":
                            skipped_buys.append({"code": code, "name": item["name"], "reason": sig_state})
                    else:
                        sig_state = sc["analysis"]
                elif auto_on and live_price > 0:
                    new_status, sig_state, b_res = _try_dynamic_buy(
                        item, live_price, "AUTO_OVERNIGHT_BUY",
                        f"隔夜单开盘撮合（涨跌 {live_pct:+.2f}% ≤ +{gap_cap:.1f}%）" if live_pct is not None else "隔夜单开盘撮合",
                        pos_scale=1.0, open_scenario=scen_key,
                    )
                    if b_res:
                        buys.append(b_res)
                    elif new_status == "WATCHING":
                        skipped_buys.append({"code": code, "name": item["name"], "reason": sig_state})
                else:
                    sig_state = "隔夜单已达开盘窗口（自动交易已关闭，请手动确认）"
            elif str(item.get("slot_type") or "") == "pre_open" and live_pct is not None and live_pct > gap_cap and scen_key == "NORMAL":
                sig_state = f"盘前预选开盘高开 {live_pct:+.2f}% 超过保护上限 +{gap_cap:.1f}%，等待回踩信号"
            elif scen_key != "NORMAL":
                if sc["buy_signal"] and auto_on:
                    new_status, sig_state, b_res = _try_dynamic_buy(item, live_price, sc["trigger_type"], sc["analysis"], pos_scale=sc["pos_scale"], open_scenario=scen_key)
                    if b_res:
                        buys.append(b_res)
                    elif new_status == "WATCHING":
                        skipped_buys.append({"code": code, "name": item["name"], "reason": sig_state})
                elif sc["buy_signal"]:
                    sig_state = f"已触发信号（自动交易已关闭，请手动确认）：{sc['analysis']}"
                else:
                    sig_state = sc["analysis"]
                    if scen_key in ("LIMIT_UP_SEALED", "LIMIT_DOWN_SEALED", "LIMIT_DOWN_REBOUND"):
                        alert_key = (id(db), code, scen_key)
                        if now_mono - _ALERT_DEDUP.get(alert_key, 0.0) >= 300.0:
                            _ALERT_DEDUP[alert_key] = now_mono
                            log_action(db, "WATCH_ALERT", code, item["name"], "skipped", f"{item['name']}({code}) {sig_state}", run_id=item.get("run_id", ""))
            else:
                triggered, sig_reason = _evaluate_realtime_buy_signal(db, item, live_price, live_pct, cfg)
                if triggered and auto_on:
                    new_status, sig_state, b_res = _try_dynamic_buy(item, live_price, "AUTO_SIGNAL_BUY", sig_reason, pos_scale=1.0, open_scenario=scen_key)
                    if b_res:
                        buys.append(b_res)
                    elif new_status == "WATCHING":
                        skipped_buys.append({"code": code, "name": item["name"], "reason": sig_state})
                elif triggered:
                    sig_state = f"已触发买入信号（自动交易已关闭，请手动确认）：{sig_reason}"
                else:
                    sig_state = sig_reason

        with db.transaction(immediate=True):
            db._conn.execute(
                """
                UPDATE sim_watch_queue
                SET last_price=?, last_pct=?, execution_mode=?, status=?,
                    open_scenario=?, open_scenario_label=?, open_pos_scale=?,
                    intraday_open_pct=?, intraday_low_pct=?, hit_limit_down=?, hit_limit_up=?, intraday_date=?,
                    last_signal_state=?, last_checked_at=?, updated_at=?
                WHERE code=?
                """,
                (
                    round(live_price, 3 if item["is_etf"] else 2),
                    round(live_pct, 2) if live_pct is not None else None,
                    exec_mode,
                    new_status,
                    scen_key,
                    scen_lbl,
                    round(scen_scale, 2),
                    round(intra_open_pct, 2) if intra_open_pct is not None else None,
                    round(intra_low_pct, 2) if intra_low_pct is not None else None,
                    1 if hit_ld else 0,
                    1 if hit_lu else 0,
                    today_s,
                    sig_state[:220],
                    now_s,
                    now_s,
                    code,
                ),
            )

    summary = (
        f"{'开盘实时监控' if can_trade else sess['phase_label'] + '·仅刷新行情不成交'}："
        f"核查持仓 {len(pos_rows)} 只 / 待买 {len(watch_items)} 只 · "
        f"自动卖出 {len(sells)} 笔 · 信号买入 {len(buys)} 笔"
    )
    watch_state = {
        "last_tick_at": now_s,
        "in_trading_session": in_open,
        "phase_label": sess["phase_label"],
        "checked_positions": len(pos_rows),
        "checked_watches": len(watch_items),
        "buys_count": len(buys),
        "sells_count": len(sells),
        "summary": summary,
    }
    _persist_watch_state(db, watch_state)
    record_daily_snapshot(db, now=now)
    return {
        "ok": True,
        "session": sess,
        "watch_state": watch_state,
        "checked_positions": len(pos_rows),
        "checked_watches": len(watch_items),
        "sells": sells,
        "buys": buys,
        "skipped": skipped_sells + skipped_buys,
        "summary": summary,
        "ticked_at": now_s,
    }


def get_realtime_watch_view(
    db: Database,
    cfg: dict[str, Any],
    *,
    refresh_quotes: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """一次返回模拟盘账户、持仓风控距离、待买实时监控池与当前交易时段状态。"""
    ensure_tables(db)
    cap_cfg = (cfg or {}).get("capital") or {}
    exit_cfg = (cfg or {}).get("sim_exit_rules") or {}
    open_rules = {**DEFAULT_OPEN_RULES, **((cfg or {}).get("open_rules") or {})}
    day_t_rules = {**DEFAULT_DAY_T_RULES, **((cfg or {}).get("day_t_rules") or {})}
    timer_cfg = (cfg or {}).get("timer") or {}
    sess = get_market_session_state(now)
    dash = get_dashboard(db, refresh_quotes=refresh_quotes, exit_rules=exit_cfg, open_rules=open_rules, now=now)
    wq = list_watch_queue(db, include_done=True)
    ws = db.read_state(WATCH_STATE_KV_KEY)
    if not isinstance(ws, dict):
        ws = {"last_tick_at": "", "summary": "等待首次实时监控检测"}

    return {
        "ok": True,
        "session": sess,
        "watch_state": ws,
        "account": dash["account"],
        "positions": dash["positions"],
        "watch_queue": wq,
        "watching_count": sum(1 for x in wq if x["status"] == "WATCHING"),
        "exit_rules": exit_cfg,
        "open_rules": open_rules,
        "day_t_rules": day_t_rules,
        "trading_hours_only": bool(cap_cfg.get("sim_trading_hours_only", True)),
        "watch_enabled": bool(cap_cfg.get("sim_realtime_watch", True)),
        "watch_interval_sec": int(_safe_float(timer_cfg.get("watch_interval_sec"), 30)),
    }


def auto_trade_from_smart_pick(
    db: Database,
    sim_picks: list[dict[str, Any]],
    cfg: dict[str, Any],
    *,
    run_id: str = "",
    trigger_source: str = "manual",
    now: datetime | None = None,
) -> dict[str, Any]:
    """智能选股完成后：
    1. 所有入选标的 100% 自动纳入实时监控池（sim_watch_queue），附带时段标签与有效期。
    2. 隔夜单 / 非开盘时段绝不盲目成交，保留在监控池等待下一交易日 09:30 开盘撮合或实时盯信号；
    3. 开盘时段立即执行一次双轨信号检测：有买入信号且资金够则按动态仓位买入。
    """
    ensure_tables(db)
    cap_cfg = (cfg or {}).get("capital") or {}
    require_open = bool(cap_cfg.get("sim_trading_hours_only", True))
    gap_cap = _safe_float(cap_cfg.get("overnight_max_gap_pct"), 5.0)
    sess = get_market_session_state(now)
    today_s = _today_str(now)

    enq = enqueue_watch_candidates(
        db, sim_picks, run_id=run_id, trigger_source=trigger_source,
        max_open_gap_pct=gap_cap, now=now,
    )
    meta = enq.get("slot_meta") or {}
    if meta.get("execution_mode") == "OVERNIGHT_OPEN" and meta.get("valid_until_date", "") > today_s:
        msg = (
            f"隔夜单已预埋 {enq['enqueued_count']} 只标的，"
            f"将于下一交易日 {meta['valid_until_date']} 09:30 开盘校验高开上限(≤+{gap_cap:.1f}%)后按动态仓位自动撮合"
        )
        return {
            "ok": True,
            "run_id": run_id,
            "deferred_after_hours": True,
            "slot_meta": meta,
            "enqueued": enq["enqueued_count"],
            "sells": [],
            "buys": [],
            "skipped": [{"code": c, "name": c, "reason": "已在持仓中"} for c in enq["skipped_held"]],
            "summary": msg,
            "executed_at": _now_str(now),
        }

    if require_open and not sess["in_trading_session"]:
        msg = (
            f"[{meta.get('slot_label', '选股')}] 当前为{sess['phase_label']}（非 A 股开盘时段不成交），"
            f"已将 {enq['enqueued_count']} 只标的纳入待买实时监控池（有效至 {meta.get('valid_until_date', today_s)}），"
            "开盘后有买入信号自动执行"
        )
        log_action(db, "BUY_DEFERRED", status="skipped", summary=msg, detail={"codes": enq["codes"], "phase": sess["phase"], "slot_meta": meta}, run_id=run_id)
        return {
            "ok": True,
            "run_id": run_id,
            "deferred_after_hours": True,
            "slot_meta": meta,
            "enqueued": enq["enqueued_count"],
            "sells": [],
            "buys": [],
            "skipped": [{"code": c, "name": c, "reason": "已在持仓中"} for c in enq["skipped_held"]],
            "summary": msg,
            "executed_at": _now_str(now),
        }

    tick_res = run_realtime_watch_tick(db, cfg, now=now, refresh_quotes=False, run_id=run_id)
    return {
        "ok": True,
        "run_id": run_id,
        "deferred_after_hours": False,
        "slot_meta": meta,
        "enqueued": enq["enqueued_count"],
        "sells": tick_res.get("sells") or [],
        "buys": tick_res.get("buys") or [],
        "skipped": tick_res.get("skipped") or [],
        "summary": (
            f"[{meta.get('slot_label', '选股')}] 已入实时监控池 {enq['enqueued_count']} 只 · "
            f"立即信号买入 {len(tick_res.get('buys') or [])} 笔 · "
            f"自动卖出 {len(tick_res.get('sells') or [])} 笔"
        ),
        "executed_at": _now_str(now),
    }
