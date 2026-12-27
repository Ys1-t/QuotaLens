import { lazy, Suspense, useRef, useState } from "react";
import { AlertCircle, ArrowUpRight, ChevronDown, CircleHelp, CalendarPlus, Plus, RefreshCw } from "lucide-react";
import { grouped, human, reset } from "../lib/fmt";
import { L } from "../lib/i18n";
import { incompleteUsage, sameScan, sumModels, usageSeries, type Account, type Daily, type Model, type Period, type Platform, type Snapshot } from "../lib/accountUsage";
import { localDay } from "../lib/billingCalendar";
import { dailyAmount, money, platforms, subscriptionTotals, subtotal } from "../lib/subscription";
import SubscriptionCalendar, { type CalendarView, type EditorTarget } from "./SubscriptionCalendar";

import type { Metric } from "../lib/usageSlices";
import { usePanelState } from "../lib/panelMemory";
const UsageBreakdown = lazy(() => import("./UsageBreakdown"));
const dateText = (day: string) => day.includes("T") ? day.slice(11) + ":00" : day.slice(5).replace("-", "/");
const format = (row: Daily, metric: Metric) => metric === "cost" ? dailyAmount(row) :
  metric === "tokens" ? human(row.tokens) : grouped(row.requests);
const short = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

function ceiling(top: number) {
  const unit = 10 ** Math.floor(Math.log10(top || 1));
  return (Math.ceil((top || 1) / unit * 2) / 2) * unit;
}

function Plot({ snapshot, rows, metric, platform, selected, choose }: {
  snapshot: Snapshot; rows: Daily[]; metric: Metric; platform: Platform | "all"; selected?: string;
  choose: (day: string) => void;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const ymax = ceiling(Math.max(0, ...rows.map(row => row[metric])));
  const parts = (["codex","antigravity"] as const).filter(p => platform === "all" || p === platform)
    .map(p => ({ id: p, data: usageSeries(snapshot, p) }));
  const ticks = Math.max(1, Math.floor((rows.length - 1) / 5));
  const row = hover == null ? undefined : rows[hover];
  const scale = (n: number) => metric === "tokens" ? human(n) : (metric === "cost" ? "$" : "") + short.format(n);
  const str = (d: Daily, i: number) => [dateText(d.day), format(d, metric),
    ...parts.map(part => platforms[part.id] + " " + format(part.data[i], metric))].join(" · ");
  return <div className="ql-plot" role="group" aria-label={L("用量趋势")}>
    {[4,3,2,1,0].map(t => <div className="ql-gridline" key={t} style={{ bottom: t * 25 + "%" }}>
      <span>{scale(ymax * t / 4)}</span></div>)}
    <div className="ql-columns" onPointerLeave={() => setHover(null)} onBlur={() => setHover(null)}>
      {rows.map((d, i) => <button key={d.day} aria-label={str(d, i)} type="button"
        aria-pressed={selected === d.day} onClick={() => { setHover(null); choose(d.day); }}
        onPointerEnter={() => setHover(i)} onFocus={() => setHover(i)}
        onKeyDown={event => {
          if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            const sibling = event.key === "ArrowLeft" ? event.currentTarget.previousElementSibling : event.currentTarget.nextElementSibling;
            if (sibling instanceof HTMLButtonElement) sibling.focus();
          }
        }}>
        <span className="ql-stack" style={{ height: d[metric] / ymax * 100 + "%" }}>
          {parts.map(part => <i key={part.id} className={part.id} style={{ flexGrow: part.data[i][metric] }} />)}
        </span>
        {((i % ticks === 0 && i < rows.length - Math.ceil(ticks * .58)) || i === rows.length - 1) &&
          <small>{dateText(d.day)}</small>}
      </button>)}
      {hover != null && row && <div className="ql-hint" style={{ left: "clamp(0px, calc(" + (hover + .5) / rows.length * 100 + "% - 88px), 100% - 176px)" }}>
        <div>{dateText(row.day)} <b>{format(row, metric)}</b></div>
        {parts.map(part => <div key={part.id}><span><i className={part.id}/>{platforms[part.id]}</span>{format(part.data[hover], metric)}</div>)}
      </div>}
    </div>
    {rows.every(d => !d[metric]) && <div className="ql-no-series">{metric === "cost" && rows.some(r => r.unknown) ? L("缺少模型单价") : incompleteUsage(snapshot,platform).length ? L("本机记录未读全") : L("暂无用量")}</div>}
  </div>;
}

export default function AccountOverview({ snapshot, platform, accounts, visible = accounts, unassigned, showUnassigned, showMethod,
    showModels, edit, details, changePeriod, ranges, refresh, busy, add, adding }: {
  snapshot: Snapshot; platform: Platform | "all"; accounts: Account[]; visible?: Account[]; unassigned: Model[];
  showUnassigned: () => void; showMethod: () => void; showModels: () => void; edit: (target: EditorTarget) => void;
  details: (a: Account, key?: string) => void; changePeriod: (p: Period) => void; ranges: Record<Period,string>;
  refresh: () => void; busy: boolean;
  add: () => void; adding: boolean;
}) {
  const { period, now } = snapshot;
  const [metric, setMetric] = usePanelState<Metric>("overview.metric","cost");
  const [view, navigate] = usePanelState<CalendarView | null>("overview.calendar",null);
  const reveal = useRef(false);
  const calendar = view ?? { month: localDay(new Date(now * 1000)).slice(0, 7) };
  const rows = usageSeries(snapshot, platform);
  const missing = incompleteUsage(snapshot,platform);
  const matched = accounts.flatMap(a => a.models);
  const models = [...matched, ...unassigned];
  const totals = sumModels(models);
  const unavailable = missing.length > 0 && totals.requests === 0;
  const measure = (items: Model[]) => metric === "cost" ? subtotal(items) :
    metric === "tokens" ? human(sumModels(items).tokens) + " Tokens" : L("%@ 次请求", grouped(sumModels(items).requests));
  const canReview = platform !== "antigravity" && (snapshot.linksInvalid || !!snapshot.links?.length || !!snapshot.eligible?.length);
  const { fees, count, matchedCost, multiple, partial } = subscriptionTotals(accounts);
  const metrics = { cost: L("费用"), tokens: "Tokens", requests: L("请求数") };
  const inRange = calendar.day && rows.some(d => d.day.slice(0,10) === calendar.day);
  const picked = inRange ? (period === "today" && rows.some(d => d.day === calendar.hour) ? calendar.hour : calendar.day) : undefined;
  const pick = (next: CalendarView) => { reveal.current = !!next.day && !!next.fromChart; navigate(next); };
  const chooseDay = (stamp: string) => pick({ month: stamp.slice(0,7), fromChart:true,
    day: picked === stamp ? undefined : stamp.slice(0,10), hour: picked !== stamp && stamp.includes("T") ? stamp : undefined });
  const otherRange = !inRange && calendar.day && calendar.day <= localDay(new Date(now * 1000)) ?
    (["month","30d"] as const).find(key => {
      const cached = sameScan(snapshot,key);
      return cached && calendar.day! >= localDay(new Date(cached.since * 1000));
    }) : undefined;
  const multipleTitle = L("已登记账号的本月 API 估价 %@ ÷ 折合月费 %@", matchedCost, money(fees));
  return <div className="ql-overview">
    <section className="ql-finance ql-pane">
      <div className="ql-line">
        <div className="ql-hero">
          <h1>{ranges[period]} · {L("API 等价用量")}
            <button type="button" aria-label={L("估值方法与数据来源")} title={L("估值方法与数据来源")} onClick={showMethod}><CircleHelp size={15}/></button>
          </h1>
          <div><strong>{unavailable ? "—" : subtotal(models)}</strong><span>USD</span></div>
        </div>
        <div className="ql-hero-actions">
          <div className="ql-new-actions">
            {!!visible.length && <button className="ql-button" type="button" onClick={() => edit({})}>
              <CalendarPlus size={15}/>{L("登记订阅")}
            </button>}
            <button className="ql-button ql-intake" type="button" disabled={adding} aria-haspopup="dialog" onClick={add}>
              <Plus size={16}/>{L("添加账号")}
            </button>
          </div>
          <button type="button" onClick={refresh} aria-label={L("刷新本机数据")} title={L("刷新本机数据")} disabled={busy} className="ql-time">
            <RefreshCw size={12} className={busy ? "aq-spinning" : ""}/>{busy ? L("读取中") : L("读取于 %@", reset(now))}
          </button>
        </div>
      </div>
      {missing.length > 0 && <div className="ql-incomplete" role="status">
        <AlertCircle size={15}/><span>{L("%@ 本机记录读取不完整，以下仅统计已读到的用量。",missing.map(p => platforms[p]).join(" / "))}</span>
        <button type="button" onClick={showMethod}>{L("查看原因")}</button>
        <button type="button" disabled={busy} onClick={refresh}>{L("重读本机")}</button>
      </div>}
      <div className="ql-stats">
        <button type="button" onClick={() => edit({})} disabled={!visible.length} title={L("已登记 %@ 个账号", String(count))}>
          <span>{L("折合月费")}<ArrowUpRight size={13}/></span>
          {fees ? <strong>{money(fees)}</strong> : <strong className="ql-edit-fee">{L("填写月费")}</strong>}
        </button>
        <button type="button" onClick={() => period !== "month" ? changePeriod("month") : count ? showMethod() : edit({})}
          disabled={!visible.length} title={count && period === "month" ? multipleTitle : L("按本月已登记账号计算")}>
          <span>{L("回本倍数")}{multiple != null && period === "month" && <CircleHelp size={12}/>}</span>
          {period === "month" ? <strong className="ql-profit">{unavailable || multiple == null ? "—" : multiple.toFixed(2) + "×" + (partial || missing.length ? "*" : "")}</strong>
            : <strong className="ql-edit-fee">{L("查看本月")}</strong>}
        </button>
        <div title={unavailable ? undefined : grouped(totals.tokens)}><span>{L("总 Tokens")}</span><strong>{unavailable ? "—" : human(totals.tokens)}</strong></div>
        <div><span>{L("请求数")}</span><strong>{unavailable ? "—" : grouped(totals.requests)}</strong></div>
      </div>
      <div className="ql-graph-title">
        <h2>{L("用量趋势")}</h2>
        <div className="ql-switch">
          {(["cost","tokens","requests"] as const).map(key => <button key={key} type="button"
            onClick={() => setMetric(key)} aria-pressed={metric === key}>{metrics[key]}</button>)}
        </div>
        <label className="ql-range">
          <select value={period} aria-label={L("用量时段")} onChange={e => changePeriod(e.target.value as Period)}>
            {Object.entries(ranges).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select><ChevronDown size={13}/>
        </label>
      </div>
      <Plot snapshot={snapshot} rows={rows} metric={metric} platform={platform} selected={picked} choose={chooseDay}/>
      <div className="ql-legend">
        {(["codex","antigravity"] as const).filter(p => platform === "all" || platform === p)
          .map(p => <span key={p}><i className={p}/>{platforms[p]}</span>)}
        <div/>
        {unassigned.length > 0 ? <>
          {!!matched.length && <span className="ql-attributed">{L("已归属")} {measure(matched)}</span>}
          <button type="button" onClick={showUnassigned}>
            {L("未归属")} {measure(unassigned)}<ArrowUpRight size={13}/>
          </button>
        </> : canReview ? <button type="button" onClick={showUnassigned}>{L("查看补录")}<ArrowUpRight size={13}/></button> :
          !missing.length && totals.requests > 0 && <span className="ql-attributed ql-attributed-all">{L("本期请求均已归属")}</span>}
        <button type="button" onClick={showModels}>{L("模型费用")}<ArrowUpRight size={13}/></button>
      </div>
    </section>
    <SubscriptionCalendar accounts={visible} now={Math.max(now, Math.floor(Date.now()/1000))} rows={rows}
      snapshot={snapshot} platform={platform} view={calendar} navigate={pick} metric={metric} changeMetric={setMetric}
      incomplete={missing.length>0} edit={edit} details={details}
      showDay={picked ? () => {
        if (picked.includes("T")) { chooseDay(picked.slice(0,10)); return; }
        document.querySelector(".ql-overview .qb")?.scrollIntoView({block:"nearest"});
      } : undefined}
      extend={otherRange ? {label:ranges[otherRange], open:() => { reveal.current = true; changePeriod(otherRange); }} : undefined} />
    {picked && <Suspense fallback={null}><UsageBreakdown
      {...{snapshot,platform,visible,metric,showUnassigned,details,setMetric}} stamp={picked}
      fromChart={!!calendar.fromChart} reveal={reveal.current}
      stamps={rows.map(r => r.day)} choose={chooseDay} close={() => pick({month:calendar.month})}/>
    </Suspense>}
  </div>;
}
