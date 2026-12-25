"""将当前两个隔离报告的实际执行记录映射到验收副本。未跑或缺证据时中止。"""
import csv
import json
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parent
# 栏目、关键实现、关联用例、已核对的具体内容、保留项。浏览器进页不作为功能通过。
INDEX="""M01 tape import_M01 M02_future|相同新闻合并，两个来源保留|未核实真实转载与标的映射
M02 tape M02_future|11 时发文在 10 时查询不可见，首次可见受截止时间限制|仅离线政策资料，未接自动政策源
M03 tape import_M03|导入带原文和语言的资料，故障保留原版|未接授权海外快讯和翻译服务，未测跨境慢请求
M04 tape import_M04|样本带时区、交易状态和时间|无海外盘中采样及交易所日历交叉核实
M05 research import_M05 benchmarks_keep|指数交易所前缀隔离，录入分时点|同周期叠加及跳转未完整交互复测
M06 tape import_M06|合约、席位范围和净变化入库|未接真实席位源
M07 tape M07_same_name|同名两体系分别保留，中位数 2.5，领涨和涨停分别校验，浏览器切换到分类乙|未独立核验生产历史行业成分
M08 research M08_M09_M10|同刻冲突停算，旧日标的不混入当日|全市场实时覆盖、资金分母和自选榜待盘中对照
M09 research M09_sector_pages M08_M09_M10|两页合并，重复页拒绝，增量 5 元持续 60 秒|真实源持续性待观测
M10 radar M08_M09_M10 strict_threshold|概念去重，严格大于 10 只仅命中 11 只当日|历史概念仅有涨停原因样本，未取得完整历史成分
M11 tape import_M11|买卖席位、净额和原因按披露时点存档|未核对真实盘后披露和盘中研究回放
M12 tape import_M12|原席位、推测依据与不确定性提示|未核验实际席位资料
M13 tape M13_prior_day|同机构跨日调升、同日调降、不同机构首次评级与转载去重|未验证外部研报链接可达性
M14 tape S04_S06|导入风险公告后自动修订建议，原建议仍可读取|未验证公告全量、停复牌实时覆盖和延迟
M15 tape import_M15|行业观点来源、成分和关联 ETF 入库|未验证真实相反观点聚合
M16 tape import_M16|热度、涨跌和修订入库|未连续观察真实榜单背离和新闻传播
M17 tape import_M17 T07_expired|海外代码独立入库，执行契约关闭|未核验实时美股源
M18 research -|本地外链导航与离站提示|未访问外站、未检测网站连通性
M19 tape import_M19|融资及融券日期分别保留|未与授权两融原表对账
R01 llm R01_diagnosis|模拟模型结果保留模型、输入摘要和反证|未调用真实模型，后续同股流水不代表因果
R02 advice S04_S06|建议变化留两版，旧版强制只读|跨长期留存与全样本淘汰追踪未验证
R03 radar R04_R03 background_updates|两源合并为一条并切换静音，后台证据随行情变化|未做真实异动覆盖核对
R04 tape R04_R03|未采集、零命中、错误中断及恢复可区分，失败保留记录|只支持有权使用的本地导入，无常驻通达信连接
R05 radar D03_ladder not_consecutive|累计形态与高度分离，触板样本按股去重，浏览器同榜翻股|炸板与回封依赖独立来源
R06 research R06_R07|修改、保留旧版、回滚到原文|
R07 research R06_R07|未经确认拒绝覆盖，保留本机模板来源及费用提示|未开放外部模板市场
R08 research O04_R16|本地问题单独留存，断网无订单|没有公开发布与社区服务
R09 research A05_rank_A08|五个预设保存精确条件，缺量不命中|缺真实形态样本核对
R10 research custom_rule_draft_validator partial_rule_rejected|自定义规则校验与拒绝不完整条件|外部自然语言与可视化规则全流程尚未验证
R11 schedules O01_two_processes D09_full|定时抢占、暂停、重试及全天时段回放|仅配置周期，未实现通用 cron 表达式
R12 execution_book T05_T06 split_sell_fee|部分、撤余、迟到成交及重复入账核对，分批卖出费用核对|没有任意账本历史冲正或通用券商批量导入
R13 advice R13_auto T05_T06|合成核验通过后建一份计划，不覆盖手工计划，分笔回执登记|计划正例模拟核验，未做真实盘中端到端验证
R14 execution_book O04_R16 T07_expired|内置只读权限，无真实券商工具调用|未启用外部 MCP 连接
R15 research O04_R16|展示内置技能版本和只读边界|未开放第三方技能安装与权限升级
R16 research O04_R16|分账户留存日期、来源、段落，材料中的指令无效|未启用模型知识检索和自动段落引用

A01 db T01_T02 account_adjust|实盘空账本余额 0，模拟账户独立，分账上限分别保存|
A02 studio -|没有组织真实用户试用|待 5 位新手独立试用
A03 studio -|五种宽度核对首页、自选、预算与弹窗，手机移除高 44px，50 行碰撞数均为 0|未穷举全部页面、系统字号及真实设备
A04 desk manual_pin_and_removal|合成 ETF 1.435、高价 12345.67 管理态无碰撞，移除再撤销|同名歧义、全部排序状态未逐项复测
A05 auto_watch A05_rank_A08 active_plan_and_both manual_pin_and_removal|同批次不累计，持仓与计划保护，手动移除冷却|未覆盖排名模式连续三次跌出后所有保护组合
A06 workspace -|非自选代码 600077 和名称搜索，切到 30 分及动量后返回研究中心|未穷举不同页面的滚动与筛选恢复
A07 overview overview_trading_days import_M19|切换到历史总览时隐藏今日观察，时间分离|未逐一点击所有跨页待办
A08 research A05_rank_A08 ui_presets_run preset_retries|五种条件留档，浏览器运行同刻量比筛选，旧预设失败重试|未连接外部问句服务
D01 tape D01_D02 verified_unadjusted weekend_future|240 个完整分钟聚成 8 根半小时和 4 根小时，缺段不完整|真实休市跨源 K 线一致性未重新观测
D02 tape D01_D02 same_clock_cannot quote_minutes_skip|09:52 同刻 0.80、进度 8%，0.95 不能被 1.036 覆盖，缺历史、零分母、缺基数均停用|
D03 radar D03_ladder not_consecutive|62 条按原始两列复算为一致 51、不同 7、仅一侧 4|生产封板、炸板、回封全量待核
D04 radar strict_threshold not_consecutive|跨两天分别 10 和 11，严格大于 10 只命中后者，去重后 11 只|
D05 market_snapshot atomic_market_batches incomplete_preserves|整批异常保留前次完整快照，失败批次拒绝替代|未实测全部冲突类型在真实源恢复后的流程
D06 radar R04_R03 missing_time_on_both|双源去重、采集中断时段和分时绘图检查|未逐像素校验事件标记时间
D07 order_report D07_conservation D07_previous|三笔去重后中性 60 万、大额净额 10 万，九节；前一日缺分钟不比较，补齐后重算|
D08 tape D01_D02|六类指标和预热、等待收线，浏览器切换动量|未对每根和每种指标重新独立手算
D09 schedules D09_full lunch_is_not missing_time_on_both|237 槽合成回放，同分钟重复触发，午休排除，休眠缺口单列|
D10 overview -|合成 50 只自选，30 次浏览器重载|缺五个交易日真实源时延、故障和覆盖率
S01 advice S01_S02|73.5 分可按项复算，缺必需项不能放行|
S02 advice S01_S02|相反方向合并为同股单行、标记冲突|尚未覆盖三策略同时命中的全部排列
S03 profiles S03_precision S01_S02|3.504% 超过 3.5% 时精确显示，缺价不误判现金不足|全部 94 分与各项受阻组合未逐条回放
S04 tape M02_future S04_S06 O04_R16|未来资料不提前可见，转载不重复，指令材料不执行，原建议留存|
S05 advice S01_S02|无候选时明确等待，未配置模型时首页与规则仍可用|
S06 recap S04_S06 confirmed_deviation_recap overnight_skips|新公告改变观察，旧建议只读，隔夜跳过非交易日|缺连续真实跨日闭环
T01 execution_book T01_T02|三组分别容纳 0、100、100 股，首组差 405 元，变更分账户留痕|
T02 execution_book T01_T02 hard_limits_preserved|净现金不重复扣冻结，最低股数及未知估值限制有效|尚未对照真实券商所有费率与交易单位
T03 condition_desk boundaries per_lot_and_copy expired_card|时段边界，核对后产生卡片，过期拒绝|无真实券商复制操作及收盘到隔夜完整实测
T04 condition_desk real_sell_quantity draft_only|隔日可卖、离线草案与互斥卖出限制|没有真实券商端复合条件验证
T05 execution_book T05_T06|委托 200 不入账，成交 100 后现金 1995，撤余解冻，重复回执无新增|
T06 execution_book T05_T06 T07_expired|六并发仅记一次，重启、未知状态、撤余、迟到全成后现金 994，不重开计划|
T07 execution_book T07_expired pause_stop_closed manual_tick_cannot|所有契约方法拒绝执行，模拟暂停、急停、时段和错误模式阻断|
T08 autotrade T08_depth auto_entry_restart etf_wins|停牌、封板、跳空、无深度、部分数量和 T+1 保护|一档保守撮合，未验证真实排队和部分成交的完整生命周期
T09 rotation switch_needs etf_wins auto_entry_restart no_entry_on_missing|两类标的可选，连续确认、防守优先、缺失和重启保护|实际盘中策略切换待观测
T10 rotation T10_parallel same_window_replay|八组独立回放，逐日现金加市值等于权益，现金组零费用|未覆盖所有回撤、换手和未成交指标的独立复算
T11 recap T05_T06 confirmed_deviation_recap|跨日回填和缺价等待，实盘成交复盘|未连续实测三个次日分支和全部账户筛选
O01 schedules O01_two_processes timer_claim_and_persistence|两进程仅一方抢占，暂停恢复、失败重试及间隔持久化|未对所有后台作业做逐槽双进程复演
O02 credentials O02_classify credential_rotation_and_privacy health_updates_after ack_and_privacy|鉴权、额度、权限、限流和超时区分，更新凭据清状态，回执不泄露|
O03 studio O04_R16|研究工具说明关闭窗口和停止服务区别，扩展只读|基金等采用导入，未提供托盘与系统级升级
O04 operations O04_R16 isolated_restore migrate_unverified|独立数据库备份读回，账户、配置、资料、建议一致，旧计划迁移|未使用生产数据进行版本降级演练"""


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
