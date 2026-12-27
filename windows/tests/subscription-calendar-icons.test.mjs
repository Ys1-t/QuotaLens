import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
beforeEach(() => runtime.clear());
const { default: Calendar } = await runtime.load("src/pages/SubscriptionCalendar.tsx");
const now = new Date(2026, 4, 8, 10).getTime() / 1000;
const day = "2026-05-08";
const accounts = ["codex", "antigravity", "codex", "unknown"].map((platform, i) => ({
  platform, id: String(i + 1).repeat(16), label: "Alias " + i, plan: "Plan",
  windows: [{ key: i === 1 ? "gemini-weekly" : "weekly", label: "Week", resetAt: now + 60 * (1 + i) }],
}));

function events(chosen, selected) {
  const html = renderToStaticMarkup(createElement(Calendar, {
    accounts: chosen, now, rows: [], view: { month: day.slice(0, 7), day: selected },
    navigate() {}, edit() {}, details() {},
  }));
  return [...html.matchAll(/<button [^>]*class="cal-(reset|bill)"[^>]*>(.*?)<\/button>/gs)]
    .map(([, kind, content]) => ({ kind, content }));
}

test("upcoming resets show the matching local brand per account, including repeated platforms", () => {
  const items = events(accounts);
  assert.equal(items.length, 4);
  for (const i of [0, 2]) {
    assert.match(items[i].content, /class="aq-provider codex"[^>]*><img [^>]*src="(?:data:image\/svg\+xml,[^"]*OpenAI|[^"]*openai\.svg")/);
    assert.match(items[i].content, /Codex · Week/);
  }
  assert.match(items[1].content, /class="aq-provider antigravity"[^>]*><svg /);
  assert.match(items[1].content, /Antigravity · Week/);
  for (const item of items.slice(0, 3)) {
    assert.equal(item.kind, "reset");
    assert.doesNotMatch(item.content, /lucide-rotate-cw|src="https?:/);
  }
  assert.match(items[3].content, /lucide-rotate-cw/);
  assert.doesNotMatch(items[3].content, /aq-provider|undefined|<small> ·/);
});

test("a selected day with both renewals and resets preserves brand and event fallback", () => {
  const chosen = [accounts[1], accounts[3]];
  for (const a of chosen) runtime.pref("aq-v1-" + a.id, { renewal: day, fee: "10" });
  const items = events(chosen, day);
  assert.equal(items.length, 4);
  for (const kind of ["bill", "reset"]) {
    const rows = items.filter(e => e.kind === kind);
    assert.equal(rows.length, 2);
    assert.match(rows[0].content, /aq-provider antigravity/);
    assert.match(rows[1].content, kind === "bill" ? /lucide-credit-card/ : /lucide-rotate-cw/);
  }
});

test("missing labels and raw identifiers use the friendly pool name", () => {
  const account={...accounts[0],windows:[{key:"short",label:"short",resetAt:now+90},{key:"weekly",label:"",resetAt:now+100}]};
  const items=events([account]);
  assert.match(items[0].content,/Codex · 5 小时/);
  assert.match(items[1].content,/Codex · 周额度/);
});
