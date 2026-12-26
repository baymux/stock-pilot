"""后台分类选股。只发布研究快照，主模拟盘仍独立重验，不生成实盘委托。"""
import re
import threading
from uuid import uuid4

from . import calendar_cn as cal, pool_rules as rules, selection_prompts as prompts, selection_synthesis as synthesis
from .recommender import screen_recommendations

DEFAULT = dict(enabled=True, times=["09:40","10:45","13:20","14:40","15:35"],
               ai=False, synthesis_enabled=False, groups=list(rules.LABELS), prompt_styles=dict(prompts.DEFAULT_STYLES))
CONFIG = "selection:config"
LATEST = "selection:latest"
PRUNED = "selection:pruned"
TICKET = "selection:ticket"


def get_pruned(db) -> dict:
    raw = db.read_state(PRUNED) or {}
    items = raw.get("items") or {}
    return items if isinstance(items, dict) else {}


def mark_pruned(db, items: list[dict]) -> int:
    """将复核不通过的标的移出统一选股池与推荐记录（留其精华）。"""
    if not items:
        return 0
    now_s = stamp(cal.now_cn())
    with db.transaction(immediate=True):
        cur = get_pruned(db)
        codes = []
        for x in items:
            c = str(x.get("code") or "").strip()
            if not c:
                continue
            codes.append(c)
            cur[c] = dict(
                code=c,
                name=str(x.get("name") or c),
                reason=str(x.get("reason") or "未通过复核")[:120],
                at=now_s,
            )
        db.save_state(PRUNED, dict(items=cur, updated_at=now_s))
        latest = db.read_state(LATEST)
        if latest and latest.get("rows"):
            latest["rows"] = [r for r in latest["rows"] if str(r.get("code") or "") not in set(codes)]
            db.save_state(LATEST, latest)
        try:
            for x in items:
                c = str(x.get("code") or "").strip()
                if c:
                    db.prune_prompt_stock_picks([c], str(x.get("reason") or "未通过复核"))
        except Exception:
            pass
    return len(codes)


def clear_pruned(db) -> int:
    cur = get_pruned(db)
    n = len(cur)
    db.save_state(PRUNED, dict(items={}, updated_at=stamp(cal.now_cn())))
    try:
        db.restore_pruned_picks()
    except Exception:
        pass
    return n
HISTORY = "selection:history"
LEGACY_REVIEW = "selection:legacy_review"


def stamp(now):
    return now.strftime("%Y-%m-%d %H:%M:%S")


def settings(db):
    cfg = {**DEFAULT, **db.read_state(CONFIG)}
    cfg["prompt_styles"] = {**prompts.DEFAULT_STYLES, **cfg["prompt_styles"]}
    return cfg


def configure(db, body):
    optional = {"prompt_styles", "synthesis_enabled"}
    if (not isinstance(body, dict) or set(body) - optional != set(DEFAULT) - optional
            or any(type(body.get(k, False)) != bool for k in ("enabled","ai","synthesis_enabled"))):
        raise ValueError("请核对定时和模型开关")
    styles = body.get("prompt_styles", {})
    if not isinstance(styles, dict) or any(k not in prompts.DEFAULT_STYLES or
            not isinstance(v, str) or v not in prompts.STYLES for k,v in styles.items()):
        raise ValueError("只可为选股提示词配置有效风格")
    ts, groups = body["times"], body["groups"]
    if not isinstance(ts,list) or not 1 <= len(ts) <= 10 or any(
            not isinstance(t,str) or not re.fullmatch(r"[0-2]\d:[0-5]\d", t) or
            not ("09:30" <= t < "11:30" or "13:00" <= t < "14:57" or "15:05" <= t <= "22:00")
            for t in ts) or len(set(ts)) != len(ts):
        raise ValueError("请填 1 到 10 个不同时间，可选 09:30–11:29、13:00–14:56 或 15:05–22:00")
    if not isinstance(groups,list) or not groups or any(not isinstance(k,str) or k not in rules.LABELS for k in groups):
        raise ValueError("至少启用一类有效规则")
    with db.transaction(immediate=True):
        previous = settings(db)
        cfg = dict(body, times=sorted(ts),groups=list(dict.fromkeys(groups)),
                   synthesis_enabled=body.get("synthesis_enabled", previous["synthesis_enabled"]),
                   prompt_styles={**previous["prompt_styles"], **styles})
        db.save_state(CONFIG,cfg)
        db.record_review("schedule","selection",cfg)


def next_slot(cfg, now):
    if not cfg["enabled"]:
        return "已暂停"
    day=now.date()
    for _ in range(2):
        if not day or not cal.is_calendar_known(day):
            return "待更新交易日历"
        if cal.is_trading_day(day):
            for t in cfg["times"]:
                if f"{day} {t}" > stamp(now)[:16]:
                    return f"{day} {t}"
        day=cal.next_trading_day(day)
    return "待更新交易日历"


def running(ticket,now):
    return bool(ticket.get("token") and now.timestamp() < ticket["expires"])


def claim(db, now, manual):
    from .selection_manual import busy
    with db.transaction(immediate=True):
        cfg=settings(db)
        old=db.read_state(TICKET)
        if running(old,now) or busy(db,now):
            if manual:
                raise ValueError("已有一轮正在运行")
            return
        if db.get_risk_config().get("emergency_stop"):
            if manual:
                raise ValueError("急停中，暂不启动新筛选")
            return
        slot="手动"
        last=old.get("last","")
        if not manual:
            if not cfg["enabled"] or not cal.is_calendar_known(now.date()) or not cal.is_trading_day(now.date()):
                return
            # 错过时间只在同一时段补最近一次，绝不以收盘价补作早盘。
            hm=stamp(now)[11:16]
            period=next((lo for lo,hi in (("09:30","11:30"),("13:00","14:57"),("15:05","22:31")) if lo<=hm<hi),None)
            due=[t for t in cfg["times"] if period and period<=t<=hm]
            if not due:
                return
            slot=f"{now.date()} {due[-1]}"
            if slot<=last:
                return
            last=slot
        if old.get("synthesizing"):
            # 进程中断且租约过期。保留已完成的研究和账本，不补调模型、不重放成交。
            previous = db.read_state(LATEST)
            history = db.read_state(HISTORY).get("rows", [])
            if previous.get("synthesis", {}).get("status") == "running":
                synthesis.stop(previous["synthesis"], "综合研判中断，未追加请求")
                db.save_state(LATEST, previous)
                if history and history[0].get("synthesis", {}).get("status") == "running":
                    history[0]["synthesis"] = previous["synthesis"]
                    db.save_state(HISTORY, dict(rows=history))
                    db.record_review("selection",old["token"],history[0])
        ticket=dict(token=uuid4().hex,expires=now.timestamp()+1200,at=stamp(now),last=last,slot=slot)
        db.save_state(TICKET,ticket)
        return ticket,cfg


def value_screen(db, cfg):
    if "value" not in cfg["groups"]:
        return {}
    from .datasources import search_eastmoney_smart_tag
    query = ("非ST，市盈率TTM大于0小于30，连续三年扣非净利润为正，近三年平均ROE大于10%，"
             "连续两年营业收入同比增长率大于0，近三年经营活动产生的现金流量净额，近三年净利润")
    try:
        result = search_eastmoney_smart_tag(db, query, page_size=20)
        return {x["code"]: x for x in result["items"] if x.get("value_info") and
                not x["is_etf"] and "ST" not in x["name"].upper() and "退" not in x["name"]}
    except (ValueError, OSError, TypeError, KeyError, RuntimeError):
        return {}


def collect(db):
    codes={x["code"]:x["name"] for x in db.list_watchlist()}
    if "value" in settings(db)["groups"]:
        for item in db.read_state(LATEST).get("rows", []):
            if item.get("fundamentals") and "value" in item["hits"]:
                codes[item["code"]] = item["name"]
    for event in db.reviews("screen",30):
        for item in event["payload"].get("items",[]):
            codes.setdefault(item["code"],item["name"])
    for item in db.read_state("selection:signals").get("items",[])[-100:]:
        codes[item["code"]]=item["name"]
    for item in db.read_state("advice:latest").get("rows",[]):
        codes[item["code"]]=item["name"]
    for item in db.list_positions():
        codes[item["code"]]=item["name"]
    try:
        for pick in db.list_prompt_stock_picks(limit=60):
            if pick.get("code"):
                codes[pick["code"]] = pick.get("name") or pick["code"]
    except Exception:
        pass
    for ledger in db.read_state("selection:books").get("books",{}).values():
        for code, pos in ledger["positions"].items():
            codes[code]=pos["name"]
    return codes


def assemble(db, data, cfg, now, valuations=None):
    research = valuations is not None
    if valuations is None:
        # 主模拟重新取行情，只复用与本轮行情同日的已核报表。
        valuations = {r["code"]: r["fundamentals"] for r in db.read_state(LATEST).get("rows", [])
                      if r.get("fundamentals")}
    at=stamp(now)
    advice=db.read_state("advice:latest")
    radar={}
    if advice and advice.get("at","")<=at<=advice.get("valid_until","") and advice.get("day")==at[:10]:
        radar={r["code"]:r for r in advice["rows"]}
    mode=data["market_regime"]["mode"]
    ai_pick_map={}
    try:
        for pk in db.list_prompt_stock_picks(limit=80):
            c=str(pk.get("code") or "").strip()
            if not c:
                continue
            ai_pick_map.setdefault(c, []).append(dict(
                prompt_label=str(pk.get("prompt_label") or "AI 选股"),
                model_name=str(pk.get("model_name") or ""),
                recommended_at=str(pk.get("recommended_at") or ""),
                basis=str(pk.get("basis") or "")[:120],
            ))
    except Exception:
        ai_pick_map={}
    rows=[]
    missing=set(data.get("missing",[]))
    active=cfg["groups"]
    counts={k:0 for k in active}
    gaps={k:0 for k in active}
    for x in data["items"]:
        code=x["code"]
        q=x.get("quote_freshness") or {}
        if (q.get("state") not in ("live","closed","historical") or not rules.number(x.get("last_price"))
                or x["last_price"]<=0 or x.get("is_stale") or not x.get("last_bar_date")):
            missing.add(code)
            continue
        facts = valuations.get(code) if "value" in active else None
        if facts and facts["day"] != x["last_bar_date"]:
            facts = None
        info=rules.evaluate(dict(x, fundamentals=facts),mode,radar.get(code,{}),at)
        if research:
            # 未启用分类只保留已经计算出的本地观察证据，供独立复核。不得用于加分。
            info["extra_hits"] = {k:v for k,v in info["hits"].items() if k not in active}
            info["extra_gaps"] = {k:v for k,v in info["gaps"].items() if k not in active}
        if facts:
            info["fundamentals"] = facts
        for field,summary in (("hits",counts),("gaps",gaps)):
            info[field]={k:v for k,v in info[field].items() if k in active}
            for k in info[field]:
                summary[k]+=1
        info["score"]=round(.8*x["score"]+min(15,3*len(info["hits"]))+(5 if info["custom"] else 0),1)
        if info["blocked"] and not info["risk"]:
            info["risk"]=[x.get("badge") or "风险拦截"]
        rows.append(dict(info,code=code,name=x["name"],etf=bool(x["is_etf"]),price=x["last_price"],
                         date=x["last_bar_date"],quote=x.get("market_time",""),state=q["state"],action=x["action"],
                         lot=x["lot_cost"],source=x.get("source"),tags=x.get("pool_tags",[]),
                         ai_picks=ai_pick_map.get(code, [])[:3],
                         reason=(x.get("reasons") or [x.get("headline","")])[0]))
        if research:
            signal = radar.get(code, {})
            rows[-1].update(analysis_evidence=synthesis.analysis_evidence(x, info["hits"], signal, at),
                            volume_evidence=synthesis.volume_evidence(x),
                            signal_conflict=bool(signal.get("conflict") or signal.get("event")),
                            signal_blocked=bool(signal.get("blocks")))
    rows.sort(key=lambda r:(r["blocked"],r["state"]=="historical",-r["score"],r["code"]))
    bench=next((r for r in rows if r["code"]=="510300"),{})
    return dict(at=at,mode=mode,benchmark_live=bench.get("state")=="live" and
                "默认" not in data["market_regime"].get("detail",""),rows=rows,counts=counts,gaps=gaps,missing=sorted(missing),
                scanned=len(data["items"])+len(data.get("missing",[])),
                cap=data["market_regime"].get("max_pos_pct",0))


def execute(ctx,ticket,cfg):
    db=ctx.db
    run=None
    rows = {}
    try:
        extras = collect(db)
        values = value_screen(db, cfg)
        extras.update({code: x["name"] for code, x in values.items()})
        data=screen_recommendations(ctx,style="all",paper_only=True,max_budget=0,research_codes=extras)
        run=assemble(db,data,cfg,cal.now_cn(),{code: x["value_info"] for code, x in values.items()})
        if not run["rows"]:
            raise ValueError("没有有效行情")
        allow_model = (cfg["ai"] and settings(db) == cfg and not db.get_risk_config().get("emergency_stop")
                       and db.read_state(TICKET).get("token") == ticket["token"])
        try:
            prompts.review(db, run, cfg, allow_model)
        except Exception:
            # 提示词故障不能改变原始候选或对照账本的运行条件。
            run["prompts"] = prompts.skipped(cfg, stamp(cal.now_cn()), "提示词复核异常，原始筛选结果已保留")
        try:
            run["synthesis"], rows = synthesis.prepare(run, cfg)
        except Exception:
            run["synthesis"] = dict(at=stamp(cal.now_cn()),status="failed",reason="无法核实综合候选",
                                    prompt=synthesis.PROMPT,total=0,batches=0,results=[],missing=[])
        status="部分缺数" if run["missing"] else "已完成"
    except Exception as exc:
        status="失败 · "+("未取得有效行情" if isinstance(exc,ValueError) else type(exc).__name__)
        run=None
    with db.transaction(immediate=True):
        current=db.read_state(TICKET)
        if current.get("token")!=ticket["token"]:
            return
        if db.get_risk_config().get("emergency_stop") or settings(db)!=cfg:
            run=None
            status="设置已变更或已急停，未发布"
        now=cal.now_cn()
        if run:
            from .pool_tracking import update
            try:
                update(db,run,data,now,ticket)
            except Exception as exc:
                status="对照账本未更新 · "+type(exc).__name__
            previous = db.read_state(LATEST)
            if previous.get("summary") and "prompts" not in previous:
                db.save_state(LEGACY_REVIEW, dict(at=previous.get("at",""), summary=previous["summary"]))
            db.save_state(LATEST,run)
        log=dict(at=stamp(now),slot=ticket["slot"],status=status,size=len(run["rows"]) if run else 0,
                 failed=run["missing"] if run else [],counts=run["counts"] if run else {},
                 prompts=run["prompts"] if run else prompts.skipped(cfg, stamp(now), status))
        if run and run.get("summary"):
            log["summary"] = run["summary"]
        if run:
            log["synthesis"] = run["synthesis"]
        db.save_state(HISTORY,dict(rows=[log]+db.read_state(HISTORY).get("rows",[])[:59]))
        if not run or run["synthesis"]["status"] != "running":
            db.record_review("selection",ticket["token"],log)
            db.save_state(TICKET,dict(last=ticket["last"]))
            return
        db.save_state(TICKET, dict(current, synthesizing=True))

    # 账本和原规则已经发布。模型运行期间不持有数据库事务，结果只更新研究记录。
    def allowed():
        current = db.read_state(TICKET)
        return (current.get("token") == ticket["token"] and running(current,cal.now_cn())
                and settings(db) == cfg and not db.get_risk_config().get("emergency_stop"))

    try:
        synthesis.review(db,run,cfg,rows,allowed)
    except Exception:
        synthesis.stop(run["synthesis"], "综合研判异常，已停止后续批次")
    with db.transaction(immediate=True):
        if db.read_state(TICKET).get("token") != ticket["token"]:
            return
        result = run["synthesis"]
        if not allowed():
            result = dict(result,results=[],missing=[dict(code=c,reason="任务已取消") for c in rows])
            synthesis.stop(result, "设置已变更、已急停或任务过期，未发布综合结论")
        latest = db.read_state(LATEST)
        history = db.read_state(HISTORY).get("rows", [])
        latest["synthesis"] = log["synthesis"] = result
        db.save_state(LATEST,latest)
        db.save_state(HISTORY,dict(rows=[log]+history[1:]))
        db.record_review("selection",ticket["token"],log)
        db.save_state(TICKET,dict(last=ticket["last"]))


def start(ctx):
    task=claim(ctx.db,cal.now_cn(),True)
    threading.Thread(target=execute,args=(ctx,*task),daemon=True,name="ManualSelection").start()


def tick(ctx):
    task=claim(ctx.db,cal.now_cn(),False)
    if task:
        execute(ctx,*task)
    return ""


def view(db):
    from .pool_tracking import timeline
    from .selection_manual import jobs
    cfg=settings(db)
    now=cal.now_cn()
    run=db.read_state(LATEST)
    active=running(db.read_state(TICKET),now)
    past=db.read_state(HISTORY).get("rows",[])
    if not active and run.get("synthesis", {}).get("status") == "running":
        synthesis.stop(run["synthesis"], "综合研判已中断")
        if past and past[0].get("synthesis", {}).get("status") == "running":
            past[0]["synthesis"] = run["synthesis"]
    if run.get("at") and run.get("rows") and "prompts" not in run:
        run = dict(run, legacy=True, prompts=prompts.legacy_results(run))
    if run.get("rows"):
        pruned_map = get_pruned(db)
        if pruned_map:
            run = dict(run, rows=[r for r in run["rows"] if str(r.get("code") or "") not in pruned_map])
        try:
            ai_map = {}
            for pk in db.list_prompt_stock_picks(limit=80):
                c = str(pk.get("code") or "").strip()
                if not c:
                    continue
                ai_map.setdefault(c, []).append(dict(
                    prompt_label=str(pk.get("prompt_label") or "AI 选股"),
                    model_name=str(pk.get("model_name") or ""),
                    recommended_at=str(pk.get("recommended_at") or ""),
                    basis=str(pk.get("basis") or "")[:120],
                ))
            if ai_map:
                run = dict(run, rows=[dict(r, ai_picks=ai_map.get(r["code"], [])[:3]) for r in run["rows"]])
        except Exception:
            pass
    else:
        pruned_map = get_pruned(db)
    risk=db.get_risk_config()
    books=db.read_state("selection:books")
    if books.get("session")!=db.get_account()["session_id"]:
        books={}
    for book in books.get("books",{}).values():
        if "last" not in book and book.get("count") == 0 and not book.get("orders"):
            book["last"] = dict(at=books.get("at",""),filled=0,legacy=True,
                                reason="截至旧快照累计未成交，未记录具体原因")
    return dict(config=cfg,groups=rules.GROUPS,duplicates=rules.DUPLICATES,legacy=rules.LEGACY,
                prompts=prompts.catalog(cfg),styles=prompts.STYLES,legacy_review=db.read_state(LEGACY_REVIEW),
                next=next_slot(cfg,now),running=active,synthesis_limits=synthesis.LIMITS,
                synthesis_prompt=synthesis.PROMPT,prompt_system=prompts.SYSTEM,**jobs(db),
                pruned_count=len(pruned_map),pruned_items=list(pruned_map.values())[:50],
                past=past,run=run,day=str(now.date()),
                limit=risk["auto_max_daily_buys"],used=db.count_today_auto_buys(str(now.date())),
                strategy=risk["auto_strategy"],stopped=bool(risk.get("emergency_stop")),
                timeline=timeline(db,run,now),books=books)
