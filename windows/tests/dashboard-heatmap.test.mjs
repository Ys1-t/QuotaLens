import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { HeatDetailCard, dayTools, heatPeriod, heatLayout, heatHitTest, HeatmapSection } =
  await runtime.load("src/pages/dashboard/Heatmap.tsx");
after(() => runtime.close());

test("a rolling week keeps the actual weekday across February 29", () => {
  const week = heatPeriod([],0,"2024-03-01");
  assert.deepEqual(week.dates,[
    "2024-02-24","2024-02-25","2024-02-26","2024-02-27","2024-02-28","2024-02-29","2024-03-01",
  ]);
  assert.deepEqual(week.dates.map((_,i)=>(week.offset+i)%7),[5,6,0,1,2,3,4]);
});

test("counts and color scale only use real token activity inside the displayed period", () => {
  const daily = [
    {date:"2024-03-04",tokens:1e9}, {date:"2024-03-03",tokens:100},
    {date:"2024-03-02",tokens:0}, {date:"2024-03-01",tokens:-2},
    {date:"2024-02-27",tokens:Infinity}, {date:"2024-02-25",tokens:500},
    {date:"2024-02-29",tokens:25}, {date:"2024-02-28"},
  ];
  const week = heatPeriod(daily,0,"2024-03-03");
  assert.deepEqual([week.peak,week.active,week.total],[100,2,125]);
  const month = heatPeriod(daily,1,"2024-03-03");
  assert.equal(month.dates.length,35);
  assert.deepEqual([month.peak,month.active,month.total],[500,3,625]);
  assert.equal(heatLayout(month).width,136);
  assert.equal(heatPeriod([],2,"2024-03-03").active,0);
});

test("the SVG maps every local day back to itself at native and fractional scales after horizontal scrolling", () => {
  for (const end of ["2024-03-03","2024-03-04","2026-12-26"]) {
    for (const range of [1,2]) {
      const period = heatPeriod([],range,end);
      const grid = heatLayout(period);
      assert.equal(period.dates.length,range===1?35:371);
      const {size,stride,width,height} = grid;
      for (const scale of [1,1.713,2.36]) {
        const rect = {left:-243.75,top:46.125,width:width*scale,height:height*scale};
        const hit = (x,y) => heatHitTest(grid,rect,rect.left+x*scale,rect.top+y*scale);
        for (let n=0;n<Math.ceil(width/stride)*7;n++) {
          const date = period.dates[n-period.offset];
          const x = Math.floor(n/7)*stride, y = n%7*stride;
          assert.equal(hit(x+size/2,y+size/2),date);
          if (date) assert.equal((new Date(date+"T12:00:00").getDay()+6)%7,n%7);
          assert.equal(hit(x+size+0.5,y+size/2),undefined);
          assert.equal(hit(x+size/2,y+size+0.5),undefined);
          assert.equal(hit(x+0.1,y+0.1),undefined);
        }
        assert.equal(hit(-1,3),undefined);
        assert.equal(hit(3,height+1),undefined);
      }
      assert.equal(heatHitTest(grid,{left:0,top:0,width:0,height:0},0,0),undefined);
    }
  }
});

test("the year uses one path per intensity and a responsive focusable SVG", () => {
  const dates = heatPeriod([],2,"2024-12-26").dates;
  const year = heatLayout(heatPeriod(dates.map((date,i)=>({date,tokens:i})),2,"2024-12-26"));
  assert.equal(year.paths.size,5);
  assert.equal([...year.paths.values()].join("").match(/M/g).length,371);
  const html = renderToStaticMarkup(createElement(HeatmapSection,{daily:[]}));
  assert.match(html,/活跃热力/);
  assert.match(html,/活跃 0 天/);
  assert.match(html,/<svg[^>]*tabindex="0"[^>]*viewBox="[^"]+"[^>]*width="100%"/i);
  assert.match(html,/minmax\(0, 1fr\)/);
  assert.equal(html.match(/<path /g).length,1);
  assert.doesNotMatch(html,/NaN|Infinity/);
});

test("heat details use the reconciled daily split, keep Gemini, and omit inactive tools",()=>{
  const day={date:"2026-12-05",tokens:1075100,total:1.3,x_in:100,x_out:20,x_cached:99,x_reason:7,
    by_tool:{gemini:[75100,.2],codex:[1000000,1.1]}};
  assert.deepEqual(dayTools(day).map(row=>[row.name,row.count]),[["Codex",1000000],["Gemini / Antigravity",75100]]);
  const html=renderToStaticMarkup(createElement(HeatDetailCard,{day,onClose(){}}));
  assert.match(html,/Gemini \/ Antigravity/);
  assert.match(html,/1M/);
  assert.doesNotMatch(html,/Claude|Qwen Code|NaN/);
  assert.deepEqual(dayTools({...day,tokens:123}),[]);
  assert.deepEqual(dayTools({...day,by_tool:{codex:null}}),[]);
  assert.equal(dayTools({...day,by_tool:{codex:[day.tokens,null]}})[0].amount,"—");
});
