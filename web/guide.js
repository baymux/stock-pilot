/* 新手六步导览与常用功能说明 */
(function () {
  "use strict";

  const KEY_SEEN = "sp_guide_seen_v1";
  const KEY_STEP = "sp_guide_step_v1";

  const TOUR_STEPS = [
    {tab:"hub",selector:"#tab-hub",title:"从概览把握市场态势",
      what:"汇总核心指数、市场温度、两融趋势与题材涨跌排行。",
      look:"点击「生成 AI 简报」可用已配置大模型输出当日市场摘要。",
      focus:"公开数据仅供学习研究，不构成投资建议。"},
    {tab:"desk",selector:"#mvHeat",title:"行情总览与自选",
      what:"涵盖指数分时、我的自选 K 线、资金流向、龙虎榜、热门、公司公告与政策新闻。",
      look:"点击概念/行业查看涨停或资金明细，支持关键词搜索与添加自选。",
      focus:"收盘、延迟或断线时，只参考历史走势。"},
    {tab:"boards",selector:"#tab-boards",title:"短线连板情绪",
      what:"跟踪 10 日情绪曲线、昨日涨停反馈与今日连板梯队。",
      look:"关注晋级率与炸板情况，了解短线市场热度。",
      focus:"高波动题材风险较高，切勿盲目追涨。"},
    {tab:"themes",selector:"#tab-themes",title:"趋势题材雷达",
      what:"联动查看主线题材热度、核心个股梯队与等权指数 K 线。",
      look:"对比当日与 5 日强度排序，观察题材持续性。",
      focus:"市场轮动较快，请理性参考公开数据。"}
  ];

  const HANDBOOK_ITEMS = [
    {cat:"desk",label:"行情总览与 8 个子板块",what:"同屏查看行情总览、我的自选、涨停与板块、资金流向、龙虎榜、当前热门、公司公告与政策新闻。",look:"支持自由输入涨停家数阈值过滤热点概念和行业。",focus:"封板开板多次说明分歧大，注意波动风险。"},
    {cat:"chat",label:"AI 对话",what:"支持多会话持久化与流式输出，可附带今日大盘情绪或指定个股行情。",look:"在左侧新建或切换历史会话，右上角可切换已配置模型。",focus:"大模型回答可能存在误差，请自行核实数据。"},
    {cat:"strategies",label:"策略库",what:"内置 5 大类 25 套白盒经典策略，支持 AND/OR/MAJORITY/SPLIT 自由组合、A 股回测（NextOpen/T+1/佣金印花税）与透明漏斗扫描。",look:"可直接在「25 策略 PK」对单只标的横向排名，点击任意行跳转到单股回测查看 K 线买卖点标注与净值曲线。",focus:"历史回测与指标信号仅供学习研究，不构成投资建议。"},
    {cat:"data",label:"数据目录",what:"完整列出系统使用的全部数据项、本地 /api 接口、上游数据源 URL、备援链与更新频次。",look:"支持按分类、是否需配 Key 和关键词筛选，点击本地 API 标签可复制路径，并可查看实时数据源健康状态。",focus:"全部数据均为按需触发 + 本地缓存，0 后台定时轮询；不会泄露任何 API Key。"},
    ...TOUR_STEPS.map(step => ({...step, cat:step.tab, label:step.title})),
    {cat:"topbar",label:"搜索与设置中心",what:"顶部可搜索 A 股/ETF 代码或名称；设置中心管理 AI 模型、数据源、通知推送与提示词。",look:"免费行情数据源开箱即用，只需配置至少 1 个大模型即可使用 AI 功能。",focus:"所有密钥仅保存在本机 SQLite 数据库中。"}
  ];

  const CAT_LABELS = [
    ["all", "全部"],
    ["topbar", "顶部全局"],
    ["hub", "概览"],
    ["chat", "AI 对话"],
    ["strategies", "策略库"],
    ["desk", "行情总览"],
    ["boards", "短线连板"],
    ["themes", "趋势题材"],
    ["data", "数据目录"],
  ];

  const TAB_TO_CAT = {
    hub: "hub",
    chat: "chat",
    strategies: "strategies",
    desk: "desk",
    boards: "boards",
    themes: "themes",
    data: "data",
  };

  let curStepIdx = Number(localStorage.getItem(KEY_STEP) || 0) || 0;
  let tourActive = false;
  let curHandbookCat = "all";
  let curModalTab = "tour";
  let repositionTimer = null;

  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getActiveMainTab() {
    const active = document.querySelector(".tab-btn.active");
    return active ? active.dataset.tab : "recommend";
  }

  function clickMainTab(tab) {
    const btn = document.querySelector(`.tab-btn[data-tab="${tab}"]`);
    if (btn && !btn.classList.contains("active")) btn.click();
  }

  function toast(msg) {
    if (typeof window.showToast === "function") {
      window.showToast(msg, "ok");
    }
  }

  function renderTourStepMap() {
    const mapEl = document.getElementById("guideTourStepList");
    if (!mapEl) return;
    const saved = Math.max(0, Math.min(TOUR_STEPS.length - 1, Number(localStorage.getItem(KEY_STEP) || 0)));
    const resumeBtn = document.getElementById("btnGuideResumeTour");
    if (resumeBtn) {
      resumeBtn.textContent = saved > 0 ? `▶ 继续第 ${saved + 1} 步（共 ${TOUR_STEPS.length} 步）` : `🚀 开始实景导览`;
    }
    mapEl.innerHTML = TOUR_STEPS.map((st, idx) => `
      <button type="button" class="guide-step-card ${idx === saved ? "is-resume" : ""}" data-step="${idx}">
        <span class="guide-step-num">${idx + 1}</span>
        <div>
          <strong>${esc(st.title)}</strong>
          <div class="muted small">${esc(st.what.slice(0, 42))}…</div>
        </div>
      </button>
    `).join("");
    mapEl.querySelectorAll(".guide-step-card").forEach((b) => {
      b.addEventListener("click", () => startTour(Number(b.dataset.step)));
    });
  }

  function renderHandbook() {
    const catsEl = document.getElementById("guideCatChips");
    const listEl = document.getElementById("guideHandbookList");
    const searchEl = document.getElementById("guideSearchInput");
    const q = (searchEl ? searchEl.value.trim().toLowerCase() : "");

    if (catsEl) {
      catsEl.innerHTML = CAT_LABELS.map(([k, lbl]) => `
        <button type="button" class="chip ${curHandbookCat === k ? "active" : ""}" data-cat="${k}">${esc(lbl)}</button>
      `).join("");
      catsEl.querySelectorAll(".chip").forEach((b) => b.addEventListener("click", () => {
        curHandbookCat = b.dataset.cat;
        renderHandbook();
      }));
    }

    if (!listEl) return;
    const rows = HANDBOOK_ITEMS.filter((it) => {
      if (curHandbookCat !== "all" && it.cat !== curHandbookCat) return false;
      if (q && !`${it.label} ${it.what} ${it.look} ${it.focus}`.toLowerCase().includes(q)) return false;
      return true;
    });

    if (!rows.length) {
      listEl.innerHTML = '<div class="muted small center pad-lg">未搜到匹配的按钮或说明，换个关键词试试。</div>';
      return;
    }
    listEl.innerHTML = rows.map((it) => `
      <div class="guide-hb-card">
        <div class="guide-hb-title">${esc(it.label)}</div>
        <div class="guide-hb-line"><strong>📌 是什么：</strong>${esc(it.what)}</div>
        <div class="guide-hb-line"><strong>👀 看什么：</strong>${esc(it.look)}</div>
        <div class="guide-hb-focus"><strong>⭐ 重点关注：</strong>${esc(it.focus)}</div>
      </div>
    `).join("");
  }

  function switchModalTab(tabKey) {
    curModalTab = tabKey;
    document.querySelectorAll("#guideModalTabs .subtab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.gtab === tabKey);
    });
    document.querySelectorAll(".guide-modal-panel").forEach((p) => {
      p.classList.toggle("active", p.id === "gp-" + tabKey);
    });
    if (tabKey === "tour") renderTourStepMap();
    if (tabKey === "handbook") renderHandbook();
  }

  function openGuideModal(defaultTab = "tour") {
    const modal = document.getElementById("guideModal");
    if (!modal) return;
    const activeTab = getActiveMainTab();
    const activeCat = TAB_TO_CAT[activeTab] || "recommend";
    const ctxBtn = document.getElementById("btnGuideContextJump");
    if (ctxBtn) {
      const pair = CAT_LABELS.find((x) => x[0] === activeCat);
      ctxBtn.textContent = `只看当前页「${pair ? pair[1] : activeTab}」的按钮说明`;
      ctxBtn.dataset.cat = activeCat;
    }
    modal.classList.remove("hidden");
    switchModalTab(defaultTab);
  }

  function closeGuideModal() {
    const modal = document.getElementById("guideModal");
    if (modal) modal.classList.add("hidden");
    localStorage.setItem(KEY_SEEN, "1");
  }

  function positionSpotlight(step) {
    const ring = document.getElementById("guideSpotlightRing");
    const pop = document.getElementById("guideTourPopover");
    if (!ring || !pop) return;

    const target = step.selector ? document.querySelector(step.selector) : null;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const popW = Math.min(410, vw - 24);
    pop.style.width = `${popW}px`;

    const visibleRect = target ? target.getBoundingClientRect() : null;
    const isValidRect = visibleRect && visibleRect.width > 10 && visibleRect.height > 10;

    if (isValidRect) {
      const pad = 6;
      const top = Math.max(4, visibleRect.top - pad);
      const left = Math.max(4, visibleRect.left - pad);
      const w = Math.min(vw - left - 4, visibleRect.width + pad * 2);
      const h = Math.min(vh - top - 4, visibleRect.height + pad * 2);
      ring.style.display = "block";
      ring.style.top = `${top}px`;
      ring.style.left = `${left}px`;
      ring.style.width = `${w}px`;
      ring.style.height = `${h}px`;

      // 将说明卡片智能摆放在高亮框下方或上方，确保不出屏
      const popH = pop.offsetHeight || 260;
      let pTop = top + h + 14;
      if (pTop + popH > vh - 12) {
        pTop = Math.max(12, top - popH - 14);
      }
      if (pTop + popH > vh - 12) {
        pTop = Math.max(12, (vh - popH) / 2);
      }
      let pLeft = Math.max(12, Math.min(vw - popW - 12, left));
      pop.style.top = `${pTop}px`;
      pop.style.left = `${pLeft}px`;
    } else {
      ring.style.display = "none";
      const popH = pop.offsetHeight || 260;
      pop.style.top = `${Math.max(24, (vh - popH) / 2)}px`;
      pop.style.left = `${Math.max(12, (vw - popW) / 2)}px`;
    }
  }

  function showTourStep(idx) {
    curStepIdx = Math.max(0, Math.min(TOUR_STEPS.length - 1, idx));
    localStorage.setItem(KEY_STEP, String(curStepIdx));
    localStorage.setItem(KEY_SEEN, "1");

    const step = TOUR_STEPS[curStepIdx];
    const overlay = document.getElementById("guideTourOverlay");
    const pop = document.getElementById("guideTourPopover");
    if (!overlay || !pop) return;

    overlay.classList.remove("hidden");
    clickMainTab(step.tab);

    const pct = Math.round(((curStepIdx + 1) / TOUR_STEPS.length) * 100);
    pop.innerHTML = `
      <div class="gtp-head">
        <span class="gtp-step-pill">第 ${curStepIdx + 1} / ${TOUR_STEPS.length} 步</span>
        <button type="button" class="btn btn-ghost btn-sm" id="btnTourClose" style="padding:2px 6px">关闭 ✕</button>
      </div>
      <div class="gtp-progress"><div class="gtp-progress-fill" style="width:${pct}%"></div></div>
      <h4 class="gtp-title">${esc(step.title)}</h4>
      <div class="gtp-block"><strong>📌 这是什么：</strong>${esc(step.what)}</div>
      <div class="gtp-block"><strong>👀 看什么：</strong>${esc(step.look)}</div>
      <div class="gtp-focus"><strong>⭐ 重点关注：</strong>${esc(step.focus)}</div>
      <div class="gtp-foot">
        <button type="button" class="btn btn-ghost btn-sm" id="btnTourOpenHb">📖 完整百科</button>
        <div class="toolbar" style="gap:6px">
          <button type="button" class="btn btn-secondary btn-sm" id="btnTourPrev" ${curStepIdx === 0 ? "disabled" : ""}>上一步</button>
          <button type="button" class="btn btn-primary btn-sm" id="btnTourNext">${curStepIdx === TOUR_STEPS.length - 1 ? "🎉 完成导览" : "下一步 →"}</button>
        </div>
      </div>
    `;

    document.getElementById("btnTourClose").addEventListener("click", () => stopTour(true));
    document.getElementById("btnTourOpenHb").addEventListener("click", () => {
      stopTour(false);
      curHandbookCat = TAB_TO_CAT[step.tab] || "all";
      openGuideModal("handbook");
    });
    document.getElementById("btnTourPrev").addEventListener("click", () => {
      if (curStepIdx > 0) showTourStep(curStepIdx - 1);
    });
    document.getElementById("btnTourNext").addEventListener("click", () => {
      if (curStepIdx < TOUR_STEPS.length - 1) showTourStep(curStepIdx + 1);
      else {
        localStorage.setItem(KEY_STEP, "0");
        stopTour(false);
        toast("🎉 恭喜完成新手导览！随时可点右上角「🎓 新手引导」再次查看。");
      }
    });

    // 等页签切换 & 渲染完成后滚动并精准定位聚光灯
    clearTimeout(repositionTimer);
    repositionTimer = setTimeout(() => {
      const target = step.selector ? document.querySelector(step.selector) : null;
      if (target && typeof target.scrollIntoView === "function") {
        try {
          target.scrollIntoView({ behavior: "smooth", block: "center" });
        } catch (e) { /* ignore */ }
      }
      setTimeout(() => positionSpotlight(step), 220);
      setTimeout(() => positionSpotlight(step), 550);
    }, 140);
  }

  function startTour(stepIdx) {
    closeGuideModal();
    tourActive = true;
    const startIdx = typeof stepIdx === "number" ? stepIdx : (Number(localStorage.getItem(KEY_STEP) || 0) || 0);
    showTourStep(startIdx);
  }

  function stopTour(showSavedTip = true) {
    tourActive = false;
    clearTimeout(repositionTimer);
    const overlay = document.getElementById("guideTourOverlay");
    if (overlay) overlay.classList.add("hidden");
    if (showSavedTip) {
      toast(`已保存导览进度（第 ${curStepIdx + 1}/${TOUR_STEPS.length} 步），随时点右上角「🎓 新手引导」继续看`);
    }
  }

  function bindGuideEvents() {
    const openBtn = document.getElementById("btnBeginnerGuide");
    if (openBtn) openBtn.addEventListener("click", () => openGuideModal("tour"));

    const closeBtn = document.getElementById("btnCloseGuide");
    if (closeBtn) closeBtn.addEventListener("click", closeGuideModal);
    const modal = document.getElementById("guideModal");
    if (modal) {
      const bd = modal.querySelector(".modal-backdrop");
      if (bd) bd.addEventListener("click", closeGuideModal);
    }

    document.querySelectorAll("#guideModalTabs .subtab-btn").forEach((b) => {
      b.addEventListener("click", () => switchModalTab(b.dataset.gtab));
    });

    const startFresh = document.getElementById("btnGuideStartFresh");
    if (startFresh) startFresh.addEventListener("click", () => startTour(0));
    const resume = document.getElementById("btnGuideResumeTour");
    if (resume) resume.addEventListener("click", () => startTour());
    const jumpHb = document.getElementById("btnGuideGoHandbook");
    if (jumpHb) jumpHb.addEventListener("click", () => switchModalTab("handbook"));
    const ctxBtn = document.getElementById("btnGuideContextJump");
    if (ctxBtn) ctxBtn.addEventListener("click", () => {
      curHandbookCat = ctxBtn.dataset.cat || "all";
      switchModalTab("handbook");
    });

    const searchEl = document.getElementById("guideSearchInput");
    if (searchEl) searchEl.addEventListener("input", renderHandbook);

    window.addEventListener("resize", () => {
      if (tourActive) positionSpotlight(TOUR_STEPS[curStepIdx]);
    });
    window.addEventListener("scroll", () => {
      if (tourActive) positionSpotlight(TOUR_STEPS[curStepIdx]);
    }, { passive: true });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (tourActive) stopTour(true);
        else if (modal && !modal.classList.contains("hidden")) closeGuideModal();
      }
    });

  }

  window.StockPilotGuide = { openGuideModal, startTour, stopTour };
  document.addEventListener("pilot-ready", bindGuideEvents);
})();
