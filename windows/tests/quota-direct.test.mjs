import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { antigravityReference } = await runtime.load("src/lib/antigravityAccountQuota.ts");
const { codexReference, nativeCodexValue } = await runtime.load("src/lib/codexAccountQuota.ts");
const { getRecentSnapshot, invalidateAccounts, loadAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { poolReadings } = await runtime.load("src/lib/accountCurve.ts");
const { projectAccountCurve } = await runtime.load("src/pages/quotaHistory/projection.ts");
const { guides, pathThrough, segments } = await runtime.load("src/pages/quotaHistory/trendGeometry.ts");
const { QuotaAmounts } = await runtime.load("src/ui/QuotaAmounts.tsx");
const { perform, actionState } = await runtime.load("src/lib/quotaActions.ts");
beforeEach(() => { runtime.clear(); invalidateAccounts(); });

const now = Math.floor(Date.now()/1000);
const agRef = "f".repeat(64);
const ag = { platform: "antigravity", providerRef: agRef, active: true, id: "a".repeat(16), label: "sensitive",
  plan: "AI Pro", windows: [{ key: "gemini-weekly", resetAt: now + 9000, observedAt: now-9, remaining:75.4923,
  sampleCost: 16.2370401, sampleDrop:13.5077, sampleTokens:25136633, reason:"", label:"Gemini", history:[],
  trace:[[now-9,75.4923]], traceSources:["antigravity-local"] }] };
const native = { account_id: agRef, available:true, updated:now-2 };
const win = { id:"antigravity-gemini-weekly", used_pct:24.50768, reset:now+9000 };
const snap = (...accounts) => ({ accounts, now, period:"7d", unassigned:[], warnings:[] });
const codex = { platform:"codex",id:"b".repeat(16), plan:"Pro 100", active:true,
  windows:[{key:"weekly",source:"codex-log",resetAt:now+1000,remaining:68,observedAt:now-12,reason:"",
    label:"week",sampleCost:358.9774576,sampleDrop:31,sampleTokens:309531058,history:[]}] };

test("dollar columns show total, used and remaining using the exact account and window", () => {
  const expected = [[codexReference(snap(codex), now).rows[0], ["$1,157.99","$370.56","$787.43"]],
    [antigravityReference(snap(ag), native, win, now).value, ["$120.21","$29.46","$90.75"]]];
  for (const [value,numbers] of expected) {
    assert.ok(Math.abs(value.full - value.spent - value.left) < 1e-7);
    const html = renderToStaticMarkup(createElement(QuotaAmounts,{value}));
    for (const text of numbers) assert.ok(html.includes(text), text);
  }
  const updated = antigravityReference(snap(ag),native,{...win,used_pct:40},now).value;
  assert.ok(Math.abs(updated.left - .6*updated.full) < 1e-7);
});

test("native Antigravity balances reject mixed identities, stale readings, missing or different windows", () => {
  for (const [s,q,w] of [[snap(ag,ag),native,win], [snap(ag),{...native,account_id:"b".repeat(64)},win],
      [snap(ag),{...native,stale:true},win], [snap(ag),native,{...win,id:"antigravity-3p-weekly"}],
      [snap(ag),native,{...win,reset:now+9999}], [snap(ag),native,{...win,reset:0}],
      [snap(ag),native,{...win,used_pct:101}], [snap(ag),native,{...win,usage_known:false}]] ) {
    assert.equal(antigravityReference(s,q,w,now).value,null);
  }
  const thirdParty = { ...ag, windows:[{...ag.windows[0],key:"3p-5h",sampleDrop:null,remaining:100,resetAt:null}] };
  const w = {id:"antigravity-3p-5h",used_pct:0, reset:null};
  const empty = antigravityReference(snap(thirdParty),native,w,now);
  assert.equal(empty.value,null);
  assert.match(empty.reason,/尚无额度降幅/);
  runtime.pref("aq-v1-"+ag.id,{manual:{"3p-5h":"18"}});
  assert.equal(antigravityReference(snap(thirdParty),native,w,now).value.full,18);
  assert.equal(antigravityReference(snap(thirdParty),{...native,updated:now+1},w,now).value,null);
  runtime.pref("aq-v1-"+ag.id,{manual:{"gemini-weekly":"150"}});
  assert.equal(antigravityReference(snap(ag),native,{...win,reset:now+9999},now).value,null);
});

test("an official Codex window only receives values from its exact attributed log sample", () => {
  const n = {pw:32,rw:now+1000,q_updated:now-12};
  assert.ok(nativeCodexValue(snap(codex),n,"weekly",now).full>1100);
  for(const change of [{q_updated:now-15},{q_updated:now-11},{pw_stale:true},{pw:23},{rw:now+1001}])
    assert.equal(nativeCodexValue(snap(codex),{...n,...change},"weekly",now),null);
  assert.equal(nativeCodexValue(snap({...codex,windows:[{...codex.windows[0],source:"cockpit"}]}),n,"weekly",now),null);
  const rounded = {...codex,windows:[{...codex.windows[0],key:"30d",remaining:0}]};
  assert.equal(nativeCodexValue(snap(rounded),{...n,monthly_quota:{remaining:0,reset:n.rw,below_one:true}},"30d",now),null);
  const month = { ...codex,windows:[{...codex.windows[0],key:"30d",resetAt:null,observedAt:now-8*86400}]};
  assert.equal(codexReference(snap(month),now).rows[0].validUntil,now+22*86400);
});

test("chart preserves every raw observation, breaks quickly reversed jumps and keeps them out of drops", () => {
  const trace = [100,32,32,100,32,100,99].map((v,i)=>[now-390+60*i,v]);
  const samples = poolReadings({...codex.windows[0],trace,traceSources:trace.map(()=>"cockpit")},now);
  const graph = projectAccountCurve(samples,"weekly",now-500);
  assert.equal(graph.hoverSamples.length,7);
  assert.ok(samples[1].fluctuation && samples[4].breakBefore);
  assert.equal(samples[1].source,"cockpit");
  assert.deepEqual(graph.dropEvents.map(d=>d.drop),[1]);
  const groups = segments(samples);
  assert.ok(groups.every(g=>Math.abs(g.at(-1).remaining-g[0].remaining)<2));
});

test("monotone guide retains real endpoints, stays bounded and never invents a rising segment", () => {
  const points = [100,98,96,82,82,82,40,4,0].map((remaining,i)=>({x:i*10,y:100-remaining,timestamp:i,remaining}));
  const smooth = guides(points);
  assert.equal(smooth[0],points[0]);
  assert.equal(smooth.at(-1),points.at(-1));
  assert.ok(smooth.length<points.length);
  const path = pathThrough(smooth);
  assert.ok(!/NaN|Infinity/.test(path));
  let y=points[0].y;
  for (const c of path.split("C").slice(1)) {
    const [,a,,b,,end]=c.split(" ").map(Number);
    assert.ok(y<=a && a<=end && y<=b && b<=end && end<=100);
    y=end;
  }
});

test("the quick panel receives no addresses, activity or trace for a verified active Antigravity account", async () => {
  const original=globalThis.fetch;
  try {
    globalThis.fetch=async()=>new Response(JSON.stringify(snap(ag,codex)));
    await loadAccounts("7d");
    const stored=localStorage.getItem("ql-active-ag-v1");
    assert.ok(stored.includes(agRef));
    assert.doesNotMatch(stored,/sensitive|trace|activity/);
    assert.equal(getRecentSnapshot("antigravity").accounts.length,2);
    invalidateAccounts();
    assert.equal(localStorage.getItem("ql-active-ag-v1"),null);
  } finally { globalThis.fetch=original; }
});

test("a double click issues only one action, with no automatic online fallback", async () => {
  const original=globalThis.fetch;
  const calls=[];
  try {
    globalThis.fetch=async url=>{
      const args=new URL(url,"https://test.invalid").searchParams.getAll("arg");
      calls.push(args);
      return new Response(JSON.stringify(args[1]==="quota"?{ok:false,error:"timeout"}:snap(ag,codex)));
    };
    await Promise.all([perform(["cache"]),perform(["cache"])]);
    assert.equal(actionState().failed,true);
    assert.deepEqual(calls,[["--account-usage","quota","cache"],["--account-usage","7d","--local-only","--all-periods"]]);
  } finally {globalThis.fetch=original;}
});
