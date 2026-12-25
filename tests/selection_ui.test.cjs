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
  const $=id=>elements[id]??=( {
    innerHTML:"",classList:{contains:()=>true},addEventListener(){},
    replaceChildren(){this.innerHTML=""},querySelector(){return null},
    insertAdjacentHTML(_,html){this.innerHTML=html+this.innerHTML}
  });
  const context={window:{},$,state:{activeTab:"recommend"},AbortController,clearTimeout,
    setTimeout(fn,t){if(t<1000)fn()},escapeHtml:String,
    fetch:async()=>({ok:true,json:async()=>data})};
  vm.runInNewContext(src,context);
  return {context,$,load:()=>context.window.selectionOpen("pool"),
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

// Exercise the real click handler without contacting a provider.
async function promptPage(changes={}){
  const d=fixture();
  Object.assign(d,{prompt_jobs:[],prompt_running:false});
  const a=app(d),el=a.$("rtab-library"),parts={};
  const node=sel=>parts[sel]??={innerHTML:"",scrollTop:0,isConnected:true,querySelector:node};
  el.querySelector=node;
  const p={key:"text_1",kind:"pick",group:"trend",guide:"完整提示词\n保留最后一句",style:"mid",label:"样本选股"};
  a.context.apiGet=async url=>url.endsWith("prompt-texts")?{original_prompts:[p]}:
    {preview:{...p,at:d.run.at,token:"sample",total:1,batches:1,ready:true,inputs:[{}],...changes}};
  const sent=[];
  a.context.apiPost=async(url,payload)=>{
    sent.push([url,payload]);
    return {ok:true,job:{...p,status:"ok",result:{source:"model",conclusion:"样本结论",
      codes:["000001"],evidence:[{code:"000001",basis:"样本理由"}]}}};
  };
  await a.context.window.selectionOpen("library");
  return {node,sent};
}
test("原文可见，单击只执行所选提示词，连击不会重复请求",async()=>{
  const {node,sent}=await promptPage();
  assert.match(node(".pk-editor").innerHTML,/完整提示词\n保留最后一句/);
  assert.equal(sent.length,0);
  const button=node("[data-run-single]");
  assert.equal(button.disabled,false);
  await Promise.all([button.onclick(),button.onclick()]);
  assert.deepEqual(JSON.parse(JSON.stringify(sent)),[["/api/selection/prompt-run",{key:"text_1",at:"2026-12-25 10:45:00",token:"sample"}]]);
  assert.match(node(".pk-run-result").innerHTML,/样本结论.*模型推荐/s);
  assert.match(node(".pk-run-result").innerHTML,/样本理由/);
});
test("预览变化、跨日、缺少凭证均不执行",async()=>{
  for(const change of [{ready:false,reason:"快照已跨日"},{guide:"内容已变"},{token:""}]){
    const {node,sent}=await promptPage(change);
    const button=node("[data-run-single]");
    assert.equal(button.disabled,true);await button.onclick();assert.equal(sent.length,0);
  }
});
