"""盯盘只读研究链路。时钟、证券和响应均为合成数据。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from backend import calendar_cn as cal, radar, schedules
from backend.db import Database


class RadarTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "research.db")
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 24, 10, 30, 15, tzinfo=cal.CN_TZ)
        self.day = "2026-12-24"
        self.mock(patch.object(cal, "now_cn", side_effect=lambda: self.now))
        self.mock(patch("socket.socket.connect", side_effect=AssertionError("不允许联网")))
        self.request = self.mock(patch.object(radar, "_read", side_effect=self.feed))
        self.net = -200
        self.close = 10.2

    def mock(self, value):
        self.addCleanup(value.stop)
        return value.start()

    def response(self, day, n):
        stamp = datetime.fromisoformat(day+" 10:00:00").replace(tzinfo=cal.CN_TZ)
        return [dict(code=str(600000+i), name="研究"+str(i), last_limit_up_time=str(int(stamp.timestamp())),
                     high_days="4天3板" if i == 0 else "首板", reason_type="算力+算力+芯片") for i in range(n)]

    def feed(self, url):
        if url.startswith(radar.THS.split("?")[0]):
            day = datetime.strptime(url[-8:], "%Y%m%d").date().isoformat()
            count = 11 if day == self.day else 10
            return dict(status_code=0, data=dict(page=dict(page=1,total=count,count=1), info=self.response(day,count)))
        if url.startswith(radar.EM.split("?")[0]):
            rows = self.response(self.day, 11)
            return dict(data=dict(tc=11, pool=[dict(c=x["code"], lbt=100000, hybk="计算机",
                                                    lbc=2 if i == 0 else 1) for i,x in enumerate(rows)]))
        if url.startswith(radar.MINUTE):
            symbol = url.split("=")[-1]
            scale = 100 if symbol.startswith(("sh688","sh689")) else 1
            quote = ["", "样本", symbol[2:], self.close, 10, 10, 60]+[""]*23+[self.now.strftime("%Y%m%d%H%M%S")]
            quote[6] *= scale
            points = []
            for i in range(7):
                hm = (self.now+timedelta(minutes=i-5)).strftime("%H%M")
                points.append(f'{hm} {10 if i < 5 else self.close} {(i+1)*10*scale} {(i+1)*10000}')
            item = dict(qt={symbol:quote}, data=dict(date=self.now.strftime("%Y%m%d"), data=points))
            return dict(data={symbol:item})
        if url.startswith(radar.FLOW):
            values = {f"r{i}_in":100+self.net/4 for i in range(4)}
            values.update({f"r{i}_out":100 for i in range(4)})
            values.update({f"r{i}":15000 for i in range(4)})
            return dict(name="样本",trade=self.close,volume=6000,netamount=self.net,
                        opendate=str(self.now.date()),ticktime=self.now.strftime("%H:%M:%S"),**values)
        if "daykline" in url:
            return dict(data=dict(code=url.split("secid=")[1][2:8],
                                  klines=["2026-12-23,100,0,0,40,60","2026-12-24,200,0,0,100,100"]))
        raise AssertionError(url)

    def test_overview_trading_days_skip_weekend_and_stop_at_latest(self):
        monday = radar.history(self.db, "2026-12-21", "", 0)
        self.assertEqual((monday["previous"], monday["following"]), ("2026-12-18", "2026-12-22"))
        latest = radar.history(self.db, "", "", 0)
        self.assertEqual((latest["previous"],latest["following"]), ("2026-12-23", ""))

    def test_benchmarks_keep_exchange_prefix_and_expire_independently(self):
        original = radar.market_strip(self.db)
        self.assertEqual([x["symbol"] for x in original["items"]], list(radar.BENCHMARKS))
        self.assertFalse(any(x["error"] for x in original["items"]))
        self.assertEqual(self.request.call_count, 4)
        self.assertEqual(radar.market_strip(self.db), original)
        self.assertEqual(self.request.call_count, 4)
        self.close = 11
        self.assertEqual(radar.stock_preview(self.db, "000001")["last"], 11)
        self.assertEqual(radar.market_strip(self.db)["items"][0]["last"], 10.2)
        self.now += timedelta(seconds=61)
        self.assertEqual(radar.market_strip(self.db)["items"][0]["last"], 11)
        self.now += timedelta(days=1)
        self.request.side_effect = OSError("offline")
        self.assertTrue(all(x.get("error") and "last" not in x for x in radar.market_strip(self.db)["items"]))

    def test_stock_preview_and_overview_refresh_preserve_focus(self):
        radar.refresh(self.db, "600036")
        watch = self.db.list_watchlist()
        with self.assertRaises(ValueError):
            radar.stock_preview(self.db, "600000&x=1")
        self.assertEqual(radar.stock_preview(self.db, "600099")["code"], "600099")
        self.assertEqual(radar.view(self.db, None, True)["data"]["focus"], "600036")
        self.assertEqual(watch, self.db.list_watchlist())

    def test_strict_threshold_distinct_by_date_and_code(self):
        r = radar.history(self.db, "2026-12-23", self.day, 10)
        self.assertEqual(len(r["hits"]), 3)
        for h in r["hits"]:
            self.assertEqual((h["day"],h["count"],len(set(h["codes"]))), (self.day,11,11))
        self.assertFalse(radar.history(self.db, "2026-12-23", "2026-12-23", 10)["hits"])
        self.assertFalse(radar.history(self.db, self.day, self.day, 11)["hits"])
        self.assertEqual(r["days"][0]["rows"][0]["height"], 2)

    def test_mismatched_dates_and_incomplete_pages(self):
        for reason in ("date","short","duplicate"):
            rows = self.response("2026-12-23" if reason == "date" else self.day, 2)
            if reason == "duplicate":
                rows[0] = rows[1]
            self.request.side_effect = None
            self.request.return_value = dict(status_code=0,data=dict(page=dict(page=1,total=3 if reason=="short" else 2,count=1),info=rows))
            with self.assertRaises(ValueError):
                radar._ths(self.day)

    def test_not_consecutive_and_no_current_constituent_substitution(self):
        def historical(url):
            if "eastmoney" in url:
                return dict(data=dict(tc=1,pool=[dict(c="600000",lbt=94200,lbc=4,hybk="未确认行业")]))
            return self.feed(url)
        self.request.side_effect = historical
        rows = radar.pool(self.db,"2026-12-23")["rows"]
        first = next(x for x in rows if x["code"]=="600000")
        self.assertIsNone(first["height"])
        self.assertIsNone(first["industry"])
        self.assertEqual(set(first["concepts"]), {"算力","芯片"})

    def test_weekend_future_and_bounds(self):
        for a,b in [("2026-12-19","2026-12-20"), ("2026-12-25","2026-12-25"),
                    ("2026-10-15",self.day), (self.day,"2026-12-22")]:
            with self.assertRaises(ValueError):
                radar.history(self.db,a,b,10)
        self.request.assert_not_called()

    def test_shared_cache_retry_limit_and_preservation(self):
        with ThreadPoolExecutor(5) as workers:
            states = list(workers.map(lambda _:radar.cached_minute(self.db,"600036"),range(8)))
        self.assertEqual(self.request.call_count,1)
        points = states[0]["value"]["points"]
        self.assertEqual((len(points),points[-1]["hm"],points[-1]["volume"]), (6,"10:30",10))
        self.now += timedelta(minutes=1)
        self.request.side_effect = HTTPError("https://example.invalid",429,"limit",{},None)
        degraded = radar.observe_code(self.db,"600036")
        self.assertIn("限流",degraded["error"])
        self.assertEqual(degraded["points"],points)
        self.assertIsNone(degraded["flow"])
        count = self.request.call_count
        self.now += timedelta(seconds=90)
        radar.cached_minute(self.db,"600036")
        self.assertEqual(count,self.request.call_count)
        self.now += timedelta(seconds=91)
        self.request.side_effect = self.feed
        self.assertNotIn("error",radar.cached_minute(self.db,"600036"))

    def test_stale_invalid_quotes_and_flow_mismatch(self):
        quote = radar.minute("600036")
        self.assertFalse(radar.current_series(quote,self.now+timedelta(days=1)))
        self.assertFalse(radar.current_series(quote,self.now+timedelta(minutes=4)))
        self.assertEqual(radar.daily_flow("600036")["day"],"2026-12-23")
        self.request.side_effect = None
        self.request.return_value = dict(self.feed(radar.FLOW), volume=200)
        with self.assertRaises(ValueError):
            radar._flow("600036",quote)
        data=self.feed(radar.MINUTE+"sh600036")
        data["data"]["sh600036"]["qt"]["sh600036"][2]="600001"
        self.request.return_value=data
        with self.assertRaises(ValueError):
            radar.minute("600036")

    def test_background_updates_change_evidence_without_trading(self):
        db=self.db
        original = (db.get_account(),db.get_real_account(),db.list_watchlist(),db.get_risk_config())
        ctx=SimpleNamespace(db=db)
        schedules.local_tick(ctx,"radar")
        a=radar.view(db)
        self.assertEqual(len(a["runs"]),1)
        self.assertTrue(any(e["kind"]=="板块" for e in a["data"]["events"]))
        self.assertIn("资金净流出",radar.context(db,"600036")["analysis"])
        self.assertIn("算力",str(radar.context(db,"600000")))
        self.assertEqual(radar.context(db,"600000")["events"][0]["kind"],"个股")
        self.assertEqual(len(a["data"]["events"]),len(radar.refresh(db)["events"]))
        self.close=9.8
        self.net=100
        self.now+=timedelta(seconds=59)
        schedules.local_tick(ctx,"radar")
        self.assertEqual(len(radar.view(db)["runs"]),1)
        self.now+=timedelta(seconds=1)
        schedules.local_tick(ctx,"radar")
        b=radar.view(db)
        self.assertEqual(len(b["runs"]),2)
        self.assertIn("短时急跌",radar.context(db,"600036")["analysis"])
        self.assertIn("净流入",radar.context(db,"600036")["analysis"])
        self.assertEqual(original,(db.get_account(),db.get_real_account(),db.list_watchlist(),db.get_risk_config()))
        self.assertEqual(db.list_positions(),[])

    def test_pause_interval_after_hours_and_clearing_focus(self):
        db=self.db
        self.assertEqual(radar.view(db,"600008",True)["data"]["focus"],"600008")
        self.assertFalse(radar.view(db,"",True)["data"]["focus"])
        schedules.save(db,dict(radar_enabled=False,radar_interval_sec=120))
        self.assertFalse(schedules.claim(db,"radar",self.now))
        schedules.save(db,dict(radar_enabled=True))
        self.assertTrue(schedules.claim(db,"radar",self.now))
        self.assertFalse(schedules.claim(db,"radar",self.now+timedelta(seconds=119)))
        self.assertTrue(schedules.claim(db,"radar",self.now+timedelta(seconds=120)))
        with self.assertRaises(ValueError):
            schedules.save(db,dict(radar_interval_sec=59))
        self.now=self.now.replace(hour=16)
        self.request.reset_mock()
        schedules.local_tick(SimpleNamespace(db=db),"radar")
        self.assertEqual(radar.view(db)["job"]["state"],"closed")
        self.request.assert_not_called()
