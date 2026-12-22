# -*- coding: utf-8 -*-
from __future__ import annotations

"""增强信息收集模块：免费底座 + 可选 API Key 数据源（Tushare / 博查 / Tavily）+ 群机器人推送。

设计原则：
  - 所有增强源均为选填，未配置时静默降级，不影响免费行情与量化选股。
  - 所有 API Key / Token / Webhook 仅存本机 SQLite，查询配置时一律脱敏返回。
  - 纯 Python 标准库 urllib 实现，零第三方依赖。
"""

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from .config import DATASOURCE_GUIDE, NOTIFY_GUIDE, is_etf_code, market_of, normalize_code
from .db import Database
from .news_review import fetch_stock_news

HARD_RISK_TERMS = ["立案", "退市", "暴雷", "爆雷", "违规", "行政处罚", "财务造假", "警示", "大幅预亏", "停牌核查"]
SOFT_RISK_TERMS = ["减持", "问询", "诉讼", "预亏", "亏损", "下调", "制裁"]


def _mask_secret(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) >= 12:
        return f"{s[:4]}***{s[-4:]}"
    return "***已配置***"


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 10) -> dict[str, Any]:
    h = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.4"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=h,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _ts_code(code: str) -> str:
    c = normalize_code(code)
    suffix = "SH" if market_of(c) == 1 else "SZ"
    return f"{c}.{suffix}"


def _cache_get(db: Database, key: str, ttl: int) -> Any | None:
    hit = db.get_kline_cache(key)
    if not hit:
        return None
    payload, updated_at = hit
    if time.time() - updated_at < ttl:
        return payload
    return None


def get_masked_datasource_config(db: Database) -> dict[str, Any]:
    cfg = db.get_datasource_config()
    tushare_raw = str(cfg.get("tushare_token") or "")
    bocha_raw = str(cfg.get("bocha_api_key") or "")
    tavily_raw = str(cfg.get("tavily_api_key") or "")
    webhook_raw = str(cfg.get("notify_webhook_url") or "")
    enabled_count = sum(1 for x in (tushare_raw, bocha_raw, tavily_raw) if x)
    return {
        "has_tushare": bool(tushare_raw),
        "tushare_token_masked": _mask_secret(tushare_raw),
        "has_bocha": bool(bocha_raw),
        "bocha_api_key_masked": _mask_secret(bocha_raw),
        "has_tavily": bool(tavily_raw),
        "tavily_api_key_masked": _mask_secret(tavily_raw),
        "has_notify": bool(webhook_raw),
        "notify_webhook_url_masked": _mask_secret(webhook_raw),
        "notify_type": cfg.get("notify_type", "feishu"),
        "notify_enabled": bool(cfg.get("notify_enabled", False)),
        "enabled_count": enabled_count,
        "free_sources": [
            {"name": "东方财富公开行情 / 日K / 分时", "status": "已内置 · 免配置"},
            {"name": "腾讯行情（断线自动兜底）", "status": "已内置 · 免配置"},
            {"name": "东方财富股吧人气榜 / 7×24快讯 / 个股资讯", "status": "已内置 · 免配置"},
        ],
        "guide": DATASOURCE_GUIDE,
        "notify_guide": NOTIFY_GUIDE,
    }


def fetch_tushare_basic(db: Database, code: str) -> dict[str, Any] | None:
    """获取 Tushare Pro 最新日度估值指标（PE/PB/股息率/市值）。未配置 Token 返回 None。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None

    cache_key = f"ts_basic:{c}"
    cached = _cache_get(db, cache_key, ttl=6 * 3600)
    if cached is not None:
        return cached

    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=14)).strftime("%Y%m%d")
    try:
        resp = _post_json(
            "https://api.tushare.pro",
            {
                "api_name": "daily_basic",
                "token": token,
                "params": {
                    "ts_code": _ts_code(c),
                    "start_date": start_dt,
                    "end_date": end_dt,
                },
                "fields": "ts_code,trade_date,pe_ttm,pb,turnover_rate,dv_ttm,total_mv",
            },
            timeout=8,
        )
        if int(resp.get("code") or -1) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items or not fields:
            return None
        items.sort(key=lambda r: str(r[fields.index("trade_date")]) if "trade_date" in fields else "", reverse=True)
        row = dict(zip(fields, items[0]))
        pe_ttm = row.get("pe_ttm")
        pb = row.get("pb")
        dv_ttm = row.get("dv_ttm")
        total_mv_wan = row.get("total_mv")
        turnover = row.get("turnover_rate")

        tags: list[str] = []
        risk_flag = False
        if pe_ttm is not None:
            if float(pe_ttm) < 0:
                tags.append("亏损股警示(PE<0)")
                risk_flag = True
            elif 0 < float(pe_ttm) <= 20:
                tags.append("估值偏低")
            elif float(pe_ttm) >= 60:
                tags.append("高估值偏贵")
        if dv_ttm is not None and float(dv_ttm) >= 3.5:
            tags.append(f"高股息({float(dv_ttm):.1f}%)")

        result = {
            "source": "Tushare Pro",
            "trade_date": str(row.get("trade_date") or ""),
            "pe_ttm": round(float(pe_ttm), 2) if pe_ttm is not None else None,
            "pb": round(float(pb), 2) if pb is not None else None,
            "dv_ttm": round(float(dv_ttm), 2) if dv_ttm is not None else None,
            "turnover_rate": round(float(turnover), 2) if turnover is not None else None,
            "total_mv_yi": round(float(total_mv_wan) / 10000.0, 1) if total_mv_wan is not None else None,
            "tags": tags,
            "risk_flag": risk_flag,
        }
        db.set_kline_cache(cache_key, result)
        return result
    except Exception:
        return None


def search_bocha_news(db: Database, query: str, count: int = 5) -> list[dict[str, Any]]:
    """使用博查 Bocha 中文全网搜索补充近 7 天新闻。未配置 Key 返回 []。"""
    key = str(db.get_datasource_config().get("bocha_api_key") or "").strip()
    if not key or not query.strip():
        return []
    cache_key = f"bocha:{query.strip()}"
    cached = _cache_get(db, cache_key, ttl=1800)
    if cached is not None:
        return cached
    try:
        resp = _post_json(
            "https://api.bochaai.com/v1/web-search",
            {
                "query": query.strip(),
                "freshness": "oneWeek",
                "summary": True,
                "count": int(count),
            },
            headers={"Authorization": f"Bearer {key}"},
            timeout=10,
        )
        pages = ((resp.get("data") or {}).get("webPages") or {}).get("value") or []
        out: list[dict[str, Any]] = []
        for p in pages[:count]:
            out.append(
                {
                    "title": str(p.get("name") or "").strip(),
                    "summary": str(p.get("summary") or p.get("snippet") or "").strip()[:180],
                    "url": str(p.get("url") or "").strip(),
                    "site": str(p.get("siteName") or "").strip(),
                    "published_at": str(p.get("datePublished") or "")[:10],
                    "source": "博查搜索",
                }
            )
        db.set_kline_cache(cache_key, out)
        return out
    except Exception:
        return []


def search_tavily_news(db: Database, query: str, count: int = 5) -> list[dict[str, Any]]:
    """使用 Tavily 补充近 7 天全网/海外新闻。未配置 Key 返回 []。"""
    key = str(db.get_datasource_config().get("tavily_api_key") or "").strip()
    if not key or not query.strip():
        return []
    cache_key = f"tavily:{query.strip()}"
    cached = _cache_get(db, cache_key, ttl=1800)
    if cached is not None:
        return cached
    try:
        resp = _post_json(
            "https://api.tavily.com/search",
            {
                "api_key": key,
                "query": query.strip(),
                "topic": "news",
                "days": 7,
                "max_results": int(count),
            },
            timeout=10,
        )
        results = resp.get("results") or []
        out: list[dict[str, Any]] = []
        for r in results[:count]:
            out.append(
                {
                    "title": str(r.get("title") or "").strip(),
                    "summary": str(r.get("content") or "").strip()[:180],
                    "url": str(r.get("url") or "").strip(),
                    "site": str(r.get("url") or "").split("/")[2] if "://" in str(r.get("url") or "") else "",
                    "published_at": str(r.get("published_date") or "")[:10],
                    "source": "Tavily",
                }
            )
        db.set_kline_cache(cache_key, out)
        return out
    except Exception:
        return []


def fetch_enriched_stock_intel(db: Database, code: str, name: str, limit: int = 6) -> dict[str, Any]:
    """统一多源个股情报聚合：免费东财新闻 + 已配置的 Tushare / 博查 / Tavily。"""
    c = normalize_code(code)
    nm = str(name or c).strip()
    sources_used: list[str] = ["东方财富个股资讯"]
    base_news: list[dict[str, Any]] = []
    base_risk_alerts: list[str] = []

    try:
        sn = fetch_stock_news(db, c, nm, limit=limit, force_refresh=False)
        base_news = sn.get("items") or []
        base_risk_alerts = sn.get("risk_alerts") or []
    except Exception:
        pass

    fundamentals = fetch_tushare_basic(db, c)
    if fundamentals:
        sources_used.append("Tushare Pro 基本面")

    extra_news: list[dict[str, Any]] = []
    bocha_items = search_bocha_news(db, f"{nm} {c} A股 最新消息 公告", count=4)
    if bocha_items:
        sources_used.append("博查中文搜索")
        extra_news.extend(bocha_items)

    tavily_items = search_tavily_news(db, f"{nm} {c} stock news", count=3)
    if tavily_items:
        sources_used.append("Tavily 全球检索")
        extra_news.extend(tavily_items)

    # 跨源硬排雷扫描
    all_text = " ".join(
        [str(x.get("title") or "") + " " + str(x.get("summary") or "") for x in base_news]
        + [str(x.get("title") or "") + " " + str(x.get("summary") or "") for x in extra_news]
    )
    hard_hits = [kw for kw in HARD_RISK_TERMS if kw in all_text]
    soft_hits = [kw for kw in SOFT_RISK_TERMS if kw in all_text and kw not in hard_hits]
    if "ST" in nm.upper() or "退" in nm:
        hard_hits.insert(0, "ST/退市风险股")
    if fundamentals and fundamentals.get("risk_flag"):
        soft_hits.append("亏损股(PE为负)")

    return {
        "code": c,
        "name": nm,
        "sources_used": sources_used,
        "fundamentals": fundamentals,
        "base_news": base_news,
        "extra_news": extra_news,
        "risk_alerts": list(dict.fromkeys([*base_risk_alerts, *soft_hits]))[:6],
        "hard_risk_hits": list(dict.fromkeys(hard_hits))[:6],
    }


def send_webhook_notification(db: Database, title: str, content_text: str) -> dict[str, Any]:
    """向飞书 / 企业微信 / 钉钉群机器人发送通知。"""
    cfg = db.get_datasource_config()
    webhook = str(cfg.get("notify_webhook_url") or "").strip()
    ntype = str(cfg.get("notify_type") or "feishu")
    if not webhook:
        return {"ok": False, "error": "尚未配置群机器人 Webhook 地址，请先在「⚙ 配置中心 → ④ 推送与提示词」填写。"}

    full_text = f"【稳赚小助手 · {title}】\n{content_text}".strip()
    try:
        if ntype == "wecom":
            payload = {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{content_text}"}}
        elif ntype == "dingtalk":
            payload = {"msgtype": "markdown", "markdown": {"title": f"稳赚 {title}", "text": f"### 稳赚 · {title}\n{content_text}"}}
        else:
            payload = {"msg_type": "text", "content": {"text": full_text}}
        resp = _post_json(webhook, payload, timeout=8)
        errcode = resp.get("errcode", resp.get("code", 0))
        if errcode not in (0, None, "0"):
            return {"ok": False, "error": f"推送接口返回异常：{resp}"}
        return {"ok": True, "message": f"✅ 已推送到{NOTIFY_GUIDE.get(ntype, {}).get('name', ntype)}"}
    except Exception as exc:
        return {"ok": False, "error": f"推送失败：{exc}"}


def test_datasource(db: Database, source_id: str) -> dict[str, Any]:
    """测试单个增强数据源或群机器人连通性。"""
    sid = str(source_id or "").strip().lower()
    cfg = db.get_datasource_config()

    if sid == "tushare":
        token = str(cfg.get("tushare_token") or "").strip()
        if not token:
            return {"ok": False, "error": "请先粘贴并保存 Tushare Pro Token。"}
        try:
            resp = _post_json(
                "https://api.tushare.pro",
                {
                    "api_name": "trade_cal",
                    "token": token,
                    "params": {"exchange": "SSE", "limit": 1},
                    "fields": "cal_date,is_open",
                },
                timeout=8,
            )
            if int(resp.get("code") or -1) == 0:
                return {"ok": True, "message": "✅ Tushare Pro Token 验证通过！已解锁基本面估值与亏损排雷。"}
            return {"ok": False, "error": f"Tushare 返回错误：{resp.get('msg') or resp}"}
        except Exception as exc:
            return {"ok": False, "error": f"连接 Tushare 失败：{exc}"}

    if sid == "bocha":
        key = str(cfg.get("bocha_api_key") or "").strip()
        if not key:
            return {"ok": False, "error": "请先粘贴并保存博查 Bocha API Key。"}
        try:
            resp = _post_json(
                "https://api.bochaai.com/v1/web-search",
                {"query": "沪深300ETF", "freshness": "oneWeek", "summary": False, "count": 1},
                headers={"Authorization": f"Bearer {key}"},
                timeout=10,
            )
            pages = ((resp.get("data") or {}).get("webPages") or {}).get("value") or []
            if resp.get("code") == 200 or pages:
                return {"ok": True, "message": f"✅ 博查搜索连接成功（返回 {len(pages)} 条测试结果）。"}
            return {"ok": False, "error": f"博查返回异常：{resp.get('message') or resp}"}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": f"博查鉴权或请求失败（HTTP {exc.code}），请核对 API Key。"}
        except Exception as exc:
            return {"ok": False, "error": f"连接博查失败：{exc}"}

    if sid == "tavily":
        key = str(cfg.get("tavily_api_key") or "").strip()
        if not key:
            return {"ok": False, "error": "请先粘贴并保存 Tavily API Key。"}
        try:
            resp = _post_json(
                "https://api.tavily.com/search",
                {"api_key": key, "query": "China ETF market news", "topic": "news", "max_results": 1},
                timeout=10,
            )
            if "results" in resp:
                return {"ok": True, "message": f"✅ Tavily 搜索连接成功（返回 {len(resp.get('results') or [])} 条测试结果）。"}
            return {"ok": False, "error": f"Tavily 返回异常：{resp}"}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": f"Tavily 鉴权失败（HTTP {exc.code}），请核对 tvly- 密钥。"}
        except Exception as exc:
            return {"ok": False, "error": f"连接 Tavily 失败：{exc}"}

    if sid == "notify":
        return send_webhook_notification(db, "连接测试", "🎉 恭喜！你的稳赚小助手通知推送已连通，后续可一键接收作战计划与复盘提醒。")

    return {"ok": False, "error": f"未知数据源：{sid}"}
