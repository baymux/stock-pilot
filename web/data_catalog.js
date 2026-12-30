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

  let _detailModal = null;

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

  async function _copyText(text, label = "内容") {
    const val = String(text || "");
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      if (typeof showToast === "function") showToast(`已复制${label}：${val}`, "ok");
    } catch {
      if (typeof showToast === "function") showToast(`${label}：${val}`, "ok");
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

  function _renderModChips(modules) {
    return (modules || [])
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
  }

  function _closeDetailModal() {
    if (_detailModal) _detailModal.classList.add("hidden");
  }

  function _ensureDetailModal() {
    if (_detailModal) return _detailModal;
    const modal = document.createElement("div");
    modal.id = "dcDetailModal";
    modal.className = "dc-modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "dcModalTitle");
    modal.innerHTML = `
      <div class="dc-modal-backdrop" data-dc-close="1"></div>
      <div class="dc-modal-dialog">
        <div class="dc-modal-head">
          <div class="dc-modal-head-main">
            <h3 id="dcModalTitle"></h3>
            <div class="dc-modal-badges" id="dcModalBadges"></div>
          </div>
          <button type="button" class="dc-modal-close" data-dc-close="1" aria-label="关闭弹窗">×</button>
        </div>
        <div class="dc-modal-body" id="dcModalBody"></div>
        <div class="dc-modal-foot">
          <span class="small muted">展示完整路径与上游地址（不含任何密钥/Token）</span>
          <button type="button" class="btn btn-primary btn-sm" data-dc-close="1">关闭</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    modal.addEventListener("click", (e) => {
      if (e.target.closest("[data-dc-close]")) {
        _closeDetailModal();
        return;
      }
      const copyApi = e.target.closest("[data-modal-copy-api]");
      if (copyApi) {
        _copyText(copyApi.dataset.modalCopyApi, "接口");
        return;
      }
      const copyUrl = e.target.closest("[data-modal-copy-url]");
      if (copyUrl) {
        _copyText(copyUrl.dataset.modalCopyUrl, "上游地址");
        return;
      }
      const tabBtn = e.target.closest("[data-dc-tab]");
      if (tabBtn) {
        _closeDetailModal();
        if (typeof switchTab === "function") switchTab(tabBtn.dataset.dcTab, tabBtn.dataset.dcSub || "");
        return;
      }
      const setBtn = e.target.closest("[data-dc-open-settings]");
      if (setBtn) {
        _closeDetailModal();
        if (typeof openConfigCenter === "function") openConfigCenter(setBtn.dataset.dcOpenSettings || "sources");
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && _detailModal && !_detailModal.classList.contains("hidden")) {
        _closeDetailModal();
      }
    });
    _detailModal = modal;
    return modal;
  }

  function _openDetailModal(item) {
    if (!item) return;
    const modal = _ensureDetailModal();
    const catLabelMap = Object.fromEntries((st.data?.categories || []).map((c) => [c.key, c.label]));
    modal.querySelector("#dcModalTitle").textContent = item.name || "";
    modal.querySelector("#dcModalBadges").innerHTML = `
      <span class="dc-cat-tag">${esc(catLabelMap[item.category] || item.category)}</span>
      <span class="dc-auth-pill ${_authClass(item.auth_mode)}">${esc(item.auth_label)}</span>
      <span class="dc-status-pill ${_statusClass(item.runtime_status)}">${esc(item.runtime_label)}</span>
    `;

    const apis = item.local_apis || [];
    const apiRows = apis.length
      ? apis
          .map((a) => {
            const mCls = a.method === "POST" ? "m-post" : "m-get";
            return `<div class="dc-detail-row">
              <div class="dc-detail-code-wrap">
                <em class="dc-method ${mCls}">${esc(a.method)}</em>
                <code>${esc(a.path)}</code>
              </div>
              <button type="button" class="dc-copy-btn" data-modal-copy-api="${esc(a.path)}">复制</button>
            </div>`;
          })
          .join("")
      : `<div class="dc-detail-empty">无本地接口</div>`;

    const urls = item.upstream_urls || [];
    const fbTxt = (item.fallback_sources || []).length
      ? `备援：${item.fallback_sources.join(" → ")}`
      : "无额外备援源";
    const urlRows = urls.length
      ? urls
          .map(
            (u) => `<div class="dc-detail-row">
              <div class="dc-detail-code-wrap"><code>${esc(u)}</code></div>
              <button type="button" class="dc-copy-btn" data-modal-copy-url="${esc(u)}">复制</button>
            </div>`
          )
          .join("")
      : `<div class="dc-detail-empty">无外部请求（本机 SQLite 存储）</div>`;

    const tel = item.telemetry;
    const telHtml = tel
      ? `<div class="dc-kv-grid dc-kv-sub">
          <div><small>实际来源</small><b>${esc(tel.actual_source || "—")}</b></div>
          <div><small>复权口径</small><b>${esc(tel.adjust || "—")}</b></div>
          <div><small>成功 / 失败</small><b>${Number(tel.ok_count || 0)} / ${Number(tel.fail_count || 0)}</b></div>
          <div><small>最近观测</small><b>${esc(tel.updated_at || "待触发")}</b></div>
        </div>
        ${tel.detail ? `<p class="dc-detail-note">${esc(tel.detail)}</p>` : ""}`
      : "";

    modal.querySelector("#dcModalBody").innerHTML = `
      <section class="dc-detail-sec">
        <h4>用途与所属模块</h4>
        <p class="dc-detail-desc">${esc(item.desc || "")}</p>
        <div class="dc-mod-wrap">${_renderModChips(item.modules)}</div>
      </section>
      <section class="dc-detail-sec">
        <h4>全部本地接口（${apis.length} 个）</h4>
        <div class="dc-detail-list">${apiRows}</div>
      </section>
      <section class="dc-detail-sec">
        <h4>上游数据源与完整地址（${urls.length} 个）</h4>
        <div class="dc-detail-src-meta"><strong>主源：${esc(item.primary_source || "—")}</strong><span>${esc(fbTxt)}</span></div>
        <div class="dc-detail-list">${urlRows}</div>
      </section>
      <section class="dc-detail-sec">
        <h4>更新频次与缓存策略</h4>
        <div class="dc-kv-grid">
          <div><small>更新频次</small><b>${esc(item.update_freq || "—")}</b></div>
          <div><small>触发方式</small><b>${esc(item.update_trigger || "—")}</b></div>
          <div><small>缓存 / 存储</small><b>${esc(item.storage || "—")}</b></div>
          <div><small>缓存时长</small><b>${item.cache_ttl_sec != null ? `${Number(item.cache_ttl_sec)} 秒` : "按需 / 按日"}</b></div>
        </div>
        ${telHtml}
      </section>
    `;
    modal.classList.remove("hidden");
  }

  function _renderCatalogTable(items) {
    if (!items.length) {
      return `<div class="dc-empty">没有匹配当前筛选条件的数据项，试试清除关键词或切换分类。</div>`;
    }
    const catLabelMap = Object.fromEntries((st.data?.categories || []).map((c) => [c.key, c.label]));
    const rows = items
      .map((it) => {
        const apis = it.local_apis || [];
        const visibleApis = apis.slice(0, 2);
        const extraApiCount = apis.length - visibleApis.length;
        const moreApiBtn =
          extraApiCount > 0
            ? `<button type="button" class="dc-more-pill" data-dc-detail="${esc(it.id)}">+${extraApiCount} 个接口</button>`
            : "";

        const fbTxt = (it.fallback_sources || []).length
          ? `<div class="dc-fb">备援：${esc(it.fallback_sources.join(" → "))}</div>`
          : "";
        const urlCount = (it.upstream_urls || []).length;
        const urlMeta = urlCount > 0 ? `${urlCount} 个上游地址` : "本机存储";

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
          <td class="dc-col-mod"><div class="dc-mod-wrap">${_renderModChips(it.modules)}</div></td>
          <td class="dc-col-api">
            <div class="dc-api-wrap">
              ${visibleApis.map(_renderApiChip).join("")}
              ${moreApiBtn}
            </div>
          </td>
          <td class="dc-col-freq">
            <div class="dc-src-main">${esc(it.primary_source)}</div>
            ${fbTxt}
            <div class="dc-freq-line">
              <span class="dc-freq-badge">${esc(it.update_freq)}</span>
            </div>
            <div class="dc-freq-store">${esc(it.storage)} · ${esc(urlMeta)}</div>
          </td>
          <td class="dc-col-status">
            <div class="dc-status-stack">
              <span class="dc-auth-pill ${_authClass(it.auth_mode)}">${esc(it.auth_label)}</span>
              <span class="dc-status-pill ${_statusClass(it.runtime_status)}">${esc(it.runtime_label)}</span>
              ${telTxt}
              <button type="button" class="dc-detail-btn" data-dc-detail="${esc(it.id)}">查看全部接口 ›</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");

    return `<div class="dc-table-wrap">
      <table class="dc-table">
        <thead>
          <tr>
            <th class="dc-col-name">数据名称与用途</th>
            <th class="dc-col-mod">所属模块</th>
            <th class="dc-col-api">本地接口</th>
            <th class="dc-col-freq">上游来源与更新频次</th>
            <th class="dc-col-status">状态与详情</th>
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
          <span>ℹ️ ${esc(d.refresh_policy || "全部数据按需刷新 + 内存/本地 SQLite 缓存，0 后台定时轮询")}。点击接口标签可直接复制，点击「查看全部接口 ›」查看完整上游地址。</span>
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
      btn.addEventListener("click", () => _copyText(btn.dataset.copyApi, "接口"));
    });
    host.querySelectorAll("[data-dc-detail]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = (st.data?.items || []).find((x) => x.id === btn.dataset.dcDetail);
        _openDetailModal(item);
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
