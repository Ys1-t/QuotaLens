import { useEffect } from "react";
import { call, inTauri } from "./collector";
import { isQuickSurface } from "./surface";
import { actionState, onActionChange } from "./quotaActions";
import { notifyAccountsChanged } from "./accountUsage";
import { getAccountDisplay, ACCOUNT_DISPLAY_KEY } from "./accountDisplay";
import { getPref, usePrefsVersion } from "./prefs";

export const LIGHT_KEY = "ql-light-background";
export const TOOLTIP_KEY = "ql-account-tooltip";
export const SAVE_ERROR = "quotalens:preferences-error";
export const lightBackground = () => getPref<boolean>(LIGHT_KEY,true) !== false;
export const accountTooltip = () => getPref(TOOLTIP_KEY,getPref<string>("menuBarContent","quota")!=="tokens");
export type BackgroundInfo = {
  light:boolean;accountTip:boolean;visible:boolean;lastPoll:number;lastSuccess:number;failed:boolean;
  lastIdleScan:number;interval:number;idleInterval:number;
};
let trayHidden = false;
let usageCollecting = false;
export function setUsageCollecting(value:boolean) { usageCollecting = value; }
export const mainHidden = () => trayHidden && lightBackground();
export const isForeground = () => !trayHidden && document.visibilityState==="visible";
export function nextScan(visible:boolean, light:boolean, hidden:boolean, quickTools=false, subscriptionOnly=false) {
  if(light && hidden && !quickTools)return null;
  return quickTools || (visible && !(light && subscriptionOnly)) ? 30_000 : 60_000;
}

// A local tool ledger refresh keeps the account reports current. Reading
// configured tool quotas is deferred until a surface actually needs them.
export function usagePlan(passive: boolean, lastRun: number, local: boolean, now: number) {
  if (!passive && local) return "live";
  if (lastRun > 0 && now >= lastRun && now - lastRun < (passive ? 60_000 : 25_000)) return;
  return passive ? "local" : "live";
}

// A startup repair or a background sample may finish during a foreground
// operation. Coalesce its invalidation until a mounted view can receive it.
export function watchAccountUpdates() {
  let deferred = false, applying: number | undefined;
  function changed() {
    const { pending, version } = actionState();
    deferred = !!pending;
    applying = pending?.[0] === "recover" && pending[1] === "apply" ? version : undefined;
    if (!deferred) notifyAccountsChanged();
  }
  const stop = onActionChange(() => {
    const { pending, version } = actionState();
    if (deferred && !pending) {
      deferred = false;
      // A committed repair emits the same invalidation immediately after
      // the gate is released. An empty or failed apply still needs ours.
      if (applying == null || applying === version) notifyAccountsChanged();
    }
  });
  return { changed, stop };
}

export function useDesktopBackground(ready:boolean) {
  const revision=usePrefsVersion([LIGHT_KEY,TOOLTIP_KEY,ACCOUNT_DISPLAY_KEY,"menuBarContent"]);
  useEffect(()=>{
    if(!ready||!inTauri||isQuickSurface)return;
    const options={light:lightBackground(),accountTip:accountTooltip(),hidden:[...getAccountDisplay().hidden]};
    void call("configure_background",{options}).then(()=>window.dispatchEvent(new Event("quotalens:preferences")))
      .catch(()=>window.dispatchEvent(new Event(SAVE_ERROR)));
  },[ready,revision]);
  useEffect(()=>{
    if(!inTauri||isQuickSurface)return;
    let disposed=false, timer:number|undefined, serial=0;
    let offs:(()=>void)[]=[];
    const updates=watchAccountUpdates();
    const release=()=>{
      if(disposed||!mainHidden())return;
      // A read-only detail, a finished export or a search field must not pin
      // a hidden WebView forever. Keep forms and unfinished edits in memory.
      const editing=document.querySelector(
        'dialog[open].ql-add,dialog[open] form,dialog[open][aria-busy=true],.ql-unsaved,[aria-modal=true] form'
      ) || (document.activeElement?.matches("input,textarea,[contenteditable=true]") &&
        !document.activeElement.closest(".aq-filters,.tool-list-search"));
      if(editing||actionState().pending||usageCollecting) {
        timer=window.setTimeout(release,25_000);
        return;
      }
      void call("release_hidden_panel").catch(()=>{});
    };
    const toggle=(hidden:boolean)=>{
      if(disposed)return;
      ++serial;
      trayHidden=hidden;
      window.clearTimeout(timer);
      if(mainHidden())timer=window.setTimeout(release,25_000);
      window.dispatchEvent(new Event("quotalens:visibility"));
    };
    const now=()=>void call("sample_accounts").catch(()=>{});
    window.addEventListener("tokei:poll-now",now);
    void import("@tauri-apps/api/event").then(async({listen})=>{
      const handlers=await Promise.all([
        listen("tokei://panel-hidden",()=>toggle(true)),
        listen("tokei://panel-shown",()=>toggle(false)),
        listen("quotalens://accounts",updates.changed),
        listen("quotalens://heartbeat",()=>window.dispatchEvent(new Event("quotalens:heartbeat"))),
      ]);
      if(disposed){handlers.forEach(off=>off());return;}
      offs=handlers;
      const current=serial;
      const info=await call<BackgroundInfo>("background_status");
      if(info&&current===serial&&trayHidden===info.visible)toggle(!info.visible);
    }).catch(()=>{});
    return ()=>{disposed=true;updates.stop();offs.forEach(off=>off());window.clearTimeout(timer);window.removeEventListener("tokei:poll-now",now);};
  },[]);
}
