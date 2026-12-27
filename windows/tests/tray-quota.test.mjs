import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { trayQuotaMetrics, trayQuotaTooltip } = await runtime.load("src/lib/trayQuota.ts");
afterEach(() => runtime.clear());
after(() => runtime.close());

test("tray balances keep fractional remaining quota instead of rounding to empty or full", () => {
  for (const [used, expected] of [
    [100, "0%"], [99.996, "<0.01%"], [99.6, "0.4%"], [0.004, ">99.99%"], [0, "100%"],
  ]) {
    assert.equal(trayQuotaTooltip({codex:{pw:used}}),"QuotaLens · Codex 周 "+expected);
  }
  runtime.pref("menuBarQuotaAntigravityGeminiWeek",true);
  const ag = usage_known => ({antigravity:{available:true,windows:[
    {id:"antigravity-gemini-weekly",used_pct:6.130117,usage_known},
  ]}});
  assert.match(trayQuotaTooltip(ag(true)),/93\.87%/);
  assert.equal(trayQuotaTooltip(ag(false)),"QuotaLens");
  for (const value of [NaN,Infinity,null,-1,101,"0"]) {
    assert.equal(trayQuotaTooltip({claude:{q5:value},codex:{pw:value}}),"QuotaLens");
  }
});

test("tray checks Unix seconds at display time even when a cached window was fresh on collection", () => {
  const now = Math.floor(Date.now()/1000);
  runtime.pref("menuBarQuotaAntigravityGeminiWeek",true);
  const sample = {
    claude:{q5:8,q5_stale:false,q5_reset:now},
    codex:{pw:7,rw:now-60},
    antigravity:{available:true,stale:false,windows:[
      {id:"antigravity-gemini-weekly",used_pct:5,reset:now-1},
    ]},
  };
  assert.deepEqual(trayQuotaMetrics(sample).map(m=>[m.value,m.stale]),[
    ["—",true],["—",true],["—",true],
  ]);
  assert.doesNotMatch(trayQuotaTooltip(sample),/%/);
  sample.claude.q5_reset=now+300;
  sample.claude.q5_stale=true;
  sample.codex.rw=now+300;
  assert.match(trayQuotaTooltip(sample),/Claude 5h 上次读数 92% · Codex 周 93%/);
});

test("legacy Grok placeholders do not become a full balance", () => {
  runtime.pref("menuBarQuotaGrok",true);
  assert.equal(trayQuotaTooltip({grok:{pct:0,stale:true,reset:null}}),"QuotaLens");
  assert.equal(trayQuotaTooltip({grok:{pct:0,stale:false,reset:null}}),"QuotaLens · Grok 100%");
});

test("the longer percentage and stale labels never split a Windows tooltip", () => {
  for (const key of ["ClaudeWeek","ClaudeFable","Codex5h","Kimi5h","KimiSubscription","Grok"]) {
    runtime.pref("menuBarQuota"+key,true);
  }
  const text = trayQuotaTooltip({
    claude:{q5:99.996,q7:99.996,qf:99.996,q5_stale:true,q7_stale:true,qf_stale:true},
    codex:{p5:99.996,pw:99.996,p5_stale:true,pw_stale:true},
    kimicode:{p5:99.996,pw:99.996,p5_stale:true,pw_stale:true},
    grok:{pct:99.996,stale:true},
  });
  assert.ok(text.length <= 127,text);
  assert.match(text,/<0\.01% · \+\d+$/);
});
