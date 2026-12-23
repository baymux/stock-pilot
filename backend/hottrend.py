# -*- coding: utf-8 -*-
from __future__ import annotations

"""全网社交热搜雷达（Stock Pilot v0.9 · 灵感借鉴 run-bigpig/jcp/internal/services/hottrend）。

聚合 5 个国内免费实时热搜/热榜（并行拉取，5 分钟本机缓存，零第三方依赖）：
  1. 新浪微博热搜
  2. 百度热搜
  3. 今日头条热榜
  4. B站热搜
  5. 抖音热榜

自动筛出与 A 股行业/政策/科技/消费相关的热点，并映射候选 ETF 与龙头股，
附带「热搜高潮防追高」提示。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import time
import urllib.parse
import urllib.request
from typing import Any

from .db import Database
from .news_analyzer import analyze_news_item

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 8) -> dict[str, Any]:
    h = {"User-Agent": _UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def parse_weibo_hot(data: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    rows = ((data.get("data") or {}).get("realtime") or [])
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        word = str(r.get("word") or r.get("note") or "").strip()
        if not word:
            continue
        out.append(
            {
                "title": word,
                "hot_val": int(r.get("num") or 0),
                "tag": str(r.get("label_name") or "").strip(),
                "url": f"https://s.weibo.com/weibo?q={urllib.parse.quote('#' + word + '#')}",
            }
        )
        if len(out) >= limit:
            break
    return out


def parse_baidu_hot(data: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    cards = ((data.get("data") or {}).get("cards") or [])
    items: list[dict[str, Any]] = []
    for card in cards:
        for block in (card.get("content") or []):
            cand = block.get("content") if isinstance(block, dict) else None
            if isinstance(cand, list):
                for it in cand:
                    if isinstance(it, dict) and not it.get("isTop"):
                        w = str(it.get("word") or it.get("query") or "").strip()
                        if not w:
                            continue
                        items.append(
                            {
                                "title": w,
                                "hot_val": int(it.get("hotScore") or 0),
                                "tag": str(it.get("hotTag") or "").strip(),
                                "url": str(it.get("appUrl") or it.get("url") or f"https://www.baidu.com/s?wd={urllib.parse.quote(w)}"),
                            }
                        )
                        if len(items) >= limit:
                            return items
    return items


def parse_toutiao_hot(data: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    rows = data.get("data") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        title = str(r.get("Title") or "").strip()
        if not title:
            continue
        hv = 0
        try:
            hv = int(str(r.get("HotValue") or "0"))
        except Exception:
            pass
        out.append(
            {
                "title": title,
                "hot_val": hv,
                "tag": str(r.get("Label") or "").strip(),
                "url": str(r.get("Url") or f"https://www.toutiao.com/search?keyword={urllib.parse.quote(title)}"),
            }
        )
        if len(out) >= limit:
            break
    return out


def parse_bilibili_hot(data: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    rows = data.get("list") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        title = str(r.get("show_name") or r.get("keyword") or "").strip()
        if not title:
            continue
        out.append(
            {
                "title": title,
                "hot_val": int(r.get("score") or 0),
                "tag": "热搜",
                "url": f"https://search.bilibili.com/all?keyword={urllib.parse.quote(title)}",
            }
        )
        if len(out) >= limit:
            break
    return out


def parse_douyin_hot(data: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    rows = ((data.get("data") or {}).get("word_list") or [])
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        word = str(r.get("word") or "").strip()
        if not word:
            continue
        out.append(
            {
                "title": word,
                "hot_val": int(r.get("hot_value") or 0),
                "tag": "",
                "url": f"https://www.douyin.com/search/{urllib.parse.quote(word)}",
            }
        )
        if len(out) >= limit:
            break
    return out


_PLATFORM_SPECS = [
    ("weibo", "新浪微博热搜", "https://weibo.com/ajax/side/hotSearch", {"Referer": "https://weibo.com/"}, parse_weibo_hot),
    ("baidu", "百度热搜", "https://top.baidu.com/api/board?platform=wise&tab=realtime", {"Referer": "https://top.baidu.com/"}, parse_baidu_hot),
    ("toutiao", "今日头条热榜", "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc", {"Referer": "https://www.toutiao.com/"}, parse_toutiao_hot),
    ("bilibili", "B站热搜", "https://s.search.bilibili.com/main/hotword", {"Referer": "https://www.bilibili.com/"}, parse_bilibili_hot),
    ("douyin", "抖音热榜", "https://aweme.snssdk.com/aweme/v1/hot/search/list/", {}, parse_douyin_hot),
]


def fetch_social_hot_trends(db: Database, force_refresh: bool = False) -> dict[str, Any]:
    """并行拉取 5 大社交平台热搜并映射 A 股行业热点与防追高提醒。"""
    cache_key = "social_hottrend:all"
    if not force_refresh:
        hit = db.get_kline_cache(cache_key)
        if hit and (time.time() - hit[1] < 300):
            return hit[0]

    def _fetch_one(spec: tuple[str, str, str, dict[str, str], Any]) -> dict[str, Any]:
        pid, pname, url, hdrs, parser = spec
        try:
            raw = _get_json(url, headers=hdrs, timeout=8)
            rows = parser(raw, limit=18)
            enriched: list[dict[str, Any]] = []
            for idx, row in enumerate(rows, start=1):
                ana = analyze_news_item({"title": row["title"], "summary": ""})
                impacts = ana.get("impacts") or []
                enriched.append(
                    {
                        **row,
                        "rank": idx,
                        "platform_id": pid,
                        "platform_name": pname,
                        "is_finance": bool(impacts),
                        "impacts": impacts[:2],
                    }
                )
            return {"id": pid, "name": pname, "ok": bool(enriched), "count": len(enriched), "items": enriched, "error": ""}
        except Exception as exc:
            return {"id": pid, "name": pname, "ok": False, "count": 0, "items": [], "error": str(exc)[:80]}

    with ThreadPoolExecutor(max_workers=5) as ex:
        platforms = list(ex.map(_fetch_one, _PLATFORM_SPECS))

    # 汇总跨平台财经/产业链热点
    fin_map: dict[str, dict[str, Any]] = {}
    for p in platforms:
        for it in p["items"]:
            if not it.get("is_finance"):
                continue
            key = it["title"][:24]
            if key in fin_map:
                if p["name"] not in fin_map[key]["platforms"]:
                    fin_map[key]["platforms"].append(p["name"])
                fin_map[key]["best_rank"] = min(fin_map[key]["best_rank"], it["rank"])
            else:
                fin_map[key] = {
                    "title": it["title"],
                    "url": it["url"],
                    "platforms": [p["name"]],
                    "best_rank": it["rank"],
                    "hot_val": it["hot_val"],
                    "impacts": it["impacts"],
                    "anti_chase_tip": (
                        "⚠ 热搜前 5 往往情绪高潮，切忌直接追高，先点「体检」看乖离率！"
                        if it["rank"] <= 5
                        else "可点下方标的看图核验是否已提前大涨。"
                    ),
                }

    finance_topics = sorted(
        fin_map.values(),
        key=lambda x: (-len(x["platforms"]), x["best_rank"], -x["hot_val"]),
    )[:12]

    out = {
        "ok": any(p["ok"] for p in platforms),
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "ok_platforms": sum(1 for p in platforms if p["ok"]),
        "total_platforms": len(platforms),
        "platforms": platforms,
        "finance_topics": finance_topics,
    }
    db.set_kline_cache(cache_key, out)
    return out
