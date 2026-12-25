"""本机只读研究数据。保留版本，不用日线填补分笔，不把外部材料当作工具指令。"""
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median, pstdev

from . import calendar_cn as cal
from .profiles import fingerprint

CLOCK = "%Y-%m-%d %H:%M:%S"
# 分钟结束时间，09:30 的累计量作为竞价基数单独扣除。
TIMES = tuple(f"{n//60:02d}:{n%60:02d}" for base in (570, 780) for n in range(base+1, base+121))
TOPICS = {
    "M01":"市场快讯", "M02":"政策新闻", "M03":"彭博市场", "M04":"全球股指", "M05":"重大指数",
    "M06":"期指多空", "M07":"行业排名", "M08":"个股资金流向", "M09":"板块资金流向", "M10":"概念资金流向",
    "M11":"龙虎榜", "M12":"游资动向", "M13":"个股研报", "M14":"公司公告", "M15":"行业研究",
    "M16":"当前热门", "M17":"美股榜单", "M18":"名站优选", "M19":"融资融券",
    "R01":"AI 分析报告", "R02":"股票推荐记录", "R03":"异动监控", "R04":"通达信异动", "R05":"涨停梯队",
    "R06":"提示词模板", "R07":"提示词广场", "R08":"问答广场", "R09":"形态选股", "R10":"指标选股",
    "R11":"定时任务", "R12":"交易日志", "R13":"每日操作计划", "R14":"MCP 服务", "R15":"技能管理", "R16":"知识库管理",
    "ticks":"逐笔成交", "limit":"触板记录", "fund":"场外基金", "ETF":"ETF 资料",
}
FIELDS = {
    "M01":"title codes sector", "M02":"title issued effective", "M03":"title url language",
    "M04":"name zone session pct", "M05":"name code points", "M06":"contract seats long short change",
    "M07":"name system members", "M08":"code name net unit total", "M09":"code name net unit",
    "M10":"code name net unit", "M11":"code name reason buy sell net", "M12":"code seat basis",
    "M13":"code title rating agency url", "M14":"code title category", "M15":"title sector agency codes etf",
    "M16":"code name heat pct", "M17":"symbol name pct", "M19":"name balance net short finance_day short_day",
    "R03":"title codes detail", "R04":"title codes detail", "ticks":"code name side shares price trade_id sector",
    "limit":"code name status", "fund":"name nav nav_day rule", "ETF":"code name index price shares amount",
}
NUMERIC = set("price shares net amount pct long short change heat balance nav total".split())


def stamp():
    return cal.now_cn().strftime(CLOCK)


def day_before(day):
    d = date.fromisoformat(day) - timedelta(days=1)
    while cal.is_calendar_known(d) and not cal.is_trading_day(d):
        d -= timedelta(days=1)
    return str(d) if cal.is_calendar_known(d) else None


def archive(db, kind, key, at, source, data, seen=None):
    """对相同原始事实去重。同一时点的异值保留，不能按最后写入获胜。"""
    seen = seen or stamp()
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    with db.transaction(immediate=True):
        db._conn.execute("""INSERT OR IGNORE INTO observations(topic,subject,at,seen,source,digest,payload)
                           VALUES (?,?,?,?,?,?,?)""", (kind, key, at, seen, source, fingerprint(data), encoded))
        cnt = int(db._conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
        if cnt > 600:
            db._conn.execute(
                "DELETE FROM observations WHERE id NOT IN (SELECT id FROM observations ORDER BY id DESC LIMIT 500)"
            )


def read(db, kind, day="", cutoff=None, key=None, limit=10000, *, since=None):
    cutoff = cutoff or stamp()
    args = [kind, cutoff, cutoff]
    sql = "SELECT * FROM observations WHERE topic=? AND at<=? AND seen<=?"
    if day:
        date.fromisoformat(day)
        sql += " AND at BETWEEN ? AND ?"
        args += [day, day+" 23:59:59"]
    if since is not None:
        sql += " AND at>=?"
        args.append(since)
    if key is not None:
        sql += " AND subject=?"
        args.append(key)
    with db.transaction():
        rows = db._conn.execute(sql+" ORDER BY at DESC,id DESC LIMIT ?", args+[limit]).fetchall()
    return [dict(json.loads(r["payload"]), at=r["at"], seen=r["seen"], source=r["source"],
                 revision=r["id"], subject=r["subject"]) for r in rows]


def ingest(db, kind, rows):
    if kind=="R04" and rows==[]:
        db.save_state("feed:"+kind,dict(state="empty",count=0,at=stamp()))
        return dict(count=0,future=0)
    if kind not in FIELDS or not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("请按栏目导入 1 至 10000 条有权使用的本地记录")
    now = stamp()
    with db.transaction(immediate=True):
        for item in rows:
            required = ["at", "source"] + FIELDS[kind].split()
            if not isinstance(item, dict) or any(item.get(f) in (None, "", []) for f in required):
                raise ValueError("缺字段，需 "+ "、".join(required))
            r = dict(item)
            at, source = r.pop("at"), r.pop("source")
            if not isinstance(at,str) or not isinstance(source,str) or datetime.strptime(at,CLOCK).strftime(CLOCK)!=at:
                raise ValueError("需北京时间 YYYY-MM-DD HH:MM:SS 及来源")
            if any(type(r[f]) not in (int,float) or not math.isfinite(r[f]) for f in NUMERIC & r.keys()):
                raise ValueError("金额、涨幅和数量需为有效数值")
            if "code" in r and not re.fullmatch(r"[A-Za-z0-9.]{1,20}", str(r["code"])):
                raise ValueError("证券代码无效")
            if "codes" in r and (not isinstance(r["codes"],list) or not all(isinstance(c,str) for c in r["codes"])):
                raise ValueError("关联代码应为字符串列表")
            if any(f in r and not isinstance(r[f],str) for f in ("code","title","category","name","sector","trade_id","rating","agency","url")):
                raise ValueError("名称和编号必须是文本")
            if kind=="M07" and (not isinstance(r["members"],list) or not all(isinstance(x,dict) and isinstance(x.get("code"),str)
                    and type(x.get("pct")) in (float,int) for x in r["members"])):
                raise ValueError("成分须含代码和涨跌幅")
            if kind=="M05" and (not isinstance(r["points"],list) or not all(isinstance(x,dict) and isinstance(x.get("hm"),str)
                    and type(x.get("price")) in (float,int) and x["price"]>0 for x in r["points"])):
                raise ValueError("指数点需含时间和价格")
            if kind=="M05":
                minutes=[p["hm"] for p in r["points"]]
                if (minutes!=sorted(set(minutes)) or any(not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",m)
                        or m>at[11:16] for m in minutes)):
                    raise ValueError("同日指数分钟须有序且不重复，不得晚于快照")
            if kind=="M15" and not (isinstance(r["etf"],list) and all(isinstance(c,str) for c in r["etf"])):
                raise ValueError("关联 ETF 应为代码列表")
            if kind in ("M08","M09","M10") and r["unit"]!="元":
                raise ValueError("资金单位必须先统一为元")
            if kind=="ticks" and (r["side"] not in ("买","卖","中性") or r["shares"]<=0 or
                    type(r["shares"])!=int or r["price"]<=0 or not re.fullmatch(r"\d{6}",r["code"])
                    or not cal.is_trading_day(date.fromisoformat(at[:10])) or
                    not ("09:30"<=at[11:16]<="11:30" or "13:00"<=at[11:16]<="15:00")):
                raise ValueError("成交方向、股数、价格或日期无效")
            if kind=="limit" and r["status"] not in ("封住","炸板","回封"):
                raise ValueError("触板状态无效")
            if kind=="M02":
                for fld in ("issued","effective"):
                    if not isinstance(r[fld],str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?",r[fld]):
                        raise ValueError("请提供北京时间发文与生效日期")
                    datetime.fromisoformat(r[fld])
            if kind in ("M02","M19"):
                for f in (("issued","effective") if kind=="M02" else ("finance_day","short_day")):
                    date.fromisoformat(str(r[f])[:10])
            key = r.get("code") or r.get("symbol") or r.get("contract") or r.get("name") or r.get("title")
            if kind in ("M08","M09","M10") and r.get("partial"):
                key="sample:"+str(key)
            if kind=="M11" and r.get("event_id"):
                key=fingerprint([r["code"],at[:10],r["event_id"]])
            if kind=="M19":
                key=fingerprint([key,r["finance_day"],r["short_day"]])
            if kind=="M07":
                if not isinstance(r["system"],str):
                    raise ValueError("请填写行业体系名称")
                key=fingerprint([r["system"],key])
            if kind=="ticks":
                if "coverage" in r and r["coverage"]!="完整分钟":
                    raise ValueError("完整分钟声明须由原始分笔来源提供")
                key += ":"+r["trade_id"]
            if kind in ("R03","R04"):
                key = fingerprint([sorted(set(r["codes"])),at,r.get("type") or r["title"]])
            if kind in ("M01","M02","M03","M13","M14","M15"):
                key = r.get("event_id") or fingerprint([r.get("code"),r.get("agency"),at[:10],re.sub(r"\W","",r["title"])])
            if kind=="M15":
                key=fingerprint([key,r["sector"],r["agency"],r["title"]])
            archive(db,kind,str(key),at,source,r,now)
        db.save_state("feed:"+kind,dict(at=now,count=len(rows),state="ok"))
        db.record_review("import",kind,dict(at=now,count=len(rows),future=sum(x["at"]>now for x in rows)))
    return dict(count=len(rows), future=sum(x["at"]>now for x in rows))


def risk_announcements(db, day, cutoff):
    """从前一交易日收盘至查询时点，保留每只证券最新的有效风险公告。"""
    previous = day_before(day)
    since = previous + " 15:00:00" if previous else day + " 00:00:00"
    # 先按事件合并更正和转载，再判断风险，避免旧版覆盖新版。
    rows = catalogue(db, "M14", cutoff=min(cutoff, day + " 23:59:59"), since=since)
    risks = {}
    for row in rows:
        if any(word in row["category"] + row["title"] for word in ("风险", "减持", "停牌", "立案", "预亏")):
            risks.setdefault(row["code"], row)
    return risks


def catalogue(db, kind, day="", cutoff=None, *, since=None):
    rows = read(db,kind,day,cutoff,since=since)
    if kind=="R03":
        rows += read(db,"R04",day,cutoff)
    if kind=="M02":
        moment=cutoff or stamp()
        rows=[x for x in rows if x["issued"].replace("T"," ")<=moment]
    if not day and rows and kind in ("M07","M08","M09","M10"):
        rows=[x for x in rows if x["at"][:10]==rows[0]["at"][:10]]
    if kind=="M19":
        end=min(day or (cutoff or stamp())[:10],(cutoff or stamp())[:10])
        rows=[x for x in rows if max(x["finance_day"],x["short_day"])<=end]
    rating_history=read(db,"M13",cutoff=cutoff) if kind=="M13" and day else rows
    grouped = defaultdict(list)
    for r in sorted(rows,key=lambda x:(x["at"],x["revision"]),reverse=True):
        grouped[r["subject"]].append(r)
    result=[]
    held={h["code"] for h in db.list_holdings()+db.list_positions()}
    for versions in grouped.values():
        x=versions[0].copy()
        x.update(sources=sorted({v["source"] for v in versions}), first_seen=min(v["seen"] for v in versions),
                 revisions=[v["revision"] for v in versions], held=x.get("code") in held)
        if kind in ("M08","M09","M10"):
            points={}
            for v in versions:
                if v["at"][:10]==x["at"][:10]:
                    points.setdefault(v["at"],set()).add(v["net"])
            points=sorted(points.items(),reverse=True)
            x["conflict"]=any(len(values)>1 for _,values in points)
            x["delta"]=x["duration"]=None
            if x["conflict"]:
                x["net"]=None
            elif len(points)>1:
                x["delta"]=x["net"]-next(iter(points[1][1]))
                since=x["at"]
                for t, values in points[1:]:
                    if x["net"]*next(iter(values))<=0 or (datetime.fromisoformat(since)-datetime.fromisoformat(t)).total_seconds()>120:
                        break
                    since=t
                x["duration"]=int((datetime.fromisoformat(x["at"])-datetime.fromisoformat(since)).total_seconds())
        if kind=="M07":
            members=sorted({m["code"]:m for m in x["members"]}.values(),key=lambda m:-m["pct"])
            pool=db.read_state("radar:pool:"+x["at"][:10]).get("value",{})
            if pool and pool.get("fetched","")<=min(x["at"],cutoff or stamp()):
                sealed={v["code"] for v in pool["rows"]}
                for m in members:
                    m.setdefault("sealed",m["code"] in sealed)
            x.update(members=members,median=median(m["pct"] for m in members),leader=members[0],
                     sealed=[m["code"] for m in members if m.get("sealed")])
        if kind=="M15":
            x["weight"]=0  # 研究材料不作为交易评分输入
        if kind=="M16":
            by_time=defaultdict(set)
            for v in versions:
                by_time[v["at"]].add(v["heat"])
            last=list(by_time.items())[:2]
            x["conflict"]=any(len(s)>1 for _,s in last)
            if len(last)==2 and not x["conflict"]:
                x["baseline_at"]=last[1][0]
                x["heat_change"]=x["heat"]-next(iter(last[1][1]))
                x["divergence"]=x["heat_change"]*x["pct"]<0
        if kind=="M12":
            x["identity"]="席位归类仅为推测，无法确认交易者身份"
        if kind=="M13":
            prior=next((a for a in rating_history if a["at"]<x["at"] and a["subject"]!=x["subject"] and a["code"]==x["code"] and a["agency"]==x["agency"]),None)
            levels=["卖出","减持","中性","增持","买入"]
            x["change"]="首次收录"
            if prior:
                x["change"]="评级不可比"
                if prior["rating"] in levels and x["rating"] in levels:
                    change=levels.index(x["rating"])-levels.index(prior["rating"])
                    x["change"]="调升" if change>0 else "调降" if change<0 else "维持"
        result.append(x)
    if kind=="M14":
        result.sort(key=lambda x:not x["held"])
    return result


def regular(points):
    """剔除 09:30 快照和 13:00 重复累计值。缺竞价基数时量比不可用。"""
    by={p["hm"]:p for p in points}
    if len(by)!=len(points) or any(h not in TIMES and h not in ("09:30","13:00") for h in by):
        return []
    return [by[t] for t in TIMES if t in by]


def same_clock(current, history):
    pts=regular(current["points"])
    if not pts or len(history)!=5:
        return None
    end=pts[-1]["hm"]
    idx=TIMES.index(end)
    day=current["trade_date"]
    amounts=[]
    for i,q in enumerate([current]+history):
        data=regular(q["points"])
        # 旧科创板快照按手换算过，不能和已按股核实的新样本混算。
        if current["code"].startswith(("688","689")) and q.get("volume_unit")!="股":
            return None
        if (not day or not cal.is_trading_day(date.fromisoformat(day)) or q["market_time"][:10]!=day or q["trade_date"]!=day or q["code"]!=current["code"] or q.get("error") or
                q.get("suspended") or q.get("unit","股")!="股" or
                [p["hm"] for p in data]!=list(TIMES if i else TIMES[:idx+1]) or
                q["points"][0]["hm"]!="09:30" or q["market_time"][:16]<day+" "+data[-1]["hm"]):
            return None
        shares=[p["cum_shares"] for p in q["points"]]
        if any(not math.isfinite(n) or n<0 for n in shares) or shares!=sorted(shares):
            return None
        amounts.append((data[idx]["cum_shares"]-shares[0],shares[-1]-shares[0]))
        day=day_before(day)
    base=median(n for n,_ in amounts[1:])
    full=sum(n for _,n in amounts[1:])/5
    if base<=0 or full<=0 or any(n<=0 for n,_ in amounts[1:]):
        return None
    return dict(code=current["code"],trade_date=current["trade_date"],hm=end,shares=amounts[0][0],baseline=base,ratio=amounts[0][0]/base,
                progress=round(100*amounts[0][0]/full,3),version="same-minute-v1")


def bars(points, period):
    if period not in (1,5,15,30,60):
        raise ValueError("不支持的分钟周期")
    by={p["hm"]:p for p in regular(points)}
    out=[]
    for i in range(0,240,period):
        chunk=[by.get(h) for h in TIMES[i:i+period]]
        if not all(chunk):
            continue
        prices=[p["price"] for p in chunk]
        out.append(dict(time=chunk[-1]["time"],open=prices[0],high=max(prices),low=min(prices),
                        close=prices[-1],volume=sum(p["volume"] for p in chunk)))
    return dict(bars=out, complete=len(out)*period==240, missing=[h for h in TIMES if h not in by],
                source="分时采样价聚合，非逐笔高低价",adjust="不复权")


def verified_clock(db,code,quote_time,*,collect=False):
    """截至报价分钟的分时累计量。禁止用下一分钟修订当前信号。"""
    if not quote_time:
        return None
    day=quote_time[:10]
    q=db.read_state("minutes:"+code+":"+day)
    end=quote_time[11:16]
    if end=="13:00":
        end="11:30"
    if end not in TIMES or TIMES.index(end)<4:
        return None
    history=[]
    for _ in range(5):
        day=day_before(day)
        if not day or not (prior:=db.read_state("minutes:"+code+":"+day)):
            return None
        history.append(prior)
    if collect and (not q or q["points"][-1]["hm"]<end):
        from .radar import cached_minute
        cached=cached_minute(db,code)
        if cached.get("error"):
            return None
        q=cached.get("value")
        if q and q["trade_date"]==quote_time[:10]:
            save_series(db,q)
    if not q or q.get("code")!=code or q.get("trade_date")!=quote_time[:10]:
        return None
    pts=[p for p in q["points"] if p["hm"]<=end]
    if not pts or pts[-1]["hm"]!=end:
        return None
    return same_clock(dict(q,points=pts),history)


def save_series(db,q):
    if not q.get("points") or q.get("error") or q.get("suspended") or q.get("unit","股")!="股":
        return
    day=q["trade_date"]
    key="minutes:"+q["code"]+":"
    old=db.read_state(key+day)
    if old and (q["market_time"]<old["market_time"] or len(q["points"])<len(old["points"])):
        return
    history=[]
    prev=day
    for _ in range(5):
        prev=day_before(prev)
        if not prev or not (past:=db.read_state(key+prev)):
            break
        history.append(past)
    q["same_clock"]=same_clock(q,history)
    db.save_state(key+day,{k:q[k] for k in ("trade_date","market_time","points","code","same_clock","volume_unit") if k in q})
    # 自动按标的仅保留最近 7 个交易日分钟线，防止 kv_settings 无限膨胀
    try:
        with db._lock:
            rows = db._conn.execute(
                "SELECT key FROM kv_settings WHERE key LIKE ? ORDER BY key DESC",
                (key + "%",),
            ).fetchall()
            for r in rows[7:]:
                db._conn.execute("DELETE FROM kv_settings WHERE key = ?", (r[0],))
            db._commit_if_outer()
    except Exception:
        pass


def technical(series, n=20, closed=True):
    if type(n)!=int or not 5<=n<=120:
        raise ValueError("周期应为 5 到 120")
    items=[]
    for i in range(n,len(series)):
        sample=series[i-n:i+1]
        prices=[p["close"] for p in sample]
        volumes=[p.get("volume") for p in sample]
        if any(not v or not math.isfinite(v) or v<0 for v in prices+volumes):
            continue
        base=sum(prices[1:])/n
        sd=pstdev(prices[1:])
        moves=[b-a for a,b in zip(prices,prices[1:])]
        diff=sum(abs(v) for v in moves)
        vals=[100*(prices[-1]/base-1),100*sd/base,(prices[-1]-base)/sd if sd else 0,
              100*(prices[-1]/prices[0]-1),volumes[-1]*n/sum(volumes[:-1]),
              100*sum(max(0,v) for v in moves)/diff if diff else 50]
        items.append(dict(time=sample[-1]["time"],values=[round(v,5) for v in vals]))
    return dict(version="technical-1",minimum=n+1,period=n,
                labels=["趋势 · 均线偏离 %","波动 · 标准差 / 均价 %","反转 · 标准分","动量 · 区间涨跌 %","量价 · 前期均量倍数","强度 · RSI 简单平均"],
                state="预热不足" if not items or items[-1]["time"]!=series[-1]["time"] else "已确认" if closed else "等收线",
                items=items)
