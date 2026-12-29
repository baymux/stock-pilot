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
    hub: ["概览", "大盘态势、实盘与模拟盘资产盈亏、市场温度与持仓健康"],
    chat: ["AI 对话", "附带今日大盘、持仓体检或个股估值锚，与已配置大模型持续研究"],
    desk: ["行情总览", "核心指数、资金流向、龙虎榜、热门题材、公司公告与政策情报"],
    boards: ["短线连板", "10日短线情绪时间轴、昨日涨停反馈、连板梯队与涨停板块排行"],
    themes: ["趋势题材雷达", "炒作主线、趋势热度、主线个股梯队与等权指数 K 线联动工作台"],
    plan: ["实盘计划", "实盘半自动条件单工作台、资金分配与券商模板导出"],
    holdings: ["持仓巡检", "实盘手记、模拟盘自动交易、组合体检与一键调仓"],
    review: ["交易复盘", "收盘复盘、成交台账、回测可信度与数据能力矩阵"],
    tasks: ["任务执行", "全系统定时任务分类总览、实时执行情况、下次执行时间与详细运行日志"],
  };

  let hubData = null;
  let hubHealthBook = null;
  let chatSessions = [];
  let chatModels = [];
  let activeChatId = "";
  let chatSending = false;
  let chatAbortCtrl = null;
  let chatTimer = null;
  let chatStartMs = 0;
  let chatPendingUser = null;
  let chatPendingReply = "";
  let chatPendingMeta = "";
  let chatPendingError = "";
  let chatPendingStopped = false;
  let chatStatusText = "";
  let chatStreamRaf = 0;
  let chatSelectedCtx = "market";
  let chatSelectedModelId = "";
  let chatSeq = 0;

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
        if (typeof switchTab === "function") switchTab("desk", "watch");
      });
    });
    document.getElementById("hubRefreshBtn")?.addEventListener("click", () => loadHub(true));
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

  /* ==================== AI 对话工作台 ==================== */
  function _stopChatTimer() {
    if (chatTimer) { clearInterval(chatTimer); chatTimer = null; }
    if (chatStreamRaf) { cancelAnimationFrame(chatStreamRaf); chatStreamRaf = 0; }
  }

  function _clearChatPending() {
    _stopChatTimer();
    chatSending = false;
    chatAbortCtrl = null;
    chatPendingUser = null;
    chatPendingReply = "";
    chatPendingMeta = "";
    chatPendingError = "";
    chatPendingStopped = false;
    chatStatusText = "";
  }

  function _abortChatStream() {
    if (!chatSending) return;
    chatPendingStopped = true;
    chatSeq += 1;
    if (chatAbortCtrl) {
      try { chatAbortCtrl.abort(); } catch {}
      chatAbortCtrl = null;
    }
    _stopChatTimer();
    chatSending = false;
    renderChat();
  }

  function _nowHhMm() {
    const d = new Date();
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  function _elapsedSec() {
    if (!chatStartMs) return 0;
    return Math.max(0, Math.floor((Date.now() - chatStartMs) / 1000));
  }

  function _updatePendingStatusDom() {
    const el = document.getElementById("chatPendingStatus");
    if (el) el.textContent = `${chatStatusText || "思考中…"} · ${_elapsedSec()}s`;
  }

  function _isNearBottom(el) {
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  }

  function _flushPendingReplyDom() {
    chatStreamRaf = 0;
    const scBox = document.getElementById("chatScrollBox");
    const stick = _isNearBottom(scBox);
    const bodyEl = document.getElementById("chatPendingBody");
    const statusWrap = document.getElementById("chatPendingStatusWrap");
    if (bodyEl) {
      if (chatPendingReply) {
        if (statusWrap) statusWrap.style.display = "none";
        bodyEl.innerHTML = md(chatPendingReply);
      } else {
        if (statusWrap) statusWrap.style.display = "inline-flex";
        bodyEl.innerHTML = "";
      }
    }
    if (scBox && stick) scBox.scrollTop = scBox.scrollHeight;
  }

  function _schedulePendingReplyDom() {
    if (chatStreamRaf) return;
    chatStreamRaf = requestAnimationFrame(_flushPendingReplyDom);
  }

  function _renderPendingBubbles() {
    if (!chatPendingUser) return "";
    const uMeta = `你${chatPendingUser.context_label ? ` · 附带：${esc(chatPendingUser.context_label)}` : ""} · ${esc(chatPendingUser.at || "")}`;
    const uHtml = `<div class="v5-msg user">
      <div class="v5-msg-meta">${uMeta}</div>
      <div>${esc(chatPendingUser.content).replace(/\n/g, "<br>")}</div>
    </div>`;

    let aMeta = `AI 助手${chatPendingMeta ? ` · ${esc(chatPendingMeta)}` : ""}`;
    if (chatPendingStopped) aMeta += " · 已停止生成";
    else if (chatPendingError) aMeta += " · 调用失败";
    else if (chatSending) aMeta += " · 实时生成中";

    const showStatus = chatSending && !chatPendingReply;
    const statusHtml = `<span class="v5-chat-status-line" id="chatPendingStatusWrap" style="display:${showStatus ? "inline-flex" : "none"}">
      <span class="v5-typing-dots" aria-hidden="true"><i></i><i></i><i></i></span>
      <span id="chatPendingStatus">${esc(chatStatusText || "思考中…")} · ${_elapsedSec()}s</span>
    </span>`;

    let bodyContent = "";
    if (chatPendingReply) {
      bodyContent = md(chatPendingReply);
      if (chatPendingStopped) bodyContent += `<p class="muted small" style="margin-top:8px">（已停止生成）</p>`;
    } else if (chatPendingError) {
      bodyContent = `<p class="v5-chat-err">${esc(chatPendingError)}</p>`;
    } else if (chatPendingStopped) {
      bodyContent = `<p class="muted small">已停止生成。</p>`;
    }

    const aHtml = `<div class="v5-msg assistant ${chatSending ? "is-streaming" : ""}">
      <div class="v5-msg-meta">${aMeta}</div>
      ${statusHtml}
      <div id="chatPendingBody">${bodyContent}</div>
    </div>`;
    return uHtml + aHtml;
  }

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

    const existingMsgs = cur && (cur.messages || []).length
      ? cur.messages.map((m) => `
          <div class="v5-msg ${m.role === "user" ? "user" : "assistant"}">
            <div class="v5-msg-meta">${m.role === "user" ? `你${m.context_label ? ` · 附带：${esc(m.context_label)}` : ""}` : `AI 助手${m.model_alias ? ` · ${esc(m.model_alias)}` : ""}`} · ${esc(String(m.at || "").slice(11, 16))}</div>
            <div>${m.role === "user" ? esc(m.content).replace(/\n/g, "<br>") : md(m.content)}</div>
          </div>`).join("")
      : "";

    const pendingHtml = _renderPendingBubbles();
    const msgsHtml = (existingMsgs || pendingHtml)
      ? existingMsgs + pendingHtml
      : `<div class="v5-chat-welcome">
          <h2>今天想一起研究什么？</h2>
          <p>支持一键附带今日大盘情绪、你的实盘/模拟持仓体检，或任意个股 K 线与买方估值锚。</p>
          <div class="v5-chat-prompts">
            <button type="button" class="v5-chat-prompt" data-chat-q="结合今天的指数、涨停情绪和题材资金流，总结盘面主线与波动风险。">
              <b>总结今日主线与风险</b>
              <span>指数走势、涨停情绪与资金流向</span>
            </button>
            <button type="button" class="v5-chat-prompt" data-chat-q="检查我当前实盘与模拟盘持仓的集中度、止损覆盖率，告诉我最先应该处理哪一只。">
              <b>体检实盘与模拟持仓</b>
              <span>集中度、止损覆盖与优先处理建议</span>
            </button>
            <button type="button" class="v5-chat-prompt" data-chat-q="帮我对比高研发成长股（PS/研发/净现金）与高股息银行股（PB/PE/股息率）的核心估值维度与周期特征。">
              <b>成长股 vs 银行股估值</b>
              <span>研发/PS/净现金与 PB/股息率对比</span>
            </button>
            <button type="button" class="v5-chat-prompt" data-chat-q="给我列一份 5 分钟收盘复盘清单，区分客观事实、明日验证条件和绝对不要做的事。">
              <b>5 分钟收盘复盘清单</b>
              <span>客观事实、明日验证与风险提示</span>
            </button>
          </div>
        </div>`;

    const hasSelModel = chatModels.some((m) => m.id === chatSelectedModelId);
    const modelOpts = chatModels.length
      ? chatModels.map((m) => {
          const isSel = hasSelModel ? m.id === chatSelectedModelId : !!m.is_default;
          return `<option value="${esc(m.id)}" ${isSel ? "selected" : ""}>${esc(m.alias)} · ${esc(m.model)}</option>`;
        }).join("")
      : `<option value="">未配置模型（请先前往系统设置）</option>`;
    const curCode = (typeof state !== "undefined" && state.currentCode) || "600030";
    const ctxOpts = [
      ["none", "不附带实时数据"],
      ["market", "附带今日大盘与情绪"],
      ["portfolio", "附带我的持仓体检"],
      [`stock:${curCode}`, `附带当前个股 ${curCode}`],
    ];
    if (!ctxOpts.some(([v]) => v === chatSelectedCtx)) chatSelectedCtx = "market";
    const ctxOptsHtml = ctxOpts
      .map(([v, label]) => `<option value="${esc(v)}" ${chatSelectedCtx === v ? "selected" : ""}>${esc(label)}</option>`)
      .join("");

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
              <select id="chatCtxSel" aria-label="附带上下文">${ctxOptsHtml}</select>
              <select id="chatModelSel" aria-label="选择大模型">${modelOpts}</select>
            </div>
            <button type="button" class="btn ${chatSending ? "btn-stop-stream" : "btn-primary"} btn-sm" id="chatSendBtn">${chatSending ? "停止生成" : "发送"}</button>
          </div>
        </div>
      </section>
    </div>`;

    const scBox = document.getElementById("chatScrollBox");
    if (scBox) scBox.scrollTop = scBox.scrollHeight;

    document.getElementById("chatCtxSel")?.addEventListener("change", (e) => {
      chatSelectedCtx = e.target.value || "none";
    });
    document.getElementById("chatModelSel")?.addEventListener("change", (e) => {
      chatSelectedModelId = e.target.value || "";
    });
    document.getElementById("chatNewBtn")?.addEventListener("click", () => {
      if (chatSending) _abortChatStream();
      _clearChatPending();
      activeChatId = "";
      renderChat();
      document.getElementById("chatInput")?.focus();
    });
    host.querySelectorAll("[data-chat-id]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("[data-chat-del]")) return;
        if (chatSending) _abortChatStream();
        _clearChatPending();
        activeChatId = row.dataset.chatId;
        renderChat();
      });
    });
    host.querySelectorAll("[data-chat-del]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const sid = btn.dataset.chatDel;
        if (sid === activeChatId) {
          if (chatSending) _abortChatStream();
          _clearChatPending();
          activeChatId = "";
        }
        await apiDelete("/api/chat/sessions/" + encodeURIComponent(sid));
        chatSessions = chatSessions.filter((s) => s.id !== sid);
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
    document.getElementById("chatSendBtn")?.addEventListener("click", () => {
      if (chatSending) _abortChatStream();
      else sendChat();
    });
    document.getElementById("chatInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (!chatSending) sendChat();
      }
    });
  }

  function _ctxLabelFromKey(key) {
    if (!key || key === "none") return "";
    if (key === "market") return "今日大盘与情绪";
    if (key === "portfolio") return "实盘与模拟持仓";
    if (key.startsWith("stock:")) return `个股 ${key.split(":")[1] || ""}`;
    return "";
  }

  async function _fallbackSendChat(payload, mySeq) {
    const res = await apiPost("/api/chat/send", payload);
    if (mySeq !== chatSeq) return;
    if (res && res.ok && res.session) {
      activeChatId = res.session.id;
      chatSessions = [res.session, ...chatSessions.filter((s) => s.id !== res.session.id)];
      _clearChatPending();
      renderChat();
    } else {
      throw new Error(res?.error || "发送失败");
    }
  }

  async function sendChat() {
    if (chatSending) return;
    const inp = document.getElementById("chatInput");
    const msg = (inp?.value || "").trim();
    if (!msg) return;
    const ctxSel = document.getElementById("chatCtxSel");
    const modelSel = document.getElementById("chatModelSel");
    const modelId = modelSel?.value || "";
    const modelAlias = modelSel?.options?.[modelSel.selectedIndex]?.text || "";
    const attachCtx = ctxSel?.value || "none";
    chatSelectedCtx = attachCtx;
    chatSelectedModelId = modelId;

    // 0 ms 立即清空输入框、隐藏欢迎屏、显示用户气泡与 AI 思考中占位
    inp.value = "";
    const mySeq = ++chatSeq;
    const reqSessionId = activeChatId;
    _stopChatTimer();
    chatSending = true;
    chatStartMs = Date.now();
    chatPendingUser = { content: msg, context_label: _ctxLabelFromKey(attachCtx), at: _nowHhMm() };
    chatPendingReply = "";
    chatPendingMeta = modelAlias;
    chatPendingError = "";
    chatPendingStopped = false;
    chatStatusText = attachCtx !== "none" ? "正在整理实时行情上下文…" : "正在连接模型…";
    chatAbortCtrl = new AbortController();
    renderChat();

    chatTimer = setInterval(() => {
      if (mySeq !== chatSeq || !chatSending) return;
      _updatePendingStatusDom();
    }, 500);

    const payload = {
      session_id: reqSessionId,
      message: msg,
      model_id: modelId,
      attach_context: attachCtx,
    };

    try {
      const resp = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: chatAbortCtrl.signal,
      });
      if (resp.status === 404 || resp.status === 405 || !resp.body) {
        await _fallbackSendChat(payload, mySeq);
        return;
      }
      if (!resp.ok) {
        let errMsg = `请求失败（HTTP ${resp.status}）`;
        try {
          const j = await resp.json();
          if (j && j.error) errMsg = j.error;
        } catch {}
        throw new Error(errMsg);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let sseBuf = "";
      let finished = false;

      const handleEvent = (ev) => {
        if (!ev || typeof ev !== "object" || mySeq !== chatSeq) return;
        if (ev.type === "status" || ev.type === "thinking") {
          chatStatusText = ev.text || "模型深度思考中…";
          _updatePendingStatusDom();
        } else if (ev.type === "meta") {
          if (chatPendingUser && ev.context_label !== undefined) {
            chatPendingUser.context_label = ev.context_label || "";
          }
          if (!chatPendingReply) {
            chatStatusText = "模型已接入，等待首个字符…";
            _updatePendingStatusDom();
          }
        } else if (ev.type === "delta" && typeof ev.content === "string") {
          chatPendingReply += ev.content;
          _schedulePendingReplyDom();
        } else if (ev.type === "error") {
          throw new Error(ev.error || "模型调用失败");
        } else if (ev.type === "done" && ev.session) {
          finished = true;
          activeChatId = ev.session.id;
          chatSessions = [ev.session, ...chatSessions.filter((s) => s.id !== ev.session.id)];
          _clearChatPending();
          renderChat();
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        sseBuf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
        let idx;
        while ((idx = sseBuf.indexOf("\n\n")) >= 0) {
          const block = sseBuf.slice(0, idx);
          sseBuf = sseBuf.slice(idx + 2);
          for (const rawLine of block.split("\n")) {
            const line = rawLine.trim();
            if (!line.startsWith("data:")) continue;
            const dataStr = line.slice(5).trim();
            if (!dataStr || dataStr === "[DONE]") continue;
            let parsed;
            try { parsed = JSON.parse(dataStr); } catch { continue; }
            handleEvent(parsed);
          }
        }
      }

      if (mySeq !== chatSeq) return;
      if (!finished) {
        if (chatPendingReply) {
          chatPendingError = "";
          chatPendingStopped = true;
          _stopChatTimer();
          chatSending = false;
          chatAbortCtrl = null;
          renderChat();
        } else {
          throw new Error("连接提前结束，未收到完整回复");
        }
      }
    } catch (err) {
      if (mySeq !== chatSeq || (err && err.name === "AbortError")) return;
      _stopChatTimer();
      chatSending = false;
      chatAbortCtrl = null;
      chatPendingError = err?.message || "发送失败";
      if (typeof showToast === "function") showToast(chatPendingError, "error");
      renderChat();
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
        if (typeof switchTab === "function") switchTab("desk", "watch");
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
  window.workbenchV5 = { loadHub, loadChat, loadBoardsPage };

    window.addEventListener("pilot-nav", (e) => {
    const tab = e.detail?.tab || (typeof state !== "undefined" ? state.activeTab : "hub");
    syncPageHeader(tab);
    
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
    else if (tab === "boards") loadBoardsPage(false);
    else if (tab === "themes" && window.themesRadar) window.themesRadar.load(false);
    else if (tab === "tasks" && window.tasksCenter) window.tasksCenter.load(false);
    else if (tab === "chat") loadChat();
  });
})();
