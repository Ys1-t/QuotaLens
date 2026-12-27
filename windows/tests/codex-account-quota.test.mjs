import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
window.location = { search: "?surface=quick" };
after(() => runtime.close());
const { codexReference } = await runtime.load("src/lib/codexAccountQuota.ts");
const { loadAccounts, invalidateAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { default: Reference, SubscriptionReadout } = await runtime.load("src/cards/CodexAccountQuota.tsx");
const { codexCard } = await runtime.load("src/cards/codex.tsx");
beforeEach(() => { runtime.clear(); invalidateAccounts(); });

const now = Math.floor(Date.now() / 1000);
const id = "a123456789abcdef";
const pool = { key: "weekly", label: "Weekly", remaining: 60, sampleDrop: 20, sampleCost: 40,
  sampleTokens: 10, observedAt: now - 200, resetAt: now + 500 };
const account = { id, platform: "codex", active: true, plan: "Plus", label: "private-label",
  windows: [pool], models: [{ cost: 9999 }], daily: [] };
const snapshot = (...accounts) => ({ accounts, now, warnings: [], unassigned: [], period: "7d" });
const render = component => renderToStaticMarkup(component);
const quick = () => render(createElement(Reference, { empty: "empty" }));

test("only one active Codex account qualifies, independent of other tools and routes", () => {
  const another = { ...account, id: "b123456789abcdef" };
  const otherTool = { ...another, platform: "antigravity" };
  for (const s of [null, snapshot(), snapshot(otherTool), snapshot({ ...account, active: false }),
    snapshot(account, another)]) assert.equal(codexReference(s, now), null);
  const ref = codexReference(snapshot(otherTool, account, { ...another, active: false }), now);
  assert.equal(ref.rows.length, 1);
  assert.equal(ref.rows[0].left, 120);
  assert.doesNotMatch(JSON.stringify(ref), /9999|private-label|a123456789abcdef/);
});

test("the tool card explains which weekly sample backs the estimate and distinguishes manual prices", () => {
  const weekly = { ...pool, remaining: 61, sampleCount: 36, sampleCost: 415.1398224, sampleDrop: 36 };
  const data = snapshot({ ...account, windows: [weekly] });
  const readout = () => render(createElement(SubscriptionReadout, { data: codexReference(data, now) }));
  const html = readout();
  for (const label of ["36 段有效样本", "样本成本 $415.14 ÷ 有效降幅 36% ≈ $1,153.17", "$449.74", "$703.43"]) {
    assert.ok(html.includes(label), label);
  }
  runtime.pref("aq-v1-" + id, { manual: { weekly: "950" } });
  assert.match(readout(), /手填参照/);
  assert.doesNotMatch(readout(), /有效样本|样本成本|1,153\.17/);
});

test("independent weekly and 5h estimates respect per-account manual settings and expiry", () => {
  const short = { ...pool, key: "short", remaining: 0, sampleDrop: 1, resetAt: null };
  const data = snapshot({ ...account, windows: [short, pool] });
  runtime.pref("aq-v1-" + id, { manual: { weekly: "300", short: "20" } });
  const ref = codexReference(data, now);
  assert.deepEqual(ref.rows.map(row => [row.key, row.left]), [["weekly",180], ["short",0]]);
  const html = render(createElement(SubscriptionReadout, { data: ref }));
  assert.doesNotMatch(html, /Cockpit/);
  for (const text of ["当前订阅 · API 等价估值", "Plus", "周剩余", "5h 剩余", "60%", "$180.00", "$0.00",
    "读数有效至", "手填参照", "采样", "上方用量汇总了所有路由"]) assert.ok(html.includes(text), text);
  assert.equal(codexReference(data, pool.resetAt).rows.length, 1);
  assert.equal(codexReference(data, short.observedAt + 18000), null);
  assert.equal(codexReference(snapshot({ ...account, id: "b123456789abcdef" }), now).rows[0].left, 120);
});

test("invalid or expired readings cannot be revived by a manual value", () => {
  const single = edit => codexReference(snapshot({ ...account, windows: [{ ...pool, ...edit }] }), now);
  assert.equal(single({ sampleDrop: 1 }).rows[0].left, null);
  runtime.pref("aq-v1-" + id, { manual: { weekly: "300" } });
  for (const edit of [{ expired: true }, { resetAt: now }, { remaining: 101 }, { remaining: null },
    { observedAt: now + 1 }, { observedAt: now - 7 * 86400, resetAt: null }, { key: "unknown" }]) {
    assert.equal(single(edit), null);
  }
});

test("quick panel reads only the current anonymized snapshot and drops failed or expired results", async () => {
  const key = "ql-active-codex-v1";
  const save = (at, plan) => localStorage.setItem(key, JSON.stringify({ id, plan, now: at, windows: [pool] }));
  const original = globalThis.fetch;
  try {
    save(now, "Plus");
    assert.match(quick(), /Plus/);
    save(now, "Pro");
    assert.match(quick(), /Pro/);
    assert.doesNotMatch(quick(), /Plus|刷新订阅读数/);
    save(now - 91, "Plus");
    assert.equal(quick(), "empty");
    globalThis.fetch = async () => new Response(JSON.stringify(snapshot(account)));
    await loadAccounts("7d");
    assert.match(quick(), /\$120.00/);
    globalThis.fetch = async () => new Response("{}");
    await assert.rejects(loadAccounts("7d"));
    assert.equal(quick(), "empty");
  } finally { globalThis.fetch = original; }
});

test("official windows take precedence over a Cockpit estimate; preserve reset cards", () => {
  localStorage.setItem("ql-active-codex-v1", JSON.stringify({ id, now, plan: "Plus", windows: [pool] }));
  const today = { sessions: 2, in: 1, cached: 0, out: 0, reason: 0, cost: 900, hit: 0 };
  for (const stat of [{ p5: 0 }, { pw: 20 }, { monthly_quota: { remaining: 87 } },
    { reserve_quota: { used_percent: 32 } }]) {
    const card = codexCard.render({ usage: { codex: { ranges: { today }, ...stat,
      reset_cards: { count: 1, expires: [now + 2000] } } }, range: "today", rangeLabel: "今日" });
    const html = render(card);
    assert.match(html, /重置卡/);
    assert.doesNotMatch(html, /Cockpit|订阅参考|\$120.00|额度更新中/);
  }
});
