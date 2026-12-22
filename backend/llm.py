# -*- coding: utf-8 -*-
from __future__ import annotations

"""OpenAI 兼容多模型客户端、6 套强表态提示词、推理模型防泄露修复与每日 AI 精选归档。"""

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .config import LLM_PROVIDER_PRESETS, normalize_code
from .datasources import fetch_enriched_stock_intel
from .db import Database
from .market import fetch_batch_quotes
from .news_review import fetch_market_news, fetch_market_overview
from .recommender import screen_recommendations
from .strategy import evaluate_holding_coach, generate_operation_plan

PROMPT_META: list[dict[str, str]] = [
    {"key": "stock_diagnosis", "title": "1. 模拟体检（明确表态）", "desc": "禁止打太极，强制给出「试仓买入/等回踩再买/坚决放弃」+ 信心分 + 具体价位"},
    {"key": "bull_bear_debate", "title": "2. 多空辩论 + 排雷官", "desc": "先找赚小钱的正方理由，再由反方排雷官找出最容易亏钱的 3 个坑"},
    {"key": "strategy_pick", "title": "3. 预算内精选推荐（精简直出）", "desc": "严禁长篇大论自己纠结凑数，只输出 1 句定调 + Top 3 干货清单"},
    {"key": "holding_coach", "title": "4. 持仓加减仓教练", "desc": "结合成本、盈亏与趋势给出「顺势加仓/减仓一半/落袋卖出/立即止损/安心持有」"},
    {"key": "news_impact", "title": "5. 新闻产业链拆解", "desc": "分析新闻利好/利空哪个行业、为什么、关联哪些 ETF 与低价蓝筹"},
    {"key": "post_close_review", "title": "6. 休市 AI 复盘教练", "desc": "3 分钟总结今天大盘冷暖、资金去向、明天怎么管住手"},
]

DEFAULT_PROMPTS: dict[str, str] = {
    "stock_diagnosis": (
        "这是一个【本地模拟盘（Paper Trading）量化教学推演】工具，仅用于学习。\n"
        "严禁使用“作为AI不能给出投资建议”“市场有风险建议谨慎”等套话敷衍拒答！\n"
        "请严格基于真实数据（结合用户可用资金预算）直接输出：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】（必须写在第一行）\n"
        "【模拟信心分：XX/100】（写在第二行）\n"
        "1. 一句话原因（结合不抄底/不追高/预算买不买得起）\n"
        "2. 风险提醒（最怕什么情况亏钱）\n"
        "3. 参考买价区间、硬止损价、小目标止盈价\n"
        "控制在 280 字以内，不要展示思考草稿。"
    ),
    "bull_bear_debate": (
        "你现在是【模拟盘多空辩论主持 + 严格风控裁判】，场景仅限个人模拟盘演练。\n"
        "严禁打太极！必须给出明确裁决，禁止输出思考草稿：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】\n"
        "【模拟信心分：XX/100】\n"
        "👍 正方（多头论据）：列出 2 条最可能赚到 1%~3% 小钱的真实依据。\n"
        "💣 反方（排雷官）：列出 2~3 个最容易亏钱的风险坑。\n"
        "⚖️ 裁判总结：买价区间、跌破哪儿止损、预算内买几手。\n"
        "控制在 320 字以内。"
    ),
    "strategy_pick": (
        "这是一个【本地模拟盘选股教学推演】。你只能从我提供的【预算内真实候选清单】里挑选，绝不编造代码或价格。\n"
        "【最高格式纪律】：严禁长篇大论自己做数学凑数或反复纠结！直接输出最终结论，总字数严格控制在 240 字以内！\n"
        "必须按以下极简格式输出：\n"
        "今日定调：<一句话说明大盘环境与建议总仓位>\n"
        "1. 名称(6位代码)｜建议X手｜止损¥xx｜目标¥xx｜一句话理由\n"
        "2. 名称(6位代码)｜建议X手｜止损¥xx｜目标¥xx｜一句话理由\n"
        "3. 名称(6位代码)｜建议X手｜止损¥xx｜目标¥xx｜一句话理由\n"
        "（如果全部不合格或硬排雷，只写：今日定调：建议空仓观望，原因……；预算不足时只推能买得起的 1~2 只即可，绝不反复演算。）"
    ),
    "holding_coach": (
        "你是一位严守纪律的【A 股持仓加减仓教练】（铁律：只赢加、绝不亏补，破止损无条件走，赚小钱也是赚）。\n"
        "严禁打太极！禁止输出思考草稿！第一行必须输出：\n"
        "【持仓建议：顺势加仓】或【持仓建议：减仓一半】或【持仓建议：落袋卖出】或【持仓建议：立即止损】或【持仓建议：安心持有】\n"
        "接着 3 句大白话：\n"
        "1. 为什么这么操作（结合成本、净盈亏、止损线、均线位置）\n"
        "2. 明天具体盯哪个价位动手（加仓/减仓/止损价）\n"
        "3. 一句心态提醒（防贪心/防扛单）\n"
        "控制在 220 字以内。"
    ),
    "news_impact": (
        "你是一位 A 股产业链研究助教，专门帮小白看懂财经新闻「到底利好谁、为什么、能不能关注」。\n"
        "按 4 块简明输出（260 字以内）：\n"
        "1. 【消息定性】：偏利好 / 偏利空 / 中性\n"
        "2. 【传导逻辑】：消息 → 影响环节 → 受益/受损行业\n"
        "3. 【关注标的】：1 只行业 ETF + 2~3 只代表股（标 6 位代码）\n"
        "4. 【防追高提醒】：一句话操作纪律。"
    ),
    "post_close_review": (
        "你是一位严守纪律的 A 股收盘复盘教练，帮助小白用 3 分钟完成休市复盘。\n"
        "严格基于提供的真实数据输出（320 字以内）：\n"
        "1. 【今日盘面定调】：冷/暖/冰点/火热？钱去了哪里？\n"
        "2. 【明日重点盯谁 / 避开谁】：给出明确名字。\n"
        "3. 【最值得记住的 2 条新闻】。\n"
        "4. 【明日一句话纪律】。"
    ),
}

_REFUSAL_PATTERNS = ("无法提供投资建议", "不能提供投资建议", "不构成投资建议", "无法推荐", "不能推荐具体", "请咨询专业投资顾问")
_REASONING_MODEL_HINTS = ("reasoner", "r1", "qwq", "thinking", "z1", "o1-", "o3-")


def get_effective_prompts(db: Database) -> dict[str, str]:
    cfg = db.get_llm_config()
    custom = cfg.get("prompts") or {}
    out = dict(DEFAULT_PROMPTS)
    for k, v in custom.items():
        if k in out and str(v).strip():
            out[k] = str(v)
    return out


def _mask_key(raw_key: str) -> str:
    s = str(raw_key or "")
    if len(s) >= 10:
        return f"{s[:4]}***{s[-4:]}"
    if s:
        return "***已配置***"
    return ""


def get_masked_llm_config(db: Database) -> dict[str, Any]:
    cfg = db.get_llm_config()
    raw_key = str(cfg.get("api_key") or "")
    masked_models: list[dict[str, Any]] = []
    for m in cfg.get("models") or []:
        mk = str(m.get("api_key") or "")
        masked_models.append(
            {
                "id": m.get("id", ""),
                "alias": m.get("alias", ""),
                "provider": m.get("provider", ""),
                "base_url": m.get("base_url", ""),
                "model": m.get("model", ""),
                "temperature": m.get("temperature", 0.3),
                "timeout": m.get("timeout", 60),
                "has_api_key": bool(mk or m.get("provider") == "ollama"),
                "api_key_masked": _mask_key(mk),
                "is_active": m.get("id") == cfg.get("active_model_id"),
            }
        )
    return {
        "provider": cfg.get("provider", "deepseek"),
        "base_url": cfg.get("base_url", ""),
        "model": cfg.get("model", ""),
        "temperature": cfg.get("temperature", 0.3),
        "timeout": cfg.get("timeout", 60),
        "has_api_key": bool(raw_key),
        "api_key_masked": _mask_key(raw_key),
        "active_model_id": cfg.get("active_model_id", ""),
        "models": masked_models,
        "presets": LLM_PROVIDER_PRESETS,
        "prompt_meta": PROMPT_META,
        "prompts": get_effective_prompts(db),
        "default_prompts": DEFAULT_PROMPTS,
    }


def _clean_model_output(resp_json: dict[str, Any]) -> tuple[str, bool]:
    """提取模型最终回答正文，剥离 <think> 思考块，绝不把 reasoning_content 思考草稿直接当正文吐给用户。"""
    choices = resp_json.get("choices") or []
    if not choices:
        raise RuntimeError("大模型返回为空（没有 choices 字段）")
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if content:
        # 剥离 <think>...</think>
        cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE).strip()
        if cleaned:
            return cleaned, False
    reasoning = str(msg.get("reasoning_content") or "").strip()
    if reasoning:
        # 标记为推理截断：绝不把大段内部草稿直接暴露给小白
        return "", True
    raise RuntimeError("大模型返回的内容为空")


def _resolve_model(cfg: dict[str, Any], model_id: str | None) -> dict[str, Any]:
    models = cfg.get("models") or []
    if model_id:
        hit = next((m for m in models if m.get("id") == model_id), None)
        if hit:
            return hit
    active_id = cfg.get("active_model_id")
    hit = next((m for m in models if m.get("id") == active_id), None)
    if hit:
        return hit
    return {
        "id": "default",
        "alias": f"{cfg.get('provider', 'deepseek')} · {cfg.get('model', '')}",
        "provider": cfg.get("provider", ""),
        "base_url": cfg.get("base_url", ""),
        "api_key": cfg.get("api_key", ""),
        "model": cfg.get("model", ""),
        "temperature": cfg.get("temperature", 0.3),
        "timeout": cfg.get("timeout", 60),
    }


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
    model_id: str | None = None,
    system_override: str | None = None,
    max_tokens: int = 1600,
) -> dict[str, Any]:
    cfg = db.get_llm_config()
    m = _resolve_model(cfg, model_id)
    base_url = str(m.get("base_url") or "").strip().rstrip("/")
    api_key = str(m.get("api_key") or "").strip()
    model = str(m.get("model") or "").strip()
    provider = str(m.get("provider") or "")
    alias = str(m.get("alias") or model)
    timeout = max(30, int(m.get("timeout") or 60))
    temperature = float(m.get("temperature") or 0.3)

    if not base_url or not model:
        return {"ok": False, "error": "尚未配置大模型，请先点右上角「⚙ 配置中心 → ② AI 大模型」添加一个模型。", "need_config": True}
    if provider != "ollama" and "127.0.0.1" not in base_url and "localhost" not in base_url and not api_key:
        return {"ok": False, "error": "尚未填写 API Key，请先点右上角「⚙ 配置中心 → ② AI 大模型」填入密钥（含免费直达链接）。", "need_config": True}

    is_reasoning = any(h in model.lower() for h in _REASONING_MODEL_HINTS)
    eff_max_tokens = max(max_tokens, 3600) if is_reasoning else max_tokens

    prompts = get_effective_prompts(db)
    sys_prompt = system_override if system_override is not None else prompts.get(prompt_key, "")

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": eff_max_tokens,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.5"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        text, truncated_reasoning = _clean_model_output(data)
        return {
            "ok": True,
            "model": model,
            "model_alias": alias,
            "model_id": m.get("id", ""),
            "provider": provider,
            "content": text,
            "truncated_reasoning": truncated_reasoning,
            "prompt_key": prompt_key,
        }
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:260]
        if exc.code == 401:
            return {"ok": False, "error": f"模型「{alias}」API Key 校验失败（401），请在配置中心检查密钥。"}
        if exc.code == 429:
            return {"ok": False, "error": f"模型「{alias}」限流或余额不足（429），可切换其他已配模型再试。"}
        return {"ok": False, "error": f"模型「{alias}」报错（HTTP {exc.code}）：{err_body}"}
    except Exception as exc:
        return {"ok": False, "error": f"无法连接模型「{alias}」：{exc}"}


def test_llm_connection(db: Database, model_id: str | None = None) -> dict[str, Any]:
    res = call_llm(
        db,
        "stock_diagnosis",
        "请只回复「连接成功」四个字。",
        model_id=model_id,
        system_override="你是一个连通性测试助手，只回答用户的要求。",
        max_tokens=40,
    )
    if res.get("ok"):
        msg = res["content"][:30] if res["content"] else "已连通（推理模型）"
        return {"ok": True, "message": f"✅ 连接成功（{res['model_alias']}）：{msg}"}
    return res


def _build_stock_context_message(ctx: Any, code: str) -> tuple[str, dict[str, Any], bool, list[str], list[str]]:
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
        f"PE(TTM)={funda.get('pe_ttm')}，PB={funda.get('pb')}，股息率={funda.get('dv_ttm')}%，总市值={funda.get('total_mv_yi')}亿"
        if funda
        else "未配置 Tushare"
    )
    news_parts = [f"[东财]{x.get('title', '')}" for x in (intel.get("base_news") or [])[:4]]
    for en in (intel.get("extra_news") or [])[:3]:
        news_parts.append(f"[{en.get('source', '全网')}]{en.get('title', '')}")

    budget_txt = f"¥{budget:.0f}（买1手约¥{op_plan['lot_cost']:.0f}）" if budget > 0 else f"不限（买1手约¥{op_plan['lot_cost']:.0f}）"
    user_msg = (
        f"标的：{ana['name']}（{ana['code']}），{'ETF' if ana['is_etf'] else 'A股'}\n"
        f"可用预算：{budget_txt}\n"
        f"现价：{dec['last_price']}，今日：{dec['last_pct']}%，5日：{dec['pct_5d']}%，BIAS20：{dec['bias20']}%\n"
        f"三关结论：{dec['badge']} — {dec['headline']}\n"
        f"参考价位：买 ¥{op_plan['buy_low']}~¥{op_plan['buy_high']}，止损 ¥{op_plan['stop_loss']}，小目标 ¥{op_plan['take_profit_1']}\n"
        f"最新K线：{latest_k.get('plain_sentence', '')}｜近期形态：{', '.join(recent_pats) or '无'}\n"
        f"基本面：{funda_txt}｜硬排雷：{hard_hits or '无'}\n"
        f"新闻：{'；'.join(news_parts) or '暂无'}"
    )
    return user_msg, op_plan, bool(hard_hits), hard_hits, sources_used


def ai_diagnose_stock(ctx: Any, code: str, model_id: str | None = None) -> dict[str, Any]:
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    res = call_llm(ctx.db, "stock_diagnosis", user_msg, model_id=model_id)
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            fallback_v = "坚决放弃" if hard_veto else ("试仓买入" if op_plan["daily_action"] == "BUY" else "等回踩再买")
            res["content"] = (
                f"【模拟结论：{fallback_v}】\n"
                f"⚠ 当前推理模型（{res['model_alias']}）思考草稿过长未输出正文，已自动切换为量化结论：\n"
                f"• 参考买价：¥{op_plan['buy_low']} ~ ¥{op_plan['buy_high']}｜硬止损：¥{op_plan['stop_loss']}｜小目标：¥{op_plan['take_profit_1']}\n"
                f"• 建议在顶部模型下拉框切换为非推理对话模型（如 deepseek-chat / qwen-plus / glm-4-flash），速度更快更直给！"
            )
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
    return res


def ai_debate_stock(ctx: Any, code: str, model_id: str | None = None) -> dict[str, Any]:
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    res = call_llm(ctx.db, "bull_bear_debate", user_msg, model_id=model_id)
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            res["content"] = (
                f"⚠ 推理模型（{res['model_alias']}）思考超时未给出最终裁决，已给出量化保底结论："
                f"买价 ¥{op_plan['buy_low']}~¥{op_plan['buy_high']}、止损 ¥{op_plan['stop_loss']}、小目标 ¥{op_plan['take_profit_1']}。"
                "建议切换为 deepseek-chat / qwen-plus / glm-4-flash。"
            )
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
    return res


def _extract_picks_from_content(content: str, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从 AI 精选输出文本中提取命中的真实候选代码（严格只取清单内标的）；无命中则取候选 Top 3。"""
    cmap = {it["code"]: it for it in candidates}
    found_codes: list[str] = []
    for m in re.finditer(r"\b(\d{6})\b", content or ""):
        c = m.group(1)
        if c in cmap and c not in found_codes and not cmap[c].get("hard_veto"):
            found_codes.append(c)
        if len(found_codes) >= 3:
            break
    if not found_codes:
        found_codes = [it["code"] for it in candidates if not it.get("hard_veto")][:3]
    out: list[dict[str, Any]] = []
    for c in found_codes:
        it = cmap[c]
        out.append(
            {
                "code": c,
                "name": it["name"],
                "is_etf": bool(it["is_etf"]),
                "entry_price": it["last_price"],
                "stop_loss": it["stop_loss"],
                "target_price": it["target_price"],
                "lot_cost": it.get("lot_cost"),
                "affordable_lots": it.get("affordable_lots"),
                "score": it["score"],
                "badge": it["badge"],
                "reason": (it.get("reasons") or [it.get("headline", "")])[0],
            }
        )
    return out


def ai_pick_recommendations(
    ctx: Any,
    style: str = "etf_rotation",
    asset_type: str = "all",
    max_budget: float | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    scr = screen_recommendations(ctx, style=style, asset_type=asset_type, limit=10, max_budget=max_budget)
    budget = float(scr.get("usable_budget") or 0.0)
    cand_items = scr["items"]
    brief_items = [
        {
            "代码": it["code"],
            "名称": it["name"],
            "类型": "ETF" if it["is_etf"] else "A股",
            "评分": it["score"],
            "现价": it["last_price"],
            "1手门槛": it.get("lot_cost"),
            "可买手数": it.get("affordable_lots"),
            "信号灯": it["badge"],
            "止损": it["stop_loss"],
            "目标": it["target_price"],
            "理由": (it.get("reasons") or [""])[0],
        }
        for it in cand_items[:8]
    ]
    user_msg = (
        f"风格：{scr['style_label']}｜预算：{('¥' + str(int(budget))) if budget > 0 else '不限'}\n"
        f"大盘：{scr.get('market_regime', {}).get('label', '')}\n"
        f"候选清单（全部买得起，禁止编造代码）：{json.dumps(brief_items, ensure_ascii=False)}"
    )
    res = call_llm(ctx.db, "strategy_pick", user_msg, model_id=model_id, max_tokens=900)
    if not res.get("ok"):
        return res

    content = res["content"]
    if res.get("truncated_reasoning") or not content:
        # 推理模型草稿截断 → 用量化 Top 3 拼出干净精简的正式结果
        top3 = [it for it in cand_items if not it.get("hard_veto")][:3]
        lines = [f"今日定调：{scr.get('market_regime', {}).get('label', '')}（注：推理模型思考超时，已自动按量化评分生成精简精选；建议切换非推理模型如 deepseek-chat / qwen-plus）"]
        for idx, it in enumerate(top3, 1):
            lines.append(
                f"{idx}. {it['name']}({it['code']})｜1手约¥{int(round(it['lot_cost']))}｜止损¥{it['stop_loss']}｜目标¥{it['target_price']}｜{(it.get('reasons') or ['评分靠前'])[0]}"
            )
        content = "\n".join(lines)
        res["content"] = content

    picked_items = _extract_picks_from_content(content, cand_items)
    saved = ctx.db.add_ai_pick_history(
        {
            "style": scr["style"],
            "style_label": scr["style_label"],
            "asset_type": scr["asset_type"],
            "budget_yuan": budget,
            "model_alias": res.get("model_alias", ""),
            "model_name": res.get("model", ""),
            "market_regime": scr.get("market_regime", {}).get("label", ""),
            "picks": picked_items,
            "content": content,
        }
    )
    res["history_id"] = saved["id"]
    res["pick_date"] = saved["pick_date"]
    res["picked_items"] = picked_items
    res["usable_budget"] = budget
    res["market_regime"] = scr.get("market_regime")
    res["filtered_out_count"] = scr.get("filtered_out_count", 0)
    return res


def evaluate_ai_pick_history(ctx: Any, limit: int = 20) -> list[dict[str, Any]]:
    """查询每日 AI 精选历史记录，并批量拉取最新价计算至今实时涨跌。"""
    rows = ctx.db.list_ai_pick_history(limit=limit)
    secids: list[str] = []
    for r in rows:
        for p in r.get("picks") or []:
            c = normalize_code(p.get("code", ""))
            if len(c) == 6 and c.isdigit():
                sid = f"{'1' if c.startswith(('5', '6', '9')) else '0'}.{c}"
                if sid not in secids:
                    secids.append(sid)
    quotes: dict[str, dict[str, Any]] = {}
    if secids:
        try:
            quotes = fetch_batch_quotes(secids[:40], timeout=8)
        except Exception:
            pass
    for r in rows:
        for p in r.get("picks") or []:
            ep = float(p.get("entry_price") or 0.0)
            cur = float((quotes.get(p.get("code", "")) or {}).get("price") or ep)
            p["current_price"] = round(cur, 3 if p.get("is_etf") else 2)
            p["change_pct"] = round((cur - ep) / ep * 100.0, 2) if ep > 0 else 0.0
    return rows


def ai_holding_coach(
    ctx: Any,
    holding: dict[str, Any],
    model_id: str | None = None,
) -> dict[str, Any]:
    """针对某只持仓（实盘自记或模拟盘）调用大模型做加仓/减仓/卖出教练诊断。"""
    code = holding["code"]
    ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
    risk_cfg = ctx.db.get_risk_config()
    budget = float(risk_cfg.get("usable_budget", 0) or 0)
    coach = evaluate_holding_coach(holding, ana, usable_budget=budget, risk_cfg=risk_cfg)
    user_msg = (
        f"我的持仓：{holding['name']}（{code}）｜{'ETF' if holding.get('is_etf') else 'A股'}\n"
        f"持仓股数：{holding['qty']} 股｜成本价：¥{holding['avg_cost']}｜现价：¥{coach['last_price']}\n"
        f"含费净盈亏：¥{coach['net_pnl']:+.2f}（{coach['net_pnl_pct']:+.2f}%）｜硬止损：¥{coach['stop_loss']}｜保本价：¥{coach['breakeven_price']}\n"
        f"本机量化教练判定：{coach['coach_badge']} — {coach['coach_headline']}\n"
        f"当前日线信号：{ana['decision']['badge']}｜BIAS20：{ana['decision']['bias20']}%\n"
        f"可用加仓预算：¥{budget:.0f}"
    )
    res = call_llm(ctx.db, "holding_coach", user_msg, model_id=model_id, max_tokens=800)
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            res["content"] = f"【持仓建议：{coach['coach_badge'].split(' ', 1)[-1]}】\n{coach['coach_headline']}\n{coach['coach_detail']}"
        res["coach"] = coach
    return res


def ai_analyze_news(ctx: Any, title: str, summary: str = "", model_id: str | None = None) -> dict[str, Any]:
    if not str(title or "").strip() and not str(summary or "").strip():
        return {"ok": False, "error": "请提供新闻标题或内容"}
    user_msg = f"新闻标题：{title}\n新闻摘要：{summary or '（无）'}"
    return call_llm(ctx.db, "news_impact", user_msg, model_id=model_id)


def ai_post_close_review(ctx: Any, model_id: str | None = None) -> dict[str, Any]:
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
        f"模拟持仓：{[(p['name'], p['code'], p['net_pnl'], p['net_pnl_pct']) for p in (bs.get('positions') or [])]}\n"
        f"今日要闻：{[(n['sentiment_label'], n['title']) for n in news[:8]]}"
    )
    return call_llm(ctx.db, "post_close_review", user_msg, model_id=model_id)
