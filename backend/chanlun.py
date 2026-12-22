# -*- coding: utf-8 -*-
from __future__ import annotations

"""《教你炒股票》（缠论）简化但严谨的结构识别引擎。

包含链条：
  1. 第 65 课：K 线包含处理（仅用 high/low，按标准化最后两根决定方向）
  2. 顶底分型识别
  3. 第 77 课：老笔构建（顶底严格交替、std_idx 间隔 >= 4、端点极值修正）
  4. 第 17/20/38 课：中枢箱体 [ZD, ZG] 与三买/三卖终结
  5. 白话买卖观察信号：
     - 一买（底背驰）：仅标记 OBSERVE（禁止直接抄底）
     - 二买（回踩不破前低）：右侧 BUY
     - 三买（突破箱体后回踩不回箱体）：右侧 BUY
     - 背驰卖点 / 顶分型跌破：SELL
     - 三卖（跌破箱体反弹不过 ZD）：SELL
"""

from typing import Any


def standardize_klines(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """K 线包含处理（第 65 课）。

    每根标准 K 线记录:
      std_idx, high, low, high_raw_idx, low_raw_idx, high_time, low_time, start_raw_idx, end_raw_idx
    """
    std: list[dict[str, Any]] = []
    for raw_idx, b in enumerate(bars):
        h = float(b["high"])
        l = float(b["low"])
        t = str(b["time"])

        if not std:
            std.append(
                {
                    "std_idx": 0,
                    "high": h,
                    "low": l,
                    "high_raw_idx": raw_idx,
                    "low_raw_idx": raw_idx,
                    "high_time": t,
                    "low_time": t,
                    "start_raw_idx": raw_idx,
                    "end_raw_idx": raw_idx,
                }
            )
            continue

        prev = std[-1]
        # 判定是否存在包含关系
        prev_contains_cur = prev["high"] >= h and prev["low"] <= l
        cur_contains_prev = h >= prev["high"] and l <= prev["low"]
        if not (prev_contains_cur or cur_contains_prev):
            std.append(
                {
                    "std_idx": len(std),
                    "high": h,
                    "low": l,
                    "high_raw_idx": raw_idx,
                    "low_raw_idx": raw_idx,
                    "high_time": t,
                    "low_time": t,
                    "start_raw_idx": raw_idx,
                    "end_raw_idx": raw_idx,
                }
            )
            continue

        # 方向由标准化序列的最后两根决定（默认向上）
        if len(std) >= 2:
            direction_up = prev["high"] >= std[-2]["high"]
        else:
            direction_up = h >= prev["high"]

        if direction_up:
            # 向上处理：高高（取两者最高高点与最高低点）
            if h >= prev["high"]:
                prev["high"] = h
                prev["high_raw_idx"] = raw_idx
                prev["high_time"] = t
            if l > prev["low"]:
                prev["low"] = l
                prev["low_raw_idx"] = raw_idx
                prev["low_time"] = t
        else:
            # 向下处理：高低（取两者最低高点与最低低点）
            if h < prev["high"]:
                prev["high"] = h
                prev["high_raw_idx"] = raw_idx
                prev["high_time"] = t
            if l <= prev["low"]:
                prev["low"] = l
                prev["low_raw_idx"] = raw_idx
                prev["low_time"] = t
        prev["end_raw_idx"] = raw_idx

    return std


def find_fractals(std: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """在标准化序列上识别顶分型与底分型（并确保相邻同类型时只保留更极端的一个，类型严格交替）。"""
    raw_fx: list[dict[str, Any]] = []
    for i in range(1, len(std) - 1):
        a, b, c = std[i - 1], std[i], std[i + 1]
        if b["high"] > a["high"] and b["high"] > c["high"] and b["low"] > a["low"] and b["low"] > c["low"]:
            raw_fx.append(
                {
                    "type": "top",
                    "std_idx": b["std_idx"],
                    "raw_idx": b["high_raw_idx"],
                    "time": b["high_time"],
                    "price": b["high"],
                }
            )
        elif b["low"] < a["low"] and b["low"] < c["low"] and b["high"] < a["high"] and b["high"] < c["high"]:
            raw_fx.append(
                {
                    "type": "bot",
                    "std_idx": b["std_idx"],
                    "raw_idx": b["low_raw_idx"],
                    "time": b["low_time"],
                    "price": b["low"],
                }
            )

    # 保证严格交替（同类取更极值，若相等保留最先一个）
    merged: list[dict[str, Any]] = []
    for fx in raw_fx:
        if not merged:
            merged.append(fx)
            continue
        last = merged[-1]
        if last["type"] == fx["type"]:
            if fx["type"] == "top" and fx["price"] > last["price"]:
                merged[-1] = fx
            elif fx["type"] == "bot" and fx["price"] < last["price"]:
                merged[-1] = fx
        else:
            merged.append(fx)
    return merged


def _macd_area(macd_hist: list[float], start_idx: int, end_idx: int, direction: str) -> float:
    if not macd_hist or end_idx < start_idx:
        return 0.0
    s = max(0, start_idx)
    e = min(len(macd_hist) - 1, end_idx)
    total = 0.0
    for i in range(s, e + 1):
        val = macd_hist[i]
        if direction == "up" and val > 0:
            total += val
        elif direction == "down" and val < 0:
            total += abs(val)
    return round(total, 4)


def _pen_extreme_between(bars: list[dict[str, Any]], start_idx: int, end_idx: int, mode: str) -> tuple[int, float]:
    s = max(0, start_idx)
    e = min(len(bars) - 1, end_idx)
    best_i = s
    best_v = float(bars[s]["high"] if mode == "high" else bars[s]["low"])
    for i in range(s, e + 1):
        v = float(bars[i]["high"] if mode == "high" else bars[i]["low"])
        if mode == "high" and v >= best_v:
            best_v = v
            best_i = i
        elif mode == "low" and v <= best_v:
            best_v = v
            best_i = i
    return best_i, best_v


def build_pens(
    std: list[dict[str, Any]],
    fractals: list[dict[str, Any]],
    bars: list[dict[str, Any]] | None = None,
    macd_hist: list[float] | None = None,
    min_gap: int = 4,
) -> list[dict[str, Any]]:
    """构建老笔（顶底严格交替，std_idx 间隔 >= min_gap，顶价高于底价，带端点修正）。"""
    if len(std) < 5 or len(fractals) < 2:
        return []

    hist = macd_hist or []
    # 从原始相邻顶底（不预先丢弃弱分型）重新筛选有效端点会更准确，这里从 std 重新扫一遍候选分型
    candidates: list[dict[str, Any]] = []
    for i in range(1, len(std) - 1):
        a, b, c = std[i - 1], std[i], std[i + 1]
        if b["high"] > a["high"] and b["high"] > c["high"] and b["low"] > a["low"] and b["low"] > c["low"]:
            candidates.append(
                {
                    "type": "top",
                    "std_idx": b["std_idx"],
                    "raw_idx": b["high_raw_idx"],
                    "time": b["high_time"],
                    "price": b["high"],
                }
            )
        elif b["low"] < a["low"] and b["low"] < c["low"] and b["high"] < a["high"] and b["high"] < c["high"]:
            candidates.append(
                {
                    "type": "bot",
                    "std_idx": b["std_idx"],
                    "raw_idx": b["low_raw_idx"],
                    "time": b["low_time"],
                    "price": b["low"],
                }
            )

    if not candidates:
        candidates = list(fractals)

    pivots: list[dict[str, Any]] = [candidates[0]]
    for fx in candidates[1:]:
        last = pivots[-1]
        if fx["type"] == last["type"]:
            # 同类型分型：若更极端，更新最后一个端点（端点修正）
            if fx["type"] == "top" and fx["price"] > last["price"]:
                pivots[-1] = fx
            elif fx["type"] == "bot" and fx["price"] < last["price"]:
                pivots[-1] = fx
            continue

        # 异类型分型：校验是否满足老笔最小间隔与高低关系
        gap = fx["std_idx"] - last["std_idx"]
        valid_dir = (
            (last["type"] == "bot" and fx["type"] == "top" and fx["price"] > last["price"])
            or (last["type"] == "top" and fx["type"] == "bot" and fx["price"] < last["price"])
        )
        if gap >= min_gap and valid_dir:
            # 确认前一笔端点是区间内极值（若 bars 可用）
            if len(pivots) >= 2 and bars:
                prev_start = pivots[-2]["raw_idx"]
                prev_end = fx["raw_idx"]
                if last["type"] == "top":
                    ex_i, ex_v = _pen_extreme_between(bars, prev_start, last["raw_idx"], "high")
                    if ex_v > last["price"]:
                        pivots[-1] = {
                            **last,
                            "raw_idx": ex_i,
                            "time": str(bars[ex_i]["time"]),
                            "price": ex_v,
                        }
                else:
                    ex_i, ex_v = _pen_extreme_between(bars, prev_start, last["raw_idx"], "low")
                    if ex_v < last["price"]:
                        pivots[-1] = {
                            **last,
                            "raw_idx": ex_i,
                            "time": str(bars[ex_i]["time"]),
                            "price": ex_v,
                        }
                _ = prev_end
            pivots.append(fx)
        else:
            # 不够间隔但刷新了前前同向极值时回退修正
            if len(pivots) >= 2:
                prev2 = pivots[-2]
                if fx["type"] == prev2["type"]:
                    is_more_extreme = (
                        (fx["type"] == "top" and fx["price"] > prev2["price"])
                        or (fx["type"] == "bot" and fx["price"] < prev2["price"])
                    )
                    if is_more_extreme:
                        pivots.pop()
                        pivots[-1] = fx

    pens: list[dict[str, Any]] = []
    for i in range(len(pivots) - 1):
        p0, p1 = pivots[i], pivots[i + 1]
        direction = "up" if p1["price"] > p0["price"] else "down"
        pens.append(
            {
                "idx": i,
                "dir": direction,
                "start_idx": int(p0["raw_idx"]),
                "end_idx": int(p1["raw_idx"]),
                "start_time": str(p0["time"]),
                "end_time": str(p1["time"]),
                "start_price": round(float(p0["price"]), 4),
                "end_price": round(float(p1["price"]), 4),
                "high": round(max(float(p0["price"]), float(p1["price"])), 4),
                "low": round(min(float(p0["price"]), float(p1["price"])), 4),
                "macd_area": _macd_area(hist, int(p0["raw_idx"]), int(p1["raw_idx"]), direction),
                "live": False,
            }
        )

    # 末尾未完成笔（延伸到最后一根 K 线的极值）
    if pivots and bars:
        last_p = pivots[-1]
        last_raw = int(last_p["raw_idx"])
        end_raw = len(bars) - 1
        if end_raw > last_raw:
            live_dir = "down" if last_p["type"] == "top" else "up"
            mode = "low" if live_dir == "down" else "high"
            ex_i, ex_v = _pen_extreme_between(bars, last_raw, end_raw, mode)
            if ex_i > last_raw and (
                (live_dir == "down" and ex_v < last_p["price"])
                or (live_dir == "up" and ex_v > last_p["price"])
            ):
                pens.append(
                    {
                        "idx": len(pens),
                        "dir": live_dir,
                        "start_idx": last_raw,
                        "end_idx": ex_i,
                        "start_time": str(last_p["time"]),
                        "end_time": str(bars[ex_i]["time"]),
                        "start_price": round(float(last_p["price"]), 4),
                        "end_price": round(float(ex_v), 4),
                        "high": round(max(float(last_p["price"]), float(ex_v)), 4),
                        "low": round(min(float(last_p["price"]), float(ex_v)), 4),
                        "macd_area": _macd_area(hist, last_raw, ex_i, live_dir),
                        "live": True,
                    }
                )

    return pens


def find_centers(pens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从已完成笔构建中枢箱体 [ZD, ZG]（三笔重叠成中枢，三买/三卖或完全离开终结）。"""
    closed = [p for p in pens if not p.get("live")]
    centers: list[dict[str, Any]] = []
    i = 0
    n = len(closed)

    while i + 2 < n:
        p1, p2, p3 = closed[i], closed[i + 1], closed[i + 2]
        zd = max(p1["low"], p2["low"], p3["low"])
        zg = min(p1["high"], p2["high"], p3["high"])
        if zg < zd:
            i += 1
            continue

        start_pen = i
        end_pen = i + 2
        gg = max(p1["high"], p2["high"], p3["high"])
        dd = min(p1["low"], p2["low"], p3["low"])
        ended_by = "live"
        j = i + 3
        next_i = n

        while j < n:
            pj = closed[j]
            # 离开段是否从区间内部出发，且下一段回试不回到区间（三买/三卖）
            starts_inside = zd <= pj["start_price"] <= zg
            if starts_inside and j + 1 < n:
                p_next = closed[j + 1]
                # 三买：向上离开且下一笔回踩最低点仍 > ZG
                if pj["high"] > zg and p_next["low"] > zg:
                    ended_by = "3b"
                    next_i = j + 1
                    break
                # 三卖：向下离开且下一笔反弹最高点仍 < ZD
                if pj["low"] < zd and p_next["high"] < zd:
                    ended_by = "3s"
                    next_i = j + 1
                    break

            # 完全脱离区间（中心定理一兜底）
            if pj["low"] > zg or pj["high"] < zd:
                ended_by = "leave"
                next_i = j
                break

            # 仍与 [ZD, ZG] 有重叠，继续延续中枢
            end_pen = j
            gg = max(gg, pj["high"])
            dd = min(dd, pj["low"])
            j += 1

        centers.append(
            {
                "id": len(centers) + 1,
                "start_pen": start_pen,
                "end_pen": end_pen,
                "start_idx": closed[start_pen]["start_idx"],
                "end_idx": closed[end_pen]["end_idx"],
                "start_time": closed[start_pen]["start_time"],
                "end_time": closed[end_pen]["end_time"],
                "zd": round(float(zd), 4),
                "zg": round(float(zg), 4),
                "gg": round(float(gg), 4),
                "dd": round(float(dd), 4),
                "pen_count": end_pen - start_pen + 1,
                "ended_by": ended_by,
                "live": ended_by == "live",
            }
        )
        i = next_i

    return centers


def detect_chanlun_signals(
    bars: list[dict[str, Any]],
    std: list[dict[str, Any]],
    fractals: list[dict[str, Any]],
    pens: list[dict[str, Any]],
    centers: list[dict[str, Any]],
    ind: dict[str, Any],
) -> list[dict[str, Any]]:
    """基于笔、中枢和 MACD 柱面积检测缠论白话信号。

    注意：一买（chan_1b）严格标记为 action='OBSERVE'，绝不直接作为 BUY 信号。
    """
    _ = std, fractals, ind
    signals: list[dict[str, Any]] = []
    closed = [p for p in pens if not p.get("live")]
    if len(closed) < 3:
        return signals

    # 1. 一买（底背驰观察，禁抄底） / 二买（回踩不破前低） / 背驰卖点
    last_1b_low: float | None = None
    last_1b_idx: int = -999

    for k in range(2, len(closed)):
        cur = closed[k]
        prev2 = closed[k - 2]

        # 下跌笔对比前一下跌笔：创新低 + 绿柱面积明显萎缩 -> 一买（仅观察，禁止抄底）
        if cur["dir"] == "down" and prev2["dir"] == "down":
            if cur["end_price"] < prev2["end_price"]:
                if prev2["macd_area"] > 0 and cur["macd_area"] < prev2["macd_area"] * 0.85:
                    signals.append(
                        {
                            "bar_idx": cur["end_idx"],
                            "time": cur["end_time"],
                            "price": cur["end_price"],
                            "kind": "chan_1b",
                            "action": "OBSERVE",
                            "label": "观·疑似底",
                            "plain_title": "疑似见底（缠论一买·禁止抄底）",
                            "plain_reason": (
                                f"创了新低（¥{cur['end_price']:.3f}），但下跌绿柱力道比上波缩小了，"
                                "说明空头有点没力气了。但属于左侧猜底，系统禁止直接买，等下一波回踩不破前低再说。"
                            ),
                        }
                    )
                    last_1b_low = cur["end_price"]
                    last_1b_idx = k

            # 二买：在前一底（尤其是一买或显著低点）反弹一笔后，回调笔不创新低
            if cur["end_price"] > prev2["end_price"]:
                # 优先要求前面出现过底背驰或明显下跌回调结构
                is_after_1b = (k - last_1b_idx) == 2 and last_1b_low is not None and cur["end_price"] > last_1b_low
                is_higher_low_after_drop = (
                    k >= 4
                    and prev2["end_price"] < closed[k - 4]["end_price"]
                    and cur["end_price"] > prev2["end_price"]
                )
                if is_after_1b or is_higher_low_after_drop:
                    signals.append(
                        {
                            "bar_idx": cur["end_idx"],
                            "time": cur["end_time"],
                            "price": cur["end_price"],
                            "kind": "chan_2b",
                            "action": "BUY",
                            "label": "买·二买",
                            "plain_title": "缠论二买（回踩企稳 · 右侧买点）",
                            "plain_reason": (
                                f"跌完反弹后又回调了一次，但这次最低 ¥{cur['end_price']:.3f} "
                                f"没有跌破前低 ¥{prev2['end_price']:.3f}，说明底部初步抬高、有人愿意接盘了。"
                            ),
                        }
                    )

        # 上涨笔对比前一上涨笔：创新高 + 红柱面积明显萎缩 -> 顶背驰卖点
        if cur["dir"] == "up" and prev2["dir"] == "up":
            if cur["end_price"] > prev2["end_price"]:
                if prev2["macd_area"] > 0 and cur["macd_area"] < prev2["macd_area"] * 0.85:
                    signals.append(
                        {
                            "bar_idx": cur["end_idx"],
                            "time": cur["end_time"],
                            "price": cur["end_price"],
                            "kind": "chan_sell_div",
                            "action": "SELL",
                            "label": "卖·背驰",
                            "plain_title": "涨不动了（缠论顶背驰 · 落袋提醒）",
                            "plain_reason": (
                                f"价格虽然创了新高 ¥{cur['end_price']:.3f}，但上涨红柱力道比上波变弱，"
                                "就像踩油门速度上去了但后劲不足。赚到钱建议分批落袋为安！"
                            ),
                        }
                    )

    # 2. 三买 / 三卖（来自中枢箱体突破与回踩不回箱体）
    for z in centers:
        ep = z["end_pen"]
        zg = z["zg"]
        zd = z["zd"]
        # 三买：离开笔之后的第一笔向下回踩，最低点仍高于 ZG
        if ep + 2 < len(closed):
            leave_p = closed[ep + 1]
            retest_p = closed[ep + 2]
            if leave_p["high"] > zg and retest_p["dir"] == "down" and retest_p["end_price"] > zg:
                signals.append(
                    {
                        "bar_idx": retest_p["end_idx"],
                        "time": retest_p["end_time"],
                        "price": retest_p["end_price"],
                        "kind": "chan_3b",
                        "action": "BUY",
                        "label": "买·三买",
                        "plain_title": "缠论三买（突破回踩不回箱体 · 右侧买点）",
                        "plain_reason": (
                            f"向上突破震荡箱体上沿 ¥{zg:.3f} 后回踩了一次，最低 ¥{retest_p['end_price']:.3f} "
                            "稳稳停在箱体外面没掉回去——符合「不追高、等回踩」的稳健买点。"
                        ),
                    }
                )
            elif leave_p["low"] < zd and retest_p["dir"] == "up" and retest_p["end_price"] < zd:
                signals.append(
                    {
                        "bar_idx": retest_p["end_idx"],
                        "time": retest_p["end_time"],
                        "price": retest_p["end_price"],
                        "kind": "chan_3s",
                        "action": "SELL",
                        "label": "卖·三卖",
                        "plain_title": "缠论三卖（跌破箱体反抽失败 · 风险警示）",
                        "plain_reason": (
                            f"跌破震荡箱体下沿 ¥{zd:.3f} 后反弹，最高 ¥{retest_p['end_price']:.3f} "
                            "连箱体边都摸不到，说明上方套牢盘很重，有持仓注意减仓或止损，空仓千万别抄底。"
                        ),
                    }
                )

    # 按时间索引排序并去重（同一根 K 线优先保留 SELL / BUY > OBSERVE）
    priority = {"SELL": 3, "BUY": 2, "OBSERVE": 1}
    by_bar: dict[int, dict[str, Any]] = {}
    for sig in signals:
        bi = int(sig["bar_idx"])
        if bi not in by_bar or priority.get(sig["action"], 0) > priority.get(by_bar[bi]["action"], 0):
            by_bar[bi] = sig

    out = [by_bar[k] for k in sorted(by_bar.keys())]
    return out


def analyze_chanlun(bars: list[dict[str, Any]], ind: dict[str, Any]) -> dict[str, Any]:
    """一站式缠论简化分析入口。"""
    std = standardize_klines(bars)
    fx = find_fractals(std)
    macd_hist = (ind.get("macd") or {}).get("hist") or []
    pens = build_pens(std, fx, bars=bars, macd_hist=macd_hist, min_gap=4)
    centers = find_centers(pens)
    signals = detect_chanlun_signals(bars, std, fx, pens, centers, ind)
    return {
        "std_count": len(std),
        "std": std,
        "fractals": fx,
        "pens": pens,
        "centers": centers,
        "signals": signals,
    }
