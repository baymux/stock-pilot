# -*- coding: utf-8 -*-
from __future__ import annotations

"""ETF 每日份额规模与 PCF 申赎篮子重合度模块（Stock Pilot v1.9）。

参考 simonlin1212/a-stock-data (Apache-2.0) 公开接口形态，纯 Python 标准库实现。
口径与风险声明：
  1. 份额单位保留原始「万份」，且明确提示：份额增减 ≠ 资金净流入/净申购金额。
  2. 上交所（SH）与深交所（SZ）按各自真实日期分别返回，日期不一致时绝不强行合并成全市场口径。
  3. 深交所仅提供最新快照日期；若用户请求不匹配的历史日期，明确拒绝返回而非拿最新快照冒充历史。
  4. PCF 为申购赎回清单篮子，已剔除现金占位行并保留现金替代标志，不等同于基金实时持仓或实时净值。
"""

import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

from .config import normalize_code
from .db import Database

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
        return float(str(val).replace(",", "").strip())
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


def fetch_etf_shares_sh(db: Database, trade_date: str | None = None, *, limit: int = 300) -> dict[str, Any]:
    """查询上交所公开 ETF 每日份额规模（单位：万份）。"""
    req_d = _norm_date(trade_date) if trade_date else ""
    ck = f"etf_shares:sh:v1:{req_d or 'latest'}"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 1800):
        return cached[0]

    params = {
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "isPagination": "true",
        "pageHelp.pageSize": str(max(20, min(500, int(limit)))),
        "pageHelp.pageNo": "1",
        "pageHelp.beginPage": "1",
        "pageHelp.cacheSize": "1",
        "pageHelp.endPage": "1",
    }
    if req_d:
        params["STAT_DATE"] = req_d
    url = "https://query.sse.com.cn/commonQuery.do?" + urllib.parse.urlencode(params)
    try:
        text = _http_get_text(url, _SSE_HEADERS, timeout=8)
        payload = json.loads(text)
        rows = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return {
                "ok": False,
                "exchange": "SH",
                "trade_date": req_d,
                "unit": "万份",
                "data_kind": "confirmed_official",
                "items": [],
                "error": "上交所 ETF 份额接口响应缺少 result 列表",
                "source": "sse",
            }
        items: list[dict[str, Any]] = []
        actual_date = req_d
        for r in rows:
            if not isinstance(r, dict):
                continue
            code = normalize_code(str(r.get("SEC_CODE") or ""))
            if not code:
                continue
            sd = _norm_date(r.get("STAT_DATE"))
            if sd and not actual_date:
                actual_date = sd
            shares = _safe_float(r.get("TOT_VOL"))
            if shares is None:
                continue
            items.append(
                {
                    "code": code,
                    "name": str(r.get("SEC_NAME") or code).strip(),
                    "shares_wan": round(shares, 2),
                    "trade_date": sd or actual_date,
                    "exchange": "SH",
                    "data_kind": "confirmed_official",
                }
            )
        if not items:
            return {
                "ok": False,
                "exchange": "SH",
                "trade_date": req_d,
                "unit": "万份",
                "data_kind": "confirmed_official",
                "items": [],
                "error": "上交所未返回指定日期的 ETF 份额数据",
                "source": "sse",
            }
        items.sort(key=lambda x: -float(x["shares_wan"]))
        res = {
            "ok": True,
            "exchange": "SH",
            "trade_date": actual_date,
            "unit": "万份",
            "data_kind": "confirmed_official",
            "count": len(items),
            "items": items,
            "error": "",
            "source": "sse",
            "note": "仅反映上交所公开 ETF 份额规模（单位：万份），份额增减不等同于资金净流入/净申购。",
        }
        db.set_kline_cache(ck, res)
        return res
    except Exception as exc:
        return {
            "ok": False,
            "exchange": "SH",
            "trade_date": req_d,
            "unit": "万份",
            "data_kind": "confirmed_official",
            "items": [],
            "error": f"上交所 ETF 份额查询失败：{exc}",
            "source": "sse",
        }


def fetch_etf_shares_sz(db: Database, trade_date: str | None = None) -> dict[str, Any]:
    """查询深交所公开 ETF 份额快照（单位：万份；若指定历史日期与快照不符则明确拒绝）。"""
    req_d = _norm_date(trade_date) if trade_date else ""
    ck = "etf_shares:sz:v1:latest"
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

    url = "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1945&TABKEY=tab1&PAGENO=1&PAGESIZE=300"
    try:
        text = _http_get_text(url, _SZSE_HEADERS, timeout=8)
        payload = json.loads(text)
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
        snap_date = _norm_date(subname) or _norm_date(meta.get("date") or "")

        items: list[dict[str, Any]] = []
        for r in block["data"]:
            if not isinstance(r, dict):
                continue
            raw_code = str(r.get("sys_key") or r.get("jjdm") or r.get("zqdm") or "")
            m_code = re.search(r"(\d{6})", raw_code)
            if not m_code:
                continue
            code = m_code.group(1)
            raw_name = re.sub(r"<[^>]+>", "", str(r.get("jjjc") or r.get("zqjc") or code)).strip()
            shares = _safe_float(r.get("dqgm") or r.get("jjgm") or r.get("fe"))
            if shares is None:
                continue
            # 深交所公开报表 1945 的 dqgm 为份/万份；若无明确单位标记按原值保留并在备注标注口径
            items.append(
                {
                    "code": code,
                    "name": raw_name or code,
                    "shares_wan": round(shares, 2),
                    "trade_date": snap_date,
                    "exchange": "SZ",
                    "data_kind": "latest_snapshot",
                }
            )
        if not items:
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
        items.sort(key=lambda x: -float(x["shares_wan"]))
        res = {
            "ok": True,
            "exchange": "SZ",
            "trade_date": snap_date,
            "unit": "万份",
            "data_kind": "latest_snapshot",
            "count": len(items),
            "items": items,
            "error": "",
            "source": "szse",
            "note": "深交所公开报表仅提供最新快照，份额增减不等同于资金净流入/净申购。",
        }
        db.set_kline_cache(ck, res)
        if req_d and snap_date and snap_date != req_d:
            return {
                "ok": False,
                "exchange": "SZ",
                "requested_date": req_d,
                "trade_date": snap_date,
                "unit": "万份",
                "data_kind": "latest_snapshot",
                "items": [],
                "error": f"深交所仅提供最新快照（{snap_date}），不能用它冒充历史日期 {req_d}",
                "source": "szse",
            }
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
        sh = {**sh, "items": [x for x in (sh.get("items") or []) if q in x["code"] or q in x["name"].upper()][:60]}
        sz = {**sz, "items": [x for x in (sz.get("items") or []) if q in x["code"] or q in x["name"].upper()][:60]}
    else:
        sh = {**sh, "items": (sh.get("items") or [])[:40]}
        sz = {**sz, "items": (sz.get("items") or [])[:40]}
    d_sh = str(sh.get("trade_date") or "")
    d_sz = str(sz.get("trade_date") or "")
    dates_aligned = bool(sh.get("ok") and sz.get("ok") and d_sh and d_sz and d_sh == d_sz)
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


def parse_pcf_xml(xml_text: str, etf_code: str) -> dict[str, Any]:
    """解析上交所/深交所标准 PCF XML 申赎清单，自动清洗现金占位行并保留现金替代标志。"""
    root = ET.fromstring(xml_text.strip())

    def _strip_tag(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    meta: dict[str, str] = {}
    constituents: list[dict[str, Any]] = []
    cash_excluded = 0

    for elem in root.iter():
        t = _strip_tag(elem.tag)
        if t in ("TradingDay", "PreTradingDay", "CreationRedemptionUnit", "FundID", "FundID1", "Symbol"):
            txt = (elem.text or "").strip()
            if txt and t not in meta:
                meta[t] = txt
        if t == "Component":
            fields: dict[str, str] = {}
            for ch in elem:
                fields[_strip_tag(ch.tag)] = (ch.text or "").strip()
            sec_id = normalize_code(fields.get("UnderlyingSecurityID") or "")
            sec_nm = fields.get("UnderlyingSymbol") or sec_id
            if _is_cash_placeholder(sec_id, sec_nm):
                cash_excluded += 1
                continue
            qty = _safe_float(fields.get("ComponentShare")) or 0.0
            sub_flag = str(fields.get("SubstituteFlag") or "")
            est_amt = _safe_float(fields.get("CreationCashSubstitute") or fields.get("CashSubstitute"))
            weight = _safe_float(fields.get("Weight") or fields.get("WeightPct"))
            constituents.append(
                {
                    "code": sec_id,
                    "name": sec_nm,
                    "quantity": int(qty) if qty.is_integer() else round(qty, 2),
                    "substitute_flag": sub_flag,
                    "est_cash_substitute": est_amt,
                    "weight_pct": round(weight, 4) if weight is not None else None,
                }
            )

    if not constituents:
        raise ValueError("PCF XML 中未解析到有效股票成份（剔除现金占位行后为空）")

    return {
        "code": normalize_code(etf_code),
        "trade_date": _norm_date(meta.get("TradingDay") or ""),
        "creation_unit": meta.get("CreationRedemptionUnit") or "",
        "constituent_count": len(constituents),
        "cash_placeholder_excluded": cash_excluded,
        "constituents": constituents,
        "data_kind": "pcf_creation_redemption_basket",
        "disclaimer": "此数据为 ETF 申购赎回清单（PCF 篮子），用于分析成份股重合度，不等同于基金实时持仓或实时净值（IOPV/NAV）。",
    }


def parse_pcf_json(payload: dict[str, Any], etf_code: str) -> dict[str, Any]:
    """解析 JSON 形态 PCF 申赎清单（如东财/交易所包装接口）。"""
    rows = payload.get("constituents") or payload.get("components") or (
        ((payload.get("data") or {}).get("list")) if isinstance(payload.get("data"), dict) else None
    )
    if not isinstance(rows, list):
        raise ValueError("PCF JSON 缺少成份列表")
    constituents: list[dict[str, Any]] = []
    cash_excluded = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        sec_id = normalize_code(str(r.get("code") or r.get("UnderlyingSecurityID") or r.get("SECURITY_CODE") or ""))
        sec_nm = str(r.get("name") or r.get("UnderlyingSymbol") or r.get("SECURITY_NAME_ABBR") or sec_id).strip()
        if _is_cash_placeholder(sec_id, sec_nm):
            cash_excluded += 1
            continue
        qty = _safe_float(r.get("quantity") if "quantity" in r else r.get("ComponentShare")) or 0.0
        sub_flag = str(r.get("substitute_flag") if "substitute_flag" in r else (r.get("SubstituteFlag") or ""))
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
        "code": normalize_code(etf_code),
        "trade_date": _norm_date(payload.get("trade_date") or ""),
        "creation_unit": str(payload.get("creation_unit") or ""),
        "constituent_count": len(constituents),
        "cash_placeholder_excluded": cash_excluded,
        "constituents": constituents,
        "data_kind": "pcf_creation_redemption_basket",
        "disclaimer": "此数据为 ETF 申购赎回清单（PCF 篮子），用于分析成份股重合度，不等同于基金实时持仓或实时净值（IOPV/NAV）。",
    }


def fetch_etf_pcf(db: Database, code: str, *, trade_date: str | None = None) -> dict[str, Any]:
    """获取单只 ETF 的最新公开申赎清单（PCF 篮子），失败直接明确报错。"""
    c = normalize_code(code)
    if not c or len(c) != 6:
        return {"ok": False, "code": c, "error": "请输入有效的 6 位 ETF 代码"}
    d_str = _norm_date(trade_date) if trade_date else datetime.now().strftime("%Y-%m-%d")
    d_compact = d_str.replace("-", "")
    ck = f"etf_pcf:v1:{c}:{d_compact}"
    cached = db.get_kline_cache(ck)
    if cached and (time.time() - cached[1] < 6 * 3600):
        return cached[0]

    errors: list[str] = []
    if c.startswith(("15", "16")):
        # 深交所公开 PCF XML 下载地址
        urls = [
            f"https://reportdocs.static.szse.cn/files/text/etf/ETF{c}{d_compact}.xml",
            f"https://reportdocs.static.szse.cn/files/text/etf/ETF{c}.xml",
        ]
        headers = _SZSE_HEADERS
    else:
        # 上交所公开 PCF XML 路径
        urls = [
            f"https://query.sse.com.cn/etfInfo/downloadPcfFile.do?fundId={c}",
            f"https://www.sse.com.cn/disclosure/fund/etflist/pcf/pcf_{c}_{d_compact}.xml",
        ]
        headers = _SSE_HEADERS

    for url in urls:
        try:
            text = _http_get_text(url, headers, timeout=8).strip()
            if text.startswith("<"):
                parsed = parse_pcf_xml(text, c)
                res = {"ok": True, "source": "szse_pcf" if c.startswith(("15", "16")) else "sse_pcf", **parsed}
                db.set_kline_cache(ck, res)
                return res
            if text.startswith("{"):
                obj = json.loads(text)
                parsed = parse_pcf_json(obj, c)
                res = {"ok": True, "source": "szse_pcf" if c.startswith(("15", "16")) else "sse_pcf", **parsed}
                db.set_kline_cache(ck, res)
                return res
            errors.append(f"{url}: 非 XML/JSON 内容")
        except Exception as exc:
            errors.append(f"{url}: {exc}")

    return {
        "ok": False,
        "code": c,
        "data_kind": "pcf_creation_redemption_basket",
        "error": f"未能获取到 {c} 的公开 PCF 申赎清单（交易所可能仅开放当日或需盘前更新）：{' | '.join(errors[:2])}",
        "disclaimer": "此接口仅查询申购赎回清单（PCF 篮子），不会用旧数据或持仓季报冒充。",
    }


def calc_etf_basket_overlap(pcf_a: dict[str, Any], pcf_b: dict[str, Any]) -> dict[str, Any]:
    """计算两只股票 ETF 申赎篮子的成份股重合度与权重重合度。"""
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

    # 权重重合仅在两只篮子都具备完整正权重时计算
    has_weights_a = bool(map_a) and all(map_a[c].get("weight_pct") is not None for c in codes_a)
    has_weights_b = bool(map_b) and all(map_b[c].get("weight_pct") is not None for c in codes_b)
    weight_overlap_pct: float | None = None
    weight_note = ""
    if has_weights_a and has_weights_b:
        w_ov = sum(min(float(map_a[c]["weight_pct"]), float(map_b[c]["weight_pct"])) for c in shared)
        weight_overlap_pct = round(w_ov, 2)
    else:
        weight_note = "交易所 PCF 篮子未提供完整成份权重，仅统计成份股数量重合度"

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
        "date_a": str(pcf_a.get("trade_date") or ""),
        "date_b": str(pcf_b.get("trade_date") or ""),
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
