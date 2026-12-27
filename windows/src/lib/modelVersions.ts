import type { AccountPrefs, Platform } from "./accountUsage";
import { collectJSON } from "./collector";
import { getPref } from "./prefs";

export type VersionKind = "requested" | "context" | "server" | "display" | "internal" | "unknown";
export type WindowDays = 1 | 7 | 30;
export type Source = Platform | "all";
export type VersionAccount = { platform: Platform; id: string; label: string | null };
export type Evidence = {
  platform: Platform;
  account: string | null;
  requested: string | null;
  observed: string | null;
  kind: VersionKind;
};
export type RequestRow = [at: number, group: number, tokens: number];
export type ServerReport = { at: number; requested: string; observed: string };
export type VersionSnapshot = {
  version: 1;
  start: number;
  now: number;
  accounts: VersionAccount[];
  groups: Evidence[];
  rows: RequestRow[];
  reports: ServerReport[];
  warnings: string[];
};
export type Filters = { days: WindowDays; platform: Source; account: string; search: string };
export type Comparison = Evidence & {
  key: string;
  first: number;
  last: number;
  count: number;
  direct: number;
  variants: number;
};
export type FirstSeen = Evidence & {
  key: string;
  at: number;
  previous: string | null;
  count: number;
};
export type ModelChange = Evidence & { at: number; previous: string; key: string };
export type Activity = { at: number; latest: Evidence; bars: number[]; count: number; assigned: number };
export const platformName = (p: Platform) => p === "codex" ? "Codex" : "Antigravity";
export const ownerName = (a: VersionAccount) => a.label || platformName(a.platform) + " · " + a.id.slice(0, 4);
export const versionArgs = ["--token-usage", "versions", "30d", "--local-only"];
const terminalKinds = new Set<VersionKind>(["internal", "server"]);

// Only data from the dedicated local command belongs here. In particular, a
// legacy collector's error object is not an empty, successful observation.
function validSnapshot(s: VersionSnapshot): boolean {
  if (s?.version !== 1 || !Number.isSafeInteger(s.now) || s.now <= 0 || s.start !== s.now - 30 * 86400 ||
      !Array.isArray(s.accounts) || !Array.isArray(s.groups) || !Array.isArray(s.reports) ||
      !Array.isArray(s.warnings) || !Array.isArray(s.rows)) return false;
  let before = s.now;
  const ids = new Map(s.accounts.map(a => [a.id, a.platform]));
  const label = (x: unknown) => typeof x === "string" && x.length > 0 && x.length <= 120;
  return s.accounts.every(a => /^[a-f0-9]{16}$/.test(a.id) && (a.label === null || label(a.label))) &&
    s.groups.every(g => (g.platform === "codex" ? ["requested", "context", "server", "unknown"] :
      g.platform === "antigravity" ? ["display", "internal", "unknown"] : []).includes(g.kind) &&
      (g.account === null || ids.get(g.account) === g.platform) &&
      (g.requested === null || label(g.requested)) &&
      (terminalKinds.has(g.kind) ? label(g.observed) : g.observed === null)) &&
    s.reports.every(r => Number.isSafeInteger(r.at) && r.at >= s.start && r.at <= s.now &&
      label(r.requested) && label(r.observed)) &&
    s.rows.every(([at, i, n]) => {
      if (!Number.isSafeInteger(at) || at > before || at < s.start || !Number.isInteger(i) ||
          !s.groups[i] || !Number.isSafeInteger(n) || n < 0) return false;
      before = at;
      return true;
    });
}

// Memory only, no emails or model labels in preferences or usage previews.
// Share in-flight work between mount, refresh and changes of tab.
let cached: VersionSnapshot | undefined;
let loaded = 0;
let busy: Promise<VersionSnapshot> | undefined;
let revision = 0;
export function lastVersions() { return cached; }
export function invalidateVersions() {
  revision++;
  cached = undefined;
  busy = undefined;
}
// Loaded lazily on the first visit. Keep the small invalidation listener when
// leaving the tab so a removed account can never reappear from a warm cache.
if (typeof window !== "undefined") window.addEventListener("tokei:account-refresh", invalidateVersions);
export function readVersions(force = false) {
  if (busy) return busy;
  const age = Date.now() - loaded;
  if (!force && cached && age >= 0 && age < 60_000) return Promise.resolve(cached);
  const started = revision;
  busy = collectJSON<VersionSnapshot>(versionArgs).then(data => {
    if (revision !== started || !validSnapshot(data)) throw new Error("Invalid model evidence");
    cached = data;
    loaded = Date.now();
    return data;
  }).finally(() => { if (revision === started) busy = undefined; });
  return busy;
}

// Never compare unrelated accounts, two manually selected models, or two
// generations without an explicit selection. The backend strips unsafe fields.
const familyKey = (g: Evidence) => g.account && g.requested && g.observed
  ? JSON.stringify([g.platform, g.account, g.requested]) : null;
const keyOf = (g: Evidence) => JSON.stringify([g.platform, g.account, g.requested, g.observed]);
type Family = {
  ids: Set<string>; latest: string | null; at: number; prior: string | null;
  pending?: ModelChange;
};

// No ordering exists within the same second. Wait until the entire group
// is known before emitting a transition. An A → B → A sequence retains both.
function recordId(f: Family, g: Evidence, at: number, key: string, keep: boolean, changes: ModelChange[]) {
  const id = g.observed!;
  f.ids.add(id);
  if (at !== f.at) {
    if (f.pending) changes.push(f.pending);
    f.prior = f.latest;
    f.latest = id;
    f.at = at;
    f.pending = undefined;
    if (keep && f.prior && f.prior !== id) f.pending = { ...g, at, key, previous: f.prior };
  } else if (id !== f.latest) {
    f.latest = null;
    f.pending = undefined;
  }
}

export function versionView(s: VersionSnapshot, filters: Filters, display: { hidden: ReadonlySet<string>; pinned: ReadonlySet<string> }) {
  const { days, platform, account, search } = filters;
  const start = s.now - days * 86400;
  const needle = search.trim().toLowerCase();
  const allowed = (p: Platform, id: string | null) =>
    (platform === "all" || platform === p) && (!id || !display.hidden.has(id));
  const accounts = s.accounts.filter(a => allowed(a.platform, a.id))
    .sort((a, b) => Number(display.pinned.has(b.id)) - Number(display.pinned.has(a.id)))
    .map(a => {
      const alias = getPref<AccountPrefs>("aq-v1-" + a.id, {})?.alias;
      return { ...a, label: typeof alias === "string" && alias.trim() ? alias.trim() : ownerName(a) };
    });
  const names = new Map<string, number>();
  for (const a of accounts) names.set(a.label, (names.get(a.label) ?? 0) + 1);
  for (const a of accounts) if (names.get(a.label)! > 1) a.label += " · " + a.id.slice(0,4);
  const owners = new Map(accounts.map(a => [a.id, ownerName(a)]));
  const flags = s.groups.map(g => {
    const inScope = allowed(g.platform, g.account) && (!account || (g.account ?? "unassigned") === account);
    const match = !needle || [g.requested, g.observed, g.account && owners.get(g.account), platformName(g.platform)]
      .some(x => x?.toLowerCase().includes(needle));
    return { inScope, match, key: keyOf(g), family: familyKey(g) };
  });
  const activities = new Map<Platform, Activity>();
  const rollup = new Map<string, Comparison>();
  const families = new Map<string, Family>();
  const initial = new Map<string, FirstSeen>();
  const changes: ModelChange[] = [];
  const rows: RequestRow[] = [];
  let unassigned = 0;
  // Chronological iteration over the entire 30-day observation window. A
  // shorter view must not make an older ID look like it just appeared.
  for (let i = s.rows.length - 1; i >= 0; i--) {
    const row = s.rows[i];
    const [at, index] = row;
    const g = s.groups[index];
    const { inScope, match, key, family } = flags[index];
    if (!inScope) continue;
    if (g.account && (g.observed || g.requested)) {
      let entry = initial.get(key);
      if (!entry) {
        entry = { ...g, at, key, previous: null, count: 0 };
        initial.set(key, entry);
      }
      entry.count++;
      if (family && g.observed) {
        let f = families.get(family);
        if (!f) {
          f = { ids: new Set(), latest: null, at: -1, prior: null };
          families.set(family, f);
        }
        recordId(f, g, at, key, match && at >= start, changes);
      }
    }
    if (at < start || !match) continue;
    rows.push(row);
    if (!g.account) unassigned++;
    let item = rollup.get(key);
    if (!item) {
      item = { ...g, key, first: at, last: at, count: 0, direct: 0, variants: 0 };
      rollup.set(key, item);
    }
    item.last = at;
    item.kind = g.kind;
    item.count++;
    if (g.kind === "requested" || g.kind === "server") item.direct++;
    let activity = activities.get(g.platform);
    if (!activity) {
      activity = { at, latest: g, bars: Array(days === 1 ? 24 : days === 7 ? 28 : 30).fill(0), count: 0, assigned: 0 };
      activities.set(g.platform, activity);
    }
    activity.at = at;
    activity.latest = g;
    activity.count++;
    if (g.account) activity.assigned++;
    const bin = Math.min(activity.bars.length - 1, Math.floor((at - start) * activity.bars.length / (s.now - start)));
    activity.bars[bin]++;
  }
  for (const f of families.values()) if (f.pending) changes.push(f.pending);
  changes.sort((a,b) => b.at - a.at);
  for (const change of changes) {
    const first = initial.get(change.key);
    if (first && first.at === change.at) first.previous = change.previous;
  }
  const compare = [...rollup.values()];
  for (const entry of compare) {
    const family = familyKey(entry);
    if (family) entry.variants = families.get(family)?.ids.size ?? 0;
  }
  const rank = (row: Comparison) => row.account ? display.pinned.has(row.account) ? 0 : 1 : 2;
  compare.sort((a, b) => rank(a) - rank(b) || b.last - a.last || b.count - a.count);
  const firsts = [...initial.values()].filter(g => g.at >= start && rollup.has(g.key)).sort((a,b) => b.at - a.at);
  // Unlinked reports must disappear when an account is selected.
  const reports = account || platform === "antigravity" ? [] : s.reports.filter(r => r.at >= start &&
    (!needle || [r.requested, r.observed, "Codex"].some(t => t.toLowerCase().includes(needle))));
  return { accounts, owners, activities, rows: rows.reverse(), compare, firsts, changes, unassigned, reports,
    keys: flags.map(f => f.key), start };
}
export type VersionView = ReturnType<typeof versionView>;

// Use the earliest sighting across all display-name variants. Learning a
// missing label later must not trigger a second alert for the same ID.
export function unseenVersions(s: VersionSnapshot, cutoff: number, hidden: ReadonlySet<string>) {
  const first = new Map<string, {at: number; name: string; standalone: boolean; verified: boolean}>();
  if (cutoff <= 0 || cutoff >= s.now) return [];
  const keys = s.groups.map(g => {
    const name = g.observed || g.requested;
    return name && g.account && !hidden.has(g.account)
      ? JSON.stringify([g.platform, g.account, g.observed ? "observed" : "selected", name]) : null;
  });
  const visited = new Set<number>();
  for (let i = s.rows.length-1; i >= 0; i--) {
    const [at, index] = s.rows[i];
    const key = keys[index];
    if (!key || visited.has(index)) continue;
    visited.add(index);
    const g = s.groups[index];
    const verified = Boolean(g.observed || g.kind === "requested");
    if (!first.has(key)) first.set(key, { at, name: (g.observed || g.requested)!, standalone: false, verified });
    else if (verified) first.get(key)!.verified = true;
  }
  for (const r of s.reports) {
    const key = "diagnostic:" + r.observed;
    if ((first.get(key)?.at ?? Infinity) > r.at) {
      first.set(key, { at: r.at, name: r.observed, standalone: true, verified: true });
    }
  }
  return [...first.values()].filter(r => r.verified && r.at > cutoff).sort((a,b) => b.at - a.at);
}

// A cross-account comparison is a set comparison, not a sequence. Different
// request counts or different ordering of the same IDs are not a difference.
export function crossAccountDifferences(rows: Comparison[]) {
  const byName = new Map<string, Comparison[]>();
  for (const row of rows) {
    if (!row.account || !row.requested || !row.observed) continue;
    const key = JSON.stringify([row.platform, row.requested]);
    const bucket = byName.get(key);
    if (bucket) bucket.push(row);
    else byName.set(key, [row]);
  }
  const keys = new Set<string>();
  const matches: Comparison[] = [];
  let names = 0;
  for (const rows of byName.values()) {
    const accounts = new Map<string, string[]>();
    for (const row of rows) {
      const list = accounts.get(row.account!);
      if (list) list.push(row.observed!);
      else accounts.set(row.account!, [row.observed!]);
    }
    if (accounts.size < 2 || new Set([...accounts.values()].map(list => JSON.stringify(list.sort()))).size < 2) continue;
    names++;
    for (const row of rows) keys.add(row.key);
    matches.push(...rows);
  }
  return { matches, keys, names };
}
