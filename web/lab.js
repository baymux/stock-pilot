// Stock Pilot v1.3 - v1.6 模块化前端：
//   - 策略实验室（组合级逐日回测 + 小资金/费用/滑点对照实验）
//   - A/B/C 情报来源归因与拦截效果审计
//   - 每日三项账务对账 / 交易日历状态 / Run-ID 持久化运行记录 / 一致性数据库备份
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  async function reqJson(url, opts) {
    const r = await fetch(url, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {}));
    return r.json();
  }

  function toast(msg, kind) {
    if (typeof window.showToast === "function") window.showToast(msg, kind || "ok");
  }

  // ==================== v1.3 对账 / 交易日历 / 运行记录 / 备份 ====================
  function renderReconcileAndRuns(d) {
    const calEl = $("atCalendarLine");
    if (calEl && d && d.calendar) {
      const c = d.calendar;
      const nextTxt = c.next_trading_day ? `｜下一交易日：${c.next_trading_day}` : "";
      calEl.textContent = `北京时间 ${c.market_time} ｜ ${c.phase_label}${nextTxt}`;
    }

    const box = $("atReconcileBox");
    if (box && d && d.reconcile) {
      const rec = d.reconcile;
      const eqs = (rec.equations || [])
        .map(
          (e) =>
            `<span class="at-fuse-pill ${e.ok ? "" : "bad"}">${e.ok ? "✅" : "⚠️"} ${esc(e.label)}：${esc(e.detail)}</span>`
        )
        .join(" ");
      box.innerHTML = `<div style="margin-bottom:6px"><strong>${esc(rec.summary)}</strong></div><div class="at-fuse-strip" style="border-top:none;padding-top:2px;margin-top:0">${eqs}</div>`;
    }

    const runsBody = $("atRunsBody");
    if (runsBody && d && Array.isArray(d.recent_runs)) {
      const rows = d.recent_runs;
      runsBody.innerHTML = rows.length
        ? rows
            .map((r) => {
              const failTxt = (r.failed_symbols || []).length ? `｜失败：${r.failed_symbols.join("、")}` : "";
              const badgeCls = r.status === "ok" ? "tag-etf" : r.status === "partial" ? "tag-neutral" : "tag-risk";
              return `<tr>
                <td class="col-nowrap small"><div>${esc(r.finished_at)}</div><div class="muted">${esc(r.run_id)}</div></td>
                <td class="col-nowrap small">${esc(r.mode === "qmt" ? "QMT" : "模拟盘")} · #${esc(r.session_id)}</td>
                <td><span class="tag ${badgeCls}">${esc(r.status)}</span></td>
                <td class="num small">${r.ok_count} / ${r.stale_count} / ${r.error_count}</td>
                <td class="reason-wrap small">${esc(r.summary + failTxt)}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="5" class="center muted pad-lg">暂无运行记录。</td></tr>`;
    }
  }

  window.refreshAutoTradeExtras = function (statusData) {
    renderReconcileAndRuns(statusData);
  };

  async function runReconcileNow() {
    const res = await reqJson("/api/reconcile/run", { method: "POST", body: "{}" });
    if (res.ok) {
      renderReconcileAndRuns({ reconcile: res.paper });
      toast(res.paper.ok ? "三项账务恒等式全部一致" : "发现账务差额，请立即核对！", res.paper.ok ? "ok" : "err");
    }
  }

  async function backupDbNow() {
    const btn = $("btnDbBackup");
    if (btn) btn.disabled = true;
    try {
      const res = await reqJson("/api/db/backup", { method: "POST", body: "{}" });
      toast(res.message || res.error || "备份完成", res.ok ? "ok" : "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function cleanupDbBloat() {
    const btn = $("btnDbCleanup");
    if (btn) btn.disabled = true;
    try {
      const res = await reqJson("/api/db/cleanup-bloat", { method: "POST", body: "{}" });
      toast(res.message || res.error || "清理完成", res.ok ? "ok" : "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ==================== v1.4 组合级逐日回测 & 小资金对照实验 ====================
  function trendComparison(r) {
    const b = r.short_reference;
    if (r.style !== "trend" || !b) return "";
    const pct = x => Number.isFinite(x) ? x.toFixed(2) + "%" : "未知";
    const delta = r.total_return_pct - b.total_return_pct;
    const cells = x => `<td class="num">${pct(x.total_return_pct)}</td>
      <td class="num">${pct(x.max_drawdown_pct)}</td><td class="num">${pct(x.avg_utilization_pct)}</td>
      <td class="num">${Number(x.entry_filled_count)}</td><td class="num">${Number(x.total_fees).toFixed(2)}</td>`;
    const blocked = r.rejection_counts?.cost_limit || 0;
    const summary = !r.trading_days ? "缺少有效样本" : !r.entry_filled_count ? "过滤后没有成交" :
      !b.entry_filled_count ? "原短线没有成交" : `收益差 ${delta > 0 ? "+" : ""}${delta.toFixed(2)} 个百分点`;
    return `<section id="trendCompare" class="mt-8" aria-label="组合策略对照">
      <strong>同一批行情 · ${summary}</strong>
      <div class="table-card mt-8"><table class="data-table">
        <thead><tr><th>策略</th><th class="num">净收益率</th><th class="num">最大回撤</th><th class="num">平均仓位</th><th class="num">买入次数</th><th class="num">费用（元）</th></tr></thead>
        <tbody><tr><td>原短线</td>${cells(b)}</tr><tr><td>趋势与成本过滤</td>${cells(r)}</tr></tbody>
      </table></div>
      <p class="small muted">只在 20 日均线高于走升的 60 日均线时参与。预计往返费用和滑点超过 0.80% 时跳过，本次拦截 ${Number(blocked)} 次。卖出当日及下一交易日不再入场。</p>
      <p class="small muted">收盘触及 3% 止损、6% 止盈、跌破 20 日线或持有满 20 个交易日后，下一可交易日开盘模拟卖出。空仓和低仓位也可能减少亏损。仅用于历史研究。</p>
    </section>`;
  }

  function renderPortfolioBt(r) {
    const el = $("labBtSummary");
    if (!el) return;
    if (!r || !r.ok) {
      el.innerHTML = `<span style="color:#b91c1c">❌ ${esc((r && r.error) || "回测失败")}</span>`;
      return;
    }
    const bmeta = r.benchmark_meta || {};
    const benchLabel = bmeta.name || "沪深300";
    const benchTxt =
      r.benchmark_status === "ok"
        ? `${benchLabel} ${r.benchmark_return_pct > 0 ? "+" : ""}${r.benchmark_return_pct}%（超额 ${r.excess_return_pct > 0 ? "+" : ""}${r.excess_return_pct}%）`
        : "不可计算（基准缺失）";
    const rej = r.rejection_counts || {};
    const is = r.in_sample || {};
    const oos = r.out_of_sample || {};
    const adjWarn = r.adjust_warning
      ? `<div class="small" style="color:#b45309;margin-top:4px">⚠️ ${esc(r.adjust_warning)}</div>`
      : "";
    const metaRows = Object.entries(r.sample_metadata || {})
      .map(([c, m]) => `${esc(c)}(${esc(m.source)}/${esc(m.adjust)}/${esc(m.volume_unit)})`)
      .join("、");
    el.innerHTML = `
      <div class="kpi-grid mt-8">
        <div class="card kpi-card"><div class="kpi-label">期末净值 / 收益率</div><div class="kpi-val small-val">¥${Number(r.final_equity).toLocaleString()}</div><div class="kpi-sub">${r.total_return_pct >= 0 ? "+" : ""}${r.total_return_pct}% ｜ ${esc(benchTxt)}</div></div>
        <div class="card kpi-card"><div class="kpi-label">最大回撤 / 持续期</div><div class="kpi-val small-val">-${r.max_drawdown_pct}%</div><div class="kpi-sub">最长回撤 ${r.max_drawdown_days} 交易日</div></div>
        <div class="card kpi-card"><div class="kpi-label">样本内 vs 样本外 (OOS)</div><div class="kpi-val small-val">${is.return_pct}% / ${oos.return_pct}%</div><div class="kpi-sub">样本外胜率 ${oos.win_rate == null ? "暂无样本" : oos.win_rate + "%"}（${oos.trade_count}笔）</div></div>
        <div class="card kpi-card"><div class="kpi-label">成交 / 拒单 / 利用率</div><div class="kpi-val small-val">${r.trade_count}笔 / ${r.rejected_total}拒</div><div class="kpi-sub">资金拒 ${rej.insufficient_cash || 0} / 零量拒 ${rej.zero_volume || 0} ｜ 均仓 ${r.avg_utilization_pct}%</div></div>
        <div class="card kpi-card"><div class="kpi-label">费用磨损 / 滑点</div><div class="kpi-val small-val">¥${Number(r.total_fees).toFixed(2)}</div><div class="kpi-sub">占本金 ${r.fee_drag_pct}% ｜ 滑点 ${r.slippage_bps}bps</div></div>
      </div>
      <div class="small muted mt-8">${esc(r.label)} ｜ 区间：${esc(r.date_range)}（${r.trading_days} 交易日）｜ 基准口径：${esc(bmeta.return_basis || "close_to_close")}</div>
      <div class="small muted mt-4">每笔平均盈利与平均亏损之比 ${r.profit_loss_ratio ?? "样本不足"} · 双边成交额占初始资金 ${r.turnover_pct ?? "--"}% · 最大回撤日 ${esc(r.drawdown_date || "无")}</div>
      <div class="small muted mt-4">规则：${esc(r.execution_rules || "")}</div>
      <div class="small muted mt-4">样本溯源：${metaRows || esc((r.sample_codes || []).join(", "))}</div>
      ${r.credibility_evidence ? `<div class="fp-strip"><strong>🧾 回测输入指纹：</strong><code>${esc(r.credibility_evidence.fingerprint_sha256)}</code> ｜ 规则版本 <code>${esc(r.credibility_evidence.rule_version)}</code> ｜ 费率模板 <code>${esc(r.credibility_evidence.fee_profile)}</code> ｜ 缺失量拒撮 <strong>${r.credibility_evidence.missing_volume_rejected || 0}</strong> ｜ 零量拒撮 <strong>${r.credibility_evidence.zero_volume_rejected || 0}</strong></div>` : ""}
      ${trendComparison(r)}
      ${adjWarn}
    `;
  }

  async function runPortfolioBt() {
    const btn = $("btnRunPortfolioBt");
    const el = $("labBtSummary");
    if (btn) btn.disabled = true;
    if (el) el.textContent = "正在运行组合级逐日回测…";
    try {
      const r = await reqJson("/api/backtest/portfolio", {
        method: "POST",
        body: JSON.stringify({
          pool: $("labPool") ? $("labPool").value : "etf",
          style: $("labStyle") ? $("labStyle").value : "short",
          profile: $("labProfile").value,
          initial_cash: Number($("labCash") ? $("labCash").value : 10000),
          slippage_bps: Number($("labSlip") ? $("labSlip").value : 0),
          benchmark: $("labBench") ? $("labBench").value : "000300",
        }),
      });
      renderPortfolioBt(r);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function runCapExperiments() {
    const btn = $("btnRunCapExp");
    const wrap = $("labExpWrap");
    if (btn) btn.disabled = true;
    if (wrap) wrap.innerHTML = `<div class="small muted">正在运行本金/费率/滑点 6 组对照实验…</div>`;
    try {
      const r = await reqJson("/api/backtest/experiments", {
        method: "POST",
        body: JSON.stringify({
          pool: $("labPool") ? $("labPool").value : "etf",
          profile: $("labProfile").value,
          style: $("labStyle") ? $("labStyle").value : "short",
          benchmark: $("labBench") ? $("labBench").value : "000300",
        }),
      });
      if (!r || !r.ok) {
        if (wrap) wrap.innerHTML = `<div class="small" style="color:#b91c1c">实验失败：${esc((r && r.error) || "")}</div>`;
        return;
      }
      const rows = (r.experiments || [])
        .map(
          (e) => `<tr>
            <td><strong>${esc(e.experiment)}</strong></td>
            <td class="num">${e.trade_count}</td>
            <td class="num">${e.insufficient_cash_rejects}</td>
            <td class="num">${e.avg_utilization_pct}%</td>
            <td class="num">${e.fee_drag_pct}%</td>
            <td class="num">${e.total_return_pct >= 0 ? "+" : ""}${e.total_return_pct}%</td>
            <td class="num">${e.oos_return_pct >= 0 ? "+" : ""}${e.oos_return_pct}%</td>
            <td class="num">-${e.max_drawdown_pct}%</td>
          </tr>`
        )
        .join("");
      if (wrap) {
        wrap.innerHTML = `
          <div class="table-card mt-8">
            <table class="data-table">
              <thead><tr><th>实验组</th><th class="num">成交数</th><th class="num">买不起拒单</th><th class="num">均资金利用</th><th class="num">费用占本金</th><th class="num">总收益</th><th class="num">样本外OOS</th><th class="num">最大回撤</th></tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
          <div class="small muted mt-8">${esc(r.note)}</div>
        `;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ==================== v1.5 A/B/C 情报归因与拦截效果审计 ====================
  async function loadIntelEval() {
    const wrap = $("labIntelEvalWrap");
    if (!wrap) return;
    wrap.textContent = "正在加载 A/B/C 情报来源归因与拦截审计…";
    try {
      const res = await reqJson("/api/intel/eval");
      if (!res.ok) throw new Error(res.error || "加载失败");
      const d = res.data;
      const gRows = (d.by_channel_group || [])
        .map(
          (g) => `<tr>
            <td><strong>${esc(g.label)}</strong></td>
            <td class="num">${g.count}</td>
            <td class="num">${g.evaluated_5d_count}</td>
            <td class="num">${g.avg_r5d_pct == null ? "--" : (g.avg_r5d_pct >= 0 ? "+" : "") + g.avg_r5d_pct + "%"}</td>
            <td class="num">${g.win_rate_5d == null ? "--" : g.win_rate_5d + "%"}</td>
            <td class="num">${g.avg_mae_pct == null ? "--" : g.avg_mae_pct + "%"}</td>
            <td class="num">${g.avg_lag_min} 分</td>
          </tr>`
        )
        .join("");
      const sRows = (d.by_decision_status || [])
        .map(
          (s) => `<tr>
            <td><strong>${esc(s.label)}</strong></td>
            <td class="num">${s.count}</td>
            <td class="num">${s.evaluated_5d_count}</td>
            <td class="num">${s.avg_r5d_pct == null ? "--" : (s.avg_r5d_pct >= 0 ? "+" : "") + s.avg_r5d_pct + "%"}</td>
            <td class="num">${s.avg_mae_pct == null ? "--" : s.avg_mae_pct + "%"}</td>
          </tr>`
        )
        .join("");
      const usageTxt = (d.channel_usage_today || [])
        .map((u) => `${esc(u.channel_id)}: ${u.call_count} 次`)
        .join(" ｜ ") || "今日暂无外部情报配额消耗";

      wrap.innerHTML = `
        <div class="small muted" style="margin-bottom:6px">累计审计记录 <strong>${d.total_signals}</strong> 条 ｜ 今日渠道配额：${usageTxt}</div>
        <div class="table-card">
          <table class="data-table">
            <thead><tr><th>情报来源分组</th><th class="num">信号数</th><th class="num">满5日样本</th><th class="num">5日均收益</th><th class="num">5日胜率</th><th class="num">均MAE</th><th class="num">平均延迟</th></tr></thead>
            <tbody>${gRows || `<tr><td colspan="7" class="center muted pad-lg">暂无归因记录（访问「🌳 情报决策树」会自动沉淀）。</td></tr>`}</tbody>
          </table>
        </div>
        ${sRows ? `<div class="table-card mt-8"><table class="data-table"><thead><tr><th>决策分类（含风控拦截对比）</th><th class="num">信号数</th><th class="num">满5日样本</th><th class="num">5日均收益</th><th class="num">均MAE</th></tr></thead><tbody>${sRows}</tbody></table></div>` : ""}
        <div class="small muted mt-8">${esc(d.note)}</div>
      `;
    } catch (e) {
      wrap.textContent = "加载失败：" + e.message;
    }
  }

  // ==================== v1.8 全市场快照分层快筛 ====================
  async function runMarketSnapshot(force = false) {
    const controls = ["btnRunSnapshot", "btnForceSnapshot", "snapScope", "snapBudget"].map($).filter(Boolean);
    const wrap = $("labSnapshotWrap");
    if (!wrap || wrap.getAttribute("aria-busy") === "true") return;
    const scope = $("snapScope").value;
    const budgetEl = $("snapBudget");
    if (budgetEl.validity.badInput || Number(budgetEl.value) < 0) {
      wrap.textContent = "预算必须是非负金额";
      return;
    }
    const params = new URLSearchParams({scope, limit: "25", refresh: force ? "1" : "0"});
    if (budgetEl.value !== "") params.set("budget", budgetEl.value);
    controls.forEach(el => el.disabled = true);
    wrap.setAttribute("aria-busy", "true");
    wrap.textContent = "正在核验名单、行情和停牌信息，整批完成后展示结果…";
    try {
      const r = await reqJson("/api/market/snapshot?" + params);
      if (!r || !r.ok) {
        const m = (r && r.meta) || {};
        const keepMsg = r && r.last_complete_meta
          ? `（已保留上次完整快照 ${esc(r.last_complete_meta.batch_id || "")}）`
          : "（当前暂无可用的历史完整快照）";
        if (wrap) {
          wrap.innerHTML = `<div class="small" style="color:#b91c1c">❌ ${esc((r && r.error) || "快照拉取失败")}${keepMsg}｜批次 ${esc(m.batch_id || "")}：${m.pages_fetched || 0}/${m.pages_expected || 0} 页</div>`;
        }
        return;
      }
      const m = r.meta || {};
      const ex = r.excluded || {};
      const exTxt = `缺价 ${ex.invalid_price || 0} · 范围外 ${ex.out_of_scope || 0} · ST/退市 ${ex.st_or_delist || 0} · 停牌 ${ex.suspended || 0} · 零量 ${ex.zero_volume || 0} · 低流动性 ${ex.low_liquidity || 0} · 异动 ${ex.extreme_move || 0} · 买不起 ${ex.unaffordable || 0}`;
      const rows = (r.items || [])
        .map(
          (it) => `<tr>
            <td><strong>${esc(it.name)}</strong> <span class="muted small">${esc(it.code)}</span></td>
            <td class="num">¥${Number(it.price).toFixed(it.is_etf ? 3 : 2)}</td>
            <td class="num">${it.pct == null ? "--" : (it.pct >= 0 ? "+" : "") + it.pct + "%"}</td>
            <td class="num">${(Number(it.amount || 0) / 1e8).toFixed(2)}亿</td>
            <td class="num">¥${Number(it.min_lot_cost || 0).toFixed(0)}</td>
            <td class="num">${it.affordable_lots == null ? "--" : it.affordable_lots + "手"}</td>
          </tr>`
        )
        .join("");
      if (wrap) {
        wrap.innerHTML = `
          <div class="small muted" style="margin-bottom:6px">
            <strong>${scope === "etf" ? "场内 ETF" : "沪深股票板块"} · ${r.from_cache ? "缓存" : "本次采集"}</strong>
            · ${m.source === "sse_szse_list+tencent_quote" ? "沪深交易所名单 + 腾讯报价" : esc(m.source === "eastmoney_clist" ? "东方财富" : m.source || "来源未知")}
            · 报价日 ${esc((m.price_dates || []).join("、") || "未知")} · 完成时间 ${esc(m.finished_at || "未知")}<br>
            ${m.complete ? "完整批次" : "覆盖受限"} · 唯一代码 <strong>${m.unique_count}</strong> / ${m.declared_total}
            · 有价且带时间 ${m.priced_count ?? "未知"} · ${m.pages_fetched}/${m.pages_expected} 批 · 重复 ${m.duplicate_count || 0} · 缺失 ${m.missing_count ?? "未知"}
            · ${esc(m.batch_id)}<br>
            ${m.primary_error ? "主源未连接，已对备用来源整批核验。 " : ""}
            ${m.cdr_count ? "含 " + Number(m.cdr_count) + " 只存托凭证，已从筛选范围排除。 " : ""}
            ${m.money_etf_count ? "含 " + Number(m.money_etf_count) + " 只货币 ETF。 " : ""}
            ${esc(r.suspension_note || "")}<br>
            ${r.budget_yuan > 0 ? "预算 ¥" + Number(r.budget_yuan).toFixed(2) : "预算为零，仅展示研究数据"}
            · ${exTxt} · 通过初筛 <strong>${r.passed_count}</strong> 只
            · 展示前 ${(r.items || []).length} 只
          </div>
          <div class="table-card"><table class="data-table"><thead><tr><th>标的</th><th class="num">现价</th><th class="num">涨跌</th><th class="num">成交额</th><th class="num">1手门槛</th><th class="num">可买手数</th></tr></thead><tbody>${rows || `<tr><td colspan="6" class="center muted pad-lg">当前预算与条件无符合标的。</td></tr>`}</tbody></table></div>
          <div class="small muted mt-8">${esc(r.disclaimer || "")}</div>
        `;
      }
    } catch {
      wrap.textContent = "未收到完整快照，请检查本地服务后重试。";
    } finally {
      wrap.removeAttribute("aria-busy");
      controls.forEach(el => el.disabled = false);
    }
  }

  // ==================== v1.9 ETF 份额规模 & PCF 申赎篮子重合度 ====================
  async function loadEtfShares() {
    const btn = $("btnLoadEtfShares");
    const wrap = $("labEtfSharesWrap");
    if (btn) btn.disabled = true;
    if (wrap) wrap.textContent = "正在分别查询上交所与深交所 ETF 份额规模…";
    try {
      const q = $("etfSharesQuery") ? $("etfSharesQuery").value.trim() : "";
      const r = await reqJson(`/api/etf/shares?query=${encodeURIComponent(q)}`);
      if (!r || !r.ok) {
        if (wrap) wrap.innerHTML = `<div class="small" style="color:#b91c1c">查询失败：${esc((r && r.alignment_note) || (r && r.error) || "")}</div>`;
        return;
      }
      const mkTable = (title, obj) => {
        if (!obj || !obj.ok) return `<div class="small muted" style="color:#b91c1c">${esc(title)}：${esc((obj && obj.error) || "暂不可用")}</div>`;
        const covTxt = obj.declared_total
          ? ` ｜ 已加载 ${obj.count}/${obj.declared_total}${obj.complete === false ? "（仅搜索已加载部分）" : ""}`
          : "";
        const emptyMsg = obj.complete === false
          ? `已加载部分未命中（${obj.count}/${obj.declared_total || "?"} 条，列表未拉全，不代表交易所无此代码）`
          : "完整名单无此代码";
        const trs = (obj.items || []).slice(0, 10)
          .map((x) => `<tr><td><strong>${esc(x.name)}</strong> <span class="muted small">${esc(x.code)}</span></td><td class="num">${Number(x.shares_wan).toLocaleString()} 万份</td><td class="small muted">${esc(x.trade_date || "--")}</td></tr>`)
          .join("");
        return `<div class="table-card mt-8"><div class="small muted" style="padding:6px 8px"><strong>${esc(title)}</strong>（日期：${esc(obj.trade_date || "未知")} ｜ ${esc(obj.data_kind)}${covTxt}）</div><table class="data-table"><thead><tr><th>ETF</th><th class="num">份额规模（万份）</th><th>日期</th></tr></thead><tbody>${trs || `<tr><td colspan="3" class="center muted pad-lg">${esc(emptyMsg)}</td></tr>`}</tbody></table></div>`;
      };
      if (wrap) {
        wrap.innerHTML = `
          <div class="small muted">${esc(r.alignment_note)} ｜ ${esc(r.disclaimer)}</div>
          <div class="split-2">${mkTable("上交所 SH", r.sh)}${mkTable("深交所 SZ", r.sz)}</div>
        `;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function calcPcfOverlap() {
    const btn = $("btnCalcPcfOverlap");
    const wrap = $("labPcfOverlapWrap");
    if (btn) btn.disabled = true;
    if (wrap) wrap.textContent = "正在拉取两只 ETF 的公开 PCF 申赎篮子并计算重合度…";
    try {
      const ca = $("pcfCodeA") ? $("pcfCodeA").value.trim() : "510300";
      const cb = $("pcfCodeB") ? $("pcfCodeB").value.trim() : "510500";
      const r = await reqJson(`/api/etf/overlap?code_a=${encodeURIComponent(ca)}&code_b=${encodeURIComponent(cb)}`);
      if (!r || !r.ok) {
        if (wrap) wrap.innerHTML = `<div class="small" style="color:#b91c1c">❌ ${esc((r && r.error) || "PCF 篮子获取失败")}</div>`;
        return;
      }
      const wTxt = r.weight_overlap_pct == null ? `--（${esc(r.weight_note || "无完整权重")}）` : `${r.weight_overlap_pct}%`;
      const warnHtml = r.warning
        ? `<div class="small" style="color:#b45309;margin-bottom:4px">⚠️ ${esc(r.warning)}</div>`
        : "";
      const trs = (r.shared_constituents || []).slice(0, 15)
        .map((s) => `<tr><td><strong>${esc(s.name)}</strong> <span class="muted small">${esc(s.code)}</span></td><td class="num">${s.qty_a == null ? "--" : s.qty_a}</td><td class="num">${s.qty_b == null ? "--" : s.qty_b}</td><td class="small muted">${esc(s.sub_flag_a || "-")} / ${esc(s.sub_flag_b || "-")}</td></tr>`)
        .join("");
      if (wrap) {
        wrap.innerHTML = `
          ${warnHtml}
          <div class="small" style="margin-bottom:6px">
            <strong>${esc(r.code_a)}</strong>（${r.count_a}只，${esc(r.date_a || "未知")}） vs <strong>${esc(r.code_b)}</strong>（${r.count_b}只，${esc(r.date_b || "未知")}）：
            重合 <strong>${r.shared_count}</strong> 只 ｜ Jaccard <strong>${r.jaccard_pct}%</strong> ｜ 占小篮子 <strong>${r.overlap_by_min_pct}%</strong> ｜ 权重重合：${wTxt}
          </div>
          <div class="small muted" style="margin-bottom:6px">${esc(r.disclaimer)}</div>
          <div class="table-card"><table class="data-table"><thead><tr><th>重合成份股</th><th class="num">A篮子股数</th><th class="num">B篮子股数</th><th>替代标志 A/B</th></tr></thead><tbody>${trs || `<tr><td colspan="4" class="center muted pad-lg">两篮子无重合股票成份。</td></tr>`}</tbody></table></div>
        `;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  window.loadStrategyLab = function () {
    loadIntelEval();
  };

  async function runVerifyBacktest() {
    const btn = $("btnVerifyBacktest");
    const wrap = $("labVerifyWrap");
    if (btn) btn.disabled = true;
    if (wrap) wrap.innerHTML = '<div class="muted small">正在执行截断与未来扰动防未来函数自检…</div>';
    try {
      const r = await reqJson("/api/backtest/verify-evidence", {
        method: "POST",
        body: JSON.stringify({
          pool: $("labPool") ? $("labPool").value : "etf",
          style: $("labStyle") ? $("labStyle").value : "short",
          profile: $("labProfile").value,
          initial_cash: Number($("labCash") ? $("labCash").value : 10000),
          slippage_bps: Number($("labSlip") ? $("labSlip").value : 0),
        }),
      });
      if (!wrap) return;
      const items = (r.checks || [])
        .map((c) => `<li>${c.covered === false ? "未覆盖" : c.ok ? "通过" : "失败"} <strong>${esc(c.label)}</strong> — ${esc(c.detail)}${(c.failures || []).map(f => `<div>${esc([f.code,f.signal_date,f.entry_date,f.exit_date,f.reason].join(" · "))}</div>`).join("")}</li>`)
        .join("");
      wrap.innerHTML = `<div class="${r.ok ? "verify-ok" : "verify-bad"}"><strong>${esc(r.summary || r.error || "核验结束")}</strong><ul style="margin:6px 0 0 18px;padding:0;font-size:12px">${items}</ul></div>`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function runWalkforward() {
    const btn = $("btnRunWalkforward");
    const wrap = $("labWfWrap");
    if (btn) btn.disabled = true;
    if (wrap) wrap.innerHTML = '<div class="muted small">正在运行滚动样本外（Walk-Forward OOS）验证…</div>';
    try {
      const r = await reqJson("/api/backtest/walkforward", {
        method: "POST",
        body: JSON.stringify({
          pool: $("labPool") ? $("labPool").value : "etf",
          style: $("labStyle") ? $("labStyle").value : "short",
          profile: $("labProfile").value,
          initial_cash: Number($("labCash") ? $("labCash").value : 10000),
          slippage_bps: Number($("labSlip") ? $("labSlip").value : 0),
        }),
      });
      if (!wrap) return;
      if (!r || !r.ok) {
        wrap.innerHTML = `<div class="verify-bad">${esc((r && (r.summary || r.error)) || "滚动样本外验证失败")}</div>`;
        return;
      }
      const trs = (r.folds || []).map((f) => `<tr>
        <td>#${f.fold}</td>
        <td class="small col-nowrap">${esc(f.train_range)}</td>
        <td class="small col-nowrap">${esc(f.test_range)}</td>
        <td class="small">${esc(f.selected_style)}</td>
        <td class="num small">${f.test_return_pct == null ? "--" : `${f.test_return_pct >= 0 ? "+" : ""}${f.test_return_pct}%`}</td>
        <td class="num small">${f.test_max_dd_pct == null ? "--" : `-${f.test_max_dd_pct}%`}</td>
        <td class="num small">${f.test_trades}</td>
        <td class="small muted">${esc(f.skip_reason || (f.status === "ok" ? "有效" : f.status))}</td>
      </tr>`).join("");
      wrap.innerHTML = `
        <div class="fp-strip"><strong>📐 ${esc(r.summary)}</strong></div>
        <div class="table-card mt-8"><table class="data-table"><thead><tr><th>段</th><th>训练窗口</th><th>样本外窗口</th><th>选中风格</th><th class="num">OOS收益</th><th class="num">OOS回撤</th><th class="num">笔数</th><th>状态/备注</th></tr></thead><tbody>${trs}</tbody></table></div>
      `;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function bindLabEvents() {
    if ($("btnRunReconcile")) $("btnRunReconcile").addEventListener("click", runReconcileNow);
    if ($("btnDbBackup")) $("btnDbBackup").addEventListener("click", backupDbNow);
    if ($("btnDbCleanup")) $("btnDbCleanup").addEventListener("click", cleanupDbBloat);
    if ($("btnRunPortfolioBt")) $("btnRunPortfolioBt").addEventListener("click", runPortfolioBt);
    if ($("btnRunCapExp")) $("btnRunCapExp").addEventListener("click", runCapExperiments);
    if ($("btnVerifyBacktest")) $("btnVerifyBacktest").addEventListener("click", runVerifyBacktest);
    if ($("btnRunWalkforward")) $("btnRunWalkforward").addEventListener("click", runWalkforward);
    if ($("btnRefreshIntelEval")) $("btnRefreshIntelEval").addEventListener("click", loadIntelEval);
    $("btnRunSnapshot")?.addEventListener("click", () => runMarketSnapshot(false));
    $("btnForceSnapshot")?.addEventListener("click", () => runMarketSnapshot(true));
    for (const id of ["snapScope", "snapBudget"]) {
      $(id)?.addEventListener("input", () => {
        $("labSnapshotWrap").textContent = "范围或预算已变化，请重新查看快筛。";
      });
    }
    if ($("btnLoadEtfShares")) $("btnLoadEtfShares").addEventListener("click", loadEtfShares);
    if ($("btnCalcPcfOverlap")) $("btnCalcPcfOverlap").addEventListener("click", calcPcfOverlap);
  }

  document.addEventListener("pilot-ready", bindLabEvents);
})();
