"""实盘手工账本的只读汇总与条件复盘。结果保留在本机复盘日志。"""
from collections import defaultdict

from . import calendar_cn as cal, market, tape
from .profiles import fingerprint


def refresh(db):
    now = market.now_cn()
    day = str(now.date())
    nxt = cal.next_trading_day(now.date())
    with db.transaction():
        holdings = {h["code"]: h for h in db.list_holdings(status="open") if h["account_type"] == "real"}
        plans = db.list_operation_plans(limit=-1)
        logs = db.real_journal(limit=-1)["logs"]
        account = db.get_real_account()
        intents = list(db.read_state("real:intents").values())
        run = db.read_state("advice:latest")
        if run.get("day")!=day:
            run={}
    previous=next((r for r in history(db) if r.get("next_day")==day),{})
    earlier={x["code"]:x for x in previous.get("rows",[])}
    warnings = {code: item["title"] for code, item in
                tape.risk_announcements(db, day, now.strftime(tape.CLOCK)).items()}
    by_plan = {p["id"]: p for p in plans}
    latest = {}
    for p in sorted(plans, key=lambda p: p["id"], reverse=True):
        if p["status"] == "active" or p["plan_date"] == day:
            latest.setdefault(p["code"], p)
    fills = defaultdict(list)
    for line in logs:
        if line["trade_date"] == day:
            fills[line["code"]].append(line)
    pending={i["code"]:i for i in intents if i["state"] in ("unknown","partial","submitted")}
    codes = sorted(set(holdings) | set(latest) | set(fills) | set(pending) |
                   {c for c,r in earlier.items() if r.get("plan_id") or r.get("qty")})
    try:
        prices = market.fetch_tencent_batch_quotes(codes, timeout=5) if codes else {}
    except Exception:
        prices = {}
    rows = []
    for code in codes:
        h, p, trades = holdings.get(code, {}), latest.get(code, {}), fills[code]
        q = prices.get(code, {})
        f = market.evaluate_quote_freshness(q, now_dt=now)
        ok = f["state"] in ("live", "closed") and f["price_date"] == day and not q.get("suspended")
        stop = h.get("stop_loss") or p.get("stop_loss")
        target = p.get("take_profit_1") or (round(h["avg_cost"]*1.02, 3) if h else None)
        if not nxt:
            advice = "下一交易日日历未收录，等待更新后复核"
        elif not ok:
            advice = ("缺少报价" if f["state"] == "missing" else "停牌或旧行情") + "，先更新价格，暂停判断"
        elif h:
            advice = f'持有 {h["qty"]} 股。'
            if stop and q["price"] <= stop:
                advice += "已触及止损参考，下次先核对可卖量与风险"
            elif target and q["price"] >= target:
                advice += "已到目标区，下次先评估减仓与止盈"
            else:
                advice += (f"若跌至 {stop} 先核对止损，" if stop else "先补充止损价，") + f"若升至 {target} 复核止盈"
        elif p.get("status") == "active" and p.get("daily_action") not in ("FORBID", "SELL"):
            advice = f'若价格回到 {p["buy_low"]}～{p["buy_high"]}，重新生成计划并检查预算和信号'
        else:
            advice = "无在持仓位，先观察，原计划不能跨日执行"
        action="等待"
        if h and ok and ((stop and q["price"]<=stop) or (target and q["price"]>=target)):
            action="处理"
        if not h and (not p or p.get("status")!="active" or p["plan_date"]<day):
            action="失效"
            advice="原计划已失效，重新分析后再核对" if ok else advice+"，原计划已失效"
        if code in warnings:
            action="处理" if h else "失效"
            advice="新风险公告 · "+warnings[code]+"，原入场条件失效，暂停新增。"+(advice if h else "")
        if code in pending:
            action="处理"
            advice="先核对原委托 "+pending[code]["order_id"]+"，不得重复委托。"+advice
        prior=earlier.get(code)
        entries = []
        for l in trades:
            orig = by_plan.get(l["plan_id"], {})
            ref = orig.get("current_price")
            entries.append(dict(id=l["id"], action=l["action"], qty=l["qty"], price=l["price"], fee=l["fee"],
                                time=l["filled_at"], plan_id=l["plan_id"], source=l["source_kind"],
                                deviation=round(l["price"]-ref, 4) if ref else None, note=l["reason"]))
        rows.append(dict(code=code, name=(h or p or (trades[0] if trades else prior or {})).get("name") or code, plan_id=p.get("id"),
                         next_action=action,prior=dict(day=previous["day"],advice=prior["advice"],price=prior["price"],
                         observation=previous.get("observation"),plan_id=prior.get("plan_id")) if prior else None,
                         advice_id=(p.get("creation_snapshot") or {}).get("advice_id"),
                         intents=[i for i in intents if i["code"]==code and (i["at"][:10]==day or i["state"] in ("unknown","partial","submitted"))],
                         status=p.get("status"), qty=h.get("qty", 0), fills=entries,
                         price=q.get("price") if ok else None, quote=f, advice=advice))
    today = [l for values in fills.values() for l in values]
    report = dict(day=day, next_day=str(nxt) if nxt else None, rows=rows, fills=len(today),
                  observation=run.get("id"),blocked=run.get("blocked"),
                  not_filled=[dict(code=x["code"],reason=x["reason"],score=x["score"]) for x in run.get("rows",[]) if not fills.get(x["code"])],
                  fees=round(sum(l["fee"] for l in today), 2), cash=account["cash"],
                  realized=round(sum(l["net_pnl"] or 0 for l in today), 2),
                  unknown=sum(l["action"] in ("SELL", "TRIM") and l["net_pnl"] is None for l in today),
                  unpriced=sum(x["price"] is None for x in rows))
    signature = fingerprint({**report, "rows":[{**r, "quote":r["quote"]["quote_time"]} for r in rows]})
    report.update(created_at=now.strftime("%Y-%m-%d %H:%M:%S"), signature=signature)
    with db.transaction(immediate=True):
        if db.get_real_account()["account_version"] != account["account_version"]:
            raise ValueError("账户已变化，请刷新复盘")
        last = db.read_state("last_recap")
        if last.get("signature") == signature:
            return last
        if last.get("created_at", "") > report["created_at"]:
            return last
        db.record_review("recap", day, report)
        db.save_state("last_recap", report)
    return report


def history(db):
    by_day = {}
    for row in db.reviews("recap", 500):
        by_day.setdefault(row["ref"], row["payload"])
    return list(by_day.values())[:20]
