/* 桌面端辅助：仅保留「订单流日报」只读展示（已移除旧版观察建议与预设选股）。 */
(() => {
  const esc = escapeHtml;
  const moneyFmt = (v) =>
    v == null || !Number.isFinite(Number(v))
      ? "—"
      : "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  window.desktopBrief = () => false;

  window.inlineStudio = async (key) => {
    const target = $(key === "quick" ? "rtab-quick" : "vtab-report");
    if (!target) return;
    if (key === "quick") {
      target.innerHTML = `<article><p class="sp-note">旧版预设选股已移除。</p></article>`;
      return;
    }
    const date = target.dataset.date || "";
    target.innerHTML = '<div class="sp-note">正在读取资料…</div>';
    try {
      const res = await apiGet("/api/studio/report" + (date ? "?day=" + encodeURIComponent(date) : ""));
      const r = res.data || res;
      const ctrl = `<div class="sp-line"><h2>订单流日报</h2><label>交易日 <input id="inlineReportDate" type="date" value="${esc(date || r.day || "")}" /></label></div>`;
      if (!r.records) {
        target.innerHTML = ctrl + `<article><p class="sp-note">${esc(r.day || date || "当日")} · ${esc(r.gap || "暂无可用成交分笔数据")}</p>
          <p class="sp-note">尚不能计算大额净买和行业排名，可切换到「收盘复盘与日记」查看指数与市场概况。</p></article>`;
      } else {
        target.innerHTML = ctrl + `<p class="sp-note">${esc(r.day)} · ${esc(r.records)} 笔 · 大额净买 ${esc(moneyFmt(r.net))} · ${esc(r.gap || "")}</p>` +
          (r.comparison ? `<p class="sp-note">${esc(r.comparison.day)} 同刻净额 ${esc(moneyFmt(r.comparison.net))} · 变化 ${esc(moneyFmt(r.comparison.delta))}</p>` : "") +
          (r.sections || []).map(([name, codes], i) => `<details><summary>${i + 1}. ${esc(name)} · ${esc((codes || []).length)} 只</summary>
            <div class="sp-tags mt-4">${(codes || []).map((c) => `<span>${esc(typeof c === "string" ? c : (c.name || c.code))}</span>`).join("")}</div></details>`).join("");
      }
      target.onchange = (ev) => {
        if (ev.target.id === "inlineReportDate") {
          target.dataset.date = ev.target.value;
          window.inlineStudio("report");
        }
      };
    } catch (e) {
      target.innerHTML = `<div class="sp-note price-up">资料暂不可用：${esc(e.message || "请重试")}</div>`;
    }
  };
})();
