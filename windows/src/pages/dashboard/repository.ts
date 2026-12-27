// 一次采集对应一组自然时段。选中哪个时段只影响读取，不触发采集。
import { useSyncExternalStore } from "react";
import { localDay } from "../../lib/billingCalendar";
import { collectJSON } from "../../lib/collector";
import type { UsageStore } from "../../lib/store";
import { normalizePayload, WRAPPED_PERIODS, type DashboardPayload, type WrappedPeriod } from "./types";

const FRESHNESS = 30_000;

type Bundle = {
  today: string;
  periods: Record<WrappedPeriod, Partial<DashboardPayload> & { dailyFrom?: number }>;
};

function unpack(raw: Bundle) {
  const all = raw.periods?.all?.daily;
  if (!Array.isArray(all) || raw.today !== localDay(new Date())) throw new Error("Invalid dashboard day");
  const reports = new Map<WrappedPeriod, DashboardPayload>();
  for (const period of WRAPPED_PERIODS) {
    const report = raw.periods[period];
    if (report?.wrapped?.period !== period || !Array.isArray(report.models)) throw new Error("Invalid dashboard period");
    const offset = report.dailyFrom;
    let daily = report.daily;
    if (offset !== undefined) {
      if (daily !== undefined || !Number.isInteger(offset) || offset < 0 || offset > all.length) {
        throw new Error("Invalid dashboard day offset");
      }
      daily = all.slice(offset);
    }
    if (!Array.isArray(daily)) throw new Error("Missing dashboard days");
    reports.set(period, normalizePayload({ ...report, daily }));
  }
  return reports;
}

let snapshot: { today: string; updatedAt: number | null; loadedAt: number; reports: ReturnType<typeof unpack> } | undefined;
let inFlight: { key: string; request: Promise<void> } | undefined;
let latest = 0;
let failed = false;
const listeners = new Set<() => void>();
let version = 0;

function emit() {
  version++;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function cachedDashboard(period: WrappedPeriod): DashboardPayload | null {
  return snapshot?.today === localDay(new Date()) ? snapshot.reports.get(period) ?? null : null;
}

export function dashboardFailed() {
  return failed;
}

/** 多次主刷新赶上一个慢请求时，只补读最新一次。离开面板即取消排队。 */
export async function loadDashboard(
  { updatedAt, refreshing, previewing }: Pick<UsageStore, "updatedAt" | "refreshing" | "previewing">,
  signal?: AbortSignal,
) {
  if (signal?.aborted || refreshing || previewing) return;
  const serial = ++latest;
  const today = localDay(new Date());
  const key = today + "/" + updatedAt;
  if (inFlight) {
    if (inFlight.key === key) return inFlight.request;
    await inFlight.request;
    if (serial !== latest || signal?.aborted) return;
  }
  if (!failed && snapshot?.today === today && snapshot.updatedAt === updatedAt
      && Date.now() - snapshot.loadedAt < FRESHNESS) return;
  const request = collectJSON<Bundle>(["--dashboard", "--periods", "--local-only"])
    .then((raw) => {
      // All five reports must validate before any can replace the last snapshot.
      const reports = unpack(raw);
      snapshot = { today: raw.today, updatedAt, loadedAt: Date.now(), reports };
      failed = false;
    })
    .catch(() => { failed = true; })
    .finally(() => {
      inFlight = undefined;
      emit();
    });
  inFlight = { key, request };
  if (failed) {
    failed = false;
    emit();
  }
  return request;
}

export function useDashboardVersion(): number {
  return useSyncExternalStore(subscribe, () => version, () => version);
}
