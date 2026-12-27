import { lazy, Suspense, useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ArrowRight, ChevronDown, ChevronRight, Info, ListFilter, Pin, Search, X } from "lucide-react";
import { accountProfile, displayReport, isCommittedRefresh, loadAccounts, poolValue, recentReport, sameScan,
  type Account, type AccountPrefs, type AccountProfile, type Period, type Platform, type Snapshot } from "../lib/accountUsage";
import { useAccountMeter, type AccountTarget, type OpenCurve } from "../lib/accountMeter";
import { L } from "../lib/i18n";
import { windowName } from "../lib/quotaSources";
import AccountExport from "./AccountExport";
import { useAccountDisplay, displayAccounts, setAccountDisplay } from "../lib/accountDisplay";
import { isForeground } from "../lib/desktopBackground";
import { grouped, reset } from "../lib/fmt";
import { usePanelState } from "../lib/panelMemory";
import { getPref, usePref } from "../lib/prefs";
import AccountOverview from "./AccountOverview";
import CurrentBalances from "./CurrentBalances";
import { useReadingClock } from "../lib/useReadingClock";
import type { EditorTarget } from "./SubscriptionCalendar";
import type { SheetName } from "./AccountSheets";
import { money, percent as pct, platforms, spentMoney, subtotal } from "../lib/subscription";
import PlatformMark from "../ui/PlatformMark";
import { actionState, onActionChange } from "../lib/quotaActions";
import "./accounts.css";

const AccountAddDialog = lazy(() => import("./AccountAddDialog"));
const AccountSheets = lazy(() => import("./AccountSheets"));
const CockpitRecovery = lazy(() => import("./CockpitRecovery"));

function AccountRow({ account, profile, pinned, now, rangeTitle, select, offline }: {
  account: Account; profile?: AccountProfile; pinned?: boolean; offline: boolean; now: number; rangeTitle: string; select: (a: Account) => void;
}) {
  const { platform, models, badge, planTitle, pool, value, expired, remaining, fee, sum, old, reason, state, name, formula } =
    useAccountMeter(account, profile, now, "", offline);
  return <div className={"aq-row ql-pane " + platform}>
    <button type="button" className="aq-summary" aria-haspopup="dialog" onClick={() => select(account)}>
      <span className="aq-ident">
        <PlatformMark platform={platform} />
        <span className="aq-name">
          <span>{pinned && <Pin size={12} aria-label={L("已置顶")}/>}<strong title={name}>{name}</strong>{badge && <b>{badge}</b>}</span>
          <small title={planTitle}>{planTitle}</small>
        </span>
        {fee != null && <span className="aq-fee">{money(fee)}<small>{L("折合月费")}</small></span>}
        <ChevronRight size={15} />
      </span>
      <span className="aq-meter" title={pool?.observedAt ? L("采样 %@", reset(pool.observedAt)) : undefined}>
        <span><span title={formula || undefined}>{pool ? windowName(pool.key, pool.label) : L("暂无读数")}
          {formula && !!pool.sampleCount && <span className="aq-provenance"> · {L("%@ 段有效样本", grouped(pool.sampleCount))}</span>}
          {value?.manual && <span className="aq-provenance"> · {L("手填参照")}</span>}</span>
          <strong>{remaining == null ? state : old ? L("上次剩余 %@", pct(remaining)) : L("剩余 %@", pct(remaining))}</strong></span>
        <span className="aq-track"><span style={{ width: (remaining ?? 0) + "%" }} /></span>
      </span>
      {value ? <span className="aq-values">
        <span><small>{L("满额估值")}</small><strong>{money(value.full)}</strong></span>
        <span><small>{L("已用估值")}</small><strong>{spentMoney(value)}</strong></span>
        <span><small>{L("剩余估值")}</small><strong>{money(value.left)}</strong></span>
      </span> : <span className="aq-reason">{account.pendingLogin ? L("核实身份后即可读取额度") : reason}</span>}
      <span className="aq-tile-note">
        <span>{L("%@ API 用量", rangeTitle)} · {sum.requests ? subtotal(models) : L("未记录")}</span>
        <span className={old && !expired ? "aq-stale" : ""}>{expired ? L("已过期") : pool?.resetAt ? L("重置 %@", reset(pool.resetAt)) :
          pool?.observedAt ? L("采样 %@", reset(pool.observedAt)) : L("暂无读数")}</span>
      </span>
    </button>
  </div>;
}

export default function Accounts({ onCurve, onHidden, resume }: { onCurve: OpenCurve; onHidden:()=>void; resume?: AccountTarget }) {
  const display=useAccountDisplay();
  const job = useSyncExternalStore(onActionChange, actionState, actionState);
  const [adding, add] = useState<Account | true | null>(null);
  const [focus, focusAccount] = useState<string>();
  const [requested, choosePeriod] = usePref<Period>("aq-period", "month");
  const target = useRef(requested);
  target.current = requested;
  const [platform, choosePlatform] = usePref<Platform | "all">("aq-platform", "all");
  const [snapshot, setData] = useState<Snapshot | null>(() => displayReport(requested));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const request = useRef(0);
  const refresh = useCallback(() => {
    const seq = ++request.current;
    setBusy(true);
    loadAccounts(target.current).then(result => {
      if (seq !== request.current) return;
      const current = sameScan(result, target.current);
      if (!current && result.period !== target.current) return;
      setData(current ?? result);
      setError(false);
    }).catch(() => { if (seq === request.current) setError(true); })
      .finally(() => { if (seq === request.current) setBusy(false); });
  }, []);
  useEffect(() => {
    let deferred = false;
    const resume = () => {
      if (!isForeground()) return;
      const cached = recentReport(target.current);
      deferred = !cached && !!actionState().pending;
      if (cached) {
        ++request.current;
        setData(cached);setBusy(false);setError(false);
      } else if (!deferred) refresh();
    };
    const visible = (e: Event) => {
      if (!isForeground()) return;
      // A completed login can publish its fresh report just before it
      // releases the action gate. Consume it without a second scan.
      if (isCommittedRefresh(e) || actionState().pending) resume();
      else refresh();
    };
    const stop = onActionChange(() => { if (deferred && !actionState().pending) resume(); });
    resume();
    const timer = window.setInterval(resume, 60_000);
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("quotalens:visibility", resume);
    window.addEventListener("tokei:account-refresh", visible);
    return () => {
      stop();
      ++request.current;
      window.clearInterval(timer);
      window.removeEventListener("tokei:account-refresh", visible);
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("quotalens:visibility", resume);
    };
  }, [refresh]);
  // Change the data in the same paint as the selection. A pending refresh
  // must keep the calendar, graph metric and keyboard focus intact.
  const matching = sameScan(snapshot, requested);
  const data = matching ?? snapshot;
  const period = data?.period ?? requested;
  const changePeriod = (next: Period) => {
    target.current = next;
    choosePeriod(next);
    if (!sameScan(snapshot, next)) refresh();
  };
  const accounts = (data?.accounts ?? []).filter(a => platform === "all" || platform === a.platform);
  accounts.sort((a,b) => Number(b.id === focus) - Number(a.id === focus) || Number(b.active) - Number(a.active) || Number(!!b.models.length) - Number(!!a.models.length)
    || Number(b.windows.some(w => !w.expired)) - Number(a.windows.some(w => !w.expired)));
  const unassigned = (data?.unassigned ?? []).filter(u => platform === "all" || platform === u.platform);
  const unknown = unassigned.flatMap(u => u.models);
  const [query, setQuery] = usePanelState("overview.search","");
  const [showBalances, setShowBalances] = useState(false);
  const canResume = resume && !display.hidden.has(resume.id) &&
    accounts.some(a => a.id === resume.id && a.platform === resume.platform);
  const [sheet, setSheet] = useState<SheetName | "recover" | null>(canResume ? "detail" : null);
  const [editor, setEditor] = useState<EditorTarget>({});
  const [selected, setSelected] = useState<AccountTarget | undefined>(canResume ? resume : undefined);
  const edit = (target: EditorTarget) => { setEditor(target); setSheet("billing"); };
  const details = (account: Account, key?: string) => {
    if (account.pendingLogin && !key) { add(account);return; }
    setSelected({ id: account.id, platform: account.platform, key });
    setSheet("detail");
  };
  const connect = (a: Account) => { setSheet(null); add(a); };
  const rowProps = { select: details, now: useReadingClock(data), offline: error };
  const [pricedOnly, setPricedOnly] = usePanelState("overview.priced",false);
  const closeAdd = (id?: string) => {
    add(null);
    if (!id) return;
    setQuery("");setPricedOnly(false);focusAccount(id);
    if(display.hidden.has(id)) setAccountDisplay(id,{hidden:false});
    const match = recentReport()?.accounts.find(a => a.id === id);
    if (match && platform !== "all" && match.platform !== platform) choosePlatform("all");
  };
  const close = () => setSheet(null);
  const ranges = { today: L("今天"), "7d": L("近 7 天"), month: L("本月"), "30d": L("近 30 天") };
  const visibleAccounts=displayAccounts(accounts,display);
  const hiddenCount=accounts.length-visibleAccounts.length;
  if(focus)visibleAccounts.sort((a,b)=>Number(b.id===focus)-Number(a.id===focus));
  const filtered = visibleAccounts.filter(a => {
    const prefs = getPref<AccountPrefs>("aq-v1-" + a.id, {});
    if (pricedOnly && !a.windows.some(w => poolValue(a.platform, w, Date.now()/1000, prefs.manual?.[w.key]))) return false;
    return [a.label, a.plan, prefs.alias, platforms[a.platform], a.id.slice(0,4)].join(" ").toLowerCase().includes(query.toLowerCase().trim());
  });
  const current = filtered.filter(a => a.active && !a.pendingLogin);
  return <section className="aq" aria-busy={busy}>
    {error && <p role="alert" className="aq-alert">{L("读取账号统计失败，请检查本机数据源后刷新。")} <button type="button" onClick={refresh}>{L("刷新")}</button></p>}
    {!data && busy && <div className="aq-first" role="status"><div className="spinner" />{L("正在核对本地额度与请求记录…")}</div>}
    {data && <>
      <AccountOverview snapshot={data} platform={platform} accounts={accounts} visible={visibleAccounts} unassigned={unknown}
        changePeriod={changePeriod} ranges={ranges} refresh={refresh} busy={busy} edit={edit} details={details}
        add={() => add(true)} adding={!!job.pending}
        showModels={() => setSheet("models")}
        showUnassigned={() => setSheet("unassigned")} showMethod={() => setSheet("method")} />
      <section className="aq-table">
        <div className="aq-controls">
          <div className="aq-heading">
            <h2>{L("订阅账号")} <span>{filtered.length}</span></h2>
            {current.length > 0 && <button type="button" className="aq-balance-toggle"
              aria-expanded={showBalances} onClick={() => setShowBalances(open => !open)}>
              {L("当前账号剩余额度")}<ChevronDown size={13} aria-hidden="true"/>
            </button>}
          </div>
          <div className="aq-tabs">
            {(["all", "codex", "antigravity"] as const).map(p => <button key={p} aria-pressed={platform === p}
              onClick={() => { choosePlatform(p); setQuery(""); }}>{p === "all" ? L("全部") : platforms[p]}
              <span>{data.accounts.filter(a => !display.hidden.has(a.id) && (p === "all" || a.platform === p)).length}</span></button>)}
          </div>
          <div className="aq-filters">
            <label><Search size={15} /><input aria-label={L("搜索账号或套餐")} placeholder={L("搜索账号或套餐")}
              value={query} maxLength={60} onChange={event => setQuery(event.target.value)}
              onKeyDown={event => {
                if (event.key === "Escape" && !event.nativeEvent.isComposing && query) { event.preventDefault(); setQuery(""); }
              }} />
              {query && <button aria-label={L("清空")} onClick={() => setQuery("")}><X size={13}/></button>}</label>
            <button className="aq-filter" aria-label={L("只看可估值账号")} title={L("只看可估值账号")}
              aria-pressed={pricedOnly} onClick={() => setPricedOnly(!pricedOnly)}><ListFilter size={16} /></button>
          </div>
        </div>
        {showBalances && current.length > 0 &&
          <CurrentBalances data={data} accounts={current} now={rowProps.now} details={details} stale={error}/>}
        {filtered.length > 0 ? <div className="aq-cards">
          {filtered.map(a => <AccountRow key={a.platform + a.id} account={a} profile={accountProfile(data,a)}
            pinned={display.pinned.has(a.id)} {...rowProps} rangeTitle={ranges[period]} />)}
        </div> : <div className="aq-empty">{!visibleAccounts.length && hiddenCount ? <>
          <span>{L("全部账号已隐藏")}</span><button onClick={onHidden}>{L("查看已隐藏账号")}</button>
        </> : accounts.length ? <>{L("没有匹配的账号")}
          <button onClick={() => { setQuery(""); setPricedOnly(false); }}>{L("清除筛选")}</button></>
          : <><span>{L("从本机添加已登录的账号，或连接新的订阅。")}</span>
            <button className="aq-primary" disabled={!!job.pending} onClick={() => add(true)}>{L("添加账号")}</button></>}</div>}
        <div className="aq-table-footer">
          {hiddenCount>0 && visibleAccounts.length>0 && <button onClick={onHidden}>{L("已隐藏 %@ 个",String(hiddenCount))}<ArrowRight size={14}/></button>}
          <button onClick={() => setSheet("method")}><Info size={14}/>{L("估值方法与数据来源")}</button>
          {(unknown.length > 0 || (platform !== "antigravity" && (!!data.links?.length || data.linksInvalid))) &&
            <button onClick={() => setSheet("unassigned")}>{platform !== "antigravity" && (data.eligible?.length || data.links?.length)
              ? L("未归属用量与补录") : L("查看未归属用量")}<ArrowRight size={14}/></button>}
          <AccountExport accounts={filtered} now={rowProps.now} range={ranges[period]} />
        </div>
      </section>
      <div className="aq-caption">{L("成本按 API 价估算,非订阅实付")} · {L("时间筛选仅影响用量明细")}</div>
      {adding && <Suspense fallback={null}><AccountAddDialog data={data} platform={platform}
        target={adding === true ? undefined : adding} close={closeAdd}/></Suspense>}
      {sheet && <Suspense fallback={null}>
        {sheet === "recover" ? <CockpitRecovery data={data} close={close}/> :
          <AccountSheets sheet={sheet} offline={error} data={data} accounts={accounts} visibleAccounts={visibleAccounts} platform={platform}
            rangeTitle={ranges[period]} now={rowProps.now} selected={selected} editor={editor} edit={edit}
            connect={job.pending ? undefined : connect} onCurve={onCurve} close={close} refresh={refresh} busy={busy}
            recover={() => setSheet("recover")}/>}
      </Suspense>}
    </>}
  </section>;
}
