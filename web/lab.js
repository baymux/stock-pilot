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

  // ==================== v1.4 组合级逐日回测 & 小资金对照实验 ====================
  function renderPortfolioBt(r) {
    const el = $("labBtSummary");
    if (!el) return;
    if (!r || !r.ok) {
      el.innerHTML = `<span style="color:#b91c1c">❌ ${esc((r && r.error) || "回测失败")}</span>`;
      return;
    }
    const benchTxt =
      r.benchmark_status === "ok"
        ? `沪深300 ${r.benchmark_return_pct > 0 ? "+" : ""}${r.benchmark_return_pct}%（超额 ${r.excess_return_pct > 0 ? "+" : ""}${r.excess_return_pct}%）`
        : "不可计算（基准缺失）";
    const rej = r.rejection_counts || {};
    const is = r.in_sample || {};
    const oos = r.out_of_sample || {};
    el.innerHTML = `
      <div class="kpi-grid mt-8">
        <div class="card kpi-card"><div class="kpi-label">期末净值 / 收益率</div><div class="kpi-val small-val">¥${Number(r.final_equity).toLocaleString()}</div><div class="kpi-sub">${r.total_return_pct >= 0 ? "+" : ""}${r.total_return_pct}% ｜ ${esc(benchTxt)}</div></div>
        <div class="card kpi-card"><div class="kpi-label">最大回撤 / 持续期</div><div class="kpi-val small-val">-${r.max_drawdown_pct}%</div><div class="kpi-sub">最长回撤 ${r.max_drawdown_days} 交易日</div></div>
        <div class="card kpi-card"><div class="kpi-label">样本内 vs 样本外 (OOS)</div><div class="kpi-val small-val">${is.return_pct}% / ${oos.return_pct}%</div><div class="kpi-sub">OOS胜率 ${oos.win_rate}%（${oos.trade_count}笔）</div></div>
        <div class="card kpi-card"><div class="kpi-label">成交 / 拒单 / 利用率</div><div class="kpi-val small-val">${r.trade_count}笔 / ${r.rejected_total}拒</div><div class="kpi-sub">资金不足拒 ${rej.insufficient_cash || 0} ｜ 均仓 ${r.avg_utilization_pct}%</div></div>
        <div class="card kpi-card"><div class="kpi-label">费用磨损 / 滑点</div><div class="kpi-val small-val">¥${Number(r.total_fees).toFixed(2)}</div><div class="kpi-sub">占本金 ${r.fee_drag_pct}% ｜ 滑点 ${r.slippage_bps}bps</div></div>
      </div>
      <div class="small muted mt-8">${esc(r.label)} ｜ 区间：${esc(r.date_range)}（${r.trading_days} 交易日）｜ 样本：${esc((r.sample_codes || []).join(", "))}</div>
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
          initial_cash: Number($("labCash") ? $("labCash").value : 10000),
          slippage_bps: Number($("labSlip") ? $("labSlip").value : 0),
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
          style: $("labStyle") ? $("labStyle").value : "short",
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

  window.loadStrategyLab = function () {
    loadIntelEval();
  };

  function bindLabEvents() {
    if ($("btnRunReconcile")) $("btnRunReconcile").addEventListener("click", runReconcileNow);
    if ($("btnDbBackup")) $("btnDbBackup").addEventListener("click", backupDbNow);
    if ($("btnRunPortfolioBt")) $("btnRunPortfolioBt").addEventListener("click", runPortfolioBt);
    if ($("btnRunCapExp")) $("btnRunCapExp").addEventListener("click", runCapExperiments);
    if ($("btnRefreshIntelEval")) $("btnRefreshIntelEval").addEventListener("click", loadIntelEval);
  }

  document.addEventListener("DOMContentLoaded", bindLabEvents);
})();
