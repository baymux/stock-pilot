# -*- coding: utf-8 -*-
from __future__ import annotations

"""ETF 每日份额规模与 PCF 申赎篮子重合度模块（Stock Pilot v1.9.3）。

参考 simonlin1212/a-stock-data (Apache-2.0) 公开接口形态，纯 Python 标准库实现。
口径与风险声明：
  1. 份额单位保留原始「万份」，且明确提示：份额增减 ≠ 资金净流入/净申购金额。
  2. 上交所（SH）与深交所（SZ）按各自真实日期与分页完整性分别返回，日期不一致时绝不强行合并成全市场口径。
  3. 无论上交所还是深交所，请求指定历史日期若与实得数据日期不符，一律拒绝返回且不写入目标日缓存（E12 / E13）。
  4. PCF 使用真实交易所公开路径，同时兼容上交所（InstrumentID / Quantity / SubstitutionFlag / SubstitutionCashAmount）
     与深交所（UnderlyingSecurityID / ComponentShare / SubstituteFlag / CreationCashSubstitute / RedemptionCashSubstitute）。
  5. 重合度严格校验权重范围（非负、有限、单只 <= 100、总和 <= 105、无重复），跨日比较显式标 warning 并默认不计算权重重合（E14 / E16）。
"""

import json
import math
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

from .config import normalize_code
from .db import Database
from .market import record_data_capability

_SSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.sse.com.cn/",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}

_SZSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.szse.cn/",
}

_CASH_PLACEHOLDER_CODES = {"159900", "519900", "000000", "511999"}


def _http_get_text(url: str, headers: dict[str, str], timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def _safe_float(val: Any) -> float | None:
    if val in (None, "", "-", "--"):
        return None
    try:
        v = float(str(val).replace(",", "").strip())
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _norm_date(raw: Any) -> str:
    s = str(raw or "").strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m2 = re.search(r"(\d{4})(\d{2})(\d{2})", s)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
    return ""


def _strip_html(val: Any) -> str:
    return re.sub(r"<[^>]+>", "", str(val or "")).strip()


def fetch_etf_shares_sh(
    db: Database,
    trade_date: str | None = None,
    *,
    page_size: int = 300,
    max_pages: int = 20,
) -> dict[str, Any]:
    """分页查询上交所公开 ETF 每日份额规模（单位：万份；严格校验请求日期与实得日期一致性）。"""
    req_d = _norm_date(trade_date) if trade_date else ""
    ck = f"etf_shares:sh:v2:{req_d or 'latest'}"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 1800):
        c_res = cached[0]
        if isinstance(c_res, dict) and c_res.get("ok") and (not req_d or c_res.get("trade_date") == req_d):
            return c_res

    ps = max(50, min(500, int(page_size)))
    items_by_code: dict[str, dict[str, Any]] = {}
    actual_dates: set[str] = set()
    page_count = 1
    declared_total = 0
    pages_fetched = 0
    missing_date_count = 0
    try:
        page = 1
        while page <= page_count:
            if page > max_pages:
                break
            params = {
                "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                "isPagination": "true",
                "pageHelp.pageSize": str(ps),
                "pageHelp.pageNo": str(page),
                "pageHelp.beginPage": str(page),
                "pageHelp.cacheSize": "1",
                "pageHelp.endPage": str(page),
            }
            if req_d:
                params["STAT_DATE"] = req_d
            url = "https://query.sse.com.cn/commonQuery.do?" + urllib.parse.urlencode(params)
            payload = json.loads(_http_get_text(url, _SSE_HEADERS, timeout=8))
            rows = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                return {
                    "ok": False,
                    "exchange": "SH",
                    "requested_date": req_d,
                    "trade_date": "",
                    "unit": "万份",
                    "data_kind": "confirmed_official",
                    "items": [],
                    "error": f"上交所 ETF 份额第 {page} 页响应缺少 result 列表",
                    "source": "sse",
                }
            ph = payload.get("pageHelp") if isinstance(payload.get("pageHelp"), dict) else {}
            page_total = int(ph.get("total") or 0)
            page_pages = int(ph.get("pageCount") or 0)
            if page == 1:
                declared_total = int(page_total or len(rows))
                page_count = max(1, int(page_pages or math.ceil(max(1, declared_total) / float(ps))))
            else:
                # G12：后续页声明总数/总页数发生漂移时立即拒收，避免残缺批次被误判 complete
                drift_total = bool(page_total > 0 and declared_total > 0 and page_total != declared_total)
                drift_pages = bool(page_pages > 0 and page_count > 0 and page_pages != page_count)
                if drift_total or drift_pages:
                    return {
                        "ok": False,
                        "exchange": "SH",
                        "requested_date": req_d,
                        "trade_date": "",
                        "unit": "万份",
                        "data_kind": "confirmed_official",
                        "complete": False,
                        "items": [],
                        "error": (
                            f"上交所 ETF 份额分页中途总数发生变化（第 1 页 {declared_total}条/{page_count}页，"
                            f"第 {page} 页 {page_total}条/{page_pages}页），已拒收且未缓存"
                        ),
                        "source": "sse",
                    }
            for r in rows:
                if not isinstance(r, dict):
                    continue
                code = normalize_code(str(r.get("SEC_CODE") or ""))
                if not code:
                    continue
                sd = _norm_date(r.get("STAT_DATE"))
                if not sd:
                    missing_date_count += 1
                    continue
                actual_dates.add(sd)
                # E12：请求指定日期但返回了不同日期记录，立即拒绝且不缓存
                if req_d and sd != req_d:
                    return {
                        "ok": False,
                        "exchange": "SH",
                        "requested_date": req_d,
                        "trade_date": sd,
                        "unit": "万份",
                        "data_kind": "confirmed_official",
                        "items": [],
                        "error": f"上交所返回日期（{sd}）与请求日期（{req_d}）不一致，已拒绝返回及缓存",
                        "source": "sse",
                    }
                shares = _safe_float(r.get("TOT_VOL"))
                if shares is None:
                    continue
                items_by_code[code] = {
                    "code": code,
                    "name": str(r.get("SEC_NAME") or code).strip(),
                    "shares_wan": round(shares, 2),
                    "trade_date": sd,
                    "exchange": "SH",
                    "data_kind": "confirmed_official",
                }
            pages_fetched = page
            if not rows:
                break
            page += 1

        # F15：严禁在行记录缺失 STAT_DATE 时拿请求日期补齐冒充
        if missing_date_count > 0 or (req_d and not actual_dates):
            return {
                "ok": False,
                "exchange": "SH",
                "requested_date": req_d,
                "trade_date": sorted(actual_dates)[-1] if actual_dates else "",
                "unit": "万份",
                "data_kind": "confirmed_official",
                "complete": False,
                "missing_date_count": missing_date_count,
                "items": [],
                "error": f"上交所 ETF 份额有 {missing_date_count} 条记录缺少 STAT_DATE，拒绝用请求日期补齐及缓存",
                "source": "sse",
            }
        if not items_by_code:
            return {
                "ok": False,
                "exchange": "SH",
                "requested_date": req_d,
                "trade_date": "",
                "unit": "万份",
                "data_kind": "confirmed_official",
                "items": [],
                "error": "上交所未返回指定日期的 ETF 份额数据",
                "source": "sse",
            }
        # G11：分页混杂多个 STAT_DATE 时一律拒收（不再返回 ok=True, complete=True）
        if len(actual_dates) > 1:
            return {
                "ok": False,
                "exchange": "SH",
                "requested_date": req_d,
                "trade_date": "",
                "mixed_dates": True,
                "unit": "万份",
                "data_kind": "confirmed_official",
                "complete": False,
                "items": [],
                "error": f"上交所 ETF 份额分页混杂多个统计日期（{', '.join(sorted(actual_dates))}），已拒收且未缓存",
                "source": "sse",
            }
        actual_date = sorted(actual_dates)[-1] if actual_dates else ""
        complete = bool(actual_date) and (pages_fetched >= page_count) and (len(items_by_code) >= declared_total if declared_total > 0 else True)
        items = sorted(items_by_code.values(), key=lambda x: -float(x["shares_wan"]))
        res = {
            "ok": True,
            "exchange": "SH",
            "trade_date": actual_date,
            "mixed_dates": len(actual_dates) > 1,
            "unit": "万份",
            "data_kind": "confirmed_official",
            "declared_total": declared_total,
            "count": len(items),
            "pages_fetched": pages_fetched,
            "pages_expected": page_count,
            "complete": complete,
            "items": items,
            "error": "",
            "source": "sse",
            "note": (
                "仅反映上交所公开 ETF 份额规模（单位：万份），份额增减不等同于资金净流入/净申购。"
                + ("" if complete else f"（提示：当前仅加载 {len(items)}/{declared_total} 条，未拉全）")
            ),
        }
        if complete and not res["mixed_dates"]:
            db.set_kline_cache(ck, res)
        return res
    except Exception as exc:
        return {
            "ok": False,
            "exchange": "SH",
            "requested_date": req_d,
            "trade_date": "",
            "unit": "万份",
            "data_kind": "confirmed_official",
            "items": [],
            "error": f"上交所 ETF 份额查询失败：{exc}",
            "source": "sse",
        }


def fetch_etf_shares_sz(
    db: Database,
    trade_date: str | None = None,
    *,
    max_pages: int = 50,
) -> dict[str, Any]:
    """查询深交所公开 ETF 份额快照（单位：万份；修复中文名称解析并支持分页与严格日期校验）。"""
    req_d = _norm_date(trade_date) if trade_date else ""
    ck = "etf_shares:sz:v2:latest"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 1800):
        res_cached = dict(cached[0])
        if req_d and res_cached.get("trade_date") and res_cached["trade_date"] != req_d:
            return {
                "ok": False,
                "exchange": "SZ",
                "requested_date": req_d,
                "trade_date": res_cached["trade_date"],
                "unit": "万份",
                "data_kind": "latest_snapshot",
                "items": [],
                "error": f"深交所仅提供最新快照（{res_cached['trade_date']}），不能用它冒充历史日期 {req_d}",
                "source": "szse",
            }
        return res_cached

    # 使用深交所基金列表（CATALOGID=1105&selectJjlb=ETF，每页 20 条，含完整中文名与规模）
    items_by_code: dict[str, dict[str, Any]] = {}
    snap_date = ""
    declared_total = 0
    page_count = 1
    pages_fetched = 0
    try:
        page = 1
        while page <= page_count and page <= max_pages:
            url = (
                "https://www.szse.cn/api/report/ShowReport/data"
                f"?SHOWTYPE=JSON&CATALOGID=1105&TABKEY=tab1&selectJjlb=ETF&PAGENO={page}"
            )
            payload = json.loads(_http_get_text(url, _SZSE_HEADERS, timeout=8))
            block = payload[0] if (isinstance(payload, list) and payload and isinstance(payload[0], dict)) else None
            if not block or not isinstance(block.get("data"), list):
                # 回退 1945 报表第一页
                if page == 1:
                    url_fb = "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1945&TABKEY=tab1&PAGENO=1"
                    payload = json.loads(_http_get_text(url_fb, _SZSE_HEADERS, timeout=8))
                    block = payload[0] if (isinstance(payload, list) and payload and isinstance(payload[0], dict)) else None
                if not block or not isinstance(block.get("data"), list):
                    return {
                        "ok": False,
                        "exchange": "SZ",
                        "requested_date": req_d,
                        "trade_date": "",
                        "unit": "万份",
                        "data_kind": "latest_snapshot",
                        "items": [],
                        "error": "深交所基金规模接口响应结构异常",
                        "source": "szse",
                    }
            meta = block.get("metadata") if isinstance(block.get("metadata"), dict) else {}
            subname = str(meta.get("subname") or meta.get("title") or "")
            page_date = _norm_date(subname) or _norm_date(meta.get("date") or "")
            page_total = int(meta.get("recordcount") or 0)
            page_pages = int(meta.get("pagecount") or 0)
            if page == 1:
                snap_date = page_date
                if req_d and (not snap_date or snap_date != req_d):
                    return {
                        "ok": False,
                        "exchange": "SZ",
                        "requested_date": req_d,
                        "trade_date": snap_date,
                        "unit": "万份",
                        "data_kind": "latest_snapshot",
                        "complete": False,
                        "items": [],
                        "error": f"深交所仅提供最新快照（{snap_date or '日期缺失'}），不能用它冒充历史日期 {req_d}",
                        "source": "szse",
                    }
                declared_total = page_total or len(block["data"])
                page_count = max(1, page_pages or 1)
            else:
                # G14：后续页缺少日期/总数/页数元数据时无法确认快照一致性，立即拒收且不缓存
                if (snap_date and not page_date) or page_total <= 0 or page_pages <= 0:
                    return {
                        "ok": False,
                        "exchange": "SZ",
                        "requested_date": req_d,
                        "trade_date": "",
                        "unit": "万份",
                        "data_kind": "latest_snapshot",
                        "complete": False,
                        "items": [],
                        "error": f"深交所第 {page} 页缺少分页日期或总数元数据，无法确认快照一致性，已放弃本批次且未覆盖缓存",
                        "source": "szse",
                    }
                # F12：分页中途快照日期/总数/页数发生漂移时立即拒收，绝不混日标记 complete 或覆盖缓存
                drift_date = bool(page_date and snap_date and page_date != snap_date)
                drift_total = bool(page_total > 0 and declared_total > 0 and page_total != declared_total)
                drift_pages = bool(page_pages > 0 and page_count > 0 and page_pages != page_count)
                if drift_date or drift_total or drift_pages:
                    return {
                        "ok": False,
                        "exchange": "SZ",
                        "requested_date": req_d,
                        "trade_date": "",
                        "unit": "万份",
                        "data_kind": "latest_snapshot",
                        "complete": False,
                        "items": [],
                        "error": (
                            f"深交所分页中途快照发生变化（第 1 页 {snap_date or '未知'}/{declared_total}条/{page_count}页，"
                            f"第 {page} 页 {page_date or '未知'}/{page_total}条/{page_pages}页），已放弃本批次且未覆盖缓存"
                        ),
                        "source": "szse",
                    }
            rows = block["data"]
            if not rows:
                break
            for r in rows:
                if not isinstance(r, dict):
                    continue
                raw_code = str(r.get("sys_key") or r.get("jjdm") or r.get("zqdm") or "")
                m_code = re.search(r"(\d{6})", raw_code)
                if not m_code:
                    continue
                code = m_code.group(1)
                raw_name = _strip_html(r.get("jjjcurl") or r.get("jjjc") or r.get("zqjc") or "")
                shares = _safe_float(r.get("dqgm") or r.get("jjgm") or r.get("fe"))
                if shares is None:
                    continue
                items_by_code[code] = {
                    "code": code,
                    "name": raw_name or code,
                    "shares_wan": round(shares, 2),
                    "trade_date": snap_date,
                    "exchange": "SZ",
                    "data_kind": "latest_snapshot",
                }
            pages_fetched = page
            page += 1

        if not items_by_code:
            return {
                "ok": False,
                "exchange": "SZ",
                "requested_date": req_d,
                "trade_date": snap_date,
                "unit": "万份",
                "data_kind": "latest_snapshot",
                "items": [],
                "error": "深交所基金规模列表为空",
                "source": "szse",
            }
        complete = (pages_fetched >= page_count) and (len(items_by_code) >= declared_total if declared_total > 0 else True)
        items = sorted(items_by_code.values(), key=lambda x: -float(x["shares_wan"]))
        res = {
            "ok": True,
            "exchange": "SZ",
            "trade_date": snap_date,
            "unit": "万份",
            "data_kind": "latest_snapshot",
            "declared_total": declared_total,
            "count": len(items),
            "pages_fetched": pages_fetched,
            "pages_expected": page_count,
            "complete": complete,
            "items": items,
            "error": "",
            "source": "szse",
            "note": (
                "深交所公开报表仅提供最新快照，份额增减不等同于资金净流入/净申购。"
                + ("" if complete else f"（提示：受分页预算限制，当前仅搜索已加载 {len(items)}/{declared_total} 条）")
            ),
        }
        if complete:
            db.set_kline_cache(ck, res)
        return res
    except Exception as exc:
        return {
            "ok": False,
            "exchange": "SZ",
            "requested_date": req_d,
            "trade_date": "",
            "unit": "万份",
            "data_kind": "latest_snapshot",
            "items": [],
            "error": f"深交所 ETF 份额查询失败：{exc}",
            "source": "szse",
        }


def fetch_etf_shares_overview(db: Database, trade_date: str | None = None, query: str = "") -> dict[str, Any]:
    """分交易所返回 ETF 份额规模，绝不把日期不同的沪深数据拼成同一全市场口径。"""
    sh = fetch_etf_shares_sh(db, trade_date=trade_date)
    sz = fetch_etf_shares_sz(db, trade_date=trade_date)
    q = str(query or "").strip().upper()
    if q:
        sh_matched = [x for x in (sh.get("items") or []) if q in x["code"] or q in x["name"].upper()]
        sz_matched = [x for x in (sz.get("items") or []) if q in x["code"] or q in x["name"].upper()]
        sh = {**sh, "matched_count": len(sh_matched), "items": sh_matched[:60]}
        sz = {**sz, "matched_count": len(sz_matched), "items": sz_matched[:60]}
    else:
        sh = {**sh, "matched_count": len(sh.get("items") or []), "items": (sh.get("items") or [])[:40]}
        sz = {**sz, "matched_count": len(sz.get("items") or []), "items": (sz.get("items") or [])[:40]}
    d_sh = str(sh.get("trade_date") or "")
    d_sz = str(sz.get("trade_date") or "")
    dates_aligned = bool(sh.get("ok") and sz.get("ok") and d_sh and d_sz and d_sh == d_sz)
    sh_ok = bool(sh.get("ok"))
    sz_ok = bool(sz.get("ok"))
    record_data_capability(
        "etf_shares",
        status="ready" if (sh_ok and sz_ok) else ("degraded" if (sh_ok or sz_ok) else "unavailable"),
        source="sse+szse",
        effective_date=f"SH:{d_sh or '—'}/SZ:{d_sz or '—'}",
        ok_count=(1 if sh_ok else 0) + (1 if sz_ok else 0),
        fail_count=(0 if sh_ok else 1) + (0 if sz_ok else 1),
        detail=("沪深日期一致" if dates_aligned else f"沪深日期分开展示（SH {d_sh or '—'} / SZ {d_sz or '—'}）"),
    )
    return {
        "ok": bool(sh.get("ok") or sz.get("ok")),
        "dates_aligned": dates_aligned,
        "alignment_note": (
            f"沪深数据日期一致：{d_sh}"
            if dates_aligned
            else f"沪深日期不一致或部分缺失（上交所：{d_sh or '未知'} / 深交所：{d_sz or '未知'}），已严格分开展示，未合并计算。"
        ),
        "unit": "万份",
        "sh": sh,
        "sz": sz,
        "disclaimer": "ETF 份额规模仅表示场内总份额，不等同于资金净流入/净申购金额。",
    }


def _is_cash_placeholder(code: str, name: str) -> bool:
    c = str(code or "").strip()
    nm = str(name or "")
    if c in _CASH_PLACEHOLDER_CODES:
        return True
    if not re.fullmatch(r"\d{6}", c):
        return True
    if "现金" in nm or "替代" in nm:
        return True
    return False


def parse_pcf_xml(
    xml_text: str,
    etf_code: str,
    *,
    require_identity: bool = False,
    require_date: bool = False,
) -> dict[str, Any]:
    """解析上交所（InstrumentID）与深交所（UnderlyingSecurityID）标准 PCF XML 申赎清单。"""
    root = ET.fromstring(xml_text.strip())
    want_code = normalize_code(etf_code)

    def _strip_tag(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    meta: dict[str, str] = {}
    constituents: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    cash_excluded = 0
    raw_component_count = 0

    for elem in root.iter():
        t = _strip_tag(elem.tag)
        if t in (
            "TradingDay",
            "PreTradingDay",
            "CreationRedemptionUnit",
            "FundID",
            "FundID1",
            "FundInstrumentID",
            "SecurityID",
            "Symbol",
            "RecordNumber",
            "TotalRecordNum",
        ):
            txt = (elem.text or "").strip()
            if txt and t not in meta:
                meta[t] = txt
        if t == "Component":
            raw_component_count += 1
            fields: dict[str, str] = {}
            for ch in elem:
                fields[_strip_tag(ch.tag)] = (ch.text or "").strip()
            # 上交所 XML 中 UnderlyingSecurityID 为市场编号（如 102），真实 6 位股票代码在 InstrumentID；
            # 深交所 XML 中真实 6 位代码在 UnderlyingSecurityID。
            cand_inst = normalize_code(fields.get("InstrumentID") or "")
            cand_under = normalize_code(fields.get("UnderlyingSecurityID") or "")
            if re.fullmatch(r"\d{6}", cand_inst):
                sec_id = cand_inst
            elif re.fullmatch(r"\d{6}", cand_under):
                sec_id = cand_under
            else:
                sec_id = cand_inst or cand_under
            sec_nm = (fields.get("UnderlyingSymbol") or fields.get("InstrumentName") or sec_id).strip()
            if _is_cash_placeholder(sec_id, sec_nm):
                cash_excluded += 1
                continue
            if sec_id in seen_codes:
                # G15：非现金占位股票代码重复出现时拒收，避免用重复行凑满 RecordNumber
                raise ValueError(f"PCF XML 存在重复股票成份代码：{sec_id}")
            seen_codes.add(sec_id)
            qty = _safe_float(fields.get("ComponentShare") or fields.get("Quantity")) or 0.0
            sub_flag = str(fields.get("SubstituteFlag") or fields.get("SubstitutionFlag") or "")
            create_cash = _safe_float(fields.get("CreationCashSubstitute") or fields.get("SubstitutionCashAmount"))
            redeem_cash = _safe_float(fields.get("RedemptionCashSubstitute"))
            weight = _safe_float(fields.get("Weight") or fields.get("WeightPct"))
            constituents.append(
                {
                    "code": sec_id,
                    "name": sec_nm,
                    "quantity": int(qty) if qty.is_integer() else round(qty, 2),
                    "substitute_flag": sub_flag,
                    "creation_cash_substitute": create_cash,
                    "redemption_cash_substitute": redeem_cash,
                    "weight_pct": round(weight, 4) if weight is not None else None,
                }
            )

    file_fund_id = normalize_code(meta.get("FundInstrumentID") or meta.get("SecurityID") or meta.get("FundID") or meta.get("FundID1") or "")
    if file_fund_id and file_fund_id != want_code:
        raise ValueError(f"PCF 文件基金代码（{file_fund_id}）与请求代码（{want_code}）不匹配")
    if require_identity and not file_fund_id:
        raise ValueError("PCF XML 缺少基金代码标识，无法核验标的身份")
    parsed_trade_date = _norm_date(meta.get("TradingDay") or "")
    if require_date and not parsed_trade_date:
        raise ValueError("PCF XML 缺少有效交易日期，无法核验清单时效")
    # F13：校核交易所声明的记录总数（RecordNumber / TotalRecordNum），防截断文件被当成完整篮子
    declared_raw = meta.get("RecordNumber") or meta.get("TotalRecordNum") or ""
    if declared_raw:
        try:
            declared_n = int(float(declared_raw))
        except Exception:
            raise ValueError(f"PCF XML 声明记录数非法：{declared_raw}")
        if declared_n > 0 and raw_component_count != declared_n:
            raise ValueError(
                f"PCF XML 疑似截断：声明 {declared_n} 条记录，实际仅解析到 {raw_component_count} 条"
            )
    if not constituents:
        raise ValueError("PCF XML 中未解析到有效股票成份（剔除现金占位行后为空）")

    return {
        "code": want_code,
        "trade_date": parsed_trade_date,
        "creation_unit": meta.get("CreationRedemptionUnit") or "",
        "constituent_count": len(constituents),
        "cash_placeholder_excluded": cash_excluded,
        "constituents": constituents,
        "data_kind": "pcf_creation_redemption_basket",
        "disclaimer": "此数据为 ETF 申购赎回清单（PCF 篮子），用于分析成份股重合度，不等同于基金实时持仓或实时净值（IOPV/NAV）。",
    }


def parse_pcf_json(
    payload: dict[str, Any],
    etf_code: str,
    *,
    require_identity: bool = False,
    require_date: bool = False,
) -> dict[str, Any]:
    """解析 JSON 形态 PCF 申赎清单（含 F19/G16/G24 基金代码与日期校验）。"""
    want_code = normalize_code(etf_code)
    raw_fc = payload.get("code") or payload.get("FundInstrumentID") or payload.get("SecurityID") or payload.get("FundID") or ""
    file_code = normalize_code(str(raw_fc))
    if file_code and file_code != want_code:
        raise ValueError(f"PCF JSON 基金代码（{file_code}）与请求代码（{want_code}）不匹配")
    if require_identity and not file_code:
        raise ValueError("PCF JSON 缺少基金代码标识，无法核验标的身份")
    parsed_trade_date = _norm_date(payload.get("trade_date") or "")
    if require_date and not parsed_trade_date:
        raise ValueError("PCF JSON 缺少有效交易日期，无法核验清单时效")
    rows = payload.get("constituents") or payload.get("components") or (
        ((payload.get("data") or {}).get("list")) if isinstance(payload.get("data"), dict) else None
    )
    if not isinstance(rows, list):
        raise ValueError("PCF JSON 缺少成份列表")
    constituents: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    cash_excluded = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        sec_id = normalize_code(str(r.get("code") or r.get("UnderlyingSecurityID") or r.get("InstrumentID") or r.get("SECURITY_CODE") or ""))
        sec_nm = str(r.get("name") or r.get("UnderlyingSymbol") or r.get("InstrumentName") or r.get("SECURITY_NAME_ABBR") or sec_id).strip()
        if _is_cash_placeholder(sec_id, sec_nm):
            cash_excluded += 1
            continue
        if sec_id in seen_codes:
            raise ValueError(f"PCF JSON 存在重复股票成份代码：{sec_id}")
        seen_codes.add(sec_id)
        qty = _safe_float(r.get("quantity") if "quantity" in r else (r.get("ComponentShare") or r.get("Quantity"))) or 0.0
        sub_flag = str(r.get("substitute_flag") if "substitute_flag" in r else (r.get("SubstituteFlag") or r.get("SubstitutionFlag") or ""))
        weight = _safe_float(r.get("weight_pct") if "weight_pct" in r else r.get("Weight"))
        constituents.append(
            {
                "code": sec_id,
                "name": sec_nm,
                "quantity": int(qty) if float(qty).is_integer() else round(float(qty), 2),
                "substitute_flag": sub_flag,
                "weight_pct": round(weight, 4) if weight is not None else None,
            }
        )
    if not constituents:
        raise ValueError("PCF JSON 中未解析到有效股票成份")
    return {
        "code": want_code,
        "trade_date": parsed_trade_date,
        "creation_unit": str(payload.get("creation_unit") or ""),
        "constituent_count": len(constituents),
        "cash_placeholder_excluded": cash_excluded,
        "constituents": constituents,
        "data_kind": "pcf_creation_redemption_basket",
        "disclaimer": "此数据为 ETF 申购赎回清单（PCF 篮子），用于分析成份股重合度，不等同于基金实时持仓或实时净值（IOPV/NAV）。",
    }


def fetch_etf_pcf(db: Database, code: str, *, trade_date: str | None = None) -> dict[str, Any]:
    """获取单只 ETF 的最新公开申赎清单（PCF 篮子），使用真实交易所路径并严格校验实得日期（E13）。"""
    c = normalize_code(code)
    if not c or len(c) != 6:
        return {"ok": False, "code": c, "error": "请输入有效的 6 位 ETF 代码"}
    req_d = _norm_date(trade_date) if trade_date else ""
    d_str = req_d or datetime.now().strftime("%Y-%m-%d")
    d_compact = d_str.replace("-", "")
    # F24：未显式传 trade_date 时同样命中当日已成功缓存的 PCF 篮子，避免重复外网请求
    ck_check = f"etf_pcf:v2:{c}:{req_d}" if req_d else f"etf_pcf:latest:v2:{c}:{d_str}"
    cached = db.get_kline_cache(ck_check)
    if cached and (time.time() - cached[1] < 6 * 3600):
        c_res = cached[0]
        if isinstance(c_res, dict) and c_res.get("ok") and (not req_d or c_res.get("trade_date") == req_d):
            return c_res

    errors: list[str] = []
    if c.startswith(("15", "16")):
        # 深交所官方公开 PCF XML 下载路径（ETFDown/pcf_{code}_{YYYYMMDD}.xml）
        urls = [
            f"https://reportdocs.static.szse.cn/files/text/ETFDown/pcf_{c}_{d_compact}.xml",
        ]
        headers = _SZSE_HEADERS
        src_name = "szse_pcf"
    else:
        # 上交所官方公开 PCF XML 下载路径（downloadETF2Bulletin.do）
        urls = [
            f"https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do?fundCode={c}",
        ]
        headers = _SSE_HEADERS
        src_name = "sse_pcf"

    for url in urls:
        try:
            text = _http_get_text(url, headers, timeout=10).strip()
            if text.startswith("<"):
                parsed = parse_pcf_xml(text, c, require_identity=True, require_date=True)
            elif text.startswith("{"):
                parsed = parse_pcf_json(json.loads(text), c, require_identity=True, require_date=True)
            else:
                errors.append(f"{url}: 非 XML/JSON 内容")
                continue

            got_date = str(parsed.get("trade_date") or "")
            if not got_date:
                errors.append(f"{url}: PCF 缺少有效交易日期")
                continue
            # E13：请求了指定历史日期但收到其他日期文件，严格拒答且不写入请求日缓存
            if req_d and got_date != req_d:
                return {
                    "ok": False,
                    "code": c,
                    "requested_date": req_d,
                    "trade_date": got_date,
                    "data_kind": "pcf_creation_redemption_basket",
                    "error": f"PCF 文件日期（{got_date or '未知'}）与请求日期（{req_d}）不一致，已拒绝返回及缓存",
                    "disclaimer": "此接口仅查询申购赎回清单（PCF 篮子），不会用其他日期文件冒充历史清单。",
                }

            res = {"ok": True, "source": src_name, **parsed}
            cache_date = got_date
            db.set_kline_cache(f"etf_pcf:v2:{c}:{cache_date}", res)
            if not req_d:
                db.set_kline_cache(f"etf_pcf:latest:v2:{c}:{d_str}", res)
            record_data_capability(
                "etf_pcf",
                status="ready",
                source=src_name,
                effective_date=got_date,
                ok_count=len(parsed.get("constituents") or []),
                fail_count=0,
                detail=f"{c} PCF 成份 {len(parsed.get('constituents') or [])} 只",
            )
            return res
        except Exception as exc:
            errors.append(f"{url}: {exc}")

    record_data_capability(
        "etf_pcf",
        status="unavailable",
        effective_date=req_d or d_str,
        ok_count=0,
        fail_count=1,
        detail=f"{c} PCF 暂不可用",
    )
    return {
        "ok": False,
        "code": c,
        "data_kind": "pcf_creation_redemption_basket",
        "error": f"未能获取到 {c} 的公开 PCF 申赎清单（{' | '.join(errors[:2])}）",
        "disclaimer": "此接口仅查询申购赎回清单（PCF 篮子），不会用旧数据或持仓季报冒充。",
    }


def _validate_basket_weights(items: list[dict[str, Any]]) -> tuple[bool, str]:
    """校验单篮子权重是否合法：完整存在、非负有限、单项 <= 100、无重复代码、总和 <= 100.5%（F11）。"""
    if not items:
        return False, "篮子为空"
    seen: set[str] = set()
    total_w = 0.0
    for x in items:
        c = normalize_code(str(x.get("code") or ""))
        if not c or c in seen:
            return False, "存在缺失或重复成份代码"
        seen.add(c)
        w = x.get("weight_pct")
        if w is None:
            return False, "交易所 PCF 篮子未提供完整成份权重，仅统计成份股数量重合度"
        try:
            wf = float(w)
        except Exception:
            return False, "存在非法权重值"
        if not math.isfinite(wf) or wf < 0 or wf > 100.0:
            return False, f"成份 {c} 权重超出合法范围（{wf}%）"
        total_w += wf
    if total_w > 100.5:
        return False, f"篮子权重总和异常超限（{total_w:.2f}% > 100.5%），已拒算权重重合度"
    return True, ""


def calc_etf_basket_overlap(
    pcf_a: dict[str, Any],
    pcf_b: dict[str, Any],
    *,
    allow_cross_day_weights: bool = False,
) -> dict[str, Any]:
    """计算两只股票 ETF 申赎篮子的成份股重合度与权重重合度（含 E14 权重合法性与 E16 跨日校验）。"""
    list_a = pcf_a.get("constituents") or []
    list_b = pcf_b.get("constituents") or []
    map_a = {normalize_code(str(x["code"])): x for x in list_a if normalize_code(str(x.get("code") or ""))}
    map_b = {normalize_code(str(x["code"])): x for x in list_b if normalize_code(str(x.get("code") or ""))}

    codes_a = set(map_a.keys())
    codes_b = set(map_b.keys())
    shared = sorted(codes_a & codes_b)
    union = codes_a | codes_b
    min_sz = min(len(codes_a), len(codes_b))

    jaccard_pct = round(len(shared) / len(union) * 100.0, 2) if union else 0.0
    overlap_min_pct = round(len(shared) / min_sz * 100.0, 2) if min_sz > 0 else 0.0

    date_a = str(pcf_a.get("trade_date") or "")
    date_b = str(pcf_b.get("trade_date") or "")
    dates_aligned = bool(date_a and date_b and date_a == date_b)
    warning = ""
    if not dates_aligned:
        warning = f"跨日比较警告：A 篮子日期为 {date_a or '未知'}，B 篮子日期为 {date_b or '未知'}，请勿直接视作同日口径。"

    weight_overlap_pct: float | None = None
    weight_note = ""
    if not dates_aligned and not allow_cross_day_weights:
        weight_note = "两篮子日期不一致，已默认关闭跨日权重重合度计算"
    else:
        ok_wa, msg_wa = _validate_basket_weights(list_a)
        ok_wb, msg_wb = _validate_basket_weights(list_b)
        if ok_wa and ok_wb:
            w_ov = sum(min(float(map_a[c]["weight_pct"]), float(map_b[c]["weight_pct"])) for c in shared)
            if w_ov > 100.0 + 1e-6:
                weight_overlap_pct = None
                weight_note = f"权重重合度异常超过 100%（{w_ov:.2f}%），已拒算（请核查上游权重口径）"
            else:
                weight_overlap_pct = round(w_ov, 2)
        else:
            weight_note = msg_wa if not ok_wa else msg_wb

    shared_rows: list[dict[str, Any]] = []
    for c in shared:
        xa = map_a[c]
        xb = map_b[c]
        wa = xa.get("weight_pct")
        wb = xb.get("weight_pct")
        shared_rows.append(
            {
                "code": c,
                "name": str(xa.get("name") or xb.get("name") or c),
                "weight_a": wa,
                "weight_b": wb,
                "qty_a": xa.get("quantity"),
                "qty_b": xb.get("quantity"),
                "sub_flag_a": xa.get("substitute_flag") or "",
                "sub_flag_b": xb.get("substitute_flag") or "",
            }
        )
    shared_rows.sort(
        key=lambda r: (
            -(min(float(r["weight_a"] or 0.0), float(r["weight_b"] or 0.0))),
            -(int(r["qty_a"] or 0) + int(r["qty_b"] or 0)),
            r["code"],
        )
    )

    return {
        "ok": True,
        "code_a": str(pcf_a.get("code") or ""),
        "code_b": str(pcf_b.get("code") or ""),
        "date_a": date_a,
        "date_b": date_b,
        "dates_aligned": dates_aligned,
        "warning": warning,
        "count_a": len(codes_a),
        "count_b": len(codes_b),
        "shared_count": len(shared),
        "union_count": len(union),
        "jaccard_pct": jaccard_pct,
        "overlap_by_min_pct": overlap_min_pct,
        "weight_overlap_pct": weight_overlap_pct,
        "weight_note": weight_note,
        "shared_constituents": shared_rows[:40],
        "data_kind": "pcf_creation_redemption_basket_overlap",
        "disclaimer": "基于申购赎回清单（PCF 篮子）计算成份股重合度，不等同于基金实时持仓或实时净值重叠度。",
    }
