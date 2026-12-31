# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v7.6 专项离线测试：
1. 模拟盘引擎（账户、持仓看板、T+1、佣金/印花税、交割单 CSV、动作日志、自动止盈止损/移动回撤、自动买卖）。
2. 智能选股 4 步流水线（全量策略扫描、交叉验证、Step 3 行情总览8子页签+短线连板+趋势题材全量融合提交AI、特殊策略筛选与双资金方案）。
3. 定时自动运行器（交易日过滤、时段匹配、同日去重、启停）。
4. 全套新增 HTTP API 端点与 CSV 下载校验。
"""

from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

from backend import auto_timer, paper_sim, smart_pick
from backend.db import Database
from backend.server import create_server


def _make_bars(prices: list[float], *, vol: float = 2000000.0) -> list[dict]:
    out = []
    for i, c in enumerate(prices):
        prev = prices[i - 1] if i > 0 else c
        amt = c * vol
        out.append(
            {
                "time": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "open": round(prev, 2),
                "high": round(max(prev, c) * 1.01, 2),
                "low": round(min(prev, c) * 0.99, 2),
                "close": round(c, 2),
                "volume": vol,
                "amount": amt,
                "pct": round(((c - prev) / prev * 100.0), 2) if prev > 0 else 0.0,
            }
        )
    return out


class TestV760SmartPickAndPaperSim(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "v760.db")

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_paper_sim_lifecycle_t1_fees_and_auto_exits(self) -> None:
        paper_sim.sync_initial_cash_if_unused(self.db, 50000.0)
        d0 = paper_sim.get_dashboard(self.db, refresh_quotes=False)
        self.assertEqual(d0["account"]["initial_cash"], 50000.0)

        # Fee checks
        f_buy_a = paper_sim.calc_fees(10000.0, "BUY", is_etf=False)
        self.assertEqual(f_buy_a["commission"], 5.0)
        self.assertEqual(f_buy_a["stamp_duty"], 0.0)
        f_sell_a = paper_sim.calc_fees(10000.0, "SELL", is_etf=False)
        self.assertEqual(f_sell_a["stamp_duty"], 5.0)
        f_sell_etf = paper_sim.calc_fees(10000.0, "SELL", is_etf=True)
        self.assertEqual(f_sell_etf["stamp_duty"], 0.0)
        self.assertEqual(f_sell_etf["commission"], 1.0)

        # Buy 200 shares A-share (rounds down 250 -> 200)
        b_res = paper_sim.execute_buy(self.db, "600519", 250, price=100.0, name="贵州茅台", is_etf=False, source_strategy="ma_cross")
        self.assertTrue(b_res["ok"])
        self.assertEqual(b_res["shares"], 200)
        self.assertEqual(b_res["fees"]["commission"], 5.0)

        # Same-day T+1 sell blocked
        s_blocked = paper_sim.execute_sell(self.db, "600519", 100, price=105.0, enforce_t1=True)
        self.assertFalse(s_blocked["ok"])
        self.assertEqual(s_blocked.get("reason_code"), "T_PLUS_1_LOCKED")

        # Move last_buy_date to yesterday to simulate next trading day
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE sim_positions SET last_buy_date = '2026-01-01', today_bought_shares = 0 WHERE code = '600519'")

        # Check trailing stop / take profit
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={"600519": {"price": 120.0, "pct": 5.0}}):
            dash = paper_sim.get_dashboard(self.db, refresh_quotes=True)
            self.assertEqual(dash["positions"][0]["peak_price"], 120.0)
            self.assertGreater(dash["positions"][0]["unrealized_pnl_pct"], 15.0)
            exit_res = paper_sim.check_positions_for_auto_sell(
                self.db,
                {"stop_loss_enabled": True, "stop_loss_pct": 6.0, "take_profit_enabled": True, "take_profit_pct": 15.0, "trailing_stop_enabled": True, "trailing_stop_pct": 5.0, "strategy_sell_enabled": False},
                enforce_t1=True,
                refresh_quotes=True,
            )
            self.assertEqual(exit_res["sold_count"], 1)
            self.assertEqual(exit_res["sold"][0]["trigger_type"], "AUTO_TAKE_PROFIT")
            self.assertGreater(exit_res["sold"][0]["realized_pnl"], 0)

        # Deliveries + CSV + action logs
        dels = paper_sim.list_deliveries(self.db)
        self.assertEqual(dels["count"], 2)
        csv_txt = paper_sim.export_deliveries_csv(self.db)
        self.assertIn("交割单ID", csv_txt)
        self.assertIn("600519", csv_txt)
        acts = paper_sim.list_action_logs(self.db)
        act_types = {a["action_type"] for a in acts["items"]}
        self.assertIn("BUY_FILLED", act_types)
        self.assertIn("SELL_SKIPPED", act_types)
        self.assertIn("AUTO_TAKE_PROFIT", act_types)

        # Stop-loss test
        paper_sim.execute_buy(self.db, "000001", 500, price=10.0, name="平安银行", is_etf=False)
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE sim_positions SET last_buy_date = '2026-01-01', today_bought_shares = 0 WHERE code = '000001'")
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={"000001": {"price": 9.0, "pct": -5.0}}):
            sl_res = paper_sim.check_positions_for_auto_sell(
                self.db,
                {"stop_loss_enabled": True, "stop_loss_pct": 6.0, "take_profit_enabled": False, "trailing_stop_enabled": False, "strategy_sell_enabled": False},
            )
            self.assertEqual(sl_res["sold_count"], 1)
            self.assertEqual(sl_res["sold"][0]["trigger_type"], "AUTO_STOP_LOSS")

        # Reset
        rst = paper_sim.reset_account(self.db, initial_cash=80000.0)
        self.assertTrue(rst["ok"])
        self.assertEqual(rst["dashboard"]["account"]["cash"], 80000.0)
        self.assertEqual(rst["dashboard"]["account"]["position_count"], 0)

    def test_smart_pick_full_4_steps_and_step3_all_market_subtabs(self) -> None:
        # Configure DB with a dummy LLM model & watchlist
        self.db.upsert_llm_model({
            "id": "m_sp", "alias": "测试大模型", "provider": "openai", "model": "gpt-test",
            "api_key": "sk-test-123", "base_url": "https://example.com/v1", "make_default": True,
        })
        self.db.add_watchlist("600036", "招商银行", False, "核心底仓关注")

        saved = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"real_capital": 50000.0, "real_max_single_pct": 40.0, "sim_capital": 100000.0, "sim_max_single_pct": 30.0, "sim_auto_trade": True},
            "scan": {"universe": "watchlist", "scan_limit": 10, "lookback_days": 5, "include_quant": True, "include_ai_prompts": True, "ai_prompt_mode": "selected", "ai_prompt_keys": ["ai_1"]},
            "special_filters": {"no_chase_high_enabled": True, "max_daily_pct": 6.0, "max_5d_pct": 25.0, "min_amount_yi_enabled": False, "exclude_st": True},
        })
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["sim_cash_synced"])

        # Two stocks: 600036 (+2.0% normal buy), 300750 (+8.5% surge -> rejected by no_chase_high)
        bars_ok = _make_bars([30.0 + i * 0.05 for i in range(60)] + [33.0, 33.66], vol=5000000.0)
        bars_hot = _make_bars([10.0 + i * 0.02 for i in range(60)] + [11.2, 12.15], vol=5000000.0)

        def fake_universe(db, u, custom_codes=None, scan_limit=80):
            return "测试池(2)", [{"code": "600036", "name": "招商银行"}, {"code": "300750", "name": "宁德时代"}], 2

        def fake_klines(db, code, period="1d", limit=320):
            if code == "300750":
                return {"code": "300750", "name": "宁德时代", "is_etf": False, "bars": bars_hot}
            return {"code": "600036", "name": "招商银行", "is_etf": False, "bars": bars_ok}

        def fake_eval_strategy(bars, strategy_id, params=None):
            acts = [0] * len(bars)
            if strategy_id in ("ma_cross", "macd_cross"):
                acts[-1] = 1
            return {"actions": acts, "reasons": ["测试买入"] * len(bars), "latest_metrics": {}}

        captured_prompts: dict[str, list[str]] = {"smart_pick": [], "smart_pick_stock_deep": [], "other": []}

        def fake_call_llm(db, prompt_key, user_content, **kwargs):
            bucket = prompt_key if prompt_key in captured_prompts else "other"
            captured_prompts[bucket].append(user_content)
            if prompt_key == "smart_pick":
                return {
                    "ok": True,
                    "model": "gpt-test",
                    "content": (
                        "### 市场全景研判\n结合行情总览8子页签、短线连板与趋势题材，当前中性偏多。\n"
                        '```json\n{"market_stance":"偏多","main_themes":["AI算力","高股息"],'
                        '"items":[{"code":"600036","verdict":"推荐","ai_score":86,"logic":"政策催化+银行资金回流","risk":"利率波动","ref_entry":33.5,"ref_stop":31.5},'
                        '{"code":"300750","verdict":"推荐","ai_score":80,"logic":"锂电龙头放量","risk":"短线偏热","ref_entry":12.0,"ref_stop":11.0}]}\n```'
                    ),
                }
            return {
                "ok": True,
                "model": "gpt-test",
                "content": 'AI初筛\n```json\n{"picks":[{"code":"600036","name":"招商银行","reason":"AI策略共振","risk":"波动"}]}\n```',
            }

        patches = [
            patch("backend.strategy_library._resolve_scan_universe", side_effect=fake_universe),
            patch("backend.smart_pick.market.fetch_klines", side_effect=fake_klines),
            patch("backend.strategy_library.evaluate_strategy", side_effect=fake_eval_strategy),
            patch("backend.strategy_library.evaluate_composite", return_value={"actions": [0] * 62, "reasons": [""] * 62}),
            patch("backend.smart_pick.ai_strategies._collect_market_context", return_value=("## mock ctx", {"600036": {"code": "600036", "name": "招商银行", "price": 33.66, "pct": 2.0}}, "mock")),
            patch("backend.smart_pick.llm.call_llm", side_effect=fake_call_llm),
            patch("backend.smart_pick.buyer_intel.fetch_stock_buyer_audit", return_value={"ok": True, "grade": "pass", "inflection_label": "稳健增长", "valuation": {"pe_ttm": 6.5, "pb": 0.9}, "quarters": [{"roe": 14.2}], "red_flags": [], "yellow_flags": [], "green_highlights": ["ROE高"]}),
            patch("backend.smart_pick.news_review.fetch_market_overview", return_value={"indices": [{"name": "上证指数", "code": "000001", "price": 3400, "pct": 0.8}], "breadth": {"breadth_available": True, "up": 3200, "down": 1800, "flat": 100}, "top_sectors": [{"name": "银行", "pct": 2.1}], "worst_sectors": [{"name": "煤炭", "pct": -0.5}]}),
            patch("backend.smart_pick.buyer_intel.fetch_market_macro_pulse", return_value={"margin": {"ok": True, "date": "2026-12-29", "balance_yi": 18000, "net_buy_yi": 50, "trend_5d_yi": 120}, "etf_shares": {"ok": True, "items": [{"name": "沪深300ETF", "shares_yi": 300}]}, "emotion": {"ok": True, "latest": {"limit_up": 68, "streak": 12, "max_height": 5, "yday_premium_pct": 2.3}, "days": [{"date": "2026-12-29", "limit_up": 68, "max_height": 5}]}}),
            patch("backend.smart_pick.market.fetch_batch_quotes", return_value={"600036": {"price": 33.66, "pct": 2.0, "name": "招商银行"}}),
            patch("backend.smart_pick.radar.view", return_value={"day": "2026-12-30", "quotes": [{"code": "002001", "name": "连板龙头", "height": 4, "concepts": ["AI算力"], "industry": "计算机"}]}),
            patch("backend.smart_pick.radar.groups", return_value={"concept": [{"name": "AI算力", "count": 9}], "industry": [{"name": "计算机", "count": 5}]}),
            patch("backend.smart_pick.fund_flow.get_fund_flow_overview", return_value={"date": "2026-12-30", "industry": {"top_inflow": [{"name": "银行", "net_inflow_yi": 18.5}], "top_outflow": []}, "concept": {"top_inflow": [{"name": "AI算力", "net_inflow_yi": 32.1}], "top_outflow": []}}),
            patch("backend.smart_pick.lhb.fetch_lhb_daily", return_value={"date": "2026-12-30", "items": [{"code": "600036", "name": "招商银行", "pct": 2.0, "net_buy_wan": 5000, "reason": "机构大买"}]}),
            patch("backend.smart_pick.hot_center.fetch_hot_stocks_cn", return_value={"items": [{"code": "600036", "name": "招商银行"}]}),
            patch("backend.smart_pick.hot_center.fetch_hot_topics", return_value={"items": [{"title": "高股息重估"}]}),
            patch("backend.smart_pick.hot_center.fetch_concept_events", return_value={"items": [{"title": "算力中心扩建事件"}]}),
            patch("backend.smart_pick.hot_center.get_upcoming_timeline_context", return_value={"items": [{"date": "2027-01-05", "title": "科技大会"}]}),
            patch("backend.smart_pick.notices.fetch_stock_notices", return_value={"items": [{"code": "600036", "name": "招商银行", "title": "招商银行增持公告", "category": "利好"}]}),
            patch("backend.smart_pick.policy_news.get_policy_news_view", return_value={"items": [{"dept": "证监会", "sectors": ["金融"], "title": "鼓励中长期资金入市政策"}]}),
            patch("backend.smart_pick.theme_radar.build_theme_radar", return_value={"themes": [{"name": "AI算力", "kind": "概念", "today_limit_up": 9, "count_5d": 22, "net_inflow_yi": 32.1, "leaders": [{"name": "连板龙头", "pattern": "4连板"}]}]}),
        ]
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)

            # Step 5 auto_trade_from_smart_pick: patch to trading hours (10:15) so signal check runs
            dt_open = datetime(2026, 12, 29, 10, 15, 0)
            with patch("backend.paper_sim.get_market_session_state", return_value={"in_trading_session": True, "phase": "morning", "phase_label": "早盘", "market_time": "2026-12-29 10:15:00", "is_trading_day": True, "next_trading_day": None}):
                res = smart_pick.run_smart_pick_pipeline(self.db, trigger_source="unit_test")
            self.assertTrue(res["ok"])
            run = res["run"]

            # Step 1 verification
            self.assertGreater(run["step1"]["summary"]["buy_records_count"], 0)
            s1_types = {r["strategy_type"] for r in run["step1"]["records"]}
            self.assertIn("quant", s1_types)
            self.assertIn("ai_prompt", s1_types)

            # Step 2 verification
            self.assertEqual(run["step2"]["summary"]["candidates_count"], 2)
            c_map = {c["code"]: c for c in run["step2"]["candidates"]}
            self.assertTrue(c_map["600036"]["quant_ai_resonance"])

            # Step 3 verification: ALL 10 manifest entries ok + present in LLM prompt
            manifest = run["step3"]["context_manifest"]
            expected_keys = {
                "desk:overview", "desk:watch", "desk:boards", "desk:fundflow",
                "desk:lhb", "desk:hot", "desk:notices", "desk:policy",
                "boards", "themes",
            }
            self.assertEqual({m["key"] for m in manifest}, expected_keys)
            for m in manifest:
                self.assertEqual(m["status"], "ok", f"Manifest {m['key']} should be ok: {m}")
            self.assertEqual(run["step3"]["market_stance"], "偏多")
            self.assertGreaterEqual(run["step3"]["deep_analyzed_count"], 1)
            step3_prompt = captured_prompts["smart_pick"][-1]
            for marker in (
                "【行情总览 · overview】", "【行情总览 · watch】", "【行情总览 · boards】",
                "【行情总览 · fundflow】", "【行情总览 · lhb】", "【行情总览 · hot】",
                "【行情总览 · notices】", "【行情总览 · policy】",
                "【短线连板 · boards】", "【趋势题材 · themes】",
                "核心底仓关注", "AI算力", "鼓励中长期资金入市政策", "招商银行增持公告", "连板龙头",
            ):
                self.assertIn(marker, step3_prompt, f"Step 3 AI prompt missing: {marker}")

            # Step 4 verification: no_chase_high rejects 300750 (+8.5%), passes 600036 (+2.0%)
            self.assertEqual([p["code"] for p in run["step4"]["real_picks"]], ["600036"])
            self.assertEqual([p["code"] for p in run["step4"]["sim_picks"]], ["600036"])
            rej_codes = {r["code"]: r["failed_rules"] for r in run["step4"]["rejected_candidates"]}
            self.assertIn("300750", rej_codes)
            self.assertTrue(any("不追高" in x for x in rej_codes["300750"]))

            # Different capitals yield different lot sizes
            real_sh = run["step4"]["real_picks"][0]["suggested_shares"]   # 20000 / 3366 = 500
            sim_sh = run["step4"]["sim_picks"][0]["suggested_shares"]     # 30000 / 3366 = 800
            self.assertLess(real_sh, sim_sh)

            # Step 5 enqueued into watch queue; verify dynamic sizing & run watch tick with buy signal
            self.assertEqual(run["sim_trade_result"]["enqueued"], 1)
            self.assertGreater(run["step4"]["sim_picks"][0]["target_weight_pct"], 0)
            self.assertTrue(run["step4"]["sim_picks"][0]["position_tier"])
            self.assertTrue(run["step4"]["sim_picks"][0]["sizing_reason"])

            # Toggle no_chase_high OFF -> 300750 passes!
            res2 = smart_pick.run_smart_pick_pipeline(
                self.db,
                trigger_source="unit_test_no_filter",
                overrides={"special_filters": {"no_chase_high_enabled": False}, "capital": {"sim_auto_trade": False}},
            )
            passed_codes = {p["code"] for p in res2["run"]["step4"]["passed_candidates"]}
            self.assertIn("300750", passed_codes)

    def test_auto_timer_matching_and_dedup(self) -> None:
        smart_pick.save_smart_pick_config(self.db, {
            "timer": {"enabled": True, "trading_days_only": True, "run_times": ["09:40", "14:35"], "auto_sell_check_interval_min": 0},
        })
        timer = auto_timer.SmartPickTimer(self.db, poll_interval_sec=10.0)
        called: list[str] = []

        def fake_runner(db, trigger_source=""):
            called.append(trigger_source)
            return {"ok": True}

        # Trading day Tuesday 2026-12-29 09:41
        dt = datetime(2026, 12, 29, 9, 41, 0)
        with patch("backend.auto_timer.cal.is_trading_day", return_value=True):
            r1 = timer.check_once(now=dt, runner=fake_runner)
            r2 = timer.check_once(now=dt, runner=fake_runner)
        self.assertTrue(r1["ran_pick"])
        self.assertEqual(r1["slot"], "09:40")
        self.assertFalse(r2["ran_pick"])  # deduplicated
        self.assertEqual(called, ["timer:09:40"])

        hint = auto_timer.compute_next_run_hint({"enabled": True, "trading_days_only": True, "run_times": ["09:40", "14:35"]}, now=dt)
        self.assertEqual(hint, "今日 14:35")

    def test_http_endpoints_and_csv(self) -> None:
        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def _get(path: str):
                with urllib.request.urlopen(base + path, timeout=5) as r:
                    return r.status, r.headers.get("Content-Type", ""), r.read()

            def _post(path: str, data: dict):
                req = urllib.request.Request(
                    base + path,
                    data=json.dumps(data).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            st, _, raw = _get("/api/smart-pick/config")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["ok"])

            st, body = _post("/api/paper-sim/buy", {"code": "510300", "name": "沪深300ETF", "shares": 1000, "price": 4.0, "require_market_open": False})
            self.assertEqual(st, 200)
            self.assertTrue(body["ok"])

            st, _, raw = _get("/api/paper-sim/watch?refresh=0")
            self.assertEqual(st, 200)
            wv = json.loads(raw)
            self.assertTrue(wv["ok"])
            self.assertIn("session", wv)
            self.assertIn("watch_queue", wv)

            st, w_add = _post("/api/paper-sim/watch/add", {"code": "600036", "name": "招商银行", "target_shares": 300, "target_weight_pct": 18.0, "ref_entry": 35.0})
            self.assertEqual(st, 200)
            self.assertTrue(w_add["ok"])

            st, w_tick = _post("/api/paper-sim/watch/tick", {"refresh_quotes": False})
            self.assertEqual(st, 200)
            self.assertTrue(w_tick["ok"])

            req_del = urllib.request.Request(base + "/api/paper-sim/watch/600036", method="DELETE")
            with urllib.request.urlopen(req_del, timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])

            st, _, raw = _get("/api/paper-sim/dashboard?refresh=0")
            self.assertEqual(st, 200)
            dash = json.loads(raw)
            self.assertEqual(dash["account"]["position_count"], 1)

            st, ct, raw = _get("/api/paper-sim/deliveries.csv")
            self.assertEqual(st, 200)
            self.assertIn("text/csv", ct)
            self.assertIn("510300", raw.decode("utf-8"))

            st, _, raw = _get("/api/paper-sim/actions")
            self.assertEqual(st, 200)
            self.assertGreaterEqual(json.loads(raw)["count"], 1)

            st, _, raw = _get("/api/smart-pick/runs")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["ok"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_smart_pick_active_job_recovery_and_dedup(self) -> None:
        gate = threading.Event()
        entered = threading.Event()

        def slow_pipeline(db, *, trigger_source="manual", overrides=None, progress_cb=None):
            if progress_cb:
                progress_cb(45, "第二步交叉验证中…")
            entered.set()
            gate.wait(timeout=5.0)
            return {"ok": True, "run": {"id": "sp_mock_done"}}

        with patch("backend.smart_pick.run_smart_pick_pipeline", side_effect=slow_pipeline):
            j1 = smart_pick.start_smart_pick_job(self.db, trigger_source="manual")
            self.assertTrue(j1["ok"])
            self.assertFalse(j1.get("already_running"))
            self.assertTrue(entered.wait(timeout=3.0))

            # Duplicate start returns the same running job
            j2 = smart_pick.start_smart_pick_job(self.db, trigger_source="manual")
            self.assertTrue(j2["ok"])
            self.assertTrue(j2.get("already_running"))
            self.assertEqual(j2["job_id"], j1["job_id"])

            # list_smart_pick_runs & /api/smart-pick/jobs/active expose active_job
            runs_res = smart_pick.list_smart_pick_runs(self.db)
            self.assertIsNotNone(runs_res["active_job"])
            self.assertEqual(runs_res["active_job"]["job_id"], j1["job_id"])
            self.assertEqual(runs_res["active_job"]["progress"], 45)

            active_res = smart_pick.get_smart_pick_job("active", db=self.db)
            self.assertTrue(active_res["ok"])
            self.assertEqual(active_res["job"]["job_id"], j1["job_id"])

            gate.set()
            import time
            for _ in range(50):
                st_done = smart_pick.get_smart_pick_job(j1["job_id"], db=self.db)
                if st_done.get("status") == "completed":
                    break
                time.sleep(0.05)

            self.assertEqual(st_done["status"], "completed")
            self.assertEqual(st_done["run_id"], "sp_mock_done")
            self.assertIsNone(smart_pick.get_active_smart_pick_job(self.db))

        # Stale running job in kv_settings (simulated restart) transitions to interrupted
        stale = {
            "job_id": "spj_stale_test",
            "status": "running",
            "progress": 60,
            "message": "执行中",
            "started_at": "2026-12-30 10:00:00",
        }
        smart_pick._persist_job_state(self.db, stale)
        self.assertIsNone(smart_pick.get_active_smart_pick_job(self.db))
        after = smart_pick.get_smart_pick_job("spj_stale_test", db=self.db)
        self.assertTrue(after["ok"])
        self.assertEqual(after["status"], "interrupted")

    def test_trading_hours_guard_realtime_watch_and_dynamic_sizing(self) -> None:
        # 1. Dynamic position sizing: high-conviction vs low-conviction at identical price
        passed = [
            {
                "time": "2026-12-29 10:00:00", "code": "600036", "name": "招商银行", "is_etf": False,
                "price": 30.0, "pct_1d": 1.2, "pct_5d": 3.0, "cv_score": 88.0, "cv_grade": "A 强共振",
                "ai_verdict": "推荐", "ai_score": 90.0, "final_score": 89.0, "ai_suggested_weight_pct": 28.0,
                "ai_logic": "高景气", "ai_risk": "低", "ref_entry": 30.0, "ref_stop": 28.0,
                "buy_strategy_count": 5, "sell_conflict_count": 0, "quant_ai_resonance": True,
                "fundamental": {"red_flags": []}, "primary_strategy_id": "ma_cross", "buy_strategies": [{"name": "MA"}],
            },
            {
                "time": "2026-12-29 10:00:00", "code": "601318", "name": "中国平安", "is_etf": False,
                "price": 30.0, "pct_1d": 0.5, "pct_5d": 1.0, "cv_score": 58.0, "cv_grade": "C 观察",
                "ai_verdict": "观察", "ai_score": 56.0, "final_score": 57.0, "ai_suggested_weight_pct": 0.0,
                "ai_logic": "一般", "ai_risk": "中", "ref_entry": 30.0, "ref_stop": 28.0,
                "buy_strategy_count": 1, "sell_conflict_count": 1, "quant_ai_resonance": False,
                "fundamental": {"red_flags": []}, "primary_strategy_id": "ma_cross", "buy_strategies": [{"name": "MA"}],
            },
        ]
        picks, _skipped = smart_pick._allocate_for_capital(
            passed, total_capital=100000.0, available_cash=100000.0,
            max_single_pct=30.0, max_positions=5, account_label="模拟盘", market_stance="偏多",
        )
        self.assertEqual(len(picks), 2)
        p_hi, p_lo = picks[0], picks[1]
        self.assertGreater(p_hi["target_weight_pct"], p_lo["target_weight_pct"])
        self.assertGreater(p_hi["suggested_shares"], p_lo["suggested_shares"])
        self.assertGreater(p_hi["suggested_lots"], 1)  # NOT always 1 lot!
        self.assertEqual(p_hi["position_tier"], "核心重仓")
        self.assertEqual(p_lo["position_tier"], "轻仓试探")

        # 2. After-hours (18:00) strictly blocks buy/sell & defers auto_trade to watch queue
        dt_closed = datetime(2026, 12, 29, 18, 0, 0)
        b_closed = paper_sim.execute_buy(self.db, "600036", 500, price=30.0, name="招商银行", require_market_open=True, now=dt_closed)
        self.assertFalse(b_closed["ok"])
        self.assertEqual(b_closed.get("reason_code"), "MARKET_CLOSED")

        cfg = smart_pick.get_smart_pick_config(self.db)
        at_closed = paper_sim.auto_trade_from_smart_pick(self.db, picks, cfg, run_id="r_closed", now=dt_closed)
        self.assertTrue(at_closed["deferred_after_hours"])
        self.assertEqual(at_closed["enqueued"], 2)
        self.assertEqual(len(at_closed["buys"]), 0)
        self.assertEqual(len(paper_sim.list_watch_queue(self.db, include_done=False)), 2)

        # 3. Next trading day open (2026-12-30 10:15): only stock with live buy signal executes, other keeps WATCHING
        dt_open = datetime(2026, 12, 30, 10, 15, 0)
        def fake_signal(db, item, lp, lpct, c):
            if item["code"] == "600036":
                return True, "盘中 15 分钟策略触发买入信号"
            return False, "尚未触发买入信号"

        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={
            "600036": {"price": 30.0, "pct": 1.5, "name": "招商银行"},
            "601318": {"price": 30.0, "pct": 0.2, "name": "中国平安"},
        }), patch("backend.paper_sim._evaluate_realtime_buy_signal", side_effect=fake_signal):
            tick = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_open, refresh_quotes=True)
            self.assertEqual(len(tick["buys"]), 1)
            self.assertEqual(tick["buys"][0]["code"], "600036")
            self.assertEqual(tick["buys"][0]["trigger_type"], "AUTO_SIGNAL_BUY")
            self.assertGreater(tick["buys"][0]["shares"], 100)  # dynamic multi-lot buy!

        wq = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq["600036"]["status"], "TRIGGERED_BOUGHT")
        self.assertEqual(wq["601318"]["status"], "WATCHING")

        # 4. auto_timer runs realtime watch during trading hours EVEN WHEN timer.enabled=False
        smart_pick.save_smart_pick_config(self.db, {"timer": {"enabled": False, "watch_interval_sec": 10}})
        timer = auto_timer.SmartPickTimer(self.db, poll_interval_sec=5.0)
        watched: list[str] = []
        with patch("backend.auto_timer.cal.is_cn_trading_time", return_value=True):
            r_open = timer.check_once(now=dt_open, watch_runner=lambda db, c, now=None: watched.append("tick"))
        self.assertTrue(r_open["ran_watch"])
        self.assertEqual(watched, ["tick"])

        with patch("backend.auto_timer.cal.is_cn_trading_time", return_value=False):
            r_off = timer.check_once(now=dt_closed, watch_runner=lambda db, c, now=None: watched.append("tick2"))
        self.assertFalse(r_off["ran_watch"])
        self.assertEqual(watched, ["tick"])

    def test_multi_session_slots_overnight_orders_and_expiry(self) -> None:
        # 1. Config persistence & auto-sync of session_slots + custom_times -> run_times
        saved = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"overnight_max_gap_pct": 4.5, "sim_auto_trade": True, "sim_trading_hours_only": True},
            "timer": {
                "enabled": True,
                "session_slots": [
                    {"key": "pre_open", "enabled": True, "time": "09:15"},
                    {"key": "morning", "enabled": False, "time": "09:45"},
                    {"key": "midday", "enabled": False, "time": "13:15"},
                    {"key": "tail", "enabled": True, "time": "14:35"},
                    {"key": "post_close", "enabled": True, "time": "18:30"},
                    {"key": "overnight", "enabled": True, "time": "20:30"},
                ],
                "custom_times": ["10:30"],
            },
        })
        cfg = saved["config"]
        self.assertEqual(cfg["capital"]["overnight_max_gap_pct"], 4.5)
        self.assertEqual(cfg["timer"]["run_times"], ["09:15", "10:30", "14:35", "18:30", "20:30"])

        # 2. Pre-open (2026-12-29 09:15) -> SIGNAL_WATCH valid today, does NOT buy before open
        dt_pre = datetime(2026, 12, 29, 9, 15, 0)
        p_pre = [{"code": "600036", "name": "招商银行", "is_etf": False, "price": 30.0, "suggested_shares": 500, "target_weight_pct": 20.0, "position_tier": "标准主仓"}]
        r_pre = paper_sim.auto_trade_from_smart_pick(self.db, p_pre, cfg, run_id="r_pre", trigger_source="timer:pre_open:09:15", now=dt_pre)
        self.assertTrue(r_pre["deferred_after_hours"])
        self.assertEqual(r_pre["slot_meta"]["slot_type"], "pre_open")
        self.assertEqual(r_pre["slot_meta"]["execution_mode"], "SIGNAL_WATCH")
        self.assertEqual(r_pre["slot_meta"]["valid_until_date"], "2026-12-29")

        # 3. Overnight (2026-12-29 20:30) -> OVERNIGHT_OPEN valid next trading day (2026-12-30), does NOT execute at 20:30
        dt_on = datetime(2026, 12, 29, 20, 30, 0)
        p_on = [
            {"code": "000001", "name": "平安银行", "is_etf": False, "price": 10.0, "suggested_shares": 1000, "target_weight_pct": 20.0, "position_tier": "标准主仓"},
            {"code": "601318", "name": "中国平安", "is_etf": False, "price": 50.0, "suggested_shares": 300, "target_weight_pct": 18.0, "position_tier": "轻仓试探"},
        ]
        r_on = paper_sim.auto_trade_from_smart_pick(self.db, p_on, cfg, run_id="r_on", trigger_source="timer:overnight:20:30", now=dt_on)
        self.assertTrue(r_on["deferred_after_hours"])
        self.assertEqual(r_on["slot_meta"]["execution_mode"], "OVERNIGHT_OPEN")
        self.assertEqual(r_on["slot_meta"]["valid_until_date"], "2026-12-30")
        self.assertEqual(len(r_on["buys"]), 0)

        # 4. Next trading day open (2026-12-30 09:31):
        #    - 000001 opens at +2.0% (<= 4.5%) -> AUTO_OVERNIGHT_BUY fills!
        #    - 601318 opens at +7.5% (> 4.5%) -> gap-protected, downgraded to SIGNAL_WATCH!
        #    - 600036 (valid 2026-12-29 < 2026-12-30) -> auto-EXPIRED!
        dt_nxt_open = datetime(2026, 12, 30, 9, 31, 0)
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={
            "000001": {"price": 10.2, "pct": 2.0, "name": "平安银行"},
            "601318": {"price": 53.75, "pct": 7.5, "name": "中国平安"},
            "600036": {"price": 30.1, "pct": 0.3, "name": "招商银行"},
        }):
            tick = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_nxt_open, refresh_quotes=True)
            self.assertEqual(len(tick["buys"]), 1)
            self.assertEqual(tick["buys"][0]["code"], "000001")
            self.assertEqual(tick["buys"][0]["trigger_type"], "AUTO_OVERNIGHT_BUY")
            self.assertGreater(tick["buys"][0]["shares"], 100)

        wq = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq["000001"]["status"], "TRIGGERED_BOUGHT")
        self.assertEqual(wq["601318"]["status"], "WATCHING")
        self.assertEqual(wq["601318"]["execution_mode"], "SIGNAL_WATCH")
        self.assertIn("超过保护上限", wq["601318"]["last_signal_state"])
        self.assertEqual(wq["600036"]["status"], "EXPIRED")

        act_types = {a["action_type"] for a in paper_sim.list_action_logs(self.db)["items"]}
        self.assertIn("OVERNIGHT_QUEUED", act_types)
        self.assertIn("AUTO_OVERNIGHT_BUY", act_types)
        self.assertIn("WATCH_ALERT", act_types)
        self.assertIn("WATCH_EXPIRED", act_types)

    def test_open_extreme_scenarios_10cm_6cm_minus3cm_minus10cm_rebound(self) -> None:
        # 1. Board-aware price limit pct
        self.assertEqual(paper_sim.get_price_limit_pct("600519", "贵州茅台", False), 10.0)
        self.assertEqual(paper_sim.get_price_limit_pct("300750", "宁德时代", False), 20.0)
        self.assertEqual(paper_sim.get_price_limit_pct("688981", "中芯国际", False), 20.0)
        self.assertEqual(paper_sim.get_price_limit_pct("588000", "科创50ETF", True), 20.0)
        self.assertEqual(paper_sim.get_price_limit_pct("510300", "沪深300ETF", True), 10.0)
        self.assertEqual(paper_sim.get_price_limit_pct("832982", "锦波生物", False), 30.0)
        self.assertEqual(paper_sim.get_price_limit_pct("000002", "*ST测试", False), 5.0)

        # 2. Config persistence for open_rules
        saved = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_auto_trade": True, "sim_trading_hours_only": True, "sim_max_positions": 8},
            "sim_exit_rules": {
                "dynamic_exit_enabled": False,
                "breakeven_protect_enabled": False,
                "stop_loss_enabled": True,
                "stop_loss_pct": 6.0,
                "take_profit_enabled": True,
                "take_profit_pct": 15.0,
                "trailing_stop_enabled": True,
                "trailing_stop_pct": 5.0,
                "strategy_sell_enabled": False,
            },
            "open_rules": {
                "limit_up_buy_mode": "skip",
                "limit_up_hold_lock": True,
                "high_gap_pct": 5.0,
                "high_gap_mode": "wait_pullback",
                "high_gap_pos_scale": 0.6,
                "low_gap_min_pct": -2.5,
                "low_gap_max_pct": -6.5,
                "low_gap_rebound_pct": 1.2,
                "low_gap_pos_scale": 0.8,
                "limit_down_sell_block": True,
                "limit_down_rebound_enabled": False,
                "limit_down_rebound_trigger_pct": 2.0,
                "limit_down_rebound_pos_scale": 0.4,
            },
        })
        cfg = saved["config"]
        self.assertEqual(cfg["open_rules"]["high_gap_pos_scale"], 0.6)
        self.assertFalse(cfg["open_rules"]["limit_down_rebound_enabled"])

        # Seed held positions from previous trading day so T+1 allows selling
        dt_prev = datetime(2026, 12, 29, 10, 0, 0)
        paper_sim.execute_buy(self.db, "600001", 1000, price=10.0, name="涨停锁仓股", exit_rules=cfg["sim_exit_rules"], now=dt_prev)
        paper_sim.execute_buy(self.db, "600002", 1000, price=10.0, name="跌停受困股", exit_rules=cfg["sim_exit_rules"], now=dt_prev)

        # Seed watch candidates
        dt_open = datetime(2026, 12, 30, 9, 31, 0)
        paper_sim.enqueue_watch_candidates(self.db, [
            {"code": "600010", "name": "一字涨停股", "is_etf": False, "price": 10.0, "suggested_shares": 1000, "target_weight_pct": 20.0},
            {"code": "600020", "name": "高开六点股", "is_etf": False, "price": 10.0, "suggested_shares": 1000, "target_weight_pct": 20.0},
            {"code": "600030", "name": "低开三半股", "is_etf": False, "price": 10.0, "suggested_shares": 1000, "target_weight_pct": 20.0},
            {"code": "600040", "name": "跌停翘板股", "is_etf": False, "price": 10.0, "suggested_shares": 1000, "target_weight_pct": 20.0},
        ], trigger_source="overnight", max_open_gap_pct=5.0, now=dt_prev)

        # Tick 1: extreme open at 09:31
        quotes_t1 = {
            "600001": {"price": 11.8, "pct": 10.0, "open_pct": 10.0, "low_pct": 10.0, "high_pct": 10.0, "name": "涨停锁仓股"},  # +18% profit (>15% TP) sealed at +10cm!
            "600002": {"price": 8.8,  "pct": -10.0, "open_pct": -10.0, "low_pct": -10.0, "high_pct": -10.0, "name": "跌停受困股"},  # -12% loss (<-6% SL) sealed at -10cm!
            "600010": {"price": 11.0, "pct": 10.0, "open_pct": 10.0, "low_pct": 10.0, "high_pct": 10.0, "name": "一字涨停股"},
            "600020": {"price": 10.6, "pct": 6.0, "open_pct": 6.0, "low_pct": 5.8, "high_pct": 6.2, "name": "高开六点股"},
            "600030": {"price": 9.65, "pct": -3.5, "open_pct": -3.5, "low_pct": -3.8, "high_pct": -3.4, "name": "低开三半股"},
            "600040": {"price": 9.0,  "pct": -10.0, "open_pct": -10.0, "low_pct": -10.0, "high_pct": -10.0, "name": "跌停翘板股"},
        }
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value=quotes_t1), \
             patch("backend.paper_sim.market.fetch_intraday", return_value={"points": [{"avg_price": 10.4}]}):
            t1 = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_open, refresh_quotes=True)
            self.assertEqual(len(t1["buys"]), 0)   # NO fake buy on +10cm, no blind chase on +6cm, no knife-catch on -3.5cm/-10cm!
            self.assertEqual(len(t1["sells"]), 0)  # 600001 locked on limit-up, 600002 blocked on limit-down!

        wq1 = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq1["600010"]["open_scenario"], "LIMIT_UP_SEALED")
        self.assertEqual(wq1["600020"]["open_scenario"], "HIGH_GAP")
        self.assertIn("超过保护上限", wq1["600020"]["last_signal_state"])
        self.assertEqual(wq1["600030"]["open_scenario"], "LOW_GAP")
        self.assertEqual(wq1["600040"]["open_scenario"], "LIMIT_DOWN_SEALED")

        # Tick 2: 09:45 — unsealing & pullbacks/rebounds!
        # - 600001 opens board to +7% (still >15% TP profit!) -> now sells with AUTO_TAKE_PROFIT!
        # - 600002 unseals to -5% (still <-6% SL loss!) -> now sells with AUTO_STOP_LOSS!
        # - 600020 (+6cm open) pulls back to +4.5% right on VWAP (10.45) -> AUTO_PULLBACK_BUY at 0.6x!
        # - 600030 (-3.5cm open) rebounds from -3.8% to -1.8% (+2.08%) above VWAP (9.75) -> AUTO_LOW_DIP_BUY at 0.8x!
        # - 600040 (-10cm open) rebounds to -5.0% (+5.56% from -10%) while limit_down_rebound_enabled=False -> alert only, NO buy!
        dt_t2 = datetime(2026, 12, 30, 9, 45, 0)
        quotes_t2 = {
            "600001": {"price": 11.6, "pct": 7.0, "open_pct": 10.0, "low_pct": 6.8, "high_pct": 10.0, "name": "涨停锁仓股"},
            "600002": {"price": 9.3,  "pct": -5.0, "open_pct": -10.0, "low_pct": -10.0, "high_pct": -4.8, "name": "跌停受困股"},
            "600010": {"price": 11.0, "pct": 10.0, "open_pct": 10.0, "low_pct": 10.0, "high_pct": 10.0, "name": "一字涨停股"},
            "600020": {"price": 10.45, "pct": 4.5, "open_pct": 6.0, "low_pct": 4.4, "high_pct": 6.2, "name": "高开六点股"},
            "600030": {"price": 9.82, "pct": -1.8, "open_pct": -3.5, "low_pct": -3.8, "high_pct": -1.5, "name": "低开三半股"},
            "600040": {"price": 9.50, "pct": -5.0, "open_pct": -10.0, "low_pct": -10.0, "high_pct": -4.8, "name": "跌停翘板股"},
        }
        def fake_vwap(db, code, force_refresh=False):
            vwaps = {"600020": 10.44, "600030": 9.75, "600040": 9.25}
            return {"points": [{"avg_price": vwaps.get(code, 10.0)}]}

        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value=quotes_t2), \
             patch("backend.paper_sim.market.fetch_intraday", side_effect=fake_vwap):
            t2 = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_t2, refresh_quotes=True)
            sold_codes = {s["code"]: s["trigger_type"] for s in t2["sells"]}
            self.assertEqual(sold_codes.get("600001"), "AUTO_TAKE_PROFIT")
            self.assertEqual(sold_codes.get("600002"), "AUTO_STOP_LOSS")
            bought_map = {b["code"]: b for b in t2["buys"]}
            self.assertEqual(bought_map["600020"]["trigger_type"], "AUTO_PULLBACK_BUY")
            self.assertEqual(bought_map["600030"]["trigger_type"], "AUTO_LOW_DIP_BUY")
            self.assertLess(bought_map["600020"]["shares"], bought_map["600030"]["shares"])  # 0.6x < 0.8x!
            self.assertNotIn("600040", bought_map)  # rebound switch OFF!

        wq2 = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq2["600040"]["open_scenario"], "LIMIT_DOWN_REBOUND")
        self.assertIn("未开启跌停撬板博弈开关", wq2["600040"]["last_signal_state"])

        # Tick 3: enable limit_down_rebound_enabled -> 600040 triggers AUTO_REBOUND_BUY at 0.4x!
        cfg_reb = smart_pick.save_smart_pick_config(self.db, {"open_rules": {"limit_down_rebound_enabled": True}})["config"]
        dt_t3 = datetime(2026, 12, 30, 9, 50, 0)
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={"600040": quotes_t2["600040"], "600010": quotes_t2["600010"]}), \
             patch("backend.paper_sim.market.fetch_intraday", side_effect=fake_vwap):
            t3 = paper_sim.run_realtime_watch_tick(self.db, cfg_reb, now=dt_t3, refresh_quotes=True)
            bought3 = {b["code"]: b for b in t3["buys"]}
            self.assertIn("600040", bought3)
            self.assertEqual(bought3["600040"]["trigger_type"], "AUTO_REBOUND_BUY")
            self.assertLess(bought3["600040"]["shares"], 1000)  # 0.4x trial position!
            self.assertNotIn("600010", bought3)  # still sealed limit-up!

    def test_timer_triggers_async_job_without_blocking_watch(self) -> None:
        smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_auto_trade": True, "sim_realtime_watch": True},
            "timer": {
                "enabled": True,
                "trading_days_only": True,
                "watch_interval_sec": 10,
                "session_slots": [
                    {"key": "morning", "enabled": True, "time": "09:45"},
                ],
                "custom_times": [],
            },
        })
        paper_sim.enqueue_watch_candidates(self.db, [
            {"code": "600036", "name": "招商银行", "is_etf": False, "price": 30.0, "suggested_shares": 200, "target_weight_pct": 15.0},
        ], trigger_source="pre_open", now=datetime(2026, 12, 31, 9, 15, 0))

        timer = auto_timer.SmartPickTimer(self.db, poll_interval_sec=5.0)
        called_async: list[str] = []
        called_watch: list[str] = []
        dt_0945 = datetime(2026, 12, 31, 9, 45, 0)

        def fake_start_job(db, *, trigger_source="manual", overrides=None):
            called_async.append(trigger_source)
            return {"ok": True, "job_id": "spj_async_0945", "status": "running"}

        with patch("backend.auto_timer.smart_pick.start_smart_pick_job", side_effect=fake_start_job), \
             patch("backend.auto_timer.cal.is_cn_trading_time", return_value=True):
            res = timer.check_once(now=dt_0945, watch_runner=lambda db, c, now=None: called_watch.append("tick"))

        self.assertTrue(res["ran_pick"])
        self.assertEqual(res.get("job_id"), "spj_async_0945")
        self.assertEqual(called_async, ["timer:morning:09:45"])
        self.assertTrue(res["ran_watch"])
        self.assertEqual(called_watch, ["tick"])

    def test_paper_sim_last_reset_at_and_step3_deep_reports(self) -> None:
        # 1. reset_account records last_reset_at and get_dashboard returns it
        rst = paper_sim.reset_account(self.db, initial_cash=100000.0)
        self.assertTrue(rst["ok"])
        acc = rst["dashboard"]["account"]
        self.assertTrue(bool(acc.get("last_reset_at")))
        dash2 = paper_sim.get_dashboard(self.db, refresh_quotes=False)
        self.assertEqual(dash2["account"]["last_reset_at"], acc["last_reset_at"])

        # 2. step3_deep_top_n config clamp & persistence
        s_cfg = smart_pick.save_smart_pick_config(self.db, {"scan": {"step3_deep_top_n": 2}})["config"]
        self.assertEqual(s_cfg["scan"]["step3_deep_top_n"], 2)
        s_clamp = smart_pick.save_smart_pick_config(self.db, {"scan": {"step3_deep_top_n": 99}})["config"]
        self.assertEqual(s_clamp["scan"]["step3_deep_top_n"], 10)
        s_cfg = smart_pick.save_smart_pick_config(self.db, {"scan": {"step3_deep_top_n": 2}})["config"]

        # 3. _run_step3_ai_analysis Phase 3B generates per-stock deep reports
        cands = [
            {
                "code": "600036", "name": "招商银行", "is_etf": False, "price": 35.0,
                "pct_1d": 1.2, "pct_5d": 3.1, "amount_yi": 25.0, "vol_ratio_5d": 1.3,
                "above_ma20": True, "buy_strategy_count": 3, "sell_conflict_count": 0,
                "avg_bt_win_rate_pct": 62.0, "avg_bt_return_pct": 14.5, "avg_bt_max_dd_pct": 6.2,
                "cv_score": 82.0, "cv_grade": "A 强共振",
                "cv_dimensions": {"resonance": 27.0, "backtest": 20.0, "trend": 18.0, "fundamental": 17.0},
                "buy_strategies": [{"id": "ma_cross", "name": "均线金叉", "type": "quant", "reason": "金叉"}],
                "fundamental": {"inflection_label": "稳健", "pe_ttm": 5.8, "pb": 0.9, "roe": 15.2, "green_highlights": [], "yellow_flags": [], "red_flags": []},
            },
            {
                "code": "601318", "name": "中国平安", "is_etf": False, "price": 50.0,
                "pct_1d": 0.8, "pct_5d": 2.0, "amount_yi": 30.0, "vol_ratio_5d": 1.1,
                "above_ma20": True, "buy_strategy_count": 2, "sell_conflict_count": 0,
                "avg_bt_win_rate_pct": 58.0, "avg_bt_return_pct": 9.2, "avg_bt_max_dd_pct": 7.0,
                "cv_score": 76.0, "cv_grade": "A 强共振",
                "cv_dimensions": {"resonance": 22.0, "backtest": 18.0, "trend": 18.0, "fundamental": 18.0},
                "buy_strategies": [{"id": "ma_cross", "name": "均线金叉", "type": "quant", "reason": "金叉"}],
                "fundamental": {"inflection_label": "稳健", "pe_ttm": 7.5, "pb": 1.0, "roe": 13.0, "green_highlights": [], "yellow_flags": [], "red_flags": []},
            },
        ]
        bars_cache = {
            "600036": {"bars": [{"close": 34.0 + i * 0.05, "high": 34.5 + i * 0.05, "low": 33.8 + i * 0.05} for i in range(25)]},
            "601318": {"bars": [{"close": 48.0 + i * 0.08, "high": 48.5 + i * 0.08, "low": 47.8 + i * 0.08} for i in range(25)]},
        }
        calls: list[str] = []

        def fake_call_llm(db, scene, prompt, **kwargs):
            calls.append(scene)
            if scene == "smart_pick":
                return {
                    "ok": True, "model": "mock-deep",
                    "content": "# 市场研判\n中性偏强。\n```json\n{\"market_stance\":\"偏多\",\"main_themes\":[\"金融权重\"],\"items\":[{\"code\":\"600036\",\"verdict\":\"推荐\",\"ai_score\":88,\"logic\":\"稳健\"},{\"code\":\"601318\",\"verdict\":\"观察\",\"ai_score\":74,\"logic\":\"观察\"}]}\n```",
                }
            return {"ok": True, "model": "mock-deep", "content": "## 个股深度研判\n- **核心逻辑**：稳健共振。"}

        fake_llm_cfg = {"models": [{"model": "mock-deep"}]}
        with patch.object(self.db, "get_llm_config", return_value=fake_llm_cfg), \
             patch("backend.smart_pick._collect_full_market_intel_for_step3", return_value=("## mock dossier", [])), \
             patch("backend.smart_pick.llm.call_llm", side_effect=fake_call_llm):
            s3 = smart_pick._run_step3_ai_analysis(self.db, cands, s_cfg, bars_cache=bars_cache)

        self.assertEqual(s3["ai_status"], "ok")
        self.assertEqual(s3["main_themes"], ["金融权重"])
        self.assertEqual(s3["deep_analyzed_count"], 2)
        self.assertIn("600036", s3["deep_reports"])
        self.assertIn("601318", s3["deep_reports"])
        self.assertIn("smart_pick", calls)
        self.assertEqual(calls.count("smart_pick_stock_deep"), 2)

    def test_bond_etf_filter_and_nearest_lot_sizing(self) -> None:
        # 1. Bond/money ETF detection
        from backend.config import is_etf_code
        self.assertTrue(is_etf_code("551520"))
        self.assertTrue(smart_pick._is_bond_or_money_etf("551520", "科创债ETF汇添富", True))
        self.assertTrue(smart_pick._is_bond_or_money_etf("551520", "科创债ETF汇添富", False))
        self.assertTrue(smart_pick._is_bond_or_money_etf("511110", "公司债ETF易方达", True))
        self.assertTrue(smart_pick._is_bond_or_money_etf("159115", "科创债ETF华安", True))
        self.assertTrue(smart_pick._is_bond_or_money_etf("511360", "短融ETF海富通", True))
        self.assertFalse(smart_pick._is_bond_or_money_etf("510300", "沪深300ETF", True))
        self.assertFalse(smart_pick._is_bond_or_money_etf("600036", "招商银行", False))

        # 2. Nearest-lot rounding: target ~19.4% (¥19,440) on ¥101.49 should round up to 200 shares (2 lots), NOT 100 shares!
        passed = [
            {
                "time": "2026-12-31 09:20:00", "code": "510300", "name": "沪深300ETF", "is_etf": True,
                "price": 101.49, "pct_1d": 0.2, "pct_5d": 1.0, "cv_score": 85.0, "cv_grade": "A 强共振",
                "ai_verdict": "推荐", "ai_score": 88.0, "final_score": 86.5, "ai_suggested_weight_pct": 0.0,
                "ai_logic": "核心宽基", "ai_risk": "低", "ref_entry": 101.49, "ref_stop": 95.0,
                "buy_strategy_count": 6, "sell_conflict_count": 0, "quant_ai_resonance": True,
                "fundamental": {"red_flags": []}, "primary_strategy_id": "ma_cross", "buy_strategies": [{"name": "MA"}],
            },
        ]
        picks, _skip = smart_pick._allocate_for_capital(
            passed, total_capital=100000.0, available_cash=100000.0,
            max_single_pct=20.0, max_positions=5, account_label="模拟盘", market_stance="中性震荡",
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["suggested_lots"], 2)
        self.assertEqual(picks[0]["suggested_shares"], 200)

    def test_watch_tick_blocks_trades_when_live_quote_missing(self) -> None:
        cfg = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_auto_trade": True, "sim_trading_hours_only": True, "sim_max_positions": 5},
        })["config"]
        dt_prev = datetime(2026, 12, 30, 10, 0, 0)
        # Held position with cost way above current price so stop-loss would fire if stale check ran
        paper_sim.execute_buy(self.db, "600036", 100, price=50.0, name="招商银行", now=dt_prev)
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE sim_positions SET last_price = 40.0 WHERE code = '600036'")
        paper_sim.enqueue_watch_candidates(self.db, [
            {"code": "511110", "name": "公司债ETF易方达", "is_etf": True, "price": 101.491, "ref_entry": 101.491, "suggested_shares": 100, "target_weight_pct": 15.0},
        ], trigger_source="pre_open", now=datetime(2026, 12, 31, 9, 15, 0))

        dt_open = datetime(2026, 12, 31, 9, 30, 8)
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={}), \
             patch("backend.paper_sim.time.sleep"):
            res = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_open, refresh_quotes=True)
        self.assertEqual(len(res["buys"]), 0)
        self.assertEqual(len(res["sells"]), 0)
        wq = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq["511110"]["status"], "WATCHING")
        self.assertIn("未获取到有效实时报价", wq["511110"]["last_signal_state"])

    def test_etf_exempt_from_position_limit_in_sizing_and_watch(self) -> None:
        # 1. Step 4 sizing: max_positions=2, 3 stocks + 1 equity ETF (510300) -> 2 stocks + 1 ETF allocated!
        base = {
            "time": "2026-12-31 10:00:00", "pct_1d": 1.0, "pct_5d": 2.0,
            "cv_score": 80.0, "cv_grade": "A 强共振", "ai_verdict": "推荐",
            "ai_score": 82.0, "final_score": 81.0, "ai_suggested_weight_pct": 0.0,
            "ai_logic": "测试", "ai_risk": "低", "ref_stop": 0.0,
            "buy_strategy_count": 3, "sell_conflict_count": 0, "quant_ai_resonance": True,
            "fundamental": {"red_flags": []}, "primary_strategy_id": "ma_cross", "buy_strategies": [{"name": "MA"}],
        }
        passed = [
            {**base, "code": "600001", "name": "股票A", "is_etf": False, "price": 10.0, "ref_entry": 10.0},
            {**base, "code": "600002", "name": "股票B", "is_etf": False, "price": 10.0, "ref_entry": 10.0},
            {**base, "code": "600003", "name": "股票C", "is_etf": False, "price": 10.0, "ref_entry": 10.0},
            {**base, "code": "510300", "name": "沪深300ETF", "is_etf": True, "price": 4.0, "ref_entry": 4.0},
        ]
        picks, skipped = smart_pick._allocate_for_capital(
            passed, total_capital=100000.0, available_cash=100000.0,
            max_single_pct=20.0, max_positions=2, account_label="模拟盘",
            market_stance="偏多", etf_exempt_position_limit=True,
        )
        picked_codes = {p["code"] for p in picks}
        self.assertEqual(picked_codes, {"600001", "600002", "510300"})
        self.assertIn("600003", {s["code"] for s in skipped})

        # 2. Live watch tick: holding 2 stocks (sim_max_positions=2), watching 1 stock + 1 ETF (510300)
        cfg = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_auto_trade": True, "sim_trading_hours_only": True, "sim_max_positions": 2, "etf_exempt_position_limit": True},
        })["config"]
        dt_prev = datetime(2026, 12, 30, 10, 0, 0)
        paper_sim.execute_buy(self.db, "600001", 1000, price=10.0, name="股票A", is_etf=False, now=dt_prev)
        paper_sim.execute_buy(self.db, "600002", 1000, price=10.0, name="股票B", is_etf=False, now=dt_prev)
        paper_sim.enqueue_watch_candidates(self.db, [
            {"code": "600003", "name": "股票C", "is_etf": False, "price": 10.0, "ref_entry": 10.0, "suggested_shares": 1000, "target_weight_pct": 10.0},
            {"code": "510300", "name": "沪深300ETF", "is_etf": True, "price": 4.0, "ref_entry": 4.0, "suggested_shares": 2500, "target_weight_pct": 10.0},
        ], trigger_source="morning", now=datetime(2026, 12, 31, 9, 45, 0))

        dt_open = datetime(2026, 12, 31, 10, 5, 0)
        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={
            "600001": {"price": 10.0, "pct": 0.0, "name": "股票A"},
            "600002": {"price": 10.0, "pct": 0.0, "name": "股票B"},
            "600003": {"price": 10.0, "pct": 0.5, "name": "股票C"},
            "510300": {"price": 4.0, "pct": 0.5, "name": "沪深300ETF"},
        }), patch("backend.paper_sim._evaluate_realtime_buy_signal", return_value=(True, "模拟买入信号")):
            tick = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_open, refresh_quotes=True)
        self.assertEqual([b["code"] for b in tick["buys"]], ["510300"])
        wq = {x["code"]: x for x in paper_sim.list_watch_queue(self.db)}
        self.assertEqual(wq["510300"]["status"], "TRIGGERED_BOUGHT")
        self.assertEqual(wq["600003"]["status"], "WATCHING")
        self.assertIn("最大股票持仓数", wq["600003"]["last_signal_state"])

    def test_audit_logs_daily_snapshots_and_strategy_attribution(self) -> None:
        dt_buy = datetime(2026, 12, 29, 10, 0, 0)
        b_res = paper_sim.execute_buy(
            self.db, "600036", 1000, price=30.0, name="招商银行", is_etf=False,
            trigger_type="AUTO_SIGNAL_BUY", source_strategy="donchian_turtle",
            open_scenario="NORMAL", position_tier="标准主仓", run_id="r_log_1", now=dt_buy,
        )
        self.assertTrue(b_res["ok"])
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE sim_positions SET peak_price = 36.0, last_price = 33.0 WHERE code = '600036'")
        dt_sell = datetime(2026, 12, 31, 14, 0, 0)
        s_res = paper_sim.execute_sell(
            self.db, "600036", shares=1000, price=33.0,
            trigger_type="AUTO_TRAILING_STOP", reason="移动回撤卖出", run_id="r_log_1", now=dt_sell,
        )
        self.assertTrue(s_res["ok"])
        self.assertEqual(s_res["holding_days"], 2)
        self.assertGreater(s_res["peak_pnl_pct"], 15.0)

        # Delivery preserves attribution fields
        dels = paper_sim.list_deliveries(self.db, side="SELL")["items"]
        self.assertEqual(len(dels), 1)
        self.assertEqual(dels[0]["source_strategy"], "donchian_turtle")
        self.assertEqual(dels[0]["open_scenario"], "NORMAL")
        self.assertEqual(dels[0]["position_tier"], "标准主仓")
        self.assertEqual(dels[0]["holding_days"], 2)

        # JSONL log file exists in temp dir (not repo data/logs)
        rep = paper_sim.get_performance_review(self.db)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["overview"]["closed_count"], 1)
        self.assertEqual(rep["overview"]["win_rate_pct"], 100.0)
        self.assertEqual(rep["by_strategy"][0]["strategy"], "donchian_turtle")
        self.assertEqual(rep["by_exit_trigger"][0]["trigger_type"], "AUTO_TRAILING_STOP")
        self.assertGreaterEqual(len(rep["daily_snapshots"]), 2)
        self.assertGreaterEqual(len(rep["log_files"]), 1)
        db_file = self.db._conn.execute("PRAGMA database_list").fetchone()[2]
        log_path = rep["log_files"][0]["path"]
        from pathlib import Path
        self.assertIn(str(Path(db_file).resolve().parent), log_path)
        with open(log_path, "r", encoding="utf-8") as fh:
            lines = [json.loads(ln) for ln in fh if ln.strip()]
        events = {x["event"] for x in lines}
        self.assertIn("AUTO_SIGNAL_BUY", events)
        self.assertIn("AUTO_TRAILING_STOP", events)

        md = paper_sim.export_review_markdown(self.db)
        self.assertIn("donchian_turtle", md)
        self.assertIn("免责声明", md)

    def test_board_filters_and_auto_day_t_positive_and_reverse(self) -> None:
        # 1. Board filters default OFF (all pass); enabling rejects ChiNext (300/301), STAR (688/689), BSE (8/4/92) while keeping mainboard & normal ETF
        cfg = smart_pick.get_smart_pick_config(self.db)
        self.assertFalse(cfg["special_filters"]["exclude_chinext"])
        self.assertFalse(cfg["special_filters"]["exclude_star"])
        self.assertFalse(cfg["special_filters"]["exclude_bse"])
        self.assertTrue(cfg["day_t_rules"]["enabled"])

        mk = lambda code, name, is_etf=False: {
            "code": code, "name": name, "is_etf": is_etf, "price": 20.0, "pct_1d": 1.0, "pct_5d": 2.0,
            "amount_yi": 5.0, "above_ma20": True, "buy_strategy_count": 3, "sell_conflict_count": 0,
            "cv_score": 78.0, "cv_grade": "A 强共振", "buy_strategies": [{"id": "ma_cross", "name": "MA"}],
            "primary_strategy_id": "ma_cross", "fundamental": {},
        }
        cands = [mk("600036", "招商银行"), mk("510300", "沪深300ETF", True), mk("300750", "宁德时代"), mk("688981", "中芯国际"), mk("832982", "锦波生物")]
        s4_default = smart_pick._run_step4_filter_and_size(self.db, cands, {"ai_enabled": False, "ai_status": "skipped", "market_stance": "中性震荡", "items_map": {}}, cfg)
        self.assertEqual({x["code"] for x in s4_default["passed_candidates"]}, {"600036", "510300", "300750", "688981", "832982"})

        cfg_excl = smart_pick.save_smart_pick_config(self.db, {"special_filters": {"exclude_chinext": True, "exclude_star": True, "exclude_bse": True}})["config"]
        s4_excl = smart_pick._run_step4_filter_and_size(self.db, cands, {"ai_enabled": False, "ai_status": "skipped", "market_stance": "中性震荡", "items_map": {}}, cfg_excl)
        self.assertEqual({x["code"] for x in s4_excl["passed_candidates"]}, {"600036", "510300"})
        self.assertEqual({x["code"] for x in s4_excl["rejected_candidates"]}, {"300750", "688981", "832982"})

        # 2. Auto Day-T T+1 guard: same-day bought position cannot do Day-T
        dt_day = datetime(2026, 12, 31, 10, 0, 0)
        paper_sim.execute_buy(self.db, "600001", 500, price=20.0, name="当日锁定股", now=dt_day)
        with patch("backend.paper_sim.market.fetch_intraday", return_value={"points": [{"avg_price": 20.0}]}):
            r_lock = paper_sim.run_day_t_tick(self.db, cfg["day_t_rules"], live_map={"600001": {"price": 19.4, "pct": -3.0}}, now=dt_day)
        self.assertEqual(r_lock["opened"], 0)

        # 3. Positive T (先买后卖): previous-day 500 shares dips -2.5% -> buys 200 shares -> rebounds +2.0% -> sells 200 shares
        dt_prev = datetime(2026, 12, 30, 10, 0, 0)
        paper_sim.execute_buy(self.db, "600010", 500, price=20.0, name="正T测试股", source_strategy="ma_cross", now=dt_prev)
        with patch("backend.paper_sim.market.fetch_intraday", return_value={"points": [{"avg_price": 20.0}]}):
            r_pos_open = paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600010": {"price": 19.5, "pct": -2.5, "low_pct": -2.9}},
                now=datetime(2026, 12, 31, 10, 10, 0),
            )
            self.assertEqual(r_pos_open["opened"], 1)
            self.assertEqual(r_pos_open["buys"][0]["shares"], 200)
            self.assertEqual(r_pos_open["buys"][0]["trigger_type"], "AUTO_DAY_T_BUY")

            r_pos_close = paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600010": {"price": 19.9, "pct": -0.5}},
                now=datetime(2026, 12, 31, 10, 40, 0),
            )
            self.assertEqual(r_pos_close["closed"], 1)
            self.assertEqual(r_pos_close["sells"][0]["shares"], 200)
            self.assertEqual(r_pos_close["sells"][0]["trigger_type"], "AUTO_DAY_T_SELL")

        # 4. Reverse T (先卖后买): previous-day 500 shares surges +3.0% -> sells 200 -> pulls back -2.0% -> buys back 200
        paper_sim.execute_buy(self.db, "600020", 500, price=20.0, name="反T测试股", source_strategy="macd_cross", now=dt_prev)
        with patch("backend.paper_sim.market.fetch_intraday", return_value={"points": [{"avg_price": 20.0}]}):
            r_rev_open = paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600020": {"price": 20.6, "pct": 3.0, "high_pct": 3.5}},
                now=datetime(2026, 12, 31, 10, 15, 0),
            )
            self.assertEqual(r_rev_open["opened"], 1)
            self.assertEqual(r_rev_open["sells"][0]["shares"], 200)

            r_rev_close = paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600020": {"price": 20.15, "pct": 0.75}},
                now=datetime(2026, 12, 31, 11, 0, 0),
            )
            self.assertEqual(r_rev_close["closed"], 1)
            self.assertEqual(r_rev_close["buys"][0]["shares"], 200)

        # 5. EOD deadline: open REVERSE_T with reverse_eod_buyback=False marks ABANDONED at 14:46
        paper_sim.execute_buy(self.db, "600030", 500, price=20.0, name="尾盘弃接股", now=dt_prev)
        with patch("backend.paper_sim.market.fetch_intraday", return_value={"points": [{"avg_price": 20.0}]}):
            paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600030": {"price": 20.6, "pct": 3.0, "high_pct": 3.5}},
                now=datetime(2026, 12, 31, 13, 20, 0),
            )
            r_eod = paper_sim.run_day_t_tick(
                self.db, cfg["day_t_rules"],
                live_map={"600030": {"price": 20.8, "pct": 4.0}},
                now=datetime(2026, 12, 31, 14, 46, 0),
            )
            self.assertEqual(r_eod["closed"], 1)
            self.assertEqual(len(r_eod["buys"]), 0)

        # Verify Day-T analytics summary
        rep = paper_sim.get_performance_review(self.db)
        dt_sum = rep["day_t"]
        self.assertEqual(dt_sum["total_rounds"], 3)
        self.assertEqual(dt_sum["completed_rounds"], 2)
        self.assertEqual(dt_sum["abandoned_rounds"], 1)
        self.assertEqual(dt_sum["win_rounds"], 2)
        self.assertEqual(dt_sum["win_rate_pct"], 100.0)
        self.assertGreater(dt_sum["total_net_pnl"], 0.0)
        md = paper_sim.export_review_markdown(self.db)
        self.assertIn("日内自动做 T 统计", md)

    def test_allocation_stock_isolation_etf_quality_cap_and_backfill(self) -> None:
        base = {
            "time": "2026-12-31 11:20:00", "pct_1d": 1.0, "pct_5d": 2.0,
            "cv_score": 70.0, "cv_grade": "B 良好", "ai_verdict": "观察",
            "ai_score": 70.0, "final_score": 70.0, "ai_suggested_weight_pct": 0.0,
            "ai_logic": "测试", "ai_risk": "中", "ref_stop": 0.0,
            "buy_strategy_count": 2, "sell_conflict_count": 0, "quant_ai_resonance": False,
            "fundamental": {"red_flags": []}, "primary_strategy_id": "ma_cross", "buy_strategies": [{"name": "MA"}],
        }
        # 模拟盘 ¥10,000, max_single_pct=20% (单票上限 ¥2,000, 弹性 ¥2,100), max_positions=2
        passed = [
            {**base, "code": "300454", "name": "深信服", "is_etf": False, "price": 196.49, "ref_entry": 196.49, "final_score": 74.5},
            {**base, "code": "603259", "name": "药明康德", "is_etf": False, "price": 161.35, "ref_entry": 161.35, "final_score": 73.6},
            {**base, "code": "000066", "name": "中国长城", "is_etf": False, "price": 13.66, "ref_entry": 13.66, "final_score": 74.2},
            {**base, "code": "300369", "name": "绿盟科技", "is_etf": False, "price": 10.50, "ref_entry": 10.50, "final_score": 68.0},
            {**base, "code": "300077", "name": "国民技术", "is_etf": False, "price": 20.05, "ref_entry": 20.05, "final_score": 67.5},
            # 11 只低分 ETF (<55 分) + 4 只合格 ETF (>=55 分，验证上限 3 只)
            {**base, "code": "513120", "name": "港股创新药ETF", "is_etf": True, "price": 1.25, "ref_entry": 1.25, "final_score": 47.8},
            {**base, "code": "510300", "name": "沪深300ETF", "is_etf": True, "price": 4.04, "ref_entry": 4.04, "final_score": 45.8},
            {**base, "code": "563360", "name": "A500ETF1", "is_etf": True, "price": 1.07, "ref_entry": 1.07, "final_score": 65.0},
            {**base, "code": "159361", "name": "A500ETF2", "is_etf": True, "price": 1.04, "ref_entry": 1.04, "final_score": 64.0},
            {**base, "code": "159352", "name": "A500ETF3", "is_etf": True, "price": 1.06, "ref_entry": 1.06, "final_score": 63.0},
            {**base, "code": "159338", "name": "A500ETF4", "is_etf": True, "price": 1.02, "ref_entry": 1.02, "final_score": 62.0},
        ]
        picks, skipped = smart_pick._allocate_for_capital(
            passed, total_capital=10000.0, available_cash=10000.0,
            max_single_pct=20.0, max_positions=2, account_label="模拟盘",
            market_stance="中性震荡", etf_exempt_position_limit=True,
            etf_min_score=55.0, etf_max_positions=3,
        )
        picked_codes = [p["code"] for p in picks]
        # 高价股深信服/药明康德买不起不占槽位，顺延选出中国长城 + 绿盟科技
        self.assertIn("000066", picked_codes)
        self.assertIn("300369", picked_codes)
        self.assertNotIn("300454", picked_codes)
        self.assertNotIn("603259", picked_codes)
        # 低分 ETF 全部被挡；合格 ETF 最多 3 只
        self.assertNotIn("513120", picked_codes)
        self.assertNotIn("510300", picked_codes)
        self.assertEqual(len([p for p in picks if p["is_etf"]]), 3)
        self.assertNotIn("159338", picked_codes)
        # 股票不被 ETF 稀释：中国长城 100 股占 ~13.7%
        cc = next(p for p in picks if p["code"] == "000066")
        self.assertGreaterEqual(cc["weight_pct"], 10.0)
        skip_map = {s["code"]: s["reason"] for s in skipped}
        self.assertIn("不占槽位已顺延", skip_map["300454"])
        self.assertIn("精选门槛", skip_map["513120"])
        self.assertIn("精选 ETF 上限", skip_map["159338"])

    def test_step4_uses_live_sim_equity_not_stale_max_capital(self) -> None:
        cfg = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_capital": 100000.0, "sim_max_single_pct": 20.0, "sim_max_positions": 3},
            "special_filters": {"min_amount_yi_enabled": False, "exclude_bond_money_etf": True},
        })["config"]
        # Simulate account reset to ¥10,000 while stale cfg snapshot still says ¥100,000
        paper_sim.reset_account(self.db, initial_cash=10000.0)
        cands = [{
            "code": "000066", "name": "中国长城", "is_etf": False, "price": 13.66,
            "pct_1d": 1.0, "pct_5d": 2.0, "amount_yi": 10.0, "cv_score": 74.2, "cv_grade": "A 强共振",
            "buy_strategy_count": 3, "sell_conflict_count": 0, "quant_ai_resonance": True,
            "fundamental": {"red_flags": [], "pe_ttm": 30.0}, "primary_strategy_id": "ma_cross",
            "buy_strategies": [{"name": "MA"}], "ma20": 13.0, "close": 13.66,
        }]
        step3 = {"ai_enabled": False, "ai_status": "skipped", "market_stance": "中性震荡", "items_map": {}}
        s4 = smart_pick._run_step4_filter_and_size(self.db, cands, step3, cfg)
        self.assertEqual(s4["sim_total_equity"], 10000.0)
        self.assertEqual(s4["sim_available_cash"], 10000.0)
        self.assertEqual(len(s4["sim_picks"]), 1)
        self.assertEqual(s4["sim_picks"][0]["code"], "000066")

    def test_concurrent_watch_tick_prevents_duplicate_buy(self) -> None:
        import threading
        paper_sim.reset_account(self.db, initial_cash=20000.0)
        cfg = smart_pick.save_smart_pick_config(self.db, {
            "capital": {"sim_auto_trade": True, "sim_trading_hours_only": True, "sim_max_positions": 5, "sim_max_single_pct": 20.0},
        })["config"]
        paper_sim.enqueue_watch_candidates(self.db, [
            {"code": "513120", "name": "港股创新药ETF", "is_etf": True, "price": 1.25, "ref_entry": 1.25, "suggested_shares": 400, "target_weight_pct": 5.0},
        ], trigger_source="morning", now=datetime(2026, 12, 31, 9, 45, 0))
        dt_open = datetime(2026, 12, 31, 10, 5, 0)
        results = []

        def _worker() -> None:
            res = paper_sim.run_realtime_watch_tick(self.db, cfg, now=dt_open, refresh_quotes=True)
            results.append(res)

        with patch("backend.paper_sim.market.fetch_batch_quotes", return_value={
            "513120": {"price": 1.25, "pct": 0.2, "name": "港股创新药ETF"},
        }), patch("backend.paper_sim._evaluate_realtime_buy_signal", return_value=(True, "模拟信号")):
            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            t1.start()
            t2.start()
            t1.join()
            t2.join()

        total_buys = sum(len(r["buys"]) for r in results)
        self.assertEqual(total_buys, 1)
        pos = paper_sim.get_dashboard(self.db, refresh_quotes=False)["positions"]
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["code"], "513120")

    def test_dynamic_exit_lines_breakeven_and_manual_override(self) -> None:
        paper_sim.reset_account(self.db, initial_cash=100000.0)
        # 1. Verify risk profile differentiation (with synthetic ATR bars)
        def _fake_bars(pct_swing: float) -> dict[str, object]:
            bars = []
            px = 10.0
            for i in range(25):
                hi = round(px * (1 + pct_swing / 200.0), 3)
                lo = round(px * (1 - pct_swing / 200.0), 3)
                bars.append({"date": f"2026-12-{i + 1:02d}", "open": px, "high": hi, "low": lo, "close": px})
            return {"bars": bars}

        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(1.2)):
            etf_broad = paper_sim.compute_dynamic_exit_lines(self.db, "510300", "沪深300ETF华泰柏瑞", True)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(2.8)):
            etf_theme = paper_sim.compute_dynamic_exit_lines(self.db, "588170", "科创半导体ETF华夏", True)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(3.2)):
            main_stk = paper_sim.compute_dynamic_exit_lines(self.db, "600519", "贵州茅台", False, entry_price=100.0, ref_stop=93.5)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(4.5)):
            cyb_stk = paper_sim.compute_dynamic_exit_lines(self.db, "300454", "深信服", False)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(5.5)):
            bse_stk = paper_sim.compute_dynamic_exit_lines(self.db, "830001", "北交测试", False)

        self.assertIn("宽基ETF", etf_broad["risk_profile"])
        self.assertIn("主题ETF", etf_theme["risk_profile"])
        self.assertIn("AI止损", main_stk["risk_profile"])
        self.assertEqual(main_stk["stop_loss_pct"], 6.5)
        self.assertIn("20cm成长", cyb_stk["risk_profile"])
        self.assertIn("30cm北交所", bse_stk["risk_profile"])
        self.assertLess(etf_broad["stop_loss_pct"], etf_theme["stop_loss_pct"])
        self.assertLess(etf_theme["take_profit_pct"], cyb_stk["take_profit_pct"])
        self.assertLess(cyb_stk["stop_loss_pct"], bse_stk["stop_loss_pct"])

        # 2. Breakeven protection activates once peak_pnl_pct >= 50% of target TP
        dt_prev = datetime(2026, 12, 30, 10, 0, 0)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(1.2)):
            paper_sim.execute_buy(self.db, "510300", 1000, price=4.0, name="沪深300ETF", is_etf=True, now=dt_prev)
        # Update peak to 4.28 (+7%, >= 50% of 8~10% TP) and current to 4.01 (+0.25% <= +0.5%)
        with self.db.transaction(immediate=True):
            self.db._conn.execute("UPDATE sim_positions SET peak_price=4.28, last_price=4.01 WHERE code='510300'")
        dash = paper_sim.get_dashboard(self.db, refresh_quotes=False, exit_rules={"dynamic_exit_enabled": True, "breakeven_protect_enabled": True, "stop_loss_enabled": True, "take_profit_enabled": True, "trailing_stop_enabled": False})
        p0 = dash["positions"][0]
        self.assertTrue(p0["breakeven_active"])
        self.assertEqual(p0["stop_loss_line_pct"], 0.5)

        ex_res = paper_sim.check_positions_for_auto_sell(
            self.db, {"dynamic_exit_enabled": True, "breakeven_protect_enabled": True, "stop_loss_enabled": True, "take_profit_enabled": True, "trailing_stop_enabled": False, "strategy_sell_enabled": False},
            refresh_quotes=False, require_market_open=True, now=datetime(2026, 12, 31, 10, 30, 0),
        )
        self.assertEqual(ex_res["sold_count"], 1)
        self.assertEqual(ex_res["sold"][0]["trigger_type"], "AUTO_BREAKEVEN_STOP")

        # 3. Manual override & reset to dynamic
        paper_sim.execute_buy(self.db, "000066", 1000, price=13.0, name="中国长城", is_etf=False, now=dt_prev)
        upd = paper_sim.update_position_risk(self.db, "000066", stop_loss_pct=4.5, take_profit_pct=18.0, trailing_stop_pct=3.5)
        self.assertTrue(upd["ok"])
        self.assertEqual(upd["risk_mode"], "manual")
        self.assertEqual(upd["stop_loss_pct"], 4.5)
        with patch("backend.paper_sim.market.fetch_klines", return_value=_fake_bars(3.0)):
            rst = paper_sim.update_position_risk(self.db, "000066", reset_dynamic=True)
        self.assertTrue(rst["ok"])
        self.assertEqual(rst["risk_mode"], "dynamic")
        self.assertIn("10cm主板", rst["risk_profile"])

        # 4. HTTP endpoint roundtrip for POST /api/paper-sim/position/risk
        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/paper-sim/position/risk",
                data=json.dumps({"code": "000066", "stop_loss_pct": 5.5, "take_profit_pct": 16.0, "trailing_stop_pct": 4.0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertEqual(body["risk_mode"], "manual")
            self.assertEqual(body["stop_loss_pct"], 5.5)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_real_trade_module_endpoints_and_trading_tab(self) -> None:
        from backend import real_trade

        # 1. Verify standalone trading tab in web/index.html
        html = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="trading"', html)
        self.assertIn('id="tab-trading"', html)

        # 2. Suggested valid days across New Year holiday (2026-12-31 15:10 -> covers 5 trading days >= 9 cal days)
        vd_hol = real_trade._calc_suggested_valid_days(datetime(2026, 12, 31, 15, 10, 0))
        self.assertGreaterEqual(vd_hol, 8)
        self.assertLessEqual(vd_hol, 15)

        # 3. Real account lifecycle via HTTP endpoints (all 7 routes)
        srv = create_server(host="127.0.0.1", port=0, db=self.db)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def _get(path: str):
                with urllib.request.urlopen(base + path, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            def _post(path: str, data: dict):
                req = urllib.request.Request(
                    base + path,
                    data=json.dumps(data).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            st, acc_res = _post("/api/real-trade/account", {
                "mode": "set", "deposited_capital": 50000.0, "cash": 50000.0, "sync_smart_pick_capital": True,
            })
            self.assertEqual(st, 200)
            self.assertTrue(acc_res["ok"])
            self.assertTrue(acc_res["synced_smart_pick_capital"])
            self.assertEqual(smart_pick.get_smart_pick_config(self.db)["capital"]["real_capital"], 50000.0)

            st, buy_res = _post("/api/real-trade/buy", {
                "code": "000725", "name": "京东方Ａ", "shares": 1000, "price": 4.24, "note": "实盘测试买入",
            })
            self.assertEqual(st, 200)
            self.assertTrue(buy_res["ok"])
            hid = buy_res["holding"]["id"]

            st, stop_res = _post("/api/real-trade/holding/stop", {"holding_id": hid, "stop_loss": 4.0})
            self.assertEqual(st, 200)
            self.assertEqual(stop_res["stop_loss"], 4.0)

            st, dash = _get("/api/real-trade/dashboard?refresh=0")
            self.assertEqual(st, 200)
            self.assertTrue(dash["ok"])
            self.assertEqual(dash["account"]["holding_count"], 1)
            h0 = dash["holdings"][0]
            self.assertEqual(h0["code"], "000725")
            self.assertEqual(h0["cond_order"]["stop_loss_price"], 4.0)
            self.assertGreater(h0["cond_order"]["take_profit_price"], 4.24)
            self.assertGreater(h0["cond_order"]["pullback_base_price"], 4.24)

            st, tr_res = _post("/api/real-trade/trade", {
                "holding_id": hid, "action": "TRIM", "shares": 500, "price": 4.50, "reason": "减半锁利",
            })
            self.assertEqual(st, 200)
            self.assertTrue(tr_res["ok"])
            self.assertGreater(tr_res["net_pnl"], 0.0)

            st, logs_res = _get("/api/real-trade/logs?limit=20")
            self.assertEqual(st, 200)
            self.assertEqual(logs_res["total"], 2)
            self.assertEqual(len(logs_res["items"]), 2)

            req_del = urllib.request.Request(f"{base}/api/real-trade/holding/{hid}", method="DELETE")
            with urllib.request.urlopen(req_del, timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])

            st, dash2 = _get("/api/real-trade/dashboard?refresh=0")
            self.assertEqual(dash2["account"]["holding_count"], 0)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
