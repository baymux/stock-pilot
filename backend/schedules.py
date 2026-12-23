"""定时任务的持久化策略、抢占与最近执行记录。无后台任务依赖浏览器计时器。"""
from . import calendar_cn as cal

# key, label, enabled field, period field, minimum, default
JOBS = {
    "watch": ("自选报价刷新", "watch_enabled", "watch_interval_sec", 30, 60),
    "analysis": ("自选日线分析", "analysis_enabled", "analysis_interval_sec", 120, 600),
    "monitor": ("持仓风险检查", "monitor_enabled", "monitor_interval_sec", 60, 180),
    "conditions": ("模拟条件单检查", "auto_pilot_enabled", "condition_interval_sec", 15, 30),
    "strategy": ("模拟选股与买卖", "auto_pilot_enabled", "auto_interval_sec", 60, 300),
    "recap": ("收盘自动复盘", "recap_enabled", "recap_interval_sec", 300, 1800),
}


def market_open(t):
    return cal.is_trading_day(t.date()) and ("09:30" <= t.strftime("%H:%M") < "11:30"
                                            or "13:00" <= t.strftime("%H:%M") < "15:00")


def policy(cfg, key, t):
    title, switch, field, minimum, default = JOBS[key]
    enabled = bool(cfg.get(switch, switch in ("monitor_enabled", "recap_enabled", "watch_enabled")))
    interval = max(minimum, int(cfg.get(field) or default))
    paper = key in ("strategy", "conditions")
    state = "waiting"
    if paper and cfg.get("emergency_stop"):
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
    elif not market_open(t):
        state = "closed"
    return dict(key=key, title=title, enabled=enabled, interval=interval, minimum=minimum,
                switch=switch, field=field, state=state)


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
    if fields.keys() - values.keys():
        raise ValueError("请在模拟盘单独暂停或恢复托管")
    db.save_risk_config(values)


def claim(db, key, now):
    # 先在同一写事务内占用周期，重启或两个消费者不能重复领取。
    with db.transaction(immediate=True):
        job = policy(db.get_risk_config(), key, now)
        if job["state"] != "waiting":
            return False
        state = db.read_state("timer:" + key)
        elapsed = now.timestamp() - state.get("started", 0)
        if elapsed < job["interval"] and state.get("day") == str(now.date()):
            return False
        db.save_state("timer:" + key, dict(started=now.timestamp(), day=str(now.date())))
        return True


def finish(db, key, state, note, actions=None):
    with db.transaction(immediate=True):
        history = db.read_state("runs:" + key).get("rows", [])
        item = dict(at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"), state=state, note=note[:300])
        if actions:
            item["actions"] = [{k: str(a.get(k, ""))[:180] for k in ("code", "name", "event", "detail")}
                               for a in actions[:40]]
        db.save_state("runs:" + key, {"rows": [item] + history[:29]})


def status(db):
    now = cal.now_cn()
    cfg = db.get_risk_config()
    jobs = []
    for key in JOBS:
        job = policy(cfg, key, now)
        job["runs"] = db.read_state("runs:" + key).get("rows", [])
        jobs.append(job)
    return dict(jobs=jobs, market=cal.get_trading_phase(now), strategy=cfg.get("auto_strategy"))


def run_local(ctx, key):
    from . import market, recap
    db = ctx.db
    if key == "monitor":
        r = ctx.monitor.run_checkup(push_webhook=bool(db.get_datasource_config().get("notify_enabled")),
                                    only_new_alerts=True)
        return not r["failed_holdings"], r["summary_text"].splitlines()[0]
    if key == "recap":
        r = recap.refresh(db)
        return not r["unpriced"], f'复盘 {len(r["rows"])} 只，缺价或旧价 {r["unpriced"]} 只'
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
                results.append(code + " " + a["decision"]["badge"])
        except (RuntimeError, ValueError, OSError):
            continue
    return len(results) == len(codes), f"有效分析 {len(results)}/{len(codes)} · " + "，".join(results)


def local_tick(ctx, key):
    if claim(ctx.db, key, cal.now_cn()):
        try:
            ok, note = run_local(ctx, key)
            finish(ctx.db, key, "ok" if ok else "failed", note)
        except Exception as exc:
            finish(ctx.db, key, "failed", type(exc).__name__)
            return type(exc).__name__
    return ""
