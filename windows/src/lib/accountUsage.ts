import { collectJSON } from "./collector";
import { windowExpiry } from "./quotaSources";
import { projectedCost } from "./quotaDetail";

export type Period = "today" | "7d" | "month" | "30d";
export type Platform = "codex" | "antigravity";
export type Daily = { day: string; cost: number; requests: number; tokens: number; unknown: number };
export type ChargeParts = { fresh: number; cached: number; output: number };
export type ChargeTier = ChargeParts & {
  tier: string; long: boolean; fallback: boolean; requests: number;
  inputRate: number; cacheRate: number; outputRate: number;
};
export type Model = { model: string; requests: number; input: number; cached: number; output: number;
  cost: number | null; charges?: ChargeParts & { savings: number; tiers: ChargeTier[] } | null };
export type QuotaSource = "imported" | "cockpit" | "cockpit-cache" | "cockpit-live" | "codex-log" | "codex-cli" | "agy-cli" | "antigravity-local";
export type Pool = {
  validUntil?: number | null; source?: QuotaSource; traceSources?: QuotaSource[];
  key: string; label: string; remaining: number | null; observedAt: number | null; resetAt: number | null;
  history: [number, number][]; trace?: [number, number][]; traceBreaks?: number[]; sampleCost: number | null; sampleDrop: number | null;
  sampleCount?: number; manualCount?: number; skipped?: number; sampleTokens: number; reason: string; expired?: boolean;
  estimateIssue?: string; issueCount?: number; excludedFluctuations?: number;
};
export type Account = {
  pendingLogin?: boolean; cliActive?: boolean;
  imported?: boolean; subscriptionUntil?: number; independent?: boolean; providerRef?: string;
  id: string; platform: Platform; label: string; plan: string; active: boolean; windows: Pool[];
  models: Model[]; basis: string; daily: Daily[]; createdAt?: number;
};
export type TimeSlot = { start: number; end: number };
export type Link = TimeSlot & { id: string };
export type SlotUsage = {
  end: number; requests: number; tokens: number; cost: number | null; unknown: number;
  models: { model: string; tokens: number }[]; otherModels: number;
};
export type AccountProfile = { profile: string; id: string | null; expected?: string; platform?: Platform; error?: string; paused?: boolean };
export type Snapshot = {
  connectors?: Record<Platform, boolean>;
  standalone?: { enabled: boolean; autoRefresh: boolean; imported: number; lastPoll?: number | null; lastRefresh?: number | null };
  profiles?: AccountProfile[];
  now: number; since: number; period: Period; accounts: Account[]; warnings: string[];
  unassigned: { platform: Platform; models: Model[]; daily: Daily[]; reasons: Record<string, number> }[];
  source?: string; latest?: number | null;
  links?: (Link & { requests: number })[]; linksInvalid?: boolean;
  eligible?: (TimeSlot & { requests: number })[];
  slotUsage?: Record<string, SlotUsage>;
  _slices?: import("./usageSlices").UsageSlices;
  incomplete?: Platform[];
};
export type AccountPrefs = { alias?: string; fee?: string; cycle?: "monthly" | "yearly"; renewal?: string; manual?: Record<string, string> };

// Older snapshots only supported isolated Codex sessions. A reserved identity
// or a matching account ID on another platform cannot authorize a refresh.
export const profilePlatform = (p: AccountProfile): Platform => p.platform ?? "codex";
export function accountProfile(data: Pick<Snapshot, "profiles">, account: Account) {
  if (account.pendingLogin) return;
  return data.profiles?.find(p => profilePlatform(p) === account.platform && p.id === account.id &&
    !p.expected && /^[a-f0-9]{16}$/.test(p.profile));
}

// Unverified handles can still carry the ID of a previously reserved account.
// An old retry link must never bypass that account's explicit pause.
export function retryableProfile(data: Pick<Snapshot, "profiles">, p: AccountProfile) {
  const id = p.id ?? p.expected;
  return !p.paused && /^[a-f0-9]{16}$/.test(p.profile) && (!id || !data.profiles?.some(other =>
    other.paused && other.id === id && profilePlatform(other) === profilePlatform(p)));
}

// Advance by calendar dates. A date range must not shift when daylight saving changes.
export function incompleteUsage(snapshot: Snapshot, platform: Platform | "all") {
  return (["codex","antigravity"] as const).filter(p => (platform === "all" || platform === p)
    && Array.isArray(snapshot.incomplete) && snapshot.incomplete.includes(p));
}

export function usageSeries(snapshot: Snapshot, platform: Platform | "all") {
  const buckets = new Map<string, Daily>();
  const date = new Date(snapshot.since * 1000);
  const end = new Date(snapshot.now * 1000);
  const two = (v: number) => String(v).padStart(2, "0");
  const add = (time: Date, hour?: number) => {
    const day = [time.getFullYear(), two(time.getMonth() + 1), two(time.getDate())].join("-")
      + (hour == null ? "" : "T" + two(hour));
    buckets.set(day, { day, cost: 0, tokens: 0, requests: 0, unknown: 0 });
  };
  if (snapshot.period === "today") {
    for (let hour = 0; hour <= end.getHours(); hour++) add(date, hour);
  } else {
    for (let i = 0; date <= end && i < 31; i++) {
      add(date);
      date.setDate(date.getDate() + 1);
    }
  }
  for (const group of [...snapshot.accounts, ...snapshot.unassigned]) {
    if (platform !== "all" && group.platform !== platform) continue;
    for (const point of group.daily ?? []) {
      const target = buckets.get(point.day);
      if (target) {
        target.cost += point.cost;
        target.tokens += point.tokens;
        target.requests += point.requests;
        target.unknown += point.unknown;
      }
    }
  }
  return Array.from(buckets.values());
}

export function sumModels(rows: Model[]) {
  return rows.reduce((sum, m) => {
    sum.tokens += m.input + m.output;
    sum.requests += m.requests;
    if (m.cost != null && Number.isFinite(m.cost)) sum.cost += m.cost;
    else sum.unknown += 1;
    return sum;
  }, { tokens: 0, cost: 0, requests: 0, unknown: 0 });
}

export function positive(input?: string): number | null {
  if (!input || !/^\d{1,9}(?:\.\d{0,4})?$/.test(input.trim())) return null;
  const value = Number(input);
  return Number.isFinite(value) && value > 0 ? value : null;
}

// datetime-local carries no zone. Convert at the event date, including its DST offset.
export function localDateTime(epoch: number) {
  const d = new Date(epoch * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}

// A custom interval can cut through a group. Never display the price for a
// whole group against an edited interval or a different scan's request count.
export function slotSummary(data: Snapshot, start: number, end: number) {
  const row = data.slotUsage?.[String(start)];
  if (!row || row.end !== end || !data.eligible?.some(s =>
    s.start === start && s.end === end && s.requests === row.requests)) return;
  return row;
}

export function linkIssue(link: Link, data: Snapshot) {
  const { start, end, id } = link;
  const rows = data.links ?? [];
  if (data.linksInvalid || rows.length >= 128) return "limit";
  if (!Number.isInteger(start) || !Number.isInteger(end) || start >= end || start < data.since
      || end > data.now + 1 || end - start > 35 * 86400) return "time";
  if (rows.some(r => start < r.end && end > r.start)) return "overlap";
  const eligible = data.eligible ?? [];
  if (!eligible.some(r => start < r.end && end > r.start)
      && !(eligible.length === 100 && start < eligible[eligible.length-1].start)) return "empty";
  const account = data.accounts.find(a => a.platform === "codex" && a.id === id);
  if (!account || account.pendingLogin || !/^[a-f0-9]{16}$/.test(id)) return "account";
  if (start < (account.createdAt ?? 0)) return "created";
  return null;
}

export function poolValue(platform: Platform, pool: Pool | undefined, now: number, reference?: string) {
  if (!pool) return null;
  const { remaining, resetAt, sampleCost, sampleDrop, observedAt } = pool;
  if (pool.expired || !observedAt || observedAt < 0 || observedAt > now || !(windowExpiry(pool) > now)
      || remaining == null || !Number.isFinite(remaining) || remaining < 0 || remaining > 100) return null;
  const manual = positive(reference);
  const calculated = pool.reason || !pool.sampleTokens || sampleDrop == null || sampleDrop < 3 || sampleDrop > 100 ? null : projectedCost({
    tool: platform, used_pct: sampleDrop, cost: sampleCost, tokens: pool.sampleTokens, start: observedAt,
    end: resetAt ?? now, current: true, approx: true, devices: {},
  });
  const full = manual ?? calculated;
  if (full == null) return null;
  const left = full * remaining / 100;
  const tokens = manual == null && sampleDrop && pool.sampleTokens > 0 ? Math.round(pool.sampleTokens * 100 / sampleDrop) : null;
  return { full, left, spent: full - left, manual: manual != null, tokens,
    remainingTokens: tokens == null ? null : Math.round(tokens * remaining / 100),
    month: pool.key.endsWith("weekly") ? full * 30 / 7 : null };
}

type PeriodData = Pick<Snapshot, "period" | "since" | "unassigned" | "eligible" | "slotUsage" | "links" | "warnings" | "source" | "latest"> & {
  accounts: (Pick<Account, "id" | "models" | "daily"> & Partial<Pick<Account, "basis" | "platform">>)[];
};
type AccountWire = Snapshot & { _periods?: Partial<Record<Period, PeriodData>> };
type Reports = Map<Period, Snapshot>;
const periods: Period[] = ["today", "7d", "month", "30d"];
// A page retains its displayed snapshot while a new scan is in flight. Its other
// ranges must come from exactly that scan, including the same account windows.
let siblings = new WeakMap<Snapshot, Reports>();
let pending: Promise<Reports> | undefined;
const waiting = new Map<Period, Promise<Snapshot>>();
let reports: Reports = new Map();

function splitPeriods(raw: AccountWire, requested: Period): Reports {
  if (!Array.isArray(raw?.accounts) || raw.period !== requested || !Array.isArray(raw.unassigned) ||
      !Number.isFinite(raw.now) || !Array.isArray(raw.warnings) ||
      raw.accounts.some(a => !a || typeof a.id !== "string") ||
      new Set(raw.accounts.map(a => a.id)).size !== raw.accounts.length) throw new Error("Invalid account snapshot");
  const { _periods, ...base } = raw;
  const batch: Reports = new Map([[requested, base]]);
  for (const period of periods) {
    const part = _periods?.[period];
    if (period === requested || !part || part.period !== period || !Number.isFinite(part.since) || part.since > base.now ||
        !Array.isArray(part.accounts) || !Array.isArray(part.unassigned) ||
        part.accounts.length !== base.accounts.length || part.accounts.some(a => !a || typeof a.id !== "string")) continue;
    const rows = new Map(part.accounts.map(a => [a.id, a]));
    if (rows.size !== part.accounts.length || !base.accounts.every(a => {
      const row = rows.get(a.id);
      return row && (!row.platform || row.platform === a.platform) && Array.isArray(row.models) && Array.isArray(row.daily);
    })) continue;
    const accounts = base.accounts.map(a => {
      const r = rows.get(a.id)!;
      // Only accept time-dependent fields. Identity, login state and quota
      // traces are immutable and shared across time ranges.
      return { ...a, models: r.models, daily: r.daily, basis: r.basis ?? a.basis };
    });
    batch.set(period, { ...base, period, accounts, since: part.since, unassigned: part.unassigned,
      warnings: part.warnings ?? base.warnings, eligible: part.eligible ?? [], slotUsage: part.slotUsage, links: part.links ?? base.links,
      source: part.source ?? base.source, latest: "latest" in part ? part.latest : base.latest });
  }
  for (const snap of batch.values()) siblings.set(snap, batch);
  return batch;
}

export function sameScan(snapshot: Snapshot | null, period: Period): Snapshot | null {
  if (!snapshot || new Date(snapshot.now * 1000).toDateString() !== new Date().toDateString()) return null;
  return siblings.get(snapshot)?.get(period) ?? null;
}

let recent: Snapshot | null = null;
let generation = 0;
let revision = 0;
const ACTIVE_KEY = "ql-active-codex-v1";
const AG_KEY = "ql-active-ag-v1";
const fresh = (at: number) => Number.isFinite(at) && at <= Date.now() / 1000 && Date.now() / 1000 - at <= 90;

// The tray webview cannot run the collector. Share just the active subscription,
// never a user name, conversation, model ledger, or the rest of the account list.
function publishAccount(data: Snapshot | null) {
  recent = data;
  try {
    const ag = data?.accounts.filter(a => a.active && a.platform === "antigravity");
    if (data && fresh(data.now) && ag?.length === 1 && /^[a-f0-9]{16}$/.test(ag[0].id)
        && /^[a-f0-9]{64}$/.test(ag[0].providerRef ?? "")) {
      const { id, plan, providerRef, windows } = ag[0];
      localStorage.setItem(AG_KEY, JSON.stringify({ id, plan, providerRef, now: data.now,
        windows: windows.map(w => ({ ...w, history: [], trace: undefined, traceBreaks: undefined, traceSources: undefined })) }));
    } else localStorage.removeItem(AG_KEY);
    const active = data?.accounts.filter(a => a.active && a.platform === "codex");
    if (!data || !fresh(data.now) || active?.length !== 1 || !/^[a-f0-9]{16}$/.test(active[0].id)) {
      localStorage.removeItem(ACTIVE_KEY);
      return;
    }
    const { id, plan, windows } = active[0];
    localStorage.setItem(ACTIVE_KEY, JSON.stringify({ now: data.now, id, plan,
      windows: windows.map(w => ({ ...w, history: [], trace: undefined, traceBreaks: undefined, traceSources: undefined })) }));
  } catch { /* WebView local storage can be disabled. Main-window snapshots still work. */ }
}

// Reuse a just-collected main-window result on navigation. All periods contain
// the same seven-day quota traces. Never substitute the tray summary here.
export function recentReport(period?: Period): Snapshot | null {
  const snapshot = displayReport(period);
  return snapshot && Date.now() / 1000 - snapshot.now <= 30 ? snapshot : null;
}

// A navigation may display a verified reading while the normal refresh clock
// revalidates it. Never carry a date or an account across the local midnight.
export function displayReport(period?: Period): Snapshot | null {
  const snapshot = period ? reports.get(period) : recent;
  if (!snapshot || !fresh(snapshot.now)) return null;
  if (new Date(snapshot.now * 1000).toDateString() !== new Date().toDateString()) return null;
  return snapshot;
}

export function getRecentSnapshot(platform: Platform = "codex"): Snapshot | null {
  if (recent && fresh(recent.now)) return recent;
  try {
    const item = JSON.parse(localStorage.getItem(platform === "codex" ? ACTIVE_KEY : AG_KEY) ?? "null");
    if (platform === "antigravity" && !/^[a-f0-9]{64}$/.test(item?.providerRef ?? "")) return null;
    if (!item || !fresh(item.now) || typeof item.id !== "string" || !/^[a-f0-9]{16}$/.test(item.id)
        || typeof item.plan !== "string" || !Array.isArray(item.windows) || !item.windows.every((w: Pool) =>
          w && typeof w.key === "string" && typeof w.label === "string"
          && (w.remaining == null || Number.isFinite(w.remaining)))) return null;
    const account: Account = { platform, label: platform, active: true, providerRef: item.providerRef,
      id: item.id, plan: item.plan, windows: item.windows, daily: [], models: [], basis: "" };
    return { now: item.now, since: item.now, period: "7d", accounts: [account], warnings: [], unassigned: [] };
  } catch { return null; }
}

export function invalidateAccounts() {
  ++revision;
  ++generation;
  pending = undefined;
  waiting.clear();
  siblings = new WeakMap();
  reports = new Map();
  publishAccount(null);
}

// A mutation or a verified change must bypass scans started before it.
// A committed report can be reused by listeners, including a newly mounted tab.
export function notifyAccountsChanged(committed = false) {
  if (!committed) invalidateAccounts();
  if (typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new CustomEvent("tokei:account-refresh", { detail: { committed } }));
  }
}
export const isCommittedRefresh = (e: Event) => (e as CustomEvent).detail?.committed === true;

// Concurrent mounts and a fast change of page share one collector process.
// Calling this function directly still means refresh, not a cache lookup.
export function loadAccounts(period: Period): Promise<Snapshot> {
  const cached = waiting.get(period);
  if (cached) return cached;
  const current = pending;
  if (current) {
    const started = revision;
    return current.then(batch => {
      if (started !== revision) throw new Error("Account data changed while loading");
      // A legacy collector may return only the explicitly requested period.
      return batch.get(period) ?? loadAccounts(period);
    });
  }
  const sequence = ++generation;
  const started = revision;
  const request = collectJSON<AccountWire>(["--account-usage", period, "--local-only", "--all-periods"]).then(raw => {
    if (started !== revision) throw new Error("Account data changed while loading");
    const batch = splitPeriods(raw, period);
    if (sequence === generation) {
      // Older collectors have no overlays. Preserve their existing one-period
      // navigation cache only while every account and connection is unchanged.
      if (!raw._periods && recent && recent.accounts.length === raw.accounts.length &&
          recent.accounts.every((a,i) => {
            const b = raw.accounts[i];
            return b.id === a.id && b.platform === a.platform && b.active === a.active &&
              a.cliActive === b.cliActive && a.plan === b.plan && a.pendingLogin === b.pendingLogin;
          }) && JSON.stringify(recent.profiles) === JSON.stringify(raw.profiles)) {
        reports.set(period, batch.get(period)!);
      } else reports = batch;
      publishAccount(batch.get(period)!);
    }
    return batch;
  }).catch(error => {
    if (sequence === generation) { reports = new Map(); publishAccount(null); }
    throw error;
  }).finally(() => {
    if (pending === request) { pending = undefined; waiting.clear(); }
  });
  pending = request;
  const result = request.then(batch => {
    if (started !== revision) throw new Error("Account data changed while loading");
    return batch.get(period)!;
  });
  waiting.set(period, result);
  return result;
}
