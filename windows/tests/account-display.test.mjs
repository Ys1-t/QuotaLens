import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const originalFetch = globalThis.fetch;
const { ACCOUNT_DISPLAY_KEY, displayAccounts, getAccountDisplay, setAccountDisplay } =
  await runtime.load("src/lib/accountDisplay.ts");
const { invalidateAccounts, loadAccounts } = await runtime.load("src/lib/accountUsage.ts");
const { subscriptionTotals } = await runtime.load("src/lib/subscription.ts");
const { default: AccountQuotas } = await runtime.load("src/pages/AccountQuotas.tsx");
afterEach(() => {
  globalThis.fetch = originalFetch;
  invalidateAccounts();
  runtime.clear();
});
after(() => runtime.close());

const a = "a".repeat(16), b = "b".repeat(16), c = "c".repeat(16), d = "d".repeat(16);
const accounts = Object.freeze([a, b, c, d].map((id, i) => Object.freeze({
  id, platform: i % 2 ? "antigravity" : "codex", label: "fixture-" + i, plan: "Pro",
  active: !i, pendingLogin: i === 3, daily: [], windows: [], models: [{ cost: 4, input: 5, output: 6, requests: 1 }],
})));
const order = () => displayAccounts(accounts).map(a => a.id);

async function load(rows = accounts, profiles = []) {
  globalThis.fetch = async () => new Response(JSON.stringify({
    period: "7d", now: Math.floor(Date.now() / 1000), accounts: rows, unassigned: [], warnings: [],
    profiles, connectors: { codex: true, antigravity: true },
  }));
  await loadAccounts("7d");
}
const page = props => renderToStaticMarkup(createElement(AccountQuotas, { onCurve() {}, ...props }));

test("display order is stable within each group and source rows stay intact", () => {
  setAccountDisplay([d, b, d], { pinned: true });
  assert.deepEqual(order(), [b, d, a, c]);
  const previous = getAccountDisplay();
  setAccountDisplay([b, a], { hidden: true });
  assert.deepEqual(order(), [d, c]);
  assert.deepEqual(displayAccounts(accounts, previous).map(r => r.id), [b, d, a, c]);
  setAccountDisplay([b, a], { hidden: false });
  assert.deepEqual(order(), [b, d, a, c]);
  setAccountDisplay(d, { pinned: false });
  assert.deepEqual(order(), [b, a, c, d]);
  assert.deepEqual(accounts.map(r => r.id), [a, b, c, d]);
  assert.equal(displayAccounts(accounts)[0], accounts[1]);
});

test("display preferences persist only anonymous IDs and leave subscription totals unchanged", () => {
  for (const row of accounts) runtime.pref("aq-v1-" + row.id, { alias: "synthetic-alias", fee: "12" });
  const before = subscriptionTotals(accounts);
  setAccountDisplay([a, "someone@example.invalid", "user", b.toUpperCase(), b, "a".repeat(64)],
                    { pinned: true, hidden: true, alias: "sensitive" });
  assert.deepEqual(JSON.parse(localStorage.getItem(ACCOUNT_DISPLAY_KEY)), { pinned: [a, b], hidden: [a, b] });
  assert.equal(order().length, 2);
  assert.deepEqual(subscriptionTotals(accounts), before);
  assert.equal(before.fees, 48);
  assert.equal(JSON.parse(localStorage.getItem("aq-v1-" + a)).alias, "synthetic-alias");
});

test("malformed preferences cannot hide arbitrary accounts and a batch writes once", () => {
  runtime.pref(ACCOUNT_DISPLAY_KEY, null);
  assert.deepEqual(order(), [a, b, c, d]);
  runtime.pref(ACCOUNT_DISPLAY_KEY, { hidden: "all", pinned: [false, {}, null, d, d, "unmasked"] });
  assert.deepEqual(order(), [d, a, b, c]);
  const setItem = localStorage.setItem;
  let writes = 0;
  localStorage.setItem = (...args) => { writes++; setItem(...args); };
  try {
    setAccountDisplay([a, c], { pinned: true, hidden: true });
    setAccountDisplay([a, c], { hidden: true });
    setAccountDisplay("invalid", { pinned: true });
    assert.equal(writes, 1);
  } finally { localStorage.setItem = setItem; }
  assert.deepEqual(JSON.parse(localStorage.getItem(ACCOUNT_DISPLAY_KEY)), { pinned: [d, a, c], hidden: [a, c] });
});

test("tray links highlight the requested visible account first and cannot reveal hidden rows", async () => {
  await load();
  setAccountDisplay(b, { pinned: true });
  setAccountDisplay(c, { hidden: true });
  const ordinary = page({ initialId: c });
  assert.ok(ordinary.indexOf("fixture-1") < ordinary.indexOf("fixture-0"));
  assert.doesNotMatch(ordinary, /fixture-2|qq-target/);
  const focused = page({ initialId: d });
  assert.ok(focused.indexOf("fixture-3") < focused.indexOf("fixture-1"));
  assert.match(focused, /qq-target/);
  assert.match(focused, /连接 fixture-3/);
  assert.match(focused, /编辑 fixture-3 的备注和订阅/);
  const hidden = page({ initialId: a, showHidden: true });
  assert.match(hidden, /恢复显示 fixture-2/);
  assert.match(hidden, /费用和用量仍计入统计/);
  assert.doesNotMatch(hidden, /fixture-[013]/);
});

test("empty ledger and all-hidden ledger present different recovery actions", async () => {
  await load([]);
  assert.match(page(), /添加第一个账号/);
  invalidateAccounts();
  await load();
  setAccountDisplay([a, b, c, d], { hidden: true });
  const html = page();
  assert.match(html, /查看已隐藏账号/);
  assert.doesNotMatch(html, /添加第一个账号|fixture-/);
  assert.equal((page({ showHidden: true }).match(/恢复显示 fixture-/g) || []).length, 4);
});

test("editor-only sessions can use an independent Antigravity profile and no longer ask users to switch", async () => {
  const editor = { ...accounts[1], active:true, cliActive:false };
  const profiles = [{ profile:"1".repeat(16), id:b, platform:"antigravity" }];
  await load([editor],profiles);
  const html = page();
  assert.match(html,/编辑器/);
  assert.match(html,/独立登录/);
  assert.match(html,/通过独立登录刷新/);
  assert.match(html,/刷新 fixture-1 的额度/);
  assert.match(html,/可刷新 1 个/);
  assert.doesNotMatch(html,/选择「连接」|当前显示编辑器快照|切换到此账号/);
  await load([editor],[{profile:"2".repeat(16),id:b}]);
  const local = page();
  assert.match(local,/当前显示编辑器快照/);
  assert.match(local,/连接 fixture-1/);
  assert.doesNotMatch(local,/通过独立登录刷新/);
});

test("failed profiles retain readings, show actionable states and respect the first binding", async () => {
  const row = {...accounts[1],windows:[{
    key:"gemini-weekly",label:"Gemini",remaining:37,observedAt:Math.floor(Date.now()/1000)-10,
    resetAt:Math.floor(Date.now()/1000)+600, history:[],reason:"no samples",sampleTokens:0,
  }]};
  const primary = {profile:"7".repeat(16),platform:"antigravity",id:b};
  const failed = {...primary,profile:"6".repeat(16),error:"no_account"};
  await load([row],[primary,failed]);
  assert.doesNotMatch(page(),/需重连|上次刷新失败|重新连接/);
  for (const [error,status] of [["no_account","需重连"],["account_changed","需重连"],["invalid_profile","需重连"],
      ["unsupported_cli","需升级"],["request_failed","上次刷新失败"],["timeout","上次刷新失败"]]) {
    await load([row],[{...failed,error}]);
    const html = page();
    assert.ok(html.includes(status));
    assert.match(html,/37%/);
    assert.match(html,/上次读数/);
    assert.match(html,/通过独立登录刷新/);
    assert.match(html,/重试/);
    if (status==="需重连") assert.match(html,/重新连接/);
  }
  await load([{...row,active:true,cliActive:true}],[failed]);
  const dual=page();
  assert.match(dual,/通过官方 CLI 刷新当前账号/);
  assert.match(dual,/重新查询独立登录/);
  assert.match(dual,/重新连接/);
});

test("paused badges offer restoration without reconnecting or counting idle accounts as available, low or unlinked",async () => {
  const row={...accounts[1],windows:[{key:"gemini-weekly",remaining:5,observedAt:Math.floor(Date.now()/1000)-10,
    resetAt:Math.floor(Date.now()/1000)+600,history:[],source:"agy-cli",sampleTokens:0,reason:""}]};
  const binding={profile:"1".repeat(16),id:b,platform:"antigravity",paused:true,error:"invalid_profile"};
  await load([row],[binding]);
  const paused=page();
  assert.match(paused,/data-profile-paused="true"/);
  assert.match(paused,/qq-profile-toggle[^>]+data-state="paused"/);
  assert.match(paused,/恢复独立登录 · fixture-1/);
  assert.match(paused,/独立登录已暂停/);
  assert.match(paused,/上次读数/);
  assert.match(paused,/未连接 · 0/);
  assert.match(paused,/可刷新 · 0/);
  assert.match(paused,/已暂停 · 1/);
  assert.doesNotMatch(paused,/通过独立登录刷新|连接 fixture-1|重新连接|qq-low|需重连/);
  await load([{...row,active:true,cliActive:true}],[binding]);
  const local=page();
  assert.match(local,/通过官方 CLI 刷新当前账号/);
  assert.match(local,/可刷新 · 1/);
  assert.match(local,/qq-low/);
  assert.doesNotMatch(local,/重新查询独立登录|重新连接/);
  await load([row],[{...binding,paused:false,error:undefined}]);
  const enabled=page();
  assert.match(enabled,/qq-profile-toggle[^>]+data-state="active"/);
  assert.match(enabled,/暂停独立登录 · fixture-1/);
  assert.match(enabled,/通过独立登录刷新/);
  assert.match(enabled,/可刷新 · 1/);
});
