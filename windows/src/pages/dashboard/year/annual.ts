import type { DashboardPayload } from "../types";
import { rankings } from "./insights";
import { positive } from "../../../lib/accountUsage";

const dayMs = 86_400_000;
const dateKey = (utc: number) => new Date(utc).toISOString().slice(0,10);
const safe = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;
const amount = (n: number | undefined) => n != null && n >= 0 && Number.isFinite(n) ? n : null;

export function annualData(payload: DashboardPayload, year: number, now = new Date()) {
  const first = Date.UTC(year, 0, 1);
  const size = (Date.UTC(year + 1, 0, 1) - first) / dayMs;
  const offset = (new Date(first).getUTCDay() + 6) % 7;
  const weeks = Math.ceil((size + offset) / 7);
  const local = dateKey(Date.UTC(now.getFullYear(),now.getMonth(),now.getDate()));
  const today = payload.story?.today;
  const through = today && /^\d{4}-\d\d-\d\d$/.test(today) && Number.isFinite(Date.parse(today)) &&
    dateKey(Date.parse(today)) === today ? today : local;
  const rows = new Map<string, number | null>();
  for (const r of payload.daily) {
    if (typeof r.date !== "string" || !r.date.startsWith(year+"-")) continue;
    // A duplicate daily row is ambiguous. Do not silently double count it.
    rows.set(r.date, rows.has(r.date) || !safe(r.tokens) ? null : r.tokens);
  }
  const months = Array<number>(12).fill(0);
  const peaks = Array<number>(12).fill(-1);
  const dates = Array.from({length:size}, (_, index) => {
    const date = dateKey(first + index * dayMs);
    const month = Number(date.slice(5,7)) - 1;
    const future = date > through;
    const tokens = future ? null : rows.has(date) ? rows.get(date)! : 0;
    if (tokens) months[month] += tokens;
    return {index, date, month, tokens, future, level:0};
  });
  const active = dates.filter(d => d.tokens).sort((a,b) => b.tokens! - a.tokens!);
  const high = active[0]?.tokens || 0;
  for (const d of active) {
    if (peaks[d.month] < 0) peaks[d.month] = d.index;
    d.level = Math.max(1, Math.ceil(5 * Math.sqrt(d.tokens! / high)));
  }
  const w = payload.wrapped;
  const total = w.total_tokens;
  const complete = months.reduce((n, m) => n + m, 0) === total && !dates.some(d => !d.future && d.tokens == null);
  const stats = rankings(payload);
  const cost = amount(w.total_cost);
  const modelCosts = payload.models.filter(m => m.tool !== "grok_bot");
  const modelUSD = modelCosts.reduce((n,m)=>n + m.cost,0);
  const partial = !cost || stats.partialUSD || stats.models.total !== total ||
    !Number.isFinite(modelUSD) || Math.abs(modelUSD - cost) > .005 * (modelCosts.length + 1) ||
    modelCosts.some(m => m.cost_unverified || !amount(m.cost));
  const observed = dates.filter(d=>!d.future);
  const last = observed[observed.length-1];
  return {year, through:last?.date, offset, weeks, dates, months, peaks, peak:active[0], complete,
    total, days: w.active_days, longest:w.streak_max, cost:cost || null, partial,
    models:stats.models, tools:stats.tools, initial:active[0]?.index ?? last?.index ?? 0};
}
export type Annual = ReturnType<typeof annualData>;
export function annualRatio(data: Annual, raw: string) {
  const paid = typeof raw === "string" ? positive(raw) : null;
  return !paid || !data.cost || data.partial ? null : data.cost / paid;
}
