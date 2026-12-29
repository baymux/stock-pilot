// Stock Pilot 账务对账 / 交易日历 / 运行记录 / 一致性数据库备份 / ETF 份额与 PCF 重合度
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

  function bindLabEvents() {
    if ($("btnRunReconcile")) $("btnRunReconcile").addEventListener("click", runReconcileNow);
    if ($("btnDbBackup")) $("btnDbBackup").addEventListener("click", backupDbNow);
    if ($("btnDbCleanup")) $("btnDbCleanup").addEventListener("click", cleanupDbBloat);
    if ($("btnLoadEtfShares")) $("btnLoadEtfShares").addEventListener("click", loadEtfShares);
    if ($("btnCalcPcfOverlap")) $("btnCalcPcfOverlap").addEventListener("click", calcPcfOverlap);
  }

  document.addEventListener("pilot-ready", bindLabEvents);
})();
