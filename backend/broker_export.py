# -*- coding: utf-8 -*-
from __future__ import annotations

"""券商直用「实盘半自动」导出、逐格复制参数卡与 Windows QMT/iQuant 桥接直连引擎（v4.5.0）。

定位：
  - 为同花顺（国信/大同通用）、国信金太阳、大同证券（ETF免5）生成直接可填的条件单参数卡；
  - 支持 24×7 预填（盘中实时 / 盘后次日预填），每一项字段（代码、触发价、委托价、数量）独立可复制；
  - 一键导出通达信/国信/大同 .ebk 自选板块、同花顺 .txt 代码表、GBK .csv 篮子委托表、JSON 委托包及 Windows 逐格填单助手脚本；
  - 支持在人工二次确认后通过 HTTP 将单笔委托安全发往本机/局域网 Windows MiniQMT/iQuant 桥接服务（绝不绕过确认与硬风控）。
"""

import csv
import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import calendar_cn as cal, market
from .config import BROKER_FEE_PRESETS, calc_fee, normalize_code

BROKER_PROFILES: dict[str, dict[str, str]] = {
    "ths": {
        "id": "ths",
        "label": "同花顺（国信/大同通用）",
        "short_label": "同花顺",
        "buy_path": "同花顺 App → 交易（登录国信/大同）→ 条件单 → 股价条件（买入）",
        "tp_sl_path": "同花顺 App → 交易 → 条件单 → 止盈止损",
        "trail_path": "同花顺 App → 交易 → 条件单 → 回落卖出",
        "pc_hint": "支持同花顺 PC 自选导入 (.txt/.ebk)、篮子委托 (.csv) 与 Windows 逐格填单助手",
    },
    "guosen": {
        "id": "guosen",
        "label": "国信证券 · 金太阳",
        "short_label": "国信金太阳",
        "buy_path": "国信金太阳 App → 交易 → 智能条件单 → 价格条件（买入）",
        "tp_sl_path": "国信金太阳 App → 交易 → 智能条件单 → 止盈止损",
        "trail_path": "国信金太阳 App → 交易 → 智能条件单 → 回落卖出",
        "pc_hint": "支持金太阳 PC / 通达信板块导入 (.ebk)、批量委托 (.csv) 与 iQuant/QMT 桥接",
    },
    "datong": {
        "id": "datong",
        "label": "大同证券（ETF免5）",
        "short_label": "大同证券",
        "buy_path": "大同证券 App → 交易 → 条件单 → 股价条件（买入）",
        "tp_sl_path": "大同证券 App → 交易 → 条件单 → 止盈止损",
        "trail_path": "大同证券 App → 交易 → 条件单 → 回落卖出",
        "pc_hint": "场内 ETF 万1免5（最低¥0.01）；支持大同通达信 (.ebk)、篮子 (.csv) 与 MiniQMT 桥接",
    },
}


def to_tdx_code(code: str) -> str:
    """转为通达信/国信/大同 .ebk 市场前缀格式（1=沪市 5/6/9，0=深市 0/1/2/3）。"""
    c = normalize_code(code)
    if len(c) != 6 or not c.isdigit():
        return c
    return f"1{c}" if c.startswith(("5", "6", "9")) else f"0{c}"


def to_qmt_code(code: str) -> str:
    """转为 MiniQMT/iQuant 格式（600030.SH / 000001.SZ）。"""
    c = normalize_code(code)
    if len(c) != 6 or not c.isdigit():
        return c.upper()
    return f"{c}.SH" if c.startswith(("5", "6", "9")) else f"{c}.SZ"


def _fmt_price(val: float, is_etf: bool) -> str:
    return f"{float(val):.3f}" if is_etf else f"{float(val):.2f}"


def _infer_broker(cfg: dict[str, Any], requested: str = "") -> str:
    req = str(requested or "").strip().lower()
    if req in BROKER_PROFILES:
        return req
    fee_prof = str(cfg.get("broker_fee_profile") or "").strip().lower()
    if fee_prof == "datong_etf_free5":
        return "datong"
    if fee_prof == "guosen_default":
        return "guosen"
    return "ths"


def build_broker_tickets(ctx: Any, broker: str = "") -> dict[str, Any]:
    """构建券商直用半自动条件单（24×7 预填可用，兼容盘中实时与盘后/休市提前挂云条件单）。"""
    db = ctx.db
    cfg = db.get_risk_config()
    broker_id = _infer_broker(cfg, broker)
    profile = BROKER_PROFILES[broker_id]

    fee_id = str(cfg.get("broker_fee_profile") or "datong_etf_free5")
    fee_preset = BROKER_FEE_PRESETS.get(fee_id, BROKER_FEE_PRESETS["datong_etf_free5"])
    real_acc = db.get_real_account() or {}
    real_cash = float(real_acc.get("cash") or 0.0)
    emergency_stop = bool(cfg.get("emergency_stop"))
    qmt_url = str(cfg.get("qmt_bridge_url") or "").strip()

    now = market.now_cn()
    phase = cal.get_trading_phase(now)
    in_session = bool(phase.get("in_trading_session"))
    session = {
        "in_trading_session": in_session,
        "phase": str(phase.get("phase") or ""),
        "phase_label": str(phase.get("phase_label") or ("盘中交易" if in_session else "盘后/休市")),
        "mode_label": "盘中实时 · 可直接核对挂单" if in_session else "盘后/次日预填 · 券商云条件单可提前挂单",
        "market_time": str(phase.get("market_time") or now.strftime("%Y-%m-%d %H:%M:%S")),
        "market_date": str(phase.get("market_date") or now.strftime("%Y-%m-%d")),
        "next_trading_day": str(phase.get("next_trading_day") or ""),
    }

    default_sl_pct = float(cfg.get("default_stop_loss_pct") or 3.0) / 100.0
    min_tp_pct = float(cfg.get("min_take_profit_pct") or 1.0)
    trail_pct = max(0.8, round(min_tp_pct * 0.8, 2))
    validity_default = "5个交易日"

    buy_tickets: list[dict[str, Any]] = []
    plans = db.list_operation_plans(status="active", limit=30) or []
    for p in plans:
        action = str(p.get("daily_action") or "").upper()
        if action in ("FORBID", "SELL"):
            continue
        code = normalize_code(str(p.get("code") or ""))
        if not code:
            continue
        name = str(p.get("name") or code)
        is_etf = bool(p.get("is_etf")) or code.startswith(("5", "159", "51", "56", "58"))
        prec = 3 if is_etf else 2

        buy_low = float(p.get("buy_low") or 0.0)
        buy_high = float(p.get("buy_high") or 0.0)
        cur_p = float(p.get("current_price") or p.get("live_price") or 0.0)
        base_p = buy_high if buy_high > 0 else cur_p
        if base_p <= 0:
            continue

        trigger_price = round(base_p, prec)
        cap_high = (buy_high if buy_high > 0 else trigger_price) * 1.003
        order_price = round(min(trigger_price * 1.002, cap_high), prec)
        stop_loss = float(p.get("stop_loss") or 0.0)
        if stop_loss <= 0:
            stop_loss = round(trigger_price * (1.0 - default_sl_pct), prec)
        else:
            stop_loss = round(stop_loss, prec)
        take_profit = float(p.get("take_profit_1") or 0.0)
        if take_profit <= 0:
            take_profit = round(trigger_price * (1.0 + max(0.02, min_tp_pct / 100.0 + 0.01)), prec)
        else:
            take_profit = round(take_profit, prec)

        suggested = int(p.get("suggested_qty") or 0)
        lot_cost = order_price * 100.0 + float(calc_fee(order_price * 100.0, "BUY", is_etf, cfg))
        cash_warning = ""
        affordable = True
        if suggested >= 100:
            qty = (suggested // 100) * 100
            est_total = order_price * qty + float(calc_fee(order_price * qty, "BUY", is_etf, cfg))
            if real_cash > 0 and est_total > real_cash:
                max_lots = int(real_cash // max(lot_cost, 1e-6))
                if max_lots >= 1:
                    qty = max_lots * 100
                    cash_warning = f"原计划 {suggested} 股超出当前实盘现金，已按可用资金自动调减为 {qty} 股"
                else:
                    affordable = False
                    cash_warning = f"1手含费约 ¥{lot_cost:.2f}，超出当前实盘现金 ¥{real_cash:.2f}"
        else:
            max_lots = int(real_cash // max(lot_cost, 1e-6)) if real_cash > 0 else 0
            if max_lots >= 1:
                qty = max_lots * 100
            else:
                qty = 100
                affordable = False
                cash_warning = f"1手含费约 ¥{lot_cost:.2f}，超出当前实盘现金 ¥{real_cash:.2f}（仅供预填参考）"

        est_amount = round(order_price * qty, 2)
        est_fee = round(float(calc_fee(est_amount, "BUY", is_etf, cfg)), 2)
        tp_str = _fmt_price(trigger_price, is_etf)
        op_str = _fmt_price(order_price, is_etf)
        sl_str = _fmt_price(stop_loss, is_etf)
        tk_str = _fmt_price(take_profit, is_etf)
        note = str(p.get("note") or p.get("plan_date") or "").strip()[:80]
        if buy_low > 0 and buy_high > 0:
            zone_note = f"低吸参考 ¥{_fmt_price(buy_low, is_etf)}–¥{_fmt_price(buy_high, is_etf)}"
        else:
            zone_note = f"基准价 ¥{tp_str}"

        steps = [
            f"打开「{profile['buy_path']}」",
            f"输入代码 {code}（{name}）",
            f"条件设定：股价 ≤ ¥{tp_str} 触发买入（{zone_note}）",
            f"委托价格：限价 ¥{op_str}（或对手价），数量：{qty} 股/份",
            f"有效期选「{validity_default}」，成交后立即补挂止损 ¥{sl_str} / 止盈 ¥{tk_str}",
        ]
        copy_card = (
            f"【{profile['short_label']}·买入条件单】{name}（{code}）\n"
            f"路径：{profile['buy_path']}\n"
            f"触发条件：股价 ≤ ¥{tp_str}\n"
            f"委托价格：¥{op_str}（限价）\n"
            f"委托数量：{qty} 股/份（约 ¥{est_amount:.2f}，含预估佣金 ¥{est_fee:.2f}）\n"
            f"止损参考：¥{sl_str} ｜ 止盈参考：¥{tk_str}\n"
            f"有效期：{validity_default} ｜ 费率：{fee_preset['label']}"
            + (f"\n提示：{cash_warning}" if cash_warning else "")
        )
        buy_tickets.append(
            {
                "id": f"buy-plan-{p.get('id')}",
                "plan_id": p.get("id"),
                "side": "BUY",
                "cond_type": "股价条件（买入）",
                "cond_kind": "BUY_LIMIT",
                "code": code,
                "tdx_code": to_tdx_code(code),
                "qmt_code": to_qmt_code(code),
                "name": name,
                "is_etf": is_etf,
                "affordable": affordable,
                "cash_warning": cash_warning,
                "est_amount": est_amount,
                "est_fee": est_fee,
                "note": note,
                "app_path": profile["buy_path"],
                "fields": {
                    "code": code,
                    "trigger_price": tp_str,
                    "order_price": op_str,
                    "qty": str(qty),
                    "stop_loss": sl_str,
                    "take_profit": tk_str,
                    "validity": validity_default,
                },
                "steps": steps,
                "copy_card": copy_card,
            }
        )

    sell_tickets: list[dict[str, Any]] = []
    holdings = db.list_holdings(status="open") or []
    for h in holdings:
        if str(h.get("account_type") or "real") != "real":
            continue
        qty = int(h.get("qty") or 0)
        avg_cost = float(h.get("avg_cost") or 0.0)
        if qty < 100 or avg_cost <= 0:
            continue
        sell_qty = (qty // 100) * 100
        code = normalize_code(str(h.get("code") or ""))
        name = str(h.get("name") or code)
        is_etf = bool(h.get("is_etf")) or code.startswith(("5", "159", "51", "56", "58"))
        prec = 3 if is_etf else 2
        stored_sl = float(h.get("stop_loss") or 0.0)
        sl = round(stored_sl if stored_sl > 0 else avg_cost * (1.0 - default_sl_pct), prec)
        tp = round(avg_cost * (1.0 + max(0.02, min_tp_pct / 100.0 + 0.01)), prec)
        be_trigger = round(avg_cost * 1.012, prec)
        sell_amt = round(tp * sell_qty, 2)
        sell_fee = round(float(calc_fee(sell_amt, "SELL", is_etf, cfg)), 2)

        sl_str = _fmt_price(sl, is_etf)
        tp_str = _fmt_price(tp, is_etf)
        be_str = _fmt_price(be_trigger, is_etf)
        mutex_warn = "同一持仓的「止盈止损」与「回落卖出」请二选一，避免重复挂单"

        sell_tickets.append(
            {
                "id": f"sell-tpsl-{h.get('id')}",
                "holding_id": h.get("id"),
                "side": "SELL",
                "cond_type": "止盈止损",
                "cond_kind": "SELL_TP_SL",
                "code": code,
                "tdx_code": to_tdx_code(code),
                "qmt_code": to_qmt_code(code),
                "name": name,
                "is_etf": is_etf,
                "affordable": True,
                "cash_warning": "",
                "est_amount": sell_amt,
                "est_fee": sell_fee,
                "note": f"成本 ¥{_fmt_price(avg_cost, is_etf)} · {mutex_warn}",
                "mutex_warning": mutex_warn,
                "app_path": profile["tp_sl_path"],
                "fields": {
                    "code": code,
                    "trigger_price": sl_str,
                    "order_price": sl_str,
                    "qty": str(sell_qty),
                    "stop_loss": sl_str,
                    "take_profit": tp_str,
                    "validity": "长期有效（至成交/撤单）",
                },
                "steps": [
                    f"打开「{profile['tp_sl_path']}」",
                    f"选择持仓 {code}（{name}），可卖数量 {sell_qty} 股/份",
                    f"止损价填 ≤ ¥{sl_str}，止盈价填 ≥ ¥{tp_str}",
                    "委托方式选对手价/市价，确认不与「回落卖出」重复挂单",
                ],
                "copy_card": (
                    f"【{profile['short_label']}·止盈止损】{name}（{code}）\n"
                    f"路径：{profile['tp_sl_path']}\n"
                    f"止损价：≤ ¥{sl_str} ｜ 止盈价：≥ ¥{tp_str}\n"
                    f"卖出数量：{sell_qty} 股/份（成本 ¥{_fmt_price(avg_cost, is_etf)}）\n"
                    f"提示：{mutex_warn}"
                ),
            }
        )

        sell_tickets.append(
            {
                "id": f"sell-trail-{h.get('id')}",
                "holding_id": h.get("id"),
                "side": "SELL",
                "cond_type": "回落止盈",
                "cond_kind": "SELL_TRAIL",
                "code": code,
                "tdx_code": to_tdx_code(code),
                "qmt_code": to_qmt_code(code),
                "name": name,
                "is_etf": is_etf,
                "affordable": True,
                "cash_warning": "",
                "est_amount": round(be_trigger * sell_qty, 2),
                "est_fee": round(float(calc_fee(be_trigger * sell_qty, "SELL", is_etf, cfg)), 2),
                "note": f"基准 ≥¥{be_str} 回落 {trail_pct:.2f}% 卖 · {mutex_warn}",
                "mutex_warning": mutex_warn,
                "trail_pct": trail_pct,
                "app_path": profile["trail_path"],
                "fields": {
                    "code": code,
                    "trigger_price": be_str,
                    "order_price": be_str,
                    "qty": str(sell_qty),
                    "stop_loss": sl_str,
                    "take_profit": tp_str,
                    "validity": "5个交易日",
                },
                "steps": [
                    f"打开「{profile['trail_path']}」",
                    f"选择持仓 {code}（{name}），可卖数量 {sell_qty} 股/份",
                    f"激活基准价 ≥ ¥{be_str}，回落幅度 {trail_pct:.2f}%",
                    "委托方式选对手价，确认不与「止盈止损」重复挂单",
                ],
                "copy_card": (
                    f"【{profile['short_label']}·回落卖出】{name}（{code}）\n"
                    f"路径：{profile['trail_path']}\n"
                    f"激活价：≥ ¥{be_str} ｜ 回落幅度：{trail_pct:.2f}%\n"
                    f"卖出数量：{sell_qty} 股/份\n"
                    f"提示：{mutex_warn}"
                ),
            }
        )

    return {
        "ok": True,
        "broker": broker_id,
        "broker_profile": profile,
        "brokers": list(BROKER_PROFILES.values()),
        "session": session,
        "fee_profile_label": str(fee_preset.get("label") or fee_id),
        "real_cash": round(real_cash, 2),
        "emergency_stop": emergency_stop,
        "qmt_configured": bool(qmt_url),
        "qmt_bridge_url": qmt_url,
        "buy_tickets": buy_tickets,
        "sell_tickets": sell_tickets,
        "total_tickets": len(buy_tickets) + len(sell_tickets),
    }


def _all_tickets(tickets_data: dict[str, Any]) -> list[dict[str, Any]]:
    return list(tickets_data.get("buy_tickets") or []) + list(tickets_data.get("sell_tickets") or [])


def export_tdx_ebk(tickets_data: dict[str, Any]) -> bytes:
    """导出通达信/国信金太阳/大同证券 .ebk 自选板块文件（CRLF）。"""
    seen: set[str] = set()
    lines: list[str] = []
    for t in _all_tickets(tickets_data):
        tdx = str(t.get("tdx_code") or to_tdx_code(t.get("code", "")))
        if tdx and tdx not in seen:
            seen.add(tdx)
            lines.append(tdx)
    content = "\r\n".join(lines) + ("\r\n" if lines else "")
    return content.encode("ascii", errors="ignore")


def export_ths_txt(tickets_data: dict[str, Any]) -> bytes:
    """导出同花顺自选代码清单 .txt（GBK，CRLF）。"""
    seen: set[str] = set()
    lines: list[str] = []
    for t in _all_tickets(tickets_data):
        c = normalize_code(str(t.get("code") or ""))
        if c and c not in seen:
            seen.add(c)
            lines.append(c)
    content = "\r\n".join(lines) + ("\r\n" if lines else "")
    return content.encode("gbk", errors="replace")


def export_basket_csv(tickets_data: dict[str, Any]) -> bytes:
    """导出券商通用篮子委托 .csv（GBK，可直接用 Excel/券商批量导入查看）。"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([
        "证券代码",
        "市场代码",
        "证券名称",
        "买卖方向",
        "条件类型",
        "触发价",
        "委托价",
        "委托数量",
        "止损价",
        "止盈价",
        "有效期",
        "预计金额",
        "预估费用",
        "备注",
    ])
    for t in _all_tickets(tickets_data):
        f = t.get("fields") or {}
        writer.writerow([
            f.get("code", ""),
            t.get("qmt_code", ""),
            t.get("name", ""),
            "买入" if t.get("side") == "BUY" else "卖出",
            t.get("cond_type", ""),
            f.get("trigger_price", ""),
            f.get("order_price", ""),
            f.get("qty", ""),
            f.get("stop_loss", ""),
            f.get("take_profit", ""),
            f.get("validity", ""),
            t.get("est_amount", ""),
            t.get("est_fee", ""),
            str(t.get("cash_warning") or t.get("note") or ""),
        ])
    return buf.getvalue().encode("gbk", errors="replace")


def export_qmt_json(tickets_data: dict[str, Any]) -> bytes:
    """导出 UTF-8 JSON 委托包，供 Windows 填单助手与 QMT/iQuant 桥接使用。"""
    payload = {
        "schema": "stock_pilot_broker_orders_v1",
        "generated_at": (tickets_data.get("session") or {}).get("market_time", ""),
        "broker": tickets_data.get("broker", ""),
        "broker_label": (tickets_data.get("broker_profile") or {}).get("label", ""),
        "fee_profile": tickets_data.get("fee_profile_label", ""),
        "real_cash": tickets_data.get("real_cash", 0.0),
        "orders": [
            {
                "id": t.get("id"),
                "code": t.get("code"),
                "qmt_code": t.get("qmt_code"),
                "tdx_code": t.get("tdx_code"),
                "name": t.get("name"),
                "side": t.get("side"),
                "cond_type": t.get("cond_type"),
                "trigger_price": float((t.get("fields") or {}).get("trigger_price") or 0.0),
                "price": float((t.get("fields") or {}).get("order_price") or 0.0),
                "qty": int(float((t.get("fields") or {}).get("qty") or 0)),
                "stop_loss": float((t.get("fields") or {}).get("stop_loss") or 0.0),
                "take_profit": float((t.get("fields") or {}).get("take_profit") or 0.0),
                "validity": (t.get("fields") or {}).get("validity", ""),
                "est_amount": t.get("est_amount", 0.0),
                "est_fee": t.get("est_fee", 0.0),
                "reason": t.get("note", ""),
            }
            for t in _all_tickets(tickets_data)
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def build_windows_helper_script(default_server_url: str = "http://127.0.0.1:8765") -> str:
    """生成纯 Python 标准库 Windows 逐格填单 / QMT 确认提交助手脚本。"""
    template = '''# -*- coding: utf-8 -*-
"""Stock Pilot Windows 券商直用填单助手（纯标准库，零第三方依赖）。

用法示例：
  1) 剪贴板逐格填单（推荐国信金太阳 / 大同证券 / 同花顺 PC 客户端，安全零封号风险）：
       python stock_pilot_win_helper.py --file stock_pilot_orders.json --mode clipboard
     或直接从 Mac 的 Stock Pilot 拉取：
       python stock_pilot_win_helper.py --url __DEFAULT_URL__/api/broker-export/qmt-json --mode clipboard

  2) 逐笔人工确认 YES 后提交到本地 MiniQMT / 国信 iQuant 桥接：
       python stock_pilot_win_helper.py --file stock_pilot_orders.json --mode qmt --bridge http://127.0.0.1:18088 --token 你的密钥
"""

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request


def copy_to_clipboard(value: str) -> None:
    text = str(value)
    try:
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
        print(f"  [已复制剪贴板] {text}  -> 请在券商输入框按 Ctrl+V")
    except Exception:
        print(f"  [请手动复制] {text}")


def load_bundle(file_path: str, url: str) -> dict:
    if file_path:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    if not url:
        raise SystemExit("请指定 --file 或 --url")
    with urllib.request.urlopen(url, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_qmt(bridge: str, token: str, order: dict) -> dict:
    endpoint = bridge.rstrip("/") + "/order"
    payload = {
        "code": order["code"],
        "side": order["side"],
        "qty": int(order["qty"]),
        "price": float(order["price"]),
        "reason": f"WinHelper:{order.get('cond_type', '')}",
    }
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Stock Pilot Windows 券商填单助手")
    parser.add_argument("--file", default="", help="导出的 stock_pilot_orders_*.json 路径")
    parser.add_argument("--url", default="", help="Stock Pilot 服务 JSON 地址")
    parser.add_argument("--mode", choices=("clipboard", "qmt"), default="clipboard")
    parser.add_argument("--bridge", default="http://127.0.0.1:18088", help="本地 QMT 桥接地址")
    parser.add_argument("--token", default="", help="QMT 桥接 Token")
    parser.add_argument("--max-yuan", type=float, default=5000.0, help="单笔金额硬上限")
    args = parser.parse_args()

    bundle = load_bundle(args.file, args.url)
    orders = bundle.get("orders") or []
    print(f"=== Stock Pilot 委托单 ({len(orders)} 笔) | 券商：{bundle.get('broker_label', '--')} ===")
    for idx, o in enumerate(orders, 1):
        amt = float(o.get("price") or 0) * int(o.get("qty") or 0)
        print(
            f"[{idx}] {o['side']:4s} {o['code']} {o['name']} | 触发 {o['trigger_price']} "
            f"| 委托 {o['price']} x {o['qty']}股 | 约 ¥{amt:.2f} | {o.get('cond_type', '')}"
        )
    if not orders:
        print("当前暂无待执行委托单。")
        return

    for idx, o in enumerate(orders, 1):
        amt = float(o.get("price") or 0) * int(o.get("qty") or 0)
        print(f"\\n--- 第 {idx}/{len(orders)} 笔：{o['side']} {o['name']} ({o['code']}) ---")
        if args.max_yuan > 0 and amt > args.max_yuan:
            print(f"[硬上限拦截] 金额 ¥{amt:.2f} 超过 --max-yuan ¥{args.max_yuan:.2f}，已跳过！")
            continue

        if args.mode == "clipboard":
            for label, val in (
                ("证券代码", o["code"]),
                ("触发价", o["trigger_price"]),
                ("委托价", o["price"]),
                ("委托数量", o["qty"]),
            ):
                input(f"按回车复制「{label}」({val}) ...")
                copy_to_clipboard(str(val))
            print("本笔参数复制完毕，请在券商端人工核对后点击确认。")
        else:
            ans = input("确认发往本地 QMT 桥接？请输入大写 YES 提交（其他任意键跳过）：").strip()
            if ans != "YES":
                print("已跳过本笔。")
                continue
            try:
                res = post_qmt(args.bridge, args.token, o)
                print("桥接返回：", json.dumps(res, ensure_ascii=False))
            except Exception as exc:
                print("桥接调用失败：", exc)


if __name__ == "__main__":
    main()
'''
    return template.replace("__DEFAULT_URL__", str(default_server_url or "http://127.0.0.1:8765").rstrip("/"))


def check_qmt_bridge_status(db: Any) -> dict[str, Any]:
    """检测已配置的 Windows MiniQMT / iQuant 桥接网关连通性与演练/实盘状态。"""
    cfg = db.get_risk_config()
    url = str(cfg.get("qmt_bridge_url") or "").strip().rstrip("/")
    token = str(cfg.get("qmt_bridge_token") or "").strip()
    if not url:
        return {
            "ok": True,
            "configured": False,
            "connected": False,
            "dry_run": True,
            "order_count": 0,
            "bridge_url": "",
            "message": "尚未配置 Windows QMT 桥接地址",
        }
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{url}/health", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        dry = bool(data.get("dry_run", True))
        return {
            "ok": True,
            "configured": True,
            "connected": bool(data.get("ok")),
            "dry_run": dry,
            "order_count": int(data.get("order_count") or 0),
            "bridge_url": url,
            "message": str(
                data.get("message")
                or ("已连通（DRY-RUN 演练模式）" if dry else "已连通（LIVE 实盘模式）")
            ),
        }
    except urllib.error.HTTPError as exc:
        return {
            "ok": True,
            "configured": True,
            "connected": False,
            "dry_run": True,
            "order_count": 0,
            "bridge_url": url,
            "message": f"桥接网关鉴权或响应异常（HTTP {exc.code}）",
        }
    except Exception as exc:
        return {
            "ok": True,
            "configured": True,
            "connected": False,
            "dry_run": True,
            "order_count": 0,
            "bridge_url": url,
            "message": f"无法连接桥接网关：{str(exc)[:80]}",
        }


def dispatch_ticket_to_qmt(ctx: Any, body: dict[str, Any]) -> dict[str, Any]:
    """人工二次确认后，将单笔条件单/委托发往已配置的 Windows MiniQMT / iQuant 桥接服务。"""
    db = ctx.db
    b = body if isinstance(body, dict) else {}
    if b.get("confirmed") is not True:
        return {"ok": False, "http_status": 400, "error": "请先人工二次确认委托参数后再发送"}

    cfg = db.get_risk_config()
    if cfg.get("emergency_stop"):
        return {"ok": False, "http_status": 403, "error": "急停已开启，拒绝向 Windows QMT 桥接发送任何委托"}

    url = str(cfg.get("qmt_bridge_url") or "").strip().rstrip("/")
    token = str(cfg.get("qmt_bridge_token") or "").strip()
    if not url:
        return {
            "ok": False,
            "http_status": 400,
            "error": "尚未配置 Windows QMT 桥接地址，请先点击「Windows QMT 桥接」完成连接配置",
        }

    code = normalize_code(str(b.get("code") or ""))
    name = str(b.get("name") or code).strip()
    side = str(b.get("side") or "").upper()
    try:
        qty = int(float(b.get("qty") or 0))
        price = float(b.get("price") or 0.0)
    except (TypeError, ValueError):
        return {"ok": False, "http_status": 400, "error": "委托数量或价格格式不正确"}

    if len(code) != 6 or not code.isdigit():
        return {"ok": False, "http_status": 400, "error": "请提供有效的 6 位证券代码"}
    if side not in ("BUY", "SELL"):
        return {"ok": False, "http_status": 400, "error": "委托方向必须为 BUY 或 SELL"}
    if qty <= 0 or qty % 100 != 0:
        return {"ok": False, "http_status": 400, "error": "委托数量必须是 100 的正整数倍"}
    if price <= 0:
        return {"ok": False, "http_status": 400, "error": "委托价格必须大于 0"}

    max_order = float(cfg.get("max_single_order_yuan") or 20000.0)
    amount = round(qty * price, 2)
    if max_order > 0 and amount > max_order:
        return {
            "ok": False,
            "http_status": 403,
            "error": f"风控拦截：委托金额 ¥{amount:.2f} 超过单笔上限 ¥{max_order:.2f}",
        }

    payload = {
        "code": code,
        "side": side,
        "qty": qty,
        "price": round(price, 4),
        "reason": str(b.get("reason") or f"SemiAuto:{name}")[:60],
    }
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{url}/order",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_obj = json.loads(exc.read().decode("utf-8"))
            err_msg = str(err_obj.get("error") or err_obj.get("message") or f"HTTP {exc.code}")
        except Exception:
            err_msg = f"桥接网关返回 HTTP {exc.code}"
        return {"ok": False, "http_status": exc.code, "error": err_msg}
    except Exception as exc:
        return {"ok": False, "http_status": 502, "error": f"发送至 Windows 桥接失败：{str(exc)[:100]}"}

    if not data.get("ok"):
        return {"ok": False, "http_status": 502, "error": str(data.get("error") or "桥接未接受该笔委托")}

    audit = {
        "at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "code": code,
        "name": name,
        "side": side,
        "qty": qty,
        "price": round(price, 4),
        "amount": amount,
        "dry_run": bool(data.get("dry_run", True)),
        "order_id": data.get("order_id"),
        "message": str(data.get("message") or ""),
    }
    db.record_review("qmt_semi_dispatch", f"{code}:{data.get('order_id') or ''}", audit)
    db.add_autotrade_log(
        event="QMT_SEMI",
        code=code,
        name=name,
        mode="qmt",
        detail=audit["message"] or f"{side} {qty}股 @ ¥{price}",
    )
    return {
        "ok": True,
        "dry_run": audit["dry_run"],
        "order_id": audit["order_id"],
        "message": audit["message"],
        "record": data.get("record") or audit,
    }


def get_qmt_bridge_source() -> bytes:
    """读取仓库内置的 bridges/qmt_bridge_server.py 源码供一键下载。"""
    p = Path(__file__).resolve().parent.parent / "bridges" / "qmt_bridge_server.py"
    return p.read_bytes()
