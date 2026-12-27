import { type Account, type AccountPrefs, type Daily, type Model, sumModels } from "./accountUsage";
import { balancePercent } from "./balance";
import { monthlyFee } from "./billingCalendar";
import { getPref } from "./prefs";

export const platforms = { codex: "Codex", antigravity: "Antigravity" };
export const accountPrefs = (account: Account) => getPref<AccountPrefs>("aq-v1-" + account.id, {});
export const accountName = (account: Account) => accountPrefs(account).alias || account.label;
export const accountPlan = (account: Account) => ({ ...accountPrefs(account), id: account.id });

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });
export const money = (value?: number | null) => value == null ? "—" : value > 0 && value < .01 ? "<$0.01" : usd.format(value);
// Reconcile three displayed amounts to the cent. Keep the original precision
// for projections, ratios and genuine sub-cent values. Use the same decimal
// rounding as the USD formatter, including half-cent boundaries.
const decimal = new Intl.NumberFormat("en-US", { useGrouping: false, maximumFractionDigits: 2 });
const displayedCents = (n: number) => Math.round(Number(decimal.format(n)) * 100);
export function spentMoney(value?: { full: number | null; left: number | null; spent: number | null } | null) {
  if (value?.full == null || value.left == null || value.spent == null || value.spent < .01 ||
      (value.left > 0 && value.left < .01)) return money(value?.spent);
  return money((displayedCents(value.full) - displayedCents(value.left)) / 100);
}
export const percent = balancePercent;
export function subtotal(rows: Model[]) {
  const { unknown, cost } = sumModels(rows);
  return rows.length === unknown ? "—" : money(cost) + (unknown ? "*" : "");
}
export function dailyAmount(row: Daily) {
  return row.requests && row.unknown === row.requests ? "—" : money(row.cost) + (row.unknown ? "*" : "");
}

// Only compare like with like. Unassigned work and accounts without a known
// subscription price cannot go into the numerator of the multiple.
export function subscriptionTotals(accounts: Account[]) {
  let fees = 0, count = 0;
  const matched: Model[] = [];
  for (const account of accounts) {
    const amount = monthlyFee(accountPlan(account));
    if (amount === null) continue;
    fees += amount;
    count++;
    matched.push(...account.models);
  }
  const { cost, unknown } = sumModels(matched);
  return { fees, count, matchedCost: subtotal(matched),
    multiple: fees && matched.length > unknown ? cost / fees : null, partial: unknown > 0 };
}
