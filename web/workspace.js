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
  const realized = Number(report.realized || 0);
  const pnlCls = realized > 0 ? "v5-up" : realized < 0 ? "v5-down" : "";
  const kpisHtml = `
    <div class="v6-recap-kpis">
      <div class="v6-recap-kpi"><small>实盘成交</small><b>${report.fills} 笔</b><span>${report.unknown ? `另有 ${report.unknown} 笔成本未知` : "已自动核对流水"}</span></div>
      <div class="v6-recap-kpi"><small>累计手续费</small><b>${fmtMoney(report.fees)}</b><span>含印花税与过户费口径</span></div>
      <div class="v6-recap-kpi"><small>已实现盈亏</small><b class="${pnlCls}">${fmtSignedMoney(report.realized)}</b><span>按已平仓成交统计</span></div>
      <div class="v6-recap-kpi"><small>当前可用现金</small><b class="v5-blue">${fmtMoney(report.cash)}</b><span>实盘手工记账余额</span></div>
    </div>`;
  const obsHtml = report.observation
    ? `<details class="v6-recap-obs"><summary>当时观察记录 · 拦截 ${report.blocked} 只 · 未成交 ${report.not_filled.length} 只</summary>
        <div class="v6-recap-obs-body">
          <button type="button" class="bw-refresh" data-ref="${escapeHtml(report.observation)}">查看当时建议与依据 ›</button>
          ${report.not_filled.map((x) => `<div class="small muted">${escapeHtml(x.code)} · ${x.score} 分 · ${escapeHtml(x.reason)}</div>`).join("")}
        </div>
      </details>`
    : "";
  const cardsHtml = (report.rows || []).map((r) => {
    const adviceTxt = String(r.advice || "");
    const actTxt = String(r.next_action || "复核");
    const isInvalid = /失效|停牌|旧行情|暂停判断/.test(adviceTxt + actTxt);
    const isBuy = /买入|低吸/.test(adviceTxt + actTxt) && !isInvalid;
    const toneCls = isInvalid ? "is-caution" : isBuy ? "is-good" : "is-soft";
    const statusLabel = isInvalid ? "已失效·需重核" : isBuy ? "待核对买点" : actTxt;
    const pxText = r.price == null ? escapeHtml(r.quote?.label || "历史收盘") : "¥" + r.price;
    const fillsHtml = (r.fills || []).map((l) => `<div class="v6-recap-meta">#${l.id} · ${escapeHtml(l.time)} · ${labels[l.action] || l.action} ${l.qty} 股 × ¥${l.price} · 费 ${fmtMoney(l.fee)}${l.plan_id ? ` · 计划 #${l.plan_id} 价差 ${l.deviation} 元` : " · 独立登记"}${escapeHtml(l.note ? " · " + l.note : "")}</div>`).join("");
    const intentsHtml = (r.intents || []).map((i) => `<div class="v6-recap-meta">委托 ${escapeHtml(i.order_id)} · ${escapeHtml(i.label)} · 成交 ${i.filled}/${i.qty} 股</div>`).join("");
    return `<article class="v6-recap-card ${isInvalid ? "is-invalid" : ""}">
      <div class="v6-recap-card-head">
        <div class="v6-recap-title">
          <b>${escapeHtml(r.name)}</b>
          <span class="v6-code-pill">${escapeHtml(r.code)}</span>
          ${r.plan_id ? `<span class="bw-pill is-soft">计划 #${r.plan_id}</span>` : ""}
          <span class="bw-pill ${toneCls}">${escapeHtml(statusLabel)}</span>
          <span class="small muted">${r.qty} 股 · ${pxText}</span>
        </div>
        <div class="v6-recap-btns">
          <button type="button" class="bw-refresh" data-recap-chart="${escapeHtml(r.code)}">看图体检 ›</button>
          <button type="button" class="btn btn-secondary btn-sm" data-recap-replan="${escapeHtml(r.code)}">重新核验计划</button>
        </div>
      </div>
      <div class="v6-recap-advice">${escapeHtml(actTxt)} · ${escapeHtml(adviceTxt)}</div>
      ${r.prior ? `<div class="v6-recap-meta">${escapeHtml(r.prior.day)} 当时建议：${escapeHtml(r.prior.advice)}（参考价 ${r.prior.price ?? "待核"}）</div>` : ""}
      ${r.advice_id ? `<button type="button" class="bw-refresh" style="margin-top:6px" data-ref="${escapeHtml(r.advice_id)}">查看计划原建议</button>` : ""}
      ${intentsHtml}${fillsHtml}
    </article>`;
  }).join("") || `<div class="v6-recap-empty"><p class="muted">暂无实盘成交、持仓或待跟踪计划。</p><button type="button" class="btn btn-primary btn-sm" id="v6RecapGoPool">去实盘计划 →</button></div>`;

  const host = $("recapResult");
  host.innerHTML = `${kpisHtml}
    <div class="v6-recap-sec-head">
      <h3>下一交易日 · ${escapeHtml(report.next_day || "日历待更新")}</h3>
      <span class="muted small">据 ${escapeHtml(report.created_at || "")} 的账本与行情整理 · 计划不跨日生效，开盘前请重新核验</span>
    </div>
    ${obsHtml}
    <div class="v6-recap-list">${cardsHtml}</div>`;
  host.querySelectorAll("[data-recap-chart]").forEach((btn) => {
    btn.onclick = () => {
      state.currentCode = btn.dataset.recapChart;
      if (typeof switchTab === "function") switchTab("desk", "watch");
    };
  });
  host.querySelectorAll("[data-recap-replan]").forEach((btn) => {
    btn.onclick = () => {
      const code = btn.dataset.recapReplan;
      if (typeof switchTab === "function") switchTab("plan", "execute");
      const inp = document.getElementById("planCode");
      if (inp) {
        inp.value = code;
        inp.dispatchEvent(new Event("input"));
        document.getElementById("planPreview")?.click();
      }
    };
  });
  document.getElementById("v6RecapGoPool")?.addEventListener("click", () => {
    if (typeof switchTab === "function") switchTab("plan", "execute");
  });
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
  const go = code => { out.replaceChildren(); state.currentCode = code; switchTab("desk", "watch"); };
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
  if ($("analysisSearch")) $("analysisSearch").onsubmit = lookupAnalysis;
  if ($("analysisQuery")) $("analysisQuery").oninput = () => $("analysisMatches")?.replaceChildren();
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
});
