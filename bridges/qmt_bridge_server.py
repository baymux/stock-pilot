# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot Windows MiniQMT / 国信 iQuant 桥接服务（默认 --dry-run 演练模式）。

用法（在装有 大同证券 QMT / 国信证券 iQuant 的 Windows 电脑上运行）：
  1) 演练模式（默认，绝不真实下单，只打印并记录委托日志）：
       python qmt_bridge_server.py --host 0.0.0.0 --port 18088 --token 你的随机密钥

  2) 实盘模式（确认已充分演练且已开通 QMT 极速策略权限后）：
       python qmt_bridge_server.py --live --qmt-path "D:\\大同QMT\\userdata_mini" --account 你的资金账号 --token 你的随机密钥
"""

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _to_qmt_code(code: str) -> str:
    c = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(c) != 6:
        return str(code or "").strip().upper()
    suffix = "SH" if c.startswith(("5", "6", "9")) else "SZ"
    return f"{c}.{suffix}"


class BridgeState:
    def __init__(self, *, dry_run: bool, token: str, qmt_path: str, account_id: str, max_order_yuan: float):
        self.dry_run = dry_run
        self.token = token.strip()
        self.qmt_path = qmt_path.strip()
        self.account_id = account_id.strip()
        self.max_order_yuan = float(max_order_yuan)
        self.lock = threading.RLock()
        self.orders: list[dict[str, Any]] = []
        self.trader: Any = None
        self.account: Any = None
        self.xtconstant: Any = None

    def init_qmt(self) -> None:
        if self.dry_run:
            return
        if not self.qmt_path or not self.account_id:
            raise ValueError("--live 模式必须同时指定 --qmt-path 和 --account")
        from xtquant import xtconstant  # type: ignore
        from xtquant.xttrader import XtQuantTrader  # type: ignore
        from xtquant.xttype import StockAccount  # type: ignore

        session_id = int(time.time()) % 100000
        trader = XtQuantTrader(self.qmt_path, session_id)
        trader.start()
        ret = trader.connect()
        if ret != 0:
            raise RuntimeError(f"连接 MiniQMT 失败，返回码: {ret}")
        acc = StockAccount(self.account_id, "STOCK")
        sub_ret = trader.subscribe(acc)
        if sub_ret != 0:
            raise RuntimeError(f"订阅资金账号失败，返回码: {sub_ret}")
        self.trader = trader
        self.account = acc
        self.xtconstant = xtconstant

    def handle_order(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        code = str(body.get("code") or "").strip()
        side = str(body.get("side") or "").upper()
        qty = int(body.get("qty") or 0)
        price = float(body.get("price") or 0.0)
        reason = str(body.get("reason") or "StockPilot")

        if side not in ("BUY", "SELL"):
            return 400, {"ok": False, "error": "side 必须是 BUY 或 SELL"}
        if qty <= 0 or qty % 100 != 0:
            return 400, {"ok": False, "error": "qty 必须是 100 的正整数倍"}
        if price <= 0:
            return 400, {"ok": False, "error": "price 必须大于 0"}
        amount = qty * price
        if self.max_order_yuan > 0 and amount > self.max_order_yuan:
            return 403, {"ok": False, "error": f"桥接二次风控拦截：委托金额 ¥{amount:.2f} 超过桥接上限 ¥{self.max_order_yuan:.2f}"}

        qmt_code = _to_qmt_code(code)
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "qmt_code": qmt_code,
            "side": side,
            "qty": qty,
            "price": round(price, 4),
            "amount": round(amount, 2),
            "reason": reason,
            "dry_run": self.dry_run,
        }

        with self.lock:
            if self.dry_run:
                rec["order_id"] = f"DRY-{len(self.orders) + 1}"
                self.orders.append(rec)
                print(f"[DRY-RUN] {rec}", flush=True)
                return 200, {
                    "ok": True,
                    "dry_run": True,
                    "order_id": rec["order_id"],
                    "message": f"[演练模式未真实下单] {qmt_code} {side} {qty} 股 @ ¥{price:.3f}",
                    "record": rec,
                }

            order_type = self.xtconstant.STOCK_BUY if side == "BUY" else self.xtconstant.STOCK_SELL
            oid = self.trader.order_stock(
                self.account,
                qmt_code,
                order_type,
                qty,
                self.xtconstant.FIX_PRICE,
                price,
                "StockPilot",
                reason[:32],
            )
            rec["order_id"] = oid
            self.orders.append(rec)
            print(f"[LIVE ORDER] {rec}", flush=True)
            if oid == -1:
                return 500, {"ok": False, "dry_run": False, "error": "MiniQMT 返回下单失败 (-1)"}
            return 200, {
                "ok": True,
                "dry_run": False,
                "order_id": oid,
                "message": f"[实盘已报单] 合同号 {oid}: {qmt_code} {side} {qty} 股 @ ¥{price:.3f}",
                "record": rec,
            }


def make_handler(state: BridgeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            _ = (fmt, args)

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not state.token:
                return True
            auth = self.headers.get("Authorization", "")
            return auth == f"Bearer {state.token}"

        def do_GET(self) -> None:
            if self.path == "/health":
                if not self._check_auth():
                    self._send(401, {"ok": False, "error": "Token 错误"})
                    return
                self._send(
                    200,
                    {
                        "ok": True,
                        "dry_run": state.dry_run,
                        "order_count": len(state.orders),
                        "message": "Stock Pilot QMT Bridge 运行正常",
                    },
                )
                return
            self._send(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            if self.path != "/order":
                self._send(404, {"ok": False, "error": "Not found"})
                return
            if not self._check_auth():
                self._send(401, {"ok": False, "error": "Token 错误"})
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, {"ok": False, "error": "无效 JSON"})
                return
            status, payload = state.handle_order(body)
            self._send(status, payload)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Stock Pilot Windows QMT/iQuant 桥接服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（局域网/Tailscale 可设为 0.0.0.0）")
    parser.add_argument("--port", type=int, default=18088, help="监听端口")
    parser.add_argument("--token", default="", help="Bearer 鉴权密钥（建议必填）")
    parser.add_argument("--live", action="store_true", help="显式开启实盘模式（不加此参数默认 DRY-RUN 演练）")
    parser.add_argument("--qmt-path", default="", help="MiniQMT userdata_mini 路径")
    parser.add_argument("--account", default="", help="券商资金账号")
    parser.add_argument("--max-order-yuan", type=float, default=5000.0, help="桥接端二次单笔金额上限")
    args = parser.parse_args()

    dry_run = not args.live
    state = BridgeState(
        dry_run=dry_run,
        token=args.token,
        qmt_path=args.qmt_path,
        account_id=args.account,
        max_order_yuan=args.max_order_yuan,
    )
    state.init_qmt()

    mode_str = "DRY-RUN 演练模式（不会真实下单）" if dry_run else "⚠️ LIVE 实盘模式（将真实报单）"
    print(f"Stock Pilot QMT Bridge 启动于 http://{args.host}:{args.port} | {mode_str}", flush=True)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止桥接服务。", flush=True)
        sys.exit(0)


if __name__ == "__main__":
    main()
