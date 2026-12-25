# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot v2.1.0 离线回归测试：覆盖全部 6 大 TSP 借鉴模块 + 重载计划守卫 + H01 估值未知。"""

from datetime import datetime, timedelta
import json
from pathlib import Path
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import backtest as bt
from backend import llm
from backend import market
from backend import monitor as mon_mod
from backend import recommender as rec
from backend import rules_engine as re_mod
from backend import server as srv
from backend import strategy
from backend.db import SCHEMA_VERSION, Database


NOW_TRADING = datetime(2026, 12, 23, 13, 34, 0)  # 周三午盘交易时段
NOW_LUNCH = datetime(2026, 12, 23, 11, 45, 0)    # 午休
NOW_AFTER = datetime(2026, 12, 23, 15, 10, 0)    # 收盘后


def _make_bars(n: int = 160, start_price: float = 10.0, code: str = "510300") -> list[dict]:
    base_d = datetime(2026, 1, 5)
    out = []
    px = start_price
    for i in range(n):
        d_str = (base_d + timedelta(days=i)).strftime("%Y-%m-%d")
        # 构造温和震荡上行 + 间歇回撤，触发短/中线信号
        step = 0.008 if (i % 12) < 8 else -0.012
        opn = round(px, 3)
        cls = round(px * (1.0 + step), 3)
        hi = round(max(opn, cls) * 1.006, 3)
        lo = round(min(opn, cls) * 0.994, 3)
        out.append(
            {
                "time": d_str,
                "open": opn,
                "high": hi,
                "low": lo,
                "close": cls,
                "volume": 100000.0 + (i % 5) * 10000.0,
                "amount": cls * 100000.0,
                "pct": round(step * 100.0, 2),
            }
        )
        px = cls
    return out


class TestV210TspModules(unittest.TestCase):
    def setUp(self) -> None:
        self._sock_p = patch("socket.socket.connect", side_effect=AssertionError("network blocked in offline tests"))
        self._sock_p.start()
        self.addCleanup(self._sock_p.stop)
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)

    # ---------- 1. QuoteFreshness 状态机 ----------
    def test_quote_freshness_all_states(self) -> None:
        # live: 20 秒前
        qf_live = market.evaluate_quote_freshness(
            {"price": 10.0, "price_date": "2026-12-23", "market_time": "2026-12-23 13:33:40", "source": "eastmoney"},
            now_dt=NOW_TRADING,
            poll_interval_sec=60,
        )
        self.assertEqual(qf_live["state"], "live")
        self.assertTrue(qf_live["tradable_for_signal"])
        self.assertEqual(qf_live["adjust"], "qfq")

        # delayed: 120 秒前（poll=60s，上限 15min）
        qf_del = market.evaluate_quote_freshness(
            {"price": 10.0, "price_date": "2026-12-23", "market_time": "2026-12-23 13:32:00", "source": "eastmoney"},
            now_dt=NOW_TRADING,
            poll_interval_sec=60,
        )
        self.assertEqual(qf_del["state"], "delayed")
        self.assertFalse(qf_del["tradable_for_signal"])
        self.assertTrue(qf_del["research_usable"])

        # lunch break: 11:45，报价 11:29 -> closed（不误报故障）
        qf_lunch = market.evaluate_quote_freshness(
            {"price": 10.0, "price_date": "2026-12-23", "market_time": "2026-12-23 11:29:00", "source": "tencent"},
            now_dt=NOW_LUNCH,
        )
        self.assertEqual(qf_lunch["state"], "closed")
        self.assertTrue(qf_lunch["tradable_for_signal"])

        # after-hours: 15:10，报价 14:59 -> closed（不误报故障）
        qf_after = market.evaluate_quote_freshness(
            {"price": 10.0, "price_date": "2026-12-23", "market_time": "2026-12-23 14:59:30", "source": "eastmoney"},
            now_dt=NOW_AFTER,
        )
        self.assertEqual(qf_after["state"], "closed")
        self.assertTrue(qf_after["tradable_for_signal"])

        # historical: 昨日收盘日线
        qf_hist = market.evaluate_quote_freshness(
            {"price": 10.0, "last_bar_date": "2026-12-22", "source": "ths"},
            now_dt=NOW_TRADING,
        )
        self.assertEqual(qf_hist["state"], "historical")
        self.assertEqual(qf_hist["adjust"], "none")
        self.assertFalse(qf_hist["tradable_for_signal"])
        self.assertTrue(qf_hist["research_usable"])

        # missing: 缺少有效价格
        qf_miss = market.evaluate_quote_freshness({"price": 0, "price_date": "2026-12-23"}, now_dt=NOW_TRADING)
        self.assertEqual(qf_miss["state"], "missing")
        self.assertFalse(qf_miss["research_usable"])

        # unknown: 有当日价格但无时间戳
        qf_unk = market.evaluate_quote_freshness({"price": 10.0, "price_date": "2026-12-23"}, now_dt=NOW_TRADING)
        self.assertEqual(qf_unk["state"], "unknown")
        self.assertFalse(qf_unk["tradable_for_signal"])
        self.assertTrue(qf_unk["research_usable"])

        # H22 日期错配: 日线 12-22 + 实时戳 12-23 -> stale
        qf_mismatch = market.evaluate_quote_freshness(
            {"price": 10.0, "last_bar_date": "2026-12-22", "market_time": "2026-12-23 13:33:40", "source": "tencent"},
            now_dt=NOW_TRADING,
        )
        self.assertEqual(qf_mismatch["state"], "stale")
        self.assertFalse(qf_mismatch["tradable_for_signal"])
        self.assertIn("不一致", qf_mismatch["reason"])

        # 未来时钟异常 -> stale
        qf_fut = market.evaluate_quote_freshness(
            {"price": 10.0, "price_date": "2026-12-23", "market_time": "2026-12-23 14:30:00", "source": "eastmoney"},
            now_dt=NOW_TRADING,
        )
        self.assertEqual(qf_fut["state"], "stale")

    # ---------- 2. 持久化事件流 + 触发/恢复/再触发 ----------
    def test_alert_events_and_retrigger_persistence(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 23)
        self.db.adjust_real_account("set", deposited_capital=20000, cash=10000)
        self.db.create_or_add_holding(
            code="600036", name="招商银行", is_etf=False, price=10.0, qty=200, stop_loss=9.7, account_type="real"
        )
        self.db.save_datasource_config({"notify_webhook_url": "https://example.invalid/hook"})

        def _make_ana(price: float) -> dict:
            return {
                "code": "600036",
                "name": "招商银行",
                "is_etf": False,
                "source": "eastmoney",
                "last_bar_date": "2026-12-23",
                "market_time": "2026-12-23 13:33:40",
                "decision": {
                    "last_price": price,
                    "last_pct": round((price - 10.0) / 10.0 * 100.0, 2),
                    "bias20": 0.0,
                    "action": "SELL" if price < 9.7 else "WAIT",
                    "badge": "卖",
                    "headline": "test",
                    "pct_5d": 0.0,
                    "vol_ratio": 1.0,
                },
                "indicators": {},
            }

        ctx = SimpleNamespace(db=self.db, analyze_symbol=Mock())
        m = mon_mod.HoldingMonitor(ctx)

        with patch("backend.market.now_cn", return_value=NOW_TRADING), patch(
            "backend.monitor.send_webhook_notification", return_value={"ok": True, "message": "ok"}
        ) as mock_push:
            # 1. 首次触发止损
            ctx.analyze_symbol.return_value = _make_ana(9.60)
            m.run_checkup(push_webhook=True, only_new_alerts=True)
            # 2. 持续触发不重复推送
            m.run_checkup(push_webhook=True, only_new_alerts=True)
            self.assertEqual(mock_push.call_count, 1)
            # 3. 恢复到 10.00（正常）
            ctx.analyze_symbol.return_value = _make_ana(10.00)
            m.run_checkup(push_webhook=True, only_new_alerts=True)
            # 4. 再次跌破 -> RE_TRIGGER 且允许重新提醒
            ctx.analyze_symbol.return_value = _make_ana(9.30)
            m.run_checkup(push_webhook=True, only_new_alerts=True)
            self.assertEqual(mock_push.call_count, 2)

        evs = self.db.list_alert_events(limit=20)
        types = [e["event_type"] for e in evs]
        self.assertIn("SELL_SIGNAL", types)
        self.assertIn("RE_TRIGGER", types)
        # 倒序返回（最新为 RE_TRIGGER）
        self.assertEqual(evs[0]["event_type"], "RE_TRIGGER")
        self.assertTrue(evs[0]["delivered"])

        # 按类型过滤
        re_only = self.db.list_alert_events(event_type="RE_TRIGGER")
        self.assertEqual(len(re_only), 1)
        # 数据异常记录且 webhook 失败时不标记 delivered
        with patch("backend.market.now_cn", return_value=NOW_TRADING), patch(
            "backend.monitor.send_webhook_notification", return_value={"ok": False, "error": "down"}
        ):
            ctx.analyze_symbol.side_effect = TimeoutError("quote timeout")
            m.run_checkup(push_webhook=True, only_new_alerts=True)
        errs = self.db.list_alert_events(event_type="DATA_ERROR", source_kind="real")
        self.assertEqual(len(errs), 1)
        self.assertFalse(errs[0]["delivered"])

    # ---------- 3. 白名单规则草稿引擎 & AI JSON 合同 ----------
    def test_custom_rule_draft_validator_and_evaluator(self) -> None:
        # 合法自然语言解析
        draft_res = re_mod.parse_nl_to_rule_draft("只看ETF，收盘站上20日均线，成交量放大，排除行情过期标的")
        self.assertTrue(draft_res["ok"])
        d = draft_res["draft"]
        self.assertEqual(d["scope"], "etf")
        self.assertGreaterEqual(len(d["conditions"]), 3)

        # 保存 & 求值（零 eval）
        saved = self.db.save_custom_rule(
            name=d["name"], description=d["description"], raw_prompt=d["raw_prompt"],
            conditions=d["conditions"], scope=d["scope"], enabled=True,
        )
        ok_item = {
            "is_etf": True, "last_price": 1.05, "is_stale": False,
            "indicators": {"ma20": 1.00, "vol_ratio": 1.35},
            "quote_freshness": {"state": "live"},
        }
        bad_item = {
            "is_etf": True, "last_price": 0.95, "is_stale": True,
            "indicators": {"ma20": 1.00, "vol_ratio": 0.70},
            "quote_freshness": {"state": "stale"},
        }
        ev_ok = re_mod.evaluate_custom_rule(saved, ok_item)
        ev_bad = re_mod.evaluate_custom_rule(saved, bad_item)
        self.assertTrue(ev_ok["matched"])
        self.assertFalse(ev_bad["matched"])
        self.assertGreaterEqual(len(ev_bad["failed_conditions"]), 2)

        # 拒绝注入 / 未知字段 / 未知运算符
        inj = re_mod.parse_nl_to_rule_draft("__import__('os').system('echo hi')")
        self.assertFalse(inj["ok"])
        bad_f, _, errs_f = re_mod.validate_rule_draft({"name": "bad", "conditions": [{"field": "secret_key", "op": ">", "value": 1}]})
        self.assertFalse(bad_f)
        self.assertTrue(errs_f)
        bad_o, _, _ = re_mod.validate_rule_draft({"name": "bad", "conditions": [{"field": "close", "op": "exec", "value": 1}]})
        self.assertFalse(bad_o)

    def test_ai_pick_json_contract_and_unverified_guard(self) -> None:
        cands = [
            {"code": "159928", "name": "消费ETF", "is_etf": True, "last_price": 0.73, "stop_loss": 0.71, "target_price": 0.75, "score": 90, "badge": "绿灯", "reasons": ["站稳"], "hard_veto": False},
            {"code": "600036", "name": "招商银行", "is_etf": False, "last_price": 35.0, "stop_loss": 34.0, "target_price": 36.0, "score": 70, "badge": "观察", "reasons": ["震荡"], "hard_veto": False},
        ]
        # 正常 JSON PICK（含 nested excluded）
        txt_pick = json.dumps(
            {
                "decision": "PICK",
                "selected": ["159928"],
                "excluded": [{"code": "600036", "reason": "波动大"}],
                "evidence_ids": ["159928:score90"],
                "as_of": "2026-12-23 13:34",
            },
            ensure_ascii=False,
        )
        self.assertFalse(llm.parse_ai_pick_contract(txt_pick, cands)["selected_items"])
        for it in cands:
            it.update(as_of="2026-12-23 13:34", evidence_id=f"{it['code']}:score{it['score']}")
        with patch("backend.market.now_cn", return_value=NOW_TRADING):
            c1 = llm.parse_ai_pick_contract(txt_pick, cands)
        self.assertEqual(c1["parse_status"], "structured_ok")
        self.assertEqual([x["code"] for x in c1["selected_items"]], ["159928"])
        self.assertEqual([x["code"] for x in c1["excluded_items"]], ["600036"])

        # 重叠入选与排除 -> unverified
        txt_overlap = json.dumps(
            {"decision": "PICK", "selected": ["159928"], "excluded": [{"code": "159928", "reason": "冲突"}]},
            ensure_ascii=False,
        )
        c2 = llm.parse_ai_pick_contract(txt_overlap, cands)
        self.assertEqual(c2["parse_status"], "unverified")
        self.assertEqual(c2["selected_items"], [])

        # ABSTAIN
        c3 = llm.parse_ai_pick_contract('{"decision":"ABSTAIN","selected":[],"excluded":[]}', cands)
        self.assertEqual(c3["parse_status"], "abstain")
        self.assertEqual(c3["decision_enum"], "ABSTAIN")

        # 模糊无法解析文本不写入 ai_pick_history
        ctx = SimpleNamespace(db=self.db)
        fake_scr = {
            "style": "etf_rotation", "style_label": "稳健ETF轮动", "asset_type": "etf",
            "usable_budget": 1000.0, "market_regime": {"label": "震荡"}, "items": cands, "filtered_out_count": 0,
        }
        with patch("backend.llm.screen_recommendations", return_value=fake_scr), patch(
            "backend.llm.call_llm", return_value={"ok": True, "content": "行情比较复杂，大家多学习再看吧。", "model": "mock", "model_alias": "mock"}
        ):
            out = llm.ai_pick_recommendations(ctx)
        self.assertEqual(out["parse_status"], "unverified")
        self.assertFalse(out["history_saved"])
        self.assertEqual(len(self.db.list_ai_pick_history()), 0)

    # ---------- 4. 数据能力矩阵 & 池进出与四维打分 ----------
    def test_data_capability_matrix_and_screener_4dim_pool_diff(self) -> None:
        market.record_data_capability("market_snapshot", status="degraded", source="eastmoney_clist", ok_count=0, fail_count=1, detail="首屏超时")
        mat = market.get_data_capability_matrix(self.db)
        by_p = {x["purpose"]: x for x in mat}
        self.assertEqual(by_p["market_snapshot"]["status"], "degraded")
        self.assertEqual(by_p["tushare"]["status"], "unconfigured")
        self.assertEqual(by_p["tavily"]["status"], "unconfigured")

        # 测试 screener 返回四维打分 + coverage_summary + 持久化 POOL_ENTER / POOL_EXIT
        self.db.adjust_real_account("set", deposited_capital=10000, cash=10000)
        bars = _make_bars(80, start_price=1.0)
        ctx = SimpleNamespace(db=self.db, analyze_symbol=Mock())

        def _fake_ana(code: str, **kwargs):
            return {
                "code": code,
                "name": f"ETF{code}",
                "is_etf": True,
                "source": "eastmoney",
                "last_bar_date": "2026-12-23",
                "market_time": "2026-12-23 13:33:40",
                "bars": bars,
                "indicators": {"ma20": 1.0, "ma60": 0.98, "bias20": 1.2, "vol_ratio": 1.3},
                "decision": {"action": "BUY", "badge": "绿灯", "headline": "稳", "last_price": 1.02, "last_pct": 0.8, "pct_5d": 1.2, "bias20": 1.2, "vol_ratio": 1.3},
            }

        ctx.analyze_symbol.side_effect = _fake_ana
        with patch("backend.market.now_cn", return_value=NOW_TRADING), patch(
            "backend.recommender._detect_market_regime", return_value={"mode": "bull", "label": "偏强", "max_pos_pct": 60}
        ), patch(
            "backend.recommender.aggregate_news_opportunities", return_value={"sectors": []}
        ), patch(
            "backend.recommender.fetch_market_news", return_value=[]
        ), patch(
            "backend.recommender.fetch_hot_stocks", return_value=[]
        ), patch(
            "backend.recommender._score_candidate", side_effect=lambda ana, st, boost, cand_meta, regime, ts_basic=None: {
                "code": cand_meta["code"], "name": cand_meta["name"], "is_etf": True, "score": 82, "action": "BUY",
                "badge": "建议买入", "headline": "稳步向上", "last_price": 1.02, "last_pct": 0.8,
                "stop_loss": 0.99, "target_price": 1.05, "lot_cost": 102.5, "affordable_lots": 90,
                "bucket": cand_meta.get("bucket") or cand_meta["code"],
                "reasons": ["站稳20日线"], "ret_60d_pct": 5.0,
                "indicators": {"ma20": 1.0, "ma60": 0.98, "bias20": 1.2, "vol_ratio": 1.3},
                "source": "eastmoney", "last_bar_date": "2026-12-23", "market_time": "2026-12-23 13:33:40",
            }
        ):
            r1 = rec.screen_recommendations(ctx, style="etf_rotation", max_budget=5000, limit=3)
            self.assertIn("coverage_summary", r1)
            self.assertTrue(r1["pool_changes"]["initialized"])
            first_it = r1["items"][0]
            for dim_k in ("trend", "volume", "risk", "capital"):
                self.assertIn(dim_k, first_it["dimensions"])
            self.assertIn("quote_freshness", first_it)
            self.assertEqual(first_it["rps"], 50)  # 同分全部中性 50

            # 模拟基线变更后产生 POOL_ENTER / POOL_EXIT
            # 仅实测且信号失效才出池，未覆盖的旧标的保留。
            old = first_it["code"]
            self.db.save_pool_baseline("etf_rotation:etf", {old: "卖出样本", "999999": "未覆盖"})
            scorer = rec._score_candidate.side_effect
            rec._score_candidate.side_effect = lambda *a, **kw: dict(
                scorer(*a, **kw), action="SELL" if a[3]["code"] == old else "BUY")
            rec.clear_screen_cache()
            r2 = rec.screen_recommendations(ctx, style="etf_rotation", max_budget=5000, limit=3)
            self.assertTrue(r2["pool_changes"]["exited"])
            self.assertTrue(r2["pool_changes"]["entered"])
            exit_evs = self.db.list_alert_events(event_type="POOL_EXIT", source_kind="screener")
            self.assertEqual(len(exit_evs), 1)
            self.assertEqual(exit_evs[0]["code"], old)
            self.assertIn("999999", self.db.get_pool_baseline("etf_rotation:etf"))

    # ---------- 5. 回测指纹、防未来数据自检 & Walk-Forward ----------
    def test_backtest_credibility_anti_lookahead_and_walkforward(self) -> None:
        bars_map = {
            "510300": {"code": "510300", "name": "沪深300ETF", "is_etf": True, "source": "tencent", "adjust": "qfq", "bars": _make_bars(165, 3.8, "510300")},
            "159928": {"code": "159928", "name": "消费ETF", "is_etf": True, "source": "tencent", "adjust": "qfq", "bars": _make_bars(165, 0.72, "159928")},
        }
        r_a = bt.run_portfolio_backtest(bars_map, initial_cash=10000.0, style="short")
        r_b = bt.run_portfolio_backtest(bars_map, initial_cash=10000.0, style="short")
        self.assertEqual(
            r_a["credibility_evidence"]["fingerprint_sha256"],
            r_b["credibility_evidence"]["fingerprint_sha256"],
        )

        # 正常策略必须通过防未来数据自检
        v_ok = bt.verify_backtest_no_lookahead(bars_map, style="short")
        self.assertTrue(v_ok["ok"], v_ok["summary"])
        self.assertEqual(v_ok["passed_count"], v_ok["total_checks"])

        # 注入未来函数：偷看 i+1 收盘价 -> 自检必须捕获失败
        def _leaky_signal(bars, ind, i, style):
            if i + 1 < len(bars):
                return float(bars[i + 1]["close"]) > float(bars[i]["close"]), 80.0
            return False, 0.0

        v_bad = bt.verify_backtest_no_lookahead(bars_map, style="short", signal_fn=_leaky_signal)
        self.assertFalse(v_bad["ok"])

        # 滚动样本外 Walk-Forward 验证
        wf = bt.run_walkforward_backtest(bars_map, style="short", train_days=40, test_days=25, step_days=25)
        self.assertTrue(wf["ok"])
        self.assertGreaterEqual(wf["ok_folds"], 1)
        self.assertIn("oos_compound_return_pct", wf)

    # ---------- 6. H01 估值未知返回 None & 重载计划守卫 ----------
    def test_h01_total_assets_none_and_reloaded_plan_guard(self) -> None:
        self.db.adjust_real_account("set", deposited_capital=20000, cash=18000)
        self.db.upsert_real_equity_snapshot("2026-12-22", 20000.0, 18000.0, 1950.0)
        self.db.create_or_add_holding(code="600036", name="招商银行", is_etf=False, price=10.0, qty=200, stop_loss=9.7, account_type="real")

        ctx = SimpleNamespace(db=self.db, analyze_symbol=Mock(side_effect=TimeoutError("timeout")))
        cp = rec.build_daily_capital_plan(ctx, [], {"mode": "caution", "label": "震荡", "max_pos_pct": 40})
        self.assertTrue(cp["valuation_incomplete"])
        self.assertIsNone(cp["holdings_mv"])
        self.assertIsNone(cp["total_assets"])
        self.assertIsNotNone(cp["last_valid_snapshot"])
        self.assertEqual(cp["last_valid_snapshot"]["snap_date"], "2026-12-22")

        # 重载 FORBID / 超预算计划仍保持禁买
        ana_forbid = {
            "code": "600036", "name": "招商银行", "is_etf": False, "source": "eastmoney",
            "last_bar_date": "2026-12-23", "market_time": "2026-12-23 13:33:40",
            "decision": {"action": "FORBID", "badge": "红灯", "last_price": 10.0},
            "indicators": {"ma20": [10.0], "ma60": [10.2], "bias20": [0.0]},
            "quote_freshness": {"state": "live", "label": "实时有效"},
        }
        plan = strategy.generate_operation_plan(ana_forbid, usable_budget=5000.0)
        self.assertFalse(plan["allow_new_buy"])
        saved = self.db.save_operation_plan(plan)
        reloaded = self.db.list_operation_plans(limit=10)[0]
        self.assertEqual(reloaded["id"], saved["id"])
        self.assertFalse(reloaded["allow_new_buy"])
        self.assertEqual(reloaded["suggested_qty"], 0)
        live_st = strategy.evaluate_plan_live_status(reloaded, 10.0)
        self.assertNotEqual(live_st["code"], "IN_BUY_ZONE")
        self.assertEqual(live_st["code"], "FORBID")


if __name__ == "__main__":
    unittest.main()
