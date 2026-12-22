# Stock Pilot（稳赚小助手）

> 面向 **A 股与场内 ETF 小白** 的极简选股、持仓教练与纪律工作台。  
> 核心理念：**选好标 · 算预算 · 管持仓 · 守纪律（不追高、不抄底、只赢加绝不亏补、破止损无条件走）。**

**纯 Python 3.9+ 标准库后端 + 本地 SQLite + TradingView Lightweight Charts，零第三方 `pip` 依赖，开箱即用。**

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python: 3.9+](https://img.shields.io/badge/Python-3.9+-green.svg)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)

> ⚠️ **免责声明**：本项目仅用于学习研究、技术分析训练与模拟交易演练，**不构成任何投资建议**。股市有风险，决策需独立判断，实盘请务必控制风险。

---

## ✨ v0.5 核心功能（4 步极简导航，打开 3 秒上手）

### ① 选什么买（默认首页）
- **首屏黄金区「今日最稳 Top 3 大卡」**：按你的真实入场资金（`¥1,000 / ¥3,000 / ¥5,000 / ¥10,000 / 不限`）自动淘汰买不起 1 手的高价股（如 ¥1,000 不选茅台），直接摆出最稳 3 张大卡（含 1 手门槛、可买几手、硬止损、小目标、核心理由、`✅ 我买了` 与 `🔍 看图体检` 按钮）。
- **新增 Sequoia-X 稳健形态策略（`🌊 红杉放量·RPS`）**：吸取 [sngyai/Sequoia-X](https://github.com/sngyai/Sequoia-X) 精华（**均线金叉温和放量 + 海龟 20 日真阳线防诱多突破 + 欧奈尔 60 日横向 RPS 相对强度百分位**），严格剔除高危打板策略并保留不追高红线。
- **稳健 ETF 质量动量轮动 + 大盘防守开关 + 代码级硬排雷（≤35 分封顶）+ 行业桶去重**。
- **紧凑 AI 精选横幅 + 每日 AI 精选历史归档**：点击 `🤖 AI 精选并记录` 后以紧凑 3 卡展示，全文默认折叠绝不挤占下方清单；所有每日精选结果自动存入本地 SQLite，在 **`📅 每日 AI 精选记录`** 子页随时回看昨天/往日选的票至今实时涨跌。

### ② 我买了怎么管（持仓管家与加减仓教练）
- **统一管理实盘自记持仓 + 模拟盘持仓**：点 **`➕ 记一笔我买的票`** 即可录入买入，支持记录 **加仓 / 减仓 / 卖出** 与完整流水，自动重算摊薄成本、手续费与已实现净盈亏。
- **5 态明确操作教练**：每只持仓一张大白话教练卡，顶部醒目指示灯：**`🔵 可顺势加仓`（铁律：只赢加、绝不亏补）/ `🟠 建议减仓一半` / `🟢 建议落袋卖出` / `🔴 立即止损卖出` / `🟡 安心持有`**，配套 **一键抬保本** 与 **AI 持仓诊断**。
- **内置盘前作战计划卡清单**（实时状态追踪）与 **10 万本金 A 股模拟盘**（T+1、5 道风控保险丝、自动巡检、预留 MiniQMT/PTrade 桥接）。

### ③ 看图与买前体检
- 分时图（含盘中买卖提示）+ 大白话 K 线（防重叠标记 + 悬停浮动解读）+ 简化缠论 + 买前 3 关安检 + 盘前作战计划卡（止损/买价/小目标虚线直接画在图上）。
- **`🤖 AI 模拟体检` & `⚔️ 多空辩论排雷`**（顶部下拉可随时切换已配置的多模型）+ 多源情报排雷（东财 + 可选 Tushare Pro / 博查 / Tavily）。

### ④ 复盘与新闻
- 3 个整洁子页：`🌙 大盘温度与收盘复盘` / `🔥 自选与全网热议` / `📡 7×24 快讯与产业链拆解`。

### ⚙ 一站式配置中心（支持多模型！）
- **多模型管理**：支持同时添加多个 OpenAI 兼容模型（如 `智谱 glm-4-flash 免费` + `DeepSeek Chat` + `阿里云百炼`），一键切换默认、单独测试、编辑、删除；在选股与看盘页可随时下拉切换。
- **推理模型防泄露与防截断修复**：自动剥离 `<think>` 块，绝不把长篇 `reasoning_content` 思考草稿当正文刷屏；若推理模型思考超时未出正文，自动给出量化 Top 3 保底结论并提示切换非推理模型。
- **清晰指引**：每个模型平台与增强数据源（Tushare Pro / 博查 Bocha / Tavily / 飞书·企微·钉钉推送）均标明用途、免费额度、2 步获取步骤与直达链接。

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
