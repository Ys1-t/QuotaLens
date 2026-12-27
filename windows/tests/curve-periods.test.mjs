import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
window.location = { search: "" };
after(() => runtime.close());
beforeEach(() => runtime.clear());
const { dropPeriods } = await runtime.load("src/pages/quotaHistory/consumption.ts");
const { rangeName } = await runtime.load("src/pages/quotaHistory/DropPeriods.tsx");
const { poolReadings, accountCurves } = await runtime.load("src/lib/accountCurve.ts");
const { AccountCurve } = await runtime.load("src/pages/quotaHistory/AccountCurve.tsx");
const now = new Date(2026, 11, 27, 19, 41, 45).valueOf() / 1000;
const day = 86400;
const hour = 3600;
const read = (at, remaining, flags = {}) => ({ timestamp: at, remaining, breakBefore: false, ...flags });

test("the four spans use local calendar boundaries, with partial first and last bins", () => {
  for (const [span, step, length] of [[hour, 300, 13], [6 * hour, 1800, 13], [day, hour, 25], [7 * day, day, 8]]) {
    const result = dropPeriods([], now - span, now);
    assert.equal(result.step, step);
    assert.equal(result.bins.length, length);
    assert.equal(result.bins[0].start, now - span);
    assert.equal(result.bins.at(-1).end, now);
    assert.equal(result.bins.reduce((sum, bin) => sum + bin.end - bin.start, 0), span);
    for (let i = 1; i < result.bins.length; i++) assert.equal(result.bins[i - 1].end, result.bins[i].start);
  }
  assert.equal(dropPeriods([], now, now).bins.length, 0);
  assert.equal(dropPeriods([], now - 8 * day, now).bins.length, 0);
});

test("cross-midnight movement belongs only to the later reading, with one baseline for zoom", () => {
  const midnight = new Date(2026, 11, 27).valueOf() / 1000;
  const points = [read(now - 7 * day - 1, 99), read(midnight - 120, 44), read(midnight - 60, 44),
    read(midnight, 42), read(now + 1, 0)];
  const { bins, peak } = dropPeriods(points, now - 7 * day, now);
  assert.equal(bins[0].count, 0);
  assert.equal(bins[0].pairs, 0);
  assert.equal(bins.at(-2).pairs, 1);
  assert.equal(bins.at(-2).drop, 0);
  assert.match(rangeName(bins.at(-2)), /00:00 – 24:00/);
  assert.equal(peak, bins.at(-1));
  assert.equal(peak.drop, 2);
  assert.equal(peak.baseline, midnight - 60);
  assert.equal(peak.count, 1);
  assert.equal(peak.changes, 1);
  assert.match(rangeName(peak), /00:00 – 19:41/);
});

test("same-deadline 42 → 43 → 42 does not double count a decline or remove the raw observation", () => {
  const samples = poolReadings({ key: "weekly", resetAt: now + day, trace: [
    [now - 100, 44], [now - 70, 42], [now - 55, 43], [now - 52, 42], [now, 41],
  ] }, now);
  const { peak } = dropPeriods(samples, now - hour, now);
  assert.equal(peak.drop, 3);
  assert.equal(peak.changes, 2);
  assert.equal(peak.count, 5);
  assert.equal(peak.largest.delta, 2);
  assert.equal(samples[2].remaining, 43);
});

test("resets, invalid observations, conflicting fragments and gaps never create spending", () => {
  const at = now - 600;
  const points = [read(at, 90), read(at + 1, 65, { breakBefore: true }), read(at + 2, 100, { fluctuation: true }),
    read(at + 3, 40), read(at + 4, NaN), read(at + 5, 5), read(now, 0)];
  for (const seq of [points, [read(now - 6 * hour - 1, 80), read(now, 10)]]) {
    const { peak, bins } = dropPeriods(seq, now - (seq === points ? hour : 7 * day), now);
    assert.equal(peak, undefined);
    assert.equal(bins.reduce((sum, bin) => sum + bin.pairs, 0), 0);
  }
});

test("small fractional decreases accumulate, equal peaks prefer the most recent bin", () => {
  const points = [read(now - 330, 80.04), read(now - 320, 80.03), read(now - 310, 80.02),
    read(now - 50, 80.02), read(now, 80)];
  const { bins, peak } = dropPeriods(points, now - hour, now);
  assert.equal(bins.at(-2).drop, .02);
  assert.equal(peak, bins.at(-1));
  assert.equal(peak.drop, .02);
});

test("only the selected account and window enter the chart, and daily API usage stays separate", () => {
  const pool = { key: "weekly", label: "周额度", trace: [[now - 60, 44], [now, 41]],
    observedAt: now, resetAt: now + day, remaining: 41, sampleCost: 15, sampleDrop: 3, excludedFluctuations: 1 };
  const foreign = { ...pool, trace: [[now - 60, 95], [now, 41]] };
  const account = { id: "abcd000000000000", platform: "codex", plan: "Pro", label: "demo", active: true,
    windows: [pool, { ...foreign, key: "short" }], models: [] };
  const accounts = accountCurves({ now, accounts: [account, { ...account, id: "ffff000000000000", windows: [foreign] }] }, now);
  const props = { accounts, selected: accounts[0], tool: "Codex", start: now - hour, now,
    span: { axisStride: .25, axisShowsDate: false }, windowKey: "weekly" };
  const render = extra => renderToStaticMarkup(createElement(AccountCurve, { ...props, ...extra }));
  const html = render({ today: "$823.82" });
  assert.match(html, /时段消耗/);
  assert.match(html, /降幅最大/);
  assert.match(html, /3 个百分点/);
  assert.match(html, /已排除 1 段短时回升/);
  assert.match(html, /估值依据/);
  assert.match(html, /账号今日 API 用量/);
  assert.match(html, /\$823.82/);
  assert.doesNotMatch(html, /最近额度变化|54 个百分点/);
  assert.doesNotMatch(render({}), /账号今日 API 用量/);
});
