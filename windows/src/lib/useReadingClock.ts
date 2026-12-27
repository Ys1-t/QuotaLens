import { useEffect, useReducer } from "react";
import type { Snapshot } from "./accountUsage";
import { windowExpiry } from "./quotaSources";

// Invalidate all visible rows together at a real boundary. No collection or
// provider request is needed when a reading ages out between two refreshes.
export function useReadingClock(snapshot: Snapshot | null, additional: number[] = []) {
  const [, tick] = useReducer(n => n + 1, 0);
  const now = Math.floor(Date.now() / 1000);
  let first = additional.reduce((t, v) => v > now ? Math.min(t, v) : t, Infinity);
  for (const a of snapshot?.accounts ?? []) {
    for (const p of a.windows) {
      if (p.expired || !p.observedAt) continue;
      const end = windowExpiry(p);
      if (end > now) {
        first = Math.min(first, end);
        const stale = p.observedAt + 3601;
        if (stale > now) first = Math.min(first, stale);
      }
    }
  }
  useEffect(() => {
    if (!Number.isFinite(first)) return;
    const id = window.setTimeout(tick, Math.min(2_147_000_000,Math.max(0,first * 1000 - Date.now() + 5)));
    return () => window.clearTimeout(id);
  }, [first, now]);
  return now;
}
