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
  if ($("deskBudget")) $("deskBudget").textContent = b > 0 ? fmtMoney(b) : "暂停新增";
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

const VALID_TABS = new Set(["hub", "boards", "themes", "desk", "plan", "holdings", "review", "chat"]);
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
  if (tab === "tree" || tab === "recommend" || tab === "pipeline" || tab === "tasks") {
    return switchTab("hub");
  }
  if(tab==="chart" && state.activeTab!=="chart") {
    state.returnTo={tab:state.activeTab,scroll:window.scrollY};
  }
  state.activeTab = tab;
  window.dispatchEvent(new CustomEvent("pilot-nav",{detail:{tab,subtab}}));
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + tab));
  window.scrollTo({ top: 0, behavior: "instant" });

  if (tab === "hub") {
    persistRoute("hub", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadHub === "function") window.workbenchV5.loadHub(false);
  } else if (tab === "boards") {
    persistRoute("boards", "");
    if (window.workbenchV5 && typeof window.workbenchV5.loadBoardsPage === "function") window.workbenchV5.loadBoardsPage(false);
  } else if (tab === "themes") {
    persistRoute("themes", "");
    if (window.themesRadar && typeof window.themesRadar.load === "function") window.themesRadar.load(false);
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
    else if (subtab === "ledger") { if (typeof loadJournal === "function") loadJournal(); }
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
    if (state.activeTab === "review" && typeof loadJournal === "function") loadJournal();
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

// v7.0: 独立个股分析与策略选股模块已移除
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
    openPlan(pick.code);
  }));
  el.querySelectorAll(".btn-cp-watch").forEach((b) => b.addEventListener("click", () => {
    state.currentCode = b.dataset.code;
    switchTab("chart");
  }));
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
  if ($("indicesGrid")) $("indicesGrid").innerHTML = (ov.indices || []).map((idx) => `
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
    const el = $(id);
    if (!el) return;
    el.innerHTML = (arr && arr.length)
      ? arr.map((s) => `<tr><td><strong>${escapeHtml(s.name)}</strong></td><td class="num ${pctClass(s.pct)}">${fmtPct(s.pct)}</td><td class="small">${escapeHtml(s.leader_name)} <span class="muted">${escapeHtml(s.leader_code)}</span></td></tr>`).join("")
      : '<tr><td colspan="3" class="center muted">暂无数据</td></tr>';
  };
  renderSectors("topSectorsBody", ov.top_sectors);
  renderSectors("worstSectorsBody", ov.worst_sectors);

  const lists = d.lists || {};
  const renderRevItems = (id, arr, emptyTxt) => {
    const el = $(id);
    if (!el) return;
    el.innerHTML = (arr && arr.length)
      ? arr.map((it) => `<div class="rev-item" data-code="${escapeHtml(it.code)}"><div><strong>${escapeHtml(it.name)}</strong> <span class="muted small">${escapeHtml(it.code)}</span> <span class="${pctClass(it.last_pct)} small">${fmtPct(it.last_pct)}</span></div><div class="muted small">${escapeHtml(it.headline)}</div></div>`).join("")
      : `<div class="muted small">${emptyTxt}</div>`;
    el.querySelectorAll(".rev-item").forEach((r) => r.addEventListener("click", () => { state.currentCode = r.dataset.code; switchTab("chart"); }));
  };
  renderRevItems("revFocusBuy", lists.focus_buy, "今日暂无筛选结果。");
  renderRevItems("revForbid", lists.forbid_list, "暂无偏弱观察标的。");

  const rf = d.review_funnel;
  if (rf && $("rfSignals")) {
    $("rfSignals").textContent = String(rf.signal_count ?? 0);
    $("rfDelivered").textContent = String(rf.alerts_delivered ?? 0);
    $("rfPlans").textContent = String(rf.manual_plans_count ?? 0);
    $("rfTrades").textContent = String(rf.actual_logged_trades ?? 0);
    $("rfErrRate").textContent = `${Number(rf.quote_missing_rate_pct ?? 0).toFixed(1)}%`;
  }
  if ($("revHoldings")) {
    const holds = lists.holding_alerts || [];
    $("revHoldings").innerHTML = holds.length
      ? holds.map((h) => `<div class="rev-item" data-code="${escapeHtml(h.code)}"><div><strong>${escapeHtml(h.name)}</strong> <span class="small ${pctClass(h.net_pnl)}">${fmtSignedMoney(h.net_pnl)} (${fmtPct(h.net_pnl_pct)})</span></div><div class="muted small">${escapeHtml(h.tip)}</div></div>`).join("")
      : '<div class="muted small">当前没有模拟持仓。</div>';
    $("revHoldings").querySelectorAll(".rev-item").forEach((r) => r.addEventListener("click", () => { state.currentCode = r.dataset.code; switchTab("chart"); }));
  }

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
  if (!$("diaryHistory")) return;
  $("diaryHistory").innerHTML = history.length
    ? history.map((r) => `<div class="diary-row"><div><strong>${escapeHtml(r.review_date)}</strong> · 按计划 ${r.no_chase ? "✅" : "—"} · 记偏差 ${r.no_dip ? "✅" : "—"}</div>${r.focus_codes ? `<div class="small">明日重点：${escapeHtml(r.focus_codes)}</div>` : ""}${r.note ? `<div class="muted small">${escapeHtml(r.note)}</div>` : ""}</div>`).join("")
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
  if ($("kpiDiscipline")) $("kpiDiscipline").textContent = `${st.discipline_rate.toFixed(1)}%`;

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
          <td class="small">${o.source === "condition" ? "条件单" : "手动"}</td>
          <td class="small">${escapeHtml(o.reason)}</td>
        </tr>
      `).join("")
    : '<tr><td colspan="9" class="center muted pad-lg">暂无成交记录。</td></tr>';

}

/* ---------- 一站式配置中心弹窗（4 子页） ---------- */
function switchConfigSubtab(ctab) {
  state.activeCfgTab = ctab;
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

async function openConfigCenter(defaultTab = "accounts") {
  if (defaultTab === "budget" || defaultTab === "timers") defaultTab = "accounts";
  try {
    const [llmR, dsR, bsR, real] = await Promise.all([
      apiGet("/api/llm/config"),
      apiGet("/api/datasources/config"),
      apiGet("/api/settings/summary"), apiGet("/api/desk"),
    ]);
    state.llmConfig = llmR.data;
    state.dsConfig = dsR.data;
    state.riskConfig = bsR.data.risk_config || {};
    if ($("atMaxDailyBuys")) $("atMaxDailyBuys").value = state.riskConfig.auto_max_daily_buys ?? 0;
    state.realAccount = real.account;
    $("cashInfo").textContent = "实盘可用 " + fmtMoney(real.account.cash) + "　累计净存入 " + fmtMoney(real.account.deposited_capital);
    $("paperInfo").textContent = "模拟可用 " + fmtMoney(bsR.data.account.cash) + "　模拟本金 " + fmtMoney(bsR.data.account.initial_cash);
    state.usableBudget = Number(state.riskConfig.usable_budget || 0);
    updateBudgetUI();

    if ($("ccBudget")) $("ccBudget").value = state.usableBudget;
    if ($("ccStopLoss")) $("ccStopLoss").value = Number(state.riskConfig.default_stop_loss_pct ?? 0);
    if ($("ccBeTrigger")) $("ccBeTrigger").value = Number(state.riskConfig.breakeven_trigger_pct ?? 0);
    if ($("ccMinTp")) $("ccMinTp").value = Number(state.riskConfig.min_take_profit_pct ?? 0);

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
      const safeKey = metas.some((m) => m.key === key) ? key : (metas[0]?.key || "");
      state.activePromptKey = safeKey;
      pTabs.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c.dataset.pkey === safeKey));
      const meta = metas.find((m) => m.key === safeKey);
      $("promptDesc").textContent = meta ? meta.desc : "";
      $("promptEditor").value = (cfg.prompts || {})[safeKey] || "";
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
    box.textContent = "🤖 正在生成分析，请稍候…";
    const res = await apiPost(`/api/llm/diagnose/${state.currentCode}`, { model_id: getSelectedModelId("quickModelChart") });
    if (res.ok) { renderAiDecisionBox(box, res, res.model_alias || "AI模拟体检"); loadStockMemory(state.currentCode); }
    else { box.textContent = "❌ " + (res.error || "调用失败"); if (res.need_config) openConfigCenter("llm"); }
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


  // 保存多模型场景分工
  const btnRoles = $("btnSaveRoles");
  if (btnRoles) {
    btnRoles.addEventListener("click", async () => {
      const r = await apiPost("/api/llm/roles", {
        fast_model_id: $("roleFastSelect")?.value || "",
        deep_model_id: $("roleDeepSelect")?.value || "",
        bear_model_id: $("roleBearSelect")?.value || "",
      });
      if (r.ok) { state.llmConfig = r.data; showToast(r.message, "ok"); }
    });
  }

  // 预算预设与自定义输入 + 子标签绑定
  document.querySelectorAll("#budgetPresetGroup .chip").forEach((c) => c.addEventListener("click", () => saveBudgetQuick(c.dataset.budget)));
  $("btnApplyBudget")?.addEventListener("click", () => saveBudgetQuick($("budgetCustomInput")?.value));
  $("btnRefreshPlans")?.addEventListener("click", () => loadOperationPlans());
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

  bindSubtabGroup("revSubtabs", "vtab", "vtab-", (k) => {
    if (k==="report") return window.inlineStudio("report");
    if (k === "overview") loadDailyReview(false);
    if (k === "ledger") { if (typeof loadJournal === "function") loadJournal(); }
    if (k === "research") { loadWatchlist(false); loadHotStocks(state.hotMode, false); }
    if (k === "capabilities") loadCapabilitiesMatrix();
  });
  bindSubtabGroup("researchInnerTabs", "restab", "restab-", (k) => {
    if (k === "hot") { loadWatchlist(false); loadHotStocks(state.hotMode, false); }
    if (k === "hottrend") loadSocialHotTrends(false);
    if (k === "news") renderMarketNews();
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

  // 一站式配置中心弹窗事件
  $("btnConfigCenter").addEventListener("click", () => openConfigCenter(state.activeCfgTab && !["budget", "timers"].includes(state.activeCfgTab) ? state.activeCfgTab : "accounts"));
  $("btnCloseConfig").addEventListener("click", () => $("configModal").classList.add("hidden"));
  $("configModal").querySelector(".modal-backdrop").addEventListener("click", () => $("configModal").classList.add("hidden"));
  document.querySelectorAll("#cfgSubtabs .cfg-subtab").forEach((b) => b.addEventListener("click", () => switchConfigSubtab(b.dataset.ctab)));
  document.querySelectorAll(".cfg-ov-card").forEach((c) => c.addEventListener("click", () => switchConfigSubtab(c.dataset.jump)));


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
  if ($("btnAtToggle")) $("btnAtToggle").dataset.enabled = String(d.enabled);
  if ($("paperSummary")) $("paperSummary").textContent = "模拟本金 " + fmtMoney(d.account.initial_cash) + " · 可用 " + fmtMoney(d.account.cash);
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
  if ($("atInterval")) {
    if (![...$("atInterval").options].some(o=>Number(o.value)===d.auto_interval_sec)) $("atInterval").add(new Option("每 "+d.auto_interval_sec+" 秒",d.auto_interval_sec));
    $("atInterval").value = String(d.auto_interval_sec || 300);
  }
  if ($("openingHint")) $("openingHint").textContent = "每日模拟开仓 · " + (d.auto_max_daily_buys ? d.auto_max_daily_buys+" 笔" : "不限");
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
  $("btnAtToggle")?.addEventListener("click", async () => {
    const r = await apiPost("/api/autotrade/toggle", {enabled:$("btnAtToggle").dataset.enabled !== "true"});
    showToast(r.message || (r.ok ? "已切换" : r.error), r.ok ? "ok" : "err");
    loadAutoTradeStatus();
  });
  $("btnAtRunNow").addEventListener("click", async () => {
    const btn = $("btnAtRunNow");
    btn.disabled = true;
    btn.textContent = "检查条件单中…";
    try {
      const r = await apiPost("/api/autotrade/run-now", { include_strategy: false });
      showToast(r.message || r.error || "执行完成", r.ok ? "ok" : "err");
      if (r.status) renderAutoTradePanel(r.status);
      else loadAutoTradeStatus();
    } finally {
      btn.disabled = false;
      btn.textContent = "检查一次模拟条件单";
    }
  });
  $("btnAtSaveCfg").addEventListener("click", async () => {
    const payload = { broker_fee_profile: $("atFeeProfile").value };
    if ($("atStrategy")) payload.auto_strategy = $("atStrategy").value;
    if ($("atInterval")) payload.auto_interval_sec = Number($("atInterval").value);
    const r = await apiPost("/api/risk/config", payload);
    showToast(r.ok ? "券商费率设置已保存" : (r.error || "保存失败"), r.ok ? "ok" : "err");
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
