/* 行情看板。行情请求与本地账户独立加载，旧请求不得覆盖新选择。 */
const desk = {watch: [], quotes: {}, holdings: [], period: "intraday", sequence: 0, revision: 0, sort: 0, tickSeq: 0, tickFilter: "all", tickData: null, autoRefresh: true, tickTimer: null, chartTimer: null};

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

function watchOrder(_a, _b) {
  return 0;
}

function drawWatch() {
  window.dispatchEvent(new Event("desk-watch-update"));
  const scope=$("watchScope").value, query=$("watchKeyword").value.trim().toLowerCase();
  const list = desk.watch.filter(w=>{
    const auto=!!desk.auto?.managed[w.code];
    if (scope==="auto"&&!auto || scope==="manual"&&auto) return false;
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
      <span><b>${escapeHtml(w.name)}</b><small>${w.code.startsWith("6")||w.code.startsWith("5")?"沪":"深"} ${escapeHtml(w.code)} ${escapeHtml(localStorage.getItem("group-"+w.code))}${warning}</small>${tag}</span>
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

function drawIntradayChart(data) {
  const el = $("deskPlot");
  const pts = (data.points || []).filter(p => Number(p.price) > 0 && p.time);
  if (!pts.length) throw new Error("暂无分时走势数据");
  el.replaceChildren();
  const dec = Number(data.decimal ?? (data.is_etf ? 3 : 2));
  const preClose = Number(data.pre_close || pts[0].price || 0);
  const chart = LightweightCharts.createChart(el, {
    autoSize: true,
    layout: {attributionLogo:false, textColor:"#586b80", fontSize:11.5, background:{color:"#fff"}},
    grid: {vertLines:{color:"#f2f5f8"}, horzLines:{color:"#eef2f6"}},
    timeScale: {timeVisible:true, secondsVisible:false, borderColor:"#dce4ed"},
    rightPriceScale: {borderVisible:false, scaleMargins:{top:0.08, bottom:0.24}},
    crosshair: {mode:LightweightCharts.CrosshairMode.Normal}
  });
  desk.chart = chart;
  const toTs = t => toChartTime(t, "1m");
  const seriesPts = [];
  const seenTs = new Set();
  for (const p of pts) {
    const ts = toTs(p.time);
    if (typeof ts !== "number" || seenTs.has(ts)) continue;
    seenTs.add(ts);
    seriesPts.push({...p, ts});
  }
  if (!seriesPts.length) throw new Error("暂无有效分时时间点");
  const priceSeries = chart.addAreaSeries({
    lineColor:"#2563eb", lineWidth:1.8,
    topColor:"rgba(37, 99, 235, 0.16)", bottomColor:"rgba(37, 99, 235, 0.01)",
    priceFormat:{type:"price", precision:dec, minMove:data.is_etf ? 0.001 : 0.01},
    lastValueVisible:true, priceLineVisible:true, priceLineColor:"#2563eb"
  });
  priceSeries.setData(seriesPts.map(p => ({time:p.ts, value:Number(p.price)})));
  if (preClose > 0) {
    priceSeries.createPriceLine({
      price: preClose, color:"#94a3b8", lineWidth:1,
      lineStyle:LightweightCharts.LineStyle.Dashed,
      axisLabelVisible:true, title:"昨收"
    });
  }
  const avgSeries = chart.addLineSeries({
    color:"#eab308", lineWidth:1.4,
    lastValueVisible:false, priceLineVisible:false, crosshairMarkerVisible:false
  });
  avgSeries.setData(seriesPts.flatMap(p => Number(p.avg_price) > 0 ? [{time:p.ts, value:Number(p.avg_price)}] : []));
  const volSeries = chart.addHistogramSeries({
    priceScaleId:"vol", priceFormat:{type:"volume"},
    lastValueVisible:false, priceLineVisible:false
  });
  volSeries.priceScale().applyOptions({scaleMargins:{top:0.80, bottom:0}});
  volSeries.setData(seriesPts.map((p, i) => {
    const prev = i > 0 ? Number(seriesPts[i - 1].price) : preClose;
    return {time:p.ts, value:Number(p.volume || 0), color:Number(p.price) >= prev ? "#ff91ad" : "#6fdfc5"};
  }));
  chart.timeScale().fitContent();

  const legend = idx => {
    const p = seriesPts[idx];
    if (!p) return;
    const pctVal = p.pct != null ? Number(p.pct) : (preClose > 0 ? (Number(p.price) - preClose) / preClose * 100 : 0);
    const cls = pctVal > 0 ? "dt-up" : (pctVal < 0 ? "dt-down" : "");
    $("deskOhlc").innerHTML = `<span>${escapeHtml(p.hm || String(p.time).slice(11, 16))}</span>` +
      `<span>现价 <b class="${cls}">${Number(p.price).toFixed(dec)}</b></span>` +
      `<span style="color:#b36b05">均价 ${Number(p.avg_price || 0).toFixed(dec)}</span>` +
      `<span class="${cls}">${pctVal > 0 ? "+" : ""}${pctVal.toFixed(2)}%</span>` +
      `<span>量 ${Math.round(Number(p.volume || 0)).toLocaleString("zh-CN")}手</span>`;
  };
  legend(seriesPts.length - 1);
  chart.subscribeCrosshairMove(e => {
    const i = e.logical != null && seriesPts[Math.round(e.logical)] ? Math.round(e.logical) : seriesPts.length - 1;
    legend(i);
  });
}

function fmtAmountWan(wan) {
  const v = Number(wan || 0);
  if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(2) + "亿";
  return v.toFixed(0) + "万";
}

function renderOrderbook(ob, isEtfFallback=false, decFallback=2) {
  const body = $("dtOrderbookBody");
  const foot = $("dtOrderbookFoot");
  const wbEl = $("dtWeibi");
  const metricsEl = $("deskMetrics");
  if (!body || !foot || !wbEl) return;
  if (!ob || (!ob.asks?.length && !ob.bids?.length)) {
    body.innerHTML = '<div class="dt-ob-empty">暂无五档盘口</div>';
    foot.innerHTML = "<span>外盘 --</span><span>内盘 --</span>";
    wbEl.textContent = "委比 --";
    wbEl.className = "dt-weibi";
    if (metricsEl) metricsEl.innerHTML = "";
    return;
  }
  const dec = Number(ob.decimal ?? (isEtfFallback ? 3 : decFallback));
  const pre = Number(ob.pre_close || 0);
  const priceCls = p => pre > 0 ? (Number(p) > pre ? "dt-up" : (Number(p) < pre ? "dt-down" : "")) : "";

  if (metricsEl) {
    const amt = fmtAmountWan(ob.amount_wan);
    metricsEl.innerHTML =
      `<span>今开<b class="${priceCls(ob.open)}">${Number(ob.open || 0).toFixed(dec)}</b></span>` +
      `<span>最高<b class="${priceCls(ob.high)}">${Number(ob.high || 0).toFixed(dec)}</b></span>` +
      `<span>最低<b class="${priceCls(ob.low)}">${Number(ob.low || 0).toFixed(dec)}</b></span>` +
      `<span>昨收<b>${pre.toFixed(dec)}</b></span>` +
      `<span>换手<b>${Number(ob.turnover_pct || 0).toFixed(2)}%</b></span>` +
      `<span>量比<b>${Number(ob.vol_ratio || 0).toFixed(2)}</b></span>` +
      `<span>额<b>${escapeHtml(amt)}</b></span>`;
  }

  const allVols = [...(ob.asks || []), ...(ob.bids || [])].map(x => Number(x.vol || 0));
  const maxVol = Math.max(1, ...allVols);
  const rowHtml = (r, isAsk) => {
    const pct = Math.max(2, Math.min(100, Number(r.vol || 0) / maxVol * 100));
    const pStr = Number(r.price || 0) > 0 ? Number(r.price).toFixed(dec) : "--";
    return `<div class="dt-ob-row">
      <i class="dt-ob-bar ${isAsk ? "is-ask" : "is-bid"}" style="width:${pct.toFixed(1)}%" aria-hidden="true"></i>
      <span class="dt-ob-lbl">${escapeHtml(r.level)}</span>
      <span class="dt-ob-price ${priceCls(r.price)}">${pStr}</span>
      <span class="dt-ob-vol">${Number(r.vol || 0).toLocaleString("zh-CN")}</span>
    </div>`;
  };
  body.innerHTML = (ob.asks || []).map(r => rowHtml(r, true)).join("") +
    '<div class="dt-ob-sep"></div>' +
    (ob.bids || []).map(r => rowHtml(r, false)).join("");

  const wb = Number(ob.weibi_pct || 0);
  wbEl.textContent = `委比 ${wb > 0 ? "+" : ""}${wb.toFixed(2)}%`;
  wbEl.className = "dt-weibi " + (wb > 0 ? "dt-up" : (wb < 0 ? "dt-down" : ""));
  foot.innerHTML =
    `<span>外盘<b class="dt-up">${Number(ob.outer_vol || 0).toLocaleString("zh-CN")}</b></span>` +
    `<span>内盘<b class="dt-down">${Number(ob.inner_vol || 0).toLocaleString("zh-CN")}</b></span>`;
}

async function selectSymbol(code, refresh=false, reloadTicks=true, opts={}) {
  const silent = !!opts.silent;
  const request = ++desk.sequence;
  state.currentCode = code;
  if (!silent) {
    desk.data = null;
    desk.chart?.remove();
    desk.chart = null;
    drawWatch();
    $("deskName").textContent = desk.watch.find(w => w.code === code)?.name || "证券行情";
    $("deskCode").textContent = code;
    $("deskPrice").textContent = $("deskChange").textContent = "--";
    $("deskAsOf").textContent = $("deskOhlc").textContent = "";
    $("deskPlot").innerHTML = '<div class="plot-empty">加载行情中…</div>';
  }
  if (reloadTicks) loadStockTicks(code, refresh, {silent});
  try {
    if (desk.period === "intraday") {
      const {data} = await apiGet(`/api/intraday/${code}?lite=1&refresh=${Number(refresh)}`);
      if (request !== desk.sequence || state.activeTab !== "desk") return;
      if (silent && desk.chart) {
        try { desk.chart.remove(); } catch (_e) {}
        desk.chart = null;
      }
      drawIntradayChart(data);
      desk.data = data;
      const pts = data.points || [];
      const lastPt = pts[pts.length - 1] || {};
      const preClose = Number(data.pre_close || 0);
      const lastPrice = Number(lastPt.price || 0);
      const pctVal = lastPt.pct != null ? Number(lastPt.pct) : (preClose > 0 ? (lastPrice - preClose) / preClose * 100 : 0);
      $("deskName").textContent = data.name || code;
      $("deskPrice").textContent = fmtPrice(lastPrice, data.is_etf);
      $("deskChange").textContent = (pctVal > 0 ? "+" : "") + pctVal.toFixed(2) + "%";
      $("deskPrice").className = $("deskChange").className = pctClass(pctVal);
      $("deskAsOf").textContent = [data.trade_date, data.market_time?.slice(-8) || lastPt.hm, sourceLabel(data.source), data.is_stale ? "旧缓存" : "分时走势"].filter(Boolean).join("  ·  ");
      return;
    }
    const {data} = await apiGet(`/api/analyze/${code}?period=${desk.period}&refresh=${Number(refresh)}`);
    if (request !== desk.sequence || state.activeTab !== "desk") return;
    if (silent && desk.chart) {
      try { desk.chart.remove(); } catch (_e) {}
      desk.chart = null;
    }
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
    if (request !== desk.sequence || silent) return;
    $("deskPlot").innerHTML = '<div class="plot-empty"><strong>暂时没有行情</strong><span>检查网络或切换标的，恢复后重新加载。</span><button class="btn btn-secondary" id="retryPlot">重新加载</button></div>';
    $("retryPlot").onclick = () => selectSymbol(code, true, false);
    $("deskAsOf").textContent = err.message;
  }
}

function fmtTickAmount(yuan) {
  const v = Number(yuan || 0);
  const abs = Math.abs(v);
  if (abs >= 1e8) return (v / 1e8).toFixed(2) + "亿";
  if (abs >= 1e4) return (v / 1e4).toFixed(1) + "万";
  return Math.round(v).toLocaleString("zh-CN") + "元";
}

function renderStockTicks() {
  const body = $("dtTableBody");
  const sumEl = $("dtSummary");
  if (!body || !sumEl) return;
  const d = desk.tickData;
  if (!d || !Array.isArray(d.ticks)) {
    sumEl.innerHTML = "";
    return;
  }
  const s = d.summary || {};
  const buyPct = Math.max(0, Math.min(100, Number(s.buy_ratio_pct ?? 50)));
  const sellPct = Math.max(0, 100 - buyPct);
  const bigNet = Number(s.big_net_yuan || 0);
  const bigNetCls = bigNet > 0 ? "dt-up" : (bigNet < 0 ? "dt-down" : "");
  const bigNetStr = (bigNet > 0 ? "+" : "") + fmtTickAmount(bigNet);
  sumEl.innerHTML = `
    <div class="dt-ratio-labels">
      <span class="dt-up">买 ${buyPct.toFixed(1)}%</span>
      <span class="dt-down">卖 ${sellPct.toFixed(1)}%</span>
    </div>
    <div class="dt-bar" role="img" aria-label="主动买卖盘占比">
      <span class="dt-bar-buy" style="width:${buyPct.toFixed(1)}%"></span>
      <span class="dt-bar-sell" style="width:${sellPct.toFixed(1)}%"></span>
    </div>
    <div class="dt-mini-stats">
      <span>明细 <b>${Number(s.total_count || 0)}</b> 笔</span>
      <span>大单 <b>${Number(s.big_count || 0)}</b></span>
      <span>净 <b class="${bigNetCls}">${escapeHtml(bigNetStr)}</b></span>
    </div>
  `;

  const rows = desk.tickFilter === "big" ? d.ticks.filter(t => t.is_big) : d.ticks;
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="4" class="dt-empty">${desk.tickFilter === "big" ? "暂无 ≥20万 或 ≥500手 大单" : "暂无逐笔数据"}</td></tr>`;
    return;
  }
  const dec = Number(d.decimal ?? (d.is_etf ? 3 : 2));
  body.innerHTML = rows.map(t => {
    const chg = Number(t.change || 0);
    const chgCls = chg > 0 ? "dt-up" : (chg < 0 ? "dt-down" : "");
    const side = String(t.side || "M").toUpperCase();
    const sideBadge = side === "B"
      ? '<span class="dt-side dt-side-b">买</span>'
      : (side === "S" ? '<span class="dt-side dt-side-s">卖</span>' : '<span class="dt-side dt-side-m">中</span>');
    const bigBadge = t.is_big ? '<span class="dt-big-tag">大</span>' : "";
    const tip = `${t.time} 成交额 ${fmtTickAmount(t.amount_yuan)}`;
    return `<tr class="${t.is_big ? "dt-row-big" : ""}" title="${escapeHtml(tip)}">
      <td class="dt-time">${escapeHtml(t.time)}${bigBadge}</td>
      <td class="dt-num ${chgCls}">${Number(t.price || 0).toFixed(dec)}</td>
      <td class="dt-num">${Number(t.vol_lots || 0).toLocaleString("zh-CN")}</td>
      <td class="dt-side-col">${sideBadge}</td>
    </tr>`;
  }).join("");
}

async function loadStockTicks(code, refresh=false, opts={}) {
  const silent = !!opts.silent;
  const card = $("deskTicksCard");
  if (!card || !code) return;
  const seq = ++desk.tickSeq;
  const symName = desk.watch.find(w => w.code === code)?.name || code;
  if (!silent) {
    $("dtSymbolTag").textContent = symName === code ? code : `${symName}`;
    $("dtMeta").textContent = "五档与逐笔加载中…";
    $("dtTableBody").innerHTML = '<tr><td colspan="4" class="dt-empty">加载逐笔明细…</td></tr>';
  }
  try {
    const resp = await apiGet(`/api/ticks/${encodeURIComponent(code)}?limit=120&refresh=${Number(refresh)}`);
    if (seq !== desk.tickSeq || state.currentCode !== code) return;
    if (!resp.ok || !resp.data) throw new Error(resp.error || "逐笔数据不可用");
    desk.tickData = resp.data;
    const d = resp.data;
    const label = d.name && d.name !== d.code ? d.name : (symName || d.code || code);
    $("dtSymbolTag").textContent = label;
    const cacheTag = d.is_stale ? "旧缓存" : (d.cached ? `缓存${d.ttl_sec || 10}s` : (d.market_open ? `盘中${d.ttl_sec || 10}s` : `休市${Math.round((d.ttl_sec || 300) / 60)}m`));
    $("dtMeta").textContent = ["盘口: 腾讯", `逐笔: ${d.source_label || sourceLabel(d.source)}`, String(d.fetched_at || "").slice(-8), cacheTag].filter(Boolean).join(" · ");
    renderOrderbook(d.orderbook || null, d.is_etf, d.decimal);
    renderStockTicks();
  } catch (err) {
    if (seq !== desk.tickSeq || silent) return;
    desk.tickData = null;
    renderOrderbook(null);
    $("dtMeta").textContent = "逐笔拉取失败";
    $("dtSummary").innerHTML = "";
    $("dtTableBody").innerHTML = `<tr><td colspan="4" class="dt-empty">${escapeHtml(err.message || "暂时无法获取逐笔明细")}</td></tr>`;
  }
}

function isWatchActive() {
  return !document.hidden && state.activeTab === "desk" && $("mtab-watch")?.classList.contains("active");
}

function stopDeskAutoRefresh() {
  if (desk.tickTimer) { clearInterval(desk.tickTimer); desk.tickTimer = null; }
  if (desk.chartTimer) { clearInterval(desk.chartTimer); desk.chartTimer = null; }
}

function startDeskAutoRefresh() {
  stopDeskAutoRefresh();
  if (!desk.autoRefresh) return;
  desk.tickTimer = setInterval(() => {
    if (!isWatchActive() || !state.currentCode) return;
    loadStockTicks(state.currentCode, false, {silent: true});
  }, 10000);
  desk.chartTimer = setInterval(() => {
    if (!isWatchActive() || !state.currentCode) return;
    selectSymbol(state.currentCode, false, false, {silent: true});
  }, 15000);
}

async function loadDesk(refresh=false, focusCode="") {
  const rev = ++desk.revision;
  try {
    const d = await apiGet("/api/desk");
    if (rev !== desk.revision) return;
    desk.watch = d.watch;
    drawWatch();
    desk.quotes = {};
    if ($("phase")) $("phase").textContent = "沪深 · " + d.calendar.phase_label.split("（")[0];
    if ($("marketClock")) $("marketClock").textContent = "更新于 " + d.calendar.market_time.slice(-8);
    if (state.activeTab === "desk" && $("mtab-watch").classList.contains("active")) {
      const first = [...d.watch].sort(watchOrder)[0];
      selectSymbol(focusCode || (desk.started ? state.currentCode : first?.code || state.currentCode),refresh);
      desk.started = true;
    }
    $("deskSource").textContent = "更新报价中…";
    const {quotes} = await apiGet(`/api/desk/quotes?refresh=${Number(refresh)}`);
    if (rev !== desk.revision) return;
    desk.quotes = quotes;
    expireQuotes("watch", Object.values(quotes).map(q => ({quote_freshness:q.freshness})), () => {
      if (rev !== desk.revision) return;
      desk.quotes = {};
      drawWatch();
      $("deskSource").textContent = "报价到期，请刷新";
    });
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

document.addEventListener("pilot-ready", () => {
  $("deskRefresh").onclick = () => loadDesk(true);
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
    selectSymbol(state.currentCode, false, false);
  };
  if ($("dtFilterGroup")) {
    $("dtFilterGroup").onclick = e => {
      const btn = e.target.closest("[data-tfilter]");
      if (!btn) return;
      desk.tickFilter = btn.dataset.tfilter;
      for (const el of $("dtFilterGroup").children) el.classList.toggle("active", el === btn);
      renderStockTicks();
    };
  }
  if ($("dtRefreshBtn")) {
    $("dtRefreshBtn").onclick = () => {
      if (state.currentCode) loadStockTicks(state.currentCode, true);
    };
  }
  if ($("deskAutoRefresh")) {
    $("deskAutoRefresh").onclick = () => {
      desk.autoRefresh = !desk.autoRefresh;
      const btn = $("deskAutoRefresh");
      btn.classList.toggle("is-on", desk.autoRefresh);
      btn.textContent = desk.autoRefresh ? "● 自动刷新" : "○ 已暂停";
      if (desk.autoRefresh) startDeskAutoRefresh();
      else stopDeskAutoRefresh();
    };
  }
  startDeskAutoRefresh();
  if ($("deskDetail")) $("deskDetail").onclick = () => switchTab("desk", "watch");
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

document.addEventListener("pilot-ready", () => {
  if ($("startScreen")) $("startScreen").onclick = () => switchTab("themes");
});

function resumeReview() {
  if (document.hidden) return;
  if (state.activeTab === "desk") loadDesk(true);
}
document.addEventListener("visibilitychange", resumeReview);
window.addEventListener("pageshow", event => { if (event.persisted) resumeReview(); });
window.addEventListener("online", resumeReview);
window.addEventListener("storage", event => {
  if (event.key === "accountUpdated") resumeReview();
});
