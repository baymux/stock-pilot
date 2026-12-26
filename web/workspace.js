// 本机工作区。只有复制许可与成交登记需要服务器再次检查计划。
function strategyName(key) {
  return ({paired:"双池综合",stock_first:"双池先看 A 股",adaptive:"自动择策（A 股 + ETF）", ashare_steady:"A 股精选", etf_rotation:"ETF 轮动",
    watchlist:"仅自选", sequoia:"放量", short:"短线", mid:"中线", news:"新闻"})[key] || key;
}

function componentLabels(parts) {
  return Object.entries(parts || {}).map(([k,v]) => escapeHtml(strategyName(k)) + " " + v).join(" · ");
}

function loadHoldingSection(key) {
  if (key === "coach") loadHoldingsCoach();
  if (key === "events") loadAlertEvents();
  if (key === "paper" || key === "risk") loadBrokerState();
  if (key === "paper" || key === "automation") loadAutoTradeStatus();
}

function filterHoldings() {
  const filter = document.querySelector("#accountFilter .active").dataset.kind;
  const cards = document.querySelectorAll("#holdingCoachCards [data-book]");
  for (const card of cards) card.hidden = filter !== "all" && filter !== card.dataset.book;
  $("holdingCoachCards").querySelector(".book-empty")?.remove();
  if (cards.length && [...cards].every(c => c.hidden)) {
    $("holdingCoachCards").insertAdjacentHTML("beforeend", '<p class="book-empty muted">这个账户暂无持仓。</p>');
  }
}

function bindPlanActions(table, items) {
  const find = b => items.find(p => p.id === Number(b.dataset.id));
  table.querySelectorAll(".btn-plan-copy").forEach(b => b.onclick = async () => {
    b.disabled = true;
    const p = find(b), profile = state.profile;
    try {
      const r = await apiPost("/api/plans/copy", {plan_id:p.id,decision_id:p.decision_contract.decision_id,profile});
      if (!r.ok || state.profile !== profile || !b.isConnected) throw new Error(r.error || "请重新核验计划");
      await navigator.clipboard.writeText(r.text);
      showToast("已复制执行清单，请在券商核对并手动操作","ok");
    } catch (e) { showToast(e.message,"error"); loadOperationPlans(); }
    finally { b.disabled = false; }
  });
  table.querySelectorAll(".btn-plan-deviation").forEach(b => b.onclick = () => {
    const p = find(b);
    openHoldingModal("BUY",{code:p.code,name:p.name,deviation:p});
    $("hmDate").value = p.plan_date;
    $("hmDate").readOnly = $("hmCode").readOnly = $("hmName").readOnly = true;
    $("hmDeviation").checked = true;
    $("hmDeviationWrap").classList.add("hidden");
    $("hmQty").value = "";
    $("hmContext").textContent = "偏差补录 · 计划 #"+p.id+"。仅登记券商实际买入，须填写时间和原因。保存后原许可终止，保留成交与计划关联。";
  });
}

let reports = [];
function renderRecap() {
  const report = reports[$("recapDay").selectedIndex];
  if (!report) return;
  const labels = {BUY:"买入",ADD:"加仓",TRIM:"减仓",SELL:"清仓"};
  $("recapResult").innerHTML = `<div class="money-panel">实盘成交 ${report.fills} 笔　费用 ${fmtMoney(report.fees)}　已实现 ${fmtSignedMoney(report.realized)}
    ${report.unknown ? "（另有 "+report.unknown+" 笔成本未知）" : ""}　可用现金 ${fmtMoney(report.cash)}</div>
    <h3>下一交易日 · ${report.next_day || "日历待更新"}</h3>
    <p class="muted small">据 ${report.created_at} 的账本与行情自动整理。仅供条件复核，计划不会跨日生效。</p>` +
    (report.observation ? `<details><summary>当时观察 · 拦截 ${report.blocked} 只 · 未成交 ${report.not_filled.length} 只</summary>
      <button class="quiet" data-ref="${escapeHtml(report.observation)}">查看当时的建议和依据</button>
      ${report.not_filled.map(x=>`<p>${escapeHtml(x.code)}　${x.score} 分 · ${escapeHtml(x.reason)}</p>`).join("")}</details>`:"")+
    (report.rows.map(r => `<div class="review-line"><b>${escapeHtml(r.name)}　${r.code}</b>
      <span>${r.qty} 股 · ${r.price == null ? escapeHtml(r.quote.label) : "¥"+r.price}　${r.plan_id ? "计划 #"+r.plan_id : ""}</span>
      <div>${escapeHtml(r.next_action||"复核")} · ${escapeHtml(r.advice)}</div>
      ${r.prior?`<small>${escapeHtml(r.prior.day)} 当时建议 · ${escapeHtml(r.prior.advice)}　当时价格 ${r.prior.price??"待核"}</small>`:""}
      ${r.advice_id?`<button class="quiet" data-ref="${escapeHtml(r.advice_id)}">查看计划原建议</button>`:""}
      ${(r.intents||[]).map(i=>`<small>委托 ${escapeHtml(i.order_id)} · ${escapeHtml(i.label)} · 成交 ${i.filled}/${i.qty} 股</small>`).join("")}
      ${r.fills.map(l => `<small>#${l.id}　${escapeHtml(l.time)}　${labels[l.action]} ${l.qty} 股 × ¥${l.price} · 费 ${fmtMoney(l.fee)}
        ${l.plan_id ? "计划 #"+l.plan_id+" · 每股价差 "+l.deviation+" 元" : "独立登记"}
        ${l.source === "deviation" ? "偏差补录" : ""}　${escapeHtml(l.note || "")}</small>`).join("")}</div>`).join("") ||
       '<p class="muted">暂无实盘成交、持仓或待跟踪计划。</p>');
}

async function loadRecap() {
  $("recapResult").textContent = "正在核对计划、实盘流水和持仓…";
  try {
    const res = await apiGet("/api/review/recap");
    reports = res.history;
    $("recapDay").replaceChildren(...reports.map(r => new Option(r.day, r.day)));
    const target=state.recapTarget;
    delete state.recapTarget;
    if(target){
      $("recapDay").value=target;
      if($("recapDay").selectedIndex<0){$("recapResult").textContent=target+" 的历史复盘暂不可用";return;}
    }
    renderRecap();
  } catch (e) { $("recapResult").textContent = e.message; }
}

const jobStates = {partial:"部分数据缺失",waiting:"已启用", stopped:"急停", paused:"已暂停", closed:"休市等待", calendar:"日历未知", blocked:"已拦截", ok:"成功", failed:"失败或数据不全"};
function runsHtml(rows) {
  return rows.map(r => `<div class="run"><time>${r.at}</time> <b>${jobStates[r.state]}</b> · ${escapeHtml(r.note)} ${r.duration==null?"":r.duration+" 秒"} ${r.retry?" · 失败后重试":""}
    ${r.observation?`<div>开始 ${escapeHtml(r.started_at)} · 采集 ${escapeHtml(r.observation.captured)} · 有效 ${r.observation.valid}/${r.observation.total} · 新提醒 ${r.observation.new_alerts} 条</div><div>源报价 ${escapeHtml(r.observation.quote_start||"缺失")} 至 ${escapeHtml(r.observation.quote_end||"缺失")} · 分时最晚 ${escapeHtml(r.observation.minute_through||"缺失")}</div>`:""}
    ${(r.actions || []).map(a => `<div>${escapeHtml(a.code)} ${escapeHtml(a.name)} · ${({CHECK:"判断",SKIP:"跳过",ERROR:"失败",BLOCKED:"拦截",SELL:"模拟卖出",BUY:"模拟买入",STALE:"旧行情"})[a.event] || escapeHtml(a.event)} · ${escapeHtml(a.detail)}</div>`).join("")}</div>`).join("") ||
    '<div class="small muted">还没有执行记录</div>';
}
async function loadTimers(paperOnly=false) {
  try {
    const {jobs,watch_rules} = await apiGet("/api/schedules");
    const paper = jobs.filter(j=>j.switch === "auto_pilot_enabled").reverse();
    $("strategyRuns").innerHTML = paper.map(j => `<h4>${j.title} · ${jobStates[j.state]} · 每 ${j.interval} 秒</h4>
        ${runsHtml(j.runs.slice(0,1))}<details><summary>此前记录</summary>${runsHtml(j.runs.slice(1))}</details>`).join("");
    if (paperOnly) return;
    for (const el of document.querySelectorAll("[data-rule]")) el[el.type==="checkbox"?"checked":"value"] = watch_rules[el.dataset.rule];
    $("timerRows").innerHTML = jobs.map(j => `<article class="timer-row">
      <b>${j.title}<small style="display:block">北京 · ${j.next || "暂不运行"}</small></b><span>${jobStates[j.state]}</span>
      <label>每 <input type="number" min="${j.minimum}" max="86400" aria-label="${j.title}周期" data-timer="${j.field}" value="${j.interval}"> 秒</label>
      ${j.switch === "auto_pilot_enabled" ? '<button class="quiet" data-hold="automation">管理托管 ↗</button>' :
        `<label><input type="checkbox" data-timer="${j.switch}" ${j.enabled ? "checked":""}> 启用</label>`}
      <details ${j.key==="watch_auto" && j.runs.length ? "open":""}><summary>${j.runs.length ? j.runs[0].at+" · "+jobStates[j.runs[0].state] : "暂无记录"}　查看明细</summary>${runsHtml(j.runs)}</details></article>`).join("");
  } catch(e) { $(paperOnly ? "strategyRuns" : "timerRows").textContent = e.message; }
}
async function saveTimers() {
  const values = {};
  for (const input of document.querySelectorAll("[data-rule]")) {
    if (!input.reportValidity()) return;
    values[input.dataset.rule] = input.type==="checkbox"?input.checked:Number(input.value);
  }
  for (const input of document.querySelectorAll("[data-timer]")) {
    if (!input.reportValidity()) return;
    values[input.dataset.timer] = input.type === "checkbox" ? input.checked : Number(input.value);
  }
  const r = await apiPost("/api/schedules",values);
  if (r.ok) { await loadTimers(); if (state.activeTab==="desk") loadDesk(); if ($("htab-automation").classList.contains("active")) loadAutoTradeStatus(); }
  showToast(r.ok ? "已保存，后台按新周期运行" : r.error,r.ok ? "ok":"error");
}

let healthRequest = 0;
async function refreshHealth() {
  const serial = ++healthRequest;
  try {
    const r = await apiGet("/api/credentials");
    if (serial !== healthRequest) return;
    const bad = r.items.filter(x=>!["unknown","ok"].includes(x.state));
    $("healthWarning").hidden = !bad.length;
    $("healthWarning").textContent = bad.map(x=>x.name+" · "+x.label).join("　")+"　查看设置 →";
    $("keyRows").innerHTML = r.items.map(x => `<div class="key-row"><b>${escapeHtml(x.name)}</b>
      <span class="${x.state === "ok" ? "price-down" : x.state === "unknown" ? "muted":"price-up"}">${escapeHtml(x.label)}</span>
      <small>${x.at || "等待下次调用"}</small><button class="quiet" data-setting="${x.id.startsWith("model:") ? "llm" : x.id === "notify" ? "notify":"sources"}">管理 ↗</button></div>`).join("") ||
      '<p>暂无已配置凭据。使用公开行情无需密钥。</p>';
  } catch { $("keyRows").textContent = "未能读取状态，请刷新。"; }
}

let comparisonChart;
async function compareStrategies() {
  const box = $("compareResult"), days = $("compareDays").value;
  comparisonChart?.remove();
  comparisonChart = null;
  $("compareRun").disabled = $("compareDays").disabled = true;
  box.textContent = "正在对齐前复权行情，并逐日回放各策略…";
  try {
    const {data:d} = await apiGet("/api/paper/comparison?days="+days);
    const colors = ["#633bf3","#008c7a","#dd5b11","#2678d9","#d52a77","#008dbc","#987214","#6c778a","#2175ab","#b2513c"];
    box.innerHTML = `<div class="money-panel">${d.start} 至 ${d.end}　起点 ${fmtMoney(d.capital)}　共同样本 ${d.codes.length} 只　沪深 300 ETF 基准 ${fmtPct(d.rows[0].benchmark_return_pct)}</div>
      <div id="comparePlot"></div>
      <div class="table-card"><table class="data-table"><thead><tr><th>策略</th><th>A 股 / ETF 买入笔数</th><th>期末资产</th><th>扣费收益</th><th>最大回撤</th><th>胜率</th><th>已平仓</th><th>费用</th><th>换手</th><th>空仓日</th><th>未成交信号</th></tr></thead>
      <tbody>${d.rows.map((r,i)=>`<tr><td><b style="color:${colors[i]}">● ${r.label}</b></td><td>${r.stock_entries} / ${r.etf_entries}</td><td>${fmtMoney(r.final_equity)}</td><td class="${pctClass(r.total_return_pct)}">${fmtPct(r.total_return_pct)}</td>
      <td>${r.max_drawdown_pct}%</td><td>${r.win_rate == null ? "待积累" : r.win_rate+"%"}</td><td>${r.trade_count}</td><td>${fmtMoney(r.total_fees)}</td><td>${r.turnover_pct}%</td><td>${r.empty_days}</td><td>${r.unfilled}</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">按当前核心池与自选前 20 只回放，有样本选择偏差。采用历史技术信号，统一止盈 2%、止损 3%、最长持有 8 日，双池按日线技术分排序，未还原当时的新闻、分类研究分、分时额度和成交。图中净值以 1 为起点。</p>
      <p class="small muted">前复权数据不足，已排除 · ${d.excluded.join("、") || "无"}</p>
      <details><summary>分月费后收益</summary>${d.rows.map(r=>`<p>${r.label} · ${Object.entries(r.monthly).map(([m,n])=>m+" "+fmtPct(n)).join("　")}</p>`).join("")}</details>
      <details><summary>逐日择策依据</summary>${[...d.decisions].reverse().map(x=>`<p>${x.day} · ${escapeHtml(x.reason)}</p>`).join("")}</details>`;
    comparisonChart = LightweightCharts.createChart($("comparePlot"), {
      autoSize:true,layout:{attributionLogo:false,textColor:"#5d5879"},grid:{vertLines:{visible:false},horzLines:{color:"#efedf9"}}});
    d.rows.forEach((r,i) => {
      const series = comparisonChart.addLineSeries({color:colors[i],lineWidth:i===0?3:2,
        priceLineVisible:false,priceFormat:{type:"price",precision:4,minMove:0.0001}});
      series.setData(r.equity_curve.map(p=>({time:p.date,value:p.equity/d.capital})));
    });
    comparisonChart.timeScale().fitContent();
  } catch(e) {box.textContent="对比暂不可用 · "+e.message;}
  finally { $("compareRun").disabled = $("compareDays").disabled = false; }
}

async function lookupAnalysis(event) {
  event.preventDefault();
  const q = $("analysisQuery").value.trim(), out = $("analysisMatches");
  if (!q) return;
  const go = code => { out.replaceChildren(); state.currentCode = code; loadChartView(code,state.currentPeriod); };
  if (/^\d{6}$/.test(q)) return go(q);
  out.textContent = "查找中…";
  try {
    const {items} = await apiGet("/api/search?q="+encodeURIComponent(q));
    if ($("analysisQuery").value.trim() !== q) return;
    const exact = items.find(x=>x.name===q);
    if (exact || items.length===1) return go((exact || items[0]).code);
    out.replaceChildren();
    for (const x of items) {
      const b = document.createElement("button");
      b.type="button"; b.className="btn btn-secondary"; b.textContent=x.name+" "+x.code;
      b.onclick=()=>go(x.code); out.append(b);
    }
    if (!items.length) out.textContent="未找到匹配证券，请输入六位代码";
  } catch(e) { out.textContent=e.message; }
}

document.addEventListener("pilot-ready", () => {
  bindSubtabGroup("planSubtabs","ptab","ptab-",openPlanSection);
  $("analysisSearch").onsubmit = lookupAnalysis;
  $("analysisQuery").oninput = () => $("analysisMatches").replaceChildren();
  if ($("scoreSort")) $("scoreSort").onclick = () => {
    if (!state.lastScreen) return;
    state.ascending = !state.ascending;
    renderScreener(state.lastScreen);
  };
  $("accountFilter").onclick = e => {
    if (!e.target.dataset.kind) return;
    for (const b of $("accountFilter").querySelectorAll("button")) b.classList.toggle("active",b===e.target);
    filterHoldings();
  };
  $("cashSettings").onclick = () => openConfigCenter("accounts");
  $("fundSettings").onclick = () => { $("btnCloseConfig").click(); $("btnOpenRealAccModal").click(); };
  $("healthWarning").onclick = () => openConfigCenter("health");
  $("refreshRecap").onclick = loadRecap;
  $("recapDay").onchange = renderRecap;
  $("saveTimers").onclick = saveTimers;
  $("reloadTimers").onclick = () => loadTimers();
  $("compareRun").onclick = compareStrategies;
  $("compareDays").onchange = compareStrategies;
  document.addEventListener("click", e => {
    const b = e.target.closest("[data-hold],[data-setting]");
    if (!b) return;
    if (b.dataset.hold) { $("btnCloseConfig").click(); switchTab("holdings",b.dataset.hold); }
    else if (!$("configModal").classList.contains("hidden")) switchConfigSubtab(b.dataset.setting);
    else openConfigCenter(b.dataset.setting);
  });
  refreshHealth();
  setInterval(() => { if (!document.hidden) refreshHealth(); }, 60000);
  let lastWatch=Date.now()/1000;
  setInterval(async () => {
    if (document.hidden || state.activeTab!=="desk" || desk.edit) return;
    try {
      const batch = await apiGet("/api/desk/quotes?scheduled=1");
      if (state.activeTab!=="desk" || desk.edit) return;
      const changed = batch.watch_auto.latest?.at !== desk.auto?.latest?.at;
      if (!changed && batch.updated <= lastWatch) { drawWatchAuto(batch.watch_auto); return; }
      lastWatch=batch.updated;
      loadDesk(true,state.currentCode);
    } catch { /* 保留手动刷新与有效期保护 */ }
  },15000);
});
