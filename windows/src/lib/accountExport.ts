import { exportableAccounts } from "./accountDisplay";
export { exportableAccounts } from "./accountDisplay";
import { poolValue, type Account, type Pool } from "./accountUsage";
import { monthlyFee } from "./billingCalendar";
import { call, inTauri } from "./collector";
import { L } from "./i18n";
import { windowExpiry } from "./quotaSources";
import { accountPlan, platforms } from "./subscription";

export type ExportKind = "quota" | "usage";
export type ExportInput = { accounts: Account[]; now: number; range: string };
type Cell = string | number | null | undefined;

function cell(value: Cell): string {
  if (value == null) return "";
  if (typeof value === "number") return Number.isFinite(value) && value >= 0 ? String(+value.toPrecision(15)) : "";
  // CSV quoting alone does not prevent spreadsheets from evaluating formulas.
  let text = value.replace(/[\u0000-\u001f\u007f\u2028\u2029]/g, " ");
  if (/^[\s\p{Cf}]*[=+\-@＝＋－＠]/u.test(text)) text = "'" + text;
  return '"' + text.replace(/"/g, '""') + '"';
}

function utc(seconds?: number | null) {
  if (!seconds || seconds <= 0 || !Number.isFinite(new Date(seconds * 1000).getTime())) return null;
  return new Date(seconds * 1000).toISOString().replace(".000Z", "Z");
}

function quotaCells(account: Account, pool: Pool | undefined, now: number, manual?: string): Cell[] {
  if (!pool) return [null, null, null, null, L("暂无读数"), null, null, null];
  const expired = pool.expired || (!!pool.observedAt && !(windowExpiry(pool) > now));
  const observed = pool.observedAt && pool.observedAt <= now ? utc(pool.observedAt) : null;
  const remaining = !expired && observed && pool.remaining != null && pool.remaining >= 0 && pool.remaining <= 100
    ? pool.remaining : null;
  const value = remaining == null ? null : poolValue(account.platform, pool, now, manual);
  const basis = expired ? L("已过期") : remaining == null ? L("暂无读数") : !value ? L("样本不足")
    : value.manual ? L("手填参照") : pool.manualCount ? L("含手动补录") : L("按样本估算");
  return [L(pool.label || pool.key), observed, utc(pool.resetAt), remaining, basis,
    value?.full, value?.spent, value?.left];
}

export function accountCsv(kind: ExportKind, { accounts, now, range }: ExportInput): string {
  const headers = kind === "quota" ? [
    L("额度窗口"), L("采样时间 (UTC)"), L("重置时间 (UTC)"), L("剩余 (%)"), L("估值依据"),
    L("满额 API 等值 (USD)"), L("已用 API 等值 (USD)"), L("剩余 API 等值 (USD)"), L("折合月费 (USD，账号首行)"),
  ] : [
    L("统计范围"), L("统计时间 (UTC)"), L("模型"), L("请求数"), L("非缓存输入 Token"),
    L("缓存输入 Token"), L("输出 Token"), L("API 等值 (USD)"),
  ];
  const rows: Cell[][] = [[L("平台"), L("账号短码"), ...headers]];
  const codes = new Map<string, number>();
  for (const a of exportableAccounts(accounts)) {
    // Prefix prevents Excel from converting all-digit IDs to numbers or dates.
    const prefix = "QL-" + a.id.slice(0, 8);
    const n = (codes.get(prefix) ?? 0) + 1;
    codes.set(prefix, n);
    const base = [platforms[a.platform], n === 1 ? prefix : prefix + "-" + n];
    if (kind === "quota") {
      const plan = accountPlan(a);
      const windows = a.windows.length ? a.windows : [undefined];
      windows.forEach((pool, i) => rows.push([...base,
        ...quotaCells(a, pool, now, pool && plan.manual?.[pool.key]), i === 0 ? monthlyFee(plan) : null]));
    } else {
      for (const m of a.models) {
        const valid = Number.isSafeInteger(m.cached) && m.cached >= 0 && m.cached <= m.input;
        rows.push([...base, range, utc(now), m.model, m.requests, valid ? m.input - m.cached : null,
          valid ? m.cached : null, m.output, m.cost]);
      }
    }
  }
  if (rows.length === 1) return "";
  return "\uFEFF" + rows.map(row => row.map(cell).join(",")).join("\r\n") + "\r\n";
}

export async function saveAccountCsv(kind: ExportKind, input: ExportInput): Promise<string | null> {
  const csv = accountCsv(kind, input);
  if (!csv) throw new Error("Empty export");
  if (inTauri) {
    const path = await call<string>("save_account_csv", { kind, csv });
    if (!path) throw new Error("No export path");
    return path;
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  link.download = "QuotaLens-" + kind + "-" + new Date(input.now * 1000).toISOString().slice(0, 10) + ".csv";
  try {
    document.body.appendChild(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  return null;
}
