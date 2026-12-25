/* 行情看板 → 当前热门（原创浅色 5 合 1 热门与事件中心）
 * 子视图：沪深热股 / 每日炒作题材 / 热门话题 / 重大事件时间轴 / 财经日历
 */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));

  function currentMonth() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function shiftMonth(ym, delta) {
    const [y, m] = String(ym || currentMonth()).split("-").map(Number);
    const d = new Date(y, (m || 1) - 1 + delta, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function todayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function fmtHeat(val) {
    const n = Number(val || 0);
    if (n >= 1e4) return `${(n / 1e4).toFixed(1)}万`;
    return `${Math.round(n)}`;
  }

  function fmtPct(val) {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) return "--";
    const n = Number(val);
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  }

  function pctTone(val) {
    const n = Number(val);
    if (!Number.isFinite(n) || n === 0) return "flat";
    return n > 0 ? "up" : "down";
  }

  const st = {
    inited: false,
    sub: "stocks", // stocks | themes | topics | timeline | calendar
    loading: false,
    keyword: "",
    stockFilter: "all", // all | board | up | down
    calFilter: "all", // all | event | economic | holiday
    onlyUpcoming: true,
    month: currentMonth(),
    expandedTimeline: new Set(),
    cache: { stocks: null, themes: null, topics: null, timeline: null, calendar: null },
    error: "",
    requestId: 0,
  };

  function jumpStock(code) {
    if (code && typeof switchTab === "function") {
      state.currentCode = code;
      switchTab("chart");
    }
  }

  function renderStocks(data) {
    const raw = Array.isArray(data?.items) ? data.items : [];
    const kw = st.keyword.trim().toLowerCase();
    const filtered = raw.filter((it) => {
      if (st.stockFilter === "board" && !it.popularity_tag.includes("板")) return false;
      if (st.stockFilter === "up" && !(Number(it.change_pct) > 0)) return false;
      if (st.stockFilter === "down" && !(Number(it.change_pct) < 0)) return false;
      if (kw) {
        const hay = `${it.name} ${it.code} ${(it.concept_tags || []).join(" ")} ${it.popularity_tag || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    const filterBar = `<div class="hc-subbar">
      ${[
        ["all", "全部热股", raw.length],
        ["board", "🔥 连板高人气", raw.filter((x) => String(x.popularity_tag || "").includes("板")).length],
        ["up", "红盘强势", raw.filter((x) => Number(x.change_pct) > 0).length],
        ["down", "绿盘回调", raw.filter((x) => Number(x.change_pct) < 0).length],
      ]
        .map(
          ([k, label, n]) =>
            `<button type="button" class="hc-pill${st.stockFilter === k ? " active" : ""}" data-hc-sfilter="${k}">${label} <em>${n}</em></button>`
        )
        .join("")}
      <span class="hc-src-inline">来源：${esc(data?.source || "同花顺热榜 + 腾讯行情")}</span>
    </div>`;

    if (!filtered.length) return `${filterBar}<div class="hc-empty">当前筛选下暂无热股</div>`;

    const maxHeat = Math.max(1, ...filtered.map((x) => Number(x.heat || 0)));
    const showPodium = st.stockFilter === "all" && !kw && filtered.length >= 3;
    const top3 = showPodium ? filtered.slice(0, 3) : [];
    const rest = showPodium ? filtered.slice(3) : filtered;

    const podiumHtml = showPodium
      ? `<div class="hc-podium">${top3
          .map((it, i) => {
            const rc = Number(it.rank_change || 0);
            const rcTxt = rc > 0 ? `↑${rc}` : rc < 0 ? `↓${Math.abs(rc)}` : "—";
            return `<article class="hc-pod-card rank-${i + 1}" data-hc-stock="${esc(it.code)}">
              <div class="hc-pod-head">
                <span class="hc-medal">TOP ${it.rank}</span>
                ${it.popularity_tag ? `<span class="hc-pop-tag">${esc(it.popularity_tag)}</span>` : ""}
                <span class="hc-rc ${rc > 0 ? "up" : rc < 0 ? "down" : ""}">${rcTxt}</span>
              </div>
              <div class="hc-pod-name"><b>${esc(it.name)}</b><span>${esc(it.code)}</span></div>
              <div class="hc-pod-quote">
                <strong class="hc-price">${it.price != null ? `¥${Number(it.price).toFixed(2)}` : "--"}</strong>
                <em class="hc-chg ${pctTone(it.change_pct)}">${esc(fmtPct(it.change_pct))}</em>
              </div>
              <div class="hc-pod-tags">${(it.concept_tags || []).map((c) => `<span>${esc(c)}</span>`).join("")}</div>
              <div class="hc-pod-foot">
                <span class="hc-heat-txt">热度 <b>${esc(fmtHeat(it.heat))}</b></span>
                <button type="button" class="hc-btn-go" data-hc-stock="${esc(it.code)}">看图体检 ›</button>
              </div>
            </article>`;
          })
          .join("")}</div>`
      : "";

    const listHtml = rest.length
      ? `<div class="hc-rank-list card">${rest
          .map((it) => {
            const pct = Math.max(6, Math.min(100, (Number(it.heat || 0) / maxHeat) * 100));
            const rc = Number(it.rank_change || 0);
            const rcHtml = rc > 0 ? `<span class="hc-rc up">↑${rc}</span>` : rc < 0 ? `<span class="hc-rc down">↓${Math.abs(rc)}</span>` : `<span class="hc-rc">—</span>`;
            return `<div class="hc-rank-row" data-hc-stock="${esc(it.code)}">
              <span class="hc-rnum">${it.rank}</span>
              <div class="hc-rinfo">
                <div class="hc-rtop">
                  <b>${esc(it.name)}</b>
                  <span class="hc-rcode">${esc(it.code)}</span>
                  ${it.popularity_tag ? `<span class="hc-pop-tag">${esc(it.popularity_tag)}</span>` : ""}
                </div>
                <div class="hc-rtags">${(it.concept_tags || []).map((c) => `<span>${esc(c)}</span>`).join("")}</div>
              </div>
              <div class="hc-rquote">
                <span class="hc-rprice">${it.price != null ? `¥${Number(it.price).toFixed(2)}` : "--"}</span>
                <em class="hc-chg ${pctTone(it.change_pct)}">${esc(fmtPct(it.change_pct))}</em>
              </div>
              <div class="hc-rheat">
                <span class="hc-track"><span class="hc-fill" style="width:${pct.toFixed(1)}%"></span></span>
                <b>${esc(fmtHeat(it.heat))}</b>
              </div>
              ${rcHtml}
              <button type="button" class="hc-btn-go" data-hc-stock="${esc(it.code)}">看图 ›</button>
            </div>`;
          })
          .join("")}</div>`
      : "";

    return `${filterBar}${podiumHtml}${listHtml}`;
  }

  function renderThemes(data) {
    const days = Array.isArray(data?.days) ? data.days : [];
    const kw = st.keyword.trim().toLowerCase();
    const filteredDays = days
      .map((d) => ({
        ...d,
        events: (d.events || []).filter((ev) => {
          if (!kw) return true;
          const hay = `${ev.title} ${(ev.themes || []).map((t) => t.name).join(" ")} ${(ev.leaders || []).map((l) => l.name).join(" ")}`.toLowerCase();
          return hay.includes(kw);
        }),
      }))
      .filter((d) => d.events.length > 0);

    if (!filteredDays.length) return `<div class="hc-empty">暂无匹配的每日炒作题材</div>`;

    let aiIdx = 0;
    const flatThemes = [];
    const html = filteredDays
      .map((d) => {
        const cards = d.events
          .map((ev) => {
            const idx = aiIdx++;
            flatThemes.push({ date: d.date, ev });
            const tTags = (ev.themes || [])
              .map((t) => `<span class="hc-theme-tag t-${esc(t.type)}">${esc(t.name)}</span>`)
              .join("");
            const leaders = (ev.leaders || [])
              .map(
                (l) => `<button type="button" class="hc-leader-pill" data-hc-stock="${esc(l.code)}">
                  <b>${esc(l.name)}</b>
                  <em class="${pctTone(l.change_pct)}">${esc(fmtPct(l.change_pct))}</em>
                  ${l.board_tag ? `<i>${esc(l.board_tag)}</i>` : ""}
                  ›
                </button>`
              )
              .join("");
            return `<article class="hc-theme-card">
              <div class="hc-theme-head">
                <div class="hc-theme-tags">${tTags}</div>
                <span class="hc-flame">🔥 ${esc(fmtHeat(ev.heat))}</span>
              </div>
              <h4 class="hc-theme-title">${esc(ev.title)}</h4>
              <div class="hc-theme-foot">
                <div class="hc-leaders">${leaders || '<span class="hc-muted">暂无标注龙头股</span>'}</div>
                <button type="button" class="hc-btn-ai" data-hc-ai-theme="${idx}">✨ AI 拆解</button>
              </div>
            </article>`;
          })
          .join("");
        return `<section class="hc-day-group">
          <div class="hc-day-head">
            <span class="hc-day-dot"></span>
            <h3>${esc(d.date)} · ${esc(d.weekday)}</h3>
            <span class="hc-day-count">${d.events.length} 个催化 · 总热度 ${esc(fmtHeat(d.total_heat))}</span>
          </div>
          <div class="hc-theme-grid">${cards}</div>
        </section>`;
      })
      .join("");
    st._flatThemes = flatThemes;
    return `<div class="hc-subbar"><span class="hc-src-inline">来源：${esc(data?.source || "同花顺竞题材")} · 点击龙头股胶囊直达个股分析</span></div>${html}`;
  }

  function renderTopics(data) {
    const raw = Array.isArray(data?.items) ? data.items : [];
    const kw = st.keyword.trim().toLowerCase();
    const list = raw.filter((it) => {
      if (!kw) return true;
      return `${it.title} ${it.desc} ${(it.stocks || []).map((s) => s.name).join(" ")}`.toLowerCase().includes(kw);
    });
    st._topics = list;
    if (!list.length) return `<div class="hc-empty">暂无匹配的热门话题</div>`;

    return `<div class="hc-subbar"><span class="hc-src-inline">来源：${esc(data?.source || "东方财富股吧")} · 共 ${list.length} 个热议话题</span></div>
      <div class="hc-topic-grid">${list
        .map((it, idx) => {
          const stPills = (it.stocks || [])
            .map((s) => `<button type="button" class="hc-etf-pill" data-hc-stock="${esc(s.code)}">${esc(s.name)} <span>${esc(s.code)}</span> ›</button>`)
            .join("");
          return `<article class="hc-topic-card">
            <div class="hc-topic-meta">
              <span class="hc-topic-stat">👁 ${esc(fmtHeat(it.clicks))} 阅读</span>
              <span class="hc-topic-stat">💬 ${esc(fmtHeat(it.posts))} 讨论</span>
            </div>
            <h4 class="hc-topic-title">${esc(it.title)}</h4>
            ${it.desc ? `<p class="hc-topic-desc">${esc(it.desc)}</p>` : ""}
            ${stPills ? `<div class="hc-topic-stocks">${stPills}</div>` : ""}
            <div class="hc-topic-foot">
              <button type="button" class="hc-btn-ai" data-hc-ai-topic="${idx}">✨ AI 拆解</button>
              <a class="hc-btn-link" href="${esc(it.url)}" target="_blank" rel="noopener noreferrer">查看热议 ↗</a>
            </div>
          </article>`;
        })
        .join("")}</div>`;
  }

  function renderTimeline(data) {
    const days = Array.isArray(data?.days) ? data.days : [];
    const today = todayIso();
    const kw = st.keyword.trim().toLowerCase();
    const filtered = days
      .filter((d) => !st.onlyUpcoming || d.date >= today)
      .map((d) => ({
        ...d,
        events: (d.events || []).filter((ev) => {
          if (!kw) return true;
          return `${ev.title} ${ev.content} ${(ev.sectors || []).join(" ")}`.toLowerCase().includes(kw);
        }),
      }))
      .filter((d) => d.events.length > 0);

    const bar = `<div class="hc-subbar">
      <div class="hc-month-nav">
        <button type="button" class="hc-pill" data-hc-month="-1">‹ 上月</button>
        <strong class="hc-month-label">${esc(st.month)}</strong>
        <button type="button" class="hc-pill" data-hc-month="1">下月 ›</button>
      </div>
      <button type="button" class="hc-pill${st.onlyUpcoming ? " active" : ""}" data-hc-action="toggle-upcoming">${st.onlyUpcoming ? "✓ 只看今日及未来" : "显示全月事件"}</button>
      <span class="hc-src-inline">来源：${esc(data?.source || "韭研公社")} · 点击事件可展开背景详情</span>
    </div>`;

    if (!filtered.length) return `${bar}<div class="hc-empty">该时间段暂无重大事件，可关闭「只看今日及未来」或切换月份。</div>`;

    return `${bar}<div class="hc-tl-list">${filtered
      .map((d) => {
        const [, mm, dd] = d.date.split("-");
        const isToday = d.date === today;
        const evHtml = d.events
          .map((ev) => {
            const key = `${d.date}:${ev.id || ev.title}`;
            const open = st.expandedTimeline.has(key);
            const secs = (ev.sectors || []).map((s) => `<span class="hc-sec-tag">⚡ ${esc(s)}</span>`).join("");
            return `<div class="hc-tl-item${open ? " open" : ""}">
              <button type="button" class="hc-tl-btn" data-hc-tl="${esc(key)}">
                <span class="hc-tl-title">${esc(ev.title)}</span>
                ${secs}
                ${ev.content ? `<span class="hc-tl-arrow">${open ? "收起 ▴" : "详情 ▾"}</span>` : ""}
              </button>
              ${open && ev.content ? `<p class="hc-tl-content">${esc(ev.content)}</p>` : ""}
            </div>`;
          })
          .join("");
        return `<article class="hc-tl-day${isToday ? " is-today" : ""}">
          <div class="hc-cal-badge">
            <small>${esc(mm)}月</small>
            <b>${esc(dd)}</b>
            <span>${isToday ? "今天" : esc(d.weekday.replace("星期", "周"))}</span>
          </div>
          <div class="hc-tl-events">${evHtml}</div>
        </article>`;
      })
      .join("")}</div>`;
  }

  function renderCalendar(data) {
    const days = Array.isArray(data?.days) ? data.days : [];
    const kw = st.keyword.trim().toLowerCase();
    const filtered = days
      .map((d) => ({
        ...d,
        items: (d.items || []).filter((it) => {
          if (st.calFilter !== "all" && it.kind !== st.calFilter) return false;
          if (kw && !`${it.title} ${it.country}`.toLowerCase().includes(kw)) return false;
          return true;
        }),
      }))
      .filter((d) => d.items.length > 0);

    const bar = `<div class="hc-subbar">
      ${[
        ["all", "全部日历"],
        ["event", "📌 会议与事件"],
        ["economic", "📊 宏观数据"],
        ["holiday", "🌙 休市提醒"],
      ]
        .map(([k, label]) => `<button type="button" class="hc-pill${st.calFilter === k ? " active" : ""}" data-hc-cfilter="${k}">${label}</button>`)
        .join("")}
      <span class="hc-src-inline">来源：${esc(data?.source || "财联社")}</span>
    </div>`;

    if (!filtered.length) return `${bar}<div class="hc-empty">当前筛选条件下暂无财经日历项</div>`;

    return `${bar}<div class="hc-cal-days">${filtered
      .map((d) => {
        const rows = d.items
          .map((it) => {
            const kindLabel = it.kind === "holiday" ? "休市" : it.kind === "economic" ? "宏观" : "事件";
            const macroHtml =
              it.kind === "economic" && (it.previous || it.consensus || it.actual)
                ? `<div class="hc-macro-stats">
                    <span>前值 <b>${esc(it.previous || "—")}</b></span>
                    <span>预期 <b>${esc(it.consensus || "—")}</b></span>
                    <span>今值 <b>${esc(it.actual || "待公布")}</b></span>
                  </div>`
                : "";
            return `<div class="hc-cal-row${it.important ? " is-imp" : ""} kind-${esc(it.kind)}">
              <span class="hc-cal-time">${esc(it.time)}</span>
              <span class="hc-cal-kind kind-${esc(it.kind)}">${kindLabel}</span>
              <div class="hc-cal-body">
                <div class="hc-cal-title">${it.country ? `<em>${esc(it.country)}</em>` : ""}${esc(it.title)}</div>
                ${macroHtml}
              </div>
            </div>`;
          })
          .join("");
        return `<section class="hc-day-group">
          <div class="hc-day-head">
            <span class="hc-day-dot"></span>
            <h3>${esc(d.date)} · ${esc(d.weekday)}</h3>
            <span class="hc-day-count">${d.items.length} 项</span>
          </div>
          <div class="hc-cal-card card">${rows}</div>
        </section>`;
      })
      .join("")}</div>`;
  }

  function render() {
    const root = $("hotCenterRoot");
    if (!root) return;
    const tabs = [
      ["stocks", "🔥 沪深热股"],
      ["themes", "🎯 每日炒作题材"],
      ["topics", "💬 热门话题"],
      ["timeline", "🗓 重大事件时间轴"],
      ["calendar", "📅 财经日历"],
    ];

    const curData = st.cache[st.sub];
    let bodyHtml = "";
    if (st.loading && !curData) {
      bodyHtml = `<div class="hc-empty">正在读取实时数据，请稍候…</div>`;
    } else if (st.error && !curData) {
      bodyHtml = `<div class="hc-empty hc-err">⚠️ ${esc(st.error)} <button type="button" class="hc-btn" data-hc-action="refresh">重试</button></div>`;
    } else if (st.sub === "stocks") bodyHtml = renderStocks(curData);
    else if (st.sub === "themes") bodyHtml = renderThemes(curData);
    else if (st.sub === "topics") bodyHtml = renderTopics(curData);
    else if (st.sub === "timeline") bodyHtml = renderTimeline(curData);
    else if (st.sub === "calendar") bodyHtml = renderCalendar(curData);

    root.innerHTML = `
      <div class="hc-canvas">
        <section class="hc-control card" aria-label="当前热门导航">
          <div class="hc-top-row">
            <h2 class="hc-heading">当前热门</h2>
            <div class="hc-tabs" role="tablist">
              ${tabs
                .map(([k, label]) => `<button type="button" class="hc-tab-btn${st.sub === k ? " active" : ""}" data-hc-sub="${k}">${label}</button>`)
                .join("")}
            </div>
            <div class="hc-toolbar">
              <input id="hcSearchInput" class="hc-search" type="search" value="${esc(st.keyword)}" placeholder="过滤当前内容…" aria-label="过滤当前热门" />
              <button type="button" class="hc-btn hc-btn-refresh" data-hc-action="refresh"${st.loading ? " disabled" : ""}>${st.loading ? "同步中…" : "↻ 刷新"}</button>
            </div>
          </div>
        </section>
        ${bodyHtml}
      </div>
    `;

    const sEl = root.querySelector("#hcSearchInput");
    if (sEl) {
      sEl.addEventListener("input", (e) => {
        st.keyword = e.target.value || "";
        const caret = sEl.selectionStart;
        render();
        const next = $("hotCenterRoot")?.querySelector("#hcSearchInput");
        if (next) {
          next.focus();
          try {
            next.setSelectionRange(caret, caret);
          } catch (_) {}
        }
      });
    }
  }

  async function loadSub(sub, refresh = false) {
    const rid = ++st.requestId;
    st.loading = true;
    st.error = "";
    render();
    let url = "";
    const rf = refresh ? "1" : "0";
    if (sub === "stocks") url = `/api/hot/stocks?refresh=${rf}`;
    else if (sub === "themes") url = `/api/hot/themes?refresh=${rf}`;
    else if (sub === "topics") url = `/api/hot/topics?refresh=${rf}`;
    else if (sub === "timeline") url = `/api/hot/timeline?month=${encodeURIComponent(st.month)}&refresh=${rf}`;
    else if (sub === "calendar") url = `/api/hot/calendar?refresh=${rf}`;
    try {
      const res = await apiGet(url);
      if (rid !== st.requestId) return;
      if (!res || !res.ok) st.error = (res && res.error) || "获取热门数据失败";
      else st.cache[sub] = res;
    } catch (err) {
      if (rid !== st.requestId) return;
      st.error = err.message || "网络请求失败";
    } finally {
      if (rid === st.requestId) {
        st.loading = false;
        render();
      }
    }
  }

  function setupDelegation() {
    const root = $("hotCenterRoot");
    if (!root || root.dataset.hcBound) return;
    root.dataset.hcBound = "1";
    root.addEventListener("click", (e) => {
      const stockBtn = e.target.closest("[data-hc-stock]");
      if (stockBtn) {
        jumpStock(stockBtn.dataset.hcStock);
        return;
      }
      const subBtn = e.target.closest("[data-hc-sub]");
      if (subBtn) {
        st.sub = subBtn.dataset.hcSub || "stocks";
        st.keyword = "";
        if (!st.cache[st.sub]) loadSub(st.sub, false);
        else render();
        return;
      }
      const sfBtn = e.target.closest("[data-hc-sfilter]");
      if (sfBtn) {
        st.stockFilter = sfBtn.dataset.hcSfilter || "all";
        render();
        return;
      }
      const cfBtn = e.target.closest("[data-hc-cfilter]");
      if (cfBtn) {
        st.calFilter = cfBtn.dataset.hcCfilter || "all";
        render();
        return;
      }
      const mBtn = e.target.closest("[data-hc-month]");
      if (mBtn) {
        st.month = shiftMonth(st.month, Number(mBtn.dataset.hcMonth || 0));
        st.onlyUpcoming = false;
        loadSub("timeline", false);
        return;
      }
      const tlBtn = e.target.closest("[data-hc-tl]");
      if (tlBtn) {
        const key = tlBtn.dataset.hcTl;
        if (st.expandedTimeline.has(key)) st.expandedTimeline.delete(key);
        else st.expandedTimeline.add(key);
        render();
        return;
      }
      const aiThemeBtn = e.target.closest("[data-hc-ai-theme]");
      if (aiThemeBtn && typeof window.openCoachAiModal === "function") {
        const entry = (st._flatThemes || [])[Number(aiThemeBtn.dataset.hcAiTheme)];
        if (entry) {
          const ev = entry.ev;
          const ctx = [
            `炒作题材日期：${entry.date}`,
            `催化事件：${ev.title}`,
            `热度：${fmtHeat(ev.heat)}`,
            `关联板块：${(ev.themes || []).map((t) => t.name).join("、")}`,
            `龙头股：${(ev.leaders || []).map((l) => `${l.name}(${l.code}) ${fmtPct(l.change_pct)} ${l.board_tag}`).join("；")}`,
            "请帮小白分析：这是持续性主线还是脉冲一日游？今天适不适合追高？",
          ].join("\n");
          window.openCoachAiModal("hot", ctx, `题材拆解 · ${ev.themes?.[0]?.name || "热门题材"}`);
        }
        return;
      }
      const aiTopicBtn = e.target.closest("[data-hc-ai-topic]");
      if (aiTopicBtn && typeof window.openCoachAiModal === "function") {
        const it = (st._topics || [])[Number(aiTopicBtn.dataset.hcAiTopic)];
        if (it) {
          const ctx = [
            `热门话题：${it.title}`,
            `讨论热度：${fmtHeat(it.clicks)} 阅读 / ${fmtHeat(it.posts)} 讨论`,
            `摘要：${it.desc}`,
            `关联标的：${(it.stocks || []).map((s) => `${s.name}(${s.code})`).join("、")}`,
            "请帮小白理性拆解这个热议话题的机会与情绪接盘风险。",
          ].join("\n");
          window.openCoachAiModal("hot", ctx, `话题解读 · ${it.title.slice(0, 12)}`);
        }
        return;
      }
      const actBtn = e.target.closest("[data-hc-action]");
      if (actBtn) {
        const act = actBtn.dataset.hcAction;
        if (act === "refresh") loadSub(st.sub, true);
        else if (act === "toggle-upcoming") {
          st.onlyUpcoming = !st.onlyUpcoming;
          render();
        }
      }
    });
  }

  window.openHotCenterTab = async () => {
    setupDelegation();
    if (!st.inited) {
      st.inited = true;
      render();
      await loadSub(st.sub, false);
    } else if (!st.cache[st.sub] && !st.loading) {
      await loadSub(st.sub, false);
    }
  };

  document.addEventListener("pilot-ready", () => {
    setupDelegation();
    render();
    document.querySelector('#marketTabs [data-mtab="hot"]')?.addEventListener("click", () => {
      window.openHotCenterTab();
    });
  });
})();
