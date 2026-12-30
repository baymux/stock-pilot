# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 策略库：45 套全量无精简提示词（源表 53 行精确去重）+ 自定义 AI 策略 + 多模型并发交叉验证。

设计原则：
  - 保留用户原表全部 45 条提示词完整正文（零截断、零精简）。
  - 移除人工硬性限制（无追高/抄底禁令、无预算/仓位封顶、无固定否决红线）。
  - 仅采集客观公开行情、财务披露、资金流、龙虎榜、公告与快讯作为模型输入。
  - 执行结果（提取标的 + 完整 Markdown 报告 + 多模型共识）自动归档至 SQLite，支持一键跳转量化回测。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Any
from uuid import uuid4

from . import buyer_intel, calendar_cn as cal, chanlun, fund_flow, hot_center, indicators, lhb, llm, market, market_snapshot, news_review, notices
from .config import is_etf_code, normalize_code
from .datasources import fetch_enriched_stock_intel
from .db import Database

PROMPTS_JSON_PATH = Path(__file__).resolve().with_name("ai_strategy_prompts.json")
JOBS_STATE_KEY = "ai_strategy:jobs"
KEEP_JOBS = 30
RAW_TOTAL_ROWS = 56

AI_CATEGORIES: list[tuple[str, str, list[int], str]] = [
    ("intraday_t", "日内做T", [54, 55, 56], "面向 A 股底仓与 ETF 的日内正 T / 反 T、分时均价线、盘口逐笔与高弹性做 T 标的筛选。"),
    ("value", "价值与财务", [1, 16, 32, 33, 45], "围绕 PE、ROE、扣非盈利、现金流与基本面质量的估值及财务分析。"),
    ("trend", "中线趋势", [8, 18, 39, 42], "关注中期均线结构、高流动性趋势回踩与波段持有节奏。"),
    ("pullback", "回踩与低吸", [9, 28, 49], "聚焦趋势确认后的回踩低吸、圆弧底与均线承接形态。"),
    ("speed", "短线突破", [2, 25, 31, 35, 36, 41], "围绕短线题材催化、量价突破与情绪周期变化。"),
    ("open", "早盘量价", [11, 22], "结合盘前/早盘集合竞价与同刻量价指标观察强势标的。"),
    ("flow", "资金与筹码", [21], "拆解机构、游资与主力资金流向、大单行为与量价背离。"),
    ("theme", "板块主线", [27, 47, 51, 52], "识别行业景气主线、产业链瓶颈与核心受益梯队。"),
    ("news", "政策与事件", [4, 29, 48, 53], "梳理宏观政策、产业新闻与重大会议的传导逻辑。"),
    ("structure", "缠论与形态", [34], "基于笔、中枢、背驰等缠论结构刻画买卖点位置。"),
    ("etf", "ETF 与跨境风险", [24], "聚焦跨境 ETF T+0 溢价、汇率与海外联动评估。"),
    ("market", "大盘与复盘", [3, 10, 13, 17, 30], "全景梳理指数、广度、板块轮动、龙虎榜与次日观察条件。"),
    ("multi", "多维综合", [5, 6, 12, 14, 15, 20, 38, 40, 46], "融合基本面、技术面、资金面与情绪面的多维综合框架。"),
]

CAT_BY_NUM: dict[int, tuple[str, str]] = {
    n: (key, label) for key, label, nums, _ in AI_CATEGORIES for n in nums
}
GROUP_LABELS: dict[str, str] = {key: label for key, label, _, _ in AI_CATEGORIES}
GROUP_ORDER: dict[str, int] = {key: idx + 1 for idx, (key, _, _, _) in enumerate(AI_CATEGORIES)}

STYLE_MAP: dict[int, str] = {
    **{n: "pullback" for n in (8, 9, 15, 28, 49)},
    **{n: "short" for n in (2, 4, 11, 22, 25, 31, 35, 36, 41, 47, 51, 56)},
    **{n: "mid" for n in (18, 27, 39, 42)},
    **{n: "long" for n in (1, 32)},
    24: "etf",
    **{n: "balanced" for n in (5, 6, 12, 38, 46)},
}
STYLE_LABELS: dict[str, str] = {
    "pullback": "低吸",
    "short": "短线",
    "mid": "中线",
    "long": "长线",
    "etf": "ETF 轮动",
    "balanced": "多策略",
}
TITLES: dict[int, str] = {
    2: "一周短线选股",
    36: "短线量价与风险监测",
    47: "板块资金与六维选股",
}
SINGLE_STOCK_IDS: frozenset[int] = frozenset({16, 32, 33, 34, 41, 42, 45, 54, 55})
SCOPE_LABELS: dict[str, str] = {
    "single_stock": "需指定个股",
    "market_pick": "全市场选股",
    "market_analysis": "全市场研判",
}
TIME_SLOT_LABELS: dict[str, str] = {
    "morning": "早盘",
    "intraday": "盘中",
    "tail": "尾盘",
    "post_close": "盘后复盘",
    "anytime": "全时段",
}

PURPOSES: dict[int, str] = {
    1: "按 PE(TTM)、3 年扣非盈利、ROE、营收增速与现金流粗筛价值股",
    2: "筛一周内热门政策板块、均线多头、主力流入的短线股（简版）",
    3: "生成 A 股每日收盘复盘报告，梳理指数、情绪、热点与明日策略",
    4: "挖掘政策驱动与重大会议催化的短线题材机会及核心受益标的",
    5: "全能投研总控框架，串联市场环境、板块主线、个股筛选与风控",
    6: "四模式全能执行器，覆盖选股、个股诊断、大盘研判与涨停打板",
    8: "在高流动性 A 股中寻找趋势确立后的回踩确认点，规避超短噪声",
    9: "融合大盘环境参考，筛选低吸与圆弧底形态的高胜率标的",
    10: "按盘后八步标准流程完成指数、广度、板块、龙虎榜与次日计划复盘",
    11: "基于早盘竞价与同刻量价指标，快速锁定开盘强势观察股",
    12: "综合技术面、基本面、资金面与情绪面的 A 股选股/分析通用框架",
    13: "结构化拆解当前 A 股指数趋势、板块轮动与主要风险点",
    14: "从宏观、政策、资金与技术多维度对市场及热点做全局研判",
    15: "五维共振量化打分体系，覆盖低吸与追涨两种节奏的筛选流程",
    16: "机构级个股全面智能体分析，涵盖护城河、财报质量与估值锚",
    17: "机构级动态市场分析框架，跟踪资金偏好切换与宏观流动性",
    18: "时空平衡交易法，结合周期位置与均线趋势寻找中线波段买点",
    20: "多维度 A 股全能 AI 市场分析，提炼主线机会与回避方向",
    21: "拆解机构、游资、北向三大主力资金操盘行为与量价特征",
    22: "盘前/盘中自适应一键全市场选股，并按风险层级输出买点",
    24: "专为跨境 ETF T+0 品种设计，评估溢价率、汇率与海外市场联动",
    25: "筛一周短线股（完整版），附买入/增持/中性/减持/卖出五档评级",
    27: "沿产业链瓶颈理论挖掘业绩弹性最大的中线细分龙头",
    28: "低吸与追涨双策略实战筛选，明确入场前提与风险观察位",
    29: "检索并交叉验证宏观政策、产业新闻与重大会议的核心情报",
    30: "全面梳理当日指数、情绪、热点、资金与风险的综合行情简评",
    31: "超短线视角捕捉强势板块轮动、量价异动与情绪周期拐点",
    32: "长线价值专用（6 月–3 年），聚焦赛道龙头估值与长期盈利能力",
    33: "A 股基本面与财务健康度诊断助手，核查盈利持续性与现金流",
    34: "基于缠论笔、中枢、背驰结构深度剖析走势与买卖点位置",
    35: "游资视角聚焦强趋势主升浪与逻辑硬核的题材行业龙头",
    36: "结合多源资讯与经典技术指标，完成短线量价异动与风险监测",
    38: "多维交叉验证风险收益比，挖掘低风险高赔率稳健盈利标的",
    39: "以价值与趋势共振为核心，筛选中线持续走强的核心资产",
    40: "综合估值、技术与风险控制的顶级大师视角深度个股/市场剖析",
    41: "短线交易专用（1–5 天），评估题材热度、情绪梯队与超短节奏",
    42: "中线趋势专用（2 周–3 月），聚焦波段景气度与机构持仓逻辑",
    45: "围绕基本面定性与财务表现底座展开个股全面体检",
    46: "七维选股策略，综合打分筛选当前上涨驱动力较强的前 5 只标的",
    47: "板块初筛 → 个股候选 → 六维深度分析，输出明确参考结论",
    48: "整合宏观指数、电报、会议事件数据，识别热点题材与持续性",
    49: "筛选回调至 5 日线附近、属热门主线且利好催化占优的低吸股",
    51: "综合个股、概念与板块涨幅前 30 异动数据，快速锁定今日主线",
    52: "按步骤研判今日 A 股市场主线题材、龙头梯队与分歧风险",
    53: "深度拆解重大会议与政策新闻对行业及个股的传导逻辑",
    54: "自动结合分时均价线、五档盘口、逐笔大单与 15 分 K 线，给出 A 股底仓正 T / 反 T 方案",
    55: "适配 ETF 免印花税与 0.001 最小价差，基于分时均价线与 15 分 ATR 生成日内网格与正反 T 方案",
    56: "筛选全市场流动性充足、振幅适中偏高、适合底仓日内正反 T 或 ETF 网格 T 的活跃标的",
}

_SINGLE_SYS = """你是 Stock Pilot 的 A 股投研分析助手。
请严格基于下方提供的客观公开个股数据、技术指标与公告资讯，完整执行用户的 AI 策略提示词。
要求：
1. 只引用下方提供的真实数据；未提供的字段明确标注「待核」，绝不编造数字。
2. 保持客观中立，不额外强加与提示词无关的资金上限或买卖禁令，完整呈现左侧与右侧多视角信号。
3. 使用结构清晰的中文 Markdown 分点输出，结尾附一句简短免责声明（仅供研究，不构成投资建议）。"""

_MARKET_ANALYSIS_SYS = """你是 Stock Pilot 的 A 股市场研判助手。
请严格基于下方提供的全市场实时客观数据，完整执行用户的 AI 策略提示词。
要求：
1. 只引用已提供的指数、涨跌广度、资金流、活跃标的、龙虎榜与快讯；缺失数据标注「待核」，绝不编造。
2. 保持客观中立，不额外强加与提示词无关的买卖禁令或预算限制。
3. 结论先行，使用结构清晰的中文 Markdown 分点输出，结尾附一句简短免责声明（仅供研究，不构成投资建议）。"""

_MARKET_PICK_SYS = """你是 Stock Pilot 的 A 股全市场 AI 选股研究助手。
请严格基于下方提供的全市场实时客观数据与活跃候选池，完整执行用户的 AI 策略提示词：
1. 先用结构清晰、详略得当的中文 Markdown 输出市场判断、筛选过程、入选标的解析与风险提示（未提供数据标注「待核」，不编造数字；不额外强加资金上限或无关买卖禁令）。
2. 在回答的**最末尾**务必附带一个 ```json 代码块，列出真正入选的标的（最多 6 只，若暂无符合条件的标的允许返回空数组 []）：
```json
{"picks":[{"code":"600519","name":"贵州茅台","reason":"核心入选依据","risk":"主要风险点"}]}
```
结尾附简短免责声明（仅供研究，不构成投资建议）。"""

_CACHE_LOCK = threading.Lock()
_BUILTIN_CACHE: list[dict[str, Any]] | None = None
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}


def _safe(fn, default):
    try:
        res = fn()
        return default if res is None else res
    except Exception:
        return default


def classify_time_slot(label: str, category: str = "") -> str:
    txt = f"{label} {category}"
    if any(k in txt for k in ("收盘复盘", "盘后", "今日复盘", "今日总结")):
        return "post_close"
    if ("早盘" in txt or "集合竞价" in txt) and "自适应" not in txt:
        return "morning"
    if "尾盘" in txt:
        return "tail"
    if any(k in txt for k in ("盘前/盘中", "超短线", "大游资", "打板", "短线量价", "做T", "做 T", "正T", "反T")):
        return "intraday"
    return "anytime"


def current_market_slot(now=None) -> dict[str, Any]:
    t = now or cal.now_cn()
    hm = t.strftime("%H:%M")
    is_td = bool(cal.is_trading_day(t.date()))
    if not is_td:
        return {"slot": "holiday", "label": "休市/复盘时段", "is_trading_day": False, "hm": hm}
    if hm < "11:30":
        return {"slot": "morning", "label": "早盘时段", "is_trading_day": True, "hm": hm}
    if hm < "14:00":
        return {"slot": "afternoon", "label": "午盘时段", "is_trading_day": True, "hm": hm}
    if hm < "15:00":
        return {"slot": "tail", "label": "尾盘时段", "is_trading_day": True, "hm": hm}
    return {"slot": "post_close", "label": "盘后复盘时段", "is_trading_day": True, "hm": hm}


def _scope_of(kind: str, requires_symbol: bool) -> str:
    if requires_symbol:
        return "single_stock"
    return "market_pick" if kind == "pick" else "market_analysis"


def _load_builtin_prompts() -> list[dict[str, Any]]:
    global _BUILTIN_CACHE
    with _CACHE_LOCK:
        if _BUILTIN_CACHE is not None:
            return list(_BUILTIN_CACHE)
        if not PROMPTS_JSON_PATH.exists():
            return []
        raw = json.loads(PROMPTS_JSON_PATH.read_text(encoding="utf-8"))
        items: list[dict[str, Any]] = []
        for k in sorted(raw.keys(), key=lambda x: int(x)):
            n = int(k)
            pair = raw[k]
            if not isinstance(pair, list) or len(pair) < 2:
                continue
            orig_title, text = str(pair[0]).strip(), str(pair[1]).strip()
            grp_key, grp_label = CAT_BY_NUM.get(n, ("multi", "多维综合"))
            kind = "pick" if n in STYLE_MAP else "analysis"
            style = STYLE_MAP.get(n, "")
            lbl = TITLES.get(n, orig_title)
            req_sym = n in SINGLE_STOCK_IDS
            scope = _scope_of(kind, req_sym)
            tslot = classify_time_slot(lbl, grp_label)
            items.append(
                {
                    "key": f"ai_{n}",
                    "orig_num": n,
                    "label": lbl,
                    "title": orig_title,
                    "group": grp_key,
                    "category": grp_label,
                    "category_order": GROUP_ORDER.get(grp_key, 99),
                    "kind": kind,
                    "kind_label": "选股" if kind == "pick" else "分析",
                    "style": style,
                    "style_label": STYLE_LABELS.get(style, "") if kind == "pick" else "",
                    "scope": scope,
                    "scope_label": SCOPE_LABELS[scope],
                    "requires_symbol": req_sym,
                    "time_slot": tslot,
                    "time_slot_label": TIME_SLOT_LABELS[tslot],
                    "purpose": PURPOSES.get(n) or orig_title,
                    "guide": text,
                    "char_count": len(text),
                    "is_custom": False,
                }
            )
        _BUILTIN_CACHE = items
        return list(items)


def _enrich_custom_row(row: dict[str, Any]) -> dict[str, Any]:
    grp_key = str(row.get("group_key") or "multi")
    if grp_key not in GROUP_LABELS:
        grp_key = "multi"
    cat_label = str(row.get("category") or GROUP_LABELS[grp_key])
    kind = "pick" if str(row.get("kind") or "analysis") == "pick" else "analysis"
    style = str(row.get("style") or ("balanced" if kind == "pick" else ""))
    req_sym = bool(row.get("requires_symbol"))
    scope = _scope_of(kind, req_sym)
    lbl = str(row.get("label") or "").strip()
    guide = str(row.get("guide") or "").strip()
    tslot = classify_time_slot(lbl, cat_label)
    return {
        "key": str(row.get("prompt_key") or ""),
        "orig_num": 0,
        "label": lbl,
        "title": lbl,
        "group": grp_key,
        "category": cat_label,
        "category_order": GROUP_ORDER.get(grp_key, 99),
        "kind": kind,
        "kind_label": "选股" if kind == "pick" else "分析",
        "style": style,
        "style_label": STYLE_LABELS.get(style, "") if kind == "pick" else "",
        "scope": scope,
        "scope_label": SCOPE_LABELS[scope],
        "requires_symbol": req_sym,
        "time_slot": tslot,
        "time_slot_label": TIME_SLOT_LABELS[tslot],
        "purpose": str(row.get("purpose") or "").strip() or (guide[:60] + ("…" if len(guide) > 60 else "")),
        "guide": guide,
        "char_count": len(guide),
        "is_custom": True,
        "updated_at": str(row.get("updated_at") or ""),
    }


def _resolve_prompt(db: Database, key: str) -> dict[str, Any]:
    pk = str(key or "").strip()
    if not pk:
        raise ValueError("请选择有效的 AI 策略")
    if pk.startswith("custom_"):
        row = db.get_custom_prompt(pk)
        if not row:
            raise ValueError("未找到该自定义 AI 策略")
        return _enrich_custom_row(row)
    for item in _load_builtin_prompts():
        if item["key"] == pk:
            return item
    raise ValueError(f"未找到 AI 策略：{pk}")


def get_ai_strategy_catalog(db: Database) -> dict[str, Any]:
    builtins = _load_builtin_prompts()
    customs = [_enrich_custom_row(r) for r in db.list_custom_prompts()]
    all_items = customs + builtins
    cats: list[dict[str, Any]] = []
    for key, label, _nums, desc in AI_CATEGORIES:
        sub = [x for x in all_items if x["group"] == key]
        cats.append(
            {
                "key": key,
                "label": label,
                "desc": desc,
                "count": len(sub),
                "pick_count": sum(1 for x in sub if x["kind"] == "pick"),
                "analysis_count": sum(1 for x in sub if x["kind"] == "analysis"),
            }
        )
    masked_llm = llm.get_masked_llm_config(db)
    picks_count = len(db.list_prompt_stock_picks(limit=500))
    records_count = len(db.list_prompt_analysis_records(limit=300))
    return {
        "ok": True,
        "categories": cats,
        "prompts": all_items,
        "models": masked_llm.get("models") or [],
        "active_model_id": masked_llm.get("active_model_id") or "",
        "current_slot": current_market_slot(),
        "total_builtin": len(builtins),
        "raw_total": RAW_TOTAL_ROWS,
        "total_custom": len(customs),
        "picks_count": picks_count,
        "records_count": records_count,
    }


def save_custom_ai_prompt(db: Database, payload: dict[str, Any], prompt_key: str = "") -> dict[str, Any]:
    label = str(payload.get("label") or "").strip()
    guide = str(payload.get("guide") or "").strip()
    if not label:
        return {"ok": False, "error": "请填写策略名称"}
    if not guide:
        return {"ok": False, "error": "请填写提示词正文"}
    if len(guide) > 40000:
        return {"ok": False, "error": "提示词正文过长（上限 40,000 字）"}
    grp_key = str(payload.get("group_key") or payload.get("group") or "multi").strip()
    if grp_key not in GROUP_LABELS:
        grp_key = "multi"
    category = GROUP_LABELS[grp_key]
    kind = "pick" if str(payload.get("kind") or "analysis").strip() == "pick" else "analysis"
    style = str(payload.get("style") or ("balanced" if kind == "pick" else "")).strip()
    purpose = str(payload.get("purpose") or "").strip()[:120]
    req_sym_raw = payload.get("requires_symbol")
    if req_sym_raw is None:
        req_sym = any(tok in guide for tok in ("【股票", "[股票", "{股票代码}", "{公司名称}"))
    else:
        req_sym = bool(req_sym_raw)
    saved = db.save_custom_prompt(
        {
            "label": label[:60],
            "kind": kind,
            "category": category,
            "group_key": grp_key,
            "style": style,
            "purpose": purpose,
            "guide": guide,
            "requires_symbol": req_sym,
        },
        prompt_key=str(prompt_key or "").strip(),
    )
    return {"ok": True, "item": _enrich_custom_row(saved)}


def delete_custom_ai_prompt(db: Database, prompt_key: str) -> dict[str, Any]:
    ok = db.delete_custom_prompt(prompt_key)
    return {"ok": ok, "error": "" if ok else "未找到该自定义 AI 策略"}


# ==================== 客观公开数据采集（零人工规则限制） ====================

def _replace_symbol_placeholder(guide: str, name: str, code: str) -> str:
    target = f"{name}（{code}）"
    out = str(guide or "")
    for pat in (
        r"【股票代码/名称】",
        r"\[股票代码/名称\]",
        r"【股票名称/代码】",
        r"\[股票名称/代码\]",
        r"【股票代码】",
        r"\[股票代码\]",
        r"【目标股票】",
    ):
        out = re.sub(pat, target, out)
    return out.replace("{公司名称}", str(name or "")).replace("{股票代码}", str(code or ""))


def _resolve_symbol(db: Database, raw_symbol: str) -> tuple[str, str]:
    s = str(raw_symbol or "").strip()
    if not s:
        raise ValueError("该 AI 策略需要指定具体股票/ETF，请先输入 6 位代码或选择自选标的")
    m = re.search(r"(\d{6})", s)
    if m:
        code = normalize_code(m.group(1))
        wl = db.get_watchlist_item(code)
        name = str((wl or {}).get("name") or "").strip()
        if not name or name == code:
            ck = db.get_kline_cache(f"{code}:1d:240")
            if ck and isinstance(ck[0], dict):
                nm = str(ck[0].get("name") or "").strip()
                if nm and nm != code:
                    name = nm
        return code, (name or code)
    for w in db.list_watchlist():
        if s in str(w.get("name") or ""):
            return normalize_code(w["code"]), str(w["name"])
    hits = _safe(lambda: market.search_symbols(s), [])
    if hits:
        first = hits[0]
        return normalize_code(first["code"]), str(first.get("name") or first["code"])
    raise ValueError(f"未能识别标的「{s}」，请输入 6 位代码（如 300059、600519、510300）")


def _last_valid(arr: Any) -> Any:
    if isinstance(arr, list):
        for v in reversed(arr):
            if v is not None:
                return v
    return None


def _collect_single_stock_context(db: Database, code: str, name_hint: str) -> tuple[str, dict[str, Any], str]:
    with ThreadPoolExecutor(max_workers=8) as ex:
        f_kd = ex.submit(_safe, lambda: market.fetch_klines(db, code, period="1d", limit=240), {})
        f_kd15 = ex.submit(_safe, lambda: market.fetch_klines(db, code, period="15m", limit=48), {})
        f_intra = ex.submit(_safe, lambda: market.fetch_intraday(db, code), {})
        f_ticks = ex.submit(_safe, lambda: market.fetch_stock_ticks(db, code, limit=60), {})
        f_intel = ex.submit(_safe, lambda: fetch_enriched_stock_intel(db, code, name_hint, limit=6), {})
        f_ba = ex.submit(_safe, lambda: buyer_intel.fetch_stock_buyer_audit(db, code, force_refresh=False), {})
        f_nt = ex.submit(_safe, lambda: notices.fetch_stock_notices(db, stock_list=code, scope="all", page_size=5), {})
        f_nw = ex.submit(_safe, lambda: news_review.fetch_stock_news(db, code, name_hint, limit=5), {})
        kd = f_kd.result() or {}
        kd15 = f_kd15.result() or {}
        intra = f_intra.result() or {}
        tk = f_ticks.result() or {}
        intel = f_intel.result() or {}
        ba = f_ba.result() or {}
        nt_res = f_nt.result() or {}
        nw_res = f_nw.result() or {}

    bars = kd.get("bars") or []
    name = str(kd.get("name") or name_hint or code)
    etf = bool(kd.get("is_etf", is_etf_code(code)))
    last_close = float(bars[-1]["close"]) if bars else 0.0
    prev_close = float(bars[-2]["close"]) if len(bars) >= 2 else last_close
    pct = round((last_close - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
    pct_5d = round((last_close - float(bars[-6]["close"])) / float(bars[-6]["close"]) * 100.0, 2) if len(bars) >= 6 and float(bars[-6]["close"]) > 0 else 0.0

    ind = _safe(lambda: indicators.compute_indicators(bars), {}) if bars else {}
    chan = _safe(lambda: chanlun.analyze_chanlun(bars, ind), {}) if bars else {}

    lines = [
        "## 标的基本信息",
        f"- 名称/代码：{name}（{code}）｜类型：{'ETF' if etf else 'A股'}",
        "- 最新收盘价：待核",
    ]
    if bars:
        lines[-1] = f"- 最新收盘价：{round(last_close, 3 if etf else 2)}｜当日涨跌：{pct:+.2f}%｜近5日：{pct_5d:+.2f}%｜样本区间：{bars[0]['time']} ~ {bars[-1]['time']}（{len(bars)} 根日K）"
        lines.extend(
            [
                "",
                "## 技术指标快照（日K）",
                f"- MA5={_last_valid(ind.get('ma5'))}, MA10={_last_valid(ind.get('ma10'))}, MA20={_last_valid(ind.get('ma20'))}, MA60={_last_valid(ind.get('ma60'))}",
                f"- RSI14={_last_valid(ind.get('rsi14'))}, ATR14={_last_valid(ind.get('atr14'))}, VWAP20={_last_valid(ind.get('vwap20'))}",
            ]
        )
        if isinstance(ind.get("macd"), dict):
            lines.append(f"- MACD：DIF {_last_valid(ind['macd'].get('dif'))} / DEA {_last_valid(ind['macd'].get('dea'))} / HIST {_last_valid(ind['macd'].get('hist'))}")
        if isinstance(ind.get("kdj"), dict):
            lines.append(f"- KDJ：K {_last_valid(ind['kdj'].get('k'))} / D {_last_valid(ind['kdj'].get('d'))} / J {_last_valid(ind['kdj'].get('j'))}")
        if isinstance(ind.get("boll"), dict):
            lines.append(f"- BOLL：上轨 {_last_valid(ind['boll'].get('upper'))} / 中轨 {_last_valid(ind['boll'].get('mid'))} / 下轨 {_last_valid(ind['boll'].get('lower'))}")
        pens = chan.get("pens") or []
        centers = chan.get("centers") or []
        if pens or centers:
            c_txt = f"，最新中枢 [{centers[-1].get('zd')}, {centers[-1].get('zg')}]" if centers else ""
            lines.append(f"- 缠论结构：笔数 {len(pens)}，中枢 {len(centers)} 个{c_txt}")

    lines.extend(["", "## 基本面、估值与资金"])
    funda = intel.get("fundamentals")
    if isinstance(funda, dict):
        tags = ",".join(funda.get("tags") or [])
        lines.append(f"- PE(TTM)={funda.get('pe_ttm', '--')}，PB={funda.get('pb', '--')}，股息率={funda.get('dv_ttm', '--')}%，总市值={funda.get('total_mv_yi', '--')}亿，换手率={funda.get('turnover_rate', '--')}%，标签={tags}")
    else:
        lines.append("- 估值指标（PE/PB/市值）：当前未获取或为ETF，待核")

    val = (ba or {}).get("valuation") or {}
    if ba.get("ok") and val.get("ok"):
        m_txt = "、".join(f"{m.get('label')}={m.get('value')}" for m in (val.get("metrics") or []))
        lines.append(f"- 估值参考框架（{val.get('framework_label', '')}）：{val.get('valuation_label', '')}｜{m_txt}")

    fina = intel.get("fina_info")
    if isinstance(fina, dict):
        lines.append(f"- 财务指标（{fina.get('end_date', '')}）：ROE={fina.get('roe', '--')}%，净利同比={fina.get('netprofit_yoy', '--')}%，资产负债率={fina.get('debt_to_assets', '--')}%")
    mf = intel.get("moneyflow_info")
    if isinstance(mf, dict):
        lines.append(f"- 主力资金（截至 {mf.get('latest_date', '')}）：1日净流入={mf.get('net_1d_wan', '--')}万，5日净流入={mf.get('net_5d_wan', '--')}万")
    fl = intel.get("float_info")
    if isinstance(fl, dict) and fl.get("count", 0) > 0:
        lines.append(f"- 限售解禁提示：未来60天存在 {fl['count']} 笔解禁")
    alerts = list(intel.get("hard_risk_hits") or []) + list(intel.get("risk_alerts") or [])
    if alerts:
        lines.append("- 公告与财务风险提示：" + "；".join(str(x)[:80] for x in alerts[:6]))

    nt_items = nt_res.get("items") or []
    if nt_items:
        lines.extend(["", "## 近期公告"])
        for it in nt_items[:5]:
            lines.append(f"- [{str(it.get('date') or '')[:10]}] {str(it.get('title') or '')[:90]}")

    nw_items = (nw_res.get("items") if isinstance(nw_res, dict) else nw_res) or []
    if nw_items:
        lines.extend(["", "## 近期个股新闻"])
        for it in nw_items[:5]:
            lines.append(f"- [{str(it.get('time') or it.get('date') or '')[:16]}] {str(it.get('title') or '')[:90]}")

    # 实时分时均价线 / 五档盘口 / 分时逐笔 / 15分钟 K 线（做T核心参考）
    t0_lines: list[str] = []
    pts = intra.get("points") or []
    if pts:
        last_pt = pts[-1]
        ip = float(last_pt.get("price") or 0.0)
        avg_p = float(last_pt.get("avg_price") or 0.0)
        pre_c = float(intra.get("pre_close") or 0.0)
        hi_day = max((float(x.get("price") or 0.0) for x in pts), default=0.0)
        lo_day = min((float(x.get("price") or 0.0) for x in pts if float(x.get("price") or 0.0) > 0), default=0.0)
        amp_pct = round((hi_day - lo_day) / pre_c * 100.0, 2) if pre_c > 0 and hi_day >= lo_day > 0 else 0.0
        dev_pct = round((ip - avg_p) / avg_p * 100.0, 2) if avg_p > 0 else 0.0
        t0_lines.append(
            f"- 分时均价线（{intra.get('trade_date', '')} {last_pt.get('hm', '')}）："
            f"现价 {ip} / 均价 {avg_p:.3f}（偏离 {dev_pct:+.2f}%）｜"
            f"日内区间 [{lo_day}, {hi_day}]｜振幅 {amp_pct:.2f}%"
        )

    ob = tk.get("orderbook") or {}
    if ob:
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        b1 = f"{bids[0].get('price')}({bids[0].get('volume')}手)" if bids else "--"
        a1 = f"{asks[0].get('price')}({asks[0].get('volume')}手)" if asks else "--"
        t0_lines.append(
            f"- 五档盘口：买1 {b1} / 卖1 {a1}｜委比 {ob.get('weibi_pct', '--')}%｜"
            f"外盘 {ob.get('outer_vol', '--')} / 内盘 {ob.get('inner_vol', '--')}｜"
            f"换手 {ob.get('turnover_pct', '--')}% · 量比 {ob.get('vol_ratio', '--')}"
        )

    tsum = tk.get("summary") or {}
    if tsum.get("total_count"):
        big_net_wan = round(float(tsum.get("big_net_yuan") or 0.0) / 10000.0, 1)
        t0_lines.append(
            f"- 分时逐笔（近 {tsum.get('total_count')} 笔）：主动买占比 {tsum.get('buy_ratio_pct', '--')}%｜"
            f"大单 {tsum.get('big_count', 0)} 笔 · 大单净额 {big_net_wan:+.1f} 万"
        )

    bars15 = kd15.get("bars") or []
    if len(bars15) >= 15:
        ind15 = _safe(lambda: indicators.compute_indicators(bars15), {})
        atr15 = _last_valid(ind15.get("atr14"))
        boll15 = ind15.get("boll") if isinstance(ind15.get("boll"), dict) else {}
        t0_lines.append(
            f"- 15分钟指标（{len(bars15)} 根）：ATR14={atr15}｜"
            f"BOLL 上 {_last_valid(boll15.get('upper'))} / 中 {_last_valid(boll15.get('mid'))} / 下 {_last_valid(boll15.get('lower'))}"
        )
        tail_txt = "；".join(
            f"{str(b.get('time', ''))[-5:]} O{b.get('open')} H{b.get('high')} L{b.get('low')} C{b.get('close')}"
            for b in bars15[-6:]
        )
        t0_lines.append(f"- 近 6 根 15 分钟 K 线：{tail_txt}")

    if t0_lines:
        lines.extend(["", "## 实时分时、五档盘口、逐笔与 15 分钟结构（做T核心参考）"])
        lines.extend(t0_lines)

    pool_map = {code: {"code": code, "name": name, "price": round(last_close, 3 if etf else 2), "pct": pct, "is_etf": etf}}
    t0_tag = f" · 15分 {len(bars15)} 根" if bars15 else ""
    summary = f"{name}({code}) · 日K {len(bars)} 根{t0_tag} · 公告 {len(nt_items)} 条 · 新闻 {len(nw_items)} 条"
    return "\n".join(lines), pool_map, summary


def _collect_market_context(db: Database, *, prefer_etf: bool = False) -> tuple[str, dict[str, Any], str]:
    with ThreadPoolExecutor(max_workers=7) as ex:
        f_ov = ex.submit(_safe, lambda: news_review.fetch_market_overview(db, force_refresh=False), {})
        f_snap_a = ex.submit(_safe, lambda: market_snapshot.fetch_market_snapshot(db, scope="ashare", force_refresh=False), {})
        f_snap_e = ex.submit(_safe, lambda: market_snapshot.fetch_market_snapshot(db, scope="etf", force_refresh=False), {})
        f_ff = ex.submit(_safe, lambda: fund_flow.get_fund_flow_overview(db, refresh=False), {})
        f_hot = ex.submit(_safe, lambda: hot_center.fetch_hot_stocks_cn(limit=20, refresh=False), {})
        f_lhb = ex.submit(_safe, lambda: lhb.fetch_lhb_daily(refresh=False), {})
        f_news = ex.submit(_safe, lambda: news_review.fetch_market_news(db, limit=12, force_refresh=False), [])
        f_mp = ex.submit(_safe, lambda: buyer_intel.fetch_market_macro_pulse(db, force_refresh=False), {})
        ov = f_ov.result() or {}
        snap_a = f_snap_a.result() or {}
        snap_e = f_snap_e.result() or {}
        ff = f_ff.result() or {}
        hot = f_hot.result() or {}
        lhb_res = f_lhb.result() or {}
        news = f_news.result() or []
        mp = f_mp.result() or {}

    lines = [f"## 数据采样时间：{cal.now_cn().strftime('%Y-%m-%d %H:%M:%S')}（客观公开数据快照）"]
    indices = ov.get("indices") or []
    if indices:
        lines.extend(["", "## 主要指数表现"])
        for ix in indices[:8]:
            lines.append(f"- {ix.get('name', '')}({ix.get('code', '')})：{ix.get('price', '--')}（{ix.get('pct', '--')}%）")

    breadth = ov.get("breadth") or {}
    if breadth.get("breadth_available"):
        lines.append(
            f"- 市场广度：上涨 {breadth.get('up', 0)} 家 / 下跌 {breadth.get('down', 0)} 家 / 平盘 {breadth.get('flat', 0)} 家"
        )
    top_sec = ov.get("top_sectors") or []
    worst_sec = ov.get("worst_sectors") or []
    if top_sec:
        lines.append("- 领涨板块：" + "、".join(f"{s.get('name')}({float(s.get('pct') or 0.0):+.2f}%)" for s in top_sec[:5]))
    if worst_sec:
        lines.append("- 领跌板块：" + "、".join(f"{s.get('name')}({float(s.get('pct') or 0.0):+.2f}%)" for s in worst_sec[:5]))

    ff_items = ff.get("concepts") or ff.get("items") or ff.get("rows") or []
    if isinstance(ff_items, list) and ff_items:
        lines.extend(["", "## 题材资金流（前 8）"])
        for it in ff_items[:8]:
            nm = it.get("name") or it.get("board_name") or ""
            inflow = it.get("main_net_inflow_yi") or it.get("net_inflow_yi") or it.get("net_inflow") or "--"
            pct_v = it.get("pct") or it.get("chg_pct") or "--"
            lines.append(f"- {nm}：涨跌 {pct_v}%｜主力净额 {inflow}")

    pool_map: dict[str, dict[str, Any]] = {}

    def _add_candidate(code_raw: Any, name_raw: Any, price_raw: Any, pct_raw: Any, tag: str, extra: str = "", etf_flag: bool = False) -> None:
        c = normalize_code(str(code_raw or ""))
        if len(c) != 6 or not c.isdigit():
            return
        nm = str(name_raw or c).strip()
        try:
            pr = float(price_raw or 0.0)
        except Exception:
            pr = 0.0
        try:
            pc = float(pct_raw) if pct_raw not in (None, "", "-") else None
        except Exception:
            pc = None
        if c not in pool_map:
            pool_map[c] = {"code": c, "name": nm, "price": pr, "pct": pc, "tags": [tag], "extra": extra, "is_etf": etf_flag or is_etf_code(c)}
        else:
            if tag not in pool_map[c]["tags"]:
                pool_map[c]["tags"].append(tag)
            if pool_map[c]["price"] <= 0 and pr > 0:
                pool_map[c]["price"] = pr

    def _top_from_snap(snap: dict[str, Any], limit_n: int, tag: str, etf_flag: bool) -> None:
        rows = snap.get("rows") or []
        valid = []
        for r in rows:
            nm = str(r.get("name") or "")
            if not etf_flag and ("ST" in nm.upper() or "退" in nm):
                continue
            if r.get("suspended") or float(r.get("price") or 0.0) <= 0:
                continue
            valid.append(r)
        valid.sort(key=lambda x: float(x.get("amount") or 0.0), reverse=True)
        for r in valid[:limit_n]:
            amt_yi = round(float(r.get("amount") or 0.0) / 1e8, 2)
            _add_candidate(r.get("code"), r.get("name"), r.get("price"), r.get("pct"), tag, f"成交额{amt_yi}亿", etf_flag=etf_flag)

    if prefer_etf:
        _top_from_snap(snap_e, 20, "ETF活跃", True)
        _top_from_snap(snap_a, 15, "A股活跃", False)
    else:
        _top_from_snap(snap_a, 25, "A股活跃", False)
        _top_from_snap(snap_e, 12, "ETF活跃", True)

    hot_items = hot.get("items") or hot.get("stocks") or []
    for h in hot_items[:15]:
        _add_candidate(h.get("code"), h.get("name"), h.get("price"), h.get("pct"), "人气热股")

    lhb_items = lhb_res.get("items") or lhb_res.get("rows") or []
    for row in lhb_items[:10]:
        _add_candidate(row.get("code"), row.get("name"), row.get("close") or row.get("price"), row.get("pct"), "龙虎榜")

    if pool_map:
        lines.extend(["", f"## 全市场活跃候选池（{len(pool_map)} 只，来自实时快照成交额/人气热股/龙虎榜/ETF）"])
        for it in list(pool_map.values())[:55]:
            p_s = f"{it['price']:.3f}" if it["is_etf"] and it["price"] > 0 else (f"{it['price']:.2f}" if it["price"] > 0 else "待核")
            pct_s = f"{it['pct']:+.2f}%" if it["pct"] is not None else "--"
            ex_s = f"｜{it['extra']}" if it.get("extra") else ""
            lines.append(f"- {it['code']} {it['name']}｜现价 {p_s}（{pct_s}）｜{'/'.join(it['tags'])}{ex_s}")

    if isinstance(news, list) and news:
        lines.extend(["", "## 最新 7×24 财经快讯"])
        for n in news[:12]:
            lines.append(f"- [{str(n.get('time') or n.get('date') or '')[:16]}] {str(n.get('title') or '')[:90]}")

    mg = mp.get("margin") or {}
    em = mp.get("emotion") or {}
    ef = mp.get("etf_shares") or {}
    if mg.get("ok") or em.get("ok") or ef.get("ok"):
        lines.extend(["", "## 两融 / 情绪 / ETF 份额"])
        if mg.get("ok"):
            lines.append(f"- 两融余额（{mg.get('date', '')}）：{mg.get('balance_yi')}亿｜当日净买 {mg.get('net_buy_yi')}亿｜5日 {mg.get('trend_5d_yi')}亿")
        if em.get("ok") and em.get("latest"):
            el = em["latest"]
            lines.append(f"- 涨停 {el.get('limit_up', 0)} 家 · 连板 {el.get('streak', 0)} 家 · 最高 {el.get('max_height', 0)} 板")
        if ef.get("ok") and ef.get("items"):
            parts = [f"{it.get('name')}({it.get('code')}) {it.get('shares_yi')}亿份" for it in ef["items"][:5]]
            lines.append("- ETF 份额：" + "、".join(parts))

    summary = f"全市场 {len(pool_map)} 只活跃标的 · {len(indices)} 大指数 · {len(news)} 条快讯"
    return "\n".join(lines), pool_map, summary


# ==================== 推荐提取与多模型交叉验证 ====================

def _extract_picks(content: str, pool_map: dict[str, dict[str, Any]], *, allow_fallback: bool = True) -> tuple[str, list[dict[str, Any]]]:
    text = str(content or "").strip()
    picks: list[dict[str, Any]] = []
    clean_md = text

    matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S | re.I))
    if matches:
        last_m = matches[-1]
        try:
            obj = json.loads(last_m.group(1))
            if isinstance(obj, dict) and isinstance(obj.get("picks"), list):
                seen: set[str] = set()
                for p in obj["picks"][:8]:
                    if not isinstance(p, dict):
                        continue
                    mc = re.search(r"(\d{6})", str(p.get("code") or ""))
                    if not mc:
                        continue
                    c = mc.group(1)
                    if c in seen:
                        continue
                    seen.add(c)
                    info = pool_map.get(c) or {}
                    picks.append(
                        {
                            "code": c,
                            "name": str(p.get("name") or info.get("name") or c).strip(),
                            "price": float(info.get("price") or 0.0),
                            "reason": str(p.get("reason") or "").strip()[:240],
                            "risk": str(p.get("risk") or "").strip()[:180],
                        }
                    )
                clean_md = (text[: last_m.start()] + text[last_m.end() :]).strip()
                return clean_md, picks
        except Exception:
            pass

    if allow_fallback and pool_map:
        seen_fb: set[str] = set()
        for c in re.findall(r"(?<!\d)(\d{6})(?!\d)", text):
            if c in pool_map and c not in seen_fb:
                seen_fb.add(c)
                info = pool_map[c]
                picks.append(
                    {
                        "code": c,
                        "name": str(info.get("name") or c),
                        "price": float(info.get("price") or 0.0),
                        "reason": "正文提及候选标的（未输出结构化 JSON，建议核对全文）",
                        "risk": "",
                    }
                )
            if len(picks) >= 5:
                break
    return clean_md, picks


def _select_run_models(db: Database, model_mode: str, model_id: str) -> list[dict[str, Any]]:
    cfg = db.get_llm_config()
    models = cfg.get("models") or []
    usable = [
        m for m in models
        if str(m.get("base_url") or "").strip()
        and str(m.get("model") or "").strip()
        and (
            str(m.get("api_key") or "").strip()
            or str(m.get("provider") or "") == "ollama"
            or "127.0.0.1" in str(m.get("base_url") or "")
            or "localhost" in str(m.get("base_url") or "")
        )
    ]
    if not usable:
        return []
    if str(model_mode or "all").lower() == "single" and model_id:
        hit = next((m for m in usable if m.get("id") == model_id), None)
        return [hit] if hit else [usable[0]]
    return usable


def _persist_jobs_snapshot(db: Database) -> None:
    try:
        with _JOBS_LOCK:
            recent = sorted(_JOBS.values(), key=lambda x: x.get("created_at", ""), reverse=True)[:KEEP_JOBS]
        slim = []
        for j in recent:
            slim.append({k: v for k, v in j.items() if k != "prompt_guide"})
        db.save_state(JOBS_STATE_KEY, {"items": slim})
    except Exception:
        pass


def start_ai_strategy_job(
    db: Database,
    *,
    prompt_key: str,
    symbol: str = "",
    model_mode: str = "all",
    model_id: str = "",
) -> dict[str, Any]:
    prompt = _resolve_prompt(db, prompt_key)
    target_models = _select_run_models(db, model_mode, model_id)
    if not target_models:
        return {
            "ok": False,
            "need_config": True,
            "error": "尚未配置可用的大模型，请先在右上角「系统设置 → AI 大模型」添加至少一个模型。",
        }

    target_code = ""
    target_name = ""
    if prompt["requires_symbol"]:
        target_code, target_name = _resolve_symbol(db, symbol)

    job_id = f"aij_{uuid4().hex[:10]}"
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    model_names = [str(m.get("alias") or m.get("model") or "") for m in target_models]
    job: dict[str, Any] = {
        "ok": True,
        "job_id": job_id,
        "status": "running",
        "prompt_key": prompt["key"],
        "prompt_label": prompt["label"],
        "prompt_category": prompt["category"],
        "scope": prompt["scope"],
        "target_code": target_code,
        "target_name": target_name,
        "model_mode": "single" if len(target_models) == 1 else "all",
        "model_names": model_names,
        "steps": [
            {"key": "data", "label": "采集客观公开行情与市场数据", "status": "running", "detail": "进行中…"},
            {"key": "llm", "label": f"并发调用 {len(target_models)} 个模型执行提示词", "status": "pending", "detail": " · ".join(model_names)},
            {"key": "save", "label": "多模型交叉验证与归档", "status": "pending", "detail": "等待结果"},
        ],
        "data_summary": "",
        "picks": [],
        "model_results": [],
        "cross_validation": {},
        "report_markdown": "",
        "error": "",
        "created_at": now_s,
        "finished_at": "",
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        if len(_JOBS) > KEEP_JOBS:
            oldest = sorted(_JOBS.keys(), key=lambda k: _JOBS[k].get("created_at", ""))[0]
            _JOBS.pop(oldest, None)

    def _worker() -> None:
        try:
            # 1) 采集客观公开数据
            if prompt["scope"] == "single_stock":
                ctx_md, pool_map, data_summary = _collect_single_stock_context(db, target_code, target_name)
                if target_code in pool_map:
                    target_name_eff = pool_map[target_code]["name"]
                else:
                    target_name_eff = target_name
                guide_eff = _replace_symbol_placeholder(prompt["guide"], target_name_eff, target_code)
                sys_prompt = _SINGLE_SYS
            else:
                prefer_etf = prompt["group"] == "etf" or prompt["style"] == "etf"
                ctx_md, pool_map, data_summary = _collect_market_context(db, prefer_etf=prefer_etf)
                target_name_eff = ""
                guide_eff = prompt["guide"]
                sys_prompt = _MARKET_PICK_SYS if prompt["kind"] == "pick" else _MARKET_ANALYSIS_SYS

            user_content = f"## 策略提示词（{prompt['label']}）\n\n{guide_eff}\n\n---\n\n{ctx_md}"
            with _JOBS_LOCK:
                job["data_summary"] = data_summary
                job["target_name"] = target_name_eff
                job["steps"][0]["status"] = "done"
                job["steps"][0]["detail"] = data_summary
                job["steps"][1]["status"] = "running"
                job["steps"][1]["detail"] = f"正在调用 {len(target_models)} 个模型…"

            # 2) 并发调用大模型
            def _run_one(m: dict[str, Any]) -> dict[str, Any]:
                alias = str(m.get("alias") or m.get("model") or "")
                res = llm.call_llm(
                    db,
                    "ai_strategy",
                    user_content,
                    model_id=str(m.get("id") or ""),
                    system_override=sys_prompt,
                    max_tokens=2600,
                )
                if not res.get("ok"):
                    return {
                        "model_id": str(m.get("id") or ""),
                        "model_alias": alias,
                        "ok": False,
                        "error": str(res.get("error") or "调用失败"),
                        "report_markdown": "",
                        "picks": [],
                    }
                if prompt["scope"] == "market_pick":
                    clean_md, m_picks = _extract_picks(
                        str(res.get("content") or ""),
                        pool_map,
                        allow_fallback=True,
                    )
                else:
                    clean_md, m_picks = str(res.get("content") or "").strip(), []
                return {
                    "model_id": str(m.get("id") or ""),
                    "model_alias": str(res.get("model_alias") or alias),
                    "ok": True,
                    "error": "",
                    "report_markdown": clean_md,
                    "picks": m_picks,
                }

            model_results: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=min(4, len(target_models))) as ex:
                for mr in ex.map(_run_one, target_models):
                    model_results.append(mr)

            ok_models = [x for x in model_results if x["ok"]]
            if not ok_models:
                err_txt = "；".join(f"{x['model_alias']}: {x['error']}" for x in model_results) or "大模型调用失败"
                with _JOBS_LOCK:
                    job["status"] = "error"
                    job["error"] = err_txt
                    job["model_results"] = model_results
                    job["steps"][1]["status"] = "error"
                    job["steps"][1]["detail"] = err_txt[:120]
                    job["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _persist_jobs_snapshot(db)
                return

            with _JOBS_LOCK:
                job["steps"][1]["status"] = "done"
                job["steps"][1]["detail"] = f"{len(ok_models)}/{len(model_results)} 个模型成功返回"
                job["steps"][2]["status"] = "running"

            # 3) 交叉验证与归档
            vote_map: dict[str, dict[str, Any]] = {}
            for mr in ok_models:
                for p in mr["picks"]:
                    c = p["code"]
                    if c not in vote_map:
                        vote_map[c] = {
                            "code": c,
                            "name": p["name"],
                            "price": p["price"],
                            "reason": p["reason"],
                            "risk": p["risk"],
                            "votes": 1,
                            "models": [mr["model_alias"]],
                        }
                    else:
                        if mr["model_alias"] not in vote_map[c]["models"]:
                            vote_map[c]["models"].append(mr["model_alias"])
                            vote_map[c]["votes"] = len(vote_map[c]["models"])
                        if not vote_map[c]["reason"] and p["reason"]:
                            vote_map[c]["reason"] = p["reason"]
                        if not vote_map[c]["risk"] and p["risk"]:
                            vote_map[c]["risk"] = p["risk"]

            merged_picks = sorted(vote_map.values(), key=lambda x: (-x["votes"], x["code"]))
            consensus_picks = [x for x in merged_picks if x["votes"] >= 2]
            cv = {
                "total_models": len(model_results),
                "ok_models": len(ok_models),
                "consensus_count": len(consensus_picks),
                "consensus_codes": [x["code"] for x in consensus_picks],
                "summary": (
                    f"{len(ok_models)} 个模型交叉验证：{len(consensus_picks)} 只获多模型共识推荐，共提取 {len(merged_picks)} 只标的"
                    if len(ok_models) >= 2
                    else f"单模型（{ok_models[0]['model_alias']}）完成分析，提取 {len(merged_picks)} 只标的"
                ),
            }
            primary_md = ok_models[0]["report_markdown"]
            now_done = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            model_summary = " / ".join(x["model_alias"] for x in ok_models)

            if merged_picks:
                db.save_prompt_stock_picks(
                    [
                        {
                            "job_id": job_id,
                            "prompt_key": prompt["key"],
                            "prompt_label": prompt["label"],
                            "prompt_category": prompt["category"],
                            "prompt_style": prompt["style"],
                            "code": p["code"],
                            "name": p["name"],
                            "recommended_at": now_done,
                            "snapshot_at": now_done,
                            "rec_price": p["price"],
                            "basis": p["reason"],
                            "conclusion": f"共识 {p['votes']}/{len(ok_models)} 模型（{'/'.join(p['models'])}）" if len(ok_models) >= 2 else p["reason"],
                            "risks": [p["risk"]] if p["risk"] else [],
                            "model_name": "/".join(p["models"]),
                        }
                        for p in merged_picks
                    ]
                )

            db.save_prompt_analysis_record(
                {
                    "job_id": job_id,
                    "prompt_key": prompt["key"],
                    "prompt_label": prompt["label"],
                    "prompt_category": prompt["category"],
                    "scope": prompt["scope"],
                    "target_code": target_code,
                    "target_name": target_name_eff,
                    "analyzed_at": now_done,
                    "model_summary": model_summary,
                    "consensus_label": f"{len(consensus_picks)} 共识" if len(ok_models) >= 2 else "单模型",
                    "consensus_summary": cv["summary"],
                    "stance": "",
                    "data_summary": data_summary,
                    "report_markdown": primary_md,
                    "model_results": model_results,
                    "cross_validation": cv,
                }
            )

            with _JOBS_LOCK:
                job["status"] = "done"
                job["picks"] = merged_picks
                job["model_results"] = model_results
                job["cross_validation"] = cv
                job["report_markdown"] = primary_md
                job["steps"][2]["status"] = "done"
                job["steps"][2]["detail"] = cv["summary"]
                job["finished_at"] = now_done
            _persist_jobs_snapshot(db)
        except Exception as exc:
            with _JOBS_LOCK:
                job["status"] = "error"
                job["error"] = str(exc)
                for st in job["steps"]:
                    if st["status"] == "running":
                        st["status"] = "error"
                        st["detail"] = str(exc)[:120]
                job["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _persist_jobs_snapshot(db)

    threading.Thread(target=_worker, daemon=True, name=f"ai-strat-{job_id}").start()
    return dict(job)


def get_ai_strategy_job(db: Database, job_id: str) -> dict[str, Any]:
    jid = str(job_id or "").strip()
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
        if job:
            return dict(job)
    raw = db.read_state(JOBS_STATE_KEY) or {}
    for item in raw.get("items") or []:
        if item.get("job_id") == jid:
            return {"ok": True, **item}
    return {"ok": False, "error": "未找到该执行任务"}


def list_ai_picks(db: Database, *, prompt_key: str = "", category: str = "", q: str = "", limit: int = 200) -> dict[str, Any]:
    items = db.list_prompt_stock_picks(prompt_key=prompt_key, category=category, code=q, limit=limit)
    return {"ok": True, "items": items, "total": len(items)}


def delete_ai_pick(db: Database, pick_id: int) -> dict[str, Any]:
    ok = db.delete_prompt_stock_pick(int(pick_id))
    return {"ok": ok, "error": "" if ok else "未找到该推荐记录"}


def clear_ai_picks(db: Database) -> dict[str, Any]:
    deleted = db.clear_prompt_stock_picks()
    return {"ok": True, "deleted": deleted}


def list_ai_records(db: Database, *, prompt_key: str = "", category: str = "", q: str = "", limit: int = 100) -> dict[str, Any]:
    items = db.list_prompt_analysis_records(prompt_key=prompt_key, category=category, query=q, limit=limit)
    return {"ok": True, "items": items, "total": len(items)}


def delete_ai_record(db: Database, record_id: int) -> dict[str, Any]:
    ok = db.delete_prompt_analysis_record(int(record_id))
    return {"ok": ok, "error": "" if ok else "未找到该分析记录"}
