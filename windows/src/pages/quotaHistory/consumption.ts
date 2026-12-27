import type { Reading } from "../../lib/accountCurve";

export type PeriodDrop = {
  /** Local calendar bucket. The visible portion may be shorter at either edge. */
  key: number; start: number; end: number;
  baseline?: number; count: number; pairs: number; changes: number; drop: number;
  largest?: { before: Reading; after: Reading; delta: number };
};
export type BucketStep = 300 | 1800 | 3600 | 86400;

function aligned(time: number, step: BucketStep) {
  const date = new Date(time * 1000);
  if (step === 86400) {
    date.setHours(0, 0, 0, 0);
    return date.valueOf() / 1000;
  }
  // Round in the local offset at this instant. The two fall-back hours
  // keep separate keys instead of overwriting each other.
  const offset = date.getTimezoneOffset() * 60;
  return Math.floor((time - offset) / step) * step + offset;
}

function following(time: number, step: BucketStep) {
  if (step !== 86400) return time + step;
  const date = new Date(time * 1000);
  date.setDate(date.getDate() + 1);
  date.setHours(0, 0, 0, 0);
  return date.valueOf() / 1000;
}

/** Count observed downward differences at their second reading, for one account and one pool.
 * Never interpolate over gaps or add windows. Missing comparisons differ from a measured zero. */
export function dropPeriods(samples: readonly Reading[], start: number, end: number) {
  const span = end - start;
  const step: BucketStep = span <= 3600 ? 300 : span <= 21600 ? 1800 : span <= 86400 ? 3600 : 86400;
  const bins: PeriodDrop[] = [];
  const empty = { bins, step, peak: undefined };
  if (!Number.isFinite(span) || span <= 0 || span > 7 * 86400) return empty;
  for (let key = aligned(start, step); key <= end;) {
    const next = following(key, step);
    if (!(next > key)) break;
    bins.push({ key, start: Math.max(start, key), end: Math.min(end, next),
      count: 0, pairs: 0, changes: 0, drop: 0 });
    key = next;
  }
  let previous: Reading | undefined;
  let i = 0;
  const limit = Math.min(step, 6 * 3600);
  for (const sample of samples) {
    const { timestamp: at, remaining } = sample;
    if (!Number.isFinite(at) || at < start || at > end) continue;
    while (i + 1 < bins.length && bins[i + 1].key <= at) i++;
    const bin = bins[i];
    if (!bin) continue;
    bin.count++;
    if (sample.breakBefore) previous = undefined;
    if (sample.fluctuation || !Number.isFinite(remaining) || remaining < 0 || remaining > 100) {
      previous = undefined;
      continue;
    }
    if (sample.unconfirmedRise) continue;
    const before = previous;
    previous = sample;
    if (!before || at <= before.timestamp || at - before.timestamp > limit) continue;
    const delta = before.remaining - remaining;
    if (delta < 0) continue;
    bin.baseline ??= before.timestamp;
    bin.pairs++;
    if (delta === 0) continue;
    bin.changes++;
    bin.drop += delta;
    if (!bin.largest || delta >= bin.largest.delta) bin.largest = { before, after: sample, delta };
  }
  let peak: PeriodDrop | undefined;
  for (const bin of bins) {
    bin.drop = Math.round(bin.drop * 10000) / 10000;
    if (bin.drop > 0 && bin.drop >= (peak?.drop ?? 0)) peak = bin;
  }
  return { bins, step, peak };
}
