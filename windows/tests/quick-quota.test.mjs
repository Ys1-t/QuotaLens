import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { quickReport, quickRows, quickValue, isLow, validBalance, threshold } = await runtime.load("src/lib/quickQuota.ts");
const { lightBackground, accountTooltip, nextScan, TOOLTIP_KEY, LIGHT_KEY } = await runtime.load("src/lib/desktopBackground.ts");
const { setAccountDisplay, getAccountDisplay } = await runtime.load("src/lib/accountDisplay.ts");
const { poolValue } = await runtime.load("src/lib/accountUsage.ts");
afterEach(() => runtime.clear());
after(() => runtime.close());

const now = 2_000_000;
const window = { key: "weekly", remaining: 10, observedAt: now - 40, resetAt: now + 250,
  sampleDrop: 20, sampleTokens: 350, sampleCost: 30, source: "codex-cli" };
const account = (i, attrs = {}) => ({ id: i.toString(16).padStart(16, "0"), platform: "codex",
  plan: "Pro", active: false, windows: [window], ...attrs });

test("tray keeps pinned order and suppresses hidden and unverified accounts", () => {
  const accounts = [account(1), account(2, {active:true}), account(3, {connected:true}),
    account(4, {pendingLogin:true}), account(5, {active:true})];
  setAccountDisplay([accounts[0].id,accounts[3].id], {pinned:true});
  setAccountDisplay(accounts[4].id, {hidden:true});
  const rows = quickRows({now, accounts}, getAccountDisplay(), now, 10);
  assert.deepEqual(rows.map(a=>a.id),accounts.slice(0,3).map(a=>a.id));
  assert.deepEqual(rows.map(a=>a.low),[false,true,true]);
  assert.equal(accounts.length, 5);
});

test("zero remains a valid balance, and imported data cannot trigger the low filter", () => {
  const empty = {...window, remaining:0};
  assert.ok(validBalance(empty,now));
  assert.ok(isLow(empty,now,10));
  assert.equal(quickValue(account(1),empty,now,{}).left,0);
  for (const source of [undefined,"imported","cockpit-cache","cockpit","agy-cli","antigravity-local"]) {
    assert.ok(!isLow({...empty,source},now,20));
  }
  assert.ok(!isLow(empty,now,0));
});

test("tray includes verified independent Antigravity accounts and distinguishes editor and profile state", () => {
  const a = account(1,{platform:"antigravity",label:"private",windows:[{...window,source:"agy-cli"}]});
  const editor = account(2,{platform:"antigravity",active:true,cliActive:false});
  const history = account(3,{platform:"antigravity"});
  const failed = account(4,{platform:"antigravity"});
  const report = quickReport({now,accounts:[a,editor,history,failed],profiles:[
    {id:a.id,platform:"antigravity",profile:"1".repeat(16)},
    {id:editor.id,platform:"antigravity",profile:"2".repeat(16)},
    {id:history.id,profile:"3".repeat(16)},
    {id:failed.id,platform:"antigravity",profile:"4".repeat(16),error:"invalid_profile"},
  ]});
  assert.doesNotMatch(JSON.stringify(report),/private|1111111111111111/);
  const rows=quickRows(report,getAccountDisplay(),now,10);
  assert.deepEqual(rows.filter(r=>r.live).map(r=>r.id),[editor.id,a.id,failed.id]);
  assert.equal(rows[0].connected,true);
  assert.equal(rows[0].cliActive,false);
  assert.equal(rows.find(r=>r.id===history.id).connected,false);
  assert.equal(rows.find(r=>r.id===failed.id).low,false);
});

test("paused profiles are excluded from frequent and low views even when pinned, without hiding current work", () => {
  const idle=account(6),current=account(7,{platform:"antigravity",active:true,cliActive:true});
  setAccountDisplay(idle.id,{pinned:true});
  const report=quickReport({now,accounts:[idle,current],profiles:[
    {profile:"1".repeat(16),id:idle.id,paused:true,error:"no_account"},
    {profile:"2".repeat(16),id:current.id,platform:"antigravity",paused:true,error:"timeout"},
  ]});
  assert.deepEqual(report.accounts.map(r=>[r.connected,r.profilePaused,r.profileError]),
    [[false,true,undefined],[false,true,undefined]]);
  // A stale preview must not override a known pause.
  report.accounts[0].connected=true;
  const rows=quickRows(report,getAccountDisplay(),now,20);
  assert.deepEqual(rows.map(r=>r.id),[idle.id,current.id]);
  assert.deepEqual(rows.filter(r=>r.frequent).map(r=>r.id),[current.id]);
  assert.deepEqual(rows.filter(r=>r.low).map(r=>r.id),[current.id]);
  assert.equal(rows[0].readings.length,1);
});

test("clock shifts, missing dates and invalid numbers cannot revive a quota", () => {
  const manual = {manual:{weekly:"900"}};
  for (const bad of [{expired:true},{observedAt:now+1},{observedAt:null},{observedAt:0},
    {resetAt:now},{resetAt:null,observedAt:now-604800},{remaining:null},{remaining:-1},
    {remaining:101},{remaining:NaN},{remaining:Infinity}]) {
    const w = {...window,...bad};
    assert.equal(validBalance(w,now),false);
    assert.equal(quickValue(account(1),w,now,manual),null);
    assert.equal(poolValue("codex",w,now,"900"),null);
  }
});

test("the quick view drops future samples and uses the earlier validity boundary", () => {
  const row = (w, recorded = now) => quickRows({
    now: recorded, accounts:[account(1,{active:true,windows:[{...window,...w}]})],
  },getAccountDisplay(),now,20)[0];
  for(const delta of [
    {validUntil: now}, {resetAt: now,validUntil:now+5}, {validUntil:"not a date"},
    {resetAt: null,validUntil:now-1}, {observedAt:now+1},
  ]) {
    const reading = row(delta);
    assert.equal(reading.readings.length, 0);
    assert.equal(reading.low, false);
    assert.equal(quickValue(reading,reading.windows[0],now,{manual:{weekly:"85"}}), null);
  }
  assert.equal(row({observedAt:now-1},now-10).readings.length,0);
  assert.equal(row({validUntil:now+1}).low,true);
});

test("quick windows identify source, sample time, reset and manual versus estimated values",async () => {
  const { QuickBalances } = await runtime.load("src/pages/QuickPanel.tsx");
  const render = (sample, prefs = {}, extra = {}) => {
    const [row] = quickRows({now, accounts:[account(1,{active:true,imported:true,...extra,
      windows:[{...window,...sample}]})]},getAccountDisplay(),now,20);
    return renderToStaticMarkup(createElement(QuickBalances,{row,now,prefs,limit:20}));
  };
  const observedAt = now-1500;
  const at = new Date(1000*observedAt);
  const expectedTime = [at.getHours(),at.getMinutes()].map(v=>String(v).padStart(2,"0")).join(":");
  const fresh = render({observedAt,remaining:93.869883});
  assert.match(fresh,/93\.87%/);
  assert.match(fresh,/Codex CLI/);
  assert.match(fresh,/采样 /);
  assert.ok(fresh.includes(expectedTime));
  assert.match(fresh,/满额估值/);
  assert.doesNotMatch(fresh,/上次读数|历史导入/);
  for(const source of ["imported","cockpit-live",undefined]){
    const old = render({source,resetAt:null,validUntil:now+100},{manual:{weekly:"85"}});
    assert.match(old,/历史导入/);
    assert.match(old,/上次读数/);
    assert.match(old,/未提供重置时间/);
    assert.match(old,/手填参照/);
    assert.doesNotMatch(old,/qp-low|满额估值|\d:\d\d 重置/);
  }
  assert.match(render({remaining:0.004}),/&lt;0\.01%/);
  assert.match(render({remaining:99.996}),/&gt;99\.99%/);
  assert.match(render({observedAt:now-3601}),/上次读数/);
  assert.doesNotMatch(render({validUntil:now},{manual:{weekly:"85"}}),/%|手填参照/);
});

test("5-hour and weekly budgets do not share dollar references", () => {
  const row = account(1);
  const prefs = {manual:{short:"85"}};
  assert.equal(quickValue(row,window,now,prefs).full,150);
  assert.equal(quickValue(row,{...window,key:"short"},now,prefs).full,85);
  assert.equal(quickValue(row,{...window,reason:"insufficient"},now,prefs),null);
  assert.equal(quickValue(row,{...window,sampleDrop:undefined,sampleCost:null},now,prefs),null);
});

test("threshold accepts only the offered settings, including disabled", () => {
  assert.deepEqual([0,10,20,30,50,-1,"0",NaN,null].map(threshold),[0,10,20,30,20,20,20,20,20]);
  assert.ok(!isLow(window,now,0));
  assert.ok(isLow(window,now,10));
  assert.ok(!isLow({...window,remaining:10.1},now,10));
});

test("a hidden lightweight main panel never schedules a full tool scan", () => {
  assert.equal(lightBackground(),true);
  assert.equal(nextScan(true,true,true),null);
  assert.equal(nextScan(false,true,true),null);
  assert.equal(nextScan(false,false,true),60000);
  assert.equal(nextScan(true,true,false),30000);
  assert.equal(nextScan(true,true,false,false,true),60000);
  assert.equal(nextScan(true,false,false,false,true),30000);
  assert.equal(nextScan(true,true,false,true,true),30000);
  assert.equal(nextScan(false,false,false,true),30000);
  runtime.pref(LIGHT_KEY,false);
  assert.equal(lightBackground(),false);
});

test("a cold subscription page only needs one initial tool collection", async () => {
  const {initialUsage} = await runtime.load("src/lib/usagePreview.ts");
  const calls=[];
  await initialUsage(Promise.resolve(),async()=>null, async args=>{calls.push(args);return {};},
    ()=>assert.fail("redundant local preview"),false);
  assert.deepEqual(calls,[["--json","--no-sync-snapshot"]]);
});

test("the previous token tooltip choice survives the upgrade until explicitly changed", () => {
  assert.equal(accountTooltip(),true);
  runtime.pref("menuBarContent","tokens");
  assert.equal(accountTooltip(),false);
  runtime.pref(TOOLTIP_KEY,true);
  assert.equal(accountTooltip(),true);
});

test("subscription-only boot defaults match every synchronized card", async () => {
  const { CARDS } = await runtime.load("src/cards/registry.ts");
  const { CARD_CONFIG_KEYS,cardShown } = await runtime.load("src/pages/settings/collectorConfig.ts");
  for (const key of Object.keys(CARD_CONFIG_KEYS)) {
    const spec = CARDS.find(s=>s.visibleKey===key);
    assert.ok(spec,key);
    assert.equal(cardShown(key), spec.visibleDefault, key);
    runtime.pref(key,!spec.visibleDefault);
    assert.equal(cardShown(key),!spec.visibleDefault,key);
  }
});
