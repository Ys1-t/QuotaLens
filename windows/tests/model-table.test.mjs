import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { default: ModelTable } = await runtime.load("src/pages/ModelTable.tsx");
const render = models => renderToStaticMarkup(createElement(ModelTable, { models }));
const text = html => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
const row = { model: "demo", requests: 1, input: 2_000_000, cached: 500_000, output: 50_000, cost: 3.7 };
const rate = { tier: "standard", long: false, fallback: false, requests: 1,
  inputRate: 2, cacheRate: 0.4, outputRate: 10, fresh: 3, cached: 0.2, output: 0.5 };
function priced(overrides = {}) {
  const t = { ...rate, ...overrides };
  const { fresh, cached, output } = t;
  return { ...row, cost: fresh + cached + output, charges: { fresh, cached, output,
    savings: (t.inputRate - t.cacheRate) / 2, tiers: [t] } };
}

test("combines account rows without counting cached input twice or changing source charges", () => {
  const data = [priced(), priced()];
  const copy = structuredClone(data);
  const markup = render(data);
  assert.deepEqual(data, copy);
  assert.equal((markup.match(/class="qlm-summary"/g) ?? []).length, 1);
  assert.match(text(markup), /demo 2 3M 1M 100K \$7\.40/);
  for (const n of ["3,000,000", "1,000,000", "100,000"]) assert.ok(markup.includes('title="' + n + ' Token"'));
  assert.match(text(markup), /非缓存输入 \$6\.00 缓存读取 \$0\.40 输出 \$1\.00 缓存节省预估 \$1\.60/);
  assert.match(text(markup), /Standard 2 \$2\.00 \$0\.40 \$10\.00 \$7\.40/);
  const id = markup.match(/aria-controls="([^"]+)"/)?.[1];
  assert.ok(id && markup.includes('id="' + id + '" hidden=""'));
  assert.match(markup, /<button type="button"[^>]*aria-expanded="false"/);
});

test("keeps rate changes, long context, fallback rates and negative savings separate", () => {
  const markup = text(render([priced(), priced({ cacheRate: 4, cached: 2 }),
    priced({ tier: "fast", long: true }), priced({ tier: "fast", fallback: true })]));
  assert.equal((markup.match(/Standard 1/g) ?? []).length, 2);
  assert.match(markup, /Fast 长上下文 1/);
  assert.match(markup, /Fast 回退价 1/);
  assert.match(text(render([priced({ cacheRate: 4, cached: 2 })])), /缓存节省预估 -\$1\.00/);
});

test("mixed pricing keeps known cost, missing prices and missing splits distinct", () => {
  const html = text(render([priced(), row, { ...row, requests: 3, cost: null }]));
  assert.match(html, /demo 5 4\.5M 1\.5M 150K \$7\.40 部分计价/);
  assert.match(html, /3 次请求的费用无法确认/);
  assert.match(html, /1 次请求仅有合计 \$3\.70/);
  assert.match(html, /Standard 1 \$2\.00 \$0\.40 \$10\.00 \$3\.70/);
  const unknown = text(render([{ ...row, cost: null }, { ...row, cost: NaN }]));
  assert.match(unknown, /100K — 2 次请求的费用无法确认/);
  assert.doesNotMatch(unknown, /\$|NaN|Standard/);
  assert.match(text(render([{ ...row, cost: 0 }])), /50K \$0\.00/);
});

test("a non-reconciling breakdown does not replace the estimate or fabricate rates", () => {
  const broken = priced();
  broken.charges.tiers[0].cached = 20;
  const html = text(render([broken]));
  assert.match(html, /1 次请求仅有合计 \$3\.70/);
  assert.doesNotMatch(html, /Standard|缓存节省预估/);
  assert.equal(text(render([])), "这段时间没有能归到此账号的请求。");
});
