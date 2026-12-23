# -*- coding: utf-8 -*-
from __future__ import annotations

"""全渠道情报决策树引擎（Stock Pilot v1.0）：
  ① 多渠道采集（展示） -> ② 跨渠道汇总共振（枝干） -> ③ 4道量化筛子分析（漏斗） -> ④ 可执行结果（叶子节点）
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import re
import time
from typing import Any

from .config import calc_min_lot_cost
from .datasources import (
    HARD_RISK_TERMS,
    fetch_eastmoney_announcements,
    fetch_eastmoney_longhubang,
    fetch_tushare_basic,
    search_eastmoney_smart_tag,
)
from .db import Database
from .hottrend import fetch_social_hot_trends
from .intel_eval import check_and_consume_channel_budget, record_signal_audit
from .kol_verifier import fetch_social_via_tavily
from .market import is_stale_quote
from .news_analyzer import analyze_news_item
from .news_review import fetch_market_news, fetch_market_overview
from .recommender import _detect_market_regime


def aggregate_tree_branches(
    channel_items_for_resonance: list[dict[str, Any]],
    top_n: int = 6,
) -> list[dict[str, Any]]:
    """阶段②：按行业主题跨渠道归并共振，生成决策树枝干节点（同渠道同源去重，避免刷热度）。"""
    buckets: dict[str, dict[str, Any]] = {}
    seen_story_keys: set[tuple[str, str]] = set()
    for entry in channel_items_for_resonance:
        cid = str(entry.get("channel_id") or "")
        cname = str(entry.get("channel_name") or cid)
        title = str(entry.get("title") or "").strip()
        url = str(entry.get("url") or "").strip()
        if not title:
            continue
        norm_url = url.split("?")[0].rstrip("/").lower() if url else ""
        norm_title = re.sub(r"\s+", "", title).lower()
        story_key = (cid, norm_url or norm_title)
        is_dup = story_key in seen_story_keys
        if not is_dup:
            seen_story_keys.add(story_key)
        ana = analyze_news_item({"title": title, "summary": str(entry.get("summary") or "")})
        for imp in (ana.get("impacts") or []):
            sector = str(imp.get("sector") or "").strip()
            if not sector:
                continue
            b = buckets.setdefault(
                sector,
                {
                    "branch_id": sector,
                    "sector": sector,
                    "direction": str(imp.get("direction") or "利好"),
                    "bull_hits": 0,
                    "bear_hits": 0,
                    "repost_count": 0,
                    "channel_ids": [],
                    "channel_names": [],
                    "summary_points": [],
                    "candidate_codes": [],
                    "_seen_codes": set(),
                    "_seen_titles": set(),
                    "heat_score": 0,
                },
            )
            if is_dup:
                b["repost_count"] += 1
                continue
            if cid and cid not in b["channel_ids"]:
                b["channel_ids"].append(cid)
                b["channel_names"].append(cname)
            d = str(imp.get("direction") or "")
            if d == "利空":
                b["bear_hits"] += 1
            else:
                b["bull_hits"] += 1
            b["heat_score"] += 12 if d != "利空" else 6
            tkey = title[:24]
            if tkey not in b["_seen_titles"] and len(b["summary_points"]) < 3:
                b["_seen_titles"].add(tkey)
                b["summary_points"].append({"channel": cname, "title": title[:68], "url": url})
            for cand in (imp.get("candidates") or []):
                cd = str(cand.get("code") or "")
                if cd and cd not in b["_seen_codes"]:
                    b["_seen_codes"].add(cd)
                    b["candidate_codes"].append(
                        {"code": cd, "name": str(cand.get("name") or cd), "is_etf": bool(cand.get("is_etf"))}
                    )

    branches: list[dict[str, Any]] = []
    for b in buckets.values():
        res_cnt = len(b["channel_ids"])
        b["resonance_count"] = res_cnt
        b["heat_score"] += res_cnt * 20
        b["direction"] = "偏空" if b["bear_hits"] > b["bull_hits"] else ("利好" if b["bull_hits"] > 0 else "关注")
        b.pop("_seen_codes", None)
        b.pop("_seen_titles", None)
        branches.append(b)

    branches.sort(key=lambda x: (-x["resonance_count"], -x["heat_score"], x["sector"]))
    return branches[:top_n]


def _collect_5_channels(ctx: Any, force_refresh: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """阶段①：并行拉取 5 大信息渠道。"""
    regime = {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
    try:
        regime = _detect_market_regime(ctx.db)
    except Exception:
        pass

    def _ch_news():
        try:
            items = fetch_market_news(ctx.db, limit=15, force_refresh=force_refresh)
            hi = [{"title": x.get("title", ""), "tag": x.get("sentiment_label", "快讯"), "url": x.get("url", "")} for x in items[:5]]
            res_in = [{"channel_id": "news_7x24", "channel_name": "7×24快讯", "title": x.get("title", ""), "summary": x.get("summary", ""), "url": x.get("url", "")} for x in items]
            return {"id": "news_7x24", "name": "东财 7×24 财经快讯", "icon": "📡", "ok": bool(items), "count": len(items), "status_badge": f"{len(items)} 条", "highlights": hi}, res_in, []
        except Exception as exc:
            return {"id": "news_7x24", "name": "东财 7×24 财经快讯", "icon": "📡", "ok": False, "count": 0, "status_badge": "暂不可用", "highlights": [{"title": str(exc)[:60], "tag": "异常", "url": ""}]}, [], []

    def _ch_hottrend():
        try:
            ht = fetch_social_hot_trends(ctx.db, force_refresh=force_refresh)
            fins = ht.get("finance_topics") or []
            hi = [{"title": f"[{','.join(x.get('platforms', [])[:2])}] {x['title']}", "tag": "财经热搜", "url": x.get("url", "")} for x in fins[:5]]
            if not hi:
                all_it = [it for p in (ht.get("platforms") or []) for it in (p.get("items") or [])][:4]
                hi = [{"title": x.get("title", ""), "tag": x.get("platform_name", ""), "url": x.get("url", "")} for x in all_it]
            res_in = [{"channel_id": "social_hottrend", "channel_name": "5平台热搜", "title": x.get("title", ""), "summary": "", "url": x.get("url", "")} for x in fins]
            for p in (ht.get("platforms") or []):
                for it in (p.get("items") or [])[:12]:
                    if it.get("is_finance"):
                        res_in.append({"channel_id": "social_hottrend", "channel_name": "5平台热搜", "title": it["title"], "summary": "", "url": it.get("url", "")})
            return {"id": "social_hottrend", "name": "全网 5 平台热搜", "icon": "🔥", "ok": bool(ht.get("ok")), "count": len(fins), "status_badge": f"{ht.get('ok_platforms', 0)}/5 平台 · {len(fins)} 热词", "highlights": hi}, res_in, []
        except Exception as exc:
            return {"id": "social_hottrend", "name": "全网 5 平台热搜", "icon": "🔥", "ok": False, "count": 0, "status_badge": "暂不可用", "highlights": [{"title": str(exc)[:60], "tag": "异常", "url": ""}]}, [], []

    def _ch_social_kol():
        posts: list[dict[str, Any]] = []
        hi: list[dict[str, Any]] = []
        res_in: list[dict[str, Any]] = []
        has_tav = bool(str(ctx.db.get_datasource_config().get("tavily_api_key") or "").strip())
        budget_msg = ""
        if has_tav:
            allowed_tav, budget_msg = check_and_consume_channel_budget(ctx.db, "tavily", est_cost_cny=0.0)
            if allowed_tav:
                rx = fetch_social_via_tavily(ctx.db, "A股 ETF 实盘 操作", platform="x", limit=5, force_refresh=force_refresh)
                rw = fetch_social_via_tavily(ctx.db, "A股 热点 板块 ETF", platform="weibo", limit=5, force_refresh=force_refresh)
                for src_lbl, r in (("X", rx), ("微博", rw)):
                    for p in (r.get("posts") or [])[:3]:
                        txt = str(p.get("text") or "").strip()
                        if not txt:
                            continue
                        posts.append(p)
                        hi.append({"title": f"[{src_lbl}] {txt[:58]}", "tag": src_lbl, "url": p.get("post_url", "")})
                        res_in.append({"channel_id": "social_kol", "channel_name": "X/微博动态", "title": txt[:120], "summary": "", "url": p.get("post_url", "")})
            else:
                hi.append({"title": budget_msg, "tag": "配额降级", "url": ""})
        # 叠加本机已审计大V记录
        local_calls = ctx.db.list_kol_calls(limit=5)
        for c in local_calls:
            hi.append({"title": f"[@{c['handle']}] {c['name']}({c['code']}) · {c['trust_score']}分", "tag": "台账", "url": c.get("post_url", "")})
        cnt = len(posts) + len(local_calls)
        return {
            "id": "social_kol",
            "name": "X & 微博实盘动态",
            "icon": "🐦",
            "ok": cnt > 0 or has_tav,
            "count": cnt,
            "status_badge": f"Tavily直连 · {cnt} 条" if has_tav else f"本机台账 {len(local_calls)} 条",
            "highlights": hi[:5] or [{"title": "未配 Tavily，仅读取本机大V鉴谎台账", "tag": "提示", "url": ""}],
        }, res_in, []

    def _ch_em_screener():
        try:
            r = search_eastmoney_smart_tag(ctx.db, "股价小于10元 且 市盈率大于0小于25", page_size=8, force_refresh=force_refresh)
            items = r.get("items") or []
            hi = [{"title": f"{x['name']}({x['code']}) ¥{x['price']} PE {x.get('pe') or '--'}", "tag": f"{x['pct']:+.2f}%", "url": ""} for x in items[:5]]
            extra_cands = [{"code": x["code"], "name": x["name"], "is_etf": bool(x["is_etf"]), "from_branch": "东财妙想快筛"} for x in items[:3]]
            return {"id": "em_screener", "name": "东财妙想全市场快筛", "icon": "🔍", "ok": bool(r.get("ok")), "count": int(r.get("total") or len(items)), "status_badge": f"匹配 {r.get('total', len(items))} 只", "highlights": hi}, [], extra_cands
        except Exception as exc:
            return {"id": "em_screener", "name": "东财妙想全市场快筛", "icon": "🔍", "ok": False, "count": 0, "status_badge": "暂不可用", "highlights": [{"title": str(exc)[:60], "tag": "异常", "url": ""}]}, [], []

    def _ch_market():
        try:
            ov = fetch_market_overview(ctx.db, force_refresh=force_refresh)
            br = ov.get("breadth") or {}
            tops = ov.get("top_sectors") or []
            hi = [
                {"title": f"市场温度：{br.get('temp_label', '--')}（{br.get('temp_score', '--')}分）· 上涨{br.get('up', 0)}/下跌{br.get('down', 0)}", "tag": regime.get("label", ""), "url": ""},
            ]
            res_in = []
            for s in tops[:4]:
                hi.append({"title": f"领涨板块：{s['name']} ({s['pct']:+.2f}%) · 龙头 {s.get('leader_name', '')}", "tag": "资金流入", "url": ""})
                res_in.append({"channel_id": "market_pulse", "channel_name": "大盘领涨", "title": f"{s['name']}板块大涨 资金流入", "summary": "", "url": ""})
            return {"id": "market_pulse", "name": "大盘温度与领涨资金", "icon": "🌡️", "ok": True, "count": len(tops), "status_badge": f"{regime.get('label', '震荡')} · 上限{regime.get('max_pos_pct', 40)}%", "highlights": hi}, res_in, []
        except Exception as exc:
            return {"id": "market_pulse", "name": "大盘温度与领涨资金", "icon": "🌡️", "ok": False, "count": 0, "status_badge": "暂不可用", "highlights": [{"title": str(exc)[:60], "tag": "异常", "url": ""}]}, [], []

    with ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(lambda fn: fn(), (_ch_news, _ch_hottrend, _ch_social_kol, _ch_em_screener, _ch_market)))

    channels = [r[0] for r in results]
    res_inputs: list[dict[str, Any]] = []
    extra_cands: list[dict[str, Any]] = []
    for _, ri, ec in results:
        res_inputs.extend(ri)
        extra_cands.extend(ec)
    return channels, res_inputs, regime, extra_cands


def _apply_live_capital_to_tree(ctx: Any, tree_data: dict[str, Any]) -> dict[str, Any]:
    """根据当前最新账户现金/持仓重算资金约束、筛子状态、叶子节点与摘要（热缓存命中也必执行，修复 C19）。"""
    risk_cfg = ctx.db.get_risk_config()
    real_acc = ctx.db.get_real_account()
    raw_cash = real_acc.get("cash")
    if raw_cash is not None:
        real_cash = max(0.0, float(raw_cash))
    else:
        real_cash = max(0.0, float(risk_cfg.get("usable_budget") or 0.0))
    open_real = [h for h in ctx.db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
    holdings_mv = sum(float(h["qty"]) * float(h["avg_cost"]) for h in open_real)
    total_assets = max(real_cash + holdings_mv, float(real_acc.get("deposited_capital") or 0.0))
    regime = tree_data.get("market_regime") or {"mode": "caution", "label": "震荡轻仓", "max_pos_pct": 40}
    max_pos_pct = float(regime.get("max_pos_pct", 40) or 40)
    deployable_cash = round(min(real_cash, max(0.0, total_assets * max_pos_pct / 100.0 - holdings_mv)), 2)

    recomputed: list[dict[str, Any]] = []
    for raw_item in (tree_data.get("analyzed") or []):
        item = dict(raw_item)
        price = float(item.get("last_price") or 0.0)
        etf = bool(item.get("is_etf"))
        item_stale = bool(item.get("is_stale")) or is_stale_quote(item)
        if price <= 0 or item_stale:
            item["suggested_qty"] = 0
            if item.get("leaf_bucket") == "actionable":
                item["leaf_bucket"] = "watch"
            if item_stale and not item.get("why"):
                item["why"] = "行情已过期或不可用，待刷新有效行情后再核对。"
            recomputed.append(item)
            continue
        lot_cost = calc_min_lot_cost(price, etf, risk_cfg=risk_cfg)
        old_filters = [dict(f) for f in (item.get("filters") or [])]
        by_key = {f.get("key"): f for f in old_filters}

        if real_cash <= 0:
            f_budget = {"key": "budget", "label": "资金", "status": "fail", "detail": "可用现金为 ¥0，无法新开仓"}
        elif lot_cost > real_cash:
            f_budget = {"key": "budget", "label": "资金", "status": "fail", "detail": f"1手¥{lot_cost:.0f} > 可用¥{real_cash:.0f}"}
        elif lot_cost > deployable_cash:
            f_budget = {"key": "budget", "label": "资金", "status": "warn", "detail": f"1手¥{lot_cost:.0f} > 今日新增额度¥{deployable_cash:.0f}"}
        else:
            f_budget = {"key": "budget", "label": "资金", "status": "pass", "detail": f"买得起(1手¥{lot_cost:.0f})"}

        f_gate = by_key.get("gate") or {"key": "gate", "label": "三关", "status": "warn", "detail": "观望"}
        f_risk = by_key.get("risk") or {"key": "risk", "label": "排雷", "status": "warn", "detail": "未完成核验"}
        f_res = by_key.get("resonance") or {"key": "resonance", "label": "共振", "status": "warn", "detail": "1 渠道印证"}

        sl = float(item.get("stop_loss") or 0.0)
        tp = float(item.get("target_price") or 0.0)
        headline = str(item.get("headline") or "")
        if f_risk["status"] == "fail" or f_gate["status"] == "fail" or f_budget["status"] == "fail":
            leaf_bucket = "blocked"
            reasons = [f["detail"] for f in (f_risk, f_gate, f_budget) if f["status"] == "fail"]
            why = "拦截：" + "；".join(reasons[:2])
        elif f_gate["status"] == "pass" and f_budget["status"] == "pass" and f_risk["status"] == "pass":
            leaf_bucket = "actionable"
            why = f"符合当前规则待核对！止损 ¥{sl}，小目标 ¥{tp}"
        else:
            leaf_bucket = "watch"
            if f_risk["status"] == "warn":
                why = f_risk["detail"]
            elif f_budget["status"] == "warn":
                why = f_budget["detail"]
            else:
                why = headline or "等绿灯回踩再看"

        suggested_qty = 0
        if real_cash > 0 and deployable_cash >= lot_cost > 0:
            suggested_qty = max(1, int(deployable_cash // lot_cost)) * 100

        item["min_lot_cost"] = lot_cost
        item["suggested_qty"] = suggested_qty
        item["filters"] = [f_budget, f_gate, f_risk, f_res]
        item["leaf_bucket"] = leaf_bucket
        item["why"] = why
        recomputed.append(item)

    pass_budget = sum(1 for x in recomputed if any(f["key"] == "budget" and f["status"] != "fail" for f in x.get("filters") or []))
    pass_3gate = sum(1 for x in recomputed if any(f["key"] == "gate" and f["status"] == "pass" for f in x.get("filters") or []))
    pass_risk = sum(1 for x in recomputed if any(f["key"] == "risk" and f["status"] == "pass" for f in x.get("filters") or []))
    leaves = {
        "actionable": [x for x in recomputed if x.get("leaf_bucket") == "actionable"],
        "watch": [x for x in recomputed if x.get("leaf_bucket") == "watch"],
        "blocked": [x for x in recomputed if x.get("leaf_bucket") == "blocked"],
    }
    branches = tree_data.get("branches") or []
    top_sector = branches[0]["sector"] if branches else "暂无明显主线"
    exec_sum = (
        f"当前大盘「{regime.get('label', '震荡')}」（仓位上限 {max_pos_pct:.0f}%，你可用现金 ¥{real_cash:,.0f} / 今日可新增 ¥{deployable_cash:,.0f}）。"
        f"多渠道共振最强方向：【{top_sector}】。"
        f"共体检 {len(recomputed)} 只候选标的 → 🟢 符合规则待核对 {len(leaves['actionable'])} 只 ｜ 🟡 观察 {len(leaves['watch'])} 只 ｜ 🔴 拦截 {len(leaves['blocked'])} 只。"
    )
    out = dict(tree_data)
    out["capital"] = {
        "real_cash": round(real_cash, 2),
        "total_assets": round(total_assets, 2),
        "holdings_mv": round(holdings_mv, 2),
        "max_pos_pct": max_pos_pct,
        "deployable_cash": deployable_cash,
    }
    out["executive_summary"] = exec_sum
    out["funnel"] = {
        "total_candidates": len(recomputed),
        "pass_budget": pass_budget,
        "pass_3gate": pass_3gate,
        "pass_risk": pass_risk,
        "final_actionable": len(leaves["actionable"]),
    }
    out["analyzed"] = recomputed
    out["leaves"] = leaves
    return out


def build_decision_tree(ctx: Any, force_refresh: bool = False) -> dict[str, Any]:
    """构建完整的 4 阶段「情报 ➔ 汇总 ➔ 分析 ➔ 结果」决策树（热缓存命中也实时重算账户资金）。"""
    ck = "decision_tree:v1"
    if not force_refresh:
        hit = ctx.db.get_kline_cache(ck)
        if hit and (time.time() - hit[1] < 180):
            return _apply_live_capital_to_tree(ctx, hit[0])

    # 阶段 ①：5 渠道并行展示
    channels, res_inputs, regime, extra_cands = _collect_5_channels(ctx, force_refresh=force_refresh)

    # 阶段 ②：跨渠道共振汇总枝干
    branches = aggregate_tree_branches(res_inputs, top_n=6)

    # 准备用户真实资金状态（严格区分 0 现金与未配置，绝不用 0 回退预算）
    risk_cfg = ctx.db.get_risk_config()
    real_acc = ctx.db.get_real_account()
    raw_cash = real_acc.get("cash")
    if raw_cash is not None:
        real_cash = max(0.0, float(raw_cash))
    else:
        real_cash = max(0.0, float(risk_cfg.get("usable_budget") or 0.0))
    open_real = [h for h in ctx.db.list_holdings(status="open") if h.get("account_type", "real") == "real"]
    holdings_mv = sum(float(h["qty"]) * float(h["avg_cost"]) for h in open_real)
    total_assets = max(real_cash + holdings_mv, float(real_acc.get("deposited_capital") or 0.0))
    max_pos_pct = float(regime.get("max_pos_pct", 40) or 40)
    deployable_cash = round(min(real_cash, max(0.0, total_assets * max_pos_pct / 100.0 - holdings_mv)), 2)

    # 汇总阶段 ③ 候选标的（优先各共振枝干的 ETF/龙头 + 东财快筛低价稳健）
    cand_map: dict[str, dict[str, Any]] = {}
    for b in branches:
        for cc in (b.get("candidate_codes") or [])[:2]:
            cd = cc["code"]
            if cd not in cand_map:
                cand_map[cd] = {
                    "code": cd,
                    "name": cc["name"],
                    "is_etf": bool(cc["is_etf"]),
                    "source_branches": [b["sector"]],
                    "resonance_count": int(b["resonance_count"]),
                }
            elif b["sector"] not in cand_map[cd]["source_branches"]:
                cand_map[cd]["source_branches"].append(b["sector"])
                cand_map[cd]["resonance_count"] = max(cand_map[cd]["resonance_count"], int(b["resonance_count"]))
    for ec in extra_cands:
        cd = ec["code"]
        if cd not in cand_map and len(cand_map) < 10:
            cand_map[cd] = {
                "code": cd,
                "name": ec["name"],
                "is_etf": bool(ec["is_etf"]),
                "source_branches": [ec.get("from_branch", "东财妙想快筛")],
                "resonance_count": 1,
            }
    cand_list = list(cand_map.values())[:10]

    # 阶段 ③：4 道量化筛子并行体检
    def _eval_cand(cinfo: dict[str, Any]) -> dict[str, Any]:
        c = cinfo["code"]
        etf = bool(cinfo["is_etf"])
        try:
            ana = ctx.analyze_symbol(c, period="1d", force_refresh=False)
            dec = ana["decision"]
            plan = dec.get("plan") or {}
            nm_raw = str(ana.get("name") or "").strip()
            name = nm_raw if (nm_raw and nm_raw != c) else cinfo["name"]
            etf = bool(ana.get("is_etf", etf))
            price = float(dec.get("last_price") or 0.0)
            pct = float(dec.get("last_pct") or 0.0)
            bias20 = float(dec.get("bias20") or 0.0)
            action = str(dec.get("action") or "WAIT")
            badge = str(dec.get("badge") or "🟡 观望")
            headline = str(dec.get("headline") or "")
            sl = float(plan.get("stop_loss") or round(price * 0.97, 3 if etf else 2))
            tp = float(plan.get("target_price") or round(price * 1.02, 3 if etf else 2))
        except Exception:
            return {
                **cinfo,
                "last_price": 0.0,
                "last_pct": 0.0,
                "min_lot_cost": 0.0,
                "action": "WAIT",
                "badge": "⚪ 行情暂缺",
                "leaf_bucket": "watch",
                "is_stale": True,
                "quote_quality": "unavailable",
                "why": "暂未拉取到实时日 K，请点看图重试。",
                "filters": [],
                "stop_loss": 0.0,
                "target_price": 0.0,
                "suggested_qty": 0,
            }

        quote_stale = is_stale_quote(ana) or price <= 0

        hard_hits: list[str] = []
        missing_risk_sources: list[str] = []
        if not etf:
            try:
                anns = fetch_eastmoney_announcements(ctx.db, c, limit=3, raise_on_error=True)
                ann_txt = " ".join(str(a.get("title") or "") for a in anns)
                for kw in HARD_RISK_TERMS:
                    if kw in ann_txt:
                        hard_hits.append(kw)
            except Exception:
                missing_risk_sources.append("公告")
            try:
                ts_b = fetch_tushare_basic(ctx.db, c)
                if ts_b and ts_b.get("risk_flag"):
                    hard_hits.append("亏损股(PE<0)")
            except Exception:
                missing_risk_sources.append("基本面估值")
            try:
                lhbs = fetch_eastmoney_longhubang(ctx.db, c, limit=2, raise_on_error=True)
                for lb in lhbs:
                    if float(lb.get("net_amt_wan") or 0.0) <= -3000.0:
                        hard_hits.append(f"龙虎榜大额净卖出{abs(float(lb['net_amt_wan'])):.0f}万")
                        break
            except Exception:
                missing_risk_sources.append("龙虎榜")
            if "ST" in name.upper() or "退" in name:
                hard_hits.insert(0, "ST/退市风险")
        elif any(k in name for k in ("退市", "清算")):
            hard_hits.append("ETF清算风险")

        lot_cost = calc_min_lot_cost(price, etf, risk_cfg=risk_cfg) if price > 0 else 0.0
        # 4 道筛子
        if real_cash <= 0:
            f_budget = {"key": "budget", "label": "资金", "status": "fail", "detail": "可用现金为 ¥0，无法新开仓"}
        elif lot_cost > real_cash:
            f_budget = {"key": "budget", "label": "资金", "status": "fail", "detail": f"1手¥{lot_cost:.0f} > 可用¥{real_cash:.0f}"}
        elif lot_cost > deployable_cash:
            f_budget = {"key": "budget", "label": "资金", "status": "warn", "detail": f"1手¥{lot_cost:.0f} > 今日新增额度¥{deployable_cash:.0f}"}
        else:
            f_budget = {"key": "budget", "label": "资金", "status": "pass", "detail": f"买得起(1手¥{lot_cost:.0f})"}

        if quote_stale:
            f_gate = {"key": "gate", "label": "三关", "status": "warn", "detail": "行情为旧缓存/过期，暂不可作为可执行信号"}
        elif action == "FORBID":
            f_gate = {"key": "gate", "label": "三关", "status": "fail", "detail": headline or "触发红灯禁入"}
        elif action == "BUY":
            f_gate = {"key": "gate", "label": "三关", "status": "pass", "detail": "绿灯未追高"}
        else:
            f_gate = {"key": "gate", "label": "三关", "status": "warn", "detail": f"观望等待(BIAS20 {bias20:+.1f}%)"}

        if hard_hits:
            f_risk = {"key": "risk", "label": "排雷", "status": "fail", "detail": f"命中:{'、'.join(hard_hits[:2])}"}
        elif missing_risk_sources:
            f_risk = {"key": "risk", "label": "排雷", "status": "warn", "detail": f"未完成核验（{'/'.join(missing_risk_sources)}拉取失败）"}
        else:
            f_risk = {"key": "risk", "label": "排雷", "status": "pass", "detail": "已核验来源未命中已配置风险项"}

        res_n = int(cinfo.get("resonance_count") or 1)
        f_res = {
            "key": "resonance",
            "label": "共振",
            "status": "pass" if res_n >= 2 else "warn",
            "detail": f"{res_n} 渠道印证",
        }

        # 阶段 ④：收敛叶子节点（必须 资金/三关/排雷 全部 pass 且行情有效才可进入 actionable）
        if f_risk["status"] == "fail" or f_gate["status"] == "fail" or f_budget["status"] == "fail":
            leaf_bucket = "blocked"
            reasons = [f["detail"] for f in (f_risk, f_gate, f_budget) if f["status"] == "fail"]
            why = "拦截：" + "；".join(reasons[:2])
        elif quote_stale:
            leaf_bucket = "watch"
            why = "行情已过期或不可用，待刷新有效行情后再核对。"
        elif f_gate["status"] == "pass" and f_budget["status"] == "pass" and f_risk["status"] == "pass":
            leaf_bucket = "actionable"
            why = f"符合当前规则待核对！止损 ¥{sl}，小目标 ¥{tp}"
        else:
            leaf_bucket = "watch"
            if f_risk["status"] == "warn":
                why = f_risk["detail"]
            elif f_budget["status"] == "warn":
                why = f_budget["detail"]
            else:
                why = headline or "等绿灯回踩再看"

        suggested_qty = 0
        if (not quote_stale) and real_cash > 0 and deployable_cash >= lot_cost > 0:
            suggested_qty = max(1, int(deployable_cash // lot_cost)) * 100

        return {
            **cinfo,
            "name": name,
            "is_etf": etf,
            "is_stale": bool(quote_stale),
            "quote_quality": "stale" if quote_stale else str(ana.get("quote_quality") or "fresh"),
            "last_price": round(price, 3 if etf else 2),
            "last_pct": round(pct, 2),
            "bias20": round(bias20, 2),
            "min_lot_cost": lot_cost,
            "action": action,
            "badge": badge,
            "stop_loss": sl,
            "target_price": tp,
            "suggested_qty": suggested_qty,
            "filters": [f_budget, f_gate, f_risk, f_res],
            "leaf_bucket": leaf_bucket,
            "why": why,
        }

    with ThreadPoolExecutor(max_workers=5) as ex:
        analyzed = list(ex.map(_eval_cand, cand_list))

    # 漏斗统计
    pass_budget = sum(1 for x in analyzed if any(f["key"] == "budget" and f["status"] != "fail" for f in x["filters"]))
    pass_3gate = sum(1 for x in analyzed if any(f["key"] == "gate" and f["status"] == "pass" for f in x["filters"]))
    pass_risk = sum(1 for x in analyzed if any(f["key"] == "risk" and f["status"] == "pass" for f in x["filters"]))

    leaves = {
        "actionable": [x for x in analyzed if x["leaf_bucket"] == "actionable"],
        "watch": [x for x in analyzed if x["leaf_bucket"] == "watch"],
        "blocked": [x for x in analyzed if x["leaf_bucket"] == "blocked"],
    }

    top_sector = branches[0]["sector"] if branches else "暂无明显主线"
    exec_sum = (
        f"当前大盘「{regime.get('label', '震荡')}」（仓位上限 {max_pos_pct:.0f}%，你可用现金 ¥{real_cash:,.0f} / 今日可新增 ¥{deployable_cash:,.0f}）。"
        f"多渠道共振最强方向：【{top_sector}】。"
        f"共体检 {len(analyzed)} 只候选标的 → 🟢 可执行 {len(leaves['actionable'])} 只 ｜ 🟡 观察 {len(leaves['watch'])} 只 ｜ 🔴 拦截 {len(leaves['blocked'])} 只。"
    )

    out = {
        "ok": True,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market_regime": regime,
        "capital": {
            "real_cash": round(real_cash, 2),
            "total_assets": round(total_assets, 2),
            "holdings_mv": round(holdings_mv, 2),
            "max_pos_pct": max_pos_pct,
            "deployable_cash": deployable_cash,
        },
        "executive_summary": exec_sum,
        "channels": channels,
        "branches": branches,
        "funnel": {
            "total_candidates": len(analyzed),
            "pass_budget": pass_budget,
            "pass_3gate": pass_3gate,
            "pass_risk": pass_risk,
            "final_actionable": len(leaves["actionable"]),
        },
        "analyzed": analyzed,
        "leaves": leaves,
    }
    # 静默记录每次决策树分析的信号审计（含被拦截项），便于 v1.5 A/B/C 情报归因对比
    try:
        branch_ch_map = {str(b.get("sector") or ""): set(b.get("channel_ids") or []) for b in branches}
        for x in analyzed:
            chs: set[str] = set()
            for br in (x.get("source_branches") or []):
                chs.update(branch_ch_map.get(br, set()))
            if "social_kol" in chs:
                cgroup = "tech_news_x"
            elif "news_7x24" in chs or "social_hottrend" in chs:
                cgroup = "tech_news"
            else:
                cgroup = "tech_only"
            record_signal_audit(
                ctx.db,
                code=x["code"],
                name=x.get("name") or x["code"],
                is_etf=bool(x.get("is_etf")),
                direction="BULL",
                entry_price=float(x.get("last_price") or 0.0),
                channel_group=cgroup,
                decision_status=str(x.get("leaf_bucket") or "watch"),
                block_reason=str(x.get("why") or "") if x.get("leaf_bucket") != "actionable" else "",
                meta={"resonance_count": x.get("resonance_count", 1), "branches": x.get("source_branches", [])},
            )
    except Exception:
        pass

    ctx.db.set_kline_cache(ck, out)
    return out
