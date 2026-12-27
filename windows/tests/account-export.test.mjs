import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { accountCsv, saveAccountCsv } = await runtime.load("src/lib/accountExport.ts");
const { setAccountDisplay } = await runtime.load("src/lib/accountDisplay.ts");
const { default: AccountExport } = await runtime.load("src/pages/AccountExport.tsx");
afterEach(() => runtime.clear());
after(() => runtime.close());

const now = 1767225600;
const id = "00001234aaaaaaaa";
const pool = (fields = {}) => ({
  key: "weekly", label: "周额度", remaining: 75, observedAt: now - 60, resetAt: now + 600,
  sampleCost: 2, sampleDrop: 10, sampleTokens: 200, history: [], reason: "", ...fields,
});
const model = (fields = {}) => ({
  model: "test-model", input: 120, cached: 75, output: 10, requests: 3, cost: .00000001, ...fields,
});
const account = (fields = {}) => ({
  platform: "codex", id, label: "private@example.invalid", providerRef: "private-ref", plan: "private-plan",
  active: true, windows: [pool()], models: [model()], basis: "private-basis", daily: [], ...fields,
});
const input = (...accounts) => ({ accounts, now, range: "近 7 天" });

// Test CSV as a spreadsheet would read it, including escaped quotes and commas.
function read(csv) {
  assert.deepEqual([...Buffer.from(csv).subarray(0, 3)], [239, 187, 191]);
  assert.ok(csv.endsWith("\r\n"));
  assert.doesNotMatch(csv.slice(1).replaceAll("\r\n", ""), /[\r\n\uFEFF]/);
  const [header, ...rows] = csv.slice(1, -2).split("\r\n").map(line =>
    [...line.matchAll(/(?:^|,)(?:"((?:[^"]|"")*)"|([^",]*))/g)].map(m => m[1]?.replaceAll('""', '"') ?? m[2]));
  for (const row of rows) assert.equal(row.length, header.length);
  return rows.map(row => Object.fromEntries(header.map((name, i) => [name, row[i]])));
}

test("current windows stay separate, reuse the UI estimate and carry the normalized fee once", () => {
  runtime.pref("aq-v1-" + id, { cycle: "yearly", fee: "120", manual: { short: "42" } });
  const windows = [pool(), pool({ key: "short", label: "5 小时", remaining: 0, reason: "missing" })];
  const [week, short] = read(accountCsv("quota", input(account({ windows }))));
  assert.equal(week["额度窗口"], "周额度");
  assert.equal(week["采样时间 (UTC)"], "2025-12-31T23:59:00Z");
  assert.equal(week["重置时间 (UTC)"], "2026-01-01T00:10:00Z");
  assert.equal(week["估值依据"], "按样本估算");
  assert.equal(week["满额 API 等值 (USD)"], "20");
  assert.equal(week["已用 API 等值 (USD)"], "5");
  assert.equal(week["剩余 API 等值 (USD)"], "15");
  assert.equal(week["折合月费 (USD，账号首行)"], "10");
  assert.equal(short["折合月费 (USD，账号首行)"], "");
  assert.equal(short["额度窗口"], "5 小时");
  assert.equal(short["估值依据"], "手填参照");
  assert.equal(short["已用 API 等值 (USD)"], "42");
  assert.equal(short["剩余 (%)"], "0");
  assert.equal(short["剩余 API 等值 (USD)"], "0");
});

test("expired or unavailable readings cannot be revived by a manual reference", () => {
  runtime.pref("aq-v1-" + id, { manual: { weekly: "50" } });
  for (const fields of [{ expired: true }, { resetAt: now }, { observedAt: null }, { observedAt: now + 1 },
    { remaining: null }, { remaining: NaN }, { remaining: 101 }]) {
    const [row] = read(accountCsv("quota", input(account({ windows: [pool(fields)] }))));
    assert.equal(row["估值依据"], fields.expired || fields.resetAt ? "已过期" : "暂无读数");
    for (const column of ["剩余 (%)", "满额 API 等值 (USD)", "剩余 API 等值 (USD)", "已用 API 等值 (USD)"]) {
      assert.equal(row[column], "");
    }
  }
});

test("insufficient samples, manual links and accounts with no windows remain distinguishable", () => {
  const windows = [pool({ reason: "private-reason" }), pool({ key: "short", manualCount: 1 })];
  const [low, linked, absent] = read(accountCsv("quota", input(
    account({ windows }), account({ id: "00001234bbbbbbbb", platform: "antigravity", windows: [] }))));
  assert.equal(low["剩余 (%)"], "75");
  assert.equal(low["估值依据"], "样本不足");
  assert.equal(low["满额 API 等值 (USD)"], "");
  assert.equal(linked["估值依据"], "含手动补录");
  assert.equal(absent["估值依据"], "暂无读数");
  assert.equal(absent["平台"], "Antigravity");
  assert.notEqual(low["账号短码"], absent["账号短码"]);
});

test("only visible verified accounts are exported, without identity fields or unassigned work", () => {
  const hidden = "ffffffffffffffff";
  const a = account();
  const source = input(a, a, account({ id: hidden }), account({ id: "cccccccccccccccc", pendingLogin: true }),
    account({ id: "unassigned" }), account({ id: "dddddddddddddddd", platform: "unknown" }));
  source.unassigned = [{ models: [model({ model: "private-other" })] }];
  runtime.pref("aq-v1-" + id, { alias: "private-alias" });
  setAccountDisplay(hidden, { hidden: true });
  for (const kind of ["quota", "usage"]) {
    const csv = accountCsv(kind, source);
    assert.doesNotMatch(csv, /private|example\.invalid|00001234aaaaaaaa|ffffffff|cccccccc|dddddddd/i);
    assert.deepEqual(read(csv).map(row => row["账号短码"]), ["QL-00001234"]);
    assert.equal(accountCsv(kind, input(...source.accounts.slice(2))), "");
  }
});

test("usage keeps the selected range, uncached tokens and unpriced models separate from real zeroes", () => {
  const models = [model(), model({ model: "free", cost: 0 }), model({ model: "unknown", cost: null }),
    model({ model: "bad", cost: Infinity, cached: 121 })];
  const [base, free, unknown, bad] = read(accountCsv("usage", input(account({ models }))));
  assert.equal(base["统计范围"], "近 7 天");
  assert.equal(base["统计时间 (UTC)"], "2026-01-01T00:00:00Z");
  assert.equal(base["请求数"], "3");
  assert.equal(base["非缓存输入 Token"], "45");
  assert.equal(base["缓存输入 Token"], "75");
  assert.equal(base["输出 Token"], "10");
  assert.equal(Number(base["API 等值 (USD)"]), 1e-8);
  assert.equal(free["API 等值 (USD)"], "0");
  assert.equal(unknown["API 等值 (USD)"], "");
  assert.equal(bad["API 等值 (USD)"], "");
  assert.equal(bad["非缓存输入 Token"], "");
  assert.equal(accountCsv("usage", input(account({ models: [] }))), "");
});

test("BOM and CRLF CSV contains no active formulas even behind whitespace, controls or Unicode marks", () => {
  const names = ['=HYPERLINK("x","y")', "+cmd", "\t-2", " @SUM(A1)", "\r\n＝1+2", "\u200b=0", "＠cmd", "＋cmd", "－2"];
  const source = input(account({ models: [...names, 'x,"a"\r\nnext'].map(name => model({ model: name })) }));
  source.range = " \t=1";
  const rows = read(accountCsv("usage", source));
  assert.equal(rows.length, names.length + 1);
  for (const row of rows.slice(0, -1)) {
    assert.ok(row["模型"].startsWith("'"));
    assert.ok(row["统计范围"].startsWith("'"));
  }
  assert.equal(rows.at(-1)["模型"], 'x,"a"  next');
  const [row] = read(accountCsv("quota", input(account({ windows: [pool({ label: "@formula" })] }))));
  assert.equal(row["额度窗口"], "'@formula");
});

test("dialog discloses scope, disables empty choices and renders no personal details", () => {
  const page = a => renderToStaticMarkup(createElement(AccountExport, input(a)));
  const html = page(account({ models: [] }));
  assert.match(html, /账号与模型.*近 7 天/);
  assert.match(html, /这段时间没有已归属的模型用量/);
  assert.match(html, /排除隐藏、待核验账号和未归属用量/);
  assert.doesNotMatch(html, /private|00001234aaaaaaaa/);
  assert.match(page(account({ pendingLogin: true })), /aq-export-open[^>]+disabled/);
});

test("browser saves the CSV bytes as a local Blob and cleans up its link", async t => {
  const source = input(account());
  const link = { click() { this.clicked = true; }, remove() { this.removed = true; } };
  let blob, revoked;
  t.mock.method(URL, "createObjectURL", file => { blob = file; return "blob:synthetic"; });
  t.mock.method(URL, "revokeObjectURL", url => { revoked = url; });
  t.mock.method(globalThis, "setTimeout", fn => fn());
  globalThis.document = { createElement: () => link, body: { appendChild() {} } };
  try {
    assert.equal(await saveAccountCsv("usage", source), null);
    assert.equal(link.download, "QuotaLens-usage-2026-01-01.csv");
    assert.ok(link.clicked && link.removed);
    assert.equal(revoked, "blob:synthetic");
    assert.deepEqual(Buffer.from(await blob.arrayBuffer()), Buffer.from(accountCsv("usage", source)));
  } finally {
    delete globalThis.document;
  }
});

test("desktop invokes only the dedicated CSV command and never saves empty selections", async () => {
  const desktop = await testRuntime();
  try {
    const calls = [];
    window.__TAURI_INTERNALS__ = { invoke: async (name, args) => {
      calls.push([name, args]);
      return "synthetic.csv";
    }};
    const api = await desktop.load("src/lib/accountExport.ts");
    for (const kind of ["quota", "usage"]) {
      const source = input(account());
      assert.equal(await api.saveAccountCsv(kind, source), "synthetic.csv");
      assert.deepEqual(calls.pop(), ["save_account_csv", { kind, csv: api.accountCsv(kind, source) }]);
    }
    await assert.rejects(api.saveAccountCsv("usage", input()), /Empty export/);
    assert.equal(calls.length, 0);
  } finally {
    await desktop.close();
  }
});
