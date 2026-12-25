# -*- coding: utf-8 -*-
from __future__ import annotations

"""本机 45 条提示词库：安全读取、检索、单条执行与历史留档（纯标准库）。

设计原则：
  1. 只读本机 `data/selection_library.json`（不访问桌面、不自动群发/执行任何嵌入式指令）。
  2. 分类清晰：选股策略 / 深度分析 / 盘面与风险，便于小白一键检索和预览全文。
  3. 仅在用户主动点击「执行这条」时，才把选定提示词交给当前配置的 AI 模型运行，并写入 SQLite 历史表。
"""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

from .config import DATA_DIR, normalize_code
from .db import Database
from .llm import call_llm_custom

LIBRARY_PATH = DATA_DIR / "selection_library.json"

# 45 条去重后的编号 → (大类key, 中文细分标签)
# 原表 53 行中 8 条与已有正文完全重复：7->4, 19->12, 23->8, 26->25, 37->25, 43->32, 44->17, 50->28
CATEGORY_META = {
    "all": "全部",
    "pick": "选股策略",
    "analysis": "深度分析",
    "risk": "盘面与风险",
}

_GROUP_MAP: dict[int, tuple[str, str]] = {
    # 价值与财务
    1: ("pick", "价值财务"),
    16: ("analysis", "价值财务"),
    32: ("pick", "价值财务"),
    33: ("analysis", "价值财务"),
    45: ("analysis", "价值财务"),
    # 中线趋势
    8: ("pick", "中线趋势"),
    18: ("pick", "中线趋势"),
    39: ("pick", "中线趋势"),
    42: ("pick", "中线趋势"),
    # 回踩与低吸
    9: ("pick", "回踩低吸"),
    28: ("pick", "回踩低吸"),
    49: ("pick", "回踩低吸"),
    # 短线突破
    2: ("pick", "短线突破"),
    25: ("pick", "短线突破"),
    31: ("pick", "短线突破"),
    35: ("pick", "短线突破"),
    36: ("pick", "短线突破"),
    41: ("pick", "短线突破"),
    # 早盘量价
    11: ("pick", "早盘量价"),
    22: ("pick", "早盘量价"),
    # 资金与筹码
    21: ("analysis", "资金筹码"),
    # 板块主线
    27: ("pick", "板块主线"),
    47: ("pick", "板块主线"),
    51: ("pick", "板块主线"),
    52: ("analysis", "板块主线"),
    # 政策与事件
    4: ("pick", "政策事件"),
    29: ("analysis", "政策事件"),
    48: ("analysis", "政策事件"),
    53: ("analysis", "政策事件"),
    # 缠论与形态
    34: ("analysis", "缠论形态"),
    # ETF 与跨境
    24: ("pick", "ETF轮动"),
    # 大盘与复盘
    3: ("risk", "大盘复盘"),
    10: ("risk", "大盘复盘"),
    13: ("risk", "大盘复盘"),
    17: ("risk", "大盘复盘"),
    30: ("risk", "大盘复盘"),
    # 多维综合
    5: ("pick", "多维综合"),
    6: ("pick", "多维综合"),
    12: ("pick", "多维综合"),
    14: ("analysis", "多维综合"),
    15: ("pick", "多维综合"),
    20: ("analysis", "多维综合"),
    38: ("pick", "多维综合"),
    40: ("risk", "风险排雷"),
    46: ("pick", "多维综合"),
}

_TITLE_OVERRIDES: dict[int, str] = {
    2: "一周短线选股",
    36: "短线量价与风险监测",
    47: "板块资金与六维选股",
}


def clean_prompt_text(text: str) -> str:
    """清理外发钉钉/飞书等自动化指令残留，保留正文分段与核心研究逻辑。"""
    s = str(text or "").replace("最后将结果通过钉钉发送给我", "").replace("并发送钉钉", "")
    lines = [
        line for line in s.splitlines()
        if not re.search(r"钉钉|dingtalk|发送(?:到|至)飞书", line, re.I)
    ]
    return "\n".join(lines).strip()


def import_workbook(xlsx_path: Path, dest_path: Path | None = None) -> int:
    """离线导入两列 xlsx 提示词工作簿（A列标题、B列正文），按正文去重并原子写入 JSON。"""
    out_path = dest_path or LIBRARY_PATH
    with ZipFile(xlsx_path) as archive:
        def _read_xml(name: str) -> ElementTree.Element:
            if archive.getinfo(name).file_size > 4_000_000:
                raise ValueError("工作表体积超过 4MB 安全上限")
            return ElementTree.fromstring(archive.read(name))

        strings = ["".join(node.itertext()) for node in _read_xml("xl/sharedStrings.xml")]
        dedup: dict[str, list[str]] = {}
        seen_body: set[str] = set()
        for row in _read_xml("xl/worksheets/sheet1.xml").findall(".//{*}row"):
            cells: dict[str, str] = {}
            for c in row:
                ref = str(c.get("r") or "")
                col = ref[:1]
                if col not in ("A", "B"):
                    continue
                if c.get("t") == "s":
                    v = c.findtext("{*}v")
                    if v is not None:
                        cells[col] = strings[int(v)]
                else:
                    cells[col] = "".join(c.itertext())
            body = clean_prompt_text(cells.get("B", ""))
            title = str(cells.get("A", "")).strip()
            if not body or not title or body in seen_body:
                continue
            seen_body.add(body)
            row_no = str(row.get("r") or len(dedup) + 1)
            dedup[row_no] = [title, body]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=out_path.parent, delete=False) as tmp:
        json.dump(dedup, tmp, ensure_ascii=False, indent=2)
    os.replace(tmp.name, out_path)
    return len(dedup)


def _load_raw(path: Path | None = None) -> dict[str, list[str]]:
    target = path or LIBRARY_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def list_prompts(
    query: str = "",
    category: str = "all",
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """列出并筛选本机提示词库。"""
    raw = _load_raw(path)
    q = str(query or "").strip().lower()
    cat = category if category in CATEGORY_META else "all"

    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {"all": 0, "pick": 0, "analysis": 0, "risk": 0}

    for k in sorted(raw.keys(), key=lambda x: int(x) if str(x).isdigit() else 9999):
        val = raw.get(k)
        if not isinstance(val, list) or len(val) < 2:
            continue
        num = int(k) if str(k).isdigit() else 0
        raw_title = str(val[0] or "").strip()
        text = clean_prompt_text(str(val[1] or ""))
        if not text:
            continue
        c_key, group_label = _GROUP_MAP.get(num, ("analysis", "通用研究"))
        counts["all"] += 1
        counts[c_key] = counts.get(c_key, 0) + 1
        if cat != "all" and c_key != cat:
            continue
        display_title = _TITLE_OVERRIDES.get(num, raw_title) or f"提示词 #{k}"
        if q and q not in display_title.lower() and q not in raw_title.lower() and q not in group_label.lower() and q not in text.lower():
            continue
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        items.append(
            {
                "key": f"text_{k}",
                "num": num,
                "title": display_title,
                "raw_title": raw_title,
                "category": c_key,
                "category_label": CATEGORY_META.get(c_key, "深度分析"),
                "group_label": group_label,
                "preview": first_line[:90],
                "text": text,
                "char_count": len(text),
            }
        )

    return {
        "ok": True,
        "available": bool(raw),
        "total_all": counts["all"],
        "counts": counts,
        "items": items,
    }


def get_prompt(prompt_key: str, *, path: Path | None = None) -> dict[str, Any] | None:
    pk = str(prompt_key or "").strip()
    if pk.isdigit():
        pk = f"text_{pk}"
    data = list_prompts(path=path)
    for item in data["items"]:
        if item["key"] == pk:
            return item
    return None


def _build_context_snapshot(ctx: Any, target_code: str = "") -> str:
    """只附带真实可见的本地上下文（预算、自选/持仓、可选标的），不编造行情。"""
    parts: list[str] = []
    try:
        rc = ctx.db.get_risk_config()
        budget = float(rc.get("usable_budget") or 0.0)
        parts.append(f"【用户入场预算】约 ¥{budget:,.0f}" if budget > 0 else "【用户入场预算】未设定上限")
    except Exception:
        pass
    try:
        wl = ctx.db.list_watchlist() or []
        if wl:
            wl_str = "、".join(f"{w.get('name', '')}({w.get('code', '')})" for w in wl[:12])
            parts.append(f"【当前自选】{wl_str}")
    except Exception:
        pass
    code = normalize_code(target_code)
    if code:
        parts.append(f"【重点研究标的】{code}")
        try:
            res = ctx.analyze_symbol(code, period="1d", force_refresh=False)
            if isinstance(res, dict) and res.get("bars"):
                last = res["bars"][-1]
                dec = res.get("decision") or {}
                parts.append(
                    f"最新收盘 {last.get('close')}（{last.get('time')}，涨跌 {last.get('pct')}%），"
                    f"规则体检结论：{dec.get('badge') or dec.get('action') or '未知'}"
                )
        except Exception:
            pass
    return "\n".join(parts)


def run_single_prompt(
    ctx: Any,
    prompt_key: str,
    *,
    user_input: str = "",
    target_code: str = "",
    model_id: str | None = None,
    include_context: bool = True,
    path: Path | None = None,
) -> dict[str, Any]:
    """用当前配置的 AI 模型执行一条本机提示词，并保存结果到本地 SQLite 历史表。"""
    prompt_item = get_prompt(prompt_key, path=path)
    if not prompt_item:
        return {"ok": False, "error": f"未找到提示词：{prompt_key}"}

    sys_prompt = (
        "你是 Stock Pilot（稳赚小助手）的研究助手。请严格遵循用户选定的研究提示词框架，"
        "用清晰易懂的中文大白话输出，不承诺收益、不自动下单。如果缺少实时全市场报表或某些财务数据，"
        "必须明确标注「待核/暂无数据」，绝不能编造数字或行情。"
    )
    sections = [f"【选定提示词：{prompt_item['title']}（{prompt_item['group_label']}）】\n{prompt_item['text']}"]
    if include_context:
        snap = _build_context_snapshot(ctx, target_code=target_code)
        if snap:
            sections.append(snap)
    extra = str(user_input or "").strip()
    if extra:
        sections.append(f"【本次补充说明/问题】\n{extra}")
    else:
        sections.append("请按上述研究框架给出清晰、可核对的研究结论、候选观察点、风险点与下一步核对清单。")

    user_msg = "\n\n".join(sections)
    llm_res = call_llm_custom(
        ctx.db,
        sys_prompt,
        user_msg,
        model_id=model_id,
        role="deep",
        max_tokens=1600,
    )
    if not llm_res.get("ok"):
        return llm_res

    run_row = ctx.db.add_prompt_library_run(
        prompt_key=prompt_item["key"],
        prompt_title=prompt_item["title"],
        category=prompt_item["category"],
        target_code=normalize_code(target_code),
        user_input=extra,
        model_alias=str(llm_res.get("model_alias") or llm_res.get("model") or ""),
        content=str(llm_res.get("content") or ""),
    )
    return {
        "ok": True,
        "prompt": prompt_item,
        "run": run_row,
        "model_alias": llm_res.get("model_alias") or llm_res.get("model") or "",
        "content": llm_res.get("content") or "",
        "truncated_reasoning": bool(llm_res.get("truncated_reasoning")),
    }
