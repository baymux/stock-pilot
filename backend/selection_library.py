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
BUILTIN_PATH = Path(__file__).resolve().with_name("default_selection_library.json")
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


def _rows_to_items(rows: dict[str, Any], *, is_builtin: bool = False) -> list[dict[str, Any]]:
    result = []
    for n in sorted(CATEGORIES):
        title, text = rows[str(n)]
        grp = CATEGORIES[n]
        kind = "pick" if n in STYLE else "analysis"
        style = STYLE.get(n, "")
        lbl = TITLES.get(n, title)
        cat_lbl = GROUP_LABELS.get(grp, grp)
        tslot = classify_time_slot(lbl, cat_lbl)
        item = dict(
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
        )
        if is_builtin:
            item["is_builtin"] = True
        result.append(item)
    return result


def originals():
    if not PATH.exists():
        return []
    rows = json.loads(PATH.read_text(encoding="utf-8"))
    return _rows_to_items(rows, is_builtin=False)


def builtin_originals() -> list[dict[str, Any]]:
    if not BUILTIN_PATH.exists():
        return []
    rows = json.loads(BUILTIN_PATH.read_text(encoding="utf-8"))
    return _rows_to_items(rows, is_builtin=True)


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
        raw_total=(len(CATEGORIES) + len(DUPLICATES)) if items else 0,
        exact_duplicates_removed=len(DUPLICATES) if items else 0,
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
