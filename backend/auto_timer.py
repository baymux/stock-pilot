# -*- coding: utf-8 -*-
from __future__ import annotations

"""智能选股与模拟盘定时自动运行守护线程（可启停、交易日过滤、同日时段去重、盘中自动卖出检查）。"""

from datetime import datetime
import json
import threading
import time
from typing import Any

from . import calendar_cn as cal, paper_sim, smart_pick
from .db import Database

TIMER_STATE_KEY = "smart_pick:timer_state"


def _hm_to_minutes(hm: str) -> int | None:
    try:
        parts = str(hm).strip().split(":")
        if len(parts) != 2:
            return None
        hh, mm = int(parts[0]), int(parts[1])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
    except Exception:
        pass
    return None


def compute_next_run_hint(timer_cfg: dict[str, Any], now: datetime | None = None) -> str:
    if not timer_cfg.get("enabled"):
        return "已关闭"
    run_times = list(timer_cfg.get("run_times") or [])
    if not run_times:
        return "未设置触发时间"
    t = now or cal.now_cn()
    cur_min = t.hour * 60 + t.minute
    td_only = bool(timer_cfg.get("trading_days_only", True))
    is_td = cal.is_trading_day(t.date())
    if not td_only or is_td:
        for rt in sorted(run_times):
            m = _hm_to_minutes(rt)
            if m is not None and m > cur_min:
                return f"今日 {rt}"
    return f"下一{'交易日' if td_only else '日'} {sorted(run_times)[0]}"


class SmartPickTimer:
    """后台轻量级定时触发器，使用 Event 控制优雅停止。"""

    def __init__(self, db: Database, *, poll_interval_sec: float = 20.0):
        self.db = db
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_exit_check_ts: float = 0.0
        self._last_run_at: str = ""
        self._last_exit_check_at: str = ""

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="smart-pick-timer",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        th = self._thread
        if th and th.is_alive():
            th.join(timeout=timeout)

    def _read_state(self) -> dict[str, Any]:
        raw = self.db.read_state(TIMER_STATE_KEY)
        if isinstance(raw, dict):
            return dict(raw)
        return {"fired_slots": [], "last_run_at": "", "last_exit_check_at": ""}

    def _save_state(self, state: dict[str, Any]) -> None:
        slots = list(state.get("fired_slots") or [])[-80:]
        state["fired_slots"] = slots
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (TIMER_STATE_KEY, json.dumps(state, ensure_ascii=False)),
            )

    def check_once(self, *, now: datetime | None = None, runner: Any = None, exit_checker: Any = None) -> dict[str, Any]:
        """单次检查：供后台循环与单元测试直接调用。"""
        cfg = smart_pick.get_smart_pick_config(self.db)
        tcfg = cfg.get("timer") or {}
        t = now or cal.now_cn()
        today_s = t.strftime("%Y-%m-%d")
        cur_min = t.hour * 60 + t.minute
        result: dict[str, Any] = {"ran_pick": False, "slot": "", "ran_exit_check": False}

        if not tcfg.get("enabled"):
            return result
        if tcfg.get("trading_days_only", True) and not cal.is_trading_day(t.date()):
            return result

        state = self._read_state()
        fired = set(str(x) for x in (state.get("fired_slots") or []))

        # 1. 智能选股定时触发（允许 0~2 分钟窗口并按日期+时间去重）
        for rt in (tcfg.get("run_times") or []):
            target_min = _hm_to_minutes(rt)
            if target_min is None:
                continue
            slot_key = f"{today_s}:{rt}"
            if slot_key in fired:
                continue
            if 0 <= (cur_min - target_min) <= 2:
                fired.add(slot_key)
                state["fired_slots"] = sorted(fired)
                state["last_run_at"] = t.strftime("%Y-%m-%d %H:%M:%S")
                self._last_run_at = state["last_run_at"]
                self._save_state(state)
                run_fn = runner or smart_pick.run_smart_pick_pipeline
                run_fn(self.db, trigger_source=f"timer:{rt}")
                result["ran_pick"] = True
                result["slot"] = rt
                break

        # 2. 盘中模拟盘自动卖出检查
        interval_min = int(tcfg.get("auto_sell_check_interval_min") or 0)
        if cfg["capital"].get("sim_auto_trade", True) and interval_min > 0 and cal.market_open(t):
            now_ts = time.monotonic()
            if self._last_exit_check_ts <= 0 or (now_ts - self._last_exit_check_ts) >= interval_min * 60:
                self._last_exit_check_ts = now_ts
                self._last_exit_check_at = t.strftime("%Y-%m-%d %H:%M:%S")
                state["last_exit_check_at"] = self._last_exit_check_at
                self._save_state(state)
                chk_fn = exit_checker or paper_sim.check_positions_for_auto_sell
                chk_fn(
                    self.db,
                    cfg.get("sim_exit_rules") or {},
                    enforce_t1=bool(cfg["capital"].get("sim_enforce_t1", True)),
                )
                result["ran_exit_check"] = True

        return result

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_interval_sec):
            try:
                self.check_once()
            except Exception:
                pass

    def get_status(self) -> dict[str, Any]:
        cfg = smart_pick.get_smart_pick_config(self.db)
        tcfg = cfg.get("timer") or {}
        state = self._read_state()
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "enabled": bool(tcfg.get("enabled", False)),
            "trading_days_only": bool(tcfg.get("trading_days_only", True)),
            "run_times": list(tcfg.get("run_times") or []),
            "auto_sell_check_interval_min": int(tcfg.get("auto_sell_check_interval_min") or 0),
            "next_run_hint": compute_next_run_hint(tcfg),
            "last_run_at": self._last_run_at or str(state.get("last_run_at") or ""),
            "last_exit_check_at": self._last_exit_check_at or str(state.get("last_exit_check_at") or ""),
        }
