/* Stock Pilot v6.3 — 独立「趋势题材雷达」三栏联动工作台 (#tab-themes) */
(() => {
  "use strict";

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const fmtPct = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  };

  const pctCls = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "is-up" : "is-down";
  };

  let radarData = null;
  let detailData = null;
  let sortBy = "1d";
  let activeTheme = "";
  let pendingFocusKeyword = "";
  let selectedStock = null;
  let selectedStockBars = [];
  let indexPeriod = "daily";
  let regimeFilter = "all";
  let stockSort = "leadership";
  let stockQuery = "";
  let loadingRadar = false;
  let loadingDetail = false;

  let stockChartInst = null;
  let indexChartInst = null;
  let resizeObs = null;

  function destroyCharts() {
    if (resizeObs) {
      try { resizeObs.disconnect(); } catch {}
      resizeObs = null;
    }
    if (stockChartInst) {
      try { stockChartInst.remove(); } catch {}
      stockChartInst = null;
    }
    if (indexChartInst) {
      try { indexChartInst.remove(); } catch {}
      indexChartInst = null;
    }
  }

  function renderCandleChart(el, bars, opts = {}) {
    if (!el) return null;
    if (!window.LightweightCharts || !Array.isArray(bars) || !bars.length) {
      el.innerHTML = `<div class="v6-th-chart-empty">暂无 K 线数据</div>`;
      return null;
    }
    el.innerHTML = "";
    const w = Math.max(260, el.clientWidth || 320);
    const h = opts.height || 190;
    const chart = window.LightweightCharts.createChart(el, {
      width: w,
      height: h,
      layout: {
        background: { color: "#ffffff" },
        textColor: "#64748b",
        fontSize: 10.5,
      },
      grid: {
        vertLines: { color: "#f1f5f9" },
        horzLines: { color: "#f1f5f9" },
      },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: "#e2e8f0" },
      timeScale: { borderColor: "#e2e8f0", timeVisible: false },
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#dc2626",
      downColor: "#16a34a",
      borderUpColor: "#dc2626",
      borderDownColor: "#16a34a",
      wickUpColor: "#dc2626",
      wickDownColor: "#16a34a",
    });
    const cleanBars = [];
    const seen = new Set();
    for (const b of bars) {
      if (!b || !b.time || seen.has(b.time)) continue;
      seen.add(b.time);
      cleanBars.push({
        time: b.time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
      });
    }
    candleSeries.setData(cleanBars);

    const volSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.80, bottom: 0 } });
    volSeries.setData(
      bars
        .filter((b) => b && b.time && seen.has(b.time))
        .map((b) => ({
          time: b.time,
          value: Number(b.volume || 0),
          color: Number(b.close) >= Number(b.open) ? "rgba(220,38,38,0.28)" : "rgba(22,163,74,0.28)",
        }))
    );

    if (opts.baseline) {
      candleSeries.createPriceLine({
        price: Number(opts.baseline),
        color: "#94a3b8",
        lineWidth: 1,
        lineStyle: 2,
        axisLabelVisible: false,
      });
    }

    chart.timeScale().fitContent();
    return chart;
  }

  function mountCharts() {
    destroyCharts();
    const sEl = document.getElementById("thStockChart");
    const iEl = document.getElementById("thIndexChart");
    if (sEl && selectedStockBars.length) {
      stockChartInst = renderCandleChart(sEl, selectedStockBars, { height: 192 });
    }
    const idx = (detailData && detailData.index_data) || {};
    const iBars =
      indexPeriod === "weekly" ? idx.weekly : indexPeriod === "monthly" ? idx.monthly : idx.daily;
    if (iEl && Array.isArray(iBars) && iBars.length) {
      indexChartInst = renderCandleChart(iEl, iBars, {
        height: 192,
        baseline: idx.base_value || 1000,
      });
    }
    if (window.ResizeObserver) {
      resizeObs = new ResizeObserver(() => {
        if (stockChartInst && sEl && sEl.clientWidth > 100) {
          stockChartInst.applyOptions({ width: sEl.clientWidth });
        }
        if (indexChartInst && iEl && iEl.clientWidth > 100) {
          indexChartInst.applyOptions({ width: iEl.clientWidth });
        }
      });
      if (sEl) resizeObs.observe(sEl);
      if (iEl) resizeObs.observe(iEl);
    }
  }

  function stageCls(tone) {
    if (tone === "hot") return "is-hot";
    if (tone === "up") return "is-up";
    if (tone === "launch") return "is-launch";
    if (tone === "fade") return "is-fade";
    return "is-split";
  }

  function stockStageCls(st) {
    if (st === "加速") return "is-hot";
    if (st === "主升") return "is-up";
    if (st === "启动") return "is-launch";
    if (st === "回调") return "is-fade";
    return "is-split";
  }

  function filteredStocks() {
    const raw = (detailData && detailData.stocks) || [];
    const q = stockQuery.trim().toLowerCase();
    const out = raw.filter((s) => {
      if (regimeFilter !== "all" && s.regime !== regimeFilter) return false;
      if (q && !String(s.code || "").toLowerCase().includes(q) && !String(s.name || "").toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
    if (stockSort === "pct") out.sort((a, b) => Number(b.pct || 0) - Number(a.pct || 0));
    else if (stockSort === "ret5") out.sort((a, b) => Number(b.ret_5d || 0) - Number(a.ret_5d || 0));
    else if (stockSort === "amount") out.sort((a, b) => Number(b.amount_yi || 0) - Number(a.amount_yi || 0));
    else out.sort((a, b) => Number(b.leadership || 0) - Number(a.leadership || 0));
    return out;
  }

  function openThemeAiBrief() {
    const t = detailData && detailData.theme;
    if (!t) return;
    const leaders = ((detailData && detailData.stocks) || [])
      .slice(0, 8)
      .map((s) => `${s.name}(${s.code}) 涨跌${fmtPct(s.pct)} 近5日${fmtPct(s.ret_5d)} 领导力${s.leadership} ${s.stock_stage}`)
      .join("；");
    const cat = (t.catalysts || []).join("；") || "无额外事件标题";
    const dossier = [
      `趋势主线：${t.name}（${t.kind}）`,
      `阶段：${t.stage}｜当日热度分：${t.score_1d}｜5日趋势分：${t.score_5d}`,
      `领涨股均涨幅：${fmtPct(t.leader_avg_pct)}｜上涨广度：${t.up_count}/${t.total_quoted} (${t.breadth_pct}%)`,
      `今日涨停：${t.today_limit_up} 家｜5日上榜：${t.days_on_list} 天（累计 ${t.count_5d} 家次）｜最高连板：${t.max_height} 板｜板块净流入：${Number(t.net_inflow_yi || 0).toFixed(2)} 亿`,
      `核心梯队：${leaders}`,
      `相关催化：${cat}`,
    ].join("\n");

    const modal = document.getElementById("aiNewsModal");
    const titleEl = document.getElementById("aiNewsTitle");
    const bodyEl = document.getElementById("aiNewsBody");
    if (modal && titleEl && bodyEl) {
      titleEl.textContent = `AI 解读主线 · ${t.name}`;
      bodyEl.innerHTML = `<div class="muted small">正在调用已配置大模型分析「${esc(t.name)}」主线持续性与风险…</div>`;
      modal.classList.remove("hidden");
      apiPost("/api/ai/module-analyze", { module: "overview", context: dossier })
        .then((res) => {
          if (res && res.ok) {
            const md = typeof window.formatAiMarkdown === "function"
              ? window.formatAiMarkdown(String(res.content || ""))
              : esc(String(res.content || ""));
            bodyEl.innerHTML = md;
          } else {
            bodyEl.innerHTML = `<div class="small" style="color:#dc2626">${esc((res && res.error) || "大模型暂不可用，请检查系统设置")}</div>`;
          }
        })
        .catch((err) => {
          bodyEl.innerHTML = `<div class="small" style="color:#dc2626">${esc(String(err || "请求失败"))}</div>`;
        });
    }
  }

  function render() {
    const host = document.getElementById("tab-themes");
    if (!host) return;
    destroyCharts();

    const themes = (radarData && radarData.themes) || [];
    const cur = (detailData && detailData.theme) || null;
    const stocks = filteredStocks();
    const idx = (detailData && detailData.index_data) || {};
    const ldMeta = selectedStock || (detailData && detailData.leader_meta) || null;

    const kpiHtml = `
      <div class="v6-th-kpis">
        <div class="v6-th-kpi"><small>主线平均热度</small><b>${radarData ? esc(radarData.avg_heat) : "--"}</b><span>${sortBy === "5d" ? "按 5 日强度口径" : "按当日强度口径"}</span></div>
        <div class="v6-th-kpi"><small>活跃主线</small><b>${radarData ? esc(radarData.active_count) : "--"}</b><span>主升 / 扩散 / 启动或热度 ≥55</span></div>
        <div class="v6-th-kpi"><small>数据源状态</small><b>${radarData ? `${radarData.sources_ok}/${radarData.sources_total}` : "--"}</b><span>${radarData ? (radarData.sources || []).filter((s) => s.ok).map((s) => s.name).join(" · ") || "等待采集" : "免费直连融合"}</span></div>
        <div class="v6-th-kpi v6-th-kpi-act">
          <div><small>题材快照</small><b>${esc((radarData && radarData.snapshot_date) || "--")}</b><span>5日涨停梯队 · 资金流 · 热点</span></div>
          <button type="button" class="bw-refresh" id="thRefreshBtn">↻ 刷新</button>
        </div>
      </div>`;

    const listHtml = loadingRadar && !themes.length
      ? `<div class="muted small" style="padding:18px 8px">正在聚合近 5 日涨停梯队、板块资金流与热门题材…</div>`
      : themes.length
        ? themes
            .map((t) => {
              const active = t.name === activeTheme ? "active" : "";
              const sc = Number(t.display_score || 0);
              return `
              <button type="button" class="v6-th-item ${active}" data-th-name="${esc(t.name)}">
                <div class="v6-th-rank">${String(t.rank).padStart(2, "0")}</div>
                <div class="v6-th-item-main">
                  <b>${esc(t.name)}</b>
                  <small>${esc(t.stage)} · ${esc(t.leader_name || t.kind || "--")}</small>
                  <div class="v6-th-bar"><i style="width:${Math.max(8, Math.min(100, sc))}%"></i></div>
                </div>
                <span class="v6-th-score ${stageCls(t.stage_tone)}">${sc}</span>
              </button>`;
            })
            .join("")
        : `<div class="muted small" style="padding:18px 8px">暂无可用主线题材数据，请点右上角刷新重试。</div>`;

    const overviewHtml = loadingDetail && !cur
      ? `<div class="v6-th-card muted small">正在加载题材概览、核心梯队与合成指数 K 线…</div>`
      : cur
        ? `
        <div class="v6-th-card v6-th-overview">
          <div class="v6-th-ov-head">
            <div style="min-width:0">
              <h2>${esc(cur.name)} <span class="v6-th-kind">${esc(cur.kind || "概念")}</span></h2>
              <div class="small muted v6-th-cores">核心标的：${esc((cur.core_names || []).join("、") || "暂无")}</div>
            </div>
            <div class="v6-th-heat-box ${stageCls(cur.stage_tone)}">
              <div><small>趋势热度</small><span>${esc(cur.stage)}</span></div>
              <b>${esc(sortBy === "5d" ? cur.score_5d : cur.score_1d)}</b>
            </div>
          </div>
          <div class="v6-th-ov-grid">
            <div><small>领涨股均涨幅</small><b class="${pctCls(cur.leader_avg_pct)}">${fmtPct(cur.leader_avg_pct)}</b></div>
            <div><small>上涨广度</small><b>${esc(cur.up_count)}/${esc(cur.total_quoted)} <em>${esc(cur.breadth_pct)}%</em></b></div>
            <div><small>今日涨停 / 净流入</small><b>${esc(cur.today_limit_up)}家 <em>${Number(cur.net_inflow_yi || 0) >= 0 ? "+" : ""}${Number(cur.net_inflow_yi || 0).toFixed(1)}亿</em></b></div>
            <div><small>5日上榜 / 最高板</small><b>${esc(cur.days_on_list)}天 <em>${esc(cur.max_height)}板</em></b></div>
          </div>
          ${(cur.catalysts || []).length ? `<div class="v6-th-cat"><strong>相关催化：</strong>${esc(cur.catalysts[0])}</div>` : ""}
          <div class="v6-th-ov-foot">
            <span class="small muted">看什么：关注主升/扩散阶段且广度 ≥60% 的主线；分歧/退潮避免追高。</span>
            <button type="button" class="btn btn-primary btn-sm" id="thAiBtn">🤖 AI 解读主线</button>
          </div>
        </div>`
        : `<div class="v6-th-card muted small">请从左侧选择一条趋势主线。</div>`;

    const rowsHtml = stocks.length
      ? stocks
          .map((s) => {
            const isSel = ldMeta && ldMeta.code === s.code ? "selected" : "";
            return `
            <tr class="${isSel}" data-th-stock="${esc(s.code)}">
              <td><span class="v6-th-role">${esc(s.role)}</span></td>
              <td><b>${esc(s.name)}</b><small class="v6-th-code">${esc(s.code)}${s.height >= 2 ? ` · ${s.height}板` : ""}</small></td>
              <td><span class="v6-th-st ${stockStageCls(s.stock_stage)}">${esc(s.stock_stage)}</span></td>
              <td><div class="v6-th-lead"><b>${esc(s.leadership)}</b><div class="v6-th-lbar"><i style="width:${Math.max(8, Math.min(100, s.leadership))}%"></i></div></div></td>
              <td class="num"><b>${s.price > 0 ? "¥" + Number(s.price).toFixed(2) : "--"}</b><small class="${pctCls(s.pct)}">${fmtPct(s.pct)}</small></td>
              <td class="num ${pctCls(s.ret_5d)}">${fmtPct(s.ret_5d)}</td>
              <td class="act"><button type="button" class="v6-th-link" data-th-jump="${esc(s.code)}">深诊 ›</button></td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="muted small" style="text-align:center;padding:18px">当前筛选条件下暂无个股</td></tr>`;

    const tableHtml = `
      <div class="v6-th-card v6-th-ladder">
        <div class="v6-th-ladder-head">
          <div>
            <h3>主线个股梯队</h3>
            <div class="small muted">点击任意行切换右侧个股日 K；综合连板高度、涨跌幅、5日动量与成交额排序。</div>
          </div>
          <span class="bw-pill is-soft">共 ${stocks.length} 只</span>
        </div>
        <div class="v6-th-filters">
          <select id="thRegimeSel">
            <option value="all" ${regimeFilter === "all" ? "selected" : ""}>制度：全部</option>
            <option value="10cm" ${regimeFilter === "10cm" ? "selected" : ""}>10cm 主板</option>
            <option value="20cm" ${regimeFilter === "20cm" ? "selected" : ""}>20cm 双创</option>
            <option value="30cm" ${regimeFilter === "30cm" ? "selected" : ""}>30cm 北交所</option>
          </select>
          <select id="thStockSort">
            <option value="leadership" ${stockSort === "leadership" ? "selected" : ""}>排序：领导力</option>
            <option value="pct" ${stockSort === "pct" ? "selected" : ""}>排序：当日涨跌</option>
            <option value="ret5" ${stockSort === "ret5" ? "selected" : ""}>排序：近5日涨幅</option>
            <option value="amount" ${stockSort === "amount" ? "selected" : ""}>排序：成交额</option>
          </select>
          <input id="thStockSearch" type="search" value="${esc(stockQuery)}" placeholder="搜索代码或名称…" />
        </div>
        <div class="v6-th-tbl-wrap">
          <table class="v6-th-tbl">
            <thead>
              <tr><th>身份</th><th>股票</th><th>阶段</th><th>领导力</th><th class="num">现价/涨跌</th><th class="num">近5日</th><th class="act">操作</th></tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>`;

    const rightHtml = `
      <aside class="v6-th-right">
        <div class="v6-th-card v6-th-chart-card">
          <div class="v6-th-chart-head">
            <div>
              <b id="thSelName">${esc((ldMeta && ldMeta.name) || "核心龙头")}</b>
              <small id="thSelCode">${esc((ldMeta && ldMeta.code) || "--")}</small>
            </div>
            <div class="v6-th-price ${pctCls(ldMeta && ldMeta.pct)}">
              <b id="thSelPrice">${ldMeta && ldMeta.price > 0 ? Number(ldMeta.price).toFixed(2) : "--"}</b>
              <small id="thSelPct">${ldMeta ? fmtPct(ldMeta.pct) : "--"}</small>
            </div>
          </div>
          <div id="thStockChart" class="v6-th-chart-box"></div>
          <div class="v6-th-mini3">
            <div><small>近5日</small><b id="thSelRet5" class="${pctCls(ldMeta && ldMeta.ret_5d)}">${ldMeta ? fmtPct(ldMeta.ret_5d) : "--"}</b></div>
            <div><small>20日位置</small><b id="thSelPos20">${ldMeta ? `${ldMeta.pos_20d_pct}%` : "--"}</b></div>
            <div><small>连板高度</small><b id="thSelHeight">${ldMeta ? `${ldMeta.height || 0}板` : "--"}</b></div>
          </div>
          ${ldMeta ? `<button type="button" class="v6-th-deep-btn" id="thOpenDeepChart" data-code="${esc(ldMeta.code)}">进入个股分析看买卖点 →</button>` : ""}
        </div>

        <div class="v6-th-card v6-th-chart-card">
          <div class="v6-th-chart-head">
            <div>
              <b>${esc((cur && cur.name) || "题材指数")}</b>
              <small>等权参考指数 (${idx.member_count || 0}只核心股合成)</small>
            </div>
            <div class="v6-th-price ${pctCls(idx.latest_pct)}">
              <b>${idx.latest_value ? Number(idx.latest_value).toFixed(2) : "--"}</b>
              <small>${fmtPct(idx.latest_pct)}</small>
            </div>
          </div>
          <div class="v6-th-period-tabs">
            ${[["daily", "日K"], ["weekly", "周K"], ["monthly", "月K"]].map(([k, lbl]) => `<button type="button" class="${indexPeriod === k ? "active" : ""}" data-th-period="${k}">${lbl}</button>`).join("")}
          </div>
          <div id="thIndexChart" class="v6-th-chart-box"></div>
          <div class="v6-th-chart-note">虚线 0% 基准: ${Number(idx.base_value || 1000).toFixed(2)} · 红涨绿跌 · 下方柱体为合成成交量</div>
        </div>
      </aside>`;

    host.innerHTML = `
      <div class="v6-themes">
        ${kpiHtml}
        <div class="v6-th-grid">
          <aside class="v6-th-left">
            <div class="v6-th-left-head">
              <b>按${sortBy === "5d" ? "5日" : "当日"}强度排序</b>
              <div class="v6-th-sort-pills">
                <button type="button" class="${sortBy === "1d" ? "active" : ""}" data-th-sort="1d">当日强度</button>
                <button type="button" class="${sortBy === "5d" ? "active" : ""}" data-th-sort="5d">5日强度</button>
              </div>
            </div>
            <div class="v6-th-list">${listHtml}</div>
          </aside>
          <div class="v6-th-center">
            ${overviewHtml}
            ${tableHtml}
          </div>
          ${rightHtml}
        </div>
      </div>`;

    // Events
    document.getElementById("thRefreshBtn")?.addEventListener("click", () => load(true));
    document.getElementById("thAiBtn")?.addEventListener("click", openThemeAiBrief);
    host.querySelectorAll("[data-th-sort]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (sortBy === btn.dataset.thSort) return;
        sortBy = btn.dataset.thSort;
        load(false);
      });
    });
    host.querySelectorAll("[data-th-name]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nm = btn.dataset.thName;
        if (nm && nm !== activeTheme) {
          activeTheme = nm;
          selectedStock = null;
          selectedStockBars = [];
          loadDetail(nm, false);
        }
      });
    });
    host.querySelectorAll("[data-th-period]").forEach((btn) => {
      btn.addEventListener("click", () => {
        indexPeriod = btn.dataset.thPeriod;
        render();
      });
    });
    host.querySelectorAll("[data-th-stock]").forEach((tr) => {
      tr.addEventListener("click", (e) => {
        if (e.target.closest("[data-th-jump]")) return;
        const code = tr.dataset.thStock;
        const st = ((detailData && detailData.stocks) || []).find((x) => x.code === code);
        if (st) selectStock(st);
      });
    });
    host.querySelectorAll("[data-th-jump]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof state !== "undefined") state.currentCode = btn.dataset.thJump;
        if (typeof switchTab === "function") switchTab("chart");
      });
    });
    document.getElementById("thOpenDeepChart")?.addEventListener("click", (e) => {
      const code = e.currentTarget.dataset.code;
      if (code && typeof state !== "undefined") state.currentCode = code;
      if (typeof switchTab === "function") switchTab("chart");
    });
    document.getElementById("thRegimeSel")?.addEventListener("change", (e) => {
      regimeFilter = e.target.value;
      render();
    });
    document.getElementById("thStockSort")?.addEventListener("change", (e) => {
      stockSort = e.target.value;
      render();
    });
    document.getElementById("thStockSearch")?.addEventListener("input", (e) => {
      stockQuery = e.target.value;
      const pos = e.target.selectionStart || stockQuery.length;
      render();
      const inp = document.getElementById("thStockSearch");
      if (inp) {
        inp.focus();
        try { inp.setSelectionRange(pos, pos); } catch {}
      }
    });

    requestAnimationFrame(mountCharts);
  }

  async function selectStock(stock) {
    selectedStock = stock;
    render();
    try {
      const res = await apiGet("/api/themes/kline?code=" + encodeURIComponent(stock.code));
      if (res && res.ok && selectedStock && selectedStock.code === stock.code) {
        selectedStockBars = res.bars || [];
        selectedStock = {
          ...stock,
          ret_5d: res.ret_5d ?? stock.ret_5d,
          pos_20d_pct: res.pos_20d_pct ?? stock.pos_20d_pct,
        };
        render();
      }
    } catch {}
  }

  async function loadDetail(themeName, refresh = false) {
    if (!themeName) return;
    loadingDetail = true;
    render();
    try {
      const res = await apiGet(
        "/api/themes/detail?name=" + encodeURIComponent(themeName) + (refresh ? "&refresh=1" : "")
      );
      if (res && res.ok && activeTheme === themeName) {
        detailData = res;
        selectedStock = res.leader_meta || null;
        selectedStockBars = res.leader_klines || [];
      }
    } catch {}
    loadingDetail = false;
    render();
  }

  function _matchThemeByKeyword(list, kw) {
    const kwLow = String(kw || "").trim().toLowerCase();
    if (!kwLow || !Array.isArray(list) || !list.length) return null;
    let hit = list.find((x) => String(x.name || "").toLowerCase() === kwLow);
    if (!hit) {
      hit = list.find((x) => {
        const nm = String(x.name || "").toLowerCase();
        return nm.includes(kwLow) || kwLow.includes(nm);
      });
    }
    if (!hit) {
      const aliases = _THEME_ALIAS_MAP[kw] || [];
      hit = list.find((x) => {
        const nm = String(x.name || "");
        return aliases.some((a) => nm.includes(a));
      });
    }
    return hit || null;
  }

  async function load(refresh = false) {
    loadingRadar = true;
    render();
    try {
      const res = await apiGet(
        "/api/themes/radar?sort=" + encodeURIComponent(sortBy) + (refresh ? "&refresh=1" : "")
      );
      if (res && res.ok) {
        radarData = res;
        const list = res.themes || [];
        if (pendingFocusKeyword) {
          const want = pendingFocusKeyword;
          pendingFocusKeyword = "";
          const hit = _matchThemeByKeyword(list, want);
          if (hit) {
            activeTheme = hit.name;
            if (typeof showToast === "function" && hit.name !== want) {
              showToast(`已关联跳转至趋势主线「${hit.name}」（来自：${want}）`, "ok");
            }
          } else {
            activeTheme = list.length ? list[0].name : "";
            if (typeof showToast === "function") {
              showToast(`当前趋势雷达暂未上榜「${want}」，已展示最热主线`, "ok");
            }
          }
        } else if (!activeTheme || !list.some((x) => x.name === activeTheme)) {
          activeTheme = list.length ? list[0].name : "";
        }
      }
    } catch {}
    loadingRadar = false;
    if (activeTheme) {
      await loadDetail(activeTheme, refresh);
    } else {
      render();
    }
  }

  const _THEME_ALIAS_MAP = {
    "AI算力": ["算力", "AI", "光通信", "CPO", "光纤", "服务器", "半导体", "数字经济", "人工智能"],
    "新能源锂电": ["锂电池", "固态电池", "锂电", "新能源", "储能", "电池", "光伏"],
    "机器人": ["机器人", "人形机器人", "具身智能", "工业母机", "自动化"],
    "生物医药": ["医药", "生物", "医疗", "创新药", "CXO"],
    "低空经济": ["低空", "无人机", "通用航空", "eVTOL", "飞行汽车"],
    "航天军工": ["航天", "军工", "卫星", "商业航天", "雷达", "航空"],
    "半导体芯片": ["半导体", "芯片", "光刻", "存储", "封测", "集成电路"],
    "消费": ["消费", "白酒", "免税", "食品", "旅游"],
    "金融": ["银行", "券商", "证券", "保险", "金融"],
  };

  async function focusTheme(keyword) {
    const kw = String(keyword || "").trim();
    if (!kw) return load(false);
    if (loadingRadar || !radarData || !(radarData.themes || []).length) {
      pendingFocusKeyword = kw;
      if (!loadingRadar) await load(false);
      return;
    }
    const hit = _matchThemeByKeyword(radarData.themes, kw);
    if (hit) {
      activeTheme = hit.name;
      await loadDetail(activeTheme, false);
      if (typeof showToast === "function" && hit.name !== kw) {
        showToast(`已关联跳转至趋势主线「${hit.name}」（来自：${kw}）`, "ok");
      }
    } else if (typeof showToast === "function") {
      showToast(`当前趋势雷达暂未上榜「${kw}」，已展示最热主线`, "ok");
    }
  }

  window.themesRadar = { load, focusTheme };
})();
