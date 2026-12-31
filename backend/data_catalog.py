# -*- coding: utf-8 -*-
from __future__ import annotations

"""系统数据目录与更新频次清单（纯 Python 3.9 标准库）。

集中声明 Stock Pilot 当前使用到的全部数据项、本地 /api 接口、上游数据源与 URL、
备援链、缓存 TTL、更新频次与鉴权要求，并附带脱敏后的实时健康状态与 SQLite 体积统计。
"""

from pathlib import Path
from typing import Any

from . import calendar_cn as cal, market
from .config import DATA_DIR
from .db import Database

CATEGORIES: list[dict[str, str]] = [
    {"key": "quote", "label": "实时行情与 K 线"},
    {"key": "emotion", "label": "短线连板与题材"},
    {"key": "flow", "label": "资金流、龙虎榜与 ETF"},
    {"key": "news", "label": "热门、公告与政策快讯"},
    {"key": "fundamental", "label": "个股基本面与财务"},
    {"key": "optional_ai", "label": "选填增强与 AI 服务"},
]

CATALOG_ITEMS: list[dict[str, Any]] = [
    # ---------- 1. 实时行情与 K 线 ----------
    {
        "id": "index_intraday",
        "category": "quote",
        "name": "核心指数实时与分时",
        "desc": "上证指数、深证成指、创业板指、沪深300 等实时点位、涨跌幅与当日分时曲线。",
        "modules": ["概览", "行情总览", "短线连板"],
        "local_apis": [{"method": "GET", "path": "/api/radar/indices"}],
        "primary_source": "腾讯行情",
        "fallback_sources": ["东方财富"],
        "upstream_urls": [
            "https://ifzq.gtimg.cn/appstock/app/minute/query?code=...",
            "https://push2.eastmoney.com/api/qt/ulist.np/get",
        ],
        "update_trigger": "按需触发（无后台轮询）",
        "update_freq": "盘中 30 秒缓存 / 休市 5 分钟",
        "cache_ttl_sec": 30,
        "storage": "内存 + SQLite 缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "realtime_quote",
    },
    {
        "id": "watchlist_quotes",
        "category": "quote",
        "name": "自选股批量实时报价",
        "desc": "我的自选列表代码持久化管理及批量最新价、涨跌幅、报价时间戳与新鲜度判定。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/desk"},
            {"method": "GET", "path": "/api/desk/quotes"},
            {"method": "GET", "path": "/api/watchlist"},
            {"method": "POST", "path": "/api/watchlist"},
            {"method": "POST", "path": "/api/watchlist/reset-defaults"},
        ],
        "primary_source": "腾讯行情",
        "fallback_sources": ["东方财富"],
        "upstream_urls": [
            "https://qt.gtimg.cn/q=...",
            "https://push2.eastmoney.com/api/qt/ulist.np/get",
        ],
        "update_trigger": "进入自选或手动点击刷新",
        "update_freq": "盘中 8 秒防抖 / 休市 60 秒",
        "cache_ttl_sec": 8,
        "storage": "SQLite 自选表 + 实时报价",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "realtime_quote",
    },
    {
        "id": "stock_kline",
        "category": "quote",
        "name": "个股 / ETF 多周期 K 线与指标",
        "desc": "日 K / 周 K / 60 分 / 30 分 / 15 分 / 5 分等前复权 OHLCV 行情，本地实时计算 MA、MACD、BOLL、SuperTrend 与缠论结构。",
        "modules": ["行情总览", "趋势题材"],
        "local_apis": [{"method": "GET", "path": "/api/analyze/<code>"}],
        "primary_source": "东方财富 / 腾讯行情",
        "fallback_sources": ["同花顺（未复权备援）"],
        "upstream_urls": [
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            "https://ifzq.gtimg.cn/appstock/app/newfqkline/get",
            "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
            "https://d.10jqka.com.cn/v6/line/hs_<code>/01/last.js",
        ],
        "update_trigger": "切换标的或周期时按需拉取",
        "update_freq": "盘中短缓存 / 休市复用缓存",
        "cache_ttl_sec": 30,
        "storage": "SQLite K 线缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "daily_kline",
    },
    {
        "id": "stock_intraday",
        "category": "quote",
        "name": "个股分时走势与均价线",
        "desc": "单只 A 股或 ETF 的分钟级成交价、均价线、成交量与涨跌幅序列。",
        "modules": ["行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/intraday/<code>"}],
        "primary_source": "东方财富",
        "fallback_sources": ["腾讯分钟线"],
        "upstream_urls": [
            "https://push2.eastmoney.com/api/qt/stock/trends2/get",
            "https://ifzq.gtimg.cn/appstock/app/minute/query?code=...",
        ],
        "update_trigger": "查看分时图时按需拉取",
        "update_freq": "缓存 30 秒",
        "cache_ttl_sec": 30,
        "storage": "SQLite 本地缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "realtime_quote",
    },
    {
        "id": "stock_ticks",
        "category": "quote",
        "name": "个股 / ETF 五档盘口与分时逐笔明细",
        "desc": "单只 A 股或 ETF 的腾讯实时五档盘口（买卖五档/委比/内外盘/换手/量比）及最新逐笔成交流水（主动买卖占比与大单净流向）。",
        "modules": ["行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/ticks/<code>"}],
        "primary_source": "东方财富",
        "fallback_sources": ["腾讯逐笔", "腾讯五档盘口"],
        "upstream_urls": [
            "https://push2.eastmoney.com/api/qt/stock/details/get",
            "https://stock.gtimg.cn/data/index.php?appn=detail&action=timeline",
            "https://stock.gtimg.cn/data/index.php?appn=detail&action=data",
            "https://qt.gtimg.cn/q=...",
        ],
        "update_trigger": "切换自选标的或点击刷新逐笔（无后台轮询）",
        "update_freq": "盘中 10 秒 / 休市 5 分钟",
        "cache_ttl_sec": 10,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "stock_ticks",
    },
    {
        "id": "symbol_search_snapshot",
        "category": "quote",
        "name": "代码搜索、停复牌与全市场分页",
        "desc": "按代码/名称模糊检索 A 股与 ETF，查询交易所当日停复牌公告及全市场行情分页快照。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/search"},
            {"method": "GET", "path": "/api/market/suspensions"},
            {"method": "GET", "path": "/api/market/page"},
        ],
        "primary_source": "东方财富 / 沪深交易所",
        "fallback_sources": ["腾讯行情"],
        "upstream_urls": [
            "https://searchapi.eastmoney.com/api/suggest/get",
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            "https://push2.eastmoney.com/api/qt/clist/get",
            "https://www.szse.cn/api/report/ShowReport",
        ],
        "update_trigger": "输入搜索或翻页时按需触发",
        "update_freq": "盘中 3 分钟 / 休市 2 小时",
        "cache_ttl_sec": 180,
        "storage": "SQLite 快照缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "market_snapshot",
    },

    # ---------- 2. 短线连板与题材 ----------
    {
        "id": "limit_up_radar",
        "category": "emotion",
        "name": "涨停池、连板梯队与情绪统计",
        "desc": "当日与历史涨停板明细、连板高度梯队、炸板率、晋级率、概念/行业涨停聚集排行。",
        "modules": ["短线连板", "行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/radar"},
            {"method": "GET", "path": "/api/radar/history"},
            {"method": "GET", "path": "/api/radar/stock"},
        ],
        "primary_source": "同花顺",
        "fallback_sources": ["财联社", "东方财富"],
        "upstream_urls": [
            "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool",
            "https://x-quote.cls.cn/quote/index/up_down_analysis",
            "https://push2ex.eastmoney.com/getTopicZTPool",
        ],
        "update_trigger": "打开页面或手动点击刷新",
        "update_freq": "交易时段按需 / 历史日归档",
        "cache_ttl_sec": 60,
        "storage": "SQLite 状态归档",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "realtime_quote",
    },
    {
        "id": "theme_radar",
        "category": "emotion",
        "name": "趋势题材雷达与主线梯队",
        "desc": "融合行业资金、热点概念与涨停池计算题材热度评分、1 日/5 日排序、主线个股梯队及等权参考指数 K 线。",
        "modules": ["趋势题材"],
        "local_apis": [
            {"method": "GET", "path": "/api/themes/radar"},
            {"method": "GET", "path": "/api/themes/detail"},
            {"method": "GET", "path": "/api/themes/kline"},
        ],
        "primary_source": "本地融合（东财 / 同花顺 / 腾讯）",
        "fallback_sources": ["SQLite 历史快照"],
        "upstream_urls": [
            "https://data.eastmoney.com/dataapi/bkzj/getbkzj",
            "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool",
            "https://ifzq.gtimg.cn/appstock/app/newfqkline/get",
        ],
        "update_trigger": "打开趋势题材页按需聚合",
        "update_freq": "榜单 2 分钟 / 详情 5 分钟 / K线 3 分钟",
        "cache_ttl_sec": 120,
        "storage": "内存 + SQLite 快照",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "hub_overview",
        "category": "emotion",
        "name": "概览聚合与市场温度",
        "desc": "并发汇总核心指数、全市场涨跌广度、10 日情绪曲线、昨日涨停溢价、两融趋势与题材涨跌 Top 5。",
        "modules": ["概览"],
        "local_apis": [{"method": "GET", "path": "/api/hub/summary"}],
        "primary_source": "本地并发聚合",
        "fallback_sources": ["指数/情绪/两融综合口径"],
        "upstream_urls": [
            "https://push2.eastmoney.com/api/qt/clist/get",
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
        ],
        "update_trigger": "进入概览或点击刷新数据",
        "update_freq": "盘中 30 秒 / 休市 5 分钟",
        "cache_ttl_sec": 30,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "trading_calendar",
        "category": "emotion",
        "name": "A 股交易日历与盘中阶段",
        "desc": "判定当前北京时间所处阶段（盘前/早盘/午休/尾盘/休市/节假日）及上一/下一交易日。",
        "modules": ["概览", "行情总览", "短线连板"],
        "local_apis": [
            {"method": "GET", "path": "/api/calendar/status"},
            {"method": "GET", "path": "/api/calendar/verify"},
        ],
        "primary_source": "内置 2025–2027 法定日历",
        "fallback_sources": ["深交所月历 API"],
        "upstream_urls": [
            "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList",
        ],
        "update_trigger": "实时计算 / 手动核验月历",
        "update_freq": "本地实时 / 月历按需核验",
        "cache_ttl_sec": None,
        "storage": "内置日历 + 内存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "calendar",
    },

    # ---------- 3. 资金流、龙虎榜与 ETF ----------
    {
        "id": "fund_flow",
        "category": "flow",
        "name": "行业与概念主力资金流向",
        "desc": "行业/概念板块净流入与净流出排行、成分股主力资金明细，以及盘中手动刷新累积的日内资金曲线。",
        "modules": ["行情总览", "概览", "趋势题材"],
        "local_apis": [
            {"method": "GET", "path": "/api/fund-flow/overview"},
            {"method": "GET", "path": "/api/fund-flow/constituents"},
            {"method": "GET", "path": "/api/fund-flow/trend"},
        ],
        "primary_source": "东方财富",
        "fallback_sources": ["新浪财经", "腾讯财经"],
        "upstream_urls": [
            "https://data.eastmoney.com/dataapi/bkzj/getbkzj",
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk",
            "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank",
        ],
        "update_trigger": "打开资金流向页或点击刷新",
        "update_freq": "盘中 60 秒 / 休市 30 分钟（日内累积）",
        "cache_ttl_sec": 60,
        "storage": "内存 + SQLite 快照",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "lhb_data",
        "category": "flow",
        "name": "每日龙虎榜与席位明细",
        "desc": "异常波动上榜标的净买/净卖额、买卖五席位明细，以及机构/北向/游资/拉萨散户席位分类标签。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/lhb/daily"},
            {"method": "GET", "path": "/api/lhb/seats"},
        ],
        "primary_source": "东方财富数据中心",
        "fallback_sources": [],
        "upstream_urls": [
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
        ],
        "update_trigger": "打开龙虎榜或点击单票详情",
        "update_freq": "盘后披露窗 5 分钟 / 其余 30 分钟",
        "cache_ttl_sec": 300,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "announcements",
    },
    {
        "id": "macro_pulse",
        "category": "flow",
        "name": "宏观脉冲：两融余额与核心 ETF 份额",
        "desc": "全市场融资融券余额与近 5 日净流入趋势、近 10 日涨停情绪归档与昨日涨停溢价、重点宽基 ETF 份额变化。",
        "modules": ["概览", "行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/market/macro-pulse"}],
        "primary_source": "东方财富 / 上交所 / 深交所",
        "fallback_sources": [],
        "upstream_urls": [
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            "https://query.sse.com.cn/commonQuery.do",
            "https://fund.szse.cn/api/report/ShowReport/data",
        ],
        "update_trigger": "进入概览或行情总览按需拉取",
        "update_freq": "缓存 5 分钟（两融/份额 T+1）",
        "cache_ttl_sec": 300,
        "storage": "内存 + SQLite 历史归档",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "etf_shares",
    },
    {
        "id": "etf_shares_pcf",
        "category": "flow",
        "name": "ETF 每日份额规模与 PCF 篮子重合度",
        "desc": "上交所/深交所分日期 ETF 份额规模（万份）及官方申赎清单 PCF 成份股与重合度比对。",
        "modules": ["数据目录"],
        "local_apis": [
            {"method": "GET", "path": "/api/etf/shares"},
            {"method": "GET", "path": "/api/etf/pcf"},
            {"method": "GET", "path": "/api/etf/overlap"},
        ],
        "primary_source": "上交所 / 深交所",
        "fallback_sources": [],
        "upstream_urls": [
            "https://query.sse.com.cn/commonQuery.do",
            "https://query.sse.com.cn/etfDownload/downloadETF2Bulletin.do",
            "https://www.szse.cn/api/report/ShowReport/data",
            "https://reportdocs.static.szse.cn/files/text/ETFDown/pcf_<code>_<date>.xml",
        ],
        "update_trigger": "调用接口时按需拉取",
        "update_freq": "T+1 日频披露（按日缓存）",
        "cache_ttl_sec": None,
        "storage": "SQLite 本地缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "etf_pcf",
    },

    # ---------- 4. 热门、公告与政策快讯 ----------
    {
        "id": "hot_stocks_topics",
        "category": "news",
        "name": "沪深热股、每日炒作题材与股吧热议",
        "desc": "同花顺人气热股与概念事件、东方财富股吧人气 Top 榜与热门话题。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/hot/stocks"},
            {"method": "GET", "path": "/api/hot/themes"},
            {"method": "GET", "path": "/api/hot/topics"},
            {"method": "GET", "path": "/api/hot"},
        ],
        "primary_source": "同花顺 / 东方财富",
        "fallback_sources": [],
        "upstream_urls": [
            "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock",
            "https://news.10jqka.com.cn/app/concept_v2_api/open/api/concept/event/jtcsm/v1/event/list",
            "https://gubatopic.eastmoney.com/interface/GetData.aspx",
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
        ],
        "update_trigger": "打开当前热门页或点击刷新",
        "update_freq": "盘中 90–180 秒 / 休市 10–15 分钟",
        "cache_ttl_sec": 90,
        "storage": "内存 / SQLite 缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "timeline_calendar",
        "category": "news",
        "name": "重大事件时间轴与财经日历",
        "desc": "韭研公社投资事件时间轴及财联社宏观/行业财经日历节点。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/hot/timeline"},
            {"method": "GET", "path": "/api/hot/calendar"},
        ],
        "primary_source": "韭研公社 / 财联社",
        "fallback_sources": [],
        "upstream_urls": [
            "https://app.jiuyangongshe.com/jystock-app/api/v1/timeline/list",
            "https://www.cls.cn/api/calendar/web/list",
        ],
        "update_trigger": "打开对应子标签时按需拉取",
        "update_freq": "盘中 10 分钟 / 休市 30 分钟",
        "cache_ttl_sec": 600,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "stock_notices",
        "category": "news",
        "name": "上市公司官方公告雷达",
        "desc": "全市场或自选股最新官方公告列表，自动分类为偏利好、风险警示与常规公告。",
        "modules": ["行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/notices"}],
        "primary_source": "东方财富公告 API",
        "fallback_sources": ["巨潮资讯（个股情报补充）"],
        "upstream_urls": [
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            "https://www.cninfo.com.cn/new/hisAnnouncement/query",
        ],
        "update_trigger": "打开公司公告页或搜索时触发",
        "update_freq": "缓存 2 分钟",
        "cache_ttl_sec": 120,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "announcements",
    },
    {
        "id": "policy_news",
        "category": "news",
        "name": "国家部委直采政策新闻",
        "desc": "抓取 82 个国务院及金融/产业部委官网动态，支持重点部委定制、A 股相关性与行业 ETF 映射。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/policy/departments"},
            {"method": "GET", "path": "/api/policy/news"},
            {"method": "POST", "path": "/api/policy/key-departments"},
        ],
        "primary_source": "国家部委官网直采",
        "fallback_sources": [],
        "upstream_urls": [
            "https://www.gov.cn/home/2023-03/29/content_5748953.htm",
            "http://www.pbc.gov.cn/goutongjiaoliu/113456/113469/index.html",
            "https://www.csrc.gov.cn/csrc/c100028/common_xq_list.shtml",
            "https://www.nfra.gov.cn/cbircweb/DocInfo/SelectItemAndDocByItemPId",
            "https://www.ndrc.gov.cn/",
        ],
        "update_trigger": "打开政策新闻页或点击刷新",
        "update_freq": "政策 5 分钟 / 部委名录 24 小时",
        "cache_ttl_sec": 300,
        "storage": "SQLite 持久化归档",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "fast_news_stock_news",
        "category": "news",
        "name": "7×24 财经快讯与个股新闻",
        "desc": "实时滚动财经快讯与单只股票关联资讯、风险关键词识别与情绪标签。",
        "modules": ["行情总览"],
        "local_apis": [
            {"method": "GET", "path": "/api/news/market"},
            {"method": "GET", "path": "/api/news/stock/<code>"},
        ],
        "primary_source": "东方财富",
        "fallback_sources": ["SQLite 历史缓存"],
        "upstream_urls": [
            "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
            "https://search-api-web.eastmoney.com/search/jsonp",
        ],
        "update_trigger": "打开资讯或查看个股时拉取",
        "update_freq": "快讯 2 分钟 / 个股新闻 5 分钟",
        "cache_ttl_sec": 120,
        "storage": "SQLite 本地缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },

    # ---------- 5. 个股基本面与财务 ----------
    {
        "id": "buyer_audit_f10",
        "category": "fundamental",
        "name": "个股 F10 财报、主营、质押与估值锚",
        "desc": "并发拉取单季财报、主营构成、股权质押比例、未来限售解禁、大股东增减持、业绩预告及 PE/PB/PS 估值统计。",
        "modules": ["AI 对话", "行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/stock/buyer-audit"}],
        "primary_source": "东方财富 F10 / 数据中心",
        "fallback_sources": ["腾讯行情（估值快照）"],
        "upstream_urls": [
            "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax",
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            "https://qt.gtimg.cn/q=...",
        ],
        "update_trigger": "对话附带个股或按需调用",
        "update_freq": "缓存 15 分钟（季报/公告驱动）",
        "cache_ttl_sec": 900,
        "storage": "内存缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": None,
    },
    {
        "id": "stock_intel_bundle",
        "category": "fundamental",
        "name": "个股多源综合情报",
        "desc": "聚合东财公告、巨潮公告、券商研报、龙虎榜记录、资金流及选填搜索/Tushare 补充信息。",
        "modules": ["AI 对话", "行情总览"],
        "local_apis": [{"method": "GET", "path": "/api/intel/<code>"}],
        "primary_source": "东方财富 / 巨潮资讯",
        "fallback_sources": ["Tushare Pro（选填）", "博查 / Tavily（选填）"],
        "upstream_urls": [
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            "https://www.cninfo.com.cn/new/hisAnnouncement/query",
            "https://reportapi.eastmoney.com/report/list",
        ],
        "update_trigger": "调用个股情报或 AI 解读时触发",
        "update_freq": "研报 30 分钟 / 新闻 2–5 分钟",
        "cache_ttl_sec": 1800,
        "storage": "SQLite 本地缓存",
        "auth_mode": "free",
        "auth_label": "免 Key 直连",
        "cap_key": "announcements",
    },

    # ---------- 6. 选填增强与 AI 服务 ----------
    {
        "id": "tushare_optional",
        "category": "optional_ai",
        "name": "Tushare Pro 增强财务与解禁",
        "desc": "选填增强源：提供估值指标、备援日 K、限售解禁、财务 ROE/净利增速及主力资金补充。",
        "modules": ["设置中心"],
        "local_apis": [
            {"method": "GET", "path": "/api/datasources/config"},
            {"method": "POST", "path": "/api/datasources/config"},
            {"method": "POST", "path": "/api/datasources/test"},
        ],
        "primary_source": "Tushare Pro",
        "fallback_sources": ["默认免费底座不受影响"],
        "upstream_urls": ["https://api.tushare.pro"],
        "update_trigger": "仅在配置 Token 后按需调用",
        "update_freq": "日频 / 按需缓存",
        "cache_ttl_sec": 1800,
        "storage": "SQLite 本地缓存（密钥本机加密存）",
        "auth_mode": "optional_key",
        "auth_label": "选填 Key",
        "cap_key": "tushare",
    },
    {
        "id": "web_search_optional",
        "category": "optional_ai",
        "name": "博查 / Tavily 全网搜索增强",
        "desc": "选填增强源：在个股情报中补充最新全网新闻与行业资讯检索（不配也可 100% 正常使用）。",
        "modules": ["设置中心"],
        "local_apis": [
            {"method": "GET", "path": "/api/datasources/config"},
            {"method": "POST", "path": "/api/datasources/test"},
        ],
        "primary_source": "博查 AI / Tavily",
        "fallback_sources": ["默认东财快讯与新闻"],
        "upstream_urls": [
            "https://api.bochaai.com/v1/web-search",
            "https://api.tavily.com/search",
        ],
        "update_trigger": "仅在配置 Key 后按需调用",
        "update_freq": "按需触发（缓存 5 分钟）",
        "cache_ttl_sec": 300,
        "storage": "SQLite 本地缓存",
        "auth_mode": "optional_key",
        "auth_label": "选填 Key",
        "cap_key": "tavily",
    },
    {
        "id": "llm_ai_service",
        "category": "optional_ai",
        "name": "AI 对话、市场简报与模块解读",
        "desc": "兼容 OpenAI 接口协议的多模型对话（SSE 流式输出）、概览市场简报、模块一键解读与新闻拆解。",
        "modules": ["AI 对话", "概览", "行情总览", "短线连板", "趋势题材"],
        "local_apis": [
            {"method": "GET", "path": "/api/chat/sessions"},
            {"method": "POST", "path": "/api/chat/stream"},
            {"method": "POST", "path": "/api/chat/send"},
            {"method": "POST", "path": "/api/hub/brief"},
            {"method": "POST", "path": "/api/ai/module-analyze"},
            {"method": "POST", "path": "/api/llm/analyze-news"},
            {"method": "GET", "path": "/api/llm/config"},
            {"method": "POST", "path": "/api/llm/models"},
            {"method": "POST", "path": "/api/llm/test"},
        ],
        "primary_source": "用户自配大模型（OpenAI 兼容）",
        "fallback_sources": [],
        "upstream_urls": [
            "https://api.deepseek.com/v1",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "https://open.bigmodel.cn/api/paas/v4",
            "https://api.moonshot.cn/v1",
            "https://api.siliconflow.cn/v1",
            "http://127.0.0.1:11434/v1",
        ],
        "update_trigger": "用户主动发起对话或点击解读",
        "update_freq": "按需实时（流式返回）",
        "cache_ttl_sec": None,
        "storage": "SQLite 会话持久化",
        "auth_mode": "required_key",
        "auth_label": "需配模型 Key",
        "cap_key": None,
    },
    {
        "id": "local_system_db",
        "category": "optional_ai",
        "name": "本机数据目录、凭据状态与 SQLite 维护",
        "desc": "返回全量数据目录、数据源健康矩阵、凭据可用性、术语词典以及数据库热备与冗余缓存清理。",
        "modules": ["数据目录", "设置中心"],
        "local_apis": [
            {"method": "GET", "path": "/api/data/catalog"},
            {"method": "GET", "path": "/api/system/capabilities"},
            {"method": "GET", "path": "/api/credentials"},
            {"method": "GET", "path": "/api/glossary"},
            {"method": "GET", "path": "/api/health"},
            {"method": "POST", "path": "/api/db/backup"},
            {"method": "POST", "path": "/api/db/cleanup-bloat"},
        ],
        "primary_source": "本机 SQLite",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "手动打开页面或点击维护按钮",
        "update_freq": "本机实时读取",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db",
        "auth_mode": "local",
        "auth_label": "本机数据",
        "cap_key": None,
    },
    {
        "id": "strategy_library",
        "category": "optional_ai",
        "name": "策略库计算、组合与全市场扫描引擎",
        "desc": "内置 7 大类 48 套白盒策略 + 12 套精选组合（含 InStock 9 套、A 股/ETF 特有及 5分/15分 日内做T），支持 AND/OR/Majority/Split 组合、A 股回测与全部（A股+ETF）透明扫描。",
        "modules": ["策略库"],
        "local_apis": [
            {"method": "GET", "path": "/api/strategies/catalog"},
            {"method": "POST", "path": "/api/strategies/backtest"},
            {"method": "POST", "path": "/api/strategies/compare"},
            {"method": "POST", "path": "/api/strategies/scan"},
            {"method": "POST", "path": "/api/strategies/composites"},
            {"method": "DELETE", "path": "/api/strategies/composites/<code>"},
        ],
        "primary_source": "本机量化公式引擎（复用 K 线缓存）",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "点击运行回测、PK 或选股扫描时按需计算",
        "update_freq": "本机实时计算（无额外网络请求）",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db（保存自定义组合）",
        "auth_mode": "local",
        "auth_label": "本机数据",
        "cap_key": None,
    },
    {
        "id": "ai_strategies",
        "category": "optional_ai",
        "name": "AI 策略库（48 套全量提示词 + 多模型交叉验证）",
        "desc": "完整收录 48 套无精简 AI 投研、选股与日内做T提示词（零人工约束限制），支持自定义编辑、分时/盘口/逐笔/15分实时数据采集、多模型并发交叉验证及推荐/分析记录归档。",
        "modules": ["策略库"],
        "local_apis": [
            {"method": "GET", "path": "/api/strategies/ai/catalog"},
            {"method": "POST", "path": "/api/strategies/ai/run"},
            {"method": "GET", "path": "/api/strategies/ai/jobs/<code>"},
            {"method": "POST", "path": "/api/strategies/ai/prompts"},
            {"method": "DELETE", "path": "/api/strategies/ai/prompts/<code>"},
            {"method": "GET", "path": "/api/strategies/ai/picks"},
            {"method": "DELETE", "path": "/api/strategies/ai/picks"},
            {"method": "GET", "path": "/api/strategies/ai/records"},
        ],
        "primary_source": "用户配置的 OpenAI 兼容大模型 + 本机公开行情缓存",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "用户点击「立即执行」时按需并发调用",
        "update_freq": "按需触发（无后台轮询）",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db（自定义提示词、推荐与分析记录）",
        "auth_mode": "optional_key",
        "auth_label": "需配置模型 Key",
        "cap_key": None,
    },
    {
        "id": "smart_pick_engine",
        "category": "optional_ai",
        "name": "智能选股 4 步流水线与定时自动运行",
        "desc": "全量跑完策略库 → 买入信号多维交叉验证 → 融合行情总览(8子页签)/短线连板/趋势题材的 AI 研判 → 可配置特殊筛选与实盘/模拟盘分仓方案，并支持交易日定时自动执行。",
        "modules": ["智能选股", "设置中心"],
        "local_apis": [
            {"method": "GET", "path": "/api/smart-pick/config"},
            {"method": "POST", "path": "/api/smart-pick/config"},
            {"method": "POST", "path": "/api/smart-pick/run"},
            {"method": "GET", "path": "/api/smart-pick/jobs/<code>"},
            {"method": "GET", "path": "/api/smart-pick/runs"},
            {"method": "GET", "path": "/api/smart-pick/runs/<code>"},
            {"method": "DELETE", "path": "/api/smart-pick/runs/<code>"},
        ],
        "primary_source": "本机量化策略引擎 + 市场行情全模块聚合 + 用户大模型",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "手动一键执行或交易日定时触发",
        "update_freq": "按需 / 可配定时运行点",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db（配置与历史选股批次）",
        "auth_mode": "local",
        "auth_label": "本机数据",
        "cap_key": None,
    },
    {
        "id": "paper_sim_engine",
        "category": "optional_ai",
        "name": "模拟盘全功能看板、交割单与自动交易",
        "desc": "支持持仓看板、A 股 T+1 锁定、真实佣金/印花税、交割单与 CSV 导出、交易动作日志、止盈/止损/移动回撤/策略卖点自动退出与智能选股自动建仓。",
        "modules": ["实盘 / 模拟盘"],
        "local_apis": [
            {"method": "GET", "path": "/api/paper-sim/dashboard"},
            {"method": "GET", "path": "/api/paper-sim/watch"},
            {"method": "POST", "path": "/api/paper-sim/watch/tick"},
            {"method": "POST", "path": "/api/paper-sim/watch/add"},
            {"method": "DELETE", "path": "/api/paper-sim/watch/<code>"},
            {"method": "GET", "path": "/api/paper-sim/deliveries"},
            {"method": "GET", "path": "/api/paper-sim/deliveries.csv"},
            {"method": "GET", "path": "/api/paper-sim/analytics"},
            {"method": "GET", "path": "/api/paper-sim/review.md"},
            {"method": "GET", "path": "/api/paper-sim/actions"},
            {"method": "POST", "path": "/api/paper-sim/buy"},
            {"method": "POST", "path": "/api/paper-sim/sell"},
            {"method": "POST", "path": "/api/paper-sim/position/risk"},
            {"method": "POST", "path": "/api/paper-sim/check-exits"},
            {"method": "POST", "path": "/api/paper-sim/reset"},
        ],
        "primary_source": "本机模拟撮合引擎（复用腾讯/东财实时快照）",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "智能选股完成后自动联动或手动操作",
        "update_freq": "按需刷新（可配盘中自动检查间隔）",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db（sim_account/positions/deliveries/action_logs）",
        "auth_mode": "local",
        "auth_label": "本机数据",
        "cap_key": None,
    },
    {
        "id": "real_trade",
        "category": "optional_ai",
        "name": "实盘账户记账、动态ATR风控与条件单参数",
        "desc": "独立维护实盘资金账本与持仓流水，实时估值并计算动态 14 日 ATR 止盈/止损/回落卖出/保本条件单参考参数。",
        "modules": ["实盘 / 模拟盘"],
        "local_apis": [
            {"method": "GET", "path": "/api/real-trade/dashboard"},
            {"method": "GET", "path": "/api/real-trade/logs"},
            {"method": "POST", "path": "/api/real-trade/account"},
            {"method": "POST", "path": "/api/real-trade/buy"},
            {"method": "POST", "path": "/api/real-trade/trade"},
            {"method": "POST", "path": "/api/real-trade/holding/stop"},
            {"method": "DELETE", "path": "/api/real-trade/holding/<id>"},
        ],
        "primary_source": "本机实盘账本（复用腾讯/东财实时快照与 ATR 计算）",
        "fallback_sources": [],
        "upstream_urls": [],
        "update_trigger": "打开实盘模块或手动登记交易",
        "update_freq": "按需刷新",
        "cache_ttl_sec": None,
        "storage": "data/stock_pilot.db（real_account / user_holdings / holding_logs）",
        "auth_mode": "local",
        "auth_label": "本机数据",
        "cap_key": None,
    },
]

_STATUS_LABEL_MAP: dict[str, str] = {
    "ready": "正常可用",
    "configured": "已配置",
    "unconfigured": "未配置",
    "degraded": "降级运行",
    "unavailable": "暂不可用",
    "error": "异常",
    "idle": "按需待触发",
    "local": "本机就绪",
}


def _collect_db_stats(db: Database) -> dict[str, Any]:
    db_path = Path(getattr(db, "db_path", DATA_DIR / "stock_pilot.db"))
    size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0

    def _cnt(table: str) -> int:
        try:
            row = db._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            return int(row[0]) if row else 0
        except Exception:
            return 0

    return {
        "db_file": db_path.name,
        "size_mb": size_mb,
        "watchlist_count": _cnt("watchlist"),
        "kline_cache_count": _cnt("kline_cache"),
        "policy_news_count": _cnt("policy_news"),
        "fund_flow_snapshots_count": _cnt("fund_flow_snapshots"),
    }


def build_data_catalog(db: Database) -> dict[str, Any]:
    """返回完整脱敏的数据目录、本地/上游接口清单、更新频次、实时健康与本机库统计。"""
    ds_cfg = db.get_datasource_config() or {}
    has_tushare = bool(str(ds_cfg.get("tushare_token") or "").strip())
    has_bocha = bool(str(ds_cfg.get("bocha_api_key") or "").strip())
    has_tavily = bool(str(ds_cfg.get("tavily_api_key") or "").strip())

    llm_cfg = db.get_llm_config() or {}
    llm_models_count = sum(
        1
        for m in (llm_cfg.get("models") or [])
        if isinstance(m, dict) and str(m.get("model") or "").strip()
    )

    cap_matrix = market.get_data_capability_matrix(db)
    cap_by_key = {str(c.get("purpose") or ""): c for c in cap_matrix}

    items: list[dict[str, Any]] = []
    unique_apis: set[tuple[str, str]] = set()
    cat_counts: dict[str, int] = {c["key"]: 0 for c in CATEGORIES}
    free_count = 0

    for raw in CATALOG_ITEMS:
        it = dict(raw)
        cat_key = it["category"]
        cat_counts[cat_key] = cat_counts.get(cat_key, 0) + 1
        for api in it["local_apis"]:
            unique_apis.add((api["method"], api["path"]))
        if it["auth_mode"] == "free":
            free_count += 1

        cap = cap_by_key.get(str(it.get("cap_key") or ""))
        if it["id"] == "llm_ai_service":
            if llm_models_count > 0:
                status, label = "configured", f"已配 {llm_models_count} 个模型"
            else:
                status, label = "unconfigured", "未配置模型"
        elif it["id"] == "tushare_optional":
            if cap and cap.get("status") in ("ready", "degraded", "unavailable"):
                status = str(cap["status"])
                label = str(cap.get("status_label") or _STATUS_LABEL_MAP.get(status, status))
            elif has_tushare:
                status, label = "configured", "已配 Token"
            else:
                status, label = "unconfigured", "未配置（选填）"
        elif it["id"] == "web_search_optional":
            if has_bocha or has_tavily:
                parts = []
                if has_bocha:
                    parts.append("博查")
                if has_tavily:
                    parts.append("Tavily")
                status, label = "configured", "已配 " + " / ".join(parts)
            else:
                status, label = "unconfigured", "未配置（选填）"
        elif it["auth_mode"] == "local":
            status, label = "local", "本机就绪"
        elif cap:
            status = str(cap.get("status") or "idle")
            label = str(cap.get("status_label") or _STATUS_LABEL_MAP.get(status, status))
        else:
            status, label = "idle", "按需待触发"

        it["runtime_status"] = status
        it["runtime_label"] = label
        it["telemetry"] = (
            {
                "actual_source": str(cap.get("source") or ""),
                "adjust": str(cap.get("adjust") or ""),
                "ok_count": int(cap.get("ok_count") or 0),
                "fail_count": int(cap.get("fail_count") or 0),
                "updated_at": str(cap.get("updated_at") or ""),
                "detail": str(cap.get("detail") or ""),
            }
            if cap
            else None
        )
        items.append(it)

    categories_out = [
        {**c, "count": cat_counts.get(c["key"], 0)}
        for c in CATEGORIES
    ]

    db_stats = _collect_db_stats(db)
    summary = {
        "total_items": len(items),
        "total_local_apis": len(unique_apis),
        "free_items": free_count,
        "optional_items": sum(1 for x in items if x["auth_mode"] == "optional_key"),
        "required_key_items": sum(1 for x in items if x["auth_mode"] == "required_key"),
        "local_items": sum(1 for x in items if x["auth_mode"] == "local"),
        "has_tushare": has_tushare,
        "has_bocha": has_bocha,
        "has_tavily": has_tavily,
        "llm_models_count": llm_models_count,
        "scheduled_jobs": 0,
    }

    return {
        "ok": True,
        "generated_at": cal.now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "refresh_policy": "全部数据按需刷新 + 内存/本地 SQLite 缓存，0 后台定时轮询",
        "summary": summary,
        "categories": categories_out,
        "items": items,
        "capabilities": cap_matrix,
        "db_stats": db_stats,
    }
