/* 行情看板 → 政策新闻（部委官网直采 + 历史检索 + 自定义重点部门） */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));
  const ALL_DEPT = "全部部门";

  const st = {
    inited: false,
    loading: false,
    dept: ALL_DEPT,
    keyword: "",
    searchMode: false,
    departments: [],
    keyDepts: [],
    defaultKeyDepts: [],
    items: [],
    total: 0,
    mode: "cache",
    deptUrl: "",
    stale: false,
    elapsedMs: 0,
    fetchedNew: 0,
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
    ["国家数据局", "数据局"],
    ["国家能源局", "能源局"],
    ["国家国际发展合作署", "国合署"],
    ["国家国防科技工业局", "国防科工局"],
  ];

  function shortDept(name) {
    let out = String(name || "").trim();
    for (const [a, b] of SHORT_MAP) out = out.replace(a, b);
    return out || String(name || "").trim();
  }

  function render() {
    const root = $("policyRoot");
    if (!root) return;

    const deptCount = st.departments.length || st.keyDepts.length;
    const isAll = !st.dept || st.dept === ALL_DEPT;
    const currentLabel = isAll ? ALL_DEPT : shortDept(st.dept);

    const hintText = st.searchMode
      ? `历史搜索：「${st.keyword}」`
      : isAll
      ? "全部部门按日期倒序"
      : "仅展示该部门官网直采";

    const keyItemsHtml = st.keyDepts
      .map((name) => {
        const active = st.dept === name;
        return `<div class="pol-dept-item${active ? " active" : ""}">
          <button type="button" class="pol-dept-btn" data-pol-dept="${esc(name)}" title="${esc(name)}">${esc(shortDept(name))}</button>
          <button type="button" class="pol-dept-rm" data-pol-rm="${esc(name)}" title="从重点部门移除" aria-label="移除${esc(shortDept(name))}">×</button>
        </div>`;
      })
      .join("");

    const deptOptionsHtml = [
      `<option value="">选择部门…</option>`,
      ...st.departments.map(
        (d) =>
          `<option value="${esc(d.name)}"${st.dept === d.name ? " selected" : ""}>${esc(d.short || shortDept(d.name))}${d.short && d.short !== d.name ? ` · ${esc(d.name)}` : ""}</option>`
      ),
    ].join("");

    let bodyHtml = "";
    if (st.loading && !st.items.length) {
      bodyHtml = `<div class="pol-state">正在同步部委官网最新政策，请稍候…</div>`;
    } else if (st.error) {
      bodyHtml = `<div class="pol-state pol-err">⚠️ ${esc(st.error)} <button type="button" class="pol-btn" data-pol-action="refresh">重试</button></div>`;
    } else if (!st.items.length) {
      const tip = st.searchMode
        ? "未检索到匹配的历史政策，换个关键词试试，或清除搜索后点击「刷新」抓取最新政策入库。"
        : isAll
        ? "暂无已入库政策，请点击右上角「刷新」从国务院部委官网抓取。"
        : "该部委暂未抓取到最新列表（可能为动态渲染或访问受限），可点击「官网 ↗」直接查看。";
      bodyHtml = `<div class="pol-state">${esc(tip)}</div>`;
    } else {
      bodyHtml = `<div class="pol-list">${st.items
        .map((it) => {
          const sectors = Array.isArray(it.sectors) ? it.sectors : [];
          const sectorHtml = sectors
            .map((sec) => `<span class="pol-sector">${esc(sec)}</span>`)
            .join("");
          return `<article class="pol-row">
            <span class="pol-date">${esc(it.date || "—")}</span>
            <button type="button" class="pol-src" data-pol-dept="${esc(it.source || "")}" title="只看${esc(it.source || "")}">${esc(it.source_short || shortDept(it.source || ""))}</button>
            <div class="pol-title-cell">
              <a class="pol-title" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer" title="${esc(it.title)}">${esc(it.title)}</a>
              ${sectorHtml ? `<span class="pol-sectors">${sectorHtml}</span>` : ""}
            </div>
            <a class="pol-link" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>
          </article>`;
        })
        .join("")}</div>`;
    }

    const pickerHtml = st.pickerOpen ? buildPickerModal() : "";

    root.innerHTML = `
      <div class="pol-layout">
        <aside class="pol-aside card" aria-label="国务院部门筛选">
          <div class="pol-aside-head">
            <h3>部门</h3>
            <span class="pol-count-pill">${deptCount} 个</span>
          </div>
          <button type="button" class="pol-all-btn${isAll ? " active" : ""}" data-pol-dept="${ALL_DEPT}">全部部门</button>
          <div class="pol-dept-list">${keyItemsHtml}</div>
          <button type="button" class="pol-custom-btn" data-pol-action="open-picker">+ 自定义重点部门</button>
          <div class="pol-select-wrap">
            <label for="polDeptSelect" class="pol-select-label">按全部 ${deptCount} 个部委切换</label>
            <select id="polDeptSelect" class="pol-select" aria-label="选择任意部委">${deptOptionsHtml}</select>
          </div>
        </aside>

        <section class="pol-main card" aria-label="政策列表">
          <header class="pol-header">
            <div class="pol-header-left">
              <h2>${esc(currentLabel)}</h2>
              <span class="pol-total-pill">${st.total} 条</span>
              <span class="pol-hint">${esc(hintText)}${st.loading && st.items.length ? " · 刷新中…" : ""}</span>
              ${!isAll && st.deptUrl ? `<a class="pol-site-link" href="${esc(st.deptUrl)}" target="_blank" rel="noopener noreferrer">官网 ↗</a>` : ""}
            </div>
            <form class="pol-controls" id="polSearchForm">
              <input id="polSearchInput" class="pol-search" type="search" value="${esc(st.keyword)}" placeholder="关键词搜索历史政策" aria-label="关键词搜索历史政策" />
              <button type="submit" class="pol-btn pol-btn-search">${st.searchMode ? "搜历史" : "搜索"}</button>
              ${st.searchMode ? `<button type="button" class="pol-btn" data-pol-action="clear-search">清除</button>` : ""}
              <button type="button" class="pol-btn pol-btn-refresh" data-pol-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "抓取中…" : "↻ 刷新"}</button>
            </form>
          </header>
          <div class="pol-meta-strip">
            <span>来源：中国政府网国务院部委名录及各部委官网（已自动去重并清洗标题）</span>
            ${st.fetchedNew > 0 ? `<span class="pol-new-tag">本次新增入库 ${st.fetchedNew} 条</span>` : st.stale && !st.searchMode ? `<span class="pol-stale-tag">当前显示本地缓存，点「刷新」可同步最新</span>` : ""}
          </div>
          ${bodyHtml}
        </section>
      </div>
      ${pickerHtml}
    `;

    bindEvents(root);
  }

  function buildPickerModal() {
    const kw = st.pickerFilter.trim().toLowerCase();
    const keySet = new Set(st.keyDepts);
    const list = st.departments.filter((d) => {
      if (!kw) return true;
      return String(d.name || "").toLowerCase().includes(kw) || String(d.short || "").toLowerCase().includes(kw);
    });
    return `
      <div class="pol-modal" role="dialog" aria-modal="true" aria-label="自定义重点部门">
        <div class="pol-modal-backdrop" data-pol-action="close-picker"></div>
        <div class="pol-modal-card">
          <div class="pol-modal-head">
            <h3>自定义重点部门 <span class="pol-count-pill">已选 ${st.keyDepts.length}</span></h3>
            <div class="pol-modal-actions">
              <button type="button" class="pol-btn" data-pol-action="reset-keys">恢复默认</button>
              <button type="button" class="pol-btn" data-pol-action="close-picker">完成</button>
            </div>
          </div>
          <input id="polPickerFilter" class="pol-search pol-picker-search" type="search" value="${esc(st.pickerFilter)}" placeholder="搜索部委名称（例如：海关、科技、农业、税务、外汇…）" />
          <div class="pol-picker-grid">
            ${list
              .map((d) => {
                const picked = keySet.has(d.name);
                return `<button type="button" class="pol-pick-chip${picked ? " active" : ""}" data-pol-toggle="${esc(d.name)}">
                  <span>${picked ? "✓ " : "+ "}${esc(d.short || shortDept(d.name))}</span>
                </button>`;
              })
              .join("")}
          </div>
        </div>
      </div>
    `;
  }

  function bindEvents(root) {
    root.querySelector("#polSearchForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = (root.querySelector("#polSearchInput")?.value || "").trim();
      st.keyword = val;
      if (!val) {
        st.searchMode = false;
        loadNews(false);
      } else {
        st.searchMode = true;
        loadNews(false);
      }
    });

    root.querySelector("#polDeptSelect")?.addEventListener("change", (e) => {
      const val = e.target.value;
      if (!val) return;
      st.dept = val;
      loadNews(false);
    });

    const filterInput = root.querySelector("#polPickerFilter");
    if (filterInput) {
      filterInput.focus();
      filterInput.setSelectionRange(filterInput.value.length, filterInput.value.length);
      filterInput.addEventListener("input", (e) => {
        st.pickerFilter = e.target.value || "";
        const grid = root.querySelector(".pol-picker-grid");
        if (!grid) return;
        const kw = st.pickerFilter.trim().toLowerCase();
        const keySet = new Set(st.keyDepts);
        grid.innerHTML = st.departments
          .filter((d) => !kw || String(d.name || "").toLowerCase().includes(kw) || String(d.short || "").toLowerCase().includes(kw))
          .map((d) => {
            const picked = keySet.has(d.name);
            return `<button type="button" class="pol-pick-chip${picked ? " active" : ""}" data-pol-toggle="${esc(d.name)}">
              <span>${picked ? "✓ " : "+ "}${esc(d.short || shortDept(d.name))}</span>
            </button>`;
          })
          .join("");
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
      // 保留已有列表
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
      if (st.dept && st.dept !== ALL_DEPT) params.set("dept", st.dept);
      if (st.searchMode && st.keyword) params.set("q", st.keyword);
      params.set("limit", "100");
      if (refresh) params.set("refresh", "1");
      const res = await apiGet(`/api/policy/news?${params.toString()}`);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) {
        st.error = (res && res.error) || "获取政策新闻失败";
      } else {
        st.items = Array.isArray(res.items) ? res.items : [];
        st.total = Number(res.total ?? st.items.length);
        st.mode = res.mode || "cache";
        st.deptUrl = res.dept_url || "";
        st.stale = Boolean(res.stale);
        st.fetchedNew = Number(res.fetched_new || 0);
        st.elapsedMs = Number(res.elapsed_ms || 0);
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
      }
    } catch (err) {
      if (typeof toast === "function") toast("保存重点部门失败：" + err.message);
    }
  }

  function setupDelegation() {
    const root = $("policyRoot");
    if (!root || root.dataset.polBound) return;
    root.dataset.polBound = "1";
    root.addEventListener("click", (e) => {
      const rmBtn = e.target.closest("[data-pol-rm]");
      if (rmBtn) {
        e.stopPropagation();
        const deptName = rmBtn.dataset.polRm;
        updateKeyDepts({ action: "remove", department: deptName });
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
        const nextDept = deptBtn.dataset.polDept || ALL_DEPT;
        st.dept = nextDept;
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
