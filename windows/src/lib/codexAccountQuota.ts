import { poolValue, type AccountPrefs, type Snapshot } from "./accountUsage";
import { getPref } from "./prefs";
import { recentReading, windowExpiry } from "./quotaSources";
import type { CodexStat } from "./types";


// These values belong to one subscription. In particular, the tool card's
// aggregate spend (which may contain custom routes) is never an input.
export function codexReference(snapshot: Snapshot | null, now: number) {
  if (!snapshot || !Number.isFinite(snapshot.now) || snapshot.now > now) return null;
  const active = snapshot.accounts.filter(a => a.platform === "codex" && a.active === true);
  if (active.length !== 1) return null;
  const account = active[0];
  if (!account.id || !Array.isArray(account.windows)) return null;
  const prefs = getPref<AccountPrefs>("aq-v1-" + account.id, {});
  const rows = (["weekly", "short", "30d"] as const).flatMap(key => {
    const pools = account.windows.filter(p => p.key === key);
    if (pools.length !== 1) return [];
    const p = pools[0];
    const { observedAt, remaining, resetAt } = p;
    if (p.expired || observedAt == null || !Number.isFinite(observedAt) || observedAt <= 0
        || observedAt > snapshot.now || remaining == null || !Number.isFinite(remaining)
        || remaining < 0 || remaining > 100) return [];
    // Cockpit readings without a reset time have a finite observation lifetime.
    // This bound is not an assertion that the provider will reset at that time.
    const validUntil = windowExpiry(p);
    if (!Number.isFinite(validUntil) || validUntil <= now) return [];
    const manual = prefs?.manual?.[key];
    const value = poolValue("codex", p, now, typeof manual === "string" ? manual : undefined);
    return [{ key, remaining, observedAt, resetAt, validUntil,
      full: value?.full ?? null, spent: value?.spent ?? null, left: value?.left ?? null,
      previous: !recentReading(p, now, account.imported), source: p.source ?? (account.imported ? "imported" as const : undefined), reason: p.reason, manual: value?.manual ?? false, linked: !!p.manualCount,
      sampleCount: p.sampleCount, sampleCost: p.sampleCost, sampleDrop: p.sampleDrop }];
  });
  return rows.length ? { plan: account.plan, rows } : null;
}

export type CodexReference = NonNullable<ReturnType<typeof codexReference>>;

// Codex's generic tool card does not expose a verified account ID. Attach
// amounts only when the exact native log observation belongs to the active
// subscription, never based on a shared model, rate or percentage alone.
export function nativeCodexValue(snapshot: Snapshot | null, native: CodexStat, key: "weekly" | "short" | "30d", now: number) {
  const reference = codexReference(snapshot, now);
  const row = reference?.rows.find(r => r.key === key);
  if (!row || row.full == null || row.source !== "codex-log" || !row.resetAt ||
      !native.q_updated || native.q_updated !== row.observedAt ||
      (key === "30d" && native.monthly_quota?.below_one)) return null;
  const [used, deadline, stale] = key === "weekly" ? [native.pw, native.rw, native.pw_stale]
    : key === "short" ? [native.p5, native.r5, native.p5_stale]
    : [100 - (native.monthly_quota?.remaining ?? -1), native.monthly_quota?.reset, native.monthly_quota?.stale];
  if (stale || !deadline || deadline !== row.resetAt || used == null || !Number.isFinite(used)
      || used < 0 || used > 100 || Math.abs(100 - used - row.remaining) > .01) return null;
  return row;
}
