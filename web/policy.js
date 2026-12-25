/* Stock Pilot 原生单栏「政策情报台」（全宽卡片流 + 热门板块过滤 + ETF 直达体检 + 单条 AI 拆解） */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));
  const ALL_DEPT = "全部部门";

  const st = {
    inited: false,
    loading: false,
    scope: "key", // "key" | "market" | "all"
    dept: ALL_DEPT,
    sector: "",
    keyword: "",
    searchMode: false,
    departments: [],
    keyDepts: [],
    defaultKeyDepts: [],
    items: [],
    total: 0,
    deptUrl: "",
    stale: false,
    fetchedNew: 0,
    summary: {
      total_stored: 0,
      key_count: 0,
      market_count: 0,
      key_market_count: 0,
      sector_counts: [],
    },
    pickerOpen: false,
    pickerFilter: "",
    error: "",
    requestId: 0,
  };

  const SHORT_MAP = [
    ["中华人民共和国", ""],
    ["国家发展和改革委员会", "发改委"],
    ["中国证券监督管理委员会", "证监会"],
    ["中国人民银行", "央行"],
    ["国家金融监督管理总局", "金监总局"],
    ["国家外汇管理局", "外汇局"],
    ["国家统计局", "统计局"],
    ["国家卫生健康委员会", "卫健委"],
    ["人力资源和社会保障部", "人社部"],
    ["住房和城乡建设部", "住建部"],
    ["国有资产监督管理委员会", "国资委"],
    ["市场监督管理总局", "市场监管总局"],
    ["工业和信息化部", "工信部"],
    ["交通运输部", "交通部"],
    ["国家数据局", "数据局"],
    ["国家能源局", "能源局"],
    ["国家国际发展合作署", "国合署"],
    ["国家国防科技工业局", "国防科工局"],
    ["国家疾病预防控制局", "疾控局"],
  ];

  function shortDept(name) {
    let out = String(name || "").trim();
    for (const [a, b] of SHORT_MAP) out = out.replace(a, b);
    return out || String(name || "").trim();
  }

  function todayIso(offsetDays = 0) {
    const d = new Date();
    d.setDate(d.getDate() + offsetDays);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function formatGroupDate(iso) {
    if (!iso) return "日期待核";
    if (iso === todayIso(0)) return `今天 · ${iso}`;
    if (iso === todayIso(-1)) return `昨天 · ${iso}`;
    return iso;
  }

  function groupByDate(items) {
    const groups = [];
    const map = new Map();
    for (const it of items) {
      const key = it.date || "";
      let grp = map.get(key);
      if (!grp) {
        grp = { date: key, rows: [] };
        map.set(key, grp);
        groups.push(grp);
      }
      grp.rows.push(it);
    }
    return groups;
  }

  function buildCard(it, idx) {
    const sectors = Array.isArray(it.sectors) ? it.sectors : [];
    const etfs = Array.isArray(it.etfs) ? it.etfs : [];
    const isMarket = sectors.length > 0;
    const cat = it.category || "other";
    const secHtml = sectors
      .map(
        (sec) =>
          `<button type="button" class="pol-sector-chip${st.sector === sec ? " active" : ""}" data-pol-sector="${esc(sec)}" title="筛选「${esc(sec)}」相关政策">⚡ ${esc(sec)}</button>`
      )
      .join("");
    const etfHtml = etfs
      .map(
        (e) =>
          `<button type="button" class="pol-etf-pill" data-pol-etf="${esc(e.code)}" title="打开 ${esc(e.name)} 红绿灯体检">${esc(e.name)} <span>${esc(e.code)}</span> ›</button>`
      )
      .join("");

    return `<article class="pol-card${isMarket ? " is-market" : ""}" data-date="${esc(it.date || "")}">
      <div class="pol-card-body">
        <div class="pol-card-meta">
          <button type="button" class="pol-badge-dept cat-${esc(cat)}" data-pol-dept="${esc(it.source || "")}" title="只看${esc(it.source || "")}">${esc(shortDept(it.source_short || it.source || ""))}</button>
          ${secHtml}
          ${etfHtml}
        </div>
        <a class="pol-card-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a>
      </div>
      <div class="pol-card-actions">
        <button type="button" class="pol-action-ai" data-pol-ai="${idx}">✨ AI 拆解</button>
        <a class="pol-action-link" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>
      </div>
    </article>`;
  }

  function render() {
    const root = $("policyRoot");
    if (!root) return;

    const totalDepts = st.departments.length || st.keyDepts.length;
    const isAllDept = !st.dept || st.dept === ALL_DEPT;
    const sum = st.summary || {};
    const sectorList = Array.isArray(sum.sector_counts) ? sum.sector_counts : [];
    const activeScopeLabel = st.searchMode
      ? `历史搜索「${st.keyword}」`
      : !isAllDept
      ? shortDept(st.dept)
      : st.scope === "key"
      ? "重点部委"
      : st.scope === "market"
      ? "仅看A股相关"
      : "全部部委";

    const deptPills = [
      `<button type="button" class="pol-pill${isAllDept ? " active" : ""}" data-pol-dept="${ALL_DEPT}">全部</button>`,
      ...st.keyDepts.map(
        (name) =>
          `<button type="button" class="pol-pill${st.dept === name ? " active" : ""}" data-pol-dept="${esc(name)}" title="${esc(name)}">${esc(shortDept(name))}</button>`
      ),
      `<button type="button" class="pol-pill pol-pill-more" data-pol-action="open-picker">+ 更多部委</button>`,
    ];
    if (!isAllDept && !st.keyDepts.includes(st.dept)) {
      deptPills.splice(
        1,
        0,
        `<button type="button" class="pol-pill active" data-pol-dept="${esc(st.dept)}" title="${esc(st.dept)}">${esc(shortDept(st.dept))}</button>`
      );
    }
    if (!isAllDept && st.deptUrl) {
      deptPills.push(
        `<a class="pol-pill pol-pill-site" href="${esc(st.deptUrl)}" target="_blank" rel="noopener noreferrer">官网 ↗</a>`
      );
    }

    const sectorBarHtml = sectorList.length
      ? `<div class="pol-sector-bar">
          <span class="pol-bar-label">热门板块</span>
          <button type="button" class="pol-sec-filter${!st.sector ? " active" : ""}" data-pol-sector="">全部</button>
          ${sectorList
            .map(
              (s) =>
                `<button type="button" class="pol-sec-filter${st.sector === s.sector ? " active" : ""}" data-pol-sector="${esc(s.sector)}">⚡ ${esc(s.sector)} <em>${s.count}</em></button>`
            )
            .join("")}
        </div>`
      : "";

    let feedHtml = "";
    if (st.loading && !st.items.length) {
      feedHtml = `<div class="pol-empty">正在从国务院各部委官网同步最新政策，请稍候…</div>`;
    } else if (st.error) {
      feedHtml = `<div class="pol-empty pol-err">⚠️ ${esc(st.error)} <button type="button" class="pol-btn" data-pol-action="refresh">重试</button></div>`;
    } else if (!st.items.length) {
      const tip = st.searchMode
        ? "没有找到匹配的历史政策，换个关键词试试，或清除搜索后同步官网。"
        : st.sector
        ? `当前部委范围内暂无涉及「${st.sector}」的政策，可切到「全部部委」查看。`
        : st.scope === "market"
        ? "当前范围内暂无直接命中 A 股板块的政策，可切换到「重点部委」或点「同步官网」。"
        : isAllDept
        ? "暂无已入库政策，点击右上角「↻ 同步官网」即可抓取。"
        : "该部委暂未抓取到最新条目（可能为动态渲染站点），可点击「官网 ↗」直接查看。";
      feedHtml = `<div class="pol-empty">${esc(tip)}</div>`;
    } else {
      let runningIdx = 0;
      const groups = groupByDate(st.items);
      feedHtml = `<div class="pol-timeline">${groups
        .map((g) => {
          const cards = g.rows.map((row) => buildCard(row, runningIdx++)).join("");
          return `<section class="pol-day-group">
            <div class="pol-day-head">
              <span class="pol-day-dot"></span>
              <h3>${esc(formatGroupDate(g.date))}</h3>
              <span class="pol-day-count">${g.rows.length} 条</span>
            </div>
            <div class="pol-day-cards">${cards}</div>
          </section>`;
        })
        .join("")}</div>`;
    }

    root.innerHTML = `
      <div class="pol-canvas">
        <section class="pol-control-card card" aria-label="政策筛选与搜索">
          <div class="pol-top-row">
            <div class="pol-title-zone">
              <h2 class="pol-heading">政策情报台</h2>
              <div class="pol-scope-seg" role="tablist" aria-label="筛选范围">
                <button type="button" class="pol-seg-btn${isAllDept && st.scope === "key" ? " active" : ""}" data-pol-scope="key">⭐ 重点部委${sum.key_count ? ` <em>${sum.key_count}</em>` : ""}</button>
                <button type="button" class="pol-seg-btn${isAllDept && st.scope === "market" ? " active" : ""}" data-pol-scope="market">⚡ 仅看A股相关${sum.market_count ? ` <em>${sum.market_count}</em>` : ""}</button>
                <button type="button" class="pol-seg-btn${isAllDept && st.scope === "all" ? " active" : ""}" data-pol-scope="all">全部部委${sum.total_stored ? ` <em>${sum.total_stored}</em>` : ""}</button>
              </div>
              <span class="pol-head-summary">${esc(activeScopeLabel)} · ${st.total} 条${sectorList.length ? ` · 涉及 ${sectorList.length} 个板块` : ""}${st.fetchedNew > 0 ? ` · 新增 ${st.fetchedNew} 条` : ""}</span>
            </div>

            <form class="pol-toolbar" id="polSearchForm">
              <input id="polSearchInput" class="pol-search" type="search" value="${esc(st.keyword)}" placeholder="关键词搜索历史政策…" aria-label="关键词搜索历史政策" />
              <button type="submit" class="pol-btn pol-btn-search">${st.searchMode ? "再搜" : "搜索"}</button>
              ${st.searchMode ? `<button type="button" class="pol-btn" data-pol-action="clear-search">清除</button>` : ""}
              <button type="button" class="pol-btn pol-btn-refresh" data-pol-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "同步中…" : "↻ 同步官网"}</button>
              <button type="button" class="pol-btn pol-btn-depts" data-pol-action="open-picker">⚙ ${totalDepts} 个部委</button>
            </form>
          </div>

          <div class="pol-dept-bar" aria-label="重点部委快捷切换">
            <span class="pol-bar-label">部委</span>
            ${deptPills.join("")}
          </div>
          ${sectorBarHtml}
        </section>

        ${st.stale && !st.searchMode && !st.loading ? `<div class="pol-notice">当前展示本地已入库政策；点击「↻ 同步官网」可拉取各部委最新发布（已自动清洗标题并映射关联 ETF）。</div>` : ""}
        ${feedHtml}
      </div>
      ${st.pickerOpen ? buildPickerModal() : ""}
    `;

    bindEvents(root);
  }

  function buildPickerListHtml(filterText) {
    const kw = String(filterText || "").trim().toLowerCase();
    const keySet = new Set(st.keyDepts);
    const list = st.departments.filter(
      (d) => !kw || String(d.name || "").toLowerCase().includes(kw) || String(d.short || "").toLowerCase().includes(kw)
    );
    if (!list.length) {
      return `<div class="pol-picker-empty">未找到匹配部委</div>`;
    }
    return list
      .map((d) => {
        const picked = keySet.has(d.name);
        const sname = d.short || shortDept(d.name);
        return `<div class="pol-picker-row${st.dept === d.name ? " active" : ""}">
          <button type="button" class="pol-picker-go" data-pol-pick-go="${esc(d.name)}" title="立即查看${esc(d.name)}">
            <b>${esc(sname)}</b>${sname !== d.name ? `<span>${esc(d.name)}</span>` : ""}
          </button>
          <button type="button" class="pol-picker-star${picked ? " active" : ""}" data-pol-toggle="${esc(d.name)}" title="${picked ? "从重点部委移除" : "加入重点部委快捷栏"}">${picked ? "★ 重点" : "☆ 关注"}</button>
        </div>`;
      })
      .join("");
  }

  function buildPickerModal() {
    return `
      <div class="pol-modal" role="dialog" aria-modal="true" aria-label="全部部委与重点设置">
        <div class="pol-modal-backdrop" data-pol-action="close-picker"></div>
        <div class="pol-modal-card">
          <div class="pol-modal-head">
            <h3>全部部委切换与关注 <span class="pol-count-pill">重点 ${st.keyDepts.length} / 共 ${st.departments.length}</span></h3>
            <div class="pol-modal-actions">
              <button type="button" class="pol-btn" data-pol-action="reset-keys">恢复默认</button>
              <button type="button" class="pol-btn pol-btn-search" data-pol-action="close-picker">完成</button>
            </div>
          </div>
          <input id="polPickerFilter" class="pol-search pol-picker-search" type="search" value="${esc(st.pickerFilter)}" placeholder="搜索部委（例如：海关、科技、农业、税务、外汇、工信…）" />
          <div class="pol-picker-list">${buildPickerListHtml(st.pickerFilter)}</div>
        </div>
      </div>
    `;
  }

  function bindEvents(root) {
    root.querySelector("#polSearchForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = (root.querySelector("#polSearchInput")?.value || "").trim();
      st.keyword = val;
      st.searchMode = Boolean(val);
      loadNews(false);
    });

    const filterInput = root.querySelector("#polPickerFilter");
    if (filterInput) {
      filterInput.focus();
      filterInput.setSelectionRange(filterInput.value.length, filterInput.value.length);
      filterInput.addEventListener("input", (e) => {
        st.pickerFilter = e.target.value || "";
        const listEl = root.querySelector(".pol-picker-list");
        if (listEl) listEl.innerHTML = buildPickerListHtml(st.pickerFilter);
      });
    }
  }

  async function loadDepartments(force = false) {
    try {
      const res = await apiGet(`/api/policy/departments${force ? "?refresh=1" : ""}`);
      if (res && res.ok) {
        st.departments = Array.isArray(res.departments) ? res.departments : [];
        st.keyDepts = Array.isArray(res.key_departments) ? res.key_departments : [];
        st.defaultKeyDepts = Array.isArray(res.default_key_departments) ? res.default_key_departments : [];
      }
    } catch (err) {
      // 保留现有缓存
    }
  }

  async function loadNews(refresh = false) {
    const rid = ++st.requestId;
    st.loading = true;
    st.error = "";
    st.fetchedNew = 0;
    render();
    try {
      const params = new URLSearchParams();
      params.set("scope", st.scope);
      if (st.dept && st.dept !== ALL_DEPT) params.set("dept", st.dept);
      if (st.sector) params.set("sector", st.sector);
      if (st.searchMode && st.keyword) params.set("q", st.keyword);
      params.set("limit", "100");
      if (refresh) params.set("refresh", "1");
      const res = await apiGet(`/api/policy/news?${params.toString()}`);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) {
        st.error = (res && res.error) || "获取政策情报失败";
      } else {
        st.items = Array.isArray(res.items) ? res.items : [];
        st.total = Number(res.total ?? st.items.length);
        st.deptUrl = res.dept_url || "";
        st.stale = Boolean(res.stale);
        st.fetchedNew = Number(res.fetched_new || 0);
        if (res.summary) st.summary = res.summary;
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

  async function updateKeyDepts(payload) {
    try {
      const res = await apiPost("/api/policy/key-departments", payload);
      if (res && res.ok && Array.isArray(res.key_departments)) {
        st.keyDepts = res.key_departments;
        render();
        if (st.scope === "key" && (!st.dept || st.dept === ALL_DEPT)) {
          loadNews(false);
        }
      }
    } catch (err) {
      if (typeof toast === "function") toast("保存重点部委失败：" + err.message);
    }
  }

  function openSinglePolicyAi(idx) {
    const it = st.items[idx];
    if (!it) return;
    const secs = (it.sectors || []).join("、") || "暂无直接匹配板块";
    const etfs = (it.etfs || []).map((e) => `${e.name}(${e.code})`).join("、") || "无";
    const ctxText = [
      "请重点针对以下【单条官方政策】进行小白友好的 4 段式拆解（区分实质利好还是常规政务会议，不编造未提及数据）：",
      `发布日期：${it.date || "未知"}`,
      `发布部委：${it.source || ""}`,
      `政策标题：${it.title || ""}`,
      `系统初筛关联板块：${secs}`,
      `对应参考 ETF：${etfs}`,
      `官方原文链接：${it.url || ""}`,
    ].join("\n");
    if (typeof window.openCoachAiModal === "function") {
      window.openCoachAiModal("policy", ctxText, `政策拆解 · ${shortDept(it.source || "")}`);
    }
  }

  function setupDelegation() {
    const root = $("policyRoot");
    if (!root || root.dataset.polBound) return;
    root.dataset.polBound = "1";
    root.addEventListener("click", (e) => {
      const etfBtn = e.target.closest("[data-pol-etf]");
      if (etfBtn) {
        const code = etfBtn.dataset.polEtf;
        if (code && typeof switchTab === "function") {
          state.currentCode = code;
          switchTab("chart");
        }
        return;
      }
      const aiBtn = e.target.closest("[data-pol-ai]");
      if (aiBtn) {
        openSinglePolicyAi(Number(aiBtn.dataset.polAi));
        return;
      }
      const scopeBtn = e.target.closest("[data-pol-scope]");
      if (scopeBtn) {
        st.scope = scopeBtn.dataset.polScope || "key";
        st.dept = ALL_DEPT;
        st.sector = "";
        loadNews(false);
        return;
      }
      const secBtn = e.target.closest("[data-pol-sector]");
      if (secBtn) {
        const nextSec = secBtn.dataset.polSector || "";
        st.sector = st.sector === nextSec && nextSec ? "" : nextSec;
        loadNews(false);
        return;
      }
      const pickGoBtn = e.target.closest("[data-pol-pick-go]");
      if (pickGoBtn) {
        st.dept = pickGoBtn.dataset.polPickGo || ALL_DEPT;
        st.sector = "";
        st.pickerOpen = false;
        loadNews(false);
        return;
      }
      const toggleBtn = e.target.closest("[data-pol-toggle]");
      if (toggleBtn) {
        const name = toggleBtn.dataset.polToggle;
        const exists = st.keyDepts.includes(name);
        updateKeyDepts({ action: exists ? "remove" : "add", department: name });
        return;
      }
      const deptBtn = e.target.closest("[data-pol-dept]");
      if (deptBtn) {
        st.dept = deptBtn.dataset.polDept || ALL_DEPT;
        st.sector = "";
        loadNews(false);
        return;
      }
      const actBtn = e.target.closest("[data-pol-action]");
      if (actBtn) {
        const act = actBtn.dataset.polAction;
        if (act === "refresh") {
          st.searchMode = false;
          st.keyword = "";
          loadNews(true);
        } else if (act === "clear-search") {
          st.searchMode = false;
          st.keyword = "";
          loadNews(false);
        } else if (act === "open-picker") {
          st.pickerOpen = true;
          st.pickerFilter = "";
          render();
        } else if (act === "close-picker") {
          st.pickerOpen = false;
          render();
        } else if (act === "reset-keys") {
          updateKeyDepts({ action: "reset" });
        }
      }
    });
  }

  window.openPolicyTab = async () => {
    setupDelegation();
    if (!st.inited) {
      st.inited = true;
      render();
      await loadDepartments(false);
      await loadNews(false);
    } else if (!st.items.length && !st.loading) {
      await loadNews(false);
    }
  };

  document.addEventListener("pilot-ready", () => {
    setupDelegation();
    render();
    document.querySelector('#marketTabs [data-mtab="policy"]')?.addEventListener("click", () => {
      window.openPolicyTab();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && st.pickerOpen) {
        st.pickerOpen = false;
        render();
      }
    });
  });
})();
