"""实盘手工回执与额外预算上限。此模块无经纪商适配器或网络依赖。"""
import math
import re
from datetime import datetime
from . import tape, profiles, ledger
from .config import calc_fee,is_etf_code

CONTRACT = dict(version=1,enabled=False,market="沪深现金账户",authorization=None,
                required=["account","market","strategy","limit","session","expiry","revocation","client_id"],
                methods=["capabilities","cash","sellable","precheck","submit","query","cancel","fills","reconcile"],
                timeout="先查原委托，未核对前禁止重试")
OPEN = {"submitted","unknown","partial"}
LABELS=dict(submitted="已委托",unknown="状态未知",partial="部分成交",filled="全部成交",
            cancelled="已撤余",rejected="已拒绝",skipped="未委托",expired="过期已核对")
DEFAULT=dict(total=100,single=100,order=10**9,daily=10**9,reserve=0,risk=10**9)
BOOKS=("real","paper")


def contract_call(*args,**kwargs):
    raise PermissionError("当前版本没有实盘执行能力")


def validate_limits(obj):
    if not isinstance(obj,dict) or set(obj)!=set(DEFAULT) or any(
            type(v) not in (int,float) or not math.isfinite(v) or v<0 or v>1e9 for v in obj.values()):
        raise ValueError("请完整填写非负限额")
    if not 0<obj["single"]<=obj["total"]<=100:
        raise ValueError("单只比例不能超过总仓，总仓最多 100%")
    return obj


def configure(db,book,limits):
    if book not in BOOKS:
        raise ValueError("请选择账户")
    with db.transaction(immediate=True):
        key="limits:"+book
        old=db.read_state(key)
        new=validate_limits(limits) if limits is not None else {}
        if old!=new:
            db.record_review("limits",book,dict(at=tape.stamp(),old=old,new=new))
            db.save_state(key,new)
            if book=="real":
                db._conn.execute("UPDATE real_account SET account_version=account_version+1")
    return new


def capacity(limits, cash, equity, price, *, held=0, single=0, spent=0, frozen=0,
             pending=0, net_cash=False, minimum=100, step=100, etf=False, cfg=None, stop=None):
    validate_limits(limits)
    if not price or not math.isfinite(price) or price<=0:
        return dict(qty=0,reason="缺少有效报价")
    if any(v is None or not math.isfinite(v) or v<0 for v in (cash,equity,held,single,spent,frozen,pending)) or min(minimum,step)<=0:
        return dict(qty=0,reason="资金或估值待核对")
    caps={"可用现金":cash-limits["reserve"]-(0 if net_cash else frozen),
          "剩余总仓":equity*limits["total"]/100-held-frozen,"单只额度":equity*limits["single"]/100-single-pending,
          "当日新增":limits["daily"]-spent-frozen,"单笔金额":limits["order"]}
    caps={k:max(0,math.floor(v*100+1e-7)/100) for k,v in caps.items()}
    cap=min(caps.values())
    def cost(q):
        return round(q*price+calc_fee(q*price,"BUY",etf,cfg),2)
    def risk(q):
        return round(cost(q)-q*stop+calc_fee(q*stop,"SELL",etf,cfg)+q*price*.001,2)
    one=cost(minimum)
    if stop is not None and not 0<stop<price:
        return dict(qty=0,reason="止损参考无效",minimum=one,caps=caps)
    lo,hi=0,max(0,1+int((cap/price-minimum)//step))
    while lo<hi:
        mid=(lo+hi+1)//2
        qty=minimum+(mid-1)*step
        if cost(qty)<=cap and (stop is None or risk(qty)<=limits["risk"]):
            lo=mid
        else:
            hi=mid-1
    qty=minimum+(lo-1)*step if lo else 0
    gap=max(0,round(one-cap,2))
    return dict(qty=qty,caps=caps,minimum=one,gap=gap,amount=cost(qty),risk=risk(qty) if stop else None,
                reason=("仅测算资金，仍需通过信号与风控" if qty else
                        f"{min(caps,key=caps.get)}差 {gap:.2f} 元" if gap else "超出单笔风险额"))


def outstanding(db):
    return [r for r in db.read_state("real:intents").values() if r["state"] in OPEN]


def estimate(db, book, code, price, stop=None, limits=None, values=None):
    if book not in BOOKS or not re.fullmatch(r"(?:[0365]\d{5}|159\d{3})",code):
        raise ValueError("仅支持本机沪深账户和六位代码")
    if not price:
        return dict(qty=0,reason="缺少有效报价")
    real=book=="real"
    cash=(db.get_real_account() if real else db.get_account())["cash"]
    limits=limits or db.read_state("limits:"+book) or DEFAULT
    positions=[h for h in db.list_holdings() if h["account_type"]=="real"] if real else db.list_positions()
    today=tape.stamp()[:10]
    if values is None:
        quotes={r["code"]:r for r in db.read_state("radar:last").get("quotes",[])}
        values={}
        for h in positions:
            q=quotes.get(h["code"])
            if not q or q.get("error") or not q.get("last") or q["trade_date"]!=today or not 0<=(
                    datetime.fromisoformat(tape.stamp())-datetime.fromisoformat(q["market_time"])).total_seconds()<=180:
                return dict(qty=0,reason=h["code"]+" 估值待更新")
            values[h["code"]]=q["last"]*h["qty"]
    pending=outstanding(db) if real else []
    if any(r["state"]=="unknown" for r in pending):
        return dict(qty=0,reason="仍有未知委托，先核对券商")
    logs=db.real_journal(-1)["logs"] if real else db.list_orders(-1)
    spent=sum(r["qty"]*r["price"]+r["fee"] for r in logs if
              r.get("action",r.get("side")) in ("BUY","ADD") and
              str(r.get("trade_date") or r.get("created_at"))[:10]==today and
              (real or r.get("status")=="filled"))
    held=sum(values.values())
    return capacity(limits,cash,cash+held,price,held=held,single=values.get(code,0),spent=spent,
                    frozen=sum(i["frozen"] for i in pending),pending=sum(i["frozen"] for i in pending if i["code"]==code),
                    minimum=200 if code.startswith("688") else 100,etf=is_etf_code(code),cfg=db.get_risk_config(),stop=stop)


def receipt(ctx, body):
    """已在券商发生的事实可在急停时补录。委托和未知状态只登记占用。"""
    db=ctx.db
    if body.get("account")!="real" or body.get("confirmed") is not True:
        raise ValueError("请本人核对实盘回执")
    def identifier(field):
        value=body.get(field)
        if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}",value):
            raise ValueError("请填写有效的委托号和回执号")
        return value
    oid=identifier("order_id")
    key="receipt:"+identifier("receipt_id")
    event=body.get("event")
    with db.transaction(immediate=True):
        prior=db.receipt(key,body)
        if prior:
            return prior
        orders=db.read_state("real:intents")
        plan=db.get_operation_plan_by_id(int(body.get("plan_id") or 0))
        if not plan or plan["code"]!=body.get("code") or body.get("side")!="BUY":
            raise ValueError("请核对买入计划及证券，卖出从持仓回填")
        row=orders.get(oid)
        if not row:
            if plan["status"]!="active" or any(i["plan_id"]==plan["id"] for i in orders.values()):
                raise ValueError("计划已结束或已有委托，请按原委托号核对")
            if event not in ("submitted","unknown","skipped"):
                raise ValueError("先登记委托或未知状态")
            qty=body.get("qty")
            if type(qty)!=int or not 0<qty<=1e8:
                raise ValueError("请核对委托股数")
            if any(r["code"]==plan["code"] for r in outstanding(db)):
                raise ValueError("同一证券已有待核对的委托")
            px=body.get("price")
            if type(px) not in (int,float) or not 0<px<1e8:
                raise ValueError("请核对委托价格")
            row=dict(order_id=oid,plan_id=plan["id"],code=plan["code"],qty=qty,price=px,filled=0,state=event)
        elif row["plan_id"]!=plan["id"]:
            raise ValueError("委托与计划不符")
        elif event=="fill":
            qty=body.get("qty")
            if (row["state"] in ("skipped","filled","rejected") or type(qty)!=int or
                    not 0<qty<=row["qty"]-row["filled"] or not body.get("filled_at") or
                    type(body.get("fee")) not in (float,int) or not 0<=body["fee"]<1e9):
                raise ValueError("请核对剩余数量、实际费用和成交时间")
            if body["filled_at"][:10]!=plan["plan_date"]:
                raise ValueError("成交日与计划不一致，请按偏差核对")
            # 不用当前的最新行情拒收已发生的迟到回执。
            result=ledger.register(ctx,dict(request_id="fill:"+key,confirmed=True,deviation=True,
                    deviation_plan_id=plan["id"],note="据券商实际回执补录 "+oid,code=plan["code"],name=plan["name"],
                    price=body["price"],qty=qty,fee=body["fee"],filled_at=body["filled_at"]),None,reconciled=True)
            row["filled"]+=qty
            row.setdefault("logs",[]).append(result["log_id"])
            if row["filled"]==row["qty"]:
                row["state"]="filled"
            elif row["state"] in OPEN:
                row["state"]="partial"
        elif row["state"] in OPEN and event in ("cancelled","expired","unknown","rejected","submitted","skipped"):
            if event in ("submitted","skipped") and row["state"]!="unknown" or row["filled"] and event in ("rejected","skipped","submitted"):
                raise ValueError("已有成交或委托，请先核对")
            row["state"]=event
        else:
            raise ValueError("无效状态变化，禁止重复委托")
        amount=row["price"]*(row["qty"]-row["filled"])
        row.update(at=tape.stamp(),label=LABELS[row["state"]],frozen=round(amount+calc_fee(amount,"BUY",plan["is_etf"],db.get_risk_config()),2) if row["state"] in OPEN else 0)
        # 回执是核对事实，任何回执都不得将历史计划重新变成可执行状态。
        status="done" if row["state"]=="filled" else row["state"]
        if plan["status"]!=status:
            db._conn.execute("UPDATE operation_plans SET status=? WHERE id=?",(status,plan["id"]))
            db.record_review("status",plan["id"],dict(status=status,previous=plan["status"],
                              receipt_id=body["receipt_id"],filled=row["filled"]))
        orders[oid]=row
        db.save_state("real:intents",orders)
        db.record_review("receipt",oid,dict(row,receipt_id=body["receipt_id"],event=event))
        db._conn.execute("UPDATE real_account SET account_version=account_version+1")
        return db.receipt(key,body,dict(ok=True,order=row))
