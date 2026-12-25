// 行情首页与各榜单共用详情。只读预览不改变后台盯盘范围。
(() => {
  const esc = escapeHtml, home = $("mtab-overview"), modal = $("mvDetail");
  const empty = s => `<p class="mv-empty">${esc(s)}</p>`;
  const active = () => state.activeTab === "desk" && home.classList.contains("active");
  const pct = q => (q.last / q.pre_close - 1) * 100;
  const names = ["上证指数","深证成指","创业板指","沪深300"];
  const amount = v => (v>0?"+":"")+(Math.abs(v)>=1e8?(v/1e8).toFixed(2)+"亿":(v/1e4).toFixed(1)+"万");
  const historyFor = day => apiGet("/api/radar/history?threshold=0&start="+encodeURIComponent(day));
  let result, latest="", snapshot, indices, requested="", group="", kind="概念", minCount=0, feed="events";
  const expanded=new Set();
  let version=0, loading=false, lastRead=0;
  const day = () => result?.days[0].day;
  const historical = () => requested && requested !== result?.latest;
  const stock = (r, codes) => `<button class="mv-chip" data-codes="${esc(codes.join(","))}" data-code="${esc(r.code)}" title="${esc(r.code)} · ${esc(r.time)}">${esc(r.name)}</button>`;
  const select = (attr,value) => home.querySelectorAll("[data-"+attr+"]").forEach(b=>b.setAttribute("aria-pressed",b.dataset[attr]===value));

  function spark(q) {
    const values=q?.points?.map(p=>p.price);
    if (!values || values.length<2) return "";
    const low=Math.min(...values,q.pre_close), range=Math.max(...values,q.pre_close)-low || 1;
    const y=n=>(35-32*(n-low)/range).toFixed(1);
    const path=values.map((n,i)=>(i?"L":"M")+(100*i/(values.length-1)).toFixed(1)+" "+y(n)).join("");
    return `<svg aria-hidden="true" viewBox="0 0 100 38" preserveAspectRatio="none" class="${pctClass(pct(q))}">
      <path d="M0 ${y(q.pre_close)}H100" stroke="#adb0c6" stroke-dasharray="3 3"/>
      <path d="${path}V38H0Z" fill="currentColor" opacity=".09"/>
      <path d="${path}" stroke="currentColor" stroke-width="1.45" fill="none" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function drawIndices() {
    $("mvIndices").innerHTML=names.map((name,i)=>{
      const q=indices?.items[i];
      if (!q?.points || (day() && indices.day!==day())) return `<div>${name}<small>${indices?"暂无分时":"正在读取…"}</small></div>`;
      return `<button class="mv-index" data-index="${i}"><span>${esc(name)}<small>${q.error?"延迟":esc(q.market_time.slice(11,16))}</small></span>
        <strong class="${pctClass(pct(q))}">${fmtPrice(q.last)}</strong><b class="${pctClass(pct(q))}">${fmtPct(pct(q))}</b>${spark(q)}</button>`;
    }).join("");
  }
  function drawGroups() {
    select("kind",kind);
    const groups=(result?.hits||[]).filter(g=>g.kind===kind && g.count>minCount).slice(0,5);
    const chosen=groups.find(g=>g.name===group)||groups[0];
    group=chosen?.name||"";
    $("mvGroups").innerHTML=groups.map((g,i)=>`<button class="mv-bar" data-group="${esc(g.name)}" aria-pressed="${g===chosen}">
      <small>${i+1}</small><b>${esc(g.name)}</b><span><i style="width:${100*g.count/groups[0].count}%"></i></span><strong>${g.count} 只</strong></button>`).join("")
      ||empty(result?.days[0].error || (minCount>0?"没有涨停超过 "+minCount+" 只的"+kind+"，可调小筛选数量。":"暂无可核实的"+kind+"数据"));
    const members=chosen?result.days[0].rows.filter(r=>chosen.codes.includes(r.code)):[];
    $("mvMembers").innerHTML=chosen?`<div><b>${esc(chosen.name)}</b> · ${chosen.count} 只涨停</div>${chips(members,5,"members")}`:"";
  }
  function chips(rows,n,key) {
    const show=expanded.has(key);
    const codes=rows.map(r=>r.code);
    return rows.slice(0,show?rows.length:n).map(r=>stock(r,codes)).join("")+(codes.length>n?
      `<button class="mv-rest" data-expand="${key}" aria-expanded="${show}">${show?"收起":"+"+(codes.length-n)+" 只"}</button>`:"");
  }
  function drawPool() {
    const {rows,error,fetched,provisional}=result.days[0];
    const levels=[...new Set(rows.map(r=>r.height).filter(Boolean))].sort((a,b)=>b-a);
    const gap=rows.filter(r=>!r.height).length;
    $("mvDay").value=day();
    $("mvDay").max=result.latest;
    $("mvPrev").disabled=!result.previous;
    $("mvNext").disabled=!result.following;
    $("mvState").textContent=(historical()?"历史回看":provisional?"盘中快照":"收盘快照")+" · "+(error?"数据不完整":fetched?.slice(11,19)||day());
    $("mvInfo").textContent=[error, gap?gap+" 只连板数待核实":"",result.source,result.method,historical()?"":"指数来自腾讯分时，页面每分钟检查更新。"].filter(Boolean).join(" · ");
    const stats=[["涨停",rows.length],["首板",rows.filter(r=>r.height===1).length],["连板",rows.filter(r=>r.height>1).length],["最高板",levels[0]]];
    $("mvStats").innerHTML=stats.map(([label,n],i)=>`<button data-dest="boards" data-height="${["all","1","multi",levels[0]||"all"][i]}">${label}<b>${(!rows.length&&error || i&&gap===rows.length || n==null)?"—":n+(i===3?" 板":"")}</b></button>`).join("");
    $("mvLadderHint").textContent=gap?gap+" 只待核实":"按连板数";
    $("mvLadder").innerHTML=levels.slice(0,6).map(level=>{
      const list=rows.filter(r=>r.height===level);
      return `<div class="mv-level"><span><b>${level===1?"首板":level+" 板"}</b><small>${list.length} 只</small></span><div>${chips(list,4,"level"+level)}</div></div>`;
    }).join("")||empty(error||"暂无可核实的连板数据");
    drawGroups();
  }
  function drawWatchlist() {
    const list=[...desk.watch].sort(watchOrder);
    $("mvWatchTime").textContent=list.length?"共 "+list.length+" 只":"";
    $("mvWatch").innerHTML=list.slice(0,6).map(w=>{
      const q=desk.quotes[w.code], line=snapshot?.quotes.find(s=>s.code===w.code&&!s.error&&s.trade_date===q?.market_time?.slice(0,10));
      const label=q?.freshness?.label || "待更新";
      return `<button class="mv-wrow" data-code="${esc(w.code)}" data-codes="${esc(list.map(s=>s.code).join(","))}">
        <b>${esc(w.name)}<small>${esc(w.code)} · ${esc(label)}</small></b><span>${spark(line)}</span>
        <b>${fmtPrice(q?.price,w.is_etf)}</b><strong class="${pctClass(q?.pct)}">${fmtPct(q?.pct)}</strong></button>`;
    }).join("")||'<button class="mv-empty" data-dest="watch">添加自选或开启自动增减 ›</button>';
  }
  function drawFeed() {
    select("feed",feed);
    $("mvMore").dataset.dest=feed;
    $("mvFeedTime").textContent=snapshot?.at?.slice(11,16)||"";
    if (!snapshot || (day() && snapshot.day!==day())) {
      $("mvFeed").innerHTML=empty("盯盘快照暂不可用");
      return;
    }
    const target=$("mvFeed");
    if (feed==="events") {
      const names=new Map(snapshot.quotes.map(q=>[q.code,q.name]));
      const opened=new Set([...target.querySelectorAll("details[open]")].map(d=>d.dataset.id));
      const seen=new Set(),lastSeal=new Map(),events=[];
      for(const e of snapshot.events.filter(e=>!e.muted).sort((a,b)=>a.at.localeCompare(b.at))){
        const seal=e.kind==="个股"&&e.codes.length===1&&e.detail.startsWith("最近封板");
        const id=JSON.stringify([e.kind,e.at,[...e.codes].sort(),seal?"封板":e.title,seal?"":e.detail]);
        if(seen.has(id))continue;
        seen.add(id);
        const entry={event:e,description:e.detail};
        if(seal){
          const previous=lastSeal.get(e.codes[0]);
          const level=e.detail.replace(/^最近封板/,"");
          if(previous){
            previous.description=previous.description.replace(/^最近封板/,"较早封板记录");
            entry.description="封板时刻更新"+level+" · 上次 "+previous.event.at.slice(11,19);
          }
          lastSeal.set(e.codes[0],entry);
        }
        events.push(entry);
      }
      target.innerHTML=events.reverse().slice(0,6).map(({event:e,description})=>{
        const label=`<time datetime="${esc(e.at.replace(" ","T"))}">${esc(e.at.slice(11,19))}</time><span><b>${esc(e.title)}</b> ${esc(description)}</span>`;
        if(e.kind==="板块") {
          const members=e.codes.map(code=>stock({code,name:names.get(code)||snapshot.names?.[code]||code},e.codes)).join("");
          return `<details data-id="${esc(e.id)}" ${opened.has(e.id)?"open":""}><summary class="mv-event">${label}<b>⌄</b></summary>${members}</details>`;
        }
        return `<button class="mv-event" data-code="${esc(e.codes[0])}" data-codes="${esc(e.codes.join(","))}">${label}›</button>`;
      }).join("")||empty(snapshot.pool_error||(snapshot.events.length?"本轮异动已静音":"本轮未检测到异动"));
    } else {
      const rows=snapshot.quotes.filter(q=>!q.error && q.flow?.kind==="tiers" && q.flow.source_time && q.flow.parts?.length===4 && Number.isFinite(q.flow.net)).sort((a,b)=>b.flow.net-a.flow.net);
      target.innerHTML=rows.slice(0,6).map(q=>`<button class="mv-event" data-code="${esc(q.code)}" data-codes="${esc(rows.map(x=>x.code).join(","))}">
        <time title="新浪四档源时间 · 采集 ${esc(q.flow.fetched)}">${esc(q.flow.source_time.slice(11,19))}</time><b>${esc(q.name)}${q.flow.review_only?" · 仅观察":""}</b><strong class="${pctClass(q.flow.net)}">四档 ${amount(q.flow.net)}</strong></button>`).join("")||empty("盯盘标的暂无可核实的四档资金");
    }
  }
  function liveVisible(visible) {
    for(const id of ["mvIndices","mvWatchPanel","mvFeedPanel"]) $(id).hidden=!visible;
    $("mvRecent").hidden=visible;
  }
  async function refresh(date="",force=false) {
    const id=++version;
    const updating=day() && (!date || date===day()) && !historical();
    requested=date;
    loading=true;
    $("mvState").textContent="更新中…";
    $("mvRefresh").disabled=true;
    if (!updating) {
      if(date) $("mvDay").value=date;
      if (!date) $("mvDay").value="";
      expanded.clear();
      result=null;
      $("mvStats").replaceChildren();
      $("mvMembers").replaceChildren();
      $("mvGroups").innerHTML=$("mvLadder").innerHTML=empty("正在读取涨停池…");
      $("mvInfo").textContent=$("mvLadderHint").textContent="";
      $("mvPrev").disabled=$("mvNext").disabled=true;
    }
    liveVisible(!date);
    async function liveData() {
      const strip=apiGet("/api/radar/indices").catch(()=>({items:[]}));
      const pulse=apiGet("/api/radar"+(force?"?refresh=1&preserve_focus=1":"")).catch(()=>null);
      const drawStrip=strip.then(quotes=>{
        if (version!==id) return;
        indices=quotes;
        drawIndices();
      });
      const res=await pulse;
      if (version!==id) return;
      snapshot=res?.data;
      drawWatchlist();
      drawFeed();
      await drawStrip;
    }
    const live=!date?liveData():null;
    try {
      const data=await historyFor(date);
      if (id!==version) return;
      result=data;
      latest=data.latest;
      if (date===data.latest) requested="";
      liveVisible(!historical());
      drawPool();
      if (!historical()) {
        if (snapshot && snapshot.day!==day()) drawFeed();
        drawIndices();
        await (live||liveData());
      }
    } catch(err) {
      if (version!==id) return;
      $("mvState").textContent=(result?"保留上次快照 · ":"")+err.message;
      if (!result) $("mvGroups").innerHTML=$("mvLadder").innerHTML=empty("无法读取，请更换日期或重试");
    } finally {
      if (version===id) {
        lastRead=Date.now();
        loading=false;
        $("mvRefresh").disabled=false;
      }
    }
  }

  // 详情的同榜顺序固定在打开一刻。后台刷新不能改变正在浏览的下一只。
  let selection=[], position=0, onDate="", serial=0, chart, currentName;
  function dispose() {
    serial++;
    chart?.remove();
    chart=null;
    $("mvReadout").textContent="";
    $("mvPlot").replaceChildren();
  }
  function plot(points,daily,etf=false,base=0) {
    const host=$("mvPlot");
    host.replaceChildren();
    chart=LightweightCharts.createChart(host,{
      autoSize:true, layout:{attributionLogo:false,textColor:"#696786"},
      grid:{vertLines:{visible:false},horzLines:{color:"#eeedf7"}},
      rightPriceScale:{borderVisible:false,entireTextOnly:true,scaleMargins:{top:.1,bottom:.13}},
      timeScale:{borderVisible:false,timeVisible:!daily,secondsVisible:false,minBarSpacing:.2,allowBoldLabels:false}
    });
    const priceFormat={type:"price",precision:etf?3:2,minMove:etf ? .001 : .01};
    if(daily) {
      chart.addCandlestickSeries({priceFormat,upColor:"#dc345c",downColor:"#008564",borderVisible:false,
        wickUpColor:"#dc345c",wickDownColor:"#008564"}).setData(points);
    } else {
      const line=chart.addAreaSeries({priceFormat,lineColor:"#6445eb",topColor:"#dfd9ff",bottomColor:"#ffffff",lineWidth:2});
      line.setData(points.map(p=>({time:toChartTime(p.time,"intraday"),value:p.price})));
      line.createPriceLine({price:base,color:"#908da8",lineWidth:1,lineStyle:2,title:"昨收"});
    }
    const inspect=p=>{
      const price=v=>fmtPrice(v,etf);
      $("mvReadout").textContent=daily?
        p.time+"　开 "+price(p.open)+"　高 "+price(p.high)+"　低 "+price(p.low)+"　收 "+price(p.close):
        p.hm+"　价格 "+price(p.price)+(p.avg_price?"　均价 "+price(p.avg_price):"");
    };
    const byTime=new Map(points.map(p=>[daily?p.time:toChartTime(p.time,"intraday"),p]));
    chart.subscribeCrosshairMove(e=>inspect(byTime.get(e.time)||points.at(-1)));
    inspect(points.at(-1));
    chart.timeScale().fitContent();
    if(!daily) chart.timeScale().setVisibleLogicalRange({from:-2,to:points.length+1});
  }
  function quoteLine(value,change,label,etf) {
    $("mvQuote").innerHTML=`<strong class="${pctClass(change)}">${fmtPrice(value,etf)}　${fmtPct(change)}</strong><span>${esc(label)}</span>`;
  }
  async function preview() {
    dispose();
    const id=serial, code=selection[position], index=code.startsWith("@");
    const old=onDate && onDate!==latest;
    const row=onDate===day()?result?.days[0].rows.find(r=>r.code===code):null;
    currentName=row?.name || desk.watch.find(w=>w.code===code)?.name || (old?"":snapshot?.names?.[code]) || "";
    $("mvTitle").textContent=index?names[+code.slice(1)]:currentName+" "+code;
    $("mvPos").textContent=(position+1)+" / "+selection.length;
    $("mvBack").disabled=position===0;
    $("mvForward").disabled=position===selection.length-1;
    $("mvAnalyse").hidden=$("mvAdd").hidden=index;
    $("mvAnalyse").textContent=old?"看最新分析":"个股分析";
    $("mvAdd").textContent=desk.watch.some(w=>w.code===code)?"已自选":"＋ 自选";
    $("mvAdd").disabled=true;
    $("mvQuote").textContent=old?onDate+" · 读取历史日 K…":"正在读取分时…";
    $("mvPlot").innerHTML=empty("加载中…");
    const summary=row?[row.pattern,row.industry,...row.concepts].filter(Boolean):[];
    $("mvNotes").textContent=summary.join(" · ");
    if (!modal.open) modal.showModal();
    try {
      if(old) {
        const {data}=await apiGet("/api/analyze/"+code+"?period=1d");
        if(id!==serial) return;
        const bars=data.bars.filter(p=>p.time<=onDate).slice(-65);
        const close=bars.at(-1);
        if(close?.time!==onDate) throw new Error(onDate+" 日 K 暂缺");
        currentName=currentName||data.name;
        $("mvTitle").textContent=currentName+" "+code;
        quoteLine(close.close,close.pct,"日 K 截至 "+onDate,data.is_etf);
        plot(bars,true,data.is_etf);
      } else {
        const q=index?indices.items[+code.slice(1)]:(await apiGet("/api/radar/stock?code="+code)).quote;
        if(id!==serial) return;
        if(!q?.points?.length) throw new Error(q?.error||"暂无有效分时");
        if(onDate && onDate!==q.trade_date) throw new Error(onDate+" 当日分时暂缺");
        currentName=q.name;
        $("mvTitle").textContent=q.name+(index?"":" "+code);
        quoteLine(q.last,pct(q),(q.error?"延迟 · ":"")+"腾讯分时 · "+q.market_time,q.is_etf);
        plot(q.points,false,q.is_etf,q.pre_close);
        const notes=["昨收 "+fmtPrice(q.pre_close,q.is_etf),q.error,...summary];
        if(!index) notes.push(!q.error && q.flow?.kind==="tiers" && q.flow.source_time?
          "新浪四档 "+q.flow.source_time+" 净额 "+amount(q.flow.net)+(q.flow.review_only?" · 仅观察":""):"四档资金待核实");
        $("mvNotes").textContent=notes.filter(Boolean).join(" · ");
      }
    } catch(e) {
      if(id!==serial) return;
      $("mvQuote").textContent=e.message;
      $("mvPlot").innerHTML=empty("未取得可展示的行情");
    } finally {
      if(id===serial) $("mvAdd").disabled=!currentName || desk.watch.some(w=>w.code===code);
    }
  }
  function openList(code,codes,date) {
    selection=[...new Set(codes)];
    position=selection.indexOf(code);
    onDate=date;
    if(position>=0) preview();
  }
  window.openMarketStock=(code,codes=[],date="")=>{
    if(!/^\d{6}$/.test(code)) return;
    openList(code,codes.includes(code)?codes.filter(c=>/^\d{6}$/.test(c)):[code],date);
  };
  $("mvClose").onclick=()=>modal.close();
  modal.onclose=dispose;
  modal.onclick=e=>{
    const rect=modal.getBoundingClientRect();
    if(e.target===modal&&(e.clientX<rect.left||e.clientX>rect.right||e.clientY<rect.top||e.clientY>rect.bottom)) modal.close();
  };
  $("mvBack").onclick=()=>{if(position>0){position--;preview();}};
  $("mvForward").onclick=()=>{if(position<selection.length-1){position++;preview();}};
  modal.onkeydown=e=>{
    if(e.key==="ArrowRight"||e.key==="ArrowLeft") {
      e.stopPropagation();e.preventDefault();
      $(e.key==="ArrowRight"?"mvForward":"mvBack").click();
    }
  };
  $("mvAnalyse").onclick=()=>{
    state.currentCode=selection[position];
    modal.close();
    switchTab("chart");
  };
  $("mvAdd").onclick=async()=>{
    const id=serial;
    $("mvAdd").disabled=true;
    try {
      const r=await apiPost("/api/watchlist",{code:selection[position],name:currentName});
      if(!r.ok) throw new Error(r.error||"添加失败");
      if(id===serial) $("mvAdd").textContent="已自选";
      loadDesk();
    } catch(e) {
      if(id===serial){$("mvAdd").disabled=false;$("mvNotes").textContent=e.message;}
    }
  };
  home.onclick=e=>{
    const b=e.target.closest("button");
    if(!b) return;
    const data=b.dataset;
    if(data.code) window.openMarketStock(data.code,data.codes.split(","),b.closest("#mvLadder,#mvMembers")?day():"");
    if(data.index) openList("@"+data.index,indices.items.flatMap((q,i)=>q.points?["@"+i]:[]),"");
    if(data.expand) {
      const key=data.expand;
      if(expanded.has(key)) expanded.delete(key); else expanded.add(key);
      drawPool();
    }
    if(data.kind||data.group) {
      expanded.delete("members");
      if(data.kind) kind=data.kind;
      if(data.group) group=data.group;
      drawGroups();
    }
    if(data.feed){feed=data.feed;drawFeed();}
    if(data.dest) {
      const target=document.querySelector('#marketTabs [data-mtab="'+data.dest+'"]');
      if(data.dest==="themes") target.dataset.theme=kind;
      if(data.height) target.dataset.height=data.height;
      if(["themes","boards"].includes(data.dest)) {
        $("radarStart").value=day()||requested;
        $("radarEnd").value="";
        $("radarLimit").value=String(minCount);
      }
      target.click();
      window.scrollTo(0,0);
    }
  };
  $("accountToggle").onclick=()=>{
    const shown=$("accountStrip").classList.toggle("expanded");
    $("accountToggle").setAttribute("aria-expanded",shown);
    if(shown) window.scrollTo(0,0);
  };
  $("mvPrev").onclick=()=>refresh(result.previous);
  $("mvNext").onclick=()=>refresh(result.following);
  $("mvDay").onchange=()=>refresh($("mvDay").value);
  $("mvRecent").onclick=()=>refresh();
  const mvMinEl = $("mvMinCount");
  if (mvMinEl) {
    const applyMinCount = () => {
      const v = parseInt(mvMinEl.value, 10);
      minCount = Number.isFinite(v) && v >= 0 ? v : 0;
      expanded.delete("members");
      drawGroups();
    };
    mvMinEl.addEventListener("input", applyMinCount);
    mvMinEl.addEventListener("change", applyMinCount);
  }
  $("mvRefresh").onclick=()=>{if(!historical()) loadDesk(true);refresh(requested,true);};
  window.addEventListener("desk-watch-update",drawWatchlist);
  function tick() {
    if(active()&&!modal.open&&!document.hidden&&!loading&&!historical()&&Date.now()-lastRead>=59000) refresh();
  }
  document.addEventListener("pilot-ready",()=>{
    drawIndices();
    drawWatchlist();
    $("mvFeed").innerHTML=empty("正在读取盯盘快照…");
    tick();
    document.querySelector('[data-mtab="overview"]').addEventListener("click",tick);
    document.addEventListener("visibilitychange",tick);
    setInterval(tick,5000);
  });
})();
