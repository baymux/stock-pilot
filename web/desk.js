/* 行情看板。行情请求与本地账户独立加载，旧请求不得覆盖新选择。 */
const desk = {watch: [], quotes: {}, holdings: [], period: "1d", sequence: 0, revision: 0, sort: 0};

// 依据服务端核验时刻计算剩余展示时间，避免浏览器时区或设备时钟偏差。
const expiryTimers = new Map();
function expireQuotes(scope, rows, invalidate) {
  clearTimeout(expiryTimers.get(scope));
  const lifetimes = rows.filter(r => r.quote_freshness?.state === "live").map(r => {
    const q = r.quote_freshness;
    const parse = s => Date.parse(s.replace(" ", "T") + "+08:00");
    if (!q.checked_at || !q.quote_time) return 0;
    const sessionEnd = q.quote_time.slice(0,11) + (q.quote_time.slice(11,13) < "12" ? "11:30:00" : "14:57:00");
    const until = r.decision_contract?.valid_until;
    return Math.min(until ? parse(until) : Infinity, parse(sessionEnd), parse(q.quote_time) + 300000) - parse(q.checked_at);
  });
  if (lifetimes.length) expiryTimers.set(scope, setTimeout(invalidate, Math.max(0,Math.min(...lifetimes))));
}

function barChangeLabel(period, pct) {
  const label = {"1w":"本周","1mo":"本月","1m":"最近一根 1 分","5m":"最近一根 5 分","15m":"最近一根 15 分","30m":"最近一根 30 分 K 线", "60m":"最近一根 60 分 K 线"}[period];
  return label ? label + " " + fmtPct(pct) : fmtPct(pct);
}

function sourceLabel(name) {
  return (name || "来源未知").replaceAll(/tencent_minute/gi,"腾讯分钟线").replaceAll(/tencent_raw/gi,"腾讯未复权").replaceAll(/tencent(_quote)?/gi,"腾讯行情").replaceAll(/eastmoney/gi,"东方财富").replaceAll(/\bths\b/gi,"同花顺");
}

function drawWatchAuto(auto) {
  desk.auto = auto;
  const toggle = $("watchAuto");
  toggle.checked = auto.enabled;
  toggle.disabled = false;
  const last = auto.latest;
  const text = {closed:"休市等待",stopped:"急停",calendar:"交易日历未知",waiting:"盘中运行"}[auto.state];
  const interval = auto.interval % 60 ? auto.interval + " 秒" : auto.interval / 60 + " 分钟";
  const bCap = Number(auto.budget_cap || 0);
  const bTxt = auto.affordable_only && bCap > 0 ? " · 1手≤¥" + Math.round(bCap) : "";
  const aiTxt = auto.ai_enabled ? " · AI复核" : "";
  $("watchAutoStatus").textContent = (!auto.enabled ? "已关闭 · 手动自选始终保留" :
    (last && auto.state==="waiting" ? last.at.slice(11,16) + (last.state==="ok" ? " 已检查" : " 未调整") : text) +
    " · 每 " + interval + " · 自动 " + Object.keys(auto.managed || {}).length + " 只") + bTxt + aiTxt;
  const tipParts = [];
  if (last) tipParts.push(last.at + " " + last.note);
  if (auto.last_ai_view) tipParts.push("AI定调：" + auto.last_ai_view + (auto.last_ai_model ? "（" + auto.last_ai_model + "）" : ""));
  $("watchAutoStatus").title = tipParts.join("\n") || "等待首次检查";
}

function watchOrder(a,b) {
  const auto = desk.auto?.managed || {};
  return (auto[b.code]?.score ?? 100) - (auto[a.code]?.score ?? 100);
}

function drawWatch() {
  window.dispatchEvent(new Event("desk-watch-update"));
  const scope=$("watchScope").value, query=$("watchKeyword").value.trim().toLowerCase();
  const list = desk.watch.filter(w=>{
    const auto=!!desk.auto?.managed[w.code];
    if (scope==="auto"&&!auto || scope==="manual"&&auto || scope==="held"&&!desk.holdings.some(h=>h.code===w.code)) return false;
    return [w.name,w.code,w.note,desk.tags?.[w.code],localStorage.getItem("group-"+w.code)].join(" ").toLowerCase().includes(query);
  });
  if (!desk.sort) list.sort(watchOrder);
  if (desk.sort) list.sort((a,b) => {
    const x = desk.quotes[a.code]?.pct, y = desk.quotes[b.code]?.pct;
    return x == null || y == null ? Number(x == null) - Number(y == null) : desk.sort * (x - y);
  });
  $("watchCount").textContent = list.length;
  $("deskSymbols").innerHTML = list.map(w => {
    const q = desk.quotes[w.code], cls = pctClass(q?.pct);
    const warning = q && !["live","closed"].includes(q.freshness.state) ? " · " + escapeHtml(q.freshness.label) : "";
    const managed = desk.auto?.managed[w.code];
    const mSources = Array.isArray(managed?.sources) ? managed.sources : [];
    const shortSrc = (s) => {
      if (!s || s === "核心池") return "";
      if (s === "统一选股池") return "选股池";
      if (s === "AI推荐记录") return "AI推荐";
      if (s === "一键投研留精") return "投研";
      return String(s).replace(/^趋势题材:/, "");
    };
    const extSrc = mSources.map(shortSrc).find(Boolean) || "";
    const tagTxt = managed?.ai_reason
      ? `AI精选 ${Number(managed.score)}${extSrc ? " · " + extSrc : ""}`
      : (managed ? `自动 ${Number(managed.score)}${extSrc ? " · " + extSrc : ""}` : "");
    const tag = managed && !warning ? `<em class="auto-tag">${escapeHtml(tagTxt)}</em>` : "";
    const infoParts = [];
    if (managed) {
      infoParts.push("自选分 " + managed.score);
      if (managed.lot_cost) infoParts.push("1手约¥" + Math.round(Number(managed.lot_cost)));
      if (mSources.length) infoParts.push("来源：" + mSources.join("/"));
      if (managed.ai_reason) infoParts.push("AI：" + managed.ai_reason);
      if (managed.stamp) infoParts.push(managed.stamp);
    }
    infoParts.push(q ? [q.freshness.label, q.market_time].join(" ") : "暂无报价");
    const info = infoParts.join(" · ");
    return `<div class="symbol-line"><button class="watch-row" data-symbol="${escapeHtml(w.code)}"
      aria-pressed="${w.code === state.currentCode}" title="${escapeHtml(info)}">
      <span><b>${escapeHtml(w.name)}</b><small>${w.code.startsWith("6")||w.code.startsWith("5")?"沪":"深"} ${escapeHtml(w.code)} ${escapeHtml(localStorage.getItem("group-"+w.code))}${warning}${desk.holdings.some(h => h.code === w.code) ? " · 持仓" : ""}</small>${tag}</span>
      <span class="${cls}">${fmtPrice(q?.price, w.is_etf)}</span>
      <span class="${cls}">${fmtPct(q?.pct)}</span></button>
      ${desk.edit && managed ? `<button class="pin-watch" data-pin="${w.code}" aria-label="固定${escapeHtml(w.name)}">固定</button>` : ""}
      ${desk.edit ? `<button class="remove-watch" data-remove="${escapeHtml(w.code)}" aria-label="移除${escapeHtml(w.name)}">移除</button>` : ""}</div>`;
  }).join("") || '<p class="muted pad-lg">' + (desk.auto?.enabled ? "暂无符合条件的自选。交易时段自动检查，也可手动添加。" : "搜索证券代码或名称，添加自选。") + '</p>';
  $("deskStar").textContent = list.some(w => w.code === state.currentCode) ? "★ 已自选" : "＋ 加入自选";
}

function drawDeskChart(data) {
  const el = $("deskPlot");
  const bars = data.bars;
  if (!bars?.length) throw new Error("暂无 K 线数据");
  el.replaceChildren();
  const chart = LightweightCharts.createChart(el, {
    autoSize: true, layout: {attributionLogo:false,textColor:"#586b80", fontSize:12, background:{color:"#fff"}},
    grid: {vertLines:{color:"#f2f5f8"},horzLines:{color:"#e9edf2"}},
    timeScale:{timeVisible:desk.period !== "1d", secondsVisible:false, borderColor:"#dce4ed"},
    rightPriceScale:{borderVisible:false,scaleMargins:{top:0.1,bottom:0.25}},
    crosshair:{mode:LightweightCharts.CrosshairMode.Normal}
  });
  desk.chart = chart;
  const candles = chart.addCandlestickSeries({
    upColor:"#fa3561", downColor:"#00ae87", wickUpColor:"#fa3561", wickDownColor:"#00ae87",
    borderVisible:false, priceFormat:{type:"price",precision:data.is_etf ? 3 : 2,minMove:data.is_etf ? 0.001 : 0.01}
  });
  const points = bars.map(b => ({...b,time:toChartTime(b.time,desk.period)}));
  candles.setData(points);
  const vol = chart.addHistogramSeries({priceScaleId:"vol",priceFormat:{type:"volume"},lastValueVisible:false,priceLineVisible:false});
  vol.priceScale().applyOptions({scaleMargins:{top:0.82,bottom:0}});
  vol.setData(points.map(b => ({time:b.time,value:b.volume || 0,color:b.close >= b.open ? "#ff91ad" : "#6fdfc5"})));
  const lines = [["ma5","#b36b05"],["ma20","#2964d1"],["ma60","#8552bd"]];
  for (const [k,color] of lines) {
    const values = data.indicators[k] || [];
    const ma = chart.addLineSeries({color,lineWidth:1,lastValueVisible:false,priceLineVisible:false,crosshairMarkerVisible:false});
    ma.setData(points.flatMap((b,i) => values[i] == null ? [] : [{time:b.time,value:values[i]}]));
  }
  chart.timeScale().setVisibleLogicalRange({from:Math.max(0,bars.length-88),to:bars.length+2});
  const legend = i => {
    const b = bars[i], fmt = v => fmtPrice(v,data.is_etf);
    $("deskOhlc").innerHTML = `<span>${escapeHtml(b.time)}　开 ${fmt(b.open)}　高 ${fmt(b.high)}　低 ${fmt(b.low)}　收 ${fmt(b.close)}</span>` +
      lines.map(([k,color]) => `<span style="color:${color}">${k.toUpperCase()} ${fmt(data.indicators[k]?.[i])}</span>`).join("");
  };
  legend(bars.length-1);
  chart.subscribeCrosshairMove(e => legend(bars[e.logical] ? e.logical : bars.length-1));
}

async function selectSymbol(code, refresh=false) {
  const request = ++desk.sequence;
  state.currentCode = code;
  desk.data = null;
  desk.chart?.remove();
  desk.chart = null;
  drawWatch();
  $("deskName").textContent = desk.watch.find(w => w.code === code)?.name || "证券行情";
  $("deskCode").textContent = code;
  $("deskPrice").textContent = $("deskChange").textContent = "--";
  $("deskAsOf").textContent = $("deskOhlc").textContent = "";
  $("deskPlot").innerHTML = '<div class="plot-empty">加载行情中…</div>';
  try {
    const {data} = await apiGet(`/api/analyze/${code}?period=${desk.period}&refresh=${Number(refresh)}`);
    if (request !== desk.sequence || state.activeTab !== "desk") return;
    drawDeskChart(data);
    desk.data = data;
    const q = data.quote_freshness;
    $("deskName").textContent = data.name;
    $("deskPrice").textContent = fmtPrice(data.decision.last_price,data.is_etf);
    $("deskChange").textContent = barChangeLabel(data.period, data.decision.last_pct);
    $("deskPrice").className = $("deskChange").className = pctClass(data.decision.last_pct);
    $("deskAsOf").textContent = [q.label, q.quote_time || q.price_date, sourceLabel(q.source), q.adjust === "qfq" ? "前复权" : q.adjust === "none" ? "未复权" : "复权未知",q.state === "live" ? "" : "仅供研究"].filter(Boolean).join("  ·  ");
    expireQuotes("desk", [data], () => {
      if (request === desk.sequence) $("deskAsOf").textContent = "报价已过期，请刷新行情";
    });
  } catch (err) {
    if (request !== desk.sequence) return;
    $("deskPlot").innerHTML = '<div class="plot-empty"><strong>暂时没有行情</strong><span>检查网络或切换标的，恢复后重新加载。</span><button class="btn btn-secondary" id="retryPlot">重新加载</button></div>';
    $("retryPlot").onclick = () => selectSymbol(code,true);
    $("deskAsOf").textContent = err.message;
  }
}

async function loadDesk(refresh=false, focusCode="") {
  const rev = ++desk.revision;
  try {
    const d = await apiGet("/api/desk");
    if (rev !== desk.revision) return;
    desk.watch = d.watch;
    drawWatchAuto(d.watch_auto);
    drawWatch();
    state.realAccount = d.account;
    desk.holdings = d.holdings;
    desk.quotes = {};
    applyEmergencyUI({...state.riskConfig,...d.risk_config});
    $("phase").textContent = "沪深 · " + d.calendar.phase_label.split("（")[0];
    $("marketClock").textContent = "更新于 " + d.calendar.market_time.slice(-8);
    $("deskCash").textContent = fmtMoney(d.account.cash);
    $("deskValue").textContent = d.holdings.length ? "估值中" : "¥0.00";
    $("deskRatio").textContent = d.holdings.length ? "--" : "0.0%";
    $("deskAlertCount").textContent = d.alerts.length ? "查看最新 →" : "暂无提醒";
    $("deskTimeline").innerHTML = d.alerts.map(e =>
      `<button data-id="${e.id}"><time>${escapeHtml(e.created_at.slice(5))}</time><b>${escapeHtml(e.name)}</b><span>${escapeHtml(e.title)}</span><small>${e.delivered ? "已送达" : "本地记录"}</small></button>`
    ).join("") || '<div class="empty-events">暂无提醒。持仓风险和候选变化会显示在这里。</div>';
    if (state.activeTab === "desk" && $("mtab-watch").classList.contains("active")) {
      const first = [...d.watch].sort(watchOrder)[0];
      selectSymbol(focusCode || (desk.started ? state.currentCode : first?.code || state.currentCode),refresh);
      desk.started = true;
    }
    $("deskSource").textContent = "更新报价中…";
    const {quotes} = await apiGet("/api/desk/quotes");
    if (rev !== desk.revision) return;
    desk.quotes = quotes;
    expireQuotes("watch", Object.values(quotes).map(q => ({quote_freshness:q.freshness})), () => {
      if (rev !== desk.revision) return;
      desk.quotes = {};
      drawWatch();
      $("deskValue").textContent = $("deskRatio").textContent = "--";
      $("deskSource").textContent = "报价到期，请刷新";
    });
    const prices = d.holdings.map(h => quotes[h.code]);
    if (prices.some(q => !["live","closed"].includes(q?.freshness.state))) {
      $("deskValue").textContent = "估值未知";
      $("deskRatio").textContent = "--";
    } else {
      const value = prices.reduce((sum,q,i) => sum + q.price*d.holdings[i].qty,0);
      $("deskValue").textContent = fmtMoney(value);
      $("deskRatio").textContent = value+d.account.cash > 0 ? (value*100/(value+d.account.cash)).toFixed(1)+"%" : "--";
    }
    const valid = d.watch.map(w => quotes[w.code]).filter(q => q?.price > 0);
    const times = valid.map(q => q.market_time).filter(Boolean).sort();
    $("deskSource").textContent = valid.length ? `${sourceLabel(valid[0].source)} · ${valid.length}/${d.watch.length} · ${times[0]?.slice(5,16) || "时间未知"}` : "未获取报价";
    drawWatch();
  } catch (err) {
    if (rev !== desk.revision) return;
    desk.quotes = {};
    drawWatch();
    $("deskValue").textContent = $("deskRatio").textContent = "--";
    $("deskSource").textContent = "刷新失败，请重试";
  }
}

function openPlan(code) {
  state.currentCode = code;
  switchTab("plan");
  if (state.activeTab === "plan" && code === $("planCode").value) {
    $("planCode").scrollIntoView({block:"center"});
    checkPlan(false);
  }
}

async function checkPlan(save) {
  const code = $("planCode").value.trim(), out = $("planResult");
  if (!/^\d{6}$/.test(code)) {out.textContent = "请输入 6 位证券代码"; return;}
  const expected = save && desk.preview?.code === code ? desk.preview.decision_id : undefined;
  const rev = ++desk.planRev;
  out.textContent = "核对中…";
  $("planSave").disabled = true;
  try {
    const res = await apiPost("/api/plans/generate", {code,budget:state.usableBudget,profile:state.profile,style:state.recStyle,asset_type:state.recAsset,save,expected_id:expected});
    if (save && res.ok) loadOperationPlans();
    if (rev !== desk.planRev) return;
    if (!res.ok) throw new Error(res.error);
    const p = res.plan, dc = p.decision_contract;
    desk.preview = dc;
    expireQuotes("single", [p], () => {
      if (rev === desk.planRev) out.textContent = "报价到期，请重新核验";
    });
    out.textContent = (save ? `已保存 #${p.id} · ` : "") + p.name + " · " + (dc?.allow_new_buy === true ?
      `上限 ${dc.allowed_qty} 股 · 手续费 ${fmtMoney(dc.fee_yuan)} · 合计 ${fmtMoney(dc.max_amount_yuan)} · 有效至 ${dc.valid_until}` :
      `允许 0 股 · ${dc?.blocked_reason || "未通过核验"}`);
    const levels = document.createElement("div");
    levels.textContent = "参考区间 " + p.buy_low + "～" + p.buy_high + " 元 · 止损 " + p.stop_loss + " · 止盈 " + p.take_profit_1;
    out.append(levels);
    if (dc.available) {
      const small = document.createElement("div");
      small.className = "small muted";
      small.textContent = `预算 ${fmtMoney(dc.budget_cap)} · 总仓余量 ${fmtMoney(dc.available.total)} · 单票余量 ${fmtMoney(dc.available.single)} · 单笔限制 ${fmtMoney(dc.available.order)} · 核验 ${dc.decision_id.slice(0,8)}`;
      out.append(small);
    }
  } catch (e) {if (rev === desk.planRev) {desk.preview = null; out.textContent = "无法核验 · " + e.message;}}
  finally { if (rev === desk.planRev) $("planSave").disabled = false; }
}

document.addEventListener("pilot-ready", () => {
  desk.planRev = 0;
  $("planCode").oninput = () => { ++desk.planRev; desk.preview = null; $("planSave").disabled = false; $("planResult").textContent = "请重新核验"; };
  $("planPreview").onclick = () => checkPlan(false);
  $("planSave").onclick = () => checkPlan(true);
  $("deskHoldings").onclick = () => switchTab("holdings","coach");
  $("deskAlert").onclick = $("deskAll").onclick = $("deskTimeline").onclick = () => switchTab("holdings","events");
  $("deskRefresh").onclick = () => loadDesk(true);
  $("watchAutoRun").onclick = async () => {
    const btn = $("watchAutoRun");
    btn.disabled = true;
    btn.textContent = "AI 筛选中…";
    try {
      const r = await apiPost("/api/watchlist/auto/scan", {});
      if (!r || !r.ok) throw new Error(r?.error || "筛选失败");
      const last = r.watch_auto?.latest;
      showToast(last?.note || "已完成智能自选筛选", last?.state === "failed" ? "error" : "ok");
      await loadDesk();
    } catch (err) {
      showToast(err.message || "筛选失败", "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "⚡ 立即筛选";
    }
  };
  $("watchAuto").onchange = async e => {
    const toggle = e.target, enabled = toggle.checked;
    toggle.disabled = true;
    try {
      const r = await apiPost("/api/schedules",{watch_auto_enabled:enabled});
      if (!r.ok) throw new Error(r.error || "保存失败");
      showToast(enabled ? "已开启自选自动增减，交易时段后台检查" : "已暂停自动增减，现有自选保留","ok");
      await loadDesk();
    } catch (err) { toggle.checked = !enabled; showToast(err.message,"error"); }
    finally { toggle.disabled = false; }
  };
  document.querySelector('[data-mtab="watch"]').addEventListener("click", () => {
    const first = [...desk.watch].sort(watchOrder)[0];
    selectSymbol(desk.started ? state.currentCode : first?.code || state.currentCode);
    desk.started = true;
  });
  $("watchAdd").onclick = () => $("searchInput").focus();
  $("watchEdit").onclick = () => {desk.edit = !desk.edit; $("watchEdit").textContent = desk.edit ? "完成" : "管理"; drawWatch();};
  $("sortWatch").onclick = () => {
    desk.sort = desk.sort === 0 ? -1 : desk.sort === -1 ? 1 : 0;
    $("sortWatch").textContent = "涨跌幅 " + (desk.sort === 0 ? "↕" : desk.sort === 1 ? "↑" : "↓");
    drawWatch();
  };
  let watchOffset=0, listOffset=0;
  $("watchReturn").onclick=()=>{
    $("deskSymbols").scrollTop=listOffset;
    window.scrollTo(0,watchOffset);
    $("deskSymbols").querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
  };
  $("deskSymbols").onclick = async e => {
    const target = e.target.closest("button");
    if (target?.dataset.symbol) {
      watchOffset=window.scrollY;
      listOffset=$("deskSymbols").scrollTop;
      selectSymbol(target.dataset.symbol);
      if(matchMedia("(max-width:760px)").matches){
        $("watchReturn").scrollIntoView({block:"start"});
        $("watchReturn").focus({preventScroll:true});
      }
    }
    if (target?.dataset.pin) {
      const w = desk.watch.find(item => item.code === target.dataset.pin);
      if (!w) return;
      const result = await apiPost("/api/watchlist", {code:w.code, name:w.name, is_etf:w.is_etf});
      if (result.ok) { showToast("已固定，自动增减将保留此项","ok"); loadDesk(); }
      else showToast(result.error,"error");
    }
    if (target?.dataset.remove && confirm("从自选移除 " + target.dataset.remove + "？当天不会再自动加入。")) {
      const saved = desk.watch.find(w=>w.code===target.dataset.remove);
      const deleted=await apiDelete("/api/watchlist/" + target.dataset.remove);
      if (saved && deleted.ok) {
        $("undoWatch").hidden=false;
        $("undoWatch").onclick=async()=>{
          const r=await apiPost("/api/watchlist",saved);
          if(r.ok){$("undoWatch").hidden=true;loadDesk();}
        };
      }
      loadDesk();
    }
  };
  $("deskPeriods").onclick = e => {
    if (!e.target.dataset.k) return;
    desk.period = e.target.dataset.k;
    for (const btn of $("deskPeriods").children) btn.classList.toggle("active",btn === e.target);
    selectSymbol(state.currentCode);
  };
  $("deskDetail").onclick = () => switchTab("chart");
  $("deskStar").onclick = async () => {
    if (desk.watch.some(w => w.code === state.currentCode)) { $("watchEdit").click(); return; }
    const r = await apiPost("/api/watchlist",{code:state.currentCode,name:desk.data?.name || state.currentCode});
    if (r.ok) loadDesk();
    else showToast(r.error,"error");
  };
  document.addEventListener("keydown", e => {
    if ($("mvDetail").open || e.ctrlKey || e.altKey || e.metaKey || e.target.closest("input,textarea,select,[contenteditable]") || document.querySelector(".modal:not(.hidden)")) return;
    if (e.key === "/") { e.preventDefault(); $("searchInput").focus(); }
    if (state.activeTab === "desk" && $("mtab-watch").classList.contains("active") && ["ArrowUp","ArrowDown"].includes(e.key)) {
      const rows = [...document.querySelectorAll(".watch-row")];
      const idx = rows.findIndex(r => r.dataset.symbol === state.currentCode);
      if (!rows.length) return;
      e.preventDefault();
      const row = rows[(idx + (e.key === "ArrowUp" ? -1 : 1) + rows.length) % rows.length];
      row.scrollIntoView({block:"nearest"});
      row.click();
    }
  });
  document.querySelector(".help-menu").addEventListener("click", e => { if (e.target.closest("button")) e.currentTarget.open = false; });
  loadDesk();
});

function chooseProfile(key) {
  const profiles = {steady:"20 日均线不下行，价格在均线上方 0～2%，成交量至少为前 5 日均量的 0.8 倍。",
    normal:"20 日均线不下行，价格在均线上方 0～3.5%，成交量至少达到前 5 日均量。",
    active:"20 日均线近 5 日至少上升 0.5%，价格在均线上方 0～5%，成交量至少为前 5 日均量的 1.3 倍。"};
  state.profile = Object.hasOwn(profiles,key) ? key : "steady";
  localStorage.setItem("pilotProfile",state.profile);
  $("planProfile").value = state.profile;
  if ($("riskProfiles")) for (const btn of $("riskProfiles").children) btn.setAttribute("aria-pressed",btn.dataset.profile === state.profile);
  if ($("profileTip")) $("profileTip").textContent = profiles[state.profile] + " 盘中使用前五个交易日同刻累计量对照，缺样本时估算仅供参考。手动仓位只改变额度，仍受大盘限制。";
  $("planCode").dispatchEvent(new Event("input"));
}
document.addEventListener("pilot-ready", () => {
  chooseProfile(state.profile);
  $("startScreen").onclick = () => switchTab("recommend");
  if ($("riskProfiles")) $("riskProfiles").onclick = e => {
    const btn = e.target.closest("[data-profile]");
    if (btn) { chooseProfile(btn.dataset.profile); loadScreener(); }
  };
  $("planProfile").onchange = e => {chooseProfile(e.target.value); $("btnRefreshPlanHub").click();};
});

function registerPlan(p) {
  const dc = p.decision_contract;
  if (!dc.allow_new_buy) return showToast(dc.blocked_reason,"error");
  openHoldingModal("BUY", {code:p.code,name:p.name,price:dc.price,stop_loss:p.stop_loss,
    qty:dc.allowed_qty,plan:p});
  expireQuotes("register", [p], () => {
    if ($("holdingModal").dataset.plan) {
      $("btnSubmitHolding").disabled = true;
      $("hmContext").textContent = "报价已到期，请关闭后重新核验计划。";
    }
  });
}

async function verifyHolding(pick) {
  const r = await apiPost("/api/plans/generate", {code:pick.code,profile:state.profile,style:state.recStyle,asset_type:state.recAsset,budget:state.usableBudget,save:true,expected_id:pick.decision_contract.decision_id});
  const dc = r.plan?.decision_contract;
  if (!r.ok || dc?.allow_new_buy !== true || dc.allowed_qty !== pick.suggested_qty || dc.price !== pick.price || dc.max_amount_yuan !== pick.est_cost || dc.fee_yuan !== pick.buy_fee) {
    showToast(r.error || dc?.blocked_reason || "额度或价格已变化，请重新核对","error");
    $("btnRefreshPlanHub").click();
    return;
  }
  loadOperationPlans();
  registerPlan(r.plan);
}

async function loadHistorical() {
  try {renderBacktest((await apiGet("/api/recommend/backtest?" + screenParams())).data);}
  catch { $("btSourcePill").textContent = "历史行情不足，请稍后重试"; }
}

let journalRequest = 0;
async function loadJournal() {
  const el = $("fillJournal"), request = ++journalRequest;
  try {
    const data = await apiGet("/api/review/journal");
    if (request !== journalRequest) return;
    const labels = {BUY:"买入",SELL:"清仓",TRIM:"减仓",ADD:"加仓"};
    const rows = data.logs.map(l => {
      const plan = data.plans.find(p => p.id === l.plan_id);
      const source = l.plan_id ? (l.source_kind==="deviation" ? "偏差 · 计划 #" : "计划 #")+l.plan_id : l.source_kind === "deviation" ? "偏差补录" : "独立登记";
      const notes = data.corrections.filter(c => c.ref === String(l.id));
      return `<details class="journal-row">
        <summary><span>${escapeHtml(l.name)} · ${labels[l.action]} ${l.qty} 股</span>
        <span>¥${Number(l.price).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:4})} / 股</span>
        <span>${l.net_pnl == null ? source : "净收益 "+fmtSignedMoney(l.net_pnl)}</span></summary>
        <div class="small muted">${escapeHtml(l.filled_at || l.trade_date)} · ${source} · 成交费 ${fmtMoney(l.fee)}
          ${l.buy_fee_part == null ? "" : " · 分摊买费 "+fmtMoney(l.buy_fee_part)}
          ${plan ? " · 原计划 "+plan.suggested_qty+" 股，参考价 "+"¥"+fmtPrice(plan.current_price,plan.is_etf) : ""}
          <br>${escapeHtml(l.reason || "无备注")}
          ${notes.map(n => `<br>更正说明 · ${escapeHtml(n.payload.reason)}`).join("")}
        </div>
        <button class="btn btn-ghost btn-sm" data-correction="${l.id}">补充更正说明</button>
      </details>`;
    });
    el.innerHTML = `<div class="journal-meta">可用现金 <b>${fmtMoney(data.account.cash)}</b> · 已实现净收益 <b>${fmtSignedMoney(data.realized)}</b> · 成交费用 ${fmtMoney(data.fees)}</div>
      <div class="small muted">共 ${data.total} 笔实际登记，展示最近 ${rows.length} 笔 · 不含存取款与模拟成交${data.unknown ? " · "+data.unknown+" 笔成本未知，已排除" : ""}</div>
      ${rows.join("") || '<div class="muted mt-8">尚无成交。保存计划不会扣款，实际成交后再登记。</div>'}
      <details class="journal-row"><summary>计划执行记录 · ${data.plans.length} 条</summary>
      ${data.plans.map(p => `<div class="small">#${p.id} · ${escapeHtml(p.name)} · ${({done:"已完成",cancelled:"已取消"})[p.status] || (p.progress.qty ? "部分登记" : "未登记")} · 已登记 ${p.progress.qty} / 原定 ${p.suggested_qty} 股 · ${fmtMoney(p.progress.amount)}</div>`).join("")}</details>`;
    el.querySelectorAll("[data-correction]").forEach(b => b.onclick = async () => {
      const reason = prompt("补充更正说明，保留原始记录和金额。");
      if (!reason?.trim()) return;
      const r = await apiPost("/api/review/correction", {log_id:Number(b.dataset.correction), reason});
      if (r.ok) loadJournal();
      else showToast(r.error,"error");
    });
  } catch { if (request === journalRequest) el.textContent = "流水读取失败，请点击刷新流水。"; }
}
$("refreshJournal").onclick = loadJournal;

function resumeReview() {
  if (document.hidden) return;
  if (state.activeTab === "plan") document.querySelector("#planSubtabs .active")?.click();
  if (state.activeTab === "recommend" && $("rtab-list")?.classList.contains("active")) loadScreener();
  if (state.activeTab === "desk") loadDesk(true);
  if (state.activeTab === "holdings") loadHoldingSection(document.querySelector("#holdSubtabs .active")?.dataset.htab);
  if (state.activeTab === "chart" && state.currentCode) switchTab("chart");
}
document.addEventListener("visibilitychange", resumeReview);
window.addEventListener("pageshow", event => { if (event.persisted) resumeReview(); });
window.addEventListener("online", resumeReview);
window.addEventListener("storage", event => {
  if (event.key === "pilotProfile") chooseProfile(event.newValue);
  if (event.key === "pilotProfile" || event.key === "accountUpdated") resumeReview();
});
