import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { antigravityEstimateIssue, antigravityReference } = await runtime.load("src/lib/antigravityAccountQuota.ts");
const { loadAccounts, invalidateAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { prepareLanguage } = await runtime.load("src/lib/i18n.ts");
const { default: Accounts } = await runtime.load("src/pages/Accounts.tsx");
const { default: AccountQuotas } = await runtime.load("src/pages/AccountQuotas.tsx");
const { geminiCard } = await runtime.load("src/cards/gemini.tsx");
const original = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = original;
  invalidateAccounts();
  runtime.clear();
});
after(() => runtime.close());

const now = Math.floor(Date.now() / 1000);
const id = "1".repeat(16);
const providerRef = "a".repeat(64);
const native = { available: true, account_id: providerRef, updated: now };
const base = { key: "gemini-weekly", label: "Gemini", remaining: 65, observedAt: now - 10,
  resetAt: now + 600, history: [], reason: "Legacy message", sampleCost: null, sampleDrop: null, sampleTokens: 0 };
const windowFor = pool => ({ id: "antigravity-" + pool.key, used_pct: 100 - pool.remaining, reset: pool.resetAt });
const snapshot = pool => ({
  now, since: now, period: "month", warnings: [], unassigned: [], profiles: [],
  accounts: [{ id, platform: "antigravity", active: true, plan: "Pro", label: "Example",
    daily: [], models: [], windows: [pool], providerRef }],
});

async function render(pool) {
  globalThis.fetch = async () => new Response(JSON.stringify(snapshot(pool)));
  await loadAccounts("month");
  const usage = { antigravity: { ...native, windows: [windowFor(pool)] } };
  return [
    renderToStaticMarkup(createElement(Accounts, { onCurve() {}, onHidden() {} })),
    renderToStaticMarkup(createElement(AccountQuotas, { onCurve() {} })),
    renderToStaticMarkup(geminiCard.render({ usage, range: "month", rangeLabel: "Month" })),
  ];
}

test("overview, quota and tool cards show the same per-pool cause and count in both languages", async () => {
  const cases = [
    [{ estimateIssue: "unassigned", issueCount: 36 }, "额度下降时有 36 条用量未归属", "Unassigned requests during quota drops · 36"],
    [{ estimateIssue: "full_no_reset", remaining: 100, resetAt: null },
      "额度已满，平台暂未提供重置时间", "Quota is full. No reset time reported yet."],
    [{ estimateIssue: "expired", expired: true, resetAt: now - 5 }, "上次读数已过期", "Last reading expired"],
  ];
  for (const lang of ["zh", "en"]) {
    await prepareLanguage(lang);
    runtime.pref("appLanguage", lang);
    for (const [extra, zh, en] of cases) {
      const pages = await render({ ...base, ...extra });
      for (const [i, html] of pages.entries()) {
        assert.ok(html.includes(lang === "zh" ? zh : en), lang + " " + extra.estimateIssue + " page " + i);
        assert.doesNotMatch(html, /Legacy message|full_no_reset|estimateIssue/);
      }
    }
  }
});

test("cause codes remain distinct and malformed counts are never shown", () => {
  const cases = {
    missing_reset: "平台暂未提供重置时间，无法确认周期",
    no_usage: "额度下降时没有可归属到此额度池的用量",
    gap: "两次读数间隔过长，无法匹配用量",
    missing_price: "部分用量缺少模型单价",
    insufficient_drop: "有效降幅不足 3 个百分点",
    no_drop: "本周期尚未观察到有效降幅",
    invalid_reset: "重置时间超出当前额度周期",
    unknown_model: "模型未识别，无法确定使用了哪个额度池",
  };
  for (const [estimateIssue, message] of Object.entries(cases)) {
    const pool = { ...base, estimateIssue, resetAt: estimateIssue === "missing_reset" ? null : base.resetAt };
    assert.deepEqual(antigravityReference(snapshot(pool), native, windowFor(pool), now),
                     { value: null, reason: message });
  }
  for (const issueCount of [null, undefined, "36", 0, -2, 1.4, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(antigravityEstimateIssue({ estimateIssue: "unassigned", issueCount }), "额度下降时有用量未归属");
  }
  assert.equal(antigravityEstimateIssue({ estimateIssue: "unknown_model", issueCount: 1200 }),
               "模型未识别，无法确定使用了哪个额度池 · 请求数 1,200");
});

test("manual amounts take priority, while custom legacy text and defaults still work", async () => {
  for (const html of await render({ ...base, estimateIssue: "future_code" })) {
    assert.ok(html.includes(base.reason));
    assert.ok(!html.includes("future_code"));
  }
  for (const html of await render({ ...base, reason: "" })) {
    assert.ok(html.includes("等待足够的同周期样本"));
  }
  runtime.pref("aq-v1-" + id, { manual: { [base.key]: "120" } });
  for (const html of await render({ ...base, estimateIssue: "full_no_reset", remaining: 100, resetAt: null })) {
    assert.ok(html.includes("$120.00"));
    assert.doesNotMatch(html, /平台暂未提供|Legacy message/);
  }
});

test("tool cards never borrow an unassigned count from a different account or quota cycle", () => {
  const pool = { ...base, estimateIssue: "unassigned", issueCount: 36 };
  const win = windowFor(pool);
  for (const [q, w] of [[{ ...native, account_id: "b".repeat(64) }, win],
                         [native, { ...win, reset: win.reset + 121 }],
                         [native, { ...win, id: "antigravity-3p-weekly" }],
                         [{ ...native, stale: true }, win]]) {
    const result = antigravityReference(snapshot(pool), q, w, now);
    assert.equal(result.value, null);
    assert.doesNotMatch(result.reason, /36|未归属/);
  }
});
