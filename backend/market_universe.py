"""按沪深交易所代码表分批核实腾讯报价。只使用公开数据，全部 I/O 由调用者提供。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import http.client
import io
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

from .calendar_cn import is_calendar_known, is_trading_day
from .etf_data import _SSE_HEADERS, _SZSE_HEADERS
from .market import HEADERS

SOURCE = "sse_szse_list+tencent_quote"
_SZ = "https://www.szse.cn/api/report/ShowReport"
_SH = "https://query.sse.com.cn/"
_TX = "https://qt.gtimg.cn/q="
_BATCH = 60


def _read(get, url, headers, *, fmt="json"):
    for attempt in range(2):
        try:
            return get(url, timeout=12, headers=headers, fmt=fmt), attempt
        except (OSError, http.client.HTTPException):
            if attempt:
                raise
            time.sleep(0.4)


def _listed(symbols, symbol, listed, kind, today):
    if not re.fullmatch(r"(?:sh|sz)[0-9]{6}", symbol) or symbol in symbols:
        raise ValueError(f"交易所名单代码异常或重复 {symbol[:8]}")
    day = datetime.strptime(listed.replace("-", ""), "%Y%m%d").date()
    if day > today:
        raise ValueError(f"{symbol} 上市日在未来，请核对名单")
    symbols[symbol] = kind


def _sh_list(get, scope, today, symbols, meta):
    for board in (("ETF",) if scope == "etf" else ("1", "8")):
        if board == "ETF":
            endpoint = "commonSoaQuery.do"
            params = dict(sqlId="FUND_LIST", fundType="00")
        else:
            endpoint = "sseQuery/commonQuery.do"
            params = dict(sqlId="COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L", STOCK_TYPE=board,
                          COMPANY_STATUS="2,4,5,7,8", REG_PROVINCE="", CSRC_CODE="",
                          STOCK_CODE="", type="inParams")
        total = pages = 0
        size = 500
        page = 1
        while page == 1 or page <= pages:
            query = {**params, "isPagination": "true", "pageHelp.pageSize": size,
                     "pageHelp.pageNo": page, "pageHelp.beginPage": page,
                     "pageHelp.endPage": page, "pageHelp.cacheSize": 1}
            data, retries = _read(get, _SH+endpoint+"?"+urllib.parse.urlencode(query), _SSE_HEADERS)
            meta["list_retries"] += retries
            ph, rows = data["pageHelp"], data["result"]
            if page == 1:
                total, pages = int(ph["total"]), int(ph["pageCount"])
            if (not 0 < total <= 20000 or pages != math.ceil(total/size)
                    or (int(ph["pageNo"]), int(ph["total"]), int(ph["pageCount"])) != (page, total, pages)
                    or not isinstance(rows, list) or len(rows) != min(size, total-(page-1)*size)):
                raise ValueError(f"沪市 {board} 名单第 {page} 页缺行或总量变化")
            for row in rows:
                if board == "ETF":
                    code = row["fundCode"]
                    if row["fundType"] != "00" or not code.startswith("5"):
                        raise ValueError("沪市 ETF 名单类型不符")
                    kind = "money_etf" if row["subClass"] in ("05", "07") else "etf"
                    _listed(symbols, "sh"+code, row["listingDate"], kind, today)
                else:
                    code = row["A_STOCK_CODE"]
                    if row["STOCK_TYPE"] != board or not code.startswith("60" if board == "1" else "68"):
                        raise ValueError("沪市股票名单板块不符")
                    kind = "cdr" if code.startswith("689") else "ashare"
                    _listed(symbols, "sh"+code, row["LIST_DATE"], kind, today)
            page += 1
        meta["list_counts"]["sse_"+board] = total
        meta["list_pages"] += pages


def _xlsx_rows(raw):
    # 深交所导出的工作表用 inlineStr 保存代码，必须保留前导零。
    with zipfile.ZipFile(io.BytesIO(raw)) as book:
        info = book.getinfo("xl/worksheets/sheet1.xml")
        if info.file_size > 32*1024*1024:
            raise ValueError("深市工作表过大")
        with book.open(info) as stream:
            for _, elem in ET.iterparse(stream):
                if elem.tag.endswith("}row"):
                    row = {}
                    for cell in elem.findall("{*}c"):
                        column = re.sub(r"[0-9]+$", "", cell.attrib["r"])
                        row[column] = "".join(cell.itertext()).strip()
                    yield row
                    elem.clear()


def _sz_list(get, scope, today, symbols, meta):
    etf = scope == "etf"
    params = "&CATALOGID=" + ("1105&TABKEY=tab1&selectJjlb=ETF" if etf else "1110&TABKEY=tab1")
    params += "&PAGENO=1"
    result, retries = _read(get, _SZ+"/data?SHOWTYPE=JSON"+params, _SZSE_HEADERS)
    meta["list_retries"] += retries
    header = result[0]["metadata"]
    total = int(header["recordcount"])
    listed_day = date.fromisoformat(header["subname"].strip())
    if (not 0 < total <= 20000 or header["catalogid"] != ("1105" if etf else "1110")
            or listed_day > today or listed_day < last_session(today)):
        raise ValueError("深市名单日期、总数或类型异常")
    raw, retries = _read(get, _SZ+"?SHOWTYPE=xlsx"+params, _SZSE_HEADERS, fmt="bytes")
    meta["list_retries"] += retries
    rows = _xlsx_rows(raw)
    titles = next(rows, {})
    pos = {title: column for column, title in titles.items()}
    key, start = ("基金代码", "上市日期") if etf else ("A股代码", "A股上市日期")
    count = 0
    for row in rows:
        code = row[pos[key]]
        if etf and (row[pos["基金类别"]] != "ETF" or not code.startswith("15")):
            raise ValueError("深市 ETF 名单类型不符")
        if not etf and not code.startswith(("00", "30")):
            raise ValueError("深市 A 股代码不符")
        _listed(symbols, "sz"+code, row[pos[start]], scope, today)
        count += 1
    if count != total:
        raise ValueError(f"深市名单文件行数 {count} 与接口声明 {total} 不一致")
    meta["list_counts"]["szse"] = total
    meta["szse_list_date"] = listed_day.isoformat()
    meta["list_pages"] += 1


def last_session(day):
    for _ in range(32):
        if not is_calendar_known(day):
            break
        if is_trading_day(day):
            return day
        day -= timedelta(days=1)
    raise ValueError("交易日历未覆盖，不能确认报价所属日")


def expected_day(now):
    day = now.date()
    return last_session(day if now.hour*100 + now.minute >= 930 else day-timedelta(days=1)).isoformat()


def _num(raw):
    try:
        n = float(raw)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _quote(symbol, fields, kind):
    etf = kind in ("etf", "money_etf")
    if (len(fields) <= 61 or fields[2] != symbol[2:] or not fields[1].strip()
            or (fields[61] != "ETF" if etf else not fields[61].startswith("GP-A"))):
        raise ValueError("行情代码、品种或字段异常")
    if not re.fullmatch(r"[0-9]{14}", fields[30]):
        raise ValueError("源时间无效")
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
    price, pct, vol = (_num(fields[i]) for i in (3, 32, 36))
    # 腾讯第 35 项为现价/手数/成交额（元），第 37 项为取整万元。
    amount = _num(fields[35].split("/")[2]) if fields[35].count("/") == 2 else None
    if price is None or price <= 0:
        raise ValueError("缺少有效报价")
    if vol is None or vol < 0 or amount is None or amount < 0 or pct is None:
        raise ValueError("成交量、金额或涨跌幅无效")
    return dict(code=symbol[2:], name=fields[1].strip(), exchange=symbol[:2], instrument=kind,
                is_etf=etf, price=price, pct=pct, volume=vol, amount=amount,
                turnover=_num(fields[38]), pe_dyn=None, pe_ttm=_num(fields[39]), pb=_num(fields[46]),
                market_time=stamp.isoformat(" "), price_date=stamp.date().isoformat(),
                source="tencent_quote", currency="CNY", price_unit="元", volume_unit="手",
                amount_unit="元", adjust="none", suspended=fields[40] == "S",
                quote_flag=fields[40], zero_volume=vol == 0)


def _batch(get, requested, universe):
    rows, seen, errors = {}, set(), []
    duplicates = raw_count = retries = 0
    for attempt in range(2):
        try:
            text = get(_TX+",".join(requested), headers=HEADERS, fmt="gbk", timeout=8)
        except (OSError, http.client.HTTPException):
            if attempt:
                return {}, 0, 0, ["行情连接中断"], requested, retries
            text = ""
        rows, seen, errors = {}, set(), []
        raw_count = duplicates = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            raw_count += 1
            match = re.fullmatch(r'v_((?:sh|sz)[0-9]{6})="([^"]*)";?', line.strip())
            if not match or match[1] not in requested:
                errors.append("未知响应或多余代码")
                continue
            sym = match[1]
            if sym in seen:
                duplicates += 1
                continue
            seen.add(sym)
            try:
                rows[sym] = _quote(sym, match[2].split("~"), universe[sym])
            except ValueError as exc:
                errors.append(f"{sym} {exc}")
        missing = sorted(set(requested)-seen)
        if not missing or attempt or duplicates or errors:
            return rows, raw_count, duplicates, errors, missing, retries
        # 缺行时重新取整批，避免拼接前次响应。
        retries += 1
        time.sleep(0.4)


def fetch_backup(scope, started, get, clock):
    """完整名单与批量报价严格一一对应。失败返回分母与异常摘要，不交付部分列表。"""
    symbols, rows = {}, {}
    meta = dict(source=SOURCE, list_counts={}, list_pages=0, list_retries=0, retries=0,
                declared_total=0, raw_count=0, duplicate_count=0, excluded_scope_count=0,
                invalid_count=0, missing_count=0, pages_expected=0, pages_fetched=0,
                priced_count=0, unique_count=0, coverage_pct=None, price_dates=[],
                missing_codes=[], invalid_examples=[], complete=False, error="")
    try:
        _sz_list(get, scope, started.date(), symbols, meta)
        _sh_list(get, scope, started.date(), symbols, meta)
        total = sum(meta["list_counts"].values())
        meta.update(declared_total=total, ashare_count=sum(v == "ashare" for v in symbols.values()),
                    money_etf_count=sum(v == "money_etf" for v in symbols.values()),
                    cdr_count=sum(v == "cdr" for v in symbols.values()))
        if not total or len(symbols) != total:
            raise ValueError("交易所名单数与唯一代码数不符")
        ordered = sorted(symbols)
        chunks = [ordered[i:i+_BATCH] for i in range(0, total, _BATCH)]
        meta["pages_expected"] = len(chunks)
        # 限制并发和请求量。首批完全断开时不再发起后续请求。
        def merge(result):
            valid, raw, dup, errors, missing, retries = result
            rows.update(valid)
            meta["pages_fetched"] += int(raw > 0)
            meta["raw_count"] += raw
            meta["duplicate_count"] += dup
            meta["invalid_count"] += len(errors)
            meta["invalid_examples"].extend(errors[:max(0, 8-len(meta["invalid_examples"]))])
            meta["missing_codes"].extend(missing)
            meta["retries"] += retries

        merge(_batch(get, chunks[0], symbols))
        if meta["pages_fetched"]:
            with ThreadPoolExecutor(max_workers=3) as pool:
                for result in pool.map(lambda chunk: _batch(get, chunk, symbols), chunks[1:]):
                    merge(result)
        else:
            meta["missing_codes"] = ordered
        finished = clock().replace(tzinfo=None)
        dates = sorted({r["price_date"] for r in rows.values()})
        stamps = [r["market_time"] for r in rows.values()]
        meta.update(unique_count=len(rows), priced_count=len(rows), price_dates=dates,
                    missing_count=len(meta["missing_codes"]), coverage_pct=round(100*len(rows)/total, 2),
                    suspended_count=sum(r["suspended"] for r in rows.values()),
                    zero_volume_count=sum(r["zero_volume"] for r in rows.values()),
                    quote_start=min(stamps, default=""), quote_end=max(stamps, default=""))
        if (len(rows) != total or meta["raw_count"] != total or meta["invalid_count"]
                or meta["duplicate_count"] or meta["missing_count"]):
            raise ValueError(f"名单 {total} 只，报价有效 {len(rows)}，缺失 {meta['missing_count']}，"
                             f"无效 {meta['invalid_count']}，重复 {meta['duplicate_count']}")
        day = finished.date()
        if started.date() != day or dates != [expected_day(finished)]:
            raise ValueError("批次跨日、报价混日或不属于最近交易日")
        if max(stamps) > finished.isoformat(" ", timespec="seconds"):
            raise ValueError("行情源返回未来时间")
        meta["complete"] = True
        return meta, list(rows.values())
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError, RuntimeError,
            http.client.HTTPException, zipfile.BadZipFile, ET.ParseError, EOFError, OverflowError) as exc:
        meta["error"] = f"备用行情未完成（{type(exc).__name__}）" + (str(exc)[:150] if isinstance(exc, ValueError) else "")
        return meta, []
