import { useCallback, useSyncExternalStore } from "react";
import { passedReset } from "./balance";

// A single local timer serves all open tool rows and the tool tooltip. Quota
// deadlines arrive in Unix seconds, while browser timers use milliseconds.
type Alarm = { at: number; notify: () => void };
const alarms = new Set<Alarm>();
let timer: number | undefined;
let armedFor = Infinity;
const noop = () => {};

function arm() {
  let first = Infinity;
  for (const alarm of alarms) first = Math.min(first, alarm.at);
  if (timer !== undefined && armedFor === first) return;
  if (timer !== undefined) window.clearTimeout(timer);
  armedFor = first;
  if (!alarms.size) {
    timer = undefined;
    document.removeEventListener("visibilitychange", check);
    window.removeEventListener("quotalens:visibility", check);
    window.removeEventListener("focus", check);
    return;
  }
  // Long subscriptions may exceed the signed 32-bit timeout in WebView2.
  const delay = Math.min(2_147_000_000, Math.max(0, Math.ceil(first - Date.now())));
  timer = window.setTimeout(check, delay);
}

function check() {
  if (timer !== undefined) window.clearTimeout(timer);
  timer = undefined;
  const now = Date.now();
  try {
    for (const alarm of [...alarms]) {
      if (alarm.at <= now && alarms.delete(alarm)) alarm.notify();
    }
  } finally {
    arm();
  }
}

export function onQuotaExpiry(reset: number | null | undefined, notify: () => void) {
  if (reset == null || reset <= 0 || !Number.isFinite(reset) || !Number.isFinite(reset * 1000)) return noop;
  const alarm = { at: reset * 1000, notify };
  if (!alarms.size) {
    document.addEventListener("visibilitychange", check);
    window.addEventListener("quotalens:visibility", check);
    window.addEventListener("focus", check);
  }
  alarms.add(alarm);
  arm();
  return () => { if (alarms.delete(alarm)) arm(); };
}

export function usePassedReset(reset?: number | null) {
  const subscribe = useCallback((notify: () => void) =>
    passedReset(reset) ? noop : onQuotaExpiry(reset, notify), [reset]);
  const snapshot = () => passedReset(reset);
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
