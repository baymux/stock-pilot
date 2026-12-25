"""按实际成交分笔生成可复算的日报。方向是供应商标记，不推断委托人。"""
from collections import defaultdict
from statistics import mean
from . import tape
from .profiles import fingerprint


def unique(db, day, cutoff):
    identities=defaultdict(dict)
    for r in tape.read(db,"ticks",day,cutoff,limit=-1):
        sig=(r["at"],r["side"],r["price"],r["shares"])
        identities[r["subject"]][sig]=r
    conflicts=[key for key,v in identities.items() if len(v)>1]
    rows=[next(iter(v.values())) for v in identities.values() if len(v)==1]
    return sorted(rows,key=lambda r:(r["at"],r["revision"])),conflicts


def summarize(rows, thresholds):
    out={}
    for r in rows:
        code=r["code"]
        x=out.setdefault(code,dict(code=code,name=r["name"],sector=r["sector"],buy=0,sell=0,neutral=0,
            large_buy=0,large_sell=0,total=0,shares_delta=0,minutes={},threshold=thresholds.get(code,500000),
            first=r["price"],low=r["price"],high=r["price"],tiers=[0]*4))
        value=round(r["price"]*r["shares"],2)
        k={"买":"buy","卖":"sell","中性":"neutral"}[r["side"]]
        sign={"买":1,"卖":-1,"中性":0}[r["side"]]
        x[k]+=value
        x["shares_delta"]+=sign*r["shares"]
        x["total"]+=value
        x["tiers"][sum(value>=v for v in (40000,200000,1000000))]+=value
        x["low"]=min(x["low"],r["price"])
        x["high"]=max(x["high"],r["price"])
        t=r["at"][11:16]
        m=x["minutes"].setdefault(t,dict(hm=t,buy=0,sell=0,neutral=0,large_net=0,records=[]))
        m[k]+=value
        m["price"]=r["price"]
        if sign and value>=x["threshold"]:
            x["large_"+k]+=value
            m["large_net"]+=value*sign
        m["records"].append(r)
    for x in out.values():
        net=round(x["large_buy"]-x["large_sell"],2)
        running=0
        last_sign=0
        x.update(net=net,ratio=round(100*net/x["total"],3),net_all=round(x["buy"]-x["sell"],2),
                 spread=round(100*(x["high"]-x["low"])/x["first"],3),changes=[],minutes=list(x["minutes"].values()))
        for m in x["minutes"]:
            running=round(running+m["large_net"],2)
            m["cumulative"]=running
            if running:
                if running*last_sign<0:
                    x["changes"].append(m["hm"])
                last_sign=running
        x["pct"]=round((m["price"]/x["first"]-1)*100,3)
    return out


def report(db, day, cutoff=None):
    cutoff=cutoff or tape.stamp()
    rows,conflicts=unique(db,day,cutoff)
    previous=tape.day_before(day)
    history=[]
    d=previous
    for _ in range(20):
        if not d:
            break
        past,bad=unique(db,d,cutoff)
        history.append((d,past,bad))
        d=tape.day_before(d)
    samples=defaultdict(list)
    for _,past,bad in history:
        if not bad:
            for r in past:
                samples[r["code"]].append(r["price"]*r["shares"])
    thresholds={c:round(max(10000,2*mean(v)),2) for c,v in samples.items()}
    by=summarize(rows,thresholds)
    ranked=sorted(by.values(),key=lambda x:(-x["net"],x["code"]))
    sectors=defaultdict(list)
    held={h["code"] for h in db.list_holdings()+db.list_positions()}
    prior={d:summarize(past,thresholds) for d,past,bad in history if past and not bad}
    for x in ranked:
        c=x["code"]
        sectors[x["sector"]].append(c)
        x.update(held=c in held,streak=0,break_day=None)
        if x["net"]>0:
            x["streak"]=1
            for d,_,_ in history:
                p=prior.get(d,{}).get(c)
                if not p or p["net"]<=0:
                    x["break_day"]=d
                    break
                x["streak"]+=1
    groups=[dict(name=k,codes=codes,net=round(sum(by[c]["net"] for c in codes),2)) for k,codes in sectors.items()]
    positive=[x for x in ranked if x["net"]>0]
    def codes(items):
        return [x["code"] for x in items]
    net=round(sum(x["net"] for x in ranked),2)
    sections=[
        ("大额成交方向",codes(ranked)),("行业贡献",codes(ranked)),
        ("大额净买前 20",codes(positive[:20])),
        ("振幅不超 2% 且净买为正",codes(sorted([x for x in positive if x["spread"]<=2],key=lambda x:-x["ratio"])[:15])),
        ("大额双向活跃",codes(x for x in ranked if min(x["large_buy"],x["large_sell"])>0)),
        ("连续交易日样本净买",codes(x for x in ranked if x["streak"]>1)),
        ("大额净卖前 10",codes([x for x in reversed(ranked) if x["net"]<0][:10])),
        ("累计净额转向",codes(x for x in ranked if x["changes"])),
        ("价格与净额背离",codes(x for x in ranked if x["pct"]*x["net"]<0))]
    # 两日按本日阈值同刻重算，未声明完整的分笔无法区分停采和零成交。
    comparison=None
    end="15:00" if day<cutoff[:10] else cutoff[11:16]
    times={t for t in tape.TIMES if t<=end}
    def covered(lines):
        slots=defaultdict(set)
        for r in lines:
            if r.get("coverage")!="完整分钟":
                return set()
            slots[r["code"],r["source"]].add(r["at"][11:16])
        if len(slots)!=len(by) or any(not times.issubset(v) for v in slots.values()):
            return set()
        return set(slots)
    if rows and times and history and not conflicts and not history[0][2]:
        last=[r for r in history[0][1] if r["at"][11:16]<=end]
        subjects=covered(rows)
        if subjects and subjects==covered(last):
            prev_net=round(sum(x["net"] for x in summarize(last,thresholds).values()),2)
            comparison=dict(day=previous,through=max(times),net=prev_net,delta=round(net-prev_net,2))
    gap="按本日阈值重算同刻样本，完整性依赖来源声明" if comparison else (
        "逐笔覆盖未获完整性证明，暂停同刻环比" if rows else "尚无授权分笔，不能从日 K 反推")
    return dict(day=day,previous=previous,as_of=cutoff,sections=sections,items=by,net=net,groups=groups,
                conflicts=conflicts,records=len(rows),comparison=comparison,gap=gap,
                version="ticks-v2",digest=fingerprint([[r["revision"] for r in rows],conflicts,thresholds,comparison,sections]))


def freeze(db,day):
    r=report(db,day)
    if db.read_state("report:"+day).get("digest")!=r["digest"]:
        summary={k:v for k,v in r.items() if k!="items"}
        db.record_review("daily_flow",day,summary)
        db.save_state("report:"+day,summary)
    return r
