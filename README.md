# Stock Pilot（稳赚小助手）

> 面向 **A 股与场内 ETF 小白** 的极简选股、持仓教练与纪律工作台。  
> 核心理念：**选好标 · 算预算 · 管持仓 · 守纪律（不追高、不抄底、只赢加绝不亏补、破止损无条件走）。**

**纯 Python 3.9+ 标准库后端 + 本地 SQLite + TradingView Lightweight Charts，零第三方 `pip` 依赖，开箱即用。**

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python: 3.9+](https://img.shields.io/badge/Python-3.9+-green.svg)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)

> ⚠️ **免责声明**：本项目仅用于学习研究、技术分析训练与模拟交易演练，**不构成任何投资建议**。股市有风险，决策需独立判断，实盘请务必控制风险。

---

## 🧭 v2.2.0（Route B 清洁重生：回归 5 步清晰界面 + 精选三大实用增强）

> **继续暂停扩展自动交易/券商报单功能**：本版在干净稳定的 **v2.1.0 五步线性工作流** 底座上，移除了后续实验版引入的界面膨胀（10 层子菜单、启动遮罩、重复副本）、盘中信号死锁与 SQLite 冗余表膨胀，仅精炼合入 3 项真正实用的能力：
>
> 1. **全市场快照腾讯备源与广度断连保护**：接入 `backend/market_universe.py`（沪深交易所官方代码表 + 腾讯批量报价备源）到 `backend/market_snapshot.py`；热榜与核心指数支持腾讯兜底；当东财涨跌家数接口暂不可用时诚实显示 `⚠️ 广度暂不可用`，绝不误报 `0/100 冰点` 误导抄底。
> 2. **本机 45 条提示词库（`backend/prompt_library.py`）**：只读本机 `data/selection_library.json`（已清理外发钉钉/飞书指令），在 `① 买什么 → 📚 我的提示词库` 提供分类筛选、关键词搜索、全文预览、单条用当前模型执行与 SQLite 历史留档（Schema v24 `prompt_library_runs`）。
> 3. **安全数据库瘦身与冗余清理**：新增 `Database.cleanup_legacy_bloat()` 与 `POST /api/db/cleanup-bloat`（界面按钮 `🧹 清理冗余缓存`），安全清理历史实验版留下的 `review_journal` / `observations` / 过期 `kv_settings` 与旧 `kline_cache` 并执行 `VACUUM`，100% 保留实盘账户、持仓、自选、作战计划、事件流与模型/数据源配置。

---

## 🧭 v2.1.0（全面落地 6 大 TSP 借鉴模块 + 五步线性决策界面重构）

> **继续暂停扩展自动交易/券商报单功能**：本版完全基于 Python 3.9+ 标准库与本地 SQLite（零第三方 `pip` 依赖），全量落地 Tick Stock Panel 全部 6 项核心设计思路，并彻底重构为清晰的 **5 步决策界面**。
>
> - **全新 5 步线性界面逻辑**：`① 买什么`（数据健康横幅 + 四维打分 + 自定义规则草稿 + 情报决策树 + 大V鉴谎）→ `② 买多少`（统一聚合资金分配方案 + 同花顺云条件单参考卡 + 持久化守卫作战计划）→ `③ 持仓提醒`（实盘总资产/估值未知保护 + 持仓教练 + 持久化事件流 + 模拟守护）→ `④ 看图体检`（统一行情新鲜度标签 + 证据抽屉）→ `⑤ 复盘研究`（分栏复盘漏斗 + AI/推荐台账 + 回测防未来验证 & 滚动样本外 + 数据能力矩阵）。
> - **6 大借鉴模块全部落地**：
>   1. **统一 `QuoteFreshness` 状态机**：区分 `live / delayed / closed / historical / stale / missing / unknown`，午休与收盘后不再误报故障，严格拦截 `H22` 日期错配。
>   2. **SQLite 持久化事件与提醒历史（Schema v22 `alert_events`）**：分开记录 `POOL_ENTER / POOL_EXIT / BUY_SIGNAL / SELL_SIGNAL / DATA_ERROR / RE_TRIGGER`，仅 Webhook 成功返回才记为已送达。
>   3. **自定义规则草稿白名单引擎（`backend/rules_engine.py`）+ AI JSON 决策合同**：支持中文自然语言解析、字段/运算符/阈值白名单校验与零 `eval()` 求值；AI `strategy_pick` 解析为 `unverified` 时不污染历史。
>   4. **按用途数据能力矩阵（`GET /api/system/capabilities`）+ 顶部覆盖率横幅**：分别报告日线、实时价、全市场快照、公告、ETF 份额/PCF、日历、Tushare 与 Tavily 状态。
>   5. **回测可信度证据、防未来数据自检与滚动样本外（Walk-Forward OOS）**：输出 SHA-256 输入指纹，支持截断 + 未来扰动自动核验及分段训练/样本外验证。
>   6. **多策略四维打分拆解（趋势 / 量能 / 风险 / 资金）**：保留反对/风险理由与命中策略，同分/小样本维持中性 RPS 50。
> - **遗留审查项闭环**：`build_daily_capital_plan` 在持仓缺价时返回 `holdings_mv=None, total_assets=None, valuation_incomplete=True` 并保留 `last_valid_snapshot`；`operation_plans` 持久化 `allow_new_buy / buy_blocked_reason / daily_action / daily_badge / quote_freshness_json`，重新加载依然严格拦截。
> - **致谢**：部分设计思路参考开源项目 [Tick Stock Panel](https://github.com/shy3130/tick-stock-panel)（MIT License），均以纯 Python 标准库 + SQLite 独立重写实现。

## 🧭 v2.0.0（选股、持仓、盯盘与人工决策全面统一：H01–H42 全量闭环 + TSP 设计借鉴）

> **继续暂停扩展自动交易/券商报单功能**：本版聚焦消除不同页面之间的方向/预算/数量冲突，并吸收 `Tick Stock Panel` 优秀设计思路（逐标的行情状态、恢复后重提醒、AI 规则/结论防误判、回测逐日盯市与覆盖率披露）。
>
> - **统一买入许可与预算约束（H03–H07、H21、H23、H30–H32、H35、H41、H42）**：
>   - `generate_operation_plan()` 与 `evaluate_plan_live_status()` 统一输出并校验 `allow_new_buy` / `buy_blocked_reason`，`FORBID` / `SELL` / 过期 / 超预算时 `suggested_qty=0` 且关闭买入场景与 `IN_BUY_ZONE` 状态。
>   - `evaluate_holding_coach(..., budget_known=True)` 严格按账户实际现金判定加仓（0 现金绝不默认可加 1 手）。
>   - `build_daily_capital_plan()` 接入真实 `risk_cfg` 费率、单票仓位上限、显式 `budget_cap`、已持亏损禁补（只赢加）与过期行情拦截；`build_ths_condition_cards()` 同步复核候选新鲜度与资金计划暂停开仓状态，手动选股同步写入共享候选缓存。
> - **持仓净值保护与后台巡检一致性（H01、H02、H09、H10、H12、H22）**：
>   - `GET /api/holdings` 与资金计划遇行情失败标为 `UNKNOWN`，绝不用成本价覆盖当日有效资产快照或误报安心持有。
>   - `HoldingMonitor` 接入严格 `is_executable_quote()`、独立写回持仓最高价峰值（与持仓页一致），并按「触发 → 恢复 → 再触发」管理提醒状态。
>   - `is_executable_quote()` 严拒 `last_bar_date` 与实时 `market_time` 日期错配。
> - **AI 否定语义防误判、选股覆盖率与跟踪分母（H13–H15、H17–H20、H33、H37、H38）**：
>   - `_extract_picks_from_content()` 支持 JSON 合同、按句识别排除/空仓并删除空结果回填 Top 3；双模型共识与单模型结论严格识别否定语境（`不看多`、`不予放行`、`不建议试仓买入`）。
>   - `detect_sequoia_signals()` 不足 61 根 K 线返回 `ret_60d_pct=None`；`screen_recommendations()` 披露 `candidate_count / failed_count / stale_count` 并改用并列平均名次 RPS（全部同分中性 50）；AI 历史与推荐跟踪缺报价时留空 `None` 不伪造 0% 收益。
> - **回测可信度（H25、H26、H29）**：ETF 轮动改用信号次日开盘成交并逐日盯市计算回撤（完整捕获持有期下跌）；组合回测拒绝成交量 `None` 撮合。

## 🛡 v1.9.9（v1.9.6 复审 G01–G26 与 M02 全量闭环：在途资金全额预留 · 桥接协议严检 · 实盘风控隔离）

> **继续暂停扩展自动交易新功能**：本版按 `0273fd1` 增量审查完成全部 19 项失败点与 `M02` 升级门禁整改。
>
> - **资金预留与历史升级门禁（G01、G02、M02）**：新增 `real_account.account_version` 与 `order_intents.account_version`（Schema v21）；QMT 在途/部分成交/未知意图一律按全额 `est_amount` 预留，未对账同步的 `filled` 买单同样继续占用预留；历史升级遗留 `est_amount=0` 的在途买单在完成对账前自动拦截新开仓。
> - **QMT 桥接协议与实盘隔离（G04、G05、G17、G18、G20）**：HTTP 200 响应强检布尔型 `ok` 与 `dry_run`（空对象 `{}` 或缺 `dry_run` 一律按 `uncertain` 冻结）；`RiskGuard` 在 `qmt` 模式下独立使用 `holding_logs` 实盘当日盈亏并自动计入实盘持仓市值，彻底与模拟盘隔离；进程探活出现未知 `OSError` 时保守视为可能存活，绝不误回收 `claimed` 锁。
> - **行情时间戳、跨收盘门禁与参考卡缓存（G07–G10、G25、G26）**：`_fetch_tencent_daily_klines()` 提取 `qt[30]` 市场时间；`is_executable_quote()` 严拒非法非空 `market_time`；取价/选股完成后再次复核交易时段严禁跨收盘下单；`run_tick` 写入参考卡候选缓存且 `build_ths_condition_cards` 始终按实时可用现金过滤（零现金立即撤销买卡）；选股扫描全量标的计入 `planned_count`。
> - **ETF 份额与 PCF 完整性（G11、G12、G14–G16、G24）**：上交所 ETF 份额严拒跨页混日与总数漂移；深交所后续页缺失元数据立即拒收；`fetch_etf_pcf` 强制要求基金代码身份、有效交易日期与零重复股票成份代码。

## 🛡 v1.9.6（v1.9.3 复审 F01–F24 全量闭环：跨连接锁保护 · 在途资金预留 · 数据漂移与截断严检）

> **继续暂停扩展自动交易新功能**：本版仅完成 `v1.9.4 / v1.9.5 / v1.9.6` 全部缺陷整改与展示清晰度优化，不新增任何自动交易策略或实盘提交能力。
>
> - **v1.9.4 执行并发锁与盘后门禁（F01、F03、F05、F08、F09）**：
>   - `Database` 维护活跃实例注册表与 `condition_orders.claimed_by`（Schema v20），第二连接启动时绝不抢夺仍在活跃连接/存活进程上的 `claimed` 锁；`reserve_order_intent` 事务内纵深复核 `claimed` 状态与 `emergency_stop`。
>   - `AppContext.analyze_symbol()` 与推荐评分链路完整透传 `market_time`，确保盘中滞后行情在托管执行前被严格拦截。
>   - `_attach_protection_orders()` 按剩余未成交保护量（`remaining_qty` / `qty - filled_qty`）动态扩容，彻底修复部分止损后再加仓的欠保护问题。
>   - `POST /api/autotrade/run-now` 严格校验 `allow_after_hours` 布尔类型（字符串 `"false"` 返回 HTTP 400）；盘后模式即使显式开启演练也仅限模拟盘，严禁 `qmt` 外部桥接盘后下单。
> - **v1.9.5 资金预留、拒绝重试与状态轮询（F06、F07、F16、F17、F22、F23）**：
>   - 策略意图键支持 `:a{attempt_no}`，显式 `rejected` 保留历史审计记录并允许同日后续正常复检；启动恢复仅检查当前轮次意图或未终结在途意图，不被旧 `rejected` 误冻结。
>   - `reserve_order_intent()` 在 `BEGIN IMMEDIATE` 写锁内实时重读最新 `auto_max_daily_buys` 并校验 `est_amount` 在途买入资金预留，防止 QMT 模式下同轮多单超买。
>   - `autotrade_runs.planned_count` 改按去重标的集合统计；`get_status()` 复用买入参考卡缓存，不再重复触发 `screen_recommendations()`。
> - **v1.9.6 数据完整性、全量分页与界面说明（F11–F15、F19、F24）**：
>   - 篮子权重总和收紧至 `≤ 100.5%`、权重重合度硬拒绝 `> 100%`；深交所 ETF 份额提升默认页数预算（`max_pages=50`）并在分页中途检测日期/总数/页数漂移；上交所缺 `STAT_DATE` 拒用请求日补齐。
>   - PCF XML 校核 `<RecordNumber>` / `<TotalRecordNum>` 防截断；PCF JSON 校核基金代码身份；未显式指定日期的 PCF 查询同样命中当日缓存；停复牌按行指纹去重拒收重复分页。
>   - 条件单表补充 `needs_review` / `claimed` 标签及 `已成 / 余` 数量展示；ETF 份额表区分「已加载部分未命中」与「完整名单无此代码」。

## 🛡 v1.9.3（v1.9.0 复审 E01–E24 与 M01 全量闭环：执行校验 · 原子额度 · 故障恢复 · 真实 PCF 适配）

> **继续暂停扩展自动交易新功能**：本版按建议顺序完成 v1.9.1 / v1.9.2 / v1.9.3 全部整改，不新增无人值守策略。
>
> - **v1.9.1 执行校验与持仓生命周期（E05–E08、E19–E23、M01）**：
>   - `is_executable_quote()` 强制要求有效市场日期与当日匹配（移除缺日期放行例外），携带 `market_time` 时校验盘中延迟；`ashare_steady` / `etf_rotation` 选股托管统一接入该门禁；手动 `run-now` 默认遵守交易时段（除非显式传入 `allow_after_hours=true`）。
>   - `positions` 新增 `position_id` 与 `version`（Schema v19），`PaperBroker` 清仓同一事务内自动撤销旧仓保护单，策略与条件单卖出均校验 `expected_position_id`。
>   - 部分可卖卖出保护单保留 `remaining_qty` 并维持 `active`，待锁仓份额解锁后继续保护；升级迁移时缺少 `peak_at` 证据的活动回落止盈单自动置为 `needs_review`（不再用无来源旧峰值卖出）。
> - **v1.9.2 订单原子额度与故障恢复（E01–E04、E17、E24）**：
>   - `reserve_order_intent()` 在同一 `BEGIN IMMEDIATE` 写锁事务内复核并预留全账户每日新开仓上限，杜绝双实例争抢不同代码超限。
>   - 认领后预留异常自动释放 `claimed`；重启时自动恢复孤立 `claimed` 单据；显式 `rejected` 自动递增 `attempt_no` 保留历史并允许下轮正常复检；后置写盘异常同步计入 `autotrade_runs`。
> - **v1.9.3 数据完整性与真实交易所 PCF（E09–E16、E18）**：
>   - 停复牌校核原始 `count`；全市场快照改按代码 `fid=f12` 稳定排序、严检空末页/总数漂移/零重复代码；回测基准白名单拒绝不支持的基准代码。
>   - 沪市 ETF 份额按 `pageHelp` 全分页并拒绝日期不匹配响应；深市 ETF 份额改用 `CATALOGID=1105&selectJjlb=ETF` 提取中文名与分页状态。
>   - PCF 对接真实上交所（`downloadETF2Bulletin.do`）与深交所（`ETFDown/pcf_{code}_{YYYYMMDD}.xml`）公开路径，双市字段全解析、严检实得日期、权重范围/总和校验与跨日警告。

## 🚀 v1.9.0（D01–D30 增量复审闭环 + 全市场分层快筛 + 沪深300基准 + ETF 份额/PCF 篮子重合度）

> **暂停扩展自动交易功能**：本版本仅修复 v1.7.0 增量复审发现的 25 项安全/正确性缺陷，不新增任何自动交易策略或实盘自动化提交功能。
>
> **v1.7.1a / v1.7.1b / v1.7.2 安全与数据质量闭环（D01–D30）**：
> - **回落止盈单安全初始化（D26–D29）**：新增 `activated` / `activated_at` / `peak_at` 列（Schema v18）；行情超时或过期时绝不用激活价/旧价初始化峰值，仅在真实有效当日行情达标激活后才追踪回落。
> - **跨连接原子认领与预发送 `pending` 意图（D03–D05 / D24）**：`claim_condition_order()` 使用 `BEGIN IMMEDIATE` 原子置 `claimed`；`delete_condition_order()` 拒绝删除已认领/在途单；发送前强制落盘 `pending` 意图防双实例及写盘失败重发。
> - **模拟盘与 QMT 周期彻底隔离（D02 / D20）**：QMT 外部委托与条件单固定使用 `session_id=0`，重置模拟本金绝不导致 QMT 重复报单。
> - **每日新开仓额度保守统计（D06 / D07）**：`pending` / `partial` / `uncertain` / `submitted` / `filled` 买入意图全部占额，杜绝最坏成交超限。
> - **跨周期写回防护 & 覆盖率 & QMT 显式拒绝（D08–D10 / D21）**：卖出传 `expected_session_id`，峰值更新改用 `UPDATE ... WHERE EXISTS(session_id)`；自选扫描异常计入 `autotrade_runs`；桥接 HTTP 400/401/403/422 JSON 明确拒绝归类为 `rejected`（非 `uncertain`）。
> - **行情日期门禁、停复牌 9501 与公告校验（D11–D16 / D22–D23 / D30）**：新增 `is_executable_quote()` 拦截昨日收盘价与未来日期；主源过期自动继续尝试备源；停复牌升级为 `(MARKET="全部")(DATETIME='YYYY-MM-DD')` + 多页遍历 + `v2` 缓存隔离；东财/巨潮公告与龙虎榜严检业务状态绝不把错误当空集缓存；决策树缺价/过期统一 `suggested_qty=0` 且禁入 `actionable`。
> - **回测口径（D17 / D18）**：支持买入日收盘确认止损并排队次日开盘成交（严格 T+1）；拒绝显式零成交量撮合。
>
> **v1.8 市场覆盖与基准对照**：
> - 新增 [backend/market_snapshot.py](./backend/market_snapshot.py)：分页拉取全市场 A 股/ETF 快照（失败/残缺批次绝不覆盖上次完整快照）+ ST/停牌/零量/流动性/预算分层过滤。
> - 组合回测默认支持独立 **沪深300指数（`000300`）** 基准对照与样本来源/复权/单位溯源元数据。
> - 增强 `fetch_szse_month_calendar()` 缺行、重日与交易标志完整性硬校验。
>
> **v1.9 ETF 份额规模与 PCF 申赎篮子重合度**：
> - 新增 [backend/etf_data.py](./backend/etf_data.py)（纯标准库实现，参考 `simonlin1212/a-stock-data`，Apache-2.0）：上交所/深交所 ETF 份额规模分日期返回（单位 `万份`，深交所不冒充历史日期，明确份额增减≠净流入）；ETF PCF 申赎篮子解析（剔除现金占位行、保留替代标志）与成份股/权重重合度计算。

## 🛡 v1.7.0（v1.6 复审 C01–C19 全量闭环 + a-stock-data P0/P1 多源行情升级）

> **执行保护（v1.6.1）**：
> - **委托意图幂等与跨轮/重启防重发（C01/C02）**：新增 `order_intents` 表，策略单收到 `submitted` / `partial` / `uncertain` 后持久化冻结，下一轮及重启后绝不重复提交。
> - **原子认领与模拟周期复核（C08/C14）**：新增 `claim_condition_order()` 与 `PaperBroker.place_order(expected_session_id=...)`；取价期间发生重置或取消立即放弃执行（0 笔成交）。
> - **部分成交中间态 & 保护单自动扩容（C13/C16）**：区分 `partial` 状态并记录 `filled_qty` / `remaining_qty`；同一持仓增仓后活动止损/止盈单自动同步扩容覆盖总仓位。
> - **行情质量、硬排雷与异常传播（C03/C04/C05/C06/C07/C15/C19）**：`is_stale_quote()` 校验末根 K 线市场日期；选股硬排雷强制覆写 `action='FORBID'` 且托管层双检；公告/龙虎榜适配器支持 `raise_on_error=True`，HTTP 超时不误判 pass；持仓峰值拒绝被旧行情污染；热缓存命中仍实时重算最新账户现金；运行统计预先登记计划标的集合。
>
> **绩效口径（v1.6.2）**：
> - 组合回测修正平盘回撤持续天数（C09）、收盘确认卖出改为次日开盘成交（C10）、入场成交率与期末未平仓分离（C11）、样本外首日盈亏与样本内末日权益衔接（C17）；信号归因过滤窗口外历史日期（C12），未知发布时间留空不拉低平均延迟（C18）。
>
> **多源行情与官方核验（v1.7，参考 [simonlin1212/a-stock-data](https://github.com/simonlin1212/a-stock-data)，Apache-2.0，纯标准库零新依赖）**：
> - 修复腾讯旧日线接口 HTTP 501，迁移至 **`/appstock/app/newfqkline/get`**（严格校验 `qfqday`、万元转元、去重升序截取）。
> - 新增 **同花顺公开日线备用源**、**腾讯批量报价交叉核验**、**巨潮资讯（CNINFO）官方公告适配器**、**停复牌查询接口** 与 **深交所月历只读校验接口**（缺月绝不覆盖内置日历）。

## 🚀 v1.3 – v1.6 全面演进（交易日历 / 三项对账 / 组合级回测 / 情报归因 / 模块化备份）

> **本轮一次性落地**：
> - **v1.3 运行与账务可靠性**：
>   - [backend/calendar_cn.py](./backend/calendar_cn.py)：内置北京时间（`Asia/Shanghai`）与 2025–2027 年 A 股法定节假日休市集合；未知年份保守停止自动解锁与推进。
>   - [backend/reconcile.py](./backend/reconcile.py)：每日三项账务恒等式对账（现金恒等式 / 持仓数量恒等式 / 清仓损益恒等式），出现差额自动阻断模拟盘新开买单并保留原始流水。
>   - `iter_active_condition_orders()` 游标分页彻底消除 >100 条截断；新增 `autotrade_runs` 持久化每轮 `run_id`、覆盖率、过期/异常标的，重启不丢失。
> - **v1.4 策略实验室（组合级逐日回测）**：
>   - [backend/backtest.py](./backend/backtest.py)：共享单一资金池（绝不超用本金）、确定性 `(-score, code)` 排序、收盘信号次日开盘成交、严格 T+1、完整逐日净值与回撤持续天数、基准缺失显示「不可计算」、样本内/样本外（OOS）拆分。
>   - 内置 `¥1,000 / ¥5,000 / ¥10,000 / ¥100,000` + `大同ETF免5 vs 国信默认` + `滑点 0 vs 15 bps` 6 组一键对照实验。
> - **v1.5 AI 与 A/B/C 情报来源可追溯归因**：
>   - [backend/intel_eval.py](./backend/intel_eval.py)：记录每次信号（含 `blocked` / `ai_opposed`）并追踪 1/3/5/10/20 日表现与 MAE；按 `tech_only` / `tech_news` / `tech_news_x` 对比情报增量价值；新增 `api_usage_daily` 渠道日配额降级与 `redact_sensitive()` 凭据脱敏。
> - **v1.6 工作台文案收敛、前端模块化与在线热备**：
>   - 拆分独立 [web/lab.js](./web/lab.js) 承载策略实验室、归因审计、对账与运行记录；品牌升级为 **Stock Pilot · 投资研究与盯盘助手 v1.6**；新增 SQLite WAL 一致性在线热备接口 `POST /api/db/backup` 与 `SCHEMA_VERSION = 16`。

## 🛠 v1.2.1 可靠性与账务修复（17 项专项审查全绿 · 51/51 回归通过）

> **v1.2.1 关键修复**：
> - **执行模式与模拟周期严格隔离（A01/A02）**：`condition_orders` 绑定 `broker_mode` 与 `session_id`；切换模拟/桥接模式绝不混用旧单；重置模拟本金原子归档旧模拟周期未终结条件单。
> - **委托回报 4 态机 & 回执未知冻结（A03/A04/A05）**：明确区分 `filled` / `submitted` / `dry_run` / `uncertain` / `rejected`；仅确认成交才激活卖出保护单；超时/网络异常立即冻结防重复报单；演练模式绝不发“成交”通知。
> - **统一风控与行情质量门禁（A06/A07/B04）**：条件单与策略单共享同一每日新开仓上限；新增 `is_stale_quote()` 统一拦截旧缓存/过期行情，拒绝成交或刷新跟踪峰值。
> - **推荐引擎契约修复与错误可见化（A08/A09）**：修正 `AutoTradeEngine` 与 `build_ths_condition_cards` 对 `screen_recommendations(ctx, ..., max_budget=...)` 的调用签名；选股服务失败时显式展示异常卡片，不再与“今日无信号”混淆。
> - **SQLite 原子事务与精确买费分摊（B05/B06）**：`Database.transaction()` 保证 `PaperBroker` 扣现/持仓/订单原子写入、异常整笔回滚；`positions.remaining_buy_fee` 按批次比例分摊买费，清仓后累计已实现损益与现金净变动严丝合缝。
> - **决策树、体检与回测正确性（B01/B02/B03/B07/B08）**：零现金严格返回不可买（`suggested_qty=0`）；公告/基本面/龙虎榜拉取失败标为“未完成核验”不进可执行区；持仓体检明示“应查/成功/失败”绝不虚报安心持有，推送成功后才进入去重期；回测收盘信号改为次日开盘成交并标注“固定样本规则演示”；情报树同渠道同源去重不刷热度。

## ✨ v1.2 核心功能（🤖 自动交易托管 + 大同 ETF 免 5 + 同花顺云条件单 + Windows QMT 桥接）

> **v1.2 升级亮点**：
> - **💰 券商专属费率预设（默认：大同证券 ETF 免 5）**：内置 `大同证券（ETF免5·万1最低¥0.01）`、`国信证券（默认·ETF最低¥0.5）`、`自定义费率` 模板，全站持仓教练/保本价/模拟盘/条件单卡片实时联动（彻底消除 100 股低价 ETF 的误报佣金警告）。
> - **🤖 自动交易托管中心（Tab ② → 自动交易托管）**：默认 `auto_pilot_enabled=False` + `broker_mode=paper`（安全第一！），支持一键重置 `¥1,000 / ¥5,000 / ¥10,000 / ¥100,000` 模拟盘本金、每 30 秒检查 **回踩买入 / 硬止损 / 回落止盈** 条件单、自动买入后自动挂载止损与止盈保护单、自动 T+1 解锁、全程过 5 道硬风控保险丝 + 审计日志。
> - **📱 同花顺 App 云条件单参数卡**：为你的真实持仓与绿灯精选一键生成可直接照填进手机同花顺 App 的「止盈止损 / 回落卖出 / 股价条件买入」参数卡（云端托管，不盯盘、关机也生效）。
> - **🪟 Windows MiniQMT / 国信 iQuant 桥接模板**：新增 [bridges/qmt_bridge_server.py](./bridges/qmt_bridge_server.py)（默认 `--dry-run` 演练模式，显式 `--live` 才调用 `xtquant` 下单）及 [bridges/README.md](./bridges/README.md) 分步指南，方便未来用 Windows 电脑平滑升级全自动实盘。

## ✨ v1.1 核心功能（🎓 新手实景引导与全功能百科 + 全渠道情报决策树）

> **v1.1 升级亮点**：
> - **🎓 可重开新手引导（右上角随时重看）**：
>   - **10 步实景聚光灯导览**：自动切换页签并高亮真实模块，逐一讲清「**📌 这是什么 / 👀 看什么 / ⭐ 重点关注**」，关闭自动记住进度、下次可断点续看；
>   - **🗓️ 新手每日 3 分钟路线图**：盘前 / 盘中 / 盘后极简行动清单 + 4 条保命铁律；
>   - **📘 每个按钮与列表全解百科**：可搜索、按页签筛选（一键只看当前页按钮说明！），覆盖全站 30+ 个核心按钮、卡片、表格列与信号灯。

> **v1.0 里程碑升级**：
> - **🌳 全渠道情报决策树（新增顶层 Tab）**：完整的 4 阶段可视化树形链路：**① 5 渠道原始展示**（7×24快讯 / 5平台热搜 / X与微博实盘 / 东财妙想 / 大盘资金）➔ **② 跨渠道共振行业枝干**（点选任意枝干联动高亮上下游！）➔ **③ 4 道量化分析漏斗**（资金门槛 / 三关红绿灯 / 研报龙虎榜排雷 / 共振度）➔ **④ 最终决策叶子节点**（`🟢 可执行` / `🟡 观察` / `🔴 拦截避坑`），配套 **`🤖 AI 决策树总评`**。
> - **🐦 免 Cookie 自动检索 X / 微博**：彻底剔除已失效的 `X auth_token/ct0`、`同花顺问财 Cookie` 与 `雪球 Cookie`，改用 **Tavily（免费 1,000 次/月）** 自动检索 `x.com` 和 `weibo.com` 公开实盘动态（同时保留 X 官方 API v2 / RSSHub 镜像作为进阶直拉选项）。

> **v0.9 升级亮点（吸取 [run-bigpig/jcp](https://github.com/run-bigpig/jcp) 精华）**：
> - **🔥 全网社交热搜雷达（Tab ④）**：并行聚合 **新浪微博热搜 / 百度热搜 / 今日头条 / B站热搜 / 抖音热榜** 5 大免费平台（免登录直连，5 分钟缓存），自动筛出 A 股财经/行业热点并映射候选 ETF 与代表股，附带热搜前 5 防追高警示。
> - **📑 券商研报 + 🐉 龙虎榜防游资接盘（Tab ③）**：东财免费接口直连，自动附带个股最新券商评级与近 10 日龙虎榜净买卖额（净卖出 ≥ 2,000 万自动黄灯提醒）。
> - **🧠 单股隔离 AI 长期记忆（Tab ③ & 持仓教练）**：每只股票/ETF 独立记录历史 AI 结论、当时价与止损线，下次诊断自动对比涨跌并防止自相矛盾。
> - **🕵️ 微博博主直拉鉴谎 & 快捷登录态抽屉**：支持输入新浪微博数字 UID / 主页链接直拉原创微博鉴谎，并在 Tab ① 内置快捷登录态保存/测试抽屉。
> - **🛠 配置中心体验修复**：彻底拆清「**保存**」与「**测试连通**」按钮（修复旧版重绘导致测试结果不可见的 Bug）；所有密钥框改用 `secret-mask` 遮蔽样式，彻底告别 Chrome「要保存密码吗？」弹窗；修复东财妙想盘前测试误报空结果。

> **v0.8 升级亮点**：
> - **🕵️ X (Twitter) / 大V实盘鉴谎与跟单体检（Tab ① 新子页）**：
>   - **第一关（6 维鉴谎）**：引流与杀猪盘红线 / 真实 K 线时间戳马后炮核验 / 自称买价区间核验（防P图） / 止损与仓位透明度 / 标的流动性排雷 / 本机历史打假台账胜率，并支持 **`🤖 叠加 AI 识破套路`**（调用反方排雷模型）。
>   - **第二关（反接盘标的体检）**：自动提取推文中的 A 股/ETF 代码，逐只跑本机三关红绿灯 + 硬排雷 + 真实剩余可用现金与仓位上限校验，直接标出 **`⛔ 别跟 / ⏳ 已经晚了·别追高 / 💰 买不起 / 🟢 体检通过·可轻仓关注`**。
>   - **安全多模式接入 X**：支持用户本机填写 X 登录态（`auth_token + ct0`，不存密码）、官方 API v2 Bearer Token、自定义 RSSHub 镜像；同时也提供**免登录万能推文粘贴模式**（兼容 X / 雪球 / 淘股吧 / 微信群）。
>   - **大V历史喊单打假台账 & 实时胜率榜**：自动记录喊单参考价并跟踪扣除手续费后的真实涨跌，谁真谁假跑两周就知道！

> **v0.7 升级亮点**：
> - **🧭 今日具体操作与真实资金分配方案（Tab ① 首屏）**：不再把预算当成“每天都有 ¥1,000”，而是基于**真实剩余可用现金 + 现有持仓 + 大盘仓位上限**，一眼回答 4 个最实际的问题：① 昨天买的今天怎么处理；② 今天买哪只、买几手、花多少钱（不够仓位上限/没绿灯时直接劝你管住手！）；③ 剩下的现金怎么放（防守子弹 + 国债逆回购 / `511990`、`511880` 货币 ETF）；④ 按总资产和浮盈亏趋势给动态建议。
> - **💰 实盘总资产与浮动金额趋势仪表盘（Tab ②）**：自动维护 `real_account`（本金/现金随实盘买卖自动扣减与回流，支持随时存入/取出/校准）与每日快照 `real_equity_snapshots`，渲染 **TradingView Lightweight Charts 浮动总资产趋势图**（总资产实线 vs 投入本金虚线）+ 每日快照台账。
> - **🔍 全市场自然语言问句选股（东方财富妙想 / 同花顺问财）**：内置 **东方财富智能选股（免登录直连，覆盖 5,000+ A 股与 ETF）**，同时在配置中心支持选填东财 `QgqpBId` 与同花顺问财 `Cookie`，查询结果自动按当前真实剩余现金过滤并跑本机三关红绿灯排雷！
> - **🐛 页面展示优化**：修复推荐清单表格 `核心理由` 列不换行导致覆盖 `止损/目标` 与操作按钮的 CSS 溢出问题，修正跟踪台账表头列对齐。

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
