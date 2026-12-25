# -*- coding: utf-8 -*-
from __future__ import annotations

"""公司公告雷达（东方财富公告 API + 利好/排雷信号分类 + 自选股筛选）。"""

import json
import re
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

EM_NOTICE_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

_RISK_KEYWORDS: tuple[str, ...] = (
    "减持", "预亏", "预减", "亏损", "立案", "警示函", "处罚", "问询函",
    "退市", "风险提示", "诉讼", "违规", "终止", "解除担保", "逾期", "冻结",
    "被执行", "停牌核查", "质押违约", "计提", "业绩下滑", "下修", "ST",
)

_POSITIVE_KEYWORDS: tuple[str, ...] = (
    "预增", "扭亏", "业绩快报", "回购", "增持", "中标", "重大合同", "并购",
    "重组", "获批", "临床", "专利", "分红", "权益分派", "战略合作", "大额订单",
    "签署合同", "定点", "纳入", "突破", "高成长",
)

_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
NOTICE_CACHE_TTL = 120.0


def classify_notice(title: str, category: str = "") -> dict[str, str]:
    """将公司公告按风险优先原则分为 risk（排雷警示）/ positive（偏利好）/ routine（常规）。"""
    text = f"{title or ''} {category or ''}"
    for kw in _RISK_KEYWORDS:
        if kw in text:
            return {"signal": "risk", "label": "排雷警示", "hit": kw}
    for kw in _POSITIVE_KEYWORDS:
        if kw in text:
            return {"signal": "positive", "label": "偏利好", "hit": kw}
    return {"signal": "routine", "label": "常规公告", "hit": ""}


def _clean_stock_code(raw: str) -> str:
    s = str(raw or "").strip().upper()
    s = re.sub(r"^(SH|SZ|BJ)", "", s)
    s = re.sub(r"\.(SH|SZ|BJ)$", "", s)
    return s if re.fullmatch(r"\d{6}", s) else ""


def _http_get_json(url: str, *, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://data.eastmoney.com/notices/hsa/5.html",
            "Accept": "application/json,text/plain,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def parse_em_notices(raw_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for row in raw_list or []:
        art_code = str(row.get("art_code") or "").strip()
        title = str(row.get("title") or "").strip()
        if not art_code or not title:
            continue
        codes = row.get("codes") or []
        first_c = codes[0] if isinstance(codes, list) and codes else {}
        stock_code = str(first_c.get("stock_code") or "").strip()
        stock_name = str(first_c.get("short_name") or "").strip()
        cols = row.get("columns") or []
        first_col = cols[0] if isinstance(cols, list) and cols else {}
        category = str(first_col.get("column_name") or "其他").strip()
        notice_date = str(row.get("notice_date") or "")[:10]
        display_time = str(row.get("display_time") or "")[:19]
        sig = classify_notice(title, category)
        detail_url = (
            f"https://data.eastmoney.com/notices/detail/{stock_code}/{art_code}.html"
            if stock_code
            else f"https://data.eastmoney.com/notices/detail/{art_code}.html"
        )
        items.append(
            {
                "art_code": art_code,
                "code": stock_code,
                "name": stock_name,
                "title": title,
                "category": category,
                "notice_date": notice_date,
                "display_time": display_time,
                "url": detail_url,
                "signal": sig["signal"],
                "signal_label": sig["label"],
                "signal_hit": sig["hit"],
            }
        )
    return items


def fetch_stock_notices(
    db: Any = None,
    *,
    stock_list: str = "",
    scope: str = "all",
    keyword: str = "",
    page: int = 1,
    page_size: int = 50,
    refresh: bool = False,
) -> dict[str, Any]:
    """查询公司公告（全市场最新 / 自选股 / 指定代码或关键词）。"""
    clean_scope = "watch" if str(scope or "").strip().lower() == "watch" else "all"
    clean_kw = str(keyword or "").strip()
    safe_page = max(1, int(page or 1))
    safe_size = max(10, min(int(page_size or 50), 100))

    resolved_codes: list[str] = []
    if stock_list:
        for tok in str(stock_list).split(","):
            c = _clean_stock_code(tok)
            if c and c not in resolved_codes:
                resolved_codes.append(c)
    elif clean_scope == "watch" and db is not None:
        try:
            for w in db.list_watchlist() or []:
                c = _clean_stock_code(str(w.get("code") or ""))
                if c and c not in resolved_codes:
                    resolved_codes.append(c)
        except Exception:
            resolved_codes = []
        if not resolved_codes:
            return {
                "ok": True,
                "items": [],
                "scope": clean_scope,
                "keyword": clean_kw,
                "source": "东方财富",
                "empty_hint": "你的自选列表暂时为空，先去「我的自选」添加关注的 A 股或 ETF 吧。",
                "summary": {"total": 0, "positive_count": 0, "risk_count": 0, "routine_count": 0},
            }
    elif clean_kw and _clean_stock_code(clean_kw):
        resolved_codes = [_clean_stock_code(clean_kw)]

    stocks_param = ",".join(resolved_codes[:60])
    cache_key = f"{clean_scope}:{stocks_param}:{safe_page}:{safe_size}"
    now_ts = time.time()
    cached_items: list[dict[str, Any]] | None = None
    with _CACHE_LOCK:
        hit = _CACHE.get(cache_key)
        if not refresh and hit and (now_ts - hit[0]) < NOTICE_CACHE_TTL:
            cached_items = list(hit[1].get("items") or [])

    if cached_items is None:
        qs = urllib.parse.urlencode(
            {
                "page_size": str(safe_size if not (clean_kw and not resolved_codes) else 100),
                "page_index": str(safe_page),
                "ann_type": "SHA,CYB,SZA,BJA,INV",
                "client_source": "web",
                "f_node": "0",
                "stock_list": stocks_param,
            }
        )
        try:
            data = _http_get_json(f"{EM_NOTICE_URL}?{qs}", timeout=10.0)
        except Exception as exc:
            return {"ok": False, "error": f"公告获取失败：{exc}"}
        raw_list = ((data or {}).get("data") or {}).get("list") or [] if isinstance(data, dict) else []
        cached_items = parse_em_notices(raw_list)
        with _CACHE_LOCK:
            _CACHE[cache_key] = (now_ts, {"items": list(cached_items)})

    items = cached_items
    if clean_kw and not resolved_codes:
        kw_low = clean_kw.lower()
        items = [
            x for x in items
            if kw_low in x["title"].lower()
            or kw_low in x["name"].lower()
            or kw_low in x["code"].lower()
            or kw_low in x["category"].lower()
        ]

    summary = {
        "total": len(items),
        "positive_count": sum(1 for x in items if x["signal"] == "positive"),
        "risk_count": sum(1 for x in items if x["signal"] == "risk"),
        "routine_count": sum(1 for x in items if x["signal"] == "routine"),
    }
    return {
        "ok": True,
        "items": items,
        "scope": clean_scope,
        "keyword": clean_kw,
        "page": safe_page,
        "source": "东方财富",
        "summary": summary,
    }


def clear_notices_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
