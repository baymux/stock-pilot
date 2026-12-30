# -*- coding: utf-8 -*-
from __future__ import annotations

"""SQLite 每线程独立连接（_ThreadLocalConnection）并发安全与句柄回收专项测试。"""

import gc
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from backend.db import Database


class TestV731DbThreadLocal(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "tl_test.db"
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_each_thread_gets_distinct_connection_and_reuses_it(self) -> None:
        barrier = threading.Barrier(8)
        conn_ids: list[int] = []
        reused_ok: list[bool] = []
        lock = threading.Lock()

        def _worker() -> None:
            c1 = self.db._conn._get_raw()
            c2 = self.db._conn._get_raw()
            barrier.wait(timeout=5)
            with lock:
                conn_ids.append(id(c1))
                reused_ok.append(c1 is c2)

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(len(conn_ids), 8)
        self.assertEqual(len(set(conn_ids)), 8)
        self.assertTrue(all(reused_ok))

    def test_wal_cross_thread_immediate_visibility(self) -> None:
        written = threading.Event()
        seen_state: dict = {}
        seen_watch: list[dict] = []

        def _writer() -> None:
            with self.db.transaction(immediate=True):
                self.db.add_watchlist("600519", "贵州茅台", False)
                self.db.save_state("tl:sync", {"ok": True, "n": 42})
            written.set()

        def _reader() -> None:
            self.assertTrue(written.wait(timeout=5))
            seen_state.update(self.db.read_state("tl:sync"))
            seen_watch.extend(self.db.list_watchlist())

        tw = threading.Thread(target=_writer)
        tr = threading.Thread(target=_reader)
        tr.start()
        tw.start()
        tw.join(timeout=5)
        tr.join(timeout=5)

        self.assertEqual(seen_state.get("n"), 42)
        self.assertTrue(any(w["code"] == "600519" for w in seen_watch))

    def test_short_lived_thread_storm_gc_and_handle_cleanup(self) -> None:
        errors: list[Exception] = []
        err_lock = threading.Lock()

        def _burst_worker(idx: int) -> None:
            try:
                cur = self.db._conn.execute("SELECT 1")
                _ = cur.fetchone()
                self.db.save_state(f"storm:{idx % 8}", {"idx": idx})
                _ = self.db.read_state(f"storm:{idx % 8}")
                self.db.set_kline_cache(f"k:{idx % 6}", {"idx": idx})
                _ = self.db.get_kline_cache(f"k:{idx % 6}")
                if idx % 5 == 0:
                    gc.collect()
            except Exception as exc:
                with err_lock:
                    errors.append(exc)

        for batch in range(10):
            threads = [threading.Thread(target=_burst_worker, args=(batch * 6 + j,)) for j in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            gc.collect()

        self.assertEqual(errors, [])
        # 所有短生命周期线程已退出，活连接应仅剩主线程（至多 <=2）
        self.assertLessEqual(self.db._conn.active_connection_count(), 2)
        check_conn = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(check_conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            check_conn.close()

    def test_nested_transaction_rollback_and_close_guard(self) -> None:
        with self.assertRaises(RuntimeError):
            with self.db.transaction(immediate=True):
                self.db.save_state("tx:outer", {"v": 1})
                with self.db.transaction():
                    self.db.save_state("tx:inner", {"v": 2})
                    raise RuntimeError("boom")

        self.assertEqual(self.db.read_state("tx:outer"), {})
        self.assertEqual(self.db.read_state("tx:inner"), {})

        self.db.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            self.db.read_state("tx:outer")


if __name__ == "__main__":
    unittest.main()
