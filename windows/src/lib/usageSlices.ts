import { modelLabel } from "./modelLabel";
import type { Account, Daily, Platform, Snapshot } from "./accountUsage";

export type Metric = "cost" | "tokens" | "requests";
type Point = [requests: number, input: number, cached: number, output: number, cost: number, unknown: number];
export type UsageSlices = Record<string, Record<string, Record<string, Point> | null>>;
export type UsageRow = Daily & {
  key: string;
  account?: Account;
  platform?: Platform;
  hidden?: boolean;
  unassigned?: boolean;
  model?: string;
  input?: number;
  output?: number;
  cached?: number;
  parts?: UsageRow[];
};

function empty(day: string, key: string): UsageRow {
  return {key, day, tokens: 0, requests: 0, cost: 0, unknown: 0};
}

function add(to: UsageRow, v: Daily) {
  to.tokens += v.tokens;
  to.requests += v.requests;
  to.cost += v.cost;
  to.unknown += v.unknown;
}

function addModel(to: UsageRow, v: UsageRow) {
  add(to,v);
  to.input = (to.input ?? 0) + v.input!;
  to.cached = (to.cached ?? 0) + v.cached!;
  to.output = (to.output ?? 0) + v.output!;
}

// Model lists are optional. Never extrapolate an hour from the whole period,
// or a partial model list from a damaged or outdated report.
function readModels(timeline: UsageSlices[string] | undefined, row: UsageRow) {
  if (!timeline || typeof timeline !== "object") return;
  const result = new Map<string,UsageRow>();
  const sum = empty(row.day, "");
  for (const [stamp, bucket] of Object.entries(timeline)) {
    if (stamp !== row.day && !(row.day.length === 10 && stamp.startsWith(row.day + "T") && /^([01]\d|2[0-3])$/.test(stamp.slice(11)))) continue;
    if (!bucket || typeof bucket !== "object" || Array.isArray(bucket)) return;
    for (const [id, point] of Object.entries(bucket)) {
      if (!Array.isArray(point) || point.length !== 6 || point.some((value,i) =>
        value < 0 || !Number.isFinite(value) || (i !== 4 && !Number.isSafeInteger(value)))) return;
      const [requests, input, cached, output, cost, unknown] = point;
      if (requests === 0 || unknown > requests || cached > input || (unknown === requests && cost > 0)) return;
      const model = modelLabel(id);
      const key = row.platform + "/" + model;
      const part = result.get(key) ?? { ...empty(row.day,key), model, platform:row.platform };
      const piece = { day:row.day, key, requests, input, cached, output, cost, unknown, tokens: input + output };
      addModel(part,piece);
      add(sum,piece);
      result.set(key,part);
    }
  }
  if (row.tokens !== sum.tokens || row.requests !== sum.requests || row.unknown !== sum.unknown ||
      Math.abs(sum.cost - row.cost) > 1e-8 * Math.max(1,row.cost)) return;
  return [...result.values()];
}

export const byUsage = (metric: Metric) => (a: UsageRow,b: UsageRow) =>
  b[metric] - a[metric] || b.tokens - a.tokens || b.requests - a.requests;

export function usageAt(data: Snapshot, platform: Platform | "all", visible: Account[], stamp: string) {
  const shown = new Set(visible.map(a => a.id));
  const total = empty(stamp,"total"), hidden = { ...empty(stamp,"hidden"), hidden:true };
  const accounts: UsageRow[] = [];
  const byModel = new Map<string, UsageRow>();
  let complete = true;
  for (const item of [...data.accounts, ...data.unassigned]) {
    if (platform !== "all" && item.platform !== platform) continue;
    const account = "id" in item ? item : undefined;
    const key = account?.id ?? item.platform;
    const row = empty(stamp,key);
    for (const d of item.daily ?? []) {
      if (d.day === stamp || (stamp.length === 10 && d.day.startsWith(stamp + "T"))) add(row, d);
    }
    if (!row.requests) continue;
    add(total,row);
    if (account && !shown.has(key)) {
      // Do not retain a hidden alias, ID or even a unique model as a side channel.
      add(hidden,row);
      continue;
    }
    row.account = account;
    row.platform = item.platform;
    row.unassigned = !account;
    row.parts = readModels(data._slices?.[key], row);
    accounts.push(row);
    if (!row.parts) {
      complete = false;
      continue;
    }
    for (const part of row.parts) {
      const model = byModel.get(part.key) ?? { ...empty(stamp, part.key), model:part.model, platform:part.platform, parts:[] };
      addModel(model, part);
      model.parts!.push({ ...part, key, account, unassigned: !account, model:undefined });
      byModel.set(part.key,model);
    }
  }
  if (hidden.requests) accounts.push(hidden);
  const models = complete && byModel.size ? [...byModel.values()] : [];
  if (hidden.requests && models.length) models.push(hidden);
  return { total, accounts, models, complete };
}

// Reuse the regular account CSV path, including its final visibility and ID
// checks at save time. Never fall back to exporting the entire period.
export function intervalAccounts(rows: UsageRow[]): Account[] {
  const result: Account[] = [];
  for (const row of rows) {
    if (!row.account || row.account.pendingLogin || !row.parts?.length) continue;
    result.push({...row.account, models:row.parts.map(part=>({
      model:part.model ?? "", requests:part.requests,
      input:part.input!, cached:part.cached!, output:part.output!,
      cost:part.unknown ? null : part.cost,
    }))});
  }
  return result;
}
