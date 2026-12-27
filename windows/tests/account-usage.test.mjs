import assert from "node:assert/strict";
import { test, after } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { poolValue, positive, sumModels, loadAccounts, localDateTime, linkIssue, usageSeries } = await runtime.load("src/lib/accountUsage.ts");
const pool = { key: "weekly", remaining: 60, sampleDrop: 20, sampleCost: 40, sampleTokens: 10, observedAt: 500, resetAt: 2000 };

test("separate sampled spend from whole-cycle spend, never add overlapping windows", () => {
  const v = poolValue("codex", pool, 1000);
  assert.equal(v.full, 200);
  assert.equal(v.left, 120);
  assert.equal(v.spent, 80);
  assert.equal(v.month, 200 * 30 / 7);
  assert.equal(v.tokens, 50);
  assert.equal(v.remainingTokens, 30);
  assert.equal(poolValue("codex", pool, 1000, "300").tokens, null);
  assert.equal(poolValue("codex", { ...pool, key: "short" }, 1000).month, null);
  assert.equal(poolValue("codex", { ...pool, remaining: 0 }, 1000).left, 0);
});

test("reject stale or weak samples; manual overrides remain local and cannot revive stale readings", () => {
  for (const partial of [{ remaining: -1 }, { remaining: 101 }, { observedAt: 1001 }, { sampleDrop: 2 },
    { sampleTokens: 0 }, { sampleCost: null }, { expired: true }, { resetAt: 1000 }, { reason: "incomplete" }]) {
    assert.equal(poolValue("codex", { ...pool, ...partial }, 1000), null);
  }
  assert.equal(poolValue("codex", { ...pool, sampleCost: null }, 1000, "380").left, 228);
  assert.equal(poolValue("codex", { ...pool, expired: true }, 1000, "380"), null);
  assert.equal(poolValue("antigravity", { ...pool, key: "gemini-weekly", sampleDrop: 1 }, 1000), null);
  for (const input of ["0", "-1", "Infinity", ".e", "1234567890", ""]) assert.equal(positive(input), null);
});

test("manual ranges use local seconds and cannot overlap or predate an account", () => {
  const id = "123456789abcdef0";
  const rule = { id, start: 30, end: 45 };
  const data = { since: 10, now: 99, accounts: [{ platform: "codex", id, createdAt: 20 }],
    links: [{ id, start: 45, end: 61 }], eligible: [{start: 10, end: 42}, {start: 80, end: 99}] };
  assert.equal(linkIssue(rule, data), null);
  for (const [edit, reason] of [[{ start: 19 }, "created"], [{ end: 46 }, "overlap"],
    [{ start: 45 }, "time"], [{ start: 9 }, "time"], [{ start: 61, end: 101 }, "time"],
    [{ start: 61, end: 70 }, "empty"], [{ id: "abcdefghabcdefgh" }, "account"]]) {
    assert.equal(linkIssue({ ...rule, ...edit }, data), reason);
  }
  assert.equal(linkIssue({ id, start: 61, end: 100 }, data), null);
  assert.equal(linkIssue(rule, { ...data, linksInvalid: true }), "limit");
  for (const t of [1798269473, 1782001234]) assert.equal(Date.parse(localDateTime(t)), t*1000);
});

test("calendar series fills empty days, includes unassigned and respects platform", () => {
  const now = new Date(2026, 11, 26, 14, 20).getTime() / 1000;
  const since = new Date(2026, 11, 20).getTime() / 1000;
  const day = "2026-12-26";
  const p = { day, tokens: 3, requests: 2, cost: 1, unknown: 1 };
  const data = { period: "7d", since, now, accounts: [{ platform: "codex", daily: [p] }],
    unassigned: [{ platform: "antigravity", daily: [p] }] };
  assert.equal(usageSeries(data, "all").length, 7);
  assert.deepEqual(usageSeries(data, "all").at(-1), {day, tokens: 6, requests: 4, cost: 2, unknown: 2});
  assert.deepEqual(usageSeries(data, "codex").at(-1), p);
  assert.equal(usageSeries(data, "all")[0].cost, 0);
  const hours = usageSeries({ ...data, period: "today", since: new Date(2026,11,26).getTime()/1000,
    accounts: [{ platform: "codex", daily: [{ ...p, day: day+"T14" }] }] }, "codex");
  assert.equal(hours.length, 15);
  assert.equal(hours.at(-1).requests, 2);
});

test("cached input is a subset; unknown prices are not zero-dollar charges", () => {
  const rows = [{ input: 100, cached: 70, output: 5, requests: 1, cost: 1.5 },
    { input: 10, cached: 3, output: 5, requests: 2, cost: null }];
  assert.deepEqual(sumModels(rows), { tokens: 120, requests: 3, cost: 1.5, unknown: 1 });
});

test("concurrent refreshes share the same operation and reject malformed responses", async () => {
  const before = globalThis.fetch;
  let count = 0;
  try {
    globalThis.fetch = async url => {
      count++;
      assert.match(url, /--account-usage.*7d.*--local-only/);
      return new Response(JSON.stringify({ now: 1, period: "7d", warnings: [], accounts: [], unassigned: [] }));
    };
    const [a, b] = await Promise.all([loadAccounts("7d"), loadAccounts("7d")]);
    assert.equal(count, 1);
    assert.equal(a, b);
    globalThis.fetch = async () => new Response("{}");
    await assert.rejects(loadAccounts("7d"));
  } finally { globalThis.fetch = before; }
});
