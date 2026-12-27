from __future__ import annotations

"""本机提示词库。仅离线导入已归类的两列工作簿，服务不访问桌面或执行表格内容。"""
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

from .config import DATA_DIR
from .pool_rules import DUPLICATES, GROUPS

PATH = DATA_DIR / "selection_library.json"
CATEGORIES = {n: group for group, _, numbers, _ in GROUPS for n in numbers if n not in DUPLICATES}
STYLES = {
    "pullback": (8, 9, 15, 28, 49),
    "short": (2, 4, 11, 22, 25, 31, 35, 36, 41, 47, 51),
    "mid": (18, 27, 39, 42),
    "long": (1, 32),
    "etf": (24,),
    "balanced": (5, 6, 12, 38, 46),
}
STYLE = {n: k for k, numbers in STYLES.items() for n in numbers}
TITLES = {2: "一周短线选股", 36: "短线量价与风险监测", 47: "板块资金与六维选股"}
GROUP_ORDER = {g[0]: idx + 1 for idx, g in enumerate(GROUPS)}
GROUP_LABELS = {g[0]: g[1] for g in GROUPS}
GROUP_DESCS = {g[0]: g[3] for g in GROUPS}
STYLE_LABELS = {
    "pullback": "低吸",
    "short": "短线",
    "mid": "中线",
    "long": "长线",
    "etf": "ETF 轮动",
    "balanced": "多策略",
}
NEAR_DUPLICATES = {2: "text_25"}
SINGLE_STOCK_IDS = frozenset({16, 32, 33, 34, 41, 42, 45})
SCOPE_LABELS = {
    "single_stock": "需指定个股",
    "market_pick": "全市场选股",
    "market_analysis": "全市场研判",
}
TIME_SLOT_LABELS = {
    "morning": "早盘",
    "intraday": "盘中",
    "tail": "尾盘",
    "post_close": "盘后复盘",
    "anytime": "全时段",
}


def classify_time_slot(label: str, category: str = "") -> str:
    txt = f"{label} {category}"
    if any(k in txt for k in ("收盘复盘", "盘后", "今日复盘", "今日总结")):
        return "post_close"
    if ("早盘" in txt or "集合竞价" in txt) and "自适应" not in txt:
        return "morning"
    if "尾盘" in txt:
        return "tail"
    if any(k in txt for k in ("盘前/盘中", "超短线", "大游资", "打板", "短线量价")):
        return "intraday"
    return "anytime"


def current_market_slot(now=None) -> dict[str, Any]:
    from . import calendar_cn as cal
    t = now or cal.now_cn()
    hm = t.strftime("%H:%M")
    is_td = bool(cal.is_trading_day(t.date()))
    if not is_td:
        return dict(slot="holiday", label="休市/复盘时段", is_trading_day=False, hm=hm)
    if hm < "11:30":
        return dict(slot="morning", label="早盘时段", is_trading_day=True, hm=hm)
    if hm < "14:00":
        return dict(slot="afternoon", label="午盘时段", is_trading_day=True, hm=hm)
    if hm < "15:00":
        return dict(slot="tail", label="尾盘时段", is_trading_day=True, hm=hm)
    return dict(slot="post_close", label="盘后复盘时段", is_trading_day=True, hm=hm)


def check_prompt_time_eligibility(prompt: dict[str, Any], now=None) -> tuple[bool, str]:
    ms = current_market_slot(now)
    ps = str(prompt.get("time_slot") or classify_time_slot(str(prompt.get("label") or ""), str(prompt.get("category") or "")))
    cur = ms["slot"]
    if ps == "morning":
        return (True, "早盘窗口适用") if cur == "morning" else (False, "仅早盘时段执行，当前已过早盘")
    if ps == "post_close":
        return (True, "盘后复盘适用") if cur in ("post_close", "holiday") else (False, "尚未收盘，收盘后（15:00后）执行")
    if ps == "tail":
        return (True, "尾盘窗口适用") if cur == "tail" else (False, "仅尾盘时段（14:00–14:59）执行")
    if ps == "intraday":
        return (True, "盘中窗口适用") if cur in ("morning", "afternoon", "tail") else (False, "盘中短线策略，当前已休市")
    return True, "全时段适用"
_SINGLE_STOCK_HINTS = ("【股票", "[股票", "对我提供的股票", "指定股票", "目标股票", "目标标的", "输入股票")
PURPOSES = {
    1: "按 PE(TTM)、3 年扣非盈利、ROE、营收增速与现金流粗筛价值股",
    2: "筛一周内热门政策板块、均线多头、主力流入且无减持雷区的短线股（简版）",
    3: "生成 A 股每日收盘复盘报告，梳理指数、情绪、热点与明日策略",
    4: "挖掘政策驱动与重大会议催化的短线题材机会及核心受益标的",
    5: "全能投研总控框架，串联市场环境、板块主线、个股筛选与风控",
    6: "四模式全能执行器，覆盖选股、个股诊断、大盘研判与涨停打板",
    8: "在高流动性 A 股中寻找趋势确立后的回踩确认点，规避超短噪声",
    9: "融合大盘环境闸门，筛选低吸与圆弧底形态的高胜率标的",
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
    28: "低吸与追涨双策略实战筛选，明确入场前提与风控止损条件",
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
}


def _fallback_purpose(text: str) -> str:
    for line in str(text or "").splitlines():
        cleaned = re.sub(r"^[#*\-\s\d.]+", "", line).strip()
        if cleaned:
            return cleaned[:48] + ("…" if len(cleaned) > 48 else "")
    return "按提示词全文对当前行情快照执行专项研究"


def _type_label(kind: str, style: str) -> str:
    if kind == "pick":
        return f"选股 · {STYLE_LABELS.get(style, '综合')}"
    return "分析"


def category_to_group(category: str) -> str:
    cat = str(category or "").strip()
    for k, label, _nums, _desc in GROUPS:
        if cat == label or cat == k:
            return k
    return "multi"


def _infer_requires_symbol(guide: str, kind: str) -> bool:
    if kind == "pick":
        return False
    head = str(guide or "")[:800]
    return any(tok in head for tok in _SINGLE_STOCK_HINTS)


def _scope_of(kind: str, requires_symbol: bool) -> str:
    if requires_symbol:
        return "single_stock"
    return "market_pick" if kind == "pick" else "market_analysis"


def enrich_custom_prompt(row: dict[str, Any]) -> dict[str, Any]:
    kind = "analysis" if str(row.get("kind") or "") == "analysis" else "pick"
    style = str(row.get("style") or "") if kind == "pick" else ""
    if kind == "pick" and style not in STYLE_LABELS:
        style = "balanced"
    category = str(row.get("category") or "多维综合").strip() or "多维综合"
    grp = str(row.get("group_key") or "").strip() or category_to_group(category)
    guide = str(row.get("guide") or "")
    purpose = str(row.get("purpose") or "").strip() or _fallback_purpose(guide)
    pk = str(row.get("prompt_key") or row.get("key") or "")
    raw_req = row.get("requires_symbol")
    req_sym = bool(raw_req) if raw_req is not None else _infer_requires_symbol(guide, kind)
    if kind == "pick" and not raw_req:
        req_sym = False
    scope = _scope_of(kind, req_sym)
    label_s = str(row.get("label") or pk).strip()
    tslot = classify_time_slot(label_s, category)
    return dict(
        key=pk,
        label=label_s,
        title=label_s,
        guide=guide,
        group=grp,
        category=category,
        category_order=0,
        category_desc="用户自定义提示词",
        kind=kind,
        kind_label="选股" if kind == "pick" else "分析",
        style=style,
        style_label=STYLE_LABELS.get(style, "") if kind == "pick" else "",
        type_label=_type_label(kind, style),
        scope=scope,
        scope_label=SCOPE_LABELS[scope],
        requires_symbol=req_sym,
        time_slot=tslot,
        time_slot_label=TIME_SLOT_LABELS[tslot],
        purpose=purpose,
        near_duplicate_of="",
        is_custom=True,
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


def clean(text):
    """保留正文和分段，移除外发要求，不执行任何嵌入式指令。"""
    text = text.replace("最后将结果通过钉钉发送给我", "").replace("并发送钉钉", "")
    return "\n".join(line for line in text.splitlines()
                     if not re.search(r"钉钉|dingtalk|发送(?:到|至)飞书", line, re.I)).strip()


def parse_workbook(path):
    with ZipFile(path) as archive:
        def xml(name):
            if archive.getinfo(name).file_size > 4_000_000:
                raise ValueError("工作表过大")
            return ElementTree.fromstring(archive.read(name))
        strings = ["".join(node.itertext()) for node in xml("xl/sharedStrings.xml")]
        rows = {}
        for row in xml("xl/worksheets/sheet1.xml").findall(".//{*}row"):
            cells = {c.get("r")[0]: strings[int(c.findtext("{*}v"))]
                     for c in row if c.get("t") == "s" and c.get("r")[0] in "AB"}
            if cells.get("B"):
                rows[int(row.get("r"))] = (cells.get("A", "").strip(), clean(cells["B"]))
    if (set(rows) != set(CATEGORIES) | set(DUPLICATES)
            or any(rows[i][1] != rows[j][1] for i, j in DUPLICATES.items())
            or any(not title or not body for title, body in rows.values())):
        raise ValueError("表格与已分类的 53 条提示词不匹配，请检查两列正文和顺序")
    return {str(n): rows[n] for n in sorted(CATEGORIES)}


def originals():
    if not PATH.exists():
        return []
    rows = json.loads(PATH.read_text(encoding="utf-8"))
    result = []
    for n in sorted(CATEGORIES):
        title, text = rows[str(n)]
        grp = CATEGORIES[n]
        kind = "pick" if n in STYLE else "analysis"
        style = STYLE.get(n, "")
        lbl = TITLES.get(n, title)
        cat_lbl = GROUP_LABELS.get(grp, grp)
        tslot = classify_time_slot(lbl, cat_lbl)
        result.append(dict(
            key=f"text_{n}",
            label=lbl,
            title=title,
            guide=text,
            group=grp,
            category=cat_lbl,
            category_order=GROUP_ORDER.get(grp, 99),
            category_desc=GROUP_DESCS.get(grp, ""),
            kind=kind,
            kind_label="选股" if kind == "pick" else "分析",
            style=style,
            style_label=STYLE_LABELS.get(style, "") if kind == "pick" else "",
            type_label=_type_label(kind, style),
            scope=_scope_of(kind, n in SINGLE_STOCK_IDS),
            scope_label=SCOPE_LABELS[_scope_of(kind, n in SINGLE_STOCK_IDS)],
            requires_symbol=(n in SINGLE_STOCK_IDS),
            time_slot=tslot,
            time_slot_label=TIME_SLOT_LABELS[tslot],
            purpose=PURPOSES.get(n) or _fallback_purpose(text),
            near_duplicate_of=NEAR_DUPLICATES.get(n, ""),
            is_custom=False,
        ))
    return result


BUILTIN_PROMPT_SPECS: list[dict[str, Any]] = [
    {
        "key": "builtin_value_leader",
        "label": "价值与现金流选股",
        "group": "value",
        "kind": "pick",
        "style": "long",
        "scope": "market_pick",
        "time_slot": "anytime",
        "purpose": "筛选低估值、盈利稳健、现金流扎实的价值核心标的",
        "guide": (
            "请基于当前提供的全市场真实行情、估值、资金流与公告线索，筛选基本面扎实的价值与现金流候选标的：\n"
            "1. 优先剔除亏损、ST、近期减持/解禁/问询等风险标的；\n"
            "2. 重点关注估值合理（PE/PB 相对稳健）、盈利持续性好、分红或现金流质量较高的行业核心资产；\n"
            "3. 说明每只候选股的核心安全边际、催化因素与潜在风险，缺失财务指标标注「待核」；\n"
            "4. 给出观察价格区间与失效条件，严禁承诺收益，最多推荐 5 只。"
        ),
    },
    {
        "key": "builtin_trend_mid",
        "label": "中线趋势主升选股",
        "group": "trend",
        "kind": "pick",
        "style": "mid",
        "scope": "market_pick",
        "time_slot": "anytime",
        "purpose": "捕捉站稳中期均线、趋势向上且资金承接良好的波段标的",
        "guide": (
            "请基于当前全市场行情与候选池数据，筛选具备中线趋势特征的波段候选标的：\n"
            "1. 优先选择均线结构向上（站稳 20 日线且中期趋势未破坏）、偏离度不过热的标的；\n"
            "2. 结合板块强弱、成交活跃度与基本面逻辑，剔除高位情绪加速或放量破位个股；\n"
            "3. 对每只候选标的说明趋势依据、支撑/压力参考与趋势失效止损条件；\n"
            "4. 若当前大盘处于弱势防守阶段，可减少推荐数量或给出空数组。"
        ),
    },
    {
        "key": "builtin_pullback_low",
        "label": "趋势回踩低吸选股",
        "group": "pullback",
        "kind": "pick",
        "style": "pullback",
        "scope": "market_pick",
        "time_slot": "anytime",
        "purpose": "寻找强势股或主线 ETF 回踩支撑位、缩量企稳的低吸机会",
        "guide": (
            "请从当前全市场行情与活跃候选池中筛选适合「回踩低吸」而非追高的标的：\n"
            "1. 优先筛选前期趋势向好、近期温和回踩 5 日/10 日/20 日线附近且跌势趋缓的标的；\n"
            "2. 严格区分「缩量健康整理」与「放量破位下跌」，剔除基本面利空与连续阴跌弱势股；\n"
            "3. 明确写出观察支撑位、放量确认信号与跌破止损线，禁止追高打板；\n"
            "4. 数据不足之处请标注「待核」，最多推荐 5 只。"
        ),
    },
    {
        "key": "builtin_short_theme",
        "label": "主线题材短线选股",
        "group": "speed",
        "kind": "pick",
        "style": "short",
        "scope": "market_pick",
        "time_slot": "intraday",
        "purpose": "盘中聚焦主线热点与量价共振的短线强势观察标的",
        "guide": (
            "请结合当前盘中指数、资金主线、热股榜单与快讯催化，筛选短线题材强势候选：\n"
            "1. 聚焦当日资金认可度高、板块联动性强的核心主线，避免无量孤立异动股；\n"
            "2. 核查连板/涨幅位置与情绪拥挤度，提示追高风险并剔除明显利空或高位派发标的；\n"
            "3. 每只标的输出催化逻辑、分时/均线观察位及严格的短线止损位；\n"
            "4. 若市场退潮或跌停家数明显占优，应优先提示防守观望，允许空数组。"
        ),
    },
    {
        "key": "builtin_morning_open",
        "label": "早盘强弱与承接选股",
        "group": "open",
        "kind": "pick",
        "style": "short",
        "scope": "market_pick",
        "time_slot": "morning",
        "purpose": "早盘观察开盘强弱、板块发酵与资金承接情况筛选候选",
        "guide": (
            "请基于当前早盘行情数据、涨跌广度、主线题材与最新隔夜/早间快讯进行早盘筛选：\n"
            "1. 优先识别早盘强于大盘、成交活跃且承接稳定的板块核心标的或宽基/行业 ETF；\n"
            "2. 剔除大幅高开无承接或明显低开破位的标的，警惕早盘冲高回落陷阱；\n"
            "3. 若缺少同刻量比或竞价细节，请明确标注「待核」并仅作盘中观察；\n"
            "4. 给出清晰的跟踪条件与纪律止损参考，最多推荐 5 只。"
        ),
    },
    {
        "key": "builtin_tail_pick",
        "label": "尾盘低风险潜伏选股",
        "group": "pullback",
        "kind": "pick",
        "style": "short",
        "scope": "market_pick",
        "time_slot": "tail",
        "purpose": "尾盘筛选全天承接稳健、趋势未坏且隔夜风险可控的标的",
        "guide": (
            "请结合尾盘最新行情、全天板块强弱与资金流向，筛选隔夜风险相对可控的观察标的：\n"
            "1. 优先关注全天震荡抗跌、尾盘稳步站在日内均价或短期均线上方的强势主线或 ETF；\n"
            "2. 排除尾盘偷袭急拉、炸板回落、公告风险不明或情绪退潮方向的标的；\n"
            "3. 明确写出次日开盘验证条件（高开/平开/低开应对）与防守止损位；\n"
            "4. 缺失逐笔或集合竞价信息时标注「待核」，最多推荐 5 只。"
        ),
    },
    {
        "key": "builtin_etf_rotation",
        "label": "核心 ETF 轮动选股",
        "group": "etf",
        "kind": "pick",
        "style": "etf",
        "scope": "market_pick",
        "time_slot": "anytime",
        "purpose": "在宽基、红利、行业与商品 ETF 中筛选动量占优的低费率标的",
        "guide": (
            "请仅在 ETF 标的范围内（如宽基指数、红利低波、消费、医药、半导体、黄金、券商/银行 ETF 等）进行轮动筛选：\n"
            "1. 结合当前市场风险偏好，弱市优先防守型（红利/债券/黄金等），强市关注高弹性主线 ETF；\n"
            "2. 评估动量强弱、波动率与流动性，跨境 ETF 需额外提醒溢价率与海外休市风险（缺失写「待核」）；\n"
            "3. 给出仓位分层建议、分批低吸参考区间与止损纪律，不输出个股；\n"
            "4. 最多推荐 5 只 ETF。"
        ),
    },
    {
        "key": "builtin_multi_balanced",
        "label": "多维共振综合选股",
        "group": "multi",
        "kind": "pick",
        "style": "balanced",
        "scope": "market_pick",
        "time_slot": "anytime",
        "purpose": "综合趋势、资金、估值、催化与风控筛选稳健高胜率标的",
        "guide": (
            "请综合市场环境、板块资金流向、趋势结构、基本面/估值与消息催化执行多维共振选股：\n"
            "1. 先明确当前大盘属于进攻、震荡还是防守阶段，并设定合理的候选风险偏好；\n"
            "2. 从活跃候选池与 ETF 池中筛选多维度共振度最高、且无明显硬伤/风险红灯的标的；\n"
            "3. 对每只入选标的同时列出「核心支撑理由」「主要反面风险」与「失效退出条件」；\n"
            "4. 未提供的指标明确标注「待核」，最多推荐 5 只。"
        ),
    },
    {
        "key": "builtin_post_close_recap",
        "label": "每日收盘全景复盘",
        "group": "market",
        "kind": "analysis",
        "style": "",
        "scope": "market_analysis",
        "time_slot": "post_close",
        "purpose": "盘后全面梳理指数、广度、资金主线、风险与下一交易日应对",
        "guide": (
            "请基于当前提供的收盘行情、涨跌广度、资金流向、热点题材与快讯，生成一份小白也能看懂的盘后全景复盘：\n"
            "1. **一句话定调**：今天市场偏强、震荡还是防守退潮？建议总仓位上限区间是多少？\n"
            "2. **指数与情绪**：比较沪深创强弱与短线赚钱效应，指出分歧或冰点信号；\n"
            "3. **主线与回避**：列出最值得持续跟踪的 2–3 个方向，以及明显退潮/流出需回避的方向；\n"
            "4. **明日预案**：给出强/弱两种情景下的开盘观察重点与风控纪律。缺失数据请写「待核」。"
        ),
    },
    {
        "key": "builtin_policy_catalyst",
        "label": "政策催化与主线研判",
        "group": "news",
        "kind": "analysis",
        "style": "",
        "scope": "market_analysis",
        "time_slot": "anytime",
        "purpose": "拆解最新政策新闻与重大事件对行业及资金主线的传导影响",
        "guide": (
            "请基于当前提供的快讯、政策事件、市场热点与板块表现，完成一次消息面与产业主线研判：\n"
            "1. 提炼真正有实质影响的利好/利空事件，严格区分「已落地政策」与「市场传闻/预期」；\n"
            "2. 按事件 → 受益/受损行业 → 资金是否验证的顺序拆解传导逻辑；\n"
            "3. 提醒哪些题材已大幅透支需防利好兑现，哪些方向仍处于低位观察阶段；\n"
            "4. 不推荐直接追高，未提供的细节标注「待核」。"
        ),
    },
    {
        "key": "builtin_stock_clinic",
        "label": "个股全面体检深诊",
        "group": "value",
        "kind": "analysis",
        "style": "",
        "scope": "single_stock",
        "requires_symbol": True,
        "time_slot": "anytime",
        "purpose": "对指定个股/ETF 进行基本面、估值、技术位与风险点全面体检",
        "guide": (
            "请对【股票代码/名称】执行一次结构化全面体检，用新手也能看懂的中文输出：\n"
            "1. **综合结论**：当前偏「可观察 / 持有跟踪 / 谨慎回避」哪一档？一句话讲明原因；\n"
            "2. **基本面与风险排查**：结合已有公告、研报、质押/解禁/亏损等线索标出红黄灯风险；\n"
            "3. **估值与性价比**：用对应框架（成长看 PS/研发/现金，价值/金融看 PE/PB/股息）评估当前位置，缺失项写「待核」；\n"
            "4. **技术位置与纪律**：给出关键支撑位、压力位、追高警戒线与建议止损参考。"
        ),
    },
    {
        "key": "builtin_chan_structure",
        "label": "个股走势结构与买卖点",
        "group": "structure",
        "kind": "analysis",
        "style": "",
        "scope": "single_stock",
        "requires_symbol": True,
        "time_slot": "anytime",
        "purpose": "剖析指定个股的趋势阶段、均线/中枢结构与关键买卖防守位",
        "guide": (
            "请结合【股票代码/名称】的日K线、均线系统、成交量与多指标共振状态，分析其走势结构：\n"
            "1. **当前阶段判断**：处于上升趋势、箱体震荡、回踩确认还是下跌寻底？\n"
            "2. **多空关键位**：列出上方压力区、下方支撑区与短期多空分界线；\n"
            "3. **量价与背离观察**：分析近期上涨/下跌的量能配合情况，指出潜在背离或突破失效条件（缺分时/逐笔写「待核」）；\n"
            "4. **执行计划建议**：分别说明空仓者（等什么位置/信号）与持仓者（什么时候减仓/止损）的纪律。"
        ),
    },
]


def builtin_originals() -> list[dict[str, Any]]:
    result = []
    for spec in BUILTIN_PROMPT_SPECS:
        grp = str(spec["group"])
        kind = str(spec["kind"])
        style = str(spec.get("style") or "")
        cat_lbl = GROUP_LABELS.get(grp, grp)
        scope = str(spec["scope"])
        tslot = str(spec.get("time_slot") or classify_time_slot(spec["label"], cat_lbl))
        result.append(dict(
            key=spec["key"],
            label=spec["label"],
            title=spec["label"],
            guide=spec["guide"],
            group=grp,
            category=cat_lbl,
            category_order=GROUP_ORDER.get(grp, 99),
            category_desc=GROUP_DESCS.get(grp, ""),
            kind=kind,
            kind_label="选股" if kind == "pick" else "分析",
            style=style,
            style_label=STYLE_LABELS.get(style, "") if kind == "pick" else "",
            type_label=_type_label(kind, style),
            scope=scope,
            scope_label=SCOPE_LABELS[scope],
            requires_symbol=bool(spec.get("requires_symbol", scope == "single_stock")),
            time_slot=tslot,
            time_slot_label=TIME_SLOT_LABELS[tslot],
            purpose=spec["purpose"],
            near_duplicate_of="",
            is_custom=False,
            is_builtin=True,
        ))
    return result


def effective_originals() -> list[dict[str, Any]]:
    local = originals()
    return local if local else builtin_originals()


def dedup_summary():
    local = originals()
    source_mode = "local_workbook" if local else "builtin_default"
    items = local if local else builtin_originals()
    cats = []
    for idx, (k, label, _nums, desc) in enumerate(GROUPS, start=1):
        sub = [x for x in items if x["group"] == k]
        cats.append(dict(
            key=k,
            label=label,
            order=idx,
            desc=desc,
            count=len(sub),
            pick_count=sum(1 for x in sub if x["kind"] == "pick"),
            analysis_count=sum(1 for x in sub if x["kind"] == "analysis"),
        ))
    return dict(
        source_mode=source_mode,
        raw_total=(len(CATEGORIES) + len(DUPLICATES)) if local else len(items),
        exact_duplicates_removed=len(DUPLICATES) if local else 0,
        near_duplicate_count=sum(1 for x in items if x.get("near_duplicate_of")),
        unique_total=len(items),
        pick_count=sum(1 for x in items if x["kind"] == "pick"),
        analysis_count=sum(1 for x in items if x["kind"] == "analysis"),
        categories=cats,
    )


def install(path):
    rows = parse_workbook(path)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PATH.parent, delete=False) as tmp:
        json.dump(rows, tmp, ensure_ascii=False)
    os.replace(tmp.name, PATH)
    return len(rows)


if __name__ == "__main__":
    import sys
    print("已导入提示词", install(Path(sys.argv[1])))
