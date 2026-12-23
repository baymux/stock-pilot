"""小型合成样本，验证跨日期、资金上限、证据缺失及恢复逻辑。"""

import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend import backtest
from backend import calendar_cn as cal
from backend import market_snapshot as ms
from backend.db import Database
from tools.acceptance import observe, recovery, study


def fixture():
    bars = []
    d = date(2026, 1, 5)
    while len(bars) < 150:
        if cal.is_trading_day(d):
            bars.append(
                {
                    "time": d.isoformat(),
                    "open": 1.99,
                    "close": 2,
                    "low": 1.9,
                    "high": 2.1,
                    "volume": 1000,
                    "amount": 2000,
                    "pct": 0.5,
                }
            )
        d += timedelta(days=1)
    return {
        "instruments": {
            c: {
                "is_etf": kind == "etf",
                "pool": kind,
                "adjust": "qfq",
                "bars": [r.copy() for r in bars],
            }
            for c, kind in [
                ("600000", "stock"),
                ("510300", "etf"),
                ("000300", "index"),
                ("000905", "index"),
            ]
        }
    }


def observations(d, build="sample"):
    for hour in (9, 10, 12, 14, 16):
        t = datetime.fromisoformat(d).replace(hour=hour, tzinfo=cal.CN_TZ)
        yield {
            "start": t.isoformat(),
            "end": t.isoformat(),
            "slot": observe.slot(t),
            "build": build,
        }


class Evidence(unittest.TestCase):
    def test_matrix_missing_reviews(self):
        result = study.run(fixture())
        self.assertEqual(len(result["rows"]), 36)
        self.assertEqual(len(result["runs"]), 18)
        self.assertTrue(all("holdout_pct" not in r for r in result["rows"] if r["ai"]))
        sample = result["runs"]["stock-steady-20000-base"]["holdout"]
        self.assertEqual(len(sample["ledger"]), 60)
        self.assertEqual(sum(x["days"] for x in sample["regime_stats"].values()), 60)
        self.assertGreater(sample["entry_filled_count"], 0)
        self.assertLess(sample["folds"][0]["end"], sample["folds"][1]["start"])

    def test_invalid_calendar_or_basis(self):
        book = fixture()["instruments"]
        book["600000"]["adjust"] = "none"
        with self.assertRaises(ValueError):
            study.validate(book)
        book["600000"]["adjust"] = "qfq"
        del book["600000"]["bars"][24]
        with self.assertRaises(ValueError):
            study.validate(book)

    def test_time_bound_review(self):
        day = "2026-11-12"
        pool = {day: ["A"]}
        row = {
            "origin": "model",
            "as_of": day + "T15:10:00+08:00",
            "candidates": ["A"],
            "selected": ["A"],
            "decision": "PICK",
            "configuration": "key",
            "evidence_id": "id",
            "model": "sample",
        }
        self.assertEqual(study.reviewed(pool, {day: row}, "key"), pool)
        for fields in (
            {"origin": "quant"},
            {"selected": ["B"]},
            {"as_of": "2026-11-13T16:00:00+08:00"},
            {"as_of": day + "T08:10:00+08:00"},
        ):
            with self.assertRaises(ValueError):
                study.reviewed(pool, {day: {**row, **fields}}, "key")

    def test_gate_can_only_restrict(self):
        book = fixture()["instruments"]
        pool = {"600000": book["600000"]}
        self.assertEqual(
            backtest.run_portfolio_backtest(pool, entry_universe={})[
                "entry_filled_count"
            ],
            0,
        )
        day = pool["600000"]["bars"][62]["time"]
        allowed = {day: ["600000"]}
        r = backtest.run_portfolio_backtest(pool, entry_universe=allowed)
        self.assertEqual(r["entry_filled_count"], 1)
        with patch.object(
            backtest, "_eval_daily_entry_signal", return_value=(False, 0)
        ):
            self.assertEqual(
                backtest.run_portfolio_backtest(pool, entry_universe=allowed)[
                    "entry_filled_count"
                ],
                0,
            )

    def test_no_substituted_sessions(self):
        first = list(observations("2026-12-21"))
        second = list(observations("2026-12-22"))
        third = list(observations("2026-12-23"))
        rows = observe.summarize(
            first * 2 + second[1:] + third + list(observations("2026-12-22", "other")),
            "sample",
        )
        self.assertEqual([r[3] for r in rows], [1, 0, 1])
        self.assertEqual(observe.summarize(first + third, "sample")[1][1], 0)
        self.assertEqual(
            observe.summarize(list(observations("2026-12-20")), "sample"), []
        )

    def test_isolated_restore(self):
        rows = recovery.exercise()
        self.assertEqual([r["parts"] for r in rows], [1, 2, 3])
        self.assertTrue(all(r["ok"] for r in rows))

    def test_reconcile_and_delayed_exit(self):
        symbol = fixture()["instruments"]["600000"]
        pool = {"600000": symbol}
        bars = symbol["bars"]
        allowed = {bars[60]["time"]: ["600000"]}
        bars[61]["close"] = 1.9
        bars[62]["volume"] = 0
        r = backtest.run_portfolio_backtest(pool, audit=True, entry_universe=allowed)
        self.assertEqual(
            [e["outcome"] for e in r["execution_audit"]], ["fill", "defer", "fill"]
        )
        self.assertEqual(r["execution_audit"][-1]["signal_date"], bars[61]["time"])
        self.assertEqual(r["execution_audit"][-1]["date"], bars[63]["time"])
        study.reconcile(r, pool, 10000)
        r["execution_audit"][0]["fee"] += 0.01
        with self.assertRaises(ValueError):
            study.reconcile(r, pool, 10000)

    def test_market_gap_and_review_lineage(self):
        book = fixture()["instruments"]
        for m in book.values():
            m["bars"].pop(101)
        with self.assertRaises(ValueError):
            study.validate(book)
        ds = ("2026-12-21", "2026-12-22")
        pool = {d: ["A"] for d in ds}
        rows = {
            d: {
                "as_of": d + "T15:15:00+08:00",
                "candidates": ["A"],
                "selected": [],
                "model": "m",
                "decision": "ABSTAIN",
                "origin": "model",
                "configuration": "key",
                "evidence_id": d,
            }
            for d in ds
        }
        self.assertIsNone(study.reviewed(pool, {ds[0]: rows[ds[0]]}, "key"))
        self.assertEqual(study.reviewed(pool, rows, "key"), {d: [] for d in ds})
        rows[ds[1]]["model"] = "other"
        with self.assertRaises(ValueError):
            study.reviewed(pool, rows, "key")
        rows[ds[1]].update(model="m", evidence_id=ds[0])
        with self.assertRaises(ValueError):
            study.reviewed(pool, rows, "key")

    def test_atomic_market_batches(self):
        for scope, base in (("ashare", 600000), ("etf", 510000)):
            with self.subTest(scope=scope):
                self._assert_market_batches(scope, base)

    def _assert_market_batches(self, scope, base):
        with (
            TemporaryDirectory() as tmp,
            patch.object(ms.time, "sleep"),
            patch.object(ms, "record_data_capability"),
            patch.object(
                ms,
                "now_cn",
                return_value=datetime(2026, 12, 23, 16, tzinfo=cal.CN_TZ),
            ),
        ):
            path = str(Path(tmp) / "temporary.db")
            db = Database(path)

            def page(ids, total=21, day=23):
                stamp = int(datetime(2026, 12, day, 14, tzinfo=cal.CN_TZ).timestamp())
                return {
                    "data": {
                        "total": total,
                        "diff": [
                            {"f12": str(base + i), "f2": 10.0, "f124": stamp}
                            for i in ids
                        ],
                    }
                }

            first = page(range(20))
            last = page([20])

            def pull(*responses):
                with patch.object(ms, "_http_get_json", side_effect=responses):
                    return ms.fetch_market_snapshot(
                        db, scope=scope, force_refresh=True, page_size=20
                    )

            try:
                good = pull(first, last)
                self.assertTrue(good["ok"])
                self.assertEqual(len(good["rows"]), 21)
                for rest in (
                    [TimeoutError(), TimeoutError()],
                    [page([19])],
                    [page([20], 22)],
                    [page([20], day=22)],
                    [page([])],
                ):
                    broken = pull(first, *rest)
                    self.assertFalse(broken["ok"])
                    self.assertEqual(broken["rows"], [])
                    self.assertEqual(
                        broken["last_complete_meta"]["batch_id"],
                        good["meta"]["batch_id"],
                    )
                db.close()
                db = Database(path)
                with patch.object(
                    ms, "_http_get_json", side_effect=AssertionError("不应联网")
                ):
                    cached = ms.fetch_market_snapshot(db, scope=scope)
                self.assertEqual(cached["meta"]["batch_id"], good["meta"]["batch_id"])
                with patch.object(
                    ms.time, "time_ns", return_value=good["meta"]["sequence"] - 1
                ):
                    self.assertFalse(pull(first, last)["ok"])
                recovered = pull(first, TimeoutError(), last)
                self.assertTrue(recovered["ok"])
                self.assertEqual(recovered["meta"]["retries"], 1)
                self.assertNotEqual(
                    recovered["meta"]["batch_id"], good["meta"]["batch_id"]
                )
                self.assertEqual(
                    ms.fetch_market_snapshot(db, scope=scope)["meta"]["batch_id"],
                    recovered["meta"]["batch_id"],
                )
            finally:
                db.close()

    def test_journal_totals_ignore_page_size_and_paper(self):
        from backend import ledger

        db = Database(":memory:")
        self.addCleanup(db.close)
        db.adjust_real_account("set", deposited_capital=20000, cash=20000)

        def buy(account):
            return db.create_or_add_holding(
                code="600036",
                name="样本",
                is_etf=False,
                qty=100,
                price=10,
                stop_loss=9.7,
                bought_date="2026-01-05",
                account_type=account,
            )

        h = buy("real")
        db.record_holding_trade(h["id"], "SELL", 100, 11)
        # 放入 500 条后续明细，再放入更新的模拟记录，两个账户分别核算。
        with db.transaction():
            db._conn.executemany(
                """INSERT INTO holding_logs
                (holding_id,created_at,trade_date,code,name,action,qty,price,fee)
                VALUES(?, '2026-01-06', '2026-01-06', '600036','样本','BUY',100,10,0.01)""",
                [(h["id"],)] * 500,
            )
        buy("paper")
        result = ledger.journal(db)
        self.assertEqual((result["realized"], result["fees"]), (89.45, 15.55))
        self.assertEqual(result["total"], 502)
        self.assertEqual(len(result["logs"]), 500)
        self.assertEqual({l["holding_id"] for l in result["logs"]}, {h["id"]})
