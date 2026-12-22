# Stock Pilot（稳赚小助手）

> 面向 **A 股与场内 ETF 小白** 的极简纪律交易与学习工作台。  
> 核心理念：**选好标 · 算预算 · 守纪律（不追高、不抄底、以赚小钱为主，破止损线无条件离场）。**

**纯 Python 3.9+ 标准库后端 + 本地 SQLite + TradingView Lightweight Charts，零第三方 `pip` 依赖，开箱即用。**

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python: 3.9+](https://img.shields.io/badge/Python-3.9+-green.svg)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)

> ⚠️ **免责声明**：本项目仅用于学习研究、技术分析训练与模拟交易演练，**不构成任何投资建议**。股市有风险，决策需独立判断，实盘请务必控制风险。

---

## ✨ v0.4 核心亮点（围绕「选好标 + 严守纪律」）

### 1. 选好标 · ETF 轮动（默认首页）
- **按真实入场资金硬过滤**：支持快捷切换 `¥1,000 / ¥3,000 / ¥5,000 / ¥10,000 / ¥50,000 / 不限` 或自定义金额，自动计算 **1 手（100 股）含手续费门槛**并淘汰买不起的高价股（如 ¥1,000 入场自动过滤茅台/宁德等，只留买得起的低门槛 ETF 与低价蓝筹）。
- **稳健 ETF 质量动量轮动（小白首选）**：覆盖 **19 只**高流动性宽基 / 行业 / 防守（黄金、十年国债、红利低波、银行）ETF，按 **20 日对数回归斜率 × 平滑度 $R^2$** 排名，叠加 **大盘防守开关**（沪深 300 跌破 60 日线且 20 日线向下时自动切换防守模式、建议总仓位 ≤ 20%）。
- **VCP 缩量企稳 + 代码级硬排雷 + 行业桶去重**：命中 ST/退市/立案/处罚/暴雷/亏损股（PE<0）代码层强制 **≤ 35 分封顶**；同行业桶最多展示 1 只，防止一跌全灭。
- **120 天无未来数据历史回测 + 推荐收益跟踪台账**：含 ETF 轮动每 5 日调仓真实回测（严格扣真实费率、对比同期沪深 300 超额收益与最大回撤），以及仿 `go-stock` 的推荐跟踪台账。

### 2. 看盘与盘前作战卡
- **盘前作战计划卡（仿 `go-stock` 每日操作计划并大幅简化）**：一键锁定 **参考买价区间、硬止损价、小钱止盈线、浮盈保本触发线、预算内建议手数**，以及 **低开 / 平开 / 高开 3 句大白话应对**；买价/止损/小目标虚线直接画在 K 线图上！
- **解决大模型「打太极/永远不推荐」**：内置 **5 套强表态模拟盘教学提示词**（含 `🤖 AI 模拟体检` 与 `⚔️ 多空辩论排雷官`），禁止套话拒答，强制输出 `【模拟结论：试仓买入 / 等回踩再买 / 坚决放弃】` + `【模拟信心分】`；命中代码级硬排雷时后端护栏强制封顶 ≤ 35 分并改判放弃。
- **分时图 + 大白话 K 线 + 简化缠论 + 买前 3 关安检**：保持一贯的小白极简风格（间距去重标记、悬停浮动白话气泡、14 条 30 秒词典）。
- **多源情报与排雷**：融合免费东财资讯 + 可选 **Tushare Pro（PE/PB/股息率/亏损预警）** + **博查 Bocha 中文搜索** + **Tavily 全球检索**。

### 3. 热门与自选
- 6 只 A 股核心指数权重池 + 任意 A 股/ETF 搜索 + **东财/股吧人气热议 Top 10** & **沪深成交额 Top 10**，全模块透明标注数据来源。

### 4. 休市复盘与新闻产业链拆解
- 4 大指数 + 全市场温度计 + 领涨/领跌板块 Top 5 + 收盘 3 列清单 + 每日复盘打卡日记 + **18 个行业** 7×24 财经快讯产业链传导拆解与 AI 深挖。

### 5. 模拟账本、纪律清单与一站式配置中心
- **我的盘前作战计划清单**：实时对照现价显示触发状态（`🟢 进入买价区间` / `⛔ 跌破止损·离场` / `💰 达小目标·可减半`），支持一键推送至飞书/企微/钉钉群机器人。
- **10 万本金 A 股模拟盘（`PaperBroker`）**：严格 T+1、100 股整数倍、精确区分股票与 ETF 费率、5 道硬风控保险丝 + 模拟自动巡检（`AutoPilot`）+ 预留 `QMTBridgeBroker` 券商对接接口。
- **全新「⚙ 一站式配置中心」**：顶栏状态灯总览 + 4 个清晰子分页（`① 资金与纪律` / `② AI 大模型（含免费渠道直达链接）` / `③ 增强数据源（Tushare/博查/Tavily 用途、免费额度、获取步骤一目了然）` / `④ 手机推送与 5 套提示词`）。

---

## 🚀 快速开始

```bash
git clone https://github.com/baymux/stock-pilot.git
cd stock-pilot
python3 run.py --port 8765
```

浏览器打开 **`http://127.0.0.1:8765`** 即可使用（纯 Python 3.9+ 标准库，无需 `pip install` 任何包；若不希望自动打开浏览器可加 `--no-open`）。

### 运行单元测试

```bash
python3 -m unittest discover -s tests -v
```

---

## 📁 目录结构

```text
stock-pilot/
├── run.py                      # 启动入口（仅绑定本机回环 127.0.0.1）
├── backend/
│   ├── config.py               # 费率、19只ETF池、10只低价蓝筹池、LLM/数据源获取指引
│   ├── db.py                   # SQLite（自选、缓存、模拟盘、复盘、推荐台账、作战计划、配置）
│   ├── datasources.py          # 增强数据源（Tushare Pro / 博查 / Tavily）与群机器人推送
│   ├── market.py               # 东财主源 / 腾讯备源行情采集（日K/分钟K/分时/搜索/批量快照）
│   ├── indicators.py           # MA、量比、BIAS20、MACD、质量动量(斜率×R²)、VCP 缩量企稳
│   ├── chanlun.py              # 简化缠论（包含处理 → 分型 → 老笔 → 中枢箱体 → 观察信号）
│   ├── kline_patterns.py       # 10 种经典 K 线形态识别与单根大白话解剖
│   ├── strategy.py             # 3 关安检、分时信号、盘前作战计划卡与实时触发状态
│   ├── news_analyzer.py        # 18 个行业新闻产业链传导映射
│   ├── news_review.py          # 人气榜/成交额榜、大盘温度计、板块排行、快讯与休市复盘
│   ├── recommender.py          # 预算硬过滤、ETF 轮动、硬排雷封顶、行业桶去重、120天回测
│   ├── llm.py                  # OpenAI 协议客户端、5 套强表态提示词与硬排雷封顶护栏
│   ├── broker.py               # BrokerAdapter、RiskGuard、PaperBroker、AutoPilot、QMTBridgeBroker
│   └── server.py               # 纯标准库 HTTP REST API 与静态文件服务
├── web/
│   ├── index.html              # 5 工作台 + 一站式配置中心
│   ├── style.css               # 明亮清爽浅色样式（A 股红涨绿跌）
│   ├── app.js                  # 交互逻辑、预算联动、作战计划线、配置中心
│   └── vendor/
│       └── lightweight-charts.standalone.production.js   # TradingView Lightweight Charts v4.2.3
├── tests/
│   └── test_core.py            # 24 项核心单元测试（含 v0.4 全部新特性）
├── LICENSE                     # MIT License
└── README.md
```

---

## 🔒 安全与隐私
- 服务**仅绑定 `127.0.0.1` 回环地址**，绝不向局域网或公网暴露端口。
- 所有数据（自选股、模拟账本、复盘日记、推荐台账、作战计划、API Key / Token / Webhook）全部保存在本机 `data/stock_pilot.db`（已加入 `.gitignore`），接口返回一律脱敏，留空保存不会误覆盖已有密钥。

---

## 🙏 致谢与灵感
- 图表渲染：[TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) v4.2.3（Apache-2.0）
- 灵感参考：[ArvinLovegood/go-stock](https://github.com/ArvinLovegood/go-stock)（每日操作计划与推荐回测）、[ZhuLinsen/alphasift](https://github.com/ZhuLinsen/alphasift)（代码级硬排雷封顶与行业桶去重）、[TradingAgents](https://github.com/TauricResearch/TradingAgents)（多空辩论排雷框架）、[liverpooler001/chanlun-02](https://github.com/liverpooler001/chanlun-02)（缠论规范化实现）
- 公开行情与资讯数据接口：东方财富、腾讯财经；可选增强：Tushare Pro、博查 Bocha、Tavily。

---

## 📄 开源协议
本项目基于 [MIT License](LICENSE) 开源。
