import { incompleteUsage, sameScan, usageSeries, type Daily, type Platform, type Snapshot } from "./accountUsage";
import { grouped, shortTokens } from "./fmt";
import type { Metric } from "./usageSlices";

export type CalendarDay = Daily & { source?: Snapshot; partial: boolean };

/** Snapshot ranges overlap. Fold the hours of a range into their local date,
 * then fill only uncovered dates from siblings of the exact same scan. */
export function calendarDays(rows: Daily[], data?: Snapshot, platform: Platform | "all" = "all", incomplete = false) {
  const days = new Map<string, CalendarDay>();
  function include(points: Daily[], source: Snapshot | undefined, partial: boolean) {
    for (const row of points) {
      const day = row.day.slice(0,10);
      const existing = days.get(day);
      if (existing && existing.source !== source) continue;
      const entry = existing ?? { day, source, partial, requests:0, tokens:0, cost:0, unknown:0 };
      entry.requests += row.requests; entry.tokens += row.tokens; entry.cost += row.cost; entry.unknown += row.unknown;
      days.set(day,entry);
    }
  }
  include(rows,data,incomplete);
  if (data) {
    const seen = new Set<Snapshot>([data]);
    for (const period of ["month","30d","7d"] as const) {
      const source = sameScan(data, period);
      if (!source || seen.has(source) || source.now !== data.now) continue;
      seen.add(source);
      include(usageSeries(source,platform),source,!!incompleteUsage(source,platform).length);
    }
  }
  return days;
}

export function dayNumber(row: CalendarDay, metric: Metric): number | null {
  if (!row.requests || (metric === "cost" && row.unknown >= row.requests)) return null;
  return Number.isFinite(row[metric]) && row[metric] >= 0 ? row[metric] : null;
}

const compact = new Intl.NumberFormat("en-US", {notation:"compact",maximumSignificantDigits:3});
export function calendarLabel(row: CalendarDay, metric: Metric) {
  const value = dayNumber(row,metric);
  if (value == null) return row.requests && metric === "cost" ? "—" : "";
  const star = row.partial || (metric === "cost" && row.unknown) ? "*" : "";
  if (metric === "cost") return (value > 0 && value < .01 ? "<$0.01" :
    value < 10 ? "$"+Number(value.toFixed(2)) : "$"+compact.format(value)) + star;
  if (metric === "requests") return (value < 1000 ? grouped(value) : compact.format(value)) + star;
  return shortTokens(value) + star;
}
