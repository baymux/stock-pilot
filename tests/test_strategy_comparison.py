"""固定输入的策略、成本与回执回归，不访问行情源和通知服务。"""

from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import backtest as bt
from backend import calendar_cn, datasources


def rising(n=190):
    bars = []
    day = date(2026, 1, 5)
    while len(bars) < n:
        if calendar_cn.is_trading_day(day):
            price = 10 + len(bars) * 0.01
            bars.append(
                {
                    "time": day.isoformat(),
                    "open": price - 0.01,
                    "close": price,
                    "high": price + 0.01,
                    "low": price - 0.02,
                    "volume": 1000,
                    "pct": 0.1,
                }
            )
        day += timedelta(days=1)
    return {"600036": {"bars": bars, "is_etf": False}}


class TrendComparison(TestCase):
    def test_cost_rejection_uses_quantity_and_slip(self):
        book = rising()

        def replay(cash, style="trend", slip=5):
            return bt.run_portfolio_backtest(
                book, initial_cash=cash, style=style, slippage_bps=slip, audit=True
            )

        self.assertGreater(replay(5000, "short")["entry_filled_count"], 0)
        limited = replay(5000)
        self.assertEqual(limited["entry_filled_count"], 0)
        self.assertGreater(limited["rejection_counts"]["cost_limit"], 0)
        self.assertEqual(limited["final_equity"], 5000)
        self.assertTrue(
            all(e["estimated_bps"] > 80 for e in limited["execution_audit"])
        )
        self.assertGreater(replay(20000)["entry_filled_count"], 0)
        self.assertEqual(replay(20000, slip=50)["entry_filled_count"], 0)

    def test_entry_exit_and_cooldown(self):
        book = rising()
        r = bt.run_portfolio_backtest(
            book, style="trend", initial_cash=20000, audit=True
        )
        ds = [x["time"] for x in book["600036"]["bars"]]
        r["trades"] = sorted(r["trades"], key=lambda x: x["entry_date"])
        self.assertGreater(len(r["trades"]), 1)
        self.assertGreaterEqual(ds.index(r["trades"][0]["signal_date"]), 64)
        for a, b in zip(r["trades"], r["trades"][1:]):
            self.assertLess(a["signal_date"], a["entry_date"])
            self.assertLess(a["entry_date"], a["exit_date"])
            self.assertGreaterEqual(
                ds.index(b["signal_date"]) - ds.index(a["exit_date"]), 2
            )
        self.assertEqual(
            r["credibility_evidence"]["strategy_parameters"]["max_round_trip_bps"], 80
        )
        check = bt.verify_backtest_no_lookahead(book, style="trend", initial_cash=20000)
        self.assertTrue(check["ok"], check)
        folds = bt.run_walkforward_backtest(book, style="trend", initial_cash=20000)
        self.assertTrue(folds["folds"])
        self.assertEqual({x["selected_style"] for x in folds["folds"]}, {"trend"})

    def test_no_uptrend_no_entries(self):
        book = rising()
        for x in book["600036"]["bars"]:
            x.update(open=9.99, close=10, high=10.01, low=9.98)
        for style, expected in [("short", True), ("trend", False)]:
            r = bt.run_portfolio_backtest(book, style=style, initial_cash=20000)
            self.assertEqual(bool(r["entry_filled_count"]), expected)

    def test_paired_same_data(self):
        ctx = SimpleNamespace(db=Mock())
        ctx.db.get_risk_config.return_value = {}
        book = rising()
        with patch.object(
            bt, "_load_sample_bars", return_value=(book, None, {})
        ) as load:
            r = bt.run_portfolio_backtest_for_ctx(
                ctx, style="trend", initial_cash=20000, profile="steady", slippage_bps=5
            )
            load.assert_called_once()
        base = bt.run_portfolio_backtest(
            book,
            style="short",
            risk_cfg={},
            initial_cash=20000,
            profile="steady",
            slippage_bps=5,
        )
        self.assertEqual(
            {k: base[k] for k in r["short_reference"]}, r["short_reference"]
        )


class NotificationReceipt(TestCase):
    def test_ack_and_privacy(self):
        db = Mock()
        db.get_datasource_config.return_value = {
            "notify_type": "feishu",
            "notify_webhook_url": "synthetic",
        }
        for raw in (
            {},
            {"code": None},
            {"code": False},
            {"code": 1, "data": "do-not-log"},
            {"errcode": 0, "code": 2},
        ):
            with (
                self.subTest(raw=raw),
                patch.object(datasources, "_post_json", return_value=raw),
            ):
                res = datasources.send_webhook_notification(db, "测试", "本地")
                self.assertFalse(res["ok"])
                self.assertNotIn("do-not-log", str(res))
        with patch.object(datasources, "_post_json", side_effect=OSError("do-not-log")):
            self.assertNotIn(
                "do-not-log",
                str(datasources.send_webhook_notification(db, "测试", "本地")),
            )
        for raw in ({"code": 0}, {"errcode": "0"}, {"StatusCode": 0}):
            with patch.object(datasources, "_post_json", return_value=raw):
                self.assertTrue(
                    datasources.send_webhook_notification(db, "测试", "本地")["ok"]
                )


class SessionCoverage(TestCase):
    def test_actual_slots_only(self):
        from datetime import datetime

        from backend import observation
        from backend.db import Database

        db = Database(":memory:")
        self.addCleanup(db.close)

        def mark(day, hours, problem=False):
            for hour in hours:
                now = datetime(2026, 12, day, hour, 0, tzinfo=calendar_cn.CN_TZ)
                observation.record(
                    db,
                    now,
                    {
                        "market_date": str(now.date()),
                        "market_time": str(now),
                        "fault": problem,
                    },
                )
            return observation.coverage(db, now)

        full = [8, 10, 12, 14, 16]
        self.assertEqual(mark(21, full)["consecutive"], 1)
        self.assertEqual(mark(22, [8, 8, 10, 12, 16])["consecutive"], 0)
        self.assertEqual(mark(23, full)["consecutive"], 1)
        self.assertTrue(mark(23, [17], True)["days"][0]["fault"])
        with patch.object(observation, "BUILD", "new"):
            self.assertEqual(mark(23, [16])["consecutive"], 0)
