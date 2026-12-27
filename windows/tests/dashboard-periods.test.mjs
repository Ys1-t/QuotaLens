import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const originalFetch = globalThis.fetch;
const { cachedDashboard, dashboardFailed, loadDashboard } = await runtime.load("src/pages/dashboard/repository.ts");
const { UsageProvider } = await runtime.load("src/lib/store.tsx");
const { default: Dashboard } = await runtime.load("src/pages/Dashboard.tsx");
const { WRAPPED_PERIODS } = await runtime.load("src/pages/dashboard/types.ts");
const { ProjectsSection } = await runtime.load("src/pages/dashboard/Sections.tsx");
const { localDay } = await runtime.load("src/lib/billingCalendar.ts");
const page = () => renderToStaticMarkup(createElement(UsageProvider, null, createElement(Dashboard, { onOpenYear() {} })));
const live = updatedAt => ({ updatedAt, refreshing: false, previewing: false });
const response = data => new Response(JSON.stringify(data));

beforeEach(t => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2026, 3, 2, 12, 0).getTime() });
});
afterEach(() => { globalThis.fetch = originalFetch; runtime.clear(); });
after(() => runtime.close());

test("project coverage counts all directories, not just the visible leaders", () => {
  const projects = Array.from({length: 8}, (_, i) => ({name: "repo-" + i, tokens: 1000000, cost: 0.15}));
  const render = report => renderToStaticMarkup(createElement(ProjectsSection, {report}));
  const report = {projects, total_tokens: 13000000, project_tokens: 10000000, project_count: 10};
  const html = render(report);
  assert.match(html, /前 8 项 · 共 10 项/);
  assert.match(html, /按工作目录归属 10M · 未归属 3M Tokens/);
  assert.doesNotMatch(render({projects, total_tokens: 13000000}), /未归属/);
  assert.doesNotMatch(render({...report, total_tokens: 9000000}), /未归属 -/);
  assert.match(render({projects: [], total_tokens: 60, project_tokens: 0}), /没有可归属的工作目录/);
});

function batch(number) {
  const dates = ["2025-12-31", "2026-01-01", "2026-03-30", "2026-04-01", "2026-04-02"];
  const periods = {};
  for (const [offset, period] of ["all", "365d", "7d", "30d", "1d"].entries()) {
    periods[period] = {
      wrapped: { period, total_tokens: number * (5 - offset), active_days: 5 - offset },
      wrapped_years: [2026, 2025],
      models: [{ name: "test-" + period, tool: "claude", cost: number }],
      provider_models: [{ name: "provider-" + period, tool: "cursor", cost: number }],
      ...(period === "all" ? { daily: dates.map(date => ({ date, tokens: number })) } : { dailyFrom: offset }),
    };
  }
  return { today: localDay(new Date()), periods };
}

test("no preview request, and the tabs stay reachable on cold load, failed load and empty days", async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls++; throw new Error("fixture failure"); };
  await loadDashboard({ ...live(11), previewing: true });
  await loadDashboard({ ...live(12), refreshing: true });
  assert.equal(calls, 0);
  const buttons = html => html.match(/aria-pressed=/g)?.length;
  assert.equal(buttons(page()), 5);
  await loadDashboard(live(13));
  assert.equal(calls, 1);
  assert.equal(dashboardFailed(), true);
  assert.match(page(), /重试/);
  assert.equal(buttons(page()), 5);
  const empty = batch(0);
  for (const p of Object.values(empty.periods)) {
    p.provider_models = p.models = [];
    if (p.daily) p.daily = [];
    else p.dailyFrom = 0;
  }
  globalThis.fetch = async () => response(empty);
  await loadDashboard(live(13));
  assert.equal(dashboardFailed(), false);
  assert.match(page(), /暂无用量/);
  assert.equal(buttons(page()), 5);
});

test("one local request serves all five tabs, including month/week crossing and a fresh remount", async t => {
  const calls = [];
  globalThis.fetch = async url => {
    calls.push(new URL(url, "https://example.invalid").searchParams.getAll("arg"));
    return response(batch(9));
  };
  await Promise.all([loadDashboard(live(21)), loadDashboard(live(21))]);
  for (let i = 0; i < 10; i++) {
    for (const period of WRAPPED_PERIODS) {
      const payload = cachedDashboard(period);
      assert.equal(payload.wrapped.period, period);
      assert.equal(payload.models[0].name, "test-" + period);
      assert.equal(payload.provider_models[0].name, "provider-" + period);
      assert.equal(payload.wrapped.total_tokens, payload.daily.reduce((n, day) => n + day.tokens, 0));
      assert.deepEqual(payload.wrapped_years, [2026, 2025]);
    }
  }
  assert.equal(cachedDashboard("7d").daily[0].date, "2026-03-30");
  assert.equal(cachedDashboard("30d").daily[0].date, "2026-04-01");
  assert.equal(cachedDashboard("2026"), null);
  await loadDashboard(live(21));
  assert.deepEqual(calls, [["--dashboard", "--periods", "--local-only"]]);
  t.mock.timers.tick(30_001);
  await loadDashboard(live(21));
  assert.equal(calls.length, 2);
});

test("slow refresh coalesces to the latest completed usage and leaving cancels the queued read", async () => {
  let release, calls = 0;
  globalThis.fetch = () => {
    calls++;
    if (calls === 1) return new Promise(resolve => { release = resolve; });
    return response(batch(3));
  };
  const first = loadDashboard(live(31));
  const second = loadDashboard(live(32));
  const third = loadDashboard(live(33));
  assert.equal(calls, 1);
  release(response(batch(1)));
  await Promise.all([first, second, third]);
  await loadDashboard(live(33));
  assert.equal(calls, 2);
  assert.equal(cachedDashboard("1d").wrapped.total_tokens, 3);
  globalThis.fetch = () => new Promise(resolve => { calls++; release = resolve; });
  const active = loadDashboard(live(34));
  const stop = new AbortController();
  const queued = loadDashboard(live(35), stop.signal);
  stop.abort();
  release(response(batch(4)));
  await Promise.all([active, queued]);
  assert.equal(calls, 3);
});

test("invalid ranges cannot overwrite a good snapshot, same-stamp retry accepts distinct daily rows", async () => {
  globalThis.fetch = async () => response(batch(8));
  await loadDashboard(live(41));
  const before = cachedDashboard("1d");
  for (const corrupt of [
    bundle => { bundle.periods["365d"].wrapped.period = "2026"; },
    bundle => { delete bundle.periods["7d"]; },
    bundle => { bundle.periods["30d"].dailyFrom = 42; },
    bundle => { bundle.periods["1d"].dailyFrom = -1; },
  ]) {
    const broken = batch(11);
    corrupt(broken);
    globalThis.fetch = async () => response(broken);
    await loadDashboard(live(42));
    assert.equal(dashboardFailed(), true);
    assert.equal(cachedDashboard("1d"), before);
  }
  const next = batch(10);
  delete next.periods["1d"].dailyFrom;
  next.periods["1d"].daily = [{ date: next.today, tokens: 10, extra: "explicit" }];
  globalThis.fetch = async () => response(next);
  await loadDashboard(live(42));
  assert.equal(dashboardFailed(), false);
  assert.deepEqual(cachedDashboard("1d").daily, next.periods["1d"].daily);
});

test("a response crossing local midnight cannot become today's data", async t => {
  t.mock.timers.setTime(new Date(2026, 3, 2, 23, 59, 59).getTime());
  const old = batch(2);
  globalThis.fetch = async () => response(old);
  await loadDashboard(live(51));
  assert.equal(cachedDashboard("1d").wrapped.total_tokens, 2);
  const request = loadDashboard(live(52));
  t.mock.timers.tick(1_200);
  await request;
  assert.equal(cachedDashboard("1d"), null);
  assert.equal(dashboardFailed(), true);
  const next = batch(4);
  next.periods.all.daily.at(-1).date = next.today;
  globalThis.fetch = async () => response(next);
  await loadDashboard(live(52));
  assert.equal(cachedDashboard("1d").daily[0].date, "2026-04-03");
});
