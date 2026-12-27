import type { Account, Pool } from "./accountUsage";
import { recentReading } from "./quotaSources";
import { validBalance } from "./quickQuota";

export const ORDER_KEYS = ["weekly","short","30d","gemini-weekly","gemini-5h",
  "3p-weekly","3p-5h","gemini-argon-weekly"] as const;

export const COMPARE = {
  "headroom-codex": { name: "Codex", short: "short", long: ["weekly", "30d"] },
  "headroom-gemini": { name: "Gemini", short: "gemini-5h", long: ["gemini-weekly"] },
  "headroom-3p": { name: "Claude / GPT", short: "3p-5h", long: ["3p-weekly"] },
} as const;
export type CompareOrder = keyof typeof COMPARE;
export type QuotaOrder = "default" | "reset" | CompareOrder | (typeof ORDER_KEYS)[number];
export type Track = { family: string; short?: Pool; long?: Pool };
export const compareKeys = Object.keys(COMPARE) as CompareOrder[];
export const comparing = (key: string): key is CompareOrder => Object.prototype.hasOwnProperty.call(COMPARE,key);

export function inFamily(key: CompareOrder, pool: string) {
  const family = COMPARE[key];
  return pool === family.short || family.long.some(name => name === pool);
}

// Each short limit belongs to one model family. 30-day readings are never
// substituted for a weekly limit, even when both exist in the same ledger.
export function quotaTracks(a: Account): Track[] {
  const rows: Track[] = [];
  const pools = new Map(a.windows.map(p => [p.key, p]));
  function take(family: string, longKey: string, shortKey?: string) {
    const long = pools.get(longKey), short = shortKey ? pools.get(shortKey) : undefined;
    if (short || long) rows.push({ family, short, long });
    pools.delete(longKey);
    if (shortKey) pools.delete(shortKey);
  }
  if (a.platform === "codex") {
    take("Codex", "weekly", pools.has("weekly") || !pools.has("30d") ? "short" : undefined);
    take("30d", "30d", "short");
  } else {
    take("Gemini", "gemini-weekly", "gemini-5h");
    take("Claude / GPT", "3p-weekly", "3p-5h");
    take("Argon", "gemini-argon-weekly");
  }
  // Keep an unfamiliar quota accessible in the detail card. Never place
  // it under a known label or include it in a ranking by accident.
  return rows;
}

export function priorReading(a: Account, p: Pool, now: number, live: boolean) {
  return !live || !recentReading(p, now, a.imported);
}

export function nextReset(pools: (Pool | undefined)[], now: number, accept: (p: Pool) => boolean = () => true) {
  let first: Pool | undefined;
  for (const p of pools) {
    if (!p || !validBalance(p, now) || !p.resetAt || !Number.isFinite(p.resetAt) ||
        p.resetAt <= now || !accept(p)) continue;
    if (!first || p.resetAt < first.resetAt!) first = p;
  }
  return first;
}

// Compare observed headroom, never add windows or infer a missing 5h quota.
// Each group ranks independently. Stable ties preserve the user's pin order.
export function headroom(a: Account, key: CompareOrder, now: number, live: boolean) {
  const samePlatform = (a.platform === "codex") === (key === "headroom-codex");
  const matching = samePlatform ? a.windows.filter(p => inFamily(key, p.key)) : [];
  const current = matching.filter(p => validBalance(p,now) && !priorReading(a,p,now,live));
  const limit = current.reduce<Pool | undefined>((min,p) => !min || p.remaining! < min.remaining! ? p : min, undefined);
  const both = current.some(p => p.key === COMPARE[key].short) && current.some(p => p.key !== COMPARE[key].short);
  const state = !matching.length ? "other" : !limit ? "unknown" : limit.remaining === 0 ? "empty" :
    both && current.length === matching.length ? "paired" : "partial";
  return {state, limit} as const;
}

// Stable sort, preserve pin/current order for ties. Do not let a historical
// 100% or an expired timestamp outrank active, verified observations.
export function orderQuotaRows(accounts: Account[], key: QuotaOrder, now: number, live: (a: Account) => boolean,
  comparisons?: Map<string, ReturnType<typeof headroom>>) {
  if (key === "default") return accounts;
  const ranked = accounts.map(a => {
    const connected = live(a);
    if (comparing(key)) {
      const result = headroom(a,key,now,connected);
      comparisons?.set(a.id,result);
      const {state,limit} = result;
      const group = {paired:0, partial:1, empty:2, unknown:3, other:4}[state];
      return { a, group, score: -(limit?.remaining ?? 0) };
    }
    const use = (w: Pool) => !priorReading(a, w, now, connected);
    const visible = key === "reset" ? quotaTracks(a).flatMap(track => [track.long, track.short]) : [];
    const p = key === "reset" ? nextReset(visible, now, use) ?? nextReset(visible, now)
      : a.windows.find(w => w.key === key && validBalance(w, now));
    return { a, group: p ? (use(p) ? 0 : 1) : 2, score: p ? (key === "reset" ? p.resetAt! : -p.remaining!) : 0 };
  });
  ranked.sort((a,b) => a.group - b.group || a.score - b.score);
  return ranked.map(r => r.a);
}
