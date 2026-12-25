/* 全模块「看什么 / 怎么看」指南条 + 「AI 一键解读」组件 */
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
        "点「核对计划」可直接算清按预算能不能买、止损放哪。",
      ],
      target: () => $("mtab-watch"),
      mode: "prepend",
    },
    boards: {
      title: "涨停连板",
      see: "连板高度梯队、封板时间、开板次数与主线板块",
      how: "早盘秒板+0开板最稳；开板多次说明分歧大，新手只看不追",
      tips: [
        "最高连板代表情绪高度：4 板以上留意接力风险。",
        "右侧「今日涨停板块排行」可一眼看出资金抱团方向。",
        "点任意股票的「看图 ›」直接进入个股红绿灯体检。",
      ],
      target: () => $("radarArea"),
      mode: "afterTools",
    },
    themes: {
      title: "行业概念",
      see: "哪些行业/概念涨停最集中、是否有持续性",
      how: "调整上方「涨停数 > N 只」筛选主线，点开看龙头股",
      tips: [
        "单日涨停家数越多说明资金越抱团，但也越容易第二天分化。",
        "优先盯住连续 2~3 天都在前排的板块，一日游题材谨慎追。",
      ],
      target: () => $("radarArea"),
      mode: "afterTools",
    },
    events: {
      title: "市场异动",
      see: "盘中最新板块聚集与个股连板封板节奏",
      how: "把它当成观察线索雷达，先点「看图体检」核验再决定",
      tips: [
        "「板块聚集」表示同一行业/概念已有 ≥3 只涨停。",
        "异动提示不是买入信号！涨得太急切忌追高接盘。",
      ],
      target: () => $("radarArea"),
      mode: "afterTools",
    },
    recommend: {
      title: "策略选股",
      see: "按预算过滤后的候选池、四维评分与 45 条提示词库",
      how: "先选风险偏好（稳健/正常/激进），再看得分与反对理由",
      tips: [
        "预算不足 1 手的高价股已自动淘汰，不用担心看得到买不起。",
        "「提示词与定时」可单条预览并执行你本机的 45 条投研提示词。",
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
    if (modKey === "boards" || modKey === "themes" || modKey === "events") {
      return pickText($("radarBody"), 2800);
    }
    if (modKey === "chart") {
      const a = state.currentAnalysis || {};
      const dec = a.decision || {};
      const parts = [
        `标的：${a.name || ""} (${a.code || state.currentCode})`,
        `现价：${dec.last_price ?? "--"}，结论：${dec.badge || dec.action || "--"}`,
        `标题：${dec.headline || ""}`,
        `摘要：${dec.summary || ""}`,
        `周期：${a.period || "1d"}`,
      ];
      return parts.join("\n") + "\n" + pickText($("simpleGatesList"), 900);
    }
    const cfg = MODULES[modKey];
    return pickText(cfg?.target?.(), 2600);
  }

  function formatAiText(raw) {
    return esc(raw || "")
      .replace(/【([^】]+)】/g, '<strong class="coach-h">【$1】</strong>')
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\n/g, "<br>");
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
      <div class="coach-ai-card" hidden></div>
    `;

    const tipsEl = bar.querySelector(".coach-tips");
    const aiCard = bar.querySelector(".coach-ai-card");
    const aiBtn = bar.querySelector(".coach-ai-btn");

    bar.querySelector(".coach-help-btn").onclick = () => {
      tipsEl.hidden = !tipsEl.hidden;
    };

    const runAi = async () => {
      aiBtn.disabled = true;
      aiBtn.textContent = "⏳ 解读中…";
      aiCard.hidden = false;
      aiCard.innerHTML = `<div class="coach-ai-loading">正在用 AI 教练解读「${esc(meta.title)}」当前数据，请稍候…</div>`;
      try {
        const modelSel = $("quickModelPick");
        const modelId = modelSel?.value || null;
        const context = collectContext(bar.dataset.coachModule);
        const res = await apiPost("/api/ai/module-analyze", {
          module: bar.dataset.coachModule,
          context,
          model_id: modelId,
        });
        if (!res.ok) {
          aiCard.innerHTML = `<div class="coach-ai-err">
            <span>⚠️ ${esc(res.error || "AI 解读失败")}</span>
            ${res.need_config ? '<button type="button" class="coach-cfg-btn" data-open-llm="1">去配置 AI 模型</button>' : ""}
          </div>`;
          aiCard.querySelector("[data-open-llm]")?.addEventListener("click", () => {
            if (typeof openConfigCenter === "function") openConfigCenter("llm");
          });
          return;
        }
        aiCard.innerHTML = `
          <div class="coach-ai-head">
            <strong>🤖 AI 教练解读 · ${esc(res.title || meta.title)}</strong>
            <div class="coach-ai-actions">
              <span class="coach-model-badge">${esc(res.model_alias || res.model || "已配模型")}</span>
              <button type="button" class="coach-mini-btn" data-coach-rerun="1">↻ 重新解读</button>
              <button type="button" class="coach-mini-btn" data-coach-close="1">收起</button>
            </div>
          </div>
          <div class="coach-ai-body">${formatAiText(res.content)}</div>
        `;
        aiCard.querySelector("[data-coach-rerun]")?.addEventListener("click", runAi);
        aiCard.querySelector("[data-coach-close]")?.addEventListener("click", () => { aiCard.hidden = true; });
      } catch (err) {
        aiCard.innerHTML = `<div class="coach-ai-err">⚠️ 请求失败：${esc(err.message)}</div>`;
      } finally {
        aiBtn.disabled = false;
        aiBtn.textContent = "🤖 AI 一键解读";
      }
    };

    aiBtn.onclick = runAi;
    return bar;
  }

  function updateRadarBar(viewKey) {
    const key = MODULES[viewKey] ? viewKey : "boards";
    const meta = MODULES[key];
    const bar = $("radarArea")?.querySelector(".coach-bar");
    if (!bar) return;
    bar.dataset.coachModule = key;
    const tags = bar.querySelectorAll(".coach-txt");
    if (tags[0]) tags[0].textContent = meta.see;
    if (tags[1]) tags[1].textContent = meta.how;
    const tipsEl = bar.querySelector(".coach-tips");
    if (tipsEl) {
      tipsEl.innerHTML = meta.tips.map((t) => `<div class="coach-tip-item">• ${esc(t)}</div>`).join("");
      tipsEl.hidden = true;
    }
    const aiCard = bar.querySelector(".coach-ai-card");
    if (aiCard) aiCard.hidden = true;
  }

  function mountAll() {
    for (const [key, meta] of Object.entries(MODULES)) {
      if (key === "themes" || key === "events") continue; // 共用 #radarArea 内动态切换的 coach-bar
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
    window.addEventListener("radar-view-change", (e) => {
      updateRadarBar(e.detail?.view || "boards");
    });
  }

  document.addEventListener("pilot-ready", mountAll);
})();
