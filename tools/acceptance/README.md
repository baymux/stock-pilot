# Stock Pilot 本地验收工具

从仓库根目录用项目的 Python 运行，无额外依赖。仅 capture 和 observe 的在线模式会读取公开行情。所有命令都不读取用户账本、模型密钥或通知地址，不发送委托和通知。输出放在仓库外的独立目录，原始行情和模型档案请按使用权限自行保管。

## 一次完整的本地复验

```sh
export PYTHONDONTWRITEBYTECODE=1
RUN_DIR="$(mktemp -d)"
echo "$RUN_DIR"
python3 -m unittest discover -s tests -p 'test_acceptance_tools.py' -v
python3 -m tools.acceptance.recovery > "$RUN_DIR/recovery.json"
python3 -m tools.acceptance.capture "$RUN_DIR/market.json" --days 500
for bps in 0 5 10
do
    python3 -m tools.acceptance.study "$RUN_DIR/market.json" "$RUN_DIR/study-$bps" --bps "$bps"
done
python3 -m tools.acceptance.study "$RUN_DIR/market.json" "$RUN_DIR/repeat" --bps 5
cmp "$RUN_DIR/study-5/replay.json" "$RUN_DIR/repeat/replay.json"
```

- `recovery` 在全新临时库内模拟 2 万元本金，以 10 元买入后按每次 100 股、11 元分批退出。核对中断回滚、备份重开、恢复、流水、现金、持仓、缓存和 SQLite 完整性。1、2、3 次卖出的预期净额依次为 89.45、183.90、278.35 元。任何差异均导致非零退出。测试仅覆盖默认费率。
- `capture` 在收盘后抓取固定的 5 只股票、4 只 ETF 和两个指数，支持 150 到 500 根日线。缺样本、日期错位、非递增、已知日历缺口、标的缺前复权口径或价格异常均停止。日历未覆盖的年份仅比对共同日期序列。固定名单存在选择偏差，前复权可能事后变化。复验必须保留同一份输入。
- `study` 只读取本地文件，输出目录必须不存在。`matrix.csv` 每行一个配置，`replay.json` 包含输入标识、引擎文件摘要、分段日期、候选集、逐笔审计、逐日总账与分段结果。同一输入同一代码重放应逐字节一致。不同时间重新采集会改变快照标识。

## 回放口径

1. 按输入长度的前 60% 划出开发段，其中前 60 根预热，剩余日期按 2 比 1 划为历史段与验证段。最后 40% 单独作为留出段。每段用前 60 根预热，清空持仓并重置资金。三档参数固定，无训练和择优。留出段另做每 50 天重置的独立窗口，末尾不足 2 日标明不计。窗口结果不拼接复利。
2. 股票和 ETF 分池，分别运行稳健、正常、激进，资金为 5 千、2 万、10 万元，叠加 AI 开关。仅比较项目短线组合加偏好过滤。开盘撮合使用上一日收盘信号，按整手、单票、总仓和现金上限执行。未平仓按期末收盘计价。只在输入提供明确停牌或涨跌停字段时应用相应限制，普通历史日线不能证明实际排队成交。
3. `execution_audit` 区分成交、拒绝和顺延。按模拟成交价复算费用与每个交易日的余额、持仓。每日明细依次为日期、现金、总资产、累计费用。任一账实差异会中断。成交额按开盘原价估算，双边换手除以平均总资产，滑点金额按成交额乘基点数再除以一万估算。净值已计滑点，不重复扣除。
4. 矩阵中的收益为分段总收益百分比，超额为百分点。其余指标取留出段，成交数 trades 为闭合交易数，entries 为买入数。无交易的胜率、缺盈利或亏损的盈亏比留空。沪深 300、中证 500 用首末收盘价，510300 按首日收盘加滑点、整手和费用买入，保留余款，期末按收盘市值。指数仅用于比较。每日按截至前一日的沪深 300 近 20 日涨幅分组，超过 3% 为上涨、低于 -3% 为下跌，其余为震荡，仅用于归因。分组 fills 为买卖成交总次数。
5. 留出段以外层 `intervals` 与 `runs[配置].holdout` 为准。每段内部引擎自带的 in_sample 与 out_of_sample 是该段内再次切分的辅助字段。固定样本回放不能证明全市场、真实成交或未来表现。

## 使用已有的 AI 决策

给 study 增加 `--reviews "$RUN_DIR/reviews.json"`。文件顶层键为矩阵 run 去掉 -ai 的配置名，下一层为 YYYY-MM-DD。候选列表逐日对照 replay.json 的 eligible。每条记录必须包含下列字段。

| 字段 | 要求 |
|---|---|
| configuration、origin、model | 对应配置名、model、固定的模型与版本标识 |
| as_of、evidence_id | 信号日北京时间 15 点起至当天结束前的带时区时间，唯一存档编号 |
| candidates、selected | 与当日偏好候选完全一致的有序代码列表，及其无重复子集 |
| decision | PICK 对应非空选择，ABSTAIN 对应空列表 |

选择只能缩小可买范围。缺少任一非空候选日的历史判断，该段不计算 AI 收益。错日、串配置、混用模型或越界选择会停止执行。保留真实请求、参数、原始回复和时间证明供复核。工具只做结构和时间一致性检查，无法证明档案产生时间或真实性。不要事后补造判断，也不要把量化回退计入模型表现。

## 记录当前时段

```sh
BUILD_ID="$(git rev-parse HEAD)"
python3 -m tools.acceptance.observe "$RUN_DIR/observation" --build "$BUILD_ID" --full
python3 -m tools.acceptance.observe "$RUN_DIR/observation" --build "$BUILD_ID" --summary-only
```

上例的提交号只适用于干净工作区。有未提交改动时，改用包含全部候选源文件内容的构建摘要。每次调用采集一次，默认核对三只公开报价。加 --full 时额外抓取 ETF 和沪深 A 股批次，仅保留批次元数据。在线模式每次写一份独立 JSON，离线汇总按指定构建重新生成 coverage.csv，不自动调度。

按北京时间 [08:00,09:30)、[09:30,11:30)、[11:30,13:00)、[13:00,15:00)、[15:00,24:00) 分组。跨时段、未知日历、休市、不同构建不合并，缺日中断连续计数。同日同段重复采样只记一次。失败也保留，覆盖统计只表示尝试过。验收仍需核对来源异常与恢复、事件、账本、通知送达、休市行为和连续 20 个交易日的完整记录。

## 趋势与成本对照

在相同快照上分别使用 `--style short` 和 `--style trend`。前者为原始短线，后者在原信号基础上要求 20 日均线位于 60 日均线上方，且 60 日均线高于五个交易日前。模拟开盘买入前按整手数量、同一开盘价及双边费用和滑点估算往返成本，超过 0.80% 则拒绝。止损 3%，止盈 6%，跌破 20 日线或持仓满 20 个交易日也触发下一可成交开盘的退出。卖出当日及下一交易日不再产生该标的买入信号。持仓上限与风险参数仍生效。

```sh
python3 -m tools.acceptance.study "$RUN_DIR/market.json" "$RUN_DIR/short" --bps 5 --style short
python3 -m tools.acceptance.study "$RUN_DIR/market.json" "$RUN_DIR/trend" --bps 5 --style trend
python3 -m tools.acceptance.delivery
```

趋势策略的回放键以 trend- 开头，防止误用其他策略的 AI 记录。可将比较基准 510300 标为 benchmark_only 以排除其交易。对照时共同检查净收益、回撤、仓位和买入笔数，剔除成交导致的空仓会影响结果。delivery 只使用本地回环 HTTP 接收端和临时数据库，覆盖三种消息格式以及空回执、重试和去重。外部渠道须另外核实。
