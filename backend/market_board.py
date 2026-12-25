"""桌面全市场行情。仅完整独立批次可翻页，不用选股池、资金上限或风险偏好过滤。"""
import math
import threading
import time
from . import market_snapshot as ms, calendar_cn as cal

_locks={scope:threading.Lock() for scope in ("ashare","etf")}


def page(db,params):
    scope=params.get("scope","ashare")
    sort=params.get("sort","pct")
    direction=params.get("direction","desc")
    board=params.get("board","")
    query=params.get("q","").strip().casefold()
    move=params.get("move","")
    limit=min(100,max(10,int(params.get("size",50))))
    current=max(1,int(params.get("page",1)))
    if (scope not in _locks or sort not in ("code","price","pct","amount","turnover","volume")
            or direction not in ("asc","desc") or not board in ("","sh","sz","30","68")
            or move not in ("","up","down","flat","missing")):
        raise ValueError("请检查市场和排序条件")
    key=ms._COMPLETE_KEY.format(scope=scope)
    warning=""
    with _locks[scope]:
        cache=db.get_kline_cache(key)
        last=db.get_kline_cache(ms._LAST_ATTEMPT_KEY.format(scope=scope))
        ttl=180 if "09:30"<=cal.now_cn().strftime("%H:%M")<"15:05" else 3600
        outdated=not cache or not ms._cache_current(cache[0]["meta"],cal.now_cn()) or time.time()-cache[1]>=ttl
        if params.get("refresh")=="1" or (outdated and (not last or time.time()-last[1]>60)):
            result=ms.fetch_market_snapshot(db,scope=scope,force_refresh=True)
            cache=db.get_kline_cache(key)
            last=db.get_kline_cache(ms._LAST_ATTEMPT_KEY.format(scope=scope))
            if not result.get("ok"):
                warning=result.get("error")
        elif last and not last[0].get("complete"):
            warning=last[0].get("error")
    if not cache or not cache[0].get("meta",{}).get("complete"):
        raise ValueError(warning or "尚无完整市场批次，请稍后重试")
    snap=cache[0]
    meta=snap["meta"]
    if not ms._cache_current(meta,cal.now_cn()):
        warning=warning or "报价日期未更新"
    reset=params.get("batch") not in (None,"",meta["batch_id"])
    if reset:
        current=1
    rows=[]
    for r in snap["rows"]:
        code=r["code"]
        if board and not code.startswith({"sh":("5","6","9"),"sz":("0","1","3")}.get(board,board)):
            continue
        if query and query not in (code+" "+r["name"]+" "+(r.get("industry") or "")).casefold():
            continue
        pct=r.get("pct")
        if move and move!=("missing" if pct is None else "up" if pct>0 else "down" if pct<0 else "flat"):
            continue
        if (r.get("source")=="tencent_quote" and code.startswith(("688","689"))
                and r.get("volume") is not None):
            # 腾讯科创板原始成交量为股，全市场展示和排序统一换为手。
            r=dict(r,volume=r["volume"]/100,volume_unit="手")
        rows.append(r)
    rows.sort(key=lambda r:r["code"])
    available=[r for r in rows if r.get(sort) is not None]
    available.sort(key=lambda r:r[sort],reverse=direction=="desc")
    ordered=available+[r for r in rows if r.get(sort) is None]
    pages=max(1,math.ceil(len(ordered)/limit))
    current=min(current,pages)
    return dict(total=len(snap["rows"]),count=len(ordered),page=current,pages=pages,reset=reset,
                rows=ordered[(current-1)*limit:current*limit],batch=meta["batch_id"],
                at=meta["finished_at"],days=meta["price_dates"],source=meta["source"],
                conflicts=sorted(last[0].get("conflicts",{})) if last else [],
                confirmed=meta.get("confirmed_closes",{}),
                warning=warning or "",priced=meta.get("priced_count"),primary=meta.get("primary_error"))
