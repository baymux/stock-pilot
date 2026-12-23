# -*- coding: utf-8 -*-
from __future__ import annotations

"""后台静默持仓巡检器（借鉴 Vibe-Trading：平时规则 0 Token 盯盘，触发止损/止盈/异动才告警推送）。"""

import threading
import time
from datetime import datetime
from typing import Any

from .datasources import send_webhook_notification
from .market import is_stale_quote
from .strategy import evaluate_holding_coach


def is_cn_trading_time(dt: datetime | None = None) -> bool:
    """判断当前是否处于 A 股连续竞价交易时段（含前后 5 分钟缓冲）。"""
    now = dt or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 100 + now.minute
    return (925 <= hm <= 1135) or (1255 <= hm <= 1505)


class HoldingMonitor:
    """守护线程：交易时段每 N 秒用纯规则检查全部持仓（零 Token），异常时记录告警并可选推送飞书/企微/钉钉。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_checkup: dict[str, Any] | None = None
        self._last_alert_push: dict[str, float] = {}  # key -> timestamp (30分钟去重)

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
        budget = float(risk_cfg.get("usable_budget", 0) or 0)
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
                if is_stale_quote(ana):
                    raise RuntimeError("行情为旧缓存/过期数据")
                coach = evaluate_holding_coach(h, ana, usable_budget=budget, risk_cfg=risk_cfg)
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
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "badge": "⚠️ 行情异常",
                        "headline": f"行情拉取失败或过期（{err_txt}），盈亏与风控未知，请手工核对。",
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
            }
            items.append(row)

            # 判定是否需要告警
            reason_tag = ""
            if coach["coach_action"] in ("STOP_LOSS", "TAKE_PROFIT", "TRIM_HALF", "ADD_POSITION"):
                reason_tag = coach["coach_badge"]
            elif coach.get("suggest_raise_be"):
                reason_tag = "🛡 可抬保本止损"
            elif abs(last_pct) >= 3.0:
                reason_tag = f"⚡ 盘中异动 {last_pct:+.2f}%"

            if reason_tag:
                alerts.append(
                    {
                        "key": f"{h['source_kind']}:{h['code']}:{coach['coach_action']}",
                        "code": h["code"],
                        "name": h["name"],
                        "source_kind": h["source_kind"],
                        "badge": reason_tag,
                        "headline": coach["coach_headline"],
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
        if push_webhook:
            ds_cfg = self.ctx.db.get_datasource_config()
            if str(ds_cfg.get("notify_webhook_url") or "").strip():
                should_push = True
                fresh_keys: list[str] = []
                if only_new_alerts:
                    ts_now = time.time()
                    fresh = [a for a in alerts if ts_now - self._last_alert_push.get(a["key"], 0) >= 1800]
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
                    if pushed and fresh_keys:
                        done_ts = time.time()
                        for k in fresh_keys:
                            self._last_alert_push[k] = done_ts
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
