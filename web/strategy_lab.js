/* Stock Pilot v6.9 — 策略选股实验室：真·全市场 6,900+ 透明核对 / 多策略漏斗 / 组合历史回测 / 一键投研直通 */
(() => {
  "use strict";

  const esc = (v) =>
    typeof escapeHtml === "function"
      ? escapeHtml(String(v ?? ""))
      : String(v ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");

  const fmtPct = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  };
  const pctCls = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "sl-up" : "sl-down";
  };

  let presets = [];
  let budgetCap = 0;
  let universeStats = { ashare: { count: 0 }, etf: { count: 0 }, total_count: 0 };
  let funnelRuns = [];
  let loadedOnce = false;

  // 全市场指标选股状态
  let indScope = "ashare";
  let indSelectedPreset = "ma_pullback";
  let indFilters = {
    asset_type: "all",
    exclude_st: true,
    min_amount_wan: "5000",
    pe_max: "",
    affordable_only: false,
    exclude_veto: true,
    ma_mode: "bull",
    macd_mode: "any",
    min_rsi14: "",
    max_rsi14: "",
    min_vol_ratio: "",
    min_pct_5d: "",
    max_pct_5d: "12",
    use_ai: false,
    max_results: 12,
  };
  let indRunning = false;
  let indRun = null;
  let indStepIdx = 1;
  let indChecked = new Set();
  let indExpandedCodes = new Set();

  // 多策略漏斗状态
  let multiScope = "ashare";
  let multiPresets = new Set(["ma_pullback", "macd_golden", "small_budget_momentum"]);
  let multiMatchMode = "multi";
  let multiAffordable = true;
  let multiExcludeSt = true;
  let multiUseAi = false;
  let multiRunning = false;
  let activeRunId = "";
  let expandedStepIdx = 1;
  let multiChecked = new Set();
  let multiExpandedCodes = new Set();

  // 回测弹窗状态
  let btModal = null;
  let btState = { codes: [], title: "", days: 60, initial_cash: 10000, loading: false, data: null, error: "" };

  function bindMoreMenuCloser() {
    const menu = document.getElementById("recMoreMenu");
    if (!menu || menu.dataset.boundClose) return;
    menu.dataset.boundClose = "1";
    menu.querySelectorAll(".subtab-btn").forEach((b) => {
      b.addEventListener("click", () => { menu.open = false; });
    });
    document.addEventListener("click", (e) => {
      if (menu.open && !menu.contains(e.target)) menu.open = false;
    });
  }

  async function ensureLoaded(force = false) {
    bindMoreMenuCloser();
    if (loadedOnce && !force) return;
    try {
      const r = await apiGet("/api/strategy-lab/presets");
      if (r && r.ok) {
        presets = Array.isArray(r.presets) ? r.presets : [];
        budgetCap = Number(r.budget_cap || 0);
        if (r.universe_stats) universeStats = r.universe_stats;
        funnelRuns = Array.isArray(r.runs) ? r.runs : [];
        loadedOnce = true;
        if (!indRun) {
          indRun = funnelRuns.find((x) => x.mode === "indicator") || null;
          if (indRun) indChecked = new Set((indRun.results || []).slice(0, 6).map((x) => x.code));
        }
        if (!activeRunId && funnelRuns.length) {
          const mr = funnelRuns.find((x) => x.mode === "multi") || funnelRuns[0];
          activeRunId = mr.id;
          multiChecked = new Set((mr.results || []).slice(0, 6).map((x) => x.code));
        }
      }
    } catch {}
  }

  function renderScopeBar(curScope, mk) {
    const aCnt = universeStats?.ashare?.count || 0;
    const eCnt = universeStats?.etf?.count || 0;
    const tCnt = universeStats?.total_count || (aCnt + eCnt);
    const items = [
      ["ashare", "全部 A 股", aCnt],
      ["etf", "全部 ETF", eCnt],
      ["all", "全市场 A股+ETF", tCnt],
      ["watchlist", "自选与核心池", 0],
    ];
    return `<div class="sl-scope-row">
      <span class="sl-scope-lbl">扫描范围</span>
      ${items.map(([k, lbl, cnt]) => `<button type="button" class="sl-scope-btn ${curScope === k ? "active" : ""}" data-sl-scope="${k}" data-sl-mk="${mk}">${esc(lbl)}${cnt > 0 ? ` <b>${cnt}</b>` : ""}</button>`).join("")}
    </div>`;
  }

  function renderFunnelSteps(steps, modeKey) {
    if (!Array.isArray(steps) || !steps.length) {
      return `<div class="sl-funnel-empty">点击「执行筛选」后，这里将透明展示 4 步全市场筛选漏斗（数据载入 → 每一条硬条件淘汰统计 → 日线指标逐条核对 → 人话结论/AI复核），点击任意步骤即可查看淘汰样本。</div>`;
    }
    const activeIdx = modeKey === "multi" ? expandedStepIdx : indStepIdx;
    const bars = steps.map((st, idx) => {
      const active = activeIdx === idx;
      const pct = steps[0].input_count > 0 ? Math.max(8, Math.round((st.remaining_count / steps[0].input_count) * 100)) : 0;
      const tone = idx === steps.length - 1 ? "is-final" : st.dropped_count > 0 ? "is-cut" : "is-base";
      return `<button type="button" class="sl-step-card ${tone} ${active ? "active" : ""}" data-sl-step="${idx}" data-sl-mk="${modeKey}">
        <div class="sl-step-top">
          <span class="sl-step-num">${st.step}</span>
          <b>${esc(st.title)}</b>
          ${idx < steps.length - 1 ? `<i class="sl-step-arrow">›</i>` : ""}
        </div>
        <div class="sl-step-nums">
          <strong>${st.remaining_count}</strong><small>只剩余</small>
          ${st.dropped_count > 0 ? `<em class="sl-drop-tag">淘汰 ${st.dropped_count}</em>` : `<em class="sl-keep-tag">起点</em>`}
        </div>
        <div class="sl-step-bar"><i style="width:${pct}%"></i></div>
        <p>${esc(st.summary)}</p>
      </button>`;
    }).join("");

    const curStep = steps[activeIdx];
    let detailHtml = "";
    if (curStep) {
      const dropped = Array.isArray(curStep.dropped_sample) ? curStep.dropped_sample : [];
      const stats = Array.isArray(curStep.strategy_stats) ? curStep.strategy_stats : [];
      const fb = Array.isArray(curStep.filter_breakdown) ? curStep.filter_breakdown : [];
      const srcBd = curStep.source_breakdown || null;
      const chipsParts = [];
      if (srcBd) {
        chipsParts.push(`<div class="sl-bd-chips">${Object.entries(srcBd).filter(([, v]) => v > 0).map(([k, v]) => `<span>${esc(k)} <b>${v}</b></span>`).join("")}</div>`);
      }
      if (fb.length) {
        chipsParts.push(`<div class="sl-fb-chips">${fb.map((x) => `<span class="sl-fb-chip">${esc(x.label)} <b>-${x.dropped} 只</b></span>`).join("")}</div>`);
      }
      if (stats.length) {
        chipsParts.push(`<div class="sl-bd-chips">${stats.map((s) => `<span>${esc(s.name)} <b>命中 ${s.hit_count}</b></span>`).join("")}</div>`);
      }
      const dropHtml = dropped.length
        ? `<div class="sl-drop-list">${dropped.map((d) => `<div class="sl-drop-item"><b>${esc(d.name)} <small>${esc(d.code)}</small></b><span>${esc(d.reason)}</span></div>`).join("")}</div>`
        : `<div class="muted small">本步骤无淘汰样本。</div>`;
      detailHtml = `<div class="sl-step-detail">
        <div class="sl-step-dhead"><b>步骤 ${curStep.step} 透明明细 · ${esc(curStep.title)}</b><span>输入 ${curStep.input_count} 只 → 淘汰 ${curStep.dropped_count} 只 → 剩余 ${curStep.remaining_count} 只</span></div>
        ${chipsParts.join("")}
        ${dropHtml}
      </div>`;
    }
    return `<div class="sl-funnel-grid">${bars}</div>${detailHtml}`;
  }

  function renderChecksDrawer(r) {
    const checks = Array.isArray(r.checks) ? r.checks : [];
    const why = r.ai_reason ? `AI 结论：${r.ai_reason}；${r.plain_summary || ""}` : (r.plain_summary || (r.hit_reasons || []).join("；") || r.headline || "符合筛选条件");
    const risk = r.risk_tip || "请结合持仓仓位与止损纪律独立决策，避免重仓追高。";
    const statusMap = { pass: "✅ 满足", fail: "❌ 不满足", missing: "⚠ 缺数据" };
    const gridHtml = checks.length
      ? `<div class="sl-checks-grid">${checks.map((c) => `
          <div class="sl-chk-card is-${esc(c.status || "missing")}">
            <div class="sl-chk-top"><b>${esc(c.name)}</b><span class="sl-chk-st">${statusMap[c.status] || "—"}</span></div>
            <div class="sl-chk-val">${esc(c.actual || "--")}</div>
            <div class="sl-chk-note">${esc(c.rule || "")}${c.plain ? ` · ${esc(c.plain)}` : ""}</div>
          </div>`).join("")}</div>`
      : `<div class="muted small">该条历史记录无逐项核对明细，重新执行筛选即可生成完整核对卡。</div>`;
    return `<div class="sl-plain-box">
      <div class="sl-plain-why"><strong>💡 为什么入选：</strong>${esc(why)}</div>
      <div class="sl-plain-risk"><strong>⚠ 注意风险：</strong>${esc(risk)}</div>
    </div>${gridHtml}`;
  }

  function renderResultTable(rows, checkedSet, expandedSet, modeKey) {
    if (!Array.isArray(rows) || !rows.length) {
      return `<div class="sl-empty">当前筛选条件下暂无命中标的，可放宽指标阈值、增大成交额门槛宽容度，或切换为「任一命中」。</div>`;
    }
    const trs = rows.map((r) => {
      const checked = checkedSet.has(r.code) ? "checked" : "";
      const isOpen = expandedSet.has(r.code);
      const tags = (r.hit_names || []).slice(0, 3).map((t) => `<span class="sl-tag">${esc(t)}</span>`).join("");
      const srcs = (r.sources || []).slice(0, 2).map((s) => esc(s.replace(/^题材:/, ""))).join(" / ");
      const plain = r.ai_reason
        ? `AI：${r.ai_reason}`
        : (r.plain_summary || (r.hit_reasons || []).join("；") || r.headline || "符合条件");
      const peTxt = r.is_etf ? "ETF" : (r.pe_ttm != null ? `PE ${Number(r.pe_ttm).toFixed(1)}` : "PE 缺");
      const mainRow = `<tr>
        <td class="sl-col-chk"><input type="checkbox" data-sl-chk="${esc(r.code)}" data-sl-mk="${modeKey}" ${checked} aria-label="选择${esc(r.name)}"></td>
        <td>
          <button type="button" class="sl-code-btn" data-sl-goto="${esc(r.code)}">
            <b>${esc(r.name)}</b>
            <small>${esc(r.code)} · ${peTxt}${srcs ? ` · ${srcs}` : ""}</small>
          </button>
        </td>
        <td class="sl-num"><b>¥${Number(r.price || 0).toFixed(r.is_etf ? 3 : 2)}</b><small class="${pctCls(r.pct_day)}">${fmtPct(r.pct_day)}</small></td>
        <td class="sl-num"><b>¥${Math.round(Number(r.lot_cost || 0))}</b><small class="${pctCls(r.pct_5d)}">5日 ${fmtPct(r.pct_5d)}</small></td>
        <td class="sl-num"><b>${r.score}</b><small>多头 ${r.bull_votes ?? 0}/6</small></td>
        <td><div class="sl-tags-wrap">${tags || `<span class="sl-tag is-soft">自定义</span>`}</div><small class="sl-sub-ind">RSI ${r.rsi14 ?? "--"} · 量比 ${r.vol_ratio ?? "--"}</small></td>
        <td class="sl-reason">${esc(plain)}</td>
        <td class="sl-act-col" style="white-space:nowrap">
          <button type="button" class="sl-check-toggle ${isOpen ? "open" : ""}" data-sl-expand="${esc(r.code)}" data-sl-mk="${modeKey}">${isOpen ? "收起 ▴" : "核对过程 ▾"}</button>
          <button type="button" class="sl-mini-btn" data-sl-goto="${esc(r.code)}">看图</button>
        </td>
      </tr>`;
      const detailRow = isOpen ? `<tr class="sl-detail-row"><td colspan="8">${renderChecksDrawer(r)}</td></tr>` : "";
      return mainRow + detailRow;
    }).join("");
    return `<div class="sl-table-wrap"><table class="sl-table">
      <thead><tr>
        <th class="sl-col-chk"></th>
        <th>标的 / 估值</th>
        <th class="sl-num">现价 / 当日</th>
        <th class="sl-num">1手 / 5日</th>
        <th class="sl-num">综合分</th>
        <th>命中策略 / 指标</th>
        <th>大白话入选理由</th>
        <th>过程 / 操作</th>
      </tr></thead>
      <tbody>${trs}</tbody>
    </table></div>`;
  }

  function renderIndicators() {
    const host = document.getElementById("rtab-indicators");
    if (!host) return;
    const presetCards = presets.map((p) => `
      <button type="button" class="sl-preset-card ${indSelectedPreset === p.id ? "active" : ""}" data-ind-preset="${esc(p.id)}">
        <div class="sl-pc-head">
          <span class="sl-pc-cat">${esc(p.category)}</span>
          <small>${esc(p.params_hint)}</small>
        </div>
        <b>${esc(p.name)}</b>
        <p>${esc(p.desc)}</p>
      </button>`).join("");

    const results = (indRun && indRun.results) || [];
    const checkedCodes = [...indChecked].filter((c) => results.some((r) => r.code === c));
    const selLabel = checkedCodes.length ? `已选 ${checkedCodes.length} 只` : `全量 ${results.length} 只`;

    host.innerHTML = `<div class="sl-wrap">
      <section class="sl-card">
        <div class="sl-card-head">
          <div>
            <h3>全市场条件与指标选股</h3>
            <span class="muted small">从全部 A 股/ETF 实时快照出发，逐条公开淘汰数量与每只股票的 ✅/❌/⚠ 核对过程</span>
          </div>
          <div class="sl-head-acts">
            <label class="sl-chk-inline"><input type="checkbox" id="slIndUseAi" ${indFilters.use_ai ? "checked" : ""}> AI 终审复核</label>
            <button type="button" class="btn btn-primary btn-sm" id="slIndRunBtn" ${indRunning ? "disabled" : ""}>${indRunning ? "全市场扫描中…" : "⚡ 开始全市场筛选"}</button>
          </div>
        </div>
        ${renderScopeBar(indScope, "ind")}
        <div class="sl-preset-grid">${presetCards}</div>
        <div class="sl-filter-grid">
          <label>日成交额 ≥（万元）
            <input type="number" id="slMinAmtWan" step="100" min="0" placeholder="5000" value="${esc(indFilters.min_amount_wan)}">
          </label>
          <label>PE-TTM 上限（A股）
            <input type="number" id="slPeMax" step="1" min="0" placeholder="不限（如 30）" value="${esc(indFilters.pe_max)}">
          </label>
          <label>均线形态
            <select id="slMaMode">
              <option value="any" ${indFilters.ma_mode === "any" ? "selected" : ""}>不限</option>
              <option value="bull" ${indFilters.ma_mode === "bull" ? "selected" : ""}>多头排列 (MA5&gt;20≥60)</option>
              <option value="above20" ${indFilters.ma_mode === "above20" ? "selected" : ""}>站稳 20 日线</option>
            </select>
          </label>
          <label>MACD 状态
            <select id="slMacdMode">
              <option value="any" ${indFilters.macd_mode === "any" ? "selected" : ""}>不限</option>
              <option value="golden" ${indFilters.macd_mode === "golden" ? "selected" : ""}>金叉区 (DIF&gt;DEA)</option>
              <option value="positive" ${indFilters.macd_mode === "positive" ? "selected" : ""}>红柱 (HIST&gt;0)</option>
            </select>
          </label>
          <label>RSI14 区间
            <div class="sl-range">
              <input type="number" id="slMinRsi" placeholder="最低" value="${esc(indFilters.min_rsi14)}" min="0" max="100">
              <span>~</span>
              <input type="number" id="slMaxRsi" placeholder="最高" value="${esc(indFilters.max_rsi14)}" min="0" max="100">
            </div>
          </label>
          <label>量比下限
            <input type="number" id="slMinVr" step="0.1" min="0" placeholder="如 1.2" value="${esc(indFilters.min_vol_ratio)}">
          </label>
          <label>5日涨幅%
            <div class="sl-range">
              <input type="number" id="slMinPct5" placeholder="最低" value="${esc(indFilters.min_pct_5d)}">
              <span>~</span>
              <input type="number" id="slMaxPct5" placeholder="最高" value="${esc(indFilters.max_pct_5d)}">
            </div>
          </label>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <label class="sl-chk-tile" style="flex:1"><input type="checkbox" id="slExcludeSt" ${indFilters.exclude_st ? "checked" : ""}> 剔除 ST</label>
            <label class="sl-chk-tile" style="flex:1"><input type="checkbox" id="slAffordable" ${indFilters.affordable_only ? "checked" : ""}> 买得起${budgetCap > 0 ? ` ≤¥${Math.round(budgetCap)}` : ""}</label>
          </div>
        </div>
      </section>

      <section class="sl-card">
        <div class="sl-card-head">
          <div>
            <h3>4 步透明筛选漏斗${indRun ? ` · ${esc(indRun.title)}` : ""}</h3>
            <span class="muted small">${indRun ? `点击任意步骤查看淘汰原因 · 运行于 ${esc(indRun.finished_at)} · 漏斗 ${esc(indRun.funnel_path)}${indRun.ai_note ? ` · ${esc(indRun.ai_note)}` : ""}` : "展示每一步输入、淘汰与剩余股票数量"}</span>
          </div>
          ${results.length ? `<div class="sl-head-acts">
            <span class="sl-sel-badge">${selLabel}</span>
            <button type="button" class="btn btn-secondary btn-sm" id="slIndBtBtn">📈 组合回测</button>
            <button type="button" class="btn btn-secondary btn-sm" id="slIndWatchBtn">⭐ 批量加自选</button>
            <button type="button" class="btn btn-primary btn-sm" id="slIndPipeBtn">🚀 送入一键投研</button>
          </div>` : ""}
        </div>
        ${renderFunnelSteps(indRun?.steps || [], "ind")}
      </section>

      <section class="sl-card">
        <div class="sl-card-head"><h3>筛选结果（${results.length} 只）</h3><span class="muted small">点「核对过程 ▾」即可逐条查看指标实际值、是否满足及大白话风险提示</span></div>
        ${renderResultTable(results, indChecked, indExpandedCodes, "ind")}
      </section>
    </div>`;

    host.querySelectorAll('[data-sl-scope][data-sl-mk="ind"]').forEach((btn) => {
      btn.addEventListener("click", () => {
        indScope = btn.dataset.slScope;
        if (indScope === "etf") indFilters.min_amount_wan = "1000";
        else if (indScope === "ashare" && indFilters.min_amount_wan === "1000") indFilters.min_amount_wan = "5000";
        renderIndicators();
      });
    });

    host.querySelectorAll("[data-ind-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.indPreset;
        indSelectedPreset = indSelectedPreset === pid ? "" : pid;
        const p = presets.find((x) => x.id === indSelectedPreset);
        if (p && p.recommended_filters) {
          indFilters = {
            ...indFilters,
            ma_mode: "any",
            macd_mode: "any",
            min_rsi14: "",
            max_rsi14: "",
            min_vol_ratio: "",
            min_pct_5d: "",
            max_pct_5d: "",
            affordable_only: false,
            ...p.recommended_filters,
          };
        }
        renderIndicators();
      });
    });

    const bindVal = (id, key, isBool = false) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("change", () => {
        indFilters[key] = isBool ? el.checked : el.value;
      });
    };
    bindVal("slIndUseAi", "use_ai", true);
    bindVal("slMinAmtWan", "min_amount_wan");
    bindVal("slPeMax", "pe_max");
    bindVal("slMaMode", "ma_mode");
    bindVal("slMacdMode", "macd_mode");
    bindVal("slMinRsi", "min_rsi14");
    bindVal("slMaxRsi", "max_rsi14");
    bindVal("slMinVr", "min_vol_ratio");
    bindVal("slMinPct5", "min_pct_5d");
    bindVal("slMaxPct5", "max_pct_5d");
    bindVal("slExcludeSt", "exclude_st", true);
    bindVal("slAffordable", "affordable_only", true);

    host.querySelectorAll('[data-sl-step][data-sl-mk="ind"]').forEach((btn) => {
      btn.addEventListener("click", () => {
        indStepIdx = Number(btn.dataset.slStep);
        renderIndicators();
      });
    });

    document.getElementById("slIndRunBtn")?.addEventListener("click", runIndicator);
    document.getElementById("slIndBtBtn")?.addEventListener("click", () => {
      openBacktest(pickCodes(results, indChecked), indRun?.title || "全市场选股组合");
    });
    document.getElementById("slIndPipeBtn")?.addEventListener("click", () => {
      sendToPipeline(pickCodes(results, indChecked), `全市场选股·${indRun?.title || "自定义"}`);
    });
    document.getElementById("slIndWatchBtn")?.addEventListener("click", () => batchAddWatch(results, indChecked));
    bindCommonTableEvents(host, results, indChecked, indExpandedCodes, renderIndicators);
  }

  function renderFunnel() {
    const host = document.getElementById("rtab-funnel");
    if (!host) return;
    const curRun = funnelRuns.find((r) => r.id === activeRunId) || funnelRuns[0] || null;
    if (curRun) activeRunId = curRun.id;
    const results = (curRun && curRun.results) || [];
    const checkedCodes = [...multiChecked].filter((c) => results.some((r) => r.code === c));
    const selLabel = checkedCodes.length ? `已选 ${checkedCodes.length} 只` : `全量 ${results.length} 只`;

    const histHtml = funnelRuns.length
      ? funnelRuns.map((r) => `
          <div class="sl-hist-item ${curRun && r.id === curRun.id ? "active" : ""}" data-sl-run-id="${esc(r.id)}">
            <div class="sl-hist-top">
              <b>${esc(r.title)}</b>
              <button type="button" class="sl-hist-del" data-sl-del-run="${esc(r.id)}" title="删除记录">×</button>
            </div>
            <div class="sl-hist-meta">
              <span class="sl-path-pill">${esc(r.funnel_path)}</span>
              <small>${esc(String(r.finished_at || r.started_at || "").slice(5, 16))}</small>
            </div>
          </div>`).join("")
      : `<div class="muted small" style="padding:12px 6px">暂无漏斗运行记录</div>`;

    const presetChips = presets.map((p) => `
      <button type="button" class="sl-chip ${multiPresets.has(p.id) ? "active" : ""}" data-mp-preset="${esc(p.id)}">
        ${multiPresets.has(p.id) ? "✓ " : ""}${esc(p.name)}
      </button>`).join("");

    host.innerHTML = `<div class="sl-funnel-layout">
      <aside class="sl-aside">
        <div class="sl-aside-head"><b>选股过程记录 (${funnelRuns.length})</b></div>
        <div class="sl-hist-list">${histHtml}</div>
      </aside>
      <div class="sl-main">
        <section class="sl-card">
          <div class="sl-card-head">
            <div>
              <h3>多策略共振漏斗（全市场透明核对）</h3>
              <span class="muted small">选择扫描范围与多条策略，全程记录每一步淘汰数、策略命中数与每只股票的逐项核对卡</span>
            </div>
            <button type="button" class="btn btn-primary btn-sm" id="slMultiRunBtn" ${multiRunning ? "disabled" : ""}>${multiRunning ? "漏斗执行中…" : "🚀 执行多策略漏斗"}</button>
          </div>
          ${renderScopeBar(multiScope, "multi")}
          <div class="sl-chip-group">${presetChips}</div>
          <div class="sl-multi-opts">
            <label>共振规则
              <select id="slMatchMode">
                <option value="multi" ${multiMatchMode === "multi" ? "selected" : ""}>共振（至少命中 2 条）</option>
                <option value="all" ${multiMatchMode === "all" ? "selected" : ""}>严格（全部命中）</option>
                <option value="any" ${multiMatchMode === "any" ? "selected" : ""}>宽松（任一命中）</option>
              </select>
            </label>
            <label class="sl-chk-inline"><input type="checkbox" id="slMultiSt" ${multiExcludeSt ? "checked" : ""}> 剔除 ST</label>
            <label class="sl-chk-inline"><input type="checkbox" id="slMultiAff" ${multiAffordable ? "checked" : ""}> 只看买得起${budgetCap > 0 ? ` (≤¥${Math.round(budgetCap)})` : ""}</label>
            <label class="sl-chk-inline"><input type="checkbox" id="slMultiAi" ${multiUseAi ? "checked" : ""}> AI 终审复核</label>
          </div>
        </section>

        <section class="sl-card">
          <div class="sl-card-head">
            <div>
              <h3>执行工作流与淘汰明细${curRun ? ` · ${esc(curRun.title)}` : ""}</h3>
              <span class="muted small">${curRun ? `点击任意步骤查看各规则淘汰数与样本 · 漏斗 ${esc(curRun.funnel_path)}${curRun.ai_note ? ` · ${esc(curRun.ai_note)}` : ""}` : "等待执行"}</span>
            </div>
            ${results.length ? `<div class="sl-head-acts">
              <span class="sl-sel-badge">${selLabel}</span>
              <button type="button" class="btn btn-secondary btn-sm" id="slMultiBtBtn">📈 组合回测</button>
              <button type="button" class="btn btn-secondary btn-sm" id="slMultiWatchBtn">⭐ 批量加自选</button>
              <button type="button" class="btn btn-primary btn-sm" id="slMultiPipeBtn">🚀 送入一键投研</button>
            </div>` : ""}
          </div>
          ${renderFunnelSteps(curRun?.steps || [], "multi")}
        </section>

        <section class="sl-card">
          <div class="sl-card-head"><h3>最终留精结果（${results.length} 只）</h3><span class="muted small">点击每行「核对过程 ▾」查看大白话理由与逐项指标检查</span></div>
          ${renderResultTable(results, multiChecked, multiExpandedCodes, "multi")}
        </section>
      </div>
    </div>`;

    host.querySelectorAll('[data-sl-scope][data-sl-mk="multi"]').forEach((btn) => {
      btn.addEventListener("click", () => {
        multiScope = btn.dataset.slScope;
        renderFunnel();
      });
    });
    host.querySelectorAll("[data-sl-run-id]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("[data-sl-del-run]")) return;
        activeRunId = row.dataset.slRunId;
        const r = funnelRuns.find((x) => x.id === activeRunId);
        multiChecked = new Set(((r && r.results) || []).slice(0, 6).map((x) => x.code));
        multiExpandedCodes.clear();
        renderFunnel();
      });
    });
    host.querySelectorAll("[data-sl-del-run]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const rid = btn.dataset.slDelRun;
        await apiDelete("/api/strategy-lab/runs/" + encodeURIComponent(rid));
        funnelRuns = funnelRuns.filter((x) => x.id !== rid);
        if (activeRunId === rid) activeRunId = funnelRuns[0]?.id || "";
        renderFunnel();
      });
    });
    host.querySelectorAll("[data-mp-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.mpPreset;
        if (multiPresets.has(pid)) multiPresets.delete(pid);
        else multiPresets.add(pid);
        renderFunnel();
      });
    });
    document.getElementById("slMatchMode")?.addEventListener("change", (e) => { multiMatchMode = e.target.value; });
    document.getElementById("slMultiSt")?.addEventListener("change", (e) => { multiExcludeSt = e.target.checked; });
    document.getElementById("slMultiAff")?.addEventListener("change", (e) => { multiAffordable = e.target.checked; });
    document.getElementById("slMultiAi")?.addEventListener("change", (e) => { multiUseAi = e.target.checked; });
    document.getElementById("slMultiRunBtn")?.addEventListener("click", runMulti);
    host.querySelectorAll('[data-sl-step][data-sl-mk="multi"]').forEach((btn) => {
      btn.addEventListener("click", () => {
        expandedStepIdx = Number(btn.dataset.slStep);
        renderFunnel();
      });
    });
    document.getElementById("slMultiBtBtn")?.addEventListener("click", () => {
      openBacktest(pickCodes(results, multiChecked), curRun?.title || "多策略漏斗组合");
    });
    document.getElementById("slMultiPipeBtn")?.addEventListener("click", () => {
      sendToPipeline(pickCodes(results, multiChecked), curRun?.title || "多策略漏斗");
    });
    document.getElementById("slMultiWatchBtn")?.addEventListener("click", () => batchAddWatch(results, multiChecked));
    bindCommonTableEvents(host, results, multiChecked, multiExpandedCodes, renderFunnel);
  }

  function pickCodes(rows, checkedSet) {
    const picked = [...checkedSet].filter((c) => rows.some((r) => r.code === c));
    return picked.length ? picked : rows.map((r) => r.code).slice(0, 12);
  }

  function bindCommonTableEvents(host, rows, checkedSet, expandedSet, rerender) {
    host.querySelectorAll("[data-sl-chk]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const c = cb.dataset.slChk;
        if (cb.checked) checkedSet.add(c);
        else checkedSet.delete(c);
        rerender();
      });
    });
    host.querySelectorAll("[data-sl-expand]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = btn.dataset.slExpand;
        if (expandedSet.has(c)) expandedSet.delete(c);
        else expandedSet.add(c);
        rerender();
      });
    });
    host.querySelectorAll("[data-sl-goto]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (typeof state !== "undefined") state.currentCode = btn.dataset.slGoto;
        if (typeof switchTab === "function") switchTab("chart");
      });
    });
  }

  async function runIndicator() {
    if (indRunning) return;
    indRunning = true;
    renderIndicators();
    try {
      const payload = {
        mode: "indicator",
        scope: indScope,
        preset_ids: indSelectedPreset ? [indSelectedPreset] : [],
        match_mode: "any",
        custom_filters: { ...indFilters },
        use_ai: Boolean(indFilters.use_ai),
        max_results: Number(indFilters.max_results || 12),
      };
      const res = await apiPost("/api/strategy-lab/run", payload);
      if (res && res.ok && res.run) {
        indRun = res.run;
        indStepIdx = 1;
        funnelRuns = [res.run, ...funnelRuns.filter((x) => x.id !== res.run.id)].slice(0, 30);
        indChecked = new Set((res.run.results || []).slice(0, 6).map((x) => x.code));
        indExpandedCodes = new Set((res.run.results || []).slice(0, 1).map((x) => x.code));
        if (typeof showToast === "function") showToast(`筛选完成：${res.run.funnel_path}`, "ok");
      } else {
        throw new Error(res?.error || "筛选失败");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(err.message || "筛选失败", "error");
    } finally {
      indRunning = false;
      renderIndicators();
    }
  }

  async function runMulti() {
    if (multiRunning) return;
    if (!multiPresets.size) {
      if (typeof showToast === "function") showToast("请至少勾选 1 条策略", "error");
      return;
    }
    multiRunning = true;
    renderFunnel();
    try {
      const res = await apiPost("/api/strategy-lab/run", {
        mode: "multi",
        scope: multiScope,
        preset_ids: [...multiPresets],
        match_mode: multiMatchMode,
        custom_filters: { affordable_only: multiAffordable, exclude_st: multiExcludeSt, exclude_veto: true },
        use_ai: multiUseAi,
        max_results: 12,
      });
      if (res && res.ok && res.run) {
        funnelRuns = [res.run, ...funnelRuns.filter((x) => x.id !== res.run.id)].slice(0, 30);
        activeRunId = res.run.id;
        expandedStepIdx = 1;
        multiChecked = new Set((res.run.results || []).slice(0, 6).map((x) => x.code));
        multiExpandedCodes = new Set((res.run.results || []).slice(0, 1).map((x) => x.code));
        if (typeof showToast === "function") showToast(`多策略漏斗完成：${res.run.funnel_path}`, "ok");
      } else {
        throw new Error(res?.error || "漏斗执行失败");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(err.message || "漏斗执行失败", "error");
    } finally {
      multiRunning = false;
      renderFunnel();
    }
  }

  async function batchAddWatch(rows, checkedSet) {
    const codes = pickCodes(rows, checkedSet);
    let okN = 0;
    for (const c of codes.slice(0, 8)) {
      const row = rows.find((r) => r.code === c) || {};
      try {
        const r = await apiPost("/api/watchlist", { code: c, name: row.name || c, is_etf: Boolean(row.is_etf) });
        if (r && r.ok) okN++;
      } catch {}
    }
    if (typeof showToast === "function") showToast(`已将 ${okN} 只标的加入「我的自选」`, "ok");
  }

  async function sendToPipeline(codes, sourceLabel = "策略选股") {
    const list = (codes || []).filter((c) => /^\d{6}$/.test(String(c))).slice(0, 12);
    if (!list.length) {
      if (typeof showToast === "function") showToast("当前没有可送入一键投研的标的", "error");
      return;
    }
    try {
      const res = await apiPost("/api/pipeline/run", {
        scan_mode: "fast_scan",
        mode: "smart_time",
        custom_codes: list,
        custom_source_label: sourceLabel,
        add_real_plan: true,
        add_paper: true,
      });
      if (res && res.ok) {
        if (btModal) btModal.classList.add("hidden");
        if (typeof showToast === "function") showToast(`已将 ${list.length} 只标的送入「一键投研」四步深审`, "ok");
        if (typeof switchTab === "function") switchTab("pipeline");
        window.dispatchEvent(new Event("pilot-pipeline-updated"));
      } else {
        throw new Error(res?.error || "启动一键投研失败");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(err.message || "启动失败", "error");
    }
  }

  /* ==================== 📈 策略组合历史回测弹窗 ==================== */
  function buildBtSvg(curve) {
    if (!Array.isArray(curve) || curve.length < 2) return `<div class="muted small">暂无足够净值数据绘制曲线</div>`;
    const W = 680, H = 200, PL = 46, PR = 16, PT = 14, PB = 26;
    const vals = [];
    for (const pt of curve) {
      vals.push(Number(pt.portfolio_pct || 0));
      if (pt.benchmark_pct != null) vals.push(Number(pt.benchmark_pct));
    }
    let minV = Math.min(0, ...vals), maxV = Math.max(0, ...vals);
    if (maxV - minV < 1) { maxV += 1; minV -= 1; }
    const pad = (maxV - minV) * 0.12;
    minV -= pad; maxV += pad;
    const xOf = (i) => PL + (i / (curve.length - 1)) * (W - PL - PR);
    const yOf = (v) => PT + (1 - (v - minV) / (maxV - minV)) * (H - PT - PB);
    const pLine = curve.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(Number(pt.portfolio_pct || 0)).toFixed(1)}`).join(" ");
    const bPts = curve.map((pt, i) => pt.benchmark_pct != null ? [xOf(i), yOf(Number(pt.benchmark_pct))] : null).filter(Boolean);
    const bLine = bPts.length > 1 ? bPts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ") : "";
    const gridYs = [minV, 0, maxV].map((v) => ({ v, y: yOf(v).toFixed(1) }));
    return `<svg viewBox="0 0 ${W} ${H}" class="sl-bt-svg" role="img" aria-label="组合净值与沪深300基准对比图">
      ${gridYs.map((g) => `<line x1="${PL}" y1="${g.y}" x2="${W - PR}" y2="${g.y}" stroke="${g.v === 0 ? "#cbd5e1" : "#f1f5f9"}" stroke-dasharray="${g.v === 0 ? "4,4" : ""}"/>
        <text x="${PL - 6}" y="${Number(g.y) + 4}" text-anchor="end" font-size="10.5" fill="#64748b">${g.v > 0 ? "+" : ""}${g.v.toFixed(1)}%</text>`).join("")}
      ${bLine ? `<path d="${bLine}" fill="none" stroke="#94a3b8" stroke-width="1.8" stroke-dasharray="4,3"/>` : ""}
      <path d="${pLine}" fill="none" stroke="#2563eb" stroke-width="2.4" stroke-linejoin="round"/>
      <text x="${PL}" y="${H - 6}" font-size="10.5" fill="#64748b">${esc(curve[0].date)}</text>
      <text x="${W - PR}" y="${H - 6}" text-anchor="end" font-size="10.5" fill="#64748b">${esc(curve[curve.length - 1].date)}</text>
    </svg>
    <div class="sl-bt-legend">
      <span><i style="background:#2563eb"></i>选中等权组合</span>
      <span><i style="background:#94a3b8"></i>沪深300ETF (510300)</span>
    </div>`;
  }

  function ensureBtModal() {
    if (btModal) return btModal;
    const el = document.createElement("div");
    el.id = "strategyBacktestModal";
    el.className = "v5-brief-modal hidden";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.innerHTML = `<div class="v5-brief-backdrop" data-bt-close="1"></div>
      <div class="v5-brief-dialog sl-bt-dialog">
        <div class="v5-brief-mhead">
          <div>
            <h3 id="slBtTitle">📈 策略组合历史回测</h3>
            <small id="slBtMeta">等权买入持有前复权日线（含双边费率估算），对比沪深300ETF</small>
          </div>
          <button type="button" class="v5-brief-close" data-bt-close="1" aria-label="关闭弹窗">×</button>
        </div>
        <div class="v5-brief-mbody" id="slBtBody"></div>
        <div class="v5-brief-mfoot">
          <span class="small muted">历史回测仅供研究参考，不代表未来收益</span>
          <div style="display:flex;gap:8px;align-items:center">
            <button type="button" class="btn btn-primary btn-sm" id="slBtPipeBtn">🚀 送入一键投研</button>
            <button type="button" class="btn btn-secondary btn-sm" data-bt-close="1">关闭</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(el);
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-bt-close]")) el.classList.add("hidden");
    });
    el.querySelector("#slBtPipeBtn")?.addEventListener("click", () => {
      sendToPipeline(btState.codes, btState.title || "回测精选组合");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && btModal && !btModal.classList.contains("hidden")) btModal.classList.add("hidden");
    });
    btModal = el;
    return el;
  }

  function renderBtModal() {
    const modal = ensureBtModal();
    const titleEl = modal.querySelector("#slBtTitle");
    const metaEl = modal.querySelector("#slBtMeta");
    const bodyEl = modal.querySelector("#slBtBody");
    if (titleEl) titleEl.textContent = `📈 组合历史回测 · ${btState.title || "精选组合"}`;
    const ctrlBar = `<div class="sl-bt-ctrl">
      <div class="sl-bt-days">${[30, 60, 120, 240].map((d) => `<button type="button" class="sl-chip ${btState.days === d ? "active" : ""}" data-bt-days="${d}">${d} 日</button>`).join("")}</div>
      <span class="small muted">标的 ${btState.codes.length} 只 · 本金 ¥${btState.initial_cash.toLocaleString()}</span>
    </div>`;

    if (btState.loading) {
      if (metaEl) metaEl.textContent = "正在拉取前复权历史日线并计算等权净值曲线…";
      bodyEl.innerHTML = `${ctrlBar}<div class="v5-brief-loading">📊 正在回测 ${btState.codes.length} 只标的近 ${btState.days} 个交易日表现…</div>`;
    } else if (btState.error) {
      if (metaEl) metaEl.textContent = "回测未能完成";
      bodyEl.innerHTML = `${ctrlBar}<div class="v5-brief-error">⚠ ${esc(btState.error)}</div>`;
    } else if (btState.data && btState.data.ok) {
      const s = btState.data.summary || {};
      if (metaEl) metaEl.textContent = `区间 ${s.start_date} ~ ${s.end_date}（${s.days} 个交易日）· ${s.stock_count} 只等权 · 期末 ¥${Number(s.final_equity || 0).toLocaleString()}`;
      const rowsHtml = (btState.data.stocks || []).map((st) => `<tr>
        <td><b>${esc(st.name)}</b> <small class="muted">${esc(st.code)}</small></td>
        <td class="sl-num">¥${st.start_price} → ¥${st.end_price}</td>
        <td class="sl-num ${pctCls(st.return_pct)}"><b>${fmtPct(st.return_pct)}</b></td>
        <td class="sl-num sl-up">${fmtPct(st.max_gain_pct)}</td>
        <td class="sl-num sl-down">-${Number(st.max_drawdown_pct || 0).toFixed(2)}%</td>
      </tr>`).join("");
      bodyEl.innerHTML = `${ctrlBar}
        <div class="sl-bt-kpis">
          <div><small>区间总收益</small><b class="${pctCls(s.total_return_pct)}">${fmtPct(s.total_return_pct)}</b></div>
          <div><small>超额收益(vs沪深300)</small><b class="${pctCls(s.excess_return_pct)}">${s.excess_return_pct != null ? fmtPct(s.excess_return_pct) : "--"}</b></div>
          <div><small>盈利胜率</small><b>${s.win_rate_pct ?? 0}%</b></div>
          <div><small>最大回撤</small><b class="sl-down">-${Number(s.max_drawdown_pct || 0).toFixed(2)}%</b></div>
          <div><small>夏普近似</small><b>${s.sharpe_approx != null ? s.sharpe_approx : "--"}</b></div>
        </div>
        ${buildBtSvg(btState.data.curve || [])}
        <div class="sl-table-wrap" style="margin-top:10px"><table class="sl-table">
          <thead><tr><th>标的</th><th class="sl-num">期初 → 期末价</th><th class="sl-num">区间净收益</th><th class="sl-num">最大冲高</th><th class="sl-num">最大回撤</th></tr></thead>
          <tbody>${rowsHtml}</tbody>
        </table></div>`;
    }

    bodyEl.querySelectorAll("[data-bt-days]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const d = Number(btn.dataset.btDays);
        if (d && d !== btState.days) {
          btState.days = d;
          execBacktest();
        }
      });
    });
  }

  async function execBacktest() {
    btState.loading = true;
    btState.error = "";
    renderBtModal();
    try {
      const r = await apiPost("/api/strategy-lab/backtest", {
        codes: btState.codes,
        days: btState.days,
        initial_cash: btState.initial_cash,
      });
      if (!r || !r.ok) throw new Error(r?.error || "回测失败");
      btState.data = r;
    } catch (err) {
      btState.error = err.message || "回测失败";
    } finally {
      btState.loading = false;
      renderBtModal();
    }
  }

  function openBacktest(codes, title = "精选组合") {
    const clean = (codes || []).filter((c) => /^\d{6}$/.test(String(c))).slice(0, 15);
    if (!clean.length) {
      if (typeof showToast === "function") showToast("请先筛选出至少 1 只标的再回测", "error");
      return;
    }
    btState = { codes: clean, title, days: 60, initial_cash: 10000, loading: true, data: null, error: "" };
    ensureBtModal().classList.remove("hidden");
    execBacktest();
  }

  async function open(tabKey = "indicators") {
    await ensureLoaded(false);
    if (tabKey === "funnel") renderFunnel();
    else renderIndicators();
  }

  window.strategyLab = { open, openBacktest, sendToPipeline };
})();
