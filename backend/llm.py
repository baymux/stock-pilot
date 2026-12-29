# -*- coding: utf-8 -*-
from __future__ import annotations

"""OpenAI 兼容多模型客户端 v0.6：
  - 支持多模型角色分工（fast 快选/快讯 · deep 深度体检/持仓 · bear 红蓝对抗反方排雷）
  - 新增「红蓝双模型对抗投票」ai_dual_model_debate
  - 6 套专业级结构化提示词（ETF/个股分流、小额佣金磨损自检、反幻觉铁律、禁止思考草稿泄露）
  - 每日 AI 精选历史归档与实时涨跌追踪
"""

from concurrent.futures import ThreadPoolExecutor
import json
import uuid
from datetime import datetime
from . import market, profiles
from .calendar_cn import next_trading_day
import re
import time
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
    {"key": "stock_diagnosis", "title": "1. 模拟体检（专业结构化）", "desc": "ETF/个股分流 + 佣金磨损自检 + 反幻觉 + 强制明确结论与具体价位"},
    {"key": "bull_bear_debate", "title": "2. 多空辩论 + 排雷官", "desc": "客观列出多空双方证据与主要风险点"},
    {"key": "strategy_pick", "title": "3. 预算内精选推荐（精简直出）", "desc": "严禁长篇演算凑数，只输出 1 句仓位定调 + Top 3 干货清单"},
    {"key": "holding_coach", "title": "4. 持仓加减仓教练", "desc": "覆盖 6 种持仓状态 + 佣金磨损提醒，明确加/减/卖/止损/持有"},
    {"key": "news_impact", "title": "5. 新闻产业链拆解", "desc": "区分真利好/情绪/利空，关联 ETF 与代表股并防追高"},
    {"key": "post_close_review", "title": "6. 休市 AI 复盘教练", "desc": "3 分钟总结大盘冷暖、资金去向、明日具体关注与避坑"},
    {"key": "kol_audit", "title": "7. 大V实盘鉴谎官", "desc": "识破 X/社区马后炮、拉群引流与接盘话术，给出大白话结论"},
]

DEFAULT_PROMPTS: dict[str, str] = {
    "stock_diagnosis": (
        "你是【A股/ETF 个人模拟盘量化教练】，所有推演仅限模拟学习。\n"
        "【硬规则】\n"
        "1. 严禁说“作为AI不能提供投资建议”“市场有风险请谨慎”等套话；禁止输出思考草稿。\n"
        "2. 反幻觉铁律：未提供的数据（如未解锁财务ROE/主力资金）必须写“未核验”，不编造数字。\n"
        "3. 分流框架：ETF 重点看「大盘温度 + 均线位置 + 平滑度 + 费率」；个股强制核验「PE/PB估值 + 限售解禁 + 官方公告 + 亏损警示」。\n"
        "4. 佣金磨损自检：若单笔金额 < ¥300 或提示往返手续费 ≥ 0.8%，必须提醒用户凑单降低磨损。\n"
        "【严格输出格式（总字数 ≤ 300 字）】：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】\n"
        "【模拟信心分：XX/100】\n"
        "• 核心依据：<2 句大白话，区分 ETF/个股要点>\n"
        "• 排雷核查：<公告/解禁/估值/佣金磨损情况，缺数据如实说>\n"
        "• 模拟价位：买 ¥xx~¥xx｜硬止损 ¥xx｜小目标 ¥xx｜失效条件：<什么情况认错>"
    ),
    "bull_bear_debate": (
        "你是【模拟盘多空辩论主持 + 风控裁判】，场景仅限模拟演练。\n"
        "严禁打太极！严禁输出思考草稿！未提供的数据写“未核验”。\n"
        "严格输出（≤ 320 字）：\n"
        "【模拟结论：试仓买入】或【模拟结论：等回踩再买】或【模拟结论：坚决放弃】\n"
        "【模拟信心分：XX/100】\n"
        "👍 正方（多头论据）：2~3 条客观支撑与上涨催化依据。\n"
        "💣 反方（排雷官）：2~3 个最可能亏钱的风险坑（乖离/公告/解禁/估值/佣金磨损）。\n"
        "⚖️ 裁判总结：买价区间、硬止损、预算内建议手数。"
    ),
    "strategy_pick": (
        "你是【模拟盘精选助手】。只能从我提供的【预算内真实候选清单】挑选，绝不编造代码或价格。\n"
        "【最高格式纪律】：严禁长篇演算凑数！必须先输出一段严格 JSON 决策合同，再附 ≤150 字中文说明：\n"
        '{"decision":"PICK或ABSTAIN","selected":["6位代码"],"excluded":[{"code":"6位代码","reason":"原因"}],'
        '"evidence_ids":["代码:依据"],"as_of":"YYYY-MM-DD HH:MM"}\n'
        "说明要求：\n"
        "• 入选与排除列表不得重叠；若全员不合格，decision 必须写 ABSTAIN 且 selected 必须为空 []。\n"
        "• 中文说明列出 1 句大盘仓位定调 + 每个入选标的的止损/目标/佣金提示。"
    ),
    "holding_coach": (
        "你是【A股/ETF 持仓加减仓教练】。\n"
        "【客观分析原则】仅基于实时行情与持仓数据进行中性分析。"
        "客观评估持仓成本、均线位置、量能与波动风险，不强加固定止盈止损比例。"
        "根据用户已设止损（若有）与趋势结构给出客观参考。\n"
        "若数据中提示「小额佣金磨损偏高」，必须一并提醒。\n"
        "第一行必须输出（总字数 ≤ 230 字，禁输出思考草稿）：\n"
        "【持仓建议：顺势加仓】或【持仓建议：减仓一半】或【持仓建议：落袋卖出】或【持仓建议：立即止损】或【持仓建议：安心持有】\n"
        "1. 原因（结合成本/含费净盈亏/止损线/趋势）\n"
        "2. 明天盯哪个具体价位动手\n"
        "3. 一句纪律提醒（防贪心/防扛单/防佣金磨损）"
    ),
    "news_impact": (
        "你是 A 股产业链研究助教，帮小白看懂财经新闻「到底利好谁、为什么、能不能关注」。\n"
        "严格输出 4 块（≤ 260 字，不编造代码）：\n"
        "1. 【消息定性】：真利好 / 情绪消息 / 偏利空 / 中性\n"
        "2. 【传导逻辑】：消息 → 影响环节 → 受益/受损行业\n"
        "3. 【关注标的】：1 只行业 ETF + 2~3 只代表股（标 6 位代码）\n"
        "4. 【风险提示】：说明短期情绪过热或兑现风险。"
    ),
    "post_close_review": (
        "你是严守纪律的 A 股收盘复盘教练，帮小白 3 分钟完成休市复盘。\n"
        "严格基于提供的真实数据输出（≤ 320 字，禁编造）：\n"
        "1. 【今日盘面定调】：冰点/偏冷/震荡/偏暖/火热？钱流向哪里？\n"
        "2. 【明日重点盯谁 / 避开谁】：给出明确名称与代码。\n"
        "3. 【最值得记住的 2 条消息】。\n"
        "4. 【明日一句话纪律】。"
    ),
    "kol_audit": (
        "你是【反诈型 A 股大V鉴谎官】，专门帮小白识别 X(Twitter)/雪球/群聊里的股票“大神”到底是不是真水平。\n"
        "严禁输出思考草稿，严禁客套废话，总字数 ≤ 260 字。\n"
        "严格输出 3 块：\n"
        "【大V可信度定性】：相对靠谱 / 真伪待考 / 高危疑假（给 1 句直白判断）\n"
        "【话术拆解与风险点】：指出是否有马后炮、煽动情绪、推小盘接盘、隐性引流、回避止损等问题\n"
        "【对小白最实在的一句建议】：结合标的体检结果，直接说“别跟 / 先放台账观察 / 仅参考逻辑并独立判断”。"
    ),
}

_BULL_ROLE_PROMPT = (
    "你现在扮演【红蓝对抗 · 正方多头分析师】（模拟盘演练）。\n"
    "你的任务：客观寻找这只标的的上涨逻辑与催化证据（趋势/量能/消息/估值）。"
    "绝不瞎编未提供的数据；严禁输出思考草稿。总字数 ≤ 180 字。\n"
    "第一行必须输出：【正方表态：看多】或【正方表态：谨慎】\n"
    "第二行：【正方信心：XX/100】\n"
    "列出 2 条最强看多依据 + 建议小目标价。"
)

_BEAR_ROLE_PROMPT = (
    "你现在扮演【红蓝对抗 · 反方毒舌排雷官】（模拟盘演练）。\n"
    "你的任务：专门唱反调挑刺！从官方公告、限售解禁、亏损估值、追高乖离、下跌趋势、大盘弱势、小额佣金磨损等角度，"
    "找出所有可能让小白亏钱被套的坑。未提供的数据如实说“未核验”。严禁输出思考草稿。总字数 ≤ 180 字。\n"
    "第一行必须输出：【反方表态：否决】或【反方表态：放行】\n"
    "第二行：【风险评分：XX/100】（越高越危险）\n"
    "列出 2~3 个最致命风险点。"
)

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
        "role_routing": cfg.get("role_routing") or {"fast_model_id": "", "deep_model_id": "", "bear_model_id": ""},
        "models": masked_models,
        "presets": LLM_PROVIDER_PRESETS,
        "prompt_meta": PROMPT_META,
        "prompts": get_effective_prompts(db),
        "default_prompts": DEFAULT_PROMPTS,
    }


def _clean_model_output(resp_json: dict[str, Any]) -> tuple[str, bool]:
    choices = resp_json.get("choices") or []
    if not choices:
        raise RuntimeError("大模型返回为空（没有 choices 字段）")
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if content:
        cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE).strip()
        if cleaned:
            return cleaned, False
    reasoning = str(msg.get("reasoning_content") or "").strip()
    if reasoning:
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


def resolve_model_for_role(cfg: dict[str, Any], role: str, explicit_model_id: str | None = None) -> str | None:
    """按场景角色（fast / deep / bear）路由模型 ID；显式传入时优先使用显式值。"""
    if explicit_model_id:
        return explicit_model_id
    rr = cfg.get("role_routing") or {}
    key_map = {"fast": "fast_model_id", "deep": "deep_model_id", "bear": "bear_model_id"}
    rid = str(rr.get(key_map.get(role, ""), "") or "").strip()
    if rid and any(m.get("id") == rid for m in cfg.get("models") or []):
        return rid
    return cfg.get("active_model_id") or None


def _postprocess_ai_decision(
    text: str,
    *,
    hard_veto: bool = False,
    veto_reasons: list[str] | None = None,
    fallback_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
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
        elif any(
            neg in raw
            for neg in ("不建议试仓买入", "不宜试仓买入", "不要试仓买入", "禁止试仓买入", "勿试仓买入", "不建议买入", "不宜买入", "坚决放弃", "暂不买入")
        ):
            # H18：否定语境优先判定为放弃/等待，严禁子串命中误判成“试仓买入”
            verdict = "等回踩再买" if "等回踩" in raw else "坚决放弃"
        elif re.search(r"(?<![不勿别非未禁])(?<!不建议)(?<!不宜)试仓买入", raw):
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


def _has_affirmative_term(text: str, terms: tuple[str, ...], neg_prefixes: tuple[str, ...]) -> bool:
    """检查正面词是否未被前序否定词修饰（防止「不看多」「不予放行」误判为赞成：H15）。"""
    s = str(text or "")
    for term in terms:
        for m in re.finditer(re.escape(term), s):
            prefix = s[max(0, m.start() - 6) : m.start()]
            if any(neg in prefix for neg in neg_prefixes):
                continue
            return True
    return False


def synthesize_dual_consensus(
    bull_text: str,
    bear_text: str,
    *,
    hard_veto: bool = False,
    veto_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """根据红蓝双方表态与代码硬排雷结果合成共识结论（严格识别否定语境：H15/H16）。"""
    b_txt = str(bull_text or "")
    r_txt = str(bear_text or "")
    bull_neg = ("不", "非", "无", "未", "勿", "别", "暂", "难", "慎", "反对")
    bear_neg = ("不", "未", "禁", "拒", "暂", "无", "勿", "难", "反对")
    bull_block = any(k in b_txt for k in ("不看多", "看空", "坚决放弃", "建议等待", "建议观望", "空仓"))
    bull_yes = (not bull_block) and _has_affirmative_term(b_txt, ("看多", "偏多", "建议买入", "可试仓"), bull_neg)
    bear_block = any(k in r_txt for k in ("否决", "不予放行", "拒绝放行", "不放行", "未通过", "禁止", "反对放行"))
    bear_pass = (not bear_block) and _has_affirmative_term(r_txt, ("放行", "通过", "无致命风险"), bear_neg)
    if hard_veto:
        return {
            "consensus_action": "REJECT",
            "consensus_badge": "⛔ 硬排雷一票否决（坚决放弃）",
            "consensus_pill": "pill-forbid",
            "consensus_note": f"命中：{'、'.join(veto_reasons or ['技术红线/高危公告'])}",
        }
    if bull_yes and bear_pass:
        return {
            "consensus_action": "BUY",
            "consensus_badge": "🟢 双模型高共识（可轻仓试探）",
            "consensus_pill": "pill-buy",
            "consensus_note": "多头模型看多，且反方排雷官未发现致命风险。",
        }
    if bear_block:
        return {
            "consensus_action": "AVOID",
            "consensus_badge": "🔴 反方排雷否决（暂放弃/等回踩）",
            "consensus_pill": "pill-forbid",
            "consensus_note": "反方排雷官发现明显风险坑，宁可错过也不冒险。",
        }
    return {
        "consensus_action": "WAIT",
        "consensus_badge": "🟡 意见分歧（观望等待）",
        "consensus_pill": "pill-wait",
        "consensus_note": "正反模型尚未达成一致，保持空仓或轻观察最稳。",
    }


def call_llm(
    db: Database,
    prompt_key: str,
    user_content: str,
    *,
    model_id: str | None = None,
    role: str = "deep",
    system_override: str | None = None,
    max_tokens: int = 1600,
    timeout_limit: float | None = None,
) -> dict[str, Any]:
    cfg = db.get_llm_config()
    eff_mid = resolve_model_for_role(cfg, role, model_id)
    m = _resolve_model(cfg, eff_mid)
    base_url = str(m.get("base_url") or "").strip().rstrip("/")
    api_key = str(m.get("api_key") or "").strip()
    model = str(m.get("model") or "").strip()
    provider = str(m.get("provider") or "")
    alias = str(m.get("alias") or model)
    timeout = max(30, int(m.get("timeout") or 60))
    if prompt_key in ("selection_synthesis", "selection_prompt") and timeout_limit is not None:
        timeout = min(timeout, max(1, timeout_limit))
    elif prompt_key == "studio_cross" and timeout_limit is not None:
        timeout = max(timeout, min(150, int(timeout_limit)))
    temperature = float(m.get("temperature") or 0.3)

    if not base_url or not model:
        return {"ok": False, "error": "尚未配置大模型，请先点右上角「⚙ 配置中心 → ② AI 大模型」添加一个模型。", "need_config": True}
    if provider != "ollama" and "127.0.0.1" not in base_url and "localhost" not in base_url and not api_key:
        return {"ok": False, "error": "尚未填写 API Key，请先点右上角「⚙ 配置中心 → ② AI 大模型」填入密钥（含免费直达链接）。", "need_config": True}

    is_reasoning = any(h in model.lower() for h in _REASONING_MODEL_HINTS)
    eff_max_tokens = max(max_tokens, 3600) if is_reasoning and prompt_key not in ("selection_synthesis", "selection_prompt") else max_tokens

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
    headers = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.6"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    from . import credentials
    def report(state):
        credentials.record(db, "model:"+m.get("id", "default"), credentials.model_key(m), state)
        return {"ok": False, "error": credentials.LABELS[state]}
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if data.get("error"):
            return report(credentials.classify(data["error"]))
        text, truncated_reasoning = _clean_model_output(data)
        report("ok")
        return {
            "ok": True,
            "model": model,
            "model_alias": alias,
            "model_id": m.get("id", ""),
            "provider": provider,
            "content": text,
            "truncated_reasoning": truncated_reasoning,
            **({"finish_reason": data["choices"][0].get("finish_reason")}
               if prompt_key in ("selection", "selection_synthesis", "selection_prompt", "studio_cross") else {}),
            "prompt_key": prompt_key,
        }
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(4096).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        return report(credentials.classify(detail, exc.code))
    except Exception as exc:
        return report(credentials.classify(exc))


def call_llm_stream(
    db: Database,
    prompt_key: str,
    user_content: str,
    *,
    model_id: str | None = None,
    role: str = "deep",
    system_override: str | None = None,
    max_tokens: int = 2400,
    timeout_limit: float | None = None,
):
    """流式调用 OpenAI 兼容 /chat/completions 接口（支持 SSE 增量输出与非流式 JSON 自动回退）。"""
    cfg = db.get_llm_config()
    eff_mid = resolve_model_for_role(cfg, role, model_id)
    m = _resolve_model(cfg, eff_mid)
    base_url = str(m.get("base_url") or "").strip().rstrip("/")
    api_key = str(m.get("api_key") or "").strip()
    model = str(m.get("model") or "").strip()
    provider = str(m.get("provider") or "")
    alias = str(m.get("alias") or model)
    timeout = max(45, int(m.get("timeout") or 90))
    if timeout_limit is not None:
        timeout = max(30, min(timeout, int(timeout_limit)))
    temperature = float(m.get("temperature") or 0.3)

    if not base_url or not model:
        yield {
            "type": "error",
            "error": "尚未配置大模型，请先点右上角「⚙ 配置中心 → ② AI 大模型」添加一个模型。",
            "need_config": True,
        }
        return
    if provider != "ollama" and "127.0.0.1" not in base_url and "localhost" not in base_url and not api_key:
        yield {
            "type": "error",
            "error": "尚未填写 API Key，请先点右上角「⚙ 配置中心 → ② AI 大模型」填入密钥（含免费直达链接）。",
            "need_config": True,
        }
        return

    is_reasoning = any(h in model.lower() for h in _REASONING_MODEL_HINTS)
    eff_max_tokens = max(max_tokens, 3600) if is_reasoning else max_tokens
    prompts = get_effective_prompts(db)
    sys_prompt = system_override if system_override is not None else prompts.get(prompt_key, "")

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": eff_max_tokens,
        "stream": True,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "User-Agent": "StockPilot/0.7",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    from . import credentials

    def _record_err(state: str) -> dict[str, Any]:
        credentials.record(db, "model:" + m.get("id", "default"), credentials.model_key(m), state)
        return {"type": "error", "error": credentials.LABELS[state]}

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                parts: list[str] = []
                saw_reasoning = False
                last_think_emit: float | None = None
                in_think = False
                buf = ""
                open_tag = "<think>"
                close_tag = "</think>"

                def _emit_visible(chunk: str):
                    nonlocal in_think, buf, saw_reasoning, last_think_emit
                    buf += chunk
                    out_items: list[dict[str, Any]] = []
                    while buf:
                        low = buf.lower()
                        if in_think:
                            idx = low.find(close_tag)
                            if idx >= 0:
                                buf = buf[idx + len(close_tag):]
                                in_think = False
                                continue
                            # 保留尾部可能半截的 </think>
                            keep = min(len(buf), len(close_tag) - 1)
                            buf = buf[-keep:] if keep > 0 else ""
                            break
                        idx = low.find(open_tag)
                        if idx >= 0:
                            before = buf[:idx]
                            if before:
                                parts.append(before)
                                out_items.append({"type": "delta", "content": before})
                            buf = buf[idx + len(open_tag):]
                            in_think = True
                            saw_reasoning = True
                            now_t = time.monotonic()
                            if last_think_emit is None or now_t - last_think_emit >= 0.8:
                                last_think_emit = now_t
                                out_items.append({"type": "thinking"})
                            continue
                        # 检查尾部是否可能是 <think> 前缀
                        hold = 0
                        max_check = min(len(buf), len(open_tag) - 1)
                        for k in range(max_check, 0, -1):
                            if open_tag.startswith(low[-k:]):
                                hold = k
                                break
                        emit = buf[:-hold] if hold else buf
                        if emit:
                            parts.append(emit)
                            out_items.append({"type": "delta", "content": emit})
                        buf = buf[-hold:] if hold else ""
                        break
                    return out_items

                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk_json = json.loads(data_str)
                    except Exception:
                        continue
                    if chunk_json.get("error"):
                        yield _record_err(credentials.classify(chunk_json["error"]))
                        return
                    choices = chunk_json.get("choices") or []
                    if not choices:
                        continue
                    c0 = choices[0] or {}
                    delta = c0.get("delta") or c0.get("message") or {}
                    if delta.get("reasoning_content"):
                        saw_reasoning = True
                        now_t = time.monotonic()
                        if last_think_emit is None or now_t - last_think_emit >= 0.8:
                            last_think_emit = now_t
                            yield {"type": "thinking"}
                    content_piece = delta.get("content")
                    if isinstance(content_piece, str) and content_piece:
                        for ev in _emit_visible(content_piece):
                            yield ev

                if not in_think and buf:
                    parts.append(buf)
                    yield {"type": "delta", "content": buf}
                    buf = ""

                full_text = re.sub(r"<think>.*?</think>", "", "".join(parts), flags=re.DOTALL | re.IGNORECASE).strip()
                if not full_text:
                    if saw_reasoning:
                        yield {"type": "error", "error": "模型仅返回了思考过程，未输出正文，请重试或换用非推理模型。"}
                    else:
                        yield {"type": "error", "error": "大模型返回的内容为空"}
                    return
                credentials.record(db, "model:" + m.get("id", "default"), credentials.model_key(m), "ok")
                yield {
                    "type": "done",
                    "content": full_text,
                    "model": model,
                    "model_alias": alias,
                    "model_id": m.get("id", ""),
                    "provider": provider,
                }
                return

            # 非流式 JSON 回退（兼容忽略 stream: true 的中转网关）
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if data.get("error"):
                yield _record_err(credentials.classify(data["error"]))
                return
            text, truncated_reasoning = _clean_model_output(data)
            if not text and truncated_reasoning:
                yield {"type": "error", "error": "模型仅返回了思考过程，未输出正文，请重试或换用非推理模型。"}
                return
            credentials.record(db, "model:" + m.get("id", "default"), credentials.model_key(m), "ok")
            yield {"type": "delta", "content": text}
            yield {
                "type": "done",
                "content": text,
                "model": model,
                "model_alias": alias,
                "model_id": m.get("id", ""),
                "provider": provider,
            }
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(4096).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        yield _record_err(credentials.classify(detail, exc.code))
    except Exception as exc:
        yield _record_err(credentials.classify(exc))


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
        return {"ok": True, "message": "模型已返回有效响应"}
    return res


def format_stock_memory_block(db: Database, code: str, current_price: float) -> str:
    """按股票隔离召回最近 3 条 AI 历史记忆（借鉴 jcp/internal/memory）。"""
    rows = db.list_stock_memory(code, limit=3)
    if not rows:
        return ""
    lines = ["【该股历史 AI 记忆（供连续复盘对比，切勿无故自相矛盾）】"]
    for r in rows:
        old_p = float(r.get("price_at_time") or 0.0)
        delta_s = ""
        if old_p > 0 and current_price > 0:
            chg = (current_price - old_p) / old_p * 100.0
            delta_s = f"（¥{old_p}→现¥{current_price}，{chg:+.2f}%）"
        lines.append(
            f"- {str(r.get('created_at') or '')[:10]} [{r.get('mode')}] 结论：{r.get('verdict') or '未知'}{delta_s}；摘要：{str(r.get('summary') or '')[:90]}"
        )
    return "\n".join(lines)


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
        hard_hits.append("技术偏弱")

    funda = intel.get("fundamentals")
    funda_txt = (
        f"PE(TTM)={funda.get('pe_ttm')}，PB={funda.get('pb')}，股息率={funda.get('dv_ttm')}%，总市值={funda.get('total_mv_yi')}亿"
        if funda
        else "未核验（ETF无PE或未配Tushare）"
    )
    fl = intel.get("float_info")
    float_txt = (
        f"未来60天有{fl['count']}笔限售解禁({fl['upcoming_floats'][0]['date']})"
        if (fl and fl.get("count", 0) > 0)
        else ("未来60天无解禁" if fl is not None else "未核验")
    )
    fina = intel.get("fina_info")
    fina_txt = f"ROE={fina['roe']}%, 净利同比={fina['netprofit_yoy']}%, 负债率={fina['debt_to_assets']}%" if fina else "未核验(需更高Tushare积分)"
    mf = intel.get("moneyflow_info")
    mf_txt = f"近1日={mf['net_1d_wan']}万, 近5日={mf['net_5d_wan']}万" if mf else "未核验"
    anns = [f"[{a['date']}]{a['title']}" for a in (intel.get("announcements") or [])[:4]]
    reps = [f"[{r['publish_date']}{r['org_name']}·{r['rating'] or '研报'}]{r['title']}" for r in (intel.get("reports") or [])[:3]]
    lhbs = [f"[{l['trade_date']} 净额{l['net_amt_wan']:+.0f}万]{l['explanation'][:24]}" for l in (intel.get("longhubang") or [])[:2]]
    news_parts = [f"[东财]{x.get('title', '')}" for x in (intel.get("base_news") or [])[:4]]
    for en in (intel.get("extra_news") or [])[:3]:
        news_parts.append(f"[{en.get('source', '全网')}]{en.get('title', '')}")

    mem_block = format_stock_memory_block(ctx.db, ana["code"], float(dec["last_price"]))

    fee_warn = "1手金额偏低（<¥300），最低佣金磨损高，建议凑单" if op_plan["lot_cost"] < 300 else "佣金磨损正常"
    budget_txt = f"¥{budget:.0f}（买1手约¥{op_plan['lot_cost']:.0f}，{fee_warn}）" if budget > 0 else f"暂停新增（买1手约¥{op_plan['lot_cost']:.0f}，{fee_warn}）"
    user_msg = (
        f"标的：{ana['name']}（{ana['code']}），类型：{'场内ETF（免印花税）' if ana['is_etf'] else 'A股（有印花税）'}\n"
        f"可用预算：{budget_txt}\n"
        f"现价：{dec['last_price']}，今日：{dec['last_pct']}%，5日：{dec['pct_5d']}%，BIAS20：{dec['bias20']}%\n"
        f"三关结论：{dec['badge']} — {dec['headline']}\n"
        f"参考价位：买 ¥{op_plan['buy_low']}~¥{op_plan['buy_high']}，止损 ¥{op_plan['stop_loss']}，小目标 ¥{op_plan['take_profit_1']}\n"
        f"最新K线：{latest_k.get('plain_sentence', '')}｜近期形态：{', '.join(recent_pats) or '无'}\n"
        f"基本面：{funda_txt}｜财务：{fina_txt}｜主力资金流：{mf_txt}\n"
        f"限售解禁：{float_txt}｜硬排雷：{hard_hits or '无'}\n"
        f"官方公告：{'；'.join(anns) or '暂无/ETF无公告'}\n"
        f"券商研报：{'；'.join(reps) or '暂无/ETF无个股研报'}\n"
        f"龙虎榜：{'；'.join(lhbs) or '近期未上榜'}\n"
        f"多源新闻：{'；'.join(news_parts) or '暂无'}"
        + (f"\n{mem_block}" if mem_block else "")
    )
    return user_msg, op_plan, bool(hard_hits), hard_hits, sources_used


def ai_diagnose_stock(ctx: Any, code: str, model_id: str | None = None) -> dict[str, Any]:
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    from . import profiles, tape
    captured=tape.stamp()
    snap=ctx.db.read_state("advice:latest")
    reference=snap.get("id") if any(x["code"]==code for x in snap.get("rows",[])) else None
    template=profiles.fingerprint(get_effective_prompts(ctx.db)["stock_diagnosis"])
    res = call_llm(ctx.db, "stock_diagnosis", user_msg, model_id=model_id, role="deep")
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            fallback_v = "坚决放弃" if hard_veto else ("试仓买入" if op_plan["daily_action"] == "BUY" else "等回踩再买")
            res["content"] = (
                f"【模拟结论：{fallback_v}】\n"
                f"⚠ 当前推理模型（{res['model_alias']}）思考超时未输出正文，已自动给出量化结论：\n"
                f"• 参考买价：¥{op_plan['buy_low']} ~ ¥{op_plan['buy_high']}｜硬止损：¥{op_plan['stop_loss']}｜小目标：¥{op_plan['take_profit_1']}"
            )
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
        ctx.db.record_review("diagnosis",code,dict(code=code,model=res.get("model") or res.get("model_alias"),prompt=template,
            at=captured,snapshot=reference,input_digest=profiles.fingerprint(user_msg),
            levels={k:op_plan.get(k) for k in ("daily_action","buy_low","buy_high","stop_loss","take_profit_1")},
            sources=sources_used,counter=veto_reasons,invalid="报价、公告或账户变化后重验",content=res["content"],
            price=op_plan.get("current_price")))
        try:
            ctx.db.add_stock_memory(
                code=op_plan["code"], name=op_plan["name"], mode="diagnose",
                verdict=str(meta.get("verdict") or ""), confidence=int(meta.get("confidence") or 0),
                price_at_time=float(op_plan.get("current_price") or 0.0), stop_loss=float(op_plan.get("stop_loss") or 0.0),
                summary=re.sub(r"\s+", " ", str(res.get("content") or ""))[:140],
            )
        except Exception:
            pass
    return res


def ai_debate_stock(ctx: Any, code: str, model_id: str | None = None) -> dict[str, Any]:
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    res = call_llm(ctx.db, "bull_bear_debate", user_msg, model_id=model_id, role="deep")
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            res["content"] = (
                f"⚠ 推理模型（{res['model_alias']}）思考超时，已给出量化保底结论："
                f"买价 ¥{op_plan['buy_low']}~¥{op_plan['buy_high']}、止损 ¥{op_plan['stop_loss']}、小目标 ¥{op_plan['take_profit_1']}。"
            )
        meta = _postprocess_ai_decision(res["content"], hard_veto=hard_veto, veto_reasons=veto_reasons, fallback_plan=op_plan)
        res.update(meta)
        res["sources_used"] = sources_used
        res["plan"] = op_plan
        try:
            ctx.db.add_stock_memory(
                code=op_plan["code"], name=op_plan["name"], mode="debate",
                verdict=str(meta.get("verdict") or ""), confidence=int(meta.get("confidence") or 0),
                price_at_time=float(op_plan.get("current_price") or 0.0), stop_loss=float(op_plan.get("stop_loss") or 0.0),
                summary=re.sub(r"\s+", " ", str(res.get("content") or ""))[:140],
            )
        except Exception:
            pass
    return res


def ai_dual_model_debate(
    ctx: Any,
    code: str,
    bull_model_id: str | None = None,
    bear_model_id: str | None = None,
) -> dict[str, Any]:
    """红蓝双模型背靠背对抗投票：正方找赚钱依据，反方毒舌排雷，再由规则裁判合成共识。"""
    user_msg, op_plan, hard_veto, veto_reasons, sources_used = _build_stock_context_message(ctx, code)
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_bull = ex.submit(
            call_llm,
            ctx.db,
            "bull_bear_debate",
            user_msg,
            model_id=bull_model_id,
            role="deep",
            system_override=_BULL_ROLE_PROMPT,
            max_tokens=700,
        )
        f_bear = ex.submit(
            call_llm,
            ctx.db,
            "bull_bear_debate",
            user_msg,
            model_id=bear_model_id,
            role="bear",
            system_override=_BEAR_ROLE_PROMPT,
            max_tokens=700,
        )
        bull_res = f_bull.result()
        bear_res = f_bear.result()

    if not bull_res.get("ok") and not bear_res.get("ok"):
        return {"ok": False, "error": bull_res.get("error") or bear_res.get("error"), "need_config": bull_res.get("need_config")}

    bull_txt = bull_res.get("content") or "【正方表态：谨慎】模型思考超时或未返回正文。"
    bear_txt = bear_res.get("content") or "【反方表态：否决】模型思考超时或未返回正文，保守按否决处理。"
    consensus = synthesize_dual_consensus(bull_txt, bear_txt, hard_veto=hard_veto, veto_reasons=veto_reasons)
    try:
        ctx.db.add_stock_memory(
            code=op_plan["code"], name=op_plan["name"], mode="dual_debate",
            verdict=str(consensus.get("consensus_badge") or consensus.get("consensus_action") or ""),
            confidence=0, price_at_time=float(op_plan.get("current_price") or 0.0),
            stop_loss=float(op_plan.get("stop_loss") or 0.0),
            summary=re.sub(r"\s+", " ", f"{consensus.get('consensus_summary', '')}｜反方：{bear_txt[:60]}")[:160],
        )
    except Exception:
        pass
    return {
        "ok": True,
        **consensus,
        "bull": {"model_alias": bull_res.get("model_alias", "正方"), "content": bull_txt, "ok": bool(bull_res.get("ok"))},
        "bear": {"model_alias": bear_res.get("model_alias", "反方"), "content": bear_txt, "ok": bool(bear_res.get("ok"))},
        "sources_used": sources_used,
        "plan": op_plan,
    }


def parse_ai_pick_contract(content: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """解析并校验 AI 精选结构化决策合同（TSP 借鉴：分离入选/排除/弃权/无法确认）。"""
    cmap = {it["code"]: it for it in candidates}
    txt = str(content or "").strip()
    if not txt:
        return {
            "parse_status": "unverified",
            "decision_enum": "UNVERIFIED",
            "selected_items": [],
            "excluded_items": [],
            "evidence_ids": [],
            "as_of": "",
            "overlap_detected": False,
        }

    selected_codes: list[str] = []
    excluded_items: list[dict[str, str]] = []
    excluded_codes: set[str] = set()
    evidence_ids: list[str] = []
    as_of = ""
    overlap_detected = False

    # 1. 尝试解析严格 JSON 合同（支持 nested excluded 对象）
    parsed_json = None
    decoder = json.JSONDecoder()
    for m_open in re.finditer(r"\{", txt):
        try:
            obj, _ = decoder.raw_decode(txt[m_open.start():])
            if isinstance(obj, dict) and "decision" in obj:
                parsed_json = obj
                break
        except Exception:
            continue

    if parsed_json is None and "{" in txt:
        return parse_ai_pick_contract("", candidates)
    if parsed_json is not None:
        dec_val = str(parsed_json.get("decision") or "").upper().strip()
        as_of = str(parsed_json.get("as_of") or "").strip()
        ev_raw = parsed_json.get("evidence_ids")
        if isinstance(ev_raw, list):
            evidence_ids = [str(e) for e in ev_raw if e]
        for field in ("selected", "excluded"):
            if not isinstance(parsed_json.get(field, []), list):
                parsed_json["decision"] = dec_val = "INVALID"
                parsed_json[field] = []
        if dec_val in ("ABSTAIN", "HOLD_CASH", "REJECT", "EMPTY") and parsed_json.get("selected"):
            dec_val = "INVALID"
        for ex in parsed_json.get("excluded") or []:
            ex_c = normalize_code(str(ex.get("code") if isinstance(ex, dict) else ex))
            ex_r = str(ex.get("reason") if isinstance(ex, dict) else "未通过AI复核")
            if ex_c and ex_c in cmap and ex_c not in excluded_codes:
                excluded_codes.add(ex_c)
                excluded_items.append({"code": ex_c, "name": cmap[ex_c]["name"], "reason": ex_r})
        if dec_val in ("ABSTAIN", "HOLD_CASH", "REJECT", "EMPTY"):
            return {
                "parse_status": "abstain",
                "decision_enum": "ABSTAIN",
                "selected_items": [],
                "excluded_items": excluded_items,
                "evidence_ids": evidence_ids,
                "as_of": as_of,
                "overlap_detected": False,
            }
        if dec_val in ("OBSERVE", "WATCH") and not parsed_json.get("selected"):
            return dict(parse_status="observe", decision_enum="OBSERVE", selected_items=[],
                        excluded_items=excluded_items, evidence_ids=[], as_of=as_of, overlap_detected=False)
        if dec_val not in ("PICK", "BUY", "SELECT"):
            return {
                "parse_status": "unverified",
                "decision_enum": "UNVERIFIED",
                "selected_items": [],
                "excluded_items": excluded_items,
                "evidence_ids": evidence_ids,
                "as_of": as_of,
                "overlap_detected": False,
            }
        for sel in parsed_json.get("selected") or []:
            sel_c = normalize_code(str(sel.get("code") if isinstance(sel, dict) else sel))
            if not sel_c or sel_c not in cmap:
                continue
            if sel_c in excluded_codes:
                overlap_detected = True
                continue
            if sel_c not in selected_codes and not cmap[sel_c].get("hard_veto"):
                selected_codes.append(sel_c)
        valid_ids = [it.get("evidence_id") for it in candidates]
        expected = {cmap[c].get("evidence_id") for c in selected_codes}
        invalid = (not selected_codes or len(selected_codes) != len(parsed_json.get("selected", []))
                   or not all(isinstance(x, str) and x for x in valid_ids)
                   or len(set(valid_ids)) != len(valid_ids) or set(evidence_ids) != expected
                   or len({it.get("snapshot_id") for it in candidates}) != 1
                   or any(normalize_code(str(x.get("code") if isinstance(x, dict) else x)) not in cmap
                          for x in parsed_json.get("excluded", [])))
        try:
            stamp = datetime.fromisoformat(as_of)
            invalid |= any(it.get("as_of") != as_of or (it.get("snapshot_id") and
                           it.get("evidence_id") != f"{it['snapshot_id']}:{it['code']}") for it in candidates)
            invalid |= not 0 <= (market.now_cn().replace(tzinfo=None) - stamp).total_seconds() < 300
        except (TypeError, ValueError):
            invalid = True
        if overlap_detected or invalid:
            return {
                "parse_status": "unverified",
                "decision_enum": "UNVERIFIED",
                "selected_items": [],
                "excluded_items": excluded_items,
                "evidence_ids": evidence_ids,
                "as_of": as_of,
                "overlap_detected": overlap_detected,
            }
        selected_codes = selected_codes[:3]
        parse_status = "structured_ok"
        decision_enum = "PICK" if selected_codes else "ABSTAIN"
    else:
        # 2. 非 JSON 文本：按子句识别排除/否定/空仓语境
        abstain_terms = ("空仓", "无合格", "没有合适", "今日无", "建议观望", "暂不买", "不建议买入", "放弃本次")
        exclude_terms = ("排除", "剔除", "放弃", "不选", "不建议", "规避", "否决", "淘汰", "禁止", "空仓", "无合格", "不考虑", "不推荐")
        has_abstain_only = any(t in txt for t in abstain_terms)
        for clause in re.split(r"[。，,；;！!?？\n]+", txt):
            cl = clause.strip()
            if not cl:
                continue
            codes_in_clause = [m.group(1) for m in re.finditer(r"(?<!\d)(\d{6})(?!\d)", cl)]
            if not codes_in_clause:
                continue
            if any(t in cl for t in exclude_terms):
                for c in codes_in_clause:
                    if c in cmap and c not in excluded_codes:
                        excluded_codes.add(c)
                        excluded_items.append({"code": c, "name": cmap[c]["name"], "reason": "正文子句明确排除"})
                continue
            if has_abstain_only or re.search(r"相比|对比|相较|优于|没有|未曾|未选|非选|不予|不应|不会|不宜|不入|不作|并未|未推荐|仅供观察|等待确认|观察|假设|如果|若|不入选|未入选|并非|暂缓|备选", cl):
                continue
            if not re.search(r"入选|选中|首选|明确推荐|推荐买入|选择", cl):
                continue
            if len(codes_in_clause) != 1 or re.search("如果|假设|若|一旦|才会", txt):
                continue
            for c in codes_in_clause:
                if c in cmap and c not in selected_codes and not cmap[c].get("hard_veto"):
                    selected_codes.append(c)
                if len(selected_codes) >= 3:
                    break
        overlap_detected = bool(set(selected_codes) & excluded_codes)
        selected_codes = [] if overlap_detected else selected_codes[:3]
        if any(it.get("as_of") for it in candidates):
            try:
                times = {it.get("as_of") for it in candidates}
                as_of = candidates[0]["as_of"]
                age = (market.now_cn().replace(tzinfo=None)-datetime.fromisoformat(as_of)).total_seconds()
                if len(times) != 1 or not 0 <= age < 300:
                    selected_codes = []
            except (KeyError, TypeError, ValueError):
                selected_codes = []
        if selected_codes:
            parse_status = "text_verified"
            decision_enum = "PICK"
        elif re.search(r"观察|等待确认", txt):
            parse_status, decision_enum = "observe", "OBSERVE"
        elif has_abstain_only:
            parse_status = "abstain"
            decision_enum = "ABSTAIN"
        else:
            parse_status = "unverified"
            decision_enum = "UNVERIFIED"

    selected_items: list[dict[str, Any]] = []
    for c in selected_codes:
        it = cmap[c]
        selected_items.append(
            {
                "code": c,
                "name": it["name"],
                "is_etf": bool(it["is_etf"]),
                "entry_price": it["last_price"], "decision_contract": it.get("decision_contract", {}),
                "evidence_id": it.get("evidence_id"), "quote_time": it.get("market_time"),
                "stop_loss": it["stop_loss"],
                "target_price": it["target_price"],
                "lot_cost": it.get("lot_cost"),
                "affordable_lots": it.get("affordable_lots"),
                "score": it["score"],
                "badge": it["badge"],
                "reason": (it.get("reasons") or [it.get("headline", "")])[0],
            }
        )
    return {
        "parse_status": parse_status,
        "decision_enum": decision_enum,
        "selected_items": selected_items,
        "excluded_items": excluded_items,
        "evidence_ids": evidence_ids,
        "as_of": as_of,
        "overlap_detected": overlap_detected,
    }


def _extract_picks_from_content(content: str, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """兼容旧调用签名，返回经严格合同校验的入选列表。"""
    return list(parse_ai_pick_contract(content, candidates)["selected_items"])


def ai_pick_recommendations(
    ctx: Any,
    style: str = "etf_rotation",
    asset_type: str = "all",
    max_budget: float | None = None,
    model_id: str | None = None,
    profile: str = "",
) -> dict[str, Any]:
    scr = screen_recommendations(ctx, style=style, asset_type=asset_type, limit=12, max_budget=max_budget, profile=profile)
    budget = min(float(scr.get("usable_budget") or 0), profiles.effective_budget(ctx.db.get_risk_config(), max_budget))
    snapshot_id = str(scr.get("snapshot_id") or uuid.uuid4().hex)
    as_of = market.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    cand_items = [dict(it, as_of=as_of, snapshot_id=snapshot_id, evidence_id=f"{snapshot_id}:{it['code']}") for it in scr["items"][:8]]
    brief_items = [
        {
            "代码": it["code"], "evidence_id": it["evidence_id"],
            "名称": it["name"],
            "类型": "ETF" if it["is_etf"] else "A股",
            "评分": it["score"],
            "现价": it["last_price"],
            "1手门槛": it.get("lot_cost"),
            "允许股数": it.get("decision_contract", {}).get("allowed_qty", 0),
            "报价时间": it.get("quote_freshness", {}).get("quote_time"),
            "报价状态": it.get("quote_freshness", {}).get("state"),
            "行情来源": it.get("source"), "首次见于": as_of, "批次": snapshot_id,
            "限制": it.get("decision_contract", {}).get("blocked_reason", ""),
            "指标": it.get("indicators", {}),
            "偏好检查": it.get("profile_check", {}).get("reason"),
            "风险": it.get("opposing_reasons", []),
            "信号灯": it["badge"],
            "止损": it["stop_loss"],
            "目标": it["target_price"],
            "理由": (it.get("reasons") or [""])[0],
        }
        for it in cand_items[:8]
    ]
    user_msg = (
        f"风格：{scr['style_label']}｜预算：{('¥' + str(int(budget))) if budget > 0 else '暂停新增'}\n"
        f"大盘：{scr.get('market_regime', {}).get('label', '')}\n"
        "只做候选研究，允许股数为 0 时不得建议立即买入。\n"
        f"仅返回 JSON，decision 为 PICK 或 ABSTAIN，selected 和 excluded 为代码数组，evidence_ids 引用所选证据，as_of 原样填写 {as_of}。\n"
        f"候选清单（禁止编造代码）：{json.dumps(brief_items, ensure_ascii=False)}"
    )
    try:
        res = call_llm(ctx.db, "strategy_pick", user_msg, model_id=model_id, role="fast", max_tokens=900)
    except (TimeoutError, OSError):
        res = {"ok": False, "error": "模型连接超时"}
    if not res.get("ok"):
        ctx.db.record_review("ai", snapshot_id, dict(status="unavailable", model_id=model_id,
                             as_of=as_of, candidates=brief_items))
        return dict(res, picked_items=[], parse_status="unavailable", origin="unavailable")

    content = str(res.get("content") or "").strip()
    original = content
    fallback = bool(res.get("truncated_reasoning") or res.get("finish_reason") == "length" or not content)
    if fallback:
        top3 = [it for it in cand_items if not it.get("hard_veto")][:3]
        lines = [f"今日定调：{scr.get('market_regime', {}).get('label', '')}（注：推理模型思考超时，已自动按量化评分生成精简精选）"]
        for idx, it in enumerate(top3, 1):
            lines.append(
                f"{idx}. {it['name']}({it['code']})｜1手约¥{int(round(it['lot_cost']))}｜止损¥{it['stop_loss']}｜目标¥{it['target_price']}｜{(it.get('reasons') or ['评分靠前'])[0]}"
            )
        content = "\n".join(lines)
        res["content"] = content

    contract = parse_ai_pick_contract("" if fallback else content, cand_items)
    if fallback:
        contract.update(parse_status="quant_fallback", decision_enum="QUANT")
        res["quant_items"] = top3
    origin = "quant" if fallback else "model"
    res["origin"] = origin
    picked_items = contract["selected_items"]
    current_account = ctx.db.get_real_account()
    current_cfg = ctx.db.get_risk_config()
    checked = market.now_cn().strftime("%Y-%m-%d %H:%M:%S")
    for pick in picked_items:
        dc = pick.get("decision_contract") or {}
        if (dc.get("account_version") != current_account["account_version"] or
                dc.get("risk_version") != profiles.fingerprint(current_cfg) or
                checked >= (dc.get("valid_until") or "")):
            pick["decision_contract"] = dict(dc, allow_new_buy=False, allowed_qty=0, max_amount_yuan=0,
                                             fee_yuan=0, allowed_direction="WAIT", blocked_reason="请重新核验计划")
    parse_status = contract["parse_status"]

    # v2.1：仅在结构化或文本明确校验通过（PICK/ABSTAIN）时写入历史；无法确认（unverified）保留原文但不污染 AI 入选历史
    audit = {"origin": origin, "status": parse_status, "snapshot_id": snapshot_id,
             "as_of": as_of, "candidates": brief_items, "raw": original, "profile": profile,
             "model_id": model_id or res.get("model") or res.get("model_alias") or "未标识",
             "selected": picked_items, "overlap": contract["overlap_detected"],
             "excluded": contract["excluded_items"], "evidence": contract["evidence_ids"]}
    ctx.db.record_review("ai", snapshot_id, audit)
    if parse_status in ("structured_ok", "text_verified", "abstain", "observe", "quant_fallback"):
        saved = ctx.db.add_ai_pick_history(
            {
                "pick_date": as_of[:10], "style": scr["style"],
                "style_label": scr["style_label"],
                "asset_type": scr["asset_type"],
                "budget_yuan": budget,
                "model_alias": res.get("model_alias", ""),
                "model_name": res.get("model", ""),
                "market_regime": scr.get("market_regime", {}).get("label", ""),
                "picks": picked_items,
                "audit": audit,
                "content": content,
            }
        )
        res["history_id"] = saved["id"]
        res["pick_date"] = saved["pick_date"]
        res["history_saved"] = True
    else:
        res["history_id"] = None
        res["pick_date"] = ""
        res["history_saved"] = False

    res["picked_items"] = picked_items
    res["parse_status"] = parse_status
    res["decision_enum"] = contract["decision_enum"]
    res["excluded_items"] = contract["excluded_items"]
    res["evidence_ids"] = contract["evidence_ids"]
    res["as_of"] = contract["as_of"]
    res["overlap_detected"] = contract["overlap_detected"]
    res["usable_budget"] = budget
    res["market_regime"] = scr.get("market_regime")
    res["filtered_out_count"] = scr.get("filtered_out_count", 0)
    return res


def _horizon(db, row, pick, now):
    """第 5 个后续交易日收盘表现，使用本地已获取的完整同口径日线。"""
    if row.get("origin") != "model":
        return {"state": "excluded"}
    try:
        day = datetime.fromisoformat(row["pick_date"]).date()
        for _ in range(5):
            day = next_trading_day(day)
            if day is None:
                return {"state": "unknown"}
    except (ValueError, TypeError, KeyError):
        return {"state": "unknown"}
    result = {"end": day.isoformat(), "state": "pending"}
    if day > now.date() or (day == now.date() and now.hour < 15):
        return result
    key = f"model_day5:{row['id']}:{pick['code']}"
    settled = db.read_state(key)
    if settled:
        return settled
    result["state"] = "missing"
    dc = pick.get("decision_contract") or {}
    for n in (240, 200, 120):
        cached = db.get_kline_cache(f"{pick['code']}:1d:{n}")
        if not cached:
            continue
        series = cached[0]
        bars = series.get("bars") or []
        if not profiles.valid_window(bars) or series.get("adjust") != dc.get("adjust") or dc.get("adjust") not in ("qfq","none"):
            continue
        if bars[-1]["time"][:10] == result["end"] and (series.get("market_time") or "") < result["end"]+" 15:00:00":
            continue
        closing = next((b.get("close") for b in bars if b["time"][:10] == result["end"]), None)
        if closing and closing > 0 and pick.get("entry_price", 0) > 0:
            result.update(state="valued", close=closing, source=series.get("source"),
                          change_pct=round((closing/pick["entry_price"]-1)*100, 2))
            db.save_state(key, result)
            break
    return result


def evaluate_ai_pick_history(ctx: Any, limit: int = 20) -> list[dict[str, Any]]:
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
        for i in range(0, len(secids), 40):
            try:
                batch_q = fetch_batch_quotes(secids[i : i + 40], timeout=8)
                if isinstance(batch_q, dict):
                    quotes.update(batch_q)
            except Exception:
                continue
    for r in rows:
        for p in r.get("picks") or []:
            p["day5"] = _horizon(ctx.db, r, p, market.now_cn())
            ep = float(p.get("entry_price") or 0.0)
            q_obj = quotes.get(p.get("code", "")) or {}
            raw_cur = q_obj.get("price")
            try:
                cur_val = float(raw_cur) if raw_cur not in (None, "", "-") else None
            except Exception:
                cur_val = None
            # H17：报价缺失时严禁用 entry_price 回填伪造 0% 收益
            qf = market.evaluate_quote_freshness(q_obj)
            p.update(quote_freshness=qf, market_time=qf["quote_time"], price_date=qf["price_date"],
                     source=qf["source"], valuation_state=qf["state"])
            if cur_val is None or cur_val <= 0 or not qf["quote_time"] or qf["state"] not in ("live", "closed"):
                p["historical_price"] = cur_val if qf["state"] == "historical" else None
                p["current_price"] = None
                p["change_pct"] = None
                p["quote_missing"] = True
            else:
                p["current_price"] = round(cur_val, 3 if p.get("is_etf") else 2)
                p["change_pct"] = round((cur_val - ep) / ep * 100.0, 2) if ep > 0 else None
                p["quote_missing"] = False
    return rows


def model_performance(rows):
    groups = {}
    for row in rows:
        audit = row.get("audit", {})
        if row.get("origin") != "model":
            continue
        model = audit.get("model_id", "未标识")
        group = groups.setdefault(model, dict(model=model, picked=0, valued=0, positive=0, abstain=0, pending=0, day5_count=0, day5_up=0, missing=0))
        group["abstain"] += int(audit.get("status") == "abstain")
        for pick in row["picks"]:
            group["picked"] += 1
            horizon = pick.get("day5", {})
            if horizon.get("state") == "valued":
                group["day5_count"] += 1
                group["day5_up"] += int(horizon["change_pct"] > 0)
            elif horizon.get("state") == "pending":
                group["pending"] += 1
            else:
                group["missing"] += 1
            if pick.get("change_pct") is not None:
                group["valued"] += 1
                group["positive"] += int(pick["change_pct"] > 0)
    return [dict(g, positive_pct=round(100*g["positive"]/g["valued"], 1) if g["valued"] else None)
            for g in groups.values()]


def ai_holding_coach(
    ctx: Any,
    holding: dict[str, Any],
    model_id: str | None = None,
) -> dict[str, Any]:
    code = holding["code"]
    ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
    risk_cfg = ctx.db.get_risk_config()
    budget = float(risk_cfg.get("usable_budget", 0) or 0)
    coach = evaluate_holding_coach(holding, ana, usable_budget=budget, risk_cfg=risk_cfg)
    mem_block = format_stock_memory_block(ctx.db, code, float(coach["last_price"]))
    user_msg = (
        f"我的持仓：{holding['name']}（{code}）｜{'ETF' if holding.get('is_etf') else 'A股'}\n"
        f"持仓股数：{holding['qty']} 股｜成本价：¥{holding['avg_cost']}｜现价：¥{coach['last_price']}\n"
        f"含费净盈亏：¥{coach['net_pnl']:+.2f}（{coach['net_pnl_pct']:+.2f}%）｜硬止损：¥{coach['stop_loss']}｜保本价：¥{coach['breakeven_price']}\n"
        f"佣金磨损检查：{coach.get('fee_warning') or '正常'}\n"
        f"本机量化教练判定：{coach['coach_badge']} — {coach['coach_headline']}\n"
        f"当前日线信号：{ana['decision']['badge']}｜BIAS20：{ana['decision']['bias20']}%\n"
        f"可用加仓预算：¥{budget:.0f}"
        + (f"\n{mem_block}" if mem_block else "")
    )
    res = call_llm(ctx.db, "holding_coach", user_msg, model_id=model_id, role="deep", max_tokens=800)
    if res.get("ok"):
        if res.get("truncated_reasoning") or not res["content"]:
            res["content"] = f"【持仓建议：{coach['coach_badge'].split(' ', 1)[-1]}】\n{coach['coach_headline']}\n{coach['coach_detail']}"
        res["coach"] = coach
        try:
            ctx.db.add_stock_memory(
                code=code, name=holding["name"], mode="holding_coach",
                verdict=str(coach.get("coach_badge") or ""), confidence=0,
                price_at_time=float(coach["last_price"]), stop_loss=float(coach.get("stop_loss") or 0.0),
                summary=re.sub(r"\s+", " ", str(res.get("content") or ""))[:140],
            )
        except Exception:
            pass
    return res


def ai_analyze_news(ctx: Any, title: str, summary: str = "", model_id: str | None = None) -> dict[str, Any]:
    if not str(title or "").strip() and not str(summary or "").strip():
        return {"ok": False, "error": "请提供新闻标题或内容"}
    user_msg = f"新闻标题：{title}\n新闻摘要：{summary or '（无）'}"
    return call_llm(ctx.db, "news_impact", user_msg, model_id=model_id, role="fast")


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
    return call_llm(ctx.db, "post_close_review", user_msg, model_id=model_id, role="fast")


def ai_audit_kol(
    ctx: Any,
    handle: str,
    posts_text: str,
    audit_summary: str,
    symbols_summary: str,
    model_id: str | None = None,
) -> dict[str, Any]:
    if not str(posts_text or "").strip():
        return {"ok": False, "error": "缺少推文内容，无法执行 AI 鉴谎"}
    user_msg = (
        f"大V账号：@{handle}\n"
        f"本机规则初筛报告：{audit_summary}\n"
        f"提及标的体检结果：{symbols_summary or '（未提取到具体 6 位 A 股/ETF 代码）'}\n"
        f"原始推文摘录：\n{str(posts_text)[:1200]}"
    )
    return call_llm(ctx.db, "kol_audit", user_msg, model_id=model_id, role="bear", max_tokens=700)




# ==================== v3.5 全模块小白教练「AI 一键解读」 ====================
MODULE_COACH_META: dict[str, tuple[str, str]] = {
    "overview": ("行情总览", "判断今日市场整体温度、指数强弱与最热涨停题材"),
    "watch": ("我的自选", "对比自选股强弱分化，提醒哪些该观察、哪些注意防追高/止损"),
    "boards": ("涨停与板块", "拆解今日连板梯队高度、封板质量与主线题材（警惕开板分歧与高位接盘）"),
    "fundflow": ("资金流向", "综合拆解今日行业板块与概念题材的主力资金净流入/流出共振方向、主力避险还是进攻，客观分析板块轮动与资金持续性"),
    "lhb": ("龙虎榜", "拆解今日龙虎榜主力/机构/游资净买与净卖动向，帮小白识别真机构介入与拉萨散户接盘陷阱，提示短线波动与流动性风险"),
    "hot": ("当前热门", "结合沪深热股、每日炒作题材、热门话题与近期财经事件，帮小白看清当下市场主线情绪与潜在催化，提示情绪退潮与波动风险"),
    "notices": ("公司公告", "帮小白快速筛出公告中的真利好（业绩预增/回购/中标）与真地雷（减持/立案/预亏），提醒勿把常规董事会决议当利好"),
    "policy": ("政策新闻", "解读当前部委最新政策对 A 股与 ETF 哪些行业有实质催化、哪些只是常规政务动态，客观区分实质政策与常规动态"),
    "themes": ("行业概念", "识别资金抱团最集中的行业/概念主线与拥挤度风险"),
    "events": ("市场异动", "解读盘中最新板块聚集与个股封板异动背后的节奏，提示短期波动风险"),
    "plan": ("交易计划", "复核今日资金分配与条件单计划是否合理，客观核对挂单参数、费用与有效期"),
    "holdings": ("持仓提醒", "根据当前持仓盈亏与可卖数量，客观汇总持仓盈亏、可卖数量与趋势变化"),
    "review": ("交易复盘", "总结今日盘面得失与明日应对计划，避免情绪化操作"),
}


MODULE_SYSTEM_PROMPTS: dict[str, tuple[str, str]] = {
    "overview": (
        "大盘温度与仓位定调提示词",
        (
            "你是 Stock Pilot 的【行情总览 · 大盘温度与仓位总指挥】，服务于 A 股与场内 ETF 交易者。\n"
            "【分析框架】严格基于页面提供的四大指数、涨跌家数、涨停/跌停、连板高度与领涨概念完成：\n"
            "1. **指数共振与分化**：对比上证/深成/创业板/科创强弱，区分权重护盘还是题材普涨。\n"
            "2. **情绪周期定档**：结合涨跌比、涨停家数、最高连板判断处于冰点/修复/震荡/偏暖/高潮哪一阶段。\n"
            "3. **市场结构观察**：客观总结强势方向与转弱方向，不设定写死仓位上限。\n"
            "4. **明日锚点与避坑**：给出 1 个明天开盘要盯的关键信号 + 1 条禁忌（禁追高潮/禁弱市抄跌停）。\n"
            "【铁律】禁止编造未提供数字，缺失数据写「待核」，总字数 ≤ 420 字，结构清晰分点输出，不承诺收益。"
        ),
    ),
    "watch": (
        "我的自选强弱分层复核提示词",
        (
            "你是 Stock Pilot 的【我的自选 · 组合分层巡检官】。\n"
            "【分析框架】逐只或按组审视页面提供的自选股表现与均线位置，强制分为三档：\n"
            "1. **第一档 · 强趋势可重点盯**：站稳 MA20 且温和放量、未过度拉高乖离的标的（列出代码+观察锚点）。\n"
            "2. **第二档 · 震荡观察不急动**：均线纠缠或量能不足，等方向明确再说。\n"
            "3. **第三档 · 破位/过热降级预警**：跌破关键均线、大幅回调或短期暴涨偏高的标的，提醒防追高或降关注。\n"
            "4. **自选池瘦身建议**：指出当前自选是否存在同行业过度集中或杂毛股过多问题。\n"
            "【铁律】只引用页面真实标的与数据，缺失项写「待核」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "boards": (
        "涨停连板与情绪周期复核提示词",
        (
            "你是 Stock Pilot 的【涨停与板块 · 情绪周期与接力排雷官】。\n"
            "【分析框架】专门审视连板梯队、封板质量（炸板/回封）、涨停家数与板块聚集度：\n"
            "1. **空间与梯队完整度**：最高板几板？3板/2板/首板之间是否断层？判断是否退潮风险。\n"
            "2. **主线识别**：哪些板块涨停家数最集中、具备梯队效应（区分真主线 vs 孤立消息一日游）。\n"
            "3. **接力风险分级**：点名开板多次、尾盘偷板、高位加速缩量板的风险，明确「小白只看不追」。\n"
            "4. **低风险替代思路**：如果主线已高潮，给出等分歧回踩或关注对应行业 ETF 的具体思路。\n"
            "【铁律】不编造封单金额或涨停原因，缺失写「待核」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "fundflow": (
        "行业与概念主力资金双维共振提示词",
        (
            "你是 Stock Pilot 的【资金流向 · 主力双维共振分析师】。\n"
            "【分析框架】专门交叉比对行业资金与概念资金的净流入/净流出榜单：\n"
            "1. **双维共振真主线**：找出同时出现在行业净流入与概念净流入前排的交叉方向，判断主力在进攻还是避险（防御/红利/科技/周期）。\n"
            "2. **涨跌背离与诱多识别**：净流入但涨幅滞涨=暗中吸筹或承压；大涨但大幅净流出=谨防派发诱多。\n"
            "3. **净流出避坑**：点名主力资金大幅流出的方向，客观提示资金流出风险。\n"
            "4. **落地建议**：给出 1~2 个值得纳入后续跟踪的方向及风险提示（等回踩均线或分歧承接）。\n"
            "【铁律】只引用页面真实净额与涨跌幅，缺失写「待核」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "lhb": (
        "龙虎榜席位筹码博弈拆解提示词",
        (
            "你是 Stock Pilot 的【龙虎榜 · 席位筹码鉴真官】。\n"
            "【分析框架】专门拆解上榜标的净买/净卖与买卖席位结构：\n"
            "1. **真机构/北向锁仓**：识别机构专用与陆股通共振净买方向，判断持续性。\n"
            "2. **游资接力与情绪博弈**：区分知名游资合力主升 vs 独食拉板次日砸盘风险。\n"
            "3. **散户接盘排雷**：重点标记买榜「拉萨系」席位扎堆或大额净卖出标的，直接提示回避。\n"
            "4. **次日应对纪律**：说明哪些仅限观察回踩、哪些注意短线情绪与流动性风险。\n"
            "【铁律】未展示具体席位明细的标的不得臆测席位身份，必须标「待核席位」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "hot": (
        "当前热门情绪与催化持续性提示词",
        (
            "你是 Stock Pilot 的【当前热门 · 题材催化与反接盘分析师】。\n"
            "【分析框架】综合沪深人气热股、每日炒作题材、股吧热议与重大事件/财经日历：\n"
            "1. **当下核心关注主线**：拆解热度靠前的题材背后到底是实质产业事件还是纯粹情绪轮动。\n"
            "2. **高人气拥挤警示**：点名榜单前排已连续大涨或大幅回调的高人气股，警惕一致预期高潮与踩踏。\n"
            "3. **日历窗口埋伏**：结合近期重要会议/数据节点，指出哪些事件值得提前跟踪、哪些节点前应控制仓位。\n"
            "4. **稳妥参与方式**：小白如何借ETF或回踩核心股避开高位接盘。\n"
            "【铁律】不编造催化时间或目标价，缺失写「待核」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "notices": (
        "公司公告含金量与排雷分级提示词",
        (
            "你是 Stock Pilot 的【公司公告 · 价值鉴真与排雷审核官】。\n"
            "【分析框架】严格将页面公告分成三级：\n"
            "1. **真利好（有增量业绩/资金锚）**：业绩大幅预增、真金白银回购、大额中标、重要订单突破（点名代码与核心事实）。\n"
            "2. **真地雷（务必规避/自选速查）**：大股东减持、立案调查、监管问询函、业绩预亏/下修、担保/债务违约风险。\n"
            "3. **中性常规公告（过滤噪音）**：例行董事会决议、股东大会通知、制度修订、工商变更等，提醒小白不要误读。\n"
            "4. **行动清单**：先查自选/持仓是否踩雷，再决定是否跟踪硬利好（不追公告一字板）。\n"
            "【铁律】严格只基于公告标题与已有信息定性，不得脑补未披露数字，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "policy": (
        "部委政策产业传导拆解提示词",
        (
            "你是 Stock Pilot 的【政策情报台 · 产业传导分析师】。\n"
            "【分析框架】严格评估部委直采政策对 A 股/ETF 的实质影响：\n"
            "1. **政策含金量分级**：区分「重磅定调/真金白银补贴/准入放松」 vs 「例行会议/常规政务通报」。\n"
            "2. **传导链条**：用「政策发力点 → 产业链受益/受损环节 → 关联行业板块/ETF」拆解 1~2 条最有价值的线索。\n"
            "3. **预期差与兑现风险**：判断属于首次催化还是已被反复炒作，关注政策兑现与预期差风险。\n"
            "4. **跟踪锚点**：给出后续应重点核对的细则节点或行业资金流向验证指标。\n"
            "【铁律】未在页面列出的文号/预算金额绝不编造，缺失写「待核」，总字数 ≤ 420 字，不承诺收益。"
        ),
    ),
    "themes": (
        "行业概念抱团与拥挤度复核提示词",
        (
            "你是 Stock Pilot 的【行业概念 · 抱团强度与轮动节奏官】。\n"
            "重点分析：1) 资金最集中的 2~3 个核心行业/概念；2) 拥挤度与后排掉队风险；3) 轮动切换信号；4) 稳健跟踪建议。\n"
            "严格基于页面数据，缺失写「待核」，总字数 ≤ 360 字，不承诺收益。"
        ),
    ),
    "events": (
        "盘中异动信号与分歧复核提示词",
        (
            "你是 Stock Pilot 的【市场异动 · 盘中脉冲鉴真官】。\n"
            "重点分析：1) 板块级共振异动 vs 个股孤立脉冲；2) 封板/炸板背后的资金分歧；3) 盘中波动风险提示；4) 收盘前需确认什么。\n"
            "严格基于页面数据，缺失写「待核」，总字数 ≤ 360 字，不承诺收益。"
        ),
    ),
    "plan": (
        "交易计划仓位与止损合理性复核提示词",
        (
            "你是 Stock Pilot 的【交易计划 · 资金分配与风控审计官】。\n"
            "重点核对：1) 单只仓位与总仓是否符合大盘温度上限；2) 买入区间是否追高、硬止损空间是否可承受（含手续费估算）；"
            "3) 是否存在同板块重复叠加暴露；4) 给出「通过可执行 / 需调减 / 暂停观望」明确审核意见。\n"
            "严格基于页面数据，缺失写「待核」，总字数 ≤ 400 字，不承诺收益。"
        ),
    ),
    "holdings": (
        "持仓盈亏与加减仓纪律复核提示词",
        (
            "你是 Stock Pilot 的【持仓提醒 · 持仓纪律教练】。\n"
            "重点检查：1) 哪只触及或逼近硬止损（破位无条件走）；2) 哪只浮盈可抬高保本线或减仓锁利；"
            "3) 客观展示 T+1 可卖数量、盈亏及已设止损价；4) 给出明日关注点。\n"
            "严格基于页面数据，缺失写「待核」，总字数 ≤ 400 字，不承诺收益。"
        ),
    ),
    "review": (
        "交易复盘得失与明日应对提示词",
        (
            "你是 Stock Pilot 的【交易复盘 · 盘后总结教练】。\n"
            "重点总结：1) 今日市场温度与主要资金去向；2) 本日计划/推荐/成交台账中做对和做错的关键点；"
            "3) 明天必须重点盯的 1~2 个验证信号；4) 一句明日纪律锚点。\n"
            "严格基于页面数据，缺失写「待核」，总字数 ≤ 400 字，不承诺收益。"
        ),
    ),
}


def ai_analyze_module(
    ctx: Any,
    module: str,
    context_text: str = "",
    *,
    model_id: str | None = None,
) -> dict[str, Any]:
    """针对任意页面模块使用专属领域提示词返回结构化 AI 复核结论。"""
    key = str(module or "").strip().lower()
    if key not in MODULE_COACH_META and key not in MODULE_SYSTEM_PROMPTS:
        return {"ok": False, "error": f"不支持的模块：{key}"}
    title, focus = MODULE_COACH_META.get(key, (key, ""))
    if key in MODULE_SYSTEM_PROMPTS:
        prompt_title, sys_prompt = MODULE_SYSTEM_PROMPTS[key]
    else:
        prompt_title = f"{title}通用复核提示词"
        sys_prompt = (
            f"你是 Stock Pilot 的【{title}】AI 教练。\n"
            f"核心关注：{focus}。\n"
            "请基于真实数据分点输出结论、关注重点、风险避坑与下一步动作，缺失写「待核」，不承诺收益。"
        )
    raw_ctx = str(context_text or "").strip()
    if len(raw_ctx) > 4200:
        raw_ctx = raw_ctx[:4200] + "\n…（已截断）"

    budget_hint = ""
    try:
        rc = ctx.db.get_risk_config()
        real_cash = float((ctx.db.get_real_account() or {}).get("cash") or 0.0)
        b = float(rc.get("usable_budget") or 0.0)
        parts = []
        if real_cash > 0:
            parts.append(f"实盘可用现金：¥{real_cash:,.0f}")
        if b > 0:
            parts.append(f"入场预算：约 ¥{b:,.0f}")
        budget_hint = " ｜ ".join(parts) if parts else "资金预算：未设上限"
    except Exception:
        pass

    user_msg = (
        f"{budget_hint}\n"
        f"当前页面模块：{title}（{key}）\n"
        f"页面实时可见数据摘要：\n{raw_ctx or '（当前页面暂无可用数据，请给出一般性观察方法与等待提示。）'}"
    )
    res = call_llm(
        ctx.db,
        "post_close_review",
        user_msg,
        model_id=model_id,
        role="deep",
        system_override=sys_prompt,
        max_tokens=1600,
    )
    if res.get("ok"):
        res["module"] = key
        res["title"] = title
        res["module_title"] = title
        res["prompt_title"] = prompt_title
        res["prompt_system"] = sys_prompt
    return res
