// Windows 桌面窗口：导航、页签、卡片网格、页脚，以及设置等其他页面。
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { PanelMemory } from "./lib/panelMemory";
import type { AccountTarget } from "./lib/accountMeter";
import { ArrowLeft, ArrowUpRight, Check, Copy as CopyIcon, RefreshCw, X, ListFilter, ChartNoAxesCombined, Gauge, ChartPie, LayoutGrid, WalletCards, SlidersHorizontal, Coffee, Power, Sun, Moon, GitCompareArrows, type LucideIcon } from "lucide-react";
import { useDesktopBackground, accountTooltip } from "./lib/desktopBackground";
import { call, inTauri } from "./lib/collector";
import { currentLanguage, L } from "./lib/i18n";
import { pushTrayMenu } from "./lib/native";
import { getPref, setPref, usePref, usePrefsVersion } from "./lib/prefs";
import { loadQuotaDetail, useQuotaDetail } from "./lib/quotaDetail";
import { needsTrayCycleData } from "./lib/trayTokens";
import { nextTrayQuotaReset } from "./lib/trayQuota";
import { onQuotaExpiry } from "./lib/quotaExpiry";
import { pushTrayTooltip, UsageProvider, useUsageStore } from "./lib/store";
import { DISPLAY_RANGES, type RangeKey, type Usage } from "./lib/types";
import { hideQuickPanel, isQuickSurface, openMainWindow } from "./lib/surface";
import { BrandMark } from "./ui/BrandMark";
import { fs, rgba, Theme } from "./ui/theme";
// The seasonal entry occupies space above the cards. Include it on the
// first paint so an asynchronous chunk cannot push the entire grid down.
import YearEntry from "./pages/dashboard/year/Entry";
import { season } from "./pages/dashboard/year/season";

const DashboardPage = lazy(() => import("./pages/Dashboard"));
const YearWrapped = lazy(() => import("./pages/dashboard/year/YearWrapped"));
const QuotaHistoryPage = lazy(() => import("./pages/QuotaHistory"));
const ModelVersionsPage = lazy(() => import("./pages/ModelVersions"));
const AccountQuotasPage = lazy(() => import("./pages/AccountQuotas"));
const AccountsPage = lazy(() => import("./pages/Accounts"));
const SettingsPage = lazy(() => import("./pages/Settings"));
const CardsPage = lazy(() => import("./pages/CardsPage"));

function Loading() {
  return <div className="page-loading" role="status"><span className="spinner" /><span>{L("加载中…")}</span></div>;
}

export type PanelMode = "cards" | "accounts" | "accountQuotas" | "quotaHistory" | "modelVersions" | "dashboard" | "settings" | "year";

function Header({ mode, setMode }: { mode: PanelMode; setMode: (m: PanelMode) => void }) {
  const [theme, setTheme] = usePref("ql-theme", "light");
  const isDark = theme !== "light";
  const themeLabel = isDark ? L("切换到浅色") : L("切换到深色");
  const [awake, setAwake] = useState(false);
  useEffect(() => {
    void call<boolean>("keep_awake_active").then(value => setAwake(Boolean(value)));
  }, []);
  const toggleAwake = async () => {
    const next = await call<boolean>("set_keep_awake", { on: !awake });
    setAwake(next ?? !awake);
  };
  const modes: [PanelMode, LucideIcon, string][] = [
    ["accounts", WalletCards, L("订阅总览")],
    ["accountQuotas", Gauge, L("账号额度")],
    ["cards", LayoutGrid, L("工具用量")],
    ["dashboard", ChartPie, L("数据面板")],
    ["quotaHistory", ChartNoAxesCombined, L("额度曲线")],
    ["modelVersions", GitCompareArrows, L("模型版本")],
  ];
  return (
    <header className="ql-top">
      <button className="ql-brand" title={L("订阅总览")} aria-label="QuotaLens" onClick={() => setMode("accounts")}>
        <BrandMark /><span>QuotaLens</span><small className="ql-edition">{L("独立版")} 3.1.0</small>
      </button>
      <nav className="panel-navigation">
        {modes.map(([name, Glyph, title],i) => (
          <button type="button" key={name} className="ql-nav" title={title + " · Ctrl+" + (i+1)} aria-label={title} aria-keyshortcuts={"Control+" + (i+1)}
            aria-current={mode === name ? "page" : undefined} onClick={() => setMode(name)}>
            <Glyph size={18} strokeWidth={1.9} /><span>{title}</span>
          </button>
        ))}
      </nav>
      <div className="ql-utilities">
        <button className="ql-nav ql-theme" aria-label={themeLabel} title={themeLabel} onClick={() => setTheme(isDark ? "light" : "dark")}>
          {isDark ? <Sun size={17}/> : <Moon size={17}/>}
        </button>
        <button className="ql-nav ql-awake" title={L("防休眠")} aria-label={L("防休眠")} role="switch"
          aria-checked={awake} onClick={toggleAwake}>
          <Coffee size={18} strokeWidth={1.9} /><span>{L("防休眠")}</span><i />
        </button>
        <button className="ql-nav" title={L("设置")} aria-label={L("设置")}
          aria-current={mode === "settings" ? "page" : undefined} onClick={() => setMode("settings")}>
          <SlidersHorizontal size={18} strokeWidth={1.9} /><span>{L("设置")}</span>
        </button>
        <button className="ql-nav ql-quit" title={L("退出")} aria-label={L("退出")} onClick={() => void call("quit_app")}>
          <Power size={18} strokeWidth={1.9} /><span>{L("退出")}</span>
        </button>
      </div>
    </header>
  );
}

function QuickHeader({ range }: { range: RangeKey }) {
  const { lastUpdated } = useUsageStore();
  return (
    <header className="quick-header">
      <div className="quick-brand">
        <BrandMark quick />
        <div>
          <span className="quick-title">QuotaLens <span>{L("独立版")} 3.1.0 · {L("快捷面板")}</span></span>
          <span className="quick-updated" style={{ fontSize: fs(9.5) }}>{lastUpdated}</span>
        </div>
      </div>
      <div className="quick-actions">
        <button className="header-button" type="button" onClick={()=>window.dispatchEvent(new Event("quotalens:quick-accounts"))}>
          <Gauge size={14}/><span>{L("额度速览")}</span>
        </button>
        <button type="button" className="header-button" onClick={() => void openMainWindow(range)} style={{ fontSize: fs(10) }}>
          <ArrowUpRight size={fs(12)} />
          <span>{L("打开主窗口")}</span>
        </button>
        <button type="button" className="circle-button" title={L("关闭快捷面板")} aria-label={L("关闭快捷面板")} onClick={() => void hideQuickPanel()}>
          <X size={fs(12)} />
        </button>
      </div>
    </header>
  );
}

/** 「已复制」的反馈：页脚和卡头同一时间只亮一处，1.6 秒后复原（同 Mac）。 */
interface CopyFeedback {
  footer: boolean;
  tool: string | null;
}

function useCopyFeedback() {
  const [state, setState] = useState<CopyFeedback>({ footer: false, tool: null });
  const timer = useRef<number | undefined>(undefined);
  return useMemo(() => {
    const mark = (next: CopyFeedback) => {
      setState(next);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setState({ footer: false, tool: null }), 1600);
    };
    return {
      state,
      markFooter: () => mark({ footer: true, tool: null }),
      markTool: (id: string) => mark({ footer: false, tool: id }),
    };
  }, [state]);
}

export type Copy = ReturnType<typeof useCopyFeedback>;

function FooterButton({ icon: Glyph, label, onClick, active = false, tip }: { icon: LucideIcon; label: string; onClick: () => void; active?: boolean; tip?: string }) {
  return (
    <button
      className={`footer-button${active ? " active" : ""}`}
      title={tip}
      onClick={onClick}
      style={active ? { color: rgba(Theme.claude), background: rgba(Theme.claude, 0.14) } : undefined}
    >
      <Glyph size={fs(11)} strokeWidth={2.4} />
      <span style={{ fontSize: fs(11), fontWeight: 500 }}>{label}</span>
    </button>
  );
}

function Footer({ mode, range, copy }: { mode: PanelMode; range: RangeKey; copy: Copy }) {
  const { usage, lastUpdated, refresh } = useUsageStore();
  return (
    <footer className="panel-footer">
      <span className="footer-note">{mode === "settings" ? "QuotaLens " + L("独立版") + " 3.1.0 · Based on Tokei by cclank" : L("成本按 API 价估算,非订阅实付")}</span>
      <div className="footer-actions">
        {mode === "cards" && usage && <FooterButton
          icon={copy.state.footer ? Check : CopyIcon}
          label={copy.state.footer ? L("已复制") : L("复制")}
          onClick={async () => {
            const { copyUsageImage, currentShareVisibility } = await import("./lib/share");
            if (usage && (await copyUsageImage(usage, range, currentShareVisibility(), lastUpdated))) copy.markFooter();
          }}
        />}
        <FooterButton icon={RefreshCw} label={L("刷新")} onClick={() => {
          refresh();
          if (!isQuickSurface && (mode === "quotaHistory" || mode === "cards")) {
            window.dispatchEvent(new Event("tokei:account-refresh"));
          }
        }} />
      </div>
    </footer>
  );
}

function ToolsHeader({ open }: { open: () => void }) {
  const { lastUpdated } = useUsageStore();
  return <div className="ql-tools-title">
    <h1>{L("工具用量")}</h1>
    <div className="ql-tools-actions">
      <span>{lastUpdated}</span>
      <button className="ql-tool-list" type="button" aria-haspopup="dialog" onClick={open}>
        <ListFilter size={15} aria-hidden="true"/>{L("工具列表")}
      </button>
    </div>
  </div>;
}

function Panel({ ready, setSubscriptionView }: { ready: boolean; setSubscriptionView: (value:boolean)=>void }) {
  const preview = !inTauri && new URLSearchParams(window.location.search).get("page")==="accountQuotas";
  const [mode, setMode] = useState<PanelMode>(isQuickSurface ? "cards" : preview ? "accountQuotas" : "accounts");
  useLayoutEffect(()=>setSubscriptionView(mode === "accounts" || mode === "accountQuotas" || mode === "modelVersions" || mode === "settings"),[mode,setSubscriptionView]);
  const [quotaRoute,route]=useState<{id?:string;hidden?:boolean;serial:number}>(()=>({
    id:preview?new URLSearchParams(window.location.search).get("account")??undefined:undefined,serial:0
  }));
  const [memory] = useState(() => new Map<string,unknown>());
  const resetQuota = useCallback(() => {
    for (const key of memory.keys()) if (key.startsWith("quota.")) memory.delete(key);
  }, [memory]);
  const scroll = useRef<HTMLElement>(null);
  const restoreScroll = useRef<number | undefined>(undefined);
  const [curve, setCurve] = useState<{ target:AccountTarget; from:"accounts"|"accountQuotas"; top:number }>();
  const [resume, setResume] = useState<AccountTarget>();
  const openHidden = useCallback(() => {
    resetQuota(); setResume(undefined); route(prev=>({hidden:true,serial:prev.serial+1})); setMode("accountQuotas");
  }, [resetQuota]);
  const openCurve = useCallback((target:AccountTarget) => {
    if (mode !== "accounts" && mode !== "accountQuotas") return;
    setCurve({target, from:mode, top:scroll.current?.scrollTop ?? 0});
    setResume(undefined);
    setMode("quotaHistory");
  }, [mode]);
  const back = useCallback(() => {
    if (!curve) return;
    restoreScroll.current = curve.top;
    if (curve.from === "accounts") setResume(curve.target);
    setMode(curve.from);
    setCurve(undefined);
  }, [curve]);
  const navigate = useCallback((next: PanelMode) => {
    if (next === mode) return;
    if (next === "accountQuotas") {
      if (memory.get("quota.status") === "hidden" || quotaRoute.id) resetQuota();
      route(prev=>({serial:prev.serial+1}));
    }
    if (next === "settings") settingsReturn.current=mode;
    else setCurve(undefined);
    setResume(undefined);
    setMode(next);
  },[memory,mode,quotaRoute.id,resetQuota]);
  const [receipt, setReceipt] = useState(() => ({ year: season().year, years: [] as number[], from: "dashboard" as PanelMode }));
  const openYear = useCallback((year: number, years: number[]) => {
    setReceipt({ year, years, from: mode });
    setMode("year");
  }, [mode]);
  const [range, setRange] = useState<RangeKey>(() => {
    const value = new URLSearchParams(window.location.search).get("range") as RangeKey;
    return DISPLAY_RANGES.includes(value) ? value : "today";
  });
  const [toolListOpen, setToolListOpen] = useState(false);
  const closeList = useCallback(() => setToolListOpen(false), []);
  const settingsReturn = useRef<PanelMode>("accounts");
  const toolSettings = useCallback(() => {
    setToolListOpen(false);
    settingsReturn.current = "cards";
    setMode("settings");
  }, []);
  const closeSettings = useCallback(() => setMode(settingsReturn.current), []);
  useEffect(() => {
    if (mode !== "cards") setToolListOpen(false);
    if (mode !== "settings") settingsReturn.current = mode;
  }, [mode]);
  const copy = useCopyFeedback();
  usePrefsVersion();
  const language = currentLanguage();
  const theme = getPref<string>("ql-theme", "light");
  const large = getPref<string>("panelFontSize", "small") === "large";
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.font = large ? "large" : "small";
    document.documentElement.lang = language;
  }, [theme, language, large]);
  useLayoutEffect(() => {
    scroll.current?.scrollTo({ top: restoreScroll.current ?? 0 });
    restoreScroll.current = undefined;
  }, [mode]);
  useEffect(() => {
    if (inTauri && !isQuickSurface) void pushTrayMenu();
  }, [language]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || document.querySelector("dialog[open]")) return;
      if (isQuickSurface) {
        if (event.key === "Escape") void hideQuickPanel();
        return;
      }
      if (event.ctrlKey && !event.shiftKey && !event.altKey && !event.metaKey) {
        if (event.key.toLowerCase() === "f") {
          const field = scroll.current?.querySelector<HTMLInputElement>(".aq-filters input, .mv-search input");
          if (field) { event.preventDefault(); field.focus(); field.select(); }
        } else if (/^[1-6]$/.test(event.key)) {
          event.preventDefault();
          document.querySelectorAll<HTMLButtonElement>(".panel-navigation button")[Number(event.key)-1]?.click();
        }
        return;
      }
      if (mode === "quotaHistory" && curve && (event.key === "Escape" || (event.altKey && event.key === "ArrowLeft"))) {
        event.preventDefault(); back();
      } else if (event.key === "Escape") {
        if (mode === "settings") closeSettings();
        else navigate("accounts");
      }
    };
    window.addEventListener("keydown",onKey);
    return () => window.removeEventListener("keydown",onKey);
  }, [mode,curve,back,closeSettings,navigate]);
  useEffect(() => {
    let disposed = false;
    let off: (() => void)[] = [];
    if (inTauri && !isQuickSurface) {
      void import("@tauri-apps/api/event").then(async ({ listen }) => {
        type Destination={page:"settings"|"cards"|"accounts"|"accountQuotas";range?:RangeKey;account?:string};
        const go=(to:Destination)=>{
          if(disposed||document.querySelector("dialog[open]"))return;
          setCurve(undefined); setResume(undefined);
          if(to.page==="accountQuotas") { resetQuota(); route(prev=>({id:to.account??undefined,serial:prev.serial+1})); }
          if(to.range&&DISPLAY_RANGES.includes(to.range))setRange(to.range);
          setMode(to.page);
        };
        const listeners = await Promise.all([
          listen<Destination>("quotalens://navigate",event=>go(event.payload)),
          listen("tokei://open-settings", () => setMode("settings")),
          listen("tokei://connect-doubaowork-quota", () => {
            void import("./lib/doubaoworkQuotaNative").then(({ connectDoubaoQuota }) => connectDoubaoQuota())
              .then(state => setPref("doubaoWorkQuotaEnabled", state.enabled))
              .catch(() => setMode("settings"));
          }),
          listen<RangeKey | null>("tokei://open-home", (event) => {
            setMode(event.payload ? "cards" : "accounts");
            if (event.payload && DISPLAY_RANGES.includes(event.payload)) setRange(event.payload);
          }),
        ]);
        if (disposed) listeners.forEach((unlisten) => unlisten());
        else {
          off = listeners;
          const target=await call<Destination>("panel_ready");
          if(target)go(target);
        }
      });
    }
    return () => {
      disposed = true;
      off.forEach((unlisten) => unlisten());
    };
  }, [resetQuota]);
  const home = useMemo(() => <CardsPage range={range} setRange={setRange} copy={copy}
    closeList={toolListOpen && !isQuickSurface ? closeList : undefined} settings={toolSettings} />,
    [range, copy, toolListOpen, closeList, toolSettings]);
  const content = useMemo(() => {
    if (isQuickSurface || mode === "cards") return null;
    if (!ready) return <Loading />;
    switch (mode) {
      case "accountQuotas":
        return <AccountQuotasPage key={quotaRoute.serial} initialId={quotaRoute.id} showHidden={quotaRoute.hidden} onCurve={openCurve} />;
      case "accounts":
        return <AccountsPage onCurve={openCurve} onHidden={openHidden} resume={resume}/>;
      case "settings":
        return <SettingsPage onClose={closeSettings} />;
      case "dashboard":
        return <DashboardPage onOpenYear={openYear} />;
      case "modelVersions":
        return <ModelVersionsPage />;
      case "year":
        return <YearWrapped initialYear={receipt.year} knownYears={receipt.years} onBack={() => setMode(receipt.from)} />;
      case "quotaHistory":
        return <>{curve && <button type="button" className="ql-back" onClick={back} aria-keyshortcuts="Escape Alt+ArrowLeft">
          <ArrowLeft size={15}/>{curve.from === "accounts" ? L("返回账号详情") : L("返回账号额度")}<kbd aria-hidden="true">Esc</kbd>
        </button>}<QuotaHistoryPage initialAccount={curve?.target} /></>;
      default:
        return null;
    }
  }, [mode, ready, closeSettings, openYear, receipt, curve, resume, back, openCurve, quotaRoute, openHidden]);
  return (
    <div className={`panel${isQuickSurface ? " quick-window" : mode === "year" ? " year-window" : " ql-shell"}`}>
      {isQuickSurface ? <QuickHeader range={range} /> : mode !== "year" && <Header mode={mode} setMode={navigate} />}
      <main className="panel-scroll" ref={scroll}>
        <div className="panel-content">
          {!isQuickSurface && mode === "cards" && <ToolsHeader open={() => setToolListOpen(true)} />}
          {!isQuickSurface && mode === "cards" && <YearEntry home open={openYear} />}
          <PanelMemory.Provider value={memory}>
            <Suspense fallback={<Loading />}>{isQuickSurface || mode==="cards" ? home : content}</Suspense>
          </PanelMemory.Provider>
        </div>
      </main>
      {mode !== "year" && mode !== "accounts" && mode !== "accountQuotas" && mode !== "modelVersions" && <Footer mode={mode} range={range} copy={copy} />}
    </div>
  );
}

/** 完整刷新后才记录历史；预览数据不当作新的额度观测。 */
function onUsage(usage: Usage) {
  void import("./lib/quotaHistory").then(({ recordQuotaHistory }) => recordQuotaHistory(usage)).catch(console.error);
}

/** 主窗口在后台也维护托盘；周期结果或偏好变化后立刻更新，快捷面板不重复采集。 */
function TrayStatus() {
  const { usage, refreshing, previewing } = useUsageStore();
  const detail = useQuotaDetail();
  const prefsVersion = usePrefsVersion();
  useEffect(() => {
    if (usage && !accountTooltip() && !refreshing && !previewing && needsTrayCycleData()) {
      loadQuotaDetail();
    }
  }, [usage, refreshing, previewing, prefsVersion]);
  useEffect(() => {
    if (!usage || !inTauri) return;
    let cancel: (() => void) | undefined;
    const update = () => {
      cancel?.();
      if (accountTooltip()) return;
      cancel = onQuotaExpiry(nextTrayQuotaReset(usage), update);
      pushTrayTooltip(usage, detail.payload);
    };
    update();
    window.addEventListener("quotalens:preferences", update);
    return () => {
      cancel?.();
      window.removeEventListener("quotalens:preferences", update);
    };
  }, [usage, detail.payload, prefsVersion]);
  return null;
}

export default function App({ collectorReady }: { collectorReady: Promise<void> }) {
  const [ready, setReady] = useState(isQuickSurface);
  const [subscriptionView,setSubscriptionView]=useState(!isQuickSurface);
  useDesktopBackground(ready);
  useEffect(() => {
    let disposed = false;
    void collectorReady.then(() => {
      if (disposed) return;
      setReady(true);
      if (inTauri && !isQuickSurface) void call("start_activity_reporter", { enabled: getPref("shareBasicActivity", false) }).catch(() => {});
    }).catch((err) => {
      if (!disposed) setReady(true); // Keep settings/diagnostics reachable when configuration fails.
      console.error(err);
    });
    return () => { disposed = true; };
  }, [collectorReady]);
  return (
    <UsageProvider subscriptionView={subscriptionView} onUsage={isQuickSurface ? undefined : onUsage} shared={isQuickSurface} collectorReady={collectorReady}>
      {!isQuickSurface && <TrayStatus />}
      <Panel ready={ready} setSubscriptionView={setSubscriptionView}/>
    </UsageProvider>
  );
}
