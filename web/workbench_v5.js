/* Stock Pilot v5.0 — 左侧导航、AI总控台、个股左栏雷达与 AI 对话工作台 */
(() => {
  const esc = (v) => (typeof escapeHtml === "function" ? escapeHtml(String(v ?? "")) : String(v ?? ""));
  function _fallbackMarkdown(raw) {
    const inline = (s) => esc(s)
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
    const lines = String(raw || "").split(/\r?\n/);
    const out = [];
    let inUl = false;
    let inOl = false;
    const close = () => {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (inOl) { out.push("</ol>"); inOl = false; }
    };
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) { close(); continue; }
      if (/^---+$/.test(line)) { close(); out.push("<hr>"); continue; }
      const mh = line.match(/^(#{1,4})\s+(.+)$/);
      if (mh) { close(); out.push(`<h4 class="coach-h">${inline(mh[2])}</h4>`); continue; }
      if (/^[-*•]\s+/.test(line)) {
        if (inOl) { out.push("</ol>"); inOl = false; }
        if (!inUl) { out.push("<ul>"); inUl = true; }
        out.push(`<li>${inline(line.replace(/^[-*•]\s+/, ""))}</li>`);
        continue;
      }
      if (/^\d+[.)、]\s+/.test(line)) {
        if (inUl) { out.push("</ul>"); inUl = false; }
        if (!inOl) { out.push("<ol>"); inOl = true; }
        out.push(`<li>${inline(line.replace(/^\d+[.)、]\s+/, ""))}</li>`);
        continue;
      }
      close();
      out.push(`<p>${inline(line)}</p>`);
    }
    close();
    return out.join("");
  }

  const md = (txt) => {
    const s = String(txt || "");
    if (typeof window.formatAiMarkdown === "function") return window.formatAiMarkdown(s);
    return _fallbackMarkdown(s);
  };

  const PAGE_META = {
    hub: ["概览", "大盘态势、实盘与模拟盘资产盈亏、短线情绪与四步投研进度"],
    pipeline: ["一键投研", "四步自动投研（行情→选股→个股→计划），每次运行完整留档回看"],
    chat: ["AI 对话", "附带今日大盘、持仓体检或个股估值锚，与已配置大模型持续研究"],
    desk: ["行情总览", "核心指数、资金流向、龙虎榜、热门题材、公司公告与政策情报"],
    boards: ["短线连板", "10日短线情绪时间轴、昨日涨停反馈、连板梯队与涨停板块排行"],
    themes: ["趋势题材雷达", "炒作主线、趋势热度、主线个股梯队与等权指数 K 线联动工作台"],
    recommend: ["策略选股", "统一选股池、45条投研提示词、多模型交叉验证与推荐台账"],
    chart: ["个股分析", "K线买卖点提示、6卡量化雷达、买方排雷与分类型估值锚"],
    plan: ["实盘计划", "实盘半自动条件单工作台、资金分配与券商模板导出"],
    holdings: ["持仓巡检", "实盘手记、模拟盘自动交易、组合体检与一键调仓"],
    review: ["交易复盘", "收盘复盘、成交台账、回测可信度与数据能力矩阵"],
    tasks: ["任务执行", "全系统定时任务分类总览、实时执行情况、下次执行时间与详细运行日志"],
  };

  let hubData = null;
  let hubHealthBook = null;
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

  /* ==================== 概览 ==================== */
  function _fmtMoney(v, digits = 2) {
    const n = Number(v || 0);
    return "¥" + n.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }
  function _fmtSignedMoney(v) {
    const n = Number(v || 0);
    return (n > 0 ? "+" : n < 0 ? "-" : "") + "¥" + Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function _pnlCls(v) {
    const n = Number(v || 0);
    return n > 0 ? "v5-up" : n < 0 ? "v5-down" : "";
  }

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

    const em = d.emotion || {};
    const emoSvg = typeof window.renderEmotionSvgChart === "function"
      ? window.renderEmotionSvgChart(em.days || [], { id: "hub", width: 420, height: 150 })
      : "";

    const pipe = d.latest_pipeline || {};
    const stages = pipe.stages || [];
    const pipeHtml = stages.length
      ? `<div class="v5-pipe-stages">${stages.map((st, i) => `
          <div class="v5-pipe-st">
            <small>第 ${i + 1} 步 · ${esc(st.status === "done" ? "已完成" : st.status === "running" ? "运行中" : st.status === "failed" ? "失败" : "待执行")}</small>
            <b title="${esc(st.summary || st.title || "")}">${esc(st.summary || st.title || "—")}</b>
          </div>`).join("")}</div>`
      : `<div class="muted small">尚未运行四步递进投研流水线，点击上方「一键四步投研」即可按行情→选股→个股→计划自动跑完。</div>`;

    const brief = d.latest_brief;
    const ro = d.real_overview || {};
    const po = d.paper_overview || {};
    const rHoldings = ro.holdings || [];
    const pHoldings = po.holdings || [];
    const pOrders = po.recent_orders || [];

    const renderHoldList = (rows, emptyTxt) => {
      if (!rows.length) return `<div class="v5-book-empty">${emptyTxt}</div>`;
      return `<div class="v5-book-list">${rows.map((h) => `
        <button type="button" class="v5-book-row" data-hub-code="${esc(h.code)}">
          <div class="v5-br-name">
            <b>${esc(h.name)}</b>
            <small>${esc(h.code)} · ${h.qty} 股${h.stop_loss > 0 ? ` · 止损 ¥${Number(h.stop_loss).toFixed(3)}` : ""}</small>
          </div>
          <div class="v5-br-px">
            <b>¥${Number(h.price || 0).toFixed(3)}</b>
            <small class="${_pnlCls(h.pnl)}">${_fmtSignedMoney(h.pnl)} (${Number(h.pnl_pct || 0) >= 0 ? "+" : ""}${Number(h.pnl_pct || 0).toFixed(2)}%)</small>
          </div>
        </button>`).join("")}</div>`;
    };

    const recentOrderHtml = pOrders.length
      ? `<div class="v5-book-recent"><strong>最近成交：</strong>${pOrders.slice(0, 2).map((o) => {
          const pnlTxt = o.net_pnl != null ? ` <span class="${_pnlCls(o.net_pnl)}">${_fmtSignedMoney(o.net_pnl)}</span>` : "";
          return `<span>${esc(String(o.at || "").slice(5, 16))} ${o.side === "SELL" ? "卖" : "买"} ${esc(o.name)} ${o.qty}股 @ ¥${Number(o.price || 0).toFixed(3)}${pnlTxt}</span>`;
        }).join(" · ")}</div>`
      : "";

    const idxUp = indices.filter((x) => Number(x.pct) > 0).length;
    const idxDown = indices.filter((x) => Number(x.pct) < 0).length;
    const brUp = Number(d.breadth?.up || 0);
    const brDown = Number(d.breadth?.down || 0);
    const brText = (brUp || brDown)
      ? `涨 ${brUp} / 平 ${d.breadth?.flat ?? 0} / 跌 ${brDown}`
      : `核心指数：${idxUp} 涨 / ${idxDown} 跌`;

    const realEq = ro.total_equity != null ? ro.total_equity : (k.real_equity ?? k.real_cash ?? 0);
    const paperEq = po.total_equity != null ? po.total_equity : (k.paper_equity ?? k.paper_cash ?? 0);

    // ==================== 1. 市场温度 ====================
    const mt = d.market_temp || {};
    const mtScore = Math.max(0, Math.min(100, Number(mt.score ?? 50)));
    const mtTone = String(mt.tone || "neutral");
    const mtLabel = String(mt.label || "震荡修复");
    const mtBasis = String(mt.basis || "情绪/指数/两融综合");
    const mtBrTxt = mt.breadth_available && (mt.up || mt.down)
      ? `涨 ${mt.up} / 跌 ${mt.down}`
      : `${mt.idx_up ?? idxUp} 涨 / ${mt.idx_down ?? idxDown} 跌`;
    const mtBrSub = mt.breadth_available && (mt.up || mt.down)
      ? `平 ${mt.flat ?? 0} 家`
      : "核心指数涨跌比";
    const mtYpVal = mt.yesterday_premium_pct != null ? Number(mt.yesterday_premium_pct) : null;
    const mtYpCls = mtYpVal == null ? "" : mtYpVal > 0 ? "v5-up" : mtYpVal < 0 ? "v5-down" : "";
    const mtMg5 = mt.margin_trend_5d_yi != null ? Number(mt.margin_trend_5d_yi) : null;
    const mtMgCls = mtMg5 == null ? "" : mtMg5 > 0 ? "v5-up" : mtMg5 < 0 ? "v5-down" : "";

    const marketTempHtml = `<section class="v5-panel v5-temp-card">
      <div class="v5-panel-head">
        <div class="v5-insight-title">
          <h3>市场温度</h3>
          <span class="v5-temp-pill is-${esc(mtTone)}">${esc(mtLabel)}</span>
        </div>
        <span class="v5-basis-tag">${esc(mtBasis)}</span>
      </div>
      <div class="v5-temp-hero">
        <div class="v5-temp-score"><b>${mtScore}</b><small>/ 100</small></div>
        <div class="v5-temp-gauge">
          <div class="v5-temp-bar"><i class="v5-temp-dot is-${esc(mtTone)}" style="left:${mtScore}%"></i></div>
          <div class="v5-temp-scale"><span>冰点 0</span><span>偏冷 26</span><span>震荡 50</span><span>偏暖 75</span><span>亢奋 100</span></div>
        </div>
      </div>
      <div class="v5-temp-grid4">
        <div class="v5-temp-tile">
          <small>${mt.breadth_available ? "涨跌广度" : "指数广度"}</small>
          <b>${esc(mtBrTxt)}</b>
          <span>${esc(mtBrSub)}</span>
        </div>
        <div class="v5-temp-tile">
          <small>涨停 / 晋级率</small>
          <b>${mt.limit_up ?? k.limit_up ?? "--"} 家</b>
          <span>晋级 ${mt.promotion_rate_pct != null ? mt.promotion_rate_pct + "%" : (k.promotion_rate_pct != null ? k.promotion_rate_pct + "%" : "--")}</span>
        </div>
        <div class="v5-temp-tile">
          <small>昨涨停溢价</small>
          <b class="${mtYpCls}">${mtYpVal != null ? `${mtYpVal > 0 ? "+" : ""}${mtYpVal.toFixed(2)}%` : "--"}</b>
          <span>${mt.positive_ratio_pct != null ? `红盘率 ${Number(mt.positive_ratio_pct).toFixed(0)}%` : esc(mt.emotion_label || "")}</span>
        </div>
        <div class="v5-temp-tile">
          <small>两融 5日趋势</small>
          <b class="${mtMgCls}">${mtMg5 != null ? `${mtMg5 > 0 ? "+" : ""}${mtMg5.toFixed(1)} 亿` : "--"}</b>
          <span>${mt.margin_balance_yi != null ? `余额 ${Number(mt.margin_balance_yi).toFixed(0)} 亿` : esc(mt.margin_label || "待核")}</span>
        </div>
      </div>
    </section>`;

    // ==================== 2. 持仓健康 ====================
    const rh = d.real_health || {};
    const ph = d.paper_health || {};
    const paperHoldCnt = Number((ph.metrics || {}).holding_count ?? po.holding_count ?? 0);
    const realHoldCnt = Number((rh.metrics || {}).holding_count ?? ro.holding_count ?? 0);
    if (!hubHealthBook) {
      hubHealthBook = paperHoldCnt > 0 ? "paper" : (realHoldCnt > 0 ? "real" : "paper");
    }
    const activeBook = hubHealthBook === "real" ? "real" : "paper";
    const hObj = activeBook === "real" ? rh : ph;
    const hMetrics = hObj.metrics || {};
    const hScore = hObj.score != null ? Number(hObj.score) : 100;
    const hGrade = String(hObj.grade || (Number(hMetrics.holding_count || 0) <= 0 ? "empty" : (hScore >= 80 ? "healthy" : hScore >= 60 ? "caution" : "danger")));
    const hGradeMap = { healthy: "健康", good: "健康", caution: "注意", warn: "注意", warning: "注意", danger: "风险偏高", empty: "空仓" };
    const hGradeCls = hGrade === "healthy" || hGrade === "good"
      ? "healthy"
      : (hGrade === "empty" ? "empty" : (hGrade === "danger" ? "danger" : "caution"));
    const hGradeLabel = hGradeMap[hGrade] || (hScore >= 80 ? "健康" : hScore >= 60 ? "注意" : "风险偏高");
    const hWarns = Array.isArray(hObj.warnings) ? hObj.warnings.filter(Boolean).slice(0, 3) : [];
    const hSugs = Array.isArray(hObj.suggestions) ? hObj.suggestions.filter(Boolean).slice(0, 2) : [];

    const healthWarnsHtml = hWarns.length
      ? `<div class="v5-health-warns">${hWarns.map((w) => `<div class="v5-health-warn">⚠ ${esc(w)}</div>`).join("")}</div>`
      : `<div class="v5-health-ok">${hGradeCls === "empty" ? "当前账本空仓，风险敞口为零，可结合选股信号与市场温度择机轻仓试错。" : "✓ 当前仓位、集中度与止损保护均处于健康区间。"}</div>`;
    const healthTipsHtml = hSugs.length
      ? `<div class="v5-health-tips">${hSugs.map((s) => `<div class="v5-health-tip">💡 ${esc(s)}</div>`).join("")}</div>`
      : "";

    const healthCardHtml = `<section class="v5-panel v5-health-card">
      <div class="v5-panel-head">
        <div class="v5-insight-title">
          <h3>持仓健康</h3>
          <div class="v5-health-tabs">
            <button type="button" class="${activeBook === "paper" ? "active" : ""}" data-hub-health-book="paper">模拟盘 ${ph.score ?? "--"}分</button>
            <button type="button" class="${activeBook === "real" ? "active" : ""}" data-hub-health-book="real">实盘 ${rh.score ?? "--"}分</button>
          </div>
        </div>
        <button type="button" class="bw-refresh" data-hub-tab="holdings" data-hub-sub="coach">去体检 →</button>
      </div>
      <div class="v5-health-banner">
        <div class="v5-health-score is-${esc(hGradeCls)}"><b>${hScore}</b><span>${esc(hGradeLabel)}</span></div>
        <div class="v5-health-summary">
          <b>${activeBook === "real" ? "实盘账本" : "模拟盘账本"} · ${Number(hMetrics.holding_count || 0)} 只持仓</b>
          <p>${esc(hObj.summary || (hGradeCls === "empty" ? "暂无持仓风险暴露，等待符合纪律的信号。" : "已完成仓位、集中度与止损覆盖四维体检。"))}</p>
        </div>
      </div>
      <div class="v5-health-grid4">
        <div class="v5-temp-tile">
          <small>总仓位</small>
          <b>${hMetrics.position_pct != null ? `${Number(hMetrics.position_pct).toFixed(1)}%` : "0.0%"}</b>
          <span>权益占总资产比</span>
        </div>
        <div class="v5-temp-tile">
          <small>最大单票</small>
          <b>${hMetrics.max_single_pct != null ? `${Number(hMetrics.max_single_pct).toFixed(1)}%` : "0.0%"}</b>
          <span>单只最高权重</span>
        </div>
        <div class="v5-temp-tile">
          <small>止损覆盖</small>
          <b>${hMetrics.stop_coverage_pct != null ? `${Number(hMetrics.stop_coverage_pct).toFixed(0)}%` : "100%"}</b>
          <span>已设止损比例</span>
        </div>
        <div class="v5-temp-tile">
          <small>集中度 / 极端回撤</small>
          <b>${hMetrics.top_bucket_pct != null ? `${Number(hMetrics.top_bucket_pct).toFixed(1)}%` : "0.0%"}</b>
          <span title="${esc(hMetrics.top_bucket || "")}">${hMetrics.top_bucket ? esc(hMetrics.top_bucket) : "行业"} · 止损回撤 ${hMetrics.worst_loss_pct != null ? `${Number(hMetrics.worst_loss_pct).toFixed(2)}%` : "0%"}</span>
        </div>
      </div>
      ${healthWarnsHtml}
      ${healthTipsHtml}
    </section>`;

    // ==================== 3. 题材涨跌 ====================
    const tm = d.theme_movers || {};
    const tmGainers = Array.isArray(tm.gainers) ? tm.gainers : [];
    const tmLosers = Array.isArray(tm.losers) ? tm.losers : [];
    const tmMaxAbs = Math.max(
      1,
      ...[...tmGainers, ...tmLosers].map((x) => Math.abs(Number(x.change_pct) || 0)),
    );
    const renderMoverList = (rows, dir) => {
      if (!rows.length) {
        return `<div class="v5-book-empty">${dir === "up" ? "暂未拉取到领涨题材数据" : "暂未拉取到领跌题材数据"}</div>`;
      }
      return rows.map((x) => {
        const cp = Number(x.change_pct) || 0;
        const flowYi = Number(x.net_inflow_yi) || 0;
        const w = Math.max(6, Math.round((Math.abs(cp) / tmMaxAbs) * 100));
        const isUp = dir === "up";
        const pctCls = cp > 0 ? "v5-up" : cp < 0 ? "v5-down" : "";
        const flowCls = flowYi > 0 ? "v5-up" : flowYi < 0 ? "v5-down" : "";
        return `<button type="button" class="v5-mover-row" data-hub-tab="themes" data-hub-sub="">
          <div class="v5-mover-info">
            <b>${esc(x.name)}</b>
            <small>${esc(x.kind || "概念")} · 净流 <em class="${flowCls}">${flowYi > 0 ? "+" : ""}${flowYi.toFixed(2)}亿</em></small>
          </div>
          <div class="v5-mover-bar-wrap">
            <div class="v5-mover-bar"><i class="${isUp ? "is-up" : "is-down"}" style="width:${w}%"></i></div>
          </div>
          <span class="v5-mover-pct ${pctCls}">${cp > 0 ? "+" : ""}${cp.toFixed(2)}%</span>
        </button>`;
      }).join("");
    };
    const tmCountBadge = (tm.up_count || tm.down_count)
      ? `<span class="v5-movers-count"><i class="v5-up">涨 ${tm.up_count ?? 0}</i> / <i class="v5-down">跌 ${tm.down_count ?? 0}</i></span>`
      : "";
    const themeMoversHtml = `<section class="v5-panel v5-movers-card">
      <div class="v5-panel-head">
        <div class="v5-insight-title">
          <h3>题材涨跌</h3>
          ${tmCountBadge}
          ${tm.source ? `<span class="v5-basis-tag">${esc(tm.source)}${tm.updated_at ? ` · ${esc(String(tm.updated_at).slice(5, 16))}` : ""}</span>` : ""}
        </div>
        <button type="button" class="bw-refresh" data-hub-tab="themes" data-hub-sub="">趋势题材 →</button>
      </div>
      <div class="v5-movers-grid">
        <div class="v5-movers-col">
          <div class="v5-movers-sub"><span class="v5-dot-up"></span><b>领涨题材 Top 5</b></div>
          ${renderMoverList(tmGainers, "up")}
        </div>
        <div class="v5-movers-col">
          <div class="v5-movers-sub"><span class="v5-dot-down"></span><b>领跌题材 Top 5</b></div>
          ${renderMoverList(tmLosers, "down")}
        </div>
      </div>
    </section>`;

    host.innerHTML = `<div class="v5-hub">
      <div class="v5-kpi5">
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
          <small>实盘总资产</small>
          <b>${_fmtMoney(realEq, 0)}</b>
          <span class="${_pnlCls(ro.total_pnl)}">${_fmtSignedMoney(ro.total_pnl)} · 仓位 ${ro.position_pct ?? 0}%</span>
        </div>
        <div class="v5-kpi5-item">
          <small>模拟盘净值</small>
          <b>${_fmtMoney(paperEq, 0)}</b>
          <span class="${_pnlCls(po.total_pnl)}">${_fmtSignedMoney(po.total_pnl)}${po.win_rate_pct != null ? ` · 胜率 ${po.win_rate_pct}%` : ` · ${k.active_models_count ?? 0} 模型`}</span>
        </div>
      </div>

      <div class="v5-brief-bar">
        <div class="v5-brief-title">
          ✨ AI 市场简报
          <span>${brief ? `最近生成 ${esc(brief.at || "")} · ${esc(brief.model_alias || "")}` : "读取当前指数、情绪、两融与持仓体检生成今日行动定调"}</span>
        </div>
        <div class="v5-brief-actions">
          <button type="button" class="btn btn-secondary btn-sm" id="hubRefreshBtn">↻ 刷新数据</button>
          <button type="button" class="btn btn-secondary btn-sm" id="hubRunPipeBtn">🚀 一键四步投研</button>
          ${brief && brief.content ? `<button type="button" class="btn btn-secondary btn-sm" id="hubViewBriefBtn">📄 查看简报</button>` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="hubGenBriefBtn">✨ 生成 AI 简报</button>
        </div>
      </div>

      <div class="v5-books-grid">
        <section class="v5-book-card">
          <div class="v5-book-head">
            <div>
              <h3>实盘概览</h3>
              <span class="small muted">手工记账 · ${ro.holding_count ?? 0} 只持仓${ro.active_plans_count ? ` · 今日 ${ro.active_plans_count} 条计划` : ""}</span>
            </div>
            <div style="display:flex;align-items:center;gap:6px">
              <span class="bw-pill is-soft">健康 ${ro.health_score ?? "--"} 分</span>
              <button type="button" class="bw-refresh" data-hub-tab="plan" data-hub-sub="execute">实盘计划 →</button>
            </div>
          </div>
          <div class="v5-book-kpis">
            <div><small>总资产</small><b>${_fmtMoney(realEq)}</b></div>
            <div><small>累计盈亏</small><b class="${_pnlCls(ro.total_pnl)}">${_fmtSignedMoney(ro.total_pnl)}</b><em>${Number(ro.total_pnl_pct || 0) >= 0 ? "+" : ""}${Number(ro.total_pnl_pct || 0).toFixed(2)}%</em></div>
            <div><small>可用现金</small><b>${_fmtMoney(ro.cash ?? k.real_cash ?? 0)}</b></div>
            <div><small>持仓市值 / 仓位</small><b>${_fmtMoney(ro.market_value ?? 0)}</b><em>仓位 ${ro.position_pct ?? 0}%</em></div>
          </div>
          ${renderHoldList(rHoldings, `当前空仓 · 可用现金 ${_fmtMoney(ro.cash ?? k.real_cash ?? 0)}，可前往「实盘计划」核对参考单。`)}
          <div class="v5-book-foot">
            <span class="small muted">本金 ${_fmtMoney(ro.deposited_capital ?? ro.cash ?? 0)}</span>
            <button type="button" class="v6-th-link" data-hub-tab="holdings" data-hub-sub="coach">持仓巡检与记账 ›</button>
          </div>
        </section>

        <section class="v5-book-card">
          <div class="v5-book-head">
            <div>
              <h3>模拟盘概览</h3>
              <span class="small muted">${po.holding_count ?? 0} 只持仓 · ${po.active_conditions ?? 0} 条保护单</span>
            </div>
            <div style="display:flex;align-items:center;gap:6px">
              <span class="bw-pill ${po.auto_enabled ? "is-good" : "is-caution"}">${po.auto_enabled ? "自动托管中" : "已暂停"}</span>
              <button type="button" class="bw-refresh" data-hub-tab="holdings" data-hub-sub="automation">模拟托管 →</button>
            </div>
          </div>
          <div class="v5-book-kpis">
            <div><small>总净值</small><b>${_fmtMoney(paperEq)}</b></div>
            <div><small>累计盈亏</small><b class="${_pnlCls(po.total_pnl)}">${_fmtSignedMoney(po.total_pnl)}</b><em>${Number(po.total_pnl_pct || 0) >= 0 ? "+" : ""}${Number(po.total_pnl_pct || 0).toFixed(2)}%</em></div>
            <div><small>可用现金</small><b>${_fmtMoney(po.cash ?? k.paper_cash ?? 0)}</b></div>
            <div><small>胜率 / 已平仓</small><b>${po.win_rate_pct != null ? `${po.win_rate_pct}%` : "--"}</b><em>${po.closed_trades ? `${po.win_trades}/${po.closed_trades} 笔 · 已实现 ${_fmtSignedMoney(po.realized_pnl)}` : "待平仓统计"}</em></div>
          </div>
          ${renderHoldList(pHoldings, `当前空仓 · 可用现金 ${_fmtMoney(po.cash ?? k.paper_cash ?? 0)}，自动巡检扫描买点中。`)}
          ${recentOrderHtml}
          <div class="v5-book-foot">
            <span class="small muted">初始本金 ${_fmtMoney(po.initial_cash ?? 10000)} · 健康 ${po.health_score ?? "--"} 分</span>
            <button type="button" class="v6-th-link" data-hub-tab="review" data-hub-sub="overview">查看交易复盘 ›</button>
          </div>
        </section>
      </div>

      <div class="v5-insight-grid">
        ${marketTempHtml}
        ${healthCardHtml}
      </div>

      ${themeMoversHtml}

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
        </div>
        <div class="v5-hub-col">
          <section class="v5-panel">
            <div class="v5-panel-head"><h3>近 10 日短线情绪曲线</h3><button type="button" class="bw-refresh" data-hub-tab="boards" data-hub-sub="">短线连板 →</button></div>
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
    host.querySelectorAll("[data-hub-health-book]").forEach((el) => {
      el.addEventListener("click", () => {
        hubHealthBook = el.dataset.hubHealthBook;
        if (hubData) renderHub(hubData);
      });
    });
    host.querySelectorAll("[data-hub-code]").forEach((el) => {
      el.addEventListener("click", () => {
        if (typeof state !== "undefined") state.currentCode = el.dataset.hubCode;
        if (typeof switchTab === "function") switchTab("chart");
      });
    });
    document.getElementById("hubRefreshBtn")?.addEventListener("click", () => loadHub(true));
    document.getElementById("hubRunPipeBtn")?.addEventListener("click", () => {
      if (typeof switchTab === "function") switchTab("pipeline");
    });
    document.getElementById("hubViewBriefBtn")?.addEventListener("click", () => {
      if (brief && brief.content) openHubBriefModal({ brief });
    });
    document.getElementById("hubGenBriefBtn")?.addEventListener("click", () => generateAndShowHubBrief());
  }

  let _hubBriefModal = null;
  let _hubBriefGenerating = false;

  function closeHubBriefModal() {
    if (_hubBriefModal) _hubBriefModal.classList.add("hidden");
  }

  function ensureHubBriefModal() {
    if (_hubBriefModal) return _hubBriefModal;
    const modal = document.createElement("div");
    modal.id = "hubBriefModal";
    modal.className = "v5-brief-modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "hubBriefModalTitle");
    modal.innerHTML = `
      <div class="v5-brief-backdrop" data-brief-close="1"></div>
      <div class="v5-brief-dialog">
        <div class="v5-brief-mhead">
          <div>
            <h3 id="hubBriefModalTitle">✨ AI 市场简报</h3>
            <small id="hubBriefModalMeta">读取指数、短线情绪、两融与持仓体检生成今日行动定调</small>
          </div>
          <button type="button" class="v5-brief-close" data-brief-close="1" aria-label="关闭弹窗">×</button>
        </div>
        <div class="v5-brief-mbody v5-brief-out" id="hubBriefModalBody"></div>
        <div class="v5-brief-mfoot">
          <span class="small muted">仅供投研参考，不构成投资建议</span>
          <div style="display:flex;gap:8px;align-items:center">
            <button type="button" class="btn btn-secondary btn-sm" id="hubBriefRegenBtn">↻ 重新生成</button>
            <button type="button" class="btn btn-primary btn-sm" data-brief-close="1">关闭</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", (e) => {
      if (e.target.closest("[data-brief-close]")) closeHubBriefModal();
    });
    modal.querySelector("#hubBriefRegenBtn")?.addEventListener("click", () => {
      generateAndShowHubBrief();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && _hubBriefModal && !_hubBriefModal.classList.contains("hidden")) {
        closeHubBriefModal();
      }
    });
    _hubBriefModal = modal;
    return modal;
  }

  function openHubBriefModal({ brief = null, loading = false, error = "" } = {}) {
    const modal = ensureHubBriefModal();
    const metaEl = modal.querySelector("#hubBriefModalMeta");
    const bodyEl = modal.querySelector("#hubBriefModalBody");
    const regenBtn = modal.querySelector("#hubBriefRegenBtn");
    modal.classList.remove("hidden");
    if (loading) {
      if (metaEl) metaEl.textContent = "正在汇总最新行情、情绪、两融与持仓体检…";
      if (bodyEl) bodyEl.innerHTML = `<div class="v5-brief-loading">🤖 正在调用大模型生成今日市场简报，请稍候…</div>`;
      if (regenBtn) { regenBtn.disabled = true; regenBtn.textContent = "生成中…"; }
      return;
    }
    if (regenBtn) { regenBtn.disabled = false; regenBtn.textContent = "↻ 重新生成"; }
    if (error) {
      if (metaEl) metaEl.textContent = "生成未完成";
      if (bodyEl) bodyEl.innerHTML = `<div class="v5-brief-error">⚠ ${esc(error)}</div>`;
      return;
    }
    if (brief && brief.content) {
      if (metaEl) {
        metaEl.textContent = `最近生成 ${brief.at || ""}${brief.model_alias ? ` · ${brief.model_alias}` : ""}`;
      }
      if (bodyEl) bodyEl.innerHTML = md(brief.content);
    }
  }

  async function generateAndShowHubBrief() {
    if (_hubBriefGenerating) return;
    _hubBriefGenerating = true;
    const barBtn = document.getElementById("hubGenBriefBtn");
    if (barBtn) { barBtn.disabled = true; barBtn.textContent = "生成中…"; }
    openHubBriefModal({ loading: true });
    try {
      const res = await apiPost("/api/hub/brief", {});
      if (res && res.ok) {
        const nextBrief = {
          at: res.at || "",
          model_alias: res.model_alias || "",
          content: res.content || "",
        };
        if (hubData) {
          hubData.latest_brief = nextBrief;
          renderHub(hubData);
        }
        openHubBriefModal({ brief: nextBrief });
        if (typeof showToast === "function") showToast("今日 AI 市场简报已生成", "ok");
      } else {
        const msg = res?.error || "生成失败，请先配置大模型或检查额度";
        openHubBriefModal({ error: msg });
        if (typeof showToast === "function") showToast(msg, "error");
      }
    } catch (err) {
      const msg = err?.message || "生成失败";
      openHubBriefModal({ error: msg });
      if (typeof showToast === "function") showToast(msg, "error");
    } finally {
      _hubBriefGenerating = false;
      const btnNow = document.getElementById("hubGenBriefBtn");
      if (btnNow) { btnNow.disabled = false; btnNow.textContent = "✨ 生成 AI 简报"; }
    }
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

  /* ==================== 独立「一键投研」历史与工作台 (#tab-pipeline) ==================== */
  let pipeRows = [];
  let pipeSlot = { slot: "anytime", label: "全时段" };
  let pipeSched = {
    enabled: false,
    interval_minutes: 30,
    scan_mode: "fast_scan",
    mode: "smart_time",
    pre_open_run: true,
    post_close_run: true,
    trading_hours_only: true,
    status_label: "未开启",
  };
  const PIPE_FORM_KEY = "sp_pipe_form_v1";
  const DEFAULT_PIPE_FORM = {
    scan_mode: "fast_scan",
    mode: "smart_time",
    maxP: 3,
    maxS: 4,
    addReal: true,
    addPaper: true,
  };
  function _loadPipeForm() {
    try {
      const raw = JSON.parse(localStorage.getItem(PIPE_FORM_KEY) || "null");
      if (!raw || typeof raw !== "object") return { ...DEFAULT_PIPE_FORM };
      const scan_mode = raw.scan_mode === "full_ai" ? "full_ai" : "fast_scan";
      const mode = raw.mode === "all" ? "all" : "smart_time";
      const maxP = [3, 5, 8].includes(Number(raw.maxP)) ? Number(raw.maxP) : 3;
      const maxS = [4, 6, 8].includes(Number(raw.maxS)) ? Number(raw.maxS) : 4;
      return {
        scan_mode,
        mode,
        maxP,
        maxS,
        addReal: typeof raw.addReal === "boolean" ? raw.addReal : true,
        addPaper: typeof raw.addPaper === "boolean" ? raw.addPaper : true,
      };
    } catch {
      return { ...DEFAULT_PIPE_FORM };
    }
  }
  function _savePipeForm() {
    try {
      localStorage.setItem(PIPE_FORM_KEY, JSON.stringify(pipeForm));
    } catch {}
  }
  let pipeForm = _loadPipeForm();
  let activePipeId = "";
  let activePipeStage = 0;
  let pipePollTimer = null;

  function _pipeStatusLabel(st) {
    if (st === "ok" || st === "done") return ["已完成", "is-good"];
    if (st === "running") return ["运行中", "is-soft"];
    if (st === "failed") return ["失败", "is-danger"];
    if (st === "cancelled") return ["已取消", "is-caution"];
    return ["待执行", "is-caution"];
  }

  function _renderPipeStageDetail(run, idx) {
    if (!run) return `<div class="muted small">点击左侧历史记录查看每次四步投研的完整分析与选股结果，或点击上方「开始一键投研」新建一轮。</div>`;
    const stages = run.stages || [];
    const st = stages[idx] || {};
    const d = st.data || {};
    if (st.status === "pending") return `<div class="muted small">第 ${idx + 1} 步尚未开始。</div>`;
    if (st.status === "running") return `<div class="muted small">正在执行：${esc(st.summary || "请稍候…")}</div>`;

    if (idx === 0) {
      const focus = (d.focus_sectors || []).join("、") || "无明显集中";
      const avoid = (d.avoid_sectors || []).join("、") || "无";
      const gate = d.macro_gate ? `<div class="v6-stock-card is-drop" style="margin-bottom:10px"><b>宏观硬闸门触发</b><span>${esc(d.macro_gate)}</span></div>` : "";
      return `
        <h3>① 行情总览定调 · ${esc(d.regime_label || st.summary || "")}</h3>
        <div class="v5-pipe-stages" style="margin-bottom:10px">
          <div class="v5-pipe-st"><small>大盘环境</small><b>${esc(d.regime_label || "—")}</b></div>
          <div class="v5-pipe-st"><small>建议仓位上限</small><b>≤${esc(d.max_pos_pct ?? "--")}%</b></div>
          <div class="v5-pipe-st"><small>关注主线</small><b>${esc(focus)}</b></div>
          <div class="v5-pipe-st"><small>回避方向</small><b>${esc(avoid)}</b></div>
        </div>
        ${gate}
        ${d.report_markdown ? `<div class="v5-brief-out" style="margin-top:0">${md(d.report_markdown)}</div>` : `<div class="muted small">${esc(st.summary || "无正文记录")}</div>`}
      `;
    }

    if (idx === 1) {
      const execs = d.executed_prompts || [];
      const kept = d.kept_candidates || [];
      const drops = d.discarded || [];
      const skips = d.skipped_prompts || [];
      const execHtml = execs.length
        ? `<div class="bw-table-wrap" style="margin-bottom:10px"><table class="bw-table"><thead><tr><th>执行策略</th><th>时段</th><th>推荐数</th><th>模型响应</th></tr></thead><tbody>${execs.map((x) => `<tr><td>${esc(x.label)}</td><td>${esc(x.time_slot_label || "全天")}</td><td>${x.picks_count ?? 0}</td><td>${x.ok_models ?? 0}/${x.total_models ?? 0}</td></tr>`).join("")}</tbody></table></div>`
        : "";
      const keptHtml = kept.length
        ? `<div class="v6-stock-chips">${kept.map((c) => `<div class="v6-stock-card is-keep"><div class="v6-stock-card-top"><b>${esc(c.name)} <small style="color:#64748b">${esc(c.code)}</small></b><button type="button" class="bw-refresh" data-jump-chart="${esc(c.code)}">看图 ›</button></div><small class="muted">来源：${esc((c.prompts || []).join(" / "))} · 现价 ¥${esc(c.price ?? "--")}</small></div>`).join("")}</div>`
        : `<div class="muted small">本轮初筛未输送候选标的</div>`;
      const dropHtml = drops.length
        ? `<details class="tech-details" style="margin-top:10px"><summary>初筛淘汰 ${drops.length} 只（查看原因）</summary><div class="v6-stock-chips">${drops.map((c) => `<div class="v6-stock-card is-drop"><b>${esc(c.name)} <small>${esc(c.code)}</small></b><small>${esc(c.reason || "")}</small></div>`).join("")}</div></details>`
        : "";
      const skipHtml = skips.length
        ? `<details class="tech-details" style="margin-top:8px"><summary>按时段自动跳过 ${skips.length} 条策略</summary><div class="small muted" style="padding:6px 0">${skips.map((s) => `${esc(s.label)}（${esc(s.reason || s.time_slot_label || "")}）`).join(" · ")}</div></details>`
        : "";
      return `<h3>② 策略选股 · 初筛结果</h3>${execHtml}<b class="small">输送至第 3 步深审（${kept.length} 只）</b>${keptHtml}${dropHtml}${skipHtml}`;
    }

    if (idx === 2) {
      const kept = d.kept || [];
      const drops = d.discarded || [];
      const keptHtml = kept.length
        ? `<div class="v6-stock-chips">${kept.map((c) => `<div class="v6-stock-card is-keep"><div class="v6-stock-card-top"><b>${esc(c.name)} <small>${esc(c.code)}</small></b><button type="button" class="bw-refresh" data-jump-chart="${esc(c.code)}">看图体检 ›</button></div><small>立场：${esc(c.stance || "--")} · 现价 ¥${esc(c.price ?? "--")} · ${esc(c.reason || "")}</small>${c.report_markdown ? `<details class="tech-details"><summary>展开 AI 复核全文</summary><div class="small" style="margin-top:6px">${md(c.report_markdown)}</div></details>` : ""}</div>`).join("")}</div>`
        : `<div class="muted small">本轮没有通过深审的留精标的</div>`;
      const dropHtml = drops.length
        ? `<div style="margin-top:12px"><b class="small">已丢弃 / 拦截（${drops.length} 只）</b><div class="v6-stock-chips">${drops.map((c) => `<div class="v6-stock-card is-drop"><b>${esc(c.name)} <small>${esc(c.code)}</small></b><small>${esc(c.reason || "")}</small></div>`).join("")}</div></div>`
        : "";
      return `<h3>③ 个股深度复核 · 留精去芜</h3><b class="small">✅ 精华保留（${kept.length} 只）</b>${keptHtml}${dropHtml}`;
    }

    const plans = d.added_plans || [];
    const buys = d.added_paper_orders || [];
    const sells = d.added_paper_sells || [];
    const pBlocked = d.portfolio_blocked || [];
    const hs = d.holdings_scan || null;
    const hsHtml = hs ? `
      <div class="v6-hs-box">
        <div class="v6-hs-head">
          <b style="font-size:13px;color:#0f172a">持仓实时买卖扫描（${esc(hs.summary || "")}）</b>
          <button type="button" class="bw-refresh" id="pipeGoHoldBtn">去持仓巡检 →</button>
        </div>
        ${(hs.items || []).length
          ? `<div class="v6-hs-grid">${hs.items.map((it) => {
              const cls = (it.signal === "SELL_STOP" || it.signal === "SELL_SIGNAL") ? "is-drop" : it.signal === "BUY_ADD" ? "is-keep" : "";
              const pCls = it.pnl_pct > 0 ? "v5-up" : it.pnl_pct < 0 ? "v5-down" : "";
              return `<div class="v6-stock-card ${cls}">
                <div class="v6-stock-card-top">
                  <b>${esc(it.name)} <small style="color:#64748b">${esc(it.code)} · ${esc(it.book_label)}</small></b>
                  <button type="button" class="bw-refresh" data-jump-chart="${esc(it.code)}">看图 ›</button>
                </div>
                <small><b>${esc(it.signal_label)}</b> · 现价 ¥${esc(it.last_price)} <span class="${pCls}">${it.pnl_pct >= 0 ? "+" : ""}${it.pnl_pct}%</span> · 止损 ${it.stop_loss > 0 ? "¥" + it.stop_loss : "未设"}</small>
                <small class="muted">${esc(it.reason || "")}</small>
              </div>`;
            }).join("")}</div>`
          : `<div class="small muted">当前实盘与模拟盘均空仓，无需卖出预警。</div>`}
      </div>` : "";
    return `
      <h3>④ 交易计划 & 持仓买卖扫描</h3>
      ${hsHtml}
      <div class="v5-pipe-stages" style="margin-bottom:10px">
        <div class="v5-pipe-st"><small>实盘计划新增</small><b>${plans.length} 条</b></div>
        <div class="v5-pipe-st"><small>模拟买单新增</small><b>${buys.length} 单</b></div>
        <div class="v5-pipe-st"><small>模拟卖/止损单</small><b>${sells.length} 单</b></div>
        <div class="v5-pipe-st"><small>累计淘汰/丢弃</small><b>${run.total_pruned ?? 0} 只</b></div>
      </div>
      ${plans.length ? `<div class="bw-table-wrap" style="margin-bottom:10px"><table class="bw-table"><thead><tr><th>实盘计划</th><th>买入区间</th><th>止损</th><th>建议股数</th></tr></thead><tbody>${plans.map((p) => `<tr><td>${esc(p.name)} ${esc(p.code)}</td><td>¥${esc(p.buy_low)}–${esc(p.buy_high)}</td><td>¥${esc(p.stop_loss)}</td><td>${esc(p.qty)}</td></tr>`).join("")}</tbody></table></div>` : ""}
      ${buys.length ? `<div class="bw-table-wrap" style="margin-bottom:10px"><table class="bw-table"><thead><tr><th>模拟买单</th><th>触发价</th><th>股数</th><th>止损</th></tr></thead><tbody>${buys.map((o) => `<tr><td>${esc(o.name)} ${esc(o.code)}</td><td>¥${esc(o.trigger_price)}</td><td>${esc(o.qty)}</td><td>¥${esc(o.stop_loss)}</td></tr>`).join("")}</tbody></table></div>` : ""}
      ${pBlocked.length ? `<div class="v6-stock-card" style="margin-bottom:10px;background:#fffbeb;border-color:#fde68a"><b>组合防扎堆拦截（${pBlocked.length} 只，保留在选股池）</b><small>${pBlocked.map((x) => `${esc(x.name)}(${esc(x.reason)})`).join("；")}</small></div>` : ""}
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
        <button type="button" class="btn btn-secondary btn-sm" id="pipeGoPlanBtn">去实盘半自动工作台 →</button>
        <button type="button" class="btn btn-secondary btn-sm" id="pipeGoPaperBtn">去模拟盘条件单 →</button>
      </div>
    `;
  }

  function renderPipelinePage() {
    const host = document.getElementById("tab-pipeline");
    if (!host) return;
    if (!activePipeId && pipeRows.length) activePipeId = pipeRows[0].id;
    const sel = pipeRows.find((r) => r.id === activePipeId) || null;
    const isRunning = pipeRows.some((r) => r.status === "running");

    const histHtml = pipeRows.length
      ? pipeRows.map((r) => {
          const [lbl, tone] = _pipeStatusLabel(r.status);
          const trgLbl = r.trigger === "scheduled" ? "定时" : "手动";
          const smLbl = r.scan_mode === "fast_scan" ? "极速扫描" : "完整AI";
          return `<div class="v6-pipe-run-card ${r.id === activePipeId ? "active" : ""}" data-pipe-id="${esc(r.id)}">
            <div class="v6-pipe-run-top">
              <time>${esc(String(r.started_at || "").slice(5, 16) || "未记录")}</time>
              <span class="bw-pill ${tone}">${esc(lbl)}</span>
            </div>
            <div class="v6-pipe-run-sum">${esc(r.summary || "等待执行完成…")}</div>
            <div class="v6-pipe-run-meta">
              <span>${trgLbl} · ${smLbl}</span>
              <button type="button" class="v6-pipe-del" data-pipe-del="${esc(r.id)}" title="删除此条记录">×</button>
            </div>
          </div>`;
        }).join("")
      : `<div class="muted small" style="padding:12px 4px">暂无投研记录，点击右侧「开始一键投研」即可自动留档。</div>`;

    const stages = (sel && sel.stages) || [
      { title: "行情分析", status: "pending", summary: "待执行" },
      { title: "策略选股", status: "pending", summary: "待执行" },
      { title: "个股分析", status: "pending", summary: "待执行" },
      { title: "交易计划与模拟单", status: "pending", summary: "待执行" },
    ];
    const stepLabels = ["① 行情定调", "② 策略选股", "③ 个股复核", "④ 交易计划"];
    const stepperHtml = stages.map((st, i) => {
      const [slbl] = _pipeStatusLabel(st.status);
      const cls = st.status === "done" ? "is-done" : st.status === "running" ? "is-running" : st.status === "failed" ? "is-failed" : "";
      return `<button type="button" class="v6-st-btn ${cls} ${i === activePipeStage ? "active" : ""}" data-pipe-stage="${i}">
        <small><span>${stepLabels[i] || `步骤 ${i + 1}`}</span><em>${esc(slbl)}</em></small>
        <b>${esc(st.title || stepLabels[i])}</b>
        <span title="${esc(st.summary || "")}">${esc(st.summary || "—")}</span>
      </button>`;
    }).join("");

    host.innerHTML = `<div class="v6-pipe-wrap">
      <aside class="v6-pipe-aside">
        <div class="v6-pipe-aside-head">
          <b>投研历史记录（${pipeRows.length}）</b>
          <button type="button" class="bw-refresh" id="pipeHistRefresh">刷新</button>
        </div>
        <div class="v6-pipe-hist">${histHtml}</div>
      </aside>
      <div class="v6-pipe-main">
        <section class="v6-pipe-launch">
          <div class="v6-pipe-launch-row">
            <div>
              <b style="font-size:15px;color:#0f172a">一键全流程自动投研</b>
              <span class="bw-pill is-soft" style="margin-left:8px">当前：${esc(pipeSlot.label || "全时段")}</span>
            </div>
            <div style="display:flex;gap:8px">
              ${sel && sel.status === "running" ? `<button type="button" class="btn btn-secondary btn-sm" id="pipeCancelBtn">中止本轮</button>` : ""}
              <button type="button" class="btn btn-primary btn-sm" id="pipeStartBtn" ${isRunning ? "disabled" : ""}>${isRunning ? "正在执行中…" : "🚀 开始一键投研"}</button>
            </div>
          </div>
          <div class="v6-pipe-opts">
            <label>运行模式
              <select id="v6PipeScanMode">
                <option value="fast_scan" ${pipeForm.scan_mode === "fast_scan" ? "selected" : ""}>⚡ 极速买卖扫描（0 Token · 5-10秒）</option>
                <option value="full_ai" ${pipeForm.scan_mode === "full_ai" ? "selected" : ""}>🤖 完整 AI 四步投研</option>
              </select>
            </label>
            <label>策略选择
              <select id="v6PipeMode">
                <option value="smart_time" ${pipeForm.mode === "smart_time" ? "selected" : ""}>按时段智能匹配</option>
                <option value="all" ${pipeForm.mode === "all" ? "selected" : ""}>全量策略（上限8条）</option>
              </select>
            </label>
            <label>最多选股策略
              <select id="v6PipeMaxP">
                <option value="3" ${pipeForm.maxP === 3 ? "selected" : ""}>3 条</option>
                <option value="5" ${pipeForm.maxP === 5 ? "selected" : ""}>5 条</option>
                <option value="8" ${pipeForm.maxP === 8 ? "selected" : ""}>8 条</option>
              </select>
            </label>
            <label>深审个股数
              <select id="v6PipeMaxS">
                <option value="4" ${pipeForm.maxS === 4 ? "selected" : ""}>4 只</option>
                <option value="6" ${pipeForm.maxS === 6 ? "selected" : ""}>6 只</option>
                <option value="8" ${pipeForm.maxS === 8 ? "selected" : ""}>8 只</option>
              </select>
            </label>
            <label><input type="checkbox" id="v6PipeAddReal" ${pipeForm.addReal ? "checked" : ""}> 写入实盘计划</label>
            <label><input type="checkbox" id="v6PipeAddPaper" ${pipeForm.addPaper ? "checked" : ""}> 挂模拟盘条件单</label>
          </div>
          <div class="v6-sched-panel">
            <div class="v6-sched-head">
              <div class="v6-sched-head-left">
                <label class="v6-sched-toggle"><input type="checkbox" id="v6SchedEnabled" ${pipeSched.enabled ? "checked" : ""}> 定时自动巡检扫描买卖</label>
                <span class="bw-pill ${pipeSched.enabled ? "is-good" : "is-caution"}">${esc(pipeSched.status_label || "未开启")}</span>
              </div>
              <button type="button" class="btn btn-secondary btn-sm" id="v6SchedSaveBtn">保存定时设置</button>
            </div>
            <div class="v6-sched-row">
              <span>盘中频率：</span>
              ${[15, 30, 60, 120].map((m) => `<button type="button" class="v6-int-chip ${Number(pipeSched.interval_minutes) === m ? "active" : ""}" data-sched-int="${m}">每 ${m} 分</button>`).join("")}
              <select id="v6SchedScanMode" style="border:1px solid #e5eaf2;border-radius:7px;padding:4px 8px;font-size:12px;background:#f8fafc">
                <option value="fast_scan" ${pipeSched.scan_mode === "fast_scan" ? "selected" : ""}>定时用：极速买卖扫描（推荐·0 Token）</option>
                <option value="full_ai" ${pipeSched.scan_mode === "full_ai" ? "selected" : ""}>定时用：完整 AI 四步投研</option>
              </select>
              <label><input type="checkbox" id="v6SchedTradingOnly" ${pipeSched.trading_hours_only ? "checked" : ""}> 仅交易日盘中</label>
              <label><input type="checkbox" id="v6SchedPre" ${pipeSched.pre_open_run ? "checked" : ""}> 盘前 09:15</label>
              <label><input type="checkbox" id="v6SchedPost" ${pipeSched.post_close_run ? "checked" : ""}> 盘后 15:15</label>
            </div>
          </div>
        </section>
        <div class="v6-pipe-stepper">${stepperHtml}</div>
        <section class="v6-pipe-detail">${_renderPipeStageDetail(sel, activePipeStage)}</section>
      </div>
    </div>`;

    host.querySelectorAll("[data-pipe-id]").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("[data-pipe-del]")) return;
        activePipeId = card.dataset.pipeId;
        renderPipelinePage();
      });
    });
    host.querySelectorAll("[data-pipe-del]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const pid = btn.dataset.pipeDel;
        await apiDelete("/api/pipeline/history/" + encodeURIComponent(pid));
        pipeRows = pipeRows.filter((x) => x.id !== pid);
        if (activePipeId === pid) activePipeId = pipeRows[0]?.id || "";
        renderPipelinePage();
      });
    });
    host.querySelectorAll("[data-pipe-stage]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activePipeStage = Number(btn.dataset.pipeStage) || 0;
        renderPipelinePage();
      });
    });
    host.querySelectorAll("[data-jump-chart]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.currentCode = btn.dataset.jumpChart;
        if (typeof switchTab === "function") switchTab("chart");
      });
    });
    document.getElementById("pipeGoPlanBtn")?.addEventListener("click", () => switchTab("plan", "execute"));
    document.getElementById("pipeGoPaperBtn")?.addEventListener("click", () => switchTab("holdings", "automation"));
    document.getElementById("pipeGoHoldBtn")?.addEventListener("click", () => switchTab("holdings", "coach"));
    document.getElementById("v6PipeScanMode")?.addEventListener("change", (e) => { pipeForm.scan_mode = e.target.value; _savePipeForm(); });
    document.getElementById("v6PipeMode")?.addEventListener("change", (e) => { pipeForm.mode = e.target.value; _savePipeForm(); });
    document.getElementById("v6PipeMaxP")?.addEventListener("change", (e) => { pipeForm.maxP = Number(e.target.value) || 3; _savePipeForm(); });
    document.getElementById("v6PipeMaxS")?.addEventListener("change", (e) => { pipeForm.maxS = Number(e.target.value) || 4; _savePipeForm(); });
    document.getElementById("v6PipeAddReal")?.addEventListener("change", (e) => { pipeForm.addReal = e.target.checked; _savePipeForm(); });
    document.getElementById("v6PipeAddPaper")?.addEventListener("change", (e) => { pipeForm.addPaper = e.target.checked; _savePipeForm(); });
    host.querySelectorAll("[data-sched-int]").forEach((btn) => {
      btn.addEventListener("click", () => {
        pipeSched.interval_minutes = Number(btn.dataset.schedInt) || 30;
        renderPipelinePage();
      });
    });
    document.getElementById("v6SchedEnabled")?.addEventListener("change", (e) => { pipeSched.enabled = e.target.checked; });
    document.getElementById("v6SchedScanMode")?.addEventListener("change", (e) => { pipeSched.scan_mode = e.target.value; });
    document.getElementById("v6SchedTradingOnly")?.addEventListener("change", (e) => { pipeSched.trading_hours_only = e.target.checked; });
    document.getElementById("v6SchedPre")?.addEventListener("change", (e) => { pipeSched.pre_open_run = e.target.checked; });
    document.getElementById("v6SchedPost")?.addEventListener("change", (e) => { pipeSched.post_close_run = e.target.checked; });
    document.getElementById("v6SchedSaveBtn")?.addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/pipeline/schedule", {
          enabled: pipeSched.enabled,
          interval_minutes: pipeSched.interval_minutes,
          scan_mode: pipeSched.scan_mode,
          mode: pipeForm.mode,
          trading_hours_only: pipeSched.trading_hours_only,
          pre_open_run: pipeSched.pre_open_run,
          post_close_run: pipeSched.post_close_run,
          max_pick_prompts: pipeForm.maxP,
          max_stock_analyze: pipeForm.maxS,
          add_real_plan: pipeForm.addReal,
          add_paper: pipeForm.addPaper,
        });
        if (res && res.ok && res.schedule) {
          pipeSched = res.schedule;
          renderPipelinePage();
          if (typeof showToast === "function") showToast(pipeSched.status_label || "定时设置已保存", "ok");
        }
      } catch (err) {
        if (typeof showToast === "function") showToast(err.message || "保存失败", "error");
      }
    });
    document.getElementById("pipeHistRefresh")?.addEventListener("click", () => loadPipelinePage());
    document.getElementById("pipeCancelBtn")?.addEventListener("click", async () => {
      if (!sel) return;
      await apiPost("/api/pipeline/cancel/" + encodeURIComponent(sel.id), {});
      loadPipelinePage();
    });
    document.getElementById("pipeStartBtn")?.addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/pipeline/run", {
          scan_mode: pipeForm.scan_mode,
          mode: pipeForm.mode,
          max_pick_prompts: pipeForm.maxP,
          max_stock_analyze: pipeForm.maxS,
          add_real_plan: pipeForm.addReal,
          add_paper: pipeForm.addPaper,
        });
        if (res && res.job) {
          pipeRows = [res.job, ...pipeRows.filter((r) => r.id !== res.job.id)];
          activePipeId = res.job.id;
          activePipeStage = 0;
          renderPipelinePage();
          _schedulePipePoll();
          if (typeof showToast === "function") showToast("已启动一键投研，结果将自动归档至左侧历史", "ok");
        }
      } catch (err) {
        if (typeof showToast === "function") showToast(err.message || "启动失败", "error");
      }
    });
  }

  function _schedulePipePoll() {
    if (pipePollTimer) clearTimeout(pipePollTimer);
    pipePollTimer = setTimeout(async () => {
      if (state.activeTab !== "pipeline") return;
      await loadPipelinePage();
    }, 2200);
  }

  async function loadPipelinePage() {
    try {
      const [hr, sr] = await Promise.all([
        apiGet("/api/pipeline/history"),
        apiGet("/api/pipeline/schedule").catch(() => null),
      ]);
      if (hr && hr.ok) {
        pipeRows = hr.rows || [];
        if (hr.market_slot) pipeSlot = hr.market_slot;
        if (!activePipeId && pipeRows.length) activePipeId = pipeRows[0].id;
      }
      if (sr && sr.ok && sr.schedule) {
        pipeSched = sr.schedule;
      }
    } catch {}
    renderPipelinePage();
    if (pipeRows.some((r) => r.status === "running")) _schedulePipePoll();
  }

  /* ==================== 独立「短线连板」工作台 (#tab-boards) ==================== */
  let boardsMacro = null;
  let boardsRadar = null;
  let boardsKind = "概念";
  let boardsMinCnt = 1;

  function renderBoardsPage() {
    const host = document.getElementById("tab-boards");
    if (!host) return;
    const em = (boardsMacro && boardsMacro.emotion) || {};
    const eLat = em.latest || {};
    const yp = em.yesterday_premium || {};
    const snaps = (boardsRadar && boardsRadar.days) || [];
    const curSnap = snaps[0] || {};
    const rows = curSnap.rows || [];
    const firstBoard = rows.filter((r) => Number(r.height || 1) <= 1).length;
    const streakCnt = rows.filter((r) => Number(r.height || 1) >= 2).length;
    const maxH = rows.reduce((mx, r) => Math.max(mx, Number(r.height || 1)), 0);
    const ypAvg = yp.ok ? Number(yp.avg_premium_pct || 0) : null;
    const ypCls = ypAvg == null ? "" : ypAvg > 0 ? "v5-up" : ypAvg < 0 ? "v5-down" : "";
    const svg = typeof window.renderEmotionSvgChart === "function"
      ? window.renderEmotionSvgChart(em.days || [], { id: "boards", width: 760, height: 152 })
      : "";

    // 分层梯队
    const tiersMap = new Map();
    rows.forEach((r) => {
      const h = Number(r.height || 1);
      if (!tiersMap.has(h)) tiersMap.set(h, []);
      tiersMap.get(h).push(r);
    });
    const heights = Array.from(tiersMap.keys()).sort((a, b) => b - a);
    const ladderHtml = heights.length
      ? heights.map((h) => {
          const list = tiersMap.get(h) || [];
          const label = h === 1 ? "首板" : `${h} 连板`;
          return `<div class="v6-tier">
            <div class="v6-tier-head"><span>${label}</span><span class="bw-pill ${h >= 3 ? "is-danger" : h >= 2 ? "is-caution" : "is-soft"}">${list.length} 只</span></div>
            <div class="v6-chip-grid">${list.slice(0, 30).map((s) => `<button type="button" class="v6-lu-chip" data-b-code="${esc(s.code)}" title="${esc((s.concepts || []).join(" / "))} · 封板 ${esc(s.time || "")}"><b>${esc(s.name)}</b><small>${esc(s.time ? String(s.time).slice(0, 5) : s.code)}</small></button>`).join("")}</div>
          </div>`;
        }).join("")
      : `<div class="muted small">暂未获取到当日涨停明细，可点击右上角刷新重试。</div>`;

    // 行业 / 概念排行
    const hits = ((boardsRadar && boardsRadar.hits) || [])
      .filter((x) => x.kind === boardsKind && Number(x.count || 0) > boardsMinCnt)
      .slice(0, 16);
    const codeName = {};
    rows.forEach((r) => { codeName[r.code] = r.name; });
    const grpHtml = hits.length
      ? hits.map((g) => `<div class="v6-grp-row">
          <div class="v6-grp-top"><b>${esc(g.name)}</b><span class="bw-pill is-soft">${g.count} 只涨停</span></div>
          <div class="v6-chip-grid">${(g.codes || []).slice(0, 8).map((c) => `<button type="button" class="v6-lu-chip" data-b-code="${esc(c)}">${esc(codeName[c] || c)}</button>`).join("")}</div>
        </div>`).join("")
      : `<div class="muted small" style="padding:10px 0">当前筛选（涨停 > ${boardsMinCnt} 只）下暂无命中${esc(boardsKind)}，可调低阈值查看。</div>`;

    host.innerHTML = `<div class="v6-boards">
      <div class="v6-boards-kpis">
        <div class="v6-bkpi"><small>涨停家数</small><b class="v5-up">${eLat.limit_up ?? rows.length}</b><span>首板 ${firstBoard} 只</span></div>
        <div class="v6-bkpi"><small>连板家数</small><b class="v5-blue">${eLat.streak ?? streakCnt}</b><span>占比 ${rows.length ? Math.round((streakCnt / rows.length) * 100) : 0}%</span></div>
        <div class="v6-bkpi"><small>最高连板</small><b>${eLat.max_height ?? maxH}<small style="display:inline;font-size:13px;margin-left:3px">板</small></b><span>交易日 ${esc(curSnap.day || eLat.date || "--")}</span></div>
        <div class="v6-bkpi"><small>昨日涨停均溢价</small><b class="${ypCls}">${ypAvg != null ? `${ypAvg >= 0 ? "+" : ""}${ypAvg.toFixed(2)}%` : "—"}</b><span>${esc(yp.feedback_label || "待交易日更新")}</span></div>
        <div class="v6-bkpi"><small>连板晋级率</small><b>${eLat.promotion_rate_pct != null ? `${eLat.promotion_rate_pct}%` : "—"}</b><span>昨红盘率 ${yp.ok ? `${Number(yp.positive_ratio_pct || 0).toFixed(0)}%` : "—"}</span></div>
      </div>

      <section class="v5-panel">
        <div class="v5-panel-head">
          <h3>每日情绪时间轴（近 ${em.days_count || (em.days || []).length} 个交易日）</h3>
          <button type="button" class="bw-refresh" id="boardsRefreshBtn">↻ 刷新数据</button>
        </div>
        ${svg}
        <div class="v6-emo-grid6">
          <div class="v6-emo-tile"><small>昨日涨停反馈</small><b class="${ypCls}">${ypAvg != null ? `${ypAvg >= 0 ? "+" : ""}${ypAvg.toFixed(2)}%` : "—"}</b></div>
          <div class="v6-emo-tile"><small>溢价中位数</small><b>${yp.ok && yp.median_premium_pct != null ? `${Number(yp.median_premium_pct) >= 0 ? "+" : ""}${Number(yp.median_premium_pct).toFixed(2)}%` : "—"}</b></div>
          <div class="v6-emo-tile"><small>昨涨停红盘率</small><b>${yp.ok ? `${Number(yp.positive_ratio_pct || 0).toFixed(0)}%` : "—"}</b></div>
          <div class="v6-emo-tile"><small>昨大面 (≤-5%)</small><b class="${(yp.big_loss_count || 0) >= 10 ? "v5-down" : ""}">${yp.ok ? `${yp.big_loss_count ?? 0} 只` : "—"}</b></div>
          <div class="v6-emo-tile"><small>连板晋级率</small><b>${eLat.promotion_rate_pct != null ? `${eLat.promotion_rate_pct}%` : "—"}</b></div>
          <div class="v6-emo-tile"><small>情绪阶段</small><b>${esc(em.emotion_label || "—")}</b></div>
        </div>
      </section>

      <div class="v6-boards-grid">
        <section class="v5-panel">
          <div class="v5-panel-head"><h3>今日连板梯队</h3><span>点击任意标的看图体检</span></div>
          ${ladderHtml}
        </section>
        <section class="v5-panel">
          <div class="v5-panel-head">
            <h3>涨停板块排行</h3>
            <div style="display:flex;align-items:center;gap:6px">
              <button type="button" class="bw-refresh" data-b-kind="概念" style="${boardsKind === "概念" ? "background:#eff6ff;border-color:#bfdbfe" : ""}">概念</button>
              <button type="button" class="bw-refresh" data-b-kind="行业" style="${boardsKind === "行业" ? "background:#eff6ff;border-color:#bfdbfe" : ""}">行业</button>
              <label class="small muted">大于 <input id="boardsMinInput" type="number" min="0" max="50" value="${boardsMinCnt}" style="width:46px;border:1px solid #d5deec;border-radius:6px;padding:2px 4px"> 只</label>
            </div>
          </div>
          ${grpHtml}
        </section>
      </div>
    </div>`;

    document.getElementById("boardsRefreshBtn")?.addEventListener("click", () => loadBoardsPage(true));
    host.querySelectorAll("[data-b-kind]").forEach((btn) => {
      btn.addEventListener("click", () => {
        boardsKind = btn.dataset.bKind;
        renderBoardsPage();
      });
    });
    document.getElementById("boardsMinInput")?.addEventListener("change", (e) => {
      boardsMinCnt = Math.max(0, Number(e.target.value) || 0);
      renderBoardsPage();
    });
    host.querySelectorAll("[data-b-code]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.currentCode = btn.dataset.bCode;
        if (typeof switchTab === "function") switchTab("chart");
      });
    });
  }

  async function loadBoardsPage(force = false) {
    const host = document.getElementById("tab-boards");
    if (host && !boardsMacro) host.innerHTML = `<div class="v5-panel muted small">正在拉取 10 日短线情绪与涨停连板梯队…</div>`;
    try {
      const [mp, rh] = await Promise.all([
        apiGet("/api/market/macro-pulse" + (force ? "?refresh=1" : "")),
        apiGet("/api/radar/history?threshold=0"),
      ]);
      boardsMacro = mp;
      boardsRadar = rh;
    } catch {}
    renderBoardsPage();
  }

  function injectHoldingsInlineActions() {
    const bar = document.getElementById("holdSubtabs");
    if (!bar || bar.querySelector(".v6-hold-actions")) return;
    const wrap = document.createElement("div");
    wrap.className = "v6-hold-actions";
    wrap.innerHTML = `
      <button type="button" class="btn btn-secondary btn-sm" id="v6HoldCheckBtn">检查持仓</button>
      <button type="button" class="btn btn-primary btn-sm" id="v6HoldNewBtn">登记成交</button>
      <button type="button" class="btn btn-secondary btn-sm" id="v6HoldRefreshBtn">↻</button>
    `;
    bar.appendChild(wrap);
    wrap.querySelector("#v6HoldCheckBtn").onclick = () => document.getElementById("btnRunCheckup")?.click();
    wrap.querySelector("#v6HoldNewBtn").onclick = () => document.getElementById("btnOpenNewHolding")?.click();
    wrap.querySelector("#v6HoldRefreshBtn").onclick = () => document.getElementById("btnRefreshHoldings")?.click();
  }

  /* ==================== 全局联动 ==================== */
  window.workbenchV5 = { loadHub, loadChat, loadChartRailData, loadPipelinePage, loadBoardsPage };

  window.addEventListener("pilot-pipeline-updated", () => {
    if (typeof state !== "undefined" && state.activeTab === "pipeline") loadPipelinePage();
  });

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

  function bindDisclaimerModal() {
    const modal = document.getElementById("disclaimerModal");
    const openBtn = document.getElementById("btnOpenDisclaimer");
    if (!modal || !openBtn) return;
    const open = () => modal.classList.remove("hidden");
    const close = () => modal.classList.add("hidden");
    openBtn.addEventListener("click", open);
    modal.querySelectorAll("[data-close-disclaimer]").forEach((el) => {
      el.addEventListener("click", close);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !modal.classList.contains("hidden")) close();
    });
  }

  document.addEventListener("pilot-ready", () => {
    bindSidebar();
    bindDisclaimerModal();
    injectHoldingsInlineActions();
    const tab = typeof state !== "undefined" ? state.activeTab : "hub";
    syncPageHeader(tab);
    if (tab === "hub") loadHub(false);
    else if (tab === "pipeline") loadPipelinePage();
    else if (tab === "boards") loadBoardsPage(false);
    else if (tab === "themes" && window.themesRadar) window.themesRadar.load(false);
    else if (tab === "tasks" && window.tasksCenter) window.tasksCenter.load(false);
    else if (tab === "recommend" && window.strategyLab) {
      const sub = document.querySelector("#recSubtabs .subtab-btn.active")?.dataset?.rtab || "indicators";
      if (sub === "indicators" || sub === "funnel") window.strategyLab.open(sub);
    }
    else if (tab === "chart") loadChartRailData();
    else if (tab === "chat") loadChat();
  });
})();
