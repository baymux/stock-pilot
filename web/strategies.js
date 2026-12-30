/* Stock Pilot 策略库工作台（5 大类 25 套白盒策略 + 自由组合 + A 股回测 + 透明扫描） */
(function () {
  "use strict";

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const slState = {
    loaded: false,
    subtab: "catalog", // catalog | backtest | compare | scan
    categories: [],
    strategies: [],
    composites: [],
    catFilter: "all",
    keyword: "",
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
    compSelected: ["macd_cross", "rsi_reversion"],
    compBuyId: "ma_pullback",
    compSellId: "chandelier_exit",
    // scan
    scanStrategyId: "ma_cross",
    scanUniverse: "watchlist",
    scanCustomCodes: "",
    scanFilter: "all",
    scanLookback: 5,
    scanResult: null,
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

  function findComposite(id) {
    return slState.composites.find((c) => c.id === id) || null;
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

  function strategyOptionsHtml(selectedId) {
    const groups = slState.categories.map((cat) => {
      const opts = slState.strategies
        .filter((s) => s.category === cat.key)
        .map((s) => `<option value="${esc(s.id)}" ${s.id === selectedId ? "selected" : ""}>${esc(s.name)}</option>`)
        .join("");
      return `<optgroup label="${esc(cat.label)}">${opts}</optgroup>`;
    });
    if (slState.composites.length) {
      const cOpts = slState.composites
        .map((c) => `<option value="${esc(c.id)}" ${c.id === selectedId ? "selected" : ""}>[${esc(c.mode)}] ${esc(c.name)}</option>`)
        .join("");
      groups.unshift(`<optgroup label="我的组合">${cOpts}</optgroup>`);
    }
    return groups.join("");
  }

  function buildShell(host) {
    host.innerHTML = `
      <div class="sl-shell">
        <div class="sl-subbar">
          <div class="subtab-bar" id="slSubtabs" role="tablist" aria-label="策略库模块">
            <button type="button" class="subtab-btn ${slState.subtab === "catalog" ? "active" : ""}" data-sltab="catalog">策略大全 <em class="sl-pill-num">${slState.strategies.length + slState.composites.length}</em></button>
            <button type="button" class="subtab-btn ${slState.subtab === "backtest" ? "active" : ""}" data-sltab="backtest">单股回测</button>
            <button type="button" class="subtab-btn ${slState.subtab === "compare" ? "active" : ""}" data-sltab="compare">25 策略 PK 与组合</button>
            <button type="button" class="subtab-btn ${slState.subtab === "scan" ? "active" : ""}" data-sltab="scan">透明选股扫描</button>
          </div>
          <div class="sl-badge-note">纯本地公式引擎 · 零黑盒规则 · 仅供参考不构成投资建议</div>
        </div>
        <div id="slBody" class="sl-body"></div>
      </div>
    `;
    host.querySelector("#slSubtabs").onclick = (e) => {
      const btn = e.target.closest("[data-sltab]");
      if (!btn) return;
      slState.subtab = btn.dataset.sltab;
      host.querySelectorAll("#slSubtabs .subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (typeof persistRoute === "function") persistRoute("strategies", slState.subtab);
      renderBody();
    };
  }

  function renderBody() {
    destroyCharts();
    const body = document.getElementById("slBody");
    if (!body) return;
    if (slState.subtab === "catalog") renderCatalog(body);
    else if (slState.subtab === "backtest") renderBacktest(body);
    else if (slState.subtab === "compare") renderCompare(body);
    else if (slState.subtab === "scan") renderScan(body);
  }

  function jumpToSubtab(subtab) {
    slState.subtab = subtab;
    document.querySelectorAll("#slSubtabs .subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.sltab === subtab));
    if (typeof persistRoute === "function") persistRoute("strategies", subtab);
    renderBody();
  }

  // ==================== 1. 策略大全 ====================
  function renderCatalog(body) {
    const catButtons = [
      { key: "all", label: `全部 (${slState.strategies.length + slState.composites.length})` },
      ...slState.categories.map((c) => ({
        key: c.key,
        label: `${c.label} (${slState.strategies.filter((s) => s.category === c.key).length})`,
      })),
      { key: "custom", label: `我的组合 (${slState.composites.length})` },
    ];
    const kw = slState.keyword.trim().toLowerCase();
    const filteredComps = (slState.catFilter === "all" || slState.catFilter === "custom")
      ? slState.composites.filter((c) => !kw || `${c.name} ${c.mode} ${(c.strategy_ids || []).join(" ")}`.toLowerCase().includes(kw))
      : [];
    const filteredBuilt = slState.catFilter === "custom"
      ? []
      : slState.strategies.filter((s) => {
          if (slState.catFilter !== "all" && s.category !== slState.catFilter) return false;
          if (!kw) return true;
          return `${s.name} ${s.category_label} ${s.summary} ${s.formula} ${s.buy_rule} ${s.sell_rule}`.toLowerCase().includes(kw);
        });

    const compCards = filteredComps.map((c) => {
      const names = (c.strategy_ids || []).map((id) => findStrategy(id)?.name || id).join(" · ");
      const ruleTxt = c.mode === "SPLIT"
        ? `买入：${esc(findStrategy(c.buy_strategy_id)?.name || c.buy_strategy_id)} ／ 卖出：${esc(findStrategy(c.sell_strategy_id)?.name || c.sell_strategy_id)}`
        : `${esc(c.mode)} 组合：${esc(names)}`;
      return `
        <article class="sl-card sl-card-custom">
          <div class="sl-card-head">
            <span class="sl-cat-pill is-custom">组合 · ${esc(c.mode)}</span>
            <button type="button" class="sl-del-btn" data-del-comp="${esc(c.id)}" title="删除组合">删除</button>
          </div>
          <h4>${esc(c.name)}</h4>
          <p class="sl-card-sum">${ruleTxt}</p>
          <div class="sl-card-meta"><span>更新：${esc(c.updated_at || "--")}</span></div>
          <div class="sl-card-actions">
            <button type="button" class="btn btn-primary btn-sm" data-bt-id="${esc(c.id)}">回测验证</button>
            <button type="button" class="btn btn-secondary btn-sm" data-scan-id="${esc(c.id)}">扫描选股</button>
          </div>
        </article>`;
    }).join("");

    const builtCards = filteredBuilt.map((s) => `
      <article class="sl-card">
        <div class="sl-card-head">
          <span class="sl-cat-pill is-${esc(s.category)}">${esc(s.category_label)}</span>
          <span class="sl-param-cnt">${(s.params || []).length} 项可调参数</span>
        </div>
        <h4>${esc(s.name)}</h4>
        <p class="sl-card-sum">${esc(s.summary)}</p>
        <div class="sl-formula-box"><code>${esc(s.formula)}</code></div>
        <div class="sl-rules">
          <div><em class="sl-tag-buy">买</em> ${esc(s.buy_rule)}</div>
          <div><em class="sl-tag-sell">卖</em> ${esc(s.sell_rule)}</div>
        </div>
        <div class="sl-card-meta">
          <span>适用：${esc(s.best_for)}</span>
          <span class="sl-risk">提示：${esc(s.risk_note)}</span>
        </div>
        <div class="sl-card-actions">
          <button type="button" class="btn btn-primary btn-sm" data-bt-id="${esc(s.id)}">回测验证</button>
          <button type="button" class="btn btn-secondary btn-sm" data-scan-id="${esc(s.id)}">扫描选股</button>
        </div>
      </article>
    `).join("");

    body.innerHTML = `
      <div class="sl-toolbar card">
        <div class="sl-cat-pills" id="slCatPills">
          ${catButtons.map((b) => `<button type="button" class="chip ${slState.catFilter === b.key ? "active" : ""}" data-cat="${esc(b.key)}">${esc(b.label)}</button>`).join("")}
        </div>
        <input id="slSearchInput" class="sl-search" type="search" placeholder="搜策略名 / 指标 / 规则…" value="${esc(slState.keyword)}" />
      </div>
      <div class="sl-grid">
        ${compCards}${builtCards}
        ${!compCards && !builtCards ? '<div class="sl-empty">没有匹配当前筛选条件的策略</div>' : ""}
      </div>
    `;

    body.querySelector("#slCatPills").onclick = (e) => {
      const btn = e.target.closest("[data-cat]");
      if (!btn) return;
      slState.catFilter = btn.dataset.cat;
      renderCatalog(body);
    };
    const inp = body.querySelector("#slSearchInput");
    inp.oninput = () => {
      slState.keyword = inp.value;
      const pos = inp.selectionStart;
      renderCatalog(body);
      const nxt = document.getElementById("slSearchInput");
      if (nxt) { nxt.focus(); nxt.setSelectionRange(pos, pos); }
    };
    body.onclick = async (e) => {
      const btBtn = e.target.closest("[data-bt-id]");
      if (btBtn) {
        slState.btStrategyId = btBtn.dataset.btId;
        slState.btCustomComposite = null;
        slState.btParams = {};
        jumpToSubtab("backtest");
        runBacktest();
        return;
      }
      const scBtn = e.target.closest("[data-scan-id]");
      if (scBtn) {
        slState.scanStrategyId = scBtn.dataset.scanId;
        jumpToSubtab("scan");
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
          buildShell(document.getElementById("tab-strategies"));
          renderBody();
        } else {
          showToast(r.error || "删除失败", "error");
        }
      }
    };
  }

  // ==================== 2. 单股回测 ====================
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

  function renderBacktest(body) {
    const wl = getWatchList();
    const activeLabel = slState.btCustomComposite ? `[临时组合] ${slState.btCustomComposite.name}` : "";
    body.innerHTML = `
      <div class="card sl-bt-ctrl">
        <div class="sl-wl-chips">
          <span class="sl-muted">自选快捷：</span>
          ${wl.slice(0, 8).map((w) => `<button type="button" class="chip ${w.code === slState.btCode ? "active" : ""}" data-wl="${esc(w.code)}">${esc(w.name)}</button>`).join("")}
        </div>
        <div class="sl-form-row">
          <label><span>股票/ETF 代码</span><input id="slBtCode" type="text" maxlength="6" value="${esc(slState.btCode)}" placeholder="6位代码" /></label>
          <label class="sl-grow"><span>选择策略</span>
            <select id="slBtStrat">${activeLabel ? `<option value="__tmp__" selected>${esc(activeLabel)}</option>` : ""}${strategyOptionsHtml(slState.btCustomComposite ? "" : slState.btStrategyId)}</select>
          </label>
          <label><span>周期</span>
            <select id="slBtPeriod">
              <option value="1d" ${slState.btPeriod === "1d" ? "selected" : ""}>日 K</option>
              <option value="1w" ${slState.btPeriod === "1w" ? "selected" : ""}>周 K</option>
              <option value="60m" ${slState.btPeriod === "60m" ? "selected" : ""}>60 分</option>
              <option value="30m" ${slState.btPeriod === "30m" ? "selected" : ""}>30 分</option>
            </select>
          </label>
          <label><span>成交时机</span>
            <select id="slBtTiming">
              <option value="next_open" ${slState.btTiming === "next_open" ? "selected" : ""}>次日开盘（推荐）</option>
              <option value="close" ${slState.btTiming === "close" ? "selected" : ""}>当日收盘</option>
            </select>
          </label>
          <label class="sl-chk"><input id="slBtT1" type="checkbox" ${slState.btT1 ? "checked" : ""} /><span>A股 T+1</span></label>
          <button type="button" id="slBtRunBtn" class="btn btn-primary">运行回测</button>
        </div>
        <div id="slBtParams" class="sl-params-row">${slState.btCustomComposite ? "" : buildParamInputsHtml(slState.btStrategyId)}</div>
      </div>
      <div id="slBtOutput">${slState.btResult ? "" : '<div class="card sl-empty">点击「运行回测」，查看 K 线买卖点标注、净值对比曲线与逐笔明细。</div>'}</div>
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
    if (slState.btResult) paintBacktestResult(slState.btResult);
  }

  async function runBacktest() {
    const out = document.getElementById("slBtOutput");
    if (!out) return;
    out.innerHTML = '<div class="card sl-empty">正在计算回测与指标…</div>';
    try {
      const payload = {
        code: slState.btCode,
        strategy_id: slState.btCustomComposite ? "tmp" : slState.btStrategyId,
        period: slState.btPeriod,
        limit: 240,
        params: slState.btParams,
        execution_timing: slState.btTiming,
        t_plus_1: slState.btT1,
      };
      if (slState.btCustomComposite) payload.composite = slState.btCustomComposite;
      const res = await apiPost("/api/strategies/backtest", payload);
      if (!res.ok) throw new Error(res.error || "回测失败");
      slState.btResult = res;
      if (slState.subtab === "backtest") paintBacktestResult(res);
    } catch (err) {
      out.innerHTML = `<div class="card sl-empty sl-err">${esc(err.message || "回测失败")}</div>`;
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
    const subChips = (res.sub_signals || [])
      .map((ss) => {
        const badge = ss.latest_action === 1 ? "sl-up" : ss.latest_action === -1 ? "sl-down" : "";
        const txt = ss.latest_action === 1 ? "买" : ss.latest_action === -1 ? "卖" : "平";
        return `<span class="sl-kv-chip">${esc(ss.name)} <b class="${badge}">${txt}</b></span>`;
      })
      .join("");

    const tradeRows = (res.trades || []).slice().reverse().map((t) => `
      <tr>
        <td class="sl-mono">${esc(t.entry_time)}</td>
        <td class="sl-mono">${esc(t.exit_time)}</td>
        <td class="sl-num">${Number(t.entry_price).toFixed(res.is_etf ? 3 : 2)}</td>
        <td class="sl-num">${Number(t.exit_price).toFixed(res.is_etf ? 3 : 2)}</td>
        <td class="sl-num">${Number(t.shares).toLocaleString("zh-CN")}</td>
        <td class="sl-num">${pctHtml(t.pnl_pct)}</td>
        <td class="sl-num">${t.pnl_yuan >= 0 ? `<span class="sl-up">+¥${Number(t.pnl_yuan).toFixed(0)}</span>` : `<span class="sl-down">-¥${Math.abs(Number(t.pnl_yuan)).toFixed(0)}</span>`}</td>
        <td class="sl-num">${Number(t.hold_bars)} 根</td>
        <td class="sl-rsn-cell">${esc(t.entry_reason)} → ${esc(t.exit_reason)}</td>
      </tr>
    `).join("");

    out.innerHTML = `
      <div class="card sl-bt-head">
        <div>
          <strong>${esc(res.name)} (${esc(res.code)}) · ${esc(res.strategy_name)}</strong>
          <div class="sl-muted">${esc(res.start_date)} ~ ${esc(res.end_date)} · 共 ${Number(res.bar_count)} 根 · ${res.execution_timing === "next_open" ? "次日开盘成交（无未来函数）" : "当日收盘成交"} · ${res.t_plus_1 ? "T+1" : "无T+1"}</div>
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
        <div class="sl-kpi"><small>交易笔数</small><b>${Number(m.trade_count || 0)} 笔</b><span>盈 ${Number(m.win_trades || 0)} / 亏 ${Number(m.loss_trades || 0)} · 均持 ${Number(m.avg_hold_days || 0)} 根</span></div>
      </div>
      ${(metricChips || subChips) ? `<div class="sl-kv-bar">${metricChips}${subChips}</div>` : ""}
      <div class="sl-chart-grid">
        <div class="card sl-chart-card">
          <div class="sl-chart-title">K 线与策略买卖点标注（红↑买 / 绿↓卖）</div>
          <div id="slKlinePlot" class="sl-plot"></div>
        </div>
        <div class="card sl-chart-card">
          <div class="sl-chart-title">策略累计收益% vs 买入持有基准%</div>
          <div id="slEquityPlot" class="sl-plot"></div>
        </div>
      </div>
      <div class="card sl-table-card">
        <div class="sl-chart-title">逐笔成交明细（含买卖明文理由 · 扣除双边佣金与卖出印花税）</div>
        <div class="sl-table-wrap">
          <table class="sl-table">
            <thead>
              <tr>
                <th>买入时间</th><th>卖出时间</th><th class="sl-num">买价</th><th class="sl-num">卖价</th>
                <th class="sl-num">股数</th><th class="sl-num">收益率</th><th class="sl-num">盈亏额</th><th class="sl-num">持有</th><th>进出场理由</th>
              </tr>
            </thead>
            <tbody>${tradeRows || '<tr><td colspan="9" class="sl-empty">样本期内未产生完整成交（可调整周期或策略参数重试）</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    `;

    // 画 K 线与买卖点标注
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

    // 画净值对比曲线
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
      const sLine = ec.addLineSeries({ color: "#2563eb", lineWidth: 2, title: "策略%" });
      const bLine = ec.addLineSeries({ color: "#94a3b8", lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Dashed, title: "基准%" });
      sLine.setData(curve.map((x) => ({ time: toChartTimeSafe(x.time, res.period), value: x.strategy_pct })));
      bLine.setData(curve.map((x) => ({ time: toChartTimeSafe(x.time, res.period), value: x.benchmark_pct })));
      ec.timeScale().fitContent();
    }
  }

  // ==================== 3. 25 策略 PK 与自由组合 ====================
  function renderCompare(body) {
    const wl = getWatchList();
    const modeHints = {
      AND: "全部子策略同时触发买入才买；任一触发卖出即卖（最严谨，信号少）",
      OR: "任一子策略触发买入即买；半数以上触发卖出则卖（较积极）",
      MAJORITY: "超过半数子策略投票买入/卖出才执行（均衡过滤噪音）",
      SPLIT: "买卖拆分：用 A 策略找买点、用 B 策略管止盈/止损卖点",
    };

    const pickerHtml = slState.compMode === "SPLIT"
      ? `<div class="sl-split-row">
           <label><span>买入策略</span><select id="slCompBuy">${strategyOptionsHtml(slState.compBuyId).replace(/<optgroup label="我的组合">[\s\S]*?<\/optgroup>/, "")}</select></label>
           <label><span>卖出策略</span><select id="slCompSell">${strategyOptionsHtml(slState.compSellId).replace(/<optgroup label="我的组合">[\s\S]*?<\/optgroup>/, "")}</select></label>
         </div>`
      : `<div class="sl-comp-pills" id="slCompPills">
           ${slState.strategies.map((s) => `<button type="button" class="chip ${slState.compSelected.includes(s.id) ? "active" : ""}" data-csid="${esc(s.id)}">${esc(s.name)}</button>`).join("")}
         </div>`;

    body.innerHTML = `
      <div class="card sl-comp-box">
        <div class="sl-section-head">
          <div>
            <h3>自由策略组合器</h3>
            <div class="sl-muted">${esc(modeHints[slState.compMode])}</div>
          </div>
          <div class="btn-group" id="slCompModes">
            ${["AND", "OR", "MAJORITY", "SPLIT"].map((md) => `<button type="button" class="chip ${slState.compMode === md ? "active" : ""}" data-cmode="${md}">${md}</button>`).join("")}
          </div>
        </div>
        ${pickerHtml}
        <div class="sl-form-row sl-mt-8">
          <label class="sl-grow"><span>组合名称</span><input id="slCompName" type="text" maxlength="40" value="${esc(slState.compName)}" placeholder="例如：趋势动量双确认" /></label>
          <label><span>试跑代码</span><input id="slCompCode" type="text" maxlength="6" value="${esc(slState.cmpCode)}" /></label>
          <button type="button" id="slCompTestBtn" class="btn btn-secondary">即时回测组合</button>
          <button type="button" id="slCompSaveBtn" class="btn btn-primary">保存至策略库</button>
        </div>
      </div>

      <div class="card sl-bt-ctrl">
        <div class="sl-section-head">
          <div>
            <h3>单股 25+ 策略横向 PK 排行榜</h3>
            <div class="sl-muted">同一份 K 线批量跑完所有内置与已保存策略，按指标一键排序对比。</div>
          </div>
          <div class="sl-pk-inputs">
            <select id="slCmpWl">${wl.map((w) => `<option value="${esc(w.code)}" ${w.code === slState.cmpCode ? "selected" : ""}>${esc(w.name)} (${esc(w.code)})</option>`).join("")}</select>
            <input id="slCmpCode" type="text" maxlength="6" value="${esc(slState.cmpCode)}" placeholder="代码" />
            <select id="slCmpPeriod">
              <option value="1d" ${slState.cmpPeriod === "1d" ? "selected" : ""}>日 K</option>
              <option value="1w" ${slState.cmpPeriod === "1w" ? "selected" : ""}>周 K</option>
              <option value="60m" ${slState.cmpPeriod === "60m" ? "selected" : ""}>60 分</option>
              <option value="30m" ${slState.cmpPeriod === "30m" ? "selected" : ""}>30 分</option>
            </select>
            <button type="button" id="slCmpRunBtn" class="btn btn-primary">开始全策略 PK</button>
          </div>
        </div>
      </div>
      <div id="slCmpOutput">${slState.cmpResult ? "" : '<div class="card sl-empty">点击「开始全策略 PK」查看 25+ 套策略在同一标的上的历史表现对比。</div>'}</div>
    `;

    body.querySelector("#slCompModes").onclick = (e) => {
      const btn = e.target.closest("[data-cmode]");
      if (!btn) return;
      slState.compMode = btn.dataset.cmode;
      slState.compName = body.querySelector("#slCompName").value;
      renderCompare(body);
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
      jumpToSubtab("backtest");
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
        buildShell(document.getElementById("tab-strategies"));
        renderBody();
      } else {
        showToast(r.error || "保存失败", "error");
      }
    };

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
    out.innerHTML = '<div class="card sl-empty">正在并发跑完 25+ 套策略回测…</div>';
    try {
      const res = await apiPost("/api/strategies/compare", {
        code: slState.cmpCode,
        period: slState.cmpPeriod,
        limit: 240,
        execution_timing: slState.cmpTiming,
        t_plus_1: true,
      });
      if (!res.ok) throw new Error(res.error || "PK 计算失败");
      slState.cmpResult = res;
      if (slState.subtab === "compare") paintCompareResult(res);
    } catch (err) {
      out.innerHTML = `<div class="card sl-empty sl-err">${esc(err.message || "PK 计算失败")}</div>`;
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
      <div class="card sl-table-card">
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
                <th>最新信号</th>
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
        jumpToSubtab("backtest");
        runBacktest();
      };
    });
  }

  // ==================== 4. 透明选股扫描 ====================
  function renderScan(body) {
    body.innerHTML = `
      <div class="card sl-bt-ctrl">
        <div class="sl-form-row">
          <label class="sl-grow"><span>扫描策略 / 组合</span><select id="slScanStrat">${strategyOptionsHtml(slState.scanStrategyId)}</select></label>
          <label><span>扫描范围</span>
            <select id="slScanUniv">
              <option value="watchlist" ${slState.scanUniverse === "watchlist" ? "selected" : ""}>我的自选</option>
              <option value="core_etf" ${slState.scanUniverse === "core_etf" ? "selected" : ""}>核心 ETF 池 (19)</option>
              <option value="hot_stocks" ${slState.scanUniverse === "hot_stocks" ? "selected" : ""}>沪深热股 Top 30</option>
              <option value="custom" ${slState.scanUniverse === "custom" ? "selected" : ""}>自定义代码</option>
            </select>
          </label>
          <label><span>近几根内触发</span>
            <select id="slScanLb">
              ${[1, 3, 5, 10, 20].map((v) => `<option value="${v}" ${slState.scanLookback === v ? "selected" : ""}>近 ${v} 根</option>`).join("")}
            </select>
          </label>
          <label><span>信号过滤</span>
            <select id="slScanFilter">
              <option value="all" ${slState.scanFilter === "all" ? "selected" : ""}>全部标的</option>
              <option value="buy" ${slState.scanFilter === "buy" ? "selected" : ""}>仅看买入信号</option>
              <option value="sell" ${slState.scanFilter === "sell" ? "selected" : ""}>仅看卖出信号</option>
            </select>
          </label>
          <button type="button" id="slScanBtn" class="btn btn-primary">开始透明扫描</button>
        </div>
        <div id="slScanCustomWrap" class="${slState.scanUniverse === "custom" ? "" : "hidden"} sl-mt-8">
          <input id="slScanCustom" class="sl-search" style="width:100%" placeholder="输入 6 位代码，逗号或空格分隔，例如：600519, 300750, 510300" value="${esc(slState.scanCustomCodes)}" />
        </div>
      </div>
      <div id="slScanOutput">${slState.scanResult ? "" : '<div class="card sl-empty">选择策略与候选池后点击「开始透明扫描」，将展示 3 步筛查漏斗与每只标的的精确指标依据。</div>'}</div>
    `;

    body.querySelector("#slScanUniv").onchange = (e) => {
      slState.scanUniverse = e.target.value;
      body.querySelector("#slScanCustomWrap").classList.toggle("hidden", e.target.value !== "custom");
    };
    body.querySelector("#slScanBtn").onclick = () => {
      slState.scanStrategyId = body.querySelector("#slScanStrat").value;
      slState.scanUniverse = body.querySelector("#slScanUniv").value;
      slState.scanLookback = Number(body.querySelector("#slScanLb").value || 5);
      slState.scanFilter = body.querySelector("#slScanFilter").value;
      slState.scanCustomCodes = body.querySelector("#slScanCustom").value;
      runScan();
    };
    if (slState.scanResult) paintScanResult(slState.scanResult);
  }

  async function runScan() {
    const out = document.getElementById("slScanOutput");
    if (!out) return;
    out.innerHTML = '<div class="card sl-empty">正在并发拉取 K 线并逐只核算策略指标…</div>';
    try {
      const res = await apiPost("/api/strategies/scan", {
        strategy_id: slState.scanStrategyId,
        universe: slState.scanUniverse,
        custom_codes: slState.scanCustomCodes,
        lookback_days: slState.scanLookback,
        signal_filter: slState.scanFilter,
      });
      if (!res.ok) throw new Error(res.error || "扫描失败");
      slState.scanResult = res;
      if (slState.subtab === "scan") paintScanResult(res);
    } catch (err) {
      out.innerHTML = `<div class="card sl-empty sl-err">${esc(err.message || "扫描失败")}</div>`;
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
          <td class="sl-num sl-down">-${Number(it.bt_max_dd_pct || 0).toFixed(1)}%</td>
          <td class="sl-acts">
            <button type="button" class="btn btn-secondary btn-sm" data-sc-bt="${esc(it.code)}">回测</button>
            <button type="button" class="btn btn-ghost btn-sm" data-sc-add="${esc(it.code)}" data-sc-name="${esc(it.name)}" data-sc-etf="${it.is_etf ? 1 : 0}">+自选</button>
          </td>
        </tr>`;
    }).join("");

    out.innerHTML = `
      <div class="sl-funnel">
        <div class="sl-funnel-step"><small>1. 候选池</small><b>${Number(f.total_candidates || 0)} 只</b><span>${esc(res.universe_label)}</span></div>
        <div class="sl-funnel-arrow">→</div>
        <div class="sl-funnel-step"><small>2. 有效 K 线</small><b>${Number(f.valid_bars || 0)} 只</b><span>${esc(res.strategy_name)}</span></div>
        <div class="sl-funnel-arrow">→</div>
        <div class="sl-funnel-step"><small>3. 信号分布（近${Number(res.lookback_days)}根）</small><b><em class="sl-up">买 ${Number(f.buy_count || 0)}</em> / <em class="sl-down">卖 ${Number(f.sell_count || 0)}</em> / 观望 ${Number(f.hold_count || 0)}</b><span>${esc(res.scanned_at)}</span></div>
      </div>
      <div class="card sl-table-card">
        <div class="sl-table-wrap">
          <table class="sl-table">
            <thead>
              <tr>
                <th>标的</th><th class="sl-num">现价</th><th class="sl-num">涨跌</th><th>信号</th>
                <th>触发依据与精确指标值</th><th class="sl-num">近1年策略收益</th><th class="sl-num">胜率</th><th class="sl-num">回撤</th><th>操作</th>
              </tr>
            </thead>
            <tbody>${rows || '<tr><td colspan="9" class="sl-empty">当前筛选条件下暂无命中标的</td></tr>'}</tbody>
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
        jumpToSubtab("backtest");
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

  async function load(subtab) {
    const host = document.getElementById("tab-strategies");
    if (!host) return;
    if (subtab && ["catalog", "backtest", "compare", "scan"].includes(subtab)) slState.subtab = subtab;
    if (!slState.loaded) {
      host.innerHTML = '<div class="card sl-empty">加载策略库中…</div>';
      try {
        const data = await apiGet("/api/strategies/catalog");
        slState.categories = data.categories || [];
        slState.strategies = data.strategies || [];
        slState.composites = data.custom_composites || [];
        slState.loaded = true;
      } catch (err) {
        host.innerHTML = `<div class="card sl-empty sl-err">策略库加载失败：${esc(err.message)}</div>`;
        return;
      }
    }
    buildShell(host);
    renderBody();
  }

  window.strategyLib = { load };
})();
