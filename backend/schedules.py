"""定时任务的持久化策略、抢占与最近执行记录。无后台任务依赖浏览器计时器。"""
import threading
from datetime import datetime, timedelta
from . import calendar_cn as cal
from .profiles import fingerprint


# key, label, enabled field, period field, minimum, default
JOBS = {
    "breadth": ("全市场宽度与个股资金", "breadth_enabled", "breadth_interval_sec", 180, 300),
    "sector": ("行业与概念净额", "sector_enabled", "sector_interval_sec", 60, 60),
    "radar": ("智能盯盘与异动分析", "radar_enabled", "radar_interval_sec", 60, 60),
    "watch_auto": ("自选自动增减", "watch_auto_enabled", "watch_auto_interval_sec", 300, 600),
    "watch": ("自选报价刷新", "watch_enabled", "watch_interval_sec", 30, 60),
    "analysis": ("自选日线分析", "analysis_enabled", "analysis_interval_sec", 120, 600),
    "monitor": ("持仓风险检查", "monitor_enabled", "monitor_interval_sec", 60, 180),
    "conditions": ("模拟条件单检查", "auto_pilot_enabled", "condition_interval_sec", 15, 30),
    "strategy": ("模拟选股与买卖", "auto_pilot_enabled", "auto_interval_sec", 60, 300),
    "recap": ("收盘自动复盘", "recap_enabled", "recap_interval_sec", 300, 1800),
}


def market_open(t):
    return cal.is_trading_day(t.date()) and ("09:30" <= t.strftime("%H:%M") < "11:30"
                                            or "13:00" <= t.strftime("%H:%M") < "14:57")


def radar_open(t):
    # 收盘集合竞价仍采集，不扩大交易授权时段。
    return market_open(t) or (cal.is_trading_day(t.date()) and "14:57" <= t.strftime("%H:%M") < "15:00")


_worker = {}


def radar_heartbeat(now, fault=""):
    global _worker
    _worker = dict(at=now.strftime("%Y-%m-%d %H:%M:%S"), timestamp=now.timestamp(), fault=fault)


def worker_status(now):
    state = _worker
    return dict(state, alive=0 <= now.timestamp()-state.get("timestamp",0) <= 90)


MODULES = [
    ("desk", "行情看板", "盘中行情、资金流与异动采集"),
    ("watch", "自选管理", "自选报价、日线分析与自动增减"),
    ("holdings", "持仓与模拟盘", "持仓风控巡检与模拟盘条件单"),
    ("review", "交易复盘", "盘后汇总与日报冻结"),
]

JOB_META = {
    "breadth": dict(
        module="desk",
        module_label="行情看板",
        what="拉取沪深涨跌家数、涨跌停统计与个股主力资金流快照",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "sector": dict(
        module="desk",
        module_label="行情看板",
        what="刷新行业板块与热门概念主力资金净流入/流出排行",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "radar": dict(
        module="desk",
        module_label="行情看板",
        what="盘中监测大盘、板块与自选异动，15:05 补采收盘分时快照",
        window="交易日 09:30–11:30、13:00–15:00（15:05 补采）",
    ),
    "watch": dict(
        module="watch",
        module_label="自选管理",
        what="批量拉取自选股实时报价并校验时效，写入本地行情缓存",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "analysis": dict(
        module="watch",
        module_label="自选管理",
        what="逐只更新自选股日 K 线技术指标、均线结构与三关红绿灯判定",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "watch_auto": dict(
        module="watch",
        module_label="自选管理",
        what="融合核心池与趋势题材主线龙头，可选 AI 综合复核，自动维护观察自选（保留手动与持仓股，不下单）",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "monitor": dict(
        module="holdings",
        module_label="持仓与模拟盘",
        what="巡检实盘与模拟持仓的止损线、保本位与浮盈减仓信号，按设置推送提醒",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "conditions": dict(
        module="holdings",
        module_label="持仓与模拟盘",
        what="检查模拟盘已激活的条件单触发价，满足时执行模拟撮合",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "strategy": dict(
        module="holdings",
        module_label="持仓与模拟盘",
        what="按模拟托管策略扫描候选池、校验仓位风控并执行模拟开平仓",
        window="交易日 09:30–11:30、13:00–14:57",
    ),
    "recap": dict(
        module="review",
        module_label="交易复盘",
        what="汇总当日成交、费用与盈亏，冻结订单流日报并生成次日核对清单",
        window="交易日 15:05 起",
    ),
}


def policy(cfg, key, t):
    title, switch, field, minimum, default = JOBS[key]
    enabled = bool(cfg.get(switch, False))
    interval = max(minimum, int(cfg.get(field) or default))
    paper = key in ("strategy", "conditions")
    state = "waiting"
    if (paper or key == "watch_auto") and cfg.get("emergency_stop"):
        state = "stopped"
    elif not enabled:
        state = "paused"
    elif paper and cfg.get("broker_mode", "paper") != "paper":
        state = "blocked"
    elif not cal.is_calendar_known(t.date()):
        state = "calendar"
    elif key == "recap":
        if not cal.is_trading_day(t.date()) or t.strftime("%H:%M") < "15:05":
            state = "closed"
    elif not (radar_open(t) if key == "radar" else market_open(t)):
        state = "closed"
    meta = JOB_META.get(key) or {}
    return dict(key=key, title=title, enabled=enabled, interval=interval, minimum=minimum,
                switch=switch, field=field, state=state,
                module=meta.get("module", "other"),
                module_label=meta.get("module_label", "其他"),
                what=meta.get("what", ""),
                window=meta.get("window", "交易日盘中"))


def save(db, fields):
    if not isinstance(fields, dict) or not fields:
        raise ValueError("缺少定时设置")
    values = {}
    for _, switch, field, minimum, _ in JOBS.values():
        if switch in fields and switch != "auto_pilot_enabled":
            if type(fields[switch]) is not bool:
                raise ValueError("启用状态须为开关")
            values[switch] = fields[switch]
        if field in fields:
            if type(fields[field]) is not int or not minimum <= fields[field] <= 86400:
                raise ValueError(f"周期应为 {minimum} 到 86400 秒的整数")
            values[field] = fields[field]
    if "watch_auto_ranked" in fields and type(fields["watch_auto_ranked"]) is bool:
        values["watch_auto_ranked"]=fields["watch_auto_ranked"]
    for bfield in ("watch_auto_ai", "watch_auto_affordable_only", "watch_auto_from_selection"):
        if bfield in fields:
            if type(fields[bfield]) is not bool:
                raise ValueError("自动自选参数须为开关")
            values[bfield] = fields[bfield]
    for field, high in (("watch_rank_enter",100),("watch_rank_exit",200),("watch_auto_limit", 20), ("watch_auto_enter", 99), ("watch_auto_exit", 98)):
        if field in fields:
            if type(fields[field]) is not int or not 1 <= fields[field] <= high:
                raise ValueError(f"自动自选参数须为 1 到 {high} 的整数")
            values[field] = fields[field]
    if fields.keys() - values.keys():
        raise ValueError("请在模拟盘单独暂停或恢复托管")
    with db.transaction(immediate=True):
        old = db.get_risk_config()
        cfg = {**old, **values}
        if cfg["watch_auto_exit"] >= cfg["watch_auto_enter"]:
            raise ValueError("移除分数线必须低于加入分数线")
        if cfg["watch_rank_enter"]>=cfg["watch_rank_exit"]:
            raise ValueError("排名移除线须大于加入线")
        if any(k.startswith(("watch_auto_", "watch_rank_")) and v != old[k] for k, v in values.items()):
            ticket=db.read_state("timer:watch_auto")
            ticket["generation"]=ticket.get("generation",0)+1
            db.save_state("timer:watch_auto",ticket)
            state = db.read_state("watch:auto")
            state.pop("ranked",None)
            for item in state.get("managed", {}).values():
                item["weak"] = 0
            db.save_state("watch:auto", state)
        db.save_risk_config(values)
        db.record_review("schedule","settings",dict(at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            changes={k:[old[k],v] for k,v in values.items() if old[k]!=v}))


def claim(db, key, now, *, running=False):
    # 先在同一写事务内占用周期，重启或两个消费者不能重复领取。
    with db.transaction(immediate=True):
        job = policy(db.get_risk_config(), key, now)
        if job["state"] != "waiting":
            return False
        state = db.read_state("timer:" + key)
        elapsed = now.timestamp() - state.get("started", 0)
        if elapsed < job["interval"] and state.get("day") == str(now.date()):
            return False
        if state.get("started") and state.get("day") == str(now.date()):
            # 领取仍按实际间隔计时。仅诊断漏跑时排除午休，保留午休前后真正的中断。
            pause = now.replace(hour=11, minute=30, second=0, microsecond=0)
            resume = pause.replace(hour=13, minute=0)
            overlap = min(resume.timestamp(), now.timestamp()) - max(pause.timestamp(), state["started"])
            active_elapsed = elapsed - max(0, overlap)
            if active_elapsed > job["interval"] * 2:
                db.record_review("job", key, dict(
                    state="gap", at=now.strftime("%Y-%m-%d %H:%M:%S"),
                    note="任务运行间隔过长，已扣除午休，未补发交易", seconds=int(active_elapsed)))
        if key == "radar" and state.get("pending"):
            finish(db,key,"failed","上轮采集中断，当前轮重新采集，不补发旧提醒")
        ticket = dict(started=now.timestamp(), day=str(now.date()),version=fingerprint(job))
        if key=="radar" and running:
            ticket.update(pending=True, phase="session" if market_open(now) else "auction")
        db.save_state("timer:" + key, ticket)
        return True


def finish(db, key, state, note, actions=None, *, close=False, observation=None):
    with db.transaction(immediate=True):
        history = db.read_state("runs:" + key).get("rows", [])
        item = dict(at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"), state=state, note=note[:300])
        ticket=db.read_state("timer:"+key+(":close" if close else ""))
        if key=="radar":
            item["phase"]="close" if close else ticket.get("phase","session")
            item["attempt"]=ticket.get("count",1) if close else 1
        item.update(duration=round(max(0,cal.now_cn().timestamp()-ticket["started"]),3) if ticket.get("started") else None,
                    version=ticket.get("version"),retry=(item["attempt"]>1 if key=="radar" and close else
                        bool(history and history[0]["state"]=="failed" and history[0].get("phase")!="close")))
        if key=="radar":
            if ticket.get("started"):
                item["started_at"]=datetime.fromtimestamp(ticket["started"],cal.CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
            if observation:
                item["observation"]=observation
            if ticket.pop("pending",False):
                db.save_state("timer:radar",ticket)
        if actions:
            item["actions"] = [{k: str(a.get(k, ""))[:180] for k in ("code", "name", "event", "detail")}
                               for a in actions[:40]]
            if key == "strategy":
                # 展示列表最多 40 条，另存模拟双池完整的逐只原因及补采时点。
                audit = next((a["dual_scan"] for a in actions if a.get("dual_scan")), None)
                if audit:
                    item["dual_scan"] = audit
        db.record_review("job",key,item)
        db.save_state("runs:" + key, {"rows": [item] + history[:29]})


def status(db):
    now = cal.now_cn()
    cfg = db.get_risk_config()
    jobs = []
    for key in JOBS:
        job = policy(cfg, key, now)
        job["runs"] = db.read_state("runs:" + key).get("rows", [])
        job["next"]=next_time(job,db.read_state("timer:"+key),now)
        if key=="radar":
            job["worker"]=worker_status(now)
        jobs.append(job)
    return dict(
        jobs=jobs,
        modules=[dict(key=k, label=lbl, desc=desc) for k, lbl, desc in MODULES],
        market=cal.get_trading_phase(now),
        strategy=cfg.get("auto_strategy"),
        watch_rules={k: cfg[k] for k in (
            "watch_auto_limit",
            "watch_auto_enter",
            "watch_auto_exit",
            "watch_auto_ranked",
            "watch_rank_enter",
            "watch_rank_exit",
            "watch_auto_ai",
            "watch_auto_affordable_only",
            "watch_auto_from_selection",
        )},
    )


def task_logs(db, key: str) -> dict:
    k = str(key or "").strip()
    now = cal.now_cn()
    if k in ("pipeline_auto", "selection_pool"):
        raise ValueError("该模块已精简移除")
    if k not in JOBS:
        raise ValueError(f"未知任务标识：{k}")
    cfg = db.get_risk_config()
    job = policy(cfg, k, now)
    job["next"] = next_time(job, db.read_state("timer:" + k), now)
    runs = db.read_state("runs:" + k).get("rows", [])
    trade_logs = []
    if k in ("conditions", "strategy"):
        try:
            trade_logs = db.list_autotrade_logs(limit=40)
        except Exception:
            trade_logs = []
    return dict(ok=True, task=job, runs=runs, trade_logs=trade_logs)


def trigger_task(ctx, key: str) -> dict:
    k = str(key or "").strip()
    if k in ("pipeline_auto", "selection_pool"):
        raise ValueError("该模块已精简移除")
    if k not in JOBS:
        raise ValueError(f"未知任务标识：{k}")

    def _run_bg():
        try:
            if k == "watch_auto":
                from .auto_watch import scan
                scan(ctx.db, manual=True)
            elif k in ("conditions", "strategy"):
                ctx.autotrade.run_tick(
                    manual=True,
                    check_conditions=(k == "conditions"),
                    run_strategy=(k == "strategy"),
                )
            else:
                local_tick(ctx, k)
        except Exception:
            pass

    threading.Thread(target=_run_bg, name=f"TaskTrigger-{k}", daemon=True).start()
    return dict(ok=True, key=k, message=f"已在后台触发「{JOBS[k][0]}」，稍后点击执行日志查看结果")


def run_local(ctx, key):
    from . import market, recap
    db = ctx.db
    if key in ("breadth","sector"):
        from .research import refresh
        feeds=("M08",) if key=="breadth" else ("M09","M10")
        counts=[refresh(db,topic)["count"] for topic in feeds]
        return all(counts),"有效资金记录 "+" / ".join(map(str,counts))
    if key == "monitor":
        r = ctx.monitor.run_checkup(push_webhook=bool(db.get_datasource_config().get("notify_enabled")),
                                    only_new_alerts=True)
        return not r["failed_holdings"], r["summary_text"].splitlines()[0]
    if key == "recap":
        from .order_report import freeze
        r = recap.refresh(db)
        freeze(db,r["day"])
        from . import radar
        count,total=radar.capture_close(db,r["day"]) if db.get_risk_config().get("radar_enabled",True) else (0,0)
        return not r["unpriced"] and count==total, (f'复盘 {len(r["rows"])} 只，缺价或旧价 {r["unpriced"]} 只'
                + (f" · 收盘分时完整 {count}/{total}" if total else " · 分时归档暂停"))
    codes = [w["code"] for w in db.list_watchlist()]
    if key == "watch":
        rows = market.fetch_tencent_batch_quotes(codes, timeout=5)
        good = {c: q for c, q in rows.items() if market.evaluate_quote_freshness(q)["state"] == "live"}
        if good:
            db.set_kline_cache("scheduled:watch", good)
        return len(good) == len(codes), f"有效报价 {len(good)}/{len(codes)}"
    results = []
    for code in codes:
        if policy(db.get_risk_config(), key, cal.now_cn())["state"] != "waiting":
            return False, "任务已暂停或跨过交易时段"
        try:
            a = ctx.analyze_symbol(code, period="1d", force_refresh=True)
            if a["quote_freshness"]["state"] == "live":
                from .radar import context
                research = context(db, code)
                note = research["analysis"] if research and not research["stale"] else "无近期盯盘快照"
                results.append(code + " " + a["decision"]["badge"] + " · " + note)
        except (RuntimeError, ValueError, OSError):
            continue
    return len(results) == len(codes), f"有效分析 {len(results)}/{len(codes)} · " + "，".join(results)


def radar_close_due(ticket, now):
    """收盘复核单独计次，不消费或推进盘中计时器。"""
    if (now.strftime("%H:%M") < "15:05" or not cal.is_calendar_known(now.date())
            or not cal.is_trading_day(now.date())):
        return False
    if ticket.get("day") != str(now.date()):
        return True
    return (not ticket.get("done") and ticket.get("count", 0)<3
            and now.timestamp()-ticket.get("started",0)>=600)


def claim_radar_close(db, now):
    with db.transaction(immediate=True):
        job = policy(db.get_risk_config(),"radar",now)
        ticket=db.read_state("timer:radar:close")
        if not job["enabled"] or not radar_close_due(ticket,now):
            return False
        count=ticket.get("count",0) if ticket.get("day")==str(now.date()) else 0
        db.save_state("timer:radar:close",dict(day=str(now.date()),started=now.timestamp(),
                                             count=count+1,version=fingerprint(job)))
        return True


_radar_guard=threading.Lock()


def local_tick(ctx,key):
    if key!="radar":
        return _tick(ctx,key)
    return _radar_tick(ctx, phase="session")


def radar_auction_tick(ctx):
    return _radar_tick(ctx, phase="auction")


def radar_close_tick(ctx):
    return _radar_tick(ctx, phase="close")


def _radar_tick(ctx, *, phase):
    if not _radar_guard.acquire(blocking=False):
        return ""
    try:
        return _tick(ctx,"radar",phase=phase)
    finally:
        _radar_guard.release()


def _tick(ctx, key, *, phase="session"):
    now=cal.now_cn()
    close=phase=="close"
    if key=="radar" and not close:
        if phase=="session" and not market_open(now):
            return ""
        if phase=="auction" and (market_open(now) or not radar_open(now)):
            return ""
    claimed=claim_radar_close(ctx.db,now) if close else claim(ctx.db,key,now,running=True)
    if claimed:
        try:
            if key == "radar":
                from .radar import refresh
                result = refresh(ctx.db)
                from .advice import automate
                if (phase=="session" and any(not q["error"] for q in result["quotes"])
                        and market_open(cal.now_cn()) and policy(ctx.db.get_risk_config(),key,cal.now_cn())["state"]=="waiting"):
                    run=ctx.db.read_state("advice:latest")
                    if run.get("at")==result["at"]:
                        automate(ctx,run)
                quotes = result["quotes"]
                actions = [dict(code=q["code"], name=q["name"], event="判断",
                                detail=q["analysis"]+" · "+" · ".join(q["evidence"])) for q in quotes]
                note = result["summary"] + f' · {len(result["events"])} 条异动 · 分时或四档缺口 {len(result["gaps"])} 只'
                obs=result.get("observation") or {}
                if "tiers_count" in obs:
                    note+=f' · 新浪四档 {obs["tiers_count"]}/{len(quotes)} · 独立分时累计仅观察 {obs["minute_net_count"]} 只'
                if obs.get("opening_retried"):
                    note+=f' · 开盘补查 {len(obs["opening_retried"])} 只，仍待首点 {len(obs["opening_pending"])} 只'
                state = "failed" if result["pool_error"] or not any(not q["error"] for q in quotes) else (
                    "partial" if result["gaps"] or result["unverified"] else "ok")
                if phase=="auction":
                    note="收盘集合竞价 · 仅观察 · "+note
                if result["pool_error"]:
                    note+=" · 涨停池 "+result["pool_error"]
                if not close and result["gaps"]:
                    note+=" · 缺口 "+"、".join(result["gaps"][:10])
                if close:
                    note="收盘复核 · "+note+f" · 东财收盘净额 {sum(bool(q.get('daily')) for q in quotes)}/{len(quotes)}"
                    if state=="ok" and any(not q.get("daily") for q in quotes):
                        state="partial"
                    if state!="failed" and not result["gaps"] and all(q.get("daily") for q in quotes):
                        ctx.db.save_state("timer:radar:close",dict(ctx.db.read_state("timer:radar:close"),done=True))
                finish(ctx.db, key, state, note, actions, close=close, observation=result.get("observation"))
                return ""
            if key == "watch_auto":
                from .auto_watch import scan
                scan(ctx.db)
                return ""
            ok, note = run_local(ctx, key)
            finish(ctx.db, key, "ok" if ok else "failed", note)
        except Exception as exc:
            detail=str(exc)[:96] if isinstance(exc,ValueError) and key=="radar" and str(exc).startswith("采集期间") else type(exc).__name__
            finish(ctx.db, key, "failed", "采集或分析失败 · "+detail,close=close)
            return type(exc).__name__
    return ""

def next_time(job,ticket,now):
    if job["state"] not in ("waiting","closed"):
        return ""
    start=now.replace(microsecond=0)
    for i in range(32):
        d=start+timedelta(days=i)
        if not cal.is_calendar_known(d.date()):
            break
        if not cal.is_trading_day(d.date()):
            continue
        windows=[("15:05","23:59")] if job["key"]=="recap" else [("09:30","11:30"),("13:00","15:00" if job["key"]=="radar" else "14:57")]
        for a,b in windows:
            t=max(start,d.replace(hour=int(a[:2]),minute=int(a[3:]),second=0))
            if ticket.get("day")==str(t.date()):
                t+=timedelta(seconds=max(0,ticket["started"]+job["interval"]-t.timestamp()))
            if t.date()==d.date() and t.strftime("%H:%M")<b:
                return t.strftime("%Y-%m-%d %H:%M:%S")
    return ""
