# -*- coding: utf-8 -*-
from __future__ import annotations

"""A 股（含场内 ETF）公开行情采集与搜索模块：东财为主源、腾讯为备源，带 SQLite 缓存。"""

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .config import (
    CACHE_TTL_BY_PERIOD,
    PERIOD_TO_KLT,
    is_etf_code,
    normalize_code,
    secid_of,
    tx_symbol_of,
)
from .db import Database

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}


def _http_get_json(url: str, timeout: int = 8) -> dict[str, Any]:
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.35)
    raise last_exc or RuntimeError("HTTP JSON request failed")


def _fetch_eastmoney_klines(code: str, period: str, limit: int) -> dict[str, Any]:
    klt = PERIOD_TO_KLT.get(period, 101)
    secid = secid_of(code)
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid}"
        "&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        f"&klt={klt}&fqt=1&end=20500101&lmt={int(limit)}"
    )
    payload = _http_get_json(url, timeout=8)
    data = payload.get("data")
    if not data or not data.get("klines"):
        raise RuntimeError(f"东财未返回 {code} ({period}) 的 K 线数据")

    bars: list[dict[str, Any]] = []
    for row in data["klines"]:
        parts = row.split(",")
        if len(parts) < 9:
            continue
        bars.append(
            {
                "time": parts[0],
                "open": float(parts[1]),
                "close": float(parts[2]),
                "high": float(parts[3]),
                "low": float(parts[4]),
                "volume": float(parts[5]),
                "amount": float(parts[6]),
                "pct": float(parts[8]),
            }
        )
    if not bars:
        raise RuntimeError(f"东财返回的 {code} ({period}) K 线解析为空")

    etf_flag = is_etf_code(code)
    dec = int(data.get("decimal") or (3 if etf_flag else 2))
    return {
        "code": code,
        "name": str(data.get("name") or code),
        "is_etf": etf_flag,
        "decimal": dec,
        "period": period,
        "bars": bars,
        "source": "eastmoney",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _fetch_tencent_daily_klines(code: str, limit: int) -> dict[str, Any]:
    sym = tx_symbol_of(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{int(limit)},qfq"
    payload = _http_get_json(url, timeout=8)
    item = (payload.get("data") or {}).get(sym) or {}
    rows = item.get("qfqday") or item.get("day") or []
    if not rows:
        raise RuntimeError(f"腾讯未返回 {code} 日线数据")

    bars: list[dict[str, Any]] = []
    prev_close: float | None = None
    for row in rows:
        if len(row) < 6:
            continue
        o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
        pct = 0.0 if not prev_close else round((c - prev_close) / prev_close * 100, 2)
        prev_close = c
        bars.append(
            {
                "time": str(row[0]),
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": v,
                "amount": 0.0,
                "pct": pct,
            }
        )
    if not bars:
        raise RuntimeError(f"腾讯返回的 {code} 日线解析为空")

    etf_flag = is_etf_code(code)
    return {
        "code": code,
        "name": code,
        "is_etf": etf_flag,
        "decimal": 3 if etf_flag else 2,
        "period": "1d",
        "bars": bars,
        "source": "tencent",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def is_stale_quote(quote_or_source: Any) -> bool:
    """统一判断行情或分析结果是否属于过期/旧缓存数据。"""
    if isinstance(quote_or_source, dict):
        if bool(quote_or_source.get("is_stale")):
            return True
        if str(quote_or_source.get("quote_quality") or "").lower() in ("stale", "expired", "invalid"):
            return True
        src = str(quote_or_source.get("source") or "")
    else:
        src = str(quote_or_source or "")
    low = src.lower()
    return ("旧缓存" in src) or ("stale" in low) or ("expired" in low)


def fetch_klines(
    db: Database,
    code: str,
    period: str = "1d",
    limit: int = 240,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """获取 A 股/ETF K 线，自动走缓存、主源失败降级备源、全失败时兜底过期缓存。"""
    norm_code = normalize_code(code)
    if period not in PERIOD_TO_KLT:
        period = "1d"
    cache_key = f"{norm_code}:{period}:{limit}"
    ttl = CACHE_TTL_BY_PERIOD.get(period, 300)

    cached = db.get_kline_cache(cache_key)
    if cached and not force_refresh:
        payload, updated_at = cached
        if time.time() - updated_at < ttl:
            fresh = dict(payload)
            fresh["is_stale"] = False
            fresh["quote_quality"] = "fresh"
            return fresh

    errors: list[str] = []
    try:
        data = _fetch_eastmoney_klines(norm_code, period, limit)
        data["is_stale"] = False
        data["quote_quality"] = "fresh"
        # 顺便保留已有自选名称或更新最新名称
        db.set_kline_cache(cache_key, data)
        return data
    except Exception as exc:
        errors.append(f"eastmoney: {exc}")

    if period == "1d":
        try:
            data = _fetch_tencent_daily_klines(norm_code, limit)
            data["is_stale"] = False
            data["quote_quality"] = "fresh"
            wl_item = db.get_watchlist_item(norm_code)
            if wl_item and wl_item.get("name"):
                data["name"] = wl_item["name"]
            db.set_kline_cache(cache_key, data)
            return data
        except Exception as exc:
            errors.append(f"tencent: {exc}")

        # 第 3 级商业备用源：若已配置 Tushare Token 且为 A 股，自动回退拉取日 K
        try:
            from .datasources import fetch_tushare_daily_klines
            ts_data = fetch_tushare_daily_klines(db, norm_code, limit=limit)
            if ts_data and ts_data.get("bars"):
                ts_data["is_stale"] = False
                ts_data["quote_quality"] = "fresh"
                wl_item = db.get_watchlist_item(norm_code)
                if wl_item and wl_item.get("name"):
                    ts_data["name"] = wl_item["name"]
                db.set_kline_cache(cache_key, ts_data)
                return ts_data
        except Exception as exc:
            errors.append(f"tushare: {exc}")

    if cached:
        stale_payload, _ = cached
        stale_payload = dict(stale_payload)
        base_src = str(stale_payload.get("source", "cache"))
        stale_payload["source"] = base_src if "旧缓存" in base_src else f"{base_src}(旧缓存)"
        stale_payload["is_stale"] = True
        stale_payload["quote_quality"] = "stale"
        return stale_payload

    raise RuntimeError(f"无法获取 {norm_code} ({period}) 行情：" + " | ".join(errors))


def search_symbols(query: str, count: int = 10) -> list[dict[str, Any]]:
    """搜索 A 股和场内 ETF（仅返回 6 位代码）。"""
    q = str(query or "").strip()
    if not q:
        return []
    encoded = urllib.parse.quote(q)
    url = (
        "https://searchapi.eastmoney.com/api/suggest/get"
        f"?input={encoded}&type=14&token=D43BF722C8E33BDC906FB84D85E326E8&count={int(count)}"
    )
    payload = _http_get_json(url, timeout=8)
    rows = ((payload.get("QuotationCodeTable") or {}).get("Data")) or []

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        code = str(row.get("Code") or "").strip()
        name = str(row.get("Name") or "").strip()
        classify = str(row.get("Classify") or "")
        market_type = str(row.get("MarketType") or "")
        sec_type_name = str(row.get("SecurityTypeName") or "")

        if len(code) != 6 or not code.isdigit() or code in seen:
            continue
        if market_type not in ("1", "2") and classify not in ("AStock", "Fund"):
            continue
        # 过滤非 A 股/非场内基金
        if classify not in ("AStock", "Fund"):
            continue
        if classify == "Fund" and not is_etf_code(code):
            continue
        # 排除债券/指数/B股等非股票 ETF 代码
        if classify == "AStock" and not code.startswith(("00", "30", "60", "68")):
            continue

        etf_flag = classify == "Fund" or is_etf_code(code)
        market_label = "沪市" if market_type == "1" or code.startswith(("5", "6")) else "深市"
        type_label = "ETF/场内基金" if etf_flag else (sec_type_name or "A股")
        seen.add(code)
        results.append(
            {
                "code": code,
                "name": name,
                "is_etf": etf_flag,
                "market_label": f"{market_label} · {type_label}",
            }
        )
    return results


def fetch_batch_quotes(secids: list[str], timeout: int = 8) -> dict[str, dict[str, Any]]:
    """批量拉取东财实时快照（现价、涨跌幅、成交额、涨跌家数等）。"""
    clean = [s for s in secids if s]
    if not clean:
        return {}
    joined = ",".join(clean)
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get"
        f"?fltt=2&secids={urllib.parse.quote(joined)}"
        "&fields=f2,f3,f4,f6,f8,f12,f14,f104,f105,f106"
    )
    payload = _http_get_json(url, timeout=timeout)
    rows = ((payload.get("data") or {}).get("diff")) or []
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("f12") or "").strip()
        if not code:
            continue
        out[code] = {
            "code": code,
            "name": str(row.get("f14") or code),
            "price": float(row["f2"]) if row.get("f2") not in (None, "-") else None,
            "pct": float(row["f3"]) if row.get("f3") not in (None, "-") else 0.0,
            "chg": float(row["f4"]) if row.get("f4") not in (None, "-") else 0.0,
            "amount": float(row["f6"]) if row.get("f6") not in (None, "-") else 0.0,
            "turnover": float(row["f8"]) if row.get("f8") not in (None, "-") else 0.0,
            "up_count": int(row["f104"]) if row.get("f104") not in (None, "-") else 0,
            "down_count": int(row["f105"]) if row.get("f105") not in (None, "-") else 0,
            "flat_count": int(row["f106"]) if row.get("f106") not in (None, "-") else 0,
        }
    return out


def fetch_intraday(
    db: Database,
    code: str,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """获取 A 股 / 场内 ETF 分钟级分时走势（价格、黄线均价、昨收、量额），TTL 30 秒。"""
    norm_code = normalize_code(code)
    cache_key = f"intraday:{norm_code}"
    ttl = 30

    cached = db.get_kline_cache(cache_key)
    if cached and not force_refresh:
        payload, updated_at = cached
        if time.time() - updated_at < ttl:
            return payload

    secid = secid_of(norm_code)
    last_err: Exception | None = None
    data: dict[str, Any] | None = None
    for ndays in (1, 2):
        url = (
            "https://push2.eastmoney.com/api/qt/stock/trends2/get"
            f"?secid={secid}"
            "&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
            "&fields2=f51,f52,f53,f54,f55,f56,f57,f58"
            f"&ndays={ndays}"
        )
        try:
            payload = _http_get_json(url, timeout=8)
            d = payload.get("data")
            if d and d.get("trends"):
                data = d
                break
        except Exception as exc:
            last_err = exc

    if not data:
        if cached:
            stale, _ = cached
            stale = dict(stale)
            stale["source"] = "eastmoney(旧缓存)"
            return stale
        raise RuntimeError(f"无法获取 {norm_code} 分时数据：{last_err or '暂无分时数据'}")

    pre_close = float(data.get("preClose") or 0.0)
    etf_flag = is_etf_code(norm_code)
    dec = int(data.get("decimal") or (3 if etf_flag else 2))

    raw_trends = data.get("trends") or []
    # 如果返回的是 ndays=2，只取最后一个交易日
    last_day = str(raw_trends[-1]).split(",")[0][:10] if raw_trends else ""
    points: list[dict[str, Any]] = []
    for row in raw_trends:
        parts = str(row).split(",")
        if len(parts) < 8:
            continue
        ts = parts[0]
        if last_day and not ts.startswith(last_day):
            continue
        hm = ts[11:16] if len(ts) >= 16 else ""
        if hm and hm < "09:30":
            continue
        price = float(parts[2])
        vol = float(parts[5])
        amt = float(parts[6])
        avg_p = float(parts[7])
        pct = round((price - pre_close) / pre_close * 100.0, 2) if pre_close > 0 else 0.0
        points.append(
            {
                "time": ts,
                "hm": hm,
                "price": price,
                "avg_price": round(avg_p, 4),
                "volume": vol,
                "amount": amt,
                "pct": pct,
            }
        )

    # 若昨收未给，回退第一个点
    if pre_close <= 0 and points:
        pre_close = float(points[0]["price"])

    result = {
        "code": norm_code,
        "name": str(data.get("name") or norm_code),
        "is_etf": etf_flag,
        "decimal": dec,
        "trade_date": last_day,
        "pre_close": round(pre_close, 4),
        "points": points,
        "source": "eastmoney",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    db.set_kline_cache(cache_key, result)
    return result
