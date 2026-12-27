import { useEffect, useReducer } from "react";
import { collectJSON } from "./collector";
import type { OwnerReport, Timeline } from "./tokenTrend";
import type { RangeKey, Usage } from "./types";

type Payload = { owners: OwnerReport; series: Timeline };
type Kind = keyof Payload;
type Ranges<T> = Partial<Record<RangeKey, T>>;
type Read<T> = { promise: Promise<void>; data?: Ranges<T> | null };

// Weak keys let the previous collection go when the usage store replaces it.
// No account breakdown, model, or alias is written to localStorage.
function makeCache<T extends { period: RangeKey }>(kind: Kind) {
  const cache = new WeakMap<Usage, Read<T>>();
  function load(usage: Usage) {
    const existing = cache.get(usage);
    if (existing) return existing.promise;
    const request: Read<T> = {
      promise: collectJSON<Ranges<T>>(["--token-usage", kind, "ranges", "--local-only"])
        .then(data => { request.data = data ?? null; }, () => { request.data = null; }),
    };
    cache.set(usage, request);
    return request.promise;
  }
  function peek(usage: Usage, range: RangeKey) {
    const batch = cache.get(usage)?.data;
    if (batch === undefined) return undefined;
    const row = batch?.[range];
    return row?.period === range ? row : null;
  }
  return { load, peek };
}

export const tokenReports = { owners: makeCache<OwnerReport>("owners"), series: makeCache<Timeline>("series") };
export function useTokenReport<K extends Kind>(kind: K, range: RangeKey, usage: Usage, enabled: boolean): Payload[K] | null | undefined {
  const [, redraw] = useReducer(n => n + 1, 0);
  const reports = tokenReports[kind];
  const result = reports.peek(usage, range);
  const need = enabled && result === undefined;
  useEffect(() => {
    if (!need) return;
    let stopped = false;
    void reports.load(usage).then(() => { if (!stopped) redraw(); });
    return () => { stopped = true; };
  }, [need, reports, usage]);
  return result as Payload[K] | null | undefined;
}
