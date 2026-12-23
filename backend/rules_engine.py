# -*- coding: utf-8 -*-
from __future__ import annotations

"""AI 自然语言自定义规则草稿与白名单校验引擎（v2.1，借鉴 Tick Stock Panel custom_signals_ai.py）。

安全铁律：
  1. 绝不使用 eval() / exec() / compile() 动态执行任何代码！
  2. 只允许白名单字段（close / ma5 / ma20 / ma60 / bias20 / vol_ratio / pct_1d / pct_5d / ret_20d / ret_60d / score / is_etf / is_stale）
     与白名单运算符（> / >= / < / <= / == / != / above_field / below_field）。
  3. 支持 100% 离线确定性中文解析；如用户启用 AI，也必须先过 validate_rule_draft() 白名单校验并由用户确认后再入库。
"""

import json
import math
import re
from typing import Any

ALLOWED_RULE_FIELDS: dict[str, dict[str, Any]] = {
    "close": {"label": "收盘/现价", "min": 0.0, "max": 10000.0, "unit": "元"},
    "ma5": {"label": "5日均线", "min": 0.0, "max": 10000.0, "unit": "元"},
    "ma20": {"label": "20日均线", "min": 0.0, "max": 10000.0, "unit": "元"},
    "ma60": {"label": "60日均线", "min": 0.0, "max": 10000.0, "unit": "元"},
    "bias20": {"label": "20日乖离率", "min": -50.0, "max": 50.0, "unit": "%"},
    "vol_ratio": {"label": "量比", "min": 0.0, "max": 30.0, "unit": "倍"},
    "pct_1d": {"label": "当日涨跌幅", "min": -30.0, "max": 30.0, "unit": "%"},
    "pct_5d": {"label": "5日涨跌幅", "min": -60.0, "max": 100.0, "unit": "%"},
    "ret_20d": {"label": "20日涨幅", "min": -80.0, "max": 200.0, "unit": "%"},
    "ret_60d": {"label": "60日涨幅", "min": -90.0, "max": 300.0, "unit": "%"},
    "score": {"label": "综合得分", "min": 0.0, "max": 100.0, "unit": "分"},
    "is_etf": {"label": "是否ETF", "min": 0.0, "max": 1.0, "unit": ""},
    "is_live": {"label": "实时行情", "min": 0.0, "max": 1.0, "unit": ""},
    "is_stale": {"label": "是否过期", "min": 0.0, "max": 1.0, "unit": ""},
}

ALLOWED_RULE_OPS: dict[str, str] = {
    ">": "大于",
    ">=": "大于等于",
    "<": "小于",
    "<=": "小于等于",
    "==": "等于",
    "!=": "不等于",
    "above_field": "高于字段",
    "below_field": "低于字段",
}

_FORBIDDEN_TOKENS = (
    "__import__",
    "import ",
    "eval(",
    "exec(",
    "compile(",
    "open(",
    "os.",
    "sys.",
    "subprocess",
    "lambda ",
    ";",
)


def _contains_injection(text: str) -> bool:
    low = str(text or "").lower()
    return any(tok in low for tok in _FORBIDDEN_TOKENS)


def validate_rule_draft(draft: dict[str, Any]) -> tuple[bool, dict[str, Any], list[str]]:
    """严格白名单校验自定义规则草稿，返回 (ok, normalized_draft, errors)。"""
    errors: list[str] = []
    if not isinstance(draft, dict):
        return False, {}, ["规则草稿必须为对象"]

    raw_dump = json.dumps(draft, ensure_ascii=False)
    if _contains_injection(raw_dump):
        return False, {}, ["检测到非法代码片段或注入关键字，已拒绝"]

    name = str(draft.get("name") or "").strip()
    if not name:
        name = "自定义规则"
    if len(name) > 80:
        errors.append("规则名称不能超过 80 个字符")

    scope = str(draft.get("scope") or "all").strip().lower()
    if scope not in ("all", "etf", "stock"):
        errors.append(f"不支持的标的适用范围：{scope}（仅允许 all/etf/stock）")
        scope = "all"

    conds = draft.get("conditions")
    if not isinstance(conds, list) or not conds:
        errors.append("至少需要 1 条有效筛选条件")
        return False, {}, errors
    if len(conds) > 10:
        errors.append("单条规则最多支持 10 个条件")
        conds = conds[:10]

    normalized_conds: list[dict[str, Any]] = []
    for idx, c in enumerate(conds, 1):
        if not isinstance(c, dict):
            errors.append(f"第 {idx} 条条件格式错误")
            continue
        field = str(c.get("field") or "").strip().lower()
        op = str(c.get("op") or "").strip().lower()
        if field not in ALLOWED_RULE_FIELDS:
            errors.append(f"第 {idx} 条使用了未授权字段：{field}")
            continue
        if op not in ALLOWED_RULE_OPS:
            errors.append(f"第 {idx} 条使用了未授权运算符：{op}")
            continue

        offset_days = 0
        if "offset_days" in c and c["offset_days"] is not None:
            try:
                offset_days = int(c["offset_days"])
            except Exception:
                errors.append(f"第 {idx} 条时间偏移必须为整数")
                continue
            if offset_days or str(c["offset_days"]) != "0":
                errors.append(f"第 {idx} 条暂不支持历史偏移，不能按当日值代替")
                continue

        f_meta = ALLOWED_RULE_FIELDS[field]
        if op in ("above_field", "below_field"):
            ref_field = str(c.get("ref_field") or "").strip().lower()
            if ref_field not in ALLOWED_RULE_FIELDS:
                errors.append(f"第 {idx} 条对比字段未授权：{ref_field}")
                continue
            if ref_field == field:
                errors.append(f"第 {idx} 条对比字段不能与左值相同")
                continue
            ref_label = ALLOWED_RULE_FIELDS[ref_field]["label"]
            label = str(c.get("label") or f"{f_meta['label']} {ALLOWED_RULE_OPS[op]} {ref_label}")
            normalized_conds.append(
                {
                    "field": field,
                    "op": op,
                    "ref_field": ref_field,
                    "offset_days": offset_days,
                    "label": label[:80],
                }
            )
        else:
            raw_val = c.get("value")
            if isinstance(raw_val, bool):
                val = 1.0 if raw_val else 0.0
            else:
                try:
                    val = float(raw_val)
                except Exception:
                    errors.append(f"第 {idx} 条阈值必须是合法数字：{raw_val}")
                    continue
            if not math.isfinite(val):
                errors.append(f"第 {idx} 条阈值不能为 NaN/Inf")
                continue
            if val < float(f_meta["min"]) or val > float(f_meta["max"]):
                errors.append(
                    f"第 {idx} 条阈值 {val} 超出 {f_meta['label']} 允许范围 [{f_meta['min']}, {f_meta['max']}]"
                )
                continue
            unit = f_meta["unit"]
            val_txt = str(int(val)) if field in ("is_etf", "is_stale") else (f"{val:g}{unit}")
            label = str(c.get("label") or f"{f_meta['label']} {ALLOWED_RULE_OPS[op]} {val_txt}")
            normalized_conds.append(
                {
                    "field": field,
                    "op": op,
                    "value": round(val, 4),
                    "offset_days": offset_days,
                    "label": label[:80],
                }
            )

    if not normalized_conds:
        if not errors:
            errors.append("没有通过校验的有效条件")
        return False, {}, errors

    normalized = {
        "name": name,
        "description": str(draft.get("description") or "；".join(x["label"] for x in normalized_conds))[:240],
        "raw_prompt": str(draft.get("raw_prompt") or "")[:500],
        "scope": scope,
        "conditions": normalized_conds,
        "engine": "deterministic_whitelist_v1",
        "price_basis": "前复权日线（若备源降级将显式标注）",
    }
    return (len(errors) == 0), normalized, errors


def _parse_deterministic_cn(text: str) -> dict[str, Any]:
    """100% 离线确定性中文自然语言 -> 规则草稿解析器。"""
    t = str(text or "").strip()
    conds: list[dict[str, Any]] = []
    scope = "all"

    if any(k in t for k in ("只看ETF", "仅ETF", "场内ETF", "只选ETF")) and "A股" not in t:
        scope = "etf"
        conds.append({"field": "is_etf", "op": "==", "value": 1, "label": "仅限场内 ETF"})
    elif any(k in t for k in ("只看A股", "仅A股", "只选A股")) and "ETF" not in t:
        scope = "stock"
        conds.append({"field": "is_etf", "op": "==", "value": 0, "label": "仅限 A 股"})

    # 均线位置
    if any(k in t for k in ("站上20日", "站上MA20", "高于20日均线", "收盘在20日线上", "20日均线上方")):
        conds.append({"field": "close", "op": "above_field", "ref_field": "ma20", "label": "收盘/现价 高于 20日均线"})
    elif any(k in t for k in ("跌破20日", "低于20日均线")):
        conds.append({"field": "close", "op": "below_field", "ref_field": "ma20", "label": "收盘/现价 低于 20日均线"})
    if any(k in t for k in ("站上60日", "站上MA60", "高于60日均线")):
        conds.append({"field": "close", "op": "above_field", "ref_field": "ma60", "label": "收盘/现价 高于 60日均线"})
    if any(k in t for k in ("站上5日", "站上MA5", "高于5日均线")):
        conds.append({"field": "close", "op": "above_field", "ref_field": "ma5", "label": "收盘/现价 高于 5日均线"})
    if any(k in t for k in ("均线多头", "MA5大于MA20", "5日线高于20日线", "金叉趋势")):
        conds.append({"field": "ma5", "op": "above_field", "ref_field": "ma20", "label": "5日均线 高于 20日均线"})

    if t in ("成交量放大", "放量", "量能放大"):
        conds.append(dict(field="vol_ratio", op=">=", value=1.2, label="量比 ≥ 1.2 倍（默认，可改写为量比大于等于指定值）"))
    elif t in ("缩量", "量能萎缩"):
        conds.append(dict(field="vol_ratio", op="<=", value=0.9, label="量比 ≤ 0.9 倍（默认）"))
    elif t in ("不追高", "避免追高"):
        conds.append(dict(field="bias20", op="<=", value=4, label="20 日乖离率 ≤ 4%（默认）"))

    # 排除过期行情
    if t in ("有效行情", "新鲜行情"):
        conds.append(dict(field="is_live", op="==", value=1, label="仅实时行情"))
    elif any(k in t for k in ("排除过期", "不要过期", "排除行情过期")):
        conds.append({"field": "is_stale", "op": "==", "value": 0, "label": "排除过期/异常行情"})

    short_name = t[:20] + ("…" if len(t) > 20 else "")
    return {
        "name": short_name or "自定义规则",
        "description": "；".join(c["label"] for c in conds) if conds else "",
        "raw_prompt": t,
        "scope": scope,
        "conditions": conds,
    }


def parse_nl_to_rule_draft(text: str, *, name: str = "", raw_draft: dict[str, Any] | None = None) -> dict[str, Any]:
    """解析自然语言或待校验结构化草稿，并强制通过白名单校验。"""
    t = str(text or "").strip()
    if _contains_injection(t):
        return {
            "ok": False,
            "draft": None,
            "errors": ["输入包含非法代码/脚本片段，已拦截（规则引擎仅支持白名单指标比较）"],
            "allowed_fields": list(ALLOWED_RULE_FIELDS.keys()),
        }

    segments = [x.strip() for x in re.split(r"[，,。；;、\n]+", t) if x.strip()]
    unparsed = []
    fields = {"股价": "close", "价格": "close", "现价": "close", "收盘价": "close",
              "得分": "score", "评分": "score", "分数": "score", "量比": "vol_ratio",
              "乖离率": "bias20", "20日乖离率": "bias20", "5日涨幅": "pct_5d",
              "当日涨幅": "pct_1d", "今日涨幅": "pct_1d", "单日涨幅": "pct_1d"}
    ops = {"低于": "<", "小于": "<", "不超过": "<=", "小于等于": "<=", "不高于": "<=",
           "高于": ">", "大于": ">", "超过": ">", "大于等于": ">=", "不低于": ">=", "等于": "=="}
    cand = dict(raw_draft) if isinstance(raw_draft, dict) else dict(name=t[:20], scope="all", conditions=[])
    if raw_draft is None:
        for original in segments:
            part = re.sub(r"\s+", "", original).replace("最近五天", "5日").replace("近5天", "5日")
            number = re.fullmatch(r"(.+?)(小于等于|大于等于|不高于|不低于|不超过|高于|低于|小于|大于|超过|等于|<=|>=|<|>|==)(-?\d+(?:\.\d+)?)(元|%|倍|分)?", part)
            if number and number[1] in fields:
                field = fields[number[1]]
                if number[4] and number[4] != ALLOWED_RULE_FIELDS[field]["unit"]:
                    unparsed.append(original)
                    continue
                cand["conditions"].append(dict(field=field, op=ops.get(number[2], number[2]), value=float(number[3])))
                continue
            if not re.fullmatch(r"(?:只看|只选|仅|场内)(?:ETF|A股)|(?:股价|现价|收盘价?)?(?:在|站上|高于|低于|跌破)(?:MA|)(?:5|20|60)(?:日)?(?:均线|线)?(?:上方|上)?|均线多头|MA5大于MA20|5日线高于20日线|成交量放大|放量|量能放大|缩量|量能萎缩|不追高|避免追高|排除(?:行情)?过期(?:标的)?|不要过期|有效行情|新鲜行情", part):
                unparsed.append(original)
                continue
            parsed = _parse_deterministic_cn(part)
            if not parsed["conditions"] or parsed["scope"] not in ("all", cand["scope"]) and cand["scope"] != "all":
                unparsed.append(original)
                continue
            if parsed["scope"] != "all":
                cand["scope"] = parsed["scope"]
            cand["conditions"].extend(parsed["conditions"])
    if name.strip():
        cand["name"] = name.strip()
    cand["raw_prompt"] = t or str(cand.get("raw_prompt") or "")

    ok, norm, errors = validate_rule_draft(cand)
    if not ok:
        return {
            "ok": False,
            "draft": None,
            "errors": errors or ["未能识别出有效的筛选条件，可尝试：收盘站上20日均线，成交量放大，排除行情过期标的"],
            "allowed_fields": list(ALLOWED_RULE_FIELDS.keys()),
            "allowed_ops": list(ALLOWED_RULE_OPS.keys()),
        }
    return {
        "ok": not unparsed,
        "draft": norm,
        "unparsed": unparsed, "segments": segments,
        "required_fields": sorted({c[k] for c in norm["conditions"] for k in ("field", "ref_field") if k in c}),
        "errors": ["未支持，需修改后重新预览：" + part for part in unparsed],
        "allowed_fields": list(ALLOWED_RULE_FIELDS.keys()),
        "allowed_ops": list(ALLOWED_RULE_OPS.keys()),
        "preview_summary": f"适用范围：{'全部' if norm['scope']=='all' else ('仅ETF' if norm['scope']=='etf' else '仅A股')} ｜ 共 {len(norm['conditions'])} 条条件 ｜ {norm['price_basis']}",
    }


def _extract_field_value(item: dict[str, Any], field: str) -> float | None:
    ind = item.get("indicators") if isinstance(item.get("indicators"), dict) else {}
    if field == "close":
        val = item.get("last_price", item.get("close"))
    elif field == "pct_1d":
        val = item.get("last_pct", item.get("pct_1d"))
    elif field == "is_etf":
        return 1.0 if bool(item.get("is_etf")) else 0.0
    elif field == "is_live":
        from .market import evaluate_quote_freshness
        return float(evaluate_quote_freshness(item)["state"] == "live")
    elif field == "is_stale":
        qf = item.get("quote_freshness") if isinstance(item.get("quote_freshness"), dict) else {}
        stale = bool(item.get("is_stale")) or (qf.get("state") in ("stale", "missing"))
        return 1.0 if stale else 0.0
    elif field in ("ma5", "ma20", "ma60", "bias20", "vol_ratio", "pct_5d", "ret_20d", "ret_60d"):
        val = item.get(field)
        if val is None:
            val = ind.get(field)
    else:
        val = item.get(field)

    if val is None or val == "":
        return None
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else None
    except Exception:
        return None


def evaluate_custom_rule(rule: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """无 eval 安全求值单条已校验自定义规则。"""
    scope = str(rule.get("scope") or "all").lower()
    is_etf = bool(item.get("is_etf"))
    rname = str(rule.get("name") or "自定义规则")
    rid = rule.get("id")

    if scope == "etf" and not is_etf:
        return {"rule_id": rid, "rule_name": rname, "matched": False, "passed_conditions": [], "failed_conditions": ["仅限 ETF 标的"]}
    if scope == "stock" and is_etf:
        return {"rule_id": rid, "rule_name": rname, "matched": False, "passed_conditions": [], "failed_conditions": ["仅限 A 股标的"]}

    conds = rule.get("conditions") or []
    passed: list[str] = []
    failed: list[str] = []

    for c in conds:
        field = str(c.get("field") or "")
        op = str(c.get("op") or "")
        label = str(c.get("label") or f"{field} {op}")
        if c.get("offset_days"):
            failed.append(f"{label}（不支持历史偏移）")
            continue
        lhs = _extract_field_value(item, field)
        if lhs is None:
            failed.append(f"{label}（缺少数据）")
            continue
        if op in ("above_field", "below_field"):
            rhs = _extract_field_value(item, str(c.get("ref_field") or ""))
            if rhs is None:
                failed.append(f"{label}（缺少对比值）")
                continue
            ok = (lhs > rhs) if op == "above_field" else (lhs < rhs)
        else:
            try:
                rhs = float(c.get("value"))
            except Exception:
                failed.append(f"{label}（阈值无效）")
                continue
            if op == ">":
                ok = lhs > rhs
            elif op == ">=":
                ok = lhs >= rhs
            elif op == "<":
                ok = lhs < rhs
            elif op == "<=":
                ok = lhs <= rhs
            elif op == "==":
                ok = abs(lhs - rhs) < 1e-6
            elif op == "!=":
                ok = abs(lhs - rhs) >= 1e-6
            else:
                ok = False
        if ok:
            passed.append(label)
        else:
            failed.append(label)

    return {
        "rule_id": rid,
        "rule_name": rname,
        "matched": bool(conds) and len(failed) == 0,
        "passed_conditions": passed,
        "failed_conditions": failed,
    }
