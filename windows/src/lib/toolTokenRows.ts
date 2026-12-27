import { modelLabel as label } from "./modelLabel";
import { cardTokens } from "./cardOrder";
import { getRange, type RangeKey, type TokenModelStat, type TokenUsageRange, type Usage } from "./types";

export type ToolTokenModel = {
  id: string;
  name: string;
  tokens: number;
  cost: number | null;
  requests: number | null;
  input: number;
  cached: number;
  output: number;
  reasoning: number;
  unknown?: boolean;
};

type Counts = Pick<ToolTokenModel, "input" | "cached" | "output" | "reasoning">;
type Slice = TokenUsageRange & { cached?: number; thoughts?: number; usage_available?: boolean };
type Model = Partial<TokenModelStat> & Pick<Slice, "cached" | "thoughts" | "has_recorded_cost">;

const included = new Set(["codex", "claude", "qoder", "qoderwork", "qodercli", "qodercli_cn", "openclaw", "musecode"]);
const reportedTotals = new Set(["cursor", "zai", "grok", "grok-bot", "devin", "minimax"]);
const empty = { input: 0, cached: 0, output: 0, reasoning: 0 };
const count = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const amount = (v: unknown): v is number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= Number.MAX_SAFE_INTEGER;

// Both the card and model input fields already exclude cache hits. Codex
// uses cached on the range and cr on each model. Never add both aliases.
function counts(id: string, row: Slice | Model): Counts | null {
  const input = id === "copilot" ? 0 : row.in ?? 0;
  const read = id === "copilot" ? 0 : row.cached ?? row.cr ?? 0;
  const write = id === "copilot" ? 0 : row.cw ?? 0;
  const output = row.out ?? 0;
  const reason = (id === "gemini" ? row.thoughts : row.reason) ?? 0;
  if (![input, read, write, output, reason].every(count) || !count(read + write)) return null;
  const reasoning = included.has(id) && reason > output ? 0 : reason;
  return { input, cached: read + write, output, reasoning };
}

function sum(id: string, c: Counts) {
  return c.input + c.cached + c.output + (included.has(id) ? 0 : c.reasoning);
}

function requests(id: string, row: Model): number | null {
  if (count(row.requests) && row.requests > 0) return row.requests;
  if (id !== "codex" || !Array.isArray(row.service_tiers)) return null;
  let n = 0;
  for (const tier of row.service_tiers) {
    // A zero-count tier marks older records with unknown request coverage.
    if (!count(tier?.requests) || !tier.requests || !count(n + tier.requests)) return null;
    n += tier.requests;
  }
  return n || null;
}

function modelRow(id: string, row: Model): ToolTokenModel | null {
  if (!row || typeof row !== "object") return null;
  const key = label(row.model_id || row.name);
  const parts = counts(id, row);
  if (!key || !parts) return null;
  const computed = sum(id, parts);
  const tokens = id !== "copilot" && (reportedTotals.has(id) || !computed) && count(row.tokens) && row.tokens
    ? row.tokens : computed;
  if (!count(tokens) || !tokens || tokens < computed) return null;
  // Unpriced rows in the collector use zero as a placeholder. Credits and
  // local-currency amounts cannot be presented as USD.
  const cost = id !== "copilot" && amount(row.cost) && (row.cost > 0 || row.has_recorded_cost === true)
    ? row.cost : null;
  return { id: key, name: label(row.name) || key, tokens, ...parts, cost, requests: requests(id, row) };
}

function merge(rows: Map<string, ToolTokenModel>, row: ToolTokenModel) {
  const prior = rows.get(row.id);
  if (!prior) {
    rows.set(row.id, row);
    return;
  }
  if (prior.name === prior.id && row.name !== row.id) prior.name = row.name;
  prior.tokens += row.tokens;
  prior.input += row.input;
  prior.cached += row.cached;
  prior.output += row.output;
  prior.reasoning += row.reasoning;
  prior.cost = prior.cost != null && row.cost != null && amount(prior.cost + row.cost)
    ? prior.cost + row.cost : null;
  prior.requests = prior.requests != null && row.requests != null && count(prior.requests + row.requests)
    ? prior.requests + row.requests : null;
}

function collect(rows: Map<string, ToolTokenModel>, id: string, slice: Slice, total: number, parts: Counts) {
  if (!total) return;
  const models: ToolTokenModel[] = [];
  const gap = { ...parts };
  let remaining = total;
  for (const item of Array.isArray(slice.models) ? slice.models : []) {
    const row = modelRow(id, item);
    if (!row) continue;
    remaining -= row.tokens;
    if (remaining < 0) break;
    gap.input -= row.input;
    gap.cached -= row.cached;
    gap.output -= row.output;
    gap.reasoning -= row.reasoning;
    models.push(row);
  }
  // An overfull breakdown has no trustworthy way to choose which rows to
  // truncate. Keep its control total, independently of the reserve bucket.
  if (remaining < 0) {
    remaining = total;
    Object.assign(gap, parts);
  } else {
    for (const row of models) merge(rows, row);
  }
  if (remaining) {
    const detail = Object.values(gap).every(count) && sum(id, gap) === remaining ? gap : empty;
    merge(rows, { id: "", name: "", unknown: true, tokens: remaining, cost: null, requests: null, ...detail });
  }
}

/** Model coverage is bounded by the selected card total. Quota snapshots,
 * session counts, performance samples and profile totals are never usage rows. */
export function toolTokenRows(id: string, usage: Usage, range: RangeKey): { total: number; models: ToolTokenModel[] } {
  const none = { total: 0, models: [] };
  if (!usage || typeof id !== "string") return none;
  const stat = usage[id.replace(/-/g, "_")];
  const nested = id === "grok-bot" ? stat?.quota?.usage : id === "cursor" || id === "zai" ? stat?.usage : stat;
  const main = getRange<Slice>(nested?.ranges, range, {});
  const reserve = id === "codex" ? getRange<Slice>(stat?.reserve_ranges, range, {}) : {};
  const primary = counts(id, main), extra = counts(id, reserve);
  if (!primary || !extra || (id === "grok" && main.usage_available !== true)) return none;
  if (reportedTotals.has(id) && main.tokens != null && !count(main.tokens)) return none;
  const total = cardTokens(id, usage, range);
  const reserved = sum(id, extra);
  if (!count(total) || !total || reserved > total) return none;
  const rows = new Map<string, ToolTokenModel>();
  collect(rows, id, main, total - reserved, primary);
  collect(rows, id, reserve, reserved, extra);
  const models = Array.from(rows.values()).sort((a, b) =>
    Number(!!a.unknown) - Number(!!b.unknown) || b.tokens - a.tokens || a.id.localeCompare(b.id));
  return { total, models };
}
