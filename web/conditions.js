// 实盘核对工作区。复用同一个面板，避免两处显示不同批次的数量。
const conditionUI = { window: "", timer: null, checking: false };

function showPositionLimits(cfg, real) {
  const pair = cfg.real_position_limits;
  const preset = {steady:[10,30],normal:[15,45],active:[20,60]}[state.profile];
  const [single,total] = preset;
  const enabled = $("manualLimits"), one = $("realSingle"), all = $("realTotal");
  $("realOneLot").checked = !!cfg.real_one_lot;
  enabled.checked = !!pair;
  one.value = pair?.single ?? Math.min(single, Math.round(cfg.max_single_pos_pct * 100));
  all.value = pair?.total ?? total;
  function preview() {
    one.disabled = all.disabled = !enabled.checked;
    if (!enabled.checked) {
      one.value = Math.min(single, Math.round(cfg.max_single_pos_pct * 100));
      all.value = total;
    }
    const invalid = !one.value || !all.value || !one.validity.valid || !all.validity.valid || +one.value > +all.value;
    $("btnSaveBudgetCenter").disabled = invalid;
    const base = Number(real.account.cash);
    $("realPreview").textContent = invalid ? "填写 1–100 的整数，单只上限不能超过总仓。" :
      (real.holdings.length ? "按现金演示" : "按账户资金") + " " + fmtMoney(base) +
      " 计算，单只 " + fmtMoney(base * one.value / 100) + "，总仓 " + fmtMoney(base * all.value / 100) +
      "。实际额度按总资产、已有持仓和大盘限制重新计算。";
  }
  one.oninput = all.oninput = enabled.onchange = preview;
  preview();
}

function conditionHistory(records) {
  $("conditionHistory").querySelector("div").innerHTML = records.slice(0,5).map(r =>
    '<details><summary>' + escapeHtml([r.time,r.phase,r.name,r.badge,r.plan_id ? "计划 #" + r.plan_id : "核验记录"].join(" · ")) +
    '</summary><div class="pc-copy">' + escapeHtml(r.text) + '</div></details>').join("") || "暂无核验记录。核验通过后留档，成交以券商回单为准。";
}

function renderReferenceCards(d) {
  const cal = d.calendar, cp = d.capital_plan, reg = d.market_regime;
  const win = d.windows.find(w => w.key === conditionUI.window) || d.windows.find(w => w.selected);
  const cards = win.live ? d.ths_cards : [];
  $("conditionStamp").textContent = cal.phase_label + " · " + cal.market_time.slice(11) + " 更新 · 本页自动复核";
  $("conditionLimits").textContent = [
    (cp.manual ? "手动" : reg.profile_label) + " · 单只 " + cp.single_pct + "% " + fmtMoney(cp.single_yuan),
    "总仓 " + cp.regime_max_pos_pct + "% " + fmtMoney(cp.target_max_invest),
    "大盘上限 " + (reg.market_cap ?? reg.max_pos_pct) + "%",
    "可新增 " + fmtMoney(cp.deployable_cash) + (cp.one_lot ? " · 每只最多一手" : "")
  ].join("　|　");
  $("conditionWindows").innerHTML = d.windows.map(w =>
    '<button type="button" aria-pressed="' + (w.key === win.key) + '" data-window="' + w.key + '">' +
    escapeHtml(w.title) + '<small>' + escapeHtml(w.span) + '</small></button>').join("");
  $("conditionWindows").onclick = e => {
    const button = e.target.closest("[data-window]");
    if (!button || conditionUI.checking) return;
    conditionUI.window = button.dataset.window;
    renderReferenceCards(d);
  };
  $("conditionHint").textContent = (win.date || "交易日待确认") + " · " + win.hint;
  const el = $("atThsCards");
  el.innerHTML = cards.map((c,i) =>
    '<article class="at-ths-card ' + (c.kind === "BUY_LIMIT" ? "buy" : "") + '"><strong>' +
    escapeHtml(c.name + " " + c.code + " · " + c.badge) + '</strong><span class="small">' +
    (c.local_only ? escapeHtml(c.summary + " · 可卖上限 " + c.qty + " 股 · " +
      (c.stop_loss ? "止损 "+c.stop_loss+" / 止盈 "+c.take_profit : "激活 "+c.trigger_price+" / 回落 "+c.trail_pct+"%")) + '</span></article>' :
    escapeHtml(c.ths_path) + '</span><div class="pc-copy">' + escapeHtml(c.copy_text) +
    '</div><button class="btn btn-primary btn-sm" data-check="' + i + '">核验并复制 · ' +
    escapeHtml(c.valid_until.slice(11)) + ' 前有效</button></article>')).join("");
  if (!cards.length) el.textContent = win.live ?
    (cp.hold_cash_reason || "暂无通过核验的买入或可卖持仓。") : "仅供准备，当前不生成此时段的实时委托数量。";
  el.onclick = async e => {
    const button = e.target.closest("[data-check]");
    if (!button || conditionUI.checking) return;
    const c = cards[+button.dataset.check], rev = state.screenRev;
    conditionUI.checking = true;
    button.disabled = true;
    button.textContent = "正在复核…";
    try {
      const result = await apiPost("/api/conditions/check", {...Object.fromEntries(screenParams()),key:c.key});
      if (rev !== state.screenRev || !button.isConnected || state.activeTab !== "plan") return;
      if (!result.ok) throw new Error(result.error);
      d.recent.unshift(result.record);
      conditionHistory(d.recent);
      await navigator.clipboard.writeText(result.record.text);
      const label = result.record.plan_id ? "计划 #" + result.record.plan_id + " 已保存" :
        result.record.kept_prior ? "已保留原计划，本次核验另行留档" : "已核验";
      showToast(label + "，已复制，尚未下单。","ok");
      if (result.record.plan_id) loadOperationPlans();
    } catch (err) {
      showToast(err.message || "核验或复制失败，请重试","error");
    } finally {
      conditionUI.checking = false;
      if (rev === state.screenRev && state.activeTab === "plan") loadCapitalPlanHub(true);
    }
  };
  const drafts = $("conditionDrafts");
  const rows = d.drafts.filter(row => !cards.some(c => c.code === row.code));
  drafts.innerHTML = cards.length ? '<p class="small">复制不会下单。请在券商核对委托方式、有效期和可卖数量，同一持仓的两种卖出方案请勿重复挂单。</p>' : "";
  if (rows.length && win.date) {
    const group = document.createElement("details");
    group.open = !cards.length;
    group.innerHTML = '<summary>' + escapeHtml(win.title) + '预案 · ' + rows.length + ' 项待复核</summary>' +
      rows.map(r => '<div class="condition-row"><strong>' + escapeHtml(r.name + " " + r.code) +
        '</strong><span>' + escapeHtml(r.label + " · " + r.detail) + '</span><span>' +
        escapeHtml(r.note) + '</span></div>').join("");
    if (!win.live) {
      const memo = document.createElement("button");
      memo.className = "btn btn-secondary btn-sm";
      memo.textContent = "复制" + win.title + "备忘";
      memo.onclick = async () => {
        const text = [win.date + " " + win.title + " · 仅备忘，未核准委托", win.hint,
          ...rows.map(r => [r.code,r.name,r.detail,r.note].join(" · "))].join("\n");
        try { await navigator.clipboard.writeText(text); showToast("已复制备忘，未下单","ok"); }
        catch { showToast("无法复制，请检查剪贴板权限","error"); }
      };
      group.append(memo);
    }
    drafts.append(group);
  } else if (!cards.length) {
    drafts.textContent = "暂无可核对的数据，请检查行情日期、持仓和选股范围。";
  }
  conditionHistory(d.recent);
}

function openPlanSection(key) {
  clearTimeout(conditionUI.timer);
  if (key === "recap") return loadRecap();
  conditionUI.window = "";
  const host = key === "reference" ? $("ptab-reference") : $("conditionHome");
  host.append($("conditionBoard"));
  if (key === "execute") loadOperationPlans();
  return loadCapitalPlanHub();
}

function scheduleConditions(cal) {
  clearTimeout(conditionUI.timer);
  const [h,m,s] = (cal?.market_time.slice(11) || "00:00:00").split(":").map(Number);
  const now = h*3600 + m*60 + s;
  const next = [555,565,570,575,690,780,870,897,900,1440].find(t => t*60 > now);
  const wait = Math.min(cal?.in_trading_session ? 60 : 300, next*60 - now + 1);
  conditionUI.timer = setTimeout(() => {
    if (document.hidden || state.activeTab !== "plan" || !$("conditionBoard").offsetWidth) return;
    if (conditionUI.checking) return;
    if (wait === next*60 - now + 1) conditionUI.window = "";
    loadCapitalPlanHub(true);
  }, wait*1000);
}

$("conditionFill").onclick = () => switchTab("holdings","coach");
