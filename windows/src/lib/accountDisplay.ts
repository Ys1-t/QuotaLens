import { useMemo } from "react";
import type { Account } from "./accountUsage";
import { getPref, setPref, usePrefsVersion } from "./prefs";

export const ACCOUNT_DISPLAY_KEY = "ql-account-display-v1";
export type AccountDisplay = { pinned: ReadonlySet<string>; hidden: ReadonlySet<string> };
type DisplayChange = { pinned?: boolean; hidden?: boolean };
const publicId = (id: unknown): id is string => typeof id === "string" && /^[0-9a-f]{16}$/.test(id);
const ids = (raw: unknown) => new Set<string>(Array.isArray(raw) ? raw.filter(publicId) : []);

function read() {
  const saved = getPref<{ pinned?: unknown; hidden?: unknown } | null>(ACCOUNT_DISPLAY_KEY, null);
  return { pinned: ids(saved?.pinned), hidden: ids(saved?.hidden) };
}

export function getAccountDisplay(): AccountDisplay {
  return read();
}

export function useAccountDisplay(): AccountDisplay {
  const version = usePrefsVersion([ACCOUNT_DISPLAY_KEY]);
  return useMemo(getAccountDisplay, [version]);
}

/** Apply one preference write to a single account or a filtered selection. */
export function setAccountDisplay(id: string | readonly string[], patch: DisplayChange): void {
  const current = read();
  let changed = false;
  for (const key of ["pinned", "hidden"] as const) {
    const value = patch[key];
    if (typeof value !== "boolean") continue;
    for (const item of typeof id === "string" ? [id] : id) {
      if (!publicId(item) || current[key].has(item) === value) continue;
      if (value) current[key].add(item);
      else current[key].delete(item);
      changed = true;
    }
  }
  if (changed) setPref(ACCOUNT_DISPLAY_KEY, { pinned: [...current.pinned], hidden: [...current.hidden] });
}

/** For display lists only. Billing, usage and automatic refresh use the full ledger. */
export function displayAccounts<T extends { id: string }>(
  rows: readonly T[], display: AccountDisplay = getAccountDisplay()
): T[] {
  const first: T[] = [], rest: T[] = [];
  for (const row of rows) {
    if (!display.hidden.has(row.id)) (display.pinned.has(row.id) ? first : rest).push(row);
  }
  return first.concat(rest);
}

export function exportableAccounts(accounts: Account[]) {
  const { hidden } = getAccountDisplay();
  const seen = new Set<string>();
  return accounts.filter(a => {
    if (!publicId(a.id) || a.pendingLogin || hidden.has(a.id) || seen.has(a.id)
        || (a.platform !== "codex" && a.platform !== "antigravity")) return false;
    seen.add(a.id);
    return true;
  });
}
