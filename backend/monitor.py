# -*- coding: utf-8 -*-
from __future__ import annotations

"""后台静默持仓巡检器（借鉴 Vibe-Trading：平时规则 0 Token 盯盘，触发止损/止盈/异动才告警推送）。"""

import threading
import time
from datetime import datetime
from typing import Any

from .calendar_cn import is_cn_trading_time
from .datasources import send_webhook_notification
from .market import evaluate_quote_freshness, is_executable_quote, is_stale_quote
from .strategy import evaluate_holding_coach


class HoldingMonitor:
    """守护线程：交易时段每 N 秒用纯规则检查全部持仓（零 Token），异常时记录告警并可选推送飞书/企微/钉钉。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_checkup: dict[str, Any] | None = None
        self._last_alert_push: dict[str, float] = {}  # key -> timestamp (30分钟去重)
        self._active_alert_keys: set[str] = set()  # H12：当前持续触发态 key，恢复后自动清除允许再触发
        self._ever_recovered_keys: set[str] = set()  # v2.1：已触发并恢复过的 key，再触发记为 RE_TRIGGER

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="HoldingMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()

    def _loop(self) -> None:
        # 启动后稍等 20 秒，避免抢占首屏启动速度
        if self._stop_evt.wait(20):
            return
        while not self._stop_evt.is_set():
            cfg = self.ctx.db.get_risk_config()
            interval = max(60, int(cfg.get("monitor_interval_sec") or 180))
            if bool(cfg.get("monitor_enabled", True)) and is_cn_trading_time():
                try:
                    self.run_checkup(push_webhook=True, only_new_alerts=True)
                except Exception:
                    pass
            if self._stop_evt.wait(interval):
                break

    def get_status(self) -> dict[str, Any]:
        cfg = self.ctx.db.get_risk_config()
        with self._lock:
            return {
                "enabled": bool(cfg.get("monitor_enabled", True)),
                "interval_sec": max(60, int(cfg.get("monitor_interval_sec") or 180)),
                "in_trading_time": is_cn_trading_time(),
                "last_checkup": self._last_checkup,
            }

    def run_checkup(self, push_webhook: bool = False, only_new_alerts: bool = False) -> dict[str, Any]:
        """立刻执行一轮全持仓体检（实盘自记 + 模拟盘），0 Token 消耗。"""
        risk_cfg = self.ctx.db.get_risk_config()
        real_acc = self.ctx.db.get_real_account()
        paper_acc = self.ctx.db.get_account()
        real_cash = max(0.0, float(real_acc.get("cash") or 0.0))
        paper_cash = max(0.0, float(paper_acc.get("cash") or 0.0))
        cur_paper_session = int(paper_acc.get("session_id") or 1)
        real_rows = self.ctx.db.list_holdings(status="open")
        paper_rows = self.ctx.db.list_positions()

        all_holdings: list[dict[str, Any]] = []
        for h in real_rows:
            all_holdings.append({**h, "source_kind": "实盘"})
        for p in paper_rows:
            all_holdings.append(
                {
                    "id": None,
                    "code": p["code"],
                    "name": p["name"],
                    "is_etf": bool(p["is_etf"]),
                    "qty": int(p["qty"]),
                    "avg_cost": float(p["avg_cost"]),
                    "stop_loss": float(p["stop_loss"]),
                    "peak_price": float(p["peak_price"]),
                    "position_id": str(p.get("position_id") or ""),
                    "source_kind": "模拟",
                }
            )

        items: list[dict[str, Any]] = []
        failed_items: list[dict[str, Any]] = []
        alerts: list[dict[str, Any]] = []
        total_pnl = 0.0
        expected_count = len(all_holdings)

        for h in all_holdings:
            try:
                ana = self.ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                # H09：盘中巡检采用严格 is_executable_quote，拦截昨日收盘价与滞后行情
                qf = evaluate_quote_freshness(ana)
                exec_ok, exec_reason = is_executable_quote(ana)
                if not exec_ok:
                    raise RuntimeError(exec_reason or qf.get("reason") or "行情为旧缓存/过期或非当日数据")
                # H10：后台巡检独立记录有效峰值，保证不开持仓页也能给出一致止盈建议
                lp_now = float((ana.get("decision") or {}).get("last_price") or 0.0)
                if lp_now > float(h.get("peak_price") or 0.0):
                    if h["source_kind"] == "实盘" and h.get("id"):
                        self.ctx.db.update_holding_stop_loss(
                            int(h["id"]), float(h.get("stop_loss") or 0.0), peak_price=lp_now
                        )
                    elif h["source_kind"] == "模拟":
                        self.ctx.db.update_position_peak_if_session(
                            h["code"], lp_now, cur_paper_session, expected_position_id=h.get("position_id") or None
                        )
                    h["peak_price"] = lp_now
                # H03：按真实持仓来源传入对应账户可用现金（budget_known=True）
                h_budget = real_cash if h["source_kind"] == "实盘" else paper_cash
                coach = evaluate_holding_coach(h, ana, usable_budget=h_budget, risk_cfg=risk_cfg, budget_known=True)
                last_pct = float(ana["decision"].get("last_pct") or 0.0)
            except Exception as exc:
                err_txt = str(exc) or "拉取失败"
                failed_items.append(
                    {
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "error": err_txt,
                    }
                )
                alerts.append(
                    {
                        "key": f"{h['source_kind']}:{h['code']}:DATA_ERR",
                        "event_type": "DATA_ERROR",
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "db_source_kind": "real" if h["source_kind"] == "实盘" else "paper",
                        "rule_name": "quote_check",
                        "severity": "warn",
                        "badge": "⚠️ 行情异常",
                        "headline": f"行情拉取失败或过期（{err_txt}），盈亏与风控未知，请手工核对。",
                        "price": None,
                        "ref_price": float(h.get("stop_loss") or 0.0),
                        "peak_price": float(h.get("peak_price") or 0.0),
                        "quote_time": "",
                        "net_pnl": None,
                        "net_pnl_pct": None,
                    }
                )
                continue
            total_pnl += float(coach["net_pnl"])
            row = {
                "code": h["code"],
                "name": h["name"],
                "source_kind": h["source_kind"],
                "qty": h["qty"],
                "last_price": coach["last_price"],
                "last_pct": last_pct,
                "net_pnl": coach["net_pnl"],
                "net_pnl_pct": coach["net_pnl_pct"],
                "coach_action": coach["coach_action"],
                "coach_badge": coach["coach_badge"],
                "coach_pill": coach["coach_pill"],
                "coach_headline": coach["coach_headline"],
                "fee_warning": coach.get("fee_warning", ""),
                "suggest_raise_be": bool(coach.get("suggest_raise_be")),
                "quote_freshness": qf,
            }
            items.append(row)

            # 判定是否需要告警
            reason_tag = ""
            ev_type = "RISK_ALERT"
            ev_sev = "warn"
            if coach["coach_action"] in ("STOP_LOSS", "TAKE_PROFIT", "TRIM_HALF"):
                reason_tag = coach["coach_badge"]
                ev_type = "SELL_SIGNAL"
                ev_sev = "high" if coach["coach_action"] == "STOP_LOSS" else "warn"
            elif coach["coach_action"] == "ADD_POSITION":
                reason_tag = coach["coach_badge"]
                ev_type = "BUY_SIGNAL"
                ev_sev = "info"
            elif coach.get("suggest_raise_be"):
                reason_tag = "🛡 可抬保本止损"
                ev_type = "RISK_ALERT"
                ev_sev = "info"
            elif abs(last_pct) >= 3.0:
                reason_tag = f"⚡ 盘中异动 {last_pct:+.2f}%"
                ev_type = "RISK_ALERT"
                ev_sev = "warn"

            if reason_tag:
                alerts.append(
                    {
                        "key": f"{h['source_kind']}:{h['code']}:{coach['coach_action']}",
                        "event_type": ev_type,
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "db_source_kind": "real" if h["source_kind"] == "实盘" else "paper",
                        "rule_name": str(coach["coach_action"]),
                        "severity": ev_sev,
                        "badge": reason_tag,
                        "headline": coach["coach_headline"],
                        "price": coach["last_price"],
                        "ref_price": float(coach.get("stop_loss") or h.get("stop_loss") or 0.0),
                        "peak_price": float(h.get("peak_price") or 0.0),
                        "quote_time": str(qf.get("quote_time") or qf.get("price_date") or ""),
                        "net_pnl": coach["net_pnl"],
                        "net_pnl_pct": coach["net_pnl_pct"],
                    }
                )

        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pnl_part = f"已核验净盈亏 {total_pnl:+.2f} 元" if not failed_items else f"已核验净盈亏 {total_pnl:+.2f} 元（另有 {len(failed_items)} 只盈亏未知）"
        lines = [
            f"体检时间：{now_s}（应查 {expected_count} 只，成功 {len(items)} 只，失败 {len(failed_items)} 只，{pnl_part}）",
        ]
        if failed_items:
            lines.append("⚠️ 数据异常提醒：以下持仓未获取到有效最新行情，无法确认是否触发止损/止盈，请尽快核对！")
            for f in failed_items:
                lines.append(f"• [{f['source_kind']}] {f['name']}({f['code']}) 行情异常：{f['error']}")
        if alerts:
            lines.append("需要关注的信号：")
            for a in alerts:
                lines.append(f"• [{a['source_kind']}] {a['name']}({a['code']}) {a['badge']}：{a['headline']}")
        elif expected_count == 0:
            lines.append("当前暂无持仓需要巡检。")
        else:
            lines.append("✅ 已检查的持仓暂未触发卖出/止损/异动规则。")

        summary_text = "\n".join(lines)
        pushed = False
        push_msg = ""
        current_alert_keys = {a["key"] for a in alerts}
        # H12 & v2.1：行情恢复正常、不再触发的旧 key 立即复位并记录可再触发周期
        with self._lock:
            recovered_keys = self._active_alert_keys - current_alert_keys
            for rk in recovered_keys:
                self._active_alert_keys.discard(rk)
                self._last_alert_push.pop(rk, None)
                self._ever_recovered_keys.add(rk)
            re_triggered_keys = {a["key"] for a in alerts if a["key"] in self._ever_recovered_keys and a["key"] not in self._active_alert_keys}
            new_event_alerts = [a for a in alerts if a["key"] not in self._active_alert_keys]

        # v2.1：先持久化事件到 SQLite alert_events，仅在 webhook 返回 ok=True 后标记 delivered=1
        event_ids_by_key: dict[str, int] = {}
        for a in new_event_alerts:
            orig_type = str(a.get("event_type") or "RISK_ALERT")
            is_re = a["key"] in re_triggered_keys
            try:
                ev_id = self.ctx.db.add_alert_event(
                    event_type="RE_TRIGGER" if is_re else orig_type,
                    source_kind=str(a.get("db_source_kind") or "system"),
                    code=str(a.get("code") or ""),
                    name=str(a.get("name") or ""),
                    rule_name=str(a.get("rule_name") or ""),
                    severity=str(a.get("severity") or "warn"),
                    state="triggered",
                    price=a.get("price"),
                    ref_price=a.get("ref_price"),
                    peak_price=a.get("peak_price"),
                    quote_time=str(a.get("quote_time") or ""),
                    title=f"{'🔁 恢复后再触发 · ' if is_re else ''}{a.get('badge') or orig_type}",
                    detail=str(a.get("headline") or ""),
                    delivered=False,
                    meta={"original_event_type": orig_type, "re_triggered": is_re},
                )
                event_ids_by_key[a["key"]] = ev_id
            except Exception:
                pass

        if push_webhook:
            ds_cfg = self.ctx.db.get_datasource_config()
            if str(ds_cfg.get("notify_webhook_url") or "").strip():
                should_push = True
                fresh_keys: list[str] = []
                if only_new_alerts:
                    ts_now = time.time()
                    with self._lock:
                        fresh = [
                            a for a in alerts
                            if (a["key"] not in self._active_alert_keys)
                            or (ts_now - self._last_alert_push.get(a["key"], 0) >= 1800)
                        ]
                    if not fresh:
                        should_push = False
                    else:
                        fresh_keys = [a["key"] for a in fresh]
                        lines = [f"交易时段异常提醒（{now_s}）"] + [
                            f"• [{a['source_kind']}] {a['name']}({a['code']}) {a['badge']}：{a['headline']}" for a in fresh
                        ]
                        summary_text = "\n".join(lines)
                if should_push:
                    pr = send_webhook_notification(self.ctx.db, "持仓体检简报", summary_text)
                    pushed = bool(pr.get("ok"))
                    push_msg = pr.get("message") or pr.get("error") or ""
                    if pushed:
                        done_ts = time.time()
                        keys_to_mark = fresh_keys or list(current_alert_keys)
                        with self._lock:
                            for k in keys_to_mark:
                                self._last_alert_push[k] = done_ts
                                self._active_alert_keys.add(k)
                                self._ever_recovered_keys.discard(k)
                        for k in keys_to_mark:
                            ev_id = event_ids_by_key.get(k)
                            if ev_id:
                                try:
                                    self.ctx.db.mark_alert_event_delivered(ev_id, True)
                                except Exception:
                                    pass
            else:
                push_msg = "尚未配置群机器人 Webhook，仅在页面内展示简报。"

        report = {
            "checked_at": now_s,
            "total_holdings": len(items),
            "expected_holdings": expected_count,
            "checked_holdings": len(items),
            "failed_holdings": len(failed_items),
            "failed_items": failed_items,
            "total_net_pnl": round(total_pnl, 2),
            "alert_count": len(alerts),
            "alerts": alerts,
            "items": items,
            "summary_text": summary_text,
            "pushed": pushed,
            "push_msg": push_msg,
        }
        with self._lock:
            self._last_checkup = report
        return report
