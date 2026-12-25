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
        body=rows.length?`<div class="sp-picks">${rows.map(opportunity).join("")}</div>`:empty("暂无已核验的观察建议。可在市场异动或策略选股查看。");
      }else if(tab==="plans"){
        body=d.plans.map(r=>`<div class="pc-toolbar"><b>${esc(r.name)} · ${esc(r.code)}</b><span>${esc(r.plan_date)}　参考区间 ${num(r.buy_low,3)} – ${num(r.buy_high,3)}</span>${more("核对计划","plan/execute")}</div>`).join("")||empty("没有待核验计划。盘后可查看次日条件，开盘后再复核。");
      }else if(tab==="pending"){
        body=d.pending.map(r=>`<div class="pc-toolbar"><b>${esc(r.code)} · ${esc(r.label)}</b>成交 ${r.filled} / ${r.qty} 股 ${more("核对计划","plan/execute")}</div>`).join("")||empty("没有需核对的券商回执。复制计划不会登记成交。");
      }
      const tabs=[["positions","持仓待办",risks.length],["observe","观察建议",rows.length],["plans","待核验计划",d.plans.length],["pending","券商回执",d.pending.length]];
      target.innerHTML=`<div class="sp-lead"><div><h2>今日工作台</h2><span>${esc(d.job==="closed"?"休市 · 盘后回看":jobStates[d.job]||"等待检查")}　${esc(d.next?"下次盯盘 "+d.next:"未安排检查")}　${esc(run.at?"观察快照 "+run.at:"暂无观察快照")}</span></div>
        <div class="pc-toolbar"><span>实盘手记可用　<b>¥${num(d.account.cash)}</b></span><button type="button" data-setting="budget">预算试算</button></div></div>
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

  // 轻量内联渲染「新手预设」与「订单流日报」（原 studio.js 精简替代，零报错、零冗余主标签）
  const moneyFmt = (v) => (v == null || !Number.isFinite(Number(v)) ? "—" : "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  window.inlineStudio = async (key) => {
    const target = $(key === "quick" ? "rtab-quick" : "vtab-report");
    if (!target) return;
    const date = target.dataset.date || "";
    target.innerHTML = '<div class="sp-note">正在读取资料…</div>';
    try {
      if (key === "quick") {
        const res = await apiGet("/api/studio");
        const info = res.data || res;
        const presets = info.presets || {};
        target.innerHTML = `<h2>新手预设选股</h2>
          <p class="sp-note">基于最近观察样本快速筛选；每个预设均可自由调整阈值，缺失数据不计为命中。</p>` +
          Object.entries(presets).map(([k, [name, formula, value]]) => `
            <article>
              <h3>${esc(name)}</h3>
              <p class="sp-note">${esc(formula)}</p>
              <div class="sp-line">
                <label>阈值 <input id="inline-q-${esc(k)}" type="number" min="0" step="any" value="${esc(value)}" /></label>
                <button type="button" class="sp-primary" data-inline-quick="${esc(k)}">保存并筛选</button>
              </div>
              <div id="inline-qr-${esc(k)}" class="mt-6"></div>
            </article>`).join("");
        target.onclick = async (ev) => {
          const btn = ev.target.closest("[data-inline-quick]");
          if (!btn) return;
          const k = btn.dataset.inlineQuick;
          const val = Number($("inline-q-" + k)?.value || 0);
          const out = $("inline-qr-" + k);
          if (out) out.innerHTML = '<p class="sp-note">筛选中…</p>';
          try {
            const r = await apiPost("/api/studio/quick", { key: k, value: val });
            const d = r.data || r;
            const hits = d.hits || d.items || d.rows || [];
            if (out) {
              out.innerHTML = hits.length
                ? `<div class="sp-tags">${hits.map((x) => `<span>${esc(x.name || x.code)} (${esc(x.code)})</span>`).join("")}</div>`
                : `<p class="sp-note">${esc(d.message || "当前阈值下暂无命中标的，可适当放宽阈值重试。")}</p>`;
            }
          } catch (err) {
            if (out) out.innerHTML = `<p class="sp-note price-up">筛选失败：${esc(err.message)}</p>`;
          }
        };
      } else {
        const res = await apiGet("/api/studio/report" + (date ? "?day=" + encodeURIComponent(date) : ""));
        const r = res.data || res;
        const ctrl = `<div class="sp-line"><h2>订单流日报</h2><label>交易日 <input id="inlineReportDate" type="date" value="${esc(date || r.day || "")}" /></label></div>`;
        if (!r.records) {
          target.innerHTML = ctrl + `<article><p class="sp-note">${esc(r.day || date || "当日")} · ${esc(r.gap || "暂无可用成交分笔数据")}</p>
            <p class="sp-note">尚不能计算大额净买和行业排名，可切换到「收盘复盘与日记」查看指数与市场概况。</p></article>`;
        } else {
          target.innerHTML = ctrl + `<p class="sp-note">${esc(r.day)} · ${esc(r.records)} 笔 · 大额净买 ${esc(moneyFmt(r.net))} · ${esc(r.gap || "")}</p>` +
            (r.comparison ? `<p class="sp-note">${esc(r.comparison.day)} 同刻净额 ${esc(moneyFmt(r.comparison.net))} · 变化 ${esc(moneyFmt(r.comparison.delta))}</p>` : "") +
            (r.sections || []).map(([name, codes], i) => `<details><summary>${i + 1}. ${esc(name)} · ${esc((codes || []).length)} 只</summary>
              <div class="sp-tags mt-4">${(codes || []).map((c) => `<span>${esc(typeof c === "string" ? c : (c.name || c.code))}</span>`).join("")}</div></details>`).join("");
        }
        target.onchange = (ev) => {
          if (ev.target.id === "inlineReportDate") {
            target.dataset.date = ev.target.value;
            window.inlineStudio("report");
          }
        };
      }
    } catch (e) {
      target.innerHTML = `<div class="sp-note price-up">资料暂不可用：${esc(e.message || "请重试")}</div>`;
    }
  };
})();
