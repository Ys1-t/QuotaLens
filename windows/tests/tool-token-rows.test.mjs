import assert from "node:assert/strict";
import { after, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { toolTokenRows } = await runtime.load("src/lib/toolTokenRows.ts");
const { cardTokens } = await runtime.load("src/lib/cardOrder.ts");

function rows(id, usage, range = "today") {
  const result = toolTokenRows(id, usage, range);
  assert.equal(result.total, cardTokens(id, usage, range), id);
  assert.equal(result.models.reduce((n, m) => n + m.tokens, 0), result.total, id);
  assert.equal(new Set(result.models.map(m => m.id)).size, result.models.length);
  return result.models;
}
const today = row => ({ ranges: { today: row } });
const gap = (tokens, input, cached, output, reasoning) => ({
  id: "", name: "", unknown: true, tokens, input, cached, output, reasoning, cost: null, requests: null,
});

test("Codex combines regular and reserve rows by ID, counting cache and output reasoning once", () => {
  const id = "openai/gpt-6.3-astra";
  const primary = { model_id: id, name: "GPT-6.3 Astra", in: 400, cr: 600, out: 50, reason: 20,
    cost: 0.25, service_tiers: [{ tier: "standard", requests: 2 }, { tier: "fast", requests: 3 }] };
  const reserve = { model_id: id, name: "Another label", in: 10, cr: 20, cached: 20, out: 40,
    reason: 32, cost: 0.5, requests: 7, service_tiers: [{ requests: 7 }] };
  const usage = { codex: {
    ranges: { today: { in: 400, cached: 600, out: 50, reason: 20, models: [primary] }, week: { in: 9999 } },
    reserve_ranges: { today: { in: 10, cached: 20, out: 40, reason: 32, models: [reserve] } },
  } };
  const original = structuredClone(usage);
  assert.deepEqual(rows("codex", usage), [{ id, name: "GPT-6.3 Astra", tokens: 1120, cost: 0.75,
    requests: 12, input: 410, cached: 620, output: 90, reasoning: 52 }]);
  assert.deepEqual(usage, original);
});

test("a partial or overlapping Codex breakdown cannot consume a different bucket's tokens", () => {
  const known = { model_id: "openai/gpt-test", name: "GPT Test", in: 2, out: 5, reason: 3, cost: 0,
    service_tiers: [{ tier: "fast", requests: 1 }, { tier: "unknown", requests: 0 }] };
  const usage = { codex: { ...today({ in: 4, out: 9, cached: 4, reason: 5, models: [known] }),
    reserve_ranges: { today: { in: 20, cached: 10, out: 2, reason: 1 } } } };
  assert.deepEqual(rows("codex", usage), [
    { id: known.model_id, name: known.name, tokens: 7, cost: null, requests: null,
      input: 2, output: 5, cached: 0, reasoning: 3 },
    gap(42, 22, 14, 6, 3),
  ]);
  usage.codex.ranges.today.models.push({ name: "Overlap", in: 14 });
  usage.codex.reserve_ranges.today.models = [{ name: "Luna Reserve", in: 20, cr: 10, out: 2, reason: 1 }];
  const [reserve, unknown] = rows("codex", usage);
  assert.equal(reserve.name, "Luna Reserve");
  assert.equal(reserve.tokens, 32);
  assert.deepEqual(unknown, gap(17, 4, 4, 9, 5));
});

test("Gemini / Antigravity counts thoughts separately and ignores quota and account subtotals", () => {
  const model = { model_id: "google/gemini-pro", name: "Gemini Pro Orchestrator G1 Pro",
    in: 3_234_772, cached: 2_538_442, out: 17_810, thoughts: 16_348, cost: 7.0649682 };
  const usage = {
    gemini: { ranges: { week: { ...model, models: [model], sessions: 99, perf: { n: 3 } } },
      profiles: [{ label: "private@example.invalid", tokens: { week: 5_807_372 } }] },
    antigravity: { ...today({ tokens: 555 }), windows: [{ remaining: 37 }], accounts: [{ tokens: 999 }] },
  };
  assert.deepEqual(rows("gemini", usage, "week"), [{ id: model.model_id, name: model.name,
    input: model.in, cached: model.cached, output: model.out, reasoning: model.thoughts,
    cost: model.cost, tokens: 5_807_372, requests: null }]);
  assert.deepEqual(rows("gemini", usage), []);
  usage.gemini.ranges.week.out += 100;
  usage.gemini.ranges.week.thoughts += 50;
  assert.deepEqual(rows("gemini", usage, "week")[1], gap(150, 0, 0, 100, 50));
});

test("Claude groups duplicate labels and preserves gaps in cost and request coverage", () => {
  const row = { name: "Sonnet 4.5", in: 3, cr: 7, cw: 12, out: 8, requests: 2, cost: 0.12 };
  const stat = today({ in: 6, cr: 14, cw: 24, out: 19, models: [
    row, { ...row, cost: null, requests: undefined }, { name: "合成", out: 3 },
  ] });
  assert.deepEqual(rows("claude", { claude: stat }), [{ id: row.name, name: row.name, tokens: 60,
    input: 6, cached: 38, output: 16, reasoning: 0, requests: null, cost: null }, gap(3, 0, 0, 3, 0)]);
});

test("provider reports use the selected nested range and explicit token totals", () => {
  const usage = { ranges: { year: { tokens: 101, models: [
    { model_id: "a/model", name: "Same", tokens: 24, cost_cny: 4, cost: 0 },
    { model_id: "b/model", name: "Same", tokens: 76, cost: 0.6 },
  ] } } };
  for (const [id, stat] of [["cursor", { usage }], ["zai", { usage }], ["grok-bot", { quota: { usage } }]]) {
    const data = { [id.replace("-", "_")]: { ...today({ tokens: 9000 }), ...stat } };
    const models = rows(id, data, "all");
    assert.deepEqual(models.map(m => [m.id, m.tokens, m.cost]), [
      ["b/model", 76, 0.6], ["a/model", 24, null], ["", 1, null],
    ]);
    assert.deepEqual(rows(id, data, "today"), []);
  }
  assert.deepEqual(rows("grok", { grok: today({ tokens: 3300, usage_available: false }) }), []);
  assert.deepEqual(rows("grok", { grok: today({ tokens: 3300, usage_available: true }) }),
                   [gap(3300, 0, 0, 0, 0)]);
});

test("other card families respect included reasoning, Copilot output-only and card key aliases", () => {
  const model = { name: "Test", in: 20, cr: 5, cw: 5, out: 10, reason: 4, cost: 0.15 };
  for (const id of ["qoderwork", "qodercli", "qodercli_cn", "openclaw", "musecode", "workbuddy-ai",
                    "deepseek_harness", "devin", "minimax", "opencode", "hermes", "pi", "copilot"]) {
    const [m] = rows(id, { [id.replace("-", "_")]: today({ ...model, models: [model] }) });
    const included = ["qoderwork", "qodercli", "qodercli_cn", "openclaw", "musecode"].includes(id);
    assert.equal(m.tokens, id === "copilot" ? 14 : included ? 40 : 44, id);
    assert.equal(m.input, id === "copilot" ? 0 : 20);
    assert.equal(m.cached, id === "copilot" ? 0 : 10);
    assert.equal(m.cost, id === "copilot" ? null : 0.15);
  }
  assert.deepEqual(rows("qoder", { qoder: { ...today({ in: 5, cached: 7 }), model: "current" } }),
                   [gap(12, 5, 7, 0, 0)]);
});

test("invalid or private model data is not displayed or attributed to the sole named row", () => {
  const models = [
    { name: "Real Model", in: 4, requests: -4, cost: Infinity, session: "private" },
    { name: "user@example.invalid", in: 6 }, { name: "Unknown", in: 8 },
    { name: "Router", model_id: "group/private-route", in: 3 }, { name: "C:\\private\\x", in: 4 },
    { name: "https://example.invalid/api", in: 3 }, { name: "sk-private", in: 8 },
    { name: "Bad", in: -2, out: 3 }, { name: "Bad", in: 0.5 }, null, 22,
  ];
  const stat = today({ in: 36, sessions: 5, cost: 100, models });
  assert.deepEqual(rows("codex", { codex: stat }), [
    { id: "Real Model", name: "Real Model", tokens: 4, input: 4, cached: 0, output: 0, reasoning: 0,
      requests: null, cost: null }, gap(32, 32, 0, 0, 0),
  ]);
  for (const value of [-1, 1.5, Number.MAX_SAFE_INTEGER, NaN, Infinity, "100"]) {
    assert.deepEqual(toolTokenRows("gemini", { gemini: today({ in: value, out: 2 }) }, "today"),
                     { total: 0, models: [] });
  }
  assert.deepEqual(toolTokenRows("codex", null, "today"), { total: 0, models: [] });
  assert.deepEqual(rows("unknown", { unknown: stat }), []);
});
