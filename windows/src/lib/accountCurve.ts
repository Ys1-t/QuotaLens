import { poolValue, type Account, type Platform, type Pool, type QuotaSource, type Snapshot } from "./accountUsage";
import { windowExpiry } from "./quotaSources";

const WEEK = 7 * 86400;
const SMALL_RISE = 2; // percentage points
const CONFIRM_SECONDS = 120;
const duration = (pool: Pool) => pool.key === "30d" ? 30 * 86400 : pool.key.endsWith("weekly") ? WEEK : 5 * 3600;
export type Reading = {
  timestamp: number; remaining: number; breakBefore: boolean; source?: QuotaSource;
  fluctuation?: boolean; unconfirmedRise?: boolean;
};
export type CurvePool = { pool: Pool; samples: Reading[] };
export type CurveAccount = { account: Account; pools: CurvePool[] };

export function validPercent(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 100;
}

// trace spans several cycles. history is a possibly downsampled suffix used by
// the estimator. Never concatenate the two, or synthesize samples at "now".
export function poolReadings(pool: Pool, now: number, captured = now): Reading[] {
  const start = now - WEEK;
  const values = new Map<number, number>();
  const sources = new Map<number, QuotaSource>();
  if (Array.isArray(pool.trace) && pool.traceSources?.length === pool.trace.length) {
    pool.trace.forEach((row, i) => { if (Array.isArray(row)) sources.set(row[0], pool.traceSources![i]); });
  }
  if (pool.observedAt && pool.source) sources.set(pool.observedAt, pool.source);
  function add(rows?: [number, number][]) {
    if (!Array.isArray(rows)) return;
    for (const row of rows) {
      if (!Array.isArray(row)) continue;
      const [at, value] = row;
      if (Number.isFinite(at) && at > 0 && at >= start && at <= now && at <= captured && validPercent(value))
        values.set(at, value);
    }
  }
  add(pool.trace);
  if (!values.size) add(pool.history);
  if (!values.size && pool.observedAt != null && pool.remaining != null) add([[pool.observedAt, pool.remaining]]);
  const interval = duration(pool);
  const cycleStart = pool.resetAt && Number.isFinite(pool.resetAt) ? pool.resetAt - interval : null;
  const breaks = new Set(Array.isArray(pool.traceBreaks) ? pool.traceBreaks : []);
  const result: Reading[] = [];
  for (const [timestamp, remaining] of [...values].sort((a, b) => a[0] - b[0])) {
    const prior = result[result.length - 1];
    if (prior && (timestamp - prior.timestamp >= interval ||
        (cycleStart != null && prior.timestamp < cycleStart && timestamp >= cycleStart))) breaks.add(timestamp);
    result.push({ timestamp, remaining, breakBefore: !!prior && breaks.has(timestamp), source: sources.get(timestamp) });
  }
  // A large, quickly reversed jump is an observation conflict, not evidence
  // that the account spent that much. Preserve every dot and its provenance.
  for (let i = 1; i < result.length; i++) {
    const before = result[i - 1];
    const jump = Math.abs(result[i].remaining - before.remaining);
    if (jump < 25 || breaks.has(result[i].timestamp)) continue;
    for (let j = i + 1; j < result.length && result[j].timestamp - before.timestamp <= 600; j++) {
      if (breaks.has(result[j].timestamp)) break;
      if (Math.abs(result[j].remaining - before.remaining) > 2) continue;
      for (let k = i - 1; k <= j; k++) {
        result[k].fluctuation = true;
        if (k >= i && Math.abs(result[k].remaining - result[k - 1].remaining) >= 25) result[k].breakBefore = true;
      }
      break;
    }
  }
  // Compare against the last supported reading, not a momentary high. A
  // missing follow-up (e.g. after downsampling) cannot confirm a refill.
  // Window boundaries always win. Keep the original observations for the
  // balance, hover, keyboard navigation and raw view.
  let baseline = result[0];
  let riseSince: number | undefined;
  for (let i = 1; i < result.length; i++) {
    const point = result[i];
    const rise = point.remaining - baseline.remaining;
    if (!point.breakBefore && !point.fluctuation && rise > 0 && rise <= SMALL_RISE) {
      // Ignore sub-display rounding between sources; it must not start the clock.
      if (rise < 0.05) riseSince = undefined;
      else riseSince ??= point.timestamp;
      if (riseSince === undefined || point.timestamp - riseSince < CONFIRM_SECONDS) {
        point.unconfirmedRise = true;
        continue;
      }
    }
    if (rise > 0) point.breakBefore = true;
    baseline = point;
    riseSince = undefined;
  }
  return result;
}

export function accountCurves(snapshot: Snapshot | null, now: number): CurveAccount[] {
  if (!snapshot || snapshot.now > now || !Number.isFinite(snapshot.now)) return [];
  return snapshot.accounts.map(account => ({ account, pools: account.windows.map(pool =>
    ({ pool, samples: poolReadings(pool, now, snapshot.now) })) }));
}

export const hasReadings = (a: CurveAccount) => a.pools.some(p => p.samples.length > 0);

export function pickCurveAccount(options: CurveAccount[]) {
  const usable = options.filter(hasReadings);
  return usable.find(a => a.account.active && a.account.platform === "codex")
    ?? usable.find(a => a.account.active) ?? usable[0]
    ?? options.find(a => a.account.active) ?? options[0];
}

export function pickCurvePool(pools: CurvePool[], now: number, key?: string) {
  const usable = pools.filter(p => p.samples.length);
  const current = usable.filter(p => !poolExpired(p.pool, now));
  const weekly = (p: CurvePool) => p.pool.key.endsWith("weekly");
  return pools.find(p => p.pool.key === key)
    ?? current.find(weekly) ?? current[0] ?? usable.find(weekly) ?? usable[0] ?? pools[0];
}

function poolExpired(pool: Pool, now: number): boolean {
  return !!pool.expired || windowExpiry(pool) <= now;
}

// Historical observations remain drawable after expiry. A balance or dollar
// estimate, however, requires a live reading from this exact account/window.
export function curveBalance(platform: Platform, pool: Pool, now: number, manual?: string) {
  const { observedAt, remaining } = pool;
  if (observedAt == null || !Number.isFinite(observedAt) || observedAt <= 0 || observedAt > now
      || !validPercent(remaining) || poolExpired(pool, now)) return null;
  const value = poolValue(platform, pool, now, typeof manual === "string" ? manual : undefined);
  return { remaining, observedAt, resetAt: pool.resetAt, value };
}
