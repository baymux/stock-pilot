/* Stock Pilot v0.4 前端逻辑 */

const state = {
  activeTab: "hub",
  profile: localStorage.getItem("pilotProfile") || "steady",
  screenRev: 0, planRev: 0, chartRev: 0, planListRev: 0,
  currentCode: "510300",
  currentPeriod: "1d",
  currentAnalysis: null,
  currentIntraday: null,
  hotMode: "rank",
  newsFilter: "all",
  recStyle: "all",
  recAsset: "all",
  usableBudget: 10000,
  marketNews: [],
  watchlist: [],
  brokerState: null,
  glossary: [],
  riskConfig: {},
  llmConfig: null,
  dsConfig: null,
  activePromptKey: "stock_diagnosis",
  activeCfgTab: "accounts",
  mainChart: null,
  macdChart: null,
  candleSeries: null,
  planPriceLines: [],
  boxPrimitive: null,
  syncingRange: false,
  chartCache: new Map(),
  intelCache: new Map(),
  chartLoadedAt: 0,
};

const $ = (id) => document.getElementById(id);

function fmtPrice(v, isEtf) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toFixed(isEtf ? 3 : 2);
}

function fmtMoney(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtPct(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  const n = Number(v);
  if (Math.abs(n) < 0.005) return "0.00%";
  return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
}

function fmtSignedMoney(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  const n = Number(v);
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}¥${Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function pctClass(v) {
  const n = Number(v);
  if (Number.isNaN(n) || n === 0) return "";
  return n > 0 ? "price-up" : "price-down";
}

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function actionPillClass(action) {
  if (action === "BUY") return "pill-buy";
  if (action === "SELL") return "pill-sell";
  if (action === "FORBID") return "pill-forbid";
  return "pill-wait";
}

let toastTimer = null;
function showToast(msg, kind = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = "toast" + (kind ? " " + kind : "");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3800);
}

async function apiGet(url) {
  const resp = await fetch(url);
  const data = await resp.json();
  if (!resp.ok || data.ok === false) throw new Error(data.error || "请求失败");
  return data;
}

async function apiPost(url, body = {}) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await resp.json();
  if (/^\/api\/(llm|datasources|notify|ai)/.test(url)) refreshHealth();
  if (result.ok && /^\/api\/(holdings|risk\/config|real-account)/.test(url)) {
    localStorage.setItem("accountUpdated", String(Date.now()));
  }
  return result;
}

async function apiDelete(url) {
  const resp = await fetch(url, { method: "DELETE" });
  return await resp.json();
}

function toChartTime(tStr, period) {
  if (["1d","1w","1mo"].includes(period)) return tStr;
  const parts = String(tStr).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!parts) return tStr;
  const [, y, m, d, hh, mm] = parts;
  return Math.floor(Date.UTC(+y, +m - 1, +d, +hh, +mm) / 1000);
}

function applyEmergencyUI(cfg) {
  state.riskConfig = cfg || {};
  const on = Boolean(state.riskConfig.emergency_stop);
  const btn = $("btnEmergency");
  btn.textContent = on ? "解除急停" : "急停";
  btn.classList.toggle("active", on);
  $("emergencyBanner").classList.toggle("hidden", !on);
  if (state.riskConfig.usable_budget !== undefined) {
    state.usableBudget = Number(state.riskConfig.usable_budget || 0);
    updateBudgetUI();
  }
}

function updateBudgetUI() {
  const b = Number(state.usableBudget || 0);
  $("deskBudget").textContent = b > 0 ? fmtMoney(b) : "暂停新增";
  const inp = $("budgetCustomInput");
  if (inp && document.activeElement !== inp) inp.value = b;
  const ovB = $("ovBudgetText");
  if (ovB) {
    ovB.textContent = b > 0 ? `¥${b.toLocaleString("zh-CN")}` : "暂停新增";
    ovB.className = "cfg-ov-status ok";
  }
  document.querySelectorAll("#budgetPresetGroup .chip").forEach((c) => {
    c.classList.toggle("active", Number(c.dataset.budget) === b);
  });
}

async function saveBudgetQuick(val) {
  if (val === "" || !Number.isFinite(Number(val)) || Number(val) < 0) return showToast("请填写非负预算","error");
  const num = Number(val);
  const res = await apiPost("/api/risk/config", { usable_budget: num });
  if (res.ok) {
    applyEmergencyUI(res.risk_config);
    showToast(num > 0 ? `已将入场预算设为 ¥${num.toLocaleString("zh-CN")}` : "已暂停新增仓位", "ok");
    if (state.activeTab === "plan") $("btnRefreshPlanHub").click();
    if (state.activeTab === "recommend") loadScreener();
    else if (state.activeTab === "chart" && state.currentAnalysis) renderOrderCard(state.currentAnalysis);
  }
}

function getSelectedModelId(selectId) {
  const el = $(selectId);
  return el && el.value ? el.value : "";
}

function renderQuickModelSelects(llmCfg) {
  const models = (llmCfg && llmCfg.models) || [];
  const activeId = (llmCfg && llmCfg.active_model_id) || "";
  const html = models.length
    ? models.map((m) => `<option value="${escapeHtml(m.id)}" ${m.id === activeId ? "selected" : ""}>🤖 ${escapeHtml(m.alias || m.model)}</option>`).join("")
    : '<option value="">未配 AI 模型</option>';
  ["quickModelPick", "quickModelChart"].forEach((id) => {
    const el = $(id);
    if (el) el.innerHTML = html;
  });
}

async function refreshConfigBadge() {
  try {
    const [llmR, dsR] = await Promise.all([apiGet("/api/llm/config"), apiGet("/api/datasources/config")]);
    state.llmConfig = llmR.data;
    state.dsConfig = dsR.data;
    const modelCnt = (llmR.data.models || []).length;
    const dsCnt = Number(dsR.data.enabled_count || 0);
    const badge = $("configStatusBadge");
    if (badge) {
      const totalOk = modelCnt + dsCnt + (dsR.data.has_notify ? 1 : 0);
      badge.textContent = totalOk > 0 ? `已配${totalOk}` : "选填";
      badge.className = "cfg-dot-badge" + (totalOk > 0 ? " ok" : "");
    }
    if ($("ovLlmText")) {
      $("ovLlmText").textContent = modelCnt > 0 ? `已配置 ${modelCnt} 个模型` : "未配置（点此添加）";
      $("ovLlmText").className = "cfg-ov-status" + (modelCnt > 0 ? " ok" : "");
    }
    if ($("ovSourcesText")) {
      const totalDs = (dsR.data.guide || []).length || 3;
      $("ovSourcesText").textContent = dsCnt > 0 ? `免费底座已就绪 · 增强 ${dsCnt}/${totalDs}` : "免费底座已就绪（增强选填）";
      $("ovSourcesText").className = "cfg-ov-status ok";
    }
    if ($("ovNotifyText")) {
      $("ovNotifyText").textContent = dsR.data.has_notify ? `✅ 已配推送` : "未配置（选填）";
      $("ovNotifyText").className = "cfg-ov-status" + (dsR.data.has_notify ? " ok" : "");
    }
    renderQuickModelSelects(llmR.data);
  } catch (e) { /* ignore */ }
}

function renderAiDecisionBox(boxEl, res, titlePrefix = "") {
  if (!res || !res.ok) {
    boxEl.innerHTML = `❌ ${escapeHtml((res && res.error) || "调用失败")}`;
    return;
  }
  const v = res.verdict || "";
  const vPill = res.verdict_pill || "pill-wait";
  const conf = res.confidence !== null && res.confidence !== undefined ? `${res.confidence}/100` : "--";
  const headHtml = v
    ? `<div class="ai-verdict-head">
         <span class="pill ${escapeHtml(vPill)}">模拟结论：${escapeHtml(v)}</span>
         <span class="tag tag-neutral">信心分：${escapeHtml(conf)}</span>
         ${titlePrefix ? `<span class="small muted">${escapeHtml(titlePrefix)}</span>` : ""}
         ${(res.sources_used || []).length ? `<span class="small muted">依据：${escapeHtml(res.sources_used.join(" + "))}</span>` : ""}
       </div>`
    : "";
  const overHtml = res.override_badge ? `<div class="ai-override-box">${escapeHtml(res.override_badge)}</div>` : "";
  const fbHtml = res.fallback_notice ? `<div class="small muted mb-8">ℹ ${escapeHtml(res.fallback_notice)}</div>` : "";
  boxEl.innerHTML = `${headHtml}${overHtml}${fbHtml}<div>${escapeHtml(res.content || "").replace(/\n/g, "<br/>")}</div>`;
}

function qfBadgeHtml(qf) {
  if (!qf || typeof qf !== "object" || !qf.state) return '<span class="qf-badge qf-unknown">时间未知</span>';
  const tip = [qf.reason || "", qf.price_date ? `价格日:${qf.price_date}` : "", qf.quote_time ? `报价:${qf.quote_time}` : "", qf.source ? `源:${qf.source}` : "", qf.adjust ? `复权:${qf.adjust}` : ""].filter(Boolean).join(" | ");
  return `<span class="qf-badge ${escapeHtml(qf.badge_class || "qf-unknown")}" title="${escapeHtml(tip)}">${escapeHtml(qf.label || qf.state)}</span>`;
}

function dimGridHtml(dims) {
  if (!dims || typeof dims !== "object") return '<span class="muted small">--</span>';
  const labels = [["trend", "趋势"], ["volume", "量能"], ["risk", "风险"], ["capital", "资金"]];
  return '<div class="dim-grid">' + labels.map(([k, title]) => {
    const d = dims[k] || { status: "warn", label: "—", detail: "" };
    const cls = d.status === "pass" ? "dim-pass" : (d.status === "fail" ? "dim-fail" : "dim-warn");
    const ico = d.status === "pass" ? "✓" : (d.status === "fail" ? "✕" : "·");
    return `<span class="dim-pill ${cls}" title="${escapeHtml(d.detail || "")}">${ico} ${title}:${escapeHtml(d.label || "—")}</span>`;
  }).join("") + "</div>";
}

function activateSubtab(barId, dataAttr, prefix, key) {
  const bar = $(barId);
  if (!bar || !key) return;
  bar.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset[dataAttr] === key));
  bar.parentElement.querySelectorAll(`:scope > .subtab-panel[id^="${prefix}"]`).forEach((p) => {
    p.classList.toggle("active", p.id === prefix + key);
  });
}

const VALID_TABS = new Set(["hub", "boards", "themes", "tasks", "desk", "plan", "holdings", "review", "chat"]);
const SUBTAB_BARS = {
  desk: ["marketTabs", "mtab"],
  plan: ["planSubtabs", "ptab"],
  holdings: ["holdSubtabs", "htab"],
  review: ["revSubtabs", "vtab"],
};
const BAR_TO_TAB = Object.fromEntries(Object.entries(SUBTAB_BARS).map(([t, [bar]]) => [bar, t]));

function getActiveSubtabKey(tab) {
  if (tab === "chart") return String(state.currentCode || "");
  const spec = SUBTAB_BARS[tab];
  if (!spec) return "";
  const active = document.querySelector(`#${spec[0]} .subtab-btn.active`);
  return active ? String(active.dataset[spec[1]] || "") : "";
}

function persistRoute(tab, subtab = "") {
  if (!VALID_TABS.has(tab)) return;
  const sub = tab === "chart"
    ? String(subtab || state.currentCode || "")
    : String(subtab || getActiveSubtabKey(tab) || "");
  const route = sub ? `${tab}/${sub}` : tab;
  try { localStorage.setItem("sp_last_route", route); } catch (_) {}
  try {
    if (window.location.hash !== "#" + route) {
      history.replaceState(null, "", "#" + route);
    }
  } catch (_) {}
}

function parseRoute(raw) {
  const clean = String(raw || "").replace(/^#/, "").trim();
  if (!clean) return null;
  const [tab, subtab = ""] = clean.split("/");
  if (!VALID_TABS.has(tab)) return null;
  return { tab, subtab: String(subtab || "").trim() };
}

window.restoreSavedRoute = function (fromHashChange = false) {
  let parsed = parseRoute(window.location.hash);
  if (!parsed && !fromHashChange) {
    try { parsed = parseRoute(localStorage.getItem("sp_last_route")); } catch (_) {}
  }
  if (!parsed) return false;
  const { tab, subtab } = parsed;
  if (!fromHashChange && tab === "hub") {
    return false;
  }
  if (tab === "chart") {
    if (/^\d{6}$/.test(subtab)) state.currentCode = subtab;
    if (fromHashChange && state.activeTab === "chart" && (!subtab || state.currentAnalysis?.code === subtab)) {
      return false;
    }
    switchTab("chart");
    return true;
  }
  let validSub = subtab;
  const spec = SUBTAB_BARS[tab];
  if (spec && validSub) {
    const exists = document.querySelector(`#${spec[0]} [data-${spec[1]}="${validSub}"]`);
    if (!exists) validSub = "";
  }
  const defaultSubs = { desk: "overview", plan: "execute", holdings: "coach", review: "overview" };
  if (fromHashChange && state.activeTab === tab && getActiveSubtabKey(tab) === (validSub || defaultSubs[tab] || "")) {
    return false;
  }
  switchTab(tab, validSub);
  return true;
};

window.addEventListener("hashchange", () => {
  window.restoreSavedRoute(true);
});

function switchTab(tab, subtab = "") {
  if (tab === "chart") {
    if (subtab && /^\d{6}$/.test(subtab)) state.currentCode = subtab;
    return switchTab("desk", "watch");
  }
  if (tab === "tree" || tab === "recommend" || tab === "pipeline") {
    return switchTab("hub");
  }
  if(tab==="chart" && state.activeTab!=="chart") {
    state.returnTo={tab:state.activeTab,scroll:window.scrollY};
  }
  state.activeTab = tab;
  if (tab !== "tasks" && window.tasksCenter && typeof window.tasksCenter.stopPoll === "function") {
    window.tasksCenter.stopPoll();
  }
  window.dispatchEvent(new CustomEvent("pilot-nav",{detail:{tab,subtab}}));
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + tab));
  window.scrollTo({ top: 0, behavior: "instant" });

  if (tab === "hub") {
    persistRoute("hub", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadHub === "function") window.workbenchV5.loadHub(false);
  } else if (tab === "pipeline") {
    persistRoute("pipeline", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadPipelinePage === "function") window.workbenchV5.loadPipelinePage();
  } else if (tab === "boards") {
    persistRoute("boards", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadBoardsPage === "function") window.workbenchV5.loadBoardsPage(false);
  } else if (tab === "themes") {
    persistRoute("themes", "");
    if (window.themesRadar && typeof window.themesRadar.load === "function") window.themesRadar.load(false);
  } else if (tab === "tasks") {
    persistRoute("tasks", "");
    if (window.tasksCenter && typeof window.tasksCenter.load === "function") window.tasksCenter.load(false);
  } else if (tab === "chat") {
    persistRoute("chat", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadChat === "function") window.workbenchV5.loadChat();
  } else if (tab === "desk") {
    const key = subtab || "overview";
    persistRoute("desk", key);
    const btn = document.querySelector('#marketTabs [data-mtab="' + key + '"]') || document.querySelector('#marketTabs [data-mtab="overview"]');
    btn?.click();
    loadDesk(false, state.currentCode);
  } else if (tab === "recommend") {
    const key = subtab || "indicators";
    persistRoute("recommend", key);
    document.querySelector(`#recSubtabs [data-rtab="${key}"]`)?.click();
  } else if (tab === "plan") {
    const key = subtab || "execute";
    persistRoute("plan", key);
    $("planCode").value = state.currentCode;
    $("planCode").dispatchEvent(new Event("input"));
    $("plansBody").textContent = "正在核验计划…";
    activateSubtab("planSubtabs","ptab","ptab-",key);
    return openPlanSection(key);
  } else if (tab === "holdings") {
    subtab ||= "coach";
    persistRoute("holdings", subtab);
    if (subtab) activateSubtab("holdSubtabs", "htab", "htab-", subtab);
    loadHoldingSection(subtab);
  } else if (tab === "chart") {
    persistRoute("chart", state.currentCode);
    const p = state.currentPeriod || "1d";
    const sameStock = state.currentAnalysis && state.currentAnalysis.code === state.currentCode;
    const samePeriod = p === "intraday"
      ? Boolean(state.currentIntraday && state.currentIntraday.code === state.currentCode)
      : Boolean(sameStock && state.currentAnalysis.period === p);
    if (sameStock && samePeriod && state.mainChart && Date.now() - (state.chartLoadedAt || 0) < 60000) {
      requestAnimationFrame(() => resizeActiveCharts());
    } else {
      loadChartView(state.currentCode, p, false);
    }
  } else if (tab === "review") {
    subtab ||= "overview";
    persistRoute("review", subtab);
    if (subtab) activateSubtab("revSubtabs", "vtab", "vtab-", subtab);
    if (subtab==="report") return window.inlineStudio("report");
    if (subtab === "capabilities") loadCapabilitiesMatrix();
    else if (subtab === "ledger") { loadAiPickHistory(); loadTrackedRecommendations(); }
    else if (subtab === "backtest") { if (typeof window.loadStrategyLab === "function") window.loadStrategyLab(); }
    else if (subtab === "research") { loadWatchlist(false); loadHotStocks(state.hotMode, false); }
    else loadDailyReview(false);
  }
}

function bindSubtabGroup(barId, dataAttr, prefix, onSwitch) {
  const bar = $(barId);
  if (!bar) return;
  bar.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset[dataAttr];
      bar.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      bar.parentElement.querySelectorAll(`:scope > .subtab-panel[id^="${prefix}"]`).forEach((p) => {
        p.classList.toggle("active", p.id === prefix + key);
      });
      const ownerTab = BAR_TO_TAB[barId];
      if (ownerTab && state.activeTab === ownerTab) persistRoute(ownerTab, key);
      if (onSwitch) onSwitch(key);
    });
  });
}

/* ---------- 快捷加入推荐跟踪 ---------- */
async function trackRecommendation(payload) {
  const res = await apiPost("/api/recommend/track", payload);
  if (res.ok) {
    showToast(res.message, "ok");
    if (state.activeTab === "review") loadTrackedRecommendations();
  } else {
    showToast(res.error || "加入跟踪失败", "error");
  }
}

/* ---------- Tab 1: 自选 + 热门榜 ---------- */
async function loadWatchlist(forceRefresh = false) {
  const tbody = $("watchlistBody");
  if (forceRefresh) tbody.innerHTML = '<tr><td colspan="9" class="center muted pad-lg">正在刷新真实行情…</td></tr>';
  try {
    const res = await apiGet(`/api/watchlist${forceRefresh ? "?refresh=1" : ""}`);
    state.watchlist = res.items || [];
    applyEmergencyUI(res.risk_config);
    renderWatchlist();

  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="9" class="center price-up pad-lg">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderWatchlist() {
  const tbody = $("watchlistBody");
  if (!state.watchlist.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="center muted pad-lg">自选池为空，请搜索添加或点「恢复指数权重池」。</td></tr>';
    return;
  }
  tbody.innerHTML = state.watchlist
    .map((item) => {
      const etf = Boolean(item.is_etf);
      const typeTag = etf ? '<span class="tag tag-etf">ETF·免税</span>' : '<span class="tag tag-stock">A股</span>';
      const holdTag = item.has_position ? '<span class="tag tag-hold">持仓</span>' : "";
      const trendIcon = item.trend === "向上" ? "↑ 向上" : item.trend === "向下" ? "↓ 向下" : "→ 震荡";
      const trendCls = item.trend === "向上" ? "price-up" : item.trend === "向下" ? "price-down" : "muted";
      return `
        <tr class="clickable" data-code="${escapeHtml(item.code)}">
          <td><strong>${escapeHtml(item.name)}</strong>${holdTag}<div class="muted small">${escapeHtml(item.code)}</div></td>
          <td>${typeTag}</td>
          <td class="num"><strong>${fmtPrice(item.last_price, etf)}</strong></td>
          <td class="num ${pctClass(item.last_pct)}">${fmtPct(item.last_pct)}</td>
          <td class="num ${pctClass(item.pct_5d)}">${fmtPct(item.pct_5d)}</td>
          <td class="${trendCls}"><strong>${trendIcon}</strong></td>
          <td><span class="pill ${actionPillClass(item.action)}">${escapeHtml(item.badge)}</span></td>
          <td class="reason-cell">${escapeHtml(item.headline)}</td>
          <td class="center">
            <button class="btn btn-secondary btn-sm btn-open-chart" data-code="${escapeHtml(item.code)}">看盘</button>
            <button class="btn btn-ghost btn-sm btn-del-wl" data-code="${escapeHtml(item.code)}">删</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr.clickable").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".btn-del-wl")) return;
      state.currentCode = tr.dataset.code;
      switchTab("chart");
    });
  });
  tbody.querySelectorAll(".btn-del-wl").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await apiDelete(`/api/watchlist/${btn.dataset.code}`);
      showToast(`已移除 ${btn.dataset.code}`, "ok");
      loadWatchlist(false);
    });
  });
}

async function loadHotStocks(mode = "rank", forceRefresh = false) {
  state.hotMode = mode;
  const tbody = $("hotBody");
  try {
    const res = await apiGet(`/api/hot?mode=${mode}${forceRefresh ? "&refresh=1" : ""}`);
    const d = res.data || {};
    $("hotMeta").textContent = `来源：${d.source_label || (mode === "rank" ? "东方财富股吧人气榜" : "东方财富沪深成交额榜")} ｜ 更新：${d.fetched_at || "--"}`;
    const items = d.items || [];
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="center muted pad-lg">暂无热门股数据。</td></tr>';
      return;
    }
    tbody.innerHTML = items
      .map((it) => {
        const rankCls = it.rank <= 3 ? "rank-num rank-top" : "rank-num";
        const deltaTxt = it.rank_delta > 0 ? `<span class="small price-up">↑${it.rank_delta}</span>` : it.rank_delta < 0 ? `<span class="small price-down">↓${Math.abs(it.rank_delta)}</span>` : "";
        return `
          <tr class="clickable" data-code="${escapeHtml(it.code)}">
            <td class="center"><span class="${rankCls}">${it.rank}</span> ${deltaTxt}</td>
            <td><strong>${escapeHtml(it.name)}</strong> <span class="muted small">${escapeHtml(it.code)}</span></td>
            <td class="num"><strong>${fmtPrice(it.price, it.is_etf)}</strong></td>
            <td class="num ${pctClass(it.pct)}">${fmtPct(it.pct)}</td>
            <td class="num">${Number(it.amount_yi || 0).toFixed(2)} 亿</td>
            <td class="center">
              <button class="btn btn-secondary btn-sm btn-hot-view" data-code="${escapeHtml(it.code)}">看盘</button>
              <button class="btn ${it.in_watchlist ? "btn-ghost" : "btn-primary"} btn-sm btn-hot-add" data-code="${escapeHtml(it.code)}" data-name="${escapeHtml(it.name)}" data-etf="${it.is_etf ? 1 : 0}" ${it.in_watchlist ? "disabled" : ""}>
                ${it.in_watchlist ? "已在自选" : "+ 加自选"}
              </button>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("tr.clickable").forEach((tr) => {
      tr.addEventListener("click", (e) => {
        if (e.target.closest(".btn-hot-add")) return;
        state.currentCode = tr.dataset.code;
        switchTab("chart");
      });
    });
    tbody.querySelectorAll(".btn-hot-add").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const r = await apiPost("/api/watchlist", {
          code: btn.dataset.code,
          name: btn.dataset.name,
          is_etf: btn.dataset.etf === "1",
          note: state.hotMode === "rank" ? "来自人气热议榜" : "来自成交额榜",
        });
        if (r.ok) {
          showToast(r.message, "ok");
          loadWatchlist(false);
          loadHotStocks(state.hotMode, false);
        }
      });
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="center price-up pad-lg">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

/* ---------- 搜索 ---------- */
let searchTimer = null;
function initSearch() {
  const input = $("searchInput");
  const dd = $("searchDropdown");
  function go(code) {
    input.value = "";
    clearTimeout(searchTimer);
    dd.classList.add("hidden");
    state.currentCode = code;
    if (state.activeTab === "desk" && !$("mtab-watch").classList.contains("active")) {
      input.blur();
      return window.openMarketStock(code, [code], "");
    }
    switchTab(state.activeTab === "chart" ? "chart" : "desk","watch");
  }
  input.addEventListener("keydown", e => {
    if (e.key === "Escape") { dd.classList.add("hidden"); input.blur(); }
    if (e.key === "Enter") {
      const code = /^\d{6}$/.test(input.value.trim()) ? input.value.trim() : dd.querySelector("[data-code]")?.dataset.code;
      if (code) go(code);
    }
  });
  input.addEventListener("input", () => {
    dd.replaceChildren();
    const q = input.value.trim();
    if (searchTimer) clearTimeout(searchTimer);
    if (!q) { dd.classList.add("hidden"); return; }
    searchTimer = setTimeout(async () => {
      try {
        const res = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
        if (q !== input.value.trim()) return;
        const items = res.items || [];
        dd.innerHTML = items.length
          ? items.map((it) => `
              <div class="search-item" data-code="${escapeHtml(it.code)}" data-name="${escapeHtml(it.name)}" data-etf="${it.is_etf ? 1 : 0}">
                <div><strong>${escapeHtml(it.name)}</strong> <span class="muted small">${escapeHtml(it.code)}</span><div class="muted small">${escapeHtml(it.market_label)}</div></div>
                <span class="tag tag-etf">+ 加入自选</span>
              </div>
            `).join("")
          : '<div class="search-item muted">没有找到匹配的 A 股或场内 ETF</div>';
        dd.querySelectorAll(".search-item[data-code]").forEach((el) => {
          el.addEventListener("click", async e => {
            if (!e.target.closest(".tag")) return go(el.dataset.code);
            const addRes = await apiPost("/api/watchlist", { code: el.dataset.code, name: el.dataset.name, is_etf: el.dataset.etf === "1" });
            if (addRes.ok) {
              showToast(addRes.message, "ok");
              input.value = "";
              dd.classList.add("hidden");
              loadDesk(false,el.dataset.code);
              go(el.dataset.code);
            }
          });
        });
        dd.classList.remove("hidden");
      } catch (err) {
        dd.innerHTML = `<div class="search-item price-up">搜索失败：${escapeHtml(err.message)}</div>`;
        dd.classList.remove("hidden");
      }
    }, 260);
  });
  document.addEventListener("click", (e) => { if (!e.target.closest(".search-wrap")) dd.classList.add("hidden"); });
}

/* ---------- 缠论中枢箱体 Primitive ---------- */
class CenterBoxPrimitive {
  constructor(boxes) { this._boxes = boxes || []; this._chart = null; this._series = null; }
  attached(param) { this._chart = param.chart; this._series = param.series; }
  detached() { this._chart = null; this._series = null; }
  paneViews() {
    const self = this;
    return [{
      zOrder: () => "bottom",
      renderer: () => ({
        draw: (target) => {
          if (!self._chart || !self._series || !self._boxes.length) return;
          target.useBitmapCoordinateSpace((scope) => {
            const ctx = scope.context;
            const ts = self._chart.timeScale();
            const hr = scope.horizontalPixelRatio;
            const vr = scope.verticalPixelRatio;
            ctx.save();
            for (const b of self._boxes) {
              const x1Raw = ts.timeToCoordinate(b.t1);
              const x2Raw = ts.timeToCoordinate(b.t2);
              const y1Raw = self._series.priceToCoordinate(b.zg);
              const y2Raw = self._series.priceToCoordinate(b.zd);
              if ((x1Raw === null && x2Raw === null) || y1Raw === null || y2Raw === null) continue;
              const x1 = (x1Raw === null ? 0 : x1Raw) * hr;
              const x2 = (x2Raw === null ? scope.bitmapSize.width / hr : x2Raw) * hr;
              const yTop = Math.min(y1Raw, y2Raw) * vr;
              const yBot = Math.max(y1Raw, y2Raw) * vr;
              ctx.fillStyle = b.live ? "rgba(37, 99, 235, 0.08)" : "rgba(100, 116, 139, 0.08)";
              ctx.fillRect(x1, yTop, Math.max(6 * hr, x2 - x1), Math.max(2 * vr, yBot - yTop));
              ctx.strokeStyle = b.live ? "rgba(37, 99, 235, 0.65)" : "rgba(71, 85, 105, 0.45)";
              ctx.lineWidth = Math.max(1, 1.2 * hr);
              ctx.setLineDash(b.live ? [5 * hr, 4 * hr] : []);
              ctx.strokeRect(x1, yTop, Math.max(6 * hr, x2 - x1), Math.max(2 * vr, yBot - yTop));
              ctx.setLineDash([]);
              const label = `箱体 [${b.zdLabel}, ${b.zgLabel}]`;
              ctx.font = `600 ${Math.round(10 * vr)}px sans-serif`;
              const tw = ctx.measureText(label).width;
              const pillH = Math.round(13 * vr);
              const pillY = Math.max(2 * vr, yTop - pillH - 2 * vr);
              ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
              ctx.fillRect(x1 + 2 * hr, pillY, tw + 8 * hr, pillH);
              ctx.fillStyle = b.live ? "#1d4ed8" : "#475569";
              ctx.fillText(label, x1 + 6 * hr, pillY + pillH - 3 * vr);
            }
            ctx.restore();
          });
        },
      }),
    }];
  }
}

function lruGet(map, key, ttlMs) {
  const hit = map.get(key);
  if (!hit) return null;
  if (Date.now() - hit.ts > ttlMs) {
    map.delete(key);
    return null;
  }
  return hit.data;
}

function lruSet(map, key, data, maxSize = 20) {
  if (map.has(key)) map.delete(key);
  map.set(key, { data, ts: Date.now() });
  while (map.size > maxSize) map.delete(map.keys().next().value);
}

function resizeActiveCharts() {
  if (state.mainChart && $("mainChart")?.clientWidth > 0) {
    state.mainChart.applyOptions({ width: $("mainChart").clientWidth });
  }
  if (state.macdChart && $("macdChart")?.clientWidth > 0) {
    state.macdChart.applyOptions({ width: $("macdChart").clientWidth });
  }
  if (equityChartInstance && $("equityTrendChart")?.clientWidth > 0) {
    equityChartInstance.applyOptions({ width: $("equityTrendChart").clientWidth });
  }
}

/* ---------- Tab 2: 看盘与分时 ---------- */
async function loadChartView(code, period = "1d", forceRefresh = false) {
  const revision = ++state.chartRev;
  if (state.activeTab === "chart" && /^\d{6}$/.test(String(code || ""))) {
    persistRoute("chart", String(code));
  }
  const chartTabEl = $("tab-chart");
  if (!chartTabEl) return;
  const isIntra = period === "intraday";
  const klinePeriod = isIntra ? "1d" : period;
  const cacheKey = `${code}:${klinePeriod}`;
  const hasExisting = Boolean(state.currentAnalysis);

  if (!hasExisting) {
    chartTabEl.classList.add("no-data");
    $("btnChartLogBuy").disabled = true;
    $("decSymbolTitle").textContent = code;
    $("decBadge").textContent = "核验中";
    $("radarContext").hidden = true;
    $("decHeadline").textContent = "正在读取行情…";
    for (const id of ["decPriceText","decPctText","decSummary","decDataMeta","decTypeBadge","opPlanBox","decFreshnessBadge"]) $(id).textContent = "";
    $("decisionBanner").className = "decision-banner decision-wait";
  } else {
    chartTabEl.classList.add("chart-loading");
  }

  $("klineToggles").classList.toggle("hidden", isIntra);
  if ($("klineStudioBar")) $("klineStudioBar").classList.toggle("hidden", isIntra);
  if ($("klineStatusStrip")) $("klineStatusStrip").classList.toggle("hidden", isIntra);
  $("klineLegend").classList.toggle("hidden", isIntra);
  $("intradayLegend").classList.toggle("hidden", !isIntra);
  $("intradayTipBox").classList.toggle("hidden", !isIntra);
  $("macdSection").classList.toggle("hidden", isIntra);
  $("klineExplainCard").classList.toggle("hidden", isIntra);
  $("chartHoverFloat").classList.add("hidden");
  $("aiDiagBox").classList.add("hidden");

  const applyAnalysis = (analysisData) => {
    chartTabEl.classList.remove("no-data", "chart-loading");
    $("btnChartLogBuy").disabled = false;
    state.currentAnalysis = analysisData;
    state.chartLoadedAt = Date.now();
    window.dispatchEvent(new CustomEvent("pilot-chart-analysis", { detail: analysisData }));
    window.studioTechnical?.(analysisData);
    applyEmergencyUI(analysisData.risk_config);
    renderAnalysisHeaderAndSide(analysisData);
    showRadarContext(analysisData.radar);
    expireQuotes("chart", [analysisData], () => {
      if (revision !== state.chartRev) return;
      $("decFreshnessBadge").textContent = "报价到期，请刷新";
      $("btnBuySubmit").disabled = $("btnSellAll").disabled = $("btnSellHalf").disabled = true;
    });
    loadStockMemory(code, analysisData.decision?.last_price);
  };

  const knownName =
    state.watchlist.find((w) => w.code === code)?.name ||
    (state.currentAnalysis?.code === code ? state.currentAnalysis.name : "") ||
    lruGet(state.chartCache, `${code}:1d`, 300000)?.name ||
    "";

  if (!forceRefresh && !isIntra) {
    const cached = lruGet(state.chartCache, cacheKey, 60000);
    if (cached) {
      applyAnalysis(cached);
      loadStockNews(code, cached.name || knownName, false);
      requestAnimationFrame(() => {
        if (revision !== state.chartRev) return;
        renderKlineCharts(cached);
      });
      return;
    }
  }

  // 与 /api/analyze 并行启动个股情报加载，打破串行瀑布
  loadStockNews(code, knownName, forceRefresh);

  try {
    const intraPromise = isIntra
      ? apiGet(`/api/intraday/${code}${forceRefresh ? "?refresh=1" : ""}`)
      : null;
    const res = await apiGet(`/api/analyze/${code}?period=${klinePeriod}${forceRefresh ? "&refresh=1" : ""}`);
    if (revision !== state.chartRev) return;
    lruSet(state.chartCache, cacheKey, res.data);
    applyAnalysis(res.data);

    if (isIntra) {
      const iRes = await intraPromise;
      if (revision !== state.chartRev) return;
      state.currentIntraday = iRes.data;
      requestAnimationFrame(() => {
        if (revision !== state.chartRev) return;
        renderIntradayChart(iRes.data);
      });
    } else {
      requestAnimationFrame(() => {
        if (revision !== state.chartRev) return;
        renderKlineCharts(res.data);
      });
    }
  } catch (err) {
    if (revision !== state.chartRev) return;
    chartTabEl.classList.remove("chart-loading");
    chartTabEl.classList.add("no-data");
    $("btnChartLogBuy").disabled = true;
    $("decBadge").textContent = "暂无行情";
    state.currentAnalysis = state.currentIntraday = null;
    $("decHeadline").textContent = "当前周期暂时无法加载，换一个周期或点击刷新重试";
    $("decDataMeta").textContent = "行情未核实，已暂停操作";
    $("decSummary").textContent = "";
    $("opPlanBox").replaceChildren();
  }
}

function renderAnalysisHeaderAndSide(data) {
  const dec = data.decision;
  const etf = Boolean(data.is_etf);
  const clsMap = { BUY: "decision-buy", SELL: "decision-sell", WAIT: "decision-wait", FORBID: "decision-forbid" };
  const verified=["live","closed"].includes(data.quote_freshness?.state);
  const daily=data.period==="1d";
  $("tab-chart")?.classList.toggle("period-study",!daily);
  if(!daily){
    const label={"1mo":"月 K","1w":"周 K"}[data.period]||data.period.replace("m"," 分钟 K");
    $("periodStudy").textContent=label+" · "+data.bars.length+" 根有效 K 线 · 指标按本周期计算，计划和操作请切回日 K 核验。";
  }
  $("decisionBanner").className = "decision-banner " + (verified && clsMap[dec.action] || "decision-wait");
  $("decSymbolTitle").textContent = `${data.name} (${data.code})`;
  $("decTypeBadge").textContent = etf ? "ETF · 免印花税" : "A股 · 有印花税";
  $("decTypeBadge").className = "tag " + (etf ? "tag-etf" : "tag-stock");
  $("decPriceText").textContent = "¥" + fmtPrice(dec.last_price, etf);
  $("decPriceText").className = "price-big " + pctClass(dec.last_pct);
  $("decPctText").textContent = barChangeLabel(data.period, dec.last_pct);
  $("decPctText").className = "pct-big " + pctClass(dec.last_pct);
  $("decBadge").textContent = data.quote_freshness?.state === "live" ? "信号 · " + dec.badge : "仅供研究";
  $("decHeadline").textContent = verified ? dec.headline : "报价未核实，暂停判断";
  $("decSummary").textContent = verified ? dec.summary : (data.quote_freshness?.reason||"等待有效报价")+"。旧图和指标只供回看。";
  $("decDataMeta").textContent = `来源：${sourceLabel(data.source)} · ${data.market_time || data.last_bar_date || "报价时间未知"}`;
  if(!daily){
    $("decisionBanner").className="decision-banner decision-wait";
    $("decBadge").textContent="周期研究";
    $("decHeadline").textContent=verified?"当前周期走势 · 仅供研究":"时间待核实 · 仅供回看";
    $("decSummary").textContent="涨跌幅相对上一根收盘价。最新一根可能尚未收线。";
  }
  if(data.same_clock){
    const v=data.same_clock;
    $("decDataMeta").textContent+=` · ${v.hm} 同刻量比 ${Number(v.ratio.toPrecision(6))} 倍 · 全天量进度 ${v.progress}%`;
  }else if(data.volume_pace){
    $("decDataMeta").textContent+=" · 同刻样本不足"+(data.volume_pace.ratio!=null?" · 线性估算 "+data.volume_pace.ratio.toFixed(2)+" 倍，仅供参考":"");
  }
  const qfBadge = $("decFreshnessBadge");
  if (qfBadge) {
    const qf = data.quote_freshness || {};
    qfBadge.className = `qf-badge ${qf.badge_class || "qf-unknown"}`;
    qfBadge.textContent = qf.label || "时间未知";
    qfBadge.title = [qf.reason || "", qf.price_date ? `价格日:${qf.price_date}` : "", qf.quote_time ? `报价:${qf.quote_time}` : "", qf.adjust ? `复权:${qf.adjust}` : ""].filter(Boolean).join(" | ");
  }
  const evDrawer = $("evidenceDrawerBody");
  if (evDrawer) {
    const qf = data.quote_freshness || {};
    evDrawer.innerHTML = `
      <div><strong>规则结论：</strong>${escapeHtml(dec.badge)}（${escapeHtml(dec.action)}）｜规则引擎 <code>v2.1.0</code></div>
      <div class="mt-4"><strong>数据时点：</strong>价格所属日 <code>${escapeHtml(qf.price_date || data.last_bar_date || "未知")}</code> ｜ 实时戳 <code>${escapeHtml(qf.quote_time || data.market_time || "无")}</code> ｜ 状态 <strong>${escapeHtml(qf.label || "未知")}</strong></div>
      <div class="mt-4"><strong>来源口径：</strong><code>${escapeHtml(qf.source || data.source || "")}</code> ｜ 复权 <code>${escapeHtml(qf.adjust || "unknown")}</code></div>
      <div class="mt-4"><strong>边界说明：</strong>AI 模型输出仅作观点参考，不直接覆盖硬排雷、预算上限与止损铁律；最终成交以人工在券商 App 的实际确认为准。</div>
    `;
  }

  const gatesEl = $("simpleGatesList");
  gatesEl.innerHTML = (dec.simple_gates || [])
    .map((g) => {
      const meterHtml =
        g.id === "gate_position" && g.meter_pct !== undefined
          ? `<div class="pos-meter"><div class="pos-meter-track"><div class="pos-meter-pin" style="left:${g.meter_pct}%"></div></div><div class="pos-meter-labels"><span>安全低位</span><span>舒适区</span><span>偏高警戒</span><span>追高红线</span></div></div>`
          : "";
      return `
        <div class="gate-card ${g.status}">
          <div class="gate-top">
            <span class="gate-title">${escapeHtml(g.step)} · ${escapeHtml(g.question)} <button class="help-dot" data-key="${escapeHtml(g.glossary_key)}">?</button></span>
            <span class="gate-badge">${escapeHtml(g.label)}</span>
          </div>
          <div class="gate-text">${escapeHtml(g.text)}</div>
          ${meterHtml}
        </div>
      `;
    })
    .join("");
  gatesEl.querySelectorAll(".help-dot").forEach((b) => b.addEventListener("click", () => openGlossary(b.dataset.key)));
  $("verdictBecause").innerHTML = `<strong>总结：</strong>${escapeHtml(dec.verdict_because || dec.summary)}`;

  const checksEl = $("checksList");
  checksEl.innerHTML = (dec.checks || [])
    .map((c) => {
      const icon = c.status === "fail" ? "🔴" : c.status === "warn" ? "🟡" : "🟢";
      return `
        <div class="check-item ${c.status}">
          <div class="check-top"><span class="check-name">${icon} ${escapeHtml(c.name)} <button class="help-dot" data-key="${escapeHtml(c.glossary_key)}">?</button></span><span class="check-metric">${escapeHtml(c.metric)}</span></div>
          <div class="check-text">${escapeHtml(c.plain_text)}</div>
        </div>
      `;
    })
    .join("");
  checksEl.querySelectorAll(".help-dot").forEach((b) => b.addEventListener("click", () => openGlossary(b.dataset.key)));

  if(!daily)return;
  renderOrderCard(data);
  renderOperationPlanBox(data.active_plan || null, data);
}

function renderOperationPlanBox(plan, data) {
  const box = $("opPlanBox");
  if (!box) return;
  const etf = Boolean((plan && plan.is_etf) ?? (data && data.is_etf));
  if (!plan) {
    clearTimeout(expiryTimers.get("chart-plan"));
    box.textContent = "点击核对计划，查看买价区间、数量和费用。保存后会在图上标出参考价位。";
    return;
  }
  const budgetTxt = Number(plan.budget_yuan || 0) > 0 ? `预算 ¥${Number(plan.budget_yuan).toLocaleString("zh-CN")}` : "预算为零";
  expireQuotes("chart-plan", [plan], () => { box.textContent = "报价到期，请重新核验计划"; });
  const allowBuy = plan.decision_contract?.allow_new_buy === true && plan.decision_contract.allowed_qty > 0;
  const qtyTxt = (!allowBuy || Number(plan.suggested_qty || 0) <= 0)
    ? (plan.buy_blocked_reason ? "⛔ 当前不可新买" : "⚠ 超预算买不起1手")
    : `上限 ${plan.suggested_qty} 股`;
  const warnText = plan.budget_warning || (!allowBuy ? plan.buy_blocked_reason : "");
  const warnHtml = warnText ? `<div class="risk-alert-box">${escapeHtml(warnText)}</div>` : "";
  const pushBtn = allowBuy && plan.id ? `<button class="btn btn-secondary btn-sm btn-push-plan" data-id="${plan.id}">📤 推到手机</button>` : "";
  box.innerHTML = `
    ${warnHtml}
    <div class="plan-grid">
      <div class="plan-kv buy"><div class="pk">参考买价区间（不追高）</div><div class="pv">¥${fmtPrice(plan.buy_low, etf)} ~ ${fmtPrice(plan.buy_high, etf)}</div></div>
      <div class="plan-kv sl"><div class="pk">止损参考</div><div class="pv">¥${fmtPrice(plan.stop_loss, etf)}</div></div>
      <div class="plan-kv tp"><div class="pk">止盈参考</div><div class="pv">¥${fmtPrice(plan.take_profit_1, etf)}</div></div>
      <div class="plan-kv"><div class="pk">浮盈保本线（${escapeHtml(budgetTxt)}）</div><div class="pv">¥${fmtPrice(plan.breakeven_trigger, etf)} · ${escapeHtml(qtyTxt)}</div></div>
    </div>
    <div class="plan-scenarios">${escapeHtml(plan.scenario_flat || "")}</div>
    <div class="toolbar" style="justify-content:space-between">
      <span class="small muted">计划日：${escapeHtml(plan.plan_date || "--")}（虚线已画在 K 线图上）</span>
      ${pushBtn}
    </div>
  `;
  const pb = box.querySelector(".btn-push-plan");
  if (pb) {
    pb.addEventListener("click", async () => {
      const r = await apiPost("/api/notify/plan", { plan_id: Number(pb.dataset.id) });
      showToast(r.ok ? r.message : (r.error || "推送失败"), r.ok ? "ok" : "error");
    });
  }
}

async function generateAndShowPlan(code, jumpToChart = false) {
  const res = await apiPost("/api/plans/generate", { code, budget: state.usableBudget, profile:state.profile,style:state.recStyle,asset_type:state.recAsset, save: true });
  if (!res.ok) {
    showToast(res.error || "生成计划失败", "error");
    return;
  }
  showToast(res.message, "ok");
  if (jumpToChart) {
    state.currentCode = code;
    switchTab("chart");
  } else if (state.currentAnalysis && state.currentAnalysis.code === code) {
    state.currentAnalysis.active_plan = res.plan;
    renderOperationPlanBox(res.plan, state.currentAnalysis);
    if (state.currentPeriod !== "intraday") drawPlanPriceLines(state.currentAnalysis);
  }
}

function renderStockIntel(d) {
  const listEl = $("stockNewsList");
  const riskBadge = $("stockRiskBadge");
  const riskBanner = $("stockRiskBanner");
  const srcLine = $("intelSourcesLine");
  const fundaBox = $("intelFundamentalsBox");
  const baseItems = d.base_news || [];
  const extraItems = d.extra_news || [];
  if (srcLine) srcLine.textContent = `本次来源：${(d.sources_used || ["东方财富个股资讯"]).join(" + ")}`;

  const funda = d.fundamentals;
  if (fundaBox) {
    if (funda) {
      fundaBox.classList.remove("hidden");
      const finaTxt = d.fina_info ? `<span><strong>ROE:</strong> ${d.fina_info.roe ?? "--"}%</span>` : "";
      const mfTxt = d.moneyflow_info ? `<span><strong>5日主力:</strong> ${d.moneyflow_info.net_5d_wan ?? "--"}万</span>` : "";
      fundaBox.innerHTML = `
        <span><strong>PE:</strong> ${funda.pe_ttm ?? "--"}</span>
        <span><strong>PB:</strong> ${funda.pb ?? "--"}</span>
        <span><strong>股息率:</strong> ${funda.dv_ttm != null ? funda.dv_ttm + "%" : "--"}</span>
        <span><strong>总市值:</strong> ${funda.total_mv_yi != null ? funda.total_mv_yi + "亿" : "--"}</span>
        ${finaTxt}${mfTxt}
        ${(funda.tags || []).map((t) => `<span class="tag ${t.includes("亏损") ? "pill-forbid" : "pill-buy"}">${escapeHtml(t)}</span>`).join("")}
      `;
    } else {
      fundaBox.classList.add("hidden");
    }
  }

  const floatEl = $("intelFloatWarn");
  if (floatEl) {
    const fl = d.float_info;
    if (fl && fl.count > 0) {
      floatEl.classList.remove("hidden");
      const first = (fl.upcoming_floats || [])[0] || {};
      floatEl.textContent = `⚠ 限售解禁预警：未来 60 天有 ${fl.count} 笔解禁（最近 ${first.date || ""}，占比 ${first.ratio_pct || 0}%）`;
    } else {
      floatEl.classList.add("hidden");
    }
  }

  const annEl = $("intelAnnBox");
  if (annEl) {
    const anns = d.announcements || [];
    if (anns.length) {
      annEl.classList.remove("hidden");
      annEl.innerHTML = `<strong>📢 官方公告（东财直连）</strong>` + anns.slice(0, 4).map((a) => `<a href="${escapeHtml(a.url || "#")}" target="_blank" rel="noopener noreferrer">${a.risk_hits && a.risk_hits.length ? "⚠ " : ""}[${escapeHtml((a.date || "").slice(5))}] ${escapeHtml(a.title)}</a>`).join("");
    } else {
      annEl.classList.add("hidden");
    }
  }

  const repEl = $("intelReportsBox");
  if (repEl) {
    const reps = d.reports || [];
    if (reps.length) {
      repEl.classList.remove("hidden");
      repEl.innerHTML = `<strong>📑 券商最新研报（东财免费）</strong>` + reps.slice(0, 3).map((r) => `<a href="${escapeHtml(r.url || "#")}" target="_blank" rel="noopener noreferrer">[${escapeHtml((r.publish_date || "").slice(5))} · ${escapeHtml(r.org_name)}${r.rating ? "·" + escapeHtml(r.rating) : ""}] ${escapeHtml(r.title)}</a>`).join("");
    } else {
      repEl.classList.add("hidden");
    }
  }

  const lhbEl = $("intelLhbBox");
  if (lhbEl) {
    const lhbs = d.longhubang || [];
    if (lhbs.length) {
      lhbEl.classList.remove("hidden");
      lhbEl.innerHTML = `<strong>🐉 近 10 日龙虎榜（防游资一日游）</strong>` + lhbs.slice(0, 3).map((l) => `<div class="small mt-4">${escapeHtml(l.trade_date)} · 净额 <strong class="${pctClass(l.net_amt_wan)}">${Number(l.net_amt_wan) >= 0 ? "+" : ""}${Number(l.net_amt_wan).toFixed(0)}万</strong> · <span class="muted">${escapeHtml((l.explanation || "").slice(0, 26))}</span></div>`).join("");
    } else {
      lhbEl.classList.add("hidden");
    }
  }

  const hardHits = d.hard_risk_hits || [];
  const softHits = d.risk_alerts || [];
  if (hardHits.length) {
    riskBadge.textContent = `⛔ 硬排雷命中`;
    riskBadge.className = "tag pill-forbid";
    riskBanner.classList.remove("hidden");
    riskBanner.textContent = `⛔ 重大风险关键词：【${hardHits.join("、")}】，建议回避！`;
  } else if (softHits.length) {
    riskBadge.textContent = `⚠ 发现风险词`;
    riskBadge.className = "tag pill-sell";
    riskBanner.classList.remove("hidden");
    riskBanner.textContent = `排雷提示：命中【${softHits.join("、")}】，买入前请核实。`;
  } else {
    riskBadge.textContent = "✅ 暂未扫到雷词";
    riskBadge.className = "tag pill-buy";
    riskBanner.classList.add("hidden");
  }

  const combinedHtml = [
    ...baseItems.map((n) => `
      <div class="news-mini-item ${n.sentiment || "neutral"}">
        <a class="news-mini-title" href="${escapeHtml(n.url || "#")}" target="_blank" rel="noopener noreferrer">${escapeHtml(n.title)}</a>
        <div class="news-meta"><span class="sent-tag sent-${n.sentiment || "neutral"}">${escapeHtml(n.sentiment_label || "中性")}</span><span>${escapeHtml(n.media || "东财")}</span><span>${escapeHtml((n.date || "").slice(5, 16))}</span></div>
      </div>
    `),
    ...extraItems.map((n) => `
      <div class="news-mini-item neutral">
        <a class="news-mini-title" href="${escapeHtml(n.url || "#")}" target="_blank" rel="noopener noreferrer">${escapeHtml(n.title)}</a>
        <div class="news-meta"><span class="sent-tag sent-neutral">${escapeHtml(n.source || "扩展搜索")}</span><span>${escapeHtml(n.site || "")}</span><span>${escapeHtml(n.published_at || "")}</span></div>
      </div>
    `),
  ];
  listEl.innerHTML = combinedHtml.length ? combinedHtml.join("") : '<div class="muted small">暂无相关新闻。</div>';
}

async function loadStockNews(code, name, forceRefresh = false) {
  const listEl = $("stockNewsList");
  const riskBadge = $("stockRiskBadge");
  if (!forceRefresh) {
    const cached = lruGet(state.intelCache, code, 180000);
    if (cached) {
      if (code === state.currentCode) renderStockIntel(cached);
      return;
    }
  }
  try {
    const cleanName = name && name !== code ? name : "";
    const params = new URLSearchParams();
    if (cleanName) params.set("name", cleanName);
    if (forceRefresh) params.set("refresh", "1");
    const qsStr = params.toString();
    const res = await apiGet(`/api/intel/${code}${qsStr ? "?" + qsStr : ""}`);
    const d = res.data || {};
    lruSet(state.intelCache, code, d);
    if (code !== state.currentCode) return;
    renderStockIntel(d);
  } catch (err) {
    if (code !== state.currentCode) return;
    riskBadge.textContent = "暂不可用";
    listEl.innerHTML = `<div class="muted small">加载失败：${escapeHtml(err.message)}</div>`;
  }
}

function renderOrderCard(data) {
  const dec = data.decision;
  const etf = Boolean(data.is_etf);
  const pm = data.paper_position;
  const plan = dec.plan || {};

  if (data.sim_date) {
    $("simDateTag").textContent = `模拟日：${data.sim_date}`;
  } else {
    apiGet("/api/broker/state").then((r) => {
      if (r.ok && r.data && r.data.account) $("simDateTag").textContent = `模拟日：${r.data.account.sim_date}`;
    }).catch(() => {});
  }

  const posBox = $("posBox");
  if (pm) {
    posBox.classList.remove("hidden");
    $("posQtyText").textContent = `${pm.qty} 股`;
    $("posAvailText").textContent = pm.avail_qty > 0 ? `${pm.avail_qty} 股` : `0 股（T+1 锁定）`;
    $("posCostText").textContent = "¥" + fmtPrice(pm.avg_cost, etf);
    $("posPnlText").textContent = `${fmtSignedMoney(pm.net_pnl)} (${fmtPct(pm.net_pnl_pct)})`;
    $("posPnlText").className = pm.net_pnl >= 0 ? "price-up" : "price-down";
    $("posStopText").textContent = "¥" + fmtPrice(pm.stop_loss, etf);
    $("posBeText").textContent = "¥" + fmtPrice(pm.breakeven_price, etf);
    const sellAllBtn = $("btnSellAll");
    if (pm.avail_qty <= 0) {
      sellAllBtn.disabled = true; sellAllBtn.textContent = "T+1 锁定中（去模拟账本推进交易日）"; sellAllBtn.className = "btn btn-secondary btn-block";
    } else if (pm.net_pnl > 0) {
      sellAllBtn.disabled = false; sellAllBtn.textContent = `已净赚 ¥${pm.net_pnl.toFixed(2)} · 一键落袋为安`; sellAllBtn.className = "btn btn-profit is-green btn-block";
    } else {
      sellAllBtn.disabled = false; sellAllBtn.textContent = pm.hit_stop ? "破止损线 · 立即纪律止损卖出" : "全部卖出"; sellAllBtn.className = "btn btn-profit btn-block";
    }
    $("btnSellHalf").disabled = pm.avail_qty < 200;
  } else {
    posBox.classList.add("hidden");
  }

  if(data.quote_freshness?.state!=="live"||data.risk_config.emergency_stop){
    $("btnSellAll").disabled=$("btnSellHalf").disabled=true;
  }
  const price = Number(dec.last_price || 0);
  const lotCost = Number(dec.lot_cost || (price * 100));
  const budget = Number(state.usableBudget || 0);
  const bWarn = $("budgetWarnOnChart");
  if (bWarn) {
    if (budget > 0 && lotCost > budget) {
      bWarn.classList.remove("hidden");
      bWarn.textContent = `💰 超预算提醒：买 1 手约需 ¥${lotCost.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}，超过你设定的预算 ¥${budget.toLocaleString("zh-CN")}（点右上角可改预算）。`;
    } else {
      bWarn.classList.add("hidden");
    }
  }
  $("buyQty").value = "";
  $("buyQty").placeholder = "模拟数量，手动输入";
  $("buyStopLoss").step = etf ? "0.001" : "0.01";
  $("buyStopLoss").value = fmtPrice(plan.stop_loss, etf);
  updateOrderEstimate();

  const buyBtn = $("btnBuySubmit");
  const lockHint = $("buyLockHint");
  if (data.quote_freshness?.state !== "live") {
    buyBtn.disabled = true; lockHint.classList.remove("hidden"); lockHint.textContent = "暂无有效盘中报价，仅供研究";
  } else if (Boolean(data.risk_config.emergency_stop)) {
    buyBtn.disabled = true; lockHint.classList.remove("hidden"); lockHint.textContent = "🛑 「一键急停」已开启。";
  } else if (dec.action === "FORBID" && Boolean(data.risk_config.enforce_gate)) {
    buyBtn.disabled = true; lockHint.classList.remove("hidden"); lockHint.textContent = "🔴 已触发「不抄底 / 不追高」红灯规则，买入按钮已锁定保护你。";
  } else {
    buyBtn.disabled = false; lockHint.classList.add("hidden");
  }
}

function updateOrderEstimate() {
  const data = state.currentAnalysis;
  if (!data) return;
  const etf = Boolean(data.is_etf);
  const price = Number(data.decision.last_price || 0);
  const qty = Math.max(0, Math.floor(Number($("buyQty").value || 0) / 100) * 100);
  const amt = qty * price;
  const feeBuy = etf ? Math.max(0.5, amt * 0.0001) : Math.max(5.0, amt * 0.00025);
  const feeSell = etf ? Math.max(0.5, amt * 0.0001) : Math.max(5.0, amt * 0.00025) + amt * 0.0005;
  const bePct = amt > 0 ? ((feeBuy + feeSell) / amt) * 100 : 0;
  $("orderEstInfo").textContent = `预计金额：${fmtMoney(amt)} ｜ 往返估算费：¥${(feeBuy + feeSell).toFixed(2)}（涨 ${bePct.toFixed(2)}% 即可回本）`;
}

function disposeCharts() {
  if (state.mainChart) { state.mainChart.remove(); state.mainChart = null; }
  if (state.macdChart) { state.macdChart.remove(); state.macdChart = null; }
  state.candleSeries = null;
  state.planPriceLines = [];
  state.boxPrimitive = null;
  $("chartHoverFloat")?.classList.add("hidden");
}

function drawPlanPriceLines(data) {
  if (!state.candleSeries) return;
  (state.planPriceLines || []).forEach((ln) => {
    try { state.candleSeries.removePriceLine(ln); } catch (e) { /* ignore */ }
  });
  state.planPriceLines = [];
  const plan = data?.period==="1d" && data.active_plan;
  if (!plan) return;
  const addLine = (price, color, title) => {
    if (!price || Number(price) <= 0) return;
    try {
      const ln = state.candleSeries.createPriceLine({
        price: Number(price),
        color,
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title,
      });
      state.planPriceLines.push(ln);
    } catch (e) { /* ignore */ }
  };
  addLine(plan.buy_low, "#2563eb", "买价");
  addLine(plan.stop_loss, "#dc2626", "止损");
  addLine(plan.take_profit_1, "#16a34a", "小目标");
}

function renderIntradayChart(intra) {
  disposeCharts();
  const mainEl = $("mainChart");
  if (!mainEl || typeof LightweightCharts === "undefined") return;
  const etf = Boolean(intra.is_etf);
  const points = intra.points || [];
  const preClose = Number(intra.pre_close || 0);
  const sum = intra.summary || {};

  $("intradayTipBox").className = `intraday-tip act-${sum.action || "WAIT"}`;
  $("intraBadge").textContent = sum.badge || "🟡 分时观察";
  $("intraBadge").className = "pill " + actionPillClass(sum.action);
  $("intraHeadline").textContent = sum.headline || "";
  $("intraDetail").textContent = `${sum.detail || ""}（${intra.source} · ${intra.trade_date || "--"}）`;

  const chart = LightweightCharts.createChart(mainEl, {
    width: mainEl.clientWidth || 760,
    height: 450,
    layout: { attributionLogo:false, background: { type: "solid", color: "#ffffff" }, textColor: "#334155" },
    grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: "#e2e8f0" },
    timeScale: { borderColor: "#e2e8f0", timeVisible: true, secondsVisible: false },
  });
  state.mainChart = chart;

  const priceSeries = chart.addAreaSeries({
    lineColor: "#2563eb",
    topColor: "rgba(37, 99, 235, 0.16)",
    bottomColor: "rgba(37, 99, 235, 0.01)",
    lineWidth: 2,
    priceFormat: { type: "price", precision: etf ? 3 : 2, minMove: etf ? 0.001 : 0.01 },
  });
  const avgSeries = chart.addLineSeries({
    color: "#f59e0b", lineWidth: 1.8, priceLineVisible: false, lastValueVisible: true,
    priceFormat: { type: "price", precision: etf ? 3 : 2, minMove: etf ? 0.001 : 0.01 },
  });

  const seen = new Set();
  const areaData = [], avgData = [], volData = [];
  for (let i = 0; i < points.length; i++) {
    const p = points[i];
    const t = toChartTime(p.time, "intraday");
    if (seen.has(t)) continue;
    seen.add(t);
    const prevP = i > 0 ? Number(points[i - 1].price) : preClose;
    areaData.push({ time: t, value: Number(p.price) });
    avgData.push({ time: t, value: Number(p.avg_price) });
    volData.push({ time: t, value: Number(p.volume || 0), color: Number(p.price) >= prevP ? "rgba(220,38,38,0.35)" : "rgba(22,163,74,0.35)" });
  }
  priceSeries.setData(areaData);
  avgSeries.setData(avgData);
  if (preClose > 0) {
    priceSeries.createPriceLine({ price: preClose, color: "#64748b", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: "昨收" });
  }
  const volSeries = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "" });
  volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.78, bottom: 0 } });
  volSeries.setData(volData);

  const markers = intra.markers || [];
  if (markers.length) {
    const lwcMarkers = [];
    const mSeen = new Set();
    for (const m of markers) {
      const t = toChartTime(m.time, "intraday");
      if (mSeen.has(t)) continue;
      mSeen.add(t);
      lwcMarkers.push({ time: t, position: m.action === "BUY" ? "belowBar" : "aboveBar", color: m.action === "BUY" ? "#15803d" : "#c2410c", shape: m.action === "BUY" ? "arrowUp" : "arrowDown", text: m.label });
    }
    lwcMarkers.sort((a, b) => a.time - b.time);
    priceSeries.setMarkers(lwcMarkers);
  }
  chart.timeScale().fitContent();

  $("markerFeed").innerHTML = markers.length
    ? markers.slice(-5).reverse().map((m) => `<span class="marker-chip" title="${escapeHtml(m.reason)}"><strong>${escapeHtml(m.label)}</strong> · ${escapeHtml(m.hm)} · ¥${fmtPrice(m.price, etf)}</span>`).join("")
    : `<span class="muted small">${sum.daily_forbid ? "日线禁入区，分时已屏蔽买点提示。" : "今日分时暂未触发回踩买点或冲高卖点。"}</span>`;
}

function renderKlineCharts(data) {
  disposeCharts();
  const mainEl = $("mainChart");
  const macdEl = $("macdChart");
  if (!mainEl || !macdEl || typeof LightweightCharts === "undefined") return;

  const period = data.period;
  const unit={"1d":"日","1w":"周","1mo":"月"}[period]||"根";
  const etf = Boolean(data.is_etf);
  const bars = data.bars || [];
  const ind = data.indicators || {};
  const chan = data.chanlun || {};
  const showMA = $("chkMA").checked;
  const showBOLL = Boolean($("chkBOLL")?.checked);
  const showST = Boolean($("chkSuperTrend")?.checked);
  const showVWAP = Boolean($("chkVWAP")?.checked);
  const showChan = $("chkChan").checked;
  const showMarkers = $("chkMarkers").checked;
  const showStateMarkers = $("chkStateMarkers") ? $("chkStateMarkers").checked : true;
  const showPatterns = $("chkPatterns").checked;
  const subchartMode = state.subchart || "macd";
  const ks = data.kline_studio || { current_state: null, state_markers: [], consensus: null };
  renderKlineStudioStatus(data, ks);
  const legItems = [];
  if (showMA) {
    legItems.push(["#f59e0b", `5${unit}均线`], ["#2563eb", `20${unit}均线`], ["#7c3aed", `60${unit}均线`]);
  }
  if (showST) legItems.push(["#dc2626", "SuperTrend看多"], ["#16a34a", "SuperTrend防守"]);
  if (showVWAP) legItems.push(["#db2777", "VWAP成本线"]);
  if (showBOLL) legItems.push(["#ea580c", "BOLL上轨"], ["#0d9488", "BOLL下轨"]);
  legItems.push(["#047857", "买点"], ["#be123c", "卖点"], ["#ea580c", "大涨别追"]);
  $("klineLegend").innerHTML = legItems.map(([c, lbl]) => `<span class="leg-item"><i class="dot" style="background:${c}"></i>${escapeHtml(lbl)}</span>`).join("");

  const kpData = data.kline_patterns || { patterns: [], recent_patterns: [], latest_explain: null };
  const patByChartTime = new Map();
  (kpData.patterns || []).forEach((p) => patByChartTime.set(toChartTime(p.time, period), p));
  const sigByChartTime = new Map();
  (data.decision.chart_markers || []).forEach((m) => sigByChartTime.set(toChartTime(m.time, period), m));
  const barByChartTime = new Map();
  bars.forEach((b, i) => barByChartTime.set(toChartTime(b.time, period), { bar: b, idx: i }));

  const baseOpts = {
    layout: { attributionLogo:false, background: { type: "solid", color: "#ffffff" }, textColor: "#334155" },
    grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: "#e2e8f0" },
    timeScale: { borderColor: "#e2e8f0", timeVisible: period.endsWith("m"), secondsVisible: false },
  };
  const mainChart = LightweightCharts.createChart(mainEl, { ...baseOpts, width: mainEl.clientWidth || 760, height: 420 });
  const macdChart = LightweightCharts.createChart(macdEl, { ...baseOpts, width: macdEl.clientWidth || 760, height: 150 });
  state.mainChart = mainChart;
  state.macdChart = macdChart;

  const candleSeries = mainChart.addCandlestickSeries({
    upColor: "#dc2626", downColor: "#16a34a",
    borderUpColor: "#dc2626", borderDownColor: "#16a34a",
    wickUpColor: "#dc2626", wickDownColor: "#16a34a",
    priceFormat: { type: "price", precision: etf ? 3 : 2, minMove: etf ? 0.001 : 0.01 },
  });
  state.candleSeries = candleSeries;

  const times = bars.map((b) => toChartTime(b.time, period));
  candleSeries.setData(bars.map((b, i) => ({ time: times[i], open: Number(b.open), high: Number(b.high), low: Number(b.low), close: Number(b.close) })));
  drawPlanPriceLines(data);

  const volSeries = mainChart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "" });
  volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
  volSeries.setData(bars.map((b, i) => ({ time: times[i], value: Number(b.volume || 0), color: Number(b.close) >= Number(b.open) ? "rgba(220,38,38,0.22)" : "rgba(22,163,74,0.22)" })));

  if (showMA) {
    const addMa = (arr, color, width) => {
      const s = mainChart.addLineSeries({ color, lineWidth: width, priceLineVisible: false, lastValueVisible: false });
      const pts = [];
      for (let i = 0; i < bars.length; i++) if (arr[i] !== null && arr[i] !== undefined) pts.push({ time: times[i], value: Number(arr[i]) });
      s.setData(pts);
    };
    addMa(ind.ma5 || [], "#f59e0b", 1.5);
    addMa(ind.ma20 || [], "#2563eb", 2);
    addMa(ind.ma60 || [], "#7c3aed", 1.5);
  }

  if (showBOLL && ind.boll) {
    const addBand = (arr, color, style, width = 1.2) => {
      const s = mainChart.addLineSeries({ color, lineWidth: width, lineStyle: style, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      const pts = [];
      for (let i = 0; i < bars.length; i++) if (arr[i] !== null && arr[i] !== undefined) pts.push({ time: times[i], value: Number(arr[i]) });
      s.setData(pts);
    };
    addBand(ind.boll.upper || [], "rgba(234,88,12,0.8)", LightweightCharts.LineStyle.Dashed, 1.3);
    addBand(ind.boll.mid || [], "rgba(14,165,233,0.7)", LightweightCharts.LineStyle.Dotted, 1.1);
    addBand(ind.boll.lower || [], "rgba(13,148,136,0.8)", LightweightCharts.LineStyle.Dashed, 1.3);
  }

  if (showVWAP && Array.isArray(ind.vwap20)) {
    const vwapS = mainChart.addLineSeries({ color: "#db2777", lineWidth: 1.7, lineStyle: LightweightCharts.LineStyle.Solid, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    const vPts = [];
    for (let i = 0; i < bars.length; i++) if (ind.vwap20[i] !== null && ind.vwap20[i] !== undefined) vPts.push({ time: times[i], value: Number(ind.vwap20[i]) });
    vwapS.setData(vPts);
  }

  if (showST && ind.supertrend && Array.isArray(ind.supertrend.line)) {
    const stLine = ind.supertrend.line;
    const stDir = ind.supertrend.dir || [];
    let segPts = [];
    let segDir = 0;
    const flushSeg = () => {
      if (segPts.length >= 2 && segDir !== 0) {
        const s = mainChart.addLineSeries({
          color: segDir === 1 ? "#dc2626" : "#16a34a",
          lineWidth: 2.1,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        s.setData(segPts);
      }
      segPts = [];
    };
    for (let i = 0; i < bars.length; i++) {
      const val = stLine[i];
      const dr = Number(stDir[i] || 0);
      if (val === null || val === undefined || dr === 0) {
        flushSeg();
        segDir = 0;
        continue;
      }
      if (segDir !== 0 && dr !== segDir) {
        flushSeg();
        segPts = [{ time: times[i], value: Number(val) }];
        segDir = dr;
      } else {
        segPts.push({ time: times[i], value: Number(val) });
        segDir = dr;
      }
    }
    flushSeg();
  }

  if (showChan) {
    const pens = chan.pens || [];
    if (pens.length) {
      const closedPens = pens.filter((p) => !p.live);
      const penPts = [];
      const seenT = new Set();
      closedPens.forEach((p, idx) => {
        if (idx === 0) { const t = toChartTime(p.start_time, period); if (!seenT.has(t)) { seenT.add(t); penPts.push({ time: t, value: Number(p.start_price) }); } }
        const t2 = toChartTime(p.end_time, period);
        if (!seenT.has(t2)) { seenT.add(t2); penPts.push({ time: t2, value: Number(p.end_price) }); }
      });
      penPts.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
      if (penPts.length >= 2) {
        const pl = mainChart.addLineSeries({ color: "#0f172a", lineWidth: 1.8, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
        pl.setData(penPts);
      }
      const livePen = pens.find((p) => p.live);
      if (livePen) {
        const t0 = toChartTime(livePen.start_time, period);
        const t1 = toChartTime(livePen.end_time, period);
        if (t0 !== t1) {
          const ll = mainChart.addLineSeries({ color: "#334155", lineWidth: 1.8, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
          ll.setData([{ time: t0, value: Number(livePen.start_price) }, { time: t1, value: Number(livePen.end_price) }]);
        }
      }
    }
    const centers = chan.centers || [];
    if (centers.length && typeof candleSeries.attachPrimitive === "function") {
      try {
        const prim = new CenterBoxPrimitive(centers.map((z) => ({
          t1: toChartTime(z.start_time, period), t2: toChartTime(z.end_time, period),
          zd: Number(z.zd), zg: Number(z.zg),
          zdLabel: fmtPrice(z.zd, etf), zgLabel: fmtPrice(z.zg, etf), live: Boolean(z.live),
        })));
        candleSeries.attachPrimitive(prim);
        state.boxPrimitive = prim;
      } catch (e) { /* ignore */ }
    }
  }

  // ★ 合并买卖提示 + 卖点/K线状态预警 + K 线大白话形态（最新关键状态必显，其余稀疏防重叠）
  const candidates = [];
  if (showStateMarkers) {
    (ks.state_markers || []).forEach((m) => {
      const isSell = m.kind === "sell";
      const isWarn = m.kind === "warn";
      const isLast = Number(m.bar_idx) === bars.length - 1;
      candidates.push({
        bar_idx: Number(m.bar_idx),
        time: toChartTime(m.time, period),
        priority: isLast ? 5 : 4,
        position: isSell || isWarn ? "aboveBar" : "belowBar",
        color: isSell ? "#be123c" : isWarn ? "#ea580c" : "#047857",
        shape: isSell ? "arrowDown" : isWarn ? "circle" : "arrowUp",
        text: m.label,
      });
    });
  }
  if (showMarkers) {
    (data.decision.chart_markers || []).forEach((m) => {
      candidates.push({
        bar_idx: Number(m.bar_idx),
        time: toChartTime(m.time, period),
        priority: 2,
        position: m.action === "SELL" ? "aboveBar" : "belowBar",
        color: m.action === "BUY" ? "#15803d" : m.action === "SELL" ? "#c2410c" : "#64748b",
        shape: m.action === "BUY" ? "arrowUp" : m.action === "SELL" ? "arrowDown" : "circle",
        text: m.label,
      });
    });
  }
  if (showPatterns) {
    (kpData.patterns || []).forEach((p) => {
      // 默认过滤吵闹的十字星/光头光脚不上图
      if (p.show_on_chart === false) return;
      candidates.push({
        bar_idx: Number(p.bar_idx),
        time: toChartTime(p.time, period),
        priority: 1,
        position: p.bias === "bear" ? "aboveBar" : "belowBar",
        color: p.bias === "bull" ? "#0284c7" : "#9333ea",
        shape: p.bias === "bull" ? "arrowUp" : "arrowDown",
        text: p.chart_label || p.short_label,
      });
    });
  }

  // 只看最近 120 根视口范围，倒序贪心挑选间距 >= 4 根且不超过 12 个的核心标记
  const minBar = Math.max(0, bars.length - 115);
  const filtered = candidates
    .filter((c) => c.bar_idx >= minBar)
    .sort((a, b) => (b.priority !== a.priority ? b.priority - a.priority : b.bar_idx - a.bar_idx));

  const picked = [];
  for (const c of filtered) {
    if (picked.length >= 12) break;
    if (picked.some((p) => Math.abs(p.bar_idx - c.bar_idx) < 4)) continue;
    picked.push(c);
  }
  picked.sort((a, b) => a.bar_idx - b.bar_idx);
  if (picked.length) {
    candleSeries.setMarkers(picked.map(({ time, position, color, shape, text }) => ({ time, position, color, shape, text })));
  }

  const combinedFeed = [
    ...(ks.state_markers || []).slice(-4).map((m) => ({
      label: m.label, time: m.time, price: m.price, reason: m.reason, tone: m.kind,
    })),
    ...(data.decision.chart_markers || []).slice(-3).map((m) => ({
      label: m.label, time: m.time, price: m.price, reason: m.reason, tone: m.action === "BUY" ? "buy" : "sell",
    })),
  ].sort((a, b) => (String(a.time) < String(b.time) ? 1 : -1)).slice(0, 6);
  $("markerFeed").innerHTML = combinedFeed.length
    ? combinedFeed.map((m) => `<span class="marker-chip mc-${escapeHtml(m.tone || "neutral")}" title="${escapeHtml(m.reason)}"><strong>${escapeHtml(m.label)}</strong> · ${escapeHtml(m.time)} · ¥${fmtPrice(m.price, etf)}</span>`).join("")
    : '<span class="muted small">当前区间暂无显著买卖或预警提示</span>';

  const subTitleEl = $("subchartTitle");
  if (subchartMode === "rsi") {
    if (subTitleEl) subTitleEl.textContent = "RSI14 强弱摆动（≥70 偏热防追高，≤30 超卖等企稳收阳）";
    const rsiArr = ind.rsi14 || [];
    const rsiS = macdChart.addLineSeries({ color: "#7c3aed", lineWidth: 1.8, priceLineVisible: false, lastValueVisible: true });
    rsiS.setData(bars.map((_, i) => (rsiArr[i] != null ? { time: times[i], value: Number(rsiArr[i]) } : null)).filter(Boolean));
    rsiS.createPriceLine({ price: 70, color: "#ef4444", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: "70超买" });
    rsiS.createPriceLine({ price: 30, color: "#10b981", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: "30超卖" });
  } else if (subchartMode === "kdj" && ind.kdj) {
    if (subTitleEl) subTitleEl.textContent = "KDJ 随机指标（K上穿D金叉偏多，J>95 短线偏热勿追）";
    const addSub = (arr, color, w = 1.4) => {
      const s = macdChart.addLineSeries({ color, lineWidth: w, priceLineVisible: false, lastValueVisible: false });
      s.setData(bars.map((_, i) => (arr[i] != null ? { time: times[i], value: Number(arr[i]) } : null)).filter(Boolean));
      return s;
    };
    const kS = addSub(ind.kdj.k || [], "#2563eb", 1.6);
    addSub(ind.kdj.d || [], "#f59e0b", 1.5);
    addSub(ind.kdj.j || [], "#9333ea", 1.2);
    kS.createPriceLine({ price: 80, color: "#ef4444", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: false });
    kS.createPriceLine({ price: 20, color: "#10b981", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: false });
  } else if (subchartMode === "obv" && Array.isArray(ind.obv)) {
    if (subTitleEl) subTitleEl.textContent = "OBV 能量潮（价格横盘但 OBV 持续向上=主力悄悄吸筹）";
    const obvS = macdChart.addAreaSeries({
      lineColor: "#0284c7",
      topColor: "rgba(2,132,199,0.22)",
      bottomColor: "rgba(2,132,199,0.02)",
      lineWidth: 1.8,
      priceLineVisible: false,
      lastValueVisible: true,
    });
    obvS.setData(bars.map((_, i) => ({ time: times[i], value: Number(ind.obv[i] || 0) })));
  } else {
    if (subTitleEl) subTitleEl.textContent = "MACD 动能（红柱变强=涨势有力，新高但红柱变短=涨不动了）";
    const macd = ind.macd || { dif: [], dea: [], hist: [] };
    const histSeries = macdChart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
    histSeries.setData(bars.map((_, i) => ({ time: times[i], value: Number(macd.hist[i] || 0), color: Number(macd.hist[i] || 0) >= 0 ? "rgba(220,38,38,0.72)" : "rgba(22,163,74,0.72)" })));
    const difSeries = macdChart.addLineSeries({ color: "#2563eb", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
    difSeries.setData(bars.map((_, i) => ({ time: times[i], value: Number(macd.dif[i] || 0) })));
    const deaSeries = macdChart.addLineSeries({ color: "#f59e0b", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
    deaSeries.setData(bars.map((_, i) => ({ time: times[i], value: Number(macd.dea[i] || 0) })));
  }

  if (bars.length > 110) {
    const range = { from: bars.length - 110, to: bars.length + 3 };
    mainChart.timeScale().setVisibleLogicalRange(range);
    macdChart.timeScale().setVisibleLogicalRange(range);
  } else {
    mainChart.timeScale().fitContent();
    macdChart.timeScale().fitContent();
  }

  mainChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (state.syncingRange || !range) return;
    state.syncingRange = true; macdChart.timeScale().setVisibleLogicalRange(range); state.syncingRange = false;
  });
  macdChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (state.syncingRange || !range) return;
    state.syncingRange = true; mainChart.timeScale().setVisibleLogicalRange(range); state.syncingRange = false;
  });

  // 渲染底部解读卡 + 图表内左上角浮动白话气泡
  renderKlineExplainCard(data, kpData);
  const floatEl = $("chartHoverFloat");
  mainChart.subscribeCrosshairMove((param) => {
    if (!param || !param.time) {
      floatEl.classList.add("hidden");
      updateLiveKlineExplain(kpData.latest_explain, etf, true);
      return;
    }
    const hit = barByChartTime.get(param.time);
    if (!hit) {
      floatEl.classList.add("hidden");
      return;
    }
    const prevBar = hit.idx > 0 ? bars[hit.idx - 1] : null;
    const info = explainBarClient(hit.bar, prevBar, etf);
    const pat = patByChartTime.get(param.time) || null;
    const sig = sigByChartTime.get(param.time) || null;
    info.pattern = pat;
    updateLiveKlineExplain(info, etf, hit.idx === bars.length - 1);

    let extraHtml = "";
    if (sig) extraHtml += `<div style="margin-top:3px;color:#15803d"><strong>提示「${escapeHtml(sig.label)}」：</strong>${escapeHtml(sig.reason)}</div>`;
    if (pat) extraHtml += `<div style="margin-top:3px;color:#4338ca"><strong>形态「${escapeHtml(pat.chart_label)}（${escapeHtml(pat.name)}）」：</strong>${escapeHtml(pat.meaning)}</div>`;
    floatEl.innerHTML = `
      <div class="hf-title">
        <span>${escapeHtml(info.time)}</span>
        <span class="${pctClass(info.pct)}">${escapeHtml(info.kind)} ${fmtPct(info.pct)}</span>
      </div>
      <div>${escapeHtml(info.plain_sentence)}</div>
      ${extraHtml}
    `;
    floatEl.classList.remove("hidden");
  });
}

function explainBarClient(bar, prevBar, isEtf) {
  const o = Number(bar.open), c = Number(bar.close), h = Number(bar.high), l = Number(bar.low);
  const upper = Math.max(0, h - Math.max(o, c));
  const lower = Math.max(0, Math.min(o, c) - l);
  const rng = Math.max(h - l, 1e-9);
  const bp = o > 0 ? (Math.abs(c - o) / o) * 100 : 0;
  let pct = Number(bar.pct || 0);
  if (!pct && prevBar && Number(prevBar.close) > 0) pct = ((c - Number(prevBar.close)) / Number(prevBar.close)) * 100;
  const bigTh = isEtf ? 2.0 : 3.2, midTh = isEtf ? 0.8 : 1.2;
  let kind = "平盘/十字", tone = "多空打成平手";
  if (c > o) {
    if (bp >= bigTh) { kind = "大阳线"; tone = "买方非常强势"; }
    else if (bp >= midTh) { kind = "中阳线"; tone = "买方明显占优"; }
    else { kind = "小阳线"; tone = "买方略占上风"; }
  } else if (c < o) {
    if (bp >= bigTh) { kind = "大阴线"; tone = "卖方砸盘很猛"; }
    else if (bp >= midTh) { kind = "中阴线"; tone = "卖方占优"; }
    else { kind = "小阴线"; tone = "小幅回落"; }
  }
  const ur = upper / rng, lr = lower / rng;
  const uTxt = ur >= 0.35 ? "冲高有明显卖压" : ur <= 0.12 ? "上方抛压较轻" : "上方正常换手";
  const lTxt = lr >= 0.35 ? "跌下去有资金托住" : lr <= 0.12 ? "下方承接试探少" : "下方有一定缓冲";
  return { time: String(bar.time), kind, pct: Number(pct.toFixed(2)), open: o, close: c, high: h, low: l, plain_sentence: `${kind}（${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%），${tone}；${uTxt}，${lTxt}。` };
}

function updateLiveKlineExplain(info, isEtf, isLatest) {
  const el = $("klineLiveBar");
  if (!el || !info) return;
  const pat = info.pattern;
  const patBadge = pat ? `<span class="tag pat-${escapeHtml(pat.bias)}">白话提示：${escapeHtml(pat.chart_label || pat.short_label)}（${escapeHtml(pat.name)}）</span>` : '<span class="tag tag-neutral">常规 K 线</span>';
  el.innerHTML = `
    <div class="kline-live-top">
      <strong>${isLatest ? "最新一根" : "当前所指"} · ${escapeHtml(info.time)}</strong>
      <span class="${pctClass(info.pct)}"><strong>${escapeHtml(info.kind)} ${fmtPct(info.pct)}</strong></span>
      <span class="muted small">开 ${fmtPrice(info.open, isEtf)} / 高 ${fmtPrice(info.high, isEtf)} / 低 ${fmtPrice(info.low, isEtf)} / 收 ${fmtPrice(info.close, isEtf)}</span>
      ${patBadge}
    </div>
    <div>${escapeHtml(info.plain_sentence)}</div>
    ${pat ? `<div class="small mt-4"><strong>实操提醒：</strong>${escapeHtml(pat.action_tip)}</div>` : ""}
  `;
}

function renderKlineExplainCard(data, kpData) {
  updateLiveKlineExplain(kpData.latest_explain, Boolean(data.is_etf), true);
  const chipsEl = $("klinePatternChips");
  const detailEl = $("klinePatternDetail");
  const recents = kpData.recent_patterns || [];
  if (!recents.length) {
    chipsEl.innerHTML = '<span class="muted small">近期暂无显著经典形态。</span>';
    detailEl.classList.add("hidden");
    return;
  }
  const showDetail = (pat, activeBtn) => {
    chipsEl.querySelectorAll(".pat-chip").forEach((c) => c.classList.remove("active"));
    if (activeBtn) activeBtn.classList.add("active");
    const biasTxt = pat.bias === "bull" ? "偏多参考" : pat.bias === "bear" ? "偏空警示" : "变盘犹豫";
    detailEl.className = `kline-pat-detail bias-${pat.bias}`;
    detailEl.innerHTML = `
      <div class="pat-d-title">${escapeHtml(pat.chart_label || pat.short_label)} · ${escapeHtml(pat.name)} · ${escapeHtml(pat.time)}（${biasTxt}）</div>
      <div class="pat-d-line"><strong>长啥样：</strong>${escapeHtml(pat.what)}</div>
      <div class="pat-d-line"><strong>说明啥：</strong>${escapeHtml(pat.meaning)}</div>
      <div class="pat-d-line"><strong>怎么应对：</strong>${escapeHtml(pat.action_tip)}</div>
    `;
  };
  chipsEl.innerHTML = recents
    .map((p, idx) => {
      const icon = p.bias === "bull" ? "🟢" : p.bias === "bear" ? "🟠" : "⚪";
      return `<button class="pat-chip pat-${escapeHtml(p.bias)}" data-idx="${idx}">${icon} ${escapeHtml(p.chart_label || p.short_label)} · ${escapeHtml(String(p.time).slice(5, 16))}</button>`;
    })
    .join("");
  chipsEl.querySelectorAll(".pat-chip").forEach((btn) => btn.addEventListener("click", () => showDetail(recents[Number(btn.dataset.idx)], btn)));
  showDetail(recents[0], chipsEl.querySelector(".pat-chip"));
}

/* ---------- 策略选股 ---------- */
function screenParams() {
  return new URLSearchParams({style:state.recStyle,asset_type:state.recAsset,budget:state.usableBudget,profile:state.profile});
}

async function loadScreener() {
  if (!$("recBody")) return;
  const revision = ++state.screenRev;
  state.lastScreen = null;
  $("filterDetails").textContent = "";
  $("recAssetGroup").hidden = ["etf_rotation","ashare_steady"].includes(state.recStyle);
  $("recSourcePill").textContent = $("hotNewsSectorStrip").textContent = "";
  $("recBody").innerHTML = '<tr><td colspan="5" class="center muted pad-lg">正在核对行情和风险…</td></tr>';
  $("screenVerdict").textContent = "";
  $("recScreenMeta").textContent = "扫描中…";
  $("dataHealthText").textContent = "正在检查行情覆盖范围…";
  $("budgetFilterBanner").classList.add("hidden");
  $("aiPickBox").classList.add("hidden");
  try {
    const scrRes = await apiGet("/api/recommend/screen?" + screenParams());
    if (revision !== state.screenRev) return;
    renderScreener(scrRes.data);
  } catch (err) {
    if (revision !== state.screenRev) return;
    $("dataHealthText").textContent = "未取得本轮结果";
    $("recScreenMeta").textContent = "可点击刷新重试";
    $("recBody").innerHTML = `<tr><td colspan="5" class="center price-up pad-lg">筛选失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderCapitalPlan(cp) {
  const el = $("capitalPlanCard");
  if (!el) return;
  if (!cp) {
    el.classList.add("hidden");
    return;
  }
  el.classList.remove("hidden");

  const isIncomplete = Boolean(cp.valuation_incomplete || cp.total_assets == null);
  const pnlCls = isIncomplete ? "" : pctClass(cp.total_pnl);
  const existing = cp.existing_holdings_actions || [];
  const buys = isIncomplete ? [] : (cp.suggested_buys || []);
  const watchNext = cp.watch_next || [];
  const lastSnap = cp.last_valid_snapshot || null;

  const existingHtml = existing.length
    ? existing.map((h) => `
        <div class="cp-hold-row">
          <div>
            <span class="pill ${escapeHtml(h.coach_pill || "pill-wait")}" style="font-size:11px;padding:1px 7px;margin-right:4px">${escapeHtml(h.coach_badge)}</span>
            <span>${escapeHtml(h.one_line_action)}</span>
            ${h.fee_warning ? `<div class="small" style="color:#b45309;margin-top:2px">${escapeHtml(h.fee_warning)}</div>` : ""}
          </div>
          <span class="col-nowrap small ${h.net_pnl == null ? "muted" : pctClass(h.net_pnl)}"><strong>${h.net_pnl == null ? "估值未知" : fmtSignedMoney(h.net_pnl)}</strong></span>
        </div>
      `).join("")
    : '<div class="muted small">目前实盘空仓，没有昨天留下的旧持仓需要处理。</div>';

  let buyPlanHtml = "";
  if (buys.length) {
    buyPlanHtml = buys.map((b, i) => {
      const etf = Boolean(b.is_etf);
      const dc = b.decision_contract || {};
      const canBuy = dc.allow_new_buy === true && Number(dc.allowed_qty) > 0;
      return `
        <div class="cp-buy-card">
          <div>
            <div>
              <span class="tag pill-buy">${escapeHtml(b.tag || "推荐")}</span>
              <strong>${escapeHtml(b.name)}</strong> <span class="muted small">${escapeHtml(b.code)}</span>
              · ${canBuy ? `上限 <strong>${b.suggested_qty} 股（${b.lots} 手）</strong> ≈ <strong>¥${Number(b.est_cost).toFixed(2)}</strong>` : `<strong>暂不可买（${escapeHtml(dc.blocked_reason || "受限")}）</strong>`}
            </div>
            <div class="muted small mt-4">现 ¥${fmtPrice(b.price, etf)} ｜ 买入费用 ${fmtMoney(dc.fee_yuan)} ｜ 止损 ¥${fmtPrice(b.stop_loss, etf)} ｜ 目标 ¥${fmtPrice(b.target_price, etf)} ｜ ${escapeHtml(b.fee_tip || "")}</div>
          </div>
          ${canBuy ? `<button class="btn btn-primary btn-sm btn-cp-buy col-nowrap" data-idx="${i}">确认计划并登记</button>` : `<span class="tag tag-neutral col-nowrap">已锁定</span>`}
        </div>
      `;
    }).join("");
  } else {
    const watchHtml = watchNext.length
      ? `<div class="cp-watch-strip"><span class="small muted">先观察等绿灯：</span>${watchNext.map((w) => `<button class="chip btn-cp-watch" data-code="${escapeHtml(w.code)}">${escapeHtml(w.name)}（1手¥${Number(w.lot_cost).toFixed(0)}·${escapeHtml(w.badge)}）</button>`).join("")}</div>`
      : "";
    buyPlanHtml = `<div class="cp-hold-cash-box">${escapeHtml(cp.hold_cash_reason || "今天暂不买新票，耐心持有现金与现有持仓。")}${watchHtml}</div>`;
  }

  const assetsMetricHtml = isIncomplete
    ? `<span>浮动总资产 <strong>估值未知</strong>${lastSnap ? ` <span class="muted small">(上次 ${escapeHtml(lastSnap.snap_date)}: ¥${Number(lastSnap.total_assets || 0).toFixed(2)})</span>` : ""}</span>`
    : `<span>浮动总资产 <strong>¥${Number(cp.total_assets || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong>（<strong class="${pnlCls}">${fmtSignedMoney(cp.total_pnl)} / ${fmtPct(cp.total_pnl_pct)}</strong>）</span>`;
  const posMetricHtml = isIncomplete
    ? `<span>持仓 <strong>估值未知</strong>（失败 ${Number(cp.failed_holdings || 0)} 只）</span>`
    : `<span>持仓 <strong>¥${Number(cp.holdings_mv || 0).toFixed(1)}</strong>（仓位 <strong>${Number(cp.position_ratio || 0).toFixed(1)}%</strong> / 上限 ${Number(cp.regime_max_pos_pct ?? 40).toFixed(0)}%）</span>`;

  el.innerHTML = `
    <div class="cp-head">
      <h3>🧭 账户与可用额度 ${isIncomplete ? '<span class="qf-badge qf-missing">估值不完整</span>' : ""}</h3>
      <div class="cp-metrics-strip">
        ${assetsMetricHtml}
        ${posMetricHtml}
        <span>可用现金 <strong>¥${Number(cp.real_cash || 0).toFixed(1)}</strong></span>
        <span>今日可新增额度 <strong>¥${Number(cp.deployable_cash || 0).toFixed(0)}</strong></span>
      </div>
    </div>
    <div class="cp-grid">
      <div class="cp-box">
        <div class="cp-box-title">
          <span>① 持仓检查</span>
          <button class="btn btn-ghost btn-sm" id="btnCpGoHoldings" style="padding:2px 6px;font-size:11.5px">去持仓管理 ↗</button>
        </div>
        ${existingHtml}
      </div>
      <div class="cp-box">
        <div class="cp-box-title"><span>② 可分配标的</span><span class="muted small">${buys.length ? `预计动用 ¥${Number(cp.planned_spend || 0).toFixed(2)}` : "暂无分配"}</span></div>
        ${buyPlanHtml}
      </div>
    </div>
    <div class="small muted mt-8">按当前分配，预计剩余现金 ${fmtMoney(cp.remaining_cash_after_plan)}。仅在成交后登记，保存计划不会下单。</div>
  `;

  const goBtn = $("btnCpGoHoldings");
  if (goBtn) goBtn.addEventListener("click", () => switchTab("holdings"));
  el.querySelectorAll(".btn-cp-buy").forEach((b) => b.addEventListener("click", () => {
    const pick = buys[Number(b.dataset.idx)];
    if (!pick) return;
    verifyHolding(pick);
  }));
  el.querySelectorAll(".btn-cp-watch").forEach((b) => b.addEventListener("click", () => {
    state.currentCode = b.dataset.code;
    switchTab("chart");
  }));
}

function renderScreener(d) {
  if (!$("recBody")) return;
  const sorting = state.lastScreen === d;
  state.lastScreen = d;
  $("scoreSort").textContent = (d.style === "all" ? "综合分" : "分类分") + (state.ascending ? " ↑" : " ↓");
  $("filterDetails").textContent = "一手超预算 " + d.filtered_out_count + " 只 · 行业去重 " + d.deduped_count +
    " 只 · 风险排除 " + d.vetoed_count + " 只 · 取价失败 " + d.failed_count + " 只。" + (d.filtered_out_samples || []).join("、");
  if (!sorting) renderCapitalPlan(d.capital_plan);
  const dhEl = $("dataHealthBanner");
  const dhTxt = $("dataHealthText");
  const cov = d.coverage_summary || {};
  if (dhEl && dhTxt) {
    const st = cov.status || (Number(d.failed_count || 0) > 0 || Number(d.stale_count || 0) > 0 ? "degraded" : "ready");
    dhEl.className = `data-health-banner dh-${st}`;
    const pc = d.pool_changes || {};
    const pcTxt = pc.initialized ? " ｜ 候选池基线已建立" : ((pc.entered?.length || pc.exited?.length) ? ` ｜ 新入池 ${pc.entered?.length || 0} · 移出 ${pc.exited?.length || 0}` : "");
    dhTxt.textContent = (cov.banner_text || `覆盖：成功 ${d.scanned_count || 0}/${d.candidate_count || d.scanned_count || 0}，失败 ${d.failed_count || 0}，过期 ${d.stale_count || 0}`) + pcTxt;
  }
  $("recSourcePill").textContent = "";
  $("recSourcePill").parentElement.hidden = !d.hot_news_sectors?.length;
  dhTxt.textContent += " · " + sourceLabel(d.source_label);
  const bTxt = Number(d.usable_budget || 0) > 0 ? `预算 ¥${Number(d.usable_budget).toLocaleString("zh-CN")}` : "预算为零";
  $("recScreenMeta").textContent = `${d.style_label} · ${d.market_regime?.profile_label || ""} ｜ ${bTxt} ｜ 扫描 ${d.scanned_count} 只 ｜ 更新 ${String(d.generated_at || "").slice(11, 16)}`;

  if (d.capital_plan) {
    const cp = d.capital_plan;
    $("recScreenMeta").textContent += " · " + (cp.manual ? "手动" : "生效") + "单只 " + cp.single_pct + "% " + fmtMoney(cp.single_yuan) + " · 总仓 " + cp.regime_max_pos_pct + "%";
  }
  const regEl = $("regimeMiniBadge");
  const reg = d.market_regime;
  if (regEl && reg) {
    regEl.className = `regime-mini mode-${reg.mode || "caution"}`;
    regEl.textContent = reg.label;
    regEl.title = reg.detail || "";
  }

  const bfEl = $("budgetFilterBanner");
  if (bfEl) {
    if (Number(d.filtered_out_count || 0) > 0) {
      bfEl.classList.remove("hidden");
      bfEl.textContent = `已排除 ${d.filtered_out_count} 只超出预算的标的。`;
    } else {
      bfEl.classList.add("hidden");
    }
  }

  const secStrip = $("hotNewsSectorStrip");
  const secs = d.hot_news_sectors || [];
  secStrip.innerHTML = secs.length
    ? `<strong class="small">今日快讯催化：</strong>` +
      secs.map((s) => `<span class="tag ${s.score > 0 ? "pill-buy" : s.score < 0 ? "pill-forbid" : "tag-neutral"}">${escapeHtml(s.sector)} (${s.score > 0 ? "+" : ""}${s.score})</span>`).join("")
    : "";

  const items = [...(d.items || [])].sort((a,b) => (state.ascending ? 1 : -1)*(a.score-b.score) || a.code.localeCompare(b.code));
  if (!sorting) expireQuotes("screen",items,() => {
    state.lastScreen = null;
    $("recBody").replaceChildren();
    $("screenVerdict").textContent = "报价到期，请刷新候选列表";
    $("aiPickBox").classList.add("hidden");
  });
  const eligible = items.filter(it => it.decision_contract?.allow_new_buy === true);
  $("screenVerdict").textContent = !d.scanned_count ? "未取得有效行情，暂不推荐。请检查数据状态后刷新。" :
    `列表中 ${d.matched_count || 0} 只符合偏好 · ${eligible.length} 只获分配　${eligible.length ?
      eligible.map(it => it.name + " 含费 " + fmtMoney(it.decision_contract.max_amount_yuan)).join("　") :
      (items.length && items.every(it => it.quote_freshness?.state !== "live") ? "缺少有效盘中报价，全部仅供研究。允许 0 股表示当前不能执行，盘中需重新核验。" : d.capital_plan?.hold_cash_reason || "暂无可用额度。")}`;
  const tbody = $("recBody");
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="center muted pad-lg">当前预算或条件下暂无标的。</td></tr>';
    return;
  }
  tbody.innerHTML = items
    .map((it, idx) => {
      const etf = Boolean(it.is_etf);
      const sCls = it.hard_veto ? "score-low" : (it.score >= 72 ? "score-high" : it.score >= 52 ? "score-mid" : "score-low");
      const dc = it.decision_contract;
      const check = it.profile_check || {}, hist = it.profile_history || {};
      const lotTxt = dc?.allow_new_buy === true ? `上限 ${dc.allowed_qty} 股` : "仅研究 · 0 股";
      const evidence = (check.checks || []).map(c => (c.ok ? "符合 · " : "未满足 · ") + escapeHtml(c.text)).join("<br>");
      const rules = (it.custom_rule_matches || []).map(r => escapeHtml(r.rule_name) + " · " + (r.matched ? "命中" : escapeHtml(r.failed_conditions.join("，")))).join("<br>");
      const sample = hist.count ? `${hist.count} 次中 ${hist.positive} 次为正，平均 ${fmtPct(hist.mean)}，最差 ${fmtPct(hist.worst)}${hist.count < 10 ? "（样本偏少）" : ""}` : "暂无可比较样本";
      const stratTags = (it.matched_strategies || it.sequoia_tags || []).slice(0, 3).map((t) => `<span class="tag tag-etf">${escapeHtml(t)}</span>`).join(" ");
      const current = ["live", "closed"].includes(it.quote_freshness?.state);
      const summary = !current ? "行情待更新，暂不判断" :
        it.hard_veto || it.action === "FORBID" ? "有风险，暂时排除" :
        it.action === "SELL" ? "走势转弱，暂不新增" :
        !check.passed ? check.reason :
        it.action !== "BUY" ? "偏好条件符合，等待买入信号" :
        dc?.allow_new_buy ? "价格、趋势和成交量均符合" : "符合偏好，尚未分配资金";
      const detail = `<details><summary>看依据和历史表现</summary>
        ${escapeHtml((it.reasons || []).join(" · "))}<br>
        <b>${componentLabels(it.component_scores)}</b> 分数不代表上涨概率。<br>来源 · ${escapeHtml((it.pool_tags || []).join("、"))}
        ${dimGridHtml(it.dimensions)}${stratTags}<br>止损参考 ¥${fmtPrice(it.stop_loss, etf)} · 目标参考 ¥${fmtPrice(it.target_price, etf)}<br>${evidence}<br>${rules}
        <p>偏好条件回放 · ${sample}</p><small>仅统计此标的符合偏好的历史片段。次日开盘买一手，第五日收盘卖出，扣费用、不计滑点，不代表完整策略或未来收益。</small></details>`;
      const extraTag = it.hard_veto ? '<span class="tag pill-forbid">⛔ 硬排雷</span>' : (it.is_vcp ? '<span class="tag pill-buy">VCP</span>' : "");
      const oppReasons = (it.opposing_reasons || []);
      const oppHtml = oppReasons.length ? `<div class="opposing-line">⚠ 反对/风险：${escapeHtml(oppReasons.slice(0, 2).join("；"))}</div>` : "";

      return `
        <tr>
          <td>
            <strong>${escapeHtml(it.name)}</strong>
            <span class="tag ${etf ? "tag-etf" : "tag-stock"}">${etf ? "ETF" : "A股"}</span>
            <span class="pill ${actionPillClass(it.action)}" style="font-size:11px;padding:1px 6px">${escapeHtml(it.hard_veto ? "排除" : it.action === "SELL" ? "走弱" : it.action === "FORBID" ? "排除" : dc?.allow_new_buy ? "可核对" : "观察")}</span>
            ${extraTag}<div class="score-line"><b class="score-badge ${sCls}">${it.score} 分</b> ${d.style === "all" ? "综合" : "分类"}</div>
            <div class="muted small mt-4">${escapeHtml(it.code)} · ${qfBadgeHtml(it.quote_freshness)}</div>

          </td>
          <td class="num col-nowrap"><strong>¥${fmtPrice(it.last_price, etf)}</strong><div class="small ${pctClass(it.last_pct)}">${fmtPct(it.last_pct)}</div></td>
          <td class="num small col-nowrap"><strong>¥${Number(it.lot_cost || 0).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}</strong><div class="muted">${escapeHtml(lotTxt)}</div></td>
          <td class="reason-wrap"><strong>${escapeHtml(summary)}</strong><div class="small muted">${escapeHtml(dc?.blocked_reason || "")}</div><small>${it.next_at?"可再次检查 "+escapeHtml(it.next_at):"下次交易时段待核"}</small>${oppHtml}${detail}</td>
          <td class="center action-cell">
            <button class="btn btn-secondary btn-sm btn-rec-plan" data-code="${escapeHtml(it.code)}">核对计划</button>
            <button class="btn btn-secondary btn-sm btn-rec-view" data-code="${escapeHtml(it.code)}">看图</button>
            ${current ? `<button class="btn btn-ghost btn-sm btn-rec-track" data-idx="${idx}">跟踪</button>` : ""}
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".btn-rec-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
  tbody.querySelectorAll(".btn-rec-plan").forEach(b => b.onclick = () => openPlan(b.dataset.code));
  tbody.querySelectorAll(".btn-rec-track").forEach((b) => {
    b.addEventListener("click", () => {
      const it = items[Number(b.dataset.idx)];
      trackRecommendation({
        code: it.code, name: it.name, is_etf: it.is_etf,
        style: d.style_label, source: `${check.label} · ${dc?.allow_new_buy ? "获分配" : "观察"}`,
        entry_price: it.last_price, stop_loss: it.stop_loss, target_price: it.target_price,
        reason: (it.reasons || []).join("；"), news_summary: it.news_summary || "",
      });
    });
  });
}

function renderCompactAiPickBox(res) {
  const box = $("aiPickBox");
  if (!box) return;
  box.classList.remove("hidden");
  if (!res || !res.ok) {
    box.innerHTML = `❌ ${escapeHtml((res && res.error) || "调用失败")}`;
    return;
  }
  const picks = res.origin === "quant" ? res.quant_items || [] : res.picked_items || [];
  const excluded = res.excluded_items || [];
  const ps = res.parse_status || (picks.length ? "text_verified" : "unverified");
  const statusTag = ps === "quant_fallback" ? "量化回退 · 不计入模型表现" : ps === "observe" ? "仅供观察" : ps === "structured_ok"
    ? '<span class="tag pill-buy">✅ JSON合同校验通过·已归档</span>'
    : (ps === "abstain" ? '<span class="tag tag-neutral">⚪ AI 明确弃权/空仓·已归档</span>'
    : (ps === "unverified" ? '<span class="tag pill-forbid">⚠️ 无法确认（未记入AI入选历史）</span>'
    : '<span class="tag pill-buy">✅ 文本子句校验·已归档</span>'));
  const chipsHtml = picks.length
    ? picks.map((p) => {
        const etf = Boolean(p.is_etf);
        return `
          <div class="ai-pick-chip">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <strong>${escapeHtml(p.name)} (${escapeHtml(p.code)})</strong>
              <span class="small muted">止 ¥${fmtPrice(p.stop_loss, etf)}</span>
            </div>
            <div class="muted small mt-4">${escapeHtml(p.reason || "")}</div>
            <div class="small">核验时允许 ${p.decision_contract?.allowed_qty || 0} 股 · ${escapeHtml(p.decision_contract?.blocked_reason || "登记前需再次核对")}</div>
          </div>
        `;
      }).join("")
    : `<div class="muted small">${ps === "abstain" ? "本轮模型判定无合格标的，建议空仓观望。" : "未能解析出明确的入选标的，仅展示模型原文供核对。"}</div>`;
  const exclHtml = excluded.length
    ? `<div class="small muted mt-4">明确排除：${excluded.map((e) => `${escapeHtml(e.name || e.code)}(${escapeHtml(e.code)})`).join("、")}</div>`
    : "";
  box.innerHTML = `
    <div class="ai-pick-head">
      <div><strong>${res.origin === "quant" ? "量化候选" : "模型复核 · " + escapeHtml(res.model_alias || res.model || "")}</strong> ${statusTag}</div>
      <button class="btn btn-ghost btn-sm" id="btnCloseAiPickBanner">收起 ✕</button>
    </div>
    <div class="ai-pick-chips">${chipsHtml}</div>
    ${exclHtml}
    <details class="tech-details" style="margin-top:8px" ${ps === "unverified" ? "open" : ""}>
      <summary>展开 AI 详细结论原文（与量化规则独立展示）</summary>
      <div class="ai-pick-full">${escapeHtml(res.content || "")}</div>
    </details>
  `;
  const cb = $("btnCloseAiPickBanner");
  if (cb) cb.addEventListener("click", () => box.classList.add("hidden"));
}

async function loadAiPickHistory() {
  loadJournal();
  const el = $("aiHistoryList");
  if (!el) return;
  try {
    const res = await apiGet("/api/llm/picks/history");
    const rows = res.items || [];
    $("modelStats").textContent = (res.models || []).map(m =>
      `${m.model} · 入选 ${m.picked} · 可估 ${m.valued} · 弃权 ${m.abstain} · 5 日到期上涨 ${m.day5_count ? m.day5_up+"/"+m.day5_count : "未知"} · 未到期 ${m.pending} · 到期缺数 ${m.missing} · 当前上涨占比 ${m.positive_pct == null ? "未知" : m.positive_pct+"%"}`).join(" ｜ ");
    if (!rows.length) {
      el.innerHTML = '<div class="muted small center pad-lg">还没有 AI 精选记录。点击上方「🤖 AI 精选并记录」即可归档每天选出的标的！</div>';
      return;
    }
    el.innerHTML = rows.map((r) => {
      const pills = (r.picks || []).map((p) => {
        const hasCur = p.current_price != null && Number(p.current_price) > 0 && p.change_pct != null;
        const curTxt = hasCur ? `¥${fmtPrice(p.current_price, p.is_etf)}` : "现价未知";
        const chgHtml = hasCur
          ? `<strong class="${pctClass(Number(p.change_pct))}">${fmtPct(Number(p.change_pct))}</strong>`
          : `<span class="muted small">--</span>`;
        return `
          <div class="ai-hist-pill">
            <strong>${escapeHtml(p.name)}</strong>
            <span class="muted small">${escapeHtml(p.code)}</span>
            <span class="small">¥${fmtPrice(p.entry_price, p.is_etf)} → ${curTxt}</span>
            ${chgHtml}${p.day5?.end ? `<span class="small">第 5 日 ${escapeHtml(p.day5.end)} · ${p.day5.state === "pending" ? "未到期" : p.day5.state === "valued" ? fmtPct(p.day5.change_pct) : "缺报价"}</span>` : ""}<span class="muted small">${escapeHtml(p.market_time || "无有效时点")} · ${escapeHtml(p.quote_freshness?.label || "未知")}</span>
          </div>
        `;
      }).join("");
      return `
        <div class="ai-hist-card">
          <div class="ai-hist-head">
            <div>
              <strong>📅 ${escapeHtml(r.pick_date)}</strong>
              <span class="tag tag-neutral">${escapeHtml(r.style_label || r.style)}</span>
              <span class="tag tag-etf">${escapeHtml(r.audit?.origin === "quant" ? "量化回退" : r.audit?.origin === "model" ? r.model_alias || r.model_name || "模型" : "来源未记录")}</span>
              <span class="muted small">预算 ¥${Number(r.budget_yuan || 0).toLocaleString("zh-CN")} · ${escapeHtml(String(r.created_at || "").slice(11, 16))}</span>
            </div>
            <button class="btn btn-ghost btn-sm btn-del-ai-hist" data-id="${r.id}">删</button>
          </div>
          <div class="ai-hist-picks">${pills || '<span class="muted small">空仓观望 / 未提取到代码</span>'}</div>
          <details class="tech-details" style="margin-top:6px">
            <summary>模型原文与候选证据</summary>
            <div class="small muted">${escapeHtml(r.audit?.as_of || "时间未知")} · ${escapeHtml(r.audit?.snapshot_id || "无批次")}</div>
            ${(r.audit?.candidates || []).map(c => `<div class="small">${escapeHtml(c.名称)} · 当时允许 ${Number(c.允许股数 || 0)} 股 · ${escapeHtml(c.理由 || "")} · ${escapeHtml(c.evidence_id)}</div>`).join("")}
            <div class="ai-pick-full">${escapeHtml(r.content || "")}</div>
          </details>
        </div>
      `;
    }).join("");
    el.querySelectorAll(".btn-del-ai-hist").forEach((b) => b.addEventListener("click", async () => {
      const r = await apiDelete(`/api/llm/picks/history/${b.dataset.id}`);
      if (r.ok) { showToast("已删除该条记录", "ok"); loadAiPickHistory(); }
    }));
  } catch (err) {
    el.innerHTML = `<div class="muted small center">加载失败：${escapeHtml(err.message)}</div>`;
  }
}

/* ---------- ② 我买了怎么管：实盘总资产趋势图 + 统一持仓加减仓教练 ---------- */
let equityChartInstance = null;

function renderRealAssetDashboard(summary, curve) {
  if (!summary) return;
  const totalEl = $("raTotalAssets");
  if (!totalEl) return;
  const isInc = Boolean(summary.valuation_incomplete || summary.total_assets == null);
  totalEl.textContent = isInc ? "估值未知" : `¥${Number(summary.total_assets || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  $("raRegimeHint").textContent = isInc
    ? `有 ${summary.failed_holdings || 0} 只持仓行情缺失（保留上次有效快照）`
    : ((summary.market_regime && summary.market_regime.label) ? `大盘：${summary.market_regime.label}（上限 ${summary.market_regime.max_pos_pct}%）` : "含可用现金 + 实盘持仓市值");
  const pnlEl = $("raTotalPnl");
  pnlEl.textContent = isInc ? "--" : fmtSignedMoney(summary.total_pnl || 0);
  pnlEl.className = "kpi-val " + (isInc ? "" : pctClass(summary.total_pnl || 0));
  $("raTotalPnlPct").textContent = isInc ? "收益率：未知" : `收益率：${fmtPct(summary.total_pnl_pct || 0)}`;
  $("raHoldingsMv").textContent = isInc ? "估值未知" : `¥${Number(summary.holdings_mv || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  $("raPosRatio").textContent = isInc ? "当前仓位：未知" : `当前仓位：${Number(summary.position_ratio || 0).toFixed(1)}%`;
  $("raCash").textContent = `¥${Number(summary.cash || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  $("raDeposited").textContent = `¥${Number(summary.deposited_capital || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  const adv = summary.asset_trend_advice || {};
  const advEl = $("realAssetAdvice");
  if (advEl) {
    const advTxt = typeof adv === "string" ? adv : `${adv.title || ""}${adv.detail ? " — " + adv.detail : ""}`;
    advEl.className = `ra-advice-bar mt-8 level-${escapeHtml((typeof adv === "object" && adv.level) || (isInc ? "warn" : "neutral"))}`;
    advEl.innerHTML = `<strong>${escapeHtml(advTxt)}</strong>`;
  }

  const snapBody = $("raSnapshotsBody");
  const rows = curve || [];
  if (snapBody) {
    snapBody.innerHTML = rows.length
      ? [...rows].reverse().map((r) => `
          <tr>
            <td class="small col-nowrap">${escapeHtml(r.snap_date)}</td>
            <td class="num">¥${Number(r.deposited_capital).toFixed(2)}</td>
            <td class="num">¥${Number(r.cash).toFixed(2)}</td>
            <td class="num">¥${Number(r.holdings_mv).toFixed(2)}</td>
            <td class="num"><strong>¥${Number(r.total_assets).toFixed(2)}</strong></td>
            <td class="num ${pctClass(r.total_pnl)}">${fmtSignedMoney(r.total_pnl)} (${fmtPct(r.total_pnl_pct)})</td>
            <td class="num">${Number(r.position_ratio).toFixed(1)}%</td>
          </tr>
        `).join("")
      : '<tr><td colspan="7" class="center muted">暂无历史快照</td></tr>';
  }

  // 渲染 TradingView Lightweight Charts 浮动总资产趋势图
  const chartBox = $("equityTrendChart");
  const noteEl = $("raChartNote");
  if (!chartBox || typeof LightweightCharts === "undefined") return;
  if (equityChartInstance) {
    try { equityChartInstance.remove(); } catch (e) { /* ignore */ }
    equityChartInstance = null;
  }
  chartBox.innerHTML = "";
  if (!rows.length) {
    if (noteEl) noteEl.textContent = "暂无记录";
    return;
  }

  if (rows.length < 2) {
    noteEl.textContent = "仅有一天快照，记录满两天后展示趋势";
    return;
  }
  const pts = rows.map(r => ({time:r.snap_date,total:Number(r.total_assets),base:Number(r.deposited_capital)}));
  noteEl.textContent = `已记录 ${rows.length} 天`;

  const ch = LightweightCharts.createChart(chartBox, {
    autoSize: true,
    height: 220,
    layout: { attributionLogo:false, background: { type: "solid", color: "#ffffff" }, textColor: "#334155" },
    grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
    rightPriceScale: { borderColor: "#e2e8f0" },
    timeScale: { borderColor: "#e2e8f0" },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });
  const isUp = pts[pts.length - 1].total >= pts[pts.length - 1].base;
  const area = ch.addAreaSeries({
    lineColor: isUp ? "#dc2626" : "#16a34a",
    topColor: isUp ? "rgba(220,38,38,0.18)" : "rgba(22,163,74,0.18)",
    bottomColor: isUp ? "rgba(220,38,38,0.01)" : "rgba(22,163,74,0.01)",
    lineWidth: 2,
    priceFormat: { type: "price", precision: 2, minMove: 0.01 },
  });
  area.setData(pts.map((p) => ({ time: p.time, value: p.total })));
  const baseLine = ch.addLineSeries({
    color: "#94a3b8",
    lineWidth: 1.5,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    priceLineVisible: false,
    lastValueVisible: false,
  });
  baseLine.setData(pts.map((p) => ({ time: p.time, value: p.base })));
  ch.timeScale().fitContent();
  equityChartInstance = ch;
}

let holdingsRevision = 0;
async function loadHoldingsCoach() {
  const revision = ++holdingsRevision;
  const grid = $("holdingCoachCards");
  const logsBody = $("holdingLogsBody");
  if (!grid) return;
  grid.textContent = "正在核验持仓行情…";
  try {
    const res = await apiGet("/api/holdings");
    if (revision !== holdingsRevision) return;
    state.realAccount = res.real_account || null;
    const summary = {...res.real_summary, cash:res.real_account.cash, deposited_capital:res.real_account.deposited_capital};
    if (summary.valuation_incomplete) summary.asset_trend_advice = "持仓价格缺失。现金来自当前账本，历史快照保留至上次有效估值。";
    renderRealAssetDashboard(summary, res.equity_curve);
    $("deskCash").textContent = fmtMoney(summary.cash);
    $("deskValue").textContent = summary.valuation_incomplete ? "估值未知" : fmtMoney(summary.holdings_mv);
    $("deskRatio").textContent = summary.valuation_incomplete ? "--" : summary.position_ratio + "%";
    const items = res.items || [];
    if (!items.length) {
      grid.innerHTML = '<div class="card pad-card muted center" style="grid-column:1/-1">还没有持仓。已有成交时，点右上角「登记成交」同步本地账本。</div>';
    } else {
      grid.innerHTML = items.map((h) => {
        const c = h.coach || {};
        const etf = Boolean(h.is_etf);
        const isUser = h.source_kind === "user" && h.account_type !== "paper";
        const srcTag = isUser ? '<span class="tag tag-stock">实盘自记</span>' : '<span class="tag tag-etf">模拟盘</span>';
        const userBtns = isUser
          ? `
            <button class="btn btn-secondary btn-sm btn-hc-trade" data-act="ADD" data-id="${h.id}" data-code="${escapeHtml(h.code)}" data-name="${escapeHtml(h.name)}" data-price="${c.last_price}">登记加仓</button>
            <button class="btn btn-secondary btn-sm btn-hc-trade" data-act="TRIM" data-id="${h.id}" data-code="${escapeHtml(h.code)}" data-name="${escapeHtml(h.name)}" data-price="${c.last_price}" data-qty="${Math.min(h.available_qty ?? h.qty,Math.max(100, Math.floor(h.qty / 200) * 100))}">登记减仓</button>
            <button class="btn btn-profit btn-sm btn-hc-trade" data-act="SELL" data-id="${h.id}" data-code="${escapeHtml(h.code)}" data-name="${escapeHtml(h.name)}" data-price="${c.last_price}" data-qty="${h.qty}">登记清仓</button>
            ${h.quote_freshness?.state === "live" ? `<button class="btn btn-ghost btn-sm btn-hc-be" data-id="${h.id}">调整保本价</button>` : ""}
            <button class="btn btn-ai btn-sm btn-hc-ai" data-id="${h.id}">🤖 AI诊断</button>
            <button class="btn btn-ghost btn-sm btn-hc-log">查流水</button>
          `
          : `
            <button class="btn btn-ai btn-sm btn-hc-ai" data-code="${escapeHtml(h.code)}">🤖 AI诊断</button>
            <button class="btn btn-secondary btn-sm btn-hc-view" data-code="${escapeHtml(h.code)}">去模拟盘操作</button>
          `;
        return `
          <div data-book="${isUser ? 'real' : 'paper'}" class="card coach-card act-${escapeHtml(c.coach_action || "HOLD")}">
            <div class="coach-top">
              <div>
                <span class="coach-title">${escapeHtml(h.name)}</span>
                <span class="muted small">${escapeHtml(h.code)}</span> ${srcTag} ${qfBadgeHtml(h.quote_freshness)}
              </div>
              <span class="coach-badge-big ${escapeHtml(c.coach_pill || "pill-wait")}">${escapeHtml(c.coach_badge || "🟡 安心持有")}</span>
            </div>
            <div class="coach-metrics">
              <div><div class="lbl">持仓 / 隔日可卖</div><div class="val">${h.qty} / ${h.available_qty ?? h.avail_qty ?? "--"} 股</div></div>
              <div><div class="lbl">成本 → 现价</div><div class="val">¥${fmtPrice(h.avg_cost, etf)} → ${c.last_price == null ? "未知" : "¥" + fmtPrice(c.last_price, etf)}</div></div>
              <div><div class="lbl">净盈亏（含费）</div><div class="val ${c.net_pnl == null ? "muted" : pctClass(c.net_pnl)}">${c.net_pnl == null ? "未知" : `${fmtSignedMoney(c.net_pnl)} (${fmtPct(c.net_pnl_pct)})`}</div></div>
              <div><div class="lbl">止损 / 保本 / 峰值</div><div class="val">¥${fmtPrice(c.stop_loss, etf)} / ¥${fmtPrice(c.breakeven_price, etf)} / ${h.peak_price ? "¥" + fmtPrice(h.peak_price, etf) : "--"}</div></div>
            </div>
            <div class="coach-advice"><strong>${escapeHtml(c.coach_headline || "")}</strong><div class="muted small mt-4">${escapeHtml(c.coach_detail || "")}</div></div>
            ${c.fee_warning ? `<div class="fee-warn-bar">${escapeHtml(c.fee_warning)}</div>` : ""}
            <div class="coach-actions">
              ${userBtns}
              <button class="btn btn-ghost btn-sm btn-hc-view" data-code="${escapeHtml(h.code)}">看图</button>
            </div>
            <div class="coach-ai-out hidden" id="coachAiOut-${h.id || h.code}"></div>
          </div>
        `;
      }).join("");

      filterHoldings();
      grid.querySelectorAll(".btn-hc-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
      grid.querySelectorAll(".btn-hc-trade").forEach((b) => b.addEventListener("click", () => {
        openHoldingModal(b.dataset.act, { id: Number(b.dataset.id), code: b.dataset.code, name: b.dataset.name, price: Number(b.dataset.price), qty: Number(b.dataset.qty || 100) });
      }));
      grid.querySelectorAll(".btn-hc-be").forEach((b) => b.addEventListener("click", async () => {
        const r = await apiPost(`/api/holdings/${b.dataset.id}/breakeven`, {});
        showToast(r.ok ? r.message : (r.error || "操作失败"), r.ok ? "ok" : "error");
        if (r.ok) loadHoldingsCoach();
      }));
      grid.querySelectorAll(".btn-hc-log").forEach(b => b.onclick = () => switchTab("review", "ledger"));
      grid.querySelectorAll(".btn-hc-ai").forEach((b) => b.addEventListener("click", async () => {
        const key = b.dataset.id || b.dataset.code;
        const out = $(`coachAiOut-${key}`);
        if (out) { out.classList.remove("hidden"); out.textContent = "🤖 AI 正在诊断此持仓该加、该减还是该卖…"; }
        const r = await apiPost("/api/llm/holding-coach", {
          holding_id: b.dataset.id ? Number(b.dataset.id) : null,
          code: b.dataset.code || "",
          model_id: getSelectedModelId("quickModelPick"),
        });
        if (out) {
          if (r.ok) out.textContent = r.content;
          else { out.textContent = "❌ " + (r.error || "调用失败"); if (r.need_config) openConfigCenter("llm"); }
        }
      }));
    }

    if (logsBody) {
      const logs = res.logs || [];
      logsBody.innerHTML = logs.length
        ? logs.map((l) => {
            const actMap = { BUY: ["买入", "pill-buy"], ADD: ["加仓", "pill-add"], TRIM: ["减仓", "pill-sell"], SELL: ["卖出", "pill-forbid"] };
            const [lbl, cls] = actMap[l.action] || [l.action, "tag-neutral"];
            return `<tr><td class="small">${escapeHtml(l.created_at)}</td><td><strong>${escapeHtml(l.name)}</strong> ${escapeHtml(l.code)}</td><td><span class="pill ${cls}">${lbl}</span></td><td class="num">${l.qty}</td><td class="num">¥${Number(l.price).toFixed(3)}</td><td class="num">¥${Number(l.fee || 0).toFixed(2)}</td><td class="num">${l.net_pnl == null ? "--" : `<span class="${pctClass(l.net_pnl)}">${fmtSignedMoney(l.net_pnl)}</span>`}</td><td class="small">${escapeHtml(l.reason || "")}</td></tr>`;
          }).join("")
        : '<tr><td colspan="8" class="center muted pad-lg">暂无实盘操作记录。</td></tr>';
    }
  } catch (err) {
    if (revision !== holdingsRevision) return;
    grid.innerHTML = `<div class="card pad-card price-up center">加载失败：${escapeHtml(err.message)}</div>`;
  }
}

function openHoldingModal(action = "BUY", preset = {}) {
  clearTimeout(expiryTimers.get("register"));
  $("holdingModal").dataset.deviation = preset.deviation?.id || "";
  const linked = preset.plan;
  $("holdingModal").dataset.plan = linked?.id || "";
  $("holdingModal").dataset.request = crypto.randomUUID();
  $("holdingModal").approval = linked?.creation_snapshot;
  $("hmDeviationWrap").classList.toggle("hidden", !!linked || action !== "BUY");
  $("hmDeviation").checked = false;
  $("hmTime").value = "";
  $("hmFee").value = "";
  $("hmContext").textContent = linked
    ? `计划 #${linked.id} · 本次最多 ${preset.qty} 股，含费不超过 ${fmtMoney(linked.decision_contract.max_amount_yuan)}。仅登记已成交部分。`
    : "独立登记 · 请按实际成交填写，不会发送委托。";
  $("btnSubmitHolding").disabled = false;
  $("hmAction").value = action;
  $("hmId").value = preset.id || "";
  $("hmCode").value = preset.code || "";
  $("hmName").value = preset.name || "";
  $("hmQty").value = preset.qty || 100;
  $("hmPrice").value = preset.price || "";
  $("hmStopLoss").value = preset.stop_loss || "";
  $("hmNote").value = "";
  const today = new Date().toLocaleDateString("sv-SE",{timeZone:"Asia/Shanghai"});
  if ($("hmDate")) $("hmDate").value = today;

  const titles = { BUY: "➕ 记一笔买入（实盘自记）", ADD: "➕ 记一笔顺势加仓", TRIM: "➖ 记一笔减仓", SELL: "💰 记一笔卖出清仓" };
  $("holdingModalTitle").textContent = titles[action] || "记一笔持仓";
  $("hmStopWrap").classList.toggle("hidden", action !== "BUY");
  if (linked) $("hmDate").value = linked.plan_date;
  $("hmDate").readOnly = !!linked;
  $("hmCode").readOnly = action !== "BUY" || !!linked;
  $("hmName").readOnly = $("hmStopLoss").readOnly = !!linked;
  $("holdingModal").classList.remove("hidden");
}

function renderBacktest(bt) {
  $("btSourcePill").textContent = bt.source_label || "";
  $("btTrades").textContent = `${bt.trade_count} 笔`;
  $("btSample").textContent = `抽样 ${bt.sample_count} 只代表标的`;
  $("btWinRate").textContent = bt.trade_count ? `${bt.win_rate.toFixed(1)}%` : "--";
  $("btAvgRet").textContent = bt.trade_count ? fmtPct(bt.avg_return_pct) : "--";
  $("btAvgRet").className = "kpi-val " + pctClass(bt.avg_return_pct);
  $("btTotalRet").textContent = `${fmtPct(bt.total_return_pct)} / ${fmtPct(bt.hs300_return_pct)}`;
  $("btExcess").textContent = `超额收益：${fmtPct(bt.excess_return_pct)}`;
  $("btMaxDD").textContent = `-${Number(bt.max_drawdown_pct || 0).toFixed(2)}%`;

  const tbody = $("btTradesBody");
  const trades = bt.recent_trades || [];
  tbody.innerHTML = trades.length
    ? trades.map((t) => `
        <tr>
          <td><strong>${escapeHtml(t.name)}</strong> <span class="muted small">${escapeHtml(t.code)}</span></td>
          <td class="small">${escapeHtml(t.entry_date)}</td>
          <td class="small">${escapeHtml(t.exit_date)}</td>
          <td class="num small">${fmtPrice(t.entry_price, t.is_etf)} → ${fmtPrice(t.exit_price, t.is_etf)}</td>
          <td class="num ${pctClass(t.net_return_pct)}"><strong>${fmtPct(t.net_return_pct)}</strong></td>
          <td class="small">${escapeHtml(t.exit_reason)}</td>
        </tr>
      `).join("")
    : '<tr><td colspan="6" class="center muted">该周期内暂无符合入场条件的回测成交。</td></tr>';
}

async function loadTrackedRecommendations() {
  try {
    const res = await apiGet("/api/recommend/tracked");
    const d = res.data || {};
    const sum = d.summary || {};
    $("trackedMeta").textContent = "按跟踪时价格与当前报价估算，假设每笔 1 万元并扣除费用。持有期不同，仅代表手动记录。";
    const srcParts = Object.entries(sum.by_source || {}).map(([k, v]) => `${k}：${v.count}笔 / 正收益 ${v.win_rate}% / 均 ${fmtPct(v.avg_return_pct)}`);
    $("trackedSummaryBar").innerHTML = sum.total && !sum.valued_count ? "暂无可估值样本" : sum.total
      ? `<strong>跟踪 ${sum.total} 条 · 可估值 ${sum.valued_count} 条</strong> ｜ 当前净收益为正占比 <strong>${sum.win_rate == null ? "--" : sum.win_rate + "%"}</strong> ｜ 平均净收益 <strong class="${pctClass(sum.avg_net_return_pct)}">${fmtPct(sum.avg_net_return_pct)}</strong> ｜ 对比沪深300 <strong class="${pctClass(sum.avg_excess_pct)}">${fmtPct(sum.avg_excess_pct)}</strong>${srcParts.length ? ` ｜ ${escapeHtml(srcParts.join("；"))}` : ""}`
      : "暂无记录。在策略选股点击「跟踪」，可分组回看不同偏好的表现。";

    const tbody = $("trackedBody");
    const items = d.items || [];
    tbody.innerHTML = items.length
      ? items.map((r) => `
          <tr>
            <td class="small">${escapeHtml(r.trade_date)}</td>
            <td><strong>${escapeHtml(r.name)}</strong> <span class="muted small">${escapeHtml(r.code)}</span></td>
            <td class="small">${escapeHtml(r.source)} · ${escapeHtml(r.style)}</td>
            <td class="num small">${fmtPrice(r.entry_price, r.is_etf)} → <strong>${fmtPrice(r.current_price, r.is_etf)}</strong></td>
            <td class="num ${pctClass(r.net_return_pct)}"><strong>${fmtPct(r.net_return_pct)}</strong></td>
            <td class="num ${pctClass(r.excess_pct)}">${fmtPct(r.excess_pct)}</td>
            <td><span class="tag tag-neutral">${escapeHtml(r.status_label)}</span></td>
            <td class="reason-wrap">${escapeHtml(r.reason)}</td>
            <td class="center action-cell">
              <button class="btn btn-secondary btn-sm btn-trk-view" data-code="${escapeHtml(r.code)}">看盘</button>
              <button class="btn btn-ghost btn-sm btn-trk-del" data-id="${r.id}">删</button>
            </td>
          </tr>
        `).join("")
      : '<tr><td colspan="9" class="center muted pad-lg">还没有加入跟踪的推荐票。</td></tr>';

    tbody.querySelectorAll(".btn-trk-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
    tbody.querySelectorAll(".btn-trk-del").forEach((b) => b.addEventListener("click", async () => {
      await apiDelete(`/api/recommend/track/${b.dataset.id}`);
      loadTrackedRecommendations();
    }));
  } catch (err) {
    showToast("加载跟踪台账失败：" + err.message, "error");
  }
}

/* ---------- Tab 4: 休市复盘与新闻拆解 ---------- */
async function loadDailyReview(forceRefresh = false) {
  try {
    const res = await apiGet(`/api/review/daily${forceRefresh ? "?refresh=1" : ""}`);
    renderDailyReview(res.data);
  } catch (err) {
    showToast("加载休市复盘失败：" + err.message, "error");
  }
}

function renderDailyReview(d) {
  const ov = d.overview || {};
  if ($("reviewSourcePill") && ov.source_label) {
    $("reviewSourcePill").textContent = "来源：" + ov.source_label;
  }
  $("indicesGrid").innerHTML = (ov.indices || []).map((idx) => `
    <div class="card index-card">
      <div class="index-name">${escapeHtml(idx.name)} (${escapeHtml(idx.code)})</div>
      <div class="index-val ${pctClass(idx.pct)}">${Number(idx.price || 0).toFixed(2)}</div>
      <div class="index-pct ${pctClass(idx.pct)}">${fmtPct(idx.pct)} (${idx.chg >= 0 ? "+" : ""}${Number(idx.chg || 0).toFixed(2)})</div>
    </div>
  `).join("");

  const br = ov.breadth || {};
  const breadthOk = br.breadth_available !== false && br.temp_score !== null && br.temp_score !== undefined;
  const score = breadthOk ? Number(br.temp_score) : 0;
  $("tempLabel").textContent = br.temp_label || (breadthOk ? "--" : "⚠️ 广度暂不可用");
  $("tempLabel").className = "pill " + (!breadthOk ? "pill-wait" : score >= 68 ? "pill-forbid" : score >= 45 ? "pill-wait" : "pill-buy");
  $("tempScoreText").textContent = breadthOk ? `（${score} / 100 分）` : "";
  $("breadthCounts").innerHTML = breadthOk
    ? `上涨 <strong class="price-up">${br.up || 0}</strong> 家 ｜ 平盘 ${br.flat || 0} ｜ 下跌 <strong class="price-down">${br.down || 0}</strong> 家`
    : `<span class="muted">涨跌家数暂不可用（东财广度接口异常，不作冰点判断）</span>`;
  $("tempBarFill").style.width = breadthOk ? `${Math.max(4, Math.min(100, score))}%` : "0%";
  $("tempTip").textContent = br.temp_tip || "";

  const renderSectors = (id, arr) => {
    $(id).innerHTML = (arr && arr.length)
      ? arr.map((s) => `<tr><td><strong>${escapeHtml(s.name)}</strong></td><td class="num ${pctClass(s.pct)}">${fmtPct(s.pct)}</td><td class="small">${escapeHtml(s.leader_name)} <span class="muted">${escapeHtml(s.leader_code)}</span></td></tr>`).join("")
      : '<tr><td colspan="3" class="center muted">暂无数据</td></tr>';
  };
  renderSectors("topSectorsBody", ov.top_sectors);
  renderSectors("worstSectorsBody", ov.worst_sectors);

  const lists = d.lists || {};
  const renderRevItems = (id, arr, emptyTxt) => {
    const el = $(id);
    el.innerHTML = (arr && arr.length)
      ? arr.map((it) => `<div class="rev-item" data-code="${escapeHtml(it.code)}"><div><strong>${escapeHtml(it.name)}</strong> <span class="muted small">${escapeHtml(it.code)}</span> <span class="${pctClass(it.last_pct)} small">${fmtPct(it.last_pct)}</span></div><div class="muted small">${escapeHtml(it.headline)}</div></div>`).join("")
      : `<div class="muted small">${emptyTxt}</div>`;
    el.querySelectorAll(".rev-item").forEach((r) => r.addEventListener("click", () => { state.currentCode = r.dataset.code; switchTab("chart"); }));
  };
  renderRevItems("revFocusBuy", lists.focus_buy, "今天没有完全过 3 关的绿灯票，明天继续耐心等。");
  renderRevItems("revForbid", lists.forbid_list, "暂无触发红灯禁入的标的。");

  const rf = d.review_funnel;
  if (rf && $("rfSignals")) {
    $("rfSignals").textContent = String(rf.signal_count ?? 0);
    $("rfDelivered").textContent = String(rf.alerts_delivered ?? 0);
    $("rfPlans").textContent = String(rf.manual_plans_count ?? 0);
    $("rfTrades").textContent = String(rf.actual_logged_trades ?? 0);
    $("rfErrRate").textContent = `${Number(rf.quote_missing_rate_pct ?? 0).toFixed(1)}%`;
  }
  const holds = lists.holding_alerts || [];
  $("revHoldings").innerHTML = holds.length
    ? holds.map((h) => `<div class="rev-item" data-code="${escapeHtml(h.code)}"><div><strong>${escapeHtml(h.name)}</strong> <span class="small ${pctClass(h.net_pnl)}">${fmtSignedMoney(h.net_pnl)} (${fmtPct(h.net_pnl_pct)})</span></div><div class="muted small">${escapeHtml(h.tip)}</div></div>`).join("")
    : '<div class="muted small">当前没有模拟持仓。</div>';
  $("revHoldings").querySelectorAll(".rev-item").forEach((r) => r.addEventListener("click", () => { state.currentCode = r.dataset.code; switchTab("chart"); }));

  const dt = d.diary_today || {};
  $("diaryDateTag").textContent = d.review_date || "--";
  $("diaryNoChase").checked = Boolean(dt.no_chase);
  $("diaryNoDip").checked = Boolean(dt.no_dip);
  $("diaryFocus").value = dt.focus_codes || "";
  $("diaryNote").value = dt.note || "";
  renderDiaryHistory(d.diary_history || []);

  state.marketNews = d.news || [];
  renderMarketNews();
}

function renderDiaryHistory(history) {
  $("diaryHistory").innerHTML = history.length
    ? history.map((r) => `<div class="diary-row"><div><strong>${escapeHtml(r.review_date)}</strong> · 不追高 ${r.no_chase ? "✅" : "❌"} · 不抄底 ${r.no_dip ? "✅" : "❌"}</div>${r.focus_codes ? `<div class="small">明日重点：${escapeHtml(r.focus_codes)}</div>` : ""}${r.note ? `<div class="muted small">${escapeHtml(r.note)}</div>` : ""}</div>`).join("")
    : '<div class="muted small">还没有保存过复盘日记。</div>';
}

function renderMarketNews() {
  const el = $("marketNewsList");
  const filter = state.newsFilter;
  const rows = state.marketNews.filter((n) => {
    if (filter === "all") return true;
    if (filter === "has_impact") return (n.impacts || []).length > 0;
    return n.sentiment === filter;
  });
  if (!rows.length) {
    el.innerHTML = '<div class="muted small">该筛选下暂无快讯。</div>';
    return;
  }
  el.innerHTML = rows
    .map((n, idx) => {
      const impHtml = (n.impacts || []).map((imp) => {
        const dirCls = imp.direction === "利好" ? "pill-buy" : imp.direction === "利空" ? "pill-forbid" : "tag-neutral";
        const candsHtml = (imp.candidates || []).map((c) => `
          <span class="cand-chip">
            <strong>${escapeHtml(c.name)}</strong><span class="muted">${escapeHtml(c.code)}</span>
            <button class="btn-news-view" data-code="${escapeHtml(c.code)}" title="看盘">看</button>
            <button class="btn-news-track" data-code="${escapeHtml(c.code)}" data-name="${escapeHtml(c.name)}" data-etf="${c.is_etf ? 1 : 0}" data-sector="${escapeHtml(imp.sector)}" data-why="${escapeHtml(imp.why)}" data-title="${escapeHtml(n.title)}" title="加入推荐跟踪">跟踪</button>
          </span>
        `).join("");
        return `
          <div class="news-impact-box">
            <div class="impact-line"><span class="tag ${dirCls}">${escapeHtml(imp.direction)} · ${escapeHtml(imp.sector)}</span><span class="muted">${escapeHtml(imp.why)}</span></div>
            <div class="impact-cands">${candsHtml}</div>
          </div>
        `;
      }).join("");
      return `
        <div class="fastnews-item ${n.sentiment}">
          <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
            <div class="fastnews-title">${escapeHtml(n.title)}</div>
            <button class="btn btn-ai btn-sm btn-ai-news" data-idx="${idx}" style="padding:2px 8px;font-size:11px">🤖 深挖</button>
          </div>
          <div class="fastnews-summary">${escapeHtml(n.summary)}</div>
          <div class="news-meta">
            <span class="sent-tag sent-${n.sentiment}">${escapeHtml(n.sentiment_label)}</span>
            ${(n.topics || []).map((t) => `<span class="tag tag-neutral">${escapeHtml(t)}</span>`).join("")}
            <span>${escapeHtml((n.time || "").slice(5, 16))}</span>
            <span class="muted">东方财富7×24电报</span>
          </div>
          ${impHtml}
        </div>
      `;
    })
    .join("");

  el.querySelectorAll(".btn-news-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
  el.querySelectorAll(".btn-news-track").forEach((b) => b.addEventListener("click", () => {
    trackRecommendation({
      code: b.dataset.code, name: b.dataset.name, is_etf: b.dataset.etf === "1",
      style: "news", source: "news_fast",
      reason: `快讯${b.dataset.sector}：${b.dataset.why}`, news_summary: b.dataset.title,
    });
  }));
  el.querySelectorAll(".btn-ai-news").forEach((b) => b.addEventListener("click", async () => {
    const n = rows[Number(b.dataset.idx)];
    $("aiNewsTitle").textContent = n.title;
    $("aiNewsBody").textContent = "🤖 正在请大模型拆解产业链与关联标的，请稍候…";
    $("aiNewsModal").classList.remove("hidden");
    const res = await apiPost("/api/llm/analyze-news", { title: n.title, summary: n.summary });
    if (res.ok) {
      $("aiNewsBody").textContent = res.content;
    } else {
      $("aiNewsBody").textContent = "❌ " + (res.error || "调用失败");
      if (res.need_config) showToast("请先点击右上角「⚙ AI配置」填入 API Key", "error");
    }
  }));
}

async function loadOperationPlans() {
  const tbody = $("plansBody");
  if (!tbody) return;
  try {
    const revision = ++state.planListRev;
    tbody.textContent = "正在核验计划…";
    const res = await apiGet("/api/plans");
    if (revision !== state.planListRev) return;
    const items = res.items || [];
    expireQuotes("saved",items,() => { if (revision === state.planListRev) tbody.textContent = "报价到期，请刷新状态"; });
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="center muted pad-lg">核验买入条件单后可在这里查看计划，也可以手动保存单票计划。</td></tr>';
      return;
    }
    tbody.innerHTML = items.map((p) => {
      const etf = Boolean(p.is_etf);
      const st = p.live_status || { label: "待触发", pill: "pill-wait" };
      const dc = p.decision_contract || {};
      const mismatch = dc.profile && dc.profile !== state.profile;
      const blocked = mismatch || dc.allow_new_buy !== true || !(dc.allowed_qty > 0);
      const change = p.snapshot_changed ? "批次已更新" : "";
      const progress = p.progress?.qty ? `已登记 ${p.progress.qty} 股` : "";
      const planState = ({done:"已完成",cancelled:p.progress?.qty?"部分成交 · 已撤余":"已取消",partial:"部分成交",submitted:"已委托",unknown:"待查原委托",rejected:"已拒绝",skipped:"未委托",expired:"已核对过期"})[p.status] || (p.progress?.qty ? "部分登记" : "待核验");
      const doneTag = `<span class="tag tag-neutral">${planState}</span>`;
      const blkTag = blocked && p.status === "active" ? `<span class="tag pill-forbid" title="${escapeHtml(dc.blocked_reason || p.buy_blocked_reason || "")}">禁买/仅观察</span>` : '';
      return `
        <tr>
          <td><strong>${escapeHtml(p.name)}</strong> <span class="muted small">${escapeHtml(p.code)}</span> ${doneTag} ${blkTag}<div class="small muted">#${p.id} ${change} ${progress}</div><div class="muted small">${escapeHtml(p.plan_date)} · ${({steady:"稳健",normal:"正常",active:"激进"})[dc.profile] || "默认"} · ${qfBadgeHtml(p.quote_freshness)}</div></td>
          <td class="num small">${p.live_price ? "¥"+fmtPrice(p.live_price, etf) : "缺价"}<div class="muted">${escapeHtml(sourceLabel(dc.source))} · ${escapeHtml(dc.quote_time || "无时间")}</div><div class="muted">买 ¥${fmtPrice(p.buy_low, etf)}~${fmtPrice(p.buy_high, etf)}</div></td>
          <td class="num small">止 ¥${fmtPrice(p.stop_loss, etf)}<div class="muted">标 ¥${fmtPrice(p.take_profit_1, etf)}</div></td>
          <td class="num small"><b>${blocked ? (p.daily_action==="SELL" ? "卖出信号 · 核对持仓" : "仅观察") : "买入"}</b><div class="muted">${blocked ? "允许 0 股" : `${dc.allowed_qty} 股 · 费 ${fmtMoney(dc.fee_yuan)} · 合计 ${fmtMoney(dc.max_amount_yuan)}`}</div><small>${blocked ? "无有效许可" : "有效至 "+escapeHtml(dc.valid_until)}</small></td>
          <td><span class="pill ${escapeHtml(st.pill)}">${escapeHtml(mismatch ? "偏好已切换，请重新确认" : st.label)}</span>
            <details class="small plan-trace"><summary>复核明细</summary>
              原批次 ${escapeHtml(dc.creation_snapshot_id || "单票")}<br>现批次 ${escapeHtml(dc.snapshot_id || "单票")}<br>
              原许可 ${Number(p.creation_snapshot?.allowed_qty || 0)} 股 · 含费 ${fmtMoney(p.creation_snapshot?.max_amount_yuan)}
              <br>有效至 ${escapeHtml(dc.valid_until || "已失效")}
              ${(dc.quotes || []).map(q => `<br>${escapeHtml(q.source || "报价")} ${fmtMoney(q.price)} · ${escapeHtml(q.quote_time)}`).join("")}
            </details></td>
          <td class="center">
            ${blocked ? "" : `<button class="btn btn-primary btn-sm btn-plan-copy" data-id="${p.id}">复核并复制</button>`}
            ${blocked ? "" : `<button class="btn btn-primary btn-sm btn-plan-fill" data-id="${p.id}">登记成交</button>`}
            ${p.daily_action === "SELL" ? '<button class="btn btn-secondary btn-sm" data-hold="coach">核对可卖持仓</button>' : ""}
            <button class="btn btn-ghost btn-sm btn-plan-deviation" data-id="${p.id}">偏差补录</button>
            <button class="btn btn-secondary btn-sm btn-plan-view" data-code="${escapeHtml(p.code)}">看盘</button>
            ${blocked ? "" : `<button class="btn btn-ghost btn-sm btn-plan-push" data-id="${p.id}" title="推送到手机">📤</button>`}
            ${p.status === "active" ? `<button class="btn btn-ghost btn-sm btn-plan-done" data-id="${p.id}">完成</button>
            <button class="btn btn-ghost btn-sm btn-plan-del" data-id="${p.id}">取消</button>` : ""}
          </td>
        </tr>
      `;
    }).join("");
    bindPlanActions(tbody, items);
    tbody.querySelectorAll(".btn-plan-fill").forEach(b => b.onclick = () => registerPlan(items.find(p => p.id === Number(b.dataset.id))));
    tbody.querySelectorAll(".btn-plan-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
    tbody.querySelectorAll(".btn-plan-push").forEach((b) => b.addEventListener("click", async () => {
      const r = await apiPost("/api/notify/plan", { plan_id: Number(b.dataset.id) });
      showToast(r.ok ? r.message : (r.error || "推送失败"), r.ok ? "ok" : "error");
    }));
    tbody.querySelectorAll(".btn-plan-done").forEach((b) => b.addEventListener("click", async () => {
      const r = await apiPost(`/api/plans/${b.dataset.id}/status`, { status: "done" });
      if (r.ok) { showToast("已标记完成", "ok"); loadOperationPlans(); }
    }));
    tbody.querySelectorAll(".btn-plan-del").forEach((b) => b.addEventListener("click", async () => {
      const r = await apiPost(`/api/plans/${b.dataset.id}/status`, {status:"cancelled"});
      if (r.ok) { showToast("已取消计划", "ok"); loadOperationPlans(); }
    }));
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="center price-up pad-lg">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

/* ---------- Tab 5: 模拟账本 ---------- */
async function loadBrokerState() {
  loadOperationPlans();
  try {
    const res = await apiGet("/api/broker/state");
    state.brokerState = res.data;
    applyEmergencyUI(res.data.risk_config);
    renderBrokerState(res.data);
  } catch (err) { showToast("加载账本失败：" + err.message, "error"); }
}

function renderBrokerState(bs) {
  const acc = bs.account, st = bs.review_stats, cfg = bs.risk_config;
  $("ledgerSimDate").textContent = acc.sim_date;
  $("kpiEquity").textContent = fmtMoney(acc.total_equity);
  $("kpiCash").textContent = `可用现金：${fmtMoney(acc.cash)}`;
  $("kpiTotalPnl").textContent = `${fmtSignedMoney(acc.total_pnl)} (${fmtPct(acc.total_pnl_pct)})`;
  $("kpiTotalPnl").className = "kpi-val " + pctClass(acc.total_pnl);
  $("kpiDailyPnl").textContent = `今日已实现：${fmtSignedMoney(acc.daily_realized_pnl)}`;
  $("kpiWinRate").textContent = st.total_trades ? `${st.win_rate.toFixed(1)}%` : "--";
  $("kpiTradeCount").textContent = `共 ${st.total_trades} 笔平仓（胜 ${st.win_count} / 负 ${st.loss_count}）`;
  $("kpiAvgCompare").textContent = st.total_trades ? `+¥${st.avg_win.toFixed(0)} / -¥${st.avg_loss.toFixed(0)}` : "--";
  $("kpiPlRatio").textContent = `盈亏比：${st.total_trades ? st.pl_ratio.toFixed(2) : "--"}`;
  $("kpiDiscipline").textContent = `${st.discipline_rate.toFixed(1)}%`;

  const positions = bs.positions || [];
  $("positionsBody").innerHTML = positions.length
    ? positions.map((p) => {
        const etf = Boolean(p.is_etf);
        const statusBadge = p.hit_stop ? '<span class="pill pill-forbid">破止损·快走</span>' : p.take_profit_ready ? '<span class="pill pill-buy">盈利可落袋</span>' : p.avail_qty <= 0 ? '<span class="pill pill-wait">T+1 锁仓</span>' : '<span class="pill pill-wait">持有观察</span>';
        return `
          <tr>
            <td><strong>${escapeHtml(p.name)}</strong><div class="muted small">${escapeHtml(p.code)} ${etf ? "· ETF" : ""}</div></td>
            <td class="num">${p.qty} / <strong>${p.avail_qty}</strong></td>
            <td class="num">¥${fmtPrice(p.avg_cost, etf)}</td>
            <td class="num">¥${fmtPrice(p.last_price, etf)}</td>
            <td class="num ${pctClass(p.net_pnl)}"><strong>${fmtSignedMoney(p.net_pnl)}</strong><div class="small">${fmtPct(p.net_pnl_pct)}</div></td>
            <td class="num">¥${fmtPrice(p.stop_loss, etf)} / ¥${fmtPrice(p.breakeven_price, etf)}</td>
            <td>${statusBadge}</td>
            <td class="center"><button class="btn btn-secondary btn-sm btn-pos-view" data-code="${escapeHtml(p.code)}">看图</button> <button class="btn btn-profit btn-sm btn-pos-sell ${p.net_pnl > 0 ? "is-green" : ""}" data-code="${escapeHtml(p.code)}" data-name="${escapeHtml(p.name)}" data-etf="${etf ? 1 : 0}" data-qty="${p.avail_qty}" data-price="${p.last_price}" ${p.avail_qty <= 0 ? "disabled" : ""}>${p.net_pnl > 0 ? "一键落袋" : "卖出"}</button></td>
          </tr>
        `;
      }).join("")
    : '<tr><td colspan="8" class="center muted pad-lg">暂无持仓。</td></tr>';

  $("positionsBody").querySelectorAll(".btn-pos-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
  $("positionsBody").querySelectorAll(".btn-pos-sell").forEach((b) => b.addEventListener("click", async () => {
    const res = await apiPost("/api/broker/order", { code: b.dataset.code, name: b.dataset.name, is_etf: b.dataset.etf === "1", side: "SELL", qty: Number(b.dataset.qty), price: Number(b.dataset.price), reason: "模拟账本一键落袋/卖出" });
    showToast(res.ok ? res.message : (res.error || "卖出失败"), res.ok ? "ok" : "error");
    if (res.ok) loadBrokerState();
  }));

  const orders = bs.orders || [];
  $("ordersBody").innerHTML = orders.length
    ? orders.map((o) => `
        <tr>
          <td class="small">${escapeHtml(o.created_at)}<div class="muted">${escapeHtml(o.sim_date)}</div></td>
          <td><strong>${escapeHtml(o.name)}</strong> <span class="muted small">${escapeHtml(o.code)}</span></td>
          <td>${o.side === "BUY" ? '<span class="pill pill-buy">买入</span>' : '<span class="pill pill-sell">卖出</span>'}</td>
          <td class="num">${o.qty}</td>
          <td class="num">¥${Number(o.price).toFixed(3)}</td>
          <td class="num">¥${Number(o.fee).toFixed(2)}</td>
          <td class="num">${o.net_pnl == null ? "--" : `<span class="${pctClass(o.net_pnl)}">${fmtSignedMoney(o.net_pnl)} (${fmtPct(o.net_pnl_pct)})</span>`}</td>
          <td class="small">${o.source === "autopilot" ? "自动巡检" : "手动"} · ${o.discipline_ok ? "守纪" : "违规"}</td>
          <td class="small">${escapeHtml(o.reason)}</td>
        </tr>
      `).join("")
    : '<tr><td colspan="9" class="center muted pad-lg">暂无成交记录。</td></tr>';

  $("cfgMaxPosPct").value = Math.round(Number(cfg.max_single_pos_pct || 0.2) * 100);
  $("cfgMaxOrderYuan").value = Number(cfg.max_single_order_yuan || 20000);
  $("cfgMaxDailyLoss").value = Number((Number(cfg.max_daily_loss_pct || 0.02) * 100).toFixed(1));
  $("cfgCooldown").value = Number(cfg.duplicate_cooldown_sec || 60);
  $("cfgDefaultSL").value = Number(cfg.default_stop_loss_pct || 3.0);
  $("cfgMinTP").value = Number(cfg.min_take_profit_pct || 1.0);
  $("cfgEnforceGate").checked = Boolean(cfg.enforce_gate);
  $("cfgQmtUrl").value = cfg.qmt_bridge_url || "";
  $("cfgQmtToken").value = cfg.qmt_bridge_token || "";
}

/* ---------- 一站式配置中心弹窗（4 子页） ---------- */
function switchConfigSubtab(ctab) {
  state.activeCfgTab = ctab;
  if (ctab === "timers") loadTimers();
  if (ctab === "health") refreshHealth();
  document.querySelectorAll("#cfgSubtabs .cfg-subtab").forEach((b) => b.classList.toggle("active", b.dataset.ctab === ctab));
  document.querySelectorAll(".cfg-panel").forEach((p) => p.classList.toggle("active", p.id === "ctab-" + ctab));
}

function renderLlmGuideCard() {
  const box = $("llmGuideCard");
  if (!box || !state.llmConfig) return;
  const pid = $("llmProvider").value;
  const preset = (state.llmConfig.presets || []).find((p) => p.id === pid);
  if (!preset) return;
  const linkHtml = preset.signup_url
    ? `<a class="guide-link" href="${escapeHtml(preset.signup_url)}" target="_blank" rel="noopener noreferrer">↗ 前往官网获取 Key</a>`
    : "";
  box.innerHTML = `
    <div class="guide-card-head">
      <strong>💡 获取指引：${escapeHtml(preset.name)}</strong>
      ${linkHtml}
    </div>
    <div class="small mt-6"><strong>费用说明：</strong>${escapeHtml(preset.price_tip || "")}</div>
    <div class="small muted mt-6"><strong>操作步骤：</strong>${escapeHtml(preset.steps || "")}</div>
  `;
}

function renderDatasourceCards(ds) {
  const freeList = $("dsFreeSourcesList");
  if (freeList && Array.isArray(ds.free_sources) && ds.free_sources.length) {
    freeList.innerHTML = ds.free_sources.map((f) => `
      <div class="ds-free-item">
        <strong>${escapeHtml(f.name)}</strong>
        <span>${escapeHtml(f.status || "已内置 · 免配置")}</span>
      </div>
    `).join("");
  }
  const container = $("dsGuideCards");
  if (!container) return;
  const guide = ds.guide || [];
  const stateMap = {
    tushare: { has: ds.has_tushare, masked: ds.tushare_token_masked },
    bocha: { has: ds.has_bocha, masked: ds.bocha_api_key_masked },
    tavily: { has: ds.has_tavily, masked: ds.tavily_api_key_masked },
    eastmoney_qgqp_bid: { has: ds.has_eastmoney_qgqp_bid, masked: ds.eastmoney_qgqp_bid_masked },
    x_bearer_token: { has: ds.has_x_bearer_token, masked: ds.x_bearer_token_masked },
    x_rss_base_url: { has: ds.has_x_rss, masked: ds.x_rss_base_url, isUrl: true },
    weibo_cookie: { has: ds.has_weibo_cookie, masked: ds.weibo_cookie_masked },
  };
  const syncOptionalCount = () => {
    const cntEl = $("dsOptionalCount");
    if (!cntEl) return;
    const configuredCnt = guide.reduce((acc, g) => acc + ((stateMap[g.id] && stateMap[g.id].has) ? 1 : 0), 0);
    cntEl.textContent = `已配 ${configuredCnt} / ${guide.length}`;
    cntEl.className = "tag " + (configuredCnt > 0 ? "pill-buy" : "tag-neutral");
  };
  syncOptionalCount();
  container.innerHTML = guide.map((g) => {
    const st = stateMap[g.id] || { has: false, masked: "", isUrl: false };
    const maskCls = st.isUrl ? "" : "secret-mask";
    const inputVal = st.isUrl && st.masked ? `value="${escapeHtml(st.masked)}"` : "";
    const ph = st.has && !st.isUrl ? `已保存：${escapeHtml(st.masked)}（留空保持不变）` : escapeHtml(g.placeholder);
    return `
      <div class="guide-card" id="dsCard-${escapeHtml(g.id)}">
        <div class="guide-card-head">
          <div>
            <strong>${escapeHtml(g.name)}</strong>
            <span class="tag ${st.has ? "pill-buy" : "tag-neutral"}" id="dsBadge-${escapeHtml(g.id)}">${st.has ? "✅ 已配置" : escapeHtml(g.badge)}</span>
          </div>
          <a class="guide-link" href="${escapeHtml(g.signup_url)}" target="_blank" rel="noopener noreferrer">↗ 去哪里获取？</a>
        </div>
        <div class="small mt-6"><strong>填了有什么用：</strong>${escapeHtml(g.what_it_does)}</div>
        <div class="small muted mt-6"><strong>免费额度：</strong>${escapeHtml(g.free_tier)}</div>
        <div class="small muted mt-6"><strong>获取步骤：</strong>${escapeHtml(g.steps)}</div>
        <div class="ds-input-row">
          <input type="text" autocomplete="off" spellcheck="false" data-lpignore="true" class="${maskCls}" data-dsfield="${escapeHtml(g.field)}" ${inputVal} placeholder="${ph}" />
          <button type="button" class="btn btn-primary btn-sm btn-save-ds" data-source="${escapeHtml(g.id)}" data-field="${escapeHtml(g.field)}">保存</button>
          <button type="button" class="btn btn-secondary btn-sm btn-test-ds" data-source="${escapeHtml(g.id)}" data-field="${escapeHtml(g.field)}">测试连通</button>
        </div>
        <div class="small muted mt-6" id="dsTestMsg-${escapeHtml(g.id)}"></div>
      </div>
    `;
  }).join("");

  const saveOneIfTyped = async (sid, field) => {
    const inp = container.querySelector(`input[data-dsfield="${field}"]`);
    const val = inp ? inp.value.trim() : "";
    if (!val) return null;
    const r = await apiPost("/api/datasources/config", { [field]: val });
    if (r.ok) {
      state.dsConfig = r.data;
      if (stateMap[sid]) stateMap[sid].has = true;
      const badge = $(`dsBadge-${sid}`);
      if (badge) { badge.textContent = "✅ 已配置"; badge.className = "tag pill-buy"; }
      syncOptionalCount();
      const freshMasked = r.data[`${field}_masked`] || (field === "x_rss_base_url" ? r.data.x_rss_base_url : "");
      if (inp && field !== "x_rss_base_url") {
        inp.value = "";
        inp.placeholder = `已保存：${freshMasked}（留空保持不变）`;
      }
      refreshConfigBadge();
    }
    return r;
  };

  container.querySelectorAll(".btn-save-ds").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.source;
      const field = btn.dataset.field;
      const msgEl = $(`dsTestMsg-${sid}`);
      const r = await saveOneIfTyped(sid, field);
      if (!r) {
        if (msgEl) { msgEl.textContent = "输入框为空（已有配置保持不变）"; msgEl.className = "small mt-6 muted"; }
        return;
      }
      if (msgEl) {
        msgEl.textContent = r.ok ? "✅ 已保存到本机 SQLite！" : ("❌ " + (r.error || "保存失败"));
        msgEl.className = "small mt-6 " + (r.ok ? "price-down" : "price-up");
      }
    });
  });

  container.querySelectorAll(".btn-test-ds").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.source;
      const field = btn.dataset.field;
      // 如果用户在当前输入框里刚粘贴了新值，先静默保存但不销毁 DOM！
      await saveOneIfTyped(sid, field);
      const msgEl = $(`dsTestMsg-${sid}`);
      if (msgEl) { msgEl.textContent = "正在测试连通性…"; msgEl.className = "small mt-6 muted"; }
      const r = await apiPost("/api/datasources/test", { source_id: sid });
      const liveMsg = $(`dsTestMsg-${sid}`);
      if (liveMsg) {
        const caps = r.capabilities || [];
        const capHtml = caps.length
          ? `<div class="cap-matrix">${caps.map((c) => `<span class="cap-chip ${c.ok ? "ok" : ""}">${escapeHtml(c.status)} ${escapeHtml(c.label)}</span>`).join("")}</div>`
          : "";
        liveMsg.innerHTML = `${r.ok ? escapeHtml(r.message) : ("❌ " + escapeHtml(r.error || "连接失败"))}${capHtml}`;
        liveMsg.className = "small mt-6 " + (r.ok ? "price-down" : "price-up");
      }
      refreshConfigBadge();
    });
  });
}

async function loadStockMemory(code, priceHint = null) {
  const el = $("stockMemoryBox");
  if (!el || !code) return;
  try {
    const pNum = Number(priceHint);
    const pQs = Number.isFinite(pNum) && pNum > 0 ? `?price=${encodeURIComponent(pNum)}` : "";
    const r = await apiGet(`/api/memory/${code}${pQs}`);
    if (code !== state.currentCode) return;
    const items = r.items || [];
    if (!items.length) { el.classList.add("hidden"); return; }
    el.classList.remove("hidden");
    const rowsHtml = items.slice(0, 4).map((m) => `
      <div class="memory-row">
        <strong>${escapeHtml(String(m.created_at || "").slice(5, 16))}</strong>
        <span class="tag tag-neutral">${escapeHtml(m.mode)}</span>
        <strong>${escapeHtml(m.verdict || "")}</strong>
        <span class="small ${pctClass(m.change_pct)}">¥${Number(m.price_at_time || 0).toFixed(2)}→¥${Number(m.current_price || 0).toFixed(2)} (${fmtPct(m.change_pct)})</span>
        <div class="muted small">${escapeHtml(String(m.summary || "").slice(0, 80))}</div>
      </div>
    `).join("");
    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
        <strong>🧠 该股 AI 长期记忆（最近 ${items.length} 条，下次体检自动引用）</strong>
        <button class="btn btn-ghost btn-sm" id="btnClearStockMem" style="padding:1px 6px;font-size:11px">清空</button>
      </div>
      ${rowsHtml}
    `;
    const cb = $("btnClearStockMem");
    if (cb) cb.addEventListener("click", async () => {
      await apiDelete(`/api/memory/${code}`);
      el.classList.add("hidden");
      showToast("已清空该股历史 AI 记忆", "ok");
    });
  } catch (e) { el.classList.add("hidden"); }
}

async function saveDatasourcesFromInputs() {
  const payload = {};
  document.querySelectorAll("#dsGuideCards input[data-dsfield]").forEach((inp) => {
    const val = inp.value.trim();
    if (val) payload[inp.dataset.dsfield] = val;
  });
  if (Object.keys(payload).length) {
    const r = await apiPost("/api/datasources/config", payload);
    if (r.ok) {
      state.dsConfig = r.data;
      renderDatasourceCards(r.data);
    }
    return r;
  }
  return { ok: true, message: "未修改密钥（已保留原有配置）" };
}

function renderNotifyGuideSteps() {
  const el = $("notifyGuideSteps");
  if (!el || !state.dsConfig) return;
  const g = (state.dsConfig.notify_guide || {})[$("dsNotifyType").value];
  el.textContent = g ? `获取步骤：${g.steps}` : "";
  const inp = $("dsNotifyWebhook");
  if (inp && g && !state.dsConfig.has_notify) inp.placeholder = g.placeholder;
}

function renderRoleRoutingSelects(cfg) {
  const models = (cfg && cfg.models) || [];
  const rr = (cfg && cfg.role_routing) || {};
  const opts = (selectedId) =>
    `<option value="">跟随默认模型</option>` +
    models.map((m) => `<option value="${escapeHtml(m.id)}" ${m.id === selectedId ? "selected" : ""}>${escapeHtml(m.alias || m.model)}</option>`).join("");
  if ($("roleFastSelect")) $("roleFastSelect").innerHTML = opts(rr.fast_model_id || "");
  if ($("roleDeepSelect")) $("roleDeepSelect").innerHTML = opts(rr.deep_model_id || "");
  if ($("roleBearSelect")) $("roleBearSelect").innerHTML = opts(rr.bear_model_id || "");
}

function renderLlmModelsList(cfg) {
  renderRoleRoutingSelects(cfg);
  const el = $("llmModelsList");
  if (!el) return;
  const models = (cfg && cfg.models) || [];
  if (!models.length) {
    el.innerHTML = '<div class="muted small center pad-card">还没有添加任何 AI 模型，在下方填一个吧（推荐智谱 glm-4-flash 免费或 DeepSeek Chat）。</div>';
    return;
  }
  el.innerHTML = models.map((m) => `
    <div class="model-row ${m.is_active ? "is-active" : ""}">
      <div class="model-row-info">
        <strong>${escapeHtml(m.alias)}</strong>
        ${m.is_active ? '<span class="tag pill-buy">默认</span>' : ""}
        <div class="muted small">${escapeHtml(m.provider)} · <code>${escapeHtml(m.model)}</code> · ${m.has_api_key ? escapeHtml(m.api_key_masked || "免Key") : "未填Key"}</div>
      </div>
      <div class="toolbar">
        ${m.is_active ? "" : `<button class="btn btn-secondary btn-sm btn-m-act" data-id="${escapeHtml(m.id)}">设为默认</button>`}
        <button class="btn btn-secondary btn-sm btn-m-test" data-id="${escapeHtml(m.id)}">测试</button>
        <button class="btn btn-ghost btn-sm btn-m-edit" data-id="${escapeHtml(m.id)}">编辑</button>
        <button class="btn btn-ghost btn-sm btn-m-del" data-id="${escapeHtml(m.id)}">删</button>
      </div>
    </div>
  `).join("");

  el.querySelectorAll(".btn-m-act").forEach((b) => b.addEventListener("click", async () => {
    const r = await apiPost(`/api/llm/models/${encodeURIComponent(b.dataset.id)}/activate`, {});
    if (r.ok) { state.llmConfig = r.data; renderLlmModelsList(r.data); refreshConfigBadge(); showToast(r.message, "ok"); }
  }));
  el.querySelectorAll(".btn-m-test").forEach((b) => b.addEventListener("click", async () => {
    showToast("正在测试模型连通…");
    const r = await apiPost("/api/llm/test", { model_id: b.dataset.id });
    showToast(r.ok ? r.message : ("❌ " + (r.error || "失败")), r.ok ? "ok" : "error");
  }));
  el.querySelectorAll(".btn-m-edit").forEach((b) => b.addEventListener("click", () => {
    const m = models.find((x) => x.id === b.dataset.id);
    if (!m) return;
    $("llmEditId").value = m.id;
    $("llmAlias").value = m.alias;
    $("llmProvider").value = m.provider;
    $("llmModel").value = m.model;
    $("llmBaseUrl").value = m.base_url;
    $("llmApiKey").value = "";
    $("llmApiKey").placeholder = m.api_key_masked ? `已存：${m.api_key_masked}（留空保持不变）` : "粘贴 API Key";
    $("llmFormTitle").textContent = `✏️ 编辑模型：${m.alias}`;
    $("btnResetModelForm").classList.remove("hidden");
    renderLlmGuideCard();
  }));
  el.querySelectorAll(".btn-m-del").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("删除此模型配置？")) return;
    const r = await apiDelete(`/api/llm/models/${encodeURIComponent(b.dataset.id)}`);
    if (r.ok) { state.llmConfig = r.data; renderLlmModelsList(r.data); refreshConfigBadge(); showToast(r.message, "ok"); }
  }));
}

async function openConfigCenter(defaultTab = "budget") {
  try {
    const [llmR, dsR, bsR, real] = await Promise.all([
      apiGet("/api/llm/config"),
      apiGet("/api/datasources/config"),
      apiGet("/api/settings/summary"), apiGet("/api/desk"),
    ]);
    state.llmConfig = llmR.data;
    state.dsConfig = dsR.data;
    state.riskConfig = bsR.data.risk_config || {};
    $("atMaxDailyBuys").value = state.riskConfig.auto_max_daily_buys ?? 0;
    state.realAccount = real.account;
    $("cashInfo").textContent = "实盘可用 " + fmtMoney(real.account.cash) + "　累计净存入 " + fmtMoney(real.account.deposited_capital);
    $("paperInfo").textContent = "模拟可用 " + fmtMoney(bsR.data.account.cash) + "　模拟本金 " + fmtMoney(bsR.data.account.initial_cash);
    state.usableBudget = Number(state.riskConfig.usable_budget || 0);
    updateBudgetUI();

    showPositionLimits(state.riskConfig, real);
    $("ccBudget").value = state.usableBudget;
    $("ccStopLoss").value = Number(state.riskConfig.default_stop_loss_pct ?? 0);
    $("ccBeTrigger").value = Number(state.riskConfig.breakeven_trigger_pct ?? 0);
    $("ccMinTp").value = Number(state.riskConfig.min_take_profit_pct ?? 0);

    const cfg = llmR.data;
    const sel = $("llmProvider");
    sel.innerHTML = (cfg.presets || []).map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`).join("");
    sel.value = "deepseek";
    $("llmEditId").value = "";
    $("llmAlias").value = "";
    $("llmBaseUrl").value = (cfg.presets[0] && cfg.presets[0].base_url) || "";
    $("llmModel").value = (cfg.presets[0] && cfg.presets[0].model) || "";
    $("llmApiKey").value = "";
    $("llmFormTitle").textContent = "➕ 添加新模型";
    $("btnResetModelForm").classList.add("hidden");
    renderLlmModelsList(cfg);
    renderLlmGuideCard();

    renderDatasourceCards(dsR.data);

    $("dsNotifyType").value = dsR.data.notify_type || "feishu";
    $("dsNotifyWebhook").value = "";
    if (dsR.data.has_notify) {
      $("dsNotifyWebhook").placeholder = `已保存：${dsR.data.notify_webhook_url_masked}（留空保持不变）`;
      $("notifyStatusTag").textContent = "✅ 已配置";
      $("notifyStatusTag").className = "tag pill-buy";
    } else {
      $("notifyStatusTag").textContent = "未配置";
      $("notifyStatusTag").className = "tag tag-neutral";
    }
    renderNotifyGuideSteps();

    const pTabs = $("promptTabs");
    const metas = cfg.prompt_meta || [];
    pTabs.innerHTML = metas.map((m) => `<button class="chip ${m.key === state.activePromptKey ? "active" : ""}" data-pkey="${escapeHtml(m.key)}">${escapeHtml(m.title)}</button>`).join("");
    const loadPromptTab = (key) => {
      state.activePromptKey = key;
      pTabs.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c.dataset.pkey === key));
      const meta = metas.find((m) => m.key === key);
      $("promptDesc").textContent = meta ? meta.desc : "";
      $("promptEditor").value = (cfg.prompts || {})[key] || "";
    };
    pTabs.querySelectorAll(".chip").forEach((c) => {
      c.addEventListener("click", () => {
        state.llmConfig.prompts[state.activePromptKey] = $("promptEditor").value;
        loadPromptTab(c.dataset.pkey);
      });
    });
    loadPromptTab(state.activePromptKey);

    refreshConfigBadge();
    switchConfigSubtab(defaultTab);
    $("configModal").classList.remove("hidden");
  } catch (err) {
    showToast("加载配置中心失败：" + err.message, "error");
  }
}

/* ---------- 学习词典弹窗 ---------- */
async function openGlossary(highlightKey = "") {
  if (!state.glossary.length) {
    const res = await apiGet("/api/glossary");
    state.glossary = res.items || [];
  }
  const body = $("glossaryBody");
  body.innerHTML = state.glossary
    .map((g) => `<div class="glossary-item ${g.key === highlightKey ? "highlight" : ""}" data-key="${escapeHtml(g.key)}"><div class="glossary-term">${escapeHtml(g.term)}</div><div class="glossary-line"><strong>是什么：</strong>${escapeHtml(g.short)}</div><div class="glossary-line"><strong>怎么用：</strong>${escapeHtml(g.usage)}</div><div class="glossary-line muted"><strong>避坑提醒：</strong>${escapeHtml(g.pitfall)}</div></div>`)
    .join("");
  $("glossaryModal").classList.remove("hidden");
  if (highlightKey) {
    const t = body.querySelector(`[data-key="${highlightKey}"]`);
    if (t) t.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

/* ---------- 事件绑定 ---------- */
function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  $("btnRefreshWatchlist").addEventListener("click", () => loadWatchlist(true));
  $("btnResetDefaults").addEventListener("click", async () => {
    const r = await apiPost("/api/watchlist/reset-defaults", {});
    if (r.ok) { showToast(r.message, "ok"); loadWatchlist(false); }
  });

  document.querySelectorAll("#hotModeGroup .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("#hotModeGroup .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      loadHotStocks(chip.dataset.mode, false);
    });
  });
  $("btnRefreshHot").addEventListener("click", () => loadHotStocks(state.hotMode, true));

  $("btnRefreshChart")?.addEventListener("click", () => loadChartView(state.currentCode, state.currentPeriod, true));
  document.querySelectorAll("#periodGroup .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("#periodGroup .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.currentPeriod = chip.dataset.period;
      loadChartView(state.currentCode, state.currentPeriod, false);
    });
  });
  ["chkMA", "chkBOLL", "chkSuperTrend", "chkVWAP", "chkChan", "chkMarkers", "chkStateMarkers", "chkPatterns"].forEach((id) => {
    $(id)?.addEventListener("change", () => {
      if (state.currentPeriod !== "intraday" && state.currentAnalysis) renderKlineCharts(state.currentAnalysis);
    });
  });
  if ($("btnKlineHelp")) {
    initKlineStudioControls();
    $("btnKlineHelp").addEventListener("click", () => openGlossary("kline_basic"));
  }
  $("buyQty")?.addEventListener("input", updateOrderEstimate);

  // 盘前交易计划 + AI 体检 / 多空辩论（支持自选模型）
  $("btnGenPlan")?.addEventListener("click", () => generateAndShowPlan(state.currentCode, false));
  if ($("btnChartLogBuy")) $("btnChartLogBuy").onclick = () => openPlan(state.currentCode);
  $("btnAiDiagnose")?.addEventListener("click", async () => {
    const box = $("aiDiagBox");
    box.classList.remove("hidden");
    box.textContent = "🤖 正在结合多源情报与你的预算进行模拟体检，请稍候…";
    const res = await apiPost(`/api/llm/diagnose/${state.currentCode}`, { model_id: getSelectedModelId("quickModelChart") });
    if (res.ok) { renderAiDecisionBox(box, res, res.model_alias || "AI模拟体检"); loadStockMemory(state.currentCode); }
    else { box.textContent = "❌ " + (res.error || "调用失败"); if (res.need_config) openConfigCenter("llm"); }
  });
  $("btnAiDebate")?.addEventListener("click", async () => {
    const box = $("aiDiagBox");
    box.classList.remove("hidden");
    box.textContent = "🔴🔵 正在并发召集「正方多头」与「反方毒舌排雷官」双模型背靠背投票…";
    const res = await apiPost(`/api/llm/dual-debate/${state.currentCode}`, {});
    if (res.ok) {
      loadStockMemory(state.currentCode);
      box.innerHTML = `
        <div class="ai-verdict-head">
          <span class="pill ${escapeHtml(res.consensus_pill || "pill-wait")}">${escapeHtml(res.consensus_badge || "")}</span>
          <span class="small muted">${escapeHtml(res.consensus_note || "")}</span>
        </div>
        <div class="dual-debate-grid">
          <div class="debate-side debate-bull"><strong>🟢 正方（${escapeHtml((res.bull && res.bull.model_alias) || "多头")}）</strong>\n${escapeHtml((res.bull && res.bull.content) || "")}</div>
          <div class="debate-side debate-bear"><strong>🔴 反方（${escapeHtml((res.bear && res.bear.model_alias) || "排雷官")}）</strong>\n${escapeHtml((res.bear && res.bear.content) || "")}</div>
        </div>
      `;
    } else {
      box.textContent = "❌ " + (res.error || "调用失败");
      if (res.need_config) openConfigCenter("llm");
    }
  });

  // 全持仓体检简报 + 后台静默监控状态
  const btnChk = $("btnRunCheckup");
  if (btnChk) {
    btnChk.addEventListener("click", async () => {
      const box = $("checkupReportBox");
      box.classList.remove("hidden");
      box.innerHTML = "🩺 正在扫描全部实盘与模拟持仓（0 Token 纯规则体检）…";
      const r = await apiPost("/api/monitor/run-now", { push: false });
      if (r.ok && r.data) {
        const d = r.data;
        const summary=d.failed_holdings?await apiGet("/api/advice/today").catch(()=>null):null;
        const failed=d.failed_items.map(x=>{
          const book=x.source_kind==="实盘"?"real":"paper";
          const match=summary?.data?.risks?.find(row=>row.code===x.code&&row.book===book);
          if(match?.price&&summary.data.job==="closed"){
            return {...x,coach_badge:"仅供收盘复核",net_pnl:match.pnl,
              coach_headline:"快照 "+match.at+" · ¥"+fmtPrice(match.price,/^(5|159)/.test(match.code))+" · 休市不更新峰值，下一交易时段重新核验。"};
          }
          return {...x,coach_headline:/^[\u4e00-\u9fff]/.test(x.error)?x.error.split(" · ")[0]:"行情无法核验，盈亏与止损状态待确认。"};
        });
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
            <strong>🩺 持仓体检简报（共 ${d.expected_holdings} 只 · 提醒 ${d.alert_count} 条）</strong>
            <div class="toolbar">
              <button class="btn btn-secondary btn-sm" id="btnPushCheckup">📤 推送到手机</button>
              <button class="btn btn-ghost btn-sm" id="btnCloseCheckup">收起 ✕</button>
            </div>
          </div>
          <div class="pc-check"><p>通过盘中核验 ${d.checked_holdings} 只 · 待核验 ${d.failed_holdings} 只 ${d.checked_holdings?"· 已核验净盈亏 "+fmtMoney(d.total_net_pnl):"· 暂不汇总盈亏"}</p>
            ${[...failed,...d.items].map(x=>`<article><b>${escapeHtml(x.source_kind)} · ${escapeHtml(x.name)} ${escapeHtml(x.code)}</b>
            <strong>${escapeHtml(x.coach_badge||"报价待核实")}</strong><span>${x.net_pnl==null?"盈亏未知":fmtMoney(x.net_pnl)}</span>
            <p>${escapeHtml(x.coach_headline||"行情暂不可用，请核对最新价和持仓风险。")} ${escapeHtml(x.fee_warning||"")}</p></article>`).join("")}
          </div>
        `;
        const pBtn = $("btnPushCheckup");
        if (pBtn) pBtn.addEventListener("click", async () => {
          const pr = await apiPost("/api/monitor/run-now", { push: true });
          showToast(pr.message || (pr.data && pr.data.push_msg) || "已完成", pr.data && pr.data.pushed ? "ok" : "error");
        });
        const cBtn = $("btnCloseCheckup");
        if (cBtn) cBtn.addEventListener("click", () => box.classList.add("hidden"));
      } else {
        box.textContent = "体检失败：" + (r.error || "未知错误");
      }
    });
  }

  // 7×24 快讯全自动深挖真机会
  const btnDS = $("btnDeepScanNews");
  if (btnDS) {
    btnDS.addEventListener("click", async () => {
      const box = $("newsDeepScanBox");
      box.classList.remove("hidden");
      box.innerHTML = "🔬 正在自动对快讯关联标的跑「预算过滤 + 三关红绿灯体检」，约需 3~5 秒…";
      try {
        const r = await apiGet(`/api/news/deep-scan?budget=${state.usableBudget}`);
        const d = r.data || {};
        const opps = d.top_actionable || [];
        const cards = opps.length
          ? opps.map((o) => `
              <div class="ds-opp-card">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:4px">
                  <strong>${escapeHtml(o.name)} (${escapeHtml(o.code)})</strong>
                  <span class="pill ${escapeHtml(o.verdict_pill)}">${escapeHtml(o.verdict_tag)}</span>
                </div>
                <div class="muted small mt-4">行业：${escapeHtml(o.sector)} · 1手¥${Math.round(o.lot_cost || 0)} · 止¥${fmtPrice(o.stop_loss, o.is_etf)}</div>
                <div class="small mt-4">${escapeHtml((o.news_title || "").slice(0, 38))}…</div>
                <div class="toolbar mt-6">
                  <button class="btn btn-secondary btn-sm btn-ds-view" data-code="${escapeHtml(o.code)}">看图</button>
                  <button class="btn btn-primary btn-sm btn-ds-buy" data-code="${escapeHtml(o.code)}" data-name="${escapeHtml(o.name)}" data-price="${o.last_price}" data-sl="${o.stop_loss}">核对计划</button>
                </div>
              </div>
            `).join("")
          : '<div class="muted small">当前预算下暂无三关全过的快讯机会，空仓观望最稳。</div>';
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
            <strong>🔬 快讯自动深挖完成（已体检 ${d.scanned_symbols || 0} 只关联标的 · 预算 ¥${Number(d.usable_budget || 0).toLocaleString("zh-CN")}）</strong>
            <button class="btn btn-ghost btn-sm" id="btnCloseDeepScan">收起 ✕</button>
          </div>
          <div class="deep-scan-grid">${cards}</div>
        `;
        box.querySelectorAll(".btn-ds-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
        box.querySelectorAll(".btn-ds-buy").forEach((b) => b.addEventListener("click", () => openPlan(b.dataset.code)));
        const cb = $("btnCloseDeepScan");
        if (cb) cb.addEventListener("click", () => box.classList.add("hidden"));
      } catch (err) {
        box.textContent = "深挖失败：" + err.message;
      }
    });
  }

  // 保存多模型场景分工
  const btnRoles = $("btnSaveRoles");
  if (btnRoles) {
    btnRoles.addEventListener("click", async () => {
      const r = await apiPost("/api/llm/roles", {
        fast_model_id: $("roleFastSelect").value,
        deep_model_id: $("roleDeepSelect").value,
        bear_model_id: $("roleBearSelect").value,
      });
      if (r.ok) { state.llmConfig = r.data; showToast(r.message, "ok"); }
    });
  }

  // 预算预设与自定义输入 + 子标签绑定
  document.querySelectorAll("#budgetPresetGroup .chip").forEach((c) => c.addEventListener("click", () => saveBudgetQuick(c.dataset.budget)));
  $("btnApplyBudget")?.addEventListener("click", () => saveBudgetQuick($("budgetCustomInput")?.value));
  $("btnBudgetPill").addEventListener("click", () => openConfigCenter("budget"));
  $("btnRefreshPlans").addEventListener("click", () => loadOperationPlans());
  $("btnRefreshAiHist").addEventListener("click", () => loadAiPickHistory());
  $("btnRefreshHoldings").addEventListener("click", () => loadHoldingsCoach());
  $("btnOpenNewHolding").addEventListener("click", () => openHoldingModal("BUY", {}));
  $("btnCloseHoldingModal").addEventListener("click", () => $("holdingModal").classList.add("hidden"));
  $("holdingModal").querySelector(".modal-backdrop").addEventListener("click", () => $("holdingModal").classList.add("hidden"));
  $("btnSubmitHolding").addEventListener("click", async () => {
    const act = $("hmAction").value;
    const id = $("hmId").value;
    const qty = Number($("hmQty").value || 0);
    const price = Number($("hmPrice").value || 0);
    const note = $("hmNote").value.trim();
    const modal = $("holdingModal"), planId = Number(modal.dataset.plan);
    const approval = modal.approval;
    const deviation = Number(modal.dataset.deviation);
    const date = $("hmDate").value, time = $("hmTime").value;
    const common = {qty,price,request_id:modal.dataset.request,fee:$("hmFee").value,
      bought_date:date,filled_at:time ? date+" "+time : ""};
    if (deviation && (!time || !note)) return showToast("偏差补录需要成交时间和原因","error");
    if ((planId || deviation) && !confirm("确认券商已实际成交 " + qty + " 股，成交价 " + price + " 元？" +
      (deviation ? " 此笔记录为偏差，原计划停止执行。" : ""))) return;
    let r;
    $("btnSubmitHolding").disabled = true;
    try {
      r = act === "BUY" ? await apiPost("/api/holdings", {
        ...common,code:$("hmCode").value.trim(),name:$("hmName").value.trim(),account_type:"real",
        from_plan:!!planId,plan_id:planId,revision:approval?.revision,decision_id:approval?.decision_id,
        style:approval?.style,profile:approval?.profile,deviation:!!deviation || $("hmDeviation").checked, deviation_plan_id:deviation, confirmed:!!(planId || deviation),
        stop_loss:Number($("hmStopLoss").value || 0),note,
      }) : await apiPost(`/api/holdings/${id}/trade`, {...common,action:act,reason:note});
    } catch {
      showToast("未收到确认，请先核对流水，重试时保持本窗口打开","error");
      return;
    } finally { $("btnSubmitHolding").disabled = false; }
    showToast(r.ok ? r.message : (r.error || "保存失败"), r.ok ? "ok" : "error");
    if (r.ok) {
      $("holdingModal").classList.add("hidden");
      loadDesk();
      if (state.activeTab === "plan") $("btnRefreshPlanHub").click();
      if (state.activeTab === "holdings") loadHoldingsCoach();
      if (state.activeTab === "recommend") loadScreener();
    }
  });

  // 全市场自然语言问句选股（东财妙想 / 同花顺问财）
  let nlEngine = "eastmoney";
  const runNlScreen = async () => {
    const kw = ($("nlQueryInput") ? $("nlQueryInput").value.trim() : "");
    if (!kw) { showToast("请先输入或点击一个选股问句", "error"); return; }
    const body = $("nlScreenBody");
    const meta = $("nlScreenMeta");
    if (body) body.innerHTML = '<tr><td colspan="8" class="center muted pad-lg">🔍 正在检索全市场 5,000+ 标的并执行三关排雷体检…</td></tr>';
    if (meta) meta.textContent = "查询中…";
    try {
      const r = await apiPost("/api/screener/nl", {
        keyword: kw,
        engine: nlEngine,
        only_affordable: $("nlOnlyAffordable") ? $("nlOnlyAffordable").checked : true,
        run_safety_check: true,
        limit: 12,
      });
      if (!r.ok) {
        if (body) body.innerHTML = `<tr><td colspan="8" class="center pad-lg" style="color:#b45309">${escapeHtml(r.message || "查询失败")}</td></tr>`;
        if (meta) meta.textContent = r.message || "查询未返回结果";
        if(r.retained && meta){
          meta.textContent="已保留条件「"+r.retained.keyword+"」 · "+(r.retained.only_affordable?"仅看买得起":"不限资金")+"，可手动改用本地条件。";
          const fallback=document.createElement("button");
          fallback.className="btn btn-secondary";
          fallback.textContent="打开统一选股池";
          fallback.onclick=()=>switchTab("recommend","pool");
          meta.append(fallback);
        } else if (r.need_cookie) openConfigCenter("sources");
        return;
      }
      const items = r.items || [];
      if (meta) {
        meta.innerHTML = `来源：<strong>${escapeHtml(r.source_label || r.source)}</strong> ｜ 全市场匹配 <strong>${r.total || 0}</strong> 只 ｜ 当前可用现金 <strong>¥${Number(r.real_cash || 0).toFixed(0)}</strong>${r.filtered_out ? `（已自动过滤 ${r.filtered_out} 只买不起的）` : ""} ｜ 更新 ${escapeHtml(r.fetched_at || "")}`;
      }
      if (!items.length) {
        body.innerHTML = '<tr><td colspan="8" class="center muted pad-lg">没有同时满足条件且当前现金买得起的标的，可以取消勾选「只看买得起」或放宽价格条件。</td></tr>';
        return;
      }
      body.innerHTML = items.map((it, idx) => {
        const etf = Boolean(it.is_etf);
        const peStr = it.pe != null ? Number(it.pe).toFixed(1) : "--";
        const pbStr = it.pb != null ? Number(it.pb).toFixed(2) : "--";
        const slStr = it.stop_loss ? `止 ¥${fmtPrice(it.stop_loss, etf)}` : "点看图";
        const tpStr = it.target_price ? `标 ¥${fmtPrice(it.target_price, etf)}` : "";
        return `
          <tr>
            <td><strong>${escapeHtml(it.name)}</strong> <span class="tag ${etf ? "tag-etf" : "tag-stock"}">${etf ? "ETF" : "A股"}</span><div class="muted small">${escapeHtml(it.code)}</div></td>
            <td class="num col-nowrap"><strong>¥${fmtPrice(it.price, etf)}</strong><div class="small ${pctClass(it.pct)}">${fmtPct(it.pct)}</div></td>
            <td class="num small col-nowrap"><strong>¥${Number(it.min_lot_cost || 0).toFixed(0)}</strong><div class="muted">${it.affordable_lots != null ? `仅按现金估算 ${it.affordable_lots} 手` : (it.affordable ? "买得起" : "超预算")}</div></td>
            <td class="num small col-nowrap">PE ${peStr}<div class="muted">PB ${pbStr}</div></td>
            <td class="col-nowrap">${it.badge ? `<span class="pill ${actionPillClass(it.action)}">${escapeHtml(it.badge)}</span>` : '<span class="tag tag-neutral">待体检</span>'}</td>
            <td class="reason-wrap">${escapeHtml(it.headline || "前 6 只已自动体检，其余可点看图查看详情")}</td>
            <td class="num small col-nowrap">${slStr}<div class="muted">${tpStr}</div></td>
            <td class="center action-cell">
              <button class="btn btn-primary btn-sm btn-nl-ai" data-code="${escapeHtml(it.code)}">🤖 多模型诊股</button>
              <button class="btn btn-secondary btn-sm btn-nl-view" data-code="${escapeHtml(it.code)}">看图</button>
            </td>
          </tr>
        `;
      }).join("");
      body.querySelectorAll(".btn-nl-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
      body.querySelectorAll(".btn-nl-ai").forEach((b) => b.addEventListener("click", () => {
        window.selectionAnalyzeSymbol?.(b.dataset.code);
      }));
    } catch (err) {
      if (body) body.innerHTML = `<tr><td colspan="8" class="center price-up pad-lg">查询出错：${escapeHtml(err.message)}</td></tr>`;
    }
  };
  document.querySelectorAll("#nlEngineGroup .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#nlEngineGroup .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    nlEngine = c.dataset.engine;
  }));
  document.querySelectorAll("#nlPresetChips .chip").forEach((c) => c.addEventListener("click", () => {
    if ($("nlQueryInput")) $("nlQueryInput").value = c.dataset.q;
    runNlScreen();
  }));
  if ($("btnRunNlScreen")) $("btnRunNlScreen").addEventListener("click", runNlScreen);
  if ($("nlQueryInput")) $("nlQueryInput").addEventListener("keydown", (e) => { if (e.key === "Enter") runNlScreen(); });

  // 实盘资金存入 / 取出 / 校准弹窗
  let raMode = "deposit";
  const openRaModal = () => {
    const acc = state.realAccount || {};
    if ($("raSetDeposited")) $("raSetDeposited").value = Number(acc.deposited_capital ?? 0);
    if ($("raSetCash")) $("raSetCash").value = Number(acc.cash || 0);
    if ($("raAmountInput")) $("raAmountInput").value = "";
    $("realAccountModal").classList.remove("hidden");
  };
  if ($("btnOpenRealAccModal")) $("btnOpenRealAccModal").addEventListener("click", openRaModal);
  if ($("btnCloseRealAccModal")) $("btnCloseRealAccModal").addEventListener("click", () => $("realAccountModal").classList.add("hidden"));
  if ($("realAccountModal")) $("realAccountModal").querySelector(".modal-backdrop").addEventListener("click", () => $("realAccountModal").classList.add("hidden"));
  document.querySelectorAll("#raModeGroup .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#raModeGroup .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    raMode = c.dataset.mode;
    $("raAmountWrap").classList.toggle("hidden", raMode === "set");
    $("raSetWrap").classList.toggle("hidden", raMode !== "set");
    $("raAmountLabel").textContent = raMode === "withdraw" ? "本次取出金额（元）" : "本次追加存入金额（元）";
  }));
  if ($("btnSubmitRealAcc")) {
    $("btnSubmitRealAcc").addEventListener("click", async () => {
      const values = raMode === "set" ? [$("raSetDeposited").value, $("raSetCash").value] : [$("raAmountInput").value];
      if (values.some(v => v.trim() === "" || !Number.isFinite(+v) || +v < 0)) return showToast("请填写有效金额","error");
      $("btnSubmitRealAcc").disabled = true;
      try {
        const payload = raMode === "set"
          ? { mode: "set", deposited_capital: Number($("raSetDeposited").value || 0), cash: Number($("raSetCash").value || 0) }
          : { mode: raMode, amount: Number($("raAmountInput").value || 0) };
        const r = await apiPost("/api/real-account/adjust", payload);
        showToast(r.ok ? r.message : (r.error || "调整失败"), r.ok ? "ok" : "error");
        if (r.ok) {
          $("realAccountModal").classList.add("hidden");
          loadDesk();
          loadHoldingsCoach();
          if (state.activeTab === "recommend") loadScreener();
        }
      } catch { showToast("连接中断，请先刷新并核对账本余额","error"); }
      finally { $("btnSubmitRealAcc").disabled = false; }
    });
  }

  if ($("recSubtabs")) bindSubtabGroup("recSubtabs", "rtab", "rtab-", (k) => {
    if (["indicators","funnel"].includes(k) && window.strategyLab) window.strategyLab.open(k);
    if (["pool","library","picks","analyses"].includes(k)) window.selectionOpen(k);
    if (k === "tree") loadDecisionTree(false);
    if (k === "kol_audit") loadKolCenter();
  });

  // ==================== v0.8 X / 大V实盘鉴谎与体检 ====================
  let lastKolAuditData = null;

  const renderKolWatchChips = (kols) => {
    const el = $("kolWatchlistChips");
    if (!el) return;
    if (!kols || !kols.length) {
      el.innerHTML = '<span class="muted small">暂未收藏大V，可在上方输入 @账号 点「⭐ 收藏大V」方便一键复查。</span>';
      return;
    }
    el.innerHTML = `<span class="small muted">已关注大V：</span>` + kols.map((k) => {
      const sc = Number(k.last_trust_score || 0);
      const cls = sc >= 72 ? "pill-buy" : (sc > 0 && sc < 45 ? "pill-forbid" : "tag-neutral");
      return `
        <span class="cand-chip">
          <strong class="kol-pick-handle" data-handle="${escapeHtml(k.handle)}" style="cursor:pointer">@${escapeHtml(k.handle)}</strong>
          ${sc > 0 ? `<span class="tag ${cls}">${sc}分</span>` : ""}
          <button class="btn-kol-del-wl" data-id="${k.id}" title="取消收藏">×</button>
        </span>
      `;
    }).join("");
    el.querySelectorAll(".kol-pick-handle").forEach((b) => b.addEventListener("click", () => {
      $("kolHandleInput").value = b.dataset.handle;
      fetchAndAuditKol(b.dataset.handle);
    }));
    el.querySelectorAll(".btn-kol-del-wl").forEach((b) => b.addEventListener("click", async () => {
      await apiDelete(`/api/kol/watchlist/${b.dataset.id}`);
      loadKolCenter();
    }));
  };

  const renderKolLedger = (ledger) => {
    const lbEl = $("kolLeaderboard");
    const body = $("kolCallsBody");
    const lb = (ledger && ledger.leaderboard) || [];
    const calls = (ledger && ledger.calls) || [];
    if (lbEl) {
      lbEl.innerHTML = lb.length
        ? lb.map((x) => {
            const cls = x.last_trust_score >= 72 ? "pill-buy" : x.last_trust_score < 45 ? "pill-forbid" : "pill-wait";
            return `
              <div class="kol-leader-card">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <strong>@${escapeHtml(x.handle)}</strong>
                  <span class="pill ${cls}" style="font-size:11px;padding:1px 7px">可信 ${x.last_trust_score}</span>
                </div>
                <div class="small mt-4">喊单 <strong>${x.call_count}</strong> 次 ｜ 胜率 <strong>${Number(x.win_rate).toFixed(0)}%</strong> ｜ 均 <strong class="${pctClass(x.avg_return_pct)}">${fmtPct(x.avg_return_pct)}</strong>${x.hindsight_count ? ` ｜ <span style="color:#b91c1c">马后炮 ${x.hindsight_count}</span>` : ""}</div>
              </div>
            `;
          }).join("")
        : '<div class="muted small">暂无胜率排行数据。</div>';
    }
    if (body) {
      body.innerHTML = calls.length
        ? calls.map((c) => {
            const etf = Boolean(c.is_etf);
            const stLbl = c.claimed_stance === "BEAR" ? "看空/卖" : (c.claimed_stance === "BULL" ? "看多/买" : "提及");
            return `
              <tr>
                <td class="small col-nowrap">${escapeHtml(String(c.post_time || "").slice(0, 10))}</td>
                <td class="col-nowrap"><strong>@${escapeHtml(c.handle)}</strong><div class="muted small">可信 ${c.trust_score}分</div></td>
                <td class="col-nowrap"><strong>${escapeHtml(c.name)}</strong><div class="muted small">${escapeHtml(c.code)}</div></td>
                <td class="small col-nowrap">${stLbl}${c.claimed_price > 0 ? `<div class="muted">自称 ¥${fmtPrice(c.claimed_price, etf)}</div>` : ""}</td>
                <td class="num small col-nowrap">¥${fmtPrice(c.ref_price, etf)} → <strong>¥${fmtPrice(c.current_price, etf)}</strong></td>
                <td class="num col-nowrap ${pctClass(c.net_return_pct)}"><strong>${fmtPct(c.net_return_pct)}</strong></td>
                <td class="reason-wrap">${c.hindsight_flag ? '<span class="tag pill-forbid">马后炮</span> ' : ""}${escapeHtml(c.audit_summary || "")}</td>
                <td class="center action-cell">
                  <button class="btn btn-secondary btn-sm btn-kc-view" data-code="${escapeHtml(c.code)}">看图</button>
                  <button class="btn btn-ghost btn-sm btn-kc-del" data-id="${c.id}">删</button>
                </td>
              </tr>
            `;
          }).join("")
        : '<tr><td colspan="8" class="center muted pad-lg">还没有大V鉴谎记录，输入 @账号 或粘贴一段帖子试试！</td></tr>';
      body.querySelectorAll(".btn-kc-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
      body.querySelectorAll(".btn-kc-del").forEach((b) => b.addEventListener("click", async () => {
        await apiDelete(`/api/kol/calls/${b.dataset.id}`);
        loadKolCenter();
      }));
    }
  };

  const renderKolAuditResult = (d) => {
    lastKolAuditData = d;
    const area = $("kolResultArea");
    if (!area) return;
    area.classList.remove("hidden");
    const checksHtml = (d.checks || []).map((c) => `
      <div class="kol-check-item st-${escapeHtml(c.status)}">
        <div class="kol-check-top">
          <span>${escapeHtml(c.title)}</span>
          <span class="small">${escapeHtml(c.badge)}</span>
        </div>
        <div class="muted">${escapeHtml(c.detail)}</div>
      </div>
    `).join("");
    const syms = d.symbols || [];
    const symRows = syms.length
      ? syms.map((s, idx) => {
          const etf = Boolean(s.is_etf);
          const stanceTxt = s.claimed_stance === "BEAR" ? "看空/卖" : (s.claimed_stance === "BULL" ? "看多/买" : "观察");
          return `
            <tr>
              <td><strong>${escapeHtml(s.name)}</strong> <span class="tag ${etf ? "tag-etf" : "tag-stock"}">${etf ? "ETF" : "A股"}</span><div class="muted small">${escapeHtml(s.code)} · ${stanceTxt}</div></td>
              <td class="num col-nowrap"><strong>¥${fmtPrice(s.last_price, etf)}</strong><div class="small ${pctClass(s.last_pct)}">${fmtPct(s.last_pct)}</div></td>
              <td class="num small col-nowrap"><strong>¥${Number(s.min_lot_cost || 0).toFixed(0)}</strong><div class="muted">近5日 ${fmtPct(s.ret_5d || 0)}</div></td>
              <td class="col-nowrap"><span class="pill ${actionPillClass(s.action)}">${escapeHtml(s.badge)}</span></td>
              <td class="col-nowrap"><span class="pill ${escapeHtml(s.follow_pill || "pill-wait")}">${escapeHtml(s.follow_verdict)}</span></td>
              <td class="reason-wrap">${escapeHtml(s.follow_advice)}</td>
              <td class="num small col-nowrap">止 ¥${fmtPrice(s.stop_loss, etf)}<div class="muted">标 ¥${fmtPrice(s.target_price, etf)}</div></td>
              <td class="center action-cell">
                <button class="btn btn-primary btn-sm btn-ks-buy" data-idx="${idx}">核对计划</button>
                <button class="btn btn-secondary btn-sm btn-ks-view" data-code="${escapeHtml(s.code)}">看图</button>
              </td>
            </tr>
          `;
        }).join("")
      : '<tr><td colspan="8" class="center muted pad-lg">未从文本中识别到有效的 6 位 A 股/ETF 代码或常见 ETF 简称（可补上代码再试）。</td></tr>';

    area.innerHTML = `
      <div class="card pad-card">
        <div class="kol-trust-banner level-${escapeHtml(d.trust_level)}">
          <div style="display:flex;align-items:center;gap:12px">
            <div class="kol-score-circle">${d.trust_score}<small>可信分</small></div>
            <div>
              <div style="font-size:15px;font-weight:800">@${escapeHtml(d.handle)} · ${escapeHtml(d.trust_verdict)}</div>
              <div class="muted small mt-4">已审计 ${d.post_count} 条内容 ｜ 提取 ${syms.length} 只标的 ｜ ${d.saved_calls ? `已自动记入打假台账 ${d.saved_calls} 条` : "未产生新台账记录"}</div>
            </div>
          </div>
          <button id="btnAiAuditKol" class="btn btn-ai btn-sm">🤖 叠加 AI 识破套路</button>
        </div>
        <div id="kolAiAuditBox" class="kol-ai-out hidden"></div>
        <div class="kol-checks-grid">${checksHtml}</div>
      </div>

      <div class="card table-card mt-10">
        <div class="card-head pad-card-head">
          <h3>🩺 第二关：大V提及标的实时体检 & 反接盘建议</h3>
          <span class="source-pill">自动校验：不追高 + 硬排雷 + 你当前剩余可用现金与仓位上限</span>
        </div>
        <table class="data-table">
          <thead>
            <tr>
              <th>标的 / 立场</th>
              <th class="num">现价 / 涨跌</th>
              <th class="num">1手门槛 / 近5日</th>
              <th>本机三关灯</th>
              <th>跟单结论</th>
              <th>大白话防接盘建议</th>
              <th class="num">止损 / 目标</th>
              <th class="center">操作</th>
            </tr>
          </thead>
          <tbody>${symRows}</tbody>
        </table>
      </div>
    `;
    area.querySelectorAll(".btn-ks-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
    area.querySelectorAll(".btn-ks-buy").forEach((b) => b.addEventListener("click", () => {
      const s = syms[Number(b.dataset.idx)];
      openPlan(s.code);
    }));
    const aiBtn = $("btnAiAuditKol");
    if (aiBtn) {
      aiBtn.addEventListener("click", async () => {
        const out = $("kolAiAuditBox");
        out.classList.remove("hidden");
        out.textContent = "🤖 反诈鉴谎官正在深度拆解推文话术…";
        const r = await apiPost("/api/llm/kol-audit", {
          handle: d.handle,
          posts_text: (d.raw_posts_preview || []).map((p) => `[${p.post_time}] ${p.text}`).join("\n---\n"),
          audit_summary: `${d.trust_score}分 ${d.trust_verdict}；` + (d.checks || []).map((c) => `${c.title}:${c.badge}`).join("，"),
          symbols_summary: (d.symbols || []).map((s) => `${s.name}(${s.code}) ${s.follow_verdict} ${s.follow_advice}`).join("\n"),
          model_id: getSelectedModelId("quickModelPick"),
        });
        if (r.ok) out.textContent = r.content;
        else { out.textContent = "❌ " + (r.error || "AI 鉴谎失败"); if (r.need_config) openConfigCenter("llm"); }
      });
    }
  };

  const loadKolCenter = async () => {
    try {
      const r = await apiGet("/api/kol/list");
      const xs = r.x_status || {};
      const pill = $("kolXStatusPill");
      if (pill) {
        pill.textContent = xs.connected ? `X：✅ 已连（${xs.mode}）` : "X：未连接（可用粘贴模式）";
        pill.className = `tag ${xs.connected ? "pill-buy" : "tag-neutral"}`;
      }
      renderKolWatchChips(r.kols || []);
      renderKolLedger(r.ledger || {});
    } catch (err) {
      showToast("加载大V鉴谎台账失败：" + err.message, "error");
    }
  };

  let kolFetchPlatform = "x";
  document.querySelectorAll("#kolPlatformGroup .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#kolPlatformGroup .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    kolFetchPlatform = c.dataset.plat;
    if ($("kolHandleInput")) {
      $("kolHandleInput").placeholder = kolFetchPlatform === "weibo" ? "输入微博关键词（如 A股 ETF 实盘）或数字 UID" : "输入 X 账号（如 @handle）或关键词（如 A股 ETF 实盘）";
    }
  }));
  document.querySelectorAll(".btn-kol-quick-search").forEach((b) => b.addEventListener("click", () => {
    kolFetchPlatform = b.dataset.plat;
    document.querySelectorAll("#kolPlatformGroup .chip").forEach((x) => x.classList.toggle("active", x.dataset.plat === kolFetchPlatform));
    if ($("kolHandleInput")) $("kolHandleInput").value = b.dataset.q;
    fetchAndAuditKol(b.dataset.q);
  }));
  if ($("btnToggleKolAuth")) $("btnToggleKolAuth").addEventListener("click", () => $("kolQuickAuthDrawer").classList.toggle("hidden"));
  const saveKolQuickAuth = async () => {
    const p = {};
    if ($("kaXBearer") && $("kaXBearer").value.trim()) p.x_bearer_token = $("kaXBearer").value.trim();
    if ($("kaXRss") && $("kaXRss").value.trim()) p.x_rss_base_url = $("kaXRss").value.trim();
    if ($("kaWeiboCk") && $("kaWeiboCk").value.trim()) p.weibo_cookie = $("kaWeiboCk").value.trim();
    if (!Object.keys(p).length) return null;
    const r = await apiPost("/api/datasources/config", p);
    if (r.ok) {
      ["kaXBearer", "kaWeiboCk"].forEach((id) => { if ($(id)) $(id).value = ""; });
      refreshConfigBadge();
      loadKolCenter();
    }
    return r;
  };
  if ($("btnSaveKolAuth")) $("btnSaveKolAuth").addEventListener("click", async () => {
    const r = await saveKolQuickAuth();
    const m = $("kolAuthMsg");
    if (!r) { if (m) m.textContent = "输入框为空（已有配置保持不变）"; return; }
    if (m) { m.textContent = r.ok ? "✅ 已保存到本机 SQLite！" : ("❌ " + (r.error || "失败")); m.className = "small " + (r.ok ? "price-down" : "price-up"); }
  });
  if ($("btnTestKolX")) $("btnTestKolX").addEventListener("click", async () => {
    await saveKolQuickAuth();
    const m = $("kolAuthMsg");
    if (m) { m.textContent = "测试 X 中…"; m.className = "small muted"; }
    const r = await apiPost("/api/datasources/test", { source_id: "x_auth_token" });
    if (m) { m.textContent = r.ok ? r.message : ("❌ " + (r.error || "失败")); m.className = "small " + (r.ok ? "price-down" : "price-up"); }
  });
  if ($("btnTestKolWeibo")) $("btnTestKolWeibo").addEventListener("click", async () => {
    await saveKolQuickAuth();
    const m = $("kolAuthMsg");
    if (m) { m.textContent = "测试微博中…"; m.className = "small muted"; }
    const r = await apiPost("/api/datasources/test", { source_id: "weibo_cookie" });
    if (m) { m.textContent = r.ok ? r.message : ("❌ " + (r.error || "失败")); m.className = "small " + (r.ok ? "price-down" : "price-up"); }
  });

  const fetchAndAuditKol = async (handleArg) => {
    const handle = (handleArg || ($("kolHandleInput") && $("kolHandleInput").value.trim()) || "").replace(/^@/, "");
    if (!handle) { showToast(kolFetchPlatform === "weibo" ? "请输入微博 UID 或主页链接" : "请先输入 X 账号（如 @handle）", "error"); return; }
    const area = $("kolResultArea");
    area.classList.remove("hidden");
    area.innerHTML = `<div class="card pad-card muted center">📡 正在拉取 ${escapeHtml(handle)} 的近期原创观点并执行两关鉴谎与标的体检…</div>`;
    const r = await apiPost("/api/kol/fetch-and-audit", { platform: kolFetchPlatform, handle, limit: 12, save_watchlist: true });
    if (!r.ok) {
      area.innerHTML = `<div class="card pad-card" style="color:#b45309">⚠ ${escapeHtml(r.message || r.error || "拉取失败")}</div>`;
      if (r.need_x_config || r.need_weibo_cookie) $("kolQuickAuthDrawer").classList.remove("hidden");
      return;
    }
    renderKolAuditResult(r);
    renderKolWatchChips(r.kols || []);
    renderKolLedger(r.ledger || {});
  };

  if ($("btnOpenXConfig")) $("btnOpenXConfig").addEventListener("click", () => openConfigCenter("sources"));
  if ($("btnFetchXKol")) $("btnFetchXKol").addEventListener("click", () => fetchAndAuditKol());
  if ($("btnAddKolWatch")) $("btnAddKolWatch").addEventListener("click", async () => {
    const h = $("kolHandleInput").value.trim().replace(/^@/, "");
    if (!h) { showToast("请先输入大V账号", "error"); return; }
    const r = await apiPost("/api/kol/watchlist", { platform: "x", handle: h });
    showToast(r.ok ? r.message : (r.error || "收藏失败"), r.ok ? "ok" : "error");
    if (r.ok) loadKolCenter();
  });
  if ($("btnRefreshKolLedger")) $("btnRefreshKolLedger").addEventListener("click", loadKolCenter);
  if ($("btnAuditKolText")) $("btnAuditKolText").addEventListener("click", async () => {
    const text = $("kolPasteText").value.trim();
    if (!text) { showToast("请先粘贴大V的帖子或观点内容", "error"); return; }
    const area = $("kolResultArea");
    area.classList.remove("hidden");
    area.innerHTML = '<div class="card pad-card muted center">🕵️ 正在执行 6 维真伪鉴谎与真实 K 线标的体检…</div>';
    const r = await apiPost("/api/kol/audit-text", {
      handle: $("kolPasteHandle").value.trim() || "匿名大V",
      platform: $("kolPastePlatform").value || "x",
      post_time: $("kolPasteDate").value || "",
      text,
      save_watchlist: Boolean($("kolPasteHandle").value.trim()),
    });
    if (!r.ok) {
      area.innerHTML = `<div class="card pad-card price-up">❌ ${escapeHtml(r.error || r.message || "鉴谎失败")}</div>`;
      return;
    }
    renderKolAuditResult(r);
    renderKolWatchChips(r.kols || []);
    renderKolLedger(r.ledger || {});
  });
  bindSubtabGroup("holdSubtabs", "htab", "htab-", (k) => {
    loadHoldingSection(k);
  });
  // 全网社交热搜雷达（微博 / 百度 / 头条 / B站 / 抖音）
  let htData = null;
  let htPid = "all";
  const renderHotTrends = () => {
    if (!htData) return;
    if ($("htMeta")) $("htMeta").textContent = `已连通 ${htData.ok_platforms}/${htData.total_platforms} 个平台 ｜ 更新于 ${htData.updated_at}（免登录直连，5 分钟缓存）`;
    const finEl = $("htFinanceTopics");
    const fins = htData.finance_topics || [];
    if (finEl) {
      finEl.innerHTML = fins.length
        ? `<div class="ht-fin-grid">` + fins.map((t) => {
            const cands = [];
            (t.impacts || []).forEach((imp) => (imp.candidates || []).forEach((c) => {
              if (!cands.some((x) => x.code === c.code)) cands.push({ ...c, sector: imp.sector });
            }));
            return `
              <div class="ht-fin-card">
                <div style="display:flex;justify-content:space-between;gap:6px;align-items:flex-start">
                  <a href="${escapeHtml(t.url)}" target="_blank" rel="noopener noreferrer" style="color:#0f172a;font-weight:700;text-decoration:none">${escapeHtml(t.title)}</a>
                  <span class="tag tag-neutral col-nowrap">${escapeHtml(t.platforms.join("·"))}</span>
                </div>
                <div class="muted small mt-4">${escapeHtml(t.anti_chase_tip)}</div>
                <div class="impact-cands mt-6">
                  ${cands.slice(0, 3).map((c) => `<span class="cand-chip"><strong>${escapeHtml(c.name)}</strong><span class="muted">${escapeHtml(c.code)}</span><button class="btn-ht-view" data-code="${escapeHtml(c.code)}">体检</button></span>`).join("")}
                </div>
              </div>
            `;
          }).join("") + `</div>`
        : '<div class="muted small">当前各平台热搜暂无明显 A 股产业链热词。</div>';
      finEl.querySelectorAll(".btn-ht-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
    }
    const listEl = $("htPlatformList");
    const onlyFin = $("htOnlyFinance") ? $("htOnlyFinance").checked : false;
    if (listEl) {
      const plats = (htData.platforms || []).filter((p) => htPid === "all" || p.id === htPid);
      listEl.innerHTML = plats.map((p) => {
        const rows = (p.items || []).filter((it) => !onlyFin || it.is_finance).slice(0, 12);
        return `
          <div class="ht-plat-card">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <strong>${escapeHtml(p.name)}</strong>
              <span class="tag ${p.ok ? "pill-buy" : "tag-neutral"}">${p.ok ? `${p.count} 条` : "暂不可用"}</span>
            </div>
            ${rows.length ? rows.map((it) => `
              <div class="ht-plat-item">
                <div><span class="ht-rank ${it.rank <= 3 ? "top3" : ""}">${it.rank}</span> <a href="${escapeHtml(it.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.title)}</a>${it.is_finance ? ' <span class="tag pill-buy">财经</span>' : ""}</div>
                <span class="muted small col-nowrap">${it.hot_val > 0 ? (it.hot_val >= 10000 ? `${(it.hot_val / 10000).toFixed(0)}w` : it.hot_val) : ""}</span>
              </div>
            `).join("") : `<div class="muted small">${p.ok ? "该筛选下暂无热词" : escapeHtml(p.error || "接口暂未返回")}</div>`}
          </div>
        `;
      }).join("");
    }
  };
  const loadSocialHotTrends = async (forceRefresh = false) => {
    try {
      const r = await apiGet(`/api/hottrend${forceRefresh ? "?refresh=1" : ""}`);
      htData = r.data;
      renderHotTrends();
    } catch (err) {
      if ($("htFinanceTopics")) $("htFinanceTopics").textContent = "加载热搜失败：" + err.message;
    }
  };
  document.querySelectorAll("#htPlatformTabs .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#htPlatformTabs .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    htPid = c.dataset.pid;
    renderHotTrends();
  }));
  if ($("htOnlyFinance")) $("htOnlyFinance").addEventListener("change", renderHotTrends);
  if ($("btnRefreshHottrend")) $("btnRefreshHottrend").addEventListener("click", () => loadSocialHotTrends(true));

  // ==================== v1.0 全渠道情报决策树 ====================
  let treeCacheData = null;
  let treeSelectedBranch = "";

  const renderDecisionTree = () => {
    const d = treeCacheData;
    if (!d) return;
    if ($("treeExecSummary")) $("treeExecSummary").textContent = d.executive_summary || "";
    if ($("treeMeta")) $("treeMeta").textContent = `更新于 ${String(d.generated_at || "").slice(11, 19)}`;

    const branches = d.branches || [];
    const selBranchObj = branches.find((b) => b.branch_id === treeSelectedBranch) || null;
    const activeChIds = selBranchObj ? new Set(selBranchObj.channel_ids || []) : null;
    if ($("btnTreeResetFilter")) $("btnTreeResetFilter").classList.toggle("hidden", !selBranchObj);

    // ① 5 渠道卡片
    const chEl = $("treeChannelsGrid");
    if (chEl) {
      chEl.innerHTML = (d.channels || []).map((ch) => {
        const dimCls = activeChIds && !activeChIds.has(ch.id) ? " is-dim" : "";
        const hiHtml = (ch.highlights || []).slice(0, 4).map((h) => {
          const inner = h.url ? `<a href="${escapeHtml(h.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(h.title)}</a>` : escapeHtml(h.title);
          return `<div class="tree-ch-item" title="${escapeHtml(h.title)}">${inner}</div>`;
        }).join("");
        return `
          <div class="tree-ch-card ${ch.ok ? "" : "is-off"}${dimCls}">
            <div class="tree-ch-head">
              <span>${ch.icon} ${escapeHtml(ch.name)}</span>
              <span class="tag ${ch.ok ? "pill-buy" : "tag-neutral"}">${escapeHtml(ch.status_badge)}</span>
            </div>
            ${hiHtml || '<div class="muted small">暂无数据</div>'}
          </div>
        `;
      }).join("");
    }

    // ② 共振枝干卡片
    const brEl = $("treeBranchesGrid");
    if (brEl) {
      brEl.innerHTML = branches.length
        ? branches.map((b) => {
            const selCls = treeSelectedBranch === b.branch_id ? " is-selected" : "";
            const dirCls = b.direction === "偏空" ? "pill-forbid" : "pill-buy";
            const chPills = (b.channel_names || []).map((cn) => `<span class="tag tag-etf">${escapeHtml(cn)}</span>`).join(" ");
            const pts = (b.summary_points || []).slice(0, 2).map((p) => `<div class="small muted" style="margin-top:3px">• [${escapeHtml(p.channel)}] ${escapeHtml(p.title)}</div>`).join("");
            return `
              <div class="tree-branch-card${selCls}" data-bid="${escapeHtml(b.branch_id)}">
                <div class="tree-branch-top">
                  <strong>${escapeHtml(b.sector)}</strong>
                  <span class="tag ${dirCls}">${escapeHtml(b.direction)} · ${b.resonance_count}渠道共振</span>
                </div>
                <div>${chPills}</div>
                ${pts}
              </div>
            `;
          }).join("")
        : '<div class="card pad-card muted small">当前各渠道暂无显著行业共振主题。</div>';
      brEl.querySelectorAll(".tree-branch-card").forEach((card) => card.addEventListener("click", () => {
        treeSelectedBranch = treeSelectedBranch === card.dataset.bid ? "" : card.dataset.bid;
        renderDecisionTree();
      }));
    }

    // ③ 量化分析漏斗
    const fn = d.funnel || {};
    if ($("treeFunnelBar")) {
      $("treeFunnelBar").innerHTML = `
        <span class="tree-f-step">候选 ${fn.total_candidates || 0}</span>
        <span>➔</span>
        <span class="tree-f-step">买得起 ${fn.pass_budget || 0}</span>
        <span>➔</span>
        <span class="tree-f-step">过三关 ${fn.pass_3gate || 0}</span>
        <span>➔</span>
        <span class="tree-f-step">无硬雷 ${fn.pass_risk || 0}</span>
        <span>➔</span>
        <span class="tree-f-step final">🟢 可执行 ${fn.final_actionable || 0}</span>
      `;
    }
    const filterFn = (x) => !selBranchObj || (x.source_branches || []).includes(selBranchObj.sector);
    const analyzedRows = (d.analyzed || []).filter(filterFn);
    const tb = $("treeAnalysisBody");
    if (tb) {
      const dotHtml = (f) => f ? `<span class="tf-dot ${escapeHtml(f.status)}" title="${escapeHtml(f.detail)}">${f.status === "pass" ? "✓" : (f.status === "warn" ? "!" : "✕")}</span>` : "--";
      tb.innerHTML = analyzedRows.length
        ? analyzedRows.map((x, idx) => {
            const etf = Boolean(x.is_etf);
            const fm = {};
            (x.filters || []).forEach((f) => { fm[f.key] = f; });
            return `
              <tr>
                <td><strong>${escapeHtml(x.name)}</strong> <span class="tag ${etf ? "tag-etf" : "tag-stock"}">${etf ? "ETF" : "A股"}</span><div class="muted small">${escapeHtml(x.code)} · ${escapeHtml((x.source_branches || []).join("/"))}</div></td>
                <td class="num col-nowrap"><strong>¥${fmtPrice(x.last_price, etf)}</strong><div class="small ${pctClass(x.last_pct)}">${fmtPct(x.last_pct)}</div></td>
                <td class="num small col-nowrap">¥${Number(x.min_lot_cost || 0).toFixed(0)}</td>
                <td class="center">${dotHtml(fm.budget)}</td>
                <td class="center">${dotHtml(fm.gate)}</td>
                <td class="center">${dotHtml(fm.risk)}</td>
                <td class="center">${dotHtml(fm.resonance)}</td>
                <td class="reason-wrap">${escapeHtml(x.why || "")}</td>
                <td class="center action-cell">
                  <button class="btn btn-primary btn-sm btn-tr-buy" data-code="${escapeHtml(x.code)}" data-name="${escapeHtml(x.name)}" data-price="${x.last_price}" data-sl="${x.stop_loss}" data-qty="${x.suggested_qty || 100}">核对计划</button>
                  <button class="btn btn-secondary btn-sm btn-tr-view" data-code="${escapeHtml(x.code)}">看图</button>
                </td>
              </tr>
            `;
          }).join("")
        : '<tr><td colspan="9" class="center muted pad-lg">该枝干暂无关联标的。</td></tr>';
      tb.querySelectorAll(".btn-tr-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
      tb.querySelectorAll(".btn-tr-buy").forEach((b) => b.addEventListener("click", () => openPlan(b.dataset.code)));
    }

    // ④ 最终决策叶子节点（3 列）
    const lv = d.leaves || {};
    const makeCol = (cls, title, arr, emptyTxt) => {
      const filtered = (arr || []).filter(filterFn);
      return `
        <div class="tree-leaf-col ${cls}">
          <strong>${title}（${filtered.length}）</strong>
          ${filtered.length ? filtered.map((x) => {
            const etf = Boolean(x.is_etf);
            return `
              <div class="tree-leaf-item">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                  <strong>${escapeHtml(x.name)} <span class="muted small">${escapeHtml(x.code)}</span></strong>
                  <span class="small col-nowrap">¥${fmtPrice(x.last_price, etf)}</span>
                </div>
                <div class="muted small mt-4">${escapeHtml(x.why || "")}</div>
                <div class="toolbar mt-6">
                  ${cls === "col-actionable" ? `<button class="btn btn-primary btn-sm btn-lf-buy" data-code="${escapeHtml(x.code)}" data-name="${escapeHtml(x.name)}" data-price="${x.last_price}" data-sl="${x.stop_loss}" data-qty="${x.suggested_qty || 100}">核对计划</button>` : ""}
                  <button class="btn btn-secondary btn-sm btn-lf-view" data-code="${escapeHtml(x.code)}">看图体检</button>
                </div>
              </div>
            `;
          }).join("") : `<div class="muted small mt-8">${emptyTxt}</div>`}
        </div>
      `;
    };
    const lvEl = $("treeLeavesGrid");
    if (lvEl) {
      lvEl.innerHTML =
        makeCol("col-actionable", "🟢 可执行 / 重点关注", lv.actionable, "今日暂无同时过 4 关的标的，宁可空着等机会。") +
        makeCol("col-watch", "🟡 等回踩 / 观察", lv.watch, "暂无观察池标的。") +
        makeCol("col-blocked", "🔴 拦截避坑", lv.blocked, "暂无触发红灯/硬雷/超预算拦截标的。");
      lvEl.querySelectorAll(".btn-lf-view").forEach((b) => b.addEventListener("click", () => { state.currentCode = b.dataset.code; switchTab("chart"); }));
      lvEl.querySelectorAll(".btn-lf-buy").forEach((b) => b.addEventListener("click", () => openPlan(b.dataset.code)));
    }
  };

  const loadDecisionTree = async (forceRefresh = false) => {
    if ($("treeExecSummary")) $("treeExecSummary").textContent = "正在并行采集 5 大渠道并运行 4 道量化筛子，请稍候…";
    try {
      const r = await apiGet(`/api/decision-tree${forceRefresh ? "?refresh=1" : ""}`);
      if (r.ok && r.data) {
        treeCacheData = r.data;
        renderDecisionTree();
      }
    } catch (err) {
      if ($("treeExecSummary")) $("treeExecSummary").textContent = "加载决策树失败：" + err.message;
    }
  };
  if ($("btnRefreshTree")) $("btnRefreshTree").addEventListener("click", () => loadDecisionTree(true));
  if ($("btnTreeResetFilter")) $("btnTreeResetFilter").addEventListener("click", () => { treeSelectedBranch = ""; renderDecisionTree(); });
  if ($("btnAiTree")) $("btnAiTree").addEventListener("click", async () => {
    const box = $("treeAiBox");
    box.classList.remove("hidden");
    box.textContent = "🤖 AI 正在根据 4 阶段决策树生成今日总评…";
    const r = await apiPost("/api/llm/decision-tree", { tree: treeCacheData, model_id: getSelectedModelId("quickModelPick") });
    if (r.ok) box.innerHTML = `<strong>🤖 AI 决策树总评（${escapeHtml(r.model_alias || "")}）</strong><div class="mt-4">${escapeHtml(r.content || "").replace(/\n/g, "<br/>")}</div>`;
    else { box.textContent = "❌ " + (r.error || "调用失败"); if (r.need_config) openConfigCenter("llm"); }
  });

  bindSubtabGroup("revSubtabs", "vtab", "vtab-", (k) => {
    if (k==="report") return window.inlineStudio("report");
    if (k === "overview") loadDailyReview(false);
    if (k === "ledger") { loadAiPickHistory(); loadTrackedRecommendations(); }
    if (k === "backtest") { loadHistorical(); if (typeof window.loadStrategyLab === "function") window.loadStrategyLab(); }
    if (k === "research") { loadWatchlist(false); loadHotStocks(state.hotMode, false); }
    if (k === "capabilities") loadCapabilitiesMatrix();
  });
  bindSubtabGroup("researchInnerTabs", "restab", "restab-", (k) => {
    if (k === "hot") { loadWatchlist(false); loadHotStocks(state.hotMode, false); }
    if (k === "hottrend") loadSocialHotTrends(false);
    if (k === "news") renderMarketNews();
  });

  // Tab ① 筛选推荐与紧凑 AI 精选（自动归档）
  document.querySelectorAll("#recStyleGroup .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#recStyleGroup .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    state.recStyle = c.dataset.style;
    if (state.recStyle === "all") {
      state.recAsset = "all";
      document.querySelectorAll("#recAssetGroup .chip").forEach(x => x.classList.toggle("active",x.dataset.asset === "all"));
    }
    if (state.recStyle === "ashare_steady") {
      state.recAsset = "stock";
      document.querySelectorAll("#recAssetGroup .chip").forEach((x) => x.classList.toggle("active", x.dataset.asset === "stock"));
    } else if (state.recStyle === "etf_rotation") {
      state.recAsset = "etf";
      document.querySelectorAll("#recAssetGroup .chip").forEach((x) => x.classList.toggle("active", x.dataset.asset === "etf"));
    }
    loadScreener();
  }));
  document.querySelectorAll("#recAssetGroup .chip").forEach((c) => c.addEventListener("click", () => {
    document.querySelectorAll("#recAssetGroup .chip").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    state.recAsset = c.dataset.asset;
    if (state.recAsset === "stock" && state.recStyle === "etf_rotation") {
      state.recStyle = "ashare_steady";
      document.querySelectorAll("#recStyleGroup .chip").forEach((x) => x.classList.toggle("active", x.dataset.style === "ashare_steady"));
      showToast("已为你切换到「🏛️ 稳健A股精选」", "ok");
    } else if (state.recAsset === "etf" && state.recStyle === "ashare_steady") {
      state.recStyle = "etf_rotation";
      document.querySelectorAll("#recStyleGroup .chip").forEach((x) => x.classList.toggle("active", x.dataset.style === "etf_rotation"));
      showToast("已为你切换到「🏆 稳健ETF轮动」", "ok");
    }
    loadScreener();
  }));
  $("btnRunScreen")?.addEventListener("click", () => loadScreener());
  $("btnRefreshTracked")?.addEventListener("click", () => loadTrackedRecommendations());
  $("btnAiPick")?.addEventListener("click", async () => {
    const box = $("aiPickBox");
    box.classList.remove("hidden");
    box.innerHTML = "🤖 正在复核候选，请稍候…";
    const rev = state.screenRev;
    const res = await apiPost("/api/llm/pick", {
      style: state.recStyle,
      asset_type: state.recAsset,
      budget: state.usableBudget, profile:state.profile,
      model_id: getSelectedModelId("quickModelPick"),
    });
    if (rev !== state.screenRev) return;
    if (res.ok) {
      renderCompactAiPickBox(res);
      loadAiPickHistory();
      showToast("已将今日 AI 精选存入历史记录！", "ok");
    } else {
      box.textContent = "❌ " + (res.error || "调用失败");
      if (res.need_config) openConfigCenter("llm");
    }
  });

  // Tab 4 复盘与新闻
  $("btnRefreshReview").addEventListener("click", () => loadDailyReview(true));
  $("btnAiReview").addEventListener("click", async () => {
    const box = $("aiReviewBox");
    box.classList.remove("hidden");
    box.textContent = "🤖 正在生成今日休市 AI 复盘总结，请稍候…";
    const res = await apiPost("/api/llm/review", {});
    if (res.ok) box.textContent = res.content;
    else { box.textContent = "❌ " + (res.error || "调用失败"); if (res.need_config) openConfigCenter("llm"); }
  });
  document.querySelectorAll("#newsFilterGroup .chip").forEach((chip) => chip.addEventListener("click", () => {
    document.querySelectorAll("#newsFilterGroup .chip").forEach((c) => c.classList.remove("active"));
    chip.classList.add("active");
    state.newsFilter = chip.dataset.filter;
    renderMarketNews();
  }));
  $("btnSaveDiary").addEventListener("click", async () => {
    const res = await apiPost("/api/review/diary", {
      review_date: $("diaryDateTag").textContent,
      no_chase: $("diaryNoChase").checked, no_dip: $("diaryNoDip").checked,
      focus_codes: $("diaryFocus").value.trim(), note: $("diaryNote").value.trim(),
    });
    if (res.ok) { showToast(res.message, "ok"); renderDiaryHistory(res.history || []); }
  });

  // 下单 / 持仓 / 急停 / 账本
  $("btnEmergency").addEventListener("click", async () => {
    const res = await apiPost("/api/risk/emergency-stop", {});
    if (res.ok) {
      applyEmergencyUI(res.risk_config);
      if (state.activeTab === "plan") $("btnRefreshPlanHub").click();
      if (state.activeTab === "recommend") loadScreener();
      showToast(res.message, res.risk_config.emergency_stop ? "error" : "ok");
      if (state.activeTab === "chart") loadChartView(state.currentCode, state.currentPeriod, false);
    }
  });
  $("btnBuySubmit")?.addEventListener("click", async () => {
    const data = state.currentAnalysis; if (!data) return;
    const res = await apiPost("/api/broker/order", {
      code: data.code, name: data.name, is_etf: data.is_etf, side: "BUY",
      qty: Math.floor(Number($("buyQty").value || 0)), price: data.decision.last_price,
      stop_loss: Number($("buyStopLoss").value || 0),
      signal_type: (data.decision.plan && data.decision.plan.signal_type) || "manual",
      reason: data.decision.headline,
    });
    showToast(res.ok ? res.message : (res.error || "下单失败"), res.ok ? "ok" : "error");
    if (res.ok) loadChartView(state.currentCode, state.currentPeriod, false);
  });
  $("btnSellAll")?.addEventListener("click", async () => {
    const data = state.currentAnalysis, pm = data && data.paper_position;
    if (!pm || pm.avail_qty <= 0) return;
    const res = await apiPost("/api/broker/order", { code: data.code, name: data.name, is_etf: data.is_etf, side: "SELL", qty: pm.avail_qty, price: data.decision.last_price, reason: pm.net_pnl > 0 ? "一键落袋为安" : "纪律卖出/止损" });
    showToast(res.ok ? res.message : (res.error || "卖出失败"), res.ok ? "ok" : "error");
    if (res.ok) loadChartView(state.currentCode, state.currentPeriod, false);
  });
  $("btnSellHalf")?.addEventListener("click", async () => {
    const data = state.currentAnalysis, pm = data && data.paper_position;
    const half = pm ? Math.floor(pm.avail_qty / 200) * 100 : 0;
    if (half < 100) { showToast("可卖不足 200 股", "error"); return; }
    const res = await apiPost("/api/broker/order", { code: data.code, name: data.name, is_etf: data.is_etf, side: "SELL", qty: half, price: data.decision.last_price, reason: "卖一半落袋锁利" });
    showToast(res.ok ? res.message : (res.error || "卖出失败"), res.ok ? "ok" : "error");
    if (res.ok) loadChartView(state.currentCode, state.currentPeriod, false);
  });
  $("btnRaiseBE")?.addEventListener("click", async () => {
    const data = state.currentAnalysis; if (!data) return;
    const res = await apiPost("/api/broker/raise-breakeven", { code: data.code, price: data.decision.last_price });
    showToast(res.ok ? res.message : (res.error || "操作失败"), res.ok ? "ok" : "error");
    if (res.ok) loadChartView(state.currentCode, state.currentPeriod, false);
  });
  $("btnNextDay").addEventListener("click", async () => { const r = await apiPost("/api/broker/next-day", {}); if (r.ok) { showToast(r.message, "ok"); loadBrokerState(); } });
  $("btnResetAccount").addEventListener("click", async () => {
    if (!confirm("确定重置模拟盘回 100,000.00 元？")) return;
    const r = await apiPost("/api/broker/reset", {}); if (r.ok) { showToast(r.message, "ok"); loadBrokerState(); }
  });
  $("btnRunAutopilot").addEventListener("click", async () => {
    $("autopilotStatus").textContent = "巡检中…";
    const res = await apiPost("/api/autopilot/run", {});
    $("autopilotStatus").textContent = res.ran_at ? `上次运行：${res.ran_at}` : "";
    $("autopilotLog").innerHTML = `<div class="small"><strong>${escapeHtml(res.message || "")}</strong></div>` + (res.actions || []).map((a) => `<div class="ap-row"><span class="ap-tag ap-${escapeHtml(a.event)}">${escapeHtml(a.event)}</span><span><strong>${escapeHtml(a.name)} (${escapeHtml(a.code)})</strong>：${escapeHtml(a.detail)}</span></div>`).join("");
    showToast(res.message, res.ok ? "ok" : "error");
    loadBrokerState();
  });
  $("btnSaveRisk").addEventListener("click", async () => {
    const res = await apiPost("/api/risk/config", {
      max_single_pos_pct: Number($("cfgMaxPosPct").value || 20) / 100,
      max_single_order_yuan: Number($("cfgMaxOrderYuan").value || 20000),
      max_daily_loss_pct: Number($("cfgMaxDailyLoss").value || 2) / 100,
      duplicate_cooldown_sec: Number($("cfgCooldown").value || 60),
      default_stop_loss_pct: Number($("cfgDefaultSL").value || 3),
      min_take_profit_pct: Number($("cfgMinTP").value || 1),
      enforce_gate: $("cfgEnforceGate").checked,

    });
    if (res.ok) { applyEmergencyUI(res.risk_config); showToast(res.message, "ok"); }
  });
  $("btnTestQmt").addEventListener("click", async () => {
    await apiPost("/api/risk/config", { qmt_bridge_url: $("cfgQmtUrl").value.trim(), qmt_bridge_token: $("cfgQmtToken").value.trim() });
    const res = await apiPost("/api/broker/qmt-test", {});
    $("qmtTestMsg").textContent = res.message || "";
    $("qmtTestMsg").className = "small " + (res.ok ? "price-down" : "price-up");
  });

  // 一站式配置中心弹窗事件
  $("btnConfigCenter").addEventListener("click", () => openConfigCenter(state.activeCfgTab || "budget"));
  $("btnCloseConfig").addEventListener("click", () => $("configModal").classList.add("hidden"));
  $("configModal").querySelector(".modal-backdrop").addEventListener("click", () => $("configModal").classList.add("hidden"));
  document.querySelectorAll("#cfgSubtabs .cfg-subtab").forEach((b) => b.addEventListener("click", () => switchConfigSubtab(b.dataset.ctab)));
  document.querySelectorAll(".cfg-ov-card").forEach((c) => c.addEventListener("click", () => switchConfigSubtab(c.dataset.jump)));

  $("btnSaveBudgetCenter").addEventListener("click", async () => {
    const res = await apiPost("/api/risk/config", {
      real_one_lot: $("realOneLot").checked,
      real_position_limits: $("manualLimits").checked ? {single:+$("realSingle").value,total:+$("realTotal").value} : null,
      usable_budget: Math.max(0, Number($("ccBudget").value || 0)),
      default_stop_loss_pct: Math.max(0, Number($("ccStopLoss").value || 0)),
      breakeven_trigger_pct: Math.max(0, Number($("ccBeTrigger").value || 0)),
      min_take_profit_pct: Math.max(0, Number($("ccMinTp").value || 0)),
    });
    if (res.ok) {
      applyEmergencyUI(res.risk_config);
      showToast("资金与风控参数已保存", "ok");
      chooseProfile(state.profile);
      if (state.activeTab === "plan") $("btnRefreshPlanHub").click();
      if (state.activeTab === "recommend") loadScreener();
    } else showToast(res.error,"error");
  });

  $("llmProvider").addEventListener("change", () => {
    const pid = $("llmProvider").value;
    const preset = ((state.llmConfig && state.llmConfig.presets) || []).find((p) => p.id === pid);
    if (preset && preset.id !== "custom") {
      $("llmBaseUrl").value = preset.base_url;
      $("llmModel").value = preset.model;
    }
    renderLlmGuideCard();
  });
  $("btnResetModelForm").addEventListener("click", () => {
    $("llmEditId").value = "";
    $("llmAlias").value = "";
    $("llmApiKey").value = "";
    $("llmApiKey").placeholder = "粘贴 API Key（Ollama 免填）";
    $("llmFormTitle").textContent = "➕ 添加新模型";
    $("btnResetModelForm").classList.add("hidden");
  });
  $("btnSaveLlmModel").addEventListener("click", async () => {
    const res = await apiPost("/api/llm/models", {
      id: $("llmEditId").value.trim(),
      alias: $("llmAlias").value.trim(),
      provider: $("llmProvider").value,
      base_url: $("llmBaseUrl").value.trim(),
      model: $("llmModel").value.trim(),
      api_key: $("llmApiKey").value.trim(),
      set_active: $("llmSetActive").checked,
    });
    if (res.ok) {
      state.llmConfig = res.data;
      $("llmEditId").value = "";
      $("llmAlias").value = "";
      $("llmApiKey").value = "";
      $("llmFormTitle").textContent = "➕ 添加新模型";
      $("btnResetModelForm").classList.add("hidden");
      renderLlmModelsList(res.data);
      refreshConfigBadge();
      showToast(res.message, "ok");
    }
  });

  $("btnSaveSources").addEventListener("click", async () => {
    const r = await saveDatasourcesFromInputs();
    showToast(r.message || "已保存", r.ok ? "ok" : "error");
    refreshConfigBadge();
  });

  $("dsNotifyType").addEventListener("change", renderNotifyGuideSteps);
  $("btnSaveNotify").addEventListener("click", async () => {
    const payload = { notify_type: $("dsNotifyType").value };
    const wh = $("dsNotifyWebhook").value.trim();
    if (wh) payload.notify_webhook_url = wh;
    const r = await apiPost("/api/datasources/config", payload);
    if (r.ok) {
      state.dsConfig = r.data;
      $("dsNotifyWebhook").value = "";
      if (r.data.has_notify) {
        $("dsNotifyWebhook").placeholder = `已保存：${r.data.notify_webhook_url_masked}（留空保持不变）`;
        $("notifyStatusTag").textContent = "✅ 已配置";
        $("notifyStatusTag").className = "tag pill-buy";
      }
      refreshConfigBadge();
      showToast("推送配置已保存", "ok");
    }
  });
  $("btnTestNotify").addEventListener("click", async () => {
    const wh = $("dsNotifyWebhook").value.trim();
    const payload = { notify_type: $("dsNotifyType").value };
    if (wh) payload.notify_webhook_url = wh;
    await apiPost("/api/datasources/config", payload);
    $("notifyTestStatus").textContent = "正在发送测试消息…";
    const r = await apiPost("/api/datasources/test", { source_id: "notify" });
    $("notifyTestStatus").textContent = r.ok ? r.message : ("❌ " + (r.error || "推送失败"));
    $("notifyTestStatus").className = "small " + (r.ok ? "price-down" : "price-up");
    refreshConfigBadge();
  });

  $("btnSavePrompts").addEventListener("click", async () => {
    if (state.llmConfig) state.llmConfig.prompts[state.activePromptKey] = $("promptEditor").value;
    const res = await apiPost("/api/llm/config", { prompts: (state.llmConfig && state.llmConfig.prompts) || {} });
    if (res.ok) { state.llmConfig = res.data; showToast("5 套提示词已保存", "ok"); }
  });
  $("btnResetPrompts").addEventListener("click", async () => {
    const res = await apiPost("/api/llm/config", { reset_prompts: true });
    if (res.ok) {
      state.llmConfig = res.data;
      $("promptEditor").value = (res.data.prompts || {})[state.activePromptKey] || "";
      showToast("已恢复全部默认提示词", "ok");
    }
  });

  // 其他弹窗
  $("btnGlossary").addEventListener("click", () => openGlossary());
  $("btnCloseGlossary").addEventListener("click", () => $("glossaryModal").classList.add("hidden"));
  $("glossaryModal").querySelector(".modal-backdrop").addEventListener("click", () => $("glossaryModal").classList.add("hidden"));
  $("btnCloseAiNews").addEventListener("click", () => $("aiNewsModal").classList.add("hidden"));
  $("aiNewsModal").querySelector(".modal-backdrop").addEventListener("click", () => $("aiNewsModal").classList.add("hidden"));

  bindAutoTradeEvents();
  let resizeRaf = 0;
  window.addEventListener("resize", () => {
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(() => {
      resizeRaf = 0;
      resizeActiveCharts();
    });
  });
}

async function loadAutoTradeStatus() {
  const statusEl = $("atStatusLine");
  if (!statusEl) return;
  statusEl.textContent = "正在读取托管状态…";
  try {
    const res = await apiGet("/api/autotrade/status");
    if (!res.ok) throw new Error(res.error || "读取失败");
    renderAutoTradePanel(res.data);
  } catch (e) {
    statusEl.textContent = "加载失败：" + e.message;
  }
}

function renderAutoTradePanel(d) {
  if (!d) return;
  const engLabel = d.active_engine === "qmt" ? "🪟 QMT桥接实盘" : "🧪 模拟盘托管";
  const tradingTxt = d.in_trading_time ? "🟢 盘中交易时段" : "⚪ 非交易时段（仅可演练/预设条件单）";
  const onTxt = d.emergency_stop ? "已急停" : !d.enabled ? "已暂停" : d.in_trading_time ? "运行中" : "已启用 · 休市等待";
  $("btnAtToggle").dataset.enabled = String(d.enabled);
  $("paperSummary").textContent = onTxt + " · " + strategyName(d.auto_strategy) + " · 每 " + d.auto_interval_sec + " 秒扫描 · 本金 " + fmtMoney(d.account.initial_cash);
  loadTimers(true);
  const lastTxt = d.last_run_at ? `｜上次执行：${d.last_run_at}` : "";
  $("atStatusLine").innerHTML = `状态：<strong>${onTxt}</strong> ｜ 引擎：<strong>${engLabel}</strong> ｜ ${tradingTxt} ｜ 模拟可用现金：<strong>¥${Number(d.account?.cash || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong>（总资产 ¥${Number(d.paper_equity || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}）${escapeHtml(lastTxt)}`;
  if (typeof window.refreshAutoTradeExtras === "function") window.refreshAutoTradeExtras(d);

  const btnT = $("btnAtToggle");
  if (btnT) {
    btnT.textContent = d.enabled ? "⏸ 暂停自动托管" : "▶ 开启自动托管";
    btnT.className = d.enabled ? "btn btn-danger btn-sm" : "btn btn-primary btn-sm";
  }
  if ($("atFeeProfile")) $("atFeeProfile").value = d.broker_fee_profile || "datong_etf_free5";
  if ($("atStrategy")) $("atStrategy").value = d.auto_strategy || "etf_rotation";
  if (![...$("atInterval").options].some(o=>Number(o.value)===d.auto_interval_sec)) $("atInterval").add(new Option("每 "+d.auto_interval_sec+" 秒",d.auto_interval_sec));
  $("atInterval").value = String(d.auto_interval_sec || 300);
  $("openingHint").textContent = "每日模拟开仓 · " + (d.auto_max_daily_buys ? d.auto_max_daily_buys+" 笔" : "不限");
  if ($("atBrokerMode")) $("atBrokerMode").value = d.broker_mode || "paper";
  if ($("atQmtUrl")) $("atQmtUrl").value = d.qmt_bridge_url || "";
  if ($("atFeeBadge")) $("atFeeBadge").textContent = d.broker_fee_label || "大同证券（ETF免5）";

  // 5 道保险丝状态条
  const fuseEl = $("atFuseStrip");
  if (fuseEl) {
    fuseEl.innerHTML = (d.fuses || []).map((f) =>
      `<span class="at-fuse-pill ${f.ok ? "" : "bad"}">${f.ok ? "✅" : "🛑"} ${escapeHtml(f.label)}：${escapeHtml(f.value)}</span>`
    ).join("");
  }

  // 条件单表格
  const condBody = $("atCondBody");
  if (condBody) {
    const typeLbl = { STOP_LOSS: "🔴 硬止损", TRAIL_PROFIT: "📈 回落止盈", BUY_LIMIT: "🟢 低吸买入" };
    const statusLbl = {
      active: "⏳ 监控中",
      claimed: "🔒 正在认领执行",
      partial: "🟡 部分成交·余量在途",
      partial_cancelled: "模拟部分成交 · 余量已撤",
      submitted: "📤 已报单·待成交回报",
      triggered: "✅ 已成交触发",
      dry_run: "🧪 演练成功·未报单",
      uncertain: "⚠️ 回执未知·已冻结",
      needs_review: "🟠 待人工复核（当前不执行）",
      archived: "📦 已归档·旧周期",
      cancelled: "⚪ 已撤",
    };
    const rows = d.condition_orders || [];
    condBody.innerHTML = rows.length ? rows.map((o) => {
      const prec = o.is_etf ? 3 : 2;
      const trig = Number(o.trigger_price || 0).toFixed(prec);
      const trailInfo = o.order_type === "TRAIL_PROFIT" ? `（回落 ${Number(o.trail_pct || 0).toFixed(1)}%）` : "";
      const lp = o.last_price ? `¥${Number(o.last_price).toFixed(prec)}` : "--";
      const pk = o.peak_price ? ` / 峰¥${Number(o.peak_price).toFixed(prec)}` : "";
      const filledQ = Number(o.filled_qty || 0);
      const remQ = Number(o.remaining_qty || 0);
      const qtyExtra = (filledQ > 0 || (remQ > 0 && remQ !== Number(o.qty || 0)))
        ? `<div class="muted small">已成 ${filledQ} / 余 ${remQ}</div>`
        : "";
      return `
        <tr>
          <td><strong>${escapeHtml(o.name)}</strong><div class="muted small">${escapeHtml(o.code)}</div></td>
          <td>${escapeHtml(typeLbl[o.order_type] || o.order_type)}${escapeHtml(trailInfo)}</td>
          <td class="num">¥${trig}</td>
          <td class="num">${lp}${pk}</td>
          <td class="num">${o.qty}${qtyExtra}</td>
          <td><div><strong>${escapeHtml(statusLbl[o.status] || o.status)}</strong></div><div class="muted small">${escapeHtml(o.result_msg || o.note || "")}</div></td>
          <td class="center"><button class="btn btn-secondary btn-xs at-del-cond" data-id="${o.id}">删除</button></td>
        </tr>
      `;
    }).join("") : `<tr><td colspan="7" class="center muted pad-lg">暂无条件单，自动买入成交后也会自动为你挂载止损+回落止盈单。</td></tr>`;
    condBody.querySelectorAll(".at-del-cond").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const r = await apiDelete(`/api/condition-orders/${btn.getAttribute("data-id")}`);
        if (r.ok) { showToast("已删除条件单", "ok"); loadAutoTradeStatus(); }
      });
    });
  }

  // 审计日志
  const logsBody = $("atLogsBody");
  if (logsBody) {
    const logs = d.logs || [];
    logsBody.innerHTML = logs.length ? logs.map((l) => `
      <tr>
        <td class="col-nowrap small muted">${escapeHtml(l.created_at)}</td>
        <td><span class="tag ${l.event === "BUY" ? "tag-etf" : (["BLOCKED", "ERROR", "UNCERTAIN", "STALE", "RECONCILE_BLOCK"].includes(l.event) ? "tag-risk" : "tag-neutral")}">${escapeHtml(l.event)}</span></td>
        <td class="col-nowrap">${escapeHtml(l.name || l.code || "-")}</td>
        <td class="col-nowrap small">${escapeHtml(l.mode === "qmt" ? "QMT" : "模拟盘")}</td>
        <td class="reason-wrap">${escapeHtml(l.detail)}</td>
      </tr>
    `).join("") : `<tr><td colspan="5" class="center muted pad-lg">暂无托管日志。</td></tr>`;
  }
}

function bindAutoTradeEvents() {
  if (!$("btnAtRefresh")) return;
  $("btnAtRefresh").addEventListener("click", () => loadAutoTradeStatus());
  $("btnAtToggle").addEventListener("click", async () => {
    const r = await apiPost("/api/autotrade/toggle", {enabled:$("btnAtToggle").dataset.enabled !== "true"});
    showToast(r.message || (r.ok ? "已切换" : r.error), r.ok ? "ok" : "err");
    loadAutoTradeStatus();
  });
  $("btnAtRunNow").addEventListener("click", async () => {
    const btn = $("btnAtRunNow");
    btn.disabled = true;
    btn.textContent = "巡检执行中…";
    try {
      const r = await apiPost("/api/autotrade/run-now", { include_strategy: true });
      showToast(r.message || r.error || "执行完成", r.ok ? "ok" : "err");
      if (r.status) renderAutoTradePanel(r.status);
      else loadAutoTradeStatus();
    } finally {
      btn.disabled = false;
      btn.textContent = "⚡ 立即巡检并执行一轮";
    }
  });
  $("btnAtSaveCfg").addEventListener("click", async () => {
    const r = await apiPost("/api/risk/config", {
      broker_fee_profile: $("atFeeProfile").value,
      auto_strategy: $("atStrategy").value,
      auto_interval_sec: Number($("atInterval").value),

    });
    showToast(r.ok ? "托管设置与券商费率已保存（立即生效）" : (r.error || "保存失败"), r.ok ? "ok" : "err");
    loadAutoTradeStatus();
    if (state.activeTab === "holdings") loadHoldingsCoach();
  });
  document.querySelectorAll(".at-cap-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cap = Number(btn.getAttribute("data-cap") || 10000);
      if (!confirm(`确定将模拟盘本金重置为 ¥${cap.toLocaleString()} 吗？\n（仅重置模拟盘并自动归档旧模拟周期条件单，绝不影响你的实盘自记持仓和配置！）`)) return;
      const r = await apiPost("/api/autotrade/reset-capital", { initial_cash: cap });
      showToast(r.message || r.error, r.ok ? "ok" : "err");
      loadAutoTradeStatus();
    });
  });
  $("btnAddCond").addEventListener("click", async () => {
    const code = ($("condCode").value || "").trim();
    const trigger_price = Number($("condTrigger").value || 0);
    const trail_pct = Number($("condTrail").value || 0.8);
    const qty = Number($("condQty").value || 100);
    const order_type = $("condType").value;
    const note = ($("condNote").value || "").trim();
    if (code.length !== 6) { showToast("请输入 6 位股票/ETF 代码", "err"); return; }
    if (trigger_price <= 0) { showToast("请输入大于 0 的触发价/激活价", "err"); return; }
    const r = await apiPost("/api/condition-orders", { code, order_type, trigger_price, trail_pct, qty, note });
    showToast(r.message || r.error, r.ok ? "ok" : "err");
    if (r.ok) {
      $("condCode").value = "";
      $("condTrigger").value = "";
      $("condNote").value = "";
      loadAutoTradeStatus();
    }
  });
  $("btnAtSaveQmt").addEventListener("click", async () => {
    const payload = {
      broker_mode: $("atBrokerMode").value,
      qmt_bridge_url: ($("atQmtUrl").value || "").trim(),
    };
    const tok = ($("atQmtToken").value || "").trim();
    if (tok) payload.qmt_bridge_token = tok;
    const r = await apiPost("/api/risk/config", payload);
    if ($("atQmtMsg")) $("atQmtMsg").textContent = r.ok ? "✅ 桥接配置已保存" : ("❌ " + (r.error || "保存失败"));
    loadAutoTradeStatus();
  });
  $("btnAtTestQmt").addEventListener("click", async () => {
    if ($("atQmtMsg")) $("atQmtMsg").textContent = "正在测试 Windows QMT 桥接网关…";
    const r = await apiPost("/api/broker/qmt-test", {});
    if ($("atQmtMsg")) $("atQmtMsg").textContent = (r.ok ? "✅ " : "❌ ") + (r.message || r.error || "未知结果");
  });
}

document.addEventListener("pilot-ready", () => {
  initSearch();
  bindEvents();
  refreshConfigBadge();
});

/* ==================== v2.1 新模块：统一买多少 / 规则草稿 / 事件流 / 数据能力矩阵 ==================== */
const ruleSession = crypto.randomUUID();
let _pendingRuleDraft = null, ruleRevision = 0;
function invalidatePreview(event) {
  ruleRevision++;
  if (event && _pendingRuleDraft) apiPost("/api/rules/draft", {session:ruleSession,revision:ruleRevision,invalidate:true}).catch(() => {});
  _pendingRuleDraft = null;
  if ($("btnSaveRuleDraft")) { $("btnSaveRuleDraft").disabled = true; $("btnSaveRuleDraft").classList.add("hidden"); }
  if ($("rulePreviewBox")) $("rulePreviewBox").classList.add("hidden");
  if ($("ruleDraftMsg")) $("ruleDraftMsg").textContent = "请重新预览";
}

async function loadCapitalPlanHub(quiet=false) {
  const rev = ++state.planRev;
  clearTimeout(conditionUI.timer);
  const cpCard = $("capitalPlanCard");
  if (!quiet) {
    if (cpCard) {
      cpCard.classList.remove("hidden");
      cpCard.innerHTML = '<div class="muted small pad-lg">正在核验行情与资金，生成资金与持仓分配方案…</div>';
    }
    $("atThsCards").textContent = "正在核验行情与仓位…";
    $("conditionDrafts").replaceChildren();
    $("conditionWindows").replaceChildren();
    $("conditionLimits").textContent = $("conditionStamp").textContent = $("conditionHint").textContent = "";
  }
  if (!quiet) $("conditionStamp").textContent = "正在扫描候选和实盘持仓…";
  try {
    const res = await apiGet("/api/capital-plan?" + screenParams());
    if (rev !== state.planRev) return;
    if (res.ok) {
      $("deskCash").textContent = fmtMoney(res.capital_plan.real_cash);
      $("deskValue").textContent = fmtMoney(res.capital_plan.holdings_mv);
      $("deskRatio").textContent = res.capital_plan.position_ratio == null ? "--" : res.capital_plan.position_ratio + "%";
      expireQuotes("capital", [...(res.capital_plan?.suggested_buys || []), ...(res.ths_cards || [])], () => {
        if (cpCard) {
          cpCard.classList.remove("hidden");
          cpCard.innerHTML = '<div class="pad-lg small muted">报价已过期，等待重新核验。<button type="button" class="btn btn-secondary btn-sm" style="margin-left:8px" onclick="loadCapitalPlanHub()">↻ 重新核验</button></div>';
        }
        $("conditionWindows").replaceChildren();
        $("conditionDrafts").replaceChildren();
        $("atThsCards").textContent = "报价已过期，等待重新核验";
      });
      renderReferenceCards(res);
      scheduleConditions(res.calendar);
      renderCapitalPlan(res.capital_plan);
    }
  } catch (err) {
    if (rev !== state.planRev) return;
    $("conditionWindows").replaceChildren();
    $("conditionDrafts").replaceChildren();
    $("conditionLimits").textContent = $("conditionStamp").textContent = $("conditionHint").textContent = "";
    if (cpCard) {
      cpCard.classList.remove("hidden");
      cpCard.innerHTML = `<div class="pad-lg small price-up">核验失败：${escapeHtml(err.message)} <button type="button" class="btn btn-secondary btn-sm" style="margin-left:8px" onclick="loadCapitalPlanHub()">↻ 重试</button></div>`;
    }
    $("atThsCards").textContent = "核验失败，未生成参数 · " + err.message;
    scheduleConditions();
  }
}

async function previewRuleDraft() {
  invalidatePreview();
  const revision = ruleRevision;
  const text = ($("ruleTextInput")?.value || "").trim();
  const name = ($("ruleNameInput")?.value || "").trim();
  const msg = $("ruleDraftMsg");
  const box = $("rulePreviewBox");
  const saveBtn = $("btnSaveRuleDraft");
  if (!text) {
    if (msg) msg.textContent = "请先输入规则条件";
    return;
  }
  if (msg) msg.textContent = "正在解析并执行白名单校验…";
  try {
    const res = await apiPost("/api/rules/draft", { text, name, session:ruleSession, revision });
    if (revision !== ruleRevision) return;
    if (!res.ok || !res.draft) {
      _pendingRuleDraft = null;
      if (saveBtn) saveBtn.classList.add("hidden");
      if (box) {
        box.className = "rule-preview-box invalid mt-8";
        box.innerHTML = (res.draft?.conditions || []).map(c => `<div>已识别 · ${escapeHtml(c.label)}</div>`).join("") + `<strong>未启用，请修改以下条件</strong><br/>${(res.errors || [res.error || "无法识别有效条件"]).map((e) => `• ${escapeHtml(e)}`).join("<br/>")}`;
        box.classList.remove("hidden");
      }
      if (msg) msg.textContent = "请调整条件后重新校验";
      return;
    }
    _pendingRuleDraft = res.draft;
    saveBtn.disabled = false;
    if (saveBtn) saveBtn.classList.remove("hidden");
    const condHtml = (res.draft.conditions || []).map((c) => `<li><code>${escapeHtml(c.field)}</code> <strong>${escapeHtml(c.op)}</strong> <code>${escapeHtml(c.ref_field != null ? c.ref_field : c.value)}</code> — ${escapeHtml(c.label)}</li>`).join("");
    if (box) {
      box.className = "rule-preview-box mt-8";
      box.innerHTML = `<strong>✅ 白名单校验通过 · 规则预览「${escapeHtml(res.draft.name)}」</strong><div class="muted small mt-4">${escapeHtml(res.preview_summary || "")}</div><ul style="margin:6px 0 0 18px;padding:0">${condHtml}</ul><div class="small muted mt-4">引擎：确定性白名单求值（零 eval/exec）。确认无误后点击「💾 确认启用此规则」。</div>`;
      box.classList.remove("hidden");
    }
    if (msg) msg.textContent = "已生成预览，请确认后保存";
  } catch (err) {
    if (revision === ruleRevision && msg) msg.textContent = "校验失败：" + err.message;
  }
}

async function saveRuleDraft() {
  if (!_pendingRuleDraft) return;
  const revision = ruleRevision;
  const draft = _pendingRuleDraft;
  _pendingRuleDraft = null;
  $("btnSaveRuleDraft").disabled = true;
  const res = await apiPost("/api/rules", { ...draft, enabled: true }).catch(() => ({ok:false,error:"保存失败，请重新预览"}));
  if (revision !== ruleRevision) return;
  if (res.ok) {
    showToast(res.message || "自定义规则已保存启用", "ok");
    _pendingRuleDraft = null;
    if ($("btnSaveRuleDraft")) $("btnSaveRuleDraft").classList.add("hidden");
    if ($("rulePreviewBox")) $("rulePreviewBox").classList.add("hidden");
    if ($("ruleDraftMsg")) $("ruleDraftMsg").textContent = "✅ 已保存并启用";
    loadSavedRules();
  } else {
    showToast(res.error || "保存失败", "error");
  }
}

async function loadSavedRules() {
  const tbody = $("savedRulesBody");
  if (!tbody) return;
  try {
    const res = await apiGet("/api/rules");
    const rows = res.items || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="center muted pad-lg">暂无自定义规则，在上方输入大白话生成一条吧！</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map((r) => {
      const scopeTxt = r.scope === "etf" ? "仅ETF" : (r.scope === "stock" ? "仅A股" : "全部");
      const condsTxt = (r.conditions || []).map((c) => escapeHtml(c.label || `${c.field} ${c.op}`)).join("；");
      return `<tr>
        <td><strong>${escapeHtml(r.name)}</strong><div class="muted small">${escapeHtml(r.updated_at || "")}</div></td>
        <td><span class="tag tag-neutral">${scopeTxt}</span></td>
        <td class="small reason-wrap">${condsTxt}</td>
        <td><span class="tag ${r.enabled ? "pill-buy" : "tag-neutral"}">${r.enabled ? "已启用" : "已停用"}</span></td>
        <td class="center col-nowrap">
          ${!r.verified_version ? `<button class="btn btn-secondary btn-xs btn-rule-review" data-id="${r.id}">重新预览</button>` :
          `<button class="btn btn-secondary btn-xs btn-rule-toggle" data-id="${r.id}" data-en="${r.enabled ? 0 : 1}">${r.enabled ? "停用" : "启用"}</button>`}
          <button class="btn btn-ghost btn-xs btn-rule-del" data-id="${r.id}">删</button>
        </td>
      </tr>`;
    }).join("");
    tbody.querySelectorAll(".btn-rule-review").forEach(btn => btn.onclick = () => {
      const row = rows.find(r => r.id === Number(btn.dataset.id));
      $("ruleTextInput").value = row.raw_prompt || "";
      $("ruleNameInput").value = row.name;
      $("ruleTextInput").focus();
      previewRuleDraft();
    });
    tbody.querySelectorAll(".btn-rule-toggle").forEach((b) => b.addEventListener("click", async () => {
      await apiPost("/api/rules/toggle", { id: Number(b.dataset.id), enabled: b.dataset.en === "1" });
      loadSavedRules();
    }));
    tbody.querySelectorAll(".btn-rule-del").forEach((b) => b.addEventListener("click", async () => {
      await apiDelete(`/api/rules/${b.dataset.id}`);
      loadSavedRules();
    }));
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" class="center price-up pad-lg">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

let eventRequest=0;
async function loadAlertEvents(cursors=[""]) {
  // 使用当前页最后一条的编号翻页，避免新事件插入后重复或跳过旧记录。
  if(!Array.isArray(cursors))cursors=[""];
  const version=++eventRequest, pageSize=10;
  const tbody = $("alertEventsBody");
  if (!tbody) return;

  try {
    const pager=$("eventPages");
    const filters=()=>new URLSearchParams({event_type:$("evTypeFilter").value,source_kind:$("evSourceFilter").value,
      day:$("evDay").value,code:$("evCode").value.trim(),strategy:$("evRule").value.trim(),delivery:$("evDelivery").value}).toString();
    const query=filters();
    pager.hidden=true;
    tbody.innerHTML='<tr><td colspan="8" class="center muted">正在读取记录…</td></tr>';
    const res=await apiGet(`/api/alerts/events?${query}&limit=${pageSize+1}&before=${encodeURIComponent(cursors.at(-1))}`);
    if(version!==eventRequest)return;
    const rows=(res.items||[]).slice(0,pageSize);
    pager.hidden=false;
    $("evPageState").textContent="第 "+cursors.length+" 页 · 本页 "+rows.length+" 条 · 每页 "+pageSize+" 条";
    $("evFirst").disabled=$("evPrev").disabled=cursors.length===1;
    $("evNext").disabled=res.items.length<=pageSize;
    const jump=next=>{
      if(version!==eventRequest)return;
      loadAlertEvents(filters()===query?next:[""]);
      pager.scrollIntoView({block:"nearest"});
    };
    $("evFirst").onclick=()=>jump([""]);
    $("evPrev").onclick=()=>jump(cursors.slice(0,-1));
    $("evNext").onclick=()=>jump([...cursors,rows.at(-1).id]);
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="center muted pad-lg">当前筛选条件下暂无事件记录。</td></tr>';
      return;
    }
    const typeLbl = {
      BUY_SIGNAL: "买入信号",
      SELL_SIGNAL: "卖出信号",
      POOL_ENTER: "入池观察",
      POOL_EXIT: "移出观察",
      DATA_ERROR: "数据异常",
      RECOVERED:"风险解除", RE_TRIGGER: "恢复再触发",
      RISK_ALERT: "风险提醒",
    };
    const srcLbl = { real: "实盘", paper: "模拟盘", screener: "选股扫描", system: "系统" };
    tbody.innerHTML = rows.map((e) => {
      const px = e.price != null ? `¥${Number(e.price).toFixed(3)}` : "--";
      const rp = e.ref_price != null && Number(e.ref_price) > 0 ? `¥${Number(e.ref_price).toFixed(3)}` : "--";
      const pk = e.peak_price != null && Number(e.peak_price) > 0 ? `¥${Number(e.peak_price).toFixed(3)}` : "--";
      return `<tr>
        <td class="small col-nowrap">${escapeHtml(e.created_at)}</td>
        <td><span class="ev-pill ev-${escapeHtml(e.event_type)}">${escapeHtml(typeLbl[e.event_type] || e.event_type)}</span></td>
        <td class="small col-nowrap">${escapeHtml(srcLbl[e.source_kind] || e.source_kind)}</td>
        <td class="small col-nowrap"><strong>${escapeHtml(e.name || e.code)}</strong><div class="muted">${escapeHtml(e.code)}</div></td>
        <td class="num small col-nowrap">${px} / ${rp} / ${pk}</td>
        <td class="small col-nowrap muted">${escapeHtml(e.quote_time || "--")}</td>
        <td class="small reason-wrap">${e.detail?`<details><summary>${escapeHtml(e.title||"查看依据")}</summary><div>${escapeHtml(e.detail)}</div></details>`:escapeHtml(e.title||"暂无详情")}</td>
        <td class="small col-nowrap">${e.delivered ? '<span class="tag pill-buy">已送达</span>' : '<span class="tag tag-neutral">仅本地</span>'}${(e.deliveries || []).map(d => `<div>${escapeHtml(d.channel)} · ${d.attempts} 次 ${escapeHtml(d.last_error || "")}</div>`).join("")}</td>
      </tr>`;
    }).join("");
  } catch (err) {
    if(version!==eventRequest)return;
    tbody.innerHTML = '<tr><td colspan="8" class="center price-up pad-lg">提醒记录暂不可用，请点击刷新事件。</td></tr>';
  }
}

async function loadCapabilitiesMatrix() {
  const tbody = $("capabilitiesBody");
  if (!tbody) return;
  try {
    const res = await apiGet("/api/system/capabilities");
    const phases = Object.values(res.runtime || {}).map(r => r.phase_label);
    const obs = res.observation;
    const periods = {pre:"盘前", am:"早盘", lunch:"午休", pm:"午后", close:"收盘"};
    const samples = obs ? `<details><summary>本地监控 · 连续五时段有记录 ${obs.consecutive}/${obs.target} 个交易日</summary>
      <div class="small muted">仅统计同一后端版本 ${escapeHtml(obs.build)} 的监控采样。覆盖记录不能证明行情有效或通知送达。</div>
      ${obs.days.map(d => `<div>${escapeHtml(d.date)} · ${d.missing.length ? "未记录 " + d.missing.map(s => periods[s]).join("、") : "五时段均有记录"}${d.fault ? " · 存在异常，需复核" : ""}</div>`).join("")}
      </details>` : "";
    $("runtimeInfo").innerHTML = samples + `今日已记录 · ${escapeHtml(phases.join(" / ") || "暂无采样")}（仅本地状态）` +
      (res.snapshots || []).map(s => {
        const m = s.latest;
        return `<div>${s.scope === "etf" ? "ETF" : "沪深 A 股"} · ${m.batch_id ?
          `${m.complete ? "结构完整" : "覆盖不全"} · 收到 ${m.raw_count}/${m.declared_total} 行 · 唯一 ${m.unique_count} · 重复 ${m.duplicate_count} · 异常 ${m.invalid_count} · 排除 ${m.excluded_scope_count} · ${m.pages_fetched}/${m.pages_expected} 页` : "尚未采集"}
          · 上次完整 ${escapeHtml(s.last_complete.finished_at || "暂无")}</div>`;
      }).join("") + (res.switches || []).slice(0,3).map(s => `<div>来源变化 · ${escapeHtml(s.ref)} · ${escapeHtml(s.payload.previous)} → ${escapeHtml(s.payload.current)} · ${s.payload.before} → ${s.payload.after} 根</div>`).join("");
    const rows = res.items || [];
    tbody.innerHTML = rows.map((c) => `
      <tr>
        <td><strong>${escapeHtml(c.title)}</strong><div class="muted small"><code>${escapeHtml(c.purpose)}</code></div></td>
        <td><span class="cap-badge cap-${escapeHtml(c.status)}">${escapeHtml(c.status_label)}</span></td>
        <td class="small">${escapeHtml(c.source || "—")}</td>
        <td class="small">${escapeHtml(c.adjust || "—")}</td>
        <td class="small col-nowrap">${escapeHtml(c.effective_date || "—")}</td>
        <td class="num small col-nowrap">${c.ok_count} / ${c.fail_count}</td>
        <td class="small reason-wrap">${escapeHtml(c.detail || "")}</td>
        <td class="small col-nowrap muted">${escapeHtml(c.updated_at || "—")}</td>
      </tr>
    `).join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="8" class="center price-up pad-lg">加载失败：${escapeHtml(err.message)}</td></tr>`;
  }
}

function bindV21Events() {
  $("btnBannerToCaps")?.addEventListener("click", () => switchTab("review", "capabilities"));
  $("btnCtaGoPlan")?.addEventListener("click", () => switchTab("plan"));
  $("btnRefreshPlanHub")?.addEventListener("click", () => {
    $("planCode").dispatchEvent(new Event("input"));
    $("plansBody").textContent = "核验中…";
    conditionUI.window = "";
    loadOperationPlans(); loadCapitalPlanHub();
  });
  $("rulePresetChips")?.querySelectorAll(".chip").forEach((ch) => {
    ch.addEventListener("click", () => {
      if ($("ruleTextInput")) $("ruleTextInput").value = ch.dataset.r || "";
      previewRuleDraft();
    });
  });
  for (const id of ["ruleNameInput","ruleTextInput"]) if ($(id)) $(id).oninput = invalidatePreview;
  for (const id of ["evDay","evCode","evRule","evDelivery"]) $(id).onchange = loadAlertEvents;
  $("btnPreviewRule")?.addEventListener("click", previewRuleDraft);
  $("btnSaveRuleDraft")?.addEventListener("click", saveRuleDraft);
  $("btnRefreshRules")?.addEventListener("click", loadSavedRules);
  $("btnRefreshEvents")?.addEventListener("click", loadAlertEvents);
  $("evTypeFilter")?.addEventListener("change", loadAlertEvents);
  $("evSourceFilter")?.addEventListener("change", loadAlertEvents);
  $("btnRefreshCapabilities")?.addEventListener("click", loadCapabilitiesMatrix);
}

document.addEventListener("pilot-ready", () => {
  bindV21Events();
});

/* ==================== K 线分析工作台 v4.0.0 ==================== */
const KLINE_PRESETS = {
  steady: { label: "小白稳赚", ma: true, boll: false, st: false, vwap: false, chan: false, markers: true, stateMarkers: true, patterns: true, sub: "macd" },
  pullback: { label: "回踩低吸", ma: true, boll: true, st: false, vwap: false, chan: false, markers: true, stateMarkers: true, patterns: false, sub: "rsi" },
  trend: { label: "趋势追踪", ma: false, boll: false, st: true, vwap: true, chan: false, markers: true, stateMarkers: true, patterns: false, sub: "kdj" },
  volume: { label: "量价异动", ma: false, boll: true, st: false, vwap: true, chan: false, markers: true, stateMarkers: true, patterns: false, sub: "obv" },
  chan: { label: "缠论结构", ma: false, boll: false, st: false, vwap: false, chan: true, markers: true, stateMarkers: true, patterns: false, sub: "macd" },
};

function renderKlineStudioStatus(data, ks) {
  const el = $("klineStatusStrip");
  if (!el) return;
  const cs = ks?.current_state;
  const con = ks?.consensus;
  if (!cs || !con) {
    el.innerHTML = "";
    return;
  }
  const total = Math.max(1, Number(con.total || 8));
  const bullPct = (Number(con.bull || 0) / total) * 100;
  const neutPct = (Number(con.neutral || 0) / total) * 100;
  const bearPct = Math.max(0, 100 - bullPct - neutPct);
  const items = Array.isArray(con.items) ? con.items : [];
  el.innerHTML = `
    <div class="ks-status-top">
      <div class="ks-state-left">
        <span class="ks-state-pill tone-${escapeHtml(cs.tone || "neutral")}">${escapeHtml(cs.label || "观望")}</span>
        <span class="ks-state-reason">${escapeHtml(cs.reason || "")}</span>
        <span class="ks-state-hint">${escapeHtml(cs.action_hint || "")}</span>
      </div>
      <div class="ks-meter-wrap" title="8 项技术指标实时多空投票">
        <span class="ks-meter-label">${escapeHtml(con.verdict || "中性")} (${con.bull || 0}多/${con.neutral || 0}中/${con.bear || 0}空)</span>
        <div class="ks-meter-bar">
          <span class="bull" style="width:${bullPct.toFixed(1)}%"></span>
          <span class="neutral" style="width:${neutPct.toFixed(1)}%"></span>
          <span class="bear" style="width:${bearPct.toFixed(1)}%"></span>
        </div>
      </div>
    </div>
    ${items.length ? `<div class="ks-ind-chips">${items.map((x) => `<span class="ks-ind-chip ${escapeHtml(x.state || "neutral")}" title="${escapeHtml(x.plain_tip || "")}"><b>${escapeHtml(x.name)}</b> ${escapeHtml(x.value_text)}</span>`).join("")}</div>` : ""}
  `;
}

function applyKlinePreset(key, rerender = true) {
  const p = KLINE_PRESETS[key] || KLINE_PRESETS.steady;
  state.klinePreset = key in KLINE_PRESETS ? key : "steady";
  state.subchart = p.sub;
  const setChk = (id, val) => { const n = $(id); if (n) n.checked = Boolean(val); };
  setChk("chkMA", p.ma);
  setChk("chkBOLL", p.boll);
  setChk("chkSuperTrend", p.st);
  setChk("chkVWAP", p.vwap);
  setChk("chkChan", p.chan);
  setChk("chkMarkers", p.markers);
  setChk("chkStateMarkers", p.stateMarkers);
  setChk("chkPatterns", p.patterns);
  document.querySelectorAll("#klinePresetGroup .ks-preset-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.kpreset === state.klinePreset);
  });
  document.querySelectorAll("#subchartSeg .ks-sub-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.subchart === state.subchart);
  });
  try { localStorage.setItem("sp_kline_preset", state.klinePreset); } catch (_) {}
  if (rerender && state.currentPeriod !== "intraday" && state.currentAnalysis) {
    renderKlineCharts(state.currentAnalysis);
  }
}

function initKlineStudioControls() {
  if (initKlineStudioControls._done) return;
  initKlineStudioControls._done = true;
  let saved = "steady";
  try { saved = localStorage.getItem("sp_kline_preset") || "steady"; } catch (_) {}
  applyKlinePreset(saved, false);

  $("klinePresetGroup")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-kpreset]");
    if (btn) applyKlinePreset(btn.dataset.kpreset, true);
  });

  $("subchartSeg")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-subchart]");
    if (!btn) return;
    state.subchart = btn.dataset.subchart || "macd";
    document.querySelectorAll("#subchartSeg .ks-sub-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.subchart === state.subchart);
    });
    if (state.currentPeriod !== "intraday" && state.currentAnalysis) {
      renderKlineCharts(state.currentAnalysis);
    }
  });

  $("btnKlineAiAdvice")?.addEventListener("click", () => {
    const a = state.currentAnalysis;
    if (!a || typeof window.openCoachAiModal !== "function") {
      if (typeof toast === "function") toast("请先等待 K 线数据加载完成");
      return;
    }
    const presetName = (KLINE_PRESETS[state.klinePreset] || KLINE_PRESETS.steady).label;
    const ks = a.kline_studio || {};
    const cs = ks.current_state || {};
    const con = ks.consensus || {};
    const dec = a.decision || {};
    const inds = (con.items || []).map((x) => `${x.name}：${x.value_text}（${x.state === "bull" ? "偏多" : x.state === "bear" ? "偏空" : "中性"}）`).join("\n");
    const markers = (ks.state_markers || []).slice(-6).map((m) => `${m.time} ${m.label}（¥${m.price}）`).join("；");
    const ctxText = [
      `标的：${a.name} (${a.code})，周期：${a.period}，当前分析预设：${presetName}（副图：${String(state.subchart || "macd").toUpperCase()}）`,
      `现价：¥${dec.last_price ?? "--"}，系统结论：${dec.badge || dec.action || "--"}`,
      `当前K线状态：${cs.label || "--"} — ${cs.reason || ""}`,
      `8项指标多空共振：${con.verdict || "--"}（多${con.bull || 0} / 中${con.neutral || 0} / 空${con.bear || 0}）`,
      `指标明细：\n${inds || "暂无"}`,
      `近期买卖/预警标注：${markers || "暂无"}`,
      "请结合以上指标与 K 线状态，用小白能听懂的 4 段话给出明确建议：能不能买、该等什么买点、哪里止损/止盈、绝不能犯什么错（如大涨别追）。",
    ].join("\n");
    window.openCoachAiModal("chart", ctxText, `K线图诊 · ${a.name}`);
  });
}
