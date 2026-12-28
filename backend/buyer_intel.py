# -*- coding: utf-8 -*-
from __future__ import annotations

"""买方基本面排雷、两融情绪与交易所 ETF 份额、持仓组合体检引擎（v4.6.0，纯 Python 3.9 标准库）。

全部数据来源均已实测直连 HTTP 200（零 API Key、不绕反爬）：
  - 东财 F10 财报主指标（RPT_F10_FINANCE_MAINFINADATA）
  - 东财 F10 主营构成（PC_HSF10/BusinessAnalysis/PageAjax）
  - 东财数据中心：股权质押（RPT_CSDC_LIST）、限售解禁（RPT_LIFT_STAGE）、股东增减持（RPT_SHARE_HOLDER_INCREASE）、业绩预告（RPT_PUBLIC_OP_NEWPREDICT）、沪深北两融（RPTA_RZRQ_LSHJ）
  - 上交所官方 ETF 份额（query.sse.com.cn） & 深交所官方 ETF 份额（fund.szse.cn）
  - 本地涨停归档（radar:pool:YYYY-MM-DD）计算的短线情绪与连板晋级率曲线
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import date, datetime, timedelta
import json
import re
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

from . import calendar_cn as cal
from .config import is_etf_code, normalize_code

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)
DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
F10_FIN_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
F10_BIZ_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax"
SSE_ETF_URL = "https://query.sse.com.cn/commonQuery.do"
SZSE_ETF_URL = "https://fund.szse.cn/api/report/ShowReport/data"

WATCH_ETFS: tuple[tuple[str, str, str], ...] = (
    ("510300", "沪深300ETF", "sh"),
    ("510500", "中证500ETF", "sh"),
    ("510050", "上证50ETF", "sh"),
    ("588000", "科创50ETF", "sh"),
    ("512890", "红利低波ETF", "sh"),
    ("512880", "证券ETF", "sh"),
    ("159915", "创业板ETF", "sz"),
    ("159919", "沪深300ETF嘉实", "sz"),
    ("159949", "创业板50ETF", "sz"),
    ("159928", "消费ETF", "sz"),
)
ETF_SHARES_HIST_KEY = "macro:etf_shares_hist"

_LOCK = threading.RLock()
_AUDIT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_MACRO_CACHE: tuple[float, dict[str, Any]] | None = None

AUDIT_TTL = 900.0
MACRO_TTL = 300.0


def _to_float(val: Any, default: float | None = None) -> float | None:
    if val is None or val == "" or val == "-":
        return default
    try:
        s = str(val).replace(",", "").strip()
        return float(s)
    except (TypeError, ValueError):
        return default


def _get_json(url: str, *, referer: str, timeout: float = 6.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": referer,
            "Accept": "application/json,text/plain,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return json.loads(raw.decode("utf-8", errors="ignore"))


def _secucode(code: str) -> str:
    return f"{code}.SH" if code.startswith(("5", "6", "9")) else f"{code}.SZ"


def _em_sym(code: str) -> str:
    return f"SH{code}" if code.startswith(("5", "6", "9")) else f"SZ{code}"


QT_QUOTE_URL = "https://qt.gtimg.cn/q="
_FIN_VALUE_KEYWORDS: tuple[str, ...] = (
    "银行", "证券", "保险", "多元金融", "房地产", "煤炭", "石油", "电力", "公用事业",
)


def _fetch_tencent_valuation_quotes(codes: list[str]) -> dict[str, dict[str, Any]]:
    """批量拉取腾讯实时行情与估值（PE-TTM / PB / 总市值 / 流通市值）。"""
    clean_codes = list(dict.fromkeys(c for c in (normalize_code(x) for x in codes) if re.fullmatch(r"\d{6}", c)))
    if not clean_codes:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(clean_codes), 50):
        chunk = clean_codes[i:i + 50]
        syms = [f"{'sh' if c.startswith(('5', '6', '9')) else 'sz'}{c}" for c in chunk]
        url = QT_QUOTE_URL + ",".join(syms)
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read().decode("gbk", errors="replace")
        except Exception:
            continue
        for line in raw.splitlines():
            m = re.search(r'="([^"]*)"', line)
            if not m:
                continue
            parts = m.group(1).split("~")
            if len(parts) < 47:
                continue
            c = normalize_code(parts[2])
            if not re.fullmatch(r"\d{6}", c):
                continue
            price = _to_float(parts[3])
            prev_close = _to_float(parts[4])
            pct = _to_float(parts[32])
            if pct is None and price is not None and prev_close and prev_close > 0:
                pct = round((price / prev_close - 1.0) * 100.0, 2)
            out[c] = {
                "code": c,
                "name": str(parts[1] or c).strip(),
                "price": price,
                "prev_close": prev_close,
                "pct": round(pct, 2) if pct is not None else None,
                "pe_ttm": _to_float(parts[39]),
                "float_mcap_yi": _to_float(parts[44]),
                "total_mcap_yi": _to_float(parts[45]),
                "pb": _to_float(parts[46]),
            }
    return out


def _compute_ttm_revenue_yi(raw_rows: list[dict[str, Any]]) -> float | None:
    """根据最近多期累计营收计算 TTM 营收（亿元）。"""
    by_date: dict[str, float] = {}
    for r in raw_rows or []:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        rev = _to_float(r.get("TOTALOPERATEREVE"))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rd) and rev is not None and rev > 0:
            by_date[rd] = rev
    if not by_date:
        return None
    dates = sorted(by_date.keys(), reverse=True)
    latest_d = dates[0]
    latest_rev = by_date[latest_d]
    if latest_d.endswith("-12-31"):
        return round(latest_rev / 1e8, 2)
    yr = int(latest_d[:4])
    md = latest_d[5:]
    prev_annual = by_date.get(f"{yr - 1}-12-31")
    prev_same_q = by_date.get(f"{yr - 1}-{md}")
    if prev_annual is not None and prev_same_q is not None:
        ttm = latest_rev + prev_annual - prev_same_q
        if ttm > 0:
            return round(ttm / 1e8, 2)
    month = int(latest_d[5:7])
    if month in (3, 6, 9):
        return round((latest_rev * 12.0 / month) / 1e8, 2)
    return round(latest_rev / 1e8, 2)


def _fetch_f10_quarters(code: str) -> tuple[list[dict[str, Any]], str]:
    qs = urllib.parse.urlencode(
        {
            "reportName": "RPT_F10_FINANCE_MAINFINADATA",
            "columns": (
                "REPORT_DATE,REPORT_DATE_NAME,TOTALOPERATEREVE,PARENTNETPROFIT,"
                "TOTALOPERATEREVETZ,KCFJCXSYJLRTZ,PARENTNETPROFITTZ,XSMLL,ROEJQ,MGJYXJJE,EPSJB,BPS,ZCFZL"
            ),
            "filter": f'(SECUCODE="{_secucode(code)}")',
            "pageSize": "8",
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "source": "HSF10",
            "client": "PC",
        }
    )
    data = _get_json(f"{F10_FIN_URL}?{qs}", referer="https://emweb.securities.eastmoney.com/", timeout=6.0)
    rows = ((data or {}).get("result") or {}).get("data") or []
    rev_ttm_yi = _compute_ttm_revenue_yi(rows)
    out: list[dict[str, Any]] = []
    for r in rows[:4]:
        rev = _to_float(r.get("TOTALOPERATEREVETZ"))
        kf = _to_float(r.get("KCFJCXSYJLRTZ"))
        np_yoy = _to_float(r.get("PARENTNETPROFITTZ"))
        gm = _to_float(r.get("XSMLL"))
        roe = _to_float(r.get("ROEJQ"))
        ocf_ps = _to_float(r.get("MGJYXJJE"))
        eps = _to_float(r.get("EPSJB"))
        bps = _to_float(r.get("BPS"))
        debt = _to_float(r.get("ZCFZL"))
        rev_abs = _to_float(r.get("TOTALOPERATEREVE"))
        prof_abs = _to_float(r.get("PARENTNETPROFIT"))
        rd = str(r.get("REPORT_DATE") or "")[:10]
        item: dict[str, Any] = {
            "period": str(r.get("REPORT_DATE_NAME") or ""),
            "report_date": rd,
            "rev_yoy": round(rev, 2) if rev is not None else None,
            "profit_yoy": round(kf if kf is not None else np_yoy, 2) if (kf is not None or np_yoy is not None) else None,
            "gross_margin": round(gm, 2) if gm is not None else None,
            "roe": round(roe, 2) if roe is not None else None,
            "ocf_ps": round(ocf_ps, 2) if ocf_ps is not None else None,
            "eps": round(eps, 2) if eps is not None else None,
            "bps": round(bps, 2) if bps is not None else None,
            "debt_ratio": round(debt, 2) if debt is not None else None,
            "rev_yi": round(rev_abs / 1e8, 2) if rev_abs is not None else None,
            "profit_yi": round(prof_abs / 1e8, 2) if prof_abs is not None else None,
        }
        out.append(item)
    if out and rev_ttm_yi is not None:
        out[0]["rev_ttm_yi"] = rev_ttm_yi
    return out, "东财 F10 财报" if out else ""


def _fetch_valuation_extras(code: str) -> tuple[dict[str, Any], str]:
    """并发拉取分类型估值锚所需的行情、研发费用、净现金、近一年分红与所属行业。"""
    extras: dict[str, Any] = {}
    used_src: list[str] = []
    secu = _secucode(code)

    def _load_qt():
        return _fetch_tencent_valuation_quotes([code]).get(code) or {}

    def _load_inc():
        qs = urllib.parse.urlencode(
            {
                "reportName": "RPT_F10_FINANCE_GINCOME",
                "columns": "REPORT_DATE,TOTAL_OPERATE_INCOME,RESEARCH_EXPENSE",
                "filter": f'(SECUCODE="{secu}")',
                "pageSize": "2",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "HSF10",
                "client": "PC",
            }
        )
        d = _get_json(f"{F10_FIN_URL}?{qs}", referer="https://emweb.securities.eastmoney.com/", timeout=6.0)
        return ((d or {}).get("result") or {}).get("data") or []

    def _load_bal():
        qs = urllib.parse.urlencode(
            {
                "reportName": "RPT_F10_FINANCE_GBALANCE",
                "columns": "REPORT_DATE,MONETARYFUNDS,SHORT_LOAN,LONG_LOAN,NONCURRENT_LIAB_1YEAR,BOND_PAYABLE",
                "filter": f'(SECUCODE="{secu}")',
                "pageSize": "1",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "HSF10",
                "client": "PC",
            }
        )
        d = _get_json(f"{F10_FIN_URL}?{qs}", referer="https://emweb.securities.eastmoney.com/", timeout=6.0)
        return ((d or {}).get("result") or {}).get("data") or []

    def _load_div():
        qs = urllib.parse.urlencode(
            {
                "reportName": "RPT_SHAREBONUS_DET",
                "columns": "REPORT_DATE,PRETAX_BONUS_RMB,EX_DIVIDEND_DATE",
                "filter": f'(SECUCODE="{secu}")',
                "pageSize": "4",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "HSF10",
                "client": "PC",
            }
        )
        d = _get_json(f"{DATACENTER_URL}?{qs}", referer="https://data.eastmoney.com/", timeout=6.0)
        return ((d or {}).get("result") or {}).get("data") or []

    def _load_ind():
        qs = urllib.parse.urlencode(
            {
                "reportName": "RPT_F10_BASIC_ORGINFO",
                "columns": "SECUCODE,EM2016,INDUSTRYCSRC1",
                "filter": f'(SECUCODE="{secu}")',
                "pageSize": "1",
                "sortColumns": "SECUCODE",
                "sortTypes": "-1",
                "source": "HSF10",
                "client": "PC",
            }
        )
        d = _get_json(f"{F10_FIN_URL}?{qs}", referer="https://emweb.securities.eastmoney.com/", timeout=6.0)
        return ((d or {}).get("result") or {}).get("data") or []

    def _safe_call(fn):
        try:
            return fn()
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_qt = ex.submit(_safe_call, _load_qt)
        f_inc = ex.submit(_safe_call, _load_inc)
        f_bal = ex.submit(_safe_call, _load_bal)
        f_div = ex.submit(_safe_call, _load_div)
        f_ind = ex.submit(_safe_call, _load_ind)
        qt = f_qt.result() or {}
        inc_rows = f_inc.result() or []
        bal_rows = f_bal.result() or []
        div_rows = f_div.result() or []
        ind_rows = f_ind.result() or []

    if qt:
        for k in ("price", "pe_ttm", "pb", "total_mcap_yi", "float_mcap_yi"):
            if qt.get(k) is not None:
                extras[k] = qt[k]
        used_src.append("腾讯估值")

    em_hit = False
    if inc_rows:
        r0 = inc_rows[0]
        rev = _to_float(r0.get("TOTAL_OPERATE_INCOME"))
        rd = _to_float(r0.get("RESEARCH_EXPENSE"))
        if rev is not None and rev > 0 and rd is not None and rd >= 0:
            extras["rd_ratio_pct"] = round(rd / rev * 100.0, 2)
            extras["rd_expense_yi"] = round(rd / 1e8, 2)
            em_hit = True

    if bal_rows:
        b0 = bal_rows[0]
        cash = _to_float(b0.get("MONETARYFUNDS"), 0.0) or 0.0
        debt = sum(
            _to_float(b0.get(k), 0.0) or 0.0
            for k in ("SHORT_LOAN", "LONG_LOAN", "NONCURRENT_LIAB_1YEAR", "BOND_PAYABLE")
        )
        extras["cash_yi"] = round(cash / 1e8, 2)
        extras["interest_debt_yi"] = round(debt / 1e8, 2)
        extras["net_cash_yi"] = round((cash - debt) / 1e8, 2)
        em_hit = True

    if div_rows:
        cutoff_d = (cal.now_cn().date() - timedelta(days=460)).isoformat()
        seen_dates: set[str] = set()
        bonus_sum_10 = 0.0
        for dr in div_rows:
            rd_s = str(dr.get("REPORT_DATE") or "")[:10]
            if not rd_s or rd_s < cutoff_d or rd_s in seen_dates:
                continue
            b_val = _to_float(dr.get("PRETAX_BONUS_RMB"))
            if b_val is None or b_val <= 0:
                continue
            seen_dates.add(rd_s)
            bonus_sum_10 += b_val
            if len(seen_dates) >= 2:
                break
        if bonus_sum_10 > 0:
            dps_ttm = bonus_sum_10 / 10.0
            extras["dps_ttm"] = round(dps_ttm, 4)
            px = _to_float(extras.get("price"))
            if px is not None and px > 0:
                extras["dividend_yield_pct"] = round(dps_ttm / px * 100.0, 2)
            em_hit = True

    if ind_rows:
        ind_str = str(ind_rows[0].get("EM2016") or ind_rows[0].get("INDUSTRYCSRC1") or "").strip()
        if ind_str:
            extras["industry"] = ind_str
            em_hit = True

    if em_hit:
        used_src.append("东财财务分红")
    return extras, " / ".join(used_src)


def _fmt_num(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _build_buyer_valuation(
    code: str,
    quarters: list[dict[str, Any]],
    extras: dict[str, Any],
    *,
    is_etf: bool = False,
) -> dict[str, Any]:
    """按公司类型分流买方估值框架（杜绝亏损科技股套负 PE 或高息金融股盲套 PS）。"""
    if is_etf:
        return {
            "ok": True,
            "company_type": "etf",
            "company_type_label": "场内 ETF",
            "framework_label": "ETF · 跟踪指数估值",
            "industry": "",
            "valuation_grade": "neutral",
            "valuation_label": "指数品种",
            "plain_note": "场内 ETF 跟踪一篮子指数成分，不适用单票 PE/PS 框架。",
            "pe_ttm": None,
            "pb": None,
            "ps_ttm": None,
            "ev_sales": None,
            "rd_ratio_pct": None,
            "net_cash_yi": None,
            "dividend_yield_pct": None,
            "total_mcap_yi": None,
            "rev_ttm_yi": None,
            "metrics": [],
        }

    q0 = quarters[0] if quarters else {}
    pe_ttm = _to_float(extras.get("pe_ttm"))
    pb = _to_float(extras.get("pb"))
    total_mcap_yi = _to_float(extras.get("total_mcap_yi"))
    rd_ratio_pct = _to_float(extras.get("rd_ratio_pct"))
    net_cash_yi = _to_float(extras.get("net_cash_yi"))
    dividend_yield_pct = _to_float(extras.get("dividend_yield_pct"))
    industry = str(extras.get("industry") or "").strip()
    rev_ttm_yi = _to_float(q0.get("rev_ttm_yi"))
    if rev_ttm_yi is None:
        rev_ttm_yi = _to_float(extras.get("rev_ttm_yi"))
    rev_yoy = _to_float(q0.get("rev_yoy"))
    profit_yoy = _to_float(q0.get("profit_yoy"))

    ps_ttm = round(total_mcap_yi / rev_ttm_yi, 2) if (total_mcap_yi is not None and rev_ttm_yi and rev_ttm_yi > 0) else None
    ev_yi = round(total_mcap_yi - net_cash_yi, 2) if (total_mcap_yi is not None and net_cash_yi is not None) else None
    ev_sales = round(ev_yi / rev_ttm_yi, 2) if (ev_yi is not None and ev_yi > 0 and rev_ttm_yi and rev_ttm_yi > 0) else None

    if any(k in industry for k in _FIN_VALUE_KEYWORDS):
        company_type = "financial_value"
        company_type_label = "金融/高息价值"
        framework_label = "成熟金融/周期 · PB / PE / 股息率框架"
        if (pb is not None and pb >= 4.0) or (pe_ttm is not None and pe_ttm >= 45.0):
            grade, vlabel = "overvalued", "估值严重透支"
            note = f"金融/价值股 PB={_fmt_num(pb)}、PE={_fmt_num(pe_ttm)}，显著高于行业合理中枢，严禁追高。"
        elif (pb is not None and pb >= 2.2) or (pe_ttm is not None and pe_ttm >= 25.0):
            grade, vlabel = "rich", "估值偏高谨慎"
            note = f"PB={_fmt_num(pb)}、PE={_fmt_num(pe_ttm)}，高于常规防守区间，注意回调风险。"
        elif (pb is not None and 0 < pb <= 1.0 and (pe_ttm is None or 0 < pe_ttm <= 12.0)) or (
            dividend_yield_pct is not None and dividend_yield_pct >= 4.0 and (pe_ttm is None or 0 < pe_ttm <= 15.0)
        ):
            grade, vlabel = "undervalued", "低估安全区"
            note = (
                f"PB={_fmt_num(pb)}、PE={_fmt_num(pe_ttm)}、股息率 {_fmt_num(dividend_yield_pct, '%')}，"
                "具备明显价值安全垫。"
            )
        elif pe_ttm is not None or pb is not None:
            grade, vlabel = "fair", "估值合理区间"
            note = f"PB={_fmt_num(pb)}、PE={_fmt_num(pe_ttm)}、股息率 {_fmt_num(dividend_yield_pct, '%')}，处于常态波动带。"
        else:
            grade, vlabel = "unknown", "估值数据待补"
            note = "暂未获取实时 PB/PE 估值数据。"
        metrics = [
            {"label": "PE-TTM", "value": _fmt_num(pe_ttm, "x", 1) if pe_ttm is not None and pe_ttm > 0 else ("亏损" if pe_ttm is not None else "—")},
            {"label": "PB 市净率", "value": _fmt_num(pb, "x", 2)},
            {"label": "股息率(TTM)", "value": _fmt_num(dividend_yield_pct, "%", 2)},
            {"label": "总市值", "value": _fmt_num(total_mcap_yi, "亿", 0)},
        ]
    elif (
        code.startswith(("688", "689"))
        or (rd_ratio_pct is not None and rd_ratio_pct >= 5.0)
        or (pe_ttm is not None and pe_ttm <= 0)
        or (profit_yoy is not None and profit_yoy >= 30.0 and pe_ttm is not None and pe_ttm >= 40.0)
    ):
        company_type = "growth_rd"
        company_type_label = "高研发成长"
        framework_label = "高研发/成长股 · PS / EV-Sales / 研发率 / 净现金框架"
        pe_prefix = "PE为负已失效，改用PS/研发/净现金框架评估；" if (pe_ttm is not None and pe_ttm <= 0) else ""
        if (ps_ttm is not None and ps_ttm >= 25.0) or (
            ps_ttm is not None and ps_ttm >= 18.0 and rev_yoy is not None and rev_yoy < 5.0
        ):
            grade, vlabel = "overvalued", "估值严重透支"
            note = f"{pe_prefix}PS-TTM={_fmt_num(ps_ttm)}x、EV/Sales={_fmt_num(ev_sales)}x，营收预期透支严重。"
        elif (ps_ttm is not None and ps_ttm >= 12.0) or (ev_sales is not None and ev_sales >= 12.0):
            grade, vlabel = "rich", "估值偏高谨慎"
            note = f"{pe_prefix}PS-TTM={_fmt_num(ps_ttm)}x、研发率 {_fmt_num(rd_ratio_pct, '%', 1)}，需高增速持续兑现。"
        elif (ps_ttm is not None and 0 < ps_ttm <= 3.5 and (rev_yoy is None or rev_yoy >= -10.0)) or (
            ps_ttm is not None and ps_ttm <= 6.0 and rd_ratio_pct is not None and rd_ratio_pct >= 8.0 and net_cash_yi is not None and net_cash_yi > 0
        ):
            grade, vlabel = "undervalued", "成长低估区"
            note = f"{pe_prefix}PS-TTM={_fmt_num(ps_ttm)}x、研发率 {_fmt_num(rd_ratio_pct, '%', 1)}、净现金 {_fmt_num(net_cash_yi, '亿', 1)}，成长赔率占优。"
        elif ps_ttm is not None or rd_ratio_pct is not None or total_mcap_yi is not None:
            grade, vlabel = "fair", "成长合理区间"
            note = f"{pe_prefix}PS-TTM={_fmt_num(ps_ttm)}x、研发率 {_fmt_num(rd_ratio_pct, '%', 1)}，结合景气拐点跟踪。"
        else:
            grade, vlabel = "unknown", "估值数据待补"
            note = "暂未获取成长股 PS/研发/净现金数据。"
        nc_str = f"{net_cash_yi:+.1f}亿" if net_cash_yi is not None else "—"
        metrics = [
            {"label": "PS-TTM", "value": _fmt_num(ps_ttm, "x", 2)},
            {"label": "EV/Sales", "value": _fmt_num(ev_sales, "x", 2)},
            {"label": "研发费用率", "value": _fmt_num(rd_ratio_pct, "%", 1)},
            {"label": "账面净现金", "value": nc_str},
        ]
    else:
        company_type = "value_mature"
        company_type_label = "成熟盈利"
        framework_label = "成熟盈利股 · PE-TTM / PB / 股息率框架"
        if (pe_ttm is not None and pe_ttm >= 80.0) or (
            pe_ttm is not None and pe_ttm >= 50.0 and profit_yoy is not None and profit_yoy < 0
        ):
            grade, vlabel = "overvalued", "估值严重透支"
            note = f"成熟股 PE-TTM={_fmt_num(pe_ttm, 'x', 1)}，明显偏离盈利匹配区间，严禁追高。"
        elif pe_ttm is not None and pe_ttm >= 35.0:
            grade, vlabel = "rich", "估值偏高谨慎"
            note = f"PE-TTM={_fmt_num(pe_ttm, 'x', 1)}、PB={_fmt_num(pb)}，估值偏贵建议等回踩。"
        elif (pe_ttm is not None and 0 < pe_ttm <= 15.0) or (
            pe_ttm is not None and 0 < pe_ttm <= 20.0 and dividend_yield_pct is not None and dividend_yield_pct >= 3.0
        ):
            grade, vlabel = "undervalued", "低估安全区"
            note = f"PE-TTM={_fmt_num(pe_ttm, 'x', 1)}、股息率 {_fmt_num(dividend_yield_pct, '%')}，估值具备安全边际。"
        elif pe_ttm is not None or pb is not None:
            grade, vlabel = "fair", "估值合理区间"
            note = f"PE-TTM={_fmt_num(pe_ttm, 'x', 1)}、PB={_fmt_num(pb)}、股息率 {_fmt_num(dividend_yield_pct, '%')}。"
        else:
            grade, vlabel = "unknown", "估值数据待补"
            note = "暂未获取成熟股 PE/PB 估值数据。"
        metrics = [
            {"label": "PE-TTM", "value": _fmt_num(pe_ttm, "x", 1)},
            {"label": "PB 市净率", "value": _fmt_num(pb, "x", 2)},
            {"label": "股息率(TTM)", "value": _fmt_num(dividend_yield_pct, "%", 2)},
            {"label": "总市值", "value": _fmt_num(total_mcap_yi, "亿", 0)},
        ]

    return {
        "ok": True,
        "company_type": company_type,
        "company_type_label": company_type_label,
        "framework_label": framework_label,
        "industry": industry,
        "valuation_grade": grade,
        "valuation_label": vlabel,
        "plain_note": note,
        "pe_ttm": pe_ttm,
        "pb": pb,
        "ps_ttm": ps_ttm,
        "ev_sales": ev_sales,
        "rd_ratio_pct": rd_ratio_pct,
        "net_cash_yi": net_cash_yi,
        "dividend_yield_pct": dividend_yield_pct,
        "total_mcap_yi": total_mcap_yi,
        "rev_ttm_yi": rev_ttm_yi,
        "metrics": metrics,
    }


def _fetch_f10_business(code: str) -> tuple[list[dict[str, Any]], str]:
    qs = urllib.parse.urlencode({"code": _em_sym(code)})
    data = _get_json(f"{F10_BIZ_URL}?{qs}", referer="https://emweb.securities.eastmoney.com/", timeout=6.0)
    rows = (data or {}).get("zygcfx") or []
    if not rows:
        return [], ""
    latest_date = str(rows[0].get("REPORT_DATE") or "")[:10]
    same_period = [r for r in rows if str(r.get("REPORT_DATE") or "")[:10] == latest_date]
    by_prod = [r for r in same_period if str(r.get("MAINOP_TYPE") or "") == "2"]
    chosen = by_prod if by_prod else same_period
    out: list[dict[str, Any]] = []
    for r in chosen[:4]:
        nm = str(r.get("ITEM_NAME") or "").strip()
        if not nm:
            continue
        mbi = _to_float(r.get("MBI_RATIO"))
        gpr = _to_float(r.get("GROSS_RPOFIT_RATIO"))
        if gpr is None:
            gpr = _to_float(r.get("GROSS_PROFIT_RATIO"))
        rev_pct = round(mbi * 100.0, 1) if (mbi is not None and abs(mbi) <= 1.5) else (round(mbi, 1) if mbi is not None else None)
        gm_pct = round(gpr * 100.0, 1) if (gpr is not None and abs(gpr) <= 1.5) else (round(gpr, 1) if gpr is not None else None)
        out.append({"item_name": nm, "revenue_pct": rev_pct, "gross_margin_pct": gm_pct, "report_date": latest_date})
    out.sort(key=lambda x: -(x["revenue_pct"] or 0.0))
    return out[:4], "东财 F10 主营" if out else ""


def _fetch_pledge(code: str) -> tuple[dict[str, Any] | None, str]:
    qs = urllib.parse.urlencode(
        {
            "reportName": "RPT_CSDC_LIST",
            "columns": "TRADE_DATE,PLEDGE_RATIO",
            "filter": f'(SECURITY_CODE="{code}")',
            "pageSize": "1",
            "sortColumns": "TRADE_DATE",
            "sortTypes": "-1",
        }
    )
    data = _get_json(f"{DATACENTER_URL}?{qs}", referer="https://data.eastmoney.com/", timeout=6.0)
    rows = ((data or {}).get("result") or {}).get("data") or []
    if not rows:
        return None, ""
    ratio = _to_float(rows[0].get("PLEDGE_RATIO"), 0.0) or 0.0
    tdate = str(rows[0].get("TRADE_DATE") or "")[:10]
    return {"date": tdate, "ratio_pct": round(ratio, 2)}, "中证登质押"


def _fetch_upcoming_lift(code: str) -> tuple[list[dict[str, Any]], str]:
    qs = urllib.parse.urlencode(
        {
            "reportName": "RPT_LIFT_STAGE",
            "columns": "FREE_DATE,FREE_RATIO,TOTAL_RATIO,LIFT_MARKET_CAP,FREE_SHARES_TYPE",
            "filter": f'(SECURITY_CODE="{code}")',
            "pageSize": "8",
            "sortColumns": "FREE_DATE",
            "sortTypes": "-1",
        }
    )
    data = _get_json(f"{DATACENTER_URL}?{qs}", referer="https://data.eastmoney.com/", timeout=6.0)
    rows = ((data or {}).get("result") or {}).get("data") or []
    today_d = cal.now_cn().date()
    limit_d = today_d + timedelta(days=90)
    upcoming: list[dict[str, Any]] = []
    for r in rows:
        fd_s = str(r.get("FREE_DATE") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fd_s):
            continue
        fd = date.fromisoformat(fd_s)
        if today_d <= fd <= limit_d:
            tr = _to_float(r.get("TOTAL_RATIO"))
            if tr is None:
                tr = _to_float(r.get("FREE_RATIO"), 0.0)
            pct_val = round(tr * 100.0, 2) if (tr is not None and tr <= 1.0) else round(tr or 0.0, 2)
            cap = _to_float(r.get("LIFT_MARKET_CAP"))
            upcoming.append(
                {
                    "date": fd_s,
                    "ratio_pct": pct_val,
                    "market_cap_yi": round(cap / 1e8, 2) if cap else None,
                    "type": str(r.get("FREE_SHARES_TYPE") or ""),
                }
            )
    upcoming.sort(key=lambda x: x["date"])
    return upcoming, "东财限售解禁" if rows else ""


def _fetch_holder_and_forecast(code: str) -> tuple[dict[str, Any], str]:
    sources: list[str] = []
    cutoff = (cal.now_cn().date() - timedelta(days=180)).isoformat()
    reduce_cnt = 0
    increase_cnt = 0
    latest_change: dict[str, Any] | None = None
    try:
        qs = urllib.parse.urlencode(
            {
                "reportName": "RPT_SHARE_HOLDER_INCREASE",
                "columns": "END_DATE,HOLDER_NAME,CHANGE_NUM_SYMBOL,CHANGE_NUM,CHANGE_RATE",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageSize": "6",
                "sortColumns": "END_DATE",
                "sortTypes": "-1",
            }
        )
        d1 = _get_json(f"{DATACENTER_URL}?{qs}", referer="https://data.eastmoney.com/", timeout=6.0)
        rows = ((d1 or {}).get("result") or {}).get("data") or []
        if rows:
            sources.append("东财股东增减持")
        for r in rows:
            ed = str(r.get("END_DATE") or "")[:10]
            if ed and ed < cutoff:
                continue
            sym_val = _to_float(r.get("CHANGE_NUM_SYMBOL"))
            chg_val = _to_float(r.get("CHANGE_NUM"))
            signed = sym_val if sym_val is not None else chg_val
            if signed is None:
                continue
            if signed < 0:
                reduce_cnt += 1
            elif signed > 0:
                increase_cnt += 1
            if latest_change is None:
                latest_change = {
                    "date": ed,
                    "holder": str(r.get("HOLDER_NAME") or ""),
                    "direction": "减持" if signed < 0 else "增持",
                    "change_rate": round(_to_float(r.get("CHANGE_RATE"), 0.0) or 0.0, 2),
                }
    except Exception:
        pass

    forecast: dict[str, Any] | None = None
    try:
        qs2 = urllib.parse.urlencode(
            {
                "reportName": "RPT_PUBLIC_OP_NEWPREDICT",
                "columns": "NOTICE_DATE,REPORT_DATE,PREDICT_TYPE,PREDICT_AMT_LOWER,PREDICT_AMT_UPPER,ADD_AMP_LOWER,ADD_AMP_UPPER",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageSize": "2",
                "sortColumns": "NOTICE_DATE",
                "sortTypes": "-1",
            }
        )
        d2 = _get_json(f"{DATACENTER_URL}?{qs2}", referer="https://data.eastmoney.com/", timeout=6.0)
        frows = ((d2 or {}).get("result") or {}).get("data") or []
        if frows:
            sources.append("东财业绩预告")
            fr = frows[0]
            forecast = {
                "notice_date": str(fr.get("NOTICE_DATE") or "")[:10],
                "report_date": str(fr.get("REPORT_DATE") or "")[:10],
                "type": str(fr.get("PREDICT_TYPE") or ""),
                "amp_low": round(_to_float(fr.get("ADD_AMP_LOWER")), 1) if _to_float(fr.get("ADD_AMP_LOWER")) is not None else None,
                "amp_high": round(_to_float(fr.get("ADD_AMP_UPPER")), 1) if _to_float(fr.get("ADD_AMP_UPPER")) is not None else None,
            }
    except Exception:
        pass

    return {
        "reduce_count_180d": reduce_cnt,
        "increase_count_180d": increase_cnt,
        "latest_change": latest_change,
        "forecast": forecast,
    }, " / ".join(sources)


def fetch_stock_buyer_audit(db: Any, code: str, *, force_refresh: bool = False) -> dict[str, Any]:
    """买方基本面排雷与单季财报拐点体检（程序先算客观事实，杜绝模型编数字）。"""
    _ = db
    c = normalize_code(code)
    if not c:
        return {"ok": False, "error": "无效证券代码"}
    now_ts = time.time()
    with _LOCK:
        hit = _AUDIT_CACHE.get(c)
        if not force_refresh and hit and (now_ts - hit[0]) < AUDIT_TTL:
            return hit[1]

    fetched_at = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    if is_etf_code(c):
        res = {
            "ok": True,
            "code": c,
            "is_etf": True,
            "grade": "pass",
            "verdict_label": "场内 ETF · 天然分散无个股爆雷",
            "plain_summary": "ETF 持有一篮子证券，不存在单只公司质押、解禁或财报造假风险；重点关注场内溢价率、成交流动性与行业净申购。",
            "inflection_label": "ETF 无需单季财报",
            "red_flags": [],
            "yellow_flags": [],
            "green_highlights": ["分散持仓无单票黑天鹅", "场内免印花税"],
            "quarters": [],
            "business_mix": [],
            "pledge": None,
            "upcoming_lifts": [],
            "holder_activity": None,
            "forecast": None,
            "valuation": _build_buyer_valuation(c, [], {}, is_etf=True),
            "sources_used": ["本地品种判定"],
            "fetched_at": fetched_at,
        }
        with _LOCK:
            _AUDIT_CACHE[c] = (now_ts, res)
        return res

    quarters: list[dict[str, Any]] = []
    biz_mix: list[dict[str, Any]] = []
    pledge: dict[str, Any] | None = None
    lifts: list[dict[str, Any]] = []
    hf: dict[str, Any] = {"reduce_count_180d": 0, "increase_count_180d": 0, "latest_change": None, "forecast": None}
    val_extras: dict[str, Any] = {}
    sources: list[str] = []

    def _safe(fn):
        try:
            return fn(c)
        except Exception:
            return None, ""

    with ThreadPoolExecutor(max_workers=6) as ex:
        f_q = ex.submit(_safe, _fetch_f10_quarters)
        f_b = ex.submit(_safe, _fetch_f10_business)
        f_p = ex.submit(_safe, _fetch_pledge)
        f_l = ex.submit(_safe, _fetch_upcoming_lift)
        f_h = ex.submit(_safe, _fetch_holder_and_forecast)
        f_v = ex.submit(_safe, _fetch_valuation_extras)
        r_q, s_q = f_q.result()
        r_b, s_b = f_b.result()
        r_p, s_p = f_p.result()
        r_l, s_l = f_l.result()
        r_h, s_h = f_h.result()
        r_v, s_v = f_v.result()

    if r_q:
        quarters = r_q
        if s_q:
            sources.append(s_q)
    if r_b:
        biz_mix = r_b
        if s_b:
            sources.append(s_b)
    if r_p:
        pledge = r_p
        if s_p:
            sources.append(s_p)
    if r_l is not None:
        lifts = r_l
        if s_l:
            sources.append(s_l)
    if r_h:
        hf = r_h
        if s_h:
            sources.extend([x.strip() for x in s_h.split("/") if x.strip()])
    if r_v:
        val_extras = r_v
        if s_v:
            sources.extend([x.strip() for x in s_v.split("/") if x.strip()])

    red_flags: list[str] = []
    yellow_flags: list[str] = []
    green_highlights: list[str] = []
    inflection_label = "数据待补"

    if quarters:
        q0 = quarters[0]
        rev0 = q0.get("rev_yoy")
        prof0 = q0.get("profit_yoy")
        prof1 = quarters[1].get("profit_yoy") if len(quarters) > 1 else None
        if prof0 is not None and rev0 is not None:
            if prof0 >= 20 and (prof1 is None or prof0 >= prof1):
                inflection_label = "业绩加速"
                green_highlights.append(f"{q0['period']} 利润同比 {prof0:+.1f}%（加速）")
            elif prof0 > 0 and rev0 > 0:
                inflection_label = "稳健增长"
                green_highlights.append(f"{q0['period']} 营收/利润双增")
            elif rev0 > 0 and prof0 <= 0:
                inflection_label = "增收不增利"
                yellow_flags.append(f"{q0['period']} 营收 {rev0:+.1f}% 但利润 {prof0:+.1f}%（增收不增利）")
            elif prof0 <= -25:
                inflection_label = "业绩明显承压"
                red_flags.append(f"{q0['period']} 利润同比下滑 {prof0:.1f}%")
            else:
                inflection_label = "业绩偏弱"
                yellow_flags.append(f"{q0['period']} 利润同比 {prof0:+.1f}%")
        if q0.get("roe") is not None and q0["roe"] >= 10:
            green_highlights.append(f"ROE 达 {q0['roe']:.1f}%")
        if q0.get("eps") is not None and q0.get("ocf_ps") is not None:
            if q0["eps"] > 0 and q0["ocf_ps"] < 0:
                yellow_flags.append(f"现金流背离：EPS ¥{q0['eps']:.2f} 为正但每股现金流 ¥{q0['ocf_ps']:.2f} 为负")
            elif q0["ocf_ps"] > q0["eps"] > 0:
                green_highlights.append("现金流充沛（高于每股收益）")

    if pledge:
        pr = pledge["ratio_pct"]
        if pr >= 30.0:
            red_flags.append(f"高质押雷区：股权质押比例达 {pr:.2f}%")
        elif pr >= 15.0:
            yellow_flags.append(f"关注质押：股权质押比例 {pr:.2f}%")
        elif pr < 5.0:
            green_highlights.append(f"质押极低（{pr:.2f}%）")

    if lifts:
        max_lift = max(lifts, key=lambda x: x["ratio_pct"])
        if max_lift["ratio_pct"] >= 5.0:
            red_flags.append(f"大额解禁：{max_lift['date']} 将解禁总股本 {max_lift['ratio_pct']:.2f}%")
        elif max_lift["ratio_pct"] >= 1.0:
            yellow_flags.append(f"近期解禁：{max_lift['date']} 将解禁 {max_lift['ratio_pct']:.2f}%")

    if hf.get("reduce_count_180d", 0) >= 2:
        yellow_flags.append(f"近半年股东减持记录 {hf['reduce_count_180d']} 笔")
    elif hf.get("increase_count_180d", 0) >= 1 and hf.get("reduce_count_180d", 0) == 0:
        green_highlights.append(f"近半年股东增持 {hf['increase_count_180d']} 笔")

    fc = hf.get("forecast")
    if fc and fc.get("type"):
        ft = fc["type"]
        if any(k in ft for k in ("首亏", "续亏", "预减", "略减")):
            yellow_flags.append(f"最新业绩预告：{ft}（{fc.get('notice_date', '')}）")
        elif any(k in ft for k in ("预增", "扭亏", "略增")):
            green_highlights.append(f"最新业绩预告：{ft}")

    valuation = _build_buyer_valuation(c, quarters, val_extras, is_etf=False)
    vgrade = valuation.get("valuation_grade")
    if vgrade == "overvalued":
        red_flags.append(f"买方估值严重透支（{valuation['company_type_label']}）：{valuation['plain_note']}")
    elif vgrade == "rich":
        yellow_flags.append(f"估值偏高（{valuation['company_type_label']}）：{valuation['plain_note']}")
    elif vgrade == "undervalued":
        green_highlights.append(f"买方估值占优（{valuation['company_type_label']}）：{valuation['valuation_label']}")

    if red_flags:
        grade = "danger"
        verdict_label = f"高风险 · 触发 {len(red_flags)} 项红灯"
        plain_summary = f"存在明显基本面/事件雷区（{red_flags[0]}），小白建议优先回避或等风险落地。"
    elif len(yellow_flags) >= 2:
        grade = "caution"
        verdict_label = f"偏谨慎 · {len(yellow_flags)} 项黄灯提示"
        plain_summary = f"没有硬伤红灯，但需留意「{yellow_flags[0]}」等黄灯项，控制仓位不追高。"
    else:
        grade = "pass"
        verdict_label = "排雷通过 · 未见明显硬伤"
        plain_summary = (
            f"当前未发现高质押或大额解禁硬雷，财报状态为「{inflection_label}」；仍需配合 K 线买点与止损纪律。"
        )

    res = {
        "ok": True,
        "code": c,
        "is_etf": False,
        "grade": grade,
        "verdict_label": verdict_label,
        "plain_summary": plain_summary,
        "inflection_label": inflection_label,
        "red_flags": red_flags,
        "yellow_flags": yellow_flags,
        "green_highlights": green_highlights,
        "quarters": quarters,
        "business_mix": biz_mix,
        "pledge": pledge,
        "upcoming_lifts": lifts,
        "holder_activity": {
            "reduce_count_180d": hf.get("reduce_count_180d", 0),
            "increase_count_180d": hf.get("increase_count_180d", 0),
            "latest_change": hf.get("latest_change"),
        },
        "forecast": fc,
        "valuation": valuation,
        "sources_used": list(dict.fromkeys(sources)),
        "fetched_at": fetched_at,
    }
    with _LOCK:
        _AUDIT_CACHE[c] = (now_ts, res)
    return res


def _fetch_margin_balance() -> dict[str, Any]:
    qs = urllib.parse.urlencode(
        {
            "reportName": "RPTA_RZRQ_LSHJ",
            "columns": "DIM_DATE,RZYE,RZJME,RZRQYE",
            "pageSize": "12",
            "sortColumns": "DIM_DATE",
            "sortTypes": "-1",
        }
    )
    data = _get_json(f"{DATACENTER_URL}?{qs}", referer="https://data.eastmoney.com/", timeout=6.0)
    rows = ((data or {}).get("result") or {}).get("data") or []
    valid = [r for r in rows if r.get("RZYE") is not None]
    if not valid:
        return {"ok": False, "series": []}
    valid = valid[:10]
    series = [
        {
            "date": str(r.get("DIM_DATE") or "")[:10],
            "balance_yi": round(float(r["RZYE"]) / 1e8, 1),
            "net_buy_yi": round(float(r.get("RZJME") or 0.0) / 1e8, 2),
        }
        for r in reversed(valid)
    ]
    latest = series[-1]
    sum_5d = round(sum(x["net_buy_yi"] for x in series[-5:]), 2)
    if sum_5d > 50:
        trend_label = "杠杆资金明显加仓"
    elif sum_5d < -50:
        trend_label = "杠杆资金偏谨慎流出"
    else:
        trend_label = "杠杆资金基本平稳"
    return {
        "ok": True,
        "date": latest["date"],
        "balance_yi": latest["balance_yi"],
        "net_buy_yi": latest["net_buy_yi"],
        "trend_5d_yi": sum_5d,
        "trend_label": trend_label,
        "series": series,
        "source": "东财两融汇总",
    }


def _fetch_exchange_etf_shares(db: Any) -> dict[str, Any]:
    now_d = cal.now_cn().date()
    sse_map: dict[str, tuple[str, float, str]] = {}
    sse_date = ""
    for delta in range(0, 7):
        d_s = (now_d - timedelta(days=delta)).isoformat()
        try:
            qs = urllib.parse.urlencode(
                {"sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L", "STAT_DATE": d_s}
            )
            data = _get_json(f"{SSE_ETF_URL}?{qs}", referer="https://www.sse.com.cn/", timeout=6.0)
            rows = (data or {}).get("result") or []
            if rows:
                sse_date = d_s
                for r in rows:
                    sc = str(r.get("SEC_CODE") or "").strip()
                    vol = _to_float(r.get("TOT_VOL"))
                    if sc and vol is not None:
                        sse_map[sc] = (str(r.get("SEC_NAME") or sc), vol, d_s)
                break
        except Exception:
            continue

    sz_map: dict[str, tuple[str, float, str]] = {}
    try:
        for page in (1, 2, 3):
            qs = urllib.parse.urlencode(
                {"SHOWTYPE": "JSON", "CATALOGID": "1945", "TABKEY": "tab1", "PAGENO": str(page), "PAGESIZE": "100"}
            )
            data = _get_json(f"{SZSE_ETF_URL}?{qs}", referer="https://fund.szse.cn/", timeout=6.0)
            if not isinstance(data, list) or not data:
                break
            rows = data[0].get("data") or []
            for r in rows:
                raw_code = re.sub(r"<[^>]+>", "", str(r.get("sys_key") or "")).strip()
                raw_name = re.sub(r"<[^>]+>", "", str(r.get("kzjcurl") or "")).strip()
                vol = _to_float(r.get("dqgm"))
                if raw_code and vol is not None:
                    sz_map[raw_code] = (raw_name, vol, sse_date or now_d.isoformat())
            if all(c in sz_map for c, _, ex in WATCH_ETFS if ex == "sz"):
                break
    except Exception:
        pass

    snap_date = sse_date or now_d.isoformat()
    hist_raw = db.read_state(ETF_SHARES_HIST_KEY) or {}
    days_map: dict[str, dict[str, float]] = hist_raw.get("days") if isinstance(hist_raw.get("days"), dict) else {}
    cur_shares: dict[str, float] = {}
    for code, _, ex in WATCH_ETFS:
        hit = sse_map.get(code) if ex == "sh" else sz_map.get(code)
        if hit:
            cur_shares[code] = round(hit[1] / 10000.0, 2)  # 万份 -> 亿份

    if cur_shares:
        days_map[snap_date] = cur_shares
        keep_keys = sorted(days_map.keys())[-15:]
        days_map = {k: days_map[k] for k in keep_keys}
        try:
            db.save_state(ETF_SHARES_HIST_KEY, {"days": days_map})
        except Exception:
            pass

    prev_keys = sorted([k for k in days_map.keys() if k < snap_date])
    prev_map = days_map[prev_keys[-1]] if prev_keys else {}
    prev_date = prev_keys[-1] if prev_keys else ""

    items: list[dict[str, Any]] = []
    for code, fallback_name, ex in WATCH_ETFS:
        hit = sse_map.get(code) if ex == "sh" else sz_map.get(code)
        if not hit:
            continue
        shares_yi = round(hit[1] / 10000.0, 2)
        prev_v = prev_map.get(code)
        delta_yi = round(shares_yi - prev_v, 2) if prev_v is not None else None
        items.append(
            {
                "code": code,
                "name": fallback_name,
                "exchange": "上交所" if ex == "sh" else "深交所",
                "shares_yi": shares_yi,
                "delta_yi": delta_yi,
            }
        )
    items.sort(key=lambda x: -(x["shares_yi"] or 0.0))
    return {
        "ok": bool(items),
        "date": snap_date,
        "prev_date": prev_date,
        "items": items[:8],
        "source": "上交所 & 深交所官方",
    }


def _recent_trading_days(count: int = 10) -> list[str]:
    """返回截至当前最近 count 个 A 股交易日（升序 YYYY-MM-DD）。"""
    from . import radar
    now = cal.now_cn()
    try:
        cur = date.fromisoformat(radar.trade_day(now))
    except Exception:
        cur = now.date()
    days: list[str] = []
    for _ in range(40):
        if cal.is_trading_day(cur):
            days.append(cur.isoformat())
            if len(days) >= count:
                break
        cur -= timedelta(days=1)
    days.reverse()
    return days


def _backfill_emotion_days(db: Any, days: list[str]) -> int:
    """自动回填缺失的近 10 日涨停归档；已收盘历史日永久缓存只抓一次。"""
    if not days:
        return 0
    from . import radar
    now = cal.now_cn()
    try:
        today_td = radar.trade_day(now)
    except Exception:
        today_td = now.date().isoformat()
    missing: list[str] = []
    for d in days:
        try:
            st = db.read_state(f"radar:pool:{d}") or {}
        except Exception:
            st = {}
        val = st.get("value") if isinstance(st.get("value"), dict) else st
        has_rows = bool(val.get("rows")) if isinstance(val, dict) else False
        if d < today_td:
            if has_rows:
                continue
        else:
            fetched_s = str(val.get("fetched") or "") if isinstance(val, dict) else ""
            attempt_s = str(st.get("attempt") or "")
            if has_rows and fetched_s >= f"{d} 15:05:00":
                continue
            if has_rows and attempt_s:
                try:
                    age = (now.replace(tzinfo=None) - datetime.strptime(attempt_s, "%Y-%m-%d %H:%M:%S")).total_seconds()
                    if 0 <= age < 120:
                        continue
                except Exception:
                    pass
        missing.append(d)
    if not missing:
        return 0
    filled = 0
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(radar.pool, db, d): d for d in missing}
        try:
            for fut in as_completed(futs, timeout=6.0):
                try:
                    res = fut.result()
                    if isinstance(res, dict) and res.get("rows"):
                        filled += 1
                except Exception:
                    continue
        except FuturesTimeoutError:
            pass
    return filled


def _compute_yesterday_premium(
    prev_day: str,
    prev_rows: list[dict[str, Any]],
    latest_day: str,
) -> dict[str, Any]:
    """用腾讯批量行情计算昨日涨停标的今日平均溢价率与接力赚钱效应。"""
    codes = list(
        dict.fromkeys(
            normalize_code(str(r.get("code") or ""))
            for r in (prev_rows or [])
            if re.fullmatch(r"\d{6}", normalize_code(str(r.get("code") or "")))
        )
    )[:60]
    if not codes:
        return {"ok": False, "prev_day": prev_day, "latest_day": latest_day, "sample_count": 0}
    quotes = _fetch_tencent_valuation_quotes(codes)
    pcts = [float(q["pct"]) for q in quotes.values() if q.get("pct") is not None]
    if not pcts:
        return {"ok": False, "prev_day": prev_day, "latest_day": latest_day, "sample_count": 0}
    sorted_pcts = sorted(pcts)
    avg_p = round(sum(pcts) / len(pcts), 2)
    med_p = round(sorted_pcts[len(sorted_pcts) // 2], 2)
    pos_r = round(sum(1 for x in pcts if x > 0) / len(pcts) * 100.0, 1)
    big_loss = sum(1 for x in pcts if x <= -5.0)
    big_win = sum(1 for x in pcts if x >= 5.0)
    if avg_p >= 2.0 and pos_r >= 60.0:
        grade, label = "strong", "接力赚钱效应强"
    elif avg_p <= -1.5 or pos_r <= 35.0:
        grade, label = "cold", "核按钮亏钱效应"
    else:
        grade, label = "neutral", "接力分化震荡"
    return {
        "ok": True,
        "prev_day": prev_day,
        "latest_day": latest_day,
        "sample_count": len(pcts),
        "avg_premium_pct": avg_p,
        "median_premium_pct": med_p,
        "positive_ratio_pct": pos_r,
        "big_loss_count": big_loss,
        "big_win_count": big_win,
        "feedback_grade": grade,
        "feedback_label": label,
        "source": "腾讯实时行情",
    }


def _compute_emotion_curve(db: Any, *, backfill: bool = True) -> dict[str, Any]:
    if backfill:
        try:
            _backfill_emotion_days(db, _recent_trading_days(10))
        except Exception:
            pass
    rows_out: list[dict[str, Any]] = []
    try:
        with db._lock:
            sql_rows = db._conn.execute(
                "SELECT key, value FROM kv_settings WHERE key LIKE 'radar:pool:%' ORDER BY key DESC LIMIT 12"
            ).fetchall()
    except Exception:
        sql_rows = []

    parsed: list[tuple[str, list[dict[str, Any]]]] = []
    for k, vj in sql_rows:
        day_s = str(k).replace("radar:pool:", "")
        try:
            obj = json.loads(vj or "{}")
            val = obj.get("value") if isinstance(obj.get("value"), dict) else obj
            rlist = val.get("rows") or []
            if rlist:
                parsed.append((day_s, rlist))
        except Exception:
            continue
    parsed.sort(key=lambda x: x[0])

    prev_lu = 0
    for day_s, rlist in parsed[-10:]:
        lu = len(rlist)
        streak = sum(1 for r in rlist if int(r.get("height") or 1) >= 2)
        max_h = max((int(r.get("height") or 1) for r in rlist), default=0)
        promo = round(streak / prev_lu * 100.0, 1) if prev_lu > 0 else None
        rows_out.append(
            {
                "date": day_s,
                "limit_up": lu,
                "streak": streak,
                "max_height": max_h,
                "promotion_rate_pct": promo,
            }
        )
        prev_lu = lu

    yesterday_premium: dict[str, Any] = {"ok": False}
    if len(parsed) >= 2:
        try:
            yesterday_premium = _compute_yesterday_premium(parsed[-2][0], parsed[-2][1], parsed[-1][0])
        except Exception:
            yesterday_premium = {"ok": False}

    if rows_out:
        last = rows_out[-1]
        if last["limit_up"] >= 70 and last["max_height"] >= 5:
            emo = "活跃进攻"
        elif last["limit_up"] >= 40:
            emo = "震荡修复"
        elif last["limit_up"] >= 20:
            emo = "偏冷防守"
        else:
            emo = "冰点谨慎"
        if (
            yesterday_premium.get("ok")
            and float(yesterday_premium.get("avg_premium_pct") or 0.0) <= -2.0
            and last["limit_up"] < 50
            and emo == "震荡修复"
        ):
            emo = "偏冷防守"
    else:
        emo = "待积累归档"
    return {
        "ok": bool(rows_out),
        "emotion_label": emo,
        "days": rows_out,
        "days_count": len(rows_out),
        "latest": rows_out[-1] if rows_out else None,
        "yesterday_premium": yesterday_premium,
        "source": "同花顺/本地10日涨停归档",
    }


def fetch_market_macro_pulse(db: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    """市场宏微观温度脉搏：两融余额 + 交易所官方 ETF 份额 + 近10日短线情绪与昨日涨停溢价。"""
    global _MACRO_CACHE
    now_ts = time.time()
    with _LOCK:
        if not force_refresh and _MACRO_CACHE and (now_ts - _MACRO_CACHE[0]) < MACRO_TTL:
            return _MACRO_CACHE[1]

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_m = ex.submit(_fetch_margin_balance)
        f_e = ex.submit(_fetch_exchange_etf_shares, db)
        f_em = ex.submit(_compute_emotion_curve, db, backfill=True)
        try:
            margin = f_m.result()
        except Exception:
            margin = {"ok": False, "series": []}
        try:
            etf_shares = f_e.result()
        except Exception:
            etf_shares = {"ok": False, "items": []}
        try:
            emotion = f_em.result()
        except Exception:
            emotion = {"ok": False, "emotion_label": "待积累归档", "days": [], "days_count": 0, "latest": None, "yesterday_premium": {"ok": False}}

    res = {
        "ok": True,
        "fetched_at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "margin": margin,
        "etf_shares": etf_shares,
        "emotion": emotion,
    }
    with _LOCK:
        _MACRO_CACHE = (now_ts, res)
    return res


def _guess_theme_bucket(code: str, name: str, is_etf: bool) -> str:
    n = str(name or "")
    if any(k in n for k in ("红利", "高股息", "银行", "保险", "国债")):
        return "红利/金融"
    if any(k in n for k in ("300", "500", "50", "1000", "创业板", "科创")):
        return "宽基指数"
    if any(k in n for k in ("半导体", "芯片", "电子", "科技", "AI", "算力", "软件", "通信")):
        return "科技/成长"
    if any(k in n for k in ("证券", "券商")):
        return "券商"
    if any(k in n for k in ("医药", "医疗", "消费", "酒", "家电")):
        return "消费/医药"
    if is_etf:
        return "行业ETF"
    return f"个股:{code[:2]}"


def build_portfolio_health(ctx: Any, book: str = "real") -> dict[str, Any]:
    """持仓组合四维集中度与回撤体检（不调用模型、毫秒级确定性计算）。"""
    db = ctx.db
    bkey = "paper" if str(book or "").lower() == "paper" else "real"
    rows: list[dict[str, Any]] = []
    if bkey == "paper":
        acc = db.get_account() or {}
        cash = float(acc.get("cash") or 0.0)
        for p in db.list_positions() or []:
            qty = int(p.get("qty") or 0)
            if qty <= 0:
                continue
            code = normalize_code(str(p.get("code") or ""))
            cost = float(p.get("avg_cost") or 0.0)
            sl = float(p.get("stop_loss") or 0.0)
            is_etf = bool(p.get("is_etf")) or is_etf_code(code)
            rows.append({"code": code, "name": str(p.get("name") or code), "is_etf": is_etf, "qty": qty, "cost": cost, "stop_loss": sl})
    else:
        acc = db.get_real_account() or {}
        cash = float(acc.get("cash") or 0.0)
        for h in db.list_holdings(status="open") or []:
            if str(h.get("account_type") or "real") != "real":
                continue
            qty = int(h.get("qty") or 0)
            if qty <= 0:
                continue
            code = normalize_code(str(h.get("code") or ""))
            cost = float(h.get("avg_cost") or 0.0)
            sl = float(h.get("stop_loss") or 0.0)
            is_etf = bool(h.get("is_etf")) or is_etf_code(code)
            rows.append({"code": code, "name": str(h.get("name") or code), "is_etf": is_etf, "qty": qty, "cost": cost, "stop_loss": sl})

    if not rows:
        return {
            "ok": True,
            "book": bkey,
            "score": 100,
            "grade": "empty",
            "summary": "当前账户空仓等待中，现金 100%，无集中度或回撤风险。",
            "metrics": {
                "cash": round(cash, 2),
                "total_equity": round(cash, 2),
                "holdings_mv": 0.0,
                "position_pct": 0.0,
                "max_single_pct": 0.0,
                "stop_coverage_pct": 100.0,
                "worst_loss_yuan": 0.0,
                "worst_loss_pct": 0.0,
                "holding_count": 0,
            },
            "warnings": [],
            "suggestions": ["等待绿灯买点轻仓试探，首笔建议控制在总资金 20%–30% 以内。"],
            "items": [],
        }

    # 拉取最新价（异常时回退成本价，绝不阻塞页面）
    items: list[dict[str, Any]] = []
    buckets: dict[str, float] = {}
    holdings_mv = 0.0
    covered = 0
    worst_loss_yuan = 0.0
    for r in rows:
        cur_p = r["cost"]
        try:
            ana = ctx.analyze_symbol(r["code"], period="1d", force_refresh=False)
            p_dec = float((ana.get("decision") or {}).get("last_price") or 0.0)
            if p_dec > 0:
                cur_p = p_dec
        except Exception:
            pass
        mv = cur_p * r["qty"]
        holdings_mv += mv
        has_sl = r["stop_loss"] > 0
        if has_sl:
            covered += 1
            loss = max(0.0, (cur_p - r["stop_loss"]) * r["qty"])
        else:
            loss = mv * 0.08  # 无止损按 8% 估算保守风险
        worst_loss_yuan += loss
        bname = _guess_theme_bucket(r["code"], r["name"], r["is_etf"])
        buckets[bname] = buckets.get(bname, 0.0) + mv
        items.append({**r, "price": round(cur_p, 3 if r["is_etf"] else 2), "mv": round(mv, 2), "bucket": bname, "has_stop": has_sl, "est_risk_yuan": round(loss, 2)})

    total_eq = max(holdings_mv + cash, 1e-6)
    pos_pct = holdings_mv / total_eq * 100.0
    max_single_mv = max(x["mv"] for x in items)
    max_single_pct = max_single_mv / total_eq * 100.0
    top_bucket_name, top_bucket_mv = max(buckets.items(), key=lambda kv: kv[1])
    top_bucket_pct = top_bucket_mv / max(holdings_mv, 1e-6) * 100.0
    stop_cov_pct = covered / len(items) * 100.0
    worst_loss_pct = worst_loss_yuan / total_eq * 100.0

    for x in items:
        x["weight_pct"] = round(x["mv"] / total_eq * 100.0, 1)

    warnings: list[str] = []
    suggestions: list[str] = []

    # 四维评分（各 25 分）
    s_pos = 25 if pos_pct <= 60 else (18 if pos_pct <= 80 else 10)
    if pos_pct > 80:
        warnings.append(f"总仓位高达 {pos_pct:.1f}%，现金缓冲偏薄")
        suggestions.append("留出至少 20% 机动现金，避免大盘回调时被动挨打。")

    s_single = 25 if max_single_pct <= 25 else (18 if max_single_pct <= 35 else 8)
    if max_single_pct > 35:
        top_it = max(items, key=lambda x: x["mv"])
        warnings.append(f"单票过于集中：{top_it['name']} 占总资产 {max_single_pct:.1f}%（超过 35% 警戒线）")
        suggestions.append(f"逢高可适当减持 {top_it['name']}，将单票权重控回 25% 以内。")

    s_div = 25 if (len(items) == 1 or top_bucket_pct <= 55) else (16 if top_bucket_pct <= 75 else 8)
    if len(items) >= 2 and top_bucket_pct > 60:
        warnings.append(f"行业/主题扎堆：「{top_bucket_name}」占持仓 {top_bucket_pct:.1f}%，容易同涨同跌")
        suggestions.append("分散搭配不同相关性品种（如宽基/红利低波 ETF 平衡成长股）。")

    s_stop = round(25 * (stop_cov_pct / 100.0))
    if stop_cov_pct < 100:
        missing = [x["name"] for x in items if not x["has_stop"]]
        warnings.append(f"{len(missing)} 只持仓未设止损线：{'、'.join(missing[:3])}")
        suggestions.append("每笔持仓务必补齐硬止损价，明确最坏亏损金额。")
    elif worst_loss_pct > 5.0:
        s_stop = max(10, s_stop - 8)
        warnings.append(f"全部同时触发止损时，最大回撤约 ¥{worst_loss_yuan:.0f}（占总资金 {worst_loss_pct:.1f}%）")

    score = max(0, min(100, s_pos + s_single + s_div + s_stop))
    if score >= 80:
        grade = "good"
        summary = f"组合健康（{score} 分）：仓位、分散度与止损保护整体均衡。"
    elif score >= 60:
        grade = "caution"
        summary = f"组合尚可但需留意（{score} 分）：存在 {len(warnings)} 项可优化风险点。"
    else:
        grade = "danger"
        summary = f"组合风险偏高（{score} 分）：建议优先补齐止损并降低集中度。"

    return {
        "ok": True,
        "book": bkey,
        "score": score,
        "grade": grade,
        "summary": summary,
        "metrics": {
            "cash": round(cash, 2),
            "total_equity": round(total_eq, 2),
            "holdings_mv": round(holdings_mv, 2),
            "position_pct": round(pos_pct, 1),
            "max_single_pct": round(max_single_pct, 1),
            "top_bucket": top_bucket_name,
            "top_bucket_pct": round(top_bucket_pct, 1),
            "stop_coverage_pct": round(stop_cov_pct, 1),
            "worst_loss_yuan": round(worst_loss_yuan, 2),
            "worst_loss_pct": round(worst_loss_pct, 2),
            "holding_count": len(items),
        },
        "warnings": warnings,
        "suggestions": suggestions or ["当前风控纪律良好，按计划执行止盈止损即可。"],
        "items": items,
    }


def _score_metrics(pos_pct: float, max_single_pct: float, top_bucket_pct: float, stop_cov_pct: float, worst_loss_pct: float, count: int) -> int:
    s_pos = 25 if pos_pct <= 60 else (18 if pos_pct <= 80 else 10)
    s_single = 25 if max_single_pct <= 25 else (18 if max_single_pct <= 35 else 8)
    s_div = 25 if (count <= 1 or top_bucket_pct <= 55) else (16 if top_bucket_pct <= 75 else 8)
    s_stop = round(25 * (stop_cov_pct / 100.0))
    if stop_cov_pct >= 100 and worst_loss_pct > 5.0:
        s_stop = max(10, s_stop - 8)
    return max(0, min(100, s_pos + s_single + s_div + s_stop))


def build_portfolio_rebalance(ctx: Any, book: str = "real") -> dict[str, Any]:
    """根据四维体检结果生成精确到 100 股的可执行调仓方案及前后分数对比。"""
    db = ctx.db
    bkey = "paper" if str(book or "").lower() == "paper" else "real"
    health = build_portfolio_health(ctx, book=bkey)
    m = health.get("metrics") or {}
    items = [dict(x) for x in (health.get("items") or [])]
    before_score = int(health.get("score") or 100)
    total_eq = float(m.get("total_equity") or 0.0)
    cash = float(m.get("cash") or 0.0)

    if not items or total_eq <= 0:
        return {
            "ok": True,
            "book": bkey,
            "before_score": before_score,
            "projected_score": before_score,
            "score_gain": 0,
            "before_position_pct": 0.0,
            "projected_position_pct": 0.0,
            "before_max_single_pct": 0.0,
            "projected_max_single_pct": 0.0,
            "released_cash_yuan": 0.0,
            "actions": [],
            "summary": "当前空仓，无需调仓。",
        }

    locked_map: dict[str, int] = {}
    if bkey == "paper":
        try:
            for p in db.list_positions() or []:
                locked_map[normalize_code(str(p.get("code") or ""))] = int(p.get("locked_qty") or 0)
        except Exception:
            pass

    risk_cfg = db.get_risk_config()
    default_sl_pct = float(risk_cfg.get("default_stop_loss_pct") or 3.0) / 100.0
    actions: list[dict[str, Any]] = []
    trim_by_code: dict[str, int] = {}
    stop_updates: dict[str, float] = {}
    released_cash = 0.0

    sim_items = {x["code"]: dict(x) for x in items}
    for x in items:
        code = x["code"]
        locked = locked_map.get(code, 0)
        sellable = max(0, int(x["qty"]) - locked)
        x["sellable_qty"] = sellable
        sim_items[code]["sellable_qty"] = sellable
        if not x["has_stop"] and float(x.get("price") or 0) > 0:
            prec = 3 if x.get("is_etf") else 2
            new_sl = round(float(x["price"]) * (1.0 - default_sl_pct), prec)
            stop_updates[code] = new_sl
            sim_items[code]["stop_loss"] = new_sl
            sim_items[code]["has_stop"] = True
            actions.append({
                "type": "SET_STOP",
                "code": code,
                "name": x["name"],
                "is_etf": bool(x.get("is_etf")),
                "price": float(x["price"]),
                "stop_loss": new_sl,
                "qty": sellable if sellable >= 100 else int(x["qty"]),
                "pending_t1": sellable < 100,
                "released_yuan": 0.0,
                "reason": f"缺失止损线，按 -{default_sl_pct*100:.1f}% 补齐硬止损保护 ¥{new_sl}",
            })

    # 1) 单票超 30% 减仓至约 25%
    for x in sorted(items, key=lambda it: -float(it.get("weight_pct") or 0.0)):
        code = x["code"]
        price = float(x.get("price") or 0.0)
        if price <= 0 or float(x.get("weight_pct") or 0.0) <= 30.0:
            continue
        target_mv = total_eq * 0.25
        excess_mv = max(0.0, float(x["mv"]) - target_mv)
        raw_lots = int(round(excess_mv / (price * 100.0)))
        if raw_lots < 1 and excess_mv >= price * 100.0:
            raw_lots = 1
        max_lots = max(0, (int(x["qty"]) - 100) // 100)
        trim_lots = min(raw_lots, max_lots)
        if trim_lots < 1:
            continue
        trim_qty = trim_lots * 100
        sellable = sim_items[code]["sellable_qty"]
        rel = round(trim_qty * price, 2)
        trim_by_code[code] = trim_by_code.get(code, 0) + trim_qty
        sim_items[code]["qty"] = max(0, int(sim_items[code]["qty"]) - trim_qty)
        sim_items[code]["mv"] = round(sim_items[code]["qty"] * price, 2)
        released_cash += rel
        actions.append({
            "type": "TRIM",
            "code": code,
            "name": x["name"],
            "is_etf": bool(x.get("is_etf")),
            "price": price,
            "stop_loss": float(sim_items[code].get("stop_loss") or 0.0),
            "qty": trim_qty,
            "pending_t1": sellable < trim_qty,
            "released_yuan": rel,
            "reason": f"单票占比 {x['weight_pct']}% 过高，减仓 {trim_qty} 股降至约 25%（释放 ¥{rel:.0f}）" + ("（今日 T+1 锁定，次日执行）" if sellable < trim_qty else ""),
        })

    # 2) 若减仓后总仓位仍 > 75%，继续按最大权重减至 ≤ 75%
    def _proj_mv() -> float:
        return sum(float(it["mv"]) for it in sim_items.values())

    target_total_mv = total_eq * 0.75
    for _ in range(len(sim_items) + 1):
        cur_mv = _proj_mv()
        if cur_mv <= target_total_mv:
            break
        candidates = [it for it in sim_items.values() if int(it["qty"]) >= 200 and float(it.get("price") or 0) > 0]
        if not candidates:
            break
        largest = max(candidates, key=lambda it: float(it["mv"]))
        price = float(largest["price"])
        need_mv = cur_mv - target_total_mv
        need_lots = int((need_mv + price * 100.0 - 1e-6) // (price * 100.0))
        max_lots = max(0, (int(largest["qty"]) - 100) // 100)
        trim_lots = min(max(1, need_lots), max_lots)
        if trim_lots < 1:
            break
        trim_qty = trim_lots * 100
        code = largest["code"]
        sellable = largest["sellable_qty"]
        rel = round(trim_qty * price, 2)
        largest["qty"] = int(largest["qty"]) - trim_qty
        largest["mv"] = round(largest["qty"] * price, 2)
        trim_by_code[code] = trim_by_code.get(code, 0) + trim_qty
        released_cash += rel
        existing_act = next((a for a in actions if a["type"] == "TRIM" and a["code"] == code), None)
        if existing_act:
            existing_act["qty"] += trim_qty
            existing_act["released_yuan"] = round(existing_act["released_yuan"] + rel, 2)
            existing_act["pending_t1"] = sellable < existing_act["qty"]
            existing_act["reason"] = f"降低单票与总仓位至 ≤75%，合计建议减仓 {existing_act['qty']} 股（释放 ¥{existing_act['released_yuan']:.0f}）" + ("（含 T+1 锁定份额）" if existing_act["pending_t1"] else "")
        else:
            actions.append({
                "type": "TRIM",
                "code": code,
                "name": largest["name"],
                "is_etf": bool(largest.get("is_etf")),
                "price": price,
                "stop_loss": float(largest.get("stop_loss") or 0.0),
                "qty": trim_qty,
                "pending_t1": sellable < trim_qty,
                "released_yuan": rel,
                "reason": f"总仓位偏高，减仓 {trim_qty} 股压降至 ≤75%（释放 ¥{rel:.0f}）" + ("（今日 T+1 锁定，次日执行）" if sellable < trim_qty else ""),
            })

    proj_mv = _proj_mv()
    proj_eq = max(proj_mv + cash + released_cash, 1e-6)
    proj_pos_pct = proj_mv / proj_eq * 100.0
    proj_max_single_pct = max((float(it["mv"]) for it in sim_items.values()), default=0.0) / proj_eq * 100.0
    proj_buckets: dict[str, float] = {}
    proj_loss = 0.0
    proj_cov = 0
    for it in sim_items.values():
        b = _guess_theme_bucket(it["code"], it["name"], bool(it.get("is_etf")))
        proj_buckets[b] = proj_buckets.get(b, 0.0) + float(it["mv"])
        if it.get("has_stop") and float(it.get("stop_loss") or 0) > 0:
            proj_cov += 1
            proj_loss += max(0.0, (float(it["price"]) - float(it["stop_loss"])) * int(it["qty"]))
        else:
            proj_loss += float(it["mv"]) * 0.08
    proj_top_bucket_pct = (max(proj_buckets.values()) / max(proj_mv, 1e-6) * 100.0) if (proj_buckets and proj_mv > 0) else 0.0
    proj_stop_cov = proj_cov / len(sim_items) * 100.0
    proj_loss_pct = proj_loss / proj_eq * 100.0
    projected_score = _score_metrics(proj_pos_pct, proj_max_single_pct, proj_top_bucket_pct, proj_stop_cov, proj_loss_pct, len(sim_items))
    gain = projected_score - before_score

    if actions:
        summary = (
            f"共 {len(actions)} 项优化：体检分预计 {before_score} → {projected_score}（{gain:+d}），"
            f"总仓位 {m.get('position_pct', 0):.1f}% → {proj_pos_pct:.1f}%，预计释放现金 ¥{released_cash:.0f}"
        )
    else:
        summary = "当前组合结构均衡，无需调整。"

    return {
        "ok": True,
        "book": bkey,
        "before_score": before_score,
        "projected_score": projected_score,
        "score_gain": gain,
        "before_position_pct": round(float(m.get("position_pct") or 0.0), 1),
        "projected_position_pct": round(proj_pos_pct, 1),
        "before_max_single_pct": round(float(m.get("max_single_pct") or 0.0), 1),
        "projected_max_single_pct": round(proj_max_single_pct, 1),
        "released_cash_yuan": round(released_cash, 2),
        "actions": actions,
        "summary": summary,
    }


def apply_paper_rebalance(ctx: Any) -> dict[str, Any]:
    """一键将调仓优化方案写入模拟盘条件单（仅限 broker_mode='paper'，绝不触碰实盘）。"""
    db = ctx.db
    if db.get_risk_config().get("emergency_stop"):
        return {"ok": False, "error": "急停已开启，暂停生成模拟盘调仓条件单"}

    plan = build_portfolio_rebalance(ctx, book="paper")
    actions = plan.get("actions") or []
    if not actions:
        return {"ok": True, "created_orders": [], "skipped_existing": [], "projected_score": plan["projected_score"], "summary": "当前模拟盘无需调仓"}

    existing_sell: set[tuple[str, str]] = set()
    try:
        for od in db.list_condition_orders(broker_mode="paper") or []:
            if str(od.get("status") or "") == "active" and str(od.get("side") or "").upper() == "SELL":
                existing_sell.add((normalize_code(str(od.get("code") or "")), str(od.get("order_type") or "")))
    except Exception:
        pass

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for act in actions:
        code = act["code"]
        qty = int(act.get("qty") or 0)
        if qty < 100:
            continue
        if act["type"] == "TRIM":
            key = (code, "TAKE_PROFIT")
            if key in existing_sell:
                skipped.append({"code": code, "name": act["name"], "reason": "已有模拟减仓挂单"})
                continue
            oid = db.add_condition_order({
                "code": code,
                "name": act["name"],
                "is_etf": bool(act.get("is_etf")),
                "order_type": "TAKE_PROFIT",
                "side": "SELL",
                "trigger_price": float(act["price"]),
                "qty": qty,
                "stop_loss": float(act.get("stop_loss") or 0.0),
                "status": "active",
                "broker_mode": "paper",
                "source": "portfolio_rebalance",
                "note": str(act.get("reason") or "组合调仓减仓")[:100],
            })
            existing_sell.add(key)
            created.append({"id": oid, "type": "TRIM", "code": code, "name": act["name"], "qty": qty, "trigger_price": float(act["price"])})
        elif act["type"] == "SET_STOP":
            sl_p = float(act["stop_loss"])
            try:
                with db.transaction(immediate=True):
                    db._conn.execute("UPDATE positions SET stop_loss = ? WHERE code = ? AND stop_loss <= 0", (sl_p, code))
            except Exception:
                pass
            key = (code, "STOP_LOSS")
            if key in existing_sell:
                skipped.append({"code": code, "name": act["name"], "reason": "已有模拟止损挂单"})
                continue
            oid = db.add_condition_order({
                "code": code,
                "name": act["name"],
                "is_etf": bool(act.get("is_etf")),
                "order_type": "STOP_LOSS",
                "side": "SELL",
                "trigger_price": sl_p,
                "qty": qty,
                "stop_loss": sl_p,
                "status": "active",
                "broker_mode": "paper",
                "source": "portfolio_rebalance",
                "note": str(act.get("reason") or "组合体检补齐止损")[:100],
            })
            existing_sell.add(key)
            created.append({"id": oid, "type": "SET_STOP", "code": code, "name": act["name"], "qty": qty, "trigger_price": sl_p})

    summary = f"已写入 {len(created)} 笔模拟盘调仓/止损条件单" + (f"（跳过重复 {len(skipped)} 笔）" if skipped else "")
    return {
        "ok": True,
        "created_orders": created,
        "skipped_existing": skipped,
        "projected_score": plan["projected_score"],
        "summary": summary,
    }

