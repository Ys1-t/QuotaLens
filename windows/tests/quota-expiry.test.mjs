import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { onQuotaExpiry } = await runtime.load("src/lib/quotaExpiry.ts");
const { nextTrayQuotaReset, trayQuotaTooltip } = await runtime.load("src/lib/trayQuota.ts");
const { QuotaRow } = await runtime.load("src/ui/kit.tsx");
const { Theme } = await runtime.load("src/ui/theme.ts");
afterEach(() => runtime.clear());
after(() => runtime.close());

const epoch = 1_700_000_000;
function clock(t) {
  let now = epoch * 1000 + 250;
  const timers = new Map(), handlers = new Map();
  const oldNow = Date.now, original = {...window}, doc = globalThis.document;
  const events = {
    addEventListener: (name,fn) => handlers.set(name,fn),
    removeEventListener: (name,fn) => { if (handlers.get(name)===fn) handlers.delete(name); },
  };
  Date.now = () => now;
  globalThis.document = events;
  let id = 0;
  Object.assign(window, events, {
    setTimeout: (fn,delay) => { timers.set(++id,{fn,delay}); return id; },
    clearTimeout: id => timers.delete(id),
  });
  t.after(() => {
    Date.now = oldNow;
    if (doc===undefined) delete globalThis.document; else globalThis.document=doc;
    delete window.setTimeout;
    delete window.clearTimeout;
    Object.assign(window,original);
    assert.equal(timers.size,0,"remaining deadlines");
    assert.equal(handlers.size,0,"remaining wake-up hooks");
  });
  return {
    delay() {
      assert.equal(timers.size,1);
      return [...timers.values()][0].delay;
    },
    fire(ms) {
      now=ms;
      assert.equal(timers.size,1);
      const [id,timer]=[...timers][0];
      timers.delete(id);
      timer.fn();
    },
    focus(ms) {
      now=ms;
      handlers.get("focus")?.();
    },
  };
}

test("tool rows and tray share one deadline and release their listeners on cancellation", t => {
  const c=clock(t), fired=[];
  for (const invalid of [null,undefined,NaN,Infinity,"123",0,-1]) {
    onQuotaExpiry(invalid,()=>assert.fail("invalid deadline"));
  }
  const cancel=onQuotaExpiry(epoch+4,()=>assert.fail("unmounted"));
  onQuotaExpiry(epoch+2,()=>fired.push("tool"));
  onQuotaExpiry(epoch+2,()=>fired.push("tray"));
  assert.equal(c.delay(),1750);
  c.fire((epoch+2)*1000-1);
  assert.deepEqual(fired,[]);
  assert.equal(c.delay(),1);
  c.fire((epoch+2)*1000);
  assert.deepEqual(fired,["tool","tray"]);
  assert.equal(c.delay(),2000);
  cancel();
  cancel();
});

test("long deadlines re-arm safely and waking the window expires overdue rows", t => {
  const c=clock(t);
  let fired=0;
  onQuotaExpiry(epoch+30*86400,()=>fired++);
  const bound=c.delay();
  assert.ok(bound>0 && bound<2**31);
  c.fire(epoch*1000+250+bound);
  assert.equal(fired,0);
  assert.equal(c.delay(),30*86400*1000-250-bound);
  c.focus((epoch+31*86400)*1000);
  assert.equal(fired,1);
});

test("fixed usage expires without another collection and skips disabled, unknown and token entries", t => {
  const c=clock(t);
  const usage={
    claude:{q5:25,q5_reset:epoch+5,q7:40,q7_reset:epoch+1},
    codex:{pw:0,rw:epoch+2},
    antigravity:{available:true,windows:[
      {id:"antigravity-gemini-weekly",used_pct:13,usage_known:false,reset:epoch+1},
    ]},
  };
  runtime.pref("menuBarQuotaAntigravityGeminiWeek",true);
  runtime.pref("menuBarContent","tokens");
  assert.equal(nextTrayQuotaReset(usage),undefined);
  runtime.pref("menuBarContent","quota");
  const tips=[];
  const paint=()=>{
    onQuotaExpiry(nextTrayQuotaReset(usage),paint);
    tips.push(trayQuotaTooltip(usage));
  };
  paint();
  assert.equal(c.delay(),1750);
  assert.match(tips[0],/Claude 5h 75% · Codex 周 100%/);
  c.fire((epoch+2)*1000);
  assert.match(tips[1],/Claude 5h 75% · Codex 周 —/);
  assert.equal(c.delay(),3000);
  c.fire((epoch+5)*1000);
  assert.match(tips[2],/Claude 5h — · Codex 周 —/);
  assert.equal(nextTrayQuotaReset(usage),undefined);
});

test("a just-expired QuotaRow also hides numeric details even without a stale flag", t => {
  const c=clock(t);
  const row=()=>renderToStaticMarkup(createElement(QuotaRow,{
    title:"Test", pct:83, detail:"83 / 100", tint:Theme.codex, reset:epoch+1, stale:false,
  }));
  assert.match(row(),/83%/);
  c.focus((epoch+1)*1000);
  assert.match(row(),/已重置/);
  assert.doesNotMatch(row(),/83%|83 \/ 100/);
});
