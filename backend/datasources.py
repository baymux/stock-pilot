# -*- coding: utf-8 -*-
from __future__ import annotations

"""增强信息收集模块 v0.6：
  - 免费底座：东方财富个股资讯 + 东方财富官方公告列表（np-anotice-stock）
  - 可选增强：Tushare Pro（daily_basic 估值 / share_float 限售解禁 / daily 商业备用日K / 可选 fina_indicator & moneyflow）
  - 可选搜索：博查 Bocha 中文深度搜索 / Tavily 全球检索
  - 可选推送：飞书 / 企业微信 / 钉钉群机器人

注意：所有 API Key / Token / Webhook 仅存本机 SQLite，查询一律脱敏。
"""

import json
from concurrent.futures import ThreadPoolExecutor
from . import credentials
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from .config import DATASOURCE_GUIDE, NOTIFY_GUIDE, calc_min_lot_cost, is_etf_code, market_of, normalize_code
from .db import Database
from .news_review import fetch_stock_news

HARD_RISK_TERMS = ["立案", "退市", "暴雷", "爆雷", "违规", "行政处罚", "财务造假", "警示", "大幅预亏", "停牌核查"]
SOFT_RISK_TERMS = ["减持", "问询", "诉讼", "预亏", "亏损", "下调", "制裁", "解禁"]
ETF_RISK_TERMS = ["清盘", "终止上市", "暂停申赎", "大幅折价", "高溢价风险"]


def _is_item_about_symbol(text: str, code: str, name: str) -> bool:
    """判断普通财经快讯是否真的提及当前标的（避免大盘综述提及别家退市股误报）。"""
    hay = str(text or "")
    if not hay:
        return False
    c = normalize_code(code)
    if c and c in hay:
        return True
    nm_compact = re.sub(r"\s+", "", str(name or "").strip())
    if nm_compact and nm_compact != c:
        hay_compact = re.sub(r"\s+", "", hay)
        if nm_compact in hay_compact:
            return True
        if is_etf_code(c):
            base_nm = re.sub(r"(?i)ETF$", "", nm_compact).strip()
            if len(base_nm) >= 3 and base_nm in hay_compact:
                return True
    return False


def _mask_secret(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) >= 12:
        return f"{s[:4]}***{s[-4:]}"
    return "***已配置***"


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 10) -> dict[str, Any]:
    h = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.6"}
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


def _get_json(url: str, timeout: int = 8) -> dict[str, Any]:
    h = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://data.eastmoney.com/",
    }
    req = urllib.request.Request(url, headers=h)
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


def _cache_get_entry(db: Database, key: str, ttl: int, empty_ttl: int = 600) -> tuple[bool, Any]:
    """返回 (hit, value)。负缓存 {"__empty__": True} 仅保留 empty_ttl 秒。"""
    hit = db.get_kline_cache(key)
    if not hit:
        return (False, None)
    payload, updated_at = hit
    age = time.time() - updated_at
    if isinstance(payload, dict) and payload.get("__empty__"):
        if age < empty_ttl:
            return (True, None)
        return (False, None)
    if age < ttl:
        return (True, payload)
    return (False, None)


def _tushare_code(resp: dict[str, Any]) -> int:
    """安全解析 Tushare 响应 code（避免 0 被 `or -1` 误判为 -1！）。"""
    v = resp.get("code")
    if v is None:
        return -1
    try:
        return int(v)
    except Exception:
        return -1


def _tushare_call(token: str, api_name: str, params: dict[str, Any], fields: str, timeout: int = 8) -> dict[str, Any]:
    return _post_json(
        "https://api.tushare.pro",
        {"api_name": api_name, "token": token, "params": params, "fields": fields},
        timeout=timeout,
    )


def _checked_tushare(db, token, *args, **kw):
    try:
        result = _tushare_call(token, *args, **kw)
        code = _tushare_code(result)
        state = "ok" if code == 0 else credentials.classify(result.get("msg"), code)
        if code != 40203:
            credentials.record(db, "tushare", token, state)
        return result
    except Exception as exc:
        credentials.record(db, "tushare", token, credentials.classify(exc, getattr(exc, "code", 0)))
        raise


def get_masked_datasource_config(db: Database) -> dict[str, Any]:
    cfg = db.get_datasource_config()
    tushare_raw = str(cfg.get("tushare_token") or "")
    bocha_raw = str(cfg.get("bocha_api_key") or "")
    tavily_raw = str(cfg.get("tavily_api_key") or "")
    em_bid_raw = str(cfg.get("eastmoney_qgqp_bid") or "")
    iwc_cookie_raw = str(cfg.get("iwencai_cookie") or "")
    x_bearer_raw = str(cfg.get("x_bearer_token") or "")
    x_rss_raw = str(cfg.get("x_rss_base_url") or "")
    wb_cookie_raw = str(cfg.get("weibo_cookie") or "")
    webhook_raw = str(cfg.get("notify_webhook_url") or "")
    x_connected = bool(x_bearer_raw or x_rss_raw or tavily_raw)
    if x_bearer_raw:
        x_mode = "官方 API v2"
    elif x_rss_raw:
        x_mode = "RSSHub 镜像"
    elif tavily_raw:
        x_mode = "Tavily 全网检索 (x.com)"
    else:
        x_mode = "未连接"
    enabled_count = sum(1 for x in (tushare_raw, bocha_raw, tavily_raw, em_bid_raw, x_bearer_raw, x_rss_raw, wb_cookie_raw) if x)
    return {
        "has_tushare": bool(tushare_raw),
        "tushare_token_masked": _mask_secret(tushare_raw),
        "has_bocha": bool(bocha_raw),
        "bocha_api_key_masked": _mask_secret(bocha_raw),
        "has_tavily": bool(tavily_raw),
        "tavily_api_key_masked": _mask_secret(tavily_raw),
        "has_eastmoney_qgqp_bid": bool(em_bid_raw),
        "eastmoney_qgqp_bid_masked": _mask_secret(em_bid_raw),
        "eastmoney_smart_tag_ready": True,
        "has_x_bearer_token": bool(x_bearer_raw),
        "x_bearer_token_masked": _mask_secret(x_bearer_raw),
        "has_x_rss": bool(x_rss_raw),
        "x_rss_base_url": x_rss_raw,
        "has_weibo_cookie": bool(wb_cookie_raw),
        "weibo_cookie_masked": _mask_secret(wb_cookie_raw),
        "x_connected": x_connected,
        "x_connect_mode": x_mode,
        "has_notify": bool(webhook_raw),
        "notify_webhook_url_masked": _mask_secret(webhook_raw),
        "notify_type": cfg.get("notify_type", "feishu"),
        "notify_enabled": bool(cfg.get("notify_enabled", False)),
        "enabled_count": enabled_count,
        "free_sources": [
            {"name": "东方财富公开行情 / 日K / 分时 / 官方公告", "status": "已内置 · 免配置"},
            {"name": "东方财富妙想 / 智能问句选股（全市场5,000+）", "status": "已内置 · 免登录直连"},
            {"name": "腾讯行情（断线第 2 备源）", "status": "已内置 · 免配置"},
            {"name": "东方财富股吧人气榜 / 7×24快讯 / 个股资讯", "status": "已内置 · 免配置"},
        ],
        "guide": DATASOURCE_GUIDE,
        "notify_guide": NOTIFY_GUIDE,
    }


def fetch_tushare_basic(db: Database, code: str) -> dict[str, Any] | None:
    """Tushare Pro 最新日度估值指标（PE/PB/股息率/市值）。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None
    cache_key = f"ts_basic:{c}"
    hit, cached = _cache_get_entry(db, cache_key, ttl=6 * 3600)
    if hit:
        return cached
    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=14)).strftime("%Y%m%d")
    try:
        resp = _checked_tushare(db,
            token,
            "daily_basic",
            {"ts_code": _ts_code(c), "start_date": start_dt, "end_date": end_dt},
            "ts_code,trade_date,pe_ttm,pb,turnover_rate,dv_ttm,total_mv",
        )
        if _tushare_code(resp) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items or not fields:
            db.set_kline_cache(cache_key, {"__empty__": True})
            return None
        items.sort(key=lambda r: str(r[fields.index("trade_date")]) if "trade_date" in fields else "", reverse=True)
        row = dict(zip(fields, items[0]))
        pe_ttm, pb, dv_ttm = row.get("pe_ttm"), row.get("pb"), row.get("dv_ttm")
        total_mv_wan, turnover = row.get("total_mv"), row.get("turnover_rate")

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


def fetch_tushare_float(db: Database, code: str) -> dict[str, Any] | None:
    """Tushare Pro 未来 60 天限售解禁排雷预警（避开解禁砸盘坑）。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None
    cache_key = f"ts_float:{c}"
    hit, cached = _cache_get_entry(db, cache_key, ttl=12 * 3600)
    if hit:
        return cached
    start_dt = datetime.now().strftime("%Y%m%d")
    end_dt = (datetime.now() + timedelta(days=60)).strftime("%Y%m%d")
    try:
        resp = _checked_tushare(db,
            token,
            "share_float",
            {"ts_code": _ts_code(c), "start_date": start_dt, "end_date": end_dt},
            "ts_code,float_date,float_share,float_ratio,holder_name",
        )
        if _tushare_code(resp) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items:
            res = {"count": 0, "upcoming_floats": [], "risk_flag": False}
            db.set_kline_cache(cache_key, res)
            return res
        floats = [dict(zip(fields, row)) for row in items[:5]]
        res = {
            "count": len(items),
            "upcoming_floats": [
                {
                    "date": str(x.get("float_date") or ""),
                    "ratio_pct": round(float(x.get("float_ratio") or 0.0), 2),
                    "holder": str(x.get("holder_name") or "")[:20],
                }
                for x in floats
            ],
            "risk_flag": len(items) > 0,
        }
        db.set_kline_cache(cache_key, res)
        return res
    except Exception:
        return None


def fetch_tushare_fina(db: Database, code: str) -> dict[str, Any] | None:
    """Tushare Pro 财务健康指标（ROE/净利同比/负债率），无权限时缓存 6h 静默降级。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None
    cache_key = f"ts_fina:{c}"
    hit, cached = _cache_get_entry(db, cache_key, ttl=6 * 3600)
    if hit:
        return None if (isinstance(cached, dict) and cached.get("_no_perm")) else cached
    try:
        resp = _checked_tushare(db,
            token,
            "fina_indicator",
            {"ts_code": _ts_code(c), "limit": 1},
            "ts_code,end_date,roe,netprofit_yoy,debt_to_assets",
        )
        if _tushare_code(resp) == 40203:
            db.set_kline_cache(cache_key, {"_no_perm": True})
            return None
        if _tushare_code(resp) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items:
            db.set_kline_cache(cache_key, {"__empty__": True})
            return None
        row = dict(zip(fields, items[0]))
        res = {
            "end_date": str(row.get("end_date") or ""),
            "roe": round(float(row["roe"]), 2) if row.get("roe") is not None else None,
            "netprofit_yoy": round(float(row["netprofit_yoy"]), 2) if row.get("netprofit_yoy") is not None else None,
            "debt_to_assets": round(float(row["debt_to_assets"]), 2) if row.get("debt_to_assets") is not None else None,
        }
        db.set_kline_cache(cache_key, res)
        return res
    except Exception:
        return None


def fetch_tushare_moneyflow(db: Database, code: str) -> dict[str, Any] | None:
    """Tushare Pro 近 5 日主力净流入，无权限时静默降级。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None
    cache_key = f"ts_mf:{c}"
    hit, cached = _cache_get_entry(db, cache_key, ttl=4 * 3600)
    if hit:
        return None if (isinstance(cached, dict) and cached.get("_no_perm")) else cached
    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=12)).strftime("%Y%m%d")
    try:
        resp = _checked_tushare(db,
            token,
            "moneyflow",
            {"ts_code": _ts_code(c), "start_date": start_dt, "end_date": end_dt},
            "ts_code,trade_date,net_mf_amount",
        )
        if _tushare_code(resp) == 40203:
            db.set_kline_cache(cache_key, {"_no_perm": True})
            return None
        if _tushare_code(resp) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items:
            db.set_kline_cache(cache_key, {"__empty__": True})
            return None
        idx_d = fields.index("trade_date")
        idx_a = fields.index("net_mf_amount")
        items.sort(key=lambda r: str(r[idx_d]), reverse=True)
        last5 = [float(r[idx_a] or 0.0) for r in items[:5]]
        res = {
            "latest_date": str(items[0][idx_d]),
            "net_1d_wan": round(last5[0], 1),
            "net_5d_wan": round(sum(last5), 1),
        }
        db.set_kline_cache(cache_key, res)
        return res
    except Exception:
        return None


def fetch_tushare_daily_klines(db: Database, code: str, limit: int = 240) -> dict[str, Any] | None:
    """Tushare Pro A 股日线（作为东财/腾讯都断线时的第 3 级商业备用行情源）。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return None
    token = str(db.get_datasource_config().get("tushare_token") or "").strip()
    if not token:
        return None
    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=int(limit * 1.8) + 20)).strftime("%Y%m%d")
    try:
        resp = _checked_tushare(db,
            token,
            "daily",
            {"ts_code": _ts_code(c), "start_date": start_dt, "end_date": end_dt},
            "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
        )
        if _tushare_code(resp) != 0:
            return None
        data = resp.get("data") or {}
        fields = data.get("fields") or []
        items = data.get("items") or []
        if not items or not fields:
            return None
        rows = [dict(zip(fields, r)) for r in items]
        rows.sort(key=lambda x: str(x.get("trade_date") or ""))
        rows = rows[-limit:]
        bars = []
        for x in rows:
            td = str(x["trade_date"])
            t_fmt = f"{td[:4]}-{td[4:6]}-{td[6:8]}" if len(td) == 8 else td
            bars.append(
                {
                    "time": t_fmt,
                    "open": float(x["open"]),
                    "close": float(x["close"]),
                    "high": float(x["high"]),
                    "low": float(x["low"]),
                    "volume": float(x.get("vol") or 0.0),
                    "amount": float(x.get("amount") or 0.0) * 1000.0,
                    "pct": round(float(x.get("pct_chg") or 0.0), 2),
                }
            )
        return {
            "code": c,
            "name": c,
            "is_etf": False,
            "decimal": 2,
            "period": "1d",
            "bars": bars,
            "source": "tushare",
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    except Exception:
        return None


def fetch_eastmoney_announcements(
    db: Database,
    code: str,
    limit: int = 5,
    raise_on_error: bool = False,
) -> list[dict[str, Any]]:
    """免费获取东方财富 A 股官方公司公告列表，严格校验业务状态与响应结构，错误绝不缓存。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return []
    lim = max(1, int(limit))
    cache_key = f"em_ann:v2:{c}:{lim}"
    cached = _cache_get(db, cache_key, ttl=1800)
    if cached is not None:
        return cached
    url = (
        "https://np-anotice-stock.eastmoney.com/api/security/ann"
        f"?sr=-1&page_size={lim}&page_index=1&ann_type=A&client_source=web&stock_list={urllib.parse.quote(c)}"
    )
    try:
        resp = _get_json(url, timeout=8)
        if not isinstance(resp, dict):
            raise RuntimeError("东财公告响应格式异常（非 JSON 对象）")
        if resp.get("success") is False:
            raise RuntimeError(f"东财公告业务失败：{resp.get('error') or resp.get('message') or 'success=false'}")
        biz_code = resp.get("code")
        if biz_code not in (None, 0, "0", 1, "1"):
            raise RuntimeError(f"东财公告返回异常码（code={biz_code}）：{resp.get('message') or resp.get('error') or ''}")
        data_obj = resp.get("data")
        if not isinstance(data_obj, dict) or not isinstance(data_obj.get("list"), list):
            raise RuntimeError("东财公告缺少 data.list 列表结构")
        rows = data_obj["list"]
        out: list[dict[str, Any]] = []
        for r in rows[:lim]:
            if not isinstance(r, dict):
                continue
            title = str(r.get("title") or "").strip()
            art_code = str(r.get("art_code") or "").strip()
            dt = str(r.get("notice_date") or "")[:10]
            risk_hits = [kw for kw in (*HARD_RISK_TERMS, *SOFT_RISK_TERMS) if kw in title]
            out.append(
                {
                    "id": art_code,
                    "title": title,
                    "date": dt,
                    "url": f"https://data.eastmoney.com/notices/detail/{c}/{art_code}.html" if art_code else "",
                    "source": "eastmoney",
                    "risk_hits": risk_hits[:3],
                }
            )
        db.set_kline_cache(cache_key, out)
        return out
    except Exception:
        if raise_on_error:
            raise
        return []


def fetch_cninfo_announcements(
    db: Database,
    code: str,
    limit: int = 5,
    raise_on_error: bool = False,
) -> list[dict[str, Any]]:
    """巨潮资讯（CNINFO）官方 A 股公告独立适配器，补充东财公告排雷。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return []
    lim = max(1, min(20, int(limit)))
    ck = f"cninfo_ann:v2:{c}:{lim}"
    cached = _cache_get(db, ck, ttl=1800)
    if cached is not None:
        return cached
    url = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
    form = urllib.parse.urlencode(
        {
            "pageNum": "1",
            "pageSize": str(lim),
            "column": "sse" if c.startswith("6") else "szse",
            "tabName": "fulltext",
            "stock": "",
            "searchkey": c,
            "secid": "",
            "plate": "",
            "category": "",
            "trade": "",
            "isHLtitle": "true",
        }
    ).encode("utf-8")
    try:
        req = urllib.request.Request(
            url,
            data=form,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(payload, dict) or not isinstance(payload.get("announcements"), list):
            raise RuntimeError("巨潮公告响应格式异常（缺少 announcements 列表）")
        rows = payload["announcements"]
        out: list[dict[str, Any]] = []
        fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in rows[:lim]:
            if not isinstance(r, dict):
                continue
            sec_code = str(r.get("secCode") or "")
            if sec_code and sec_code != c:
                continue
            title = re.sub(r"<[^>]+>", "", str(r.get("announcementTitle") or "")).strip()
            adj_url = str(r.get("adjunctUrl") or "").strip()
            ts_ms = r.get("announcementTime")
            dt_str = ""
            if isinstance(ts_ms, (int, float)) and ts_ms > 0:
                dt_str = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
            risk_hits = [kw for kw in (*HARD_RISK_TERMS, *SOFT_RISK_TERMS) if kw in title]
            out.append(
                {
                    "id": str(r.get("announcementId") or ""),
                    "title": title,
                    "date": dt_str,
                    "url": f"https://static.cninfo.com.cn/{adj_url.lstrip('/')}" if adj_url else "",
                    "source": "cninfo",
                    "fetched_at": fetched_at,
                    "risk_hits": risk_hits[:3],
                }
            )
        db.set_kline_cache(ck, out)
        return out
    except Exception:
        if raise_on_error:
            raise
        return []


def search_bocha_news(db: Database, query: str, count: int = 5) -> list[dict[str, Any]]:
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
            {"query": query.strip(), "freshness": "oneWeek", "summary": True, "count": int(count)},
            headers={"Authorization": f"Bearer {key}"},
            timeout=10,
        )
        pages = ((resp.get("data") or {}).get("webPages") or {}).get("value") or []
        if not (resp.get("code") == 200 or pages):
            credentials.record(db, "bocha", key, credentials.classify(resp))
            return []
        credentials.record(db, "bocha", key, "ok")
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
    except Exception as exc:
        credentials.record(db, "bocha", key, credentials.classify(exc, getattr(exc, "code", 0)))
        return []


def search_tavily_news(db: Database, query: str, count: int = 5) -> list[dict[str, Any]]:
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
            {"api_key": key, "query": query.strip(), "topic": "news", "days": 7, "max_results": int(count)},
            timeout=10,
        )
        results = resp.get("results") or []
        if not (isinstance(resp.get("results"), list)):
            credentials.record(db, "tavily", key, credentials.classify(resp))
            return []
        credentials.record(db, "tavily", key, "ok")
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
    except Exception as exc:
        credentials.record(db, "tavily", key, credentials.classify(exc, getattr(exc, "code", 0)))
        return []


def fetch_enriched_stock_intel(
    db: Database,
    code: str,
    name: str,
    limit: int = 6,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """统一多源个股情报聚合：聚合缓存(5m) + 并发拉取东财/Tushare/博查/Tavily。"""
    c = normalize_code(code)
    nm = str(name or c).strip()
    agg_key = f"intel_agg:v2:{c}"
    if not force_refresh:
        cached = _cache_get(db, agg_key, ttl=300)
        if isinstance(cached, dict) and cached.get("code") == c:
            return cached

    def _safe(fn, default):
        try:
            res = fn()
            return default if res is None else res
        except Exception:
            return default

    with ThreadPoolExecutor(max_workers=6) as pool:
        f_news = pool.submit(_safe, lambda: fetch_stock_news(db, c, nm, limit=limit, force_refresh=force_refresh), {})
        f_ann = pool.submit(_safe, lambda: fetch_eastmoney_announcements(db, c, limit=5), [])
        f_basic = pool.submit(_safe, lambda: fetch_tushare_basic(db, c), None)
        f_float = pool.submit(_safe, lambda: fetch_tushare_float(db, c), None)
        f_fina = pool.submit(_safe, lambda: fetch_tushare_fina(db, c), None)
        f_mf = pool.submit(_safe, lambda: fetch_tushare_moneyflow(db, c), None)
        f_rep = pool.submit(_safe, lambda: fetch_eastmoney_reports(db, c, limit=4), [])
        f_lhb = pool.submit(_safe, lambda: fetch_eastmoney_longhubang(db, c, limit=5), [])
        f_bocha = pool.submit(_safe, lambda: search_bocha_news(db, f"{nm} {c} A股 最新消息 公告", count=4), [])
        f_tavily = pool.submit(_safe, lambda: search_tavily_news(db, f"{nm} {c} stock news", count=3), [])

        sn = f_news.result() or {}
        announcements = f_ann.result() or []
        fundamentals = f_basic.result()
        float_info = f_float.result()
        fina_info = f_fina.result()
        moneyflow_info = f_mf.result()
        reports = f_rep.result() or []
        longhubang = f_lhb.result() or []
        bocha_items = f_bocha.result() or []
        tavily_items = f_tavily.result() or []

    sources_used: list[str] = ["东方财富个股资讯"]
    base_news: list[dict[str, Any]] = sn.get("items") or []
    base_risk_alerts: list[str] = sn.get("risk_alerts") or []

    if announcements:
        sources_used.append("东财官方公告")
    if fundamentals:
        sources_used.append("Tushare 估值")
    if float_info and float_info.get("count", 0) > 0:
        sources_used.append("Tushare 限售解禁")
    if fina_info:
        sources_used.append("Tushare 财务")
    if moneyflow_info:
        sources_used.append("Tushare 资金流")
    if reports:
        sources_used.append("东财券商研报")
    if longhubang:
        sources_used.append("东财龙虎榜")

    extra_news: list[dict[str, Any]] = []
    if bocha_items:
        sources_used.append("博查搜索")
        extra_news.extend(bocha_items)
    if tavily_items:
        sources_used.append("Tavily")
        extra_news.extend(tavily_items)

    etf_flag = is_etf_code(c)
    hard_hits: list[str] = []
    soft_hits: list[str] = []
    if etf_flag:
        # ETF 不存在个股退市/立案/ST/财务造假，仅对真正提及本 ETF 的资讯检查基金专属风险词
        etf_texts = [
            f"{x.get('title') or ''} {x.get('summary') or ''}"
            for x in (*base_news, *extra_news)
            if _is_item_about_symbol(f"{x.get('title') or ''} {x.get('summary') or ''}", c, nm)
        ]
        etf_joined = " ".join(etf_texts)
        soft_hits = [kw for kw in ETF_RISK_TERMS if kw in etf_joined]
        effective_base_alerts: list[str] = []
    else:
        # A 股：官方公告（已按 stock_list={c} 精确筛选）全量扫描；泛新闻仅扫描明确提及本股代码/名称的条目
        relevant_texts = [str(x.get("title") or "") for x in announcements]
        for x in (*base_news, *extra_news):
            txt = f"{x.get('title') or ''} {x.get('summary') or ''}"
            if _is_item_about_symbol(txt, c, nm):
                relevant_texts.append(txt)
        all_text = " ".join(relevant_texts)
        hard_hits = [kw for kw in HARD_RISK_TERMS if kw in all_text]
        soft_hits = [kw for kw in SOFT_RISK_TERMS if kw in all_text and kw not in hard_hits]
        if "ST" in nm.upper() or "退" in nm:
            hard_hits.insert(0, "ST/退市风险股")
        if fundamentals and fundamentals.get("risk_flag"):
            soft_hits.append("亏损股(PE为负)")
        if float_info and float_info.get("risk_flag"):
            soft_hits.append(f"未来60天有限售解禁({float_info['count']}笔)")
        for lhb in (longhubang or [])[:2]:
            if float(lhb.get("net_amt_wan") or 0.0) <= -2000.0:
                soft_hits.append(f"近10日龙虎榜净卖出 {abs(float(lhb['net_amt_wan'])):.0f} 万元（防游资出货）")
                break
        effective_base_alerts = list(base_risk_alerts)

    result = {
        "code": c,
        "name": nm,
        "sources_used": sources_used,
        "fundamentals": fundamentals,
        "float_info": float_info,
        "fina_info": fina_info,
        "moneyflow_info": moneyflow_info,
        "announcements": announcements,
        "reports": reports,
        "longhubang": longhubang,
        "base_news": base_news,
        "extra_news": extra_news,
        "risk_alerts": list(dict.fromkeys([*effective_base_alerts, *soft_hits]))[:6],
        "hard_risk_hits": list(dict.fromkeys(hard_hits))[:6],
    }
    db.set_kline_cache(agg_key, result)
    return result


def parse_eastmoney_reports(resp: dict[str, Any], limit: int = 4) -> list[dict[str, Any]]:
    rows = resp.get("data") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        if not title:
            continue
        ic = str(r.get("infoCode") or "").strip()
        out.append(
            {
                "title": title,
                "org_name": str(r.get("orgSName") or r.get("orgName") or "券商").strip(),
                "rating": str(r.get("emRatingName") or r.get("sRatingName") or "").strip(),
                "publish_date": str(r.get("publishDate") or "")[:10],
                "eps_this": r.get("predictThisYearEps"),
                "eps_next": r.get("predictNextYearEps"),
                "url": f"https://data.eastmoney.com/report/zw_stock.jshtml?infocode={ic}" if ic else "",
            }
        )
        if len(out) >= limit:
            break
    return out


def fetch_eastmoney_reports(db: Database, code: str, limit: int = 4, *, strict=False) -> list[dict[str, Any]]:
    """东方财富免费券商研报摘要（借鉴 jcp/research_report_service.go）。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return []
    ck = f"em_reports:{c}"
    cached = _cache_get(db, ck, ttl=6 * 3600)
    if cached is not None:
        return cached
    begin = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
    end = datetime.now().strftime("%Y-%m-%d")
    url = (
        f"https://reportapi.eastmoney.com/report/list?industryCode=*&pageSize={max(1, min(10, limit))}"
        f"&industry=*&rating=&ratingChange=&beginTime={begin}&endTime={end}"
        f"&pageNo=1&fields=&qType=0&orgCode=&code={c}&rcode="
    )
    try:
        resp = _get_json(url, timeout=8)
        if not isinstance(resp,dict) or not isinstance(resp.get("data"),list):
            raise ValueError("研报来源响应异常")
        items = parse_eastmoney_reports(resp, limit=limit)
        db.set_kline_cache(ck, items)
        return items
    except Exception:
        if strict:
            raise
        return []


def parse_eastmoney_longhubang(resp: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
    rows = ((resp.get("result") or {}).get("data") or [])
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        tdate = str(r.get("TRADE_DATE") or "")[:10]
        if not tdate:
            continue
        net_raw = float(r.get("BILLBOARD_NET_AMT") or 0.0)
        buy_raw = float(r.get("BILLBOARD_BUY_AMT") or 0.0)
        sell_raw = float(r.get("BILLBOARD_SELL_AMT") or 0.0)
        out.append(
            {
                "trade_date": tdate,
                "explanation": str(r.get("EXPLANATION") or "").strip(),
                "net_amt_wan": round(net_raw / 10000.0, 1),
                "buy_amt_wan": round(buy_raw / 10000.0, 1),
                "sell_amt_wan": round(sell_raw / 10000.0, 1),
            }
        )
        if len(out) >= limit:
            break
    return out


def fetch_eastmoney_longhubang(
    db: Database,
    code: str,
    limit: int = 5,
    raise_on_error: bool = False,
) -> list[dict[str, Any]]:
    """东方财富免费龙虎榜历史记录（借鉴 jcp/longhubang_service.go）。"""
    c = normalize_code(code)
    if is_etf_code(c):
        return []
    ck = f"em_lhb:{c}"
    cached = _cache_get(db, ck, ttl=3 * 3600)
    if cached is not None:
        return cached
    flt = urllib.parse.quote(f'(SECURITY_CODE="{c}")')
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get"
        "?reportName=RPT_DAILYBILLBOARD_DETAILSNEW"
        "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLANATION,BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT"
        f"&pageNumber=1&pageSize={max(1, min(10, limit))}&sortTypes=-1&sortColumns=TRADE_DATE&filter={flt}"
    )
    try:
        resp = _get_json(url, timeout=8)
        if not isinstance(resp, dict) or resp.get("success") is False:
            raise RuntimeError(f"东财龙虎榜业务失败：{(resp or {}).get('message') if isinstance(resp, dict) else '非JSON对象'}")
        if resp.get("code") not in (None, 0, "0"):
            raise RuntimeError(f"东财龙虎榜异常码：{resp.get('code')}")
        if resp.get("result") is not None and not isinstance(resp.get("result"), dict):
            raise RuntimeError("东财龙虎榜 result 格式异常")
        items = parse_eastmoney_longhubang(resp, limit=limit)
        db.set_kline_cache(ck, items)
        return items
    except Exception:
        if raise_on_error:
            raise
        return []


def send_webhook_notification(db: Database, title: str, content_text: str) -> dict[str, Any]:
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
        # 空响应、布尔值或互相冲突的状态码不能证实接收端已确认。
        if not isinstance(resp, dict):
            credentials.record(db, "notify", webhook, "error")
            return {"ok": False, "error": "通知接收端回执格式异常"}
        codes = [resp[k] for k in ("errcode", "code", "StatusCode") if k in resp]
        if not codes or any(not (type(v) is int and v == 0 or v == "0") for v in codes):
            credentials.record(db, "notify", webhook, credentials.classify(resp))
            return {"ok": False, "error": "未收到明确的通知成功回执，请核对渠道状态"}
        credentials.record(db, "notify", webhook, "ok")
        return {"ok": True, "message": f"{NOTIFY_GUIDE.get(ntype, {}).get('name', ntype)}接口已确认接收"}
    except Exception as exc:
        credentials.record(db, "notify", webhook, credentials.classify(exc, getattr(exc, "code", 0)))
        # 原始异常可能带有含令牌的完整地址，不能写入投递记录。
        return {"ok": False, "error": "通知请求失败，请核对地址、网络与渠道状态"}



def test_datasource(db: Database, source_id: str) -> dict[str, Any]:
    sid = source_id.strip().lower()
    field = credentials.SOURCES.get(sid, ("", ""))[0]
    key = db.get_datasource_config().get(field)
    try:
        result = _test_datasource(db, source_id)
    except Exception as exc:
        state = credentials.classify(exc, getattr(exc, "code", 0))
        if key and sid != "notify":
            credentials.record(db, sid, key, state)
        return {"ok": False, "error": credentials.LABELS[state]}
    if key and sid != "notify":
        state = "ok" if result.get("ok") else credentials.classify(result.get("error"))
        credentials.record(db, sid, key, state)
        if state != "ok":
            return {"ok": False, "error": credentials.LABELS[state]}
    return result


def _test_datasource(db: Database, source_id: str) -> dict[str, Any]:
    """测试单个增强数据源连通性；Tushare 使用 daily_basic + 6 项权限矩阵探测（避开 trade_cal 1次/小时限流）。"""
    sid = str(source_id or "").strip().lower()
    cfg = db.get_datasource_config()

    if sid == "tushare":
        token = str(cfg.get("tushare_token") or "").strip()
        if not token:
            return {"ok": False, "error": "请先粘贴并保存 Tushare Pro Token。"}
        end_d = datetime.now().strftime("%Y%m%d")
        start_d = (datetime.now() - timedelta(days=14)).strftime("%Y%m%d")
        fut_d = (datetime.now() + timedelta(days=60)).strftime("%Y%m%d")
        probes = [
            ("daily_basic", "估值(PE/PB/股息率)", {"ts_code": "600519.SH", "start_date": start_d, "end_date": end_d}, "ts_code,trade_date,pe_ttm"),
            ("daily", "A股备用日K", {"ts_code": "600519.SH", "start_date": start_d, "end_date": end_d}, "ts_code,trade_date,close"),
            ("share_float", "限售解禁排雷", {"ts_code": "600519.SH", "start_date": start_d, "end_date": fut_d}, "ts_code,float_date"),
            ("fina_indicator", "财务ROE/净利增速", {"ts_code": "600519.SH", "limit": 1}, "ts_code,end_date,roe"),
            ("moneyflow", "主力资金流", {"ts_code": "600519.SH", "start_date": start_d, "end_date": end_d}, "ts_code,trade_date,net_mf_amount"),
            ("fund_daily", "ETF备用日K", {"ts_code": "510300.SH", "start_date": start_d, "end_date": end_d}, "ts_code,trade_date,close"),
        ]
        caps: list[dict[str, Any]] = []
        ok_names: list[str] = []
        lock_names: list[str] = []
        primary_ok = False
        first_err = ""
        for api_name, label, params, fields in probes:
            try:
                r = _tushare_call(token, api_name, params, fields, timeout=8)
                code_i = _tushare_code(r)
                if code_i == 0:
                    caps.append({"api": api_name, "label": label, "ok": True, "status": "✅ 已解锁"})
                    ok_names.append(label)
                    if api_name in ("daily_basic", "daily"):
                        primary_ok = True
                elif code_i == 40203:
                    caps.append({"api": api_name, "label": label, "ok": False, "status": "🔒 需更高积分"})
                    lock_names.append(label)
                else:
                    msg = str(r.get("msg") or code_i)
                    caps.append({"api": api_name, "label": label, "ok": False, "status": credentials.LABELS[credentials.classify(msg, code_i)]})
                    if not first_err:
                        first_err = msg
            except Exception as exc:
                caps.append({"api": api_name, "label": label, "ok": False, "status": f"⚠ 连接失败"})
                if not first_err:
                    first_err = str(exc)

        if primary_ok:
            summary = f"✅ Tushare Pro 连通成功！已解锁 {len(ok_names)}/{len(probes)} 项：{'、'.join(ok_names)}"
            if lock_names:
                summary += f"（待提积分：{'、'.join(lock_names)}）"
            return {"ok": True, "message": summary, "capabilities": caps}
        return {"ok": False, "error": f"Tushare 未能连通：{first_err or '请检查 Token 或积分权限'}", "capabilities": caps}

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

    if sid == "eastmoney_qgqp_bid":
        # 用「股价小于10元」作为 7x24 全时段探针（避开开盘前成交额=0导致空结果）
        res = search_eastmoney_smart_tag(db, "股价小于10元", page_size=5, force_refresh=True)
        if res.get("ok"):
            has_bid = bool(str(cfg.get("eastmoney_qgqp_bid") or "").strip())
            mode_txt = "已携带 QgqpBId" if has_bid else "免登录直连成功（未填 QgqpBId 也可用）"
            return {"ok": True, "message": f"✅ 东财妙想/智能选股连通成功（{mode_txt}，全市场匹配 {res.get('total', len(res.get('items', [])))} 只）。"}
        return {"ok": False, "error": res.get("message") or "东财智能选股连接失败"}

    if sid == "iwencai_cookie":
        cookie = str(cfg.get("iwencai_cookie") or "").strip()
        if not cookie:
            return {"ok": False, "error": "请先粘贴并保存同花顺问财 Cookie（或直接使用免登录的东财妙想问句选股）。"}
        res = search_iwencai_screener(db, "股价小于10元", page_size=3)
        if res.get("ok"):
            return {"ok": True, "message": f"✅ 同花顺问财连接成功（返回 {len(res.get('items') or [])} 条测试结果）。"}
        return {"ok": False, "error": res.get("message") or "同花顺问财连接失败"}

    if sid in ("x_auth_token", "x_ct0", "x_bearer_token", "x_rss_base_url"):
        from .kol_verifier import test_x_connection
        return test_x_connection(db)

    if sid == "weibo_cookie":
        from .kol_verifier import test_weibo_connection
        return test_weibo_connection(db)

    if sid == "xueqiu_cookie":
        ck = str(cfg.get("xueqiu_cookie") or "").strip()
        if not ck:
            return {"ok": False, "error": "请先粘贴并保存雪球 Cookie（当前也可直接复制雪球帖子到「🕵️ 大V鉴谎」粘贴模式分析）。"}
        return {"ok": True, "message": "✅ 雪球 Cookie 已安全保存本机（待后续社区直连扩展启用）。"}

    if sid == "notify":
        return send_webhook_notification(db, "连接测试", "🎉 恭喜！你的稳赚小助手通知推送已连通，后续可接收持仓体检与告警提醒。")

    return {"ok": False, "error": f"未知数据源：{sid}"}


def _safe_float(val: Any) -> float | None:
    if val is None or val == "" or val == "-" or val == "--":
        return None
    try:
        return float(str(val).replace("%", "").replace(",", "").strip())
    except Exception:
        return None


def _pick_field(row: dict[str, Any], prefixes: tuple[str, ...]) -> Any:
    for p in prefixes:
        if p in row:
            return row[p]
    for k, v in row.items():
        ku = str(k).upper()
        for p in prefixes:
            if ku.startswith(p.upper()):
                return v
    return None


def _parse_eastmoney_smart_tag_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """健壮解析东方财富 smart-tag 返回的 dataList（兼容带 <140> 等动态后缀的字段名）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_code = _pick_field(row, ("SECURITY_CODE", "CODE"))
        code = normalize_code(str(raw_code or ""))
        if len(code) != 6 or not code.isdigit() or code in seen:
            continue
        seen.add(code)
        name = str(_pick_field(row, ("SECURITY_SHORT_NAME", "NAME")) or code).strip()
        price = _safe_float(_pick_field(row, ("NEWEST_PRICE", "CLOSE_PRICE"))) or 0.0
        chg = _safe_float(_pick_field(row, ("CHG", "PCT_CHG"))) or 0.0
        pe = _safe_float(_pick_field(row, ("PE_DYNAMIC", "PE_TTM", "PE")))
        pb = _safe_float(_pick_field(row, ("PB",)))
        turnover = _safe_float(_pick_field(row, ("TURNOVER_RATE",)))
        amount = _safe_float(_pick_field(row, ("TRADING_VOLUMES", "AMOUNT")))
        etf = is_etf_code(code)
        lot_cost = calc_min_lot_cost(price, etf) if price > 0 else 0.0
        out.append(
            {
                "code": code,
                "name": name,
                "is_etf": etf,
                "price": round(price, 3 if etf else 2),
                "pct": round(chg, 2),
                "pe": round(pe, 2) if pe is not None else None,
                "pb": round(pb, 2) if pb is not None else None,
                "turnover_rate": round(turnover, 2) if turnover is not None else None,
                "amount": amount,
                "min_lot_cost": lot_cost,
                "source": "东财妙想智能选股",
            }
        )
        if any(k.startswith("PETTM{") for k in row):
            from .pool_rules import fundamentals
            out[-1]["value_info"] = fundamentals(row)
    return out


def search_eastmoney_smart_tag(db: Database, keyword: str, page_size: int = 15, force_refresh: bool = False) -> dict[str, Any]:
    """东方财富妙想 / 智能选股（np-tjxg-g）全市场自然语言问句筛选。无需登录也可直连。"""
    kw = str(keyword or "").strip()
    if not kw:
        return {"ok": False, "source": "eastmoney", "message": "请输入选股问句", "items": [], "total": 0}
    ps = max(1, min(30, int(page_size or 15)))
    cache_key = f"em_nl:{kw}:{ps}"
    if not force_refresh:
        cached = _cache_get(db, cache_key, ttl=120)
        if cached is not None:
            return cached

    cfg = db.get_datasource_config()
    qgqp_bid = str(cfg.get("eastmoney_qgqp_bid") or "").strip()
    ts_ms = str(int(time.time() * 1000))
    payload = {
        "keyWord": kw,
        "pageSize": ps,
        "pageNo": 1,
        "fingerprint": qgqp_bid or "stockpilot0000000000000000000001",
        "gids": [],
        "matchWord": "",
        "timestamp": ts_ms,
        "shareToGuba": False,
        "requestId": f"sp{ts_ms}",
        "needCorrect": True,
        "removedConditionIdList": [],
        "xcId": "",
        "ownSelectAll": False,
        "dxInfo": [],
        "extraCondition": "",
    }
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Origin": "https://xuangu.eastmoney.com",
        "Referer": "https://xuangu.eastmoney.com/",
    }
    if qgqp_bid:
        headers["Cookie"] = f"qgqp_b_id={qgqp_bid}"

    try:
        resp = _post_json(
            "https://np-tjxg-g.eastmoney.com/api/smart-tag/stock/v3/pw/search-code",
            payload,
            headers=headers,
            timeout=12,
        )
        code = str(resp.get("code") or "")
        if code not in ("100", "0"):
            return {
                "ok": False,
                "source": "eastmoney",
                "message": str(resp.get("msg") or f"东财返回状态 {code}"),
                "items": [],
                "total": 0,
            }
        result_node = ((resp.get("data") or {}).get("result") or {})
        raw_list = result_node.get("dataList") or []
        total = int(result_node.get("total") or len(raw_list))
        parsed = _parse_eastmoney_smart_tag_rows(raw_list)
        out = {
            "ok": True,
            "source": "eastmoney",
            "source_label": "东方财富妙想/智能选股（携带 QgqpBId）" if qgqp_bid else "东方财富妙想/智能选股（免登录直连）",
            "keyword": kw,
            "total": total,
            "items": parsed,
            "fetched_at": datetime.now().strftime("%H:%M:%S"),
        }
        credentials.record(db, "eastmoney_qgqp_bid", qgqp_bid, "ok")
        db.set_kline_cache(cache_key, out)
        return out
    except urllib.error.HTTPError as exc:
        credentials.record(db, "eastmoney_qgqp_bid", qgqp_bid, credentials.classify(exc, exc.code))
        return {"ok": False, "source": "eastmoney", "message": f"东财智能选股接口异常（HTTP {exc.code}），可尝试在配置中心填入浏览器 QgqpBId。", "items": [], "total": 0}
    except Exception as exc:
        credentials.record(db, "eastmoney_qgqp_bid", qgqp_bid, credentials.classify(exc))
        return {"ok": False, "source": "eastmoney", "message": "连接东财智能选股失败", "items": [], "total": 0}


def search_iwencai_screener(db: Database, keyword: str, page_size: int = 15) -> dict[str, Any]:
    """同花顺问财全市场问句选股（需用户自备 Cookie）。"""
    kw = str(keyword or "").strip()
    if not kw:
        return {"ok": False, "source": "iwencai", "message": "请输入选股问句", "items": [], "total": 0}
    cfg = db.get_datasource_config()
    cookie = str(cfg.get("iwencai_cookie") or "").strip()
    if not cookie:
        return {
            "ok": False,
            "source": "iwencai",
            "need_cookie": True,
            "message": "未配置同花顺问财 Cookie（可在「⚙ 配置中心 → ③ 增强数据源」填入，或直接切换为免登录的「东财妙想」引擎）",
            "items": [],
            "total": 0,
        }
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Origin": "https://www.iwencai.com",
        "Referer": "https://www.iwencai.com/unifiedwap/result",
        "Cookie": cookie,
    }
    payload = {
        "question": kw,
        "perpage": max(1, min(30, int(page_size or 15))),
        "page": 1,
        "secondary_intent": "stock",
        "log_info": '{"input_type":"typewrite"}',
        "source": "Ths_iwencai_Xuangu",
        "version": "2.0",
        "query_area": "",
        "block_list": "",
        "add_info": '{"urp":{"scene":1,"company":1,"business":1},"contentType":"json","searchInfo":true}',
    }
    try:
        resp = _post_json(
            "https://www.iwencai.com/customized/chart/get-robot-data",
            payload,
            headers=headers,
            timeout=12,
        )
        answer_list = ((resp.get("data") or {}).get("answer") or [])
        datas: list[dict[str, Any]] = []
        total = 0
        for blk in answer_list:
            txt = (blk.get("txt") or [{}])[0] if isinstance(blk.get("txt"), list) else {}
            content = txt.get("content") or {}
            comps = content.get("components") or []
            for comp in comps:
                cdata = comp.get("data") or {}
                if isinstance(cdata.get("datas"), list) and cdata["datas"]:
                    datas = cdata["datas"]
                    total = int((cdata.get("meta") or {}).get("extra", {}).get("row_count") or len(datas))
                    break
            if datas:
                break
        if not datas:
            return {"ok": False, "source": "iwencai", "message": "问财未返回表格数据（可能 Cookie 已过期或问句需调整），可先用免登录的东财妙想。", "items": [], "total": 0}
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in datas:
            if not isinstance(row, dict):
                continue
            raw_code = row.get("code") or row.get("股票代码") or ""
            code = normalize_code(str(raw_code))
            if len(code) != 6 or not code.isdigit() or code in seen:
                continue
            seen.add(code)
            name = str(row.get("股票简称") or row.get("name") or code).strip()
            price = _safe_float(_pick_field(row, ("最新价", "收盘价"))) or 0.0
            pct = _safe_float(_pick_field(row, ("最新涨跌幅", "涨跌幅"))) or 0.0
            pe = _safe_float(_pick_field(row, ("市盈率", "pe")))
            etf = is_etf_code(code)
            items.append(
                {
                    "code": code,
                    "name": name,
                    "is_etf": etf,
                    "price": round(price, 3 if etf else 2),
                    "pct": round(pct, 2),
                    "pe": round(pe, 2) if pe is not None else None,
                    "pb": None,
                    "turnover_rate": None,
                    "amount": None,
                    "min_lot_cost": calc_min_lot_cost(price, etf) if price > 0 else 0.0,
                    "source": "同花顺问财",
                }
            )
        return {
            "ok": True,
            "source": "iwencai",
            "source_label": "同花顺问财全市场选股",
            "keyword": kw,
            "total": total or len(items),
            "items": items,
            "fetched_at": datetime.now().strftime("%H:%M:%S"),
        }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "source": "iwencai", "message": f"问财请求被拒绝或 Cookie 失效（HTTP {exc.code}），请重新复制 Cookie 或改用东财妙想。", "items": [], "total": 0}
    except Exception as exc:
        return {"ok": False, "source": "iwencai", "message": f"连接同花顺问财失败：{exc}", "items": [], "total": 0}
