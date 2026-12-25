/* 新手六步导览与常用功能说明 */
(function () {
  "use strict";

  const KEY_SEEN = "sp_guide_seen_v1";
  const KEY_STEP = "sp_guide_step_v1";

  const TOUR_STEPS = [
    {tab:"desk",selector:"#mvHeat",title:"从涨停热点找到个股",
      what:"点概念或行业查看涨停股票，点名称看分时与资金。红色表示上涨，绿色表示下跌。",
      look:"点日期查看历史梯队。在详情里用左右键切换同榜股票，按 Esc 回到原处。",
      focus:"收盘、延迟或断线时，只参考历史走势。"},
    {tab:"recommend",selector:"#riskProfiles",title:"选一个观察角度",
      what:"稳健等价格靠近均线，正常兼顾趋势和成交量，激进要求趋势更强、成交更活跃。",
      look:"切换后查看入选原因、未满足的条件和历史样本。均线是最近一段时间的平均收盘价。",
      focus:"三档只影响人工筛选和计划。激进允许更大的波动，不保证更高收益。"},
    {tab:"chart",selector:"#mainChart",title:"看懂一根 K 线",
      what:"日 K 的一根柱子对应一个交易日，柱身表示开盘到收盘的区间，细线表示最高和最低价。",
      look:"移动鼠标看当天的开高低收，结合均线和成交量检查走势。",
      focus:"图上的信号属于策略分析。点核对计划，查看账户允许的数量。"},
    {tab:"plan",selector:".plan-entry",title:"核对费用和数量",
      what:"填入代码，选好偏好后点重新核验。系统按可用现金、预算、已有持仓和行情计算。",
      look:"先看允许股数，再看费用、止损参考和核验时间。显示 0 股时会给出原因。",
      focus:"保存计划或复制参考卡都不会下单。报价或资金变化后请重新核验。"},
    {tab:"holdings",selector:"#holdSubtabs",title:"管理持仓和提醒",
      what:"登记成交用于同步本地账本，请只填写已经成交的数量和价格。",
      look:"在提醒记录中看风险何时发生、是否解除、有没有送达。模拟账本单独管理。",
      focus:"先核对持仓和账户现金。估值未知时，等待行情恢复再判断。"},
    {tab:"review",selector:"#revSubtabs",title:"回看每一次判断",
      what:"在交易复盘中查看跟踪记录、模型复核和历史回测。",
      look:"同时看样本数、收益和最大回撤。回撤表示从高点向下跌了多少。",
      focus:"没有样本时无法计算胜率。历史表现不能预测下一次结果。"}
  ];

  const HANDBOOK_ITEMS = [
    {cat:"desk",label:"全部行情与预算快筛",what:"全部行情按完整批次翻页，点击表头排序，点证券查看同榜详情。",look:"行情看板里的快筛与市场资讯可以按预算筛选、查 ETF 份额。",focus:"旧批次只供回看，缺价不当作零。"},
    {cat:"desk",label:"涨停与板块",what:"同屏查看连板梯队与今日涨停板块排行。",look:"支持自由输入涨停家数阈值过滤热点概念和行业。",focus:"封板开板多次说明分歧大，切勿盲目追高。"},
    {cat:"studio",label:"资料和诊断",what:"数据与工具集中查询公告、研报、资金和历史记录。",look:"数据诊断可查看来源状态。设置里管理密钥、账户和定时任务。",focus:"部分样本、未接入和采集中断不能当成零命中。"},
    {cat:"review",label:"订单流日报",what:"在交易复盘按交易日查看已导入的分笔统计。",look:"先核对样本数、单位和来源，再看净额。",focus:"缺少逐笔数据时不判断资金方向。"},
    ...TOUR_STEPS.map(step => ({...step, cat:step.tab, label:step.title})),
    {cat:"topbar",label:"可用现金和入场预算",what:"现金来自自记账户，预算是本次计划允许使用的上限。",look:"点入场预算可以修改，设为 0 会暂停新增仓位。",focus:"存取资金和登记成交会改变现金，请核对本地记录。"},
    {cat:"topbar",label:"帮助与急停",what:"在帮助中打开术语词典或重看操作指南。",look:"急停可以暂停新增仓位。",focus:"本地急停无法撤销在其他软件提交的委托。"},
    {cat:"recommend",label:"自定义规则",what:"用逗号分开条件，先预览，再确认启用。",look:"核对每一个数值和比较符号。编辑后需重新预览。",focus:"规则只给候选加标签。旧规则迁移后需重新预览。"},
    {cat:"recommend",label:"AI 复核与量化回退",what:"模型对已筛出的候选做解释，可能只观察或明确放弃。",look:"留意模型名称、候选时间和来源。",focus:"量化回退不会计入模型入选结果。"},
    {cat:"recommend",label:"候选列表与跟踪",what:"展开依据可以看到均线偏离、成交量、风险和历史样本。",look:"点跟踪保存观察记录，在交易复盘查看。",focus:"信号、价格区间和账户条件都满足时才有可分配数量。"},
    {cat:"plan",label:"同花顺参考与佣金",what:"展开参考卡，查看触发价、数量、佣金与止损目标。",look:"复制时会再次检查行情和额度。",focus:"请在券商端独立核对可用数量、实际费用和有效期。"}
  ];

  const CAT_LABELS = [
    ["all", "全部"],
    ["topbar", "顶部全局"],
    ["desk", "行情看板"],
    ["recommend", "策略选股"],
    ["plan", "交易计划"],
    ["holdings", "持仓提醒"],
    ["chart", "个股分析"],
    ["review", "交易复盘"], ["studio","数据与工具"],
  ];

  const TAB_TO_CAT = {
    desk: "desk", studio:"studio", plan: "plan", recommend: "recommend",
    tree: "tree",
    holdings: "holdings",
    chart: "chart",
    review: "review",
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
      resumeBtn.textContent = saved > 0 ? `▶ 继续第 ${saved + 1} 步（共 ${TOUR_STEPS.length} 步）` : `🚀 开始 6 步实景导览`;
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
