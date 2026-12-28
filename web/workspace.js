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
  }).join("") || `<div class="v6-recap-empty"><p class="muted">暂无实盘成交、持仓或待跟踪计划。</p><button type="button" class="btn btn-primary btn-sm" id="v6RecapGoPool">去策略选股池生成计划 →</button></div>`;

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
      if (typeof switchTab === "function") switchTab("chart");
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
    if (typeof switchTab === "function") switchTab("recommend", "pool");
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

const jobStates = {partial:"部分缺失",waiting:"已启用", stopped:"急停", paused:"已暂停", closed:"休市等待", calendar:"日历未知", blocked:"已拦截", ok:"成功", failed:"失败或不全"};
const MODULE_ICONS = {desk:"📊", selection:"🎯", watch:"⭐", holdings:"💼", review:"📝"};
let lastScheduleData = null;
let selectionDraft = null;
let selectionDirty = false;
let timerHistoryModalEl = null;
let timerHistoryKey = "";

function stateTone(st) {
  if (st === "waiting" || st === "ok") return "is-on";
  if (st === "closed" || st === "calendar") return "is-closed";
  if (st === "stopped" || st === "blocked" || st === "failed") return "is-stopped";
  return "is-paused";
}
function runsHtml(rows) {
  return rows.map(r => `<div class="run"><time>${escapeHtml(r.at || "")}</time> <b>${escapeHtml(jobStates[r.state] || r.state || "")}</b> · ${escapeHtml(r.note || "")} ${r.duration==null?"":r.duration+" 秒"} ${r.retry?" · 失败后重试":""}
    ${r.observation?`<div>开始 ${escapeHtml(r.started_at)} · 采集 ${escapeHtml(r.observation.captured)} · 有效 ${r.observation.valid}/${r.observation.total} · 新提醒 ${r.observation.new_alerts} 条</div><div>源报价 ${escapeHtml(r.observation.quote_start||"缺失")} 至 ${escapeHtml(r.observation.quote_end||"缺失")} · 分时最晚 ${escapeHtml(r.observation.minute_through||"缺失")}</div>`:""}
    ${(r.actions || []).map(a => `<div>${escapeHtml(a.code)} ${escapeHtml(a.name)} · ${({CHECK:"判断",SKIP:"跳过",ERROR:"失败",BLOCKED:"拦截",SELL:"模拟卖出",BUY:"模拟买入",STALE:"旧行情"})[a.event] || escapeHtml(a.event)} · ${escapeHtml(a.detail)}</div>`).join("")}</div>`).join("") ||
    '<div class="small muted">还没有执行记录</div>';
}
function allScheduledJobs(data) {
  const list = [...(data?.jobs || [])];
  if (data?.selection_schedule) list.push(data.selection_schedule);
  return list;
}
function ensureTimerHistoryModal() {
  if (timerHistoryModalEl && timerHistoryModalEl.isConnected) return timerHistoryModalEl;
  const host = document.createElement("div");
  host.id = "timerHistoryModal";
  host.className = "tm-h-backdrop";
  host.hidden = true;
  host.addEventListener("click", (e) => {
    if (e.target === host) { closeTimerHistoryModal(); return; }
    const b = e.target.closest("button");
    if (!b) return;
    if ("tmClose" in b.dataset) closeTimerHistoryModal();
    else if ("tmRefresh" in b.dataset) {
      loadTimers().then(() => { if (timerHistoryKey) openTimerHistoryModal(timerHistoryKey); });
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && timerHistoryModalEl && !timerHistoryModalEl.hidden) closeTimerHistoryModal();
  });
  document.body.appendChild(host);
  timerHistoryModalEl = host;
  return host;
}
function closeTimerHistoryModal() {
  timerHistoryKey = "";
  if (timerHistoryModalEl) timerHistoryModalEl.hidden = true;
}
function openTimerHistoryModal(jobKey) {
  const job = allScheduledJobs(lastScheduleData).find(x => x.key === jobKey);
  if (!job) return;
  timerHistoryKey = jobKey;
  const host = ensureTimerHistoryModal();
  const runs = Array.isArray(job.runs) ? job.runs : [];
  const okN = runs.filter(r => r.state === "ok").length;
  const failN = runs.filter(r => r.state === "failed" || r.state === "partial").length;
  const latestDur = runs[0]?.duration != null ? runs[0].duration + " 秒" : "—";
  const actionLabels = {CHECK:"判断",SKIP:"跳过",ERROR:"失败",BLOCKED:"拦截",SELL:"模拟卖出",BUY:"模拟买入",STALE:"旧行情",ADD:"加入",REMOVE:"移出"};
  const itemsHtml = runs.length ? runs.map(r => {
    const tone = stateTone(r.state);
    const acts = (r.actions || []).map(a =>
      `<div class="tm-h-act"><b>${escapeHtml(a.name || "")} ${escapeHtml(a.code || "")}</b><span class="tm-h-ev">${escapeHtml(actionLabels[a.event] || a.event)}</span><span>${escapeHtml(a.detail || "")}</span></div>`
    ).join("");
    const obs = r.observation ? `<div class="tm-h-obs">开始 ${escapeHtml(r.started_at || "")} · 采集 ${escapeHtml(r.observation.captured || "")} · 有效 ${r.observation.valid}/${r.observation.total} · 新提醒 ${r.observation.new_alerts} 条（源报价 ${escapeHtml(r.observation.quote_start||"缺失")} ~ ${escapeHtml(r.observation.quote_end||"缺失")}）</div>` : "";
    const failedList = (r.failed && r.failed.length) ? `<div class="tm-h-obs tm-h-warn">缺失标的：${escapeHtml(r.failed.join("、"))}</div>` : "";
    return `<article class="tm-h-item">
      <div class="tm-h-row">
        <span class="tm-pill ${tone}">${escapeHtml(jobStates[r.state] || r.state || "")}</span>
        <time>${escapeHtml(r.at || "")}</time>
        ${r.duration != null ? `<small class="tm-h-dur">耗时 ${r.duration}s</small>` : ""}
        ${r.retry ? `<span class="tm-h-retry">失败后重试</span>` : ""}
      </div>
      <p class="tm-h-note">${escapeHtml(r.note || "")}</p>
      ${obs}${failedList}${acts ? `<div class="tm-h-acts">${acts}</div>` : ""}
    </article>`;
  }).join("") : `<div class="tm-h-empty">暂无运行记录（任务将在交易时段触发后自动记录）</div>`;
  host.innerHTML = `<div class="tm-h-modal" role="dialog" aria-modal="true" aria-label="${escapeHtml(job.title)} 运行历史">
    <header class="tm-h-head">
      <div>
        <div class="tm-h-badges"><span class="tm-mod-tag">${MODULE_ICONS[job.module] || "•"} ${escapeHtml(job.module_label || "")}</span><span class="tm-pill ${stateTone(job.state)}">${escapeHtml(jobStates[job.state] || job.state || "")}</span></div>
        <h3>${escapeHtml(job.title)} · 运行历史</h3>
        <small>${escapeHtml(job.what || "")}</small>
      </div>
      <div class="tm-h-hbtns">
        <button type="button" class="btn btn-secondary btn-sm" data-tm-refresh>↻ 刷新</button>
        <button type="button" class="tm-h-x" data-tm-close aria-label="关闭">✕</button>
      </div>
    </header>
    <div class="tm-h-kpis">
      <div><small>累计记录</small><b>${runs.length}</b></div>
      <div><small>成功次数</small><b class="price-down">${okN}</b></div>
      <div><small>失败 / 不全</small><b class="${failN?"price-up":""}">${failN}</b></div>
      <div><small>最近耗时</small><b>${escapeHtml(latestDur)}</b></div>
    </div>
    <div class="tm-h-list">${itemsHtml}</div>
  </div>`;
  host.hidden = false;
}
function renderSelectionCard(sel) {
  if (!sel) return "";
  if (!selectionDraft) {
    selectionDraft = {enabled: Boolean(sel.enabled), times: [...(sel.times || [])]};
    selectionDirty = false;
  }
  const latest = sel.runs?.[0];
  const timeChips = selectionDraft.times.map((t, i) =>
    `<span class="tm-time-chip"><input type="time" data-sel-time="${i}" value="${escapeHtml(t)}" aria-label="筛选时刻 ${i+1}"><button type="button" class="tm-time-del" data-sel-del="${i}" title="移除时刻" ${selectionDraft.times.length<=1?"disabled":""}>×</button></span>`
  ).join("");
  return `<article class="tm-card">
    <div class="tm-card-head">
      <div class="tm-card-title"><b>${escapeHtml(sel.title)}</b><span class="tm-pill ${stateTone(sel.state)}">${escapeHtml(jobStates[sel.state] || sel.state)}</span></div>
      <label class="tm-toggle"><input type="checkbox" id="selTimerEnabled" ${selectionDraft.enabled?"checked":""}> 启用</label>
    </div>
    <div class="tm-what"><span>运行内容</span><p>${escapeHtml(sel.what)}</p></div>
    <div class="tm-meta">
      <span>运行时段：${escapeHtml(sel.window)}</span>
      <span>下次运行：${escapeHtml(sel.next || "暂不运行")}</span>
    </div>
    <div class="tm-times-row">
      <span class="tm-times-lbl">每日时刻</span>
      <div class="tm-times">${timeChips}<button type="button" class="tm-time-add" id="selAddTime" ${selectionDraft.times.length>=10?"disabled":""}>＋ 添加</button></div>
    </div>
    <div class="tm-foot">
      <span class="tm-last">${latest ? `最近：${escapeHtml(latest.at)} · <b class="tm-st-${escapeHtml(latest.state)}">${escapeHtml(jobStates[latest.state] || latest.state)}</b> · ${escapeHtml(latest.note)}` : "最近：暂无执行记录"}</span>
      <button type="button" class="tm-hist-btn" data-timer-history="selection_pool">📜 运行历史 (${(sel.runs || []).length})</button>
    </div>
  </article>`;
}
function renderJobCard(j, watchRules) {
  const latest = j.runs?.[0];
  const rightCtrl = j.switch === "auto_pilot_enabled"
    ? `<label class="tm-interval">每 <input type="number" min="${j.minimum}" max="86400" aria-label="${escapeHtml(j.title)}周期" data-timer="${j.field}" value="${j.interval}"> 秒</label><button type="button" class="btn btn-secondary btn-sm" data-hold="automation">管理托管 ↗</button>`
    : `<label class="tm-interval">每 <input type="number" min="${j.minimum}" max="86400" aria-label="${escapeHtml(j.title)}周期" data-timer="${j.field}" value="${j.interval}"> 秒</label><label class="tm-toggle"><input type="checkbox" data-timer="${j.switch}" ${j.enabled ? "checked":""}> 启用</label>`;
  const watchRulesHtml = j.key === "watch_auto" && watchRules ? `<details class="tm-rules-box">
    <summary>⚙️ 自动增减阈值（名额 ${watchRules.watch_auto_limit} 只 · 加入 ≥ ${watchRules.watch_auto_enter} 分 · 移除 &lt; ${watchRules.watch_auto_exit} 分${watchRules.watch_auto_ai ? " · AI复核" : ""}${watchRules.watch_auto_affordable_only ? " · 买得起" : ""}）</summary>
    <div class="tm-rules-grid">
      <label><input type="checkbox" data-rule="watch_auto_ai" ${watchRules.watch_auto_ai !== false ? "checked" : ""}> AI 介入综合复核</label>
      <label><input type="checkbox" data-rule="watch_auto_affordable_only" ${watchRules.watch_auto_affordable_only !== false ? "checked" : ""}> 只加买得起（1手 ≤ 可用预算）</label>
      <label><input type="checkbox" data-rule="watch_auto_from_selection" ${watchRules.watch_auto_from_selection !== false ? "checked" : ""}> 打通选股池 / AI推荐 / 趋势题材</label>
      <label><input type="checkbox" data-rule="watch_auto_ranked" ${watchRules.watch_auto_ranked?"checked":""}> 按分组排名增减</label>
      <label>连续两批前 <input type="number" min="1" max="100" data-rule="watch_rank_enter" value="${watchRules.watch_rank_enter}" required> 名加入</label>
      <label>连续三批跌出 <input type="number" min="1" max="200" data-rule="watch_rank_exit" value="${watchRules.watch_rank_exit}" required> 名移除</label>
      <label>自动名额 <input type="number" min="1" max="20" data-rule="watch_auto_limit" value="${watchRules.watch_auto_limit}" required> 只</label>
      <label>加入 ≥ <input type="number" min="1" max="99" data-rule="watch_auto_enter" value="${watchRules.watch_auto_enter}" required> 分</label>
      <label>移除 &lt; <input type="number" min="1" max="98" data-rule="watch_auto_exit" value="${watchRules.watch_auto_exit}" required> 分</label>
    </div>
  </details>` : "";
  return `<article class="tm-card">
    <div class="tm-card-head">
      <div class="tm-card-title"><b>${escapeHtml(j.title)}</b><span class="tm-pill ${stateTone(j.state)}">${escapeHtml(jobStates[j.state] || j.state)}</span></div>
      <div class="tm-controls">${rightCtrl}</div>
    </div>
    <div class="tm-what"><span>运行内容</span><p>${escapeHtml(j.what || "")}</p></div>
    <div class="tm-meta">
      <span>运行时段：${escapeHtml(j.window || "交易日盘中")}</span>
      <span>下次运行：${escapeHtml(j.next || "暂不运行")}</span>
    </div>
    ${watchRulesHtml}
    <div class="tm-foot">
      <span class="tm-last">${latest ? `最近：${escapeHtml(latest.at)} · <b class="tm-st-${escapeHtml(latest.state)}">${escapeHtml(jobStates[latest.state] || latest.state)}</b> · ${escapeHtml((latest.note || "").slice(0, 68))}` : "最近：暂无执行记录"}</span>
      <button type="button" class="tm-hist-btn" data-timer-history="${escapeHtml(j.key)}">📜 运行历史 (${(j.runs || []).length})</button>
    </div>
  </article>`;
}
function renderTimerModules() {
  const data = lastScheduleData;
  if (!data) return;
  const host = $("timerRows");
  if (!host) return;
  const mods = data.modules || [
    {key:"desk", label:"行情看板", desc:""},
    {key:"selection", label:"策略选股", desc:""},
    {key:"watch", label:"自选管理", desc:""},
    {key:"holdings", label:"持仓与模拟盘", desc:""},
    {key:"review", label:"交易复盘", desc:""},
  ];
  const all = allScheduledJobs(data);
  const enabledN = all.filter(x => x.enabled).length;
  const pausedN = all.filter(x => !x.enabled).length;
  const sumEl = $("timerSummary");
  if (sumEl) sumEl.textContent = `共 ${all.length} 项定时任务 · 已启用 ${enabledN} · 已暂停 ${pausedN} · 每项保留最近 30 轮`;
  host.innerHTML = mods.map(m => {
    const items = all.filter(x => x.module === m.key);
    if (!items.length) return "";
    const onCount = items.filter(x => x.enabled).length;
    return `<section class="tm-module">
      <div class="tm-mod-head">
        <div><b>${MODULE_ICONS[m.key] || "•"} ${escapeHtml(m.label)}</b>${m.desc ? `<small>${escapeHtml(m.desc)}</small>` : ""}</div>
        <span class="tm-mod-cnt">已启用 ${onCount} / ${items.length}</span>
      </div>
      <div class="tm-mod-body">
        ${items.map(item => item.key === "selection_pool" ? renderSelectionCard(item) : renderJobCard(item, data.watch_rules)).join("")}
      </div>
    </section>`;
  }).join("");
  host.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.timerHistory) { openTimerHistoryModal(b.dataset.timerHistory); return; }
    if (b.dataset.selDel !== undefined && selectionDraft) {
      selectionDraft.times.splice(Number(b.dataset.selDel), 1);
      selectionDirty = true;
      renderTimerModules();
      return;
    }
    if (b.id === "selAddTime" && selectionDraft && selectionDraft.times.length < 10) {
      selectionDraft.times.push("10:00");
      selectionDirty = true;
      renderTimerModules();
    }
  };
  host.onchange = (e) => {
    const t = e.target;
    if (t.id === "selTimerEnabled" && selectionDraft) {
      selectionDraft.enabled = t.checked;
      selectionDirty = true;
    } else if (t.dataset.selTime !== undefined && selectionDraft) {
      selectionDraft.times[Number(t.dataset.selTime)] = t.value;
      selectionDirty = true;
    }
  };
}
async function loadTimers(paperOnly=false) {
  try {
    const data = await apiGet("/api/schedules");
    const {jobs} = data;
    const paper = jobs.filter(j=>j.switch === "auto_pilot_enabled").reverse();
    if ($("strategyRuns")) {
      $("strategyRuns").innerHTML = paper.map(j => `<h4>${j.title} · ${jobStates[j.state]} · 每 ${j.interval} 秒</h4>
          ${runsHtml(j.runs.slice(0,1))}<details><summary>此前记录</summary>${runsHtml(j.runs.slice(1))}</details>`).join("");
    }
    if (paperOnly) return;
    lastScheduleData = data;
    selectionDraft = data.selection_schedule ? {enabled: Boolean(data.selection_schedule.enabled), times: [...(data.selection_schedule.times || [])]} : null;
    selectionDirty = false;
    renderTimerModules();
  } catch(e) { const box = $(paperOnly ? "strategyRuns" : "timerRows"); if (box) box.textContent = e.message; }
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
  if (!r.ok) { showToast(r.error, "error"); return; }
  if (selectionDirty && selectionDraft && lastScheduleData?.selection_schedule?.config) {
    const times = selectionDraft.times.map(t => String(t || "").trim());
    if (!times.length || times.some(t => !t) || new Set(times).size !== times.length) {
      showToast("统一选股池运行时刻须填写完整且不能重复", "error");
      return;
    }
    const scfg = {...lastScheduleData.selection_schedule.config, enabled: selectionDraft.enabled, times};
    const sr = await apiPost("/api/selection/settings", scfg);
    if (!sr.ok) { showToast(sr.error || "选股池定时保存失败", "error"); return; }
  }
  await loadTimers();
  if (state.activeTab==="desk") loadDesk();
  if ($("htab-automation")?.classList.contains("active")) loadAutoTradeStatus();
  showToast("已保存，后台按新策略运行", "ok");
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
