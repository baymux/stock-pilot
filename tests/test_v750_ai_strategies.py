# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 策略库（45 套全量无精简提示词 + 零人工禁令 + 多模型交叉验证 + 推荐/分析归档）专项测试。"""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request

from backend import ai_strategies as ais
from backend.db import Database
from backend.server import create_server

ROOT = Path(__file__).resolve().parent.parent


class TestV750AiStrategies(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "ai_strat_test.db")
        # 注入 2 个测试模型配置
        with self.db.transaction(immediate=True):
            cfg = {
                "active_model_id": "m1",
                "models": [
                    {
                        "id": "m1",
                        "alias": "Model-Alpha",
                        "provider": "openai",
                        "base_url": "https://api.example.com/v1",
                        "api_key": "sk-test-1",
                        "model": "alpha-1",
                        "temperature": 0.2,
                        "timeout": 30,
                    },
                    {
                        "id": "m2",
                        "alias": "Model-Beta",
                        "provider": "openai",
                        "base_url": "https://api.example.com/v1",
                        "api_key": "sk-test-2",
                        "model": "beta-1",
                        "temperature": 0.2,
                        "timeout": 30,
                    },
                ],
            }
            self.db._conn.execute(
                "INSERT INTO kv_settings(key, value) VALUES ('llm_config', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(cfg),),
            )

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_prompts_json_full_length_and_zero_constraints(self) -> None:
        raw_path = ROOT / "backend/ai_strategy_prompts.json"
        self.assertTrue(raw_path.exists())
        data = json.loads(raw_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 48)
        total_chars = sum(len(pair[1]) for pair in data.values())
        self.assertGreater(total_chars, 130000)

        banned = ("不追高", "不抄底", "钉钉", "飞书", "三关", "红绿灯", "排雷")
        for k, (title, text) in data.items():
            for tok in banned:
                self.assertNotIn(tok, title, f"#{k} title contains {tok}")
                self.assertNotIn(tok, text, f"#{k} text contains {tok}")

        for sys_p in (ais._SINGLE_SYS, ais._MARKET_ANALYSIS_SYS, ais._MARKET_PICK_SYS):
            for tok in banned:
                self.assertNotIn(tok, sys_p, f"system prompt contains {tok}")

    def test_catalog_and_custom_prompt_crud(self) -> None:
        cat = ais.get_ai_strategy_catalog(self.db)
        self.assertTrue(cat["ok"])
        self.assertEqual(len(cat["categories"]), 13)
        self.assertEqual(cat["total_builtin"], 48)
        self.assertEqual(cat["raw_total"], 56)
        self.assertEqual(len(cat["prompts"]), 48)
        single_cnt = sum(1 for p in cat["prompts"] if p["requires_symbol"])
        self.assertEqual(single_cnt, 9)
        t0_prompts = [p for p in cat["prompts"] if p["group"] == "intraday_t"]
        self.assertEqual({p["orig_num"] for p in t0_prompts}, {54, 55, 56})

        saved = ais.save_custom_ai_prompt(
            self.db,
            {
                "label": "测试自定义AI策略",
                "group_key": "value",
                "kind": "pick",
                "requires_symbol": False,
                "purpose": "测试用途",
                "guide": "请基于当前公开数据筛选高 ROE 标的。",
            },
        )
        self.assertTrue(saved["ok"])
        pk = saved["item"]["key"]
        self.assertTrue(pk.startswith("custom_"))
        self.assertEqual(ais.get_ai_strategy_catalog(self.db)["total_custom"], 1)

        updated = ais.save_custom_ai_prompt(
            self.db,
            {
                "label": "测试自定义AI策略-改",
                "group_key": "trend",
                "kind": "analysis",
                "requires_symbol": True,
                "purpose": "更新用途",
                "guide": "分析目标股票趋势与量能。",
            },
            prompt_key=pk,
        )
        self.assertTrue(updated["ok"])
        self.assertEqual(updated["item"]["label"], "测试自定义AI策略-改")
        self.assertTrue(updated["item"]["requires_symbol"])

        deleted = ais.delete_custom_ai_prompt(self.db, pk)
        self.assertTrue(deleted["ok"])
        self.assertEqual(ais.get_ai_strategy_catalog(self.db)["total_custom"], 0)

    def test_extract_picks_json_and_fallback(self) -> None:
        pool_map = {
            "600519": {"code": "600519", "name": "贵州茅台", "price": 1500.0},
            "300059": {"code": "300059", "name": "东方财富", "price": 18.2},
        }
        md_json = """## 分析结论
看好核心资产。
```json
{"picks":[{"code":"600519","name":"贵州茅台","reason":"估值修复","risk":"消费复苏慢"}]}
```"""
        clean, picks = ais._extract_picks(md_json, pool_map)
        self.assertNotIn("```json", clean)
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["code"], "600519")
        self.assertEqual(picks[0]["price"], 1500.0)

        md_plain = "重点关注 300059 东方财富与 600519 贵州茅台的表现。"
        _, fb_picks = ais._extract_picks(md_plain, pool_map, allow_fallback=True)
        self.assertEqual({x["code"] for x in fb_picks}, {"300059", "600519"})

    def test_single_stock_context_includes_intraday_orderbook_ticks_and_15m(self) -> None:
        bars_15m = [
            {"time": f"2026-12-30 10:{i:02d}", "open": 18.0 + i * 0.01, "high": 18.1 + i * 0.01, "low": 17.9 + i * 0.01, "close": 18.05 + i * 0.01, "volume": 10000.0}
            for i in range(20)
        ]
        fake_kd1d = {"name": "东方财富", "is_etf": False, "bars": bars_15m}
        fake_intra = {"trade_date": "2026-12-30", "pre_close": 18.0, "points": [{"hm": "10:30", "price": 18.2, "avg_price": 18.05}, {"hm": "10:45", "price": 17.95, "avg_price": 18.04}]}
        fake_ticks = {
            "orderbook": {"bids": [{"price": 17.94, "volume": 200}], "asks": [{"price": 17.95, "volume": 150}], "weibi_pct": 14.2, "outer_vol": 5000, "inner_vol": 4200, "turnover_pct": 1.8, "vol_ratio": 1.3},
            "summary": {"total_count": 40, "buy_ratio_pct": 58.0, "big_count": 5, "big_net_yuan": 1200000.0},
        }
        with mock.patch.object(ais.market, "fetch_klines", side_effect=lambda _db, _c, period="1d", limit=240: fake_kd1d if period == "1d" else {"bars": bars_15m}), \
             mock.patch.object(ais.market, "fetch_intraday", return_value=fake_intra), \
             mock.patch.object(ais.market, "fetch_stock_ticks", return_value=fake_ticks), \
             mock.patch.object(ais, "fetch_enriched_stock_intel", return_value={}), \
             mock.patch.object(ais.buyer_intel, "fetch_stock_buyer_audit", return_value={}), \
             mock.patch.object(ais.notices, "fetch_stock_notices", return_value={"items": []}), \
             mock.patch.object(ais.news_review, "fetch_stock_news", return_value={"items": []}):
            md, _pm, summary = ais._collect_single_stock_context(self.db, "300059", "东方财富")
        self.assertIn("分时均价线", md)
        self.assertIn("五档盘口", md)
        self.assertIn("分时逐笔", md)
        self.assertIn("15分钟指标", md)
        self.assertIn("15分 20 根", summary)

    def test_multi_model_job_and_http_endpoints(self) -> None:
        fake_market = (
            "## 市场数据\n- 上证指数 3400(+0.5%)\n- 300059 东方财富 现价 18.2",
            {"300059": {"code": "300059", "name": "东方财富", "price": 18.2, "pct": 1.2, "is_etf": False}},
            "模拟全市场 1 只标的",
        )
        fake_single = (
            "## 个股数据\n- 贵州茅台(600519) 1500.0",
            {"600519": {"code": "600519", "name": "贵州茅台", "price": 1500.0, "pct": 0.8, "is_etf": False}},
            "贵州茅台(600519) · 模拟日K",
        )
        seen_sys: list[str] = []

        def _fake_llm(_db, _pk, _uc, *, model_id=None, system_override=None, **_kw):
            seen_sys.append(str(system_override or ""))
            if model_id == "m1":
                return {
                    "ok": True,
                    "model_alias": "Model-Alpha",
                    "content": '## Alpha\n推荐东方财富\n```json\n{"picks":[{"code":"300059","name":"东方财富","reason":"放量突破","risk":"波动大"},{"code":"600519","name":"贵州茅台","reason":"现金流稳","risk":"估值偏高"}]}\n```',
                }
            return {
                "ok": True,
                "model_alias": "Model-Beta",
                "content": '## Beta\n共识看多东方财富\n```json\n{"picks":[{"code":"300059","name":"东方财富","reason":"券商主线","risk":"情绪回落"}]}\n```',
            }

        with mock.patch.object(ais, "_collect_market_context", return_value=fake_market), \
             mock.patch.object(ais, "_collect_single_stock_context", return_value=fake_single), \
             mock.patch.object(ais.llm, "call_llm", side_effect=_fake_llm):
            job = ais.start_ai_strategy_job(self.db, prompt_key="ai_1", model_mode="all")
            self.assertTrue(job["ok"])
            jid = job["job_id"]
            final = job
            for _ in range(50):
                final = ais.get_ai_strategy_job(self.db, jid)
                if final.get("status") in ("done", "error"):
                    break
                time.sleep(0.05)
            self.assertEqual(final["status"], "done")
            self.assertEqual(final["cross_validation"]["consensus_count"], 1)
            self.assertEqual(final["cross_validation"]["consensus_codes"], ["300059"])
            self.assertEqual(len(ais.list_ai_picks(self.db)["items"]), 2)
            self.assertEqual(len(ais.list_ai_records(self.db)["items"]), 1)

            # 单股分析型提示词（需要股票代码）
            job_s = ais.start_ai_strategy_job(self.db, prompt_key="ai_16", symbol="600519", model_mode="single", model_id="m1")
            self.assertTrue(job_s["ok"])
            for _ in range(50):
                fs = ais.get_ai_strategy_job(self.db, job_s["job_id"])
                if fs.get("status") in ("done", "error"):
                    break
                time.sleep(0.05)
            self.assertEqual(fs["status"], "done")
            self.assertEqual(fs["target_code"], "600519")

        self.assertTrue(all("不追高" not in s and "不抄底" not in s for s in seen_sys))

        # HTTP 接口端到端验证
        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/strategies/ai/catalog", timeout=5) as r:
                cat = json.loads(r.read().decode("utf-8"))
            self.assertEqual(cat["total_builtin"], 48)
            self.assertGreaterEqual(cat["picks_count"], 2)
            self.assertGreaterEqual(cat["records_count"], 2)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/strategies/ai/picks", timeout=5) as r:
                picks_body = json.loads(r.read().decode("utf-8"))
            self.assertTrue(picks_body["ok"])
            self.assertEqual(picks_body["total"], 2)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/strategies/ai/records", timeout=5) as r:
                rec_body = json.loads(r.read().decode("utf-8"))
            self.assertTrue(rec_body["ok"])
            self.assertEqual(rec_body["total"], 2)

            req_save = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/strategies/ai/prompts",
                data=json.dumps({"label": "HTTP自定义", "group_key": "multi", "kind": "pick", "guide": "客观分析"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_save, timeout=5) as r:
                sv = json.loads(r.read().decode("utf-8"))
            self.assertTrue(sv["ok"])
            cpk = sv["item"]["key"]

            req_del = urllib.request.Request(f"http://127.0.0.1:{port}/api/strategies/ai/prompts/{cpk}", method="DELETE")
            with urllib.request.urlopen(req_del, timeout=5) as r:
                dl = json.loads(r.read().decode("utf-8"))
            self.assertTrue(dl["ok"])

            req_clr = urllib.request.Request(f"http://127.0.0.1:{port}/api/strategies/ai/picks", method="DELETE")
            with urllib.request.urlopen(req_clr, timeout=5) as r:
                cl = json.loads(r.read().decode("utf-8"))
            self.assertTrue(cl["ok"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
