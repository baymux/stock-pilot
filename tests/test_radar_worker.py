"""离线验证盯盘调度与资金口径。仅使用临时库，所有网络连接均禁止。"""
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from backend import advice, calendar_cn as cal, datasources, radar, schedules
from backend.db import Database
from backend.monitor import HoldingMonitor
import test_radar


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "radar.db"
        self.ctx = SimpleNamespace(db=Database(self.path))
        self.addCleanup(lambda: self.ctx.db.close())
        self.now = datetime(2026, 12, 24, 10, 30, 15, tzinfo=cal.CN_TZ)
        self.mock(patch("socket.socket.connect", side_effect=AssertionError("禁止联网")))
        self.mock(patch.object(cal, "now_cn", side_effect=lambda: self.now))
        self.mock(patch.object(schedules, "_worker", {}))
        self.plan = self.mock(patch.object(advice, "automate"))
        self.sample = test_radar.RadarTests()
        self.sample.day, self.sample.net, self.sample.close = "2026-12-24", -200, 10.2
        self.read = self.mock(patch.object(radar, "_read", side_effect=self.feed))
        schedules.save(self.ctx.db, {"radar_enabled": True, "radar_interval_sec": 60})

    def mock(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def feed(self, url):
        self.sample.now = self.now
        return self.sample.feed(url)

    def restart(self):
        self.ctx.db.close()
        self.ctx.db = Database(self.path)

    def runs(self):
        return self.ctx.db.read_state("runs:radar").get("rows", [])

    def test_worker_runs_without_browser_or_monitor_pool_and_restarts(self):
        # 暂停普通巡检线程，等待真实盯盘线程独立完成首轮。重复 start 不能派出第二轮。
        monitor = HoldingMonitor(self.ctx)
        saved, release = threading.Event(), threading.Event()
        finish = schedules.finish
        def capture(*args, **kwargs):
            finish(*args, **kwargs)
            saved.set()
        with patch.object(monitor, "_loop", side_effect=lambda: release.wait(5)), \
                patch.object(schedules, "finish", side_effect=capture):
            try:
                monitor.start()
                thread = monitor._radar_thread
                monitor.start()
                self.assertIs(thread, monitor._radar_thread)
                self.assertTrue(saved.wait(4))
                self.assertTrue(schedules.worker_status(self.now)["alive"])
            finally:
                monitor.stop()
                release.set()
                monitor._thread.join(2)
                monitor._radar_thread.join(2)
        self.assertFalse(thread.is_alive())
        run, = self.runs()
        self.assertEqual(run["phase"], "session")
        self.assertEqual(run["observation"]["captured"], self.ctx.db.read_state("advice:latest")["at"])
        self.assertGreater(run["observation"]["new_alerts"], 0)
        self.assertGreater(run["observation"]["valid"], 0)
        self.restart()
        self.read.reset_mock()
        self.now += timedelta(seconds=59)
        schedules.local_tick(self.ctx, "radar")
        self.read.assert_not_called()
        self.now += timedelta(seconds=1)
        schedules.local_tick(self.ctx, "radar")
        self.assertEqual(len(self.runs()), 2)
        self.assertEqual(self.runs()[0]["observation"]["new_alerts"], 0)

    def test_no_overlap_during_slow_round(self):
        entered, release = threading.Event(), threading.Event()
        def slow(db):
            entered.set()
            release.wait(4)
            raise TimeoutError()
        with patch.object(radar, "refresh", side_effect=slow) as call:
            worker = threading.Thread(target=schedules.local_tick, args=(self.ctx, "radar"))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.now += timedelta(seconds=61)
                schedules.local_tick(self.ctx, "radar")
                self.assertEqual(call.call_count, 1)
            finally:
                release.set()
                worker.join(2)
        schedules.local_tick(self.ctx, "radar")
        recovered, failed = self.runs()
        self.assertEqual(failed["state"], "failed")
        self.assertNotEqual(recovered["state"], "failed")
        self.assertTrue(recovered["retry"])
        self.assertFalse(self.ctx.db.read_state("timer:radar").get("pending"))

    def test_paused_manual_and_read_only_boundaries(self):
        db = self.ctx.db
        radar.view(db)
        self.now = self.now.replace(hour=16)
        schedules.local_tick(self.ctx, "radar")
        radar.view(db)
        schedules.save(db, {"radar_enabled": False})
        schedules.radar_close_tick(self.ctx)
        self.read.assert_not_called()
        self.assertEqual(db.read_state("timer:radar:close"), {})
        self.assertEqual(radar.view(db, "600008", True)["data"]["focus"], "600008")
        self.assertTrue(self.read.called)
        self.read.reset_mock()
        self.now += timedelta(minutes=11)
        schedules.radar_close_tick(self.ctx)
        radar.view(db)
        self.assertEqual(self.runs(), [])
        self.assertFalse(db.read_state("timer:radar"))
        self.assertFalse(db.read_state("timer:radar:close"))
        self.read.assert_not_called()
        self.plan.assert_not_called()

    def test_close_retries_bounded_persisted_and_next_day_reset(self):
        self.now = self.now.replace(hour=15, minute=4, second=59)
        with patch.object(radar, "refresh", side_effect=TimeoutError()) as call:
            schedules.radar_close_tick(self.ctx)
            call.assert_not_called()
            self.now += timedelta(seconds=1)
            for n in (1, 2, 3):
                schedules.radar_close_tick(self.ctx)
                self.assertEqual(call.call_count, n)
                self.assertEqual(self.runs()[0]["attempt"], n)
                self.assertEqual(self.runs()[0]["retry"], n > 1)
                self.restart()
                self.now += timedelta(seconds=599)
                schedules.radar_close_tick(self.ctx)
                self.assertEqual(call.call_count, n)
                self.now += timedelta(seconds=1)
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(call.call_count, 3)
            self.assertFalse(self.ctx.db.read_state("timer:radar"))
            self.now += timedelta(days=1)
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(call.call_count, 4)
            self.assertEqual(self.runs()[0]["attempt"], 1)
            self.now += timedelta(days=1)
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(call.call_count, 4)
        self.plan.assert_not_called()

    def test_close_completes_after_partial_and_stops(self):
        self.now = self.now.replace(hour=15, minute=5)
        quote = dict(code="600036", name="样本", analysis="观察", evidence=[], error="", daily=None)
        result = dict(quotes=[quote], events=[], gaps=[], pool_error="", summary="", unverified=0)
        with patch.object(radar, "refresh", return_value=result) as call:
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(self.runs()[0]["state"], "partial")
            quote["daily"] = dict(net=1)
            self.now += timedelta(minutes=10)
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(self.runs()[0]["state"], "ok")
            self.assertTrue(self.ctx.db.read_state("timer:radar:close")["done"])
            self.restart()
            self.now += timedelta(hours=1)
            schedules.radar_close_tick(self.ctx)
            self.assertEqual(call.call_count, 2)
        self.plan.assert_not_called()

    def test_auction_collection_is_separate_and_observation_only(self):
        self.now = self.now.replace(hour=14, minute=57)
        for minute in range(57, 60):
            self.now = self.now.replace(minute=minute)
            schedules.local_tick(self.ctx, "radar")
            self.assertEqual(len(self.runs()), minute-57)
            schedules.radar_auction_tick(self.ctx)
            schedules.radar_auction_tick(self.ctx)
        self.now = self.now.replace(hour=15, minute=0)
        schedules.radar_auction_tick(self.ctx)
        self.assertEqual([r["phase"] for r in self.runs()], ["auction"]*3)
        self.assertFalse(self.ctx.db.read_state("timer:radar:close"))
        self.plan.assert_not_called()

    def test_interrupted_claim_recovered_only_when_due(self):
        self.assertTrue(schedules.claim(self.ctx.db, "radar", self.now, running=True))
        self.restart()
        schedules.local_tick(self.ctx, "radar")
        self.read.assert_not_called()
        self.now += timedelta(minutes=1)
        schedules.local_tick(self.ctx, "radar")
        retry, interrupted = self.runs()
        self.assertEqual(interrupted["state"], "failed")
        self.assertIn("中断", interrupted["note"])
        self.assertTrue(retry["retry"])
        self.assertNotEqual(retry["state"], "failed")


    def test_closed_worker_dispatch_and_read_only_polls(self):
        self.now = self.now.replace(hour=15, minute=5)
        monitor = HoldingMonitor(self.ctx)
        def one_iteration(_):
            monitor.stop()
        with patch.object(monitor._stop_evt, "wait", side_effect=one_iteration):
            monitor._radar_loop()
        run, = self.runs()
        self.assertEqual(run["phase"], "close")
        self.assertEqual(run["attempt"], 1)
        self.assertFalse(self.ctx.db.read_state("timer:radar"))
        self.read.reset_mock()
        self.now += timedelta(hours=1)
        for _ in range(3):
            schedules.local_tick(self.ctx, "radar")
            radar.view(self.ctx.db)
        self.read.assert_not_called()
        self.plan.assert_not_called()

    def test_lunch_and_new_open_do_not_reuse_stale_minutes(self):
        self.now = self.now.replace(hour=12, minute=59, second=55)
        schedules.local_tick(self.ctx, "radar")
        schedules.radar_close_tick(self.ctx)
        self.read.assert_not_called()
        code = "600036"
        invalid = radar.cached_minute(self.ctx.db, code)
        self.assertIn("error", invalid)
        self.read.reset_mock()
        self.now += timedelta(seconds=10)
        fresh = radar.cached_minute(self.ctx.db, code)
        self.read.assert_called_once()
        self.assertEqual(fresh["value"]["market_time"], "2026-12-24 13:00:05")

    def test_open_skips_old_prices_but_respects_rate_limit(self):
        self.now = self.now.replace(hour=9,minute=29,second=50)
        yesterday = self.now - timedelta(days=1)
        self.ctx.db.save_state("radar:minute:600036", dict(attempt=self.now.strftime(radar.FORMAT),
            value=dict(trade_date=str(yesterday.date()),market_time=yesterday.strftime(radar.FORMAT))))
        self.read.side_effect = HTTPError("https://example.invalid",429,"limit",{},None)
        radar.cached_minute(self.ctx.db,"600000")
        self.now += timedelta(seconds=15)
        self.read.reset_mock()
        self.read.side_effect = self.feed
        radar.cached_minute(self.ctx.db,"600000")
        self.read.assert_not_called()
        self.assertEqual(radar.cached_minute(self.ctx.db,"600036")["value"]["trade_date"], self.sample.day)
        self.read.assert_called_once()

    def test_daily_net_selects_exact_close_and_rejects_partial_data(self):
        day = self.sample.day
        self.now = self.now.replace(hour=15, minute=4)
        self.assertEqual(radar.daily_flow("600036")["day"], "2026-12-23")
        self.now += timedelta(minutes=1)
        self.assertEqual(radar.daily_flow("600036")["day"], day)
        def minute(*rows):
            return dict(data=dict(code="600036", market=1, klines=list(rows)))
        self.read.side_effect = [TimeoutError(), minute(day+" 14:59,1,0,0,1,0", day+" 15:00,-30,0,0,-40,10")]
        result = radar.daily_flow("600036")
        self.assertEqual((result["source_time"], result["unit"], result["net"]), (day+" 15:00", "元", -30))
        self.assertTrue(result["fallback"])
        for row in ("2026-12-23 15:00,4,0,0,3,1", day+" 14:59,4,0,0,3,1", day+" 15:00,4,0,0,3,5"):
            self.read.side_effect = [TimeoutError(), minute(row), TimeoutError()]
            with self.assertRaises(ValueError):
                radar.daily_flow("600036")
        self.read.reset_mock()
        self.read.side_effect = HTTPError("https://example.invalid", 429, "limit", {}, None)
        with self.assertRaises(HTTPError):
            radar.daily_flow("600036")
        self.read.assert_called_once()

    def test_close_quote_requires_timestamp_and_consistent_parts(self):
        self.now = self.now.replace(hour=16)
        q = dict(f57="510300", f86=int(self.now.timestamp())-100, f135=120, f136=70, f137=50,
                 f138=60, f139=40, f140=20, f141=60, f142=30, f143=30)
        def quote(**changes):
            self.read.side_effect = [TimeoutError(), TimeoutError(), dict(data=dict(q, **changes))]
            return radar.daily_flow("510300")
        self.assertEqual(quote()["net"], 50)
        for bad in (dict(f57="510301"), dict(f86=q["f86"]-86400), dict(f86=q["f86"]+200),
                    dict(f137=30), dict(f141=50), dict(f138=65, f140=25)):
            with self.assertRaises(ValueError):
                quote(**bad)

    def test_etf_sina_amount_does_not_authorize_or_substitute(self):
        def only_sina(url):
            if "fflow" in url:
                raise TimeoutError()
            return self.feed(url)
        self.read.side_effect = only_sina
        result = radar.refresh(self.ctx.db, "510300")
        etf = next(q for q in result["quotes"] if q["code"]=="510300")
        self.assertTrue(etf["flow"]["review_only"])
        self.assertEqual(etf["flow"]["net"], -200)
        self.assertIsNone(etf["daily"])
        self.assertIn("中断", etf["daily_error"])
        rows = self.ctx.db.read_state("advice:latest")["rows"]
        row = next(x for x in rows if x["code"]=="510300")
        self.assertIsNone(row["flow"])
        signal = next(x for x in row["strategies"] if x["strategy"]=="净额方向")
        self.assertEqual(signal["direction"], "WAIT")
        data = dict(self.feed(radar.FLOW), volume=5432)
        self.read.side_effect = [data]
        with self.assertRaisesRegex(ValueError, "无法对齐"):
            radar._flow(etf["code"], etf)

    def test_dc_permission_and_unit_conversion_with_new_credential(self):
        db = self.ctx.db
        day = self.sample.day
        values = [dict(code="600036", trade_date=day, points=[dict(hm="15:00", price=10)]),
                  dict(code="510300"), dict(code="600099")]
        cfg = dict(tushare_token="synthetic-token")
        def provider(token, name, params, fields, timeout):
            self.assertEqual(name, "moneyflow_dc")
            self.assertEqual(params, {"trade_date":"20261224"})
            if token=="synthetic-token":
                return dict(code=40203)
            rows = [["600036.SH","20261224","离线",10,1.5,2,-.5],
                    ["600099.SH","20261223","旧日",10,1.5,2,-.5]]
            return dict(code=0, data=dict(fields=fields.split(","), items=rows))
        with patch.object(db, "get_datasource_config", return_value=cfg), \
                patch.object(datasources, "_tushare_call", side_effect=provider) as call:
            for _ in range(2):
                self.assertIn("权限不足", radar._dc_fallback(db, values, day))
            call.assert_called_once()
            self.assertNotIn(cfg["tushare_token"], str(db.read_state("radar:dc:"+day)))
            cfg["tushare_token"]="replacement"
            self.assertIn("600099", radar._dc_fallback(db, values, day))
            self.assertEqual(call.call_count, 2)
            self.assertEqual(values[0]["daily"]["net"], 15000)
            self.assertEqual(values[0]["daily"]["extra"], -5000)
            self.assertNotIn("daily", values[1])
            self.assertNotIn("daily", values[2])


    def test_one_symbol_error_keeps_other_quotes_and_source_times(self):
        def partial(url):
            if url == radar.MINUTE+"sh600036" or "minute/query?code=sh600036" in url:
                raise TimeoutError()
            item = self.feed(url)
            if url.startswith(radar.MINUTE):
                symbol = url.split("=")[-1]
                item["data"][symbol]["qt"][symbol][30] = "20261224103003"
            return item
        self.read.side_effect = partial
        schedules.local_tick(self.ctx, "radar")
        run, = self.runs()
        self.assertEqual(run["state"], "partial")
        info = run["observation"]
        self.assertEqual(info["valid"], info["total"]-1)
        self.assertEqual(info["quote_end"], "2026-12-24 10:30:03")
        self.assertEqual(info["minute_through"], "2026-12-24 10:30")
        self.assertEqual(info["captured"], "2026-12-24 10:30:15")
        self.assertIn("600036", run["note"])
        self.now += timedelta(seconds=60)
        self.read.side_effect = self.feed
        schedules.local_tick(self.ctx, "radar")
        latest = self.runs()[0]["observation"]
        self.assertEqual(latest["valid"], latest["total"])


    def _open_feed(self, published_at):
        self.now=self.now.replace(hour=9,minute=30,second=0)
        self.mock(patch.object(radar,"pool",return_value=dict(day=self.sample.day,rows=[],
                       error=None,fetched=self.now.strftime(radar.FORMAT))))
        def opening(url):
            item=self.feed(url)
            if url.startswith(radar.MINUTE) and self.now<published_at:
                symbol=url.split("=")[-1]
                item["data"][symbol]["qt"][symbol][30]="20261224092958"
            return item
        self.read.side_effect=opening
        def advance(seconds):
            self.now+=timedelta(seconds=seconds)
        return self.mock(patch.object(radar.time,"sleep",side_effect=advance))

    def test_open_pending_rechecks_once_without_using_future_points(self):
        sleep=self._open_feed(self.now.replace(hour=9,minute=30,second=5))
        schedules.local_tick(self.ctx,"radar")
        sleep.assert_called_once_with(6)
        run,=self.runs()
        self.assertEqual(run["started_at"],"2026-12-24 09:30:00")
        obs=run["observation"]
        self.assertEqual(obs["quote_end"],"2026-12-24 09:30:06")
        self.assertGreater(obs["valid"],0)
        self.assertEqual(len(obs["opening_retried"]),obs["valid"])
        self.assertEqual(obs["opening_pending"],[])
        self.assertEqual(obs["minute_through"],"2026-12-24 09:30")
        self.assertEqual(obs["valid"],obs["tiers_count"])

    def test_still_no_open_point_stops_analysis_until_next_tick(self):
        sleep=self._open_feed(self.now.replace(hour=9,minute=31,second=0))
        schedules.local_tick(self.ctx,"radar")
        sleep.assert_called_once_with(6)
        run,=self.runs()
        self.assertEqual(run["state"],"failed")
        obs=run["observation"]
        self.assertEqual(len(obs["opening_pending"]),obs["total"])
        self.assertEqual(obs["valid"],0)
        self.assertTrue(all(not q["points"] and not q["flow"] and "09:29:58" in q["error"]
                            for q in self.ctx.db.read_state("radar:last")["quotes"]))
        self.plan.assert_not_called()
        self.now+=timedelta(seconds=54)
        schedules.local_tick(self.ctx,"radar")
        self.assertTrue(self.runs()[0]["retry"])
        self.assertGreater(self.runs()[0]["observation"]["valid"],0)
        sleep.assert_called_once()

    def test_manual_open_check_does_not_start_background_retry(self):
        sleep=self._open_feed(self.now.replace(hour=9,minute=31,second=0))
        result=radar.view(self.ctx.db,None,True)["data"]
        self.assertTrue(result["observation"]["opening_pending"])
        sleep.assert_not_called()
        self.assertFalse(self.runs())

    def test_late_batch_timeout_next_tick_recovers_manual_and_429_still_back_off(self):
        db=self.ctx.db
        start=self.now
        schedules.local_tick(self.ctx,"radar")
        self.now=start+timedelta(seconds=90)
        self.read.side_effect=TimeoutError()
        self.assertTrue(radar.cached_minute(db,"600036")["network_error"])
        self.read.side_effect=HTTPError("https://example.invalid",429,"limit",{},None)
        self.assertTrue(radar.cached_minute(db,"600519")["restricted"])
        self.now=start+timedelta(seconds=119)
        self.read.side_effect=self.feed
        self.read.reset_mock()
        manual=radar.view(db,"600519",True)["data"]
        blocked={q["code"]:q for q in manual["quotes"]}
        self.assertIn("超时",blocked["600036"]["error"])
        self.assertIsNone(blocked["600036"]["flow"])
        self.assertFalse(any("minute/query?code=sh600036" in c.args[0] for c in self.read.call_args_list))
        self.now+=timedelta(seconds=1)
        schedules.local_tick(self.ctx,"radar")
        rows={q["code"]:q for q in db.read_state("radar:last")["quotes"]}
        self.assertFalse(rows["600036"]["error"])
        self.assertTrue(rows["600036"]["flow"])
        self.assertIn("限流",rows["600519"]["error"])
        self.assertFalse(any("minute/query?code=sh600519" in c.args[0] for c in self.read.call_args_list))

    def test_tiers_time_arithmetic_units_and_cross_source_order(self):
        c="600036"
        series=radar.minute(c)
        raw=self.feed(radar.FLOW)
        def flow(**changes):
            self.read.side_effect=[dict(raw,**changes)]
            return radar._flow(c,series)
        good=flow()
        self.assertIn("&gettime=1",self.read.call_args.args[0])
        self.assertEqual((good["kind"],good["unit"],len(good["parts"])),("tiers","元",4))
        self.assertEqual(good["aligned"],["10:30:00"])
        self.assertFalse(good["review_only"])
        older_quote=dict(series,market_time="2026-12-24 10:30:10")
        self.assertTrue(radar._align_funds(good,older_quote)["review_only"])
        for bad in (dict(opendate=""),dict(opendate="2026-12-23"),dict(ticktime="10:30:16"),
                    dict(ticktime="10:27:14"),dict(r0=0),dict(r1_out=-2),dict(netamount=300),
                    dict(volume=60),dict(r2=30000),dict(r3_in=float("nan"))):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                flow(**bad)
        interval=flow(ticktime="10:29:48",volume=5500,r0=10000)
        self.assertEqual(interval["aligned"],["10:29:00","10:30:00"])
        self.assertTrue(interval["review_only"])
        with self.assertRaises(ValueError):
            flow(ticktime="10:29:48",volume=5500,r0=30000)
        self.assertEqual(radar._flow_cutoff(self.now.replace(hour=12),self.sample.day),
                         datetime(2026,12,24,11,30))

    def test_tiers_regression_and_expiry_do_not_reuse_last_good(self):
        db=self.ctx.db
        first=radar.observe_code(db,"600036")
        self.assertTrue(first["flow"])
        self.now+=timedelta(seconds=60)
        def older(url):
            if url.startswith(radar.FLOW):
                return dict(self.feed(url),ticktime="10:30:00",trade=10,volume=5000,r0=5000)
            if "ssx_ggzj_fszs" in url:
                return ["0",[]]
            return self.feed(url)
        self.read.side_effect=older
        stale=radar.observe_code(db,"600036")
        self.assertIsNone(stale["flow"])
        self.assertIn("回退",stale["flow_gap"])
        self.assertIsNone(stale["minute_funds"])

    def test_minute_cumulative_separate_from_tiers_coverage_and_decision(self):
        row=dict(opendate=self.sample.day,ticktime="10:30:00",trade=10.2,inamount=24000,
                 outamount=18000,netamount=6000,ratioamount=.1)
        def separate(url):
            if url.startswith((radar.FLOW,radar.FLOW_WEB)):
                return dict(self.feed(radar.FLOW),ticktime="10:24:52")
            if "ssx_ggzj_fszs" in url:
                return ["2",[dict(row,ticktime="10:31:00"),row]]
            return self.feed(url)
        self.read.side_effect=separate
        schedules.local_tick(self.ctx,"radar")
        job,=self.runs()
        self.assertEqual(job["state"],"partial")
        obs=job["observation"]
        self.assertEqual(obs["tiers_count"],0)
        self.assertEqual(obs["tiers_times"],{})
        self.assertEqual(obs["minute_net_count"],obs["total"])
        data=self.ctx.db.read_state("radar:last")
        self.assertEqual(len(data["gaps"]),obs["total"])
        for q in data["quotes"]:
            self.assertIsNone(q["flow"])
            self.assertIn("180 秒",q["flow_gap"])
            self.assertNotIn("净流入",q["analysis"])
            c=q["minute_funds"]
            self.assertTrue(c["review_only"])
            self.assertNotIn("parts",c)
            self.assertEqual(c["source_time"],"2026-12-24 10:30:00")
            self.assertEqual(c["fetched"],"2026-12-24 10:30:15")
            self.assertEqual(c["net"],6000)
        rows=self.ctx.db.read_state("advice:latest")["rows"]
        self.assertTrue(rows)
        for rec in rows:
            self.assertIsNone(rec["flow"])
            signal=next(x for x in rec["strategies"] if x["strategy"]=="净额方向")
            self.assertEqual(signal["direction"],"WAIT")
        series=radar.minute("600036")
        for change in (dict(opendate="2026-12-23"),dict(ticktime="10:31:00"),dict(ticktime="10:27:00"),
                       dict(ratioamount=.12),dict(netamount=5900),dict(trade=9.8)):
            self.read.side_effect=[["1",[dict(row,**change)]]]
            with self.subTest(change=change),self.assertRaises(ValueError):
                radar._minute_funds("600036",series)

    def test_official_tiers_wrapper_accepts_json_only(self):
        prefix=b"/*<script>location.href='//sina.com';</script>*/\n"
        raw=self.feed(radar.FLOW)
        payload=json.dumps(raw,ensure_ascii=False).encode("gb18030")
        wrapped=b"var moneyFlowData=("+payload+b");"
        self.assertEqual(radar._web_funds_json(prefix+wrapped),raw)
        for value in (b"",prefix,wrapped[:-1],wrapped+b"anything()",b"var other=("+payload+b");",
                      b"var moneyFlowData=([]);",b"var moneyFlowData=(call());",wrapped+b" "*16384):
            with self.assertRaises(ValueError):
                radar._web_funds_json(value)

    def test_only_delayed_equity_may_use_complete_official_response(self):
        def delayed(url):
            if url.startswith(radar.FLOW):
                return dict(self.feed(url),ticktime="10:24:52",netamount=-200)
            if url.startswith(radar.FLOW_WEB):
                return dict(self.feed(radar.FLOW),r0_in=350,netamount=100)
            if "ssx_ggzj_fszs" in url:
                return ["0",[]]
            return self.feed(url)
        self.read.side_effect=delayed
        db=self.ctx.db
        with patch.object(db,"list_watchlist",return_value=[dict(code="510300"),dict(code="600036")]), \
                patch.object(radar,"pool",return_value=dict(day=self.sample.day,rows=[],error=None,
                             fetched=self.now.strftime(radar.FORMAT))):
            schedules.local_tick(self.ctx,"radar")
        actual={q["code"]:q for q in db.read_state("radar:last")["quotes"]}
        self.assertIsNone(actual["510300"]["flow"])
        f=actual["600036"]["flow"]
        self.assertEqual((f["incoming"],f["outgoing"],f["net"]),(500,400,100))
        self.assertEqual(f["parts"][0]["incoming"],350)
        self.assertEqual(f["source_time"],"2026-12-24 10:30:15")
        self.assertEqual(f["primary_source_time"],"2026-12-24 10:24:52")
        self.assertTrue(f["review_only"])
        self.assertEqual(self.runs()[0]["observation"]["tiers_rechecked"],["600036"])
        self.assertTrue(all(row["flow"] is None for row in db.read_state("advice:latest")["rows"]))
        self.assertEqual([c.args[0] for c in self.read.call_args_list if c.args[0].startswith(radar.FLOW_WEB)],
                         [radar.FLOW_WEB+"sh600036&gettime=1"])
        self.now+=timedelta(seconds=61)
        self.read.reset_mock()
        radar.view(db,"600036",True)
        self.assertFalse(any(c.args[0].startswith(radar.FLOW_WEB) for c in self.read.call_args_list))

    def test_official_recheck_budget_and_failed_validation(self):
        raw=self.feed(radar.FLOW)
        old=dict(raw,ticktime="10:24:52")
        series=radar.minute("600036")
        with patch.object(radar._budget,"web_rechecks",threading.Semaphore(5),create=True), \
                patch.object(radar._budget,"deadline",float("inf"),create=True):
            for bad in (dict(old),dict(raw,volume=20),dict(raw,r1_in=120),dict(raw,opendate="2026-12-23"),
                        dict(raw,name="名称不符")):
                self.read.side_effect=[old,bad]
                with self.assertRaisesRegex(ValueError,"个股页复核未通过"):
                    radar._flow("600036",series)
            self.read.reset_mock()
            self.read.side_effect=[old]
            with self.assertRaises(radar.DelayedTiers):
                radar._flow("600036",series)
            self.read.assert_called_once()
        self.assertEqual(radar.MAX_WEB_RECHECKS,5)

    def test_no_official_retry_on_denial_or_conflict_and_honor_backoff(self):
        raw=self.feed(radar.FLOW)
        series=radar.minute("600036")
        with patch.object(radar._budget,"web_rechecks",threading.Semaphore(5),create=True), \
                patch.object(radar._budget,"deadline",float("inf"),create=True):
            for bad in (HTTPError("https://example.invalid",403,"denied",{},None),TimeoutError(),
                        dict(raw,volume=20),dict(raw,ticktime="10:24:52",name="名称不符"),
                        dict(raw,opendate="2026-12-23")):
                self.read.reset_mock()
                self.read.side_effect=[bad]
                with self.assertRaises((ValueError,OSError)):
                    radar._flow("600036",series)
                self.read.assert_called_once()
            self.read.reset_mock()
            self.read.side_effect=[dict(raw,ticktime="10:24:52"),HTTPError("https://example.invalid",429,"limit",{},None)]
            for _ in range(2):
                f,reason,invalid=radar._funds_observation(self.ctx.db,series,"tiers")
                self.assertIsNone(f)
                self.assertIn("限流",reason)
                self.assertFalse(invalid)
                self.now+=timedelta(seconds=60)
            self.assertEqual(self.read.call_count,2)

    def test_tier_diagnostics_never_serialize_response_or_exception_values(self):
        secret="https://example.invalid/private?key=MASK_SENTINEL&session=NO_LOG"
        raw=self.feed(radar.FLOW)
        missing=dict(raw)
        del missing["r2_in"]
        cases=[
            (json.JSONDecodeError(secret,secret,0),"JSON 解析失败"),
            (UnicodeDecodeError("utf8",b"secret",0,1,secret),"字符编码异常"),
            (missing,"字段缺失 · r2_in"),
            (dict(raw,r1_out=None),"字段为空 · r1_out"),
            (dict(raw,r3={"key":secret}),"字段类型错误 · r3"),
            (dict(raw,r0_in=True),"字段类型错误 · r0_in"),
            (dict(raw,volume=secret),"数字格式错误 · volume"),
            (dict(raw,netamount="nan"),"数值非有限 · netamount"),
            (dict(raw,ticktime=secret),"时间格式错误 · ticktime"),
            (dict(raw,opendate=secret),"时间格式错误 · opendate"),
            (dict(raw,name=[secret]),"字段类型错误 · name"),
            (KeyError(secret),"必需字段缺失"),
            (ValueError("新浪"+secret),"来源数据格式异常"),
            (TypeError(secret),"字段类型错误"),
        ]
        for value,label in cases:
            with self.subTest(label=label):
                series=radar.minute("600036")
                self.read.side_effect=[value]
                f,gap,invalid=radar._funds_observation(self.ctx.db,series,"tiers")
                self.assertIsNone(f)
                self.assertTrue(invalid)
                self.assertIn(label,gap)
                cache=self.ctx.db.read_state("radar:flow:tiers:600036")
                self.assertEqual(cache["error"],gap)
                self.assertNotIn("value",cache)
                self.assertNotRegex(str(cache),r"example\.invalid|MASK_SENTINEL|NO_LOG|https?:|key=")
                self.now+=timedelta(seconds=61)
                self.read.side_effect=self.feed

    def test_automatic_job_preserves_safe_field_diagnostic_through_fallback(self):
        secret="https://example.invalid/?token=NEVER_LOG"
        def invalid(url):
            if url.startswith(radar.FLOW):
                return dict(self.feed(url),ticktime="10:24:52")
            if url.startswith(radar.FLOW_WEB):
                return dict(self.feed(radar.FLOW),r2_out=secret)
            if "ssx_ggzj_fszs" in url:
                return ["1",[dict(opendate=self.sample.day,ticktime="10:30:00",trade=10.2,
                                  inamount=secret,outamount=1,netamount=1,ratioamount=.1)]]
            return self.feed(url)
        self.read.side_effect=invalid
        db=self.ctx.db
        schedules.local_tick(self.ctx,"radar")
        run,=self.runs()
        self.assertEqual(run["state"],"partial")
        gaps=run["observation"]["tiers_gaps"]
        self.assertIn("个股页复核未通过",gaps["600036"])
        self.assertIn("数字格式错误 · r2_out",gaps["600036"])
        q=next(q for q in db.read_state("radar:last")["quotes"] if q["code"]=="600036")
        self.assertIsNone(q["flow"])
        self.assertEqual(q["flow_gap"],gaps["600036"])
        self.assertIn("数字格式错误 · inamount",q["minute_funds_gap"])
        self.assertIsNone(q["minute_funds"])
        for table,column in (("kv_settings","value"),("review_journal","payload")):
            for row in db._conn.execute(f"SELECT {column} FROM {table}"):
                self.assertNotRegex(row[0],r"NEVER_LOG|example\.invalid|\?token=")

    def test_same_timestamp_conflicts_are_distinct_from_missing_quote_or_time(self):
        c="600036"
        series=radar.minute(c)
        value=radar._sina_funds(c)
        same=dict(series,quote_amount=60000)
        self.assertEqual(radar._align_funds(value,same)["aligned"],["10:30:15"])
        for change,label in ((dict(shares=6101),"同刻成交量不符"),
                             (dict(tick_price=10.3),"同刻价格不符"),
                             (dict(total=62000),"同刻累计成交额不符"),
                             (dict(total=62000,tick_price=10.3,shares=6101),"同刻成交量、价格、累计成交额不符")):
            with self.subTest(label=label),self.assertRaisesRegex(ValueError,label):
                radar._align_funds(dict(value,**change),same)
        for field,label in ((None,"金额字段缺失"),("10.2/60/NOT_FOR_LOGGING","金额字段格式错误"),
                            ("10.2/50/60000","报价成交量不符"),("10.2/60/0","成交额无效")):
            raw=self.feed(radar.MINUTE+"sh600036")
            raw["data"]["sh600036"]["qt"]["sh600036"].extend([""]*4+[field])
            self.read.side_effect=[raw]
            q=radar.minute(c)
            self.assertNotIn("NOT_FOR_LOGGING",str(q))
            with self.assertRaisesRegex(ValueError,"同刻腾讯报价.*"+label):
                radar._align_funds(dict(value,shares=6101),q)
        with self.assertRaisesRegex(ValueError,"无可匹配时点，资金晚于腾讯报价"):
            radar._align_funds(dict(value,shares=6101),dict(same,market_time="2026-12-24 10:30:12"))
        mid=dict(value,source_time=self.sample.day+" 10:29:45",shares=5500,total=55000)
        self.assertTrue(radar._align_funds(mid,same)["review_only"])
        for change,label in ((dict(shares=7000),"相邻时点成交量不符"),
                             (dict(tick_price=11),"相邻时点价格不符"),
                             (dict(total=68000),"相邻时点累计成交额不符")):
            with self.subTest(label=label),self.assertRaisesRegex(ValueError,label):
                radar._align_funds(dict(mid,**change),same)

    def _fund_rows(self):
        opening=self.now.replace(hour=9,minute=30,second=0)
        afternoon=opening.replace(hour=13,minute=0)
        return [dict(opendate=self.sample.day,ticktime=(start+timedelta(minutes=i)).strftime("%H:%M:%S"),
                     trade=10.2,inamount=24000,outamount=18000,netamount=6000,ratioamount=.1)
                for start in (opening,afternoon) for i in range(121)]

    def test_minute_funds_single_day_page_beyond_sixty_and_at_close(self):
        rows=self._fund_rows()
        for n in (59,60,61,86,87,121,122,241,242):
            with self.subTest(n=n):
                self.now=datetime.fromisoformat(self.sample.day+" "+rows[n-1]["ticktime"]).replace(
                    second=15,tzinfo=cal.CN_TZ)
                c="510880" if n%2 else "601318"
                self.read.side_effect=self.feed
                series=radar.minute(c)
                self.read.reset_mock()
                def paged(url):
                    size=242 if url.endswith("&page=1&num=242") else 60
                    return [str(n),rows[:n][::-1][:size]]
                self.read.side_effect=paged
                result=radar._minute_funds(c,series)
                self.read.assert_called_once_with(radar.MINUTE_FLOW+"sh"+c+"&page=1&num=242")
                self.assertEqual(result["source_time"],self.sample.day+" "+rows[n-1]["ticktime"])
                self.assertEqual((result["kind"],result["unit"],result["net"]),("minute","元",6000))
                self.assertTrue(result["review_only"])
                self.assertNotIn("parts",result)

    def test_minute_funds_reject_short_duplicate_cross_day_and_invalid_totals(self):
        series=radar.minute("601318")
        rows=self._fund_rows()[:62][::-1]
        for payload,label in (
                (["62",rows[:60]],"缺页"),(["61",rows],"缺页"),(["0",[]],"暂无记录"),
                (["62",rows[:-1]+[rows[0]]],"重复"),
                (["62",rows[:-1]+[dict(rows[-1],opendate="2026-12-23")]],"跨日"),
                ([True,rows],"格式"),([62.1,rows],"格式"),(["243",rows],"格式"),
                (["62",{}],"格式"),([], "结构")):
            with self.subTest(label=label):
                self.read.reset_mock()
                self.read.side_effect=[payload]
                with self.assertRaisesRegex(ValueError,label):
                    radar._minute_funds("601318",series)
                self.read.assert_called_once()
        self.read.side_effect=[["62",rows]]
        result=radar._minute_funds("601318",series)
        self.assertEqual(rows[0]["ticktime"],"10:31:00")
        self.assertEqual(result["source_time"],self.sample.day+" 10:30:00")

    def test_immediate_transport_failure_never_reaches_funds_and_recovers(self):
        db=self.ctx.db
        watch=[dict(code=str(600000+i)) for i in range(12)]
        self.now=self.now.replace(minute=47,second=0)
        with patch.object(db,"list_watchlist",return_value=watch):
            schedules.local_tick(self.ctx,"radar")
            before=db.read_state("radar:last")
            self.assertEqual(before["observation"]["valid"],12)
            self.now+=timedelta(seconds=60)
            self.read.reset_mock()
            self.plan.reset_mock()
            self.read.side_effect=URLError("offline")
            schedules.local_tick(self.ctx,"radar")
            run=self.runs()[0]
            self.assertEqual(run["state"],"failed")
            self.assertEqual(run["observation"]["valid"],0)
            self.assertEqual(run["observation"]["minute_net_count"],0)
            urls=[c.args[0] for c in self.read.call_args_list]
            self.assertEqual(sum("minute/query" in url for url in urls),24)
            self.assertFalse(any("MoneyFlow." in url for url in urls))
            self.plan.assert_not_called()
            failed=db.read_state("radar:last")
            self.assertTrue(all(q["error"] and not q["flow"] for q in failed["quotes"]))
            self.assertEqual([q["fetched_at"] for q in failed["quotes"]],
                             [q["fetched_at"] for q in before["quotes"]])
            self.now+=timedelta(seconds=60)
            self.read.side_effect=self.feed
            schedules.local_tick(self.ctx,"radar")
            self.assertTrue(self.runs()[0]["retry"])
            self.assertEqual(self.runs()[0]["observation"]["valid"],12)
