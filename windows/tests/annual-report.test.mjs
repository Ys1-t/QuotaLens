import assert from "node:assert/strict";
import {test,after} from "node:test";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {testRuntime} from "./runtime.mjs";

const t = await testRuntime();
after(()=>t.close());
const {annualData,annualRatio}=await t.load("src/pages/dashboard/year/annual.ts");
const {annualCard}=await t.load("src/pages/dashboard/year/annualCard.ts");
const {default:Report}=await t.load("src/pages/dashboard/year/AnnualReport.tsx");
const payload={
  wrapped:{period:"2024",total_tokens:900000000,total_cost:200.5,active_days:2,streak_max:1,
    day_projects:{"2024-02-29":["PRIVATE_PROJECT"]}},
  daily:[{date:"2023-12-31",tokens:555},{date:"2024-02-29",tokens:300000000},{date:"2024-03-10",tokens:600000000},
    {date:"2024-04-01",tokens:60}],
  story:{today:"2024-03-31"},
  models:[{name:"PRIVATE_ALIAS",tokens:900000000,cost:200.5,tool:"codex"}],
  tool_tokens:{codex:900000000},
};
test("annual calendar keeps civil dates, leap day and year boundaries, omits future activity",()=>{
  const d=annualData(payload,2024);
  assert.equal(d.dates.length,366);assert.equal(d.weeks,53);assert.equal(d.offset,0);
  assert.equal(d.dates[59].date,"2024-02-29");assert.equal(d.dates[59].tokens,300000000);
  assert.equal(d.dates[60].tokens,0);
  assert.equal(d.dates[91].tokens,null);assert.ok(d.dates[91].future);
  assert.equal(d.months[2],600000000);assert.equal(d.months[3],0);
  assert.equal(d.through,"2024-03-31");
  assert.ok(d.complete);assert.equal(d.peak.date,"2024-03-10");
  assert.equal(annualData(payload,2012).weeks,54);
  assert.equal(annualData({...payload,daily:payload.daily.concat(payload.daily[1])},2024).complete,false);
  assert.ok(!JSON.stringify(d).includes("PRIVATE_PROJECT"));
  const html=renderToStaticMarkup(createElement(Report,{data:d}));
  assert.match(html,/900M/);assert.match(html,/9亿/);assert.match(html,/2024-03-10/);
  assert.doesNotMatch(html,/PRIVATE_PROJECT|年度小票|年度海报/);
});
test("no return multiple until a valid actual payment and complete pricing match",()=>{
  const d=annualData(payload,2024);
  assert.equal(annualRatio(d,"100.25"),2);
  for(const v of ["0","","-5","$10",true,"1e6"])assert.equal(annualRatio(d,v),null);
  for(const delta of [{cost_cny:10},{cost_unverified:true},{tokens:50},{cost:1}])
    assert.equal(annualRatio(annualData({...payload,models:[{...payload.models[0],...delta}]},2024),"50"),null);
});
test("PNG contains no model labels, accounts or projects, and excludes price by default",()=>{
  let words=[];
  const drawn=[];
  const context={drawImage(icon){drawn.push(icon)},beginPath(){},roundRect(){},fill(){},fillText(text){words.push(String(text))}};
  const doc=globalThis.document;
  try{
    globalThis.document={createElement:()=>({getContext:()=>context})};
    const data=annualData(payload,2024);
    const card=annualCard(data,false);
    assert.equal(card.width,1080);assert.equal(card.height,1350);
    assert.doesNotMatch(words.join(" "),/PRIVATE|\$|Tokei/);assert.match(words.join(" "),/QuotaLens/);
    assert.deepEqual(drawn,[]);
    words=[];const mark={};annualCard(data,true,mark);
    assert.deepEqual(drawn,[mark]);assert.ok(!words.includes("Q"));
    assert.match(words.join(" "),/\$200\.50/);assert.doesNotMatch(words.join(" "),/PRIVATE/);
  }finally{if(doc)globalThis.document=doc;else delete globalThis.document;}
});
