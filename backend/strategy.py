# -*- coding: utf-8 -*-
from __future__ import annotations

"""明确买卖信号与「不抄底 / 不追高 / 赚小钱」纪律体检引擎。"""

from typing import Any

from .config import DEFAULT_RISK_CONFIG, calc_fee, calc_min_lot_cost
from .indicators import detect_vcp_contraction

GLOSSARY: list[dict[str, str]] = [
    {
        "key": "ma20",
        "term": "MA20（20日均线 / 生命线）",
        "short": "过去 20 个交易日收盘价的平均值，代表波段多空分界。",
        "usage": "股价在它上方且均线向上走，说明最近买的人大多数赚钱，趋势健康；在下方且向下走，尽量别碰。",
        "pitfall": "横盘震荡时股价会来回穿它，要结合均线方向和中枢箱体一起看。",
    },
    {
        "key": "bias20",
        "term": "乖离率 BIAS20（离均线多远）",
        "short": "衡量当前股价高出或低于 20 日均线多少百分比。",
        "usage": "就像弹簧：拉得太长（高于 20 日线超过 6%），随时容易弹回来，此时买入就是典型追高。",
        "pitfall": "强趋势股偶尔会连续高乖离，但对「稳健赚小钱」来说，宁可错过也不追高接盘。",
    },
    {
        "key": "macd",
        "term": "MACD 与红绿柱背驰",
        "short": "反映上涨/下跌动能是在变强还是变弱的指标。",
        "usage": "红柱变长代表涨势加速；如果股价创新高但红柱面积比上波明显变小（顶背驰），说明涨不动了，适合落袋。",
        "pitfall": "MACD 反应稍慢，单独金叉不能无脑买，要先过「不抄底/不追高」门禁。",
    },
    {
        "key": "volume",
        "term": "成交量与量比",
        "short": "代表今天有多少真金白银在买卖（量比 > 1.5 为明显放量，< 0.8 为缩量）。",
        "usage": "回调时缩量说明没人急着砸盘，是好现象；高位突然放巨量却不涨，往往有人在悄悄出货。",
        "pitfall": "ETF 成交量受流动性影响，主要看相对最近 5 天均量的变化。",
    },
    {
        "key": "support_resist",
        "term": "支撑位与压力位",
        "short": "前高容易遇到套牢盘卖出（压力），前低容易有人愿意接盘（支撑）。",
        "usage": "离头顶强压力不足 3% 时，往上赚不了几个点却要承担回落风险，性价比太低。",
        "pitfall": "一旦放量站稳压力位上方，原来的压力会变成新的支撑。",
    },
    {
        "key": "chan_pen",
        "term": "缠论「笔」（去噪折线）",
        "short": "《教你炒股票》里把杂乱每日 K 线处理成清晰的一段段上涨/下跌折线。",
        "usage": "先做包含处理，再找顶底分型连成笔，帮小白一眼看清当前是在上涨一笔还是回调一笔。",
        "pitfall": "最后一笔带虚线时表示还没走完，高低点还可能刷新。",
    },
    {
        "key": "chan_center",
        "term": "缠论「中枢箱体」[ZD, ZG]",
        "short": "连续三笔价格重叠的区域，就是多空反复拉锯的横盘盒子。",
        "usage": "箱体上沿 ZG 是压力，下沿 ZD 是支撑；股价稳稳站在箱体上方回踩不掉回去，才算强势。",
        "pitfall": "在箱体里反复追涨杀跌最容易亏手续费，耐心等回踩边缘或突破确认。",
    },
    {
        "key": "chan_1b",
        "term": "缠论「一买」（疑似见底 · 禁抄底）",
        "short": "下跌创新低但 MACD 绿柱力道减弱，理论上的第一个反转信号。",
        "usage": "本软件只标为「观·疑似底」，禁止直接买——因为下跌趋势常常连续背驰，小白抄底最容易接飞刀。",
        "pitfall": "记住口诀：看到疑似底先放自选观察，等二买确认再动手。",
    },
    {
        "key": "chan_2b",
        "term": "缠论「二买」（回踩不破前低）",
        "short": "跌完反弹一笔后，再回调一次却没有跌破之前的低点。",
        "usage": "这是典型的右侧稳健买点：确认有人接盘、底部抬高，止损就放在前低附近，亏也亏得很少。",
        "pitfall": "同样要配合「不追高」规则，如果反弹幅度已经很大就不算舒服的二买。",
    },
    {
        "key": "chan_3b",
        "term": "缠论「三买」（突破回踩不回箱体）",
        "short": "向上离开震荡箱体后，回踩一笔的最低点稳稳站在箱体上沿 ZG 之外。",
        "usage": "既躲过了直接追突破被骗的风险，又抓住了趋势真正起飞的确认点。",
        "pitfall": "如果买完跌回箱体里面，说明突破失败，应果断小亏止损。",
    },
    {
        "key": "t1_rule",
        "term": "A 股 T+1 与硬止损 / 保本损",
        "short": "今天买入的股票/ETF，必须等到下一个交易日才能卖出。",
        "usage": "所以买之前更要克制不追高！买入盈利 ≥ 1.2% 后可把止损抬到成本价（保本损），确保这笔单子不亏钱。",
        "pitfall": "千万别因为「赚 1 块钱也是赚」就无限放大止损，小赚 + 死扛大亏一定会亏光。",
    },
    {
        "key": "etf_fee",
        "term": "场内 ETF 免印花税优势",
        "short": "买个股卖出要收万 5 印花税 + 最低 5 元佣金；场内 ETF 免印花税、佣金最低约 0.5 元。",
        "usage": "如果你想练手「赚 1% 甚至几十块也落袋」，ETF 往返交易成本极低，也不容易踩财务暴雷。",
        "pitfall": "小资金买个股时最低 5 元佣金会吃掉不少利润，起步阶段优先用宽基 ETF 演练。",
    },
    {
        "key": "kline_basic",
        "term": "一根 K 线怎么看（红绿 / 实体 / 影线）",
        "short": "A 股红柱（阳线）= 收盘高于开盘；绿柱（阴线）= 收盘低于开盘。柱子越长代表当天力量越强。",
        "usage": "上影线长 = 冲高被打回（上方有卖压）；下影线长 = 跌下去被拉起（下方有人接盘）。把鼠标滑到图上任意一根 K 线，底部解读卡会实时用大白话帮你拆解。",
        "pitfall": "不要只看单根 K 线就冲动下单，要结合所在位置（低位还是高位）和 3 关安检一起看。",
    },
    {
        "key": "kline_patterns",
        "term": "经典 K 线形态（探底 / 避雷针 / 吞没 / 早晨黄昏星）",
        "short": "多根 K 线拼出的常见情绪信号，例如「阳包阴」偏多反攻、「长上影避雷针」和「阴包阳」提示卖压加重。",
        "usage": "把它当成辅助提醒：盈利时见到「避雷针 / 阴包阳 / 黄昏星」果断落袋；大阳线当天反而要注意「不追高」。",
        "pitfall": "K 线形态在震荡市很容易失灵，记住「金针探底 ≠ 无脑抄底」，还是要看趋势站稳没有。",
    },
]


def _fmt_price(val: float | None, is_etf: bool) -> str:
    if val is None:
        return "--"
    return f"{val:.3f}" if is_etf else f"{val:.2f}"


def _compute_position_metrics(
    position: dict[str, Any] | None,
    last_price: float,
    risk_cfg: dict[str, Any],
) -> dict[str, Any] | None:
    if not position or int(position.get("qty", 0)) <= 0:
        return None
    qty = int(position["qty"])
    locked_qty = int(position.get("locked_qty", 0))
    avail_qty = max(0, qty - locked_qty)
    avg_cost = float(position["avg_cost"])
    is_etf = bool(position.get("is_etf", 0))
    stop_loss = float(position.get("stop_loss") or 0.0)
    peak_price = max(float(position.get("peak_price") or avg_cost), last_price)

    buy_amt = qty * avg_cost
    sell_amt = qty * last_price
    buy_fee = calc_fee(buy_amt, "BUY", is_etf, risk_cfg=risk_cfg)
    est_sell_fee = calc_fee(sell_amt, "SELL", is_etf, risk_cfg=risk_cfg)
    total_cost = buy_amt + buy_fee
    net_proceeds = sell_amt - est_sell_fee
    net_pnl = round(net_proceeds - total_cost, 2)
    net_pnl_pct = round(net_pnl / total_cost * 100.0, 2) if total_cost > 0 else 0.0

    # 保本价（大致覆盖双边手续费）
    breakeven_price = round((total_cost + est_sell_fee) / qty, 4) if qty > 0 else avg_cost
    peak_pnl_pct = (peak_price - avg_cost) / avg_cost * 100.0 if avg_cost > 0 else 0.0
    drawdown_from_peak = 0.0
    if peak_pnl_pct > 0.3:
        drawdown_from_peak = round((peak_price - last_price) / (peak_price - avg_cost), 2) if peak_price > avg_cost else 0.0

    min_tp = float(risk_cfg.get("min_take_profit_pct", 1.0))
    trail_dd = float(risk_cfg.get("trail_drawdown_pct", 0.30))

    hit_stop = stop_loss > 0 and last_price <= stop_loss
    hit_trail = peak_pnl_pct >= max(1.2, min_tp) and net_pnl > 0 and drawdown_from_peak >= trail_dd
    take_profit_ready = net_pnl > 0 and avail_qty > 0
    suggest_raise_be = net_pnl_pct >= 1.2 and stop_loss < breakeven_price

    return {
        "code": position["code"],
        "name": position["name"],
        "is_etf": is_etf,
        "qty": qty,
        "locked_qty": locked_qty,
        "avail_qty": avail_qty,
        "avg_cost": round(avg_cost, 4),
        "last_price": round(last_price, 4),
        "market_value": round(sell_amt, 2),
        "est_sell_fee": est_sell_fee,
        "net_pnl": net_pnl,
        "net_pnl_pct": net_pnl_pct,
        "stop_loss": round(stop_loss, 4),
        "breakeven_price": breakeven_price,
        "peak_price": round(peak_price, 4),
        "peak_pnl_pct": round(peak_pnl_pct, 2),
        "drawdown_from_peak": drawdown_from_peak,
        "hit_stop": hit_stop,
        "hit_trail": hit_trail,
        "take_profit_ready": take_profit_ready,
        "suggest_raise_be": suggest_raise_be,
        "bought_date": position.get("bought_date", ""),
        "plan_note": position.get("plan_note", ""),
    }


def evaluate_stock(
    bars: list[dict[str, Any]],
    ind: dict[str, Any],
    chan: dict[str, Any],
    position: dict[str, Any] | None = None,
    risk_cfg: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> dict[str, Any]:
    """综合技术面 + 缠论结构 + 不追高/不抄底/赚小钱约束，输出 4 态明确操作结论。"""
    cfg = dict(DEFAULT_RISK_CONFIG)
    if risk_cfg:
        cfg.update(risk_cfg)

    n = len(bars)
    if n < 20:
        return {
            "action": "WAIT",
            "badge": "🟡 观望等待",
            "headline": "K 线数据还太少，暂时不做判断",
            "summary": "需要至少 20 根 K 线才能计算 20 日均线与不追高/不抄底门禁。",
            "trend": "震荡",
            "checks": [],
            "plan": None,
            "position_metrics": None,
            "chart_markers": [],
            "recent_chan_signal": None,
        }

    last = bars[-1]
    prev = bars[-2] if n >= 2 else last
    close = float(last["close"])
    pct = float(last.get("pct") or 0.0)
    pct_5d = float(ind.get("pct_5d") or 0.0)

    ma5 = ind["ma5"][-1]
    ma20 = ind["ma20"][-1]
    ma20_prev = ind["ma20"][-4] if n >= 24 else None
    ma60 = ind["ma60"][-1]
    bias20 = ind["bias20"][-1]
    vol_ratio = ind["vol_ratio"][-1]
    dif = ind["macd"]["dif"]
    dea = ind["macd"]["dea"]
    hist = ind["macd"]["hist"]
    support20 = ind.get("support20")
    resist20 = ind.get("resist20")
    resist60 = ind.get("resist60")

    ma20_falling = ma20 is not None and ma20_prev is not None and ma20 < ma20_prev * 0.998
    ma20_rising = ma20 is not None and ma20_prev is not None and ma20 >= ma20_prev * 0.998
    trend = "向上" if (ma20 and close >= ma20 and ma20_rising) else ("向下" if (ma20 and close < ma20 and ma20_falling) else "震荡")

    # 连续阴线计数
    consec_down = 0
    for i in range(n - 1, max(-1, n - 8), -1):
        b = bars[i]
        if float(b["close"]) < float(b["open"]) or float(b.get("pct") or 0.0) < 0:
            consec_down += 1
        else:
            break

    # ---------- 构建白话体检清单 ----------
    checks: list[dict[str, Any]] = []
    has_forbid = False

    # 1. 不抄底：下跌趋势门禁
    if ma20 is not None and close < ma20 and ma20_falling:
        has_forbid = True
        checks.append(
            {
                "id": "no_dip_trend",
                "name": "不抄底 · 均线方向",
                "status": "fail",
                "metric": f"现价 {_fmt_price(close, is_etf)} < MA20 {_fmt_price(ma20, is_etf)}",
                "plain_text": "禁止抄底！股价在 20 日均线下方，且均线还在往下走，属于下跌通道，先别伸手接飞刀。",
                "glossary_key": "ma20",
            }
        )
    elif ma20 is not None and close >= ma20:
        checks.append(
            {
                "id": "no_dip_trend",
                "name": "不抄底 · 均线方向",
                "status": "pass",
                "metric": f"现价 {_fmt_price(close, is_etf)} ≥ MA20 {_fmt_price(ma20, is_etf)}",
                "plain_text": "股价站在 20 日生命线之上，趋势没走坏，没有踩「下跌抄底」红线。",
                "glossary_key": "ma20",
            }
        )
    else:
        checks.append(
            {
                "id": "no_dip_trend",
                "name": "不抄底 · 均线方向",
                "status": "warn",
                "metric": f"MA20 {_fmt_price(ma20, is_etf)}",
                "plain_text": "股价在 20 日线附近震荡走平，还没选出明确方向，建议轻观察。",
                "glossary_key": "ma20",
            }
        )

    # 2. 不抄底：连续下跌接飞刀
    if consec_down >= 3 and (ma5 is not None and close < ma5):
        has_forbid = True
        checks.append(
            {
                "id": "no_dip_knife",
                "name": "不抄底 · 止跌企稳",
                "status": "fail",
                "metric": f"连续 {consec_down} 根走弱，未回 MA5",
                "plain_text": f"禁止接飞刀！已经连续 {consec_down} 根下跌且没站回 5 日线，至少等出现止跌阳线再说。",
                "glossary_key": "ma20",
            }
        )
    else:
        checks.append(
            {
                "id": "no_dip_knife",
                "name": "不抄底 · 止跌企稳",
                "status": "pass",
                "metric": f"连跌 {consec_down} 根",
                "plain_text": "没有出现失控的连续砸盘，短线情绪还算稳定。",
                "glossary_key": "ma20",
            }
        )

    # 3. 不追高：乖离率 BIAS20
    if bias20 is not None and bias20 > 6.0:
        has_forbid = True
        checks.append(
            {
                "id": "no_chase_bias",
                "name": "不追高 · 乖离率 BIAS20",
                "status": "fail",
                "metric": f"+{bias20:.2f}%（红线 >6%）",
                "plain_text": f"禁止追高！股价高出 20 日线 {bias20:.2f}%，弹簧拉得太长容易回落，等回踩均线再看。",
                "glossary_key": "bias20",
            }
        )
    elif bias20 is not None and bias20 > 3.5:
        checks.append(
            {
                "id": "no_chase_bias",
                "name": "不追高 · 乖离率 BIAS20",
                "status": "warn",
                "metric": f"+{bias20:.2f}%（舒适区 -1.5%~+3.5%）",
                "plain_text": f"股价高于 20 日线 {bias20:.2f}%，略微偏高，宁可等回调一点买得更安心。",
                "glossary_key": "bias20",
            }
        )
    else:
        b_txt = f"{bias20:+.2f}%" if bias20 is not None else "--"
        checks.append(
            {
                "id": "no_chase_bias",
                "name": "不追高 · 乖离率 BIAS20",
                "status": "pass",
                "metric": f"{b_txt}",
                "plain_text": f"离 20 日线不远（{b_txt}），位置比较舒服，不属于追高。",
                "glossary_key": "bias20",
            }
        )

    # 4. 不追高：短期涨幅过猛
    if pct > 4.0 or pct_5d > 10.0:
        has_forbid = True
        checks.append(
            {
                "id": "no_chase_jump",
                "name": "不追高 · 短期涨幅",
                "status": "fail",
                "metric": f"今日 {pct:+.2f}% / 5日 {pct_5d:+.2f}%",
                "plain_text": "禁止追高！单日涨超 4% 或 5 日涨超 10%，短期冲得太急，宁可错过也不去站岗。",
                "glossary_key": "bias20",
            }
        )
    else:
        checks.append(
            {
                "id": "no_chase_jump",
                "name": "不追高 · 短期涨幅",
                "status": "pass",
                "metric": f"今日 {pct:+.2f}% / 5日 {pct_5d:+.2f}%",
                "plain_text": "短期涨幅温和，没有出现情绪过热大涨。",
                "glossary_key": "bias20",
            }
        )

    # 5. 头顶压力空间
    if resist60 and close > 0 and close < resist60:
        room_pct = (resist60 - close) / close * 100.0
        if room_pct < 3.0:
            checks.append(
                {
                    "id": "resist_room",
                    "name": "位置空间 · 前高压力",
                    "status": "warn",
                    "metric": f"距 60 日高点 {_fmt_price(resist60, is_etf)} 仅 +{room_pct:.1f}%",
                    "plain_text": f"头顶就是压力位（¥{_fmt_price(resist60, is_etf)}），上涨空间不到 3%，容易遇阻回落。",
                    "glossary_key": "support_resist",
                }
            )
        else:
            checks.append(
                {
                    "id": "resist_room",
                    "name": "位置空间 · 前高压力",
                    "status": "pass",
                    "metric": f"距压力位 +{room_pct:.1f}%",
                    "plain_text": f"距离 60 日前高 ¥{_fmt_price(resist60, is_etf)} 还有 {room_pct:.1f}% 空间，尚可施展。",
                    "glossary_key": "support_resist",
                }
            )
    elif resist60 and close >= resist60:
        checks.append(
            {
                "id": "resist_room",
                "name": "位置空间 · 前高压力",
                "status": "pass",
                "metric": f"已越过前高 {_fmt_price(resist60, is_etf)}",
                "plain_text": "股价已经站上近 60 日前高，但要留意是不是假突破，别追着大阳线买。",
                "glossary_key": "support_resist",
            }
        )

    # 6. 成交量健康度（盘中未攒齐 5 日完整分时时降级为温和提示，不硬锁死买点）
    if ind.get("same_clock_missing"):
        checks.append(
            {
                "id": "volume_clock",
                "name": "量能 · 盘中同刻样本",
                "status": "warn",
                "metric": "样本积累中",
                "plain_text": "本地尚未攒齐 5 日完整分时，当前量比按日线/节奏估算，请注意控制仓位。",
                "glossary_key": "volume",
            }
        )
    elif ind.get("intraday_volume") and vol_ratio is not None and vol_ratio < 1:
        checks.append(
            {
                "id": "volume_clock",
                "name": "量能 · 盘中同刻量比",
                "status": "warn",
                "metric": f"同刻量比 {vol_ratio:.2f}（偏弱）",
                "plain_text": "盘中同刻成交量暂时低于近 5 日均值，注意控制试仓比例。",
                "glossary_key": "volume",
            }
        )
    if vol_ratio is not None:
        if pct < 0 and vol_ratio <= 0.9:
            checks.append(
                {
                    "id": "volume",
                    "name": "量能 · 真假判断",
                    "status": "pass",
                    "metric": f"量比 {vol_ratio:.2f}（缩量回调）",
                    "plain_text": "小跌缩量，说明卖的人不多、抛压轻，是相对良性的回调。",
                    "glossary_key": "volume",
                }
            )
        elif pct > 0.5 and vol_ratio >= 1.1:
            checks.append(
                {
                    "id": "volume",
                    "name": "量能 · 真假判断",
                    "status": "pass",
                    "metric": f"量比 {vol_ratio:.2f}（温和放量）",
                    "plain_text": "上涨配合放量，说明有真实买盘支撑。",
                    "glossary_key": "volume",
                }
            )
        elif abs(pct) <= 0.8 and vol_ratio >= 2.0 and (bias20 or 0) > 2:
            checks.append(
                {
                    "id": "volume",
                    "name": "量能 · 真假判断",
                    "status": "warn",
                    "metric": f"量比 {vol_ratio:.2f}（高位放量滞涨）",
                    "plain_text": "成交突然放大但价格涨不动，要提防有资金在悄悄派发。",
                    "glossary_key": "volume",
                }
            )
        else:
            checks.append(
                {
                    "id": "volume",
                    "name": "量能 · 真假判断",
                    "status": "pass",
                    "metric": f"量比 {vol_ratio:.2f}",
                    "plain_text": "成交量正常，未见异常抛售。",
                    "glossary_key": "volume",
                }
            )

    # 7. MACD 动能
    macd_dead_cross = n >= 3 and dif[-2] >= dea[-2] and dif[-1] < dea[-1]
    macd_weakening_down = n >= 3 and hist[-1] < 0 and hist[-1] < hist[-2] and dif[-1] < dea[-1]
    if macd_dead_cross:
        checks.append(
            {
                "id": "macd",
                "name": "动能 · MACD",
                "status": "warn",
                "metric": "刚出现死叉",
                "plain_text": "MACD 刚刚死叉，短期上涨动能转弱，持仓盈利的话可以考虑落袋。",
                "glossary_key": "macd",
            }
        )
    elif macd_weakening_down:
        checks.append(
            {
                "id": "macd",
                "name": "动能 · MACD",
                "status": "warn",
                "metric": "绿柱变长（空头占优）",
                "plain_text": "MACD 在零轴下方或死叉状态绿柱拉长，说明还在向下释放力道。",
                "glossary_key": "macd",
            }
        )
    else:
        checks.append(
            {
                "id": "macd",
                "name": "动能 · MACD",
                "status": "pass",
                "metric": f"红绿柱 {hist[-1]:+.4f}",
                "plain_text": "MACD 没有出现加速走弱，动能尚可。",
                "glossary_key": "macd",
            }
        )

    # 8. 缠论结构摘要
    centers = chan.get("centers") or []
    chan_sigs = chan.get("signals") or []
    recent_chan = None
    for s in reversed(chan_sigs):
        if n - 1 - int(s["bar_idx"]) <= 8:
            recent_chan = s
            break

    box_text = "暂未形成明显震荡箱体"
    if centers:
        lz = centers[-1]
        if close > lz["zg"]:
            box_text = f"在箱体上方（上沿 ¥{_fmt_price(lz['zg'], is_etf)}）"
        elif close < lz["zd"]:
            box_text = f"在箱体下方（下沿 ¥{_fmt_price(lz['zd'], is_etf)}）"
        else:
            box_text = f"在箱体内部（¥{_fmt_price(lz['zd'], is_etf)} ~ ¥{_fmt_price(lz['zg'], is_etf)}）"

    if recent_chan and recent_chan["action"] == "BUY":
        c_status = "pass"
        c_plain = f"{box_text}。最近触发【{recent_chan['plain_title']}】：{recent_chan['plain_reason']}"
    elif recent_chan and recent_chan["action"] == "SELL":
        c_status = "warn"
        c_plain = f"{box_text}。最近触发【{recent_chan['plain_title']}】：{recent_chan['plain_reason']}"
    elif recent_chan and recent_chan["action"] == "OBSERVE":
        c_status = "warn"
        c_plain = f"{box_text}。{recent_chan['plain_reason']}"
    else:
        c_status = "warn" if (centers and close < centers[-1]["zd"]) else "pass"
        if centers and close < centers[-1]["zd"]:
            c_plain = f"当前{box_text}（偏弱区域），近期没有新触发的缠论买点，继续耐心等。"
        else:
            c_plain = f"当前{box_text}，近期没有新触发的缠论买卖信号，继续按均线纪律观察。"

    checks.append(
        {
            "id": "chanlun",
            "name": "缠论 · 结构与箱体",
            "status": c_status,
            "metric": recent_chan["label"] if recent_chan else (f"{len(centers)} 个箱体" if centers else "成笔中"),
            "plain_text": c_plain,
            "glossary_key": "chan_center",
        }
    )

    # ---------- 生成历史买卖标记（大白话标签 + 稀疏防重叠，供 K 线图叠加） ----------
    label_map = {
        "买·二买": "二买企稳",
        "买·三买": "三买回踩",
        "买·回踩": "回踩买点",
        "卖·背驰": "涨不动了",
        "卖·破线": "跌破离场",
        "卖·三卖": "反抽不过",
        "观·疑似底": "疑似见底",
    }
    chart_markers: list[dict[str, Any]] = []
    # 先放缠论信号
    for s in chan_sigs:
        if n - 1 - int(s["bar_idx"]) > 160:
            continue
        raw_lbl = str(s["label"])
        chart_markers.append(
            {
                "bar_idx": s["bar_idx"],
                "time": s["time"],
                "price": s["price"],
                "action": s["action"],
                "label": label_map.get(raw_lbl, raw_lbl),
                "title": s["plain_title"],
                "reason": s["plain_reason"],
                "source": "chanlun",
            }
        )
    # 补充简易均线回踩买点 / 破位卖点（避免和缠论同根重复）
    marked_idx = {int(m["bar_idx"]) for m in chart_markers}
    for i in range(max(25, n - 120), n):
        if i in marked_idx:
            continue
        b = bars[i]
        m20_i = ind["ma20"][i]
        m20_p = ind["ma20"][i - 3]
        b20_i = ind["bias20"][i]
        if m20_i is None or m20_p is None or b20_i is None:
            continue
        ci = float(b["close"])
        oi = float(b["open"])
        pi = float(b.get("pct") or 0.0)
        if (
            m20_i >= m20_p * 1.001
            and -1.2 <= b20_i <= 2.8
            and ci > oi
            and 0.1 <= pi <= 3.8
            and float(bars[i - 1]["close"]) <= float(bars[i - 1]["open"])
        ):
            chart_markers.append(
                {
                    "bar_idx": i,
                    "time": b["time"],
                    "price": float(b["low"]),
                    "action": "BUY",
                    "label": "回踩买点",
                    "title": "回踩 20 日线企稳买点",
                    "reason": "趋势向上，前一天小回调后今天收阳企稳在 20 日线附近，符合不追高、不抄底。",
                    "source": "tech",
                }
            )
            marked_idx.add(i)
        elif (
            ci < m20_i
            and float(bars[i - 1]["close"]) >= (ind["ma20"][i - 1] or ci)
            and dif[i] < dea[i]
        ):
            chart_markers.append(
                {
                    "bar_idx": i,
                    "time": b["time"],
                    "price": float(b["high"]),
                    "action": "SELL",
                    "label": "跌破离场",
                    "title": "跌破 20 日生命线",
                    "reason": "收盘跌破 20 日均线且动能走弱，注意保护利润或止损离场。",
                    "source": "tech",
                }
            )
            marked_idx.add(i)

    chart_markers.sort(key=lambda x: int(x["bar_idx"]))
    # 温和稀疏去重：相邻两个买卖标记至少间隔 5 根 K 线（优先保留缠论或卖出/买入）
    sparse_markers: list[dict[str, Any]] = []
    for m in chart_markers:
        if sparse_markers and int(m["bar_idx"]) - int(sparse_markers[-1]["bar_idx"]) < 5:
            prev_m = sparse_markers[-1]
            if m["source"] == "chanlun" and prev_m["source"] != "chanlun":
                sparse_markers[-1] = m
            continue
        sparse_markers.append(m)
    chart_markers = sparse_markers

    # ---------- 计算当前持仓指标 ----------
    pos_metrics = _compute_position_metrics(position, close, cfg)

    # ---------- 决定最终 4 态明确操作结论 ----------
    recent_chan_buy = recent_chan is not None and recent_chan["action"] == "BUY" and (n - 1 - int(recent_chan["bar_idx"]) <= 5)
    recent_chan_sell = recent_chan is not None and recent_chan["action"] == "SELL" and (n - 1 - int(recent_chan["bar_idx"]) <= 5)
    stop_down_stabilized = (close >= float(last["open"]) or close >= float(prev["close"])) and pct <= 3.8
    ma20_pullback_buy = (
        ma20 is not None
        and not ma20_falling
        and bias20 is not None
        and -1.5 <= bias20 <= 3.5
        and stop_down_stabilized
        and not macd_dead_cross
        and (ma60 is None or close >= ma60 * 0.985)
    )
    broke_ma20 = ma20 is not None and close < ma20 and float(prev["close"]) >= (ind["ma20"][-2] or close)

    default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
    max_pos_pct = float(cfg.get("max_single_pos_pct", 0.20))

    plan: dict[str, Any] | None = None
    action = "WAIT"
    badge = "🟡 观望等待"
    headline = "暂时不急着动手，等更好的位置"
    summary = ""

    # 优先处理持仓卖出提醒（止损 / 落袋 / 卖点）
    if pos_metrics:
        if pos_metrics["hit_stop"]:
            action = "SELL"
            badge = "🟠 建议卖出（止损）"
            headline = f"跌破止损线 ¥{_fmt_price(pos_metrics['stop_loss'], is_etf)}，纪律止损离场！"
            summary = (
                f"当前浮亏 ¥{pos_metrics['net_pnl']:.2f}（{pos_metrics['net_pnl_pct']:+.2f}%）。"
                "以赚小钱为主的策略最怕死扛大亏，破线先认小错保住本金。"
            )
            if pos_metrics["avail_qty"] == 0:
                summary += "（提示：受 A 股 T+1 限制，今天买入的份额明天开盘才能卖出。）"
        elif pos_metrics["net_pnl"] > 0 and (recent_chan_sell or macd_dead_cross or broke_ma20 or pos_metrics["hit_trail"]):
            action = "SELL"
            badge = "🟠 建议卖出（落袋）"
            why_parts = []
            if pos_metrics["hit_trail"]:
                why_parts.append(f"盈利已从高点（+{pos_metrics['peak_pnl_pct']:.2f}%）回撤")
            if recent_chan_sell and recent_chan:
                why_parts.append(recent_chan["plain_title"])
            if macd_dead_cross:
                why_parts.append("MACD 出现死叉")
            if broke_ma20:
                why_parts.append("跌破 20 日均线")
            why_txt = " + ".join(why_parts) if why_parts else "出现走弱信号"
            headline = f"已净赚 ¥{pos_metrics['net_pnl']:.2f}（+{pos_metrics['net_pnl_pct']:.2f}%），建议落袋为安！"
            summary = f"触发落袋原因：{why_txt}。赚 1 块钱也是赚，见好就收！"
        elif has_forbid:
            action = "FORBID"
            badge = "🔴 禁止加仓买入"
            fails = [c["plain_text"] for c in checks if c["status"] == "fail"]
            headline = fails[0] if fails else "当前不满足买入纪律，禁止加仓"
            if pos_metrics["take_profit_ready"]:
                summary = (
                    f"但你已有持仓净赚 ¥{pos_metrics['net_pnl']:.2f}（+{pos_metrics['net_pnl_pct']:.2f}%），"
                    "随时可以点右侧「一键落袋为安」，不必等高位回吐！"
                )
            else:
                summary = "持仓先按止损线拿好，不要逆势加仓摊平成本。"
        elif pos_metrics["take_profit_ready"]:
            action = "WAIT"
            badge = "🟡 盈利可落袋 / 续持观察"
            headline = f"已净赚 ¥{pos_metrics['net_pnl']:.2f}（+{pos_metrics['net_pnl_pct']:.2f}%），随时可落袋"
            if pos_metrics["suggest_raise_be"]:
                summary = (
                    f"盈利已超过 1.2%，可以现在直接落袋为安；如果还想再拿拿，"
                    f"建议把止损抬到保本价 ¥{_fmt_price(pos_metrics['breakeven_price'], is_etf)} 锁住不亏。"
                )
            else:
                summary = "趋势暂时没坏，想落袋随时可点按钮；不想卖就守住止损线。"
        else:
            action = "WAIT"
            badge = "🟡 持有观察"
            headline = f"持仓中（{pos_metrics['net_pnl']:+.2f} 元 / {pos_metrics['net_pnl_pct']:+.2f}%），守住止损线"
            summary = (
                f"当前止损线 ¥{_fmt_price(pos_metrics['stop_loss'], is_etf)}，"
                f"保本线 ¥{_fmt_price(pos_metrics['breakeven_price'], is_etf)}，未到止盈/止损信号前不动手。"
            )
    else:
        # 无持仓时的清晰 4 态结论
        if has_forbid:
            action = "FORBID"
            badge = "🔴 禁止买入"
            fails = [c for c in checks if c["status"] == "fail"]
            headline = fails[0]["plain_text"]
            summary = f"共触发 {len(fails)} 条硬纪律红线（不抄底/不追高），系统已自动锁定买入按钮保护你。"
        elif recent_chan_sell or (broke_ma20 and macd_dead_cross):
            action = "SELL"
            badge = "🟠 走弱警示（不买）"
            headline = (
                recent_chan["plain_title"]
                if (recent_chan_sell and recent_chan)
                else "跌破 20 日生命线且动能转弱"
            )
            summary = "空仓别碰，等它重新企稳走出右侧买点再考虑。"
        elif recent_chan_buy or ma20_pullback_buy:
            action = "BUY"
            badge = "🟢 建议买入（轻仓）"
            # 计算合理的硬止损（结构支撑和默认 -3% 中取更稳妥但不过宽的值）
            raw_sl = close * (1.0 - default_sl_pct)
            if support20 and support20 < close and (close - support20) / close <= 0.045:
                sl_price = max(close * 0.96, min(raw_sl, support20 * 0.995))
            else:
                sl_price = raw_sl
            sl_price = round(sl_price, 3 if is_etf else 2)
            # 保本参考价（双边费用 + 约 0.3% 滑点安全垫）
            be_pct = 0.004 if is_etf else 0.006
            be_price = round(close * (1.0 + be_pct), 3 if is_etf else 2)
            tp_small = round(close * (1.0 + float(cfg.get("min_take_profit_pct", 1.0)) / 100.0 + 0.003), 3 if is_etf else 2)
            suggested_pct = min(0.15, max_pos_pct)
            sl_loss_pct = round((close - sl_price) / close * 100.0, 2)

            if recent_chan_buy and recent_chan:
                headline = f"符合纪律！触发【{recent_chan['plain_title']}】，可轻仓试探"
                summary = (
                    f"已通过全部「不抄底 / 不追高」检查。建议仓位 ≤{int(suggested_pct * 100)}%，"
                    f"硬止损 ¥{_fmt_price(sl_price, is_etf)}（-{sl_loss_pct:.2f}%）；"
                    f"只要净赚大于 0 元（约 ¥{_fmt_price(be_price, is_etf)} 以上）随时可落袋！"
                )
            else:
                headline = "符合纪律！趋势向上 + 回踩 20 日线附近企稳，可轻仓试探"
                summary = (
                    f"已通过全部「不抄底 / 不追高」检查。建议仓位 ≤{int(suggested_pct * 100)}%，"
                    f"硬止损 ¥{_fmt_price(sl_price, is_etf)}（-{sl_loss_pct:.2f}%）；"
                    f"记住：赚 1 块钱也是赚，不贪高、破线走。"
                )

            plan = {
                "entry_price": round(close, 3 if is_etf else 2),
                "stop_loss": sl_price,
                "stop_loss_pct": sl_loss_pct,
                "breakeven_price": be_price,
                "small_profit_price": tp_small,
                "suggested_pos_pct": suggested_pct,
                "signal_type": recent_chan["kind"] if (recent_chan_buy and recent_chan) else "ma20_pullback",
            }
        else:
            action = "WAIT"
            badge = "🟡 观望等待"
            if ma20 is not None and bias20 is not None and bias20 > 3.5:
                target = round(ma20 * 1.015, 3 if is_etf else 2)
                headline = f"方向不错但位置略高，等回踩 ¥{_fmt_price(target, is_etf)} 附近再看"
            elif ma20 is not None and close < ma20:
                headline = f"等股价重新站回 20 日线 ¥{_fmt_price(ma20, is_etf)} 上方再看"
            else:
                headline = "暂未出现明确右侧买点，管住手继续等"
            summary = "空仓就是最好的保护之一。等它回踩 20 日线企稳，或者出现缠论二买/三买再动手。"

    # 给无持仓时的计划也补一个参考止损值（方便用户在关闭门禁时仍有止损概念）
    if plan is None:
        sl_fallback = round(close * (1.0 - default_sl_pct), 3 if is_etf else 2)
        plan = {
            "entry_price": round(close, 3 if is_etf else 2),
            "stop_loss": sl_fallback,
            "stop_loss_pct": round(default_sl_pct * 100.0, 2),
            "breakeven_price": round(close * (1.004 if is_etf else 1.006), 3 if is_etf else 2),
            "small_profit_price": round(close * 1.013, 3 if is_etf else 2),
            "suggested_pos_pct": min(0.10, max_pos_pct),
            "signal_type": "manual",
        }

    # ---------- 三关大白话安检（小白一眼懂、与结论严格一致） ----------
    # 第 1 关：大方向安全吗？（防抄底接飞刀）
    ma20_txt = _fmt_price(ma20, is_etf) if ma20 is not None else "--"
    close_txt = _fmt_price(close, is_etf)
    if (ma20 is not None and close < ma20 and ma20_falling) or (consec_down >= 3 and ma5 is not None and close < ma5):
        g1 = {
            "id": "gate_trend",
            "step": "第 1 关",
            "question": "大方向安全吗？（防抄底）",
            "status": "fail",
            "label": "❌ 禁止抄底",
            "text": (
                f"连续 {consec_down} 根下跌还没止跌，别伸手接飞刀！"
                if (consec_down >= 3 and ma5 is not None and close < ma5)
                else f"现在 ¥{close_txt}，掉在站稳线 ¥{ma20_txt} 下方且均线还在往下走，下跌途中别抄底。"
            ),
            "glossary_key": "ma20",
        }
    elif ma20 is not None and close >= ma20 and not ma20_falling:
        g1 = {
            "id": "gate_trend",
            "step": "第 1 关",
            "question": "大方向安全吗？（防抄底）",
            "status": "pass",
            "label": "✅ 方向安全",
            "text": f"现在 ¥{close_txt}，稳稳站在 20 日站稳线 ¥{ma20_txt} 上方，大方向没走坏。",
            "glossary_key": "ma20",
        }
    else:
        g1 = {
            "id": "gate_trend",
            "step": "第 1 关",
            "question": "大方向安全吗？（防抄底）",
            "status": "wait",
            "label": "⏳ 还没站稳",
            "text": f"现在 ¥{close_txt}，还在 20 日站稳线 ¥{ma20_txt} 附近磨蹭，没站稳前先别急着动手。",
            "glossary_key": "ma20",
        }

    # 第 2 关：位置贵不贵？（防追高站岗） + 可视化位置标尺
    b20_val = float(bias20) if bias20 is not None else 0.0
    # 映射 -6% ~ +10% 到 0% ~ 100%
    meter_pct = int(max(3, min(97, round((b20_val + 6.0) / 16.0 * 100.0))))
    near_resist = bool(resist60 and close > 0 and close < resist60 and (resist60 - close) / close * 100.0 < 3.0)
    if b20_val > 6.0 or pct > 4.0 or pct_5d > 10.0:
        zone_name = "追高红线"
        g2 = {
            "id": "gate_position",
            "step": "第 2 关",
            "question": "位置贵不贵？（防追高）",
            "status": "fail",
            "label": "❌ 禁止追高",
            "text": f"短期涨太急或高出均线 {b20_val:+.2f}%（今日 {pct:+.2f}% / 5日 {pct_5d:+.2f}%），宁可错过也不去站岗。",
            "meter_pct": meter_pct,
            "zone_name": zone_name,
            "glossary_key": "bias20",
        }
    elif b20_val > 3.5 or near_resist:
        zone_name = "偏高警戒"
        g2 = {
            "id": "gate_position",
            "step": "第 2 关",
            "question": "位置贵不贵？（防追高）",
            "status": "wait",
            "label": "⏳ 稍微偏高",
            "text": (
                f"离前高压力 ¥{_fmt_price(resist60, is_etf)} 不到 3%，头顶肉少风险大，等突破站稳或回踩再看。"
                if near_resist
                else f"高出 20 日线 {b20_val:+.2f}%，有点偏贵，等回踩靠近 ¥{_fmt_price((ma20 or close) * 1.015, is_etf)} 更安心。"
            ),
            "meter_pct": meter_pct,
            "zone_name": zone_name,
            "glossary_key": "bias20",
        }
    else:
        zone_name = "安全低位" if b20_val < -1.5 else "舒适区"
        g2 = {
            "id": "gate_position",
            "step": "第 2 关",
            "question": "位置贵不贵？（防追高）",
            "status": "pass",
            "label": "✅ 位置不贵",
            "text": f"离 20 日线只有 {b20_val:+.2f}%，价格处于{zone_name}，没有追高风险。",
            "meter_pct": meter_pct,
            "zone_name": zone_name,
            "glossary_key": "bias20",
        }

    # 第 3 关：现在有“动手信号”吗？（严格与最终 action 对齐，绝不误标绿灯）
    if action == "BUY":
        g3 = {
            "id": "gate_signal",
            "step": "第 3 关",
            "question": "现在有动手信号吗？",
            "status": "pass",
            "label": "🟢 出现买点",
            "text": headline,
            "glossary_key": "chan_2b",
        }
    elif action == "SELL":
        g3 = {
            "id": "gate_signal",
            "step": "第 3 关",
            "question": "现在有动手信号吗？",
            "status": "sell",
            "label": "🟠 出现卖点/风险",
            "text": headline,
            "glossary_key": "macd",
        }
    else:
        sig_note = "虽然最近出现了「疑似底」，但那只是观察信号、禁止直接买。" if (recent_chan and recent_chan["action"] == "OBSERVE") else "还没出现明确的买点（如回踩企稳、缠论二买或三买）。"
        if centers and close < centers[-1]["zd"]:
            sig_note = f"目前还在箱体下方（下沿 ¥{_fmt_price(centers[-1]['zd'], is_etf)}），没有明确的右侧买点。"
        g3 = {
            "id": "gate_signal",
            "step": "第 3 关",
            "question": "现在有动手信号吗？",
            "status": "wait",
            "label": "⏳ 暂无买点",
            "text": sig_note,
            "glossary_key": "chan_center",
        }

    simple_gates = [g1, g2, g3]

    # 一句话因果总账
    if action == "BUY":
        if g2["status"] == "wait":
            verdict_because = "第 1 关方向安全、第 3 关出了右侧买点；但第 2 关稍微偏高/离压力较近，只建议轻仓试探、带好硬止损！"
        else:
            verdict_because = "三关全部放行：方向安全、位置不贵、而且真的出了右侧买点——可以轻仓试探（带好硬止损）。"
    elif action == "SELL":
        verdict_because = "第 3 关亮起卖出/风险警示，优先落袋保利润或纪律止损，空仓绝不伸手。"
    elif action == "FORBID":
        hit_names = [g["step"] + "（" + g["label"].replace("❌ ", "") + "）" for g in simple_gates if g["status"] == "fail"]
        verdict_because = f"触发硬红线：{'、'.join(hit_names)}，所以直接禁止买入保护你。"
    else:
        waits = [g["step"] + g["label"].replace("⏳ ", "") for g in simple_gates if g["status"] != "pass"]
        passes = [g["step"] + g["label"].replace("✅ ", "") for g in simple_gates if g["status"] == "pass"]
        p_part = f"虽然{'、'.join(passes)}，" if passes else ""
        verdict_because = f"{p_part}但{'、'.join(waits)}，条件没凑齐，所以先观望最稳！"

    vcp_info = detect_vcp_contraction(bars, ind)
    lot_cost = calc_min_lot_cost(close, is_etf)

    return {
        "action": action,
        "badge": badge,
        "headline": headline,
        "summary": summary,
        "trend": trend,
        "last_price": round(close, 3 if is_etf else 2),
        "last_pct": round(pct, 2),
        "pct_5d": pct_5d,
        "bias20": bias20,
        "vol_ratio": vol_ratio,
        "lot_cost": lot_cost,
        "vcp": vcp_info,
        "simple_gates": simple_gates,
        "verdict_because": verdict_because,
        "checks": checks,
        "plan": plan,
        "position_metrics": pos_metrics,
        "chart_markers": chart_markers,
        "recent_chan_signal": recent_chan,
    }


def evaluate_intraday(
    intraday_data: dict[str, Any],
    daily_decision: dict[str, Any] | None = None,
    position_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """根据分钟级分时数据（价格 vs 黄线均价 + 量能 + 涨跌幅）生成盘中买卖提示。

    硬约束：当日线处于 FORBID（不抄底/不追高）红灯区时，分时绝不出买点。
    """
    points = intraday_data.get("points") or []
    pre_close = float(intraday_data.get("pre_close") or 0.0)
    is_etf = bool(intraday_data.get("is_etf"))
    daily_action = (daily_decision or {}).get("action", "WAIT")
    daily_forbid = daily_action == "FORBID"

    if len(points) < 6:
        return {
            "markers": [],
            "summary": {
                "action": "WAIT",
                "badge": "🟡 分时数据不足",
                "headline": "开盘分钟数还不够，先观察前 10 分钟方向",
                "detail": "刚开盘波动大，不急着在头几分钟追涨杀跌。",
                "avg_price": pre_close,
                "pre_close": pre_close,
                "price_vs_avg_pct": 0.0,
                "daily_forbid": daily_forbid,
            },
        }

    vols = [float(p.get("volume") or 0.0) for p in points]
    markers: list[dict[str, Any]] = []
    last_marker_idx = -999
    last_marker_action = ""

    for i in range(5, len(points)):
        p = points[i]
        price = float(p["price"])
        avg_p = float(p["avg_price"])
        pct = float(p["pct"])
        if avg_p <= 0:
            continue

        prev_p = float(points[i - 1]["price"])
        prev2_p = float(points[i - 2]["price"])
        dist_pct = (price - avg_p) / avg_p * 100.0
        vol_win = vols[max(0, i - 10) : i]
        avg_vol = sum(vol_win) / len(vol_win) if vol_win else 0.0

        # 冷却 15 分钟，避免同向连续刷屏
        if i - last_marker_idx < 15:
            continue

        # 1. 分时卖·冲高落袋（无论日线状态，帮助持仓见好就收）
        recent_peaks = [
            ((float(points[j]["price"]) - float(points[j]["avg_price"])) / float(points[j]["avg_price"]) * 100.0)
            for j in range(max(0, i - 4), i)
            if float(points[j]["avg_price"]) > 0
        ]
        recent_pcts = [float(points[j]["pct"]) for j in range(max(0, i - 4), i)]
        spiked = (recent_peaks and max(recent_peaks) >= 1.5) or (recent_pcts and max(recent_pcts) >= 4.0)
        if spiked and price < prev_p and prev_p <= prev2_p:
            markers.append(
                {
                    "idx": i,
                    "time": p["time"],
                    "hm": p["hm"],
                    "price": price,
                    "action": "SELL",
                    "label": "分时卖·冲高",
                    "reason": f"盘中急拉远离均价黄线（¥{_fmt_price(avg_p, is_etf)}）后连续拐头回落，持仓盈利可先落袋。",
                }
            )
            last_marker_idx = i
            last_marker_action = "SELL"
            continue

        # 2. 分时卖·破均价线（此前大多在黄线上方，跌破黄线且创新低）
        if i >= 12:
            above_cnt = sum(1 for j in range(i - 10, i) if float(points[j]["price"]) >= float(points[j]["avg_price"]))
            recent_low = min(float(points[j]["price"]) for j in range(i - 12, i))
            if above_cnt >= 7 and dist_pct <= -0.35 and price <= recent_low:
                markers.append(
                    {
                        "idx": i,
                        "time": p["time"],
                        "hm": p["hm"],
                        "price": price,
                        "action": "SELL",
                        "label": "分时卖·破均价",
                        "reason": f"原本在黄线上方运行，现在跌破均价黄线 ¥{_fmt_price(avg_p, is_etf)}，日内走弱注意落袋或减仓。",
                    }
                )
                last_marker_idx = i
                last_marker_action = "SELL"
                continue

        # 3. 分时买·回踩均价（严格受日线 FORBID 约束）
        if not daily_forbid:
            above_5 = sum(1 for j in range(i - 5, i) if float(points[j]["price"]) >= float(points[j]["avg_price"]) * 0.998)
            vol_ok = avg_vol <= 0 or vols[i] >= avg_vol * 1.1
            if (
                -0.25 <= dist_pct <= 0.45
                and -1.5 <= pct <= 3.2
                and above_5 >= 3
                and price > prev_p
                and vol_ok
                and not (last_marker_action == "BUY" and i - last_marker_idx < 30)
            ):
                markers.append(
                    {
                        "idx": i,
                        "time": p["time"],
                        "hm": p["hm"],
                        "price": price,
                        "action": "BUY",
                        "label": "分时买·回踩均价",
                        "reason": f"股价回踩均价黄线 ¥{_fmt_price(avg_p, is_etf)} 附近企稳抬头且涨幅克制，属于分时低吸点。",
                    }
                )
                last_marker_idx = i
                last_marker_action = "BUY"

    # 当前最新一分钟的盘中指引
    last_pt = points[-1]
    lp = float(last_pt["price"])
    avg_now = float(last_pt["avg_price"]) or pre_close
    pct_now = float(last_pt["pct"])
    vs_avg_pct = round((lp - avg_now) / avg_now * 100.0, 2) if avg_now > 0 else 0.0
    last_sig = markers[-1] if markers else None
    fresh_sig = last_sig is not None and (len(points) - 1 - int(last_sig["idx"]) <= 12)

    if daily_forbid:
        badge = "🔴 日线禁入（分时不买）"
        action = "FORBID"
        headline = "日线还在禁止买入区，分时图再好看也别急着买！"
        detail = f"当前价格 ¥{_fmt_price(lp, is_etf)}，均价黄线 ¥{_fmt_price(avg_now, is_etf)}。有持仓时只看分时卖点落袋/止损。"
    elif fresh_sig and last_sig:
        action = last_sig["action"]
        badge = "🟢 分时回踩买点" if action == "BUY" else "🟠 分时卖出提醒"
        headline = f"{last_sig['hm']} 触发【{last_sig['label']}】"
        detail = last_sig["reason"]
    elif position_metrics and position_metrics.get("net_pnl", 0) > 0 and vs_avg_pct < -0.25:
        action = "SELL"
        badge = "🟠 跌破黄线·可落袋"
        headline = f"你已净赚 ¥{position_metrics['net_pnl']:.2f}，当前跌破均价黄线 ¥{_fmt_price(avg_now, is_etf)}"
        detail = "盈利单破黄线建议见好就收，别等小赚变小亏。"
    elif lp >= avg_now:
        action = "WAIT"
        badge = "🟡 黄线上方 · 等回踩"
        headline = f"当前在均价黄线 ¥{_fmt_price(avg_now, is_etf)} 上方（{vs_avg_pct:+.2f}%），别追高"
        detail = (
            f"今日涨 {pct_now:+.2f}%。想买的话耐心等它回踩到均价黄线 ¥{_fmt_price(avg_now, is_etf)} 附近不破再抬头。"
        )
    else:
        action = "WAIT"
        badge = "🟡 黄线下方 · 别抄底"
        headline = f"当前压在均价黄线 ¥{_fmt_price(avg_now, is_etf)} 下方（{vs_avg_pct:+.2f}%），盘中偏弱"
        detail = "分时白线在黄线下方说明今天买的人大多亏钱，别在盘中盲目接飞刀，等站回黄线再看。"

    return {
        "markers": markers[-16:],
        "summary": {
            "action": action,
            "badge": badge,
            "headline": headline,
            "detail": detail,
            "avg_price": round(avg_now, 3 if is_etf else 2),
            "pre_close": round(pre_close, 3 if is_etf else 2),
            "last_price": round(lp, 3 if is_etf else 2),
            "last_pct": round(pct_now, 2),
            "price_vs_avg_pct": vs_avg_pct,
            "daily_forbid": daily_forbid,
        },
    }


def generate_operation_plan(
    ana: dict[str, Any],
    usable_budget: float = 0.0,
    risk_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """根据当前分析结果与用户预算生成极简「盘前作战计划卡」（仿 go-stock 每日操作计划）。"""
    from datetime import datetime

    cfg = {**DEFAULT_RISK_CONFIG, **(risk_cfg or {})}
    dec = ana["decision"]
    ind = ana.get("indicators") or {}
    is_etf = bool(ana.get("is_etf"))
    prec = 3 if is_etf else 2
    close = float(dec["last_price"])
    ma5 = ind["ma5"][-1] if ind.get("ma5") else None
    ma20 = ind["ma20"][-1] if ind.get("ma20") else None
    support20 = ind.get("support20")
    default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
    be_trigger_pct = float(cfg.get("breakeven_trigger_pct", 1.2)) / 100.0
    min_tp_pct = max(0.012, float(cfg.get("min_take_profit_pct", 1.0)) / 100.0 + 0.005)

    # 低吸区间（绝不鼓励追高）
    anchor = close
    if ma5 and ma5 < close and (close - ma5) / close <= 0.025:
        anchor = (close + ma5) / 2.0
    elif ma20 and ma20 < close and (close - ma20) / close <= 0.035:
        anchor = max(ma20, close * 0.985)

    buy_low = round(anchor * 0.992, prec)
    buy_high = round(min(close * 1.008, anchor * 1.012), prec)
    if buy_high < buy_low:
        buy_high = round(buy_low * 1.01, prec)

    # 硬止损：基于默认 -3% 与 20 日支撑位取较稳妥保护
    raw_sl = close * (1.0 - default_sl_pct)
    if support20 and support20 < buy_low and (buy_low - support20) / buy_low <= 0.045:
        stop_loss = max(close * 0.955, min(raw_sl, support20 * 0.995))
    else:
        stop_loss = raw_sl
    stop_loss = round(stop_loss, prec)

    tp1_pct = min(0.022, min_tp_pct) if is_etf else max(0.018, min_tp_pct)
    take_profit_1 = round(close * (1.0 + tp1_pct), prec)
    take_profit_2 = round(close * (1.0 + (0.035 if is_etf else 0.045)), prec)
    breakeven_trigger = round(close * (1.0 + be_trigger_pct), prec)

    lot_cost = calc_min_lot_cost(close, is_etf, risk_cfg=cfg)
    budget = float(usable_budget if usable_budget is not None else cfg.get("usable_budget", 0))
    explicit_stale = bool(ana.get("is_stale")) or str(ana.get("quote_quality") or "").lower() in (
        "stale",
        "expired",
        "invalid",
        "unavailable",
    )
    if budget > 0:
        affordable_lots = int(budget // lot_cost) if lot_cost > 0 else 0
        # 单只建议轻仓：如果预算够买多手，最多给建议仓位 50%（小资金如 1000 元允许买 1 手练手）
        if affordable_lots >= 3:
            target_lots = max(1, int(affordable_lots * 0.5))
        elif affordable_lots >= 1:
            target_lots = 1
        else:
            target_lots = 0
        suggested_qty = target_lots * 100
        budget_warning = (
            f"买 1 手（100股）约需 ¥{lot_cost:.2f}，超出当前预算 ¥{budget:.0f}，建议换低价 ETF 或蓝筹。"
            if affordable_lots < 1
            else ""
        )
    else:
        affordable_lots = 0
        suggested_qty = 0
        budget_warning = "当前预算为零"

    # H30 / H31 / H32：统一生成 allow_new_buy 与 buy_blocked_reason，严禁禁止/卖出/超预算/过期时给出买入数量与文案
    allow_new_buy = True
    buy_blocked_reason = ""
    if dec["action"] == "FORBID":
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = "当前日线亮红灯（禁止买入），仅作观察学习，不新开仓。"
    elif dec["action"] == "SELL":
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = "当前日线处于卖出/走弱信号，仅处理已有持仓，禁止新开买单。"
    elif explicit_stale:
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = "行情已过期或暂不可用，禁止按旧价生成买入指令。"
    elif close <= 0:
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = "现价异常或缺失，暂不可生成买入数量。"
    elif dec["action"] != "BUY" or ana.get("hard_veto"):
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = "等待买点确认"
    elif affordable_lots < 1:
        allow_new_buy = False
        suggested_qty = 0
        buy_blocked_reason = budget_warning

    def _p(v: float) -> str:
        return f"{v:.3f}" if is_etf else f"{v:.2f}"

    if dec["action"] == "FORBID":
        scenario_low = f"当前日线亮红灯（禁止买入），即使低开回踩 ¥{_p(buy_low)} 附近也先观望，等均线走平企稳再说。"
        scenario_flat = f"红灯未解除前不新开仓；如果只是围观学习，先盯 ¥{_p(stop_loss)} 支撑是否守得住。"
        scenario_high = f"高开更不能追！宁可错过 10 次涨停，也不高位接盘一次。"
    elif dec["action"] == "SELL":
        scenario_low = f"当前为卖出/走弱信号，不新开仓；已有持仓若跌破 ¥{_p(stop_loss)} 立即离场。"
        scenario_flat = f"当前为卖出/走弱信号，今日不新开仓；已有持仓趁反抽 ¥{_p(buy_high)} 附近注意减仓落袋。"
        scenario_high = f"弱势反抽高开先看已有持仓能否减仓，不追涨新买。"
    elif not allow_new_buy:
        scenario_low = f"当前暂不可新买（{buy_blocked_reason}），仅观察 ¥{_p(buy_low)} 支撑位表现。"
        scenario_flat = f"当前暂不可新买（{buy_blocked_reason}），今日仅围观学习，不超预算或按旧价硬买。"
        scenario_high = f"高开更不追涨；先等预算或行情条件满足后再评估。"
    else:
        scenario_low = f"低开回踩 ¥{_p(buy_low)} 附近且缩量止跌：可按计划轻仓试探；若直接跌破 ¥{_p(stop_loss)} 立刻放弃。"
        scenario_flat = f"平开在 ¥{_p(buy_low)} ~ ¥{_p(buy_high)} 且分时站稳黄线：按纪律买 {suggested_qty} 股，买完立刻挂止损 ¥{_p(stop_loss)}。"
        scenario_high = f"高开超过 +2.5%（高于 ¥{_p(close * 1.025)}）：坚决不追高！等盘中回落到均价线或明日再看。"

    checklist = [
        f"确认 1 手约 ¥{lot_cost:.0f} 在我的预算范围内（{('可买' if not budget_warning else '超预算！')}）",
        f"买入前先接受最坏亏损：跌破 ¥{_p(stop_loss)}（约 -{(close - stop_loss) / max(close, 1e-9) * 100:.1f}%）无条件离场",
        f"浮盈到 ¥{_p(breakeven_trigger)} 以上立刻把止损抬到成本价，到 ¥{_p(take_profit_1)} 可落袋一半",
    ]

    decision_contract = {
        "allow_new_buy": allow_new_buy,
        "allowed_direction": "BUY" if allow_new_buy else (dec["action"] if dec["action"] in ("SELL", "FORBID") else "WAIT"),
        "allowed_qty": suggested_qty if allow_new_buy else 0,
        "max_amount_yuan": round(budget, 2) if allow_new_buy else 0.0,
        "fee_yuan": round(calc_fee(suggested_qty * close, "BUY", is_etf, risk_cfg=cfg), 2) if (allow_new_buy and suggested_qty > 0 and close > 0) else 0.0,
        "blocked_reason": buy_blocked_reason,
        "quote_time": str(ana.get("market_time") or ana.get("last_bar_date") or ""),
        "quote_state": str((ana.get("quote_freshness") or {}).get("state") or ("stale" if explicit_stale else "unknown")),
        "valid_until": f"{datetime.now().strftime('%Y-%m-%d')} 15:00",
    }

    return {
        "plan_date": datetime.now().strftime("%Y-%m-%d"),
        "code": ana["code"],
        "name": ana["name"],
        "is_etf": is_etf,
        "current_price": round(close, prec),
        "buy_low": buy_low,
        "buy_high": buy_high,
        "stop_loss": stop_loss,
        "take_profit_1": take_profit_1,
        "take_profit_2": take_profit_2,
        "breakeven_trigger": breakeven_trigger,
        "budget_yuan": round(budget, 2),
        "lot_cost": lot_cost,
        "affordable_lots": affordable_lots,
        "suggested_qty": suggested_qty,
        "allow_new_buy": allow_new_buy,
        "buy_blocked_reason": buy_blocked_reason,
        "budget_warning": budget_warning,
        "scenario_low": scenario_low,
        "scenario_flat": scenario_flat,
        "scenario_high": scenario_high,
        "checklist": checklist,
        "daily_action": dec["action"],
        "daily_badge": dec["badge"],
        "quote_freshness": ana.get("quote_freshness") or {},
        "decision_contract": decision_contract,
    }


def evaluate_plan_live_status(plan: dict[str, Any], current_price: float) -> dict[str, Any]:
    """根据当前现价实时对照作战计划卡触发状态（严格联动方向与买入许可：H31/H32/H40）。"""
    p = float(current_price or 0.0)
    if p <= 0:
        return {"code": "UNKNOWN", "label": "待获取现价", "pill": "pill-wait"}
    sl = float(plan.get("stop_loss") or 0.0)
    tp1 = float(plan.get("take_profit_1") or 0.0)
    tp2 = float(plan.get("take_profit_2") or 0.0)
    bl = float(plan.get("buy_low") or 0.0)
    bh = float(plan.get("buy_high") or 0.0)
    daily_action = str(plan.get("daily_action") or "").upper()
    if sl > 0 and p <= sl:
        return {"code": "STOP_LOSS", "label": "⛔ 跌破止损·离场", "pill": "pill-forbid"}
    if tp2 > 0 and p >= tp2:
        return {"code": "TP2", "label": "🏆 达第二目标·落袋", "pill": "pill-buy"}
    if tp1 > 0 and p >= tp1:
        return {"code": "TP1", "label": "💰 达小目标·可减半", "pill": "pill-buy"}
    if daily_action == "FORBID":
        return {"code": "FORBID", "label": "🔴 红灯禁买·仅观察", "pill": "pill-forbid"}
    if daily_action == "SELL":
        return {"code": "SELL_ONLY", "label": "🟠 卖出信号·不新买", "pill": "pill-sell"}
    if plan.get("allow_new_buy") is False or (
        float(plan.get("budget_yuan") or 0.0) > 0 and int(plan.get("suggested_qty") or 0) <= 0
    ):
        reason = str(plan.get("buy_blocked_reason") or "预算或条件不足")
        return {"code": "BUDGET_BLOCKED", "label": f"⚠ 暂不可买·{reason[:14]}", "pill": "pill-wait"}
    qf = plan.get("quote_freshness") if isinstance(plan.get("quote_freshness"), dict) else {}
    if qf.get("state") in ("stale", "missing"):
        return {"code": "QUOTE_STALE", "label": "⚠ 行情过期·暂缓执行", "pill": "pill-wait"}
    if bl > 0 and bh > 0 and bl <= p <= bh:
        return {"code": "IN_BUY_ZONE", "label": "🟢 进入买价区间", "pill": "pill-buy"}
    if bh > 0 and p > bh * 1.02:
        return {"code": "TOO_HIGH", "label": "⚠ 偏高·勿追涨", "pill": "pill-sell"}
    return {"code": "WAITING", "label": "🟡 等待触发价位", "pill": "pill-wait"}


def evaluate_holding_coach(
    holding: dict[str, Any],
    ana: dict[str, Any],
    usable_budget: float = 0.0,
    risk_cfg: dict[str, Any] | None = None,
    *,
    budget_known: bool = False,
) -> dict[str, Any]:
    """持仓加仓/减仓/卖出 5 态智能教练（铁律：只赢加、绝不亏补，破止损线无条件走）。"""
    cfg = {**DEFAULT_RISK_CONFIG, **(risk_cfg or {})}
    dec = ana["decision"]
    ind = ana.get("indicators") or {}
    is_etf = bool(holding.get("is_etf") or ana.get("is_etf"))
    prec = 3 if is_etf else 2
    qty = int(holding.get("qty") or 0)
    avg_cost = float(holding.get("avg_cost") or 0.0)
    close = float(dec.get("last_price") or 0)
    if not close > 0:
        raise ValueError("持仓报价无效，无法估算盈亏")
    bias20 = float(dec.get("bias20") or 0.0)
    ma5 = ind["ma5"][-1] if ind.get("ma5") else None
    ma20 = ind["ma20"][-1] if ind.get("ma20") else None
    resist60 = ind.get("resist60")
    vcp_ok = bool((dec.get("vcp") or {}).get("is_vcp"))

    default_sl_pct = float(cfg.get("default_stop_loss_pct", 3.0)) / 100.0
    be_trigger_pct = float(cfg.get("breakeven_trigger_pct", 1.2))
    stored_sl = float(holding.get("stop_loss") or 0.0)
    stop_loss = stored_sl if stored_sl > 0 else round(avg_cost * (1.0 - default_sl_pct), prec)
    peak_price = max(float(holding.get("peak_price") or avg_cost), close, avg_cost)

    buy_amt = holding.get("open_principal", qty * avg_cost)
    buy_fee = holding.get("open_buy_fee", calc_fee(buy_amt, "BUY", is_etf, risk_cfg=cfg))
    mv = qty * close
    sell_fee = calc_fee(mv, "SELL", is_etf, risk_cfg=cfg)
    cost_total = buy_amt + buy_fee
    net_pnl = round(mv - sell_fee - cost_total, 2)
    net_pnl_pct = round(net_pnl / cost_total * 100.0, 2) if cost_total > 0 else 0.0
    be_price = round((cost_total + sell_fee) / qty, prec) if qty > 0 else avg_cost
    roundtrip_fee = round(buy_fee + sell_fee, 2)
    roundtrip_fee_pct = round(roundtrip_fee / buy_amt * 100.0, 2) if buy_amt > 0 else 0.0
    fee_warning = ""
    if roundtrip_fee_pct >= 0.8:
        min_amt_tip = "¥300~¥500" if is_etf else "¥2,000+"
        fee_warning = (
            f"⚠ 小额佣金磨损偏高：本笔约 ¥{buy_amt:.0f}，一买一卖最低手续费 ¥{roundtrip_fee:.2f}"
            f"（占本金 {roundtrip_fee_pct:.2f}%！）。建议下次单笔凑到 {min_amt_tip} 以上，费率更划算。"
        )

    peak_mv = qty * peak_price
    peak_pnl = max(0.0, peak_mv - calc_fee(peak_mv, "SELL", is_etf, risk_cfg=cfg) - cost_total)
    dd_from_peak_pct = round((peak_pnl - max(0.0, net_pnl)) / peak_pnl * 100.0, 1) if peak_pnl > 1.0 else 0.0

    # 关键 4 个参考价
    add_ref_price = round(max(ma20 or close * 0.99, close * 0.992), prec) if close >= avg_cost else round(be_price * 1.01, prec)
    trim_ref_price = round(avg_cost * (1.022 if is_etf else 1.03), prec)
    near_resist = bool(resist60 and close > 0 and close < resist60 and (resist60 - close) / close * 100.0 < 2.8)
    lot_cost = calc_min_lot_cost(close, is_etf, risk_cfg=cfg)
    budget = float(usable_budget if usable_budget is not None else 0.0)
    # H03：已知现金为 0 时绝不默认可加 1 手；仅在未传入已知现金（budget_known=False 且 budget<=0）时维持旧兼容
    if budget_known:
        can_add_lots = int(budget // lot_cost) if (budget > 0 and lot_cost > 0) else 0
    else:
        can_add_lots = int(budget // lot_cost) if (budget > 0 and lot_cost > 0) else (1 if budget <= 0 else 0)
    suggested_add_qty = min(qty, max(100, (can_add_lots // 2 or 1) * 100)) if can_add_lots >= 1 else 0
    suggest_raise_be = bool(net_pnl_pct >= be_trigger_pct and stop_loss < be_price)

    def _p(v: float) -> str:
        return f"{v:.3f}" if is_etf else f"{v:.2f}"

    # 5 态严格优先级裁决
    if (stop_loss > 0 and close <= stop_loss) or (net_pnl_pct <= -2.0 and ma20 is not None and close < ma20 and dec["action"] in ("FORBID", "SELL")):
        action = "STOP_LOSS"
        badge = "🔴 立即止损卖出"
        pill = "pill-forbid"
        headline = f"已跌破保护线（净亏 {net_pnl_pct:.2f}%），不要扛单，认错离场保本金！"
        detail = f"当前价 ¥{_p(close)} 已触及硬止损 ¥{_p(stop_loss)} 或破位走弱。严守纪律：小亏离场永远有机会赚回来。"
    elif net_pnl > 0 and (
        dec["action"] == "SELL"
        or (net_pnl_pct >= 0.8 and ma5 is not None and close < ma5)
        or (peak_pnl >= 5.0 and net_pnl_pct >= 0.8 and dd_from_peak_pct >= 30.0)
        or (net_pnl_pct >= (3.5 if is_etf else 4.5))
    ):
        action = "TAKE_PROFIT"
        badge = "🟢 建议落袋卖出"
        pill = "pill-buy"
        why = (
            "触发日线卖出信号"
            if dec["action"] == "SELL"
            else (
                "已达到赚小钱目标位"
                if net_pnl_pct >= (3.5 if is_etf else 4.5)
                else ("盈利后回撤超 30%" if dd_from_peak_pct >= 30.0 else "盈利后跌破 5 日均线")
            )
        )
        headline = f"已净赚 ¥{net_pnl:.2f}（+{net_pnl_pct:.2f}%），{why}，见好就收！"
        detail = "记住我们的核心原则：赚 1 块钱也是赚，把利润落进口袋最安心。"
    elif net_pnl_pct >= (1.5 if is_etf else 2.0) and qty >= 200 and (bias20 > 3.5 or near_resist):
        action = "TRIM_HALF"
        badge = "🟠 建议减仓一半"
        pill = "pill-sell"
        half_qty = (qty // 200) * 100
        headline = f"已浮盈 +{net_pnl_pct:.2f}%，但位置偏高/接近压力位，先卖 {half_qty} 股锁住利润！"
        detail = f"卖出一半后，把剩下仓位的止损抬到保本价 ¥{_p(be_price)}，进可攻退可守。"
    elif (
        net_pnl_pct >= 1.0
        and dec["action"] not in ("FORBID", "SELL")
        and (ma20 is None or close >= ma20)
        and (bias20 <= 3.0 or vcp_ok or dec["action"] == "BUY")
        and suggested_add_qty >= 100
    ):
        action = "ADD_POSITION"
        badge = "🔵 可顺势加仓"
        pill = "pill-add"
        headline = f"底仓已浮盈 +{net_pnl_pct:.2f}% 且位置不贵，符合「只赢加」原则！"
        detail = (
            f"参考在 ¥{_p(add_ref_price)} 附近顺势小加 {suggested_add_qty} 股（约 ¥{suggested_add_qty * close:.0f}）；"
            f"加仓后务必把整体止损抬到保本价 ¥{_p(be_price)}！"
        )
    else:
        action = "HOLD"
        badge = "🟡 安心持有"
        pill = "pill-wait"
        if net_pnl < 0:
            headline = f"浮亏 {net_pnl_pct:.2f}%（未破止损 ¥{_p(stop_loss)}），严禁亏钱补仓摊平！"
            detail = "记住铁律：亏损的票只设止损、绝不加仓越套越深。"
        elif suggest_raise_be:
            headline = f"已浮盈 +{net_pnl_pct:.2f}%，建议先点「🛡 抬保本」锁死不亏！"
            detail = f"把止损线从 ¥{_p(stop_loss)} 抬到保本价 ¥{_p(be_price)}，后面再怎么震荡都不会倒亏。"
        elif budget_known and budget < lot_cost and net_pnl_pct >= 1.0:
            headline = f"趋势正常（净盈亏 {net_pnl:+.2f} 元 / {net_pnl_pct:+.2f}%），但可用现金不足买 1 手，暂不加仓。"
            detail = f"当前可用现金 ¥{budget:.2f}，买 1 手约需 ¥{lot_cost:.2f}，继续守好止损线 ¥{_p(stop_loss)}。"
        else:
            headline = f"趋势正常（净盈亏 {net_pnl:+.2f} 元 / {net_pnl_pct:+.2f}%），守住止损线不动手。"
            detail = f"跌破 ¥{_p(stop_loss)} 走人，涨到 ¥{_p(trim_ref_price)} 以上再考虑减仓或落袋。"

    return {
        "coach_action": action,
        "coach_badge": badge,
        "coach_pill": pill,
        "coach_headline": headline,
        "coach_detail": detail,
        "last_price": round(close, prec),
        "market_value": round(mv, 2),
        "net_pnl": net_pnl,
        "net_pnl_pct": net_pnl_pct,
        "breakeven_price": be_price,
        "stop_loss": round(stop_loss, prec),
        "add_ref_price": add_ref_price,
        "trim_ref_price": trim_ref_price,
        "peak_price": round(peak_price, prec),
        "drawdown_from_peak_pct": dd_from_peak_pct,
        "suggest_raise_be": suggest_raise_be,
        "suggested_add_qty": suggested_add_qty,
        "roundtrip_fee": roundtrip_fee,
        "roundtrip_fee_pct": roundtrip_fee_pct,
        "fee_warning": fee_warning,
        "daily_badge": dec["badge"],
    }
