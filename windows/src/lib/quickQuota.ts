import { accountProfile, poolValue, type Account, type AccountPrefs, type Pool, type Snapshot } from "./accountUsage";
import { displayAccounts, type AccountDisplay } from "./accountDisplay";
import { knownBalance } from "./balance";
import { availableReading, recentReading } from "./quotaSources";

export type QuickRow = Pick<Account,"id"|"platform"|"active"|"cliActive"|"plan"|"windows"|"pendingLogin"|"imported"> &
  { connected?: boolean; profileError?: string; profilePaused?: boolean };
export type QuickReport = { now: number; accounts: QuickRow[]; preview?: boolean };

export function quickReport(data: Snapshot): QuickReport {
  return { now: data.now, accounts: data.accounts.map(account => {
    const { id, platform, active, cliActive, plan, windows, pendingLogin } = account;
    const profile = accountProfile(data, account);
    return { id, platform, active, cliActive, plan, windows, pendingLogin, imported: account.imported,
      connected: !!profile && !profile.paused, profilePaused: profile?.paused, profileError: profile?.paused ? undefined : profile?.error };
  }) };
}
export type Focus = "live"|"all"|"low";
export const ALERT_KEY = "ql-low-limit";
export function threshold(input: unknown) {
  return input === 0 || input === 10 || input === 20 || input === 30 ? input : 20;
}

export function validReading(w: Pool, now: number) {
  return w.observedAt != null && Number.isFinite(w.observedAt) && w.observedAt>0 && w.observedAt<=now &&
    knownBalance(w.remaining);
}
export const validBalance = availableReading;
export function isLow(w: Pool, now: number, limit: number, imported = false) {
  return limit>0 && recentReading(w,now,imported) && w.remaining!<=limit;
}

export function quickRows(report: QuickReport, display: AccountDisplay, now: number, limit: number) {
  const rows = report.accounts.filter(a=> !a.pendingLogin).map(a => {
    // A cached observation cannot come from after the report that supplied it,
    // even if the system clock is adjusted before the panel is shown again.
    const readings=a.windows.filter(w=>validBalance(w,now) && w.observedAt!<=report.now);
    const pinned=display.pinned.has(a.id);
    const connected=!!a.connected && !a.profilePaused;
    const profileError=a.profilePaused ? undefined : a.profileError;
    const live=a.active||connected;
    const frequent=live||(pinned&&!a.profilePaused);
    const low=live && !profileError && readings.some(w=>isLow(w,now,limit,a.imported));
    return {...a, connected,profileError,readings,pinned,live,frequent,low};
  });
  rows.sort((a,b)=>Number(b.active)-Number(a.active)||Number(b.live)-Number(a.live)||Number(b.low)-Number(a.low));
  return displayAccounts(rows, display);
}

// Dollars are tied to a single window. Never combine overlapping 5h and week limits.
export function quickValue(row:QuickRow, w:Pool, now:number, prefs:AccountPrefs) {
  if(!validBalance(w,now)) return null;
  return poolValue(row.platform,w,now,prefs.manual?.[w.key]);
}
