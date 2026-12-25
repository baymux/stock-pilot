# -*- coding: utf-8 -*-
from __future__ import annotations

"""新闻产业链传导映射与关联行业/股票/ETF 推荐引擎（18 个 A 股主流行业）。"""

from typing import Any

INDUSTRY_KNOWLEDGE: list[dict[str, Any]] = [
    {
        "sector": "半导体",
        "keywords": ["半导体", "芯片", "光刻机", "阿斯麦", "DUV", "EUV", "晶圆", "存储", "封测", "中芯", "国产替代", "集成电路"],
        "why_positive": "晶圆扩产或国产替代提速，直接利好芯片制造、设备与封测订单预期。",
        "why_negative": "出口管制或下游砍单会压制半导体业绩与估值。",
        "etf": {"code": "512480", "name": "半导体ETF"},
        "stocks": [
            {"code": "688981", "name": "中芯国际"},
            {"code": "002371", "name": "北方华创"},
            {"code": "603986", "name": "兆易创新"},
        ],
    },
    {
        "sector": "AI算力",
        "keywords": ["人工智能", "AI", "算力", "大模型", "GPU", "英伟达", "服务器", "数据中心", "智算"],
        "why_positive": "大模型应用与资本开支扩张，直接拉动算力芯片、服务器与数据中心需求。",
        "why_negative": "算力投资放缓或海外限制升级会影响产业链预期。",
        "etf": {"code": "515070", "name": "人工智能ETF"},
        "stocks": [
            {"code": "601138", "name": "工业富联"},
            {"code": "000977", "name": "浪潮信息"},
            {"code": "688256", "name": "寒武纪"},
        ],
    },
    {
        "sector": "通信光模块",
        "keywords": ["光模块", "CPO", "通信", "5G", "6G", "PCB", "算力网络", "交换机", "高速光"],
        "why_positive": "数据中心带宽升级会拉动高速光模块与核心通信设备出货。",
        "why_negative": "估值过高或海外云厂资本开支不及预期时易引发回调。",
        "etf": {"code": "515880", "name": "通信ETF"},
        "stocks": [
            {"code": "300308", "name": "中际旭创"},
            {"code": "300502", "name": "新易盛"},
            {"code": "600941", "name": "中国移动"},
        ],
    },
    {
        "sector": "白酒消费",
        "keywords": ["白酒", "茅台", "五粮液", "消费", "食品饮料", "促消费", "零售", "零食", "啤酒", "家电", "以旧换新"],
        "why_positive": "促消费政策或节假日动销改善，有助于白酒与大众消费龙头修复业绩预期。",
        "why_negative": "终端价格下跌或消费需求偏弱会压制酒企与零售估值。",
        "etf": {"code": "159928", "name": "消费ETF"},
        "stocks": [
            {"code": "600519", "name": "贵州茅台"},
            {"code": "000858", "name": "五粮液"},
            {"code": "600887", "name": "伊利股份"},
        ],
    },
    {
        "sector": "新能源锂电",
        "keywords": ["新能源", "锂电", "电池", "储能", "光伏", "硅料", "风电", "碳酸锂", "宁德", "固态电池"],
        "why_positive": "储能装机超预期或行业供给侧改善，有利于电池、逆变器与龙头组件盈利修复。",
        "why_negative": "产能过剩或价格战持续会压低行业毛利率。",
        "etf": {"code": "516160", "name": "新能源ETF"},
        "stocks": [
            {"code": "300750", "name": "宁德时代"},
            {"code": "300274", "name": "阳光电源"},
            {"code": "601012", "name": "隆基绿能"},
        ],
    },
    {
        "sector": "汽车智驾",
        "keywords": ["汽车", "电动车", "新能源车", "智能驾驶", "自动驾驶", "无人驾驶", "比亚迪", "华为汽车", "乘用车"],
        "why_positive": "新车销量向好或智驾渗透率提升，直接拉动整车与智能零部件企业景气。",
        "why_negative": "行业价格战加剧或关税壁垒上升会压缩车企利润。",
        "etf": {"code": "516110", "name": "汽车ETF"},
        "stocks": [
            {"code": "002594", "name": "比亚迪"},
            {"code": "601127", "name": "赛力斯"},
            {"code": "600104", "name": "上汽集团"},
        ],
    },
    {
        "sector": "医药医疗",
        "keywords": ["医药", "创新药", "临床", "医保", "医疗", "疫苗", "CXO", "药监局", "中药", "生物医药"],
        "why_positive": "临床突破、出海授权或医保支持创新药，有助于医药龙头估值与业绩双击。",
        "why_negative": "集采大幅降价或临床失败会显著打击相关药企。",
        "etf": {"code": "512010", "name": "医药ETF"},
        "stocks": [
            {"code": "600276", "name": "恒瑞医药"},
            {"code": "300760", "name": "迈瑞医疗"},
            {"code": "603259", "name": "药明康德"},
        ],
    },
    {
        "sector": "银行红利",
        "keywords": ["银行", "红利", "高股息", "分红", "降准", "降息", "LPR", "流动性", "国有大行", "央企", "中特估"],
        "why_positive": "低利率环境或高分红政策强化，资金偏好稳健高股息的银行与红利资产。",
        "why_negative": "净息差收窄或宏观信贷需求走弱会短期压制银行股价。",
        "etf": {"code": "510880", "name": "红利ETF"},
        "stocks": [
            {"code": "600036", "name": "招商银行"},
            {"code": "601398", "name": "工商银行"},
            {"code": "601088", "name": "中国神华"},
        ],
    },
    {
        "sector": "券商金融",
        "keywords": ["券商", "证券", "资本市场", "并购重组", "IPO", "成交额", "保险", "险资", "两融", "牛市", "证监会"],
        "why_positive": "市场活跃度提升或资本市场改革落地，券商经纪/两融与保险投资端直接受益。",
        "why_negative": "成交萎缩或监管趋严会令券商弹性明显回落。",
        "etf": {"code": "512880", "name": "证券ETF"},
        "stocks": [
            {"code": "300059", "name": "东方财富"},
            {"code": "600030", "name": "中信证券"},
            {"code": "601318", "name": "中国平安"},
        ],
    },
    {
        "sector": "地产基建",
        "keywords": ["房地产", "楼市", "房价", "地产", "房贷", "住房", "基建", "建材", "城投", "房产"],
        "why_positive": "松绑限购、降房贷利率或支持收储政策，直接改善地产与链条估值。",
        "why_negative": "销售数据继续探底会压制地产开发与上下游信心。",
        "etf": {"code": "512200", "name": "房地产ETF"},
        "stocks": [
            {"code": "000002", "name": "万科A"},
            {"code": "600048", "name": "保利发展"},
            {"code": "600585", "name": "海螺水泥"},
        ],
    },
    {
        "sector": "黄金有色",
        "keywords": ["黄金", "金价", "白银", "铜价", "有色", "美联储", "美元", "降息", "加息", "贵金属", "铝"],
        "why_positive": "降息预期、避险情绪或大宗商品涨价，直接增厚黄金与铜铝资源企业利润。",
        "why_negative": "美联储鹰派加息推高美元与美债收益率，通常压制金价与有色金属。",
        "etf": {"code": "518880", "name": "黄金ETF"},
        "stocks": [
            {"code": "601899", "name": "紫金矿业"},
            {"code": "600547", "name": "山东黄金"},
            {"code": "603993", "name": "洛阳钼业"},
        ],
    },
    {
        "sector": "稀土磁材",
        "keywords": ["稀土", "永磁", "磁材", "出口管制", "小金属"],
        "why_positive": "供给配额收紧或战略资源管制消息，容易推升稀土价格与板块情绪。",
        "why_negative": "下游需求低迷或配额超预期增加会限制稀土涨价空间。",
        "etf": {"code": "516780", "name": "稀土ETF"},
        "stocks": [
            {"code": "600111", "name": "北方稀土"},
            {"code": "000831", "name": "中国稀土"},
            {"code": "300748", "name": "金力永磁"},
        ],
    },
    {
        "sector": "石油煤炭",
        "keywords": ["原油", "石油", "油价", "OPEC", "煤炭", "天然气", "动力煤", "能源"],
        "why_positive": "油气减产或能源供给偏紧支撑价格中枢，利好高现金流资源股。",
        "why_negative": "原油大跌或旺季不旺会拉低石油与煤炭盈利预期。",
        "etf": {"code": "515220", "name": "煤炭ETF"},
        "stocks": [
            {"code": "600938", "name": "中国海油"},
            {"code": "601857", "name": "中国石油"},
            {"code": "601225", "name": "陕西煤业"},
        ],
    },
    {
        "sector": "军工航空",
        "keywords": ["军工", "国防", "航天", "导弹", "无人机", "战机", "舰船", "卫星", "航空", "大飞机"],
        "why_positive": "订单落地、国防预算增长或地缘关注升温，驱动军工板块主题活跃。",
        "why_negative": "短期事件情绪退潮后军工股波动较大，不宜追高。",
        "etf": {"code": "512660", "name": "军工ETF"},
        "stocks": [
            {"code": "600760", "name": "中航沈飞"},
            {"code": "600893", "name": "航发动力"},
            {"code": "600150", "name": "中国船舶"},
        ],
    },
    {
        "sector": "电力公用",
        "keywords": ["电力", "电网", "特高压", "核电", "水电", "火电", "绿电", "用电量", "电价"],
        "why_positive": "算力用电需求上升及电网投资加码，利好稳健公用电力与设备龙头。",
        "why_negative": "燃料成本反弹或电价下调可能挤压火电利润。",
        "etf": {"code": "159611", "name": "电力ETF"},
        "stocks": [
            {"code": "600900", "name": "长江电力"},
            {"code": "601985", "name": "中国核电"},
            {"code": "600406", "name": "国电南瑞"},
        ],
    },
    {
        "sector": "机器人",
        "keywords": ["机器人", "人形机器人", "具身智能", "特斯拉", "减速器", "丝杠", "伺服"],
        "why_positive": "头部厂商量产进展与政策支持，易刺激机器人核心零部件主题走强。",
        "why_negative": "多为预期驱动，量产节奏推迟时回撤较快。",
        "etf": {"code": "562500", "name": "机器人ETF"},
        "stocks": [
            {"code": "002050", "name": "三花智控"},
            {"code": "601689", "name": "拓普集团"},
            {"code": "300124", "name": "汇川技术"},
        ],
    },
    {
        "sector": "低空经济",
        "keywords": ["低空经济", "飞行汽车", "eVTOL", "通航", "低空"],
        "why_positive": "空域改革或商业化试点获批，带动低空制造与空管概念关注。",
        "why_negative": "早期产业兑现周期长，情绪炒作过后谨防站岗。",
        "etf": {"code": "159206", "name": "低空经济ETF"},
        "stocks": [
            {"code": "002085", "name": "万丰奥威"},
            {"code": "000099", "name": "中信海直"},
            {"code": "300696", "name": "爱乐达"},
        ],
    },
    {
        "sector": "旅游航空",
        "keywords": ["旅游", "免税", "酒店", "机票", "民航", "出行", "春节", "假期", "机场"],
        "why_positive": "假期出行数据超预期或免税消费回暖，直接改善航司、机场与旅游企业盈利。",
        "why_negative": "油价大涨或出行需求转淡会压制航空旅游板块。",
        "etf": {"code": "562510", "name": "旅游ETF"},
        "stocks": [
            {"code": "601888", "name": "中国中免"},
            {"code": "601111", "name": "中国国航"},
            {"code": "600009", "name": "上海机场"},
        ],
    },
]


def analyze_news_item(item: dict[str, Any]) -> dict[str, Any]:
    """为单条财经快讯解析利好/利空行业、传导理由与关联股票/ETF。"""
    title = str(item.get("title") or "")
    summary = str(item.get("summary") or "")
    text = f"{title} {summary}"
    sentiment = str(item.get("sentiment") or "neutral")

    scored: list[tuple[int, dict[str, Any], list[str]]] = []
    for ind in INDUSTRY_KNOWLEDGE:
        hits = [kw for kw in ind["keywords"] if kw in text]
        if hits:
            scored.append((len(hits), ind, hits[:3]))

    scored.sort(key=lambda x: x[0], reverse=True)
    impacts: list[dict[str, Any]] = []
    for _, ind, hits in scored[:2]:
        if sentiment == "negative":
            direction = "利空"
            why = ind["why_negative"]
        elif sentiment == "positive":
            direction = "利好"
            why = ind["why_positive"]
        else:
            direction = "关注"
            why = f"涉及「{'、'.join(hits)}」动态，{ind['why_positive']}"

        candidates: list[dict[str, Any]] = []
        etf = ind.get("etf")
        if etf:
            candidates.append(
                {
                    "code": etf["code"],
                    "name": etf["name"],
                    "is_etf": True,
                    "role": "行业ETF",
                }
            )
        for st in ind.get("stocks") or []:
            candidates.append(
                {
                    "code": st["code"],
                    "name": st["name"],
                    "is_etf": False,
                    "role": "龙头股",
                }
            )

        impacts.append(
            {
                "sector": ind["sector"],
                "direction": direction,
                "keywords": hits,
                "why": why,
                "candidates": candidates,
            }
        )

    return {**item, "impacts": impacts}


def aggregate_news_opportunities(news_items: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总当前快讯流里的热点利好行业与关联股票/ETF 得分表。"""
    sector_scores: dict[str, dict[str, Any]] = {}
    code_boost: dict[str, dict[str, Any]] = {}

    for item in news_items:
        for imp in item.get("impacts") or []:
            sec = imp["sector"]
            direction = imp["direction"]
            weight = 2 if direction == "利好" else (-2 if direction == "利空" else 1)
            entry = sector_scores.setdefault(
                sec,
                {"sector": sec, "score": 0, "positive_cnt": 0, "negative_cnt": 0, "titles": [], "why": imp["why"]},
            )
            entry["score"] += weight
            if direction == "利好":
                entry["positive_cnt"] += 1
            elif direction == "利空":
                entry["negative_cnt"] += 1
            t = str(item.get("title") or "")
            if t and t not in entry["titles"] and len(entry["titles"]) < 2:
                entry["titles"].append(t)

            for cand in imp.get("candidates") or []:
                c = cand["code"]
                cb = code_boost.setdefault(
                    c,
                    {
                        "code": c,
                        "name": cand["name"],
                        "is_etf": bool(cand["is_etf"]),
                        "sector": sec,
                        "score": 0,
                        "direction": direction,
                        "news_title": t,
                        "news_at": str(item.get("time") or ""),
                        "news_source": str(item.get("source_label") or ""),
                        "news_why": imp["why"],
                    },
                )
                cb["score"] += weight
                if weight > 0 and cb["news_title"] == "":
                    cb["news_title"] = t
                    cb["news_at"] = str(item.get("time") or "")
                    cb["news_source"] = str(item.get("source_label") or "")

    ranked_sectors = sorted(sector_scores.values(), key=lambda x: x["score"], reverse=True)
    return {
        "sectors": ranked_sectors,
        "code_boost": code_boost,
    }
