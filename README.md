# Stock Pilot（稳赚小助手）

> 面向 **A 股与场内 ETF 小白** 的极简选股、持仓教练与纪律工作台。  
> 核心理念：**选好标 · 算预算 · 管持仓 · 守纪律（不追高、不抄底、只赢加绝不亏补、破止损无条件走）。**

**纯 Python 3.9+ 标准库后端 + 本地 SQLite + TradingView Lightweight Charts，零第三方 `pip` 依赖，开箱即用。**

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python: 3.9+](https://img.shields.io/badge/Python-3.9+-green.svg)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)

> ⚠️ **免责声明**：本项目仅用于学习研究、技术分析训练与模拟交易演练，**不构成任何投资建议**。股市有风险，决策需独立判断，实盘请务必控制风险。

---

## ✨ v0.6 核心功能（4 步极简导航，规则 0 Token 盯盘 + 双模型排雷）

### ① 选什么买（默认首页）
- **首屏黄金区「今日最稳 Top 3 大卡」**：按你的真实入场资金（`¥1,000 / ¥3,000 / ¥5,000 / ¥10,000 / 不限`）自动淘汰买不起 1 手的高价股（如 ¥1,000 不选茅台），直接摆出最稳 3 张大卡（含 1 手门槛、可买几手、硬止损、小目标、核心理由、`✅ 我买了` 与 `🔍 看图体检` 按钮）。
- **新增 Sequoia-X 稳健形态策略（`🌊 红杉放量·RPS`）**：吸取 [sngyai/Sequoia-X](https://github.com/sngyai/Sequoia-X) 精华（**均线金叉温和放量 + 海龟 20 日真阳线防诱多突破 + 欧奈尔 60 日横向 RPS 相对强度百分位**），严格剔除高危打板策略并保留不追高红线。
- **稳健 ETF 质量动量轮动 + 大盘防守开关 + 代码级硬排雷（≤35 分封顶）+ 行业桶去重**。
- **紧凑 AI 精选横幅 + 每日 AI 精选历史归档**：点击 `🤖 AI 精选并记录` 后以紧凑 3 卡展示，全文默认折叠绝不挤占下方清单；所有每日精选结果自动存入本地 SQLite，在 **`📅 每日 AI 精选记录`** 子页随时回看昨天/往日选的票至今实时涨跌。

### ② 我买了怎么管（持仓管家与加减仓教练）
- **后台静默持仓巡检（借鉴 [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading)）**：交易时段每 3 分钟纯规则检查全部实盘+模拟持仓（**0 Token 消耗**），触及止损/落袋/减仓/加仓/抬保本/盘中异动 ±3% 时自动推送飞书/企微/钉钉（30 分钟去重）；随时点 **`🩺 全持仓体检`** 一键生成简报。
- **小额佣金磨损预警**：当往返最低手续费占比 ≥ 0.8%（如 100 股 ¥0.73 低价 ETF 最低佣金 ¥1 占 1.36%）时自动醒目提醒凑单。
- **统一管理实盘自记持仓 + 模拟盘持仓**：点 **`➕ 记一笔我买的票`** 即可录入买入，支持记录 **加仓 / 减仓 / 卖出** 与完整流水，自动重算摊薄成本、手续费与已实现净盈亏。
- **5 态明确操作教练**：每只持仓一张大白话教练卡，顶部醒目指示灯：**`🔵 可顺势加仓`（铁律：只赢加、绝不亏补）/ `🟠 建议减仓一半` / `🟢 建议落袋卖出` / `🔴 立即止损卖出` / `🟡 安心持有`**，配套 **一键抬保本** 与 **AI 持仓诊断**。
- **内置盘前作战计划卡清单**（实时状态追踪）与 **10 万本金 A 股模拟盘**（T+1、5 道风控保险丝、自动巡检、预留 MiniQMT/PTrade 桥接）。

### ③ 看图与买前体检
- 分时图（含盘中买卖提示）+ 大白话 K 线（防重叠标记 + 悬停浮动解读）+ 简化缠论 + 买前 3 关安检 + 盘前作战计划卡（止损/买价/小目标虚线直接画在图上）。
- **`🤖 AI 模拟体检` & `🔴🔵 双模型对抗投票`**（并发调用正方多头与反方毒舌排雷官背靠背投票，规则裁判合成共识，命中硬排雷一票否决）。
- **多源情报与排雷**：融合免费东财资讯 + **东财官方公司公告直连** + **Tushare Pro（估值/限售解禁/A股备用日K/可选财务与资金流，并支持 6 项接口权限矩阵检测）** + **博查 Bocha** + **Tavily**。

### ④ 复盘与新闻
- 3 个整洁子页：`🌙 大盘温度与收盘复盘` / `🔥 自选与全网热议` / `📡 7×24 快讯与产业链拆解`（新增 **`🔬 自动深挖快讯真机会`**，自动对关联标的跑预算过滤与三关红绿灯体检，标记 `🟢 真机会·可试仓` vs `🔴 已涨高/破位·勿追` vs `💰 超预算`）。

### ⚙ 一站式配置中心（多模型自动分工！）
- **多模型管理与角色分工**：支持同时添加多个 OpenAI 兼容模型，并可按场景自动分工（`快选/快讯/复盘`、`深度体检/持仓/正方`、`红蓝对抗反方排雷官`）。
- **6 套 v0.6 专业级提示词**：内置 **ETF/个股分流框架、小额佣金磨损自检、反幻觉铁律**，彻底杜绝推理草稿泄露刷屏。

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

## 🔒 安全与隐私
- 服务**仅绑定 `127.0.0.1` 回环地址**，绝不向局域网或公网暴露端口。
- 所有数据与 API Key / Token / Webhook 仅保存在本机 `data/stock_pilot.db`（已加入 `.gitignore`），接口返回一律脱敏，编辑留空不会误覆盖已有密钥。

---

## 🙏 致谢与灵感
- 图表渲染：[TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) v4.2.3（Apache-2.0）
- 灵感参考：[sngyai/Sequoia-X](https://github.com/sngyai/Sequoia-X)（放量金叉/海龟阳线/RPS 相对强度）、[ArvinLovegood/go-stock](https://github.com/ArvinLovegood/go-stock)（每日操作计划与推荐回测）、[ZhuLinsen/alphasift](https://github.com/ZhuLinsen/alphasift)（代码硬排雷与行业桶去重）、[TradingAgents](https://github.com/TauricResearch/TradingAgents)（多空辩论排雷）、[liverpooler001/chanlun-02](https://github.com/liverpooler001/chanlun-02)（缠论规范化实现）

---

## 📄 开源协议
本项目基于 [MIT License](LICENSE) 开源。
