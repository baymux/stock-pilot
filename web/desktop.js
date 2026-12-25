/* 桌面工作区：本页核对，保留来源页面和筛选位置。 */
(() => {
  const esc=escapeHtml, pc=()=>matchMedia("(min-width: 901px)").matches;
  const books={all:"全部",real:"实盘手记",paper:"模拟盘"};
  const briefState={pane:"positions",book:"all",expanded:""};
  const button=(key,text,active)=>`<button type="button" data-brief="${key}" aria-pressed="${active}">${esc(text)}</button>`;
  const num=(x,dec=2)=>Number.isFinite(x)?x.toLocaleString("zh-CN",{minimumFractionDigits:dec,maximumFractionDigits:dec}):"—";
  const more=(text,route)=>`<button data-open="${route}">${text} ›</button>`;
  const empty=text=>`<div class="pc-empty">${esc(text)}</div>`;
  const equity=(r)=>num(r.price,/^(5|159)/.test(r.code)?3:2);
  window.desktopBrief=(target,d,opportunity)=>{
    if(!pc())return false;
    const s=briefState,risks=d.risks,run=d.run,rows=run.rows||[];
    const list=risks.filter(x=>s.book==="all"||x.book===s.book);
    function draw(){
      const tab=s.pane;
      let body="";
      if(tab==="positions"){
        body=`<div class="pc-toolbar"><div class="pc-switch">${Object.entries(books).map(([k,label])=>button(k,label+" "+risks.filter(x=>k==="all"||x.book===k).length,k===s.book)).join("")}</div>
          <small>可卖数量按账本记录，费后盈亏按快照价估算</small></div>`;
        body+=list.length?`<div class="pc-table"><table><thead><tr><th>证券 / 账户</th><th>快照价</th><th>持有 / 可卖（股）</th><th>费后估算（元）</th><th>下一步</th><th></th></tr></thead><tbody>${list.map(r=>{
          const id=r.book+r.code,open=s.expanded===id,price=equity(r);
          const reason=!r.price?"等有效报价":r.price<=r.stop?"触及止损参考":!r.sellable?"核对可卖日":"核对保护线";
          return `<tr><td><b>${esc(r.name)}</b><small>${esc(r.code)} · ${books[r.book]}</small></td><td>${price}<small>${esc(r.at?.slice(5)||"时间待核")}</small></td>
           <td>${r.qty} / ${r.sellable}</td><td class="${pctClass(r.pnl)}">${num(r.pnl)}</td><td><span class="pc-tag">${reason}</span></td>
           <td><button data-brief="${esc(id)}" aria-expanded="${open}">${open?"收起":"详情"}</button></td></tr>
           ${open?`<tr class="pc-more"><td colspan="6"><div class="pc-toolbar"><span>成本 ¥${num(r.cost,3)}　止损参考 ${r.stop?"¥"+num(r.stop,3):"未设置"}</span>
           <span>${esc(r.reason)}${!r.sellable?" · 当前无可卖份额，等待解锁":""}</span><button data-preview="${esc(r.code)}">查看走势</button></div></td></tr>`:""}`;
        }).join("")}</tbody></table></div>`:empty(s.book==="real"?"实盘手记暂无持仓。实际成交后再登记回执。":"这个账户暂无持仓待办。");
      }else if(tab==="observe"){
        body=rows.length?`<div class="sp-picks">${rows.map(opportunity).join("")}</div>`:empty("暂无已核验的观察建议。请在智能盯盘查看采集状态和缺口。");
      }else if(tab==="plans"){
        body=d.plans.map(r=>`<div class="pc-toolbar"><b>${esc(r.name)} · ${esc(r.code)}</b><span>${esc(r.plan_date)}　参考区间 ${num(r.buy_low,3)} – ${num(r.buy_high,3)}</span>${more("核对计划","plan/execute")}</div>`).join("")||empty("没有待核验计划。盘后可查看次日条件，开盘后再复核。");
      }else if(tab==="pending"){
        body=d.pending.map(r=>`<div class="pc-toolbar"><b>${esc(r.code)} · ${esc(r.label)}</b>成交 ${r.filled} / ${r.qty} 股 <button data-studio="receipt">核对回执</button></div>`).join("")||empty("没有需核对的券商回执。复制计划不会登记成交。");
      }
      const tabs=[["positions","持仓待办",risks.length],["observe","观察建议",rows.length],["plans","待核验计划",d.plans.length],["pending","券商回执",d.pending.length]];
      target.innerHTML=`<div class="sp-lead"><div><h2>今日工作台</h2><span>${esc(d.job==="closed"?"休市 · 盘后回看":jobStates[d.job]||"等待检查")}　${esc(d.next?"下次盯盘 "+d.next:"未安排检查")}　${esc(run.at?"观察快照 "+run.at:"暂无观察快照")}</span></div>
        <div class="pc-toolbar"><span>实盘手记可用　<b>¥${num(d.account.cash)}</b></span><button data-studio="limits">预算试算</button></div></div>
        <div class="pc-tabline">${tabs.map(([key,title,n])=>button(key,title+"　"+n,s.pane===key)).join("")}</div>
        <div class="pc-tasks">${body}</div>`;
    }
    target.onclick=e=>{
      const k=e.target.closest("[data-brief]")?.dataset.brief;
      if(!k)return;
      if(Object.hasOwn(books,k)){s.book=k;s.expanded="";}
      else if(["positions","observe","pending","plans"].includes(k))s.pane=k;
      else s.expanded=s.expanded===k?"":k;
      window.desktopBrief(target,d,opportunity);
    };
    draw();
    return true;
  };
})();

(() => {
  const esc=escapeHtml, form=$("universeForm"), list=$("universeList");
  let sort="pct", direction="desc", batch="", request=0, shown=[];
  const cols={code:"代码 / 名称",price:"现价（元）",pct:"涨跌幅",amount:"成交额",volume:"成交量（手）",turnover:"换手率"};
  const number=(v,n)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n}):"—";
  const scaled=v=>!Number.isFinite(v)?"—":v>=1e8?number(v/1e8,2)+" 亿":number(v/1e4,2)+" 万";
  async function market(page=1,refresh=false){
    const id=++request,p=new URLSearchParams(new FormData(form));
    Object.entries({sort,direction,page,size:50,refresh:+refresh}).forEach(([k,v])=>p.set(k,v));
    if(batch&&!refresh)p.set("batch",batch);
    list.textContent="读取整批行情，首次更新需要一些时间…";
    try {
      const r=await apiGet("/api/market/page?"+p);
      if(id!==request)return;
      batch=r.batch;shown=r.rows.map(x=>x.code);
      const pager=`<div class="pc-pager"><b>${r.count} / ${r.total} 只</b>
        <button data-page="1" ${r.page===1?"disabled":""}>首页</button>
        <button data-page="${r.page-1}" ${r.page===1?"disabled":""}>上一页</button>
        <label>第 <input type="number" aria-label="跳到页码" min="1" max="${r.pages}" value="${r.page}"> / ${r.pages} 页</label>
        <button data-page="${r.page+1}" ${r.page===r.pages?"disabled":""}>下一页</button>
        <button data-page="${r.pages}" ${r.page===r.pages?"disabled":""}>末页</button></div>`;
      list.innerHTML=`<div class="pc-meta">${esc(r.days.join("、"))} · ${r.source.includes("tencent")?"沪深交易所名单 / 腾讯行情":"东方财富"} · 采集 ${esc(r.at)} · 全批排序，未按预算过滤</div>
      ${r.warning?`<div class="pc-warn">${r.warning.includes("冲突")?"最新报价时间倒退或价格冲突":"最新批次未通过完整性检查"}，保留上次完整批次，仅供回看。${r.conflicts?.length?"待核对 "+esc(r.conflicts.join("、")):""}</div>`:""}${Object.keys(r.confirmed||{}).length?`<details><summary>收盘分时已复核 · ${Object.keys(r.confirmed).length} 只</summary>${Object.entries(r.confirmed).map(([c,p])=>`<div>${esc(c)} · ${esc(p.previous)} → ${esc(p.current)} · 15:00 价量额一致，仅供回看</div>`).join("")}</details>`:""}${r.reset?"批次已更新，已返回第一页。":""}${pager}
      <div class="pc-table"><table class="data-table"><thead><tr>${Object.entries(cols).map(([k,v])=>`<th><button data-sort="${k}">${v} ${sort===k?direction==="asc"?"↑":"↓":"↕"}</button></th>`).join("")}<th>行情时刻</th></tr></thead>
      <tbody>${r.rows.map(x=>`<tr><td><button data-view-code="${esc(x.code)}">${esc(x.name)} <small>${esc(x.code)}</small></button></td>
        <td>${number(x.price,x.is_etf?3:2)}</td><td class="${pctClass(x.pct)}">${x.pct==null?"待核":fmtPct(x.pct)}</td>
        <td>${scaled(x.amount)}</td><td>${scaled(x.volume)}</td><td>${x.turnover==null?"—":number(x.turnover,2)+"%"}</td><td>${esc(x.market_time?.slice(11)||"待核")}</td></tr>`).join("")}</tbody></table></div>
        ${r.count?pager:'<div class="pc-empty">没有匹配证券，请调整市场或关键词。</div>'}`;
    }catch(e){if(id===request)list.textContent="完整行情暂不可用，请稍后点击更新行情。";}
  }
  form.onsubmit=e=>{e.preventDefault();market();};
  form.onchange=e=>{
    if(e.target.name==="scope"){
      batch="";form.elements.board.value="";
      for(const o of form.elements.board.options)o.disabled=form.elements.scope.value==="etf"&&["30","68"].includes(o.value);
    }
    if(e.target.tagName==="SELECT")market();
  };
  $("universeFresh").onclick=()=>market(1,true);
  list.onchange=e=>{if(e.target.matches("input")&&e.target.checkValidity())market(+e.target.value);};
  list.onclick=e=>{
    const d=e.target.closest("button")?.dataset;
    if(d?.page){market(d.page);form.scrollIntoView({block:"nearest"});}
    if(d?.sort){direction=d.sort===sort&&direction==="desc"?"asc":"desc";sort=d.sort;market();}
    if(d?.viewCode)window.openMarketStock(d.viewCode,shown,"");
  };
  document.querySelector('[data-mtab="universe"]').addEventListener("click",()=>market());

  if(!matchMedia("(min-width:901px)").matches)return;
  const $q=(s,el=document)=>el.querySelector(s);
  const bars={desk:"marketTabs",recommend:"recSubtabs",chart:"pcChart",plan:"planSubtabs",holdings:"holdSubtabs",review:"revSubtabs",studio:"studioNav"};
  const names={desk:"行情看板",recommend:"策略选股",chart:"个股分析",plan:"交易计划",holdings:"持仓提醒",review:"交易复盘",studio:"数据与工具"};
  const prefix={desk:"mtab",recommend:"rtab",plan:"ptab",holdings:"htab",review:"vtab",studio:"studio"};
  const button=(attr,key,label)=>`<button ${attr}="${key}">${label}</button>`;
  const link=(key,label)=>button("data-open",key,label);
  const setting=(key,label)=>button("data-setting",key,label);
  function groups(id,sections){
    const bar=$(id);
    for(const [title,selectors] of sections){
      const label=document.createElement("span");label.className="pc-group";label.textContent=title;bar.append(label);
      for(const s of selectors){
        if(s.startsWith("<"))bar.insertAdjacentHTML("beforeend",s);
        else {const b=$q(s,bar);if(b)bar.append(b);}
      }
    }
  }
  // 移动原控件和内容，保留绑定、输入与查阅位置。
  $("tab-chart").insertAdjacentHTML("afterbegin",'<nav class="subtab-bar" id="pcChart" aria-label="个股任务"></nav>');
  const tools=$q("#tab-chart .sp-tools");
  $("pcChart").append(...tools.children);tools.remove();
  const research=$("vtab-research");
  research.id="mtab-research";$("tab-desk").append(research);
  const marketNews=$q('[data-vtab="research"]');
  delete marketNews.dataset.vtab;marketNews.dataset.mtab="research";marketNews.textContent="快筛与市场资讯";
  $("marketTabs").append(marketNews);
  $q('[data-restab="snap"]').textContent="预算快筛与 ETF 份额";
  $q('[data-mtab="boards"]').textContent="涨停与板块";
  $q('[data-mtab="themes"]').hidden=true;
  $q('[data-vtab="capabilities"]').remove();
  $("vtab-capabilities").className="";$("vtab-capabilities").hidden=true;
  $("tab-studio").append($("vtab-capabilities"));
  const keys=(attr,str)=>str.split(" ").map(k=>'[data-'+attr+'="'+k+'"]');
  groups("marketTabs",[
    ["市场概况",keys("mtab","overview universe watch")],["行情分析",keys("mtab","boards flow events research")],
    ["跟踪与提醒",keys("mtab","pulse")],["账户",["#accountToggle"]]]);
  groups("recSubtabs",[
    ["寻找机会",keys("rtab","pool quick list nl_screen")],["分析与验证",keys("rtab","tree kol_audit trace books")],
    ["策略管理",keys("rtab","rules library")]]);
  groups("pcChart",[
    ["个股分析",[button("data-jump-chart","analysisSearch","查股与结论"),button("data-jump-chart","periodGroup","走势与指标"),...keys("studio","minutes")]],
    ["核对依据",keys("studio","M14 M13 R02")],["操作",[link("plan/execute","核对交易计划"),"#spReturn"]]]);
  groups("planSubtabs",[
    ["交易执行",keys("ptab","execute reference")],["记录与复核",[link("studio/receipt","回执与核对"),...keys("ptab","recap")]],
    ["资金管理",[...keys("ptab","capital"),setting("accounts","实盘账户设置")]]]);
  $("tab-holdings").prepend($("holdSubtabs"));
  groups("holdSubtabs",[
    ["持仓跟踪",keys("htab","coach events")],["模拟分析",keys("htab","compare")],
    ["模拟操作",keys("htab","paper automation")],["风险管理",keys("htab","risk")]]);
  groups("revSubtabs",[
    ["每日复盘",keys("vtab","overview report")],["交易验证",keys("vtab","ledger backtest")],
    ["下一步",[link("plan/recap","下一交易日计划")]]]);
  groups("studioNav",[
    ["资料查询",keys("studio","home market minutes R02")],["分析工具",keys("studio","quick report limits")],
    ["交易记录",keys("studio","receipt")],["数据诊断",[button("data-studio","capabilities","数据能力"),...keys("studio","tools"),setting("sources","来源配置")]]]);
  groups("cfgSubtabs",[
    ["账户与风险",keys("ctab","accounts paper budget")],["自动任务",keys("ctab","timers notify")],["服务与诊断",keys("ctab","llm sources health")]]);
  groups("guideModalTabs",[["学习操作",keys("gtab","tour routine")],["功能查询",keys("gtab","handbook")]]);
  const path=[];
  const active=tab=>$q(".active",$(bars[tab]));
  function here(){
    const tab=state.activeTab;
    return {tab,sub:tab==="studio"?window.studioSection:active(tab)?.dataset[prefix[tab]],scroll:scrollY,
      code:state.currentAnalysis?.code,period:state.currentAnalysis?.period,title:tab==="studio"?$("studioTitle").textContent:active(tab)?.textContent||names[tab]};
  }
  const trail=document.createElement("div");trail.className="pc-trail";$("tab-desk").before(trail);
  function paint(){
    const prev=path.at(-1);
    trail.hidden=!prev;
    if(prev)trail.innerHTML=`<button id="pcBack">‹ 返回 ${esc(names[prev.tab])}${prev.title===names[prev.tab]?"":" · "+esc(prev.title)}</button> <span> /　${esc(names[state.activeTab])}</span>`;
  }
  window.pcRedirect=(tab,sub)=>{
    if(tab==="review"&&["research","capabilities"].includes(sub)){switchTab(sub==="research"?"desk":"studio",sub);return true;}
    return false;
  };
  window.pcRemember=(tab,sub)=>{
    const prev=here();
    if(!prev.tab||!bars[prev.tab])return;
    if(tab!==prev.tab||tab==="studio"&&sub!==prev.sub){
      path.push(prev);if(path.length>16)path.shift();
    }
    queueMicrotask(paint);
  };
  window.pcBack=async()=>{
    const prev=path.pop();
    if(!prev)return switchTab("desk","overview");
    state.activeTab=prev.tab;
    document.querySelectorAll(".tab-btn").forEach(b=>b.classList.toggle("active",b.dataset.tab===prev.tab));
    document.querySelectorAll(".tab-panel").forEach(p=>p.classList.toggle("active",p.id==="tab-"+prev.tab));
    window.dispatchEvent(new CustomEvent("pilot-nav",{detail:{tab:prev.tab,subtab:prev.sub}}));
    paint();
    if(prev.tab==="studio"&&window.studioSection!==prev.sub)await window.studioOpen(prev.sub||"home");
    else if(prev.tab==="chart"&&prev.code&&prev.code!==state.currentCode){
      state.currentCode=prev.code;state.currentPeriod=prev.period||"1d";await loadChartView(prev.code,state.currentPeriod);
    }else if(prev.sub&&prev.sub!==here().sub)$q('[data-'+prefix[prev.tab]+'="'+prev.sub+'"]',$(bars[prev.tab]))?.click();
    window.dispatchEvent(new Event("resize"));window.scrollTo({top:prev.scroll,behavior:"instant"});
  };
  paint();
  trail.onclick=e=>{if(e.target.closest("button"))window.pcBack();};
  $("pcChart").onclick=e=>{
    const id=e.target.dataset.jumpChart;
    if(id)$(id).scrollIntoView({block:"start"});
  };
  document.addEventListener("click",e=>{
    const b=e.target.closest(".tab-panel > .subtab-bar .subtab-btn");
    if(b)window.scrollTo({top:0,behavior:"instant"});
  });
})();
