# -*- coding: utf-8 -*-
from __future__ import annotations

"""提示词工作台全市场 / 指定个股执行引擎 v4.2.0。

彻底解决旧版「只从本地 5 只规则池抽样」和「严格 JSON 回显导致长分析提示词必失败」问题：
  - single_stock（如机构投资分析 / 缠论 / 长线价值专用）：要求用户输入/选择具体股票标的，采集该股 K 线技术 + 财务估值 + 公告/研报/新闻
  - market_pick（全市场选股）：并发采集全市场指数、广度、资金主线、热股/成交额/龙虎榜/ETF 候选池与快讯，模型返回 Markdown + 可选末尾 JSON picks，两级容错提取并自动写入 prompt_stock_picks
  - market_analysis（全市场研判）：并发采集全市场全景数据，模型直接输出结构清晰、小白易懂的 Markdown 报告
"""

from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
from typing import Any
from uuid import uuid4

from . import calendar_cn as cal, llm, selection_library as lib, selection_pool as pool
from .config import normalize_code
from .datasources import fetch_enriched_stock_intel
from .fund_flow import get_fund_flow_overview
from .hot_center import fetch_concept_events, fetch_hot_stocks_cn
from .lhb import fetch_lhb_daily
from .market import fetch_batch_quotes, search_symbols
from .news_review import fetch_hot_stocks, fetch_market_news, fetch_market_overview

STUDIO_JOBS = "selection:studio_jobs"
KEEP_JOBS = 30
LEASE_SEC = 240.0

DEFAULT_ETF_UNIVERSE = [
    ("510300", "沪深300ETF"),
    ("510500", "中证500ETF"),
    ("159915", "创业板ETF"),
    ("513100", "纳指ETF"),
    ("513050", "中概互联网ETF"),
    ("513180", "恒生科技指数ETF"),
    ("513330", "恒生互联网ETF"),
    ("518880", "黄金ETF"),
    ("512800", "银行ETF"),
    ("512880", "证券ETF"),
    ("515030", "新能源车ETF"),
    ("512480", "半导体ETF"),
]

_SINGLE_SYS = """你是 Stock Pilot 的专业 A 股投研教练。
请严格基于下方提供的「实时/最新真实个股数据与情报」执行用户的提示词分析要求，用结构清晰、小白也能看懂的中文 Markdown 输出完整报告。
硬性约束：
1. 只能引用已提供的数据；未提供的历史财报、逐笔委托、机构底牌等必须明确写「待核」，绝不编造数字。
2. 禁止承诺收益或保证上涨，最后附一句简短风险提示（不构成投资建议）。
3. 重点突出结论、核心依据、技术位置（支撑/压力/均线/指标）和风控要点，排版清晰、分点简洁。"""

_MARKET_ANALYSIS_SYS = """你是 Stock Pilot 的 A 股市场研判教练。
请严格基于下方提供的「全市场实时全景数据」执行用户的提示词分析要求，用结构清晰、小白也能看懂的中文 Markdown 输出完整报告。
硬性约束：
1. 只能引用已提供的指数、涨跌家数、资金流向、热点题材、热股和快讯；未提供的数据明确标注「待核」，绝不编造。
2. 禁止承诺收益，最后附一句简短风险提示（不构成投资建议）。
3. 结论先行，分点列出市场强弱、主线方向、风险回避与下一步观察信号。"""

_MARKET_PICK_SYS = """你是 Stock Pilot 的 A 股全市场量化研究与选股教练。
请严格基于下方提供的「全市场实时全景数据与活跃候选池」执行用户的提示词选股逻辑：
1. 先用结构清晰、精炼聚焦（控制在 800～1500 字内）、小白能看懂的中文 Markdown 输出筛选逻辑、市场环境判断、入选标的逐只解析与风险提示（不编造未提供的数据，缺失项写「待核」）。
2. 在回答的**最末尾**务必完整附带一个 ```json 代码块，只放入真正入选推荐的标的（最多 5 只，绝不放入被排除或跌停回避的标的；若当前市场极弱无合格标的允许空数组 []）：
```json
{"picks":[{"code":"600519","name":"贵州茅台","reason":"一句话核心入选逻辑","risk":"主要风险点"}]}
```
硬性约束：禁止承诺收益，不构成投资建议。"""


def _safe(fn, default):
    try:
        res = fn()
        return default if res is None else res
    except Exception:
        return default


def _replace_symbol_placeholder(guide: str, name: str, code: str) -> str:
    target = f"{name}（{code}）"
    out = str(guide or "")
    for pat in (r"【股票代码/名称】", r"\[股票代码/名称\]", r"【股票名称/代码】", r"\[股票名称/代码\]", r"【股票代码】", r"\[股票代码\]", r"【目标股票】"):
        out = re.sub(pat, target, out)
    return out


def _resolve_prompt(db, key: str) -> dict[str, Any]:
    k = str(key or "").strip()
    if not k:
        raise ValueError("请选择有效的提示词")
    if k == "synthesis":
        from . import selection_synthesis as synth
        return dict(
            key="synthesis",
            label="AI 综合研判",
            kind="analysis",
            category="综合研判",
            group="multi",
            style="",
            scope="market_analysis",
            requires_symbol=False,
            purpose="综合当前市场环境与候选池输出研判",
            guide=synth.PROMPT,
        )
    if k.startswith("custom_"):
        row = db.get_custom_prompt(k)
        if not row:
            raise ValueError("未找到该自定义提示词")
        return lib.enrich_custom_prompt(row)
    if k.startswith("text_"):
        for item in lib.originals():
            if item["key"] == k:
                return item
        raise ValueError("未找到该预装提示词")
    # 规则组回退
    cfg = pool.settings(db)
    from . import selection_prompts as sp
    for item in sp.catalog(cfg):
        if item["key"] == k:
            is_pick = item["kind"] == "pick"
            return dict(
                item,
                category=dict(lib.GROUP_LABELS).get(k, item["label"]),
                scope="market_pick" if is_pick else "market_analysis",
                requires_symbol=False,
            )
    raise ValueError("未找到该提示词")


def _resolve_symbol(db, raw_symbol: str) -> tuple[str, str]:
    s = str(raw_symbol or "").strip()
    if not s:
        raise ValueError("该提示词为个股深度分析，请先输入或选择一只股票代码/名称")
    m = re.search(r"(\d{6})", s)
    if m:
        code = normalize_code(m.group(1))
        wl = db.get_watchlist_item(code)
        name = str((wl or {}).get("name") or "").strip()
        if not name or name == code:
            ck = db.get_kline_cache(f"{code}:1d:240")
            ck_name = str((ck[0] or {}).get("name") or "").strip() if (ck and isinstance(ck[0], dict)) else ""
            if ck_name and ck_name != code:
                name = ck_name
        return code, (name or code)
    # 尝试按中文名称匹配自选或搜索接口
    for w in db.list_watchlist():
        if s in str(w.get("name") or ""):
            return normalize_code(w["code"]), str(w["name"])
    hits = _safe(lambda: search_symbols(s), [])
    if hits:
        first = hits[0]
        return normalize_code(first["code"]), str(first.get("name") or first["code"])
    raise ValueError(f"未能识别标的「{s}」，请输入 6 位 A 股/ETF 代码（如 000831、600519、510300）")


def _collect_single_stock(ctx, code: str, name_hint: str) -> tuple[str, dict[str, Any], str]:
    ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
    name = str(ana.get("name") or name_hint or code)
    intel = _safe(lambda: fetch_enriched_stock_intel(ctx.db, code, name, limit=6), {})
    dec = ana.get("decision") or {}
    ks = ana.get("kline_studio") or {}
    cs = ks.get("current_state") or {}
    con = ks.get("consensus") or {}
    ind = ana.get("indicators") or {}
    chan = ana.get("chanlun") or {}
    qf = ana.get("quote_freshness") or {}

    def _last(arr):
        if isinstance(arr, list) and arr:
            for v in reversed(arr):
                if v is not None:
                    return v
        return None

    lines = [
        f"## 标的基本信息",
        f"- 名称/代码：{name}（{code}）｜类型：{'ETF' if ana.get('is_etf') else 'A股'}",
        f"- 最新价：¥{dec.get('last_price', '--')}｜涨跌幅：{dec.get('last_pct', '--')}%｜近5日：{dec.get('pct_5d', '--')}%｜报价状态：{qf.get('label', '未知')}（{ana.get('market_time') or ana.get('last_bar_date') or '--'}）",
        f"- 系统信号：{dec.get('badge', '--')}｜趋势：{dec.get('trend', '--')}｜结论：{dec.get('headline', '--')}",
        f"- K线状态：{cs.get('label', '--')} — {cs.get('reason', '')}（{cs.get('action_hint', '')}）",
        "",
        "## 技术指标快照（日K，近240根）",
        f"- MA5={_last(ind.get('ma5'))}, MA10={_last(ind.get('ma10'))}, MA20={_last(ind.get('ma20'))}, MA60={_last(ind.get('ma60'))}",
        f"- RSI14={_last(ind.get('rsi14'))}, ATR14={_last(ind.get('atr14'))}, VWAP20={_last(ind.get('vwap20'))}",
    ]
    if isinstance(ind.get("boll"), dict):
        lines.append(f"- BOLL：上轨 {_last(ind['boll'].get('upper'))} / 中轨 {_last(ind['boll'].get('mid'))} / 下轨 {_last(ind['boll'].get('lower'))}")
    if isinstance(ind.get("macd"), dict):
        lines.append(f"- MACD：DIF {_last(ind['macd'].get('dif'))} / DEA {_last(ind['macd'].get('dea'))} / HIST {_last(ind['macd'].get('hist'))}")
    if isinstance(ind.get("kdj"), dict):
        lines.append(f"- KDJ：K {_last(ind['kdj'].get('k'))} / D {_last(ind['kdj'].get('d'))} / J {_last(ind['kdj'].get('j'))}")
    lines.append(f"- 8项指标共振：{con.get('verdict', '--')}（多{con.get('bull', 0)}/中{con.get('neutral', 0)}/空{con.get('bear', 0)}）")
    if con.get("items"):
        lines.append("- 明细：" + "；".join(f"{x.get('name')}={x.get('value_text')}({x.get('state')})" for x in con["items"]))
    pens = chan.get("pens") or []
    centers = chan.get("centers") or []
    if pens or centers:
        lines.append(f"- 缠论结构：笔数 {len(pens)}，中枢 {len(centers)} 个" + (f"，最新中枢 [{centers[-1].get('zd')}, {centers[-1].get('zg')}]" if centers else ""))
    markers = ks.get("state_markers") or []
    if markers:
        lines.append("- 近期买卖/预警标记：" + "；".join(f"{m.get('time')} {m.get('label')}({m.get('price')})" for m in markers[-5:]))

    lines.append("")
    lines.append("## 基本面与估值情报")
    funda = intel.get("fundamentals")
    if isinstance(funda, dict):
        lines.append(f"- PE(TTM)={funda.get('pe_ttm', '--')}，PB={funda.get('pb', '--')}，股息率={funda.get('dv_ttm', '--')}%，总市值={funda.get('total_mv_yi', '--')}亿，换手率={funda.get('turnover_rate', '--')}%，标签={','.join(funda.get('tags') or [])}")
    else:
        lines.append("- 估值数据（PE/PB/市值）：当前未获取或为ETF，标注待核")
    fina = intel.get("fina_info")
    if isinstance(fina, dict):
        lines.append(f"- 财务指标（{fina.get('end_date', '')}）：ROE={fina.get('roe', '--')}%，净利同比={fina.get('netprofit_yoy', '--')}%，资产负债率={fina.get('debt_to_assets', '--')}%")
    mf = intel.get("moneyflow_info")
    if isinstance(mf, dict):
        lines.append(f"- 主力资金（截至 {mf.get('latest_date', '')}）：1日净流入={mf.get('net_1d_wan', '--')}万，5日净流入={mf.get('net_5d_wan', '--')}万")
    fl = intel.get("float_info")
    if isinstance(fl, dict) and fl.get("count", 0) > 0:
        lines.append(f"- 限售解禁预警：未来60天有 {fl['count']} 笔解禁")
    if intel.get("hard_risk_hits") or intel.get("risk_alerts"):
        lines.append(f"- 排雷命中：硬雷={','.join(intel.get('hard_risk_hits') or []) or '无'}；提示={','.join(intel.get('risk_alerts') or []) or '无'}")

    anns = intel.get("announcements") or []
    if anns:
        lines.append("\n## 官方公告（最近）")
        for a in anns[:5]:
            lines.append(f"- [{a.get('date', '')}] {a.get('title', '')}")
    reps = intel.get("reports") or []
    if reps:
        lines.append("\n## 券商研报（最近）")
        for r in reps[:4]:
            lines.append(f"- [{r.get('publish_date', '')} · {r.get('org_name', '')} · {r.get('rating', '')}] {r.get('title', '')}")
    lhbs = intel.get("longhubang") or []
    if lhbs:
        lines.append("\n## 近10日龙虎榜")
        for l in lhbs[:3]:
            lines.append(f"- {l.get('trade_date', '')}：净额 {l.get('net_amt_wan', 0)} 万（{l.get('explanation', '')}）")
    news = intel.get("base_news") or []
    if news:
        lines.append("\n## 近期相关新闻")
        for n in news[:5]:
            lines.append(f"- [{n.get('date', '')[:10]}] {n.get('title', '')}")

    pool_map = {code: dict(code=code, name=name, price=float(dec.get("last_price") or 0.0), pct=dec.get("last_pct"), source_tag="指定标的")}
    summary = f"{name}({code}) 日K指标 + 估值财务 + {len(anns)} 条公告 + {len(reps)} 篇研报 + {len(news)} 条新闻"
    return "\n".join(lines), pool_map, summary


def _collect_market_wide(ctx, prompt: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]], str]:
    style = str(prompt.get("style") or "")
    is_etf_prompt = (style == "etf" or prompt.get("group") == "etf")

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_ov = ex.submit(_safe, lambda: fetch_market_overview(ctx.db, force_refresh=False), {})
        f_ff = ex.submit(_safe, lambda: get_fund_flow_overview(ctx.db, refresh=False), {})
        f_hot_cn = ex.submit(_safe, lambda: fetch_hot_stocks_cn(limit=15, refresh=False), {})
        f_em_rank = ex.submit(_safe, lambda: fetch_hot_stocks(ctx.db, mode="rank", force_refresh=False), {})
        f_em_amt = ex.submit(_safe, lambda: fetch_hot_stocks(ctx.db, mode="amount", force_refresh=False), {})
        f_lhb = ex.submit(_safe, lambda: fetch_lhb_daily(refresh=False), {})
        f_themes = ex.submit(_safe, lambda: fetch_concept_events(refresh=False), {})
        f_news = ex.submit(_safe, lambda: fetch_market_news(ctx.db, limit=10, force_refresh=False), [])

        ov = f_ov.result() or {}
        ff = f_ff.result() or {}
        hot_cn = f_hot_cn.result() or {}
        em_rank = f_em_rank.result() or {}
        em_amt = f_em_amt.result() or {}
        lhb = f_lhb.result() or {}
        themes = f_themes.result() or {}
        news = f_news.result() or []

    # 构建覆盖全市场的多源候选池（25-35 只活跃/热股/成交额/龙虎榜/ETF）
    pool_map: dict[str, dict[str, Any]] = {}

    def _add(code: Any, name: Any, price: Any = 0.0, pct: Any = None, tag: str = "", extra: str = ""):
        c = str(code or "").strip()
        if not re.fullmatch(r"\d{6}", c):
            return
        nm = str(name or c).strip()
        try:
            p = float(price or 0.0)
        except (TypeError, ValueError):
            p = 0.0
        if c in pool_map:
            if tag and tag not in pool_map[c]["tags"]:
                pool_map[c]["tags"].append(tag)
            if pool_map[c]["price"] <= 0 and p > 0:
                pool_map[c]["price"] = p
            if extra and extra not in pool_map[c]["extra"]:
                pool_map[c]["extra"] = (pool_map[c]["extra"] + "；" + extra).strip("；")
            return
        pool_map[c] = dict(code=c, name=nm, price=p, pct=pct, tags=[tag] if tag else [], extra=extra)

    if is_etf_prompt:
        etf_codes = [c for c, _ in DEFAULT_ETF_UNIVERSE]
        sids = [f"{'1' if c.startswith(('5', '6', '9')) else '0'}.{c}" for c in etf_codes]
        qm = _safe(lambda: fetch_batch_quotes(sids, timeout=5), {})
        for c, fallback_nm in DEFAULT_ETF_UNIVERSE:
            q = qm.get(c) or {}
            _add(c, q.get("name") or fallback_nm, q.get("price") or 0.0, q.get("pct"), "主流/跨境ETF")
    else:
        for it in (hot_cn.get("items") or [])[:12]:
            _add(it.get("code"), it.get("name"), it.get("price"), it.get("change_pct") or it.get("pct"), "同花顺热股", str(it.get("tag") or ""))
        for it in (em_rank.get("items") or [])[:10]:
            _add(it.get("code"), it.get("name"), it.get("price"), it.get("pct"), "东财人气榜")
        for it in (em_amt.get("items") or [])[:10]:
            _add(it.get("code"), it.get("name"), it.get("price"), it.get("pct"), "成交额前排", f"成交{it.get('amount_yi', '--')}亿")
        for it in (lhb.get("items") or [])[:8]:
            _add(it.get("code"), it.get("name"), it.get("close_price"), it.get("change_pct"), "龙虎榜活跃", f"净额{round(float(it.get('net_amt') or 0)/10000, 0):.0f}万")
        # 同时合并本地统一选股池高分票补充技术分证据
        latest_snap = ctx.db.read_state(pool.LATEST)
        for lr in (latest_snap.get("rows") or [])[:12]:
            _add(lr.get("code"), lr.get("name"), lr.get("price"), lr.get("last_pct"), "量化池", f"规则分{lr.get('score', '--')}")

    # 限制到 32 只，避免 prompt 过长
    pool_items = list(pool_map.values())[:32]
    pool_map = {x["code"]: x for x in pool_items}

    lines: list[str] = ["## 全市场指数与情绪全景"]
    indices = ov.get("indices") or []
    if indices:
        lines.append("- 四大指数：" + " ｜ ".join(f"{x.get('name')} {x.get('price')} ({x.get('pct')}%)" for x in indices))
    br = ov.get("breadth") or {}
    if br.get("up") is not None:
        lines.append(f"- 涨跌广度：上涨 {br.get('up')} 家 / 平盘 {br.get('flat', '--')} / 下跌 {br.get('down')} 家｜市场温度：{br.get('temp_label', '--')}（{br.get('temp_score', '--')}分）")
    top_sec = ov.get("top_sectors") or []
    if top_sec:
        lines.append("- 领涨板块：" + "、".join(f"{s.get('name')}({s.get('pct')}%)" for s in top_sec[:6]))
    worst_sec = ov.get("worst_sectors") or []
    if worst_sec:
        lines.append("- 领跌板块：" + "、".join(f"{s.get('name')}({s.get('pct')}%)" for s in worst_sec[:5]))

    ind_items = (ff.get("industry") or {}).get("items") or []
    ind_in = [x for x in ind_items if not x.get("is_noise") and float(x.get("net_inflow") or 0) > 0][:6] or ((ff.get("industry") or {}).get("inflow") or [])[:6]
    ind_out = sorted(
        [x for x in ind_items if not x.get("is_noise") and float(x.get("net_inflow") or 0) < 0],
        key=lambda x: float(x.get("net_inflow") or 0),
    )[:5] or ((ff.get("industry") or {}).get("outflow") or [])[:5]
    con_items = (ff.get("concept") or {}).get("items") or []
    con_in = [x for x in con_items if not x.get("is_noise") and float(x.get("net_inflow") or 0) > 0][:6] or ((ff.get("concept") or {}).get("inflow") or [])[:6]
    ff_count = len(ind_in) + len(con_in)
    if ind_in or con_in:
        lines.append("\n## 资金流向主力主线")
        if ind_in:
            lines.append("- 行业净流入：" + "、".join(f"{x.get('name')}({round(float(x.get('net_inflow') or 0)/1e8, 2)}亿)" for x in ind_in))
        if ind_out:
            lines.append("- 行业净流出：" + "、".join(f"{x.get('name')}({round(float(x.get('net_inflow') or 0)/1e8, 2)}亿)" for x in ind_out))
        if con_in:
            lines.append("- 概念净流入：" + "、".join(f"{x.get('name')}({round(float(x.get('net_inflow') or 0)/1e8, 2)}亿)" for x in con_in))

    theme_days = themes.get("days") or []
    if theme_days:
        lines.append("\n## 每日炒作题材")
        for td in theme_days[:1]:
            for ev in (td.get("themes") or td.get("events") or [])[:6]:
                lines.append(f"- {ev.get('theme') or ev.get('name') or ''}：{str(ev.get('title') or ev.get('reason') or '')[:80]}")

    if pool_items:
        lines.append(f"\n## 全市场活跃候选池（{len(pool_items)} 只，来自热股/成交额/龙虎榜/量化池/ETF）")
        for it in pool_items:
            p_str = f"¥{it['price']}" if it["price"] > 0 else "现价待核"
            pct_str = f"{it['pct']}%" if it.get("pct") is not None else "--"
            tags_str = "/".join(it.get("tags") or [])
            extra = f" ｜ {it['extra']}" if it.get("extra") else ""
            lines.append(f"- {it['code']} {it['name']} ｜ {p_str}（{pct_str}）｜ 来源：{tags_str}{extra}")

    if news:
        lines.append("\n## 最新 7×24 财经快讯")
        for n in news[:10]:
            lines.append(f"- [{str(n.get('time') or n.get('date') or '')[:16]}] {str(n.get('title') or '')[:90]}")

    data_summary = f"全市场 {len(pool_items)} 只候选标的 · {len(indices)} 大指数 · {ff_count} 个资金主线 · {len(news)} 条快讯"
    return "\n".join(lines), pool_map, data_summary


def _extract_picks(content: str, pool_map: dict[str, dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """从模型回复中容错提取推荐股票列表，并剥离末尾 ```json 块保留干净 Markdown 报告。"""
    text = str(content or "").strip()
    picks: list[dict[str, Any]] = []
    clean_md = text

    # 1. 优先解析最后一个 json 代码块
    matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S | re.I))
    if matches:
        last_m = matches[-1]
        try:
            obj = json.loads(last_m.group(1))
            if isinstance(obj, dict) and isinstance(obj.get("picks"), list):
                for p in obj["picks"][:8]:
                    if not isinstance(p, dict):
                        continue
                    code = str(p.get("code") or "").strip()
                    m_c = re.search(r"(\d{6})", code)
                    if not m_c:
                        continue
                    c = m_c.group(1)
                    info = pool_map.get(c) or {}
                    picks.append(dict(
                        code=c,
                        name=str(p.get("name") or info.get("name") or c).strip(),
                        price=float(info.get("price") or 0.0),
                        reason=str(p.get("reason") or "").strip()[:220],
                        risk=str(p.get("risk") or "").strip()[:160],
                    ))
                clean_md = (text[:last_m.start()] + text[last_m.end():]).strip()
        except Exception:
            pass

    # 2. 若未解析到 JSON，仅扫描编号推荐行，绝不盲抓正文中被排除/跌停的提及代码
    if not picks and pool_map:
        seen = set()
        skip_words = ("排除", "剔除", "回避", "不通过", "跌停", "不合格", "禁止买入")
        num_pat = re.compile(r"^\s*(?:[#*>\s]*)\d+[.、)]\s*(?:\*\*)?[^\n]{0,36}?(\d{6})")
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or any(w in line for w in skip_words):
                continue
            m = num_pat.match(line)
            if not m:
                continue
            c = m.group(1)
            if c in pool_map and c not in seen:
                seen.add(c)
                info = pool_map[c]
                cleaned_reason = re.sub(r"[*_`#]+", "", line).strip()[:160]
                picks.append(dict(
                    code=c,
                    name=str(info.get("name") or c),
                    price=float(info.get("price") or 0.0),
                    reason=cleaned_reason or "编号候选标的（见完整报告）",
                    risk="请结合 K 线与个人风控复核",
                ))
                if len(picks) >= 5:
                    break

    return clean_md, picks


def _load_jobs(db) -> list[dict[str, Any]]:
    rows = db.read_state(STUDIO_JOBS).get("rows", [])
    now_ts = time.time()
    changed = False
    for r in rows:
        if r.get("status") == "running" and now_ts >= float(r.get("expires") or 0):
            r["status"] = "failed"
            r["reason"] = "任务执行超时，请重试"
            r["finished_at"] = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
            changed = True
    if changed:
        db.save_state(STUDIO_JOBS, dict(rows=rows))
    return rows


def _save_job(db, job: dict[str, Any]) -> None:
    with db.transaction(immediate=True):
        rows = _load_jobs(db)
        rows = [job] + [r for r in rows if r.get("id") != job.get("id")]
        db.save_state(STUDIO_JOBS, dict(rows=rows[:KEEP_JOBS]))


def list_jobs(db) -> dict[str, Any]:
    rows = _load_jobs(db)
    return dict(running=any(r.get("status") == "running" for r in rows), jobs=rows)


def get_job(db, job_id: str) -> dict[str, Any] | None:
    for r in _load_jobs(db):
        if r.get("id") == job_id:
            return r
    return None


def _run_worker(ctx, job: dict[str, Any], prompt: dict[str, Any], raw_symbol: str) -> None:
    db = ctx.db
    scope = prompt["scope"]
    target_code = job.get("target_code") or ""
    target_name = job.get("target_name") or ""

    def _update(step_idx: int, step_status: str, detail: str, **extra):
        job["steps"][step_idx]["status"] = step_status
        job["steps"][step_idx]["detail"] = detail
        for k, v in extra.items():
            job[k] = v
        _save_job(db, job)

    try:
        # Step 2: 数据采集
        _update(1, "running", "正在采集单股技术面与基本面情报…" if scope == "single_stock" else "正在并发采集全市场指数、资金流、热股与快讯…")
        if scope == "single_stock":
            dossier, pool_map, data_summary = _collect_single_stock(ctx, target_code, target_name)
        else:
            dossier, pool_map, data_summary = _collect_market_wide(ctx, prompt)
        _update(
            1,
            "done",
            data_summary,
            data_summary=data_summary,
            candidates=list(pool_map.values())[:20],
        )

        # Step 3: 调用大模型
        _update(2, "running", "已发送至大模型，正在生成结构化分析报告…")
        guide_text = _replace_symbol_placeholder(prompt["guide"], target_name, target_code) if scope == "single_stock" else prompt["guide"]
        user_msg = (
            f"### 实时数据上下文（采集时间：{cal.now_cn().strftime('%Y-%m-%d %H:%M:%S')}）\n"
            f"{dossier}\n\n"
            f"---\n"
            f"### 用户提示词要求\n"
            f"{guide_text}"
        )
        sys_prompt = _SINGLE_SYS if scope == "single_stock" else (_MARKET_PICK_SYS if scope == "market_pick" else _MARKET_ANALYSIS_SYS)
        reply = llm.call_llm(
            db,
            "selection_prompt",
            user_msg,
            system_override=sys_prompt,
            max_tokens=4096,
            timeout_limit=120,
        )
        if not reply.get("ok"):
            err_msg = str(reply.get("error") or "大模型调用失败")
            _update(2, "failed", err_msg, status="failed", reason=err_msg, finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
            job["steps"][3]["status"] = "failed"
            job["steps"][3]["detail"] = "未完成推理，未归档推荐标的"
            _save_job(db, job)
            return

        content = str(reply.get("content") or "").strip()
        model_name = str(reply.get("model_alias") or reply.get("model") or "")
        if not content:
            msg = "模型返回内容为空，请重试或切换模型"
            _update(2, "failed", msg, status="failed", reason=msg, finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
            job["steps"][3]["status"] = "failed"
            job["steps"][3]["detail"] = "无有效内容可归档"
            _save_job(db, job)
            return

        _update(2, "done", f"模型 {model_name or '默认模型'} 已返回报告（{len(content)} 字）", model_name=model_name)

        # Step 4: 解析并归档
        finished_at = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
        picks: list[dict[str, Any]] = []
        clean_md = content
        saved_n = 0
        if scope == "market_pick":
            clean_md, picks = _extract_picks(content, pool_map)
            if picks:
                records = [
                    dict(
                        job_id=job["id"],
                        prompt_key=prompt["key"],
                        prompt_label=prompt["label"],
                        prompt_category=str(prompt.get("category") or ""),
                        prompt_style=str(prompt.get("style") or ""),
                        code=p["code"],
                        name=p["name"],
                        recommended_at=finished_at,
                        snapshot_at=finished_at,
                        rec_price=float(p.get("price") or 0.0),
                        basis=p.get("reason") or "",
                        conclusion=clean_md[:1200],
                        risks=[p["risk"]] if p.get("risk") else [],
                        model_name=model_name,
                    )
                    for p in picks
                ]
                saved_n = db.save_prompt_stock_picks(records)
            arch_detail = f"已自动写入 {saved_n} 只股票到「股票推荐记录」" if saved_n > 0 else "本次未产出具体推荐股票，报告已归档"
        else:
            arch_detail = "分析报告已归档（分析类不写入股票推荐记录）"

        _update(
            3,
            "done",
            arch_detail,
            status="ok",
            reason="执行完成",
            finished_at=finished_at,
            saved_picks_count=saved_n,
            report_markdown=clean_md,
            picks=picks,
        )
    except Exception as exc:
        msg = f"执行异常：{str(exc)[:180]}"
        for s in job["steps"]:
            if s["status"] == "running":
                s["status"] = "failed"
                s["detail"] = msg
        job.update(status="failed", reason=msg, finished_at=cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"))
        _save_job(db, job)


def start(ctx, body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("请求体必须为 JSON 对象")
    key = str(body.get("key") or "").strip()
    raw_symbol = str(body.get("symbol") or "").strip()
    prompt = _resolve_prompt(ctx.db, key)
    scope = prompt["scope"]
    target_code = ""
    target_name = ""
    if scope == "single_stock":
        target_code, target_name = _resolve_symbol(ctx.db, raw_symbol)
        step1_detail = f"已锁定个股分析：{target_name}（{target_code}）"
    elif scope == "market_pick":
        step1_detail = "已确认模式：全市场选股（结果自动归档至推荐记录）"
    else:
        step1_detail = "已确认模式：全市场研判（无需指定个股）"

    now_s = cal.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    job = dict(
        id=uuid4().hex,
        key=prompt["key"],
        label=prompt["label"],
        kind=prompt["kind"],
        category=str(prompt.get("category") or ""),
        style=str(prompt.get("style") or ""),
        scope=scope,
        scope_label=lib.SCOPE_LABELS.get(scope, ""),
        target_code=target_code,
        target_name=target_name,
        started_at=now_s,
        finished_at="",
        expires=time.time() + LEASE_SEC,
        status="running",
        reason="正在执行…",
        model_name="",
        data_summary="",
        candidates=[],
        saved_picks_count=0,
        picks=[],
        report_markdown="",
        steps=[
            dict(id="validate", title="校验提示词与执行模式", status="done", detail=step1_detail),
            dict(id="collect", title="采集实时行情与情报数据", status="pending", detail="准备并发采集数据…"),
            dict(id="llm", title="调用大模型深度分析", status="pending", detail="等待数据采集完成"),
            dict(id="archive", title="解析报告并归档结果", status="pending", detail="选股类将自动写入「股票推荐记录」" if scope == "market_pick" else "完成后展示完整分析报告"),
        ],
    )
    _save_job(ctx.db, job)
    threading.Thread(target=_run_worker, args=(ctx, job, prompt, raw_symbol), daemon=True, name="StudioPrompt").start()
    return job
