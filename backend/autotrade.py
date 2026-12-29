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
from . import market
from .broker import PaperBroker
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from .calendar_cn import get_trading_phase, is_calendar_known, is_cn_trading_time, is_trading_day, market_open, now_cn
from .config import BROKER_FEE_PRESETS, calc_fee, normalize_code, resolve_fee_rates
from .datasources import send_webhook_notification
from .db import today_str
from .market import evaluate_quote_freshness, is_executable_quote, is_stale_quote
from .reconcile import reconcile_paper_account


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
        self._stop_evt.clear()

    def stop(self) -> None:
        self._stop_evt.set()

    def _active_broker(self, cfg: dict[str, Any]) -> tuple[str, Any]:
        if self._scheduled or getattr(self.ctx, "paper_only", False) is True:
            return "paper", self.ctx.paper
        mode = str(cfg.get("broker_mode") or "paper").lower()
        if mode == "qmt" and str(cfg.get("qmt_bridge_url") or "").strip():
            return "qmt", self.ctx.qmt
        return "paper", self.ctx.paper

    def scheduled_tick(self, *, manual=False, strategy=True):
        if not manual:
            return None
        db = self.ctx.db
        with self._lock:
            now = now_cn()
            cfg = db.get_risk_config()
            if (not market_open(now) or not cfg.get("auto_pilot_enabled")
                    or cfg.get("emergency_stop") or cfg.get("broker_mode", "paper") != "paper"):
                return dict(ok=False, message="仅在交易时段且模拟托管已开启、未急停时可以执行", actions=[])
            jobs = ["conditions", "strategy"] if strategy else ["conditions"]
            self._scheduled = True
            self._evidence = {}
            try:
                if (not isinstance(self.ctx.paper, PaperBroker) or cfg.get("broker_mode") != "paper"
                        or not cfg.get("auto_pilot_enabled") or cfg.get("emergency_stop")
                        or db.get_account()["sim_date"] > str(now.date())):
                    result = dict(ok=False, message="模拟账户日期或托管状态异常，本轮中止")
                else:
                    result = self.run_tick(include_strategy="strategy" in jobs,
                                           include_conditions="conditions" in jobs,
                                           enforce_trading_hours=True)
                return result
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
        if qty <= 0 or not bool(cfg.get("auto_attach_conditions", False)):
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
            default_sl_pct = float(cfg.get("default_stop_loss_pct", 0.0) or 0.0) / 100.0
            sl = float(stop_loss) if stop_loss > 0 else (round(entry_price * (1.0 - default_sl_pct), prec) if default_sl_pct > 0 else 0.0)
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
                            or not market_open(now_cn()) or not cfg.get("auto_pilot_enabled")
                            or cfg.get("emergency_stop") or cfg.get("broker_mode", "paper") != "paper"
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

        # 自动选股扫描已移除；此处仅检查模拟盘已有持仓中用户显式设置的止损价。
        if mode == "paper":
            positions = {p["code"]: p for p in self.ctx.db.list_positions()}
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
                    actions.append({"code": code, "name": pos["name"], "event": "STALE", "detail": exec_reason or "行情过期"})
                    continue
                price = float(ana["decision"]["last_price"])
                price_map[code] = price
                pm = (ana["decision"].get("position_metrics"))
                if not pm or pm["avail_qty"] <= 0:
                    continue
                pos_pid = str(pos.get("position_id") or "")
                if price > float(pos.get("peak_price") or 0):
                    self.ctx.db.update_position_peak_if_session(code, price, exec_sess, expected_position_id=pos_pid or None)
                if pm["hit_stop"]:
                    res = self._safe_place_order(
                        broker,
                        code=code,
                        name=pos["name"],
                        is_etf=pos["is_etf"],
                        side="SELL",
                        qty=pm["avail_qty"],
                        price=price,
                        reason=f"触及自设止损线 ¥{pm['stop_loss']}",
                        signal_type="auto_stop_loss",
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
        return actions

    def _legacy_removed_strategy_scan(self) -> list[dict[str, Any]]:
        return []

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
                    "label": "硬拦截门禁",
                    "ok": True,
                    "value": "已解除硬拦截",
                },
                {
                    "id": "max_pos",
                    "label": "单票仓位上限",
                    "ok": True,
                    "value": f"{int(float(cfg.get('max_single_pos_pct', 1.0)) * 100)}%",
                },
                {
                    "id": "max_order",
                    "label": "单笔金额上限",
                    "ok": True,
                    "value": f"¥{int(float(cfg.get('max_single_order_yuan', 0))):,}",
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
    """旧版条件单自动筛选参考卡已移除。"""
    return []
