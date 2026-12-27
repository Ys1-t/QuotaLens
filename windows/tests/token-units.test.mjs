import assert from "node:assert/strict";
import { test, after } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { human, grouped } = await runtime.load("src/lib/fmt.ts");
const { CostHeadline, metric } = await runtime.load("src/ui/kit.tsx");

test("token units stay compact in a Chinese UI and retain two significant decimal places", () => {
  for (const [n, text] of [[0,"0"],[999,"999"],[1000,"1K"],[72000,"72K"],[72102,"72.1K"],
    [999994,"999.99K"],[999995,"1M"],[1000000,"1M"],[14350000,"14.35M"],[36503402,"36.5M"],
    [100000000,"100M"],[865826558,"865.83M"],[999999999,"1B"],[1000000000,"1B"],
    [2525000000,"2.53B"],[1000000000000,"1T"]]) assert.equal(human(n),text,String(n));
  assert.equal(grouped(865826558),"865,826,558");
});

test("headline and token metric keep the precise value for hover without changing cost text", () => {
  const card = renderToStaticMarkup(createElement(CostHeadline,{value:865826558,caption:"Tokens"}));
  assert.match(card,/title="865,826,558 Token"/);
  assert.match(card,/>865\.83M</);
  const cached=metric("bolt.fill","Cache",816568925);
  assert.equal(cached.value,"816.57M");
  assert.equal(cached.exact,"816,568,925");
  const price=metric("dollarsign.circle","Cost","$940.54");
  assert.equal(price.value,"$940.54");
  assert.equal(price.exact,undefined);
});

test("alternate units are independent, carried correctly, and change no raw values",async () => {
  const {tokenCompanion,tokenUnitKey}=await runtime.load("src/lib/fmt.ts");
  assert.equal(tokenCompanion(900000000),"9亿");
  assert.equal(tokenCompanion(2761234567),"27.61亿");
  try {
    runtime.pref(tokenUnitKey,true);
    for(const [n,label] of [[9999,"9999"],[10000,"1万"],[99999949,"9999.99万"],[99999950,"1亿"],
      [900000000,"9亿"],[2761234567,"27.61亿"],[1e12,"1万亿"],[-123456,"-12.35万"]])
        assert.equal(human(n),label);
    assert.equal(tokenCompanion(2761234567),"2.76B");
    assert.equal(grouped(2761234567),"2,761,234,567");
    assert.equal(metric("bolt.fill","Cache",816568925).value,"8.17亿");
  } finally { runtime.clear(); }
});
