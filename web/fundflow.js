/* 行情看板 → 资金流向（行业板块 + 概念题材 一页双栏 + 独立红绿标尺 + 成分股下钻 + AI 拆解） */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));

  const st = {
    inited: false,
    loading: false,
    layout: "split", // "split" | "industry" | "concept"
    topN: 10,
    keyword: "",
    date: "",
    filterNoise: true,
    indMode: "both", // "both" | "all"
    conMode: "both", // "both" | "all"
    data: null,
    error: "",
    requestId: 0,
    modal: null, // { kind, item, loading, trend, constituents, tab: "in" | "out", err }
  };

  function fmtMoney(val) {
    const n = Number(val || 0);
    const abs = Math.abs(n);
    const sign = n > 0 ? "+" : n < 0 ? "-" : "";
    if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
    if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(0)}万`;
    return `${sign}${abs.toFixed(0)}元`;
  }

  function fmtPct(val) {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) return "--";
    const n = Number(val);
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  }

  function pctTone(val) {
    const n = Number(val);
    if (!Number.isFinite(n) || n === 0) return "flat";
    return n > 0 ? "up" : "down";
  }

  function getFilteredItems(bucket, kind) {
    const raw = Array.isArray(bucket?.items) ? bucket.items : [];
    const kw = st.keyword.trim().toLowerCase();
    return raw.filter((it) => {
      if (kind === "concept" && st.filterNoise && it.is_noise) return false;
      if (kw && !String(it.name || "").toLowerCase().includes(kw) && !String(it.code || "").toLowerCase().includes(kw)) {
        return false;
      }
      return true;
    });
  }

  function renderBarRows(rows, kind, isPositive, maxAbs) {
    if (!rows.length) {
      return `<div class="fl-sub-empty">暂无符合条件的${isPositive ? "净流入" : "净流出"}项</div>`;
    }
    const denom = Math.max(maxAbs || 1, 1);
    return rows
      .map((it, idx) => {
        const net = Number(it.net_inflow || 0);
        const pct = Math.max(4, Math.min(100, (Math.abs(net) / denom) * 100));
        const tone = net > 0 ? "in" : net < 0 ? "out" : "flat";
        const chgTone = pctTone(it.change_pct);
        return `<button type="button" class="fl-row" data-fl-open="${esc(kind)}:${esc(it.code)}" title="点击查看 ${esc(it.name)} 日内趋势与成分股">
          <span class="fl-rank">${idx + 1}</span>
          <span class="fl-name-wrap">
            <b class="fl-name">${esc(it.name)}</b>
            <em class="fl-chg ${chgTone}">${esc(fmtPct(it.change_pct))}</em>
          </span>
          <span class="fl-track">
            <span class="fl-fill ${tone}" style="width:${pct.toFixed(1)}%"></span>
          </span>
          <span class="fl-val ${tone}">${esc(fmtMoney(net))}</span>
        </button>`;
      })
      .join("");
  }

  function renderPanel(kind, title, bucket, mode) {
    const items = getFilteredItems(bucket, kind);
    const totalCount = bucket?.total || 0;
    const cleanCount = bucket?.clean_count ?? totalCount;
    const inflowAll = items.filter((x) => Number(x.net_inflow) > 0);
    const outflowAll = items
      .filter((x) => Number(x.net_inflow) < 0)
      .slice()
      .sort((a, b) => Number(a.net_inflow) - Number(b.net_inflow));

    let bodyHtml = "";
    if (mode === "all") {
      const sorted = items.slice().sort((a, b) => Number(b.net_inflow) - Number(a.net_inflow));
      const maxAbs = Math.max(1, ...sorted.slice(0, 60).map((x) => Math.abs(Number(x.net_inflow || 0))));
      bodyHtml = `<div class="fl-block">
        <div class="fl-block-head"><span class="fl-dot mix"></span>全部排行（按净流入降序）<em>${Math.min(sorted.length, 60)} / ${sorted.length}</em></div>
        <div class="fl-rows">${renderBarRows(sorted.slice(0, 60), kind, true, maxAbs)}</div>
      </div>`;
    } else {
      const topIn = inflowAll.slice(0, st.topN);
      const topOut = outflowAll.slice(0, st.topN);
      const maxIn = Math.max(1, ...topIn.map((x) => Math.abs(Number(x.net_inflow || 0))));
      const maxOut = Math.max(1, ...topOut.map((x) => Math.abs(Number(x.net_inflow || 0))));
      bodyHtml = `
        <div class="fl-block">
          <div class="fl-block-head in"><span class="fl-dot in"></span>主力净流入 Top ${st.topN}<em>共 ${inflowAll.length} 个流入</em></div>
          <div class="fl-rows">${renderBarRows(topIn, kind, true, maxIn)}</div>
        </div>
        <div class="fl-block fl-block-out">
          <div class="fl-block-head out"><span class="fl-dot out"></span>主力净流出 Top ${st.topN}<em>共 ${outflowAll.length} 个流出</em></div>
          <div class="fl-rows">${renderBarRows(topOut, kind, false, maxOut)}</div>
        </div>
      `;
    }

    const noiseBtn =
      kind === "concept"
        ? `<button type="button" class="fl-chip-toggle${st.filterNoise ? " active" : ""}" data-fl-action="toggle-noise" title="隐藏融资融券/MSCI/深股通/昨日涨停等宽基统计概念">${st.filterNoise ? "✓ 已过滤宽基杂项" : "过滤宽基杂项"}</button>`
        : "";

    return `<section class="fl-panel card" aria-label="${esc(title)}">
      <header class="fl-panel-head">
        <div class="fl-panel-title">
          <h3>${esc(title)}</h3>
          <span class="fl-count-pill">${kind === "concept" && st.filterNoise ? `${cleanCount}/${totalCount}` : `${totalCount} 个`}</span>
        </div>
        <div class="fl-panel-tools">
          ${noiseBtn}
          <div class="fl-mini-seg">
            <button type="button" class="fl-mini-btn${mode === "both" ? " active" : ""}" data-fl-mode="${kind}:both">流入&流出</button>
            <button type="button" class="fl-mini-btn${mode === "all" ? " active" : ""}" data-fl-mode="${kind}:all">全部</button>
          </div>
        </div>
      </header>
      <p class="fl-panel-tip">点击任意${kind === "industry" ? "行业" : "概念"}可查看日内走势与成分股主力资金</p>
      ${bodyHtml}
    </section>`;
  }

  function renderTempGauge(label, bucket) {
    const total = Math.max(1, Number(bucket?.total || 0));
    const inf = Number(bucket?.inflow_count || 0);
    const outf = Number(bucket?.outflow_count || 0);
    const inPct = Math.round((inf / total) * 100);
    const outPct = Math.max(0, 100 - inPct);
    const net = Number(bucket?.net_total || 0);
    return `<div class="fl-gauge">
      <div class="fl-gauge-top">
        <b>${esc(label)}</b>
        <span class="fl-g-in">流入 ${inf}</span>
        <span class="fl-g-sep">/</span>
        <span class="fl-g-out">流出 ${outf}</span>
        <span class="fl-g-net ${net >= 0 ? "in" : "out"}">合计 ${esc(fmtMoney(net))}</span>
      </div>
      <div class="fl-gauge-bar">
        <span class="in" style="width:${inPct}%"></span>
        <span class="out" style="width:${outPct}%"></span>
      </div>
    </div>`;
  }

  function renderSvgCurve(points) {
    if (!Array.isArray(points) || points.length < 2) {
      const latest = points && points[0];
      return `<div class="fl-curve-single">
        <b>${latest ? esc(fmtMoney(latest.net_inflow)) : "—"}</b>
        <span>${latest ? `快照时间 ${esc(latest.time)} · 盘中每次刷新会自动累积日内资金曲线` : "暂无历史分时快照点，点击外部「刷新」可开始记录"}</span>
      </div>`;
    }
    const vals = points.map((p) => Number(p.net_inflow || 0));
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(0, ...vals);
    const span = Math.max(maxV - minV, 1);
    const W = 620;
    const H = 156;
    const padX = 16;
    const padY = 18;
    const xOf = (i) => padX + (i / (points.length - 1)) * (W - padX * 2);
    const yOf = (v) => padY + ((maxV - v) / span) * (H - padY * 2);
    const zeroY = yOf(0);
    const coords = points.map((p, i) => `${xOf(i).toFixed(1)},${yOf(Number(p.net_inflow || 0)).toFixed(1)}`);
    const lastVal = vals[vals.length - 1];
    const stroke = lastVal >= 0 ? "#e11d48" : "#059669";
    const fill = lastVal >= 0 ? "rgba(225,29,72,0.12)" : "rgba(5,150,105,0.12)";
    const areaD = `M ${xOf(0).toFixed(1)},${zeroY.toFixed(1)} L ${coords.join(" L ")} L ${xOf(points.length - 1).toFixed(1)},${zeroY.toFixed(1)} Z`;

    return `<div class="fl-curve-wrap">
      <svg viewBox="0 0 ${W} ${H}" class="fl-svg" preserveAspectRatio="none">
        <line x1="${padX}" y1="${zeroY.toFixed(1)}" x2="${W - padX}" y2="${zeroY.toFixed(1)}" stroke="#cbd5e1" stroke-dasharray="4 4" stroke-width="1"/>
        <path d="${areaD}" fill="${fill}"/>
        <polyline points="${coords.join(" ")}" fill="none" stroke="${stroke}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>
      </svg>
      <div class="fl-curve-axis">
        <span>${esc(points[0].time)}</span>
        <span>零轴</span>
        <span>${esc(points[points.length - 1].time)}</span>
      </div>
    </div>`;
  }

  function renderModal() {
    const m = st.modal;
    if (!m) return "";
    const it = m.item;
    const net = Number(it.net_inflow || 0);
    const netTone = net > 0 ? "in" : net < 0 ? "out" : "flat";
    const cons = m.constituents || {};
    const listRows = m.tab === "out" ? cons.outflow_top || [] : cons.inflow_top || [];
    const maxAbs = Math.max(1, ...listRows.map((r) => Math.abs(Number(r.net_inflow || 0))));

    let consBody = "";
    if (m.loading) {
      consBody = `<div class="fl-sub-empty">正在加载日内走势与成分股主力资金…</div>`;
    } else if (m.err) {
      consBody = `<div class="fl-sub-empty fl-err-txt">⚠️ ${esc(m.err)}</div>`;
    } else if (cons.note) {
      consBody = `<div class="fl-sub-empty">${esc(cons.note)}</div>`;
    } else if (!listRows.length) {
      consBody = `<div class="fl-sub-empty">暂无符合方向的成分股数据</div>`;
    } else {
      consBody = `<div class="fl-const-list">${listRows
        .map((r) => {
          const rn = Number(r.net_inflow || 0);
          const tone = rn > 0 ? "in" : rn < 0 ? "out" : "flat";
          const pct = Math.max(4, Math.min(100, (Math.abs(rn) / maxAbs) * 100));
          return `<div class="fl-const-row">
            <div class="fl-const-info">
              <b>${esc(r.name)}</b>
              <span>${esc(r.code)}</span>
              <em class="fl-chg ${pctTone(r.change_pct)}">${esc(fmtPct(r.change_pct))}</em>
            </div>
            <span class="fl-track"><span class="fl-fill ${tone}" style="width:${pct.toFixed(1)}%"></span></span>
            <span class="fl-val ${tone}">${esc(fmtMoney(rn))}</span>
            <button type="button" class="fl-go-stock" data-fl-stock="${esc(r.code)}">查看行情 ›</button>
          </div>`;
        })
        .join("")}</div>`;
    }

    return `<div class="fl-modal" role="dialog" aria-modal="true" aria-label="${esc(it.name)} 资金详情">
      <div class="fl-modal-backdrop" data-fl-action="close-modal"></div>
      <div class="fl-modal-card">
        <header class="fl-modal-head">
          <div class="fl-modal-title-zone">
            <h3>${esc(it.name)}</h3>
            <span class="fl-code-pill">${esc(it.code)}</span>
            <span class="fl-modal-net ${netTone}">主力 ${esc(fmtMoney(net))}</span>
            <em class="fl-chg ${pctTone(it.change_pct)}">${esc(fmtPct(it.change_pct))}</em>
          </div>
          <div class="fl-modal-actions">
            <button type="button" class="fl-btn-ai" data-fl-action="ai-board">✨ AI 拆解</button>
            <button type="button" class="fl-btn" data-fl-action="close-modal">关闭 ✕</button>
          </div>
        </header>
        <div class="fl-modal-body">
          <section class="fl-modal-sec">
            <h4>日内资金曲线</h4>
            ${renderSvgCurve(m.trend)}
          </section>
          <section class="fl-modal-sec">
            <div class="fl-sec-head">
              <h4>成分股主力资金 <em>共 ${cons.total || 0} 只</em></h4>
              <div class="fl-mini-seg">
                <button type="button" class="fl-mini-btn${m.tab === "in" ? " active" : ""}" data-fl-ctab="in">流入前排</button>
                <button type="button" class="fl-mini-btn${m.tab === "out" ? " active" : ""}" data-fl-ctab="out">流出前排</button>
              </div>
            </div>
            ${consBody}
          </section>
        </div>
      </div>
    </div>`;
  }

  function render() {
    const root = $("fundflowRoot");
    if (!root) return;
    const d = st.data;
    const ind = d?.industry || { items: [], total: 0, inflow_count: 0, outflow_count: 0, net_total: 0 };
    const con = d?.concept || { items: [], total: 0, inflow_count: 0, outflow_count: 0, net_total: 0, clean_count: 0 };
    const dates = Array.isArray(d?.available_dates) ? d.available_dates : [];
    const curDate = st.date || d?.date || "";

    const dateOptions = dates.length
      ? dates.map((dt) => `<option value="${esc(dt)}"${dt === curDate ? " selected" : ""}>${esc(dt)}</option>`).join("")
      : `<option value="">今日快照</option>`;

    let mainHtml = "";
    if (st.loading && !d) {
      mainHtml = `<div class="fl-empty">正在实时同步行业板块与概念题材资金流向…</div>`;
    } else if (st.error && !d) {
      mainHtml = `<div class="fl-empty fl-err-txt">⚠️ ${esc(st.error)} <button type="button" class="fl-btn" data-fl-action="refresh">重试</button></div>`;
    } else {
      const panels = [];
      if (st.layout === "split" || st.layout === "industry") {
        panels.push(renderPanel("industry", "行业板块资金", ind, st.indMode));
      }
      if (st.layout === "split" || st.layout === "concept") {
        panels.push(renderPanel("concept", "概念题材资金", con, st.conMode));
      }
      mainHtml = `<div class="fl-grid${st.layout === "split" ? " is-split" : ""}">${panels.join("")}</div>`;
    }

    root.innerHTML = `
      <div class="fl-canvas">
        <section class="fl-control-card card" aria-label="资金流向筛选与温度">
          <div class="fl-top-row">
            <div class="fl-title-zone">
              <h2 class="fl-heading">资金流向</h2>
              <span class="fl-src-pill">${esc(d?.source || "东方财富")}${d?.snap_time ? ` · ${esc(d.date)} ${esc(d.snap_time)}` : ""}</span>
              <span class="fl-legend"><i class="in"></i>主力净流入 <i class="out"></i>主力净流出</span>
            </div>
            <div class="fl-toolbar">
              <div class="fl-mini-seg" role="tablist" aria-label="布局模式">
                <button type="button" class="fl-mini-btn${st.layout === "split" ? " active" : ""}" data-fl-layout="split">双栏并排</button>
                <button type="button" class="fl-mini-btn${st.layout === "industry" ? " active" : ""}" data-fl-layout="industry">仅行业</button>
                <button type="button" class="fl-mini-btn${st.layout === "concept" ? " active" : ""}" data-fl-layout="concept">仅概念</button>
              </div>
              <select id="flTopSelect" class="fl-select" aria-label="显示数量">
                ${[10, 15, 20].map((n) => `<option value="${n}"${st.topN === n ? " selected" : ""}>Top ${n}</option>`).join("")}
              </select>
              <select id="flDateSelect" class="fl-select" aria-label="快照日期">${dateOptions}</select>
              <input id="flSearchInput" class="fl-search" type="search" value="${esc(st.keyword)}" placeholder="搜行业或概念…" aria-label="搜行业或概念" />
              <button type="button" class="fl-btn fl-btn-refresh" data-fl-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "同步中…" : "↻ 刷新"}</button>
            </div>
          </div>
          ${d ? `<div class="fl-gauges">${renderTempGauge("行业资金温度", ind)}${renderTempGauge("概念资金温度", con)}</div>` : ""}
        </section>
        ${mainHtml}
      </div>
      ${renderModal()}
    `;

    bindInputs(root);
  }

  function bindInputs(root) {
    root.querySelector("#flTopSelect")?.addEventListener("change", (e) => {
      st.topN = Number(e.target.value || 10);
      render();
    });
    root.querySelector("#flDateSelect")?.addEventListener("change", (e) => {
      st.date = e.target.value || "";
      loadOverview(false);
    });
    const searchEl = root.querySelector("#flSearchInput");
    if (searchEl) {
      searchEl.addEventListener("input", (e) => {
        st.keyword = e.target.value || "";
        const caret = searchEl.selectionStart;
        render();
        const next = $("fundflowRoot")?.querySelector("#flSearchInput");
        if (next) {
          next.focus();
          try {
            next.setSelectionRange(caret, caret);
          } catch (_) {}
        }
      });
    }
  }

  async function loadOverview(refresh = false) {
    const rid = ++st.requestId;
    st.loading = true;
    st.error = "";
    render();
    try {
      const qs = new URLSearchParams();
      if (st.date) qs.set("date", st.date);
      if (refresh) qs.set("refresh", "1");
      const res = await apiGet(`/api/fund-flow/overview?${qs.toString()}`);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) {
        st.error = (res && res.error) || "获取资金流向失败";
      } else {
        st.data = res;
        if (!st.date && res.date) st.date = res.date;
      }
    } catch (err) {
      if (rid !== st.requestId) return;
      st.error = err.message || "网络请求失败";
    } finally {
      if (rid === st.requestId) {
        st.loading = false;
        render();
      }
    }
  }

  async function openDetail(kind, code) {
    const bucket = st.data?.[kind];
    const item = (bucket?.items || []).find((x) => x.code === code);
    if (!item) return;
    st.modal = {
      kind,
      item,
      loading: true,
      trend: [],
      constituents: {},
      tab: Number(item.net_inflow || 0) >= 0 ? "in" : "out",
      err: "",
    };
    render();
    try {
      const qDate = st.date || st.data?.date || "";
      const [trendRes, consRes] = await Promise.all([
        apiGet(`/api/fund-flow/trend?kind=${encodeURIComponent(kind)}&code=${encodeURIComponent(code)}&date=${encodeURIComponent(qDate)}`),
        apiGet(`/api/fund-flow/constituents?code=${encodeURIComponent(code)}&limit=25`),
      ]);
      if (!st.modal || st.modal.item.code !== code) return;
      st.modal.trend = trendRes?.ok ? trendRes.points || [] : [];
      if (consRes?.ok) {
        st.modal.constituents = consRes;
      } else {
        st.modal.err = consRes?.error || "成分股数据获取失败";
      }
    } catch (err) {
      if (st.modal && st.modal.item.code === code) {
        st.modal.err = err.message || "请求失败";
      }
    } finally {
      if (st.modal && st.modal.item.code === code) {
        st.modal.loading = false;
        render();
      }
    }
  }

  function aiAnalyzeBoard() {
    const m = st.modal;
    if (!m || typeof window.openCoachAiModal !== "function") return;
    const it = m.item;
    const topIn = (m.constituents?.inflow_top || []).slice(0, 6).map((x) => `${x.name}(${x.code}) ${fmtMoney(x.net_inflow)} / ${fmtPct(x.change_pct)}`).join("；");
    const topOut = (m.constituents?.outflow_top || []).slice(0, 4).map((x) => `${x.name}(${x.code}) ${fmtMoney(x.net_inflow)} / ${fmtPct(x.change_pct)}`).join("；");
    const ctxText = [
      `分析对象：${m.kind === "industry" ? "行业板块" : "概念题材"}「${it.name}」(${it.code})`,
      `当前主力净流入：${fmtMoney(it.net_inflow)}，涨跌幅：${fmtPct(it.change_pct)}`,
      `成分股净流入前排：${topIn || "暂无"}`,
      `成分股净流出前排：${topOut || "暂无"}`,
      "请帮小白判断：这是真资金持续进攻还是短线一日游？能不能追高？应该盯哪只龙头核对趋势与成交量？",
    ].join("\n");
    window.openCoachAiModal("fundflow", ctxText, `资金拆解 · ${it.name}`);
  }

  function setupDelegation() {
    const root = $("fundflowRoot");
    if (!root || root.dataset.flBound) return;
    root.dataset.flBound = "1";
    root.addEventListener("click", (e) => {
      const stockBtn = e.target.closest("[data-fl-stock]");
      if (stockBtn) {
        const code = stockBtn.dataset.flStock;
        st.modal = null;
        render();
        if (code && typeof switchTab === "function") {
          state.currentCode = code;
          switchTab("chart");
        }
        return;
      }
      const openBtn = e.target.closest("[data-fl-open]");
      if (openBtn) {
        const [kind, code] = String(openBtn.dataset.flOpen || "").split(":");
        if (kind && code) openDetail(kind, code);
        return;
      }
      const layoutBtn = e.target.closest("[data-fl-layout]");
      if (layoutBtn) {
        st.layout = layoutBtn.dataset.flLayout || "split";
        render();
        return;
      }
      const modeBtn = e.target.closest("[data-fl-mode]");
      if (modeBtn) {
        const [kind, mode] = String(modeBtn.dataset.flMode || "").split(":");
        if (kind === "industry") st.indMode = mode;
        else if (kind === "concept") st.conMode = mode;
        render();
        return;
      }
      const ctabBtn = e.target.closest("[data-fl-ctab]");
      if (ctabBtn && st.modal) {
        st.modal.tab = ctabBtn.dataset.flCtab || "in";
        render();
        return;
      }
      const actBtn = e.target.closest("[data-fl-action]");
      if (actBtn) {
        const act = actBtn.dataset.flAction;
        if (act === "refresh") loadOverview(true);
        else if (act === "toggle-noise") {
          st.filterNoise = !st.filterNoise;
          render();
        } else if (act === "close-modal") {
          st.modal = null;
          render();
        } else if (act === "ai-board") {
          aiAnalyzeBoard();
        }
      }
    });
  }

  window.openFundFlowTab = async () => {
    setupDelegation();
    if (!st.inited) {
      st.inited = true;
      render();
      await loadOverview(false);
    } else if (!st.data && !st.loading) {
      await loadOverview(false);
    }
  };

  document.addEventListener("pilot-ready", () => {
    setupDelegation();
    render();
    document.querySelector('#marketTabs [data-mtab="fundflow"]')?.addEventListener("click", () => {
      window.openFundFlowTab();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && st.modal) {
        st.modal = null;
        render();
      }
    });
  });
})();
