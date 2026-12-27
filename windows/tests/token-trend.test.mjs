import assert from "node:assert/strict";
import { after, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { accumulate, curvePaths, modelDetail, percentOf, pointsFor, scaleMaximum, timelineFor, visibleShares } =
  await runtime.load("src/lib/tokenTrend.ts");

const full = (a, b) => [a, b, ...Array(22).fill(0)];
const hours = (a, b) => [a, b, ...Array(22).fill(null)];
const id = "google/gemini-4-neon";
const m = { id, name: "Gemini 4 Neon", tokens: 200 };
const timeline = (split = false) => ({
  now: 1, period: "today", granularity: "hour",
  labels: Array.from({length:24}, (_,i) => "2026-11-03T"+String(i).padStart(2,"0")),
  tools: [{ id: "gemini", total: 300, points: hours(100, 200),
    models: [{ name: id, total: 200, points: split ? hours(70, 130) : Array(24).fill(null) }] }],
});
const owner = (a, b, account = "1020304050607080", name = id) => ({
  account, tool: "gemini", name, label: null, tokens: a + b, hours: full(a, b),
});
const report = (...rows) => ({ now:1, period:"today", rows });

test("totals, period and label checks reject mismatched and invalid snapshots", () => {
  const t = timeline();
  assert.equal(timelineFor(t, "today"), t);
  assert.equal(timelineFor(t, "week"), undefined);
  assert.equal(timelineFor({ ...t, labels: ["2026-11-03T00"] }, "today"), undefined);
  assert.equal(pointsFor(t.tools[0], 24, 300), t.tools[0].points);
  assert.equal(pointsFor(t.tools[0], 24, 299), undefined);
  assert.equal(pointsFor({total:300,points:[-2,302]}, 2, 300), undefined);
  assert.equal(pointsFor({total:300,points:[200,200]}, 2, 300), undefined);
  assert.deepEqual(accumulate([4,5,0,null,null]), [4,9,9,null,null]);
});

test("a missing hourly split can only be replaced by a complete matching model", () => {
  const t=timeline();
  assert.equal(modelDetail("gemini",m,t).points,undefined);
  const data=report(owner(20,90),owner(50,40,null),owner(5,5,null,"google/gemini-4-hydrogen"),
    {...owner(20,90),tool:"codex"});
  const result=modelDetail("gemini",m,t,data);
  assert.deepEqual(result.points,hours(70,130));
  assert.deepEqual(result.shares.map(r=>[r.account,r.tokens]),[["1020304050607080",110],[null,90]]);
  assert.equal(result.conflict,false);
  assert.equal(modelDetail("gemini",m,t,report(owner(150,50))).points,undefined);
  assert.equal(modelDetail("gemini",m,t,report(owner(20,90))).points,undefined);
  assert.deepEqual(modelDetail("gemini",m,t,report(owner(20,90))).shares.map(r=>r.tokens),[110,90]);
});

test("newer events invalidate only conflicting hours when the original model has timestamps",()=>{
  const t=timeline(true);
  const data=report(owner(70,150));
  const result=modelDetail("gemini",m,t,data);
  assert.equal(result.conflict,true);
  assert.deepEqual(result.points,hours(70,130));
  assert.deepEqual(result.shares.map(r=>r.tokens),[70,130]);
  assert.equal(result.shares[1].account,null);
  assert.equal(modelDetail("gemini",m,timeline(),data).shares[0].account,null);
  const unknown=modelDetail("gemini",{...m,unknown:true},t,data);
  assert.equal(unknown.shares[0].account,null);
  assert.equal(unknown.points,undefined);
});

test("new Gemini events in a different snapshot preserve earlier reconciled model hours",()=>{
  const t = timeline();
  const data = report(owner(70,160), owner(30,70,null,"google/gemini-4-hydrogen"));
  const result = modelDetail("gemini",m,t,data,300);
  assert.deepEqual(result.points,[70,...Array(23).fill(null)]);
  assert.deepEqual(result.shares.map(r=>[r.account,r.tokens]),[["1020304050607080",70],[null,130]]);
  assert.equal(result.partialCurve,true);
  assert.equal(result.conflict,true);
  assert.equal(modelDetail("gemini",m,t,data,400).points,undefined);
  assert.equal(modelDetail("gemini",m,t,report(owner(70,160))).points,undefined);
});

test("missing details never transfer to a different login or model",()=>{
  const t=timeline(true);
  const r=modelDetail("gemini",m,t,report(owner(4,60,"raw@example.local"),owner(66,70,"123456789abcedfe","other-model")));
  assert.deepEqual(r.shares,[{account:null,label:null,tokens:200}]);
  const single=modelDetail("gemini",{...m,tokens:300},t);
  assert.deepEqual(single.points,t.tools[0].points);
  const month=modelDetail("gemini",m,undefined,report({...owner(20,90),hours:null},{...owner(20,80,null),hours:null}));
  assert.deepEqual(month.shares,[{account:null,label:null,tokens:200}]);
});

test("hidden aliases are suppressed while the account breakdown stays balanced", () => {
  const shares=[owner(10,2,"abc"),owner(11,7,"def"),owner(23,0,null),owner(10,4,"ghi")];
  const rows=visibleShares(shares,new Set(["abc","ghi"]));
  assert.deepEqual(rows.map(r=>[r.account,r.tokens]),[["def",18],[null,23],["hidden",26]]);
  assert.equal(shares.length,4);
});

test("curves split at missing points, preserve zero and never extend past the last reading",()=>{
  const groups=curvePaths([0,6,null,8,4,null],8);
  assert.deepEqual(groups.map(g=>[g.from,g.to]),[[0,1],[3,4]]);
  assert.match(groups[0].line,/^M0,144 C.* 120,36$/);
  assert.match(groups[1].line,/^M360,0 C.* 480,72$/);
  assert.deepEqual(curvePaths([null,null],4),[]);
  assert.equal(curvePaths([1,null],4)[0].line,"M0,108");
  for(const v of [0,1,3,4,7,9,30000,110562313,1e10]) assert.ok(scaleMaximum(v)>=v);
  assert.equal(percentOf(72102,837825057),"<0.01%");
  assert.equal(percentOf(101,101),"100%");
  assert.equal(percentOf(99,100),"99%");
});
