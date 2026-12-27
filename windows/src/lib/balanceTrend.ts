import { validPercent } from "./accountCurve";
import type { Pool } from "./accountUsage";
import { windowExpiry } from "./quotaSources";

/** The mini chart shows the estimator's own history, including 30-day pools.
 * poolReadings() prefers a separate seven-day trace and can add a live point. */
export function balanceTrend(pool: Pool, now = Date.now() / 1000) {
  if (!Array.isArray(pool.history) || pool.history.length < 2) return null;
  const cutoff = Math.min(now, pool.observedAt ?? now);
  const validTime = (at: number) => Number.isFinite(at) && at > 0 && at <= cutoff;
  const breaks = Array.isArray(pool.traceBreaks) ? pool.traceBreaks.filter(validTime) : [];
  const values = new Map<number, number>();
  let gap = false;
  for (const row of pool.history) {
    if (!Array.isArray(row) || !validTime(row[0])) { gap = true; continue; }
    const [at, value] = row;
    if (gap || !validPercent(value)) breaks.push(at);
    gap = false;
    if (validPercent(value)) values.set(at, value);
  }
  if (values.size < 2) return null;
  const points = [...values].sort(([a], [b]) => a - b);
  const first = points[0], last = points[points.length - 1];
  const duration = windowExpiry({ ...pool, resetAt: null, observedAt: last[0] }) - last[0];
  if (pool.resetAt && Number.isFinite(pool.resetAt)) breaks.push(pool.resetAt - duration, pool.resetAt);
  breaks.sort((a, b) => a - b);

  // A reset may fall between two retained observations after downsampling.
  const segments: string[][] = [];
  let boundary = 0;
  for (let i = 0; i < points.length; i++) {
    const [at, value] = points[i];
    const prior = points[i - 1];
    let split = !prior || value > prior[1] || at - prior[0] >= duration;
    while (boundary < breaks.length && breaks[boundary] <= at) {
      split = true;
      boundary++;
    }
    if (split) segments.push([]);
    const x = +((at - first[0]) / (last[0] - first[0]) * 1000).toFixed(4);
    const y = +(100 - value).toFixed(6);
    const segment = segments[segments.length - 1];
    // Keep both ends of a plateau without drawing each identical reading.
    if (segment.length > 1 && value === prior[1] && value === points[i - 2][1]) segment.pop();
    segment.push(x + "," + y);
  }
  let line = "", area = "", dots = "";
  for (const segment of segments) {
    const start = segment[0], end = segment[segment.length - 1];
    dots += "M" + start + "h0";
    if (segment.length === 1) continue;
    const stroke = "M" + segment.join("L");
    line += stroke;
    area += stroke + "V100H" + start.split(",")[0] + "Z";
    dots += "M" + end + "h0";
  }
  return { first, last, line, area, dots };
}
