# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot HTTP 服务（纯 Python 标准库，仅监听 127.0.0.1 回环地址）。"""

import json
import math
from functools import partial
from types import SimpleNamespace
import uuid
import time
import mimetypes
import re
import traceback
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .autotrade import AutoTradeEngine
from . import condition_desk, radar, research, tape
from .backtest import (
    run_portfolio_backtest_for_ctx,
    run_small_capital_experiments_for_ctx,
    run_walkforward_for_ctx,
    verify_backtest_evidence_for_ctx,
)
from .rules_engine import parse_nl_to_rule_draft, validate_rule_draft
from .broker import AutoPilot, PaperBroker, QMTBridgeBroker
from .calendar_cn import fetch_szse_month_calendar, get_trading_phase, now_cn
from .chanlun import analyze_chanlun
from .config import BROKER_FEE_PRESETS, DATA_DIR, WEB_DIR, calc_fee, is_etf_code, normalize_code
from .intel_eval import evaluate_signal_outcomes, record_signal_audit
from .reconcile import reconcile_paper_account, reconcile_real_account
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
from .decision_tree import build_decision_tree
from .etf_data import calc_etf_basket_overlap, fetch_etf_pcf, fetch_etf_shares_overview
from .hottrend import fetch_social_hot_trends
from .market_snapshot import get_layered_market_screener
from .kol_verifier import (
    evaluate_kol_ledger,
    fetch_weibo_user_posts,
    fetch_x_user_posts,
    run_kol_audit_and_save,
    split_pasted_posts,
)
from .llm import (
    DEFAULT_PROMPTS,
    ai_analyze_news,
    ai_audit_kol,
    ai_debate_stock,
    ai_diagnose_stock,
    ai_dual_model_debate,
    ai_holding_coach,
    ai_pick_recommendations,
    ai_post_close_review,
    ai_summarize_decision_tree,
    ai_analyze_module,
    evaluate_ai_pick_history, model_performance,
    get_masked_llm_config,
    test_llm_connection,
)
from .market import (
    evaluate_quote_freshness,
    fetch_batch_quotes,
    fetch_tencent_batch_quotes,
    fetch_intraday,
    fetch_klines,
    fetch_suspension_list,
    get_data_capability_matrix,
    is_executable_quote,
    is_stale_quote,
    search_symbols,
)
from .monitor import HoldingMonitor
from . import selection_pool
from . import ledger, operations, observation, credentials, recap, rotation, schedules, market_snapshot, auto_watch
from .plans import budget_limit, review_plan
from .profiles import effective_budget, manual_limits, volume_pace
from .news_review import (
    build_post_close_review,
    deep_scan_news_opportunities,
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
from .recommender import (
    _detect_market_regime,
    build_daily_capital_plan,
    build_real_asset_trend_advice,
    evaluate_tracked_recommendations,
    run_historical_backtest,
    screen_recommendations,
)
from .strategy import (
    GLOSSARY,
    evaluate_holding_coach,
    evaluate_intraday,
    evaluate_plan_live_status,
    evaluate_stock,
    generate_operation_plan,
)


class AppContext:
    def __init__(self, db: Database):
        self.db = db
        self.paper_only = True
        self.paper = PaperBroker(db)
        self.qmt = QMTBridgeBroker(db)
        self.autopilot = AutoPilot(db, self.paper)
        self.monitor = HoldingMonitor(self)
        self.monitor.start()
        paper_ctx = SimpleNamespace(db=db, paper=self.paper, paper_only=True,
                                    analyze_symbol=partial(self.analyze_symbol, paper=True))
        self.autotrade = AutoTradeEngine(paper_ctx)
        self.autotrade.start()

    def analyze_symbol(self, code: str, period: str = "1d", force_refresh: bool = False, *, paper=False, research=False) -> dict[str, Any]:
        norm = normalize_code(code)
        acc_session = int(self.db.get_account().get("session_id") or 1) if paper else None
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
        if research:
            pos = None
        elif paper:
            pos = self.db.get_position(norm)
        else:
            pos = next((h for h in self.db.list_holdings() if h["account_type"] == "real" and h["code"] == norm), None)
            if pos:
                pos["locked_qty"] = pos["qty"] - self.db.available_to_sell(pos, str(now_cn().date()))
        risk_cfg = self.db.get_risk_config()
        decision = evaluate_stock(
            bars=bars,
            ind=ind,
            chan=chan,
            position=pos,
            risk_cfg=risk_cfg,
            is_etf=bool(market_data["is_etf"]),
        )
        # 若自选池里存在且名称曾是纯代码，顺便补全中文名
        wl_item = self.db.get_watchlist_item(norm)
        if wl_item and (wl_item["name"] == norm) and market_data["name"] != norm:
            self.db.fill_watch_name(norm, market_data["name"])

        # 更新持仓峰值（严禁使用旧缓存/非当日行情污染峰值，且严禁跨周期/跨持仓代次写回）
        if paper and pos and decision.get("last_price") and is_executable_quote(market_data)[0]:
            lp = float(decision["last_price"])
            if lp > float(pos.get("peak_price") or 0):
                self.db.update_position_peak_if_session(
                    norm, lp, acc_session, expected_position_id=str(pos.get("position_id") or "") or None
                )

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
            "active_plan": None if paper else self.db.get_active_plan_for_code(norm),
            "sim_date": str(self.db.get_account().get("sim_date") or ""),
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
                        "has_position": dec.get("position_metrics") is not None,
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
                        "has_position": self.db.get_position(code) is not None,
                        "source": "error",
                    }
                )
        return out

    def get_broker_state(self) -> dict[str, Any]:
        acc = self.db.get_account()
        positions = self.db.list_positions()
        risk_cfg = self.db.get_risk_config()
        enriched_pos: list[dict[str, Any]] = []
        total_mv = 0.0
        total_unrealized = 0.0

        for pos in positions:
            code = pos["code"]
            last_price = float(pos["avg_cost"])
            try:
                mkt = fetch_klines(self.db, code, period="1d", limit=10, force_refresh=False)
                if mkt["bars"]:
                    last_price = float(mkt["bars"][-1]["close"])
            except Exception:
                pass
            qty = int(pos["qty"])
            locked_qty = int(pos["locked_qty"])
            avail_qty = max(0, qty - locked_qty)
            is_etf = bool(pos["is_etf"])
            avg_cost = float(pos["avg_cost"])
            mv = round(qty * last_price, 2)
            buy_cost = qty * avg_cost + calc_fee(qty * avg_cost, "BUY", is_etf, risk_cfg=risk_cfg)
            est_sell_fee = calc_fee(mv, "SELL", is_etf, risk_cfg=risk_cfg)
            net_pnl = round(mv - est_sell_fee - buy_cost, 2)
            net_pnl_pct = round(net_pnl / buy_cost * 100.0, 2) if buy_cost > 0 else 0.0
            be_price = round((buy_cost + est_sell_fee) / qty, 3 if is_etf else 2) if qty > 0 else avg_cost
            total_mv += mv
            total_unrealized += net_pnl

            enriched_pos.append(
                {
                    **pos,
                    "is_etf": is_etf,
                    "avail_qty": avail_qty,
                    "last_price": round(last_price, 3 if is_etf else 2),
                    "market_value": mv,
                    "est_sell_fee": est_sell_fee,
                    "net_pnl": net_pnl,
                    "net_pnl_pct": net_pnl_pct,
                    "breakeven_price": be_price,
                    "take_profit_ready": net_pnl > 0 and avail_qty > 0,
                    "hit_stop": float(pos["stop_loss"]) > 0 and last_price <= float(pos["stop_loss"]),
                }
            )

        total_equity = round(float(acc["cash"]) + total_mv, 2)
        total_pnl = round(total_equity - float(acc["initial_cash"]), 2)
        total_pnl_pct = round(total_pnl / float(acc["initial_cash"]) * 100.0, 2) if float(acc["initial_cash"]) > 0 else 0.0
        daily_realized = round(self.db.get_daily_realized_pnl(acc["sim_date"]), 2)

        return {
            "account": {
                **acc,
                "market_value": round(total_mv, 2),
                "total_equity": total_equity,
                "total_pnl": total_pnl,
                "total_pnl_pct": total_pnl_pct,
                "unrealized_pnl": round(total_unrealized, 2),
                "daily_realized_pnl": daily_realized,
            },
            "positions": enriched_pos,
            "orders": self.db.list_orders(limit=100),
            "review_stats": self.paper.get_review_stats(),
            "risk_config": risk_cfg,
            "broker_health": self.paper.health_check(),
        }


def plan_regime(db):
    cached = db.get_kline_cache("market_regime")
    if cached and time.time() - cached[1] < 300:
        return cached[0]
    return _detect_market_regime(db) if db.get_kline_cache("510300:1d:120") else {"max_pos_pct": 20, "mode": "defense"}


def review_saved(ctx, plans):
    if not plans:
        return []
    from .config import secid_of
    try:
        quotes = fetch_batch_quotes(list({secid_of(p["code"]) for p in plans}), timeout=6)
    except Exception:
        quotes = {}
    missing = sorted({p["code"] for p in plans if evaluate_quote_freshness(quotes.get(p["code"]))["state"]
                      not in ("live", "closed")})
    if missing:
        try:
            fallback = fetch_tencent_batch_quotes(missing, timeout=5)
            for code in missing:
                item = fallback.get(code, {})
                if (item.get("code") == code and evaluate_quote_freshness(item)["state"] in ("live", "closed")):
                    quotes[code] = item
        except Exception:
            pass
    regime = plan_regime(ctx.db) if quotes else None
    return [review_plan(ctx, p["code"], regime, saved=p, quote=quotes.get(p["code"])) for p in plans]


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
                if path.startswith("/api/studio") or path in ("/api/jobs/history","/api/advice/today"):
                    try:
                        result=research.get(ctx,path,{k:v[0] for k,v in qs.items()})
                    except (TypeError, KeyError, IndexError, OverflowError):
                        raise ValueError("请检查查询参数或采集记录") from None
                    self._send_json(dict(ok=True,data=result))
                    return
                if path == "/api/health":
                    self._send_json({"ok": True, "app": "stock-pilot", "version": operations.VERSION})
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

                if path == "/api/selection":
                    view_data = selection_pool.view(ctx.db)
                    view_data["cash"] = float(ctx.db.get_real_account().get("cash") or 0.0)
                    view_data["budget"] = float(ctx.db.get_risk_config().get("budget") or 0.0)
                    self._send_json(dict(ok=True, **view_data))
                    return
                if path == "/api/selection/analysis-records":
                    from . import prompt_runner
                    self._send_json(
                        prompt_runner.list_analysis_records(
                            ctx.db,
                            prompt_key=qs.get("prompt_key", [""])[0],
                            category=qs.get("category", [""])[0],
                            query=qs.get("q", [""])[0],
                            limit=int(qs.get("limit", ["100"])[0] or 100),
                        )
                    )
                    return
                if path == "/api/strategy-lab/presets":
                    from . import strategy_lab
                    self._send_json(dict(
                        ok=True,
                        presets=strategy_lab.PRESET_STRATEGIES,
                        budget_cap=auto_watch._compute_budget_cap(ctx.db, ctx.db.get_risk_config()),
                        universe_stats=strategy_lab.get_universe_stats(ctx.db),
                        runs=strategy_lab.list_funnel_runs(ctx.db),
                    ))
                    return
                if path == "/api/strategy-lab/runs":
                    from . import strategy_lab
                    self._send_json(dict(ok=True, rows=strategy_lab.list_funnel_runs(ctx.db)))
                    return
                if path == "/api/pipeline/latest":
                    from . import pipeline, selection_library
                    self._send_json(dict(ok=True, job=pipeline.get_latest(ctx.db), market_slot=selection_library.current_market_slot()))
                    return
                if path == "/api/pipeline/history":
                    from . import pipeline, selection_library
                    self._send_json(dict(ok=True, rows=pipeline.list_history(ctx.db), market_slot=selection_library.current_market_slot()))
                    return
                if path == "/api/pipeline/schedule":
                    from . import pipeline
                    self._send_json(dict(ok=True, schedule=pipeline.get_schedule_config(ctx.db)))
                    return
                if re.fullmatch(r"/api/pipeline/status/[0-9a-fA-F]+", path):
                    from . import pipeline
                    pid = path.rsplit("/", 1)[-1]
                    job = pipeline.get_status(ctx.db, pid)
                    if not job:
                        self._send_json(dict(ok=False, error="未找到该流水线任务"), status=404)
                    else:
                        self._send_json(dict(ok=True, job=job))
                    return
                if path == "/api/selection/dispatch":
                    from . import pool_dispatch
                    self._send_json(dict(ok=True, last=pool_dispatch.get_last_dispatch(ctx.db)))
                    return
                if path in ("/api/selection/studio-batch",) or re.fullmatch(r"/api/selection/studio-batch/[0-9a-fA-F]+", path):
                    from . import prompt_runner
                    if path == "/api/selection/studio-batch":
                        self._send_json(prompt_runner.list_batches(ctx.db))
                    else:
                        bid = path.rsplit("/", 1)[-1]
                        batch = prompt_runner.get_batch(ctx.db, bid)
                        if not batch:
                            self._send_json(dict(ok=False, error="未找到该批量任务"), status=404)
                        else:
                            self._send_json(dict(ok=True, batch=batch))
                    return
                if path in ("/api/selection/studio-jobs",) or re.fullmatch(r"/api/selection/studio-jobs/[0-9a-fA-F]+", path):
                    from . import prompt_runner
                    if path == "/api/selection/studio-jobs":
                        self._send_json(dict(ok=True, **prompt_runner.list_jobs(ctx.db)))
                    else:
                        jid = path.rsplit("/", 1)[-1]
                        job = prompt_runner.get_job(ctx.db, jid)
                        if not job:
                            self._send_json(dict(ok=False, error="未找到该任务"), status=404)
                        else:
                            self._send_json(dict(ok=True, job=job))
                    return
                if path in ("/api/selection/prompt-texts", "/api/selection/prompt-preview", "/api/selection/prompt-jobs", "/api/selection/prompt-picks"):
                    from . import selection_manual, selection_library
                    if path.endswith("/prompt-texts"):
                        result = dict(
                            original_prompts=selection_manual.originals(),
                            custom_prompts=selection_manual.custom_prompts(ctx.db),
                            dedup_summary=selection_library.dedup_summary(),
                            market_slot=selection_library.current_market_slot(),
                        )
                    elif path.endswith("/prompt-jobs"):
                        result = selection_manual.jobs(ctx.db)
                    elif path.endswith("/prompt-picks"):
                        try:
                            lim = int(qs.get("limit", ["200"])[0])
                        except ValueError:
                            lim = 200
                        result = selection_manual.list_picks(
                            ctx.db,
                            prompt_key=qs.get("prompt_key", [""])[0],
                            category=qs.get("category", [""])[0],
                            code=qs.get("code", [""])[0],
                            limit=lim,
                        )
                    else:
                        if len(qs) != 1 or len(next(iter(qs.values()))) != 1 or not set(qs) <= {"key","id"}:
                            raise ValueError("请指定一个提示词或历史任务")
                        result = dict(preview=selection_manual.preview(ctx.db, **{k:v[0] for k,v in qs.items()}))
                    self._send_json(dict(ok=True, **result))
                    return
                if path == "/api/schedules":
                    self._send_json(dict(ok=True, **schedules.status(ctx.db)))
                    return

                if path == "/api/tasks/logs":
                    key_q = qs.get("key", [""])[0]
                    try:
                        self._send_json(schedules.task_logs(ctx.db, key_q))
                    except ValueError as exc:
                        self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return

                if path == "/api/settings/summary":
                    self._send_json(dict(ok=True, data=dict(account=ctx.db.get_account(), risk_config=ctx.db.get_risk_config())))
                    return

                if path == "/api/credentials":
                    self._send_json(dict(ok=True, items=credentials.statuses(ctx.db)))
                    return

                if path in ("/api/paper/comparison","/api/strategies/compare"):
                    data = rotation.compare(ctx.db, int(qs.get("days", [60])[0]))
                    self._send_json(dict(ok=True, data=data))
                    return

                if path == "/api/review/recap":
                    self._send_json(dict(ok=True, report=recap.refresh(ctx.db), history=recap.history(ctx.db)))
                    return

                if path == "/api/desk":
                    cfg = ctx.db.get_risk_config()
                    holdings = [h for h in ctx.db.list_holdings(status="open") if h["account_type"] == "real"]
                    self._send_json({"ok": True, "calendar": get_trading_phase(), "watch": ctx.db.list_watchlist(), "watch_auto": auto_watch.summary(ctx.db),
                                     "account": ctx.db.get_real_account(), "holdings": holdings,
                                     "alerts": ctx.db.list_alert_events(limit=4),
                                     "risk_config": {k: cfg.get(k) for k in ("usable_budget", "emergency_stop", "max_single_pos_pct", "real_position_limits")}})
                    return

                if path == "/api/desk/quotes":
                    if qs.get("scheduled") == ["1"]:
                        cached = ctx.db.get_kline_cache("scheduled:watch")
                        self._send_json(dict(ok=True, quotes=cached[0] if cached else {}, updated=cached[1] if cached else 0, watch_auto=auto_watch.summary(ctx.db)))
                        return
                    codes = [w["code"] for w in ctx.db.list_watchlist()]
                    codes.extend(h["code"] for h in ctx.db.list_holdings(status="open"))
                    try:
                        quotes = fetch_tencent_batch_quotes(codes, timeout=5)
                    except (OSError, ValueError, RuntimeError):
                        quotes = {}
                    for q in quotes.values():
                        q["freshness"] = evaluate_quote_freshness(q)
                    self._send_json({"ok": True, "quotes": quotes})
                    return

                if path == "/api/system/capabilities":
                    self._send_json({"ok": True, "items": get_data_capability_matrix(ctx.db),
                                     "snapshots": operations.snapshot_status(ctx.db),
                                     "runtime": ctx.db.read_state("runtime:" + now_cn().date().isoformat()),
                                     "observation": observation.coverage(ctx.db, now_cn()),
                                     "switches": ctx.db.reviews("source", 10)})
                    return

                if path == "/api/alerts/events":
                    ev_type = qs.get("event_type", [None])[0]
                    src_kind = qs.get("source_kind", [None])[0]
                    code_f = qs.get("code", [None])[0]
                    lim = int(qs.get("limit", ["80"])[0] or 80)
                    self._send_json(
                        {
                            "ok": True,
                            "items": ctx.db.list_alert_events(
                                event_type=ev_type,
                                source_kind=src_kind,
                                code=code_f, rule_name=qs.get("strategy", [""])[0], day=qs.get("day", [""])[0],
                                delivery=qs.get("delivery", [""])[0], before=qs.get("before", [None])[0],
                                limit=lim,
                            ),
                        }
                    )
                    return

                if path == "/api/rules":
                    self._send_json({"ok": True, "items": ctx.db.list_custom_rules()})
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
                if path == "/api/market/snapshot":
                    scope = str(qs.get("scope", ["ashare"])[0])
                    b_raw = qs.get("budget", [None])[0]
                    max_budget = effective_budget(ctx.db.get_risk_config(), b_raw)
                    force = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                    lim = max(1, min(100, int(qs.get("limit", [30])[0])))
                    self._send_json(
                        get_layered_market_screener(
                            ctx,
                            scope=scope,
                            max_budget=max_budget,
                            force_refresh=force,
                            limit=lim,
                        )
                    )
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

                if path == "/api/reconcile":
                    self._send_json(
                        {
                            "ok": True,
                            "paper": reconcile_paper_account(ctx.db),
                            "real": reconcile_real_account(ctx.db),
                        }
                    )
                    return

                if path == "/api/autotrade/runs":
                    self._send_json({"ok": True, "items": ctx.db.list_autotrade_runs(limit=30)})
                    return

                if path == "/api/intel/eval":
                    self._send_json({"ok": True, "data": evaluate_signal_outcomes(ctx, limit=200)})
                    return

                if path == "/api/monitor/status":
                    self._send_json({"ok": True, "data": ctx.monitor.get_status()})
                    return

                if path == "/api/autotrade/status":
                    self._send_json({"ok": True, "data": ctx.autotrade.get_status()})
                    return

                if path == "/api/news/deep-scan":
                    b_raw = qs.get("budget", [None])[0]
                    max_budget = effective_budget(ctx.db.get_risk_config(), b_raw)
                    data = deep_scan_news_opportunities(ctx, max_budget=max_budget)
                    self._send_json({"ok": True, "data": data})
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
                    intra = fetch_intraday(ctx.db, code, force_refresh=refresh)
                    daily_dec = None
                    pos_metrics = None
                    try:
                        ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
                        daily_dec = ana["decision"]
                        pos_metrics = daily_dec.get("position_metrics")
                    except Exception:
                        pass
                    if (not daily_dec or intra.get("is_stale") or not radar.current_series(intra, now_cn())
                            or not schedules.market_open(now_cn()) or ana.get("quote_freshness", {}).get("state") != "live"):
                        intra_eval = dict(markers=[], summary=dict(action="WAIT", badge="仅研究",
                            headline="休市或缺少有效的当日行情", detail="仅查看分时走势，暂停生成买卖提示。"))
                    else:
                        intra_eval = evaluate_intraday(intra, daily_dec, pos_metrics)
                    self._send_json({"ok": True, "data": {**intra, **intra_eval, "daily_action": (daily_dec or {}).get("action", "WAIT"), "daily_badge": (daily_dec or {}).get("badge", "")}})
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

                if path == "/api/review/daily":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    data = build_post_close_review(ctx, force_refresh=refresh)
                    # v2.1：附带分开统计的复盘漏斗指标（信号 / 送达提醒 / 人工计划 / 实际记账 / 报价缺失率）
                    try:
                        ev_all = ctx.db.list_alert_events(limit=200)
                        sig_n = sum(1 for e in ev_all if e.get("event_type") in ("BUY_SIGNAL", "SELL_SIGNAL", "RE_TRIGGER"))
                        deliv_n = sum(1 for e in ev_all if e.get("delivered"))
                        err_n = sum(1 for e in ev_all if e.get("event_type") == "DATA_ERROR")
                        plans_n = len(ctx.db.list_operation_plans(limit=100))
                        logs_n = len(ctx.db.list_holding_logs(limit=200))
                        data["review_funnel"] = {
                            "signal_count": sig_n,
                            "alerts_delivered": deliv_n,
                            "manual_plans_count": plans_n,
                            "actual_logged_trades": logs_n,
                            "data_error_events": err_n,
                            "quote_missing_rate_pct": round((err_n / len(ev_all) * 100.0) if ev_all else 0.0, 1),
                        }
                    except Exception:
                        pass
                    self._send_json({"ok": True, "data": data})
                    return

                if path in ("/api/recommend/screen", "/api/capital-plan"):
                    style = qs.get("style", ["etf_rotation"])[0]
                    asset_type = qs.get("asset_type", ["all"])[0]
                    b_raw = qs.get("budget", [None])[0]
                    limit = budget_limit(ctx.db.get_risk_config()["usable_budget"])
                    max_budget = min(limit, budget_limit(b_raw)) if b_raw is not None else limit
                    data = screen_recommendations(ctx, style=style, asset_type=asset_type, limit=12, max_budget=max_budget, profile=qs.get("profile", [""])[0])
                    if path == "/api/capital-plan":
                        self._send_json({"ok": True, "capital_plan": data["capital_plan"],
                                         "market_regime": data["market_regime"],
                                         **condition_desk.build(ctx, data)})
                    else:
                        self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/recommend/backtest":
                    style = qs.get("style", ["etf_rotation"])[0]
                    asset_type = qs.get("asset_type", ["all"])[0]
                    data = run_historical_backtest(ctx, style=style, asset_type=asset_type)
                    self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/recommend/tracked":
                    data = evaluate_tracked_recommendations(ctx)
                    self._send_json({"ok": True, "data": data})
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

                if path == "/api/review/journal":
                    self._send_json({"ok": True, **ledger.journal(ctx.db)})
                    return

                if path == "/api/plans":
                    status_f = qs.get("status", [None])[0]
                    plans = ctx.db.list_operation_plans(status=status_f or None, limit=50)
                    self._send_json({"ok": True, "items": review_saved(ctx, plans)})
                    return

                if path == "/api/broker-tickets":
                    from . import broker_export
                    broker_q = qs.get("broker", [""])[0]
                    self._send_json(broker_export.build_broker_tickets(ctx, broker=broker_q))
                    return

                if path == "/api/broker-tickets/bridge-status":
                    from . import broker_export
                    self._send_json(broker_export.check_qmt_bridge_status(ctx.db))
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

                if path == "/api/holdings/portfolio-health":
                    from . import buyer_intel
                    book_q = qs.get("book", ["real"])[0]
                    self._send_json(buyer_intel.build_portfolio_health(ctx, book=book_q))
                    return

                if path == "/api/holdings/portfolio-rebalance":
                    from . import buyer_intel
                    book_q = qs.get("book", ["real"])[0]
                    self._send_json(buyer_intel.build_portfolio_rebalance(ctx, book=book_q))
                    return

                if path.startswith("/api/broker-export/"):
                    from . import broker_export
                    day_tag = today_str().replace("-", "")
                    broker_q = qs.get("broker", [""])[0]
                    if path == "/api/broker-export/win-helper":
                        host = self.headers.get("Host") or "127.0.0.1:8765"
                        script = broker_export.build_windows_helper_script(f"http://{host}")
                        self._send_download(script.encode("utf-8"), "stock_pilot_win_helper.py", "text/x-python; charset=utf-8")
                        return
                    if path == "/api/broker-export/qmt-bridge":
                        raw = broker_export.get_qmt_bridge_source()
                        self._send_download(raw, "qmt_bridge_server.py", "text/x-python; charset=utf-8")
                        return
                    tickets_data = broker_export.build_broker_tickets(ctx, broker=broker_q)
                    if path == "/api/broker-export/tdx-ebk":
                        self._send_download(broker_export.export_tdx_ebk(tickets_data), f"stock_pilot_{day_tag}.ebk", "application/octet-stream")
                        return
                    if path == "/api/broker-export/ths-txt":
                        self._send_download(broker_export.export_ths_txt(tickets_data), f"stock_pilot_ths_{day_tag}.txt", "text/plain; charset=gbk")
                        return
                    if path == "/api/broker-export/basket-csv":
                        self._send_download(broker_export.export_basket_csv(tickets_data), f"stock_pilot_basket_{day_tag}.csv", "text/csv; charset=gbk")
                        return
                    if path == "/api/broker-export/qmt-json":
                        self._send_download(broker_export.export_qmt_json(tickets_data), f"stock_pilot_orders_{day_tag}.json", "application/json; charset=utf-8")
                        return
                    self._send_json({"ok": False, "error": "未知导出格式"}, status=404)
                    return

                if path == "/api/llm/config":
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db)})
                    return

                if path == "/api/llm/picks/history":
                    items = evaluate_ai_pick_history(ctx, limit=30)
                    self._send_json({"ok": True, "items": items, "models": model_performance(items)})
                    return

                if path == "/api/decision-tree":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    self._send_json({"ok": True, "data": build_decision_tree(ctx, force_refresh=refresh)})
                    return

                if path == "/api/hottrend":
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    self._send_json({"ok": True, "data": fetch_social_hot_trends(ctx.db, force_refresh=refresh)})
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

                if path == "/api/kol/list":
                    ds_masked = get_masked_datasource_config(ctx.db)
                    self._send_json(
                        {
                            "ok": True,
                            "kols": ctx.db.list_kols(limit=50),
                            "ledger": evaluate_kol_ledger(ctx, limit=60),
                            "x_status": {
                                "connected": ds_masked.get("x_connected", False),
                                "mode": ds_masked.get("x_connect_mode", "未连接"),
                            },
                            "weibo_connected": bool(ds_masked.get("has_weibo_cookie")),
                        }
                    )
                    return

                if path == "/api/holdings":
                    risk_cfg = ctx.db.get_risk_config()
                    real_acc = ctx.db.get_real_account()
                    paper_acc = ctx.db.get_account()
                    real_cash = max(0.0, float(real_acc.get("cash") or 0.0))
                    paper_cash = max(0.0, float(paper_acc.get("cash") or 0.0))
                    real_rows = ctx.db.list_holdings(status="open")
                    paper_rows = ctx.db.list_positions()
                    merged: list[dict[str, Any]] = []
                    real_holdings_mv = 0.0
                    real_quote_failed = 0
                    for h in real_rows:
                        h_qf: dict[str, Any]
                        try:
                            ana = ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                            h_qf = ana.get("quote_freshness") if isinstance(ana.get("quote_freshness"), dict) else evaluate_quote_freshness(ana)
                            if is_stale_quote(ana) or h_qf.get("state") not in ("live", "closed"):
                                raise RuntimeError("行情为旧缓存/过期数据")
                            # H03：严格使用实盘真实可用现金（绝不用配置预算 max 覆盖 0 现金）
                            coach = evaluate_holding_coach(h, ana, usable_budget=real_cash, risk_cfg=risk_cfg, budget_known=True)
                            if coach["last_price"] > float(h.get("peak_price") or 0):
                                ctx.db.update_holding_stop_loss(h["id"], float(h.get("stop_loss") or 0), peak_price=coach["last_price"])
                        except Exception:
                            if h.get("account_type", "real") == "real":
                                real_quote_failed += 1
                            h_qf = evaluate_quote_freshness(None)
                            coach = {
                                "coach_action": "UNKNOWN",
                                "coach_badge": "⚠️ 行情暂不可用（估值未知）",
                                "coach_pill": "pill-wait",
                                "coach_headline": "暂时拉不到有效最新价，请勿按成本价误判盈亏",
                                "coach_detail": "",
                                "last_price": None,
                                "net_pnl": None,
                                "net_pnl_pct": None,
                                "breakeven_price": h["avg_cost"],
                                "stop_loss": h["stop_loss"],
                                "add_ref_price": None,
                                "trim_ref_price": None,
                                "suggest_raise_be": False,
                                "suggested_add_qty": 0,
                            }
                        if h.get("account_type", "real") == "real" and coach.get("last_price") is not None:
                            real_holdings_mv += float(h.get("qty") or 0) * float(coach["last_price"])
                        from .market import now_cn as quote_now
                        h["available_qty"] = ctx.db.available_to_sell(h, quote_now().date().isoformat())
                        merged.append({**h, "source_kind": "user", "quote_freshness": h_qf, "coach": coach})
                    for p in paper_rows:
                        ph = {
                            "id": None,
                            "paper_code": p["code"],
                            "code": p["code"],
                            "name": p["name"],
                            "is_etf": bool(p["is_etf"]),
                            "account_type": "paper",
                            "qty": int(p["qty"]),
                            "avail_qty": max(0, int(p["qty"]) - int(p["locked_qty"])),
                            "available_qty": max(0, int(p["qty"]) - int(p["locked_qty"])),
                            "avg_cost": float(p["avg_cost"]),
                            "stop_loss": float(p["stop_loss"]),
                            "peak_price": float(p["peak_price"]),
                            "bought_date": p["bought_date"],
                            "note": p.get("plan_note", ""),
                            "source_kind": "paper",
                        }
                        try:
                            ana = ctx.autotrade.ctx.analyze_symbol(p["code"], period="1d", force_refresh=False)
                            p_qf = ana.get("quote_freshness") if isinstance(ana.get("quote_freshness"), dict) else evaluate_quote_freshness(ana)
                            coach = evaluate_holding_coach(ph, ana, usable_budget=paper_cash, risk_cfg=risk_cfg, budget_known=True)
                        except Exception:
                            p_qf = evaluate_quote_freshness(None)
                            coach = {
                                "coach_action": "UNKNOWN",
                                "coach_badge": "⚠️ 行情暂不可用（估值未知）",
                                "coach_pill": "pill-wait",
                                "coach_headline": "暂时拉不到有效最新价",
                                "coach_detail": "",
                                "last_price": None,
                                "net_pnl": None,
                                "net_pnl_pct": None,
                                "breakeven_price": ph["avg_cost"],
                                "stop_loss": ph["stop_loss"],
                                "add_ref_price": None,
                                "trim_ref_price": None,
                                "suggest_raise_be": False,
                                "suggested_add_qty": 0,
                            }
                        merged.append({**ph, "quote_freshness": p_qf, "coach": coach})

                    # H02：仅当全部实盘持仓均有有效行情时才更新当日资产快照，绝不用成本价覆盖真实净值
                    if real_quote_failed == 0:
                        snap = ctx.db.upsert_real_equity_snapshot(
                            today_str(),
                            float(real_acc["deposited_capital"]),
                            float(real_acc["cash"]),
                            round(real_holdings_mv, 2),
                        )
                        snap["valuation_incomplete"] = False
                        snap["failed_holdings"] = 0
                    else:
                        prev_snaps = ctx.db.list_real_equity_snapshots(limit=1)
                        if prev_snaps:
                            snap = {**prev_snaps[0], "valuation_incomplete": True, "failed_holdings": real_quote_failed}
                        else:
                            dep_v = float(real_acc["deposited_capital"])
                            snap = {
                                "snap_date": today_str(),
                                "deposited_capital": dep_v,
                                "cash": float(real_acc["cash"]),
                                "holdings_mv": None,
                                "total_assets": None,
                                "total_pnl": None,
                                "total_pnl_pct": None,
                                "position_ratio": None,
                                "valuation_incomplete": True,
                                "failed_holdings": real_quote_failed,
                            }
                    equity_curve = ctx.db.list_real_equity_snapshots(limit=90)
                    try:
                        regime = _detect_market_regime(ctx.db)
                    except Exception:
                        regime = {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
                    if snap.get("total_assets") is not None:
                        trend_advice = build_real_asset_trend_advice(
                            total_assets=snap["total_assets"],
                            deposited_capital=snap["deposited_capital"],
                            total_pnl_pct=snap["total_pnl_pct"],
                            position_ratio=snap["position_ratio"],
                            real_cash=snap["cash"],
                            regime=regime,
                        )
                    else:
                        trend_advice = "⚠️ 部分持仓行情暂不可用，资产净值未知，请先核对行情后再调整仓位。"
                    real_summary = {
                        **snap,
                        "market_regime": regime,
                        "asset_trend_advice": trend_advice,
                    }
                    logs = ctx.db.list_holding_logs(limit=40)
                    self._send_json(
                        {
                            "ok": True,
                            "items": merged,
                            "logs": logs,
                            "usable_budget": real_cash,
                            "real_account": real_acc,
                            "real_summary": real_summary,
                            "equity_curve": equity_curve,
                        }
                    )
                    return

                if path == "/api/holdings/logs":
                    hid_raw = qs.get("holding_id", [None])[0]
                    logs = ctx.db.list_holding_logs(holding_id=int(hid_raw) if hid_raw else None, limit=80)
                    self._send_json({"ok": True, "items": logs})
                    return

                m = re.fullmatch(r"/api/analyze/([0-9a-zA-Z]{6})", path)
                if m:
                    code = m.group(1)
                    period = qs.get("period", ["1d"])[0]
                    refresh = (qs.get("refresh", ["0"])[0]) in ("1", "true", "yes")
                    try:
                        data = ctx.analyze_symbol(code, period=period, force_refresh=refresh)
                        data["radar"] = radar.context(ctx.db, code)
                        if period=="1d":
                            from .strategy import _compute_position_metrics
                            data["paper_position"] = _compute_position_metrics(ctx.db.get_position(code),
                                data["decision"]["last_price"],data["risk_config"])
                    except (TimeoutError, ConnectionError, OSError, RuntimeError) as err:
                        self._send_json({"ok": False, "error": "当前周期暂时没有通过核验的行情，换一个周期或稍后刷新"}, status=503)
                        return
                    if data.get("active_plan"):
                        data["active_plan"] = review_saved(ctx, [data["active_plan"]])[0]
                    self._send_json({"ok": True, "data": data})
                    return

                if path == "/api/glossary":
                    self._send_json({"ok": True, "items": GLOSSARY})
                    return

                if path == "/api/broker/state":
                    self._send_json({"ok": True, "data": ctx.get_broker_state()})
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
                if path == "/api/pipeline/run":
                    from . import pipeline
                    job = pipeline.start_pipeline(ctx, body if isinstance(body, dict) else {})
                    self._send_json(dict(ok=True, job=job))
                    return
                if path == "/api/pipeline/schedule":
                    from . import pipeline
                    sched = pipeline.save_schedule_config(ctx.db, body if isinstance(body, dict) else {})
                    self._send_json(dict(ok=True, schedule=sched))
                    return
                if re.fullmatch(r"/api/pipeline/cancel/[0-9a-fA-F]+", path):
                    from . import pipeline
                    pid = path.rsplit("/", 1)[-1]
                    ok = pipeline.cancel_pipeline(ctx.db, pid)
                    self._send_json(dict(ok=ok))
                    return
                if path == "/api/selection/pruned/restore":
                    n = selection_pool.clear_pruned(ctx.db)
                    self._send_json(dict(ok=True, restored=n, message=f"已恢复 {n} 只已丢弃标的"))
                    return
                if path == "/api/selection/studio-batch-run":
                    from . import prompt_runner
                    batch = prompt_runner.start_batch(ctx, body if isinstance(body, dict) else {})
                    self._send_json(dict(ok=True, batch=batch))
                    return
                if path == "/api/selection/dispatch":
                    from . import pool_dispatch
                    b = body if isinstance(body, dict) else {}
                    res = pool_dispatch.review_and_dispatch(
                        ctx,
                        max_count=int(b.get("max_count") or 3),
                        codes=b.get("codes") if isinstance(b.get("codes"), list) else None,
                        add_paper=bool(b.get("add_paper", True)),
                        add_real_plan=bool(b.get("add_real_plan", True)),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return
                if path == "/api/selection/studio-run":
                    from . import prompt_runner
                    if self.headers.get_content_type() != "application/json":
                        raise ValueError("需要 JSON 对象")
                    self._send_json(dict(ok=True, job=prompt_runner.start(ctx, body)))
                    return
                if path == "/api/selection/prompt-run":
                    from . import selection_manual
                    if self.headers.get_content_type() != "application/json":
                        raise ValueError("需要 JSON 对象")
                    self._send_json(dict(ok=True, job=selection_manual.start(ctx.db,body)))
                    return
                if path == "/api/selection/custom-prompts":
                    from . import selection_manual
                    if self.headers.get_content_type() != "application/json":
                        raise ValueError("需要 JSON 对象")
                    item = selection_manual.save_custom(ctx.db, body)
                    self._send_json(dict(ok=True, item=item, message="已添加自定义提示词"))
                    return
                m_cp_upd = re.fullmatch(r"/api/selection/custom-prompts/(custom_[0-9a-zA-Z_]+)", path)
                if m_cp_upd:
                    from . import selection_manual
                    if self.headers.get_content_type() != "application/json":
                        raise ValueError("需要 JSON 对象")
                    item = selection_manual.save_custom(ctx.db, body, prompt_key=m_cp_upd.group(1))
                    self._send_json(dict(ok=True, item=item, message="已保存提示词修改"))
                    return
                if path in ("/api/selection/run","/api/selection/settings"):
                    if not isinstance(body,dict) or self.headers.get_content_type()!="application/json":
                        raise ValueError("需要 JSON 对象")
                    if path.endswith("/run"):
                        selection_pool.start(ctx)
                    else:
                        selection_pool.configure(ctx.db,body)
                    self._send_json(dict(ok=True,**selection_pool.view(ctx.db)))
                    return
                if path.startswith("/api/studio/") or path in ("/api/receipts/import","/api/plans/preview"):
                    if not isinstance(body,dict) or self.headers.get_content_type()!="application/json":
                        raise ValueError("需要 JSON 对象")
                    try:
                        result=research.post(ctx,path,body)
                    except (TypeError, KeyError, AttributeError, IndexError, OverflowError):
                        raise ValueError("字段或数据类型不符，请核对") from None
                    self._send_json(dict(ok=True,data=result))
                    return

                if path == "/api/schedules":
                    schedules.save(ctx.db, body)
                    self._send_json(dict(ok=True, **schedules.status(ctx.db)))
                    return

                if path == "/api/tasks/run":
                    key_b = str(body.get("key") or "").strip()
                    try:
                        self._send_json(schedules.trigger_task(ctx, key_b))
                    except ValueError as exc:
                        self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return

                if path == "/api/conditions/check":
                    if not all(isinstance(body.get(k), str) and body[k] for k in ("style", "asset_type", "profile", "key")):
                        raise ValueError("缺少有效的条件单核验参数")
                    budget = effective_budget(ctx.db.get_risk_config(), body.get("budget"))
                    screen = screen_recommendations(ctx, style=body["style"], asset_type=body["asset_type"],
                                                    limit=12, max_budget=budget, profile=body["profile"])
                    desk = condition_desk.build(ctx, screen)
                    record = condition_desk.verify(ctx, screen, desk, body["key"])
                    self._send_json(dict(ok=True, record=record))
                    return

                if path == "/api/holdings/portfolio-rebalance/apply":
                    from . import buyer_intel
                    res = buyer_intel.apply_paper_rebalance(ctx)
                    self._send_json(res, status=200 if res.get("ok") else 403)
                    return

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

                if path == "/api/broker-tickets/dispatch-qmt":
                    from . import broker_export
                    res = broker_export.dispatch_ticket_to_qmt(ctx, body)
                    code_st = int(res.pop("http_status", 200))
                    self._send_json(res, status=code_st)
                    return

                if path == "/api/plans/copy":
                    row = ctx.db.get_operation_plan_by_id(int(body["plan_id"]))
                    if not row:
                        raise ValueError("计划不存在")
                    plan = review_saved(ctx, [row])[0]
                    dc = plan["decision_contract"]
                    if (not dc["allow_new_buy"] or dc["decision_id"] != body.get("decision_id")
                            or dc["profile"] != body.get("profile") or not schedules.market_open(now_cn())):
                        raise ValueError(dc["blocked_reason"] or "许可或偏好已变化，请重新核验")
                    text = (f'计划 #{row["id"]} · {row["code"]} {row["name"]} · 买入上限 {dc["allowed_qty"]} 股'
                            f' · 参考区间 {row["buy_low"]}～{min(row["buy_high"],dc["price"])} 元'
                            f' · 费用 {dc["fee_yuan"]} 元 · 含费上限 {dc["max_amount_yuan"]} 元'
                            f' · 止损 {row["stop_loss"]} · 目标 {row["take_profit_1"]} · 有效至 {dc["valid_until"]}')
                    ctx.db.record_review("copy_preview",row["id"],dict(at=tape.stamp(),decision=dc["decision_id"]))
                    self._send_json(dict(ok=True, text=text))
                    return

                if path == "/api/watchlist/reset-defaults":
                    items = ctx.db.reset_watchlist_to_defaults()
                    self._send_json({"ok": True, "items": items, "message": "已恢复为 6 只 A 股核心指数权重股"})
                    return

                if path == "/api/review/diary":
                    rdate = str(body.get("review_date") or today_str()).strip()
                    saved = ctx.db.save_daily_review(
                        rdate,
                        no_chase=bool(body.get("no_chase", True)),
                        no_dip=bool(body.get("no_dip", True)),
                        focus_codes=str(body.get("focus_codes") or ""),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json({"ok": True, "diary": saved, "history": ctx.db.list_daily_reviews(limit=14), "message": f"已保存 {rdate} 复盘日记"})
                    return

                if path == "/api/recommend/track":
                    code = normalize_code(body.get("code", ""))
                    if len(code) != 6 or not code.isdigit():
                        self._send_json({"ok": False, "error": "无效的 6 位 A 股或 ETF 代码"}, status=400)
                        return
                    is_etf = bool(body["is_etf"]) if "is_etf" in body else is_etf_code(code)
                    name = str(body.get("name") or code).strip()
                    entry_price = float(body.get("entry_price") or 0.0)
                    stop_loss = float(body.get("stop_loss") or 0.0)
                    target_price = float(body.get("target_price") or 0.0)

                    # 拉取当前价与沪深 300 基准价
                    hs300_entry = 0.0
                    try:
                        qmap = fetch_batch_quotes(["1.510300", f"{'1' if code.startswith(('5','6','9')) else '0'}.{code}"], timeout=8)
                        hs300_entry = float((qmap.get("510300") or {}).get("price") or 0.0)
                        if entry_price <= 0:
                            entry_price = float((qmap.get(code) or {}).get("price") or 0.0)
                        if name == code and (qmap.get(code) or {}).get("name"):
                            name = str(qmap[code]["name"])
                    except Exception:
                        pass
                    if entry_price <= 0:
                        self._send_json({"ok": False, "error": "无法获取该标的当前价格，暂时无法加入推荐跟踪"}, status=400)
                        return
                    if stop_loss <= 0:
                        stop_loss = round(entry_price * 0.97, 3 if is_etf else 2)
                    if target_price <= 0:
                        target_price = round(entry_price * 1.03, 3 if is_etf else 2)

                    rec_id = ctx.db.add_recommendation(
                        {
                            "code": code,
                            "name": name,
                            "is_etf": is_etf,
                            "style": str(body.get("style") or "short"),
                            "source": str(body.get("source") or "screener"),
                            "entry_price": entry_price,
                            "stop_loss": stop_loss,
                            "target_price": target_price,
                            "hs300_entry": hs300_entry,
                            "reason": str(body.get("reason") or ""),
                            "news_summary": str(body.get("news_summary") or ""),
                        }
                    )
                    self._send_json({"ok": True, "id": rec_id, "message": f"已将 {name} ({code}) 加入推荐收益跟踪台账！"})
                    return

                if path == "/api/datasources/config":
                    ctx.db.save_datasource_config(body)
                    self._send_json({"ok": True, "data": get_masked_datasource_config(ctx.db), "message": "增强数据源与推送配置已保存（仅存本机 SQLite）"})
                    return

                if path == "/api/datasources/test":
                    res = test_datasource(ctx.db, str(body.get("source_id") or ""))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path in ("/api/plans/generate", "/api/plans"):
                    code = normalize_code(body.get("code", ""))
                    if len(code) != 6 or not code.isdigit():
                        self._send_json({"ok": False, "error": "无效的 6 位股票/ETF 代码"}, status=400)
                        return
                    budget = budget_limit(body["budget"]) if "budget" in body else None
                    plan = review_plan(ctx, code, plan_regime(ctx.db), budget=budget,
                                       profile=str(body.get("profile") or ""), style=body.get("style", "etf_rotation"),
                                       asset_type=body.get("asset_type", "all"))
                    if body.get("save", True):
                        dc = plan["decision_contract"]
                        if body.get("expected_id") and body["expected_id"] != dc["decision_id"]:
                            raise ValueError("许可已变化，请重新预览")
                        with ctx.db.transaction(immediate=True):
                            if dc["account_version"] != ctx.db.get_real_account()["account_version"]:
                                raise ValueError("账户已变化，请重新预览")
                            row = ctx.db.save_operation_plan(plan)
                            plan = {**row, **plan, "decision_contract": row["creation_snapshot"]}
                    self._send_json({"ok": True, "plan": plan, "message": "计划已核验"})
                    return

                m_plan_st = re.fullmatch(r"/api/plans/(\d+)/status", path)
                if m_plan_st:
                    ok = ctx.db.update_operation_plan_status(int(m_plan_st.group(1)), str(body.get("status") or "done"))
                    self._send_json({"ok": ok, "message": "已更新计划状态" if ok else "未找到该计划"})
                    return

                if path == "/api/notify/plan":
                    plan_id = body.get("plan_id")
                    if plan_id:
                        p = ctx.db.get_operation_plan_by_id(int(plan_id))
                        if not p:
                            self._send_json({"ok": False, "error": "未找到该作战计划"}, status=404)
                            return
                        p = review_saved(ctx, [p])[0]
                        dc = p["decision_contract"]
                        title = f"计划核对 · {p['name']}({p['code']})"
                        txt = (f"报价时间 {dc['quote_time']} · 单价 {dc['price']} 元\n"
                               f"上限 {dc['allowed_qty']} 股 · 手续费 {dc['fee_yuan']:.2f} 元 · 合计 {dc['max_amount_yuan']:.2f} 元\n"
                               f"有效至 {dc['valid_until']}，操作前重新核对" if dc["allow_new_buy"]
                               else f"计划暂停，当前允许 0 股。{dc['blocked_reason']}")
                    else:
                        title = str(body.get("title") or "消息提醒")
                        txt = str(body.get("content") or "")
                    res = send_webhook_notification(ctx.db, title, txt)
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

                if path == "/api/monitor/run-now":
                    push = bool(body.get("push", False))
                    report = ctx.monitor.run_checkup(push_webhook=push, only_new_alerts=False)
                    self._send_json({"ok": True, "data": report, "message": report.get("push_msg") or "已完成全持仓体检！"})
                    return

                if path == "/api/monitor/config":
                    updates = {}
                    if "monitor_enabled" in body:
                        updates["monitor_enabled"] = bool(body["monitor_enabled"])
                    if "monitor_interval_sec" in body:
                        updates["monitor_interval_sec"] = max(60, int(body["monitor_interval_sec"]))
                    cfg = ctx.db.save_risk_config(updates)
                    self._send_json({"ok": True, "risk_config": cfg, "status": ctx.monitor.get_status(), "message": "巡检设置已保存"})
                    return

                if path == "/api/llm/roles":
                    ctx.db.save_llm_role_routing(body)
                    self._send_json({"ok": True, "data": get_masked_llm_config(ctx.db), "message": "多模型角色分工已保存！"})
                    return

                m_ddeb = re.fullmatch(r"/api/llm/dual-debate/([0-9a-zA-Z]{6})", path)
                if m_ddeb:
                    res = ai_dual_model_debate(
                        ctx,
                        m_ddeb.group(1),
                        bull_model_id=body.get("bull_model_id"),
                        bear_model_id=body.get("bear_model_id"),
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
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

                if path == "/api/llm/review":
                    res = ai_post_close_review(ctx, model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/llm/pick":
                    b_raw = body.get("budget")
                    max_budget = effective_budget(ctx.db.get_risk_config(), b_raw)
                    res = ai_pick_recommendations(
                        ctx,
                        str(body.get("style") or "etf_rotation"),
                        str(body.get("asset_type") or "all"),
                        max_budget=max_budget, profile=str(body.get("profile") or ""),
                        model_id=body.get("model_id"),
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/llm/holding-coach":
                    hid = body.get("holding_id")
                    h_obj = None
                    if hid:
                        h_obj = ctx.db.get_holding(int(hid))
                    elif body.get("code"):
                        c = normalize_code(body.get("code"))
                        pos = ctx.db.get_position(c)
                        if pos:
                            h_obj = {**pos, "account_type": "paper"}
                    if not h_obj:
                        self._send_json({"ok": False, "error": "未找到对应的持仓记录"}, status=404)
                        return
                    res = ai_holding_coach(ctx, h_obj, model_id=body.get("model_id"))
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                m_htr = re.fullmatch(r"/api/holdings/(\d+)/trade", path)
                if path == "/api/holdings" or m_htr:
                    result = ledger.register(ctx, body, review_saved, int(m_htr.group(1)) if m_htr else None)
                    self._send_json(result)
                    return

                m_hbe = re.fullmatch(r"/api/holdings/(\d+)/breakeven", path)
                if m_hbe:
                    hid = int(m_hbe.group(1))
                    h = ctx.db.get_holding(hid)
                    if not h:
                        self._send_json({"ok": False, "error": "未找到该持仓"}, status=404)
                        return
                    ana = ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                    coach = evaluate_holding_coach(h, ana, risk_cfg=ctx.db.get_risk_config())
                    ctx.db.update_holding_stop_loss(hid, max(float(h.get("stop_loss") or 0), float(coach["breakeven_price"])))
                    self._send_json({"ok": True, "stop_loss": coach["breakeven_price"], "message": f"已将 {h['name']} 止损抬至保本价 ¥{coach['breakeven_price']}"})
                    return

                if path == "/api/strategy-lab/run":
                    from . import strategy_lab
                    res = strategy_lab.run_strategy_funnel(ctx, body)
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/strategy-lab/backtest":
                    from . import strategy_lab
                    res = strategy_lab.run_selection_backtest(
                        ctx,
                        body.get("codes") or [],
                        days=int(body.get("days") or 60),
                        initial_cash=float(body.get("initial_cash") or 10000.0),
                    )
                    self._send_json(res, status=(200 if res.get("ok") else 400))
                    return

                if path == "/api/watchlist/auto/scan":
                    auto_watch.scan(ctx.db, manual=True)
                    self._send_json({
                        "ok": True,
                        "watch_auto": auto_watch.summary(ctx.db),
                        "watch": ctx.db.list_watchlist(),
                    })
                    return

                if path == "/api/watchlist":
                    code = normalize_code(body.get("code", ""))
                    if len(code) != 6 or not code.isdigit():
                        self._send_json({"ok": False, "error": "请输入有效的 6 位 A 股或 ETF 代码"}, status=400)
                        return
                    name = str(body.get("name") or code).strip()
                    is_etf = bool(body.get("is_etf")) if "is_etf" in body else is_etf_code(code)
                    note = str(body.get("note") or "").strip()
                    ctx.db.add_watchlist(code, name, is_etf, note)
                    self._send_json({"ok": True, "message": f"已添加 {name} ({code}) 到自选池"})
                    return

                if path == "/api/broker/order":
                    code = normalize_code(body.get("code", ""))
                    side = str(body.get("side", "BUY")).upper()
                    qty = int(body.get("qty", 0))
                    price = float(body.get("price", 0))
                    if len(code) != 6 or not code.isdigit():
                        self._send_json({"ok": False, "error": "无效的股票/ETF代码"}, status=400)
                        return

                    # 尝试获取最新策略判断用于红绿灯校验与价格参考
                    ana = None
                    try:
                        ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
                    except Exception:
                        pass
                    name = str(body.get("name") or (ana["name"] if ana else code))
                    is_etf = bool(body["is_etf"]) if "is_etf" in body else (bool(ana["is_etf"]) if ana else is_etf_code(code))
                    if price <= 0 and ana:
                        price = float(ana["decision"]["last_price"])
                    strategy_action = ana["decision"]["action"] if ana else None
                    stop_loss = float(body.get("stop_loss") or 0)
                    if side == "BUY" and stop_loss <= 0 and ana and ana["decision"].get("plan"):
                        stop_loss = float(ana["decision"]["plan"].get("stop_loss") or 0)

                    res = ctx.paper.place_order(
                        code=code,
                        name=name,
                        is_etf=is_etf,
                        side=side,
                        qty=qty,
                        price=price,
                        reason=str(body.get("reason") or ""),
                        signal_type=str(body.get("signal_type") or ""),
                        stop_loss=stop_loss,
                        strategy_action=strategy_action,
                        ignore_gate=bool(body.get("ignore_gate", False)),
                        source="manual",
                    )
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/broker/raise-breakeven":
                    code = normalize_code(body.get("code", ""))
                    price = float(body.get("price", 0))
                    res = ctx.paper.raise_stop_loss_to_breakeven(code, price)
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/broker/next-day":
                    res = ctx.paper.advance_sim_day()
                    self._send_json(res)
                    return

                if path == "/api/broker/reset":
                    ctx.db.reset_paper_account()
                    self._send_json({"ok": True, "message": "模拟账户已重置为 100,000.00 元，持仓与流水已清空。"})
                    return

                if path == "/api/real-account/adjust":
                    mode = str(body.get("mode") or "deposit").lower()
                    amount = float(body.get("amount") or 0.0)
                    dep = body.get("deposited_capital")
                    csh = body.get("cash")
                    before = ctx.db.get_real_account()
                    real_mv = 0.0
                    complete = True
                    for h in ctx.db.list_holdings(status="open"):
                        if h.get("account_type", "real") != "real":
                            continue
                        try:
                            ana = ctx.analyze_symbol(h["code"], period="1d", force_refresh=False)
                            if evaluate_quote_freshness(ana)["state"] not in ("live", "closed"):
                                complete = False
                                break
                            real_mv += float(h["qty"]) * float(ana["decision"]["last_price"])
                        except Exception:
                            complete = False
                            break
                    with ctx.db.transaction(immediate=True):
                        if before["account_version"] != ctx.db.get_real_account()["account_version"]:
                            self._send_json({"ok": False, "error": "账户已变化，请刷新后核对余额"}, status=409)
                            return
                        acc = ctx.db.adjust_real_account(
                            mode=mode, amount=budget_limit(amount),
                            deposited_capital=budget_limit(dep) if dep not in (None, "") else None,
                            cash=budget_limit(csh) if csh not in (None, "") else None,
                        )
                        snap = (ctx.db.upsert_real_equity_snapshot(today_str(), acc["deposited_capital"],
                                                                   acc["cash"], round(real_mv, 2))
                                if complete else {"valuation_incomplete": True, "total_assets": None})
                        curve = ctx.db.list_real_equity_snapshots(limit=90)
                    mode_cn = {"deposit": "存入", "withdraw": "取出", "set": "校准"}.get(mode, "调整")
                    self._send_json(
                        {
                            "ok": True,
                            "real_account": acc,
                            "snapshot": snap,
                            "equity_curve": curve,
                            "message": f"✅ 已{mode_cn}资金：累计本金 ¥{acc['deposited_capital']:,.2f} ｜ 可用现金 ¥{acc['cash']:,.2f}",
                        }
                    )
                    return

                if path == "/api/kol/watchlist":
                    handle = str(body.get("handle") or "").strip().lstrip("@")
                    if not handle:
                        self._send_json({"ok": False, "error": "请输入大V账号名"}, status=400)
                        return
                    saved = ctx.db.upsert_kol(
                        platform=str(body.get("platform") or "x"),
                        handle=handle,
                        display_name=str(body.get("display_name") or handle),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json({"ok": True, "kol": saved, "message": f"已收藏 @{saved['handle']}"})
                    return

                if path == "/api/kol/fetch-and-audit":
                    platform = str(body.get("platform") or "x").strip().lower()
                    handle = str(body.get("handle") or "").strip().lstrip("@")
                    limit = max(3, min(20, int(body.get("limit") or 12)))
                    save_wl = bool(body.get("save_watchlist", True))
                    force_r = bool(body.get("force_refresh", False))
                    if platform == "weibo":
                        fetched = fetch_weibo_user_posts(ctx.db, handle, limit=limit, force_refresh=force_r)
                    else:
                        platform = "x"
                        fetched = fetch_x_user_posts(ctx.db, handle, limit=limit, force_refresh=force_r)
                    if not fetched.get("ok"):
                        self._send_json(fetched, status=200)
                        return
                    posts = fetched.get("posts") or []
                    if not posts:
                        self._send_json({"ok": False, "message": f"未在 {handle} 最近内容中找到原创观点。", "posts": []}, status=200)
                        return
                    res = run_kol_audit_and_save(
                        ctx,
                        handle=fetched.get("handle") or handle,
                        posts=posts,
                        platform=platform,
                        display_name=fetched.get("display_name") or handle,
                        save_watchlist=save_wl,
                        source_mode=fetched.get("source") or platform,
                    )
                    res["ledger"] = evaluate_kol_ledger(ctx, limit=60)
                    res["kols"] = ctx.db.list_kols(limit=50)
                    self._send_json(res)
                    return

                if path == "/api/kol/audit-text":
                    handle = str(body.get("handle") or "匿名大V").strip().lstrip("@") or "匿名大V"
                    platform = str(body.get("platform") or "x").strip().lower()
                    post_time = str(body.get("post_time") or "").strip()
                    raw_text = str(body.get("text") or "").strip()
                    if not raw_text:
                        self._send_json({"ok": False, "error": "请先粘贴至少 1 条大V推文或操作记录"}, status=400)
                        return
                    posts = split_pasted_posts(raw_text, default_date=post_time)
                    if not posts:
                        self._send_json({"ok": False, "error": "内容太短，请粘贴完整观点后再鉴谎"}, status=400)
                        return
                    res = run_kol_audit_and_save(
                        ctx,
                        handle=handle,
                        posts=posts,
                        platform=platform,
                        display_name=handle,
                        save_watchlist=bool(body.get("save_watchlist", False)),
                        source_mode="paste",
                    )
                    res["ledger"] = evaluate_kol_ledger(ctx, limit=60)
                    res["kols"] = ctx.db.list_kols(limit=50)
                    self._send_json(res)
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

                if path == "/api/llm/decision-tree":
                    tree_data = body.get("tree") or build_decision_tree(ctx, force_refresh=False)
                    res = ai_summarize_decision_tree(ctx, tree_data, model_id=body.get("model_id") or None)
                    self._send_json(res, status=200)
                    return

                if path == "/api/llm/kol-audit":
                    res = ai_audit_kol(
                        ctx,
                        handle=str(body.get("handle") or ""),
                        posts_text=str(body.get("posts_text") or ""),
                        audit_summary=str(body.get("audit_summary") or ""),
                        symbols_summary=str(body.get("symbols_summary") or ""),
                        model_id=body.get("model_id") or None,
                    )
                    self._send_json(res, status=200)
                    return

                if path == "/api/screener/nl":
                    keyword = str(body.get("keyword") or "").strip()
                    engine = str(body.get("engine") or "eastmoney").lower()
                    only_aff = bool(body.get("only_affordable", True))
                    run_check = bool(body.get("run_safety_check", True))
                    limit = max(3, min(20, int(body.get("limit") or 12)))
                    if not keyword:
                        self._send_json({"ok": False, "error": "请输入自然语言选股条件"}, status=400)
                        return

                    query=dict(at=tape.stamp(),keyword=keyword,engine=engine,only_affordable=only_aff,check=run_check,limit=limit)
                    try:
                        if keyword in market_snapshot.PRESETS:
                            scope = market_snapshot.PRESETS[keyword][0]
                            query.update(engine="东财快筛" if scope == "ashare" else "本机预设", filters=market_snapshot.PRESETS[keyword])
                            if scope == "ashare":
                                raw = search_eastmoney_smart_tag(ctx.db, keyword, page_size=max(limit, 18))
                                if not raw.get("ok"):
                                    query.update(engine="本机预设")
                                    raw = market_snapshot.preset_search(ctx.db, keyword)
                            else:
                                raw = market_snapshot.preset_search(ctx.db, keyword)
                        elif engine == "iwencai":
                            raw = search_iwencai_screener(ctx.db, keyword, page_size=max(limit, 15))
                        else:
                            raw = search_eastmoney_smart_tag(ctx.db, keyword, page_size=max(limit, 18))
                    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                        raw=dict(ok=False,message="问句来源中断")

                    if not raw.get("ok"):
                        failed=dict(query,state="数据源失败，保留条件",covered=0,reason="请求或数据校验失败")
                        ctx.db.record_review("screen_query",keyword[:50],failed)
                        raw=dict(raw,retained=failed,local=research.tape_as_presets(ctx.db))
                        self._send_json(raw, status=200)
                        return

                    real_acc = ctx.db.get_real_account()
                    real_cash = float(real_acc.get("cash") or 0.0)
                    items = list(raw.get("items") or [])
                    filtered_out = 0
                    kept: list[dict[str, Any]] = []
                    for it in items:
                        lot = float(it.get("min_lot_cost") or 0.0)
                        aff = 0 < lot <= real_cash
                        it["affordable"] = aff
                        it["affordable_lots"] = int(real_cash // lot) if (real_cash > 0 and lot > 0) else None
                        if only_aff and not aff:
                            filtered_out += 1
                            continue
                        kept.append(it)
                    selected = kept[:limit]

                    # 对前 6 只执行本机三关红绿灯排雷体检
                    if run_check and selected:
                        def _check_one(it: dict[str, Any]) -> None:
                            try:
                                ana = ctx.analyze_symbol(it["code"], period="1d", force_refresh=False)
                                dec = ana["decision"]
                                plan = dec.get("plan") or {}
                                it["action"] = dec.get("action", "WAIT")
                                it["badge"] = dec.get("badge", "🟡 观望")
                                it["headline"] = dec.get("headline", "")
                                it["stop_loss"] = float(plan.get("stop_loss") or 0.0)
                                it["target_price"] = float(plan.get("target_price") or 0.0)
                                if not it.get("price") or it["price"] <= 0:
                                    it["price"] = float(dec.get("last_price") or 0.0)
                                    it["min_lot_cost"] = calc_fee(it["price"] * 100.0, "BUY", it["is_etf"]) + it["price"] * 100.0
                            except Exception:
                                it["action"] = "WAIT"
                                it["badge"] = "⚪ 待体检"
                                it["headline"] = "暂未拉到日K，请点看图"

                        with ThreadPoolExecutor(max_workers=4) as ex:
                            list(ex.map(_check_one, selected[:6]))

                    ctx.db.record_review("screen_query",keyword[:50],dict(query,state="完成",covered=len(items),
                        total=raw.get("total"),filtered=filtered_out,items=[dict(code=i["code"],state=i.get("badge","未体检")) for i in selected]))

                    self._send_json(
                        {
                            "ok": True,
                            "source": raw.get("source"),
                            "source_label": raw.get("source_label"),
                            "keyword": keyword,
                            "total": raw.get("total", len(items)),
                            "real_cash": round(real_cash, 2),
                            "filtered_out": filtered_out,
                            "only_affordable": only_aff,
                            "items": selected,
                            "fetched_at": raw.get("fetched_at"),
                        }
                    )
                    return

                if path == "/api/risk/config":
                    if "usable_budget" in body:
                        body["usable_budget"] = budget_limit(body["usable_budget"])
                    if "real_one_lot" in body and type(body["real_one_lot"]) is not bool:
                        raise ValueError("实盘一手试探开关须为布尔值")
                    if "real_position_limits" in body:
                        manual_limits(body["real_position_limits"])
                    allowed_keys = {
                        "real_position_limits", "real_one_lot",
                        "emergency_stop",
                        "max_single_pos_pct",
                        "max_single_order_yuan",
                        "max_daily_loss_pct",
                        "duplicate_cooldown_sec",
                        "enforce_gate",
                        "auto_pilot_enabled",
                        "min_take_profit_pct",
                        "trail_drawdown_pct",
                        "default_stop_loss_pct",
                        "usable_budget",
                        "breakeven_trigger_pct",
                        "broker_mode",
                        "broker_fee_profile",
                        "etf_commission_rate",
                        "etf_min_commission",
                        "stock_commission_rate",
                        "stock_min_commission",
                        "auto_strategy",
                        "auto_interval_sec",
                        "auto_max_daily_buys",
                        "auto_attach_conditions",
                        "intel_channel_daily_limit",
                        "reconcile_pause_on_mismatch",
                        "qmt_bridge_url",
                        "qmt_bridge_token",
                    }
                    updates = {k: v for k, v in body.items() if k in allowed_keys}
                    for key in ("auto_pilot_enabled", "auto_attach_conditions", "emergency_stop"):
                        if key in updates and type(updates[key]) is not bool:
                            raise ValueError("模拟托管与急停开关须为布尔值")
                    if "auto_strategy" in updates and updates["auto_strategy"] not in rotation.LABELS:
                        raise ValueError("未知模拟策略")
                    for field, low, high in (("auto_interval_sec",60,86400), ("auto_max_daily_buys",0,100)):
                        if field in updates and (type(updates[field]) is not int or not low <= updates[field] <= high):
                            raise ValueError("模拟扫描周期或新开仓上限无效")
                    if not updates.get("qmt_bridge_token") and not body.get("clear_qmt_bridge_token"):
                        updates.pop("qmt_bridge_token", None)
                    if "broker_fee_profile" in updates and updates["broker_fee_profile"] in BROKER_FEE_PRESETS and updates["broker_fee_profile"] != "custom":
                        preset = BROKER_FEE_PRESETS[updates["broker_fee_profile"]]
                        updates["etf_commission_rate"] = preset["etf_commission_rate"]
                        updates["etf_min_commission"] = preset["etf_min_commission"]
                        updates["stock_commission_rate"] = preset["stock_commission_rate"]
                        updates["stock_min_commission"] = preset["stock_min_commission"]
                    cfg = ctx.db.save_risk_config(updates)
                    self._send_json({"ok": True, "risk_config": cfg, "message": "风控与交易参数已保存"})
                    return

                if path == "/api/reconcile/run":
                    self._send_json(
                        {
                            "ok": True,
                            "paper": reconcile_paper_account(ctx.db),
                            "real": reconcile_real_account(ctx.db),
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

                if path == "/api/backtest/portfolio":
                    pool = str(body.get("pool") or "etf")
                    cap = max(500.0, float(body.get("initial_cash") or 10000.0))
                    style = str(body.get("style") or "short")
                    slip = max(0.0, float(body.get("slippage_bps") or 0.0))
                    bench = str(body.get("benchmark") or "000300")
                    res = run_portfolio_backtest_for_ctx(ctx, profile=body.get("profile", ""), pool=pool, initial_cash=cap, style=style, slippage_bps=slip, benchmark=bench)
                    self._send_json(res)
                    return

                if path == "/api/backtest/experiments":
                    pool = str(body.get("pool") or "etf")
                    style = str(body.get("style") or "short")
                    bench = str(body.get("benchmark") or "000300")
                    res = run_small_capital_experiments_for_ctx(ctx, profile=body.get("profile", ""), pool=pool, style=style, benchmark=bench)
                    self._send_json(res)
                    return

                if path == "/api/backtest/verify-evidence":
                    pool = str(body.get("pool") or "etf")
                    cap = max(500.0, float(body.get("initial_cash") or 10000.0))
                    style = str(body.get("style") or "short")
                    slip = max(0.0, float(body.get("slippage_bps") or 0.0))
                    res = verify_backtest_evidence_for_ctx(ctx, profile=body.get("profile", ""), pool=pool, initial_cash=cap, style=style, slippage_bps=slip)
                    self._send_json(res)
                    return

                if path == "/api/backtest/walkforward":
                    pool = str(body.get("pool") or "etf")
                    cap = max(500.0, float(body.get("initial_cash") or 10000.0))
                    style = str(body.get("style") or "short")
                    train_days = max(20, int(body.get("train_days") or 60))
                    test_days = max(10, int(body.get("test_days") or 30))
                    step_days = max(10, int(body.get("step_days") or 30))
                    slip = max(0.0, float(body.get("slippage_bps") or 0.0))
                    res = run_walkforward_for_ctx(
                        ctx, profile=body.get("profile", ""),
                        pool=pool,
                        initial_cash=cap,
                        style=style,
                        train_days=train_days,
                        test_days=test_days,
                        step_days=step_days,
                        slippage_bps=slip,
                    )
                    self._send_json(res)
                    return

                if path == "/api/review/correction":
                    lid = int(body.get("log_id") or 0)
                    reason = str(body.get("reason") or "").strip()
                    with ctx.db.transaction(immediate=True):
                        original = next((l for l in ctx.db.list_holding_logs(limit=500) if l["id"] == lid), None)
                        if not original or not reason or len(reason) > 500:
                            raise ValueError("请核实流水并填写 1 至 500 字更正说明")
                        ctx.db.record_review("correction", lid, dict(original=original, reason=reason))
                    self._send_json({"ok": True})
                    return

                if path == "/api/rules/draft":
                    session = str(body.get("session") or "default")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session):
                        raise ValueError("预览会话无效")
                    key = "rule_preview:" + session
                    with ctx.db.transaction(immediate=True):
                        last = ctx.db.read_state(key).get("rev", 0)
                        rev = int(body.get("revision", last + 1))
                        if rev <= last:
                            raise ValueError("旧预览请求已失效")
                        ctx.db.save_state(key, {"rev": rev})
                    if body.get("invalidate"):
                        self._send_json({"ok": True})
                        return
                    res = parse_nl_to_rule_draft(
                        str(body.get("text") or ""),
                        name=str(body.get("name") or ""),
                        raw_draft=body.get("draft") if isinstance(body.get("draft"), dict) else None,
                    )
                    if res.get("ok"):
                        res["draft"]["preview_id"] = uuid.uuid4().hex
                        res["draft"].update(session=session, revision=rev)
                        with ctx.db.transaction(immediate=True):
                            if ctx.db.read_state(key).get("rev") != rev:
                                raise ValueError("编辑内容有变化，请重新预览")
                            ctx.db.save_state(key, {"rev": rev, "draft": res["draft"], "expires": time.time()+300})
                    self._send_json(res, status=200 if res.get("ok") else 400)
                    return

                if path == "/api/rules":
                    ok_v, norm, errs = validate_rule_draft(body)
                    if not ok_v:
                        self._send_json({"ok": False, "errors": errs, "error": "；".join(errs)}, status=400)
                        return
                    with ctx.db.transaction(immediate=True):
                        key = "rule_preview:" + str(body.get("session") or "default")
                        preview = ctx.db.read_state(key)
                        submitted = {**norm, **{k: body.get(k) for k in ("preview_id", "session", "revision")}}
                        if time.time() >= preview.get("expires", 0) or preview.get("draft") != submitted:
                            self._send_json({"ok": False, "error": "预览已失效，请重新预览"}, status=409)
                            return
                        saved = ctx.db.save_custom_rule(
                            name=norm["name"], description=norm["description"], raw_prompt=norm["raw_prompt"],
                            conditions=norm["conditions"], scope=norm["scope"], enabled=True,
                        )
                        ctx.db.save_state(key, {"rev": preview["rev"]})
                    self._send_json({"ok": True, "rule": saved, "message": f"已保存并启用自定义规则「{saved['name']}」"})
                    return

                if path == "/api/rules/toggle":
                    rid = int(body.get("id") or 0)
                    en = bool(body.get("enabled", True))
                    ok_t = ctx.db.toggle_custom_rule(rid, en)
                    self._send_json({"ok": ok_t, "message": "已更新规则开关" if ok_t else "未找到规则"})
                    return

                if path == "/api/intel/record":
                    code = normalize_code(str(body.get("code") or ""))
                    if not code or len(code) != 6:
                        self._send_json({"ok": False, "error": "请输入有效的 6 位代码"}, status=400)
                        return
                    sid = record_signal_audit(
                        ctx.db,
                        code=code,
                        name=str(body.get("name") or code),
                        is_etf=bool(body["is_etf"]) if "is_etf" in body else is_etf_code(code),
                        direction=str(body.get("direction") or "BULL"),
                        entry_price=float(body.get("entry_price") or 0.0),
                        channel_group=str(body.get("channel_group") or "tech_only"),
                        decision_status=str(body.get("decision_status") or "watch"),
                        block_reason=str(body.get("block_reason") or ""),
                        source_url=str(body.get("source_url") or ""),
                        published_at=str(body.get("published_at") or ""),
                    )
                    self._send_json({"ok": True, "id": sid, "message": "已记录信号归因审计"})
                    return

                if path == "/api/autotrade/toggle":
                    if "enabled" in body and type(body["enabled"]) is not bool:
                        raise ValueError("托管开关须为布尔值")
                    cur = bool(ctx.db.get_risk_config().get("auto_pilot_enabled", False))
                    new_val = bool(body["enabled"]) if "enabled" in body else (not cur)
                    cfg = ctx.db.save_risk_config({"auto_pilot_enabled": new_val})
                    mode_lbl = "本地模拟盘"
                    ctx.db.add_autotrade_log(
                        event="TOGGLE",
                        mode=str(cfg.get("broker_mode") or "paper"),
                        detail=f"用户{'开启' if new_val else '暂停'}自动交易托管（引擎：{mode_lbl}）。",
                    )
                    msg = f"🤖 已开启自动交易托管（{mode_lbl}，按定时设置检查条件单）" if new_val else "⏸ 已暂停自动交易托管"
                    self._send_json({"ok": True, "enabled": new_val, "risk_config": cfg, "message": msg})
                    return

                if path == "/api/autotrade/run-now":
                    raw_include = body.get("include_strategy", True)
                    if not isinstance(raw_include, bool):
                        self._send_json(
                            {"ok": False, "error": "include_strategy 参数必须为布尔值（true/false）", "actions": []},
                            status=400,
                        )
                        return
                    raw_after = body.get("allow_after_hours", False)
                    if not isinstance(raw_after, bool):
                        self._send_json(
                            {"ok": False, "error": "allow_after_hours 参数必须为严格布尔值（true/false），拒绝非布尔字符串", "actions": []},
                            status=400,
                        )
                        return
                    res = ctx.autotrade.run_tick(
                        include_strategy=raw_include,
                        enforce_trading_hours=True,
                        allow_after_hours_demo=raw_after,
                    )
                    self._send_json({**res, "status": ctx.autotrade.get_status()})
                    return

                if path == "/api/autotrade/reset-capital":
                    raw_cap = float(body.get("initial_cash") or 100000.0)
                    cap = max(500.0, min(10000000.0, round(raw_cap, 2)))
                    ctx.db.reset_paper_account(initial_cash=cap)
                    ctx.db.add_autotrade_log(event="RESET", mode="paper", detail=f"模拟盘本金已重置为 ¥{cap:,.2f}，持仓与流水已清空。")
                    self._send_json({"ok": True, "initial_cash": cap, "message": f"模拟盘本金已重置为 ¥{cap:,.2f}，可重新开始自动演练！"})
                    return

                if path == "/api/condition-orders":
                    code = normalize_code(str(body.get("code") or ""))
                    if not code or len(code) != 6:
                        self._send_json({"ok": False, "error": "请输入有效的 6 位 A 股/ETF 代码"}, status=400)
                        return
                    otype = str(body.get("order_type") or "STOP_LOSS").upper()
                    if otype not in ("BUY_LIMIT", "STOP_LOSS", "TRAIL_PROFIT"):
                        self._send_json({"ok": False, "error": "不支持的条件单类型"}, status=400)
                        return
                    name = str(body.get("name") or "").strip()
                    is_etf = bool(body["is_etf"]) if "is_etf" in body else is_etf_code(code)
                    qty = max(100, (int(body.get("qty") or 100) // 100) * 100)
                    trigger_p = float(body.get("trigger_price") or 0.0)
                    trail_pct = float(body.get("trail_pct") or 0.0)
                    if trigger_p <= 0:
                        self._send_json({"ok": False, "error": "触发价 / 激活价必须大于 0"}, status=400)
                        return
                    if otype == "TRAIL_PROFIT" and trail_pct <= 0:
                        trail_pct = 0.8

                    from .db import now_str as _now_str
                    last_p = 0.0
                    quote_ok = False
                    init_note_msg = ""
                    try:
                        ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
                        if not name:
                            name = ana["name"]
                        cand_p = float((ana.get("decision") or {}).get("last_price") or 0.0)
                        if cand_p > 0 and is_executable_quote(ana)[0]:
                            last_p = cand_p
                            quote_ok = True
                        else:
                            init_note_msg = "创建时行情过期/非当日，待首次有效行情确认后再激活与追踪峰值"
                    except Exception:
                        if not name:
                            name = code
                        init_note_msg = "创建时行情暂不可用，待首次有效行情确认后再激活与追踪峰值"

                    # 绝不拿 trigger_price 或过期行情伪造实测峰值（修复 D26 / D27）
                    now_ts = _now_str()
                    init_peak = last_p if quote_ok else 0.0
                    init_peak_at = now_ts if quote_ok else ""
                    init_activated = 1 if (otype == "TRAIL_PROFIT" and quote_ok and last_p >= trigger_p > 0) else 0
                    init_activated_at = now_ts if init_activated else ""

                    oid = ctx.db.add_condition_order(
                        {
                            "code": code,
                            "name": name,
                            "is_etf": is_etf,
                            "order_type": otype,
                            "side": "BUY" if otype == "BUY_LIMIT" else "SELL",
                            "trigger_price": trigger_p,
                            "trail_pct": trail_pct,
                            "peak_price": init_peak,
                            "peak_at": init_peak_at,
                            "activated": init_activated,
                            "activated_at": init_activated_at,
                            "qty": qty,
                            "stop_loss": float(body.get("stop_loss") or 0.0),
                            "note": str(body.get("note") or ""),
                            "last_price": last_p,
                            "result_msg": init_note_msg if (otype == "TRAIL_PROFIT" and not quote_ok) else "",
                            "source": "manual",
                        }
                    )
                    p_txt = f"{trigger_p:.3f}" if is_etf else f"{trigger_p:.2f}"
                    ctx.db.add_autotrade_log(
                        event="COND_ADD",
                        code=code,
                        name=name,
                        mode=str(ctx.db.get_risk_config().get("broker_mode") or "paper"),
                        detail=f"新增条件单 {otype}：{name}({code}) {qty} 股，触发价 ¥{p_txt}",
                    )
                    self._send_json({"ok": True, "id": oid, "message": f"已添加条件单：{name}({code})"})
                    return

                if path == "/api/risk/emergency-stop":
                    cur = bool(ctx.db.get_risk_config().get("emergency_stop"))
                    new_val = bool(body["enabled"]) if "enabled" in body else (not cur)
                    cfg = ctx.db.save_risk_config({"emergency_stop": new_val})
                    msg = "🛑 已开启一键急停：所有委托与自动巡检已暂停！" if new_val else "✅ 已解除急停，恢复正常模拟交易。"
                    self._send_json({"ok": True, "risk_config": cfg, "message": msg})
                    return

                if path == "/api/autopilot/run":
                    res = ctx.autotrade.run_tick(enforce_trading_hours=True)
                    self._send_json(res)
                    return

                if path == "/api/broker/qmt-test":
                    res = {"ok": False, "error": "当前仅支持本地模拟盘"}
                    self._send_json(res)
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
            m_sl_del = re.fullmatch(r"/api/strategy-lab/runs/([0-9a-zA-Z_-]+)", path)
            if m_sl_del:
                from . import strategy_lab
                self._send_json({"ok": True, "removed": strategy_lab.delete_funnel_run(ctx.db, m_sl_del.group(1))})
                return
            m_pipe_del = re.fullmatch(r"/api/pipeline/history/([0-9a-fA-F]+)", path)
            if m_pipe_del:
                from . import pipeline
                self._send_json({"ok": True, "removed": pipeline.delete_history(ctx.db, m_pipe_del.group(1))})
                return
            m_chat_del = re.fullmatch(r"/api/chat/sessions/([0-9a-zA-Z_-]+)", path)
            if m_chat_del:
                from . import ai_chat
                self._send_json(ai_chat.delete_session(ctx.db, m_chat_del.group(1)))
                return
            m_llm_del = re.fullmatch(r"/api/llm/models/([^/]+)", path)
            if m_llm_del:
                removed = ctx.db.delete_llm_model(urllib.parse.unquote(m_llm_del.group(1)))
                self._send_json({"ok": removed, "data": get_masked_llm_config(ctx.db), "message": "已删除模型" if removed else "未找到该模型"})
                return
            m_cp_del = re.fullmatch(r"/api/selection/custom-prompts/(custom_[0-9a-zA-Z_]+)", path)
            if m_cp_del:
                from . import selection_manual
                removed = selection_manual.delete_custom(ctx.db, m_cp_del.group(1))
                self._send_json({"ok": removed, "removed": removed, "message": "已删除自定义提示词" if removed else "未找到该提示词"})
                return
            m_pick_del = re.fullmatch(r"/api/selection/prompt-picks/(\d+)", path)
            if m_pick_del:
                removed = ctx.db.delete_prompt_stock_pick(int(m_pick_del.group(1)))
                self._send_json({"ok": removed, "removed": removed, "message": "已删除该条推荐记录" if removed else "未找到该条记录"})
                return
            m_ana_del = re.fullmatch(r"/api/selection/analysis-records/(\d+)", path)
            if m_ana_del:
                removed = ctx.db.delete_prompt_analysis_record(int(m_ana_del.group(1)))
                self._send_json({"ok": removed, "removed": removed, "message": "已删除该条分析记录" if removed else "未找到该条记录"})
                return
            m_aph = re.fullmatch(r"/api/llm/picks/history/(\d+)", path)
            if m_aph:
                removed = ctx.db.delete_ai_pick_history(int(m_aph.group(1)))
                self._send_json({"ok": removed, "message": "已删除该条 AI 精选记录"})
                return
            m_mem_del = re.fullmatch(r"/api/memory/([0-9a-zA-Z]{6})", path)
            if m_mem_del:
                code = normalize_code(m_mem_del.group(1))
                cnt = ctx.db.clear_stock_memory(code)
                self._send_json({"ok": True, "deleted": cnt, "message": f"已清空 {code} 的历史 AI 记忆"})
                return
            m_kol_del = re.fullmatch(r"/api/kol/watchlist/(\d+)", path)
            if m_kol_del:
                removed = ctx.db.delete_kol(int(m_kol_del.group(1)))
                self._send_json({"ok": removed, "message": "已取消收藏"})
                return
            m_kcall_del = re.fullmatch(r"/api/kol/calls/(\d+)", path)
            if m_kcall_del:
                removed = ctx.db.delete_kol_call(int(m_kcall_del.group(1)))
                self._send_json({"ok": removed, "message": "已删除该条喊单记录"})
                return
            m_cond_del = re.fullmatch(r"/api/condition-orders/(\d+)", path)
            if m_cond_del:
                removed = ctx.db.delete_condition_order(int(m_cond_del.group(1)))
                self._send_json(
                    {
                        "ok": removed,
                        "message": "已删除该条条件单" if removed else "该条件单已进入执行/在途状态或不存在，无法直接删除",
                    },
                    status=(200 if removed else 409),
                )
                return
            m_hdel = re.fullmatch(r"/api/holdings/(\d+)", path)
            if m_hdel:
                removed = ctx.db.delete_holding(int(m_hdel.group(1)))
                self._send_json({"ok": removed, "message": "已删除该持仓记录"})
                return
            m_rule_del = re.fullmatch(r"/api/rules/(\d+)", path)
            if m_rule_del:
                removed = ctx.db.delete_custom_rule(int(m_rule_del.group(1)))
                self._send_json({"ok": removed, "message": "已删除自定义规则" if removed else "未找到该规则"})
                return
            m_plan = re.fullmatch(r"/api/plans/(\d+)", path)
            if m_plan:
                removed = ctx.db.delete_operation_plan(int(m_plan.group(1)))
                self._send_json({"ok": True, "removed": removed, "message": "已删除该条作战计划"})
                return
            m_rec = re.fullmatch(r"/api/recommend/track/(\d+)", path)
            if m_rec:
                removed = ctx.db.delete_recommendation(int(m_rec.group(1)))
                self._send_json({"ok": True, "removed": removed, "message": "已移除该条推荐记录"})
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


def create_server(host: str = "127.0.0.1", port: int = 8765, db: Database | None = None) -> ThreadingHTTPServer:
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("出于安全考虑，Stock Pilot 仅允许绑定回环地址 127.0.0.1")
    database = db or Database()
    ctx = AppContext(database)
    handler = make_handler(ctx, WEB_DIR)
    server = LocalServer((host, port), handler)
    server.daemon_threads = True
    return server
