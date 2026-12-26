// node --test tests/selection_ui.test.cjs
const {test}=require("node:test");
const assert=require("node:assert/strict");
const vm=require("node:vm");
const src=require("node:fs").readFileSync(require("node:path").join(__dirname,"../web/selection.js"),"utf8");
function fixture(){
  const rows=["000001","000002","000003"].map((code,i)=>({
    code,name:"样本"+i,etf:i===2,score:90-i,action:"WAIT",price:8,state:"live",hits:{trend:"均线走强"}
  }));
  return {ok:true,config:{groups:["trend"],times:["10:40"],ai:true,synthesis_enabled:true},
    groups:[["trend","中线趋势",[],"复核量能"]],past:[],next:"13:20",day:"2026-12-25",
    run:{rows,at:"2026-12-25 10:45:00",prompts:[{key:"trend",style:"mid",kind:"pick",eligible_codes:rows.map(x=>x.code)}],
      synthesis:{total:3,status:"partial",reason:"部分返回",results:[
        {code:"000001",score:43,verdict:"watch",reason:"等待"},
        {code:"000002",score:88,verdict:"buy",reason:"已确认"}
      ],missing:[{code:"000003",reason:"模型漏答该代码"}]}}};
}
function app(data){
  const elements={};
  const listeners={};
  const $=id=>elements[id]??=( {
    id,innerHTML:"",classList:{contains:()=>true},
    addEventListener(ev,fn){listeners[id+":"+ev]=fn},
    replaceChildren(){this.innerHTML=""},querySelector(){return null},
    insertAdjacentHTML(_,html){this.innerHTML=html+this.innerHTML}
  });
  const context={window:{},$,state:{activeTab:"recommend"},AbortController,URLSearchParams,clearTimeout,
    setTimeout(fn,t){if(t<1000)fn()},escapeHtml:String,
    fetch:async()=>({ok:true,json:async()=>data})};
  vm.runInNewContext(src,context);
  return {context,$,listeners,load:()=>context.window.selectionOpen("pool"),
    click:dataset=>$("pickBoard").onclick({target:{closest:()=>({dataset,hasAttribute:k=>k==="data-buy-only"&&dataset.only})}}),
    html:()=>$("pickResult").innerHTML};
}
test("综合按模型分排序，规则与模型判断独立，漏答不会补分",async()=>{
  const a=app(fixture());await a.load();
  assert.ok(a.html().indexOf("样本0")<a.html().indexOf("样本1"));
  a.click({style:"ai"});
  assert.match(a.html(),/买点最高分/);
  assert.match(a.html(),/模型漏答该代码/);
  const codes=()=>[...a.html().matchAll(/data-pcode="(\d+)"/g)].map(m=>m[1]);
  assert.deepEqual(codes(),["000002","000001","000003"]);
  a.click({sort:"ai"});
  assert.deepEqual(codes(),["000001","000002","000003"]);
  a.click({only:true});
  assert.deepEqual(codes(),["000002"]);
  assert.match(a.html(),/观察/);
});
test("旧记录不冒充模型结论，支持分类和代码交叉筛选",async()=>{
  const d=fixture();delete d.run.synthesis;
  const a=app(d);await a.load();a.click({style:"mid"});
  a.$("pickQuery").oninput({target:{value:"000003"}});
  assert.match(a.html(),/样本2/);assert.doesNotMatch(a.html(),/样本1|AI 评分/);
  a.click({style:"ai"});assert.match(a.html(),/未评分/);assert.doesNotMatch(a.html(),/买点最高分/);
});
test("断开后重试一次，只读展示上次记录，首次失败可重试",async()=>{
  for(const warm of [false,true]){
    const a=app(fixture());if(warm)await a.load();
    let n=0;a.context.fetch=async()=>{n++;throw Error("Failed to fetch")};
    await a.load();
    const el=a.$("rtab-pool");assert.equal(n,2);
    assert.match(el.innerHTML,/重新读取/);assert.doesNotMatch(el.innerHTML,/Failed to fetch/);
    if(warm){assert.match(el.innerHTML,/保留上次读取结果/);assert.doesNotMatch(el.innerHTML,/data-prun/)}
  }
});
test("点击买点过滤后可以独立核对模型证据，与模拟及实盘无关",async()=>{
  const d=fixture();
  const x=d.run.rows[1];x.components={};x.risk=[];x.gaps={};
  Object.assign(d.run.synthesis.results[1],{trigger:"站稳均线",risk:"缩量回落"});
  const a=app(d);await a.load();a.click({style:"ai"});a.click({only:true});
  let details="";
  const tr={insertAdjacentHTML(_,html){details=html}};
  const button={dataset:{inspect:x.code},hasAttribute:()=>false,closest:()=>tr,getAttribute:()=>"false",setAttribute(){}};
  a.$("pickBoard").onclick({target:{closest:()=>button}});
  for(const t of ["站稳均线","缩量回落","已确认","未满足买入条件"])assert.ok(details.includes(t));
  assert.doesNotMatch(details,/data-prun|data-psave/);
});
test("提示词展示对应的模型结论，区分推荐和规则样本",async()=>{
  const d=fixture();d.run.counts={trend:3};
  Object.assign(d.run.prompts[0],{source:"model",codes:["000002"],model_inputs:["000001","000002"],
    status:"model",conclusion:"量能仍须确认",candidates:d.run.rows,hit_count:3,eligible_count:3,blocked_count:0,gap_count:0,scope_count:0,stale_count:0});
  const a=app(d);await a.context.window.selectionOpen("library");
  const html=a.$("rtab-library").innerHTML;
  assert.match(html,/量能仍须确认/);assert.doesNotMatch(html,/原表第/);
  const part=html.split("模型推荐</b>")[1].split("送审代码")[0];
  assert.match(part,/000002/);assert.doesNotMatch(part,/000001|000003/);
});

// Exercise the real card grid + smart studio runner modal without contacting a provider.
async function promptPage(extraPrompts=[]){
  const d=fixture();
  Object.assign(d,{prompt_jobs:[],prompt_running:false});
  const a=app(d),el=a.$("rtab-library"),parts={};
  const modal={id:"pkPromptModal",hidden:true,isConnected:true,innerHTML:"",
    addEventListener(ev,fn){this["on_"+ev]=fn},querySelector(){return null},querySelectorAll(){return []}};
  a.context.showToast=()=>{};
  a.context.document={createElement:()=>modal,body:{appendChild(){}}};
  a.context.clearInterval=()=>{};
  a.context.setInterval=()=>1;
  const node=sel=>parts[sel]??={innerHTML:"",scrollTop:0,isConnected:true,querySelector:node};
  el.querySelector=node;
  const clickHandler=a.listeners["tab-recommend:click"];
  const p={key:"text_1",kind:"pick",group:"value",category:"价值与财务",category_order:1,
    type_label:"选股 · 长线",scope:"market_pick",scope_label:"全市场选股",requires_symbol:false,
    purpose:"样本作用说明",guide:"完整提示词 保留最后一句",style:"long",label:"样本选股"};
  const pSingle={key:"text_16",kind:"analysis",group:"value",category:"价值与财务",category_order:1,
    type_label:"分析",scope:"single_stock",scope_label:"需指定个股",requires_symbol:true,
    purpose:"机构个股深度分析",guide:"请分析【股票代码/名称】",style:"",label:"机构分析"};
  a.context.apiGet=async url=>{
    if(url.endsWith("prompt-texts"))return {original_prompts:[p,pSingle,...extraPrompts],custom_prompts:[],dedup_summary:{raw_total:53,exact_duplicates_removed:8,unique_total:45,pick_count:28,analysis_count:17,categories:[{key:"value"}]}};
    if(url.endsWith("studio-jobs"))return {running:false,jobs:[]};
    if(url.includes("prompt-picks"))return {items:[],summary:{total_picks:0,unique_stocks:0,unique_prompts:0,latest_at:""},prompt_options:[],category_options:[]};
    return {};
  };
  const sent=[];
  a.context.apiPost=async(url,payload)=>{
    sent.push([url,payload]);
    return {ok:true,job:{key:payload.key,label:"样本选股",kind:"pick",scope:"market_pick",status:"ok",saved_picks_count:1,
      data_summary:"全市场 30 只活跃标的",report_markdown:"## 结论\n\n**样本结论**",picks:[{code:"000001",name:"平安银行"}],
      steps:[{id:"validate",title:"校验",status:"done",detail:""},{id:"collect",title:"采集",status:"done",detail:""},{id:"llm",title:"推理",status:"done",detail:""},{id:"archive",title:"归档",status:"done",detail:"已写入"}]}};
  };
  await a.context.window.selectionOpen("library");
  const trigger=dataset=>clickHandler({target:{closest:sel=>sel===".picks button"?{dataset,closest:()=>el,disabled:false}:null}});
  return {el,node,sent,modal,trigger};
}
test("AI 选股页精简移除 5 个旧内嵌页签、定时摘要条和冗余说明框",async()=>{
  const {el}=await promptPage();
  const topHtml=el.innerHTML;
  assert.match(topHtml,/AI 选股/);
  assert.match(topHtml,/data-new-prompt/);
  for(const gone of ["选股规则","分析规则","综合研判","定时设置","执行记录","逐项复核","pk-studio-top","原表 53 去重","「类别」指投资主题方向"]){
    assert.ok(!topHtml.includes(gone),`should not render ${gone}`);
  }
});
test("多模型交叉验证弹窗展示汇总卡并支持切换各模型报告页签",async()=>{
  const d=fixture();
  Object.assign(d,{prompt_jobs:[],prompt_running:false});
  const a=app(d),el=a.$("rtab-library"),parts={};
  const modal={id:"pkPromptModal",hidden:true,isConnected:true,innerHTML:"",
    addEventListener(ev,fn){this["on_"+ev]=fn},querySelector(){return null},querySelectorAll(){return []}};
  a.context.showToast=()=>{};
  a.context.document={createElement:()=>modal,body:{appendChild(){}}};
  a.context.clearInterval=()=>{};a.context.setInterval=()=>1;
  const node=sel=>parts[sel]??={innerHTML:"",scrollTop:0,isConnected:true,querySelector:node};
  el.querySelector=node;
  const p={key:"text_4",kind:"pick",group:"policy",category:"政策与事件",category_order:8,
    type_label:"选股 · 短线",scope:"market_pick",scope_label:"全市场选股",requires_symbol:false,
    purpose:"政策驱动",guide:"正文",style:"short",label:"政策短线"};
  a.context.apiGet=async url=>url.endsWith("prompt-texts")?{original_prompts:[p],custom_prompts:[],dedup_summary:{unique_total:1,raw_total:1,exact_duplicates_removed:0}}:{running:false,jobs:[]};
  a.context.apiPost=async()=>({ok:true,job:{key:"text_4",label:"政策短线",kind:"pick",scope:"market_pick",status:"ok",saved_picks_count:1,
    model_results:[
      {model_id:"m1",model_alias:"DeepSeek",status:"ok",char_count:100,elapsed_sec:8.2,report_markdown:"## 模型一报告",picks:[{code:"600519",name:"贵州茅台"}]},
      {model_id:"m2",model_alias:"Qwen72B",status:"ok",char_count:120,elapsed_sec:11.4,report_markdown:"## 模型二独立报告",picks:[{code:"600519",name:"贵州茅台"}]},
    ],
    cross_validation:{scope:"market_pick",total_models:2,ok_models:2,failed_models:0,consensus_label:"全票共识",summary:"2 个模型均看好贵州茅台",consensus_picks:[{code:"600519",name:"贵州茅台",vote_count:2,total_ok_models:2,supporters:["DeepSeek","Qwen72B"],reason:"一致看好"}]},
    steps:[]}});
  await a.context.window.selectionOpen("library");
  await a.listeners["tab-recommend:click"]({target:{closest:sel=>sel===".picks button"?{dataset:{execPrompt:"text_4"},closest:()=>el,disabled:false}:null}});
  assert.match(modal.innerHTML,/pk-xv-card/);
  assert.match(modal.innerHTML,/全票共识/);
  assert.match(modal.innerHTML,/pk-model-tabs/);
  assert.match(modal.innerHTML,/模型一报告/);
  // Click second model tab
  modal.on_click({target:{closest:()=>({dataset:{modelTab:"1"}})}});
  assert.match(modal.innerHTML,/模型二独立报告/);
});
test("卡片网格清晰分离类别与类型，全市场选股点击即跑并展示 Markdown 与推荐股票",async()=>{
  const {node,sent,modal,trigger}=await promptPage();
  const gridHtml=node(".pk-cat-list").innerHTML;
  assert.match(gridHtml,/pk-card-grid/);
  assert.match(gridHtml,/pk-type-badge is-pick/);
  assert.match(gridHtml,/pk-cat-chip">价值与财务/);
  assert.match(gridHtml,/全市场选股/);
  assert.match(gridHtml,/需指定个股/);
  assert.match(gridHtml,/data-exec-prompt="text_1"/);
  assert.equal(sent.length,0);
  await Promise.all([trigger({execPrompt:"text_1"}),trigger({execPrompt:"text_1"})]);
  assert.deepEqual(JSON.parse(JSON.stringify(sent)),[["/api/selection/studio-run",{key:"text_1"}]]);
  assert.equal(modal.hidden,false);
  assert.match(modal.innerHTML,/pk-stepper/);
  assert.match(modal.innerHTML,/<strong>样本结论<\/strong>/);
  assert.match(modal.innerHTML,/已自动写入「股票推荐记录」/);
});
test("个股分析类提示词先弹出标的输入框，未选定前不会误调模型",async()=>{
  const {sent,modal,trigger}=await promptPage();
  await trigger({execPrompt:"text_16"});
  assert.equal(sent.length,0);
  assert.equal(modal.hidden,false);
  assert.match(modal.innerHTML,/请输入要分析的股票标的/);
  assert.match(modal.innerHTML,/pkSymInput/);
});
test("AI 选股页支持一键AI选股，分析记录页正常渲染",async()=>{
  const {el}=await promptPage();
  assert.match(el.innerHTML,/data-batch-pick/);
  assert.match(el.innerHTML,/分析记录/);
  const d=fixture();
  const a=app(d);
  a.context.apiGet=async()=>({ok:true,items:[{id:1,prompt_key:"text_16",prompt_label:"机构分析",prompt_category:"价值与财务",scope:"single_stock",target_code:"000831",target_name:"中国稀土",analyzed_at:"2026-12-26 15:00:00",model_summary:"2 模型交叉验证",consensus_label:"高度一致",consensus_summary:"2 个模型立场一致：偏空/回避",stance:"偏空/回避",report_markdown:"## 报告",model_results:[],cross_validation:{}}],summary:{total:1,unique_prompts:1,single_stock_count:1,market_count:0,latest_at:"2026-12-26 15:00:00"},prompt_options:[],category_options:[]});
  await a.context.window.selectionOpen("analyses");
  const html=a.$("rtab-analyses").innerHTML;
  assert.match(html,/分析记录/);
  assert.match(html,/中国稀土/);
  assert.match(html,/高度一致/);
  assert.match(html,/查看报告/);
});
test("统一选股池展示 AI 推荐汇聚标签与派发按钮",async()=>{
  const d=fixture();
  d.run.rows[0].ai_picks=[{prompt_label:"价值粗选"}];
  const a=app(d);await a.load();
  assert.match(a.$("rtab-pool").innerHTML,/data-pool-dispatch/);
  assert.match(a.html(),/AI推荐×1/);
});
test("统一选股池支持「只看买得起」预算过滤",async()=>{
  const d=fixture();
  d.cash=1000;
  d.run.rows[0].lot=1500;
  d.run.rows[1].lot=800;
  d.run.rows[2].lot=300;
  const a=app(d);await a.load();
  assert.match(a.html(),/样本0/);
  a.$("pickAffordable").onchange({target:{checked:true}});
  assert.doesNotMatch(a.html(),/样本0/);
  assert.match(a.html(),/样本1/);
  assert.match(a.html(),/样本2/);
});
test("Markdown 报告正确渲染表格与引用块",async()=>{
  const {modal,trigger}=await promptPage();
  const d=fixture();
  Object.assign(d,{prompt_jobs:[],prompt_running:false});
  const a=app(d),el=a.$("rtab-library"),parts={};
  const m={id:"pkPromptModal",hidden:true,isConnected:true,innerHTML:"",addEventListener(){},querySelector(){return null}};
  a.context.document={createElement:()=>m,body:{appendChild(){}}};
  a.context.clearInterval=()=>{};a.context.setInterval=()=>1;
  const node=sel=>parts[sel]??={innerHTML:"",scrollTop:0,isConnected:true,querySelector:node};
  el.querySelector=node;
  const p={key:"text_1",kind:"pick",group:"value",category:"价值与财务",category_order:1,type_label:"选股 · 长线",scope:"market_pick",scope_label:"全市场选股",requires_symbol:false,purpose:"x",guide:"y",style:"long",label:"价值粗选"};
  a.context.apiGet=async url=>url.endsWith("prompt-texts")?{original_prompts:[p],custom_prompts:[],dedup_summary:{unique_total:1,raw_total:1,exact_duplicates_removed:0}}:{running:false,jobs:[]};
  a.context.apiPost=async()=>({ok:true,job:{key:"text_1",label:"价值粗选",kind:"pick",scope:"market_pick",status:"ok",saved_picks_count:0,report_markdown:"> 提示说明\n\n| 项目 | 结论 |\n|---|---|\n| 趋势 | **偏多** |\n",picks:[],steps:[]}});
  await a.context.window.selectionOpen("library");
  await a.listeners["tab-recommend:click"]({target:{closest:sel=>sel===".picks button"?{dataset:{execPrompt:"text_1"},closest:()=>el,disabled:false}:null}});
  assert.match(m.innerHTML,/<blockquote>提示说明<\/blockquote>/);
  assert.match(m.innerHTML,/<table class="pk-md-table">/);
  assert.match(m.innerHTML,/<th>项目<\/th><th>结论<\/th>/);
  assert.match(m.innerHTML,/<td><strong>偏多<\/strong><\/td>/);
});
test("统一选股池展示已丢弃标的计数与恢复按钮",async()=>{
  const d=fixture();
  d.pruned_count=3;
  d.pruned_items=[{code:"600519",name:"贵州茅台",reason:"风控拦截"}];
  const a=app(d);await a.load();
  assert.match(a.$("pickBoard").innerHTML,/已丢弃 3 只/);
  assert.match(a.$("pickBoard").innerHTML,/data-restore-pruned/);
});
test("一键 AI 选股弹窗支持按时段智能选、全选全部与时段标签且无 6 条上限",async()=>{
  const extras=Array.from({length:8},(_,i)=>({
    key:`custom_p${i}`,kind:"pick",group:"value",category:"价值与财务",category_order:1,
    type_label:"选股 · 长线",scope:"market_pick",scope_label:"全市场选股",requires_symbol:false,
    time_slot:i===0?"morning":"anytime",time_slot_label:i===0?"早盘":"全时段",
    purpose:"test",guide:"正文",style:"long",label:`扩展策略${i}`,
  }));
  const {el,modal,trigger}=await promptPage(extras);
  await trigger({batchPick:""});
  assert.equal(modal.hidden,false);
  assert.match(modal.innerHTML,/data-batch-smart/);
  assert.match(modal.innerHTML,/data-batch-all/);
  assert.match(modal.innerHTML,/全选全部 \(9\)/);
  assert.match(modal.innerHTML,/pk-slot-tag/);
  assert.match(modal.innerHTML,/扩展策略7/);
  assert.doesNotMatch(modal.innerHTML,/最多 6 条/);
  // 模拟点击全选全部 -> 开始按钮应显示 9 条
  modal.on_click({target:{closest:()=>({dataset:{batchAll:""}})}});
  assert.match(modal.innerHTML,/开始一键执行 \(9\)/);
});
