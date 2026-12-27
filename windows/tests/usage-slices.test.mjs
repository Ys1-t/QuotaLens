import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { usageAt, byUsage, intervalAccounts } = await runtime.load("src/lib/usageSlices.ts");
const { default: UsageBreakdown } = await runtime.load("src/pages/UsageBreakdown.tsx");
after(() => runtime.close());

const day = "2026-01-23", early = day+"T02", late = day+"T20";
const point = (day,requests,tokens,cost,unknown=0) => ({day,requests,tokens,cost,unknown});
function sample() {
  const a = {id:"a", platform:"codex", label:"Primary", daily:[point(early,2,2200,1),point(late,1,1100,0,1)]};
  const b = {id:"b", platform:"antigravity", label:"Second", daily:[point(late,1,11000000,4)]};
  const h = {id:"private-id", platform:"codex", label:"hidden-name", daily:[point(early,1,800,20)]};
  const accounts = [a,b,h];
  const unassigned = [{platform:"codex", daily:[point(early,1,500,.5)]}];
  const slices = {
    a:{[early]:{"shared":[2,2000,1600,200,1,0]},[late]:{"shared":[1,1000,800,100,0,1]}},
    b:{[late]:{"shared":[1,10000000,900000,1000000,4,0]}},
    "private-id":{[early]:{"unique-hidden":[1,700,500,100,20,0]}},
    codex:{[early]:{"shared":[1,480,80,20,.5,0]}}
  };
  return {data:{accounts,unassigned,_slices:slices},visible:[a,b]};
}
test("day rollup and hour drill-down use the same sparse series without counting cached input twice",()=>{
  const {data,visible}=sample();
  const {accounts,models,total,complete}=usageAt(data,"all",visible,day);
  assert.ok(complete);
  assert.deepEqual([total.tokens,total.requests,total.cost,total.unknown],[11004600,6,25.5,1]);
  assert.equal(accounts.length,4);
  const first=accounts[0].parts[0];
  assert.deepEqual([first.input,first.cached,first.output,first.tokens,first.cost,first.unknown],[3000,2400,300,3300,1,1]);
  assert.equal(models.length,3);
  assert.equal(models[0].tokens,3800);
  assert.equal(models[0].parts[1].unassigned,true);
  assert.equal(models[1].platform,"antigravity");
  assert.doesNotMatch(JSON.stringify({accounts,models}),/private-id|unique-hidden|hidden-name/);
  assert.ok(models.sort(byUsage("cost"))[0].hidden);
  assert.equal(accounts.sort(byUsage("tokens"))[0].account.id,"b");
  assert.equal(usageAt(data,"codex",visible,early).total.tokens,3500);
  assert.equal(usageAt(data,"antigravity",visible,early).total.requests,0);
  assert.equal(usageAt(data,"all",visible,day+"T00").total.cost,0);
  data.accounts[0].daily=[point(day,3,3300,1,1)];
  assert.equal(usageAt(data,"codex",visible,day).accounts[0].parts[0].tokens,3300);
});

test("absent, incomplete or malformed model values keep the daily total but do not get projected",()=>{
  for (const bad of [null, {},{x:[1,1100,30,10,0,1]},{x:[1,1000,1100,100,0,1]},
      {x:[1,1000,10,100,.4,1]},{x:[1,1000,10,100,0,0]},{x:[1,1000,NaN,100,0,1]}]) {
    const {data,visible}=sample();
    data._slices.a[late]=bad;
    const result=usageAt(data,"all",visible,day);
    assert.equal(result.complete,false);
    assert.equal(result.accounts[0].tokens,3300);
    assert.equal(result.accounts[0].parts,undefined);
    assert.deepEqual(result.models,[]);
    assert.ok(usageAt(data,"all",visible,early).complete);
  }
});

test("a routed model label stays unclassified, prototype-like IDs cannot modify a collection",()=>{
  const {data,visible}=sample();
  data._slices.a[early]=JSON.parse('{"group/private-test":[1,1000,300,100,0.5,0],"__proto__":[1,1000,800,100,0.5,0]}');
  const result=usageAt(data,"codex",visible,early);
  assert.ok(result.complete);
  assert.doesNotMatch(JSON.stringify(result.models),/private-test|__proto__/);
  assert.equal(result.accounts[0].parts[0].tokens,2200);
});

test("visible totals use compact units, unknown prices are explicit, no hidden names reach the DOM",()=>{
  const {data,visible}=sample();
  const display = () => renderToStaticMarkup(createElement(UsageBreakdown,{
    snapshot:data,platform:"all",visible,metric:"tokens",stamp:day,stamps:[day],setMetric(){},choose(){},close(){},details(){},showUnassigned(){}
  }));
  const html=display();
  assert.match(html,/11(?:\.0+)?M Tokens/);
  assert.match(html,/缺少单价/);
  assert.match(html,/已隐藏账号/);
  assert.match(html,/按模型/);
  assert.doesNotMatch(html,/private-id|unique-hidden|hidden-name/);
  delete data._slices;
  assert.match(display(),/仅保留已确认的账号合计/);
  assert.doesNotMatch(display(),/按模型/);
});

test("a failed local reader is scoped to its provider and never rendered as confirmed zero",async()=>{
  const {default:Overview}=await runtime.load("src/pages/AccountOverview.tsx");
  const {incompleteUsage}=await runtime.load("src/lib/accountUsage.ts");
  const now=Math.floor(Date.now()/1000);
  const snapshot={accounts:[],unassigned:[],warnings:[],since:now-100,now,period:"month",incomplete:["codex"]};
  assert.deepEqual(incompleteUsage(snapshot,"antigravity"),[]);
  const render=platform=>renderToStaticMarkup(createElement(Overview,{snapshot,platform,accounts:[],unassigned:[],ranges:{month:"month"}}));
  const page=render("all");
  assert.match(page,/Codex 本机记录读取不完整/);
  assert.match(page,/本机记录未读全/);
  assert.match(page,/总 Tokens<\/span><strong>—/);
  assert.doesNotMatch(render("antigravity"),/本机记录读取不完整/);
});

test("interval export is scoped to the selected time, omits unassigned and hidden rows and keeps unknown prices blank",async()=>{
  const {accountCsv}=await runtime.load("src/lib/accountExport.ts");
  const {data,visible}=sample();
  for (const a of visible) {
    const id=a.id.repeat(16);
    data._slices[id]=data._slices[a.id];
    a.id=id;
    a.models=[{model:"whole-period",requests:1200,input:954599,cached:0,output:80,cost:999}];
  }
  const selected=intervalAccounts(usageAt(data,"codex",visible,early).accounts);
  assert.equal(selected.length,1);
  assert.deepEqual(selected[0].models,[{model:"shared",requests:2,input:2000,cached:1600,output:200,cost:1}]);
  const csv=accountCsv("usage",{accounts:selected,now:1700000000,range:early});
  assert.match(csv,/2026-01-23T02/);
  assert.match(csv,/QL-aaaaaaaa/);
  assert.doesNotMatch(csv,/private|hidden|unique|whole-period|Primary|Second|954599/);
  assert.equal(intervalAccounts(usageAt(data,"codex",visible,late).accounts)[0].models[0].cost,null);
  delete data._slices;
  assert.deepEqual(intervalAccounts(usageAt(data,"all",visible,day).accounts),[]);
});
