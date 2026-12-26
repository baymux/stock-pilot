/* 券商直用 · 实盘半自动条件单工作台（v4.5.0） */
(() => {
  const esc = (v) => (typeof escapeHtml === "function" ? escapeHtml(String(v ?? "")) : String(v ?? ""));
  const yen = (v) => (v == null || Number.isNaN(Number(v)) ? "—" : "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  let data = null;
  let currentBroker = "";
  let bridgeStatus = null;
  let modalEl = null;

  async function copyVal(text, label, btn) {
    try {
      if (navigator?.clipboard?.writeText) await navigator.clipboard.writeText(String(text));
      else {
        const ta = document.createElement("textarea");
        ta.value = String(text);
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      if (btn) {
        btn.classList.add("is-copied");
        setTimeout(() => btn.classList.remove("is-copied"), 1100);
      }
      if (typeof showToast === "function") showToast(`已复制${label}：${text}`, "ok");
    } catch {
      if (typeof showToast === "function") showToast("复制失败，请手动选中复制", "warn");
    }
  }

  function brokerQs() {
    return currentBroker ? "?broker=" + encodeURIComponent(currentBroker) : "";
  }

  function renderCard(t) {
    const f = t.fields || {};
    const isBuy = t.side === "BUY";
    const condBadge = isBuy ? "🟢 买入条件单" : (t.cond_kind === "SELL_TRAIL" ? "📈 回落止盈" : "🛡 止盈止损");
    const box = (lbl, key, val) => `
      <button type="button" class="bd-copy-box" data-copy-field="${esc(val)}" data-copy-label="${esc(lbl)}" title="点击复制${esc(lbl)}">
        <small><span>${esc(lbl)}</span><span>复制</span></small>
        <b>${esc(val)}</b>
      </button>`;
    const trigLbl = t.cond_kind === "SELL_TRAIL" ? "激活价" : (isBuy ? "触发价(≤)" : "止损价(≤)");
    const ordLbl = t.cond_kind === "SELL_TRAIL" ? "基准价" : (isBuy ? "委托价" : "止损委托");
    const stepsHtml = (t.steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
    return `
      <article class="bd-card ${isBuy ? "is-buy" : "is-sell"}" data-ticket-id="${esc(t.id)}">
        <div class="bd-card-head">
          <div>
            <b>${esc(t.name)} <span style="font-weight:500;color:#66698a;font-size:13px">${esc(t.code)}</span></b>
            <small>${esc(t.cond_type)} · ${t.is_etf ? "ETF" : "A股"} · 预计 ¥${Number(t.est_amount || 0).toFixed(2)}（预估佣金 ¥${Number(t.est_fee || 0).toFixed(2)}）</small>
          </div>
          <span class="bd-badge ${isBuy ? "is-live" : "is-warn"}">${esc(condBadge)}</span>
        </div>
        <div class="bd-path">📍 ${esc(t.app_path || "")}</div>
        <div class="bd-copy-grid">
          ${box("证券代码", "code", f.code || t.code)}
          ${box(trigLbl, "trigger_price", f.trigger_price || "")}
          ${box(ordLbl, "order_price", f.order_price || "")}
          ${box("委托数量", "qty", f.qty || "")}
        </div>
        <div class="bd-meta-row">
          <span>止损：<strong>¥${esc(f.stop_loss || "—")}</strong></span>
          <span>止盈：<strong>¥${esc(f.take_profit || "—")}</strong></span>
          <span>有效期：<strong>${esc(f.validity || "5个交易日")}</strong></span>
        </div>
        ${t.cash_warning ? `<div class="bd-warn">⚠️ ${esc(t.cash_warning)}</div>` : ""}
        ${t.mutex_warning ? `<div class="bd-warn">⚠️ ${esc(t.mutex_warning)}</div>` : ""}
        <details class="bd-steps"><summary>查看 App 填单步骤</summary><ol>${stepsHtml}</ol></details>
        <div class="bd-card-actions">
          <button type="button" class="bd-btn is-primary" data-copy-card="${esc(t.id)}">📋 复制整卡</button>
          <button type="button" class="bd-btn" data-qmt-send="${esc(t.id)}">⚡ 发往 Windows 桥接</button>
          <button type="button" class="bd-btn is-good" data-fill-ticket="${esc(t.id)}">✓ 登记已成交</button>
        </div>
      </article>
    `;
  }

  function findTicket(id) {
    if (!data) return null;
    return [...(data.buy_tickets || []), ...(data.sell_tickets || [])].find((t) => t.id === id) || null;
  }

  function render() {
    const root = document.getElementById("spBrokerDesk");
    if (!root) return;
    if (!data) {
      root.innerHTML = `<div class="bd-empty"><span>正在生成券商直用条件单…</span></div>`;
      return;
    }
    const ses = data.session || {};
    const prof = data.broker_profile || {};
    const qs = brokerQs();
    const buyList = data.buy_tickets || [];
    const sellList = data.sell_tickets || [];
    const bridgeBadge = data.qmt_configured ? `<span class="bd-badge is-live">桥接已配置</span>` : `<span class="bd-badge is-pre">未连桥接</span>`;

    root.innerHTML = `
      <header class="bd-head">
        <div class="bd-title-wrap">
          <h3>
            <span>券商直用 · 实盘半自动条件单</span>
            <span class="bd-badge ${ses.in_trading_session ? "is-live" : "is-pre"}">${ses.in_trading_session ? "● " : "🕒 "}${esc(ses.mode_label || "24×7 预填")}</span>
            ${data.emergency_stop ? `<span class="bd-badge is-stop">🛑 急停中</span>` : ""}
          </h3>
          <small>当前实盘可用现金：<b>${yen(data.real_cash)}</b> · 费率模板：<b>${esc(data.fee_profile_label || "")}</b> · 复制参数不等于下单，点击任意字段即刻复制填入券商 App。</small>
        </div>
        <div class="bd-controls">
          <div class="bd-switch" role="tablist" aria-label="选择券商客户端">
            ${(data.brokers || []).map((b) => `<button type="button" role="tab" aria-pressed="${b.id === data.broker}" data-broker="${esc(b.id)}">${esc(b.short_label || b.label)}</button>`).join("")}
          </div>
          <button type="button" class="bd-btn" data-bd-refresh>↻ 刷新</button>
        </div>
      </header>

      <div class="bd-export-bar">
        <span class="bd-export-label">📦 一键导出券商直用文件</span>
        <div class="bd-export-links">
          <a class="bd-btn" href="/api/broker-export/tdx-ebk${qs}" download>通达信/国信/大同 (.ebk)</a>
          <a class="bd-btn" href="/api/broker-export/ths-txt${qs}" download>同花顺代码 (.txt)</a>
          <a class="bd-btn" href="/api/broker-export/basket-csv${qs}" download>篮子委托表 (.csv)</a>
          <a class="bd-btn" href="/api/broker-export/qmt-json${qs}" download>Windows 委托包 (.json)</a>
          <a class="bd-btn" href="/api/broker-export/win-helper" download>Windows 填单助手 (.py)</a>
          <button type="button" class="bd-btn is-primary" data-bd-bridge>🔌 Windows QMT 桥接</button>
          ${bridgeBadge}
        </div>
      </div>

      <div class="bd-pc-hint">
        <span>💡 ${esc(prof.label || "")}：${esc(prof.pc_hint || "")}</span>
        <span>盘中实时可核对挂单；盘后/休市提前生成的参数卡可直接挂入券商云条件单</span>
      </div>

      ${buyList.length || sellList.length ? `
        ${buyList.length ? `<h4 class="bd-section-title">🟢 买入条件单 <span class="bd-badge is-live">${buyList.length} 笔</span></h4><div class="bd-grid">${buyList.map(renderCard).join("")}</div>` : ""}
        ${sellList.length ? `<h4 class="bd-section-title">🛡 卖出保护单（持仓二选一防重） <span class="bd-badge is-warn">${sellList.length} 笔</span></h4><div class="bd-grid">${sellList.map(renderCard).join("")}</div>` : ""}
      ` : `
        <div class="bd-empty">
          <b>当前暂无待执行的实盘买入计划或可卖实盘持仓</b>
          <small>可一键运行四步投研流水线，或从统一选股池复核并派发计划，结果会自动出现在这里供券商直填。</small>
          <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center">
            <button type="button" class="bd-btn is-primary" data-bd-goto-pipeline>🚀 去跑四步投研生成计划</button>
            <button type="button" class="bd-btn" data-bd-goto-pool>去统一选股池派发计划</button>
          </div>
        </div>
      `}
    `;
  }

  function ensureModal() {
    if (modalEl && modalEl.isConnected) return modalEl;
    const host = document.createElement("div");
    host.id = "spBridgeModal";
    host.className = "bd-backdrop";
    host.hidden = true;
    host.addEventListener("click", (e) => {
      if (e.target === host) { host.hidden = true; return; }
      const b = e.target.closest("button");
      if (!b) return;
      if ("bdClose" in b.dataset) host.hidden = true;
      else if ("bdSaveBridge" in b.dataset) saveAndTestBridge();
      else if ("bdTestBridge" in b.dataset) testBridge();
      else if (b.dataset.bdCopyCmd) copyVal(b.dataset.bdCopyCmd, "启动命令", b);
      else if (b.dataset.bdConfirmSend) executeQmtSend(b.dataset.bdConfirmSend, b);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && modalEl && !modalEl.hidden) modalEl.hidden = true;
    });
    document.body.appendChild(host);
    modalEl = host;
    return host;
  }

  async function openBridgeModal() {
    const host = ensureModal();
    host.hidden = false;
    const curUrl = data?.qmt_bridge_url || "";
    const dryCmd = `python qmt_bridge_server.py --host 0.0.0.0 --port 18088 --token my-token-2026 --max-order-yuan 2000`;
    const liveCmd = `python qmt_bridge_server.py --live --host 0.0.0.0 --port 18088 --token my-token-2026 --qmt-path "D:\\大同QMT\\userdata_mini" --account 资金账号 --max-order-yuan 2000`;
    host.innerHTML = `
      <div class="bd-modal" role="dialog" aria-modal="true" aria-label="Windows QMT 桥接配置">
        <header class="bd-modal-head">
          <div>
            <h3>🔌 Windows MiniQMT / 国信 iQuant 桥接</h3>
            <small>默认演练模式（--dry-run，不真实下单）；Token 仅保存在本机后端，不会回显至浏览器。</small>
          </div>
          <button type="button" class="bd-modal-x" data-bd-close aria-label="关闭">✕</button>
        </header>
        <div class="bd-modal-body">
          <div id="bdBridgeState" class="bd-status-box">正在检测桥接状态…</div>
          <div class="bd-field">
            <label for="bdBridgeUrl">Windows 桥接地址（局域网或 Tailscale IP）</label>
            <input id="bdBridgeUrl" type="url" placeholder="例如 http://100.64.0.8:18088" value="${esc(curUrl)}">
          </div>
          <div class="bd-field">
            <label for="bdBridgeToken">鉴权 Token（留空则保留原已存 Token）</label>
            <input id="bdBridgeToken" type="password" placeholder="与 Windows 启动参数 --token 保持一致">
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <a class="bd-btn" href="/api/broker-export/qmt-bridge" download>⬇ 下载 qmt_bridge_server.py</a>
            <a class="bd-btn" href="/api/broker-export/win-helper" download>⬇ 下载 Windows 填单助手</a>
          </div>
          <div class="bd-field">
            <label>第 1 步：Windows 启动命令（演练模式，推荐先跑通） <button type="button" class="bd-btn" style="padding:2px 8px;min-height:24px;font-size:11.5px;margin-left:6px" data-bd-copy-cmd="${esc(dryCmd)}">复制命令</button></label>
            <pre class="bd-pre">${esc(dryCmd)}</pre>
          </div>
          <div class="bd-field">
            <label>第 2 步：正式实盘命令（开通 QMT 极速策略权限后使用） <button type="button" class="bd-btn" style="padding:2px 8px;min-height:24px;font-size:11.5px;margin-left:6px" data-bd-copy-cmd="${esc(liveCmd)}">复制命令</button></label>
            <pre class="bd-pre">${esc(liveCmd)}</pre>
          </div>
        </div>
        <footer class="bd-modal-foot">
          <button type="button" class="bd-btn" data-bd-test-bridge>测试连通性</button>
          <button type="button" class="bd-btn is-primary" data-bd-save-bridge>保存并测试</button>
          <button type="button" class="bd-btn" data-bd-close>关闭</button>
        </footer>
      </div>
    `;
    await testBridge();
  }

  async function testBridge() {
    const box = document.getElementById("bdBridgeState");
    if (!box) return;
    box.className = "bd-status-box";
    box.textContent = "正在检测桥接连通性…";
    try {
      const r = await apiGet("/api/broker-tickets/bridge-status");
      bridgeStatus = r;
      if (!r.configured) {
        box.className = "bd-status-box";
        box.textContent = r.message || "尚未配置桥接地址";
      } else if (r.connected) {
        box.className = "bd-status-box is-ok";
        box.textContent = `✓ ${r.message}（${r.dry_run ? "DRY-RUN 演练模式" : "⚠️ LIVE 实盘模式"} · 已接单 ${r.order_count || 0} 笔）`;
      } else {
        box.className = "bd-status-box is-err";
        box.textContent = `✕ ${r.message || "无法连接桥接服务"}`;
      }
    } catch (e) {
      box.className = "bd-status-box is-err";
      box.textContent = "检测失败：" + (e.message || "网络异常");
    }
  }

  async function saveAndTestBridge() {
    const url = (document.getElementById("bdBridgeUrl")?.value || "").trim();
    const token = (document.getElementById("bdBridgeToken")?.value || "").trim();
    const payload = { qmt_bridge_url: url };
    if (token) payload.qmt_bridge_token = token;
    try {
      const r = await apiPost("/api/risk/config", payload);
      if (!r.ok) throw Error(r.error || "保存失败");
      if (typeof showToast === "function") showToast("桥接配置已保存", "ok");
      await loadTickets();
      await testBridge();
    } catch (e) {
      if (typeof showToast === "function") showToast(e.message || "保存失败", "error");
    }
  }

  function openConfirmQmtModal(t) {
    const host = ensureModal();
    const f = t.fields || {};
    host.hidden = false;
    host.innerHTML = `
      <div class="bd-modal" role="dialog" aria-modal="true" aria-label="确认发送至 Windows QMT 桥接">
        <header class="bd-modal-head">
          <div>
            <h3>⚠️ 二次确认发往 Windows 桥接</h3>
            <small>${data?.qmt_configured ? "当前目标：" + esc(data.qmt_bridge_url) : "尚未配置桥接地址，请先点击「Windows QMT 桥接」配置"}</small>
          </div>
          <button type="button" class="bd-modal-x" data-bd-close aria-label="关闭">✕</button>
        </header>
        <div class="bd-modal-body">
          <div class="bd-confirm-grid">
            <div>证券：<b>${esc(t.name)} (${esc(t.code)})</b></div>
            <div>方向：<b>${t.side === "BUY" ? "买入" : "卖出"} · ${esc(t.cond_type)}</b></div>
            <div>委托价：<b>¥${esc(f.order_price)}</b></div>
            <div>数量：<b>${esc(f.qty)} 股/份</b></div>
            <div>预计金额：<b>¥${Number(t.est_amount || 0).toFixed(2)}</b></div>
            <div>预估费用：<b>¥${Number(t.est_fee || 0).toFixed(2)}</b></div>
          </div>
          <div class="bd-warn">请再次核对价格与数量。若 Windows 桥接处于 <b>--live</b> 模式，此操作将直接向券商报单；处于默认 <b>--dry-run</b> 模式时仅记录演练日志。</div>
          <div id="bdSendResult"></div>
        </div>
        <footer class="bd-modal-foot">
          <button type="button" class="bd-btn" data-bd-close>取消</button>
          <button type="button" class="bd-btn is-primary" data-bd-confirm-send="${esc(t.id)}" ${data?.qmt_configured ? "" : "disabled"}>确认并发送</button>
        </footer>
      </div>
    `;
  }

  async function executeQmtSend(tid, btn) {
    const t = findTicket(tid);
    const out = document.getElementById("bdSendResult");
    if (!t || !out) return;
    btn.disabled = true;
    btn.textContent = "发送中…";
    try {
      const f = t.fields || {};
      const r = await apiPost("/api/broker-tickets/dispatch-qmt", {
        confirmed: true,
        code: t.code,
        name: t.name,
        side: t.side,
        qty: Number(f.qty),
        price: Number(f.order_price),
        reason: `${t.cond_type}:${t.name}`,
      });
      if (!r.ok) {
        out.className = "bd-status-box is-err";
        out.textContent = "✕ " + (r.error || "发送被拦截");
        btn.disabled = false;
        btn.textContent = "确认并发送";
        return;
      }
      out.className = "bd-status-box is-ok";
      out.textContent = `✓ ${r.message || "已发送"}（单号：${r.order_id || "--"}）`;
      btn.textContent = "已发送";
      if (typeof showToast === "function") showToast(r.message || "已发往 Windows 桥接", "ok");
    } catch (e) {
      out.className = "bd-status-box is-err";
      out.textContent = "✕ " + (e.message || "请求异常");
      btn.disabled = false;
      btn.textContent = "确认并发送";
    }
  }

  function fillTicket(t) {
    if (typeof openHoldingModal === "function") {
      const f = t.fields || {};
      openHoldingModal(t.side === "BUY" ? "BUY" : "SELL", { code: t.code, name: t.name });
      const priceEl = document.getElementById("hmPrice");
      const qtyEl = document.getElementById("hmQty");
      if (priceEl && f.order_price) priceEl.value = f.order_price;
      if (qtyEl && f.qty) qtyEl.value = f.qty;
    } else if (typeof switchTab === "function") {
      switchTab("holdings", "coach");
    }
  }

  async function loadTickets() {
    const root = document.getElementById("spBrokerDesk");
    if (!root) return;
    try {
      const r = await apiGet("/api/broker-tickets" + brokerQs());
      if (r && r.ok) {
        data = r;
        if (!currentBroker) currentBroker = r.broker || "ths";
        render();
      }
    } catch (e) {
      root.innerHTML = `<div class="bd-empty"><span>读取券商直用条件单失败：${esc(e.message || "请重试")}</span><button type="button" class="bd-btn" data-bd-refresh>重试</button></div>`;
    }
  }

  function bindRoot() {
    const root = document.getElementById("spBrokerDesk");
    if (!root || root._bdBound) return;
    root._bdBound = true;
    root.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.broker) {
        currentBroker = b.dataset.broker;
        loadTickets();
      } else if ("bdRefresh" in b.dataset) {
        loadTickets();
      } else if ("bdBridge" in b.dataset) {
        openBridgeModal();
      } else if (b.dataset.copyField !== undefined) {
        copyVal(b.dataset.copyField, b.dataset.copyLabel || "字段", b);
      } else if (b.dataset.copyCard) {
        const t = findTicket(b.dataset.copyCard);
        if (t) copyVal(t.copy_card || "", "整张条件单", b);
      } else if (b.dataset.qmtSend) {
        const t = findTicket(b.dataset.qmtSend);
        if (t) openConfirmQmtModal(t);
      } else if (b.dataset.fillTicket) {
        const t = findTicket(b.dataset.fillTicket);
        if (t) fillTicket(t);
      } else if ("bdGotoPipeline" in b.dataset) {
        if (typeof switchTab === "function") switchTab("desk");
        setTimeout(() => document.getElementById("plRunBtn")?.focus(), 120);
      } else if ("bdGotoPool" in b.dataset) {
        if (typeof switchTab === "function") switchTab("recommend", "pool");
      }
    });
  }

  window.brokerDeskRefresh = loadTickets;

  window.addEventListener("pilot-nav", () => {
    if (typeof state !== "undefined" && state.activeTab === "plan") {
      bindRoot();
      loadTickets();
    }
  });
  document.addEventListener("pilot-ready", () => {
    bindRoot();
    if (typeof loadOperationPlans === "function" && !loadOperationPlans._bdWrapped) {
      const orig = loadOperationPlans;
      window.loadOperationPlans = function (...args) {
        const res = orig.apply(this, args);
        if (document.getElementById("spBrokerDesk") && state?.activeTab === "plan") loadTickets();
        return res;
      };
      window.loadOperationPlans._bdWrapped = true;
    }
    if (typeof state !== "undefined" && state.activeTab === "plan") loadTickets();
  });
})();
