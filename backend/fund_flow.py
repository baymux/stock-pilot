# -*- coding: utf-8 -*-
from __future__ import annotations

"""行业板块 + 概念题材 主力资金流向引擎（纯 Python 3.9 标准库）。

数据源优先级：
1. 东方财富 `https://data.eastmoney.com/dataapi/bkzj/getbkzj`（稳定 HTTP 200）：
   - 行业：`code=m:90+s:4`（128 个行业）
   - 概念：`code=m:90+t:3`（576 个概念）
   - 成分股：`code=b:{bk_code}`
   - 并发合并 `key=f62`（主力净流入元）与 `key=f3`（涨跌幅×100）
2. 新浪财经 `MoneyFlow.ssl_bkzj_bk` 自动兜底（当东财不可用时无缝回退）。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

from . import calendar_cn as cal

EM_BKZJ_URL = "https://data.eastmoney.com/dataapi/bkzj/getbkzj"
TENCENT_RANK_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
SINA_BKZJ_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

_EM_CODE_MAP = {
    "industry": "m:90+s:4",
    "concept": "m:90+t:3",
}

_SINA_FENLEI_MAP = {
    "industry": "0",
    "concept": "1",
}

NOISE_CONCEPT_NAMES: frozenset[str] = frozenset(
    {
        "融资融券", "基金重仓", "基金减仓", "深股通", "沪股通", "MSCI中国", "富时罗素",
        "标准普尔", "大盘股", "中盘股", "小盘股", "HS300_", "深成500", "上证180",
        "上证380", "中证500", "中证1000", "深证100R", "证金持股", "机构重仓",
        "昨日涨停", "昨日连板", "昨日触板", "昨日涨停_含一字", "昨日连板_含一字",
        "百元股", "破净股", "低价股", "回购计划", "预盈预增", "预亏预减", "转债标的",
        "QFII重仓", "社保重仓", "险资重仓", "北向", "AB股", "AH股", "ST股", "ST板块",
        "创业板综", "科创板做市股", "参股新三板", "茅指数", "宁组合", "内参",
        "长江三角", "京津冀", "成渝特区", "西部大开发", "粤港自贸", "上海自贸",
        "深圳特区", "雄安新区", "浙江", "广东", "北京", "江苏", "山东", "福建", "上海",
        "注册制次新股", "次新股", "高送转", "股权激励", "定增预案", "举牌", "GDR",
        "B股", "CDR", "含可转债", "含B股", "含H股", "创投", "低市盈率", "低市净率",
        "高股息", "上证50_", "央视50_", "创业板指", "沪深300", "科创50",
    }
)

NOISE_CONCEPT_PREFIXES: tuple[str, ...] = (
    "昨日", "HS300", "MSCI", "上证", "深证", "深成", "中证", "创业板", "科创板", "ST", "含", "预盈", "预亏", "机构",
)

_NOISE_CONCEPT_RE = re.compile(
    r"^(?:\d{4}|(?:题材|反转|绩优|亏损|活跃|高价|低价|超跌|强势|蓝筹|成长|价值|周期|白马|微盘|小盘|中盘|大盘|破发|破净)股$)"
    r"|季报|年报|半年报|中报|扭亏|首亏|预增|预减|预亏|预盈"
    r"|(?:保险|社保|QFII|私募|基金|券商|险资|外资|证金|养老金|机构)(?:新进|重仓|减仓|增仓)"
    r"|(?:增持|减持)计划|疑似减持|定增破发|长期破净|破净股|历史新高|历史新低|近期新高|近期新低|百日新高"
)

_CACHE_LOCK = threading.RLock()
_OVERVIEW_CACHE: dict[str, Any] = {}
_OVERVIEW_CACHE_AT = 0.0
_CONST_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

OVERVIEW_CACHE_TTL = 60.0
CONST_CACHE_TTL = 60.0
OFF_HOURS_CACHE_TTL = 1800.0


def _active_ttl(open_sec: float) -> float:
    return open_sec if cal.market_open(cal.now_cn()) else OFF_HOURS_CACHE_TTL


def is_noise_concept(name: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return True
    if n in NOISE_CONCEPT_NAMES:
        return True
    for pref in NOISE_CONCEPT_PREFIXES:
        if n.startswith(pref):
            return True
    if _NOISE_CONCEPT_RE.search(n):
        return True
    return False


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _http_get_json(url: str, *, referer: str, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": referer,
            "Accept": "application/json,text/plain,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return json.loads(raw.decode("utf-8", errors="ignore"))


def _fetch_em_bkzj(code_param: str, *, key: str = "f62", timeout: float = 8.0) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode({"key": key, "code": code_param})
    url = f"{EM_BKZJ_URL}?{qs}"
    data = _http_get_json(url, referer="https://data.eastmoney.com/", timeout=timeout)
    if not isinstance(data, dict) or data.get("rc") != 0:
        return []
    diff = (data.get("data") or {}).get("diff") or []
    return diff if isinstance(diff, list) else []


def _fetch_em_board_flow(kind: str, *, timeout: float = 8.0) -> list[dict[str, Any]]:
    code_param = _EM_CODE_MAP.get(kind)
    if not code_param:
        return []
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_flow = pool.submit(_fetch_em_bkzj, code_param, key="f62", timeout=timeout)
        f_chg = pool.submit(_fetch_em_bkzj, code_param, key="f3", timeout=timeout)
        flow_rows = f_flow.result()
        try:
            chg_rows = f_chg.result()
        except Exception:
            chg_rows = []
    if not flow_rows:
        return []

    chg_map: dict[str, float] = {}
    for r in chg_rows:
        code = str(r.get("f12") or "").strip()
        if code and r.get("f3") not in (None, "", "-"):
            chg_map[code] = round(_to_float(r.get("f3")) / 100.0, 2)

    out: list[dict[str, Any]] = []
    for r in flow_rows:
        code = str(r.get("f12") or "").strip()
        name = str(r.get("f14") or "").strip()
        if not code or not name:
            continue
        out.append(
            {
                "code": code,
                "name": name,
                "net_inflow": round(_to_float(r.get("f62")), 2),
                "change_pct": chg_map.get(code),
                "is_noise": is_noise_concept(name) if kind == "concept" else False,
            }
        )
    out.sort(key=lambda x: x["net_inflow"], reverse=True)
    return out


def _fetch_sina_board_flow(kind: str, *, timeout: float = 8.0) -> list[dict[str, Any]]:
    fenlei = _SINA_FENLEI_MAP.get(kind, "0")
    rows_map: dict[str, dict[str, Any]] = {}
    for asc in ("0", "1"):
        qs = urllib.parse.urlencode(
            {"page": "1", "num": "40", "sort": "netamount", "asc": asc, "fenlei": fenlei}
        )
        url = f"{SINA_BKZJ_URL}?{qs}"
        data = _http_get_json(url, referer="https://finance.sina.com.cn/", timeout=timeout)
        if not isinstance(data, list):
            continue
        for r in data:
            code = str(r.get("category") or "").strip()
            name = str(r.get("name") or "").strip()
            if not code or not name or code in rows_map:
                continue
            chg_raw = r.get("avg_changeratio")
            chg_pct = round(_to_float(chg_raw) * 100.0, 2) if chg_raw not in (None, "", "-") else None
            rows_map[code] = {
                "code": code,
                "name": name,
                "net_inflow": round(_to_float(r.get("netamount")), 2),
                "change_pct": chg_pct,
                "is_noise": is_noise_concept(name) if kind == "concept" else False,
            }
    out = list(rows_map.values())
    out.sort(key=lambda x: x["net_inflow"], reverse=True)
    return out


def _fetch_tencent_board_flow(kind: str, *, timeout: float = 8.0) -> list[dict[str, Any]]:
    """腾讯板块涨跌与主力资金备胎（申万口径，zljlr 单位为万元 → 元）。"""
    btype = "hy" if kind == "industry" else "gn"
    qs = urllib.parse.urlencode(
        {"board_type": btype, "sort_type": "priceRatio", "direct": "down", "offset": "0", "count": "100"}
    )
    data = _http_get_json(f"{TENCENT_RANK_URL}?{qs}", referer="https://gu.qq.com/", timeout=timeout)
    if not isinstance(data, dict) or data.get("code") != 0:
        return []
    rows = (data.get("data") or {}).get("rank_list") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        code = str(r.get("code") or "").strip()
        name = str(r.get("name") or "").strip()
        if not code or not name:
            continue
        chg_raw = r.get("zdf")
        chg_pct = round(_to_float(chg_raw), 2) if chg_raw not in (None, "", "-") else None
        net_wan = _to_float(r.get("zljlr") if r.get("zljlr") is not None else r.get("net_inflow"))
        out.append(
            {
                "code": code,
                "name": name,
                "net_inflow": round(net_wan * 10000.0, 2),
                "change_pct": chg_pct,
                "is_noise": is_noise_concept(name) if kind == "concept" else False,
            }
        )
    out.sort(key=lambda x: x["net_inflow"], reverse=True)
    return out


def fetch_live_board_flow(kind: str, *, timeout: float = 8.0) -> tuple[list[dict[str, Any]], str]:
    """抓取实时行业板块或概念题材主力资金流向（东财优先，腾讯次之，新浪兜底）。"""
    try:
        items = _fetch_em_board_flow(kind, timeout=timeout)
        if items:
            return items, "东方财富"
    except Exception:
        pass
    try:
        items = _fetch_tencent_board_flow(kind, timeout=timeout)
        if items:
            return items, "腾讯财经"
    except Exception:
        pass
    try:
        items = _fetch_sina_board_flow(kind, timeout=timeout)
        if items:
            return items, "新浪财经"
    except Exception:
        pass
    return [], ""


def fetch_board_constituents(bk_code: str, *, limit: int = 30, timeout: float = 8.0) -> dict[str, Any]:
    """抓取指定板块/概念成分股实时主力净流入与涨跌幅（东财 dataapi 直连）。"""
    code = str(bk_code or "").strip()
    if not code:
        return {"ok": False, "error": "缺少板块代码"}
    now_ts = time.time()
    cache_key = f"{code}:{limit}"
    with _CACHE_LOCK:
        hit = _CONST_CACHE.get(cache_key)
        if hit and (now_ts - hit[0]) < _active_ttl(CONST_CACHE_TTL):
            return hit[1]

    if not code.upper().startswith("BK"):
        return {
            "ok": True,
            "bk_code": code,
            "items": [],
            "inflow_top": [],
            "outflow_top": [],
            "total": 0,
            "source": "新浪财经",
            "note": "当前兜底数据源暂不支持成分股下钻，请稍后刷新切回东方财富。",
        }

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_flow = pool.submit(_fetch_em_bkzj, f"b:{code}", key="f62", timeout=timeout)
            f_chg = pool.submit(_fetch_em_bkzj, f"b:{code}", key="f3", timeout=timeout)
            flow_rows = f_flow.result()
            try:
                chg_rows = f_chg.result()
            except Exception:
                chg_rows = []
    except Exception as exc:
        return {"ok": False, "error": f"成分股资金获取失败：{exc}"}

    chg_map: dict[str, float] = {}
    for r in chg_rows:
        sc = str(r.get("f12") or "").strip()
        if sc and r.get("f3") not in (None, "", "-"):
            chg_map[sc] = round(_to_float(r.get("f3")) / 100.0, 2)

    all_items: list[dict[str, Any]] = []
    for r in flow_rows:
        sc = str(r.get("f12") or "").strip()
        sn = str(r.get("f14") or "").strip()
        if not sc or not sn:
            continue
        all_items.append(
            {
                "code": sc,
                "name": sn,
                "market": int(r.get("f13") or 0),
                "net_inflow": round(_to_float(r.get("f62")), 2),
                "change_pct": chg_map.get(sc),
            }
        )
    all_items.sort(key=lambda x: x["net_inflow"], reverse=True)
    safe_n = max(1, min(int(limit or 30), 60))
    inflow_top = [x for x in all_items if x["net_inflow"] > 0][:safe_n]
    outflow_top = sorted([x for x in all_items if x["net_inflow"] < 0], key=lambda x: x["net_inflow"])[:safe_n]
    res = {
        "ok": True,
        "bk_code": code,
        "total": len(all_items),
        "items": all_items[:safe_n],
        "inflow_top": inflow_top,
        "outflow_top": outflow_top,
        "source": "东方财富",
    }
    with _CACHE_LOCK:
        _CONST_CACHE[cache_key] = (now_ts, res)
    return res


def _summarize_bucket(items: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    enriched: list[dict[str, Any]] = []
    inflow_count = 0
    outflow_count = 0
    clean_count = 0
    net_total = 0.0
    for it in items:
        name = str(it.get("name") or "")
        net = float(it.get("net_inflow") or 0.0)
        noise = bool(it.get("is_noise")) if "is_noise" in it else (is_noise_concept(name) if kind == "concept" else False)
        if net > 0:
            inflow_count += 1
        elif net < 0:
            outflow_count += 1
        if not noise:
            clean_count += 1
            net_total += net
        enriched.append(
            {
                "code": str(it.get("code") or ""),
                "name": name,
                "net_inflow": round(net, 2),
                "change_pct": it.get("change_pct"),
                "is_noise": noise,
            }
        )
    enriched.sort(key=lambda x: x["net_inflow"], reverse=True)
    return {
        "items": enriched,
        "total": len(enriched),
        "inflow_count": inflow_count,
        "outflow_count": outflow_count,
        "clean_count": clean_count,
        "net_total": round(net_total, 2),
    }


def clear_fund_flow_cache() -> None:
    global _OVERVIEW_CACHE, _OVERVIEW_CACHE_AT
    with _CACHE_LOCK:
        _OVERVIEW_CACHE = {}
        _OVERVIEW_CACHE_AT = 0.0
        _CONST_CACHE.clear()


def get_fund_flow_overview(db: Any, *, date: str = "", refresh: bool = False) -> dict[str, Any]:
    """获取行业板块 + 概念题材一页双栏完整资金流向视图。"""
    global _OVERVIEW_CACHE, _OVERVIEW_CACHE_AT
    now_dt = datetime.now()
    today_str = now_dt.strftime("%Y-%m-%d")
    req_date = str(date or "").strip()

    # 历史日期查询（直接读库）
    if req_date and req_date != today_str:
        ind_rows, d1, t1 = db.get_fund_flow_latest_by_date("industry", req_date)
        con_rows, d2, t2 = db.get_fund_flow_latest_by_date("concept", req_date)
        return {
            "ok": True,
            "date": d1 or d2 or req_date,
            "snap_time": t1 or t2 or "",
            "available_dates": db.get_fund_flow_dates(),
            "source": "本地快照",
            "stale": True,
            "industry": _summarize_bucket(ind_rows, "industry"),
            "concept": _summarize_bucket(con_rows, "concept"),
        }

    # 当日内存缓存命中
    now_ts = time.time()
    with _CACHE_LOCK:
        if not refresh and _OVERVIEW_CACHE and (now_ts - _OVERVIEW_CACHE_AT) < _active_ttl(OVERVIEW_CACHE_TTL):
            return dict(_OVERVIEW_CACHE)

    # 并发抓取行业 + 概念
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ind = pool.submit(fetch_live_board_flow, "industry")
        f_con = pool.submit(fetch_live_board_flow, "concept")
        ind_items, ind_src = f_ind.result()
        con_items, con_src = f_con.result()

    snap_date = today_str
    snap_time = now_dt.strftime("%H:%M")
    stale = False
    src_label = ind_src or con_src or "东方财富"

    if ind_items or con_items:
        if ind_items:
            db.save_fund_flow_snapshot("industry", ind_items, snap_date, snap_time)
        if con_items:
            db.save_fund_flow_snapshot("concept", con_items, snap_date, snap_time)
    else:
        stale = True
        ind_items, d1, t1 = db.get_fund_flow_latest_by_date("industry", "")
        con_items, d2, t2 = db.get_fund_flow_latest_by_date("concept", "")
        snap_date = d1 or d2 or today_str
        snap_time = t1 or t2 or ""
        src_label = "本地缓存"

    payload = {
        "ok": True,
        "date": snap_date,
        "snap_time": snap_time,
        "available_dates": db.get_fund_flow_dates(),
        "source": src_label,
        "stale": stale,
        "industry": _summarize_bucket(ind_items, "industry"),
        "concept": _summarize_bucket(con_items, "concept"),
    }
    if not stale:
        with _CACHE_LOCK:
            _OVERVIEW_CACHE = dict(payload)
            _OVERVIEW_CACHE_AT = now_ts
    return payload


def get_fund_flow_trend(db: Any, *, kind: str, code: str, date: str = "") -> dict[str, Any]:
    k = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
    c = str(code or "").strip()
    if not c:
        return {"ok": False, "error": "缺少代码"}
    points, used_date = db.get_fund_flow_curve(k, c, str(date or "").strip())
    return {
        "ok": True,
        "kind": k,
        "code": c,
        "date": used_date,
        "points": points,
    }
