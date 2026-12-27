import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { estimateProgress, fluctuationNote } = await runtime.load("src/lib/accountMeter.ts");
const { invalidateAccounts, loadAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { default: Accounts } = await runtime.load("src/pages/Accounts.tsx");
const { default: AccountSheets } = await runtime.load("src/pages/AccountSheets.tsx");
const { default: QuotaList } = await runtime.load("src/pages/QuotaList.tsx");
const original = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = original;
  invalidateAccounts();
  runtime.clear();
});
after(() => runtime.close());

const now = Math.floor(Date.now() / 1000);
const id = "b".repeat(16);
const pool = { key: "weekly", label: "Week", source: "codex-cli", observedAt: now - 20,
  resetAt: now + 3600, history: [], remaining: 41, sampleDrop: 2, sampleTokens: 150,
  sampleCost: 5, sampleCount: 1, reason: "有效样本未满 3 个百分点", excludedFluctuations: 2, skipped: 1 };

async function pages(changes = {}) {
  const account = { id, platform: "codex", plan: "Pro", active: true, label: "Sample",
    windows: [{ ...pool, ...changes }], daily: [], models: [], basis: "" };
  const data = { period: "month", now, since: now, warnings: [], unassigned: [], profiles: [], accounts: [account] };
  const props = { data, now, accounts: data.accounts, onCurve() {} };
  globalThis.fetch = async () => new Response(JSON.stringify(data));
  await loadAccounts("month");
  return {
    overview: renderToStaticMarkup(createElement(Accounts, { onCurve() {}, onHidden() {} })),
    detail: renderToStaticMarkup(createElement(AccountSheets, { ...props, sheet: "detail", platform: "all",
      selected: { platform: "codex", id }, rangeTitle: "Month", visibleAccounts: data.accounts })),
    list: renderToStaticMarkup(createElement(QuotaList, { ...props, limit: 10, pinned: new Set(), errorFor() {} })),
  };
}

test("only valid Codex drops below the threshold qualify, without rounding across either boundary", () => {
  for (const key of ["weekly", "30d", "short"]) {
    assert.equal(estimateProgress({ ...pool, key }), "有效降幅 2 / 3 个百分点");
  }
  for (const sampleDrop of [null, undefined, 0, -1, 3, 3.1, NaN, Infinity, "2"]) {
    assert.equal(estimateProgress({ ...pool, sampleDrop }), null);
  }
  for (const patch of [{ key: "gemini-weekly" }, { expired: true }, { reason: "" }, { reason: "未归属" }]) {
    assert.equal(estimateProgress({ ...pool, ...patch }), null);
  }
  for (const [sampleDrop, label] of [[0.001, "<0.01"], [1.25, "1.25"], [2.9999, ">2.99"]]) {
    assert.equal(estimateProgress({ ...pool, sampleDrop }), "有效降幅 " + label + " / 3 个百分点");
  }
});

test("exclusion counts must be positive integers from Codex", () => {
  for (const excludedFluctuations of [null, undefined, 0, -1, 1.2, NaN, Infinity, "1"]) {
    assert.equal(fluctuationNote({ ...pool, excludedFluctuations }), null);
  }
  assert.equal(fluctuationNote({ ...pool, key: "3p-weekly" }), null);
  assert.equal(fluctuationNote({ ...pool, expired: true }), null);
});

test("the overview, details and compact list explain the same qualifying sample, separate from balance", async () => {
  const { overview, detail, list } = await pages();
  for (const html of [overview, detail, list]) {
    assert.match(html, /有效降幅 2 \/ 3 个百分点/);
    assert.doesNotMatch(html, /有效样本未满 3/);
  }
  assert.match(overview, /剩余 41%/);
  assert.match(detail, /1 段降幅未用于估值/);
  assert.match(detail, /已排除 2 段短时回升/);
  assert.match(list, /待估值 · 有效降幅 2 \/ 3 个百分点 · 已排除 2 段短时回升/);
  assert.match(list, />2\/3 百分点<\/button>/);
});

test("a fluctuation note does not imply any eligible drop when no sample survived", async () => {
  const { detail, list } = await pages({ sampleDrop: null, sampleCost: null, sampleCount: 0, sampleTokens: 0,
    reason: "缺少同时有额度下降和可归属用量的区间" });
  for (const html of [detail, list]) {
    assert.match(html, /缺少同时有额度下降和可归属用量的区间/);
    assert.match(html, /已排除 2 段短时回升/);
    assert.doesNotMatch(html, /有效降幅/);
  }
  assert.match(list, />待估值<\/button>/);
});

test("existing estimates stay visible and only the detail notes excluded fluctuations", async () => {
  const { overview, list, detail } = await pages({ sampleDrop: 10, reason: "" });
  for (const html of [overview, list]) {
    assert.match(html, /\$20\.50/);
    assert.doesNotMatch(html, /\/ 3 个百分点|短时回升/);
  }
  assert.match(detail, /已排除 2 段短时回升/);
});

test("manual estimates and elapsed windows never advertise active progress", async () => {
  runtime.pref("aq-v1-" + id, { manual: { weekly: "100" } });
  const manual = await pages();
  for (const html of Object.values(manual)) {
    assert.match(html, /\$41\.00/);
    assert.doesNotMatch(html, /有效降幅|短时回升/);
  }
  const expired = await pages({ resetAt: now - 2 });
  for (const html of Object.values(expired)) {
    assert.doesNotMatch(html, /有效降幅|短时回升/);
  }
});
