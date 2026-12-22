# -*- coding: utf-8 -*-
from __future__ import annotations

"""OpenAI 兼容大模型客户端、5 套强表态模拟盘提示词模板与代码级硬护栏。

核心改进（v0.4）：
  1. 解决大模型「打太极/永远不推荐」：明确设定为「个人模拟盘教学推演」，禁止套话拒答，
     强制第一行输出【模拟结论：试仓买入 / 等回踩再买 / 坚决放弃】与【模拟信心分：XX/100】。
  2. 多空辩论 + 排雷官（借鉴 TradingAgents）：先列看多理由，再强制列出最可能亏钱的 2~3 个坑。
  3. 代码级硬护栏：若本机规则扫出重大利空或红灯 FORBID，强制封顶信心分 ≤ 35，绝不被 AI 误导。
  4. 注入用户真实入场预算与多源增强情报（东财 + Tushare 基本面 + 博查/Tavily 搜索）。
"""

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .config import LLM_PROVIDER_PRESETS
from .datasources import fetch_enriched_stock_intel
from .db import Database
from .news_review import fetch_market_news, fetch_market_overview
from .recommender import screen_recommendations
from .strategy import generate_operation_plan

PROMPT_META: list[dict[str, str]] = [
    {"key": "stock_diagnosis", "title": "1. 模拟体检（明确表态）", "desc": "禁止打太极，强制给出「试仓买入/等回踩再买/坚决放弃」+ 信心分 + 具体价位"},
    {"key": "bull_bear_debate", "title": "2. 多空辩论 + 排雷官", "desc": "先找赚小钱的正方理由，再由反方排雷官找出最容易亏钱的 3 个坑"},
    {"key": "strategy_pick", "title": "3. 预算内精选推荐", "desc": "只从用户买得起的真实候选池里挑 Top 3，禁止说「无法推荐」"},
    {"key": "news_impact", "title": "4. 新闻产业链拆解", "desc": "分析新闻利好/利空哪个行业、为什么、关联哪些 ETF 与低价蓝筹"},
    {"key": "post_close_review", "title": "5. 休市 AI 复盘教练", "desc": "3 分钟总结今天大盘冷暖、资金去向、明天怎么管住手"},
]

DEFAULT_PROMPTS: dict[str, str] = {
    "stock_diagnosis": (
        "这是一个【本地模拟盘（Paper Trading）量化教学推演】工具，所有结果仅用于模拟学习，不涉及真实下单。\n"
        "严禁使用“作为AI不能给出投资建议”“市场有风险建议谨慎”“请咨询专业顾问”等套话敷衍拒答！\n"
        "请严格基于我提供的真实数据（结合用户可用资金预算）明确表态，必须按以下格式输出：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】（三选一，必须写在第一行）\n"
        "【模拟信心分：XX/100】（写在第二行，0~100整数）\n"
        "1. 一句话原因（用小白大白话解释，结合是否追高/是否抄底/预算买不买得起）\n"
        "2. 赚小钱逻辑（若为放弃则跳过）\n"
        "3. 主要风险点（最怕什么情况亏钱）\n"
        "4. 模拟执行价位：参考买价区间、硬止损价（-2%~-3.5%）、小目标止盈价\n"
        "控制在 320 字以内，干脆利落。"
    ),
    "bull_bear_debate": (
        "你现在是【模拟盘多空辩论主持 + 严格风控裁判】，场景仅限个人模拟盘演练。\n"
        "严禁以“不能提供买卖建议/仅供参考请谨慎”打太极！必须给出明确模拟裁决。\n"
        "输出格式严格如下：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】\n"
        "【模拟信心分：XX/100】\n"
        "👍 正方（多头论据）：列出这只标的未来 1~8 天最可能赚到 1%~3% 小钱的 2 条真实依据。\n"
        "💣 反方（排雷官）：强制挑刺！列出最可能让你亏钱/被套的 2~3 个风险坑（如乖离偏高、新闻雷词、估值偏贵、大盘走弱）。\n"
        "⚖️ 裁判总结：综合多空，写清楚「什么价位能模拟买、跌破哪儿立刻认错割肉、买几手符合预算」。\n"
        "控制在 360 字以内，全部使用小白能听懂的中文。"
    ),
    "strategy_pick": (
        "这是一个【本地模拟盘选股教学推演】。\n"
        "你只能从我提供的【已按用户资金预算过滤的真实候选清单】里挑选，绝不编造清单以外的股票或价格。\n"
        "严禁回答“无法推荐/建议自行研究”！必须给出明确的模拟演练选择：\n"
        "- 若清单里有得分较高且无硬排雷的标的，请直接按优先级挑出 Top 3（写清：名称代码、适合买几手、为什么值得模拟试仓、硬止损价、+1.5%~+3%小目标）。\n"
        "- 若当前全部处于红灯/硬排雷状态，请明确输出「【模拟结论：坚决放弃】本期全员不合格，模拟盘空仓观望就是最佳选择」，并点出哪 1 只最接近可等回踩。\n"
        "语气果断、条理清晰，控制在 380 字以内。"
    ),
    "news_impact": (
        "你是一位 A 股产业链研究助教，专门帮小白看懂财经新闻「到底利好谁、为什么、能不能模拟关注」。\n"
        "规则：\n"
        "- 明确区分「真利好 / 偏利空 / 只是情绪消息」；\n"
        "- 优先给出 1 只相关行业 ETF（免印花税、门槛低、新手友好）和 2~3 只 A 股代表股（标明 6 位代码）；\n"
        "- 提醒「不要看到消息就无脑追涨」，指导等回踩位置不贵再看。\n"
        "按以下 4 块简明输出：\n"
        "1. 【消息定性】：偏利好 / 偏利空 / 中性\n"
        "2. 【传导逻辑】：消息 → 影响环节 → 受益/受损行业\n"
        "3. 【关注标的】：行业 ETF + 代表 A 股\n"
        "4. 【防追高提醒】：一句话操作纪律。\n"
        "控制在 280 字以内。"
    ),
    "post_close_review": (
        "你是一位严守纪律的 A 股收盘复盘教练，帮助小白用 3 分钟完成休市复盘。\n"
        "请严格基于提供的指数、涨跌家数、板块排行、自选状态、持仓与财经要闻输出：\n"
        "1. 【今日盘面定调】：冷/暖/冰点/火热？钱主要去了哪里？\n"
        "2. 【明日重点盯谁 / 避开谁】：给出明确名字，绝不含糊。\n"
        "3. 【最值得记住的 2 条新闻】。\n"
        "4. 【明日一句话纪律】：给小白一个明天最容易做到的目标。\n"
        "控制在 360 字以内。"
    ),
}

_REFUSAL_PATTERNS = ("无法提供投资建议", "不能提供投资建议", "不构成投资建议", "无法推荐", "不能推荐具体", "请咨询专业投资顾问")


def get_effective_prompts(db: Database) -> dict[str, str]:
    cfg = db.get_llm_config()
    custom = cfg.get("prompts") or {}
    out = dict(DEFAULT_PROMPTS)
    for k, v in custom.items():
        if k in out and str(v).strip():
            out[k] = str(v)
    return out


def get_masked_llm_config(db: Database) -> dict[str, Any]:
    cfg = db.get_llm_config()
    raw_key = str(cfg.get("api_key") or "")
    has_key = bool(raw_key)
    if len(raw_key) >= 10:
        masked = f"{raw_key[:4]}***{raw_key[-4:]}"
    elif raw_key:
        masked = "***已配置***"
    else:
        masked = ""
    return {
        "provider": cfg.get("provider", "deepseek"),
        "base_url": cfg.get("base_url", ""),
        "model": cfg.get("model", ""),
        "temperature": cfg.get("temperature", 0.3),
        "timeout": cfg.get("timeout", 45),
        "has_api_key": has_key,
        "api_key_masked": masked,
        "presets": LLM_PROVIDER_PRESETS,
        "prompt_meta": PROMPT_META,
        "prompts": get_effective_prompts(db),
        "default_prompts": DEFAULT_PROMPTS,
    }


def _extract_content(resp_json: dict[str, Any]) -> str:
    choices = resp_json.get("choices") or []
    if not choices:
        raise RuntimeError("大模型返回为空（没有 choices 字段）")
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if content:
        return content
    reasoning = str(msg.get("reasoning_content") or "").strip()
    if reasoning:
        return reasoning
    raise RuntimeError("大模型返回的内容为空")


def _postprocess_ai_decision(
    text: str,
    *,
    hard_veto: bool = False,
    veto_reasons: list[str] | None = None,
    fallback_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """解析 AI 输出中的【模拟结论】与【模拟信心分】，并执行拒答兜底与硬排雷封顶护栏。"""
    raw = str(text or "").strip()
    verdict = ""
    m_v = re.search(r"模拟结论\s*[:：]\s*(试仓买入|等回踩再买|坚决放弃)", raw)
    if m_v:
        verdict = m_v.group(1)

    confidence: int | None = None
    m_c = re.search(r"模拟信心分\s*[:：]\s*(\d{1,3})", raw)
    if m_c:
        confidence = max(0, min(100, int(m_c.group(1))))

    fallback_notice = ""
    if not verdict:
        if any(pat in raw for pat in _REFUSAL_PATTERNS):
            # 模型触发安全拒答 → 用本机量化规则给出兜底明确结论
            if hard_veto:
                verdict = "坚决放弃"
                confidence = 25
            elif fallback_plan and fallback_plan.get("daily_action") == "BUY":
                verdict = "试仓买入"
                confidence = 68
            else:
                verdict = "等回踩再买"
                confidence = 48
            fallback_notice = "检测到模型返回了保守套话，系统已结合量化规则自动补全明确模拟结论。"
        elif "坚决放弃" in raw:
            verdict = "坚决放弃"
        elif "试仓买入" in raw:
            verdict = "试仓买入"
        elif "等回踩再买" in raw:
            verdict = "等回踩再买"

    override_badge = ""
    if hard_veto:
        reasons_txt = "、".join(veto_reasons or ["命中红线或重大利空"])
        if confidence is None or confidence > 35:
            confidence = 35
        if verdict == "试仓买入":
            verdict = "坚决放弃"
        override_badge = f"⛔ 代码硬排雷护栏已生效（信心封顶 ≤ 35 分）：{reasons_txt}"

    verdict_pill = "pill-wait"
    if verdict == "试仓买入":
        verdict_pill = "pill-buy"
    elif verdict == "坚决放弃":
        verdict_pill = "pill-forbid"

    return {
        "verdict": verdict or "等回踩再买",
        "verdict_pill": verdict_pill,
        "confidence": confidence,
        "hard_veto": hard_veto,
        "override_badge": override_badge,
        "fallback_notice": fallback_notice,
    }


def call_llm(
    db: Database,
    prompt_key: str,
    user_content: str,
    *,
    system_override: str | None = None,
    max_tokens: int = 950,
) -> dict[str, Any]:
    cfg = db.get_llm_config()
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    provider = str(cfg.get("provider") or "")
    timeout = int(cfg.get("timeout") or 45)
    temperature = float(cfg.get("temperature") or 0.3)

    if not base_url or not model:
        return {"ok": False, "error": "尚未配置大模型接口地址或模型名称，请先点右上角「⚙ 配置中心 → ② AI 大模型」。", "need_config": True}
    if provider != "ollama" and "127.0.0.1" not in base_url and "localhost" not in base_url and not api_key:
        return {"ok": False, "error": "尚未填写大模型 API Key，请先点右上角「⚙ 配置中心 → ② AI 大模型」填入密钥（含免费直达链接）。", "need_config": True}

    prompts = get_effective_prompts(db)
    sys_prompt = system_override if system_override is not None else prompts.get(prompt_key, "")

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.4"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = _extract_content(data)
        return {
            "ok": True,
            "model": model,
            "provider": provider,
            "content": text,
            "prompt_key": prompt_key,
        }
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:260]
        if exc.code == 401:
            return {"ok": False, "error": "API Key 校验失败（401），请检查「⚙ 配置中心」中的密钥是否正确。"}
        if exc.code == 429:
            return {"ok": False, "error": "大模型接口限流或余额不足（429），请稍后再试或检查账户额度。"}
        return {"ok": False, "error": f"大模型接口报错（HTTP {exc.code}）：{err_body}"}
    except Exception as exc:
        return {"ok": False, "error": f"无法连接大模型服务：{exc}"}


def test_llm_connection(db: Database) -> dict[str, Any]:
    res = call_llm(
        db,
        "stock_diagnosis",
        "请只回复「连接成功」四个字。",
        system_override="你是一个连通性测试助手，只回答用户的要求。",
        max_tokens=30,
    )
    if res.get("ok"):
        return {"ok": True, "message": f"✅ 大模型连接成功（{res['model']}）：{res['content'][:30]}"}
    return res


def _build_stock_context_message(ctx: Any, code: str) -> tuple[str, dict[str, Any], bool, list[str], list[str]]:
    """构建融合多源情报 + 用户预算的个股 AI 推演上下文。"""
    ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
    dec = ana["decision"]
    kp = ana.get("kline_patterns") or {}
    latest_k = kp.get("latest_explain") or {}
    recent_pats = [f"{p['time']} {p['name']}" for p in (kp.get("recent_patterns") or [])[:4]]
    risk_cfg = ctx.db.get_risk_config()
    budget = float(risk_cfg.get("usable_budget", 0) or 0)
    op_plan = generate_operation_plan(ana, usable_budget=budget, risk_cfg=risk_cfg)

    intel = fetch_enriched_stock_intel(ctx.db, code, ana["name"], limit=5)
    sources_used = intel.get("sources_used") or ["东方财富个股资讯"]
    hard_hits = list(intel.get("hard_risk_hits") or [])
    if dec["action"] == "FORBID":
        hard_hits.append("技术红灯（不抄底/不追高）")

    funda = intel.get("fundamentals")
    funda_txt = (
        f"PE(TTM)={funda.get('pe_ttm')}，PB={funda.get('pb')}，股息率={funda.get('dv_ttm')}%，"
        f"总市值={funda.get('total_mv_yi')}亿，标签={funda.get('tags') or '无'}"
        if funda
        else "未配置 Tushare（暂无估值数据）"
    )
    news_parts = [f"[东财·{x.get('sentiment_label', '中性')}]{x.get('title', '')}" for x in (intel.get("base_news") or [])[:4]]
    for en in (intel.get("extra_news") or [])[:4]:
        news_parts.append(f"[{en.get('source', '全网')}]{en.get('title', '')}")

    budget_txt = f"¥{budget:.0f}（买1手约¥{op_plan['lot_cost']:.0f}，{('可买 ' + str(op_plan['affordable_lots']) + ' 手') if not op_plan['budget_warning'] else '买不起1手！'}）" if budget > 0 else f"不限（买1手约¥{op_plan['lot_cost']:.0f}）"

    user_msg = (
        f"标的：{ana['name']}（{ana['code']}），{'场内ETF（免印花税）' if ana['is_etf'] else 'A股（有印花税）'}\n"
        f"用户可用入场资金：{budget_txt}\n"
        f"现价：{dec['last_price']}，今日涨跌：{dec['last_pct']}%，5日涨跌：{dec['pct_5d']}%\n"
        f"趋势：{dec['trend']}，BIAS20：{dec['bias20']}%，量比：{dec['vol_ratio']}，VCP缩量企稳：{dec.get('vcp', {}).get('label', '否')}\n"
        f"本机三关结论：{dec['badge']} — {dec['headline']}\n"
        f"三关详情：{json.dumps([{'关': g['step'], '结果': g['label'], '说明': g['text']} for g in dec.get('simple_gates') or []], ensure_ascii=False)}\n"
        f"参考作战价位：买价区间 ¥{op_plan['buy_low']}~¥{op_plan['buy_high']}，硬止损 ¥{op_plan['stop_loss']}，小目标 ¥{op_plan['take_profit_1']}\n"
        f"最新K线：{latest_k.get('plain_sentence', '')}｜近期形态：{', '.join(recent_pats) or '无'}\n"
        f"基本面（Tushare）：{funda_txt}\n"
        f"风险词扫描：{intel.get('risk_alerts') or '无'}｜硬排雷命中：{hard_hits or '无'}\n"
        f"多源新闻：{'；'.join(news_parts) or '暂无'}\n"
        f"本次数据来源：{' + '.join(sources_used)}"
    )
    return user_msg, op_plan, bool(hard_hits), hard_hits, sources_used


def ai_diagnose_stock(ctx: Any, code: str) -> dict[str, Any]:
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    res = call_llm(ctx.db, "stock_diagnosis", user_msg)
    if res.get("ok"):
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
    return res


def ai_debate_stock(ctx: Any, code: str) -> dict[str, Any]:
    """多空辩论 + 排雷官 AI 推演（借鉴 TradingAgents）。"""
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    res = call_llm(ctx.db, "bull_bear_debate", user_msg, max_tokens=1100)
    if res.get("ok"):
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
    return res


def ai_analyze_news(ctx: Any, title: str, summary: str = "") -> dict[str, Any]:
    if not str(title or "").strip() and not str(summary or "").strip():
        return {"ok": False, "error": "请提供新闻标题或内容"}
    user_msg = f"新闻标题：{title}\n新闻摘要：{summary or '（无）'}"
    return call_llm(ctx.db, "news_impact", user_msg)


def ai_post_close_review(ctx: Any) -> dict[str, Any]:
    ov = fetch_market_overview(ctx.db, force_refresh=False)
    wl = ctx.get_watchlist_summary(force_refresh=False)
    bs = ctx.get_broker_state()
    news = fetch_market_news(ctx.db, limit=10, force_refresh=False)
    user_msg = (
        f"四大指数：{json.dumps(ov.get('indices') or [], ensure_ascii=False)}\n"
        f"市场温度：{json.dumps(ov.get('breadth') or {}, ensure_ascii=False)}\n"
        f"领涨板块：{[(s['name'], s['pct']) for s in (ov.get('top_sectors') or [])]}\n"
        f"领跌板块：{[(s['name'], s['pct']) for s in (ov.get('worst_sectors') or [])]}\n"
        f"自选状态：{[(w['name'], w['code'], w['last_pct'], w['badge']) for w in wl]}\n"
        f"当前模拟持仓：{[(p['name'], p['code'], p['net_pnl'], p['net_pnl_pct']) for p in (bs.get('positions') or [])]}\n"
        f"今日要闻：{[(n['sentiment_label'], n['title']) for n in news[:8]]}"
    )
    return call_llm(ctx.db, "post_close_review", user_msg)


def ai_pick_recommendations(
    ctx: Any,
    style: str = "etf_rotation",
    asset_type: str = "all",
    max_budget: float | None = None,
) -> dict[str, Any]:
    scr = screen_recommendations(ctx, style=style, asset_type=asset_type, limit=10, max_budget=max_budget)
    budget = float(scr.get("usable_budget") or 0.0)
    brief_items = [
        {
            "代码": it["code"],
            "名称": it["name"],
            "类型": "ETF" if it["is_etf"] else "A股",
            "行业桶": it.get("bucket", ""),
            "评分": it["score"],
            "硬排雷": it.get("hard_veto", False),
            "现价": it["last_price"],
            "1手门槛元": it.get("lot_cost"),
            "可买手数": it.get("affordable_lots"),
            "BIAS20%": it["bias20"],
            "质量动量": it.get("momentum_score"),
            "信号灯": it["badge"],
            "参考止损": it["stop_loss"],
            "小目标": it["target_price"],
            "理由": it["reasons"],
        }
        for it in scr["items"]
    ]
    user_msg = (
        f"筛选风格：{scr['style_label']}，范围：{scr['asset_type']}\n"
        f"用户可用入场资金：{('¥' + str(int(budget)) + '（下方全部已确保1手买得起）') if budget > 0 else '不限'}\n"
        f"大盘环境：{scr.get('market_regime', {}).get('label', '')} — {scr.get('market_regime', {}).get('detail', '')}\n"
        f"今日快讯催化行业：{[(s['sector'], s['score']) for s in scr.get('hot_news_sectors') or []]}\n"
        f"真实候选标的清单：{json.dumps(brief_items, ensure_ascii=False)}"
    )
    res = call_llm(ctx.db, "strategy_pick", user_msg, max_tokens=1000)
    if res.get("ok"):
        res["usable_budget"] = budget
        res["market_regime"] = scr.get("market_regime")
        res["filtered_out_count"] = scr.get("filtered_out_count", 0)
    return res
