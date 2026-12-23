"""用本机回环 HTTP 接收端和临时库验证拒收、重开、重试及去重。"""

import json
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from backend.db import Database
from backend.monitor import HoldingMonitor


def sample(*args, **kwargs):
    return {
        "code": "600036",
        "name": "本地样本",
        "is_etf": False,
        "source": "fixture",
        "last_bar_date": "2026-12-23",
        "market_time": "2026-12-23 13:33:00",
        "indicators": {},
        "decision": {
            "last_price": 9.4,
            "last_pct": 0,
            "bias20": 0,
            "action": "WAIT",
            "badge": "等待",
            "headline": "等待",
            "pct_5d": 0,
            "vol_ratio": 1,
        },
    }


def exercise(channel):
    requests = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append("600036" in json.dumps(payload))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            # 首次只返回 HTTP 200 和空对象，不构成渠道确认。
            success = {"code": 0} if channel == "feishu" else {"errcode": 0}
            self.wfile.write(json.dumps({} if len(requests) == 1 else success).encode())

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server,
        TemporaryDirectory() as tmp,
    ):
        url = f"http://127.0.0.1:{server.server_port}/test"
        opener = build_opener(ProxyHandler({}))

        def local(request, timeout):
            if request.full_url != url:
                raise AssertionError("禁止访问外部接收端")
            return opener.open(request, timeout=timeout)

        db_path = Path(tmp) / "sample.db"
        worker = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        worker.start()
        attempts = []
        try:
            with (
                patch(
                    "backend.market.now_cn", return_value=datetime(2026, 12, 23, 13, 34)
                ),
                patch("backend.datasources.urllib.request.urlopen", side_effect=local),
            ):
                for i in range(3):
                    with closing(Database(db_path)) as db:
                        if i == 0:
                            db.adjust_real_account(
                                "set", cash=20000, deposited_capital=20000
                            )
                            db.create_or_add_holding(
                                code="600036",
                                name="本地样本",
                                is_etf=False,
                                qty=100,
                                price=10,
                                stop_loss=9.7,
                                account_type="real",
                            )
                            db.save_datasource_config(
                                {
                                    "notify_type": channel,
                                    "notify_webhook_url": url,
                                    "notify_enabled": True,
                                }
                            )
                        ctx = SimpleNamespace(db=db, analyze_symbol=sample)
                        result = HoldingMonitor(ctx).run_checkup(
                            push_webhook=True, only_new_alerts=True
                        )
                        records = db._conn.execute(
                            "select event_id, attempts, delivered_at from alert_deliveries where channel=?",
                            (channel,),
                        ).fetchall()
                        if not records or any(
                            row[1] != min(i + 1, 2) or bool(row[2]) != (i >= 1)
                            for row in records
                        ):
                            raise AssertionError("回执与投递次数不一致")
                        attempts.append(
                            {
                                "event_ids": sorted(row[0] for row in records),
                                "sent_ok": result["pushed"],
                                "received_count": len(requests),
                            }
                        )
        finally:
            server.shutdown()
            worker.join(2)
        if (
            requests != [True, True]
            or [a["sent_ok"] for a in attempts] != [False, True, False]
            or any(a["event_ids"] != attempts[0]["event_ids"] for a in attempts)
        ):
            raise AssertionError("风险事件丢失或重复投递")
        return attempts


if __name__ == "__main__":
    print(
        json.dumps(
            {key: exercise(key) for key in ("feishu", "wecom", "dingtalk")}, indent=2
        )
    )
