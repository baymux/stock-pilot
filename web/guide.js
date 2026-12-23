/* -*- coding: utf-8 -*-
 * Stock Pilot v1.1 — 🎓 新手实景互动导览 & 全功能按钮/列表百科
 * 支持：
 *   1. 首次打开温和提示（关闭后永不烦人，随时从右上角「🎓 新手引导」重开）
 *   2. 10 步实景聚光灯导览（自动切页、高亮真实元素、记住进度可断点续看）
 *   3. 新手每日 3 分钟标准路线图（盘前 / 盘中 / 盘后）
 *   4. 全站每个按钮、卡片、列表列的 searchable 全解百科（展示什么 / 看什么 / 重点关注）
 */
(function () {
  "use strict";

  const KEY_SEEN = "sp_guide_seen_v1";
  const KEY_STEP = "sp_guide_step_v1";

  const TOUR_STEPS = [
    {
      tab: "recommend",
      selector: ".topbar",
      title: "顶部导航栏与全局安全护栏",
      what: "这里是整个助手的总控制台：中间 5 个页签对应「选股 ➔ 看全局 ➔ 管持仓 ➔ 看图体检 ➔ 复盘新闻」；右侧是你随时要用的预算、配置、词典、新手引导和急停开关。",
      look: "每天先从「① 选什么买」或「🌳 情报决策树」进入；看不太懂术语点「? 词典」；想复习任何按钮点「🎓 新手引导」。",
      focus: "「🛑 急停」是最后保险丝：一旦市场暴跌或你情绪上头，点一下立刻锁死全部模拟买入和自动巡检，先保命再思考。",
    },
    {
      tab: "recommend",
      selector: "#tab-recommend .card:first-child",
      title: "预算、大盘温度灯与 6 大策略按钮",
      what: "控制「用多少钱选、在什么大盘环境下选、用什么策略选」。包含预算按钮、右上角大盘温度灯、6 种策略（稳健ETF轮动/稳健A股精选/红杉放量·RPS/短线/中线/新闻）、资产过滤和「🤖 AI 精选并记录」。",
      look: "先看右侧「大盘温度灯」（防守/震荡/偏强决定总仓位上限）；小白首选「🏆 稳健ETF轮动」（免印花税、最低 0.5 元佣金）；想买个股点「🏛️ 稳健A股精选」。",
      focus: "小资金（如 ¥1,000）买 A 股时，一买一卖最低佣金约 10 元（买 ¥500 票光手续费就占 2%！），优先选 ETF 划算很多。",
    },
    {
      tab: "recommend",
      selector: "#capitalPlanCard",
      title: "今日具体操作与资金分配方案",
      what: "全站最实用的决策卡！它不假设你每天都有新预算，而是读取你账本里的「真实剩余现金 + 昨天买的持仓 + 大盘仓位上限」算出今天到底该干嘛。",
      look: "分 4 块看：① 昨天买的今天继续拿还是卖；② 今天买哪只、买几手、预计花多少钱；③ 剩下的现金怎么放；④ 根据总资产浮盈亏给你的建议。",
      focus: "当卡片提示「✋ 今日最稳做法：暂时不买新票！」时，代表没绿灯或买完会超过风控仓位——管住手空仓等待，就是最赚钱的操作！",
    },
    {
      tab: "recommend",
      selector: "#top3Cards",
      title: "今日最稳 Top 3 大卡 & 全部候选清单",
      what: "Top 3 把买得起、不追高、已排雷的前 3 名直接摆出来；下方「全部候选清单」展示完整评分、1手门槛、信号灯、核心理由、硬止损和小目标。",
      look: "先看信号灯（🟢 建议买入 / 🟡 持有观察 / 🔴 禁止买入），再看「1手门槛」确认你买得起几手，最后核对「硬止损」和「小目标」。",
      focus: "不要只看得分高就买！哪怕 98 分，如果信号灯是「🟡 持有观察」或「🔴 禁止买入」，说明位置还不合适，要等绿灯再出手。",
    },
    {
      tab: "recommend",
      selector: "#recSubtabs",
      title: "全市场问句选股、X/大V鉴谎与回测台账",
      what: "这排 5 个子页签分别是：① 全部候选清单；② 全市场问句选股（东财妙想 5,500+ 标的）；③ X/大V鉴谎与体检（自动搜 X/微博 + 6维防杀猪盘）；④ 每日 AI 精选记录；⑤ 120天回测与跟踪台账。",
      look: "想自己挖低价绩优股点「全市场问句选股」；在 X/微博看到有人喊单先丢进「X/大V鉴谎与体检」验真伪；想验证策略靠不靠谱看「120天回测」。",
      focus: "「每日 AI 精选记录」和「大V打假台账」会自动跟踪后续真实涨跌——跑两周就能看清谁是真水平、谁是马后炮！",
    },
    {
      tab: "tree",
      selector: "#treeChannelsGrid",
      title: "🌳 全渠道情报决策树（展示 ➔ 汇总 ➔ 分析 ➔ 结果）",
      what: "一页看懂全网消息如何一步步筛成最终动作：① 5 渠道原始采集（7×24快讯 / 5平台热搜 / X与微博 / 东财妙想 / 大盘资金）➔ ② 跨渠道共振行业枝干 ➔ ③ 4 道量化漏斗 ➔ ④ 买/等/避 3 列叶子节点。",
      look: "重点看第 ② 层「多渠道共振」最多的行业枝干——点一下任意行业卡片，上下游会自动联动高亮，只看它相关的消息与标的！",
      focus: "消息多 ≠ 能直接买！一定要看到最底层第 ④ 层，只有同时过了「买得起 + 三关不追高 + 无硬雷」才会落进绿色「可执行」列。",
    },
    {
      tab: "holdings",
      selector: "#realAssetDashboard",
      title: "我的实盘浮动总资产与金额趋势图",
      what: "记录你真正的钱！顶部 5 格 KPI 实时展示：浮动总资产、累计净盈亏、实盘持仓市值（仓位%）、真实剩余现金、累计投入本金；下方每天自动画 1 个点形成你的资金曲线。",
      look: "关注「当前仓位」有没有超过大盘上限，以及「累计净盈亏」是否接近 -3% 防守线。往券商转钱或取钱时点「💳 存入 / 取出 / 校准资金」。",
      focus: "平时记实盘买入/加仓/卖出时，现金会自动扣减或回流，不用手工算账；虚线是投入本金，实线在虚线上方说明整体在赚钱！",
    },
    {
      tab: "holdings",
      selector: "#holdingCoachCards",
      title: "持仓加减仓教练 & 0 Token 后台静默盯盘",
      what: "把你「实盘自记」和「模拟盘」的每只持仓做成一张大白话教练卡，顶部用 5 色灯直接告诉你是加、减、卖、止损还是拿着不动，底部还保留完整操作流水。",
      look: "看每张卡的「净盈亏（含费）」「止损 / 保本」价和黄色「佣金磨损提醒」。点右上角「🩺 全持仓体检」可一键扫描全部持仓。",
      focus: "死守两条铁律：① 只赢加、绝不亏补（浮亏未破止损严禁补仓摊平越套越深）；② 浮盈达到触发线立刻点「🛡 抬保本」锁住不亏！",
    },
    {
      tab: "chart",
      selector: "#tab-chart .chart-layout",
      title: "看图、作战计划卡、3 关安检与多源情报",
      what: "点任何股票/ETF 的「看图」都会来到这里：左侧是分时/日K/60分/30分图（含均线、缠论箱体、K线大白话解读）；右侧是盘前作战计划卡、3关安检、AI模拟体检、双模型对抗、AI长期记忆和研报/公告/龙虎榜。",
      look: "买前必做 3 步：① 看左图 K 线是否刚大涨或破位；② 点「✨ 生成作战卡」把买价/止损/小目标画在图上；③ 看右侧「多源情报与排雷」有没有利空公告或龙虎榜大额净卖出。",
      focus: "拿不准时点「🔴🔵 双模型对抗」——让正方多头和反方毒舌排雷官背靠背吵一架，命中硬排雷一票否决；下方「🧠 AI长期记忆」会记住上次结论方便复盘。",
    },
    {
      tab: "review",
      selector: "#revSubtabs",
      title: "收盘复盘、全网 5 平台热搜与 7×24 快讯深挖",
      what: "每天收盘后花 2 分钟看的总结区：包含 ① 大盘温度与收盘复盘（四大指数/涨跌家数/领涨领跌/打卡日记）；② 全网社交热搜（微博/百度/头条/B站/抖音）；③ 自选与东财热议；④ 7×24 快讯与产业链拆解。",
      look: "看全市场温度计是不是「冰点」或「过热」，去「🔥 全网社交热搜」看大众都在聊哪些财经热词，在「7×24 快讯」点「🔬 自动深挖真机会」看有没有三关全过的标的。",
      focus: "热搜排名前 5 的热门概念往往已经情绪高潮、散户扎堆——看热搜是为了提醒自己「别追高站岗」，而不是冲进去接盘！",
    },
  ];

  const HANDBOOK_ITEMS = [
    // 顶部全局
    { cat: "topbar", label: "① 选什么买 / 🌳 情报决策树 / ② 我买了怎么管 / ③ 看图与体检 / ④ 复盘与新闻", what: "主导航 5 大页面。", look: "按日常顺序使用：决策树看全网 ➔ 选什么买定标的 ➔ 看图体检确认 ➔ 买了去持仓管理 ➔ 盘后复盘。", focus: "新手不必每个页签都点，每天只看「① 选什么买」顶部方案 +「② 我买了怎么管」就够了。" },
    { cat: "topbar", label: "💰 预算：¥xxx", what: "显示当前设置的参考入场资金。", look: "点击可直接跳转配置中心修改预算、默认止损线、保本触发线和小目标止盈比例。", focus: "实盘记账后，系统会优先以你「② 我买了怎么管」里的真实剩余现金为准。" },
    { cat: "topbar", label: "⚙ 配置中心", what: "统一管理 4 大设置：预算与纪律、多 AI 大模型与角色分工、7 个可用数据源（Tushare/博查/Tavily/东财/X Bearer/RSSHub/微博）、群机器人推送与 7 套提示词。", look: "每个卡片都有独立的「保存」和「测试连通」按钮，不填任何 Key 也能使用内置免费底座。", focus: "推荐把不同模型分工：快模型跑复盘快讯，强模型跑深度体检，另一个模型当红蓝对抗反方排雷官。" },
    { cat: "topbar", label: "? 词典 / 🎓 新手引导", what: "「? 词典」查 MA20、BIAS20、MACD、VCP 等术语大白话；「🎓 新手引导」就是本窗口，含 10 步实景导览与全部按钮百科。", look: "任何时候关掉引导都可以点这里重新打开，并自动记住上次看到的导览步骤。", focus: "看到看不懂的词立刻查，不要猜着下单。" },
    { cat: "topbar", label: "🛑 急停：关 / 开", what: "全局一键紧急刹车开关。", look: "变成红色「已急停」后，顶部会挂红条横幅，锁定全部模拟下单与自动巡检。", focus: "大盘暴跌、连续亏钱或心情烦躁时立刻点开急停，强迫自己冷静。" },

    // ① 选什么买
    { cat: "recommend", label: "💰 我的预算快捷钮 + 自定义输入 + 改预算", what: "一键切换筛选资金门槛（¥1,000 / ¥3,000 / ¥5,000 / ¥10,000 / 不限）。", look: "改完后会自动重新扫描并淘汰买不起 1 手（100股）的高价股。", focus: "绝不要超额设置预算，只用亏得起、不影响生活的闲钱。" },
    { cat: "recommend", label: "大盘温度徽章（如 🟡 震荡轻仓）", what: "根据沪深300ETF 相对 60 日线和均线趋势自动判定当前大盘环境。", look: "直接决定了系统允许的「总仓位上限」（如防守 20% / 震荡 40% / 偏强 60%）。", focus: "大盘弱势防守期，就算个股看着不错也只做轻仓或红利/黄金/国债防守。" },
    { cat: "recommend", label: "6 大策略按钮（稳健ETF / 稳健A股 / 红杉放量·RPS / 短线 / 中线 / 新闻）", what: "切换不同选股算法：「稳健ETF轮动」用质量动量×R²；「稳健A股精选」扫低价蓝筹+东财盈利A股；「红杉放量·RPS」看放量金叉/海龟真阳线/60日相对强度。", look: "右侧「全部 / 仅ETF / 仅A股」可过滤品种，点「稳健A股精选」会自动切到「仅A股」。", focus: "新手本金 ≤ ¥3,000 时优先用「🏆 稳健ETF轮动」，ETF 免印花税且最低佣金仅 0.5 元。" },
    { cat: "recommend", label: "模型下拉框 + ↻ 刷新 + 🤖 AI 精选并记录", what: "随时切换本次调用的大模型；「刷新」重新拉实时行情；「AI 精选并记录」让 AI 从你买得起的候选里挑 Top 3 并自动归档历史。", look: "AI 结果默认以紧凑 3 卡显示，不挤占下方表格；完整长文可展开查看。", focus: "一定要隔几天去「📅 每日 AI 精选记录」回看涨跌，检验哪个模型挑得更准。" },
    { cat: "recommend", label: "🧭 今日具体操作与资金分配方案（大蓝卡）", what: "全站核心指挥卡，直接读取你的真实账户现金、持仓与大盘上限。", look: "左边看「① 昨天买的今天怎么办」，右边看「② 今天买哪只、买几手」，底部看「③ 剩余现金怎么放（逆回购/511990/511880）」与「④ 总资金趋势建议」。", focus: "看到「✅ 按方案记买入」点下去会自动填好算出的精确手数；提示「暂不买新票」就安心拿好现金。" },
    { cat: "recommend", label: "✨ 今日最稳 Top 3 大卡", what: "把综合得分最高、买得起、未触发硬排雷的前 3 只用大字卡片置顶。", look: "看 3 个核心数字：1手门槛（可买几手）、硬止损（破线就走）、小目标（赚小钱参考）。", focus: "注意看右上角徽章：只有「🟢 建议买入」才是触发买点，「🟡 持有观察」要先加入自选等绿灯。" },
    { cat: "recommend", label: "📋 全部候选清单表格（8列）", what: "展示本次扫描的完整清单：得分、标的/形态标签（VCP/RPS强势/硬排雷）、现价涨跌、1手门槛/可买手数、信号灯、核心理由、止损/目标、操作按钮。", look: "「记买入」直接登记进实盘持仓；「看图」跳到 K 线与 3 关体检；「📌」存入手动跟踪台账。", focus: "标有红色「⛔ 硬排雷」的股票得分会被代码强行封顶 ≤35 分，直接跳过不要碰！" },
    { cat: "recommend", label: "🔍 全市场问句选股（东财妙想）", what: "免登录直连东方财富智能选股，覆盖 5,500+ A 股与 ETF，支持用大白话筛股。", look: "可直接点 4 个快捷问句，或输入自己的条件（如「股价小于10元 且 市盈率大于0小于25」），勾选「只看剩余现金买得起」。", focus: "筛选出来只是海选！系统会自动对前 6 只补跑三关红绿灯排雷，务必避开红灯标的。" },
    { cat: "recommend", label: "🕵️ X / 大V鉴谎与体检", what: "两关防杀猪盘工具：第一关用 6 个维度（引流红线/K线马后炮/自称买价真伪/止损透明度/标的流动性/历史胜率）打可信分；第二关体检大V提到的所有 A股/ETF。", look: "已用你配好的 Tavily 免 Cookie 自动检索 X 和微博！直接点快捷搜索钮或输入 @账号/关键词；也保留万能粘贴模式。", focus: "即使遇到 90 分真大神也绝不无脑跟单——大V买得早，你现在跟可能已经是「⏳ 已经晚了·别追高」！" },
    { cat: "recommend", label: "📅 每日 AI 精选记录 & 📊 120天回测与跟踪台账", what: "历史验证区：自动对比 AI 精选当日价 vs 现价；回测近 120 个交易日严格 T+1 扣除真实手续费后的胜率、收益和最大回撤。", look: "看「历史胜率」「平均单笔收益」「最大回撤」和「vs 沪深300 超额收益」。", focus: "策略不能只听好听的故事，扣除手续费和印花税后能稳住正期望才值得跟。" },

    // 🌳 情报决策树
    { cat: "tree", label: "① 展示：5 大信息渠道卡片", what: "并行采集：东财 7×24 快讯、全网 5 平台热搜、X 与微博实盘动态、东财妙想全市场快筛、大盘温度与领涨板块。", look: "每张卡右上角显示连通状态与数量，点击标题可跳转核实原文。", focus: "单一渠道容易有噪音或带节奏，要结合下面第 ② 层交叉印证。" },
    { cat: "tree", label: "② 汇总：跨渠道共振行业枝干", what: "把 5 个渠道同时提到的同一行业主题合并成枝干，标注「利好/偏空」和「X渠道共振」。", look: "点击任意行业枝干卡片，上下游会自动高亮联动，过滤出只跟它相关的渠道与股票。", focus: "共振渠道越多说明关注度越高，但别忘了同时检查第 ③ 层是否已经涨高！" },
    { cat: "tree", label: "③ 分析：4 道量化漏斗表", what: "把候选标的逐一过 4 颗灯：资金（买得起/不超仓位上限）、三关（不追高不抄底）、排雷（公告/亏损/龙虎榜）、共振（渠道印证数）。", look: "看顶部漏斗计数（候选 ➔ 买得起 ➔ 过三关 ➔ 无硬雷 ➔ 可执行），鼠标悬停每颗灯可看具体原因。", focus: "哪怕行业共振再强，只要「资金 / 三关 / 排雷」任意一颗亮红灯 `✕`，都会被直接拦截。" },
    { cat: "tree", label: "④ 结果：3 列叶子节点 + 🤖 AI 决策树总评", what: "最终收敛为 3 列：🟢 可执行/重点关注、🟡 等回踩观察、🔴 拦截避坑；顶部支持让 AI 一键总结今日总评。", look: "绿色列可直接点「✅ 记买入」；黄色列点「看图体检」等回调；红色列看一眼知道为什么避开。", focus: "绿色列为空（0 只）完全正常，说明今天全市场没有稳妥的买点——空仓本身就是防守！" },

    // ② 我买了怎么管
    { cat: "holdings", label: "💰 实盘总资产 KPI 5 格 + 资产趋势图", what: "实时汇总你的真实钱袋子：浮动总资产、累计净盈亏、实盘持仓市值（仓位%）、真实剩余现金、累计投入本金，并绘制每日趋势曲线。", look: "实线 = 浮动总资产，虚线 = 投入本金基准；展开下方台账可查看每天快照明细。", focus: "总资产回撤超 -3% 时系统会自动亮警示，立刻进入防守停止新开仓。" },
    { cat: "holdings", label: "💳 存入 / 取出 / 校准资金", what: "向你的真实账本记录追加转入、取出或直接按券商 App 实际余额对账。", look: "切「追加存入 / 取出资金 / 直接校准余额」保存后，顶部 KPI 和 Tab ① 资金分配方案都会实时同步。", focus: "日常买卖不需要在这里改，系统在记买入/加仓/卖出时会自动算好现金。" },
    { cat: "holdings", label: "🩺 全持仓体检 & 🟢 静默盯盘", what: "交易时段后台每 3 分钟纯规则自动检查全部实盘+模拟持仓（消耗 0 Token），触及止损/盈利回撤/异动 ±3% 可推送群机器人。", look: "随时点「🩺 全持仓体检」立刻出简报。", focus: "不需要一直盯着 K 线焦虑，把纪律监控交给后台。" },
    { cat: "holdings", label: "持仓教练卡（5 色状态灯 + 操作按钮）", what: "每只持仓给出唯一明确动作：🔵 可顺势加仓 / 🟠 建议减仓一半 / 🟢 建议落袋卖出 / 🔴 立即止损卖出 / 🟡 安心持有。", look: "下方按钮：+加仓 / -减仓 / 卖出 / 🛡抬保本 / 🤖AI诊断 / 看图；下方流水表记录每笔成本与手续费。", focus: "看见黄色「佣金磨损提醒」时，说明买得太碎（如 100 股低价 ETF 佣金占 1.36%），下次尽量单笔 ≥ ¥300！" },
    { cat: "holdings", label: "📋 盘前作战计划卡 & 🧪 模拟盘账本", what: "「计划卡」实时对照现价检查买价区间/止损/小目标有没有触发；「模拟盘」提供 10 万虚拟本金练手（严格 T+1 + 5 道风控保险丝）。", look: "新手在用真钱重仓前，强烈建议先在模拟盘按纪律练满 20 笔成交。", focus: "模拟盘里「下一交易日」按钮可以模拟 T+1 解锁，帮你熟悉 A 股交易规则。" },
    { cat: "holdings", label: "🤖 自动交易托管（大同 ETF 免 5 / 条件单 / Windows QMT）", what: "默认安全的模拟自动托管引擎 + 同花顺 App 云条件单参数卡生成器 + Windows MiniQMT/iQuant 桥接路线。", look: "可切换大同证券（ETF免5）/ 国信证券费率模板，一键重置 ¥1,000 模拟盘演练；下方查看交易日历、三项账务恒等式对账、持久化运行记录与热备按钮。", focus: "默认关闭自动托管、默认模拟盘；同花顺参数卡复制本身不会挂单，需在手机客户端确认生效。" },
    { cat: "recommend", label: "🧪 策略实验室 & A/B/C 情报归因（v1.4 / v1.5）", what: "在「120天回测与跟踪台账」顶部新增共享资金池组合级逐日回测、¥1,000~¥100,000/费率/滑点对照矩阵，以及纯技术 vs +公告 vs +X社交 归因审计。", look: "重点看样本外（OOS）表现、买不起拒单数、费用占本金比例、零成交量拒单、沪深300基准口径和样本复权来源提示。", focus: "先看资金限制与最大回撤持续天数，再决定是否调整策略或继续付费情报源。" },
    { cat: "recommend", label: "🗺 全市场分层快筛（v1.8）& 📦 ETF 份额/PCF 篮子重合度（v1.9）", what: "只读研究工具：全市场快照自动剔除 ST/停牌/零量/低流动性/买不起并保护完整批次；ETF 工具分别展示沪深最新份额（万份）及两只 ETF 的申赎篮子成份重合度。", look: "关注批次元数据（声明总数/去重数/排除明细）与沪深日期是否一致。", focus: "份额增减 ≠ 资金净流入；PCF 为申购赎回清单篮子，不等同于实时持仓或净值。" },

    // ③ 看图与体检
    { cat: "chart", label: "周期切换（分时 / 日K / 60分 / 30分）与图层开关", what: "左侧主图支持 TradingView 专业分时图与 K 线图，下方联动 MACD 动能图；勾选框可开关均线、缠论箱体、买卖提示、K线大白话。", look: "分时图适合看今天买不买（黄线=全天均价，跌破远离别追高）；日K 看大方向趋势（20日站稳线向上才稳）。", focus: "悬停任意一根 K 线会弹出大白话解读（长啥样/说明啥/怎么应对），边炒股边学看图！" },
    { cat: "chart", label: "📋 盘前作战计划卡（✨ 生成作战卡）", what: "按你的预算自动算出买价区间、硬止损、第1/2小目标、保本触发价和建议手数，并把虚线直接画在 K 线图上。", look: "包含低开/平开/高开 3 种情景应对预案。", focus: "写完计划再买，买完 strictly 按画在图上的线执行，盘中不临时反悔。" },
    { cat: "chart", label: "买前 3 关安检 + 🤖 AI 模拟体检 + 🔴🔵 双模型对抗", what: "量化 3 关（不抄底/不追高/位置量能）+ 2 种 AI 裁决：「AI 模拟体检」快速给结论价位；「双模型对抗」并发让正方和反方毒舌排雷官投票。", look: "关注下方「🧠 该股 AI 长期记忆」，会列出上次 AI 的结论和至今涨跌。", focus: "如果正方和反方吵翻或命中硬排雷，直接放弃！市场上 5,000 只票不缺这一只。" },
    { cat: "chart", label: "模拟盘快捷下单", what: "在右侧直接按 100 股整数倍模拟买入、一键全部落袋、卖一半保本、止损抬至保本。", look: "会自动计算往返估算手续费与回本涨幅。", focus: "当这只票触发红灯「不抄底/不追高」时，模拟买入按钮会自动上锁保护你。" },
    { cat: "chart", label: "📰 多源情报与排雷（公告 / 研报 / 龙虎榜 / 估值 / 解禁）", what: "聚合东财资讯、东财官方公告、免费券商研报、近 10 日龙虎榜、Tushare 估值/解禁以及博查/Tavily 搜索。", look: "重点扫顶部风险徽章（✅ 绿灯 / ⚠ 黄灯 / ⛔ 硬排雷）、研报评级、以及龙虎榜是否大额净卖出。", focus: "看到「近10日龙虎榜净卖出超 2,000 万」要警惕游资一日游出货，千万别接盘！" },

    // ④ 复盘与新闻
    { cat: "review", label: "🌙 大盘温度与收盘复盘", what: "3 分钟看完四大指数、全市场温度计（涨跌家数）、领涨/领跌板块 Top 5、明日重点盯/持仓提醒/禁入红线、以及每日打卡日记。", look: "每天收盘后勾选「守住了不追高 / 守住了不抄底」，写两句心得保存。", focus: "温度计处于「冰点」时少折腾多看；处于「火热过热」时准备减仓落袋防回调。" },
    { cat: "review", label: "🔥 全网社交热搜（5 大平台）", what: "免登录实时聚合新浪微博热搜、百度热搜、今日头条、B站热搜、抖音热榜，自动筛出财经/行业关联热词。", look: "点顶部财经热词卡片里的「体检」可直接跳去查看关联 ETF/龙头股的乖离率与三关灯。", focus: "热搜前 5 往往散户情绪已经达到顶峰——绝不看到热搜就冲进去买！" },
    { cat: "review", label: "🔥 自选与东财热议", what: "管理你的自选池（支持搜索添加任意 A 股/ETF）并查看东方财富股吧人气榜与热议来源标注。", look: "点自选列表任意一行直接跳去 K 线与体检；想加关注搜代码点添加。", focus: "人气榜第 1~10 名波动极大，只用来观察市场风口，不要盲目追热点龙头。" },
    { cat: "review", label: "📡 7×24 快讯与产业链拆解 + 🔬 自动深挖真机会", what: "实时抓取东财 7×24 财经电报，自动识别利好/利空哪些行业与标的；点「深挖」可把关联标的批量跑预算+三关排雷。", look: "可用「利好 / 利空 / 有产业映射」筛选；每条快讯右侧都能点「🤖 深挖」做 AI 逻辑拆解。", focus: "把「新闻 ➔ 受益行业 ➔ 体检是否涨高」三步连起来看，利好已经暴涨过的就别追了。" },
  ];

  const CAT_LABELS = [
    ["all", "全部"],
    ["topbar", "顶部全局"],
    ["recommend", "① 选什么买"],
    ["tree", "🌳 情报决策树"],
    ["holdings", "② 我买了怎么管"],
    ["chart", "③ 看图与体检"],
    ["review", "④ 复盘与新闻"],
  ];

  const TAB_TO_CAT = {
    recommend: "recommend",
    tree: "tree",
    holdings: "holdings",
    chart: "chart",
    review: "review",
  };

  let curStepIdx = Number(localStorage.getItem(KEY_STEP) || 0) || 0;
  let tourActive = false;
  let curHandbookCat = "all";
  let curModalTab = "tour";
  let repositionTimer = null;

  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getActiveMainTab() {
    const active = document.querySelector(".tab-btn.active");
    return active ? active.dataset.tab : "recommend";
  }

  function clickMainTab(tab) {
    const btn = document.querySelector(`.tab-btn[data-tab="${tab}"]`);
    if (btn && !btn.classList.contains("active")) btn.click();
  }

  function toast(msg) {
    if (typeof window.showToast === "function") {
      window.showToast(msg, "ok");
    }
  }

  function renderTourStepMap() {
    const mapEl = document.getElementById("guideTourStepList");
    if (!mapEl) return;
    const saved = Math.max(0, Math.min(TOUR_STEPS.length - 1, Number(localStorage.getItem(KEY_STEP) || 0)));
    const resumeBtn = document.getElementById("btnGuideResumeTour");
    if (resumeBtn) {
      resumeBtn.textContent = saved > 0 ? `▶ 继续第 ${saved + 1} 步（共 ${TOUR_STEPS.length} 步）` : `🚀 开始 10 步实景导览`;
    }
    mapEl.innerHTML = TOUR_STEPS.map((st, idx) => `
      <button type="button" class="guide-step-card ${idx === saved ? "is-resume" : ""}" data-step="${idx}">
        <span class="guide-step-num">${idx + 1}</span>
        <div>
          <strong>${esc(st.title)}</strong>
          <div class="muted small">${esc(st.what.slice(0, 42))}…</div>
        </div>
      </button>
    `).join("");
    mapEl.querySelectorAll(".guide-step-card").forEach((b) => {
      b.addEventListener("click", () => startTour(Number(b.dataset.step)));
    });
  }

  function renderHandbook() {
    const catsEl = document.getElementById("guideCatChips");
    const listEl = document.getElementById("guideHandbookList");
    const searchEl = document.getElementById("guideSearchInput");
    const q = (searchEl ? searchEl.value.trim().toLowerCase() : "");

    if (catsEl) {
      catsEl.innerHTML = CAT_LABELS.map(([k, lbl]) => `
        <button type="button" class="chip ${curHandbookCat === k ? "active" : ""}" data-cat="${k}">${esc(lbl)}</button>
      `).join("");
      catsEl.querySelectorAll(".chip").forEach((b) => b.addEventListener("click", () => {
        curHandbookCat = b.dataset.cat;
        renderHandbook();
      }));
    }

    if (!listEl) return;
    const rows = HANDBOOK_ITEMS.filter((it) => {
      if (curHandbookCat !== "all" && it.cat !== curHandbookCat) return false;
      if (q && !`${it.label} ${it.what} ${it.look} ${it.focus}`.toLowerCase().includes(q)) return false;
      return true;
    });

    if (!rows.length) {
      listEl.innerHTML = '<div class="muted small center pad-lg">未搜到匹配的按钮或说明，换个关键词试试。</div>';
      return;
    }
    listEl.innerHTML = rows.map((it) => `
      <div class="guide-hb-card">
        <div class="guide-hb-title">${esc(it.label)}</div>
        <div class="guide-hb-line"><strong>📌 是什么：</strong>${esc(it.what)}</div>
        <div class="guide-hb-line"><strong>👀 看什么：</strong>${esc(it.look)}</div>
        <div class="guide-hb-focus"><strong>⭐ 重点关注：</strong>${esc(it.focus)}</div>
      </div>
    `).join("");
  }

  function switchModalTab(tabKey) {
    curModalTab = tabKey;
    document.querySelectorAll("#guideModalTabs .subtab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.gtab === tabKey);
    });
    document.querySelectorAll(".guide-modal-panel").forEach((p) => {
      p.classList.toggle("active", p.id === "gp-" + tabKey);
    });
    if (tabKey === "tour") renderTourStepMap();
    if (tabKey === "handbook") renderHandbook();
  }

  function openGuideModal(defaultTab = "tour") {
    const modal = document.getElementById("guideModal");
    if (!modal) return;
    const activeTab = getActiveMainTab();
    const activeCat = TAB_TO_CAT[activeTab] || "recommend";
    const ctxBtn = document.getElementById("btnGuideContextJump");
    if (ctxBtn) {
      const pair = CAT_LABELS.find((x) => x[0] === activeCat);
      ctxBtn.textContent = `只看当前页「${pair ? pair[1] : activeTab}」的按钮说明`;
      ctxBtn.dataset.cat = activeCat;
    }
    modal.classList.remove("hidden");
    switchModalTab(defaultTab);
  }

  function closeGuideModal() {
    const modal = document.getElementById("guideModal");
    if (modal) modal.classList.add("hidden");
    localStorage.setItem(KEY_SEEN, "1");
  }

  function positionSpotlight(step) {
    const ring = document.getElementById("guideSpotlightRing");
    const pop = document.getElementById("guideTourPopover");
    if (!ring || !pop) return;

    const target = step.selector ? document.querySelector(step.selector) : null;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const popW = Math.min(410, vw - 24);
    pop.style.width = `${popW}px`;

    const visibleRect = target ? target.getBoundingClientRect() : null;
    const isValidRect = visibleRect && visibleRect.width > 10 && visibleRect.height > 10;

    if (isValidRect) {
      const pad = 6;
      const top = Math.max(4, visibleRect.top - pad);
      const left = Math.max(4, visibleRect.left - pad);
      const w = Math.min(vw - left - 4, visibleRect.width + pad * 2);
      const h = Math.min(vh - top - 4, visibleRect.height + pad * 2);
      ring.style.display = "block";
      ring.style.top = `${top}px`;
      ring.style.left = `${left}px`;
      ring.style.width = `${w}px`;
      ring.style.height = `${h}px`;

      // 将说明卡片智能摆放在高亮框下方或上方，确保不出屏
      const popH = pop.offsetHeight || 260;
      let pTop = top + h + 14;
      if (pTop + popH > vh - 12) {
        pTop = Math.max(12, top - popH - 14);
      }
      if (pTop + popH > vh - 12) {
        pTop = Math.max(12, (vh - popH) / 2);
      }
      let pLeft = Math.max(12, Math.min(vw - popW - 12, left));
      pop.style.top = `${pTop}px`;
      pop.style.left = `${pLeft}px`;
    } else {
      ring.style.display = "none";
      const popH = pop.offsetHeight || 260;
      pop.style.top = `${Math.max(24, (vh - popH) / 2)}px`;
      pop.style.left = `${Math.max(12, (vw - popW) / 2)}px`;
    }
  }

  function showTourStep(idx) {
    curStepIdx = Math.max(0, Math.min(TOUR_STEPS.length - 1, idx));
    localStorage.setItem(KEY_STEP, String(curStepIdx));
    localStorage.setItem(KEY_SEEN, "1");

    const step = TOUR_STEPS[curStepIdx];
    const overlay = document.getElementById("guideTourOverlay");
    const pop = document.getElementById("guideTourPopover");
    if (!overlay || !pop) return;

    overlay.classList.remove("hidden");
    clickMainTab(step.tab);

    const pct = Math.round(((curStepIdx + 1) / TOUR_STEPS.length) * 100);
    pop.innerHTML = `
      <div class="gtp-head">
        <span class="gtp-step-pill">第 ${curStepIdx + 1} / ${TOUR_STEPS.length} 步</span>
        <button type="button" class="btn btn-ghost btn-sm" id="btnTourClose" style="padding:2px 6px">关闭 ✕</button>
      </div>
      <div class="gtp-progress"><div class="gtp-progress-fill" style="width:${pct}%"></div></div>
      <h4 class="gtp-title">${esc(step.title)}</h4>
      <div class="gtp-block"><strong>📌 这是什么：</strong>${esc(step.what)}</div>
      <div class="gtp-block"><strong>👀 看什么：</strong>${esc(step.look)}</div>
      <div class="gtp-focus"><strong>⭐ 重点关注：</strong>${esc(step.focus)}</div>
      <div class="gtp-foot">
        <button type="button" class="btn btn-ghost btn-sm" id="btnTourOpenHb">📖 完整百科</button>
        <div class="toolbar" style="gap:6px">
          <button type="button" class="btn btn-secondary btn-sm" id="btnTourPrev" ${curStepIdx === 0 ? "disabled" : ""}>上一步</button>
          <button type="button" class="btn btn-primary btn-sm" id="btnTourNext">${curStepIdx === TOUR_STEPS.length - 1 ? "🎉 完成导览" : "下一步 →"}</button>
        </div>
      </div>
    `;

    document.getElementById("btnTourClose").addEventListener("click", () => stopTour(true));
    document.getElementById("btnTourOpenHb").addEventListener("click", () => {
      stopTour(false);
      curHandbookCat = TAB_TO_CAT[step.tab] || "all";
      openGuideModal("handbook");
    });
    document.getElementById("btnTourPrev").addEventListener("click", () => {
      if (curStepIdx > 0) showTourStep(curStepIdx - 1);
    });
    document.getElementById("btnTourNext").addEventListener("click", () => {
      if (curStepIdx < TOUR_STEPS.length - 1) showTourStep(curStepIdx + 1);
      else {
        localStorage.setItem(KEY_STEP, "0");
        stopTour(false);
        toast("🎉 恭喜完成新手导览！随时可点右上角「🎓 新手引导」再次查看。");
      }
    });

    // 等页签切换 & 渲染完成后滚动并精准定位聚光灯
    clearTimeout(repositionTimer);
    repositionTimer = setTimeout(() => {
      const target = step.selector ? document.querySelector(step.selector) : null;
      if (target && typeof target.scrollIntoView === "function") {
        try {
          target.scrollIntoView({ behavior: "smooth", block: "center" });
        } catch (e) { /* ignore */ }
      }
      setTimeout(() => positionSpotlight(step), 220);
      setTimeout(() => positionSpotlight(step), 550);
    }, 140);
  }

  function startTour(stepIdx) {
    closeGuideModal();
    tourActive = true;
    const startIdx = typeof stepIdx === "number" ? stepIdx : (Number(localStorage.getItem(KEY_STEP) || 0) || 0);
    showTourStep(startIdx);
  }

  function stopTour(showSavedTip = true) {
    tourActive = false;
    clearTimeout(repositionTimer);
    const overlay = document.getElementById("guideTourOverlay");
    if (overlay) overlay.classList.add("hidden");
    if (showSavedTip) {
      toast(`已保存导览进度（第 ${curStepIdx + 1}/${TOUR_STEPS.length} 步），随时点右上角「🎓 新手引导」继续看`);
    }
  }

  function bindGuideEvents() {
    const openBtn = document.getElementById("btnBeginnerGuide");
    if (openBtn) openBtn.addEventListener("click", () => openGuideModal("tour"));

    const closeBtn = document.getElementById("btnCloseGuide");
    if (closeBtn) closeBtn.addEventListener("click", closeGuideModal);
    const modal = document.getElementById("guideModal");
    if (modal) {
      const bd = modal.querySelector(".modal-backdrop");
      if (bd) bd.addEventListener("click", closeGuideModal);
    }

    document.querySelectorAll("#guideModalTabs .subtab-btn").forEach((b) => {
      b.addEventListener("click", () => switchModalTab(b.dataset.gtab));
    });

    const startFresh = document.getElementById("btnGuideStartFresh");
    if (startFresh) startFresh.addEventListener("click", () => startTour(0));
    const resume = document.getElementById("btnGuideResumeTour");
    if (resume) resume.addEventListener("click", () => startTour());
    const jumpHb = document.getElementById("btnGuideGoHandbook");
    if (jumpHb) jumpHb.addEventListener("click", () => switchModalTab("handbook"));
    const ctxBtn = document.getElementById("btnGuideContextJump");
    if (ctxBtn) ctxBtn.addEventListener("click", () => {
      curHandbookCat = ctxBtn.dataset.cat || "all";
      switchModalTab("handbook");
    });

    const searchEl = document.getElementById("guideSearchInput");
    if (searchEl) searchEl.addEventListener("input", renderHandbook);

    window.addEventListener("resize", () => {
      if (tourActive) positionSpotlight(TOUR_STEPS[curStepIdx]);
    });
    window.addEventListener("scroll", () => {
      if (tourActive) positionSpotlight(TOUR_STEPS[curStepIdx]);
    }, { passive: true });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (tourActive) stopTour(true);
        else if (modal && !modal.classList.contains("hidden")) closeGuideModal();
      }
    });

    // 首次访问温和弹出一次引导（关闭后永不自动再弹，可随时从右上角重开）
    if (!localStorage.getItem(KEY_SEEN)) {
      setTimeout(() => {
        if (!localStorage.getItem(KEY_SEEN)) openGuideModal("tour");
      }, 900);
    }
  }

  window.StockPilotGuide = { openGuideModal, startTour, stopTour };
  document.addEventListener("DOMContentLoaded", bindGuideEvents);
})();
