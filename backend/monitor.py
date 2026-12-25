# -*- coding: utf-8 -*-
from __future__ import annotations

"""后台静默持仓巡检器（借鉴 Vibe-Trading：平时规则 0 Token 盯盘，触发止损/止盈/异动才告警推送）。"""

import threading
from .events import record_risks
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
        self._radar_thread = None
        self._last_checkup: dict[str, Any] | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="HoldingMonitor", daemon=True)
        self._thread.start()
        if not self._radar_thread or not self._radar_thread.is_alive():
            self._radar_thread = threading.Thread(target=self._radar_loop, name="RadarMonitor", daemon=True)
            self._radar_thread.start()

    def stop(self) -> None:
        self._stop_evt.set()

    def _radar_loop(self) -> None:
        # 单独串行调度，不在持仓、资讯或全市场抓取的工作队列里等候。
        from . import schedules, calendar_cn as cal
        while not self._stop_evt.is_set():
            delay = 5
            try:
                now = cal.now_cn()
                schedules.radar_heartbeat(now)
                job = schedules.policy(self.ctx.db.get_risk_config(), "radar", now)
                if job["state"] == "waiting":
                    ticket = self.ctx.db.read_state("timer:radar")
                    due = ticket.get("started", 0) + job["interval"]
                    if ticket.get("day") != str(now.date()) or due <= now.timestamp():
                        if schedules.market_open(now):
                            schedules.local_tick(self.ctx, "radar")
                        else:
                            schedules.radar_auction_tick(self.ctx)
                        self._stop_evt.wait(.1)
                        continue
                    delay = min(5, max(.05, due-now.timestamp()))
                elif job["state"] == "closed":
                    if schedules.radar_close_due(self.ctx.db.read_state("timer:radar:close"), now):
                        schedules.radar_close_tick(self.ctx)
                    delay = min(5, 60-now.second-now.microsecond/1e6)
            except Exception as exc:
                schedules.radar_heartbeat(cal.now_cn(), type(exc).__name__)
            self._stop_evt.wait(max(.05, delay))

    def _loop(self) -> None:
        from .operations import observe
        from . import schedules
        from concurrent.futures import ThreadPoolExecutor
        import time
        pending = {}
        observed = 0
        fault = ""
        if self._stop_evt.wait(20):
            return
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="local") as pool:
            while not self._stop_evt.is_set():
                try:
                    for key in ("monitor", "watch", "analysis", "recap", "watch_auto", "breadth", "sector", "selection"):
                        if key in pending:
                            if not pending[key].done():
                                continue
                            fault = pending.pop(key).result() or fault
                        pending[key] = pool.submit(schedules.local_tick, self.ctx, key)
                    if time.monotonic() - observed >= 60 or fault:
                        observe(self.ctx.db, fault)
                        observed, fault = time.monotonic(), ""
                except Exception as exc:
                    fault = type(exc).__name__
                self._stop_evt.wait(5)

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
            if h.get("account_type", "real") == "real":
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

        failed = set()
        checked = {}
        for h in all_holdings:
            identity = f"{h['source_kind']}:{h['code']}:{h.get('position_id') or h.get('id') or cur_paper_session}"
            try:
                ana = self.ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                # H09：盘中巡检采用严格 is_executable_quote，拦截昨日收盘价与滞后行情
                qf = evaluate_quote_freshness(ana)
                exec_ok, exec_reason = is_executable_quote(ana)
                if not exec_ok or qf["state"] in ("unknown", "delayed", "missing", "stale", "historical"):
                    raise RuntimeError(exec_reason or qf.get("reason") or "行情为旧缓存/过期或非当日数据")
                # H10：后台巡检独立记录有效峰值，保证不开持仓页也能给出一致止盈建议
                lp_now = float((ana.get("decision") or {}).get("last_price") or 0.0)
                if qf.get("quote_time", "") < self.ctx.db.read_state("holding_evidence").get(identity, ""):
                    failed.add(identity)
                    items.append(dict(h, quote_freshness=qf, coach_badge="忽略乱序报价", coach_action="UNKNOWN"))
                    continue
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
                failed.add(identity)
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
                        "key": identity + ":v1:DATA_ERR", "holding": identity,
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
            checked[identity] = row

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
                rule = coach["coach_action"]
                if ev_type == "RISK_ALERT":
                    rule = "RAISE_BE" if coach.get("suggest_raise_be") else ("MOVE_UP" if last_pct >= 0 else "MOVE_DOWN")
                alerts.append(
                    {
                        "key": identity + ":v1:" + rule, "holding": identity,
                        "event_type": ev_type,
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "db_source_kind": "real" if h["source_kind"] == "实盘" else "paper",
                        "rule_name": rule,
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
        config = self.ctx.db.get_datasource_config()
        channel = (config.get("notify_type") or "webhook") if push_webhook and config.get("notify_webhook_url") else ""
        due = record_risks(self.ctx.db, alerts, checked, failed, now_s, channel, only_new_alerts)
        if not channel:
            push_msg = "仅本地记录"
        elif due or (not only_new_alerts and not alerts):
            if only_new_alerts:
                summary_text = "\n".join([f"持仓提醒（{now_s}）"] + [
                    f"• [{a['source_kind']}] {a['name']}({a['code']}) {a['badge']}：{a['headline']}" for a in due])
            try:
                result = send_webhook_notification(self.ctx.db, "持仓体检简报", summary_text)
                pushed = result.get("ok") is True
                push_msg = result.get("message") or result.get("error") or ("" if pushed else "投递未确认")
            except Exception:
                push_msg = "投递失败，等待下轮重试"
            for a in due:
                self.ctx.db.finish_delivery(a["event_id"], channel, pushed, push_msg)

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
