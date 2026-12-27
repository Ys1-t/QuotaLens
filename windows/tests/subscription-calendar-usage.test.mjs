import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const t = await testRuntime();
const { localDay } = await t.load("src/lib/billingCalendar.ts");
const { invalidateAccounts, loadAccounts, usageSeries } = await t.load("src/lib/accountUsage.ts");
const { calendarDays, calendarLabel, dayNumber } = await t.load("src/lib/calendarUsage.ts");
const { default: Calendar } = await t.load("src/pages/SubscriptionCalendar.tsx");
const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; invalidateAccounts(); t.clear(); });
after(() => t.close());

const now = Math.floor(Date.now()/1000);
const date = new Date(now*1000);
const daysAgo = n => new Date(date.getFullYear(),date.getMonth(),date.getDate()-n);
const today = localDay(date);
const yesterday = localDay(daysAgo(1));
const stamp = today+"T00";
const account = {id:"a".repeat(16), platform:"codex", label:"Demo", plan:"Pro", windows:[], models:[]};
const activity = (day, tokens, cost=1) => ({day,tokens,cost,requests:1,unknown:0});

test("today combines hourly rows and fills the month from that same scan, with no second read", async () => {
  const part = (period,n) => ({
    period,since:daysAgo(n).getTime()/1000,unassigned:[],warnings:[],accounts:[{
      ...account, daily:period === "today" ? [activity(stamp,100),activity(stamp,110)]
        : [activity(yesterday,20),activity(today,210)]
    }]
  });
  const payload = {now,...part("today",0),_periods:{
    "7d":part("7d",6),"30d":part("30d",29),month:part("month",date.getDate()-1)
  }};
  let reads=0;
  globalThis.fetch=async()=>{reads++; return new Response(JSON.stringify(payload));};
  const root=await loadAccounts("today");
  const all = calendarDays(usageSeries(root,"all"),root);
  assert.equal(all.get(today).tokens,210);
  assert.equal(all.get(today).requests,2);
  assert.equal(all.get(today).source,root);
  assert.equal(all.get(yesterday).tokens,20);
  assert.equal(all.get(yesterday).source.period,date.getDate()===1 ? "30d" : "month");
  const ag=calendarDays(usageSeries(root,"antigravity"),root,"antigravity");
  assert.equal(ag.get(yesterday).tokens,0);
  assert.equal(reads,1);
});

test("a priced zero, a missing price, a partial day and no requests remain distinct", () => {
  const d={...activity(today,138571580,0),partial:false};
  assert.equal(calendarLabel(d,"cost"),"$0");
  assert.equal(dayNumber({...d,unknown:1},"cost"),null);
  assert.equal(calendarLabel({...d,unknown:1},"cost"),"—");
  assert.equal(calendarLabel({...d,unknown:1,requests:2,cost:1.25},"cost"),"$1.25*");
  assert.equal(calendarLabel({...d,requests:0},"cost"),"");
  assert.equal(calendarLabel({...d,partial:true},"tokens"),"139M*");
  assert.equal(calendarLabel({...d,tokens:999950000},"tokens"),"1B");
  assert.equal(calendarLabel({...d,tokens:1054999},"tokens"),"1.05M");
  t.pref("ql-token-unit-han",true);
  assert.equal(calendarLabel(d,"tokens"),"1.39亿");
});

function html(visible,rows,source={},day=today) {
  return renderToStaticMarkup(createElement(Calendar,{
    accounts:visible,rows,now,view:{month:day.slice(0,7),day},
    snapshot:{now,accounts:visible,unassigned:[],...source},metric:"tokens",
    navigate(){},edit(){},details(){},showDay(){},changeMetric(){}
  }));
}
test("the selected day shows matched usage, with no hidden alias, model or inferred monthly model",()=>{
  const row=activity(today,210);
  const a={...account,daily:[row],models:[{model:"wrong-month"}]};
  const source={accounts:[a],_slices:{[a.id]:{[today]:{"gpt-5.4":[1,200,100,10,1,0]}}}};
  const visible=html([a],[row],source);
  assert.match(visible,/class="cal-data"/);
  assert.match(visible,/class="cal-lead"/);
  assert.match(visible,/Demo/);
  assert.match(visible,/GPT-5.4/i);
  assert.match(visible,/查看明细/);
  assert.match(visible,/--heat:/);
  const hidden=html([],[row],source);
  assert.doesNotMatch(hidden,/Demo|gpt-5.4|wrong-month|aaaaaaaaaaaaaaaa/i);
  assert.match(hidden,/已隐藏账号/);
  assert.doesNotMatch(html([a],[row]),/wrong-month/);
});
test("missing or incomplete days never show a made-up zero, and obsolete resets are excluded",()=>{
  const a={...account,windows:[{resetAt:now+60,key:"weekly",validUntil:now},
    {resetAt:now+61,key:"short",observedAt:now+1}]};
  const text=html([a],[]);
  assert.match(text,/超出用量记录范围/);
  assert.doesNotMatch(text,/class="cal-data"|class="cal-reset"|class="refill"/);
  const markup=renderToStaticMarkup(createElement(Calendar,{accounts:[],now,incomplete:true,
    rows:[{...activity(today,0,0),requests:0}],view:{month:today.slice(0,7),day:today}}));
  assert.match(markup,/本机记录未读全/);
  assert.doesNotMatch(markup,/class="cal-data"|\$0/);
});
