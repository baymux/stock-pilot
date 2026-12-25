"""将当前两个隔离报告的实际执行记录映射到验收副本。未跑或缺证据时中止。"""
import csv
import json
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parent
# 栏目、关键实现、关联用例、已核对的具体内容、保留项。浏览器进页不作为功能通过。
INDEX="""M01 tape import_M01 M02_future M01_M11|多源快讯合并且截止时刻排除未来消息，保留来源、行业和关联代码|公开快讯缺失板块和标的时仅标待核
M02 tape import_M02 M02_future|披露、发文、生效与入库分列。10 时看不到 11 时发文，达到发文时刻后可查，旧版保留|
M03 tape import_M03|导入带原文和语言的资料，故障保留原版|未接授权海外快讯和翻译服务，未测跨境慢请求
M04 tape import_M04|样本带时区、交易状态和时间|无海外盘中采样及交易所日历交叉核实
M05 research import_M05 benchmarks_keep M05_M08|两指数错开起点，只叠加 09:31 和 09:32，刷新保留两条曲线，晚于快照的分时拒绝|未逐个点击行业及 ETF 跳转
M06 tape import_M06|合约、席位范围和净变化入库|未接真实席位源
M07 tape import_M07 M07_same_name|同名两体系各留一条，切换分类乙只剩一条。中位数 2.5，核对领涨代码和涨停名单|
M08 research M08_M09_M10 M05_M08|全量样本分母 3 缺 1，自选实测可用 1/50 缺 49，冲突不计净额|缺真实全量对照，历史下钻未完整核对
M09 research import_M09 M09_sector_pages M08_M09_M10|两页合并，重复页拒绝，日内累计 30 元，区间增量 5 元，持续 60 秒，冲突停算|
M10 radar M08_M09_M10 strict_threshold|概念去重，严格大于 10 只仅命中 11 只当日|历史概念仅有涨停原因样本，未取得完整历史成分
M11 tape import_M11 M01_M11|席位、原因和净额按披露时点存档，15:30 信息在上午不可见|依赖授权资料，未对照实际披露或验证个股跳转
M12 tape import_M12 M01_M11|保留席位原名和归类依据，明确标注推测、无法确认身份|
M13 tape import_M13 M13_prior_day|同机构跨日调升、同日调降、不同机构首次评级与转载去重，保留原文地址|
M14 tape import_M14 M01_M11 S04_S06 weekend_cutoff holiday_and_future|持仓优先，周末、长假、更正及迟到公告按首次可见时点处理|真实公告全量覆盖及消息送达待验
M15 tape import_M15 M01_M11|同事件不同机构各保留一条，未知与已知机构均不加分，成分与 ETF 入口分别展示|本轮未核对同一机构同题不同正文的观点差异
M16 tape import_M16 M01_M11|重复传播不占上一时刻，热度 2 到 10 对跌价显示背离，同刻异值冲突停止计算|尚无真实多渠道传播对照
M17 tape import_M17 T07_expired|海外代码独立入库，执行契约关闭|未核验实时美股源
M18 research -|本地外链导航与离站提示|未访问外站、未检测网站连通性
M19 tape import_M19 M01_M11|保留融资 22 日与融券 23 日，25 日数据在 24 日不可见，仅归档，不作盘中资金输入|
R01 llm R01_diagnosis|模拟模型结果保留模型、输入摘要和反证|未调用真实模型，后续同股流水不代表因果
R02 advice S04_S06 R02_R16_version|33 个版本分页查回首版，移出及无回填计划保留，历史强制只读，不把未关联计划说成未成交|
R03 radar R04_R03 M05_M08 background_updates|同股双源合并、可静音，联动同日行业及概念，保留捕获和事件时点|关联限同日涨停池覆盖范围，未核对全市场异动
R04 tape R04_R03|未采集、零命中、错误中断及恢复可区分，失败保留记录|只支持有权使用的本地导入，无常驻通达信连接
R05 radar D03_ladder not_consecutive|累计形态与高度分离，触板样本按股去重，浏览器同榜翻股|炸板与回封依赖独立来源
R06 research R06_R07|修改、保留旧版、回滚到原文|
R07 research R06_R07|本机内置模板提供来源、权限和费用预览，未确认拒绝，确认后可恢复原文|
R08 research O04_R16|本地问题单独留存，断网无订单|没有公开发布与社区服务
R09 research R09_R10_A08 A05_rank_A08|五个预设可保存，逐只验证未突破、跌破、未回落、回落不足和满足，显示输入和门槛|
R10 research R10_visual R09_R10_A08 custom_rule_draft_validator partial_rule_rejected|自然语言解析规则，保存并执行，记录输入条件、覆盖和失败项，问句超时保留条件|外部问句服务返回成功后的逐只覆盖和完整失败归因待验
R11 schedules O01_two_processes D09_full|定时抢占、暂停、重试及全天时段回放|仅配置周期，未实现通用 cron 表达式
R12 execution_book T05_T06 split_sell_fee|部分、撤余、迟到成交及重复入账核对，分批卖出费用核对|没有任意账本历史冲正或通用券商批量导入
R13 advice R13_auto T05_T06|合成核验通过后建一份计划，不覆盖手工计划，分笔回执登记|计划正例模拟核验，未做真实盘中端到端验证
R14 execution_book O04_R16 T07_expired|内置只读权限，无真实券商工具调用|未启用外部 MCP 连接
R15 research O04_R16|展示内置技能版本和只读边界|未开放第三方技能安装与权限升级
R16 research O04_R16 R02_R16_version|按账户选择段落绑定最新观察编号，跨账引用拒绝，保留来源日期与原文，文中指令不修改交易模式|

A01 db T01_T02 account_adjust|实盘空账本余额 0，模拟账户独立，分账上限分别保存|
A02 studio -|没有组织真实用户试用|待 5 位新手独立试用
A03 studio -|五种宽度核对首页、自选、预算与弹窗，手机移除高 44px，50 行碰撞数均为 0|未穷举全部页面、系统字号及真实设备
A04 desk manual_pin_and_removal|长名称、三位数 ETF、高价股、三态排序与沪深标签，12 月 24 日腾讯样本，移除并撤销|未复测同名证券检索
A05 auto_watch A05_rank_protections active_plan_and_both manual_pin_and_removal|前十两次入选，跌出前二十连续三次移除，重复与残缺不累计。换源重计，固定、两类持仓、计划和未知委托受保护，手删当日冷却次日重算|
A06 studio -|非自选 600077 和宁静测试搜索，切换 30 分与六指标，返回历史分时保留 12 月 24 日和 30 分设置|本次起始滚动为 0，尚缺非零位置恢复
A07 overview overview_trading_days M01_M11|历史总览隐藏今日建议。风险列表区分账户，两融披露日期分别核对|昨日复盘目标日及全部首页联动路径未逐一操作
A08 research R09_R10_A08 ui_presets_run preset_retries|五预设逐一运行，量比阈值改为 1.37 刷新仍在，模拟问句超时后保留原问句及筛选，返回本地预设仍为 1.37|
D01 tape D01_D02 verified_unadjusted weekend_future|240 个完整分钟聚成 8 根半小时和 4 根小时，缺段不完整|真实休市跨源 K 线一致性未重新观测
D02 tape D01_D02 same_clock_cannot quote_minutes_skip|09:52 同刻 0.80、进度 8%，0.95 不能被 1.036 覆盖，缺历史、零分母、缺基数均停用|
D03 radar D03_ladder not_consecutive|62 条按原始两列复算为一致 51、不同 7、仅一侧 4|生产封板、炸板、回封全量待核
D04 radar strict_threshold not_consecutive|跨两天分别 10 和 11，严格大于 10 只命中后者，去重后 11 只|
D05 market_snapshot atomic_market_batches incomplete_preserves|整批异常保留前次完整快照，失败批次拒绝替代|未实测全部冲突类型在真实源恢复后的流程
D06 radar R04_R03 M05_M08 missing_time_on_both|双源合并一次，按事件进入 10:30 分时，从图下标记返回高亮事件。10:30:15 到 10:36:15 停采 360 秒，午休另测|
D07 order_report D07_conservation D07_previous|三笔去重后中性 60 万、大额净额 10 万，九节；前一日缺分钟不比较，补齐后重算|
D08 tape D01_D02|六类指标各 65 点与响应逐点比较，标题末值逐项相同。大、小跨度均在 4 至 74，恒定序列居中 39，预热与等待收线已测|
D09 schedules D09_full lunch_is_not missing_time_on_both|237 槽合成回放，同分钟重复触发，午休排除，休眠缺口单列|
D10 overview -|合成 50 只自选，30 次浏览器重载|缺五个交易日真实源时延、故障和覆盖率
S01 advice S01_S02|73.5 分可按项复算，缺必需项不能放行|
S02 advice S02_six_permutations S01_S02|同分三意见六排列和同分跨股排序一致，分时量价、均价线与净额逐项展示，冲突时有资金也不生成计划|
S03 recommender S03_high_score S03_precision|94 分低于均线、量不足、3.504% 超 3.5%、缺价及现金差额分开提示，下次检查 10:31:15，午休顺延至 13:00|
S04 tape M02_future S04_S06 O04_R16|未来资料不提前可见，转载不重复，指令材料不执行，原建议留存|
S05 advice S01_S02|无候选时明确等待，未配置模型时首页与规则仍可用|
S06 recap S06_T11_holiday weekend_cutoff holiday_and_future S04_S06|9 月 30 日草案衔接 10 月 8 日，风险公告使入场失效，保留前次建议，新旧版本可区分，周末更正和迟到按时点过滤|
T01 execution_book T01_T02|三组分别容纳 0、100、100 股，首组差 405 元，变更分账户留痕|
T02 execution_book T02_fee_reserve T01_T02 hard_limits_preserved|股票、ETF、200 股起点及不同步长，含费差 1 分、预留、五项额度、冻结不重复扣，缺估值暂停|
T03 condition_desk T03_T04_sessions boundaries per_lot_and_copy expired_card|隔夜、集合、早盘、尾盘和收盘均有预案，服务端核对与过期验证通过|未通过浏览器核验已放行计划的一次点击复制
T04 condition_desk T03_T04_sessions real_sell_quantity|两个互斥退出方案各参考同一可卖额，均仅本地提醒，复制为空且核验拒绝，无委托占用，当日买入剔除|
T05 execution_book T05_T06|委托 200 不入账，成交 100 后现金 1995，撤余解冻，重复回执无新增|
T06 execution_book T05_T06 T07_expired|六并发仅记一次，重启、未知状态、撤余、迟到全成后现金 994，不重开计划|
T07 execution_book T07_expired pause_stop_closed manual_tick_cannot|所有契约方法拒绝执行，模拟暂停、急停、时段和错误模式阻断|
T08 autotrade T08_ashare T08_etf T08_depth auto_entry_restart|股票与 ETF 均检验停牌、封板、跳空和早于信号拒绝。150 股深度仅成交 100 股，余量已撤不占资，隔日解锁核对和账本守恒|
T09 rotation T09_adaptive switch_needs etf_wins auto_entry_restart no_entry_on_missing|同批不重复，连续领先确认 A 股切至 ETF，防守立即收紧，基准或个股缺失暂停，重启不重复下单|
T10 rotation T10_eight_books round_trips_and_open T10_parallel same_window_replay|300 与 20000 元各八组独立历史回放，复算成交日、现金、费用、权益、收益率、回撤、换手和未成交次数，不写模拟盘|
T11 recap S06_T11_holiday T05_T06 confirmed_deviation_recap|浏览器风险账户筛选，跨日回填和复盘，处理、等待、失效三分支及历史建议核对|部分成交、错过和未知委托仍需在同一日终报告核对
O01 schedules O01_two_processes timer_claim_and_persistence|两进程仅一方抢占，暂停恢复、失败重试及间隔持久化|未对所有后台作业做逐槽双进程复演
O02 credentials O02_classify credential_rotation_and_privacy health_updates_after ack_and_privacy|鉴权、额度、权限、限流和超时区分，更新凭据清状态，回执不泄露|
O03 studio O04_R16|研究工具说明关闭窗口和停止服务区别，扩展只读|基金等采用导入，未提供托盘与系统级升级
O04 operations O04_R16 isolated_restore migrate_unverified|80084ab 旧代码创建隔离库，候选迁移后新增建议，备份恢复核对账户、自选、合成配置和两版建议，旧版读回原库，日志无合成密钥|"""


def generate():
    path=ROOT/"acceptance.csv"
    with path.open(encoding="utf-8-sig") as f:
        rows=list(csv.reader(f))
    specs={}
    for line in INDEX.splitlines():
        if line.strip():
            keys,actual,limit=line.split("|")
            key,module,*cases=keys.split()
            specs[key]=(module,cases,actual,limit)
    assert len(specs)==len(rows)-1==74
    prior=None
    for n in (1,2):
        loc=ROOT/f"round{n}"
        build=json.loads((loc/"build.json").read_text())
        assert not prior or prior==build
        prior=build
        browser=json.loads((loc/"browser.json").read_text())
        log=(loc/"unittest.log").read_text().splitlines()
        assert "OK" in log and not browser["errors"]
        for row in rows[1:]:
            key=row[0]
            module,cases,actual,limit=specs[key]
            web=module in ("desk","workspace","overview","studio")
            code=("web/"+module+".js") if web else "backend/"+module+".py"
            assert code in build["files"]
            evidence=[]
            if key.startswith(("M","R")):
                title,count,w=browser["pages"][key]
                actual+=f"。390px 打开{title}，{count} 条可见记录"
                evidence.append("browser.json#pages."+key)
            for case in cases:
                if case=="-":
                    continue
                ids=[i for i,x in enumerate(log,1) if re.search(r"^test_\w*"+case,x) and x.endswith(" ... ok")]
                assert ids,(key,case)
                evidence.append("unittest.log#L"+str(ids[0]))
            if key=="O04":
                restore=json.loads((loc/"recovery.json").read_text())
                assert restore["build"]==build["build"] and restore["rollback"] and restore["restored"]
                evidence.append("recovery.json")
            if key in ("S02","M05","D08","T11","A05","S03"):
                evidence.extend({"S02":["opinions.png","browser.json#opinions"],
                    "D08":["indicators.png","browser.json#geometry"],"M05":["indices.png","browser.json#indices"],
                    "T11":["browser.json#risks"]}.get(key,[]))
            if key=="D09":
                actual+="。"+log[-1]
                evidence.append("unittest.log#L"+str(len(log)))
            if key=="D10":
                actual+=f"，P95 {browser['p95']} ms"
            if key=="A07":
                actual+="。回查 "+browser["history"]
            if key=="A04":
                actual+="。"+browser["watch"]
            if key=="A06":
                actual+="。"+" / ".join(browser["analysis"])
            if key in ("A03","A04","A06","A07","A08","D06","D07","D08","D10","S05","T01","T05","T07"):
                evidence.append("browser.json")
            evidence.extend({"A03":["home-1366.png","home-390.png"],"A04":["watch-320.png","watch-1366.png"],
                             "T01":["budget.png"],"T07":["gate.png"],"D07":["report.png"],"D06":["pulse.png"]}.get(key,[]))
            status="未验证" if key=="A02" else "部分验证" if limit else "隔离通过"
            offset=3+4*(n-1)
            row[offset:offset+4]=[status,actual," | ".join(loc.name+"/"+p for p in evidence) or "README.md", "3.3.0+"+build["build"]]
            row[11]=code+" · "+(limit or "限本地隔离范围")
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        csv.writer(f,lineterminator="\n").writerows(rows)


if __name__=="__main__":
    generate()
