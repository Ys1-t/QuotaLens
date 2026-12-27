import { createContext, useContext, useLayoutEffect, useState } from "react";

// A few view choices survive tab navigation. The WebView owns the map and
// releases it on teardown. Never put reports, dialogs or login data here.
export const PanelMemory = createContext<Map<string,unknown> | null>(null);
export function usePanelState<T>(key:string, fallback:T) {
  const memory = useContext(PanelMemory);
  const pair = useState<T>(() => memory?.has(key) ? memory.get(key) as T : fallback);
  const [value] = pair;
  useLayoutEffect(() => { memory?.set(key,value); }, [memory,key,value]);
  return pair;
}
