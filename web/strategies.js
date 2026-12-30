/* Stock Pilot 策略库工作台：量化策略与组合（35+8） + AI 提示词策略（45 全量无精简 + 多模型交叉验证） */
(function () {
  "use strict";

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const SCOPE_LABEL = {
    all: "通用",
    ashare: "A股",
    etf: "ETF",
  };

  const slState = {
    mainMode: "quant", // "quant" | "ai"
    loaded: false,
    categories: [],
    strategies: [],
    presets: [],
    composites: [],
    catFilter: "all",
    scopeFilter: "all",
    keyword: "",
    // drawer state: null | "backtest" | "scan" | "compare" | "composite" | "ai_view" | "ai_edit" | "ai_run" | "ai_picks" | "ai_records"
    drawerMode: null,
    drawerBackStack: [],
    // backtest
    btCode: "300059",
    btStrategyId: "ma_cross",
    btPeriod: "1d",
    btTiming: "next_open",
    btT1: true,
    btParams: {},
    btCustomComposite: null,
    btResult: null,
    kChart: null,
    eqChart: null,
    // compare & composite
    cmpCode: "300059",
    cmpPeriod: "1d",
    cmpTiming: "next_open",
    cmpResult: null,
    cmpSortKey: "total_return_pct",
    cmpSortDir: -1,
    compMode: "AND",
    compName: "",
    compSelected: ["rsrs_timing", "macd_cross"],
    compBuyId: "ma_pullback",
    compSellId: "chandelier_exit",
    // scan
    scanStrategyId: "ma_cross",
    scanUniverse: "all_market",
    scanLimit: 80,
    scanCustomCodes: "",
    scanFilter: "all",
    scanLookback: 5,
    scanResult: null,
    // ai strategies
    ai: {
      loaded: false,
      categories: [],
      prompts: [],
      models: [],
      activeModelId: "",
      currentSlot: null,
      totalBuiltin: 48,
      totalCustom: 0,
      picksCount: 0,
      recordsCount: 0,
      catFilter: "all",
      scopeFilter: "all",
      keyword: "",
      activePromptKey: "",
      editDraft: null,
      runSymbol: "300059",
      runModelMode: "all",
      runModelId: "",
      activeJobId: "",
      pollTimer: null,
      lastJob: null,
      activeModelIdx: 0,
      picks: [],
      picksQuery: "",
      records: [],
      recordsQuery: "",
    },
  };

  function getWatchList() {
    if (typeof desk !== "undefined" && Array.isArray(desk.watch) && desk.watch.length) return desk.watch;
    if (typeof state !== "undefined" && Array.isArray(state.watchlist) && state.watchlist.length) return state.watchlist;
    return [
      { code: "600519", name: "贵州茅台" },
      { code: "300750", name: "宁德时代" },
      { code: "601318", name: "中国平安" },
      { code: "600036", name: "招商银行" },
      { code: "300059", name: "东方财富" },
      { code: "688981", name: "中芯国际" },
    ];
  }

  function findStrategy(id) {
    return slState.strategies.find((s) => s.id === id) || null;
  }

  function findPreset(id) {
    return slState.presets.find((p) => p.id === id) || null;
  }

  function findAnyMeta(id) {
    return findStrategy(id) || findPreset(id) || slState.composites.find((c) => c.id === id) || null;
  }

  function findAiPrompt(key) {
    return slState.ai.prompts.find((p) => p.key === key) || null;
  }

  function stopAiPoll() {
    if (slState.ai.pollTimer) {
      clearInterval(slState.ai.pollTimer);
      slState.ai.pollTimer = null;
    }
  }

  function destroyCharts() {
    if (slState.kChart) {
      try { slState.kChart.remove(); } catch (_e) {}
      slState.kChart = null;
    }
    if (slState.eqChart) {
      try { slState.eqChart.remove(); } catch (_e) {}
      slState.eqChart = null;
    }
  }

  function toChartTimeSafe(tStr, period) {
    if (typeof toChartTime === "function") return toChartTime(tStr, period);
    if (["1d", "1w", "1mo"].includes(period)) return tStr;
    const m = String(tStr).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    return m ? Math.floor(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) / 1000) : tStr;
  }

  function pctHtml(v, suffix = "%") {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    const cls = n > 0 ? "sl-up" : n < 0 ? "sl-down" : "";
    return `<span class="${cls}">${n > 0 ? "+" : ""}${n.toFixed(2)}${suffix}</span>`;
  }

  function renderMdSafe(md) {
    if (typeof formatAiMarkdown === "function") return formatAiMarkdown(String(md || ""));
    return `<div style="white-space:pre-wrap">${esc(md || "")}</div>`;
  }

  function strategyOptionsHtml(selectedId, opts = {}) {
    const includeComposites = opts.includeComposites !== false;
    const groups = slState.categories.map((cat) => {
      const optsHtml = slState.strategies
        .filter((s) => s.category === cat.key)
        .map((s) => `<option value="${esc(s.id)}" ${s.id === selectedId ? "selected" : ""}>${esc(s.name)}</option>`)
        .join("");
      return `<optgroup label="${esc(cat.label)}">${optsHtml}</optgroup>`;
    });
    if (includeComposites && slState.presets.length) {
      const pOpts = slState.presets
        .map((p) => `<option value="${esc(p.id)}" ${p.id === selectedId ? "selected" : ""}>[${esc(p.mode)}] ${esc(p.name)}</option>`)
        .join("");
      groups.unshift(`<optgroup label="精选组合 (${slState.presets.length})">${pOpts}</optgroup>`);
    }
    if (includeComposites && slState.composites.length) {
      const cOpts = slState.composites
        .map((c) => `<option value="${esc(c.id)}" ${c.id === selectedId ? "selected" : ""}>[${esc(c.mode)}] ${esc(c.name)}</option>`)
        .join("");
      groups.unshift(`<optgroup label="我的组合 (${slState.composites.length})">${cOpts}</optgroup>`);
    }
    return groups.join("");
  }

  async function ensureAiCatalog(force = false) {
    if (slState.ai.loaded && !force) return;
    const data = await apiGet("/api/strategies/ai/catalog");
    slState.ai.categories = data.categories || [];
    slState.ai.prompts = data.prompts || [];
    slState.ai.models = data.models || [];
    slState.ai.activeModelId = data.active_model_id || "";
    slState.ai.currentSlot = data.current_slot || null;
    slState.ai.totalBuiltin = Number(data.total_builtin || 45);
    slState.ai.totalCustom = Number(data.total_custom || 0);
    slState.ai.picksCount = Number(data.picks_count || 0);
    slState.ai.recordsCount = Number(data.records_count || 0);
    slState.ai.loaded = true;
    if (!slState.ai.runModelId && slState.ai.activeModelId) {
      slState.ai.runModelId = slState.ai.activeModelId;
    }
  }

  // ==================== 主页面骨架（模式切换 + 列表 + 右侧抽屉） ====================
  function buildShell(host) {
    const quantTotal = slState.strategies.length + slState.presets.length + slState.composites.length;
    const aiTotal = slState.ai.loaded ? slState.ai.prompts.length : slState.ai.totalBuiltin;
    const isAi = slState.mainMode === "ai";

    host.innerHTML = `
      <div class="sl-shell">
        <div class="sl-mode-bar">
          <div class="sl-mode-tabs" role="tablist">
            <button type="button" class="sl-mode-tab ${!isAi ? "active" : ""}" data-sl-mode="quant">
              量化指标与组合 <em>${quantTotal}</em>
            </button>
            <button type="button" class="sl-mode-tab ${isAi ? "active" : ""}" data-sl-mode="ai">
              AI 提示词策略 <em>${aiTotal}</em>
            </button>
          </div>
          <span class="sl-mode-note">${isAi ? "48 套全量无精简提示词（含日内做T）· 无人工买卖禁令 · 客观公开数据驱动" : "纯本地白盒量化公式（含 5分/15分 日内做T）· 点击操作在右侧抽屉打开 · 仅供参考"}</span>
        </div>
        <div id="slMainContent"></div>
      </div>

      <div id="slDrawer" class="sl-drawer hidden" role="dialog" aria-modal="true" aria-labelledby="slDrawerTitle">
        <div class="sl-drawer-backdrop" data-sl-close></div>
        <div class="sl-drawer-panel">
          <header class="sl-drawer-head">
            <div class="sl-drawer-title-wrap">
              <button type="button" id="slDrawerBack" class="btn btn-ghost btn-sm hidden">← 返回</button>
              <div>
                <h3 id="slDrawerTitle">抽屉</h3>
                <div id="slDrawerSub" class="sl-muted"></div>
              </div>
            </div>
            <button type="button" class="sl-drawer-close" data-sl-close aria-label="关闭抽屉">×</button>
          </header>
          <div id="slDrawerBody" class="sl-drawer-body"></div>
        </div>
      </div>
    `;

    host.querySelectorAll("[data-sl-mode]").forEach((btn) => {
      btn.onclick = async () => {
        const nxt = btn.dataset.slMode;
        if (nxt === slState.mainMode) return;
        closeDrawer();
        slState.mainMode = nxt;
        if (nxt === "ai" && !slState.ai.loaded) {
          try {
            await ensureAiCatalog();
          } catch (err) {
            showToast(`AI 策略加载失败：${err.message}`, "error");
          }
        }
        buildShell(host);
      };
    });
    host.querySelectorAll("[data-sl-close]").forEach((el) => {
      el.onclick = () => closeDrawer();
    });
    host.querySelector("#slDrawerBack").onclick = () => {
      const prev = slState.drawerBackStack.pop();
      if (prev) openDrawer(prev, { fromBack: true });
      else closeDrawer();
    };
    if (!window.__slEscBound) {
      window.__slEscBound = true;
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && slState.drawerMode) closeDrawer();
      });
    }

    const content = host.querySelector("#slMainContent");
    if (isAi) buildAiView(content);
    else buildQuantView(content);
  }

  // ==================== 模式 A：量化指标与组合 ====================
  function buildQuantView(container) {
    container.innerHTML = `
      <div class="card sl-toolbar">
        <div class="sl-toolbar-left">
          <div class="sl-cat-pills" id="slCatPills"></div>
        </div>
        <div class="sl-toolbar-right">
          <select id="slScopeFilter" class="sl-scope-select" aria-label="适用标的筛选">
            <option value="all" ${slState.scopeFilter === "all" ? "selected" : ""}>全部标的</option>
            <option value="ashare" ${slState.scopeFilter === "ashare" ? "selected" : ""}>仅 A股</option>
            <option value="etf" ${slState.scopeFilter === "etf" ? "selected" : ""}>仅 ETF</option>
            <option value="general" ${slState.scopeFilter === "general" ? "selected" : ""}>通用策略</option>
          </select>
          <input id="slSearchInput" class="sl-search" type="search" placeholder="搜策略名 / 公式 / 出处…" value="${esc(slState.keyword)}" />
          <button type="button" id="slOpenCompBtn" class="btn btn-secondary btn-sm">＋ 新建组合</button>
          <button type="button" id="slOpenCompareBtn" class="btn btn-primary btn-sm">⚡ 单股全策略 PK</button>
        </div>
      </div>
      <div class="card sl-list-card">
        <div class="sl-list-head">
          <span id="slListMeta" class="sl-muted">加载中…</span>
          <span class="sl-badge-note">纯本地白盒公式 · 点击操作在右侧抽屉打开 · 仅供参考不构成投资建议</span>
        </div>
        <div class="sl-catalog-wrap">
          <table class="sl-catalog-table">
            <thead>
              <tr>
                <th style="width:210px">策略名称与标签</th>
                <th style="width:22%">核心原理与公式</th>
                <th style="width:20%">买卖规则</th>
                <th style="width:16%">适用与风险</th>
                <th style="width:68px" class="sl-num">参数</th>
                <th style="width:188px" class="sl-act-col">操作</th>
              </tr>
            </thead>
            <tbody id="slCatalogBody"></tbody>
          </table>
        </div>
      </div>
    `;
    container.querySelector("#slScopeFilter").onchange = (e) => {
      slState.scopeFilter = e.target.value;
      renderCatalogTable();
    };
    const inp = container.querySelector("#slSearchInput");
    inp.oninput = () => {
      slState.keyword = inp.value;
      renderCatalogTable();
    };
    container.querySelector("#slOpenCompBtn").onclick = () => openDrawer("composite", { resetStack: true });
    container.querySelector("#slOpenCompareBtn").onclick = () => openDrawer("compare", { resetStack: true });
    renderCatalogPills();
    renderCatalogTable();
  }

  function renderCatalogPills() {
    const pillsEl = document.getElementById("slCatPills");
    if (!pillsEl) return;
    const totalCount = slState.strategies.length + slState.presets.length + slState.composites.length;
    const catButtons = [
      { key: "all", label: `全部 ${totalCount}` },
      { key: "preset", label: `精选组合 ${slState.presets.length}` },
      ...slState.categories.map((c) => ({
        key: c.key,
        label: `${c.label} ${slState.strategies.filter((s) => s.category === c.key).length}`,
      })),
      { key: "custom", label: `我的组合 ${slState.composites.length}` },
    ];
    pillsEl.innerHTML = catButtons
      .map((b) => `<button type="button" class="chip ${slState.catFilter === b.key ? "active" : ""}" data-cat="${esc(b.key)}">${esc(b.label)}</button>`)
      .join("");
    pillsEl.onclick = (e) => {
      const btn = e.target.closest("[data-cat]");
      if (!btn) return;
      slState.catFilter = btn.dataset.cat;
      renderCatalogPills();
      renderCatalogTable();
    };
  }

  function renderCatalogTable() {
    const tbody = document.getElementById("slCatalogBody");
    const meta = document.getElementById("slListMeta");
    if (!tbody) return;
    const kw = slState.keyword.trim().toLowerCase();
    const sf = slState.scopeFilter;

    const compRows = (slState.catFilter === "all" || slState.catFilter === "custom") && (sf === "all" || sf === "general")
      ? slState.composites.filter((c) => !kw || `${c.name} ${c.mode} ${(c.strategy_ids || []).join(" ")}`.toLowerCase().includes(kw))
      : [];

    const presetRows = (slState.catFilter === "all" || slState.catFilter === "preset")
      ? slState.presets.filter((p) => {
          const sc = p.asset_scope || "all";
          if (sf === "ashare" && sc !== "ashare") return false;
          if (sf === "etf" && sc !== "etf") return false;
          if (sf === "general" && sc !== "all") return false;
          if (!kw) return true;
          const subNames = (p.strategy_ids || []).map((id) => findStrategy(id)?.name || id).join(" ");
          return `${p.name} ${p.mode} ${p.summary || ""} ${p.best_for || ""} ${p.risk_note || ""} ${p.source_ref || ""} ${subNames}`.toLowerCase().includes(kw);
        })
      : [];

    const builtRows = (slState.catFilter === "custom" || slState.catFilter === "preset")
      ? []
      : slState.strategies.filter((s) => {
          if (slState.catFilter !== "all" && s.category !== slState.catFilter) return false;
          const sc = s.asset_scope || "all";
          if (sf === "ashare" && sc !== "ashare") return false;
          if (sf === "etf" && sc !== "etf") return false;
          if (sf === "general" && sc !== "all") return false;
          if (!kw) return true;
          return `${s.name} ${s.category_label} ${s.summary} ${s.formula} ${s.buy_rule} ${s.sell_rule} ${s.source_ref || ""}`.toLowerCase().includes(kw);
        });

    if (meta) {
      const total = slState.strategies.length + slState.presets.length + slState.composites.length;
      meta.textContent = `显示 ${compRows.length + presetRows.length + builtRows.length} / ${total} 条策略（内置 ${slState.strategies.length} · 精选组合 ${slState.presets.length} · 我的组合 ${slState.composites.length}）`;
    }

    const compHtml = compRows.map((c) => {
      const names = (c.strategy_ids || []).map((id) => findStrategy(id)?.name || id).join(" · ");
      const ruleTxt = c.mode === "SPLIT"
        ? `<div><em class="sl-tag-buy">买</em> ${esc(findStrategy(c.buy_strategy_id)?.name || c.buy_strategy_id)}</div><div><em class="sl-tag-sell">卖</em> ${esc(findStrategy(c.sell_strategy_id)?.name || c.sell_strategy_id)}</div>`
        : `<div>${esc(c.mode)} 组合：${esc(names)}</div>`;
      return `
        <tr class="sl-row-custom">
          <td>
            <div class="sl-name-cell"><b>${esc(c.name)}</b></div>
            <div class="sl-tags-row">
              <span class="sl-cat-pill is-custom">组合 · ${esc(c.mode)}</span>
            </div>
          </td>
          <td class="sl-desc-cell">用户自定义组合策略（${esc(c.updated_at || "--")}）</td>
          <td class="sl-rule-cell">${ruleTxt}</td>
          <td class="sl-muted">由子策略信号按 ${esc(c.mode)} 规则实时合成</td>
          <td class="sl-num sl-muted">${(c.strategy_ids || []).length} 子策略</td>
          <td class="sl-act-col">
            <div class="sl-acts">
              <button type="button" class="btn btn-primary btn-sm" data-bt-id="${esc(c.id)}">回测</button>
              <button type="button" class="btn btn-secondary btn-sm" data-scan-id="${esc(c.id)}">扫描</button>
              <button type="button" class="sl-del-btn" data-del-comp="${esc(c.id)}" title="删除组合">删</button>
            </div>
          </td>
        </tr>`;
    }).join("");

    const presetHtml = presetRows.map((p) => {
      const sc = p.asset_scope || "all";
      const scLabel = SCOPE_LABEL[sc] || "通用";
      const subNames = (p.strategy_ids || []).map((id) => findStrategy(id)?.name || id).join(" + ");
      const ruleTxt = p.mode === "SPLIT"
        ? `<div><em class="sl-tag-buy">买</em> ${esc(findStrategy(p.buy_strategy_id)?.name || p.buy_strategy_id)}</div><div><em class="sl-tag-sell">卖</em> ${esc(findStrategy(p.sell_strategy_id)?.name || p.sell_strategy_id)}</div>`
        : p.mode === "AND"
          ? `<div><em class="sl-tag-buy">买</em> 全部子策略多头共振</div><div><em class="sl-tag-sell">卖</em> 任一子策略触发卖出</div>`
          : `<div><em class="sl-tag-buy">买</em> ≥半数子策略多头共振</div><div><em class="sl-tag-sell">卖</em> ≥半数子策略转空共振</div>`;
      return `
        <tr class="sl-row-preset">
          <td>
            <div class="sl-name-cell"><b>${esc(p.name)}</b></div>
            <div class="sl-tags-row">
              <span class="sl-cat-pill is-preset">精选 · ${esc(p.mode)}</span>
              <span class="sl-scope-pill is-${esc(sc)}">${esc(scLabel)}</span>
            </div>
            ${p.source_ref ? `<div class="sl-ref-txt">出处：${esc(p.source_ref)}</div>` : ""}
          </td>
          <td class="sl-desc-cell">
            <div>${esc(p.summary)}</div>
            <code class="sl-inline-formula">${esc(p.mode)}：${esc(subNames)}</code>
          </td>
          <td class="sl-rule-cell">${ruleTxt}</td>
          <td class="sl-fit-cell">
            <div>${esc(p.best_for)}</div>
            <div class="sl-risk">⚠ ${esc(p.risk_note)}</div>
          </td>
          <td class="sl-num sl-muted">${(p.strategy_ids || []).length} 子策略</td>
          <td class="sl-act-col">
            <div class="sl-acts">
              <button type="button" class="btn btn-primary btn-sm" data-bt-id="${esc(p.id)}">回测</button>
              <button type="button" class="btn btn-secondary btn-sm" data-scan-id="${esc(p.id)}">扫描</button>
              <button type="button" class="btn btn-ghost btn-sm" data-clone-preset="${esc(p.id)}" title="复制到组合器编辑">复制</button>
            </div>
          </td>
        </tr>`;
    }).join("");

    const builtHtml = builtRows.map((s) => {
      const sc = s.asset_scope || "all";
      const scLabel = SCOPE_LABEL[sc] || "通用";
      return `
        <tr>
          <td>
            <div class="sl-name-cell"><b>${esc(s.name)}</b></div>
            <div class="sl-tags-row">
              <span class="sl-cat-pill is-${esc(s.category)}">${esc(s.category_label)}</span>
              <span class="sl-scope-pill is-${esc(sc)}">${esc(scLabel)}</span>
            </div>
            ${s.source_ref ? `<div class="sl-ref-txt">出处：${esc(s.source_ref)}</div>` : ""}
          </td>
          <td class="sl-desc-cell">
            <div>${esc(s.summary)}</div>
            <code class="sl-inline-formula">${esc(s.formula)}</code>
          </td>
          <td class="sl-rule-cell">
            <div><em class="sl-tag-buy">买</em> ${esc(s.buy_rule)}</div>
            <div><em class="sl-tag-sell">卖</em> ${esc(s.sell_rule)}</div>
          </td>
          <td class="sl-fit-cell">
            <div>${esc(s.best_for)}</div>
            <div class="sl-risk">⚠ ${esc(s.risk_note)}</div>
          </td>
          <td class="sl-num sl-muted">${(s.params || []).length} 项</td>
          <td class="sl-act-col">
            <div class="sl-acts">
              <button type="button" class="btn btn-primary btn-sm" data-bt-id="${esc(s.id)}">回测</button>
              <button type="button" class="btn btn-secondary btn-sm" data-scan-id="${esc(s.id)}">扫描</button>
            </div>
          </td>
        </tr>`;
    }).join("");

    tbody.innerHTML = compHtml + presetHtml + builtHtml || '<tr><td colspan="6" class="sl-empty">没有匹配当前筛选条件的策略</td></tr>';

    tbody.onclick = async (e) => {
      const cloneBtn = e.target.closest("[data-clone-preset]");
      if (cloneBtn) {
        const p = findPreset(cloneBtn.dataset.clonePreset);
        if (!p) return;
        slState.compMode = p.mode || "AND";
        slState.compName = `${p.name} (副本)`;
        slState.compSelected = Array.isArray(p.strategy_ids) ? p.strategy_ids.slice() : ["rsrs_timing", "macd_cross"];
        if (p.mode === "SPLIT") {
          slState.compBuyId = p.buy_strategy_id || p.strategy_ids?.[0] || "ma_pullback";
          slState.compSellId = p.sell_strategy_id || p.strategy_ids?.[1] || "chandelier_exit";
        }
        openDrawer("composite", { resetStack: true });
        return;
      }
      const btBtn = e.target.closest("[data-bt-id]");
      if (btBtn) {
        slState.btStrategyId = btBtn.dataset.btId;
        slState.btCustomComposite = null;
        slState.btParams = {};
        const st = findAnyMeta(slState.btStrategyId);
        if (st && (st.category === "intraday_t" || st.default_period === "15m" || st.default_period === "5m")) {
          slState.btPeriod = st.default_period || "15m";
          slState.btT1 = false;
        } else if (slState.btPeriod === "15m" || slState.btPeriod === "5m") {
          slState.btPeriod = "1d";
          slState.btT1 = true;
        }
        if (st && st.asset_scope === "etf" && !/^(51|56|58|15|16)/.test(slState.btCode)) {
          slState.btCode = "510300";
        }
        openDrawer("backtest", { resetStack: true });
        runBacktest();
        return;
      }
      const scBtn = e.target.closest("[data-scan-id]");
      if (scBtn) {
        slState.scanStrategyId = scBtn.dataset.scanId;
        const st = findAnyMeta(slState.scanStrategyId);
        if (st && st.asset_scope === "etf") slState.scanUniverse = "all_etf";
        else if (st && st.asset_scope === "ashare") slState.scanUniverse = "all_ashare";
        else slState.scanUniverse = "all_market";
        openDrawer("scan", { resetStack: true });
        return;
      }
      const delBtn = e.target.closest("[data-del-comp]");
      if (delBtn) {
        const id = delBtn.dataset.delComp;
        if (!confirm("确认删除该自定义组合？")) return;
        const r = await apiDelete(`/api/strategies/composites/${encodeURIComponent(id)}`);
        if (r.ok) {
          slState.composites = r.items || [];
          showToast("已删除组合", "ok");
          renderCatalogPills();
          renderCatalogTable();
        } else {
          showToast(r.error || "删除失败", "error");
        }
      }
    };
  }

  // ==================== 模式 B：AI 提示词策略（45 套全量 + 自定义 + 多模型交叉验证） ====================
  function buildAiView(container) {
    container.innerHTML = `
      <div class="card sl-toolbar">
        <div class="sl-toolbar-left">
          <div class="sl-cat-pills" id="slAiCatPills"></div>
        </div>
        <div class="sl-toolbar-right">
          <select id="slAiScopeFilter" class="sl-scope-select" aria-label="AI 策略范围筛选">
            <option value="all" ${slState.ai.scopeFilter === "all" ? "selected" : ""}>全部范围</option>
            <option value="market_pick" ${slState.ai.scopeFilter === "market_pick" ? "selected" : ""}>全市场选股</option>
            <option value="market_analysis" ${slState.ai.scopeFilter === "market_analysis" ? "selected" : ""}>全市场研判</option>
            <option value="single_stock" ${slState.ai.scopeFilter === "single_stock" ? "selected" : ""}>需指定个股</option>
          </select>
          <input id="slAiSearchInput" class="sl-search" type="search" placeholder="搜名称 / 作用 / 提示词全文…" value="${esc(slState.ai.keyword)}" />
          <button type="button" id="slAiNewBtn" class="btn btn-secondary btn-sm">＋ 新建 AI 策略</button>
          <button type="button" id="slAiPicksBtn" class="btn btn-secondary btn-sm">推荐记录 (${slState.ai.picksCount})</button>
          <button type="button" id="slAiRecordsBtn" class="btn btn-primary btn-sm">分析记录 (${slState.ai.recordsCount})</button>
        </div>
      </div>
      <div class="card sl-list-card">
        <div class="sl-list-head">
          <span id="slAiListMeta" class="sl-muted">加载中…</span>
          <span class="sl-badge-note">支持多模型并发交叉验证 · 已配置 ${slState.ai.models.length} 个模型 · 仅供参考不构成投资建议</span>
        </div>
        <div class="sl-catalog-wrap">
          <table class="sl-catalog-table">
            <thead>
              <tr>
                <th style="width:220px">策略名称与分类</th>
                <th style="width:21%">策略作用</th>
                <th style="width:26%">提示词全文预览</th>
                <th style="width:120px">类型与范围</th>
                <th style="width:82px">参考时段</th>
                <th style="width:188px" class="sl-act-col">操作</th>
              </tr>
            </thead>
            <tbody id="slAiBody"></tbody>
          </table>
        </div>
      </div>
    `;
    container.querySelector("#slAiScopeFilter").onchange = (e) => {
      slState.ai.scopeFilter = e.target.value;
      renderAiTable();
    };
    const inp = container.querySelector("#slAiSearchInput");
    inp.oninput = () => {
      slState.ai.keyword = inp.value;
      renderAiTable();
    };
    container.querySelector("#slAiNewBtn").onclick = () => {
      slState.ai.editDraft = {
        prompt_key: "",
        label: "",
        group_key: "multi",
        kind: "pick",
        requires_symbol: false,
        purpose: "",
        guide: "",
      };
      openDrawer("ai_edit", { resetStack: true });
    };
    container.querySelector("#slAiPicksBtn").onclick = () => openDrawer("ai_picks", { resetStack: true });
    container.querySelector("#slAiRecordsBtn").onclick = () => openDrawer("ai_records", { resetStack: true });

    renderAiPills();
    renderAiTable();
  }

  function renderAiPills() {
    const el = document.getElementById("slAiCatPills");
    if (!el) return;
    const total = slState.ai.prompts.length;
    const customCnt = slState.ai.prompts.filter((p) => p.is_custom).length;
    const btns = [
      { key: "all", label: `全部 ${total}` },
      ...slState.ai.categories.map((c) => ({ key: c.key, label: `${c.label} ${c.count}` })),
      { key: "custom", label: `自定义 ${customCnt}` },
    ];
    el.innerHTML = btns
      .map((b) => `<button type="button" class="chip ${slState.ai.catFilter === b.key ? "active" : ""}" data-aicat="${esc(b.key)}">${esc(b.label)}</button>`)
      .join("");
    el.onclick = (e) => {
      const btn = e.target.closest("[data-aicat]");
      if (!btn) return;
      slState.ai.catFilter = btn.dataset.aicat;
      renderAiPills();
      renderAiTable();
    };
  }

  function renderAiTable() {
    const tbody = document.getElementById("slAiBody");
    const meta = document.getElementById("slAiListMeta");
    if (!tbody) return;
    const kw = slState.ai.keyword.trim().toLowerCase();
    const cf = slState.ai.catFilter;
    const sf = slState.ai.scopeFilter;

    const rows = slState.ai.prompts.filter((p) => {
      if (cf === "custom" && !p.is_custom) return false;
      if (cf !== "all" && cf !== "custom" && p.group !== cf) return false;
      if (sf !== "all" && p.scope !== sf) return false;
      if (!kw) return true;
      return `${p.label} ${p.title || ""} ${p.category} ${p.purpose} ${p.guide}`.toLowerCase().includes(kw);
    });

    if (meta) {
      const customCnt = slState.ai.prompts.filter((p) => p.is_custom).length;
      meta.textContent = `显示 ${rows.length} / ${slState.ai.prompts.length} 条 AI 策略（内置全量 ${slState.ai.totalBuiltin} 条 · 自定义 ${customCnt} 条）`;
    }

    tbody.innerHTML = rows.map((p) => {
      const numTag = p.is_custom ? '<span class="sl-cat-pill is-preset">自定义</span>' : `<span class="sl-ai-num">#${esc(p.orig_num)}</span>`;
      const preview = String(p.guide || "").replace(/[═─━\-_=]{4,}/g, " ").replace(/\s+/g, " ").trim().slice(0, 140);
      return `
        <tr class="${p.is_custom ? "sl-row-custom-ai" : ""}">
          <td>
            <div class="sl-name-cell">${numTag}<b>${esc(p.label)}</b></div>
            <div class="sl-tags-row">
              <span class="sl-cat-pill is-trend">${esc(p.category)}</span>
              ${p.style_label ? `<span class="sl-scope-pill is-all">${esc(p.style_label)}</span>` : ""}
            </div>
          </td>
          <td class="sl-desc-cell">${esc(p.purpose)}</td>
          <td class="sl-desc-cell">
            <div class="sl-ai-preview">${esc(preview)}</div>
            <button type="button" class="sl-ai-link" data-ai-view="${esc(p.key)}">共 ${Number(p.char_count || 0)} 字 · 查看全文</button>
          </td>
          <td>
            <div class="sl-tags-row">
              <span class="sl-kind-pill is-${esc(p.kind)}">${esc(p.kind_label)}</span>
              <span class="sl-scope-pill is-${esc(p.scope)}">${esc(p.scope_label)}</span>
            </div>
          </td>
          <td><span class="sl-slot-pill">${esc(p.time_slot_label)}</span></td>
          <td class="sl-act-col">
            <div class="sl-acts">
              <button type="button" class="btn btn-primary btn-sm" data-ai-run="${esc(p.key)}">执行</button>
              <button type="button" class="btn btn-secondary btn-sm" data-ai-view="${esc(p.key)}">查看</button>
              ${p.is_custom ? `<button type="button" class="btn btn-ghost btn-sm" data-ai-edit="${esc(p.key)}">改</button><button type="button" class="sl-del-btn" data-ai-del="${esc(p.key)}">删</button>` : ""}
            </div>
          </td>
        </tr>`;
    }).join("") || '<tr><td colspan="6" class="sl-empty">没有匹配当前筛选条件的 AI 策略</td></tr>';

    tbody.onclick = async (e) => {
      const runBtn = e.target.closest("[data-ai-run]");
      if (runBtn) {
        slState.ai.activePromptKey = runBtn.dataset.aiRun;
        slState.ai.lastJob = null;
        openDrawer("ai_run", { resetStack: true });
        return;
      }
      const viewBtn = e.target.closest("[data-ai-view]");
      if (viewBtn) {
        slState.ai.activePromptKey = viewBtn.dataset.aiView;
        openDrawer("ai_view", { resetStack: true });
        return;
      }
      const editBtn = e.target.closest("[data-ai-edit]");
      if (editBtn) {
        const p = findAiPrompt(editBtn.dataset.aiEdit);
        if (!p) return;
        slState.ai.editDraft = {
          prompt_key: p.key,
          label: p.label,
          group_key: p.group,
          kind: p.kind,
          requires_symbol: Boolean(p.requires_symbol),
          purpose: p.purpose,
          guide: p.guide,
        };
        openDrawer("ai_edit", { resetStack: true });
        return;
      }
      const delBtn = e.target.closest("[data-ai-del]");
      if (delBtn) {
        if (!confirm("确认删除该自定义 AI 策略？")) return;
        const r = await apiDelete(`/api/strategies/ai/prompts/${encodeURIComponent(delBtn.dataset.aiDel)}`);
        if (r.ok) {
          showToast("已删除自定义 AI 策略", "ok");
          await ensureAiCatalog(true);
          renderAiPills();
          renderAiTable();
        } else {
          showToast(r.error || "删除失败", "error");
        }
      }
    };
  }

  // ==================== 右侧抽屉控制 ====================
  function openDrawer(mode, opts = {}) {
    const drawer = document.getElementById("slDrawer");
    const titleEl = document.getElementById("slDrawerTitle");
    const subEl = document.getElementById("slDrawerSub");
    const backBtn = document.getElementById("slDrawerBack");
    const bodyEl = document.getElementById("slDrawerBody");
    if (!drawer || !bodyEl) return;

    destroyCharts();
    stopAiPoll();
    if (opts.resetStack) {
      slState.drawerBackStack = [];
    } else if (!opts.fromBack && slState.drawerMode && slState.drawerMode !== mode) {
      slState.drawerBackStack.push(slState.drawerMode);
    }
    slState.drawerMode = mode;

    const metaMap = {
      backtest: ["单股回测验证", "次日开盘成交（无未来函数）· T+1 · 一字涨跌停过滤 · 扣除佣金与印花税"],
      scan: ["全市场透明扫描", "实时全市场快照 → 按成交额覆盖 → 逐只核算精确指标与触发明文"],
      compare: ["单股全策略横向 PK", "同一份 K 线批量对比 48 套单策略 + 12 套精选组合及自定义组合（含 InStock 与做T）"],
      composite: ["自由策略组合器", "支持 AND / OR / MAJORITY / SPLIT 四种透明共振与拆分逻辑"],
      ai_view: ["AI 策略提示词全文", "保留原始完整正文，零精简、零人工限制，可一键复制为自定义编辑"],
      ai_edit: ["编辑 AI 提示词策略", "自定义提示词保存在本机 SQLite，随时可多模型执行与复核"],
      ai_run: ["执行 AI 策略", "实时采集客观公开数据 · 支持多模型并发交叉验证 · 结果自动归档"],
      ai_picks: ["AI 推荐股票记录", "汇总各 AI 策略提取的标的，可一键跳转量化回测或加入自选"],
      ai_records: ["AI 策略分析记录", "完整归档历史报告与多模型交叉验证明细"],
    };
    const [t, s] = metaMap[mode] || ["策略工具", ""];
    titleEl.textContent = t;
    subEl.textContent = s;
    backBtn.classList.toggle("hidden", slState.drawerBackStack.length === 0);

    drawer.classList.remove("hidden");
    bodyEl.scrollTop = 0;

    if (mode === "backtest") renderBacktestDrawer(bodyEl);
    else if (mode === "scan") renderScanDrawer(bodyEl);
    else if (mode === "compare") renderCompareDrawer(bodyEl);
    else if (mode === "composite") renderCompositeDrawer(bodyEl);
    else if (mode === "ai_view") renderAiViewDrawer(bodyEl);
    else if (mode === "ai_edit") renderAiEditDrawer(bodyEl);
    else if (mode === "ai_run") renderAiRunDrawer(bodyEl);
    else if (mode === "ai_picks") renderAiPicksDrawer(bodyEl);
    else if (mode === "ai_records") renderAiRecordsDrawer(bodyEl);
  }

  function closeDrawer() {
    destroyCharts();
    stopAiPoll();
    slState.drawerMode = null;
    slState.drawerBackStack = [];
    const drawer = document.getElementById("slDrawer");
    if (drawer) drawer.classList.add("hidden");
  }

  // ==================== AI 抽屉 1：查看全文 ====================
  function renderAiViewDrawer(body) {
    const p = findAiPrompt(slState.ai.activePromptKey);
    if (!p) {
      body.innerHTML = '<div class="sl-empty sl-err">未找到该 AI 策略</div>';
      return;
    }
    body.innerHTML = `
      <div class="sl-ai-meta-bar">
        ${p.is_custom ? '<span class="sl-cat-pill is-preset">自定义</span>' : `<span class="sl-cat-pill is-trend">内置 #${esc(p.orig_num)}</span>`}
        <span class="sl-cat-pill is-volume">${esc(p.category)}</span>
        <span class="sl-kind-pill is-${esc(p.kind)}">${esc(p.kind_label)}</span>
        <span class="sl-scope-pill is-${esc(p.scope)}">${esc(p.scope_label)}</span>
        <span class="sl-slot-pill">${esc(p.time_slot_label)}</span>
        <span class="sl-muted">共 ${Number(p.char_count || 0)} 字</span>
      </div>
      <div>
        <strong style="font-size:15px">${esc(p.label)}</strong>
        <div class="sl-muted" style="margin-top:4px">${esc(p.purpose)}</div>
      </div>
      <div class="sl-ai-fulltext">${esc(p.guide)}</div>
      <div class="sl-acts" style="justify-content:flex-start">
        <button type="button" id="slAiViewRun" class="btn btn-primary btn-sm">▶ 立即执行</button>
        <button type="button" id="slAiViewClone" class="btn btn-secondary btn-sm">复制为自定义编辑</button>
        ${p.is_custom ? '<button type="button" id="slAiViewEdit" class="btn btn-ghost btn-sm">编辑当前</button>' : ""}
      </div>
    `;
    body.querySelector("#slAiViewRun").onclick = () => {
      slState.ai.lastJob = null;
      openDrawer("ai_run");
    };
    body.querySelector("#slAiViewClone").onclick = () => {
      slState.ai.editDraft = {
        prompt_key: "",
        label: `${p.label} (副本)`,
        group_key: p.group,
        kind: p.kind,
        requires_symbol: Boolean(p.requires_symbol),
        purpose: p.purpose,
        guide: p.guide,
      };
      openDrawer("ai_edit");
    };
    const editBtn = body.querySelector("#slAiViewEdit");
    if (editBtn) {
      editBtn.onclick = () => {
        slState.ai.editDraft = {
          prompt_key: p.key,
          label: p.label,
          group_key: p.group,
          kind: p.kind,
          requires_symbol: Boolean(p.requires_symbol),
          purpose: p.purpose,
          guide: p.guide,
        };
        openDrawer("ai_edit");
      };
    }
  }

  // ==================== AI 抽屉 2：新建 / 编辑自定义 ====================
  function renderAiEditDrawer(body) {
    const d = slState.ai.editDraft || {
      prompt_key: "",
      label: "",
      group_key: "multi",
      kind: "pick",
      requires_symbol: false,
      purpose: "",
      guide: "",
    };
    const catOpts = slState.ai.categories
      .map((c) => `<option value="${esc(c.key)}" ${c.key === d.group_key ? "selected" : ""}>${esc(c.label)}</option>`)
      .join("");
    body.innerHTML = `
      <form id="slAiEditForm" class="sl-ai-form">
        <div class="sl-ai-form-grid">
          <label><span>策略名称</span><input id="slAiEdLabel" type="text" maxlength="60" value="${esc(d.label)}" placeholder="例如：我的主线突破 AI 策略" required /></label>
          <label><span>所属分类</span><select id="slAiEdCat">${catOpts}</select></label>
          <label><span>策略类型</span>
            <select id="slAiEdKind">
              <option value="pick" ${d.kind === "pick" ? "selected" : ""}>选股（提取推荐标的）</option>
              <option value="analysis" ${d.kind === "analysis" ? "selected" : ""}>分析（研判报告）</option>
            </select>
          </label>
        </div>
        <label><span>一句话作用</span><input id="slAiEdPurpose" type="text" maxlength="120" value="${esc(d.purpose)}" placeholder="简短说明该策略的用途" /></label>
        <label class="sl-chk" style="flex-direction:row;align-items:center"><input id="slAiEdReqSym" type="checkbox" ${d.requires_symbol ? "checked" : ""} /><span>执行时需要指定具体股票/ETF（否则基于全市场客观数据执行）</span></label>
        <label><span>提示词正文（完整保存，不精简）</span><textarea id="slAiEdGuide" placeholder="粘贴或编辑完整提示词…" required>${esc(d.guide)}</textarea></label>
        <div class="sl-acts" style="justify-content:flex-start">
          <button type="submit" class="btn btn-primary btn-sm">保存 AI 策略</button>
          <button type="button" id="slAiEdCancel" class="btn btn-secondary btn-sm">取消</button>
        </div>
      </form>
    `;
    body.querySelector("#slAiEdCancel").onclick = () => closeDrawer();
    body.querySelector("#slAiEditForm").onsubmit = async (e) => {
      e.preventDefault();
      const payload = {
        prompt_key: d.prompt_key || "",
        label: body.querySelector("#slAiEdLabel").value.trim(),
        group_key: body.querySelector("#slAiEdCat").value,
        kind: body.querySelector("#slAiEdKind").value,
        requires_symbol: body.querySelector("#slAiEdReqSym").checked,
        purpose: body.querySelector("#slAiEdPurpose").value.trim(),
        guide: body.querySelector("#slAiEdGuide").value.trim(),
      };
      const r = await apiPost("/api/strategies/ai/prompts", payload);
      if (!r.ok) {
        showToast(r.error || "保存失败", "error");
        return;
      }
      showToast("AI 策略已保存", "ok");
      await ensureAiCatalog(true);
      const host = document.getElementById("tab-strategies");
      if (host) {
        renderAiPills();
        renderAiTable();
      }
      closeDrawer();
    };
  }

  // ==================== AI 抽屉 3：执行与多模型交叉验证 ====================
  function renderAiRunDrawer(body) {
    const p = findAiPrompt(slState.ai.activePromptKey);
    if (!p) {
      body.innerHTML = '<div class="sl-empty sl-err">未找到该 AI 策略</div>';
      return;
    }
    const wl = getWatchList();
    const models = slState.ai.models || [];
    const modelOpts = [
      models.length >= 2
        ? `<option value="all" ${slState.ai.runModelMode === "all" ? "selected" : ""}>全部已配置模型并发交叉验证（${models.length} 个）</option>`
        : "",
      ...models.map((m) => {
        const val = `single:${m.id}`;
        const sel = (slState.ai.runModelMode === "single" && slState.ai.runModelId === m.id) || (models.length === 1);
        return `<option value="${esc(val)}" ${sel ? "selected" : ""}>单模型：${esc(m.alias || m.model)}</option>`;
      }),
    ].join("");

    body.innerHTML = `
      <div class="sl-bt-ctrl">
        <div class="sl-ai-meta-bar">
          <strong>${esc(p.label)}</strong>
          <span class="sl-cat-pill is-trend">${esc(p.category)}</span>
          <span class="sl-kind-pill is-${esc(p.kind)}">${esc(p.kind_label)}</span>
          <span class="sl-scope-pill is-${esc(p.scope)}">${esc(p.scope_label)}</span>
          <span class="sl-muted">${Number(p.char_count || 0)} 字</span>
        </div>
        ${p.requires_symbol ? `
          <div class="sl-wl-chips">
            <span class="sl-muted">自选快捷：</span>
            ${wl.slice(0, 8).map((w) => `<button type="button" class="chip ${w.code === slState.ai.runSymbol ? "active" : ""}" data-ai-wl="${esc(w.code)}">${esc(w.name)}</button>`).join("")}
          </div>
        ` : ""}
        <div class="sl-form-row">
          ${p.requires_symbol ? `<label><span>标的</span><input id="slAiRunSym" type="text" maxlength="12" value="${esc(slState.ai.runSymbol)}" style="width:110px" placeholder="如 300059" /></label>` : ""}
          <label class="sl-grow"><span>执行模型</span>
            <select id="slAiRunModel">${modelOpts || '<option value="">尚未配置大模型（请前往系统设置）</option>'}</select>
          </label>
          <button type="button" id="slAiRunStartBtn" class="btn btn-primary btn-sm" ${models.length ? "" : "disabled"}>▶ 开始执行</button>
        </div>
        <details class="sl-ai-details">
          <summary>查看本次执行的完整提示词（共 ${Number(p.char_count || 0)} 字，无精简）</summary>
          <div class="sl-ai-fulltext">${esc(p.guide)}</div>
        </details>
      </div>
      <div id="slAiRunOutput">${slState.ai.lastJob ? "" : '<div class="sl-empty">点击「开始执行」拉取客观公开数据并调用大模型执行该策略。</div>'}</div>
    `;

    body.querySelectorAll("[data-ai-wl]").forEach((btn) => {
      btn.onclick = () => {
        slState.ai.runSymbol = btn.dataset.aiWl;
        const inp = body.querySelector("#slAiRunSym");
        if (inp) inp.value = slState.ai.runSymbol;
        body.querySelectorAll("[data-ai-wl]").forEach((x) => x.classList.toggle("active", x === btn));
      };
    });
    body.querySelector("#slAiRunStartBtn").onclick = async () => {
      const symEl = body.querySelector("#slAiRunSym");
      if (symEl) slState.ai.runSymbol = symEl.value.trim();
      const mv = body.querySelector("#slAiRunModel").value;
      if (mv.startsWith("single:")) {
        slState.ai.runModelMode = "single";
        slState.ai.runModelId = mv.slice(7);
      } else {
        slState.ai.runModelMode = "all";
        slState.ai.runModelId = "";
      }
      await startAiJob(p);
    };

    if (slState.ai.lastJob) {
      paintAiJob(slState.ai.lastJob);
    }
  }

  async function startAiJob(prompt) {
    stopAiPoll();
    const out = document.getElementById("slAiRunOutput");
    if (out) out.innerHTML = '<div class="sl-empty">正在启动任务…</div>';
    try {
      const res = await apiPost("/api/strategies/ai/run", {
        prompt_key: prompt.key,
        symbol: prompt.requires_symbol ? slState.ai.runSymbol : "",
        model_mode: slState.ai.runModelMode,
        model_id: slState.ai.runModelId,
      });
      if (!res.ok) throw new Error(res.error || "启动失败");
      slState.ai.activeJobId = res.job_id;
      slState.ai.lastJob = res;
      slState.ai.activeModelIdx = 0;
      paintAiJob(res);
      slState.ai.pollTimer = setInterval(async () => {
        try {
          const j = await apiGet(`/api/strategies/ai/jobs/${encodeURIComponent(slState.ai.activeJobId)}`);
          if (!j.ok) return;
          slState.ai.lastJob = j;
          if (slState.drawerMode === "ai_run") paintAiJob(j);
          if (j.status === "done" || j.status === "error") {
            stopAiPoll();
            if (j.status === "done") {
              await ensureAiCatalog(true);
              const picksBtn = document.getElementById("slAiPicksBtn");
              const recBtn = document.getElementById("slAiRecordsBtn");
              if (picksBtn) picksBtn.textContent = `推荐记录 (${slState.ai.picksCount})`;
              if (recBtn) recBtn.textContent = `分析记录 (${slState.ai.recordsCount})`;
            }
          }
        } catch (_e) {}
      }, 1200);
    } catch (err) {
      if (out) out.innerHTML = `<div class="sl-empty sl-err">${esc(err.message || "执行失败")}</div>`;
    }
  }

  function paintAiJob(job) {
    const out = document.getElementById("slAiRunOutput");
    if (!out) return;
    const stepsHtml = (job.steps || [])
      .map(
        (st) => `
        <div class="sl-ai-step is-${esc(st.status)}">
          <span class="sl-ai-step-dot"></span>
          <span>${esc(st.label)}</span>
          <small>${esc(st.detail || "")}</small>
        </div>`
      )
      .join("");

    let bodyHtml = `<div class="sl-ai-steps">${stepsHtml}</div>`;
    if (job.status === "error") {
      bodyHtml += `<div class="sl-empty sl-err">${esc(job.error || "执行失败")}</div>`;
    } else if (job.status === "done") {
      const cv = job.cross_validation || {};
      const mrs = job.model_results || [];
      const picks = job.picks || [];
      if (cv.summary) {
        bodyHtml += `<div class="sl-ai-cv-box"><span><b>${esc(cv.summary)}</b></span><span class="sl-muted">${esc(job.data_summary || "")}</span></div>`;
      }
      if (picks.length) {
        bodyHtml += `
          <div class="sl-table-card">
            <div class="sl-chart-title">提取推荐标的（已自动归档至推荐记录，可一键量化回测）</div>
            <div class="sl-table-wrap">
              <table class="sl-table">
                <thead>
                  <tr><th>标的</th><th class="sl-num">现价</th><th>共识</th><th>入选逻辑与风险</th><th>操作</th></tr>
                </thead>
                <tbody>
                  ${picks.map((pk) => `
                    <tr>
                      <td><b>${esc(pk.name)}</b> <span class="sl-muted">${esc(pk.code)}</span></td>
                      <td class="sl-num">${pk.price > 0 ? Number(pk.price).toFixed(2) : "--"}</td>
                      <td><span class="sl-cat-pill is-preset">${pk.votes || 1}/${cv.ok_models || 1}</span></td>
                      <td class="sl-rsn-cell"><div>${esc(pk.reason)}</div>${pk.risk ? `<div class="sl-risk">⚠ ${esc(pk.risk)}</div>` : ""}</td>
                      <td class="sl-acts">
                        <button type="button" class="btn btn-primary btn-sm" data-ai-bt="${esc(pk.code)}">量化回测</button>
                        <button type="button" class="btn btn-ghost btn-sm" data-ai-add="${esc(pk.code)}" data-ai-name="${esc(pk.name)}">+自选</button>
                      </td>
                    </tr>`).join("")}
                </tbody>
              </table>
            </div>
          </div>`;
      }
      const okMrs = mrs.filter((x) => x.ok);
      if (okMrs.length) {
        const idx = Math.min(slState.ai.activeModelIdx || 0, okMrs.length - 1);
        const tabs = okMrs.length >= 2
          ? `<div class="sl-ai-model-tabs">${okMrs.map((m, i) => `<button type="button" class="chip ${i === idx ? "active" : ""}" data-ai-mtab="${i}">${esc(m.model_alias)}</button>`).join("")}</div>`
          : "";
        bodyHtml += `${tabs}<div class="sl-ai-md">${renderMdSafe(okMrs[idx].report_markdown || job.report_markdown || "")}</div>`;
      }
      const failMrs = mrs.filter((x) => !x.ok);
      if (failMrs.length) {
        bodyHtml += `<div class="sl-muted sl-err">部分模型失败：${failMrs.map((x) => `${esc(x.model_alias)}(${esc(x.error)})`).join("；")}</div>`;
      }
    }
    out.innerHTML = bodyHtml;

    out.querySelectorAll("[data-ai-mtab]").forEach((btn) => {
      btn.onclick = () => {
        slState.ai.activeModelIdx = Number(btn.dataset.aiMtab || 0);
        paintAiJob(job);
      };
    });
    out.querySelectorAll("[data-ai-bt]").forEach((btn) => {
      btn.onclick = () => {
        slState.btCode = btn.dataset.aiBt;
        slState.btCustomComposite = null;
        openDrawer("backtest");
        runBacktest();
      };
    });
    out.querySelectorAll("[data-ai-add]").forEach((btn) => {
      btn.onclick = async () => {
        const r = await apiPost("/api/watchlist", { code: btn.dataset.aiAdd, name: btn.dataset.aiName });
        if (r.ok) showToast(`已加入自选：${btn.dataset.aiName}`, "ok");
        else showToast(r.error || "添加失败", "error");
      };
    });
  }

  // ==================== AI 抽屉 4：推荐股票记录 ====================
  async function renderAiPicksDrawer(body) {
    body.innerHTML = '<div class="sl-empty">加载推荐记录中…</div>';
    const data = await apiGet(`/api/strategies/ai/picks?q=${encodeURIComponent(slState.ai.picksQuery || "")}`);
    slState.ai.picks = data.items || [];
    slState.ai.picksCount = slState.ai.picks.length;
    const rows = slState.ai.picks.map((r) => `
      <tr>
        <td><b>${esc(r.name)}</b> <span class="sl-muted">${esc(r.code)}</span></td>
        <td class="sl-num">${Number(r.rec_price || 0) > 0 ? Number(r.rec_price).toFixed(2) : "--"}</td>
        <td><div>${esc(r.prompt_label)}</div><div class="sl-muted">${esc(r.recommended_at)}</div></td>
        <td class="sl-rsn-cell"><div>${esc(r.basis)}</div>${r.model_name ? `<div class="sl-muted">模型：${esc(r.model_name)}</div>` : ""}</td>
        <td class="sl-acts">
          <button type="button" class="btn btn-primary btn-sm" data-pk-bt="${esc(r.code)}">量化回测</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pk-wl="${esc(r.code)}" data-pk-nm="${esc(r.name)}">+自选</button>
          <button type="button" class="sl-del-btn" data-pk-del="${esc(r.id)}">删</button>
        </td>
      </tr>`).join("");
    body.innerHTML = `
      <div class="sl-form-row">
        <input id="slAiPickQ" class="sl-search sl-grow" type="search" placeholder="按代码 / 名称 / 策略筛选…" value="${esc(slState.ai.picksQuery)}" />
        <button type="button" id="slAiPickFilterBtn" class="btn btn-secondary btn-sm">筛选</button>
        <button type="button" id="slAiPickClearBtn" class="btn btn-ghost btn-sm">清空全部</button>
      </div>
      <div class="sl-table-card">
        <div class="sl-table-wrap" style="max-height:66vh">
          <table class="sl-table">
            <thead><tr><th>标的</th><th class="sl-num">推荐价</th><th>来源策略与时间</th><th>依据与模型</th><th>操作</th></tr></thead>
            <tbody>${rows || '<tr><td colspan="5" class="sl-empty">暂无 AI 推荐记录</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    `;
    body.querySelector("#slAiPickFilterBtn").onclick = () => {
      slState.ai.picksQuery = body.querySelector("#slAiPickQ").value.trim();
      renderAiPicksDrawer(body);
    };
    body.querySelector("#slAiPickClearBtn").onclick = async () => {
      if (!confirm("确认清空全部 AI 推荐记录？")) return;
      await apiDelete("/api/strategies/ai/picks");
      renderAiPicksDrawer(body);
    };
    body.querySelectorAll("[data-pk-bt]").forEach((btn) => {
      btn.onclick = () => {
        slState.btCode = btn.dataset.pkBt;
        slState.btCustomComposite = null;
        openDrawer("backtest");
        runBacktest();
      };
    });
    body.querySelectorAll("[data-pk-wl]").forEach((btn) => {
      btn.onclick = async () => {
        const r = await apiPost("/api/watchlist", { code: btn.dataset.pkWl, name: btn.dataset.pkNm });
        showToast(r.ok ? `已加入自选：${btn.dataset.pkNm}` : (r.error || "添加失败"), r.ok ? "ok" : "error");
      };
    });
    body.querySelectorAll("[data-pk-del]").forEach((btn) => {
      btn.onclick = async () => {
        await apiDelete(`/api/strategies/ai/picks/${encodeURIComponent(btn.dataset.pkDel)}`);
        renderAiPicksDrawer(body);
      };
    });
  }

  // ==================== AI 抽屉 5：分析记录 ====================
  async function renderAiRecordsDrawer(body) {
    body.innerHTML = '<div class="sl-empty">加载分析记录中…</div>';
    const data = await apiGet(`/api/strategies/ai/records?q=${encodeURIComponent(slState.ai.recordsQuery || "")}`);
    slState.ai.records = data.items || [];
    slState.ai.recordsCount = slState.ai.records.length;
    const listHtml = slState.ai.records.map((r) => `
      <div class="sl-ai-rec-item">
        <div class="sl-ai-rec-head">
          <div>
            <b>${esc(r.prompt_label)}</b>
            ${r.target_code ? `<span class="sl-scope-pill is-single_stock">${esc(r.target_name || r.target_code)} (${esc(r.target_code)})</span>` : ""}
            <span class="sl-cat-pill is-trend">${esc(r.prompt_category)}</span>
            <span class="sl-cat-pill is-preset">${esc(r.consensus_label || "完成")}</span>
          </div>
          <div class="sl-acts">
            <span class="sl-muted">${esc(r.analyzed_at)}</span>
            <button type="button" class="sl-del-btn" data-rec-del="${esc(r.id)}">删</button>
          </div>
        </div>
        <div class="sl-muted">${esc(r.consensus_summary || "")}${r.model_summary ? ` · 模型：${esc(r.model_summary)}` : ""}</div>
        <details>
          <summary>展开完整分析报告</summary>
          <div class="sl-ai-md" style="margin-top:8px">${renderMdSafe(r.report_markdown || "")}</div>
        </details>
      </div>`).join("");
    body.innerHTML = `
      <div class="sl-form-row">
        <input id="slAiRecQ" class="sl-search sl-grow" type="search" placeholder="按标的 / 策略 / 摘要筛选…" value="${esc(slState.ai.recordsQuery)}" />
        <button type="button" id="slAiRecFilterBtn" class="btn btn-secondary btn-sm">筛选</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:8px">${listHtml || '<div class="sl-empty">暂无 AI 分析记录</div>'}</div>
    `;
    body.querySelector("#slAiRecFilterBtn").onclick = () => {
      slState.ai.recordsQuery = body.querySelector("#slAiRecQ").value.trim();
      renderAiRecordsDrawer(body);
    };
    body.querySelectorAll("[data-rec-del]").forEach((btn) => {
      btn.onclick = async () => {
        await apiDelete(`/api/strategies/ai/records/${encodeURIComponent(btn.dataset.recDel)}`);
        renderAiRecordsDrawer(body);
      };
    });
  }

  // ==================== 抽屉 1：单股回测 ====================
  function buildParamInputsHtml(strategyId) {
    const spec = findStrategy(strategyId);
    if (!spec || !spec.params || !spec.params.length) {
      return '<div class="sl-param-empty">当前为组合策略，各子策略按默认或已保存参数执行。</div>';
    }
    return spec.params.map((pm) => {
      const cur = slState.btParams[pm.key] !== undefined ? slState.btParams[pm.key] : pm.default;
      if (pm.type === "select") {
        return `<label class="sl-param"><span>${esc(pm.label)}</span>
          <select data-param-key="${esc(pm.key)}">${(pm.options || []).map((o) => `<option value="${esc(o)}" ${String(o) === String(cur) ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`;
      }
      return `<label class="sl-param"><span>${esc(pm.label)}</span>
        <input type="number" data-param-key="${esc(pm.key)}" value="${esc(cur)}" min="${esc(pm.min ?? "")}" max="${esc(pm.max ?? "")}" step="${esc(pm.step ?? (pm.type === "int" ? 1 : 0.1))}" /></label>`;
    }).join("");
  }

  function renderBacktestDrawer(body) {
    const wl = getWatchList();
    const activeLabel = slState.btCustomComposite ? `[临时组合] ${slState.btCustomComposite.name}` : "";
    body.innerHTML = `
      <div class="sl-bt-ctrl">
        <div class="sl-wl-chips">
          <span class="sl-muted">自选快捷：</span>
          ${wl.slice(0, 8).map((w) => `<button type="button" class="chip ${w.code === slState.btCode ? "active" : ""}" data-wl="${esc(w.code)}">${esc(w.name)}</button>`).join("")}
        </div>
        <div class="sl-form-row">
          <label><span>代码</span><input id="slBtCode" type="text" maxlength="6" value="${esc(slState.btCode)}" style="width:92px" /></label>
          <label class="sl-grow"><span>策略</span>
            <select id="slBtStrat">${activeLabel ? `<option value="__tmp__" selected>${esc(activeLabel)}</option>` : ""}${strategyOptionsHtml(slState.btCustomComposite ? "" : slState.btStrategyId)}</select>
          </label>
          <label><span>周期</span>
            <select id="slBtPeriod">
              <option value="1d" ${slState.btPeriod === "1d" ? "selected" : ""}>日 K</option>
              <option value="1w" ${slState.btPeriod === "1w" ? "selected" : ""}>周 K</option>
              <option value="60m" ${slState.btPeriod === "60m" ? "selected" : ""}>60 分</option>
              <option value="30m" ${slState.btPeriod === "30m" ? "selected" : ""}>30 分</option>
              <option value="15m" ${slState.btPeriod === "15m" ? "selected" : ""}>15 分（做T）</option>
              <option value="5m" ${slState.btPeriod === "5m" ? "selected" : ""}>5 分（超短做T）</option>
            </select>
          </label>
          <label><span>成交</span>
            <select id="slBtTiming">
              <option value="next_open" ${slState.btTiming === "next_open" ? "selected" : ""}>次日开盘</option>
              <option value="close" ${slState.btTiming === "close" ? "selected" : ""}>当日收盘</option>
            </select>
          </label>
          <label class="sl-chk"><input id="slBtT1" type="checkbox" ${slState.btT1 ? "checked" : ""} /><span>T+1（做T取消）</span></label>
          <button type="button" id="slBtRunBtn" class="btn btn-primary btn-sm">运行回测</button>
        </div>
        <div id="slBtParams" class="sl-params-row">${slState.btCustomComposite ? "" : buildParamInputsHtml(slState.btStrategyId)}</div>
      </div>
      <div id="slBtOutput"><div class="sl-empty">点击「运行回测」查看回测结果与买卖点标注图。</div></div>
    `;
    body.querySelectorAll("[data-wl]").forEach((btn) => {
      btn.onclick = () => {
        slState.btCode = btn.dataset.wl;
        body.querySelector("#slBtCode").value = slState.btCode;
        body.querySelectorAll("[data-wl]").forEach((x) => x.classList.toggle("active", x === btn));
        runBacktest();
      };
    });
    body.querySelector("#slBtStrat").onchange = (e) => {
      if (e.target.value === "__tmp__") return;
      slState.btCustomComposite = null;
      slState.btStrategyId = e.target.value;
      slState.btParams = {};
      body.querySelector("#slBtParams").innerHTML = buildParamInputsHtml(slState.btStrategyId);
    };
    body.querySelector("#slBtRunBtn").onclick = () => {
      slState.btCode = body.querySelector("#slBtCode").value.trim();
      slState.btPeriod = body.querySelector("#slBtPeriod").value;
      slState.btTiming = body.querySelector("#slBtTiming").value;
      slState.btT1 = body.querySelector("#slBtT1").checked;
      const pObj = {};
      body.querySelectorAll("[data-param-key]").forEach((el) => {
        pObj[el.dataset.paramKey] = el.tagName === "SELECT" ? el.value : Number(el.value);
      });
      slState.btParams = pObj;
      runBacktest();
    };
  }

  async function runBacktest() {
    const out = document.getElementById("slBtOutput");
    if (!out) return;
    out.innerHTML = '<div class="sl-empty">正在计算回测与指标…</div>';
    try {
      const payload = {
        code: slState.btCode,
        strategy_id: slState.btCustomComposite ? "tmp" : slState.btStrategyId,
        period: slState.btPeriod,
        limit: slState.btPeriod === "1d" ? 320 : 240,
        params: slState.btParams,
        execution_timing: slState.btTiming,
        t_plus_1: slState.btT1,
      };
      if (slState.btCustomComposite) payload.composite = slState.btCustomComposite;
      const res = await apiPost("/api/strategies/backtest", payload);
      if (!res.ok) throw new Error(res.error || "回测失败");
      slState.btResult = res;
      if (slState.drawerMode === "backtest") {
        requestAnimationFrame(() => paintBacktestResult(res));
      }
    } catch (err) {
      out.innerHTML = `<div class="sl-empty sl-err">${esc(err.message || "回测失败")}</div>`;
    }
  }

  function paintBacktestResult(res) {
    destroyCharts();
    const out = document.getElementById("slBtOutput");
    if (!out) return;
    const m = res.metrics || {};
    const metricChips = Object.entries(m.latest_metrics || {})
      .map(([k, v]) => `<span class="sl-kv-chip">${esc(k)} <b>${esc(v ?? "--")}</b></span>`)
      .join("");
    const tradeRows = (res.trades || []).slice().reverse().map((t) => `
      <tr>
        <td class="sl-mono">${esc(t.entry_time)}</td>
        <td class="sl-mono">${esc(t.exit_time)}</td>
        <td class="sl-num">${Number(t.entry_price).toFixed(res.is_etf ? 3 : 2)}</td>
        <td class="sl-num">${Number(t.exit_price).toFixed(res.is_etf ? 3 : 2)}</td>
        <td class="sl-num">${pctHtml(t.pnl_pct)}</td>
        <td class="sl-num">${t.pnl_yuan >= 0 ? `<span class="sl-up">+¥${Number(t.pnl_yuan).toFixed(0)}</span>` : `<span class="sl-down">-¥${Math.abs(Number(t.pnl_yuan)).toFixed(0)}</span>`}</td>
        <td class="sl-num">${Number(t.hold_bars)} 根</td>
        <td class="sl-rsn-cell">${esc(t.entry_reason)} → ${esc(t.exit_reason)}</td>
      </tr>
    `).join("");

    out.innerHTML = `
      <div class="sl-bt-head">
        <div>
          <strong>${esc(res.name)} (${esc(res.code)}) · ${esc(res.strategy_name)}</strong>
          <div class="sl-muted">${esc(res.start_date)} ~ ${esc(res.end_date)} · ${Number(res.bar_count)} 根 · ${res.execution_timing === "next_open" ? "次日/下根开盘成交" : "当根收盘成交"} · ${res.t_plus_1 ? "T+1" : "T+0（做T当日回转）"}</div>
        </div>
        <div class="sl-latest-sig">
          <span class="sl-sig-badge ${m.current_signal === 1 ? "is-buy" : m.current_signal === -1 ? "is-sell" : "is-hold"}">
            ${m.current_signal === 1 ? "当期买入" : m.current_signal === -1 ? "当期卖出" : "当期观望"}
          </span>
          <span class="sl-muted">${esc(m.latest_reason || "")}</span>
        </div>
      </div>
      <div class="sl-kpi-grid">
        <div class="sl-kpi"><small>策略总收益</small><b>${pctHtml(m.total_return_pct)}</b><span>终值 ¥${Number(m.final_equity || 0).toLocaleString("zh-CN")}</span></div>
        <div class="sl-kpi"><small>买入持有基准</small><b>${pctHtml(m.buy_hold_return_pct)}</b><span>超额 ${pctHtml(m.excess_return_pct)}</span></div>
        <div class="sl-kpi"><small>最大回撤</small><b class="sl-down">-${Number(m.max_drawdown_pct || 0).toFixed(2)}%</b><span>年化 ${pctHtml(m.annualized_return_pct)}</span></div>
        <div class="sl-kpi"><small>胜率 / 盈亏比</small><b>${Number(m.win_rate_pct || 0).toFixed(1)}%</b><span>盈亏比 ${Number(m.profit_factor || 0).toFixed(2)}</span></div>
        <div class="sl-kpi"><small>夏普 / 索提诺</small><b>${Number(m.sharpe_ratio || 0).toFixed(2)}</b><span>Sortino ${Number(m.sortino_ratio || 0).toFixed(2)}</span></div>
        <div class="sl-kpi"><small>交易笔数</small><b>${Number(m.trade_count || 0)} 笔</b><span>盈 ${Number(m.win_trades || 0)} / 亏 ${Number(m.loss_trades || 0)}</span></div>
      </div>
      ${metricChips ? `<div class="sl-kv-bar">${metricChips}</div>` : ""}
      <div class="sl-chart-grid">
        <div class="sl-chart-card">
          <div class="sl-chart-title">K 线与策略买卖点标注（红↑买 / 绿↓卖）</div>
          <div id="slKlinePlot" class="sl-plot"></div>
        </div>
        <div class="sl-chart-card">
          <div class="sl-chart-title">策略累计收益% vs 买入持有基准%</div>
          <div id="slEquityPlot" class="sl-plot"></div>
        </div>
      </div>
      <div class="sl-table-card">
        <div class="sl-chart-title">逐笔成交明细（含买卖明文理由）</div>
        <div class="sl-table-wrap">
          <table class="sl-table">
            <thead>
              <tr><th>买入</th><th>卖出</th><th class="sl-num">买价</th><th class="sl-num">卖价</th><th class="sl-num">收益率</th><th class="sl-num">盈亏额</th><th class="sl-num">持有</th><th>进出场理由</th></tr>
            </thead>
            <tbody>${tradeRows || '<tr><td colspan="8" class="sl-empty">样本期内未产生完整成交（可调整参数或周期重试）</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    `;

    const bars = res.bars || [];
    const kEl = document.getElementById("slKlinePlot");
    if (kEl && bars.length && typeof LightweightCharts !== "undefined") {
      const kc = LightweightCharts.createChart(kEl, {
        autoSize: true,
        layout: { attributionLogo: false, textColor: "#586b80", fontSize: 11, background: { color: "#fff" } },
        grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#eef2f6" } },
        timeScale: { timeVisible: res.period !== "1d" && res.period !== "1w", secondsVisible: false, borderColor: "#dce4ed" },
        rightPriceScale: { borderVisible: false },
      });
      slState.kChart = kc;
      const cs = kc.addCandlestickSeries({
        upColor: "#fa3561", downColor: "#00ae87", wickUpColor: "#fa3561", wickDownColor: "#00ae87",
        borderVisible: false, priceFormat: { type: "price", precision: res.is_etf ? 3 : 2, minMove: res.is_etf ? 0.001 : 0.01 },
      });
      cs.setData(bars.map((b) => ({ time: toChartTimeSafe(b.time, res.period), open: b.open, high: b.high, low: b.low, close: b.close })));
      if (Array.isArray(res.markers) && res.markers.length) {
        const mk = res.markers
          .map((x) => ({ ...x, time: toChartTimeSafe(x.time, res.period) }))
          .sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
        try { cs.setMarkers(mk); } catch (_e) {}
      }
      kc.timeScale().fitContent();
    }

    const curve = res.equity_curve || [];
    const eEl = document.getElementById("slEquityPlot");
    if (eEl && curve.length && typeof LightweightCharts !== "undefined") {
      const ec = LightweightCharts.createChart(eEl, {
        autoSize: true,
        layout: { attributionLogo: false, textColor: "#586b80", fontSize: 11, background: { color: "#fff" } },
        grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#eef2f6" } },
        timeScale: { timeVisible: res.period !== "1d" && res.period !== "1w", secondsVisible: false, borderColor: "#dce4ed" },
        rightPriceScale: { borderVisible: false },
      });
      slState.eqChart = ec;
      ec.addLineSeries({ color: "#2563eb", lineWidth: 2, title: "策略%" })
        .setData(curve.map((x) => ({ time: toChartTimeSafe(x.time, res.period), value: x.strategy_pct })));
      ec.addLineSeries({ color: "#94a3b8", lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Dashed, title: "基准%" })
        .setData(curve.map((x) => ({ time: toChartTimeSafe(x.time, res.period), value: x.benchmark_pct })));
      ec.timeScale().fitContent();
    }
  }

  // ==================== 抽屉 2：全市场透明扫描 ====================
  function renderScanDrawer(body) {
    const isMarket = ["all_market", "all_ashare", "all_etf"].includes(slState.scanUniverse);
    body.innerHTML = `
      <div class="sl-bt-ctrl">
        <div class="sl-form-row">
          <label class="sl-grow"><span>扫描策略 / 组合</span><select id="slScanStrat">${strategyOptionsHtml(slState.scanStrategyId)}</select></label>
          <label><span>扫描范围</span>
            <select id="slScanUniv">
              <option value="all_market" ${slState.scanUniverse === "all_market" ? "selected" : ""}>全部（A股 + ETF）</option>
              <option value="all_ashare" ${slState.scanUniverse === "all_ashare" ? "selected" : ""}>全市场 A 股</option>
              <option value="all_etf" ${slState.scanUniverse === "all_etf" ? "selected" : ""}>全市场 ETF</option>
              <option value="watchlist" ${slState.scanUniverse === "watchlist" ? "selected" : ""}>我的自选</option>
              <option value="custom" ${slState.scanUniverse === "custom" ? "selected" : ""}>自定义代码</option>
            </select>
          </label>
          <label id="slScanLimWrap" class="${isMarket ? "" : "hidden"}"><span>成交额活跃上限</span>
            <select id="slScanLim">
              <option value="60" ${slState.scanLimit === 60 ? "selected" : ""}>前 60 只</option>
              <option value="80" ${slState.scanLimit === 80 ? "selected" : ""}>前 80 只</option>
              <option value="120" ${slState.scanLimit === 120 ? "selected" : ""}>前 120 只</option>
              <option value="200" ${slState.scanLimit === 200 ? "selected" : ""}>前 200 只</option>
            </select>
          </label>
          <label><span>近几根内</span>
            <select id="slScanLb">
              ${[1, 3, 5, 10, 20].map((v) => `<option value="${v}" ${slState.scanLookback === v ? "selected" : ""}>近 ${v} 根</option>`).join("")}
            </select>
          </label>
          <label><span>信号过滤</span>
            <select id="slScanFilter">
              <option value="all" ${slState.scanFilter === "all" ? "selected" : ""}>全部</option>
              <option value="buy" ${slState.scanFilter === "buy" ? "selected" : ""}>仅买入</option>
              <option value="sell" ${slState.scanFilter === "sell" ? "selected" : ""}>仅卖出</option>
            </select>
          </label>
          <button type="button" id="slScanBtn" class="btn btn-primary btn-sm">开始扫描</button>
        </div>
        <div id="slScanCustomWrap" class="${slState.scanUniverse === "custom" ? "" : "hidden"} sl-mt-8">
          <input id="slScanCustom" class="sl-search" style="width:100%" placeholder="输入 6 位代码，逗号或空格分隔，例如：600519, 300750, 510300" value="${esc(slState.scanCustomCodes)}" />
        </div>
      </div>
      <div id="slScanOutput"><div class="sl-empty">直接从全市场实时快照（或自选/自定义代码）透明扫描，展示 3 步漏斗与精确指标。</div></div>
    `;
    body.querySelector("#slScanUniv").onchange = (e) => {
      slState.scanUniverse = e.target.value;
      body.querySelector("#slScanCustomWrap").classList.toggle("hidden", e.target.value !== "custom");
      body.querySelector("#slScanLimWrap").classList.toggle("hidden", !["all_market", "all_ashare", "all_etf"].includes(e.target.value));
    };
    body.querySelector("#slScanBtn").onclick = () => {
      slState.scanStrategyId = body.querySelector("#slScanStrat").value;
      slState.scanUniverse = body.querySelector("#slScanUniv").value;
      slState.scanLimit = Number(body.querySelector("#slScanLim").value || 80);
      slState.scanLookback = Number(body.querySelector("#slScanLb").value || 5);
      slState.scanFilter = body.querySelector("#slScanFilter").value;
      slState.scanCustomCodes = body.querySelector("#slScanCustom").value;
      runScan();
    };
  }

  async function runScan() {
    const out = document.getElementById("slScanOutput");
    if (!out) return;
    out.innerHTML = '<div class="sl-empty">正在拉取全市场快照并并发核算指标（首次拉取约需数秒）…</div>';
    try {
      const res = await apiPost("/api/strategies/scan", {
        strategy_id: slState.scanStrategyId,
        universe: slState.scanUniverse,
        scan_limit: slState.scanLimit,
        custom_codes: slState.scanCustomCodes,
        lookback_days: slState.scanLookback,
        signal_filter: slState.scanFilter,
      });
      if (!res.ok) throw new Error(res.error || "扫描失败");
      slState.scanResult = res;
      if (slState.drawerMode === "scan") paintScanResult(res);
    } catch (err) {
      out.innerHTML = `<div class="sl-empty sl-err">${esc(err.message || "扫描失败")}</div>`;
    }
  }

  function paintScanResult(res) {
    const out = document.getElementById("slScanOutput");
    if (!out) return;
    const f = res.funnel || {};
    const rows = (res.items || []).map((it) => {
      const metricsTxt = Object.entries(it.latest_metrics || {}).slice(0, 4).map(([k, v]) => `${k}:${v}`).join(" · ");
      return `
        <tr>
          <td><b>${esc(it.name)}</b> <span class="sl-muted">${esc(it.code)}</span></td>
          <td class="sl-num">${Number(it.price).toFixed(it.is_etf ? 3 : 2)}</td>
          <td class="sl-num">${pctHtml(it.pct)}</td>
          <td><span class="sl-sig-badge ${it.signal === 1 ? "is-buy" : it.signal === -1 ? "is-sell" : "is-hold"}">${esc(it.signal_label)}</span></td>
          <td class="sl-rsn-cell"><div>${esc(it.reason)}</div><div class="sl-muted">${esc(it.signal_time || "")}${metricsTxt ? " · " + esc(metricsTxt) : ""}</div></td>
          <td class="sl-num">${pctHtml(it.bt_return_pct)}</td>
          <td class="sl-num">${Number(it.bt_win_rate_pct || 0).toFixed(0)}%</td>
          <td class="sl-acts">
            <button type="button" class="btn btn-secondary btn-sm" data-sc-bt="${esc(it.code)}">回测</button>
            <button type="button" class="btn btn-ghost btn-sm" data-sc-add="${esc(it.code)}" data-sc-name="${esc(it.name)}" data-sc-etf="${it.is_etf ? 1 : 0}">+自选</button>
          </td>
        </tr>`;
    }).join("");

    out.innerHTML = `
      <div class="sl-funnel">
        <div class="sl-funnel-step"><small>1. 市场快照 / 源池</small><b>${Number(f.market_total || f.total_candidates || 0)} 只</b><span>${esc(res.universe_label)}</span></div>
        <div class="sl-funnel-arrow">→</div>
        <div class="sl-funnel-step"><small>2. 活跃样本有效 K 线</small><b>${Number(f.valid_bars || 0)} / ${Number(f.total_candidates || 0)} 只</b><span>${esc(res.strategy_name)}</span></div>
        <div class="sl-funnel-arrow">→</div>
        <div class="sl-funnel-step"><small>3. 信号分布（近${Number(res.lookback_days)}根）</small><b><em class="sl-up">买 ${Number(f.buy_count || 0)}</em> / <em class="sl-down">卖 ${Number(f.sell_count || 0)}</em> / 观望 ${Number(f.hold_count || 0)}</b><span>${esc(res.scanned_at)}</span></div>
      </div>
      <div class="sl-table-card">
        <div class="sl-table-wrap">
          <table class="sl-table">
            <thead>
              <tr><th>标的</th><th class="sl-num">现价</th><th class="sl-num">涨跌</th><th>信号</th><th>触发依据与精确指标值</th><th class="sl-num">近1年收益</th><th class="sl-num">胜率</th><th>操作</th></tr>
            </thead>
            <tbody>${rows || '<tr><td colspan="8" class="sl-empty">当前筛选条件下暂无命中标的</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    `;
    out.querySelectorAll("[data-sc-bt]").forEach((btn) => {
      btn.onclick = () => {
        slState.btCode = btn.dataset.scBt;
        slState.btStrategyId = res.strategy_id;
        slState.btCustomComposite = null;
        slState.btParams = {};
        openDrawer("backtest");
        runBacktest();
      };
    });
    out.querySelectorAll("[data-sc-add]").forEach((btn) => {
      btn.onclick = async () => {
        const r = await apiPost("/api/watchlist", { code: btn.dataset.scAdd, name: btn.dataset.scName, is_etf: Number(btn.dataset.scEtf) });
        if (r.ok) showToast(`已加入自选：${btn.dataset.scName}`, "ok");
        else showToast(r.error || "添加失败", "error");
      };
    });
  }

  // ==================== 抽屉 3：单股全策略 PK ====================
  function renderCompareDrawer(body) {
    const wl = getWatchList();
    body.innerHTML = `
      <div class="sl-bt-ctrl">
        <div class="sl-pk-inputs">
          <select id="slCmpWl">${wl.map((w) => `<option value="${esc(w.code)}" ${w.code === slState.cmpCode ? "selected" : ""}>${esc(w.name)} (${esc(w.code)})</option>`).join("")}</select>
          <input id="slCmpCode" type="text" maxlength="6" value="${esc(slState.cmpCode)}" placeholder="代码" />
          <select id="slCmpPeriod">
            <option value="1d" ${slState.cmpPeriod === "1d" ? "selected" : ""}>日 K</option>
            <option value="1w" ${slState.cmpPeriod === "1w" ? "selected" : ""}>周 K</option>
            <option value="60m" ${slState.cmpPeriod === "60m" ? "selected" : ""}>60 分</option>
            <option value="30m" ${slState.cmpPeriod === "30m" ? "selected" : ""}>30 分</option>
            <option value="15m" ${slState.cmpPeriod === "15m" ? "selected" : ""}>15 分（做T）</option>
            <option value="5m" ${slState.cmpPeriod === "5m" ? "selected" : ""}>5 分（超短做T）</option>
          </select>
          <button type="button" id="slCmpRunBtn" class="btn btn-primary btn-sm">开始全策略 PK</button>
        </div>
      </div>
      <div id="slCmpOutput">${slState.cmpResult ? "" : '<div class="sl-empty">点击「开始全策略 PK」横向对比 48 套单策略 + 12 套精选组合及自定义组合。</div>'}</div>
    `;
    body.querySelector("#slCmpWl").onchange = (e) => {
      body.querySelector("#slCmpCode").value = e.target.value;
      slState.cmpCode = e.target.value;
    };
    body.querySelector("#slCmpRunBtn").onclick = () => {
      slState.cmpCode = body.querySelector("#slCmpCode").value.trim();
      slState.cmpPeriod = body.querySelector("#slCmpPeriod").value;
      runCompare();
    };
    if (slState.cmpResult) paintCompareResult(slState.cmpResult);
  }

  async function runCompare() {
    const out = document.getElementById("slCmpOutput");
    if (!out) return;
    out.innerHTML = '<div class="sl-empty">正在批量计算 60+ 套策略与组合回测…</div>';
    try {
      const res = await apiPost("/api/strategies/compare", {
        code: slState.cmpCode,
        period: slState.cmpPeriod,
        limit: slState.cmpPeriod === "1d" ? 320 : 240,
        execution_timing: slState.cmpTiming,
        t_plus_1: true,
      });
      if (!res.ok) throw new Error(res.error || "PK 计算失败");
      slState.cmpResult = res;
      if (slState.drawerMode === "compare") paintCompareResult(res);
    } catch (err) {
      out.innerHTML = `<div class="sl-empty sl-err">${esc(err.message || "PK 计算失败")}</div>`;
    }
  }

  function paintCompareResult(res) {
    const out = document.getElementById("slCmpOutput");
    if (!out) return;
    const key = slState.cmpSortKey;
    const dir = slState.cmpSortDir;
    const rows = (res.rows || []).slice().sort((a, b) => (Number(a[key] || 0) - Number(b[key] || 0)) * dir);
    const th = (k, lbl) => `<th class="sl-num sl-sortable" data-sort="${k}">${lbl}${key === k ? (dir < 0 ? " ↓" : " ↑") : ""}</th>`;

    out.innerHTML = `
      <div class="sl-table-card">
        <div class="sl-chart-title">${esc(res.name)} (${esc(res.code)}) · ${esc(res.start_date)} ~ ${esc(res.end_date)} · 买入持有基准 ${pctHtml(res.buy_hold_return_pct)}</div>
        <div class="sl-table-wrap">
          <table class="sl-table">
            <thead>
              <tr>
                <th>#</th><th>策略</th><th>分类</th>
                ${th("total_return_pct", "总收益")}
                ${th("excess_return_pct", "超额")}
                ${th("max_drawdown_pct", "最大回撤")}
                ${th("sharpe_ratio", "夏普")}
                ${th("sortino_ratio", "索提诺")}
                ${th("win_rate_pct", "胜率")}
                ${th("trade_count", "笔数")}
                <th>信号</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((r, i) => `
                <tr class="sl-pk-row" data-pk-id="${esc(r.id)}">
                  <td>${i + 1}</td>
                  <td><b>${esc(r.name)}</b></td>
                  <td><span class="sl-cat-pill is-${esc(r.category)}">${esc(r.category_label)}</span></td>
                  <td class="sl-num">${pctHtml(r.total_return_pct)}</td>
                  <td class="sl-num">${pctHtml(r.excess_return_pct)}</td>
                  <td class="sl-num sl-down">-${Number(r.max_drawdown_pct || 0).toFixed(2)}%</td>
                  <td class="sl-num">${Number(r.sharpe_ratio || 0).toFixed(2)}</td>
                  <td class="sl-num">${Number(r.sortino_ratio || 0).toFixed(2)}</td>
                  <td class="sl-num">${Number(r.win_rate_pct || 0).toFixed(1)}%</td>
                  <td class="sl-num">${Number(r.trade_count || 0)}</td>
                  <td><span class="sl-sig-dot ${r.current_signal === 1 ? "is-buy" : r.current_signal === -1 ? "is-sell" : ""}">${r.current_signal === 1 ? "买" : r.current_signal === -1 ? "卖" : "平"}</span></td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
    out.querySelectorAll("[data-sort]").forEach((el) => {
      el.onclick = () => {
        const k = el.dataset.sort;
        if (slState.cmpSortKey === k) slState.cmpSortDir *= -1;
        else { slState.cmpSortKey = k; slState.cmpSortDir = k === "max_drawdown_pct" ? 1 : -1; }
        paintCompareResult(res);
      };
    });
    out.querySelectorAll("[data-pk-id]").forEach((tr) => {
      tr.onclick = () => {
        slState.btStrategyId = tr.dataset.pkId;
        slState.btCustomComposite = null;
        slState.btCode = res.code;
        slState.btPeriod = res.period;
        slState.btParams = {};
        openDrawer("backtest");
        runBacktest();
      };
    });
  }

  // ==================== 抽屉 4：自由策略组合器 ====================
  function renderCompositeDrawer(body) {
    const modeHints = {
      AND: "全部子策略均处于多头共振时买入；任一子策略触发卖出即卖（严格过滤震荡噪音）",
      OR: "任一子策略触发买入即买；过半子策略处于空头状态且有卖出信号时卖出（较积极）",
      MAJORITY: "超过半数子策略处于多头/空头共振时触发买卖（均衡过滤假信号）",
      SPLIT: "买卖拆分：用 A 策略找买点、用 B 策略管止盈/止损卖点",
    };
    const pickerHtml = slState.compMode === "SPLIT"
      ? `<div class="sl-split-row">
           <label><span>买入策略</span><select id="slCompBuy">${strategyOptionsHtml(slState.compBuyId, { includeComposites: false })}</select></label>
           <label><span>卖出策略</span><select id="slCompSell">${strategyOptionsHtml(slState.compSellId, { includeComposites: false })}</select></label>
         </div>`
      : `<div class="sl-comp-pills" id="slCompPills">
           ${slState.strategies.map((s) => `<button type="button" class="chip ${slState.compSelected.includes(s.id) ? "active" : ""}" data-csid="${esc(s.id)}">${esc(s.name)}</button>`).join("")}
         </div>`;

    body.innerHTML = `
      <div class="sl-comp-box">
        <div class="sl-section-head">
          <div class="sl-muted">${esc(modeHints[slState.compMode])}</div>
          <div class="btn-group" id="slCompModes">
            ${["AND", "OR", "MAJORITY", "SPLIT"].map((md) => `<button type="button" class="chip ${slState.compMode === md ? "active" : ""}" data-cmode="${md}">${md}</button>`).join("")}
          </div>
        </div>
        ${pickerHtml}
        <div class="sl-form-row sl-mt-8">
          <label class="sl-grow"><span>组合名称</span><input id="slCompName" type="text" maxlength="40" value="${esc(slState.compName)}" placeholder="例如：RSRS+MACD 双确认" /></label>
          <label><span>试跑代码</span><input id="slCompCode" type="text" maxlength="6" value="${esc(slState.cmpCode)}" style="width:92px" /></label>
          <button type="button" id="slCompTestBtn" class="btn btn-secondary">即时回测</button>
          <button type="button" id="slCompSaveBtn" class="btn btn-primary">保存至策略库</button>
        </div>
      </div>
    `;
    body.querySelector("#slCompModes").onclick = (e) => {
      const btn = e.target.closest("[data-cmode]");
      if (!btn) return;
      slState.compMode = btn.dataset.cmode;
      slState.compName = body.querySelector("#slCompName").value;
      renderCompositeDrawer(body);
    };
    const pills = body.querySelector("#slCompPills");
    if (pills) {
      pills.onclick = (e) => {
        const btn = e.target.closest("[data-csid]");
        if (!btn) return;
        const id = btn.dataset.csid;
        if (slState.compSelected.includes(id)) slState.compSelected = slState.compSelected.filter((x) => x !== id);
        else slState.compSelected.push(id);
        btn.classList.toggle("active");
      };
    }
    const buildCurrentComp = () => {
      const mode = slState.compMode;
      const name = body.querySelector("#slCompName").value.trim() || `${mode} 自定义组合`;
      if (mode === "SPLIT") {
        const bId = body.querySelector("#slCompBuy").value;
        const sId = body.querySelector("#slCompSell").value;
        return { name, mode, buy_strategy_id: bId, sell_strategy_id: sId, strategy_ids: [bId, sId] };
      }
      return { name, mode, strategy_ids: slState.compSelected.slice() };
    };
    body.querySelector("#slCompTestBtn").onclick = () => {
      const comp = buildCurrentComp();
      if (comp.mode !== "SPLIT" && comp.strategy_ids.length < 2) {
        showToast("请至少勾选 2 套内置策略", "error");
        return;
      }
      slState.btCustomComposite = comp;
      slState.btCode = body.querySelector("#slCompCode").value.trim() || slState.cmpCode;
      openDrawer("backtest");
      runBacktest();
    };
    body.querySelector("#slCompSaveBtn").onclick = async () => {
      const comp = buildCurrentComp();
      if (comp.mode !== "SPLIT" && comp.strategy_ids.length < 2) {
        showToast("请至少勾选 2 套内置策略", "error");
        return;
      }
      const r = await apiPost("/api/strategies/composites", comp);
      if (r.ok) {
        slState.composites = r.items || [];
        slState.compName = "";
        showToast("组合策略已保存至策略库", "ok");
        renderCatalogPills();
        renderCatalogTable();
        closeDrawer();
      } else {
        showToast(r.error || "保存失败", "error");
      }
    };
  }

  async function load(_subtab) {
    const host = document.getElementById("tab-strategies");
    if (!host) return;
    if (!slState.loaded) {
      host.innerHTML = '<div class="card sl-empty">加载策略库中…</div>';
      try {
        const [data, aiData] = await Promise.all([
          apiGet("/api/strategies/catalog"),
          apiGet("/api/strategies/ai/catalog").catch(() => null),
        ]);
        slState.categories = data.categories || [];
        slState.strategies = data.strategies || [];
        slState.presets = data.preset_composites || [];
        slState.composites = data.custom_composites || [];
        if (aiData && aiData.ok) {
          slState.ai.categories = aiData.categories || [];
          slState.ai.prompts = aiData.prompts || [];
          slState.ai.models = aiData.models || [];
          slState.ai.activeModelId = aiData.active_model_id || "";
          slState.ai.currentSlot = aiData.current_slot || null;
          slState.ai.totalBuiltin = Number(aiData.total_builtin || 45);
          slState.ai.totalCustom = Number(aiData.total_custom || 0);
          slState.ai.picksCount = Number(aiData.picks_count || 0);
          slState.ai.recordsCount = Number(aiData.records_count || 0);
          slState.ai.loaded = true;
          if (!slState.ai.runModelId && slState.ai.activeModelId) {
            slState.ai.runModelId = slState.ai.activeModelId;
          }
        }
        slState.loaded = true;
      } catch (err) {
        host.innerHTML = `<div class="card sl-empty sl-err">策略库加载失败：${esc(err.message)}</div>`;
        return;
      }
    }
    buildShell(host);
  }

  window.strategyLib = { load };
})();
