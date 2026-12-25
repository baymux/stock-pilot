"""本地资料目录、可回溯筛选和公共行情适配器。面向浏览器的读取不调用模型。"""
from collections import defaultdict
from datetime import date, datetime
from urllib.parse import urlencode
from . import radar, tape, advice, schedules, execution_book as book, order_report, llm, market_snapshot
from . import datasources, news_review, calendar_cn as cal, profiles

PRESETS={
    "budget":("我的预算够一手","含费最低金额 ≤ 实盘账户可用额度",1),
    "volume":("今天量比平时大","本日累计股数 / 前五交易日同刻中位数 ≥ 阈值",1.2),
    "board":("板块中有超过 10 只收盘涨停","日终同一涨停原因去重股数 > 阈值",10),
    "mean":("回到均线附近，先观察","收盘价偏离前 20 日均线的绝对值 ≤ 阈值 %",2),
    "breakout":("突破后回落但未破位","前收高于此前 20 日最高，现收不低于突破线且回落幅度 ≥ 阈值 %",1),
}
SITES=[("交易所公告","https://www.sse.com.cn/"),("深交所","https://www.szse.cn/"),
       ("巨潮资讯","https://www.cninfo.com.cn/"),("中金所","https://www.cffex.com.cn/")]
TEMPLATES={"stock_diagnosis":"先列出证据编号、反证和缺失项。说明不操作条件，不给交易指令。",
           "holding_coach":"按持仓、费用、触发条件和风险逐项复盘。缺价请标注待核实。",
           "strategy_pick":"解释每个候选的门槛与不足，不强行选股，不覆盖硬风控。"}
SOURCES={"limit","M01","M04","M11","M19","M05","M07","M08","M09","M10","M13","M14","M16"}


def sector_feed(db,topic):
    fs="m:90 t:"+("2" if topic=="M09" else "3")
    batch={}
    total=None
    for page in range(1,31):
        data=radar._read("https://push2.eastmoney.com/api/qt/clist/get?"+urlencode(
            dict(pn=page,pz=100,po=0,np=1,fltt=2,invt=2,fid="f12",fs=fs,fields="f12,f14,f62,f124")))["data"]
        if total is None:
            total=int(data["total"])
        if total!=int(data["total"]) or not data["diff"]:
            raise ValueError("板块总数变化或缺页")
        for x in data["diff"]:
            if x["f12"] in batch:
                raise ValueError("板块重复")
            batch[x["f12"]]=x
        if len(batch)>=total:
            break
    if len(batch)!=total:
        raise ValueError("板块缺页")
    now=tape.stamp()
    rows=[]
    for x in batch.values():
        if type(x.get("f62")) not in (int,float):
            continue
        at=datetime.fromtimestamp(x["f124"],cal.CN_TZ).strftime(tape.CLOCK) if type(x.get("f124"))==int and x["f124"]>0 else None
        if not at or at[:10]!=radar.trade_day(cal.now_cn()) or at>now:
            raise ValueError("板块时刻缺失、未来或跨日")
        rows.append(dict(code=x["f12"],name=x["f14"],net=x["f62"],unit="元",source="东方财富 f62",
                         at=at,source_time=at,observed=now,day=radar.trade_day(cal.now_cn())))
    return rows


def fetch(db,topic,code=""):
    from .flow_board import sample
    if topic in ("M08","M09","M10"):
        try:
            rows=primary(db,topic,code)
            if rows:
                return rows
        except radar.ERRORS as exc:
            if getattr(exc,"code",None) in (401,403,429):
                raise
        return sample(topic)
    if topic!="M07":
        return primary(db,topic,code)
    # 行业主源缺失时仅计算可核对的涨停池交集，不能替代全行业或触发交易。
    try:
        rows=primary(db,topic,code)
        if rows:
            return rows
    except radar.ERRORS as exc:
        if getattr(exc,"code",None) in (401,403,429):
            raise
    day=radar.trade_day(cal.now_cn())
    snapshot=radar.pool(db,day)
    cache=db.get_kline_cache("market_snapshot:complete:v1:ashare")
    attempt=db.get_kline_cache("market_snapshot:last_attempt:v1:ashare")
    excluded=set(attempt[0].get("conflicts",{})) if attempt else set()
    prior=bool(attempt and not attempt[0].get("complete"))
    stocks={r["code"]:r for r in cache[0]["rows"] if r.get("price_date")==day and r["code"] not in excluded} if cache else {}
    grouped=defaultdict(list)
    for item in snapshot.get("rows",[]):
        r=stocks.get(item["code"])
        if r and item.get("industry") and r.get("pct") is not None:
            grouped[item["industry"]].append(dict(code=r["code"],name=r["name"],pct=r["pct"],sealed=True))
    if not grouped:
        raise ValueError("当前行情缺少行业分类，等待行业源恢复")
    origin="涨停池与同日行情交集"
    if prior:
        origin+=f" · 最新批次未通过核验，使用同日上次完整批次，排除 {len(excluded)} 只冲突标的，仅回看"
    return [dict(name=k,members=v,system="东财行业 · 仅涨停池",source=origin,
                 at=max(cache[0]["meta"]["finished_at"],snapshot["fetched"]),partial=True) for k,v in grouped.items()]


def primary(db,topic,code=""):
    if topic in ("M04","M11","M19","limit"):
        from . import public_reports as public
        return {"M04":public.indices,"M11":public.billboard,"M19":public.margin,"limit":public.touches}[topic]()
    if topic in ("M09","M10"):
        return sector_feed(db,topic)
    if topic in ("M07","M08"):
        r=market_snapshot.fetch_market_snapshot(db,scope="ashare",ttl_sec=180 if schedules.market_open(cal.now_cn()) else 7200)
        if not r["ok"] or not r["meta"]["complete"] or r.get("using_last_complete"):
            raise ValueError("全市场行情未齐")
        rows=r["rows"]
        if topic=="M08":
            return [dict(code=x["code"],name=x["name"],net=x["net"],unit="元",total=len(rows),
                         at=x["market_time"],source="东方财富 f62") for x in rows if x.get("net") is not None and x.get("market_time")]
        industries=defaultdict(list)
        for x in rows:
            if x.get("industry") and x.get("pct") is not None:
                industries[x["industry"]].append(dict(code=x["code"],name=x["name"],pct=x["pct"]))
        return [dict(name=k,members=v,system="东财行业",source="东方财富 f100",at=r["meta"]["finished_at"]) for k,v in industries.items()]
    if topic=="M01":
        return [dict(title=x["title"],source=x.get("source_label","东财快讯"),at=x["time"][:19],
                     codes=x.get("codes") or ["待核实"],sector=x.get("sector") or "待核实",summary=x.get("summary",""))
                for x in news_review.fetch_market_news(db) if len(x.get("time",""))>=19]
    if topic=="M05":
        strip=radar.market_strip(db)["items"]
        rows=[dict(name=x["name"],code=x["symbol"],points=x["points"],at=x["market_time"],
                   source="腾讯指数"+(" · 缓存收盘" if x.get("cached_close") else ""))
              for x in strip if x.get("points") and not x.get("error")]
        if not rows:
            raise ValueError(next((x["error"] for x in strip if x.get("error")),"指数分时缺失"))
        return rows
    if topic=="M16":
        r=news_review.fetch_hot_stocks(db)
        if r.get("source")!="eastmoney_rank" or not r.get("fetched_at"):
            raise ValueError("人气榜缺失，成交额排名不可替代")
        return [dict(code=x["code"],name=x["name"],heat=-x["rank"],pct=x["pct"],at=r["fetched_at"],source="热榜名次取负 · 采集时刻")
                for x in r["items"] if x.get("pct") is not None and x.get("rank")]
    if not radar.re.fullmatch(r"[036]\d{5}",code):
        raise ValueError("请指定六位股票代码")
    if topic=="M13":
        return [dict(title=x["title"],source="东财研报",code=code,agency=x["org_name"],url=x["url"],
                     rating=x["rating"] or "未评级",at=x["publish_date"]+" 00:00:00",precision="日期")
                for x in datasources.fetch_eastmoney_reports(db,code,strict=True) if x.get("url")]
    if topic=="M14":
        return [dict(title=x["title"],source="东财公告",code=code,url=x["url"],category="、".join(x["risk_hits"]) or "一般",
                     at=x["date"]+" 00:00:00",precision="日期",event_id=x["id"])
                for x in datasources.fetch_eastmoney_announcements(db,code,raise_on_error=True)]
    raise ValueError("此源需本地导入")


def refresh(db,topic,code=""):
    if topic not in SOURCES:
        raise ValueError("未启用此源")
    key="feed:"+topic+(":"+code if topic in ("M13","M14") else "")
    state=radar._cached(db,"research:v3:"+topic+":"+code,60,lambda:dict(rows=fetch(db,topic,code)))
    if state.get("error"):
        db.save_state(key,dict(state="failed",at=tape.stamp(),reason=state["error"]))
        raise ValueError(state["error"]+"，保留上次资料")
    rows=state["value"]["rows"]
    if not rows:
        db.save_state(key,dict(state="empty",at=tape.stamp()))
        return dict(count=0)
    receipt=tape.ingest(db,topic,rows)
    db.save_state(key,dict(at=state["attempt"],count=len(rows),state="partial" if rows[0].get("partial") else "ok",
                           source=("东方财富 · 收盘涨停池和炸板池" if topic=="limit" else rows[0]["source"]),
                           reason=rows[0].get("exclusions",""),pages=rows[0].get("pages")))
    return receipt


def quick(db,key,value):
    if key not in PRESETS or type(value) not in (int,float) or not 0<=value<=1000000:
        raise ValueError("请核对预设和阈值")
    run=db.read_state("advice:latest")
    data=db.read_state("radar:last")
    rows=[]
    for r in run.get("rows",[]):
        code=r["code"]
        metric=None
        evidence=[]
        failure=""
        if key=="budget" and r["price"]:
            estimate=book.estimate(db,"real",code,r["price"])
            metric=estimate["qty"]//100
            evidence.append(estimate["reason"])
        if key=="volume":
            metric=r.get("ratio")
        if key=="board" and (data.get("pool_at") or "")>=run["day"]+" 15:05:00" and not data.get("pool_error"):
            metric=r["count"]
        if key in ("mean","breakout"):
            hist=db.read_state("signal:"+code)
            if hist.get("day")==run["day"] and hist.get("at","")<=tape.stamp():
                metric=hist.get(key)
                if key=="breakout" and "top" in hist:
                    prev,top,last=hist["previous"],hist["top"],hist["close"]
                    evidence.append(f"前收 {prev:g} · 此前 20 日高 {top:g} · 收盘 {last:g}")
                    if prev<=top:
                        failure="前收未突破"
                    elif last<top:
                        failure="已跌破突破线"
                    elif last>=prev:
                        failure="尚未回落"
                if key=="mean" and "average" in hist:
                    evidence.append(f"收盘 {hist['close']:g} · 前 20 日均价 {hist['average']:g}")
        ok=metric is not None and (metric>value if key=="board" else metric<=value if key=="mean" else metric>=value)
        op=">" if key=="board" else "≤" if key=="mean" else "≥"
        if metric is not None:
            evidence.append(f"实际 {metric:.10g}，要求 {op} {value:g}")
        verdict=failure or ("资料不足" if metric is None else "符合条件" if ok else "未达门槛")
        rows.append(dict(code=code,name=r["name"],metric=metric,ok=bool(ok and not failure),
                         reason=" · ".join([verdict]+evidence),missing=metric is None and not failure))
    result=dict(at=tape.stamp(),id=run.get("id"),day=run.get("day"),key=key,value=value,
                title=PRESETS[key][0],formula=PRESETS[key][1],rows=rows,
                coverage=dict(total=len(rows),missing=sum(bool(x["missing"]) for x in rows)))
    db.record_review("quick",key,result)
    db.save_state("quick:"+key,result)
    return result


def panel(db,topic,day="",account="real",before=0,code=""):
    if topic not in tape.TOPICS or account not in book.BOOKS:
        raise ValueError("未知栏目或账户")
    result=dict(title=tape.TOPICS[topic],feed=db.read_state("feed:"+topic),online=topic in SOURCES,
                fields=tape.FIELDS.get(topic,""),rows=[])
    if topic in tape.FIELDS:
        rows=tape.catalogue(db,topic,day)
        if topic in ("M11","limit") and not day and rows:
            latest=max(r["at"][:10] for r in rows)
            rows=[r for r in rows if r["at"][:10]==latest]
        if topic in ("M13","M14") and code:
            if not radar.re.fullmatch(r"[036]\d{5}",code):
                raise ValueError("请输入六位沪深股票代码")
            result["feed"]=db.read_state("feed:"+topic+":"+code)
            rows=[r for r in rows if r["code"]==code]
        if topic in ("M08","M09","M10") and any(r.get("partial") for r in rows):
            newest=max(r["at"] for r in rows)
            rows=[r for r in rows if r["at"]==newest]
        if topic in ("M08","M09","M10"):
            rows.sort(key=lambda r:(r["net"] is None,-(r["net"] or 0)))
        if topic=="M07":
            if rows:
                # 同一来源体系只展示该批次，避免已移出的行业残留。
                latest={}
                for r in rows:
                    if r.get("partial"):
                        latest[r["system"]]=max(latest.get(r["system"],""),r["at"])
                rows=[r for r in rows if not r.get("partial") or r["at"]==latest[r["system"]]]
            rows.sort(key=lambda r:-r["median"])
        if topic=="M08":
            result["watch"]=[w["code"] for w in db.list_watchlist()]
        if topic=="R03":
            result["muted"]=db.read_state("muted").get("codes",[])
            by_day={}
            for event in rows:
                d=event["at"][:10]
                if d not in by_day:
                    by_day[d]=db.read_state("radar:pool:"+d).get("value",{})
                pool=by_day[d]
                linked=[r for r in pool.get("rows",[]) if r["code"] in event["codes"]]
                event["sectors"]=sorted({r["industry"] for r in linked if r.get("industry")})
                event["concepts"]=sorted({tag for r in linked for tag in r.get("concepts",[])})
                event["linked_at"]=pool.get("fetched")
        result["rows"]=rows
    if topic=="R05":
        d=day or radar.trade_day(cal.now_cn())
        pool=radar.pool(db,d)
        result["rows"]=[dict(x,at=d+" "+x["time"],source="同花顺涨停池 · 东财交叉核对",
                             detail=(str(x["height"])+" 板" if x["height"] else "高度待核")+" · "+"、".join(x["concepts"])) for x in pool["rows"]]
        result["feed"]=dict(at=pool.get("fetched"),state="failed" if pool["error"] else "ok",reason=pool["error"])
    if topic=="M18":
        result["rows"]=[dict(name=k,url=u,source="外部网站 · 可用性未检测") for k,u in SITES]
    if topic in ("R06","R07"):
        current=llm.get_effective_prompts(db)
        result["rows"]=[dict(name=k,text=v,active=current[k],source="本机内置",permission="仅生成解释，不授予工具权限",
                             fee="预览免费，调用模型按供应商计费") for k,v in TEMPLATES.items()]
        result["history"]=db.reviews("templates",10)
    if topic=="R08":
        result["rows"]=db.reviews("private_question",30)
    if topic=="R16":
        result["rows"]=db.reviews("knowledge:"+account,100)
        result["citations"]=db.reviews("citations:"+account,100)
    if topic in ("R14","R15"):
        result["rows"]=[dict(name="MCP 外部连接" if topic=="R14" else "本地行情研究",source="Stock Pilot",
            version=advice.VERSION,permission="只读 · 禁止委托、配置和交易模式变更",state="未启用外部连接",
            history="初版内置，未加载第三方代码")]
    kinds={"R01":"diagnosis","R02":"advice","R09":"quick","R10":"quick","R11":"job","R12":"receipt","R13":"auto_plan"}
    if topic in kinds:
        types=[kinds[topic]]+(["screen_query"] if topic=="R10" else [])
        page=db.review_page(types,before,31)
        result["rows"]=page[:30]
        result["before"]=page[29]["id"] if len(page)>30 else None
        if topic=="R02":
            for version in result["rows"]:
                run=version["payload"]
                with db.transaction():
                    plans=db._conn.execute("SELECT payload FROM review_journal WHERE kind='auto_plan' AND ref=?",
                                           (version["ref"],)).fetchall()
                import json
                related=[json.loads(r[0]) for r in plans]
                progress={r["code"]:db.plan_progress(r["plan_id"])["qty"] for r in related}
                version["outcomes"]=[dict(code=r["code"],status="未关联计划" if r["code"] not in progress else
                    f"已回填 {progress[r['code']]} 股" if progress[r["code"]] else "未成交或尚未回填")
                    for r in run.get("rows",[])]
        if topic=="R01" and result["rows"]:
            logs=db.real_journal(-1)["logs"]
            for x in result["rows"]:
                a=x["payload"]
                x["results"]=[{k:l.get(k) for k in ("id","plan_id","filled_at","qty","price","fee","action","net_pnl")}
                              for l in logs if l["code"]==x["ref"] and l.get("filled_at") and l["filled_at"]>=a.get("at",x["created_at"])]
    return result


def get(ctx,path,params):
    db=ctx.db
    day=params.get("day","")
    if day:
        date.fromisoformat(day)
    code=params.get("code","")
    if path=="/api/advice/today":
        return advice.today(db,params.get("id",""))
    if path=="/api/studio":
        return dict(topics=tape.TOPICS,presets=tape_as_presets(db),contract=book.CONTRACT,
                    limits={k:db.read_state("limits:"+k) or None for k in book.BOOKS},defaults=book.DEFAULT,
                    history=db.reviews("limits",10),orders=list(db.read_state("real:intents").values()),
                    events=db.reviews("receipt",30),jobs=db.reviews("schedule",10))
    if path=="/api/studio/panel":
        return panel(db,params.get("topic"),day,params.get("account","real"),int(params.get("before",0)),code)
    if path=="/api/studio/tape":
        day=day or radar.trade_day(cal.now_cn())
        q=db.read_state("minutes:"+code+":"+day)
        result=tape.bars(q.get("points",[]),int(params.get("period",5)))
        return dict(result,clock=q.get("same_clock"),day=day,at=q.get("market_time"),
                    events=[x for x in tape.catalogue(db,"R03",day) if code in x["codes"]],
                    flows=sorted(tape.read(db,"M08",day,key=code,limit=40)+
                                 tape.read(db,"M08",day,key="sample:"+code,limit=40),
                                 key=lambda row:row["at"],reverse=True)[:40])
    if path=="/api/studio/report":
        return order_report.report(db,day or radar.trade_day(cal.now_cn()))
    if path=="/api/jobs/history":
        return dict(rows=[r for r in db.reviews("job",-1) if (not day or r["payload"]["at"][:10]==day)
                and (not params.get("job") or r["ref"]==params["job"])
                and (not params.get("state") or r["payload"]["state"]==params["state"])][:500])
    if path=="/api/studio/revisions":
        topic=params.get("topic")
        if topic not in tape.FIELDS:
            raise ValueError("未知资料")
        return dict(rows=tape.read(db,topic,day,key=params.get("subject",""),limit=100))
    if path=="/api/studio/signals":
        history=db.read_state("technical:"+code)
        return dict(result=history,quick=db.read_state("signal:"+code))
    raise ValueError("找不到栏目")


def tape_as_presets(db):
    return {k:[name,formula,db.read_state("quick:"+k).get("value",value)] for k,(name,formula,value) in PRESETS.items()}


def post(ctx,path,b):
    db=ctx.db
    topic=b.get("topic")
    if path=="/api/receipts/import":
        return book.receipt(ctx,b)
    if path=="/api/plans/preview":
        return book.estimate(db,b["account"],b["code"],float(b["price"]),float(b["stop"]) if b.get("stop") else None,
                             book.validate_limits(b["limits"]) if "limits" in b else None)
    if path=="/api/studio/quick":
        return quick(db,b["key"],b["value"])
    if path=="/api/studio/refresh":
        return refresh(db,topic,b.get("code",""))
    if b.get("confirmed") is not True:
        raise ValueError("请先确认本次本地写入")
    if path=="/api/studio/limits":
        return book.configure(db,b["account"],b["limits"])
    if path=="/api/studio/import":
        try:
            receipt=tape.ingest(db,topic,b["rows"])
        except (ValueError,TypeError,KeyError,OverflowError):
            if topic in tape.FIELDS:
                db.save_state("feed:"+topic,dict(state="failed",at=tape.stamp()))
            raise
        if topic=="M14" and (data:=db.read_state("radar:last")):
            advice.publish(db,dict(data,at=tape.stamp()))
        return receipt
    if path=="/api/studio/mute":
        code=b["code"]
        with db.transaction(immediate=True):
            muted=set(db.read_state("muted").get("codes",[]))
            muted.symmetric_difference_update([code])
            db.save_state("muted",dict(codes=sorted(muted)))
        return dict(muted=sorted(muted))
    if path=="/api/studio/prompt" and b["key"] in TEMPLATES:
        key=b["key"]
        text=b["text"]
        if not isinstance(text,str) or not 0<len(text.strip())<=12000:
            raise ValueError("请检查模板内容")
        with db.transaction(immediate=True):
            current=llm.get_effective_prompts(db)
            if current[key]!=b["expected"]:
                raise ValueError("模板版本已变化，请刷新")
            db.record_review("templates",key,dict(before=current[key],after=text))
            db.save_llm_config(dict(prompts={**db.get_llm_config().get("prompts",{}),key:text}))
        return dict(saved=True)
    if path=="/api/studio/cite":
        account=b["account"]
        if account not in book.BOOKS:
            raise ValueError("未选择本地账户")
        with db.transaction(immediate=True):
            run=db.read_state("advice:latest")
            stock=next((r for r in run.get("rows",[]) if r["code"]==b["code"]),None)
            source=next((r for r in db.reviews("knowledge:"+account,100) if r["id"]==b["document"]),None)
            if not source or not stock:
                raise ValueError("请选择本账户资料和最新观察中的股票")
            doc=source["payload"]
            n=b["paragraph"]
            if (type(n)!=int or not 1<=n<=len(doc["paragraphs"]) or not doc["paragraphs"][n-1].strip()
                    or doc["day"]>run["day"] or doc.get("seen",source["created_at"])>run["at"]):
                raise ValueError("该段在观察时点无效或尚不可见")
            ref=dict(document=source["id"],day=doc["day"],source=doc["source"],paragraph=n,
                     text=doc["paragraphs"][n-1],code=b["code"],observation=run["id"],
                     at=run["at"],score=stock["score"],reason=stock["reason"])
            db.record_review("citations:"+account,run["id"],ref)
            return dict(citation=ref)
    if path=="/api/studio/note" and topic in ("R08","R16") and b["account"] in book.BOOKS:
        text=b["text"]
        if not isinstance(text,str) or not 0<len(text.strip())<=30000:
            raise ValueError("内容为空或过长")
        date.fromisoformat(b["day"])
        record=dict(day=b["day"],seen=tape.stamp(),source=str(b["source"])[:120],paragraphs=text.strip().splitlines())
        db.record_review("knowledge:"+b["account"] if topic=="R16" else "private_question",profiles.fingerprint(record),record)
        return dict(saved=True)
    raise ValueError("不支持此操作")
