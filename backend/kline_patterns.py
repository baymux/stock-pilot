# -*- coding: utf-8 -*-
from __future__ import annotations

"""K 线逐根大白话解剖与 10 种经典 K 线形态自动识别。

目标：帮小白一边看图、一边悬停或点击就能看懂「这根 K 线长什么样、说明了什么、能不能买」。
"""

from typing import Any


def _bar_metrics(bar: dict[str, Any]) -> dict[str, float]:
    o = float(bar["open"])
    c = float(bar["close"])
    h = float(bar["high"])
    l = float(bar["low"])
    body = abs(c - o)
    upper = max(0.0, h - max(o, c))
    lower = max(0.0, min(o, c) - l)
    rng = max(h - l, 1e-9)
    body_pct = (c - o) / o * 100.0 if o > 0 else 0.0
    amp_pct = (h - l) / o * 100.0 if o > 0 else 0.0
    return {
        "open": o,
        "close": c,
        "high": h,
        "low": l,
        "body": body,
        "upper": upper,
        "lower": lower,
        "rng": rng,
        "body_ratio": body / rng,
        "upper_ratio": upper / rng,
        "lower_ratio": lower / rng,
        "body_pct": body_pct,
        "amp_pct": amp_pct,
        "is_bull": 1.0 if c > o else 0.0,
        "is_bear": 1.0 if c < o else 0.0,
    }


def explain_single_bar(
    bar: dict[str, Any],
    prev_bar: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> dict[str, Any]:
    """用大白话拆解单根 K 线：红绿力度、上影抛压、下影承接。"""
    m = _bar_metrics(bar)
    o, c, h, l = m["open"], m["close"], m["high"], m["low"]
    pct = float(bar.get("pct") or 0.0)
    if pct == 0.0 and prev_bar and float(prev_bar["close"]) > 0:
        pct = (c - float(prev_bar["close"])) / float(prev_bar["close"]) * 100.0

    big_th = 2.0 if is_etf else 3.2
    mid_th = 0.8 if is_etf else 1.2
    bp = abs(m["body_pct"])

    if c > o:
        if bp >= big_th:
            kind = "大阳线"
            tone = "买方非常强势，几乎一路推着往上走"
        elif bp >= mid_th:
            kind = "中阳线"
            tone = "买方明显占优，情绪偏暖"
        else:
            kind = "小阳线"
            tone = "买方略占上风，走势温和"
    elif c < o:
        if bp >= big_th:
            kind = "大阴线"
            tone = "卖方砸盘很猛，短线先别急着接"
        elif bp >= mid_th:
            kind = "中阴线"
            tone = "卖方占优，抛压偏重"
        else:
            kind = "小阴线"
            tone = "小幅回落，多空拉锯不算激烈"
    else:
        kind = "平盘/十字"
        tone = "开盘和收盘几乎一样，多空打成平手"

    if m["upper_ratio"] >= 0.35:
        upper_txt = f"上影线较长（占振幅 {m['upper_ratio']*100:.0f}%），冲高时遇到明显卖压"
    elif m["upper_ratio"] <= 0.12:
        upper_txt = "上影线很短，上方抛压较轻"
    else:
        upper_txt = "上影线适中，冲高有正常换手"

    if m["lower_ratio"] >= 0.35:
        lower_txt = f"下影线较长（占振幅 {m['lower_ratio']*100:.0f}%），跌下去有资金接盘托住"
    elif m["lower_ratio"] <= 0.12:
        lower_txt = "下影线很短，盘中没怎么试探下方承接"
    else:
        lower_txt = "下影线适中，下方有一定缓冲"

    sentence = f"这根是{kind}（涨跌 {pct:+.2f}%），{tone}；{upper_txt}，{lower_txt}。"
    return {
        "time": str(bar["time"]),
        "kind": kind,
        "pct": round(pct, 2),
        "open": o,
        "close": c,
        "high": h,
        "low": l,
        "body_ratio": round(m["body_ratio"], 2),
        "upper_ratio": round(m["upper_ratio"], 2),
        "lower_ratio": round(m["lower_ratio"], 2),
        "upper_note": upper_txt,
        "lower_note": lower_txt,
        "plain_sentence": sentence,
    }


def _make_pattern(
    bar_idx: int,
    bar: dict[str, Any],
    *,
    code: str,
    name: str,
    short_label: str,
    bias: str,
    what: str,
    meaning: str,
    action_tip: str,
    show_on_chart: bool = True,
) -> dict[str, Any]:
    price = float(bar["low"] if bias == "bull" else bar["high"])
    return {
        "bar_idx": bar_idx,
        "time": str(bar["time"]),
        "price": round(price, 4),
        "code": code,
        "name": name,
        "short_label": short_label,
        "chart_label": short_label,
        "show_on_chart": show_on_chart,
        "bias": bias,  # bull / bear / neutral
        "what": what,
        "meaning": meaning,
        "action_tip": action_tip,
    }


def detect_kline_patterns(
    bars: list[dict[str, Any]],
    ind: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> dict[str, Any]:
    """扫描最近 160 根 K 线，识别 10 种经典 K 线形态并返回逐根解读。"""
    n = len(bars)
    if n == 0:
        return {"patterns": [], "recent_patterns": [], "latest_explain": None}

    bias_arr = (ind or {}).get("bias20") or [None] * n
    start = max(0, n - 160)
    patterns: list[dict[str, Any]] = []

    big_th = 2.0 if is_etf else 3.2
    mid_th = 1.0 if is_etf else 1.5
    doji_amp_th = 0.8 if is_etf else 1.2

    for i in range(start, n):
        b = bars[i]
        m = _bar_metrics(b)
        b20 = bias_arr[i] if i < len(bias_arr) else None
        pct_5d_i = 0.0
        if i >= 5 and float(bars[i - 5]["close"]) > 0:
            pct_5d_i = (m["close"] - float(bars[i - 5]["close"])) / float(bars[i - 5]["close"]) * 100.0

        found: dict[str, Any] | None = None

        # 1. 三根组合：早晨之星 / 黄昏之星（优先级最高）
        if i >= 2:
            b1 = bars[i - 1]
            b2 = bars[i - 2]
            m1 = _bar_metrics(b1)
            m2 = _bar_metrics(b2)
            mid2 = (m2["open"] + m2["close"]) / 2.0
            star_pct_th = 1.0 if is_etf else 1.5

            # 用前一根星线（或大阴/大阳确认前）的位置来判断是否处于高位/低位，避免第三根砸完才算
            prev_pct_5d = 0.0
            if i >= 6 and float(bars[i - 6]["close"]) > 0:
                prev_pct_5d = (m1["close"] - float(bars[i - 6]["close"])) / float(bars[i - 6]["close"]) * 100.0
            prev_b20 = bias_arr[i - 1] if (i >= 1 and i - 1 < len(bias_arr)) else b20

            is_low_zone = (prev_b20 is not None and prev_b20 <= 1.0) or prev_pct_5d <= -0.5 or pct_5d_i <= -0.5
            is_high_zone = (prev_b20 is not None and prev_b20 >= 1.5) or prev_pct_5d >= 2.0 or pct_5d_i >= 2.0

            if (
                m2["close"] < m2["open"]
                and abs(m2["body_pct"]) >= star_pct_th
                and m2["body_ratio"] >= 0.45
                and m1["body_ratio"] <= 0.30
                and m["close"] > m["open"]
                and m["close"] > mid2
                and is_low_zone
            ):
                found = _make_pattern(
                    i, b,
                    code="morning_star",
                    name="早晨之星（三根组合）",
                    short_label="止跌反攻",
                    bias="bull",
                    what="一根大阴线下跌后，中间停顿出小实体/十字星，第三根阳线拉回第一根阴线一半以上。",
                    meaning="空头砸完有点没劲了，第三天买盘强势反攻，是经典的低位企稳组合。",
                    action_tip="别盲目抄底，先看它有没有过「3 关安检」；如果已站稳 20 日线附近再轻仓试探。",
                )
            elif (
                m2["close"] > m2["open"]
                and abs(m2["body_pct"]) >= star_pct_th
                and m2["body_ratio"] >= 0.45
                and m1["body_ratio"] <= 0.30
                and m["close"] < m["open"]
                and m["close"] < mid2
                and is_high_zone
            ):
                found = _make_pattern(
                    i, b,
                    code="evening_star",
                    name="黄昏之星（三根组合）",
                    short_label="见顶警惕",
                    bias="bear",
                    what="一根大阳线上涨后，中间犹犹豫豫收小实体/十字星，第三根阴线砸穿第一根阳线一半以下。",
                    meaning="高位买盘接力失败、卖盘开始反扑，是典型的见顶预警信号。",
                    action_tip="有持仓且盈利的话建议果断落袋为安；空仓绝对别追高。",
                )

        # 2. 双根组合：阳包阴 / 阴包阳
        if found is None and i >= 1:
            bp = bars[i - 1]
            mp = _bar_metrics(bp)
            engulf_th = 0.4 if is_etf else 0.6
            if (
                mp["close"] < mp["open"]
                and abs(mp["body_pct"]) >= engulf_th
                and m["close"] > m["open"]
                and m["open"] <= mp["close"] * 1.002
                and m["close"] >= mp["open"]
                and m["body"] > mp["body"]
            ):
                found = _make_pattern(
                    i, b,
                    code="bull_engulf",
                    name="阳包阴（看涨吞没）",
                    short_label="反攻企稳",
                    bias="bull",
                    what="今天的红色阳线实体把昨天整根绿色阴线实体都「包」在了里面。",
                    meaning="昨天刚卖下去，今天就全部买回来还涨更多，说明短期买方反攻意愿很强。",
                    action_tip="如果在上升回踩位置出现最靠谱；如果在下跌半山腰出现，仍要先防诱多不抄底。",
                )
            elif (
                mp["close"] > mp["open"]
                and abs(mp["body_pct"]) >= engulf_th
                and m["close"] < m["open"]
                and m["open"] >= mp["close"] * 0.998
                and m["close"] <= mp["open"]
                and m["body"] > mp["body"]
            ):
                found = _make_pattern(
                    i, b,
                    code="bear_engulf",
                    name="阴包阳（看跌吞没）",
                    short_label="转弱快撤",
                    bias="bear",
                    what="今天的绿色阴线实体把昨天整根红色阳线实体完全「吞」了下去。",
                    meaning="昨天的涨幅一天被全砸光，短线抛压突然加重。",
                    action_tip="手里有盈利的仓位优先考虑见好就收；空仓先管住手观望。",
                )

        # 3. 单根强形态：金针探底 / 避雷针
        if found is None and m["amp_pct"] >= 1.2:
            is_not_high = b20 is None or b20 <= 2.5
            is_not_low = (b20 is not None and b20 >= 0.5) or pct_5d_i > 0
            if (
                m["lower"] >= max(m["body"] * 2.0, m["rng"] * 0.45)
                and m["upper_ratio"] <= 0.22
                and is_not_high
            ):
                found = _make_pattern(
                    i, b,
                    code="hammer",
                    name="金针探底（锤子线）",
                    short_label="下方托底",
                    bias="bull",
                    what="实体很小，下面拖着一根很长的下影线，像一把锤子或一根探底的针。",
                    meaning="盘中一度大跌，但很快被低位买盘拉起来了，说明下方有人愿意托底。",
                    action_tip="单根探底不能立刻重仓抄底，最好等第二天收阳确认不破这根针的低点再考虑。",
                )
            elif (
                m["upper"] >= max(m["body"] * 2.0, m["rng"] * 0.45)
                and m["lower_ratio"] <= 0.22
                and is_not_low
            ):
                found = _make_pattern(
                    i, b,
                    code="shooting_star",
                    name="长上影（避雷针）",
                    short_label="冲高回落",
                    bias="bear",
                    what="实体很小，上面竖着一根很长的上影线，像一根避雷针。",
                    meaning="盘中冲得很高但尾盘被打下来了，说明高处套牢盘重、有人趁拉高悄悄卖出。",
                    action_tip="典型的「别追高」信号！已有盈利可分批落袋，千万别盯着盘中冲高去接盘。",
                )

        # 4. 大阳线 / 大阴线
        if found is None:
            if m["close"] > m["open"] and m["body_pct"] >= big_th and m["body_ratio"] >= 0.60:
                found = _make_pattern(
                    i, b,
                    code="big_bull",
                    name="大阳线",
                    short_label="大涨别追",
                    bias="bull",
                    what=f"实体涨幅达 {m['body_pct']:.2f}%，且几乎没怎么留长影线，非常饱满。",
                    meaning="当天资金做多态度非常坚决，强力拉升。",
                    action_tip="大阳线当天往往已经涨太急，按「不追高」纪律别硬追，等后续缩量回踩再找机会。",
                )
            elif m["close"] < m["open"] and abs(m["body_pct"]) >= big_th and m["body_ratio"] >= 0.60:
                found = _make_pattern(
                    i, b,
                    code="big_bear",
                    name="大阴线",
                    short_label="大跌避开",
                    bias="bear",
                    what=f"实体跌幅达 {abs(m['body_pct']):.2f}%，从头跌到尾没怎么反弹。",
                    meaning="当天卖盘非常凶猛，短期情绪骤冷。",
                    action_tip="严禁伸手接飞刀抄底！持仓如果跌破止损线，必须按纪律先离场避险。",
                )

        # 5. 十字星
        if found is None:
            if (
                m["body_ratio"] <= 0.14
                and m["amp_pct"] >= doji_amp_th
                and m["upper_ratio"] >= 0.20
                and m["lower_ratio"] >= 0.20
            ):
                found = _make_pattern(
                    i, b,
                    code="doji",
                    name="十字星（变盘犹豫）",
                    short_label="多空犹豫",
                    show_on_chart=False,
                    bias="neutral",
                    what="开盘价和收盘价几乎重叠，上下都有影线，长得很像一个「十」字。",
                    meaning="多空双方激烈打了一架最后打成平手，说明原本的上涨或下跌可能要犹豫变盘了。",
                    action_tip="高位出十字星要小心落袋；低位出十字星先放自选观察，等第二天选出方向再说。",
                )

        # 6. 光头光脚中阳 / 中阴
        if found is None:
            if m["upper_ratio"] <= 0.10 and m["lower_ratio"] <= 0.10 and mid_th <= abs(m["body_pct"]) < big_th:
                if m["close"] > m["open"]:
                    found = _make_pattern(
                        i, b,
                        code="marubozu_bull",
                        name="光头光脚中阳",
                        short_label="单边拉升",
                        show_on_chart=False,
                        bias="bull",
                        what="上下几乎没有影线，以最低价附近开盘、最高价附近收盘。",
                        meaning="买方稳稳控盘一整天，节奏干脆。",
                        action_tip="如果位置不贵（刚回踩 20 日线附近），说明企稳力度不错。",
                    )
                else:
                    found = _make_pattern(
                        i, b,
                        code="marubozu_bear",
                        name="光头光脚中阴",
                        short_label="单边下跌",
                        show_on_chart=False,
                        bias="bear",
                        what="上下几乎没有影线，从开盘价一路震荡收在最低价附近。",
                        meaning="卖方稳稳控盘，盘中基本没有像样的抵抗。",
                        action_tip="还没止跌前不要急着抄底，守好持仓的止损底线。",
                    )

        if found is not None:
            patterns.append(found)

    latest_explain = explain_single_bar(bars[-1], bars[-2] if n >= 2 else None, is_etf=is_etf)
    latest_pat = next((p for p in reversed(patterns) if p["bar_idx"] == n - 1), None)
    if latest_pat:
        latest_explain["pattern"] = latest_pat
    else:
        latest_explain["pattern"] = None

    return {
        "patterns": patterns[-40:],
        "recent_patterns": list(reversed(patterns[-8:])),
        "latest_explain": latest_explain,
    }
