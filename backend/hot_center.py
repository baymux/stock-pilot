# -*- coding: utf-8 -*-
from __future__ import annotations

"""当前热门 5 合 1 数据引擎（纯 Python 3.9 标准库）。

聚合 5 个已验证的实时官方源：
1. 沪深热股：同花顺热股榜 + 本机腾讯批量行情补齐真实实时价格
2. 每日炒作题材：同花顺竞题材（题材热度 + 标签 + 催化事件 + 龙头股连板）
3. 热门话题：东财股吧热议（标题 + 摘要 + 阅读/讨论 + 关联 A 股/ETF）
4. 重大事件时间轴：韭研公社投资日历（按月查询 + 自动打上 A 股板块标签）
5. 财经日历：财联社日历（重要事件 / 宏观数据前值预期今值 / 全球休市提醒）
"""

from datetime import datetime, timedelta
import hashlib
import json
import re
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

from . import calendar_cn as cal
from .market import fetch_tencent_batch_quotes
from .policy_news import tag_policy_sectors

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

_WEEKDAYS_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _ttl(open_sec: float, closed_sec: float) -> float:
    return open_sec if cal.market_open(cal.now_cn()) else closed_sec


def _get_cached(key: str, ttl: float, refresh: bool) -> dict[str, Any] | None:
    if refresh:
        return None
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and (time.time() - hit[0]) < ttl:
            return dict(hit[1])
    return None


def _set_cached(key: str, payload: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), dict(payload))


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _opt_float(val: Any) -> float | None:
    if val is None or val == "" or val == "-":
        return None
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return None


def _weekday_cn(date_str: str) -> str:
    try:
        dt = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        return _WEEKDAYS_CN[dt.weekday()]
    except Exception:
        return ""


def _http_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 10.0,
) -> Any:
    hdr = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json,text/plain,*/*;q=0.8",
    }
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, headers=hdr, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


# ---- 1. 沪深热股（同花顺热榜 + 腾讯实时现价补齐） ----

def parse_ths_hot_stocks(raw_list: list[dict[str, Any]], *, limit: int = 50) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_list or [], 1):
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name or not re.fullmatch(r"\d{6}", code):
            continue
        mkt = int(row.get("market") or 0)
        exchange = "SH" if mkt == 17 else ("SZ" if mkt == 33 else "")
        tag = row.get("tag") if isinstance(row.get("tag"), dict) else {}
        pop_tag = str(tag.get("popularity_tag") or "").strip()
        concepts = [str(c).strip() for c in (tag.get("concept_tag") or []) if str(c).strip()][:3]
        items.append(
            {
                "rank": int(row.get("order") or idx),
                "code": code,
                "name": name,
                "exchange": exchange,
                "price": None,
                "change_pct": _opt_float(row.get("rise_and_fall")),
                "heat": round(_to_float(row.get("rate")), 0),
                "rank_change": int(_to_float(row.get("hot_rank_chg"), 0)),
                "popularity_tag": pop_tag,
                "concept_tags": concepts,
            }
        )
        if len(items) >= limit:
            break
    return items


def fetch_hot_stocks_cn(*, limit: int = 50, refresh: bool = False) -> dict[str, Any]:
    cache_key = f"stocks:{limit}"
    hit = _get_cached(cache_key, _ttl(90.0, 600.0), refresh)
    if hit:
        return hit
    url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock?stock_type=a&type=hour&list_type=normal"
    try:
        data = _http_json(url, headers={"Referer": "https://dq.10jqka.com.cn/"})
    except Exception as exc:
        return {"ok": False, "error": f"沪深热股获取失败：{exc}"}
    raw_list = ((data or {}).get("data") or {}).get("stock_list") or [] if isinstance(data, dict) else []
    items = parse_ths_hot_stocks(raw_list, limit=limit)
    if items:
        try:
            quotes = fetch_tencent_batch_quotes([x["code"] for x in items], timeout=6)
            for it in items:
                q = quotes.get(it["code"])
                if not q:
                    continue
                if q.get("price"):
                    it["price"] = round(float(q["price"]), 2)
                if it["change_pct"] is None:
                    for key in ("pct_chg", "change_pct", "pct"):
                        if q.get(key) is not None:
                            it["change_pct"] = round(float(q[key]), 2)
                            break
        except Exception:
            pass

    res = {
        "ok": True,
        "items": items,
        "total": len(items),
        "source": "同花顺热榜 + 腾讯行情",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set_cached(cache_key, res)
    return res


# ---- 2. 每日炒作题材（同花顺竞题材） ----

def parse_concept_events(raw_days: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = []
    for d in raw_days or []:
        dt = str(d.get("date") or "")[:10]
        if not dt:
            continue
        events: list[dict[str, Any]] = []
        total_heat = 0.0
        for ev in d.get("eventList") or []:
            title = str(ev.get("title") or "").strip()
            if not title:
                continue
            heat = round(_to_float(ev.get("heat")), 0)
            total_heat += heat
            themes = [
                {
                    "name": str(t.get("showName") or t.get("indexName") or "").strip(),
                    "type": str(t.get("type") or "concept").strip(),
                }
                for t in (ev.get("themes") or [])
                if str(t.get("showName") or t.get("indexName") or "").strip()
            ][:5]
            leaders: list[dict[str, Any]] = []
            for st in ev.get("topStocks") or []:
                sc = str(st.get("stockCode") or "").strip()
                sn = str(st.get("stockName") or "").strip()
                if not sc or not sn:
                    continue
                chg = st.get("risePercent")
                if chg is None:
                    chg = st.get("changeRate")
                chg_f: float | None = None
                if chg not in (None, "", "-"):
                    try:
                        raw_chg = float(chg)
                        if abs(raw_chg) <= 0.45:
                            chg_f = round(raw_chg * 100.0, 2)
                        else:
                            chg_f = round(raw_chg, 2)
                    except (TypeError, ValueError):
                        chg_f = None
                board_tag = str(st.get("limitUpDesc") or st.get("boardDesc") or st.get("tag") or "").strip()
                if not board_tag and st.get("continueDay"):
                    board_tag = f"{st['continueDay']}板"
                leaders.append(
                    {
                        "code": sc,
                        "name": sn,
                        "change_pct": chg_f,
                        "board_tag": board_tag,
                    }
                )
            events.append(
                {
                    "event_id": str(ev.get("eventId") or ""),
                    "title": title,
                    "heat": heat,
                    "direction": str(ev.get("investmentDirection") or "").strip(),
                    "themes": themes,
                    "leaders": leaders[:4],
                }
            )
        events.sort(key=lambda x: x["heat"], reverse=True)
        days.append(
            {
                "date": dt,
                "weekday": _weekday_cn(dt),
                "event_count": len(events),
                "total_heat": round(total_heat, 0),
                "events": events,
            }
        )
    return days


def fetch_concept_events(*, date: str = "", refresh: bool = False) -> dict[str, Any]:
    clean_dt = str(date or "").strip()[:10]
    cache_key = f"themes:{clean_dt or 'latest'}"
    hit = _get_cached(cache_key, _ttl(180.0, 900.0), refresh)
    if hit:
        return hit
    url = "https://news.10jqka.com.cn/app/concept_v2_api/open/api/concept/event/jtcsm/v1/event/list"
    if clean_dt:
        url += "?date=" + urllib.parse.quote(clean_dt)
    try:
        data = _http_json(
            url,
            headers={"Origin": "https://news.10jqka.com.cn", "Referer": "https://news.10jqka.com.cn/"},
        )
    except Exception as exc:
        return {"ok": False, "error": f"每日炒作题材获取失败：{exc}"}
    raw_days = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
    days = parse_concept_events(raw_days)
    res = {
        "ok": True,
        "days": days,
        "source": "同花顺竞题材",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set_cached(cache_key, res)
    return res


# ---- 3. 热门话题（东财股吧热议） ----

def parse_hot_topics(raw_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for row in raw_list or []:
        htid = row.get("htid")
        title = str(row.get("nickname") or row.get("name") or "").strip()
        desc = str(row.get("desc") or row.get("introduction") or "").strip()
        if not title and desc:
            title = desc[:30]
        if not htid or not title:
            continue
        stocks: list[dict[str, str]] = []
        seen: set[str] = set()
        for st in row.get("stock_list") or []:
            qc = str(st.get("qcode") or "").strip()
            nm = str(st.get("name") or "").strip()
            qm = str(st.get("qmarket") or "")
            if not re.fullmatch(r"\d{6}", qc) or not nm or qc in seen:
                continue
            # 过滤指数代码（qmarket == "-1" 或上证/深成等）
            if st.get("market") == "-1" or qc in ("000001", "399001", "399006", "000300", "000905", "000852"):
                if "指数" in nm or "成指" in nm or "沪深300" in nm:
                    continue
            if qm in ("0", "1", "2") or qc.startswith(("5", "159", "60", "00", "30", "688")):
                seen.add(qc)
                stocks.append({"code": qc, "name": nm})
            if len(stocks) >= 5:
                break
        items.append(
            {
                "htid": str(htid),
                "title": title,
                "desc": desc,
                "clicks": int(_to_float(row.get("clickNumber"), 0)),
                "posts": int(_to_float(row.get("postNumber"), 0)),
                "stocks": stocks,
                "url": f"https://gubatopic.eastmoney.com/topic_v3.html?htid={htid}",
            }
        )
    return items


def fetch_hot_topics(*, size: int = 20, refresh: bool = False) -> dict[str, Any]:
    cache_key = f"topics:{size}"
    hit = _get_cached(cache_key, _ttl(180.0, 900.0), refresh)
    if hit:
        return hit
    form = urllib.parse.urlencode(
        {"param": f"ps={size}&p=1&type=0", "path": "newtopic/api/Topic/HomePageListRead", "env": "2"}
    ).encode("utf-8")
    try:
        data = _http_json(
            "https://gubatopic.eastmoney.com/interface/GetData.aspx?path=newtopic/api/Topic/HomePageListRead",
            headers={
                "Origin": "https://gubatopic.eastmoney.com",
                "Referer": "https://gubatopic.eastmoney.com/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=form,
        )
    except Exception as exc:
        return {"ok": False, "error": f"热门话题获取失败：{exc}"}
    raw_list = data.get("re") if isinstance(data, dict) and isinstance(data.get("re"), list) else []
    items = parse_hot_topics(raw_list)
    res = {
        "ok": True,
        "items": items,
        "total": len(items),
        "source": "东方财富股吧",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set_cached(cache_key, res)
    return res


# ---- 4. 重大事件时间轴（韭研公社投资日历） ----

_TL_NOISE_PATTERNS = (
    re.compile(r"更多早报内容可前往[\"“']?AI助手[\"”']?内查看[!！。]?\s*", re.I),
    re.compile(r"注[：:]\s*以上信息均来自网络[^。！？\n]*[。！？]?\s*"),
    re.compile(r"以上内容仅供参考[，,]\s*不(?:构成|作为)投资(?:建议|依据)[。！？]?\s*"),
)


def _clean_timeline_content(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    for pat in _TL_NOISE_PATTERNS:
        txt = pat.sub("", txt)
    txt = re.sub(r"[ \t\u3000]{2,}", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def parse_invest_timeline(raw_days: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = []
    for d in raw_days or []:
        dt = str(d.get("date") or "")[:10]
        if not dt:
            continue
        events: list[dict[str, Any]] = []
        for ev in d.get("list") or []:
            title = str(ev.get("title") or "").strip()
            if not title:
                continue
            content = _clean_timeline_content(str(ev.get("content") or ""))
            events.append(
                {
                    "id": str(ev.get("article_id") or ""),
                    "title": title,
                    "content": content,
                    "sectors": tag_policy_sectors(f"{title} {content}"),
                }
            )
        if events:
            days.append(
                {
                    "date": dt,
                    "weekday": _weekday_cn(dt),
                    "events": events,
                }
            )
    days.sort(key=lambda x: x["date"])
    return days


def get_upcoming_timeline_context(
    *,
    days_ahead: int = 7,
    limit: int = 10,
    today_str: str = "",
) -> dict[str, Any]:
    """返回今日及未来 N 天重大催化事件摘要与高频关联板块，供自选复核等模块引用。"""
    try:
        base_dt = datetime.strptime(str(today_str or "").strip()[:10], "%Y-%m-%d") if today_str else datetime.now()
        start_s = base_dt.strftime("%Y-%m-%d")
        end_dt = base_dt + timedelta(days=max(0, int(days_ahead)))
        end_s = end_dt.strftime("%Y-%m-%d")
        months = [start_s[:7]]
        if end_s[:7] != months[0]:
            months.append(end_s[:7])

        merged_days: list[dict[str, Any]] = []
        for ym in months:
            res = fetch_invest_timeline(year_month=ym, refresh=False)
            if isinstance(res, dict) and res.get("ok"):
                merged_days.extend(res.get("days") or [])

        events: list[dict[str, Any]] = []
        sec_counts: dict[str, int] = {}
        seen: set[tuple[str, str]] = set()
        for d in sorted(merged_days, key=lambda x: str(x.get("date") or "")):
            dt = str(d.get("date") or "")[:10]
            if not dt or dt < start_s or dt > end_s:
                continue
            for ev in d.get("events") or []:
                title = str(ev.get("title") or "").strip()
                if not title or (dt, title) in seen:
                    continue
                seen.add((dt, title))
                sectors = [str(s) for s in (ev.get("sectors") or []) if str(s).strip()]
                for s in sectors:
                    sec_counts[s] = sec_counts.get(s, 0) + 1
                excerpt = re.sub(r"\s+", " ", str(ev.get("content") or "")).strip()[:120]
                events.append(
                    {
                        "date": dt,
                        "weekday": str(d.get("weekday") or ""),
                        "title": title,
                        "sectors": sectors,
                        "excerpt": excerpt,
                    }
                )
                if len(events) >= max(1, int(limit)):
                    break
            if len(events) >= max(1, int(limit)):
                break

        focus_sectors = [
            k for k, _ in sorted(sec_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        ]
        return {
            "ok": bool(events),
            "start_date": start_s,
            "end_date": end_s,
            "events": events,
            "focus_sectors": focus_sectors,
            "source": "韭研公社",
        }
    except Exception:
        return {"ok": False, "events": [], "focus_sectors": []}


def fetch_invest_timeline(*, year_month: str = "", refresh: bool = False) -> dict[str, Any]:
    ym = str(year_month or "").strip()[:7]
    if not re.fullmatch(r"\d{4}-\d{2}", ym):
        ym = datetime.now().strftime("%Y-%m")
    cache_key = f"timeline:{ym}"
    hit = _get_cached(cache_key, _ttl(600.0, 1800.0), refresh)
    if hit:
        return hit
    ts = str(int(time.time() * 1000))
    tok = hashlib.md5(f"Uu0KfOB8iUP69d3c:{ts}".encode("utf-8")).hexdigest()
    body = json.dumps({"date": ym, "grade": "0"}).encode("utf-8")
    try:
        data = _http_json(
            "https://app.jiuyangongshe.com/jystock-app/api/v1/timeline/list",
            headers={
                "Origin": "https://www.jiuyangongshe.com",
                "Referer": "https://www.jiuyangongshe.com/timeline",
                "Content-Type": "application/json",
                "platform": "3",
                "X-Requested-With": "XMLHttpRequest",
                "timestamp": ts,
                "token": tok,
            },
            data=body,
        )
    except Exception as exc:
        return {"ok": False, "error": f"重大事件时间轴获取失败：{exc}"}
    raw_days = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
    days = parse_invest_timeline(raw_days)
    res = {
        "ok": True,
        "month": ym,
        "days": days,
        "source": "韭研公社",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set_cached(cache_key, res)
    return res


# ---- 5. 财经日历（财联社） ----

def parse_cls_calendar(raw_days: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = []
    for d in raw_days or []:
        dt = str(d.get("calendar_day") or "")[:10]
        if not dt:
            continue
        items: list[dict[str, Any]] = []
        for row in d.get("items") or []:
            econ = row.get("economic") if isinstance(row.get("economic"), dict) else None
            ev = row.get("event") if isinstance(row.get("event"), dict) else None
            ct = str(row.get("calendar_time") or "")
            hm = ct[11:16] if len(ct) >= 16 and ct[11:16] != "00:00" else "全天"
            if econ:
                title = str(econ.get("title") or "").strip()
                if not title:
                    continue
                items.append(
                    {
                        "id": str(row.get("id") or ""),
                        "time": hm,
                        "kind": "economic",
                        "title": title,
                        "country": str(econ.get("country") or "").strip(),
                        "important": bool(row.get("mark_red") or int(_to_float(econ.get("star"), 0)) >= 3),
                        "star": int(_to_float(econ.get("star"), 0)),
                        "previous": str(econ.get("previous") or "").strip(),
                        "consensus": str(econ.get("consensus") or "").strip(),
                        "actual": str(econ.get("actual") or "").strip(),
                    }
                )
            elif ev:
                title = str(ev.get("title") or "").strip()
                if not title:
                    continue
                is_holiday = "休市" in title
                items.append(
                    {
                        "id": str(row.get("id") or ""),
                        "time": hm,
                        "kind": "holiday" if is_holiday else "event",
                        "title": title,
                        "country": str(ev.get("country") or "").strip(),
                        "important": bool(row.get("mark_red")),
                        "star": int(_to_float(ev.get("star"), 0)),
                        "previous": "",
                        "consensus": "",
                        "actual": "",
                    }
                )
        if items:
            days.append(
                {
                    "date": dt,
                    "weekday": str(d.get("week") or _weekday_cn(dt)),
                    "items": items,
                }
            )
    return days


def fetch_cls_calendar(*, refresh: bool = False) -> dict[str, Any]:
    cache_key = "calendar"
    hit = _get_cached(cache_key, _ttl(600.0, 1800.0), refresh)
    if hit:
        return hit
    url = "https://www.cls.cn/api/calendar/web/list?app=CailianpressWeb&flag=0&os=web&sv=8.4.6&type=0&sign=4b839750dc2f6b803d1c8ca00d2b40be"
    try:
        data = _http_json(url, headers={"Origin": "https://www.cls.cn", "Referer": "https://www.cls.cn/"})
    except Exception as exc:
        return {"ok": False, "error": f"财经日历获取失败：{exc}"}
    raw_days = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
    days = parse_cls_calendar(raw_days)
    res = {
        "ok": True,
        "days": days,
        "source": "财联社",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set_cached(cache_key, res)
    return res


def clear_hot_center_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
