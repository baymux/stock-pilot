# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v1.2.1 自动交易托管引擎 + 同花顺云条件单参数卡生成器。

核心原则：
  1. 默认安全：auto_pilot_enabled=False、broker_mode='paper'，绝不未经确认发起实盘委托。
  2. 模式与周期严格隔离：条件单按 (broker_mode, session_id) 过滤，重置模拟本金自动归档旧单。
  3. 明确状态机：区分 filled / submitted / dry_run / uncertain / rejected；仅确认成交才激活保护单，回执未知立即冻结防重发。
  4. 统一风控：条件单与策略单共享每日新开仓上限，旧缓存/过期行情绝不触发成交或刷新峰值。
  5. 同花顺云条件单参数卡：仅生成参考参数供手机 App 核对设置（复制本身不会挂单）。
"""

import math
import threading
from . import schedules, rotation, market
from .broker import PaperBroker
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from .calendar_cn import get_trading_phase, is_calendar_known, is_cn_trading_time, is_trading_day, now_cn
from .config import BROKER_FEE_PRESETS, calc_fee, normalize_code, resolve_fee_rates
from .datasources import send_webhook_notification
from .db import today_str
from .market import evaluate_quote_freshness, is_executable_quote, is_stale_quote
from .reconcile import reconcile_paper_account
from .recommender import screen_recommendations, build_daily_capital_plan


def _fmt_price(val: float, is_etf: bool) -> str:
    return f"{float(val):.3f}" if is_etf else f"{float(val):.2f}"


_THS_CANDIDATES_CACHE_KEY = "ths_cards:screener_candidates:v2"


def _is_uncertain_error(res: dict[str, Any]) -> bool:
    if str(res.get("status") or "").lower() == "rejected" and res.get("uncertain") is False:
        return False
    if bool(res.get("uncertain")) or str(res.get("status") or "").lower() == "uncertain":
        return True
    err = str(res.get("error") or "").lower()
    keywords = ("timed out", "timeout", "超时", "调用 qmt 桥接网关失败", "connection", "reset", "broken pipe")
    return any(k in err for k in keywords)


def _classify_order_outcome(res: dict[str, Any], mode: str, requested_qty: int = 0) -> str:
    """将适配器返回值归类为 filled / partial / submitted / dry_run / uncertain / rejected。"""
    if not res.get("ok"):
        return "uncertain" if _is_uncertain_error(res) else "rejected"
    st = str(res.get("status") or "").lower()
    if bool(res.get("dry_run")) or st == "dry_run":
        return "dry_run"
    detail = res.get("detail") if isinstance(res.get("detail"), dict) else {}
    filled_qty = int(res.get("filled_qty") or detail.get("filled_qty") or 0)
    if st in ("partial", "partial_filled", "partially_filled") or (requested_qty > 0 and 0 < filled_qty < requested_qty):
        return "partial"
    if (st == "filled" and (requested_qty <= 0 or filled_qty == 0 or filled_qty >= requested_qty)) or (
        requested_qty > 0 and filled_qty >= requested_qty
    ) or (mode == "paper" and st == ""):
        return "filled"
    return "submitted"


def paper_match(quote,side,qty,price):
    """有可见对手一档时保守按盘口撮合；缺少盘口 depth 时按限价整数手模拟撮合。"""
    if any(quote.get(k) for k in ("suspended","limit_up","limit_down")):
        return 0
    if quote.get("signal_time") and quote.get("market_time","")<quote["signal_time"]:
        return 0
    try:
        lot_qty = (int(qty) // 100) * 100
        px = float(price)
    except (TypeError, ValueError):
        return 0
    if lot_qty < 100 or not math.isfinite(px) or px <= 0:
        return 0
    depth=quote.get("depth") or {}
    field="ask" if side=="BUY" else "bid"
    level=depth.get(field)
    shares=depth.get(field+"_shares")
    has_level = level is not None and math.isfinite(level) and level > 0
    has_shares = type(shares) == int and shares >= 100
    if has_level and has_shares:
        if level > px if side == "BUY" else level < px:
            return 0
        return min(lot_qty, (shares // 100) * 100)
    # 主行情源（东财/同花顺）通常不返回五档盘口，缺 depth 时退回整数手限价模拟
    return lot_qty


class AutoTradeEngine:
    """后台自动交易托管守护线程（支持模拟盘演练 + QMT 桥接受控提交）。"""

    CONDITION_CHECK_SEC = 30

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._scheduled = False
        self._evidence = {}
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
        if self._scheduled or getattr(self.ctx, "paper_only", False) is True:
            return "paper", self.ctx.paper
        mode = str(cfg.get("broker_mode") or "paper").lower()
        if mode == "qmt" and str(cfg.get("qmt_bridge_url") or "").strip():
            return "qmt", self.ctx.qmt
        return "paper", self.ctx.paper

    def _loop(self) -> None:
        last_pipe_chk = 0.0
        while not self._stop_evt.wait(3):
            try:
                self.scheduled_tick()
            except Exception as exc:
                self.ctx.db.add_autotrade_log(event="ERROR", mode="paper", detail=type(exc).__name__)
            now_mono = time.monotonic()
            if now_mono - last_pipe_chk >= 30.0:
                last_pipe_chk = now_mono
                if getattr(self.ctx, "db", None) is not None:
                    try:
                        from . import pipeline
                        pipeline.maybe_run_scheduled(self.ctx)
                    except Exception:
                        pass

    def scheduled_tick(self, *, manual=False, strategy=True):
        db = self.ctx.db
        with self._lock:
            now = now_cn()
            if manual:
                jobs = ["conditions", "strategy"] if strategy else ["conditions"]
                if any(schedules.policy(db.get_risk_config(), key, now)["state"] != "waiting" for key in jobs):
                    return dict(ok=False, message="仅在交易时段且模拟托管已开启、未急停时可以执行", actions=[])
            else:
                jobs = [k for k in ("conditions", "strategy") if schedules.claim(db, k, now)]
            if not jobs:
                return None
            self._scheduled = True
            self._evidence = {}
            try:
                cfg = db.get_risk_config()
                if (not isinstance(self.ctx.paper, PaperBroker) or cfg.get("broker_mode") != "paper"
                        or not cfg.get("auto_pilot_enabled") or cfg.get("emergency_stop")
                        or db.get_account()["sim_date"] > str(now.date())):
                    result = dict(ok=False, message="模拟账户日期或托管状态异常，本轮中止")
                else:
                    result = self.run_tick(include_strategy="strategy" in jobs,
                                           include_conditions="conditions" in jobs,
                                           enforce_trading_hours=True)
                for key in jobs:
                    actions = result.get(key, result.get("actions", []))
                    failed = any(a["event"] in ("ERROR", "STALE", "UNCERTAIN") for a in actions)
                    status = "blocked" if not result["ok"] else "failed" if failed else "ok"
                    note = result["message"] if not result["ok"] else (
                        f'{sum(a["event"] in ("BUY","SELL") for a in actions)} 笔模拟成交 · '
                        + ("查看判断依据" if actions else "无待触发条件或未出现买卖信号"))
                    schedules.finish(db, key, status, note, actions)
                return result
            except Exception as exc:
                for key in jobs:
                    schedules.finish(db, key, "failed", type(exc).__name__)
                raise
            finally:
                self._scheduled = False
                self._evidence.clear()

    def _quote_check(self, item, code):
        valid, reason = is_executable_quote(item)
        if not self._scheduled or not valid:
            return valid, reason
        q = evaluate_quote_freshness(item)
        price = (item.get("decision") or {}).get("last_price", item.get("last_price"))
        volume = (item.get("bars") or [{}])[-1].get("volume", item.get("last_volume"))
        if (q["state"] != "live" or not q["tradable_for_signal"] or item.get("code") != code
                or not price or not math.isfinite(price) or price <= 0 or not volume or volume <= 0
                or not math.isfinite(volume) or item.get("suspended") or item.get("limit_up") or item.get("limit_down")):
            return False, "报价、成交量或交易状态不符合模拟成交条件"
        self._evidence[code] = item
        return True, ""

    def auto_unlock_t1_if_new_day(self) -> bool:
        """交易日推进与解锁在同一事务内完成。"""
        with self.ctx.db.transaction(immediate=True):
            return self._unlock_day()

    def _unlock_day(self):
        acc = self.ctx.db.get_account()
        cn_today = now_cn().date()
        if not is_calendar_known(cn_today) or not is_trading_day(cn_today):
            return False
        today = cn_today.strftime("%Y-%m-%d")
        if str(acc.get("sim_date") or "") < today:
            self.ctx.db.update_account(float(acc["cash"]), sim_date=today)
            self.ctx.db.unlock_all_positions()
            self.ctx.db.add_autotrade_log(
                event="UNLOCK",
                mode="paper",
                detail=f"进入新交易日 {today}（A股交易日历核验通过），已自动解锁模拟盘 T+1 锁仓份额。",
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

    def _attach_protection_orders(
        self,
        *,
        code: str,
        name: str,
        is_etf: bool,
        qty: int,
        entry_price: float,
        stop_loss: float,
        cfg: dict[str, Any],
        broker_mode: str = "paper",
        session_id: int = 1,
    ) -> None:
        """仅在确认成交后挂载或按最新持仓自动扩容硬止损与回落止盈条件单。"""
        if qty <= 0 or not bool(cfg.get("auto_attach_conditions", True)):
            return
        existing = [
            o for o in self.ctx.db.iter_active_condition_orders(
                broker_mode=broker_mode,
                session_id=(session_id if broker_mode == "paper" else None),
                page_size=100,
            )
            if o["code"] == code
        ]
        target_qty = int(qty)
        pos_id = ""
        if broker_mode == "paper":
            pos = self.ctx.db.get_position(code)
            if pos:
                target_qty = max(target_qty, int(pos.get("qty") or 0))
                pos_id = str(pos.get("position_id") or "")
        prec = 3 if is_etf else 2

        def _eff_remaining(o: dict[str, Any]) -> int:
            rem = int(o.get("remaining_qty") or 0)
            if rem > 0:
                return rem
            return max(0, int(o.get("qty") or 0) - int(o.get("filled_qty") or 0))

        def _same_pos_orders(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if broker_mode != "paper" or not pos_id:
                return cands
            return [o for o in cands if str(o.get("position_id") or "") in ("", pos_id)]

        sl_existing = _same_pos_orders([o for o in existing if o["order_type"] == "STOP_LOSS"])
        if sl_existing:
            cur_rem_sum = sum(_eff_remaining(o) for o in sl_existing)
            if target_qty > cur_rem_sum:
                gap = target_qty - cur_rem_sum
                first_sl = sl_existing[0]
                self.ctx.db.update_condition_order(
                    first_sl["id"],
                    {
                        "qty": int(first_sl.get("qty") or 0) + gap,
                        "remaining_qty": _eff_remaining(first_sl) + gap,
                        "position_id": pos_id or str(first_sl.get("position_id") or ""),
                        "note": "增仓后自动同步扩容硬止损剩余保护数量",
                    },
                )
        else:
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
                    "qty": target_qty,
                    "remaining_qty": target_qty,
                    "stop_loss": sl,
                    "note": "确认成交后自动挂载的硬止损单",
                    "source": "auto_attach",
                    "broker_mode": broker_mode,
                    "session_id": session_id,
                    "position_id": pos_id,
                }
            )
        tp_existing = _same_pos_orders([o for o in existing if o["order_type"] == "TRAIL_PROFIT"])
        if tp_existing:
            cur_tp_rem_sum = sum(_eff_remaining(o) for o in tp_existing)
            if target_qty > cur_tp_rem_sum:
                gap_tp = target_qty - cur_tp_rem_sum
                first_tp = tp_existing[0]
                self.ctx.db.update_condition_order(
                    first_tp["id"],
                    {
                        "qty": int(first_tp.get("qty") or 0) + gap_tp,
                        "remaining_qty": _eff_remaining(first_tp) + gap_tp,
                        "position_id": pos_id or str(first_tp.get("position_id") or ""),
                        "note": "增仓后自动同步扩容回落止盈剩余保护数量",
                    },
                )
        else:
            trail_pct = max(0.8, round(float(cfg.get("min_take_profit_pct", 1.0)) * 0.8, 2))
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
                    "peak_at": now_s,
                    "activated": 0,
                    "qty": target_qty,
                    "remaining_qty": target_qty,
                    "note": f"达标盈利后从高点回落 {trail_pct}% 自动落袋",
                    "source": "auto_attach",
                    "broker_mode": broker_mode,
                    "session_id": session_id,
                    "position_id": pos_id,
                }
            )

    def _safe_place_order(self, broker: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            if self._scheduled:
                with self.ctx.db.transaction(immediate=True):
                    cfg = self.ctx.db.get_risk_config()
                    code = kwargs["code"]
                    quote = self._evidence.get(code, {})
                    price = (quote.get("decision") or {}).get("last_price", quote.get("last_price"))
                    if (broker is not self.ctx.paper or not isinstance(broker, PaperBroker)
                            or schedules.policy(cfg, "strategy", now_cn())["state"] != "waiting"
                            or self.ctx.db.get_account()["sim_date"] != str(now_cn().date())
                            or not self._quote_check(quote, code)[0] or kwargs["price"] != price):
                        return dict(ok=False, error="模拟托管已暂停、行情失效或不在交易时段")
                    if kwargs["side"]=="BUY":
                        from .tape import verified_clock
                        clock=verified_clock(self.ctx.db,code,quote.get("market_time"))
                        if clock is not None and (clock != quote.get("same_clock") or clock["ratio"] < 0.5):
                            return dict(ok=False,error="同刻量已修订或严重缩量（<0.5倍），暂停模拟新增")
                    requested=kwargs["qty"]
                    matched=paper_match(quote,kwargs["side"],requested,price)
                    if not matched:
                        return dict(ok=False,error="无有效对手盘、数量不足或已跳离模拟限价")
                    kwargs["qty"]=matched
                    result=broker.place_order(**kwargs)
                    if result.get("ok") and matched<requested:
                        result.update(status="partial_cancelled",requested_qty=requested,filled_qty=matched,
                                      message=f"对手一档仅成交 {matched}/{requested} 股，余 {requested-matched} 股已撤，不挂单")
                    return result
            return broker.place_order(**kwargs)
        except Exception as exc:
            return {"ok": False, "status": "uncertain", "uncertain": True, "error": f"下单异常（回执未知）：{exc}"}

    def _check_condition_orders(
        self,
        *,
        cfg: dict[str, Any],
        mode: str,
        broker: Any,
        analyze_fn: Callable[[str], dict[str, Any]],
        price_map: dict[str, float],
        daily_state: dict[str, int],
        cur_session: int,
        run_stats: dict[str, Any] | None = None,
        enforce_trading_hours: bool = False,
        allow_after_hours_demo: bool = False,
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        active_orders = self.ctx.db.iter_active_condition_orders(
            broker_mode=mode,
            session_id=(cur_session if mode == "paper" else None),
            page_size=100,
        )
        if not active_orders:
            return actions

        if run_stats is not None:
            for co in active_orders:
                run_stats.setdefault("planned_symbols", set()).add(normalize_code(co["code"]))

        for co in active_orders:
            code = normalize_code(co["code"])
            otype = str(co["order_type"]).upper()
            side = str(co.get("side") or "SELL").upper()
            co_pos_id = str(co.get("position_id") or "")

            # E20 防线：模拟盘卖出保护单在触发评估前先校验对应持仓代次是否仍存在
            if side == "SELL" and mode == "paper":
                cur_pos_pre = self.ctx.db.get_position(code)
                if not cur_pos_pre:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"status": "cancelled", "result_msg": "持仓已清空，卖出保护单自动撤销"},
                    )
                    continue
                if co_pos_id and str(cur_pos_pre.get("position_id") or "") != co_pos_id:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"status": "cancelled", "result_msg": "原持仓已清仓重建，旧代次保护单自动撤销"},
                    )
                    continue

            # M01 兜底防线：缺少峰值实测时间证据的活动回落止盈单暂停自动执行，标记待复核
            if otype == "TRAIL_PROFIT" and not bool(co.get("activated")) and not str(co.get("peak_at") or "") and float(co.get("peak_price") or 0.0) > 0:
                self.ctx.db.update_condition_order(
                    co["id"],
                    {"status": "needs_review", "result_msg": "缺少峰值实测时间证据，已暂停自动执行并标记待复核"},
                )
                actions.append({"code": code, "name": co.get("name") or code, "event": "SKIP", "detail": "回落单缺少峰值实测时间，已置待复核"})
                continue

            try:
                ana = analyze_fn(code)
            except Exception as exc:
                err_txt = f"行情拉取失败：{exc}"
                self.ctx.db.update_condition_order(co["id"], {"result_msg": err_txt})
                self.ctx.db.add_autotrade_log(event="ERROR", code=code, name=co.get("name") or code, mode=mode, detail=err_txt)
                actions.append({"code": code, "name": co.get("name") or code, "event": "ERROR", "detail": err_txt})
                continue

            exec_ok, exec_reason = self._quote_check(ana, code)
            if not exec_ok:
                stale_msg = exec_reason or "行情为旧缓存/过期数据，拒绝触发条件单或刷新峰值"
                self.ctx.db.update_condition_order(co["id"], {"result_msg": stale_msg})
                self.ctx.db.add_autotrade_log(event="STALE", code=code, name=co.get("name") or code, mode=mode, detail=stale_msg)
                actions.append({"code": code, "name": co.get("name") or code, "event": "STALE", "detail": stale_msg})
                continue

            # G07：取价完成后、认领与下单前再次复核交易时段，严禁跨收盘提交
            if enforce_trading_hours and not is_cn_trading_time() and (mode == "qmt" or not allow_after_hours_demo):
                close_msg = "取价期间已跨过交易时段收盘，放弃认领与提交条件单"
                self.ctx.db.add_autotrade_log(event="SKIP", code=code, name=co.get("name") or code, mode=mode, detail=close_msg)
                actions.append({"code": code, "name": co.get("name") or code, "event": "SKIP", "detail": close_msg})
                continue

            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            price = float(ana["decision"]["last_price"])
            price_map[code] = price
            is_etf = bool(co.get("is_etf") or ana.get("is_etf"))
            trigger_p = float(co.get("trigger_price") or 0.0)
            old_peak = float(co.get("peak_price") or 0.0)
            peak_p = max(old_peak, price)
            trail_pct = float(co.get("trail_pct") or 0.0)
            target_qty = max(100, (int(co.get("qty") or 100) // 100) * 100)
            prev_filled = int(co.get("filled_qty") or 0)
            rem_to_cover = int(co.get("remaining_qty") or 0)
            if rem_to_cover <= 0:
                rem_to_cover = max(0, target_qty - prev_filled)
            qty = max(100, rem_to_cover) if rem_to_cover > 0 else target_qty
            activated = bool(co.get("activated"))
            activated_at = str(co.get("activated_at") or "")
            peak_at = str(co.get("peak_at") or "")

            cond_updates: dict[str, Any] = {"last_price": price, "peak_price": peak_p}
            if price > old_peak:
                peak_at = now_s
                cond_updates["peak_at"] = peak_at
            if otype == "TRAIL_PROFIT" and trigger_p > 0 and price >= trigger_p and not activated:
                activated = True
                activated_at = now_s
                cond_updates["activated"] = 1
                cond_updates["activated_at"] = activated_at
            self.ctx.db.update_condition_order(co["id"], cond_updates)

            triggered = False
            reason = ""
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
                # 严格要求已用真实有效行情确认达标激活后，才计算从实测高点的回落
                if activated and peak_p >= trigger_p > 0 and trail_pct > 0:
                    drop_pct = (peak_p - price) / peak_p * 100.0
                    if drop_pct >= trail_pct:
                        triggered = True
                        reason = (
                            f"回落止盈触发：最高 ¥{_fmt_price(peak_p, is_etf)} 回落 {drop_pct:.2f}%"
                            f"（≥ {trail_pct:.2f}%），落袋锁定利润"
                        )

            if not triggered:
                continue

            # 统一每日新开仓上限（条件单与策略单共享）
            max_daily_buys = daily_state["max_daily_buys"]
            if side == "BUY" and max_daily_buys > 0 and daily_state["today_buys"] >= max_daily_buys:
                cap_msg = f"已达每日自动新开仓上限（{daily_state['today_buys']}/{max_daily_buys} 笔），暂不执行买入条件单"
                self.ctx.db.update_condition_order(co["id"], {"result_msg": cap_msg})
                self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=co.get("name") or ana["name"], mode=mode, detail=cap_msg)
                actions.append({"code": code, "name": co.get("name") or ana["name"], "event": "BLOCKED", "detail": cap_msg})
                continue

            # 若为卖出条件单，检查模拟盘是否处于 T+1 锁定与持仓代次
            send_qty = qty
            sell_pos_id = co_pos_id
            if side == "SELL" and mode == "paper":
                pos = self.ctx.db.get_position(code)
                if not pos:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"status": "cancelled", "result_msg": "持仓已清空，条件单自动撤销"},
                    )
                    continue
                if co_pos_id and str(pos.get("position_id") or "") != co_pos_id:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"status": "cancelled", "result_msg": "原持仓已清仓重建，旧保护单自动撤销"},
                    )
                    continue
                sell_pos_id = str(pos.get("position_id") or "")
                avail = max(0, int(pos["qty"]) - int(pos["locked_qty"]))
                if avail <= 0:
                    self.ctx.db.update_condition_order(
                        co["id"],
                        {"result_msg": "已触达条件价，但受 T+1 限制今日不可卖（明日解锁后自动执行）"},
                    )
                    continue
                send_qty = min(qty, avail)

            # 原子认领复核：防止取价期间发生模拟重置 / 条件取消 / 双执行者竞争（D04 / D05）
            exec_sess = cur_session if mode == "paper" else 0
            claimed = self.ctx.db.claim_condition_order(
                co["id"],
                expected_mode=mode,
                expected_session_id=(exec_sess if mode == "paper" else None),
            )
            if claimed is None:
                skip_msg = "条件单在取价期间已被取消、归档、其他实例认领或切换模式/周期，本轮放弃执行。"
                self.ctx.db.add_autotrade_log(event="SKIP", code=code, name=co.get("name") or ana["name"], mode=mode, detail=skip_msg)
                actions.append({"code": code, "name": co.get("name") or ana["name"], "event": "SKIP", "detail": skip_msg})
                continue

            nm = co.get("name") or ana["name"]
            acc_now = self.ctx.db.get_account()
            date_key = str(acc_now["sim_date"]) if mode == "paper" else today_str()
            attempt_no = int(claimed.get("attempt_no") or co.get("attempt_no") or 0)
            cond_intent_key = f"cond:{mode}:{exec_sess}:{co['id']}:{side}:a{attempt_no}"
            cond_est_amt = (
                round(send_qty * price + calc_fee(send_qty * price, "BUY", is_etf, risk_cfg=cfg), 2)
                if side == "BUY"
                else 0.0
            )
            # 发送前先原子落盘 pending 意图并复核实时风控、日上限与在途资金（E02/E03/E04/F16/F17）
            try:
                ok_resv, blocker = self.ctx.db.reserve_order_intent(
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": send_qty,
                        "condition_order_id": co["id"],
                        "est_amount": cond_est_amt,
                        "result_msg": "条件单已原子认领并预留发送锁（pending），等待网关回报",
                    },
                    max_daily_buys=max_daily_buys,
                    enforce_cash_cap=(mode == "qmt"),
                )
            except Exception as exc:
                self.ctx.db.release_claimed_condition_order(co["id"], f"预留委托意图失败（确认未发送）：{exc}")
                err_msg = f"预留委托意图写入失败，已释放条件单且未发送委托：{exc}"
                self.ctx.db.add_autotrade_log(event="ERROR", code=code, name=nm, mode=mode, detail=err_msg)
                actions.append({"code": code, "name": nm, "event": "ERROR", "detail": err_msg})
                continue

            if not ok_resv:
                b_stat = str((blocker or {}).get("status") or "pending")
                if b_stat == "daily_cap_reached":
                    cap_msg = f"已达每日自动新开仓上限（{blocker.get('today_buys')}/{blocker.get('max_daily_buys')} 笔），并发复核已拦截"
                    self.ctx.db.release_claimed_condition_order(co["id"], cap_msg)
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=nm, mode=mode, detail=cap_msg)
                    actions.append({"code": code, "name": nm, "event": "BLOCKED", "detail": cap_msg})
                elif b_stat == "emergency_stop":
                    stop_msg = "一键急停已开启，发送锁复核已拦截条件单"
                    self.ctx.db.release_claimed_condition_order(co["id"], stop_msg)
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=nm, mode=mode, detail=stop_msg)
                    actions.append({"code": code, "name": nm, "event": "BLOCKED", "detail": stop_msg})
                elif b_stat == "insufficient_reserved_cash":
                    cash_msg = (
                        f"可用现金扣除在途买入预留 ¥{blocker.get('reserved', 0)} 后不足以支付本笔 ¥{blocker.get('need', 0)}"
                        f"（账户现金 ¥{blocker.get('cash', 0)}），已拦截"
                    )
                    self.ctx.db.release_claimed_condition_order(co["id"], cash_msg)
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=nm, mode=mode, detail=cash_msg)
                    actions.append({"code": code, "name": nm, "event": "BLOCKED", "detail": cash_msg})
                elif b_stat == "unknown_reserved_cash":
                    unk_cash_msg = str((blocker or {}).get("error") or "存在历史在途买入委托但预留金额未知，请先完成实盘对账")
                    self.ctx.db.release_claimed_condition_order(co["id"], unk_cash_msg)
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=nm, mode=mode, detail=unk_cash_msg)
                    actions.append({"code": code, "name": nm, "event": "BLOCKED", "detail": unk_cash_msg})
                elif b_stat == "claim_lost":
                    lost_msg = "条件单认领状态已失效（被其他操作撤单/删除或接管），本轮放弃执行。"
                    self.ctx.db.add_autotrade_log(event="SKIP", code=code, name=nm, mode=mode, detail=lost_msg)
                    actions.append({"code": code, "name": nm, "event": "SKIP", "detail": lost_msg})
                else:
                    self.ctx.db.release_claimed_condition_order(co["id"], "存在在途/已提交意图，放弃重复触发")
                    dup_msg = f"存在未结/已提交委托意图（{b_stat}），拒绝重复提交。"
                    self.ctx.db.add_autotrade_log(event="SKIP", code=code, name=nm, mode=mode, detail=dup_msg)
                    actions.append({"code": code, "name": nm, "event": "SKIP", "detail": dup_msg})
                continue

            order_kwargs: dict[str, Any] = dict(
                code=code,
                name=nm,
                is_etf=is_etf,
                side=side,
                qty=send_qty,
                price=price,
                reason=reason,
                signal_type=f"cond_{otype.lower()}",
                stop_loss=float(co.get("stop_loss") or 0.0),
                strategy_action=strategy_action,
                source="condition",
                price_map=price_map,
            )
            if mode == "paper":
                order_kwargs["expected_session_id"] = exec_sess
                if side == "SELL" and sell_pos_id:
                    order_kwargs["expected_position_id"] = sell_pos_id
            res = self._safe_place_order(broker, **order_kwargs)
            outcome = _classify_order_outcome(res, mode, requested_qty=send_qty)
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            detail_obj = res.get("detail") if isinstance(res.get("detail"), dict) else {}
            ext_id = str(detail_obj.get("order_id") or res.get("order_id") or "")

            def _persist_cond(updates: dict[str, Any], intent_item: dict[str, Any]) -> None:
                try:
                    self.ctx.db.update_condition_order(co["id"], updates)
                except Exception as exc:
                    emsg = f"后置更新条件单失败（pending意图仍保护防重）：{exc}"
                    self.ctx.db.add_autotrade_log(event="ERROR", code=code, name=nm, mode=mode, detail=emsg)
                    actions.append({"code": code, "name": nm, "event": "ERROR", "detail": emsg})
                try:
                    self.ctx.db.upsert_order_intent(intent_item)
                except Exception as exc:
                    emsg = f"后置更新意图失败（pending意图仍保护防重）：{exc}"
                    self.ctx.db.add_autotrade_log(event="ERROR", code=code, name=nm, mode=mode, detail=emsg)
                    actions.append({"code": code, "name": nm, "event": "ERROR", "detail": emsg})

            closed_partial=mode=="paper" and outcome=="partial" and res.get("status")=="partial_cancelled"
            if outcome == "filled" or closed_partial:
                filled_qty = int(res.get("filled_qty") or detail_obj.get("filled_qty") or send_qty)
                cum_filled = prev_filled + filled_qty
                uncovered_rem = max(0, target_qty - cum_filled) if side == "SELL" else 0
                next_status = "active" if (side == "SELL" and uncovered_rem > 0) else "triggered"
                msg = res.get("message") or reason
                if side == "SELL" and uncovered_rem > 0:
                    msg = f"{msg}（剩余 {uncovered_rem} 股仍待保护，如 T+1 锁仓解锁后继续执行）"
                if side == "BUY":
                    daily_state["today_buys"] += 1
                _persist_cond(
                    {
                        "status": next_status,
                        "triggered_at": now_s,
                        "filled_qty": cum_filled,
                        "remaining_qty": uncovered_rem,
                        "attempt_no": attempt_no + 1 if next_status == "active" else attempt_no,
                        "result_msg": msg,
                        "last_price": price,
                    },
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": send_qty,
                        "filled_qty": filled_qty,
                        "remaining_qty": 0,
                        "status": "partial_cancelled" if closed_partial else "filled",
                        "external_order_id": ext_id,
                        "condition_order_id": co["id"],
                        "result_msg": msg,
                    },
                )
                self.ctx.db.add_autotrade_log(event=side, code=code, name=nm, mode=mode, detail=f"[条件单] {msg}")
                actions.append({"code": code, "name": nm, "event": side, "detail": msg})
                self._notify("Stock Pilot 条件单成交", f"[{mode.upper()}] {msg}")
                if side == "BUY":
                    self._attach_protection_orders(
                        code=code,
                        name=nm,
                        is_etf=is_etf,
                        qty=filled_qty,
                        entry_price=price,
                        stop_loss=float(co.get("stop_loss") or 0.0),
                        cfg=cfg,
                        broker_mode=mode,
                        session_id=exec_sess,
                    )
            elif outcome == "partial":
                filled_qty = int(res.get("filled_qty") or detail_obj.get("filled_qty") or 0)
                rem_qty = max(0, qty - filled_qty)
                msg = res.get("message") or reason
                part_msg = f"部分成交 {filled_qty}/{qty} 股，余量 {rem_qty} 股在途等待回报：{msg}"
                if side == "BUY":
                    daily_state["today_buys"] += 1
                _persist_cond(
                    {
                        "status": "partial",
                        "triggered_at": now_s,
                        "filled_qty": filled_qty,
                        "remaining_qty": rem_qty,
                        "pending_external_id": ext_id,
                        "result_msg": part_msg,
                        "last_price": price,
                    },
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": filled_qty,
                        "remaining_qty": rem_qty,
                        "status": "partial",
                        "external_order_id": ext_id,
                        "condition_order_id": co["id"],
                        "result_msg": part_msg,
                    },
                )
                self.ctx.db.add_autotrade_log(event="PARTIAL", code=code, name=nm, mode=mode, detail=f"[条件单] {part_msg}")
                actions.append({"code": code, "name": nm, "event": "PARTIAL", "detail": part_msg})
                self._notify("Stock Pilot 条件单部分成交（余量在途）", f"[{mode.upper()}] {part_msg}")
            elif outcome == "submitted":
                msg = res.get("message") or reason
                full_msg = f"已报单等待成交回报（未确认成交前不激活卖出保护单）：{msg}"
                if side == "BUY":
                    daily_state["today_buys"] += 1
                _persist_cond(
                    {
                        "status": "submitted",
                        "triggered_at": now_s,
                        "pending_external_id": ext_id,
                        "filled_qty": 0,
                        "remaining_qty": qty,
                        "result_msg": full_msg,
                        "last_price": price,
                    },
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": qty,
                        "status": "submitted",
                        "external_order_id": ext_id,
                        "condition_order_id": co["id"],
                        "result_msg": full_msg,
                    },
                )
                self.ctx.db.add_autotrade_log(event="SUBMITTED", code=code, name=nm, mode=mode, detail=f"[条件单] {full_msg}")
                actions.append({"code": code, "name": nm, "event": "SUBMITTED", "detail": full_msg})
                self._notify("Stock Pilot 条件单已报单（待成交回报）", f"[{mode.upper()}] {full_msg}")
            elif outcome == "dry_run":
                msg = res.get("message") or reason
                dry_msg = f"演练成功，未发送真实委托：{msg}"
                _persist_cond(
                    {"status": "dry_run", "triggered_at": now_s, "result_msg": dry_msg, "last_price": price},
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": 0,
                        "status": "dry_run",
                        "condition_order_id": co["id"],
                        "result_msg": dry_msg,
                    },
                )
                self.ctx.db.add_autotrade_log(event="DRY_RUN", code=code, name=nm, mode=mode, detail=f"[演练] {dry_msg}")
                actions.append({"code": code, "name": nm, "event": "DRY_RUN", "detail": dry_msg})
                self._notify("Stock Pilot 演练记录（未报单）", f"[{mode.upper()}] {dry_msg}")
            elif outcome == "uncertain":
                err = res.get("error") or "请求超时，回执未知"
                unc_msg = f"委托回执未知（{err}），已冻结防重复提交，请核对后再处理"
                # 保守口径：未知回执仍占用当日新开仓额度，避免最坏成交后突破上限（D07）
                if side == "BUY":
                    daily_state["today_buys"] += 1
                _persist_cond(
                    {"status": "uncertain", "triggered_at": now_s, "result_msg": unc_msg},
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": qty,
                        "status": "uncertain",
                        "condition_order_id": co["id"],
                        "result_msg": unc_msg,
                    },
                )
                self.ctx.db.add_autotrade_log(event="UNCERTAIN", code=code, name=nm, mode=mode, detail=unc_msg)
                actions.append({"code": code, "name": nm, "event": "UNCERTAIN", "detail": unc_msg})
                self._notify("Stock Pilot 委托回执未知（已冻结）", f"[{mode.upper()}] {unc_msg}")
            else:
                err = res.get("error") or "风控拦截"
                _persist_cond(
                    {"status": "active", "attempt_no": attempt_no + 1, "result_msg": f"触发但未成交：{err}"},
                    {
                        "intent_key": cond_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": nm,
                        "side": side,
                        "strategy": otype,
                        "signal_date": date_key,
                        "qty": send_qty,
                        "filled_qty": 0,
                        "remaining_qty": 0,
                        "status": "rejected",
                        "condition_order_id": co["id"],
                        "result_msg": err,
                    },
                )
                self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=nm, mode=mode, detail=f"[条件单拦截] {err}")
                actions.append({"code": code, "name": nm, "event": "BLOCKED", "detail": err})

        return actions

    def _run_strategy_scan(
        self,
        *,
        cfg: dict[str, Any],
        mode: str,
        broker: Any,
        analyze_fn: Callable[[str], dict[str, Any]],
        price_map: dict[str, float],
        daily_state: dict[str, int],
        cur_session: int,
        run_stats: dict[str, Any] | None = None,
        enforce_trading_hours: bool = False,
        allow_after_hours_demo: bool = False,
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        strategy = str(cfg.get("auto_strategy") or "etf_rotation")
        max_daily_buys = daily_state["max_daily_buys"]
        exec_sess = cur_session if mode == "paper" else 0

        # 1. 先检查已有模拟持仓（止损 / 盈利落袋 / 抬保本）
        positions = {p["code"]: p for p in self.ctx.db.list_positions()}
        if mode == "paper":
            if run_stats is not None:
                for pcode in positions:
                    run_stats.setdefault("planned_symbols", set()).add(normalize_code(pcode))
            for code, pos in list(positions.items()):
                try:
                    ana = analyze_fn(code)
                except Exception as exc:
                    actions.append({"code": code, "name": pos["name"], "event": "ERROR", "detail": f"分析失败：{exc}"})
                    continue
                exec_ok, exec_reason = self._quote_check(ana, code)
                if not exec_ok:
                    stale_msg = exec_reason or "行情为旧缓存/过期数据，跳过持仓自动卖出/抬保本"
                    self.ctx.db.add_autotrade_log(event="STALE", code=code, name=pos["name"], mode=mode, detail=stale_msg)
                    actions.append({"code": code, "name": pos["name"], "event": "STALE", "detail": stale_msg})
                    continue
                price = float(ana["decision"]["last_price"])
                price_map[code] = price
                dec = ana["decision"]
                pm = dec.get("position_metrics")
                if not pm:
                    continue
                pos_pid = str(pos.get("position_id") or "")
                # 严格按周期与持仓代次更新峰值，绝不允许用旧快照复活已重置/已换仓持仓（D09 / E21）
                if price > float(pos.get("peak_price") or 0):
                    self.ctx.db.update_position_peak_if_session(code, price, exec_sess, expected_position_id=pos_pid or None)
                if self._scheduled:
                    actions.append(dict(code=code, name=pos["name"], event="CHECK",
                                        detail="当日锁仓，隔日可卖" if pm["avail_qty"] <= 0 else
                                        f'现价 {price} · 止损 {pm["stop_loss"]} · {dec.get("headline", dec["action"])}'))
                if pm["avail_qty"] <= 0:
                    continue
                if pm["hit_stop"] or (dec["action"] == "SELL" and pm["net_pnl"] > 0) or pm.get("hit_trail"):
                    sig = "auto_stop_loss" if pm["hit_stop"] else "auto_take_profit"
                    why = (
                        f"自动托管·跌破止损线 ¥{pm['stop_loss']}"
                        if pm["hit_stop"]
                        else ("自动托管·盈利回撤止盈落袋" if pm.get("hit_trail") else "自动托管·盈利达标且出现卖点")
                    )
                    res = self._safe_place_order(
                        broker,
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
                        expected_session_id=exec_sess,
                        expected_position_id=pos_pid or None,
                    )
                    outcome = _classify_order_outcome(res, mode)
                    ev = "SELL" if outcome == "filled" else outcome.upper()
                    msg = res.get("message") or res.get("error") or ""
                    self.ctx.db.add_autotrade_log(event=ev, code=code, name=pos["name"], mode=mode, detail=msg)
                    actions.append({"code": code, "name": pos["name"], "event": ev, "detail": msg})
                    if outcome == "filled":
                        self._notify("Stock Pilot 自动卖出", f"[{mode.upper()}] {msg}")
                elif pm["net_pnl_pct"] >= float(cfg.get("min_take_profit_pct", 1.0)) and pm.get("suggest_raise_be"):
                    r = self.ctx.paper.raise_stop_loss_to_breakeven(
                        code, price, expected_session_id=exec_sess, expected_position_id=pos_pid or None
                    )
                    msg = r.get("message") or r.get("error") or "已抬升保本止损线"
                    self.ctx.db.add_autotrade_log(event="PROTECT", code=code, name=pos["name"], mode=mode, detail=msg)
                    actions.append({"code": code, "name": pos["name"], "event": "PROTECT", "detail": msg})

        # 2. 检查是否还能新开仓
        if max_daily_buys > 0 and daily_state["today_buys"] >= max_daily_buys:
            if self._scheduled:
                actions.append(dict(code="", name=strategy, event="BLOCKED", detail="已达每日模拟新开仓上限"))
            self.ctx.db.add_autotrade_log(
                event="SKIP",
                mode=mode,
                detail=f"今日自动新开仓已达上限（{daily_state['today_buys']}/{max_daily_buys} 笔），仅守护已有持仓与条件单。",
            )
            if not self._scheduled:
                return actions
            # 定时托管仍分析信号，逐笔检查及事务内的上限校验继续生效。

        # 3. 确定候选池
        candidates: list[dict[str, Any]] = []
        if strategy in ("etf_rotation", "ashare_steady", rotation.AUTO, *rotation.DUAL):
            budget = float(cfg.get("usable_budget") or 0.0)
            if mode == "paper":
                acc_now = self.ctx.db.get_account()
                cash_now = float(acc_now["cash"])
                budget = cash_now if self._scheduled else min(budget, cash_now) if budget > 0 else cash_now
            asset_type = "etf" if strategy == "etf_rotation" else "stock"
            try:
                if strategy in rotation.DUAL:
                    if mode != "paper" or not self._scheduled:
                        return actions + [dict(code="",name=strategy,event="BLOCKED",detail="双池仅用于本地模拟托管")]
                    scr = rotation.dual_scan(self.ctx, budget, cur_session, strategy)
                    actions.append(dict(code="",name=rotation.LABELS[strategy],event="CHECK",
                                        detail=scr["choice"],dual_scan=scr.get("scan_audit")))
                    actions.extend(scr.get("blocks",[]))
                elif strategy == rotation.AUTO:
                    scr = rotation.scan(self.ctx, budget, cur_session)
                    actions.append(dict(code="", name="自动择策", event="CHECK", detail=scr["choice"]))
                else:
                    scr = screen_recommendations(self.ctx, style=strategy, asset_type=asset_type, limit=6,
                                                 max_budget=budget, **({"paper_only": True} if self._scheduled else {}))
            except Exception as exc:
                err_msg = f"选股服务执行失败（{strategy}）：{exc}"
                self.ctx.db.add_autotrade_log(event="ERROR", mode=mode, detail=err_msg)
                actions.append({"code": "", "name": strategy, "event": "ERROR", "detail": err_msg})
                return actions
            scr_items = list(scr.get("items") or [])
            if self._scheduled:
                from .pool_tracking import record_scan
                record_scan(self.ctx.db,scr.get("observed",scr_items),now_cn())
            if self._scheduled and not scr_items:
                actions.append(dict(code="", name=strategy, event="ERROR" if scr.get("failed_count") else "SKIP",
                                    detail="行情不完整" if scr.get("failed_count") else "无符合预算和筛选条件的标的"))
            # G25：将选股结果作为参考卡候选缓存的正式生产者（同时透传 capital_plan）
            self.ctx.db.set_kline_cache(
                "paper:screen" if self._scheduled or strategy == rotation.AUTO else _THS_CANDIDATES_CACHE_KEY,
                {"strategy": strategy, "items": scr_items, "capital_plan": scr.get("capital_plan")},
            )
            for it in scr_items:
                c_it = normalize_code(str(it.get("code") or ""))
                # G26：无论是否满足 BUY，均计入本轮已扫描 planned_symbols
                if run_stats is not None and c_it:
                    run_stats.setdefault("planned_symbols", set()).add(c_it)
                exec_ok, exec_reason = self._quote_check(it, c_it)
                if not exec_ok:
                    smsg = f"选股结果不可执行（{exec_reason or '行情过期/非当日'}），拒绝自动买入：{it.get('name', c_it)}"
                    self.ctx.db.add_autotrade_log(event="STALE", code=c_it, name=str(it.get("name") or c_it), mode=mode, detail=smsg)
                    actions.append({"code": c_it, "name": str(it.get("name") or c_it), "event": "STALE", "detail": smsg})
                    continue
                if bool(it.get("hard_veto")):
                    vmsg = f"选股结果命中代码硬排雷，强制拒绝自动买入：{it.get('name', c_it)}"
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=c_it, name=str(it.get("name") or c_it), mode=mode, detail=vmsg)
                    actions.append({"code": c_it, "name": str(it.get("name") or c_it), "event": "BLOCKED", "detail": vmsg})
                    continue
                if self._scheduled:
                    actions.append(dict(code=c_it, name=it["name"], event="CHECK",
                                        detail=f'{it["score"]} 分 · {it.get("badge", it["action"])} · '
                                        + "，".join(it.get("reasons", [])[:2])))
                if str(it.get("action") or "").upper() == "BUY":
                    candidates.append(
                        {
                            "code": c_it,
                            "name": it["name"],
                            "is_etf": bool(it.get("is_etf")),
                            "price": float(it.get("last_price") or 0.0),
                            "stop_loss": float(it.get("stop_loss") or 0.0),
                            "reason": f"{it.get('style_label') or strategy}·评分{it.get('score')}",
                        }
                    )
        else:
            wl_items = self.ctx.db.list_watchlist()
            if run_stats is not None:
                for w in wl_items:
                    run_stats.setdefault("planned_symbols", set()).add(normalize_code(w["code"]))
            for w in wl_items:
                w_code = normalize_code(w["code"])
                w_name = str(w.get("name") or w_code)
                try:
                    ana = analyze_fn(w_code)
                    exec_ok, exec_reason = self._quote_check(ana, w_code)
                    if not exec_ok:
                        smsg = exec_reason or f"自选标的行情已过期/非当日，跳过：{w_name}"
                        self.ctx.db.add_autotrade_log(event="STALE", code=w_code, name=w_name, mode=mode, detail=smsg)
                        actions.append({"code": w_code, "name": w_name, "event": "STALE", "detail": smsg})
                        continue
                    dec = ana["decision"]
                    price_map[w_code] = float(dec["last_price"])
                    if self._scheduled:
                        actions.append(dict(code=w_code, name=w_name, event="CHECK",
                                            detail=dec.get("headline") or dec["action"]))
                        if ana.get("hard_veto") or dec.get("hard_veto"):
                            actions.append(dict(code=w_code, name=w_name, event="BLOCKED", detail="风险排除"))
                            continue
                    if dec["action"] == "BUY":
                        plan = dec.get("plan") or {}
                        candidates.append(
                            {
                                "code": w_code,
                                "name": ana["name"],
                                "is_etf": bool(ana["is_etf"]),
                                "price": float(dec["last_price"]),
                                "stop_loss": float(plan.get("stop_loss") or 0.0),
                                "reason": f"自选池绿灯·{dec['headline']}",
                            }
                        )
                except Exception as exc:
                    emsg = f"自选标的行情拉取失败：{exc}"
                    self.ctx.db.add_autotrade_log(event="ERROR", code=w_code, name=w_name, mode=mode, detail=emsg)
                    actions.append({"code": w_code, "name": w_name, "event": "ERROR", "detail": emsg})
                    continue

        if not candidates:
            self.ctx.db.add_autotrade_log(
                event="SKIP",
                mode=mode,
                detail=f"策略「{strategy}」本轮未扫到严格满足绿灯条件的标的，空仓观望。",
            )
            return actions

        equity = (
            self.ctx.paper._estimate_total_equity(price_map)
            if mode == "paper"
            else float(self.ctx.db.get_real_account().get("deposited_capital") or 0.0)
        )
        for cand in candidates:
            if max_daily_buys > 0 and daily_state["today_buys"] >= max_daily_buys:
                if self._scheduled:
                    actions.append(dict(code=cand["code"],name=cand["name"],event="BLOCKED",detail="每日模拟新开仓已满"))
                    continue
                break
            # G07：选股/取价完成后再次复核交易时段，严禁跨收盘新开仓
            if enforce_trading_hours and not is_cn_trading_time() and (mode == "qmt" or not allow_after_hours_demo):
                close_msg = "扫描期间已跨过交易时段收盘，中止本轮新开仓"
                self.ctx.db.add_autotrade_log(event="SKIP", mode=mode, detail=close_msg)
                actions.append({"code": normalize_code(cand["code"]), "name": cand["name"], "event": "SKIP", "detail": close_msg})
                break
            # M02：若存在历史在途 QMT 买单且预留金额未知，暂停新开仓等待对账
            if mode == "qmt" and self.ctx.db.has_unknown_reserved_buy("qmt"):
                unk_msg = "存在历史在途买入委托但预留金额未知，请先完成实盘账户对账后再新开仓"
                self.ctx.db.add_autotrade_log(event="BLOCKED", code=normalize_code(cand["code"]), name=cand["name"], mode=mode, detail=unk_msg)
                actions.append({"code": normalize_code(cand["code"]), "name": cand["name"], "event": "BLOCKED", "detail": unk_msg})
                break
            code = normalize_code(cand["code"])
            if mode == "paper" and code in positions:
                if self._scheduled:
                    actions.append(dict(code=code, name=cand["name"], event="SKIP", detail="已有持仓，不重复开仓"))
                continue
            price = float(cand["price"])
            if price <= 0:
                continue
            is_etf = bool(cand["is_etf"])
            acc_now = self.ctx.db.get_account()
            if mode == "paper":
                cash_avail = float(acc_now["cash"])
            else:
                raw_cash = float(self.ctx.db.get_real_account().get("cash") or 0.0)
                reserved_cash = self.ctx.db.get_reserved_buy_amount("qmt", 0)
                cash_avail = max(0.0, raw_cash - reserved_cash)
            target_yuan = min(
                float(cfg.get("max_single_order_yuan", 20000)),
                equity * float(cfg.get("max_single_pos_pct", 0.20)),
                cash_avail * (1.0 if mode == "qmt" else 0.98),
            )
            if strategy in (rotation.AUTO,*rotation.DUAL):
                cap = float(scr["market_regime"]["max_pos_pct"]) / 100
                if strategy in rotation.DUAL:
                    from .pool_tracking import phase
                    cap *= phase(now_cn().strftime("%H:%M"))
                    target_yuan = min(target_yuan,equity*.25)
                invested = max(0, equity - cash_avail)
                target_yuan = min(target_yuan, max(0, equity * cap - invested))
            lot_fee = calc_fee(price * 100.0, "BUY", is_etf, risk_cfg=cfg)
            qty = int(target_yuan // (price * 100.0 + lot_fee)) * 100
            if qty < 100:
                if self._scheduled:
                    actions.append(dict(code=code, name=cand["name"], event="BLOCKED", detail=f"本轮可分配 ¥{target_yuan:.2f}，不足一手含费 ¥{price*100+lot_fee:.2f}"))
                self.ctx.db.add_autotrade_log(
                    event="SKIP",
                    code=code,
                    name=cand["name"],
                    mode=mode,
                    detail=f"绿灯出现但资金（已扣除在途预留）或单仓上限不足买 1 手（约 ¥{price * 100 + lot_fee:.2f}）。",
                )
                continue

            # 若计算出的 qty 含总手续费略超现金，按手数回退（F17）
            est_amt = round(qty * price + calc_fee(qty * price, "BUY", is_etf, risk_cfg=cfg), 2)
            while qty >= 100 and est_amt > cash_avail + 1e-6:
                qty -= 100
                est_amt = round(qty * price + calc_fee(qty * price, "BUY", is_etf, risk_cfg=cfg), 2) if qty >= 100 else 0.0
            if qty < 100:
                if self._scheduled:
                    actions.append(dict(code=code, name=cand["name"], event="BLOCKED", detail="模拟现金或仓位不足一手"))
                self.ctx.db.add_autotrade_log(
                    event="SKIP",
                    code=code,
                    name=cand["name"],
                    mode=mode,
                    detail=f"扣除在途预留与预估手续费后不足买 1 手（可用 ¥{cash_avail:.2f}）。",
                )
                continue

            date_key = str(acc_now["sim_date"]) if mode == "paper" else today_str()
            strat_attempt = self.ctx.db.next_strategy_attempt_no(mode, exec_sess, strategy, date_key, code, "BUY")
            strat_intent_key = f"strat:{mode}:{exec_sess}:{strategy}:{date_key}:{code}:BUY:a{strat_attempt}"
            # 发送前先原子预留 pending 意图并同事务复核实时急停、全账户日上限与在途资金（E02/F06/F16/F17）
            ok_resv, blocker = self.ctx.db.reserve_order_intent(
                {
                    "intent_key": strat_intent_key,
                    "broker_mode": mode,
                    "session_id": exec_sess,
                    "code": code,
                    "name": cand["name"],
                    "side": "BUY",
                    "strategy": strategy,
                    "signal_date": date_key,
                    "qty": qty,
                    "est_amount": est_amt,
                    "result_msg": "策略信号已预留发送锁（pending），等待网关回报",
                },
                max_daily_buys=max_daily_buys,
                enforce_cash_cap=(mode == "qmt"),
            )
            if not ok_resv:
                b_stat = str((blocker or {}).get("status") or "pending")
                if b_stat == "daily_cap_reached":
                    cap_msg = f"已达每日自动新开仓上限（{blocker.get('today_buys')}/{blocker.get('max_daily_buys')} 笔），并发复核已拦截"
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=cand["name"], mode=mode, detail=cap_msg)
                    actions.append({"code": code, "name": cand["name"], "event": "BLOCKED", "detail": cap_msg})
                    break
                if b_stat == "emergency_stop":
                    stop_msg = "一键急停已开启，策略并发复核已中止本轮买入"
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=cand["name"], mode=mode, detail=stop_msg)
                    actions.append({"code": code, "name": cand["name"], "event": "BLOCKED", "detail": stop_msg})
                    break
                if b_stat == "insufficient_reserved_cash":
                    cash_msg = (
                        f"扣除在途买入预留 ¥{blocker.get('reserved', 0)} 后可用现金不足以支付本笔 ¥{blocker.get('need', 0)}"
                        f"（账户现金 ¥{blocker.get('cash', 0)}），已拦截"
                    )
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=cand["name"], mode=mode, detail=cash_msg)
                    actions.append({"code": code, "name": cand["name"], "event": "BLOCKED", "detail": cash_msg})
                    continue
                if b_stat == "unknown_reserved_cash":
                    unk_msg = str((blocker or {}).get("error") or "存在历史在途买入委托但预留金额未知，请先完成实盘对账")
                    self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=cand["name"], mode=mode, detail=unk_msg)
                    actions.append({"code": code, "name": cand["name"], "event": "BLOCKED", "detail": unk_msg})
                    break
                skip_msg = f"同一策略信号已存在委托意图（{b_stat}），拒绝重复提交。"
                self.ctx.db.add_autotrade_log(event="SKIP", code=code, name=cand["name"], mode=mode, detail=skip_msg)
                actions.append({"code": code, "name": cand["name"], "event": "SKIP", "detail": skip_msg})
                continue

            strat_kwargs: dict[str, Any] = dict(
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
            if mode == "paper":
                strat_kwargs["expected_session_id"] = exec_sess
            res = self._safe_place_order(broker, **strat_kwargs)
            outcome = _classify_order_outcome(res, mode, requested_qty=qty)
            msg = res.get("message") or res.get("error") or ""
            detail_obj = res.get("detail") if isinstance(res.get("detail"), dict) else {}
            ext_id = str(detail_obj.get("order_id") or res.get("order_id") or "")

            def _persist_strat_intent(intent_item: dict[str, Any]) -> None:
                try:
                    self.ctx.db.upsert_order_intent(intent_item)
                except Exception as exc:
                    emsg = f"后置更新策略意图失败（pending意图仍保护防重）：{exc}"
                    self.ctx.db.add_autotrade_log(event="ERROR", code=code, name=cand["name"], mode=mode, detail=emsg)
                    actions.append({"code": code, "name": cand["name"], "event": "ERROR", "detail": emsg})

            closed_partial=mode=="paper" and outcome=="partial" and res.get("status")=="partial_cancelled"
            if outcome == "filled" or closed_partial:
                filled_qty = int(res.get("filled_qty") or detail_obj.get("filled_qty") or qty)
                daily_state["today_buys"] += 1
                positions[code] = {"code": code}
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": filled_qty,
                        "remaining_qty": 0,
                        "status": "partial_cancelled" if closed_partial else "filled",
                        "external_order_id": ext_id,
                        "est_amount": est_amt,
                        "result_msg": msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="BUY", code=code, name=cand["name"], mode=mode, detail=msg)
                actions.append({"code": code, "name": cand["name"], "event": "BUY", "detail": msg})
                self._notify("Stock Pilot 自动买入", f"[{mode.upper()}] {msg}")
                self._attach_protection_orders(
                    code=code,
                    name=cand["name"],
                    is_etf=is_etf,
                    qty=filled_qty,
                    entry_price=price,
                    stop_loss=float(cand.get("stop_loss") or 0.0),
                    cfg=cfg,
                    broker_mode=mode,
                    session_id=exec_sess,
                )
            elif outcome == "partial":
                filled_qty = int(res.get("filled_qty") or detail_obj.get("filled_qty") or 0)
                rem_qty = max(0, qty - filled_qty)
                daily_state["today_buys"] += 1
                full_msg = f"部分成交 {filled_qty}/{qty} 股，余量 {rem_qty} 股在途：{msg}"
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": filled_qty,
                        "remaining_qty": rem_qty,
                        "status": "partial",
                        "external_order_id": ext_id,
                        "est_amount": est_amt,
                        "result_msg": full_msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="PARTIAL", code=code, name=cand["name"], mode=mode, detail=full_msg)
                actions.append({"code": code, "name": cand["name"], "event": "PARTIAL", "detail": full_msg})
                self._notify("Stock Pilot 策略部分成交（余量在途）", f"[{mode.upper()}] {full_msg}")
            elif outcome == "submitted":
                daily_state["today_buys"] += 1
                full_msg = f"已报单待成交回报（未确认成交前不激活保护单）：{msg}"
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": qty,
                        "status": "submitted",
                        "external_order_id": ext_id,
                        "est_amount": est_amt,
                        "result_msg": full_msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="SUBMITTED", code=code, name=cand["name"], mode=mode, detail=full_msg)
                actions.append({"code": code, "name": cand["name"], "event": "SUBMITTED", "detail": full_msg})
                self._notify("Stock Pilot 策略已报单（待成交回报）", f"[{mode.upper()}] {full_msg}")
            elif outcome == "dry_run":
                dry_msg = f"演练成功，未发送真实委托：{msg}"
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": 0,
                        "status": "dry_run",
                        "est_amount": 0.0,
                        "result_msg": dry_msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="DRY_RUN", code=code, name=cand["name"], mode=mode, detail=dry_msg)
                actions.append({"code": code, "name": cand["name"], "event": "DRY_RUN", "detail": dry_msg})
                self._notify("Stock Pilot 演练记录（未报单）", f"[{mode.upper()}] {dry_msg}")
            elif outcome == "uncertain":
                daily_state["today_buys"] += 1
                unc_msg = f"委托回执未知（{msg}），已持久化冻结意图并停止本轮新开仓以免重复报单"
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": qty,
                        "status": "uncertain",
                        "est_amount": est_amt,
                        "result_msg": unc_msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="UNCERTAIN", code=code, name=cand["name"], mode=mode, detail=unc_msg)
                actions.append({"code": code, "name": cand["name"], "event": "UNCERTAIN", "detail": unc_msg})
                self._notify("Stock Pilot 委托回执未知（已暂停）", f"[{mode.upper()}] {unc_msg}")
                break
            else:
                _persist_strat_intent(
                    {
                        "intent_key": strat_intent_key,
                        "broker_mode": mode,
                        "session_id": exec_sess,
                        "code": code,
                        "name": cand["name"],
                        "side": "BUY",
                        "strategy": strategy,
                        "signal_date": date_key,
                        "qty": qty,
                        "filled_qty": 0,
                        "remaining_qty": 0,
                        "status": "rejected",
                        "est_amount": 0.0,
                        "result_msg": msg,
                    }
                )
                self.ctx.db.add_autotrade_log(event="BLOCKED", code=code, name=cand["name"], mode=mode, detail=msg)
                actions.append({"code": code, "name": cand["name"], "event": "BLOCKED", "detail": msg})

        return actions

    def run_tick(
        self,
        *,
        include_strategy: bool = True,
        include_conditions: bool = True,
        analyze_fn: Callable[[str], dict[str, Any]] | None = None,
        enforce_trading_hours: bool = False,
        allow_after_hours_demo: bool = False,
    ) -> dict[str, Any]:
        """执行一轮自动托管（可选交易时段门禁 + 对账门禁 + 分页条件单检查 + 可选策略扫描 + run_id 持久化）。"""
        with self._lock:
            if not self._scheduled and getattr(self.ctx, "paper_only", False) is True:
                return self.scheduled_tick(manual=True, strategy=include_strategy)
            t0 = time.time()
            run_id = f"run_{now_cn().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cfg = self.ctx.db.get_risk_config()
            mode, broker = self._active_broker(cfg)
            acc = self.ctx.db.get_account()
            cur_session = int(acc.get("session_id") or 1)

            # F09 / F10：盘后时，QMT 实盘桥接无论如何禁止委托；仅模拟盘显式传 allow_after_hours_demo=True 允许演练
            outside_blocked = enforce_trading_hours and not is_cn_trading_time() and (
                mode == "qmt" or not allow_after_hours_demo
            )
            if outside_blocked:
                msg = (
                    "当前非 A 股交易时段，实盘/QMT 模式严禁盘后提交委托（即使开启盘后演练也仅限模拟盘）。"
                    if mode == "qmt" and allow_after_hours_demo
                    else "当前非 A 股交易时段，已阻止执行委托（盘后仅允许模拟盘显式开启演练）。"
                )
                self.ctx.db.add_autotrade_log(event="SKIP", mode=mode, detail=msg)
                self._last_run_at = started_at
                self._last_run_summary = msg
                self._last_actions = []
                self.ctx.db.insert_autotrade_run(
                    {
                        "run_id": run_id,
                        "started_at": started_at,
                        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "duration_ms": int((time.time() - t0) * 1000),
                        "mode": mode,
                        "session_id": cur_session,
                        "status": "outside_trading_hours",
                        "summary": msg,
                    }
                )
                return {"ok": False, "run_id": run_id, "status_code": "outside_trading_hours", "ran_at": started_at, "mode": mode, "message": msg, "actions": []}

            if bool(cfg.get("emergency_stop")):
                msg = "🛑 「一键急停」已开启，本轮自动托管已中止，不会产生任何委托。"
                self.ctx.db.add_autotrade_log(event="BLOCKED", mode=mode, detail=msg)
                self._last_run_at = started_at
                self._last_run_summary = msg
                self._last_actions = []
                self.ctx.db.insert_autotrade_run(
                    {
                        "run_id": run_id,
                        "started_at": started_at,
                        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "duration_ms": int((time.time() - t0) * 1000),
                        "mode": mode,
                        "session_id": cur_session,
                        "status": "halted",
                        "summary": msg,
                    }
                )
                return {"ok": False, "run_id": run_id, "ran_at": started_at, "mode": mode, "message": msg, "actions": []}

            if mode == "paper":
                self.auto_unlock_t1_if_new_day()
                if bool(cfg.get("reconcile_pause_on_mismatch", True)):
                    rec = reconcile_paper_account(self.ctx.db)
                    if not rec["ok"]:
                        msg = f"账务对账异常，已暂停本轮模拟盘自动执行：{rec['summary']}"
                        self.ctx.db.add_autotrade_log(event="RECONCILE_BLOCK", mode=mode, detail=msg)
                        self.ctx.db.insert_autotrade_run(
                            {
                                "run_id": run_id,
                                "started_at": started_at,
                                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "duration_ms": int((time.time() - t0) * 1000),
                                "mode": mode,
                                "session_id": cur_session,
                                "status": "reconcile_blocked",
                                "error_count": len(rec["discrepancies"]),
                                "summary": msg,
                            }
                        )
                        return {"ok": False, "run_id": run_id, "ran_at": started_at, "mode": mode, "message": msg, "actions": [], "reconcile": rec}

            acc = self.ctx.db.get_account()
            cur_session = int(acc.get("session_id") or 1) if mode == "paper" else 0
            date_key = str(acc["sim_date"]) if mode == "paper" else today_str()
            daily_state = {
                "today_buys": self.ctx.db.count_today_auto_buys(date_key, mode=mode),
                "max_daily_buys": max(0, int(cfg.get("auto_max_daily_buys", 0))),
            }

            fn = analyze_fn or (lambda c: self.ctx.analyze_symbol(c, period="1d", force_refresh=False))
            price_map: dict[str, float] = {}
            actions: list[dict[str, Any]] = []
            run_stats: dict[str, Any] = {"planned_symbols": set()}

            conditions = self._check_condition_orders(
                    cfg=cfg,
                    mode=mode,
                    broker=broker,
                    analyze_fn=fn,
                    price_map=price_map,
                    daily_state=daily_state,
                    cur_session=cur_session,
                    run_stats=run_stats,
                    enforce_trading_hours=enforce_trading_hours,
                    allow_after_hours_demo=allow_after_hours_demo,
                ) if include_conditions else []
            actions.extend(conditions)
            if include_strategy:
                actions.extend(
                    self._run_strategy_scan(
                        cfg=cfg,
                        mode=mode,
                        broker=broker,
                        analyze_fn=fn,
                        price_map=price_map,
                        daily_state=daily_state,
                        cur_session=cur_session,
                        run_stats=run_stats,
                        enforce_trading_hours=enforce_trading_hours,
                        allow_after_hours_demo=allow_after_hours_demo,
                    )
                )

            finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            stale_cnt = sum(1 for a in actions if a.get("event") == "STALE")
            err_cnt = sum(1 for a in actions if a.get("event") in ("ERROR", "UNCERTAIN"))
            filled_cnt = sum(1 for a in actions if a.get("event") in ("BUY", "SELL"))
            blocked_cnt = sum(1 for a in actions if a.get("event") == "BLOCKED")
            sig_cnt = sum(1 for a in actions if a.get("event") in ("BUY", "SELL", "PARTIAL", "SUBMITTED", "DRY_RUN", "BLOCKED", "UNCERTAIN"))
            failed_syms = [f"{a.get('code') or a.get('name')}({a.get('event')})" for a in actions if a.get("event") in ("STALE", "ERROR", "UNCERTAIN")]
            run_status = "partial" if (stale_cnt > 0 or err_cnt > 0) else "ok"
            action_codes = {normalize_code(str(a.get("code") or "")) for a in actions if str(a.get("code") or "").strip()}
            planned_syms = {normalize_code(c) for c in (run_stats["planned_symbols"] | set(price_map.keys()) | action_codes) if c}
            planned_total = len(planned_syms)
            summary = (
                f"[{run_id}] 完成（{'QMT' if mode == 'qmt' else '模拟盘'}）："
                f"计划 {planned_total}，信号 {sig_cnt}，成交 {filled_cnt}，拦截 {blocked_cnt}，过期 {stale_cnt}，异常 {err_cnt}。"
            )
            self.ctx.db.insert_autotrade_run(
                {
                    "run_id": run_id,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_ms": int((time.time() - t0) * 1000),
                    "mode": mode,
                    "session_id": cur_session,
                    "status": run_status,
                    "planned_count": planned_total,
                    "ok_count": len(price_map),
                    "stale_count": stale_cnt,
                    "error_count": err_cnt,
                    "signal_count": sig_cnt,
                    "filled_count": filled_cnt,
                    "blocked_count": blocked_cnt,
                    "failed_symbols": failed_syms[:20],
                    "summary": summary,
                }
            )
            self._last_run_at = finished_at
            self._last_run_summary = summary
            self._last_actions = actions
            return {
                "ok": True,
                "run_id": run_id,
                "conditions": conditions, "strategy": actions[len(conditions):],
                "status_code": run_status,
                "ran_at": finished_at,
                "mode": mode,
                "message": summary,
                "actions": actions,
            }

    def get_status(self) -> dict[str, Any]:
        cfg = self.ctx.db.get_risk_config()
        acc = self.ctx.db.get_account()
        cur_session = int(acc.get("session_id") or 1)
        profile_id = str(cfg.get("broker_fee_profile") or "datong_etf_free5")
        preset = BROKER_FEE_PRESETS.get(profile_id, BROKER_FEE_PRESETS["datong_etf_free5"])
        rates = resolve_fee_rates(cfg)
        mode, _ = self._active_broker(cfg)
        positions = self.ctx.db.list_positions()
        orders = self.ctx.db.list_condition_orders(limit=500)
        active_cnt = sum(
            1 for o in orders
            if o["status"] == "active"
            and o.get("broker_mode", "paper") == mode
            and (mode != "paper" or int(o.get("session_id") or 1) == cur_session)
        )
        date_key = str(acc["sim_date"]) if mode == "paper" else today_str()
        realized_today = self.ctx.db.get_daily_realized_pnl(acc["sim_date"])
        equity = self.ctx.paper._estimate_total_equity()
        max_loss_yuan = round(equity * float(cfg.get("max_daily_loss_pct", 0.02)), 2)
        last_run_db = self.ctx.db.get_last_autotrade_run()
        rec = reconcile_paper_account(self.ctx.db)
        cal = get_trading_phase()

        return {
            "enabled": bool(cfg.get("auto_pilot_enabled", False)),
            "emergency_stop": bool(cfg.get("emergency_stop", False)),
            "in_trading_time": bool(cal["in_trading_session"]),
            "calendar": cal,
            "reconcile": rec,
            "last_run": last_run_db,
            "recent_runs": self.ctx.db.list_autotrade_runs(limit=15),
            "broker_mode": str(cfg.get("broker_mode") or "paper"),
            "active_engine": mode,
            "session_id": cur_session,
            "qmt_bridge_url": str(cfg.get("qmt_bridge_url") or ""),
            "broker_fee_profile": profile_id,
            "broker_fee_label": preset["label"],
            "broker_fee_note": preset["note"],
            "fee_rates": rates,
            "fee_presets": list(BROKER_FEE_PRESETS.values()),
            "auto_strategy": str(cfg.get("auto_strategy") or "etf_rotation"),
            "auto_interval_sec": int(cfg.get("auto_interval_sec") or 300),
            "auto_max_daily_buys": int(cfg.get("auto_max_daily_buys", 0)),
            "auto_attach_conditions": bool(cfg.get("auto_attach_conditions", True)),
            "condition_check_sec": cfg.get("condition_interval_sec", self.CONDITION_CHECK_SEC),
            "active_condition_count": active_cnt,
            "last_run_at": self._last_run_at or (last_run_db["finished_at"] if last_run_db else ""),
            "last_run_summary": self._last_run_summary or (last_run_db["summary"] if last_run_db else ""),
            "last_actions": self._last_actions,
            "account": acc,
            "paper_equity": equity,
            "paper_positions_count": len(positions),
            "today_auto_buys": self.ctx.db.count_today_auto_buys(date_key, mode=mode),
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
                    "label": "单日已实现亏损熔断",
                    "ok": realized_today > -max_loss_yuan if max_loss_yuan > 0 else True,
                    "value": f"今日 {realized_today:+.2f} / -¥{max_loss_yuan:.0f}",
                },
            ],
            "condition_orders": orders,
            "logs": self.ctx.db.list_autotrade_logs(limit=60),
            "ths_cards": build_ths_condition_cards(self.ctx, refresh_screener=False),
        }


def build_ths_condition_cards(ctx: Any, *, refresh_screener: bool = True, screen=None) -> list[dict[str, Any]]:
    """生成「同花顺 App 云条件单参数参考卡」（参数已生成，需在手机客户端设置并核对生效状态）。

    refresh_screener=False 时（如 get_status 轮询）绝不重复触发 screen_recommendations，仅复用已有买入卡缓存（F23）。
    """
    cfg = ctx.db.get_risk_config()
    profile_id = str(cfg.get("broker_fee_profile") or "datong_etf_free5")
    preset = BROKER_FEE_PRESETS.get(profile_id, BROKER_FEE_PRESETS["datong_etf_free5"])
    default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
    min_tp_pct = float(cfg.get("min_take_profit_pct", 1.0))
    trail_pct = max(0.8, round(min_tp_pct * 0.8, 2))
    cards: list[dict[str, Any]] = []

    # 1. 为真实持仓生成「止盈止损 + 回落卖出」参考参数卡
    for h in ctx.db.list_holdings(status="open"):
        if h.get("account_type", "real") != "real":
            continue
        code = normalize_code(h["code"])
        is_etf = bool(h.get("is_etf"))
        qty = int(h.get("qty") or 0)
        avg_cost = float(h.get("avg_cost") or 0.0)
        if screen is not None:
            qty = min(qty, ctx.db.available_to_sell(h, market.now_cn().date().isoformat()))
        if qty <= 0 or avg_cost <= 0:
            continue
        prec = 3 if is_etf else 2
        stored_sl = float(h.get("stop_loss") or 0.0)
        sl = stored_sl if stored_sl > 0 else round(avg_cost * (1.0 - default_sl_pct), prec)
        tp = round(avg_cost * (1.0 + max(0.02, min_tp_pct / 100.0 + 0.01)), prec)
        be_trigger = round(avg_cost * 1.012, prec)
        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            last_price = float(ana["decision"]["last_price"])
            qf = evaluate_quote_freshness(ana)
        except Exception:
            continue
        if last_price <= 0 or (screen is not None and (qf["state"] != "live" or ana.get("suspended"))):
            continue
        buy_fee = calc_fee(qty * avg_cost, "BUY", is_etf, risk_cfg=cfg)
        sell_fee = calc_fee(qty * tp, "SELL", is_etf, risk_cfg=cfg)
        rt_fee = round(buy_fee + sell_fee, 2)
        rt_pct = round(rt_fee / (qty * avg_cost) * 100.0, 3)

        copy_text = (
            f"【同花顺·止盈止损参考参数】{preset['label']}\n"
            f"证券：{h['name']} ({code})\n"
            f"卖出数量：{qty} 股/份\n"
            f"止损价：≤ ¥{_fmt_price(sl, is_etf)}\n"
            f"止盈价：≥ ¥{_fmt_price(tp, is_etf)}\n"
            f"委托方式：对手价 / 市价（卖出）\n"
            f"在券商核对可卖数量、委托方式和有效期，避免重复挂单\n"
            f"估算往返费用：¥{rt_fee:.2f}（约 {rt_pct:.2f}%）"
        )
        cards.append(
            {
                "quote_freshness": qf,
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
                "summary": f"参数已生成（未自动挂单）：跌破 ¥{_fmt_price(sl, is_etf)} 止损，涨到 ¥{_fmt_price(tp, is_etf)} 止盈。",
                "copy_text": copy_text,
            }
        )

        trail_copy = (
            f"【同花顺·回落卖出参考参数】{preset['label']}\n"
            f"证券：{h['name']} ({code})\n"
            f"卖出数量：{qty} 股/份\n"
            f"触发基准价：≥ ¥{_fmt_price(be_trigger, is_etf)}（浮盈约 +1.2% 后激活）\n"
            f"回落幅度：{trail_pct:.2f}%\n"
            f"委托方式：对手价（卖出）\n"
            f"在券商核对可卖数量、委托方式和有效期，避免重复挂单\n"
            f"同一持仓的卖出方案请勿重复挂单"
        )
        cards.append(
            {
                "quote_freshness": qf,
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
                "summary": f"参数已生成（未自动挂单）：涨到 ¥{_fmt_price(be_trigger, is_etf)} 以上回落 {trail_pct:.2f}% 卖出。",
                "copy_text": trail_copy,
            }
        )

    # 2. 为已分配数量的候选生成「股价条件买入参考卡」（G10/G25/F23：统一复用候选缓存并始终按实时现金过滤）
    real_acc = ctx.db.get_real_account()
    raw_cash = real_acc.get("cash")
    budget = max(0.0, float(raw_cash)) if raw_cash is not None else max(0.0, float(cfg.get("usable_budget") or 0.0))
    strategy = str(cfg.get("auto_strategy") or "etf_rotation")
    if strategy not in ("etf_rotation", "ashare_steady"):
        strategy = "etf_rotation"
    asset_type = "etf" if strategy == "etf_rotation" else "stock"

    cand_items: list[dict[str, Any]] | None = None
    cap_plan_meta: dict[str, Any] | None = None
    if screen is not None:
        cand_items = screen.get("items") or []
        cap_plan_meta = screen.get("capital_plan") or {}
    elif not refresh_screener:
        cached_cands = ctx.db.get_kline_cache(_THS_CANDIDATES_CACHE_KEY)
        if (
            cached_cands
            and isinstance(cached_cands[0], dict)
            and (time.time() - cached_cands[1] < 1800)
            and cached_cands[0].get("strategy") == strategy
            and isinstance(cached_cands[0].get("items"), list)
        ):
            cand_items = list(cached_cands[0]["items"])
            cp_raw = cached_cands[0].get("capital_plan")
            if isinstance(cp_raw, dict):
                cap_plan_meta = cp_raw
                if cp_raw.get("suggested_buys"):
                    cache = cached_cands[0]
                    cap_plan_meta = build_daily_capital_plan(
                        ctx, cand_items, cache.get("regime") or {"max_pos_pct": 20},
                        budget_cap=min(float(cfg.get("usable_budget") or 0), float(cache.get("budget", budget))))
        else:
            return cards
    else:
        try:
            scr = screen_recommendations(
                ctx,
                style=strategy,
                asset_type=asset_type,
                limit=3,
                max_budget=budget,
            )
            cand_items = list(scr.get("items") or [])
            cp_raw = scr.get("capital_plan")
            if isinstance(cp_raw, dict):
                cap_plan_meta = cp_raw
            ctx.db.set_kline_cache(
                _THS_CANDIDATES_CACHE_KEY,
                {"strategy": strategy, "items": cand_items, "capital_plan": cap_plan_meta,
                 "regime": scr.get("market_regime"), "budget": budget},
            )
        except Exception as exc:
            cards.append(
                {
                    "id": "buy-pick-error",
                    "kind": "ERROR",
                    "badge": "⚠️ 选股服务异常",
                    "broker_label": preset["label"],
                    "code": "",
                    "name": "买入参考卡生成失败",
                    "is_etf": False,
                    "qty": 0,
                    "last_price": 0.0,
                    "roundtrip_fee": 0.0,
                    "roundtrip_fee_pct": 0.0,
                    "ths_path": "请检查数据源/网络或稍后重试",
                    "summary": f"拉取买入候选失败：{exc}（与「今日无信号」不同）",
                    "copy_text": f"选股服务异常：{exc}",
                }
            )
            return cards

    # H35：若资金计划已判定暂停开新仓（如回撤超 -3%、仓位超上限、估值未知），绝不另出可复制 BUY_LIMIT 卡
    pause_buy = bool(isinstance(cap_plan_meta, dict) and not (cap_plan_meta.get("suggested_buys") or []))
    if not pause_buy:
        dep_cap = float(real_acc.get("deposited_capital") or 0.0)
        open_real_list = [h for h in ctx.db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
        if dep_cap > 0 and not open_real_list and ((budget - dep_cap) / dep_cap * 100.0 <= -3.0):
            pause_buy = True

    allocations = {b["code"]: b for b in (cap_plan_meta or {}).get("suggested_buys", [])}
    if budget > 0 and not pause_buy and cand_items and not cfg.get("emergency_stop"):
        for it in cand_items:
            if it.get("action") != "BUY" or bool(it.get("hard_veto")):
                continue
            # H06 / H41：无论实时筛选还是读缓存，均逐条复核行情新鲜度与可执行性，过期候选绝不生成买卡
            if bool(it.get("is_stale")) or str(it.get("quote_quality") or "").lower() in ("stale", "expired", "invalid", "unavailable") or is_stale_quote(it):
                continue
            if (it.get("last_bar_date") or it.get("market_time") or isinstance(it.get("bars"), list)) and not is_executable_quote(it)[0]:
                continue
            code = normalize_code(it["code"])
            is_etf = bool(it.get("is_etf"))
            prec = 3 if is_etf else 2
            last_p = float(it.get("last_price") or 0.0)
            if last_p <= 0:
                continue
            b = allocations.get(code) or {}
            dc = b.get("decision_contract") or {}
            qf_it = evaluate_quote_freshness(it)
            if not (dc.get("allow_new_buy") and dc.get("quote_state") == qf_it["state"] == "live"
                    and b.get("price") == last_p and 0 < b.get("est_cost", 0) <= budget):
                # 旧缓存仅保留候选标识，不能提供数量或可复制参数。
                if cap_plan_meta is None and calc_fee(last_p*100, "BUY", is_etf, cfg) + last_p*100 <= budget:
                    cards.append({"id": f"buy-pick-{code}", "kind": "BUY_LIMIT", "code": code,
                                  "qty": 0, "copy_text": "", "decision_contract": {"allow_new_buy": False}})
                continue
            buy_p = b["price"]
            qty = b["suggested_qty"]
            sl, tp = b["stop_loss"], b["target_price"]
            rt_fee, rt_pct = b["roundtrip_fee"], b["roundtrip_fee_pct"]
            copy_buy = (
                f"【同花顺·股价条件参考】{preset['label']}\n"
                f"证券：{it['name']} ({code})\n"
                f"价格上限：¥{_fmt_price(buy_p, is_etf)}，数量上限：{qty} 股/份\n"
                f"预计支出：¥{b['est_cost']:.2f}（含买入费用 ¥{b['buy_fee']:.2f}）\n"
                f"止损参考：¥{_fmt_price(sl, is_etf)}，目标参考：¥{_fmt_price(tp, is_etf)}\n"
                f"核验有效至 {dc['valid_until']}，价格或账户变化后请重新核对。"
            )
            cards.append(
                {
                    "id": f"buy-pick-{code}",
                    "kind": "BUY_LIMIT",
                    "badge": "🟢 符合规则待核对",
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
                    "quote_freshness": qf_it,
                    "decision_contract": dc,
                    "ths_path": "同花顺 → 交易 → 条件单 → 股价条件（买入）",
                    "summary": "仅供核对，未挂单。往返费用按同价估算。",
                    "copy_text": copy_buy,
                }
            )
            if screen is None:
                break

    return cards
