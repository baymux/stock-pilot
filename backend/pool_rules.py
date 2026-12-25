"""按原表行号整理的研究规则。重复正文共用一票，文本不作为指令执行。"""
import math
import re
from datetime import date

GROUPS = [
    ("value", "价值与财务", [1, 16, 32, 33, 43, 45],
     "剔除风险股，初筛 0 < PE(TTM) ≤ 30。复核三年扣非盈利、平均 ROE ≥ 10%、两年营收增长及三年经营现金流与净利润之比 ≥ 0.8。缺少报表只列初筛。"),
    ("trend", "中线趋势", [8, 18, 23, 39, 42],
     "找现价站上 20 日线、20 日线不低于 60 日线、偏离不超过 3.5% 的标的。说明流动性、趋势失效条件和量能缺口。"),
    ("pullback", "回踩与低吸", [9, 28, 49, 50],
     "找站稳 20 日线且距 5 日线不超过 1.5% 的回踩，区分缩量整理和放量破位。主线、资金和圆弧底证据要分别核验。"),
    ("speed", "短线突破", [2, 25, 26, 31, 35, 36, 37, 41],
     "只看五日涨幅 0 至 20%、5 日线不低于 10 日线且 10 日线不低于 20 日线、有放量或突破信号的股票。核对减持、解禁和监管风险。"),
    ("open", "早盘量价", [11, 22],
     "只比较上午连续竞价的同刻成交量。量比至少 1、当日涨幅 0 至 4% 才列观察。若缺同刻基线，标明缺口，不能用整日量代替。"),
    ("flow", "资金与筹码", [21],
     "区分资金净流入与价格背离。仅有新鲜的正净额且价格未下跌才算命中。无逐笔和持股资料时不推断机构身份。"),
    ("theme", "板块主线", [27, 47, 51, 52],
     "核对同概念涨停数量、行业表现、个股相对强弱及产业链瓶颈。以同概念超 10 只涨停或板块分达到 65 为线索，标记拥挤风险。"),
    ("news", "政策与事件", [4, 7, 29, 48, 53],
     "只采纳带明确正向关联的新闻线索，列出事件、传导环节和待核原文。区分已落地政策、预期与利空，不能仅凭标题形成买单。"),
    ("structure", "缠论与形态", [34],
     "区分近期缠论买点与波动收缩形态，回查中枢和背驰。形态成立只表示需要复核，缺分时验证时不推断突破。"),
    ("etf", "ETF 与跨境风险", [24],
     "对 ETF 单独排序，轮动分至少 65 且五日动量非负才入围。跨境品种另核溢价、汇率、海外开市及交易制度，未确认不得假定可日内回转。"),
    ("market", "大盘与复盘", [3, 10, 13, 17, 30, 44],
     "结合市场阶段、涨跌广度与风险信号，找收盘强于 20 日线、当日未下跌的标的。列出错失买点和下一交易日复核条件。"),
    ("multi", "多维综合", [5, 6, 12, 14, 15, 19, 20, 38, 40, 46],
     "交叉核对技术、估值、量能、题材、流动性和风险。原策略至少三项达到 70 分且趋势通过才记共振。列出冲突和缺失，禁止承诺收益。"),
]
DUPLICATES = {7: 4, 19: 12, 23: 8, 26: 25, 37: 25, 43: 32, 44: 17, 50: 28}
LABELS = {k: label for k, label, _, _ in GROUPS}
LEGACY = dict(ashare_steady="A 股精选", etf_rotation="ETF 轮动", short="短线动量",
              mid="中线波段", sequoia="放量强势", news="新闻利好", long="长线配置")


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _reported(value):
    raw = str(value).split("|", 1)[0].strip().replace(",", "")
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(万亿|亿|万)?[元%]?", raw)
    if match:
        n = float(match[1]) * {None: 1, "万": 1e4, "亿": 1e8, "万亿": 1e12}[match[2]]
        return n if number(n) else None


def fundamentals(row):
    """只接受具有明确日期的滚动市盈率和连续三年年报，拒绝动态 PE。"""
    basis = next((m for k in row if (m := re.fullmatch(
        r"净资产收益率ROE\(加权\)\[(\d{4})-12-31至(\d{4})-12-31\] 均值", k))), None)
    valuation = next((m for k in row if (m := re.fullmatch(r"PETTM\{(\d{4}-\d{2}-\d{2})\}", k))), None)
    if not basis or not valuation:
        return None
    try:
        day = date.fromisoformat(valuation[1])
    except ValueError:
        return None
    start, end = int(basis[1]), int(basis[2])
    if end-start != 2 or not 1 <= day.year-end <= 2:
        return None
    def annual(key, years=3):
        return [_reported(row.get(f"{key}{{{year}-12-31}}")) for year in range(end-years+1, end+1)]
    pe, roe = _reported(row[valuation[0]]), _reported(row[basis[0]])
    growth = annual("营业收入同比增长率(%)", 2)
    profit = annual("NETPROFIT")
    cash = annual("NETOPERATECASHFLOW")
    recurring = annual("DEDUCT_NETPROFIT")
    if None in [pe, roe, *growth, *profit, *cash, *recurring]:
        return None
    ratio = sum(cash)/sum(profit) if sum(profit)>0 else 0
    if not number(ratio):
        return None
    return dict(day=day.isoformat(), years=f"{start}–{end}", pe=pe, roe=roe,
                growth=min(growth), ratio=ratio, passed=0 < pe <= 30 and roe >= 10 and
                min(recurring)>0 and min(growth)>0 and ratio>=.8)


def evaluate(row, mode, radar, at):
    """返回实际证据与未核验项。缺少一个维度不会放大其他维度。"""
    hits, gaps = {}, {}
    p = row["last_price"]
    ind = row.get("indicators", {})
    m5, m10, m20, m60 = (ind.get(k) for k in ("ma5", "ma10", "ma20", "ma60"))
    pct, five = row.get("last_pct"), row.get("pct_5d")
    scores = row.get("component_scores", {})
    def check(key, values, predicate, reason, missing):
        if not all(number(v) for v in values):
            gaps[key] = missing
        elif predicate():
            hits[key] = reason()
    if not row["is_etf"]:
        pe = row.get("pe_ttm")
        facts = row.get("fundamentals")
        if facts and facts["day"] == row.get("last_bar_date"):
            if facts["passed"]:
                hits["value"] = (f"东财 {facts['years']} 年扣非均盈利，平均 ROE {facts['roe']:.2f}%，"
                                 f"近两年营收最低增速 {facts['growth']:.2f}%，经营现金流/净利润 "
                                 f"{facts['ratio']:.2f}，滚动市盈率 {facts['pe']:.2f}")
        else:
            check("value", [pe], lambda: 0 < pe <= 30, lambda: f"PE {pe:.2f}，三年财务待核", "缺 PE 与财报")
        check("speed", [m5,m10,m20,five], lambda: m5 >= m10 >= m20 and 0 <= five <= 20 and
              (row.get("ma_volume") or row.get("turtle_yang")), lambda: f"均线多头，五日 {five:+.2f}%", "缺均线或五日涨幅")
    else:
        score = scores.get("etf_rotation")
        check("etf",[score,five],lambda: score >= 65 and five >= 0,
              lambda: f"轮动 {score} 分，跨境属性及溢价待核", "缺轮动或五日动量")
    check("trend",[m20,m60],lambda: 0 < m60 <= m20 <= p <= m20*1.035,
          lambda: f"20 日线 {m20:.3f} 高于或等于 60 日线 {m60:.3f}", "缺中期均线")
    check("pullback",[m5,m20],lambda: m5 > 0 and p >= m20 and abs(p/m5-1) <= .015,
          lambda: f"距 5 日线 {(p/m5-1)*100:+.2f}%", "缺 5 或 20 日线")
    if "09:30" <= at[11:16] < "11:30" and row.get("quote_freshness",{}).get("state")=="live":
        ratio = (row.get("same_clock") or {}).get("ratio")
        check("open",[ratio,pct],lambda: ratio >= 1 and 0 <= pct <= 4,
              lambda: f"同刻量比 {ratio:.2f}，涨幅 {pct:+.2f}%", "缺同刻量样本")
    else:
        gaps["open"] = "仅在早盘有效"
    flow = radar.get("flow")
    check("flow",[flow,pct],lambda: flow>0 and pct>=0, lambda: f"分时净流入 {flow:,.0f} 元", "缺新鲜净额")
    count = radar.get("count")
    sector = next((x.get("value") for x in radar.get("parts",[]) if x.get("name")=="板块"),None)
    if number(count) and count > 10:
        hits["theme"] = f"同概念 {count} 只涨停，留意拥挤"
    elif number(sector) and sector >= 65:
        hits["theme"] = f"板块分 {sector:.1f}"
    elif not number(sector):
        gaps["theme"] = "缺板块广度"
    if row.get("news_positive") and row.get("news_summary"):
        hits["news"] = row["news_summary"][:72]+"（原文待核）"
    elif not row.get("news_summary"):
        gaps["news"] = "无关联消息"
    if row.get("is_vcp") or row.get("chan_buy"):
        hits["structure"] = "近期缠论买点" if row.get("chan_buy") else "波动收缩，待突破"
    if at[11:16]>="15:00":
        check("market",[pct,m20],lambda: pct>=0 and p>=m20,lambda: "收盘站稳 20 日线", "缺收盘资料")
    else:
        gaps["market"]="收盘后复核"
    votes=sum(number(v) and v>=70 for v in scores.values())
    if votes>=3 and row.get("dimensions",{}).get("trend",{}).get("status")=="pass":
        hits["multi"]=f"{votes} 项原策略达到 70 分"
    risk=list(row.get("veto_reasons") or [])+list(row.get("opposing_reasons") or [])
    if radar.get("event") or radar.get("conflict"):
        risk.insert(0,"公告风险或分时意见冲突")
    if mode=="defense":
        risk.append("大盘防守，双池模拟仅考虑防守型 ETF")
    blocked=bool(row.get("hard_veto") or row.get("suspended") or row.get("limit_up") or row.get("limit_down")
                 or row["action"] in ("FORBID","SELL") or radar.get("event") or radar.get("conflict")
                 or "ST" in row["name"].upper() or "退" in row["name"])
    custom=[x["rule_name"] for x in row.get("custom_rule_matches",[]) if x.get("matched")]
    return dict(hits=hits,gaps=gaps,risk=list(dict.fromkeys(risk)),blocked=blocked,custom=custom,
                base=row["score"],components=scores)
