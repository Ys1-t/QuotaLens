import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { balanceTrend } = await runtime.load("src/lib/balanceTrend.ts");
const { default: BalanceTrend } = await runtime.load("src/ui/BalanceTrend.tsx");
const { reset } = await runtime.load("src/lib/fmt.ts");
after(() => runtime.close());
const now = 1735700400;
const day = 86400;
const pool = (history, extra = {}) => ({
  key: "weekly", label: "周额度", observedAt: now, resetAt: now + 120, remaining: 52,
  history, trace: [[now - 10, 99], [now, 52]], ...extra,
});
const render = (pool, compact = false) =>
  renderToStaticMarkup(createElement(BalanceTrend, { pool, compact }));

test("no invented samples from trace, current balance, invalid values or future times", () => {
  for (const history of [null, [], [[now, 5]], [[now, 5], [now, 0]],
    [[now - 5, null], [now - 4, NaN], [now - 2, 101], [now - 1, -1], [now, 0]]]) {
    assert.equal(render(pool(history), true), "");
  }
  assert.equal(balanceTrend(pool([[now - 2, 2], [now, 1]], { observedAt: now - 1 }), now), null);
  assert.equal(balanceTrend(pool([[now, 2], [now + 1, 0]], { observedAt: null }), now), null);
});

test("time spacing is proportional, samples are ordered, duplicate timestamps keep the last value and zero survives", () => {
  const history = Object.freeze([[now - 90, 83], [now - 100, 100], [now, 3], [now, 0]]);
  const graph = balanceTrend(pool(history), now);
  assert.deepEqual(graph.first, [now - 100, 100]);
  assert.deepEqual(graph.last, [now, 0]);
  assert.equal(graph.line, "M0,0L100,17L1000,100");
  assert.equal(graph.area, graph.line + "V100H0Z");
  const html = render(pool(history), true);
  assert.match(html, /剩余额度变化/);
  assert.ok(html.includes(reset(now - 100)) && html.includes(reset(now)));
  assert.match(html, /<strong>0%<\/strong>/);
  assert.doesNotMatch(html, /52%|99%|<button|tabindex|NaN|Infinity/i);
});

test("upswings, explicit breaks, skipped reset timestamps and invalid intervals split stroke and fill together", () => {
  const history = [[now - 100, 90], [now - 90, 89], [now - 80, 90], [now - 70, 86],
    [now - 50, 85], [now - 40, 84], [now - 35, null], [now - 30, 80], [now - 20, 75],
    [now - 10, 72], [now, 65]];
  const traceBreaks = Object.freeze([now - 10, now - 61]);
  const graph = balanceTrend(pool(history, { traceBreaks }), now);
  assert.equal(graph.line, "M0,10L100,11M200,10L300,14M500,15L600,16M700,20L800,25M900,28L1000,35");
  assert.equal(graph.area.match(/Z/g).length, 5);
  assert.doesNotMatch(graph.line, /[CSQT]/);
});

test("reset transitions and a full window without samples break the line even when values fall", () => {
  const duration = 5 * 3600;
  const history = [[now - 100, 85], [now - 80, 70], [now - 70, 40], [now, 25]];
  const graph = balanceTrend(pool(history, { key: "gemini-5h", resetAt: now + duration - 70 }), now);
  assert.equal(graph.line, "M0,15L200,30M300,60L1000,75");
  const isolated = balanceTrend(pool([[now - duration, 90], [now, 55]], { key: "short", resetAt: null }), now);
  assert.equal(isolated.line, "");
  assert.equal(isolated.area, "");
  assert.equal(isolated.dots, "M0,10h0M1000,45h0");
});

test("a 30-day history retains real samples older than a week without extending the series to now", () => {
  const history = [[now - 20 * day, 93], [now - 18 * day, 90], [now - day, 40]];
  const graph = balanceTrend(pool(history, { key: "30d" }), now);
  assert.deepEqual(graph.first, history[0]);
  assert.deepEqual(graph.last, history[2]);
  assert.equal(graph.line, "M0,7L105.2632,10L1000,60");
});

test("a long plateau compacts to its endpoints, a dense series still has constant SVG element count", () => {
  const flat = Array.from({ length: 1000 }, (_, i) => [now - 1000 + i, 100]);
  flat.push([now, 0]);
  assert.equal(balanceTrend(pool(flat), now).line, "M0,0L999,0L1000,100");
  const dense = pool(flat.map(([at], i) => [at, (1000 - i) / 10]));
  for (const compact of [true, false]) {
    const html = render(dense, compact);
    assert.equal(html.includes("balance-trend-compact"), compact);
    assert.equal(html.match(/<path\b/g).length, 4);
    assert.doesNotMatch(html, /<circle\b|<button\b|<canvas\b/);
    assert.match(html, /<strong>0%<\/strong>/);
  }
});

test("sub-minute endpoints display distinct local times down to the second", () => {
  const html = render(pool([[now - 20, 73.75], [now - 5, 61.5]]));
  assert.ok(html.includes(reset(now - 20) + ":40"));
  assert.ok(html.includes(reset(now - 5) + ":55"));
  assert.match(html, /73\.75%/);
  assert.match(html, /61\.5%/);
});
