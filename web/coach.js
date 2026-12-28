/* 全模块「看什么 / 怎么看」指南条 + 居中弹窗版「AI 一键解读」组件 */
(() => {
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(s) : String(s ?? ""));

  const MODULES = {
    overview: {
      title: "行情总览",
      see: "四大指数强弱、涨停家数与今日最热概念",
      how: "先定大盘温度，指数全绿且涨停少时管住手不追高",
      tips: [
        "指数曲线在昨收虚线上方偏强，下方偏弱。",
        "「涨停 > N 只」可自由调整阈值，看清谁是真主线。",
        "连板梯队断层（例如最高只有 2 板）说明短线情绪冷，宜多看少动。",
      ],
      target: () => $("mtab-overview"),
      mode: "prepend",
    },
    watch: {
      title: "我的自选",
      see: "自选股涨跌分化与 K 线均线位置",
      how: "优先看站稳 20 日线且温和放量的标的，破线及时降关注",
      tips: [
        "点击左侧任意自选，右侧自动切换 K 线并显示 MA5/20/60。",
        "可用「分组」和搜索快速归类，别把杂毛股塞满列表。",
        "点「个股分析」可进入红绿灯三关体检。",
      ],
      target: () => $("mtab-watch"),
      mode: "prepend",
    },
    boards: {
      title: "涨停与板块",
      see: "连板高度梯队、封板质量与今日涨停板块排行",
      how: "早盘秒板+0开板最稳；开板多次说明分歧大，新手只看不追",
      tips: [
        "最高连板代表情绪高度：4 板以上留意接力风险。",
        "右侧「今日涨停板块排行」可一眼看出资金抱团方向，支持自由调整「涨停数 > N 只」。",
        "点任意股票的「看图 ›」直接进入个股红绿灯体检。",
      ],
      target: () => $("radarArea"),
      mode: "afterTools",
    },
    fundflow: {
      title: "资金流向",
      see: "行业板块与概念题材同屏主力净流入 / 净流出对比与成分股资金",
      how: "红流入、绿流出独立标尺不挤压；找行业与概念共振流入的方向，别追大涨、别接飞刀",
      tips: [
        "概念栏默认过滤掉「融资融券 / MSCI / 深股通」等宽基统计噪音，点按钮可切回原始榜单。",
        "点击任意行业或概念，弹出日内资金曲线与成分股资金排行，点「看图体检 ›」直达个股分析。",
        "盘中多次刷新会自动在本地 SQLite 累积日内资金曲线。",
      ],
      target: () => $("mtab-fundflow"),
      mode: "prepend",
    },
    lhb: {
      title: "龙虎榜",
      see: "每日异常波动上榜股、主力净买/净卖额与买五卖五席位身份",
      how: "重点看机构与北向净买方向；买榜拉萨席位扎堆或大额净卖出时小白坚决不碰",
      tips: [
        "龙虎榜一般在交易日 17:00 后披露，盘中会自动展示上一交易日榜单。",
        "点击任意股票弹出买五/卖五席位明细，系统会自动标出机构、北向、拉萨散户与 30+ 知名游资。",
        "弹窗内可点「AI 拆解席位」排雷，也可点「看图体检 ›」核对三关红绿灯。",
      ],
      target: () => $("mtab-lhb"),
      mode: "prepend",
    },
    hot: {
      title: "当前热门",
      see: "沪深热股（实时价）、每日炒作题材、股吧热议、重大事件时间轴与财经日历",
      how: "热度高只代表关注度高，绝不等于能买；先看催化持续性，再点「看图体检 ›」核对红绿灯",
      tips: [
        "Top 3 高人气股往往波动剧烈，小白优先借「每日炒作题材」找方向、用 ETF 降风险。",
        "重大事件时间轴和财经日历适合提前做功课，避免在重要数据公布前重仓。",
      ],
      target: () => $("mtab-hot"),
      mode: "prepend",
    },
    notices: {
      title: "公司公告",
      see: "全市场或自选股最新官方公告，已自动标出「偏利好」与「排雷警示」",
      how: "优先看自选股公告！遇到减持、预亏、立案、问询函立刻警惕，常规决议不必过度解读",
      tips: [
        "切到「仅看我的自选」可一键巡检你关注或持仓股票有没有突然爆雷。",
        "点任意公告右侧「AI 拆解」用大白话判断公告真实分量。",
      ],
      target: () => $("mtab-notices"),
      mode: "prepend",
    },
    policy: {
      title: "政策情报台",
      see: "重点部委直采政策、关联 A 股板块、代表 ETF 与 AI 拆解",
      how: "默认聚焦金融/产业重点部委；切「仅看A股相关」或点热门板块可快速过滤",
      tips: [
        "点政策卡片上的「ETF 代码 ›」直接进入个股分析做三关红绿灯体检。",
        "点任意政策右侧「AI 拆解」，弹出居中窗口拆解真利好与防追高纪律。",
        "右上角「82个部委」可随时切换任意部委官网，或增删顶部快捷胶囊。",
      ],
      target: () => $("mtab-policy"),
      mode: "prepend",
    },
    recommend: {
      title: "策略选股",
      see: "按预算过滤后的候选池、四维评分与 45 条提示词库",
      how: "先选风险偏好（稳健/正常/激进），再看得分与反对理由",
      tips: [
        "预算不足 1 手的高价股已自动淘汰，不用担心看得到买不起。",
        "「AI 选股」汇集 45 条预装投研提示词并支持自定义，可全市场选股或指定个股深度分析。",
        "即使高分标的，也要核对「反对理由」和止损空间。",
      ],
      target: () => $("tab-recommend"),
      mode: "prepend",
    },
    chart: {
      title: "个股分析",
      see: "K 线趋势、MA20 生命线、三关红绿灯与缠论结构",
      how: "第 1 关站稳 + 第 2 关不追高 + 第 3 关有买点才考虑轻仓",
      tips: [
        "红灯禁买和走弱警示直接跳过，宁可错过也不冒险。",
        "看清下方硬止损价格，算一下最多亏多少钱能否接受。",
      ],
      target: () => $("tab-chart"),
      mode: "prepend",
    },
    plan: {
      title: "交易计划",
      see: "今日可买额度、仓位分配、费用估算与券商参考卡",
      how: "严格按预算和止损执行；复制参数后在券商 App 手工核对",
      tips: [
        "大盘偏弱时系统会自动压缩新增仓位上限，保本金优先。",
        "已有亏损持仓严禁补仓摊平，先管好止损线。",
      ],
      target: () => $("tab-plan"),
      mode: "prepend",
    },
    holdings: {
      title: "持仓提醒",
      see: "持仓成本、净盈亏、隔日可卖股数与教练建议",
      how: "浮盈注意抬高保本线锁利，跌破硬止损无条件离场",
      tips: [
        "A 股与大部分股票 ETF 实行 T+1，当天买入隔日才可卖。",
        "模拟盘用来零成本练纪律，确认方法有效再小仓实盘。",
      ],
      target: () => $("tab-holdings"),
      mode: "prepend",
    },
    review: {
      title: "交易复盘",
      see: "四大指数走势、市场温度计、AI 精选台账与回测验证",
      how: "每天花 3 分钟复盘：看强弱、核对错、定明日计划",
      tips: [
        "如广度接口暂不可用，页面会诚实提示，绝不误判为冰点抄底。",
        "定期查看「成交与推荐台账」，用真实数据检验哪些策略靠谱。",
      ],
      target: () => $("tab-review"),
      mode: "prepend",
    },
  };

  function collectContext(modKey) {
    const pickText = (el, maxLen = 2800) => {
      if (!el) return "";
      const txt = (el.innerText || "").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
      return txt.length > maxLen ? txt.slice(0, maxLen) : txt;
    };
    if (modKey === "boards") {
      return pickText($("radarBody"), 2800);
    }
    if (modKey === "fundflow") {
      const panels = Array.from(document.querySelectorAll("#fundflowRoot .fl-panel"));
      const lines = panels.map((p) => {
        const title = p.querySelector("h3")?.textContent?.trim() || "";
        const blocks = Array.from(p.querySelectorAll(".fl-block")).map((b) => {
          const head = b.querySelector(".fl-block-head")?.textContent?.replace(/\s+/g, " ").trim() || "";
          const rows = Array.from(b.querySelectorAll(".fl-row")).slice(0, 8).map((r) => {
            const nm = r.querySelector(".fl-name")?.textContent?.trim() || "";
            const chg = r.querySelector(".fl-chg")?.textContent?.trim() || "";
            const val = r.querySelector(".fl-val")?.textContent?.trim() || "";
            return `${nm}(${chg},${val})`;
          });
          return `${head}: ${rows.join(" / ")}`;
        });
        return `【${title}】\n${blocks.join("\n")}`;
      });
      const src = document.querySelector("#fundflowRoot .fl-src-pill")?.textContent?.trim() || "";
      return `${src}\n${lines.join("\n\n")}`;
    }
    if (modKey === "lhb") {
      const head = document.querySelector("#lhbRoot .lhb-title-zone")?.textContent?.replace(/\s+/g, " ").trim() || "";
      const cards = Array.from(document.querySelectorAll("#lhbRoot .lhb-card"));
      const top = cards.slice(0, 12).map((c) => {
        const nm = c.querySelector(".lhb-stock-name")?.textContent?.trim() || "";
        const cd = c.querySelector(".lhb-stock-code")?.textContent?.trim() || "";
        const chg = c.querySelector(".lhb-chg")?.textContent?.trim() || "";
        const net = c.querySelector(".lhb-net-val")?.textContent?.trim() || "";
        const inst = c.querySelector(".lhb-inst-badge")?.textContent?.trim() || "";
        const rsn = c.querySelector(".lhb-reason")?.textContent?.trim() || "";
        return `${nm}(${cd}) ${chg} 净${net} ${rsn}${inst ? ` [${inst}]` : ""}`;
      });
      return `${head}\n${top.join("\n")}`;
    }
    if (modKey === "hot") {
      return pickText($("hotCenterRoot"), 2600);
    }
    if (modKey === "notices") {
      return pickText($("noticesRoot"), 2600);
    }
    if (modKey === "policy") {
      const head = document.querySelector("#policyRoot .pol-head-summary");
      const cards = Array.from(document.querySelectorAll("#policyRoot .pol-card")).slice(0, 22);
      const lines = cards.map((r) => {
        const dt = r.dataset.date || "";
        const src = r.querySelector(".pol-badge-dept")?.textContent?.trim() || "";
        const title = r.querySelector(".pol-card-title")?.textContent?.trim() || "";
        const secs = Array.from(r.querySelectorAll(".pol-sector-chip")).map((x) => x.textContent.trim()).join("/");
        return `[${dt}] [${src}] ${title}${secs ? `（关联：${secs}）` : ""}`;
      });
      return `${head ? head.textContent.replace(/\s+/g, " ").trim() : "政策情报台"}\n` + lines.join("\n");
    }
    if (modKey === "chart") {
      const a = state.currentAnalysis || {};
      const dec = a.decision || {};
      const ks = a.kline_studio || {};
      const cs = ks.current_state || {};
      const con = ks.consensus || {};
      const indLine = (con.items || []).map((x) => `${x.name}:${x.value_text}(${x.state})`).join(" / ");
      const stMarkers = (ks.state_markers || []).slice(-5).map((m) => `${m.time} ${m.label}`).join("；");
      const parts = [
        `标的：${a.name || ""} (${a.code || state.currentCode})`,
        `现价：${dec.last_price ?? "--"}，结论：${dec.badge || dec.action || "--"}`,
        `当前K线状态：${cs.label || "--"} — ${cs.reason || ""}`,
        `8指标多空共振：${con.verdict || "--"}（多${con.bull ?? 0}/中${con.neutral ?? 0}/空${con.bear ?? 0}）`,
        indLine ? `各指标明细：${indLine}` : "",
        stMarkers ? `近期买卖/状态标：${stMarkers}` : "",
        `标题：${dec.headline || ""}`,
        `摘要：${dec.summary || ""}`,
        `周期：${a.period || "1d"}`,
      ].filter(Boolean);
      return parts.join("\n") + "\n" + pickText($("simpleGatesList"), 900);
    }
    const cfg = MODULES[modKey];
    return pickText(cfg?.target?.(), 2600);
  }

  // 干净渲染 Markdown（彻底剥离原始 ## / ### / - / | 符号，支持表格/引用/代码块/有序与无序列表）
  function inlineFmt(str) {
    return esc(str)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*\w])\*([^\s*](?:[^*]*[^\s*])?)\*(?!\*)/g, "$1<em>$2</em>");
  }

  function _splitTableCells(row) {
    let s = String(row || "").trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((c) => c.trim());
  }

  function _isTableSep(row) {
    const s = String(row || "").trim();
    if (!s.includes("|") || !s.includes("-")) return false;
    const cols = _splitTableCells(s);
    if (!cols.length) return false;
    return cols.every((c) => /^:?-{2,}:?$/.test(c));
  }

  function _isTableRow(row) {
    const s = String(row || "").trim();
    return Boolean(s) && s.includes("|");
  }

  function formatAiMarkdown(raw) {
    const lines = String(raw || "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let listTag = "";
    const closeList = () => {
      if (listTag) {
        out.push(`</${listTag}>`);
        listTag = "";
      }
    };
    const openList = (tag, cls) => {
      if (listTag !== tag) {
        closeList();
        out.push(`<${tag} class="${cls}">`);
        listTag = tag;
      }
    };

    for (let i = 0; i < lines.length; i++) {
      const rawLine = lines[i];
      const line = rawLine.trim();

      if (/^```/.test(line)) {
        closeList();
        const codeLines = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i].trim())) {
          codeLines.push(lines[i]);
          i++;
        }
        out.push(`<pre class="coach-code"><code>${esc(codeLines.join("\n"))}</code></pre>`);
        continue;
      }

      if (!line) {
        closeList();
        continue;
      }

      if (_isTableRow(line) && i + 1 < lines.length && _isTableSep(lines[i + 1])) {
        closeList();
        const headers = _splitTableCells(line);
        const ths = headers.map((c) => `<th>${inlineFmt(c)}</th>`).join("");
        i += 2;
        const trs = [];
        while (i < lines.length && _isTableRow(lines[i])) {
          const cols = _splitTableCells(lines[i]);
          const tds = headers
            .map((_, idx) => `<td>${inlineFmt(cols[idx] ?? "")}</td>`)
            .join("");
          trs.push(`<tr>${tds}</tr>`);
          i++;
        }
        i--;
        out.push(
          `<div class="coach-table-wrap"><table class="coach-table"><thead><tr>${ths}</tr></thead><tbody>${trs.join("")}</tbody></table></div>`,
        );
        continue;
      }

      if (/^(?:---+|===+|\*\*\*+)$/.test(line)) {
        closeList();
        out.push("<hr>");
        continue;
      }

      if (line.startsWith(">")) {
        closeList();
        const bq = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          bq.push(inlineFmt(lines[i].trim().replace(/^>\s?/, "")));
          i++;
        }
        i--;
        out.push(`<blockquote class="coach-bq">${bq.join("<br>")}</blockquote>`);
        continue;
      }

      if (/^#{1,4}\s+/.test(line)) {
        closeList();
        const heading = line.replace(/^#{1,4}\s+/, "").trim();
        out.push(`<h4 class="coach-section-h">${inlineFmt(heading)}</h4>`);
        continue;
      }

      if (/^\d+[.、]\s*【[^】]+】/.test(line)) {
        closeList();
        out.push(`<h4 class="coach-section-h">${inlineFmt(line)}</h4>`);
        continue;
      }

      if (/^[-*•]\s+/.test(line)) {
        openList("ul", "coach-list");
        out.push(`<li>${inlineFmt(line.replace(/^[-*•]\s+/, ""))}</li>`);
        continue;
      }

      const olMatch = line.match(/^\d+[.)、]\s+(.*)$/);
      if (olMatch) {
        openList("ol", "coach-ol");
        out.push(`<li>${inlineFmt(olMatch[1])}</li>`);
        continue;
      }

      closeList();
      out.push(`<p class="coach-para">${inlineFmt(line)}</p>`);
    }
    closeList();
    return out.join("");
  }
  window.formatAiMarkdown = formatAiMarkdown;

  // 单例居中弹窗
  let activeModuleKey = "";
  let activeCustomContext = null;
  let activeCustomTitle = "";
  let modalEl = null;

  function ensureModal() {
    if (modalEl) return modalEl;
    modalEl = document.createElement("div");
    modalEl.id = "coachAiModal";
    modalEl.className = "coach-modal hidden";
    modalEl.setAttribute("role", "dialog");
    modalEl.setAttribute("aria-modal", "true");
    modalEl.setAttribute("aria-labelledby", "coachModalTitle");
    modalEl.innerHTML = `
      <div class="coach-modal-backdrop" data-coach-close="1"></div>
      <div class="coach-modal-dialog">
        <div class="coach-modal-head">
          <div class="coach-modal-title-wrap">
            <h3 id="coachModalTitle">🤖 AI 教练解读</h3>
            <span id="coachModalModel" class="coach-model-badge hidden"></span>
          </div>
          <div class="coach-ai-actions">
            <button type="button" id="coachModalRerun" class="coach-mini-btn">↻ 重新解读</button>
            <button type="button" id="coachModalClose" class="coach-mini-btn coach-close-btn" data-coach-close="1">关闭 ✕</button>
          </div>
        </div>
        <div id="coachModalBody" class="coach-modal-body"></div>
      </div>
    `;
    document.body.appendChild(modalEl);
    modalEl.addEventListener("click", (e) => {
      if (e.target.closest("[data-coach-close]")) closeModal();
    });
    modalEl.querySelector("#coachModalRerun").onclick = () => {
      if (activeModuleKey) runAiModal(activeModuleKey, activeCustomContext, activeCustomTitle);
    };
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && modalEl && !modalEl.classList.contains("hidden")) {
        closeModal();
      }
    });
    return modalEl;
  }

  function closeModal() {
    if (modalEl) modalEl.classList.add("hidden");
  }

  async function runAiModal(modKey, customContext = null, customTitle = "") {
    const meta = MODULES[modKey];
    if (!meta) return;
    activeModuleKey = modKey;
    activeCustomContext = customContext;
    activeCustomTitle = customTitle;
    const modal = ensureModal();
    const titleEl = modal.querySelector("#coachModalTitle");
    const badgeEl = modal.querySelector("#coachModalModel");
    const bodyEl = modal.querySelector("#coachModalBody");
    const rerunBtn = modal.querySelector("#coachModalRerun");

    const displayTitle = customTitle || meta.title;
    titleEl.textContent = `🤖 AI 教练解读 · ${displayTitle}`;
    badgeEl.classList.add("hidden");
    rerunBtn.disabled = true;
    bodyEl.innerHTML = `<div class="coach-ai-loading">正在解读「${esc(displayTitle)}」当前数据，请稍候…</div>`;
    modal.classList.remove("hidden");

    try {
      const modelId = $("quickModelPick")?.value || null;
      const context = customContext != null ? String(customContext) : collectContext(modKey);
      const res = await apiPost("/api/ai/module-analyze", {
        module: modKey,
        context,
        model_id: modelId,
      });
      if (!res.ok) {
        bodyEl.innerHTML = `<div class="coach-ai-err">
          <span>⚠️ ${esc(res.error || "AI 解读失败")}</span>
          ${res.need_config ? '<button type="button" class="coach-cfg-btn" id="coachGoLlm">去配置 AI 模型</button>' : ""}
        </div>`;
        bodyEl.querySelector("#coachGoLlm")?.addEventListener("click", () => {
          closeModal();
          if (typeof openConfigCenter === "function") openConfigCenter("llm");
        });
        return;
      }
      badgeEl.textContent = res.model_alias || res.model || "已配模型";
      badgeEl.classList.remove("hidden");
      const promptBanner = res.prompt_title
        ? `<div class="coach-prompt-meta" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 0 10px;padding:7px 11px;border-radius:9px;background:#f5f3ff;border:1px solid #e2dcf9;font-size:12px;color:#4629b8;">
            <span><b>📋 专属提示词：</b>${esc(res.prompt_title)}</span>
          </div>`
          + (res.prompt_system ? `<details style="margin:0 0 10px;padding:7px 10px;border:1px solid #e6e4f4;border-radius:8px;background:#faf9ff;font-size:12px;"><summary style="cursor:pointer;color:#5334d7;font-weight:600;">查看本次专属提示词</summary><pre style="white-space:pre-wrap;margin:6px 0 0;font-family:inherit;line-height:1.65;color:#454766;">${esc(res.prompt_system)}</pre></details>` : "")
        : "";
      bodyEl.innerHTML = promptBanner + formatAiMarkdown(res.content);
    } catch (err) {
      bodyEl.innerHTML = `<div class="coach-ai-err">⚠️ 请求失败：${esc(err.message)}</div>`;
    } finally {
      rerunBtn.disabled = false;
    }
  }

  function buildBar(modKey) {
    const meta = MODULES[modKey];
    const bar = document.createElement("div");
    bar.className = "coach-bar";
    bar.dataset.coachModule = modKey;
    bar.innerHTML = `
      <div class="coach-main">
        <div class="coach-info">
          <span class="coach-tag">看什么</span><span class="coach-txt">${esc(meta.see)}</span>
          <span class="coach-sep">｜</span>
          <span class="coach-tag how">怎么看</span><span class="coach-txt">${esc(meta.how)}</span>
          <button type="button" class="coach-help-btn" title="展开新手说明" aria-label="展开说明">?</button>
        </div>
        <button type="button" class="coach-ai-btn">🤖 AI 一键解读</button>
      </div>
      <div class="coach-tips" hidden>
        ${meta.tips.map((t) => `<div class="coach-tip-item">• ${esc(t)}</div>`).join("")}
      </div>
    `;
    const tipsEl = bar.querySelector(".coach-tips");
    bar.querySelector(".coach-help-btn").onclick = () => {
      tipsEl.hidden = !tipsEl.hidden;
    };
    bar.querySelector(".coach-ai-btn").onclick = () => runAiModal(modKey, null, "");
    return bar;
  }

  window.openCoachAiModal = (modKey, customContext = null, customTitle = "") => {
    runAiModal(modKey, customContext, customTitle);
  };

  function mountAll() {
    ensureModal();
    for (const [key, meta] of Object.entries(MODULES)) {
      const host = meta.target();
      if (!host || host.querySelector(":scope > .coach-bar")) continue;
      const bar = buildBar(key);
      if (meta.mode === "afterTools") {
        const tools = host.querySelector(".radar-tools");
        if (tools) tools.insertAdjacentElement("afterend", bar);
        else host.prepend(bar);
      } else {
        host.prepend(bar);
      }
    }
  }

  document.addEventListener("pilot-ready", mountAll);
})();
