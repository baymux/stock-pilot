# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot 配置与 A 股规则常量。"""

from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "stock_pilot.db"
WEB_DIR = ROOT_DIR / "web"

# 默认预置自选池（6 只影响 A 股核心指数的权重龙头股）
DEFAULT_WATCHLIST: list[dict[str, Any]] = [
    {"code": "600519", "name": "贵州茅台", "is_etf": 0, "note": "上证50 / 沪深300 核心消费权重"},
    {"code": "300750", "name": "宁德时代", "is_etf": 0, "note": "创业板指第一权重 · 新能源风向标"},
    {"code": "601318", "name": "中国平安", "is_etf": 0, "note": "大金融核心权重 · 稳指数代表"},
    {"code": "600036", "name": "招商银行", "is_etf": 0, "note": "银行核心权重 · 顺周期风向"},
    {"code": "300059", "name": "东方财富", "is_etf": 0, "note": "券商与市场人气风向标"},
    {"code": "688981", "name": "中芯国际", "is_etf": 0, "note": "科创板 / 半导体核心权重"},
]

# 旧版默认自选代码集合（仅在用户尚未自定义自选池时自动平滑升级）
LEGACY_DEFAULT_CODES: set[str] = {"510300", "159915", "510880", "512480", "600519", "002594"}

# A 股默认费率（可根据券商实际情况在后续版本开放配置）
STOCK_COMMISSION_RATE = 0.00025  # 万 2.5
STOCK_MIN_COMMISSION = 5.0       # 最低 5 元
STOCK_STAMP_DUTY = 0.0005        # 万 5（仅卖出收取）

ETF_COMMISSION_RATE = 0.0001     # 万 1
ETF_MIN_COMMISSION = 0.5         # 最低 0.5 元
ETF_STAMP_DUTY = 0.0             # ETF 免印花税

# 行情缓存 TTL（秒）
CACHE_TTL_BY_PERIOD: dict[str, int] = {
    "1d": 300,
    "60m": 120,
    "30m": 120,
}

# 默认模拟账户本金
DEFAULT_INITIAL_CASH = 100000.0

# 默认风控保险丝配置
DEFAULT_RISK_CONFIG: dict[str, Any] = {
    "emergency_stop": False,         # 一键急停开关
    "max_single_pos_pct": 0.20,      # 单只股票最大仓位占比（20%）
    "max_single_order_yuan": 20000,  # 单笔最大委托金额（2 万元）
    "max_daily_loss_pct": 0.02,      # 当日累计亏损熔断线（总资产 2%）
    "duplicate_cooldown_sec": 60,    # 同标的防重复下单冷却时间（秒）
    "enforce_gate": True,            # 是否强制执行红灯（不抄底/不追高）拦截
    "auto_pilot_enabled": False,     # 模拟自动巡检托管开关（预留定时巡检）
    "min_take_profit_pct": 1.0,      # 自动止盈触发参考（净盈利 ≥ 1% 即可按卖点/回撤落袋）
    "trail_drawdown_pct": 0.30,      # 盈利回撤止盈比例（从最高盈利回落 30% 自动落袋）
    "default_stop_loss_pct": 3.0,    # 默认硬止损幅度（%）
    "broker_mode": "paper",          # paper（模拟盘） / qmt（券商桥接预留）
    "qmt_bridge_url": "",            # 券商 MiniQMT/PTrade HTTP 网关地址
    "qmt_bridge_token": "",          # 桥接鉴权 Token
}

PERIOD_TO_KLT: dict[str, int] = {
    "1d": 101,
    "60m": 60,
    "30m": 30,
}

PERIOD_LABELS: dict[str, str] = {
    "1d": "日K",
    "60m": "60分",
    "30m": "30分",
}


def normalize_code(code: str) -> str:
    """提取纯 6 位数字代码。"""
    digits = "".join(ch for ch in str(code or "").strip() if ch.isdigit())
    if len(digits) == 6:
        return digits
    return str(code or "").strip().lower()


def is_etf_code(code: str) -> bool:
    """判断 6 位 A 股代码是否属于场内 ETF/LOF 基金。"""
    c = normalize_code(code)
    return len(c) == 6 and c.startswith(("51", "56", "58", "15", "16"))


def market_of(code: str) -> int:
    """返回东财 market 编号：1=沪市，0=深市。"""
    c = normalize_code(code)
    if c.startswith(("5", "6", "9")):
        return 1
    return 0


def secid_of(code: str) -> str:
    """返回东财 secid 格式：'1.600519' / '0.159915'。"""
    c = normalize_code(code)
    return f"{market_of(c)}.{c}"


def tx_symbol_of(code: str) -> str:
    """返回腾讯行情代码：'sh510300' / 'sz002594'。"""
    c = normalize_code(code)
    prefix = "sh" if market_of(c) == 1 else "sz"
    return f"{prefix}{c}"


def calc_fee(amount: float, side: str, is_etf: bool | int) -> float:
    """计算 A 股单边交易费用（佣金 + 卖出印花税）。"""
    if amount <= 0:
        return 0.0
    if bool(is_etf):
        commission = max(ETF_MIN_COMMISSION, amount * ETF_COMMISSION_RATE)
        stamp = 0.0
    else:
        commission = max(STOCK_MIN_COMMISSION, amount * STOCK_COMMISSION_RATE)
        stamp = amount * STOCK_STAMP_DUTY if side.upper() == "SELL" else 0.0
    return round(commission + stamp, 2)


# 12 只高流动性核心宽基/行业 ETF 候选池（供智能筛选推荐与历史回测使用）
CORE_ETF_POOL: list[dict[str, Any]] = [
    {"code": "510300", "name": "沪深300ETF", "is_etf": 1, "sector": "宽基核心"},
    {"code": "510500", "name": "中证500ETF", "is_etf": 1, "sector": "中盘宽基"},
    {"code": "159915", "name": "创业板ETF", "is_etf": 1, "sector": "成长宽基"},
    {"code": "588000", "name": "科创50ETF", "is_etf": 1, "sector": "科创宽基"},
    {"code": "510880", "name": "红利ETF", "is_etf": 1, "sector": "银行红利"},
    {"code": "512480", "name": "半导体ETF", "is_etf": 1, "sector": "半导体"},
    {"code": "515070", "name": "人工智能ETF", "is_etf": 1, "sector": "AI算力"},
    {"code": "512880", "name": "证券ETF", "is_etf": 1, "sector": "券商金融"},
    {"code": "159928", "name": "消费ETF", "is_etf": 1, "sector": "白酒消费"},
    {"code": "512010", "name": "医药ETF", "is_etf": 1, "sector": "医药医疗"},
    {"code": "516160", "name": "新能源ETF", "is_etf": 1, "sector": "新能源锂电"},
    {"code": "518880", "name": "黄金ETF", "is_etf": 1, "sector": "黄金有色"},
]

# 主流大模型平台预设（OpenAI 协议通用）
LLM_PROVIDER_PRESETS: list[dict[str, str]] = [
    {"id": "deepseek", "name": "DeepSeek（推荐·性价比高）", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"id": "zhipu", "name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    {"id": "dashscope", "name": "阿里云百炼 Qwen", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    {"id": "kimi", "name": "月之暗面 Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    {"id": "siliconflow", "name": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1", "model": "deepseek-ai/DeepSeek-V3"},
    {"id": "ollama", "name": "本地 Ollama（免 Key）", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"},
    {"id": "custom", "name": "自定义 OpenAI 兼容接口", "base_url": "", "model": ""},
]

DEFAULT_LLM_CONFIG: dict[str, Any] = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",
    "temperature": 0.3,
    "timeout": 45,
    "prompts": {},
}

def estimate_roundtrip_fee(buy_amount: float, sell_amount: float, is_etf: bool | int) -> float:
    """估算买入+卖出总费用。"""
    return round(calc_fee(buy_amount, "BUY", is_etf) + calc_fee(sell_amount, "SELL", is_etf), 2)
