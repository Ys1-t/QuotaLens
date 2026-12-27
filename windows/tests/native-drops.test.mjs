import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
window.location = { search: "" };
after(() => runtime.close());
const { ChangesSection } = await runtime.load("src/pages/quotaHistory/curveSections.tsx");
const { projectQuotaHistory } = await runtime.load("src/pages/quotaHistory/projection.ts");
const { reset } = await runtime.load("src/lib/fmt.ts");
const start = 1_800_000_000;
const point = (minutes, values) => ({
  timestamp: start + 60 * minutes,
  claudeActivity: [], codexActivity: [], ...values,
});
function render(tool, samples) {
  const projection = projectQuotaHistory(samples, tool);
  return renderToStaticMarkup(createElement(ChangesSection, { projection, tool }));
}

test("flat, rising and absent values do not reserve a section", () => {
  assert.equal(render("Codex", []), "");
  assert.equal(render("Codex", [85, 85, 92].map((n, i) => point(i, { codexWeekRemaining: n }))), "");
});

test("collapsed summary reports only one window even if the same minute saw multiple drops", () => {
  const html = render("Claude Code", [
    point(0, { claudeFiveHourRemaining: 85, claudeWeekRemaining: 95 }),
    point(4, { claudeWeekRemaining: 95 }),
    point(7, { claudeFiveHourRemaining: 81, claudeWeekRemaining: 93.75,
      claudeActivity: [{ model: "Fable", tokenDelta: 35 }, { model: "Sonnet", tokenDelta: 27 }] }),
  ]);
  assert.match(html, /^<details class="native-drops"><summary>/);
  const summary = html.split("</summary>")[0];
  assert.match(summary, /最近 2 条下降记录/);
  assert.ok(summary.includes(reset(start + 420)));
  assert.match(summary, /5 小时.*−4 个百分点/);
  assert.doesNotMatch(summary, /周 · 全部|1\.25|Fable|分钟/);
  const rows = html.match(/<li>.*?<\/li>/g);
  assert.equal(rows.length, 2);
  assert.match(rows[0], /5 小时.*−4 个百分点.*间隔 7 分钟/);
  assert.match(rows[1], /周 · 全部.*−1\.25 个百分点.*间隔 3 分钟/);
  for (const row of rows) assert.match(row, /同分钟活动 Fable · Sonnet/);
  assert.doesNotMatch(html, /5\.25|4\.0|%/);
});

test("latest eight only, in descending order, with small fractional points preserved", () => {
  const html = render("Codex", Array.from({ length: 11 }, (_, i) => point(i, {
    codexWeekRemaining: 100 - i * 0.06,
  })));
  const rows = html.match(/<li>.*?<\/li>/g);
  assert.match(html, /最近 8 条下降记录/);
  assert.equal(rows.length, 8);
  for (const [i, row] of rows.entries()) {
    assert.ok(row.includes(reset(start + (10 - i) * 60)));
    assert.match(row, /−0\.06 个百分点/);
  }
  assert.doesNotMatch(html, /同分钟活动/);
});
