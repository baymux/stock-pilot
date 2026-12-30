# -*- coding: utf-8 -*-
from __future__ import annotations

"""智能选股定时触发 + 盘中双轨实时监控守护线程：
- 智能选股定时扫描：按交易日与配置时间点异步启动四步流水线（同日时段去重、前端可见实时进度，不阻塞盘中盯盘）。
- 盘中双轨实时监控：开盘连续竞价时段（09:30-11:30 / 13:00-14:57）高频盯盘，
  对「选股未买监控池」检测实时买入信号并按动态仓位买入，对「已买持仓」实时监控止盈/止损/移动回撤/卖点。
"""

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


def _build_trigger_entries(timer_cfg: dict[str, Any]) -> list[tuple[str, str, str]]:
    """返回 [(time_str, slot_key, slot_label), ...]，兼容旧版仅配置 run_times 的情况。"""
    if timer_cfg.get("_legacy_run_times"):
        return [(rt, "", "") for rt in sorted(timer_cfg.get("run_times") or [])]
    slots = timer_cfg.get("session_slots")
    if isinstance(slots, list) and slots:
        entries: list[tuple[str, str, str]] = []
        seen_t: set[str] = set()
        for s in slots:
            if not isinstance(s, dict) or not s.get("enabled"):
                continue
            rt = str(s.get("time") or "").strip()
            if _hm_to_minutes(rt) is not None and rt not in seen_t:
                seen_t.add(rt)
                entries.append((rt, str(s.get("key") or ""), str(s.get("label") or "")))
        for ct in (timer_cfg.get("custom_times") or []):
            rt = str(ct).strip()
            if _hm_to_minutes(rt) is not None and rt not in seen_t:
                seen_t.add(rt)
                entries.append((rt, "", "自定义"))
        entries.sort(key=lambda x: x[0])
        if entries:
            return entries
    return [(rt, "", "") for rt in sorted(timer_cfg.get("run_times") or [])]


def compute_next_run_hint(timer_cfg: dict[str, Any], now: datetime | None = None) -> str:
    if not timer_cfg.get("enabled"):
        return "已关闭"
    entries = _build_trigger_entries(timer_cfg)
    if not entries:
        return "未设置触发时间"
    t = now or cal.now_cn()
    cur_min = t.hour * 60 + t.minute
    td_only = bool(timer_cfg.get("trading_days_only", True))
    is_td = cal.is_trading_day(t.date())
    if not td_only or is_td:
        for rt, _sk, slbl in entries:
            m = _hm_to_minutes(rt)
            if m is not None and m > cur_min:
                return f"今日 {rt}" + (f"（{slbl}）" if slbl else "")
    first_rt, _sk, first_lbl = entries[0]
    return f"下一{'交易日' if td_only else '日'} {first_rt}" + (f"（{first_lbl}）" if first_lbl else "")


class SmartPickTimer:
    """后台轻量级定时与盘中实时监控守护线程，使用 Event 控制优雅停止。"""

    def __init__(self, db: Database, *, poll_interval_sec: float = 10.0):
        self.db = db
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_watch_ts: float = 0.0
        self._last_run_at: str = ""
        self._last_watch_at: str = ""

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
        return {"fired_slots": [], "last_run_at": "", "last_watch_at": ""}

    def _save_state(self, state: dict[str, Any]) -> None:
        slots = list(state.get("fired_slots") or [])[-80:]
        state["fired_slots"] = slots
        with self.db.transaction(immediate=True):
            self.db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (TIMER_STATE_KEY, json.dumps(state, ensure_ascii=False)),
            )

    def check_once(
        self,
        *,
        now: datetime | None = None,
        runner: Any = None,
        watch_runner: Any = None,
    ) -> dict[str, Any]:
        """单次检查：供后台循环与单元测试直接调用。"""
        cfg = smart_pick.get_smart_pick_config(self.db)
        cap_cfg = cfg.get("capital") or {}
        tcfg = cfg.get("timer") or {}
        t = now or cal.now_cn()
        today_s = t.strftime("%Y-%m-%d")
        cur_min = t.hour * 60 + t.minute
        result: dict[str, Any] = {"ran_pick": False, "slot": "", "ran_watch": False}

        state = self._read_state()

        # 1. 智能选股定时触发（需开启 timer.enabled，允许 0~2 分钟窗口并按日期+时间去重）
        if tcfg.get("enabled") and (not tcfg.get("trading_days_only", True) or cal.is_trading_day(t.date())):
            fired = set(str(x) for x in (state.get("fired_slots") or []))
            for rt, slot_key, _slot_lbl in _build_trigger_entries(tcfg):
                target_min = _hm_to_minutes(rt)
                if target_min is None:
                    continue
                slot_key_dedup = f"{today_s}:{slot_key}:{rt}" if slot_key else f"{today_s}:{rt}"
                if slot_key_dedup in fired:
                    continue
                if 0 <= (cur_min - target_min) <= 2:
                    fired.add(slot_key_dedup)
                    state["fired_slots"] = sorted(fired)
                    state["last_run_at"] = t.strftime("%Y-%m-%d %H:%M:%S")
                    self._last_run_at = state["last_run_at"]
                    self._save_state(state)
                    src = f"timer:{slot_key}:{rt}" if slot_key else f"timer:{rt}"
                    run_fn = runner or smart_pick.start_smart_pick_job
                    job_res = run_fn(self.db, trigger_source=src)
                    result["ran_pick"] = True
                    result["slot"] = rt
                    result["slot_key"] = slot_key
                    if isinstance(job_res, dict) and job_res.get("job_id"):
                        result["job_id"] = str(job_res["job_id"])
                    break

        # 2. 盘中双轨实时监控（只要开了自动交易+实时监控且处于 A 股开盘时段即持续监控，不依赖定时选股开关）
        watch_on = bool(cap_cfg.get("sim_auto_trade", True)) and bool(cap_cfg.get("sim_realtime_watch", True))
        watch_interval_sec = max(0, int(tcfg.get("watch_interval_sec") or 30))
        if watch_on and watch_interval_sec > 0 and cal.is_cn_trading_time(t):
            paper_sim.ensure_tables(self.db)
            pos_cnt = int(self.db._conn.execute("SELECT COUNT(*) FROM sim_positions").fetchone()[0] or 0)
            watch_cnt = int(self.db._conn.execute("SELECT COUNT(*) FROM sim_watch_queue WHERE status = 'WATCHING'").fetchone()[0] or 0)
            if pos_cnt > 0 or watch_cnt > 0:
                now_ts = time.monotonic()
                if self._last_watch_ts <= 0 or (now_ts - self._last_watch_ts) >= watch_interval_sec:
                    self._last_watch_ts = now_ts
                    self._last_watch_at = t.strftime("%Y-%m-%d %H:%M:%S")
                    state["last_watch_at"] = self._last_watch_at
                    self._save_state(state)
                    w_fn = watch_runner or paper_sim.run_realtime_watch_tick
                    w_fn(self.db, cfg, now=t)
                    result["ran_watch"] = True

        return result

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_interval_sec):
            try:
                self.check_once()
            except Exception:
                pass

    def get_status(self) -> dict[str, Any]:
        cfg = smart_pick.get_smart_pick_config(self.db)
        cap_cfg = cfg.get("capital") or {}
        tcfg = cfg.get("timer") or {}
        state = self._read_state()
        sess = paper_sim.get_market_session_state()
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "enabled": bool(tcfg.get("enabled", False)),
            "trading_days_only": bool(tcfg.get("trading_days_only", True)),
            "run_times": list(tcfg.get("run_times") or []),
            "watch_enabled": bool(cap_cfg.get("sim_auto_trade", True)) and bool(cap_cfg.get("sim_realtime_watch", True)),
            "watch_interval_sec": int(tcfg.get("watch_interval_sec") or 30),
            "in_trading_session": sess["in_trading_session"],
            "phase_label": sess["phase_label"],
            "next_run_hint": compute_next_run_hint(tcfg),
            "last_run_at": self._last_run_at or str(state.get("last_run_at") or ""),
            "last_watch_at": self._last_watch_at or str(state.get("last_watch_at") or ""),
        }
