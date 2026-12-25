"""可独立核验的公开资料。保留披露日和获取时间，不能替代成交逐笔或盘中交易证据。"""
from collections import defaultdict
from datetime import date,datetime
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo
import math
from . import radar,calendar_cn as cal


def _report(name,order,filters="",size=1000):
    args=dict(reportName=name,columns="ALL",sortColumns=order,sortTypes=-1,
              pageSize=size,pageNumber=1,source="WEB",client="WEB")
    if filters:
        args["filter"]=filters
    payload=radar._read("https://datacenter-web.eastmoney.com/api/data/v1/get?"+urlencode(args))
    data=payload.get("result")
    if not data or not payload.get("success") or not data.get("data"):
        raise ValueError("未取到公开披露批次，请稍后重试")
    if len(data["data"])!=min(size,int(data["count"])):
        raise ValueError("资料批次缺页")
    return data


def billboard():
    name="RPT_DAILYBILLBOARD_DETAILSNEW"
    day=_report(name,"TRADE_DATE",size=1)["data"][0]["TRADE_DATE"][:10]
    if day>radar._closed_day(cal.now_cn()) or not cal.is_trading_day(date.fromisoformat(day)):
        raise ValueError("龙虎榜披露日期尚未核实")
    def load(report):
        data=_report(report,"TRADE_ID",f"(TRADE_DATE='{day}')")
        if data["pages"]!=1 or any(x["TRADE_DATE"][:10]!=day for x in data["data"]):
            raise ValueError("龙虎榜缺页或跨日")
        return data["data"]
    entries=load(name)
    seats=defaultdict(list)
    for side in ("BUY","SELL"):
        for x in load("RPT_BILLBOARD_DAILYDETAILS"+side):
            if not x.get("OPERATEDEPT_NAME"):
                continue
            seats[str(x["TRADE_ID"]),x["SECURITY_CODE"],side].append(x["OPERATEDEPT_NAME"])
    rows=[]
    rejected=[]
    for x in entries:
        code=x["SECURITY_CODE"]
        ref=str(x["TRADE_ID"])
        buy=seats[ref,code,"BUY"]
        sell=seats[ref,code,"SELL"]
        net=x["BILLBOARD_NET_AMT"]
        if (not buy or not sell or net is None or x["BILLBOARD_BUY_AMT"] is None or x["BILLBOARD_SELL_AMT"] is None
                or abs(x["BILLBOARD_BUY_AMT"]-x["BILLBOARD_SELL_AMT"]-net)>.011):
            rejected.append(code)
            continue
        rows.append(dict(code=code,name=x["SECURITY_NAME_ABBR"],reason=x["EXPLANATION"],buy=buy,sell=sell,
                         event_id=ref,net=net,unit="元",at=day+" 00:00:00",precision="交易日",
                         source="东方财富 · 龙虎榜及买卖席位"))
    if not rows or len(set(x["event_id"] for x in rows))!=len(rows):
        raise ValueError("未取得能与席位匹配的唯一龙虎榜记录")
    for r in rows:
        r["partial"]=len(rows)!=len(entries)
        r["source"]+=f" · 核实 {len(rows)}/{len(entries)} 条"
        if rejected:
            r["source"]+=" · 席位或金额不符，排除 "+"、".join(rejected[:10])
    return rows


def margin():
    rows=[]
    for x in _report("RPTA_RZRQ_LSHJ","DIM_DATE",size=20)["data"]:
        day=x["DIM_DATE"][:10]
        if day>radar._closed_day(cal.now_cn()) or not cal.is_trading_day(date.fromisoformat(day)):
            raise ValueError("两融日期不符")
        if x["RZYE"]+x["RQYE"]!=x["RZRQYE"] or x["RZMRE"]-x["RZCHE"]!=x["RZJME"]:
            raise ValueError("两融披露分项不符")
        rows.append(dict(name="市场两融汇总",balance=x["RZYE"],short=x["RQYE"],net=x["RZJME"],
                         finance_day=day,short_day=day,at=day+" 00:00:00",precision="交易日",
                         unit="元",source="东方财富 · 融资融券汇总"))
    return rows


def indices():
    symbols=["hkHSI","us.DJI","us.IXIC","us.INX"]
    with urlopen("https://qt.gtimg.cn/q="+",".join(symbols),timeout=5) as response:
        lines=response.read(32000).decode("gb18030").splitlines()
    rows=[]
    for line in lines:
        symbol,_,body=line.partition("=")
        symbol=symbol[2:]
        if symbol not in symbols:
            continue
        fields=body.strip('"; ').split("~")
        if len(fields)<33 or fields[2]!=symbol[2:]:
            continue
        zone="Asia/Hong_Kong" if symbol.startswith("hk") else "America/New_York"
        when=datetime.fromisoformat(fields[30].replace("/","-")).replace(tzinfo=ZoneInfo(zone))
        price,previous,pct=map(float,(fields[3],fields[4],fields[32]))
        if (when>cal.now_cn() or not all(math.isfinite(x) for x in (price,previous,pct))
                or min(price,previous)<=0 or abs((price/previous-1)*100-pct)>.015):
            continue
        rows.append(dict(symbol=symbol,name=fields[1],zone="香港" if zone.startswith("Asia") else "纽约",
                         session=when.strftime("%Y-%m-%d %H:%M:%S")+" 当地报价，交易状态待核",
                         at=when.astimezone(cal.CN_TZ).strftime(radar.FORMAT),pct=pct,
                         source="腾讯延时报价 · 北京时间"))
    if not rows:
        raise ValueError("指数报价未返回可核验的当地时间或涨跌幅")
    for row in rows:
        row["partial"]=len(rows)!=len(symbols)
    return rows


def touches():
    """按收盘状态归类。炸板池没有炸板时刻，不能把第一次触板当成炸板时间。"""
    day=radar._closed_day(cal.now_cn())
    key=day.replace("-","")
    rows={}
    rejected=set()
    def clock(raw):
        t=datetime.strptime(str(raw).zfill(6),"%H%M%S").strftime("%H:%M:%S")
        if not ("09:25:00"<=t<="11:30:00" or "13:00:00"<=t<="15:00:00"):
            raise ValueError("触板时间异常")
        return t
    for endpoint,broken in (("getTopicZTPool",False),("getTopicZBPool",True)):
        data=radar._read(radar.EM.replace("getTopicZTPool",endpoint).format(day=key))["data"]
        if str(data["qdate"])!=key or len(data["pool"])!=int(data["tc"]):
            raise ValueError("收盘涨停池或炸板池日期不符、缺页")
        for item in data["pool"]:
            code=item["c"]
            opens=item["zbc"]
            first=clock(item["fbt"])
            last=None if broken else clock(item["lbt"])
            if (code in rows or type(opens)!=int or opens<0 or (last and last<first)
                    or (broken and not 0<item["p"]<item["ztp"])):
                rejected.add(code)
                continue
            rows[code]=dict(code=code,name=item["n"],status="炸板" if broken else "回封" if opens else "封住",
                            first_touch=first,last_seal=last,opens=opens,at=day+" 15:00:00",
                            source="东方财富 · 收盘炸板池" if broken else "东方财富 · 收盘涨停池")
    for code in rejected:
        rows.pop(code,None)
    if rejected and not rows:
        raise ValueError("触板数据未通过核对")
    for item in rows.values():
        item["partial"]=bool(rejected)
        if rejected:
            item["exclusions"]="状态或价格冲突，排除 "+"、".join(sorted(rejected))
    return list(rows.values())
