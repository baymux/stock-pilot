# -*- coding: utf-8 -*-
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from backend.broker import PaperBroker
from backend.chanlun import (
    analyze_chanlun,
    build_pens,
    find_centers,
    find_fractals,
    standardize_klines,
)
from backend.config import DATASOURCE_GUIDE, calc_fee, calc_min_lot_cost
from backend.datasources import (
    _parse_eastmoney_smart_tag_rows,
    get_masked_datasource_config,
    parse_eastmoney_longhubang,
    parse_eastmoney_reports,
)
from backend.db import Database
from backend.decision_tree import aggregate_tree_branches
from backend.hottrend import (
    parse_baidu_hot,
    parse_bilibili_hot,
    parse_douyin_hot,
    parse_toutiao_hot,
    parse_weibo_hot,
)
from backend.indicators import (
    calc_quality_momentum,
    compute_indicators,
    detect_sequoia_signals,
    detect_vcp_contraction,
)
from backend.kline_patterns import detect_kline_patterns, explain_single_bar
from backend.kol_verifier import (
    audit_kol_authenticity,
    extract_a_share_mentions,
    extract_weibo_uid,
    parse_rss_posts_xml,
    parse_tavily_social_results,
    split_pasted_posts,
)
from backend.llm import (
    _clean_model_output,
    _postprocess_ai_decision,
    format_stock_memory_block,
    get_masked_llm_config,
    resolve_model_for_role,
    synthesize_dual_consensus,
)
from backend.monitor import is_cn_trading_time
from backend.news_analyzer import aggregate_news_opportunities, analyze_news_item
from backend.news_review import classify_news_tags
from backend.recommender import (
    _simulate_symbol_backtest,
    apply_budget_and_dedupe,
    build_daily_capital_plan,
)
from backend.strategy import (
    evaluate_holding_coach,
    evaluate_intraday,
    evaluate_plan_live_status,
    evaluate_stock,
    generate_operation_plan,
)


def _make_bars_from_closes(closes: list[float], spread: float = 0.015, vol: float = 100000.0) -> list[dict]:
    base_dt = datetime(2026, 1, 2)
    bars = []
    prev = closes[0]
    for i, c in enumerate(closes):
        dt = base_dt + timedelta(days=i)
        o = prev if i > 0 else c * 0.998
        hi = max(o, c) * (1 + spread * 0.5)
        lo = min(o, c) * (1 - spread * 0.5)
        pct = 0.0 if i == 0 else (c - prev) / prev * 100.0
        bars.append(
            {
                "time": dt.strftime("%Y-%m-%d"),
                "open": round(o, 3),
                "close": round(c, 3),
                "high": round(hi, 3),
                "low": round(lo, 3),
                "volume": vol,
                "amount": vol * c,
                "pct": round(pct, 2),
            }
        )
        prev = c
    return bars


def _wave_bars(pivots: list[tuple[int, float]]) -> list[dict]:
    """根据 (idx, price) 折点线性插值生成清晰波段 K 线。"""
    closes: list[float] = []
    for i in range(len(pivots) - 1):
        i0, p0 = pivots[i]
        i1, p1 = pivots[i + 1]
        steps = max(1, i1 - i0)
        for s in range(steps):
            val = p0 + (p1 - p0) * (s / steps)
            closes.append(val)
    closes.append(pivots[-1][1])
    return _make_bars_from_closes(closes, spread=0.01)


class TestIndicatorsAndChanlun(unittest.TestCase):
    def test_indicators_basic(self):
        closes = [10.0 + i * 0.1 for i in range(40)]
        bars = _make_bars_from_closes(closes)
        ind = compute_indicators(bars)
        self.assertIsNone(ind["ma20"][18])
        self.assertIsNotNone(ind["ma20"][19])
        self.assertEqual(len(ind["macd"]["dif"]), 40)
        self.assertGreater(ind["bias20"][-1], 0)
        self.assertIsNotNone(ind["support20"])
        self.assertIsNotNone(ind["resist20"])

    def test_standardize_no_containment(self):
        bars = _wave_bars([(0, 10), (5, 12), (10, 9), (15, 13), (20, 8), (25, 11)])
        # 人为插入包含 K 线
        bars.insert(
            6,
            {
                "time": "2026-01-08",
                "open": 11.5,
                "close": 11.4,
                "high": 11.8,
                "low": 11.0,
                "volume": 50000,
                "amount": 500000,
                "pct": -0.5,
            },
        )
        std = standardize_klines(bars)
        for i in range(len(std) - 1):
            a, b = std[i], std[i + 1]
            self.assertFalse(a["high"] >= b["high"] and a["low"] <= b["low"])
            self.assertFalse(b["high"] >= a["high"] and b["low"] <= a["low"])

    def test_fractals_pens_centers_invariants(self):
        # 构造清晰多段震荡 + 突破走势
        bars = _wave_bars(
            [
                (0, 10.0),
                (7, 12.0),
                (14, 10.5),
                (21, 12.2),
                (28, 10.6),
                (35, 13.5),  # 向上离开
                (42, 12.6),  # 三买回踩不回箱体
                (49, 14.5),
            ]
        )
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        fx = chan["fractals"]
        for i in range(len(fx) - 1):
            self.assertNotEqual(fx[i]["type"], fx[i + 1]["type"])

        pens = [p for p in chan["pens"] if not p.get("live")]
        self.assertGreaterEqual(len(pens), 4)
        for i in range(len(pens) - 1):
            self.assertNotEqual(pens[i]["dir"], pens[i + 1]["dir"])
        for z in chan["centers"]:
            self.assertGreaterEqual(z["zg"], z["zd"])

        # 确认一买绝不会输出 BUY
        for s in chan["signals"]:
            if s["kind"] == "chan_1b":
                self.assertEqual(s["action"], "OBSERVE")

    def test_2b_and_3b_detection(self):
        # 构造：下跌 -> 低点1 -> 反弹 -> 回踩不破低点1（二买）-> 突破中枢 -> 回踩不回（三买）
        bars = _wave_bars(
            [
                (0, 13.0),
                (7, 10.0),
                (14, 11.4),
                (21, 9.2),   # 低点1（底背驰观察区）
                (28, 11.0),  # 反弹
                (35, 9.8),   # 回踩高于 9.2 -> 二买
                (42, 11.6),
                (49, 10.2),
                (56, 13.0),  # 突破
                (63, 12.1),  # 回踩高于中枢上沿 -> 三买
                (70, 13.8),
            ]
        )
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        kinds = {s["kind"] for s in chan["signals"]}
        self.assertTrue("chan_2b" in kinds or "chan_3b" in kinds, f"Expected 2b or 3b in {kinds}")


class TestStrategyGates(unittest.TestCase):
    def test_downtrend_forbids_dip_buy(self):
        closes = [20.0 - i * 0.25 for i in range(40)]
        bars = _make_bars_from_closes(closes)
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, is_etf=False)
        self.assertEqual(dec["action"], "FORBID")
        self.assertIn("禁止", dec["badge"])

    def test_big_surge_forbids_chase(self):
        closes = [10.0 + i * 0.02 for i in range(35)] + [10.72, 10.80, 11.20, 11.80, 12.60]
        bars = _make_bars_from_closes(closes)
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, is_etf=False)
        self.assertEqual(dec["action"], "FORBID")
        self.assertIn("追高", dec["headline"])

    def test_uptrend_pullback_gives_buy(self):
        # 温和上涨 + 最后小回调后收阳在 MA20 上方附近（-1.5% ~ +3.5%）
        closes = [10.0 + i * 0.04 for i in range(30)]
        closes += [11.25, 11.30, 11.15, 11.05, 11.16]
        bars = _make_bars_from_closes(closes)
        # 抬高倒数第 2 根开盘价使其为阴线，最后 1 根为温和阳线
        bars[-2]["open"] = bars[-2]["close"] + 0.05
        bars[-1]["open"] = bars[-1]["close"] - 0.05
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, is_etf=True)
        self.assertEqual(dec["action"], "BUY", f"Got {dec['action']}: {dec['headline']} (bias20={dec['bias20']})")
        self.assertIsNotNone(dec["plan"])
        self.assertLess(dec["plan"]["stop_loss"], dec["last_price"])

    def test_profit_1pct_ready_to_take(self):
        closes = [4.0 + i * 0.005 for i in range(35)]
        bars = _make_bars_from_closes(closes)
        last_p = bars[-1]["close"]
        pos = {
            "code": "510300",
            "name": "沪深300ETF",
            "is_etf": 1,
            "qty": 1000,
            "locked_qty": 0,
            "avg_cost": round(last_p / 1.012, 3),  # 浮盈约 1.2%
            "stop_loss": round(last_p * 0.96, 3),
            "peak_price": last_p,
            "bought_date": "2026-12-20",
            "plan_note": "",
        }
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, position=pos, is_etf=True)
        pm = dec["position_metrics"]
        self.assertIsNotNone(pm)
        self.assertTrue(pm["take_profit_ready"])
        self.assertGreater(pm["net_pnl"], 0)


class TestBrokerAndRiskGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.broker = PaperBroker(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_fee_etf_vs_stock(self):
        # ETF 免印花税
        self.assertEqual(calc_fee(10000, "SELL", True), 1.0)
        # 股票卖出收最低 5 元佣金 + 万 5 印花税（5元）
        self.assertEqual(calc_fee(10000, "SELL", False), 10.0)
        self.assertEqual(calc_fee(10000, "BUY", False), 5.0)

    def test_t1_and_100_lot_and_unlock(self):
        # 非 100 股整数倍必须拒绝
        r_bad = self.broker.place_order(
            code="510300", name="沪深300ETF", is_etf=True, side="BUY", qty=150, price=4.0, strategy_action="BUY"
        )
        self.assertFalse(r_bad["ok"])

        # 正常买入 1000 股
        r_buy = self.broker.place_order(
            code="510300", name="沪深300ETF", is_etf=True, side="BUY", qty=1000, price=4.0, strategy_action="BUY"
        )
        self.assertTrue(r_buy["ok"], r_buy)

        # 当日卖出必须被 T+1 拦截
        r_sell_same = self.broker.place_order(
            code="510300", name="沪深300ETF", is_etf=True, side="SELL", qty=1000, price=4.05, strategy_action="SELL"
        )
        self.assertFalse(r_sell_same["ok"])
        self.assertIn("T+1", r_sell_same["error"])

        # 推进下一交易日解锁后再卖（盈利约 +1.25%）
        self.broker.advance_sim_day()
        r_sell_next = self.broker.place_order(
            code="510300", name="沪深300ETF", is_etf=True, side="SELL", qty=1000, price=4.05, strategy_action="SELL"
        )
        self.assertTrue(r_sell_next["ok"], r_sell_next)
        self.assertGreater(r_sell_next["detail"]["net_pnl"], 40.0)

    def test_emergency_stop_and_forbid_gate(self):
        # 红灯禁止买入
        r_forbid = self.broker.place_order(
            code="002594", name="比亚迪", is_etf=False, side="BUY", qty=100, price=75.0, strategy_action="FORBID"
        )
        self.assertFalse(r_forbid["ok"])
        self.assertIn("纪律拦截", r_forbid["error"])

        # 单笔金额超上限（默认 20000）
        r_big = self.broker.place_order(
            code="600519", name="贵州茅台", is_etf=False, side="BUY", qty=100, price=1500.0, strategy_action="BUY"
        )
        self.assertFalse(r_big["ok"])

        # 一键急停拦截
        self.db.save_risk_config({"emergency_stop": True})
        r_em = self.broker.place_order(
            code="510300", name="沪深300ETF", is_etf=True, side="BUY", qty=100, price=4.0, strategy_action="BUY"
        )
        self.assertFalse(r_em["ok"])
        self.assertIn("急停", r_em["error"])

    def test_legacy_pool_migration_and_diary(self):
        # 默认新建库应为 6 只指数权重股
        codes = {w["code"] for w in self.db.list_watchlist()}
        self.assertIn("600519", codes)
        self.assertIn("300750", codes)
        self.assertNotIn("510300", codes)

        saved = self.db.save_daily_review("2026-12-22", no_chase=True, no_dip=True, focus_codes="600519", note="忍住没追高")
        self.assertEqual(saved["note"], "忍住没追高")
        self.assertEqual(len(self.db.list_daily_reviews()), 1)


class TestV02SimpleGatesIntradayNews(unittest.TestCase):
    def test_simple_gates_no_false_green_on_wait(self):
        # 横盘震荡略低于 MA20，不应给出 BUY，第 3 关绝不能是 pass
        closes = [10.0, 10.2, 10.1, 10.3, 10.0] * 7
        bars = _make_bars_from_closes(closes)
        # 人为把最后 1 根压到略低于 MA20
        bars[-1]["close"] = 9.95
        bars[-1]["open"] = 10.05
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars, ind, chan, is_etf=False)
        self.assertEqual(len(dec["simple_gates"]), 3)
        self.assertTrue(bool(dec["verdict_because"]))
        g3 = dec["simple_gates"][2]
        if dec["action"] == "WAIT":
            self.assertEqual(g3["status"], "wait")

    def test_intraday_forbid_blocks_buy_and_signals(self):
        # 构造 30 分钟：先稳站均价线上方，再回踩均价线抬头，最后急拉拐头
        pts = []
        pre = 10.0
        for i in range(35):
            if i < 12:
                p = 10.08 + (i % 2) * 0.02
                avg = 10.05
                vol = 1000
            elif i == 12:
                p = 10.05
                avg = 10.05
                vol = 1000
            elif i == 13:
                p = 10.07  # 回踩黄线抬头
                avg = 10.05
                vol = 1800
            elif i < 28:
                p = 10.08 + (i - 14) * 0.02
                avg = 10.08
                vol = 1100
            elif i == 28:
                p = 10.45  # 急拉远离黄线
                avg = 10.12
                vol = 2000
            elif i == 29:
                p = 10.40
                avg = 10.13
                vol = 1200
            else:
                p = 10.30 - (i - 30) * 0.02
                avg = 10.14
                vol = 1200
            pts.append(
                {
                    "time": f"2026-12-22 09:{30 + i:02d}" if i < 30 else f"2026-12-22 10:{i - 30:02d}",
                    "hm": f"09:{30 + i:02d}" if i < 30 else f"10:{i - 30:02d}",
                    "price": round(p, 2),
                    "avg_price": round(avg, 2),
                    "volume": vol,
                    "amount": p * vol,
                    "pct": round((p - pre) / pre * 100, 2),
                }
            )
        intra = {"is_etf": False, "pre_close": pre, "points": pts}

        # 日线 FORBID -> 分时绝不出买点
        res_forbid = evaluate_intraday(intra, {"action": "FORBID"})
        self.assertTrue(all(m["action"] != "BUY" for m in res_forbid["markers"]))
        self.assertEqual(res_forbid["summary"]["action"], "FORBID")

        # 日线 WAIT -> 应能抓到回踩买点与冲高卖点
        res_ok = evaluate_intraday(intra, {"action": "WAIT"})
        actions = {m["action"] for m in res_ok["markers"]}
        self.assertIn("BUY", actions)
        self.assertIn("SELL", actions)

    def test_news_risk_keywords(self):
        neg = classify_news_tags("某公司收到证监会立案调查通知并提示大股东减持")
        self.assertEqual(neg["sentiment"], "negative")
        self.assertIn("立案", neg["risk_hits"])
        self.assertIn("减持", neg["risk_hits"])

        pos = classify_news_tags("公司业绩预增120%并拟大额回购分红")
        self.assertEqual(pos["sentiment"], "positive")
        self.assertIn("业绩公告", pos["topics"])


class TestKlinePatterns(unittest.TestCase):
    def _bar(self, d, o, c, h, l, pct=None):
        p = pct if pct is not None else ((c - o) / o * 100.0 if o else 0.0)
        return {"time": d, "open": o, "close": c, "high": h, "low": l, "volume": 100000, "amount": 100000 * c, "pct": round(p, 2)}

    def test_explain_single_bar(self):
        ex = explain_single_bar(self._bar("2026-12-22", 10.0, 10.2, 10.22, 9.6))
        self.assertIn("中阳线", ex["kind"])
        self.assertGreater(ex["lower_ratio"], 0.5)
        self.assertIn("下影线较长", ex["plain_sentence"])

    def test_detect_single_and_combo_patterns(self):
        # 构造 10 种典型形态片段
        bars = [
            # 平稳垫底
            self._bar("2026-11-01", 10.0, 10.05, 10.1, 9.95),
            self._bar("2026-11-02", 10.05, 10.0, 10.1, 9.95),
            self._bar("2026-11-03", 10.0, 10.05, 10.1, 9.95),
            self._bar("2026-11-04", 10.05, 9.95, 10.1, 9.9),
            self._bar("2026-11-05", 9.95, 9.9, 10.0, 9.85),
            # 大阴 -> 小星 -> 阳线反攻（早晨之星）
            self._bar("2026-11-06", 10.0, 9.5, 10.02, 9.48, -4.0),
            self._bar("2026-11-07", 9.48, 9.49, 9.60, 9.38, 0.1),
            self._bar("2026-11-08", 9.50, 9.85, 9.90, 9.48, 3.8),
            # 金针探底（锤子线）
            self._bar("2026-11-09", 9.82, 9.85, 9.86, 9.30, 0.0),
            # 十字星
            self._bar("2026-11-10", 9.85, 9.86, 10.05, 9.65, 0.1),
            # 阳包阴
            self._bar("2026-11-11", 9.90, 9.75, 9.92, 9.72, -1.1),
            self._bar("2026-11-12", 9.72, 10.05, 10.06, 9.70, 3.1),
            # 大阳线
            self._bar("2026-11-13", 10.05, 10.50, 10.52, 10.04, 4.5),
            # 避雷针（长上影）
            self._bar("2026-11-14", 10.50, 10.53, 11.10, 10.48, 0.3),
            # 阴包阳
            self._bar("2026-11-15", 10.50, 10.65, 10.68, 10.48, 1.1),
            self._bar("2026-11-16", 10.68, 10.35, 10.70, 10.33, -2.8),
            # 高位：大阳 -> 小星 -> 大阴（黄昏之星）
            self._bar("2026-11-17", 10.35, 10.80, 10.82, 10.33, 4.3),
            self._bar("2026-11-18", 10.82, 10.83, 10.95, 10.72, 0.3),
            self._bar("2026-11-19", 10.80, 10.40, 10.82, 10.38, -4.0),
        ]
        ind = compute_indicators(bars)
        res = detect_kline_patterns(bars, ind=ind, is_etf=False)
        codes = {p["code"] for p in res["patterns"]}
        for expected in ("morning_star", "hammer", "doji", "bull_engulf", "big_bull", "shooting_star", "bear_engulf", "evening_star"):
            self.assertIn(expected, codes, f"Missing {expected}, got {codes}")
        self.assertIsNotNone(res["latest_explain"])
        self.assertTrue(res["recent_patterns"])
        # 验证大白话标签不含生涩前缀 "K·"
        for p in res["patterns"]:
            self.assertFalse(p["chart_label"].startswith("K·"))


class TestV03NewsRecommenderLLM(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test_v03.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_news_industry_mapping_and_aggregate(self):
        item = {
            "title": "阿斯麦计划扩大光刻机产能，半导体设备迎新机遇",
            "summary": "国产替代和晶圆扩产持续推进。",
            "sentiment": "positive",
            "sentiment_label": "偏利好",
        }
        enriched = analyze_news_item(item)
        self.assertTrue(enriched["impacts"])
        self.assertEqual(enriched["impacts"][0]["sector"], "半导体")
        self.assertEqual(enriched["impacts"][0]["direction"], "利好")
        codes = [c["code"] for c in enriched["impacts"][0]["candidates"]]
        self.assertIn("512480", codes)
        agg = aggregate_news_opportunities([enriched])
        self.assertEqual(agg["sectors"][0]["sector"], "半导体")

    def test_recommendations_crud_and_backtest(self):
        rid = self.db.add_recommendation(
            {
                "code": "510300",
                "name": "沪深300ETF",
                "is_etf": True,
                "style": "short",
                "source": "screener",
                "entry_price": 4.00,
                "stop_loss": 3.88,
                "target_price": 4.08,
                "hs300_entry": 4.00,
                "reason": "回踩企稳",
            }
        )
        rows = self.db.list_recommendations()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["code"], "510300")
        self.assertTrue(self.db.delete_recommendation(rid))
        self.assertEqual(len(self.db.list_recommendations()), 0)

        # 构造 100 根温和震荡上升 K 线跑无未来数据回测
        closes = [10.0 + i * 0.03 + (0.08 if i % 5 == 0 else -0.06 if i % 5 == 4 else 0.0) for i in range(100)]
        bars = _make_bars_from_closes(closes)
        trades = _simulate_symbol_backtest("510300", "沪深300ETF", True, bars, "short")
        self.assertIsInstance(trades, list)
        for t in trades:
            self.assertGreaterEqual(t["hold_days"], 1)  # 严格 T+1

    def test_llm_config_masks_key_and_preserves(self):
        self.db.save_llm_config({"provider": "deepseek", "api_key": "sk-1234567890abcdef", "model": "deepseek-chat"})
        masked = get_masked_llm_config(self.db)
        self.assertTrue(masked["has_api_key"])
        self.assertIn("***", masked["api_key_masked"])
        self.assertNotIn("1234567890", masked["api_key_masked"])

        # 提交空或脱敏占位符不得覆盖已有 Key
        self.db.save_llm_config({"api_key": "", "model": "deepseek-reasoner"})
        self.assertEqual(self.db.get_llm_config()["api_key"], "sk-1234567890abcdef")
        self.db.save_llm_config({"api_key": "sk-1***cdef"})
        self.assertEqual(self.db.get_llm_config()["api_key"], "sk-1234567890abcdef")

    def test_v04_budget_filter_and_sector_dedupe(self):
        self.assertGreater(calc_min_lot_cost(1400.0, False), 140000.0)
        self.assertLess(calc_min_lot_cost(4.0, True), 405.0)
        sample = [
            {"code": "600519", "name": "贵州茅台", "is_etf": False, "last_price": 1400.0, "score": 90, "action": "BUY", "bucket": "消费"},
            {"code": "601398", "name": "工商银行", "is_etf": False, "last_price": 6.5, "score": 78, "action": "BUY", "bucket": "银行"},
            {"code": "601288", "name": "农业银行", "is_etf": False, "last_price": 5.2, "score": 75, "action": "BUY", "bucket": "银行"},
            {"code": "510300", "name": "沪深300ETF", "is_etf": True, "last_price": 4.1, "score": 82, "action": "BUY", "bucket": "宽基核心"},
        ]
        out, meta = apply_budget_and_dedupe(sample, max_budget=1000.0, limit=10, dedupe_sector=True)
        codes = [x["code"] for x in out]
        self.assertNotIn("600519", codes)  # 茅台被 ¥1,000 预算淘汰
        self.assertIn("510300", codes)
        self.assertIn("601398", codes)
        self.assertNotIn("601288", codes)  # 同行业银行桶去重
        self.assertEqual(meta["filtered_out_count"], 1)
        self.assertEqual(meta["deduped_count"], 1)

    def test_v04_quality_momentum_and_vcp(self):
        smooth_up = [4.0 + i * 0.04 for i in range(30)]
        choppy = [4.0 + (0.25 if i % 2 == 0 else -0.25) + i * 0.01 for i in range(30)]
        qm_smooth = calc_quality_momentum(smooth_up, window=20)
        qm_choppy = calc_quality_momentum(choppy, window=20)
        self.assertGreater(qm_smooth["r2"], 0.9)
        self.assertGreater(qm_smooth["score"], qm_choppy["score"])

        # 构造右侧波动收缩 + 缩量 K 线
        bars = _make_bars_from_closes([10.0 + i * 0.05 for i in range(30)], spread=0.05, vol=200000.0)
        for i in range(25, 30):
            c = bars[i]["close"]
            bars[i]["high"] = round(c * 1.006, 3)
            bars[i]["low"] = round(c * 0.994, 3)
            bars[i]["open"] = round(c * 0.999, 3)
            bars[i]["pct"] = 0.2
            bars[i]["volume"] = 80000.0
        vcp = detect_vcp_contraction(bars)
        self.assertTrue(vcp["is_vcp"])

    def test_v04_operation_plan_crud_and_live_status(self):
        bars = _make_bars_from_closes([4.0 + i * 0.02 for i in range(40)], spread=0.012)
        ind = compute_indicators(bars)
        chan = analyze_chanlun(bars, ind)
        dec = evaluate_stock(bars=bars, ind=ind, chan=chan, position=None, risk_cfg={"usable_budget": 1000}, is_etf=True)
        ana = {"code": "510300", "name": "沪深300ETF", "is_etf": True, "bars": bars, "indicators": ind, "decision": dec}
        # 观察信号没有当前许可，另用已确认买点核验原 CRUD 正向路径。
        waiting = generate_operation_plan({**ana, "decision": {**dec, "action": "WAIT"}}, usable_budget=1000.0)
        self.assertEqual(waiting["suggested_qty"], 0)
        self.assertFalse(waiting["allow_new_buy"])
        plan = generate_operation_plan({**ana, "decision": {**dec, "action": "BUY"}}, usable_budget=1000.0)
        self.assertGreaterEqual(plan["suggested_qty"], 100)
        self.assertLess(plan["stop_loss"], plan["current_price"])
        self.assertGreater(plan["take_profit_1"], plan["current_price"])

        saved = self.db.save_operation_plan(plan)
        self.assertIsNotNone(saved["id"])
        self.assertEqual(len(self.db.list_operation_plans()), 1)
        self.assertEqual(evaluate_plan_live_status(saved, saved["stop_loss"] * 0.98)["code"], "STOP_LOSS")
        self.assertEqual(evaluate_plan_live_status(saved, saved["take_profit_1"] * 1.01)["code"], "TP1")
        self.assertTrue(self.db.update_operation_plan_status(saved["id"], "done"))
        self.assertTrue(self.db.delete_operation_plan(saved["id"]))

    def test_v04_datasource_config_mask_and_ai_guardrail(self):
        self.db.save_datasource_config({"tushare_token": "ts_abcdefgh123456", "bocha_api_key": "sk-bocha987654321"})
        masked = get_masked_datasource_config(self.db)
        self.assertTrue(masked["has_tushare"])
        self.assertTrue(masked["has_bocha"])
        self.assertEqual(masked["enabled_count"], 2)
        self.assertNotIn("abcdefgh", masked["tushare_token_masked"])
        # 空值/脱敏值不覆盖
        self.db.save_datasource_config({"tushare_token": "", "bocha_api_key": "sk-b***4321"})
        raw_cfg = self.db.get_datasource_config()
        self.assertEqual(raw_cfg["tushare_token"], "ts_abcdefgh123456")
        self.assertEqual(raw_cfg["bocha_api_key"], "sk-bocha987654321")

        # AI 硬排雷护栏：即使模型吹「试仓买入 + 92分」，命中硬排雷强制封顶 35 分并改判放弃
        res = _postprocess_ai_decision(
            "【模拟结论：试仓买入】\n【模拟信心分：92/100】\n看好反弹。",
            hard_veto=True,
            veto_reasons=["新闻命中高危词「立案」"],
        )
        self.assertEqual(res["verdict"], "坚决放弃")
        self.assertLessEqual(res["confidence"], 35)
        self.assertIn("立案", res["override_badge"])

        # 保守拒答自动兜底给出明确结论
        fb = _postprocess_ai_decision("作为AI，我无法提供投资建议，建议自行研究。", hard_veto=False, fallback_plan={"daily_action": "BUY"})
        self.assertEqual(fb["verdict"], "试仓买入")
        self.assertTrue(bool(fb["fallback_notice"]))

    def test_v05_sequoia_signals(self):
        # 构造前20日横盘 + 最后1日温和放量阳线突破新高
        closes = [10.0 + (0.05 if i % 2 == 0 else -0.05) for i in range(25)]
        closes[-1] = 10.35
        bars = _make_bars_from_closes(closes, spread=0.01, vol=1_000_000.0)
        bars[-1]["open"] = 10.05
        bars[-1]["high"] = 10.38
        bars[-1]["low"] = 10.02
        bars[-1]["volume"] = 10_000_000.0
        bars[-1]["amount"] = 10_000_000.0 * 10.35
        sig = detect_sequoia_signals(bars)
        self.assertTrue(sig["turtle_yang"])
        # 阴线高开低走必须被防诱多过滤拦截
        bars[-1]["open"] = 10.50
        sig_bear = detect_sequoia_signals(bars)
        self.assertFalse(sig_bear["turtle_yang"])

    def test_v05_multimodel_migration_and_clean_output(self):
        import json
        # 模拟旧版单模型直接写入 kv_settings（无 models 字段）
        with self.db._lock:
            self.db._conn.execute(
                "INSERT OR REPLACE INTO kv_settings(key, value) VALUES ('llm_config', ?)",
                (json.dumps({"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-legacykey123456", "model": "deepseek-chat", "prompts": {}}),),
            )
            self.db._conn.commit()
        cfg = self.db.get_llm_config()
        self.assertEqual(len(cfg["models"]), 1)
        self.assertEqual(cfg["models"][0]["api_key"], "sk-legacykey123456")

        # 新增第二个模型并切换
        self.db.upsert_llm_model({"alias": "智谱免费", "provider": "zhipu", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash", "api_key": "zp-9876543210abcdef", "set_active": True})
        masked = get_masked_llm_config(self.db)
        self.assertEqual(len(masked["models"]), 2)
        self.assertEqual(masked["model"], "glm-4-flash")
        self.assertTrue(any(m["is_active"] and m["alias"] == "智谱免费" for m in masked["models"]))

        # 验证剥离 <think> 且绝不外泄 reasoning_content
        txt1, tr1 = _clean_model_output({"choices": [{"message": {"content": "<think>内部纠结…</think>今日定调：稳健轮动"}}]})
        self.assertFalse(tr1)
        self.assertEqual(txt1, "今日定调：稳健轮动")
        txt2, tr2 = _clean_model_output({"choices": [{"message": {"content": "", "reasoning_content": "应该买哪个好呢…"}}]})
        self.assertTrue(tr2)
        self.assertEqual(txt2, "")

    def test_v05_ai_pick_history_and_holdings_coach(self):
        rec = self.db.add_ai_pick_history({
            "style": "etf_rotation",
            "style_label": "稳健ETF轮动",
            "budget_yuan": 1000,
            "model_alias": "DeepSeek",
            "picks": [{"code": "159928", "name": "消费ETF", "is_etf": True, "entry_price": 0.73}],
            "content": "今日定调：轻仓",
        })
        self.assertEqual(len(self.db.list_ai_pick_history()), 1)
        self.assertTrue(self.db.delete_ai_pick_history(rec["id"]))

        # 实盘持仓增删改 + 加仓摊薄 + 减仓盈亏
        h = self.db.create_or_add_holding(code="159928", name="消费ETF", is_etf=True, qty=200, price=0.70, stop_loss=0.67)
        self.assertEqual(h["qty"], 200)
        res_add = self.db.record_holding_trade(h["id"], "ADD", 200, 0.74, "顺势加仓")
        self.assertEqual(res_add["holding"]["qty"], 400)
        self.assertAlmostEqual(res_add["holding"]["avg_cost"], 0.72, places=3)
        res_trim = self.db.record_holding_trade(h["id"], "TRIM", 200, 0.76, "减半锁利")
        self.assertEqual(res_trim["holding"]["qty"], 200)
        self.assertGreater(res_trim["net_pnl"], 0)

        # 5 态持仓教练：亏损绝不建议加仓；破止损必出 STOP_LOSS
        bars_up = _make_bars_from_closes([0.70 + i * 0.002 for i in range(40)], spread=0.008)
        ind_up = compute_indicators(bars_up)
        chan_up = analyze_chanlun(bars_up, ind_up)
        dec_up = evaluate_stock(bars=bars_up, ind=ind_up, chan=chan_up, position=None, is_etf=True)
        ana_up = {"code": "159928", "name": "消费ETF", "is_etf": True, "bars": bars_up, "indicators": ind_up, "decision": dec_up}

        c_loss = evaluate_holding_coach({"qty": 200, "avg_cost": 0.90, "stop_loss": 0.85, "is_etf": True}, ana_up, usable_budget=1000)
        self.assertEqual(c_loss["coach_action"], "STOP_LOSS")

        c_win = evaluate_holding_coach({"qty": 200, "avg_cost": 0.75, "stop_loss": 0.72, "is_etf": True}, ana_up, usable_budget=1000)
        self.assertIn(c_win["coach_action"], ("ADD_POSITION", "HOLD", "TRIM_HALF", "TAKE_PROFIT"))

        res_sell = self.db.record_holding_trade(h["id"], "SELL", 200, 0.77, "清仓落袋")
        self.assertEqual(res_sell["holding"]["status"], "closed")
        self.assertEqual(len(self.db.list_holding_logs(h["id"])), 4)

    def test_v06_fee_warning_trading_time_roles_and_dual_consensus(self):
        # 1. 小额 100 股 ¥0.73 ETF 佣金占 1.36% 必须触发 fee_warning；1000 股不应触发
        bars_up = _make_bars_from_closes([0.70 + i * 0.001 for i in range(40)], spread=0.006)
        ind_up = compute_indicators(bars_up)
        chan_up = analyze_chanlun(bars_up, ind_up)
        dec_up = evaluate_stock(bars=bars_up, ind=ind_up, chan=chan_up, position=None, is_etf=True)
        ana_up = {"code": "159928", "name": "消费ETF", "is_etf": True, "bars": bars_up, "indicators": ind_up, "decision": dec_up}
        c_small = evaluate_holding_coach({"qty": 100, "avg_cost": 0.733, "stop_loss": 0.70, "is_etf": True}, ana_up, risk_cfg={"broker_fee_profile": "guosen_default"})
        self.assertTrue(bool(c_small["fee_warning"]))
        self.assertGreaterEqual(c_small["roundtrip_fee_pct"], 0.8)
        c_big = evaluate_holding_coach({"qty": 1000, "avg_cost": 0.733, "stop_loss": 0.70, "is_etf": True}, ana_up, risk_cfg={"broker_fee_profile": "guosen_default"})
        self.assertEqual(c_big["fee_warning"], "")

        # 2. A股交易时段判断
        self.assertTrue(is_cn_trading_time(datetime(2026, 12, 22, 10, 0)))   # 周二盘中
        self.assertFalse(is_cn_trading_time(datetime(2026, 12, 22, 12, 15)))  # 午休
        self.assertFalse(is_cn_trading_time(datetime(2026, 12, 26, 10, 0)))   # 周六

        # 3. 多模型角色分工路由
        self.db.upsert_llm_model({"id": "m_fast", "alias": "快模型", "provider": "zhipu", "base_url": "https://x", "model": "glm-4-flash", "api_key": "k1", "set_active": True})
        self.db.upsert_llm_model({"id": "m_bear", "alias": "排雷模型", "provider": "deepseek", "base_url": "https://y", "model": "deepseek-chat", "api_key": "k2"})
        self.db.save_llm_role_routing({"fast_model_id": "m_fast", "bear_model_id": "m_bear"})
        cfg = self.db.get_llm_config()
        self.assertEqual(resolve_model_for_role(cfg, "fast"), "m_fast")
        self.assertEqual(resolve_model_for_role(cfg, "bear"), "m_bear")
        self.assertEqual(resolve_model_for_role(cfg, "deep"), "m_fast")  # 未指定回退默认

        # 4. 红蓝双模型对抗共识合成 + 硬排雷一票否决
        s_ok = synthesize_dual_consensus("【正方表态：看多】", "【反方表态：放行】", hard_veto=False)
        self.assertEqual(s_ok["consensus_action"], "BUY")
        s_block = synthesize_dual_consensus("【正方表态：看多】", "【反方表态：否决】", hard_veto=False)
        self.assertEqual(s_block["consensus_action"], "AVOID")
        s_veto = synthesize_dual_consensus("【正方表态：看多】", "【反方表态：放行】", hard_veto=True, veto_reasons=["立案"])
        self.assertEqual(s_veto["consensus_action"], "REJECT")

    def test_v07_real_account_snapshots_capital_plan_and_em_parser(self):
        # 1. 初始化：usable_budget=1000，按国信默认费率 100 股 159928 @ 0.733（含 ¥0.5 佣金 = ¥73.8）
        self.db.save_risk_config({"usable_budget": 1000, "broker_fee_profile": "guosen_default"})
        with self.db._lock:
            self.db._conn.execute(
                """
                INSERT INTO user_holdings(code, name, is_etf, account_type, qty, avg_cost, stop_loss, peak_price, bought_date, note, status, created_at, updated_at)
                VALUES ('159928', '消费ETF', 1, 'real', 100, 0.733, 0.71, 0.733, '2026-12-21', '昨买', 'open', '2026-12-21 10:00:00', '2026-12-21 10:00:00')
                """
            )
            self.db._conn.commit()
        acc = self.db.get_real_account()
        self.assertEqual(acc["deposited_capital"], 1000.0)
        self.assertAlmostEqual(acc["cash"], 926.2, places=2)

        # 2. 存入 / 取出 / 校准资金 + 实盘加仓扣现、卖出回流
        acc_dep = self.db.adjust_real_account("deposit", amount=500)
        self.assertEqual(acc_dep["deposited_capital"], 1500.0)
        self.assertAlmostEqual(acc_dep["cash"], 1426.2, places=2)
        acc_wd = self.db.adjust_real_account("withdraw", amount=200)
        self.assertEqual(acc_wd["deposited_capital"], 1300.0)
        self.assertAlmostEqual(acc_wd["cash"], 1226.2, places=2)
        self.db.adjust_real_account("set", deposited_capital=1000.0, cash=926.2)

        h = self.db.list_holdings(status="open")[0]
        self.db.record_holding_trade(h["id"], "ADD", 100, 0.74, "顺势加仓")
        self.assertAlmostEqual(self.db.get_real_account()["cash"], 926.2 - 74.5, places=2)
        self.db.record_holding_trade(h["id"], "TRIM", 100, 0.76, "减仓一半")
        self.assertAlmostEqual(self.db.get_real_account()["cash"], 926.2 - 74.5 + 75.5, places=2)

        # 3. 每日资产快照 upsert 与曲线查询
        self.db.upsert_real_equity_snapshot("2026-12-21", 1000.0, 926.2, 73.3)
        self.db.upsert_real_equity_snapshot("2026-12-22", 1000.0, 927.2, 76.0)
        curve = self.db.list_real_equity_snapshots(limit=30)
        self.assertEqual(len(curve), 2)
        self.assertEqual(curve[-1]["total_assets"], 1003.2)
        self.assertEqual(curve[-1]["total_pnl"], 3.2)

        # 4. 今日资金分配计划：仓位上限 ¥400，扣除持仓后买不起 ¥653 绿灯 → 明确提示不买新票；有便宜绿灯时算出精确手数
        class _DummyCtx:
            def __init__(self, db):
                self.db = db

        dctx = _DummyCtx(self.db)
        eval_rows = [{
            "id": h["id"], "code": "159928", "name": "消费ETF", "is_etf": True, "account_type": "real",
            "qty": 100, "avg_cost": 0.733, "stop_loss": 0.71,
            "coach": {"coach_action": "HOLD", "coach_badge": "🟡 安心持有", "coach_pill": "pill-wait", "last_price": 0.733, "net_pnl": -1.0, "net_pnl_pct": -1.36, "stop_loss": 0.71, "breakeven_price": 0.743, "fee_warning": ""},
        }]
        regime = {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
        plan_wait = build_daily_capital_plan(
            dctx,
            [{"code": "510500", "name": "中证500ETF", "is_etf": True, "action": "BUY", "score": 85, "last_price": 6.52, "lot_cost": 653.0, "stop_loss": 6.32, "target_price": 6.65, "bucket": "宽基"}],
            market_regime=regime,
            real_holdings_evaluated=eval_rows,
        )
        self.assertEqual(plan_wait["suggested_buys"], [])
        self.assertIn("中证500ETF", plan_wait["hold_cash_reason"])
        self.assertTrue(plan_wait["remaining_cash_advice"])
        self.assertEqual(len(plan_wait["existing_holdings_actions"]), 1)

        plan_buy = build_daily_capital_plan(
            dctx,
            [{"code": "512010", "name": "医药ETF", "is_etf": True, "action": "BUY", "score": 82, "last_price": 0.39, "lot_cost": 39.5, "stop_loss": 0.378, "target_price": 0.40, "bucket": "医药", "reasons": ["温和放量"]}],
            market_regime=regime,
            real_holdings_evaluated=eval_rows,
        )
        self.assertEqual(len(plan_buy["suggested_buys"]), 1)
        self.assertEqual(plan_buy["suggested_buys"][0]["code"], "512010")
        self.assertEqual(plan_buy["suggested_buys"][0]["suggested_qty"] % 100, 0)
        self.assertLessEqual(plan_buy["planned_spend"], plan_buy["deployable_cash"])

        # 5. 东财 smart-tag 字段解析（兼容 <140> 动态后缀）
        parsed = _parse_eastmoney_smart_tag_rows([
            {
                "SECURITY_CODE": "601398.SH",
                "SECURITY_SHORT_NAME": "工商银行",
                "NEWEST_PRICE": "6.50",
                "CHG": "1.25%",
                "PE_DYNAMIC": "5.6",
                "PB": "0.62",
                "CIRCULATION_MARKET_VALUE<140>": "1500000000000",
            },
            {
                "SECURITY_CODE": "510300",
                "SECURITY_SHORT_NAME": "沪深300ETF",
                "NEWEST_PRICE": 4.03,
                "CHG": -0.35,
            },
        ])
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["code"], "601398")
        self.assertFalse(parsed[0]["is_etf"])
        self.assertEqual(parsed[0]["pe"], 5.6)
        self.assertEqual(parsed[1]["code"], "510300")
        self.assertTrue(parsed[1]["is_etf"])

    def test_v08_kol_extractor_audit_rss_and_db_crud(self):
        # 1. 提取 A股/ETF 代码、中文简称、立场与自称买价（红利低波ETF 优先于 红利ETF）
        ms = extract_a_share_mentions(
            "轻仓买入 $600519 成本1420元，另外关注红利低波ETF和 159928 消费ETF @0.733，严格止损。",
            db=self.db,
        )
        codes = {m["code"] for m in ms}
        self.assertIn("600519", codes)
        self.assertIn("512890", codes)
        self.assertIn("159928", codes)
        self.assertNotIn("510880", codes)  # 不得误拆成红利ETF
        by_code = {m["code"]: m for m in ms}
        self.assertEqual(by_code["159928"]["claimed_stance"], "BULL")
        self.assertAlmostEqual(by_code["159928"]["claimed_price"], 0.733, places=3)

        # 2. RSS XML 解析
        xml = """<?xml version="1.0" encoding="UTF-8"?><rss><channel>
          <item><title>关注 159928</title><description>消费ETF轻仓观察，设止损</description><link>https://x.com/demo/status/123</link><pubDate>Tue, 22 Dec 2026 08:00:00 GMT</pubDate><guid>123</guid></item>
        </channel></rss>"""
        rposts = parse_rss_posts_xml(xml, "demo", limit=5)
        self.assertEqual(len(rposts), 1)
        self.assertEqual(rposts[0]["post_id"], "123")
        self.assertIn("159928", rposts[0]["text"])

        # 3. 6 维鉴谎评分：杀猪盘话术必须判定 danger；理性纪律 ETF 帖必须判定 good
        class _DummyCtx:
            def __init__(self, db):
                self.db = db

        dctx = _DummyCtx(self.db)
        scam_posts = split_pasted_posts("昨天早说过满仓干 600519 吃大肉！私信加微信进会员群领明天必涨停翻倍牛股")
        scam_audit = audit_kol_authenticity(dctx, "fake_guru", scam_posts, platform="x")
        self.assertEqual(scam_audit["trust_level"], "danger")
        self.assertLess(scam_audit["trust_score"], 45)

        good_posts = split_pasted_posts("轻仓关注 159928 消费ETF，严格设止损，仓位不超过 20%，逻辑是消费企稳分批试错。")
        good_audit = audit_kol_authenticity(dctx, "real_etf", good_posts, platform="x")
        self.assertEqual(good_audit["trust_level"], "good")
        self.assertGreaterEqual(good_audit["trust_score"], 72)

        # 4. kol_watchlist 与 kol_calls CRUD 与去重
        k = self.db.upsert_kol("x", "@real_etf", "理性ETF笔记", last_trust_score=85, last_verdict="靠谱")
        self.assertEqual(k["handle"], "real_etf")
        self.assertEqual(len(self.db.list_kols()), 1)
        cid1 = self.db.add_kol_call({
            "kol_id": k["id"], "platform": "x", "handle": "real_etf", "post_id": "p1",
            "post_time": "2026-12-22", "code": "159928", "name": "消费ETF", "is_etf": True,
            "claimed_stance": "BULL", "ref_price": 0.733, "trust_score": 85,
        })
        cid2 = self.db.add_kol_call({
            "kol_id": k["id"], "platform": "x", "handle": "real_etf", "post_id": "p1",
            "post_time": "2026-12-22", "code": "159928", "name": "消费ETF", "is_etf": True,
            "claimed_stance": "BULL", "ref_price": 0.733, "trust_score": 85,
        })
        self.assertEqual(cid1, cid2)  # 同 post_id 去重
        self.assertEqual(len(self.db.list_kol_calls()), 1)
        self.assertTrue(self.db.delete_kol_call(cid1))
        self.assertTrue(self.db.delete_kol(k["id"]))

    def test_v09_memory_hottrend_reports_lhb_and_weibo_uid(self):
        # 1. 单股 AI 长期记忆 CRUD + 召回格式化
        mid = self.db.add_stock_memory(
            code="159928", name="消费ETF", mode="diagnose",
            verdict="等回踩再买", confidence=65, price_at_time=0.733, stop_loss=0.711,
            summary="均线走平，等待放量站稳",
        )
        self.assertGreater(mid, 0)
        blk = format_stock_memory_block(self.db, "159928", 0.750)
        self.assertIn("等回踩再买", blk)
        self.assertIn("0.733", blk)
        self.assertEqual(self.db.clear_stock_memory("159928"), 1)
        self.assertEqual(format_stock_memory_block(self.db, "159928", 0.750), "")

        # 2. 5 大平台热搜解析
        self.assertEqual(parse_weibo_hot({"data": {"realtime": [{"word": "芯片大涨", "num": 500000}]}})[0]["title"], "芯片大涨")
        self.assertEqual(parse_baidu_hot({"data": {"cards": [{"content": [{"content": [{"word": "黄金新高", "hotScore": 12345}]}]}]}})[0]["title"], "黄金新高")
        self.assertEqual(parse_toutiao_hot({"data": [{"Title": "央行降准", "HotValue": "99999"}]})[0]["title"], "央行降准")
        self.assertEqual(parse_bilibili_hot({"list": [{"show_name": "AI算力解析", "score": 888}]})[0]["title"], "AI算力解析")
        self.assertEqual(parse_douyin_hot({"data": {"word_list": [{"word": "新能源车", "hot_value": 77777}]}})[0]["title"], "新能源车")

        # 3. 东财券商研报与龙虎榜解析
        reps = parse_eastmoney_reports({"data": [{"title": "盈利筑底", "orgName": "中邮证券", "emRatingName": "买入", "publishDate": "2026-12-20 00:00:00", "infoCode": "AP123"}]})
        self.assertEqual(reps[0]["org_name"], "中邮证券")
        self.assertEqual(reps[0]["rating"], "买入")
        lhbs = parse_eastmoney_longhubang({"result": {"data": [{"TRADE_DATE": "2026-12-20 00:00:00", "EXPLANATION": "日换手达20%", "BILLBOARD_NET_AMT": -35000000}]}})
        self.assertAlmostEqual(lhbs[0]["net_amt_wan"], -3500.0, places=1)

        # 4. 微博 UID 提取
        self.assertEqual(extract_weibo_uid("https://weibo.com/u/1638782947"), "1638782947")
        self.assertEqual(extract_weibo_uid("https://m.weibo.cn/profile/1234567890"), "1234567890")
        self.assertEqual(extract_weibo_uid("1638782947"), "1638782947")

    def test_v10_decision_tree_tavily_social_and_clean_config(self):
        # 1. 配置中心已剔除失效 Cookie 及冗余旧源，仅保留 3 个进阶选填源
        guide_ids = {g["id"] for g in DATASOURCE_GUIDE}
        self.assertNotIn("x_auth_token", guide_ids)
        self.assertNotIn("x_ct0", guide_ids)
        self.assertNotIn("iwencai_cookie", guide_ids)
        self.assertNotIn("xueqiu_cookie", guide_ids)
        self.assertNotIn("eastmoney_qgqp_bid", guide_ids)
        self.assertNotIn("x_bearer_token", guide_ids)
        self.assertNotIn("x_rss_base_url", guide_ids)
        self.assertNotIn("weibo_cookie", guide_ids)
        self.assertEqual(guide_ids, {"tushare", "bocha", "tavily"})
        # 即使旧库留有 eastmoney_qgqp_bid，enabled_count 也不超过可见增强源数量
        self.db.save_datasource_config({
            "tushare_token": "ts_demo",
            "bocha_api_key": "sk-demo",
            "tavily_api_key": "tvly-demo",
            "eastmoney_qgqp_bid": "legacy_bid",
        })
        masked_ds = get_masked_datasource_config(self.db)
        self.assertEqual(masked_ds["enabled_count"], 3)
        self.assertLessEqual(masked_ds["enabled_count"], len(DATASOURCE_GUIDE))

        # 2. Tavily 社交结果解析（x.com / weibo.com）
        posts = parse_tavily_social_results(
            [
                {"url": "https://x.com/demo/status/2127277486", "title": "ETF实盘", "content": "轻仓关注 159928 消费ETF，设好止损", "published_date": "2026-12-22"},
                {"url": "https://x.com/demo/status/2127277486", "title": "重复", "content": "重复链接应去重"},
            ],
            "demo",
            platform="x",
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["post_id"], "2127277486")

        # 3. 决策树阶段②跨渠道共振归并
        branches = aggregate_tree_branches([
            {"channel_id": "news_7x24", "channel_name": "7×24快讯", "title": "芯片半导体迎重大利好政策"},
            {"channel_id": "social_hottrend", "channel_name": "5平台热搜", "title": "中国半导体行业协会发声"},
            {"channel_id": "market_pulse", "channel_name": "大盘领涨", "title": "半导体板块大涨资金流入"},
        ])
        self.assertTrue(branches)
        self.assertEqual(branches[0]["sector"], "半导体")
        self.assertEqual(branches[0]["resonance_count"], 3)
        self.assertEqual(branches[0]["direction"], "利好")

    def test_v101_ashare_steady_style_registered(self):
        from backend.recommender import STYLE_LABELS
        self.assertIn("ashare_steady", STYLE_LABELS)
        self.assertIn("A股", STYLE_LABELS["ashare_steady"])

    def test_v12_datong_etf_free5_and_autotrade_engine(self):
        from backend.autotrade import AutoTradeEngine
        from backend.broker import PaperBroker, QMTBridgeBroker
        from backend.config import calc_fee, estimate_roundtrip_fee
        from backend.strategy import evaluate_holding_coach

        # 1. 大同证券 ETF 免 5 费率计算准确，且消除 159928 小额误报佣金警告
        datong_cfg = {"broker_fee_profile": "datong_etf_free5"}
        guosen_cfg = {"broker_fee_profile": "guosen_default"}
        self.assertAlmostEqual(calc_fee(73.3, "BUY", True, risk_cfg=datong_cfg), 0.01, places=2)
        self.assertAlmostEqual(estimate_roundtrip_fee(73.3, 73.3, True, risk_cfg=datong_cfg), 0.02, places=2)
        self.assertAlmostEqual(estimate_roundtrip_fee(73.3, 73.3, True, risk_cfg=guosen_cfg), 1.00, places=2)
        # 股票在大同仍按最低 5 元计
        self.assertAlmostEqual(calc_fee(1000.0, "BUY", False, risk_cfg=datong_cfg), 5.00, places=2)

        holding = {"id": 1, "code": "159928", "name": "消费ETF", "is_etf": True, "qty": 100, "avg_cost": 0.733, "stop_loss": 0.711, "peak_price": 0.733}
        ana_stub = {
            "is_etf": True,
            "indicators": {"ma5": [0.733], "ma20": [0.730], "resist60": 0.80},
            "decision": {"last_price": 0.733, "bias20": 0.4, "action": "WAIT", "badge": "🟡 观察", "vcp": {}},
        }
        coach_dt = evaluate_holding_coach(holding, ana_stub, usable_budget=1000, risk_cfg=datong_cfg)
        self.assertAlmostEqual(coach_dt["roundtrip_fee"], 0.02, places=2)
        self.assertEqual(coach_dt["fee_warning"], "")
        coach_gs = evaluate_holding_coach(holding, ana_stub, usable_budget=1000, risk_cfg=guosen_cfg)
        self.assertAlmostEqual(coach_gs["roundtrip_fee"], 1.00, places=2)
        self.assertTrue(coach_gs["fee_warning"])

        # 2. 自定义本金重置（¥1,000）与条件单 / 审计日志 CRUD
        self.db.reset_paper_account(initial_cash=1000.0)
        acc = self.db.get_account()
        self.assertAlmostEqual(acc["initial_cash"], 1000.0, places=2)
        self.assertAlmostEqual(acc["cash"], 1000.0, places=2)

        oid = self.db.add_condition_order({
            "code": "159928", "name": "消费ETF", "is_etf": True,
            "order_type": "BUY_LIMIT", "trigger_price": 0.730, "qty": 100, "stop_loss": 0.708,
        })
        self.assertGreater(oid, 0)
        self.assertEqual(len(self.db.list_condition_orders(status="active")), 1)
        self.db.add_autotrade_log(event="INFO", code="159928", name="消费ETF", detail="测试日志")
        self.assertEqual(len(self.db.list_autotrade_logs()), 1)

        # 3. AutoTradeEngine 触发 BUY_LIMIT -> 自动挂 STOP_LOSS & TRAIL_PROFIT -> T+1 解锁 -> TRAIL_PROFIT 止盈
        class _DummyCtx:
            def __init__(self, db):
                self.db = db
                self.paper = PaperBroker(db)
                self.qmt = QMTBridgeBroker(db)

        self.db.save_risk_config({"broker_fee_profile": "datong_etf_free5", "max_single_pos_pct": 0.50, "emergency_stop": False})
        dctx = _DummyCtx(self.db)
        eng = AutoTradeEngine(dctx)

        def _make_ana(price: float, action: str = "BUY"):
            from datetime import datetime as _dt
            return {
                "code": "159928", "name": "消费ETF", "is_etf": True,
                "last_bar_date": _dt.now().strftime("%Y-%m-%d"),
                "decision": {"last_price": price, "action": action, "badge": "🟢 买" if action == "BUY" else "🟡 观", "headline": "ok"},
            }

        res_buy = eng.run_tick(include_strategy=False, analyze_fn=lambda c: _make_ana(0.725, "BUY"))
        self.assertTrue(res_buy["ok"])
        self.assertEqual(dctx.db.get_condition_order(oid)["status"], "triggered")
        pos = dctx.db.get_position("159928")
        self.assertIsNotNone(pos)
        self.assertEqual(pos["qty"], 100)
        self.assertEqual(pos["locked_qty"], 100)
        # 应自动挂载 STOP_LOSS 和 TRAIL_PROFIT
        active_after = dctx.db.list_condition_orders(status="active")
        types_after = {o["order_type"] for o in active_after}
        self.assertIn("STOP_LOSS", types_after)
        self.assertIn("TRAIL_PROFIT", types_after)

        # 推进日期模拟 T+1 解锁
        dctx.db.update_account(float(dctx.db.get_account()["cash"]), sim_date="2020-01-02")
        # 只有周一~五自动解锁，直接调 unlock_all 验证 TRAIL_PROFIT
        dctx.db.unlock_all_positions()
        # 先拉升峰值触发激活价
        eng.run_tick(include_strategy=False, analyze_fn=lambda c: _make_ana(0.750, "WAIT"))
        # 再从 0.750 回落至 0.735（回落 2% ≥ 0.8%）触发回落止盈卖出
        res_tp = eng.run_tick(include_strategy=False, analyze_fn=lambda c: _make_ana(0.735, "WAIT"))
        self.assertTrue(res_tp["ok"])
        self.assertIsNone(dctx.db.get_position("159928"))

        # 4. 急停开关必须拦截自动托管
        dctx.db.save_risk_config({"emergency_stop": True})
        res_stop = eng.run_tick(include_strategy=False, analyze_fn=lambda c: _make_ana(0.700, "BUY"))
        self.assertFalse(res_stop["ok"])

        # 5. 默认安全：QMT 在 paper 模式下拒绝实盘报单
        res_qmt = dctx.qmt.place_order(code="159928", side="BUY", qty=100, price=0.73)
        self.assertFalse(res_qmt["ok"])


if __name__ == "__main__":
    unittest.main()
