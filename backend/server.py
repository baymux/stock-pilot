# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot HTTP 服务（纯 Python 标准库，仅监听 127.0.0.1 回环地址）。"""

import json
import math
import uuid
import time
import mimetypes
import re
import threading
import traceback
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import radar, tape
from .calendar_cn import fetch_szse_month_calendar, get_trading_phase, market_open, now_cn
from .chanlun import analyze_chanlun
from .config import DATA_DIR, WEB_DIR, is_etf_code, normalize_code
from .datasources import (
    fetch_enriched_stock_intel,
    get_masked_datasource_config,
    search_eastmoney_smart_tag,
    search_iwencai_screener,
    send_webhook_notification,
    test_datasource,
)
from .db import Database, today_str
from .indicators import compute_indicators, compute_kline_signals
from .kline_patterns import detect_kline_patterns
from .etf_data import calc_etf_basket_overlap, fetch_etf_pcf, fetch_etf_shares_overview
from .llm import (
    DEFAULT_PROMPTS,
    ai_analyze_news,
    ai_debate_stock,
    ai_diagnose_stock,
    ai_analyze_module,
    get_masked_llm_config,
    test_llm_connection,
)
from .market import (
    evaluate_quote_freshness,
    fetch_batch_quotes,
    fetch_tencent_batch_quotes,
    fetch_intraday,
    fetch_klines,
    fetch_stock_ticks,
    fetch_suspension_list,
    get_data_capability_matrix,
    is_executable_quote,
    is_stale_quote,
    search_symbols,
)
from . import operations, observation, credentials, market_snapshot
from .profiles import volume_pace
from .news_review import (
    fetch_hot_stocks,
    fetch_market_news,
    fetch_stock_news,
)
from .policy_news import (
    DEFAULT_KEY_DEPARTMENTS as POLICY_DEFAULT_KEY_DEPTS,
    clear_policy_cache,
    fetch_gov_departments as fetch_policy_departments,
    get_policy_news_view,
    short_dept_name as short_policy_dept_name,
)
from .fund_flow import (
    fetch_board_constituents,
    get_fund_flow_overview,
    get_fund_flow_trend,
)
from .lhb import (
    fetch_lhb_daily,
    fetch_lhb_seats,
)
from .notices import fetch_stock_notices
from .hot_center import (
    fetch_cls_calendar,
    fetch_concept_events,
    fetch_hot_stocks_cn,
    fetch_hot_topics,
    fetch_invest_timeline,
)
from .strategy import (
    GLOSSARY,
    evaluate_intraday,
    evaluate_stock,
)

_DESK_QUOTES_LOCK = threading.RLock()
_DESK_QUOTES_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_desk_quotes_cache() -> None:
    """清空自选报价短防抖缓存（便于单元测试）。"""
    with _DESK_QUOTES_LOCK:
        _DESK_QUOTES_CACHE.clear()


class AppContext:
    def __init__(self, db: Database):
        self.db = db

    def analyze_symbol(self, code: str, period: str = "1d", force_refresh: bool = False) -> dict[str, Any]:
        norm = normalize_code(code)
        market_data = fetch_klines(self.db, norm, period=period, limit=240, force_refresh=force_refresh)
        bars = market_data["bars"]
        ind = compute_indicators(bars)
        pace = volume_pace(bars, evaluate_quote_freshness(market_data)) if period == "1d" else None
        same_clock=None
        if period=="1d" and evaluate_quote_freshness(market_data)["state"]=="live":
            same_clock=tape.verified_clock(self.db,norm,market_data.get("market_time"),collect=True)
            ind["intraday_volume"]=True
            if same_clock is not None:
                ind["vol_ratio"][-1]=same_clock["ratio"]
            else:
                ind["same_clock_missing"]=True
        chan = analyze_chanlun(bars, ind)
        kline_patterns = detect_kline_patterns(bars, ind=ind, is_etf=bool(market_data["is_etf"]))
        risk_cfg = self.db.get_risk_config()
        decision = evaluate_stock(
            bars=bars,
            ind=ind,
            chan=chan,
            position=None,
            risk_cfg=risk_cfg,
            is_etf=bool(market_data["is_etf"]),
        )
        # 若自选池里存在且名称曾是纯代码，顺便补全中文名
        wl_item = self.db.get_watchlist_item(norm)
        if wl_item and (wl_item["name"] == norm) and market_data["name"] != norm:
            self.db.fill_watch_name(norm, market_data["name"])


        last_bar_date = str(market_data.get("last_bar_date") or (bars[-1].get("time") if bars else ""))[:10]
        res_obj = {
            "code": norm,
            "name": market_data["name"],
            "is_etf": bool(market_data["is_etf"]),
            "decimal": market_data["decimal"],
            "period": market_data["period"],
            "depth": market_data.get("depth",{}),
            "suspended": bool(market_data.get("suspended")),
            "source": market_data["source"],
            "last_bar_date": last_bar_date,
            "adjust": market_data.get("adjust", "unknown"), "source_change": market_data.get("source_change"),
            "volume_unit": market_data.get("volume_unit", "unknown"), "currency": "CNY",
            "market_time": str(market_data.get("market_time") or ""),
            "is_stale": bool(market_data.get("is_stale", False)),
            "quote_quality": str(market_data.get("quote_quality") or ("stale" if is_stale_quote(market_data) else "fresh")),
            "fetched_at": market_data["fetched_at"],
            "bars": bars,
            "volume_pace": pace, "same_clock":same_clock,
            "indicators": ind,
            "kline_studio": compute_kline_signals(bars, ind),
            "chanlun": {
                "std_count": chan["std_count"],
                "pens": chan["pens"],
                "centers": chan["centers"],
                "signals": chan["signals"],
            },
            "kline_patterns": kline_patterns,
            "decision": decision,
            "risk_config": risk_cfg,
        }
        res_obj["quote_freshness"] = evaluate_quote_freshness(res_obj)
        now=now_cn()
        closed=bool(bars and (last_bar_date<str(now.date()) or
            (last_bar_date==str(now.date()) and now.strftime("%H:%M")>="15:00")))
        if period.endswith("m") and bars:
            closed=bool(len(str(bars[-1]["time"]))>=16 and str(bars[-1]["time"])[:16]<now.strftime("%Y-%m-%d %H:%M"))
        if period in ("1w","1mo"):
            closed=False
        res_obj["technical"]=tape.technical(bars,closed=closed)
        if period=="1d" and len(bars)>=22 and closed and not res_obj["is_stale"]:
            prev=bars[-2]["close"]
            top=max(b["high"] for b in bars[-22:-2])
            last=bars[-1]["close"]
            average=sum(b["close"] for b in bars[-21:-1])/20
            if average and prev:
                self.db.save_state("signal:"+norm,dict(day=last_bar_date,at=tape.stamp(),previous=prev,
                    top=top,close=last,average=average,mean=abs(100*(last/average-1)),
                    breakout=100*(prev-last)/prev if prev>top and top<=last<prev else None))
                self.db.save_state("technical:"+norm,res_obj["technical"])
        return res_obj

    def get_watchlist_summary(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        items = self.db.list_watchlist()
        out: list[dict[str, Any]] = []
        for w in items:
            code = w["code"]
            try:
                ana = self.analyze_symbol(code, period="1d", force_refresh=force_refresh)
                dec = ana["decision"]
                out.append(
                    {
                        "code": code,
                        "name": ana["name"] or w["name"],
                        "is_etf": bool(ana["is_etf"]),
                        "note": w.get("note", ""),
                        "last_price": dec["last_price"],
                        "last_pct": dec["last_pct"],
                        "pct_5d": dec["pct_5d"],
                        "bias20": dec["bias20"],
                        "trend": dec["trend"],
                        "action": dec["action"],
                        "badge": dec["badge"],
                        "headline": dec["headline"],
                        "has_position": False,
                        "source": ana["source"],
                    }
                )
            except Exception as exc:
                out.append(
                    {
                        "code": code,
                        "name": w["name"],
                        "is_etf": bool(w["is_etf"]),
                        "note": w.get("note", ""),
                        "last_price": None,
                        "last_pct": None,
                        "pct_5d": None,
                        "bias20": None,
                        "trend": "--",
                        "action": "WAIT",
                        "badge": "🟡 行情暂不可用",
                        "headline": f"获取行情失败：{exc}",
                        "has_position": False,
                        "source": "error",
                    }
                )
        return out



def make_handler(ctx: AppContext, web_dir: Path = WEB_DIR):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # 保持控制台简洁
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            # 只返回配置状态，浏览器无需接触已存桥接凭据。
            if isinstance(payload, dict):
                for root in (payload, payload.get("data")):
                    if isinstance(root, dict) and isinstance(root.get("risk_config"), dict):
                        cfg = root["risk_config"]
                        root["risk_config"] = {k: v for k, v in cfg.items() if k != "qmt_bridge_token"}
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._finish_response(raw)

        def _send_file(self, file_path: Path) -> None:
            if not file_path.exists() or not file_path.is_file():
                self._send_json({"ok": False, "error": "页面或资源不存在"}, status=404)
                return
            mime, _ = mimetypes.guess_type(str(file_path))
            content = file_path.read_bytes()
            self.send_response(200)
            ctype = mime or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self._finish_response(content)

        def _send_download(self, raw: bytes, filename: str, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._finish_response(raw)

        def _finish_response(self, content):
            try:
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                # 刷新或关闭页面时客户端已经离开，不要再向断开的连接发送 500。
                self.close_connection=True

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/api/health":
                    from . import paper_sim as _ps
                    sess = _ps.get_market_session_state()
                    self._send_json({
                        "ok": True,
                        "app": "stock-pilot",
                        "version": operations.VERSION,
                        "server_time": sess["market_time"],
                        "session": sess,
                    })
                    return

                if path == "/api/radar/indices":
                    self._send_json(dict(ok=True, **radar.market_strip(ctx.db)))
                    return
                if path == "/api/radar/stock":
                    self._send_json(dict(ok=True, quote=radar.stock_preview(ctx.db, qs.get("code", [""])[0])))
                    return
                if path in ("/api/radar/history","/api/market/breadth"):
                    data = radar.history(ctx.db, qs.get("start", [""])[0], qs.get("end", [""])[0],
                                         int(qs.get("threshold", ["0"])[0]))
                    self._send_json(dict(ok=True, **data))
                    return

                if path == "/api/radar":
                    focus = None if qs.get("preserve_focus") == ["1"] else qs.get("code", [""])[0]
                    self._send_json(dict(ok=True, **radar.view(ctx.db, focus, qs.get("refresh") == ["1"])))
                    return

                if path == "/api/credentials":
                    self._send_json(dict(ok=True, items=credentials.statuses(ctx.db)))
                    return

                if path == "/api/desk":
                    self._send_json({"ok": True, "calendar": get_trading_phase(), "watch": ctx.db.list_watchlist(),
                                     "risk_config": ctx.db.get_risk_config()})
                    return

                if path == "/api/desk/quotes":
                    if qs.get("scheduled") == ["1"]:
                        self._send_json(dict(ok=True, quotes={}, updated=0))
                        return
                    codes = [w["code"] for w in ctx.db.list_watchlist()]
                    refresh = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    cache_key = ",".join(sorted(codes))
                    ttl = 8.0 if market_open(now_cn()) else 60.0
                    now_ts = time.time()
                    quotes: dict[str, Any] | None = None
                    if not refresh:
                        with _DESK_QUOTES_LOCK:
                            hit = _DESK_QUOTES_CACHE.get(cache_key)
                            if hit and (now_ts - hit[0]) < ttl:
                                quotes = {k: dict(v) for k, v in hit[1].items()}
                    if quotes is None:
                        try:
                            fetched = fetch_tencent_batch_quotes(codes, timeout=5)
                            quotes = {k: dict(v) for k, v in fetched.items()}
                            if quotes:
                                with _DESK_QUOTES_LOCK:
                                    _DESK_QUOTES_CACHE[cache_key] = (now_ts, {k: dict(v) for k, v in quotes.items()})
                        except (OSError, ValueError, RuntimeError):
                            quotes = {}
                    for q in quotes.values():
                        q["freshness"] = evaluate_quote_freshness(q)
                    self._send_json({"ok": True, "quotes": quotes})
                    return

                if path == "/api/data/catalog":
                    from . import data_catalog
                    self._send_json(data_catalog.build_data_catalog(ctx.db))
                    return

                if path == "/api/strategies/catalog":
                    from . import strategy_library
                    self._send_json(strategy_library.get_public_catalog(ctx.db))
                    return

                if path == "/api/strategies/ai/catalog":
                    from . import ai_strategies
                    self._send_json(ai_strategies.get_ai_strategy_catalog(ctx.db))
                    return

                m_ai_job = re.fullmatch(r"/api/strategies/ai/jobs/([0-9a-zA-Z_-]+)", path)
                if m_ai_job:
                    from . import ai_strategies
                    res = ai_strategies.get_ai_strategy_job(ctx.db, m_ai_job.group(1))
                    self._send_json(res, status=(200 if res.get("ok") else 404))
                    return

                if path == "/api/strategies/ai/picks":
                    from . import ai_strategies
                    self._send_json(
                        ai_strategies.list_ai_picks(
                            ctx.db,
                            prompt_key=str(qs.get("prompt_key", [""])[0] or ""),
                            category=str(qs.get("category", [""])[0] or ""),
                            q=str(qs.get("q", [""])[0] or ""),
                        )
                    )
                    return

                if path == "/api/strategies/ai/records":
                    from . import ai_strategies
                    self._send_json(
                        ai_strategies.list_ai_records(
                            ctx.db,
                            prompt_key=str(qs.get("prompt_key", [""])[0] or ""),
                            category=str(qs.get("category", [""])[0] or ""),
                            q=str(qs.get("q", [""])[0] or ""),
                        )
                    )
                    return

                if path == "/api/smart-pick/config":
                    from . import smart_pick
                    cfg = smart_pick.get_smart_pick_config(ctx.db)
                    timer_obj = getattr(ctx, "smart_pick_timer", None)
                    t_status = timer_obj.get_status() if timer_obj else {
                        "running": False,
                        "enabled": bool(cfg["timer"].get("enabled", False)),
                        "trading_days_only": bool(cfg["timer"].get("trading_days_only", True)),
                        "run_times": list(cfg["timer"].get("run_times") or []),
                        "auto_sell_check_interval_min": int(cfg["timer"].get("auto_sell_check_interval_min") or 0),
                        "next_run_hint": "已关闭" if not cfg["timer"].get("enabled") else "待启动",
                        "last_run_at": "",
                        "last_exit_check_at": "",
                    }
                    self._send_json({"ok": True, "config": cfg, "timer_status": t_status})
                    return

                m_sp_job = re.fullmatch(r"/api/smart-pick/jobs/([0-9a-zA-Z_-]+)", path)
                if m_sp_job:
                    from . import smart_pick
                    res = smart_pick.get_smart_pick_job(m_sp_job.group(1), db=ctx.db)
                    self._send_json(res, status=(200 if res.get("ok") else 404))
                    return

                if path == "/api/smart-pick/runs":
                    from . import smart_pick
                    try:
                        lim = int(qs.get("limit", ["30"])[0])
                    except ValueError:
                        lim = 30
                    self._send_json(smart_pick.list_smart_pick_runs(ctx.db, limit=lim))
                    return

                m_sp_run = re.fullmatch(r"/api/smart-pick/runs/([0-9a-zA-Z_-]+)", path)
                if m_sp_run:
                    from . import smart_pick
                    res = smart_pick.get_smart_pick_run(ctx.db, m_sp_run.group(1))
                    self._send_json(res, status=(200 if res.get("ok") else 404))
                    return

                if path == "/api/paper-sim/dashboard":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    ref = (qs.get("refresh", ["1"])[0]) not in ("0", "false", "no")
                    self._send_json(paper_sim.get_dashboard(ctx.db, refresh_quotes=ref, exit_rules=sp_cfg.get("sim_exit_rules")))
                    return

                if path == "/api/paper-sim/watch":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    ref = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    self._send_json(paper_sim.get_realtime_watch_view(ctx.db, sp_cfg, refresh_quotes=ref))
                    return

                if path == "/api/paper-sim/deliveries":
                    from . import paper_sim
                    try:
                        lim = int(qs.get("limit", ["200"])[0])
                    except ValueError:
                        lim = 200
                    self._send_json(
                        paper_sim.list_deliveries(
                            ctx.db,
                            side=str(qs.get("side", [""])[0] or ""),
                            code=str(qs.get("code", [""])[0] or ""),
                            limit=lim,
                        )
                    )
                    return

                if path == "/api/paper-sim/deliveries.csv":
                    from . import paper_sim
                    csv_bytes = paper_sim.export_deliveries_csv(ctx.db).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="paper_sim_deliveries.csv"')
                    self.send_header("Content-Length", str(len(csv_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(csv_bytes)
                    return

                if path == "/api/paper-sim/analytics":
                    from . import paper_sim
                    self._send_json(paper_sim.get_performance_review(ctx.db))
                    return

                if path == "/api/paper-sim/review.md":
                    from . import paper_sim
                    md_bytes = paper_sim.export_review_markdown(ctx.db).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/markdown; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="paper_sim_review.md"')
                    self.send_header("Content-Length", str(len(md_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(md_bytes)
                    return

                if path == "/api/paper-sim/actions":
                    from . import paper_sim
                    try:
                        lim = int(qs.get("limit", ["200"])[0])
                    except ValueError:
                        lim = 200
                    self._send_json(
                        paper_sim.list_action_logs(
                            ctx.db,
                            action_type=str(qs.get("action_type", [""])[0] or ""),
                            limit=lim,
                        )
                    )
                    return

                if path == "/api/real-trade/dashboard":
                    from . import real_trade
                    ref = (qs.get("refresh", ["1"])[0]) not in ("0", "false", "no")
                    self._send_json(real_trade.get_dashboard(ctx.db, refresh_quotes=ref))
                    return

                if path == "/api/real-trade/logs":
                    from . import real_trade
                    try:
                        lim = int(qs.get("limit", ["200"])[0])
                    except ValueError:
                        lim = 200
                    self._send_json(real_trade.get_logs(ctx.db, limit=lim))
                    return

                if path == "/api/system/capabilities":
                    self._send_json({"ok": True, "items": get_data_capability_matrix(ctx.db),
                                     "snapshots": operations.snapshot_status(ctx.db),
                                     "runtime": ctx.db.read_state("runtime:" + now_cn().date().isoformat()),
                                     "observation": observation.coverage(ctx.db, now_cn()),
                                     "switches": ctx.db.reviews("source", 10)})
                    return

                if path == "/api/calendar/status":
                    self._send_json({"ok": True, "data": get_trading_phase()})
                    return

                if path == "/api/calendar/verify":
                    now_d = now_cn().date()
                    y = int(qs.get("year", [now_d.year])[0])
                    m = int(qs.get("month", [now_d.month])[0])
                    self._send_json(fetch_szse_month_calendar(y, m))
                    return

                if path == "/api/market/suspensions":
                    d_str = qs.get("date", [None])[0]
                    self._send_json(fetch_suspension_list(ctx.db, trade_date=d_str))
                    return

                if path == "/api/market/page":
                    from .market_board import page
                    self._send_json(dict(ok=True,**page(ctx.db,{k:v[0] for k,v in qs.items()})))
                    return
                if path == "/api/etf/shares":
                    d_str = qs.get("date", [None])[0]
                    q_str = str(qs.get("query", [""])[0] or "")
                    self._send_json(fetch_etf_shares_overview(ctx.db, trade_date=d_str, query=q_str))
                    return

                if path == "/api/etf/pcf":
                    c_str = str(qs.get("code", [""])[0] or "")
                    d_str = qs.get("date", [None])[0]
                    self._send_json(fetch_etf_pcf(ctx.db, c_str, trade_date=d_str))
                    return

                if path == "/api/etf/overlap":
                    ca = str(qs.get("code_a", ["510300"])[0] or "510300")
                    cb = str(qs.get("code_b", ["510500"])[0] or "510500")
                    d_str = qs.get("date", [None])[0]
                    pa = fetch_etf_pcf(ctx.db, ca, trade_date=d_str)
                    pb = fetch_etf_pcf(ctx.db, cb, trade_date=d_str)
                    if not pa.get("ok") or not pb.get("ok"):
                        self._send_json(
                            {
                                "ok": False,
                                "code_a": ca,
                                "code_b": cb,
                                "pcf_a": pa,
                                "pcf_b": pb,
                                "error": " / ".join([str(x.get("error") or "") for x in (pa, pb) if not x.get("ok")]),
                            }
                        )
                        return
                    self._send_json({**calc_etf_basket_overlap(pa, pb), "pcf_a_meta": {"trade_date": pa.get("trade_date"), "cash_placeholder_excluded": pa.get("cash_placeholder_excluded")}, "pcf_b_meta": {"trade_date": pb.get("trade_date"), "cash_placeholder_excluded": pb.get("cash_placeholder_excluded")}})
                    return

                if path == "/api/policy/departments":
                    force = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    depts = fetch_policy_departments(ctx.db, force=force)
                    enriched = [
                        {
                            "name": d.get("name", ""),
                            "short": short_policy_dept_name(d.get("name", "")),
                            "url": d.get("url", ""),
                        }
                        for d in depts
                        if d.get("name")
                    ]
                    key_depts = ctx.db.get_policy_key_depts(POLICY_DEFAULT_KEY_DEPTS)
                    self._send_json(
                        {
                            "ok": True,
                            "departments": enriched,
                            "key_departments": key_depts,
                            "default_key_departments": list(POLICY_DEFAULT_KEY_DEPTS),
                            "total": len(enriched),
                        }
                    )
                    return

                if path == "/api/policy/news":
                    dept = qs.get("dept", [""])[0]
                    keyword = qs.get("q", [""])[0]
                    scope = qs.get("scope", ["all"])[0]
                    sector = qs.get("sector", [""])[0]
                    try:
                        limit_n = int(qs.get("limit", ["100"])[0])
                    except ValueError:
                        limit_n = 100
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    data = get_policy_news_view(
                        ctx.db,
                        dept=dept,
                        keyword=keyword,
                        scope=scope,
                        sector=sector,
                        limit=limit_n,
                        refresh=refresh,
                    )
                    self._send_json(data)
                    return

                if path == "/api/fund-flow/overview":
                    q_date = qs.get("date", [""])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    self._send_json(get_fund_flow_overview(ctx.db, date=q_date, refresh=refresh))
                    return

                if path == "/api/fund-flow/constituents":
                    bk_code = qs.get("code", [""])[0]
                    try:
                        lim = int(qs.get("limit", ["30"])[0])
                    except ValueError:
                        lim = 30
                    res = fetch_board_constituents(bk_code, limit=lim)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/fund-flow/trend":
                    kind = qs.get("kind", ["industry"])[0]
                    bk_code = qs.get("code", [""])[0]
                    q_date = qs.get("date", [""])[0]
                    res = get_fund_flow_trend(ctx.db, kind=kind, code=bk_code, date=q_date)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/lhb/daily":
                    q_date = qs.get("date", [""])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_lhb_daily(date=q_date, refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/lhb/seats":
                    code = qs.get("code", [""])[0]
                    q_date = qs.get("date", [""])[0]
                    res = fetch_lhb_seats(code, date=q_date)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/notices":
                    q_kw = qs.get("q", [""])[0]
                    q_list = qs.get("stock_list", [""])[0]
                    q_scope = qs.get("scope", ["all"])[0]
                    try:
                        q_page = int(qs.get("page", ["1"])[0])
                    except ValueError:
                        q_page = 1
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_stock_notices(
                        ctx.db,
                        stock_list=q_list,
                        scope=q_scope,
                        keyword=q_kw,
                        page=q_page,
                        refresh=refresh,
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/hot/stocks":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_hot_stocks_cn(limit=50, refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/hot/themes":
                    q_date = qs.get("date", [""])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_concept_events(date=q_date, refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/hot/topics":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_hot_topics(size=20, refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/hot/timeline":
                    q_month = qs.get("month", [""])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_invest_timeline(year_month=q_month, refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/hot/calendar":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    res = fetch_cls_calendar(refresh=refresh)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/watchlist":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    items = ctx.get_watchlist_summary(force_refresh=refresh)
                    self._send_json({"ok": True, "items": items, "risk_config": ctx.db.get_risk_config()})
                    return

                if path == "/api/search":
                    q = qs.get("q", [""])[0]
                    results = []
                    if q.strip():
                        results = [dict(code=w["code"], name=w["name"], is_etf=bool(w["is_etf"]), market_label="我的自选")
                                   for w in ctx.db.list_watchlist() if q.strip() in w["name"] or q.strip() in w["code"]]
                        if not any(q.strip() in (i["name"], i["code"]) for i in results):
                            try:
                                local = {w["code"] for w in results}
                                results.extend(w for w in search_symbols(q) if w["code"] not in local)
                            except Exception:
                                if not results:
                                    self._send_json(dict(ok=False, error="搜索暂不可用，可直接输入六位代码"), status=503)
                                    return
                    self._send_json({"ok": True, "items": results})
                    return

                if path == "/api/hot":
                    mode = qs.get("mode", ["rank"])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    data = fetch_hot_stocks(ctx.db, mode=mode, force_refresh=refresh)
                    self._send_json({"ok": True, "data": data})
                    return

                m_intra = re.fullmatch(r"/api/intraday/([0-9a-zA-Z]{6})", path)
                if m_intra:
                    code = normalize_code(m_intra.group(1))
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    lite = (qs.get("lite", ["0"])[0]) in ("1", "true", "yes")
                    intra = fetch_intraday(ctx.db, code, force_refresh=refresh)
                    if lite:
                        self._send_json({"ok": True, "data": intra})
                        return
                    daily_dec = None
                    pos_metrics = None
                    try:
                        ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
                        daily_dec = ana["decision"]
                        pos_metrics = daily_dec.get("position_metrics")
                    except Exception:
                        pass
                    if (not daily_dec or intra.get("is_stale") or not radar.current_series(intra, now_cn())
                            or not market_open(now_cn()) or ana.get("quote_freshness", {}).get("state") != "live"):
                        intra_eval = dict(markers=[], summary=dict(action="WAIT", badge="仅研究",
                            headline="休市或缺少有效的当日行情", detail="仅查看分时走势，暂停生成买卖提示。"))
                    else:
                        intra_eval = evaluate_intraday(intra, daily_dec, pos_metrics)
                    self._send_json({"ok": True, "data": {**intra, **intra_eval, "daily_action": (daily_dec or {}).get("action", "WAIT"), "daily_badge": (daily_dec or {}).get("badge", "")}})
                    return

                m_ticks = re.fullmatch(r"/api/ticks/([0-9a-zA-Z]{6})", path)
                if m_ticks:
                    code = normalize_code(m_ticks.group(1))
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    try:
                        lim = int(qs.get("limit", ["120"])[0])
                    except ValueError:
                        lim = 120
                    try:
                        data = fetch_stock_ticks(ctx.db, code, limit=lim, force_refresh=refresh)
                        self._send_json({"ok": True, "data": data})
                    except Exception as exc:
                        self._send_json({"ok": False, "error": str(exc)}, status=503)
                    return

                m_news = re.fullmatch(r"/api/news/stock/([0-9a-zA-Z]{6})", path)
                if m_news:
                    code = normalize_code(m_news.group(1))
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    wl = ctx.db.get_watchlist_item(code)
                    name = qs.get("name", [""])[0] or (wl["name"] if wl else code)
                    data = fetch_stock_news(ctx.db, code, name, force_refresh=refresh)
                    self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/news/market":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    items = fetch_market_news(ctx.db, limit=25, force_refresh=refresh)
                    self._send_json({"ok": True, "items": items})
                    return

                if path == "/api/datasources/config":
                    self._send_json({"ok": True, "data": get_masked_datasource_config(ctx.db)})
                    return

                m_intel = re.fullmatch(r"/api/intel/([0-9a-zA-Z]{6})", path)
                if m_intel:
                    code = normalize_code(m_intel.group(1))
                    q_name = qs.get("name", [""])[0].strip()
                    name = q_name if (q_name and q_name != code) else ""
                    if not name:
                        wl = ctx.db.get_watchlist_item(code)
                        wl_name = str((wl or {}).get("name") or "").strip()
                        if wl_name and wl_name != code:
                            name = wl_name
                    if not name:
                        cached_k = ctx.db.get_kline_cache(f"{code}:1d:240")
                        ck_name = str((cached_k[0] or {}).get("name") or "").strip() if (cached_k and isinstance(cached_k[0], dict)) else ""
                        if ck_name and ck_name != code:
                            name = ck_name
                    if not name:
                        name = code
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    data = fetch_enriched_stock_intel(ctx.db, code, name, limit=6, force_refresh=refresh)
                    self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/stock/buyer-audit":
                    from . import buyer_intel
                    code_q = qs.get("code", [""])[0]
                    ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(buyer_intel.fetch_stock_buyer_audit(ctx.db, code_q, force_refresh=ref))
                    return

                if path == "/api/market/macro-pulse":
                    from . import buyer_intel
                    ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(buyer_intel.fetch_market_macro_pulse(ctx.db, force_refresh=ref))
                    return

                if path == "/api/hub/summary":
                    from . import hub
                    ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(hub.build_hub_summary(ctx, force_refresh=ref))
                    return

                if path == "/api/themes/radar":
                    from . import theme_radar
                    sort_q = qs.get("sort", ["1d"])[0]
                    ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(theme_radar.build_theme_radar(ctx.db, sort_by=sort_q, refresh=ref))
                    return

                if path == "/api/themes/detail":
                    from . import theme_radar
                    name_q = qs.get("name", [""])[0]
                    ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    self._send_json(theme_radar.build_theme_detail(ctx.db, name_q, refresh=ref))
                    return

                if path == "/api/themes/kline":
                    from . import theme_radar
                    code_q = qs.get("code", [""])[0]
                    self._send_json(theme_radar.fetch_theme_stock_kline(ctx.db, code_q))
                    return

                if path == "/api/chat/sessions":
                    from . import ai_chat
                    self._send_json(ai_chat.list_sessions(ctx.db))
                    return

                if path == "/api/llm/config":
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db)})
                    return

                m_mem = re.fullmatch(r"/api/memory/([0-9a-zA-Z]{6})", path)
                if m_mem:
                    code = normalize_code(m_mem.group(1))
                    items = ctx.db.list_stock_memory(code, limit=10)
                    if not items:
                        self._send_json({"ok": True, "code": code, "items": []})
                        return
                    cur_p = 0.0
                    raw_price = qs.get("price", [""])[0]
                    if raw_price:
                        try:
                            p_val = float(raw_price)
                            if math.isfinite(p_val) and p_val > 0:
                                cur_p = p_val
                        except ValueError:
                            pass
                    if cur_p <= 0:
                        try:
                            cached_k = ctx.db.get_kline_cache(f"{code}:1d:240")
                            bars_c = (cached_k[0].get("bars") if cached_k and isinstance(cached_k[0], dict) else None) or []
                            if bars_c:
                                p_val = float(bars_c[-1].get("close") or 0.0)
                                if math.isfinite(p_val) and p_val > 0:
                                    cur_p = p_val
                        except Exception:
                            pass
                    if cur_p <= 0:
                        try:
                            sid = f"{'1' if code.startswith(('5', '6', '9')) else '0'}.{code}"
                            qm = fetch_batch_quotes([sid], timeout=3)
                            cur_p = float((qm.get(code) or {}).get("price") or 0.0)
                        except Exception:
                            pass
                    for it in items:
                        op = float(it.get("price_at_time") or 0.0)
                        it["current_price"] = cur_p or op
                        it["change_pct"] = round((it["current_price"] - op) / op * 100.0, 2) if (op > 0 and it["current_price"] > 0) else 0.0
                    self._send_json({"ok": True, "code": code, "items": items})
                    return

                m = re.fullmatch(r"/api/analyze/([0-9a-zA-Z]{6})", path)
                if m:
                    code = m.group(1)
                    period = qs.get("period", ["1d"])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    try:
                        data = ctx.analyze_symbol(code, period=period, force_refresh=refresh)
                        data["radar"] = radar.context(ctx.db, code)
                    except (TimeoutError, ConnectionError, OSError, RuntimeError) as err:
                        self._send_json({"ok": False, "error": "当前周期暂时没有通过核验的行情，换一个周期或稍后刷新"}, status=503)
                        return
                    self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/glossary":
                    self._send_json({"ok": True, "items": GLOSSARY})
                    return

                # 静态文件
                if path == "/" or path == "":
                    self._send_file(web_dir / "index.html")
                    return
                rel = path.lstrip("/")
                target = (web_dir / rel).resolve()
                if str(target).startswith(str(web_dir.resolve())):
                    self._send_file(target)
                    return
                self._send_json({"ok": False, "error": "Forbidden"}, status=403)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                traceback.print_exc()
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/hub/brief":
                    from . import hub
                    res = hub.generate_hub_brief(ctx)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/chat/send":
                    from . import ai_chat
                    res = ai_chat.send_message(
                        ctx,
                        session_id=str(body.get("session_id") or ""),
                        message=str(body.get("message") or ""),
                        model_id=str(body.get("model_id") or "").strip() or None,
                        attach_context=str(body.get("attach_context") or "none"),
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/chat/stream":
                    from . import ai_chat
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache, no-transform")
                    self.send_header("Connection", "close")
                    self.send_header("X-Accel-Buffering", "no")
                    self.end_headers()
                    try:
                        for ev in ai_chat.stream_message(
                            ctx,
                            session_id=str(body.get("session_id") or ""),
                            message=str(body.get("message") or ""),
                            model_id=str(body.get("model_id") or "").strip() or None,
                            attach_context=str(body.get("attach_context") or "none"),
                        ):
                            chunk = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return

                if path == "/api/watchlist":
                    code = normalize_code(body.get("code", ""))
                    if len(code) != 6 or not code.isdigit():
                        self._send_json({"ok": False, "error": "请输入有效的 6 位股票/ETF 代码"}, status=400)
                        return
                    name = str(body.get("name") or code).strip()
                    is_etf = bool(body["is_etf"]) if "is_etf" in body else is_etf_code(code)
                    note = str(body.get("note") or "").strip()
                    ctx.db.add_watchlist(code, name, is_etf, note)
                    self._send_json({"ok": True, "message": f"已添加 {name} ({code}) 到自选池"})
                    return

                if path == "/api/watchlist/reset-defaults":
                    items = ctx.db.reset_watchlist_to_defaults()
                    self._send_json({"ok": True, "items": items, "message": "已恢复为 6 只 A 股核心指数权重股"})
                    return

                if path == "/api/datasources/config":
                    ctx.db.save_datasource_config(body)
                    self._send_json({"ok": True, "data": get_masked_datasource_config(ctx.db), "message": "增强数据源与推送配置已保存（仅存本机 SQLite）"})
                    return

                if path == "/api/datasources/test":
                    res = test_datasource(ctx.db, str(body.get("source_id") or ""))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/llm/config":
                    if body.get("reset_prompts"):
                        updates = dict(body)
                        updates["prompts"] = {k: "" for k in DEFAULT_PROMPTS.keys()}
                        ctx.db.save_llm_config(updates)
                    else:
                        ctx.db.save_llm_config(body)
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db), "message": "大模型配置与提示词已保存（本地 SQLite）"})
                    return

                if path == "/api/llm/roles":
                    ctx.db.save_llm_role_routing(body)
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db), "message": "多模型角色分工已保存！"})
                    return

                if path == "/api/llm/models":
                    ctx.db.upsert_llm_model(body)
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db), "message": "模型已保存！"})
                    return

                m_mact = re.fullmatch(r"/api/llm/models/([^/]+)/activate", path)
                if m_mact:
                    ok = ctx.db.set_active_llm_model(urllib.parse.unquote(m_mact.group(1)))
                    self._send_json({"ok": ok, "data": get_masked_llm_config(ctx.db), "message": "已切换默认模型" if ok else "未找到该模型"})
                    return

                if path == "/api/llm/test":
                    res = test_llm_connection(ctx.db, model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                m_diag = re.fullmatch(r"/api/llm/diagnose/([0-9a-zA-Z]{6})", path)
                if m_diag:
                    res = ai_diagnose_stock(ctx, m_diag.group(1), model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                m_deb = re.fullmatch(r"/api/llm/debate/([0-9a-zA-Z]{6})", path)
                if m_deb:
                    res = ai_debate_stock(ctx, m_deb.group(1), model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/llm/analyze-news":
                    res = ai_analyze_news(ctx, str(body.get("title") or ""), str(body.get("summary") or ""), model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/ai/module-analyze":
                    mod = str(body.get("module") or "").strip()
                    ctx_txt = str(body.get("context") or "")
                    mid = body.get("model_id") or None
                    res = ai_analyze_module(ctx, mod, ctx_txt, model_id=mid)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/policy/key-departments":
                    action = str(body.get("action") or "").strip().lower()
                    target_dept = str(body.get("department") or "").strip()
                    if action == "reset":
                        saved = ctx.db.save_policy_key_depts(list(POLICY_DEFAULT_KEY_DEPTS), POLICY_DEFAULT_KEY_DEPTS)
                    elif action == "add" and target_dept:
                        cur_list = ctx.db.get_policy_key_depts(POLICY_DEFAULT_KEY_DEPTS)
                        if target_dept not in cur_list:
                            cur_list.append(target_dept)
                        saved = ctx.db.save_policy_key_depts(cur_list, POLICY_DEFAULT_KEY_DEPTS)
                    elif action == "remove" and target_dept:
                        cur_list = ctx.db.get_policy_key_depts(POLICY_DEFAULT_KEY_DEPTS)
                        nxt = [d for d in cur_list if d != target_dept]
                        saved = ctx.db.save_policy_key_depts(nxt, POLICY_DEFAULT_KEY_DEPTS)
                    else:
                        raw_list = body.get("departments")
                        if not isinstance(raw_list, list):
                            self._send_json({"ok": False, "error": "缺少 departments 或有效 action"}, status=400)
                            return
                        saved = ctx.db.save_policy_key_depts([str(x) for x in raw_list], POLICY_DEFAULT_KEY_DEPTS)
                    clear_policy_cache("__all__")
                    self._send_json(
                        {
                            "ok": True,
                            "key_departments": saved,
                            "default_key_departments": list(POLICY_DEFAULT_KEY_DEPTS),
                        }
                    )
                    return

                if path == "/api/db/backup":
                    from datetime import datetime as _dt
                    ts = _dt.now().strftime("%Y%m%d_%H%M%S_%f")
                    dest = DATA_DIR / "backups" / f"stock_pilot_{ts}.db"
                    ctx.db.backup_to(dest)
                    check = operations.verify_backup(dest)
                    ctx.db.record_review("backup", dest.name, check)
                    size_kb = round(dest.stat().st_size / 1024.0, 1) if dest.exists() else 0.0
                    self._send_json(
                        {
                            "ok": True,
                            "filename": dest.name, "restore_check": check,
                            "size_kb": size_kb,
                            "message": f"已备份并通过隔离恢复核对 · {dest.name}（{size_kb} KB）",
                        }
                    )
                    return

                if path == "/api/db/cleanup-bloat":
                    days = max(1, int(body.get("kline_max_age_days") or 7))
                    res = ctx.db.cleanup_bloat(kline_max_age_days=days)
                    res["message"] = (
                        f"已清理冗余缓存：释放 {res['reclaimed_mb']} MB"
                        f"（{res['size_before_mb']} MB → {res['size_after_mb']} MB），"
                        f"复盘日志 -{res['review_deleted']} / 观测 -{res['observations_deleted']} / 分钟线 -{res['minutes_deleted']} / 旧K线缓存 -{res['kline_deleted']}"
                    )
                    self._send_json(res)
                    return

                if path == "/api/strategies/backtest":
                    from . import strategy_library
                    res = strategy_library.backtest_symbol(
                        ctx.db,
                        str(body.get("code") or ""),
                        str(body.get("strategy_id") or ""),
                        period=str(body.get("period") or "1d"),
                        limit=int(body.get("limit") or 240),
                        params=body.get("params") if isinstance(body.get("params"), dict) else None,
                        composite=body.get("composite") if isinstance(body.get("composite"), dict) else None,
                        execution_timing=str(body.get("execution_timing") or "next_open"),
                        t_plus_1=bool(body.get("t_plus_1", True)),
                        initial_cash=float(body.get("initial_cash") or 100000.0),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategies/compare":
                    from . import strategy_library
                    res = strategy_library.compare_strategies_for_symbol(
                        ctx.db,
                        str(body.get("code") or ""),
                        period=str(body.get("period") or "1d"),
                        limit=int(body.get("limit") or 240),
                        execution_timing=str(body.get("execution_timing") or "next_open"),
                        t_plus_1=bool(body.get("t_plus_1", True)),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategies/scan":
                    from . import strategy_library
                    raw_codes = body.get("custom_codes")
                    if isinstance(raw_codes, str):
                        custom_codes = [x.strip() for x in re.split(r"[\s,;]+", raw_codes) if x.strip()]
                    elif isinstance(raw_codes, list):
                        custom_codes = [str(x).strip() for x in raw_codes if str(x).strip()]
                    else:
                        custom_codes = None
                    res = strategy_library.scan_market_with_strategy(
                        ctx.db,
                        str(body.get("strategy_id") or ""),
                        universe=str(body.get("universe") or "all_ashare"),
                        custom_codes=custom_codes,
                        params=body.get("params") if isinstance(body.get("params"), dict) else None,
                        composite=body.get("composite") if isinstance(body.get("composite"), dict) else None,
                        signal_filter=str(body.get("signal_filter") or "all"),
                        lookback_days=int(body.get("lookback_days") or 5),
                        period=str(body.get("period") or "1d"),
                        scan_limit=int(body.get("scan_limit") or 80),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategies/composites":
                    from . import strategy_library
                    res = strategy_library.save_custom_composite(ctx.db, body)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategies/ai/run":
                    from . import ai_strategies
                    res = ai_strategies.start_ai_strategy_job(
                        ctx.db,
                        prompt_key=str(body.get("prompt_key") or ""),
                        symbol=str(body.get("symbol") or ""),
                        model_mode=str(body.get("model_mode") or "all"),
                        model_id=str(body.get("model_id") or ""),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategies/ai/prompts":
                    from . import ai_strategies
                    res = ai_strategies.save_custom_ai_prompt(
                        ctx.db,
                        body,
                        prompt_key=str(body.get("prompt_key") or ""),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/smart-pick/config":
                    from . import smart_pick
                    res = smart_pick.save_smart_pick_config(ctx.db, body if isinstance(body, dict) else {})
                    timer_obj = getattr(ctx, "smart_pick_timer", None)
                    if timer_obj:
                        res["timer_status"] = timer_obj.get_status()
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/smart-pick/run":
                    from . import smart_pick
                    overrides = body if isinstance(body, dict) and body else None
                    res = smart_pick.start_smart_pick_job(ctx.db, trigger_source="manual", overrides=overrides)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/paper-sim/buy":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    req_open = bool(body["require_market_open"]) if "require_market_open" in body else bool(sp_cfg["capital"].get("sim_trading_hours_only", True))
                    res = paper_sim.execute_buy(
                        ctx.db,
                        str(body.get("code") or ""),
                        int(float(body.get("shares") or 0)),
                        price=float(body.get("price") or 0.0),
                        name=str(body.get("name") or ""),
                        trigger_type=str(body.get("trigger_type") or "MANUAL"),
                        reason=str(body.get("reason") or ""),
                        source_strategy=str(body.get("source_strategy") or ""),
                        run_id=str(body.get("run_id") or ""),
                        exit_rules=sp_cfg.get("sim_exit_rules") or {},
                        require_market_open=req_open,
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/paper-sim/position/risk":
                    from . import paper_sim
                    raw_sl = body.get("stop_loss_pct")
                    raw_tp = body.get("take_profit_pct")
                    raw_ts = body.get("trailing_stop_pct")
                    res = paper_sim.update_position_risk(
                        ctx.db,
                        str(body.get("code") or ""),
                        stop_loss_pct=float(raw_sl) if (raw_sl is not None and raw_sl != "") else None,
                        take_profit_pct=float(raw_tp) if (raw_tp is not None and raw_tp != "") else None,
                        trailing_stop_pct=float(raw_ts) if (raw_ts is not None and raw_ts != "") else None,
                        reset_dynamic=bool(body.get("reset_dynamic", False)),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/paper-sim/sell":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    enforce_t1 = bool(body["enforce_t1"]) if "enforce_t1" in body else bool(sp_cfg["capital"].get("sim_enforce_t1", True))
                    req_open = bool(body["require_market_open"]) if "require_market_open" in body else bool(sp_cfg["capital"].get("sim_trading_hours_only", True))
                    res = paper_sim.execute_sell(
                        ctx.db,
                        str(body.get("code") or ""),
                        int(float(body.get("shares") or 0)),
                        price=float(body.get("price") or 0.0),
                        trigger_type=str(body.get("trigger_type") or "MANUAL"),
                        reason=str(body.get("reason") or ""),
                        run_id=str(body.get("run_id") or ""),
                        enforce_t1=enforce_t1,
                        require_market_open=req_open,
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/paper-sim/watch/tick":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    res = paper_sim.run_realtime_watch_tick(
                        ctx.db, sp_cfg, refresh_quotes=bool(body.get("refresh_quotes", True)),
                    )
                    self._send_json(res)
                    return

                if path == "/api/paper-sim/watch/add":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    res = paper_sim.add_watch_candidate(
                        ctx.db,
                        str(body.get("code") or ""),
                        name=str(body.get("name") or ""),
                        target_shares=int(float(body.get("target_shares") or 100)),
                        target_weight_pct=float(body.get("target_weight_pct") or 0.0),
                        position_tier=str(body.get("position_tier") or "标准主仓"),
                        sizing_reason=str(body.get("sizing_reason") or "手动加入实时监控"),
                        ref_entry=float(body.get("ref_entry") or 0.0),
                        ref_stop=float(body.get("ref_stop") or 0.0),
                        source_strategy=str(body.get("source_strategy") or ""),
                        execution_mode=str(body.get("execution_mode") or ""),
                        slot_type=str(body.get("slot_type") or "manual"),
                        max_open_gap_pct=float(body.get("max_open_gap_pct") or sp_cfg["capital"].get("overnight_max_gap_pct", 5.0)),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/paper-sim/check-exits":
                    from . import paper_sim, smart_pick
                    sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                    res = paper_sim.check_positions_for_auto_sell(
                        ctx.db,
                        sp_cfg.get("sim_exit_rules") or {},
                        enforce_t1=bool(sp_cfg["capital"].get("sim_enforce_t1", True)),
                        refresh_quotes=bool(body.get("refresh_quotes", True)),
                    )
                    self._send_json(res)
                    return

                if path == "/api/paper-sim/reset":
                    from . import paper_sim, smart_pick
                    raw_cash = body.get("initial_cash")
                    if raw_cash is None or raw_cash == "":
                        sp_cfg = smart_pick.get_smart_pick_config(ctx.db)
                        init_cash = float(sp_cfg["capital"].get("sim_capital") or 100000.0)
                    else:
                        init_cash = float(raw_cash)
                    res = paper_sim.reset_account(ctx.db, initial_cash=init_cash)
                    self._send_json(res)
                    return

                if path == "/api/real-trade/account":
                    from . import real_trade
                    raw_dep = body.get("deposited_capital")
                    raw_cash = body.get("cash")
                    res = real_trade.adjust_account(
                        ctx.db,
                        mode=str(body.get("mode") or "set"),
                        amount=float(body.get("amount") or 0.0),
                        deposited_capital=float(raw_dep) if (raw_dep is not None and raw_dep != "") else None,
                        cash=float(raw_cash) if (raw_cash is not None and raw_cash != "") else None,
                        sync_smart_pick_capital=bool(body.get("sync_smart_pick_capital", False)),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/real-trade/buy":
                    from . import real_trade
                    res = real_trade.record_buy(
                        ctx.db,
                        code=str(body.get("code") or ""),
                        shares=int(float(body.get("shares") or 0)),
                        price=float(body.get("price") or 0.0),
                        name=str(body.get("name") or ""),
                        stop_loss=float(body.get("stop_loss") or 0.0),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/real-trade/trade":
                    from . import real_trade
                    res = real_trade.record_trade(
                        ctx.db,
                        holding_id=int(body.get("holding_id") or 0),
                        action=str(body.get("action") or "SELL"),
                        shares=int(float(body.get("shares") or 0)),
                        price=float(body.get("price") or 0.0),
                        reason=str(body.get("reason") or ""),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/real-trade/holding/stop":
                    from . import real_trade
                    res = real_trade.update_stop_loss(
                        ctx.db,
                        holding_id=int(body.get("holding_id") or 0),
                        stop_loss=float(body.get("stop_loss") or 0.0),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                self._send_json({"ok": False, "error": f"未知接口: {path}"}, status=404)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                traceback.print_exc()
                self._send_json({"ok": False, "error": str(exc)}, status=500)

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            m_chat_del = re.fullmatch(r"/api/chat/sessions/([0-9a-zA-Z_-]+)", path)
            if m_chat_del:
                from . import ai_chat
                self._send_json(ai_chat.delete_session(ctx.db, m_chat_del.group(1)))
                return
            m_comp_del = re.fullmatch(r"/api/strategies/composites/([0-9a-zA-Z_-]+)", path)
            if m_comp_del:
                from . import strategy_library
                res = strategy_library.delete_custom_composite(ctx.db, m_comp_del.group(1))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_ai_prompt_del = re.fullmatch(r"/api/strategies/ai/prompts/([0-9a-zA-Z_-]+)", path)
            if m_ai_prompt_del:
                from . import ai_strategies
                res = ai_strategies.delete_custom_ai_prompt(ctx.db, m_ai_prompt_del.group(1))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            if path == "/api/strategies/ai/picks":
                from . import ai_strategies
                self._send_json(ai_strategies.clear_ai_picks(ctx.db))
                return
            m_ai_pick_del = re.fullmatch(r"/api/strategies/ai/picks/(\d+)", path)
            if m_ai_pick_del:
                from . import ai_strategies
                res = ai_strategies.delete_ai_pick(ctx.db, int(m_ai_pick_del.group(1)))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_ai_rec_del = re.fullmatch(r"/api/strategies/ai/records/(\d+)", path)
            if m_ai_rec_del:
                from . import ai_strategies
                res = ai_strategies.delete_ai_record(ctx.db, int(m_ai_rec_del.group(1)))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_sp_del = re.fullmatch(r"/api/smart-pick/runs/([0-9a-zA-Z_-]+)", path)
            if m_sp_del:
                from . import smart_pick
                res = smart_pick.delete_smart_pick_run(ctx.db, m_sp_del.group(1))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_pw_del = re.fullmatch(r"/api/paper-sim/watch/([0-9a-zA-Z]{6})", path)
            if m_pw_del:
                from . import paper_sim
                res = paper_sim.remove_watch_candidate(ctx.db, m_pw_del.group(1))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_rt_del = re.fullmatch(r"/api/real-trade/holding/(\d+)", path)
            if m_rt_del:
                from . import real_trade
                res = real_trade.delete_holding(ctx.db, int(m_rt_del.group(1)))
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            m_llm_del = re.fullmatch(r"/api/llm/models/([^/]+)", path)
            if m_llm_del:
                removed = ctx.db.delete_llm_model(urllib.parse.unquote(m_llm_del.group(1)))
                self._send_json({"ok": removed, "data": get_masked_llm_config(ctx.db), "message": "已删除模型" if removed else "未找到该模型"})
                return
            m_mem_del = re.fullmatch(r"/api/memory/([0-9a-zA-Z]{6})", path)
            if m_mem_del:
                code = normalize_code(m_mem_del.group(1))
                cnt = ctx.db.clear_stock_memory(code)
                self._send_json({"ok": True, "deleted": cnt, "message": f"已清空 {code} 的历史 AI 记忆"})
                return
            m = re.fullmatch(r"/api/watchlist/([0-9a-zA-Z]{6})", path)
            if m:
                code = normalize_code(m.group(1))
                removed = ctx.db.remove_watchlist(code)
                self._send_json({"ok": True, "removed": removed, "message": f"已移除 {code}"})
                return
            self._send_json({"ok": False, "error": f"未知接口: {path}"}, status=404)

    return Handler


class LocalServer(ThreadingHTTPServer):
    # 浏览器并发加载样式和脚本，默认 5 个待连接槽位可能在重载时丢请求。
    request_queue_size = 64
    smart_pick_timer: Any = None

    def server_close(self) -> None:
        timer_obj = getattr(self, "smart_pick_timer", None)
        if timer_obj is not None:
            try:
                timer_obj.stop()
            except Exception:
                pass
            self.smart_pick_timer = None
        super().server_close()


def create_server(host: str = "127.0.0.1", port: int = 8765, db: Database | None = None) -> ThreadingHTTPServer:
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("出于安全考虑，Stock Pilot 仅允许绑定回环地址 127.0.0.1")
    database = db or Database()
    ctx = AppContext(database)
    handler = make_handler(ctx, WEB_DIR)
    server = LocalServer((host, port), handler)
    server.daemon_threads = True
    if port != 0:
        from .auto_timer import SmartPickTimer
        timer_obj = SmartPickTimer(database)
        timer_obj.start()
        ctx.smart_pick_timer = timer_obj
        server.smart_pick_timer = timer_obj
    return server
