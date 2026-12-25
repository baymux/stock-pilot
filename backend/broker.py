# -*- coding: utf-8 -*-
from __future__ import annotations

"""可插拔交易执行层、5 道风控保险丝、A 股模拟盘与自动策略巡检。

架构设计：
  - BrokerAdapter：统一抽象接口，策略大脑不直接耦合任何券商客户端。
  - PaperBroker：默认内置的 A 股模拟撮合引擎（10 万本金、T+1、100 股、真实费率）。
  - QMTBridgeBroker：预留对接券商 MiniQMT / PTrade HTTP 桥接网关的实盘适配器。
  - RiskGuard：5 道硬风控保险丝（急停、单票仓位、单笔金额、单日亏损熔断、防重复下单）。
  - AutoPilot：一键执行一轮模拟自动巡检，直观演示自动买卖与风控拦截。
"""

import json
import math
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Any, Callable

from .config import calc_fee, normalize_code
from .db import Database, now_str, today_str
from .market import is_executable_quote, is_stale_quote


class RiskGuard:
    """5 道硬风控保险丝 + 红绿灯买入纪律门禁。"""

    def __init__(self, db: Database):
        self.db = db

    def check_order(
        self,
        *,
        code: str,
        side: str,
        qty: int,
        price: float,
        total_equity: float,
        existing_pos_value: float = 0.0,
        strategy_action: str | None = None,
        ignore_gate: bool = False,
        source: str = "manual",
        broker_mode: str = "paper",
    ) -> tuple[bool, str, bool]:
        """返回 (allowed, message, discipline_ok)。"""
        cfg = self.db.get_risk_config()
        side_u = side.upper()
        amount = qty * price
        bmode = str(broker_mode or "paper").lower()

        # 保险丝 1：一键急停
        if bool(cfg.get("emergency_stop")):
            return False, "🛑 已触发「一键急停」，所有下单委托（含自动策略）已被锁死！", False

        if qty <= 0 or qty % 100 != 0:
            return False, "A 股委托数量必须是 100 股（1 手）的正整数倍。", False

        if price <= 0:
            return False, "委托价格必须大于 0。", False

        # 保险丝 2：防重复下单冷却（同标的同方向；仅在模拟盘读取模拟 orders 表，避免污染 QMT）
        cooldown = int(cfg.get("duplicate_cooldown_sec", 60))
        if bmode != "qmt" and cooldown > 0 and source != "manual_override":
            last_order = self.db.get_last_order_for_code(code, side_u)
            if last_order:
                try:
                    last_dt = datetime.strptime(last_order["created_at"], "%Y-%m-%d %H:%M:%S")
                    elapsed = (datetime.now() - last_dt).total_seconds()
                    if 0 <= elapsed < cooldown:
                        wait_s = int(math.ceil(cooldown - elapsed))
                        return False, f"防重复下单保护：{code} 刚刚提交过{('买入' if side_u == 'BUY' else '卖出')}，请等待 {wait_s} 秒后再试。", False
                except Exception:
                    pass

        # 买入专项保险丝（卖出止损/落袋永远优先放行，不受亏损熔断和仓位限制阻碍）
        discipline_ok = True
        if side_u == "BUY":
            # 红绿灯硬门禁
            if strategy_action == "FORBID":
                discipline_ok = False
                if bool(cfg.get("enforce_gate", True)) and not ignore_gate:
                    return False, "🔴 纪律拦截：该标的当前处于「禁止买入（不抄底/不追高）」红灯区，已为你拦下这笔单子。", False

            # 保险丝 3：单日最大亏损熔断（G20：QMT 模式与模拟盘损益严格隔离）
            if bmode == "qmt":
                realized_today = self.db.get_real_daily_realized_pnl(today_str())
                mode_lbl = "实盘"
            else:
                acc = self.db.get_account()
                realized_today = self.db.get_daily_realized_pnl(acc["sim_date"])
                mode_lbl = "模拟"
            max_daily_loss_yuan = total_equity * float(cfg.get("max_daily_loss_pct", 0.02))
            if max_daily_loss_yuan > 0 and realized_today <= -max_daily_loss_yuan:
                return (
                    False,
                    f"当日亏损熔断：{mode_lbl}今日已亏 ¥{abs(realized_today):.2f}（达到总资产 "
                    f"{float(cfg.get('max_daily_loss_pct', 0.02)) * 100:.1f}% 熔断线），今日禁止再新开仓。",
                    False,
                )

            # 保险丝 4：单笔金额上限
            max_order = float(cfg.get("max_single_order_yuan", 20000))
            if max_order > 0 and amount > max_order:
                return False, f"风控拦截：单笔委托金额 ¥{amount:.2f} 超过上限 ¥{max_order:.2f}，请拆小分批试探。", False

            # 保险丝 5：单只标的仓位上限
            max_pos_pct = float(cfg.get("max_single_pos_pct", 0.20))
            max_pos_yuan = total_equity * max_pos_pct
            if total_equity > 0 and (existing_pos_value + amount) > max_pos_yuan * 1.005:
                return (
                    False,
                    f"风控拦截：买入后该标的持仓约 ¥{existing_pos_value + amount:.2f}，"
                    f"超过单票上限 {int(max_pos_pct * 100)}%（约 ¥{max_pos_yuan:.2f}）。",
                    False,
                )

        return True, "风控检查通过", discipline_ok


class BrokerAdapter(ABC):
    """交易适配器抽象基类（PaperBroker / QMTBridgeBroker 共用）。"""

    @abstractmethod
    def place_order(self, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        raise NotImplementedError


class PaperBroker(BrokerAdapter):
    """内置 A 股仿真交易引擎（10 万本金、严格 T+1、100 股整数倍、股票/ETF 真实费率）。"""

    def __init__(self, db: Database):
        self.db = db
        self.guard = RiskGuard(db)

    def _estimate_total_equity(self, price_map: dict[str, float] | None = None) -> float:
        acc = self.db.get_account()
        equity = float(acc["cash"])
        pmap = price_map or {}
        for pos in self.db.list_positions():
            p = pmap.get(pos["code"], float(pos["avg_cost"]))
            equity += int(pos["qty"]) * p
        return round(equity, 2)

    def health_check(self) -> dict[str, Any]:
        acc = self.db.get_account()
        return {
            "ok": True,
            "mode": "paper",
            "message": f"模拟盘运行正常（当前模拟交易日：{acc['sim_date']}，可用现金：¥{acc['cash']:.2f}）",
        }

    def place_order(
        self,
        *,
        code: str,
        name: str,
        is_etf: bool | int,
        side: str,
        qty: int,
        price: float,
        reason: str = "",
        signal_type: str = "",
        stop_loss: float = 0.0,
        strategy_action: str | None = None,
        ignore_gate: bool = False,
        source: str = "manual",
        price_map: dict[str, float] | None = None,
        expected_session_id: int | None = None,
        expected_position_id: str | None = None,
    ) -> dict[str, Any]:
        code = normalize_code(code)
        side_u = side.upper()
        qty = int(qty)
        price = float(price)
        etf_flag = bool(is_etf)

        acc = self.db.get_account()
        pos = self.db.get_position(code)
        existing_val = (int(pos["qty"]) * price) if pos else 0.0
        total_equity = self._estimate_total_equity(price_map)

        allowed, msg, discipline_ok = self.guard.check_order(
            code=code,
            side=side_u,
            qty=qty,
            price=price,
            total_equity=total_equity,
            existing_pos_value=existing_val,
            strategy_action=strategy_action,
            ignore_gate=ignore_gate,
            source=source,
        )
        if not allowed:
            return {"ok": False, "error": msg}

        amount = round(qty * price, 2)
        risk_cfg = self.db.get_risk_config()
        fee = calc_fee(amount, side_u, etf_flag, risk_cfg=risk_cfg)
        sim_date = acc["sim_date"]

        if side_u == "BUY":
            total_need = round(amount + fee, 2)
            with self.db.transaction(immediate=True):
                from .execution_book import estimate
                if self.db.read_state("limits:paper"):
                    limit = estimate(self.db,"paper",code,price,stop_loss or price*(1-risk_cfg.get("default_stop_loss_pct",3)/100))
                    if qty>limit["qty"]:
                        return {"ok":False,"error":"超出模拟账户额外限额 · "+limit["reason"]}
                acc = self.db.get_account()
                if expected_session_id is not None and int(acc.get("session_id") or 1) != int(expected_session_id):
                    return {"ok": False, "error": "模拟周期已重置，原委托作废。"}
                pos = self.db.get_position(code)
                if float(acc["cash"]) < total_need:
                    return {
                        "ok": False,
                        "error": f"可用现金不足：需要 ¥{total_need:.2f}（含手续费 ¥{fee:.2f}），当前仅 ¥{acc['cash']:.2f}。",
                    }

                new_cash = round(float(acc["cash"]) - total_need, 2)
                self.db.update_account(new_cash)

                if pos:
                    old_qty = int(pos["qty"])
                    old_cost = float(pos["avg_cost"])
                    raw_rem_fee = pos.get("remaining_buy_fee")
                    old_rem_fee = (
                        calc_fee(old_qty * old_cost, "BUY", etf_flag, risk_cfg=risk_cfg)
                        if raw_rem_fee is None
                        else max(0.0, float(raw_rem_fee))
                    )
                    new_qty = old_qty + qty
                    new_avg = (old_qty * old_cost + amount) / new_qty
                    new_locked = int(pos["locked_qty"]) + qty
                    new_sl = float(stop_loss) if stop_loss > 0 else float(pos["stop_loss"])
                    self.db.upsert_position(
                        {
                            "code": code,
                            "name": name or pos["name"],
                            "is_etf": etf_flag,
                            "qty": new_qty,
                            "locked_qty": new_locked,
                            "avg_cost": new_avg,
                            "remaining_buy_fee": round(old_rem_fee + fee, 2),
                            "stop_loss": new_sl,
                            "peak_price": max(float(pos["peak_price"]), price),
                            "bought_date": sim_date,
                            "plan_note": reason or pos.get("plan_note", ""),
                            "position_id": str(pos.get("position_id") or f"pos_{uuid.uuid4().hex[:12]}"),
                            "version": int(pos.get("version") or 1) + 1,
                        }
                    )
                else:
                    default_sl_pct = float(risk_cfg.get("default_stop_loss_pct", 3.0)) / 100.0
                    sl_final = float(stop_loss) if stop_loss > 0 else round(price * (1.0 - default_sl_pct), 3 if etf_flag else 2)
                    self.db.upsert_position(
                        {
                            "code": code,
                            "name": name or code,
                            "is_etf": etf_flag,
                            "qty": qty,
                            "locked_qty": qty,  # A 股 T+1：当日买入锁定，下一交易日解锁可卖
                            "avg_cost": price,
                            "remaining_buy_fee": round(fee, 2),
                            "stop_loss": sl_final,
                            "peak_price": price,
                            "bought_date": sim_date,
                            "plan_note": reason,
                            "position_id": f"pos_{uuid.uuid4().hex[:12]}",
                            "version": 1,
                        }
                    )

                order_id = self.db.insert_order(
                    {
                        "sim_date": sim_date,
                        "code": code,
                        "name": name or code,
                        "side": "BUY",
                        "qty": qty,
                        "price": price,
                        "amount": amount,
                        "fee": fee,
                        "net_pnl": None,
                        "net_pnl_pct": None,
                        "signal_type": signal_type or (strategy_action or ""),
                        "reason": reason or "纪律买入",
                        "discipline_ok": discipline_ok,
                        "source": source,
                    }
                )
            p_txt = f"{price:.3f}" if etf_flag else f"{price:.2f}"
            return {
                "ok": True,
                "status": "filled",
                "dry_run": False,
                "filled_qty": qty,
                "order_id": order_id,
                "message": f"模拟买入成功：{name} {qty} 股 @ ¥{p_txt}",
                "detail": {
                    "code": code,
                    "name": name,
                    "side": "BUY",
                    "qty": qty,
                    "filled_qty": qty,
                    "price": price,
                    "amount": amount,
                    "fee": fee,
                    "t1_locked": True,
                },
            }

        # SELL 分支
        with self.db.transaction():
            acc = self.db.get_account()
            if expected_session_id is not None and int(acc.get("session_id") or 1) != int(expected_session_id):
                return {"ok": False, "error": "模拟周期已重置，原委托作废。"}
            pos = self.db.get_position(code)
            if not pos:
                return {"ok": False, "error": f"当前未持有 {code}，无法卖出。"}
            cur_pid = str(pos.get("position_id") or "")
            if expected_position_id is not None and str(expected_position_id) != cur_pid:
                return {"ok": False, "error": "持仓已清仓重建（持仓代次已变化），原卖出委托作废。"}
            total_qty = int(pos["qty"])
            locked_qty = int(pos["locked_qty"])
            avail_qty = max(0, total_qty - locked_qty)
            if avail_qty <= 0:
                return {
                    "ok": False,
                    "error": (
                        f"受 A 股 T+1 规则限制：{name} 的 {locked_qty} 股是当前交易日（{sim_date}）买入的，"
                        "需等到下一个交易日才能卖出。（可在「模拟账本」点「推进到下一交易日」演练卖出）"
                    ),
                }
            if qty > avail_qty:
                return {"ok": False, "error": f"可卖数量不足：当前可卖 {avail_qty} 股（另有 {locked_qty} 股 T+1 锁定）。"}

            avg_cost = float(pos["avg_cost"])
            cost_part = qty * avg_cost
            raw_rem_fee = pos.get("remaining_buy_fee")
            rem_buy_fee = (
                calc_fee(total_qty * avg_cost, "BUY", etf_flag, risk_cfg=risk_cfg)
                if raw_rem_fee is None
                else max(0.0, float(raw_rem_fee))
            )
            if qty >= total_qty:
                buy_fee_part = round(rem_buy_fee, 2)
                next_rem_buy_fee = 0.0
            else:
                buy_fee_part = round(rem_buy_fee * (qty / float(total_qty)), 2)
                next_rem_buy_fee = round(max(0.0, rem_buy_fee - buy_fee_part), 2)

            net_proceeds = round(amount - fee, 2)
            net_pnl = round(net_proceeds - cost_part - buy_fee_part, 2)
            net_pnl_pct = round(net_pnl / (cost_part + buy_fee_part) * 100.0, 2) if (cost_part + buy_fee_part) > 0 else 0.0

            new_cash = round(float(acc["cash"]) + net_proceeds, 2)
            self.db.update_account(new_cash)

            remain = total_qty - qty
            if remain <= 0:
                self.db.delete_position(code)
                # 同一事务内自动撤销旧仓代次关联的活动保护单（修复 E20）
                self.db.cancel_position_protection_orders(code, cur_pid)
            else:
                self.db.upsert_position(
                    {
                        **pos,
                        "qty": remain,
                        "locked_qty": min(locked_qty, remain),
                        "remaining_buy_fee": next_rem_buy_fee,
                        "version": int(pos.get("version") or 1) + 1,
                    }
                )

            order_id = self.db.insert_order(
                {
                    "sim_date": sim_date,
                    "code": code,
                    "name": pos["name"],
                    "side": "SELL",
                    "qty": qty,
                    "price": price,
                    "amount": amount,
                    "fee": fee,
                    "net_pnl": net_pnl,
                    "net_pnl_pct": net_pnl_pct,
                    "signal_type": signal_type or (strategy_action or ""),
                    "reason": reason or ("盈利落袋" if net_pnl > 0 else "纪律止损"),
                    "discipline_ok": True,
                    "source": source,
                }
            )
        p_txt = f"{price:.3f}" if etf_flag else f"{price:.2f}"
        pnl_txt = f"净赚 ¥{net_pnl:.2f}（+{net_pnl_pct:.2f}%）" if net_pnl >= 0 else f"净亏 ¥{abs(net_pnl):.2f}（{net_pnl_pct:.2f}%）"
        return {
            "ok": True,
            "status": "filled",
            "dry_run": False,
            "filled_qty": qty,
            "order_id": order_id,
            "message": f"模拟卖出成功：{pos['name']} {qty} 股 @ ¥{p_txt}，{pnl_txt}（含手续费 ¥{fee:.2f}）",
            "detail": {
                "code": code,
                "name": pos["name"],
                "side": "SELL",
                "qty": qty,
                "filled_qty": qty,
                "price": price,
                "amount": amount,
                "fee": fee,
                "net_pnl": net_pnl,
                "net_pnl_pct": net_pnl_pct,
            },
        }

    def advance_sim_day(self) -> dict[str, Any]:
        """模拟推进到下一个交易日并解锁所有 T+1 持仓。"""
        acc = self.db.get_account()
        cur_dt = datetime.strptime(acc["sim_date"], "%Y-%m-%d")
        next_dt = cur_dt + timedelta(days=1)
        # 跳过周末，让模拟更贴近 A 股交易日
        while next_dt.weekday() >= 5:
            next_dt += timedelta(days=1)
        new_date = next_dt.strftime("%Y-%m-%d")
        self.db.update_account(float(acc["cash"]), sim_date=new_date)
        self.db.unlock_all_positions()
        return {"ok": True, "sim_date": new_date, "message": f"已推进到下一交易日：{new_date}，所有 T+1 锁仓份额已解锁可卖。"}

    def raise_stop_loss_to_breakeven(
        self,
        code: str,
        price: float,
        *,
        expected_session_id: int | None = None,
        expected_position_id: str | None = None,
    ) -> dict[str, Any]:
        """将某持仓止损线抬升至保本价（传入 expected_session_id 时禁止跨周期写回复活旧持仓）。"""
        norm_code = normalize_code(code)
        pos = self.db.get_position(norm_code)
        if not pos:
            return {"ok": False, "error": "未找到该持仓。"}
        qty = int(pos["qty"])
        avg_cost = float(pos["avg_cost"])
        is_etf = bool(pos["is_etf"])
        risk_cfg = self.db.get_risk_config()
        raw_rem_fee = pos.get("remaining_buy_fee")
        buy_fee = (
            calc_fee(qty * avg_cost, "BUY", is_etf, risk_cfg=risk_cfg)
            if raw_rem_fee is None
            else max(0.0, float(raw_rem_fee))
        )
        sell_fee = calc_fee(qty * price, "SELL", is_etf, risk_cfg=risk_cfg)
        be_price = round((qty * avg_cost + buy_fee + sell_fee) / qty, 3 if is_etf else 2)
        new_sl = max(float(pos["stop_loss"]), be_price)
        if expected_session_id is not None:
            updated = self.db.update_position_stop_loss_if_session(
                norm_code,
                new_sl,
                max(float(pos["peak_price"]), price),
                int(expected_session_id),
                expected_position_id=expected_position_id,
            )
            if not updated:
                return {"ok": False, "error": "模拟周期已重置或持仓已清空，跳过抬保本。"}
        else:
            self.db.upsert_position({**pos, "stop_loss": new_sl, "peak_price": max(float(pos["peak_price"]), price)})
        p_txt = f"{new_sl:.3f}" if is_etf else f"{new_sl:.2f}"
        return {"ok": True, "stop_loss": new_sl, "message": f"已将 {pos['name']} 止损线上移至保本价 ¥{p_txt}"}

    def get_review_stats(self) -> dict[str, Any]:
        orders = self.db.list_orders(limit=500)
        sells = [o for o in orders if o["side"] == "SELL" and o["net_pnl"] is not None]
        buys = [o for o in orders if o["side"] == "BUY"]
        wins = [o for o in sells if float(o["net_pnl"]) > 0]
        losses = [o for o in sells if float(o["net_pnl"]) <= 0]

        total_pnl = round(sum(float(o["net_pnl"]) for o in sells), 2)
        win_rate = round(len(wins) / len(sells) * 100.0, 1) if sells else 0.0
        avg_win = round(sum(float(o["net_pnl"]) for o in wins) / len(wins), 2) if wins else 0.0
        avg_loss = round(sum(abs(float(o["net_pnl"])) for o in losses) / len(losses), 2) if losses else 0.0
        pl_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else (99.0 if avg_win > 0 else 0.0)
        ok_cnt = sum(1 for o in orders if int(o.get("discipline_ok", 1)) == 1)
        discipline_rate = round(ok_cnt / len(orders) * 100.0, 1) if orders else 100.0

        return {
            "total_trades": len(sells),
            "buy_count": len(buys),
            "win_count": len(wins),
            "loss_count": len(losses),
            "win_rate": win_rate,
            "total_realized_pnl": total_pnl,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "pl_ratio": pl_ratio,
            "discipline_rate": discipline_rate,
        }


class QMTBridgeBroker(BrokerAdapter):
    """对接 Windows 券商 MiniQMT / iQuant HTTP 桥接网关的实盘适配器。

    安全设计：
      - macOS 无法直接运行券商 QMT 客户端，需在 Windows 电脑运行 `bridges/qmt_bridge_server.py`
        并通过局域网 / Tailscale 填入 `qmt_bridge_url` 与 `qmt_bridge_token`。
      - 所有委托在发往桥接网关前，仍强制通过本地 `RiskGuard` 5 道硬风控保险丝。
      - 仅当 `broker_mode == "qmt"` 且 `qmt_bridge_url` 已配置时才会实际发起 HTTP 下单。
    """

    def __init__(self, db: Database):
        self.db = db
        self.guard = RiskGuard(db)

    def _headers(self, token: str) -> dict[str, str]:
        headers = {
            "User-Agent": "StockPilot/1.2",
            "Content-Type": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def health_check(self) -> dict[str, Any]:
        cfg = self.db.get_risk_config()
        url = str(cfg.get("qmt_bridge_url") or "").strip().rstrip("/")
        token = str(cfg.get("qmt_bridge_token") or "").strip()
        if not url:
            return {
                "ok": False,
                "mode": "qmt",
                "message": "尚未配置 Windows QMT/iQuant 桥接网关地址（参考 bridges/README.md 部署后填入）。",
            }
        try:
            req = urllib.request.Request(f"{url}/health", headers=self._headers(token))
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            mode_tag = "DRY-RUN 演练模式" if data.get("dry_run", True) else "LIVE 实盘模式"
            return {
                "ok": bool(data.get("ok", True)),
                "mode": "qmt",
                "dry_run": bool(data.get("dry_run", True)),
                "message": f"桥接网关连通成功（{mode_tag}）",
                "remote": data,
            }
        except Exception as exc:
            return {"ok": False, "mode": "qmt", "message": f"桥接网关无法连接：{exc}"}

    def place_order(
        self,
        *,
        code: str,
        name: str = "",
        is_etf: bool | int = False,
        side: str = "BUY",
        qty: int = 100,
        price: float = 0.0,
        reason: str = "",
        signal_type: str = "",
        stop_loss: float = 0.0,
        strategy_action: str | None = None,
        ignore_gate: bool = False,
        source: str = "manual",
        total_equity: float = 0.0,
        existing_pos_value: float = 0.0,
        price_map: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        _ = (is_etf, stop_loss, price_map)
        cfg = self.db.get_risk_config()
        if str(cfg.get("broker_mode") or "paper") != "qmt":
            return {
                "ok": False,
                "error": "当前仍为模拟盘模式（broker_mode=paper），未向券商发送实盘委托。",
            }
        url = str(cfg.get("qmt_bridge_url") or "").strip().rstrip("/")
        token = str(cfg.get("qmt_bridge_token") or "").strip()
        if not url:
            return {
                "ok": False,
                "error": "尚未配置 Windows QMT 桥接网关地址（qmt_bridge_url），无法发送实盘委托。",
            }

        code_n = normalize_code(code)
        side_u = side.upper()
        qty_i = int(qty)
        price_f = float(price)

        # 发送前强制经过本地 5 道硬风控保险丝（G18：自动汇总实盘持仓市值；G19/G20：与模拟盘严格隔离）
        eq = total_equity if total_equity > 0 else float(self.db.get_real_account().get("deposited_capital") or 1000.0)
        eff_existing_val = float(existing_pos_value or 0.0)
        if side_u == "BUY" and eff_existing_val <= 0:
            for h in self.db.list_holdings(status="open"):
                if str(h.get("account_type") or "real") == "real" and normalize_code(str(h.get("code") or "")) == code_n:
                    eff_existing_val += int(h.get("qty") or 0) * max(price_f, float(h.get("avg_cost") or 0.0))
        allowed, msg, _ = self.guard.check_order(
            code=code_n,
            side=side_u,
            qty=qty_i,
            price=price_f,
            total_equity=eq,
            existing_pos_value=eff_existing_val,
            strategy_action=strategy_action,
            ignore_gate=ignore_gate,
            source=source,
            broker_mode="qmt",
        )
        if not allowed:
            return {"ok": False, "error": msg}

        payload = json.dumps(
            {
                "code": code_n,
                "name": name or code_n,
                "side": side_u,
                "qty": qty_i,
                "price": round(price_f, 4),
                "reason": reason or signal_type or "StockPilot",
                "source": source,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"{url}/order",
                data=payload,
                headers=self._headers(token),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            # G05：HTTP 200 响应必须包含严格的布尔型 ok 协议字段，空对象/畸形响应一律按 uncertain 冻结
            if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
                return {
                    "ok": False,
                    "status": "uncertain",
                    "uncertain": True,
                    "error": "QMT 桥接响应缺少布尔型 ok 协议字段，回执未知，已冻结待核对",
                    "detail": data,
                }
            if data["ok"] is False:
                err_txt = str(data.get("error") or "").strip()
                if err_txt:
                    return {"ok": False, "status": "rejected", "uncertain": False, "error": err_txt, "detail": data}
                return {
                    "ok": False,
                    "status": "uncertain",
                    "uncertain": True,
                    "error": "QMT 桥接返回 ok=false 但未附拒绝原因，已按回执未知冻结待核对",
                    "detail": data,
                }
            # G04：ok=true 时必须显式返回布尔型 dry_run，严禁缺失时默认当成演练
            if not isinstance(data.get("dry_run"), bool):
                return {
                    "ok": False,
                    "status": "uncertain",
                    "uncertain": True,
                    "error": "QMT 桥接响应缺少布尔型 dry_run 字段，无法确认是否真实报单，已冻结待核对",
                    "detail": data,
                }
            is_dry = data["dry_run"]
            filled_q = int(data.get("filled_qty") or 0)
            if is_dry:
                st = "dry_run"
            elif filled_q >= qty_i:
                st = "filled"
            elif 0 < filled_q < qty_i:
                st = "partial"
            else:
                st = "submitted"
            return {
                "ok": True,
                "mode": "qmt",
                "status": st,
                "dry_run": is_dry,
                "filled_qty": filled_q,
                "message": data.get("message") or (
                    f"演练成功（未报单）：{name or code_n} {side_u} {qty_i} 股 @ ¥{price_f}"
                    if is_dry
                    else (
                        f"已部分成交 {filled_q}/{qty_i} 股：{name or code_n} @ ¥{price_f}"
                        if st == "partial"
                        else (
                            f"已确认成交：{name or code_n} {side_u} {qty_i} 股 @ ¥{price_f}"
                            if st == "filled"
                            else f"已报单待成交回报：{name or code_n} {side_u} {qty_i} 股 @ ¥{price_f}"
                        )
                    )
                ),
                "detail": data,
            }
        except urllib.error.HTTPError as exc:
            # 仅在桥接协议明确返回 JSON 拒绝（400/401/403/422 且 ok=false）时判定 rejected；其余按 uncertain 冻结
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")
                err_obj = json.loads(raw_err)
            except Exception:
                err_obj = None
            if (
                int(exc.code) in (400, 401, 403, 422)
                and isinstance(err_obj, dict)
                and err_obj.get("ok") is False
                and str(err_obj.get("error") or "").strip()
            ):
                return {
                    "ok": False,
                    "status": "rejected",
                    "uncertain": False,
                    "http_status": int(exc.code),
                    "error": str(err_obj["error"]).strip(),
                }
            return {"ok": False, "status": "uncertain", "uncertain": True, "error": f"调用 QMT 桥接网关失败：{exc}"}
        except Exception as exc:
            return {"ok": False, "status": "uncertain", "uncertain": True, "error": f"调用 QMT 桥接网关失败：{exc}"}


class AutoPilot:
    """模拟自动巡检托管器：把「不抄底 / 不追高 / 赚小钱 / 硬止损」策略串成一轮可观测的自动决策。"""

    def __init__(self, db: Database, broker: PaperBroker):
        self.db = db
        self.broker = broker

    def run_once(self, analyze_fn: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        cfg = self.db.get_risk_config()
        if bool(cfg.get("emergency_stop")):
            return {
                "ok": False,
                "ran_at": now_str(),
                "message": "🛑 「一键急停」已开启，自动巡检已中止，不会产生任何委托。",
                "actions": [],
            }

        results: list[dict[str, Any]] = []
        acc = self.db.get_account()
        cur_session = int(acc.get("session_id") or 1)
        watchlist = self.db.list_watchlist()
        positions = {p["code"]: p for p in self.db.list_positions()}

        # 1. 先检查已有持仓（止损 / 盈利落袋优先）
        price_map: dict[str, float] = {}
        analyses: dict[str, dict[str, Any]] = {}
        codes = list({*positions.keys(), *[w["code"] for w in watchlist]})
        for code in codes:
            try:
                ana = analyze_fn(code)
                exec_ok, exec_reason = is_executable_quote(ana)
                if not exec_ok:
                    results.append(
                        {
                            "code": code,
                            "name": str(ana.get("name") or code),
                            "event": "STALE",
                            "detail": exec_reason or "行情为旧缓存/过期数据，拒绝执行自动委托。",
                        }
                    )
                    continue
                analyses[code] = ana
                price_map[code] = float(ana["decision"]["last_price"])
            except Exception as exc:
                results.append({"code": code, "name": code, "event": "ERROR", "detail": f"拉取分析失败：{exc}"})

        equity = self.broker._estimate_total_equity(price_map)
        for code, pos in list(positions.items()):
            ana = analyses.get(code)
            if not ana:
                continue
            dec = ana["decision"]
            pm = dec.get("position_metrics")
            if not pm:
                continue
            price = float(dec["last_price"])
            pid = str(pos.get("position_id") or "")
            # 顺便更新持仓最高价峰值（严格校验模拟周期与持仓代次，绝不跨周期/跨仓位写回）
            if price > float(pos.get("peak_price") or 0):
                self.db.update_position_peak_if_session(code, price, cur_session, expected_position_id=pid or None)

            if pm["avail_qty"] <= 0:
                results.append(
                    {
                        "code": code,
                        "name": pos["name"],
                        "event": "SKIP",
                        "detail": f"T+1 锁仓中（明日可卖），当前浮盈 {pm['net_pnl']:+.2f} 元。",
                    }
                )
                continue

            if pm["hit_stop"]:
                r = self.broker.place_order(
                    code=code,
                    name=pos["name"],
                    is_etf=pos["is_etf"],
                    side="SELL",
                    qty=pm["avail_qty"],
                    price=price,
                    reason=f"自动巡检·跌破止损线 ¥{pm['stop_loss']}",
                    signal_type="auto_stop_loss",
                    strategy_action="SELL",
                    source="autopilot",
                    price_map=price_map,
                    expected_session_id=cur_session,
                    expected_position_id=pid or None,
                )
                results.append(
                    {
                        "code": code,
                        "name": pos["name"],
                        "event": "SELL" if r["ok"] else "BLOCKED",
                        "detail": r.get("message") or r.get("error", ""),
                    }
                )
            elif dec["action"] == "SELL" and pm["net_pnl"] > 0:
                r = self.broker.place_order(
                    code=code,
                    name=pos["name"],
                    is_etf=pos["is_etf"],
                    side="SELL",
                    qty=pm["avail_qty"],
                    price=price,
                    reason="自动巡检·盈利达标且出现卖点/回撤，落袋为安",
                    signal_type="auto_take_profit",
                    strategy_action="SELL",
                    source="autopilot",
                    price_map=price_map,
                    expected_session_id=cur_session,
                    expected_position_id=pid or None,
                )
                results.append(
                    {
                        "code": code,
                        "name": pos["name"],
                        "event": "SELL" if r["ok"] else "BLOCKED",
                        "detail": r.get("message") or r.get("error", ""),
                    }
                )
            elif pm["net_pnl_pct"] >= float(cfg.get("min_take_profit_pct", 1.0)) and pm["suggest_raise_be"]:
                r = self.broker.raise_stop_loss_to_breakeven(
                    code, price, expected_session_id=cur_session, expected_position_id=pid or None
                )
                results.append(
                    {
                        "code": code,
                        "name": pos["name"],
                        "event": "PROTECT",
                        "detail": r.get("message", "已抬升保本止损线"),
                    }
                )
            else:
                results.append(
                    {
                        "code": code,
                        "name": pos["name"],
                        "event": "HOLD",
                        "detail": f"继续持有观察（净盈亏 {pm['net_pnl']:+.2f} 元 / {pm['net_pnl_pct']:+.2f}%）。",
                    }
                )

        # 2. 再检查空仓自选标的（严格只买绿灯 BUY）
        for w in watchlist:
            code = w["code"]
            if code in positions:
                continue
            ana = analyses.get(code)
            if not ana:
                continue
            dec = ana["decision"]
            if dec["action"] != "BUY":
                results.append(
                    {
                        "code": code,
                        "name": w["name"],
                        "event": "SKIP",
                        "detail": f"{dec['badge']}：{dec['headline']}",
                    }
                )
                continue

            plan = dec.get("plan") or {}
            price = float(dec["last_price"])
            target_yuan = min(
                float(cfg.get("max_single_order_yuan", 20000)),
                equity * float(plan.get("suggested_pos_pct", 0.10)),
                float(acc["cash"]) * 0.98,
            )
            qty = int(target_yuan // (price * 100)) * 100
            if qty < 100:
                results.append(
                    {
                        "code": code,
                        "name": w["name"],
                        "event": "SKIP",
                        "detail": f"绿灯买点出现，但可用资金或单笔上限不足以买 1 手（100 股，约 ¥{price * 100:.2f}）。",
                    }
                )
                continue

            r = self.broker.place_order(
                code=code,
                name=ana["name"],
                is_etf=ana["is_etf"],
                side="BUY",
                qty=qty,
                price=price,
                reason=f"自动巡检·{dec['headline']}",
                signal_type=str(plan.get("signal_type") or "auto_buy"),
                stop_loss=float(plan.get("stop_loss") or 0),
                strategy_action="BUY",
                source="autopilot",
                price_map=price_map,
            )
            results.append(
                {
                    "code": code,
                    "name": ana["name"],
                    "event": "BUY" if r["ok"] else "BLOCKED",
                    "detail": r.get("message") or r.get("error", ""),
                }
            )
            # 刷新现金
            acc = self.db.get_account()

        return {
            "ok": True,
            "ran_at": now_str(),
            "message": f"已完成一轮模拟自动巡检（共扫描 {len(codes)} 只标的）。",
            "actions": results,
        }
