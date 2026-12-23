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
    "usable_budget": 10000,          # 可用入场资金（元，0 表示不限，用于过滤买不起 1 手的票）
    "breakeven_trigger_pct": 1.2,    # 浮盈达到该幅度（%）提醒将止损抬升至保本价
    "monitor_enabled": True,         # 交易时段后台静默自动巡检（0 Token）
    "monitor_interval_sec": 180,     # 后台静默巡检间隔（秒）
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


# 19 只高流动性低门槛 ETF 候选池（含宽基/行业/防守，供稳健轮动与筛选推荐）
CORE_ETF_POOL: list[dict[str, Any]] = [
    # 宽基核心（进攻）
    {"code": "510300", "name": "沪深300ETF", "is_etf": 1, "sector": "宽基核心", "bucket": "宽基核心", "role": "offense"},
    {"code": "510500", "name": "中证500ETF", "is_etf": 1, "sector": "中盘宽基", "bucket": "宽基中盘", "role": "offense"},
    {"code": "159915", "name": "创业板ETF", "is_etf": 1, "sector": "成长宽基", "bucket": "成长宽基", "role": "offense"},
    {"code": "588000", "name": "科创50ETF", "is_etf": 1, "sector": "科创宽基", "bucket": "科创宽基", "role": "offense"},
    {"code": "512100", "name": "中证1000ETF", "is_etf": 1, "sector": "小盘宽基", "bucket": "小盘宽基", "role": "offense"},
    # 防守/红利（大盘弱势避险）
    {"code": "510880", "name": "红利ETF", "is_etf": 1, "sector": "银行红利", "bucket": "红利价值", "role": "defense"},
    {"code": "512890", "name": "红利低波ETF", "is_etf": 1, "sector": "红利低波", "bucket": "红利价值", "role": "defense"},
    {"code": "518880", "name": "黄金ETF", "is_etf": 1, "sector": "黄金有色", "bucket": "黄金避险", "role": "defense"},
    {"code": "511260", "name": "十年国债ETF", "is_etf": 1, "sector": "国债防守", "bucket": "国债防守", "role": "defense"},
    {"code": "512800", "name": "银行ETF", "is_etf": 1, "sector": "银行金融", "bucket": "银行", "role": "defense"},
    # 科技/制造（进攻）
    {"code": "512480", "name": "半导体ETF", "is_etf": 1, "sector": "半导体", "bucket": "半导体", "role": "offense"},
    {"code": "515070", "name": "人工智能ETF", "is_etf": 1, "sector": "AI算力", "bucket": "AI算力", "role": "offense"},
    {"code": "516160", "name": "新能源ETF", "is_etf": 1, "sector": "新能源锂电", "bucket": "新能源", "role": "offense"},
    {"code": "512660", "name": "军工ETF", "is_etf": 1, "sector": "军工航天", "bucket": "军工", "role": "offense"},
    {"code": "515880", "name": "通信ETF", "is_etf": 1, "sector": "通信光模块", "bucket": "通信光模块", "role": "offense"},
    # 金融/消费/医药/周期（进攻）
    {"code": "512880", "name": "证券ETF", "is_etf": 1, "sector": "券商金融", "bucket": "券商", "role": "offense"},
    {"code": "159928", "name": "消费ETF", "is_etf": 1, "sector": "白酒消费", "bucket": "消费", "role": "offense"},
    {"code": "512010", "name": "医药ETF", "is_etf": 1, "sector": "医药医疗", "bucket": "医药", "role": "offense"},
    {"code": "512400", "name": "有色金属ETF", "is_etf": 1, "sector": "有色周期", "bucket": "有色周期", "role": "offense"},
]

# 10 只低单价高流动性 A 股核心蓝筹（1 手通常在 ¥300~¥950，确保 ¥1,000 小资金也能选到 A 股）
LOW_PRICE_BLUECHIP_POOL: list[dict[str, Any]] = [
    {"code": "601398", "name": "工商银行", "is_etf": 0, "sector": "银行红利", "bucket": "银行"},
    {"code": "601288", "name": "农业银行", "is_etf": 0, "sector": "银行红利", "bucket": "银行"},
    {"code": "601988", "name": "中国银行", "is_etf": 0, "sector": "银行红利", "bucket": "银行"},
    {"code": "600028", "name": "中国石化", "is_etf": 0, "sector": "石油石化", "bucket": "石油石化"},
    {"code": "601857", "name": "中国石油", "is_etf": 0, "sector": "石油石化", "bucket": "石油石化"},
    {"code": "601668", "name": "中国建筑", "is_etf": 0, "sector": "基建央企", "bucket": "基建央企"},
    {"code": "600019", "name": "宝钢股份", "is_etf": 0, "sector": "钢铁周期", "bucket": "钢铁周期"},
    {"code": "601006", "name": "大秦铁路", "is_etf": 0, "sector": "高股息交运", "bucket": "交运红利"},
    {"code": "600050", "name": "中国联通", "is_etf": 0, "sector": "电信运营", "bucket": "通信运营"},
    {"code": "000725", "name": "京东方A", "is_etf": 0, "sector": "电子面板", "bucket": "消费电子"},
]

# 主流大模型平台预设（OpenAI 协议通用 + 直达获取指引）
LLM_PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "deepseek",
        "name": "DeepSeek（推荐·性价比高）",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "signup_url": "https://platform.deepseek.com/api_keys",
        "price_tip": "新用户通常有免费额度，日常分析成本极低（每次不到 1 分钱）",
        "steps": "1. 打开 DeepSeek 开放平台登录；2. 点击「创建 API Key」，复制以 sk- 开头的密钥粘贴到下方。",
    },
    {
        "id": "zhipu",
        "name": "智谱 GLM（glm-4-flash 免费）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "signup_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "price_tip": "glm-4-flash 基础模型长期免费调用，新手零成本体验",
        "steps": "1. 打开智谱开放平台手机号注册；2. 进入「API Keys」新建并复制密钥粘贴到下方。",
    },
    {
        "id": "dashscope",
        "name": "阿里云百炼 Qwen",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "signup_url": "https://bailian.console.aliyun.com/?apiKey=1",
        "price_tip": "开通百炼赠送新用户免费 Token 包，响应快、中文理解强",
        "steps": "1. 打开阿里云百炼控制台；2. 开通服务后创建 API-KEY，复制粘贴到下方。",
    },
    {
        "id": "kimi",
        "name": "月之暗面 Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "signup_url": "https://platform.moonshot.cn/console/api-keys",
        "price_tip": "新账号赠送体验金，适合长新闻总结",
        "steps": "1. 登录 Moonshot 开放平台；2. 在「API Key 管理」新建并复制密钥。",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
        "signup_url": "https://cloud.siliconflow.cn/account/ak",
        "price_tip": "注册送免费额度，聚合 DeepSeek / Qwen / GLM 等多种模型",
        "steps": "1. 登录硅基流动；2. 进入「API 密钥」新建密钥并复制到下方。",
    },
    {
        "id": "ollama",
        "name": "本地 Ollama（免 Key·完全离线）",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "signup_url": "https://ollama.com/download",
        "price_tip": "完全免费、数据不出本机（需本机电脑内存 ≥ 16GB 并提前拉取模型）",
        "steps": "1. 安装并启动 Ollama；2. 终端执行 ollama run qwen2.5:7b 后直接点击测试连接。",
    },
    {
        "id": "custom",
        "name": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "model": "",
        "signup_url": "",
        "price_tip": "支持中转站、火山方舟、OpenRouter 或任意 /chat/completions 兼容服务",
        "steps": "1. 填入服务商提供的 Base URL（通常以 /v1 结尾）；2. 填入模型名与 API Key。",
    },
]

# 增强数据源与通知推送默认配置（全部选填，不填自动使用免费底座）
DEFAULT_DATASOURCE_CONFIG: dict[str, Any] = {
    "tushare_token": "",
    "bocha_api_key": "",
    "tavily_api_key": "",
    "eastmoney_qgqp_bid": "",
    "iwencai_cookie": "",
    "x_auth_token": "",
    "x_ct0": "",
    "x_bearer_token": "",
    "x_rss_base_url": "",
    "weibo_cookie": "",
    "xueqiu_cookie": "",
    "notify_type": "feishu",         # feishu / wecom / dingtalk
    "notify_webhook_url": "",
    "notify_enabled": False,
}

# 清晰明了的数据源注册与获取指南（前端配置中心直接渲染）
DATASOURCE_GUIDE: list[dict[str, str]] = [
    {
        "id": "tushare",
        "field": "tushare_token",
        "name": "Tushare Pro（基本面估值与亏损排雷）",
        "badge": "选填 · 强力排雷",
        "what_it_does": "自动补充市盈率 PE、市净率 PB、股息率、总市值；遇到亏损股（PE为负）自动标红排雷，帮你避开垃圾股。",
        "free_tier": "免费注册即可获得基础积分（调用日度估值接口够日常自用）",
        "signup_url": "https://tushare.pro/register",
        "steps": "1. 打开 tushare.pro 注册并完善个人资料；2. 登录后点右上角头像 →「接口 TOKEN」→ 复制粘贴到下方。",
        "placeholder": "粘贴 Tushare Pro Token（一串字母数字）",
    },
    {
        "id": "bocha",
        "field": "bocha_api_key",
        "name": "博查 Bocha（中文全网财经深度搜索）",
        "badge": "选填 · 中文情报",
        "what_it_does": "为每只股票和 AI 多空辩论补充近 7 天全网中文新闻、公告解读和机构观点，比单一资讯源更全面。",
        "free_tier": "注册赠送免费调用额度，中文财经结果质量高、国内直连无需代理",
        "signup_url": "https://open.bochaai.com/",
        "steps": "1. 打开博查 AI 开放平台登录；2. 进入「API Key 管理」创建密钥，复制以 sk- 开头的 Key 粘贴到下方。",
        "placeholder": "粘贴博查 API Key（sk-...）",
    },
    {
        "id": "tavily",
        "field": "tavily_api_key",
        "name": "Tavily（全球/英文宏观与产业链新闻）",
        "badge": "选填 · 宏观外盘",
        "what_it_does": "适合关注科技/半导体/黄金/新能源等受美股和海外宏观影响大的板块，自动搜集近 7 天全球英文新闻。",
        "free_tier": "每月免费 1,000 次搜索额度（个人日常复盘足够）",
        "signup_url": "https://app.tavily.com/",
        "steps": "1. 打开 app.tavily.com 用邮箱/Google 登录；2. 在首页 API Keys 处复制 tvly- 开头的密钥粘贴到下方。",
        "placeholder": "粘贴 Tavily API Key（tvly-...）",
    },
    {
        "id": "eastmoney_qgqp_bid",
        "field": "eastmoney_qgqp_bid",
        "name": "东方财富妙想 / 智能选股（QgqpBId）",
        "badge": "选填 · 已默认直连",
        "what_it_does": "解锁全市场 5,000+ A股/ETF 自然语言问句选股（如「股价<10 且 成交额>1亿」）。不填也能直接使用免登录直连；填入浏览器 QgqpBId 可提升稳定性与额度。",
        "free_tier": "东方财富智能选股基础查询免费，免登录直连可用",
        "signup_url": "https://ai.eastmoney.com/miaoxiang/",
        "steps": "1. 浏览器打开 ai.eastmoney.com/miaoxiang/ 或 xuangu.eastmoney.com；2. 按 F12 → Application(应用) → Cookies 中复制 qgqp_b_id 的值粘贴到下方。",
        "placeholder": "选填：粘贴东财唯一标识 qgqp_b_id（留空也可直连）",
    },
    {
        "id": "iwencai_cookie",
        "field": "iwencai_cookie",
        "name": "同花顺问财选股（Cookie）",
        "badge": "选填 · 备用问句引擎",
        "what_it_does": "作为第二套全市场自然语言选股引擎，支持复杂基本面、技术形态与财务连续增长问句。",
        "free_tier": "网页版免费查询（Cookie 失效后重新复制即可）",
        "signup_url": "https://www.iwencai.com/screener",
        "steps": "1. 浏览器打开 www.iwencai.com/screener 并登录；2. 按 F12 → Network(网络) 随便点一次查询请求 → 复制 Request Headers 中的 Cookie 粘贴到下方。",
        "placeholder": "选填：粘贴同花顺问财完整 Cookie 字符串",
    },
    {
        "id": "x_auth_token",
        "field": "x_auth_token",
        "name": "X (Twitter) 浏览器登录态 auth_token",
        "badge": "选填 · 仅存本机",
        "what_it_does": "让助手用你本人的 X 登录态直接拉取关注大V的历史推文并自动鉴谎+标的体检。仅存本机 SQLite，无需输入密码。",
        "free_tier": "使用你本人的 X 账号登录态（需与下方 ct0 成对填写）",
        "signup_url": "https://x.com/",
        "steps": "1. 浏览器登录 x.com；2. 按 F12 → Application(应用) → Cookies → https://x.com → 复制 auth_token 的值粘贴到下方。",
        "placeholder": "选填：粘贴 x.com Cookie 中的 auth_token",
    },
    {
        "id": "x_ct0",
        "field": "x_ct0",
        "name": "X (Twitter) 浏览器登录态 ct0",
        "badge": "选填 · 配合 auth_token",
        "what_it_does": "与上方 auth_token 配对作为 CSRF 校验头，用于安全读取 X 时间线；不会发帖或修改你的账号。",
        "free_tier": "同上，来自同一个浏览器登录会话",
        "signup_url": "https://x.com/",
        "steps": "在同一个 x.com → F12 → Application → Cookies 面板里，复制 ct0 的值粘贴到下方。",
        "placeholder": "选填：粘贴 x.com Cookie 中的 ct0",
    },
    {
        "id": "x_bearer_token",
        "field": "x_bearer_token",
        "name": "X 官方 API v2 Bearer Token",
        "badge": "选填 · 官方接口最稳",
        "what_it_does": "若你有 X Developer 开发者账号，优先走官方 /2/users/... 接口，稳定不掉线。",
        "free_tier": "取决于 X Developer 账户套餐额度",
        "signup_url": "https://developer.x.com/",
        "steps": "登录 developer.x.com → Projects & Apps → Keys and Tokens → 复制 Bearer Token。",
        "placeholder": "选填：粘贴 X API v2 Bearer Token",
    },
    {
        "id": "x_rss_base_url",
        "field": "x_rss_base_url",
        "name": "X / RSSHub 自定义镜像地址（免登录备源）",
        "badge": "选填 · 免登录备源",
        "what_it_does": "如果你自建了 RSSHub 或 Nitter 镜像，可填模板地址（用 {handle} 占位账号名），无需 Cookie 也能拉推文。",
        "free_tier": "取决于你填写的镜像服务",
        "signup_url": "https://docs.rsshub.app/",
        "steps": "填写类似 https://your-rsshub.example/twitter/user/{handle} 的地址保存即可。",
        "placeholder": "例如 https://rsshub.app/twitter/user/{handle}",
    },
    {
        "id": "weibo_cookie",
        "field": "weibo_cookie",
        "name": "新浪微博 Cookie（直拉 A 股实盘博主）",
        "badge": "选填 · 仅存本机",
        "what_it_does": "在「🕵️ 大V鉴谎与体检」输入微博博主 UID 或主页链接，自动拉取近期原创微博并鉴谎+体检。不填也可使用全网微博热搜雷达。",
        "free_tier": "使用你本人的微博登录态，不存密码",
        "signup_url": "https://weibo.com/",
        "steps": "1. 浏览器登录 weibo.com；2. 按 F12 → Network(网络) 点任意 ajax 请求 → 复制 Request Headers 中的 Cookie 粘贴到下方。",
        "placeholder": "选填：粘贴 weibo.com 请求头中的 Cookie 字符串",
    },
    {
        "id": "xueqiu_cookie",
        "field": "xueqiu_cookie",
        "name": "雪球 Cookie（可选增强社区参考）",
        "badge": "选填 · 仅存本机",
        "what_it_does": "用于预留直连雪球大V观点与热股榜（当前也可直接复制雪球帖子到「🕵️ 大V鉴谎」粘贴模式立即分析）。",
        "free_tier": "使用你本人的雪球登录态，不存密码",
        "signup_url": "https://xueqiu.com/",
        "steps": "1. 浏览器登录 xueqiu.com；2. 按 F12 → Network 点任意请求 → 复制 Request Headers 中的 Cookie 粘贴到下方。",
        "placeholder": "选填：粘贴 xueqiu.com 请求头中的 Cookie 字符串",
    },
]

# 推送渠道指引
NOTIFY_GUIDE: dict[str, dict[str, str]] = {
    "feishu": {
        "name": "飞书群机器人",
        "steps": "1. 打开飞书任意群 → 右上角设置 → 群机器人 → 添加「自定义机器人」；2. 复制 Webhook 地址粘贴到下方。",
        "placeholder": "https://open.feishu.cn/open-apis/bot/v2/hook/...",
    },
    "wecom": {
        "name": "企业微信群机器人",
        "steps": "1. 在企微群右上角「…」→ 添加群机器人 → 新建；2. 复制 Webhook 地址粘贴到下方。",
        "placeholder": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...",
    },
    "dingtalk": {
        "name": "钉钉群机器人",
        "steps": "1. 在钉钉群设置 → 智能群助手 → 添加「自定义」机器人（安全设置填关键词：稳赚）；2. 复制 Webhook 地址。",
        "placeholder": "https://oapi.dingtalk.com/robot/send?access_token=...",
    },
}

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


def calc_min_lot_cost(price: float, is_etf: bool | int) -> float:
    """计算买入 1 手（100 股/份）含买入手续费的实际资金门槛。"""
    if price <= 0:
        return 0.0
    amount = price * 100.0
    return round(amount + calc_fee(amount, "BUY", is_etf), 2)
