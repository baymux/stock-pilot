# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v1.2 自动交易托管引擎 + 同花顺云条件单参数卡生成器。

核心原则：
  1. 默认安全：auto_pilot_enabled=False、broker_mode='paper'，绝不未经确认发起实盘委托。
  2. 全程过 5 道硬风控保险丝：一键急停、单票仓位、单笔金额、单日亏损熔断、防重复冷却。
  3. 条件单守护：每 30 秒在 A 股交易时段检查 BUY_LIMIT / STOP_LOSS / TRAIL_PROFIT 条件单。
  4. 同花顺云条件单参数卡：根据实盘持仓与绿灯精选，生成大同（ETF免5）/ 国信精准参数卡，一键复制去手机设置，盘中不用盯盘。
"""

import threading
import time
from datetime import datetime
from typing import Any, Callable

from .config import BROKER_FEE_PRESETS, calc_fee, normalize_code, resolve_fee_rates
from .datasources import send_webhook_notification
from .db import today_str
from .monitor import is_cn_trading_time
from .recommender import screen_recommendations


def _fmt_price(val: float, is_etf: bool) -> str:
    return f"{float(val):.3f}" if is_etf else f"{float(val):.2f}"


class AutoTradeEngine:
    """后台自动交易托管守护线程（支持模拟盘全自动演练 + QMT 桥接实盘）。"""

    CONDITION_CHECK_SEC = 30

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_strategy_ts: float = 0.0
        self._last_run_at: str = ""
        self._last_run_summary: str = ""
        self._last_actions: list[dict[str, Any]] = []

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="AutoTradeEngine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()

    def _active_broker(self, cfg: dict[str, Any]) -> tuple[str, Any]:
        mode = str(cfg.get("broker_mode") or "paper").lower()
        if mode == "qmt" and str(cfg.get("qmt_bridge_url") or "").strip():
            return "qmt", self.ctx.qmt
        return "paper", self.ctx.paper

    def _loop(self) -> None:
        if self._stop_evt.wait(15):
            return
        while not self._stop_evt.is_set():
            try:
                cfg = self.ctx.db.get_risk_config()
                if (
                    bool(cfg.get("auto_pilot_enabled", False))
                    and not bool(cfg.get("emergency_stop", False))
                    and is_cn_trading_time()
                ):
                    now_ts = time.time()
                    strat_interval = max(60, int(cfg.get("auto_interval_sec") or 300))
                    run_strategy = (now_ts - self._last_strategy_ts) >= strat_interval
                    self.run_tick(include_strategy=run_strategy)
                    if run_strategy:
                        self._last_strategy_ts = now_ts
            except Exception as exc:
                self.ctx.db.add_autotrade_log(event="ERROR", detail=f"自动托管循环异常：{exc}")
            if self._stop_evt.wait(self.CONDITION_CHECK_SEC):
                break

    def auto_unlock_t1_if_new_day(self) -> bool:
        """若模拟盘日期落后于真实自然日且今天是工作日，自动解锁 T+1 锁仓。"""
        acc = self.ctx.db.get_account()
        today = today_str()
        if str(acc.get("sim_date") or "") < today and datetime.now().weekday() < 5:
            self.ctx.db.update_account(float(acc["cash"]), sim_date=today)
            self.ctx.db.unlock_all_positions()
            self.ctx.db.add_autotrade_log(
                event="UNLOCK",
                mode="paper",
                detail=f"进入新交易日 {today}，已自动解锁模拟盘所有 T+1 锁仓份额。",
            )
            return True
        return False

    def _notify(self, title: str, text: str) -> None:
        try:
            ds_cfg = self.ctx.db.get_datasource_config()
            if bool(ds_cfg.get("notify_enabled")) and str(ds_cfg.get("notify_webhook_url") or "").strip():
                send_webhook_notification(self.ctx.db, title, text)
        except Exception:
            pass

    def _attach_protection_orders(self, *, code: str, name: str, is_etf: bool, qty: int, entry_price: float, stop_loss: float, cfg: dict[str, Any]) -> None:
        """自动买入成交后，自动挂载硬止损与回落止盈条件单（幂等：同标的已有 active 止损单则跳过）。"""
        if not bool(cfg.get("auto_attach_conditions", True)):
            return
        existing = [
            o for o in self.ctx.db.list_condition_orders(status="active", limit=100)
            if o["code"] == code
        ]
        prec = 3 if is_etf else 2
        if not any(o["order_type"] == "STOP_LOSS" for o in existing):
            default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
            sl = float(stop_loss) if stop_loss > 0 else round(entry_price * (1.0 - default_sl_pct), prec)
            self.ctx.db.add_condition_order(
                {
                    "code": code,
                    "name": name,
                    "is_etf": is_etf,
                    "order_type": "STOP_LOSS",
                    "side": "SELL",
                    "trigger_price": sl,
                    "qty": qty,
                    "stop_loss": sl,
                    "note": "自动买入后自动挂载的硬止损单",
                    "source": "auto_attach",
                }
            )
        if not any(o["order_type"] == "TRAIL_PROFIT" for o in existing):
            trail_pct = max(0.8, round(float(cfg.get("min_take_profit_pct", 1.0)) * 0.8, 2))
            self.ctx.db.add_condition_order(
                {
                    "code": code,
                    "name": name,
                    "is_etf": is_etf,
                    "order_type": "TRAIL_PROFIT",
                    "side": "SELL",
                    "trigger_price": round(entry_price * (1.0 + max(0.012, float(cfg.get("min_take_profit_pct", 1.0)) / 100.0)), prec),
                    "trail_pct": trail_pct,
                    "peak_price": entry_price,
                    "qty": qty,
                    "note": f"达标盈利后从高点回落 {trail_pct}% 自动落袋",
                    "source": "auto_attach",
                }
            )

    def _check_condition_orders(
        self,
        *,
        cfg: dict[str, Any],
        mode: str,
        broker: Any,
        analyze_fn: Callable[[str], dict[str, Any]],
        price_map: dict[str, float],
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        active_orders = self.ctx.db.list_condition_orders(status="active", limit=100)
        if not active_orders:
            return actions

        for co in active_orders:
            code = normalize_code(co["code"])
            try:
                ana = analyze_fn(code)
                price = float(ana["decision"]["last_price"])
                price_map[code] = price
            except Exception as exc:
                self.ctx.db.update_condition_order(co["id"], {"result_msg": f"行情拉取失败：{exc}"})
                continue

            is_etf = bool(co.get("is_etf") or ana.get("is_etf"))
            otype = str(co["order_type"]).upper()
            trigger_p = float(co.get("trigger_price") or 0.0)
            peak_p = max(float(co.get("peak_price") or 0.0), price)
            trail_pct = float(co.get("trail_pct") or 0.0)
            qty = max(100, (int(co.get("qty") or 100) // 100) * 100)

            self.ctx.db.update_condition_order(co["id"], {"last_price": price, "peak_price": peak_p})

            triggered = False
            reason = ""
            side = str(co.get("side") or "SELL").upper()
            strategy_action = "SELL" if side == "SELL" else "BUY"

            if otype == "BUY_LIMIT":
                side = "BUY"
                strategy_action = str(ana["decision"].get("action") or "BUY")
                if trigger_p > 0 and price <= trigger_p:
                    triggered = True
                    reason = f"条件买入触发：现价 ¥{_fmt_price(price, is_etf)} ≤ 目标 ¥{_fmt_price(trigger_p, is_etf)}"
            elif otype == "STOP_LOSS":
                side = "SELL"
                strategy_action = "SELL"
                if trigger_p > 0 and price <= trigger_p:
                    triggered = True
                    reason = f"硬止损触发：现价 ¥{_fmt_price(price, is_etf)} ≤ 止损 ¥{_fmt_price(trigger_p, is_etf)}"
            elif otype == "TRAIL_PROFIT":
                side = "SELL"
                strategy_action = "SELL"
                # 只有现价曾站上激活价（trigger_price）且从最高点回落 ≥ trail_pct% 时触发
                if peak_p >= trigger_p > 0 and trail_pct > 0:
                    drop_pct = (peak_p - price) / peak_p * 100.0
                    if drop_pct >= trail_pct:
                        triggered = True
                        reason = (
                            f"回落止盈触发：最高 ¥{_fmt_price(peak_p, is_etf)} 回落 {drop_pct:.2f}%"
                            f"（≥ {trail_pct:.2f}%），落袋锁定利润"
                        )

            if not triggered:
                continue

            # 若为卖出条件单，检查模拟盘是否处于 T+1 锁定
            if side == "SELL" and mode == "paper":
                pos = self.ctx.db.get_position(code)
                if not pos:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"status": "cancelled", "result_msg": "持仓已清空，条件单自动撤销"},
                    )
                    continue
                avail = max(0, int(pos["qty"]) - int(pos["locked_qty"]))
                if avail <= 0:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"result_msg": f"已触达条件价，但受 T+1 限制今日不可卖（明日解锁后自动执行）"},
                    )
                    continue
                qty = min(qty, avail)

            # 买入条件单若启用红灯门禁且当前明确禁止买入，跳过并记录
            res = broker.place_order(
                code=code,
                name=co.get("name") or ana["name"],
                is_etf=is_etf,
                side=side,
                qty=qty,
                price=price,
                reason=reason,
                signal_type=f"cond_{otype.lower()}",
                stop_loss=float(co.get("stop_loss") or 0.0),
                strategy_action=strategy_action,
                source="condition",
                price_map=price_map,
            )
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if res.get("ok"):
                msg = res.get("message") or reason
                self.ctx.db.update_condition_order(
                    co["id"],
                    {"status": "triggered", "triggered_at": now_s, "result_msg": msg, "last_price": price},
                )
                self.ctx.db.add_autotrade_log(event=side, code=code, name=co.get("name") or ana["name"], mode=mode, detail=f"[条件单] {msg}")
                actions.append({"code": code, "name": co.get("name") or ana["name"], "event": side, "detail": msg})
                self._notify("Stock Pilot 条件单成交", f"[{mode.upper()}] {msg}")
                if side == "BUY":
                    self._attach_protection_orders(
                        code=code,
                        name=co.get("name") or ana["name"],
                        is_etf=is_etf,
                        qty=qty,
                        entry_price=price,
                        stop_loss=float(co.get("stop_loss") or 0.0),
                        cfg=cfg,
                    )
            else:
                err = res.get("error") or "风控拦截"
                self.ctx.db.update_condition_order(co["id"], {"result_msg": f"触发但未成交：{err}"})
                self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=co.get("name") or ana["name"], mode=mode, detail=f"[条件单拦截] {err}")
                actions.append({"code": code, "name": co.get("name") or ana["name"], "event": "BLOCKED", "detail": err})

        return actions

    def _run_strategy_scan(
        self,
        *,
        cfg: dict[str, Any],
        mode: str,
        broker: Any,
        analyze_fn: Callable[[str], dict[str, Any]],
        price_map: dict[str, float],
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        strategy = str(cfg.get("auto_strategy") or "etf_rotation")
        max_daily_buys = max(0, int(cfg.get("auto_max_daily_buys", 2)))
        acc = self.ctx.db.get_account()
        today_buys = self.ctx.db.count_today_auto_buys(acc["sim_date"])

        # 1. 先检查已有模拟持仓（止损 / 盈利落袋 / 抬保本）
        positions = {p["code"]: p for p in self.ctx.db.list_positions()}
        if mode == "paper":
            for code, pos in list(positions.items()):
                try:
                    ana = analyze_fn(code)
                    price = float(ana["decision"]["last_price"])
                    price_map[code] = price
                except Exception as exc:
                    actions.append({"code": code, "name": pos["name"], "event": "ERROR", "detail": f"分析失败：{exc}"})
                    continue
                dec = ana["decision"]
                pm = dec.get("position_metrics")
                if not pm:
                    continue
                if price > float(pos.get("peak_price") or 0):
                    self.ctx.db.upsert_position({**pos, "peak_price": price})
                if pm["avail_qty"] <= 0:
                    continue
                if pm["hit_stop"] or (dec["action"] == "SELL" and pm["net_pnl"] > 0) or pm.get("hit_trail"):
                    sig = "auto_stop_loss" if pm["hit_stop"] else "auto_take_profit"
                    why = (
                        f"自动托管·跌破止损线 ¥{pm['stop_loss']}"
                        if pm["hit_stop"]
                        else ("自动托管·盈利回撤止盈落袋" if pm.get("hit_trail") else "自动托管·盈利达标且出现卖点")
                    )
                    res = broker.place_order(
                        code=code,
                        name=pos["name"],
                        is_etf=pos["is_etf"],
                        side="SELL",
                        qty=pm["avail_qty"],
                        price=price,
                        reason=why,
                        signal_type=sig,
                        strategy_action="SELL",
                        source="autopilot",
                        price_map=price_map,
                    )
                    ev = "SELL" if res.get("ok") else "BLOCKED"
                    msg = res.get("message") or res.get("error") or ""
                    self.ctx.db.add_autotrade_log(event=ev, code=code, name=pos["name"], mode=mode, detail=msg)
                    actions.append({"code": code, "name": pos["name"], "event": ev, "detail": msg})
                    if res.get("ok"):
                        self._notify("Stock Pilot 自动卖出", f"[{mode.upper()}] {msg}")
                elif pm["net_pnl_pct"] >= float(cfg.get("min_take_profit_pct", 1.0)) and pm.get("suggest_raise_be"):
                    r = self.ctx.paper.raise_stop_loss_to_breakeven(code, price)
                    msg = r.get("message") or "已抬升保本止损线"
                    self.ctx.db.add_autotrade_log(event="PROTECT", code=code, name=pos["name"], mode=mode, detail=msg)
                    actions.append({"code": code, "name": pos["name"], "event": "PROTECT", "detail": msg})

        # 2. 检查是否还能新开仓
        if max_daily_buys > 0 and today_buys >= max_daily_buys:
            self.ctx.db.add_autotrade_log(
                event="SKIP",
                mode=mode,
                detail=f"今日自动新开仓已达上限（{today_buys}/{max_daily_buys} 笔），仅守护已有持仓与条件单。",
            )
            return actions

        # 3. 确定候选池
        candidates: list[dict[str, Any]] = []
        if strategy in ("etf_rotation", "ashare_steady"):
            budget = float(cfg.get("usable_budget") or 0.0)
            if mode == "paper":
                acc_now = self.ctx.db.get_account()
                budget = min(budget, float(acc_now["cash"])) if budget > 0 else float(acc_now["cash"])
            asset_type = "etf" if strategy == "etf_rotation" else "stock"
            scr = screen_recommendations(
                self.ctx.db,
                style=strategy,
                asset_type=asset_type,
                limit=6,
                budget_yuan=budget,
                only_affordable=True,
                allow_live_scan=(strategy == "ashare_steady"),
            )
            for it in scr.get("items") or []:
                if it.get("action") == "BUY":
                    candidates.append(
                        {
                            "code": it["code"],
                            "name": it["name"],
                            "is_etf": bool(it.get("is_etf")),
                            "price": float(it.get("last_price") or 0.0),
                            "stop_loss": float(it.get("stop_loss") or 0.0),
                            "reason": f"{it.get('style_label') or strategy}·评分{it.get('score')}",
                        }
                    )
        else:
            for w in self.ctx.db.list_watchlist():
                try:
                    ana = analyze_fn(w["code"])
                    dec = ana["decision"]
                    price_map[w["code"]] = float(dec["last_price"])
                    if dec["action"] == "BUY":
                        plan = dec.get("plan") or {}
                        candidates.append(
                            {
                                "code": w["code"],
                                "name": ana["name"],
                                "is_etf": bool(ana["is_etf"]),
                                "price": float(dec["last_price"]),
                                "stop_loss": float(plan.get("stop_loss") or 0.0),
                                "reason": f"自选池绿灯·{dec['headline']}",
                            }
                        )
                except Exception:
                    continue

        if not candidates:
            self.ctx.db.add_autotrade_log(
                event="SKIP",
                mode=mode,
                detail=f"策略「{strategy}」本轮未扫到严格满足绿灯条件的标的，空仓观望。",
            )
            return actions

        equity = self.ctx.paper._estimate_total_equity(price_map) if mode == "paper" else float(self.ctx.db.get_real_account().get("deposited_capital") or 1000.0)
        for cand in candidates:
            if max_daily_buys > 0 and today_buys >= max_daily_buys:
                break
            code = normalize_code(cand["code"])
            if mode == "paper" and code in positions:
                continue
            price = float(cand["price"])
            if price <= 0:
                continue
            is_etf = bool(cand["is_etf"])
            acc_now = self.ctx.db.get_account()
            cash_avail = float(acc_now["cash"]) if mode == "paper" else float(self.ctx.db.get_real_account().get("cash") or 0.0)
            target_yuan = min(
                float(cfg.get("max_single_order_yuan", 20000)),
                equity * float(cfg.get("max_single_pos_pct", 0.20)),
                cash_avail * 0.98,
            )
            lot_fee = calc_fee(price * 100.0, "BUY", is_etf, risk_cfg=cfg)
            qty = int(target_yuan // (price * 100.0 + lot_fee)) * 100
            if qty < 100:
                self.ctx.db.add_autotrade_log(
                    event="SKIP",
                    code=code,
                    name=cand["name"],
                    mode=mode,
                    detail=f"绿灯出现但资金或单仓上限不足买 1 手（约 ¥{price * 100 + lot_fee:.2f}）。",
                )
                continue

            res = broker.place_order(
                code=code,
                name=cand["name"],
                is_etf=is_etf,
                side="BUY",
                qty=qty,
                price=price,
                reason=f"自动托管·{cand['reason']}",
                signal_type=f"auto_{strategy}",
                stop_loss=float(cand.get("stop_loss") or 0.0),
                strategy_action="BUY",
                source="autopilot",
                price_map=price_map,
            )
            ev = "BUY" if res.get("ok") else "BLOCKED"
            msg = res.get("message") or res.get("error") or ""
            self.ctx.db.add_autotrade_log(event=ev, code=code, name=cand["name"], mode=mode, detail=msg)
            actions.append({"code": code, "name": cand["name"], "event": ev, "detail": msg})
            if res.get("ok"):
                today_buys += 1
                positions[code] = {"code": code}
                self._notify("Stock Pilot 自动买入", f"[{mode.upper()}] {msg}")
                self._attach_protection_orders(
                    code=code,
                    name=cand["name"],
                    is_etf=is_etf,
                    qty=qty,
                    entry_price=price,
                    stop_loss=float(cand.get("stop_loss") or 0.0),
                    cfg=cfg,
                )

        return actions

    def run_tick(
        self,
        *,
        include_strategy: bool = True,
        analyze_fn: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """执行一轮自动托管（条件单检查 + 可选策略扫描）。"""
        with self._lock:
            cfg = self.ctx.db.get_risk_config()
            mode, broker = self._active_broker(cfg)
            ran_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if bool(cfg.get("emergency_stop")):
                msg = "🛑 「一键急停」已开启，本轮自动托管已中止，不会产生任何委托。"
                self.ctx.db.add_autotrade_log(event="BLOCKED", mode=mode, detail=msg)
                self._last_run_at = ran_at
                self._last_run_summary = msg
                self._last_actions = []
                return {"ok": False, "ran_at": ran_at, "mode": mode, "message": msg, "actions": []}

            if mode == "paper":
                self.auto_unlock_t1_if_new_day()

            fn = analyze_fn or (lambda c: self.ctx.analyze_symbol(c, period="1d", force_refresh=False))
            price_map: dict[str, float] = {}
            actions: list[dict[str, Any]] = []

            actions.extend(
                self._check_condition_orders(cfg=cfg, mode=mode, broker=broker, analyze_fn=fn, price_map=price_map)
            )
            if include_strategy:
                actions.extend(
                    self._run_strategy_scan(cfg=cfg, mode=mode, broker=broker, analyze_fn=fn, price_map=price_map)
                )

            summary = f"已完成一轮自动托管（模式：{'QMT桥接' if mode == 'qmt' else '模拟盘'}，产生 {len(actions)} 条动作记录）。"
            self._last_run_at = ran_at
            self._last_run_summary = summary
            self._last_actions = actions
            return {
                "ok": True,
                "ran_at": ran_at,
                "mode": mode,
                "message": summary,
                "actions": actions,
            }

    def get_status(self) -> dict[str, Any]:
        cfg = self.ctx.db.get_risk_config()
        acc = self.ctx.db.get_account()
        profile_id = str(cfg.get("broker_fee_profile") or "datong_etf_free5")
        preset = BROKER_FEE_PRESETS.get(profile_id, BROKER_FEE_PRESETS["datong_etf_free5"])
        rates = resolve_fee_rates(cfg)
        mode, _ = self._active_broker(cfg)
        positions = self.ctx.db.list_positions()
        orders = self.ctx.db.list_condition_orders(limit=100)
        active_cnt = sum(1 for o in orders if o["status"] == "active")
        realized_today = self.ctx.db.get_daily_realized_pnl(acc["sim_date"])
        equity = self.ctx.paper._estimate_total_equity()
        max_loss_yuan = round(equity * float(cfg.get("max_daily_loss_pct", 0.02)), 2)

        return {
            "enabled": bool(cfg.get("auto_pilot_enabled", False)),
            "emergency_stop": bool(cfg.get("emergency_stop", False)),
            "in_trading_time": is_cn_trading_time(),
            "broker_mode": str(cfg.get("broker_mode") or "paper"),
            "active_engine": mode,
            "qmt_bridge_url": str(cfg.get("qmt_bridge_url") or ""),
            "broker_fee_profile": profile_id,
            "broker_fee_label": preset["label"],
            "broker_fee_note": preset["note"],
            "fee_rates": rates,
            "fee_presets": list(BROKER_FEE_PRESETS.values()),
            "auto_strategy": str(cfg.get("auto_strategy") or "etf_rotation"),
            "auto_interval_sec": int(cfg.get("auto_interval_sec") or 300),
            "auto_max_daily_buys": int(cfg.get("auto_max_daily_buys", 2)),
            "auto_attach_conditions": bool(cfg.get("auto_attach_conditions", True)),
            "condition_check_sec": self.CONDITION_CHECK_SEC,
            "active_condition_count": active_cnt,
            "last_run_at": self._last_run_at,
            "last_run_summary": self._last_run_summary,
            "last_actions": self._last_actions,
            "account": acc,
            "paper_equity": equity,
            "paper_positions_count": len(positions),
            "today_auto_buys": self.ctx.db.count_today_auto_buys(acc["sim_date"]),
            "fuses": [
                {
                    "id": "emergency",
                    "label": "一键急停",
                    "ok": not bool(cfg.get("emergency_stop")),
                    "value": "已急停" if cfg.get("emergency_stop") else "正常",
                },
                {
                    "id": "gate",
                    "label": "红灯禁买门禁",
                    "ok": bool(cfg.get("enforce_gate", True)),
                    "value": "已开启" if cfg.get("enforce_gate", True) else "已关闭",
                },
                {
                    "id": "max_pos",
                    "label": "单票仓位上限",
                    "ok": True,
                    "value": f"{int(float(cfg.get('max_single_pos_pct', 0.20)) * 100)}%",
                },
                {
                    "id": "max_order",
                    "label": "单笔金额上限",
                    "ok": True,
                    "value": f"¥{int(float(cfg.get('max_single_order_yuan', 20000))):,}",
                },
                {
                    "id": "daily_loss",
                    "label": "单日亏损熔断",
                    "ok": realized_today > -max_loss_yuan if max_loss_yuan > 0 else True,
                    "value": f"今日 {realized_today:+.2f} / -¥{max_loss_yuan:.0f}",
                },
            ],
            "condition_orders": orders,
            "logs": self.ctx.db.list_autotrade_logs(limit=60),
            "ths_cards": build_ths_condition_cards(self.ctx),
        }


def build_ths_condition_cards(ctx: Any) -> list[dict[str, Any]]:
    """生成「同花顺 App 云条件单参数卡」，适配大同证券（ETF免5）/ 国信证券。"""
    cfg = ctx.db.get_risk_config()
    profile_id = str(cfg.get("broker_fee_profile") or "datong_etf_free5")
    preset = BROKER_FEE_PRESETS.get(profile_id, BROKER_FEE_PRESETS["datong_etf_free5"])
    default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
    min_tp_pct = float(cfg.get("min_take_profit_pct", 1.0))
    trail_pct = max(0.8, round(min_tp_pct * 0.8, 2))
    cards: list[dict[str, Any]] = []

    # 1. 为真实持仓生成「止盈止损 + 回落卖出」云条件单卡
    for h in ctx.db.list_holdings(status="open"):
        code = normalize_code(h["code"])
        is_etf = bool(h.get("is_etf"))
        qty = int(h.get("qty") or 0)
        avg_cost = float(h.get("avg_cost") or 0.0)
        if qty <= 0 or avg_cost <= 0:
            continue
        prec = 3 if is_etf else 2
        stored_sl = float(h.get("stop_loss") or 0.0)
        sl = stored_sl if stored_sl > 0 else round(avg_cost * (1.0 - default_sl_pct), prec)
        tp = round(avg_cost * (1.0 + max(0.02, min_tp_pct / 100.0 + 0.01)), prec)
        be_trigger = round(avg_cost * 1.012, prec)
        last_price = avg_cost
        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            last_price = float(ana["decision"]["last_price"])
        except Exception:
            pass
        buy_fee = calc_fee(qty * avg_cost, "BUY", is_etf, risk_cfg=cfg)
        sell_fee = calc_fee(qty * tp, "SELL", is_etf, risk_cfg=cfg)
        rt_fee = round(buy_fee + sell_fee, 2)
        rt_pct = round(rt_fee / (qty * avg_cost) * 100.0, 3)

        # 卡 A：止盈止损条件单
        copy_text = (
            f"【同花顺·止盈止损单】{preset['label']}\n"
            f"证券：{h['name']} ({code})\n"
            f"卖出数量：{qty} 股/份\n"
            f"止损价：≤ ¥{_fmt_price(sl, is_etf)}（保护本金）\n"
            f"止盈价：≥ ¥{_fmt_price(tp, is_etf)}（赚小钱落袋）\n"
            f"委托方式：对手价 / 市价（卖出）\n"
            f"有效期：30 天（云端托管，关手机也生效）\n"
            f"估算往返费用：¥{rt_fee:.2f}（约 {rt_pct:.2f}%）"
        )
        cards.append(
            {
                "id": f"hold-tp-sl-{h['id']}",
                "kind": "STOP_PROFIT",
                "badge": "🛡 持仓止盈止损",
                "broker_label": preset["label"],
                "code": code,
                "name": h["name"],
                "is_etf": is_etf,
                "qty": qty,
                "last_price": round(last_price, prec),
                "stop_loss": round(sl, prec),
                "take_profit": round(tp, prec),
                "roundtrip_fee": rt_fee,
                "roundtrip_fee_pct": rt_pct,
                "ths_path": "同花顺 → 交易 → 条件单 → 止盈止损",
                "summary": f"跌破 ¥{_fmt_price(sl, is_etf)} 自动止损，涨到 ¥{_fmt_price(tp, is_etf)} 自动止盈。",
                "copy_text": copy_text,
            }
        )

        # 卡 B：回落卖出（移动止盈）
        trail_copy = (
            f"【同花顺·回落卖出】{preset['label']}\n"
            f"证券：{h['name']} ({code})\n"
            f"卖出数量：{qty} 股/份\n"
            f"触发基准价：≥ ¥{_fmt_price(be_trigger, is_etf)}（浮盈约 +1.2% 后激活）\n"
            f"回落幅度：{trail_pct:.2f}%\n"
            f"委托方式：对手价（卖出）\n"
            f"有效期：30 天\n"
            f"备注：不怕涨到一半突然回落白忙活"
        )
        cards.append(
            {
                "id": f"hold-trail-{h['id']}",
                "kind": "TRAIL_PROFIT",
                "badge": "📈 持仓回落止盈",
                "broker_label": preset["label"],
                "code": code,
                "name": h["name"],
                "is_etf": is_etf,
                "qty": qty,
                "last_price": round(last_price, prec),
                "trigger_price": round(be_trigger, prec),
                "trail_pct": trail_pct,
                "roundtrip_fee": rt_fee,
                "roundtrip_fee_pct": rt_pct,
                "ths_path": "同花顺 → 交易 → 条件单 → 回落卖出",
                "summary": f"涨到 ¥{_fmt_price(be_trigger, is_etf)} 以上后，从高点回落 {trail_pct:.2f}% 自动卖出。",
                "copy_text": trail_copy,
            }
        )

    # 2. 为当前绿灯精选 Top 1 生成「股价条件买入卡」
    try:
        real_cash = float(ctx.db.get_real_account().get("cash") or 0.0)
        budget = real_cash if real_cash >= 50 else float(cfg.get("usable_budget") or 1000.0)
        strategy = str(cfg.get("auto_strategy") or "etf_rotation")
        if strategy not in ("etf_rotation", "ashare_steady"):
            strategy = "etf_rotation"
        asset_type = "etf" if strategy == "etf_rotation" else "stock"
        scr = screen_recommendations(
            ctx.db,
            style=strategy,
            asset_type=asset_type,
            limit=3,
            budget_yuan=budget,
            only_affordable=True,
            allow_live_scan=False,
        )
        for it in (scr.get("items") or []):
            if it.get("action") != "BUY":
                continue
            code = normalize_code(it["code"])
            is_etf = bool(it.get("is_etf"))
            prec = 3 if is_etf else 2
            last_p = float(it.get("last_price") or 0.0)
            if last_p <= 0:
                continue
            buy_p = round(last_p * 0.995, prec)
            sl = float(it.get("stop_loss") or round(buy_p * (1.0 - default_sl_pct), prec))
            tp = round(buy_p * (1.0 + max(0.02, min_tp_pct / 100.0 + 0.01)), prec)
            fee_one = calc_fee(buy_p * 100.0, "BUY", is_etf, risk_cfg=cfg)
            lots = max(1, int(min(budget * 0.4, max(buy_p * 100.0 + fee_one, 1.0)) // (buy_p * 100.0 + fee_one)))
            qty = lots * 100
            rt_fee = round(
                calc_fee(qty * buy_p, "BUY", is_etf, risk_cfg=cfg)
                + calc_fee(qty * tp, "SELL", is_etf, risk_cfg=cfg),
                2,
            )
            rt_pct = round(rt_fee / (qty * buy_p) * 100.0, 3)
            copy_buy = (
                f"【同花顺·股价条件买入】{preset['label']}\n"
                f"证券：{it['name']} ({code})\n"
                f"买入数量：{qty} 股/份（约 ¥{qty * buy_p:.2f}）\n"
                f"触发买入价：≤ ¥{_fmt_price(buy_p, is_etf)}（现价回踩 0.5% 低吸，不追高）\n"
                f"买后立刻设止损：¥{_fmt_price(sl, is_etf)} | 小目标：¥{_fmt_price(tp, is_etf)}\n"
                f"估算往返费用：¥{rt_fee:.2f}（约 {rt_pct:.2f}%）"
            )
            cards.append(
                {
                    "id": f"buy-pick-{code}",
                    "kind": "BUY_LIMIT",
                    "badge": "🟢 绿灯条件买入",
                    "broker_label": preset["label"],
                    "code": code,
                    "name": it["name"],
                    "is_etf": is_etf,
                    "qty": qty,
                    "last_price": round(last_p, prec),
                    "trigger_price": buy_p,
                    "stop_loss": round(sl, prec),
                    "take_profit": round(tp, prec),
                    "roundtrip_fee": rt_fee,
                    "roundtrip_fee_pct": rt_pct,
                    "ths_path": "同花顺 → 交易 → 条件单 → 股价条件（买入）",
                    "summary": f"回踩至 ¥{_fmt_price(buy_p, is_etf)} 自动低吸 {qty} 股，绝不追高。",
                    "copy_text": copy_buy,
                }
            )
            break
    except Exception:
        pass

    return cards
