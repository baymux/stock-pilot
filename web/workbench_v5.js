/* Stock Pilot v5.0 — 左侧导航、AI总控台、个股左栏雷达与 AI 对话工作台 */
(() => {
  const esc = (v) => (typeof escapeHtml === "function" ? escapeHtml(String(v ?? "")) : String(v ?? ""));
  const md = (txt) => {
    if (typeof formatAiMarkdown === "function") return formatAiMarkdown(String(txt || ""));
    return esc(txt || "").replace(/\n/g, "<br>");
  };

  const PAGE_META = {
    hub: ["AI总控台", "今天要处理什么、盯什么、系统替你做了什么"],
    desk: ["行情总览", "核心指数、涨停连板、两融资金、龙虎榜与政策快讯"],
    recommend: ["策略选股", "统一选股池、45条投研提示词、多模型交叉验证与推荐台账"],
    chart: ["个股分析", "K线结构、买卖点提示、买方排雷与分类型估值锚"],
    plan: ["交易计划", "实盘半自动条件单工作台、资金分配与券商模板导出"],
    holdings: ["持仓巡检", "实盘手记、模拟盘自动交易、组合体检与一键调仓"],
    review: ["交易复盘", "收盘复盘、成交台账、回测可信度与数据能力矩阵"],
    chat: ["AI 对话", "围绕大盘、持仓或个股与已配置大模型持续投研对话"],
  };

  let hubData = null;
  let railMode = "hot";
  let railList = [];
  let railFilter = "";
  let railCollapsed = false;
  let lastAnalysis = null;
  let lastAudit = null;
  let chatSessions = [];
  let chatModels = [];
  let activeChatId = "";
  let chatSending = false;

  function syncPageHeader(tab) {
    const meta = PAGE_META[tab] || PAGE_META.hub;
    const tEl = document.getElementById("spPageTitle");
    const sEl = document.getElementById("spPageSub");
    if (tEl) tEl.textContent = meta[0];
    if (sEl) sEl.textContent = meta[1];
    document.querySelectorAll(".sp-sidebar .tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tab);
    });
  }

  function applySidebarCollapsed(collapsed) {
    document.body.classList.toggle("sidebar-collapsed", !!collapsed);
    try { localStorage.setItem("sp_sidebar_collapsed", collapsed ? "1" : "0"); } catch {}
    const btn = document.getElementById("btnToggleSidebar");
    if (btn) {
      btn.title = collapsed ? "展开侧栏" : "收起侧栏";
      const sp = btn.querySelector("span");
      if (sp) sp.textContent = collapsed ? "展开侧栏" : "收起侧栏";
    }
    setTimeout(() => window.dispatchEvent(new Event("resize")), 210);
  }

  function bindSidebar() {
    let initCollapsed = false;
    try { initCollapsed = localStorage.getItem("sp_sidebar_collapsed") === "1"; } catch {}
    applySidebarCollapsed(initCollapsed);
    document.getElementById("btnToggleSidebar")?.addEventListener("click", () => {
      applySidebarCollapsed(!document.body.classList.contains("sidebar-collapsed"));
    });
    document.getElementById("btnSidebarConfig")?.addEventListener("click", () => {
      document.getElementById("btnConfigCenter")?.click();
    });
    document.getElementById("btnSidebarGuide")?.addEventListener("click", () => {
      document.getElementById("btnBeginnerGuide")?.click();
    });
  }

  /* ==================== AI 总控台 ==================== */
  function renderHub(d) {
    const host = document.getElementById("tab-hub");
    if (!host) return;
    hubData = d;
    const k = d.kpis || {};
    const sh = k.sh_index || {};
    const shPct = Number(sh.pct || 0);
    const shCls = shPct > 0 ? "v5-up" : shPct < 0 ? "v5-down" : "";
    const yp = k.yesterday_premium_pct;
    const ypCls = yp == null ? "" : yp > 0 ? "v5-up" : yp < 0 ? "v5-down" : "";
    const indices = d.indices || [];
    const maxAbsPct = Math.max(1.0, ...indices.map((x) => Math.abs(Number(x.pct) || 0)));

    const idxRows = indices.map((x) => {
      const p = Number(x.pct) || 0;
      const w = Math.max(6, Math.round((Math.abs(p) / maxAbsPct) * 100));
      const cls = p > 0 ? "is-up" : p < 0 ? "is-down" : "";
      const txtCls = p > 0 ? "v5-up" : p < 0 ? "v5-down" : "";
      return `<div class="v5-idx-row">
        <b>${esc(x.name || x.code)}</b>
        <span class="v5-idx-px">${esc(x.price ?? "--")}</span>
        <div class="v5-idx-bar-bg"><i class="${cls}" style="width:${w}%"></i></div>
        <span class="v5-idx-pct ${txtCls}">${p > 0 ? "+" : ""}${p.toFixed(2)}%</span>
      </div>`;
    }).join("") || `<div class="muted small">暂未拉取到指数数据</div>`;

    const todos = d.todos || [];
    const todoHtml = todos.length
      ? todos.map((t) => `
        <button type="button" class="v5-todo-item ${t.priority === "high" ? "is-high" : ""}" data-hub-tab="${esc(t.target_tab)}" data-hub-sub="${esc(t.target_subtab || "")}">
          <div><b>${esc(t.title)}</b><small>${esc(t.detail)}</small></div>
          <span class="v5-todo-act">${esc(t.action_label || "查看")} ›</span>
        </button>`).join("")
      : `<div class="muted small" style="padding:14px 4px">今日暂无高优先级待办，保持纪律观察即可。</div>`;

    const em = d.emotion || {};
    const emoSvg = typeof window.renderEmotionSvgChart === "function"
      ? window.renderEmotionSvgChart(em.days || [], { id: "hub", width: 380, height: 118 })
      : "";

    const pipe = d.latest_pipeline || {};
    const stages = pipe.stages || [];
    const pipeHtml = stages.length
      ? `<div class="v5-pipe-stages">${stages.map((st, i) => `
          <div class="v5-pipe-st">
            <small>第 ${i + 1} 步 · ${esc(st.status === "done" ? "已完成" : st.status === "running" ? "运行中" : "待执行")}</small>
            <b title="${esc(st.summary || st.title || "")}">${esc(st.summary || st.title || "—")}</b>
          </div>`).join("")}</div>`
      : `<div class="muted small">尚未运行四步递进投研流水线，点击上方「一键四步投研」即可按行情→选股→个股→计划自动跑完。</div>`;

    const brief = d.latest_brief;
    const rh = d.real_health || {};
    const ph = d.paper_health || {};

    const idxUp = indices.filter((x) => Number(x.pct) > 0).length;
    const idxDown = indices.filter((x) => Number(x.pct) < 0).length;
    const brUp = Number(d.breadth?.up || 0);
    const brDown = Number(d.breadth?.down || 0);
    const brText = (brUp || brDown)
      ? `涨 ${brUp} / 平 ${d.breadth?.flat ?? 0} / 跌 ${brDown}`
      : `核心指数：${idxUp} 涨 / ${idxDown} 跌`;

    host.innerHTML = `<div class="v5-hub">
      <div class="v5-kpi5">
        <div class="v5-kpi5-item">
          <small>今日待处理</small>
          <b class="${k.high_todo_count > 0 ? "v5-amber" : "v5-blue"}">${k.todo_count ?? 0}</b>
          <span>${k.high_todo_count ? `${k.high_todo_count} 项高优先级` : "当前态势可控"}</span>
        </div>
        <div class="v5-kpi5-item">
          <small>上证指数</small>
          <b class="${shCls}">${sh.pct != null ? `${shPct > 0 ? "+" : ""}${shPct.toFixed(2)}%` : "--"}</b>
          <span>点位 ${esc(sh.price ?? "--")} · ${esc(d.phase || "")}</span>
        </div>
        <div class="v5-kpi5-item">
          <small>涨停 / 连板</small>
          <b>${k.limit_up ?? "--"} / ${k.streak ?? "--"}</b>
          <span>最高 ${k.max_height ?? "--"} 板 · 晋级 ${k.promotion_rate_pct != null ? k.promotion_rate_pct + "%" : "--"}</span>
        </div>
        <div class="v5-kpi5-item">
          <small>短线情绪 · 昨涨停溢价</small>
          <b class="${ypCls}">${yp != null ? `${yp > 0 ? "+" : ""}${Number(yp).toFixed(2)}%` : esc(k.emotion_label || "--")}</b>
          <span>${esc(k.emotion_label || "")}${k.positive_ratio_pct != null ? ` · 红盘率 ${Number(k.positive_ratio_pct).toFixed(0)}%` : ""}</span>
        </div>
        <div class="v5-kpi5-item">
          <small>实盘现金 / AI 模型</small>
          <b>¥${Number(k.real_cash || 0).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}</b>
          <span>模拟盘 ¥${Number(k.paper_cash || 0).toLocaleString("zh-CN", { maximumFractionDigits: 0 })} · ${k.active_models_count ?? 0} 个模型</span>
        </div>
      </div>

      <div class="v5-brief-bar">
        <div class="v5-brief-title">
          ✨ AI 总控简报
          <span>${brief ? `最近生成 ${esc(brief.at || "")} · ${esc(brief.model_alias || "")}` : "读取当前指数、情绪、两融与持仓体检生成今日行动定调"}</span>
        </div>
        <div class="v5-brief-actions">
          <button type="button" class="btn btn-secondary btn-sm" id="hubRefreshBtn">↻ 刷新数据</button>
          <button type="button" class="btn btn-secondary btn-sm" id="hubRunPipeBtn">🚀 一键四步投研</button>
          <button type="button" class="btn btn-primary btn-sm" id="hubGenBriefBtn">✨ 生成 AI 简报</button>
        </div>
      </div>
      ${brief && brief.content ? `<div class="v5-brief-out" id="hubBriefBox">${md(brief.content)}</div>` : `<div class="v5-brief-out hidden" id="hubBriefBox"></div>`}

      <div class="v5-hub-grid">
        <div class="v5-hub-col">
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>核心指数强弱对照</h3><span>${esc(brText)}</span></div>
            ${idxRows}
          </section>
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>四步自动投研进度</h3><span>${pipe.finished_at ? `上次 ${esc(pipe.finished_at)}` : "待执行"}</span></div>
            ${pipeHtml}
          </section>
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>组合健康快照</h3><button type="button" class="bw-refresh" data-hub-tab="holdings" data-hub-sub="coach">去持仓体检 →</button></div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
              <div class="v5-pipe-st"><small>实盘手记</small><b style="font-size:15px">${rh.score ?? "--"} 分 · 仓位 ${rh.metrics?.position_pct ?? 0}%</b></div>
              <div class="v5-pipe-st"><small>模拟盘</small><b style="font-size:15px">${ph.score ?? "--"} 分 · 仓位 ${ph.metrics?.position_pct ?? 0}%</b></div>
            </div>
          </section>
        </div>
        <div class="v5-hub-col">
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>需要你处理</h3><span>${todos.length} 项</span></div>
            <div class="v5-todo-list">${todoHtml}</div>
          </section>
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>近 10 日短线情绪曲线</h3><button type="button" class="bw-refresh" data-hub-tab="desk" data-hub-sub="overview">行情详情 →</button></div>
            ${emoSvg}
          </section>
        </div>
      </div>
    </div>`;

    host.querySelectorAll("[data-hub-tab]").forEach((el) => {
      el.addEventListener("click", () => {
        if (typeof switchTab === "function") switchTab(el.dataset.hubTab, el.dataset.hubSub || "");
      });
    });
    document.getElementById("hubRefreshBtn")?.addEventListener("click", () => loadHub(true));
    document.getElementById("hubRunPipeBtn")?.addEventListener("click", () => {
      if (window.spPipeline && typeof window.spPipeline.start === "function") {
        window.spPipeline.start();
      } else if (typeof switchTab === "function") {
        switchTab("recommend", "pool");
      }
    });
    document.getElementById("hubGenBriefBtn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "生成中…";
      try {
        const res = await apiPost("/api/hub/brief", {});
        const box = document.getElementById("hubBriefBox");
        if (res && res.ok) {
          if (box) {
            box.classList.remove("hidden");
            box.innerHTML = md(res.content);
          }
          if (typeof showToast === "function") showToast("今日 AI 总控简报已生成", "ok");
        } else {
          if (typeof showToast === "function") showToast(res?.error || "生成失败，请先配置大模型", "error");
        }
      } catch (err) {
        if (typeof showToast === "function") showToast(err.message || "生成失败", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "✨ 生成 AI 简报";
      }
    });
  }

  async function loadHub(force = false) {
    const host = document.getElementById("tab-hub");
    if (!host) return;
    if (!hubData) host.innerHTML = `<div class="v5-panel muted small">正在聚合指数、短线情绪、两融与持仓体检…</div>`;
    try {
      const res = await apiGet("/api/hub/summary" + (force ? "?refresh=1" : ""));
      if (res && res.ok) renderHub(res);
    } catch {
      host.innerHTML = `<div class="v5-panel muted small">总控台暂时无法拉取数据，请稍后重试。</div>`;
    }
  }

  /* ==================== 个股分析左栏股票切换 + 6卡量化雷达 ==================== */
  function renderChartRail() {
    const rail = document.getElementById("spChartRail");
    if (!rail) return;
    const split = rail.closest(".v5-chart-split");
    if (split) split.classList.toggle("rail-collapsed", railCollapsed);
    const curCode = typeof state !== "undefined" ? state.currentCode : "";
    const kw = railFilter.trim().toLowerCase();
    const filtered = railList.filter((it) => {
      if (!kw) return true;
      return String(it.code || "").toLowerCase().includes(kw) || String(it.name || "").toLowerCase().includes(kw);
    });
    const listHtml = filtered.length
      ? filtered.map((it) => {
          const p = it.pct ?? it.change_pct;
          const pNum = p == null ? null : Number(p);
          const pCls = pNum == null ? "" : pNum > 0 ? "v5-up" : pNum < 0 ? "v5-down" : "";
          const pTxt = pNum == null ? "--" : `${pNum > 0 ? "+" : ""}${pNum.toFixed(2)}%`;
          return `<button type="button" class="v5-rail-item ${it.code === curCode ? "active" : ""}" data-rail-code="${esc(it.code)}">
            <div><b>${esc(it.name || it.code)}</b><small>${esc(it.code)}</small></div>
            <span class="${pCls}">${esc(pTxt)}</span>
          </button>`;
        }).join("")
      : `<div class="muted small" style="padding:12px 8px">暂无匹配标的</div>`;

    rail.innerHTML = `
      <div class="v5-rail-head">
        <b>快捷切换</b>
        <button type="button" class="v5-rail-toggle" id="v5RailToggle" title="${railCollapsed ? "展开列表" : "收起列表"}">${railCollapsed ? "›" : "‹"}</button>
      </div>
      <div class="v5-rail-tabs">
        <button type="button" class="${railMode === "hot" ? "active" : ""}" data-rail-mode="hot">人气股</button>
        <button type="button" class="${railMode === "watch" ? "active" : ""}" data-rail-mode="watch">我的自选</button>
      </div>
      <div class="v5-rail-search"><input type="search" id="v5RailFilter" placeholder="筛代码/名称" value="${esc(railFilter)}"></div>
      <div class="v5-rail-list">${listHtml}</div>
    `;
    document.getElementById("v5RailToggle")?.addEventListener("click", () => {
      railCollapsed = !railCollapsed;
      renderChartRail();
      setTimeout(() => window.dispatchEvent(new Event("resize")), 80);
    });
    rail.querySelectorAll("[data-rail-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        railMode = btn.dataset.railMode;
        loadChartRailData();
      });
    });
    document.getElementById("v5RailFilter")?.addEventListener("input", (e) => {
      railFilter = e.target.value;
      renderChartRail();
      const inp = document.getElementById("v5RailFilter");
      if (inp) { inp.focus(); inp.setSelectionRange(railFilter.length, railFilter.length); }
    });
    rail.querySelectorAll("[data-rail-code]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = btn.dataset.railCode;
        if (!c || typeof loadChartView !== "function") return;
        state.currentCode = c;
        if (typeof persistRoute === "function") persistRoute("chart", c);
        loadChartView(c, state.currentPeriod || "1d", false);
        renderChartRail();
      });
    });
  }

  async function loadChartRailData() {
    try {
      if (railMode === "watch") {
        const r = await apiGet("/api/watchlist");
        railList = (r.items || r.rows || []).map((x) => ({ code: x.code, name: x.name, pct: x.pct ?? x.change_pct }));
      } else {
        const r = await apiGet("/api/hot/stocks?mode=rank");
        railList = (r.items || []).slice(0, 25).map((x) => ({ code: x.code, name: x.name, pct: x.pct ?? x.change_pct }));
      }
    } catch {
      railList = [];
    }
    renderChartRail();
  }

  function renderStockKpi6() {
    const host = document.getElementById("spStockKpiGrid");
    if (!host) return;
    const ana = lastAnalysis;
    const ba = lastAudit && lastAudit.code === ana?.code ? lastAudit : null;
    if (!ana) {
      host.innerHTML = "";
      return;
    }
    const dec = ana.decision || {};
    const ks = ana.kline_studio || {};
    const con = ks.consensus || {};
    const cs = ks.current_state || {};
    const val = (ba && ba.valuation) || {};
    const biz0 = ba && (ba.business_mix || [])[0];
    const sigCls = dec.action === "BUY" ? "v5-up" : dec.action === "SELL" || dec.action === "FORBID" ? "v5-down" : "v5-blue";
    const valCls = val.valuation_grade === "undervalued" ? "v5-down" : val.valuation_grade === "overvalued" ? "v5-up" : "";
    const rfCount = (ba?.red_flags || []).length;
    const yfCount = (ba?.yellow_flags || []).length;
    const rfText = ba ? (rfCount ? `高风险 (${rfCount}红)` : yfCount ? `需留意 (${yfCount}黄)` : "排雷通过") : "读取中…";
    const rfCls = ba ? (rfCount ? "v5-up" : yfCount ? "v5-amber" : "v5-down") : "";

    host.innerHTML = `
      <div class="v5-kpi6-card"><small>综合信号</small><b class="${sigCls}">${esc(dec.badge || "观望")}</b><span>${esc(dec.headline || "按纪律等待买点")}</span></div>
      <div class="v5-kpi6-card"><small>趋势结构</small><b>${esc(dec.trend || "震荡")}</b><span>${esc(cs.label || "状态待识别")}</span></div>
      <div class="v5-kpi6-card"><small>8 指标共振</small><b class="v5-blue">${esc(con.verdict || "中性")}</b><span>多 ${con.bull ?? 0} / 中 ${con.neutral ?? 0} / 空 ${con.bear ?? 0}</span></div>
      <div class="v5-kpi6-card"><small>买方估值锚</small><b class="${valCls}">${esc(val.valuation_label || "读取中…")}</b><span>${esc(val.company_type_label || "")}${val.metrics?.[0] ? ` · ${val.metrics[0].label} ${val.metrics[0].value}` : ""}</span></div>
      <div class="v5-kpi6-card"><small>基本面排雷</small><b class="${rfCls}">${esc(rfText)}</b><span>拐点：${esc(ba?.inflection_label || "待核")}</span></div>
      <div class="v5-kpi6-card"><small>主营背景</small><b>${esc(biz0?.item_name || val.industry || (ana.is_etf ? "场内指数 ETF" : "待补"))}</b><span>${biz0 ? `营收占比 ${biz0.revenue_pct ?? "--"}%` : esc(val.industry || "以行业/成分为准")}</span></div>
    `;
  }

  /* ==================== AI 对话工作台 ==================== */
  function renderChat() {
    const host = document.getElementById("tab-chat");
    if (!host) return;
    const cur = chatSessions.find((s) => s.id === activeChatId) || null;
    const sessHtml = chatSessions.length
      ? chatSessions.map((s) => `
          <div class="v5-chat-item ${s.id === activeChatId ? "active" : ""}" data-chat-id="${esc(s.id)}">
            <span>${esc(s.title || "未命名对话")}</span>
            <button type="button" class="v5-chat-del" data-chat-del="${esc(s.id)}" title="删除对话">×</button>
          </div>`).join("")
      : `<div class="muted small" style="padding:10px 6px">暂无历史对话</div>`;

    const msgsHtml = cur && (cur.messages || []).length
      ? cur.messages.map((m) => `
          <div class="v5-msg ${m.role === "user" ? "user" : "assistant"}">
            <div class="v5-msg-meta">${m.role === "user" ? `你${m.context_label ? ` · 附带：${esc(m.context_label)}` : ""}` : `AI 助手${m.model_alias ? ` · ${esc(m.model_alias)}` : ""}`} · ${esc(String(m.at || "").slice(11, 16))}</div>
            <div>${m.role === "user" ? esc(m.content).replace(/\n/g, "<br>") : md(m.content)}</div>
          </div>`).join("")
      : `<div class="v5-chat-welcome">
          <h2>今天想一起研究什么？</h2>
          <p>支持一键附带今日大盘情绪、你的实盘/模拟持仓体检，或任意个股 K 线与买方估值锚。</p>
          <div class="v5-chat-prompts">
            <button type="button" class="v5-chat-prompt" data-chat-q="结合今天的指数、涨停情绪和昨日涨停溢价，给我一个明天开盘前的防守与仓位计划。">结合今天的大盘与短线情绪，给我明天开盘前的仓位与防守计划</button>
            <button type="button" class="v5-chat-prompt" data-chat-q="检查我当前实盘与模拟盘持仓的集中度、止损覆盖率，告诉我最先应该处理哪一只。">体检我当前实盘和模拟盘持仓，先处理哪一只风险最大？</button>
            <button type="button" class="v5-chat-prompt" data-chat-q="帮我对比高研发成长股（PS/研发/净现金）与高股息银行股（PB/PE/股息率）在当前偏冷环境下的选股思路。">对比高研发成长股与高股息银行股在偏冷环境下的选股框架</button>
            <button type="button" class="v5-chat-prompt" data-chat-q="给我列一份 5 分钟收盘复盘清单，区分客观事实、明日验证条件和绝对不要做的事。">生成一份 5 分钟收盘复盘清单（事实 / 预期 / 验证条件）</button>
          </div>
        </div>`;

    const modelOpts = chatModels.length
      ? chatModels.map((m) => `<option value="${esc(m.id)}" ${m.is_default ? "selected" : ""}>${esc(m.alias)} · ${esc(m.model)}</option>`).join("")
      : `<option value="">未配置模型（请先前往系统设置）</option>`;
    const curCode = (typeof state !== "undefined" && state.currentCode) || "600030";

    host.innerHTML = `<div class="v5-chat-wrap">
      <aside class="v5-chat-aside">
        <div class="v5-chat-aside-head">
          <b>对话记录</b>
          <button type="button" class="btn btn-secondary btn-sm" id="chatNewBtn">+ 新建</button>
        </div>
        <div class="v5-chat-list">${sessHtml}</div>
      </aside>
      <section class="v5-chat-main">
        <div class="v5-chat-scroll" id="chatScrollBox">${msgsHtml}</div>
        <div class="v5-chat-composer">
          <textarea id="chatInput" placeholder="输入问题（Enter 发送，Shift + Enter 换行）…"></textarea>
          <div class="v5-chat-bar">
            <div class="v5-chat-controls">
              <select id="chatCtxSel" aria-label="附带上下文">
                <option value="none">不附带实时数据</option>
                <option value="market" selected>附带今日大盘与情绪</option>
                <option value="portfolio">附带我的持仓体检</option>
                <option value="stock:${esc(curCode)}">附带当前个股 ${esc(curCode)}</option>
              </select>
              <select id="chatModelSel" aria-label="选择大模型">${modelOpts}</select>
            </div>
            <button type="button" class="btn btn-primary btn-sm" id="chatSendBtn" ${chatSending ? "disabled" : ""}>${chatSending ? "思考中…" : "发送"}</button>
          </div>
        </div>
      </section>
    </div>`;

    const scBox = document.getElementById("chatScrollBox");
    if (scBox) scBox.scrollTop = scBox.scrollHeight;

    document.getElementById("chatNewBtn")?.addEventListener("click", () => {
      activeChatId = "";
      renderChat();
      document.getElementById("chatInput")?.focus();
    });
    host.querySelectorAll("[data-chat-id]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("[data-chat-del]")) return;
        activeChatId = row.dataset.chatId;
        renderChat();
      });
    });
    host.querySelectorAll("[data-chat-del]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const sid = btn.dataset.chatDel;
        await apiDelete("/api/chat/sessions/" + encodeURIComponent(sid));
        chatSessions = chatSessions.filter((s) => s.id !== sid);
        if (activeChatId === sid) activeChatId = "";
        renderChat();
      });
    });
    host.querySelectorAll("[data-chat-q]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const inp = document.getElementById("chatInput");
        if (inp) {
          inp.value = btn.dataset.chatQ;
          sendChat();
        }
      });
    });
    document.getElementById("chatSendBtn")?.addEventListener("click", sendChat);
    document.getElementById("chatInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendChat();
      }
    });
  }

  async function sendChat() {
    if (chatSending) return;
    const inp = document.getElementById("chatInput");
    const msg = (inp?.value || "").trim();
    if (!msg) return;
    const modelId = document.getElementById("chatModelSel")?.value || "";
    const attachCtx = document.getElementById("chatCtxSel")?.value || "none";
    chatSending = true;
    const btn = document.getElementById("chatSendBtn");
    if (btn) { btn.disabled = true; btn.textContent = "思考中…"; }
    try {
      const res = await apiPost("/api/chat/send", {
        session_id: activeChatId,
        message: msg,
        model_id: modelId,
        attach_context: attachCtx,
      });
      if (res && res.ok && res.session) {
        activeChatId = res.session.id;
        chatSessions = [res.session, ...chatSessions.filter((s) => s.id !== res.session.id)];
        chatSending = false;
        renderChat();
      } else {
        throw new Error(res?.error || "发送失败");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(err.message || "发送失败", "error");
      chatSending = false;
      if (btn) { btn.disabled = false; btn.textContent = "发送"; }
    }
  }

  async function loadChat() {
    try {
      const r = await apiGet("/api/chat/sessions");
      if (r && r.ok) {
        chatSessions = r.sessions || [];
        chatModels = r.models || [];
        if (!activeChatId && chatSessions.length) activeChatId = chatSessions[0].id;
      }
    } catch {}
    renderChat();
  }

  /* ==================== 全局联动 ==================== */
  window.workbenchV5 = { loadHub, loadChat, loadChartRailData };

  window.addEventListener("pilot-nav", (e) => {
    const tab = e.detail?.tab || (typeof state !== "undefined" ? state.activeTab : "hub");
    syncPageHeader(tab);
    if (tab === "chart" && !railList.length) loadChartRailData();
  });

  window.addEventListener("pilot-chart-analysis", (e) => {
    lastAnalysis = e.detail || null;
    renderStockKpi6();
  });

  window.addEventListener("pilot-buyer-audit", (e) => {
    lastAudit = e.detail || null;
    renderStockKpi6();
  });

  document.addEventListener("pilot-ready", () => {
    bindSidebar();
    const tab = typeof state !== "undefined" ? state.activeTab : "hub";
    syncPageHeader(tab);
    if (tab === "hub") loadHub(false);
    else if (tab === "chart") loadChartRailData();
    else if (tab === "chat") loadChat();
  });
})();
