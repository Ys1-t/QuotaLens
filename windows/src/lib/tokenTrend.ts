import type { RangeKey } from "./types";
import type { ToolTokenModel } from "./toolTokenRows";

export type Point = number | null;
export type Series = { total: number; points: Point[] };
export type ToolSeries = Series & { id: string; models: (Series & { name: string })[] };
export type Timeline = {
  period: RangeKey; now: number; granularity: "hour" | "day" | "month";
  labels: string[]; tools: ToolSeries[];
};
export type Owner = { account: string | null; label: string | null; tokens: number };
export type OwnerReport = {
  period: RangeKey; now: number; partial: boolean; partialReason?: string;
  rows: (Owner & { tool: string; name: string; hours: number[] | null })[];
};

const valid = (n: number | null): n is number => n != null && Number.isSafeInteger(n) && n >= 0;
const sum = (ns: Point[]) => ns.reduce<number>((n, p) => n + (p ?? 0), 0);
const complete = (points: Point[], n: number, total: number) =>
  Array.isArray(points) && points.length === n && points.every(v => v === null || valid(v)) && sum(points) === total;

export function timelineFor(raw: Timeline | null | undefined, period: RangeKey) {
  if (raw?.period !== period || !Array.isArray(raw.tools) || !Array.isArray(raw.labels)) return;
  const n = raw.labels.length;
  const ok = period === "year" ? raw.granularity === "month" && n === 12 :
    period === "today" || period === "yesterday" ? raw.granularity === "hour" && n === 24 :
    raw.granularity === "day" && (period === "month" ? n >= 28 && n <= 31 : n === 7);
  if (!ok || !raw.labels.every(k => typeof k === "string" && /^\d{4}-\d{2}(?:-\d{2}(?:T\d{2})?)?$/.test(k))) return;
  return raw;
}

export function pointsFor(s: Series | undefined, n: number, total: number): Point[] | undefined {
  return s && total > 0 && s.total === total && complete(s.points, n, total) ? s.points : undefined;
}

export function accumulate(points: Point[]) {
  let total = 0;
  return points.map(n => n == null ? null : total += n);
}

export function scaleMaximum(peak: number) {
  if (!Number.isFinite(peak) || peak <= 4) return 4;
  const magnitude = Math.pow(10, Math.floor(Math.log10(peak / 4)));
  return Math.ceil(([1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(n => n * magnitude >= peak / 4) ?? 10) * magnitude) * 4;
}

export function percentOf(amount: number, total: number) {
  const pct = total > 0 ? 100 * amount / total : 0;
  if (pct > 0 && pct < 0.01) return "<0.01%";
  if (pct > 99.99 && pct < 100) return ">99.99%";
  return Number(pct.toFixed(pct < 1 || pct > 99 ? 2 : 1)) + "%";
}

// Interpolate through recorded bins only. A horizontal tangent on each local
// extremum keeps the area under the line within the measured value range.
export function curvePaths(points: Point[], max: number) {
  const dx = 600 / Math.max(1, points.length - 1);
  const f = (n: number) => +n.toFixed(2);
  const tangent = (i: number) => {
    const a = points[i-1], b = points[i], c = points[i+1];
    if (a == null || b == null || c == null) return 0;
    const left = b - a, right = c - b;
    return left * right > 0 ? -144 * (2 * left * right / (left + right)) / max : 0;
  };
  const groups: { line: string; area: string; from: number; to: number }[] = [];
  let from = -1, path = "", lastY = 0;
  for (let i = 0; i <= points.length; i++) {
    const p = points[i];
    if (p == null) {
      if (from !== -1) groups.push({ line: path, area: path + " L" + f((i - 1) * dx) + ",144 H" + f(from * dx) + " Z", from, to: i - 1 });
      from = -1;
      continue;
    }
    const x = f(i * dx), y = f((1 - p / max) * 144);
    if (from < 0) {
      from = i;
      path = "M" + x + "," + y;
    } else {
      path += " C" + f(x - dx * 2/3) + "," + f(lastY + tangent(i - 1) / 3)
        + " " + f(x - dx / 3) + "," + f(y - tangent(i) / 3) + " " + x + "," + y;
    }
    lastY = y;
  }
  return groups;
}

// An account scan can contain newer requests than the tool snapshot. Never
// split a conflicting hour proportionally, or assign it to the current login.
export function modelDetail(tool: string, model: ToolTokenModel, timeline?: Timeline, owners?: OwnerReport, toolTotal?: number) {
  const series = timeline?.tools.find(t => t.id === tool);
  const length = timeline?.labels.length ?? 0;
  const matches = (id: string) => !model.unknown && (id === model.id || id === model.name);
  const models = series?.models?.filter(m => matches(m.name)) ?? [];
  let points = models.length === 1 ? pointsFor(models[0], length, model.tokens) : undefined;
  if (!points && series?.total === model.tokens && !model.unknown) points = pointsFor(series, length, model.tokens);
  const verified = new Map<string, Owner>();
  let conflict = false, partialCurve = false;
  const rows = owners?.rows.filter(r => r.tool === tool && matches(r.name) && valid(r.tokens) && r.tokens) ?? [];
  if (owners && rows.length) {
    const byHour = timeline?.granularity === "hour" &&
      rows.every(r => r.hours && complete(r.hours, 24, r.tokens) && r.hours.every(valid));
    const combined = byHour ? Array.from({ length: 24 }, (_, h) => rows.reduce((v, r) => v + r.hours![h], 0)) : null;
    const toolPoints = series && pointsFor(series, length, toolTotal ?? series.total);
    const total = rows.reduce((a, r) => a + r.tokens, 0);
    if (!points && combined && total === model.tokens && toolPoints && combined.every((n, i) => n <= (toolPoints[i] ?? 0))) {
      points = combined.map((n, i) => toolPoints[i] == null ? null : n);
    }
    const caps = points || toolPoints;
    const unusable = combined?.map((n, i) => !!caps && n > (caps[i] ?? 0));
    conflict = total > model.tokens || !!unusable?.some(Boolean);
    if (conflict && !points && combined && unusable && toolPoints && models.length === 1 &&
        models[0].total === model.tokens && timeline?.period === "today") {
      // Multi-model hour totals may only exist in the request log. Keep the
      // exact prefix shared by *all* models in both snapshots. The new hour
      // cannot invalidate older matches or be attributed by subtraction.
      const all = owners.rows.filter(r => r.tool === tool);
      if (all.every(r => r.hours && complete(r.hours, 24, r.tokens) && r.hours.every(valid))) {
        let changed = false;
        const stable = combined.map((n, i) => {
          const count = all.reduce((s, r) => s + r.hours![i], 0);
          if (toolPoints[i] == null || toolPoints[i] !== count) changed = true;
          unusable[i] = changed;
          return changed ? null : n;
        });
        const matched = sum(stable);
        if (matched > 0 && matched <= model.tokens) {
          points = stable;
          partialCurve = matched < model.tokens;
        }
      }
    }
    for (const r of rows) {
      if (!r.account || !/^[a-f0-9]{16}$/.test(r.account)) continue;
      const value = !conflict ? r.tokens : !unusable || !points ? 0 :
        r.hours!.reduce((a, n, h) => a + (unusable[h] ? 0 : n), 0);
      if (!value) continue;
      const known = verified.get(r.account);
      if (known) known.tokens += value;
      else verified.set(r.account, { account: r.account, label: r.label, tokens: value });
    }
  }
  const shares = Array.from(verified.values()).sort((a, b) => b.tokens - a.tokens);
  let rest = model.tokens - shares.reduce((n, r) => n + r.tokens, 0);
  if (rest < 0) { shares.length = 0; rest = model.tokens; conflict = true; }
  if (rest) shares.push({ account: null, label: null, tokens: rest });
  return { points, shares, conflict, partialCurve };
}

// Account visibility is independent of tool totals. Suppress even the short
// identity suffix for hidden accounts, keeping their combined usage visible.
export function visibleShares(rows: Owner[], hidden: ReadonlySet<string>) {
  if (!hidden.size) return rows;
  let tokens = 0;
  const visible = rows.filter(row => {
    if (!row.account || !hidden.has(row.account)) return true;
    tokens += row.tokens;
    return false;
  });
  if (tokens) visible.push({ account: "hidden", label: null, tokens });
  return visible;
}
