"""实盘手工账本的只读汇总与条件复盘。结果保留在本机复盘日志。"""
from collections import defaultdict

from . import calendar_cn as cal, market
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
    by_plan = {p["id"]: p for p in plans}
    latest = {}
    for p in sorted(plans, key=lambda p: p["id"], reverse=True):
        if p["status"] == "active" or p["plan_date"] == day:
            latest.setdefault(p["code"], p)
    fills = defaultdict(list)
    for line in logs:
        if line["trade_date"] == day:
            fills[line["code"]].append(line)
    codes = sorted(set(holdings) | set(latest) | set(fills))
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
        entries = []
        for l in trades:
            orig = by_plan.get(l["plan_id"], {})
            ref = orig.get("current_price")
            entries.append(dict(id=l["id"], action=l["action"], qty=l["qty"], price=l["price"], fee=l["fee"],
                                time=l["filled_at"], plan_id=l["plan_id"], source=l["source_kind"],
                                deviation=round(l["price"]-ref, 4) if ref else None, note=l["reason"]))
        rows.append(dict(code=code, name=(h or p or trades[0])["name"], plan_id=p.get("id"),
                         status=p.get("status"), qty=h.get("qty", 0), fills=entries,
                         price=q.get("price") if ok else None, quote=f, advice=advice))
    today = [l for values in fills.values() for l in values]
    report = dict(day=day, next_day=str(nxt) if nxt else None, rows=rows, fills=len(today),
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
