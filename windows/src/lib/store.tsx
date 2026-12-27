// 主窗口负责采集；快捷面板订阅同一份带版本号的状态。
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { call, collectJSON, inTauri } from "./collector";
import { L } from "./i18n";
import { trayQuotaTooltip } from "./trayQuota";
import type { QuotaDetailPayload } from "./quotaDetail";
import { usePrefsVersion } from "./prefs";
import { accountTooltip, isForeground, lightBackground, mainHidden, nextScan, setUsageCollecting, usagePlan } from "./desktopBackground";
import { newerSnapshot, type SharedUsageState, type UsageSnapshot } from "./usageSnapshot";
import { readTokeiFile, writeTokeiFile } from "./native";
import { decodeUsagePreview, encodeUsagePreview, initialUsage, USAGE_PREVIEW_FILE } from "./usagePreview";
import type { RangeKey, Usage } from "./types";

const READY = Promise.resolve();

export interface UsageStore {
  usage: Usage | null;
  error: string | null;
  refreshing: boolean;
  previewing: boolean;
  lastUpdated: string;
  updatedAt: number | null;
  refresh: () => void;
  refreshLocal: () => void;
}

const UsageContext = createContext<UsageStore | null>(null);

const RefreshContext = createContext<(() => void) | null>(null);

export function useRefreshUsage() {
  const refresh = useContext(RefreshContext);
  if (!refresh) throw new Error("UsageProvider missing");
  return refresh;
}

export function useUsageStore(): UsageStore {
  const store = useContext(UsageContext);
  if (!store) throw new Error("UsageProvider missing");
  return store;
}

const pad = (n: number) => String(n).padStart(2, "0");

export function UsageProvider({ children, onUsage, shared = false, collectorReady = READY, subscriptionView = false }: { children: ReactNode; subscriptionView?: boolean; onUsage?: (usage: Usage) => void; shared?: boolean; collectorReady?: Promise<void> }) {
  const follower = shared && inTauri;
  const [usage, setUsage] = useState<Usage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [source, setSource] = useState<SharedUsageState["source"]>("live");
  usePrefsVersion();
  const passive = inTauri && subscriptionView && lightBackground() && accountTooltip();
  const date = updatedAt != null ? new Date(updatedAt) : null;
  const stamp = date ? `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` : "";
  const timeLabel = date ? (source === "cache" ? L("上次数据 %@", stamp) : L("更新 %@", stamp)) : L("加载中…");
  const lastUpdated = error && !refreshing ? (date ? `${L("加载失败")} · ${L("上次数据 %@", stamp)}` : L("加载失败")) :
    source === "local" && refreshing ? `${timeLabel} · ${L("额度更新中…")}` : timeLabel;
  const snapshot = useRef<UsageSnapshot | null>(null);
  const inFlight = useRef(false);
  const lastRun = useRef(0);
  const lastLocal = useRef(false);
  const demandLive = useRef(false);
  const pending = useRef(false);
  const firstRefresh = useRef(true);
  const onUsageRef = useRef(onUsage);
  onUsageRef.current = onUsage;

  const collect = useCallback((local = false, localRefresh = false) => {
    if (follower) {
      setRefreshing(true);
      void call("request_usage_refresh").catch((err) => {
        setError(String(err));
        setRefreshing(false);
      });
      return;
    }
    if (inFlight.current) {
      pending.current = true;
      return;
    }
    inFlight.current = true;
    setUsageCollecting(true);
    lastRun.current = Date.now();
    lastLocal.current = local;
    setRefreshing(true);
    const first = firstRefresh.current;
    firstRefresh.current = false;
    const operation = local
      ? collectorReady.then(() => collectJSON<Usage>(["--json", "--no-sync-snapshot", "--local-only"]))
      : first ? initialUsage(
        collectorReady,
        async () => decodeUsagePreview(await readTokeiFile(USAGE_PREVIEW_FILE)),
        collectJSON<Usage>,
        (value, nextSource) => {
          setUsage(value.usage);
          setUpdatedAt(value.updatedAt);
          setSource(nextSource);
        },
      ) : collectorReady.then(() => collectJSON<Usage>(["--json", "--no-sync-snapshot"]));
    operation
      .then((next) => {
        setUsage(next);
        setError(null);
        const now = Date.now();
        setUpdatedAt(now);
        setSource(local ? "local" : "live");
        const preview = encodeUsagePreview(next, now);
        if (preview) void writeTokeiFile(USAGE_PREVIEW_FILE, preview).catch((err) => console.error("Tokei usage preview save failed", err));
        onUsageRef.current?.(next);
      })
      .catch((err) => {
        setError(String(err));
      })
      .finally(() => {
        inFlight.current = false;
        setUsageCollecting(false);
        setRefreshing(false);
        if (pending.current || (local && !localRefresh && demandLive.current && !mainHidden())) {
          pending.current = false;
          collect();
        }
      });
  }, [follower, collectorReady]);
  const refresh = useCallback(() => collect(), [collect]);
  // A request for local model metadata must not cause a follow-up quota query.
  const refreshLocal = useCallback(() => {
    if (!inFlight.current && !follower) collect(true, true);
  }, [collect, follower]);

  useEffect(() => {
    if (!inTauri || follower) return;
    const state: SharedUsageState = { usage, error, updated_at: updatedAt, refreshing, source };
    void call("publish_usage_snapshot", { snapshot: state }).catch((err) => console.error("Tokei usage snapshot publish failed", err));
  }, [usage, error, updatedAt, refreshing, source, follower]);

  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | undefined;
    if (follower) {
      const apply = (next: UsageSnapshot) => {
        if (disposed) return;
        const selected = newerSnapshot(snapshot.current, next);
        if (selected === snapshot.current) return;
        snapshot.current = selected;
        setUsage(selected.state.usage);
        setError(selected.state.error);
        setUpdatedAt(selected.state.updated_at);
        setRefreshing(selected.state.refreshing);
        setSource(selected.state.source ?? "live");
      };
      void import("@tauri-apps/api/event").then(async ({ listen }) => {
        const off = await listen<UsageSnapshot>("tokei://usage-state", (event) => apply(event.payload));
        if (disposed) { off(); return; }
        unlisten = off;
        const initial = await call<UsageSnapshot>("get_usage_snapshot");
        if (initial) apply(initial);
        // A newer event can arrive before this asynchronous initial read.
        const current = snapshot.current?.state;
        if (!disposed && !current?.refreshing && (!current?.updated_at ||
            Date.now()-current.updated_at > 30_000)) refresh();
      }).catch((err) => { if (!disposed) setError(String(err)); });
      return () => { disposed = true; unlisten?.(); };
    }
    const resume = () => {
      if (mainHidden()) return;
      const plan = usagePlan(passive, lastRun.current, lastLocal.current, Date.now());
      if (plan && !inFlight.current) collect(plan === "local");
    };
    demandLive.current = !passive;
    resume();
    let timer: number | undefined;
    let quickVisible = false;
    const schedule = () => {
      window.clearTimeout(timer);
      const interval = nextScan(isForeground(),lightBackground(), mainHidden(),quickVisible,passive);
      if(interval==null)return;
      timer = window.setTimeout(() => {
        if (!inFlight.current && !mainHidden()) collect(passive);
        schedule();
      }, interval);
    };
    schedule();
    const onVisibility = () => {
      if (document.visibilityState === "visible") resume();
      schedule();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("quotalens:visibility",onVisibility);
    window.addEventListener("quotalens:preferences",schedule);
    if (inTauri) {
      void import("@tauri-apps/api/event").then(async ({ listen }) => {
        const offs = await Promise.all([
          listen("tokei://refresh", () => {
            refresh();
            window.dispatchEvent(new Event("tokei:account-refresh"));
          }),
          listen<boolean>("tokei://quick-visible", (event) => {
            quickVisible = event.payload && !lightBackground();
            schedule();
            if (quickVisible && !inFlight.current) refresh();
          }),
        ]);
        if (disposed) { offs.forEach((off) => off()); return; }
        unlisten = () => offs.forEach((off) => off());
        const visible = await call<boolean>("quick_panel_visible");
        if (!disposed) { quickVisible = Boolean(visible) && !lightBackground(); schedule(); }
      }).catch((err) => console.error("Tokei usage listeners failed", err));
    }
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("quotalens:visibility",onVisibility);
      window.removeEventListener("quotalens:preferences",schedule);
      unlisten?.();
    };
  }, [refresh, collect, follower, passive]);

  return (
    <RefreshContext.Provider value={refresh}>
      <UsageContext.Provider value={{ usage, error, refreshing, previewing: source !== "live" && refreshing, lastUpdated, updatedAt, refresh, refreshLocal }}>
        {children}
      </UsageContext.Provider>
    </RefreshContext.Provider>
  );
}

export function pushTrayTooltip(usage: Usage, detail?: QuotaDetailPayload | null) {
  void call("set_tray_tooltip", { text: trayQuotaTooltip(usage, detail) });
}

// key 写成 L() 的字面量，文案检查才认得出。
const RANGE_LABELS: Record<RangeKey, () => string> = {
  today: () => L("今日"),
  yesterday: () => L("昨日"),
  week: () => L("本周"),
  last_week: () => L("上周"),
  month: () => L("本月"),
  year: () => L("本年"),
  all: () => L("全部"),
};

export const rangeLabel = (key: RangeKey) => RANGE_LABELS[key]();
