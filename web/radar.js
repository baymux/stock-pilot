function showRadarContext(context) {
  const el = $("radarContext");
  el.hidden = !context;
  if (!context) return;
  el.innerHTML = '<summary>盯盘快照 · '+escapeHtml(context.at)+' · '+escapeHtml(context.analysis)+'</summary>' +
    [context.summary,...context.evidence,...context.events.map(e=>e.at+" "+e.detail),"仅供复核，不产生交易许可。"].map(s=>"<div>"+escapeHtml(s)+"</div>").join("");
}

(() => {
  const area = $("radarArea"), body = $("radarBody"), status = $("radarStatus");
  const start = $("radarStart"), end = $("radarEnd"), limit = $("radarLimit");
  const esc = escapeHtml;
  const isLivePage = () => ["pulse","events","flow"].includes(page);
  const note = s => `<div class="rd-note">${esc(s)}</div>`;
  const empty = s => `<div class="rd-empty">${esc(s)}</div>`;
  const time = s => (s || "").slice(11,19);
  const tabs = (values, current, attr) => `<div class="rd-tabs">${values.map(([id,label]) =>
    `<button type="button" data-${attr}="${esc(id)}" aria-pressed="${current===id}">${esc(label)}</button>`).join("")}</div>`;
  let page = "overview", selected = "", pulse, archive, chart, observer, revision = 0, pending = 0;
  let board = "all", theme = "全部", eventKind = "全部", descending = true;
  const lists = new Map();
  function stock(r, key, codes, day="") {
    if (!lists.has(key)) lists.set(key, {codes:[...new Set(codes.filter(c => /^\d{6}$/.test(c)))], day});
    return `<button type="button" class="rd-stock" data-stock="${esc(r.code)}" data-list="${key}">
      <b>${esc(r.name || "查看个股")}</b><small>${esc(r.code)}</small></button>`;
  }
  function dispose() {
    observer?.disconnect();
    chart?.remove();
    observer = chart = null;
    lists.clear();
  }
  function render(html, keep=false) {
    const expanded = keep ? [...body.querySelectorAll("details[open]")].map(el=>el.dataset.key) : [];
    const opened = keep ? [...body.querySelectorAll('[data-flow][aria-expanded="true"]')].map(b=>b.dataset.flow) : [];
    const active = body.contains(document.activeElement) ? document.activeElement : null;
    body.innerHTML = html;
    for (const el of body.querySelectorAll("details")) el.open = expanded.includes(el.dataset.key);
    for (const button of body.querySelectorAll("[data-flow]")) {
      if (opened.includes(button.dataset.flow)) toggleFlow(button);
    }
    if (active) {
      const next = [...body.querySelectorAll("button,summary")].find(el =>
        el.tagName===active.tagName && el.dataset.flow===active.dataset.flow && el.textContent===active.textContent && el.closest("details")?.dataset.key===active.closest("details")?.dataset.key);
      next?.focus({preventScroll:true});
    }
  }
  function sources(title, html) {
    return `<details data-key="source" class="rd-details"><summary>${title}</summary>${html}</details>`;
  }
  function archiveInfo() {
    const {days,source,method} = archive;
    const covered = days.filter(d=>d.rows.length);
    const partial = days.some(d=>d.error || !d.rows.length || d.rows.some(r=>!r.industry || !r.concepts.length || !r.height));
    const label = days.length===1 && covered.length ? (days[0].provisional?"盘中快照":"日终数据") : `覆盖 ${covered.length}/${days.length} 日`;
    const stamp = covered.map(d=>d.fetched).filter(Boolean).sort().at(-1);
    status.textContent = [label,stamp && "采集 "+stamp.slice(5),partial && "部分缺失"].filter(Boolean).join(" · ");
    return sources("覆盖、缺口与来源",note(source)+note(method)+note("按交易日去重，每日单独比较。多日累计板数不等于连板高度。缺失不能当作零涨停。")+
      days.map(d=>{
        const missing = ["industry","concepts","height"].map(k=>d.rows.filter(r=>k==="concepts"?!r[k].length:!r[k]).length);
        return note(d.day+" · "+(d.fetched ? `${d.provisional?"盘中":"日终"} ${d.fetched} · ${d.rows.length} 只 · 行业/概念/高度缺失 ${missing.join("/")}` : "未覆盖")+(d.error?" · "+d.error:""));
      }).join(""));
  }
  const joint=()=>innerWidth>900&&["themes","boards"].includes(page);
  let ladderDay="";
  function boardRows(day) {
    const heights = new Map();
    for (const r of day.rows) {
      const h = String(r.height || 0);
      heights.set(h,(heights.get(h)||0)+1);
    }
    const label = h => h==="0" ? "待核验" : h==="1" ? "首板" : h+" 连板";
    const kinds = [...heights.keys()].sort((a,b)=>b-a);
    const rows = day.rows.filter(r=>board==="all" || (board==="multi" && r.height>1) || String(r.height||0)===board);
    const codes = rows.map(r=>r.code);
    const touch=day.touches||[];
    const stats=["封住","炸板","回封"].map(s=>s+" "+touch.filter(x=>x.status===s).length).join(" · ");
    return (touch.length?sources("触板样本 "+touch.length+" · "+stats,(touch.some(r=>r.exclusions)?note(touch.find(r=>r.exclusions).exclusions):"")+touch.map(r=>stock(r,"touch",touch.map(x=>x.code),day.day)+note(r.status+" · "+r.at+" · "+r.source)).join("")):note("触板样本未采集，炸板与回封数量待核"))+tabs([["all","全部 "+day.rows.length],["multi","连板 "+day.rows.filter(r=>r.height>1).length],...kinds.map(h=>[h,label(h)+" · "+heights.get(h)])],board,"height")+
      `<div class="rd-board rd-columns"><span>梯队</span><span>证券</span><span>行业 / 当日题材</span><span>最近封板</span></div>`+
      rows.map(r=>`<div class="rd-board rd-line">
        <b class="rd-level ${r.height>1?"high":""}">${r.height===1?"首板":r.height?r.height+" 板":"待核"}</b>
        ${stock(r,"boards",codes,day.day)}
        <div class="rd-reason">${esc(r.industry||"行业待核")}<small>${esc(r.concepts.join(" · ")||"题材待核")}</small>
        ${joint()?`<details data-key="basis-${r.code}"><summary>封板依据 · ${r.notices?.length?"有当日公告":"公告待核"}</summary>
        ${note("同花顺涨停池 · "+day.day+" "+r.time+" 最近封板，"+(r.pattern||"连板待核"))}
        ${note("当日题材 · "+(r.concepts.join("、")||"未披露"))}
        ${r.notices?.length?r.notices.map(n=>note("公告 · "+n.at+" "+n.title)).join(""):note("本机未收录当日公告，不能据此判断是否发布。")}
        ${note("推断 · 仅观察同题材是否聚集，不据此认定涨停原因。")}</details>`:""}</div>
        <div class="rd-right">${esc(r.time)}<small>${esc(r.pattern||"")}${r.opens==null?"":" · 开板 "+esc(r.opens)+" 次"}</small></div></div>`).join("");
  }
  function themes() {
    const hits = archive.hits.filter(h=>(theme==="全部"||h.kind===theme) && h.count>archive.threshold)
      .sort((a,b)=>b.count-a.count || b.day.localeCompare(a.day));
    const codes = new Set(hits.flatMap(h=>h.codes));
    const peak = hits[0]?.count || 1;
    const byDay = new Map(archive.days.map(d=>[d.day,new Map(d.rows.map(r=>[r.code,r]))]));
    return `<div class="rd-between">${tabs(["全部","行业","概念"].map(k=>[k,k]),theme,"theme")}
      <small>${hits.length} 项 · 去重 ${codes.size} 只</small></div>`+
      (hits.map((h,i)=>{
        const stocks = [...new Set(h.codes)].map(c=>byDay.get(h.day)?.get(c)).filter(Boolean);
        return `<details class="rd-theme" data-key="theme-${i}"><summary>
          <span class="rd-rank">${i+1}</span><div><b>${esc(h.name)}</b><small>${esc(h.kind)} · ${esc(h.day)}</small></div>
          <div class="rd-heat"><i style="width:${100*h.count/peak}%"></i></div><strong>${h.count} 只</strong>
          </summary><div class="rd-members">${stocks.map(r=>stock(r,"theme"+i,h.codes,h.day)).join("")}</div></details>`;
      }).join("") || empty(`已覆盖的日期中没有单日超过 ${archive.threshold} 只的${theme==="全部"?"板块":theme}`)+
        (archive.threshold>0?'<button class="rd-link" data-threshold="0">查看所有有涨停的板块</button>':""));
  }
  function showArchive() {
    dispose();
    const info = archiveInfo();
    const contents = !archive.days.some(d=>d.rows.length) ? empty("暂无可核验数据，请切换交易日") :
      joint()?`<div class="pc-joint">
        <section><h3>连板梯队 · ${esc(ladderDay)}</h3>
        ${archive.days.length>1?tabs(archive.days.map(d=>[d.day,d.day.slice(5)]),ladderDay,"ladder"):""}
        ${boardRows(archive.days.find(d=>d.day===ladderDay)||archive.days[0])}</section>
        <section><h3>板块热度 · 单日涨停超过 ${archive.threshold} 只</h3>${themes()}</section></div>`:
      page==="boards" ? boardRows(archive.days[0]) : themes();
    render(contents+info);
  }
  async function searchArchive(adjacent="",height="all") {
    const id=++revision;
    const date=adjacent || start.value;
    const until=(joint()||page==="themes") && !adjacent ? end.value || date : date;
    const threshold=joint()||page==="themes" ? limit.value : "0";
    $("rdPrev").disabled=$("rdNext").disabled=true;
    delete status.dataset.error;
    status.textContent="正在核验交易日…";
    body.replaceChildren();
    try {
      const result=await apiGet("/api/radar/history?"+new URLSearchParams({start:date,end:until,threshold}));
      if (id!==revision) return;
      archive=result;
      ladderDay=result.days.find(x=>x.rows.length)?.day||result.days[0]?.day;
      board=height;
      start.value=date || result.latest;
      if (adjacent) end.value="";
      start.max=end.max=result.latest;
      $("rdPrev").disabled=!result.previous;
      $("rdNext").disabled=!result.following;
      showArchive();
    } catch(e) {
      if(id===revision) {
        status.dataset.error="1";
        status.textContent=e.message;
      }
    }
  }
  function currency(n) {
    if (!Number.isFinite(n)) return "—";
    const a=Math.abs(n), unit=a>=1e8?"亿":a>=1e4?"万":"元";
    return (n>0?"+":n<0?"−":"")+(a/(unit==="亿"?1e8:unit==="万"?1e4:1)).toFixed(2)+unit+(unit==="元"?"":"元");
  }
  function toggleFlow(button) {
    const row=$("rdFlow"+button.dataset.flow);
    row.hidden=!row.hidden;
    button.setAttribute("aria-expanded",String(!row.hidden));
  }
  function dailyStatus(q){
    if(Number.isFinite(q.daily?.net))return q.daily_error?"旧记录":"可用";
    const reason=q.daily_error||"";
    if(/中断|超时|网络/.test(reason))return "连接中断或超时";
    if(/权限|拒绝/.test(reason))return "缺少权限";
    if(/限流/.test(reason))return "来源限流";
    if(/无已完成日/.test(reason))return "无已完成交易日数据";
    if(/未接入|无来源/.test(reason))return "无数据源";
    return reason?"来源异常":"未采集";
  }
  function verifiedTiers(q) {
    const f=q.flow;
    return !q.error && f?.kind==="tiers" && !!f.source_time && f.parts?.length===4 && Number.isFinite(f.net);
  }
  function fundsDetail(q) {
    const f=q.flow, c=q.minute_funds;
    if (verifiedTiers(q)) {
      return note(`新浪四档${f.primary_source_time?" · 个股页复核（原数据 "+f.primary_source_time+" 已过期）":""} · 源时间 ${f.source_time} · 采集 ${f.fetched} · 腾讯${f.alignment} ${f.aligned.join(" 至 ")}${f.review_only?" · 仅观察":""}`)+
        note(`流入 ${fmtMoney(f.incoming)} · 流出 ${fmtMoney(f.outgoing)} · 净额 ${fmtMoney(f.net)}`)+
        f.parts.map((p,i)=>note(`第 ${i+1} 档　流入 ${currency(p.incoming)}　流出 ${currency(p.outgoing)}　净额 ${currency(p.incoming-p.outgoing)}`)).join("");
    }
    const missing=note("四档缺失 · "+(q.error||q.flow_gap||(f?"旧记录缺少源时间":"待核实")));
    if (!c || c.kind!=="minute") return missing+(q.minute_funds_gap?note("分时累计 · "+q.minute_funds_gap):"");
    return missing+note(`独立资料 · 新浪分时累计 · 仅观察，不计入四档排行或判断 · 源时间 ${c.source_time} · 采集 ${c.fetched}`)+
      note(`累计流入 ${fmtMoney(c.incoming)} · 累计流出 ${fmtMoney(c.outgoing)} · 累计净额 ${fmtMoney(c.net)} · ${c.alignment}`);
  }
  function flowTable(quotes) {
    const valid = verifiedTiers;
    const values = quotes.filter(valid).map(q=>q.flow.net);
    const max = Math.max(1,...values.map(Math.abs));
    const rows=[...quotes].sort((a,b)=>Number(valid(b))-Number(valid(a)) ||
      (valid(a) ? (descending?b.flow.net-a.flow.net:a.flow.net-b.flow.net) : 0));
    const codes=rows.map(q=>q.code);
    const coverage=new Map();
    for(const q of rows)coverage.set(dailyStatus(q),(coverage.get(dailyStatus(q))||0)+1);
    const summary="东财主力净额 · 目标收盘日 "+(pulse.data.observation?.daily_day||"待核")+" · "+[...coverage].map(([k,n])=>k+" "+n+" 只").join("　");
    return note(summary+"。"+(pulse.data.daily_fallback?pulse.data.daily_fallback+"（仅股票）。":"")+"缺失项不记零，ETF 场内成交资金不代表申赎。")+`<div class="rd-between"><div class="rd-count"><b class="price-up">净流入 ${values.filter(v=>v>0).length}</b>
      <b class="price-down">净流出 ${values.filter(v=>v<0).length}</b><span>四档覆盖 ${values.length}/${quotes.length} · 缺失 ${quotes.length-values.length}</span></div>
      <button data-sort="net" class="rd-link">${descending?"切至流出优先":"切至流入优先"}</button></div>
      <table class="rd-flow"><thead><tr><th>证券</th><th aria-sort="${descending?"descending":"ascending"}">
      <button data-sort="net">各档净额 ${descending?"↓":"↑"}</button></th><th>收盘主力净额</th><th>明细</th></tr></thead><tbody>`+
      rows.map(q=>{
        const f=q.flow, h=q.daily, color=valid(q)?pctClass(f.net):"";
        const bar=valid(q)?`<div class="rd-meter"><i class="${color}" style="${f.net<0?"right":"left"}:50%;width:${Math.abs(f.net)/max*50}%"></i></div>`:"";
        return `<tr><td>${stock(q,"flow",codes)}</td><td class="${color}">${valid(q)?currency(f.net):"未核实"}${bar}
          <small>${valid(q)?"新浪 "+esc(time(f.source_time))+(f.review_only?" · 仅观察":""):esc(q.flow_gap||q.error||(f?"旧记录时刻待核":"待核"))}</small>${q.minute_funds?"<small>明细可查分时累计</small>":""}</td>
          <td class="${Number.isFinite(h?.net)?pctClass(h.net):""}">${currency(h?.net)}<small>${esc(h?.day?h.day+(q.daily_error?" · 旧记录":""):"待核")}</small></td>
          <td><button class="rd-expand" data-flow="${esc(q.code)}" aria-controls="rdFlow${esc(q.code)}" aria-label="${esc(q.name)}资金明细" aria-expanded="false">⌄</button></td></tr>
          <tr id="rdFlow${esc(q.code)}" hidden><td colspan="4">${fundsDetail(q)}
          ${h?note(`${h.source} · ${h.source_time||h.day} · 采集 ${h.fetched||"未记录"} · 主力净额 ${fmtMoney(h.net)}${h.large==null?"":"（大单 "+fmtMoney(h.large)+" + 超大单 "+fmtMoney(h.extra)+"）"}`):""}
          ${!h||q.daily_error?note("历史主力净额 · "+(q.daily_error||dailyStatus(q))):""}</td></tr>`;
      }).join("")+"</tbody></table>"+(!rows.length?empty("当前快照没有证券"):"");
  }
  function events(d) {
    const rows=d.events.filter(e=>!e.muted&&(eventKind==="全部"||e.kind===eventKind));
    const names=new Map(d.quotes.map(q=>[q.code,q.name]));
    const codes=[...new Set(rows.flatMap(e=>e.codes))];
    return `<div class="rd-between">${tabs(["全部","板块","个股"].map(k=>[k,k]),eventKind,"kind")}<small>${esc(d.day)} · ${rows.length} 条</small></div>`+
      (rows.map((e,i)=>{
        const members=e.codes.map(code=>({code,name:names.get(code)||d.names?.[code]||"查看"}));
        const sector=e.kind==="板块";
        return `<div class="rd-event ${sector?"sector":""}"><time>${esc(time(e.at))}<small>采集 ${esc(e.captured?time(e.captured):"待核")}</small></time>
          <div class="rd-event-main">${e.sources?.length?`<small>${esc(e.sources.join(" / "))}</small>`:""}
          ${members.filter(r=>d.quotes.some(q=>q.code===r.code&&q.points.some(p=>p.time===e.at.slice(0,16)))).slice(0,1).map(r=>`<button data-plot="${esc(r.code)}" data-minute="${esc(e.at.slice(11,16))}">定位分时</button>`).join("")}
          ${sector?`<details data-key="${esc(e.id)}"><summary><b>${esc(e.title)}</b>
          <small>${esc(e.detail)}</small></summary><div class="rd-members">${members.map(r=>stock(r,"sector"+i,e.codes)).join("")}</div></details>`:
          `${members.map(r=>stock({...r,name:e.title},"events",codes)).join("")}<small>${esc(e.detail)}</small>`}</div></div>`;
      }).join("")||empty("当前快照还没有此类异动"));
  }

  let targetMinute="",targetEvent="";
  function drawPlot(q) {
    const host=$("pulsePlot");
    if (!host || !q.points.length) return;
    chart=LightweightCharts.createChart(host,{
      width:host.clientWidth,height:host.clientHeight,
      layout:{attributionLogo:false,textColor:"#696483",fontSize:11},
      timeScale:{timeVisible:true,secondsVisible:false,minBarSpacing:0.1,borderVisible:false,tickMarkFormatter:t=>new Date(t*1000).toISOString().slice(11,16)},
      rightPriceScale:{borderVisible:false,entireTextOnly:true},grid:{vertLines:{visible:false},horzLines:{color:"#eeedf8"}}
    });
    const priceFormat={type:"price",precision:q.decimal,minMove:10**-q.decimal};
    const price=chart.addAreaSeries({lineColor:"#6040e9",topColor:"#9667ff55",bottomColor:"#956cff04",lineWidth:2,priceFormat});
    const avg=chart.addLineSeries({color:"#d87b10",lineWidth:1,priceLineVisible:false,lastValueVisible:false,priceFormat});
    const data=field=>q.points.map(p=>({time:toChartTime(p.time,"intraday"),value:p[field]}));
    price.setData(data("price"));avg.setData(data("avg_price"));
    price.createPriceLine({price:q.pre_close,color:"#978fae",lineWidth:1,title:"昨收"});
    const points=new Map(q.points.map(p=>[toChartTime(p.time,"intraday"),p]));
    const labels=new Map();
    for(const e of pulse.data.events){
      if(e.muted || !e.codes.includes(q.code) || !e.at.startsWith(q.trade_date))continue;
      const pt=q.points.find(p=>p.hm===e.at.slice(11,16));
      if(!pt)continue;
      const t=toChartTime(pt.time,"intraday");
      labels.set(t,[labels.get(t),e.title+" "+e.detail].filter(Boolean).join(" / "));
    }
    price.setMarkers([...labels.keys()].sort((a,b)=>a-b).map(time=>({time,position:"aboveBar",shape:"circle",color:"#e95b23"})));
    const readout=$("rdReadout");
    function inspect(p) {
      readout.textContent=`${p.hm}　价 ${fmtPrice(p.price,q.is_etf)}　均 ${fmtPrice(p.avg_price,q.is_etf)}　量 ${p.volume.toLocaleString("zh-CN")} ${q.volume_unit||"手"}`+(labels.has(toChartTime(p.time,"intraday"))?" · "+labels.get(toChartTime(p.time,"intraday")):"");
    }
    const pinned=q.points.find(p=>p.hm===targetMinute)||q.points.at(-1);
    inspect(pinned);
    const links=$("rdMarkers");
    links.replaceChildren();
    for(const [t,title] of labels){
      const b=document.createElement("button");
      b.textContent=points.get(t).hm+" · "+title;
      b.onclick=()=>jump(t);
      links.appendChild(b);
    }
    function jump(t){
      if(!points.has(t))return;
      inspect(points.get(t));
      if(!labels.has(t))return;
      targetEvent=q.code+" "+points.get(t).time;
      eventKind="全部";
      document.querySelector('[data-mtab="events"]').click();
    }
    chart.subscribeClick(e=>jump(e.time));
    chart.subscribeCrosshairMove(e=>inspect(points.get(e.time)||pinned));
    // 在实际布局尺寸上定范围，避免 autoSize 首帧按零宽计算后保留默认柱距。
    const current=chart;
    const fit=()=>{
      if (current!==chart || !host.clientWidth || !host.clientHeight) return;
      current.resize(host.clientWidth,host.clientHeight,true);
      const padding=Math.min(10,Math.max(1,q.points.length*20/host.clientWidth));
      current.timeScale().setVisibleLogicalRange({from:-padding,to:q.points.length});
    };
    observer=new ResizeObserver(fit);
    observer.observe(host);
    fit();
    if(targetMinute){
      chart.setCrosshairPosition(pinned.price,toChartTime(pinned.time,"intraday"),price);
      readout.scrollIntoView({block:"center"});
      targetMinute="";
    }
  }
  function quotePane(d,q) {
    if (!q) return empty("尚无报价，可展开关注输入代码");
    const codes=d.quotes.map(x=>x.code);
    const change=r=>r.last&&r.pre_close?(r.last/r.pre_close-1)*100:null;
    const chosen=d.events.filter(e=>!e.muted).find(e=>e.kind==="个股" && e.codes.includes(q.code)) || d.events.find(e=>!e.muted&&e.codes.includes(q.code));
    const basis=chosen ? time(chosen.at)+" · "+(chosen.kind==="板块"?chosen.title+" · ":"")+chosen.detail :
      q.evidence.find(item=>item.includes("5 分钟"));
    const rows=d.quotes.map(r=>`<button data-focus="${r.code}" aria-pressed="${r===q}">
      <b>${esc(r.name)}</b><span class="${pctClass(change(r))}">${r.error?"待核":fmtPct(change(r))}</span></button>`).join("");
    return `<div class="rd-market"><div class="rd-list">${rows}</div>
      <section class="rd-instrument"><div class="rd-between">${stock(q,"pulse",codes)}
        <strong class="${pctClass(change(q))}">${fmtPrice(q.last,q.is_etf)}　${fmtPct(change(q))}</strong></div>
        <div class="rd-signal">${esc(q.analysis)}${basis?`<small>${esc(basis)}</small>`:""}</div>
        ${q.error?note(q.error+" · 旧数据只供回看"):""}
        ${q.points.length?`<div class="rd-between rd-legend"><small>报价 ${esc(q.market_time.slice(5))}</small>
          <span>● 分时　<em>● 均价</em></span></div>
          <div id="pulsePlot" aria-label="分钟价格、均价与昨收"></div><small id="rdReadout"></small><div id="rdMarkers"></div>`:""}
        <details class="rd-details" data-key="evidence-${q.code}"><summary>查看判断依据 · ${esc(q.code)}</summary>
          ${q.evidence.map(note).join("")}</details></section></div>`;
  }
  const methods = {
    pulse:"腾讯分时。图中只画已完成的分钟，报价可能更早更新。曲线与分析仅供研究，不产生交易许可。",
    events:"板块显示同一行业或概念至少 3 只涨停的首次观察时间。个股记录连续封板，或连续 5 分钟涨跌达到 ±1%。保留当日最近 200 条。",
    flow:"新浪四档净额为各档流入减流出，显示资金源时间。相邻时点核对及 ETF 仅供观察。独立分时累计见明细，不计入四档。东财收盘主力净额为大单与超大单合计，各口径不可相加。"
  };
  function stale(s) {
    return s.job.state!=="waiting" ||
      Date.parse(s.now.replace(" ","T"))-Date.parse(s.data.at.replace(" ","T"))>(s.job.interval+30)*1000;
  }
  function renderPulse(keep=false) {
    const {data:d,job:j,runs}=pulse;
    const q=d.quotes.find(x=>x.code===selected)||d.quotes.find(x=>x.code===d.focus)||d.quotes[0];
    dispose();
    status.textContent=[stale(pulse)?"回看快照":"更新",d.at.slice(5)||d.at,
      j.state==="waiting"?`${j.interval} 秒`:jobStates[j.state],d.pool_error?"涨停池缺失":d.unverified?"标签未齐":""].filter(Boolean).join(" · ");
    const contents=page==="pulse"?quotePane(d,q):page==="events"?events(d):flowTable(d.quotes);
    const gaps=(d.interruptions||[]).map(g=>note("盯盘中断 "+g.start.slice(11)+"–"+g.end.slice(11)+" · 交易时段间隔 "+g.seconds+" 秒")).join("");
    const summary=page==="pulse"?`<section class="pc-monitor"><div><b>后台盯盘 · ${esc(jobStates[j.state]||"待核")}</b>盘中每 ${j.interval} 秒 · ${j.worker?.alive&&!j.worker.fault?"后台在线 "+esc(j.worker.at.slice(11)):"后台心跳待核"}</div>
      <div><b>监控 ${d.quotes.length} 只</b>自选 ${d.covered}/${d.watch_count} · 持仓 ${d.scope?.holdings?.length??"待核"} · 梯队前 3 与关注股去重</div>
      <div><b>上次 ${esc(runs[0]?.at||"尚未执行")}</b>下次 ${esc(j.next||"暂停或交易日待核")}</div>
      <details data-key="local"><summary>本机提醒 ${d.alerts?.length||0} 条 · 规则与执行记录</summary>
        ${note(methods.events)}${note("服务运行时独立采集，关闭网页不影响。盘中每轮失败后下周期自动重试。")}${note("仅本机留存，静音后停止新增提醒。已中断的时段不补发。")}
        ${runsHtml(runs)}
        ${(d.alerts||[]).map(a=>note(a.captured+" "+(a.live?"盘中":"回看")+" · "+a.title+" · "+a.detail)).join("")}</details></section>
      ${note((j.state==="waiting"?"盘中观察":"休市或暂停 · 仅供复盘")+"　"+d.summary)}
      ${runs[0]?.state==="failed"?note("上次失败 · "+runs[0].note):""}`:
      page==="events"?note("板块时间为首次观察，个股时间为封板或涨跌触发时刻。"+methods.events+" 聚集后可能分化，异动不代表买入信号。"):
      note(d.day+" · 盯盘样本 "+d.quotes.length+" 只。"+methods.flow+" 金额为人民币，净流入不代表后续上涨。");
    render(summary+gaps+contents+sources("数据来源与口径",note(methods[page])+note(d.summary)+
      note(d.pool_error||`同花顺涨停原因、东财行业与连板 · ${d.pool_at||"待采集"} · 标签或高度缺失 ${d.unverified} 只`)+
      note(`自选覆盖 ${d.covered}/${d.watch_count}，另含涨停梯队前 3 只及关注股。资金可能延迟，封板可能打开。`))+
      `<details class="rd-details" data-key="runs"><summary>自动执行记录 · ${esc(jobStates[j.state])}</summary>${runsHtml(runs)}</details>`,keep);
    if(page==="events"&&targetEvent){
      const item=[...body.querySelectorAll("[data-plot]")].find(b=>targetEvent===b.dataset.plot+" "+d.day+" "+b.dataset.minute);
      if(item){item.closest(".rd-event").classList.add("rd-marked");item.scrollIntoView({block:"center"});}
      targetEvent="";
    }
    if (page==="pulse" && q) {
      drawPlot(q);
      const active=body.querySelector('.rd-list [aria-pressed="true"]');
      if (active) {
        const parent=active.parentNode;
        parent.scrollLeft=active.offsetLeft-(parent.clientWidth-active.offsetWidth)/2;
        parent.scrollTop=active.offsetTop-(parent.clientHeight-active.offsetHeight)/2;
      }
    }
  }
  async function loadPulse(manual=false, quiet=false) {
    if (quiet && pending) return;
    const id=++revision, code=$("radarCode").value.trim();
    pending=id;
    if(!quiet) status.textContent="正在读取行情…";
    try {
      const res=await apiGet("/api/radar"+(manual?"?refresh=1&code="+encodeURIComponent(code):""));
      if (id!==revision) return;
      if (quiet && pulse?.data.at===res.data.at && pulse.job.state===res.job.state &&
          pulse.job.worker?.at===res.job.worker?.at && pulse.job.interval===res.job.interval && pulse.runs[0]?.at===res.runs[0]?.at &&
          stale(pulse)===stale(res) && !status.dataset.error) return;
      delete status.dataset.error;
      pulse=res;
      if (manual) {
        selected=code;
        $("rdTrack").open=false;
      }
      if (page==="pulse" && !$("rdTrack").open) $("radarCode").value=res.data.focus||"";
      $("clearRadar").hidden=!res.data.focus;
      renderPulse(quiet);
    } catch(e) {
      if(id===revision) {
        status.dataset.error="1";
        status.textContent=(body.childElementCount?"保留回看快照 · ":"")+"盯盘不可用 · "+e.message;
      }
    } finally { if(pending===id) pending=0; }
  }
  function setupTools() {
    const head=area.querySelector(".radar-head");
    head.querySelector("[data-setting]").textContent="定时设置";
    head.insertAdjacentHTML("beforeend",'<details id="rdTrack" hidden><summary>关注个股</summary></details>');
    $("rdTrack").append($("pulseForm"));
    $("pulseForm").hidden=false;
    $("pulseForm").querySelector(".btn").textContent="关注并刷新";
    $("radarCode").placeholder="六位代码";
    $("radarLimitLabel").firstChild.textContent="涨停数 > ";
    start.parentNode.firstChild.textContent="";
    start.setAttribute("aria-label","交易日");
    end.setAttribute("aria-label","截至日期（留空查单日）");
    limit.setAttribute("aria-label","单日涨停数严格大于");
    start.parentNode.insertAdjacentHTML("beforebegin",'<button type="button" aria-label="上个交易日" id="rdPrev">‹</button>');
    start.parentNode.insertAdjacentHTML("afterend",'<button type="button" aria-label="下个交易日" id="rdNext">›</button>');
    $("radarEndLabel").firstChild.textContent="至";
    $("archiveForm").insertAdjacentHTML("beforeend",'<button type="button" data-threshold="10" id="rdTen">＞10 只</button>');
    $("rdPrev").onclick=()=>searchArchive(archive.previous);
    $("rdNext").onclick=()=>searchArchive(archive.following);
    start.onchange=()=>{
      if (!start.value) return;
      if ((!joint()&&page==="boards") || end.value<start.value) end.value="";
      if (start.validity.valid) searchArchive();
    };
    end.onchange=()=>{if (end.validity.valid && start.value) searchArchive();};
    $("archiveForm").onsubmit=e=>{e.preventDefault();searchArchive();};
    $("pulseForm").onsubmit=e=>{e.preventDefault();loadPulse(true);};
    $("clearRadar").onclick=()=>{$("radarCode").value="";loadPulse(true);};
  }
  document.addEventListener("pilot-ready",()=>{
    setupTools();
    bindSubtabGroup("marketTabs","mtab","mtab-",key=>{
      page=key;
      revision++;
      pending=0;
      dispose();
      body.replaceChildren();
      area.hidden=!isLivePage()&&!["boards","themes"].includes(key);
      if(area.hidden) { window.dispatchEvent(new Event("resize")); return; }
      const button=document.querySelector(`#marketTabs [data-mtab="${key}"]`);
      $("radarTitle").textContent=joint()?"涨停与板块":button.textContent;
      if(joint()&&key==="themes"){
        button.classList.remove("active");
        document.querySelector('[data-mtab="boards"]').classList.add("active");
      }
      area.dataset.view=key;
      $("archiveForm").hidden=isLivePage();
      end.disabled=limit.disabled=!joint()&&key!=="themes";
      $("rdTrack").hidden=key!=="pulse";
      $("rdTrack").open=false;
      $("radarLimitLabel").hidden=$("radarEndLabel").hidden=$("rdTen").hidden=!joint()&&key!=="themes";
      if (key==="pulse") {
        const input=$("radarCode").value.trim();
        const code=button.dataset.focusCode || (input!==pulse?.data.focus ? input : "");
        delete button.dataset.focusCode;
        if (code) selected=code;
      }
      if (key==="themes" && button.dataset.theme) theme=button.dataset.theme;
      if (isLivePage()) loadPulse(); else searchArchive("",button.dataset.height||"all");
      delete button.dataset.height;
      delete button.dataset.theme;
    });
    area.addEventListener("click",e=>{
      const b=e.target.closest("button");
      if (!b) return;
      const action=b.dataset;
      if(action.plot){
        const tab=document.querySelector('[data-mtab="pulse"]');
        tab.dataset.focusCode=action.plot;
        targetMinute=action.minute;
        tab.click();
      } else if (action.stock) {
        const list=lists.get(action.list);
        if (list && typeof window.openMarketStock==="function") window.openMarketStock(action.stock,list.codes.slice(),list.day);
        else { state.currentCode=action.stock; switchTab("chart"); }
      } else if (action.focus) { selected=action.focus;renderPulse(); }
      else if (action.kind) { eventKind=action.kind;renderPulse(); }
      else if (action.ladder){ladderDay=action.ladder;board="all";showArchive();}
      else if (action.theme) { theme=action.theme;showArchive(); }
      else if (action.height) { board=action.height;showArchive(); }
      else if (action.threshold) { limit.value=action.threshold;searchArchive(); }
      else if (action.sort) { descending=!descending;renderPulse(true); }
      else if (action.flow) toggleFlow(b);
    });
    setInterval(()=>{if(!document.hidden && state.activeTab==="desk" && isLivePage()) loadPulse(false,true);},10000);
  });
})();
