import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const env = await testRuntime();
const { perform, actionState } = await env.load("src/lib/quotaActions.ts");
const { invalidateAccounts } = await env.load("src/lib/accountUsage.ts");
const original = globalThis.fetch;
const calls = [], events = [];
window.dispatchEvent = event => {
  assert.equal(actionState().pending, undefined);
  events.push(event.type);
};
const reply = (action, changed = false) => ({
  ok: true, changed, recovery: { automatic: action === "on", platforms: [],
    added: changed ? 1 : 0, applied: action === "apply" }
});
function answer(callback) {
  globalThis.fetch = async uri => {
    const args = new URL(uri,"https://qa.invalid").searchParams.getAll("arg");
    calls.push(args);
    return new Response(JSON.stringify(await callback(args[3])));
  };
}
afterEach(() => { calls.length=0;events.length=0;globalThis.fetch=original;invalidateAccounts();env.clear(); });
after(() => env.close());

test("only an apply with actual changes invalidates account reports",async () => {
  answer(action=>reply(action));
  const version = actionState().version;
  for(const action of ["preview","on","off","apply"]){
    const receipt=await perform(["recover",action]);
    assert.equal(receipt.failed,false);
    assert.deepEqual(calls.at(-1),["--account-usage","quota","recover",action]);
    assert.equal(actionState().version,version);
  }
  assert.deepEqual(events,[]);
  answer(action=>reply(action,true));
  const result=await perform(["recover","apply"]);
  assert.equal(result.failed,false);
  assert.equal(actionState().version,version+1);
  assert.equal(calls.length,5);
  assert.deepEqual(events,["tokei:account-refresh"]);
});

test("recovery rejects unrecognized actions and malformed receipts", async () => {
  answer(()=>({ok:true,changed:true,recovery:{automatic:false,added:1,applied:true,platforms:[{}]}}));
  assert.equal(await perform(["recover","startup"]),undefined);
  assert.equal(await perform(["recover","apply","unknown.json"]),undefined);
  assert.equal(calls.length,0);
  assert.equal((await perform(["recover","apply"])).failed,true);
  assert.deepEqual(events,[]);
  assert.equal(actionState().pending,undefined);
});

test("a recovery request shares the single job gate and releases it on failure",async () => {
  let finish;
  answer(()=>new Promise(resolve=>{finish=resolve;}));
  const inFlight=perform(["recover","preview"]);
  assert.deepEqual(actionState().pending,["recover","preview"]);
  assert.equal(await perform(["recover","apply"]),undefined);
  assert.equal(await perform(["cache"]),undefined);
  finish({ok:false,error:"storage"});
  assert.equal((await inFlight).failed,true);
  assert.equal(calls.length,1);
  assert.equal(actionState().pending,undefined);
});

test("preview is cached only for the same snapshot and less than 45 seconds",async () => {
  const { savePreview, recentPreview } = await env.load("src/lib/recovery.ts");
  const data = { now: 10 };
  const report = { applied:false, platforms:[{issues:[]}] };
  savePreview(data,report,1000);
  assert.equal(recentPreview(data,45_999),report);
  assert.equal(recentPreview(data,46_000),undefined);
  assert.equal(recentPreview({...data},1001),undefined);
  assert.equal(recentPreview(data,999),undefined);
  savePreview(data,{...report,applied:true},2000);
  assert.equal(recentPreview(data,2002),undefined);
  savePreview(data,{...report,platforms:[{issues:["busy"]}]},3000);
  assert.equal(recentPreview(data,3002),undefined);
  savePreview(data,report,4000);
  savePreview(data);
  assert.equal(recentPreview(data,4002),undefined);
});

test("retraction-only repairs refresh the report and malformed account IDs cannot be rendered",async () => {
  const account = {id:"bad-id", readings:0,owners:0,conflicts:0,existing:3,first:null,last:null,pools:{}};
  const row = {platform:"codex",matched:1,unmatched:0,issues:[],readings:0,requests:0,owners:0,existing:3,
    conflicts:1,revoked:1,accounts:[account]};
  answer(action=>({ok:true,changed:action==="apply",recovery:{automatic:true,platforms:[row],
    added:0,revoked:1,applied:action==="apply"}}));
  assert.equal((await perform(["recover","preview"])).failed,true);
  account.id="1".repeat(16);
  assert.equal((await perform(["recover","preview"])).failed,false);
  assert.deepEqual(events,[]);
  assert.equal((await perform(["recover","apply"])).failed,false);
  assert.deepEqual(events,["tokei:account-refresh"]);
});

test("a background change racing with a preview is delivered once after release",async () => {
  const { watchAccountUpdates } = await env.load("src/lib/desktopBackground.ts");
  const watcher = watchAccountUpdates();
  let finish;
  answer(action=>new Promise(resolve=>{ finish = () => resolve(reply(action)); }));
  try {
    const request=perform(["recover","preview"]);
    watcher.changed();watcher.changed();
    assert.deepEqual(events,[]);
    finish();
    await request;
    assert.deepEqual(events,["tokei:account-refresh"]);
  } finally { watcher.stop(); }
});

test("racing background and explicit changes trigger a single reload, including empty apply",async () => {
  const { watchAccountUpdates } = await env.load("src/lib/desktopBackground.ts");
  const watcher = watchAccountUpdates();
  try {
    for (const changed of [true,false]) {
      events.length=0;
      let finish;
      answer(action=>new Promise(resolve=>{finish=()=>resolve(reply(action,changed));}));
      const job=perform(["recover","apply"]);
      watcher.changed();
      finish();
      await job;
      assert.deepEqual(events,["tokei:account-refresh"]);
    }
  } finally { watcher.stop(); }
});
