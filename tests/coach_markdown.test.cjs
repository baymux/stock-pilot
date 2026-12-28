const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadFormatAiMarkdown() {
  const code = fs.readFileSync(path.join(__dirname, "../web/coach.js"), "utf8");
  const windowObj = {};
  const ctx = {
    window: windowObj,
    document: {
      addEventListener() {},
      getElementById() { return null; },
      createElement() { return {}; },
    },
    escapeHtml(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    },
    $: () => null,
    console,
  };
  vm.runInNewContext(code, ctx, { filename: "coach.js" });
  return windowObj.formatAiMarkdown;
}

test("formatAiMarkdown renders markdown table, bold, and header cleanly", () => {
  const fmt = loadFormatAiMarkdown();
  const sample = [
    "## 二、两类资产的底层逻辑对比",
    "",
    "| 维度 | 高研发成长股 | 高股息银行股 |",
    "|---|---|---|",
    "| 收益来源 | 未来现金流兑现 | **股息现金流** |",
    "| 纪律要求 | 严格止损 | 基本面止损 |",
  ].join("\n");
  const html = fmt(sample);
  assert.match(html, /<h4 class="coach-section-h">二、两类资产的底层逻辑对比<\/h4>/);
  assert.match(html, /<div class="coach-table-wrap"><table class="coach-table">/);
  assert.match(html, /<th>维度<\/th><th>高研发成长股<\/th><th>高股息银行股<\/th>/);
  assert.match(html, /<td><strong>股息现金流<\/strong><\/td>/);
  assert.doesNotMatch(html, /\|---\|/);
});

test("formatAiMarkdown renders ordered list, unordered list, blockquote, and code block", () => {
  const fmt = loadFormatAiMarkdown();
  const sample = [
    "> 提示：**冷而不崩**阶段轻仓防守",
    "",
    "1. 第一条",
    "2. 第二条",
    "",
    "- 无序 A",
    "- 无序 B",
    "",
    "```python",
    "if x < 1: print('ok')",
    "```",
  ].join("\n");
  const html = fmt(sample);
  assert.match(html, /<blockquote class="coach-bq">提示：<strong>冷而不崩<\/strong>阶段轻仓防守<\/blockquote>/);
  assert.match(html, /<ol class="coach-ol"><li>第一条<\/li><li>第二条<\/li><\/ol>/);
  assert.match(html, /<ul class="coach-list"><li>无序 A<\/li><li>无序 B<\/li><\/ul>/);
  assert.match(html, /<pre class="coach-code"><code>if x &lt; 1: print\(&#39;ok&#39;\)<\/code><\/pre>/);
});

test("formatAiMarkdown escapes script tags and supports inline code and italic", () => {
  const fmt = loadFormatAiMarkdown();
  const html = fmt("测试 <script>alert(1)</script> 和 `PS/G` 以及 *低位防守*");
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /<code>PS\/G<\/code>/);
  assert.match(html, /<em>低位防守<\/em>/);
});
