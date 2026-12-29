/* 行情看板 → 公司公告（原创浅色「公告雷达」卡片流：信号分层 + 自选筛选 + AI 拆解） */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));

  const st = {
    inited: false,
    loading: false,
    scope: "all", // "all" | "watch"
    signal: "all", // "all" | "positive" | "risk" | "routine"
    keyword: "",
    data: null,
    error: "",
    requestId: 0,
  };

  function getFiltered() {
    const raw = Array.isArray(st.data?.items) ? st.data.items : [];
    if (st.signal === "all") return raw;
    return raw.filter((x) => x.signal === st.signal);
  }

  function render() {
    const root = $("noticesRoot");
    if (!root) return;
    const d = st.data;
    const sum = d?.summary || { total: 0, positive_count: 0, risk_count: 0, routine_count: 0 };
    const rows = getFiltered();

    const sigChips = [
      ["all", "全部信号", sum.total],
      ["positive", "✨ 偏利好", sum.positive_count],
      ["risk", "⚠️ 风险警示", sum.risk_count],
      ["routine", "常规公告", sum.routine_count],
    ];

    let bodyHtml = "";
    if (st.loading && !d) {
      bodyHtml = `<div class="nt-empty">正在扫描最新上市公司公告与信号分类…</div>`;
    } else if (st.error && !d) {
      bodyHtml = `<div class="nt-empty nt-err">⚠️ ${esc(st.error)} <button type="button" class="nt-btn" data-nt-action="refresh">重试</button></div>`;
    } else if (!rows.length) {
      const hint =
        d?.empty_hint ||
        (st.signal !== "all"
          ? "当前筛选信号下暂无公告，切回「全部信号」试试。"
          : "未检索到匹配公告，换个代码或关键词再搜一次。");
      bodyHtml = `<div class="nt-empty">${esc(hint)}</div>`;
    } else {
      bodyHtml = `<div class="nt-feed">${rows
        .map((it, idx) => {
          const sigCls = it.signal || "routine";
          const isValidStock = /^\d{6}$/.test(String(it.code || "")) && !String(it.name || "").includes("转债");
          return `<article class="nt-card sig-${esc(sigCls)}">
            <div class="nt-card-main">
              <div class="nt-meta">
                ${it.code ? `<span class="nt-stock-pill"><b>${esc(it.name || it.code)}</b> <em>${esc(it.code)}</em></span>` : ""}
                <span class="nt-sig-badge sig-${esc(sigCls)}">${esc(it.signal_label || "常规公告")}</span>
                <span class="nt-cat-pill">${esc(it.category || "其他")}</span>
                <span class="nt-time">${esc(it.display_time || it.notice_date || "")}</span>
              </div>
              <a class="nt-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>
            </div>
            <div class="nt-actions">
              <button type="button" class="nt-btn-ai" data-nt-ai="${idx}">✨ AI 拆解</button>
              ${isValidStock ? `<button type="button" class="nt-btn-go" data-nt-stock="${esc(it.code)}">查看行情 ›</button>` : ""}
              <a class="nt-btn-link" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>
            </div>
          </article>`;
        })
        .join("")}</div>`;
    }

    root.innerHTML = `
      <div class="nt-canvas">
        <section class="nt-control card" aria-label="公司公告筛选">
          <div class="nt-top-row">
            <div class="nt-title-zone">
              <h2 class="nt-heading">公司公告雷达</h2>
              <div class="nt-seg">
                <button type="button" class="nt-seg-btn${st.scope === "all" ? " active" : ""}" data-nt-scope="all">全市场最新</button>
                <button type="button" class="nt-seg-btn${st.scope === "watch" ? " active" : ""}" data-nt-scope="watch">⭐ 仅看我的自选</button>
              </div>
              <span class="nt-src">${esc(d?.source || "东方财富")} · 已自动标出利好与风险提示</span>
            </div>
            <form class="nt-toolbar" id="ntSearchForm">
              <input id="ntSearchInput" class="nt-search" type="search" value="${esc(st.keyword)}" placeholder="输入6位代码 / 名称 / 关键词" aria-label="搜索公司公告" />
              <button type="submit" class="nt-btn nt-btn-primary">搜索</button>
              ${st.keyword ? `<button type="button" class="nt-btn" data-nt-action="clear">清除</button>` : ""}
              <button type="button" class="nt-btn nt-btn-refresh" data-nt-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "刷新中…" : "↻ 刷新"}</button>
            </form>
          </div>
          <div class="nt-sig-bar">
            ${sigChips
              .map(
                ([k, label, n]) =>
                  `<button type="button" class="nt-chip${st.signal === k ? " active" : ""} chip-${k}" data-nt-sig="${k}">${label} <em>${n}</em></button>`
              )
              .join("")}
          </div>
        </section>
        ${bodyHtml}
      </div>
    `;

    root.querySelector("#ntSearchForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      st.keyword = (root.querySelector("#ntSearchInput")?.value || "").trim();
      loadNotices(true);
    });
  }

  async function loadNotices(refresh = false) {
    const rid = ++st.requestId;
    st.loading = true;
    st.error = "";
    render();
    try {
      const qs = new URLSearchParams();
      qs.set("scope", st.scope);
      if (st.keyword) qs.set("q", st.keyword);
      if (refresh) qs.set("refresh", "1");
      const res = await apiGet(`/api/notices?${qs.toString()}`);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) st.error = (res && res.error) || "获取公司公告失败";
      else st.data = res;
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

  function aiAnalyzeNotice(idx) {
    const it = getFiltered()[idx];
    if (!it || typeof window.openCoachAiModal !== "function") return;
    const ctx = [
      `上市公司：${it.name || ""} (${it.code || ""})`,
      `公告日期：${it.display_time || it.notice_date || ""}`,
      `公告类型：${it.category || ""}`,
      `初筛信号：${it.signal_label || "常规公告"}${it.signal_hit ? `（命中词：${it.signal_hit}）` : ""}`,
      `公告标题：${it.title || ""}`,
      "请用大白话告诉小白：这是真利好、真地雷还是常规过场文件？对股价短期可能有什么影响？该怎么应对？",
    ].join("\n");
    window.openCoachAiModal("notices", ctx, `公告拆解 · ${it.name || it.code}`);
  }

  function setupDelegation() {
    const root = $("noticesRoot");
    if (!root || root.dataset.ntBound) return;
    root.dataset.ntBound = "1";
    root.addEventListener("click", (e) => {
      const stockBtn = e.target.closest("[data-nt-stock]");
      if (stockBtn) {
        const code = stockBtn.dataset.ntStock;
        if (code && typeof switchTab === "function") {
          state.currentCode = code;
          switchTab("chart");
        }
        return;
      }
      const aiBtn = e.target.closest("[data-nt-ai]");
      if (aiBtn) {
        aiAnalyzeNotice(Number(aiBtn.dataset.ntAi));
        return;
      }
      const scopeBtn = e.target.closest("[data-nt-scope]");
      if (scopeBtn) {
        st.scope = scopeBtn.dataset.ntScope || "all";
        st.signal = "all";
        loadNotices(false);
        return;
      }
      const sigBtn = e.target.closest("[data-nt-sig]");
      if (sigBtn) {
        st.signal = sigBtn.dataset.ntSig || "all";
        render();
        return;
      }
      const actBtn = e.target.closest("[data-nt-action]");
      if (actBtn) {
        const act = actBtn.dataset.ntAction;
        if (act === "refresh") loadNotices(true);
        else if (act === "clear") {
          st.keyword = "";
          loadNotices(false);
        }
      }
    });
  }

  window.openNoticesTab = async () => {
    setupDelegation();
    if (!st.inited) {
      st.inited = true;
      render();
      await loadNotices(false);
    } else if (!st.data && !st.loading) {
      await loadNotices(false);
    }
  };

  document.addEventListener("pilot-ready", () => {
    setupDelegation();
    render();
    document.querySelector('#marketTabs [data-mtab="notices"]')?.addEventListener("click", () => {
      window.openNoticesTab();
    });
  });
})();
