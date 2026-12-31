# -*- coding: utf-8 -*-
from __future__ import annotations

"""智能选股 4 步流水线引擎：
1. 一键全量执行策略库（48 套量化单策略 + 12 套精选组合 + 自定义组合 + AI 提示词策略）并落库记录。
2. 提取买入信号标的，进行多维度交叉验证（策略共振、历史回测、量价趋势、基本面/资金面）。
3. 融合「市场行情」三大模块及全部子页签（行情总览 8 个子页签 + 短线连板 + 趋势题材）提交 AI 综合分析，并记录透明采集清单。
4. 执行可配置的特殊策略筛选（不追高、成交额、ST、PE、共振数等），分别按实盘资金与模拟盘资金给出可执行方案，并联动模拟盘自动买卖。
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import json
import math
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from . import (
    ai_strategies,
    buyer_intel,
    calendar_cn as cal,
    fund_flow,
    hot_center,
    lhb,
    llm,
    market,
    news_review,
    notices,
    paper_sim,
    policy_news,
    radar,
    strategy_library,
    theme_radar,
)
from .config import is_etf_code, normalize_code
from .db import Database

CONFIG_KV_KEY = "smart_pick:config"
JOBS_KV_KEY = "smart_pick:active_job"

DEFAULT_SESSION_SLOTS: list[dict[str, Any]] = [
    {"key": "pre_open",   "label": "盘前预选",     "time": "09:15", "enabled": True,  "mode": "SIGNAL_WATCH",   "desc": "盘前选股入监控池，09:30 开盘后实时盯买入信号"},
    {"key": "morning",    "label": "早盘确认",     "time": "09:45", "enabled": True,  "mode": "SIGNAL_WATCH",   "desc": "开盘 15 分钟确认强弱，有信号按动态仓位买"},
    {"key": "midday",     "label": "午盘扫强",     "time": "13:15", "enabled": False, "mode": "SIGNAL_WATCH",   "desc": "午后开盘扫描接力与突破信号"},
    {"key": "tail",       "label": "尾盘潜伏",     "time": "14:35", "enabled": True,  "mode": "SIGNAL_WATCH",   "desc": "尾盘 25 分钟确认全天走势，规避日内跳水"},
    {"key": "post_close", "label": "盘后复盘预选", "time": "18:30", "enabled": False, "mode": "SIGNAL_WATCH",   "desc": "盘后全量复盘入监控池，次日开盘盯买入信号"},
    {"key": "overnight",  "label": "隔夜单预埋",   "time": "20:30", "enabled": False, "mode": "OVERNIGHT_OPEN", "desc": "晚间预埋隔夜单，次日 09:30 开盘校验高开后撮合"},
]

DEFAULT_SMART_PICK_CONFIG: dict[str, Any] = {
    "capital": {
        "real_capital": 100000.0,
        "real_max_single_pct": 30.0,
        "real_max_positions": 5,
        "sim_capital": 100000.0,
        "sim_max_single_pct": 30.0,
        "sim_max_positions": 5,
        "sim_auto_trade": True,
        "sim_enforce_t1": True,
        "sim_trading_hours_only": True,
        "sim_realtime_watch": True,
        "etf_exempt_position_limit": True,
        "etf_min_score": 55.0,
        "etf_max_positions": 3,
        "overnight_max_gap_pct": 5.0,
    },
    "scan": {
        "universe": "all_market",
        "scan_limit": 60,
        "lookback_days": 3,
        "include_quant": True,
        "include_ai_prompts": True,
        "ai_prompt_mode": "selected",  # selected / all_market_pick / none
        "ai_prompt_keys": ["ai_1", "ai_11", "ai_25", "ai_46", "ai_49"],
        "step3_ai_top_n": 15,
        "step3_deep_top_n": 5,
    },
    "special_filters": {
        "no_chase_high_enabled": True,
        "max_daily_pct": 6.0,
        "max_5d_pct": 18.0,
        "no_bottom_fish_enabled": False,
        "min_amount_yi_enabled": True,
        "min_amount_yi": 1.0,
        "exclude_st": True,
        "exclude_bond_money_etf": True,
        "exclude_chinext": False,
        "exclude_star": False,
        "exclude_bse": False,
        "max_pe_enabled": False,
        "max_pe": 80.0,
        "min_strategy_hits": 1,
        "require_ai_recommend": False,
    },
    "sim_exit_rules": {
        "dynamic_exit_enabled": True,
        "breakeven_protect_enabled": True,
        "stop_loss_enabled": True,
        "stop_loss_pct": 6.0,
        "take_profit_enabled": True,
        "take_profit_pct": 15.0,
        "trailing_stop_enabled": True,
        "trailing_stop_pct": 5.0,
        "strategy_sell_enabled": True,
    },
    "open_rules": {
        "limit_up_buy_mode": "skip",             # "skip" | "reopen_pullback"
        "limit_up_reopen_pos_scale": 0.5,
        "limit_up_hold_lock": True,
        "high_gap_pct": 5.0,
        "high_gap_mode": "wait_pullback",        # "wait_pullback" | "reduced_buy" | "skip"
        "high_gap_pos_scale": 0.6,
        "low_gap_min_pct": -2.5,
        "low_gap_max_pct": -6.5,
        "low_gap_rebound_pct": 1.2,
        "low_gap_pos_scale": 0.8,
        "limit_down_sell_block": True,
        "limit_down_rebound_enabled": False,
        "limit_down_rebound_trigger_pct": 2.0,
        "limit_down_rebound_pos_scale": 0.4,
    },
    "day_t_rules": {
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
    },
    "timer": {
        "enabled": False,
        "trading_days_only": True,
        "run_times": ["09:15", "09:45", "14:35"],
        "session_slots": deepcopy(DEFAULT_SESSION_SLOTS),
        "custom_times": [],
        "auto_sell_check_interval_min": 15,
        "watch_interval_sec": 30,
    },
}

_STEP3_SYSTEM_PROMPT = """你是 Stock Pilot 的 A 股智能选股首席投研分析师。
现在系统已经完成了：
1. 第一步：策略库全量策略扫描（量化单策略 + 组合策略 + AI 提示词策略）；
2. 第二步：买入信号多维度交叉验证（策略共振、历史回测胜率/收益、量价趋势、基本面/风险提示）；
3. 市场行情三大模块及全部子页签的实时情报采集：
   - 行情总览（含：行情总览、我的自选、涨停与板块、资金流向、龙虎榜、当前热门、公司公告、政策新闻 8 个子页签）
   - 短线连板（近 10 日情绪曲线、昨日涨停溢价、连板梯队）
   - 趋势题材（趋势主线、热度评分、领涨龙头梯队）

请严格基于提供的客观公开数据进行综合研判：
1. 只引用下方提供的真实数据，未提供的字段标注「待核」，绝不编造数字。
2. 先给出一段结构清晰的中文 Markdown 市场环境与候选池综合研判（涵盖大盘情绪与温度、主线题材与资金流向、龙虎榜与公告/政策催化、短线连板溢价、候选股逐只点评与风险提示）。
3. 在回答的**最末尾**务必附带一个 ```json 代码块（严格合法 JSON，务必填写 main_themes 至少 1~3 个主线题材，以及全部候选股的 items）：
```json
{
  "market_stance": "偏多|中性震荡|偏谨慎",
  "main_themes": ["主线题材1", "主线题材2"],
  "items": [
    {
      "code": "600519",
      "verdict": "推荐|观察|放弃",
      "ai_score": 82,
      "suggested_weight_pct": 18,
      "logic": "结合行情总览/短线连板/趋势题材/资金/公告的核心理由",
      "risk": "主要风险点",
      "ref_entry": 1500.0,
      "ref_stop": 1420.0
    }
  ]
}
```
结尾附简短免责声明（仅供研究，不构成投资建议）。"""

_STEP3_STOCK_DEEP_PROMPT = """你是 Stock Pilot 的 A 股个股深度投研分析师。
请严格基于下方提供的客观公开数据，为**这单只标的**输出一份精炼、结构清晰的中文 Markdown 深度研判报告（约 250~400 字，绝不编造未提供的数字）：
1. **核心多空逻辑与市场主线契合度**（结合当前市场定调、主线题材与策略共振）
2. **技术面与量价结构**（均线 MA5/MA10/MA20 位置、20日高低点支撑/压力、量比与回测特征）
3. **基本面与催化/风险点**（估值、盈利质量、公告/龙虎榜/卖点冲突提示）
4. **参考介入节奏与风控纪律**（仅供研究，不构成投资建议）"""

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[int] = set()
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_PIPELINE_RUN_LOCK = threading.Lock()


def _now_str() -> str:
    return cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")


def _safe(fn: Callable[[], Any], default: Any) -> Any:
    try:
        res = fn()
        return default if res is None else res
    except Exception:
        return default


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for k, v in (patch or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def ensure_tables(db: Database) -> None:
    key = id(db)
    if key in _INITIALIZED_DBS:
        try:
            db._conn.execute("SELECT 1 FROM smart_pick_runs LIMIT 1").fetchone()
            return
        except Exception:
            pass
    with _INIT_LOCK:
        with db.transaction(immediate=True):
            db._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS smart_pick_runs (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    trigger_source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_smart_pick_runs_time ON smart_pick_runs(created_at DESC);
                """
            )
        _INITIALIZED_DBS.add(key)


def _normalize_run_times(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = re.split(r"[\s,;，；]+", raw.strip())
    elif isinstance(raw, list):
        parts = [str(x).strip() for x in raw]
    else:
        return list(DEFAULT_SMART_PICK_CONFIG["timer"]["run_times"])
    valid: list[str] = []
    seen: set[str] = set()
    for p in parts:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", p)
        if not m:
            continue
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            fmt = f"{hh:02d}:{mm:02d}"
            if fmt not in seen:
                seen.add(fmt)
                valid.append(fmt)
    valid.sort()
    return valid


def _sanitize_session_slots(raw: Any) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("key"):
                by_key[str(item["key"])] = item
    out: list[dict[str, Any]] = []
    for dflt in DEFAULT_SESSION_SLOTS:
        k = dflt["key"]
        patch = by_key.get(k) or {}
        norm_t = _normalize_run_times([str(patch.get("time") or dflt["time"])])
        slot_time = norm_t[0] if norm_t else dflt["time"]
        out.append({
            "key": k,
            "label": dflt["label"],
            "time": slot_time,
            "enabled": bool(patch["enabled"]) if "enabled" in patch else bool(dflt["enabled"]),
            "mode": dflt["mode"],
            "desc": dflt["desc"],
        })
    return out


def _sanitize_config(cfg: dict[str, Any], *, explicit_run_times: bool = False) -> dict[str, Any]:
    out = _deep_merge(DEFAULT_SMART_PICK_CONFIG, cfg)
    c = out["capital"]
    c["real_capital"] = max(1000.0, _safe_float(c.get("real_capital"), 100000.0))
    c["real_max_single_pct"] = max(1.0, min(100.0, _safe_float(c.get("real_max_single_pct"), 30.0)))
    c["real_max_positions"] = max(1, min(50, int(_safe_float(c.get("real_max_positions"), 5))))
    c["sim_capital"] = max(1000.0, _safe_float(c.get("sim_capital"), 100000.0))
    c["sim_max_single_pct"] = max(1.0, min(100.0, _safe_float(c.get("sim_max_single_pct"), 30.0)))
    c["sim_max_positions"] = max(1, min(50, int(_safe_float(c.get("sim_max_positions"), 5))))
    c["sim_auto_trade"] = bool(c.get("sim_auto_trade", True))
    c["sim_enforce_t1"] = bool(c.get("sim_enforce_t1", True))
    c["sim_trading_hours_only"] = bool(c.get("sim_trading_hours_only", True))
    c["sim_realtime_watch"] = bool(c.get("sim_realtime_watch", True))
    c["etf_exempt_position_limit"] = bool(c.get("etf_exempt_position_limit", True))
    c["etf_min_score"] = round(max(0.0, min(95.0, _safe_float(c.get("etf_min_score"), 55.0))), 1)
    c["etf_max_positions"] = max(0, min(20, int(_safe_float(c.get("etf_max_positions"), 3))))
    c["overnight_max_gap_pct"] = max(1.0, min(15.0, _safe_float(c.get("overnight_max_gap_pct"), 5.0)))

    s = out["scan"]
    if s.get("universe") not in ("all_market", "all_ashare", "all_etf", "watchlist"):
        s["universe"] = "all_market"
    s["scan_limit"] = max(5, min(200, int(_safe_float(s.get("scan_limit"), 60))))
    s["lookback_days"] = max(1, min(20, int(_safe_float(s.get("lookback_days"), 3))))
    s["include_quant"] = bool(s.get("include_quant", True))
    s["include_ai_prompts"] = bool(s.get("include_ai_prompts", True))
    if s.get("ai_prompt_mode") not in ("selected", "all_market_pick", "none"):
        s["ai_prompt_mode"] = "selected"
    if not isinstance(s.get("ai_prompt_keys"), list):
        s["ai_prompt_keys"] = list(DEFAULT_SMART_PICK_CONFIG["scan"]["ai_prompt_keys"])
    s["step3_ai_top_n"] = max(3, min(30, int(_safe_float(s.get("step3_ai_top_n"), 15))))
    s["step3_deep_top_n"] = max(0, min(10, int(_safe_float(s.get("step3_deep_top_n"), 5))))

    f = out["special_filters"]
    f["no_chase_high_enabled"] = bool(f.get("no_chase_high_enabled", True))
    f["max_daily_pct"] = max(0.5, min(30.0, _safe_float(f.get("max_daily_pct"), 6.0)))
    f["max_5d_pct"] = max(1.0, min(100.0, _safe_float(f.get("max_5d_pct"), 18.0)))
    f["no_bottom_fish_enabled"] = bool(f.get("no_bottom_fish_enabled", False))
    f["min_amount_yi_enabled"] = bool(f.get("min_amount_yi_enabled", True))
    f["min_amount_yi"] = max(0.0, _safe_float(f.get("min_amount_yi"), 1.0))
    f["exclude_st"] = bool(f.get("exclude_st", True))
    f["exclude_bond_money_etf"] = bool(f.get("exclude_bond_money_etf", True))
    f["exclude_chinext"] = bool(f.get("exclude_chinext", False))
    f["exclude_star"] = bool(f.get("exclude_star", False))
    f["exclude_bse"] = bool(f.get("exclude_bse", False))
    f["max_pe_enabled"] = bool(f.get("max_pe_enabled", False))
    f["max_pe"] = max(1.0, _safe_float(f.get("max_pe"), 80.0))
    f["min_strategy_hits"] = max(1, min(20, int(_safe_float(f.get("min_strategy_hits"), 1))))
    f["require_ai_recommend"] = bool(f.get("require_ai_recommend", False))

    e = out["sim_exit_rules"]
    e["dynamic_exit_enabled"] = bool(e.get("dynamic_exit_enabled", True))
    e["breakeven_protect_enabled"] = bool(e.get("breakeven_protect_enabled", True))
    e["stop_loss_enabled"] = bool(e.get("stop_loss_enabled", True))
    e["stop_loss_pct"] = max(0.5, min(50.0, _safe_float(e.get("stop_loss_pct"), 6.0)))
    e["take_profit_enabled"] = bool(e.get("take_profit_enabled", True))
    e["take_profit_pct"] = max(0.5, min(200.0, _safe_float(e.get("take_profit_pct"), 15.0)))
    e["trailing_stop_enabled"] = bool(e.get("trailing_stop_enabled", True))
    e["trailing_stop_pct"] = max(0.5, min(50.0, _safe_float(e.get("trailing_stop_pct"), 5.0)))
    e["strategy_sell_enabled"] = bool(e.get("strategy_sell_enabled", True))

    op = out["open_rules"]
    if op.get("limit_up_buy_mode") not in ("skip", "reopen_pullback"):
        op["limit_up_buy_mode"] = "skip"
    op["limit_up_reopen_pos_scale"] = round(max(0.2, min(1.0, _safe_float(op.get("limit_up_reopen_pos_scale"), 0.5))), 2)
    op["limit_up_hold_lock"] = bool(op.get("limit_up_hold_lock", True))
    op["high_gap_pct"] = round(max(1.0, min(15.0, _safe_float(op.get("high_gap_pct"), 5.0))), 2)
    if op.get("high_gap_mode") not in ("wait_pullback", "reduced_buy", "skip"):
        op["high_gap_mode"] = "wait_pullback"
    op["high_gap_pos_scale"] = round(max(0.2, min(1.0, _safe_float(op.get("high_gap_pos_scale"), 0.6))), 2)
    op["low_gap_min_pct"] = round(max(-8.0, min(-0.5, _safe_float(op.get("low_gap_min_pct"), -2.5))), 2)
    op["low_gap_max_pct"] = round(max(-9.5, min(-1.0, _safe_float(op.get("low_gap_max_pct"), -6.5))), 2)
    if op["low_gap_max_pct"] >= op["low_gap_min_pct"]:
        op["low_gap_max_pct"] = round(max(-9.5, op["low_gap_min_pct"] - 2.0), 2)
    op["low_gap_rebound_pct"] = round(max(0.3, min(6.0, _safe_float(op.get("low_gap_rebound_pct"), 1.2))), 2)
    op["low_gap_pos_scale"] = round(max(0.2, min(1.0, _safe_float(op.get("low_gap_pos_scale"), 0.8))), 2)
    op["limit_down_sell_block"] = bool(op.get("limit_down_sell_block", True))
    op["limit_down_rebound_enabled"] = bool(op.get("limit_down_rebound_enabled", False))
    op["limit_down_rebound_trigger_pct"] = round(max(0.5, min(8.0, _safe_float(op.get("limit_down_rebound_trigger_pct"), 2.0))), 2)
    op["limit_down_rebound_pos_scale"] = round(max(0.2, min(0.8, _safe_float(op.get("limit_down_rebound_pos_scale"), 0.4))), 2)

    dt = out["day_t_rules"]
    dt["enabled"] = bool(dt.get("enabled", True))
    dt["allow_positive_t"] = bool(dt.get("allow_positive_t", True))
    dt["allow_reverse_t"] = bool(dt.get("allow_reverse_t", True))
    dt["t_ratio_pct"] = round(max(10.0, min(50.0, _safe_float(dt.get("t_ratio_pct"), 40.0))), 1)
    min_sh_raw = int(_safe_float(dt.get("min_sellable_shares"), 200))
    dt["min_sellable_shares"] = max(200, min(10000, (min_sh_raw // 100) * 100))
    dt["max_rounds_per_day"] = max(1, min(3, int(_safe_float(dt.get("max_rounds_per_day"), 1))))
    dt["positive_dip_pct"] = round(max(0.5, min(8.0, _safe_float(dt.get("positive_dip_pct"), 2.0))), 2)
    dt["positive_profit_pct"] = round(max(0.5, min(6.0, _safe_float(dt.get("positive_profit_pct"), 1.5))), 2)
    dt["reverse_surge_pct"] = round(max(0.5, min(8.0, _safe_float(dt.get("reverse_surge_pct"), 2.5))), 2)
    dt["reverse_pullback_pct"] = round(max(0.5, min(6.0, _safe_float(dt.get("reverse_pullback_pct"), 1.5))), 2)
    norm_dl = _normalize_run_times([str(dt.get("close_deadline_hm") or "14:45")])
    dt["close_deadline_hm"] = norm_dl[0] if norm_dl else "14:45"
    dt["reverse_eod_buyback"] = bool(dt.get("reverse_eod_buyback", False))

    t = out["timer"]
    t["enabled"] = bool(t.get("enabled", False))
    t["trading_days_only"] = bool(t.get("trading_days_only", True))
    t["session_slots"] = _sanitize_session_slots(t.get("session_slots"))
    t["custom_times"] = _normalize_run_times(t.get("custom_times") or []) if (t.get("custom_times") not in (None, "", [])) else []
    if explicit_run_times or bool(t.get("_legacy_run_times")):
        t["run_times"] = _normalize_run_times(t.get("run_times"))
    else:
        combined = [s["time"] for s in t["session_slots"] if s.get("enabled")] + list(t["custom_times"])
        t["run_times"] = _normalize_run_times(combined) if combined else _normalize_run_times(t.get("run_times"))
    t["auto_sell_check_interval_min"] = max(0, min(240, int(_safe_float(t.get("auto_sell_check_interval_min"), 15))))
    t["watch_interval_sec"] = max(10, min(300, int(_safe_float(t.get("watch_interval_sec"), 30))))
    return out


def get_smart_pick_config(db: Database) -> dict[str, Any]:
    ensure_tables(db)
    raw = db.read_state(CONFIG_KV_KEY)
    if isinstance(raw, dict):
        return _sanitize_config(raw)
    return _sanitize_config({})


def save_smart_pick_config(db: Database, payload: dict[str, Any]) -> dict[str, Any]:
    ensure_tables(db)
    current = get_smart_pick_config(db)
    t_patch = (payload or {}).get("timer") if isinstance(payload, dict) else None
    has_explicit_rt = bool(isinstance(t_patch, dict) and "run_times" in t_patch and "session_slots" not in t_patch and "custom_times" not in t_patch)
    merged = _sanitize_config(_deep_merge(current, payload or {}), explicit_run_times=has_explicit_rt)
    if isinstance(t_patch, dict) and "session_slots" not in t_patch and "custom_times" not in t_patch and has_explicit_rt:
        merged["timer"]["run_times"] = _normalize_run_times(t_patch.get("run_times"))
        merged["timer"]["_legacy_run_times"] = True
    else:
        merged["timer"].pop("_legacy_run_times", None)
    with db.transaction(immediate=True):
        db._conn.execute(
            "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (CONFIG_KV_KEY, json.dumps(merged, ensure_ascii=False)),
        )
    synced = paper_sim.sync_initial_cash_if_unused(db, merged["capital"]["sim_capital"])
    return {
        "ok": True,
        "config": merged,
        "sim_cash_synced": synced,
        "message": "智能选股、资金与定时配置已保存" + ("（已同步模拟盘初始资金）" if synced else ""),
    }


# ==================== Step 1: 全量策略库一键执行 ====================

def _run_step1(
    db: Database,
    cfg: dict[str, Any],
    *,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    t0 = time.monotonic()
    scan_cfg = cfg["scan"]
    universe = str(scan_cfg.get("universe") or "all_market")
    scan_limit = int(scan_cfg.get("scan_limit") or 60)
    lookback_days = int(scan_cfg.get("lookback_days") or 3)
    include_quant = bool(scan_cfg.get("include_quant", True))
    include_ai = bool(scan_cfg.get("include_ai_prompts", True))
    ai_mode = str(scan_cfg.get("ai_prompt_mode") or "selected")
    ai_keys = [str(k) for k in (scan_cfg.get("ai_prompt_keys") or [])]

    now_s = _now_str()
    records: list[dict[str, Any]] = []
    bars_cache: dict[str, dict[str, Any]] = {}

    u_label, targets, market_total = ("跳过量化扫描", [], 0)
    quant_count = 0
    preset_count = 0
    custom_count = 0

    if include_quant:
        if progress_cb:
            progress_cb(8, f"第一步：正在解析扫描范围（{universe}）…")
        u_label, targets, market_total = strategy_library._resolve_scan_universe(
            db, universe, scan_limit=scan_limit
        )
        custom_comps = strategy_library.list_custom_composites(db)
        quant_list = list(strategy_library.STRATEGY_LIST)
        preset_list = list(strategy_library.PRESET_COMPOSITES)
        quant_count = len(quant_list)
        preset_count = len(preset_list)
        custom_count = len(custom_comps)
        if progress_cb and targets:
            progress_cb(10, f"第一步量化扫描：准备扫描 {len(targets)} 只标的（{quant_count + preset_count + custom_count} 套策略）…")

        def _scan_symbol(item: dict[str, str]) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
            code = item["code"]
            try:
                kd = market.fetch_klines(db, code, period="1d", limit=320)
                bars = kd.get("bars") or []
                if len(bars) < 35:
                    return code, None, []
                etf = bool(kd.get("is_etf", is_etf_code(code)))
                name = str(kd.get("name") or item.get("name") or code)
                last_c = _safe_float(bars[-1].get("close"))
                prev_c = _safe_float(bars[-2].get("close")) if len(bars) >= 2 else last_c
                pct_1d = round((last_c - prev_c) / prev_c * 100.0, 2) if prev_c > 0 else 0.0
                sym_cache = {
                    "code": code,
                    "name": name,
                    "is_etf": etf,
                    "price": round(last_c, 3 if etf else 2),
                    "pct_1d": pct_1d,
                    "bars": bars,
                }
                hits: list[dict[str, Any]] = []

                def _check_ev(strat_id: str, strat_name: str, strat_type: str, category: str, ev: dict[str, Any]) -> None:
                    acts = ev.get("actions") or []
                    rsns = ev.get("reasons") or []
                    if not acts:
                        return
                    for idx in range(len(acts) - 1, max(-1, len(acts) - 1 - lookback_days), -1):
                        sig = int(acts[idx])
                        if sig in (1, -1):
                            hits.append(
                                {
                                    "time": now_s,
                                    "code": code,
                                    "name": name,
                                    "is_etf": etf,
                                    "price": sym_cache["price"],
                                    "pct": pct_1d,
                                    "strategy_id": strat_id,
                                    "strategy_name": strat_name,
                                    "strategy_type": strat_type,
                                    "category": category,
                                    "signal": sig,
                                    "signal_label": "买入信号" if sig == 1 else "卖出信号",
                                    "signal_time": str(bars[idx].get("time") or ""),
                                    "reason": str(rsns[idx] if idx < len(rsns) else ""),
                                }
                            )
                            break

                for s in quant_list:
                    try:
                        ev = strategy_library.evaluate_strategy(bars, s["id"])
                        _check_ev(s["id"], s["name"], "quant", str(s.get("category_label") or s.get("category") or "量化"), ev)
                    except Exception:
                        continue

                for comp in preset_list:
                    try:
                        ev = strategy_library.evaluate_composite(bars, comp)
                        _check_ev(comp["id"], comp["name"], "preset_composite", "精选组合", ev)
                    except Exception:
                        continue

                for comp in custom_comps:
                    try:
                        ev = strategy_library.evaluate_composite(bars, comp)
                        _check_ev(str(comp.get("id") or "custom"), str(comp.get("name") or "自定义组合"), "custom_composite", "我的组合", ev)
                    except Exception:
                        continue

                return code, sym_cache, hits
            except Exception:
                return code, None, []

        if targets:
            total_t = len(targets)
            done_t = 0
            buy_hits = 0
            total_q_strats = quant_count + preset_count + custom_count
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = [ex.submit(_scan_symbol, item) for item in targets]
                for fut in as_completed(futs):
                    code, sym_cache, hits = fut.result()
                    done_t += 1
                    if sym_cache is not None:
                        bars_cache[code] = sym_cache
                    if hits:
                        records.extend(hits)
                        buy_hits += sum(1 for h in hits if int(h.get("signal") or 0) == 1)
                    if progress_cb and (done_t == total_t or done_t % 4 == 0):
                        pct = 10 + int(20 * done_t / max(1, total_t))
                        progress_cb(pct, f"第一步量化扫描：{done_t}/{total_t} 只（{total_q_strats} 套策略 · 已发现买入信号 {buy_hits} 条）")

    # AI 提示词策略
    ai_prompts_run = 0
    ai_prompts_skipped_reason = ""
    if include_ai and ai_mode != "none":
        llm_cfg = db.get_llm_config() or {}
        has_llm = any(isinstance(m, dict) and str(m.get("model") or "").strip() for m in (llm_cfg.get("models") or []))
        if not has_llm:
            ai_prompts_skipped_reason = "未配置 AI 大模型，已跳过 AI 提示词策略"
        else:
            cat = _safe(lambda: ai_strategies.get_ai_strategy_catalog(db), {})
            all_pick_prompts = [
                p for p in (cat.get("prompts") or cat.get("items") or [])
                if p.get("scope") == "market_pick"
            ]
            if ai_mode == "selected" and ai_keys:
                key_set = set(ai_keys)
                chosen_prompts = [p for p in all_pick_prompts if p.get("key") in key_set]
            else:
                chosen_prompts = all_pick_prompts

            if chosen_prompts:
                if progress_cb:
                    progress_cb(32, f"第一步：正在采集全市场上下文，准备执行 {len(chosen_prompts)} 套 AI 提示词策略…")
                mkt_ctx, pool_map, _mkt_sum = _safe(
                    lambda: ai_strategies._collect_market_context(db),
                    ("", {}, ""),
                )

                def _run_one_ai(p: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
                    p_label = str(p.get("label") or p.get("key") or "")
                    prompt_body = f"## 用户策略提示词：{p.get('label', '')}\n{p.get('guide', '')}\n\n{mkt_ctx}"
                    try:
                        resp = llm.call_llm(
                            db,
                            str(p.get("key") or "smart_pick_s1"),
                            prompt_body,
                            role="fast",
                            system_override=ai_strategies._MARKET_PICK_SYS,
                            max_tokens=1600,
                            timeout_limit=45.0,
                        )
                        if not resp or not resp.get("ok"):
                            return p_label, []
                        _md, picks = ai_strategies._extract_picks(str(resp.get("content") or ""), pool_map, allow_fallback=False)
                        out: list[dict[str, Any]] = []
                        for pk in picks:
                            c = normalize_code(str(pk.get("code") or ""))
                            if len(c) != 6 or not c.isdigit():
                                continue
                            out.append(
                                {
                                    "time": now_s,
                                    "code": c,
                                    "name": str(pk.get("name") or c),
                                    "is_etf": is_etf_code(c),
                                    "price": round(_safe_float(pk.get("price")), 3 if is_etf_code(c) else 2),
                                    "pct": round(_safe_float(pk.get("pct")), 2),
                                    "strategy_id": str(p.get("key") or ""),
                                    "strategy_name": str(p.get("label") or ""),
                                    "strategy_type": "ai_prompt",
                                    "category": f"AI·{p.get('category', '提示词')}",
                                    "signal": 1,
                                    "signal_label": "买入信号",
                                    "signal_time": now_s[:10],
                                    "reason": str(pk.get("reason") or "AI 提示词策略入选")[:160],
                                }
                            )
                        return p_label, out
                    except Exception:
                        return p_label, []

                total_ai = len(chosen_prompts)
                ai_buy_hits = 0
                with ThreadPoolExecutor(max_workers=5) as ex:
                    ai_futs = [ex.submit(_run_one_ai, p) for p in chosen_prompts]
                    for fut in as_completed(ai_futs):
                        p_label, ai_hits = fut.result()
                        ai_prompts_run += 1
                        if ai_hits:
                            records.extend(ai_hits)
                            ai_buy_hits += len(ai_hits)
                        if progress_cb:
                            pct = 34 + int(14 * ai_prompts_run / max(1, total_ai))
                            progress_cb(pct, f"第一步 AI 提示词：{ai_prompts_run}/{total_ai}（刚完成：{p_label[:16]} · 累计 AI 买入 {ai_buy_hits} 条）")

    buy_records = [r for r in records if int(r["signal"]) == 1]
    sell_records = [r for r in records if int(r["signal"]) == -1]
    unique_buy_codes = sorted({r["code"] for r in buy_records})
    summary = {
        "executed_at": now_s,
        "universe": universe,
        "universe_label": u_label,
        "market_total": market_total,
        "scanned_symbols": len(bars_cache),
        "quant_strategies_count": quant_count,
        "preset_composites_count": preset_count,
        "custom_composites_count": custom_count,
        "ai_prompts_count": ai_prompts_run,
        "ai_prompts_skipped_reason": ai_prompts_skipped_reason,
        "total_strategies_run": quant_count + preset_count + custom_count + ai_prompts_run,
        "total_records": len(records),
        "buy_records_count": len(buy_records),
        "sell_records_count": len(sell_records),
        "unique_buy_codes_count": len(unique_buy_codes),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }
    return records, summary, bars_cache


# ==================== Step 2: 买入信号多维度交叉验证 ====================

def _run_step2_cross_validate(
    db: Database,
    step1_records: list[dict[str, Any]],
    bars_cache: dict[str, dict[str, Any]],
    *,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    t0 = time.monotonic()
    if progress_cb:
        progress_cb(50, "第二步：正在对买入信号标的进行多维度交叉验证…")

    buy_by_code: dict[str, list[dict[str, Any]]] = {}
    sell_by_code: dict[str, list[dict[str, Any]]] = {}
    for r in step1_records:
        c = r["code"]
        if int(r["signal"]) == 1:
            buy_by_code.setdefault(c, []).append(r)
        elif int(r["signal"]) == -1:
            sell_by_code.setdefault(c, []).append(r)

    if not buy_by_code:
        return [], {"candidates_count": 0, "grade_a": 0, "grade_b": 0, "grade_c": 0, "elapsed_ms": int((time.monotonic() - t0) * 1000)}

    # 补齐仅来自 AI 提示词但未在扫描池里的标的 K 线
    missing_codes = [c for c in buy_by_code if c not in bars_cache]
    if missing_codes:
        def _fetch_missing(code: str) -> tuple[str, dict[str, Any] | None]:
            try:
                kd = market.fetch_klines(db, code, period="1d", limit=320)
                bars = kd.get("bars") or []
                if len(bars) < 20:
                    return code, None
                etf = bool(kd.get("is_etf", is_etf_code(code)))
                last_c = _safe_float(bars[-1].get("close"))
                prev_c = _safe_float(bars[-2].get("close")) if len(bars) >= 2 else last_c
                pct_1d = round((last_c - prev_c) / prev_c * 100.0, 2) if prev_c > 0 else 0.0
                return code, {
                    "code": code,
                    "name": str(kd.get("name") or code),
                    "is_etf": etf,
                    "price": round(last_c, 3 if etf else 2),
                    "pct_1d": pct_1d,
                    "bars": bars,
                }
            except Exception:
                return code, None

        with ThreadPoolExecutor(max_workers=6) as ex:
            for c, data in ex.map(_fetch_missing, missing_codes[:25]):
                if data:
                    bars_cache[c] = data

    candidates: list[dict[str, Any]] = []
    for code, hits in buy_by_code.items():
        sc = bars_cache.get(code)
        bars = (sc or {}).get("bars") or []
        sample = hits[0]
        name = str((sc or {}).get("name") or sample.get("name") or code)
        etf = bool((sc or {}).get("is_etf", sample.get("is_etf", is_etf_code(code))))
        price = _safe_float((sc or {}).get("price"), _safe_float(sample.get("price")))

        # 维度1：策略共振
        unique_strats: dict[str, dict[str, Any]] = {}
        for h in hits:
            unique_strats.setdefault(h["strategy_id"], h)
        buy_strat_list = list(unique_strats.values())
        categories = sorted({str(h.get("category") or "") for h in buy_strat_list if h.get("category")})
        has_quant = any(h.get("strategy_type") != "ai_prompt" for h in buy_strat_list)
        has_ai = any(h.get("strategy_type") == "ai_prompt" for h in buy_strat_list)
        sell_conflicts = sell_by_code.get(code) or []

        # 维度2：历史回测质量（取前 3 个量化命中策略）
        bt_returns: list[float] = []
        bt_win_rates: list[float] = []
        bt_dds: list[float] = []
        if len(bars) >= 35:
            quant_hits = [h for h in buy_strat_list if h.get("strategy_type") != "ai_prompt"]
            for qh in quant_hits[:3]:
                sid = str(qh["strategy_id"])
                try:
                    if sid in strategy_library.STRATEGY_MAP:
                        ev = strategy_library.evaluate_strategy(bars, sid)
                    elif sid in strategy_library.PRESET_COMPOSITE_MAP:
                        ev = strategy_library.evaluate_composite(bars, strategy_library.PRESET_COMPOSITE_MAP[sid])
                    else:
                        continue
                    bt = strategy_library.run_backtest_on_bars(bars, ev, is_etf=etf, period="1d", execution_timing="next_open", t_plus_1=True)
                    m = bt.get("metrics") or {}
                    bt_returns.append(_safe_float(m.get("total_return_pct")))
                    bt_win_rates.append(_safe_float(m.get("win_rate_pct")))
                    bt_dds.append(_safe_float(m.get("max_drawdown_pct")))
                except Exception:
                    continue
        avg_bt_return = round(sum(bt_returns) / len(bt_returns), 2) if bt_returns else 0.0
        avg_bt_win_rate = round(sum(bt_win_rates) / len(bt_win_rates), 1) if bt_win_rates else 0.0
        avg_bt_dd = round(sum(bt_dds) / len(bt_dds), 2) if bt_dds else 0.0

        # 维度3：量价与趋势位置
        pct_1d = _safe_float((sc or {}).get("pct_1d"), _safe_float(sample.get("pct")))
        pct_5d = 0.0
        above_ma20 = False
        ma20_slope_up = False
        vol_ratio_5d = 1.0
        amount_yi = 0.0
        if bars:
            closes = [_safe_float(b.get("close")) for b in bars]
            vols = [_safe_float(b.get("volume")) for b in bars]
            if len(closes) >= 6 and closes[-6] > 0:
                pct_5d = round((closes[-1] - closes[-6]) / closes[-6] * 100.0, 2)
            if len(closes) >= 20:
                ma20 = sum(closes[-20:]) / 20.0
                above_ma20 = closes[-1] >= ma20
                if len(closes) >= 25:
                    ma20_prev = sum(closes[-25:-5]) / 20.0
                    ma20_slope_up = ma20 >= ma20_prev
            if len(vols) >= 6:
                v5 = sum(vols[-6:-1]) / 5.0
                if v5 > 0:
                    vol_ratio_5d = round(vols[-1] / v5, 2)
            last_amt = _safe_float(bars[-1].get("amount"))
            if last_amt > 0:
                amount_yi = round(last_amt / 1e8, 2)
            elif price > 0 and vols[-1] > 0:
                # 兜底估算：成交量若为手(100股)
                amount_yi = round(price * vols[-1] * 100.0 / 1e8, 2)

        # 初算交叉验证分（满分 100）
        score_res = min(35.0, len(buy_strat_list) * 9.0 + len(categories) * 3.0 + (8.0 if (has_quant and has_ai) else 0.0))
        score_res -= min(18.0, len(sell_conflicts) * 4.5)
        score_bt = 0.0
        if bt_returns:
            score_bt = max(0.0, min(25.0, (avg_bt_win_rate / 100.0) * 14.0 + (11.0 if avg_bt_return > 15 else (7.0 if avg_bt_return > 0 else 2.0))))
        else:
            score_bt = 10.0
        score_trend = (10.0 if above_ma20 else 3.0) + (5.0 if ma20_slope_up else 1.0) + (5.0 if 1.1 <= vol_ratio_5d <= 3.5 else 2.5)
        prelim_score = round(max(0.0, min(80.0, score_res + score_bt + score_trend)), 1)

        candidates.append(
            {
                "code": code,
                "name": name,
                "is_etf": etf,
                "price": round(price, 3 if etf else 2),
                "pct_1d": pct_1d,
                "pct_5d": pct_5d,
                "above_ma20": above_ma20,
                "ma20_slope_up": ma20_slope_up,
                "vol_ratio_5d": vol_ratio_5d,
                "amount_yi": amount_yi,
                "buy_strategy_count": len(buy_strat_list),
                "buy_strategies": [
                    {
                        "id": h["strategy_id"],
                        "name": h["strategy_name"],
                        "type": h["strategy_type"],
                        "category": h["category"],
                        "signal_time": h["signal_time"],
                        "reason": h["reason"],
                    }
                    for h in buy_strat_list
                ],
                "primary_strategy_id": next(
                    (h["strategy_id"] for h in buy_strat_list if h.get("strategy_type") != "ai_prompt"),
                    buy_strat_list[0]["strategy_id"],
                ),
                "categories": categories,
                "quant_ai_resonance": bool(has_quant and has_ai),
                "sell_conflict_count": len(sell_conflicts),
                "avg_bt_return_pct": avg_bt_return,
                "avg_bt_win_rate_pct": avg_bt_win_rate,
                "avg_bt_max_dd_pct": avg_bt_dd,
                "fundamental": {
                    "grade": "unknown",
                    "inflection_label": "待核",
                    "pe_ttm": None,
                    "pb": None,
                    "roe": None,
                    "red_flags": [],
                    "yellow_flags": [],
                    "green_highlights": [],
                },
                "cv_score": prelim_score,
                "cv_grade": "C 观察",
                "cv_dimensions": {
                    "resonance": round(max(0.0, score_res), 1),
                    "backtest": round(score_bt, 1),
                    "trend": round(score_trend, 1),
                    "fundamental": 10.0,
                },
            }
        )

    candidates.sort(key=lambda x: (-x["cv_score"], -x["buy_strategy_count"], x["sell_conflict_count"]))

    # 维度4：对前 25 只并发采集基本面/财务风险提示
    top_for_audit = candidates[:25]
    if top_for_audit:
        def _audit(cand: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            res = _safe(lambda: buyer_intel.fetch_stock_buyer_audit(db, cand["code"], force_refresh=False), {})
            return cand["code"], res

        audit_map: dict[str, dict[str, Any]] = {}
        total_aud = len(top_for_audit)
        done_aud = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            aud_futs = [ex.submit(_audit, cand) for cand in top_for_audit]
            for fut in as_completed(aud_futs):
                c, aud = fut.result()
                done_aud += 1
                if isinstance(aud, dict) and aud.get("ok"):
                    audit_map[c] = aud
                if progress_cb and (done_aud == total_aud or done_aud % 3 == 0):
                    pct = 54 + int(10 * done_aud / max(1, total_aud))
                    progress_cb(pct, f"第二步基本面核验：{done_aud}/{total_aud} 只")

        for cand in candidates:
            aud = audit_map.get(cand["code"])
            score_fund = 10.0
            if aud:
                val = aud.get("valuation") or {}
                q0 = (aud.get("quarters") or [{}])[0] if aud.get("quarters") else {}
                red_f = list(aud.get("red_flags") or [])
                yel_f = list(aud.get("yellow_flags") or [])
                grn_h = list(aud.get("green_highlights") or [])
                grade = str(aud.get("grade") or "pass")
                cand["fundamental"] = {
                    "grade": grade,
                    "inflection_label": str(aud.get("inflection_label") or aud.get("verdict_label") or "数据待补"),
                    "pe_ttm": val.get("pe_ttm") if val.get("pe_ttm") is not None else aud.get("pe_ttm"),
                    "pb": val.get("pb") if val.get("pb") is not None else aud.get("pb"),
                    "roe": q0.get("roe") if isinstance(q0, dict) else None,
                    "red_flags": red_f,
                    "yellow_flags": yel_f,
                    "green_highlights": grn_h,
                }
                if grade == "pass":
                    score_fund = min(20.0, 14.0 + len(grn_h) * 2.0)
                elif grade == "warn":
                    score_fund = 9.0
                elif grade == "danger":
                    score_fund = 2.0
                score_fund = max(0.0, score_fund - len(red_f) * 3.0)
            cand["cv_dimensions"]["fundamental"] = round(score_fund, 1)
            total_cv = (
                cand["cv_dimensions"]["resonance"]
                + cand["cv_dimensions"]["backtest"]
                + cand["cv_dimensions"]["trend"]
                + cand["cv_dimensions"]["fundamental"]
            )
            cand["cv_score"] = round(max(0.0, min(100.0, total_cv)), 1)
            cand["cv_grade"] = (
                "A 强共振" if cand["cv_score"] >= 75 else ("B 良好" if cand["cv_score"] >= 55 else "C 观察")
            )

    candidates.sort(key=lambda x: (-x["cv_score"], -x["buy_strategy_count"], x["sell_conflict_count"]))
    summary = {
        "candidates_count": len(candidates),
        "grade_a": sum(1 for x in candidates if x["cv_grade"].startswith("A")),
        "grade_b": sum(1 for x in candidates if x["cv_grade"].startswith("B")),
        "grade_c": sum(1 for x in candidates if x["cv_grade"].startswith("C")),
        "quant_ai_resonance_count": sum(1 for x in candidates if x["quant_ai_resonance"]),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }
    return candidates, summary


# ==================== Step 3: 融合「市场行情」三大模块及全部子页签的 AI 分析 ====================

def _collect_full_market_intel_for_step3(
    db: Database,
    candidate_codes: set[str],
) -> tuple[str, list[dict[str, Any]]]:
    """并发采集「市场行情」三大模块及全部子页签：
    - 行情总览 (desk): overview / watch / boards / fundflow / lhb / hot / notices / policy (8 个子页签)
    - 短线连板 (boards): 近 10 日情绪曲线、昨日涨停溢价、连板梯队
    - 趋势题材 (themes): 主线题材、热度、领涨龙头梯队
    """
    wl_rows = _safe(lambda: db.list_watchlist(), [])

    def _fetch_watch_quotes() -> list[dict[str, Any]]:
        if not wl_rows:
            return []
        secids = [
            f"{'1' if str(w['code']).startswith(('5', '6', '9')) else '0'}.{w['code']}"
            for w in wl_rows[:30]
        ]
        qm = _safe(lambda: market.fetch_batch_quotes(secids, timeout=4), {})
        out = []
        for w in wl_rows[:30]:
            c = str(w["code"])
            q = qm.get(c) or {}
            out.append({
                "code": c,
                "name": str(w.get("name") or q.get("name") or c),
                "price": q.get("price"),
                "pct": q.get("pct"),
                "note": str(w.get("note") or ""),
            })
        return out

    with ThreadPoolExecutor(max_workers=10) as ex:
        f_ov = ex.submit(_safe, lambda: news_review.fetch_market_overview(db, force_refresh=False), {})
        f_mp = ex.submit(_safe, lambda: buyer_intel.fetch_market_macro_pulse(db, force_refresh=False), {})
        f_watch = ex.submit(_fetch_watch_quotes)
        f_radar = ex.submit(_safe, lambda: radar.view(db), {})
        f_ff = ex.submit(_safe, lambda: fund_flow.get_fund_flow_overview(db, refresh=False), {})
        f_lhb = ex.submit(_safe, lambda: lhb.fetch_lhb_daily(refresh=False), {})
        f_hot_s = ex.submit(_safe, lambda: hot_center.fetch_hot_stocks_cn(limit=15, refresh=False), {})
        f_hot_t = ex.submit(_safe, lambda: hot_center.fetch_hot_topics(size=10, refresh=False), {})
        f_hot_ev = ex.submit(_safe, lambda: hot_center.fetch_concept_events(refresh=False), {})
        f_hot_tl = ex.submit(_safe, lambda: hot_center.get_upcoming_timeline_context(days_ahead=7, limit=8), {})
        f_notices = ex.submit(_safe, lambda: notices.fetch_stock_notices(db, scope="all", page=1, page_size=20, refresh=False), {})
        f_policy = ex.submit(_safe, lambda: policy_news.get_policy_news_view(db, scope="market", limit=15, refresh=False), {})
        f_themes = ex.submit(_safe, lambda: theme_radar.build_theme_radar(db, sort_by="1d", limit=12, allow_live=True), {})

        ov = f_ov.result() or {}
        mp = f_mp.result() or {}
        watch_list = f_watch.result() or []
        radar_data = f_radar.result() or {}
        ff = f_ff.result() or {}
        lhb_data = f_lhb.result() or {}
        hot_s = f_hot_s.result() or {}
        hot_t = f_hot_t.result() or {}
        hot_ev = f_hot_ev.result() or {}
        hot_tl = f_hot_tl.result() or {}
        nt_data = f_notices.result() or {}
        pol_data = f_policy.result() or {}
        th_data = f_themes.result() or {}

    manifest: list[dict[str, Any]] = []
    sections: list[str] = [f"## 市场行情全景采样时间：{_now_str()}"]

    def _add_manifest(key: str, module: str, label: str, count: int, digest: str) -> None:
        manifest.append(
            {
                "key": key,
                "module": module,
                "label": label,
                "status": "ok" if count > 0 else "empty",
                "item_count": int(count),
                "digest": digest[:120],
            }
        )

    # 1.1 行情总览 -> overview
    indices = ov.get("indices") or []
    breadth = ov.get("breadth") or {}
    mg = mp.get("margin") or {}
    ef = mp.get("etf_shares") or {}
    ov_lines = []
    for ix in indices[:6]:
        ov_lines.append(f"- {ix.get('name', '')}({ix.get('code', '')}): {ix.get('price', '--')} ({ix.get('pct', '--')}%)")
    if breadth.get("breadth_available"):
        ov_lines.append(f"- 市场广度: 上涨 {breadth.get('up', 0)} / 下跌 {breadth.get('down', 0)} / 平盘 {breadth.get('flat', 0)}")
    top_sec = ov.get("top_sectors") or []
    worst_sec = ov.get("worst_sectors") or []
    if top_sec:
        ov_lines.append("- 领涨板块: " + "、".join(f"{s.get('name')}({_safe_float(s.get('pct')):+.2f}%)" for s in top_sec[:5]))
    if worst_sec:
        ov_lines.append("- 领跌板块: " + "、".join(f"{s.get('name')}({_safe_float(s.get('pct')):+.2f}%)" for s in worst_sec[:5]))
    if mg.get("ok"):
        ov_lines.append(f"- 两融余额({mg.get('date', '')}): {mg.get('balance_yi')}亿 | 净买 {mg.get('net_buy_yi')}亿 | 5日 {mg.get('trend_5d_yi')}亿")
    if ef.get("ok") and ef.get("items"):
        ov_lines.append("- 核心ETF份额: " + "、".join(f"{x.get('name')} {x.get('shares_yi')}亿份" for x in ef["items"][:5]))
    if ov_lines:
        sections.extend(["", "### 【行情总览 · overview】指数 / 广度 / 两融 / ETF 份额", *ov_lines])
    _add_manifest(
        "desk:overview", "行情总览", "行情总览",
        len(indices) + (1 if breadth.get("breadth_available") else 0) + (1 if mg.get("ok") else 0),
        f"{len(indices)} 大指数" + (f" · 涨{breadth.get('up',0)}/跌{breadth.get('down',0)}" if breadth.get("breadth_available") else ""),
    )

    # 1.2 行情总览 -> watch (我的自选)
    if watch_list:
        sections.extend(["", "### 【行情总览 · watch】我的自选实时动态"])
        for w in watch_list[:15]:
            pr = f"{w['price']}" if w.get("price") is not None else "待核"
            pc = f"{_safe_float(w['pct']):+.2f}%" if w.get("pct") is not None else "--"
            nt = f"｜备注:{w['note']}" if w.get("note") else ""
            sections.append(f"- {w['code']} {w['name']}：现价 {pr}（{pc}）{nt}")
    _add_manifest("desk:watch", "行情总览", "我的自选", len(watch_list), f"自选股 {len(watch_list)} 只")

    # 1.3 行情总览 -> boards (涨停与板块)
    r_quotes = radar_data.get("quotes") or []
    r_groups = _safe(lambda: radar.groups(r_quotes), []) if r_quotes else []
    if r_quotes or r_groups:
        sections.extend(["", f"### 【行情总览 · boards】涨停与板块（{radar_data.get('day', '')} · 共 {len(r_quotes)} 只）"])
        if isinstance(r_groups, dict):
            c_grps = r_groups.get("concept") or r_groups.get("概念") or []
            i_grps = r_groups.get("industry") or r_groups.get("行业") or []
            if c_grps:
                sections.append("- 概念涨停排行: " + "、".join(f"{g.get('name')}({g.get('count',0)}只)" for g in c_grps[:8]))
            if i_grps:
                sections.append("- 行业涨停排行: " + "、".join(f"{g.get('name')}({g.get('count',0)}只)" for g in i_grps[:8]))
        elif isinstance(r_groups, list) and r_groups:
            sections.append("- 涨停板块分布: " + "、".join(f"{g.get('name')}({g.get('count',0)}只)" for g in r_groups[:10] if isinstance(g, dict)))
    _add_manifest("desk:boards", "行情总览", "涨停与板块", len(r_quotes), f"涨停池 {len(r_quotes)} 只")

    # 1.4 行情总览 -> fundflow (资金流向)
    ind_b = ff.get("industry") or {}
    con_b = ff.get("concept") or {}
    ind_in = ind_b.get("top_inflow") or ind_b.get("inflow") or ind_b.get("items") or []
    ind_out = ind_b.get("top_outflow") or ind_b.get("outflow") or []
    con_in = con_b.get("top_inflow") or con_b.get("inflow") or con_b.get("items") or []
    con_out = con_b.get("top_outflow") or con_b.get("outflow") or []
    ff_cnt = len(ind_in) + len(con_in)
    if ff_cnt > 0:
        sections.extend(["", f"### 【行情总览 · fundflow】主力资金流向（{ff.get('date', '')}）"])
        if ind_in:
            sections.append("- 行业净流入 Top5: " + "、".join(f"{x.get('name')}({x.get('net_inflow_yi', x.get('main_net_inflow_yi', '--'))}亿)" for x in ind_in[:5]))
        if ind_out:
            sections.append("- 行业净流出 Top5: " + "、".join(f"{x.get('name')}({x.get('net_inflow_yi', x.get('main_net_inflow_yi', '--'))}亿)" for x in ind_out[:5]))
        if con_in:
            sections.append("- 概念净流入 Top5: " + "、".join(f"{x.get('name')}({x.get('net_inflow_yi', x.get('main_net_inflow_yi', '--'))}亿)" for x in con_in[:5]))
        if con_out:
            sections.append("- 概念净流出 Top5: " + "、".join(f"{x.get('name')}({x.get('net_inflow_yi', x.get('main_net_inflow_yi', '--'))}亿)" for x in con_out[:5]))
    _add_manifest("desk:fundflow", "行情总览", "资金流向", ff_cnt, f"行业 {len(ind_in)} / 概念 {len(con_in)}")

    # 1.5 行情总览 -> lhb (龙虎榜)
    lhb_items = lhb_data.get("items") or lhb_data.get("rows") or []
    if lhb_items:
        sections.extend(["", f"### 【行情总览 · lhb】龙虎榜（{lhb_data.get('date', '')} · 共 {len(lhb_items)} 只）"])
        for row in lhb_items[:12]:
            net_v = row.get("net_buy_wan") or row.get("net_amt") or row.get("net_buy") or "--"
            exp = str(row.get("reason") or row.get("explanation") or "")[:40]
            mark = " [候选]" if normalize_code(str(row.get("code") or "")) in candidate_codes else ""
            sections.append(f"- {row.get('code')} {row.get('name')}{mark}｜涨跌 {row.get('pct', '--')}%｜净买 {net_v}｜{exp}")
    _add_manifest("desk:lhb", "行情总览", "龙虎榜", len(lhb_items), f"上榜 {len(lhb_items)} 只")

    # 1.6 行情总览 -> hot (当前热门: 热股 + 话题 + 事件 + 催化日历)
    hs_items = hot_s.get("items") or hot_s.get("stocks") or []
    ht_items = hot_t.get("items") or hot_t.get("topics") or []
    he_items = hot_ev.get("items") or hot_ev.get("events") or []
    tl_items = hot_tl.get("items") or hot_tl.get("events") or []
    hot_total = len(hs_items) + len(ht_items) + len(he_items) + len(tl_items)
    if hot_total > 0:
        sections.extend(["", "### 【行情总览 · hot】当前热门（人气热股 / 热议话题 / 题材事件 / 催化日历）"])
        if hs_items:
            sections.append("- 人气热股: " + "、".join(f"{x.get('name')}({x.get('code')})" for x in hs_items[:10]))
        if ht_items:
            sections.append("- 热议话题: " + "、".join(str(x.get("title") or x.get("name") or "")[:24] for x in ht_items[:8]))
        if he_items:
            sections.append("- 题材事件: " + "；".join(str(x.get("title") or x.get("direction") or "")[:36] for x in he_items[:6]))
        if tl_items:
            sections.append("- 未来 7 日催化: " + "；".join(f"{str(x.get('date',''))[:10]} {str(x.get('title') or x.get('event') or '')[:30]}" for x in tl_items[:6]))
    _add_manifest("desk:hot", "行情总览", "当前热门", hot_total, f"热股{len(hs_items)}/话题{len(ht_items)}/事件{len(he_items)}/日历{len(tl_items)}")

    # 1.7 行情总览 -> notices (公司公告)
    nt_items = nt_data.get("items") or []
    if nt_items:
        sections.extend(["", f"### 【行情总览 · notices】公司公告（共 {len(nt_items)} 条）"])
        # 优先把命中 Step 2 候选股的公告放前面
        matched = [n for n in nt_items if normalize_code(str(n.get("code") or n.get("stock_code") or "")) in candidate_codes]
        others = [n for n in nt_items if n not in matched]
        for n in (matched + others)[:12]:
            tag = " [候选]" if n in matched else ""
            cls_lbl = str((n.get("tag") or {}).get("label") if isinstance(n.get("tag"), dict) else (n.get("category") or ""))
            sections.append(f"- [{cls_lbl}] {n.get('code', n.get('stock_code', ''))} {n.get('name', n.get('stock_name', ''))}{tag}: {str(n.get('title') or '')[:60]}")
    _add_manifest("desk:notices", "行情总览", "公司公告", len(nt_items), f"公告 {len(nt_items)} 条")

    # 1.8 行情总览 -> policy (政策新闻)
    pol_items = pol_data.get("items") or []
    if pol_items:
        sections.extend(["", f"### 【行情总览 · policy】政策新闻（共 {len(pol_items)} 条）"])
        for p in pol_items[:10]:
            secs = "、".join(str(x) for x in (p.get("sectors") or [])[:3])
            sec_s = f"[{secs}] " if secs else ""
            sections.append(f"- ({p.get('dept', p.get('source', ''))}) {sec_s}{str(p.get('title') or '')[:70]}")
    _add_manifest("desk:policy", "行情总览", "政策新闻", len(pol_items), f"政策 {len(pol_items)} 条")

    # 2. 短线连板 (boards)
    em = mp.get("emotion") or {}
    em_days = em.get("days") or em.get("series") or []
    em_latest = em.get("latest") or {}
    ladder_rows = sorted(
        [q for q in r_quotes if int(_safe_float(q.get("height"), 1)) >= 2],
        key=lambda x: -int(_safe_float(x.get("height"), 1)),
    )
    b_cnt = len(em_days) + len(ladder_rows)
    if em_latest or em_days or ladder_rows:
        sections.extend(["", "### 【短线连板 · boards】10 日短线情绪与连板梯队"])
        if em_latest:
            sections.append(
                f"- 最新情绪：涨停 {em_latest.get('limit_up', 0)} 家 · 连板 {em_latest.get('streak', 0)} 家 · 最高 {em_latest.get('max_height', 0)} 板 · 昨日涨停今日溢价 {em_latest.get('yday_premium_pct', '--')}%"
            )
        if em_days:
            tail = em_days[-5:]
            sections.append(
                "- 近5日情绪轨迹：" + " → ".join(
                    f"{str(d.get('date',''))[-5:]}(涨停{d.get('limit_up',0)}/最高{d.get('max_height',0)}板)" for d in tail
                )
            )
        if ladder_rows:
            sections.append(
                "- 当前连板梯队：" + "、".join(
                    f"{q.get('name')}({q.get('code')},{int(_safe_float(q.get('height'),1))}板)" for q in ladder_rows[:12]
                )
            )
    _add_manifest(
        "boards", "短线连板", "短线连板情绪与梯队", b_cnt,
        f"近{len(em_days)}日情绪 · 连板股 {len(ladder_rows)} 只" + (f" · 最高{em_latest.get('max_height',0)}板" if em_latest else ""),
    )

    # 3. 趋势题材 (themes)
    th_items = th_data.get("themes") or th_data.get("items") or []
    if th_items:
        sections.extend(["", f"### 【趋势题材 · themes】主线题材与龙头梯队（Top {min(10, len(th_items))}）"])
        for t in th_items[:10]:
            leaders = t.get("leaders") or t.get("top_stocks") or []
            ldr_s = "、".join(
                f"{l.get('name')}({l.get('pattern') or str(l.get('height', '')) + '板'})" for l in leaders[:4]
            )
            sections.append(
                f"- {t.get('name')}({t.get('kind','')})｜今日涨停 {t.get('today_limit_up',0)} 家 · 5日 {t.get('count_5d',0)} 家 · 主力净额 {_safe_float(t.get('net_inflow_yi')):+.2f}亿 · 龙头：{ldr_s or '待核'}"
            )
    _add_manifest("themes", "趋势题材", "趋势题材与龙头梯队", len(th_items), f"主线题材 {len(th_items)} 个")

    return "\n".join(sections), manifest


def _parse_step3_ai_json(content: str) -> tuple[str, dict[str, Any]]:
    text = str(content or "").strip()
    matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S | re.I))
    parsed: dict[str, Any] = {}
    clean_md = text
    if matches:
        last_m = matches[-1]
        try:
            obj = json.loads(last_m.group(1))
            if isinstance(obj, dict):
                parsed = obj
                clean_md = (text[:last_m.start()] + text[last_m.end():]).strip()
        except Exception:
            pass
    return clean_md, parsed


def _build_single_stock_deep_dossier(
    c: dict[str, Any],
    *,
    bars_cache: dict[str, dict[str, Any]] | None,
    dossier_md: str,
    market_stance: str,
    main_themes: list[str],
    ai_item: dict[str, Any] | None,
) -> str:
    code = str(c.get("code") or "")
    name = str(c.get("name") or code)
    is_etf = bool(c.get("is_etf"))
    bars = ((bars_cache or {}).get(code) or {}).get("bars") or []

    tech_parts = [
        f"现价 {c.get('price')}（1日 {_safe_float(c.get('pct_1d')):+.2f}% / 5日 {_safe_float(c.get('pct_5d')):+.2f}%）",
        f"成交额 {_safe_float(c.get('amount_yi')):.2f}亿｜5日量比 {_safe_float(c.get('vol_ratio_5d'), 1.0):.2f}",
    ]
    if bars:
        closes = [_safe_float(b.get("close")) for b in bars if _safe_float(b.get("close")) > 0]
        highs = [_safe_float(b.get("high")) for b in bars if _safe_float(b.get("high")) > 0]
        lows = [_safe_float(b.get("low")) for b in bars if _safe_float(b.get("low")) > 0]
        if len(closes) >= 21 and closes[-21] > 0:
            pct_20d = (closes[-1] - closes[-21]) / closes[-21] * 100.0
            tech_parts.append(f"20日涨跌 {pct_20d:+.2f}%")
        if len(closes) >= 5:
            ma5 = sum(closes[-5:]) / 5.0
            tech_parts.append(f"MA5 {ma5:.{3 if is_etf else 2}f}")
        if len(closes) >= 10:
            ma10 = sum(closes[-10:]) / 10.0
            tech_parts.append(f"MA10 {ma10:.{3 if is_etf else 2}f}")
        if len(closes) >= 20:
            ma20 = sum(closes[-20:]) / 20.0
            pos_str = "之上" if closes[-1] >= ma20 else "之下"
            tech_parts.append(f"MA20 {ma20:.{3 if is_etf else 2}f}（当前在MA20{pos_str}）")
        if len(highs) >= 20 and len(lows) >= 20:
            h20 = max(highs[-20:])
            l20 = min(lows[-20:])
            tech_parts.append(f"近20日区间 {l20:.{3 if is_etf else 2}f} ~ {h20:.{3 if is_etf else 2}f}")

    dims = c.get("cv_dimensions") or {}
    strat_lines = [
        f"- [{s.get('type', '')}] {s.get('name', '')}：{str(s.get('reason') or '')[:80]}"
        for s in (c.get("buy_strategies") or [])[:6]
    ]
    fund = c.get("fundamental") or {}
    red_s = "、".join(str(x) for x in (fund.get("red_flags") or [])[:4]) or "无"
    yel_s = "、".join(str(x) for x in (fund.get("yellow_flags") or [])[:4]) or "无"
    grn_s = "、".join(str(x) for x in (fund.get("green_highlights") or [])[:4]) or "无"

    matched_intel = []
    for ln in str(dossier_md or "").splitlines():
        if (code and code in ln) or (len(name) >= 2 and name in ln):
            matched_intel.append(ln.strip())
    intel_block = "\n".join(matched_intel[:8]) if matched_intel else "（公开公告/龙虎榜/热门清单中暂未直接提及该标的）"

    ai_hint = ""
    if ai_item:
        ai_hint = f"初评：{ai_item.get('verdict', '观察')}（{ai_item.get('ai_score', 60)}分）｜初评逻辑：{ai_item.get('logic', '')}"

    return "\n".join([
        f"# 标的深度研判：{name}（{code}，{'ETF' if is_etf else 'A股'}）",
        f"- 市场背景：定调【{market_stance}】｜AI 主线题材：{'、'.join(main_themes) if main_themes else '待核'}",
        f"- 行情与均线：{' ｜ '.join(tech_parts)}",
        f"- 交叉验证：总分 {c.get('cv_score')}（{c.get('cv_grade')}）｜共振 {dims.get('resonance', '--')}/35、回测 {dims.get('backtest', '--')}/25、量价 {dims.get('trend', '--')}/20、基本面 {dims.get('fundamental', '--')}/20",
        f"- 历史回测（T+1次日开盘）：均胜率 {c.get('avg_bt_win_rate_pct')}% / 均收益 {c.get('avg_bt_return_pct')}% / 均回撤 {c.get('avg_bt_max_dd_pct')}%｜卖点冲突 {c.get('sell_conflict_count', 0)} 条",
        f"- 命中买入策略：\n" + ("\n".join(strat_lines) or "- 无"),
        f"- 基本面体检：{fund.get('inflection_label', '待核')}｜PE={fund.get('pe_ttm', '待核')} / PB={fund.get('pb', '待核')} / ROE={fund.get('roe', '待核')}",
        f"  - 亮点：{grn_s}｜关注：{yel_s}｜风险：{red_s}",
        f"- 市场情报命中：\n{intel_block}",
        ai_hint,
    ])


def _run_step3_ai_analysis(
    db: Database,
    candidates: list[dict[str, Any]],
    cfg: dict[str, Any],
    *,
    bars_cache: dict[str, dict[str, Any]] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    if progress_cb:
        progress_cb(66, "第三步：正在并发采集「行情总览(8子页签) + 短线连板 + 趋势题材」市场情报…")

    top_n = max(3, min(30, int(cfg["scan"].get("step3_ai_top_n") or 15)))
    target_cands = candidates[:top_n]
    cand_codes = {c["code"] for c in target_cands}

    dossier_md, manifest = _collect_full_market_intel_for_step3(db, cand_codes)
    if progress_cb:
        ok_cnt = sum(1 for m in manifest if m.get("status") == "ok")
        progress_cb(75, f"第三步：已完成 {ok_cnt}/{len(manifest)} 项市场行情子页签采集，正在提交大模型综合分析…")

    if not target_cands:
        return {
            "ai_enabled": False,
            "ai_status": "no_candidates",
            "market_stance": "观望",
            "main_themes": [],
            "report_md": "第二步暂无通过交叉验证的买入信号标的，本次跳过 AI 综合分析。",
            "context_manifest": manifest,
            "model_used": "",
            "items_map": {},
            "deep_reports": {},
            "deep_analyzed_count": 0,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    llm_cfg = db.get_llm_config() or {}
    has_llm = any(isinstance(m, dict) and str(m.get("model") or "").strip() for m in (llm_cfg.get("models") or []))
    if not has_llm:
        return {
            "ai_enabled": False,
            "ai_status": "skipped",
            "market_stance": "待配置模型",
            "main_themes": [],
            "report_md": "未配置 AI 大模型，已完成「行情总览（8 个子页签）+ 短线连板 + 趋势题材」数据采集（见下方清单）。配置模型后即可获得 AI 综合研判。",
            "context_manifest": manifest,
            "model_used": "",
            "items_map": {},
            "deep_reports": {},
            "deep_analyzed_count": 0,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    # 拼装候选池摘要
    cand_lines = [f"## 第二步交叉验证买入信号候选股（Top {len(target_cands)}）"]
    for c in target_cands:
        st_names = "、".join(s["name"] for s in (c.get("buy_strategies") or [])[:5])
        fund = c.get("fundamental") or {}
        pe_s = f"{fund['pe_ttm']}" if fund.get("pe_ttm") is not None else "待核"
        cand_lines.append(
            f"- {c['code']} {c['name']}｜现价 {c['price']}（1日 {c['pct_1d']:+.2f}% / 5日 {c['pct_5d']:+.2f}%）｜"
            f"交叉验证 {c['cv_score']}分({c['cv_grade']})｜共振 {c['buy_strategy_count']} 策略({st_names})｜"
            f"卖点冲突 {c['sell_conflict_count']}｜均胜率 {c['avg_bt_win_rate_pct']}% / 均收益 {c['avg_bt_return_pct']}%｜"
            f"MA20{'之上' if c['above_ma20'] else '之下'}｜成交额 {c['amount_yi']}亿｜PE {pe_s}"
        )

    user_prompt = "\n".join(cand_lines) + "\n\n" + dossier_md
    resp = _safe(
        lambda: llm.call_llm(
            db,
            "smart_pick",
            user_prompt,
            role="deep",
            system_override=_STEP3_SYSTEM_PROMPT,
            max_tokens=3600,
            timeout_limit=150.0,
        ),
        {"ok": False, "error": "LLM 调用异常"},
    )
    if not resp or not resp.get("ok"):
        time.sleep(2.0)
        resp = _safe(
            lambda: llm.call_llm(
                db,
                "smart_pick",
                user_prompt,
                role="deep",
                system_override=_STEP3_SYSTEM_PROMPT,
                max_tokens=3600,
                timeout_limit=150.0,
            ),
            {"ok": False, "error": "LLM 调用异常"},
        )

    if not resp or not resp.get("ok"):
        return {
            "ai_enabled": False,
            "ai_status": "error",
            "market_stance": "待复核",
            "main_themes": [],
            "report_md": f"AI 分析调用失败：{str((resp or {}).get('error') or '未知错误')}",
            "context_manifest": manifest,
            "model_used": str((resp or {}).get("model") or ""),
            "items_map": {},
            "deep_reports": {},
            "deep_analyzed_count": 0,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    clean_md, parsed = _parse_step3_ai_json(str(resp.get("content") or ""))
    market_stance = str(parsed.get("market_stance") or "中性震荡")
    main_themes = [str(x) for x in (parsed.get("main_themes") or [])[:8]]
    items_map: dict[str, dict[str, Any]] = {}
    for it in (parsed.get("items") or []):
        if not isinstance(it, dict):
            continue
        c = normalize_code(str(it.get("code") or ""))
        if len(c) != 6 or not c.isdigit():
            continue
        verdict = str(it.get("verdict") or "观察").strip()
        if verdict not in ("推荐", "观察", "放弃"):
            verdict = "观察"
        items_map[c] = {
            "verdict": verdict,
            "ai_score": max(0.0, min(100.0, _safe_float(it.get("ai_score"), 60.0))),
            "suggested_weight_pct": max(0.0, min(100.0, _safe_float(it.get("suggested_weight_pct"), 0.0))),
            "logic": str(it.get("logic") or "").strip(),
            "risk": str(it.get("risk") or "").strip(),
            "ref_entry": _safe_float(it.get("ref_entry"), 0.0),
            "ref_stop": _safe_float(it.get("ref_stop"), 0.0),
        }

    # Phase 3B：对 Top N 重点候选股并发执行单股深度研判
    deep_top_n = max(0, min(10, int(_safe_float(cfg["scan"].get("step3_deep_top_n"), 5))))
    deep_reports: dict[str, dict[str, Any]] = {}
    if deep_top_n > 0 and target_cands:
        ranked_for_deep = sorted(
            target_cands,
            key=lambda x: (
                1 if (items_map.get(x["code"]) or {}).get("verdict") == "推荐" else 0,
                _safe_float((items_map.get(x["code"]) or {}).get("ai_score"), _safe_float(x.get("cv_score"))),
                _safe_float(x.get("cv_score")),
            ),
            reverse=True,
        )[:deep_top_n]
        deep_n = len(ranked_for_deep)
        if progress_cb:
            progress_cb(85, f"第三步：市场综合研判完成，正在对 Top {deep_n} 只标的逐只深度分析…")

        def _run_one_deep(cand: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
            c_code = cand["code"]
            c_name = cand["name"]
            stk_prompt = _build_single_stock_deep_dossier(
                cand,
                bars_cache=bars_cache,
                dossier_md=dossier_md,
                market_stance=market_stance,
                main_themes=main_themes,
                ai_item=items_map.get(c_code),
            )
            d_resp = _safe(
                lambda: llm.call_llm(
                    db,
                    "smart_pick_stock_deep",
                    stk_prompt,
                    role="deep",
                    system_override=_STEP3_STOCK_DEEP_PROMPT,
                    max_tokens=1000,
                    timeout_limit=60.0,
                ),
                {"ok": False, "error": "调用异常"},
            )
            if d_resp and d_resp.get("ok") and str(d_resp.get("content") or "").strip():
                return c_code, {
                    "code": c_code,
                    "name": c_name,
                    "report_md": str(d_resp.get("content") or "").strip(),
                    "model": str(d_resp.get("model") or resp.get("model") or ""),
                    "ok": True,
                }
            return c_code, None

        done_deep = 0
        with ThreadPoolExecutor(max_workers=min(5, deep_n)) as ex:
            futs = [ex.submit(_run_one_deep, cand) for cand in ranked_for_deep]
            for fut in as_completed(futs):
                c_code, rep = fut.result()
                done_deep += 1
                if rep:
                    deep_reports[c_code] = rep
                if progress_cb:
                    pct = 85 + int(6 * done_deep / max(1, deep_n))
                    progress_cb(pct, f"第三步逐只深度研判：{done_deep}/{deep_n} 只")
    elif progress_cb:
        progress_cb(84, "第三步：AI 综合研判完成，即将进入第四步特殊策略筛选与分仓…")

    return {
        "ai_enabled": True,
        "ai_status": "ok",
        "market_stance": market_stance,
        "main_themes": main_themes,
        "report_md": clean_md,
        "context_manifest": manifest,
        "model_used": str(resp.get("model") or ""),
        "items_map": items_map,
        "deep_reports": deep_reports,
        "deep_analyzed_count": len(deep_reports),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


# ==================== Step 4: 特殊策略筛选 + 实盘/模拟盘双资金方案 ====================

def _compute_dynamic_weight(
    c: dict[str, Any],
    *,
    max_single_pct: float,
) -> tuple[float, str, str]:
    """根据综合分、AI 评级、共振强度、卖点冲突、基本面风险及 AI 建议仓位动态计算单票目标仓位占比。"""
    score = _safe_float(c.get("final_score"), _safe_float(c.get("cv_score"), 50.0))
    verdict = str(c.get("ai_verdict") or "")
    cv_grade = str(c.get("cv_grade") or "")
    hits = int(_safe_float(c.get("buy_strategy_count"), 1))
    conflicts = int(_safe_float(c.get("sell_conflict_count"), 0))
    quant_ai = bool(c.get("quant_ai_resonance"))
    red_flags = list(((c.get("fundamental") or {}).get("red_flags") or []))
    ai_sug_wt = _safe_float(c.get("ai_suggested_weight_pct"), 0.0)

    if score >= 80 and (verdict == "推荐" or cv_grade.startswith("A")):
        base_ratio, tier = 0.90, "核心重仓"
    elif score >= 68:
        base_ratio, tier = 0.65, "标准主仓"
    elif score >= 55:
        base_ratio, tier = 0.42, "轻仓试探"
    else:
        base_ratio, tier = 0.25, "极轻观察"

    reasons = [f"综合{score:.1f}分→{tier}"]
    factor = 1.0
    if quant_ai:
        factor *= 1.15
        reasons.append("量化+AI共振×1.15")
    if hits >= 4:
        factor *= 1.10
        reasons.append(f"{hits}策略共振×1.10")
    if conflicts > 0:
        c_mul = max(0.55, 1.0 - 0.12 * conflicts)
        factor *= c_mul
        reasons.append(f"{conflicts}卖点冲突×{c_mul:.2f}")
    if red_flags:
        factor *= 0.80
        reasons.append("基本面风险×0.80")
    if verdict == "推荐":
        factor *= 1.12
        reasons.append("AI推荐×1.12")
    elif verdict == "观察":
        factor *= 0.85
        reasons.append("AI观察×0.85")

    raw_wt = min(max_single_pct, max(5.0, max_single_pct * base_ratio * factor))
    if ai_sug_wt > 0:
        capped_ai = min(max_single_pct, ai_sug_wt)
        raw_wt = 0.5 * raw_wt + 0.5 * capped_ai
        reasons.append(f"融合AI建议{capped_ai:.1f}%")

    return round(min(max_single_pct, max(5.0, raw_wt)), 2), tier, " · ".join(reasons)


def _is_bond_or_money_etf(code: str, name: str, is_etf: bool) -> bool:
    """识别债券 / 货币 / 短融 / 理财类低波 ETF，避免在默认股票/权益 ETF 选股中占满前排槽位。"""
    c = normalize_code(str(code or ""))
    if not (is_etf or is_etf_code(c)):
        return False
    nm = str(name or "")
    if c.startswith(("511", "551")):
        return True
    return any(k in nm for k in ("债", "货币", "短融", "添益", "日利", "存单", "国开", "政金", "理财"))


def _allocate_for_capital(
    passed: list[dict[str, Any]],
    *,
    total_capital: float,
    available_cash: float,
    max_single_pct: float,
    max_positions: int,
    open_positions_count: int = 0,
    already_held_codes: set[str] | None = None,
    account_label: str = "实盘",
    market_stance: str = "中性震荡",
    etf_exempt_position_limit: bool = True,
    etf_min_score: float = 55.0,
    etf_max_positions: int = 3,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    held = already_held_codes or set()
    remaining_cash = max(0.0, float(available_cash))
    open_slots = max(0, int(max_positions) - int(open_positions_count))
    cap_pct = max(1.0, min(100.0, float(max_single_pct)))

    if "偏多" in str(market_stance):
        exposure_cap_pct = 95.0
    elif "谨慎" in str(market_stance) or "偏空" in str(market_stance):
        exposure_cap_pct = 50.0
    else:
        exposure_cap_pct = 75.0

    cash_pct = max(0.0, remaining_cash / total_capital * 100.0) if total_capital > 0 else 0.0
    batch_cap_pct = min(exposure_cap_pct, cash_pct)
    max_single_budget = min(remaining_cash, total_capital * cap_pct * 1.05 / 100.0) if total_capital > 0 else remaining_cash

    stock_eligible: list[dict[str, Any]] = []
    stock_reserve: list[dict[str, Any]] = []
    etf_eligible: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for c in passed:
        code = c["code"]
        is_etf_item = bool(c.get("is_etf"))
        if code in held:
            skipped.append({"code": code, "name": c["name"], "reason": f"已在{account_label}持仓中"})
            continue
        if str(c.get("ai_verdict") or "") == "放弃":
            skipped.append({"code": code, "name": c["name"], "reason": "AI 评级为放弃，不予配仓"})
            continue
        price = _safe_float(c.get("price"), 0.0)
        if price <= 0:
            skipped.append({"code": code, "name": c["name"], "reason": "缺乏有效价格"})
            continue
        lot_cost = price * 100.0
        wt_pct, tier, sizing_rsn = _compute_dynamic_weight(c, max_single_pct=cap_pct)

        if etf_exempt_position_limit and is_etf_item:
            f_score = _safe_float(c.get("final_score"), _safe_float(c.get("cv_score"), 0.0))
            if etf_min_score > 0 and f_score < etf_min_score:
                skipped.append({
                    "code": code,
                    "name": c["name"],
                    "reason": f"ETF 综合评分 {f_score:.1f} 低于免槽位精选门槛（{etf_min_score:.0f} 分）",
                })
                continue
            if len(etf_eligible) >= max(0, int(etf_max_positions)):
                skipped.append({
                    "code": code,
                    "name": c["name"],
                    "reason": f"达到单批精选 ETF 上限（{int(etf_max_positions)} 只）",
                })
                continue
            if lot_cost > max_single_budget:
                skipped.append({
                    "code": code,
                    "name": c["name"],
                    "reason": f"单手成本 ¥{lot_cost:,.0f} 超出单票/现金预算上限（¥{max_single_budget:,.0f}）",
                })
                continue
            etf_eligible.append({**c, "_target_wt": wt_pct, "_tier": tier, "_sizing_rsn": sizing_rsn + " · ETF不占股票持仓槽位"})
        else:
            # 占用股票槽位前先校验单手成本，避免高价股买不起却占坑
            if lot_cost > max_single_budget:
                skipped.append({
                    "code": code,
                    "name": c["name"],
                    "reason": f"单手成本 ¥{lot_cost:,.0f} 超出单票/现金预算上限（¥{max_single_budget:,.0f}），不占槽位已顺延",
                })
                continue
            item = {**c, "_target_wt": wt_pct, "_tier": tier, "_sizing_rsn": sizing_rsn}
            if len(stock_eligible) < open_slots:
                stock_eligible.append(item)
            else:
                stock_reserve.append(item)

    def _size_one(c: dict[str, Any], target_wt: float) -> tuple[int, float]:
        price = _safe_float(c.get("price"), 0.0)
        target_budget = min(remaining_cash, total_capital * target_wt / 100.0) if total_capital > 0 else 0.0
        lot_cost = price * 100.0
        raw_lots = target_budget / lot_cost if lot_cost > 0 else 0.0
        lots = int(raw_lots)
        # 若距离下一手超过 65%（如 1.92 手）且不超剩余现金及单票上限（允许 5% 整手弹性），向最接近目标仓位的整手取整
        if lots >= 1 and (raw_lots - lots) >= 0.65:
            next_cost = (lots + 1) * lot_cost
            next_wt = (next_cost / total_capital * 100.0) if total_capital > 0 else 0.0
            if next_cost <= remaining_cash and next_wt <= cap_pct * 1.05:
                lots += 1
        elif lots == 0 and raw_lots >= 0.75:
            one_wt = (lot_cost / total_capital * 100.0) if total_capital > 0 else 0.0
            if lot_cost <= remaining_cash and one_wt <= cap_pct * 1.05:
                lots = 1
        return lots, target_budget

    def _build_pick(c: dict[str, Any], lots: int, target_wt: float) -> dict[str, Any]:
        nonlocal remaining_cash
        price = _safe_float(c.get("price"), 0.0)
        shares = lots * 100
        est_cost = round(shares * price, 2)
        remaining_cash = round(remaining_cash - est_cost, 2)
        weight_pct = round(est_cost / total_capital * 100.0, 2) if total_capital > 0 else 0.0
        return {
            "time": c["time"],
            "code": c["code"],
            "name": c["name"],
            "is_etf": c["is_etf"],
            "price": price,
            "pct_1d": c["pct_1d"],
            "pct_5d": c["pct_5d"],
            "suggested_shares": shares,
            "suggested_lots": lots,
            "estimated_cost": est_cost,
            "target_weight_pct": target_wt,
            "weight_pct": weight_pct,
            "position_tier": c["_tier"],
            "sizing_reason": c["_sizing_rsn"],
            "cv_score": c["cv_score"],
            "cv_grade": c["cv_grade"],
            "ai_verdict": c["ai_verdict"],
            "ai_score": c["ai_score"],
            "final_score": c["final_score"],
            "ai_logic": c["ai_logic"],
            "ai_risk": c["ai_risk"],
            "ref_entry": c["ref_entry"],
            "ref_stop": c["ref_stop"],
            "buy_strategy_count": c["buy_strategy_count"],
            "primary_strategy_id": c["primary_strategy_id"],
            "strategies_summary": "、".join(s["name"] for s in (c.get("buy_strategies") or [])[:4]),
        }

    # 第二阶段：股票池先独立归一化并配仓（绝不被 ETF 稀释）
    picks: list[dict[str, Any]] = []
    stock_picked_count = 0
    if stock_eligible and total_capital > 0:
        sum_wt = sum(x["_target_wt"] for x in stock_eligible)
        if sum_wt > batch_cap_pct > 0:
            scale = batch_cap_pct / sum_wt
            for x in stock_eligible:
                x["_target_wt"] = round(x["_target_wt"] * scale, 2)
                x["_sizing_rsn"] += f" · 按「{market_stance}」总仓上限{exposure_cap_pct:.0f}%归一化"

    for c in stock_eligible:
        target_wt = float(c["_target_wt"])
        lots, target_budget = _size_one(c, target_wt)
        if lots < 1:
            lot_cost = _safe_float(c.get("price"), 0.0) * 100.0
            skipped.append({
                "code": c["code"],
                "name": c["name"],
                "reason": f"目标仓位 {target_wt:.1f}%（¥{target_budget:,.0f}）不足买 1 手（¥{lot_cost:,.0f}）",
            })
            # 顺延从替补队列中补足 1 只可买标的
            while stock_reserve and stock_picked_count < open_slots:
                rc = stock_reserve.pop(0)
                rem_pct = (remaining_cash / total_capital * 100.0) if total_capital > 0 else 0.0
                used_wt = sum(p["weight_pct"] for p in picks)
                rc_wt = round(min(float(rc["_target_wt"]), max(0.0, min(batch_cap_pct - used_wt, rem_pct))), 2)
                if rc_wt <= 0:
                    stock_reserve.insert(0, rc)
                    break
                rc_lots, rc_budget = _size_one(rc, rc_wt)
                if rc_lots >= 1:
                    rc["_sizing_rsn"] += " · 高价前排未成交顺延替补"
                    picks.append(_build_pick(rc, rc_lots, rc_wt))
                    stock_picked_count += 1
                    break
                rc_lot_cost = _safe_float(rc.get("price"), 0.0) * 100.0
                skipped.append({
                    "code": rc["code"],
                    "name": rc["name"],
                    "reason": f"替补目标仓位 {rc_wt:.1f}%（¥{rc_budget:,.0f}）不足买 1 手（¥{rc_lot_cost:,.0f}）",
                })
            continue
        picks.append(_build_pick(c, lots, target_wt))
        stock_picked_count += 1

    # 未用到的股票替补候选记入槽位上限
    for rc in stock_reserve:
        skipped.append({
            "code": rc["code"],
            "name": rc["name"],
            "reason": f"达到{account_label}最大{'股票' if etf_exempt_position_limit else ''}持仓槽位上限（{max_positions} 只）",
        })

    # 第三阶段：剩余总仓位/现金预算分配给精选免槽位 ETF
    if etf_eligible and total_capital > 0:
        used_stock_wt = sum(p["weight_pct"] for p in picks)
        rem_cash_pct = (remaining_cash / total_capital * 100.0) if total_capital > 0 else 0.0
        etf_cap_pct = max(0.0, min(batch_cap_pct - used_stock_wt, rem_cash_pct))
        sum_etf_wt = sum(x["_target_wt"] for x in etf_eligible)
        if etf_cap_pct <= 0:
            for x in etf_eligible:
                skipped.append({"code": x["code"], "name": x["name"], "reason": "股票配仓后剩余仓位/现金预算不足"})
        else:
            if sum_etf_wt > etf_cap_pct > 0:
                scale = etf_cap_pct / sum_etf_wt
                for x in etf_eligible:
                    x["_target_wt"] = round(x["_target_wt"] * scale, 2)
                    x["_sizing_rsn"] += f" · 按剩余预算上限{etf_cap_pct:.1f}%归一化"
            for x in etf_eligible:
                target_wt = float(x["_target_wt"])
                lots, target_budget = _size_one(x, target_wt)
                if lots < 1:
                    lot_cost = _safe_float(x.get("price"), 0.0) * 100.0
                    skipped.append({
                        "code": x["code"],
                        "name": x["name"],
                        "reason": f"目标仓位 {target_wt:.1f}%（¥{target_budget:,.0f}）不足买 1 手（¥{lot_cost:,.0f}）",
                    })
                    continue
                picks.append(_build_pick(x, lots, target_wt))
    return picks, skipped


def _run_step4_filter_and_size(
    db: Database,
    candidates: list[dict[str, Any]],
    step3: dict[str, Any],
    cfg: dict[str, Any],
    *,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    if progress_cb:
        progress_cb(88, "第四步：正在执行特殊策略筛选并生成实盘 / 模拟盘分仓方案…")

    now_s = _now_str()
    flt = cfg["special_filters"]
    cap = cfg["capital"]
    ai_ok = bool(step3.get("ai_enabled") and step3.get("ai_status") == "ok")
    items_map = step3.get("items_map") or {}

    passed: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for c in candidates:
        ai_info = items_map.get(c["code"]) or {}
        ai_verdict = str(ai_info.get("verdict") or ("待AI复核" if not ai_ok else "观察"))
        ai_score = _safe_float(ai_info.get("ai_score"), c["cv_score"])
        final_score = round(0.5 * c["cv_score"] + 0.5 * ai_score, 1) if ai_ok else c["cv_score"]
        enriched = {
            **c,
            "time": now_s,
            "ai_verdict": ai_verdict,
            "ai_score": round(ai_score, 1),
            "ai_suggested_weight_pct": _safe_float(ai_info.get("suggested_weight_pct"), 0.0),
            "final_score": final_score,
            "ai_logic": str(ai_info.get("logic") or ""),
            "ai_risk": str(ai_info.get("risk") or ""),
            "ref_entry": _safe_float(ai_info.get("ref_entry"), c["price"]),
            "ref_stop": _safe_float(ai_info.get("ref_stop"), 0.0),
        }

        passed_rules: list[str] = []
        failed_rules: list[str] = []
        nm_up = str(c["name"]).upper()

        if flt.get("exclude_st", True):
            if "ST" in nm_up or "退" in str(c["name"]):
                failed_rules.append("排除 ST/退市风险股")
            else:
                passed_rules.append("非 ST/退市")

        if flt.get("exclude_bond_money_etf", True):
            if _is_bond_or_money_etf(c["code"], c["name"], bool(c.get("is_etf"))):
                failed_rules.append("债券/货币类低波ETF已排除")
            else:
                passed_rules.append("非债基/货币ETF")

        if not bool(c.get("is_etf")):
            cc = str(c["code"])
            if flt.get("exclude_chinext", False) and cc.startswith(("300", "301")):
                failed_rules.append("排除创业板(20cm权限限制)")
            if flt.get("exclude_star", False) and cc.startswith(("688", "689")):
                failed_rules.append("排除科创板(20cm权限限制)")
            if flt.get("exclude_bse", False) and cc.startswith(("8", "4", "92")):
                failed_rules.append("排除北交所(30cm权限限制)")

        if flt.get("no_chase_high_enabled", True):
            max_d = _safe_float(flt.get("max_daily_pct"), 6.0)
            max_5 = _safe_float(flt.get("max_5d_pct"), 18.0)
            if c["pct_1d"] > max_d:
                failed_rules.append(f"不追高：单日涨幅 {c['pct_1d']:+.2f}% > {max_d:.1f}%")
            elif c["pct_5d"] > max_5:
                failed_rules.append(f"不追高：5日涨幅 {c['pct_5d']:+.2f}% > {max_5:.1f}%")
            else:
                passed_rules.append(f"未追高(1日≤{max_d:.1f}%,5日≤{max_5:.1f}%)")

        if flt.get("no_bottom_fish_enabled", False):
            if not c["above_ma20"]:
                failed_rules.append("不抄底：收盘价位于 MA20 下方")
            else:
                passed_rules.append("位于 MA20 之上")

        if flt.get("min_amount_yi_enabled", True):
            min_amt = _safe_float(flt.get("min_amount_yi"), 1.0)
            if c["amount_yi"] > 0 and c["amount_yi"] < min_amt:
                failed_rules.append(f"流动性不足：成交额 {c['amount_yi']:.2f}亿 < {min_amt:.2f}亿")
            else:
                passed_rules.append(f"流动性达标(≥{min_amt:.2f}亿)")

        if flt.get("max_pe_enabled", False):
            pe_val = (c.get("fundamental") or {}).get("pe_ttm")
            max_pe = _safe_float(flt.get("max_pe"), 80.0)
            if pe_val is not None:
                pe_f = _safe_float(pe_val, -1.0)
                if pe_f <= 0 or pe_f > max_pe:
                    failed_rules.append(f"PE(TTM) {pe_f:.1f} 超出范围(0~{max_pe:.0f})")
                else:
                    passed_rules.append(f"PE达标({pe_f:.1f})")

        min_hits = max(1, int(_safe_float(flt.get("min_strategy_hits"), 1)))
        if c["buy_strategy_count"] < min_hits:
            failed_rules.append(f"策略共振不足：{c['buy_strategy_count']} < {min_hits}")
        else:
            passed_rules.append(f"共振 {c['buy_strategy_count']} 策略")

        if flt.get("require_ai_recommend", False) and ai_ok:
            if ai_verdict != "推荐":
                failed_rules.append(f"仅保留 AI 推荐（当前为「{ai_verdict}」）")
            else:
                passed_rules.append("AI 评级推荐")

        enriched["passed_rules"] = passed_rules
        enriched["failed_rules"] = failed_rules
        if failed_rules:
            rejected.append(enriched)
        else:
            passed.append(enriched)

    passed.sort(key=lambda x: (-x["final_score"], -x["buy_strategy_count"], x["sell_conflict_count"]))

    market_stance = str(step3.get("market_stance") or "中性震荡")
    etf_exempt = bool(cap.get("etf_exempt_position_limit", True))
    etf_min_score = _safe_float(cap.get("etf_min_score"), 55.0)
    etf_max_positions = int(_safe_float(cap.get("etf_max_positions"), 3))
    real_cap = _safe_float(cap.get("real_capital"), 100000.0)
    real_picks, real_skipped = _allocate_for_capital(
        passed,
        total_capital=real_cap,
        available_cash=real_cap,
        max_single_pct=_safe_float(cap.get("real_max_single_pct"), 30.0),
        max_positions=int(_safe_float(cap.get("real_max_positions"), 5)),
        account_label="实盘",
        market_stance=market_stance,
        etf_exempt_position_limit=etf_exempt,
        etf_min_score=etf_min_score,
        etf_max_positions=etf_max_positions,
    )

    sim_dash = paper_sim.get_dashboard(db, refresh_quotes=False)
    sim_acc = sim_dash.get("account") or {}
    sim_positions = sim_dash.get("positions") or []
    sim_held = {p["code"] for p in sim_positions}
    sim_open_cnt = sum(1 for p in sim_positions if not p.get("is_etf")) if etf_exempt else len(sim_positions)
    sim_acc_eq = _safe_float(sim_acc.get("total_equity"), 0.0)
    sim_total = sim_acc_eq if sim_acc_eq > 0 else _safe_float(cap.get("sim_capital"), 100000.0)
    sim_cash = _safe_float(sim_acc.get("cash"), sim_total)
    sim_picks, sim_skipped = _allocate_for_capital(
        passed,
        total_capital=sim_total,
        available_cash=sim_cash,
        max_single_pct=_safe_float(cap.get("sim_max_single_pct"), 30.0),
        max_positions=int(_safe_float(cap.get("sim_max_positions"), 5)),
        open_positions_count=sim_open_cnt,
        already_held_codes=sim_held,
        account_label="模拟盘",
        market_stance=market_stance,
        etf_exempt_position_limit=etf_exempt,
        etf_min_score=etf_min_score,
        etf_max_positions=etf_max_positions,
    )

    return {
        "applied_filters": dict(flt),
        "passed_count": len(passed),
        "rejected_count": len(rejected),
        "passed_candidates": passed,
        "rejected_candidates": rejected,
        "real_capital": round(real_cap, 2),
        "real_picks": real_picks,
        "real_skipped": real_skipped,
        "sim_total_equity": round(sim_total, 2),
        "sim_available_cash": round(sim_cash, 2),
        "sim_picks": sim_picks,
        "sim_skipped": sim_skipped,
    }


# ==================== 主流程与持久化 ====================

def run_smart_pick_pipeline(
    db: Database,
    *,
    trigger_source: str = "manual",
    overrides: dict[str, Any] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """同步执行完整 4 步智能选股 + 可选模拟盘自动交易并持久化历史记录。"""
    ensure_tables(db)
    t_all = time.monotonic()
    run_id = f"sp_{cal.now_cn().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
    cfg = get_smart_pick_config(db)
    if overrides and isinstance(overrides, dict):
        cfg = _sanitize_config(_deep_merge(cfg, overrides))

    if progress_cb:
        progress_cb(5, "已进入队列，正在启动第一步策略扫描…")

    with _PIPELINE_RUN_LOCK:
        step1_records, step1_summary, bars_cache = _run_step1(db, cfg, progress_cb=progress_cb)
        step2_cands, step2_summary = _run_step2_cross_validate(db, step1_records, bars_cache, progress_cb=progress_cb)
        step3 = _run_step3_ai_analysis(db, step2_cands, cfg, bars_cache=bars_cache, progress_cb=progress_cb)
        # 在进入第四步配仓与模拟盘联动前刷新最新配置，防止长耗时扫描期间修改资金/风控规则后仍使用旧快照
        if not overrides:
            cfg = get_smart_pick_config(db)
        else:
            latest_cfg = get_smart_pick_config(db)
            if "capital" not in overrides:
                cfg["capital"] = latest_cfg["capital"]
            if "sim_exit_rules" not in overrides:
                cfg["sim_exit_rules"] = latest_cfg["sim_exit_rules"]
        step4 = _run_step4_filter_and_size(db, step2_cands, step3, cfg, progress_cb=progress_cb)

        if cfg["capital"].get("sim_auto_trade", True):
            if progress_cb:
                progress_cb(94, "正在同步纳入实时监控池并校验模拟盘交易…")
            sim_trade_result = paper_sim.auto_trade_from_smart_pick(
                db, step4["sim_picks"], cfg, run_id=run_id, trigger_source=trigger_source,
            )
            sim_trade_result["enabled"] = True
        else:
            enq = paper_sim.enqueue_watch_candidates(
                db, step4["sim_picks"], run_id=run_id, trigger_source=trigger_source,
                max_open_gap_pct=_safe_float(cfg["capital"].get("overnight_max_gap_pct"), 5.0),
            )
            sim_trade_result = {
                "ok": True,
                "enabled": False,
                "enqueued": enq["enqueued_count"],
                "slot_meta": enq.get("slot_meta"),
                "sells": [],
                "buys": [],
                "skipped": [],
                "summary": f"自动交易已关闭，已将 {enq['enqueued_count']} 只选股标的纳入实时监控池（仅监控预警不自动下单）",
            }

    created_at = _now_str()
    elapsed_ms = int((time.monotonic() - t_all) * 1000)
    summary = {
        "id": run_id,
        "created_at": created_at,
        "trigger_source": trigger_source,
        "status": "completed",
        "elapsed_ms": elapsed_ms,
        "universe_label": step1_summary.get("universe_label", ""),
        "total_strategies_run": step1_summary.get("total_strategies_run", 0),
        "step1_buy_count": step1_summary.get("buy_records_count", 0),
        "step1_unique_buy": step1_summary.get("unique_buy_codes_count", 0),
        "step2_candidates": step2_summary.get("candidates_count", 0),
        "step3_ai_status": step3.get("ai_status", ""),
        "step3_market_stance": step3.get("market_stance", ""),
        "step3_ai_recommended": sum(1 for v in (step3.get("items_map") or {}).values() if v.get("verdict") == "推荐"),
        "step3_manifest_ok": sum(1 for m in (step3.get("context_manifest") or []) if m.get("status") == "ok"),
        "step3_manifest_total": len(step3.get("context_manifest") or []),
        "step3_deep_count": int(step3.get("deep_analyzed_count") or 0),
        "step4_passed": step4.get("passed_count", 0),
        "step4_rejected": step4.get("rejected_count", 0),
        "real_picks_count": len(step4.get("real_picks") or []),
        "sim_picks_count": len(step4.get("sim_picks") or []),
        "sim_buys_count": len(sim_trade_result.get("buys") or []),
        "sim_sells_count": len(sim_trade_result.get("sells") or []),
    }
    payload = {
        "id": run_id,
        "created_at": created_at,
        "trigger_source": trigger_source,
        "config_snapshot": cfg,
        "summary": summary,
        "step1": {"summary": step1_summary, "records": step1_records[:1500]},
        "step2": {"summary": step2_summary, "candidates": step2_cands},
        "step3": {k: v for k, v in step3.items() if k != "items_map"},
        "step4": step4,
        "sim_trade_result": sim_trade_result,
    }
    with db.transaction(immediate=True):
        db._conn.execute(
            """
            INSERT INTO smart_pick_runs(id, created_at, trigger_source, status, summary_json, payload_json)
            VALUES (?, ?, ?, 'completed', ?, ?)
            """,
            (
                run_id, created_at, trigger_source,
                json.dumps(summary, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False),
            ),
        )
    paper_sim.append_audit_log(
        db, "smart_pick", "SMART_PICK_RUN_COMPLETED",
        {
            "run_id": run_id,
            "trigger_source": trigger_source,
            "summary": summary,
            "real_picks": [
                {"code": p["code"], "name": p["name"], "price": p["price"], "shares": p["suggested_shares"], "weight_pct": p["weight_pct"], "strategy": p.get("primary_strategy_id", "")}
                for p in (step4.get("real_picks") or [])
            ],
            "sim_picks": [
                {"code": p["code"], "name": p["name"], "price": p["price"], "shares": p["suggested_shares"], "weight_pct": p["weight_pct"], "strategy": p.get("primary_strategy_id", "")}
                for p in (step4.get("sim_picks") or [])
            ],
            "sim_trade_summary": sim_trade_result.get("summary", ""),
        },
    )
    if progress_cb:
        progress_cb(100, "智能选股四步流水线全部完成")
    return {"ok": True, "run": payload}


def _persist_job_state(db: Database, job: dict[str, Any]) -> None:
    try:
        with db.transaction(immediate=True):
            db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (JOBS_KV_KEY, json.dumps(job, ensure_ascii=False)),
            )
    except Exception:
        pass


def get_active_smart_pick_job(db: Database | None = None) -> dict[str, Any] | None:
    """返回内存中正在运行的智能选股任务；若无且库内残留 running（服务重启），自动标记为 interrupted。"""
    with _JOBS_LOCK:
        running = [dict(j) for j in _JOBS.values() if j.get("status") == "running"]
    if running:
        running.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)
        return running[0]
    if db is not None:
        try:
            saved = db.read_state(JOBS_KV_KEY)
            if isinstance(saved, dict) and saved.get("status") == "running":
                saved = dict(saved)
                saved["status"] = "interrupted"
                saved["message"] = "服务重启导致上次选股任务中断，请重新执行"
                saved["finished_at"] = _now_str()
                saved["updated_at"] = saved["finished_at"]
                _persist_job_state(db, saved)
        except Exception:
            pass
    return None


def start_smart_pick_job(
    db: Database,
    *,
    trigger_source: str = "manual",
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_tables(db)
    now_s = _now_str()
    with _JOBS_LOCK:
        running = [j for j in _JOBS.values() if j.get("status") == "running"]
        if running:
            running.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)
            return {"ok": True, "already_running": True, **dict(running[0])}

        job_id = f"spj_{uuid4().hex[:10]}"
        job_obj = {
            "job_id": job_id,
            "trigger_source": trigger_source,
            "status": "running",
            "progress": 3,
            "message": "正在启动智能选股四步流水线…",
            "started_at": now_s,
            "updated_at": now_s,
            "finished_at": "",
            "run_id": "",
            "error": "",
        }
        _JOBS[job_id] = job_obj
        job_snapshot = dict(job_obj)

    _persist_job_state(db, job_snapshot)

    def _on_progress(pct: int, msg: str) -> None:
        snap = None
        with _JOBS_LOCK:
            j = _JOBS.get(job_id)
            if j:
                j["progress"] = pct
                j["message"] = msg
                j["updated_at"] = _now_str()
                snap = dict(j)
        if snap is not None:
            _persist_job_state(db, snap)

    def _worker() -> None:
        try:
            res = run_smart_pick_pipeline(
                db,
                trigger_source=trigger_source,
                overrides=overrides,
                progress_cb=_on_progress,
            )
            run_id = str((res.get("run") or {}).get("id") or "")
            done_s = _now_str()
            snap = None
            with _JOBS_LOCK:
                j = _JOBS.get(job_id)
                if j:
                    j["status"] = "completed"
                    j["progress"] = 100
                    j["message"] = "智能选股四步流水线执行完成"
                    j["run_id"] = run_id
                    j["finished_at"] = done_s
                    j["updated_at"] = done_s
                    snap = dict(j)
            if snap is not None:
                _persist_job_state(db, snap)
        except Exception as exc:
            err_s = _now_str()
            snap = None
            with _JOBS_LOCK:
                j = _JOBS.get(job_id)
                if j:
                    j["status"] = "error"
                    j["error"] = str(exc)
                    j["message"] = f"执行失败：{exc}"
                    j["finished_at"] = err_s
                    j["updated_at"] = err_s
                    snap = dict(j)
            if snap is not None:
                _persist_job_state(db, snap)

    th = threading.Thread(target=_worker, name=f"smart-pick-{job_id}", daemon=True)
    th.start()
    return {"ok": True, "already_running": False, **job_snapshot}


def get_smart_pick_job(job_id: str, db: Database | None = None) -> dict[str, Any]:
    jid = str(job_id or "")
    if jid == "active":
        return {"ok": True, "job": get_active_smart_pick_job(db)}
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j:
            return {"ok": True, **dict(j)}
    if db is not None:
        try:
            saved = db.read_state(JOBS_KV_KEY)
            if isinstance(saved, dict) and str(saved.get("job_id") or "") == jid:
                saved = dict(saved)
                if saved.get("status") == "running":
                    saved["status"] = "interrupted"
                    saved["message"] = "服务重启导致上次选股任务中断，请重新执行"
                    saved["finished_at"] = _now_str()
                    saved["updated_at"] = saved["finished_at"]
                    _persist_job_state(db, saved)
                return {"ok": True, **saved}
        except Exception:
            pass
    return {"ok": False, "error": "未找到该任务"}


def list_smart_pick_runs(db: Database, *, limit: int = 30) -> dict[str, Any]:
    ensure_tables(db)
    safe_lim = max(1, min(int(limit or 30), 200))
    rows = db._conn.execute(
        "SELECT id, created_at, trigger_source, status, summary_json FROM smart_pick_runs ORDER BY created_at DESC LIMIT ?",
        (safe_lim,),
    ).fetchall()
    items = []
    for r in rows:
        try:
            s = json.loads(str(r["summary_json"] or "{}"))
        except Exception:
            s = {}
        items.append(
            {
                "id": str(r["id"]),
                "created_at": str(r["created_at"]),
                "trigger_source": str(r["trigger_source"]),
                "status": str(r["status"]),
                **s,
            }
        )
    return {"ok": True, "count": len(items), "items": items, "active_job": get_active_smart_pick_job(db)}


def get_smart_pick_run(db: Database, run_id: str) -> dict[str, Any]:
    ensure_tables(db)
    row = db._conn.execute(
        "SELECT payload_json FROM smart_pick_runs WHERE id = ?",
        (str(run_id or ""),),
    ).fetchone()
    if not row:
        return {"ok": False, "error": "未找到该选股记录"}
    try:
        payload = json.loads(str(row["payload_json"] or "{}"))
    except Exception:
        return {"ok": False, "error": "选股记录解析失败"}
    return {"ok": True, "run": payload}


def delete_smart_pick_run(db: Database, run_id: str) -> dict[str, Any]:
    ensure_tables(db)
    with db.transaction(immediate=True):
        cur = db._conn.execute("DELETE FROM smart_pick_runs WHERE id = ?", (str(run_id or ""),))
        deleted = int(cur.rowcount or 0)
    if not deleted:
        return {"ok": False, "error": "未找到该选股记录"}
    return {"ok": True, "deleted": deleted, "message": "已删除该条选股记录"}
