/* 研究区只读展示，所有金额与分数取自后端，实盘仅手动登记。 */
(() => {
  const esc=escapeHtml, host=$("studioBody");
  const btn=(title,attr)=>`<button type="button" ${attr}>${esc(title)}</button>`;
  const tool=(title,key)=>btn(title,`data-studio="${esc(key)}"`);
  const go=(title,key)=>btn(title,`data-open="${esc(key)}"`);
  const note=s=>`<p class="sp-note">${esc(s)}</p>`;
  const fields={title:"标题",code:"代码",codes:"关联证券",name:"名称",text:"内容",active:"现用内容",payload:"记录",id:"编号",ref:"关联编号",before:"变更前",after:"变更后",revisions:"修订记录",revision:"版本号",created_at:"记录时间",values:"指标值",hm:"时分",volume:"成交量",time:"时点",open:"开盘",close:"收盘",high:"最高",low:"最低",etf:"相关基金",height:"连板高度",industry:"行业",pattern:"涨停形态",concepts:"关联概念",sectors:"关联行业",partial:"部分覆盖",scope:"范围",total:"总数",outgoing:"流出（元）",incoming:"流入（元）",sources:"资料来源",points:"分时价格",note:"说明",members:"包含证券",leader:"领涨",sealed:"涨停",rows:"明细",strategy:"策略",score:"观察分",side:"方向",qty:"数量",status:"进度",fee:"费用",kind:"类别",event:"事件",action:"操作",risk:"风险",tags:"标签",original:"原文",model:"模型",invalid:"失效条件",plan_id:"计划编号",filled_at:"成交时间",book:"账户",account:"账户",enabled:"启用",real:"实盘手记",paper:"模拟盘",order_id:"委托编号",receipt_id:"回执编号",url:"原文链接",watch:"关注",ratio:"占比",last:"最新价",rating_change:"评级变化",previous_rating:"上次评级",captured:"采集时间",count:"条数",pages:"来源页数",linked_at:"关联时点",subject:"关联标识",conflict:"数据冲突",muted:"静音",held:"持仓中",trade_id:"成交编号",digest:"版本标识",permissions:"权限",snapshot:"观察批次",trend:"趋势",signals:"信号",plans:"交易计划",updated_at:"更新时间",actions:"执行动作",limit:"限额",valid_until:"有效期",period:"周期"};
  const plain=v=>v==null||v===""?"暂无":({true:"是",false:"否",real:"实盘手记",paper:"模拟盘",BUY:"买入",SELL:"卖出",WAIT:"观察",ok:"完成",failed:"失败",closed:"休市",partial:"部分完成",active:"有效",filled:"已成交",cancelled:"已撤销"})[String(v)]??String(v);
  function table(rows,columns,formatter=null){
    if(!rows.length)return note("暂无明细");
    return `<div class="pc-table"><table class="data-table"><thead><tr>${Object.values(columns).map(t=>`<th>${esc(t)}</th>`).join("")}</tr></thead><tbody>${rows.map((r,i)=>`<tr>${Object.keys(columns).map(k=>{
      const v=r[k],cell=formatter?.(k,v,r,i);
      return `<td>${cell??(Array.isArray(v)?raw(v):typeof v==="object"&&v?raw(v):esc(plain(v)))}</td>`;
    }).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  const sourceBtn=i=>btn("修订记录",`data-source-row="${i}"`);
  const signed=(n,percent=false)=>`<b class="${pctClass(n)}">${esc(percent?pct(n):money(n))}</b>`;
  function indexView(x,i){
    const a=x.points.map(p=>p.price),chosen=JSON.parse(localStorage.spIndices||'["sh000001","sz399001"]');
    return `<article><div class="sp-line"><b>${esc(x.name)}　${esc(x.code)}</b>${btn(chosen.includes(x.code)?"移出对比":"加入对比",`data-index-pick="${esc(x.code)}"`)}</div>
      ${note(x.source+" · "+x.at+" · "+a.length+" 个采样点")}
      ${a.length?row("最新 "+a.at(-1),esc("首点 "+a[0]+"　分时高 "+Math.max(...a)+"　分时低 "+Math.min(...a)))+spark(a)+
        note(x.points[0].hm+" 至 "+x.points.at(-1).hm+" · 按分钟采样，非逐笔最高最低")+
        more("查看分时点位",table(x.points,{hm:"时刻",price:"指数点位"})+sourceBtn(i)):note("分时缺失")}</article>`;
  }
  function raw(x){
    if(!x||typeof x!=="object")return esc(plain(x));
    if(Array.isArray(x)){
      if(!x.length)return note("暂无记录");
      if(x.every(v=>!v||typeof v!=="object"))return esc(x.map(plain).join("、"));
      if(x.every(v=>v&&typeof v==="object"&&!Array.isArray(v))){
        const keys=[...new Set(x.flatMap(v=>Object.keys(v)))].filter(k=>!/(password|secret|token|api_key|credential)/i.test(k));
        return table(x,Object.fromEntries(keys.map(k=>[k,fields[k]||labels[k]||k.replaceAll("_"," ")])));
      }
      return x.map(v=>`<div>${raw(v)}</div>`).join("");
    }
    return '<dl class="pc-facts">'+Object.entries(x).filter(([k,v])=>!/(password|secret|token|api_key|credential)/i.test(k)&&v!=null).map(([k,v])=>{
      const t=fields[k]||labels[k]||k.replaceAll("_"," ");
      return typeof v==="object"?`<div class="pc-wide"><dd>${more(t+(Array.isArray(v)?" · "+v.length+" 条":""),raw(v))}</dd></div>`:
        `<div><dt>${esc(t)}</dt><dd>${esc(plain(v))}</dd></div>`;
    }).join("")+"</dl>";
  }
  const more=(title,html)=>`<details><summary>${esc(title)}</summary>${html}</details>`;
  const heading=s=>`<h3>${esc(s)}</h3>`;
  const pct=v=>v==null?"待核":fmtPct(v);
  const money=v=>v==null?"待核":fmtMoney(v);
  const grid=items=>`<div class="sp-grid">${items.join("")}</div>`;
  const row=(name,body)=>`<div class="sp-line"><b>${esc(name)}</b>${body}</div>`;
  const input=(id,label,value="",type="text",attrs="")=>`<label>${esc(label)}<input id="${id}" type="${type}" value="${esc(value)}" ${attrs}></label>`;
  const select=(id,options,selected)=>`<select id="${id}" aria-label="${esc(Object.values(options)[0])}">${Object.entries(options).map(([k,v])=>
    `<option value="${esc(k)}" ${k===selected?"selected":""}>${esc(v)}</option>`).join("")}</select>`;
  const options={real:"实盘手工记录",paper:"模拟账户"};
  const title={home:"数据与工具",market:"行情资料",limits:"账户预算试算",receipt:"实盘回执与核对",quick:"新手选股",minutes:"历史分时",report:"订单流日报",tools:"工具与权限"};
  const jump={R02:"review/ledger",R03:"desk/events",R05:"desk/boards",R09:"recommend/rules",R10:"recommend/nl_screen",
    R12:"plan/recap",R13:"plan/execute"};
  const labels={at:"发生",seen:"本机捕获",source:"来源",day:"交易日",pct:"涨跌 %",zone:"时区",session:"交易状态",
    unit:"单位",net:"净额",delta:"区间变化",duration:"持续秒数",sector:"行业",agency:"机构",rating:"评级",issued:"发文",effective:"生效",
    balance:"融资余额",short:"空头 / 融券",long:"多头",contract:"合约",finance_day:"融资日期",short_day:"融券日期",change:"变化",
    source_time:"源时刻",category:"类别",seat:"席位",seats:"范围",basis:"依据",identity:"身份",reason:"原因",system:"体系",
    median:"中位涨跌 %",first_seen:"首次可见",summary:"摘要",detail:"触发",state:"状态",permission:"权限",version:"版本",
    history:"变更",index:"跟踪指数",amount:"成交额",shares:"份额",nav_day:"净值日",nav:"净值",rule:"申赎规则",price:"价格",
    heat:"热度",heat_change:"热度变化",language:"语言 / 翻译",precision:"精度",buy:"买方席位",sell:"卖方席位"};
  const hints={M02:"按披露与首次可见时间归档，未来条目不提前计入。",M03:"尚无可直接取用的彭博授权源，请仅导入获准使用的内容。",
    ticks:"公开成交明细按时段合并，缺逐笔编号和完整性证明。订单流日报需有授权的逐笔数据，不能用分时成交量代替。",
    M11:"按交易日列出可核对买卖席位与净额的上榜原因，同一证券可能多次上榜，不能合计。",
    limit:"取最近已收盘交易日。收盘封住且曾开板计作回封。炸板池没有炸板时刻，首次触板时间不能代替。",
    fund:"申赎规则及净值日期需要基金管理人披露，不能拿场内价格代替。",
    M04:"各市场交易时段不同，隔夜涨跌只作背景。",M06:"中金所排名暂未接通。需导入注明合约、席位范围与日期的多空持仓。",
    M08:"东财主力净额、同花顺资金榜与新浪各档净额口径不同，不能相加。",M09:"单日累计与区间变化均为元。冲突记录暂停比较。",
    M10:"多个概念可能包含同一股票，各榜金额不可相加。",M12:"龙虎榜仅披露席位，缺少可靠游资归属依据，不能直接认定身份。",
    M17:"仅供外围研究，不进入国内交易池。",M18:"将离开本机。网站不可用时请稍后重试，内容不进入交易判断。",
    M19:"两融按各自披露日期归档，不作为盘中资金信号。",R04:"未连接通达信授权来源，需导入异动记录。空记录不能说明市场没有异动。",
    ETF:"与场外基金分开。未提供同期净值与折溢价来源时不估算溢价。",R08:"仅本机保存。暂未开放公开发布或账户上传。",
    R16:"按账户独立存放，仅作研究材料。外部内容不执行、不发送给模型。"};
  let info={}, current="", revision=0, day="", account="real", latest, briefId=0;
  const post=async(path,data)=>{
    const r=await apiPost("/api/"+path,data);
    if(!r.ok) throw new Error(r.error||"未保存");
    return r.data;
  };
  const get=async(path,params={})=>(await apiGet("/api/"+path+"?"+new URLSearchParams(params))).data;
  const stock=(code,name=code)=>/^\d{6}$/.test(code)?btn(name,`data-preview="${code}"`):esc(name);
  function opportunity(r) {
    const budget=r.budgets?.real;
    const body=`<div class="sp-tags">${r.parts.map(p=>`<span>${esc(p.name)} ${p.value??"缺失"} × ${p.weight}%</span>`).join("")}</div>`+
      (r.strategies||[]).map(s=>`<div class="sp-opinion">${row(s.strategy,esc(({BUY:"看强",SELL:"看弱",WAIT:"观察"})[s.direction]))}${note(s.basis||"无旧版依据")}</div>`).join("")+
      note("三项意见共享观察分，缺失按 50 估计，分歧时暂停新增。")+note(r.evidence.join(" · "))+
      note("信号反转、出现新公告或过期时作废。")+
      (budget?note("实盘仅测算 "+budget.qty+" 股 · "+budget.reason)+note("模拟仅测算 "+r.budgets.paper.qty+" 股 · "+r.budgets.paper.reason)+
      note(Object.entries(budget.caps||{}).map(([k,v])=>k+" "+money(v)).join(" · ")):"")+
      (r.previous?note("上次 "+r.previous.at+" · "+r.previous.reason):"")+stock(r.code,"查看个股");
    return `<article>${row(r.name+" "+r.code,`<strong>${r.score} 分</strong>`)}
      <div>${esc(r.reason)}</div>${note(r.next_at?"下次检查 "+r.next_at:"暂无定时检查")}${more((r.conflict?"意见冲突":"策略依据")+" · 覆盖 "+r.coverage+"%",body)}</article>`;
  }
  async function brief(ref=""){
    const id=++briefId, target=$("dayBrief");
    try{
      const d=await get("advice/today",{id:ref});
      if(id!==briefId)return;
      latest=d;
      const r=d.run, list=r.rows||[], risks=d.risks;
      desk.tags=Object.fromEntries(list.map(x=>[x.code,x.tags.join(" ")]));
      if(!target.querySelector(".pc-tasks details[open]")&&window.desktopBrief?.(target,d,opportunity))return;
      if(target.querySelector(".pc-tasks details[open]"))return;
      const expanded=target.querySelector(".sp-fold")?.open??(innerWidth>900);
      if(target.querySelector("details[open]:not(.sp-fold)")&&!ref)return;
      const age=r.at?Math.floor((Date.parse(d.now.replace(" ","T"))-Date.parse(r.at.replace(" ","T")))/1000):null;
      const freshness=age==null?"等待采集":age<0?"时间待核":age<60?age+" 秒前":age<3600?Math.floor(age/60)+" 分钟前":r.at;
      target.innerHTML=`<div class="sp-lead"><div><small>今日 · 实盘手工记录　${money(d.account.cash)} 可用</small>
        <h2>${esc(d.message)}</h2><span>快照 ${esc(freshness)}　${esc(d.next?"下次检查 "+d.next.slice(5):jobStates[d.job]||"待核对")}</span></div>
        ${tool("预算试算","limits")}</div>
        <div class="sp-tasks">${go("持仓待办 · "+risks.length,"holdings/coach")}${tool("观察 · "+list.length,"R02")}${go("待确认 · "+d.plans.length,"plan/execute")}
        ${tool("待核对 · "+d.pending.length,"receipt")}</div>
        ${risks.length?`<details><summary>${esc(risks[0].name)} · ${esc(risks[0].reason)}</summary>${select("riskBook",{all:"全部账户",...options})}${risks.map(r=>`<div data-risk-book="${r.book}">${row(options[r.book]+" · "+r.name,stock(r.code))}${note(r.reason+" · 可卖 "+r.sellable+" 股 · 费后估算 "+money(r.pnl))}</div>`).join("")}</details>`:""}
        ${r.market?more(r.market.label+" · "+r.market.reason,note(r.summary)+note("观察范围拦截 "+r.blocked+" 只，宽度按完整沪深快照统计。")+btn("配置采集",'data-setting="timers"')):""}
        <details class="sp-fold"><summary>观察依据与常用资料</summary>
        ${list.length?`<div class="sp-picks">${list.slice(0,3).map(opportunity).join("")}</div>`:note("没有可展示的建议。可先设置账户或查看自选。")}
        <div class="sp-foot">${btn(d.prior.day?d.prior.day+" 复盘 · 已实现 "+money(d.prior.realized):"上次结果 · 待积累",`data-open="plan/recap" data-recap-day="${esc(d.prior.day||"")}"`)}
        ${tool("行业资金","M09")}${tool("市场快讯","M01")}${tool("两融日期","M19")}${tool("新手选股","quick")}</div></details>`;
      target.querySelector(".sp-fold").open=expanded;
      if($("riskBook"))$("riskBook").onchange=e=>target.querySelectorAll("[data-risk-book]").forEach(row=>{
        row.hidden=e.target.value!=="all"&&row.dataset.riskBook!==e.target.value;
      });
      desk.tags=Object.fromEntries(list.map(x=>[x.code,x.tags.join(" ")]));
    }catch(e){target.textContent="暂时无法读取今日建议 · "+e.message;}
  }
  function directory(prefix,search=""){
    return grid(Object.entries(info.topics||{}).filter(([k,v])=>(!prefix||k.startsWith(prefix))&&(k+v).toLowerCase().includes(search.toLowerCase())).map(([k,v])=>tool(v,k)));
  }
  const catalogue=(name,keys)=>heading(name)+grid(keys.split(" ").map(k=>tool(info.topics[k],k)));
  function home(){
    return catalogue("观察与分析","R01 R02 R03 R04 R05 R09 R10")+
      catalogue("复盘与原始资料","R12 R13 ticks limit fund ETF")+
      catalogue("研究笔记与模板","R08 R16 R06 R07")+
      catalogue("系统与权限","R11 R14 R15")+
      heading("常用操作")+grid([go("选股预设","recommend/quick"),go("订单流日报","review/report"),tool("行情资料","market"),btn("账户与设置",'data-setting="accounts"')]);
  }
  function market(){
    return catalogue("市场与行业","M05 M07 M16 M11 M12 M19")+catalogue("资金流向","M08 M09 M10")+
      catalogue("消息与研究","M01 M02 M13 M14 M15")+catalogue("海外与其他资料","M03 M04 M06 M17 M18")+
      heading("看行情")+grid([go("全部行情","desk/universe"),go("智能盯盘","desk/pulse"),go("涨停与板块","desk/boards"),go("异动时间轴","desk/events"),go("资金样本榜","desk/flow")]);
  }
  const strategyGroups={value:"价值与财务",trend:"中线趋势",pullback:"回踩与低吸",speed:"短线突破",open:"早盘量价",flow:"资金与筹码",theme:"板块主线",news:"政策与事件",structure:"缠论与形态",etf:"ETF 与跨境风险",market:"大盘与复盘",multi:"多维综合"};
  function settingsHistory(){
    if(!info.jobs?.length)return note("还没有保存过定时策略变更。");
    const special={watch_auto_ranked:"按排名调整自选",watch_rank_enter:"入选排名上限",watch_rank_exit:"移出排名界限",watch_auto_limit:"自选数量上限（只）",watch_auto_enter:"入选分数",watch_auto_exit:"移出分数",condition_interval_sec:"模拟条件单周期（秒）",auto_interval_sec:"模拟交易周期（秒）"};
    const setting=k=>special[k]||((nameOf[k.replace(/_(interval_sec|enabled)$/,"")]||"定时任务")+(k.endsWith("_interval_sec")?"周期（秒）":"开关"));
    return info.jobs.map(({payload:p,created_at:at,ref})=>{
      if(ref==="selection")return `<article>${row(at+" · 统一选股池",esc(p.enabled?"启用":"暂停"))}
        ${note("分析时间（北京时间）　"+(p.times?.join("、")||"未设置"))}
        ${note("选股范围　"+(p.groups?.map(k=>strategyGroups[k]||"其他策略").join("、")||"未设置"))}
        ${note("AI 复核　"+(p.ai?"启用":"关闭"))}</article>`;
      const rows=Object.entries(p.changes||{}).map(([key,[before,after]])=>({item:setting(key),before,after}));
      return heading(at+" · 定时策略")+table(rows,{item:"设置项",before:"原设置",after:"新设置"});
    }).join("");
  }
  function contractSummary(c){
    const dictionary={account:"账户",market:"交易市场",strategy:"策略",limit:"金额上限",session:"授权会话",expiry:"有效期",revocation:"撤销授权",client_id:"客户端编号",capabilities:"查询权限",cash:"查询现金",sellable:"查询可卖数量",precheck:"预检查",submit:"提交委托",query:"查询委托",cancel:"撤销委托",fills:"查询成交",reconcile:"对账"};
    const names=list=>(list||[]).map(k=>dictionary[k]||"待定义").join("、");
    return note("仅保留接口说明，未授权，不能实盘下单。")+row("适用范围",esc(c.market))+
      row("授权必备信息",esc(names(c.required)))+row("预留操作",esc(names(c.methods)))+row("超时处理",esc(c.timeout));
  }
  function tools(){
    return heading("本地服务")+note("关闭窗口后服务仍可运行。停止本地进程会中断采集和模拟托管，不会撤销券商已有委托。当前网页无托盘、后台升级或一键退出系统功能。")+
      note("仅本机模拟账户可自动成交。基金净值、海外、合约和研究工具不具备交易权限。")+
      grid([btn("密钥可用性",'data-setting="health"'),btn("后台任务",'data-setting="timers"'),go("数据能力","review/capabilities"),tool("服务权限","R14"),tool("技能","R15")])+
      more("未来授权接口 · 已关闭",contractSummary(info.contract))+more("定时配置变更",settingsHistory());
  }
  function quick(prefix=""){
    return note("使用最近盯盘样本。执行时保存条件与结果，缺失数据不算命中。")+
      Object.entries(info.presets).map(([k,[name,formula,value]])=>`<article>${heading(name)}${note(formula)}
        <div class="sp-line">${input(prefix+"q-"+k,"阈值",value,"number",'min="0" step="any"')}${btn("保存并筛选",`data-quick="${k}"`)}</div><div id="${prefix}qr-${k}"></div></article>`).join("");
  }
  function limits(){
    return note("额外上限只会收紧现有风控，不能绕过策略限制。止损不保证最大亏损。")+
      select("spAccount",options,account)+`<form id="limitForm"><div class="sp-fields">${
      Object.entries({total:"总仓 %",single:"单只 %",daily:"每日新增元",order:"单笔元",reserve:"保留现金元",risk:"单笔风险元"}).map(([k,name])=>
        input("cap-"+k,name,(info.limits[account]||info.defaults)[k],"number",'step="any" min="0" required')).join("")}
        ${input("limitCode","六位代码",state.currentCode)}${input("limitPrice","最高价（试算）","10","number",'step=".001" min=".001" required')}
        ${input("limitStop","止损（试算）","9.7","number",'step=".001" min=".001" required')}</div>
        <button class="sp-primary">试算可容纳数量</button></form><div id="limitResult"></div>`+
      note(info.limits[account]?"上方为当前额外上限。":"暂未设置额外上限，上方仅为试算示例。")+
      btn("恢复原有风控，不设额外上限",'id="resetLimits"')+btn("查看原有仓位设置",'data-setting="budget"')+more("变更记录",raw(info.history.filter(x=>x.ref===account)));
  }
  function receipts(){
    const plans=latest?.plans||[], ids=Object.fromEntries(plans.map(x=>[x.id,"#"+x.id+" "+x.code+" "+x.name]));
    for(const r of info.orders)ids[r.plan_id]="#"+r.plan_id+" "+r.code;
    return note("只登记本人已在券商核对的买入结果。卖出请从持仓回填。状态未知时先查原委托，勿重复操作。")+
      grid([go("查看计划","plan/execute"),go("卖出与持仓","holdings/coach"),go("模拟流水","holdings/paper")])+
      info.orders.map(r=>row("#"+r.plan_id+" · "+r.code+" "+r.label,esc(r.filled+"/"+r.qty+" 股 · 占用 "+money(r.frozen))+
        btn("核对 "+r.order_id,`data-intent="${esc(r.order_id)}"`))).join("")+
      (!Object.keys(ids).length?note("还没有计划，请先查看实盘待确认。"):`<form id="receiptForm">
      <div class="sp-fields"><label>原计划（买入）${select("receiptPlan",ids)}</label><label>回执类型${select("receiptEvent",{submitted:"已委托",unknown:"状态未知",fill:"实际成交",cancelled:"撤销剩余",rejected:"拒绝",skipped:"未委托",expired:"已核实过期"})}</label>
        ${input("orderId","委托编号或本地核对号","","text","required")}${input("receiptId","本次唯一回执号","","text","required")}
        ${input("receiptQty","本次股数","","number",'min="1"')}${input("receiptPrice","实际价格","","number",'step=".0001" min=".0001"')}
        ${input("receiptFee","本次实际费用","","number",'step=".01" min="0"')}${input("receiptTime","成交时间（北京时间）","","datetime-local",'step="1"')}</div>
        <label><input type="checkbox" required> 我已核对券商实际结果</label><button class="sp-primary">登记回执</button></form>`)+more("回执记录",raw(info.events));
  }
  const dates=()=>input("spDate","交易日",day,"date");
  const datesByKey={}, filters={};
  const byCode=k=>["M13","M14"].includes(k);
  const validCode=c=>/^[036]\d{5}$/.test(c);
  const readCode=()=>{const v=$("spStock")?.value.trim()||"";if(v&&!validCode(v))throw new Error("请输入沪深股票六位代码");return v;};
  window.inlineStudio=async key=>{
    const target=$(key==="quick"?"rtab-quick":"vtab-report");
    const date=target.dataset.date||"";
    target.textContent="读取资料…";
    try{
      let body;
      if(key==="quick"){info=await get("studio");body=quick("inline-");}
      else body=report(await get("studio/report",{day:date}),input("inlineDate","交易日",date,"date"));
      if((target.dataset.date||"")!==date)return;
      target.innerHTML=heading(title[key])+body;
      target.onchange=e=>{if(e.target.id==="inlineDate"){target.dataset.date=e.target.value;window.inlineStudio(key);}};
    }catch(e){target.textContent="资料暂不可用，请重新进入核对。";}
  };
  function ordinate(v,low,range){
    return range ? 74-70*((v-low)/range) : 39;
  }
  function spark(values){
    if(!values?.length)return note("无有效曲线");
    const low=Math.min(...values),range=Math.max(...values)-low;
    return `<svg class="sp-spark" viewBox="0 0 500 78" preserveAspectRatio="none"><polyline points="${values.map((v,i)=>[i*500/Math.max(1,values.length-1),ordinate(v,low,range)].join(",")).join(" ")}" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function report(r,control=dates()){
    if(!r.records)return control+heading("当日没有可用分笔")+note(r.day+" · "+r.gap)+
      note("尚不能计算大额净买和行业排名。导入成交分笔后再查看。")+tool("查看分笔与导入要求","ticks")+
      (r.conflicts?.length?more("冲突记录",raw(r.conflicts)):"");
    return control+note(r.day+" · "+r.records+" 笔 · 大额净买 "+money(r.net)+" · "+r.gap)+
      (r.comparison?note(r.comparison.day+" 同刻净额 "+money(r.comparison.net)+" · 变化 "+money(r.comparison.delta)):"")+
      note("按前 20 个交易日可用分笔均额的两倍识别大额，最低 1 万，无样本用 50 万。中性单列，金额为元。")+
      r.sections.map(([name,codes],i)=>more((i+1)+"　"+name+" · "+codes.length+" 只",
        (i===1?raw(r.groups):"")+codes.map(c=>{
          const x=r.items[c];
          return more(x.name+" "+x.code+" · "+money(x.net),
            note("大额买 "+money(x.large_buy)+" / 卖 "+money(x.large_sell)+" · 中性 "+money(x.neutral)+" · 净买占比 "+x.ratio+"% · 主动股数差 "+x.shares_delta)+
            note("按成交额分档（元） · 4 万以下 / 4–20 万 / 20–100 万 / 100 万以上 "+x.tiers.map(v=>money(v)).join(" / "))+
            note("阈值 "+money(x.threshold)+" · 振幅 "+x.spread+"% · 样本连续 "+x.streak+" 日 · "+(x.held?"持仓":"未持有"))+
            note("累计大额净额 / 价格")+spark(x.minutes.map(m=>m.cumulative))+spark(x.minutes.map(m=>m.price))+
            more("分钟汇总",table(x.minutes,{hm:"时刻",price:"价格（元）",large_net:"大额净额（元）",cumulative:"累计净额（元）"}))+
            more("核对成交分笔",table(x.minutes.flatMap(m=>m.records),{at:"成交时间",side:"方向",price:"价格（元）",shares:"股数",source:"来源",trade_id:"成交编号"})));
        }).join(""))).join("")+more("冲突记录与版本",raw([r.conflicts,r.digest]))+tool("导入成交分笔","ticks");
  }
  function minutes(r){
    return `<div class="sp-line">${dates()}${input("histCode","代码",state.currentCode)}${select("histPeriod",Object.fromEntries([1,5,15,30,60].map(k=>[k,k+" 分"])),sessionStorage.spPeriod||"5")}${btn("查分时",'id="histGo"')}</div>`+
      note(r.day+" · "+r.source+" · "+(r.complete?"240 分钟齐全":"缺 "+r.missing.length+" 分钟，缺段不拼接"))+
      (r.bars.length?spark(r.bars.map(x=>x.close))+note(r.clock?"同刻 "+Number(r.clock.ratio.toPrecision(6))+" 倍 · 全天量进度 "+r.clock.progress+"%":"同刻五日样本不足")+more("各时段价格与成交量",table(r.bars,{time:"时刻",open:"开",high:"高",low:"低",close:"收",volume:"成交量（手）"})):note("这一天没有本地分时记录。可查看最新分析或从历史梯队回看日 K。"))+
      go("个股分析","chart")+more("异动",raw(r.events))+more("资金历史",raw(r.flows));
  }
  const nameOf={stock_diagnosis:"个股分析",holding_coach:"持仓复盘",strategy_pick:"策略筛选",radar:"智能盯盘",watch:"自选报价",monitor:"持仓检查",analysis:"日线分析",recap:"日终复盘",selection:"选股池更新",watch_auto:"自选增减",strategy:"模拟择策",breadth:"市场宽度",sector:"板块资金"};
  const metricUnit={budget:"手",volume:"倍",board:"只",mean:"%",breakout:"%"};
  const displayMetric=(n,key)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:2})+(metricUnit[key]||""):"待核";
  function metricReason(r){
    const text=String(r.reason||"").split(" · 实际 ")[0];
    return esc(text.replace(/(收盘|前收|此前 20 日高|前 20 日均价) (\d+(?:\.\d+)?)/g,
      (_,label,n)=>label+" "+Number(n).toLocaleString("zh-CN",{maximumFractionDigits:3})+" 元"));
  }
  function queryRecord(p,when){
    if(p.rules){
      const freshness={live:"盘中",closed:"收盘",stale:"已过期",delayed:"延迟",historical:"历史",missing:"缺价"};
      return `<article>${row("自定义规则 · "+when,esc((p.rows||[]).length+" 只"))}
        ${note(p.rules.map(rule=>rule.name).join("、"))}${more("查看筛选依据",table(p.rows||[],{code:"证券",quote:"行情状态",checks:"规则核对"},(k,v)=>{
          if(k==="code")return stock(v);
          if(k==="quote")return esc(freshness[v]||"待核");
          return esc(v.map(c=>c.rule_name+" · "+(c.matched?"符合":"未通过")).join("、")||"无记录");
        })+note("缺少数据的证券　"+(p.missing?.join("、")||"无")))}</article>`;
    }
    const [scope,price,low,high]=p.filters||[];
    const source=({iwencai:"同花顺问财",eastmoney:"东方财富",em:"东方财富","本机预设":"本机预设"})[p.engine]||"问句选股";
    const criteria=scope?[scope==="etf"?"场内 ETF":"沪深 A 股",price!=null?"价格低于 "+price+" 元":"", "涨跌幅 "+low+"% 至 "+high+"%","成交额至少 1 亿元"].filter(Boolean).join(" · "):"按原问句筛选";
    const outcome=p.items?"保留 "+p.items.length+" 只 · 已筛 "+p.covered+" 只 · 排除 "+p.filtered+" 只":p.reason||"尚无结果";
    return `<article>${row(p.keyword||"问句选股",esc(p.state||"待核"))}${note(when+" · "+source+" · "+outcome)}
      ${more("查看筛选依据",note(criteria)+note([p.only_affordable?"只看预算内":"不限制预算",p.check?"附加体检":"未启用体检","展示上限 "+p.limit+" 只"].join(" · "))+
        (p.items?.length?table(p.items,{code:"证券代码",state:"当时判断"},(f,v)=>f==="code"?stock(v):null):note(p.reason||"没有匹配的证券")))}</article>`;
  }
  function journal(x,k){
    const p=x.payload||{},when=p.at||x.created_at;
    if(k==="R02"){
      const a=p.rows||[],outcomes=new Map((x.outcomes||[]).map(r=>[r.code,r.status]));
      return `<article>${row(when+" · "+(p.market?.label||"行情待核"),btn("逐股看依据",`data-ref="${esc(x.ref)}"`))}
        ${note((p.status==="closed"?"收盘研究":"历史观察")+" · "+a.length+" 只 · 受阻 "+(p.blocked??"待核")+" 只 · 已过时的建议不能用于交易")}
        ${note(p.summary||"暂无批次说明")}
        ${more("对照评分、账户测算与回执",table(a,{code:"证券",score:"研究分",previous:"上次评分",reason:"当时判断与阻断原因",real:"实盘测算",paper:"模拟测算",outcome:"回执状态"},(f,v,r)=>{
          if(f==="code")return `<span class="pc-batch">${stock(v,r.name+" "+v)}</span>`;
          if(f==="previous")return v?esc(v.score)+"<small>"+esc(v.at.slice(11))+"</small>":"首次记录";
          if(f==="score")return `<b>${esc(v)}</b>`;
          if(f==="outcome")return esc(outcomes.get(r.code)||"无记录");
          if(f==="real"||f==="paper"){const b=r.budgets?.[f];return b?esc((b.qty??"待核")+" 股 · "+b.reason):"未测算";}
        })+note("当时下次检查 "+(p.next_at||"未排期")+" · 有效至 "+(p.valid_until||"未记录"))+
        (p.removed||[]).map(r=>note("移出 "+r.name+" · "+r.reason)).join(""))}</article>`;
    }
    if(k==="R11")return `<article>${row((nameOf[x.ref]||"本机任务")+" · "+when,esc(jobStates[p.state]||"待核"))}
      ${note(p.note||"无附加说明")}${note((p.duration!=null?"耗时 "+p.duration+" 秒":"未记录耗时")+(p.retry?" · 重试":""))}
      ${p.actions?.length?more("处理明细",table(p.actions,{code:"代码",name:"证券",event:"判断",detail:"依据"})):""}</article>`;
    if(k==="R10"&&x.kind==="screen_query")return queryRecord(p,when);
    if(["R09","R10"].includes(k)&&p.rows)return `<article>${row((p.title||"筛选记录")+" · "+when,esc("命中 "+p.rows.filter(y=>y.ok).length+" / "+p.rows.length))}
      ${note((p.formula||"")+" · 阈值 "+displayMetric(p.value,p.key))}${more("查看筛选依据",note("数值最多显示两位小数，是否通过按原始精度计算。")+table(p.rows,{code:"代码",name:"证券",metric:"当时数值",ok:"通过",reason:"依据"},(f,v,r)=>f==="metric"?esc(displayMetric(v,p.key)):f==="reason"?metricReason(r):null))}</article>`;
    return "";
  }
  function listing(x,k,i) {
    if(x.payload){const item=journal(x,k);if(item)return item;}
    if(k==="R06"||k==="R07")return `<article>${row(nameOf[x.name]||"分析模板",btn(k==="R07"?"预览并应用":"编辑模板",`data-template="${i}"`))}
      ${note(x.permission+" · "+x.fee)}${more("查看当前内容",`<p class="pc-prose">${esc(x.active)}</p>`)}${k==="R07"?note(x.text):""}</article>`;
    if(k==="R03")return `<article>${row(x.at+"　"+x.title,esc(x.kind||"异动"))}${note(x.detail+" · "+x.source)}
       ${note([...(x.sectors||[]),...(x.concepts||[])].join(" · ")||"暂无关联题材")}
       ${(x.codes||[]).map(c=>stock(c)).join("")} ${sourceBtn(i)}
       ${x.codes?.length?btn("切换静音",`data-mute="${esc(x.codes[0])}"`):""}</article>`;
    if(k==="R05")return `<article>${row(x.at+" · "+x.name,stock(x.code))}${note(x.detail+" · "+(x.industry||"行业待核")+" · "+x.source)}</article>`;
    if(k==="M05")return indexView(x,i);
    if(k==="limit")return `<article>${row(x.at.slice(0,10)+" · "+x.name+" · "+x.status,stock(x.code))}
      ${note([x.first_touch&&"首次触板 "+x.first_touch,x.last_seal&&"最后封板 "+x.last_seal,
        x.opens!=null&&"开板 "+x.opens+" 次",x.source,x.at].filter(Boolean).join(" · "))}${sourceBtn(i)}</article>`;
    if(k==="M11" && x.event_id)return `<article>${row(x.at.slice(0,10)+" · "+x.name,stock(x.code))}
      ${note(x.reason)}${row("榜单净买入（元）",esc(money(x.net)))}
      ${more("核对买卖席位",note("买方 · "+x.buy.join("、"))+note("卖方 · "+x.sell.join("、"))+sourceBtn(i))}</article>`;
    if(k==="M19" && x.unit==="元")return `<article>${row(x.finance_day+" · "+x.name,esc("融资净买入 "+money(x.net)))}
      ${note("融资余额 "+money(x.balance)+"　融券余额 "+money(x.short)+" · 人民币元")}
      ${note(x.source+" · 融券日期 "+x.short_day)}${sourceBtn(i)}</article>`;
    if(["M01","M13","M14"].includes(k)){
      const time=x.precision==="日期"?x.at.slice(0,10):x.at;
      const link=typeof x.url==="string"&&/^https?:\/\//.test(x.url)?`<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>`:"";
      return `<article>${row((x.held?"持仓 · ":"")+x.title,link)}
        ${note([time,x.source,x.agency,x.rating,x.change,x.category,x.sector].filter(Boolean).join(" · "))}
        ${x.summary&&x.summary!==x.title?note(x.summary):""}${[...new Set(x.codes||[x.code])].filter(Boolean).map(c=>stock(c)).join(" ")}
        ${more("来源与修订",note("首次记录 "+x.first_seen+" · "+x.sources.join("、"))+sourceBtn(i))}</article>`;
    }
    if(k==="M07")return `<article>${row(x.name,signed(x.median,true))}${note(x.system+" · "+x.at+" · "+x.members.length+" 只 · 右侧为中位涨跌幅")}
      ${row("领涨",stock(x.leader.code,x.leader.name||x.leader.code))}${more("查看成员与涨停记录",table(x.members,{code:"代码",name:"名称",pct:"涨跌幅",sealed:"涨停"},(field,v)=>field==="code"?stock(v):field==="pct"?signed(v,true):null)+sourceBtn(i))}</article>`;
    const name=x.title||x.name||x.code||x.ref||x.symbol||x.contract||"本地记录";
    const text=Object.entries(labels).filter(([key])=>x[key]!=null&&typeof x[key]!=="object").map(([key,label])=>label+" "+x[key]);
    const link=typeof x.url==="string"&&/^https?:\/\//.test(x.url)?`<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">外部原文 ↗</a>`:"";
    const codes=(k==="M07"?x.members.map(m=>m.code):x.codes)||[];
    const members=Array.isArray(codes)?codes.map(c=>stock(c)).join(" "):"";
    const value=x.conflict?"同刻冲突":x.net!=null?money(x.net):x.pct!=null?pct(x.pct):"";
    return `<article>${row((x.held?"持仓 · ":"")+name,`<strong class="${pctClass(x.net??x.pct)}">${esc(value)}</strong>`)}
      ${x.code&&/^\d{6}$/.test(x.code)&&!["M05","M09","M10"].includes(k)?stock(x.code):""} ${link}
      ${note(text.join(" · ")||x.created_at||x.source||"本地研究")}
      ${x.kind?note(x.kind):""}${x.payload?.summary?note(x.payload.summary):""}
      ${k==="M16"&&x.divergence?note("热度与涨跌方向背离"):""}
      ${k==="M15"&&Array.isArray(x.etf)?row("相关 ETF",x.etf.map(c=>stock(c)).join(" ")):""}
      ${k==="R03"?note("行业 "+(x.sectors?.join("、")||"未覆盖")+" · 概念 "+(x.concepts?.join("、")||"未覆盖")+" · 同日板块快照 "+(x.linked_at||"缺失"))+members:""}
      ${k==="M15"?note("观点供查阅，不影响评分"):""}
      ${k==="M11"?note("买方 "+[x.buy].flat().join("、")+" · 卖方 "+[x.sell].flat().join("、")):""}
      ${k==="R16"?note(x.payload.day+" · "+x.payload.source)+x.payload.paragraphs.map((p,n)=>row((n+1)+"　"+p,btn("引用至观察",`data-cite="${x.id}" data-paragraph="${n+1}"`))).join(""):""}
      ${k==="R03"&&x.codes?.length?btn("切换静音",`data-mute="${esc(x.codes[0])}"`):""}
      ${k==="M07"?row("领涨",stock(x.leader.code,x.leader.name||x.leader.code))+row("涨停",x.sealed.map(c=>stock(c)).join(" ")||"暂无已核实记录"):""}
      ${k==="M05"?btn(JSON.parse(localStorage.spIndices||'["sh000001","sz399001"]').includes(x.code)?"移出对比":"加入对比",`data-index-pick="${esc(x.code)}"`):""}
      ${k==="M08"?btn("历史",`data-history-code="${esc(x.code)}"`):""}
      ${k==="R01"?note((x.payload.model||"模型待核")+" · "+x.payload.invalid)+note("此后同股实盘流水 "+x.results.length+" 笔，不能据此归因")+(x.payload.snapshot?btn("看当时观察",`data-ref="${esc(x.payload.snapshot)}"`):""):""}
      ${k==="R02"?note("本批移出 "+(x.payload.removed||[]).length+" 只")+more("回填结果",x.outcomes.map(o=>note(o.code+" · "+o.status)).join(""))+btn("原建议",`data-ref="${esc(x.ref)}"`):""}
      ${k==="R07"||k==="R06"?btn(k==="R07"?"预览并应用":"编辑模板",`data-template="${i}"`):""}
      ${more("详情及来源"+(x.revisions?" · "+x.revisions.length+" 条":""),members+raw(x)+
        (x.subject?btn("查看原始修订",`data-source-row="${i}"`):""))}</article>`;
  }
  function indices(){
    const chosen=JSON.parse(localStorage.spIndices||'["sh000001","sz399001"]');
    const rows=panelData.rows.filter(r=>chosen.includes(r.code));
    if(!rows.length)return note("选择关注指数，按同一交易日相同时刻比较。");
    const common=rows[0].points.filter(p=>rows.every(x=>x.at.slice(0,10)===rows[0].at.slice(0,10)&&x.points.some(t=>t.hm===p.hm))).map(p=>p.hm);
    if(common.length<2)return note("缺少同周期数据");
    const lines=rows.map(x=>{const a=common.map(h=>x.points.find(p=>p.hm===h).price);return a.map(v=>100*(v/a[0]-1));});
    const values=lines.flat(),min=Math.min(...values),span=Math.max(...values)-min;
    return `<svg class="sp-spark" viewBox="0 0 500 78" preserveAspectRatio="none">${lines.map((v,i)=>`<polyline points="${v.map((n,j)=>[j*500/(v.length-1),ordinate(n,min,span)].join(",")).join(" ")}" stroke="hsl(${(i*103+252)%360} 75% 42%)" fill="none" vector-effect="non-scaling-stroke" stroke-width="2"/>`).join("")}</svg>`+
      note(rows[0].at.slice(0,10)+" · "+common[0]+"—"+common.at(-1))+
      rows.map((x,i)=>`<span style="color:hsl(${(i*103+252)%360} 75% 42%)">● ${esc(x.name)} ${esc(pct(lines[i].at(-1)))}　</span>`).join("");
  }
  let panelData;
  function panel(k,d){
    panelData=d;
    let top=note(hints[k]||"");
    if(jump[k])top+=go(({R02:"查看成交与推荐台账",R03:"查看异动时间轴",R05:"查看涨停与板块",R09:"查看自定义规则",R10:"进入问句选股",R12:"查看交易复盘",R13:"核对交易计划"})[k],jump[k]);
    if(k==="R11")top+=btn("设置定时策略",'data-setting="timers"')+more("设置变更",settingsHistory());
    if(k==="R12")top+=tool("核对回执","receipt")+go("模拟流水","holdings/paper");
    if(k==="M08")top+=go("盯盘样本榜","desk/flow")+select("spScope",{all:"全部样本",watch:"仅自选"})+btn("切换净额排序",'id="flowSort"');
    if(k==="M05")top+=tool("行业排名","M07")+tool("ETF 资料","ETF")+`<div id="indexLines">${indices()}</div>`;
    if(k==="M10")top+=go("按日期筛选涨停数 > 10","desk/themes");
    if(k==="R03")top+=note("已静音 · "+(d.muted.join("、")||"无"));
    if(k==="R09"||k==="R10")top+=tool("使用预设","quick");
    if(k==="M07")top+=select("industrySystem",Object.fromEntries(["全部体系",...d.rows.map(x=>x.system)].map(v=>[v,v])));
    if(k==="R16"||k==="R08")top+=`<form id="knowledgeForm">${k==="R16"?select("spAccount",options,account):""}${input("noteSource","来源 / 主题","","text","required")}${input("noteDate","资料日期","","date","required")}
      <textarea id="noteText" placeholder="逐段输入，仅本机留存" required></textarea><button>保存到本机</button></form>`;
    if(k==="R16")top+=input("citeCode","关联最新观察代码",state.currentCode)+note("仅在本账户留存，原评分和模型输入不变。新资料等下次观察后可引用。")+
      d.citations.map(({payload:p})=>more(p.code+" · "+p.at,note(p.reason)+note(p.source+" "+p.day+" 第 "+p.paragraph+" 段 · "+p.text)+btn("当时观察",`data-ref="${esc(p.observation)}"`))).join("");
    if(k==="R06")top+=more("变更及回滚",d.history.map((x,i)=>row(x.created_at+" · "+(nameOf[x.ref]||"模板"),btn("回滚",`data-revert="${i}"`))+raw(x.payload)).join("")||note("暂无模板变更记录。保存修改后，可在这里查看历史版本并回滚。"));
    if(k==="R05")top+=dates()+note("涨停池 · "+(d.feed.at||"未采集")+" · "+(d.feed.reason||"仅供回看"));
    if(d.fields){
      const f=d.feed, sample=d.rows.some(x=>x.partial);
      const stateText=({ok:"已采集",failed:"采集中断，保留已有资料",empty:"本轮来源返回零条，保留已有资料",partial:"部分覆盖"})[f.state]||
        (k==="R03"?"本地盯盘记录":d.online?"尚未采集":d.rows.length?"已导入本地资料":"未接入在线源，需要自行导入有权使用的资料");
      top+=`<div class="sp-line">${dates()}${d.online?btn("刷新来源",'id="spFetch"'):""}${byCode(k)?input("spStock","证券代码",filters[k]||"")+btn("筛选本机记录",'id="spApply"'):""}${day?btn("清除日期",'id="spClear"'):""}</div>`+
        note([stateText,f.at&&"最近采集 "+f.at,f.source,f.reason,day&&"筛选 "+day,day&&d.online&&"刷新只更新最新资料，保留所选日期"].filter(Boolean).join(" · "))+
        (sample&&k==="M07"?note("仅涨停池与同日行情交集，不能代表全行业排名。"):sample?note("仅同花顺首页样本，时间为网页响应时间，未核实成交时刻，不能用于交易判断。"):"")+
        more("导入有权使用的本地 JSON",note("UTF-8 数组。必填 at（北京时间 YYYY-MM-DD HH:MM:SS）、source（来源）、"+d.fields)+
          '<input type="file" id="sourceFile" accept=".json">'+btn("确认导入",'id="spImport"'));
    }
    return top+`<div id="spItems"></div>`+(d.before?btn("更早记录",`data-before="${d.before}"`):"");
  }
  let descending=true;
  function drawRows(){
    const k=current, d=panelData;
    let rows=d.rows.slice(),caption="";
    if(k==="M08"){
      const watch=$("spScope").value==="watch";
      if(watch)rows=rows.filter(x=>d.watch.includes(x.code));
      const total=watch?d.watch.length:Math.max(0,...rows.map(r=>r.total));
      const good=rows.filter(x=>x.net!=null).length;
      caption=note("可用 "+good+" / "+(total||"分母未核实")+" · 缺失 "+(total?Math.max(0,total-good):"待核"));
      if(!descending)rows.sort((a,b)=>(a.net??Infinity)-(b.net??Infinity));
    }
    if(k==="M07"&&$("industrySystem").value!=="全部体系") rows=rows.filter(x=>x.system===$("industrySystem").value);
    const show=(offset=0)=>{
      $("moreRows")?.remove();
      const chunk=rows.slice(offset,offset+40);
      if(["M08","M09","M10"].includes(k)){
        $("spItems").insertAdjacentHTML("beforeend",table(chunk,{name:k==="M08"?"证券":"板块",incoming:"流入（元）",outgoing:"流出（元）",net:"净额（元）",delta:"区间变化（元）",at:"资料时刻",source:"来源",audit:"核对"},(f,v,r)=>{
          if(f==="name"&&k==="M08")return stock(r.code,v+" "+r.code);
          if(f==="audit")return sourceBtn(d.rows.indexOf(r))+(k==="M08"?btn("历史",`data-history-code="${esc(r.code)}"`):"");
          if(f==="net")return r.conflict?"同刻冲突":signed(v);
          if(["delta","incoming","outgoing"].includes(f))return v==null?"—":money(v);
        }));
      }else $("spItems").insertAdjacentHTML("beforeend",chunk.map(x=>listing(x,k,d.rows.indexOf(x))).join(""));
      if(rows.length>offset+40){
        $("spItems").insertAdjacentHTML("beforeend",btn("显示更多 · 共 "+rows.length+" 条",'id="moreRows"'));
        $("moreRows").onclick=()=>show(offset+40);
      }
    };
    $("spItems").classList.toggle("pc-indices",k==="M05");
    $("spItems").innerHTML=caption+(!rows.length?note(d.feed?.state==="failed"?"采集失败，当前条件没有可用存档。":d.feed?.state==="empty"?"来源本轮返回零条。":d.online&&!d.feed?.state?"尚未获取资料，请先刷新来源。":d.fields&&!d.online&&!d.feed?.state&&k!=="R03"?"当前没有本地导入记录。":day||filters[k]?"本机记录中没有符合日期或代码的条目。":"尚无相关记录。"):"");
    show();
  }
  window.studioOpen=async (key,before=0)=>{
    if(current&&current!==key){datesByKey[current]=day;day=datesByKey[key]||"";}
    current=key;window.studioSection=key;
    if(byCode(key)&&filters[key]===undefined)filters[key]=validCode(state.currentCode)?state.currentCode:"";
    if($("vtab-capabilities").parentElement.id==="tab-studio"){
      $("vtab-capabilities").hidden=key!=="capabilities";
      host.closest(".sp-stage").hidden=key==="capabilities";
    }
    const id=++revision;
    $("studioResults").hidden=true;
    $("studioSearch").value="";
    host.textContent="读取本机资料…";
    document.querySelectorAll("#studioNav button").forEach(b=>b.classList.toggle("active",b.dataset.studio===key));
    try{
      if(key==="capabilities"){
        $("studioTitle").textContent="数据能力";await loadCapabilitiesMatrix();return;
      }
      const data=await get("studio");
      if(id!==revision)return;
      info=data;
      $("studioTitle").textContent=title[key]||info.topics[key]||"数据与工具";
      let html;
      if(key==="home")html=home();
      else if(key==="market")html=market();
      else if(key==="quick")html=quick();
      else if(key==="limits")html=limits();
      else if(key==="tools")html=tools();
      else if(key==="receipt"){latest=await get("advice/today");html=receipts();}
      else if(key==="report")html=report(await get("studio/report",{day}));
      else if(key==="minutes")html=minutes(await get("studio/tape",{day,code:state.currentCode,period:sessionStorage.spPeriod||"5"}));
      else{
        const d=await get("studio/panel",{topic:key,day,account,before,code:filters[key]||""});
        if(id!==revision)return;
        html=panel(key,d);
      }
      if(id!==revision)return;
      host.innerHTML=html;
      if($("spItems"))drawRows();
      if(key==="limits") bindLimits();
      if(key==="receipt"&&$("receiptForm"))bindReceipts();
    }catch(e){if(id===revision)host.textContent="读取失败 · "+e.message;}
  };
  function bindLimits(){
    const form=$("limitForm");
    form.oninput=()=>$("limitResult").replaceChildren();
    form.onsubmit=async e=>{
      e.preventDefault();
      const limits=Object.fromEntries(Object.keys(info.defaults).map(k=>[k,+$("cap-"+k).value]));
      const data={account,limits,code:$("limitCode").value,price:+$("limitPrice").value,stop:+$("limitStop").value};
      const before=JSON.stringify(data);
      try{
        const r=await post("plans/preview",data);
        if(!form.isConnected)return;
        $("limitResult").innerHTML=heading((options[account])+" · 可容纳 "+r.qty+" 股")+note(r.reason)+
          note("最低含费 "+money(r.minimum)+" · 预计占用 "+money(r.amount)+" · 估算风险 "+money(r.risk))+
          (r.caps?note(Object.entries(r.caps).map(([k,v])=>k+" "+money(v)).join(" / ")):"")+
          note("保存后仅影响本账户后续核验，不更改成交和券商委托。")+btn("确认保存额外上限",'id="confirmLimits"');
        $("confirmLimits").onclick=async()=>{
          if(before!==JSON.stringify({...data,account,limits:Object.fromEntries(Object.keys(limits).map(k=>[k,+$("cap-"+k).value]))}))return;
          await saveLimits(limits);
        };
      }catch(err){showToast(err.message,"error");}
    };
  }
  async function saveLimits(limits){
    try{await post("studio/limits",{account,limits,confirmed:true});showToast("已保存，旧计划需重新核验","ok");window.studioOpen("limits");}
    catch(e){showToast(e.message,"error");}
  }
  function bindReceipts(){
    $("receiptForm").onsubmit=async e=>{
      e.preventDefault();
      const pid=+$("receiptPlan").value, event=$("receiptEvent").value;
      const row=latest.plans.find(x=>x.id===pid)||info.orders.find(x=>x.plan_id===pid);
      try{
        if(event==="fill"&&(!$("receiptTime").value||!$("receiptFee").value))throw new Error("成交时间与实际费用必填");
        await post("receipts/import",{account:"real",confirmed:true,plan_id:pid,code:row.code,side:"BUY",event,
          order_id:$("orderId").value,receipt_id:$("receiptId").value,qty:+$("receiptQty").value,
          price:+$("receiptPrice").value,fee:+$("receiptFee").value,filled_at:$("receiptTime").value.replace("T"," ")});
        showToast("已登记，请核对流水","ok");window.studioOpen("receipt");
      }catch(err){showToast(err.message,"error");}
    };
  }
  function overlay(data){
    const d=document.createElement("dialog");
    d.className="sp-stage sp-popup";
    d.innerHTML=btn("关闭",'autofocus')+data;
    d.querySelector("button").onclick=()=>d.close();
    d.onclose=()=>d.remove();document.body.append(d);d.showModal();
  }
  function open(key){
    const [tab,section]=key.split("/");
    switchTab(tab,section);
  }
  document.addEventListener("click",async e=>{
    const b=e.target.closest("button");
    if(!b)return;
    const k=b.dataset;
    try{
      if(k.before){await window.studioOpen(current,k.before);host.scrollIntoView();return;}
      if(k.studio&&b.closest("#tab-chart")&&byCode(k.studio)){
        filters[k.studio]=validCode(state.currentCode)?state.currentCode:"";
        datesByKey[k.studio]="";
      }
      if(k.studio){switchTab("studio",k.studio);return;}
      if(k.open){if(k.recapDay)state.recapTarget=k.recapDay;open(k.open);return;}
      if(k.preview){
        b.closest("dialog")?.close();
        const codes=Array.from((b.closest("#spItems,#dayBrief")||host).querySelectorAll("[data-preview]"),x=>x.dataset.preview);
        window.openMarketStock(k.preview,codes,b.closest("#spItems")?day:"");return;
      }
      if(k.quick){
        const prefix=b.closest("#rtab-quick")?"inline-":"";
        const r=await post("studio/quick",{key:k.quick,value:+$(prefix+"q-"+k.quick).value});
        const target=$(prefix+"qr-"+k.quick);
        if(target)target.innerHTML=note((r.day||"尚未采集")+" · 命中 "+r.rows.filter(x=>x.ok).length+" / "+r.rows.length)+
          r.rows.map(x=>row(x.name,esc((x.metric??"—")+" · "+x.reason)+stock(x.code))).join("");
      }
      if(k.ref){
        const d=await get("advice/today",{id:k.ref});
        overlay(heading("历史建议 · "+d.run.at)+note(d.run.summary)+d.run.rows.map(opportunity).join("")+(d.run.removed||[]).map(r=>note(r.code+" "+r.name+" · "+r.reason)).join(""));
      }
      if(k.intent){
        const r=info.orders.find(x=>x.order_id===k.intent);
        $("receiptForm").reset();$("receiptPlan").value=r.plan_id;$("orderId").value=r.order_id;$("receiptEvent").value="fill";$("receiptId").focus();
      }
      if(k.historyCode){state.currentCode=k.historyCode;datesByKey.minutes=day;switchTab("studio","minutes");}
      if(k.sourceRow){
        const x=panelData.rows[+k.sourceRow];
        const d=await get("studio/revisions",{topic:current,day,subject:x.subject});
        overlay(raw(d.rows));
      }
      if(k.indexPick){
        const picks=new Set(JSON.parse(localStorage.spIndices||'["sh000001","sz399001"]'));
        if(picks.has(k.indexPick))picks.delete(k.indexPick);else picks.add(k.indexPick);
        localStorage.spIndices=JSON.stringify([...picks]);$("indexLines").innerHTML=indices();b.textContent=picks.has(k.indexPick)?"移出对比":"加入对比";
      }
      if(k.cite){
        await post("studio/cite",{account,code:$("citeCode").value.trim(),document:+k.cite,paragraph:+k.paragraph,confirmed:true});
        window.studioOpen("R16");
      }
      if(k.mute){await post("studio/mute",{code:k.mute,confirmed:true});window.studioOpen(current);}
      if(k.template||k.revert){
        const old=k.revert?panelData.history[+k.revert]:null;
        const x=old?panelData.rows.find(r=>r.name===old.ref):panelData.rows[+k.template];
        const text=old?old.payload.before:current==="R07"?x.text:prompt("编辑本地模板",x.active);
        if(text&&confirm("替换当前模板？不会调用模型。\n原文："+x.active+"\n新文本："+text)){
          await post("studio/prompt",{key:x.name,expected:x.active,text,confirmed:true});window.studioOpen(current);
        }
      }
      if(b.id==="histGo"){
        if(!/^\d{6}$/.test($("histCode").value))throw new Error("请输入六位代码");
        state.currentCode=$("histCode").value;sessionStorage.spPeriod=$("histPeriod").value;window.studioOpen(current);
      }
      if(b.id==="resetLimits"&&confirm("恢复当前账户原风控？"))await saveLimits(null);
      if(b.id==="flowSort"){descending=!descending;drawRows();}
      if(b.id==="spClear"){day="";window.studioOpen(current);return;}
      if(b.id==="spApply"){filters[current]=readCode();window.studioOpen(current);return;}
      if(b.id==="spFetch"||b.id==="spImport"){
        if(byCode(current)){
          filters[current]=readCode();
          if(!filters[current]&&b.id==="spFetch")throw new Error("先填写沪深股票六位代码，再刷新来源");
        }
        const topic=current;
        b.disabled=true;
        try{
          if(b.id==="spFetch")await post("studio/refresh",{topic,code:filters[topic]||""});
          else{
            const file=$("sourceFile").files[0];
            if(!file||file.size>8000000)throw new Error("请选择不超过 8 MB 的 JSON");
            const r=await post("studio/import",{topic,confirmed:true,rows:JSON.parse(await file.text())});
            showToast("已接收 "+r.count+" 条，未来记录 "+r.future+" 条暂不可见","ok");
          }
        }finally{b.disabled=false;if(current===topic)window.studioOpen(topic);}
      }
    }catch(err){showToast(err.message,"error");}
  });
  host.addEventListener("change",e=>{
    const t=e.target;
    if(t.id==="spDate"){if(byCode(current)&&validCode($("spStock").value.trim()))filters[current]=readCode();day=t.value;window.studioOpen(current);}
    if(t.id==="spAccount"){account=t.value;window.studioOpen(current);}
    if(["spScope","industrySystem"].includes(t.id))drawRows();
  });
  host.addEventListener("submit",async e=>{
    if(e.target.id!=="knowledgeForm")return;
    e.preventDefault();
    try{
      await post("studio/note",{topic:current,account,confirmed:true,day:$("noteDate").value,text:$("noteText").value,source:$("noteSource").value});
      window.studioOpen(current);
    }catch(err){showToast(err.message,"error");}
  });
  $("studioSearch").oninput=e=>{
    const q=e.target.value.trim();
    $("studioResults").hidden=!q;
    $("studioResults").innerHTML=directory("",q);
    if(!$("studioResults").textContent)$("studioResults").textContent="未找到，请尝试栏目名称";
  };
  $("spReturn").onclick=()=>{
    if(window.pcBack)return window.pcBack();
    const prev=state.returnTo;
    if(!prev)return switchTab("desk");
    window.dispatchEvent(new CustomEvent("pilot-nav",{detail:{tab:prev.tab,subtab:prev.subtab}}));
    state.activeTab=prev.tab;
    document.querySelectorAll(".tab-panel").forEach(x=>x.classList.toggle("active",x.id==="tab-"+prev.tab));
    document.querySelectorAll(".tab-btn").forEach(x=>x.classList.toggle("active",x.dataset.tab===prev.tab));
    window.dispatchEvent(new Event("resize"));window.scrollTo({top:prev.scroll,behavior:"instant"});
  };
  $("watchScope").onchange=$("watchKeyword").oninput=drawWatch;
  $("groupWatch").onclick=()=>{
    const w=desk.watch.find(x=>x.code===state.currentCode);
    if(!w)return showToast("请先点选一只自选股");
    const text=prompt("为 "+w.name+" 设置本机分组，输入组名可筛选",localStorage.getItem("group-"+w.code)||"");
    if(text!==null){localStorage.setItem("group-"+w.code,text.slice(0,18));drawWatch();}
  };
  window.studioTechnical=data=>{
    const d=data.technical,el=$("techFacts");
    if(!d){el.textContent="暂无指标";return;}
    const i=Number(localStorage.spIndicator)||0;
    el.innerHTML=select("spIndicator",d.labels,i)+note(d.state+" · 最少 "+d.minimum+" 根 · 窗口 "+d.period+" · "+d.version)+
      (d.items.length?heading(d.labels[i]+"　"+d.items.at(-1).values[i])+spark(d.items.map(x=>x.values[i])):"")+
      more("公式与输入",note("趋势 = 收盘 / 均价 − 1，波动 = 标准差 / 均价，反转 = 价差 / 标准差，动量 = 区间收益，量价 = 成交量 / 前期均量，强度 = 涨额 / 涨跌绝对额。未收线只预警。")+raw(d.items.slice(-5)));
    $("spIndicator").onchange=e=>{localStorage.spIndicator=e.target.value;window.studioTechnical(data);};
  };
  document.addEventListener("pilot-ready",()=>{
    brief();
    document.querySelector('[data-mtab="overview"]').addEventListener("click",()=>brief());
    setInterval(()=>{if(state.activeTab==="desk"&&!document.hidden&&$("mtab-overview").classList.contains("active"))brief();},30000);
    const params=new URLSearchParams(location.search);
    if(/^\d{6}$/.test(params.get("code")||""))state.currentCode=params.get("code");
    if(/^\d{4}-\d{2}-\d{2}$/.test(params.get("day")||""))day=params.get("day");
    if(params.get("advice"))brief(params.get("advice"));
    if(params.get("studio"))switchTab("studio",params.get("studio"));
  });
})();
