"""行情故障演练。仅使用合成名单、内存缓存和本地报价。"""
import io
import time
import unittest
import urllib.parse
import zipfile
from contextlib import nullcontext
from datetime import datetime, timedelta
from unittest.mock import patch

from backend import market_snapshot as ms, market_universe as universe

NOW = datetime(2026, 12, 23, 17)


class Cache:
    def __init__(self):
        self.data = {}

    def get_kline_cache(self, key):
        return self.data.get(key)

    def set_kline_cache(self, key, value):
        self.data[key] = (value, time.time())

    def record_review(self, *args):
        pass

    def transaction(self, **kwargs):
        return nullcontext()


def xlsx(etf):
    rows = (("基金代码", "基金类别", "上市日期"), ("158001", "ETF", "2026-01-05")) if etf else (
        ("A股代码", "A股上市日期"), ("000001", "2020-05-06"))
    xml = '<worksheet xmlns="urn:xlsx"><sheetData>'
    for i, values in enumerate(rows, 1):
        xml += "<row>" + "".join(f'<c r="{col}{i}" t="inlineStr"><is><t>{v}</t></is></c>'
                                for col, v in zip("ABC", values)) + "</row>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", xml + "</sheetData></worksheet>")
    return buf.getvalue()


def quote(sym, *, price="10.123", stamp="20261223161500", flag="", volume="100", wrong=False):
    fields = [""]*62
    fields[1:4] = ["样本", "000099" if wrong else sym[2:], price]
    fields[30], fields[32] = stamp, "1.20"
    fields[35], fields[36], fields[40] = price+"/"+volume+"/101230", volume, flag
    fields[61] = "ETF" if sym[2] in "15" else "GP-A"
    return 'v_'+sym+'="'+"~".join(fields)+'";'


class PublicQuotes(unittest.TestCase):
    def setUp(self):
        self.cache = Cache()
        self.options = {}
        self.fault = ""
        self.count = 0
        for obj in (patch("socket.socket.connect", side_effect=AssertionError("offline")),
                    patch("urllib.request.urlopen", side_effect=AssertionError("offline")),
                    patch.object(ms, "now_cn", return_value=NOW),
                    patch.object(ms, "_http_get_json", side_effect=self.get),
                    patch.object(ms, "record_data_capability"), patch("time.sleep")):
            obj.start()
            self.addCleanup(obj.stop)

    def get(self, url, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if "eastmoney.com" in url:
            raise ConnectionResetError("测试主页断开")
        if "szse.cn" in url:
            etf = query["CATALOGID"] == ["1105"]
            if kwargs["fmt"] == "bytes":
                return xlsx(etf)
            return [dict(metadata=dict(recordcount=2 if self.fault == "list" else 1,
                                       catalogid=query["CATALOGID"][0], subname="2026-12-23"))]
        if "sse.com.cn" in url:
            board = query.get("STOCK_TYPE", ["ETF"])[0]
            if board == "ETF":
                row = dict(fundCode="530001", fundType="00", subClass="01", listingDate="20260105")
            else:
                row = dict(A_STOCK_CODE="600001" if board == "1" else "688001",
                           STOCK_TYPE=board, LIST_DATE="20260105")
            return dict(pageHelp=dict(pageCount=1, total=1, pageNo=2 if self.fault == "page" else 1),
                        result=[row])
        self.assertTrue(url.startswith("https://qt.gtimg.cn/q="))
        self.count += 1
        if self.fault == "down":
            raise TimeoutError()
        syms = url.split("=")[1].split(",")
        lines = [quote(sym, **(self.options if i == 0 else {})) for i, sym in enumerate(syms)]
        if self.fault == "missing" or self.fault == "retry" and self.count == 1:
            lines.pop()
        if self.fault == "duplicate":
            lines.append(lines[0])
        if self.fault == "foreign":
            lines.append(quote("sh600099"))
        return "\n".join(lines)

    def pull(self, scope="ashare"):
        return ms.fetch_market_snapshot(self.cache, scope=scope, force_refresh=True)

    def test_full_and_scoped(self):
        for scope, codes in (("etf", {"158001", "530001"}), ("ashare", {"000001", "600001", "688001"})):
            result = self.pull(scope)
            self.assertTrue(result["ok"], result["meta"])
            self.assertEqual({r["code"] for r in result["rows"]}, codes)
            self.assertEqual(result["meta"]["source"], universe.SOURCE)
            self.assertEqual(result["meta"]["priced_count"], len(codes))
            self.assertEqual(result["meta"]["coverage_pct"], 100)
            self.assertEqual(result["meta"]["price_dates"], ["2026-12-23"])
            for r in result["rows"]:
                self.assertEqual((r["price"], r["amount"], r["volume"]), (10.123, 101230, 100))
                self.assertEqual(r["is_etf"], scope == "etf")
        self.assertEqual(len(self.cache.data), 4)

    def test_incomplete_preserves_last(self):
        for scope in ("ashare", "etf"):
            good = self.pull(scope)
            for fault in ("down", "missing", "duplicate", "foreign", "list", "page"):
                self.fault = fault
                bad = self.pull(scope)
                self.assertFalse(bad["ok"], fault)
                self.assertFalse(bad["meta"]["complete"])
                self.assertEqual(bad["rows"], [])
                self.assertEqual(bad["last_complete_meta"], good["meta"])
                self.assertEqual(ms.fetch_market_snapshot(self.cache, scope=scope)["meta"], good["meta"])
            self.fault = ""
            self.assertNotEqual(self.pull(scope)["meta"]["batch_id"], good["meta"]["batch_id"])

    def test_bad_quotes(self):
        for options in (dict(price="-", flag="S"), dict(price="0"), dict(price="NaN"),
                        dict(stamp=""), dict(stamp="20261222153000"), dict(stamp="20261223180000"),
                        dict(volume=""), dict(wrong=True)):
            self.options = options
            result = self.pull()
            self.assertFalse(result["ok"], options)
            self.assertFalse(result["rows"])

    def test_suspended_and_no_trade(self):
        for opts, cause in ((dict(flag="S"), "suspended"), (dict(volume="0"), "zero_volume")):
            self.options = opts
            r = self.pull()
            self.assertTrue(r["ok"])
            filtered = ms.filter_market_snapshot(r["rows"], min_amount=0)
            self.assertEqual(filtered["excluded"][cause], 1)
            self.assertEqual(filtered["passed_count"], 2)

    def test_retry_and_midnight(self):
        self.fault = "retry"
        result = self.pull()
        self.assertTrue(result["ok"])
        self.assertEqual(result["meta"]["retries"], 1)
        meta, rows = universe.fetch_backup("etf", NOW, self.get, lambda: NOW+timedelta(days=1))
        self.assertFalse(meta["complete"])
        self.assertFalse(rows)

    def test_all_transports_offline(self):
        with patch.object(ms, "_http_get_json", side_effect=TimeoutError()):
            result = self.pull("etf")
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"], [])

    def test_pre_open_cache_and_new_session(self):
        key = "market_snapshot:complete:v1:etf"
        cached = dict(ok=True, rows=[], meta=dict(complete=True, batch_id="prior",
                      finished_at="2026-12-23 09:29:45", price_dates=["2026-12-22"]))
        self.cache.set_kline_cache(key, cached)
        with patch.object(ms, "now_cn", return_value=NOW.replace(hour=9, minute=29, second=55)):
            self.assertTrue(ms.fetch_market_snapshot(self.cache, scope="etf")["from_cache"])
        with patch.object(ms, "now_cn", return_value=NOW.replace(hour=9, minute=30)):
            self.fault = "down"
            fresh = ms.fetch_market_snapshot(self.cache, scope="etf")
            self.assertFalse(fresh["ok"])
            self.assertFalse(fresh["from_cache"])
            self.assertEqual(fresh["last_complete_meta"]["batch_id"], "prior")
        self.fault = ""
        self.assertTrue(ms.fetch_market_snapshot(self.cache, scope="etf")["ok"])
        self.assertNotEqual(self.cache.get_kline_cache(key)[0]["meta"]["batch_id"], "prior")

    def test_transport_failure_and_first_page(self):
        from http.client import IncompleteRead, BadStatusLine
        for error in (IncompleteRead(b"partial"), BadStatusLine("bad"), TimeoutError()):
            with patch.object(ms, "_http_get_json", side_effect=error):
                result = self.pull()
                self.assertFalse(result["ok"])
                self.assertFalse(result["meta"]["complete"])
        def empty(url, **kwargs):
            return {"data": None} if "eastmoney.com" in url else self.get(url, **kwargs)
        with patch.object(ms, "_http_get_json", side_effect=empty):
            self.assertTrue(self.pull()["ok"])

    def test_stale_primary_after_open(self):
        from backend.calendar_cn import CN_TZ
        prior = int((NOW-timedelta(days=1)).replace(tzinfo=CN_TZ).timestamp())
        old = dict(data=dict(total=1, diff=[dict(f12="600001", f2=10, f124=prior)]))
        with patch.object(ms, "_http_get_json", return_value=old):
            self.assertFalse(self.pull()["ok"])

    def test_suspension_transport_degrades_without_500(self):
        from http.client import IncompleteRead
        from types import SimpleNamespace
        self.cache.get_risk_config = lambda: {}
        with patch.object(ms, "fetch_suspension_list", side_effect=IncompleteRead(b"")):
            r = ms.get_layered_market_screener(SimpleNamespace(db=self.cache), scope="etf")
        self.assertTrue(r["ok"])
        self.assertFalse(r["suspension_ok"])
