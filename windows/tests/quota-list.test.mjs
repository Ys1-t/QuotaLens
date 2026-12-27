import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const originalFetch = globalThis.fetch;
const { quotaTracks, orderQuotaRows, nextReset, priorReading } = await runtime.load("src/lib/quotaList.ts");
const { isLow, validBalance, quickReport } = await runtime.load("src/lib/quickQuota.ts");
const { usagePlan } = await runtime.load("src/lib/desktopBackground.ts");
const { invalidateAccounts, loadAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { setAccountDisplay } = await runtime.load("src/lib/accountDisplay.ts");
const { default: AccountQuotas } = await runtime.load("src/pages/AccountQuotas.tsx");
const { default: AccountLinks } = await runtime.load("src/pages/AccountLinks.tsx");
const now = Math.floor(Date.now()/1000);
const pool = (key, remaining = 50, overrides = {}) => ({
  key, remaining, label: key, source: /^(gemini|3p)-/.test(key) ? "agy-cli" : "codex-cli", observedAt: now - 90, resetAt: now + 7200, history: [],
  sampleDrop: 10, sampleTokens: 1000, sampleCost: 12, reason: "", ...overrides
});
const row = (n, windows = [], props = {}) => ({
  id: n.toString(16).repeat(16), label: "local-account-" + n, plan: "Plus", platform: "codex",
  active: n === 1, models: [], daily: [], basis: "", windows, ...props
});
const accountRows = [row(1, [pool("short", 86), pool("weekly", 43)]), row(2, [pool("30d", 10)]),
  row(3, [pool("gemini-weekly", 68), pool("3p-5h", 47)], {platform:"antigravity"}), row(4)];
const report = { now, period:"7d", since: now - 6 * 86400, warnings:[], unassigned:[], accounts:accountRows, profiles:[] };
const markup = (component, props) => renderToStaticMarkup(createElement(component, props));
afterEach(() => {
  globalThis.fetch = originalFetch;
  invalidateAccounts();
  runtime.clear();
});
after(() => runtime.close());

test("Codex short window is paired once with the known long window, never added to it", () => {
  const short = pool("short"), week = pool("weekly"), monthly = pool("30d");
  assert.deepEqual(quotaTracks(row(1, [short, monthly])), [{family: "30d", short, long: monthly}]);
  assert.deepEqual(quotaTracks(row(1, [monthly, short, week])), [
    {family: "Codex", short, long: week}, {family: "30d", short: undefined, long: monthly}
  ]);
  assert.deepEqual(quotaTracks(row(1, [pool("future-pool")])), []);
});

test("Gemini, Claude/GPT and Argon do not borrow missing windows from each other", () => {
  const a = row(1, [pool("3p-5h"), pool("gemini-weekly"), pool("gemini-argon-weekly")], {platform:"antigravity"});
  assert.deepEqual(quotaTracks(a).map(t=>[t.family,t.short?.key,t.long?.key]),[
    ["Gemini",undefined,"gemini-weekly"], ["Claude / GPT","3p-5h",undefined], ["Argon",undefined,"gemini-argon-weekly"]
  ]);
});

test("only live balances from the selected pool lead the ranking, including a true zero", () => {
  const source = Object.freeze([
    row(1, [pool("weekly",100,{source:"cockpit-cache"})]),
    row(2, [pool("weekly",100,{resetAt:now})]),
    row(3, [pool("weekly",0)]), row(4, [pool("30d",100)]), row(5, [pool("weekly",28)]),
    row(6, [pool("weekly",96)]), row(7, [pool("weekly",28)]),
    row(8, [pool("weekly",99,{observedAt:now+60})])
  ]);
  const result=orderQuotaRows(source,"weekly",now,a=>a.label!=="local-account-6");
  assert.deepEqual(result.map(r=>Number(r.id[0])), [5,7,3,1,6,2,4,8]);
  assert.equal(orderQuotaRows(source,"default",now,()=>true),source);
});

test("the next reset is real, upcoming, visible, and ranked by the same rule as the row", () => {
  const soon = pool("short", 32, {resetAt:now+20,source:"cockpit"});
  const later = pool("weekly", 70, {resetAt:now+45});
  const earlier = pool("weekly", 2, {resetAt:now+30});
  assert.equal(nextReset([undefined,pool("weekly",1,{resetAt:null}),pool("short",0,{resetAt:now})],now),undefined);
  assert.equal(nextReset([later,soon],now),soon);
  const rows=[row(1,[soon,later]),row(2,[earlier]),row(3,[pool("new",100,{resetAt:now+1})])];
  assert.deepEqual(orderQuotaRows(rows,"reset",now,()=>true),[rows[1],rows[0],rows[2]]);
});

test("an old balance remains available for reference without a fresh low-quota alert", () => {
  const old=pool("weekly",1,{observedAt:now-3601});
  const fresh=pool("weekly",0,{observedAt:now-3600,source:undefined});
  const account=row(1,[fresh],{imported:true});
  assert.ok(validBalance(old, now));
  assert.ok(!isLow(old,now,20));
  assert.ok(!isLow(fresh,now,20));
  assert.ok(isLow({...fresh,source:"codex-cli"},now,20));
  assert.ok(priorReading(account,fresh,now,true));
  assert.ok(!isLow(fresh,now,20,true));
  assert.ok(isLow({...fresh,source:"codex-log"},now,20,true));
  assert.ok(quickReport({...report,accounts:[account]}).accounts[0].imported);
});

test("four visible accounts use a compact list, keeping cards, tray focus and hidden accounts available", async () => {
  globalThis.fetch=async()=>new Response(JSON.stringify(report));
  await loadAccounts("7d");
  const render = props => markup(AccountQuotas,{onCurve(){}, ...props});
  const page=render();
  assert.equal((page.match(/class="qv-entry /g)??[]).length,4);
  assert.match(page, /qv-sort/);
  assert.match(page, /\$51\.60/);
  assert.doesNotMatch(page, /\$103\.20/);
  runtime.pref("ql-quota-layout","cards");
  assert.match(render(), /class="qq-grid"/);
  runtime.pref("ql-quota-layout","list");
  assert.match(render({initialId:accountRows[1].id}), /class="qv-detail"/);
  setAccountDisplay(accountRows[3].id,{hidden:true});
  assert.doesNotMatch(render(), /local-account-4/);
  assert.match(render({showHidden:true}), /local-account-4/);
});

test("manual recovery only displays verified slot metrics and masks hidden aliases", () => {
  const id=accountRows[1].id, start=now-300, end=now-200;
  runtime.pref("aq-v1-"+id,{alias:"hidden-alias"});
  setAccountDisplay(id,{hidden:true});
  const data={...report,links:[{start:start-120,end:start-20,id,requests:1}],
    eligible:[{start,end,requests:2},{start:end,end:now,requests:5}],
    slotUsage:{[start]:{end,requests:2,tokens:3000000},[end]:{end:now,requests:99,tokens:888888888}}};
  const html=markup(AccountLinks,{data,busy:false,refresh(){}});
  assert.match(html,/Token 多的优先/);
  assert.match(html,/3(?:\.0+)?M Tokens/);
  assert.match(html,/已隐藏账号/);
  assert.doesNotMatch(html,/hidden-alias|local-account-2|888|889/);
});

test("a light overview does not repeat tool scans on focus, switching from a local scan promotes once", () => {
  const t=100000;
  assert.equal(usagePlan(true,0,false,t),"local");
  assert.equal(usagePlan(true,t,true,t+59000),undefined);
  assert.equal(usagePlan(true,t,true,t+60000),"local");
  assert.equal(usagePlan(false,t,true,t+1),"live");
  assert.equal(usagePlan(false,t,false,t+2),undefined);
  assert.equal(usagePlan(false,t,false,t+25000),"live");
  assert.equal(usagePlan(true,t,true,t-1),"local");
});

test("combined sort compares the lower live window, keeping partial, zero, cached and unrelated readings distinct", () => {
  const shared = row(1,[pool("short", 24), pool("weekly",98)]);
  const cases = [
    shared, row(2,[pool("short",60),pool("30d",55)]),
    row(3,[pool("short",0),pool("weekly",92)]),
    row(4,[pool("weekly",99)]), row(5,[pool("short",100,{source:"imported"}),pool("weekly",100,{source:"imported"})],{imported:true}),
    row(6,[pool("short",95),pool("weekly",100)]), row(7,[pool("short",74),pool("weekly",24)]),
    row(8,[pool("short",100),pool("weekly",90,{observedAt:now-3601})]),
    row(9,[pool("gemini-weekly",92),pool("3p-5h",70)],{platform:"antigravity"}),
  ];
  const info = new Map();
  const sorted = orderQuotaRows(cases,"headroom-codex",now,a=>a!==cases[5],info);
  assert.deepEqual(sorted.map(a=>Number(a.id[0])), [2,1,7,8,4,3,5,6,9]);
  assert.deepEqual([...info.values()].map(r=>r.state),["paired","paired","empty","partial","unknown","unknown","paired","partial","other"]);
  assert.equal(info.get(shared.id).limit.key,"short");
  orderQuotaRows(cases,"headroom-gemini",now,()=>true,info);
  assert.equal(info.get(cases[8].id).state,"partial");
  assert.equal(info.get(cases[8].id).limit.key,"gemini-weekly");
  orderQuotaRows(cases,"headroom-3p",now,()=>true,info);
  assert.equal(info.get(cases[8].id).limit.key,"3p-5h");
});

test("remembered comparison works with filtered data and safely defaults if the group disappears",async () => {
  globalThis.fetch=async()=>new Response(JSON.stringify(report));
  await loadAccounts("7d");
  runtime.pref("ql-quota-order","headroom-codex");
  assert.match(markup(AccountQuotas,{onCurve(){}}),/qv-compare/);
  runtime.pref("ql-quota-order","__proto__");
  assert.doesNotMatch(markup(AccountQuotas,{onCurve(){}}),/qv-compare/);
});
