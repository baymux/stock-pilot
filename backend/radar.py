"""交易日涨停档案、分时盯盘与研究提示。只读公开行情，不调用模型或交易引擎。"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
import math
import re
import threading
import time
import urllib.request
from http.client import HTTPException
from urllib.parse import urlsplit

from . import calendar_cn as cal, schedules
from .config import tx_symbol_of, is_etf_code, secid_of

THS = ("https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?"
       "page={page}&limit=200&field=199112,330329,9001,330325,9002,133971,133970,"
       "1968584,3475914,3541450,199216,10,330324,9003,9004&filter=HS,GEM2STAR"
       "&order_field=330324&order_type=0&date={day}")
EM = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
      "&dpt=wz.ztzt&Pageindex=0&pagesize=1000&sort=fbt:asc&date={day}")
CLS_UP_POOL = ("https://x-quote.cls.cn/quote/index/up_down_analysis?"
               "app=CailianpressWeb&os=web&sv=8.7.9&type=up_pool&way=last_px&rever=1")
MINUTE = "https://ifzq.gtimg.cn/appstock/app/minute/query?code="
FLOW = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssi_ssfx_flzjtj?daima="
FLOW_WEB = FLOW.replace("json_v2.php/", "jsonp.php/var%20moneyFlowData=/")
MINUTE_FLOW = FLOW.replace("ssi_ssfx_flzjtj", "ssx_ggzj_fszs")
# 上午、下午各 120 分钟，含各自起点。新浪默认只返回最新 60 条。
MINUTE_FLOW_CAPACITY = 2 * (120 + 1)
MAX_WEB_RECHECKS = 5
FORMAT = "%Y-%m-%d %H:%M:%S"
ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError, RuntimeError)
_locks = [threading.Lock() for _ in range(64)]
_slots = threading.BoundedSemaphore(4)
_cycle = threading.Lock()
_budget = threading.local()


class FeedIssue(ValueError):
    """可记录的诊断。只允许本地文案、已知字段名和解析后重新格式化的时刻。"""


class OpeningPending(FeedIssue):
    """当日已响应，但还没有可用的开盘分时点。"""


class DelayedTiers(FeedIssue):
    """当日四档有源时刻，但已超过时效上限。"""


def _safe_issue(exc):
    # 解析器异常常带原值、响应正文或请求参数，不能直接写入快照或任务记录。
    if isinstance(exc,FeedIssue):
        return str(exc)[:128]
    if isinstance(exc,json.JSONDecodeError):
        return "JSON 解析失败"
    if isinstance(exc,UnicodeError):
        return "字符编码异常"
    if isinstance(exc,(KeyError,IndexError)):
        return "必需字段缺失"
    if isinstance(exc,(TypeError,AttributeError)):
        return "字段类型错误"
    if isinstance(exc,OverflowError):
        return "数值超出范围"
    return "来源数据格式异常"


def _web_funds_json(body):
    # 只解析新浪个股页的固定包装及 JSON 对象，不执行脚本或任意回调。
    prefix = b"/*<script>location.href='//sina.com';</script>*/"
    payload = body.strip().removeprefix(prefix).strip()
    start = b"var moneyFlowData=("
    if len(body)>16384 or not payload.startswith(start) or not payload.endswith(b");"):
        raise FeedIssue("新浪个股页四档包装不完整")
    try:
        raw = json.loads(payload[len(start):-2].decode("gb18030"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise FeedIssue("新浪个股页四档 · "+_safe_issue(exc)) from None
    if not isinstance(raw,dict):
        raise FeedIssue("新浪个股页四档根节点类型错误")
    return raw


def _read(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer":
        "https://data.10jqka.com.cn/" if "10jqka" in url else "https://" + urlsplit(url).netloc + "/"})
    with _slots:
        remaining=getattr(_budget,"deadline",float("inf"))-time.monotonic()
        if remaining<.25:
            raise TimeoutError("本轮采集时间不足")
        with urllib.request.urlopen(req,timeout=min(4,remaining)) as resp:
            if url.startswith(FLOW_WEB):
                return _web_funds_json(resp.read(16385))
            return json.load(resp)


def _age(stamp, now):
    return (now.replace(tzinfo=None) - datetime.strptime(stamp, FORMAT)).total_seconds()


def _cached(db, key, ttl, load):
    """同键串行，失败时保留最后可信载荷，429 延长重试间隔。"""
    with _locks[hash(key) % len(_locks)]:
        now = cal.now_cn()
        state = db.read_state(key)
        # 用户早于开盘查看的旧分时不能挡住首轮，限流退避仍生效。
        boundary = now.strftime("%Y-%m-%d ") + ("13:00" if now.hour>=13 else "09:30")
        new_session = ((key.startswith(("radar:minute:", "radar:flow:")) or key=="radar:pool:"+str(now.date()))
                       and schedules.radar_open(now) and not state.get("restricted")
                       and state.get("backoff",0)<180
                       and state.get("attempt","") < boundary)
        # 上轮末批因网络失败较晚返回，不能让 55 秒负缓存挡住下一轮。
        # 只有下一次全量盯盘可以提前重试，权限错误和限流仍执行原退避。
        retry_network = (state.get("network_error") and not state.get("restricted")
                         and state.get("attempt","") < getattr(_budget,"cycle_start","")
                         and key.startswith(("radar:minute:", "radar:flow:")))
        if state and not (new_session or retry_network) and 0 <= _age(state["attempt"], now) < state.get("backoff", ttl):
            return state
        result = {"attempt": now.strftime(FORMAT)}
        try:
            data = load()
            if key.startswith("radar:flow:") and state.get("value",{}).get("source_time","") > data["source_time"]:
                current=datetime.strptime(data["source_time"],FORMAT)
                previous=datetime.strptime(state["value"]["source_time"],FORMAT)
                raise FeedIssue(f"新浪资金源时刻回退 · {current:{FORMAT}} · 上次 {previous:{FORMAT}}")
            if key.startswith("radar:minute:"):
                previous = state.get("value", {})
                if (data["market_time"] < previous.get("market_time", "")
                        or (previous.get("trade_date") == data["trade_date"] and
                            data["points"][-1]["time"] < previous["points"][-1].get("time", ""))):
                    raise FeedIssue("分时回退")
            result["value"] = data
        except ERRORS as exc:
            limited = getattr(exc, "code", None) == 429
            status=getattr(exc,"code",0)
            if not isinstance(status,int) or not 100<=status<=599:
                status=0
            cause=("接口限流，稍后再试" if limited else "来源拒绝访问，请核对权限" if status in (401,403) else
                   f"上游服务异常 HTTP {status}" if status else "网络连接中断或超时" if isinstance(exc,(OSError,HTTPException)) else
                   _safe_issue(exc))
            result.update(error=cause, restricted=status in (401,403,429),
                          invalid_data=isinstance(exc,(ValueError,KeyError,IndexError,TypeError)),
                          network_error=not status and isinstance(exc,(OSError,HTTPException)),
                          backoff=180 if limited else (600 if key.startswith("radar:funding:") else 55))
            if isinstance(exc, OpeningPending):
                result.update(opening_pending=True, backoff=6)
            if state.get("value"):
                result["value"] = state["value"]
        db.save_state(key, result)
        return result


def trade_day(now):
    day = now.date()
    if now.strftime("%H:%M") < "09:25":
        day -= timedelta(days=1)
    for _ in range(31):
        if cal.is_trading_day(day):
            return str(day)
        day -= timedelta(days=1)
    raise FeedIssue("交易日历未覆盖")


def _ths(day):
    found = {}
    for page in range(1, 11):
        raw = _read(THS.format(day=day.replace("-", ""), page=page))
        data = raw["data"]
        if raw["status_code"] != 0 or int(data["page"]["page"]) != page:
            raise FeedIssue("涨停池页码错误")
        total = int(data["page"]["total"])
        if page == 1:
            expected = total
        if total != expected or not data["info"]:
            raise FeedIssue("涨停池不完整")
        for row in data["info"]:
            code = row["code"]
            stamp = datetime.fromtimestamp(int(row["last_limit_up_time"]), cal.CN_TZ)
            if not re.fullmatch(r"\d{6}", code) or str(stamp.date()) != day or stamp > cal.now_cn().replace(tzinfo=cal.CN_TZ) + timedelta(seconds=10):
                raise FeedIssue("封板日期或代码异常")
            desc = row.get("high_days") or ""
            match = re.fullmatch(r"(\d+)天(\d+)板", desc)
            # N 天 M 板不可直接当 M 连板。
            height = 1 if desc == "首板" else None
            if match and match[1] == match[2]:
                height = int(match[1])
            tags = sorted({s.strip() for s in re.split(r"[+＋]", row.get("reason_type") or "")
                           if s.strip() not in ("", "-", "--", "其他", "暂无")})
            if code in found:
                raise FeedIssue("重复证券")
            found[code] = dict(code=code, name=row["name"], time=stamp.strftime("%H:%M:%S"),
                               concepts=tags, industry=None, height=height, pattern=desc)
        if len(found) == expected:
            return found
        if page >= int(data["page"]["count"]):
            break
    raise FeedIssue("缺页或重复代码")


def _fetch_cls_limit_up(day):
    """财联社涨停池备胎（仅提供最近一个交易日，按日期匹配后返回）。"""
    payload = _read(CLS_UP_POOL)
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise FeedIssue("财联社涨停池返回异常")
    rows = payload.get("data") or []
    found = {}
    for r in rows:
        secu = str(r.get("secu_code") or "").strip().lower()
        m_c = re.search(r"(\d{6})", secu)
        if not m_c:
            continue
        code = m_c.group(1)
        tm_full = str(r.get("time") or "").strip()
        if day and tm_full[:10] and re.fullmatch(r"\d{4}-\d{2}-\d{2}", tm_full[:10]) and tm_full[:10] != day:
            continue
        tm_hms = tm_full[11:19] if len(tm_full) >= 19 else "15:00:00"
        reason_raw = str(r.get("up_reason") or "").split("|", 1)[0].strip()
        tags = [t.strip() for t in re.split(r"[+＋、,，/]", reason_raw) if t.strip()][:6]
        height = int(r.get("limit_up_days") or 1)
        if height <= 0:
            height = 1
        found[code] = dict(
            code=code,
            name=str(r.get("secu_name") or code).strip(),
            time=tm_hms,
            concepts=tags,
            industry=None,
            height=height,
            pattern="涨停" if height == 1 else f"{height}连板",
            source="财联社备胎",
        )
    if not found:
        raise FeedIssue("财联社涨停池无匹配交易日数据")
    return found


def _pool(day):
    try:
        found = _ths(day)
    except ERRORS:
        found = {}
    em_ok = False
    try:
        data = _read(EM.format(day=day.replace("-", "")))["data"]
        em = {r["c"]: r for r in data["pool"]}
        if len(em) != int(data["tc"]):
            raise FeedIssue("东财缺页")
        em_ok = True
        if found:
            # qdate 可能是服务器当天。仅用同交易日、同代码且最后封板秒数一致的交集。
            for code, row in found.items():
                other = em.get(code)
                if not other or int(other["lbt"]) != int(row["time"].replace(":", "")):
                    continue
                if type(other.get("zbc")) is int and other["zbc"]>=0:
                    row["opens"]=other["zbc"]
                height = int(other["lbc"])
                if height > 0 and row["height"] in (None, height):
                    row["height"] = height
                if other.get("hybk") not in (None, "-", "--", ""):
                    row["industry"] = other["hybk"]
    except ERRORS:
        pass
    if not found and not em_ok:
        found = _fetch_cls_limit_up(day)
    elif not found:
        raise FeedIssue("同花顺涨停池不可用")
    return dict(day=day, rows=sorted(found.values(), key=lambda x: (-(x["height"] or 0), x["time"], x["code"])),
                fetched=cal.now_cn().strftime(FORMAT))


def pool(db, day):
    key = "radar:pool:" + day
    old = db.read_state(key).get("value", {})
    # 盘中缓存永远不能成为日终归档。
    finalized = old.get("fetched", "") >= day + " 15:05:00"
    state = _cached(db, key, 86400 if finalized else 50, lambda: _pool(day))
    result = state.get("value") or dict(day=day, rows=[], fetched=None)
    return dict(result, error=state.get("error"), provisional=(result.get("fetched") or "") < day+" 15:05:00")


def groups(rows):
    result = defaultdict(dict)
    for r in rows:
        if r["industry"]:
            result["行业", r["industry"]][r["code"]] = r["name"]
        for tag in r["concepts"]:
            result["概念", tag][r["code"]] = r["name"]
    return result


def history(db, start, end, threshold):
    today = trade_day(cal.now_cn())
    first, last = date.fromisoformat(start or today), date.fromisoformat(end or start or today)
    if not (0 <= (last-first).days <= 30 and 0 <= threshold <= 5000 and str(last) <= today
            and cal.is_calendar_known(first) and cal.is_calendar_known(last)):
        raise FeedIssue("请选择已到达的交易日期，最多 31 个自然日，数量下限为 0 到 5000")
    days = [str(first+timedelta(days=i)) for i in range((last-first).days+1)
            if cal.is_trading_day(first+timedelta(days=i))]
    if not days:
        raise FeedIssue("所选日期没有交易日")
    hits, snapshots = [], []
    with ThreadPoolExecutor(max_workers=2) as workers:
        for item in workers.map(lambda day: pool(db, day), reversed(days)):
            from . import tape
            notices=defaultdict(list)
            for row in tape.catalogue(db,"M14",item["day"]):
                notices[row["code"]].append(dict(at=row["at"],title=row["title"]))
            item=dict(item,touches=tape.catalogue(db,"limit",item["day"]),
                      rows=[dict(r,notices=notices[r["code"]]) for r in item["rows"]])
            snapshots.append(item)
            for (kind, name), codes in groups(item["rows"]).items():
                if len(codes) > threshold:
                    hits.append(dict(day=item["day"], kind=kind, name=name, count=len(codes), codes=sorted(codes)))
    hits.sort(key=lambda x: (-x["count"], x["name"]))
    previous = first - timedelta(days=1)
    while cal.is_calendar_known(previous) and not cal.is_trading_day(previous):
        previous -= timedelta(days=1)
    following = cal.next_trading_day(last)
    return dict(days=snapshots, hits=hits, threshold=threshold, latest=today,
                previous=str(previous) if cal.is_calendar_known(previous) else "",
                following=str(following) if following and str(following) <= today else "",
                source="同花顺沪深涨停池（含创业板、科创板） · 东财按日核对行业和连板",
                method="概念取当日涨停原因拆分，同股同标签每天只计一次。未匹配的行业或连板不推断。")


BENCHMARKS = ("sh000001", "sz399001", "sz399006", "sh000300")


def minute(code, *, index_symbol=None):
    symbol = index_symbol or tx_symbol_of(code)
    try:
        item = _read(MINUTE + symbol)["data"][symbol]
    except (OSError,HTTPException) as exc:
        if getattr(exc,"code",0) in (401,403,429):
            raise
        item = _read(MINUTE.replace("//ifzq","//web.ifzq") + symbol)["data"][symbol]
    quote = item["qt"][symbol]
    stamp = datetime.strptime(quote[30], "%Y%m%d%H%M%S")
    now = cal.now_cn().replace(tzinfo=None)
    day = str(stamp.date())
    prev = float(quote[4])
    if (quote[2] != code or not math.isfinite(prev) or prev <= 0 or not cal.is_trading_day(stamp.date())
            or item["data"]["date"] != quote[30][:8] or stamp > now+timedelta(seconds=10)):
        raise FeedIssue("分时证券或日期不符")
    points = []
    # 腾讯科创板以股报告成交量，普通沪深个股和 ETF 以手报告。
    factor = 1 if not index_symbol and code.startswith(("688","689")) else 100
    vol = amount = 0
    last = ""
    for raw in item["data"]["data"]:
        t, p, v, a = raw.split()[:4]
        hm = datetime.strptime(t, "%H%M").strftime("%H:%M")
        if not ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00"):
            continue
        # 接口以区间终点标注未完成的一分钟，不能展示为未来成交。
        if hm > stamp.strftime("%H:%M"):
            continue
        price, volume, total = float(p), float(v), float(a)
        if (hm <= last or not all(math.isfinite(x) for x in (price, volume, total))
                or price <= 0 or volume < vol or total < amount):
            raise FeedIssue("分时顺序或量价不符")
        points.append(dict(time=day+" "+hm, hm=hm, price=price, volume=volume-vol,
                           amount=round(total-amount, 2), cum_shares=volume*factor,
                           avg_price=round(total/(volume*factor), 4) if volume else price,
                           pct=round((price/prev-1)*100, 2)))
        vol, amount, last = volume, total, hm
    if not points or vol <= 0:
        if day == str(now.date()) and now.strftime("%H:%M") == "09:30":
            raise OpeningPending(f"等待开盘分时 · 源报价 {stamp:%H:%M:%S} · 尚无有效成交点")
        raise FeedIssue("缺少有效分时")
    if not all(math.isfinite(float(quote[i])) and float(quote[i]) > 0 for i in (3,6)):
        raise FeedIssue("最新价或成交量异常")
    if index_symbol:
        # 指数必须保留交易所前缀。例如上证指数与平安银行有相同的数字代码。
        return dict(symbol=symbol, name=quote[1], trade_date=day, pre_close=prev, last=float(quote[3]),
                    points=[dict(time=p["time"], hm=p["hm"], price=p["price"]) for p in points],
                    market_time=stamp.strftime(FORMAT))
    # 最新报价有独立源时戳，未完成分钟不能充当已收线的点。
    fields = str(quote[35]).split("/") if len(quote)>35 and quote[35] else []
    current_amount = None
    amount_gap = "金额字段缺失" if not fields else "金额字段格式错误"
    if len(fields)==3:
        try:
            value = float(fields[2])
            if not math.isfinite(value) or value<=0:
                amount_gap = "成交额无效"
            elif float(fields[0])!=float(quote[3]):
                amount_gap = "金额字段与报价价格不符"
            elif float(fields[1])!=float(quote[6]):
                amount_gap = "金额字段与报价成交量不符"
            else:
                current_amount = value
                amount_gap = ""
        except ValueError:
            pass
    return dict(code=code, name=quote[1], decimal=3 if is_etf_code(code) else 2, is_etf=is_etf_code(code),
                trade_date=day, pre_close=prev, points=points, market_time=stamp.strftime(FORMAT),
                source="腾讯分时", fetched_at=now.strftime(FORMAT),
                volume_unit="股" if factor==1 else "手", shares=float(quote[6])*factor,
                quote_amount=current_amount, quote_amount_gap=amount_gap, last=float(quote[3]))


def _fund_field(row,key,*,text=False):
    # key 只来自下方固定字段列表。缺失、空值、类型、格式分别诊断，不带值。
    if key not in row:
        raise FeedIssue("新浪资金字段缺失 · "+key)
    v=row[key]
    if v is None or (isinstance(v,str) and not v.strip()):
        raise FeedIssue("新浪资金字段为空 · "+key)
    if text and isinstance(v,str):
        return v
    if text or type(v) not in (str,float,int):
        raise FeedIssue("新浪资金字段类型错误 · "+key)
    try:
        n=float(v)
    except (ValueError,OverflowError):
        raise FeedIssue("新浪资金数字格式错误 · "+key) from None
    if not math.isfinite(n):
        raise FeedIssue("新浪资金数值非有限 · "+key)
    return n


def _fund_time(row):
    if not isinstance(row,dict):
        raise FeedIssue("新浪资金记录类型错误")
    day=_fund_field(row,"opendate",text=True)
    tick=_fund_field(row,"ticktime",text=True)
    try:
        return datetime.strptime(day+" "+tick,FORMAT)
    except ValueError:
        try:
            datetime.strptime(day,"%Y-%m-%d")
        except ValueError:
            raise FeedIssue("新浪资金时间格式错误 · opendate") from None
        raise FeedIssue("新浪资金时间格式错误 · ticktime") from None


def _sina_funds(code, *, web=False):
    # 新浪个股资金页的 gettime=1 提供交易日与秒级时刻。HTTP 响应时间不是行情时间。
    try:
        raw = _read((FLOW_WEB if web else FLOW) + tx_symbol_of(code) + "&gettime=1")
    except (json.JSONDecodeError,UnicodeError) as exc:
        raise FeedIssue("新浪四档 · "+_safe_issue(exc)) from None
    at = _fund_time(raw)
    name = _fund_field(raw,"name",text=True)
    now = cal.now_cn().replace(tzinfo=None)
    if at > now or not cal.is_trading_day(at.date()):
        raise FeedIssue("新浪资金时刻超前或非交易日")
    parts = []
    for i in range(4):
        incoming, outgoing = (_fund_field(raw,f"r{i}_{side}") for side in ("in","out"))
        total = _fund_field(raw,f"r{i}")
        if min(incoming,outgoing,total)<0 or incoming+outgoing>total+1:
            raise FeedIssue(f"新浪第 {i+1} 档成交金额异常 · r{i}_in、r{i}_out、r{i}")
        parts.append(dict(incoming=incoming, outgoing=outgoing, total=total))
    net = _fund_field(raw,"netamount")
    incoming = sum(p["incoming"] for p in parts)
    outgoing = sum(p["outgoing"] for p in parts)
    price, shares = _fund_field(raw,"trade"), _fund_field(raw,"volume")
    if min(price,shares)<=0:
        raise FeedIssue("新浪资金非正数 · "+("trade" if price<=0 else "volume"))
    if (not all(math.isfinite(n) for n in (incoming,outgoing,sum(p["total"] for p in parts)))
            or incoming+outgoing<=0 or abs(net-incoming+outgoing)>1 or abs(net)>shares*price*1.5):
        raise FeedIssue("新浪四档流入减流出与净额不符 · netamount")
    return dict(code=code, name=name, tick_price=price, shares=shares,
                net=round(net,2), incoming=round(incoming,2), outgoing=round(outgoing,2),
                parts=parts, total=sum(p["total"] for p in parts), source_time=at.strftime(FORMAT),
                fetched=now.strftime(FORMAT), source="新浪财经", unit="元")


def _align_funds(value, series):
    """以已到时的分钟点和最新报价夹住资金时刻，检查累计量额，不插值或移用其他时段。"""
    now = cal.now_cn().replace(tzinfo=None)
    tick = datetime.strptime(value["source_time"],FORMAT)
    stamp = tick.strftime(FORMAT)
    day = series["trade_date"]
    if stamp[:10]!=day or day!=trade_day(now):
        raise FeedIssue("新浪资金跨日 · "+stamp)
    if not ("09:30:00"<=stamp[11:]<="11:30:00" or "13:00:00"<=stamp[11:]<="15:00:00"):
        raise FeedIssue("新浪资金不在连续行情时段 · "+stamp)
    etf = series["is_etf"]
    if value["code"]!=series["code"] or (value["name"]!=series["name"] and not (
            etf and value["name"].endswith("ETF") and series["name"].startswith(value["name"]))):
        raise FeedIssue("新浪资金与腾讯证券名称不符")
    age = (_flow_cutoff(now,day)-tick).total_seconds()
    if age < 0:
        raise FeedIssue("新浪资金时刻超前 · "+stamp)
    if age > 180:
        raise DelayedTiers("新浪资金延迟超过 180 秒 · "+stamp)
    price, shares, total = value["tick_price"], value["shares"], value["total"]
    lot = 1 if series.get("volume_unit")=="股" else 100
    points = series["points"]
    anchors = []
    amount = 0
    for p in points:
        amount += p["amount"]
        if p["time"]>=day+" 09:30":
            anchors.append((p["time"]+":00",p["cum_shares"],p["price"],amount))
    if series.get("quote_amount") is not None:
        anchors.append((series["market_time"],series["shares"],series["last"],series["quote_amount"]))
    # 腾讯按手取整，允许一手的量额尾差。资金时刻必须落在相邻分钟点之间，或与报价精确匹配。
    def same(a):
        return abs(a[1]-shares)<=lot and a[2]==price and abs(a[3]-total)<=price*lot+1
    exact = [a for a in anchors if abs(_age(a[0],tick))<=60 and same(a)]
    if exact:
        chosen = min(exact, key=lambda a: abs(_age(a[0],tick)))
        aligned = [chosen[0][11:]]
        method = "量价额匹配"
    else:
        before = [a for a in anchors if a[0]<stamp]
        after = [a for a in anchors if a[0]>stamp]
        # 同秒核对失败时不把量价额冲突误报为缺时点。只列核验维度，不记录原值。
        def reject(reason):
            same_time=[a for a in anchors if a[0]==stamp]
            if stamp==series["market_time"] and series.get("quote_amount") is None:
                issue=series.get("quote_amount_gap")
                if issue not in ("金额字段缺失","金额字段格式错误","成交额无效",
                                 "金额字段与报价价格不符","金额字段与报价成交量不符"):
                    issue="成交额缺失或无效"
                reason="同刻腾讯报价"+issue+"（qt[35]）"
            elif same_time:
                a=same_time[-1]
                failed=[label for label,bad in (
                    ("成交量",abs(a[1]-shares)>lot),("价格",a[2]!=price),
                    ("累计成交额",abs(a[3]-total)>price*lot+1)) if bad]
                reason="同刻"+"、".join(failed)+"不符"
            raise FeedIssue("资金无法对齐 · "+reason+" · "+stamp)
        if not before or not after:
            if stamp>series["market_time"]:
                reject("无可匹配时点，资金晚于腾讯报价")
            if not after and series.get("quote_amount") is None:
                reject("无可匹配时点，腾讯最新成交额缺失或无效")
            reject("无可匹配时点，缺少"+("前" if not before else "后")+"侧报价")
        lo,hi = before[-1],after[0]
        if not 0 < _age(lo[0],datetime.strptime(hi[0],FORMAT))<=60:
            reject("无可匹配时点，相邻报价间隔超限")
        if hi[1]<lo[1] or hi[3]<lo[3]:
            reject("腾讯相邻报价累计量或金额回退")
        failed=[label for label,bad in (
            ("成交量",not lo[1]-lot<=shares<=hi[1]+lot),
            ("累计成交额",not lo[3]-lot*price-1<=total<=hi[3]+lot*price+1),
            ("价格",min(abs(price/a[2]-1) for a in (lo,hi))>.005)) if bad]
        if failed:
            reject("相邻时点"+"、".join(failed)+"不符")
        aligned = [lo[0][11:],hi[0][11:]]
        method = "相邻时点量价额核对"
    return dict(value,kind="tiers",aligned=aligned,alignment=method,
                review_only=etf or not exact or stamp>series["market_time"],
                close=stamp[11:]=="15:00:00" and points[-1]["hm"]=="15:00")


def _flow(code, series):
    primary = _sina_funds(code)
    try:
        return _align_funds(primary,series)
    except DelayedTiers as delayed:
        # 仅盘中自动任务对过期 A 股补查一次。两种返回使用同一方法与参数，
        # 各自完整对账，不拼字段。权限、限流或任一核对失败均不改判为通过。
        slots = getattr(_budget,"web_rechecks",None)
        if (series["is_etf"] or slots is None or not schedules.radar_open(cal.now_cn())
                or _budget.deadline-time.monotonic()<5 or not slots.acquire(blocking=False)):
            raise
        try:
            other = _sina_funds(code,web=True)
            matched = _align_funds(other,series)
        except (ValueError,KeyError,IndexError,TypeError,OverflowError) as exc:
            reason = _safe_issue(exc)
            raise FeedIssue(f"{delayed}，个股页复核未通过 · {reason}") from None
        return dict(matched,source="新浪财经 · 个股页",review_only=True,
                    primary_source_time=primary["source_time"])


def _flow_cutoff(now,day):
    # 午休与盘后只核对最近的交易端点。
    now=now.replace(tzinfo=None)
    hm=now.strftime("%H:%M")
    if day!=str(now.date()) or hm>="15:00":
        return datetime.fromisoformat(day+" 15:00:00")
    if "11:30"<=hm<"13:00":
        return now.replace(hour=11,minute=30,second=0,microsecond=0)
    return now


def _minute_funds(code, series):
    # 新浪分时资金只有累计流入、流出、净额，不构造四档，永远仅供观察。
    # 最新点在前，跨分钟翻页可能造成重复或遗漏，单次请求完整交易日并核对总数。
    url=MINUTE_FLOW+tx_symbol_of(code)+f"&page=1&num={MINUTE_FLOW_CAPACITY}"
    response=_read(url)
    if not isinstance(response,(list,tuple)) or len(response)!=2:
        raise FeedIssue("新浪资金分时分页结构错误")
    count,records=response
    if (type(count) not in (int,str) or not re.fullmatch(r"[0-9]{1,3}",str(count))
            or int(count)>MINUTE_FLOW_CAPACITY or not isinstance(records,list)):
        raise FeedIssue("新浪资金分时总数或明细格式异常")
    if len(records)!=int(count):
        raise FeedIssue(f"新浪资金分时缺页 · 收到 {len(records)}/{int(count)} 条")
    if not records:
        raise FeedIssue("新浪资金分时暂无记录")
    now=cal.now_cn()
    day=series["trade_date"]
    cutoff=_flow_cutoff(now,day)
    if day!=trade_day(now) or series["code"]!=code:
        raise FeedIssue("新浪资金分时证券或日期不符")
    times={}
    for r in records:
        if not isinstance(r,dict):
            raise FeedIssue("新浪分时资金记录类型错误")
        stamp=_fund_field(r,"opendate",text=True)+" "+_fund_field(r,"ticktime",text=True)
        if stamp in times or r["opendate"]!=day:
            raise FeedIssue("新浪资金分时跨日或重复")
        times[stamp]=r
    amount=0
    points=[]
    for p in series["points"]:
        amount+=p["amount"]
        at=p["time"]+":00"
        if at in times and at<=series["market_time"] and 0<=_age(at,cutoff)<=180:
            points.append((at,p["price"],amount))
    if not points:
        raise FeedIssue("新浪没有近 180 秒的已完成同刻分时")
    # 仅接受同一分钟同价、流入流出可对账且披露净额占比与腾讯累计成交额一致的点。
    for at,price,total in reversed(points):
        row=times[at]
        trade,buy,sell,net,ratio=(_fund_field(row,k) for k in
            ("trade","inamount","outamount","netamount","ratioamount"))
        if (not all(math.isfinite(x) for x in (trade,buy,sell,net,ratio))
                or min(buy,sell)<0 or abs(buy-sell-net)>.01 or abs(ratio)>1):
            raise FeedIssue("新浪分时流入、流出和净额不符")
        if (trade!=price or total<=0 or buy+sell<=0 or buy+sell>total+price*100
                or round(100*net/total,2)!=round(100*ratio,2)):
            continue
        return dict(code=code,net=round(net,2),incoming=round(buy,2),outgoing=round(sell,2),
                    source="新浪财经 · 分时累计",source_time=at,fetched=now.strftime(FORMAT),
                    unit="元",aligned=[at[11:]],alignment="同分钟价格及净额占比匹配",
                    review_only=True,close=at[11:]=="15:00:00",kind="minute",ratio=ratio)
    raise FeedIssue("新浪分时与腾讯同刻价格或成交额待核")


def _funds_observation(db, series, kind):
    code=series["code"]
    load=_flow if kind=="tiers" else _minute_funds
    state=_cached(db,"radar:flow:"+kind+":"+code,45,lambda:load(code,series))
    if state.get("error"):
        return None,state["error"],bool(state.get("invalid_data"))
    value=state["value"]
    if not _fresh_funds(value,series["trade_date"],cal.now_cn()):
        return None,"资金日期不符或源时刻已过期",True
    return value,"",False


def _fresh_funds(value,day,now):
    return (value["source_time"][:10]==day and day==trade_day(now)
            and 0<=_age(value["source_time"],_flow_cutoff(now,day))<=180)


def _closed_day(now):
    # 只允许最新已结束且过了收盘核验窗口的交易日。
    return trade_day(now if now.strftime("%H:%M") >= "15:05" else now.replace(hour=0,minute=0))


def _net_record(code, day, parts, source, at):
    net, large, extra = map(float, parts)
    if (not all(math.isfinite(v) for v in (net,large,extra))
            or abs(net-large-extra) > .01 or not (net or large or extra)):
        raise FeedIssue("主力净额与大单、超大单不符或缺少有效分项")
    return dict(code=code, day=day, net=net, large=large, extra=extra, source=source,
                unit="元", source_time=at, fetched=cal.now_cn().strftime(FORMAT))


def _east_flow(code, day, kind):
    secid=secid_of(code)
    if kind=="quote":
        data=_read("https://push2.eastmoney.com/api/qt/stock/get?fltt=2&invt=2"
                   "&fields=f57,f58,f86,f135,f136,f137,f138,f139,f140,f141,f142,f143,f146,f149&secid="+secid)["data"]
        at=datetime.fromtimestamp(data["f86"],cal.CN_TZ)
        if (data["f57"]!=code or str(at.date())!=day or at.hour<15 or at>cal.now_cn()):
            raise FeedIssue("资金快照不在目标收盘日")
        for start in (135,138,141):
            a,b,c=(float(data["f"+str(i)]) for i in range(start,start+3))
            if not all(math.isfinite(v) for v in (a,b,c)) or min(a,b)<0 or abs(a-b-c)>.01:
                raise FeedIssue("买卖分项与净额不符")
        return _net_record(code,day,(data["f137"],data["f143"],data["f140"]),
                           "东方财富 · 盘后资金快照",at.strftime(FORMAT))
    daily=kind=="daily"
    base=("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?lmt=10&klt=101"
          if daily else "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get?lmt=0&klt=1")
    data=_read(base+f"&secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56")["data"]
    if data["code"]!=code or str(data.get("market",secid[0]))!=secid[0]:
        raise FeedIssue("资金证券不符")
    target=day if daily else day+" 15:00"
    rows=[line.split(",") for line in data["klines"] if line.startswith(target+",")]
    if len(rows)!=1:
        raise FeedIssue("无已完成日数据或收盘记录不唯一")
    _,net,_,_,large,extra=rows[0][:6]
    return _net_record(code,day,(net,large,extra),"东方财富 · "+("日资金" if daily else "15:00 累计资金"),target)


def daily_flow(code):
    now=cal.now_cn()
    day=_closed_day(now)
    # 盘中不使用未完成的当日累计资金，也不以旧日期的任意一条填补。
    methods=["daily"]
    if day==trade_day(now) and now.strftime("%H:%M")>="15:05":
        methods.extend(["minute","quote"])
    errors=[]
    for method in methods:
        try:
            return dict(_east_flow(code,day,method),fallback=method!="daily")
        except ERRORS as exc:
            if getattr(exc,"code",None) in (401,403,429):
                raise
            errors.append(exc)
    if all(isinstance(e,(OSError,HTTPException)) for e in errors):
        raise errors[-1]
    raise FeedIssue(f"{day} 无已完成日数据通过核验")


def _daily_observation(db,code):
    target=_closed_day(cal.now_cn())
    key="radar:closed:"+code+":"+target
    saved=db.read_state(key)
    if saved.get("code")==code and saved.get("day")==target:
        return saved,""
    state=_cached(db,"radar:funding:"+code+":"+target,3600,lambda:daily_flow(code))
    result=state.get("value") or {}
    if result.get("day")==target and result.get("code")==code and not state.get("error"):
        db.save_state(key,result)
        return result,""
    return None,state.get("error") or "未取得目标日资金"


_dc_lock=threading.Lock()


def _dc_fallback(db,quotes,day):
    """仅按交易日查询已配置的东财转发源，不发送账户、持仓或关注范围。"""
    from . import datasources as ds, credentials
    from .profiles import fingerprint
    missing=[q for q in quotes if not q.get("daily") and not is_etf_code(q["code"])]
    if not missing:
        return ""
    token=str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return "未配置 Tushare 东财日资金源"
    key="radar:dc:"+day
    mark=fingerprint(token)
    fields="ts_code,trade_date,name,close,net_amount,buy_lg_amount,buy_elg_amount"
    with _dc_lock:
        state=db.read_state(key)
        now=cal.now_cn()
        if state.get("mark")!=mark or now.timestamp()>=state.get("until",0):
            state=dict(mark=mark,until=now.timestamp()+1800,at=now.strftime(FORMAT))
            try:
                response=ds._tushare_call(token,"moneyflow_dc",{"trade_date":day.replace("-","")},fields,timeout=4)
                status=ds._tushare_code(response)
                if status:
                    cause="permission" if status==40203 else credentials.classify(response.get("msg"),status)
                    state["reason"]="Tushare 东财日资金 · "+credentials.LABELS[cause]
                    if cause in ("permission","quota","auth"):
                        state["until"]=now.timestamp()+86400
                else:
                    table=response["data"]
                    if table["fields"]!=fields.split(","):
                        raise ValueError("日资金字段变化")
                    records={}
                    for row in table["items"]:
                        if len(row)!=7 or row[1]!=day.replace("-",""):
                            continue
                        symbol=row[0]
                        records[symbol]=row if symbol not in records else None
                    state["records"]=records
            except ERRORS as exc:
                state["reason"]="Tushare 东财日资金 · "+credentials.LABELS[credentials.classify(exc,getattr(exc,"code",0))]
            db.save_state(key,state)
    if state.get("reason"):
        return state["reason"]
    bad=[]
    for q in missing:
        code=q["code"]
        row=state["records"].get(ds._ts_code(code))
        try:
            if not row or not math.isfinite(float(row[3])) or float(row[3])<=0:
                raise ValueError("缺失有效收盘价")
            if q.get("trade_date")==day and q.get("points") and q["points"][-1]["hm"]=="15:00" and float(row[3])!=q["points"][-1]["price"]:
                raise ValueError("收盘价不符")
            # moneyflow_dc 金额为万元，普通 moneyflow 的主动买卖净额不能混用。
            result=_net_record(code,day,[round(float(n)*10000,2) for n in row[4:]],
                               "东方财富 · Tushare 日资金",day)
            result.update(fetched=state["at"],fallback=True)
        except (ValueError,TypeError,OverflowError):
            bad.append(code)
            continue
        db.save_state("radar:closed:"+code+":"+day,result)
        q.update(daily=result,daily_error="")
    return "Tushare 未返回可对账记录 · "+"、".join(bad) if bad else ""


def current_series(s, now):
    if not s.get("points") or s["trade_date"] != trade_day(now):
        return False
    stamp = s["points"][-1]["time"]+":00"
    if schedules.radar_open(now):
        return bool(s.get("market_time")) and -10 <= _age(stamp,now) <= 180 and -10 <= _age(s["market_time"],now) <= 180
    return now.strftime("%H:%M")<"15:05" or s["points"][-1]["time"][11:16]=="15:00"


def cached_minute(db, code):
    return _cached(db, "radar:minute:"+code, 45, lambda: minute(code))


def observe_code(db, code):
    cache = cached_minute(db, code)
    s = cache.get("value")
    if cache.get("opening_pending"):
        daily,daily_error=_daily_observation(db,code)
        return dict(code=code,name=(s or {}).get("name",code),error=cache["error"],points=[],
                    flow=None,daily=daily,daily_error=daily_error,opening_pending=True)
    if not s:
        daily,daily_error=_daily_observation(db,code)
        return dict(code=code, name=code, error=cache["error"], points=[], flow=None,
                    daily=daily,daily_error=daily_error)
    stale = not current_series(s, cal.now_cn())
    reason = cache.get("error") or ("分时延迟，保留旧图" if stale else "")
    flow, gap, cumulative, cumulative_gap = None, "", None, ""
    if not reason:
        flow,gap,invalid=_funds_observation(db,s,"tiers")
        if invalid:
            # 独立资料。四档仍然缺失，不进入覆盖、排行、分析或决策。
            cumulative,cumulative_gap,_=_funds_observation(db,s,"minute")
    daily,daily_error=_daily_observation(db,code)
    return dict(s,error=reason,flow=flow,daily=daily,daily_error=daily_error,flow_gap=gap,
                minute_funds=cumulative,minute_funds_gap=cumulative_gap)


def _observe_safe(db, code, deadline, cycle_start, web_rechecks=None):
    _budget.deadline=deadline
    _budget.cycle_start=cycle_start
    _budget.web_rechecks=web_rechecks
    try:
        if time.monotonic()>=deadline:
            return dict(code=code,name=code,points=[],flow=None,error="本轮采集超时，等下轮重试")
        return observe_code(db,code)
    except ERRORS as exc:
        return dict(code=code,name=code,points=[],flow=None,error="该证券采集异常 · "+type(exc).__name__)
    finally:
        del _budget.deadline
        del _budget.cycle_start
        del _budget.web_rechecks


def analyse(snapshot, quotes, prior, now):
    """只生成可复查的证据和风险提示，不改变资金分配或下单许可。"""
    day = snapshot["day"]
    rows = snapshot["rows"] if not snapshot.get("error") else []
    by_code = {r["code"]:r for r in rows}
    highest = max((r["height"] or 0 for r in rows), default=0)
    sectors = groups(rows)
    same = prior.get("day") == day
    events = {e["id"]:e for e in prior.get("events", [])} if same else {}
    at = now.strftime(FORMAT)
    def event(key, kind, when, title, detail, codes):
        events.setdefault(key, dict(id=key, kind=kind, at=when, title=title, detail=detail, codes=sorted(codes)))
    for row in rows:
        h = row["height"]
        if h and h >= 2:
            event("board:"+row["code"]+":"+row["time"], "个股", day+" "+row["time"], row["name"],
                  f"最近封板 · {h} 连板", [row["code"]])
    for (kind, name), codes in sectors.items():
        if len(codes) >= 3:
            event(f"{kind}:{name}:"+",".join(sorted(codes)), "板块", snapshot["fetched"], name,
                  f"{kind}中 {len(codes)} 只涨停，达到 3 只聚集线", codes)
    for q in quotes:
        code = q["code"]
        notes = []
        if q["error"]:
            q.update(analysis="分时不可用，暂停判断", evidence=[q["error"]])
            continue
        points = q["points"]
        last = points[-1]
        notes.append(f'{last["time"]} 价格 {last["price"]}，较昨收 {last["pct"]:+.2f}%')
        delta = None
        if len(points) >= 6 and _age(points[-6]["time"]+":00",
                datetime.strptime(last["time"], "%Y-%m-%d %H:%M")) == 300:
            delta = (last["price"]/points[-6]["price"]-1)*100
            notes.append(f"近 5 分钟 {delta:+.2f}%")
            direction = "up" if delta > 0 else "down"
            prefix = f"speed:{code}:{direction}:"
            duplicate = any(k.startswith(prefix) and 0 <= _age(e["at"], datetime.strptime(
                last["time"], "%Y-%m-%d %H:%M")) < 300 for k,e in events.items())
            if abs(delta) >= 1 and not duplicate:
                event(prefix+last["time"], "个股", last["time"]+":00", q["name"],
                      f"5 分钟涨跌 {delta:+.2f}%，绝对值达到 1%", [code])
        else:
            notes.append("连续 5 分钟样本不足")
        row = by_code.get(code)
        if row:
            notes.append("最近封板 "+row["time"]+" · "+(f'{row["height"]} 连板' if row["height"] else "高度待核验"))
            for (kind, name), members in sectors.items():
                if code in members:
                    notes.append(f"{kind} {name} · {len(members)} 只涨停")
        flow = q["flow"]
        if flow:
            notes.append(f'{flow["source"]}四档 {flow["source_time"]} · {flow["fetched"]} 采集，净额 {flow["net"]:+,.2f} 元 · {flow["alignment"]}')
        else:
            notes.append("资金未核实 · "+(q.get("flow_gap") or "暂无数据"))
        if q.get("daily"):
            daily = q["daily"]
            notes.append(f'东财 {daily["day"]} 主力净额 {daily["net"]:+,.2f} 元，仅作历史对照')
        if flow and flow.get("review_only"):
            notes.append("ETF 场内成交资金仅供观察，不是申赎额，不参与交易评分" if q.get("is_etf")
                         else "资金仅供观察，不参与交易评分")
        if not rows:
            notes.append("涨停池未核验")
        if row:
            label = "封板集中，关注开板回落" if any(code in m and len(m)>=3 for m in sectors.values()) else "已封板，留意开板"
        elif delta is not None and abs(delta) >= 1:
            label = "短时急涨，留意回落" if delta > 0 else "短时急跌，核查风险"
        else:
            label = "继续观察"
        if flow and not flow.get("review_only"):
            if flow["net"] < 0 and last["pct"] > 0:
                label += " · 价格上涨但资金净流出"
            else:
                label += " · 资金" + ("净流入" if flow["net"] > 0 else "净流出" if flow["net"] < 0 else "持平")
        q.update(analysis=label, evidence=notes)
    leaders = []
    for kind in ("行业", "概念"):
        counts = [(len(c), name) for (k, name), c in sectors.items() if k == kind]
        if counts:
            size, name = max(counts)
            leaders.append(f"{kind} {name} {size} 只")
    headline = (f"涨停 {len(rows)} 只 · 已核实最高 {highest or '未知'} 板" if rows else "涨停池待核验")
    headline += "".join(" · "+v for v in leaders)
    return dict(day=day, at=at, summary=headline, quotes=quotes, pool_at=snapshot["fetched"],
                boards=by_code,
                pool_error=snapshot.get("error"), events=sorted(events.values(), key=lambda e:e["at"], reverse=True)[:200])


def capture_close(db,day):
    """只归档有完整分时的样本。每日收盘后最多尝试三轮缺失标的。"""
    from . import tape, auto_watch
    codes=set(auto_watch.POOL)
    codes.update(x["code"] for x in db.list_watchlist()+db.list_positions()+db.list_holdings())
    state=db.read_state("minutes:closing")
    if state.get("day")!=day:
        state=dict(day=day,attempts=0,complete=[])
    good=set(state["complete"]) & codes
    def save(code):
        sample=cached_minute(db,code)
        q=sample.get("value")
        if (sample.get("error") or not q or q.get("trade_date")!=day or q["code"]!=code
                or q["points"][0]["hm"]!="09:30" or len(tape.regular(q["points"]))!=240):
            return None
        tape.save_series(db,q)
        return code
    if state["attempts"]<3 and codes-good:
        with ThreadPoolExecutor(max_workers=2) as workers:
            good.update(filter(None,workers.map(save,sorted(codes-good))))
        state.update(attempts=state["attempts"]+1,complete=sorted(good),missing=sorted(codes-good))
        db.save_state("minutes:closing",state)
    return len(good),len(codes)


def refresh(db, focus=None, *, manual=False):
    requested=cal.now_cn()
    with _cycle:
        now = cal.now_cn()
        day = trade_day(now)
        prior = db.read_state("radar:last")
        if (focus is None and prior.get("day")==day and prior.get("at","")>requested.strftime(FORMAT)
                and prior.get("observation")):
            return prior
        deadline=time.monotonic()+48 if schedules.radar_open(now) else float("inf")
        snapshot = pool(db, day)
        watch = [w["code"] for w in db.list_watchlist()]
        leaders = [r["code"] for r in snapshot["rows"][:3]]
        focus = prior.get("focus", "") if focus is None else focus
        held=[h["code"] for h in db.list_holdings()+db.list_positions()]
        codes = list(dict.fromkeys(held+watch+leaders+([focus] if focus else [])))
        # 极端慢源导致未轮到的证券，下次优先。返回顺序仍为持仓、自选、梯队、关注。
        delayed={q["code"] for q in prior.get("quotes",[]) if (q.get("error") or "").startswith("本轮采集超时")}
        order=sorted(codes,key=lambda c:c not in delayed)
        web_rechecks = (threading.Semaphore(MAX_WEB_RECHECKS)
                        if not manual and schedules.radar_open(now) else None)
        with ThreadPoolExecutor(max_workers=4) as workers:
            def collect(c):
                return _observe_safe(db,c,deadline,"" if manual else now.strftime(FORMAT),web_rechecks)
            by_code = {q["code"]:q for q in workers.map(collect,order)}
            pending = [c for c in order if by_code[c].get("opening_pending")]
            retried = []
            if not manual and pending and now.strftime("%H:%M:%S") < "09:30:15" and schedules.radar_open(now):
                # 仅重取已有当日响应、首点尚未到时的证券。收盘旧图不作今日证据。
                time.sleep(6)
                if (cal.now_cn().strftime("%Y-%m-%d %H:%M")==day+" 09:30"
                        and db.get_risk_config().get("radar_enabled",True) and time.monotonic()<deadline):
                    retried=pending
                    by_code.update({q["code"]:q for q in workers.map(collect,retried)})
            quotes = [by_code[c] for c in codes]
        expected=_closed_day(now)
        try:
            alternate=_dc_fallback(db,quotes,expected)
        except ERRORS:
            alternate="东财日资金备用源未通过核验"
        if trade_day(cal.now_cn())!=day or _closed_day(cal.now_cn())!=expected:
            raise ValueError("采集期间交易日或收盘窗口改变，等待下轮")
        captured=cal.now_cn()
        for q in quotes:
            if not q["error"] and not current_series(q,captured):
                q.update(error="采集完毕时分时已过期，暂停判断",flow=None,minute_funds=None)
            for key in ("flow","minute_funds"):
                if q.get(key) and not _fresh_funds(q[key],day,captured):
                    q[key]=None
                    q[key+"_gap"]="采集完毕时资金源时刻已过期"
        result = analyse(snapshot, quotes, prior, captured)
        result["daily_fallback"]=alternate
        result["gaps"] = [q["code"] for q in quotes if q["error"] or not q["flow"]]
        result["unverified"] = sum(not x["industry"] or not x["concepts"] or not x["height"]
                                   for x in snapshot["rows"])
        result.update(focus=focus, names={r["code"]:r["name"] for r in snapshot["rows"]}, watch_count=len(watch),covered=sum(q["code"] in watch and not q["error"] for q in quotes),
                      scope=dict(holdings=sorted(set(held)),watch=watch,leaders=leaders))
        from . import tape, advice
        with db.transaction(immediate=True):
            for q in quotes:
                tape.save_series(db,q)
            muted=set(db.read_state("muted").get("codes",[]))
            alerts=db.read_state("radar:alerts")
            seen=set(alerts.get("seen",[])) if alerts.get("day")==day else set()
            rows=alerts.get("rows",[]) if alerts.get("day")==day else []
            new=[]
            for event in result["events"]:
                event.setdefault("captured",result["at"])
                event["muted"]=bool(muted.intersection(event["codes"]))
                if event["id"] not in seen and not event["muted"]:
                    live = schedules.radar_open(now) and 0 <= _age(event["at"],cal.now_cn()) <= 180
                    new.append(dict(event,live=live))
                seen.add(event["id"])
                tape.archive(db,"R03",tape.fingerprint([sorted(event["codes"]),event["at"],event["title"]]),
                             event["at"],"本地雷达",{k:v for k,v in event.items() if k not in ("muted","captured")})
            db.save_state("radar:alerts",dict(day=day,seen=sorted(seen),rows=(new+rows)[:200]))
            times=[q["market_time"] for q in quotes if not q["error"]]
            minutes=[q["points"][-1]["time"] for q in quotes if not q["error"]]
            result["observation"]=dict(quote_start=min(times,default=""),quote_end=max(times,default=""),
                opening_waited=pending,opening_retried=retried,
                opening_pending=[q["code"] for q in quotes if q.get("opening_pending")],
                tiers_count=sum((q.get("flow") or {}).get("kind")=="tiers" for q in quotes),
                tiers_times={q["code"]:q["flow"]["source_time"] for q in quotes if q.get("flow")},
                tiers_gaps={q["code"]:q["flow_gap"] for q in quotes if q.get("flow_gap")},
                tiers_rechecked=[q["code"] for q in quotes if (q.get("flow") or {}).get("primary_source_time")],
                minute_net_count=sum(bool(q.get("minute_funds")) for q in quotes),
                minute_from=min(minutes,default=""),minute_through=max(minutes,default=""),
                captured=result["at"],new_alerts=len(new),valid=len(times),total=len(quotes),
                daily_day=expected,daily_count=sum(bool(q.get("daily")) for q in quotes))
            db.save_state("radar:last", result)
            advice.publish(db,result)
        return result


def view(db, focus="", manual=False):
    if focus and not re.fullmatch(r"[0365]\d{5}|159\d{3}", focus):
        raise ValueError("请输入沪深六位代码")
    now = cal.now_cn()
    job = schedules.policy(db.get_risk_config(), "radar", now)
    data = db.read_state("radar:last")
    # 浏览器轮询只读。无人值守采集与收盘复核分别由后台领取运行资格。
    if manual:
        data = refresh(db, focus, manual=True)
    if not data:
        summary="等待后台采集，可手动刷新" if job["enabled"] else "任务已暂停，可手动刷新"
        data = dict(day=trade_day(now), at="尚无快照", summary=summary, focus="",
                    quotes=[], events=[], watch_count=len(db.list_watchlist()), covered=0,
                    pool_error="尚未采集", unverified=0)
    muted=set(db.read_state("muted").get("codes",[]))
    from . import tape
    events=[]
    stocks={q["code"] for q in data["quotes"]}
    for e in tape.catalogue(db,"R03",data["day"]):
        if not stocks.intersection(e["codes"]) and "本地雷达" not in e["sources"]:
            continue
        events.append(dict(e,id=e["subject"],captured=e["first_seen"],kind=e.get("kind") or
                           ("个股" if len(e["codes"])==1 else "板块"),detail=e.get("detail") or e["source"],
                           muted=bool(muted.intersection(e["codes"]))))
    gaps=[]
    with db.transaction():
        logs=db._conn.execute("""SELECT payload FROM review_journal WHERE kind='job' AND ref='radar'
                                ORDER BY id DESC LIMIT 500""").fetchall()
    for entry in logs:
        record=json.loads(entry[0])
        if record.get("state")=="gap" and record["at"].startswith(data["day"]):
            end=datetime.fromisoformat(record["at"])
            start=end-timedelta(seconds=record["seconds"])
            if end.hour>=13 and start.hour<13:
                start-=timedelta(minutes=90)
            gaps.append(dict(start=start.strftime(FORMAT),end=record["at"],seconds=record["seconds"]))
    alerts=db.read_state("radar:alerts")
    data=dict(data,alerts=alerts.get("rows",[]) if alerts.get("day")==data["day"] else [],interruptions=gaps,events=events[:200] if events else data["events"])
    job["next"]=schedules.next_time(job,db.read_state("timer:radar"),now)
    job["worker"]=schedules.worker_status(now)
    job["last"]=db.read_state("timer:radar").get("started")
    return dict(data=data, job=job, runs=db.read_state("runs:radar").get("rows", [])[:15],
                now=cal.now_cn().strftime(FORMAT))


def context(db, code):
    state = db.read_state("radar:last")
    row = next((q for q in state.get("quotes", []) if q["code"] == code), None)
    board = state.get("boards", {}).get(code)
    if not row and not board:
        return None
    related = [e for e in state["events"] if code in e["codes"]]
    if not row:
        row = dict(analysis="曾在本轮涨停池，留意开板风险",
                   evidence=["最近封板 "+board["time"], board["industry"] or "行业未核验",
                             " · ".join(board["concepts"]) or "概念未核验", "未纳入本轮分时和资金抽样"])
    stale = state["day"] != trade_day(cal.now_cn()) or _age(state["at"], cal.now_cn()) > 180
    return dict(at=state["at"], summary=state["summary"], stale=stale,
                analysis=("历史快照 · " if stale else "")+row["analysis"],
                evidence=row["evidence"], events=[e for e in related if e["kind"] == "个股"][:3] +
                [e for e in related if e["kind"] == "板块"][:3])


def market_strip(db):
    now = cal.now_cn()
    day = trade_day(now)

    def fetch(symbol):
        res = _cached(db, "radar:minute:"+symbol, 60, lambda: minute(symbol[2:], index_symbol=symbol))
        item = res.get("value")
        if not item or item["trade_date"] != day or item["symbol"] != symbol:
            return dict(symbol=symbol, error=res.get("error") or "当日指数未更新")
        gap = res.get("error")
        if schedules.market_open(now) and _age(item["market_time"], now) > 180:
            gap = gap or "指数延迟"
        if gap and not schedules.market_open(now) and item["market_time"][11:16]>="15:00" and item["points"][-1]["hm"]=="15:00":
            return dict(item,error=None,warning=gap,cached_close=True)
        return dict(item, error=gap)

    with ThreadPoolExecutor(max_workers=4) as workers:
        items = list(workers.map(fetch, BENCHMARKS))
    return dict(day=day, items=items, source="腾讯分时")


def stock_preview(db, code):
    """临时查看某股，不写入盯盘关注或自选列表。"""
    if not re.fullmatch(r"[0365]\d{5}|159\d{3}", code):
        raise ValueError("只支持沪深证券代码")
    return observe_code(db, code)
