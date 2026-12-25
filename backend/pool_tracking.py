"""研究池信号追踪和独立的虚拟对照账本。没有券商或主账户写入接口。"""
from . import schedules, market, tape
from .config import calc_fee
from .rotation import DEFENSIVE

BOOKS = {"stock":"A 股精选","etf":"ETF 轮动","both":"双池综合","first":"双池先看 A 股"}


def duel(rows, mode, first=False):
    candidates=[r for r in rows if not r["blocked"] and r["action"]=="BUY"
                and (mode!="defense" or r["code"] in DEFENSIVE)]
    return sorted(candidates,key=lambda r:(first and r["etf"],-r["score"],r["code"]))


def phase(hm):
    return .55 if hm<"11:30" else .8 if hm<"14:30" else 1.


def update(db,run,data,now,ticket):
    day=str(now.date())
    cfg=db.get_risk_config()
    raw={x["code"]:x for x in data["items"]}
    seen=db.read_state("selection:signals").get("items",[])
    by_code={r["code"]:r for r in run["rows"]}
    for r in run["rows"]:
        if r["action"]=="BUY" and r["state"]=="live" and r["date"]==day:
            seen.append(dict(at=run["at"],code=r["code"],name=r["name"],price=r["price"],
                             quote=r["quote"],note="、".join(r["risk"]) if r["blocked"] else ""))
    db.save_state("selection:signals",dict(items=seen[-400:]))
    account=db.get_account()
    saved=db.read_state("selection:books")
    if saved.get("session")!=account["session_id"]:
        if saved:
            db.record_review("selection_books",saved["session"],saved)
        cash=account["initial_cash"]
        saved=dict(session=account["session_id"],initial=cash,books={k:dict(label=v,positions={},cash=cash,
                   orders=[],value=cash,fees=0,count=0,ret=0) for k,v in BOOKS.items()})
    # 只在定时、盘中、模拟托管开启时推进对照账户。手动刷新不会触发成交。
    simulate=(ticket["slot"]!="手动" and schedules.market_open(now) and cfg["auto_pilot_enabled"]
              and cfg.get("broker_mode")=="paper" and not cfg.get("emergency_stop")
              and ticket["at"][:10]==day and run["at"][:10]==day and account["sim_date"]<=day)
    for key,b in saved["books"].items():
        pos=b["positions"]
        missing=[]
        for c,h in pos.items():
            r=by_code.get(c)
            if r and r["date"]==day and r["state"] in ("closed","live"):
                h["last"]=r["price"]
            else:
                missing.append(c)
        b["missing"]=missing
        if b.get("day")!=day:
            b.update(day=day,bought=0,opening=b["value"])
        before = b["count"]
        if simulate:
            reason = trade_book(db,b,key,run,raw,by_code,cfg,now)
        elif ticket["slot"] == "手动":
            reason = "手动筛选只更新估值，不撮合"
        elif not schedules.market_open(now):
            reason = "非交易时段，只更新估值"
        elif cfg.get("emergency_stop"):
            reason = "急停中"
        elif not cfg["auto_pilot_enabled"] or cfg.get("broker_mode") != "paper":
            reason = "本地模拟托管未开启"
        else:
            reason = "筛选或模拟账户日期不符"
        filled = b["count"] - before
        b["last"] = dict(at=now.strftime("%Y-%m-%d %H:%M:%S"), filled=filled,
                         reason=f"本轮对照成交 {filled} 笔" if filled else reason)
        b["value"]=round(b["cash"]+sum(h["qty"]*h["last"] for h in pos.values()),2)
        b["ret"]=round((b["value"]/saved["initial"]-1)*100,2) if saved["initial"] else None
    saved.update(at=run["at"],simulated=simulate)
    db.save_state("selection:books",saved)


def trade_book(db,b,key,run,raw,rows,cfg,now):
    from .autotrade import paper_match
    day=str(now.date())
    pos=b["positions"]
    cap=run["cap"]/100*phase(now.strftime("%H:%M"))
    reasons = {}
    def note(reason):
        reasons[reason] = reasons.get(reason, 0) + 1
        return 0

    def fill(c,side,qty):
        x=raw[c]
        price=x["last_price"]
        if market.evaluate_quote_freshness(x,now_dt=now)["state"]!="live":
            return note("报价不在有效时段")
        if not (x.get("last_volume") or 0)>0:
            return note("无有效成交量")
        if x.get("market_time","")<=b.get("ticks",{}).get(c,""):
            return note("报价未更新")
        qty=paper_match(x,side,qty,price)
        if not qty:
            return note("交易状态、报价或对手盘口不满足撮合要求")
        fee=calc_fee(qty*price,side,x["is_etf"],risk_cfg=cfg)
        cost=round(qty*price,2)
        if side=="BUY" and cost+fee>b["cash"]:
            return note("现金不足以覆盖成交额和费用")
        b["cash"]=round(b["cash"]+(cost if side=="SELL" else -cost)-fee,2)
        b["fees"]=round(b["fees"]+fee,2)
        b["count"]+=1
        b.setdefault("ticks",{})[c]=x["market_time"]
        b["orders"]=[dict(code=c,name=x["name"],at=run["at"],side=side,qty=qty,price=price,fee=fee)]+b["orders"][:99]
        return qty
    for c,h in list(pos.items()):
        if h["day"]<day and c in rows and (rows[c]["action"]=="SELL" or h["last"]<=h["stop"]):
            h["qty"]-=fill(c,"SELL",h["qty"])
            if not h["qty"]:
                del pos[c]
    if b["missing"] or not run.get("benchmark_live"):
        note("持仓缺价，暂停新开仓" if b["missing"] else "基准行情无效，暂停新开仓")
        return "；".join(reasons)
    for r in duel(run["rows"],run["mode"],key=="first"):
        c=r["code"]
        if (key=="stock" and r["etf"]) or (key=="etf" and not r["etf"]):
            continue
        if c in pos:
            note("已有持仓")
            continue
        if cfg["auto_max_daily_buys"] and b["bought"]>=cfg["auto_max_daily_buys"]:
            note("已达单日开仓上限")
            break
        mv=sum(h["qty"]*h["last"] for h in pos.values())
        equity=b["cash"]+mv
        if equity<=b["opening"]*(1-cfg["max_daily_loss_pct"]):
            note("达到日内亏损限制")
            break
        limit=min(b["cash"],cfg["max_single_order_yuan"],equity*min(.25,cfg["max_single_pos_pct"]),equity*cap-mv)
        clock=raw[c].get("same_clock")
        if not clock or clock["ratio"]<1:
            note("缺少同刻量比" if not clock else "同刻量比低于 1")
            continue
        if r["lot"]<=0 or r["lot"]>limit or r["state"]!="live":
            note("非实时行情" if r["state"]!="live" else "一手成本无效或超过可用额度")
            continue
        if clock!=tape.verified_clock(db,c,r["quote"]):
            note("同刻量比复验未通过")
            continue
        qty=fill(c,"BUY",int(limit//r["lot"])*100)
        if qty:
            b["bought"]+=1
            pos[c]=dict(day=day,qty=qty,name=r["name"],last=r["price"],
                        stop=r["price"]*(1-cfg["default_stop_loss_pct"]/100))
    return "；".join(f"{reason}（{count} 次）" for reason, count in reasons.items()) or "本轮无符合条件的买卖信号"


def record_scan(db, items, now):
    """捕获托管扫描中的买点，包括额度拦截和未入选。"""
    at=now.strftime("%Y-%m-%d %H:%M:%S")
    signals=[dict(code=r["code"],name=r["name"],price=r.get("last_price"),at=at,quote=r.get("market_time"),
                  note=r.get("block_note","")) for r in items if r.get("action")=="BUY" and
             market.evaluate_quote_freshness(r,now_dt=now)["state"]=="live"]
    if signals:
        with db.transaction(immediate=True):
            prior=db.read_state("selection:signals").get("items",[])
            db.save_state("selection:signals",dict(items=(prior+signals)[-400:]))


def timeline(db,run,now):
    """同一标的同一报价合并。只从信号后的执行证据归因。"""
    day=str(now.date())
    signals=list(db.read_state("selection:signals").get("items",[]))
    for x in db.list_alert_events(event_type="BUY_SIGNAL",source_kind="screener",limit=200):
        signals.append(dict(code=x["code"],name=x["name"],at=x["created_at"],price=x["price"],quote=x["quote_time"]))
    latest={r["code"]:r for r in run.get("rows",[])}
    orders=[x for x in db.list_orders(limit=1000) if x["side"]=="BUY" and x["source"]=="autopilot"]
    checks=db.strategy_history()
    checks=checks or db.read_state("runs:strategy").get("rows",[])
    result={}
    for x in sorted(signals,key=lambda a:a["at"]):
        code,at=x["code"],x["at"]
        uid=(code,x["quote"] or at)
        if uid in result or not x["price"]:
            continue
        matches=[a for a in orders if a["code"]==code and a["created_at"][:10]==at[:10]]
        buy=next((a for a in reversed(matches) if a["created_at"]>=at),None)
        after=[r for r in reversed(checks) if r["at"][:10]==at[:10] and r["at"]>=at]
        why="未找到对应模拟执行记录"
        if buy:
            why=f'当日后续模拟买入 {buy["qty"]} 股 · {buy["created_at"][11:]}'
        elif matches:
            why="当日此前已有模拟买入 · "+matches[0]["created_at"][11:]
        elif x.get("note"):
            why=x["note"]
        elif after:
            first=after[0]
            reasons=[a["detail"] for a in first.get("actions",[]) if a["event"] in
                     ("BLOCKED","SKIP","ERROR","STALE") and a["code"] in ("",code)]
            why=first["at"][11:]+" · "+("，".join(reasons) or "本轮未见该股成交，具体原因待核")
        ref=latest.get(code,{})
        change=None
        if ref.get("quote","")>(x["quote"] or at) and ref.get("date","")>=at[:10]:
            change=round((ref["price"]/x["price"]-1)*100,2)
        result[uid]=dict(x,why=why,change=change,mark=ref.get("quote") if change is not None else "",
                         today=at[:10]==day)
    return list(reversed(result.values()))[:120]
