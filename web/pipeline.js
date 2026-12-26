/* 四步递进智能投研流水线前端控制器（v4.4.0） */
(() => {
  const esc = (v) => (typeof escapeHtml === "function" ? escapeHtml(String(v ?? "")) : String(v ?? ""));
  let currentJob = null;
  let marketSlot = { slot: "anytime", label: "全时段" };
  let mode = "smart_time";
  let pollTimer = null;
  let barEl = null;
  let modalEl = null;

  function isVisibleTab() {
    return false;
  }

  function ensureBar() {
    if (barEl && barEl.isConnected) return barEl;
    const host = document.createElement("section");
    host.id = "spPipelineBar";
    host.className = "pl-strip";
    host.setAttribute("aria-label", "四步递进投研流程");
    const firstPanel = document.querySelector("#tab-desk");
    if (firstPanel && firstPanel.parentElement) {
      firstPanel.parentElement.insertBefore(host, firstPanel);
    } else {
      document.querySelector("main")?.prepend(host);
    }
    host.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.plTab) {
        const t = b.dataset.plTab;
        if (t === "desk") switchTab("desk");
        else if (t === "recommend") switchTab("recommend", "pool");
        else if (t === "chart") switchTab("chart");
        else if (t === "plan") switchTab("plan", "execute");
      } else if (b.id === "plRunBtn") {
        startPipelineRun();
      } else if (b.id === "plViewLastBtn") {
        openModal();
      }
    });
    host.addEventListener("change", (e) => {
      if (e.target.id === "plModeSel") mode = e.target.value;
    });
    barEl = host;
    return host;
  }

  function renderBar() {
    const el = ensureBar();
    const tab = (typeof state !== "undefined" && state.activeTab) || "desk";
    el.hidden = !isVisibleTab(tab);
    if (el.hidden) return;
    const running = currentJob?.status === "running";
    const stages = currentJob?.stages || [];
    const cls = (idx, tabKey) => {
      const st = stages[idx]?.status;
      if (st === "running") return "is-running";
      if (st === "done") return "is-done";
      return tab === tabKey ? "is-cur" : "";
    };
    const ico = (idx, n) => {
      const st = stages[idx]?.status;
      if (st === "done") return "✓";
      if (st === "running") return "◌";
      return String(n);
    };
    el.innerHTML = `
      <div class="pl-flow">
        <button type="button" class="pl-step-chip ${cls(0, "desk")}" data-pl-tab="desk"><i>${ico(0, 1)}</i>行情分析</button>
        <span class="pl-arrow" aria-hidden="true">→</span>
        <button type="button" class="pl-step-chip ${cls(1, "recommend")}" data-pl-tab="recommend"><i>${ico(1, 2)}</i>策略选股</button>
        <span class="pl-arrow" aria-hidden="true">→</span>
        <button type="button" class="pl-step-chip ${cls(2, "chart")}" data-pl-tab="chart"><i>${ico(2, 3)}</i>个股分析</button>
        <span class="pl-arrow" aria-hidden="true">→</span>
        <button type="button" class="pl-step-chip ${cls(3, "plan")}" data-pl-tab="plan"><i>${ico(3, 4)}</i>交易计划 / 模拟买卖</button>
      </div>
      <div class="pl-actions">
        <span class="pl-slot-pill">🕒 ${esc(marketSlot.label || "全时段")}</span>
        <select id="plModeSel" class="pl-mode-sel" aria-label="策略执行模式">
          <option value="smart_time" ${mode === "smart_time" ? "selected" : ""}>按时段智能</option>
          <option value="all" ${mode === "all" ? "selected" : ""}>全部执行</option>
        </select>
        ${currentJob ? `<button type="button" id="plViewLastBtn" class="pl-ghost-btn">${running ? "查看实时进度" : "查看上次结果"}</button>` : ""}
        <button type="button" id="plRunBtn" class="pl-run-btn" ${running ? "disabled" : ""}>${running ? "⏳ 流水线执行中…" : "🚀 一键全流程投研"}</button>
      </div>
    `;
  }

  function ensureModal() {
    if (modalEl && modalEl.isConnected) return modalEl;
    const host = document.createElement("div");
    host.id = "spPipelineModal";
    host.className = "pl-backdrop";
    host.hidden = true;
    host.addEventListener("click", (e) => {
      if (e.target === host) { closeModal(); return; }
      const b = e.target.closest("button");
      if (!b) return;
      if ("plClose" in b.dataset) closeModal();
      else if ("plGotoPlan" in b.dataset) { closeModal(); switchTab("plan", "execute"); }
      else if ("plGotoPaper" in b.dataset) { closeModal(); switchTab("holdings", "paper"); }
      else if ("plGotoAna" in b.dataset) { closeModal(); switchTab("recommend", "analyses"); }
      else if ("plGotoPool" in b.dataset) { closeModal(); switchTab("recommend", "pool"); }
      else if ("plCancel" in b.dataset && currentJob?.id) cancelPipelineRun(currentJob.id);
      else if (b.dataset.plCode) { closeModal(); state.currentCode = b.dataset.plCode; switchTab("chart"); }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && modalEl && !modalEl.hidden) closeModal();
    });
    document.body.appendChild(host);
    modalEl = host;
    return host;
  }

  function closeModal() {
    if (modalEl) modalEl.hidden = true;
  }

  function openModal() {
    const host = ensureModal();
    renderModal();
    window.dispatchEvent(new CustomEvent("pilot-pipeline-updated", { detail: currentJob }));
    host.hidden = false;
  }

  function renderModal() {
    const host = ensureModal();
    const j = currentJob;
    if (!j) { host.hidden = true; return; }
    const running = j.status === "running";
    const stText = { pending: "待执行", running: "执行中", done: "已完成", failed: "失败" };
    const stages = j.stages || [];
    const s1 = stages[0]?.data;
    const s2 = stages[1]?.data;
    const s3 = stages[2]?.data;
    const s4 = stages[3]?.data;

    const funnelHtml = `<div class="pl-funnel">${stages.map((s) => `
      <div class="pl-stage-card is-${esc(s.status)}">
        <div class="pl-stage-top"><b>${s.step}. ${esc(s.title)}</b><span class="pl-stage-ico">${esc(stText[s.status] || s.status)}</span></div>
        <small>${esc(s.summary || "")}</small>
      </div>`).join("")}</div>`;

    let detailHtml = "";
    if (s1) {
      detailHtml += `<section class="pl-panel">
        <h4>① 行情分析结论 <span class="pl-tag is-soft">${esc(s1.regime_label || "")}</span><span class="pl-tag is-warn">建议总仓 ≤${s1.max_pos_pct ?? 20}%</span></h4>
        <div class="pl-mini-chips">
          ${(s1.focus_sectors || []).map((x) => `<span>主线：${esc(x)}</span>`).join("")}
          ${(s1.avoid_sectors || []).map((x) => `<span>回避：${esc(x)}</span>`).join("")}
        </div>
        <details style="margin-top:8px"><summary style="cursor:pointer;color:#5334d7;font-size:12.5px;font-weight:600">展开行情分析全文</summary><pre style="white-space:pre-wrap;font-family:inherit;font-size:12.5px;line-height:1.65;background:#f7f7fd;padding:10px;border-radius:8px;margin-top:6px;max-height:240px;overflow:auto">${esc(s1.report_markdown || "")}</pre></details>
      </section>`;
    }
    if (s2) {
      detailHtml += `<section class="pl-panel">
        <h4>② 策略选股（承接行情） <span class="pl-tag is-good">入选初筛 ${s2.kept_candidates?.length || 0}</span><span class="pl-tag is-drop">淘汰 ${(s2.discarded || []).length}</span></h4>
        <div class="pl-mini-chips">
          ${(s2.executed_prompts || []).map((p) => `<span>✓ ${esc(p.label)}（${p.picks_count}只）</span>`).join("")}
          ${(s2.skipped_prompts || []).slice(0, 6).map((p) => `<span title="${esc(p.reason)}">⏭ ${esc(p.label)} · ${esc(p.time_slot_label || "时段跳过")}</span>`).join("")}
        </div>
      </section>`;
    }
    if (s3) {
      const kept = s3.kept || [];
      const disc = s3.discarded || [];
      detailHtml += `<section class="pl-panel">
        <h4>③ 个股深度分析（留其精华） <span class="pl-tag is-good">✅ 保留 ${kept.length}</span><span class="pl-tag is-drop">🗑 已自动丢弃 ${disc.length}</span></h4>
        <div class="pl-grid2">
          ${kept.map((x) => `<div class="pl-stock-card"><div class="pl-srow"><b>${esc(x.name)} <small style="display:inline">${esc(x.code)}</small></b><span class="pl-tag is-good">保留 · ${esc(x.stance)}</span></div><small>${esc(x.reason)}</small>${x.report_markdown ? `<details><summary>查看个股分析报告</summary><pre>${esc(x.report_markdown)}</pre></details>` : ""}<div style="margin-top:6px"><button type="button" class="pl-ghost-btn" data-pl-code="${esc(x.code)}">看 K 线 ›</button></div></div>`).join("")}
          ${disc.map((x) => `<div class="pl-stock-card is-discard"><div class="pl-srow"><b>${esc(x.name)} <small style="display:inline">${esc(x.code)}</small></b><span class="pl-tag is-drop">已丢弃</span></div><small>${esc(x.reason)}</small></div>`).join("")}
        </div>
      </section>`;
    }
    if (s4) {
      const plans = s4.added_plans || [];
      const buys = s4.added_paper_orders || [];
      const sells = s4.added_paper_sells || [];
      detailHtml += `<section class="pl-panel">
        <h4>④ 自动加入实盘交易计划 & 模拟盘买卖</h4>
        <div class="pl-grid2">
          ${plans.map((p) => `<div class="pl-stock-card"><div class="pl-srow"><b>${esc(p.name)} ${esc(p.code)}</b><span class="pl-tag is-soft">实盘计划</span></div><small>买区 ¥${p.buy_low}–¥${p.buy_high} · 止损 ¥${p.stop_loss} · 建议 ${p.qty} 股</small></div>`).join("")}
          ${buys.map((o) => `<div class="pl-stock-card"><div class="pl-srow"><b>${esc(o.name)} ${esc(o.code)}</b><span class="pl-tag is-good">模拟买单</span></div><small>触发 ¥${o.trigger_price} · 止损 ¥${o.stop_loss} · ${o.qty} 股</small></div>`).join("")}
          ${sells.map((o) => `<div class="pl-stock-card is-discard"><div class="pl-srow"><b>${esc(o.name)} ${esc(o.code)}</b><span class="pl-tag is-warn">模拟卖单</span></div><small>触发 ¥${o.trigger_price} · ${o.qty} 股 · ${esc(o.reason)}</small></div>`).join("")}
        </div>
        ${!plans.length && !buys.length && !sells.length ? `<small style="color:#696c8c">${esc(s4.summary || "本轮暂无新增委托或计划。")}</small>` : ""}
      </section>`;
    }

    host.innerHTML = `<div class="pl-modal" role="dialog" aria-modal="true" aria-label="四步递进投研流水线">
      <header class="pl-head">
        <div>
          <span class="pl-tag ${running ? "is-soft" : j.status === "ok" ? "is-good" : "is-drop"}">${running ? "流水线运行中" : j.status === "ok" ? "全流程已完成" : j.status === "cancelled" ? "已取消" : "执行异常"}</span>
          <h3>🚀 四步递进智能投研流水线</h3>
          <small>${esc(j.summary || "")} · 模式：${j.mode === "all" ? "全部策略执行" : "按时段智能（" + esc(j.market_slot?.label || "") + "）"}</small>
        </div>
        <div class="pl-head-right">
          ${running ? `<button type="button" class="pl-ghost-btn" data-pl-cancel>停止</button>` : ""}
          <button type="button" class="pl-x" data-pl-close aria-label="关闭">✕</button>
        </div>
      </header>
      <div class="pl-body">${funnelHtml}${detailHtml}</div>
      <footer class="pl-foot">
        <button type="button" class="pl-ghost-btn" data-pl-goto-pool>统一选股池</button>
        <button type="button" class="pl-ghost-btn" data-pl-goto-ana>分析记录</button>
        <button type="button" class="pl-ghost-btn" data-pl-goto-plan>交易计划 →</button>
        <button type="button" class="pl-run-btn" data-pl-goto-paper>模拟盘 →</button>
        <button type="button" class="pl-ghost-btn" data-pl-close>关闭</button>
      </footer>
    </div>`;
  }

  async function loadLatest() {
    try {
      const r = await apiGet("/api/pipeline/latest");
      if (r.market_slot) marketSlot = r.market_slot;
      if (r.job) {
        currentJob = r.job;
        if (r.job.status === "running") poll(r.job.id);
      }
      renderBar();
    } catch {}
  }

  async function startPipelineRun() {
    try {
      const r = await apiPost("/api/pipeline/run", {
        mode,
        max_pick_prompts: mode === "all" ? 0 : 3,
        max_stock_analyze: 4,
        max_dispatch: 3,
        add_real_plan: true,
        add_paper: true,
      });
      if (!r.ok) throw Error(r.error || "启动失败");
      currentJob = r.job;
      renderBar();
      openModal();
      poll(r.job.id);
    } catch (e) {
      if (typeof showToast === "function") showToast(e.message || "启动失败", "error");
    }
  }

  async function cancelPipelineRun(pid) {
    try {
      await apiPost("/api/pipeline/cancel/" + encodeURIComponent(pid), {});
      clearTimeout(pollTimer);
      if (currentJob && currentJob.id === pid) currentJob.status = "cancelled";
      renderBar();
      renderModal();
    window.dispatchEvent(new CustomEvent("pilot-pipeline-updated", { detail: currentJob }));
    } catch {}
  }

  function poll(pid) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      try {
        const r = await apiGet("/api/pipeline/status/" + encodeURIComponent(pid));
        if (r.ok && r.job) {
          currentJob = r.job;
          renderBar();
          if (modalEl && !modalEl.hidden) renderModal();
          if (r.job.status === "running") {
            poll(pid);
          } else if (typeof showToast === "function") {
            showToast(r.job.summary || "全流程投研已完成", r.job.status === "ok" ? "ok" : "warn");
            if (typeof window.selectionOpen === "function" && state.activeTab === "recommend") {
              const activeSub = document.querySelector("#recSubtabs .subtab-btn.active")?.dataset?.rtab;
              if (activeSub && ["pool", "picks", "analyses"].includes(activeSub)) {
                window.selectionOpen(activeSub);
              }
            }
          }
        }
      } catch {
        poll(pid);
      }
    }, 2000);
  }

  window.spPipeline = { start: startPipelineRun, openModal, refresh: loadLatest };

  window.addEventListener("pilot-nav", () => renderBar());
  document.addEventListener("pilot-ready", () => {
    renderBar();
    loadLatest();
  });
})();
