/* 行情看板 → 龙虎榜（每日上榜 + 机构/游资/北向/拉萨散户识别 + 买5卖5席位弹窗 + AI拆解） */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));

  const st = {
    inited: false,
    loading: false,
    date: "",
    filter: "all", // all | buy | inst | sell | hot
    sort: "net_desc", // net_desc | net_asc | chg_desc | turnover_desc
    keyword: "",
    data: null,
    error: "",
    requestId: 0,
    modal: null, // { item, loading, seats, err }
  };

  function fmtMoney(val) {
    const n = Number(val || 0);
    const abs = Math.abs(n);
    const sign = n > 0 ? "+" : n < 0 ? "-" : "";
    if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
    if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(0)}万`;
    return `${sign}${abs.toFixed(0)}元`;
  }

  function fmtAmt(val) {
    const abs = Math.abs(Number(val || 0));
    if (abs >= 1e8) return `${(abs / 1e8).toFixed(2)}亿`;
    if (abs >= 1e4) return `${(abs / 1e4).toFixed(0)}万`;
    return `${abs.toFixed(0)}元`;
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

  function getFilteredItems() {
    const raw = Array.isArray(st.data?.items) ? st.data.items : [];
    const kw = st.keyword.trim().toLowerCase();
    const list = raw.filter((it) => {
      if (st.filter === "buy" && !(Number(it.net_amt) > 0)) return false;
      if (st.filter === "sell" && !(Number(it.net_amt) < 0)) return false;
      if (st.filter === "inst" && !it.has_inst_hint) return false;
      if (st.filter === "hot" && !(Number(it.change_pct) >= 9)) return false;
      if (kw) {
        const hay = `${it.code} ${it.name} ${(it.reasons || []).join(" ")} ${it.explain || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
    const sorted = list.slice();
    if (st.sort === "net_desc") sorted.sort((a, b) => Number(b.net_amt || 0) - Number(a.net_amt || 0));
    else if (st.sort === "net_asc") sorted.sort((a, b) => Number(a.net_amt || 0) - Number(b.net_amt || 0));
    else if (st.sort === "chg_desc") sorted.sort((a, b) => Number(b.change_pct ?? -999) - Number(a.change_pct ?? -999));
    else if (st.sort === "turnover_desc") sorted.sort((a, b) => Number(b.turnover ?? -1) - Number(a.turnover ?? -1));
    return sorted;
  }

  function renderSeatTable(title, seats, side) {
    const rows = Array.isArray(seats) ? seats : [];
    const amtKey = side === "buy" ? "buy" : "sell";
    const maxAmt = Math.max(1, ...rows.map((r) => Math.abs(Number(r[amtKey] || 0))));
    const cls = side === "buy" ? "in" : "out";
    return `<section class="lhb-seat-panel">
      <h4 class="lhb-seat-head ${cls}"><span class="lhb-dot ${cls}"></span>${esc(title)}</h4>
      ${
        rows.length
          ? `<div class="lhb-seat-list">${rows
              .map((s, i) => {
                const amt = Number(s[amtKey] || 0);
                const pct = Math.max(5, Math.min(100, (Math.abs(amt) / maxAmt) * 100));
                const badgeCls = s.seat_type || "normal";
                return `<div class="lhb-seat-row">
                  <div class="lhb-seat-top">
                    <span class="lhb-seat-idx">${i + 1}</span>
                    <b class="lhb-seat-name" title="${esc(s.dept_name)}">${esc(s.dept_name)}</b>
                    ${s.badge ? `<span class="lhb-seat-badge t-${esc(badgeCls)}" title="${esc(s.risk_note || "")}">${esc(s.badge)}</span>` : ""}
                  </div>
                  <div class="lhb-seat-mid">
                    <span class="lhb-track"><span class="lhb-fill ${cls}" style="width:${pct.toFixed(1)}%"></span></span>
                    <span class="lhb-seat-num">${side === "buy" ? "买" : "卖"} <b>${esc(fmtAmt(amt))}</b></span>
                    <span class="lhb-seat-net ${s.net >= 0 ? "in" : "out"}">净 ${esc(fmtMoney(s.net))}</span>
                  </div>
                </div>`;
              })
              .join("")}</div>`
          : `<div class="lhb-sub-empty">暂无${side === "buy" ? "买入" : "卖出"}席位记录</div>`
      }
    </section>`;
  }

  function renderModal() {
    const m = st.modal;
    if (!m) return "";
    const it = m.item;
    const netTone = Number(it.net_amt || 0) >= 0 ? "in" : "out";
    const s = m.seats || {};
    const tags = Array.isArray(s.verdict?.summary_tags) ? s.verdict.summary_tags : [];

    let bodyHtml = "";
    if (m.loading) {
      bodyHtml = `<div class="lhb-sub-empty">正在读取买五 / 卖五席位明细并识别机构与游资…</div>`;
    } else if (m.err) {
      bodyHtml = `<div class="lhb-sub-empty lhb-err-txt">⚠️ ${esc(m.err)}</div>`;
    } else {
      bodyHtml = `
        <div class="lhb-verdict-bar">
          ${tags.map((t) => `<span class="lhb-vtag tone-${esc(t.tone || "neutral")}">${esc(t.text)}</span>`).join("")}
        </div>
        ${it.explanation ? `<div class="lhb-exp-line">上榜原因：${esc(it.explanation)}</div>` : ""}
        <div class="lhb-seat-grid">
          ${renderSeatTable("买入前五席位", s.buy_seats, "buy")}
          ${renderSeatTable("卖出前五席位", s.sell_seats, "sell")}
        </div>
      `;
    }

    return `<div class="lhb-modal" role="dialog" aria-modal="true" aria-label="${esc(it.name)} 龙虎榜席位">
      <div class="lhb-modal-backdrop" data-lhb-action="close-modal"></div>
      <div class="lhb-modal-card">
        <header class="lhb-modal-head">
          <div class="lhb-modal-title-zone">
            <h3>${esc(it.name)}</h3>
            <span class="lhb-code-pill">${esc(it.code)}</span>
            <span class="lhb-date-pill">${esc(it.trade_date || st.data?.date || "")}</span>
            <em class="lhb-chg ${pctTone(it.change_pct)}">${esc(fmtPct(it.change_pct))}</em>
            <span class="lhb-modal-net ${netTone}">净额 ${esc(fmtMoney(it.net_amt))}</span>
          </div>
          <div class="lhb-modal-actions">
            <button type="button" class="lhb-btn-ai" data-lhb-action="ai-seat">✨ AI 拆解席位</button>
            <button type="button" class="lhb-btn-go" data-lhb-stock="${esc(it.code)}">看图体检 ›</button>
            <button type="button" class="lhb-btn" data-lhb-action="close-modal">关闭 ✕</button>
          </div>
        </header>
        <div class="lhb-modal-body">${bodyHtml}</div>
      </div>
    </div>`;
  }

  function render() {
    const root = $("lhbRoot");
    if (!root) return;
    const d = st.data;
    const sum = d?.summary || { total: 0, net_buy_count: 0, net_sell_count: 0, inst_hint_count: 0, net_buy_total: 0, net_sell_total: 0 };
    const dates = Array.isArray(d?.available_dates) ? d.available_dates : [];
    const latestDate = dates[0] || "";
    const activeDate = st.date || d?.date || "";

    const rows = getFilteredItems();
    const maxAbsNet = Math.max(1, ...rows.map((x) => Math.abs(Number(x.net_amt || 0))));

    const filters = [
      ["all", "全部上榜", sum.total],
      ["buy", "🔺 净买入", sum.net_buy_count],
      ["inst", "🏛 机构关注", sum.inst_hint_count],
      ["sell", "🔻 净卖出避雷", sum.net_sell_count],
      ["hot", "🚀 涨幅≥9%", (d?.items || []).filter((x) => Number(x.change_pct) >= 9).length],
    ];

    let bodyHtml = "";
    if (st.loading && !d) {
      bodyHtml = `<div class="lhb-empty">正在读取最新龙虎榜披露数据，请稍候…</div>`;
    } else if (st.error && !d) {
      bodyHtml = `<div class="lhb-empty lhb-err-txt">⚠️ ${esc(st.error)} <button type="button" class="lhb-btn" data-lhb-action="refresh">重试</button></div>`;
    } else if (!rows.length) {
      bodyHtml = `<div class="lhb-empty">${d && d.items?.length ? "当前筛选条件下无上榜股票，换个关键词或筛选试试。" : "该交易日暂未披露龙虎榜数据（交易日约 17:00 后公布），可点「最近披露日」。"}</div>`;
    } else {
      bodyHtml = `<div class="lhb-list">${rows
        .map((it) => {
          const net = Number(it.net_amt || 0);
          const tone = net > 0 ? "in" : net < 0 ? "out" : "flat";
          const pct = Math.max(5, Math.min(100, (Math.abs(net) / maxAbsNet) * 100));
          const reasonTags = (it.reasons || [])
            .slice(0, 2)
            .map((r) => `<span class="lhb-reason" title="${esc(it.explanation || r)}">${esc(r)}</span>`)
            .join("");
          const instBadge = it.has_inst_hint
            ? `<span class="lhb-inst-badge" title="${esc(it.explain || "")}">🏛 ${esc(it.explain || "机构现身")}</span>`
            : "";
          const d1Badge =
            it.d1_change !== null && it.d1_change !== undefined
              ? `<span class="lhb-d1 ${pctTone(it.d1_change)}">次日 ${esc(fmtPct(it.d1_change))}</span>`
              : "";

          return `<article class="lhb-card" data-lhb-open="${esc(it.code)}">
            <div class="lhb-stock-col">
              <div class="lhb-stock-top">
                <b class="lhb-stock-name">${esc(it.name)}</b>
                <span class="lhb-stock-code">${esc(it.code)}</span>
                <span class="lhb-price">${it.close_price != null ? `¥${Number(it.close_price).toFixed(2)}` : "--"}</span>
                <em class="lhb-chg ${pctTone(it.change_pct)}">${esc(fmtPct(it.change_pct))}</em>
              </div>
              <div class="lhb-meta-row">
                ${reasonTags}
                ${instBadge}
                ${d1Badge}
                ${it.turnover != null ? `<span class="lhb-turn">换手 ${Number(it.turnover).toFixed(1)}%</span>` : ""}
              </div>
            </div>

            <div class="lhb-net-col">
              <div class="lhb-net-top">
                <span class="lhb-net-val ${tone}">${esc(fmtMoney(net))}</span>
                <span class="lhb-deal-sub">买 ${esc(fmtAmt(it.buy_amt))} / 卖 ${esc(fmtAmt(it.sell_amt))}</span>
              </div>
              <span class="lhb-track"><span class="lhb-fill ${tone}" style="width:${pct.toFixed(1)}%"></span></span>
            </div>

            <div class="lhb-ops">
              <button type="button" class="lhb-btn-seat" data-lhb-open="${esc(it.code)}">查席位</button>
              <button type="button" class="lhb-btn-go" data-lhb-stock="${esc(it.code)}">看图体检 ›</button>
            </div>
          </article>`;
        })
        .join("")}</div>`;
    }

    const dateOpts = dates.length
      ? dates.map((dt) => `<option value="${esc(dt)}"${dt === activeDate ? " selected" : ""}>${esc(dt)}</option>`).join("")
      : `<option value="">最近披露日</option>`;

    root.innerHTML = `
      <div class="lhb-canvas">
        <section class="lhb-control-card card" aria-label="龙虎榜筛选">
          <div class="lhb-top-row">
            <div class="lhb-title-zone">
              <h2 class="lhb-heading">龙虎榜</h2>
              <span class="lhb-src-pill">${esc(d?.date || "最新披露")} · ${esc(d?.source || "东方财富")}</span>
              ${d ? `<span class="lhb-sum-inline">净买合计 <b class="in">${esc(fmtMoney(sum.net_buy_total))}</b> · 净卖合计 <b class="out">${esc(fmtMoney(sum.net_sell_total))}</b></span>` : ""}
            </div>
            <div class="lhb-toolbar">
              <select id="lhbDateSelect" class="lhb-select" aria-label="龙虎榜日期">${dateOpts}</select>
              ${activeDate && latestDate && activeDate !== latestDate ? `<button type="button" class="lhb-btn" data-lhb-action="latest-date">最近披露日</button>` : ""}
              <select id="lhbSortSelect" class="lhb-select" aria-label="排序方式">
                <option value="net_desc"${st.sort === "net_desc" ? " selected" : ""}>净买额 高→低</option>
                <option value="net_asc"${st.sort === "net_asc" ? " selected" : ""}>净卖额 高→低</option>
                <option value="chg_desc"${st.sort === "chg_desc" ? " selected" : ""}>涨幅 高→低</option>
                <option value="turnover_desc"${st.sort === "turnover_desc" ? " selected" : ""}>换手率 高→低</option>
              </select>
              <input id="lhbSearchInput" class="lhb-search" type="search" value="${esc(st.keyword)}" placeholder="搜代码 / 名称 / 原因…" aria-label="搜索龙虎榜" />
              <button type="button" class="lhb-btn lhb-btn-refresh" data-lhb-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "同步中…" : "↻ 刷新"}</button>
            </div>
          </div>
          <div class="lhb-filter-bar">
            ${filters
              .map(
                ([key, label, n]) =>
                  `<button type="button" class="lhb-fpill${st.filter === key ? " active" : ""}" data-lhb-filter="${key}">${label} <em>${n}</em></button>`
              )
              .join("")}
            <span class="lhb-tip-inline">点击任意上榜股即可查看买五/卖五席位（自动识别机构、北向、知名游资与拉萨散户）</span>
          </div>
        </section>
        ${bodyHtml}
      </div>
      ${renderModal()}
    `;

    bindInputs(root);
  }

  function bindInputs(root) {
    root.querySelector("#lhbDateSelect")?.addEventListener("change", (e) => {
      st.date = e.target.value || "";
      loadDaily(false);
    });
    root.querySelector("#lhbSortSelect")?.addEventListener("change", (e) => {
      st.sort = e.target.value || "net_desc";
      render();
    });
    const searchEl = root.querySelector("#lhbSearchInput");
    if (searchEl) {
      searchEl.addEventListener("input", (e) => {
        st.keyword = e.target.value || "";
        const caret = searchEl.selectionStart;
        render();
        const next = $("lhbRoot")?.querySelector("#lhbSearchInput");
        if (next) {
          next.focus();
          try {
            next.setSelectionRange(caret, caret);
          } catch (_) {}
        }
      });
    }
  }

  async function loadDaily(refresh = false) {
    const rid = ++st.requestId;
    st.loading = true;
    st.error = "";
    render();
    try {
      const qs = new URLSearchParams();
      if (st.date) qs.set("date", st.date);
      if (refresh) qs.set("refresh", "1");
      const res = await apiGet(`/api/lhb/daily?${qs.toString()}`);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) {
        st.error = (res && res.error) || "获取龙虎榜失败";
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

  async function openSeats(code) {
    const item = (st.data?.items || []).find((x) => x.code === code);
    if (!item) return;
    st.modal = { item, loading: true, seats: null, err: "" };
    render();
    try {
      const dt = item.trade_date || st.data?.date || "";
      const res = await apiGet(`/api/lhb/seats?code=${encodeURIComponent(code)}&date=${encodeURIComponent(dt)}`);
      if (!st.modal || st.modal.item.code !== code) return;
      if (!res || !res.ok) {
        st.modal.err = (res && res.error) || "席位明细读取失败";
      } else {
        st.modal.seats = res;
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

  function aiAnalyzeSeats() {
    const m = st.modal;
    if (!m || typeof window.openCoachAiModal !== "function") return;
    const it = m.item;
    const s = m.seats || {};
    const fmtSeat = (row) => `${row.dept_name}${row.badge ? ` [${row.badge}]` : ""} 买${fmtAmt(row.buy)} 卖${fmtAmt(row.sell)} 净${fmtMoney(row.net)}`;
    const tags = (s.verdict?.summary_tags || []).map((t) => t.text).join("；");
    const ctxText = [
      `龙虎榜个股：${it.name}(${it.code})，日期：${it.trade_date || st.data?.date || ""}`,
      `现价：${it.close_price ?? "--"}，涨跌幅：${fmtPct(it.change_pct)}，净买额：${fmtMoney(it.net_amt)}`,
      `上榜原因：${it.explanation || (it.reasons || []).join("、")}`,
      `自动席位体检：${tags || "暂无"}`,
      `买五席位：\n${(s.buy_seats || []).map(fmtSeat).join("\n") || "无"}`,
      `卖五席位：\n${(s.sell_seats || []).map(fmtSeat).join("\n") || "无"}`,
      "请帮小白大白话判断：这是机构真建仓、游资接力还是散户接盘？明天该重点防什么风险？",
    ].join("\n");
    window.openCoachAiModal("lhb", ctxText, `席位拆解 · ${it.name}`);
  }

  function setupDelegation() {
    const root = $("lhbRoot");
    if (!root || root.dataset.lhbBound) return;
    root.dataset.lhbBound = "1";
    root.addEventListener("click", (e) => {
      const stockBtn = e.target.closest("[data-lhb-stock]");
      if (stockBtn) {
        e.stopPropagation();
        const code = stockBtn.dataset.lhbStock;
        st.modal = null;
        render();
        if (code && typeof switchTab === "function") {
          state.currentCode = code;
          switchTab("chart");
        }
        return;
      }
      const filterBtn = e.target.closest("[data-lhb-filter]");
      if (filterBtn) {
        st.filter = filterBtn.dataset.lhbFilter || "all";
        render();
        return;
      }
      const actBtn = e.target.closest("[data-lhb-action]");
      if (actBtn) {
        const act = actBtn.dataset.lhbAction;
        if (act === "refresh") loadDaily(true);
        else if (act === "latest-date") {
          st.date = "";
          loadDaily(false);
        } else if (act === "close-modal") {
          st.modal = null;
          render();
        } else if (act === "ai-seat") {
          aiAnalyzeSeats();
        }
        return;
      }
      const openEl = e.target.closest("[data-lhb-open]");
      if (openEl) {
        openSeats(openEl.dataset.lhbOpen);
      }
    });
  }

  window.openLhbTab = async () => {
    setupDelegation();
    if (!st.inited) {
      st.inited = true;
      render();
      await loadDaily(false);
    } else if (!st.data && !st.loading) {
      await loadDaily(false);
    }
  };

  document.addEventListener("pilot-ready", () => {
    setupDelegation();
    render();
    document.querySelector('#marketTabs [data-mtab="lhb"]')?.addEventListener("click", () => {
      window.openLhbTab();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && st.modal) {
        st.modal = null;
        render();
      }
    });
  });
})();
