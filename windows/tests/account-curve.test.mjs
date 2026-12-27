import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
window.location = { search: "" };
after(() => runtime.close());
beforeEach(() => runtime.clear());
const { accountCurves, curveBalance, poolReadings, pickCurvePool } = await runtime.load("src/lib/accountCurve.ts");
const { curveSource, curveSpan, snapshotFallback, SnapshotAccountCurve } = await runtime.load("src/pages/QuotaHistory.tsx");
const { AccountCurve } = await runtime.load("src/pages/quotaHistory/AccountCurve.tsx");
const { QuotaEmptyState, QuotaSummary } = await runtime.load("src/pages/quotaHistory/curveSections.tsx");
const { nativeChoices, projectAccountCurve, projectQuotaHistory, recentQuotaProjection } =
  await runtime.load("src/pages/quotaHistory/projection.ts");
const { accountHistory } = await runtime.load("src/lib/quotaHistory.ts");
const now = 1_800_000_000;
const week = 7 * 86400;
const start = now - week;
const pool = { key: "weekly", label: "周额度", history: [[now - 200, 70], [now - 100, 60]],
  remaining: 60, observedAt: now - 100, resetAt: now + 500, sampleDrop: 10, sampleCost: 20,
  sampleTokens: 120, reason: "" };
const codex = { id: "a123456789abcdef", platform: "codex", active: true, label: "synthetic", plan: "Pro",
  models: [{ model: "hidden-model", cost: 9999 }], windows: [pool] };
const ag = { ...codex, id: "b123456789abcdef", platform: "antigravity", windows: [
  { ...pool, key: "gemini-weekly", label: "Gemini · 周" },
  { ...pool, key: "3p-5h", label: "Claude / GPT · 5 小时", remaining: 15, history: [[now - 100, 15]] },
] };
const curves = (...accounts) => accountCurves({ now, accounts }, now);
const render = (selected, props = {}) => renderToStaticMarkup(createElement(AccountCurve,
  { accounts: [selected], selected, tool: "Codex", start, now, span: { axisStride: 24, axisShowsDate: true }, ...props }));
const native = (timestamp, extra = {}) => ({ timestamp, claudeActivity: [], codexActivity: [], ...extra });

test("trace takes precedence over history and rejects malformed, future, duplicate and out-of-range points", () => {
  const trace = [[start - 1, 98], [now + 1, 50], [now, NaN], [start, "75"], [start + 1, -1],
    [now - 500, 101], null, [now - 100, 65], [now - 100, 60], [start, 100], [now, 0]];
  const readings = poolReadings({ ...pool, trace }, now);
  assert.deepEqual(readings.map(r => [r.timestamp, r.remaining]), [[start, 100], [now - 100, 60], [now, 0]]);
  assert.deepEqual(poolReadings({ ...pool, trace: [[start, null]] }, now)
    .map(p => [p.timestamp, p.remaining]), pool.history);
  assert.deepEqual(poolReadings({ ...pool, history: [] }, now).map(p => p.timestamp), [pool.observedAt]);
  assert.equal(poolReadings({ ...pool, history: [], observedAt: null }, now).length, 0);
});

test("refills, backend reset markers and long gaps split lines without cross-cycle drops", () => {
  const trace = [[now - 19500, 80], [now - 19400, 60], [now - 19300, 95],
    [now - 19200, 80], [now - 19100, 70], [now - 100, 30]];
  const readings = poolReadings({ ...pool, key: "short", trace, traceBreaks: [now - 19200], resetAt: null }, now);
  assert.deepEqual(readings.map(r => r.breakBefore), [false, false, true, true, false, true]);
  const graph = projectAccountCurve(readings, "5 小时", start);
  assert.deepEqual(graph.dropEvents.map(e => e.drop), [10, 20]);
  assert.equal(graph.lineData.filter(p => p.breakBefore).length, 3);
  assert.equal(graph.hoverSamples.length, trace.length);
  assert.ok(graph.hoverSamples.every(p => !p.activity.length));
  assert.deepEqual(graph.markerData.map(e => e.timestamp), trace.map(p => p[0]));
});

test("brief 37→38→37 reversals keep the raw points but neither announce refills nor duplicate spend", () => {
  const t = now - 36000;
  const trace = [[t - 45000, 45], [t - 42000, 100], [t, 37], [t + 16, 38], [t + 20, 37],
    [t + 38, 38], [t + 51, 37], [t + 254, 36], [t + 22000, 15], [t + 30000, 100], [now, 72]];
  const w = { ...pool, trace, traceSources: trace.map(() => "codex-log"), observedAt: now, remaining: 72,
    resetAt: now + week - 6000, traceBreaks: [t + 30000] };
  const [choice] = curves({ ...codex, windows: [w] });
  const samples = choice.pools[0].samples;
  assert.deepEqual(samples.map(p => [p.timestamp, p.remaining]), trace);
  assert.deepEqual(samples.filter(p => p.breakBefore).map(p => p.timestamp), [t - 42000, t + 30000]);
  const html = render(choice, { start: t - 48000 });
  assert.equal((html.match(/额度回升/g) ?? []).length, 2);
  assert.equal((html.match(/data-trend="segment"/g) ?? []).length, 2);
  assert.doesNotMatch(html, /窗口变化|读数波动/);
  const chart = projectAccountCurve(samples, "周", t);
  assert.deepEqual(chart.dropEvents.map(e => e.drop), [28, 21, 1]);
  assert.deepEqual(chart.hoverSamples.map(p => [p.timestamp, p.rows[0].remaining]), trace.slice(2));
});

test("small rises need evidence even when downsampling loses the immediate reversal", () => {
  const t = now - 600;
  for (const key of ["weekly", "gemini-5h", "30d"]) {
    for (const rise of [0.0001, 1, 2]) {
      const trace = [[t,37], [t+16,37+rise], [t+25,37+rise], [t+254,36]];
      const readings = poolReadings({ ...pool, key, trace, resetAt: null }, now);
      assert.ok(readings.every(p => !p.breakBefore));
      const projected = projectAccountCurve(readings, "test", t);
      assert.deepEqual(projected.dropEvents.map(e => e.drop), [1]);
      assert.equal(projected.hoverSamples.length, trace.length);
      const pending = poolReadings({ ...pool, key, trace: trace.slice(0,2), resetAt: null }, now);
      assert.equal(pending.at(-1).remaining, 37 + rise);
      assert.equal(pending.at(-1).breakBefore, false);
    }
  }
});

test("a sustained rise or a true reset remains visible even if it only restores one point", () => {
  const t = now - 600;
  const trace = [[t,37], [t+1,38], [t+121,38], [t+200,37]];
  const steady = poolReadings({ ...pool, trace }, now);
  assert.equal(steady.filter(p => p.breakBefore).length, 1);
  assert.deepEqual(projectAccountCurve(steady, "周", t).dropEvents.map(e => e.drop), [1]);
  for (const boundary of [{ traceBreaks: [t+1] }, { resetAt: t+1+week }]) {
    const reset = poolReadings({ ...pool, trace: [[t,99], [t+1,100], [t+5,99]], ...boundary }, now);
    assert.equal(reset[1].breakBefore, true);
    assert.deepEqual(projectAccountCurve(reset,"周",t).dropEvents.map(e => e.drop), [1]);
  }
});

test("rounding cannot confirm a later spike, and a reset prevents false conflict detection", () => {
  const t = now - 600;
  const readings = poolReadings({ ...pool, trace: [[t,37], [t+1,37.00001], [t+200,38], [t+205,37],
    [t+210,38], [t+220,100], [t+320,37]], traceBreaks: [t+220] }, now);
  assert.deepEqual(readings.filter(p => p.breakBefore).map(p => p.timestamp), [t+220]);
  assert.ok(!readings.some(p => p.fluctuation));
  const graph = projectAccountCurve(readings, "周", t+200);
  assert.deepEqual(graph.dropEvents.map(e => e.drop), [63]);
  assert.equal(graph.hoverSamples.length, 5);
});

test("an equal plateau preserves reset edges and a visible singleton keeps a marker", () => {
  const trace = [500, 400, 300, 200, 100].map(delta => [now - delta, 70]);
  const readings = poolReadings({ ...pool, trace, resetAt: now + week - 250 }, now);
  const graph = projectAccountCurve(readings, "周", start);
  assert.ok(graph.lineData.some(r => r.breakBefore && r.timestamp === now - 200));
  assert.ok(graph.lineData.some(r => r.timestamp === now - 300));
  assert.equal(graph.hoverSamples.length, 5);
  const one = projectAccountCurve(readings, "周", now - 150);
  assert.equal(one.markerData.length, 1);
  assert.ok(one.latestDatumIDs.has(one.markerData[0].id));
  assert.equal(projectAccountCurve(readings, "周", now - 50).lineData.length, 0);
});

test("defaults prefer active Codex, then usable accounts, then native tools with quota only", () => {
  const tools = new Set(["Claude Code"]);
  const empty = { ...codex, windows: [] };
  assert.equal(curveSource(curves(ag, codex), tools, {}).selected.account.id, codex.id);
  assert.equal(curveSource(curves(empty, ag), tools, {}).tool, "Antigravity");
  assert.equal(curveSource(curves(empty), tools, {}).tool, "Claude Code");
  assert.equal(curveSource(curves(empty), new Set(["Codex"]), {}).source, "native");
  assert.equal(curveSource(curves(codex), tools, { tool: "Codex", source: "native" }).source, "native");
  assert.equal(curveSource(curves(codex, ag), tools, { tool: "Claude Code" }).source, "native");
});

test("default time axis fits short histories while retaining older valid samples", () => {
  assert.deepEqual([0, 1800, 3600, 3650, 30000, 100000, week].map(t => curveSpan(now, now - t)),
    [1, 1, 1, 6, 24, 168, 168]);
});

test("deep links never substitute another account or pool, including same IDs across platforms", () => {
  const other = { ...codex, id: ag.id, active: false };
  const choices = curves(ag, codex, other);
  const target = { tool: "Codex", source: "account", id: ag.id, key: "weekly" };
  assert.equal(curveSource(choices, new Set(), target).selected.account, other);
  assert.equal(curveSource(choices, new Set(), { ...target, key: "missing" }).missing, true);
  const unavailable = curveSource(curves(codex, ag), new Set(), target);
  assert.equal(unavailable.selected, undefined);
  assert.equal(unavailable.missing, true);
});

test("a valid short window is preferred to an empty or expired weekly window", () => {
  const short = { ...pool, key: "short" };
  for (const weekly of [{ ...pool, history: [], observedAt: null }, { ...pool, expired: true }]) {
    const [a] = curves({ ...codex, windows: [weekly, short] });
    assert.equal(pickCurvePool(a.pools, now).pool.key, "short");
    assert.equal(pickCurvePool(a.pools, now, "weekly").pool.key, "weekly");
  }
});

test("account balance reads its own manual setting and excludes global model totals", () => {
  runtime.pref("aq-v1-" + codex.id, { alias: "synthetic-alias", manual: { weekly: "300" } });
  const html = render(curves(codex)[0]);
  for (const text of ["synthetic-alias", "60%", "$180.00", "$300.00", "手填参照", "采样点", "重置时间"])
    assert.ok(html.includes(text), text);
  assert.doesNotMatch(html.replace(/<[^>]*>/g, ""), /hidden-model|9999/);
  assert.equal(curveBalance("codex", pool, now).value.left, 120);
  assert.equal(curveBalance("codex", { ...pool, resetAt: now }, now, "300"), null);
});

test("single AG 5h reading without reset is visible and expired samples remain historical only", () => {
  const selected = curves({ ...ag, windows: ag.windows.map(p => ({ ...p, resetAt: null })) })[0];
  const html = render(selected, { tool: "Antigravity", windowKey: "3p-5h" });
  for (const text of ["Gemini · 周", "Claude / GPT · 5 小时", "15%", "未提供重置时间", "仅有一个采样点"])
    assert.ok(html.includes(text), text);
  assert.doesNotMatch(html.replace(/<[^>]*>/g, ""), /60%|9999/);
  const expired = render(selected, { tool: "Antigravity", windowKey: "3p-5h", now: now + 18000 });
  assert.match(expired, /上次读数已过期/);
  assert.doesNotMatch(expired, /剩余估值/);
  assert.match(render(selected, { start: now - 20 }), /此时段没有额度读数/);
});

test("13 AG samples with Codex activity do not inflate native Codex or Claude sample counts", () => {
  const id = "a".repeat(64);
  const points = Array.from({ length: 13 }, (_, i) => native(now - 780 + 60 * i, {
    antigravityRemaining: { [id + ":antigravity-3p-weekly"]: 95 - i },
    codexActivity: [{ model: "synthetic", tokenDelta: i + 1 }],
  }));
  const choices = nativeChoices(points, start, now);
  assert.deepEqual([...choices.tools], ["Antigravity"]);
  assert.equal(curveSpan(now, choices.oldest.get("Antigravity")), 1);
  assert.equal(choices.windows.get(id), "Claude/GPT 周");
  const graph = projectQuotaHistory(accountHistory(points, id), "Antigravity", choices.windows.get(id));
  assert.equal(graph.points.length, 13);
  assert.equal(graph.activityEvents.length, 0);
  assert.equal(projectQuotaHistory(accountHistory(points, "b".repeat(64)), "Antigravity").points.length, 0);
  for (const tool of ["Claude Code", "Codex"]) {
    const projection = projectQuotaHistory(points, tool);
    assert.equal(projection.points.length, 0);
    assert.equal(projection.activityEvents.length, tool === "Codex" ? 13 : 0);
    assert.match(renderToStaticMarkup(createElement(QuotaSummary, { projection, tool })), />0<\/span>/);
    const empty = renderToStaticMarkup(createElement(QuotaEmptyState, { tool, activity: !!projection.activityEvents.length }));
    assert.ok(empty.includes(tool));
    if (tool === "Codex") assert.match(empty, /本机活动记录不含剩余百分比/);
  }
});

test("native zero percent is a sample; invalid, future and activity-only points are excluded", () => {
  const points = [native(now - 120, { codexWeekRemaining: 110, claudeWeekRemaining: NaN }),
    native(now - 60, { codexWeekRemaining: 0, claudeWeekRemaining: 0, claudeFiveHourRemaining: 79 }),
    native(now + 60, { codexWeekRemaining: 20 })];
  for (const tool of ["Codex", "Claude Code"]) {
    const graph = recentQuotaProjection(points, start, tool, undefined, now);
    assert.equal(graph.points.length, 1);
    assert.equal(graph.hoverSamples.length, 1);
    assert.ok(graph.hoverSamples[0].rows.some(r => r.remaining === 0));
  }
});

const activityOnly = [native(now - 60, { codexActivity: [{ model: "activity-only", tokenDelta: 12 }] })];
const alternate = { ...codex, id: "c123456789abcdef", active: false, label: "secondary",
  windows: [{ ...pool, key: "short", remaining: 27, history: [[now - 100, 27]] }] };
const fallbackFor = (overrides = {}) => {
  const opts = { tool: "Codex", options: curves(alternate, codex, ag), choice: {}, hidden: new Set(),
    points: activityOnly, now, span: 1, ...overrides };
  return snapshotFallback({ ...opts, native: nativeChoices(opts.points, start, now).tools });
};
const renderFallback = (fallback, tool = "Codex") => renderToStaticMarkup(createElement(SnapshotAccountCurve,
  { fallback, tool, now, span: 1, select() {} }));

test("tool activity and account quota are separate, with one selected account and no new native samples", async () => {
  const source = JSON.stringify(activityOnly);
  const fallback = fallbackFor();
  assert.equal(fallback.selected.account, codex);
  assert.deepEqual(fallback.accounts.map(a => a.account.id), [alternate.id, codex.id]);
  assert.equal(fallback.windowKey, "weekly");
  const html = renderFallback(fallback);
  for (const text of ["data-quota-source=\"account\"", "所选账号和窗口", "账号", "额度窗口", "60%",
    "采样点", "模型活动标记", "data-activity-scope=\"tool\"", "未按所选账号筛选", "activity-only"])
    assert.ok(html.includes(text), text);
  assert.equal(html.match(/activity-only/g)?.length, 1);
  assert.doesNotMatch(html.replace(/<[^>]*>/g, ""), /27%|hidden-model|9999|Grok|跑一次/);
  assert.equal(JSON.stringify(activityOnly), source);
  assert.equal(fallback.activity.points.length, 0);

  const other = fallbackFor({ choice: { id: alternate.id, key: "short" } });
  assert.equal(other.selected.account, alternate);
  assert.equal(other.windowKey, "short");
  const switched = renderFallback(other).replace(/<[^>]*>/g, "");
  assert.match(switched, /27%/);
  assert.match(switched, /activity-only/);
  assert.doesNotMatch(switched, /60%/);
  const i18n = await runtime.load("src/lib/i18n.ts");
  runtime.pref("appLanguage", "en");
  await i18n.prepareLanguage("en");
  assert.match(renderFallback(other), /No Codex tool quota snapshots.*Model activity covers all local Codex accounts/s);
});

test("fallback respects hidden accounts, missing selections, preferred windows, time ranges and validUntil", () => {
  const hidden = new Set([codex.id]);
  const visible = fallbackFor({ hidden });
  assert.equal(visible.selected.account, alternate);
  assert.ok(!renderFallback(visible).includes(codex.id));
  const missing = fallbackFor({ hidden, choice: { id: codex.id } });
  assert.equal(missing.missing, true);
  assert.equal(missing.selected, undefined);
  assert.equal(missing.activity.activityEvents[0].activity[0].model, "activity-only");
  assert.equal(fallbackFor({ choice: { id: codex.id, key: "30d" } }).missing, true);
  assert.equal(fallbackFor({ hidden: new Set([codex.id, alternate.id]) }), undefined);
  const expired = { ...pool, resetAt: null, validUntil: now - 1 };
  const options = curves({ ...codex, windows: [expired, alternate.windows[0]] });
  assert.equal(curveBalance("codex", expired, now, "300"), null);
  assert.equal(fallbackFor({ options }).windowKey, "short");
  const chosen = fallbackFor({ options, choice: { id: codex.id, key: "weekly" } });
  assert.match(renderFallback(chosen), /上次读数已过期/);
  assert.doesNotMatch(renderFallback(chosen), /剩余估值/);
  const earlier = { ...pool, observedAt: now - 5000, history: [[now - 5000, 60]] };
  const older = curves({ ...codex, windows: [earlier, alternate.windows[0]] });
  assert.equal(fallbackFor({ options: older }).windowKey, "short");
  assert.match(renderFallback(fallbackFor({ options: older, choice: { id: codex.id, key: "weekly" } })), /此时段没有额度读数/);
});

test("native readings including zero, long-range reports, empty subscriptions and AG identities stay isolated", () => {
  for (const value of [0, 1, 100]) {
    const points = [native(now - 60, { codexWeekRemaining: value })];
    assert.equal(fallbackFor({ points }), undefined);
  }
  const points = [native(now - 5000, { codexWeekRemaining: 0 }), ...activityOnly];
  assert.equal(fallbackFor({ points, span: 1 }).selected.account, codex);
  assert.equal(fallbackFor({ points, span: 6 }), undefined);
  assert.equal(fallbackFor({ span: 720 }), undefined);
  assert.equal(fallbackFor({ tool: "Claude Code" }), undefined);
  assert.equal(fallbackFor({ options: curves({ ...codex, pendingLogin: true }, { ...alternate, windows: [] }) }), undefined);
  assert.equal(curveSource(curves({ ...codex, windows: [] }), new Set(), { tool: "Codex" }).source, "native");
  const fallback = fallbackFor({ tool: "Antigravity" });
  assert.equal(fallback.selected.account, ag);
  assert.doesNotMatch(renderFallback(fallback, "Antigravity"), /模型活动标记|activity-only/);
  assert.equal(fallbackFor({ tool: "Antigravity", points: [native(now - 60, {
    antigravityRemaining: { ["f".repeat(64) + ":antigravity-3p-weekly"]: 0 }
  })] }), undefined);
});
