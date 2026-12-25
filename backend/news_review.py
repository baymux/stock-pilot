# -*- coding: utf-8 -*-
from __future__ import annotations

"""热门讨论股、大盘温度计、行业板块排行、7×24 财经快讯、个股新闻排雷与休市复盘。"""

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .config import is_etf_code, normalize_code, secid_of
from .db import Database, today_str
from .market import fetch_batch_quotes, fetch_tencent_batch_quotes, fetch_tencent_index_quotes
from .news_analyzer import analyze_news_item

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}

RISK_KEYWORDS = [
    "减持", "立案", "问询", "处罚", "预亏", "亏损", "暴雷", "退市",
    "ST", "违规", "诉讼", "大跌", "跳水", "下调", "制裁", "加息", "警示",
]
POSITIVE_KEYWORDS = [
    "增持", "回购", "预增", "扭亏", "分红", "中标", "新高", "突破",
    "降准", "降息", "利好", "涨停", "超预期", "大涨", "走强", "签约",
]
TOPIC_RULES = [
    ("政策宏观", ["央行", "证监会", "发改委", "财政部", "国务院", "降准", "降息", "政策", "利率", "LPR"]),
    ("业绩公告", ["年报", "季报", "半年报", "业绩", "营收", "净利", "预增", "预亏", "分红", "回购", "减持", "增持"]),
    ("外盘影响", ["美联储", "美股", "纳斯达克", "标普", "道指", "关税", "制裁", "美元", "黄金", "原油"]),
]


def _http_get_text(url: str, timeout: int = 8, extra_headers: dict[str, str] | None = None) -> str:
    h = dict(HEADERS)
    if extra_headers:
        h.update(extra_headers)
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.35)
    raise last_exc or RuntimeError("HTTP GET failed")


def _http_post_json(url: str, payload: dict[str, Any], timeout: int = 8, extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
    h = dict(HEADERS)
    h["Content-Type"] = "application/json"
    if extra_headers:
        h.update(extra_headers)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _get_cached(db: Database, key: str, ttl: int, force_refresh: bool) -> Any | None:
    if force_refresh:
        return None
    cached = db.get_kline_cache(key)
    if not cached:
        return None
    payload, updated_at = cached
    if time.time() - updated_at < ttl:
        return payload
    return None


def classify_news_tags(title: str, content: str = "") -> dict[str, Any]:
    """根据明确中文关键词为新闻打情绪与题材标签。"""
    text = f"{title} {content}"
    risk_hits = [kw for kw in RISK_KEYWORDS if kw in text]
    pos_hits = [kw for kw in POSITIVE_KEYWORDS if kw in text]

    if risk_hits and len(risk_hits) >= len(pos_hits):
        sentiment = "negative"
        sentiment_label = "偏利空"
    elif pos_hits:
        sentiment = "positive"
        sentiment_label = "偏利好"
    else:
        sentiment = "neutral"
        sentiment_label = "中性"

    topics: list[str] = []
    for label, kws in TOPIC_RULES:
        if any(kw in text for kw in kws):
            topics.append(label)
    if not topics:
        topics.append("市场动态")

    return {
        "sentiment": sentiment,
        "sentiment_label": sentiment_label,
        "risk_hits": risk_hits[:4],
        "positive_hits": pos_hits[:4],
        "topics": topics,
    }


def _sc_to_code_and_secid(sc: str) -> tuple[str, str]:
    s = str(sc or "").strip().upper()
    if s.startswith("SH") and len(s) == 8:
        code = s[2:]
        return code, f"1.{code}"
    if s.startswith("SZ") and len(s) == 8:
        code = s[2:]
        return code, f"0.{code}"
    code = normalize_code(s)
    return code, secid_of(code)


def fetch_hot_stocks(db: Database, mode: str = "rank", force_refresh: bool = False) -> dict[str, Any]:
    """获取全网热议人气榜（东财/股吧）或全市场成交额 Top 12。"""
    m = "turnover" if mode == "turnover" else "rank"
    cache_key = f"hot_stocks:{m}"
    hit = _get_cached(db, cache_key, 180, force_refresh)
    if hit is not None:
        return hit

    wl_codes = {w["code"] for w in db.list_watchlist()}
    items: list[dict[str, Any]] = []
    source = "eastmoney_rank"

    if m == "rank":
        try:
            raw = _http_post_json(
                "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
                {
                    "appId": "appId01",
                    "globalId": "786e4c21-70dc-435a-93bb-38",
                    "marketType": "",
                    "pageNo": 1,
                    "pageSize": 12,
                },
                timeout=8,
                extra_headers={"Origin": "https://guba.eastmoney.com", "Referer": "https://guba.eastmoney.com/"},
            )
            rank_list = raw.get("data") or []
            secids: list[str] = []
            meta: list[dict[str, Any]] = []
            for row in rank_list:
                code, secid = _sc_to_code_and_secid(row.get("sc", ""))
                if len(code) != 6 or not code.isdigit():
                    continue
                secids.append(secid)
                meta.append({"code": code, "rank": int(row.get("rk") or len(meta) + 1), "rank_delta": int(row.get("hisRc") or 0)})
            try:
                quotes = fetch_batch_quotes(secids, timeout=6)
            except (OSError,ValueError,RuntimeError):
                quotes={}
            if not quotes and meta:
                from .market import fetch_tencent_batch_quotes
                quotes=fetch_tencent_batch_quotes([x["code"] for x in meta],timeout=6)
            for info in meta:
                q = quotes.get(info["code"]) or {}
                if not q:
                    continue
                items.append(
                    {
                        "rank": info["rank"],
                        "rank_delta": info["rank_delta"],
                        "code": info["code"],
                        "name": q.get("name", info["code"]),
                        "is_etf": is_etf_code(info["code"]),
                        "price": q.get("price"),
                        "pct": q.get("pct", 0.0),
                        "amount_yi": round(float(q.get("amount") or 0.0) / 1e8, 2),
                        "in_watchlist": info["code"] in wl_codes,
                    }
                )
        except Exception:
            items = []

    if m == "turnover" or not items:
        source = "eastmoney_turnover"
        try:
            url = (
                "https://push2.eastmoney.com/api/qt/clist/get"
                "?pn=1&pz=12&po=1&np=1&fltt=2&invt=2&fid=f6"
                "&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
                "&fields=f12,f14,f2,f3,f6,f8"
            )
            raw = json.loads(_http_get_text(url, timeout=8))
            rows = ((raw.get("data") or {}).get("diff")) or []
            items = []
            for idx, row in enumerate(rows, start=1):
                code = str(row.get("f12") or "").strip()
                if len(code) != 6 or not code.isdigit():
                    continue
                items.append(
                    {
                        "rank": idx,
                        "rank_delta": 0,
                        "code": code,
                        "name": str(row.get("f14") or code),
                        "is_etf": is_etf_code(code),
                        "price": float(row["f2"]) if row.get("f2") not in (None, "-") else None,
                        "pct": float(row["f3"]) if row.get("f3") not in (None, "-") else 0.0,
                        "amount_yi": round(float(row.get("f6") or 0.0) / 1e8, 2),
                        "turnover": float(row["f8"]) if row.get("f8") not in (None, "-") else 0.0,
                        "in_watchlist": code in wl_codes,
                    }
                )
        except Exception:
            stale = db.get_kline_cache(cache_key)
            if stale:
                return stale[0]
            items = []

    source_label = (
        "东方财富股吧人气榜（全网股民实时讨论热度）"
        if source == "eastmoney_rank"
        else "东方财富沪深A股实时成交额榜（真金白银最活跃）"
    )
    res = {
        "mode": m,
        "source": source,
        "source_label": source_label,
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": items[:10],
    }
    db.set_kline_cache(cache_key, res)
    return res


def fetch_market_overview(db: Database, force_refresh: bool = False) -> dict[str, Any]:
    """拉取 4 大核心指数、涨跌家数市场温度计、领涨/领跌板块 Top 5。"""
    cache_key = "market_overview"
    hit = _get_cached(db, cache_key, 120, force_refresh)
    if hit is not None:
        return hit

    source_label = "东方财富实时指数、涨跌家数与行业板块行情"
    try:
        quotes = fetch_batch_quotes(["1.000001", "0.399001", "0.399006", "1.000300"], timeout=6)
    except Exception:
        quotes = {}
    if not quotes:
        try:
            quotes = fetch_tencent_index_quotes(["000001", "399001", "399006", "000300"], timeout=6)
            if quotes:
                source_label = "腾讯财经实时指数（东财涨跌家数暂不可用）"
        except Exception:
            stale = db.get_kline_cache(cache_key)
            if stale:
                return stale[0]
            quotes = {}
    order = ["000001", "399001", "399006", "000300"]
    indices = [quotes[c] for c in order if c in quotes]

    # 上证 + 深证涨跌平家数（粗估全市场赚钱效应）；缺数据时绝不误报冰点！
    sh = quotes.get("000001") or {}
    sz = quotes.get("399001") or {}
    up_total = int(sh.get("up_count") or 0) + int(sz.get("up_count") or 0)
    down_total = int(sh.get("down_count") or 0) + int(sz.get("down_count") or 0)
    flat_total = int(sh.get("flat_count") or 0) + int(sz.get("flat_count") or 0)
    breadth_available = (up_total + down_total + flat_total) > 0
    if not breadth_available:
        temp_score = None
        temp_label = "⚠️ 广度暂不可用"
        temp_tip = "全市场涨跌家数接口暂不可用，请勿据此误判为市场冰点或盲目抄底。"
    else:
        denom = max(1, up_total + down_total)
        temp_score = int(round(up_total / denom * 100))
        if temp_score < 25:
            temp_label = "冰点"
            temp_tip = "绝大多数股票都在跌，管住手别抄底，保住本金最要紧。"
        elif temp_score < 45:
            temp_label = "偏冷"
            temp_tip = "市场赚钱效应偏弱，只看最稳的绿灯位置，切忌追高接盘。"
        elif temp_score < 68:
            temp_label = "温和"
            temp_tip = "多空相对均衡，按纪律找回踩企稳的标的，赚小钱就落袋。"
        else:
            temp_label = "火热"
            temp_tip = "普涨情绪高涨！越是热闹越要防追高站岗，持仓盈利注意分批落袋。"

    # 行业板块领涨 / 领跌 Top 5
    def _fetch_sectors(po: int) -> list[dict[str, Any]]:
        url = (
            "https://push2.eastmoney.com/api/qt/clist/get"
            f"?pn=1&pz=5&po={po}&np=1&fltt=2&invt=2&fid=f3"
            "&fs=m:90+t:2+f:!50&fields=f12,f14,f3,f62,f128,f140"
        )
        raw = json.loads(_http_get_text(url, timeout=8))
        rows = ((raw.get("data") or {}).get("diff")) or []
        return [
            {
                "code": str(r.get("f12") or ""),
                "name": str(r.get("f14") or ""),
                "pct": float(r["f3"]) if r.get("f3") not in (None, "-") else 0.0,
                "leader_name": str(r.get("f128") or ""),
                "leader_code": str(r.get("f140") or ""),
            }
            for r in rows
        ]

    top_sectors: list[dict[str, Any]] = []
    worst_sectors: list[dict[str, Any]] = []
    try:
        top_sectors = _fetch_sectors(1)
        worst_sectors = _fetch_sectors(0)
    except Exception:
        pass

    res = {
        "indices": indices,
        "breadth": {
            "breadth_available": breadth_available,
            "up": up_total,
            "down": down_total,
            "flat": flat_total,
            "temp_score": temp_score,
            "temp_label": temp_label,
            "temp_tip": temp_tip,
        },
        "top_sectors": top_sectors,
        "worst_sectors": worst_sectors,
        "source_label": source_label,
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    db.set_kline_cache(cache_key, res)
    return res


def fetch_market_news(db: Database, limit: int = 25, force_refresh: bool = False) -> list[dict[str, Any]]:
    """拉取东财 7×24 财经快讯并自动情绪/题材/行业传导打标。"""
    cache_key = f"market_news_v3:{limit}"
    hit = _get_cached(db, cache_key, 120, force_refresh)
    if hit is not None:
        return hit

    url = (
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
        f"?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize={int(limit)}&req_trace=1"
    )
    try:
        raw = json.loads(_http_get_text(url, timeout=8))
    except Exception:
        stale = db.get_kline_cache(cache_key)
        if stale:
            return stale[0]
        return []
    rows = ((raw.get("data") or {}).get("fastNewsList")) or []
    items: list[dict[str, Any]] = []
    for r in rows:
        title = str(r.get("title") or "").strip()
        summary = str(r.get("summary") or "").strip()
        if not title and not summary:
            continue
        tags = classify_news_tags(title, summary)
        raw_item = {
            "id": str(r.get("code") or ""),
            "time": str(r.get("showTime") or ""),
            "title": title or summary[:36],
            "summary": summary,
            "source_label": "东方财富 7×24 财经电报",
            **tags,
        }
        items.append(analyze_news_item(raw_item))
    db.set_kline_cache(cache_key, items)
    return items


def fetch_stock_news(
    db: Database,
    code: str,
    name: str,
    limit: int = 6,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """拉取个股新闻并执行风险关键词排雷扫描。"""
    norm_code = normalize_code(code)
    cache_key = f"stock_news:v2:{norm_code}"
    hit = _get_cached(db, cache_key, 300, force_refresh)
    if hit is not None:
        return hit

    keyword = (name or norm_code).replace("ETF", "").strip() or norm_code
    param = json.dumps(
        {
            "uid": "",
            "keyword": keyword,
            "type": ["cmsArticleWebOld"],
            "client": "web",
            "clientType": "web",
            "clientVersion": "curr",
            "param": {
                "cmsArticleWebOld": {
                    "searchScope": "default",
                    "sort": "default",
                    "pageIndex": 1,
                    "pageSize": int(limit),
                    "preTag": "",
                    "postTag": "",
                }
            },
        },
        ensure_ascii=False,
    )
    url = f"https://search-api-web.eastmoney.com/search/jsonp?cb=j&param={urllib.parse.quote(param)}"
    raw = _http_get_text(url, timeout=8)
    start = raw.find("(")
    end = raw.rfind(")")
    items: list[dict[str, Any]] = []
    if start >= 0 and end > start:
        parsed = json.loads(raw[start + 1 : end])
        rows = ((parsed.get("result") or {}).get("cmsArticleWebOld")) or []
        for r in rows:
            title = str(r.get("title") or "").strip()
            content = str(r.get("content") or "").replace("\u3000", " ").strip()
            tags = classify_news_tags(title, content)
            items.append(
                {
                    "date": str(r.get("date") or ""),
                    "title": title,
                    "summary": content[:110] + ("…" if len(content) > 110 else ""),
                    "media": str(r.get("mediaName") or "财经资讯"),
                    "url": str(r.get("url") or ""),
                    **tags,
                }
            )

    risk_alerts: list[str] = []
    if not is_etf_code(norm_code):
        nm_clean = str(name or "").replace(" ", "").strip()
        for it in items:
            if not it["risk_hits"]:
                continue
            hay = f"{it.get('title') or ''} {it.get('summary') or ''}"
            hay_clean = hay.replace(" ", "")
            about_self = (norm_code in hay) or (bool(nm_clean) and nm_clean != norm_code and nm_clean in hay_clean)
            if not about_self:
                continue
            for kw in it["risk_hits"]:
                if kw not in risk_alerts:
                    risk_alerts.append(kw)

    res = {
        "code": norm_code,
        "name": name,
        "keyword": keyword,
        "risk_count": sum(1 for it in items if it["sentiment"] == "negative"),
        "risk_alerts": risk_alerts[:6],
        "items": items,
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    db.set_kline_cache(cache_key, res)
    return res


def build_post_close_review(ctx: Any, force_refresh: bool = False) -> dict[str, Any]:
    """生成完整「休市后复盘」报告：大盘温度 + 板块 + 三大行动清单 + 复盘日记 + 快讯。"""
    db: Database = ctx.db
    try:
        overview = fetch_market_overview(db, force_refresh=force_refresh)
    except Exception:
        stale_ov = db.get_kline_cache("market_overview")
        overview = stale_ov[0] if stale_ov else {"indices": [], "breadth": {"up": 0, "down": 0, "flat": 0, "temp_score": 50, "temp_label": "暂不可用", "temp_tip": "指数接口短暂波动，稍后刷新重试。"}, "top_sectors": [], "worst_sectors": []}
    try:
        news = fetch_market_news(db, limit=25, force_refresh=force_refresh)
    except Exception:
        stale_n = db.get_kline_cache("market_news_v3:25")
        news = stale_n[0] if stale_n else []
    watchlist_summary = ctx.get_watchlist_summary(force_refresh=False)
    broker_state = ctx.get_broker_state()

    focus_buy: list[dict[str, Any]] = []
    forbid_list: list[dict[str, Any]] = []
    wait_list: list[dict[str, Any]] = []

    for it in watchlist_summary:
        if it["action"] == "BUY":
            focus_buy.append(it)
        elif it["action"] == "FORBID":
            forbid_list.append(it)
        else:
            wait_list.append(it)

    holding_alerts = []
    for p in broker_state.get("positions") or []:
        if p["hit_stop"]:
            tip = "破止损线！明天开盘优先纪律止损。"
            lvl = "danger"
        elif p["take_profit_ready"]:
            tip = f"已净赚 ¥{p['net_pnl']:.2f}（+{p['net_pnl_pct']:.2f}%），随时可落袋或抬保本。"
            lvl = "profit"
        elif p["avail_qty"] <= 0:
            tip = "T+1 锁仓中，明天解锁后重点关注止损与盈利落袋。"
            lvl = "info"
        else:
            tip = "持有观察，守住止损线不死扛。"
            lvl = "info"
        holding_alerts.append(
            {
                "code": p["code"],
                "name": p["name"],
                "qty": p["qty"],
                "avail_qty": p["avail_qty"],
                "net_pnl": p["net_pnl"],
                "net_pnl_pct": p["net_pnl_pct"],
                "tip": tip,
                "level": lvl,
            }
        )

    review_date = today_str()
    diary_today = db.get_daily_review(review_date) or {
        "review_date": review_date,
        "no_chase": 1,
        "no_dip": 1,
        "focus_codes": "",
        "note": "",
        "updated_at": "",
    }
    diary_history = db.list_daily_reviews(limit=14)

    return {
        "review_date": review_date,
        "overview": overview,
        "news": news,
        "lists": {
            "focus_buy": focus_buy,
            "holding_alerts": holding_alerts,
            "forbid_list": forbid_list,
            "wait_list": wait_list,
        },
        "review_stats": broker_state.get("review_stats") or {},
        "diary_today": diary_today,
        "diary_history": diary_history,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def deep_scan_news_opportunities(
    ctx: Any,
    max_budget: float | None = None,
    limit_news: int = 16,
) -> dict[str, Any]:
    """7×24 财经快讯全自动深挖诊断：自动过滤买不起/已涨高勿追/利空雷股，直接筛出快讯真机会。"""
    from concurrent.futures import ThreadPoolExecutor
    from .config import calc_min_lot_cost

    db: Database = ctx.db
    risk_cfg = db.get_risk_config()
    budget = float(risk_cfg.get("usable_budget", 0) or 0) if max_budget is None else float(max_budget or 0)

    news_list = fetch_market_news(db, limit=max(limit_news, 20), force_refresh=False)
    with_impacts = [n for n in news_list if (n.get("impacts") or [])][:limit_news]

    # 收集去重关联标的（最多 14 只，兼顾速度与覆盖）
    cand_map: dict[str, dict[str, Any]] = {}
    for n in with_impacts:
        for imp in n.get("impacts") or []:
            dir_s = str(imp.get("direction") or "关注")
            sec_s = str(imp.get("sector") or "")
            for c in imp.get("candidates") or []:
                code = normalize_code(c.get("code", ""))
                if len(code) != 6 or not code.isdigit():
                    continue
                if code not in cand_map:
                    cand_map[code] = {
                        "code": code,
                        "name": str(c.get("name") or code),
                        "is_etf": bool(c.get("is_etf")) or is_etf_code(code),
                        "sector": sec_s,
                        "direction": dir_s,
                        "news_title": str(n.get("title") or ""),
                    }
                if len(cand_map) >= 14:
                    break
            if len(cand_map) >= 14:
                break
        if len(cand_map) >= 14:
            break

    def _scan_one(cinfo: dict[str, Any]) -> dict[str, Any]:
        code = cinfo["code"]
        is_etf = bool(cinfo["is_etf"])
        try:
            ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            dec = ana["decision"]
            close = float(dec["last_price"])
            lot_cost = calc_min_lot_cost(close, is_etf)
            name = ana["name"] if (ana.get("name") and ana["name"] != code) else cinfo["name"]
            direction = cinfo["direction"]
            over_budget = budget > 0 and lot_cost > budget
            if "利空" in direction:
                v_tag, v_pill, v_score = "⚠️ 利空·规避", "pill-forbid", 10
            elif over_budget:
                v_tag, v_pill, v_score = f"💰 超预算(1手¥{int(round(lot_cost))})", "tag-neutral", 20
            elif dec["action"] == "FORBID":
                v_tag, v_pill, v_score = "🔴 已涨高/破位·勿追", "pill-forbid", 25
            elif dec["action"] == "SELL":
                v_tag, v_pill, v_score = "🟠 走弱·勿碰", "pill-sell", 30
            elif dec["action"] == "BUY":
                v_tag, v_pill, v_score = "🟢 真机会·可试仓", "pill-buy", 95
            else:
                v_tag, v_pill, v_score = "🟡 等回踩再看", "pill-wait", 65
            plan = dec.get("plan") or {}
            return {
                **cinfo,
                "name": name,
                "is_etf": is_etf,
                "last_price": close,
                "last_pct": dec["last_pct"],
                "bias20": dec["bias20"],
                "lot_cost": lot_cost,
                "affordable_lots": (int(budget // lot_cost) if (budget > 0 and lot_cost > 0) else None),
                "action": dec["action"],
                "badge": dec["badge"],
                "headline": dec["headline"],
                "stop_loss": float(plan.get("stop_loss") or round(close * 0.97, 3 if is_etf else 2)),
                "target_price": round(close * (1.02 if is_etf else 1.03), 3 if is_etf else 2),
                "verdict_tag": v_tag,
                "verdict_pill": v_pill,
                "verdict_score": v_score,
            }
        except Exception:
            return {
                **cinfo,
                "last_price": 0.0,
                "last_pct": 0.0,
                "lot_cost": 0.0,
                "verdict_tag": "⏳ 行情暂不可用",
                "verdict_pill": "tag-neutral",
                "verdict_score": 0,
            }

    diag_map: dict[str, dict[str, Any]] = {}
    if cand_map:
        with ThreadPoolExecutor(max_workers=5) as ex:
            for r in ex.map(_scan_one, list(cand_map.values())):
                diag_map[r["code"]] = r

    # 汇总最值得关注的 Top 6（优先 🟢 真机会 + 🟡 买得起且非利空）
    actionable = sorted(
        [x for x in diag_map.values() if x["verdict_score"] >= 60],
        key=lambda x: (x["verdict_score"], -float(x.get("bias20") or 0.0)),
        reverse=True,
    )[:6]

    enriched_news: list[dict[str, Any]] = []
    for n in with_impacts:
        n_copy = dict(n)
        new_imps = []
        for imp in n.get("impacts") or []:
            ic = dict(imp)
            ic["candidates"] = [diag_map.get(normalize_code(c.get("code", "")), c) for c in (imp.get("candidates") or [])]
            new_imps.append(ic)
        n_copy["impacts"] = new_imps
        enriched_news.append(n_copy)

    return {
        "usable_budget": budget,
        "scanned_symbols": len(diag_map),
        "top_actionable": actionable,
        "enriched_news": enriched_news,
        "source_label": "东方财富 7×24 快讯 + 实时日K三关体检 + 预算过滤",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
