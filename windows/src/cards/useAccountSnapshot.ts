import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { getRecentSnapshot, isCommittedRefresh, loadAccounts, type Platform } from "../lib/accountUsage";
import { windowExpiry } from "../lib/quotaSources";
import { useAccountDisplay } from "../lib/accountDisplay";
import { isForeground } from "../lib/desktopBackground";
import { isQuickSurface } from "../lib/surface";

export function useAccountSnapshot(platform: Platform) {
  const [state, setState] = useState<"ready" | "busy" | "failed">("ready");
  const [, redraw] = useReducer(n => n + 1, 0);
  const generation = useRef(0);
  const refresh = useCallback((force: boolean) => {
    const ticket = ++generation.current;
    if (!isForeground() || isQuickSurface || (!force && getRecentSnapshot(platform))) {
      setState("ready");
      redraw();
      return;
    }
    setState("busy");
    loadAccounts("7d").then(() => {
      if (ticket === generation.current) setState("ready");
    }).catch(() => {
      if (ticket === generation.current) setState("failed");
    });
  }, [platform]);

  // Activity tears down effects on hidden pages. Only an active, visible
  // main window may launch the collector. The quick panel is a reader only.
  useEffect(() => {
    const update = (event: Event) => refresh(!isCommittedRefresh(event));
    const storage = (event: StorageEvent) => {
      if (event.key === "ql-active-codex-v1" || event.key === "ql-active-ag-v1" || event.key == null) redraw();
    };
    refresh(false);
    document.addEventListener("visibilitychange", update);
    window.addEventListener("quotalens:visibility", update);
    window.addEventListener("tokei:account-refresh", update);
    if (isQuickSurface) window.addEventListener("storage", storage);
    return () => {
      generation.current++;
      document.removeEventListener("visibilitychange", update);
      window.removeEventListener("quotalens:visibility", update);
      window.removeEventListener("tokei:account-refresh", update);
      if (isQuickSurface) window.removeEventListener("storage", storage);
    };
  }, [refresh]);

  // Always consult the shared source, even on preference-only rerenders.
  // Never keep an independent copy of another account's estimated balance.
  const display = useAccountDisplay();
  const raw = state === "ready" ? getRecentSnapshot(platform) : null;
  // Hiding one of two active sources must not make the other look unambiguous.
  const snapshot = raw?.accounts.some(a => a.platform === platform && a.active && display.hidden.has(a.id)) ? null : raw;
  const now = Date.now() / 1000;
  const deadlines = snapshot?.accounts.filter(a => a.platform === platform && a.active)
    .flatMap(a => a.windows.map(windowExpiry)).filter(t => t > now) ?? [];
  const expiresAt = snapshot && snapshot.now + 90;
  const nextExpiry = expiresAt && Math.min(...deadlines, expiresAt);
  useEffect(() => {
    if (!nextExpiry || !expiresAt) return;
    const wait = nextExpiry * 1000 - Date.now();
    if (wait <= 0) return;
    // One renewal per successful snapshot, only while the main card is visible.
    // An expired pool, failed read or inactive view cannot schedule a retry loop.
    const timeout = window.setTimeout(() => {
      if (nextExpiry === expiresAt && !isQuickSurface && isForeground()) refresh(false);
      else redraw();
    }, wait + 5);
    return () => window.clearTimeout(timeout);
  }, [expiresAt, nextExpiry, refresh]);


  return { snapshot, now, state, refresh };
}
