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
  const filter={style:"all",asset:"all",signal:"all",source:"",query:"",sort:"",asc:false,affordableOnly:false};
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
    const toolbar=btn("刷新列表","data-reload")+go("AI 选股","library")+go("问句选股","nl_screen")+btn("📈 组合回测","data-pool-backtest")+btn("🚀 送入一键投研","data-pool-pipeline")+btn("🚀 复核并派发计划","data-pool-dispatch")+btn(d.running?"正在筛选…":"立即筛选",d.running||d.stopped||offline?"disabled":"data-prun",true);
    el.innerHTML=header("统一选股池",info,toolbar)+(message?`<div class="pk-notice">${esc(message)}</div>`:"")+'<div id="pickBoard"></div>';
    const board=$("pickBoard");
    const prunedChip=Number(d.pruned_count||0)>0?`<span class="pk-pruned-chip" title="已从选股池与推荐记录移除">🗑 已丢弃 ${d.pruned_count} 只 <button type="button" class="pk-link" data-restore-pruned>恢复</button></span>`:"";
    if(!rows.length){board.innerHTML=empty(d.running?"正在采集行情，完成后会自动显示":"还没有选股结果。可立即筛选或等待下次定时任务。",prunedChip);return}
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
    const cap=Number(d.cash||d.budget||0);
    board.innerHTML=`<div class="pk-tabs" aria-label="按策略风格查看">${Object.entries({all:"全部",...defaults,ai:"AI 综合研判"}).filter(([k])=>k==="all"||k==="ai"||filter.style===k||scope(k).length>0).map(([k,t])=>choice("style",k,`${t} <span>${scope(k).length}</span>`,filter.style===k)).join("")}</div>
      ${ai?summary+scoringGuide(s?.prompt||d.synthesis_prompt,!!s?.batches):""}
      <div class="pk-tools"><div class="pk-switch">${Object.entries({all:"全部",stock:"A 股",etf:"ETF"}).map(([k,t])=>choice("asset",k,t,filter.asset===k)).join("")}</div>
      <select id="pickGroup" aria-label="按来源策略筛选">${options({"":"全部来源策略",...names},filter.source)}</select>
      <select id="pickSignal" aria-label="按买点筛选">${options({all:"全部判断",...Object.fromEntries(Object.entries(verdicts).map(([k,v])=>["ai-"+k,"AI · "+v])),unrated:"AI 未评分",buy:"规则买点",watch:"规则观察",blocked:"暂不买入",sell:"卖出提示"},filter.signal)}</select>
      ${cap>0?`<label class="pk-near-toggle"><input id="pickAffordable" type="checkbox" ${filter.affordableOnly?"checked":""}> 只看买得起 (≤ ¥${Math.floor(cap).toLocaleString()})</label>`:""}
      <input id="pickQuery" type="search" aria-label="在池中搜索" placeholder="代码或名称" value="${esc(filter.query)}">
      <span id="pickTotal" aria-live="polite"></span>${prunedChip}${btn("重置","data-clear")}</div>
      <div id="pickResult"></div><small>${ai?"评分只代表快照时的模型观点，不代表胜率。":"同一只证券可符合多种风格。"} 规则信号与模型判断分开记录。${r.mode==="defense"?"当前防守，双池模拟只考虑防守型 ETF。":""}</small>`;
    function render(){
      const q=filter.query.trim().toLowerCase();
      const found=scope(filter.style).filter(x=>{
        const v=opinions.get(x.code);
        return (filter.asset==="all"||x.etf===(filter.asset==="etf"))
        &&(!filter.source||(filter.source==="custom"?x.custom?.length:x.hits[filter.source]))
        &&(!filter.affordableOnly||cap<=0||(Number(x.lot||0)>0&&Number(x.lot)<=cap))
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
          const aiBadge=(x.ai_picks&&x.ai_picks.length)?` <span class="pk-ai-conv" title="${esc(x.ai_picks.map(p=>p.prompt_label).join('、'))}">AI推荐×${x.ai_picks.length}</span>`:"";
          return `<tr><td><button class="pk-link" data-pcode="${esc(x.code)}">${esc(x.name)}</button>${aiBadge}<small>${esc(x.code)}　${yen(x.price)}</small></td>
            <td>${esc(filter.source==="custom"?"自定义规则":names[key]||"原策略")}${extra>0?` <small class="pk-extra">+${extra}</small>`:""}<small>${esc(category)}</small></td>
            <td>${esc(x.score)}</td><td>${signal(x)}</td>${withAI?`<td><b>${esc(v?.score)}</b>${v?bar(v.score,"AI 评分"):""}</td><td>${decision(v)}</td>`:""}
            <td class="pk-why">${esc(ai?v?.reason||(s?.status==="disabled"?"—":missing.get(x.code)||"—"):filter.source==="custom"?x.custom.join("、"):x.hits[key]||x.reason)}</td>
            <td><button class="pk-link" data-inspect="${esc(x.code)}" aria-expanded="false" aria-label="查看${esc(x.name)}详情">展开</button></td></tr>`
        }).join("")}</tbody></table></div>`;
    }
    $("pickQuery").oninput=e=>{filter.query=e.target.value;render()};
    const affEl=$("pickAffordable");
    if(affEl)affEl.onchange=e=>{filter.affordableOnly=e.target.checked;render()};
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
  function reset(){Object.assign(filter,{asset:"all",style:"all",source:"",query:"",signal:"all",sort:"",asc:false,affordableOnly:false})}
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
  // 单次研究使用独立工作室引擎（全市场 / 指定个股），不修改定时配置与模拟账本。
  let texts=[],customTexts=[],studioJobs=[],dedupInfo=null,textError="",manualSeq=0,jobTimer,submitting=false,requestUncertain=false;
  let picksData=null,picksFilter={prompt_key:"",category:"",code:""};
  let analysesData=null,analysesFilter={prompt_key:"",category:"",q:""};
  let batchTimer=null,marketSlotInfo=null;
  let modalState=null,modalTimer=null,modalEl=null,modalTickTimer=null;
  const query={kind:"all",category:"",style:"",text:"",key:"",hideNearDup:false,viewMode:"cards"};
  const jobLabel={ok:"已完成",partial:"部分完成",failed:"执行失败",running:"执行中"};
  const STD_CATS=["价值与财务","中线趋势","回踩与低吸","短线突破","早盘量价","资金与筹码","板块主线","政策与事件","缠论与形态","ETF 与跨境风险","大盘与复盘","多维综合"];
  const allPrompts=()=>[...customTexts,...texts];
  const promptTitle=p=>p.type_label||(p.kind==="analysis"?"分析":p.kind==="synthesis"?"综合研判":"选股 · "+(defaults[p.style]||"综合"));
  const plainSnippet=(s,max=108)=>{const t=String(s||"").replace(/\s+/g," ").replace(/^#+\s*/,"").trim();return t.length>max?t.slice(0,max)+"…":t};
  const scopeLabel=p=>p.scope_label||(p.requires_symbol?"需指定个股":p.kind==="pick"?"全市场选股":"全市场研判");
  const raw=(title,value)=>help(title,`<pre class="pk-raw">${esc(typeof value==="string"?value:JSON.stringify(value,null,2))}</pre>`);
  function renderMd(md){
    const lines=String(md||"").replace(/\r\n/g,"\n").split("\n");
    const fmt=s=>esc(s).replace(/\*\*([^*]+)\*\*/g,"<strong>$1</strong>").replace(/`([^`]+)`/g,"<code>$1</code>");
    const isRow=s=>/^\|.*\|$/.test(s.trim());
    const isSep=s=>/^\|[\s:|\-]+\|$/.test(s.trim())&&s.includes("-");
    const cells=s=>s.trim().replace(/^\|/,"").replace(/\|$/,"").split("|").map(c=>c.trim());
    let html="",inList=false;
    const closeList=()=>{if(inList){html+="</ul>";inList=false}};
    for(let i=0;i<lines.length;i++){
      const line=lines[i].trim();
      if(!line){closeList();continue}
      if(isRow(line)&&i+1<lines.length&&isSep(lines[i+1])){
        closeList();
        const ths=cells(line).map(c=>`<th>${fmt(c)}</th>`).join("");
        i+=2;
        const trs=[];
        while(i<lines.length&&isRow(lines[i])){
          trs.push(`<tr>${cells(lines[i]).map(c=>`<td>${fmt(c)}</td>`).join("")}</tr>`);
          i++;
        }
        i--;
        html+=`<div class="pk-md-table-wrap"><table class="pk-md-table"><thead><tr>${ths}</tr></thead><tbody>${trs.join("")}</tbody></table></div>`;
        continue;
      }
      if(/^---+$/.test(line)){closeList();html+="<hr>";continue}
      if(line.startsWith(">")){
        closeList();
        const bq=[];
        while(i<lines.length&&lines[i].trim().startsWith(">")){
          bq.push(fmt(lines[i].trim().replace(/^>\s?/,"")));
          i++;
        }
        i--;
        html+=`<blockquote>${bq.join("<br>")}</blockquote>`;
        continue;
      }
      const h=line.match(/^(#{1,4})\s+(.*)$/);
      if(h){closeList();const lv=Math.min(4,Math.max(2,h[1].length+1));html+=`<h${lv}>${fmt(h[2])}</h${lv}>`;continue}
      const li=line.match(/^[-*•]\s+(.*)$/)||line.match(/^\d+[.)、]\s+(.*)$/);
      if(li){if(!inList){html+="<ul>";inList=true}html+=`<li>${fmt(li[1])}</li>`;continue}
      closeList();
      html+=`<p>${fmt(line)}</p>`;
    }
    closeList();
    return `<div class="pk-md">${html}</div>`;
  }
  function defaultSteps(p){
    return [
      {id:"validate",title:"校验提示词与执行模式",status:"running",detail:p?.requires_symbol?"等待指定分析标的…":p?.kind==="pick"?"准备执行全市场选股…":"准备执行全市场研判…"},
      {id:"collect",title:"采集实时行情与情报数据",status:"pending",detail:"等待开始采集"},
      {id:"llm",title:"调用大模型深度分析",status:"pending",detail:"等待数据就绪"},
      {id:"archive",title:"解析报告并归档结果",status:"pending",detail:p?.kind==="pick"?"选股结果将自动写入「AI推荐记录」":"完成后展示完整分析报告"}
    ];
  }
  function renderSteps(steps){
    const ico={done:"✓",running:"◌",failed:"✕",pending:"•"};
    return `<ol class="pk-stepper">${(steps||[]).map(s=>`<li class="pk-step is-${esc(s.status||"pending")}"><span class="pk-step-dot" aria-hidden="true">${ico[s.status]||"•"}</span><div class="pk-step-body"><b>${esc(s.title)}</b><small>${esc(s.detail||"")}</small></div></li>`).join("")}</ol>`;
  }
  function quickSymbolList(){
    const base=[{code:"000831",name:"中国稀土"},{code:"600519",name:"贵州茅台"},{code:"510300",name:"沪深300ETF"},{code:"000001",name:"平安银行"}];
    const wl=(state.watchlist||[]).slice(0,5).map(w=>({code:w.code,name:w.name||w.code}));
    const seen=new Set(),out=[];
    for(const x of [...wl,...base]){if(x.code&&!seen.has(x.code)){seen.add(x.code);out.push(x)}}
    return out.slice(0,6);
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
      else if("modalCopy" in z&&modalState?.prompt)copyText(modalState.prompt.guide);
      else if("modalExec" in z&&modalState?.prompt)openRunModal(modalState.prompt.key);
      else if("modalRetry" in z&&modalState?.prompt)openRunModal(modalState.prompt.key,modalState.symbol||"");
      else if("modalGotoPicks" in z){closePromptModal();switchTab("recommend","picks")}
      else if("modalGotoAnalyses" in z){closePromptModal();switchTab("recommend","analyses")}
      else if("modalGotoPlan" in z){closePromptModal();switchTab("plan","execute")}
      else if("modalGotoPaper" in z){closePromptModal();switchTab("holdings","paper")}
      else if("modalDispatchNow" in z){triggerPoolDispatch()}
      else if("batchStart" in z){startBatchPick()}
      else if("batchSmart" in z&&modalState?.mode==="batch_pick"){
        const cands=allPrompts().filter(p=>p.scope==="market_pick");
        modalState.batchMode="smart_time";
        modalState.batchKeys=cands.filter(p=>isSlotEligible(p)).map(p=>p.key);
        renderSpecialModal();
      }else if("batchAll" in z&&modalState?.mode==="batch_pick"){
        const cands=allPrompts().filter(p=>p.scope==="market_pick");
        modalState.batchMode="all";
        modalState.batchKeys=cands.map(p=>p.key);
        renderSpecialModal();
      }else if("batchClear" in z&&modalState?.mode==="batch_pick"){
        modalState.batchKeys=[];
        renderSpecialModal();
      }
      else if(z.pickSym&&modalState?.mode==="pick_symbol"){
        const inp=host.querySelector("#pkSymInput");
        if(inp)inp.value=z.pickSym;
        startStudioRun(modalState.prompt.key,z.pickSym);
      }else if("symSubmit" in z&&modalState?.mode==="pick_symbol"){
        const inp=host.querySelector("#pkSymInput");
        const val=(inp?.value||"").trim();
        if(!val){showToast("请先输入 6 位代码或股票名称","warn");inp?.focus();return}
        startStudioRun(modalState.prompt.key,val);
      }else if(z.editKind&&modalState?.mode==="editor"){
        modalState.draft.kind=z.editKind;
        if(z.editKind==="pick"&&!modalState.draft.style)modalState.draft.style="balanced";
        renderModal();
      }else if("editorSave" in z&&modalState?.mode==="editor"){
        submitCustomPrompt(b);
      }else if(z.modelTab!==undefined&&modalState){modalState.activeModelIdx=Number(z.modelTab)||0;modalState.userPickedTab=true;renderModal()}
      else if(z.pcode){closePromptModal();state.currentCode=z.pcode;switchTab("chart")}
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
    const {mode,prompt:p,steps,job,error,elapsedSec}=modalState;
    host.hidden=false;
    if(mode==="editor"){
      const d=modalState.draft;
      const isEdit=Boolean(d.key);
      host.innerHTML=`<div class="pk-modal" role="dialog" aria-modal="true" aria-label="${isEdit?"编辑提示词":"新建自定义提示词"}">
        <header class="pk-modal-head"><div><div class="pk-flex">${badge("自定义提示词","custom")}</div><h3>${isEdit?"编辑提示词":"新建自定义提示词"}</h3><small>保存后可随时一键执行；若选股类型，推荐标的将自动归档至「AI推荐记录」。</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">
          <div class="pk-form-grid">
            <label class="pk-field pk-span2"><span>提示词名称 *</span><input id="pkEdLabel" type="text" maxlength="60" placeholder="例如：高股息低回撤精选" value="${esc(d.label)}"></label>
            <div class="pk-field"><span>类型 *</span><div class="pk-switch"><button type="button" data-edit-kind="pick" aria-pressed="${d.kind==="pick"}">🎯 选股</button><button type="button" data-edit-kind="analysis" aria-pressed="${d.kind==="analysis"}">🔍 分析</button></div></div>
            <label class="pk-field"><span>所属类别 *</span><input id="pkEdCat" list="pkCatOptions" maxlength="24" placeholder="选择或自填类别" value="${esc(d.category)}"><datalist id="pkCatOptions">${STD_CATS.map(c=>`<option value="${esc(c)}">`).join("")}</datalist></label>
            ${d.kind==="pick"?`<label class="pk-field"><span>选股风格</span><select id="pkEdStyle">${options(defaults,d.style||"balanced")}</select></label>`:`<div class="pk-field"><span>分析对象</span><label class="pk-inline-chk"><input id="pkEdReqSym" type="checkbox" ${d.requires_symbol?"checked":""}> 需用户指定单只股票代码</label></div>`}
            <label class="pk-field ${d.kind==="pick"?"":"pk-span2"}"><span>提示词作用（一句话说明）</span><input id="pkEdPurpose" type="text" maxlength="140" placeholder="例如：结合估值、股息率和趋势筛选稳健高股息标的" value="${esc(d.purpose)}"></label>
            <label class="pk-field pk-span2"><span>提示词正文 * <small id="pkEdCount">${(d.guide||"").length} 字符</small></span><textarea id="pkEdGuide" rows="8" placeholder="填写完整的选股或分析指令……">${esc(d.guide)}</textarea></label>
          </div>
          ${error?`<div class="pk-risk">${esc(error)}</div>`:""}
        </div>
        <footer class="pk-modal-foot"><button type="button" class="pk-btn" data-modal-close>取消</button><button type="button" class="pk-btn pk-primary" data-editor-save>${isEdit?"保存修改":"保存并添加"}</button></footer>
      </div>`;
      const sync=(id,k)=>{const n=host.querySelector("#"+id);if(n)n.oninput=()=>{d[k]=n.type==="checkbox"?n.checked:n.value;if(id==="pkEdGuide"){const c=host.querySelector("#pkEdCount");if(c)c.textContent=d.guide.length+" 字符"}}};
      sync("pkEdLabel","label");sync("pkEdCat","category");sync("pkEdStyle","style");sync("pkEdReqSym","requires_symbol");sync("pkEdPurpose","purpose");sync("pkEdGuide","guide");
      return;
    }
    if(mode==="detail"){
      host.innerHTML=`<div class="pk-modal" role="dialog" aria-modal="true" aria-label="${esc(p.label)}">
        <header class="pk-modal-head"><div><div class="pk-flex"><span class="pk-type-badge ${p.kind==="pick"?"is-pick":"is-analysis"}">${esc(promptTitle(p))}</span><span class="pk-cat-chip">${esc(p.category||"综合")}</span><span class="pk-scope-chip">${esc(scopeLabel(p))}</span>${p.is_custom?`<span class="pk-custom-chip">✨ 自定义</span>`:""}</div><h3>${esc(p.label)}</h3><small>${esc(p.purpose||"")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">
          <div class="pk-between"><b>完整提示词正文</b><small>${(p.guide||"").length.toLocaleString()} 字符</small></div>
          <pre class="pk-modal-pre">${esc(p.guide||"")}</pre>
        </div>
        <footer class="pk-modal-foot"><button type="button" class="pk-btn" data-modal-copy>复制全文</button><button type="button" class="pk-btn" data-modal-close>关闭</button><button type="button" class="pk-btn pk-primary" data-modal-exec>▶ 立即执行</button></footer>
      </div>`;
      return;
    }
    if(mode==="pick_symbol"){
      const chips=quickSymbolList();
      host.innerHTML=`<div class="pk-modal" role="dialog" aria-modal="true" aria-label="选择要分析的股票标的">
        <header class="pk-modal-head"><div><div class="pk-flex"><span class="pk-type-badge is-analysis">${esc(promptTitle(p))}</span><span class="pk-cat-chip">${esc(p.category||"个股分析")}</span><span class="pk-scope-chip">需指定个股</span></div><h3>${esc(p.label)}</h3><small>${esc(p.purpose||"")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">
          <div class="pk-sym-picker">
            <b>请输入要分析的股票标的</b>
            <small>系统将自动拉取该股最新 K 线技术指标、缠论结构、估值财务、官方公告、券商研报与新闻，再交给大模型按此提示词深度剖析。</small>
            <div class="pk-sym-row"><input id="pkSymInput" type="text" placeholder="输入 6 位代码或股票名称，如 000831、贵州茅台" value="${esc(modalState.symbol||state.currentCode||"")}"><button type="button" class="pk-btn pk-primary" data-sym-submit>▶ 开始分析</button></div>
            <div class="pk-sym-chips"><small>快捷选择：</small>${chips.map(c=>`<button type="button" class="pk-cat-pill" data-pick-sym="${esc(c.code)}">${esc(c.name)} <span>${esc(c.code)}</span></button>`).join("")}</div>
          </div>
          ${error?`<div class="pk-risk">${esc(error)}</div>`:""}
        </div>
        <footer class="pk-modal-foot"><button type="button" class="pk-btn" data-modal-close>取消</button></footer>
      </div>`;
      const inp=host.querySelector("#pkSymInput");
      if(inp){inp.focus();inp.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();const val=inp.value.trim();if(val)startStudioRun(p.key,val)}}}
      return;
    }
    const recs=Array.isArray(job?.picks)?job.picks:[];
    const mResults=Array.isArray(job?.model_results)?job.model_results:[];
    const xv=job?.cross_validation||null;
    const savedN=Number(job?.saved_picks_count||0);
    const running=job?.status==="running"||steps.some(s=>s.status==="running");
    let resultHtml="";
    if(mResults.length>0&&(running||mResults.length>=2)){
      const sIco={done:"✓",ok:"✓",running:"◌",failed:"✕"};
      resultHtml+=`<div class="pk-model-status-bar">${mResults.map((r,i)=>`<span class="pk-mstat is-${esc(r.status||"running")}"><i aria-hidden="true">${sIco[r.status]||"◌"}</i><b>${esc(r.model_alias||r.model||"模型"+(i+1))}</b>${r.elapsed_sec?`<small>${Number(r.elapsed_sec).toFixed(1)}s</small>`:""}</span>`).join("")}</div>`;
    }
    if(error){
      resultHtml+=`<div class="pk-risk"><b>未能完成执行</b><p>${esc(error)}</p><div class="pk-flex"><button type="button" class="pk-btn pk-primary" data-modal-retry>重试</button></div></div>`;
    }else if(job&&job.status!=="running"){
      if(job.status==="failed"){
        resultHtml+=`<div class="pk-risk"><b>执行失败</b><p>${esc(job.reason||"未取得有效结果，请重试")}</p><div class="pk-flex"><button type="button" class="pk-btn pk-primary" data-modal-retry>重新执行</button></div></div>`;
      }else if(mResults.length>0){
        if(xv&&(mResults.length>=2||job.scope==="market_pick")){
          const badgeCls=xv.consensus_label==="全票共识"||xv.consensus_label==="高度一致"?"is-full":xv.consensus_label==="多模型共识"||xv.consensus_label==="多数一致"?"is-multi":"is-split";
          let xvBody="";
          if(job.scope==="market_pick"){
            if(xv.consensus_picks?.length){
              xvBody=`<div class="pk-xv-picks">${xv.consensus_picks.map(x=>{
                const vc=Number(x.vote_count||1),tot=Number(x.total_ok_models||1);
                const vCls=tot>=2&&vc===tot?"is-full":vc>=2?"is-multi":"is-single";
                const vTxt=tot>=2?(vc===tot?`🔥 ${vc}/${tot} 全票`:vc>=2?`✓ ${vc}/${tot} 共识`:`${vc}/${tot} 单模型`):"入选";
                return `<div class="pk-xv-pick-row"><div class="pk-xv-pick-main"><div class="pk-flex"><span class="pk-vote-pill ${vCls}">${vTxt}</span><b>${esc(x.name)}</b><span class="pk-char-cnt">${esc(x.code)}</span>${(x.supporters||[]).map(s=>`<span class="pk-scope-chip">${esc(s)}</span>`).join("")}</div><small>${esc(x.reason||"")}</small></div><button type="button" class="pk-btn" data-pcode="${esc(x.code)}">看图体检 ›</button></div>`;
              }).join("")}</div>`;
            }else{
              xvBody=`<div class="pk-xv-empty">未产出明确推荐标的</div>`;
            }
          }else if(xv.model_cards?.length){
            xvBody=`<div class="pk-xv-stances">${xv.model_cards.map((mc,idx)=>{
              const stCls=mc.stance==="偏多"?"is-bull":mc.stance==="偏空/回避"?"is-bear":mc.stance==="失败"?"is-fail":"is-wait";
              return `<button type="button" class="pk-stance-card ${Number(modalState.activeModelIdx)===idx?"is-active":""}" data-model-tab="${idx}"><div class="pk-between"><b>${esc(mc.model_alias)}</b><span class="pk-stance-pill ${stCls}">${esc(mc.stance)}</span></div><small>${esc(mc.excerpt||"")}</small></button>`;
            }).join("")}</div>`;
          }
          resultHtml+=`<section class="pk-xv-card"><div class="pk-xv-head"><div class="pk-flex"><b>🔀 多模型交叉验证</b><span class="pk-xv-badge ${badgeCls}">${esc(xv.consensus_label||"")}</span></div><span class="pk-char-cnt">${xv.ok_models} / ${xv.total_models} 完成</span></div><p class="pk-xv-sum">${esc(xv.summary||"")}</p>${xvBody}</section>`;
        }
        let activeIdx=Number(modalState.activeModelIdx||0);
        if(activeIdx<0||activeIdx>=mResults.length)activeIdx=0;
        if(mResults[activeIdx].status==="failed"){
          const firstOk=mResults.findIndex(r=>r.status==="ok");
          if(firstOk>=0&&!modalState.userPickedTab)activeIdx=firstOk;
        }
        modalState.activeModelIdx=activeIdx;
        const cur=mResults[activeIdx];
        const tabsHtml=`<div class="pk-model-tabs" role="tablist">${mResults.map((r,i)=>{
          const ico=r.status==="ok"?"✓":r.status==="failed"?"✕":"◌";
          return `<button type="button" class="pk-model-tab ${i===activeIdx?"is-active":""} is-${esc(r.status||"ok")}" data-model-tab="${i}" role="tab" aria-selected="${i===activeIdx}"><i>${ico}</i><span>${esc(r.model_alias||r.model||"模型"+(i+1))}</span>${r.status==="ok"?`<small>${r.char_count}字</small>`:""}</button>`;
        }).join("")}</div>`;
        let paneHtml="";
        if(cur.status==="failed"){
          paneHtml=`<div class="pk-risk"><b>${esc(cur.model_alias||"该模型")} 执行失败</b><p>${esc(cur.reason||"调用失败，可切换上方其他模型查看报告")}</p></div>`;
        }else{
          const mPicks=(job.scope==="market_pick"&&Array.isArray(cur.picks)&&cur.picks.length)?`<div class="pk-rec-banner"><b>该模型入选 ${cur.picks.length} 只</b><div class="pk-rec-chips">${cur.picks.map(x=>`<button type="button" class="pk-rec-chip" data-pcode="${esc(x.code)}"><b>${esc(x.name)}</b><span>${esc(x.code)}</span><small>看图 ›</small></button>`).join("")}</div></div>`:"";
          paneHtml=`${mPicks}<div class="pk-box pk-report-box">${renderMd(cur.report_markdown||"")}</div>`;
        }
        resultHtml+=`${mResults.length>=2?tabsHtml:""}${paneHtml}`;
      }else{
        const recHtml=job.scope==="market_pick"?(recs.length?`<div class="pk-rec-banner"><b>⭐ 全市场精选 ${recs.length} 只股票${savedN>0?" · 已自动写入「AI推荐记录」":""}</b><div class="pk-rec-chips">${recs.map(x=>`<button type="button" class="pk-rec-chip" data-pcode="${esc(x.code)}"><b>${esc(x.name)}</b><span>${esc(x.code)}</span><small>看图体检 ›</small></button>`).join("")}</div></div>`:`<div class="pk-notice">本轮全市场扫描未产出明确推荐标的。</div>`):"";
        resultHtml+=`${recHtml}<div class="pk-box pk-report-box">${renderMd(job.report_markdown||"")}</div>`;
      }
    }
    const statusBadge=running?badge("执行中 "+elapsedSec.toFixed(1)+"s",""):job?.status==="ok"?badge("已完成","good"):job?.status==="failed"?badge("失败","warn"):"";
    host.innerHTML=`<div class="pk-modal pk-modal-wide" role="dialog" aria-modal="true" aria-label="执行提示词：${esc(p.label)}">
      <header class="pk-modal-head"><div><div class="pk-flex"><span class="pk-type-badge ${p.kind==="pick"?"is-pick":"is-analysis"}">${esc(promptTitle(p))}</span><span class="pk-cat-chip">${esc(p.category||"综合")}</span><span class="pk-scope-chip">${esc(job?.target_code?job.target_name+" ("+job.target_code+")":scopeLabel(p))}</span>${statusBadge}</div><h3>${esc(p.label)}</h3><small>${esc(job?.data_summary||p.purpose||"")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
      <div class="pk-modal-body">
        ${renderSteps(steps)}
        ${resultHtml}
      </div>
      <footer class="pk-modal-foot">${job?.scope==="market_pick"&&savedN>0?`<button type="button" class="pk-btn pk-primary" data-modal-goto-picks>查看AI推荐记录 →</button><button type="button" class="pk-btn" data-modal-dispatch-now>🚀 汇聚复核并派发计划</button>`:""}${job?.scope!=="market_pick"&&job?.status==="ok"&&job?.analysis_record_id?`<button type="button" class="pk-btn pk-primary" data-modal-goto-analyses>查看分析记录 →</button>`:""}<button type="button" class="pk-btn" data-modal-close>${running?"后台继续运行并关闭":"关闭"}</button></footer>
    </div>`;
  }
  function isSlotEligible(p){
    const cur=marketSlotInfo?.slot||"anytime";
    const ps=p?.time_slot||"anytime";
    if(ps==="morning")return cur==="morning"||cur==="anytime";
    if(ps==="post_close")return cur==="post_close"||cur==="holiday"||cur==="anytime";
    if(ps==="tail")return cur==="tail"||cur==="anytime";
    if(ps==="intraday")return cur==="morning"||cur==="afternoon"||cur==="tail"||cur==="anytime";
    return true;
  }
  function renderSpecialModal(){
    const host=ensureModal();
    if(!host||!modalState)return false;
    const {mode,batch,dispatch,error}=modalState;
    if(mode==="batch_pick"){
      const candidates=allPrompts().filter(p=>p.scope==="market_pick");
      const selKeys=modalState.batchKeys||[];
      const bMode=modalState.batchMode||"smart_time";
      const running=batch?.status==="running";
      const slotHint=marketSlotInfo?.label?`当前北京时段：${marketSlotInfo.label}`:"按时段智能筛选";
      const skippedHtml=(batch?.skipped_prompts||[]).length?`<div class="pk-notice">🕒 按时段跳过 ${(batch.skipped_prompts||[]).length} 条：${(batch.skipped_prompts||[]).map(x=>esc(x.label)+"（"+esc(x.time_slot_label||"")+"）").join("、")}</div>`:"";
      const itemsHtml=batch?`${skippedHtml}<div class="pk-batch-list">${(batch.items||[]).map(it=>{
        const ico=it.status==="ok"?"✓":it.status==="failed"?"✕":"◌";
        return `<div class="pk-batch-item is-${esc(it.status)}"><span class="pk-step-dot">${ico}</span><div class="pk-batch-info"><b>${esc(it.label)}</b><small>${esc(it.summary||"")} ${it.elapsed_sec?`· ${it.elapsed_sec}s`:""}</small></div><span class="pk-cat-chip">${it.picks_count||0} 只</span></div>`;
      }).join("")}</div>${batch.all_picks?.length?`<div class="pk-rec-banner"><b>汇聚去重 ${batch.all_picks.length} 只推荐股票</b><div class="pk-rec-chips">${batch.all_picks.slice(0,16).map(x=>`<button type="button" class="pk-rec-chip" data-pcode="${esc(x.code)}"><b>${esc(x.name)}</b><span>${esc(x.code)}</span><small>${x.prompt_labels.length}策略</small></button>`).join("")}</div></div>`:""}`:
      `<div class="pk-batch-tools"><div class="pk-flex"><button type="button" class="pk-btn ${bMode==="smart_time"?"pk-primary":""}" data-batch-smart>🕒 按当前时段智能选</button><button type="button" class="pk-btn ${bMode==="all"?"pk-primary":""}" data-batch-all>☑️ 全选全部 (${candidates.length})</button><button type="button" class="pk-btn" data-batch-clear>清空</button></div><small>${esc(slotHint)} · 已选 ${selKeys.length} 条（无数量限制）</small></div>
      <div class="pk-batch-sel">${candidates.map(p=>{
        const ok=isSlotEligible(p);
        const sLbl=p.time_slot_label||"全时段";
        const dim=!ok&&bMode==="smart_time";
        return `<label class="pk-batch-chk ${dim?"is-outside":""}"><input type="checkbox" data-batch-key="${esc(p.key)}" ${selKeys.includes(p.key)?"checked":""}><span><b>${esc(p.label)}</b><small>${esc(p.category||"选股")} <em class="pk-slot-tag ${dim?"is-dim":""}">${esc(sLbl)}${dim?" · 时段外":""}</em></small></span></label>`;
      }).join("")}</div>`;
      host.hidden=false;
      host.innerHTML=`<div class="pk-modal pk-modal-wide" role="dialog" aria-modal="true" aria-label="一键 AI 选股">
        <header class="pk-modal-head"><div><div class="pk-flex"><span class="pk-type-badge is-pick">${bMode==="all"?"全量执行":"按时段智能"}</span>${batch?badge(running?"执行中":batch.status==="ok"?"已完成":"失败",running?"":batch.status==="ok"?"good":"warn"):""}</div><h3>⚡ 一键 AI 选股</h3><small>${esc(batch?.summary||"支持按当前北京时段智能筛选（下午跳过早盘、未收盘跳过盘后复盘），或一键勾选全部策略并发执行。")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">${itemsHtml}${error?`<div class="pk-risk">${esc(error)}</div>`:""}</div>
        <footer class="pk-modal-foot">${!batch?`<button type="button" class="pk-btn pk-primary" data-batch-start>▶ 开始一键执行 (${selKeys.length})</button>`:(batch.status==="ok"?`<button type="button" class="pk-btn" data-modal-goto-picks>查看推荐记录</button><button type="button" class="pk-btn pk-primary" data-modal-dispatch-now>🚀 复核并派发模拟盘/实盘计划</button>`:"")}<button type="button" class="pk-btn" data-modal-close>${running?"后台运行并关闭":"关闭"}</button></footer>
      </div>`;
      host.querySelectorAll("[data-batch-key]").forEach(chk=>{
        chk.onchange=()=>{
          const k=chk.dataset.batchKey;
          if(chk.checked){
            if(!modalState.batchKeys.includes(k))modalState.batchKeys.push(k);
          }else{
            modalState.batchKeys=modalState.batchKeys.filter(x=>x!==k);
          }
          const btn=host.querySelector("[data-batch-start]");
          if(btn)btn.textContent=`▶ 开始一键执行 (${modalState.batchKeys.length})`;
          const cnt=host.querySelector(".pk-batch-tools small");
          if(cnt)cnt.textContent=`${slotHint} · 已选 ${modalState.batchKeys.length} 条（无数量限制）`;
        };
      });
      return true;
    }
    if(mode==="dispatch"){
      const d=dispatch||{};
      const loading=!dispatch&&!error;
      host.hidden=false;
      host.innerHTML=`<div class="pk-modal pk-modal-wide" role="dialog" aria-modal="true" aria-label="统一选股池复核与派发">
        <header class="pk-modal-head"><div><div class="pk-flex"><span class="pk-type-badge is-pick">策略复核闭环</span>${d.ok?badge("已完成","good"):error?badge("失败","warn"):badge("复核中…","")}</div><h3>🚀 统一选股池复核 & 自动派发</h3><small>${esc(d.summary||"正在汇聚 AI 选股推荐与选股池候选，执行红绿灯/止损/预算复核并自动丢弃不适标的…")}</small></div><button type="button" class="pk-modal-x" data-modal-close aria-label="关闭">✕</button></header>
        <div class="pk-modal-body">${loading?`<div class="pk-empty">正在逐只复核行情、红绿灯与 1 手门槛…</div>`:error?`<div class="pk-risk">${esc(error)}</div>`:`
          <div class="pk-kpi-grid">${metric("汇聚候选",d.converged_count||0)}${metric("新增实盘计划",(d.added_plans||[]).length)}${metric("新增模拟买单",(d.added_paper_orders||[]).length)}${metric("已丢弃不适标的",d.pruned_count||0)}</div>
          ${(d.added_plans||[]).length?`<h4>✅ 已加入实盘交易计划（待人工核对）</h4><div class="pk-xv-picks">${d.added_plans.map(p=>`<div class="pk-xv-pick-row"><div class="pk-xv-pick-main"><b>${esc(p.name)}</b> <span class="pk-char-cnt">${esc(p.code)}</span> · 买区 ¥${p.buy_low}–¥${p.buy_high} · 止损 ¥${p.stop_loss} · 建议 ${p.qty} 股<small>${esc(p.source||"")}</small></div><button type="button" class="pk-btn" data-pcode="${esc(p.code)}">看图 ›</button></div>`).join("")}</div>`:""}
          ${(d.added_paper_orders||[]).length?`<h4>🤖 已加入模拟盘买入条件单</h4><div class="pk-xv-picks">${d.added_paper_orders.map(o=>`<div class="pk-xv-pick-row"><div class="pk-xv-pick-main"><b>${esc(o.name)}</b> <span class="pk-char-cnt">${esc(o.code)}</span> · 限价触发 ¥${o.trigger_price} · 止损 ¥${o.stop_loss} · ${o.qty} 股<small>${esc(o.source||"")}</small></div><button type="button" class="pk-btn" data-pcode="${esc(o.code)}">看图 ›</button></div>`).join("")}</div>`:""}
          ${(d.added_paper_sells||[]).length?`<h4>🛡 已为模拟盘持仓挂出止损/卖出单</h4><div class="pk-xv-picks">${d.added_paper_sells.map(o=>`<div class="pk-xv-pick-row"><div class="pk-xv-pick-main"><b>${esc(o.name)}</b> <span class="pk-char-cnt">${esc(o.code)}</span> · 触发 ¥${o.trigger_price} · ${o.qty} 股 · ${esc(o.reason||"")}</div><button type="button" class="pk-btn" data-pcode="${esc(o.code)}">看图 ›</button></div>`).join("")}</div>`:""}
          ${(d.existing_plans||[]).length||(d.existing_paper_orders||[]).length?`<div class="pk-notice">已有去重跳过：实盘计划 ${(d.existing_plans||[]).map(x=>x.name).join("、")||"无"} ｜ 模拟盘 ${(d.existing_paper_orders||[]).map(x=>x.name+"("+x.reason+")").join("、")||"无"}</div>`:""}
          ${(d.skipped||[]).length?`<h4>🗑 已丢弃未通过复核标的（${d.skipped.length} 只，可于选股池顶部恢复）</h4><div class="pk-skip-list">${d.skipped.map(s=>`<div class="pk-skip-row"><b>${esc(s.name)} ${esc(s.code)}</b><span>${esc(s.reason)}</span></div>`).join("")}</div>`:""}
        `}</div>
        <footer class="pk-modal-foot">${d.ok?`<button type="button" class="pk-btn" data-modal-goto-plan>去交易计划 →</button><button type="button" class="pk-btn pk-primary" data-modal-goto-paper>去模拟盘 →</button>`:""}<button type="button" class="pk-btn" data-modal-close>关闭</button></footer>
      </div>`;
      return true;
    }
    return false;
  }
  function openBatchPickModal(){
    clearTimeout(modalTimer);clearTimeout(batchTimer);clearInterval(modalTickTimer);
    const candidates=allPrompts().filter(p=>p.scope==="market_pick");
    const initKeys=candidates.filter(p=>isSlotEligible(p)).map(p=>p.key);
    modalState={mode:"batch_pick",batchMode:"smart_time",batchKeys:initKeys.length?initKeys:candidates.map(p=>p.key),batch:null,error:"",steps:[],job:null,elapsedSec:0};
    renderSpecialModal();
  }
  async function startBatchPick(){
    if(!modalState||modalState.mode!=="batch_pick")return;
    if(!modalState.batchKeys.length){showToast("请至少选择 1 条选股策略","warn");return}
    try{
      const r=await apiPost("/api/selection/studio-batch-run",{keys:modalState.batchKeys,mode:modalState.batchMode||"smart_time"});
      if(!r.ok)throw Error(r.error||"启动失败");
      modalState.batch=r.batch;
      renderSpecialModal();
      pollBatch(r.batch.id);
    }catch(e){
      modalState.error=readable(e);
      renderSpecialModal();
    }
  }
  function pollBatch(bid){
    clearTimeout(batchTimer);
    batchTimer=setTimeout(async()=>{
      if(!modalState||modalState.mode!=="batch_pick"||modalState.batch?.id!==bid)return;
      try{
        const r=await apiGet("/api/selection/studio-batch/"+encodeURIComponent(bid));
        if(r.ok&&r.batch){
          modalState.batch=r.batch;
          renderSpecialModal();
          if(r.batch.status==="running"){pollBatch(bid)}
          else{refreshPicksIfOpen();showToast(r.batch.summary||"一键 AI 选股完成","ok")}
        }
      }catch{pollBatch(bid)}
    },2000);
  }
  async function triggerPoolDispatch(){
    clearTimeout(modalTimer);clearTimeout(batchTimer);clearInterval(modalTickTimer);
    modalState={mode:"dispatch",dispatch:null,error:"",steps:[],job:null,elapsedSec:0};
    renderSpecialModal();
    try{
      const r=await apiPost("/api/selection/dispatch",{max_count:3,add_paper:true,add_real_plan:true});
      if(!r.ok)throw Error(r.error||"复核派发失败");
      modalState.dispatch=r;
      renderSpecialModal();
      refreshPicksIfOpen();
      const poolEl=$("rtab-pool");
      if(poolEl?.classList.contains("active")&&state.activeTab==="recommend")window.selectionOpen("pool");
      showToast(r.summary||"复核派发完成","ok");
    }catch(e){
      modalState.error=readable(e);
      renderSpecialModal();
    }
  }
  function openAnalysisRecordModal(rec){
    if(!rec)return;
    clearTimeout(modalTimer);clearTimeout(batchTimer);clearInterval(modalTickTimer);
    modalState={
      mode:"run",
      prompt:{key:rec.prompt_key,label:rec.prompt_label,kind:"analysis",category:rec.prompt_category,scope:rec.scope,scope_label:rec.target_code?"需指定个股":"全市场研判"},
      symbol:rec.target_code||"",
      steps:[{id:"done",title:"已归档的历史分析记录",status:"done",detail:`${rec.analyzed_at} · ${rec.model_summary}` }],
      job:{
        key:rec.prompt_key,label:rec.prompt_label,kind:"analysis",category:rec.prompt_category,scope:rec.scope,
        target_code:rec.target_code,target_name:rec.target_name,data_summary:rec.data_summary,
        status:"ok",report_markdown:rec.report_markdown,model_results:rec.model_results||[],
        cross_validation:rec.cross_validation||null,analysis_record_id:rec.id,saved_picks_count:0,picks:[],
      },
      error:"",elapsedSec:0,activeModelIdx:0,userPickedTab:false,
    };
    renderModal();
  }
  function findPromptByKey(key){
    if(key==="synthesis")return {key:"synthesis",kind:"analysis",label:"AI 综合研判",category:"多维综合",type_label:"分析",scope:"market_analysis",scope_label:"全市场研判",requires_symbol:false,purpose:"综合当前市场全景数据输出研判",guide:latest?.synthesis_prompt||""};
    return allPrompts().find(x=>x.key===key)||promptList(latest||{groups:[],config:{groups:[]}}).find(x=>x.key===key)||null;
  }
  function openDetailModal(key){
    const p=findPromptByKey(key);if(!p)return;
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    modalState={mode:"detail",prompt:p,steps:[],job:null,error:"",elapsedSec:0};
    renderModal();
  }
  function openEditorModal(key=""){
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    const ex=key?customTexts.find(x=>x.key===key):null;
    modalState={
      mode:"editor",
      prompt:ex||null,
      draft:ex?{key:ex.key,label:ex.label,kind:ex.kind,category:ex.category,style:ex.style||"balanced",purpose:ex.purpose||"",guide:ex.guide||"",requires_symbol:Boolean(ex.requires_symbol)}:{key:"",label:"",kind:"pick",category:"回踩与低吸",style:"pullback",purpose:"",guide:"",requires_symbol:false},
      error:"",steps:[],job:null,elapsedSec:0
    };
    renderModal();
  }
  async function submitCustomPrompt(btn){
    if(!modalState||modalState.mode!=="editor")return;
    const d=modalState.draft;
    if(!String(d.label||"").trim()){modalState.error="请填写提示词名称";renderModal();return}
    if(String(d.guide||"").trim().length<6){modalState.error="提示词正文至少填写 6 个字符";renderModal();return}
    if(btn)btn.disabled=true;
    try{
      const url=d.key?"/api/selection/custom-prompts/"+encodeURIComponent(d.key):"/api/selection/custom-prompts";
      const r=await apiPost(url,{
        label:d.label.trim(),kind:d.kind,category:(d.category||"多维综合").trim(),
        style:d.kind==="pick"?(d.style||"balanced"):"",purpose:(d.purpose||"").trim(),
        guide:d.guide.trim(),requires_symbol:d.kind==="analysis"?Boolean(d.requires_symbol):false
      });
      if(!r.ok)throw Error(r.error||"保存失败");
      if(d.key)customTexts=customTexts.map(x=>x.key===d.key?r.item:x);
      else customTexts=[r.item,...customTexts];
      closePromptModal();
      showToast(r.message||"已保存自定义提示词","ok");
      const libEl=$("rtab-library");
      if(libEl?.classList.contains("active")&&latest)library(libEl,latest);
    }catch(e){
      modalState.error=readable(e);
      renderModal();
    }finally{if(btn)btn.disabled=false}
  }
  function openRunModal(key,presetSymbol=""){
    const p=findPromptByKey(key);if(!p||submitting)return;
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    if(p.requires_symbol&&!presetSymbol){
      modalState={mode:"pick_symbol",prompt:p,symbol:"",steps:[],job:null,error:"",elapsedSec:0};
      renderModal();return;
    }
    startStudioRun(key,presetSymbol);
  }
  async function startStudioRun(key,symbol=""){
    const p=findPromptByKey(key);if(!p||submitting)return;
    clearTimeout(modalTimer);clearInterval(modalTickTimer);
    const t0=Date.now();
    modalState={mode:"run",prompt:p,symbol,steps:defaultSteps(p),job:null,error:"",elapsedSec:0,activeModelIdx:0,userPickedTab:false,seq:++manualSeq};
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
    submitting=true;
    try{
      const payload={key:p.key};
      if(symbol)payload.symbol=symbol;
      const resp=await apiPost("/api/selection/studio-run",payload);
      if(!resp.ok)throw Object.assign(Error(resp.error||"未能启动执行"),{rejected:true});
      const j=resp.job;
      studioJobs=[j,...studioJobs.filter(t=>t.id!==j.id)];
      if(!isCur())return;
      modalState.job=j;
      if(Array.isArray(j.steps)&&j.steps.length)modalState.steps=j.steps;
      renderModal();
      if(j.status==="running"){pollModalJob(j.id,mySeq)}
      else{
        clearInterval(modalTickTimer);
        if(j.saved_picks_count>0)refreshPicksIfOpen();
        const libEl=$("rtab-library");
        if(libEl?.classList.contains("active")&&latest)renderOriginals(libEl,latest);
      }
    }catch(e){
      if(!isCur())return;
      clearInterval(modalTickTimer);
      const msg=readable(e);
      modalState.steps[0].status="failed";modalState.steps[0].detail=msg;
      modalState.error=msg;
      renderModal();
    }finally{submitting=false}
  }
  function pollModalJob(jobId,mySeq){
    clearTimeout(modalTimer);
    modalTimer=setTimeout(async()=>{
      if(!modalState||modalState.seq!==mySeq)return;
      try{
        const r=await apiGet("/api/selection/studio-jobs/"+encodeURIComponent(jobId));
        if(!modalState||modalState.seq!==mySeq)return;
        const j=r.job;
        if(j){
          studioJobs=[j,...studioJobs.filter(t=>t.id!==j.id)];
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
    const items=allPrompts();
    if(!items.length)return empty(textError||"本机尚未导入提示词原文。",btn("新建提示词","data-new-prompt",true)+btn("重新读取","data-reload"));
    const types={all:"全部类型",pick:"🎯 选股",analysis:"🔍 分析"};
    const catCounts=new Map();
    texts.forEach(p=>{
      const c=p.category||labels(d)[p.group]||"其他";
      catCounts.set(c,(catCounts.get(c)||0)+1);
    });
    customTexts.forEach(p=>{
      const c=p.category||"多维综合";
      if(!catCounts.has(c))catCounts.set(c,0);
    });
    const catPills=[
      {key:"",label:"全部类别",count:items.length},
      {key:"__custom__",label:"✨ 我的自定义",count:customTexts.length},
      ...[...catCounts.entries()].map(([c,n])=>({key:c,label:c,count:n+customTexts.filter(x=>x.category===c).length})),
    ];
    const nearN=texts.filter(p=>p.near_duplicate_of).length;
    return `<div class="pk-cat-pills" role="tablist" aria-label="按类别筛选">
        ${catPills.map(c=>`<button type="button" class="pk-cat-pill" data-cat-pill="${esc(c.key)}" aria-pressed="${query.category===c.key}">${esc(c.label)}<span>${c.count}</span></button>`).join("")}
      </div>
      <div class="pk-filter-bar">
        <div class="pk-switch">${Object.entries(types).map(([k,t])=>choice("text-kind",k,t+" "+items.filter(p=>k==="all"||k===p.kind).length,query.kind===k)).join("")}</div>
        <select aria-label="按选股风格筛选" data-text-style ${query.kind==="analysis"?"disabled":""}>${options({"":"全部风格",...defaults},query.style)}</select>
        <input type="search" aria-label="搜索提示词" placeholder="搜索名称、作用、类别或正文" value="${esc(query.text)}" data-text-query>
        ${nearN?`<label class="pk-near-toggle"><input type="checkbox" data-hide-near ${query.hideNearDup?"checked":""}> 隐藏近似重复(${nearN})</label>`:""}
        <div class="pk-filter-right">
          <span class="pk-filter-count" data-text-count></span>
          <div class="pk-switch pk-view-switch"><button type="button" data-view-mode="cards" aria-pressed="${query.viewMode==="cards"}">⊞ 卡片</button><button type="button" data-view-mode="table" aria-pressed="${query.viewMode==="table"}">☰ 列表</button></div>
          ${btn("重置","data-text-clear")}
        </div>
      </div>
      <div class="pk-cat-list" aria-label="提示词列表"></div>`;
  }
  function renderOriginals(el,d){
    const host=el.querySelector(".pk-cat-list");
    if(!host)return;
    const items=allPrompts();
    const term=query.text.toLowerCase().trim();
    const matches=items.filter(p=>{
      if(query.hideNearDup&&p.near_duplicate_of)return false;
      if(query.kind!=="all"&&p.kind!==query.kind)return false;
      if(query.category==="__custom__"){if(!p.is_custom)return false}
      else if(query.category&&p.category!==query.category)return false;
      if(query.style&&p.style!==query.style)return false;
      if(term&&![p.title,p.label,p.purpose,p.category,p.type_label,p.guide].join(" ").toLowerCase().includes(term))return false;
      return true;
    });
    const cntEl=el.querySelector("[data-text-count]");
    if(cntEl)cntEl.textContent=`显示 ${matches.length} / ${items.length}`;
    if(!matches.length){
      host.innerHTML=empty(query.category==="__custom__"?"还没有自定义提示词，点击右上角「＋ 新建提示词」创建你的专属策略。":"没有匹配的提示词",
        query.category==="__custom__"?btn("＋ 新建提示词","data-new-prompt",true):btn("清空筛选","data-text-clear"));
    }else if(query.viewMode==="table"){
      host.innerHTML=`<div class="pk-unified-wrap"><table class="pk-unified-table"><thead><tr><th>类别</th><th>类型</th><th>名称与提示词作用</th><th>提示词正文</th><th>范围</th><th>操作</th></tr></thead><tbody>
        ${matches.map(p=>{
          const lastJob=studioJobs.find(j=>j.key===p.key);
          const jobDot=lastJob?badge("上次"+(jobLabel[lastJob.status]||lastJob.status),lastJob.status==="ok"?"good":lastJob.status==="failed"?"warn":""):"";
          const customActions=p.is_custom?`<button type="button" class="pk-link" data-edit-prompt="${esc(p.key)}">编辑</button><button type="button" class="pk-link pk-del-link" data-del-prompt="${esc(p.key)}">删除</button>`:"";
          return `<tr>
            <td><span class="pk-cat-chip">${esc(p.category||"综合")}</span>${p.is_custom?`<span class="pk-custom-chip">自定义</span>`:""}</td>
            <td><span class="pk-type-badge ${p.kind==="pick"?"is-pick":"is-analysis"}">${esc(promptTitle(p))}</span></td>
            <td class="pk-u-purpose"><b>${esc(p.label)}</b><p>${esc(p.purpose||"")}</p>${jobDot}</td>
            <td class="pk-u-body"><div class="pk-u-snip">${esc(plainSnippet(p.guide,92))}</div><div class="pk-body-actions"><small>${(p.guide||"").length.toLocaleString()} 字</small><button type="button" class="pk-link" data-view-full="${esc(p.key)}">全文</button><button type="button" class="pk-link" data-copy-key="${esc(p.key)}">复制</button>${customActions}</div></td>
            <td><span class="pk-scope-chip">${esc(scopeLabel(p))}</span></td>
            <td class="pk-col-act"><button type="button" class="pk-btn pk-primary pk-exec-btn" data-exec-prompt="${esc(p.key)}">▶ 执行</button></td>
          </tr>`;
        }).join("")}
      </tbody></table></div>`;
    }else{
      host.innerHTML=`<div class="pk-card-grid">${matches.map(p=>{
        const lastJob=studioJobs.find(j=>j.key===p.key);
        const statusTag=lastJob?`<span class="pk-mini-status is-${esc(lastJob.status)}">${esc(jobLabel[lastJob.status]||"")}</span>`:`<span class="pk-char-cnt">${(p.guide||"").length.toLocaleString()} 字</span>`;
        const customBtns=p.is_custom?`<button type="button" class="pk-link" data-edit-prompt="${esc(p.key)}">编辑</button><button type="button" class="pk-link pk-del-link" data-del-prompt="${esc(p.key)}">删除</button>`:"";
        return `<article class="pk-prompt-card ${p.is_custom?"is-custom":""}" data-prompt-card="${esc(p.key)}">
          <div class="pk-card-badges">
            <div class="pk-flex">
              <span class="pk-type-badge ${p.kind==="pick"?"is-pick":"is-analysis"}">${esc(promptTitle(p))}</span>
              <span class="pk-cat-chip">${esc(p.category||"综合")}</span>
              ${p.is_custom?`<span class="pk-custom-chip">✨ 自定义</span>`:""}
              ${p.near_duplicate_of?`<span class="pk-tag warn">与 ${esc(p.near_duplicate_of)} 相近</span>`:""}
            </div>
            ${statusTag}
          </div>
          <h4 class="pk-card-title">${esc(p.label)}</h4>
          <p class="pk-card-purpose">${esc(p.purpose||"按提示词全文对实时行情执行深度研究")}</p>
          <button type="button" class="pk-card-preview" data-view-full="${esc(p.key)}" title="点击查看完整提示词正文">${esc(plainSnippet(p.guide,108))}</button>
          <footer class="pk-card-foot">
            <div class="pk-card-links">
              <span class="pk-scope-chip">${esc(scopeLabel(p))}</span>
              <button type="button" class="pk-link" data-view-full="${esc(p.key)}">全文</button>
              <button type="button" class="pk-link" data-copy-key="${esc(p.key)}">复制</button>
              ${customBtns}
            </div>
            <button type="button" class="pk-btn pk-primary pk-exec-btn" data-exec-prompt="${esc(p.key)}">▶ 立即执行</button>
          </footer>
        </article>`;
      }).join("")}</div>`;
    }
    const search=el.querySelector("[data-text-query]");
    if(search)search.oninput=()=>{query.text=search.value;renderOriginals(el,d)};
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
      el.innerHTML=empty("读取AI推荐记录失败："+readable(e),btn("重试","data-picks-reload"));
    }
  }
  function renderPicksView(el,data){
    const sum=data?.summary||{total_picks:0,unique_stocks:0,unique_prompts:0,latest_at:""};
    const items=data?.items||[];
    const pOpts=Object.fromEntries([["","全部来源提示词"],...(data?.prompt_options||[]).map(x=>[x.key,x.label])]);
    const cOpts=Object.fromEntries([["","全部表格分类"],...(data?.category_options||[]).map(x=>[x,x])]);
    const head=header("AI推荐记录","所有选股提示词执行后推荐的股票均独立归档于此，记录来源提示词、推荐时间与参考涨跌。",
      btn("刷新","data-picks-reload")+btn("🚀 复核并派发计划","data-pool-dispatch")+go("分析记录","analyses")+go("去 AI 选股","library"));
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
      }).join("")}</tbody></table></div>`:empty("还没有提示词推荐记录。在「AI 选股」点击任意选股提示词的「▶ 立即执行」，推荐股票将自动归档到这里。",go("去 AI 选股执行一条 →","library"));
    el.innerHTML=head+kpi+tools+body;
    const pSel=el.querySelector("[data-pick-prompt]");
    if(pSel)pSel.onchange=e=>{picksFilter.prompt_key=e.target.value;loadPicks(el)};
    const cSel=el.querySelector("[data-pick-cat]");
    if(cSel)cSel.onchange=e=>{picksFilter.category=e.target.value;loadPicks(el)};
    const sInp=el.querySelector("[data-pick-search]");
    if(sInp)sInp.oninput=()=>{picksFilter.code=sInp.value;clearTimeout(sInp._t);sInp._t=setTimeout(()=>loadPicks(el),260)};
  }
  async function loadAnalyses(el){
    if(!el)return;
    const qs=new URLSearchParams();
    if(analysesFilter.prompt_key)qs.set("prompt_key",analysesFilter.prompt_key);
    if(analysesFilter.category)qs.set("category",analysesFilter.category);
    if(analysesFilter.q.trim())qs.set("q",analysesFilter.q.trim());
    const qsStr=qs.toString();
    try{
      const r=await apiGet("/api/selection/analysis-records"+(qsStr?"?"+qsStr:""));
      analysesData=r;
      renderAnalysesView(el,r);
    }catch(e){
      el.innerHTML=empty("读取分析记录失败："+readable(e),btn("重试","data-analyses-reload"));
    }
  }
  function renderAnalysesView(el,data){
    const sum=data?.summary||{total:0,unique_prompts:0,single_stock_count:0,market_count:0,latest_at:""};
    const items=data?.items||[];
    const pOpts=Object.fromEntries([["","全部来源提示词"],...(data?.prompt_options||[]).map(x=>[x.key,x.label])]);
    const cOpts=Object.fromEntries([["","全部类别"],...(data?.category_options||[]).map(x=>[x,x])]);
    const head=header("分析记录","所有个股与全市场分析提示词的完整报告与多模型交叉验证均自动归档于此。",
      btn("刷新","data-analyses-reload")+go("AI推荐记录","picks")+go("去 AI 选股","library"));
    const kpi=`<div class="pk-kpi-grid">${metric("累计分析条数",sum.total)}${metric("涉及提示词",sum.unique_prompts)}${metric("单股深度分析",sum.single_stock_count)}${metric("最近分析时间",sum.latest_at?sum.latest_at.slice(5,16):"—")}</div>`;
    const tools=`<div class="pk-tools"><select aria-label="按来源提示词筛选" data-ana-prompt>${options(pOpts,analysesFilter.prompt_key)}</select>
      <select aria-label="按类别筛选" data-ana-cat>${options(cOpts,analysesFilter.category)}</select>
      <input type="search" aria-label="搜索分析记录" placeholder="搜索代码/名称/提示词" value="${esc(analysesFilter.q)}" data-ana-search>
      ${btn("重置","data-analyses-clear")}</div>`;
    const body=items.length?`<div class="pk-list"><table class="pk-picks-table"><thead><tr><th>分析对象</th><th>来源提示词</th><th>分析时间</th><th>交叉验证</th><th>结论摘要</th><th>操作</th></tr></thead><tbody>
      ${items.map(x=>{
        const obj=x.target_code?`<button type="button" class="pk-link" data-pcode="${esc(x.target_code)}">${esc(x.target_name||x.target_code)}</button><small>${esc(x.target_code)} · 个股深度</small>`:`<b>全市场研判</b><small>市场全景</small>`;
        return `<tr>
          <td>${obj}</td>
          <td class="pk-why"><b>${esc(x.prompt_label)}</b><small>${esc(x.prompt_category||"分析")}</small></td>
          <td><b>${esc(x.analyzed_at||"—")}</b><small>${esc(x.model_summary||"")}</small></td>
          <td>${x.consensus_label?badge(x.consensus_label,x.consensus_label==="高度一致"?"good":""):""}${x.stance?`<small>立场：${esc(x.stance)}</small>`:""}</td>
          <td class="pk-why">${esc(x.consensus_summary||x.data_summary||"—")}</td>
          <td><div class="pk-flex"><button type="button" class="pk-btn pk-primary" data-view-analysis="${esc(x.id)}">查看报告</button>${x.target_code?`<button type="button" class="pk-btn" data-pcode="${esc(x.target_code)}">看图</button>`:""}<button type="button" class="pk-btn pk-danger-ghost" data-del-analysis="${esc(x.id)}">删除</button></div></td>
        </tr>`;
      }).join("")}</tbody></table></div>`:empty("还没有分析记录。在「AI 选股」执行任意分析类提示词（如「机构投资分析提示词」）后将自动归档到这里。",go("去 AI 选股执行一条 →","library"));
    el.innerHTML=head+kpi+tools+body;
    const pSel=el.querySelector("[data-ana-prompt]");
    if(pSel)pSel.onchange=e=>{analysesFilter.prompt_key=e.target.value;loadAnalyses(el)};
    const cSel=el.querySelector("[data-ana-cat]");
    if(cSel)cSel.onchange=e=>{analysesFilter.category=e.target.value;loadAnalyses(el)};
    const sInp=el.querySelector("[data-ana-search]");
    if(sInp)sInp.oninput=()=>{analysesFilter.q=sInp.value;clearTimeout(sInp._t);sInp._t=setTimeout(()=>loadAnalyses(el),260)};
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
    if(manual){
      const top=header("AI 选股","",`<button type="button" class="pk-btn pk-primary" data-batch-pick>⚡ 一键AI选股</button><button type="button" class="pk-btn pk-new-btn" data-new-prompt>＋ 新建提示词</button>`+go("AI推荐记录","picks")+go("分析记录","analyses")+go("查看选股池","pool"));
      el.innerHTML=top+originalsView(d);
      renderOriginals(el,d);
      return;
    }
    if(!manual&&["original","synthesis"].includes(printer))printer="pick";
    const pages={pick:"选股提示词",analysis:"分析提示词",timer:"定时设置",history:"执行记录"};
    const active=printer==="pick"?picks:analyses;
    const selected=active.find(p=>p.key===selectedPrompt)||active[0];
    const dirty=JSON.stringify(c)!==JSON.stringify(d.config);
    const top=header("AI 选股",scheduleSummary(d),go("AI推荐记录","picks")+go("查看选股池","pool")+(dirty||["pick","analysis","timer"].includes(printer)?btn(dirty?"保存修改":"保存设置",offline?"disabled":"data-psave",printer==="timer"||dirty):""));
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

  const show={pool,library,picks:loadPicks,analyses:loadAnalyses,trace,books};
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
  window.selectionAnalyzeSymbol=async code=>{
    const c=String(code||"").trim();
    if(!c)return;
    if(!texts.length&&typeof apiGet==="function"){
      try{
        const t=await apiGet("/api/selection/prompt-texts");
        texts=t.original_prompts||[];
        customTexts=t.custom_prompts||[];
        dedupInfo=t.dedup_summary||null;
      }catch{}
    }
    const clinicPrompt=texts.find(x=>x.key==="text_16")
      ||texts.find(x=>x.key==="builtin_stock_clinic")
      ||texts.find(x=>x.requires_symbol)
      ||customTexts.find(x=>x.requires_symbol);
    openRunModal(clinicPrompt?clinicPrompt.key:"text_16",c);
  };
  window.selectionOpen=async k=>{
    if(!Object.hasOwn(show,k))return;
    const id=++revision,el=$("rtab-"+k);
    clearTimeout(timer);
    if(k==="picks"){
      el.innerHTML=empty("正在读取AI推荐记录…");
      await loadPicks(el);
      return;
    }
    if(k==="analyses"){
      el.innerHTML=empty("正在读取分析记录…");
      await loadAnalyses(el);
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
        texts=list.original_prompts||[];customTexts=list.custom_prompts||[];dedupInfo=list.dedup_summary||null;if(list.market_slot)marketSlotInfo=list.market_slot;textError="";
      }catch(e){
        if(!active())return;
        texts=[];customTexts=[];dedupInfo=null;textError="未能读取本机提示词库，请重新读取。";
      }
      try{
        const sj=await apiGet("/api/selection/studio-jobs");
        if(active()&&Array.isArray(sj?.jobs))studioJobs=sj.jobs;
      }catch{}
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
  if ($("poolSettings")) $("poolSettings").onclick=()=>{$("btnCloseConfig").click();printer="timer";switchTab("recommend","library")};
  $("saveOpenLimit").onclick=async()=>{
    const i=$("atMaxDailyBuys");
    if(!i.reportValidity())return;
    try{
      await save("/api/risk/config",{auto_max_daily_buys:i.valueAsNumber});
      $("openingHint").textContent="每日模拟开仓 · "+(i.valueAsNumber?i.value+" 笔":"不限");
      if(state.activeTab==="recommend"&&$("rtab-trace")?.classList.contains("active"))window.selectionOpen("trace");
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
      if("analysesReload" in z)return loadAnalyses(el);
      if("analysesClear" in z){analysesFilter={prompt_key:"",category:"",q:""};return loadAnalyses(el)}
      if("batchPick" in z)return openBatchPickModal();
      if("poolDispatch" in z)return triggerPoolDispatch();
      if("poolBacktest" in z){
        const vis=[...el.querySelectorAll("[data-pcode]")].map(x=>x.dataset.pcode).filter(Boolean).slice(0,15);
        if(window.strategyLab?.openBacktest)return window.strategyLab.openBacktest(vis,"统一选股池");
        return;
      }
      if("poolPipeline" in z){
        const vis=[...el.querySelectorAll("[data-pcode]")].map(x=>x.dataset.pcode).filter(Boolean).slice(0,12);
        if(window.strategyLab?.sendToPipeline)return window.strategyLab.sendToPipeline(vis,"统一选股池");
        return;
      }
      if("restorePruned" in z){
        b.disabled=true;
        try{
          const r=await apiPost("/api/selection/pruned/restore",{});
          if(r.ok){showToast(`已恢复 ${r.restored||0} 只曾丢弃标的`,"ok");await window.selectionOpen("pool")}
          else throw Error(r.error||"恢复失败");
        }catch(err){b.disabled=false;showToast(readable(err),"err")}
        return;
      }
      if(z.viewAnalysis){
        const rec=(analysesData?.items||[]).find(x=>String(x.id)===String(z.viewAnalysis));
        if(rec)openAnalysisRecordModal(rec);
        return;
      }
      if(z.delAnalysis){
        b.disabled=true;
        try{
          const r=await apiDelete("/api/selection/analysis-records/"+encodeURIComponent(z.delAnalysis));
          if(r.ok){showToast("已删除该条分析记录","ok");await loadAnalyses(el)}
          else throw Error(r.error||"删除失败");
        }catch(err){b.disabled=false;showToast(readable(err),"err")}
        return;
      }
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
      if("catPill" in z){query.category=z.catPill;return rerender()}
      if(z.viewMode){query.viewMode=z.viewMode;return rerender()}
      if("newPrompt" in z){return openEditorModal("")}
      if(z.editPrompt){return openEditorModal(z.editPrompt)}
      if(z.delPrompt){
        b.disabled=true;
        try{
          const r=await apiDelete("/api/selection/custom-prompts/"+encodeURIComponent(z.delPrompt));
          if(r.ok){
            customTexts=customTexts.filter(x=>x.key!==z.delPrompt);
            showToast("已删除自定义提示词","ok");
            rerender();
          }else throw Error(r.error||"删除失败");
        }catch(err){b.disabled=false;showToast(readable(err),"err")}
        return;
      }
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
