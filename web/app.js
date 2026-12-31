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
  activeCfgTab: "llm",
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

const VALID_TABS = new Set(["hub", "boards", "themes", "desk", "chat", "strategies", "smartpick", "trading", "data"]);
const SUBTAB_BARS = {
  desk: ["marketTabs", "mtab"],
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
  const rawHash = String(window.location.hash || "").trim();
  let parsed = parseRoute(rawHash);
  if (rawHash && !parsed) {
    switchTab("hub");
    return true;
  }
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
  const defaultSubs = { desk: "overview" };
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
  if (tab === "tree" || tab === "recommend" || tab === "pipeline" || tab === "tasks" || tab === "plan" || tab === "holdings" || tab === "review") {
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
  } else if (tab === "strategies") {
    persistRoute("strategies", subtab || "catalog");
    if (window.strategyLib && typeof window.strategyLib.load === "function") window.strategyLib.load(subtab || "");
  } else if (tab === "smartpick") {
    if (subtab === "paper") return switchTab("trading", "sim");
    persistRoute("smartpick", subtab || "pipeline");
    if (window.smartPick && typeof window.smartPick.activate === "function") window.smartPick.activate(subtab || "pipeline");
  } else if (tab === "trading") {
    const key = subtab === "real" ? "real" : "sim";
    persistRoute("trading", key);
    if (window.smartPick && typeof window.smartPick.activateTrading === "function") window.smartPick.activateTrading(key);
  } else if (tab === "data") {
    persistRoute("data", "");
    if (window.dataCatalog && typeof window.dataCatalog.load === "function") window.dataCatalog.load(false);
  } else if (tab === "desk") {
    const key = subtab || "overview";
    persistRoute("desk", key);
    const btn = document.querySelector('#marketTabs [data-mtab="' + key + '"]') || document.querySelector('#marketTabs [data-mtab="overview"]');
    btn?.click();
    loadDesk(false, state.currentCode);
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
}

// v7.0: 独立个股分析与策略选股模块已移除
/* ---------- 一站式配置中心弹窗（4 子页） ---------- */
function switchConfigSubtab(ctab) {
  state.activeCfgTab = ctab;
  if (ctab === "health") refreshHealth();
  if (ctab === "smartpick" && window.smartPick && typeof window.smartPick.loadSettingsPanel === "function") {
    window.smartPick.loadSettingsPanel();
  }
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

let _healthReq = 0;
async function refreshHealth() {
  const serial = ++_healthReq;
  try {
    const r = await apiGet("/api/credentials");
    if (serial !== _healthReq) return;
    const bad = (r.items || []).filter((x) => !["unknown", "ok"].includes(x.state));
    if ($("healthWarning")) {
      $("healthWarning").hidden = !bad.length;
      $("healthWarning").textContent = bad.map((x) => x.name + " · " + x.label).join("　") + "　查看设置 →";
      $("healthWarning").onclick = () => openConfigCenter("health");
    }
    if ($("keyRows")) {
      $("keyRows").innerHTML = (r.items || []).map((x) => `<div class="key-row"><b>${escapeHtml(x.name)}</b>
        <span class="${x.state === "ok" ? "price-down" : x.state === "unknown" ? "muted" : "price-up"}">${escapeHtml(x.label)}</span>
        <small>${escapeHtml(x.at || "等待下次调用")}</small><button type="button" class="quiet" data-setting="${x.id.startsWith("model:") ? "llm" : x.id === "notify" ? "notify" : "sources"}">管理 ↗</button></div>`).join("") ||
        '<p class="muted">暂无已配置凭据。使用公开行情无需密钥。</p>';
      $("keyRows").querySelectorAll("[data-setting]").forEach((b) => {
        b.onclick = () => switchConfigSubtab(b.dataset.setting);
      });
    }
  } catch {
    if ($("keyRows")) $("keyRows").textContent = "未能读取状态，请刷新。";
  }
}

async function openConfigCenter(defaultTab = "llm") {
  if (!["llm", "sources", "notify", "health", "smartpick"].includes(defaultTab)) defaultTab = "llm";
  try {
    const [llmR, dsR] = await Promise.all([
      apiGet("/api/llm/config"),
      apiGet("/api/datasources/config"),
    ]);
    state.llmConfig = llmR.data;
    state.dsConfig = dsR.data;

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
  $("btnRefreshWatchlist")?.addEventListener("click", () => loadWatchlist(true));
  $("btnResetDefaults")?.addEventListener("click", async () => {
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
  $("btnRefreshHot")?.addEventListener("click", () => loadHotStocks(state.hotMode, true));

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
  $("btnAiDiagnose")?.addEventListener("click", async () => {
    const box = $("aiDiagBox");
    box.classList.remove("hidden");
    box.textContent = "🤖 正在生成分析，请稍候…";
    const res = await apiPost(`/api/llm/diagnose/${state.currentCode}`, { model_id: getSelectedModelId("quickModelChart") });
    if (res.ok) { renderAiDecisionBox(box, res, res.model_alias || "AI模拟体检"); loadStockMemory(state.currentCode); }
    else { box.textContent = "❌ " + (res.error || "调用失败"); if (res.need_config) openConfigCenter("llm"); }
  });

  // 一站式配置中心弹窗事件
  $("btnConfigCenter").addEventListener("click", () => openConfigCenter(["llm", "sources", "notify", "health"].includes(state.activeCfgTab) ? state.activeCfgTab : "llm"));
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
    if (res.ok) { state.llmConfig = res.data; showToast("提示词已保存", "ok"); }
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

  let resizeRaf = 0;
  window.addEventListener("resize", () => {
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(() => {
      resizeRaf = 0;
      resizeActiveCharts();
    });
  });
}

document.addEventListener("pilot-ready", () => {
  initSearch();
  bindEvents();
  refreshConfigBadge();
});
