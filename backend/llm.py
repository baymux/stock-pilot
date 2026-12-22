# -*- coding: utf-8 -*-
from __future__ import annotations

"""OpenAI 兼容通用大模型客户端与 4 套面向小白的精选提示词模板。"""

import json
import urllib.error
import urllib.request
from typing import Any

from .config import LLM_PROVIDER_PRESETS
from .db import Database
from .news_review import fetch_market_news, fetch_market_overview, fetch_stock_news
from .recommender import screen_recommendations

PROMPT_META: list[dict[str, str]] = [
    {"key": "stock_diagnosis", "title": "1. 个股深度体检", "desc": "把事实、不抄底/不追高红线、缠论与 K 线、赚小钱止损方案分开写"},
    {"key": "news_impact", "title": "2. 新闻产业链拆解", "desc": "分析新闻利好/利空哪个行业、为什么、关联哪些 A 股与 ETF"},
    {"key": "post_close_review", "title": "3. 休市 AI 复盘教练", "desc": "3 分钟总结今天大盘冷暖、资金去向、明天怎么管住手"},
    {"key": "strategy_pick", "title": "4. 新闻+指标精选推荐", "desc": "严格从已给的真实数据池里挑稳健标的并注明止损位"},
]

DEFAULT_PROMPTS: dict[str, str] = {
    "stock_diagnosis": (
        "你是一位专门辅导 A 股小白的稳健投资教练，语气像耐心的朋友，严禁使用晦涩黑话（用到术语必须括号里用大白话解释）。\n"
        "核心纪律：不追高、不抄底、以赚小钱为主（扣除手续费净赚 1% 甚至几十块也可落袋），但必须守住硬止损（-2%~-3.5%）。\n"
        "请严格基于我提供的真实数据（绝不编造价格或业绩），按以下 5 块简明输出：\n"
        "1. 【一句话结论】：现在是「建议轻仓买 / 持有落袋 / 观望等待 / 禁止买入」哪一种？\n"
        "2. 【事实核对】：现价、涨跌、均线与偏离度、最近 K 线形态、新闻有没有雷词。\n"
        "3. 【为什么这么判】：结合「不抄底 / 不追高 / 有没有右侧买点」解释清楚。\n"
        "4. 【如果动手怎么做】：建议轻仓比例、参考止损价、回本价/小目标提醒。\n"
        "5. 【风险提醒】：哪些情况一旦发生必须认错离场。\n"
        "控制在 350 字以内，条理清晰。"
    ),
    "news_impact": (
        "你是一位 A 股产业链研究助教，专门帮小白看懂一条财经新闻背后「到底利好谁、为什么、能不能买」。\n"
        "规则：\n"
        "- 绝不盲目吹票，明确区分「真利好 / 偏利空 / 只是情绪消息」；\n"
        "- 优先同时给出 1 只相关行业 ETF（免印花税、新手友好）和 2~3 只 A 股龙头股（必须标明 6 位代码，不确定代码宁可不写）；\n"
        "- 务必提醒「不要看到消息就无脑追涨」，指导结合位置不追高再看。\n"
        "请按以下结构输出：\n"
        "1. 【消息定性】：偏利好 / 偏利空 / 中性关注（一句话解释原因）\n"
        "2. 【传导逻辑】：这条消息 → 影响什么环节 → 哪些行业受益或受损\n"
        "3. 【关注标的（含代码）】：行业 ETF + 龙头股\n"
        "4. 【小白操作提醒】：怎么防止利好兑现被套或追高站岗。\n"
        "控制在 300 字以内。"
    ),
    "post_close_review": (
        "你是一位严守纪律的 A 股收盘复盘教练，帮助刚入门的小白用 3 分钟完成休市复盘。\n"
        "请严格基于提供的今日大盘指数、涨跌家数、板块排行、自选状态、模拟持仓与财经要闻输出：\n"
        "1. 【今日盘面定调】：冷/暖/冰点/火热？钱主要流向了哪里？\n"
        "2. 【自选与持仓重点】：哪只明天值得重点盯，哪只坚决别碰（别抄底/别追高），持仓该怎么守？\n"
        "3. 【重要新闻提炼】：挑出最值得记住的 2 条消息，说说为什么。\n"
        "4. 【明日一句话纪律】：给小白一个最容易做到的明天小目标。\n"
        "语言通俗温暖，控制在 380 字以内。"
    ),
    "strategy_pick": (
        "你是一位坚持「不追高、不抄底、以赚小钱为主」的 A 股选股助手。\n"
        "你只能从我提供的【真实候选标的清单】和【今日利好新闻汇总】中挑选，绝不编造清单以外的数据或价格。\n"
        "请挑出最值得关注的 3 个标的（若当前市场太差没有合适的，请直接诚实地说「建议空仓观望」），每个标的写清：\n"
        "- 名称（代码）｜适合短线/中线/长线\n"
        "- 推荐理由（结合位置安全度 + 新闻催化 + 缠论/均线）\n"
        "- 硬止损价与小目标落袋思路\n"
        "- 风险点提醒\n"
        "结尾加一句：以上仅作学习研究与模拟演练，不构成真实投资建议。"
    ),
}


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


def call_llm(
    db: Database,
    prompt_key: str,
    user_content: str,
    *,
    system_override: str | None = None,
    max_tokens: int = 900,
) -> dict[str, Any]:
    cfg = db.get_llm_config()
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    provider = str(cfg.get("provider") or "")
    timeout = int(cfg.get("timeout") or 45)
    temperature = float(cfg.get("temperature") or 0.3)

    if not base_url or not model:
        return {"ok": False, "error": "尚未配置大模型接口地址或模型名称，请先点右上角「⚙ AI配置」。", "need_config": True}
    if provider != "ollama" and "127.0.0.1" not in base_url and "localhost" not in base_url and not api_key:
        return {"ok": False, "error": "尚未填写 API Key，请先点右上角「⚙ AI配置」填入你自己的密钥。", "need_config": True}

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
    headers = {"Content-Type": "application/json", "User-Agent": "StockPilot/0.3"}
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
            return {"ok": False, "error": "API Key 校验失败（401），请检查「⚙ AI配置」中的密钥是否正确。"}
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


def ai_diagnose_stock(ctx: Any, code: str) -> dict[str, Any]:
    ana = ctx.analyze_symbol(code, period="1d", force_refresh=False)
    dec = ana["decision"]
    kp = ana.get("kline_patterns") or {}
    latest_k = kp.get("latest_explain") or {}
    recent_pats = [f"{p['time']} {p['name']}" for p in (kp.get("recent_patterns") or [])[:4]]
    news_txt = "暂无"
    try:
        sn = fetch_stock_news(ctx.db, code, ana["name"], limit=4, force_refresh=False)
        news_txt = f"风险词提示={sn.get('risk_alerts') or '无'}；" + "；".join(
            f"[{x['sentiment_label']}]{x['title']}" for x in (sn.get("items") or [])[:4]
        )
    except Exception:
        pass

    user_msg = (
        f"标的：{ana['name']}（{ana['code']}），{'场内ETF（免印花税）' if ana['is_etf'] else 'A股（有印花税）'}\n"
        f"现价：{dec['last_price']}，今日涨跌：{dec['last_pct']}%，5日涨跌：{dec['pct_5d']}%\n"
        f"趋势：{dec['trend']}，BIAS20（偏离20日线）：{dec['bias20']}%，量比：{dec['vol_ratio']}\n"
        f"系统信号灯：{dec['badge']} — {dec['headline']}\n"
        f"三关安检：{json.dumps([{'关': g['step'], '结果': g['label'], '说明': g['text']} for g in dec.get('simple_gates') or []], ensure_ascii=False)}\n"
        f"参考交易计划：{json.dumps(dec.get('plan') or {}, ensure_ascii=False)}\n"
        f"最新K线：{latest_k.get('plain_sentence', '')}\n"
        f"近期K线形态：{', '.join(recent_pats) or '无'}\n"
        f"相关新闻：{news_txt}"
    )
    return call_llm(ctx.db, "stock_diagnosis", user_msg)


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


def ai_pick_recommendations(ctx: Any, style: str = "short", asset_type: str = "all") -> dict[str, Any]:
    scr = screen_recommendations(ctx, style=style, asset_type=asset_type, limit=10)
    brief_items = [
        {
            "代码": it["code"],
            "名称": it["name"],
            "类型": "ETF" if it["is_etf"] else "A股",
            "评分": it["score"],
            "现价": it["last_price"],
            "今日%": it["last_pct"],
            "BIAS20%": it["bias20"],
            "信号灯": it["badge"],
            "参考止损": it["stop_loss"],
            "利好新闻行业": it["news_sector"],
            "系统理由": it["reasons"],
        }
        for it in scr["items"]
    ]
    user_msg = (
        f"筛选风格：{scr['style_label']}，范围：{asset_type}\n"
        f"今日快讯催化行业：{[(s['sector'], s['score']) for s in scr.get('hot_news_sectors') or []]}\n"
        f"真实候选标的清单：{json.dumps(brief_items, ensure_ascii=False)}"
    )
    return call_llm(ctx.db, "strategy_pick", user_msg)
