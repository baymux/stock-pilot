/* Stock Pilot - 智能选股 4 步流水线 + 模拟盘全功能看板 + 定时配置 */
(function () {
  "use strict";

  const SESSION_JOB_KEY = "sp_smart_pick_job_id";

  const st = {
    view: "list",     // list (默认选股列表) | detail (四步智能选股子页面)
    tradingTab: "sim", // sim (模拟盘) | real (实盘)
    realSub: "positions", // positions | picks | logs
    stepView: 4,      // 1 | 2 | 3 | 4
    paperSub: "watch", // watch | positions | deliveries | actions
    s1Filter: "all",  // all | buy | sell
    s1TypeFilter: "all",
    s1ViewMode: "grouped", // grouped | detail
    delSideFilter: "",
    actTypeFilter: "",
    config: null,
    timerStatus: null,
    activeRun: null,
    runs: [],
    paperDash: null,
    watchView: null,
    realDash: null,
    realLogs: [],
    analytics: null,
    deliveries: [],
    actions: [],
    runningJobId: "",
    jobProgress: 0,
    jobMessage: "",
    jobStartedAt: "",
    pollTimer: null,
    watchRefreshTimer: null,
    watchCountdownTimer: null,
    watchClockOffsetMs: 0,
    watchRefreshing: false,
    initialized: false,
    tradingInitialized: false,
    modalMode: "", // "" | "buy" | "sell" | "risk" | "cond" | "real_account" | "real_buy" | "real_trade" | "real_stop"
    modalSellPos: null,
    modalRiskPos: null,
    modalCondItem: null,
    modalRealPos: null,
    modalRealAction: "SELL",
    modalRealPrefill: null,
  };

  function setSavedJobId(jobId) {
    try {
      if (jobId) sessionStorage.setItem(SESSION_JOB_KEY, jobId);
      else sessionStorage.removeItem(SESSION_JOB_KEY);
    } catch (_) {}
  }

  function getSavedJobId() {
    try {
      return sessionStorage.getItem(SESSION_JOB_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtNum(v, d = 2) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "--";
  }

  function fmtPct(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  }

  function pctCls(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "sp-pick-up" : "sp-pick-down";
  }

  function toast(msg, isErr) {
    if (typeof window.showToast === "function") {
      window.showToast(msg, isErr ? "error" : "info");
    }
  }

  async function reqGet(url) {
    if (typeof window.apiGet === "function") return await window.apiGet(url);
    const r = await fetch(url);
    return await r.json();
  }

  async function reqPost(url, body) {
    if (typeof window.apiPost === "function") return await window.apiPost(url, body || {});
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return await r.json();
  }

  async function reqDel(url) {
    const r = await fetch(url, { method: "DELETE" });
    return await r.json();
  }

  function renderMd(md) {
    const raw = String(md || "").replace(/\r\n/g, "\n");
    if (!raw.trim()) return "";

    const fmtInline = (s) => {
      let t = esc(s);
      t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
      t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      t = t.replace(/(^|[^\*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
      return t;
    };

    const splitTableRow = (ln) => ln.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
    const isTableSep = (ln) => /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(ln.trim());

    const lines = raw.split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) { i += 1; continue; }

      // Horizontal rule
      if (/^([-*_]){3,}$/.test(trimmed)) {
        out.push("<hr />");
        i += 1;
        continue;
      }

      // Headings
      const hm = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hm) {
        const lvl = hm[1].length;
        out.push(`<h${lvl} class="sp-md-h${lvl}">${fmtInline(hm[2])}</h${lvl}>`);
        i += 1;
        continue;
      }

      // GFM Pipe table
      if (trimmed.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const headers = splitTableRow(trimmed);
        const aligns = splitTableRow(lines[i + 1]).map((sep) => {
          if (sep.startsWith(":") && sep.endsWith(":")) return "center";
          if (sep.endsWith(":")) return "right";
          return "left";
        });
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim().includes("|") && !lines[i].trim().startsWith("#")) {
          bodyRows.push(splitTableRow(lines[i]));
          i += 1;
        }
        const thHtml = headers.map((h, idx) => `<th style="text-align:${aligns[idx] || "left"}">${fmtInline(h)}</th>`).join("");
        const tbHtml = bodyRows.map((cells) => `<tr>${headers.map((_, idx) => `<td style="text-align:${aligns[idx] || "left"}">${fmtInline(cells[idx] || "")}</td>`).join("")}</tr>`).join("");
        out.push(`<div class="sp-pick-md-table-wrap"><table class="sp-pick-md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`);
        continue;
      }

      // Blockquote (multi-line)
      if (trimmed.startsWith(">")) {
        const qLines = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          qLines.push(lines[i].trim().replace(/^>\s?/, ""));
          i += 1;
        }
        const inner = qLines.filter((x) => x.length > 0).map((x) => `<p>${fmtInline(x)}</p>`).join("");
        out.push(`<blockquote>${inner}</blockquote>`);
        continue;
      }

      // Unordered list
      if (/^[-*•]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
          items.push(`<li>${fmtInline(lines[i].trim().replace(/^[-*•]\s+/, ""))}</li>`);
          i += 1;
        }
        out.push(`<ul>${items.join("")}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\d+[.)、]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\d+[.)、]\s+/.test(lines[i].trim())) {
          items.push(`<li>${fmtInline(lines[i].trim().replace(/^\d+[.)、]\s+/, ""))}</li>`);
          i += 1;
        }
        out.push(`<ol>${items.join("")}</ol>`);
        continue;
      }

      // Paragraph (coalesce consecutive plain lines)
      const pLines = [];
      while (i < lines.length) {
        const cur = lines[i].trim();
        if (!cur || /^([-*_]){3,}$/.test(cur) || /^#{1,4}\s+/.test(cur) || cur.startsWith(">") || /^[-*•]\s+/.test(cur) || /^\d+[.)、]\s+/.test(cur)) break;
        if (cur.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) break;
        pLines.push(fmtInline(cur));
        i += 1;
      }
      out.push(`<p>${pLines.join("<br />")}</p>`);
    }

    return out.join("");
  }

  function openSettings() {
    if (typeof window.openConfigCenter === "function") {
      window.openConfigCenter("smartpick");
      return;
    }
    document.getElementById("btnConfigCenter")?.click();
    setTimeout(() => {
      document.querySelector('#cfgSubtabs .cfg-subtab[data-ctab="smartpick"]')?.click();
    }, 100);
  }

  function isSmartPickTabActive() {
    const el = document.getElementById("tab-smartpick");
    return !!(el && el.classList.contains("active"));
  }

  function isTradingTabActive() {
    const el = document.getElementById("tab-trading");
    return !!(el && el.classList.contains("active"));
  }

  function isTradingSimActive() {
    return isTradingTabActive() && st.tradingTab === "sim";
  }

  function jumpToChart(code) {
    if (!code) return;
    if (typeof window.state === "object" && window.state) window.state.currentCode = code;
    else if (typeof state === "object" && state) state.currentCode = code;
    if (typeof window.switchTab === "function") window.switchTab("desk", "watch");
    setTimeout(() => {
      if (typeof window.loadDesk === "function") window.loadDesk(false, code);
    }, 120);
  }

  async function fetchConfig() {
    try {
      const res = await reqGet("/api/smart-pick/config");
      if (res && res.ok) {
        st.config = res.config;
        st.timerStatus = res.timer_status || null;
      }
    } catch (_) {}
  }

  async function fetchRuns() {
    try {
      const res = await reqGet("/api/smart-pick/runs?limit=30");
      if (res && res.ok) {
        st.runs = res.items || [];
        const aj = res.active_job;
        if (aj && aj.status === "running" && aj.job_id) {
          st.runningJobId = aj.job_id;
          st.jobProgress = Number(aj.progress || 5);
          st.jobMessage = aj.message || "执行中…";
          st.jobStartedAt = aj.started_at || "";
          setSavedJobId(aj.job_id);
          if (!st.pollTimer) pollJob();
        }
      }
    } catch (_) {}
  }

  async function fetchRunDetail(runId) {
    if (!runId) return;
    try {
      const res = await reqGet(`/api/smart-pick/runs/${encodeURIComponent(runId)}`);
      if (res && res.ok && res.run) {
        st.activeRun = res.run;
      }
    } catch (_) {}
  }

  function stopWatchAutoRefresh() {
    if (st.watchRefreshTimer) {
      clearInterval(st.watchRefreshTimer);
      st.watchRefreshTimer = null;
    }
    if (st.watchCountdownTimer) {
      clearInterval(st.watchCountdownTimer);
      st.watchCountdownTimer = null;
    }
  }

  function formatWatchCountdownText() {
    const wv = st.watchView || {};
    const sess = wv.session || {};
    if (!sess.in_trading_session) return "休市暂停";
    const intervalSec = Math.max(10, Number(wv.watch_interval_sec || 30));
    const ws = wv.watch_state || {};
    if (!ws.last_tick_at) return `每 ${intervalSec}s 巡检`;
    const lastMs = Date.parse(String(ws.last_tick_at).replace(" ", "T") + "+08:00");
    if (!Number.isFinite(lastMs)) return `每 ${intervalSec}s 巡检`;
    const nowMs = Date.now() + (st.watchClockOffsetMs || 0);
    const elapsedSec = Math.max(0, Math.floor((nowMs - lastMs) / 1000));
    const rem = intervalSec - (elapsedSec % intervalSec);
    if (st.watchRefreshing || elapsedSec >= intervalSec && (elapsedSec - intervalSec) <= 3) {
      return "检测中…";
    }
    return `下次检测 ${rem}s`;
  }

  function updateWatchCountdownEl() {
    const el = document.getElementById("spWatchCountdown");
    if (!el) return;
    el.textContent = formatWatchCountdownText();
    const wv = st.watchView || {};
    const sess = wv.session || {};
    if (!sess.in_trading_session || st.watchRefreshing) return;
    const intervalSec = Math.max(10, Number(wv.watch_interval_sec || 30));
    const ws = wv.watch_state || {};
    const lastMs = ws.last_tick_at ? Date.parse(String(ws.last_tick_at).replace(" ", "T") + "+08:00") : NaN;
    if (!Number.isFinite(lastMs)) return;
    const nowMs = Date.now() + (st.watchClockOffsetMs || 0);
    const elapsedSec = Math.floor((nowMs - lastMs) / 1000);
    // 刚越过一个周期时静默拉取最新状态，避免长时间停留在旧时间戳
    if (elapsedSec >= intervalSec + 1 && elapsedSec % 5 === 1) {
      st.watchRefreshing = true;
      fetchPaperData(false).finally(() => {
        st.watchRefreshing = false;
        renderTradingMain();
      });
    }
  }

  function syncWatchAutoRefresh() {
    const sess = st.watchView && st.watchView.session;
    const isSimActive = isTradingSimActive();
    if (isSimActive && sess && sess.in_trading_session) {
      if (!st.watchRefreshTimer) {
        st.watchRefreshTimer = setInterval(async () => {
          if (!isTradingSimActive() || st.modalMode) {
            stopWatchAutoRefresh();
            return;
          }
          await fetchPaperData(false);
          renderTradingMain();
        }, 15000);
      }
      if (!st.watchCountdownTimer) {
        st.watchCountdownTimer = setInterval(() => {
          if (!isTradingSimActive() || st.paperSub !== "watch" || st.modalMode) {
            if (st.watchCountdownTimer) {
              clearInterval(st.watchCountdownTimer);
              st.watchCountdownTimer = null;
            }
            return;
          }
          updateWatchCountdownEl();
        }, 1000);
      }
    } else {
      stopWatchAutoRefresh();
    }
  }

  async function fetchRealData(refreshQuotes) {
    try {
      const [dashRes, logRes] = await Promise.all([
        reqGet(`/api/real-trade/dashboard?refresh=${refreshQuotes ? "1" : "0"}`),
        reqGet(`/api/real-trade/logs?limit=200`),
      ]);
      if (dashRes && dashRes.ok) st.realDash = dashRes;
      if (logRes && logRes.ok) st.realLogs = logRes.items || [];
    } catch (_) {}
  }

  async function fetchPaperData(refreshQuotes) {
    try {
      const [wRes, delRes, actRes, anRes] = await Promise.all([
        reqGet(`/api/paper-sim/watch?refresh=${refreshQuotes ? 1 : 0}`),
        reqGet(`/api/paper-sim/deliveries?limit=200${st.delSideFilter ? "&side=" + encodeURIComponent(st.delSideFilter) : ""}`),
        reqGet(`/api/paper-sim/actions?limit=200${st.actTypeFilter ? "&action_type=" + encodeURIComponent(st.actTypeFilter) : ""}`),
        reqGet("/api/paper-sim/analytics"),
      ]);
      if (wRes && wRes.ok) {
        if (wRes.session && wRes.session.market_time) {
          const srvMs = Date.parse(String(wRes.session.market_time).replace(" ", "T") + "+08:00");
          if (Number.isFinite(srvMs)) st.watchClockOffsetMs = srvMs - Date.now();
        }
        st.watchView = wRes;
        st.paperDash = { ok: true, account: wRes.account, positions: wRes.positions, session: wRes.session };
      }
      if (delRes && delRes.ok) st.deliveries = delRes.items || [];
      if (actRes && actRes.ok) st.actions = actRes.items || [];
      if (anRes && anRes.ok) st.analytics = anRes;
      syncWatchAutoRefresh();
    } catch (_) {}
  }

  async function activate(subtab) {
    if (subtab === "paper") {
      if (typeof window.switchTab === "function") return window.switchTab("trading", "sim");
    }
    if (subtab === "pipeline") {
      st.view = (st.activeRun || st.runningJobId) ? "detail" : "list";
    } else {
      st.view = "list";
    }
    const host = document.getElementById("tab-smartpick");
    if (!host) return;
    if (!st.initialized) {
      st.initialized = true;
      host.innerHTML = `<div class="sp-pick-loading">正在加载智能选股工作台…</div>`;
    }
    await Promise.all([fetchConfig(), fetchRuns(), fetchPaperData(false)]);

    if (!st.runningJobId) {
      const savedId = getSavedJobId();
      if (savedId) {
        try {
          const j = await reqGet(`/api/smart-pick/jobs/${encodeURIComponent(savedId)}`);
          if (j && j.ok) {
            if (j.status === "running") {
              st.runningJobId = j.job_id || savedId;
              st.jobProgress = Number(j.progress || 5);
              st.jobMessage = j.message || "执行中…";
              st.jobStartedAt = j.started_at || "";
              pollJob();
            } else if (j.status === "completed") {
              setSavedJobId("");
              if (j.run_id) await fetchRunDetail(j.run_id);
              toast("上次智能选股任务已完成！");
            } else if (j.status === "error" || j.status === "interrupted") {
              setSavedJobId("");
              toast(j.message || j.error || "上次选股任务已中断", true);
            } else {
              setSavedJobId("");
            }
          } else {
            setSavedJobId("");
          }
        } catch (_) {
          setSavedJobId("");
        }
      }
    }

    if (!st.activeRun && !st.runningJobId && st.runs.length > 0) {
      await fetchRunDetail(st.runs[0].id);
    }
    if (st.runningJobId) {
      st.activeRun = null;
    }
    renderMain();
  }

  async function startPipelineRun() {
    if (st.runningJobId) {
      toast("智能选股流水线正在运行中，请稍候…");
      return;
    }
    try {
      const res = await reqPost("/api/smart-pick/run", {});
      if (!res || !res.ok) {
        toast((res && res.error) || "启动智能选股失败", true);
        return;
      }
      st.runningJobId = res.job_id;
      st.jobProgress = Number(res.progress || 5);
      st.jobMessage = res.message || "正在启动智能选股四步流水线…";
      st.jobStartedAt = res.started_at || "";
      setSavedJobId(res.job_id);
      if (res.already_running) {
        toast("检测到已有运行中的选股任务，已自动续接进度");
      }
      st.activeRun = null;
      st.view = "detail";
      st.stepView = 1;
      renderMain();
      pollJob();
    } catch (e) {
      toast("启动失败：" + e.message, true);
    }
  }

  function formatElapsed(startedAt) {
    if (!startedAt) return "";
    const parsed = Date.parse(String(startedAt).replace(" ", "T"));
    if (!Number.isFinite(parsed)) return "";
    const sec = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
    if (sec < 60) return `已运行 ${sec}s`;
    const mm = Math.floor(sec / 60);
    const ss = sec % 60;
    return `已运行 ${mm}m${String(ss).padStart(2, "0")}s`;
  }

  function formatBannerText() {
    const parts = [`${Number(st.jobProgress || 5)}%`, st.jobMessage || "正在启动智能选股四步流水线…"];
    const el = formatElapsed(st.jobStartedAt);
    if (el) parts.push(el);
    else if (st.jobStartedAt) parts.push(`启动于 ${String(st.jobStartedAt).slice(11, 19)}`);
    return parts.join(" · ");
  }

  function pollJob() {
    if (st.pollTimer) {
      clearTimeout(st.pollTimer);
      st.pollTimer = null;
    }
    if (!st.runningJobId) return;
    st.pollTimer = setTimeout(async () => {
      st.pollTimer = null;
      if (!st.runningJobId) return;
      try {
        const j = await reqGet(`/api/smart-pick/jobs/${encodeURIComponent(st.runningJobId)}`);
        if (!j || !j.ok) {
          st.runningJobId = "";
          setSavedJobId("");
          renderMain();
          return;
        }
        st.jobProgress = Number(j.progress || st.jobProgress || 5);
        st.jobMessage = j.message || "执行中…";
        st.jobStartedAt = j.started_at || st.jobStartedAt || "";

        const bar = document.getElementById("spJobProgBar");
        const txt = document.getElementById("spJobProgText");
        if (bar) bar.style.width = `${Math.max(4, st.jobProgress)}%`;
        if (txt) txt.textContent = formatBannerText();
        const lBar = document.getElementById("spLiveProgBar");
        const lTxt = document.getElementById("spLiveProgText");
        if (lBar) lBar.style.width = `${Math.max(4, st.jobProgress)}%`;
        if (lTxt) lTxt.textContent = formatBannerText();
        const histBadge = document.getElementById("spHistRunBadge");
        const histMsg = document.getElementById("spHistRunMsg");
        if (histBadge) histBadge.textContent = `执行中 ${st.jobProgress}%`;
        if (histMsg) histMsg.textContent = `${st.jobMessage}${formatElapsed(st.jobStartedAt) ? " · " + formatElapsed(st.jobStartedAt) : ""}`;
        if (st.view === "detail" && !st.activeRun) {
          const curStage = st.jobProgress >= 92 ? 4 : (st.jobProgress >= 66 ? 3 : (st.jobProgress >= 46 ? 2 : 1));
          const stageKey = document.querySelector(".sp-pick-live-panel")?.dataset?.stage;
          if (String(curStage) !== String(stageKey || "")) renderMain();
        }

        if (j.status === "completed") {
          const doneRunId = j.run_id;
          st.runningJobId = "";
          st.jobProgress = 100;
          setSavedJobId("");
          toast("智能选股四步流水线执行完成！");
          await Promise.all([fetchRuns(), fetchPaperData(false)]);
          if (doneRunId) await fetchRunDetail(doneRunId);
          st.view = "detail";
          st.stepView = 4;
          renderMain();
          return;
        }
        if (j.status === "error" || j.status === "interrupted") {
          st.runningJobId = "";
          setSavedJobId("");
          toast(j.message || ("智能选股执行出错：" + (j.error || "未知错误")), true);
          renderMain();
          return;
        }
      } catch (_) {}
      pollJob();
    }, 1000);
  }

  const DEFAULT_MANIFEST = [
    { key: "desk:overview", module: "行情总览", label: "行情总览", status: "pending", item_count: 0, digest: "指数 / 广度 / 两融 / ETF份额" },
    { key: "desk:watch", module: "行情总览", label: "我的自选", status: "pending", item_count: 0, digest: "自选实时涨跌与备注" },
    { key: "desk:boards", module: "行情总览", label: "涨停与板块", status: "pending", item_count: 0, digest: "涨停池分布与概念/行业排行" },
    { key: "desk:fundflow", module: "行情总览", label: "资金流向", status: "pending", item_count: 0, digest: "行业/概念主力净流入流出" },
    { key: "desk:lhb", module: "行情总览", label: "龙虎榜", status: "pending", item_count: 0, digest: "机构/游资净买与上榜原因" },
    { key: "desk:hot", module: "行情总览", label: "当前热门", status: "pending", item_count: 0, digest: "热股 / 热议话题 / 事件 / 催化日历" },
    { key: "desk:notices", module: "行情总览", label: "公司公告", status: "pending", item_count: 0, digest: "最新公告与候选股命中标注" },
    { key: "desk:policy", module: "行情总览", label: "政策新闻", status: "pending", item_count: 0, digest: "部委政策与行业传导标签" },
    { key: "boards", module: "短线连板", label: "短线连板情绪与梯队", status: "pending", item_count: 0, digest: "10日情绪曲线 / 昨日涨停溢价 / 连板梯队" },
    { key: "themes", module: "趋势题材", label: "趋势题材与龙头梯队", status: "pending", item_count: 0, digest: "主线题材热度 / 主力净额 / 核心龙头" },
  ];

  function renderMain() {
    const host = document.getElementById("tab-smartpick");
    if (!host) return;

    const timer = st.timerStatus || {};
    const cfg = st.config || {};
    const cap = cfg.capital || {};
    const acc = (st.paperDash && st.paperDash.account) || {};
    const timerChip = timer.enabled
      ? `<span class="sp-pick-chip is-on">⏱ 定时已开启 · 下次 ${esc(timer.next_run_hint || "--")}</span>`
      : `<span class="sp-pick-chip">⏱ 定时未开启</span>`;

    host.innerHTML = `
      <div class="sp-pick-wrap">
        <div class="sp-pick-topbar">
          <div class="sp-pick-tabs" role="tablist">
            <button type="button" class="sp-pick-tab ${st.view === "list" ? "active" : ""}" data-sp-view="list">选股记录列表 <small>${st.runs.length}</small></button>
            <button type="button" class="sp-pick-tab ${st.view === "detail" ? "active" : ""}" data-sp-view="detail">四步流程详情</button>
          </div>
          <div class="sp-pick-actions">
            ${timerChip}
            <button type="button" class="btn btn-secondary btn-sm" data-sp-goto-trading="sim">模拟盘看板 →</button>
            <button type="button" class="btn btn-secondary btn-sm" id="spBtnSettings">⚙ 资金与策略设置</button>
            <button type="button" class="btn btn-primary btn-sm" id="spBtnRun" ${st.runningJobId ? "disabled" : ""}>${st.runningJobId ? "执行中…" : "▶ 四步智能选股"}</button>
          </div>
        </div>
        ${st.runningJobId ? `
          <div class="sp-pick-job-banner">
            <div class="sp-pick-job-track"><div id="spJobProgBar" class="sp-pick-job-fill" style="width:${Math.max(4, Number(st.jobProgress || 5))}%"></div></div>
            <div id="spJobProgText" class="small muted">${esc(formatBannerText())}</div>
          </div>
        ` : ""}
        <div class="sp-pick-cap-strip">
          <span>实盘资金：<b>¥${fmtNum(cap.real_capital || 100000, 0)}</b>（单票上限 ${cap.real_max_single_pct || 20}% · 最多 ${cap.real_max_positions || 5} 只） <button type="button" class="sp-pick-link" data-sp-goto-trading="real">进入实盘 →</button></span>
          <span>模拟盘总资产：<b>¥${fmtNum(acc.total_equity || cap.sim_capital || 100000, 2)}</b>（可用 ¥${fmtNum(acc.cash || cap.sim_capital || 100000, 2)} · 持仓 ${acc.position_count || 0} 只 · ${cap.sim_auto_trade !== false ? "已开自动买卖" : "手动模式"}） <button type="button" class="sp-pick-link" data-sp-goto-trading="sim">进入模拟盘 →</button></span>
        </div>
        <div id="spViewBody">
          ${st.view === "detail" ? renderDetailView() : renderListView()}
        </div>
      </div>
    `;

    bindMainEvents(host);
  }

  async function activateTrading(subtab) {
    st.tradingTab = subtab === "real" ? "real" : "sim";
    const host = document.getElementById("tab-trading");
    if (!host) return;
    if (!st.tradingInitialized) {
      st.tradingInitialized = true;
      host.innerHTML = `<div class="sp-pick-loading">正在加载实盘与模拟盘工作台…</div>`;
    }
    await Promise.all([fetchConfig(), fetchPaperData(false), fetchRealData(false)]);
    syncWatchAutoRefresh();
    renderTradingMain();
  }

  function renderTradingMain() {
    const host = document.getElementById("tab-trading");
    if (!host) return;
    const cfg = st.config || {};
    const cap = cfg.capital || {};
    const simAcc = (st.paperDash && st.paperDash.account) || {};
    const realAcc = (st.realDash && st.realDash.account) || {};
    host.innerHTML = `
      <div class="sp-pick-wrap">
        <div class="sp-pick-topbar">
          <div class="sp-pick-tabs" role="tablist">
            <button type="button" class="sp-pick-tab ${st.tradingTab === "sim" ? "active" : ""}" data-tr-tab="sim">🤖 模拟盘 <small>${simAcc.position_count || 0}</small></button>
            <button type="button" class="sp-pick-tab ${st.tradingTab === "real" ? "active" : ""}" data-tr-tab="real">💼 实盘 <small>${realAcc.holding_count || 0}</small></button>
          </div>
          <div class="sp-pick-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-tr-goto-sp="1">← 去智能选股</button>
            <button type="button" class="btn btn-secondary btn-sm" id="trBtnSettings">⚙ 资金与风控设置</button>
          </div>
        </div>
        <div class="sp-pick-cap-strip">
          <span>模拟盘总资产：<b>¥${fmtNum(simAcc.total_equity || cap.sim_capital || 100000, 2)}</b>（可用 ¥${fmtNum(simAcc.cash || 0, 2)} · 持仓 ${simAcc.position_count || 0} 只 · ${cap.sim_auto_trade !== false ? "已开自动买卖" : "手动模式"}）</span>
          <span>实盘总资产：<b>¥${fmtNum(realAcc.total_equity || 0, 2)}</b>（可用 ¥${fmtNum(realAcc.cash || 0, 2)} · 持仓 ${realAcc.holding_count || 0} 只 · 选股预算 ¥${fmtNum(cap.real_capital || 100000, 0)}）</span>
        </div>
        <div id="trViewBody">
          ${st.tradingTab === "real" ? renderRealView() : renderPaperView()}
        </div>
      </div>
      ${renderTradeModal()}
    `;
    bindTradingEvents(host);
  }

  function renderRealView() {
    const dash = st.realDash || { account: {}, holdings: [], latest_real_picks: [], latest_run_meta: {} };
    const acc = dash.account || {};
    const holdings = dash.holdings || [];
    const picks = dash.latest_real_picks || [];
    const meta = dash.latest_run_meta || {};
    const validDays = dash.suggested_valid_days || 5;

    const kpis = `
      <div class="sp-pick-kpi-row cols-6">
        <div class="sp-pick-kpi"><span>实盘总资产</span><b>¥${fmtNum(acc.total_equity || 0, 2)}</b><small>累计入金 ¥${fmtNum(acc.deposited_capital || 0, 0)}</small></div>
        <div class="sp-pick-kpi"><span>可用现金</span><b>¥${fmtNum(acc.cash || 0, 2)}</b><small>现金占比 ${fmtNum(acc.cash_weight_pct != null ? acc.cash_weight_pct : 100, 1)}%</small></div>
        <div class="sp-pick-kpi"><span>持仓市值</span><b>¥${fmtNum(acc.market_value || 0, 2)}</b><small>总仓位 ${fmtNum(acc.position_ratio_pct || 0, 1)}% · ${acc.holding_count || 0} 只</small></div>
        <div class="sp-pick-kpi"><span>总盈亏</span><b class="${pctCls(acc.total_pnl)}">${(acc.total_pnl || 0) >= 0 ? "+" : ""}¥${fmtNum(acc.total_pnl || 0, 2)}</b><small class="${pctCls(acc.total_pnl_pct)}">${fmtPct(acc.total_pnl_pct || 0)}</small></div>
        <div class="sp-pick-kpi"><span>已实现盈亏</span><b class="${pctCls(acc.realized_pnl)}">${(acc.realized_pnl || 0) >= 0 ? "+" : ""}¥${fmtNum(acc.realized_pnl || 0, 2)}</b><small>手续费 ¥${fmtNum(acc.total_fees || 0, 2)}</small></div>
        <div class="sp-pick-kpi"><span>最新选股方案</span><b>${picks.length} 只</b><small>选股预算 ¥${fmtNum(acc.config_real_capital || 0, 0)}</small></div>
      </div>
    `;

    const cashPct = Math.max(0, Number(acc.cash_weight_pct != null ? acc.cash_weight_pct : 100));
    const allocSegs = holdings.map((h, i) => {
      const col = ALLOC_COLORS[i % ALLOC_COLORS.length];
      return `<div class="sp-pick-alloc-seg" style="width:${Math.max(0, Number(h.position_weight_pct || 0)).toFixed(2)}%;background:${col}" title="${esc(h.name)} (${esc(h.code)})：${fmtNum(h.position_weight_pct, 2)}%"></div>`;
    }).join("") + `<div class="sp-pick-alloc-seg cash" style="width:${cashPct.toFixed(2)}%" title="可用现金：${fmtNum(cashPct, 1)}%"></div>`;
    const allocLegend = holdings.map((h, i) => {
      const col = ALLOC_COLORS[i % ALLOC_COLORS.length];
      return `<span class="sp-pick-alloc-leg"><i style="background:${col}"></i>${esc(h.name)} <b>${fmtNum(h.position_weight_pct, 1)}%</b></span>`;
    }).join("") + `<span class="sp-pick-alloc-leg"><i style="background:#cbd5e1"></i>可用现金 <b>${fmtNum(cashPct, 1)}%</b></span>`;

    const allocCard = `
      <div class="sp-pick-alloc-card">
        <div class="sp-pick-alloc-head"><span>实盘仓位占比分布</span><span class="small muted">持仓合计 ${fmtNum(acc.position_ratio_pct || 0, 1)}% · 现金 ${fmtNum(cashPct, 1)}% · 跨节假日建议条件单有效期 <b>${validDays} 自然日</b></span></div>
        <div class="sp-pick-alloc-strip">${allocSegs}</div>
        <div class="sp-pick-alloc-legend">${allocLegend}</div>
      </div>
    `;

    const toolbar = `
      <div class="sp-pick-paper-bar">
        <div class="btn-group">
          <button type="button" class="chip ${st.realSub === "positions" ? "active" : ""}" data-real-sub="positions">实盘持仓与风控 (${holdings.length})</button>
          <button type="button" class="chip ${st.realSub === "picks" ? "active" : ""}" data-real-sub="picks">最新选股实盘方案 (${picks.length})</button>
          <button type="button" class="chip ${st.realSub === "logs" ? "active" : ""}" data-real-sub="logs">实盘交易流水 (${acc.journal_count || st.realLogs.length})</button>
        </div>
        <div class="sp-pick-paper-acts">
          <button type="button" class="btn btn-secondary btn-xs" id="spRealRefresh">↻ 刷新行情</button>
          <button type="button" class="btn btn-secondary btn-xs" id="spRealAdjust">💰 资金调整</button>
          <button type="button" class="btn btn-primary btn-xs" id="spRealOpenBuy">＋ 登记买入</button>
        </div>
      </div>
    `;

    let inner = "";
    if (st.realSub === "positions") {
      const hRows = holdings.map((h) => {
        const co = h.cond_order || {};
        const d = h.is_etf ? 3 : 2;
        return `
          <tr>
            <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(h.code)}"><b>${esc(h.name)}</b> <span class="muted">${esc(h.code)}</span></button><div class="small muted">${esc(h.risk_profile || "")}${h.breakeven_active ? ` · <b class="sp-pick-up">建议上移保本</b>` : ""}</div></td>
            <td class="num"><b>${h.qty}</b> 股<div class="small muted">${esc(h.bought_date || "")}</div></td>
            <td class="num">¥${fmtNum(h.avg_cost, d)}<div class="small muted">现价 ¥${fmtNum(h.last_price, d)}</div></td>
            <td>${renderWeightBar(h.position_weight_pct, "std")}<div class="small muted">市值 ¥${fmtNum(h.market_value, 2)}</div></td>
            <td class="num"><b class="${pctCls(h.unrealized_pnl)}">${h.unrealized_pnl >= 0 ? "+" : ""}¥${fmtNum(h.unrealized_pnl, 2)}</b><div class="small ${pctCls(h.unrealized_pnl_pct)}">${fmtPct(h.unrealized_pnl_pct)}</div></td>
            <td class="num small"><span class="sp-pick-down">止损 ¥${fmtNum(co.stop_loss_price, d)}</span><div class="muted">止盈 ¥${fmtNum(co.take_profit_price, d)} · 回撤 ${fmtNum(co.pullback_pct, 1)}%</div></td>
            <td class="nowrap">
              <button type="button" class="btn btn-secondary btn-xs" data-sp-cond-real="${h.id}">条件单</button>
              <button type="button" class="btn btn-ghost btn-xs" data-real-act="ADD" data-real-id="${h.id}">加</button>
              <button type="button" class="btn btn-ghost btn-xs" data-real-act="TRIM" data-real-id="${h.id}">减</button>
              <button type="button" class="btn btn-ghost btn-xs" data-real-act="SELL" data-real-id="${h.id}">清</button>
              <button type="button" class="btn btn-ghost btn-xs" data-real-stop="${h.id}">止损</button>
              <button type="button" class="btn btn-ghost btn-xs" data-real-del="${h.id}">删</button>
            </td>
          </tr>
        `;
      }).join("");
      inner = `
        <div class="sp-pick-note is-ok">💡 <b>配合同花顺条件单使用</b>：点击每行「条件单」即可看到按 14 日 ATR 自动算出的 <b>止盈止损价、回落卖出基准价与回撤%、浮盈保本价</b> 及建议有效期（当前推荐 <b>${validDays} 自然日</b>），可直接照填到同花顺委托端「条件单」。</div>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table">
          <thead><tr><th>标的 / ATR 画像</th><th>持仓</th><th>成本 / 现价</th><th>仓位占比 / 市值</th><th>浮动盈亏</th><th>条件单参考价</th><th>操作</th></tr></thead>
          <tbody>${hRows || `<tr><td colspan="7" class="sp-pick-empty">当前实盘账本暂无持仓。可在券商成交后点击「＋ 登记买入」，或切换到「最新选股实盘方案」查看条件单参考参数并一键记入买入。</td></tr>`}</tbody>
        </table></div>
      `;
    } else if (st.realSub === "picks") {
      const pRows = picks.map((p, idx) => {
        const d = p.is_etf ? 3 : 2;
        const co = p.cond_order || {};
        return `
          <tr>
            <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(p.code)}"><b>${esc(p.name)}</b> <span class="muted">${esc(p.code)}</span></button><div class="small muted">${esc(co.risk_profile || "")}</div></td>
            <td class="num">¥${fmtNum(p.price, d)}<div class="small ${pctCls(p.pct_1d)}">${fmtPct(p.pct_1d)}</div></td>
            <td>${renderWeightBar(p.weight_pct, "std")}<div class="small muted">${p.suggested_shares} 股 · ¥${fmtNum(p.estimated_cost, 0)}</div></td>
            <td class="num"><b>${fmtNum(p.final_score, 1)}</b> 分</td>
            <td class="small muted">${esc(p.sizing_reason || "")}</td>
            <td class="nowrap">
              <button type="button" class="btn btn-secondary btn-xs" data-sp-cond-pick="${idx}">条件单</button>
              <button type="button" class="btn btn-primary btn-xs" data-real-pick-buy="${idx}">＋ 记入买入</button>
            </td>
          </tr>
        `;
      }).join("");
      inner = `
        <div class="sp-pick-note is-ok">来源批次：${meta.id ? `<b>${esc(meta.created_at || "")}</b>（<code>${esc(meta.id)}</code> · ${esc(meta.market_stance || "")} · 预算 ¥${fmtNum(meta.real_capital || 0, 0)}）` : "暂无智能选股批次"} · 点击「条件单」可复制同花顺股价买入 / 反弹买入 / 止盈止损参数。</div>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>标的 / ATR画像</th><th>选出价 / 涨跌</th><th>动态仓位 / 建议股数</th><th>评分</th><th>配仓依据</th><th>操作</th></tr></thead>
          <tbody>${pRows || `<tr><td colspan="6" class="sp-pick-empty">最新选股批次暂无实盘推荐标的。</td></tr>`}</tbody>
        </table></div>
      `;
    } else {
      const lRows = (st.realLogs || []).map((l) => `
        <tr>
          <td class="nowrap small">${esc(l.created_at || "")}</td>
          <td><b>${esc(l.name || l.code)}</b> <span class="muted">${esc(l.code)}</span></td>
          <td><span class="sp-pick-tag ${l.action === "SELL" || l.action === "TRIM" ? "is-warn" : "is-ok"}">${esc(l.action)}</span></td>
          <td class="num">${l.qty} 股</td>
          <td class="num">¥${fmtNum(l.price, 3)}</td>
          <td class="num small muted">¥${fmtNum(l.fee || 0, 2)}</td>
          <td class="num ${pctCls(l.net_pnl)}">${l.net_pnl != null ? `${l.net_pnl >= 0 ? "+" : ""}¥${fmtNum(l.net_pnl, 2)}` : "--"}</td>
          <td class="small muted">${esc(l.reason || "")}</td>
        </tr>
      `).join("");
      inner = `<div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
        <thead><tr><th>时间</th><th>标的</th><th>动作</th><th>股数</th><th>价格</th><th>手续费</th><th>净盈亏</th><th>备注</th></tr></thead>
        <tbody>${lRows || `<tr><td colspan="8" class="sp-pick-empty">暂无实盘交易流水。</td></tr>`}</tbody>
      </table></div>`;
    }
    return `<div class="sp-pick-card">${kpis}${allocCard}${toolbar}${inner}</div>`;
  }

  function renderDetailView() {
    const run = st.activeRun;
    const s1 = (run && run.step1) || { summary: {}, records: [] };
    const s2 = (run && run.step2) || { summary: {}, candidates: [] };
    const s3 = (run && run.step3) || {};
    const s4 = (run && run.step4) || {};
    const simTrade = (run && run.sim_trade_result) || null;
    const manifest = (s3.context_manifest && s3.context_manifest.length) ? s3.context_manifest : DEFAULT_MANIFEST;
    const deepCnt = Number(s3.deep_analyzed_count || Object.keys(s3.deep_reports || {}).length || 0);

    const switchOpts = st.runs.map((r) => `<option value="${esc(r.id)}" ${run && run.id === r.id ? "selected" : ""}>${esc(r.created_at)} · ${esc(r.trigger_source === "manual" ? "手动" : r.trigger_source)} (${r.real_picks_count || 0}实/${r.sim_picks_count || 0}模)</option>`).join("");

    const subHeader = `
      <div class="sp-pick-subhead">
        <div class="sp-pick-subhead-left">
          <button type="button" class="btn btn-secondary btn-sm" id="spBackToList">← 返回选股列表</button>
          <div class="sp-pick-subhead-meta">
            ${run ? `<b>${esc(run.created_at)}</b> · 批次 <code>${esc(run.id)}</code> · ${esc(run.trigger_source === "manual" ? "手动执行" : run.trigger_source)} · ${esc(s1.summary.universe_label || "")} · 耗时 ${((run.summary && run.summary.elapsed_ms) || 0) / 1000}s` : `<b>四步智能选股子页面</b>`}
          </div>
        </div>
        ${st.runs.length > 1 ? `<select id="spDetailRunSwitch" class="sp-pick-select" title="快速切换历史选股批次">${switchOpts}</select>` : ""}
      </div>
    `;

    const stepperHtml = `
      <div class="sp-pick-stepper">
        <button type="button" class="sp-pick-step ${st.stepView === 1 ? "active" : ""}" data-sp-step="1">
          <span class="num">1</span>
          <div><b>全量策略扫描</b><small>${run ? `${s1.summary.total_strategies_run || 0} 策略 · 买${s1.summary.buy_records_count || 0}` : "量化+组合+AI"}</small></div>
        </button>
        <button type="button" class="sp-pick-step ${st.stepView === 2 ? "active" : ""}" data-sp-step="2">
          <span class="num">2</span>
          <div><b>买入信号交叉验证</b><small>${run ? `${s2.summary.candidates_count || 0} 只 · A级${s2.summary.grade_a || 0}` : "共振/回测/量价/基本面"}</small></div>
        </button>
        <button type="button" class="sp-pick-step ${st.stepView === 3 ? "active" : ""}" data-sp-step="3">
          <span class="num">3</span>
          <div><b>市场全维度 AI 分析</b><small>${run ? `${s3.market_stance || s3.ai_status || "已采集"} · 深度${deepCnt}只` : "3大模块+逐只深析"}</small></div>
        </button>
        <button type="button" class="sp-pick-step ${st.stepView === 4 ? "active" : ""}" data-sp-step="4">
          <span class="num">4</span>
          <div><b>特殊筛选与双资金方案</b><small>${run ? `实盘${(s4.real_picks || []).length} / 模拟${(s4.sim_picks || []).length}` : "实盘 + 模拟盘自动交易"}</small></div>
        </button>
      </div>
    `;

    let bodyHtml = "";
    if (!run && st.runningJobId) {
      const p = Number(st.jobProgress || 5);
      const curStage = p >= 92 ? 4 : (p >= 66 ? 3 : (p >= 46 ? 2 : 1));
      const stageMeta = [
        { n: 1, t: "全量策略扫描", d: "并发跑量化单策略 + 精选组合 + AI 提示词策略" },
        { n: 2, t: "买入信号交叉验证", d: "策略共振 / T+1 历史回测 / 量价 MA20 / 基本面体检" },
        { n: 3, t: "市场全维度 AI 分析 + 逐只深度研判", d: "融合行情总览 8 子页签 + 短线连板 + 趋势题材并深度分析重点标的" },
        { n: 4, t: "特殊筛选与双资金方案", d: "按资金与仓位上限匹配整手股数，并自动纳入模拟盘实时监控池" },
      ];
      bodyHtml = `
        <div class="sp-pick-live-panel" data-stage="${curStage}">
          <div class="sp-pick-live-head">
            <span class="sp-pick-live-dot"></span>
            <h3>本次四步智能选股正在执行中（完成后自动展示本次结果，不再显示旧批次数据）</h3>
          </div>
          <div class="sp-pick-job-track sp-pick-mt8"><div id="spLiveProgBar" class="sp-pick-job-fill" style="width:${Math.max(4, p)}%"></div></div>
          <div id="spLiveProgText" class="small muted sp-pick-mt6">${esc(formatBannerText())}</div>
          <div class="sp-pick-live-stages">
            ${stageMeta.map((s) => {
              const cls = curStage > s.n ? "done" : (curStage === s.n ? "active" : "pending");
              const tag = curStage > s.n ? "已完成" : (curStage === s.n ? "进行中…" : "等待中");
              return `<div class="sp-pick-live-stage ${cls}"><span class="st-ico">${curStage > s.n ? "✓" : s.n}</span><div><b>${esc(s.t)}</b><small>${esc(s.d)}</small></div><em>${tag}</em></div>`;
            }).join("")}
          </div>
        </div>
      `;
    } else if (!run) {
      bodyHtml = `<div class="sp-pick-empty-guide">尚未选中选股批次。请返回列表点击历史记录查看，或点击右上角「▶ 四步智能选股」开始新一轮选股。</div>`;
    } else if (st.stepView === 1) {
      bodyHtml = renderStep1(s1);
    } else if (st.stepView === 2) {
      bodyHtml = renderStep2(s2);
    } else if (st.stepView === 3) {
      bodyHtml = renderStep3(s3, manifest, run);
    } else {
      bodyHtml = renderStep4(s4, simTrade, run);
    }

    return `${subHeader}${stepperHtml}<div class="sp-pick-card">${bodyHtml}</div>`;
  }

  function renderStep1(s1) {
    const sum = s1.summary || {};
    const allRecs = s1.records || [];
    const filtered = allRecs.filter((r) => {
      if (st.s1Filter === "buy" && Number(r.signal) !== 1) return false;
      if (st.s1Filter === "sell" && Number(r.signal) !== -1) return false;
      if (st.s1TypeFilter !== "all" && r.strategy_type !== st.s1TypeFilter) return false;
      return true;
    });
    const typeMap = { quant: "量化策略", preset_composite: "精选组合", custom_composite: "我的组合", ai_prompt: "AI提示词" };

    // 按标的合并（默认视图，避免同一标的刷屏 10+ 行）
    const grpMap = new Map();
    for (const r of filtered) {
      if (!grpMap.has(r.code)) {
        grpMap.set(r.code, {
          code: r.code,
          name: r.name,
          is_etf: r.is_etf,
          price: r.price,
          pct: r.pct,
          latest_time: r.signal_time || r.time || "",
          buy_count: 0,
          sell_count: 0,
          items: [],
        });
      }
      const g = grpMap.get(r.code);
      if (Number(r.signal) === 1) g.buy_count += 1;
      else if (Number(r.signal) === -1) g.sell_count += 1;
      const tStr = r.signal_time || r.time || "";
      if (tStr > g.latest_time) g.latest_time = tStr;
      g.items.push(r);
    }
    const groups = Array.from(grpMap.values()).sort((a, b) => (b.buy_count - a.buy_count) || (a.sell_count - b.sell_count) || a.code.localeCompare(b.code));

    const groupedRowsHtml = groups.slice(0, 200).map((g) => {
      const topTags = g.items.slice(0, 3).map((x) => `<span class="sp-pick-tag ${Number(x.signal) === 1 ? "is-hi" : ""}">${esc(x.strategy_name)}</span>`).join(" ");
      const moreCnt = g.items.length > 3 ? ` <span class="small muted">+${g.items.length - 3}</span>` : "";
      const detailItems = g.items.map((x) => {
        const sb = Number(x.signal) === 1 ? `<span class="sp-pick-badge buy">买</span>` : `<span class="sp-pick-badge sell">卖</span>`;
        return `<div class="sp-pick-grp-item"><span class="mono small muted">${esc(x.signal_time || x.time || "")}</span> ${sb} <b>${esc(x.strategy_name)}</b> <span class="sp-pick-tag">${esc(typeMap[x.strategy_type] || x.strategy_type)}</span> <span class="small muted">${esc(x.reason || "")}</span></div>`;
      }).join("");
      return `
        <tr>
          <td class="mono small">${esc(g.latest_time)}</td>
          <td class="nowrap"><button type="button" class="sp-pick-link" data-sp-chart="${esc(g.code)}"><b>${esc(g.name)}</b> <span class="muted">${esc(g.code)}</span></button></td>
          <td class="nowrap">${g.buy_count ? `<span class="sp-pick-badge buy">买 ${g.buy_count}</span> ` : ""}${g.sell_count ? `<span class="sp-pick-badge sell">卖 ${g.sell_count}</span>` : ""}</td>
          <td class="num">${fmtNum(g.price, g.is_etf ? 3 : 2)} <span class="${pctCls(g.pct)}">${fmtPct(g.pct)}</span></td>
          <td class="wrap-reason">
            <div class="sp-pick-grp-tags">${topTags}${moreCnt}</div>
            <details class="sp-pick-grp-details">
              <summary>展开全部 ${g.items.length} 条策略明细</summary>
              <div class="sp-pick-grp-list">${detailItems}</div>
            </details>
          </td>
        </tr>`;
    }).join("");

    const rowsHtml = filtered.slice(0, 300).map((r) => {
      const sigBadge = Number(r.signal) === 1
        ? `<span class="sp-pick-badge buy">买入</span>`
        : `<span class="sp-pick-badge sell">卖出</span>`;
      return `
        <tr>
          <td class="mono small">${esc(r.signal_time || r.time || "")}</td>
          <td class="nowrap"><button type="button" class="sp-pick-link" data-sp-chart="${esc(r.code)}"><b>${esc(r.name)}</b> <span class="muted">${esc(r.code)}</span></button></td>
          <td>${esc(r.strategy_name)}</td>
          <td class="nowrap"><span class="sp-pick-tag">${esc(typeMap[r.strategy_type] || r.strategy_type)}</span></td>
          <td class="nowrap">${sigBadge}</td>
          <td class="num">${fmtNum(r.price, r.is_etf ? 3 : 2)} <span class="${pctCls(r.pct)}">${fmtPct(r.pct)}</span></td>
          <td class="small muted wrap-reason">${esc(r.reason || "")}</td>
        </tr>`;
    }).join("");

    const marketTotal = Number(sum.market_total || 0);
    const scannedSym = Number(sum.scanned_symbols || 0);

    return `
      <div class="sp-pick-kpi-row">
        <div class="sp-pick-kpi"><span>执行策略总数</span><b>${sum.total_strategies_run || 0}</b><small>量化${sum.quant_strategies_count || 0} / 精选${sum.preset_composites_count || 0} / 自建${sum.custom_composites_count || 0} / AI ${sum.ai_prompts_count || 0}</small></div>
        <div class="sp-pick-kpi"><span>初筛扫描标的</span><b>${scannedSym}${marketTotal ? ` <small class="sp-pick-inline-sub">/ ${marketTotal.toLocaleString("zh-CN")}</small>` : ""}</b><small>${marketTotal ? `全市场 ${marketTotal.toLocaleString("zh-CN")} 只取活跃前 ${scannedSym} 只（可调至 200）` : esc(sum.universe_label || "--")}</small></div>
        <div class="sp-pick-kpi"><span>买入信号记录</span><b class="sp-pick-up">${sum.buy_records_count || 0}</b><small>去重 ${sum.unique_buy_codes_count || 0} 只进入第二步</small></div>
        <div class="sp-pick-kpi"><span>卖出信号记录</span><b class="sp-pick-down">${sum.sell_records_count || 0}</b><small>用于第二步冲突核查</small></div>
      </div>
      ${sum.ai_prompts_skipped_reason ? `<div class="sp-pick-note">${esc(sum.ai_prompts_skipped_reason)}</div>` : ""}
      <div class="sp-pick-filter-bar">
        <div class="btn-group">
          <button type="button" class="chip ${st.s1Filter === "all" ? "active" : ""}" data-s1-sig="all">全部 (${allRecs.length})</button>
          <button type="button" class="chip ${st.s1Filter === "buy" ? "active" : ""}" data-s1-sig="buy">买入 (${allRecs.filter((x) => Number(x.signal) === 1).length})</button>
          <button type="button" class="chip ${st.s1Filter === "sell" ? "active" : ""}" data-s1-sig="sell">卖出 (${allRecs.filter((x) => Number(x.signal) === -1).length})</button>
        </div>
        <div class="sp-pick-s1-right">
          <div class="btn-group">
            <button type="button" class="chip ${st.s1ViewMode === "grouped" ? "active" : ""}" data-s1-mode="grouped">按标的合并 (${groups.length}只)</button>
            <button type="button" class="chip ${st.s1ViewMode === "detail" ? "active" : ""}" data-s1-mode="detail">按明细展开 (${filtered.length}条)</button>
          </div>
          <select id="spS1TypeSelect" class="sp-pick-select">
            <option value="all" ${st.s1TypeFilter === "all" ? "selected" : ""}>全部策略类型</option>
            <option value="quant" ${st.s1TypeFilter === "quant" ? "selected" : ""}>量化单策略</option>
            <option value="preset_composite" ${st.s1TypeFilter === "preset_composite" ? "selected" : ""}>精选组合</option>
            <option value="custom_composite" ${st.s1TypeFilter === "custom_composite" ? "selected" : ""}>自定义组合</option>
            <option value="ai_prompt" ${st.s1TypeFilter === "ai_prompt" ? "selected" : ""}>AI 提示词</option>
          </select>
        </div>
      </div>
      <div class="sp-pick-table-wrap">
        ${st.s1ViewMode === "grouped"
          ? `<table class="sp-pick-table sp-pick-table-grp">
              <thead><tr><th>最新信号时间</th><th>标的</th><th>信号汇总</th><th class="num">价格 / 涨跌</th><th>命中策略与明细</th></tr></thead>
              <tbody>${groupedRowsHtml || `<tr><td colspan="5" class="sp-pick-empty">暂无信号记录</td></tr>`}</tbody>
            </table>`
          : `<table class="sp-pick-table sp-pick-table-s1">
              <thead><tr><th>信号时间</th><th>标的</th><th>所属策略</th><th>类型</th><th>信号</th><th class="num">价格 / 涨跌</th><th>触发依据</th></tr></thead>
              <tbody>${rowsHtml || `<tr><td colspan="7" class="sp-pick-empty">暂无信号记录</td></tr>`}</tbody>
            </table>`}
      </div>
    `;
  }

  function renderStep2(s2) {
    const sum = s2.summary || {};
    const cands = s2.candidates || [];
    const rowsHtml = cands.map((c) => {
      const f = c.fundamental || {};
      const stNames = (c.buy_strategies || []).slice(0, 4).map((x) => esc(x.name)).join("、");
      const gradeCls = String(c.cv_grade || "").startsWith("A") ? "a" : (String(c.cv_grade || "").startsWith("B") ? "b" : "c");
      const dims = c.cv_dimensions || {};
      const dimsLine = (dims.resonance != null)
        ? `<div class="small muted sp-pick-dims">共振${fmtNum(dims.resonance, 1)} / 回测${fmtNum(dims.backtest, 1)} / 量价${fmtNum(dims.trend, 1)} / 财务${fmtNum(dims.fundamental, 1)}</div>`
        : "";
      return `
        <tr>
          <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(c.code)}"><b>${esc(c.name)}</b> <span class="muted">${esc(c.code)}</span></button>${c.quant_ai_resonance ? ` <span class="sp-pick-tag is-hi">量化+AI共振</span>` : ""}</td>
          <td><span class="sp-pick-grade ${gradeCls}">${fmtNum(c.cv_score, 1)} · ${esc(c.cv_grade)}</span>${dimsLine}</td>
          <td><b>${c.buy_strategy_count}</b> 策略 / ${(c.categories || []).length} 类<div class="small muted">${stNames}${(c.buy_strategies || []).length > 4 ? "…" : ""}</div></td>
          <td class="num">${fmtNum(c.avg_bt_win_rate_pct, 1)}%<div class="small ${pctCls(c.avg_bt_return_pct)}">收益 ${fmtPct(c.avg_bt_return_pct)}</div></td>
          <td class="num"><span class="${pctCls(c.pct_1d)}">${fmtPct(c.pct_1d)}</span><div class="small ${pctCls(c.pct_5d)}">5日 ${fmtPct(c.pct_5d)}</div></td>
          <td>${c.above_ma20 ? `<span class="sp-pick-badge buy">MA20上</span>` : `<span class="sp-pick-badge">MA20下</span>`}<div class="small muted">量比 ${fmtNum(c.vol_ratio_5d, 2)} · ${fmtNum(c.amount_yi, 1)}亿</div></td>
          <td class="small">${esc(f.inflection_label || "待核")}<div class="muted">PE ${f.pe_ttm != null ? fmtNum(f.pe_ttm, 1) : "--"} / ROE ${f.roe != null ? fmtNum(f.roe, 1) + "%" : "--"}</div></td>
          <td class="num">${c.sell_conflict_count > 0 ? `<span class="sp-pick-down">${c.sell_conflict_count} 卖点</span>` : `<span class="muted">0</span>`}</td>
        </tr>`;
    }).join("");

    return `
      <div class="sp-pick-kpi-row">
        <div class="sp-pick-kpi"><span>交叉验证标的</span><b>${sum.candidates_count || 0}</b><small>全部源自第一步买入信号</small></div>
        <div class="sp-pick-kpi"><span>A 级强共振</span><b class="sp-pick-up">${sum.grade_a || 0}</b><small>综合分 ≥ 75</small></div>
        <div class="sp-pick-kpi"><span>B 级良好</span><b>${sum.grade_b || 0}</b><small>55 ≤ 综合分 &lt; 75</small></div>
        <div class="sp-pick-kpi"><span>量化+AI 双共振</span><b>${sum.quant_ai_resonance_count || 0}</b><small>多引擎同时看多</small></div>
      </div>
      <div class="sp-pick-cv-rule">
        <b>交叉验证 4 维评分规则（满分 100）：</b>
        <span>① 策略共振 <b>35分</b>（量化+AI 双共振加 8 分，卖点冲突每条扣 4.5 分）</span>
        <span>② 历史回测 <b>25分</b>（前 3 量化策略按 T+1 次日开盘测胜率与收益）</span>
        <span>③ 量价趋势 <b>20分</b>（MA20 上方 / 斜率向上 / 5 日量比 1.1~3.5）</span>
        <span>④ 基本面体检 <b>20分</b>（估值、ROE 与公告/财务风险提示）</span>
      </div>
      <div class="sp-pick-table-wrap">
        <table class="sp-pick-table">
          <thead><tr><th>标的</th><th>交叉验证分</th><th>策略共振</th><th class="num">回测均胜率/收益</th><th class="num">1日 / 5日涨幅</th><th>均线 / 量能</th><th>基本面与估值</th><th class="num">卖点冲突</th></tr></thead>
          <tbody>${rowsHtml || `<tr><td colspan="8" class="sp-pick-empty">暂无交叉验证结果</td></tr>`}</tbody>
        </table>
      </div>
    `;
  }

  function renderStep3(s3, manifest, run) {
    const groups = { "行情总览": [], "短线连板": [], "趋势题材": [] };
    manifest.forEach((m) => {
      if (!groups[m.module]) groups[m.module] = [];
      groups[m.module].push(m);
    });
    const manifestHtml = Object.entries(groups).map(([modName, items]) => `
      <div class="sp-pick-manifest-group">
        <div class="sp-pick-manifest-title">${esc(modName)} <span>(${items.length} 项)</span></div>
        <div class="sp-pick-manifest-chips">
          ${items.map((it) => `
            <div class="sp-pick-mchip ${it.status === "ok" ? "ok" : ""}" title="${esc(it.digest || "")}">
              <i class="dot"></i><b>${esc(it.label)}</b>
              <span>${it.status === "pending" ? "待执行" : (it.item_count > 0 ? `${it.item_count} 条` : "无数据")}</span>
              <small>${esc(it.digest || "")}</small>
            </div>
          `).join("")}
        </div>
      </div>
    `).join("");

    const themesHtml = (s3.main_themes || []).map((t) => `<span class="sp-pick-tag is-hi">${esc(t)}</span>`).join(" ");
    const curRun = run || st.activeRun;
    const deepReports = s3.deep_reports || {};
    const deepCount = Number(s3.deep_analyzed_count || Object.keys(deepReports).length || 0);
    const cands = ((curRun && curRun.step4 && curRun.step4.passed_candidates) || []).concat(
      (curRun && curRun.step4 && curRun.step4.rejected_candidates) || []
    ).slice(0, 20);

    const cardsHtml = cands.filter((c) => c.ai_logic || c.ai_verdict || deepReports[c.code]).map((c) => {
      const vCls = c.ai_verdict === "推荐" ? "buy" : (c.ai_verdict === "放弃" ? "sell" : "");
      const deepRep = deepReports[c.code];
      return `
        <div class="sp-pick-ai-card">
          <div class="sp-pick-ai-card-head">
            <button type="button" class="sp-pick-link" data-sp-chart="${esc(c.code)}"><b>${esc(c.name)}</b> <span class="muted">${esc(c.code)}</span></button>
            <span class="sp-pick-badge ${vCls}">${esc(c.ai_verdict || "待复核")} · ${fmtNum(c.ai_score, 0)}分</span>
          </div>
          ${deepRep ? `<span class="sp-pick-deep-tag">🔬 已完成个股深度研判</span>` : ""}
          <div class="small">${esc(c.ai_logic || "结合市场全维度情报综合研判。")}</div>
          ${c.ai_risk ? `<div class="small sp-pick-down">风险：${esc(c.ai_risk)}</div>` : ""}
          <div class="small muted">参考入场 ¥${fmtNum(c.ref_entry || c.price, 2)}${c.ref_stop > 0 ? ` · 参考止损 ¥${fmtNum(c.ref_stop, 2)}` : ""}</div>
          ${deepRep && deepRep.report_md ? `
            <details class="sp-pick-deep-details">
              <summary>展开单股深度分析报告</summary>
              <div class="sp-pick-deep-body">${renderMd(deepRep.report_md)}</div>
            </details>
          ` : ""}
        </div>
      `;
    }).join("");

    return `
      <div class="sp-pick-manifest-box">
        <div class="sp-pick-sec-head">
          <h3>已提交 AI 分析的「市场行情」三大模块与全部子页签清单</h3>
          <span class="small muted">${s3.model_used ? `模型：${esc(s3.model_used)}` : "行情总览(8子页签) + 短线连板 + 趋势题材 全量融合"}</span>
        </div>
        ${manifestHtml}
      </div>
      <div class="sp-pick-stance-bar">
        <span>市场定调：<b>${esc(s3.market_stance || "等待执行")}</b></span>
        <span>AI 主线题材：${themesHtml || `<span class="muted small">暂未提取到（旧批次可能因 token 截断）</span>`}</span>
        <span class="sp-pick-stance-right">逐只深度研判：<b>${deepCount}</b> 只</span>
      </div>
      ${s3.report_md ? `<div class="sp-pick-md-box">${renderMd(s3.report_md)}</div>` : ""}
      ${cardsHtml ? `<h4 class="sp-pick-h4">AI 候选标的逐只研判（含 ${deepCount} 份单股深度报告）</h4><div class="sp-pick-ai-grid">${cardsHtml}</div>` : ""}
    `;
  }

  function renderStep4(s4, simTrade, run) {
    const flt = s4.applied_filters || (st.config && st.config.special_filters) || {};
    const chips = [];
    if (flt.exclude_st !== false) chips.push("排除 ST/退市");
    if (flt.exclude_bond_money_etf !== false) chips.push("排除债基/货币ETF");
    if (flt.exclude_chinext) chips.push("排除创业板(20cm)");
    if (flt.exclude_star) chips.push("排除科创板(20cm)");
    if (flt.exclude_bse) chips.push("排除北交所(30cm)");
    if (flt.no_chase_high_enabled !== false) chips.push(`不追高(1日≤${flt.max_daily_pct || 6}% / 5日≤${flt.max_5d_pct || 18}%)`);
    if (flt.no_bottom_fish_enabled) chips.push("不抄底(需MA20之上)");
    if (flt.min_amount_yi_enabled !== false) chips.push(`成交额≥${flt.min_amount_yi || 1}亿`);
    if (flt.max_pe_enabled) chips.push(`PE≤${flt.max_pe || 80}`);
    if ((flt.min_strategy_hits || 1) > 1) chips.push(`共振≥${flt.min_strategy_hits}策略`);
    if (flt.require_ai_recommend) chips.push("仅保留AI推荐");

    const weightBar = (pct, colorCls = "") => {
      const w = Math.max(0, Math.min(100, Number(pct || 0)));
      return `<div class="sp-pick-weight-wrap"><div class="sp-pick-weight-bar"><i class="${colorCls}" style="width:${w.toFixed(1)}%"></i></div><b>${fmtNum(w, 1)}%</b></div>`;
    };

    const buildPickRows = (picks, isSim) => (picks || []).map((p) => {
      const tier = p.position_tier || "标准主仓";
      const tierCls = tier.includes("核心") ? "core" : (tier.includes("轻仓") || tier.includes("观察") ? "light" : "std");
      return `
      <tr>
        <td class="mono small">${esc((p.time || "").slice(5, 16))}</td>
        <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(p.code)}"><b>${esc(p.name)}</b> <span class="muted">${esc(p.code)}</span></button></td>
        <td class="num">${fmtNum(p.price, p.is_etf ? 3 : 2)} <span class="${pctCls(p.pct_1d)}">${fmtPct(p.pct_1d)}</span></td>
        <td><span class="sp-pick-tier ${tierCls}">${esc(tier)}</span>${weightBar(p.weight_pct, tierCls)}<div class="small muted">${p.suggested_shares} 股 (${p.suggested_lots} 手)${p.target_weight_pct ? ` · 目标${fmtNum(p.target_weight_pct, 1)}%` : ""}</div></td>
        <td class="num">¥${fmtNum(p.estimated_cost, 0)}</td>
        <td class="nowrap"><span class="sp-pick-badge ${p.ai_verdict === "推荐" ? "buy" : ""}">${esc(p.ai_verdict)}</span> <span class="small">${fmtNum(p.final_score, 1)}分</span></td>
        <td class="small wrap-reason">${p.sizing_reason ? `<div class="sp-pick-rsn">配仓：${esc(p.sizing_reason)}</div>` : ""}${esc(p.ai_logic || p.strategies_summary || "")}</td>
        ${isSim ? `<td><button type="button" class="btn btn-secondary btn-xs" data-sp-watchadd="${esc(p.code)}" data-sp-waname="${esc(p.name)}" data-sp-washares="${p.suggested_shares}" data-sp-wawt="${p.target_weight_pct || p.weight_pct || 0}" data-sp-watier="${esc(tier)}" data-sp-wareason="${esc(p.sizing_reason || "")}" data-sp-waentry="${p.ref_entry || p.price}" data-sp-wastop="${p.ref_stop || 0}" data-sp-wastrat="${esc(p.primary_strategy_id || "")}">加入盯盘</button></td>` : ""}
      </tr>
    `;
    }).join("");

    const rejRows = (s4.rejected_candidates || []).map((r) => `
      <tr>
        <td><b>${esc(r.name)}</b> <span class="muted">${esc(r.code)}</span></td>
        <td class="num"><span class="${pctCls(r.pct_1d)}">${fmtPct(r.pct_1d)}</span> / <span class="${pctCls(r.pct_5d)}">${fmtPct(r.pct_5d)}</span></td>
        <td class="num">${fmtNum(r.cv_score, 1)} / ${fmtNum(r.ai_score, 1)}</td>
        <td class="small sp-pick-down">${esc((r.failed_rules || []).join("；"))}</td>
      </tr>
    `).join("");

    const liveAcc = (st.paperDash && st.paperDash.account) || {};
    const lastResetAt = String(liveAcc.last_reset_at || "");
    const runAt = String((run && run.created_at) || "");
    const isPreReset = Boolean(lastResetAt && runAt && lastResetAt > runAt);
    const snapEq = s4.sim_total_equity || (st.config && st.config.capital && st.config.capital.sim_capital) || 100000;
    const snapCash = s4.sim_available_cash || (st.config && st.config.capital && st.config.capital.sim_capital) || 100000;

    let simBanner = "";
    if (simTrade && simTrade.enabled) {
      if (isPreReset) {
        simBanner = `<div class="sp-pick-note is-warn">⚠ <b>历史批次快照（${esc(runAt)}）</b>：当时模拟盘联动记录为「${esc(simTrade.summary || "")}」；账户已于 <b>${esc(lastResetAt)}</b> 重置清空，当前实况：持仓 <b>${liveAcc.position_count || 0}</b> 只 · 可用现金 <b>¥${fmtNum(liveAcc.cash || 0, 2)}</b>。 <button type="button" class="sp-pick-link" data-sp-goto-trading="sim">查看模拟盘看板 →</button></div>`;
      } else {
        simBanner = `<div class="sp-pick-note is-ok">🤖 批次联动记录（${esc(runAt || "最新")}）：<b>${esc(simTrade.summary || "")}</b> <button type="button" class="sp-pick-link" data-sp-goto-trading="sim">查看模拟盘看板 →</button></div>`;
      }
    }

    return `
      <div class="sp-pick-filter-chips">
        <span class="small muted">生效的特殊策略：</span>
        ${chips.map((c) => `<span class="sp-pick-tag">${esc(c)}</span>`).join(" ")}
        <span class="small muted">（通过 ${s4.passed_count || 0} 只 · 筛除 ${s4.rejected_count || 0} 只）</span>
      </div>
      ${simBanner}
      <div class="sp-pick-dual">
        <section class="sp-pick-dual-box">
          <h4>实盘资金方案（预算 ¥${fmtNum(s4.real_capital || (st.config && st.config.capital && st.config.capital.real_capital) || 100000, 0)}）</h4>
          <div class="sp-pick-table-wrap">
            <table class="sp-pick-table compact">
              <thead><tr><th>时间</th><th>标的</th><th>现价/涨跌</th><th>动态仓位 / 占比</th><th>预计金额</th><th>综合评分</th><th>配仓依据与分析</th></tr></thead>
              <tbody>${buildPickRows(s4.real_picks, false) || `<tr><td colspan="7" class="sp-pick-empty">暂无符合实盘资金与特殊策略的标的</td></tr>`}</tbody>
            </table>
          </div>
          ${(s4.real_skipped || []).length ? `<div class="small muted sp-pick-mt6">未入实盘原因：${esc(s4.real_skipped.slice(0, 5).map((x) => `${x.name}(${x.reason})`).join("；"))}</div>` : ""}
        </section>
        <section class="sp-pick-dual-box">
          <h4>模拟盘资金方案（批次测算快照：总资产 ¥${fmtNum(snapEq, 0)} · 可用 ¥${fmtNum(snapCash, 0)} ｜ 当前实况：可用 ¥${fmtNum(liveAcc.cash || 0, 0)} · 持仓 ${liveAcc.position_count || 0} 只）</h4>
          <div class="sp-pick-table-wrap">
            <table class="sp-pick-table compact">
              <thead><tr><th>时间</th><th>标的</th><th>现价/涨跌</th><th>动态仓位 / 占比</th><th>预计金额</th><th>综合评分</th><th>配仓依据与分析</th><th>操作</th></tr></thead>
              <tbody>${buildPickRows(s4.sim_picks, true) || `<tr><td colspan="8" class="sp-pick-empty">暂无符合模拟盘资金与特殊策略的标的</td></tr>`}</tbody>
            </table>
          </div>
        </section>
      </div>
      ${rejRows ? `
        <details class="sp-pick-details">
          <summary>查看被特殊策略筛除的 ${(s4.rejected_candidates || []).length} 只标的及原因</summary>
          <div class="sp-pick-table-wrap">
            <table class="sp-pick-table compact">
              <thead><tr><th>标的</th><th>1日 / 5日涨幅</th><th>交叉验证 / AI分</th><th>未通过原因</th></tr></thead>
              <tbody>${rejRows}</tbody>
            </table>
          </div>
        </details>
      ` : ""}
    `;
  }

  const ALLOC_COLORS = ["#2563eb", "#0ea5e9", "#6366f1", "#14b8a6", "#f59e0b", "#ec4899", "#8b5cf6", "#06b6d4"];

  function renderWeightBar(pct, extraCls = "") {
    const w = Math.max(0, Math.min(100, Number(pct || 0)));
    return `<div class="sp-pick-weight-wrap"><div class="sp-pick-weight-bar"><i class="${extraCls}" style="width:${w.toFixed(1)}%"></i></div><b>${fmtNum(w, 1)}%</b></div>`;
  }

  function renderPaperView() {
    const wv = st.watchView || {};
    const dash = st.paperDash || { account: {}, positions: [] };
    const acc = dash.account || {};
    const pos = dash.positions || [];
    const wq = wv.watch_queue || [];
    const watchingCnt = wv.watching_count != null ? wv.watching_count : wq.filter((x) => x.status === "WATCHING").length;
    const sess = wv.session || dash.session || { in_trading_session: false, phase_label: "休市" };
    const ws = wv.watch_state || {};

    const kpis = `
      <div class="sp-pick-kpi-row cols-6">
        <div class="sp-pick-kpi"><span>总资产</span><b>¥${fmtNum(acc.total_equity || 0, 2)}</b><small>初始 ¥${fmtNum(acc.initial_cash || 0, 0)}</small></div>
        <div class="sp-pick-kpi"><span>可用现金</span><b>¥${fmtNum(acc.cash || 0, 2)}</b><small>现金占比 ${fmtNum(acc.cash_weight_pct != null ? acc.cash_weight_pct : (100 - (acc.position_ratio_pct || 0)), 1)}%</small></div>
        <div class="sp-pick-kpi"><span>持仓市值</span><b>¥${fmtNum(acc.market_value || 0, 2)}</b><small>总仓位 ${fmtNum(acc.position_ratio_pct || 0, 1)}% · ${acc.position_count || 0} 只</small></div>
        <div class="sp-pick-kpi"><span>总盈亏</span><b class="${pctCls(acc.total_pnl)}">${(acc.total_pnl || 0) >= 0 ? "+" : ""}¥${fmtNum(acc.total_pnl || 0, 2)}</b><small class="${pctCls(acc.total_pnl_pct)}">${fmtPct(acc.total_pnl_pct || 0)}</small></div>
        <div class="sp-pick-kpi"><span>已实现盈亏</span><b class="${pctCls(acc.realized_pnl)}">${(acc.realized_pnl || 0) >= 0 ? "+" : ""}¥${fmtNum(acc.realized_pnl || 0, 2)}</b><small>胜率 ${fmtNum(acc.win_rate_pct || 0, 1)}%（${acc.win_count || 0}/${acc.sell_trade_count || 0}）</small></div>
        <div class="sp-pick-kpi"><span>累计手续费</span><b>¥${fmtNum(acc.total_fees || 0, 2)}</b><small>待买监控 ${watchingCnt} 只 · 交割 ${acc.delivery_count || 0}</small></div>
      </div>
    `;

    // 仓位占比总览条（每只持仓 + 可用现金）
    const cashPct = Math.max(0, Number(acc.cash_weight_pct != null ? acc.cash_weight_pct : (100 - (acc.position_ratio_pct || 0))));
    const allocSegs = pos.map((p, i) => {
      const col = ALLOC_COLORS[i % ALLOC_COLORS.length];
      return `<div class="sp-pick-alloc-seg" style="width:${Math.max(0, Number(p.position_weight_pct || 0)).toFixed(2)}%;background:${col}" title="${esc(p.name)} (${esc(p.code)})：${fmtNum(p.position_weight_pct, 2)}%"></div>`;
    }).join("") + `<div class="sp-pick-alloc-seg cash" style="width:${cashPct.toFixed(2)}%" title="可用现金：${fmtNum(cashPct, 1)}%"></div>`;
    const allocLegend = pos.map((p, i) => {
      const col = ALLOC_COLORS[i % ALLOC_COLORS.length];
      return `<span class="sp-pick-alloc-leg"><i style="background:${col}"></i>${esc(p.name)} <b>${fmtNum(p.position_weight_pct, 1)}%</b></span>`;
    }).join("") + `<span class="sp-pick-alloc-leg"><i style="background:#cbd5e1"></i>可用现金 <b>${fmtNum(cashPct, 1)}%</b></span>`;

    const allocCard = `
      <div class="sp-pick-alloc-card">
        <div class="sp-pick-alloc-head"><span>账户仓位占比分布</span><span class="small muted">持仓合计 ${fmtNum(acc.position_ratio_pct || 0, 1)}% · 现金 ${fmtNum(cashPct, 1)}%</span></div>
        <div class="sp-pick-alloc-strip">${allocSegs}</div>
        <div class="sp-pick-alloc-legend">${allocLegend}</div>
      </div>
    `;

    const toolbar = `
      <div class="sp-pick-paper-bar">
        <div class="btn-group">
          <button type="button" class="chip ${st.paperSub === "watch" ? "active" : ""}" data-paper-sub="watch">实时监控 (${watchingCnt}+${pos.length})</button>
          <button type="button" class="chip ${st.paperSub === "positions" ? "active" : ""}" data-paper-sub="positions">持仓看板 (${pos.length})</button>
          <button type="button" class="chip ${st.paperSub === "deliveries" ? "active" : ""}" data-paper-sub="deliveries">交割单 (${acc.delivery_count || st.deliveries.length})</button>
          <button type="button" class="chip ${st.paperSub === "analytics" ? "active" : ""}" data-paper-sub="analytics">策略绩效与复盘</button>
          <button type="button" class="chip ${st.paperSub === "actions" ? "active" : ""}" data-paper-sub="actions">交易动作记录 (${acc.action_count || st.actions.length})</button>
        </div>
        <div class="sp-pick-paper-btns">
          <button type="button" class="btn btn-secondary btn-sm" id="spPaperWatchTick">⚡ 立即实时检测</button>
          <button type="button" class="btn btn-secondary btn-sm" id="spPaperRefresh">↻ 刷新行情</button>
          <button type="button" class="btn btn-secondary btn-sm" id="spPaperCheckExits">🛡 检查止盈止损</button>
          <button type="button" class="btn btn-primary btn-sm" id="spPaperOpenBuy">＋ 手动买入</button>
          <button type="button" class="btn btn-ghost btn-sm" id="spPaperReset">↺ 重置账户</button>
        </div>
      </div>
    `;

    let inner = "";
    if (st.paperSub === "watch") {
      const bannerCls = sess.in_trading_session ? "is-live" : "is-closed";
      const bannerTxt = sess.in_trading_session
        ? `开盘交易中（${esc(sess.phase_label)}）· 每 ${wv.watch_interval_sec || 30}s 自动实时监测「待买买入信号」与「持仓止盈止损」`
        : `当前 ${esc(sess.phase_label)} · 非 A 股开盘时段（09:30-11:30 / 13:00-14:57）禁止自动买卖成交，下一交易日 09:30 自动恢复盘中盯盘`;
      const banner = `
        <div class="sp-pick-watch-banner ${bannerCls}">
          <span class="sp-pick-pulse"></span>
          <div class="sp-pick-watch-txt"><b>${bannerTxt}</b><div class="small muted">${ws.last_tick_at ? `最近检测 ${esc(ws.last_tick_at)} · ${esc(ws.summary || "")}` : "等待首次实时监控检测"}</div></div>
          <span id="spWatchCountdown" class="sp-pick-watch-cd mono">${esc(formatWatchCountdownText())}</span>
        </div>
      `;

      const scenBadge = (key, label, scale) => {
        if (!label || key === "NORMAL") return "";
        let cls = "hg";
        if (key === "LIMIT_UP_SEALED" || key === "LIMIT_UP_REOPEN") cls = "lu";
        else if (key === "LIMIT_DOWN_SEALED") cls = "ld";
        else if (key === "LIMIT_DOWN_REBOUND") cls = "reb";
        else if (key === "LOW_GAP" || key === "LOW_GAP_REBOUND" || key === "DEEP_LOW_GAP") cls = "lg";
        const scTxt = (scale && scale > 0 && scale < 0.99) ? ` ×${Number(scale).toFixed(1)}` : "";
        return `<span class="sp-pick-scen ${cls}">${esc(label)}${scTxt}</span>`;
      };

      const wRows = wq.map((w) => {
        const tier = w.position_tier || "标准主仓";
        const tierCls = tier.includes("核心") ? "core" : (tier.includes("轻仓") || tier.includes("观察") ? "light" : "std");
        const stBadge = w.status === "WATCHING"
          ? `<span class="sp-pick-badge buy">监控中</span>`
          : (w.status === "EXPIRED" ? `<span class="sp-pick-badge">已过期</span>` : `<span class="sp-pick-badge sell">已买入</span>`);
        const isOn = w.execution_mode === "OVERNIGHT_OPEN";
        const modeBadge = isOn
          ? `<span class="sp-pick-mode-badge overnight">次日开盘隔夜单</span>`
          : `<span class="sp-pick-mode-badge">盘中信号盯买</span>`;
        const sBadge = scenBadge(w.open_scenario, w.open_scenario_label, w.open_pos_scale);
        return `
          <tr>
            <td>
              <button type="button" class="sp-pick-link" data-sp-chart="${esc(w.code)}"><b>${esc(w.name)}</b> <span class="muted">${esc(w.code)}</span></button>
              <div class="sp-pick-mt6">${modeBadge} <span class="sp-pick-tag">${esc(w.slot_label || "手动选股")}</span> ${sBadge}</div>
              ${w.valid_until_date ? `<div class="small muted">有效至 ${esc(w.valid_until_date)}</div>` : ""}
            </td>
            <td><span class="sp-pick-tier ${tierCls}">${esc(tier)}</span>${renderWeightBar(w.target_weight_pct, tierCls)}<div class="small muted">目标 ${w.target_shares} 股</div></td>
            <td class="num">选 ¥${fmtNum(w.signal_price, w.is_etf ? 3 : 2)}<div class="small">现 ¥${fmtNum(w.last_price, w.is_etf ? 3 : 2)} <span class="${pctCls(w.last_pct)}">${w.last_pct != null ? fmtPct(w.last_pct) : "--"}</span></div></td>
            <td class="num small">入 ¥${fmtNum(w.ref_entry || w.signal_price, w.is_etf ? 3 : 2)}<div class="muted">${w.ref_stop > 0 ? `损 ¥${fmtNum(w.ref_stop, w.is_etf ? 3 : 2)}` : "按规则止损"}</div></td>
            <td class="small wrap-reason">${w.sizing_reason ? `<div class="sp-pick-rsn">${esc(w.sizing_reason)}</div>` : ""}${esc(w.last_signal_state || "等待开盘实时监测")}${w.last_checked_at ? `<div class="muted mono">${esc(w.last_checked_at.slice(11, 19))}</div>` : ""}</td>
            <td class="nowrap">${stBadge}</td>
            <td class="nowrap">${w.status === "WATCHING" ? `<button type="button" class="btn btn-ghost btn-xs" data-sp-watchdel="${esc(w.code)}">移除</button>` : "--"}</td>
          </tr>
        `;
      }).join("");

      const pWatchRows = pos.map((p) => {
        const alertCls = p.monitor_alert ? "sp-pick-down" : "";
        const psBadge = scenBadge(p.open_scenario, p.open_scenario_label, 1.0);
        const slTxt = p.stop_loss_line_pct != null
          ? (p.breakeven_active
            ? `<b class="sp-pick-up">+${fmtNum(p.stop_loss_line_pct, 1)}% 保本</b><div class="muted">距 ${fmtNum(p.dist_to_stop_loss_pct, 1)}%</div>`
            : `${fmtNum(p.stop_loss_line_pct, 1)}%<div class="muted">距 ${fmtNum(p.dist_to_stop_loss_pct, 1)}%</div>`)
          : "关闭";
        const profSub = p.risk_profile ? `<div class="small muted">${esc(p.risk_profile)}</div>` : "";
        return `
          <tr>
            <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(p.code)}"><b>${esc(p.name)}</b> <span class="muted">${esc(p.code)}</span></button>${psBadge ? `<div class="sp-pick-mt6">${psBadge}</div>` : ""}<div class="small muted">${p.shares} 股（可卖 ${p.sellable_shares}）</div></td>
            <td>${renderWeightBar(p.position_weight_pct, "std")}<div class="small muted">市值 ¥${fmtNum(p.market_value, 0)}</div></td>
            <td class="num">本 ¥${fmtNum(p.avg_cost, p.is_etf ? 3 : 2)}<div class="small">现 ¥${fmtNum(p.last_price, p.is_etf ? 3 : 2)}</div></td>
            <td class="num"><b class="${pctCls(p.unrealized_pnl)}">${fmtPct(p.unrealized_pnl_pct)}</b><div class="small ${pctCls(p.unrealized_pnl)}">${p.unrealized_pnl >= 0 ? "+" : ""}¥${fmtNum(p.unrealized_pnl, 2)}</div></td>
            <td class="num small">${slTxt}${profSub}</td>
            <td class="num small">${p.take_profit_line_pct != null ? `+${fmtNum(p.take_profit_line_pct, 1)}%<div class="muted">距 ${fmtNum(p.dist_to_take_profit_pct, 1)}%</div>` : "关闭"}${p.trailing_stop_line_pct != null ? `<div class="small muted">回撤 ${fmtNum(p.trailing_stop_line_pct, 1)}%</div>` : ""}</td>
            <td class="small ${alertCls}">${esc(p.monitor_status || "监控中")}</td>
            <td class="nowrap"><button type="button" class="btn btn-ghost btn-xs" data-sp-edit-risk="${esc(p.code)}">调线</button> <button type="button" class="btn btn-ghost btn-xs" data-sp-cond-sim="${esc(p.code)}">条件单</button></td>
          </tr>
        `;
      }).join("");

      inner = `
        ${banner}
        <h4 class="sp-pick-h4">选股待买信号实时监控池（监控中 ${watchingCnt} 只 · 盘中触发买入信号即按动态目标仓位买入）</h4>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>标的 / 策略</th><th>动态目标仓位</th><th>选出价 / 实时价</th><th>参考入场 / 止损</th><th>配仓依据与实时买入信号状态</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>${wRows || `<tr><td colspan="7" class="sp-pick-empty">当前待买监控池为空。执行「一键执行智能选股」后，未成交标的会自动进入这里等待开盘实时买入信号。</td></tr>`}</tbody>
        </table></div>
        <h4 class="sp-pick-h4">已买入持仓实时止盈止损监控（${pos.length} 只持仓）</h4>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>标的 / 股数</th><th>当前仓位占比</th><th>成本 / 实时价</th><th>浮动盈亏</th><th>止损线 / 定线来源</th><th>止盈线 / 回撤</th><th>实时风控状态</th><th>操作</th></tr></thead>
          <tbody>${pWatchRows || `<tr><td colspan="8" class="sp-pick-empty">当前模拟盘空仓</td></tr>`}</tbody>
        </table></div>
      `;
    } else if (st.paperSub === "positions") {
      const pRows = pos.map((p) => {
        const lineNote = [
          p.stop_loss_line_pct != null ? `止损${p.breakeven_active ? "保本" : ""}${p.stop_loss_line_pct > 0 ? "+" : ""}${fmtNum(p.stop_loss_line_pct, 1)}%` : "",
          p.take_profit_line_pct != null ? `止盈+${fmtNum(p.take_profit_line_pct, 1)}%` : "",
          p.risk_profile ? esc(p.risk_profile) : "",
        ].filter(Boolean).join(" · ");
        return `
        <tr>
          <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(p.code)}"><b>${esc(p.name)}</b> <span class="muted">${esc(p.code)}</span></button>${p.source_strategy ? `<div class="small muted">来源: ${esc(p.source_strategy)}</div>` : ""}</td>
          <td class="num"><b>${p.shares}</b> 股<div class="small muted">可卖 ${p.sellable_shares}${p.locked_t1_shares > 0 ? ` (T+1锁${p.locked_t1_shares})` : ""}</div></td>
          <td class="num">¥${fmtNum(p.avg_cost, p.is_etf ? 3 : 2)}<div class="small muted">现价 ¥${fmtNum(p.last_price, p.is_etf ? 3 : 2)}</div></td>
          <td class="num">¥${fmtNum(p.peak_price, p.is_etf ? 3 : 2)}<div class="small muted">回撤 ${fmtNum(p.drawdown_from_peak_pct, 2)}%</div></td>
          <td>${renderWeightBar(p.position_weight_pct, "std")}<div class="small muted">市值 ¥${fmtNum(p.market_value, 2)}</div></td>
          <td class="num"><b class="${pctCls(p.unrealized_pnl)}">${p.unrealized_pnl >= 0 ? "+" : ""}¥${fmtNum(p.unrealized_pnl, 2)}</b><div class="small ${pctCls(p.unrealized_pnl_pct)}">${fmtPct(p.unrealized_pnl_pct)}</div></td>
          <td class="small ${p.monitor_alert ? "sp-pick-down" : "muted"}">${esc(p.monitor_status || "监控中")}${lineNote ? `<div class="small muted">${lineNote}</div>` : ""}</td>
          <td class="nowrap"><button type="button" class="btn btn-ghost btn-xs" data-sp-edit-risk="${esc(p.code)}">调线</button> <button type="button" class="btn btn-ghost btn-xs" data-sp-cond-sim="${esc(p.code)}">条件单</button> <button type="button" class="btn btn-secondary btn-xs" data-sp-sell="${esc(p.code)}">卖出</button></td>
        </tr>
      `;
      }).join("");
      inner = `<div class="sp-pick-table-wrap"><table class="sp-pick-table">
        <thead><tr><th>标的 / 来源策略</th><th>持仓 / 可卖</th><th>成本 / 现价</th><th>最高价 / 回撤</th><th>仓位占比 / 市值</th><th>浮动盈亏</th><th>实时风控监控</th><th>操作</th></tr></thead>
        <tbody>${pRows || `<tr><td colspan="8" class="sp-pick-empty">当前模拟盘空仓。可通过「一键执行智能选股」加入待买监控池，或点击「＋ 手动买入」下单。</td></tr>`}</tbody>
      </table></div>`;
    } else if (st.paperSub === "analytics") {
      const rep = st.analytics || {};
      const ov = rep.overview || {};
      const diags = rep.diagnostics || [];
      const byStrat = rep.by_strategy || [];
      const byBuy = rep.by_buy_trigger || [];
      const byExit = rep.by_exit_trigger || [];
      const snaps = rep.daily_snapshots || [];
      const logFiles = rep.log_files || [];
      const dt = rep.day_t || {};
      const dtRows = (dt.recent_sessions || []).map((s) => {
        const mLbl = s.mode === "POSITIVE_T" ? "正T(先买后卖)" : "反T(先卖后买)";
        const stLbl = s.status === "OPEN" ? "进行中" : (s.status === "COMPLETED" ? "已完成" : (s.status === "EOD_CLOSED" ? "尾盘收口" : "放弃接回"));
        const stCls = s.status === "OPEN" ? "buy" : (s.status === "COMPLETED" ? "sell" : "");
        return `
          <tr>
            <td class="mono small">${esc(s.trade_date)}</td>
            <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(s.code)}"><b>${esc(s.name)}</b> <span class="muted">${esc(s.code)}</span></button></td>
            <td><span class="sp-pick-tag ${s.mode === "POSITIVE_T" ? "is-hi" : ""}">${mLbl}</span></td>
            <td class="num">${s.shares}</td>
            <td class="num small">¥${fmtNum(s.open_price, s.is_etf ? 3 : 2)} → ${s.close_price > 0 ? `¥${fmtNum(s.close_price, s.is_etf ? 3 : 2)}` : "--"}</td>
            <td class="num">${s.status === "COMPLETED" || s.status === "EOD_CLOSED" ? `<b class="${pctCls(s.net_pnl)}">${s.net_pnl >= 0 ? "+" : ""}¥${fmtNum(s.net_pnl, 2)}</b> <span class="small ${pctCls(s.net_pnl_pct)}">(${fmtPct(s.net_pnl_pct)})</span>` : "--"}</td>
            <td><span class="sp-pick-badge ${stCls}">${stLbl}</span></td>
            <td class="small muted wrap-reason">${esc(s.close_reason || s.open_reason || "")}</td>
          </tr>
        `;
      }).join("");

      const diagHtml = diags.map((d) => `
        <div class="sp-pick-diag-item ${esc(d.level || "info")}">
          <b>${esc(d.title || "")}</b>
          <div class="small">${esc(d.detail || "")}</div>
        </div>
      `).join("");

      const stratRows = byStrat.map((r) => `
        <tr>
          <td><span class="sp-pick-tag is-hi">${esc(r.strategy)}</span></td>
          <td class="num">${r.closed_count} / ${r.open_count}</td>
          <td class="num">${r.closed_count ? fmtNum(r.win_rate_pct, 1) + "%" : "--"}</td>
          <td class="num ${pctCls(r.realized_pnl)}">${r.realized_pnl >= 0 ? "+" : ""}¥${fmtNum(r.realized_pnl, 2)}</td>
          <td class="num ${pctCls(r.unrealized_pnl)}">${r.unrealized_pnl >= 0 ? "+" : ""}¥${fmtNum(r.unrealized_pnl, 2)}</td>
          <td class="num"><b class="${pctCls(r.total_pnl)}">${r.total_pnl >= 0 ? "+" : ""}¥${fmtNum(r.total_pnl, 2)}</b></td>
          <td class="num ${pctCls(r.avg_return_pct)}">${r.closed_count ? fmtPct(r.avg_return_pct) : "--"}</td>
          <td class="num">${r.closed_count ? fmtPct(r.avg_peak_pct) : "--"}</td>
        </tr>
      `).join("");

      const buyRows = byBuy.map((r) => `
        <tr>
          <td><span class="sp-pick-tag">${esc(r.trigger_type)}</span></td>
          <td class="num">${r.buy_count}</td>
          <td class="num">¥${fmtNum(r.total_amount, 2)}</td>
        </tr>
      `).join("");

      const exitRows = byExit.map((r) => `
        <tr>
          <td><span class="sp-pick-tag">${esc(r.trigger_type)}</span></td>
          <td class="num">${r.count}</td>
          <td class="num">${fmtNum(r.win_rate_pct, 1)}%</td>
          <td class="num ${pctCls(r.realized_pnl)}">${r.realized_pnl >= 0 ? "+" : ""}¥${fmtNum(r.realized_pnl, 2)}</td>
          <td class="num ${pctCls(r.avg_return_pct)}">${fmtPct(r.avg_return_pct)}</td>
        </tr>
      `).join("");

      const snapRows = snaps.slice().reverse().slice(0, 30).map((sn) => `
        <tr>
          <td class="mono small">${esc(sn.trade_date)}</td>
          <td class="num">¥${fmtNum(sn.total_equity, 2)}</td>
          <td class="num"><b class="${pctCls(sn.total_pnl)}">${sn.total_pnl >= 0 ? "+" : ""}¥${fmtNum(sn.total_pnl, 2)}</b> <span class="small ${pctCls(sn.total_pnl_pct)}">(${fmtPct(sn.total_pnl_pct)})</span></td>
          <td class="num">${fmtNum(sn.position_ratio_pct, 1)}%</td>
          <td class="num">${sn.position_count}</td>
          <td class="num">${sn.sell_trade_count ? fmtNum(sn.win_rate_pct, 1) + "%" : "--"}</td>
        </tr>
      `).join("");

      const logChips = logFiles.map((f) => `
        <div class="sp-pick-log-chip">
          <code class="small">${esc(f.name)}</code>
          <span class="small muted">${fmtNum(f.size_kb, 1)} KB · ${esc(f.updated_at)}</span>
        </div>
      `).join("");

      inner = `
        <div class="sp-pick-filter-bar">
          <div class="small muted">生成时间：${esc(rep.generated_at || "--")} · 持续追踪胜率、盈亏比、策略归因与净值快照</div>
          <a class="btn btn-secondary btn-sm" href="/api/paper-sim/review.md" download="paper_sim_review.md">⬇ 导出复盘报告 (.md)</a>
        </div>
        <div class="sp-pick-kpi-row cols-6">
          <div class="sp-pick-kpi"><span>平仓胜率</span><b>${ov.closed_count ? fmtNum(ov.win_rate_pct, 1) + "%" : "--"}</b><small>胜 ${ov.win_count || 0} / 负 ${ov.loss_count || 0}</small></div>
          <div class="sp-pick-kpi"><span>盈亏比 / 利润因子</span><b>${ov.payoff_ratio != null ? fmtNum(ov.payoff_ratio, 2) : "--"}</b><small>PF ${ov.profit_factor != null ? fmtNum(ov.profit_factor, 2) : "--"}</small></div>
          <div class="sp-pick-kpi"><span>均盈利 / 均亏损</span><b class="sp-pick-up">${ov.closed_count ? fmtPct(ov.avg_win_pct) : "--"}</b><small class="sp-pick-down">${ov.closed_count ? fmtPct(ov.avg_loss_pct) : "--"}</small></div>
          <div class="sp-pick-kpi"><span>最大回撤</span><b>${fmtNum(ov.max_drawdown_pct || 0, 2)}%</b><small>基于每日净值快照</small></div>
          <div class="sp-pick-kpi"><span>均持仓天数</span><b>${ov.closed_count ? fmtNum(ov.avg_holding_days, 1) + " 天" : "--"}</b><small>已平 ${ov.closed_count || 0} 笔</small></div>
          <div class="sp-pick-kpi"><span>均最高浮盈回吐</span><b>${ov.closed_count ? fmtNum(ov.avg_giveback_pct, 2) + "%" : "--"}</b><small>MFE 追踪止盈参考</small></div>
        </div>
        ${diagHtml ? `<h4 class="sp-pick-h4">策略调优诊断建议</h4><div class="sp-pick-diag-list">${diagHtml}</div>` : ""}
        <h4 class="sp-pick-h4">按来源策略归因（已平仓 + 当前持仓）</h4>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>来源策略</th><th class="num">已平 / 持仓</th><th class="num">胜率</th><th class="num">已实现盈亏</th><th class="num">浮动盈亏</th><th class="num">合计盈亏</th><th class="num">均收益率</th><th class="num">均最高浮盈</th></tr></thead>
          <tbody>${stratRows || `<tr><td colspan="8" class="sp-pick-empty">暂无策略归因数据</td></tr>`}</tbody>
        </table></div>
        <div class="sp-pick-rev-grid">
          <div>
            <h4 class="sp-pick-h4">买入触发方式分布</h4>
            <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
              <thead><tr><th>触发方式</th><th class="num">买入笔数</th><th class="num">累计成交额</th></tr></thead>
              <tbody>${buyRows || `<tr><td colspan="3" class="sp-pick-empty">暂无买入记录</td></tr>`}</tbody>
            </table></div>
          </div>
          <div>
            <h4 class="sp-pick-h4">卖出退出方式归因</h4>
            <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
              <thead><tr><th>退出方式</th><th class="num">平仓笔数</th><th class="num">胜率</th><th class="num">已实现盈亏</th><th class="num">均收益率</th></tr></thead>
              <tbody>${exitRows || `<tr><td colspan="5" class="sp-pick-empty">暂无平仓记录</td></tr>`}</tbody>
            </table></div>
          </div>
        </div>
        <h4 class="sp-pick-h4">⚡ 日内自动做 T 降本归因（累计 ${dt.total_rounds || 0} 轮 · 已完成 ${dt.completed_rounds || 0} / 进行中 ${dt.open_rounds || 0} · 胜率 ${dt.completed_rounds ? fmtNum(dt.win_rate_pct, 1) + "%" : "--"} · 净做 T 收益 <span class="${pctCls(dt.total_net_pnl)}">${(dt.total_net_pnl || 0) >= 0 ? "+" : ""}¥${fmtNum(dt.total_net_pnl || 0, 2)}</span>）</h4>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>日期</th><th>标的</th><th>模式</th><th class="num">股数</th><th class="num">开仓价 → 平仓价</th><th class="num">净做 T 收益</th><th>状态</th><th>触发与收口说明</th></tr></thead>
          <tbody>${dtRows || `<tr><td colspan="8" class="sp-pick-empty">暂无日内做 T 记录（需底仓满足次日可卖股数 ≥ 最小做 T 门槛且偏离分时均价线）</td></tr>`}</tbody>
        </table></div>
        <h4 class="sp-pick-h4">每日净值快照（最近 30 日）</h4>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table compact">
          <thead><tr><th>交易日</th><th class="num">总资产</th><th class="num">累计盈亏</th><th class="num">仓位占比</th><th class="num">持仓数</th><th class="num">胜率</th></tr></thead>
          <tbody>${snapRows || `<tr><td colspan="6" class="sp-pick-empty">暂无净值快照</td></tr>`}</tbody>
        </table></div>
        <h4 class="sp-pick-h4">本地结构化审计日志（JSONL · data/logs/）</h4>
        <div class="sp-pick-log-chips">${logChips || `<span class="small muted">暂无日志文件</span>`}</div>
      `;
    } else if (st.paperSub === "deliveries") {
      const dRows = st.deliveries.map((d) => `
        <tr>
          <td class="mono small">${esc(d.created_at)}</td>
          <td><button type="button" class="sp-pick-link" data-sp-chart="${esc(d.code)}"><b>${esc(d.name)}</b> <span class="muted">${esc(d.code)}</span></button></td>
          <td><span class="sp-pick-badge ${d.side === "BUY" ? "buy" : "sell"}">${d.side === "BUY" ? "买入" : "卖出"}</span></td>
          <td class="num">${d.shares}</td>
          <td class="num">¥${fmtNum(d.price, d.is_etf ? 3 : 2)}</td>
          <td class="num">¥${fmtNum(d.amount, 2)}</td>
          <td class="num small muted">佣¥${fmtNum(d.commission, 2)}${d.stamp_duty > 0 ? ` / 税¥${fmtNum(d.stamp_duty, 2)}` : ""}</td>
          <td class="num">${d.side === "SELL" ? `<span class="${pctCls(d.realized_pnl)}">${d.realized_pnl >= 0 ? "+" : ""}¥${fmtNum(d.realized_pnl, 2)} (${fmtPct(d.realized_pnl_pct)})</span>` : "--"}</td>
          <td><span class="sp-pick-tag">${esc(d.trigger_type)}</span></td>
          <td class="small muted">${esc(d.reason || "")}</td>
        </tr>
      `).join("");
      inner = `
        <div class="sp-pick-filter-bar">
          <div class="btn-group">
            <button type="button" class="chip ${st.delSideFilter === "" ? "active" : ""}" data-del-side="">全部</button>
            <button type="button" class="chip ${st.delSideFilter === "BUY" ? "active" : ""}" data-del-side="BUY">仅买入</button>
            <button type="button" class="chip ${st.delSideFilter === "SELL" ? "active" : ""}" data-del-side="SELL">仅卖出</button>
          </div>
          <a class="btn btn-secondary btn-sm" href="/api/paper-sim/deliveries.csv" download="paper_sim_deliveries.csv">⬇ 导出交割单 CSV</a>
        </div>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table">
          <thead><tr><th>成交时间</th><th>标的</th><th>方向</th><th>股数</th><th>成交价</th><th>成交额</th><th>手续费</th><th>已实现盈亏</th><th>触发类型</th><th>备注</th></tr></thead>
          <tbody>${dRows || `<tr><td colspan="10" class="sp-pick-empty">暂无交割单记录</td></tr>`}</tbody>
        </table></div>`;
    } else {
      const aRows = st.actions.map((a) => `
        <tr>
          <td class="mono small">${esc(a.created_at)}</td>
          <td><span class="sp-pick-tag ${a.status === "skipped" ? "is-warn" : (a.status === "ok" ? "is-hi" : "")}">${esc(a.action_type)}</span></td>
          <td>${a.code ? `<b>${esc(a.name)}</b> <span class="muted">${esc(a.code)}</span>` : "--"}</td>
          <td class="small wrap-reason">${esc(a.summary)}</td>
          <td class="mono small muted">${esc(a.run_id || "--")}</td>
        </tr>
      `).join("");
      inner = `
        <div class="sp-pick-filter-bar">
          <select id="spActTypeSelect" class="sp-pick-select">
            <option value="">全部动作类型</option>
            ${["AUTO_OVERNIGHT_BUY", "AUTO_PULLBACK_BUY", "AUTO_LOW_DIP_BUY", "AUTO_REBOUND_BUY", "AUTO_SIGNAL_BUY", "AUTO_DAY_T_BUY", "AUTO_DAY_T_SELL", "OVERNIGHT_QUEUED", "BUY_FILLED", "BUY_DEFERRED", "BUY_SKIPPED", "SELL_FILLED", "SELL_DEFERRED", "SELL_SKIPPED", "AUTO_STOP_LOSS", "AUTO_TAKE_PROFIT", "AUTO_TRAILING_STOP", "AUTO_STRATEGY_SELL", "WATCH_ENQUEUED", "WATCH_ALERT", "WATCH_EXPIRED", "WATCH_REMOVED", "EXIT_CHECK", "ACCOUNT_RESET"].map((k) => `<option value="${k}" ${st.actTypeFilter === k ? "selected" : ""}>${k}</option>`).join("")}
          </select>
        </div>
        <div class="sp-pick-table-wrap"><table class="sp-pick-table">
          <thead><tr><th>时间</th><th>动作类型</th><th>标的</th><th>摘要说明</th><th>关联批次</th></tr></thead>
          <tbody>${aRows || `<tr><td colspan="5" class="sp-pick-empty">暂无交易动作记录</td></tr>`}</tbody>
        </table></div>`;
    }

    return `${kpis}${allocCard}<div class="sp-pick-card">${toolbar}${inner}</div>`;
  }

  function renderListView() {
    const runningRow = st.runningJobId ? `
      <tr style="background:#eff6ff">
        <td class="mono small">${esc(st.jobStartedAt || "刚刚")}</td>
        <td><span id="spHistRunBadge" class="sp-pick-tag is-hi">执行中 ${Number(st.jobProgress || 5)}%</span></td>
        <td id="spHistRunMsg" colspan="5" class="small">${esc(st.jobMessage || "四步智能选股正在后台执行…")}</td>
        <td><button type="button" class="btn btn-primary btn-xs" id="spOpenRunningDetail">查看实时进度</button></td>
      </tr>
    ` : "";
    const rows = runningRow + st.runs.map((r) => `
      <tr>
        <td class="mono small">${esc(r.created_at)}</td>
        <td><span class="sp-pick-tag">${esc(r.trigger_source === "manual" ? "手动" : r.trigger_source)}</span></td>
        <td class="small">${esc(r.universe_label || "")}</td>
        <td class="num">${r.total_strategies_run || 0} 策略 / 买${r.step1_buy_count || 0}</td>
        <td class="num">${r.step2_candidates || 0} 只</td>
        <td class="small">${esc(r.step3_market_stance || r.step3_ai_status || "")} · 推荐${r.step3_ai_recommended || 0} · 清单${r.step3_manifest_ok || 0}/${r.step3_manifest_total || 10}${r.step3_deep_count ? ` · 深度${r.step3_deep_count}` : ""}</td>
        <td class="num">实盘 ${r.real_picks_count || 0} / 模拟 ${r.sim_picks_count || 0}</td>
        <td class="nowrap">
          <button type="button" class="btn btn-primary btn-xs" data-sp-open-run="${esc(r.id)}">进入四步详情</button>
          <button type="button" class="btn btn-ghost btn-xs" data-sp-del-run="${esc(r.id)}">删除</button>
        </td>
      </tr>
    `).join("");

    const emptyGuide = (!st.runs.length && !st.runningJobId) ? `
      <div class="sp-pick-empty-guide sp-pick-mt8">
        还没有选股记录。点击右上角 <b>「▶ 四步智能选股」</b> 即可一键完成：① 全量策略扫描 → ② 四维交叉验证 → ③ 市场全维度 AI 分析 + Top 重点标的逐只深度研判 → ④ 特殊筛选与双资金方案。
      </div>
    ` : "";

    return `
      <div class="sp-pick-card">
        <div class="sp-pick-sec-head">
          <h3>智能选股记录列表（共 ${st.runs.length} 条）</h3>
          <div class="sp-pick-s1-right">
            <button type="button" class="btn btn-secondary btn-sm" id="spHistRefresh">↻ 刷新</button>
          </div>
        </div>
        <div class="sp-pick-table-wrap">
          <table class="sp-pick-table">
            <thead><tr><th>执行时间</th><th>触发方式</th><th>扫描范围</th><th class="num">第一步扫描</th><th class="num">第二步验证</th><th>第三步 AI 与深度研判</th><th class="num">第四步方案</th><th>操作</th></tr></thead>
            <tbody>${rows || `<tr><td colspan="8" class="sp-pick-empty">暂无选股记录，点击右上角「▶ 四步智能选股」发起首次选股</td></tr>`}</tbody>
          </table>
        </div>
        ${emptyGuide}
      </div>
    `;
  }

  function renderTradeModal() {
    if (!st.modalMode) return "";
    if (st.modalMode === "cond") {
      const c = st.modalCondItem || {};
      const d = c.is_etf ? 3 : 2;
      const copyText = [
        `${c.name || ""} (${c.code || ""}) 同花顺条件单参数`,
        `参考/成本价：¥${fmtNum(c.ref_price, d)}（${c.risk_profile || "动态ATR"}）`,
        `股价买入触发价：≤ ¥${fmtNum(c.buy_limit_price, d)}`,
        `反弹买入：下跌 ${fmtNum(c.rebound_drop_pct || 2.5, 1)}% 后自低点反弹 ${fmtNum(c.rebound_bounce_pct || 1.2, 1)}%`,
        `止盈触发价：≥ ¥${fmtNum(c.take_profit_price, d)} (+${fmtNum(c.take_profit_pct, 1)}%)`,
        `止损触发价：≤ ¥${fmtNum(c.stop_loss_price, d)} (-${fmtNum(c.stop_loss_pct, 1)}%)`,
        `回落卖出：涨破 ¥${fmtNum(c.pullback_base_price, d)} 后自高点回落 ${fmtNum(c.pullback_pct, 1)}%`,
        `浮盈保本价：¥${fmtNum(c.breakeven_price, d)} (+0.5%)`,
        `建议有效期：${c.suggested_valid_days || 5} 个自然日`,
      ].join("\n");
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:480px">
            <div class="modal-head">
              <h3>📋 同花顺条件单参数 · ${esc(c.name || c.code)}</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <div class="small muted" style="margin-bottom:10px">基准价：<b>¥${fmtNum(c.ref_price, d)}</b> · 定线来源：<b>${esc(c.risk_profile || "动态ATR")}</b> · 建议有效期：<b>${c.suggested_valid_days || 5} 自然日</b></div>
              <pre id="spCondCopyText" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px;font-size:12px;line-height:1.7;white-space:pre-wrap;margin:0">${esc(copyText)}</pre>
              <div class="small muted sp-pick-mt6">提示：止损委托价建议选「买三/买五价」防急跌未成交；跨节假日请把有效期改为 ${c.suggested_valid_days || 5} 自然日以上。仅供研究参考，不构成投资建议。</div>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭</button>
                <button type="button" class="btn btn-primary btn-sm" id="spCondCopyBtn">一键复制全部参数</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    if (st.modalMode === "real_account") {
      const ra = (st.realDash && st.realDash.account) || {};
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:440px">
            <div class="modal-head">
              <h3>实盘资金账本调整</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <label class="sp-pick-field"><span>调整模式</span>
                <select id="spRealAccMode">
                  <option value="set">直接校准本金与可用现金</option>
                  <option value="deposit">追加银证转入（入金）</option>
                  <option value="withdraw">银证转出（出金）</option>
                </select>
              </label>
              <label class="sp-pick-field"><span>累计入金本金（元，校准模式用）</span><input id="spRealAccDep" type="number" step="100" min="0" value="${ra.deposited_capital ?? 0}" /></label>
              <label class="sp-pick-field"><span>当前可用现金（元，校准模式用）</span><input id="spRealAccCash" type="number" step="0.01" min="0" value="${ra.cash ?? 0}" /></label>
              <label class="sp-pick-field"><span>转入 / 转出金额（元，入金/出金模式用）</span><input id="spRealAccAmt" type="number" step="100" min="0" value="0" /></label>
              <label class="small" style="display:flex;align-items:center;gap:6px;margin-top:8px"><input id="spRealAccSync" type="checkbox" checked /> 同步更新智能选股「实盘资金预算」</label>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
                <button type="button" class="btn btn-primary btn-sm" id="spRealAccSubmit">保存资金</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    if (st.modalMode === "real_buy") {
      const pf = st.modalRealPrefill || {};
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:440px">
            <div class="modal-head">
              <h3>登记实盘买入</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <label class="sp-pick-field"><span>证券代码</span><input id="spRealBuyCode" type="text" value="${esc(pf.code || "")}" placeholder="如 000725 或 510300" /></label>
              <label class="sp-pick-field"><span>名称（可选）</span><input id="spRealBuyName" type="text" value="${esc(pf.name || "")}" /></label>
              <label class="sp-pick-field"><span>成交股数（100 股整数倍）</span><input id="spRealBuyShares" type="number" step="100" min="100" value="${pf.suggested_shares || 100}" /></label>
              <label class="sp-pick-field"><span>实际成交价（留空取实时价）</span><input id="spRealBuyPrice" type="number" step="0.001" value="${pf.price || ""}" /></label>
              <label class="sp-pick-field"><span>自定义止损价（可选，留空自动按 ATR）</span><input id="spRealBuyStop" type="number" step="0.001" value="" /></label>
              <label class="sp-pick-field"><span>备注</span><input id="spRealBuyNote" type="text" value="${esc(pf.note || "实盘登记买入")}" /></label>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
                <button type="button" class="btn btn-primary btn-sm" id="spRealBuySubmit">确认登记</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    if (st.modalMode === "real_trade") {
      const h = st.modalRealPos || {};
      const act = st.modalRealAction || "SELL";
      const lbl = { ADD: "加仓", TRIM: "减仓", SELL: "清仓" }[act] || act;
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:440px">
            <div class="modal-head">
              <h3>实盘${lbl} · ${esc(h.name || h.code)}</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <label class="sp-pick-field"><span>股数（当前持有 ${h.qty || 0} 股）</span><input id="spRealTrShares" type="number" step="100" min="100" value="${act === "SELL" ? (h.qty || 100) : 100}" ${act === "SELL" ? "readonly" : ""} /></label>
              <label class="sp-pick-field"><span>实际成交价</span><input id="spRealTrPrice" type="number" step="0.001" value="${h.last_price || ""}" /></label>
              <label class="sp-pick-field"><span>备注原因</span><input id="spRealTrReason" type="text" value="实盘${lbl}" /></label>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
                <button type="button" class="btn btn-primary btn-sm" id="spRealTrSubmit">确认${lbl}</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    if (st.modalMode === "real_stop") {
      const h = st.modalRealPos || {};
      const co = h.cond_order || {};
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:420px">
            <div class="modal-head">
              <h3>修改实盘止损价 · ${esc(h.name || h.code)}</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <div class="small muted" style="margin-bottom:8px">动态 ATR 建议止损价：<b>¥${co.stop_loss_price || "--"}</b>（填 0 表示恢复动态建议）</div>
              <label class="sp-pick-field"><span>止损触发价（元）</span><input id="spRealStopPx" type="number" step="0.001" min="0" value="${h.stop_loss > 0 ? h.stop_loss : (co.stop_loss_price || 0)}" /></label>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
                <button type="button" class="btn btn-primary btn-sm" id="spRealStopSubmit">保存止损价</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    if (st.modalMode === "risk") {
      const p = st.modalRiskPos || {};
      const curSl = p.stop_loss_line_pct != null && !p.breakeven_active ? Math.abs(Number(p.stop_loss_line_pct)) : 6;
      const curTp = p.take_profit_line_pct != null ? Math.abs(Number(p.take_profit_line_pct)) : 15;
      const curTs = p.trailing_stop_line_pct != null ? Math.abs(Number(p.trailing_stop_line_pct)) : 5;
      return `
        <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
          <div class="modal-backdrop" data-sp-mclose="1"></div>
          <div class="modal-dialog" style="max-width:440px">
            <div class="modal-head">
              <h3>调整专属止盈止损 · ${esc(p.name || p.code)}</h3>
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
            </div>
            <div class="modal-body">
              <div class="small muted" style="margin-bottom:10px">当前来源：<b>${esc(p.risk_profile || "动态ATR")}</b>（保存后切为手动自定义，也可随时恢复 ATR 动态定线）</div>
              <label class="sp-pick-field"><span>止损幅度（正数 %，如 5 表示 -5%）</span><input id="spRiskSl" type="number" step="0.5" min="0.5" max="50" value="${curSl}" /></label>
              <label class="sp-pick-field"><span>止盈幅度（%）</span><input id="spRiskTp" type="number" step="0.5" min="0.5" max="200" value="${curTp}" /></label>
              <label class="sp-pick-field"><span>移动回撤保护线（%）</span><input id="spRiskTs" type="number" step="0.5" min="0.5" max="50" value="${curTs}" /></label>
              <div class="sp-pick-modal-foot">
                <button type="button" class="btn btn-secondary btn-sm" id="spRiskResetDynBtn">恢复动态(ATR)</button>
                <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
                <button type="button" class="btn btn-primary btn-sm" id="spRiskSaveBtn">保存自定义</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
    const isBuy = st.modalMode === "buy";
    const p = st.modalSellPos || {};
    return `
      <div class="modal sp-pick-modal" role="dialog" aria-modal="true">
        <div class="modal-backdrop" data-sp-mclose="1"></div>
        <div class="modal-dialog" style="max-width:440px">
          <div class="modal-head">
            <h3>${isBuy ? "模拟盘手动买入" : `模拟盘卖出 · ${esc(p.name || p.code)}`}</h3>
            <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">关闭 ✕</button>
          </div>
          <div class="modal-body">
            <label class="sp-pick-field"><span>证券代码</span><input id="spModalCode" type="text" value="${esc(p.code || "")}" ${isBuy ? "" : "readonly"} placeholder="如 600519 或 510300" /></label>
            <label class="sp-pick-field"><span>股数（100 股整数倍）</span><input id="spModalShares" type="number" step="100" min="100" value="${isBuy ? 100 : (p.sellable_shares || 100)}" /></label>
            <label class="sp-pick-field"><span>成交价格（留空自动取最新价）</span><input id="spModalPrice" type="number" step="0.001" value="${isBuy ? "" : (p.last_price || "")}" placeholder="可选" /></label>
            <label class="sp-pick-field"><span>备注原因</span><input id="spModalReason" type="text" placeholder="手动交易" /></label>
            <div class="sp-pick-modal-foot">
              <button type="button" class="btn btn-ghost btn-sm" data-sp-mclose="1">取消</button>
              <button type="button" class="btn btn-primary btn-sm" id="spModalSubmit">${isBuy ? "确认买入" : "确认卖出"}</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  function bindSharedModalEvents(host, rerender) {
    host.querySelectorAll("[data-sp-mclose]").forEach((el) => {
      el.addEventListener("click", () => {
        st.modalMode = "";
        st.modalSellPos = null;
        st.modalRiskPos = null;
        st.modalCondItem = null;
        st.modalRealPos = null;
        st.modalRealPrefill = null;
        rerender();
      });
    });
    host.querySelector("#spCondCopyBtn")?.addEventListener("click", async () => {
      const txt = document.getElementById("spCondCopyText")?.textContent || "";
      try {
        await navigator.clipboard.writeText(txt);
        toast("已复制同花顺条件单参数");
      } catch (_) {
        toast("复制失败，请手动选中复制", true);
      }
    });
    host.querySelector("#spRiskSaveBtn")?.addEventListener("click", async () => {
      const p = st.modalRiskPos || {};
      const res = await reqPost("/api/paper-sim/position/risk", {
        code: p.code,
        stop_loss_pct: Number(document.getElementById("spRiskSl").value || 6),
        take_profit_pct: Number(document.getElementById("spRiskTp").value || 15),
        trailing_stop_pct: Number(document.getElementById("spRiskTs").value || 5),
        reset_dynamic: false,
      });
      toast(res.message || res.error || "已更新风控线", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRiskPos = null;
        await fetchPaperData(false);
        rerender();
      }
    });
    host.querySelector("#spRiskResetDynBtn")?.addEventListener("click", async () => {
      const p = st.modalRiskPos || {};
      const res = await reqPost("/api/paper-sim/position/risk", { code: p.code, reset_dynamic: true });
      toast(res.message || res.error || "已恢复动态定线", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRiskPos = null;
        await fetchPaperData(false);
        rerender();
      }
    });
    host.querySelector("#spModalSubmit")?.addEventListener("click", async () => {
      const code = document.getElementById("spModalCode").value.trim();
      const shares = Number(document.getElementById("spModalShares").value || 0);
      const price = Number(document.getElementById("spModalPrice").value || 0);
      const reason = document.getElementById("spModalReason").value.trim();
      const endpoint = st.modalMode === "buy" ? "/api/paper-sim/buy" : "/api/paper-sim/sell";
      const res = await reqPost(endpoint, { code, shares, price, reason, trigger_type: "MANUAL" });
      toast(res.message || res.error || "已提交", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalSellPos = null;
        await fetchPaperData(false);
        rerender();
      }
    });
    host.querySelector("#spRealAccSubmit")?.addEventListener("click", async () => {
      const res = await reqPost("/api/real-trade/account", {
        mode: document.getElementById("spRealAccMode").value,
        deposited_capital: Number(document.getElementById("spRealAccDep").value || 0),
        cash: Number(document.getElementById("spRealAccCash").value || 0),
        amount: Number(document.getElementById("spRealAccAmt").value || 0),
        sync_smart_pick_capital: document.getElementById("spRealAccSync").checked,
      });
      toast(res.message || res.error || "已保存", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        await Promise.all([fetchConfig(), fetchRealData(false)]);
        rerender();
      }
    });
    host.querySelector("#spRealBuySubmit")?.addEventListener("click", async () => {
      const res = await reqPost("/api/real-trade/buy", {
        code: document.getElementById("spRealBuyCode").value.trim(),
        name: document.getElementById("spRealBuyName").value.trim(),
        shares: Number(document.getElementById("spRealBuyShares").value || 0),
        price: Number(document.getElementById("spRealBuyPrice").value || 0),
        stop_loss: Number(document.getElementById("spRealBuyStop").value || 0),
        note: document.getElementById("spRealBuyNote").value.trim(),
      });
      toast(res.message || res.error || "已登记", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRealPrefill = null;
        await fetchRealData(false);
        rerender();
      }
    });
    host.querySelector("#spRealTrSubmit")?.addEventListener("click", async () => {
      const h = st.modalRealPos || {};
      const res = await reqPost("/api/real-trade/trade", {
        holding_id: h.id,
        action: st.modalRealAction || "SELL",
        shares: Number(document.getElementById("spRealTrShares").value || 0),
        price: Number(document.getElementById("spRealTrPrice").value || 0),
        reason: document.getElementById("spRealTrReason").value.trim(),
      });
      toast(res.message || res.error || "已登记", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRealPos = null;
        await fetchRealData(false);
        rerender();
      }
    });
    host.querySelector("#spRealStopSubmit")?.addEventListener("click", async () => {
      const h = st.modalRealPos || {};
      const res = await reqPost("/api/real-trade/holding/stop", {
        holding_id: h.id,
        stop_loss: Number(document.getElementById("spRealStopPx").value || 0),
      });
      toast(res.message || res.error || "已更新", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRealPos = null;
        await fetchRealData(false);
        rerender();
      }
    });
  }

  function bindTradingEvents(host) {
    host.querySelectorAll("[data-tr-tab]").forEach((el) => {
      el.addEventListener("click", async () => {
        const next = el.dataset.trTab === "real" ? "real" : "sim";
        st.tradingTab = next;
        if (typeof window.switchTab === "function") {
          return window.switchTab("trading", next);
        }
        if (next === "real") await fetchRealData(false);
        else await fetchPaperData(false);
        syncWatchAutoRefresh();
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-tr-goto-sp]").forEach((el) => {
      el.addEventListener("click", () => {
        if (typeof window.switchTab === "function") window.switchTab("smartpick", "list");
      });
    });
    host.querySelector("#trBtnSettings")?.addEventListener("click", openSettings);
    host.querySelectorAll("[data-sp-chart]").forEach((el) => {
      el.addEventListener("click", () => jumpToChart(el.dataset.spChart));
    });

    // Paper-Sim events
    host.querySelectorAll("[data-paper-sub]").forEach((el) => {
      el.addEventListener("click", async () => {
        st.paperSub = el.dataset.paperSub;
        await fetchPaperData(false);
        renderTradingMain();
      });
    });
    host.querySelector("#spPaperWatchTick")?.addEventListener("click", async () => {
      const res = await reqPost("/api/paper-sim/watch/tick", { refresh_quotes: true });
      toast(res.summary || "实时监控检测完成");
      await fetchPaperData(false);
      renderTradingMain();
    });
    host.querySelectorAll("[data-sp-watchdel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await reqDel(`/api/paper-sim/watch/${encodeURIComponent(btn.dataset.spWatchdel)}`);
        toast(res.message || res.error || "已移除", !res.ok);
        await fetchPaperData(false);
        renderTradingMain();
      });
    });
    host.querySelector("#spPaperRefresh")?.addEventListener("click", async () => {
      await fetchPaperData(true);
      toast("模拟盘实时行情已刷新");
      renderTradingMain();
    });
    host.querySelector("#spPaperCheckExits")?.addEventListener("click", async () => {
      const res = await reqPost("/api/paper-sim/check-exits", { refresh_quotes: true });
      toast(`风控检查完成：检查 ${res.checked || 0} 只，自动卖出 ${res.sold_count || 0} 只`);
      await fetchPaperData(false);
      renderTradingMain();
    });
    host.querySelector("#spPaperOpenBuy")?.addEventListener("click", () => {
      st.modalMode = "buy";
      st.modalSellPos = null;
      renderTradingMain();
    });
    host.querySelector("#spPaperReset")?.addEventListener("click", async () => {
      if (!confirm("确认清空模拟盘持仓、交割单与动作日志并重置初始资金吗？")) return;
      const res = await reqPost("/api/paper-sim/reset", {});
      toast(res.message || res.error || "已重置", !res.ok);
      await fetchPaperData(false);
      renderTradingMain();
    });
    host.querySelectorAll("[data-sp-edit-risk]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pos = ((st.paperDash && st.paperDash.positions) || []).find((x) => x.code === btn.dataset.spEditRisk);
        if (!pos) return;
        st.modalMode = "risk";
        st.modalRiskPos = pos;
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-sp-cond-sim]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pos = ((st.paperDash && st.paperDash.positions) || []).find((x) => x.code === btn.dataset.spCondSim);
        if (!pos) return;
        const slPct = Math.abs(Number(pos.stop_loss_line_pct != null ? pos.stop_loss_line_pct : 6));
        const tpPct = Math.abs(Number(pos.take_profit_line_pct != null ? pos.take_profit_line_pct : 15));
        const tsPct = Math.abs(Number(pos.trailing_stop_line_pct != null ? pos.trailing_stop_line_pct : 5));
        const px = Number(pos.avg_cost || pos.last_price || 0);
        const d = pos.is_etf ? 3 : 2;
        const rd = (v) => Number(v.toFixed(d));
        st.modalMode = "cond";
        st.modalCondItem = {
          code: pos.code,
          name: pos.name,
          is_etf: !!pos.is_etf,
          ref_price: px,
          risk_profile: pos.risk_profile || "动态ATR",
          stop_loss_pct: slPct,
          take_profit_pct: tpPct,
          trailing_stop_pct: tsPct,
          stop_loss_price: rd(px * (1 - slPct / 100)),
          take_profit_price: rd(px * (1 + tpPct / 100)),
          pullback_base_price: rd(px * (1 + tpPct * 0.5 / 100)),
          pullback_pct: tsPct,
          breakeven_price: rd(px * 1.005),
          buy_limit_price: rd(px),
          rebound_drop_pct: 2.5,
          rebound_bounce_pct: 1.2,
          suggested_valid_days: (st.realDash && st.realDash.suggested_valid_days) || 5,
        };
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-sp-sell]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pos = ((st.paperDash && st.paperDash.positions) || []).find((x) => x.code === btn.dataset.spSell);
        if (!pos) return;
        st.modalMode = "sell";
        st.modalSellPos = pos;
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-del-side]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        st.delSideFilter = btn.dataset.delSide;
        await fetchPaperData(false);
        renderTradingMain();
      });
    });
    host.querySelector("#spActTypeSelect")?.addEventListener("change", async (e) => {
      st.actTypeFilter = e.target.value;
      await fetchPaperData(false);
      renderTradingMain();
    });

    // Real-Account events
    host.querySelectorAll("[data-real-sub]").forEach((el) => {
      el.addEventListener("click", async () => {
        st.realSub = el.dataset.realSub;
        await fetchRealData(false);
        renderTradingMain();
      });
    });
    host.querySelector("#spRealRefresh")?.addEventListener("click", async () => {
      await fetchRealData(true);
      toast("实盘持仓实时行情已刷新");
      renderTradingMain();
    });
    host.querySelector("#spRealAdjust")?.addEventListener("click", () => {
      st.modalMode = "real_account";
      renderTradingMain();
    });
    host.querySelector("#spRealOpenBuy")?.addEventListener("click", () => {
      st.modalMode = "real_buy";
      st.modalRealPrefill = null;
      renderTradingMain();
    });
    host.querySelectorAll("[data-sp-cond-real]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = Number(btn.dataset.spCondReal);
        const h = ((st.realDash && st.realDash.holdings) || []).find((x) => x.id === hid);
        if (!h || !h.cond_order) return;
        st.modalMode = "cond";
        st.modalCondItem = h.cond_order;
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-sp-cond-pick]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.spCondPick);
        const p = ((st.realDash && st.realDash.latest_real_picks) || [])[idx];
        if (!p || !p.cond_order) return;
        st.modalMode = "cond";
        st.modalCondItem = p.cond_order;
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-real-pick-buy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.realPickBuy);
        const p = ((st.realDash && st.realDash.latest_real_picks) || [])[idx];
        if (!p) return;
        st.modalMode = "real_buy";
        st.modalRealPrefill = {
          code: p.code,
          name: p.name,
          suggested_shares: p.suggested_shares || 100,
          price: p.price || "",
          note: "按智能选股实盘方案登记",
        };
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-real-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = Number(btn.dataset.realId);
        const h = ((st.realDash && st.realDash.holdings) || []).find((x) => x.id === hid);
        if (!h) return;
        st.modalMode = "real_trade";
        st.modalRealPos = h;
        st.modalRealAction = btn.dataset.realAct || "SELL";
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-real-stop]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = Number(btn.dataset.realStop);
        const h = ((st.realDash && st.realDash.holdings) || []).find((x) => x.id === hid);
        if (!h) return;
        st.modalMode = "real_stop";
        st.modalRealPos = h;
        renderTradingMain();
      });
    });
    host.querySelectorAll("[data-real-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("确认删除这条实盘持仓记录及流水吗？")) return;
        const res = await reqDel(`/api/real-trade/holding/${encodeURIComponent(btn.dataset.realDel)}`);
        toast(res.message || res.error || "已删除", !res.ok);
        await fetchRealData(false);
        renderTradingMain();
      });
    });

    bindSharedModalEvents(host, renderTradingMain);
  }

  function bindMainEvents(host) {
    host.querySelectorAll("[data-sp-goto-trading]").forEach((el) => {
      el.addEventListener("click", () => {
        const target = el.dataset.spGotoTrading === "real" ? "real" : "sim";
        if (typeof window.switchTab === "function") window.switchTab("trading", target);
      });
    });
    host.querySelectorAll("[data-sp-view]").forEach((el) => {
      el.addEventListener("click", async () => {
        st.view = el.dataset.spView;
        if (st.view === "list") await fetchRuns();
        renderMain();
      });
    });
    host.querySelector("#spBackToList")?.addEventListener("click", async () => {
      st.view = "list";
      await fetchRuns();
      renderMain();
    });
    host.querySelector("#spOpenRunningDetail")?.addEventListener("click", () => {
      st.activeRun = null;
      st.view = "detail";
      renderMain();
    });
    host.querySelector("#spDetailRunSwitch")?.addEventListener("change", async (e) => {
      const targetId = e.target.value;
      if (!targetId) return;
      await fetchRunDetail(targetId);
      renderMain();
    });
    host.querySelectorAll("[data-sp-step]").forEach((el) => {
      el.addEventListener("click", () => {
        st.stepView = Number(el.dataset.spStep) || 1;
        renderMain();
      });
    });
    host.querySelectorAll("[data-sp-chart]").forEach((el) => {
      el.addEventListener("click", () => jumpToChart(el.dataset.spChart));
    });
    host.querySelector("#spBtnSettings")?.addEventListener("click", openSettings);
    host.querySelector("#spBtnRun")?.addEventListener("click", startPipelineRun);

    // Step 1 filters
    host.querySelectorAll("[data-s1-sig]").forEach((el) => {
      el.addEventListener("click", () => {
        st.s1Filter = el.dataset.s1Sig;
        renderMain();
      });
    });
    host.querySelectorAll("[data-s1-mode]").forEach((el) => {
      el.addEventListener("click", () => {
        st.s1ViewMode = el.dataset.s1Mode;
        renderMain();
      });
    });
    host.querySelector("#spS1TypeSelect")?.addEventListener("change", (e) => {
      st.s1TypeFilter = e.target.value;
      renderMain();
    });

    // Step 4 add to realtime watch queue
    host.querySelectorAll("[data-sp-watchadd]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await reqPost("/api/paper-sim/watch/add", {
          code: btn.dataset.spWatchadd,
          name: btn.dataset.spWaname,
          target_shares: Number(btn.dataset.spWashares || 100),
          target_weight_pct: Number(btn.dataset.spWawt || 0),
          position_tier: btn.dataset.spWatier || "标准主仓",
          sizing_reason: btn.dataset.spWareason || "",
          ref_entry: Number(btn.dataset.spWaentry || 0),
          ref_stop: Number(btn.dataset.spWastop || 0),
          source_strategy: btn.dataset.spWastrat || "",
        });
        toast(res.message || res.error || "已加入实时监控", !res.ok);
        await fetchPaperData(false);
        renderMain();
      });
    });

    // Paper Sim subtabs & actions
    host.querySelectorAll("[data-paper-sub]").forEach((el) => {
      el.addEventListener("click", async () => {
        st.paperSub = el.dataset.paperSub;
        await fetchPaperData(false);
        renderMain();
      });
    });
    host.querySelector("#spPaperWatchTick")?.addEventListener("click", async () => {
      const res = await reqPost("/api/paper-sim/watch/tick", { refresh_quotes: true });
      toast(res.summary || "实时监控检测完成");
      await fetchPaperData(false);
      renderMain();
    });
    host.querySelectorAll("[data-sp-watchdel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await reqDel(`/api/paper-sim/watch/${encodeURIComponent(btn.dataset.spWatchdel)}`);
        toast(res.message || res.error || "已移除", !res.ok);
        await fetchPaperData(false);
        renderMain();
      });
    });
    host.querySelector("#spPaperRefresh")?.addEventListener("click", async () => {
      await fetchPaperData(true);
      toast("模拟盘实时行情已刷新");
      renderMain();
    });
    host.querySelector("#spPaperCheckExits")?.addEventListener("click", async () => {
      const res = await reqPost("/api/paper-sim/check-exits", { refresh_quotes: true });
      toast(`风控检查完成：检查 ${res.checked || 0} 只，自动卖出 ${res.sold_count || 0} 只`);
      await fetchPaperData(false);
      renderMain();
    });
    host.querySelector("#spPaperOpenBuy")?.addEventListener("click", () => {
      st.modalMode = "buy";
      st.modalSellPos = null;
      renderMain();
    });
    host.querySelector("#spPaperReset")?.addEventListener("click", async () => {
      if (!confirm("确认清空模拟盘持仓、交割单与动作日志并重置初始资金吗？")) return;
      const res = await reqPost("/api/paper-sim/reset", {});
      toast(res.message || res.error || "已重置", !res.ok);
      await fetchPaperData(false);
      renderMain();
    });
    host.querySelectorAll("[data-sp-edit-risk]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.dataset.spEditRisk;
        const pos = ((st.paperDash && st.paperDash.positions) || []).find((x) => x.code === code);
        if (!pos) return;
        st.modalMode = "risk";
        st.modalRiskPos = pos;
        renderMain();
      });
    });
    host.querySelectorAll("[data-sp-sell]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.dataset.spSell;
        const pos = ((st.paperDash && st.paperDash.positions) || []).find((x) => x.code === code);
        if (!pos) return;
        st.modalMode = "sell";
        st.modalSellPos = pos;
        renderMain();
      });
    });
    host.querySelectorAll("[data-del-side]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        st.delSideFilter = btn.dataset.delSide;
        await fetchPaperData(false);
        renderMain();
      });
    });
    host.querySelector("#spActTypeSelect")?.addEventListener("change", async (e) => {
      st.actTypeFilter = e.target.value;
      await fetchPaperData(false);
      renderMain();
    });

    // List view open & delete
    host.querySelector("#spHistRefresh")?.addEventListener("click", async () => {
      await fetchRuns();
      renderMain();
    });
    host.querySelectorAll("[data-sp-open-run]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await reqGet(`/api/smart-pick/runs/${encodeURIComponent(btn.dataset.spOpenRun)}`);
        if (res && res.ok && res.run) {
          st.activeRun = res.run;
          st.view = "detail";
          st.stepView = 4; // 默认直达第 4 步双资金方案，同时可随时切 1/2/3 步或返回列表
          renderMain();
        } else {
          toast((res && res.error) || "读取批次详情失败", true);
        }
      });
    });
    host.querySelectorAll("[data-sp-del-run]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("确认删除这条选股记录？")) return;
        const deletedId = btn.dataset.spDelRun;
        const res = await reqDel(`/api/smart-pick/runs/${encodeURIComponent(deletedId)}`);
        toast(res.message || res.error || "已删除", !res.ok);
        if (st.activeRun && st.activeRun.id === deletedId) st.activeRun = null;
        await fetchRuns();
        renderMain();
      });
    });

    // Modal
    host.querySelectorAll("[data-sp-mclose]").forEach((el) => {
      el.addEventListener("click", () => {
        st.modalMode = "";
        st.modalSellPos = null;
        st.modalRiskPos = null;
        renderMain();
      });
    });
    host.querySelector("#spRiskSaveBtn")?.addEventListener("click", async () => {
      const p = st.modalRiskPos || {};
      const res = await reqPost("/api/paper-sim/position/risk", {
        code: p.code,
        stop_loss_pct: Number(document.getElementById("spRiskSl").value || 6),
        take_profit_pct: Number(document.getElementById("spRiskTp").value || 15),
        trailing_stop_pct: Number(document.getElementById("spRiskTs").value || 5),
        reset_dynamic: false,
      });
      toast(res.message || res.error || "已更新风控线", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRiskPos = null;
        await fetchPaperData(false);
        renderMain();
      }
    });
    host.querySelector("#spRiskResetDynBtn")?.addEventListener("click", async () => {
      const p = st.modalRiskPos || {};
      const res = await reqPost("/api/paper-sim/position/risk", {
        code: p.code,
        reset_dynamic: true,
      });
      toast(res.message || res.error || "已恢复动态定线", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalRiskPos = null;
        await fetchPaperData(false);
        renderMain();
      }
    });
    host.querySelector("#spModalSubmit")?.addEventListener("click", async () => {
      const code = document.getElementById("spModalCode").value.trim();
      const shares = Number(document.getElementById("spModalShares").value || 0);
      const price = Number(document.getElementById("spModalPrice").value || 0);
      const reason = document.getElementById("spModalReason").value.trim();
      const endpoint = st.modalMode === "buy" ? "/api/paper-sim/buy" : "/api/paper-sim/sell";
      const res = await reqPost(endpoint, { code, shares, price, reason, trigger_type: "MANUAL" });
      toast(res.message || res.error || "已提交", !res.ok);
      if (res.ok) {
        st.modalMode = "";
        st.modalSellPos = null;
        await fetchPaperData(false);
        renderMain();
      }
    });
  }

  /* ---------- 设置中心面板（#ctab-smartpick） ---------- */
  async function loadSettingsPanel() {
    const panel = document.getElementById("ctab-smartpick");
    if (!panel) return;
    panel.innerHTML = `<div class="muted small">读取智能选股与资金配置…</div>`;
    await fetchConfig();
    renderSettingsPanel(panel);
  }

  function renderSettingsPanel(panel) {
    const cfg = st.config || {};
    const cap = cfg.capital || {};
    const sc = cfg.scan || {};
    const flt = cfg.special_filters || {};
    const ex = cfg.sim_exit_rules || {};
    const op = cfg.open_rules || {};
    const dt = cfg.day_t_rules || {};
    const tm = cfg.timer || {};
    const ts = st.timerStatus || {};

    panel.innerHTML = `
      <div class="sp-pick-cfg">
        <div class="sp-pick-cfg-card">
          <h4>💰 实盘与模拟盘资金配置</h4>
          <div class="sp-pick-cfg-grid">
            <label><span>实盘资金 (元)</span><input id="cfgRealCap" type="number" min="1000" step="1000" value="${cap.real_capital ?? 100000}" /></label>
            <label><span>实盘单票上限 (%)</span><input id="cfgRealMaxPct" type="number" min="1" max="100" value="${cap.real_max_single_pct ?? 20}" /></label>
            <label><span>实盘最大持仓 (只)</span><input id="cfgRealMaxPos" type="number" min="1" max="50" value="${cap.real_max_positions ?? 5}" /></label>
            <label><span>模拟盘初始资金 (元)</span><input id="cfgSimCap" type="number" min="1000" step="1000" value="${cap.sim_capital ?? 100000}" /></label>
            <label><span>模拟盘单票上限 (%)</span><input id="cfgSimMaxPct" type="number" min="1" max="100" value="${cap.sim_max_single_pct ?? 20}" /></label>
            <label><span>模拟盘最大持仓 (只)</span><input id="cfgSimMaxPos" type="number" min="1" max="50" value="${cap.sim_max_positions ?? 5}" /></label>
            <label><span>精选 ETF 最低评分 (分)</span><input id="cfgEtfMinScore" type="number" min="0" max="95" step="1" value="${cap.etf_min_score ?? 55}" /></label>
            <label><span>单批精选 ETF 上限 (只)</span><input id="cfgEtfMaxPos" type="number" min="0" max="20" step="1" value="${cap.etf_max_positions ?? 3}" /></label>
          </div>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgSimAutoTrade" type="checkbox" ${cap.sim_auto_trade !== false ? "checked" : ""} /> 选股完成后自动联动模拟盘交易</label>
            <label><input id="cfgSimTradingOnly" type="checkbox" ${cap.sim_trading_hours_only !== false ? "checked" : ""} /> 仅在 A 股开盘时段（09:30-11:30 / 13:00-14:57）允许买卖成交</label>
            <label><input id="cfgSimRtWatch" type="checkbox" ${cap.sim_realtime_watch !== false ? "checked" : ""} /> 开启盘中双轨实时监控（待买信号触发买 + 持仓止盈止损）</label>
            <label><input id="cfgSimT1" type="checkbox" ${cap.sim_enforce_t1 !== false ? "checked" : ""} /> 模拟盘严格遵守 A 股 T+1 卖出限制</label>
            <label><input id="cfgEtfExemptPos" type="checkbox" ${cap.etf_exempt_position_limit !== false ? "checked" : ""} /> ETF 不占用最大持仓只数上限（正常权益/宽基 ETF 不受只数限制）</label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>🔍 扫描范围与 AI 提示词策略</h4>
          <div class="sp-pick-cfg-grid">
            <label><span>扫描范围</span>
              <select id="cfgUniverse">
                <option value="all_market" ${sc.universe === "all_market" ? "selected" : ""}>全部（A股 + ETF）</option>
                <option value="all_ashare" ${sc.universe === "all_ashare" ? "selected" : ""}>全市场 A 股</option>
                <option value="all_etf" ${sc.universe === "all_etf" ? "selected" : ""}>全市场 ETF</option>
                <option value="watchlist" ${sc.universe === "watchlist" ? "selected" : ""}>我的自选</option>
              </select>
            </label>
            <label><span>单次扫描活跃标的数</span><input id="cfgScanLimit" type="number" min="5" max="200" value="${sc.scan_limit ?? 60}" /></label>
            <label><span>近几根 K 线内触发</span><input id="cfgLookback" type="number" min="1" max="20" value="${sc.lookback_days ?? 3}" /></label>
            <label><span>AI 提示词策略模式</span>
              <select id="cfgAiMode">
                <option value="selected" ${sc.ai_prompt_mode === "selected" ? "selected" : ""}>精选常用选股提示词</option>
                <option value="all_market_pick" ${sc.ai_prompt_mode === "all_market_pick" ? "selected" : ""}>全部全市场选股提示词</option>
                <option value="none" ${sc.ai_prompt_mode === "none" ? "selected" : ""}>跳过 AI 提示词</option>
              </select>
            </label>
            <label><span>第三步送入 AI 标的上限</span><input id="cfgStep3TopN" type="number" min="3" max="30" value="${sc.step3_ai_top_n ?? 15}" /></label>
            <label><span>第三步逐只深度研判标的数 (0~10)</span><input id="cfgStep3DeepN" type="number" min="0" max="10" value="${sc.step3_deep_top_n ?? 5}" /></label>
          </div>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgIncQuant" type="checkbox" ${sc.include_quant !== false ? "checked" : ""} /> 启用 48 套量化策略 + 12 套精选组合 + 自定义组合</label>
            <label><input id="cfgIncAi" type="checkbox" ${sc.include_ai_prompts !== false ? "checked" : ""} /> 启用 AI 提示词选股策略</label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>🛡 第四步特殊筛选策略（完全可开关配置）</h4>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgNoChase" type="checkbox" ${flt.no_chase_high_enabled !== false ? "checked" : ""} /> 启用不追高过滤</label>
            <label><input id="cfgNoBottom" type="checkbox" ${flt.no_bottom_fish_enabled ? "checked" : ""} /> 启用不抄底（需收于 MA20 之上）</label>
            <label><input id="cfgMinAmtOn" type="checkbox" ${flt.min_amount_yi_enabled !== false ? "checked" : ""} /> 启用最低成交额过滤</label>
            <label><input id="cfgExcludeSt" type="checkbox" ${flt.exclude_st !== false ? "checked" : ""} /> 排除 ST / 退市风险股</label>
            <label><input id="cfgExcludeBondEtf" type="checkbox" ${flt.exclude_bond_money_etf !== false ? "checked" : ""} /> 排除债券/货币/短融类低波 ETF</label>
            <label><input id="cfgExcludeChinext" type="checkbox" ${flt.exclude_chinext ? "checked" : ""} /> 排除创业板（300/301，20cm 权限，默认关闭）</label>
            <label><input id="cfgExcludeStar" type="checkbox" ${flt.exclude_star ? "checked" : ""} /> 排除科创板（688/689，20cm 权限，默认关闭）</label>
            <label><input id="cfgExcludeBse" type="checkbox" ${flt.exclude_bse ? "checked" : ""} /> 排除北交所（8/4/92，30cm 权限，默认关闭）</label>
            <label><input id="cfgMaxPeOn" type="checkbox" ${flt.max_pe_enabled ? "checked" : ""} /> 启用 PE(TTM) 上限过滤</label>
            <label><input id="cfgReqAiRec" type="checkbox" ${flt.require_ai_recommend ? "checked" : ""} /> 仅保留 AI 评级为「推荐」的标的</label>
          </div>
          <div class="sp-pick-cfg-grid sp-pick-mt8">
            <label><span>不追高：单日涨幅上限 (%)</span><input id="cfgMaxDayPct" type="number" step="0.5" value="${flt.max_daily_pct ?? 6}" /></label>
            <label><span>不追高：5 日涨幅上限 (%)</span><input id="cfgMax5dPct" type="number" step="1" value="${flt.max_5d_pct ?? 18}" /></label>
            <label><span>最低成交额 (亿元)</span><input id="cfgMinAmt" type="number" step="0.1" value="${flt.min_amount_yi ?? 1}" /></label>
            <label><span>PE(TTM) 上限</span><input id="cfgMaxPe" type="number" step="5" value="${flt.max_pe ?? 80}" /></label>
            <label><span>最少策略共振数</span><input id="cfgMinHits" type="number" min="1" max="20" value="${flt.min_strategy_hits ?? 1}" /></label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>⚙ 模拟盘自动卖出风控规则</h4>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgDynamicExitOn" type="checkbox" ${ex.dynamic_exit_enabled !== false ? "checked" : ""} /> 按标的动态止盈止损（14日ATR波动率 + 板块类型 + AI止损位）</label>
            <label><input id="cfgBreakevenOn" type="checkbox" ${ex.breakeven_protect_enabled !== false ? "checked" : ""} /> 浮盈保本保护（浮盈达止盈目标 50% 后止损上移至 +0.5%）</label>
            <label><input id="cfgSlOn" type="checkbox" ${ex.stop_loss_enabled !== false ? "checked" : ""} /> 启用止损</label>
            <label><input id="cfgTpOn" type="checkbox" ${ex.take_profit_enabled !== false ? "checked" : ""} /> 启用目标止盈</label>
            <label><input id="cfgTsOn" type="checkbox" ${ex.trailing_stop_enabled !== false ? "checked" : ""} /> 启用移动止盈/回撤保护</label>
            <label><input id="cfgStratSell" type="checkbox" ${ex.strategy_sell_enabled !== false ? "checked" : ""} /> 启用来源策略卖出信号退出</label>
          </div>
          <div class="sp-pick-cfg-grid sp-pick-mt8">
            <label><span>默认/固定止损线 (%)</span><input id="cfgSlPct" type="number" step="0.5" value="${ex.stop_loss_pct ?? 6}" /></label>
            <label><span>默认/固定止盈线 (%)</span><input id="cfgTpPct" type="number" step="0.5" value="${ex.take_profit_pct ?? 15}" /></label>
            <label><span>默认/固定移动回撤 (%)</span><input id="cfgTsPct" type="number" step="0.5" value="${ex.trailing_stop_pct ?? 5}" /></label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>📊 开盘极端/跳空行情应对策略（+10cm / +6cm / -3~4cm / -10cm 撬板）</h4>
          <div class="sp-pick-open-hint">
            自动适配板块涨跌幅限制：<b>主板/常规ETF ±10%</b> · <b>创业板300/科创板688/双创ETF ±20%</b> · <b>北交所 ±30%</b> · <b>ST ±5%</b>（所有阈值按板块自动等比缩放）。
          </div>
          <div class="sp-pick-cfg-grid sp-pick-mt8">
            <label><span>开盘涨停买方策略 (+10cm/+20cm)</span>
              <select id="cfgLuBuyMode">
                <option value="skip" ${(op.limit_up_buy_mode || "skip") === "skip" ? "selected" : ""}>一字封死不追（严禁虚假成交）</option>
                <option value="reopen_pullback" ${op.limit_up_buy_mode === "reopen_pullback" ? "selected" : ""}>炸板回踩均价线降仓介入</option>
              </select>
            </label>
            <label><span>炸板回踩仓位系数 (0.2~1.0)</span><input id="cfgLuScale" type="number" step="0.1" min="0.2" max="1.0" value="${op.limit_up_reopen_pos_scale ?? 0.5}" /></label>
            <label><span>大幅高开判定线 (%, 如 +6cm)</span><input id="cfgHgPct" type="number" step="0.5" min="1" max="15" value="${op.high_gap_pct ?? 5.0}" /></label>
            <label><span>大幅高开应对策略 (+6cm 附近)</span>
              <select id="cfgHgMode">
                <option value="wait_pullback" ${(op.high_gap_mode || "wait_pullback") === "wait_pullback" ? "selected" : ""}>等待回踩均价线承接后降仓买</option>
                <option value="reduced_buy" ${op.high_gap_mode === "reduced_buy" ? "selected" : ""}>站稳均价线直接降仓买</option>
                <option value="skip" ${op.high_gap_mode === "skip" ? "selected" : ""}>高开放弃不追</option>
              </select>
            </label>
            <label><span>大幅高开仓位系数 (0.2~1.0)</span><input id="cfgHgScale" type="number" step="0.1" min="0.2" max="1.0" value="${op.high_gap_pos_scale ?? 0.6}" /></label>
            <label><span>中度低开仓位系数 (-3~4cm)</span><input id="cfgLgScale" type="number" step="0.1" min="0.2" max="1.0" value="${op.low_gap_pos_scale ?? 0.8}" /></label>
            <label><span>中度低开上沿 (%)</span><input id="cfgLgMin" type="number" step="0.5" min="-8" max="-0.5" value="${op.low_gap_min_pct ?? -2.5}" /></label>
            <label><span>中度低开下沿 (%)</span><input id="cfgLgMax" type="number" step="0.5" min="-9.5" max="-1" value="${op.low_gap_max_pct ?? -6.5}" /></label>
            <label><span>低开企稳反弹触发 (%)</span><input id="cfgLgReb" type="number" step="0.1" min="0.3" max="6" value="${op.low_gap_rebound_pct ?? 1.2}" /></label>
            <label><span>跌停撬板确认自低点反弹 (%)</span><input id="cfgLdRebTrig" type="number" step="0.5" min="0.5" max="8" value="${op.limit_down_rebound_trigger_pct ?? 2.0}" /></label>
            <label><span>跌停撬板极轻博弈仓系数 (0.2~0.8)</span><input id="cfgLdRebScale" type="number" step="0.1" min="0.2" max="0.8" value="${op.limit_down_rebound_pos_scale ?? 0.4}" /></label>
          </div>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgLuHoldLock" type="checkbox" ${op.limit_up_hold_lock !== false ? "checked" : ""} /> 已持仓涨停封死锁仓保护（不卖飞，开板回落再止盈）</label>
            <label><input id="cfgLdSellBlock" type="checkbox" ${op.limit_down_sell_block !== false ? "checked" : ""} /> 已持仓跌停封死不虚假成交（盯开板/撬板后第一时间卖出）</label>
            <label><input id="cfgLdRebOn" type="checkbox" ${op.limit_down_rebound_enabled ? "checked" : ""} /> 开启跌停撬板反抽博弈（如 -10cm→-5cm 约 +5.5% 反抽，默认关闭；注意 A 股 T+1 次日方可卖出防尾盘回封）</label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>⚡ 模拟盘底仓自动做 T（正 T / 反 T，严格遵循 A 股 T+1）</h4>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgDtOn" type="checkbox" ${dt.enabled !== false ? "checked" : ""} /> 开启模拟盘底仓日内自动做 T</label>
            <label><input id="cfgDtPosOn" type="checkbox" ${dt.allow_positive_t !== false ? "checked" : ""} /> 允许正 T（低于均价线急跌企稳先买后卖）</label>
            <label><input id="cfgDtRevOn" type="checkbox" ${dt.allow_reverse_t !== false ? "checked" : ""} /> 允许反 T（高于均价线急拉回落先卖后买）</label>
            <label><input id="cfgDtRevEod" type="checkbox" ${dt.reverse_eod_buyback ? "checked" : ""} /> 反 T 尾盘未回落时强制追回还原底仓（关闭则落袋为安）</label>
          </div>
          <div class="sp-pick-cfg-grid sp-pick-mt8">
            <label><span>单轮动用可卖底仓比例 (%)</span><input id="cfgDtRatio" type="number" step="5" min="10" max="50" value="${dt.t_ratio_pct ?? 40}" /></label>
            <label><span>最小可卖底仓门槛 (股)</span><input id="cfgDtMinSh" type="number" step="100" min="200" value="${dt.min_sellable_shares ?? 200}" /></label>
            <label><span>单股单日最多做 T 轮数</span><input id="cfgDtMaxR" type="number" min="1" max="3" value="${dt.max_rounds_per_day ?? 1}" /></label>
            <label><span>正 T 低吸：低于均价线 (%)</span><input id="cfgDtPosDip" type="number" step="0.1" min="0.5" max="8" value="${dt.positive_dip_pct ?? 2.0}" /></label>
            <label><span>正 T 止盈：盈利目标 (%)</span><input id="cfgDtPosProf" type="number" step="0.1" min="0.5" max="6" value="${dt.positive_profit_pct ?? 1.5}" /></label>
            <label><span>反 T 高抛：高于均价线 (%)</span><input id="cfgDtRevSurge" type="number" step="0.1" min="0.5" max="8" value="${dt.reverse_surge_pct ?? 2.5}" /></label>
            <label><span>反 T 接回：回落幅度 (%)</span><input id="cfgDtRevPull" type="number" step="0.1" min="0.5" max="6" value="${dt.reverse_pullback_pct ?? 1.5}" /></label>
            <label><span>尾盘自动收口时间 (HH:MM)</span><input id="cfgDtDeadline" type="text" maxlength="5" value="${esc(dt.close_deadline_hm || "14:45")}" /></label>
          </div>
        </div>

        <div class="sp-pick-cfg-card">
          <h4>⏱ 全周期定时任务配置 <span class="small muted">（下次运行：${esc(ts.next_run_hint || "已关闭")}）</span></h4>
          <div class="sp-pick-cfg-checks">
            <label><input id="cfgTimerOn" type="checkbox" ${tm.enabled ? "checked" : ""} /> 启用智能选股定时自动运行</label>
            <label><input id="cfgTimerTd" type="checkbox" ${tm.trading_days_only !== false ? "checked" : ""} /> 仅在 A 股交易日执行</label>
          </div>
          <div class="sp-pick-slot-list sp-pick-mt8">
            ${(tm.session_slots || []).map((sl) => `
              <div class="sp-pick-slot-row" data-slot-key="${esc(sl.key)}">
                <label class="sp-pick-slot-chk">
                  <input type="checkbox" class="cfg-slot-enabled" ${sl.enabled ? "checked" : ""} />
                  <b>${esc(sl.label)}</b>
                </label>
                <input type="text" class="cfg-slot-time mono" value="${esc(sl.time)}" placeholder="HH:MM" maxlength="5" />
                <span class="sp-pick-mode-badge ${sl.mode === "OVERNIGHT_OPEN" ? "overnight" : ""}">${sl.mode === "OVERNIGHT_OPEN" ? "次日开盘隔夜单" : "盘中信号盯买"}</span>
                <span class="small muted sp-pick-slot-desc">${esc(sl.desc || "")}</span>
              </div>
            `).join("")}
          </div>
          <div class="sp-pick-cfg-grid sp-pick-mt8">
            <label><span>附加自定义时间点（逗号分隔，HH:MM）</span><input id="cfgCustomTimes" type="text" value="${esc((tm.custom_times || []).join(", "))}" placeholder="如 10:30, 14:00" /></label>
            <label><span>隔夜单 / 盘前高开保护上限 (%)</span><input id="cfgOvernightGap" type="number" step="0.5" min="1" max="15" value="${cap.overnight_max_gap_pct ?? 5}" /></label>
            <label><span>盘中实时监控频率（秒，10~300）</span><input id="cfgWatchInterval" type="number" min="10" max="300" value="${tm.watch_interval_sec ?? 30}" /></label>
            <label><span>策略卖点复核间隔（分钟，0=关闭）</span><input id="cfgExitInterval" type="number" min="0" max="240" value="${tm.auto_sell_check_interval_min ?? 15}" /></label>
          </div>
        </div>

        <div class="sp-pick-cfg-foot">
          <button type="button" class="btn btn-primary" id="cfgSpSaveBtn">保存智能选股与资金设置</button>
        </div>
      </div>
    `;

    panel.querySelector("#cfgSpSaveBtn")?.addEventListener("click", async () => {
      const payload = {
        capital: {
          real_capital: Number(document.getElementById("cfgRealCap").value || 100000),
          real_max_single_pct: Number(document.getElementById("cfgRealMaxPct").value || 20),
          real_max_positions: Number(document.getElementById("cfgRealMaxPos").value || 5),
          sim_capital: Number(document.getElementById("cfgSimCap").value || 100000),
          sim_max_single_pct: Number(document.getElementById("cfgSimMaxPct").value || 20),
          sim_max_positions: Number(document.getElementById("cfgSimMaxPos").value || 5),
          sim_auto_trade: document.getElementById("cfgSimAutoTrade").checked,
          sim_trading_hours_only: document.getElementById("cfgSimTradingOnly").checked,
          sim_realtime_watch: document.getElementById("cfgSimRtWatch").checked,
          sim_enforce_t1: document.getElementById("cfgSimT1").checked,
          etf_exempt_position_limit: document.getElementById("cfgEtfExemptPos").checked,
          etf_min_score: Number(document.getElementById("cfgEtfMinScore").value ?? 55),
          etf_max_positions: Number(document.getElementById("cfgEtfMaxPos").value ?? 3),
          overnight_max_gap_pct: Number(document.getElementById("cfgOvernightGap").value || 5),
        },
        scan: {
          universe: document.getElementById("cfgUniverse").value,
          scan_limit: Number(document.getElementById("cfgScanLimit").value || 60),
          lookback_days: Number(document.getElementById("cfgLookback").value || 3),
          include_quant: document.getElementById("cfgIncQuant").checked,
          include_ai_prompts: document.getElementById("cfgIncAi").checked,
          ai_prompt_mode: document.getElementById("cfgAiMode").value,
          step3_ai_top_n: Number(document.getElementById("cfgStep3TopN").value || 15),
          step3_deep_top_n: Number(document.getElementById("cfgStep3DeepN").value ?? 5),
        },
        special_filters: {
          no_chase_high_enabled: document.getElementById("cfgNoChase").checked,
          max_daily_pct: Number(document.getElementById("cfgMaxDayPct").value || 6),
          max_5d_pct: Number(document.getElementById("cfgMax5dPct").value || 18),
          no_bottom_fish_enabled: document.getElementById("cfgNoBottom").checked,
          min_amount_yi_enabled: document.getElementById("cfgMinAmtOn").checked,
          min_amount_yi: Number(document.getElementById("cfgMinAmt").value || 1),
          exclude_st: document.getElementById("cfgExcludeSt").checked,
          exclude_bond_money_etf: document.getElementById("cfgExcludeBondEtf").checked,
          exclude_chinext: document.getElementById("cfgExcludeChinext").checked,
          exclude_star: document.getElementById("cfgExcludeStar").checked,
          exclude_bse: document.getElementById("cfgExcludeBse").checked,
          max_pe_enabled: document.getElementById("cfgMaxPeOn").checked,
          max_pe: Number(document.getElementById("cfgMaxPe").value || 80),
          min_strategy_hits: Number(document.getElementById("cfgMinHits").value || 1),
          require_ai_recommend: document.getElementById("cfgReqAiRec").checked,
        },
        sim_exit_rules: {
          dynamic_exit_enabled: document.getElementById("cfgDynamicExitOn").checked,
          breakeven_protect_enabled: document.getElementById("cfgBreakevenOn").checked,
          stop_loss_enabled: document.getElementById("cfgSlOn").checked,
          stop_loss_pct: Number(document.getElementById("cfgSlPct").value || 6),
          take_profit_enabled: document.getElementById("cfgTpOn").checked,
          take_profit_pct: Number(document.getElementById("cfgTpPct").value || 15),
          trailing_stop_enabled: document.getElementById("cfgTsOn").checked,
          trailing_stop_pct: Number(document.getElementById("cfgTsPct").value || 5),
          strategy_sell_enabled: document.getElementById("cfgStratSell").checked,
        },
        open_rules: {
          limit_up_buy_mode: document.getElementById("cfgLuBuyMode").value,
          limit_up_reopen_pos_scale: Number(document.getElementById("cfgLuScale").value || 0.5),
          limit_up_hold_lock: document.getElementById("cfgLuHoldLock").checked,
          high_gap_pct: Number(document.getElementById("cfgHgPct").value || 5.0),
          high_gap_mode: document.getElementById("cfgHgMode").value,
          high_gap_pos_scale: Number(document.getElementById("cfgHgScale").value || 0.6),
          low_gap_min_pct: Number(document.getElementById("cfgLgMin").value || -2.5),
          low_gap_max_pct: Number(document.getElementById("cfgLgMax").value || -6.5),
          low_gap_rebound_pct: Number(document.getElementById("cfgLgReb").value || 1.2),
          low_gap_pos_scale: Number(document.getElementById("cfgLgScale").value || 0.8),
          limit_down_sell_block: document.getElementById("cfgLdSellBlock").checked,
          limit_down_rebound_enabled: document.getElementById("cfgLdRebOn").checked,
          limit_down_rebound_trigger_pct: Number(document.getElementById("cfgLdRebTrig").value || 2.0),
          limit_down_rebound_pos_scale: Number(document.getElementById("cfgLdRebScale").value || 0.4),
        },
        day_t_rules: {
          enabled: document.getElementById("cfgDtOn").checked,
          allow_positive_t: document.getElementById("cfgDtPosOn").checked,
          allow_reverse_t: document.getElementById("cfgDtRevOn").checked,
          t_ratio_pct: Number(document.getElementById("cfgDtRatio").value || 40),
          min_sellable_shares: Number(document.getElementById("cfgDtMinSh").value || 200),
          max_rounds_per_day: Number(document.getElementById("cfgDtMaxR").value || 1),
          positive_dip_pct: Number(document.getElementById("cfgDtPosDip").value || 2.0),
          positive_profit_pct: Number(document.getElementById("cfgDtPosProf").value || 1.5),
          reverse_surge_pct: Number(document.getElementById("cfgDtRevSurge").value || 2.5),
          reverse_pullback_pct: Number(document.getElementById("cfgDtRevPull").value || 1.5),
          close_deadline_hm: document.getElementById("cfgDtDeadline").value.trim() || "14:45",
          reverse_eod_buyback: document.getElementById("cfgDtRevEod").checked,
        },
        timer: {
          enabled: document.getElementById("cfgTimerOn").checked,
          trading_days_only: document.getElementById("cfgTimerTd").checked,
          session_slots: Array.from(panel.querySelectorAll(".sp-pick-slot-row")).map((row) => ({
            key: row.dataset.slotKey,
            enabled: row.querySelector(".cfg-slot-enabled").checked,
            time: row.querySelector(".cfg-slot-time").value.trim(),
          })),
          custom_times: document.getElementById("cfgCustomTimes").value,
          watch_interval_sec: Number(document.getElementById("cfgWatchInterval").value || 30),
          auto_sell_check_interval_min: Number(document.getElementById("cfgExitInterval").value || 15),
        },
      };
      const res = await reqPost("/api/smart-pick/config", payload);
      toast(res.message || res.error || "已保存", !res.ok);
      if (res.ok) {
        st.config = res.config;
        if (res.timer_status) st.timerStatus = res.timer_status;
        renderSettingsPanel(panel);
        if (isSmartPickTabActive()) {
          await fetchPaperData(false);
          renderMain();
        }
        if (isTradingTabActive()) {
          await Promise.all([fetchPaperData(false), fetchRealData(false)]);
          renderTradingMain();
        }
      }
    });
  }

  window.smartPick = {
    activate,
    activateTrading,
    loadSettingsPanel,
    refreshPaper: () => fetchPaperData(true).then(renderTradingMain),
  };
})();
