import { lazy, Suspense, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ArrowUpRight, CheckCircle2, ChevronRight, CircleAlert, Clock3, Eye, EyeOff, History, Info, Link2,
  LayoutGrid, List, ListChecks, Pause, PencilLine, Pin, PinOff, Play, Plus, RefreshCw, Search, X } from "lucide-react";
import { isForeground } from "../lib/desktopBackground";
import { accountProfile, displayReport, isCommittedRefresh, loadAccounts, poolValue, profilePlatform, recentReport, retryableProfile, type Account, type Platform, type Pool, type Snapshot } from "../lib/accountUsage";
import { setAccountDisplay, useAccountDisplay } from "../lib/accountDisplay";
import { ALERT_KEY, isLow, threshold, validBalance, validReading } from "../lib/quickQuota";
import { usePanelState } from "../lib/panelMemory";
import { getPref, usePref, usePrefsVersion } from "../lib/prefs";
import { accountName, accountPrefs, money, percent, platforms } from "../lib/subscription";
import { actionState, currentExtras, transientUntil, connection, dismissMessage, errorText, needsLogin, onActionChange, perform, refreshStatus, refreshTargets, retryTargets, stopRefresh, type QuotaAction } from "../lib/quotaActions";
import { importedSource, recentReading, sourceName, windowExpiry, windowName } from "../lib/quotaSources";
import { reset } from "../lib/fmt";
import { data as localized, L } from "../lib/i18n";
import { antigravityEstimateIssue } from "../lib/antigravityAccountQuota";
import BalanceTrend from "../ui/BalanceTrend";
import PlatformMark from "../ui/PlatformMark";
import { QuotaAmounts } from "../ui/QuotaAmounts";
import QuotaList from "./QuotaList";
import { useReadingClock } from "../lib/useReadingClock";
import "./accounts.css";
import "./accountQuotas.css";

const CockpitRecovery = lazy(() => import("./CockpitRecovery"));
const AccountAddDialog = lazy(() => import("./AccountAddDialog"));
const SubscriptionForm = lazy(() => import("./SubscriptionEditor").then(({ SubscriptionForm }) => ({ default: SubscriptionForm })));

type Target = { platform: Platform; id: string; key: string };
type OpenChart = (target: Target) => void;
type Confirmation = { kind: "recover" } | { kind: "login"; target?: Account } | { kind: "sources" } | { kind: "auto"; enable: boolean }
  | { kind: "profile-state"; target: Account; pause: boolean }
  | { kind: "refresh"; targets: ReturnType<typeof refreshTargets>; retry?: boolean }
  | { kind: "edit"; target: Account } | { kind: "hide"; targets: Account[] };
type Status = "all" | "connected" | "pending" | "paused" | "recent" | "outdated" | "failed" | "low" | "pinned" | "hidden";
const profileAction = (pause: boolean) => pause ? L("暂停独立登录") : L("恢复独立登录");
function date(stamp: number) {
  return new Date(stamp * 1000).toLocaleDateString(undefined, { year: "numeric", month: "2-digit", day: "2-digit" });
}

function relative(seconds: number) {
  const n = Math.max(0, Math.floor(seconds / 60)), h = Math.floor(n / 60), d = Math.floor(h / 24);
  if (d) return L("%@ 天 %@ 小时", String(d), String(h % 24));
  if (h) return L("%@ 小时 %@ 分", String(h), String(n % 60));
  return n ? L("%@ 分钟", String(n)) : L("不到 1 分钟");
}

function Reading({ a, pool, now, previous, onCurve, owner, manual, trend }: {
  a: Account; pool: Pool; now: number; previous: boolean; onCurve: OpenChart; owner: string; manual?: string; trend?: boolean;
}) {
  const { key, remaining, observedAt, resetAt } = pool;
  const name = windowName(key, pool.label);
  const valid = validReading(pool, now);
  const expired = valid && (pool.expired || !(windowExpiry(pool) > now));
  const source = pool.source ?? (a.imported ? "imported" : undefined);
  // Connectivity describes the next refresh. Valid measurements retain their
  // original valuation until this exact quota window expires.
  const valuation = valid && !expired ? poolValue(a.platform, pool, now, manual) : null;
  const method = valuation?.manual ? L("手填参照") : L("API 等价估值");
  const low = !previous && isLow(pool, now, threshold(getPref(ALERT_KEY,20)), a.imported);
  const more = valid && !expired && resetAt ? relative(resetAt - now) : "";
  const issue = a.platform === "antigravity" && !valuation ? antigravityEstimateIssue(pool, expired) : undefined;
  const reason = issue ?? (remaining === 100 ? L("尚无额度降幅，等待估值样本。")
    : !pool.reason || /cockpit/i.test(pool.reason) ? undefined : localized(pool.reason));
  return <button className={"qq-reading" + (expired ? " qq-old" : "")} type="button"
    aria-label={L("查看 %@ 的 %@ 曲线", owner, name)}
    onClick={() => onCurve({ id: a.id, key, platform: a.platform })}>
    <div className="qq-pool-head">
      <span>{name}</span><ArrowUpRight size={14}/>
    </div>
    <div className="qq-value"><strong>{valid && !expired ? percent(remaining) : "—"}</strong>
      {valid && (expired ? <span>{L("已过期")}</span>
        : previous || !recentReading(pool, now, a.imported) ? <span className="qq-previous">{L("上次读数")}</span>
        : <span>{L("剩余")}</span>)}
    </div>
    <div className={"qq-bar" + (low ? " qq-low" : "")}>
      <i style={{ width: valid && !expired ? remaining + "%" : "0%" }} />
    </div>
    {valid && !expired && <QuotaAmounts value={valuation} method={method} reason={reason}/>}
    <div className="qq-reset">
      <Clock3 size={12} />
      {!valid ? L("暂无读数") : expired ? issue ?? L("等待更新") : resetAt ?
        <span>{L("%@ 重置", reset(resetAt))}{more && <small> · {more}</small>}</span> : L("未提供重置时间")}
    </div>
    {valid && <div className="qq-source">{sourceName(source)} · {L("采样 %@",reset(observedAt))}
      {valuation?.manual && (previous || importedSource(source)) && <> · {method}</>}</div>}
    {trend && !expired && <BalanceTrend compact pool={pool}/>}
  </button>;
}

function QuotaCard({ a, now, onCurve, stale, confirm, data, pending, selected,
  pinned, hidden, checked, toggle, restore }: {
  a: Account; now: number; onCurve: OpenChart; stale?: string; confirm: (s: Confirmation) => void;
  data: Snapshot; pending?: QuotaAction; selected: boolean;
  pinned: boolean; hidden: boolean; checked?: boolean; toggle: () => void; restore: () => void;
}) {
  // A ledger entry alone does not imply a live connection.
  const profile = accountProfile(data, a);
  const paused = !!profile?.paused;
  const idle = paused && !a.active;
  const editor = a.platform === "antigravity" && a.active && a.cliActive === false;
  const history = !!a.pendingLogin || (!a.active && !profile);
  const available = connection(data, a);
  const retryProfile = !paused && profile?.error && available?.[0] === "refresh-current" ? profile : undefined;
  const refresh = pending && ((pending[0] === "refresh-all" && actionState().progress?.id === a.id)
    || (pending[0] === "profile" && pending[1] === profile?.profile)
    || (pending[0] === "refresh-current" && pending[1] === a.platform && pending[2] === a.id));
  const prefs = accountPrefs(a);
  const price = prefs.fee;
  const name = prefs.alias || a.label;
  const windows = a.windows.filter(w => validReading(w, now));
  const outdated = !a.pendingLogin && !idle && (stale || !windows.some(p => validBalance(p,now) && recentReading(p,now,a.imported)));
  return <article className={"qq-card " + a.platform + (selected || checked ? " qq-target" : "")}
    data-pinned={pinned} data-hidden={hidden} data-profile-paused={paused}>
    <header>
      {checked !== undefined ? <label className="qq-row-check"><input type="checkbox" className="qq-check" checked={checked}
        aria-label={L("选择 %@", name)} onChange={toggle}/></label> : <PlatformMark platform={a.platform} />}
      <div className="qq-identity">
        <div><h2 title={name}>{name}</h2>
          {a.active ? <span className="qq-active">{editor ? L("编辑器") : L("当前")}</span> : profile ? null
            : a.pendingLogin ? <span className="qq-attn">{L("待连接")}</span> : <span className="qq-archived">{L("历史记录")}</span>}
          {profile && <button type="button" className="qq-profile-toggle qq-connected" data-state={paused ? "paused" : "active"}
            disabled={!!pending} aria-haspopup="dialog" title={profileAction(!paused)} aria-label={profileAction(!paused)+" · "+name}
            onClick={() => confirm({kind:"profile-state",target:a,pause:!paused})}>
            {paused ? <Play size={11} aria-hidden/> : <Pause size={11} aria-hidden/>}
            {paused ? L("独立登录已暂停") : L("独立登录")}
          </button>}
          {!!outdated && <span className="qq-attn">{stale ? refreshStatus(stale) : L("待更新")}</span>}
        </div>
        <div className="qq-plan"><span>{platforms[a.platform]}</span><b>{L(a.plan)}</b>
          {a.subscriptionUntil ? <span>{L("有效至 %@", date(a.subscriptionUntil))}</span>
            : price && <span>{money(Number(price))} / {prefs.cycle === "yearly" ? L("年") : L("月")}</span>}
        </div>
      </div>
      {available ? <button className="qq-update" type="button" disabled={!!pending}
        aria-label={L("刷新 %@ 的额度", name)}
        title={available[0] === "profile" ? L("通过独立登录刷新") : L("通过官方 CLI 刷新当前账号")}
        onClick={() => void perform(available, { accountId: a.id, platform: a.platform })}>
        <RefreshCw size={14} className={refresh ? "aq-spinning" : ""} />
        <span>{stale && !retryProfile ? L("重试") : L("刷新")}</span>
      </button> : paused ? null : <button type="button" className="qq-update qq-connect"
        aria-haspopup="dialog" aria-label={L("连接 %@", name)}
        title={data.connectors?.[a.platform] ? L("连接账号") : L("未检测到官方 CLI")} disabled={!!pending}
        onClick={() => confirm({ kind: "login", target: a })}>
        <Link2 size={14}/>{L("连接")}
      </button>}
    </header>
    {stale && <small className="qq-reason"><CircleAlert size={14}/><span>{!paused && profile && ["no_account","invalid_profile"].includes(stale)
      ? L("独立登录已失效。重新连接后可继续查询，历史记录会保留。") : errorText(stale)}</span>
      {retryProfile && <button type="button" disabled={!!pending}
        onClick={() => void perform(["profile",retryProfile.profile],{accountId:a.id,platform:a.platform})}>
        {L("重新查询独立登录")}</button>}
      {!paused && available && (profile || needsLogin(stale)) && <button type="button" aria-haspopup="dialog" disabled={!!pending}
        onClick={() => confirm({kind:"login",target:a})}>{L("重新连接")}</button>}
    </small>}
    {windows.length ? <div className="qq-readings">
      {windows.map(pool => <Reading key={pool.key} {...{ a, pool, now, onCurve }} owner={name} trend={windows.length === 1}
        manual={prefs.manual?.[pool.key]} previous={!!stale || history || idle}/>)}
    </div> : <div className="qq-nodata"><Clock3 size={17}/>{a.pendingLogin ? L("核实身份后即可读取额度") : history || paused ? L("暂无读数") : L("暂无读数，请刷新账号额度。")}</div>}
    {editor && !profile && <small className="qq-note">{L("当前显示编辑器快照。连接独立登录后，即可联网刷新额度。")}</small>}
    {history && a.platform === "antigravity" && !a.pendingLogin && <small className="qq-note">
      {L("选择「连接」可独立登录此账号，无需切换编辑器账号。")}
    </small>}
    <footer className="qq-tools">
      <small title={a.label}>#{a.id.slice(0,4)}{prefs.alias && " · " + a.label}</small>
      {!profile && available?.[0] === "refresh-current" && !needsLogin(stale) &&
        <button type="button" aria-haspopup="dialog" aria-label={L("独立登录") + " · " + name} disabled={!!pending}
          onClick={() => confirm({ kind: "login", target: a })}><Link2 size={14}/>{L("独立登录")}</button>}
      {!hidden && <button type="button" aria-pressed={pinned} onClick={() => setAccountDisplay(a.id, { pinned: !pinned })}
        aria-label={pinned ? L("取消置顶 %@",name) : L("置顶 %@",name)}>
        {pinned ? <PinOff size={14}/> : <Pin size={14}/>}{pinned ? L("取消置顶") : L("置顶")}
      </button>}
      <button type="button" aria-haspopup="dialog" aria-label={L("编辑 %@ 的备注和订阅",name)}
        title={L("编辑备注和订阅")} onClick={() => confirm({ kind: "edit", target: a })}>
        <PencilLine size={14}/>{L("编辑")}
      </button>
      {hidden ? <button type="button" onClick={restore} aria-label={L("恢复显示 %@", name)}>
        <Eye size={14}/>{L("恢复显示")}
      </button> : <button type="button" aria-haspopup="dialog" aria-label={L("隐藏 %@",name)}
        onClick={() => confirm({ kind:"hide", targets:[a] })}>
        <EyeOff size={14}/>{L("隐藏")}
      </button>}
    </footer>
  </article>;
}

function Popup({ close, choice, data, start, hide }: {
  close: () => void; choice: Exclude<Confirmation, {kind:"login" | "recover"}>; data: Snapshot; start: (action: QuotaAction) => void;
  hide: (targets: Account[]) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return <dialog ref={ref} className="qq-dialog" aria-labelledby="qq-heading"
    onCancel={event => {event.preventDefault(); close();}} onMouseDown={e => { if (e.target === e.currentTarget) close(); }}>
    <div>
      <header><h2 id="qq-heading">{choice.kind === "edit" ? L("编辑备注和订阅") :
        choice.kind === "profile-state" ? profileAction(choice.pause) :
        choice.kind === "hide" ? L("隐藏 %@ 个账号", String(choice.targets.length)) :
        choice.kind === "refresh" ? choice.retry ? L("重试失败的账号") : L("刷新已连接账号") :
        choice.kind === "auto" ? L("自动同步") : L("查询已登录账号")}</h2>
        <button type="button" onClick={close} aria-label={L("关闭")}><X size={17}/></button></header>
      {choice.kind === "profile-state" ? <>
        <div className="qq-edit-account">
          <PlatformMark platform={choice.target.platform}/>
          <span><strong>{accountName(choice.target)}</strong>
            <small>{platforms[choice.target.platform]} · {L(choice.target.plan)} · #{choice.target.id.slice(0,4)}</small></span>
        </div>
        <p>{choice.pause ? L("仅暂停 QuotaLens 使用此账号的独立登录。不会退出官方客户端，也不会删除授权或历史记录。")
          : L("恢复后，QuotaLens 可以再次通过此账号的独立登录查询额度。自动同步仍按原设置运行。")}</p>
        {choice.pause && <p>{L("当前工作账号的本机采集和查询仍按原设置运行。可随时在此恢复独立登录。")}</p>}
        <footer>
          <button type="button" className="ql-button" onClick={close}>{L("取消")}</button>
          <button type="button" className="ql-button qq-primary qq-profile-confirm"
            onClick={() => start(["profile-state",choice.target.platform,choice.target.id,choice.pause ? "pause" : "resume"])}>
            {profileAction(choice.pause)}
          </button>
        </footer>
      </> : choice.kind === "edit" ? <>
        <div className="qq-edit-account">
          <PlatformMark platform={choice.target.platform}/>
          <span><strong>{choice.target.label}</strong>
            <small>{platforms[choice.target.platform]} · {L(choice.target.plan)} · #{choice.target.id.slice(0,4)}</small></span>
        </div>
        <Suspense fallback={<span className="spinner"/>}><SubscriptionForm account={choice.target} close={close}/></Suspense>
      </> : choice.kind === "sources" ? <>
        <p>{L("通过官方 CLI 识别本机登录的账号，并联网查询额度。只有核实身份后才会保存读数。")}</p>
        {(["codex","antigravity"] as const).map(p => <button type="button" key={p} className="qq-choice" disabled={!data.connectors?.[p]}
          onClick={() => start(["direct",p])}>
          <PlatformMark platform={p}/><span><strong>{platforms[p]}</strong>
            <small>{data.connectors?.[p] ? L("查询当前登录的账号") : L("未检测到官方 CLI")}</small></span>
          <ChevronRight size={16}/>
        </button>)}
        {data.profiles?.filter(p => (!p.id ||
          !data.accounts.some(a => a.platform === profilePlatform(p) && a.id === p.id)) && retryableProfile(data,p)).map(p =>
          <button type="button" className="qq-choice" key={p.profile} disabled={!data.connectors?.[profilePlatform(p)]}
            onClick={() => start(["profile",p.profile])}>
            <PlatformMark platform={profilePlatform(p)}/><span><strong>{platforms[profilePlatform(p)]}</strong>
              <small>{L("重新查询独立登录")} · {p.profile.slice(0,4)}{p.error && " · " + refreshStatus(p.error)}</small>
            </span><RefreshCw size={16}/>
          </button>)}
        <p>{L("「同步本机」只读取本机记录。历史账号保留上次读数和采样时间。")}</p>
      </> : choice.kind === "auto" ? <>
        <p>{L("开启后，每 10 分钟联网查询当前账号和未暂停的独立登录，不会切换工作账号。")}</p>
        <p>{L("QuotaLens 通过官方 CLI 识别本机登录身份。自动同步默认关闭，关闭后仍可手动刷新。")}</p>
        <footer>
          <button type="button" className="ql-button" onClick={close}>{L("取消")}</button>
          <button type="button" className="ql-button qq-primary" onClick={() => start(["auto", choice.enable ? "on" : "off"])}>
            {choice.enable ? L("开启自动同步") : L("关闭自动同步")}
          </button>
        </footer>
      </> : <>
        <p>{choice.kind === "hide" ? L("隐藏不影响订阅扣费、登录状态或本机账本。费用和用量仍计入统计，可在「已隐藏」中恢复显示。") :
          choice.retry ? L("仅重试上次未能更新的 %@ 个账号。已成功、未查询及需要重新登录的账号均会跳过。",String(choice.targets.length)) :
          L("将联网查询当前筛选下的 %@ 个已连接账号。仅保留历史记录或尚未连接的账号会跳过。",String(choice.targets.length))}</p>
        <div className="qq-batch-list">{choice.targets.map(item => {
          const account = data.accounts.find(a => a.platform === item.platform && a.id === item.id);
          return account && <div key={item.platform + item.id}><PlatformMark platform={account.platform}/>
            <span>{accountName(account)}</span><small>{L(account.plan)} · #{account.id.slice(0,4)}</small></div>;
        })}</div>
        <footer>
          <button type="button" className="ql-button" onClick={close}>{L("取消")}</button>
          {choice.kind === "hide" ? <button type="button" className="ql-button qq-primary"
            onClick={() => hide(choice.targets)}>{L("确认隐藏")}</button> :
          <button type="button" className="ql-button qq-primary" onClick={() => start(["refresh-all"])}>
            {L("刷新 %@ 个账号",String(choice.targets.length))}
          </button>}
        </footer>
      </>}
    </div>
  </dialog>;
}

export default function AccountQuotas({ onCurve, initialId, showHidden = false }: {
  onCurve: OpenChart; initialId?: string; showHidden?: boolean;
}) {
  const job = useSyncExternalStore(onActionChange, actionState, actionState);
  const entered = useRef(job.version);
  const [snapshot, setData] = useState(() => displayReport());
  const display = useAccountDisplay();
  usePrefsVersion([ALERT_KEY,...(snapshot?.accounts.map(a => "aq-v1-" + a.id) ?? [])]);
  const limit = threshold(getPref(ALERT_KEY,20));
  const [failure, setFailure] = useState(false);
  const [platform, select] = usePanelState<Platform | "all">("quota.platform","all");
  const [query, search] = usePanelState("quota.search","");
  const [layout, setLayout] = usePref<"auto" | "list" | "cards">("ql-quota-layout", "auto");
  const [remembered, setStatus] = usePanelState<Status>("quota.status",showHidden ? "hidden" : "all");
  const status = remembered === "low" && !limit ? "all" : remembered;
  const [highlight, mark] = useState<string | undefined>(() =>
    initialId && !showHidden && !display.hidden.has(initialId) ? initialId : undefined);
  const [checked, check] = useState<Set<string> | null>(null);
  const [change, setChange] = useState<{ ids: string[]; hidden: boolean }>();
  const resetView = (id?: string) => {
    select("all");setStatus(id && display.hidden.has(id) ? "hidden" : "all");search("");mark(id);check(null);
  };
  const updateFilter = (next: Status) => { setStatus(next);if (next === status || highlight === initialId) mark(undefined);if (checked) check(new Set()); };
  const [modal, show] = useState<Confirmation>();
  const { pending, stale } = job;
  const now = useReadingClock(snapshot, job.transient?.map(transientUntil));
  const extraWindows = currentExtras(job, snapshot, now);

  useEffect(() => {
    let stopped = false;
    let request = 0;
    const receive = (s: Snapshot) => {
      if (stopped) return;
      setData(s);
      setFailure(false);
    };
    const refresh = (event?: Event) => {
      if (!isForeground() || actionState().pending) return;
      const seq = ++request;
      const committed = event && isCommittedRefresh(event) && recentReport();
      if (committed) { receive(committed); return; }
      void loadAccounts("7d").then(s => {
        if (seq === request && !actionState().pending) receive(s);
      }).catch(() => { if (!stopped && seq === request) setFailure(true); });
    };
    const resume = () => {
      if (!isForeground()) return;
      const warm = recentReport();
      if (warm) receive(warm);
      else refresh();
    };
    resume();
    const clock = window.setInterval(() => {
      if (isForeground()) resume();
    }, 60000);
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("quotalens:visibility", resume);
    window.addEventListener("tokei:account-refresh", refresh);
    return () => {
      stopped = true;
      window.clearInterval(clock);
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("quotalens:visibility", resume);
      window.removeEventListener("tokei:account-refresh", refresh);
    };
  }, [job.version]);

  useEffect(() => {
    // A single refresh must not discard a search, platform or bulk selection.
    if (job.version !== entered.current && job.selected && !job.failed && !modal) mark(job.selected);
  }, [job.selected, job.failed, job.version]);

  const start = (action: QuotaAction) => {
    const targets = modal?.kind === "refresh" ? modal.targets : undefined;
    const profile = action[0] === "profile" ? snapshot?.profiles?.find(p => p.profile === action[1]) : undefined;
    show(undefined);
    void perform(action, { targets, platform: profile && profilePlatform(profile), accountId: profile?.id ?? profile?.expected });
  };
  if (!snapshot) return <div className="page-loading" role="status">{failure ?
    <button onClick={() => start(["cache"])}>{L("刷新重试")}</button> :
    <><span className="spinner"/>{L("正在读取账号额度…")}</>}</div>;
  const rows = snapshot.accounts;
  const visible = rows.filter(a => !display.hidden.has(a.id));
  const hidden = rows.filter(a => display.hidden.has(a.id));
  const isHidden = status === "hidden";
  const list = !isHidden && (layout === "list" || (layout === "auto" && visible.length >= 4 && !initialId));
  const auto = snapshot.standalone?.autoRefresh === true;
  const paused = new Set(rows.filter(a => accountProfile(snapshot, a)?.paused));
  const errorFor = (a: Account) => paused.has(a) ? (a.active && a.cliActive !== false ? stale.get(a.id) : undefined)
    : accountProfile(snapshot, a)?.error ?? stale.get(a.id);
  const hasRecent = (a: Account) => !a.pendingLogin && !errorFor(a) && (a.active || !!connection(snapshot, a)) &&
    a.windows.some(p => recentReading(p, now, a.imported));
  const needsUpdate = (a: Account) => !hasRecent(a) || a.windows.some(p => !recentReading(p,now,a.imported));
  const connected = new Set(visible.filter(a => connection(snapshot, a)));
  const terms = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const matches = (a: Account) => {
    if (!terms.length) return true;
    const text = [accountName(a), a.label, a.plan, L(a.plan), platforms[a.platform],
      a.platform === "antigravity" ? L("反重力") : "", a.id].join(" ").toLowerCase();
    return terms.every(word => text.includes(word));
  };
  const inScope = (a: Account) => (platform === "all" || a.platform === platform) && matches(a);
  const scope = visible.filter(inScope);
  const groups = {
    all: scope, recent: scope.filter(hasRecent), connected: scope.filter(a => connected.has(a)),
    low: scope.filter(a => !a.pendingLogin && !errorFor(a) && (a.active || connected.has(a))
      && a.windows.some(pool => isLow(pool, now, limit, a.imported))),
    pending: scope.filter(a => !paused.has(a) && (!connected.has(a) || needsLogin(errorFor(a)))),
    failed: scope.filter(a => !!errorFor(a)),
    paused: scope.filter(a => paused.has(a)),
    outdated: scope.filter(a => !a.pendingLogin && (!paused.has(a) || a.active) && needsUpdate(a)),
    pinned: scope.filter(a => display.pinned.has(a.id)), hidden: hidden.filter(inScope)
  };
  const first = initialId === highlight ? initialId : undefined;
  const filtered = groups[status].sort((a,b) => Number(b.id === first) - Number(a.id === first)
    || Number(display.pinned.has(b.id)) - Number(display.pinned.has(a.id))
    || Number(b.id === highlight) - Number(a.id === highlight)
    || Number(b.active) - Number(a.active) || Number(connected.has(b)) - Number(connected.has(a))
    || Number(!!b.pendingLogin) - Number(!!a.pendingLogin));
  const selected = checked ? filtered.filter(a => checked.has(a.id)) : [];
  const allChecked = !!filtered.length && selected.length === filtered.length;
  const targets = refreshTargets(snapshot, checked ? selected : filtered);
  const retry = isHidden ? [] : retryTargets(targets, job.retry).filter(t => {
    const account = rows.find(a => a.id === t.id && a.platform === t.platform);
    const error = account && errorFor(account);
    return error && !needsLogin(error) && error !== "unsupported_cli";
  });
  const toggle = (id: string) => {
    const next = new Set(checked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    check(next);
  };
  const pin = (pinned: boolean) => {
    setAccountDisplay(selected.map(a => a.id), { pinned });
    if (!pinned && status === "pinned" && allChecked) setStatus("all");
    check(null);
  };
  const visibility = (ids: string[], hide: boolean, undo = false) => {
    setAccountDisplay(ids, { hidden: hide });
    check(null); show(undefined); mark(undefined);
    setChange(undo ? undefined : { ids, hidden: hide });
    if (isHidden && !hide && filtered.every(a => ids.includes(a.id))) setStatus("all");
  };
  const unhide = (targets: Account[]) => visibility(targets.map(a => a.id), false);
  const viewHidden = () => { resetView();setStatus("hidden"); };
  const renderCard = (a: Account) => <QuotaCard key={a.platform + a.id} a={a} now={now}
      pinned={display.pinned.has(a.id)} hidden={isHidden} checked={list ? undefined : checked?.has(a.id)} toggle={() => toggle(a.id)}
      restore={() => unhide([a])} data={snapshot} stale={errorFor(a)} onCurve={onCurve} confirm={show}
      pending={pending} selected={highlight === a.id}/>;
  const batch = job.progress;
  const message = pending ? (batch ? L("正在刷新第 %@ 个账号，共 %@ 个",String(batch.done+1),String(batch.total))
    : pending[0] === "auto" ? L("正在保存自动同步设置…")
    : pending[0] === "profile-state" ? L("正在保存独立登录设置…")
    : pending[0] === "recover" ? L("正在核对历史记录…")
    : pending[0] === "cache" ? L("正在读取本机额度记录…") : L("正在向平台查询额度…")) : job.message;
  return <section className="aq qq" aria-busy={!!pending}
    onKeyDown={event => {
      if (event.key !== "Escape" || event.nativeEvent.isComposing || modal) return;
      if (query && event.target instanceof HTMLInputElement) {
        event.preventDefault(); search(""); updateFilter(status);
      } else if (checked) { event.preventDefault(); check(null); }
    }}>
    <div className="qq-head">
      <div className="qq-title"><h1>{L("账号额度")}</h1>
        <div className="qq-meta">
          <span>{L("共 %@ 个账号", String(visible.length))} · {L("可刷新 %@ 个",String(connected.size))}</span>
          {!!hidden.length && <button type="button" className="qq-hidden" aria-pressed={isHidden}
            onClick={() => isHidden ? resetView() : viewHidden()}>
            <EyeOff size={13}/>{L("已隐藏 %@ 个",String(hidden.length))}
          </button>}
          {snapshot.standalone?.enabled && <button type="button" className="qq-auto" aria-haspopup="dialog"
            disabled={!!pending} data-on={auto} onClick={() => show({ kind: "auto", enable: !auto })}>
            <i aria-hidden="true"/>{auto ? L("自动同步 · 每 10 分钟") : L("自动同步 · 关")}
          </button>}
        </div>
      </div>
      <div className="qq-actions">
        {snapshot.standalone?.enabled && <button className="ql-button qq-recover" type="button" aria-haspopup="dialog"
          disabled={!!pending} title={L("从 Cockpit 补录")} onClick={() => show({kind:"recover"})}>
          <History size={15}/>{L("历史补录")}</button>}
        <button className="ql-button" disabled={!!pending} title={L("只读取本机记录")}
          onClick={() => start(["cache"])}>
          <RefreshCw size={15} className={pending?.[0] === "cache" ? "aq-spinning" : ""}/>{L("同步本机")}</button>
        <button className="ql-button" aria-haspopup="dialog" disabled={!!pending} onClick={() => show({ kind: "sources" })}>
          {L("查询当前账号")}<ChevronRight size={14}/></button>
        <button className="ql-button" aria-haspopup="dialog" disabled={!!pending || !targets.length}
          title={targets.length ? L("只刷新当前筛选下能查询的账号") : L("当前筛选下暂无可刷新的账号")}
          onClick={() => show({kind:"refresh",targets})}>{L("批量刷新")} <span>{targets.length}</span></button>
        <button className="ql-button qq-primary" aria-haspopup="dialog" disabled={!!pending}
          onClick={() => show({ kind: "login" })}><Plus size={16}/>{L("添加账号")}</button>
      </div>
    </div>
    <div className="aq-controls">
      <div className="aq-tabs">
        {(["all", "codex", "antigravity"] as const).map(p => <button key={p} aria-pressed={platform === p}
          onClick={() => { select(p); updateFilter(status); }}>{p === "all" ? L("全部") : platforms[p]}
          <span>{(isHidden ? hidden : visible).filter(a => p === "all" || a.platform === p).length}</span></button>)}
      </div>
      <div className="aq-filters">
        {!isHidden && <div className="ql-switch qv-switch" role="group" aria-label={L("账号显示方式")}>
          <button type="button" onClick={() => setLayout("list")} aria-pressed={list} title={L("紧凑列表")} aria-label={L("紧凑列表")}><List size={16}/></button>
          <button type="button" onClick={() => setLayout("cards")} aria-pressed={!list} title={L("详细卡片")} aria-label={L("详细卡片")}><LayoutGrid size={15}/></button>
        </div>}
        <select className="qq-select" value={status} aria-label={L("账号状态")} onChange={e => updateFilter(e.target.value as Status)}>
          <option value="all">{L("全部状态")}</option>
          <option value="recent">{L("近 1 小时有读数")} · {groups.recent.length}</option>
          <option value="connected">{L("可刷新")} · {groups.connected.length}</option>
          <option value="pending">{L("未连接")} · {groups.pending.length}</option>
          {(groups.paused.length > 0 || status === "paused") && <option value="paused">{L("已暂停")} · {groups.paused.length}</option>}
          {(groups.failed.length > 0 || status === "failed") && <option value="failed">{L("刷新失败")} · {groups.failed.length}</option>}
          <option value="outdated">{L("待更新")} · {groups.outdated.length}</option>
          {limit > 0 && <option value="low">{L("低额度 ≤ %@",limit+"%")} · {groups.low.length}</option>}
          <option value="pinned">{L("已置顶")} · {groups.pinned.length}</option>
          <option value="hidden">{L("已隐藏")} · {groups.hidden.length}</option>
        </select>
        <label><Search size={15}/><input aria-label={L("搜索账号或套餐")} placeholder={L("搜索账号或套餐")}
          maxLength={64} value={query} onChange={event => {search(event.target.value);updateFilter(status);}}/>
          {query && <button aria-label={L("清空")} onClick={() => {search("");updateFilter(status);}}><X size={13}/></button>}</label>
        <button type="button" className="ql-button qq-manage" aria-pressed={!!checked} disabled={!checked && !filtered.length}
          onClick={() => check(checked ? null : new Set())}>
          <ListChecks size={15}/>{checked ? L("完成") : L("批量管理")}
        </button>
      </div>
    </div>
    {checked && <div className="qq-selection" role="group" aria-label={L("批量管理")}>
      <label><input className="qq-check" type="checkbox" checked={allChecked} disabled={!filtered.length}
        ref={el => { if (el) el.indeterminate = !!selected.length && !allChecked; }}
        onChange={() => check(new Set(allChecked ? [] : filtered.map(a => a.id)))}/>
        {L("全选当前结果")}</label>
      <span aria-live="polite">{L("已选 %@ 个", String(selected.length))}</span>
      {isHidden ? <button disabled={!selected.length} type="button" onClick={() => unhide(selected)}>
        <Eye size={14}/>{L("恢复显示")}</button> : <>
        <button disabled={!selected.some(a => !display.pinned.has(a.id))} type="button" onClick={() => pin(true)}>
          <Pin size={14}/>{L("置顶")}</button>
        <button disabled={!selected.some(a => display.pinned.has(a.id))} type="button" onClick={() => pin(false)}>
          <PinOff size={14}/>{L("取消置顶")}</button>
        <button disabled={!selected.length} type="button" aria-haspopup="dialog"
          onClick={() => show({kind:"hide", targets:selected})}><EyeOff size={14}/>{L("隐藏")}</button>
      </>}
    </div>}
    {change && <div className="qq-info qq-change" role="status">
      <CheckCircle2 size={15}/><span>{change.hidden ? L("已隐藏 %@ 个",String(change.ids.length))
        : L("已恢复显示 %@ 个账号",String(change.ids.length))}</span>
      <button type="button" onClick={() => visibility(change.ids, !change.hidden, true)}>{L("撤销")}</button>
      <button type="button" onClick={() => setChange(undefined)} aria-label={L("关闭")}><X size={14}/></button>
    </div>}
    {isHidden && <div className="qq-info qq-hidden-note"><EyeOff size={15}/>
      <span>{L("隐藏不影响订阅扣费、登录状态或本机账本。费用和用量仍计入统计，可在「已隐藏」中恢复显示。")}</span>
      <button type="button" onClick={() => resetView()}>{L("返回账号列表")}</button>
    </div>}
    {failure && <div role="alert" className="qq-info qq-error">{L("额度列表读取失败，请再同步一次。")}</div>}
    {modal?.kind !== "login" && message && <div className={"qq-info" + (job.failed ? " qq-error" : "")} role="status">
      {pending ? <span className="spinner"/> : job.failed ? <CircleAlert size={15}/> :
        (retry.length || stale.size) && !job.selected ? <Info size={15}/> : <CheckCircle2 size={15}/>}
      <span>{message}</span>
      {!pending && retry.length > 0 && <button type="button" className="qq-retry" aria-haspopup="dialog"
        onClick={() => show({kind:"refresh",targets:retry,retry:true})}>
        <RefreshCw size={13}/>{L("仅重试失败项")} · {retry.length}
      </button>}
      {batch && <button type="button" disabled={job.cancelling} onClick={stopRefresh}>{job.cancelling ? L("正在停止…") : L("停止后续刷新")}</button>}{!pending && <button onClick={dismissMessage} aria-label={L("关闭")}><X size={15}/></button>}
    </div>}
    {!!extraWindows.length && <div className="qq-info qq-transient" role="status">
      <strong>{job.verified ? L("其他额度窗口") : L("本次查询 · 身份未核实")}</strong>
      {extraWindows.map(w => <span key={w.key}>{windowName(w.key)} · {w.remaining != null ? percent(w.remaining) : w.remainingAmount}
        {" · " + L("采样 %@",reset(w.observedAt))}{w.resetAt && " · " + L("%@ 重置",reset(w.resetAt))}</span>)}
      <span>{L("仅本次显示，不合并到账号历史。")}</span>
      <button onClick={dismissMessage} aria-label={L("关闭")}><X size={15}/></button>
    </div>}
    {filtered.length ? list ?
      <QuotaList accounts={filtered} data={snapshot} selected={highlight} pinned={display.pinned} refreshing={job.progress?.id}
        {...{ now, limit, checked, toggle, pending, errorFor, renderCard }}
        onConnect={target => show({ kind:"login", target })}
        onCurve={(a,p) => onCurve({platform:a.platform, id:a.id, key:p.key})} />
      : <div className="qq-grid">{filtered.map(renderCard)}</div>
      : <div className="aq-empty qq-empty">{!visible.length && hidden.length > 0 && !isHidden ? <>{L("全部账号已隐藏")}
        <button type="button" onClick={viewHidden}>{L("查看已隐藏账号")}</button></> : rows.length ? <>{L("没有匹配的账号")}
        <button onClick={() => resetView()}>{L("清除筛选")}</button></> :
        <><div>{L("从本机添加已登录的账号，或连接新的订阅。")}</div>
          <button type="button" disabled={!!pending} aria-haspopup="dialog" onClick={() => show({kind:"login"})}>
            <Plus size={15}/>{L("添加第一个账号")}</button></>}</div>}
    <div className="aq-caption">{L("各窗口可能共享额度，请勿相加。金额按 API 单价估算，时间为本机时区。")}</div>
    {modal?.kind === "recover" ? <Suspense fallback={null}><CockpitRecovery data={snapshot} close={() => show(undefined)}/></Suspense> :
      modal?.kind === "login" ? <Suspense fallback={null}><AccountAddDialog data={snapshot} platform={platform} target={modal.target}
      close={id => {show(undefined);if(id) resetView(id);}}/></Suspense> :
      modal && <Popup choice={modal} data={snapshot} close={() => show(undefined)} start={start}
        hide={targets => visibility(targets.map(a => a.id), true)}/>}
  </section>;
}
