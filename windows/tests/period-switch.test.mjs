import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const originalFetch = globalThis.fetch;
const { invalidateAccounts, loadAccounts, sameScan, displayReport } = await runtime.load("src/lib/accountUsage.ts");
const { tokenReports } = await runtime.load("src/lib/tokenReports.ts");
const periods = ["today", "7d", "30d", "month"];
const ranges = ["today", "yesterday", "week", "last_week", "month", "year"];
const response = o => new Response(JSON.stringify(o));
const argv = s => new URL(s, "https://test.invalid").searchParams.getAll("arg");
const fixedDay = new Date(2026, 11, 26, 21, 45).getTime();
const id = "a".repeat(16);
function bundle(selected) {
  const now = Math.floor(Date.now() / 1000);
  const people = [id, "b".repeat(16)].map((id, i) => ({
    id, platform: i ? "antigravity" : "codex", windows: [{ key: "weekly", remaining: 72, trace: [[1,99]] }],
    active: !i, label: "demo-" + i, plan: "plus",
  }));
  const data = Object.fromEntries(periods.map((p, i) => [p, {
    period: p, since: now - (i+1)*3600, latest: i ? now-i : null,
    accounts: people.map((a,j) => ({
      id: a.id, models: [{model: "fake", input: (i+1)*10+j, output: 0}], daily: [{tokens:(i+1)*10+j}], basis: p,
    })), warnings:[p], unassigned:[], links:[], eligible:[],
  }]));
  const main = data[selected];
  delete data[selected];
  for (const item of Object.values(data)) {
    item.accounts[0].label = "never override";
    item.accounts[0].windows = [];
    item.accounts.reverse();
  }
  return {now, ...main, accounts:people.map((a,i)=>({...a,...main.accounts[i]})), _periods:data};
}
afterEach(() => { globalThis.fetch = originalFetch; invalidateAccounts(); runtime.clear(); });
after(() => runtime.close());

test("one initial read serves all four periods and never trusts per-period identity fields", async () => {
  const calls = [];
  globalThis.fetch = async url => { calls.push(argv(url)); return response(bundle("month")); };
  const [root, ...rows] = await Promise.all(["month",...periods].map(loadAccounts));
  assert.deepEqual(calls, [["--account-usage","month","--local-only","--all-periods"]]);
  for (const [i,p] of periods.entries()) {
    const view = sameScan(root,p);
    assert.equal(view,rows[i]);
    assert.equal(view,displayReport(p));
    assert.equal(view.accounts[0].id,id);
    assert.equal(view.accounts[0].windows, root.accounts[0].windows);
    assert.equal(view.accounts[0].label,"demo-0");
    assert.equal(view.accounts[1].models[0].input,(i+1)*10+1);
    assert.equal(view.accounts[0].daily[0].tokens,(i+1)*10);
    assert.equal(view.accounts[0].basis,p);
    assert.deepEqual(view.warnings,[p]);
    assert.equal(view.latest,i ? root.now-i:null);
    assert.ok(!("_periods" in view));
  }
  assert.doesNotMatch(localStorage.getItem("ql-active-codex-v1"),/fake|label|trace|models|_periods/);
  invalidateAccounts();
  assert.equal(sameScan(root,"7d"),null);
  assert.equal(displayReport("today"),null);
});

test("malformed overlays are discarded as a whole, with no cross-account use", async () => {
  const invalid = bundle("month");
  invalid._periods.today.accounts[0] = null;
  invalid._periods["7d"].accounts[0].id = id;
  invalid._periods["30d"].accounts[0].platform = "codex";
  globalThis.fetch = async () => response(invalid);
  const report = await loadAccounts("month");
  for (const p of periods.slice(0,3)) assert.equal(sameScan(report,p),null);
  assert.equal(displayReport("month"),report);
});

test("an older request and all of its waiters lose their account binding after a mutation", async () => {
  let finish;
  globalThis.fetch = () => new Promise(resolve => {finish = resolve;});
  const before = ["7d","month","today"].map(loadAccounts);
  invalidateAccounts();
  globalThis.fetch = async () => response(bundle("today"));
  const fresh = await loadAccounts("today");
  finish(response(bundle("7d")));
  assert.ok((await Promise.allSettled(before)).every(r => r.status === "rejected"));
  assert.equal(displayReport("month"),sameScan(fresh,"month"));
});

test("a local midnight expires the entire group even when the scan is only seconds old", async t => {
  t.mock.timers.enable({apis:["Date"],now:new Date(2026,11,26,23,59,56).getTime()});
  globalThis.fetch = async () => response(bundle("7d"));
  const root = await loadAccounts("7d");
  assert.ok(displayReport("month"));
  t.mock.timers.tick(6000);
  assert.equal(displayReport("today"),null);
  assert.equal(sameScan(root,"7d"),null);
});

test("all model-owner ranges share a single lazy request per usage generation", async () => {
  const usage = { ts: fixedDay };
  const calls = [];
  globalThis.fetch = async url => {
    calls.push(argv(url));
    return response(Object.fromEntries(ranges.map(period => [period,{period,rows:[{tokens:7}]}])));
  };
  const cache = tokenReports.owners;
  assert.equal(cache.peek(usage,"year"),undefined);
  await Promise.all(ranges.map(() => cache.load(usage)));
  for (const p of ranges) {
    await cache.load(usage);
    assert.equal(cache.peek(usage,p).period,p);
  }
  assert.deepEqual(calls,[["--token-usage","owners","ranges","--local-only"]]);
  await cache.load({...usage});
  assert.equal(calls.length,2);
});

test("slot prices follow their own period and never leak to edited ranges",async () => {
  const { slotSummary } = await runtime.load("src/lib/accountUsage.ts");
  const data=bundle("month");
  data.eligible=[{start:123,end:456,requests:2}];
  data.slotUsage={"123":{end:456,requests:2,tokens:2000000,cost:2}};
  data._periods["7d"].eligible=data.eligible;
  data._periods["7d"].slotUsage={"123":{end:456,requests:2,tokens:3,cost:null}};
  globalThis.fetch=async () => response(data);
  const root=await loadAccounts("month");
  assert.equal(slotSummary(root,123,456).tokens,2000000);
  assert.equal(slotSummary(root,123,455),undefined);
  assert.equal(slotSummary(root,124,456),undefined);
  assert.equal(slotSummary({...root,eligible:[{start:123,end:456,requests:3}]},123,456),undefined);
  assert.equal(slotSummary(sameScan(root,"7d"),123,456).tokens,3);
  assert.equal(sameScan(root,"today").slotUsage,undefined);
});
