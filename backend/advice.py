"""六维观察建议。排序独立于预算，只有原计划引擎可给予具体的人工复核数量。"""
from collections import Counter,defaultdict
from datetime import datetime,timedelta
import math
from . import calendar_cn as cal, tape, execution_book as book, schedules
from .profiles import fingerprint
from .config import calc_fee

WEIGHTS={"市场":15,"板块":20,"结构":20,"同刻量能":15,"资金":15,"事件":15}
VERSION="research-2"
REQUIRED={"市场","结构","同刻量能"}


def grade(values):
    parts=[]
    missing=[]
    for name,weight in WEIGHTS.items():
        v=values.get(name)
        if v is None:
            missing.append(name)
        elif type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=100:
            raise ValueError("评分输入须在 0–100 范围内")
        parts.append(dict(name=name,weight=weight,value=v,points=round((50 if v is None else v)*weight/100,5)))
    coverage=100-sum(WEIGHTS[n] for n in missing)
    return dict(score=round(sum(p["points"] for p in parts),3),parts=parts,coverage=coverage,
                missing=missing,sufficient=coverage>=80 and REQUIRED.isdisjoint(missing))


def rank(rows):
    groups=defaultdict(list)
    for row in rows:
        groups[row["code"]].append(row)
    result=[]
    for code,group in groups.items():
        group.sort(key=lambda r:(-r["score"],-r["coverage"],r["strategy"],r["direction"],fingerprint(r)))
        opinions=[{k:r.get(k) for k in ("strategy","direction","score","basis","quote_at")} for r in group]
        sides={r["direction"] for r in group}
        conflict={"BUY","SELL"}<=sides
        blocks=list(dict.fromkeys(b for r in group for b in r.get("blocks",[])))
        if conflict:
            blocks.append("策略方向不一致")
        elif "SELL" in sides:
            blocks.append("存在看弱意见")
        elif "BUY" not in sides:
            blocks.append("暂无看强证据")
        result.append(dict(group[0],conflict=conflict,strategies=opinions,blocks=blocks,
                           eligible=not blocks,direction="WAIT" if blocks else "BUY"))
    return sorted(result,key=lambda r:(-r["score"],-r["coverage"],r["code"]))


def breadth(db,day,at):
    attempt=db.get_kline_cache("market_snapshot:last_attempt:v1:ashare")
    cached=db.get_kline_cache("market_snapshot:complete:v1:ashare")
    missing=dict(label="数据不足",value=None,reason="等完整 A 股行情，暂不新增")
    if not cached or not attempt or not attempt[0].get("complete"):
        return missing
    meta=cached[0]["meta"]
    stamp=meta.get("finished_at","")
    if stamp[:10]!=day or stamp>at or not meta.get("complete") or meta.get("price_dates")!=[day]:
        return missing
    if (datetime.fromisoformat(at)-datetime.fromisoformat(stamp)).total_seconds()>300 and at[11:16]<"15:00":
        return dict(missing,reason="全市场批次已过期")
    rows=cached[0]["rows"]
    p=[r["pct"] for r in rows if r.get("pct") is not None and r.get("price",0)>0]
    if not p or len(p)<.95*len(rows):
        return missing
    up=sum(x>0 for x in p)
    down=sum(x<0 for x in p)
    ratio=round(100*up/len(p),2)
    return dict(label="偏强" if ratio>=60 else "偏弱" if ratio<40 else "分化",value=ratio,at=stamp,
                source=meta.get("source"),batch=meta.get("sequence"),up=up,down=down,total=len(rows),
                reason=f"沪深 A 股 {up} 涨 / {down} 跌，覆盖 {len(p)}/{len(rows)}")


def clamp(v):
    return round(max(0,min(100,v)),2)


def opinions(q,pct,clock,flow):
    """三种意见共享同一观察分，分歧只收紧建议，不重复累计分数。"""
    if pct is None or not clock:
        yield "分时量价","WAIT","缺昨收、有效报价或五日同刻量"
    else:
        side="WAIT" if clock["ratio"]<1 or pct==0 else "BUY" if pct>0 else "SELL"
        yield "分时量价",side,f"较昨收 {pct:+.3f}% · 同刻量比 {clock['ratio']:.8g} 倍，至少 1 倍才判方向"
    if flow is None:
        yield "净额方向","WAIT","缺少同批资金净额"
    else:
        yield "净额方向","BUY" if flow>0 else "SELL" if flow<0 else "WAIT",f"新浪各档净额 {flow:+,.2f} 元"
    point=q["points"][-1] if pct is not None else {}
    avg=point.get("avg_price")
    if not avg or avg<=0 or not point.get("cum_shares",0)>0:
        yield "分时均价线","WAIT","缺少累计成交额或股数，均价待核"
    else:
        diff=100*(q["last"]/avg-1)
        side="BUY" if diff>=.3 else "SELL" if diff<=-.3 else "WAIT"
        yield "分时均价线",side,f"现价 {q['last']:g} · 成交均价 {avg:g} · 偏离 {diff:+.4f}%（±0.3% 内观察）"


def build(db,data):
    at,day=data["at"],data["day"]
    market=breadth(db,day,at)
    risks = tape.risk_announcements(db, day, at)
    rows=[]
    counts=Counter(s for r in data["boards"].values() for s in r["concepts"])
    universe=db.get_kline_cache("market_snapshot:complete:v1:ashare")
    stocks=universe[0]["rows"] if universe and market["value"] is not None else []
    industry={x["code"]:x["industry"] for x in stocks if x.get("industry")}
    groups=defaultdict(list)
    for x in stocks:
        if x["code"] in industry and x.get("pct") is not None:
            groups[industry[x["code"]]].append(x["pct"])
    for q in data["quotes"]:
        code=q["code"]
        board=data["boards"].get(code,{})
        tags=board.get("concepts",[])
        count=max((counts[tag] for tag in tags),default=0)
        points=q["points"]
        clock=q.get("same_clock")
        funds=q.get("flow") or {}
        flow=None if funds.get("review_only") else funds.get("net")
        event=risks.get(code)
        valid=(points and not q.get("error") and q["trade_date"]==day and (q.get("pre_close") or 0)>0
               and (q.get("last") or 0)>0 and (points[-1].get("price") or 0)>0)
        pct=100*(q["last"]/q["pre_close"]-1) if valid else None
        price=q.get("last") if valid else None
        sector=industry.get(code)
        group=groups.get(sector)
        sector_value=clamp(50+10*tape.median(group)) if group else None
        if count and not data.get("pool_error"):
            sector_value=min(100,50+count*3)
        vals={"市场":market["value"],"板块":sector_value,
              "结构":clamp(50+5*pct) if valid else None,
              "同刻量能":clamp(50*clock["ratio"]) if clock and valid else None,
              "资金":(70 if flow>0 else 30 if flow<0 else 50) if flow is not None else None,
              "事件":0 if event else None}
        score=grade(vals)
        reasons=[]
        if valid and (not q.get("market_time") or not 0<=(datetime.fromisoformat(at)-datetime.fromisoformat(q["market_time"])).total_seconds()<=180):
            reasons.append("分时已过期或时间异常，等下一批报价")
        if not valid:
            reasons.append(q.get("error") or "缺少有效报价")
        if event:
            reasons.append("新风险公告 · "+event["title"])
        if board:
            reasons.append("涨停池标的，排队成交无法确认")
        if not score["sufficient"]:
            reasons.append("资料不足 · "+ "、".join(score["missing"]))
        if market["label"]=="偏弱":
            reasons.append("市场偏弱")
        if clock and clock["ratio"]<1:
            reasons.append(f"同刻量比 {clock['ratio']:.8g} 倍，未到 1 倍")
        if not reasons and score["score"]<65:
            reasons.append("观察分未到 65")
        measurements=[q.get("analysis",""),*q.get("evidence",[])]
        if group:
            measurements.append(f"{sector} · {len(group)} 只，中位涨跌 {tape.median(group):+.2f}%")
        if clock:
            measurements.append(f"{clock['hm']} 同刻 {clock['shares']:g} / {clock['baseline']:g} 股，全天进度 {clock['progress']}%")
        item=dict(score,code=code,name=q["name"],price=price,etf=q.get("is_etf"),quote_at=q.get("market_time"),
                  tags=tags,count=count,at=at,blocks=reasons,evidence=measurements,event=event,
                  flow=flow,ratio=clock and clock["ratio"],pct=pct)
        # 仅保留已由雷达精确对齐的四档来源，供研究快照二次核验。观察值不能成为确认。
        if (flow is not None and not q.get("is_etf") and funds.get("code")==code
                and funds.get("kind")=="tiers" and funds.get("review_only") is False
                and funds.get("alignment")=="量价额匹配"):
            item["flow_evidence"] = {k:funds.get(k) for k in
                ("code","kind","net","unit","source","source_time","alignment","review_only")}
        for strategy,direction,basis in opinions(q,pct,clock,flow):
            rows.append(dict(item,strategy=strategy,direction=direction,basis=basis))
    rows=rank(rows)
    clock=datetime.fromisoformat(at).replace(tzinfo=cal.CN_TZ)
    job=schedules.policy(db.get_risk_config(),"radar",clock)
    next_at=schedules.next_time(job,db.read_state("timer:radar") or dict(day=day,started=clock.timestamp()),clock)
    for r in rows:
        r["next_at"]=next_at
        r["budgets"]={b:book.estimate(db,b,r["code"],r["price"]) for b in book.BOOKS}
        real=r["budgets"]["real"]
        r["can_review"]=bool(r["eligible"] and real["qty"])
        blockers=r["blocks"]+([] if real["qty"] or not r["price"] else [real["reason"]])
        r["reason"]=" · ".join(blockers) or "等待日线、账户和交易时段复核"
    valid_until=(clock+timedelta(seconds=min(job["interval"],180))).strftime(tape.CLOCK)
    reference=fingerprint([VERSION,at,market,rows])
    return dict(id=reference,version=VERSION,at=at,day=day,valid_until=valid_until,market=market,
                rows=rows,next_at=next_at,summary=data["summary"],blocked=sum(not r["eligible"] for r in rows),
                sources=["腾讯分时","新浪各档净额","同花顺涨停原因","本机公告档案"],status=job["state"])


def publish(db,data):
    run=build(db,data)
    with db.transaction(immediate=True):
        previous=db.read_state("advice:latest")
        if previous.get("at","")>run["at"] or previous.get("id")==run["id"]:
            return
        old={r["code"]:r for r in previous.get("rows",[])}
        for r in run["rows"]:
            prior=old.get(r["code"])
            if prior:
                r["previous"]={k:prior[k] for k in ("at","score","reason")}
        present={r["code"] for r in run["rows"]}
        run["previous_id"]=previous.get("id")
        run["removed"]=[dict(code=c,name=r["name"],score=r["score"],at=r["at"],reason="本批未覆盖，停止沿用")
                        for c,r in old.items() if c not in present]
        db.record_review("advice",run["id"],run)
        db.save_state("advice:latest",run)
    return run


def automate(ctx,run):
    """只为证据充分的候选生成一份待核验计划。不得覆盖同日手工版本。"""
    from .plans import review_plan
    from .recommender import market_trend
    db=ctx.db
    if not run or not schedules.market_open(cal.now_cn()) or db.get_risk_config().get("emergency_stop"):
        return
    row=next((x for x in run["rows"] if x["eligible"] and not x.get("conflict") and not x.get("blocks") and x["budgets"]["real"]["qty"]),None)
    if not row or book.outstanding(db):
        return
    bench=ctx.analyze_symbol("510300",period="1d")
    regime=market_trend(bench["bars"])
    if not regime or regime["mode"]=="defense" or bench["quote_freshness"]["state"]!="live":
        return
    plan=review_plan(ctx,row["code"],regime,style="all",profile="steady")
    dc=plan["decision_contract"]
    with db.transaction(immediate=True):
        if any(i["code"]==row["code"] and i["at"][:10]==run["day"] for i in db.read_state("real:intents").values()):
            return
        prior=db.get_active_plan_for_code(row["code"])
        if prior and prior["plan_date"]==run["day"]:
            original=prior.get("creation_snapshot") or {}
            if (not original.get("advice_id") or original["advice_id"]==run["id"]
                    or db.plan_progress(prior["id"])["qty"] or any(i["plan_id"]==prior["id"] for i in db.read_state("real:intents").values())):
                return
        if (not dc["allow_new_buy"] or dc["account_version"]!=db.get_real_account()["account_version"]
                or dc["risk_version"]!=fingerprint(db.get_risk_config()) or dc["price"]!=row["price"]
                or tape.stamp()>=min(run["valid_until"],dc["valid_until"])
                or db.read_state("advice:latest").get("id")!=run["id"] or book.outstanding(db)):
            return
        dc.update(advice_id=run["id"],valid_until=min(dc["valid_until"],run["valid_until"]))
        saved=db.save_operation_plan(plan)
        db.record_review("auto_plan",run["id"],dict(plan_id=saved["id"],code=row["code"],at=tape.stamp()))


def today(db,ref=""):
    now=cal.now_cn()
    at=tape.stamp()
    run=db.read_state("advice:latest")
    if ref:
        with db.transaction():
            row=db._conn.execute("SELECT payload FROM review_journal WHERE kind='advice' AND ref=?",(ref,)).fetchone()
        if not row:
            raise ValueError("未找到建议版本")
        import json
        run=json.loads(row[0])
    account=db.get_real_account()
    pending=book.outstanding(db)
    risks=[]
    quotes={q["code"]:q for q in db.read_state("radar:last").get("quotes",[])}
    for book_id,positions in (("real",[x for x in db.list_holdings() if x["account_type"]=="real"]),("paper",db.list_positions())):
        for h in positions:
            q=quotes.get(h["code"]) or {}
            price=q.get("last") if q and not q.get("error") and q.get("trade_date")==str(now.date()) and (
                not schedules.market_open(now) or 0<=(now.replace(tzinfo=None)-datetime.fromisoformat(q["market_time"])).total_seconds()<=180) else None
            qty=h["qty"]
            basis=h["avg_cost"]*qty
            cfg=db.get_risk_config()
            fee=h.get("remaining_buy_fee") if book_id=="paper" else None
            if book_id=="real":
                n,principal,fees=db.holding_basis(h["id"])
                if n==qty:
                    basis,fee=principal/100,fees/100
            pnl=round(price*qty-basis-calc_fee(price*qty,"SELL",h["is_etf"],cfg)-(fee or 0),2) if price and fee is not None else None
            stop=h.get("stop_loss") or 0
            sellable=db.available_to_sell(h,str(now.date())) if book_id=="real" else qty-h.get("locked_qty",0)
            risks.append(dict(book=book_id,code=h["code"],name=h["name"],qty=qty,sellable=sellable,
                price=price,cost=h["avg_cost"],at=q.get("market_time"),pnl=pnl,stop=stop,
                reason="估值待更新" if not price else "已触及保护线，请核对可卖数" if price<=stop else "核对止损与未成交委托"))
    risks.sort(key=lambda r:(r["price"] is not None and r["price"]>r["stop"],r["pnl"] or 0))
    stale=not run or at>=run["valid_until"] or not schedules.market_open(now) or bool(ref)
    job=schedules.policy(db.get_risk_config(),"radar",now)
    return dict(run=run,risks=risks,pending=pending,account=account,stale=stale,now=at,
                next=schedules.next_time(job,db.read_state("timer:radar"),now),job=job["state"],
                plans=db.list_operation_plans(status="active",limit=50),prior=db.read_state("last_recap"),
                message="暂不新增 · 尚无盯盘快照" if not run else "只供回看 · 等待盘中重验" if stale else
                "暂不新增 · 先核对未完成委托" if pending else "暂不新增 · 未出现符合全部条件的机会"
                if not any(x.get("can_review",x["eligible"]) for x in run["rows"]) else "有观察机会 · 到交易计划核对")
