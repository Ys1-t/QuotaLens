import { positive } from "./accountUsage";

export type Plan = { id: string; fee?: string; renewal?: string; cycle?: "monthly" | "yearly" };
export type Renewal = { id: string; day: string; amount: number | null };

const two = (n: number) => String(n).padStart(2, "0");
const validMonth = (month: string) =>
  typeof month === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(month) && !month.startsWith("0000");

// Only localDay converts an instant into a local date. All subsequent arithmetic
// uses calendar labels, represented at UTC midnight to avoid daylight-saving gaps.
export function localDay(date: Date): string {
  if (!(date instanceof Date) || !Number.isFinite(date.getTime())) return "";
  const year = date.getFullYear();
  if (year < 1 || year > 9999) return "";
  return String(year).padStart(4, "0") + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate());
}

function lastDay(month: string): number {
  const date = new Date(month + "-01T00:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + 1, 0);
  return date.getUTCDate();
}

export function validDay(day: string): boolean {
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
  const month = day.slice(0, 7);
  const d = Number(day.slice(8));
  return validMonth(month) && d > 0 && d <= lastDay(month);
}

export function shiftMonth(month: string, delta: number): string {
  if (!validMonth(month) || !Number.isSafeInteger(delta)) return "";
  const index = Number(month.slice(0, 4)) * 12 + Number(month.slice(5)) - 1 + delta;
  if (index < 12 || index >= 10000 * 12) return "";
  return String(Math.floor(index / 12)).padStart(4, "0") + "-" + two(index % 12 + 1);
}

export function monthGrid(month: string): { day: string; inMonth: boolean }[] {
  if (!validMonth(month)) return [];
  const cursor = new Date(month + "-01T00:00:00Z");
  const offset = (cursor.getUTCDay() + 6) % 7;
  const length = offset + lastDay(month) > 35 ? 42 : 35;
  cursor.setUTCDate(1 - offset);
  return Array.from({ length }, () => {
    const day = cursor.toISOString().split("T")[0];
    cursor.setUTCDate(cursor.getUTCDate() + 1);
    return { day, inMonth: day.startsWith(month + "-") };
  });
}

function periodFee(plan: Plan): number | null {
  return typeof plan?.fee === "string" ? positive(plan.fee) : null;
}

function validCycle(plan: Plan): boolean {
  return plan.cycle === undefined || plan.cycle === "monthly" || plan.cycle === "yearly";
}

export function monthlyFee(plan: Plan): number | null {
  const amount = periodFee(plan);
  if (amount === null || !validCycle(plan)) return null;
  return plan.cycle === "yearly" ? amount / 12 : amount;
}

export function renewals(plans: Plan[], start: string, end: string): Renewal[] {
  if (!Array.isArray(plans) || !validDay(start) || !validDay(end) || end < start) return [];
  const limit = new Date(start + "T00:00:00Z");
  limit.setUTCDate(limit.getUTCDate() + 365);
  if (limit.getUTCFullYear() <= 9999 && limit.toISOString().slice(0, 10) < end) {
    end = limit.toISOString().slice(0, 10);
  }
  const result: Renewal[] = [];
  for (const plan of plans) {
    if (!plan || typeof plan.id !== "string" || !plan.id.trim() || !validCycle(plan)) continue;
    const anchor = plan.renewal;
    if (!anchor || !validDay(anchor) || anchor > end) continue;
    const amount = periodFee(plan);
    // Always clamp from the original day so a short February never changes March.
    const target = Number(anchor.slice(8));
    const first = anchor > start ? anchor : start;
    for (let month = first.slice(0, 7); month && month <= end.slice(0, 7); month = shiftMonth(month, 1)) {
      if (plan.cycle === "yearly" && month.slice(5) !== anchor.slice(5, 7)) continue;
      const day = month + "-" + two(Math.min(target, lastDay(month)));
      if (day >= start && day <= end) result.push({ id: plan.id, day, amount });
    }
  }
  return result.sort((a, b) => a.day < b.day ? -1 : a.day > b.day ? 1 : 0);
}
