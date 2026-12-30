/* Stock Pilot — 数据目录（系统全部数据项、本地/上游接口、更新频次与实时健康状态） */
(() => {
  "use strict";

  const esc = (v) =>
    typeof escapeHtml === "function"
      ? escapeHtml(String(v ?? ""))
      : String(v ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");

  const MODULE_ROUTE = {
    概览: ["hub", ""],
    "AI 对话": ["chat", ""],
    行情总览: ["desk", "overview"],
    短线连板: ["boards", ""],
    趋势题材: ["themes", ""],
    数据目录: ["data", ""],
  };

  const st = {
    data: null,
    loading: false,
    error: "",
    view: "catalog", // "catalog" | "health"
    category: "all",
    auth: "all", // "all" | "free" | "key"
    keyword: "",
    cleaning: false,
  };

  function _statusClass(status) {
    if (status === "ready" || status === "configured" || status === "local") return "is-ok";
    if (status === "degraded") return "is-warn";
    if (status === "unavailable" || status === "error") return "is-err";
    return "is-idle";
  }

  function _authClass(mode) {
    if (mode === "free") return "is-free";
    if (mode === "local") return "is-local";
    if (mode === "required_key") return "is-req";
    return "is-opt";
  }

  function _shortUrl(raw) {
    try {
      const u = new URL(raw);
      const path = u.pathname === "/" ? "" : u.pathname;
      const s = u.host + path;
      return s.length > 44 ? s.slice(0, 42) + "…" : s;
    } catch {
      return raw.length > 44 ? raw.slice(0, 42) + "…" : raw;
    }
  }

  function _filteredItems() {
    const all = Array.isArray(st.data?.items) ? st.data.items : [];
    const kw = st.keyword.trim().toLowerCase();
    return all.filter((it) => {
      if (st.category !== "all" && it.category !== st.category) return false;
      if (st.auth === "free" && it.auth_mode !== "free") return false;
      if (st.auth === "key" && it.auth_mode !== "optional_key" && it.auth_mode !== "required_key") return false;
      if (!kw) return true;
      const hay = [
        it.name,
        it.desc,
        it.primary_source,
        (it.fallback_sources || []).join(" "),
        (it.modules || []).join(" "),
        it.update_freq,
        it.update_trigger,
        it.storage,
        (it.local_apis || []).map((a) => `${a.method} ${a.path}`).join(" "),
        (it.upstream_urls || []).join(" "),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(kw);
    });
  }

  function _renderApiChip(api) {
    const mCls = api.method === "POST" ? "m-post" : "m-get";
    return `<button type="button" class="dc-api-chip" data-copy-api="${esc(api.path)}" title="点击复制 ${esc(api.method)} ${esc(api.path)}">
      <em class="${mCls}">${esc(api.method)}</em><code>${esc(api.path)}</code>
    </button>`;
  }

  function _renderUpstreamList(urls) {
    if (!urls || !urls.length) return `<span class="muted small">无外部请求（本机存储）</span>`;
    const head = urls.slice(0, 2).map((u) => `<div class="dc-url" title="${esc(u)}">${esc(_shortUrl(u))}</div>`).join("");
    if (urls.length <= 2) return head;
    const rest = urls.slice(2).map((u) => `<div class="dc-url" title="${esc(u)}">${esc(_shortUrl(u))}</div>`).join("");
    return `${head}<details class="dc-url-more"><summary>展开其余 ${urls.length - 2} 个上游地址</summary>${rest}</details>`;
  }

  function _renderCatalogTable(items) {
    if (!items.length) {
      return `<div class="dc-empty">没有匹配当前筛选条件的数据项，试试清除关键词或切换分类。</div>`;
    }
    const catLabelMap = Object.fromEntries((st.data?.categories || []).map((c) => [c.key, c.label]));
    const rows = items
      .map((it) => {
        const mods = (it.modules || [])
          .map((m) => {
            if (m === "设置中心") {
              return `<button type="button" class="dc-mod-chip" data-dc-open-settings="sources">${esc(m)}</button>`;
            }
            const route = MODULE_ROUTE[m];
            if (route) {
              return `<button type="button" class="dc-mod-chip" data-dc-tab="${esc(route[0])}" data-dc-sub="${esc(route[1])}">${esc(m)}</button>`;
            }
            return `<span class="dc-mod-chip is-static">${esc(m)}</span>`;
          })
          .join("");
        const fbTxt = (it.fallback_sources || []).length
          ? `<div class="dc-fb">备援：${esc(it.fallback_sources.join(" → "))}</div>`
          : "";
        const tel = it.telemetry;
        const telTxt =
          tel && (tel.ok_count || tel.fail_count || tel.updated_at)
            ? `<div class="dc-tel">成功 ${tel.ok_count} / 失败 ${tel.fail_count}${tel.updated_at ? ` · ${esc(String(tel.updated_at).slice(11, 19))}` : ""}</div>`
            : "";
        return `<tr>
          <td class="dc-col-name">
            <div class="dc-item-head">
              <b>${esc(it.name)}</b>
              <span class="dc-cat-tag">${esc(catLabelMap[it.category] || it.category)}</span>
            </div>
            <p class="dc-item-desc">${esc(it.desc)}</p>
          </td>
          <td class="dc-col-mod"><div class="dc-mod-wrap">${mods}</div></td>
          <td class="dc-col-api"><div class="dc-api-wrap">${(it.local_apis || []).map(_renderApiChip).join("")}</div></td>
          <td class="dc-col-src">
            <div class="dc-src-main">${esc(it.primary_source)}</div>
            ${fbTxt}
            <div class="dc-url-list">${_renderUpstreamList(it.upstream_urls)}</div>
          </td>
          <td class="dc-col-freq">
            <div class="dc-freq-badge">${esc(it.update_freq)}</div>
            <div class="dc-freq-sub">${esc(it.update_trigger)}</div>
            <div class="dc-freq-store">${esc(it.storage)}</div>
          </td>
          <td class="dc-col-status">
            <span class="dc-auth-pill ${_authClass(it.auth_mode)}">${esc(it.auth_label)}</span>
            <span class="dc-status-pill ${_statusClass(it.runtime_status)}">${esc(it.runtime_label)}</span>
            ${telTxt}
          </td>
        </tr>`;
      })
      .join("");

    return `<div class="dc-table-wrap">
      <table class="dc-table">
        <thead>
          <tr>
            <th>数据名称与用途</th>
            <th>所属模块</th>
            <th>本地接口（点击复制）</th>
            <th>上游数据源与地址</th>
            <th>更新频次 / 缓存</th>
            <th>配置与状态</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  }

  function _renderHealthTable() {
    const caps = Array.isArray(st.data?.capabilities) ? st.data.capabilities : [];
    if (!caps.length) {
      return `<div class="dc-empty">暂无数据源健康探测记录。</div>`;
    }
    const rows = caps
      .map(
        (c) => `<tr>
          <td><b>${esc(c.title || c.purpose)}</b><div class="dc-freq-store">${esc(c.purpose)}</div></td>
          <td><span class="dc-status-pill ${_statusClass(c.status)}">${esc(c.status_label || c.status)}</span></td>
          <td>${esc(c.source || "—")}</td>
          <td>${esc(c.adjust || "—")}</td>
          <td>${esc(c.valid_date || "—")}</td>
          <td class="dc-num">${Number(c.ok_count || 0)} / ${Number(c.fail_count || 0)}</td>
          <td class="dc-health-detail">${esc(c.detail || "")}</td>
          <td class="dc-nowrap">${esc(c.updated_at || "待触发")}</td>
        </tr>`
      )
      .join("");
    return `<div class="dc-table-wrap">
      <table class="dc-table dc-health-table">
        <thead>
          <tr>
            <th>数据能力</th>
            <th>健康状态</th>
            <th>实际来源</th>
            <th>复权口径</th>
            <th>有效日期</th>
            <th class="dc-num">成功 / 失败</th>
            <th>说明</th>
            <th>最近观测</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  }

  function render() {
    const host = document.getElementById("tab-data");
    if (!host) return;

    if (st.loading && !st.data) {
      host.innerHTML = `<div class="v5-panel muted small">正在整理系统数据目录、接口清单与实时状态…</div>`;
      return;
    }
    if (st.error && !st.data) {
      host.innerHTML = `<div class="v5-panel dc-err">⚠ ${esc(st.error)} <button type="button" class="btn btn-secondary btn-sm" id="dcRetryBtn">重试</button></div>`;
      host.querySelector("#dcRetryBtn")?.addEventListener("click", () => load(true));
      return;
    }

    const d = st.data || {};
    const sum = d.summary || {};
    const dbs = d.db_stats || {};
    const cats = d.categories || [];
    const filtered = _filteredItems();

    const catChips = [
      `<button type="button" class="dc-chip ${st.category === "all" ? "active" : ""}" data-dc-cat="all">全部 <em>${sum.total_items ?? 0}</em></button>`,
      ...cats.map(
        (c) =>
          `<button type="button" class="dc-chip ${st.category === c.key ? "active" : ""}" data-dc-cat="${esc(c.key)}">${esc(c.label)} <em>${c.count}</em></button>`
      ),
    ].join("");

    const bodyHtml =
      st.view === "health"
        ? _renderHealthTable()
        : `
          <div class="dc-filters">
            <div class="dc-cat-bar">${catChips}</div>
            <div class="dc-filter-row">
              <div class="dc-seg" role="group" aria-label="鉴权筛选">
                <button type="button" class="dc-seg-btn ${st.auth === "all" ? "active" : ""}" data-dc-auth="all">全部来源</button>
                <button type="button" class="dc-seg-btn ${st.auth === "free" ? "active" : ""}" data-dc-auth="free">免 Key 直连</button>
                <button type="button" class="dc-seg-btn ${st.auth === "key" ? "active" : ""}" data-dc-auth="key">选填 / 需配 Key</button>
              </div>
              <input id="dcSearchInput" class="dc-search" type="search" value="${esc(st.keyword)}" placeholder="搜数据名、/api/ 接口、上游域名或更新频次…" aria-label="搜索数据目录" />
              <span class="dc-count-meta">显示 <b>${filtered.length}</b> / ${sum.total_items ?? 0} 项</span>
            </div>
          </div>
          ${_renderCatalogTable(filtered)}
        `;

    host.innerHTML = `<div class="dc-page">
      <div class="v5-kpi5 v5-kpi4">
        <div class="v5-kpi5-item">
          <small>数据项与本地接口</small>
          <b>${sum.total_items ?? 0} 项</b>
          <span>共 ${sum.total_local_apis ?? 0} 个本地 API · 6 大分类</span>
        </div>
        <div class="v5-kpi5-item">
          <small>免 Key 免费底座</small>
          <b>${sum.free_items ?? 0} / ${sum.total_items ?? 0} 项</b>
          <span>开箱即用 · 选填增强 ${sum.optional_items ?? 0} 项</span>
        </div>
        <div class="v5-kpi5-item">
          <small>更新与缓存机制</small>
          <b>按需 + 缓存</b>
          <span>${sum.scheduled_jobs ?? 0} 后台定时轮询 · AI 已配 ${sum.llm_models_count ?? 0} 模型</span>
        </div>
        <div class="v5-kpi5-item">
          <small>本机 SQLite 存储</small>
          <b>${Number(dbs.size_mb || 0).toFixed(2)} MB</b>
          <span>自选 ${dbs.watchlist_count ?? 0} · K线缓存 ${dbs.kline_cache_count ?? 0} · 政策 ${dbs.policy_news_count ?? 0}</span>
        </div>
      </div>

      <section class="v5-panel dc-main-card">
        <div class="dc-toolbar">
          <div class="dc-view-tabs" role="tablist">
            <button type="button" role="tab" aria-selected="${st.view === "catalog"}" class="dc-vtab ${st.view === "catalog" ? "active" : ""}" data-dc-view="catalog">数据与接口清单</button>
            <button type="button" role="tab" aria-selected="${st.view === "health"}" class="dc-vtab ${st.view === "health" ? "active" : ""}" data-dc-view="health">实时数据源健康</button>
          </div>
          <div class="dc-actions">
            <span class="dc-updated-at">快照：${esc(d.generated_at || "—")}</span>
            <button type="button" class="btn btn-secondary btn-sm" id="dcCleanupBtn" ${st.cleaning ? "disabled" : ""}>${st.cleaning ? "清理中…" : "清理冗余缓存"}</button>
            <button type="button" class="btn btn-secondary btn-sm" id="dcConfigBtn">配置密钥 ↗</button>
            <button type="button" class="btn btn-primary btn-sm" id="dcRefreshBtn" ${st.loading ? "disabled" : ""}>${st.loading ? "刷新中…" : "↻ 刷新状态"}</button>
          </div>
        </div>
        <div class="dc-policy-strip">
          <span>ℹ️ ${esc(d.refresh_policy || "全部数据按需刷新 + 内存/本地 SQLite 缓存，0 后台定时轮询")}。点击任意本地 API 标签可复制路径，点击所属模块标签可直接跳转。</span>
        </div>
        ${bodyHtml}
      </section>
    </div>`;

    bindEvents(host);
  }

  function bindEvents(host) {
    host.querySelectorAll("[data-dc-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.view = btn.dataset.dcView;
        render();
      });
    });
    host.querySelectorAll("[data-dc-cat]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.category = btn.dataset.dcCat;
        render();
      });
    });
    host.querySelectorAll("[data-dc-auth]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.auth = btn.dataset.dcAuth;
        render();
      });
    });
    const searchEl = host.querySelector("#dcSearchInput");
    if (searchEl) {
      searchEl.addEventListener("input", () => {
        const pos = searchEl.selectionStart;
        st.keyword = searchEl.value;
        render();
        const next = document.getElementById("dcSearchInput");
        if (next) {
          next.focus();
          try { next.setSelectionRange(pos, pos); } catch {}
        }
      });
    }
    host.querySelectorAll("[data-copy-api]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const path = btn.dataset.copyApi || "";
        try {
          await navigator.clipboard.writeText(path);
          if (typeof showToast === "function") showToast("已复制接口：" + path, "ok");
        } catch {
          if (typeof showToast === "function") showToast("接口路径：" + path, "ok");
        }
      });
    });
    host.querySelectorAll("[data-dc-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (typeof switchTab === "function") switchTab(btn.dataset.dcTab, btn.dataset.dcSub || "");
      });
    });
    host.querySelectorAll("[data-dc-open-settings]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (typeof openConfigCenter === "function") openConfigCenter(btn.dataset.dcOpenSettings || "sources");
      });
    });
    host.querySelector("#dcRefreshBtn")?.addEventListener("click", () => load(true));
    host.querySelector("#dcConfigBtn")?.addEventListener("click", () => {
      if (typeof openConfigCenter === "function") openConfigCenter("sources");
    });
    host.querySelector("#dcCleanupBtn")?.addEventListener("click", async () => {
      if (st.cleaning) return;
      st.cleaning = true;
      render();
      try {
        const r = await apiPost("/api/db/cleanup-bloat", {});
        if (typeof showToast === "function") {
          showToast(r.message || (r.ok ? "冗余缓存已清理" : r.error || "清理失败"), r.ok ? "ok" : "error");
        }
      } catch (e) {
        if (typeof showToast === "function") showToast("清理失败：" + (e?.message || ""), "error");
      } finally {
        st.cleaning = false;
        await load(true);
      }
    });
  }

  async function load(force = false) {
    if (st.data && !force) {
      render();
      return;
    }
    st.loading = true;
    st.error = "";
    render();
    try {
      const res = await apiGet("/api/data/catalog");
      if (!res || !res.ok) throw new Error(res?.error || "获取数据目录失败");
      st.data = res;
    } catch (e) {
      st.error = e?.message || "无法加载数据目录";
    } finally {
      st.loading = false;
      render();
    }
  }

  window.dataCatalog = { load };
})();
