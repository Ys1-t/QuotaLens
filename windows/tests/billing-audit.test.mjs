import assert from "node:assert/strict";
import {test, after} from "node:test";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {testRuntime} from "./runtime.mjs";

const t=await testRuntime();
after(()=>t.close());
const {codexBilling}=await t.load("src/lib/codexBilling.ts");
const {AuditResults}=await t.load("src/cards/UsageAudit.tsx");
const {currentExtras}=await t.load("src/lib/quotaActions.ts");
const tier={tier:"fast",requests:5, cost:1.64, pin:16,pcr:.8,pout:80,fallback:false};
const row={in:50000,cr:50000,out:10000,reason:6700,cost:1.64,standard_cost:.82,standard_rates:[8,.4,40],service_tiers:[tier]};
const totals={in:50000,cached:50000,out:10000,cost:1.64,reason:6700,models:[row]};
test("standard price for an identical token mix counts cache and reasoning once",()=>{
  assert.deepEqual(codexBilling(totals),{base:.82,cost:1.64,requests:5,fast:5,long:0});
  for(const change of [{service_tiers:[]},{standard_cost:.83},{pref:"other"},{requests:4},
    {service_tiers:[{...tier,fallback:true}]},{service_tiers:[{...tier,tier:"unknown"}]}]) {
    assert.equal(codexBilling({...totals,models:[{...row,...change}]}),null);
  }
  for(const delta of [{cost:1.65},{cached:0},{in:100000},{out:16700}])
    assert.equal(codexBilling({...totals,...delta}),null);
});
test("audit uses matching file deltas, keeps zero distinct from inaccessible",()=>{
  const local={files:3,requests:5,tokens:98000,lastAt:1800000500};
  const cockpit={files:2,requests:2,tokens:56000,lastAt:1800000400};
  const shared={files:1,local:{...local,tokens:15000},cockpit:{...cockpit,tokens:54000},deltaTokens:-39000,deltaRequests:-1};
  const render=data=>renderToStaticMarkup(createElement(AuditResults,{tokens:local.tokens,
    row:{local,now:1800001000,start:1800000000,end:1800001000,...data}}));
  assert.doesNotMatch(render({reason:"cache"}),/<table/);
  assert.match(render({reason:"unavailable"}),/98K/);
  assert.doesNotMatch(render({reason:"unavailable"}),/cm-delta/);
  const diff=render({available:true,reason:"scope",shared,cockpit});
  assert.match(diff,/-39,000 Token/);
  assert.match(diff,/-39K Token/);
  const after=render({available:true,reason:null,shared:{...shared,matches:{
    matchedRequests:2,matchedTokens:1000,localAfterRequests:1,localAfterTokens:5000,localAfterFiles:1}},cockpit});
  assert.match(after,/-44K Token/);
  assert.match(after,/晚于 Cockpit/);
  assert.match(diff,/共同文件/);
  assert.doesNotMatch(diff,/42,000 Token/);
  assert.match(render({available:true,reason:null,shared:{...shared,deltaTokens:0},cockpit}),/>0 Token/);
});
test("unverified query is short-lived and invalidated by CLI identity switches",()=>{
  const a={id:"aa",platform:"codex",active:true,cliActive:true};
  const now=200000, report={now,accounts:[a]};
  const reading={key:"weekly",remaining:.4,observedAt:now-10,resetAt:now+30};
  const state={transient:[reading],transientContext:JSON.stringify([["codex","aa",true,true]])};
  assert.equal(currentExtras(state,report,now).length,1);
  assert.equal(currentExtras(state,report,now+30).length,0);
  assert.equal(currentExtras(state,{now,accounts:[{...a,id:"bb"}]},now).length,0);
  for(const change of [{remaining:101},{remaining:-1},{observedAt:now+1},{observedAt:now-3601,resetAt:null}])
    assert.equal(currentExtras({...state,transient:[{...reading,...change}]},report,now).length,0);
});
