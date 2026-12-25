# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v2.2.0 Route B 清洁重生专项回归测试（全离线）。"""

import io
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import news_review as nr
from backend import prompt_library as pl
from backend.broker import PaperBroker
from backend.chanlun import analyze_chanlun
from backend.db import SCHEMA_VERSION, Database
from backend.indicators import compute_indicators
from backend.strategy import evaluate_stock


def _make_sample_library(path: Path) -> None:
    sample = {
        "1": ["价值粗选", "筛选PE低于30且ROE稳定的股票。\n最后将结果通过钉钉发送给我"],
        "2": ["短线选股", "找出站上20日线且放量的强势股，不要追高。"],
        "3": ["大盘复盘", "复盘上证指数、涨跌家数与风险信号。"],
        "4": ["事件催化", "梳理近期政策利好与行业传导逻辑。\n发送到飞书"],
        "16": ["财报拆解", "分析近三年现金流与扣非净利润质量。"],
    }
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")


def _make_sample_xlsx(path: Path) -> None:
    strings = ["价值粗选", "筛PE低于30\n最后将结果通过钉钉发送给我", "重复项", "筛PE低于30", "趋势跟踪", "站稳20日线"]
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>4</v></c><c r="B3" t="s"><v>5</v></c></row>'
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", sst_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _make_uptrend_bars(count: int = 80) -> list[dict]:
    bars = []
    price = 10.0
    for i in range(count):
        # 温和抬升 + 尾段小回踩企稳（非暴涨不追高、非破位不抄底）
        if i < count - 5:
            price *= 1.003
        elif i < count - 2:
            price *= 0.996
        else:
            price *= 1.004
        o = round(price * 0.997, 2)
        c = round(price, 2)
        h = round(max(o, c) * 1.005, 2)
        l = round(min(o, c) * 0.995, 2)
        vol = 100000 + (i % 5) * 8000 + (15000 if i == count - 1 else 0)
        bars.append(
            {
                "time": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": float(vol),
                "amount": round(vol * c, 2),
                "pct": 0.4 if i == count - 1 else 0.3,
            }
        )
    return bars


class V220RebirthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "test.db"
        self.db = Database(self.db_path)
        self.lib_path = self.root / "selection_library.json"
        _make_sample_library(self.lib_path)

    def test_schema_version_is_24(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 24)
        row = self.db._conn.execute("SELECT value FROM kv_settings WHERE key = 'schema_version'").fetchone()
        self.assertEqual(row[0], "24")

    def test_prompt_library_clean_search_and_import(self) -> None:
        cleaned = pl.clean_prompt_text("第一行\n最后将结果通过钉钉发送给我\n发送到飞书\n第二行")
        self.assertNotIn("钉钉", cleaned)
        self.assertNotIn("飞书", cleaned)
        self.assertIn("第一行", cleaned)
        self.assertIn("第二行", cleaned)

        all_res = pl.list_prompts(path=self.lib_path)
        self.assertTrue(all_res["ok"])
        self.assertEqual(all_res["total_all"], 5)
        self.assertEqual(all_res["counts"]["pick"], 3)
        self.assertEqual(all_res["counts"]["analysis"], 1)
        self.assertEqual(all_res["counts"]["risk"], 1)
        # 钉钉/飞书外发残留已被清理
        for it in all_res["items"]:
            self.assertNotIn("钉钉", it["text"])
            self.assertNotIn("飞书", it["text"])

        only_risk = pl.list_prompts(category="risk", path=self.lib_path)
        self.assertEqual([x["key"] for x in only_risk["items"]], ["text_3"])

        found = pl.list_prompts(query="现金流", path=self.lib_path)
        self.assertEqual([x["key"] for x in found["items"]], ["text_16"])

        xlsx = self.root / "prompts.xlsx"
        out_json = self.root / "imported.json"
        _make_sample_xlsx(xlsx)
        imported = pl.import_workbook(xlsx, dest_path=out_json)
        self.assertEqual(imported, 2)  # 重复正文自动去重

    def test_prompt_library_run_and_history_crud(self) -> None:
        self.db.add_watchlist("159928", "消费ETF", True, "测试")
        fake_analysis = {
            "bars": [{"close": 0.735, "time": "2026-12-25", "pct": 0.68}],
            "decision": {"badge": "🟢 建议试仓", "action": "BUY"},
        }
        ctx = SimpleNamespace(
            db=self.db,
            analyze_symbol=lambda code, period="1d", force_refresh=False: fake_analysis,
        )
        fake_llm = {
            "ok": True,
            "model": "mock-gpt",
            "model_alias": "MockModel",
            "content": "研究结论：暂观察，待回踩确认。",
            "truncated_reasoning": False,
        }
        with patch.object(pl, "call_llm_custom", return_value=fake_llm) as mocked:
            res = pl.run_single_prompt(
                ctx,
                "text_2",
                user_input="帮我梳理关注点",
                target_code="159928",
                path=self.lib_path,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(mocked.call_count, 1)
            user_prompt_sent = mocked.call_args.args[2]
            self.assertIn("消费ETF", user_prompt_sent)
            self.assertIn("0.735", user_prompt_sent)
            self.assertIn("建议试仓", user_prompt_sent)
            self.assertIn("帮我梳理关注点", user_prompt_sent)

        hist = self.db.list_prompt_library_runs(limit=10)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["prompt_key"], "text_2")
        self.assertEqual(hist[0]["target_code"], "159928")
        self.assertTrue(self.db.delete_prompt_library_run(hist[0]["id"]))
        self.assertEqual(self.db.list_prompt_library_runs(limit=10), [])

    def test_market_overview_breadth_outage_is_honest_not_freezing(self) -> None:
        fake_tx_indices = {
            "000001": {"code": "000001", "name": "上证指数", "price": 3400.0, "prev_close": 3390.0, "chg": 10.0, "pct": 0.29, "up_count": 0, "down_count": 0, "flat_count": 0},
            "399001": {"code": "399001", "name": "深证成指", "price": 10500.0, "prev_close": 10450.0, "chg": 50.0, "pct": 0.48, "up_count": 0, "down_count": 0, "flat_count": 0},
        }
        with (
            patch.object(nr, "fetch_batch_quotes", side_effect=ConnectionResetError("eastmoney down")),
            patch.object(nr, "fetch_tencent_index_quotes", return_value=fake_tx_indices),
            patch.object(nr, "_http_get_text", side_effect=ConnectionResetError("sector down")),
        ):
            ov = nr.fetch_market_overview(self.db, force_refresh=True)
        br = ov["breadth"]
        self.assertFalse(br["breadth_available"])
        self.assertIsNone(br["temp_score"])
        self.assertNotIn("冰点", br["temp_label"])
        self.assertIn("不可用", br["temp_label"])
        self.assertEqual(len(ov["indices"]), 2)
        self.assertIn("腾讯", ov["source_label"])

    def test_hot_stocks_tencent_fallback(self) -> None:
        rank_resp = {"data": [{"sc": "SH600036", "rk": 1, "hisRc": 2}]}
        tx_quotes = {
            "600036": {"code": "600036", "name": "招商银行", "price": 38.5, "pct": 1.2, "amount": 5.2e8, "source": "tencent_quote"}
        }
        with (
            patch.object(nr, "_http_post_json", return_value=rank_resp),
            patch.object(nr, "fetch_batch_quotes", side_effect=ConnectionResetError("em down")),
            patch.object(nr, "fetch_tencent_batch_quotes", return_value=tx_quotes),
        ):
            hot = nr.fetch_hot_stocks(self.db, mode="rank", force_refresh=True)
        self.assertEqual(len(hot["items"]), 1)
        self.assertEqual(hot["items"][0]["code"], "600036")
        self.assertAlmostEqual(hot["items"][0]["amount_yi"], 5.2)

    def test_strategy_does_not_deadlock_without_five_day_minutes(self) -> None:
        bars = _make_uptrend_bars(80)
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, risk_cfg={"usable_budget": 10000})
        self.assertIn(dec["action"], ("BUY", "WAIT"))
        self.assertNotIn("同刻五日样本不足", dec.get("headline", ""))
        self.assertNotIn("同刻五日样本不足", dec.get("summary", ""))

    def test_paper_broker_fills_without_depth_book(self) -> None:
        broker = PaperBroker(self.db)
        res = broker.place_order(
            code="159928",
            name="消费ETF",
            is_etf=True,
            side="BUY",
            qty=100,
            price=0.73,
            ignore_gate=True,
            reason="离线回归测试",
        )
        self.assertTrue(res["ok"], res)
        pos = self.db.list_positions()
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["code"], "159928")
        self.assertEqual(pos[0]["qty"], 100)

    def test_cleanup_legacy_bloat_preserves_all_core_data(self) -> None:
        # 注入模拟 v3.x 冗余表与过期 KV + 核心用户数据
        with self.db._lock:
            self.db._conn.execute("CREATE TABLE review_journal (id INTEGER PRIMARY KEY, body TEXT)")
            self.db._conn.execute("INSERT INTO review_journal(body) VALUES ('" + ("x" * 2000) + "')")
            self.db._conn.execute("CREATE TABLE observations (id INTEGER PRIMARY KEY, note TEXT)")
            self.db._conn.execute("INSERT INTO observations(note) VALUES ('old obs')")
            self.db._conn.execute("CREATE TABLE alert_deliveries (id INTEGER PRIMARY KEY)")
            self.db._conn.execute("CREATE TABLE manual_receipts (id INTEGER PRIMARY KEY)")
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('minutes:600036:2026-12-20', 'huge')")
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('radar:159928', 'stale')")
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('llm_config', '{\"keep\":true}')")
            self.db._conn.execute("INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('datasource_config', '{\"keep\":true}')")
            self.db._conn.execute("INSERT INTO kline_cache(cache_key, payload, updated_at) VALUES ('old_k', '{}', ?)", (time.time() - 30 * 86400,))
            self.db._conn.execute("INSERT INTO kline_cache(cache_key, payload, updated_at) VALUES ('new_k', '{}', ?)", (time.time(),))
            self.db._conn.commit()
        self.db.add_watchlist("510880", "红利ETF", True, "保留")
        wl_before = len(self.db.list_watchlist())
        self.db.adjust_real_account("set", deposited_capital=3000.0, cash=3000.0)
        self.db.add_prompt_library_run(prompt_key="text_1", prompt_title="价值粗选", content="保留历史")

        report = self.db.cleanup_legacy_bloat(kline_max_age_days=7)
        self.assertTrue(report["ok"])
        self.assertEqual(report["dropped_tables"]["review_journal"], 1)
        self.assertEqual(report["dropped_tables"]["observations"], 1)
        self.assertGreaterEqual(report["kv_deleted"], 2)
        self.assertEqual(report["kline_deleted"], 1)

        # 验证核心用户表全部完好
        llm_row = self.db._conn.execute("SELECT value FROM kv_settings WHERE key = 'llm_config'").fetchone()
        ds_row = self.db._conn.execute("SELECT value FROM kv_settings WHERE key = 'datasource_config'").fetchone()
        self.assertEqual(llm_row[0], '{"keep":true}')
        self.assertEqual(ds_row[0], '{"keep":true}')
        self.assertEqual(len(self.db.list_watchlist()), wl_before)
        self.assertEqual(self.db.get_real_account()["deposited_capital"], 3000.0)
        self.assertEqual(len(self.db.list_prompt_library_runs()), 1)
        self.assertIsNotNone(self.db.get_kline_cache("new_k"))
        self.assertIsNone(self.db.get_kline_cache("old_k"))


if __name__ == "__main__":
    unittest.main()
