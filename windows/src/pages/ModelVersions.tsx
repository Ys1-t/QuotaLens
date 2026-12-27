import { useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowRight, BellDot, Check, ChevronLeft, ChevronRight, CircleHelp, CircleAlert, FilterX,
  GitCompareArrows, History, RefreshCw, Search, X } from "lucide-react";
import { useAccountDisplay } from "../lib/accountDisplay";
import type { Platform } from "../lib/accountUsage";
import { grouped, human } from "../lib/fmt";
import { L } from "../lib/i18n";
import { crossAccountDifferences, lastVersions, platformName, ownerName, readVersions, unseenVersions, versionView,
  type Activity, type Comparison, type Evidence, type FirstSeen, type ModelChange, type RequestRow, type ServerReport,
  type Source, type VersionSnapshot, type VersionView, type WindowDays } from "../lib/modelVersions";
import { usePanelState } from "../lib/panelMemory";
import { usePref } from "../lib/prefs";
import { useUsageStore } from "../lib/store";
import PlatformMark from "../ui/PlatformMark";
import "./modelVersions.css";

const providers: Platform[] = ["codex", "antigravity"];
const pad = (n: number) => String(n).padStart(2, "0");
function date(at: number, seconds = false) {
  const d = new Date(at * 1000);
  return pad(d.getMonth()+1) + "/" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) +
    (seconds ? ":" + pad(d.getSeconds()) : "");
}
function stamp(at: number, seconds = false) {
  const d = new Date(at * 1000);
  return <time dateTime={d.toISOString()} title={d.toLocaleString()}>{date(at, seconds)}</time>;
}
function badge(g: Evidence) {
  switch (g.kind) {
    case "server": return L("服务端报告");
    case "requested": return L("请求模型");
    case "context": return L("会话记录");
    case "internal": return L("内部标识");
    case "display": return L("显示名称");
    default: return L("未记录");
  }
}
const who = (g: Evidence, view: VersionView) => (g.account && view.owners.get(g.account)) || L("未归属");
function code(value: string | null) {
  if (!value) return <span className="mv-muted">—</span>;
  const variant = /-(20\d{2}-?\d{2}-?\d{2}|v\d{1,4}|trial|control|canary|preview|beta)$/i.exec(value);
  return <code title={value}>{variant ? <>{value.slice(0,variant.index+1)}<mark>{variant[1]}</mark></> : value}</code>;
}

function useVersions() {
  const { updatedAt, refreshing, refreshLocal, error: scanError } = useUsageStore();
  const [data, setData] = useState(lastVersions);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const manual = useRef(false);
  useEffect(() => {
    function reset() {
      setData(undefined);
      setRetry(x => x + 1);
    }
    window.addEventListener("tokei:account-refresh", reset);
    return () => window.removeEventListener("tokei:account-refresh", reset);
  }, []);
  useEffect(() => {
    // Wait for a manual scan to publish its new cache. During normal background
    // collection the last valid report stays on screen.
    if (refreshing && (manual.current || lastVersions())) return;
    if (manual.current && scanError) {
      manual.current = false;
      setBusy(false);
      setError(true);
      return;
    }
    let alive = true;
    const force = manual.current || lastVersions()?.rows.length === 0;
    manual.current = false;
    setBusy(true);
    readVersions(force).then(result => {
      if (alive) { setData(result); setError(false); }
    }, () => { if (alive) setError(true); })
      .finally(() => { if (alive) setBusy(false); });
    return () => { alive = false; };
  }, [updatedAt, refreshing, scanError, retry]);
  return { data, busy: busy || (manual.current && refreshing), error, reload() {
    manual.current = true;
    if (!refreshing) refreshLocal();
    setRetry(n => n + 1);
  }};
}

function ActivityStrip({ activity, snapshot, view, platform }: {
  activity: Activity; snapshot: VersionSnapshot; view: VersionView; platform: Platform;
}) {
  const { latest, bars, at, count, assigned } = activity;
  const max = Math.max(...bars, 1);
  const step = (snapshot.now - view.start) / bars.length;
  const display = latest.observed || latest.requested;
  return <div className={"mv-activity mv-" + platform}>
    <div className="mv-activity-head"><PlatformMark platform={platform} /><strong>{platformName(platform)}</strong>
      <span className="mv-tag">{badge(latest)}</span><span className="mv-last">{stamp(at)}</span></div>
    <div className="mv-activity-body">
      <div><div className="mv-headline">{code(display)}</div>
        <div className="mv-subline"><b>{who(latest, view)}</b>
          {latest.observed && latest.requested && <span>{latest.requested}</span>}
          {!latest.observed && <span>{platform === "codex" ? L("未记录服务端版本") : L("未记录内部标识")}</span>}
        </div>
      </div>
      <div className="mv-mini">
        <div className="mv-bars" role="img" aria-label={L("分时请求数")}>
          {bars.map((n,i) => <i key={i} title={date(view.start + step * i) + " – " + date(view.start + step * (i+1)) + " · " + L("%@ 次请求", grouped(n))}
            style={{ height: n ? (10 + 90 * n / max) + "%" : "2px", opacity: n ? .55 + .45*n/max : .18 }} />)}
        </div>
        <span title={L("已归属 %@ 次",grouped(assigned))}>{L("%@ 次请求",grouped(count))}</span>
      </div>
    </div>
  </div>;
}

function Warnings({ warnings }: {warnings: string[]}) {
  if (!warnings.length) return null;
  const messages = new Set(warnings.map(x => {
    if (x === "reports_partial") return L("诊断日志仅读取了部分记录。");
    if (x === "reports_unavailable") return L("暂时无法读取 Codex 诊断日志。");
    if (x.endsWith("_truncated")) return L("记录较多，已保留最近的请求。");
    if (x.startsWith("accounts")) return L("部分账号归属暂时无法核实。");
    if (x.startsWith("codex")) return L("Codex 本机记录读取不完整。");
    return L("Antigravity 本机记录读取不完整。");
  }));
  return <p className="mv-warning" role="status"><CircleAlert size={15}/>{[...messages].join(" ")}</p>;
}

function Pages<T>({ items, size, render, className, header, empty }: {
  items: readonly T[]; size: number; render: (item: T, i: number) => ReactNode;
  className: string; header: ReactNode; empty: string;
}) {
  const [index, select] = useState(0);
  const pages = Math.ceil(items.length / size);
  const page = Math.max(0, Math.min(pages-1, index));
  if (!items.length) return <div className="mv-empty">{empty}</div>;
  return <>
    <div className={"mv-table-wrap " + className}>
      <table><thead><tr>{header}</tr></thead>
        <tbody>{items.slice(page*size, (page+1)*size).map(render)}</tbody>
      </table>
    </div>
    {pages > 1 && <div className="mv-pager">
      <span>{grouped(page*size+1)}–{grouped(Math.min(items.length,(page+1)*size))} / {grouped(items.length)}</span>
      <button disabled={!page} onClick={() => select(0)}>{L("首页")}</button>
      <button aria-label={L("上一页")} disabled={!page} onClick={() => select(page-1)}><ChevronLeft size={15}/></button>
      <label><input type="number" min={1} max={pages} key={page} defaultValue={page+1} aria-label={L("页码")}
        onKeyDown={e => { if (e.key === "Enter") e.currentTarget.blur(); }}
        onBlur={e => {
          const n = Number(e.currentTarget.value);
          if (Number.isInteger(n) && n >= 1 && n <= pages) select(n-1);
          else e.currentTarget.value = String(page+1);
        }}/> / {pages}</label>
      <button aria-label={L("下一页")} disabled={page+1 >= pages} onClick={() => select(page+1)}><ChevronRight size={15}/></button>
      <button disabled={page+1 >= pages} onClick={() => select(pages-1)}>{L("末页")}</button>
    </div>}
  </>;
}

function Identity({ g, view }: {g: Evidence; view: VersionView}) {
  return <div className="mv-identity"><PlatformMark platform={g.platform}/><div>
    <span>{who(g, view)}</span><small>{platformName(g.platform)}</small>
  </div></div>;
}

function Reading({ g }: {g: Evidence}) {
  return <div className="mv-reading">{g.observed ? code(g.observed)
    : <span className="mv-muted">{L("未记录")}</span>}
    {g.observed && <small>{badge(g)}</small>}
  </div>;
}
const labels = () => <><th>{L("请求 / 显示名称")}</th><th>{L("服务端 / 内部标识")}</th></>;
function Compare({ view, open, resetKey }: {view: VersionView; open: (row: Comparison) => void; resetKey: string}) {
  const [isolate, setIsolate] = useState(false);
  const differences = useMemo(() => crossAccountDifferences(view.compare), [view.compare]);
  const comparing = isolate && differences.names > 0;
  const rows = comparing ? differences.matches : view.compare;
  const count = comparing ? rows.reduce((n, r) => n + r.count, 0) : view.rows.length;
  return <section className="mv-panel">
    <div className="mv-section-title"><h2>{L("账号对比")}</h2><span>{L("%@ 次请求",grouped(count))}</span>
      {differences.names > 0 && <button className="mv-diff" aria-pressed={comparing} onClick={() => setIsolate(!isolate)}
        title={L("只看同一模型名称下，标识不同的账号")}>
        <GitCompareArrows size={14}/>{L("跨账号差异")} · {differences.names}{comparing && <X size={13}/>}
      </button>}
      {!comparing && view.unassigned > 0 && <small>{L("%@ 次未归属",grouped(view.unassigned))}</small>}</div>
    {comparing && <p className="mv-info">{L("相同名称下，不同账号记录到的标识有差异。请结合样本数和出现时间核对，不能据此确认灰度分组。")}</p>}
    <Pages key={resetKey+comparing} items={rows} size={6} className="mv-comparison"
      empty={L("这个范围没有可对比的请求。")}
      header={<><th>{L("账号")}</th>{labels()}<th>{L("请求数")}</th><th>{L("区间首次")}</th><th>{L("最近出现")}</th><th/></>}
      render={g => <tr key={g.key} onClick={() => open(g)}>
        <td><Identity g={g} view={view}/></td>
        <td data-label={L("请求 / 显示名称")}>{code(g.requested)}{g.platform === "codex" && g.requested && !g.direct &&
          <small className="mv-source">{L("会话记录")}</small>}{g.variants > 1 ? <small className="mv-variant"
          title={L("近 30 天，同一账号和显示名称出现过多个标识。")}>{L("同名多标识")}</small> :
          !comparing && differences.keys.has(g.key) && <small className="mv-variant">{L("跨账号差异")}</small>}</td>
        <td data-label={L("服务端 / 内部标识")}><Reading g={g}/></td>
        <td data-label={L("请求数")} className="mv-count" title={g.platform === "codex" && g.requested ?
          L("请求模型 %@ 次，沿用会话记录 %@ 次",grouped(g.direct),grouped(g.count - g.direct)) : undefined}>{grouped(g.count)}</td>
        <td data-label={L("区间首次")}>{stamp(g.first)}</td><td data-label={L("最近出现")}>{stamp(g.last)}</td>
        <td><button title={L("查看请求明细")} aria-label={L("查看 %@ 的请求明细",who(g,view) + " · " + (g.observed || g.requested || badge(g)))}
          onClick={e => {e.stopPropagation(); open(g);}}><ChevronRight size={16}/></button></td>
      </tr>}/>
  </section>;
}

function jumpToDetails() {
  requestAnimationFrame(() => {
    const section = document.getElementById("mv-details");
    section?.focus({ preventScroll: true });
    section?.scrollIntoView({ block: "start" });
  });
}

function Results({ data, days, onShowAll }: {data: VersionSnapshot; days: WindowDays; onShowAll: () => void}) {
  const [platform, setPlatform] = usePanelState<Source>("versions.platform","all");
  const [selection, setSelection] = usePanelState("versions.account","");
  const [search, setSearch] = useState("");
  const [detail, setDetail] = useState<Detail>("requests");
  const [focused, setFocused] = useState<string>();
  const [watermark, mark] = usePref("ql-model-seen-at", 0);
  const display = useAccountDisplay();
  const query = useDeferredValue(search);
  const account = selection === "unassigned" || (!display.hidden.has(selection) &&
    data.accounts.some(a => a.id === selection && (platform === "all" || platform === a.platform))) ? selection : "";
  const filterKey = JSON.stringify([days, platform, account, query]);
  const view = useMemo(() => versionView(data, {days, platform, account, search: query}, display),
    [data,days,platform,account,query,display]);
  const allowReports = !account && platform !== "antigravity";
  const focus = view.compare.find(row => row.key === focused);
  const show = (d: Detail) => { setFocused(undefined); setDetail(d); };
  const reset = () => { setSearch(""); setPlatform("all"); setSelection(""); show("requests"); };
  const known = Number.isSafeInteger(watermark) && watermark > 0 && watermark <= data.now;
  const notices = useMemo(() => known ? unseenVersions(data, watermark, display.hidden) : [],
    [data, display, known, watermark]);
  useEffect(() => {
    // Store only an acknowledgement time. No IDs, addresses or model strings.
    if (!known && !data.warnings.some(k => k.startsWith("accounts"))) mark(data.now);
  }, [data, known, mark]);
  const active = providers.filter(p => view.activities.has(p));
  return <>
    <div className="mv-filters">
      <div className="mv-switch" role="group" aria-label={L("工具筛选")}>
        {(["all", ...providers] as Source[]).map(p => <button key={p} aria-pressed={platform === p}
          onClick={() => {setPlatform(p); setSelection(""); show("requests");}}>
          {p === "all" ? L("全部工具") : platformName(p)}
        </button>)}
      </div>
      <select aria-label={L("账号筛选")} value={account} onChange={e => {setSelection(e.target.value); show("requests");}}>
        <option value="">{L("全部账号")}</option>
        {view.accounts.map(a => <option value={a.id} key={a.id}>{platformName(a.platform)} · {ownerName(a)}</option>)}
        <option value="unassigned">{L("未归属")}</option>
      </select>
      <label className="mv-search"><Search size={15}/><input value={search} maxLength={120} onChange={e => {
        setSearch(e.target.value); setFocused(undefined);
      }} placeholder={L("搜索模型或标识")} aria-label={L("搜索模型或标识")} aria-keyshortcuts="Control+f"/>
        {search && <button onClick={() => setSearch("")} aria-label={L("清空搜索")}><X size={14}/></button>}</label>
      {(account || platform !== "all" || search) && <button className="mv-reset" onClick={reset}
        title={L("清除筛选")} aria-label={L("清除筛选")}><FilterX size={16}/></button>}
    </div>
    <Warnings warnings={data.warnings}/>
    {notices.length > 0 && <div className="mv-notice" role="status"><BellDot size={17}/>
      <span>{L("新记录了 %@ 个模型标识",grouped(notices.length))}</span>
      {code(notices[0].name)}
      {notices[0].standalone && <small>{L("服务端报告")} · {L("未归属")}</small>}
      <button onClick={() => { reset(); onShowAll(); setDetail(notices[0].standalone ? "reports" : "firsts"); jumpToDetails(); }}>{L("查看记录")}</button>
      <button onClick={() => mark(data.now)}><Check size={14}/>{L("全部已读")}</button>
    </div>}
    {!!active.length && <section className="mv-overview mv-panel" aria-label={L("最近一次请求")}>
      {active.map(p => <ActivityStrip key={p} platform={p} snapshot={data} view={view} activity={view.activities.get(p)!}/>)}
    </section>}
    {!active.length && <div className="mv-panel mv-no-data">
      <History size={23}/><b>{data.rows.length ? L("没有符合筛选条件的请求。") : L("还没有本机请求记录")}</b>
      {account || search || platform !== "all" ? <button onClick={reset}>{L("清除筛选")}</button> :
        <span>{L("使用 Codex 或 Antigravity 后刷新。仅支持本机保留的请求记录。")}</span>}
    </div>}
    {!!active.length && <Compare key={filterKey} view={view} resetKey={filterKey} open={row => {
      setFocused(row.key); setDetail("requests"); jumpToDetails();
    }}/>}
    {(!!active.length || allowReports) && <DetailPanel view={view} data={data} resetKey={filterKey} focus={focus}
      detail={detail === "reports" && !allowReports ? "requests" : detail} setDetail={show}
      allowReports={allowReports} clear={() => setFocused(undefined)}/>}
    <p className="mv-footnote">
      {L("仅展示可核实的本机记录。同名模型可能在后台更新，标识变化也不能单独证明灰度。")}
    </p>
  </>;
}

export default function ModelVersions() {
  const {data, busy, error, reload} = useVersions();
  const [days, setDays] = usePanelState<WindowDays>("versions.days",7);
  const [help, setHelp] = useState(false);
  return <div className="mv-page">
    <div className="ql-tools-title">
      <div className="mv-title"><h1>{L("模型版本")}</h1>
        <button aria-label={L("如何判断版本变化")} title={L("如何判断版本变化")} aria-expanded={help}
          onClick={() => setHelp(x => !x)}><CircleHelp size={16}/></button></div>
      <div className="ql-tools-actions">
        <span aria-live="polite">{data ? busy ? L("更新中…") : L("更新 %@",date(data.now,true).slice(6)) : ""}</span>
        <div className="mv-switch" role="group" aria-label={L("时间范围")}>
          {([1,7,30] as WindowDays[]).map(n => <button key={n} aria-pressed={days === n}
            onClick={() => setDays(n)}>{n === 1 ? L("24 小时") : n === 7 ? L("近 7 天") : L("近 30 天")}</button>)}
        </div>
        <button className="ql-tool-list" disabled={busy} onClick={reload}>
          <RefreshCw className={busy ? "mv-spin" : ""} size={14}/>{L("刷新")}
        </button>
      </div>
    </div>
    {help && <div className="mv-help mv-panel">
      <strong>{L("如何判断版本变化")}</strong>
      <p>{L("Codex 的请求模型是本次选用的模型。旧缓存仅保留会话名称。服务端没有提供版本号时，无法判断后台是否更新。")}</p>
      <p>{L("Antigravity 可对照显示名称和内部标识。即使出现 trial 或 control 后缀，也不能直接确定实验分组。")}</p>
      <p>{L("点击账号对比中的一行可查看逐次请求。无法核实归属的请求单独列出。首次出现按最近 30 天计算，更新时提醒新标识。")}</p>
    </div>}
    {error && <div className="mv-warning" role="alert"><CircleAlert size={16}/>
      {data ? L("更新失败，已保留上次记录。") : L("暂时无法读取本机模型记录。")}
      <button onClick={reload} disabled={busy}>{L("重试")}</button></div>}
    {!data && !error && <div className="mv-loading mv-panel" role="status">
      <span className="spinner"/>{L("正在核对本机请求和模型标识…")}
    </div>}
    {data && <Results data={data} days={days} onShowAll={() => setDays(30)}/>}
  </div>;
}

type Detail = "requests" | "firsts" | "changes" | "reports";
function DetailPanel({ detail, view, data, focus, setDetail, clear, resetKey, allowReports }: {
  detail: Detail; view: VersionView; data: VersionSnapshot; focus?: Comparison;
  setDetail: (d: Detail) => void; clear: () => void; resetKey: string; allowReports: boolean;
}) {
  const rows = useMemo(() => focus ? view.rows.filter(row => view.keys[row[1]] === focus.key) : view.rows, [view, focus]);
  const tabs: [Detail,string,number][] = [["requests",L("请求明细"),rows.length], ["firsts",L("首次出现"),view.firsts.length]];
  tabs.push(["changes",L("标识变化"),view.changes.length]);
  if (allowReports) tabs.push(["reports",L("服务端报告"),view.reports.length]);
  const empty = L("没有符合筛选条件的请求。");
  return <section className="mv-panel mv-details" id="mv-details" tabIndex={-1}>
    <div className="mv-section-title">
      <div className="mv-tabs">{tabs.map(([id, name, count]) => <button key={id} aria-pressed={detail === id}
        onClick={() => setDetail(id)}>{name}<span>{grouped(count)}</span></button>)}</div>
      {focus && <button className="mv-focus" onClick={clear}>{who(focus, view)} · {focus.observed || focus.requested || badge(focus)} <X size={13}/></button>}
    </div>
    {detail === "requests" && <Pages<RequestRow> key={"rows"+resetKey+focus?.key} items={rows} size={12}
      className="mv-requests" empty={empty}
      header={<><th>{L("请求时间")}</th><th>{L("账号")}</th>{labels()}<th>{L("记录来源")}</th><th>Token</th></>}
      render={([at, index, tokens],i) => {
        const g = data.groups[index];
        return <tr key={i}><td>{stamp(at,true)}</td><td><Identity g={g} view={view}/></td>
          <td data-label={L("请求 / 显示名称")}>{code(g.requested)}</td><td data-label={L("服务端 / 内部标识")}>{code(g.observed)}</td>
          <td><span className={"mv-tag mv-" + g.kind}>{badge(g)}</span></td>
          <td data-label="Token" className="mv-count" title={grouped(tokens)}>{human(tokens)}</td></tr>;
      }}/>}
    {detail === "firsts" && <>
      <p className="mv-info">{L("按账号列出近 30 天首次记录的标识。箭头表示同一账号、同一请求名称下，先后观察到不同标识。")}</p>
      <Pages<FirstSeen> key={"first"+resetKey} items={view.firsts} size={10} className="mv-firsts"
        empty={L("所选时间内没有可归属的新标识。")}
        header={<><th>{L("首次出现")}</th><th>{L("账号")}</th><th>{L("请求 / 显示名称")}</th><th>{L("标识记录")}</th><th>{L("请求数")}</th></>}
        render={g => <tr key={g.key}><td>{stamp(g.at,true)}</td><td><Identity g={g} view={view}/></td>
          <td data-label={L("请求 / 显示名称")}>{code(g.requested)}</td><td data-label={L("标识记录")}><div className="mv-change">
            {g.previous && <>{code(g.previous)}<ArrowRight size={14}/></>}
            {g.observed ? code(g.observed) : <span className="mv-muted">{badge(g)}</span>}
          </div></td><td data-label={L("请求数")}>{grouped(g.count)}</td></tr>}/>
    </>}
    {detail === "changes" && <>
      <p className="mv-info">{L("只比较同一账号、同一请求名称下的服务端或内部标识。无法确定先后顺序的记录不连线。")}</p>
      <Pages<ModelChange> key={"changes"+resetKey} items={view.changes} size={10} className="mv-transitions"
        empty={L("暂无可确认的标识变化。仅凭模型名称无法判断灰度。")}
        header={<><th>{L("记录时间")}</th><th>{L("账号")}</th><th>{L("请求 / 显示名称")}</th><th>{L("标识变化")}</th></>}
        render={(g,i) => <tr key={i}><td>{stamp(g.at,true)}</td><td><Identity g={g} view={view}/></td>
          <td data-label={L("请求 / 显示名称")}>{code(g.requested)}</td><td data-label={L("标识变化")}><div className="mv-change">{code(g.previous)}
            <ArrowRight size={14}/>{code(g.observed)}</div></td></tr>}/>
    </>}
    {detail === "reports" && <>
      <p className="mv-info">{L("这些 Codex 诊断只提供模型名称，无法精确对应账号或请求，已从请求数中排除。")}</p>
      <Pages<ServerReport> key={"server"+resetKey} items={view.reports} size={12} className="mv-reports"
        empty={L("没有匹配的服务端报告。仅凭会话记录无法判断后台版本。")}
        header={<><th>{L("记录时间")}</th><th>{L("请求模型")}</th><th>{L("服务端报告")}</th><th>{L("对比结果")}</th></>}
        render={(r,i) => <tr key={i}><td>{stamp(r.at,true)}</td><td data-label={L("请求模型")}>{code(r.requested)}</td><td data-label={L("服务端报告")}>{code(r.observed)}</td>
          <td>{r.requested.toLowerCase() === r.observed.toLowerCase() ? L("名称一致") : L("名称不同")}</td></tr>}/>
    </>}
  </section>;
}
