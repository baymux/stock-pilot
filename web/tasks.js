/* Stock Pilot v6.4 — 独立「任务执行」中心 (#tab-tasks) 与详细执行日志弹窗 */
(() => {
  "use strict";

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  let data = null;
  let activeModule = "all";
  let loading = false;
  let pollTimer = null;
  let activeLogKey = "";
  let activeLogTab = "runs";
  let logPayload = null;

  const STATE_META = {
    running: ["运行中", "is-running"],
    waiting: ["等待执行", "is-waiting"],
    closed: ["休市待机", "is-closed"],
    paused: ["已暂停", "is-paused"],
    stopped: ["已急停", "is-stopped"],
  };

  const RUN_META = {
    ok: ["成功", "is-ok"],
    partial: ["部分完成", "is-partial"],
    failed: ["失败", "is-failed"],
    running: ["运行中", "is-running"],
  };

  function _allTasks(d) {
    if (!d) return [];
    const list = [];
    if (d.pipeline_schedule) list.push(d.pipeline_schedule);
    for (const j of d.jobs || []) list.push(j);
    if (d.selection_schedule) list.push(d.selection_schedule);
    return list;
  }

  function _fmtDuration(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n) || n <= 0) return "";
    return n < 10 ? `${n.toFixed(1)}s` : `${Math.round(n)}s`;
  }

  function _fmtInterval(task) {
    if (Array.isArray(task.times) && task.times.length) {
      return `每日 ${task.times.join(" / ")}`;
    }
    const sec = Number(task.interval || 0);
    if (sec >= 60) {
      const m = sec / 60;
      return `每 ${Number.isInteger(m) ? m : m.toFixed(1)} 分钟`;
    }
    if (sec > 0) return `每 ${sec} 秒`;
    return "";
  }

  function _eventCls(ev) {
    const u = String(ev || "").toUpperCase();
    if (u === "BUY" || u === "SELL" || u === "OK" || u === "PROTECT") return "is-ok";
    if (u === "BLOCKED" || u === "FAILED" || u === "ERROR" || u === "STALE") return "is-failed";
    if (u === "SKIP" || u === "CHECK" || u === "判断") return "is-info";
    return "is-partial";
  }

  function _renderObservation(obs) {
    if (!obs || typeof obs !== "object") return "";
    const chips = [];
    if (obs.valid != null && obs.total != null) chips.push(`有效报价 ${obs.valid}/${obs.total}`);
    if (obs.tiers_count != null) chips.push(`新浪四档 ${obs.tiers_count} 只`);
    if (obs.minute_net_count != null) chips.push(`分时观察 ${obs.minute_net_count} 只`);
    if (obs.new_alerts != null) chips.push(`新增异动 ${obs.new_alerts} 条`);
    if (obs.daily_count != null) chips.push(`东财收盘净额 ${obs.daily_count} 只`);
    if (obs.captured) chips.push(`快照 ${obs.captured}`);
    const gaps = obs.tiers_gaps && typeof obs.tiers_gaps === "object" ? Object.entries(obs.tiers_gaps) : [];
    const gapHtml = gaps.length
      ? `<div class="v6-tk-gaps"><strong>数据缺口提示（${gaps.length}）：</strong>${gaps
          .slice(0, 8)
          .map(([c, msg]) => `<span><code>${esc(c)}</code> ${esc(String(msg).slice(0, 50))}</span>`)
          .join("")}</div>`
      : "";
    if (!chips.length && !gapHtml) return "";
    return `<div class="v6-tk-obs">${chips.map((x) => `<span class="v6-tk-chip">${esc(x)}</span>`).join("")}</div>${gapHtml}`;
  }

  function _renderRunCard(run, idx, taskKey) {
    const [rLbl, rCls] = RUN_META[run.state] || [run.state || "已记录", "is-partial"];
    const dur = _fmtDuration(run.duration);
    const actions = Array.isArray(run.actions) ? run.actions : [];
    const stages = Array.isArray(run.stages) ? run.stages : [];
    const openAttr = idx === 0 ? "open" : "";

    const stageHtml = stages.length
      ? `<div class="v6-tk-stages">${stages
          .map(
            (s) => `
          <div class="v6-tk-stage ${s.status === "done" ? "is-done" : s.status === "failed" ? "is-failed" : ""}">
            <small>第 ${esc(s.step)} 步 · ${esc(s.status || "pending")}</small>
            <b>${esc(s.title || "")}</b>
            <span>${esc(s.summary || "无摘要")}</span>
          </div>`
          )
          .join("")}</div>
          <div style="margin-top:8px;text-align:right">
            <button type="button" class="v6-th-link" data-tk-goto-pipe>前往一键投研查看完整报告 →</button>
          </div>`
      : "";

    const actionHtml = actions.length
      ? `<div class="v6-tk-tbl-wrap"><table class="v6-tk-subtbl">
          <thead><tr><th style="width:92px">事件</th><th style="width:140px">标的 / 步骤</th><th>详细说明</th></tr></thead>
          <tbody>${actions
            .slice(0, 60)
            .map(
              (a) => `
            <tr>
              <td><span class="v6-tk-ev ${_eventCls(a.event)}">${esc(a.event || "记录")}</span></td>
              <td><b>${esc(a.name || a.code || "—")}</b>${a.code ? `<small class="v6-tk-code">${esc(a.code)}</small>` : ""}</td>
              <td>${esc(a.detail || "")}</td>
            </tr>`
            )
            .join("")}</tbody>
        </table>${actions.length > 60 ? `<div class="small muted" style="padding:6px">仅显示前 60 条，共 ${actions.length} 条明细</div>` : ""}</div>`
      : "";

    const obsHtml = _renderObservation(run.observation);
    const extraSelHtml =
      taskKey === "selection_pool" && Array.isArray(run.failed) && run.failed.length
        ? `<div class="v6-tk-gaps"><strong>缺失标的（${run.failed.length}）：</strong>${run.failed.slice(0, 12).map((c) => `<code>${esc(c)}</code>`).join(" ")}</div>`
        : "";

    const hasDetail = Boolean(stageHtml || actionHtml || obsHtml || extraSelHtml);
    return `
      <details class="v6-tk-run" ${openAttr}>
        <summary class="v6-tk-run-sum">
          <div class="v6-tk-run-left">
            <span class="v6-tk-rbadge ${rCls}">${esc(rLbl)}</span>
            <b class="v6-tk-mono">${esc(run.at || run.started_at || "—")}</b>
            ${dur ? `<span class="v6-tk-dur">耗时 ${esc(dur)}</span>` : ""}
            ${actions.length ? `<span class="v6-tk-dur">${actions.length} 条明细</span>` : ""}
          </div>
          <div class="v6-tk-run-note">${esc(run.note || "无摘要")}</div>
          <span class="v6-tk-chev" aria-hidden="true">›</span>
        </summary>
        <div class="v6-tk-run-body">
          ${run.note ? `<div class="v6-tk-fullnote"><strong>摘要：</strong>${esc(run.note)}</div>` : ""}
          ${stageHtml}
          ${obsHtml}
          ${extraSelHtml}
          ${actionHtml}
          ${!hasDetail ? `<div class="small muted">本轮未记录额外明细项。</div>` : ""}
        </div>
      </details>`;
  }

  function renderLogModal() {
    const bodyEl = document.getElementById("taskLogBody");
    const titleEl = document.getElementById("taskLogModalTitle");
    const metaEl = document.getElementById("taskLogMeta");
    if (!bodyEl || !titleEl || !metaEl) return;

    if (!logPayload) {
      bodyEl.innerHTML = `<div class="muted small" style="padding:20px;text-align:center">正在读取详细执行日志…</div>`;
      return;
    }
    const t = logPayload.task || {};
    const [stLbl, stCls] = STATE_META[t.state] || [t.state || "—", "is-closed"];
    titleEl.textContent = `${t.title || activeLogKey} · 执行日志`;
    metaEl.innerHTML = `
      <span class="v6-tk-mod-pill">${esc(t.module_label || "任务")}</span>
      <span class="v6-tk-state ${stCls}">${esc(stLbl)}</span>
      <span class="small muted">下次执行：<b class="v6-tk-mono" style="color:#0f172a">${esc(t.next || (t.enabled ? "待计算" : "未开启"))}</b></span>
      <span class="small muted">${esc(t.window || "")}</span>
    `;

    const runs = Array.isArray(logPayload.runs) ? logPayload.runs : [];
    const tradeLogs = Array.isArray(logPayload.trade_logs) ? logPayload.trade_logs : [];
    const hasTradeTab = t.key === "conditions" || t.key === "strategy";

    const tabsHtml = hasTradeTab
      ? `<div class="v6-tk-modal-tabs">
          <button type="button" class="${activeLogTab === "runs" ? "active" : ""}" data-tk-ltab="runs">逐轮巡检日志 (${runs.length})</button>
          <button type="button" class="${activeLogTab === "trades" ? "active" : ""}" data-tk-ltab="trades">模拟成交与风控明细 (${tradeLogs.length})</button>
        </div>`
      : "";

    let contentHtml = "";
    if (hasTradeTab && activeLogTab === "trades") {
      contentHtml = tradeLogs.length
        ? `<div class="v6-tk-tbl-wrap"><table class="v6-tk-subtbl">
            <thead><tr><th style="width:140px">时间</th><th style="width:86px">事件</th><th style="width:130px">标的</th><th>详情</th></tr></thead>
            <tbody>${tradeLogs
              .map(
                (lg) => `
              <tr>
                <td class="v6-tk-mono">${esc(lg.created_at || "")}</td>
                <td><span class="v6-tk-ev ${_eventCls(lg.event)}">${esc(lg.event || "")}</span></td>
                <td><b>${esc(lg.name || lg.code || "—")}</b>${lg.code ? `<small class="v6-tk-code">${esc(lg.code)}</small>` : ""}</td>
                <td>${esc(lg.detail || "")}</td>
              </tr>`
              )
              .join("")}</tbody>
          </table></div>`
        : `<div class="small muted" style="padding:20px;text-align:center">暂无模拟盘成交或风控明细。</div>`;
    } else {
      contentHtml = runs.length
        ? `<div class="v6-tk-run-list">${runs.map((r, i) => _renderRunCard(r, i, t.key)).join("")}</div>`
        : `<div class="small muted" style="padding:20px;text-align:center">该任务尚未产生执行日志（到达运行窗口或点击「立即执行」后生成）。</div>`;
    }

    bodyEl.innerHTML = `
      ${t.what ? `<div class="v6-tk-desc">${esc(t.what)}</div>` : ""}
      ${tabsHtml}
      ${contentHtml}
    `;

    bodyEl.querySelectorAll("[data-tk-ltab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeLogTab = btn.dataset.tkLtab;
        renderLogModal();
      });
    });
    bodyEl.querySelectorAll("[data-tk-goto-pipe]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeLogModal();
        if (typeof switchTab === "function") switchTab("pipeline");
      });
    });
  }

  function closeLogModal() {
    const modal = document.getElementById("taskLogModal");
    if (modal) modal.classList.add("hidden");
    activeLogKey = "";
  }

  async function openLogs(key) {
    activeLogKey = String(key || "").trim();
    if (!activeLogKey) return;
    activeLogTab = "runs";
    logPayload = null;
    const modal = document.getElementById("taskLogModal");
    if (modal) modal.classList.remove("hidden");
    renderLogModal();
    try {
      const res = await apiGet("/api/tasks/logs?key=" + encodeURIComponent(activeLogKey));
      if (activeLogKey === key) {
        logPayload = res;
        renderLogModal();
      }
    } catch (err) {
      const bodyEl = document.getElementById("taskLogBody");
      if (bodyEl) bodyEl.innerHTML = `<div class="small" style="color:#dc2626;padding:18px">${esc("读取日志失败：" + (err?.message || err))}</div>`;
    }
  }

  async function triggerTask(key, btn) {
    if (btn) {
      btn.disabled = true;
      btn.textContent = "启动中…";
    }
    try {
      const res = await apiPost("/api/tasks/run", { key });
      if (typeof showToast === "function") {
        showToast(res?.message || (res?.ok ? "已触发任务" : "触发失败"), res?.ok ? "ok" : "error");
      }
      setTimeout(() => load(false), 1200);
    } catch (err) {
      if (typeof showToast === "function") showToast("触发失败：" + (err?.message || err), "error");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "立即执行";
      }
    }
  }

  function render() {
    const host = document.getElementById("tab-tasks");
    if (!host) return;
    const tasks = _allTasks(data);
    const modules = (data && data.modules) || [];
    const mkt = (data && data.market) || {};

    const totalCnt = tasks.length;
    const enabledCnt = tasks.filter((t) => t.enabled).length;
    const activeCnt = tasks.filter((t) => t.state === "running" || t.state === "waiting").length;
    const closedCnt = tasks.filter((t) => t.state === "closed").length;
    const failRecentCnt = tasks.filter((t) => {
      const r0 = (t.runs || [])[0];
      return r0 && r0.state === "failed";
    }).length;

    let latestTask = null;
    let latestRun = null;
    for (const t of tasks) {
      const r0 = (t.runs || [])[0];
      if (!r0 || !r0.at) continue;
      if (!latestRun || String(r0.at) > String(latestRun.at)) {
        latestRun = r0;
        latestTask = t;
      }
    }

    const kpiHtml = `
      <div class="v6-tk-kpis">
        <div class="v6-tk-kpi">
          <small>任务总数</small>
          <b>${totalCnt || "--"}</b>
          <span>已启用 ${enabledCnt} 项 · 6 大分类</span>
        </div>
        <div class="v6-tk-kpi">
          <small>运行状态</small>
          <b>${activeCnt} <em class="v6-tk-subnum">活跃</em></b>
          <span>休市待机 ${closedCnt} · 最近失败 <strong style="color:${failRecentCnt > 0 ? "#dc2626" : "#059669"}">${failRecentCnt}</strong></span>
        </div>
        <div class="v6-tk-kpi">
          <small>最近一次执行</small>
          <b class="v6-tk-kpi-txt">${latestTask ? esc(latestTask.title) : "--"}</b>
          <span>${latestRun ? `${esc(latestRun.at)} · ${(RUN_META[latestRun.state] || [latestRun.state])[0]}` : "等待首次运行"}</span>
        </div>
        <div class="v6-tk-kpi v6-tk-kpi-act">
          <div style="min-width:0">
            <small>当前交易时段</small>
            <b class="v6-tk-kpi-txt">${esc(mkt.phase_label || "—")}</b>
            <span>每 15 秒自动刷新</span>
          </div>
          <button type="button" class="bw-refresh" id="tkRefreshBtn">${loading ? "刷新中…" : "↻ 刷新"}</button>
        </div>
      </div>`;

    const modCounts = { all: totalCnt };
    for (const t of tasks) modCounts[t.module] = (modCounts[t.module] || 0) + 1;

    const filterHtml = `
      <div class="v6-tk-filters">
        <button type="button" class="v6-tk-pill ${activeModule === "all" ? "active" : ""}" data-tk-mod="all">全部 (${totalCnt})</button>
        ${modules
          .filter((m) => modCounts[m.key] > 0)
          .map(
            (m) => `<button type="button" class="v6-tk-pill ${activeModule === m.key ? "active" : ""}" data-tk-mod="${esc(m.key)}">${esc(m.label)} (${modCounts[m.key]})</button>`
          )
          .join("")}
      </div>`;

    const visibleModules = modules.filter((m) => (activeModule === "all" || m.key === activeModule) && tasks.some((t) => t.module === m.key));

    const groupsHtml = visibleModules.length
      ? visibleModules
          .map((m) => {
            const gTasks = tasks.filter((t) => t.module === m.key);
            return `
            <section class="v6-tk-group">
              <div class="v6-tk-group-head">
                <div>
                  <h3>${esc(m.label)}</h3>
                  <span class="small muted">${esc(m.desc || "")}</span>
                </div>
                <span class="bw-pill is-soft">${gTasks.length} 项任务</span>
              </div>
              <div class="v6-tk-tbl-wrap">
                <table class="v6-tk-tbl">
                  <thead>
                    <tr>
                      <th style="width:30%">任务与内容</th>
                      <th style="width:10%">状态</th>
                      <th style="width:27%">最近执行情况</th>
                      <th style="width:14%">下次执行时间</th>
                      <th style="width:6%" class="center">记录</th>
                      <th style="width:13%" class="act">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${gTasks
                      .map((t) => {
                        const [stLbl, stCls] = STATE_META[t.state] || [t.state || "—", "is-closed"];
                        const runs = Array.isArray(t.runs) ? t.runs : [];
                        const r0 = runs[0] || null;
                        const [rLbl, rCls] = r0 ? RUN_META[r0.state] || [r0.state, "is-partial"] : ["未运行", "is-none"];
                        const dur = r0 ? _fmtDuration(r0.duration) : "";
                        const freq = _fmtInterval(t);
                        return `
                        <tr>
                          <td>
                            <div class="v6-tk-name"><b>${esc(t.title || t.key)}</b>${freq ? `<span class="v6-tk-freq">${esc(freq)}</span>` : ""}</div>
                            <div class="v6-tk-what">${esc(t.what || "")}</div>
                            <div class="v6-tk-win">${esc(t.window || "")}</div>
                          </td>
                          <td><span class="v6-tk-state ${stCls}">${esc(stLbl)}</span></td>
                          <td>
                            ${
                              r0
                                ? `<div class="v6-tk-last-top">
                                    <span class="v6-tk-rbadge ${rCls}">${esc(rLbl)}</span>
                                    <span class="v6-tk-mono small">${esc(r0.at || "")}</span>
                                    ${dur ? `<span class="v6-tk-dur">${esc(dur)}</span>` : ""}
                                  </div>
                                  <div class="v6-tk-last-note" title="${esc(r0.note || "")}">${esc(r0.note || "无摘要")}</div>`
                                : `<span class="small muted">尚未产生执行记录</span>`
                            }
                          </td>
                          <td><span class="v6-tk-mono v6-tk-next">${esc(t.next || (t.enabled ? "待计算" : "未开启"))}</span></td>
                          <td class="center"><span class="v6-tk-cnt">${runs.length} 条</span></td>
                          <td class="act">
                            <div class="v6-tk-acts">
                              <button type="button" class="v6-tk-log-btn" data-tk-logs="${esc(t.key)}">执行日志</button>
                              <button type="button" class="v6-tk-run-btn" data-tk-run="${esc(t.key)}">执行</button>
                            </div>
                          </td>
                        </tr>`;
                      })
                      .join("")}
                  </tbody>
                </table>
              </div>
            </section>`;
          })
          .join("")
      : `<div class="v5-panel muted small">${loading ? "正在加载全系统定时任务状态…" : "暂无可显示的任务。"}</div>`;

    host.innerHTML = `<div class="v6-tasks">${kpiHtml}${filterHtml}${groupsHtml}</div>`;

    document.getElementById("tkRefreshBtn")?.addEventListener("click", () => load(true));
    host.querySelectorAll("[data-tk-mod]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeModule = btn.dataset.tkMod;
        render();
      });
    });
    host.querySelectorAll("[data-tk-logs]").forEach((btn) => {
      btn.addEventListener("click", () => openLogs(btn.dataset.tkLogs));
    });
    host.querySelectorAll("[data-tk-run]").forEach((btn) => {
      btn.addEventListener("click", () => triggerTask(btn.dataset.tkRun, btn));
    });
  }

  function startPoll() {
    stopPoll();
    pollTimer = setInterval(() => {
      if (typeof state !== "undefined" && state.activeTab === "tasks") {
        load(false, true);
      } else {
        stopPoll();
      }
    }, 15000);
  }

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function load(_force = false, silent = false) {
    if (!silent) {
      loading = true;
      render();
    }
    try {
      const res = await apiGet("/api/schedules");
      if (res && res.ok !== false) data = res;
    } catch {}
    loading = false;
    render();
    startPoll();
  }

  function bindModalEvents() {
    const modal = document.getElementById("taskLogModal");
    if (!modal) return;
    modal.querySelectorAll("[data-close-tasklog]").forEach((el) => {
      el.addEventListener("click", closeLogModal);
    });
    document.getElementById("btnRefreshTaskLog")?.addEventListener("click", () => {
      if (activeLogKey) openLogs(activeLogKey);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !modal.classList.contains("hidden")) closeLogModal();
    });
  }

  document.addEventListener("pilot-ready", bindModalEvents);
  window.tasksCenter = { load, stopPoll, openLogs };
})();
