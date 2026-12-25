function showRadarContext(context) {
  const el = $("radarContext");
  if (!el) return;
  el.hidden = !context;
  if (!context) return;
  el.innerHTML =
    '<summary class="rd-summary-pill">快照 · ' + escapeHtml(context.at) + ' · ' + escapeHtml(context.analysis) + '</summary>' +
    '<div class="rd-kv-card">' +
    [context.summary, ...(context.evidence || []), "仅供复核，不产生交易许可。"]
      .map((s) => `<div class="rd-kv-row"><span>${escapeHtml(s)}</span></div>`)
      .join("") +
    "</div>";
}

(() => {
  const area = $("radarArea"), body = $("radarBody"), status = $("radarStatus");
  const start = $("radarStart"), end = $("radarEnd"), limit = $("radarLimit");
  const esc = escapeHtml;
  const empty = (s) => `<div class="rd-empty">${esc(s)}</div>`;
  const tabs = (values, current, attr) =>
    `<div class="rd-tabs">${values.map(([id, label]) =>
      `<button type="button" data-${attr}="${esc(id)}" aria-pressed="${current === id}">${esc(label)}</button>`
    ).join("")}</div>`;

  let archive = null, revision = 0;
  let board = "all", theme = "全部", ladderDay = "", sourceTipText = "";
  const lists = new Map();

  function stock(r, key, codes, day = "") {
    if (!lists.has(key)) {
      lists.set(key, { codes: [...new Set((codes || []).filter((c) => /^\d{6}$/.test(c)))], day });
    }
    return `<button type="button" class="rd-stock" data-stock="${esc(r.code)}" data-list="${key}">
      <b>${esc(r.name || "查看个股")}</b><small>${esc(r.code)}</small></button>`;
  }

  function render(html) {
    body.innerHTML = html;
  }

  function setSourceTip(lines) {
    sourceTipText = (lines || []).filter(Boolean).join("\n");
    const pop = $("rdSourcePopover");
    if (pop && !pop.hidden) {
      pop.innerHTML = sourceTipText
        ? sourceTipText.split("\n").map((ln) => `<div class="rd-pop-line">${esc(ln)}</div>`).join("")
        : '<div class="rd-pop-line">暂无额外口径信息。</div>';
    }
  }

  function sealBadge(r) {
    const t = String(r.time || "");
    const opens = r.opens;
    const pills = [];
    if (t && t <= "09:35:00") {
      pills.push('<span class="rd-seal-pill fast">⚡ 早盘秒板</span>');
    }
    if (opens === 0) {
      pills.push('<span class="rd-seal-pill solid">稳封 · 0开板</span>');
    } else if (opens != null && opens > 0) {
      pills.push(`<span class="rd-seal-pill split">开板 ${esc(opens)} 次 · 分歧</span>`);
    }
    return pills.join("");
  }

  function boardRows(day) {
    const rowsAll = day.rows || [];
    const heights = new Map();
    for (const r of rowsAll) {
      const h = String(r.height || 0);
      heights.set(h, (heights.get(h) || 0) + 1);
    }
    const label = (h) => (h === "0" ? "待核验" : h === "1" ? "首板" : h + " 连板");
    const kinds = [...heights.keys()].sort((a, b) => Number(b) - Number(a));
    const rows = rowsAll.filter((r) => board === "all" || (board === "multi" && r.height > 1) || String(r.height || 0) === board);
    const codes = rows.map((r) => r.code);

    const filterBar = tabs(
      [["all", "全部 " + rowsAll.length], ["multi", "连板 " + rowsAll.filter((r) => r.height > 1).length], ...kinds.map((h) => [h, label(h) + " · " + heights.get(h)])],
      board,
      "height"
    );
    const listHtml = rows.map((r) => {
      const concepts = (r.concepts || []).slice(0, 3);
      const levelCls = r.height >= 4 ? "top" : r.height > 1 ? "high" : "";
      const hasNotice = Boolean(r.notices && r.notices.length);
      return `<article class="rd-board-card">
        <div class="rd-board-left">
          <b class="rd-level ${levelCls}">${r.height === 1 ? "首板" : r.height ? r.height + " 板" : "待核"}</b>
          ${stock(r, "boards", codes, day.day)}
        </div>
        <div class="rd-board-mid">
          <div class="rd-tag-row">
            <span class="rd-ind-pill">${esc(r.industry || "行业待核")}</span>
            ${concepts.map((c) => `<span class="rd-concept-tag">${esc(c)}</span>`).join("")}
          </div>
          <div class="rd-seal-row">
            <span class="rd-time-chip">封板 ${esc(r.time || "--")}</span>
            ${r.pattern ? `<span class="rd-pat-chip">${esc(r.pattern)}</span>` : ""}
            ${sealBadge(r)}
          </div>
          <details class="rd-basis" data-key="basis-${esc(r.code)}">
            <summary class="rd-basis-btn">${hasNotice ? "查看公告与依据" : "封板详情"} <span class="rd-chev">▾</span></summary>
            <div class="rd-kv-card">
              <div class="rd-kv-row"><span class="rd-kv-k">封板节奏</span><span class="rd-kv-v">${esc(day.day)} ${esc(r.time || "--")} · ${esc(r.pattern || "连板待核")}${r.opens == null ? "" : ` · 开板 ${r.opens} 次`}</span></div>
              <div class="rd-kv-row"><span class="rd-kv-k">所属题材</span><span class="rd-kv-v">${esc((r.concepts || []).join(" / ") || "未披露")}</span></div>
              <div class="rd-kv-row"><span class="rd-kv-k">公告核验</span><span class="rd-kv-v">${hasNotice ? r.notices.map((n) => `${esc(n.at)} ${esc(n.title)}`).join("；") : "本机暂未收录当日公告，请结合个股分析进一步确认。"}</span></div>
            </div>
          </details>
        </div>
        <div class="rd-board-act">
          <button type="button" class="rd-go-btn" data-stock="${esc(r.code)}" data-list="boards">看图 ›</button>
        </div>
      </article>`;
    }).join("") || empty("当前筛选项下暂无涨停股");

    return filterBar + `<div class="rd-board-list">${listHtml}</div>`;
  }

  function themes() {
    const thr = Number(archive.threshold || 0);
    const hits = (archive.hits || [])
      .filter((h) => (theme === "全部" || h.kind === theme) && h.count > thr)
      .sort((a, b) => b.count - a.count || b.day.localeCompare(a.day));
    const codes = new Set(hits.flatMap((h) => h.codes));
    const peak = hits[0]?.count || 1;
    const byDay = new Map((archive.days || []).map((d) => [d.day, new Map((d.rows || []).map((r) => [r.code, r]))]));

    return `<div class="rd-between">${tabs(["全部", "行业", "概念"].map((k) => [k, k]), theme, "theme")}
      <small class="rd-meta-pill">${hits.length} 项 · 去重 ${codes.size} 只</small></div>` +
      (hits.map((h, i) => {
        const stocks = [...new Set(h.codes)].map((c) => byDay.get(h.day)?.get(c)).filter(Boolean);
        return `<details class="rd-theme" data-key="theme-${i}">
          <summary>
            <span class="rd-rank">${i + 1}</span>
            <div class="rd-theme-title"><b>${esc(h.name)}</b><small>${esc(h.kind)} · ${esc(h.day)}</small></div>
            <div class="rd-heat"><i style="width:${(100 * h.count) / peak}%"></i></div>
            <strong>${h.count} 只</strong>
            <span class="rd-chev">▾</span>
          </summary>
          <div class="rd-members">${stocks.map((r) => stock(r, "theme" + i, h.codes, h.day)).join("")}</div>
        </details>`;
      }).join("") ||
        empty(thr > 0 ? `没有单日涨停超过 ${thr} 只的${theme === "全部" ? "板块" : theme}，可调小筛选数量。` : "当前交易日暂无涨停板块数据。") +
        (thr > 0 ? '<button type="button" class="rd-link" data-threshold="0">重置为全部涨停板块</button>' : ""));
  }

  function showArchive() {
    lists.clear();
    const { days, source, method, threshold } = archive;
    const covered = days.filter((d) => d.rows.length);
    const stamp = covered.map((d) => d.fetched).filter(Boolean).sort().at(-1);
    const label = days.length === 1 && covered.length ? (days[0].provisional ? "盘中快照" : "日终数据") : `覆盖 ${covered.length}/${days.length} 日`;
    status.textContent = [label, stamp && stamp.slice(5, 16)].filter(Boolean).join(" · ");

    setSourceTip([
      `来源：${source || "公开涨停池数据"}`,
      method || "按交易日去重统计，多日累计板数不等于连板高度。",
      ...days.map((d) => `${d.day}：${d.rows.length} 只${d.error ? "（" + d.error + "）" : ""}`),
    ]);

    const sideTitle = Number(threshold || 0) > 0 ? `板块热度 · 涨停超过 ${threshold} 只` : "今日涨停板块排行";
    const contents = !covered.length
      ? empty("暂无可核验涨停数据，请切换交易日")
      : `<div class="pc-joint">
          <section class="rd-pane"><h3>连板梯队 · ${esc(ladderDay)}</h3>
            ${days.length > 1 ? tabs(days.map((d) => [d.day, d.day.slice(5)]), ladderDay, "ladder") : ""}
            ${boardRows(days.find((d) => d.day === ladderDay) || days[0])}
          </section>
          <section class="rd-pane"><h3>${esc(sideTitle)}</h3>${themes()}</section>
        </div>`;
    render(contents);
  }

  async function searchArchive(adjacent = "", height = "all") {
    const id = ++revision;
    const date = adjacent || start.value;
    const until = !adjacent ? end.value || date : date;
    const threshold = limit.value === "" ? "0" : limit.value;
    $("rdPrev").disabled = $("rdNext").disabled = true;
    delete status.dataset.error;
    status.textContent = "正在加载涨停与板块…";
    body.replaceChildren();
    try {
      const result = await apiGet("/api/radar/history?" + new URLSearchParams({ start: date, end: until, threshold }));
      if (id !== revision) return;
      archive = result;
      ladderDay = result.days.find((x) => x.rows.length)?.day || result.days[0]?.day;
      board = height;
      start.value = date || result.latest;
      if (adjacent) end.value = "";
      start.max = end.max = result.latest;
      $("rdPrev").disabled = !result.previous;
      $("rdNext").disabled = !result.following;
      showArchive();
    } catch (e) {
      if (id === revision) {
        status.dataset.error = "1";
        status.textContent = "加载失败 · " + e.message;
      }
    }
  }

  function setupTools() {
    const head = area.querySelector(".radar-head");
    const settingBtn = head.querySelector("[data-setting]");
    if (settingBtn) settingBtn.textContent = "定时设置";
    head.querySelector("#radarTitle").insertAdjacentHTML(
      "afterend",
      '<button type="button" id="rdSourceTip" class="rd-help-btn" title="查看数据来源与口径" aria-label="数据口径说明">?</button>'
    );
    head.insertAdjacentHTML("afterend", '<div id="rdSourcePopover" class="rd-popover" hidden></div>');
    const tipBtn = $("rdSourceTip");
    const pop = $("rdSourcePopover");
    tipBtn.onclick = () => {
      const show = pop.hidden;
      pop.hidden = !show;
      if (show) {
        pop.innerHTML = sourceTipText
          ? sourceTipText.split("\n").map((ln) => `<div class="rd-pop-line">${esc(ln)}</div>`).join("")
          : '<div class="rd-pop-line">数据加载后可查看来源与口径说明。</div>';
      }
    };

    $("radarLimitLabel").firstChild.textContent = "涨停数 > ";
    start.parentNode.firstChild.textContent = "";
    start.setAttribute("aria-label", "交易日");
    end.setAttribute("aria-label", "截至日期（留空查单日）");
    limit.setAttribute("aria-label", "单日涨停数严格大于");
    start.parentNode.insertAdjacentHTML("beforebegin", '<button type="button" aria-label="上个交易日" id="rdPrev">‹</button>');
    start.parentNode.insertAdjacentHTML("afterend", '<button type="button" aria-label="下个交易日" id="rdNext">›</button>');
    $("radarEndLabel").firstChild.textContent = "至";
    $("rdPrev").onclick = () => searchArchive(archive.previous);
    $("rdNext").onclick = () => searchArchive(archive.following);
    start.onchange = () => {
      if (!start.value) return;
      if (end.value < start.value) end.value = "";
      if (start.validity.valid) searchArchive();
    };
    end.onchange = () => {
      if (end.validity.valid && start.value) searchArchive();
    };
    limit.onchange = () => {
      if (limit.validity.valid) searchArchive();
    };
    $("archiveForm").onsubmit = (e) => {
      e.preventDefault();
      searchArchive();
    };
  }

  document.addEventListener("pilot-ready", () => {
    setupTools();
    bindSubtabGroup("marketTabs", "mtab", "mtab-", (key) => {
      revision++;
      lists.clear();
      body.replaceChildren();
      const pop = $("rdSourcePopover");
      if (pop) pop.hidden = true;
      area.hidden = key !== "boards";
      if (key === "policy" && typeof window.openPolicyTab === "function") {
        window.openPolicyTab();
      }
      if (key === "fundflow" && typeof window.openFundFlowTab === "function") {
        window.openFundFlowTab();
      }
      if (key === "lhb" && typeof window.openLhbTab === "function") {
        window.openLhbTab();
      }
      if (key === "hot" && typeof window.openHotCenterTab === "function") {
        window.openHotCenterTab();
      }
      if (key === "notices" && typeof window.openNoticesTab === "function") {
        window.openNoticesTab();
      }
      if (area.hidden) {
        window.dispatchEvent(new Event("resize"));
        return;
      }
      const button = document.querySelector('#marketTabs [data-mtab="boards"]');
      $("radarTitle").textContent = "涨停与板块";
      area.dataset.view = "boards";
      $("archiveForm").hidden = false;
      end.disabled = limit.disabled = false;
      $("radarLimitLabel").hidden = $("radarEndLabel").hidden = false;
      if (button?.dataset.theme) {
        theme = button.dataset.theme;
        delete button.dataset.theme;
      }
      searchArchive("", button?.dataset.height || "all");
      if (button) delete button.dataset.height;
    });

    area.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      const action = b.dataset;
      if (action.stock) {
        const list = lists.get(action.list);
        if (list && typeof window.openMarketStock === "function") {
          window.openMarketStock(action.stock, list.codes.slice(), list.day);
        } else {
          state.currentCode = action.stock;
          switchTab("chart");
        }
      } else if (action.ladder) {
        ladderDay = action.ladder;
        board = "all";
        showArchive();
      } else if (action.theme) {
        theme = action.theme;
        showArchive();
      } else if (action.height) {
        board = action.height;
        showArchive();
      } else if (action.threshold) {
        limit.value = action.threshold;
        searchArchive();
      }
    });
  });
})();
