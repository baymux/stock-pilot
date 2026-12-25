/* 仅展示筛选快照。模型观点、规则候选和交易信号分别显示。 */
(() => {
  const esc=v=>escapeHtml(String(v??"—"));
  const yen=v=>v==null?"—":"¥"+Number(v).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:3});
  const pct=v=>v==null?"—":(v>0?"+":"")+Number(v).toFixed(2)+"%";
  const btn=(text,attrs,main=false)=>`<button type="button" class="pk-btn ${main?"pk-primary":""}" ${attrs}>${esc(text)}</button>`;
  const go=(txt,k)=>btn(txt,`data-pnav="${k}"`);
  const badge=(text,tone="")=>`<span class="pk-tag ${tone}">${esc(text)}</span>`;
  const empty=(text,extra="")=>`<div class="pk-empty">${esc(text)}${extra}</div>`;
  const help=(title,body,open=false)=>`<details ${open?"open":""}><summary>${esc(title)}</summary>${body}</details>`;
  const stock=x=>btn(x.name+" · "+x.code,`data-pcode="${esc(x.code)}"`);
  const header=(name,desc,actions)=>`<header class="pk-heading"><div><h2>${esc(name)}</h2><small>${esc(desc)}</small></div><div class="pk-flex">${actions}</div></header>`;
  const bar=(v,label)=>`<span class="pk-meter" role="img" aria-label="${esc(label)} ${esc(v)} 分"><i style="width:${Math.min(100,Math.max(0,Number(v)||0))}%"></i></span>`;
  const metric=(key,val)=>`<div><small>${esc(key)}</small><b>${esc(val)}</b></div>`;
  const choice=(k,v,label,active)=>`<button type="button" data-${k}="${esc(v)}" aria-pressed="${active}">${label}</button>`;
  const options=(map,key)=>Object.entries(map).map(([k,v])=>`<option value="${esc(k)}" ${key===k?"selected":""}>${esc(v)}</option>`).join("");
  const defaults={pullback:"低吸",short:"短线",mid:"中线",long:"长线",etf:"ETF 轮动",balanced:"多策略"};
  const legacyStyles={value:"long",trend:"mid",pullback:"pullback",speed:"short",open:"short",etf:"etf",multi:"balanced"};
  const promptList=d=>d.prompts||d.groups.map(([key,label,,guide])=>({key,label,guide,style:legacyStyles[key],kind:legacyStyles[key]?"pick":"analysis",enabled:d.config.groups.includes(key)}));
  const labels=d=>Object.fromEntries(d.groups.map(([key,label])=>[key,label]));
  const list=xs=>`<ul>${xs.map(x=>`<li>${esc(x)}</li>`).join("")}</ul>`;
  const mode={defense:"防守",normal:"趋势向上",caution:"震荡"};
  const filter={style:"all",asset:"all",signal:"all",source:"",query:"",sort:"",asc:false};
  let latest,revision=0,timer,draft=null,printer="original",selectedPrompt="",historyAt="",book="",offline=false;
  const isBuy=x=>!x.blocked&&x.action==="BUY"&&x.state==="live";
  function signal(x){
    if(x.action==="SELL")return badge("卖出提示","warn");
    if(x.action==="FORBID"||x.blocked)return badge("暂不买入","warn");
    if(isBuy(x))return badge("买点待核","good");
    return badge("观察");
  }
  const verdicts={buy:"有买点",watch:"等待确认",avoid:"回避"};
  const decision=v=>v?badge(verdicts[v.verdict],{buy:"good",watch:"",avoid:"warn"}[v.verdict]):badge("未评分","muted");
  function assignments(run,x){
    return [...new Set(Object.keys(x.hits).flatMap(key=>{
      const p=run.prompts?.find(p=>p.key===key);
      const style=p?.style||legacyStyles[key];
      if(!style||p?.kind==="analysis"||p?.status==="disabled")return [];
      if(p?.eligible_codes)return p.eligible_codes.includes(x.code)?[style]:[];
      if(x.blocked||["SELL","FORBID"].includes(x.action)||!["closed","live"].includes(x.state)
        ||x.date!==run.at.slice(0,10)||(!x.etf&&(style==="etf"||key==="etf")))return [];
      return [style];
    }))];
  }
  function modelDetail(v){
    return v?`<div class="pk-box"><div class="pk-between"><b>AI 综合评分　${esc(v.score)} / 100</b>${decision(v)}</div>
      <p>${esc(v.reason)}</p><p><b>确认条件　</b>${esc(v.trigger)}</p><p class="pk-risk"><b>主要风险　</b>${esc(v.risk)}</p></div>`:"";
  }
  function scoringGuide(prompt,used){
    if(!prompt)return "";
    return help(used?"本轮评分标准与提示词":"查看综合评分标准与提示词",`
      <div class="pk-criteria">${["趋势与价格结构","成交量与资金","基本面与板块事件","风险可控性"].map(t=>metric(t,"25 分")).join("")}</div>
      <p>模型给出 75 分及以上才可能标记买点。还需核对价格结构、成交量或资金确认，以及触发条件和风险冲突。</p>
      ${help(used?"本轮实际提示词":"当前提示词预览",`<p class="pk-guide">${esc(prompt)}</p>`)}`);
  }
  function pool(el,d){
    const r=d.run,rows=r.rows||[],names=labels(d),last=d.past[0],s=r.synthesis;
    const stale=!!r.at&&r.at.slice(0,10)!==d.day;
    const info=r.at?`${r.at} 快照　·　${mode[r.mode]||"环境待核"}　·　下次 ${d.next}`:"下次筛选 "+d.next;
    const message=[d.stopped?"急停已开启，筛选已暂停。":"",last&&last.status!=="已完成"?`最近一轮 ${last.at}　${last.status}　${last.failed?.join("、")||""}`:"",stale?"历史快照，仅用于复盘。":""].filter(Boolean).join("　");
    const toolbar=btn("刷新列表","data-reload")+go("提示词与定时","library")+go("信号与复盘","trace")+btn(d.running?"正在筛选…":"立即筛选",d.running||d.stopped||offline?"disabled":"data-prun",true);
    el.innerHTML=header("统一选股池",info,toolbar)+(message?`<div class="pk-notice">${esc(message)}</div>`:"")+'<div id="pickBoard"></div>';
    const board=$("pickBoard");
    if(!rows.length){board.innerHTML=empty(d.running?"正在采集行情，完成后会自动显示":"还没有选股结果。可立即筛选或等待下次定时任务。");return}
    const opinions=new Map((s?.results||[]).map(v=>[v.code,v]));
    const styles=new Map(rows.map(x=>[x.code,assignments(r,x)]));
    const missing=new Map((s?.missing||[]).map(m=>[m.code,m.reason]));
    const candidates=rows.filter(x=>styles.get(x.code).length||opinions.has(x.code)||missing.has(x.code));
    const ai=filter.style==="ai";
    const withAI=ai||opinions.size>0;
    const modelOrder=ai&&opinions.size>0;
    const scope=k=>k==="all"?rows:k==="ai"?candidates:rows.filter(x=>styles.get(x.code).includes(k));
    const countBuy=candidates.filter(x=>opinions.get(x.code)?.verdict==="buy").length;
    const reason=(s?.status==="disabled"&&d.config.synthesis_enabled&&d.config.ai?"该批次未启用，等待新一轮筛选。":s?.reason)||(d.config.synthesis_enabled&&d.config.ai?"该批次尚无逐只评分，等待下一轮筛选。":"开启 AI 综合研判后，模型会对各类有效候选逐只评分。");
    const summary=`<div class="pk-notice pk-between"><span><b>AI 已评 ${opinions.size} / ${s?.total??candidates.length} 只　·　AI 判断有买点 ${opinions.size?countBuy:"—"}</b>　${esc(reason)}</span><div class="pk-flex">${Array.isArray(d.prompt_jobs)?btn("查看并执行提示词",'data-run-tab="synthesis"',true):""}${btn("研判设置",'data-to-timer')}</div></div>`;
    board.innerHTML=`<div class="pk-tabs" aria-label="按策略风格查看">${Object.entries({all:"全部",...defaults,ai:"AI 综合研判"}).map(([k,t])=>choice("style",k,`${t} <span>${scope(k).length}</span>`,filter.style===k)).join("")}</div>
      ${ai?summary+scoringGuide(s?.prompt||d.synthesis_prompt,!!s?.batches):""}
      <div class="pk-tools"><div class="pk-switch">${Object.entries({all:"全部",stock:"A 股",etf:"ETF"}).map(([k,t])=>choice("asset",k,t,filter.asset===k)).join("")}</div>
      <select id="pickGroup" aria-label="按来源策略筛选">${options({"":"全部来源策略",...names,custom:"自定义规则"},filter.source)}</select>
      <select id="pickSignal" aria-label="按买点筛选">${options({all:"全部判断",...Object.fromEntries(Object.entries(verdicts).map(([k,v])=>["ai-"+k,"AI · "+v])),unrated:"AI 未评分",buy:"规则买点",watch:"规则观察",blocked:"暂不买入",sell:"卖出提示"},filter.signal)}</select>
      <input id="pickQuery" type="search" aria-label="在池中搜索" placeholder="代码或名称" value="${esc(filter.query)}">
      <span id="pickTotal" aria-live="polite"></span>${btn("重置","data-clear")}</div>
      <div id="pickResult"></div><small>${ai?"评分只代表快照时的模型观点，不代表胜率。":"同一只证券可符合多种风格。"} 规则信号与模型判断分开记录。${r.mode==="defense"?"当前防守，双池模拟只考虑防守型 ETF。":""}</small>`;
    function render(){
      const q=filter.query.trim().toLowerCase();
      const found=scope(filter.style).filter(x=>{
        const v=opinions.get(x.code);
        return (filter.asset==="all"||x.etf===(filter.asset==="etf"))
        &&(!filter.source||(filter.source==="custom"?x.custom?.length:x.hits[filter.source]))
        &&(["all",v?"ai-"+v.verdict:"unrated",x.action==="SELL"?"sell":x.blocked||x.action==="FORBID"?"blocked":isBuy(x)?"buy":"watch"].includes(filter.signal))
        &&(x.name+x.code).toLowerCase().includes(q);
      });
      const field=filter.sort||(modelOrder?"ai":"rules");
      const score=x=>field==="ai"?opinions.get(x.code)?.score:x.score;
      found.sort((a,b)=>Number(score(a)==null)-Number(score(b)==null)||(filter.asc?1:-1)*(score(a)-score(b))||a.code.localeCompare(b.code));
      $("pickTotal").textContent=found.length+" 只";
      const result=$("pickResult");
      if(!found.length){result.innerHTML=empty("当前条件没有匹配标的",btn("清除筛选","data-clear"));return}
      const leader=found.filter(x=>opinions.get(x.code)?.verdict==="buy"&&x.state==="live"&&!stale&&!offline&&!x.blocked&&!["SELL","FORBID"].includes(x.action))
        .sort((a,b)=>opinions.get(b.code).score-opinions.get(a.code).score||a.code.localeCompare(b.code))[0];
      const sort=(k,name)=>`<th aria-sort="${k===field?filter.asc?"ascending":"descending":"none"}"><button data-sort="${k}">${name} ${k===field?filter.asc?"↑":"↓":"↕"}</button></th>`;
      const focus=ai&&leader?`<div class="pk-focus">${badge("本次筛选 · 买点最高分","good")} <b>${esc(leader.name)}　${esc(opinions.get(leader.code).score)} 分</b>　${esc(opinions.get(leader.code).reason)}　${btn("仅看有买点","data-buy-only")}</div>`:"";
      result.innerHTML=`${focus}<div class="pk-list"><table><thead><tr><th>证券 / 快照价</th><th>来源策略</th>${sort("rules","规则分")}<th>规则信号</th>${withAI?sort("ai","AI 评分")+"<th>AI 买点</th>":""}<th>${ai?"研判理由":"入选依据"}</th><th>详情</th></tr></thead>
        <tbody>${found.map(x=>{
          const v=opinions.get(x.code),key=Object.keys(x.hits).find(k=>filter.source?k===filter.source:(r.prompts?.find(p=>p.key===k)?.style||legacyStyles[k])===filter.style)
            ||Object.keys(x.hits).find(k=>legacyStyles[k])||Object.keys(x.hits)[0];
          const matched=Object.keys(x.hits).filter(k=>legacyStyles[k]);
          const extra=matched.filter(k=>k!==key).length;
          const category=defaults[filter.style]||styles.get(x.code).map(k=>defaults[k]).join(" · ")||"观察样本";
          return `<tr><td><button class="pk-link" data-pcode="${esc(x.code)}">${esc(x.name)}</button><small>${esc(x.code)}　${yen(x.price)}</small></td>
            <td>${esc(filter.source==="custom"?"自定义规则":names[key]||"原策略")}${extra>0?` <small class="pk-extra">+${extra}</small>`:""}<small>${esc(category)}</small></td>
            <td>${esc(x.score)}</td><td>${signal(x)}</td>${withAI?`<td><b>${esc(v?.score)}</b>${v?bar(v.score,"AI 评分"):""}</td><td>${decision(v)}</td>`:""}
            <td class="pk-why">${esc(ai?v?.reason||(s?.status==="disabled"?"—":missing.get(x.code)||"—"):filter.source==="custom"?x.custom.join("、"):x.hits[key]||x.reason)}</td>
            <td><button class="pk-link" data-inspect="${esc(x.code)}" aria-expanded="false" aria-label="查看${esc(x.name)}详情">展开</button></td></tr>`
        }).join("")}</tbody></table></div>`;
    }
    $("pickQuery").oninput=e=>{filter.query=e.target.value;render()};
    [["pickGroup","source"],["pickSignal","signal"]].forEach(([id,k])=>$(id).onchange=e=>{filter[k]=e.target.value;render()});
    board.onclick=e=>{
      const b=e.target.closest("button");if(!b)return;
      const {style,asset,inspect,sort}=b.dataset;
      if(b.hasAttribute("data-buy-only")){
        $("pickSignal").value=filter.signal="ai-buy";filter.sort="ai";filter.asc=false;render();
      }else if(asset){
        filter.asset=asset;
        board.querySelectorAll("[data-asset]").forEach(v=>v.setAttribute("aria-pressed",String(v===b)));
        render();
      }else if(style||b.hasAttribute("data-clear")){
        if(style)Object.assign(filter,{style,sort:"",asc:false});else reset();
        const alert=el.querySelector("[role=alert]");
        pool(el,d);if(alert)el.prepend(alert);
      }else if(sort){
        filter.asc=(filter.sort||(modelOrder?"ai":"rules"))===sort?!filter.asc:false;filter.sort=sort;render();
      }else if(inspect){
        const tr=b.closest("tr"),open=b.getAttribute("aria-expanded")==="true";
        if(open)tr.nextElementSibling.remove();
        else tr.insertAdjacentHTML("afterend",`<tr><td colspan="${withAI?8:6}"><div class="pk-evidence">${evidence(rows.find(x=>x.code===inspect),d)}</div></td></tr>`);
        b.textContent=open?"展开":"收起";b.setAttribute("aria-expanded",String(!open));
      }
    };
    render();
  }
  function reset(){Object.assign(filter,{asset:"all",style:"all",source:"",query:"",signal:"all",sort:"",asc:false})}
  function evidence(x,d){
    const names=labels(d),hits=Object.entries(x.hits),gaps=Object.entries(x.gaps);
    const reviews=(d.run.prompts||[]).filter(p=>p.source==="model"&&p.codes.includes(x.code));
    const risks=x.risk?.length?x.risk:["本轮未记录额外风险，仍需核对最新行情。"];
    const actions={WAIT:"未满足买入条件，等待下一次筛选。",SELL:"有卖出提示，先核对是否持有。",FORBID:"不符合当前买入条件。",BUY:"快照出现买点，仍需实时核验。"};
    return `<div class="pk-between"><div><h3>${esc(x.name)}</h3><small>${x.code} · ${x.etf?"ETF":"A 股"}</small></div>${btn("个股分析",`data-pcode="${x.code}"`)}</div>
      <div class="pk-metrics">${metric("规则分",x.score)}${metric("快照价",yen(x.price))}${metric("一手含费",yen(x.lot))}</div>
      <small>${esc(({tencent:"腾讯",eastmoney:"东财",sina:"新浪"})[x.source]||x.source)}　${esc(x.quote||x.date)}</small>
      ${modelDetail(d.run.synthesis?.results?.find(v=>v.code===x.code))}
      ${x.volume_evidence?`<small>同刻量比 ${esc(x.volume_evidence.ratio)} 倍　·　${esc(x.volume_evidence.at)}　·　${x.volume_evidence.confirmed?"量能已确认":"量能未确认"}</small>`:""}
      ${d.run.synthesis?.missing?.some(m=>m.code===x.code)?`<p>AI 未评分　${esc(d.run.synthesis.missing.find(m=>m.code===x.code).reason)}</p>`:""}
      <h4>规则信号</h4>
      <div class="pk-box"><b>${x.blocked&&x.action!=="SELL"?"有风险拦截，暂不买入。":actions[x.action]||"仅供观察"}</b>
      <p>${hits.length?esc(hits.map(([k])=>names[k]).slice(0,3).join("、"))+"等".repeat(Number(hits.length>3))+"共 "+hits.length+" 项支持研究。":"本轮只有原策略评分。"}${reviews.length?"其中 "+reviews.length+" 条模型意见列为候选。":""}</p></div>
      <h4>风险与限制</h4><div class="pk-risk">${list(risks)}</div>
      <h4>入选依据</h4>
      ${hits.map(([k,v])=>`<div class="pk-basis"><button data-to-prompt="${esc(k)}">${esc(names[k])}</button><p>${esc(v)}${x.analysis_evidence?.[k]?`<small>${esc(x.analysis_evidence[k].source)}　${esc(x.analysis_evidence[k].at||"时点待核")}</small>`:""}</p></div>`).join("")}
      ${reviews.map(p=>`<p>${badge("模型 · "+p.label,"good")} ${esc(p.conclusion)}</p>`).join("")}
      ${help("原策略评分与计算方式",`<p>原策略均分 ${esc(x.base)} × 80% ＋ 分类 ${Math.min(15,3*hits.length)} 分 ＋ 自定义 ${x.custom?.length?5:0} 分。研究分不表示胜率。</p>
        ${Object.entries(x.components).map(([k,v])=>`<div class="pk-component">${esc(d.legacy[k]||k)}${bar(v,d.legacy[k])}<b>${esc(v)}</b></div>`).join("")}
        ${list([...(x.custom||[]),...(x.tags||[]),x.reason].filter(Boolean))}`)}
      ${gaps.length?help("待核实的条件 · "+gaps.length,list(gaps.map(([k,v])=>names[k]+"　"+v))):""}`;
  }

  const clone=c=>JSON.parse(JSON.stringify(c));
  const statusText={rules:"规则结果",model:"模型已返回",disabled:"未启用",no_data:"缺少数据",no_match:"没有入选",failed:"复核失败",skipped:"未送审",invalid:"输出待核",unavailable:"模型不可用",legacy:"旧快照"};
  const scheduleSummary=d=>`${d.config.enabled?"交易日 "+d.config.times.length+" 次":"定时已暂停"}　·　下次 ${d.next}　·　逐项复核${d.config.ai?"开启":"关闭"}　·　综合研判${d.config.ai&&d.config.synthesis_enabled?"开启":"关闭"}`;
  // 单次研究使用预览时点，独立于已保存的定时配置与模拟账本。
  let texts=[],dedupInfo=null,textError="",manualSeq=0,jobTimer,submitting=false,requestUncertain=false;
  let picksData=null,picksFilter={prompt_key:"",category:"",code:""};
  let modalState=null,modalTimer=null,modalEl=null,modalTickTimer=null;
  const query={kind:"all",category:"",style:"",text:"",key:"",hideNearDup:false};
  const jobLabel={ok:"已完成",partial:"部分完成",failed:"执行失败",running:"执行中"};
  const promptTitle=p=>p.type_label||(p.kind==="analysis"?"分析 · 复盘/诊股":p.kind==="synthesis"?"综合研判":"选股 · "+(defaults[p.style]||"综合"));
  const raw=(title,value)=>help(title,`<pre class="pk-raw">${esc(typeof value==="string"?value:JSON.stringify(value,null,2))}</pre>`);
  function defaultSteps(p){
    return [
      {id:"validate",title:"校验快照与提示词",status:"running",detail:"正在核对本机行情快照与提示词版本…"},
      {id:"prepare",title:"组装行情与候选证据",status:"pending",detail:"等待快照校验完成"},
      {id:"llm",title:"调用大模型推理分析",status:"pending",detail:"等待提交模型请求"},
      {id:"archive",title:"校验结果并归档推荐",status:"pending",detail:p?.kind==="pick"?"选股类结果将自动写入「股票推荐记录」":"完成后归档到执行记录"}
    ];
  }
  function renderSteps(steps){
    const ico={done:"✓",running:"◌",failed:"✕",pending:"•"};
    return `<ol class="pk-stepper">${(steps||[]).map(s=>`<li class="pk-step is-${esc(s.status||"pending")}"><span class="pk-step-dot" aria-hidden="true">${ico[s.status]||"•"}</span><div class="pk-step-body"><b>${esc(s.title)}</b><small>${esc(s.detail||"")}</small></div></li>`).join("")}</ol>`;
  }
  function ensureModal(){
    if(typeof document==="undefined"||!document.createElement)return null;
    if(modalEl&&modalEl.isConnected)return modalEl;
    const host=document.createElement("div");
    host.id="pkPromptModal";
    host.className="pk-modal-backdrop";
    host.hidden=true;
    host.addEventListener("click",e=>{
      if(e.target===host){closePromptModal();return}
      const b=e.target.closest("button");if(!b)return;
      const z=b.dataset;
      if("modalClose" in z)closePromptModal();
      else if("modalCopy" in z&&modalState?.prompt){
        copyText(modalState.prompt.guide);
      }else if("modalExec" in z&&modalState?.prompt){
        openRunModal(modalState.prompt.key);
      }else if("modalRetry" in z&&modalState?.prompt){
        openRunModal(modalState.prompt.key);
      }else if("modalGotoPool" in z){
        closePromptModal();switchTab("recommend","pool");
      }else if("modalGotoPicks" in z){
        closePromptModal();switchTab("recommend","picks");
      }else if(z.pcode){
        closePromptModal();state.currentCode=z.pcode;switchTab("chart");
      }
    });
    (document.body||$("rtab-library"))?.appendChild(host);
    modalEl=host;
    return host;
  }
  async function copyText(text){
    try{
      if(navigator?.clipboard?.writeText)await navigator.clipboard.writeText(text);
      showToast("已复制提示词正文","ok");
    }catch{
      showToast("复制失败，请在全文弹窗中手动选择复制","warn");
    }
  }
  function closePromptModal(){
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    modalState=null;
    if(modalEl)modalEl.hidden=true;
  }
  function renderModal(){
    const host=ensureModal();
    if(!host||!modalState){if(host)host.hidden=true;return}
    const {mode,prompt:p,steps,preview,job,error,elapsedSec}=modalState;
    host.hidden=false;
    if(mode==="detail"){
      host.innerHTML=`<div class="pk-modal" role="dialog" aria-modal="true" aria-label="${esc(p.label)}">
        <header class="pk-modal-head"><div><div class="pk-flex">${badge(p.category||labels(latest||{groups:[]})[p.group]||"提示词","muted")}${badge(promptTitle(p),p.kind==="pick"?"good":"")}${p.near_duplicate_of?badge("与 "+p.near_duplicate_of+" 相近","warn"):""}</div><h3>${esc(p.label)}</h3><small>${esc(p.purpose||"")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">
          <div class="pk-between"><b>完整提示词正文</b><small>${(p.guide||"").length.toLocaleString()} 字符</small></div>
          <pre class="pk-modal-pre">${esc(p.guide||"")}</pre>
        </div>
        <footer class="pk-modal-foot"><button type="button" class="pk-btn" data-modal-copy>复制全文</button><button type="button" class="pk-btn" data-modal-close>关闭</button><button type="button" class="pk-btn pk-primary" data-modal-exec>▶ 立即执行</button></footer>
      </div>`;
      return;
    }
    const r=job?.result||{};
    const cands=(preview?.candidates||r.candidates||[]).map(c=>typeof c==="string"?{name:c,code:""}:c);
    const recCodes=r.source==="model"&&Array.isArray(r.codes)?r.codes:[];
    const savedN=Number(job?.saved_picks_count||0);
    const named=code=>cands.find(x=>x.code===code)||latest?.run?.rows?.find(x=>x.code===code)||{name:code,code};
    const running=job?.status==="running"||steps.some(s=>s.status==="running");
    let resultHtml="";
    if(error){
      resultHtml=`<div class="pk-risk"><b>未能完成执行</b><p>${esc(error)}</p><div class="pk-flex"><button type="button" class="pk-btn" data-modal-goto-pool>去统一选股池刷新快照</button><button type="button" class="pk-btn pk-primary" data-modal-retry>重新检测</button></div></div>`;
    }else if(job&&job.status!=="running"){
      if(job.status==="failed"){
        resultHtml=`<div class="pk-risk"><b>执行失败</b><p>${esc(job.reason||r.reason||"未取得有效结果，请重试")}</p></div>`;
      }else if(job.key==="synthesis"){
        resultHtml=`<div class="pk-box"><h4>综合研判结果</h4><p>${esc(job.reason||r.reason||"")}　已评分 ${r.results?.length||0} / ${job.total}</p>${(r.results||[]).map(v=>help(named(v.code).name+" "+v.code+"　"+v.score+" 分　"+verdicts[v.verdict],modelDetail(v))).join("")}</div>`;
      }else{
        const recHtml=job.kind==="pick"?(recCodes.length?`<div class="pk-rec-banner"><b>⭐ 已推荐 ${recCodes.length} 只股票${savedN>0?` · 已自动写入「股票推荐记录」`:""}</b><div class="pk-rec-chips">${recCodes.map(k=>{const s=named(k);return `<button type="button" class="pk-rec-chip" data-pcode="${esc(k)}"><b>${esc(s.name)}</b><span>${esc(k)}</span><small>看图体检 ›</small></button>`}).join("")}</div></div>`:`<div class="pk-notice">本次模型未推荐具体标的（可能证据不足或风险偏高）。</div>`):"";
        resultHtml=`${recHtml}<div class="pk-box"><h4>AI 研究结论</h4><p class="pk-preline">${esc(r.conclusion||job.reason||"")}</p>
          ${(r.evidence||[]).length?`<h4>依据证据</h4>${r.evidence.map(item=>`<div class="pk-basis">${stock(named(item.code))}<span>${esc(item.basis)}</span></div>`).join("")}`:""}
          ${(r.risks||[]).length?`<h4>风险提示</h4><div class="pk-risk">${list(r.risks)}</div>`:""}</div>`;
      }
    }
    const inputPreview=preview?.inputs?.length?`<div class="pk-requests">${preview.system&&preview.system!==p.guide?raw("模型约束",preview.system):""}${raw("查看实际输入样本",preview.inputs)}</div>`:"";
    host.innerHTML=`<div class="pk-modal" role="dialog" aria-modal="true" aria-label="执行提示词：${esc(p.label)}">
      <header class="pk-modal-head"><div><div class="pk-flex">${badge(p.category||"提示词","muted")}${badge(promptTitle(p),p.kind==="pick"?"good":"")}${running?badge("执行中 "+elapsedSec.toFixed(1)+"s",""):job?.status==="ok"?badge("已完成","good"):job?.status==="failed"?badge("失败","warn"):""}</div><h3>${esc(p.label)}</h3><small>${esc(p.purpose||"")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
      <div class="pk-modal-body">
        ${renderSteps(steps)}
        ${cands.length?`<div class="pk-modal-cands"><small>送审样本（${cands.length} 只${preview?.supplemental?" · 补充样本，仅研究不推荐":""}）</small><div class="pk-sent">${cands.map(c=>badge([c.name,c.code].filter(Boolean).join(" "),"muted")).join("")}</div></div>`:""}
        ${resultHtml}
        ${inputPreview}
      </div>
      <footer class="pk-modal-foot">${job?.kind==="pick"&&savedN>0?`<button type="button" class="pk-btn pk-primary" data-modal-goto-picks>查看股票推荐记录 →</button>`:""}<button type="button" class="pk-btn" data-modal-close>${running?"后台继续运行并关闭":"关闭"}</button></footer>
    </div>`;
  }
  function findPromptByKey(key){
    if(key==="synthesis")return {key:"synthesis",kind:"synthesis",label:"AI 综合研判",category:"综合研判",type_label:"综合研判",purpose:"将各策略有效候选与风险汇总送交模型逐只打分",guide:latest?.synthesis_prompt||""};
    return texts.find(x=>x.key===key)||promptList(latest).find(x=>x.key===key)||null;
  }
  function openDetailModal(key){
    const p=findPromptByKey(key);if(!p)return;
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    modalState={mode:"detail",prompt:p,steps:[],preview:null,job:null,error:"",elapsedSec:0};
    renderModal();
  }
  async function openRunModal(key){
    const p=findPromptByKey(key);if(!p||submitting)return;
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    const t0=Date.now();
    modalState={mode:"run",prompt:p,steps:defaultSteps(p),preview:null,job:null,error:"",elapsedSec:0,seq:++manualSeq};
    const mySeq=modalState.seq;
    const isCur=()=>modalState&&modalState.seq===mySeq;
    renderModal();
    if(offline){
      modalState.steps[0].status="failed";modalState.steps[0].detail="服务离线，当前只能浏览正文";
      modalState.error="服务离线，请先恢复本地服务后重试。";
      renderModal();return;
    }
    modalTickTimer=setInterval(()=>{
      if(!isCur())return clearInterval(modalTickTimer);
      modalState.elapsedSec=(Date.now()-t0)/1000;
      const b=modalEl?.querySelector(".pk-modal-head .pk-tag:last-child");
      if(b&&b.textContent.startsWith("执行中"))b.textContent="执行中 "+modalState.elapsedSec.toFixed(1)+"s";
    },300);
    try{
      const data=await apiGet("/api/selection/prompt-preview?key="+encodeURIComponent(p.key));
      if(!isCur())return;
      const v=data.preview;
      if((!v.token&&v.ready)||v.key!==p.key||(p.key==="synthesis"?v.system:v.guide)!==p.guide)throw Error("提示词内容已变更，请刷新后重试");
      modalState.preview=v;
      if(!v.ready){
        modalState.steps[0].status="failed";modalState.steps[0].detail=v.reason||"当前快照未就绪";
        modalState.steps[1].status="pending";modalState.steps[2].status="pending";modalState.steps[3].status="pending";
        modalState.error=v.reason||"本轮没有可用快照或样本";
        clearInterval(modalTickTimer);renderModal();return;
      }
      modalState.steps[0]={id:"validate",title:"校验快照与提示词",status:"done",detail:`已锁定 ${v.at} 快照（${v.total} 只样本）`};
      modalState.steps[1]={id:"prepare",title:"组装行情与候选证据",status:"done",detail:`准备送审 ${v.candidates?.length||v.total} 只候选，共 ${v.batches} 批`};
      modalState.steps[2]={id:"llm",title:"调用大模型推理分析",status:"running",detail:"正在提交请求并等待大模型返回…"};
      renderModal();
      submitting=true;
      const payload={key:v.key,at:v.at};
      if(v.token)payload.token=v.token;
      const resp=await apiPost("/api/selection/prompt-run",payload);
      if(!resp.ok)throw Object.assign(Error(resp.error||"未能启动执行"),{rejected:true});
      const j=resp.job;
      if(latest){
        latest.prompt_jobs=[j,...(latest.prompt_jobs||[]).filter(t=>t.id!==j.id)];
        latest.prompt_running=j.status==="running";
      }
      if(!isCur())return;
      modalState.job=j;
      if(Array.isArray(j.steps)&&j.steps.length)modalState.steps=j.steps;
      renderModal();
      if(j.status==="running"){
        pollModalJob(j.id,mySeq);
      }else{
        clearInterval(modalTickTimer);
        if(j.saved_picks_count>0)refreshPicksIfOpen();
        const libEl=$("rtab-library");
        if(libEl?.classList.contains("active")&&latest)renderOriginals(libEl,latest);
      }
    }catch(e){
      if(!isCur())return;
      clearInterval(modalTickTimer);
      requestUncertain=e?.rejected===false&&!e?.message;
      const msg=readable(e);
      if(modalState.steps[2]?.status==="running"){
        modalState.steps[2].status="failed";modalState.steps[2].detail=msg;
      }else{
        modalState.steps[0].status="failed";modalState.steps[0].detail=msg;
      }
      modalState.error=msg;
      renderModal();
    }finally{
      submitting=false;
    }
  }
  function pollModalJob(jobId,mySeq){
    clearTimeout(modalTimer);
    modalTimer=setTimeout(async()=>{
      if(!modalState||modalState.seq!==mySeq)return;
      try{
        const r=await apiGet("/api/selection/prompt-jobs");
        if(!modalState||modalState.seq!==mySeq)return;
        if(latest){latest.prompt_jobs=r.prompt_jobs;latest.prompt_running=r.prompt_running}
        const j=(r.prompt_jobs||[]).find(x=>x.id===jobId);
        if(j){
          modalState.job=j;
          if(Array.isArray(j.steps)&&j.steps.length)modalState.steps=j.steps;
          renderModal();
          if(j.status==="running"){pollModalJob(jobId,mySeq);return}
          clearInterval(modalTickTimer);
          if(j.saved_picks_count>0)refreshPicksIfOpen();
          const libEl=$("rtab-library");
          if(libEl?.classList.contains("active")&&latest)renderOriginals(libEl,latest);
          return;
        }
        if(r.prompt_running){pollModalJob(jobId,mySeq);return}
        clearInterval(modalTickTimer);
      }catch{
        if(modalState&&modalState.seq===mySeq)pollModalJob(jobId,mySeq);
      }
    },1200);
  }
  function refreshPicksIfOpen(){
    const el=$("rtab-picks");
    if(el?.classList.contains("active")&&state.activeTab==="recommend")loadPicks(el);
  }
  function resultCard(d,j){
    if(!j)return '<div class="pk-none">尚未单独执行。执行后在这里查看模型结论和依据。</div>';
    const r=j.result||{},model=r.source==="model";
    const named=code=>(r.candidates||[]).find(x=>x.code===code)||d.run.rows?.find(x=>x.code===code)||{name:"证券",code};
    const codes=model?r.codes||[]:[];
    let output="";
    if(j.status==="running")output='<p>正在等待模型返回，可切换到其他提示词。</p>';
    else if(j.status==="failed")output=`<p class="pk-risk">${esc(j.reason||r.reason||"未取得有效结果，请重试")}</p>`;
    else if(j.key==="synthesis"){
      output=`<p>${esc(j.reason||r.reason)}　已评分 ${r.results?.length||0} / ${j.total}</p>`+
        (r.results||[]).map(v=>help(named(v.code).name+" "+v.code+"　"+v.score+" 分　"+verdicts[v.verdict],modelDetail(v))).join("")+
        (r.missing?.length?help("未评分 · "+r.missing.length,list(r.missing.map(m=>m.code+"　"+m.reason))):"");
    }else if(model){
      output=`<div class="pk-answer"><p>${esc(r.conclusion)}</p>
        ${j.kind==="pick"?`<div class="pk-flex"><b>模型推荐</b>${codes.length?codes.map(k=>stock(named(k))).join(""):"本次没有推荐标的"}</div>`:""}
        ${(r.evidence||[]).map(item=>`<div class="pk-basis">${stock(named(item.code))}<span>${esc(item.basis)}</span></div>`).join("")}
        ${r.risks?.length?`<h4>风险与缺项</h4>${list(r.risks)}`:""}</div>`;
    }else output=`<p>${esc(j.reason||r.reason||"本次没有模型结论")}</p>`;
    return `<div class="pk-job"><div class="pk-between"><small>${esc(j.started_at)}　·　快照 ${esc(j.at)}</small>${badge(jobLabel[j.status]||j.status,j.status==="failed"?"warn":j.status==="ok"?"good":"")}</div>
      ${j.notice?`<small>${esc(j.notice)}</small>`:""}${output}</div>`;
  }
  function manualPane(p){
    return `<section class="pk-run-pane" data-run-key="${esc(p.key)}">
      <div class="pk-between"><b>提示词正文　<small>${p.guide.length.toLocaleString()} 字符</small></b>
        <div class="pk-flex">${btn("复制正文","data-copy-guide")}${btn("▶ 立即执行","data-run-single disabled",true)}</div></div>
      <div class="pk-preview-fee"></div><div class="pk-bodytext" tabindex="0" aria-label="提示词正文">${esc(p.guide)}</div>
      <div class="pk-run-info" role="status">正在核对本机快照…</div>
      <div class="pk-run-error" role="status"></div>
      <div class="pk-run-result" aria-live="polite"></div></section>`;
  }
  function originalsView(d){
    if(!texts.length)return empty(textError||"本机尚未导入提示词原文。",btn("重新读取","data-reload"));
    const types={all:"全部",pick:"选股",analysis:"分析"};
    const catMap=new Map();
    texts.forEach(p=>{
      const k=p.group||"other";
      if(!catMap.has(k))catMap.set(k,{key:k,label:p.category||labels(d)[k]||k,count:0});
      catMap.get(k).count++;
    });
    const catOpts=Object.fromEntries([["","全部分类 ("+catMap.size+")"],...[...catMap.values()].map(c=>[c.key,c.label+" ("+c.count+")"])]);
    const nearN=texts.filter(p=>p.near_duplicate_of).length;
    const sumHtml=dedupInfo
      ? `原表 <b>${dedupInfo.raw_total}</b> 条 → 已严格去重移除 <b>${dedupInfo.exact_duplicates_removed}</b> 条完全重复 → <b>${dedupInfo.unique_total}</b> 条可用（<b>${dedupInfo.categories.length}</b> 个分类 · 选股 ${dedupInfo.pick_count} / 分析 ${dedupInfo.analysis_count}）`
      : `共 <b>${texts.length}</b> 条去重提示词（选股 ${texts.filter(x=>x.kind==="pick").length} / 分析 ${texts.filter(x=>x.kind==="analysis").length}）`;
    return `<div class="pk-dedup-bar"><span>${sumHtml}</span>${nearN?`<label class="pk-near-toggle"><input type="checkbox" data-hide-near ${query.hideNearDup?"checked":""}> 隐藏近似重复（${nearN} 条）</label>`:""}</div>
      <div class="pk-text-filter">
        <div class="pk-switch">${Object.entries(types).map(([k,t])=>choice("text-kind",k,t+" "+texts.filter(p=>k==="all"||k===p.kind).length,query.kind===k)).join("")}</div>
        <select aria-label="按分类筛选" data-text-cat>${options(catOpts,query.category)}</select>
        <select aria-label="按选股风格筛选" data-text-style ${query.kind==="analysis"?"disabled":""}>${options({"":"全部风格",...defaults},query.style)}</select>
        <input type="search" aria-label="搜索提示词" placeholder="搜索名称、作用或正文" value="${esc(query.text)}" data-text-query>
        ${btn("重置","data-text-clear")}<span class="pk-filter-count" data-text-count></span></div>
      <div class="pk-cat-list" aria-label="分类提示词表格"></div>`;
  }
  function renderOriginals(el,d){
    const host=el.querySelector(".pk-cat-list");
    if(!host)return;
    const term=query.text.toLowerCase().trim();
    const matches=texts.filter(p=>{
      if(query.hideNearDup&&p.near_duplicate_of)return false;
      if(query.kind!=="all"&&p.kind!==query.kind)return false;
      if(query.category&&p.group!==query.category)return false;
      if(query.style&&p.style!==query.style)return false;
      if(term&&![p.title,p.label,p.purpose,p.category,p.guide].join(" ").toLowerCase().includes(term))return false;
      return true;
    });
    const cntEl=el.querySelector("[data-text-count]");
    if(cntEl)cntEl.textContent=`显示 ${matches.length} / ${texts.length} 条`;
    const grouped=new Map();
    matches.forEach(p=>{
      const gk=p.group||"other";
      if(!grouped.has(gk))grouped.set(gk,{key:gk,label:p.category||labels(d)[gk]||gk,order:p.category_order||99,desc:p.category_desc||"",items:[]});
      grouped.get(gk).items.push(p);
    });
    const groups=[...grouped.values()].sort((a,b)=>a.order-b.order);
    if(!groups.length){
      host.innerHTML=empty("没有匹配的提示词",btn("清空筛选","data-text-clear"));
    }else{
      host.innerHTML=groups.map(g=>`<section class="pk-cat-card">
        <header class="pk-cat-head"><div><h3>${String(g.order).padStart(2,"0")} · ${esc(g.label)}</h3>${g.desc?`<small>${esc(g.desc)}</small>`:""}</div>${badge(g.items.length+" 条","muted")}</header>
        <div class="pk-table-wrap"><table class="pk-prompt-table"><thead><tr><th>类型</th><th>提示词名称与作用</th><th>提示词正文</th><th>操作</th></tr></thead><tbody>
        ${g.items.map(p=>{
          const lastJob=(d.prompt_jobs||[]).find(j=>j.key===p.key);
          const jobTag=lastJob?badge("上次"+(jobLabel[lastJob.status]||lastJob.status),lastJob.status==="ok"?"good":lastJob.status==="failed"?"warn":""):"";
          const typeTone=p.kind==="pick"?"good":"";
          const nearTag=p.near_duplicate_of?badge("与 "+p.near_duplicate_of+" 相近","warn"):"";
          const snippet=esc(String(p.guide||"").replace(/\s+/g," ").trim());
          return `<tr data-prompt-row="${esc(p.key)}">
            <td class="pk-col-type"><div class="pk-type-stack">${badge(promptTitle(p),typeTone)}${nearTag}</div></td>
            <td class="pk-col-purpose"><b>${esc(p.label)}</b><p>${esc(p.purpose||"按提示词全文对当前快照执行专项研究")}</p>${jobTag}</td>
            <td class="pk-col-body"><div class="pk-snippet"><span>${snippet}</span></div><div class="pk-body-actions"><small>${(p.guide||"").length.toLocaleString()} 字</small><button type="button" class="pk-link" data-view-full="${esc(p.key)}">查看全文</button><button type="button" class="pk-link" data-copy-key="${esc(p.key)}">复制</button></div></td>
            <td class="pk-col-act"><button type="button" class="pk-btn pk-primary pk-exec-btn" data-exec-prompt="${esc(p.key)}">▶ 立即执行</button></td>
          </tr>`;
        }).join("")}
        </tbody></table></div></section>`).join("");
    }
    const search=el.querySelector("[data-text-query]");
    if(search)search.oninput=()=>{query.text=search.value;renderOriginals(el,d)};
    const catSel=el.querySelector("[data-text-cat]");
    if(catSel)catSel.onchange=e=>{query.category=e.target.value;renderOriginals(el,d)};
    const styleSel=el.querySelector("[data-text-style]");
    if(styleSel)styleSel.onchange=e=>{query.style=e.target.value;renderOriginals(el,d)};
    const nearChk=el.querySelector("[data-hide-near]");
    if(nearChk)nearChk.onchange=e=>{query.hideNearDup=e.target.checked;renderOriginals(el,d)};
  }
  async function loadPicks(el){
    if(!el)return;
    const qs=new URLSearchParams();
    if(picksFilter.prompt_key)qs.set("prompt_key",picksFilter.prompt_key);
    if(picksFilter.category)qs.set("category",picksFilter.category);
    if(picksFilter.code.trim())qs.set("code",picksFilter.code.trim());
    const qsStr=qs.toString();
    try{
      const r=await apiGet("/api/selection/prompt-picks"+(qsStr?"?"+qsStr:""));
      picksData=r;
      renderPicksView(el,r);
    }catch(e){
      el.innerHTML=empty("读取股票推荐记录失败："+readable(e),btn("重试","data-picks-reload"));
    }
  }
  function renderPicksView(el,data){
    const sum=data?.summary||{total_picks:0,unique_stocks:0,unique_prompts:0,latest_at:""};
    const items=data?.items||[];
    const pOpts=Object.fromEntries([["","全部来源提示词"],...(data?.prompt_options||[]).map(x=>[x.key,x.label])]);
    const cOpts=Object.fromEntries([["","全部表格分类"],...(data?.category_options||[]).map(x=>[x,x])]);
    const head=header("股票推荐记录","所有选股提示词执行后推荐的股票均独立归档于此，记录来源提示词、推荐时间与参考涨跌。",
      btn("刷新","data-picks-reload")+go("去执行选股提示词","library"));
    const kpi=`<div class="pk-kpi-grid">${metric("累计推荐条数",sum.total_picks)}${metric("涉及股票数",sum.unique_stocks)}${metric("来源提示词数",sum.unique_prompts)}${metric("最近推荐时间",sum.latest_at?sum.latest_at.slice(5,16):"—")}</div>`;
    const tools=`<div class="pk-tools"><select aria-label="按来源提示词筛选" data-pick-prompt>${options(pOpts,picksFilter.prompt_key)}</select>
      <select aria-label="按分类筛选" data-pick-cat>${options(cOpts,picksFilter.category)}</select>
      <input type="search" aria-label="搜索股票代码或名称" placeholder="搜索代码/名称/提示词" value="${esc(picksFilter.code)}" data-pick-search>
      ${btn("重置","data-picks-clear")}</div>`;
    const body=items.length?`<div class="pk-list"><table class="pk-picks-table"><thead><tr><th>推荐股票</th><th>来源提示词</th><th>推荐时间</th><th>推荐价 → 现价</th><th>推荐理由与结论</th><th>操作</th></tr></thead><tbody>
      ${items.map(x=>{
        const retCls=x.return_pct==null?"":x.return_pct>0?"pk-up":x.return_pct<0?"pk-down":"";
        const retTxt=x.return_pct==null?"—":pct(x.return_pct);
        return `<tr>
          <td><button type="button" class="pk-link" data-pcode="${esc(x.code)}">${esc(x.name)}</button><small>${esc(x.code)}</small></td>
          <td class="pk-why"><b>${esc(x.prompt_label)}</b><small>${esc(x.prompt_category||"选股")}${x.prompt_style?" · "+esc(defaults[x.prompt_style]||x.prompt_style):""}</small></td>
          <td><b>${esc(x.recommended_at||"—")}</b><small>${x.model_name?esc(x.model_name)+" · ":""}快照 ${esc((x.snapshot_at||"").slice(5,16)||"—")}</small></td>
          <td><b>${yen(x.rec_price||null)}</b> → <b>${yen(x.current_price)}</b><small class="${retCls}">${esc(retTxt)}</small></td>
          <td class="pk-why">${esc(x.basis||"—")}${x.conclusion?help("查看完整结论",`<p class="pk-preline">${esc(x.conclusion)}</p>${(x.risks||[]).length?`<div class="pk-risk">${list(x.risks)}</div>`:""}`):""}</td>
          <td><div class="pk-flex"><button type="button" class="pk-btn" data-pcode="${esc(x.code)}">看图体检</button><button type="button" class="pk-btn pk-danger-ghost" data-del-pick="${esc(x.id)}">删除</button></div></td>
        </tr>`;
      }).join("")}</tbody></table></div>`:empty("还没有提示词推荐记录。在「提示词与定时」点击任意选股提示词的「▶ 立即执行」，推荐股票将自动归档到这里。",go("去提示词库执行一条选股 →","library"));
    el.innerHTML=head+kpi+tools+body;
    const pSel=el.querySelector("[data-pick-prompt]");
    if(pSel)pSel.onchange=e=>{picksFilter.prompt_key=e.target.value;loadPicks(el)};
    const cSel=el.querySelector("[data-pick-cat]");
    if(cSel)cSel.onchange=e=>{picksFilter.category=e.target.value;loadPicks(el)};
    const sInp=el.querySelector("[data-pick-search]");
    if(sInp)sInp.oninput=()=>{picksFilter.code=sInp.value;clearTimeout(sInp._t);sInp._t=setTimeout(()=>loadPicks(el),260)};
  }
  function historyJobs(d){
    return (d.prompt_jobs||[]).map(j=>help(j.label+"　"+j.started_at+"　"+(jobLabel[j.status]||j.status),
      resultCard(d,j)+`<div>${btn("查看当时的提示词与输入",`data-job-preview="${esc(j.id)}"`)}</div>`+(j.guide?raw("执行时的提示词",j.guide):"")+(j.system?raw("模型约束",j.system):"")+
      (j.inputs?.length?raw("执行时的输入",j.inputs):""))).join("")||empty("暂无单条执行记录");
  }
  async function bindManual(el,d,p){
    const pane=el.querySelector(".pk-run-pane");
    if(!pane)return;
    const seq=++manualSeq;
    const active=()=>seq===manualSeq&&pane.isConnected&&el.classList.contains("active")&&state.activeTab==="recommend";
    const info=pane.querySelector(".pk-run-info"),err=pane.querySelector(".pk-run-error"),output=pane.querySelector(".pk-run-result");
    const execute=pane.querySelector("[data-run-single]");
    let preview;
    const redraw=()=>{
      const job=d.prompt_jobs?.find(j=>j.key===p.key);
      const busy=submitting||d.prompt_running||job?.status==="running";
      execute.textContent=busy?"执行中…":"执行这条";
      execute.disabled=!!(busy||requestUncertain||!preview?.ready||offline);
      output.innerHTML=`<div class="pk-between"><h4>单条执行结果</h4>${btn("执行记录",'data-page="history"')}</div>${resultCard(d,job)}`;
    };
    pane.querySelector("[data-copy-guide]").onclick=async()=>{
      try{await navigator.clipboard.writeText(p.guide);showToast("已复制提示词正文","ok")}
      catch{const range=document.createRange();range.selectNodeContents(pane.querySelector(".pk-bodytext"));
        const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);showToast("已选中正文，请按复制快捷键","ok")}
    };
    redraw();
    if(offline){info.textContent="服务离线，当前只能阅读正文。";return}
    execute.onclick=async()=>{
      if(!active()||execute.disabled||submitting||!preview?.ready||requestUncertain)return;
      submitting=true;redraw();err.textContent="";
      const payload={key:preview.key,at:preview.at};
      if(preview.token)payload.token=preview.token;
      try{
        const response=await apiPost("/api/selection/prompt-run",payload);
        if(!response.ok)throw Object.assign(Error(response.error||"未能开始执行"),{rejected:true});
        const j=response.job;
        d.prompt_jobs=[j,...(d.prompt_jobs||[]).filter(t=>t.id!==j.id)];
        d.prompt_running=j.status==="running";
        if(!active())showToast(p.label+" 已提交，可在执行记录查看","ok");
      }catch(e){
        requestUncertain=!e.rejected;
        if(active())err.innerHTML=esc(requestUncertain?"连接中断，执行状态待确认。请先核对执行记录，避免重复调用。":readable(e))+btn("刷新记录","data-reload");
      }finally{
        submitting=false;
        if(active())redraw();
        if(d.prompt_running||!active()||requestUncertain)pollManual();
      }
    };
    try{
      const data=await apiGet("/api/selection/prompt-preview?key="+encodeURIComponent(p.key));
      if(!active())return;
      const v=data.preview;
      if((!v.token&&v.ready)||v.key!==p.key||(p.key==="synthesis"?v.system:v.guide)!==p.guide)throw Error("提示词已变更，请重新读取");
      preview=v;
      const items=(v.candidates||[]).map(c=>typeof c==="string"?c:[c.name,c.code].filter(Boolean).join(" "));
      pane.querySelector(".pk-preview-fee").innerHTML=`<b>${esc(v.total)} 只样本</b>　·　${v.ready?"最多 "+esc(v.batches)+" 次模型调用，可能收费":"本次无法执行"}${v.supplemental?"　·　仅补充样本，不做推荐":""}`;
      info.innerHTML=`
        ${v.notice?`<small>${esc(v.notice)}</small>`:""}
        ${!v.ready?`<div class="pk-risk">${esc(v.reason||"本轮没有可用样本")} ${btn("刷新状态","data-reload")+go("前往选股池","pool")}</div>`:""}
        ${items.length?`<div class="pk-sent">${items.map(t=>badge(t,"muted")).join("")}</div>`:""}
        <div class="pk-requests">${v.system&&v.system!==v.guide?raw("模型约束",v.system):""}${v.inputs?.length?raw("查看实际输入",v.inputs):""}</div>`;
      redraw();
    }catch(e){
      preview=null;
      if(active())info.innerHTML=esc(readable(e))+btn("重新读取","data-reload");
    }
  }
  function pollManual(){
    clearTimeout(jobTimer);
    jobTimer=setTimeout(async()=>{
      const el=$("rtab-library");
      if(!el.classList.contains("active")||state.activeTab!=="recommend")return;
      const id=revision;
      try{
        const r=await apiGet("/api/selection/prompt-jobs");
        if(id!==revision)return;
        latest.prompt_jobs=r.prompt_jobs;latest.prompt_running=r.prompt_running;
        if(r.prompt_running){
          const job=r.prompt_jobs?.find(j=>j.status==="running");
          const btn=el.querySelector("[data-run-single]");
          if(btn&&job)btn.textContent="执行中 "+job.batches+" / "+job.planned_batches;
          pollManual();return;
        }
        requestUncertain=false;
        if(!offline)library(el,latest);
      }catch{
        if(id===revision){
          const hint=el.querySelector(".pk-run-error")||el.querySelector(".pk-save-state");
          if(hint)hint.innerHTML='状态读取失败，请先核对记录。'+btn("刷新记录","data-reload");
        }
      }
    },2000);
  }


  function library(el,d){
    const c=draft||(draft=clone(d.config)),prompts=promptList(d),picks=prompts.filter(p=>p.kind==="pick"),analyses=prompts.filter(p=>p.kind==="analysis");
    const manual=Array.isArray(d.prompt_jobs);
    if(!manual&&["original","synthesis"].includes(printer))printer="pick";
    const pages=manual?{original:"全部提示词"+(texts.length?" "+texts.length:""),pick:"选股规则",analysis:"分析规则",synthesis:"综合研判",timer:"定时设置",history:"执行记录"}:
      {pick:"选股提示词",analysis:"分析提示词",timer:"定时设置",history:"执行记录"};
    const active=printer==="pick"?picks:analyses;
    const selected=active.find(p=>p.key===selectedPrompt)||active[0];
    const dirty=JSON.stringify(c)!==JSON.stringify(d.config);
    const top=header("提示词与定时",scheduleSummary(d),go("股票推荐记录","picks")+go("查看选股池","pool")+(dirty||["pick","analysis","timer"].includes(printer)?btn(dirty?"保存修改":"保存设置",offline?"disabled":"data-psave",printer==="timer"||dirty):""));
    const tabs=`<div class="pk-tabs">${Object.entries(pages).map(([k,title])=>choice("page",k,title+(k==="pick"?"　"+picks.length:k==="analysis"?"　"+analyses.length:""),printer===k)).join("")}</div>`;
    let body="";
    const current=k=>(d.run.prompts||[]).find(p=>p.key===k);
    const combined={key:"synthesis",kind:"synthesis",label:"AI 综合研判",guide:d.synthesis_prompt||""};
    if(printer==="original")body=originalsView(d);
    else if(printer==="synthesis")body=`<section class="pk-prompt-body"><h3>AI 综合研判</h3>${manualPane(combined)}</section>`;
    else if(["pick","analysis"].includes(printer)){
      const rows=active.map(p=>{
        const item=current(p.key);
        const hits=item?.hit_count??d.run.counts?.[p.key];
        const enabled=c.groups.includes(p.key);
        return `<div class="pk-prompt-line" data-current="${selected.key===p.key}">
          <input type="checkbox" data-pgroup="${p.key}" aria-label="启用${esc(p.label)}" ${enabled?"checked":""}>
          <button data-prompt="${p.key}" aria-pressed="${selected.key===p.key}"><b>${esc(p.label)}</b>
          <small>${enabled?(p.kind==="pick"?defaults[c.prompt_styles?.[p.key]||p.style]:"分析"):"未启用"}　·　${item?.source==="model"?(item.kind==="pick"?"推荐 "+item.codes.length+" 只":"已有分析"):hits==null?"暂无记录":"上轮命中 "+hits+" 只"}</small></button></div>`;
      }).join("");
      body=`<div class="pk-library"><div><div class="pk-between"><h4>提示词列表</h4><small>启用 ${active.filter(p=>c.groups.includes(p.key)).length} / ${active.length}</small></div>${rows}</div>
        <section class="pk-prompt-body"><div class="pk-between"><h3>${esc(selected.label)}</h3>
        ${selected.kind==="pick"?`<label>选股风格　<select aria-label="选股风格" data-pstyle="${selected.key}" ${d.styles?"":"disabled"}>${options(defaults,c.prompt_styles?.[selected.key]||selected.style)}</select></label>`:badge("只做分析，不推荐标的")}</div>
        ${manual?manualPane(selected):`<p>${esc(selected.guide)}</p>`}
        <h3>最近整轮筛选</h3>
        ${promptOutput(d,selected,current(selected.key),true)}
        ${d.run.summary&&(!d.run.prompts?.length||d.run.prompts[0].legacy)?help("旧版整轮模型结果",`<p>${esc(d.run.summary)}</p>`):""}
        ${d.legacy_review?.summary?help("旧版整轮模型结果 · "+d.legacy_review.at,`<p>${esc(d.legacy_review.summary)}</p>`):""}
        </section></div>`;
    }else if(printer==="timer"){
      body=`<div class="pk-settings"><div class="pk-box">
        <label><input id="pickAuto" type="checkbox" ${c.enabled?"checked":""}> 交易日自动筛选</label>
        <h4>每天运行时间 · 北京时间</h4>
        <div class="pk-flex">${c.times.map((t,i)=>`<div class="pk-slot"><input type="time" aria-label="筛选时间 ${i+1}" data-when="${i}" value="${esc(t)}">${btn("移除",`data-remove-time="${i}" aria-label="移除 ${esc(t)}" ${c.times.length===1?"disabled":""}`)}</div>`).join("")}
        ${btn("添加时间",c.times.length>=10?"disabled":"data-add-time")}</div>
        <small>最多 10 个时间，选择 09:30–11:29、13:00–14:56 或 15:05–22:00。需本机服务运行。</small></div>
        <div class="pk-box"><label><input type="checkbox" id="pickAI" ${c.ai?"checked":""}> 提示词逐项复核</label>
        <p>每轮向已配置模型发送研究证据，A 股和 ETF 各最多 5 只。调用可能收费。仅供研究，不参与下单。</p>
        <label><input type="checkbox" id="pickSynthesis" ${c.ai&&c.synthesis_enabled?"checked":""} ${c.ai&&"synthesis_enabled" in c?"":"disabled"}> AI 综合研判</label>
        <p>${c.ai?"":"请先开启逐项复核。"}将各策略有效候选、命中依据和风险分批发给模型，逐只判断买点。手动和定时筛选都会增加模型调用，可能额外收费。</p>
        ${d.synthesis_limits?`<small>每批最多 ${d.synthesis_limits.batch_size} 只，单轮最多 ${d.synthesis_limits.max_batches} 批。超限、超时或漏答会逐只标明。</small>`:""}${scoringGuide(d.synthesis_prompt,false)}<div class="pk-flex">${btn("查看执行记录",'data-page="history"')}</div></div></div>`;
    }else{
      const log=d.past.find(x=>x.at===historyAt)||d.past[0];
      body=(manual?`<div class="pk-between"><h3>单条执行</h3>${btn("刷新记录","data-reload")}</div>${historyJobs(d)}<h3>整轮筛选</h3>`:"");
      body+=!log?empty("还没有执行记录"):`<div class="pk-library"><div class="pk-history">${d.past.map(x=>choice("log",x.at,`<b>${esc(x.at)}</b><small>${esc(x.status)}　·　${x.size} 只</small>`,log===x)).join("")}</div>
      <section class="pk-prompt-body"><h3>${esc(log.at)}　${badge(log.status)}</h3><small>触发时间 ${esc(log.slot)}　·　入池 ${log.size} 只</small>
      ${log.failed?.length?`<p class="pk-risk">行情缺失　${esc(log.failed.join("、"))}</p>`:""}
      ${log.synthesis?help("AI 综合研判　"+log.synthesis.results.length+" / "+log.synthesis.total+" 只",`<p>${esc(log.synthesis.reason)}　·　${esc(log.synthesis.batches)} 批</p>${log.synthesis.prompt?help("本轮综合提示词",`<p class="pk-guide">${esc(log.synthesis.prompt)}</p>`):""}${log.synthesis.results.map(v=>help(v.code+"　"+v.score+" 分　"+verdicts[v.verdict],modelDetail(v))).join("")}${list((log.synthesis.missing||[]).map(x=>x.code+"　"+x.reason))}`):""}
      ${log.prompts?.length?log.prompts.map(p=>help(p.label+"　"+(statusText[p.status]||p.reason),promptOutput(d,p,p,false))).join(""):`<p>该轮未保存逐条模型结果。</p>${list(prompts.filter(p=>log.counts?.[p.key]!=null).map(p=>p.label+"　"+log.counts[p.key]+" 只"))}`}</section></div>`;
    }
    el.innerHTML=top+tabs+'<div class="pk-save-state" role="status">'+(dirty?"有未保存的设置，保存后下一轮生效":"")+'</div>'+body;
    if(manual){
      if(printer==="original")renderOriginals(el,d);
      else if(["pick","analysis","synthesis"].includes(printer))bindManual(el,d,printer==="synthesis"?combined:selected);
      if(d.prompt_running)pollManual();
    }
    el.onchange=e=>{
      const t=e.target,z=t.dataset;
      if(z.pgroup)c.groups=t.checked?[...c.groups,z.pgroup]:c.groups.filter(k=>k!==z.pgroup);
      else if(z.pstyle)c.prompt_styles[z.pstyle]=t.value;
      else if(t.id==="pickAuto")c.enabled=t.checked;
      else if(t.id==="pickAI"){c.ai=t.checked;if(!c.ai&&"synthesis_enabled" in c)c.synthesis_enabled=false}
      else if(t.id==="pickSynthesis")c.synthesis_enabled=t.checked;
      else if(z.when!==undefined){c.times[+z.when]=t.value;el.querySelector(".pk-save-state").textContent="时间已修改，保存后生效";return}
      else return;
      const alert=el.querySelector("[role=alert]");library(el,d);if(alert)el.prepend(alert);
    };
  }
  function promptOutput(d,p,result,current){
    const pick=p.kind==="pick",model=result?.source==="model",old=!result||result.legacy;
    const hitRows=(d.run.rows||[]).filter(x=>x.hits[p.key]);
    const candidates=result?.candidates||hitRows.filter(x=>!x.blocked&&!["SELL","FORBID"].includes(x.action)&&x.state!=="historical").slice(0,5).map(x=>({...x,basis:x.hits[p.key]}));
    const stats=result?.hit_count??d.run.counts?.[p.key];
    const codes=model?result.codes:[];
    const status=old?"旧快照":statusText[result.status]||"待核对";
    return `<div class="pk-metrics">${metric("规则命中",stats==null?"—":stats+" 只")}${metric(pick?"有效候选":"有效样本",result?.eligible_count==null?"—":result.eligible_count+" 只")}${metric("复核状态",status)}</div>
      ${result?`<small>缺项或时段不符 ${result.gap_count}　·　风险拦截 ${result.blocked_count}　·　行情过期 ${result.stale_count}　·　范围外 ${result.scope_count}</small>`:""}
      <h4>模型最终输出</h4>
      <div class="pk-box"><small>${esc(result?.at||d.run.at||"尚未执行")} ${pick&&result?.style?"· "+esc(defaults[result.style]):""}</small>
        ${model?`<p>${esc(result.conclusion)}</p>${pick?`<b>模型推荐</b><div class="pk-flex">${codes.length?codes.map(k=>stock(candidates.find(x=>x.code===k)||{name:k,code:k})).join(""):"模型未推荐标的"}</div>`:""}${list(result.risks||[])}`:
        `<p>${esc(old?(d.run.at?"旧记录未保存逐条模型输出。":"等待首次执行。"):result.reason||"本轮没有模型输出")}</p>`}
        ${result?.model_inputs?.length?`<small>送审代码　${esc(result.model_inputs.join("、"))}</small>`:""}</div>
      <div class="pk-between"><h4>${pick?"规则候选":"分析样本"}　${old?"历史样本 "+candidates.length+" 只":"展示 "+candidates.length+" 只"}</h4>${current&&hitRows.length?btn("查看全部命中",`data-hit="${p.key}"`):""}</div>
      ${!model&&result?.conclusion&&result.conclusion!==result.reason?`<p>${esc(result.conclusion)}</p>`:""}
      ${candidates.map(x=>`<div class="pk-sample">${stock(x)}<span>${esc(x.basis)}</span><b>${esc(x.score)} 分</b></div>`).join("")||empty("没有可展示的样本")}
      ${!model&&result?.risks?.length?help("规则风险",list(result.risks)):""}`;
  }


  function trace(el,d){
    const rows=d.timeline||[];
    el.innerHTML=header("信号与复盘","按证券和报价时间去重。信号后涨跌未扣交易费。",btn("模拟开仓设置",'data-setting="paper"')+btn("模拟策略对比",'data-pmain="compare"'))+
      `<div class="pk-metrics">${metric("今日模拟开仓",d.used+" 笔")}${metric("每日上限",d.limit?d.limit+" 笔":"不限")}${metric("已记录买点",rows.length+" 个")}</div>`+
      (rows.map(x=>`<article class="pk-log"><div>${stock(x)}<small>${esc(x.at)}</small></div><div><small>信号价</small><b>${yen(x.price)}</b></div><div><small>主模拟盘核对</small>${esc(x.why)}</div><div><b>${pct(x.change)}</b><small>${esc(x.mark)}</small></div></article>`).join("")||empty("暂未捕获盘中买点",go("回选股池","pool")));
  }
  function books(el,d){
    const b=d.books,items=Object.entries(b.books||{}),chosen=b.books?.[book]||items[0]?.[1];
    let body=empty("暂无对照记录，完成一次选股后再查看。",go("查看选股池","pool"));
    if(chosen){
      const any=items.some(([,v])=>v.count>0);
      body=`<div class="pk-notice">${any?"各策略独立记账，点选一行查看成交与持仓。":"所有对照账户均无成交，暂时无法比较策略表现。"}　每组本金 ${yen(b.initial)}，与主模拟盘分开。</div>
        <div class="pk-book pk-rank-head"><span>对照策略</span><span>累计收益</span><span>账户净值</span><span>累计成交</span><span>最近一轮</span></div>
        ${items.map(([k,x])=>`<button class="pk-book" data-book="${k}" aria-pressed="${x===chosen}"><b>${esc(x.label)}</b>
          <span>${x.count?pct(x.ret):"暂无样本"}</span><span>${yen(x.value)}</span><span>${x.count} 笔</span>
          <span>${esc(x.last?.legacy?"旧记录":x.last?x.last.filled+" 笔":b.simulated?"已检查":"仅估值")}</span></button>`).join("")}
        <div class="pk-box"><h3>${esc(chosen.label)}</h3>
        <p>${esc(chosen.last?.reason||"旧记录未保存本轮成交原因。")}</p>
        <div class="pk-metrics">${metric("剩余现金",yen(chosen.cash))}${metric("累计费用",yen(chosen.fees))}${metric("当前持仓",Object.keys(chosen.positions).length+" 只")}</div>
        ${list(Object.values(chosen.positions).map(x=>x.name+" · "+x.qty+" 股"))}
        ${chosen.missing?.length?badge("沿用旧估值 "+chosen.missing.join("、"),"warn"):""}
        <h4>最近成交</h4>
        ${chosen.orders.map(x=>`<div class="pk-log"><span>${esc(x.at)}</span>${stock(x)}<b>${x.side==="BUY"?"买入":"卖出"} ${x.qty} 股</b><span>${yen(x.price)} · 费用 ${yen(x.fee)}</span></div>`).join("")||"<small>还没有成交记录。</small>"}</div>
        ${help("对照账户如何运行",list(["模拟托管开启后，交易时段的定时筛选才能撮合。手动运行只更新估值。","防守期只考虑防守型 ETF。早盘、午后、14:30 起分别使用当期总仓上限的 55%、80%、100%。","单只最多占净值的 25%。隔日可卖，止损或卖出信号触发复核。"]))}`;
    }
    el.innerHTML=header("模拟策略对比",b.at?"最近估值 "+b.at:"等待首次估值",btn("主模拟盘",'data-pmain="automation"')+btn("历史收益对比",'data-pmain="compare"'))+body;
  }

  const show={pool,library,picks:loadPicks,trace,books};
  function readable(e){
    const msg=String(e?.message||"");
    return msg.length<120&&/[\u4e00-\u9fa5]/.test(msg)&&!/[<>]/.test(msg)?msg:"暂时无法连接本机服务，请稍后重试。";
  }
  async function request(){
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),10000);
    try{
      const resp=await fetch("/api/selection",{signal:controller.signal,cache:"no-store"});
      if(!resp.ok)throw Error();
      const d=await resp.json();
      if(!d.ok||!d.run||!d.config||!Array.isArray(d.groups))throw Error();
      return d;
    }finally{clearTimeout(timeout)}
  }
  window.selectionOpen=async k=>{
    if(!Object.hasOwn(show,k))return;
    const id=++revision,el=$("rtab-"+k);
    clearTimeout(timer);
    if(k==="picks"){
      el.innerHTML=empty("正在读取股票推荐记录…");
      await loadPicks(el);
      return;
    }
    const active=()=>id===revision&&el.classList.contains("active")&&state.activeTab==="recommend";
    if(!el.innerHTML)el.innerHTML=empty("正在读取本机选股记录…");
    let result;
    for(let attempt=0;attempt<2&&!result;attempt++){
      try{result=await request()}catch{
        if(!attempt)await new Promise(resolve=>setTimeout(resolve,650));
      }
      if(!active())return;
    }
    if(k==="library"&&result&&Array.isArray(result.prompt_jobs)){
      try{
        const list=await apiGet("/api/selection/prompt-texts");
        if(!active())return;
        texts=list.original_prompts||[];dedupInfo=list.dedup_summary||null;textError="";
      }catch(e){
        if(!active())return;
        texts=[];dedupInfo=null;textError="未能读取本机提示词库，请重新读取。";
      }
      requestUncertain=false;
    }
    offline=!result;
    if(result){
      if(!draft||JSON.stringify(draft)===JSON.stringify(latest?.config))draft=null;
      latest=result;
    }
    try{
      if(latest)show[k](el,latest);else el.replaceChildren();
      if(offline){
        el.insertAdjacentHTML("afterbegin",`<div class="pk-notice pk-between" role="alert"><div><b>选股记录连接中断</b><small>${latest?"保留上次读取结果，重新连接后再操作。":"请确认本机服务正在运行，再重新读取。"}</small></div>${btn("重新读取","data-reload")}</div>`);
      }else if(latest.running&&k==="pool"){
        timer=setTimeout(()=>{if(active())window.selectionOpen(k)},2700);
      }
    }catch{
      el.innerHTML=empty("这批选股记录格式不完整，请重新读取。",btn("重新读取","data-reload"));
    }
  };
  async function save(path,data){
    if(offline&&path.startsWith("/api/selection"))throw Error("请先重新读取选股记录");
    const r=await apiPost(path,data);
    if(!r.ok)throw Error(r.error||"保存失败");
    return r;
  }
  $("poolSettings").onclick=()=>{$("btnCloseConfig").click();printer="timer";switchTab("recommend","library")};
  $("saveOpenLimit").onclick=async()=>{
    const i=$("atMaxDailyBuys");
    if(!i.reportValidity())return;
    try{
      await save("/api/risk/config",{auto_max_daily_buys:i.valueAsNumber});
      $("openingHint").textContent="每日模拟开仓 · "+(i.valueAsNumber?i.value+" 笔":"不限");
      if(state.activeTab==="recommend"&&$("rtab-trace").classList.contains("active"))window.selectionOpen("trace");
      showToast("全局模拟开仓上限已保存","ok");
    }catch(e){showToast(readable(e),"err")}
  };
  $("tab-recommend").addEventListener("click",async e=>{
    const b=e.target.closest(".picks button");
    if(!b)return;
    const z=b.dataset,el=b.closest(".picks"),k=el.id.slice(5);
    const rerender=()=>{
      const warning=el.querySelector('[role=alert]');
      show[k](el,latest);
      if(warning)el.prepend(warning);
    };
    try{
      if("reload" in z)return window.selectionOpen(k);
      if("picksReload" in z)return loadPicks(el);
      if("picksClear" in z){picksFilter={prompt_key:"",category:"",code:""};return loadPicks(el)}
      if(z.delPick){
        b.disabled=true;
        try{
          const r=await apiDelete("/api/selection/prompt-picks/"+encodeURIComponent(z.delPick));
          if(r.ok){showToast("已删除该条推荐记录","ok");await loadPicks(el)}
          else throw Error(r.error||"删除失败");
        }catch(err){b.disabled=false;showToast(readable(err),"err")}
        return;
      }
      if(z.textKind){query.kind=z.textKind;query.style="";return rerender()}
      if("textClear" in z){Object.assign(query,{kind:"all",category:"",style:"",text:"",key:"",hideNearDup:false});return rerender()}
      if(z.viewFull){return openDetailModal(z.viewFull)}
      if(z.copyKey){const p=findPromptByKey(z.copyKey);if(p)copyText(p.guide);return}
      if(z.execPrompt){return openRunModal(z.execPrompt)}
      if(z.original){return openDetailModal(z.original)}
      if(z.jobPreview){
        b.disabled=true;
        try{
          const {preview:v}=await apiGet("/api/selection/prompt-preview?id="+encodeURIComponent(z.jobPreview));
          b.parentElement.innerHTML=`<div class="pk-bodytext">${esc(v.guide)}</div>${raw("本次模型约束",v.system)}${raw("本次实际输入",v.inputs)}`;
        }finally{b.disabled=false}
        return;
      }
      if(z.runTab){printer=z.runTab;return switchTab("recommend","library")}
      if("toTimer" in z){printer="timer";return switchTab("recommend","library")}
      if(z.pnav)return switchTab("recommend",z.pnav);
      if(z.pmain)return switchTab("holdings",z.pmain);
      if(z.pcode){state.currentCode=z.pcode;return switchTab("chart")}
      if(z.book){book=z.book;return rerender()}
      if(z.toPrompt){
        selectedPrompt=z.toPrompt;printer=promptList(latest).find(p=>p.key===selectedPrompt)?.kind||"pick";
        return switchTab("recommend","library");
      }
      if(z.hit){reset();filter.source=z.hit;return switchTab("recommend","pool")}
      if(z.page){printer=z.page;return rerender()}
      if(z.prompt){selectedPrompt=z.prompt;return rerender()}
      if(z.log){historyAt=z.log;return rerender()}
      if("removeTime" in z){draft.times.splice(+z.removeTime,1);return rerender()}
      if("addTime" in z){draft.times.push("");rerender();el.querySelectorAll("[data-when]")[draft.times.length-1].focus();return}
      if("prun" in z){
        b.disabled=true;
        await save("/api/selection/run",{});
        if(el.classList.contains("active"))await window.selectionOpen(k);
      }
      if("psave" in z){
        if(draft.synthesis_enabled&&!draft.groups.some(k=>legacyStyles[k]))throw Error("综合研判至少需要启用一条选股提示词");
        if(!draft.groups.length)throw Error("请至少启用一条提示词");
        if(draft.times.some(t=>!t)||new Set(draft.times).size!==draft.times.length)throw Error("请填完整运行时间，避免重复");
        b.disabled=true;
        await save("/api/selection/settings",draft);
        draft=null;showToast("设置已保存，下一轮生效","ok");
        if(el.classList.contains("active"))await window.selectionOpen(k);
      }
    }catch(err){
      b.disabled=false;
      showToast(readable(err),"err");
      if(k==="library")el.querySelector(".pk-save-state").textContent=readable(err);
    }
  });
})();
