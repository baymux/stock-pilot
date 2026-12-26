/* v4.6.0 买方基本面排雷 / 两融情绪与交易所 ETF 份额 / 持仓组合体检 */
(() => {
  const esc = (v) => (typeof escapeHtml === "function" ? escapeHtml(String(v ?? "")) : String(v ?? ""));
  const pct = (v) => (v == null || Number.isNaN(Number(v)) ? "—" : (Number(v) > 0 ? "+" : "") + Number(v).toFixed(1) + "%");
  let lastAuditCode = "";
  let portBook = "real";

  function renderEmotionSvgChart(days, opts = {}) {
    const list = Array.isArray(days) ? days : [];
    if (!list.length) return `<div class="bw-sub">暂无多日涨停归档，盘后复盘将自动累积。</div>`;
    const w = opts.width || 360;
    const h = opts.height || 108;
    const padL = 26;
    const padR = 12;
    const padT = 12;
    const padB = 22;
    const vals = list.map((d) => Number(d.limit_up) || 0);
    const maxV = Math.max(40, Math.ceil(Math.max(...vals, 10) / 10) * 10);
    const minV = 0;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const pts = list.map((d, i) => {
      const x = list.length === 1 ? padL + plotW / 2 : padL + (plotW * i) / (list.length - 1);
      const y = padT + plotH - ((Number(d.limit_up) || 0) - minV) / (maxV - minV) * plotH;
      return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), d };
    });
    let pathD = `M ${pts[0].x} ${pts[0].y}`;
    for (let i = 1; i < pts.length; i++) {
      const p0 = pts[i - 1];
      const p1 = pts[i];
      const cx = ((p0.x + p1.x) / 2).toFixed(1);
      pathD += ` C ${cx} ${p0.y}, ${cx} ${p1.y}, ${p1.x} ${p1.y}`;
    }
    const baseLine = padT + plotH;
    const areaD = `${pathD} L ${pts[pts.length - 1].x} ${baseLine} L ${pts[0].x} ${baseLine} Z`;
    const gradId = `bwEmoGrad_${opts.id || "main"}`;
    const grid = [0, 0.5, 1].map((r) => {
      const gy = (padT + plotH * (1 - r)).toFixed(1);
      const gv = Math.round(maxV * r);
      return `<line x1="${padL}" y1="${gy}" x2="${w - padR}" y2="${gy}" stroke="#e8edf5" stroke-width="1"/><text x="${padL - 4}" y="${Number(gy) + 3}" text-anchor="end" font-size="9.5" fill="#94a3b8">${gv}</text>`;
    }).join("");
    const dots = pts.map((p, i) => {
      const lu = Number(p.d.limit_up) || 0;
      const stroke = lu >= 60 ? "#dc2626" : lu < 30 ? "#16a34a" : "#2563eb";
      const r = i === pts.length - 1 ? 4 : 2.6;
      const tip = `${esc(p.d.date)} 涨停 ${lu} · 连板 ${p.d.streak} · 最高 ${p.d.max_height} 板 · 晋级率 ${p.d.promotion_rate_pct ?? "--"}%`;
      return `<circle cx="${p.x}" cy="${p.y}" r="${r}" fill="#fff" stroke="${stroke}" stroke-width="2"><title>${tip}</title></circle>`;
    }).join("");
    const ticks = [];
    if (list.length >= 1) ticks.push({ x: pts[0].x, t: String(list[0].date || "").slice(5), a: "start" });
    if (list.length >= 5) {
      const mid = Math.floor((list.length - 1) / 2);
      ticks.push({ x: pts[mid].x, t: String(list[mid].date || "").slice(5), a: "middle" });
    }
    if (list.length >= 2) ticks.push({ x: pts[pts.length - 1].x, t: String(list[list.length - 1].date || "").slice(5), a: "end" });
    const tickXml = ticks.map((tk) => `<text x="${tk.x}" y="${h - 4}" text-anchor="${tk.a}" font-size="9.5" fill="#94a3b8">${esc(tk.t)}</text>`).join("");
    return `<svg class="bw-emo-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="近10日涨停家数情绪曲线">
      <defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#2563eb" stop-opacity="0.18"/><stop offset="100%" stop-color="#2563eb" stop-opacity="0.01"/></linearGradient></defs>
      ${grid}
      <path d="${areaD}" fill="url(#${gradId})"/>
      <path d="${pathD}" fill="none" stroke="#2563eb" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      ${dots}
      ${tickXml}
    </svg>`;
  }
  window.renderEmotionSvgChart = renderEmotionSvgChart;

  function renderMacroPulse(d) {
    const host = document.getElementById("mvMacroPulse");
    if (!host) return;
    const m = d?.margin || {};
    const em = d?.emotion || {};
    const ef = d?.etf_shares || {};

    const mSeries = m.series || [];
    const maxAbsNb = Math.max(1, ...mSeries.map((x) => Math.abs(Number(x.net_buy_yi) || 0)));
    const mBars = mSeries.map((x) => {
      const h = Math.max(14, Math.round((Math.abs(Number(x.net_buy_yi) || 0) / maxAbsNb) * 100));
      const cls = Number(x.net_buy_yi) >= 0 ? "is-up" : "is-down";
      return `<i class="${cls}" style="height:${h}%" title="${esc(x.date)} 两融净买入 ${esc(x.net_buy_yi)} 亿"></i>`;
    }).join("");

    const eDays = em.days || [];
    const eLat = em.latest;
    const yp = em.yesterday_premium || {};
    const ypTone = yp.feedback_grade === "strong" ? "is-good" : yp.feedback_grade === "cold" ? "is-danger" : "is-caution";
    const ypAvg = Number(yp.avg_premium_pct || 0);
    const ypPill = yp.ok
      ? `<span class="bw-pill ${ypTone}" title="昨日(${esc(yp.prev_day)})涨停 ${yp.sample_count} 只今日平均涨跌 · ${esc(yp.feedback_label)}">昨涨停 ${ypAvg >= 0 ? "+" : ""}${ypAvg.toFixed(2)}%</span>`
      : "";
    const emoSvg = renderEmotionSvgChart(eDays, { id: "macro", height: 96 });

    const etfRows = (ef.items || []).slice(0, 5).map((x) => {
      const dTxt = x.delta_yi == null ? "基准已存" : ((x.delta_yi >= 0 ? "+" : "") + x.delta_yi.toFixed(2) + "亿份");
      const dCls = x.delta_yi == null ? "" : (x.delta_yi > 0 ? "bw-pos" : x.delta_yi < 0 ? "bw-neg" : "");
      return `<div class="bw-etf-row"><b>${esc(x.name)} <small style="font-weight:400;color:#787b99">${esc(x.code)}</small></b><span>${x.shares_yi.toFixed(1)}亿份 <em class="${dCls}" style="font-style:normal">${esc(dTxt)}</em></span></div>`;
    }).join("");

    host.innerHTML = `
      <article class="bw-card">
        <div class="bw-card-head"><b>两融杠杆资金</b><span class="bw-src">${esc(m.source || "东财两融")} · ${esc(m.date || "")}</span></div>
        ${m.ok ? `
          <div class="bw-big">${Number(m.balance_yi || 0).toLocaleString("zh-CN", { maximumFractionDigits: 1 })} <small style="font-size:12px;font-weight:500;color:#6c6f8e">亿元</small></div>
          <div class="bw-sub">
            <span class="bw-pill ${Number(m.trend_5d_yi) >= 0 ? "is-good" : "is-caution"}">${esc(m.trend_label || "")}</span>
            <span>当日净买入 <b class="${Number(m.net_buy_yi) >= 0 ? "bw-pos" : "bw-neg"}">${m.net_buy_yi >= 0 ? "+" : ""}${m.net_buy_yi}亿</b></span>
          </div>
          <div class="bw-mini-bars" aria-label="近10日两融净买入">${mBars}</div>
        ` : `<div class="bw-sub">暂未拉取到最新两融数据</div>`}
      </article>

      <article class="bw-card">
        <div class="bw-card-head"><b>短线情绪</b><span class="bw-src">${eDays.length ? `近 ${eDays.length} 日 · 同花顺归档` : esc(em.source || "本地归档")}</span></div>
        ${eLat ? `
          <div class="bw-big" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">${esc(em.emotion_label || "")} <small style="font-size:12.5px;font-weight:600;color:#2563eb">${eLat.limit_up} 家涨停</small>${ypPill}</div>
          <div class="bw-emo-kpis">
            <span><small>连板</small><b>${eLat.streak}</b></span>
            <span><small>最高</small><b>${eLat.max_height}板</b></span>
            <span><small>晋级率</small><b>${eLat.promotion_rate_pct != null ? eLat.promotion_rate_pct + "%" : "—"}</b></span>
            <span><small>昨红盘率</small><b>${yp.ok ? Number(yp.positive_ratio_pct || 0).toFixed(0) + "%" : "—"}</b></span>
          </div>
          ${emoSvg}
        ` : `<div class="bw-sub">暂无多日涨停归档，盘后复盘将自动累积。</div>`}
      </article>

      <article class="bw-card">
        <div class="bw-card-head"><b>交易所官方 ETF 份额</b><button type="button" class="bw-refresh" id="bwMacroRefresh">刷新</button></div>
        ${etfRows ? `<div class="bw-etf-list">${etfRows}</div><div class="bw-sub" style="margin-top:6px"><span class="bw-src">来源：${esc(ef.source || "上交所/深交所")} · ${esc(ef.date || "")}</span></div>` : `<div class="bw-sub">暂未获取到最新 ETF 份额</div>`}
      </article>
    `;
    document.getElementById("bwMacroRefresh")?.addEventListener("click", () => loadMacroPulse(true));
  }

  async function loadMacroPulse(force = false) {
    const host = document.getElementById("mvMacroPulse");
    if (!host) return;
    try {
      const r = await apiGet("/api/market/macro-pulse" + (force ? "?refresh=1" : ""));
      if (r && r.ok) renderMacroPulse(r);
    } catch {
      host.innerHTML = "";
    }
  }

  function renderBuyerAudit(d) {
    const host = document.getElementById("spBuyerAuditCard");
    if (!host || !d || !d.ok) return;
    const tone = d.grade === "danger" ? "is-danger" : d.grade === "caution" ? "is-caution" : "is-good";
    const flags = [
      ...(d.red_flags || []).map((x) => `<span class="bw-pill is-danger">🔴 ${esc(x)}</span>`),
      ...(d.yellow_flags || []).map((x) => `<span class="bw-pill is-caution">🟡 ${esc(x)}</span>`),
      ...(d.green_highlights || []).slice(0, 4).map((x) => `<span class="bw-pill is-good">🟢 ${esc(x)}</span>`),
    ].join("");

    const qRows = (d.quarters || []).map((q) => {
      const rCls = q.rev_yoy == null ? "" : q.rev_yoy >= 0 ? "bw-pos" : "bw-neg";
      const pCls = q.profit_yoy == null ? "" : q.profit_yoy >= 0 ? "bw-pos" : "bw-neg";
      return `<tr>
        <td>${esc(q.period)}</td>
        <td class="${rCls}">${pct(q.rev_yoy)}</td>
        <td class="${pCls}">${pct(q.profit_yoy)}</td>
        <td>${q.roe != null ? q.roe.toFixed(1) + "%" : "—"}</td>
        <td>${q.ocf_ps != null ? "¥" + q.ocf_ps.toFixed(2) : "—"}</td>
      </tr>`;
    }).join("");

    const bizRows = (d.business_mix || []).map((b) => `
      <div class="bw-biz-item">
        <div class="bw-biz-top"><span>${esc(b.item_name)}</span><span><b>${b.revenue_pct != null ? b.revenue_pct + "%" : "—"}</b>${b.gross_margin_pct != null ? ` · 毛利 ${b.gross_margin_pct}%` : ""}</span></div>
        <div class="bw-bar-bg"><i style="width:${Math.min(100, Math.max(4, Number(b.revenue_pct) || 0))}%"></i></div>
      </div>
    `).join("");

    const val = d.valuation || {};
    const vTone = val.valuation_grade === "undervalued"
      ? "is-good"
      : val.valuation_grade === "overvalued"
        ? "is-danger"
        : val.valuation_grade === "rich"
          ? "is-caution"
          : "is-soft";
    const valBlock = (!d.is_etf && val.ok) ? `
      <div class="bw-val-strip">
        <div class="bw-val-head">
          <div class="bw-val-tags">
            <b style="font-size:12.5px;color:#211d49">买方估值锚</b>
            <span class="bw-pill is-soft">${esc(val.company_type_label || "")}</span>
            <span class="bw-pill ${vTone}">${esc(val.valuation_label || "")}</span>
          </div>
          <span class="bw-src">${esc(val.framework_label || "")}${val.industry ? ` · ${esc(val.industry)}` : ""}</span>
        </div>
        ${(val.metrics || []).length ? `<div class="bw-val-kpis">${val.metrics.map((m) => `<div class="bw-val-kpi"><small>${esc(m.label)}</small><b>${esc(m.value)}</b></div>`).join("")}</div>` : ""}
        <div class="bw-val-note">${esc(val.plain_note || "")}</div>
      </div>
    ` : "";

    host.innerHTML = `
      <div class="bw-audit-head">
        <h3>买方基本面排雷 & 财报拐点 <span class="bw-pill ${tone}">${esc(d.verdict_label)}</span><span class="bw-pill is-soft">${esc(d.inflection_label || "")}</span></h3>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="bw-src">${esc((d.sources_used || []).join(" · "))}</span>
          <button type="button" class="bw-refresh" id="bwAuditRefresh">刷新</button>
        </div>
      </div>
      <p class="bw-summary">${esc(d.plain_summary || "")}</p>
      ${flags ? `<div class="bw-flags">${flags}</div>` : ""}
      ${valBlock}
      ${(!d.is_etf && (qRows || bizRows)) ? `
        <div class="bw-audit-grid">
          ${qRows ? `<div class="bw-table-wrap"><table class="bw-table"><thead><tr><th>报告期</th><th>营收同比</th><th>利润同比</th><th>ROE</th><th>每股现金流</th></tr></thead><tbody>${qRows}</tbody></table></div>` : ""}
          ${bizRows ? `<div class="bw-biz-list"><div style="font-size:12px;font-weight:700;color:#4f5273">主营产品构成</div>${bizRows}</div>` : ""}
        </div>
      ` : ""}
    `;
    document.getElementById("bwAuditRefresh")?.addEventListener("click", () => loadBuyerAudit(d.code, true));
    window.dispatchEvent(new CustomEvent("pilot-buyer-audit", { detail: d }));
  }

  async function loadBuyerAudit(code, force = false) {
    const host = document.getElementById("spBuyerAuditCard");
    if (!host || !code) return;
    if (!force && code === lastAuditCode && host.dataset.loaded === "1") return;
    lastAuditCode = code;
    host.dataset.loaded = "0";
    host.innerHTML = `<div class="bw-sub">正在并发拉取 F10 财报、主营构成、质押与解禁排雷数据…</div>`;
    try {
      const r = await apiGet("/api/stock/buyer-audit?code=" + encodeURIComponent(code) + (force ? "&refresh=1" : ""));
      if (r && r.ok) {
        host.dataset.loaded = "1";
        renderBuyerAudit(r);
      }
    } catch {
      host.innerHTML = `<div class="bw-sub">买方排雷数据暂时不可用，请稍后点击刷新。</div>`;
    }
  }

  function renderPortfolioHealth(d) {
    const host = document.getElementById("spPortfolioHealth");
    if (!host || !d || !d.ok) return;
    const m = d.metrics || {};
    const numCls = d.grade === "danger" ? "is-danger" : d.grade === "caution" ? "is-caution" : "is-good";
    host.innerHTML = `
      <div class="bw-port-top">
        <div class="bw-score-box">
          <div class="bw-score-num ${numCls}">${d.score}</div>
          <div>
            <b style="font-size:14.5px;color:#211d49">持仓组合健康体检</b>
            <div class="bw-sub" style="margin-top:2px">${esc(d.summary || "")}</div>
          </div>
        </div>
        <div class="bw-switch" role="tablist" aria-label="体检账本">
          <button type="button" role="tab" aria-pressed="${portBook === "real"}" data-bw-book="real">实盘手记</button>
          <button type="button" role="tab" aria-pressed="${portBook === "paper"}" data-bw-book="paper">模拟盘</button>
        </div>
      </div>
      <div class="bw-kpis">
        <div class="bw-kpi"><small>总仓位占比</small><b>${m.position_pct ?? 0}%</b></div>
        <div class="bw-kpi"><small>最大单票权重</small><b>${m.max_single_pct ?? 0}%</b></div>
        <div class="bw-kpi"><small>止损覆盖率</small><b>${m.stop_coverage_pct ?? 0}%</b></div>
        <div class="bw-kpi"><small>同时止损最大亏</small><b>¥${Number(m.worst_loss_yuan || 0).toFixed(0)}（${m.worst_loss_pct ?? 0}%）</b></div>
      </div>
      ${(d.warnings || []).length ? `<div class="bw-flags">${d.warnings.map((w) => `<span class="bw-pill is-caution">⚠️ ${esc(w)}</span>`).join("")}</div>` : ""}
      ${(d.suggestions || []).length ? `<ul class="bw-list">${d.suggestions.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}
      ${(d.score < 85 || (d.warnings || []).length) ? `<div class="bw-reb-bar"><button type="button" class="bw-reb-btn" id="bwGenRebalance">🎯 生成调仓优化方案</button></div><div id="bwRebalanceBox"></div>` : ""}
    `;
    host.querySelectorAll("[data-bw-book]").forEach((btn) => {
      btn.onclick = () => {
        portBook = btn.dataset.bwBook;
        loadPortfolioHealth();
      };
    });
    document.getElementById("bwGenRebalance")?.addEventListener("click", () => loadRebalancePlan());
  }

  async function loadRebalancePlan() {
    const box = document.getElementById("bwRebalanceBox");
    if (!box) return;
    box.innerHTML = `<div class="bw-sub">正在测算最优减仓股数与止损保护…</div>`;
    try {
      const r = await apiGet("/api/holdings/portfolio-rebalance?book=" + encodeURIComponent(portBook));
      if (!r || !r.ok) throw Error(r?.error || "测算失败");
      const acts = r.actions || [];
      const rowsHtml = acts.map((a) => `
        <div class="bw-reb-row">
          <div>
            <b>${esc(a.name)} <small style="font-weight:400;color:#787b99">${esc(a.code)}</small></b>
            <span class="bw-pill ${a.type === "TRIM" ? "is-caution" : "is-soft"}">${a.type === "TRIM" ? `减仓 ${a.qty} 股` : `止损 ¥${a.stop_loss}`}</span>
            ${a.pending_t1 ? `<span class="bw-pill is-danger">T+1 锁定</span>` : ""}
          </div>
          <small>${esc(a.reason || "")}</small>
        </div>
      `).join("");
      box.innerHTML = `
        <div class="bw-reb-panel">
          <div class="bw-reb-head">
            <span><b>体检分预计：${r.before_score} → <em class="bw-pos">${r.projected_score} 分</em>（${r.score_gain >= 0 ? "+" : ""}${r.score_gain}）</b> · 总仓位 ${r.before_position_pct}% → ${r.projected_position_pct}% · 释放现金 <b>¥${Number(r.released_cash_yuan || 0).toFixed(0)}</b></span>
            ${acts.length ? (portBook === "paper"
              ? `<button type="button" class="bw-apply-btn" id="bwApplyRebalance">⚡ 一键应用至模拟盘</button>`
              : `<button type="button" class="bw-reb-btn" id="bwGoRealSemi">去实盘半自动挂单 →</button>`) : ""}
          </div>
          ${rowsHtml || `<div class="bw-sub">当前无需调仓。</div>`}
          <div id="bwApplyResult"></div>
        </div>
      `;
      document.getElementById("bwApplyRebalance")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = "应用中…";
        try {
          const ar = await apiPost("/api/holdings/portfolio-rebalance/apply", {});
          const out = document.getElementById("bwApplyResult");
          if (ar && ar.ok) {
            if (out) out.innerHTML = `<div class="bw-sub" style="color:#046c4e;font-weight:600;margin-top:6px">✓ ${esc(ar.summary || "已挂单")}</div>`;
            if (typeof showToast === "function") showToast(ar.summary || "已应用模拟盘调仓", "ok");
            btn.textContent = "已应用至模拟盘";
          } else {
            throw Error(ar?.error || "应用失败");
          }
        } catch (err) {
          btn.disabled = false;
          btn.textContent = "⚡ 一键应用至模拟盘";
          if (typeof showToast === "function") showToast(err.message || "应用失败", "error");
        }
      });
      document.getElementById("bwGoRealSemi")?.addEventListener("click", () => {
        if (typeof switchTab === "function") switchTab("plan", "execute");
      });
    } catch (e) {
      box.innerHTML = `<div class="bw-sub">测算失败：${esc(e.message || "请重试")}</div>`;
    }
  }

  async function loadPortfolioHealth() {
    const host = document.getElementById("spPortfolioHealth");
    if (!host) return;
    try {
      const r = await apiGet("/api/holdings/portfolio-health?book=" + encodeURIComponent(portBook));
      if (r && r.ok) renderPortfolioHealth(r);
    } catch {
      host.innerHTML = "";
    }
  }

  window.buyerWidgets = { loadMacroPulse, loadBuyerAudit, loadPortfolioHealth };

  window.addEventListener("pilot-nav", (e) => {
    const tab = e.detail?.tab || (typeof state !== "undefined" ? state.activeTab : "");
    if (tab === "desk") loadMacroPulse(false);
    else if (tab === "chart" && typeof state !== "undefined" && state.currentCode) loadBuyerAudit(state.currentCode, false);
    else if (tab === "holdings") loadPortfolioHealth();
  });

  document.addEventListener("pilot-ready", () => {
    if (typeof loadChartView === "function" && !loadChartView._bwWrapped) {
      const orig = loadChartView;
      window.loadChartView = function (code, ...rest) {
        const res = orig.call(this, code, ...rest);
        if (code) loadBuyerAudit(code, false);
        return res;
      };
      window.loadChartView._bwWrapped = true;
    }
    const tab = typeof state !== "undefined" ? state.activeTab : "desk";
    if (tab === "desk") loadMacroPulse(false);
    else if (tab === "chart" && state.currentCode) loadBuyerAudit(state.currentCode, false);
    else if (tab === "holdings") loadPortfolioHealth();
  });
})();
