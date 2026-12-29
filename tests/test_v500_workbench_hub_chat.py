# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v5.0 AI总控台 + AI 对话助手 + 左侧导航工作台壳子测试（全离线）。"""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import ai_chat, hub
from backend.db import Database


class TestV500WorkbenchHubChat(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        hub._HUB_CACHE = None

        def _fake_analyze(code: str, period: str = "1d", force_refresh: bool = False) -> dict:
            return {
                "code": code,
                "name": "中信证券" if code == "600030" else code,
                "is_etf": code.startswith(("5", "159")),
                "decision": {
                    "action": "BUY",
                    "badge": "建议买入",
                    "trend": "多头",
                    "last_price": 25.38,
                    "last_pct": 1.16,
                    "headline": "回踩支撑",
                },
            }

        self.ctx = SimpleNamespace(db=self.db, analyze_symbol=_fake_analyze)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hub_summary_builds_todos_and_kpis(self) -> None:
        self.db.get_real_account()
        self.db.get_account()
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE real_account SET cash = 8800, deposited_capital = 10000 WHERE id = 1")
            self.db._conn.execute("UPDATE account SET cash = 20000 WHERE id = 1")
        self.db.save_risk_config({"emergency_stop": False})

        fake_ov = {
            "indices": [
                {"code": "000001", "name": "上证指数", "price": 3557.7, "pct": -0.73},
                {"code": "399006", "name": "创业板指", "price": 2189.3, "pct": -2.18},
            ],
            "breadth": {"up": 1200, "flat": 100, "down": 3800, "temp_label": "偏冷"},
        }
        fake_macro = {
            "margin": {"ok": True, "date": "2026-12-24", "balance_yi": 21845.5, "trend_5d_yi": -194.3},
            "emotion": {
                "ok": True,
                "emotion_label": "偏冷防守",
                "latest": {"limit_up": 24, "streak": 7, "max_height": 4, "promotion_rate_pct": 11.3},
                "yesterday_premium": {"ok": True, "avg_premium_pct": -1.39, "positive_ratio_pct": 33.3, "feedback_grade": "cold", "feedback_label": "核按钮亏钱效应"},
                "days": [{"date": "2026-12-25", "limit_up": 24, "streak": 7, "max_height": 4, "promotion_rate_pct": 11.3}],
            },
        }
        fake_real_h = {"ok": True, "score": 68, "grade": "caution", "metrics": {"holding_count": 1, "stop_coverage_pct": 0.0, "position_pct": 60.0}, "warnings": ["止损未设置"], "suggestions": ["建议补齐止损线"]}
        fake_paper_h = {"ok": True, "score": 88, "grade": "empty", "metrics": {"holding_count": 0, "stop_coverage_pct": 100.0, "position_pct": 0.0}, "warnings": [], "suggestions": []}
        fake_ff = {
            "ok": True,
            "date": "2026-12-28",
            "snap_time": "10:15",
            "source": "东方财富",
            "concept": {
                "items": [
                    {"code": "BK1", "name": "融资融券", "change_pct": 9.9, "net_inflow": 9e9, "is_noise": True},
                    {"code": "BK2", "name": "昨日涨停", "change_pct": 8.8, "net_inflow": 8e9, "is_noise": False},
                    {"code": "BK8", "name": "2026一季报扭亏", "change_pct": 7.7, "net_inflow": 6e9, "is_noise": False},
                    {"code": "BK9", "name": "保险新进", "change_pct": 6.6, "net_inflow": 5e9, "is_noise": False},
                    {"code": "BK10", "name": "题材股", "change_pct": -8.8, "net_inflow": -6e9, "is_noise": False},
                    {"code": "BK11", "name": "反转股", "change_pct": -7.7, "net_inflow": -5e9, "is_noise": False},
                    {"code": "BK12", "name": "大基金持股", "change_pct": 2.15, "net_inflow": 7.5e8, "is_noise": False},
                    {"code": "BK3", "name": "半导体设备", "change_pct": 3.45, "net_inflow": 12.5e8, "is_noise": False},
                    {"code": "BK4", "name": "低空经济", "change_pct": 1.82, "net_inflow": 5.2e8, "is_noise": False},
                    {"code": "BK5", "name": "光刻胶", "change_pct": 4.10, "net_inflow": 18.0e8, "is_noise": False},
                    {"code": "BK6", "name": "光伏组件", "change_pct": -2.75, "net_inflow": -7.3e8, "is_noise": False},
                    {"code": "BK7", "name": "白酒", "change_pct": -1.40, "net_inflow": -4.1e8, "is_noise": False},
                ]
            },
            "industry": {"items": []},
        }

        with patch("backend.hub.fetch_market_overview", return_value=fake_ov), \
             patch("backend.buyer_intel.fetch_market_macro_pulse", return_value=fake_macro), \
             patch("backend.buyer_intel.build_portfolio_health", side_effect=[fake_real_h, fake_paper_h]), \
             patch("backend.fund_flow.get_fund_flow_overview", return_value=fake_ff), \
             patch("backend.market.fetch_tencent_batch_quotes", return_value={}):
            res = hub.build_hub_summary(self.ctx, force_refresh=True)

        self.assertTrue(res["ok"])
        self.assertEqual(res["kpis"]["limit_up"], 24)
        self.assertEqual(res["kpis"]["yesterday_premium_pct"], -1.39)
        self.assertEqual(res["kpis"]["real_cash"], 8800.0)
        self.assertEqual(res["real_overview"]["cash"], 8800.0)
        self.assertEqual(res["real_overview"]["total_equity"], 8800.0)
        self.assertEqual(res["paper_overview"]["cash"], 20000.0)
        self.assertEqual(res["paper_overview"]["total_equity"], 20000.0)
        mt = res["market_temp"]
        self.assertGreaterEqual(mt["score"], 0)
        self.assertLessEqual(mt["score"], 100)
        self.assertTrue(mt["label"])
        self.assertIn(mt["tone"], ("cold", "cool", "neutral", "warm", "hot"))
        self.assertEqual(mt["basis"], "情绪/指数/两融综合")
        self.assertEqual(mt["margin_trend_5d_yi"], -194.3)
        tm = res["theme_movers"]
        self.assertTrue(tm["ok"])
        self.assertEqual([x["name"] for x in tm["gainers"]], ["光刻胶", "半导体设备", "大基金持股", "低空经济"])
        self.assertEqual([x["name"] for x in tm["losers"]], ["光伏组件", "白酒"])
        self.assertEqual(tm["gainers"][0]["net_inflow_yi"], 18.0)
        self.assertEqual(tm["losers"][0]["net_inflow_yi"], -7.3)
        self.assertEqual(tm["up_count"], 4)
        self.assertEqual(tm["down_count"], 2)
        ids = {t["id"] for t in res["todos"]}
        self.assertIn("cold_relay", ids)
        self.assertIn("missing_sl_实盘", ids)
        self.assertIn("low_score_实盘", ids)
        self.assertIn("margin_outflow", ids)
        self.assertIn("idx_drop_创业板指", ids)
        self.assertEqual(res["todos"][0]["priority"], "high")

        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertIn("<span>概览</span>", html)
        self.assertNotIn("<span>AI总控台</span>", html)
        wb_js = Path("web/workbench_v5.js").read_text(encoding="utf-8")
        self.assertNotIn("今日待处理", wb_js)
        self.assertNotIn("需要你处理", wb_js)
        self.assertIn("实盘概览", wb_js)
        self.assertIn("模拟盘概览", wb_js)
        self.assertIn("市场温度", wb_js)
        self.assertIn("题材涨跌", wb_js)
        self.assertIn("持仓健康", wb_js)
        self.assertIn("hubBriefModal", wb_js)
        self.assertIn("查看简报", wb_js)
        self.assertNotIn('id="hubBriefBox"', wb_js)

    def test_market_temp_uses_breadth_when_available(self) -> None:
        mt = hub._build_market_temp(
            {"breadth_available": True, "temp_score": 78.4, "up": 3800, "down": 1100, "flat": 120},
            [{"name": "上证指数", "pct": 1.2}],
            {"emotion_label": "偏暖"},
            {"ok": True, "balance_yi": 22000, "trend_5d_yi": 120.5},
        )
        self.assertEqual(mt["score"], 78)
        self.assertEqual(mt["tone"], "hot")
        self.assertEqual(mt["label"], "情绪亢奋")
        self.assertEqual(mt["basis"], "全市场涨跌广度")

    def test_hub_brief_calls_llm_and_persists_state(self) -> None:
        with patch("backend.hub.fetch_market_overview", return_value={"indices": [], "breadth": {}}), \
             patch("backend.buyer_intel.fetch_market_macro_pulse", return_value={"emotion": {}, "margin": {}}), \
             patch("backend.buyer_intel.build_portfolio_health", return_value={"ok": True, "score": 100, "metrics": {}}), \
             patch("backend.fund_flow.get_fund_flow_overview", return_value={"concept": {"items": []}, "industry": {"items": []}}), \
             patch("backend.llm.call_llm", return_value={"ok": True, "content": "**定调**：轻仓防守。", "model_alias": "test-model"}):
            rep = hub.generate_hub_brief(self.ctx)

        self.assertTrue(rep["ok"])
        self.assertIn("轻仓防守", rep["content"])
        saved = self.db.read_state(hub.HUB_BRIEF_KEY) or {}
        self.assertEqual(saved.get("model_alias"), "test-model")
        self.assertIn("轻仓防守", saved.get("content", ""))

    def test_ai_chat_lifecycle_and_context_attachment(self) -> None:
        self.db.upsert_llm_model(
            {
                "id": "m1",
                "alias": "主模型",
                "provider": "openai",
                "model": "gpt-test",
                "api_key": "sk-SECRET-123456",
                "base_url": "https://example.com",
                "make_default": True,
            }
        )

        listed = ai_chat.list_sessions(self.db)
        self.assertTrue(listed["ok"])
        self.assertEqual(len(listed["models"]), 1)
        self.assertNotIn("api_key", listed["models"][0])
        self.assertNotIn("sk-SECRET", str(listed))

        fake_ba = {"ok": True, "verdict_label": "排雷通过", "inflection_label": "稳健增长", "red_flags": [], "valuation": {"framework_label": "PB/PE", "valuation_label": "估值合理", "metrics": [{"label": "PE-TTM", "value": "10.5x"}]}}
        with patch("backend.buyer_intel.fetch_stock_buyer_audit", return_value=fake_ba), \
             patch("backend.llm.call_llm", return_value={"ok": True, "content": "建议按支撑观察。", "model_alias": "主模型"}) as mock_llm:
            sent = ai_chat.send_message(self.ctx, message="怎么看600030？", model_id="m1", attach_context="stock:600030")

        self.assertTrue(sent["ok"])
        sid = sent["session"]["id"]
        self.assertEqual(len(sent["session"]["messages"]), 2)
        called_prompt = mock_llm.call_args.args[2]
        self.assertIn("中信证券(600030)", called_prompt)
        self.assertIn("PE-TTM=10.5x", called_prompt)

        listed2 = ai_chat.list_sessions(self.db)
        self.assertEqual(len(listed2["sessions"]), 1)
        self.assertEqual(listed2["sessions"][0]["id"], sid)

        deleted = ai_chat.delete_session(self.db, sid)
        self.assertTrue(deleted["removed"])
        self.assertEqual(len(ai_chat.list_sessions(self.db)["sessions"]), 0)

    def test_ai_chat_stream_sse_and_non_stream_fallback(self) -> None:
        from io import BytesIO
        import json
        from backend import llm

        self.db.upsert_llm_model(
            {
                "id": "m_stream",
                "alias": "流式测试模型",
                "provider": "openai",
                "model": "gpt-stream-test",
                "api_key": "sk-SECRET-STREAM",
                "base_url": "https://example.com/v1",
                "make_default": True,
            }
        )

        class _FakeResp:
            def __init__(self, body_bytes: bytes, content_type: str) -> None:
                self._buf = BytesIO(body_bytes)
                self.headers = {"Content-Type": content_type}

            def __iter__(self):
                return iter(self._buf)

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # 1) SSE incremental streaming (including <think> filter)
        sse_lines = [
            b'data: {"choices":[{"delta":{"reasoning_content":"planning..."}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"<thi"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"nk>internal</think>## \xe7\xbb\x93\xe8\xae\xba\\n"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"\xe6\x95\xb0\xe6\x8d\xae\xe6\xad\xa3\xe5\xb8\xb8\xe3\x80\x82"}}]}\n\n',
            b"data: [DONE]\n\n",
        ]
        with patch("urllib.request.urlopen", return_value=_FakeResp(b"".join(sse_lines), "text/event-stream; charset=utf-8")):
            events = list(ai_chat.stream_message(self.ctx, message="SSE测试", model_id="m_stream", attach_context="none"))

        etypes = [e["type"] for e in events]
        self.assertEqual(etypes[0], "meta")
        self.assertIn("thinking", etypes)
        self.assertIn("delta", etypes)
        self.assertEqual(etypes[-1], "done")
        deltas = "".join(e["content"] for e in events if e["type"] == "delta")
        self.assertNotIn("<think>", deltas)
        self.assertNotIn("internal", deltas)
        self.assertIn("结论", deltas)
        self.assertIn("数据正常。", deltas)
        done_ev = events[-1]
        sid = done_ev["session"]["id"]
        self.assertEqual(len(done_ev["session"]["messages"]), 2)
        self.assertEqual(len(ai_chat.list_sessions(self.db)["sessions"]), 1)

        # 2) Plain JSON fallback when upstream ignores stream=True
        plain_body = json.dumps(
            {"choices": [{"message": {"content": "非流式回退成功"}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeResp(plain_body, "application/json")):
            fb_events = list(llm.call_llm_stream(self.db, "ai_copilot", "hello", model_id="m_stream"))

        self.assertEqual([e["type"] for e in fb_events], ["delta", "done"])
        self.assertEqual(fb_events[0]["content"], "非流式回退成功")
        self.assertEqual(fb_events[1]["content"], "非流式回退成功")

        # Cleanup session check
        self.assertTrue(ai_chat.delete_session(self.db, sid)["removed"])

    def test_v500_shell_html_anchors_preserved(self) -> None:
        html = Path("web/index.html").read_text(encoding="utf-8")
        for needle in (
            "/shell_v5.css",
            "/workbench_v5.js",
            'id="spSidebar"',
            'id="btnToggleSidebar"',
            'id="tab-hub"',
            'id="tab-chat"',
            'id="mvMacroPulse"',
            'id="btnConfigCenter"',
            'id="btnEmergency"',
            'id="searchInput"',
        ):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
