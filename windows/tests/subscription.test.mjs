import assert from "node:assert/strict";
import { test, after } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { subscriptionTotals, subtotal, dailyAmount } = await runtime.load("src/lib/subscription.ts");
const { loadAccounts, getRecentSnapshot, recentReport, invalidateAccounts } = await runtime.load("src/lib/accountUsage.ts");
const model = cost => ({ cost, model:"example", requests: 1, input:20, cached:8, output:10 });

test("only accounts with a fee contribute to the monthly comparison", () => {
  runtime.pref("aq-v1-a", {fee:"20"});
  runtime.pref("aq-v1-b", {fee:"120", cycle:"yearly"});
  const rows = [
    {id:"a", models:[model(40)]}, {id:"b", models:[model(20)]}, {id:"other", models:[model(330)]}
  ];
  assert.deepEqual(subscriptionTotals(rows), { fees:30, count:2, matchedCost:"$60.00", multiple:2, partial:false });
  assert.equal(subtotal(rows.flatMap(a=>a.models)), "$390.00");
  rows[1].models.push(model(null));
  assert.equal(subscriptionTotals(rows).matchedCost, "$60.00*");
  assert.equal(subscriptionTotals(rows).partial, true);
  assert.equal(subscriptionTotals([{id:"a", models:[model(null)]}]).multiple,null);
  assert.equal(subscriptionTotals([{id:"other", models:[model(70)]}]).multiple,null);
  assert.equal(subscriptionTotals([{id:"a",models:[]}]).multiple,null);
  assert.equal(dailyAmount({requests: 2, unknown: 2, cost:0}),"—");
  assert.equal(dailyAmount({requests: 1, unknown: 1, cost:0}),"—");
  assert.equal(dailyAmount({requests: 2, unknown: 1, cost:.001}),"<$0.01*");
});

test("recent navigation shares full quota traces only in memory and never reuses the wrong period", async () => {
  const before = globalThis.fetch;
  const sample = {period:"month", now:Math.floor(Date.now()/1000), unassigned:[], warnings:[],
    accounts:[{active:true,id:"a".repeat(16),label:"private",platform:"codex",plan:"Plus",
      windows:[{key:"weekly",label:"week",remaining:55,history:[[1,90]],trace:[[2,80]],traceBreaks:[2]}]}]};
  try {
    globalThis.fetch = async () => new Response(JSON.stringify(sample));
    const fresh = await loadAccounts("month");
    assert.equal(recentReport(),fresh);
    assert.equal(recentReport("month"),fresh);
    assert.equal(recentReport("7d"),null);
    const stored = localStorage.getItem("ql-active-codex-v1");
    assert.doesNotMatch(stored, /private|trace|\[1,90\]/);
    sample.now -= 45;
    await loadAccounts("month");
    assert.equal(recentReport(),null);
    assert.ok(getRecentSnapshot());
    invalidateAccounts();
    assert.equal(getRecentSnapshot(),null);
    assert.equal(recentReport(),null);
  } finally { globalThis.fetch = before; invalidateAccounts(); }
});
