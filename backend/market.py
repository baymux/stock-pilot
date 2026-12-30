# -*- coding: utf-8 -*-
from __future__ import annotations

"""A 股（含场内 ETF）公开行情采集与搜索模块：东财为主源、腾讯为备源，带 SQLite 缓存。"""

import http.client
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .calendar_cn import is_trading_day as is_cn_trading_day, market_open, now_cn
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

_EM_KLINE_COOLDOWN: dict[str, float] = {}
_EM_KLINE_COOLDOWN_LOCK = threading.Lock()
EM_KLINE_COOLDOWN_SEC = 120.0


def reset_kline_source_cooldown(db_path: str | None = None) -> None:
    """重置东财 K 线断连冷却状态（便于测试或手动恢复）。"""
    with _EM_KLINE_COOLDOWN_LOCK:
        if db_path is None:
            _EM_KLINE_COOLDOWN.clear()
        else:
            _EM_KLINE_COOLDOWN.pop(str(db_path), None)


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
        "adjust": "qfq",
        "volume_unit": "hand",
        "last_bar_date": bars[-1]["time"][:10],
        "bars": bars,
        "source": "eastmoney",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _fetch_tencent_minutes(code: str, period: str, limit: int) -> dict[str, Any]:
    """分钟线用交易所当地时间。未完成 K 线的结束时刻不能作为实时报价。"""
    key = "m"+period[:-1]
    symbol = tx_symbol_of(code)
    url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol},{key},,{int(limit)}"
    item = _http_get_json(url)["data"][symbol]
    quote = (item.get("qt") or {}).get(symbol) or []
    if quote and (len(quote) < 3 or quote[2] != code):
        raise ValueError("分钟线证券不匹配")
    bars = []
    now = now_cn()
    for row in item[key]:
        stamp = datetime.strptime(row[0], "%Y%m%d%H%M")
        if stamp.date() > now.date() or (bars and stamp.strftime("%Y-%m-%d %H:%M") <= bars[-1]["time"]):
            raise ValueError("分钟线日期或顺序异常")
        op, close, high, low, volume = map(float, row[1:6])
        if (not all(math.isfinite(v) for v in (op, close, high, low, volume))
                or not (0 < low <= min(op, close) <= max(op, close) <= high) or volume < 0):
            raise ValueError("分钟线价格或成交量异常")
        prev = bars[-1]["close"] if bars else op
        bars.append(dict(time=stamp.strftime("%Y-%m-%d %H:%M"), open=op, close=close,
                         high=high, low=low, volume=volume, amount=0,
                         pct=round((close / prev - 1) * 100, 4)))
    if len(bars) < min(20, limit):
        raise ValueError("分钟线不足，无法计算指标")
    etf = is_etf_code(code)
    return dict(code=code, name=quote[1] if quote else code, is_etf=etf,
                decimal=3 if etf else 2, period=period, adjust="none", volume_unit="hand",
                bars=bars[-limit:], last_bar_date=bars[-1]["time"][:10],
                market_time=bars[-1]["time"] + ":00" if bars[-1]["time"] <= now.strftime("%Y-%m-%d %H:%M") else "",
                source="tencent_minute", fetched_at=now.strftime("%Y-%m-%d %H:%M:%S"))


def _fetch_tencent_daily_klines(code: str, limit: int, period: str = "1d") -> dict[str, Any]:
    """腾讯新版前复权日线接口（参考 simonlin1212/a-stock-data，Apache-2.0，纯标准库实现）。

    说明：旧路径 /fqkline/get 已返回 HTTP 501，迁移至 /newfqkline/get；
    若无 qfqday，仅接受报价与最新两日收盘核对一致的未复权序列，明确标记口径。
    """
    sym = tx_symbol_of(code)
    req_limit = max(10, int(limit))
    cycle = {"1d":"day","1w":"week","1mo":"month"}[period]
    url = f"https://ifzq.gtimg.cn/appstock/app/newfqkline/get?param={sym},{cycle},,,{req_limit},qfq"
    payload = _http_get_json(url, timeout=8)
    item = (payload.get("data") or {}).get(sym) or {}
    rows = item.get("qfq"+cycle)
    verified_raw = False
    if period == "1d" and not rows and item.get("day"):
        # 部分品种在当前窗口仅提供未复权序列。与同响应的逐笔报价核对后仍标未复权。
        raw = item["day"]
        qt = (item.get("qt") or {}).get(sym) or []
        if (len(raw) >= 60 and len(qt) > 30 and qt[2] == code
                and raw[-1][0].replace("-", "") == str(qt[30])[:8]
                and float(raw[-1][2]) == float(qt[3]) > 0
                and float(raw[-2][2]) == float(qt[4]) > 0
                and all(a[0] < b[0] and 0.77 < float(b[2])/float(a[2]) < 1.23
                        for a, b in zip(raw, raw[1:]))):
            rows, verified_raw = raw, True
    if not rows:
        raise RuntimeError(f"腾讯新版接口未返回 {code} 前复权日线（qfqday 为空）")

    if period in ("1w","1mo"):
        # 多年分红后早期前复权价格可能为负。仅取连续有效尾段，不填零或跨缺口拼接。
        start=max((i+1 for i,r in enumerate(rows) if float(r[4])<=0), default=0)
        if start:
            rows=rows[start:]
            if len(rows)<20:
                raise ValueError("连续有效复权行情不足")
    # 按日期去重、升序排列并严格截取最后 limit 根（腾讯常多返回 1 根）
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        if len(row) < 6:
            continue
        dt_str = str(row[0])[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_str):
            continue
        o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
        if (not all(math.isfinite(x) for x in (o,c,h,l,v)) or v < 0
                or not 0 < l <= min(o,c) <= max(o,c) <= h):
            raise ValueError("日线价格或成交量异常")
        # 腾讯 K 线成交量口径：科创板（688/689）单位为「股」，其余板块与 ETF 为「手（100股）」，统一折算为手
        if code.startswith(("688", "689")):
            v = round(v / 100.0, 2)
        amt: float | None = None
        if len(row) > 8 and row[8] not in (None, "", {}):
            try:
                amt = round(float(row[8]) * 10000.0, 2)  # 腾讯日线成交额单位：万元 -> 元
            except Exception:
                amt = None
        by_date[dt_str] = {
            "time": dt_str,
            "open": o,
            "close": c,
            "high": h,
            "low": l,
            "volume": v,
            "amount": 0.0 if amt is None else amt,
            "amount_missing": amt is None,
            "pct": 0.0,
        }

    ordered = [by_date[k] for k in sorted(by_date.keys())][-req_limit:]
    if not ordered:
        raise RuntimeError(f"腾讯新版返回的 {code} 日线解析为空")
    if period != "1d":
        dates=[datetime.strptime(b["time"], "%Y-%m-%d").date() for b in ordered]
        buckets={d.isocalendar()[:2] if period=="1w" else (d.year,d.month) for d in dates}
        if dates[-1]>now_cn().date() or len(buckets)!=len(dates) or len(ordered)!=min(len(rows),req_limit):
            raise ValueError("周月线周期或日期校验失败")
    prev_close: float | None = None
    for b in ordered:
        b["pct"] = 0.0 if not prev_close else round((b["close"] - prev_close) / prev_close * 100.0, 2)
        prev_close = b["close"]

    name = code
    market_time = ""
    qt_row = (item.get("qt") or {}).get(sym)
    if isinstance(qt_row, list):
        if len(qt_row) > 2 and qt_row[2] and qt_row[2] != code:
            raise ValueError("日线证券与报价不符")
        if len(qt_row) > 1 and str(qt_row[1]).strip():
            name = str(qt_row[1]).strip()
        # G08：提取腾讯 qt[30] 真实市场时间戳（YYYYMMDDHHMMSS -> YYYY-MM-DD HH:MM:SS）
        if len(qt_row) > 30:
            raw_qt_t = str(qt_row[30] or "").strip()
            m_qt14 = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", raw_qt_t)
            if m_qt14:
                market_time = f"{m_qt14.group(1)}-{m_qt14.group(2)}-{m_qt14.group(3)} {m_qt14.group(4)}:{m_qt14.group(5)}:{m_qt14.group(6)}"
            else:
                m_qt_iso = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)", raw_qt_t)
                if m_qt_iso:
                    t_part = m_qt_iso.group(2)
                    if len(t_part) == 5:
                        t_part += ":00"
                    market_time = f"{m_qt_iso.group(1)} {t_part}"

    etf_flag = is_etf_code(code)
    depth={}
    if isinstance(qt_row,list) and len(qt_row)>20:
        for side,idx in (("bid",9),("ask",19)):
            price,lots=map(str,qt_row[idx:idx+2])
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",price) and lots.isdigit():
                depth[side]=float(price)
                depth[side+"_shares"]=int(lots)*100
    return {
        "code": code,
        "name": name,
        "depth": depth,
        "is_etf": etf_flag,
        "decimal": 3 if etf_flag else 2,
        "period": period,
        "adjust": "none" if verified_raw else "qfq",
        "volume_unit": "hand",
        "last_bar_date": ordered[-1]["time"],
        "market_time": market_time,
        "suspended": bool(qt_row and len(qt_row) > 40 and qt_row[40] == "S"),
        "bars": ordered,
        "source": "tencent_raw" if verified_raw else "tencent",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _fetch_ths_daily_klines(code: str, limit: int) -> dict[str, Any]:
    """同花顺公开日线备用源（纯标准库，JSONP 解析，标记 adjust=none）。"""
    c = normalize_code(code)
    url = f"https://d.10jqka.com.cn/v6/line/hs_{c}/01/last.js"
    headers = {**HEADERS, "Referer": "https://stockpage.10jqka.com.cn/"}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    m = re.search(r"\((\{.*\})\)\s*;?\s*$", raw, re.S)
    if not m:
        raise RuntimeError(f"同花顺日线 JSONP 解析失败：{c}")
    payload = json.loads(m.group(1))
    data_str = str(payload.get("data") or "").strip()
    if not data_str:
        raise RuntimeError(f"同花顺未返回 {c} 日线数据")
    by_date: dict[str, dict[str, Any]] = {}
    for chunk in data_str.split(";"):
        parts = chunk.split(",")
        if len(parts) < 7 or len(parts[0]) != 8:
            continue
        dt_str = f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:8]}"
        o, h, l, cl = float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4])
        vol = float(parts[5] or 0.0)
        amt = float(parts[6] or 0.0)
        by_date[dt_str] = {
            "time": dt_str,
            "open": o,
            "high": h,
            "low": l,
            "close": cl,
            "volume": vol,
            "amount": amt,
            "pct": 0.0,
        }
    ordered = [by_date[k] for k in sorted(by_date.keys())][-max(10, int(limit)):]
    if not ordered:
        raise RuntimeError(f"同花顺日线为空：{c}")
    prev_close: float | None = None
    for b in ordered:
        b["pct"] = 0.0 if not prev_close else round((b["close"] - prev_close) / prev_close * 100.0, 2)
        prev_close = b["close"]
    etf_flag = is_etf_code(c)
    return {
        "code": c,
        "name": str(payload.get("name") or c),
        "is_etf": etf_flag,
        "decimal": 3 if etf_flag else 2,
        "period": "1d",
        "adjust": "none",
        "volume_unit": "share",
        "last_bar_date": ordered[-1]["time"],
        "bars": ordered,
        "source": "ths",
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def fetch_tencent_batch_quotes(codes: list[str], timeout: int = 8) -> dict[str, dict[str, Any]]:
    """腾讯批量实时报价交叉核验（自动按 60 只分批请求，返回逐标的价、涨跌与市场时间）。"""
    syms = list(dict.fromkeys([tx_symbol_of(c) for c in codes if normalize_code(c)]))
    if not syms:
        return {}
    out: dict[str, dict[str, Any]] = {}
    duplicates = set()
    for offset in range(0, len(syms), 60):
        chunk = syms[offset : offset + 60]
        url = "https://qt.gtimg.cn/q=" + ",".join(chunk)
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("gbk", errors="replace")
        for line in raw.splitlines():
            if "=\"" not in line:
                continue
            k_part, v_part = line.split("=\"", 1)
            sym = k_part.strip().split("_")[-1]
            code = normalize_code(sym)
            fields = v_part.rstrip("\";").split("~")
            if sym not in chunk or len(fields) < 35 or fields[2] != code:
                continue
            if code in out or code in duplicates:
                out.pop(code, None)
                duplicates.add(code)
                continue
            ts_raw = str(fields[30] or "").strip()
            mkt_time = (
                f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]} {ts_raw[8:10]}:{ts_raw[10:12]}:{ts_raw[12:14]}"
                if len(ts_raw) >= 14 and ts_raw[:14].isdigit()
                else ts_raw
            )
            try:
                price = float(fields[3] or 0.0)
                prev_c = float(fields[4] or 0.0)
                pct = float(fields[32] or 0.0)
            except Exception:
                continue
            if price <= 0 or not all(math.isfinite(x) for x in (price, prev_c, pct)):
                continue
            amount = 0.0
            if len(fields) > 35 and str(fields[35]).count("/") == 2:
                try:
                    amount = float(str(fields[35]).split("/")[2] or 0.0)
                except Exception:
                    amount = 0.0
            out[code] = {
                "adjust": "none", "suspended": len(fields) > 40 and fields[40] == "S",
                "code": code,
                "name": str(fields[1] or code).strip(),
                "price": price,
                "bid": float(fields[9]) if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",fields[9]) else None,
                "ask": float(fields[19]) if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",fields[19]) else None,
                "prev_close": prev_c,
                "pct": pct,
                "amount": amount,
                "market_time": mkt_time,
                "source": "tencent_quote",
            }
    return out


_TX_INDEX_SYMBOLS = {
    "000001": "sh000001",
    "399001": "sz399001",
    "399006": "sz399006",
    "000300": "sh000300",
}


def fetch_tencent_index_quotes(codes: list[str] | None = None, timeout: int = 6) -> dict[str, dict[str, Any]]:
    """腾讯核心指数行情兜底（显式区分 sh000001 上证指数与 sz000001 平安银行）。"""
    wanted = codes or list(_TX_INDEX_SYMBOLS.keys())
    syms = [_TX_INDEX_SYMBOLS[c] for c in wanted if c in _TX_INDEX_SYMBOLS]
    if not syms:
        return {}
    url = "https://qt.gtimg.cn/q=" + ",".join(syms)
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("gbk", errors="replace")
    out: dict[str, dict[str, Any]] = {}
    for line in raw.splitlines():
        if "=\"" not in line:
            continue
        k_part, v_part = line.split("=\"", 1)
        sym = k_part.strip().split("_")[-1]
        code = sym[2:] if len(sym) == 8 else normalize_code(sym)
        fields = v_part.rstrip("\";").split("~")
        if len(fields) < 35:
            continue
        try:
            price = float(fields[3] or 0.0)
            prev_c = float(fields[4] or 0.0)
            chg = float(fields[31] or 0.0)
            pct = float(fields[32] or 0.0)
        except Exception:
            continue
        if price <= 0:
            continue
        out[code] = {
            "code": code,
            "name": str(fields[1] or code).strip(),
            "price": price,
            "prev_close": prev_c,
            "chg": chg,
            "pct": pct,
            "up_count": 0,
            "down_count": 0,
            "flat_count": 0,
            "source": "tencent_index",
        }
    return out


def fetch_suspension_list(db: Database, trade_date: str | None = None, *, max_pages: int = 50) -> dict[str, Any]:
    """查询指定交易日 A 股停复牌公告列表（参考 simonlin1212/a-stock-data，Apache-2.0）。

    严格修复：
      - 使用 (MARKET="全部")(DATETIME='YYYY-MM-DD') 筛选条件（避免东财 9501 参数报错）；
      - 校验 success=True 与业务 code，错误或断页绝不伪装成空集且绝不写入缓存；
      - 自动遍历所有页（pageNumber=1..pages），防止遗漏第 2 页以后的停牌标的；
      - 升级缓存键为 susp_list:v2:{date}，彻底隔离旧版假空集缓存。
    """
    d_str = str(trade_date or now_cn().strftime("%Y-%m-%d"))[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
        return {"ok": False, "date": d_str, "codes": [], "items": [], "pages": 0, "error": f"非法日期参数：{d_str}", "source": "eastmoney"}
    ck = f"susp_list:v2:{d_str}"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 3600):
        c_val = cached[0]
        if isinstance(c_val, dict) and c_val.get("ok") is True:
            return c_val

    flt = urllib.parse.quote(f'(MARKET="全部")(DATETIME=\'{d_str}\')')
    all_rows: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    seen_row_keys: set[tuple[str, str, str, str, str]] = set()
    duplicate_rows = 0
    items: list[dict[str, Any]] = []
    total_pages = 1
    declared_count: int | None = None
    try:
        page = 1
        while page <= total_pages:
            if page > max_pages:
                return {
                    "ok": False,
                    "date": d_str,
                    "codes": [],
                    "items": [],
                    "pages": total_pages,
                    "error": f"停复牌分页数超过安全上限（{total_pages} > {max_pages}），结果不完整",
                    "source": "eastmoney",
                }
            url = (
                "https://datacenter-web.eastmoney.com/api/data/v1/get"
                "?reportName=RPT_CUSTOM_SUSPEND_DATA_INTERFACE"
                f"&columns=ALL&source=WEB&client=WEB&pageNumber={page}&pageSize=200"
                f"&sortColumns=SECURITY_CODE&sortTypes=1&filter={flt}"
            )
            payload = _http_get_json(url, timeout=8)
            if not isinstance(payload, dict) or payload.get("success") is not True:
                err_msg = str((payload or {}).get("message") or "业务状态非成功") if isinstance(payload, dict) else "响应格式异常"
                err_code = (payload or {}).get("code") if isinstance(payload, dict) else None
                return {
                    "ok": False,
                    "date": d_str,
                    "codes": [],
                    "items": [],
                    "pages": 0,
                    "error": f"停复牌接口业务错误（code={err_code}）：{err_msg}",
                    "source": "eastmoney",
                }
            biz_code = payload.get("code")
            if biz_code not in (None, 0, "0"):
                return {
                    "ok": False,
                    "date": d_str,
                    "codes": [],
                    "items": [],
                    "pages": 0,
                    "error": f"停复牌接口返回异常码（code={biz_code}）：{payload.get('message') or ''}",
                    "source": "eastmoney",
                }
            res_obj = payload.get("result")
            if not isinstance(res_obj, dict):
                # 合法业务成功但 result 为空，视作完整空集
                if page == 1 and res_obj is None:
                    res = {"ok": True, "date": d_str, "codes": [], "items": [], "pages": 0, "raw_count": 0, "error": "", "source": "eastmoney"}
                    db.set_kline_cache(ck, res)
                    return res
                return {
                    "ok": False,
                    "date": d_str,
                    "codes": [],
                    "items": [],
                    "pages": 0,
                    "error": f"停复牌接口第 {page} 页缺少 result 对象",
                    "source": "eastmoney",
                }
            rows = res_obj.get("data")
            if not isinstance(rows, list):
                return {
                    "ok": False,
                    "date": d_str,
                    "codes": [],
                    "items": [],
                    "pages": 0,
                    "error": f"停复牌接口第 {page} 页 data 非列表",
                    "source": "eastmoney",
                }
            if page == 1:
                try:
                    total_pages = max(1, int(res_obj.get("pages") or 1))
                except Exception:
                    total_pages = 1
                if res_obj.get("count") not in (None, ""):
                    try:
                        declared_count = int(res_obj["count"])
                    except Exception:
                        declared_count = None
            all_rows.extend(rows)
            for r in rows:
                if not isinstance(r, dict):
                    continue
                c = normalize_code(str(r.get("SECURITY_CODE") or ""))
                if not c:
                    continue
                row_key = (
                    c,
                    str(r.get("SUSPEND_START_DATE") or "").strip(),
                    str(r.get("SUSPEND_START_TIME") or "").strip(),
                    str(r.get("SUSPEND_END_TIME") or "").strip(),
                    str(r.get("SUSPEND_REASON") or "").strip(),
                )
                if row_key in seen_row_keys:
                    duplicate_rows += 1
                    continue
                seen_row_keys.add(row_key)
                if c in seen_codes:
                    continue
                start_d = str(r.get("SUSPEND_START_DATE") or "")[:10]
                end_d = str(r.get("SUSPEND_END_TIME") or "")[:10]
                # 仅保留当日处于停牌区间内的标的（结束时间为空表示持续停牌/待复牌）
                if start_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_d) and start_d > d_str:
                    continue
                if end_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end_d) and end_d < d_str:
                    continue
                seen_codes.add(c)
                items.append(
                    {
                        "code": c,
                        "name": str(r.get("SECURITY_NAME_ABBR") or c),
                        "reason": str(r.get("SUSPEND_REASON") or ""),
                        "start_date": start_d,
                        "end_date": end_d,
                        "expected_resume": str(r.get("PREDICT_RESUME_DATE") or r.get("EXPECTED_RESUME_DATE") or "")[:10],
                    }
                )
            page += 1
        if duplicate_rows > 0:
            return {
                "ok": False,
                "date": d_str,
                "codes": [],
                "items": [],
                "pages": total_pages,
                "raw_count": len(all_rows),
                "unique_row_count": len(seen_row_keys),
                "duplicate_rows": duplicate_rows,
                "declared_count": declared_count,
                "error": f"停复牌分页出现 {duplicate_rows} 条重复记录（去重后 {len(seen_row_keys)}/{declared_count}），已拒收且未缓存",
                "source": "eastmoney",
            }
        if declared_count is not None and len(seen_row_keys) < declared_count:
            return {
                "ok": False,
                "date": d_str,
                "codes": [],
                "items": [],
                "pages": total_pages,
                "raw_count": len(all_rows),
                "unique_row_count": len(seen_row_keys),
                "declared_count": declared_count,
                "error": f"停复牌记录不完整：接口声明 {declared_count} 条，去重后仅收到 {len(seen_row_keys)} 条",
                "source": "eastmoney",
            }
        res = {
            "ok": True,
            "date": d_str,
            "codes": sorted(seen_codes),
            "items": items,
            "pages": total_pages,
            "raw_count": len(all_rows),
            "unique_row_count": len(seen_row_keys),
            "declared_count": declared_count if declared_count is not None else len(seen_row_keys),
            "error": "",
            "source": "eastmoney",
        }
        db.set_kline_cache(ck, res)
        return res
    except Exception as exc:
        return {"ok": False, "date": d_str, "codes": [], "items": [], "pages": 0, "error": f"停复牌查询失败：{exc}", "source": "eastmoney"}


def fetch_csi_index_klines(db: Database, index_code: str = "000300", limit: int = 120) -> dict[str, Any]:
    """获取独立宽基指数日线（如 000300 沪深300），供组合回测基准对照。"""
    c = normalize_code(index_code)
    sym = f"sh{c}"
    ck = f"csi_idx:{sym}:{int(limit)}"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 1800):
        return cached[0]
    url = f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={sym},day,,,{max(10, int(limit))},qfq"
    payload = _http_get_json(url, timeout=8)
    item = (payload.get("data") or {}).get(sym) or {}
    rows = item.get("day") or item.get("qfqday") or []
    if not rows:
        raise RuntimeError(f"未返回指数 {c} 日线数据")
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        if len(row) < 6:
            continue
        dt_str = str(row[0])[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_str):
            continue
        by_date[dt_str] = {
            "time": dt_str,
            "open": float(row[1]),
            "close": float(row[2]),
            "high": float(row[3]),
            "low": float(row[4]),
            "volume": float(row[5]),
        }
    ordered = [by_date[k] for k in sorted(by_date.keys())][-max(10, int(limit)):]
    res = {"code": c, "name": {"000300":"沪深300指数", "000905":"中证500指数"}.get(c, c), "bars": ordered, "source": "tencent_index"}
    db.set_kline_cache(ck, res)
    return res


def _extract_market_time(obj: dict[str, Any]) -> str:
    """提取带时分秒的完整市场时间（YYYY-MM-DD HH:MM[:SS]）。"""
    candidates = [obj.get("market_time")]
    dec = obj.get("decision")
    if isinstance(dec, dict):
        candidates.append(dec.get("market_time"))
    for raw in candidates:
        s = str(raw or "").strip()
        m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)", s)
        if m:
            t_part = m.group(2)
            if len(t_part) == 5:
                t_part += ":00"
            return f"{m.group(1)} {t_part}"
    return ""


def _extract_market_date(obj: dict[str, Any]) -> str:
    mt = _extract_market_time(obj)
    if mt:
        return mt[:10]
    for key in ("last_bar_date", "market_date"):
        val = str(obj.get(key) or "").strip()
        if len(val) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", val[:10]):
            return val[:10]
    dec = obj.get("decision")
    if isinstance(dec, dict):
        val = str(dec.get("last_date") or "").strip()
        if len(val) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", val[:10]):
            return val[:10]
    bars = obj.get("bars")
    if isinstance(bars, list) and bars:
        last_t = str((bars[-1] or {}).get("time") or "").strip()
        if len(last_t) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_t[:10]):
            return last_t[:10]
    return ""


def is_stale_quote(
    quote_or_source: Any,
    *,
    max_bar_age_days: int = 12,
    ref_date: date | None = None,
) -> bool:
    """判断行情或分析结果是否过期/非法/未来日期（适用于研究与历史展示）。"""
    if isinstance(quote_or_source, dict):
        if bool(quote_or_source.get("is_stale")):
            return True
        if str(quote_or_source.get("quote_quality") or "").lower() in ("stale", "expired", "invalid", "unavailable"):
            return True
        src = str(quote_or_source.get("source") or "")
        mkt_date_str = _extract_market_date(quote_or_source)
        if mkt_date_str:
            try:
                mkt_d = datetime.strptime(mkt_date_str, "%Y-%m-%d").date()
                today_d = ref_date or now_cn().date()
                # 未来日期一律视为非法过期行情
                if mkt_d > today_d:
                    return True
                if max_bar_age_days > 0 and (today_d - mkt_d).days > max_bar_age_days:
                    return True
            except Exception:
                return True
    else:
        src = str(quote_or_source or "")
    low = src.lower()
    return ("旧缓存" in src) or ("stale" in low) or ("expired" in low)


def is_executable_quote(
    quote_or_source: Any,
    *,
    ref_dt: datetime | None = None,
    ref_date: date | None = None,
    max_intraday_lag_min: int = 15,
) -> tuple[bool, str]:
    """严格判断行情是否允许用于委托触发、选股自动买入或持仓峰值刷新。

    规则（v1.9.1 收紧）：
      1. 过期/旧缓存/未来日期一律拒绝；
      2. 必须携带合法市场日期（取消缺日期放行例外，修复 E07），且等于当前北京时间日期；
      3. 若携带完整市场时间（market_time），校验盘中延迟不超过 max_intraday_lag_min 分钟（修复 E08）。
    """
    cur_dt_raw = ref_dt or now_cn()
    cur_dt = cur_dt_raw.replace(tzinfo=None) if cur_dt_raw.tzinfo is not None else cur_dt_raw
    today_d = ref_date or cur_dt.date()

    if is_stale_quote(quote_or_source, ref_date=today_d):
        return False, "行情为旧缓存/过期或未来日期数据，拒绝触发委托或刷新峰值"
    if not isinstance(quote_or_source, dict):
        return False, "行情缺少市场日期/时间戳对象，拒绝执行委托"

    mkt_date_str = _extract_market_date(quote_or_source)
    if not mkt_date_str:
        return False, "行情缺少有效市场日期/时间戳，拒绝执行委托或刷新峰值"
    try:
        mkt_d = datetime.strptime(mkt_date_str, "%Y-%m-%d").date()
    except Exception:
        return False, f"行情日期格式异常（{mkt_date_str}），拒绝执行委托"
    if mkt_d != today_d:
        return (
            False,
            f"行情日期（{mkt_date_str}）非当前交易日（{today_d.strftime('%Y-%m-%d')}），拒绝用历史收盘价触发委托或刷新峰值",
        )

    # G09：若调用方提供了非空 market_time 但格式非法，严禁静默忽略并放行
    raw_mt_cands = [quote_or_source.get("market_time")]
    dec_obj = quote_or_source.get("decision")
    if isinstance(dec_obj, dict):
        raw_mt_cands.append(dec_obj.get("market_time"))
    mkt_time_str = _extract_market_time(quote_or_source)
    for raw_mt in raw_mt_cands:
        if raw_mt not in (None, "") and str(raw_mt).strip() != "" and not mkt_time_str:
            return False, f"行情市场时间格式非法（{raw_mt}），拒绝执行委托"

    if mkt_time_str:
        try:
            mkt_dt = datetime.strptime(mkt_time_str, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return False, f"行情时间戳格式异常（{mkt_time_str}），拒绝执行委托"
        if mkt_dt > cur_dt + timedelta(minutes=2):
            return False, f"行情市场时间异常超前（{mkt_time_str}），拒绝执行委托"
        lag_sec = (cur_dt - mkt_dt).total_seconds()
        if max_intraday_lag_min > 0 and lag_sec > max_intraday_lag_min * 60:
            return (
                False,
                f"盘中行情已滞后 {int(lag_sec // 60)} 分钟（市场时间 {mkt_time_str}，上限 {max_intraday_lag_min} 分钟），拒绝触发委托",
            )
        # H22：若同时携带日线价格日期（last_bar_date / bars[-1].time）与实时时间戳，严禁将昨日价格伪装成今日实时价
        raw_bar_d = str(quote_or_source.get("last_bar_date") or "").strip()[:10]
        if not raw_bar_d:
            bars_obj = quote_or_source.get("bars")
            if isinstance(bars_obj, list) and bars_obj:
                raw_bar_d = str((bars_obj[-1] or {}).get("time") or "").strip()[:10]
        if raw_bar_d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_bar_d) and raw_bar_d != mkt_time_str[:10]:
            return (
                False,
                f"日线价格日期（{raw_bar_d}）与实时时间戳日期（{mkt_time_str[:10]}）不一致，拒绝将旧价当作今日实时价",
            )
    return True, ""


_CAP_LOCK = threading.RLock()
_CAP_TELEMETRY: dict[str, dict[str, Any]] = {}

_CAP_META: list[tuple[str, str, str]] = [
    ("daily_kline", "日线 K 线", "东财/腾讯前复权（同花顺未复权备援）"),
    ("realtime_quote", "盘中实时报价", "东财/腾讯批量快照"),
    ("stock_ticks", "分时逐笔成交", "东财逐笔明细（腾讯逐笔备援）"),
    ("market_snapshot", "全市场分层快筛", "东财全量分页快照"),
    ("announcements", "官方公告 / 龙虎榜 / 解禁", "巨潮资讯 / 东方财富"),
    ("etf_shares", "ETF 每日份额规模", "上交所 / 深交所（分日期）"),
    ("etf_pcf", "ETF 申赎清单（PCF）", "上交所 / 深交所官方清单"),
    ("calendar", "A 股交易日历与停复牌", "内置法定日历 / 深交所月历 / 停复牌"),
    ("tushare", "Tushare Pro 增强财务", "需在配置中心填写 Token"),
    ("tavily", "Tavily 全网与 X/微博搜索", "需在配置中心填写 API Key"),
]

_CAP_STATUS_LABELS: dict[str, str] = {
    "ready": "正常可用",
    "degraded": "降级运行",
    "unavailable": "暂不可用",
    "unconfigured": "未配置",
    "idle": "待首次探测",
}


def record_data_capability(
    purpose: str,
    *,
    status: str,
    source: str = "",
    adjust: str = "",
    effective_date: str = "",
    ok_count: int = 0,
    fail_count: int = 0,
    detail: str = "",
) -> None:
    """记录某类数据用途的最近运行健康状态，供顶部横幅与数据能力矩阵展示。"""
    key = str(purpose or "").strip()
    if not key:
        return
    st = status if status in _CAP_STATUS_LABELS else "idle"
    ts = now_cn().strftime("%Y-%m-%d %H:%M:%S")
    with _CAP_LOCK:
        prev = _CAP_TELEMETRY.get(key) or {}
        _CAP_TELEMETRY[key] = {
            "purpose": key,
            "status": st,
            "status_label": _CAP_STATUS_LABELS[st],
            "source": source,
            "adjust": adjust,
            "effective_date": effective_date,
            "ok_count": int(ok_count),
            "fail_count": int(fail_count),
            "total_ok": int(prev.get("total_ok") or 0) + int(ok_count > 0),
            "total_fail": int(prev.get("total_fail") or 0) + int(fail_count > 0 or st == "unavailable"),
            "last_success_at": ts if ok_count > 0 else prev.get("last_success_at", ""),
            "updated_at": ts,
            "detail": str(detail or ""),
        }


def get_data_capability_matrix(db: Database | None = None) -> list[dict[str, Any]]:
    """返回按用途划分的数据能力与健康矩阵。"""
    ds_cfg: dict[str, Any] = {}
    if db is not None:
        try:
            ds_cfg = db.get_datasource_config() or {}
        except Exception:
            ds_cfg = {}

    with _CAP_LOCK:
        snap = {k: dict(v) for k, v in _CAP_TELEMETRY.items()}

    items: list[dict[str, Any]] = []
    for purpose, title, default_desc in _CAP_META:
        rec = snap.get(purpose) or {}
        status = str(rec.get("status") or "idle")
        detail = str(rec.get("detail") or default_desc)
        source = str(rec.get("source") or "")
        adjust = str(rec.get("adjust") or "")
        if rec.get("updated_at") and (now_cn().replace(tzinfo=None) - datetime.fromisoformat(rec["updated_at"])).total_seconds() > 1800:
            status, detail = "idle", "观测已过期，请重新验证"
        if purpose == "tushare":
            has_key = bool(str(ds_cfg.get("tushare_token") or "").strip())
            if not has_key:
                status = "unconfigured"
                detail = "未填写 Tushare Token（免费源可正常运行）"
            elif status == "idle":
                status = "idle"
                source = source or "tushare"
                detail = "已配置，尚未验证 Token"
        elif purpose == "tavily":
            has_key = bool(str(ds_cfg.get("tavily_api_key") or "").strip())
            if not has_key:
                status = "unconfigured"
                detail = "未填写 Tavily Key（可仍使用免费快讯与东财源）"
            elif status == "idle":
                status = "idle"
                source = source or "tavily"
                detail = "已配置，尚未验证 API Key"
        elif purpose == "calendar" and status == "idle":
            status = "ready"
            source = source or "cn_calendar_builtin"
            detail = "内置 2025–2027 年 A 股法定日历；停复牌按日在线核验"

        items.append(
            {
                "purpose": purpose,
                "title": title,
                "status": status,
                "status_label": _CAP_STATUS_LABELS.get(status, status),
                "source": source,
                "adjust": adjust or ("unknown" if purpose in ("daily_kline", "realtime_quote") else "—"),
                "effective_date": str(rec.get("effective_date") or ""),
                "ok_count": int(rec.get("ok_count") or 0),
                "fail_count": int(rec.get("fail_count") or 0),
                "updated_at": str(rec.get("updated_at") or ""),
                "detail": detail,
            }
        )
    return items


def _infer_adjust_label(obj: dict[str, Any], source: str) -> str:
    raw = str(obj.get("adjust") or "").strip().lower()
    if raw in ("qfq", "hfq", "none"):
        return raw
    if "未复权" in source or "同花顺" in source or "ths" in source.lower():
        return "none"
    if "前复权" in source or "qfq" in source.lower() or "eastmoney" in source.lower() or "tencent" in source.lower() or "东财" in source or "腾讯" in source:
        return "qfq"
    return "unknown"


def _extract_price_value(obj: dict[str, Any]) -> float | None:
    dec = obj.get("decision") if isinstance(obj.get("decision"), dict) else {}
    for data, field in ((obj, "price"), (obj, "last_price"), (dec, "last_price")):
        if field not in data:
            continue
        cand = data[field]
        if cand not in (None, "", "-"):
            try:
                val = float(cand)
                if math.isfinite(val) and val > 0:
                    return val
            except Exception:
                pass
        return None
    bars = obj.get("bars")
    if isinstance(bars, list) and bars:
        last_b = bars[-1] or {}
        if last_b.get("close") not in (None, "", "-"):
            try:
                val = float(last_b["close"])
                if math.isfinite(val) and val > 0:
                    return val
            except Exception:
                pass
    return None


def _extract_price_date_strict(obj: dict[str, Any]) -> str:
    """严格提取价格所属交易日（与实时时间戳分开，防止 H22 日期错配）。"""
    dec = obj.get("decision") if isinstance(obj.get("decision"), dict) else {}
    for key_val in (obj.get("price_date"), obj.get("last_bar_date"), dec.get("last_date"), obj.get("market_date")):
        s = str(key_val or "").strip()
        if len(s) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s[:10]):
            return s[:10]
    bars = obj.get("bars")
    if isinstance(bars, list) and bars:
        last_t = str((bars[-1] or {}).get("time") or "").strip()
        if len(last_t) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_t[:10]):
            return last_t[:10]
    return ""


def evaluate_quote_freshness(
    quote_or_analysis: Any,
    *,
    now_dt: datetime | None = None,
    poll_interval_sec: int = 300,
    max_intraday_lag_min: int = 15,
    max_historical_age_days: int = 12,
) -> dict[str, Any]:
    """统一逐标的行情新鲜度状态机（借鉴 Tick Stock Panel QuoteFreshness 设计）。

    区分 7 种明确状态：
      - live：盘中有效实时行情
      - delayed：盘中略滞后（未超失效上限），提示旧价延迟
      - closed：午休或收盘后当日行情（绝不误报为故障）
      - historical：近期历史收盘日线（仅可用于研究，不可触发盘中买入/止损）
      - stale：明确过期、未来时间/时钟异常、或日线日期与实时时间戳错配（H22）
      - missing：缺少有效价格
      - unknown：有当日价但缺时间戳，或无法判断时间口径
    """
    cur_raw = now_dt or now_cn()
    cur_dt = cur_raw.replace(tzinfo=None) if cur_raw.tzinfo is not None else cur_raw
    today_d = cur_dt.date()
    fetched_at_default = cur_dt.strftime("%Y-%m-%d %H:%M:%S")

    def _pack(
        state: str,
        label: str,
        badge_class: str,
        reason: str,
        *,
        price_date: str = "",
        quote_time: str = "",
        fetched_at: str = fetched_at_default,
        source: str = "",
        adjust: str = "unknown",
        tradable_for_signal: bool = False,
        research_usable: bool = False,
    ) -> dict[str, Any]:
        return {
            "state": state,
            "checked_at": fetched_at_default,
            "label": label,
            "badge_class": badge_class,
            "price_date": price_date,
            "quote_time": quote_time,
            "fetched_at": fetched_at,
            "source": source,
            "adjust": adjust,
            "reason": reason,
            "tradable_for_signal": tradable_for_signal,
            "research_usable": research_usable,
            "currency": "CNY", "price_unit": "元",
        }

    if not isinstance(quote_or_analysis, dict):
        return _pack("missing", "缺价", "qf-missing", "未获取到有效的行情对象")

    source = str(quote_or_analysis.get("source") or "")
    adjust = _infer_adjust_label(quote_or_analysis, source)
    fetched_at = str(quote_or_analysis.get("fetched_at") or fetched_at_default)
    price = _extract_price_value(quote_or_analysis)
    price_date = _extract_price_date_strict(quote_or_analysis)
    quote_time = _extract_market_time(quote_or_analysis)

    # 若显式缺失价格（含 price=0/None）
    if price is None:
        return _pack(
            "missing",
            "缺价",
            "qf-missing",
            "缺少有效价格，已保留上次有效估值",
            price_date=price_date,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    # 若明确标记为过期/旧缓存/不可用
    if (
        bool(quote_or_analysis.get("is_stale"))
        or str(quote_or_analysis.get("quote_quality") or "").lower() in ("stale", "expired", "invalid", "unavailable")
        or ("旧缓存" in source)
        or ("stale" in source.lower())
        or ("expired" in source.lower())
    ):
        return _pack(
            "stale",
            "行情过期",
            "qf-stale",
            "行情已标记过期或来自旧缓存，暂停触发买卖与参考卡",
            price_date=price_date,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    # 非空但非法格式的 market_time
    dec_obj = quote_or_analysis.get("decision") if isinstance(quote_or_analysis.get("decision"), dict) else {}
    for raw_mt in (quote_or_analysis.get("market_time"), dec_obj.get("market_time")):
        if raw_mt not in (None, "") and str(raw_mt).strip() != "" and not quote_time:
            return _pack(
                "stale",
                "行情过期",
                "qf-stale",
                f"行情时间戳格式异常（{raw_mt}）",
                price_date=price_date,
                quote_time="",
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
            )

    # H22：日线价格日期与实时时间戳日期错配
    if price_date and quote_time and quote_time[:10] != price_date:
        return _pack(
            "stale",
            "日期错配",
            "qf-stale",
            f"价格所属日期（{price_date}）与实时时间戳（{quote_time[:10]}）不一致，禁止当作实时价",
            price_date=price_date,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    eff_date_str = price_date or (quote_time[:10] if quote_time else "")
    if not eff_date_str:
        return _pack(
            "unknown",
            "时间未知",
            "qf-unknown",
            "有价格但缺少日期和时间戳，仅用于研究参考",
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=False,
            research_usable=True,
        )

    try:
        eff_d = datetime.strptime(eff_date_str, "%Y-%m-%d").date()
    except Exception:
        return _pack(
            "stale",
            "行情过期",
            "qf-stale",
            f"行情日期格式非法（{eff_date_str}）",
            price_date=price_date,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    if eff_d > today_d:
        return _pack(
            "stale",
            "时钟异常",
            "qf-stale",
            f"行情日期（{eff_date_str}）超前于当前北京时间（{today_d.strftime('%Y-%m-%d')}）",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    if quote_time:
        try:
            qt_dt = datetime.strptime(quote_time, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return _pack(
                "stale",
                "行情过期",
                "qf-stale",
                f"无法解析时间戳（{quote_time}）",
                price_date=price_date,
                quote_time=quote_time,
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
            )
        if qt_dt > cur_dt:
            return _pack(
                "stale",
                "时钟异常",
                "qf-stale",
                f"行情时间戳（{quote_time}）超前于当前时间",
                price_date=price_date or eff_date_str,
                quote_time=quote_time,
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
            )
    else:
        qt_dt = None

    if eff_d < today_d:
        age_days = (today_d - eff_d).days
        if max_historical_age_days > 0 and age_days > max_historical_age_days:
            return _pack(
                "stale",
                "行情过期",
                "qf-stale",
                f"行情停留在 {eff_date_str}（已滞后 {age_days} 天），超过有效期",
                price_date=price_date or eff_date_str,
                quote_time=quote_time,
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
            )
        # 收盘后/休市日若仍为上一交易日日线，标注“历史收盘”，可用于研究但不可触发盘中买入
        return _pack(
            "historical",
            "历史收盘",
            "qf-hist",
            f"价格所属 {eff_date_str}（早于今日），可用于指标研究，不可触发盘中实时指令",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=False,
            research_usable=True,
        )

    # eff_d == today_d
    hm = cur_dt.hour * 100 + cur_dt.minute
    trading_today = is_cn_trading_day(today_d)

    if qt_dt is None:
        if (not trading_today) or hm >= 1500:
            return _pack(
                "closed",
                "已收盘(当日)",
                "qf-closed",
                "当日收盘日线，休盘状态不视为故障",
                price_date=price_date or eff_date_str,
                quote_time="",
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
                tradable_for_signal=True,
                research_usable=True,
            )
        return _pack(
            "unknown",
            "时间未知",
            "qf-unknown",
            "有当日价格但缺实时时间戳，仅用于研究参考",
            price_date=price_date or eff_date_str,
            quote_time="",
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=False,
            research_usable=True,
        )

    # 非交易日、盘前
    if (not trading_today) or hm < 930:
        return _pack(
            "closed",
            "非交易时段",
            "qf-closed",
            f"当前非连续竞价时段，保留当日数据（{quote_time}）",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=True,
            research_usable=True,
        )

    # 午间休盘（11:30–13:00）：以 11:30 为基准，不把午休误判为延迟
    if 1130 <= hm < 1300:
        morning_end = cur_dt.replace(hour=11, minute=30, second=0, microsecond=0)
        if qt_dt >= morning_end - timedelta(minutes=max(5, max_intraday_lag_min)):
            return _pack(
                "closed",
                "午间休盘",
                "qf-closed",
                f"午间休市（数据停在 {quote_time[11:16]}），非数据源故障",
                price_date=price_date or eff_date_str,
                quote_time=quote_time,
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
                tradable_for_signal=True,
                research_usable=True,
            )
        return _pack(
            "stale",
            "行情过期",
            "qf-stale",
            f"午间休盘但早盘报价停留在 {quote_time[11:16]}，已显著滞后",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    if 1457 <= hm < 1500:
        return _pack("closed", "收盘集合竞价", "qf-closed", "收盘竞价仅预案，等待收盘确认",
                     price_date=eff_date_str, quote_time=quote_time, fetched_at=fetched_at,
                     source=source, adjust=adjust, tradable_for_signal=False, research_usable=True)

    # 收盘后（>= 15:00）：以 15:00 为基准，不把收盘误判为故障
    if hm >= 1500:
        close_end = cur_dt.replace(hour=15, minute=0, second=0, microsecond=0)
        if qt_dt >= close_end - timedelta(minutes=max(5, max_intraday_lag_min)):
            return _pack(
                "closed",
                "已收盘(当日)",
                "qf-closed",
                f"当日已收盘（报价 {quote_time[11:16]}），支持收盘研究与计划复核",
                price_date=price_date or eff_date_str,
                quote_time=quote_time,
                fetched_at=fetched_at,
                source=source,
                adjust=adjust,
                tradable_for_signal=True,
                research_usable=True,
            )
        return _pack(
            "stale",
            "行情过期",
            "qf-stale",
            f"已收盘但报价停留在 {quote_time[11:16]}，早于收盘时点",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
        )

    # 连续竞价时段（09:30–11:30 或 13:00–14:57）
    lag_sec = max(0.0, (cur_dt - qt_dt).total_seconds())
    live_thresh = max(60, min(int(poll_interval_sec), max_intraday_lag_min * 60))
    # 开盘和午后复市不能沿用上个时段的报价。
    start = cur_dt.replace(hour=9 if hm < 1200 else 13, minute=30 if hm < 1200 else 0,
                           second=0, microsecond=0)
    if lag_sec < live_thresh and qt_dt >= start:
        return _pack(
            "live",
            "实时有效",
            "qf-live",
            f"报价更新于 {int(lag_sec)} 秒前（{quote_time[11:19]}）",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=True,
            research_usable=True,
        )
    if lag_sec <= max_intraday_lag_min * 60:
        return _pack(
            "delayed",
            "盘中延迟",
            "qf-delayed",
            f"报价滞后 {int(lag_sec)} 秒（{quote_time[11:19]}），暂缓有时效要求的提醒",
            price_date=price_date or eff_date_str,
            quote_time=quote_time,
            fetched_at=fetched_at,
            source=source,
            adjust=adjust,
            tradable_for_signal=False,
            research_usable=True,
        )
    return _pack(
        "stale",
        "行情过期",
        "qf-stale",
        f"盘中报价已滞后 {int(lag_sec // 60)} 分钟（{quote_time}），拒绝触发委托或提醒",
        price_date=price_date or eff_date_str,
        quote_time=quote_time,
        fetched_at=fetched_at,
        source=source,
        adjust=adjust,
    )


def fetch_klines(
    db: Database,
    code: str,
    period: str = "1d",
    limit: int = 240,
    force_refresh: bool = False,
    *, allow_tushare: bool = True,
) -> dict[str, Any]:
    """获取 A 股/ETF K 线，自动走缓存、主源失败或过期均继续尝试备源，全失败时兜底过期缓存。"""
    norm_code = normalize_code(code)
    if period not in PERIOD_TO_KLT:
        period = "1d"
    cache_key = f"{norm_code}:{period}:{limit}"
    ttl = CACHE_TTL_BY_PERIOD.get(period, 300)

    def _finalize_fresh(data: dict[str, Any]) -> dict[str, Any]:
        bars = data.get("bars") or []
        if period in ("1m","5m","15m","30m","60m"):
            if len(bars) < min(20, limit) or data.get("code") != norm_code or data.get("period") != period:
                raise ValueError("分钟线数量、周期或代码不符")
            stamps = [str(b["time"])[:16] for b in bars]
            if (sorted(set(stamps)) != stamps or stamps[-1][:10] > str(now_cn().date())
                    or any(not math.isfinite(float(b["close"])) or float(b["close"]) <= 0 for b in bars)):
                raise ValueError("分钟线顺序、价格或日期异常")
        if bars:
            data["last_bar_date"] = str(bars[-1].get("time") or "")[:10]
        if period == "1d":
            data["adjust"] = _infer_adjust_label(data, str(data.get("source") or ""))
            data.update(currency="CNY", price_unit="元", window_size=len(bars))
            if cached:
                prior = cached[0]
                if (prior.get("source"), prior.get("adjust")) != (data.get("source"), data["adjust"]):
                    data["source_change"] = dict(previous=prior.get("source"), current=data.get("source"),
                        before=len(prior.get("bars", [])), after=len(bars), old_date=prior.get("last_bar_date"),
                        date=data.get("last_bar_date"), old_adjust=prior.get("adjust"), adjust=data["adjust"])
                    if hasattr(db, "record_review"):
                        db.record_review("source", norm_code, data["source_change"])
        stale_by_age = is_stale_quote({**data, "is_stale": False, "quote_quality": "fresh"})
        if period == "1d":
            now = now_cn()
            clock = now.strftime("%H:%M")
            if is_cn_trading_day(now.date()) and clock >= "09:30":
                stale_by_age |= data.get("last_bar_date") != str(now.date())
                if clock < "11:30" or "13:00" <= clock < "14:57":
                    # 日线只有日期，不能用请求时间替代成交时间。继续尝试带实时报价的源。
                    stale_by_age |= evaluate_quote_freshness(data, now_dt=now)["state"] != "live"
        if period in ("1m","5m","15m","30m","60m"):
            now = now_cn()
            if is_cn_trading_day(now.date()) and now.strftime("%H:%M") >= "09:30":
                stale_by_age |= data["last_bar_date"] != str(now.date())
                if now.hour >= 15 and stamps[-1][11:] < "15:00":
                    stale_by_age = True
        data["is_stale"] = bool(stale_by_age)
        data["quote_quality"] = "stale" if stale_by_age else "fresh"
        return data

    cached = db.get_kline_cache(cache_key)
    effective_ttl = ttl
    if period == "1d" and not force_refresh and not market_open(now_cn()):
        effective_ttl = max(ttl, 1800)
    if cached and not force_refresh:
        payload, updated_at = cached
        if 0 <= time.time() - updated_at < effective_ttl:
            try:
                hit = _finalize_fresh(dict(payload))
                if not hit["is_stale"]:
                    return hit
            except (ValueError, TypeError, KeyError):
                cached = None

    errors: list[str] = []
    stale_candidate: dict[str, Any] | None = None

    def _record_stale(cand: dict[str, Any]) -> None:
        nonlocal stale_candidate
        if stale_candidate is None or str((cand.get("bars") or [{}])[-1].get("time") or "") > str((stale_candidate.get("bars") or [{}])[-1].get("time") or ""):
            stale_candidate = cand

    db_key = str(getattr(db, "db_path", "") or id(db))
    em_cooling = False
    if not force_refresh:
        with _EM_KLINE_COOLDOWN_LOCK:
            em_cooling = time.monotonic() < _EM_KLINE_COOLDOWN.get(db_key, 0.0)
    if em_cooling:
        errors.append("eastmoney: cooldown")
    else:
        try:
            data = _finalize_fresh(_fetch_eastmoney_klines(norm_code, period, limit))
            with _EM_KLINE_COOLDOWN_LOCK:
                _EM_KLINE_COOLDOWN.pop(db_key, None)
            if not data["is_stale"]:
                db.set_kline_cache(cache_key, data)
                if period == "1d":
                    record_data_capability("daily_kline", status="ready", source=str(data.get("source") or "eastmoney"), adjust="qfq", effective_date=str(data.get("last_bar_date") or ""), ok_count=1, fail_count=0, detail="主源东财前复权日线正常")
                return data
            _record_stale(data)
            errors.append(f"eastmoney: stale({data.get('last_bar_date', '')})")
        except (TimeoutError, ConnectionError, OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            with _EM_KLINE_COOLDOWN_LOCK:
                _EM_KLINE_COOLDOWN[db_key] = time.monotonic() + EM_KLINE_COOLDOWN_SEC
            errors.append(f"eastmoney: {exc}")
        except Exception as exc:
            errors.append(f"eastmoney: {exc}")

    if period in ("1m","5m","15m","30m","60m","1w","1mo"):
        try:
            data = _finalize_fresh(_fetch_tencent_daily_klines(norm_code,limit,period)
                                    if period in ("1w","1mo") else _fetch_tencent_minutes(norm_code, period, limit))
            if not data["is_stale"]:
                db.set_kline_cache(cache_key, data)
                return data
            _record_stale(data)
        except Exception as exc:
            errors.append(f"tencent: {exc}")
        if cached:
            try:
                _finalize_fresh(dict(cached[0]))
            except (ValueError, TypeError, KeyError):
                cached = None
        if cached:
            _record_stale(dict(cached[0], is_stale=True, quote_quality="stale",
                               source=cached[0].get("source", "cache") + "(旧缓存)"))

    if period == "1d":
        try:
            data = _fetch_tencent_daily_klines(norm_code, limit)
            wl_item = db.get_watchlist_item(norm_code)
            if wl_item and wl_item.get("name") and data.get("name") == norm_code:
                data["name"] = wl_item["name"]
            data = _finalize_fresh(data)
            if not data["is_stale"]:
                db.set_kline_cache(cache_key, data)
                record_data_capability("daily_kline", status="ready" if data["adjust"] == "qfq" else "degraded", source=str(data.get("source") or "tencent"), adjust=data["adjust"], effective_date=str(data.get("last_bar_date") or ""), ok_count=1, fail_count=0, detail="腾讯前复权日线正常" if data["adjust"] == "qfq" else "腾讯未复权日线，已核对最新价和昨收")
                return data
            _record_stale(data)
            errors.append(f"tencent: stale({data.get('last_bar_date', '')})")
        except Exception as exc:
            errors.append(f"tencent: {exc}")

        try:
            data = _fetch_ths_daily_klines(norm_code, limit)
            wl_item = db.get_watchlist_item(norm_code)
            if wl_item and wl_item.get("name") and data.get("name") == norm_code:
                data["name"] = wl_item["name"]
            data = _finalize_fresh(data)
            if not data["is_stale"]:
                db.set_kline_cache(cache_key, data)
                record_data_capability("daily_kline", status="degraded", source=str(data.get("source") or "ths"), adjust="none", effective_date=str(data.get("last_bar_date") or ""), ok_count=1, fail_count=0, detail="降级至同花顺未复权日线，注意口径差异")
                return data
            _record_stale(data)
            errors.append(f"ths: stale({data.get('last_bar_date', '')})")
        except Exception as exc:
            errors.append(f"ths: {exc}")

        # 第 4 级商业备用源：若已配置 Tushare Token 且为 A 股，自动回退拉取日 K
        try:
            from .datasources import fetch_tushare_daily_klines
            ts_data = fetch_tushare_daily_klines(db, norm_code, limit=limit) if allow_tushare else None
            if ts_data and ts_data.get("bars"):
                wl_item = db.get_watchlist_item(norm_code)
                if wl_item and wl_item.get("name"):
                    ts_data["name"] = wl_item["name"]
                ts_data = _finalize_fresh(ts_data)
                if not ts_data["is_stale"]:
                    db.set_kline_cache(cache_key, ts_data)
                    record_data_capability("daily_kline", status="degraded", source=str(ts_data.get("source") or "tushare"), adjust="qfq", effective_date=str(ts_data.get("last_bar_date") or ""), ok_count=1, fail_count=0, detail="回退至 Tushare 备用日线")
                    record_data_capability("tushare", status="ready", source="tushare", effective_date=str(ts_data.get("last_bar_date") or ""), ok_count=1, fail_count=0, detail="Tushare 日线拉取成功")
                    return ts_data
                _record_stale(ts_data)
                errors.append(f"tushare: stale({ts_data.get('last_bar_date', '')})")
        except Exception as exc:
            errors.append(f"tushare: {exc}")

    if stale_candidate is not None:
        if period == "1d":
            record_data_capability("daily_kline", status="degraded", source=str(stale_candidate.get("source") or ""), adjust=_infer_adjust_label(stale_candidate, str(stale_candidate.get("source") or "")), effective_date=str(stale_candidate.get("last_bar_date") or ""), ok_count=0, fail_count=1, detail="仅返回过期日线，暂停信号触发")
        return stale_candidate

    if cached:
        stale_payload, _ = cached
        stale_payload = dict(stale_payload)
        base_src = str(stale_payload.get("source", "cache"))
        stale_payload["source"] = base_src if "旧缓存" in base_src else f"{base_src}(旧缓存)"
        stale_payload["is_stale"] = True
        stale_payload["quote_quality"] = "stale"
        if period == "1d":
            record_data_capability("daily_kline", status="degraded", source=stale_payload["source"], adjust=_infer_adjust_label(stale_payload, base_src), effective_date=str(stale_payload.get("last_bar_date") or ""), ok_count=0, fail_count=1, detail="在线源全部失败，回退旧缓存")
        return stale_payload

    if period == "1d":
        record_data_capability("daily_kline", status="unavailable", ok_count=0, fail_count=1, detail=" | ".join(errors)[:160])
    raise RuntimeError(f"{norm_code} 当前周期行情暂不可用，请切换周期或稍后刷新")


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


def quote_deadline(qf):
    if qf.get("state") != "live":
        return ""
    stamp = datetime.fromisoformat(qf["quote_time"])
    end = stamp.replace(hour=11 if stamp.hour < 12 else 14, minute=30 if stamp.hour < 12 else 57, second=0)
    return min(end, stamp + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")


def fetch_batch_quotes(secids: list[str], timeout: int = 8) -> dict[str, dict[str, Any]]:
    """批量拉取东财实时快照（现价、涨跌幅、成交额、涨跌家数等）。"""
    clean = list(dict.fromkeys(s for s in secids if s))
    if not clean:
        return {}
    joined = ",".join(clean)
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get"
        f"?fltt=2&secids={urllib.parse.quote(joined)}"
        "&fields=f2,f3,f4,f6,f8,f12,f14,f15,f16,f17,f18,f104,f105,f106,f124"
    )
    try:
        payload = _http_get_json(url, timeout=timeout)
    except Exception as exc:
        record_data_capability("realtime_quote", status="unavailable", source="eastmoney", ok_count=0, fail_count=len(clean), detail=str(exc)[:120])
        raise
    rows = ((payload.get("data") or {}).get("diff")) or []
    out: dict[str, dict[str, Any]] = {}
    requested = {s.split(".")[-1] for s in clean}
    duplicates = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        code = str(row.get("f12") or "").strip()
        if code in out:
            duplicates.add(code)
            out[code]["is_stale"] = True
            continue
        if code not in requested:
            continue
        try:
            if int(row["f124"]) <= 0:
                raise ValueError("无源时间")
            stamp = datetime.fromtimestamp(int(row["f124"]), timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            stamp = ""
        for key in ("f2", "f3", "f4", "f6", "f8", "f15", "f16", "f17", "f18", "f104", "f105", "f106"):
            try:
                val = float(row.get(key))
                row[key] = val if math.isfinite(val) else None
            except (ValueError, TypeError, OverflowError):
                row[key] = None
        high_v = float(row["f15"]) if row.get("f15") not in (None, "-") else None
        low_v = float(row["f16"]) if row.get("f16") not in (None, "-") else None
        open_v = float(row["f17"]) if row.get("f17") not in (None, "-") else None
        pre_close_v = float(row["f18"]) if row.get("f18") not in (None, "-") else None
        if pre_close_v is not None and pre_close_v > 0:
            open_pct = round((open_v - pre_close_v) / pre_close_v * 100.0, 2) if (open_v is not None and open_v > 0) else None
            high_pct = round((high_v - pre_close_v) / pre_close_v * 100.0, 2) if (high_v is not None and high_v > 0) else None
            low_pct = round((low_v - pre_close_v) / pre_close_v * 100.0, 2) if (low_v is not None and low_v > 0) else None
        else:
            open_pct = None
            high_pct = None
            low_pct = None
        out[code] = {
            "source": "eastmoney", "market_time": stamp, "price_date": stamp[:10],
            "adjust": "none", "fetched_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            "code": code,
            "name": str(row.get("f14") or code),
            "price": float(row["f2"]) if row.get("f2") not in (None, "-") else None,
            "pct": float(row["f3"]) if row.get("f3") not in (None, "-") else 0.0,
            "chg": float(row["f4"]) if row.get("f4") not in (None, "-") else 0.0,
            "amount": float(row["f6"]) if row.get("f6") not in (None, "-") else 0.0,
            "turnover": float(row["f8"]) if row.get("f8") not in (None, "-") else 0.0,
            "high": high_v,
            "low": low_v,
            "open": open_v,
            "pre_close": pre_close_v,
            "open_pct": open_pct,
            "high_pct": high_pct,
            "low_pct": low_pct,
            "up_count": int(row["f104"]) if row.get("f104") not in (None, "-") else 0,
            "down_count": int(row["f105"]) if row.get("f105") not in (None, "-") else 0,
            "flat_count": int(row["f106"]) if row.get("f106") not in (None, "-") else 0,
        }
    valid = [q for q in out.values() if q["market_time"] and
             evaluate_quote_freshness(q)["state"] in ("live", "closed")]
    dates = sorted({q["price_date"] for q in valid})
    record_data_capability(
        "realtime_quote", status="ready" if len(valid) == len(clean) and len(dates) == 1 else "degraded" if valid else "unavailable",
        source="eastmoney", adjust="none", effective_date=", ".join(dates),
        ok_count=len(valid), fail_count=max(0, len(clean)-len(valid)),
        detail=f"返回 {len(rows)} 行，重复 {len(duplicates)}，有效报价 {len(valid)}/{len(clean)} 只",
    )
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

    from . import radar
    cached = db.get_kline_cache(cache_key)
    if cached and not force_refresh:
        payload, updated_at = cached
        if 0 <= time.time() - updated_at < ttl and radar.current_series(payload, now_cn()):
            return payload

    verified = radar.cached_minute(db, norm_code)
    if verified.get("value") and not verified.get("error") and radar.current_series(verified["value"], now_cn()):
        result = verified["value"]
        db.set_kline_cache(cache_key, result)
        return result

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
            stale["source"] = stale.get("source", "eastmoney")+"(旧缓存)"
            stale["is_stale"] = True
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


# ==================== 分时逐笔成交明细（Tick） ====================

BIG_TICK_AMOUNT_YUAN = 200_000.0
BIG_TICK_VOL_LOTS = 500
_TICKS_CACHE_LOCK = threading.RLock()
_TICKS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_EM_TICKS_COOLDOWN_UNTIL = 0.0
_EM_TICKS_COOLDOWN_SEC = 120.0


def clear_ticks_cache() -> None:
    """清空分时逐笔成交内存缓存与东财冷却（便于测试或手动复位）。"""
    global _EM_TICKS_COOLDOWN_UNTIL
    with _TICKS_CACHE_LOCK:
        _TICKS_CACHE.clear()
        _EM_TICKS_COOLDOWN_UNTIL = 0.0


def _ticks_ttl_sec() -> float:
    """盘中 10 秒 / 休市 300 秒，避免休市期间重复拉取逐笔明细。"""
    return 10.0 if market_open(now_cn()) else 300.0


def _http_get_text(url: str, *, referer: str = "", timeout: int = 6, retries: int = 1) -> str:
    hdrs = dict(HEADERS)
    if referer:
        hdrs["Referer"] = referer
    last_exc: Exception | None = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            for enc in ("utf-8", "gb18030", "gbk"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", errors="replace")
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.15)
    raise last_exc or RuntimeError("HTTP text request failed")


def _summarize_ticks(ticks: list[dict[str, Any]]) -> dict[str, Any]:
    buy_lots = 0
    sell_lots = 0
    neutral_lots = 0
    buy_amt = 0.0
    sell_amt = 0.0
    big_count = 0
    big_buy = 0.0
    big_sell = 0.0
    for t in ticks:
        vol = int(t.get("vol_lots") or 0)
        amt = float(t.get("amount_yuan") or 0.0)
        side = str(t.get("side") or "M").upper()
        if side == "B":
            buy_lots += vol
            buy_amt += amt
        elif side == "S":
            sell_lots += vol
            sell_amt += amt
        else:
            neutral_lots += vol
        if t.get("is_big"):
            big_count += 1
            if side == "B":
                big_buy += amt
            elif side == "S":
                big_sell += amt
    active_lots = buy_lots + sell_lots
    buy_ratio = round(buy_lots / active_lots * 100.0, 1) if active_lots > 0 else 50.0
    return {
        "total_count": len(ticks),
        "buy_lots": buy_lots,
        "sell_lots": sell_lots,
        "neutral_lots": neutral_lots,
        "buy_amount_yuan": round(buy_amt, 2),
        "sell_amount_yuan": round(sell_amt, 2),
        "buy_ratio_pct": buy_ratio,
        "big_count": big_count,
        "big_buy_yuan": round(big_buy, 2),
        "big_sell_yuan": round(big_sell, 2),
        "big_net_yuan": round(big_buy - big_sell, 2),
    }


def _parse_em_ticks(payload: dict[str, Any], code: str, limit: int) -> dict[str, Any]:
    norm_code = normalize_code(code)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not data.get("details"):
        raise RuntimeError(f"东财未返回 {norm_code} 逐笔成交明细")
    etf_flag = is_etf_code(norm_code)
    dec = int(data.get("decimal") or (3 if etf_flag else 2))
    pre_close = float(data.get("prePrice") or 0.0)
    raw_list = data.get("details") or []
    ticks: list[dict[str, Any]] = []
    for row in raw_list:
        parts = str(row).split(",")
        if len(parts) < 5:
            continue
        t_str = parts[0].strip()
        if not t_str:
            continue
        try:
            price = round(float(parts[1]), dec)
            vol_lots = int(round(float(parts[2])))
            deals = int(round(float(parts[3])))
        except (TypeError, ValueError):
            continue
        if price <= 0 or vol_lots < 0:
            continue
        bs_code = parts[4].strip()
        side = "B" if bs_code == "2" else ("S" if bs_code == "1" else "M")
        amount_yuan = round(price * vol_lots * 100.0, 2)
        change = round(price - pre_close, dec) if pre_close > 0 else 0.0
        ticks.append(
            {
                "time": t_str,
                "price": price,
                "change": change,
                "vol_lots": vol_lots,
                "amount_yuan": amount_yuan,
                "deals": max(1, deals),
                "side": side,
                "is_big": (amount_yuan >= BIG_TICK_AMOUNT_YUAN) or (vol_lots >= BIG_TICK_VOL_LOTS),
            }
        )
    if not ticks:
        raise RuntimeError(f"东财返回的 {norm_code} 逐笔明细解析为空")
    # 东财默认按时间升序，取最新 limit 条并按时间倒序展示
    ticks = ticks[-max(1, int(limit)) :]
    ticks.reverse()
    return {
        "code": norm_code,
        "name": str(data.get("name") or "").strip(),
        "is_etf": etf_flag,
        "decimal": dec,
        "pre_close": round(pre_close, dec) if pre_close > 0 else None,
        "trade_date": "",
        "ticks": ticks,
        "source": "eastmoney",
        "source_label": "东方财富",
    }


def _parse_tencent_orderbook(raw_text: str, code: str) -> dict[str, Any] | None:
    """解析腾讯实时快照中的五档盘口与核心日内指标。"""
    m = re.search(r'"([^"]+)"', str(raw_text or ""))
    if not m:
        return None
    p = m.group(1).split("~")
    if len(p) < 39:
        return None

    def _f(idx: int, default: float = 0.0) -> float:
        try:
            v = p[idx] if idx < len(p) else ""
            return float(v) if v not in ("", "-") else default
        except (TypeError, ValueError):
            return default

    def _i(idx: int, default: int = 0) -> int:
        try:
            v = p[idx] if idx < len(p) else ""
            return int(round(float(v))) if v not in ("", "-") else default
        except (TypeError, ValueError):
            return default

    norm_code = normalize_code(code)
    etf_flag = is_etf_code(norm_code)
    dec = 3 if etf_flag else 2
    price = round(_f(3), dec)
    pre_close = round(_f(4), dec)
    if price <= 0 and pre_close <= 0:
        return None

    bids = [
        {"level": f"买{idx + 1}", "price": round(_f(9 + idx * 2), dec), "vol": _i(10 + idx * 2)}
        for idx in range(5)
    ]
    # 卖档按 卖五 -> 卖一 倒序排列，便于盘口自上而下直观展示
    asks = [
        {"level": f"卖{idx + 1}", "price": round(_f(19 + idx * 2), dec), "vol": _i(20 + idx * 2)}
        for idx in range(4, -1, -1)
    ]
    bid_total = sum(x["vol"] for x in bids)
    ask_total = sum(x["vol"] for x in asks)
    weicha = bid_total - ask_total
    weibi_pct = round(weicha / (bid_total + ask_total) * 100.0, 2) if (bid_total + ask_total) > 0 else 0.0

    raw_ts = str(p[30]).strip() if len(p) > 30 else ""
    market_time = (
        f"{raw_ts[:4]}-{raw_ts[4:6]}-{raw_ts[6:8]} {raw_ts[8:10]}:{raw_ts[10:12]}:{raw_ts[12:14]}"
        if len(raw_ts) == 14 and raw_ts.isdigit()
        else raw_ts
    )
    return {
        "code": norm_code,
        "name": str(p[1] or "").strip(),
        "is_etf": etf_flag,
        "decimal": dec,
        "price": price,
        "pre_close": pre_close,
        "open": round(_f(5), dec),
        "high": round(_f(33), dec),
        "low": round(_f(34), dec),
        "change": round(_f(31), dec),
        "pct": round(_f(32), 2),
        "volume_lots": _i(6),
        "outer_vol": _i(7),
        "inner_vol": _i(8),
        "amount_wan": round(_f(37), 2),
        "turnover_pct": round(_f(38), 2),
        "amplitude_pct": round(_f(43), 2) if len(p) > 43 else 0.0,
        "vol_ratio": round(_f(49), 2) if len(p) > 49 else 0.0,
        "market_time": market_time,
        "bids": bids,
        "asks": asks,
        "bid_total": bid_total,
        "ask_total": ask_total,
        "weicha": weicha,
        "weibi_pct": weibi_pct,
        "source": "tencent",
    }


def _fetch_tencent_orderbook(code: str) -> dict[str, Any] | None:
    try:
        tx_sym = tx_symbol_of(normalize_code(code))
        raw = _http_get_text(f"https://qt.gtimg.cn/q={tx_sym}", referer="https://gu.qq.com/", timeout=5)
        return _parse_tencent_orderbook(raw, code)
    except Exception:
        return None


def _fetch_eastmoney_ticks(code: str, limit: int) -> dict[str, Any]:
    norm_code = normalize_code(code)
    safe_limit = max(20, min(int(limit or 120), 300))
    secid = secid_of(norm_code)
    url = (
        "https://push2.eastmoney.com/api/qt/stock/details/get"
        f"?fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55&pos=-{safe_limit}&secid={secid}"
    )
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=3) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return _parse_em_ticks(payload, norm_code, safe_limit)


def _parse_qq_ticks_page(raw_text: str, pre_close: float, dec: int) -> list[dict[str, Any]]:
    m = re.search(r'=\s*\[\s*\d+\s*,\s*"([^"]*)"\s*\]', str(raw_text or ""))
    if not m:
        return []
    body = m.group(1).strip()
    if not body:
        return []
    rows: list[dict[str, Any]] = []
    for seg in body.split("|"):
        parts = seg.split("/")
        if len(parts) < 7:
            continue
        t_str = parts[1].strip()
        if not t_str:
            continue
        try:
            price = round(float(parts[2]), dec)
            change = round(float(parts[3]), dec)
            vol_lots = int(round(float(parts[4])))
            amount_yuan = round(float(parts[5]), 2)
        except (TypeError, ValueError):
            continue
        if price <= 0 or vol_lots < 0:
            continue
        side_raw = parts[6].strip().upper()
        side = side_raw if side_raw in ("B", "S") else "M"
        if pre_close > 0 and change == 0.0:
            change = round(price - pre_close, dec)
        rows.append(
            {
                "time": t_str,
                "price": price,
                "change": change,
                "vol_lots": vol_lots,
                "amount_yuan": amount_yuan,
                "deals": 1,
                "side": side,
                "is_big": (amount_yuan >= BIG_TICK_AMOUNT_YUAN) or (vol_lots >= BIG_TICK_VOL_LOTS),
            }
        )
    return rows


def _fetch_tencent_ticks(code: str, limit: int) -> dict[str, Any]:
    norm_code = normalize_code(code)
    safe_limit = max(20, min(int(limit or 120), 300))
    tx_sym = tx_symbol_of(norm_code)
    etf_flag = is_etf_code(norm_code)
    dec = 3 if etf_flag else 2
    tl_url = f"https://stock.gtimg.cn/data/index.php?appn=detail&action=timeline&c={tx_sym}"
    tl_text = _http_get_text(tl_url, referer="https://gu.qq.com/", timeout=8)
    m = re.search(r'=\s*\[\s*(\d{8})\s*,\s*"([^"]*)"\s*\]', tl_text)
    if not m:
        raise RuntimeError(f"腾讯未返回 {norm_code} 逐笔分页信息")
    raw_date = m.group(1)
    trade_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 else ""
    segs = [s for s in m.group(2).split("|") if s.strip()]
    if not segs:
        raise RuntimeError(f"腾讯 {norm_code} 逐笔时间段为空")

    from concurrent.futures import ThreadPoolExecutor

    last_idx = len(segs) - 1
    page_indices = list(range(last_idx, max(-1, last_idx - 2), -1))

    def _get_page(p: int) -> list[dict[str, Any]]:
        data_url = f"https://stock.gtimg.cn/data/index.php?appn=detail&action=data&c={tx_sym}&p={p}"
        page_text = _http_get_text(data_url, referer="https://gu.qq.com/", timeout=5)
        return _parse_qq_ticks_page(page_text, pre_close=0.0, dec=dec)

    collected: list[dict[str, Any]] = []
    if len(page_indices) == 1:
        collected = _get_page(page_indices[0])
    else:
        with ThreadPoolExecutor(max_workers=len(page_indices)) as ex:
            pages = list(ex.map(_get_page, page_indices))
        # page_indices 是降序 [last, last-1, ...]，拼回升序时间序列
        for rows in reversed(pages):
            if rows:
                collected.extend(rows)
    if not collected:
        raise RuntimeError(f"腾讯未返回 {norm_code} 逐笔成交明细")
    ticks = collected[-safe_limit:]
    ticks.reverse()
    return {
        "code": norm_code,
        "name": "",
        "is_etf": etf_flag,
        "decimal": dec,
        "pre_close": None,
        "trade_date": trade_date,
        "ticks": ticks,
        "source": "tencent",
        "source_label": "腾讯逐笔",
    }


def fetch_stock_ticks(
    db: Database,
    code: str,
    limit: int = 120,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """获取单只 A 股或 ETF 最新分时逐笔成交明细（东财主源 + 腾讯备援）。"""
    norm_code = normalize_code(code)
    safe_limit = max(20, min(int(limit or 120), 300))
    cache_key = f"{norm_code}:{safe_limit}"
    is_open = bool(market_open(now_cn()))
    ttl = 10.0 if is_open else 300.0
    now_ts = time.time()

    cached_entry: tuple[float, dict[str, Any]] | None = None
    with _TICKS_CACHE_LOCK:
        cached_entry = _TICKS_CACHE.get(cache_key)
        if cached_entry and not force_refresh and (now_ts - cached_entry[0]) < ttl:
            hit = dict(cached_entry[1])
            hit["cached"] = True
            hit["ttl_sec"] = int(ttl)
            hit["market_open"] = is_open
            return hit

    from concurrent.futures import ThreadPoolExecutor

    global _EM_TICKS_COOLDOWN_UNTIL
    errors: list[str] = []
    result: dict[str, Any] | None = None

    def _load_ticks() -> dict[str, Any] | None:
        global _EM_TICKS_COOLDOWN_UNTIL
        sources: list[tuple[str, Any]] = []
        if time.monotonic() >= _EM_TICKS_COOLDOWN_UNTIL:
            sources.append(("eastmoney", _fetch_eastmoney_ticks))
        sources.append(("tencent", _fetch_tencent_ticks))
        for src_name, fn in sources:
            try:
                cand = fn(norm_code, safe_limit)
                if cand and cand.get("ticks"):
                    if src_name == "eastmoney":
                        _EM_TICKS_COOLDOWN_UNTIL = 0.0
                    return cand
            except Exception as exc:
                if src_name == "eastmoney":
                    _EM_TICKS_COOLDOWN_UNTIL = time.monotonic() + _EM_TICKS_COOLDOWN_SEC
                errors.append(f"{src_name}: {exc}")
        return None

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_ticks = ex.submit(_load_ticks)
        f_ob = ex.submit(_fetch_tencent_orderbook, norm_code)
        result = f_ticks.result()
        orderbook = f_ob.result()

    if result is None:
        if cached_entry:
            stale = dict(cached_entry[1])
            stale["is_stale"] = True
            stale["cached"] = True
            stale["ttl_sec"] = int(ttl)
            stale["market_open"] = is_open
            stale["source_label"] = f"{stale.get('source_label') or '缓存'}(旧缓存)"
            if orderbook:
                stale["orderbook"] = orderbook
            record_data_capability(
                "stock_ticks",
                status="degraded",
                source=str(stale.get("source") or ""),
                effective_date=str(stale.get("trade_date") or ""),
                ok_count=0,
                fail_count=1,
                detail=" | ".join(errors)[:140],
            )
            return stale
        record_data_capability(
            "stock_ticks",
            status="unavailable",
            ok_count=0,
            fail_count=1,
            detail=" | ".join(errors)[:140],
        )
        raise RuntimeError(f"无法获取 {norm_code} 分时逐笔明细：{'；'.join(errors)[:160]}")

    wl_item = db.get_watchlist_item(norm_code) if hasattr(db, "get_watchlist_item") else None
    if orderbook:
        result["orderbook"] = orderbook
        if (not result.get("name") or result.get("name") == norm_code) and orderbook.get("name"):
            result["name"] = orderbook["name"]
        if not result.get("pre_close") and orderbook.get("pre_close"):
            result["pre_close"] = orderbook["pre_close"]
    if not result.get("name"):
        result["name"] = str((wl_item or {}).get("name") or norm_code)
    result["trade_date"] = str(result.get("trade_date") or now_cn().strftime("%Y-%m-%d"))
    result["summary"] = _summarize_ticks(result["ticks"])
    result["big_threshold_yuan"] = BIG_TICK_AMOUNT_YUAN
    result["big_threshold_lots"] = BIG_TICK_VOL_LOTS
    result["ttl_sec"] = int(ttl)
    result["market_open"] = is_open
    result["cached"] = False
    result["is_stale"] = False
    result["fetched_at"] = now_cn().strftime("%Y-%m-%d %H:%M:%S")

    with _TICKS_CACHE_LOCK:
        _TICKS_CACHE[cache_key] = (now_ts, dict(result))

    status = "ready" if result.get("source") == "eastmoney" else "degraded"
    record_data_capability(
        "stock_ticks",
        status=status,
        source=str(result.get("source") or ""),
        effective_date=str(result.get("trade_date") or ""),
        ok_count=1,
        fail_count=0,
        detail=f"{norm_code} 逐笔 {len(result['ticks'])} 条（{result.get('source_label')}）",
    )
    return result
