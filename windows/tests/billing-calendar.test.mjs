import assert from "node:assert/strict";
import { after, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
after(() => runtime.close());
const { localDay, validDay, shiftMonth, monthGrid, monthlyFee, renewals } =
  await runtime.load("src/lib/billingCalendar.ts");

test("monthly equivalents do not change the amount charged on an annual renewal", () => {
  const yearly = { id: "annual", fee: "119.99", cycle: "yearly", renewal: "2027-01-01" };
  assert.equal(monthlyFee(yearly), 119.99 / 12);
  assert.equal(monthlyFee({ id: "monthly", fee: " 20.1250 " }), 20.125);
  assert.equal(monthlyFee({ id: "zero", fee: "0.0001" }), 0.0001);
  const plans = [yearly, { id: "missing fee", renewal: "2026-12-31" }, { id: "missing date", fee: "15" }];
  assert.deepEqual(renewals(plans, "2026-12-31", "2027-01-01"), [
    { id: "missing fee", day: "2026-12-31", amount: null },
    { id: "annual", day: "2027-01-01", amount: 119.99 },
  ]);
  for (const fee of ["0", "-1", "1e3", "0.00001", ".5", "1234567890", "NaN", "Infinity", 12, "", null]) {
    const plan = { id: "example", fee, renewal: "2026-01-30" };
    assert.equal(monthlyFee(plan), null);
    assert.deepEqual(renewals([plan], plan.renewal, plan.renewal),
                     [{ id: "example", day: plan.renewal, amount: null }]);
  }
});

test("renewals never predate the first anchor and a clamped month restores the original day", () => {
  const plans = [{ id: "31", renewal: "2023-12-31", fee: "20", cycle: "monthly" }];
  const days = (start, end) => renewals(plans, start, end).map(row => row.day);
  assert.deepEqual(days("2023-01-01", "2023-12-30"), []);
  assert.deepEqual(days("2023-12-31", "2024-05-31"),
    ["2023-12-31", "2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30", "2024-05-31"]);
  assert.deepEqual(days("2025-02-01", "2025-03-31"), ["2025-02-28", "2025-03-31"]);
  assert.deepEqual(days("2025-03-01", "2025-03-30"), []);
  assert.deepEqual(days("2025-03-31", "2025-03-31"), ["2025-03-31"]);
});

test("February 29 annual renewals return to leap day, even over century boundaries", () => {
  const plans = [{ id: "yearly", renewal: "2000-02-29", cycle: "yearly" }];
  for (const [year, last] of [[2000, 29], [2026, 28], [2028, 29], [2100, 28], [2104, 29]]) {
    assert.deepEqual(renewals(plans, year + "-01-01", year + "-12-31").map(r => r.day),
                     [year + "-02-" + last]);
  }
});

test("at most 366 inclusive days, sorted across subscriptions with stable same-day order", () => {
  const plans = ["b", "a"].map(id => ({ id, renewal: "2025-01-01" }));
  plans.push({ id: "later", renewal: "2026-01-02" });
  const rows = renewals(plans, "2025-01-01", "2040-08-17");
  assert.equal(rows.length, 26);
  assert.equal(rows.at(-1).day, "2026-01-01");
  assert.deepEqual(rows.slice(0, 2).map(r => r.id), ["b", "a"]);
  assert.equal(renewals([{ id: "a", renewal: "2024-01-01" }], "2024-01-01", "2025-01-01").length, 12);
});

test("Monday-first complete rows pad both four-week February and six-week months", () => {
  for (const [month, count, first, last, inside] of [
    ["2021-02", 35, "2021-02-01", "2021-03-07", 28],
    ["2024-02", 35, "2024-01-29", "2024-03-03", 29],
    ["2026-03", 42, "2026-02-23", "2026-04-05", 31],
    ["2026-12", 35, "2026-11-30", "2027-01-03", 31],
  ]) {
    const cells = monthGrid(month);
    assert.equal(cells.length, count);
    assert.equal(cells[0].day, first);
    assert.equal(cells.at(-1).day, last);
    assert.equal(cells.filter(c => c.inMonth).length, inside);
    assert.equal(new Set(cells.map(c => c.day)).size, count);
    assert.ok(cells.every(c => c.inMonth === c.day.startsWith(month)));
  }
});

test("local dates follow the device, while calendar labels survive DST and timezone extremes", () => {
  const prior = process.env.TZ;
  try {
    for (const [zone, expected] of [["America/Los_Angeles", "2026-03-07"], ["Asia/Shanghai", "2026-03-08"],
                                    ["Pacific/Kiritimati", "2026-03-08"]]) {
      process.env.TZ = zone;
      assert.equal(localDay(new Date("2026-03-08T01:00:00Z")), expected);
      assert.equal(localDay(new Date(2026, 10, 1, 23, 50)), "2026-11-01");
      assert.deepEqual(renewals([{ id: "one", renewal: "2026-02-08" }], "2026-03-08", "2026-04-08")
        .map(row => row.day), ["2026-03-08", "2026-04-08"]);
      assert.equal(monthGrid("2026-11").filter(c => c.inMonth).length, 30);
    }
  } finally {
    if (prior === undefined) delete process.env.TZ;
    else process.env.TZ = prior;
  }
});

test("invalid dates and ranges cannot accidentally generate charges", () => {
  assert.equal(localDay(new Date(NaN)), "");
  assert.ok(validDay("2000-02-29"));
  for (const bad of ["", "0000-12-01", "1900-02-29", "2024-00-01", "2024-13-01", "2024-01-00",
                     "2026-02-29", "2026-04-31", "2026-4-9", "2026-01-01T00:00:00Z", null, 0]) {
    assert.equal(validDay(bad), false);
    assert.deepEqual(renewals([{ id: "a", renewal: bad }], "2026-01-01", "2026-12-31"), []);
  }
  assert.equal(shiftMonth("2025-11", 14), "2027-01");
  assert.equal(shiftMonth("2026-01", -1), "2025-12");
  assert.equal(shiftMonth("2026-01", 0.5), "");
  assert.equal(shiftMonth("invalid", 1), "");
  assert.deepEqual(monthGrid("2026-13"), []);
  const plan = { id: "a", renewal: "2026-04-15", fee: "30" };
  assert.deepEqual(renewals([plan], "2026-04-30", "2026-04-01"), []);
  assert.deepEqual(renewals([plan], "2026-04-01", "2026-04-31"), []);
  assert.deepEqual(renewals([{ ...plan, cycle: "weekly" }], "2026-04-01", "2026-04-30"), []);
});
