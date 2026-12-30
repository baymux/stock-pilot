# -*- coding: utf-8 -*-
from __future__ import annotations

"""每日龙虎榜 + 买5卖5席位明细 + 机构/游资/北向/拉萨散户识别引擎（纯 Python 3.9 标准库）。

数据源：东方财富数据中心 `https://datacenter-web.eastmoney.com/api/data/v1/get`
- 每日主表：`RPT_DAILYBILLBOARD_DETAILSNEW`（自动回退到最近已披露交易日）
- 买入席位：`RPT_BILLBOARD_DAILYDETAILSBUY`
- 卖出席位：`RPT_BILLBOARD_DAILYDETAILSSELL`
"""

from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

from . import calendar_cn as cal

EM_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# 经典游资 & 量化席位关键词映射：(匹配子串, seat_type, tag_name, risk_note)
HOT_MONEY_SEATS: list[tuple[str, str, str, str]] = [
    ("国泰君安证券股份有限公司上海江苏路", "hot_money", "章盟主", "一线大游资，偏好趋势容量龙头"),
    ("中信证券股份有限公司上海溧阳路", "hot_money", "章盟主/孙哥", "老牌一线游资"),
    ("中信建投证券股份有限公司北京朝外大街", "hot_money", "呼家楼", "大格局游资，常主封核心题材"),
    ("中信证券股份有限公司北京总部", "hot_money", "呼家楼关联", "京城主力席位"),
    ("兴业证券股份有限公司陕西分公司", "hot_money", "方新侠", "大资金趋势游资"),
    ("中信证券股份有限公司西安朱雀大街", "hot_money", "方新侠", "大资金趋势游资"),
    ("中国银河证券股份有限公司大连黄河路", "hot_money", "陈小群", "新生代情绪龙头游资"),
    ("国泰君安证券股份有限公司宜昌珍珠路", "hot_money", "消闲派", "擅长连板接力，次日看承接"),
    ("招商证券股份有限公司福州六一中路", "hot_money", "六一中路", "口碑较稳的情绪接力游资"),
    ("国泰君安证券股份有限公司南京太平南路", "hot_money", "作手新一", "专注核心主线首板/二板"),
    ("华鑫证券有限责任公司上海宛平南路", "hot_money", "炒股养家", "情绪大师系席位"),
    ("华鑫证券有限责任公司上海红宝石路", "hot_money", "炒股养家", "情绪大师系席位"),
    ("国盛证券有限责任公司宁波桑田路", "hot_money", "宁波桑田路", "短线情绪活跃，波动偏大"),
    ("财通证券股份有限公司杭州上塘路", "hot_money", "上塘路", "擅长一日游，次日易砸盘慎追"),
    ("中国银河证券股份有限公司绍兴", "hot_money", "赵老哥", "老牌游资席位"),
    ("浙商证券股份有限公司绍兴分公司", "hot_money", "赵老哥关联", "老牌游资席位"),
    ("华泰证券股份有限公司北京雍和宫", "hot_money", "毛老板", "大容量趋势游资"),
    ("光大证券股份有限公司佛山绿景路", "hot_money", "佛山系", "常做超跌反抽与首板，次日兑现快"),
    ("光大证券股份有限公司佛山季华六路", "hot_money", "佛山系", "首板翘板活跃，慎追高"),
    ("申万宏源证券有限公司上海闵行区东川路", "hot_money", "小鳄鱼", "中生代游资席位"),
    ("中泰证券股份有限公司上海花园石桥路", "hot_money", "小鳄鱼关联", "活跃游资席位"),
    ("国泰君安证券股份有限公司成都北一环路", "hot_money", "成都系", "超跌首板套利，次日兑现快"),
    ("华泰证券股份有限公司成都蜀金路", "hot_money", "成都系", "短线套利席位"),
    ("中信证券股份有限公司上海分公司", "hot_money", "上海主力", "活跃大资金席位"),
    ("国泰君安证券股份有限公司上海松江中山东路", "hot_money", "中山东路", "短线接力活跃席位"),
    ("东莞证券股份有限公司北京分公司", "hot_money", "北京游资", "短线题材活跃"),
    ("华鑫证券有限责任公司上海分公司", "quant", "量化席位", "高频量化为主，快进快出"),
    ("中国国际金融股份有限公司上海分公司", "quant", "量化/机构", "外资/量化综合席位"),
    ("瑞银证券有限责任公司上海花园石桥路", "quant", "外资量化", "高频量化为主"),
    ("摩根大通证券（中国）有限公司上海银城中路", "quant", "外资量化", "外资量化席位"),
    ("高盛（中国）证券有限责任公司上海浦东新区世纪大道", "quant", "外资量化", "外资量化席位"),
    ("中信证券股份有限公司北京呼家楼", "hot_money", "呼家楼", "京城大游资"),
]

_CACHE_LOCK = threading.RLock()
_DAILY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SEATS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_DATES_CACHE: tuple[float, list[str]] = (0.0, [])

DAILY_CACHE_TTL = 300.0
SEATS_CACHE_TTL = 600.0
DATES_CACHE_TTL = 600.0
LHB_OFF_WINDOW_DAILY_TTL = 1800.0
LHB_OFF_WINDOW_SEATS_TTL = 3600.0


def _in_disclosure_window() -> bool:
    now = cal.now_cn()
    if not cal.is_trading_day(now.date()):
        return False
    hm = now.strftime("%H:%M")
    return "16:20" <= hm <= "18:30"


def _daily_ttl_sec() -> float:
    return DAILY_CACHE_TTL if _in_disclosure_window() else LHB_OFF_WINDOW_DAILY_TTL


def _seats_ttl_sec() -> float:
    return SEATS_CACHE_TTL if _in_disclosure_window() else LHB_OFF_WINDOW_SEATS_TTL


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


def _norm_code(raw: str) -> str:
    s = str(raw or "").strip().upper()
    s = re.sub(r"^(SH|SZ|BJ)", "", s)
    s = re.sub(r"\.(SH|SZ|BJ)$", "", s)
    return s


def _fmt_money_cn(val: float) -> str:
    n = float(val or 0.0)
    abs_n = abs(n)
    sign = "+" if n > 0 else ("-" if n < 0 else "")
    if abs_n >= 1e8:
        return f"{sign}{abs_n / 1e8:.2f}亿"
    if abs_n >= 1e4:
        return f"{sign}{abs_n / 1e4:.0f}万"
    return f"{sign}{abs_n:.0f}元"


def classify_seat(dept_name: str) -> dict[str, str]:
    """识别龙虎榜席位身份：机构 / 北向 / 拉萨散户团 / 知名游资 / 量化 / 普通席位。"""
    name = str(dept_name or "").strip()
    if not name:
        return {"seat_type": "normal", "badge": "", "tag_name": "", "risk_note": ""}
    if "机构专用" in name:
        return {
            "seat_type": "institution",
            "badge": "🏛 机构",
            "tag_name": "机构专用",
            "risk_note": "公募/私募等机构席位，通常偏中线",
        }
    if "沪股通专用" in name or "深股通专用" in name:
        return {
            "seat_type": "northbound",
            "badge": "🌐 北向",
            "tag_name": "沪深股通",
            "risk_note": "北向资金通道席位",
        }
    if "东方财富" in name and "拉萨" in name:
        return {
            "seat_type": "lasa",
            "badge": "⚠️ 拉萨散户",
            "tag_name": "拉萨天团",
            "risk_note": "散户集中营业部，高位多见接盘需警惕",
        }
    for key, s_type, tag, note in HOT_MONEY_SEATS:
        if key in name:
            prefix = "🤖 量化" if s_type == "quant" else "🔥 " + tag
            return {
                "seat_type": s_type,
                "badge": prefix,
                "tag_name": tag,
                "risk_note": note,
            }
    return {"seat_type": "normal", "badge": "", "tag_name": "", "risk_note": ""}


def shorten_explanation(text: str) -> str:
    """将冗长的交易所上榜原因精简为小白一眼能懂的短标签。"""
    s = str(text or "").strip()
    if not s:
        return "异常波动上榜"
    rules = (
        ("连续三个交易日内，涨幅偏离值累计达到20%", "三日涨幅偏离20%"),
        ("连续三个交易日内，跌幅偏离值累计达到20%", "三日跌幅偏离20%"),
        ("连续三个交易日内，涨幅偏离值累计达到30%", "三日涨幅偏离30%"),
        ("连续三个交易日内，跌幅偏离值累计达到30%", "三日跌幅偏离30%"),
        ("连续三个交易日内，涨幅偏离值累计达到12%", "三日涨幅偏离12%"),
        ("连续三个交易日内，跌幅偏离值累计达到12%", "三日跌幅偏离12%"),
        ("日涨幅偏离值达到7%", "日涨幅偏离7%"),
        ("日跌幅偏离值达到7%", "日跌幅偏离7%"),
        ("日涨幅达到15%", "日涨幅≥15%"),
        ("日跌幅达到15%", "日跌幅≥15%"),
        ("日涨幅达到20%", "日涨幅≥20%"),
        ("日跌幅达到20%", "日跌幅≥20%"),
        ("日换手率达到20%", "日换手率≥20%"),
        ("日换手率达到30%", "日换手率≥30%"),
        ("日振幅值达到15%", "日振幅≥15%"),
        ("日价格振幅达到15%", "日振幅≥15%"),
        ("日价格振幅达到30%", "日振幅≥30%"),
        ("无价格涨跌幅限制", "无涨跌幅限制"),
    )
    for pat, label in rules:
        if pat in s:
            return label
    s = re.sub(r"的前\d+只证券.*$", "", s)
    return s[:18] + ("…" if len(s) > 18 else "")


def _dc_get(params: dict[str, str], *, timeout: float = 10.0) -> list[dict[str, Any]]:
    url = EM_DATACENTER_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://data.eastmoney.com/stock/tradedetail.html",
            "Accept": "application/json,text/plain,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    if not isinstance(data, dict) or not data.get("success"):
        return []
    rows = (data.get("result") or {}).get("data") or []
    return rows if isinstance(rows, list) else []


def fetch_available_lhb_dates(*, refresh: bool = False) -> list[str]:
    global _DATES_CACHE
    now_ts = time.time()
    with _CACHE_LOCK:
        if not refresh and _DATES_CACHE[1] and (now_ts - _DATES_CACHE[0]) < DATES_CACHE_TTL:
            return list(_DATES_CACHE[1])
    try:
        rows = _dc_get(
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                "columns": "TRADE_DATE",
                "pageSize": "500",
                "pageNumber": "1",
                "sortColumns": "TRADE_DATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            },
            timeout=8.0,
        )
        dates: list[str] = []
        seen: set[str] = set()
        for r in rows:
            dt = str(r.get("TRADE_DATE") or "")[:10]
            if len(dt) == 10 and dt not in seen:
                seen.add(dt)
                dates.append(dt)
            if len(dates) >= 15:
                break
        if dates:
            with _CACHE_LOCK:
                _DATES_CACHE = (now_ts, dates)
            return list(dates)
    except Exception:
        pass
    with _CACHE_LOCK:
        return list(_DATES_CACHE[1])


def fetch_lhb_daily(*, date: str = "", refresh: bool = False) -> dict[str, Any]:
    """获取指定交易日（留空自动取最新已披露交易日）的每日龙虎榜清单与统计。"""
    req_date = str(date or "").strip()[:10]
    cache_key = req_date or "__latest__"
    now_ts = time.time()
    with _CACHE_LOCK:
        hit = _DAILY_CACHE.get(cache_key)
        if not refresh and hit and (now_ts - hit[0]) < _daily_ttl_sec():
            return dict(hit[1])

    avail_dates = fetch_available_lhb_dates(refresh=refresh)
    target_date = req_date or (avail_dates[0] if avail_dates else "")
    if not target_date:
        return {"ok": False, "error": "暂未获取到最新龙虎榜披露日期，请稍后重试。"}

    try:
        rows = _dc_get(
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                "columns": (
                    "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLAIN,CLOSE_PRICE,"
                    "CHANGE_RATE,BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,"
                    "BILLBOARD_DEAL_AMT,ACCUM_AMOUNT,DEAL_NET_RATIO,DEAL_AMOUNT_RATIO,"
                    "TURNOVERRATE,FREE_MARKET_CAP,EXPLANATION,D1_CLOSE_ADJCHRATE,D5_CLOSE_ADJCHRATE"
                ),
                "filter": f"(TRADE_DATE='{target_date}')",
                "pageSize": "250",
                "pageNumber": "1",
                "sortColumns": "BILLBOARD_NET_AMT",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            },
            timeout=10.0,
        )
    except Exception as exc:
        return {"ok": False, "error": f"龙虎榜获取失败：{exc}"}

    # 同股多原因上榜去重合并（保留净额绝对值最大那条）
    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        code = _norm_code(str(r.get("SECURITY_CODE") or ""))
        name = str(r.get("SECURITY_NAME_ABBR") or "").strip()
        if not code or not name:
            continue
        net_amt = round(_to_float(r.get("BILLBOARD_NET_AMT")), 2)
        exp_full = str(r.get("EXPLANATION") or "").strip()
        exp_short = shorten_explanation(exp_full)
        explain_hint = str(r.get("EXPLAIN") or "").strip()
        has_inst_hint = ("机构" in explain_hint) or ("机构" in exp_full)
        prev = merged.get(code)
        if prev is None:
            merged[code] = {
                "code": code,
                "name": name,
                "trade_date": str(r.get("TRADE_DATE") or target_date)[:10],
                "close_price": _opt_float(r.get("CLOSE_PRICE")),
                "change_pct": _opt_float(r.get("CHANGE_RATE")),
                "net_amt": net_amt,
                "buy_amt": round(_to_float(r.get("BILLBOARD_BUY_AMT")), 2),
                "sell_amt": round(_to_float(r.get("BILLBOARD_SELL_AMT")), 2),
                "deal_amt": round(_to_float(r.get("BILLBOARD_DEAL_AMT")), 2),
                "turnover": _opt_float(r.get("TURNOVERRATE")),
                "net_ratio": _opt_float(r.get("DEAL_NET_RATIO")),
                "deal_ratio": _opt_float(r.get("DEAL_AMOUNT_RATIO")),
                "explain": explain_hint,
                "has_inst_hint": has_inst_hint,
                "explanation": exp_full,
                "reasons": [exp_short],
                "d1_change": _opt_float(r.get("D1_CLOSE_ADJCHRATE")),
                "d5_change": _opt_float(r.get("D5_CLOSE_ADJCHRATE")),
            }
        else:
            if exp_short and exp_short not in prev["reasons"]:
                prev["reasons"].append(exp_short)
            if has_inst_hint:
                prev["has_inst_hint"] = True
            if abs(net_amt) > abs(prev["net_amt"]):
                prev["net_amt"] = net_amt
                prev["buy_amt"] = round(_to_float(r.get("BILLBOARD_BUY_AMT")), 2)
                prev["sell_amt"] = round(_to_float(r.get("BILLBOARD_SELL_AMT")), 2)
                if explain_hint:
                    prev["explain"] = explain_hint

    items = sorted(merged.values(), key=lambda x: x["net_amt"], reverse=True)
    net_buy_rows = [x for x in items if x["net_amt"] > 0]
    net_sell_rows = [x for x in items if x["net_amt"] < 0]
    summary = {
        "total": len(items),
        "net_buy_count": len(net_buy_rows),
        "net_sell_count": len(net_sell_rows),
        "inst_hint_count": sum(1 for x in items if x["has_inst_hint"]),
        "net_buy_total": round(sum(x["net_amt"] for x in net_buy_rows), 2),
        "net_sell_total": round(sum(x["net_amt"] for x in net_sell_rows), 2),
    }
    res = {
        "ok": True,
        "date": target_date,
        "available_dates": avail_dates or [target_date],
        "source": "东方财富",
        "items": items,
        "summary": summary,
    }
    with _CACHE_LOCK:
        _DAILY_CACHE[cache_key] = (now_ts, res)
        if not req_date:
            _DAILY_CACHE[target_date] = (now_ts, res)
    return res


def _dedupe_seats(raw_rows: list[dict[str, Any]], sort_field: str, *, limit: int = 8) -> list[dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for r in raw_rows:
        dept = str(r.get("OPERATEDEPT_NAME") or "").strip()
        if not dept:
            continue
        buy_v = round(_to_float(r.get("BUY")), 2)
        sell_v = round(_to_float(r.get("SELL")), 2)
        net_v = round(_to_float(r.get("NET")), 2)
        key = dept
        # 多个「机构专用」不能合并成同一行，按买卖额拼接保留各机构席位
        if "机构专用" in dept:
            key = f"机构专用::{buy_v:.0f}::{sell_v:.0f}"
        prev = by_name.get(key)
        total_amt = buy_v + sell_v
        if prev is None or total_amt > (prev["buy"] + prev["sell"]):
            info = classify_seat(dept)
            by_name[key] = {
                "dept_name": dept,
                "buy": buy_v,
                "sell": sell_v,
                "net": net_v,
                "buy_ratio": _opt_float(r.get("TOTAL_BUYRIO")),
                "sell_ratio": _opt_float(r.get("TOTAL_SELLRIO")),
                "seat_type": info["seat_type"],
                "badge": info["badge"],
                "tag_name": info["tag_name"],
                "risk_note": info["risk_note"],
            }
    out = list(by_name.values())
    out.sort(key=lambda x: x.get(sort_field) or 0.0, reverse=True)
    return out[:limit]


def _build_verdict(buy_seats: list[dict[str, Any]], sell_seats: list[dict[str, Any]]) -> dict[str, Any]:
    inst_net = 0.0
    north_net = 0.0
    lasa_buy_count = 0
    hot_names: list[str] = []
    seen_names: set[str] = set()
    for s in buy_seats:
        if s["seat_type"] == "institution":
            inst_net += s["net"]
        elif s["seat_type"] == "northbound":
            north_net += s["net"]
        elif s["seat_type"] == "lasa":
            lasa_buy_count += 1
        elif s["seat_type"] in ("hot_money", "quant") and s["tag_name"] not in seen_names:
            seen_names.add(s["tag_name"])
            hot_names.append(s["tag_name"])
    for s in sell_seats:
        if s["seat_type"] == "institution":
            inst_net += s["net"]
        elif s["seat_type"] == "northbound":
            north_net += s["net"]

    buy_total = round(sum(s["buy"] for s in buy_seats), 2)
    sell_total = round(sum(s["sell"] for s in sell_seats), 2)
    tags: list[dict[str, str]] = []
    if abs(inst_net) > 1e5:
        tags.append(
            {
                "tone": "good" if inst_net > 0 else "bad",
                "text": f"🏛 机构净{'买' if inst_net > 0 else '卖'} {_fmt_money_cn(inst_net)}",
            }
        )
    if abs(north_net) > 1e5:
        tags.append(
            {
                "tone": "good" if north_net > 0 else "bad",
                "text": f"🌐 北向净{'买' if north_net > 0 else '卖'} {_fmt_money_cn(north_net)}",
            }
        )
    if hot_names:
        tags.append({"tone": "hot", "text": f"🔥 游资/量化：{'、'.join(hot_names[:4])}"})
    if lasa_buy_count >= 2:
        tags.append({"tone": "warn", "text": f"⚠️ 买榜出现 {lasa_buy_count} 个拉萨散户席位，谨防接盘"})
    elif lasa_buy_count == 1:
        tags.append({"tone": "warn", "text": "⚠️ 买榜含 1 个拉萨散户席位"})
    if not tags:
        tags.append({"tone": "neutral", "text": "席位以普通营业部为主，暂未见明显机构/知名游资"})

    return {
        "inst_net": round(inst_net, 2),
        "north_net": round(north_net, 2),
        "lasa_buy_count": lasa_buy_count,
        "hot_money_names": hot_names,
        "buy_total": buy_total,
        "sell_total": sell_total,
        "summary_tags": tags,
    }


def fetch_lhb_seats(code: str, date: str = "") -> dict[str, Any]:
    """查询单只股票指定交易日的龙虎榜买5卖5席位明细与自动体检标签。"""
    norm = _norm_code(code)
    if not norm:
        return {"ok": False, "error": "缺少股票代码"}
    trade_date = str(date or "").strip()[:10]
    if not trade_date:
        avail = fetch_available_lhb_dates()
        trade_date = avail[0] if avail else ""
    if not trade_date:
        return {"ok": False, "error": "缺少交易日期"}

    cache_key = f"{norm}:{trade_date}"
    now_ts = time.time()
    with _CACHE_LOCK:
        hit = _SEATS_CACHE.get(cache_key)
        if hit and (now_ts - hit[0]) < _seats_ttl_sec():
            return dict(hit[1])

    flt = f'(SECURITY_CODE="{norm}")(TRADE_DATE=\'{trade_date}\')'
    common = {
        "columns": "ALL",
        "pageSize": "50",
        "pageNumber": "1",
        "sortTypes": "-1",
        "source": "WEB",
        "client": "WEB",
        "filter": flt,
    }
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_buy = pool.submit(_dc_get, dict(common, reportName="RPT_BILLBOARD_DAILYDETAILSBUY", sortColumns="BUY"))
            f_sell = pool.submit(_dc_get, dict(common, reportName="RPT_BILLBOARD_DAILYDETAILSSELL", sortColumns="SELL"))
            raw_buy = f_buy.result()
            raw_sell = f_sell.result()
    except Exception as exc:
        return {"ok": False, "error": f"获取席位明细失败：{exc}"}

    buy_seats = _dedupe_seats(raw_buy, "buy", limit=5)
    sell_seats = _dedupe_seats(raw_sell, "sell", limit=5)
    first = raw_buy[0] if raw_buy else (raw_sell[0] if raw_sell else {})
    verdict = _build_verdict(buy_seats, sell_seats)
    res = {
        "ok": True,
        "code": norm,
        "name": str(first.get("SECURITY_NAME_ABBR") or "").strip(),
        "date": trade_date,
        "explanation": str(first.get("EXPLANATION") or "").strip(),
        "close_price": _opt_float(first.get("CLOSE_PRICE")),
        "change_pct": _opt_float(first.get("CHANGE_RATE")),
        "buy_seats": buy_seats,
        "sell_seats": sell_seats,
        "verdict": verdict,
        "source": "东方财富",
    }
    with _CACHE_LOCK:
        _SEATS_CACHE[cache_key] = (now_ts, res)
    return res


def clear_lhb_cache() -> None:
    global _DATES_CACHE
    with _CACHE_LOCK:
        _DAILY_CACHE.clear()
        _SEATS_CACHE.clear()
        _DATES_CACHE = (0.0, [])
