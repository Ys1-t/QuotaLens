import { useState, type CSSProperties } from "react";
import { CalendarPlus2, ChevronDown, ChevronLeft, ChevronRight, CreditCard, EyeOff, RotateCw, X } from "lucide-react";
import { type Account, type Daily, type Platform, type Snapshot } from "../lib/accountUsage";
import { localDay, monthGrid, renewals, shiftMonth } from "../lib/billingCalendar";
import { accountName, accountPlan, dailyAmount, money, platforms } from "../lib/subscription";
import { currentLanguage, L } from "../lib/i18n";
import { windowName } from "../lib/quotaSources";
import { byUsage, usageAt, type Metric } from "../lib/usageSlices";
import { calendarDays, calendarLabel, dayNumber, type CalendarDay } from "../lib/calendarUsage";
import { grouped, human, reset } from "../lib/fmt";
import PlatformMark from "../ui/PlatformMark";

export type EditorTarget = { id?: string; day?: string };
export type CalendarView = { month: string; day?: string; hour?: string; fromChart?: boolean };

type Event = { account: Account; day: string; amount: number | null; resetAt?: number; pool?: string; label?: string };
const eventOrder = (a: Event, b: Event) => a.day.localeCompare(b.day) || (a.resetAt ?? 0) - (b.resetAt ?? 0);

function schedule(accounts: Account[], now: number, from: string, to: string) {
  const events: Event[] = [];
  const index = new Map(accounts.map(account => [account.id, account]));
  for (const bill of renewals(accounts.map(accountPlan), from, to)) {
    const account = index.get(bill.id);
    if (account) events.push({ ...bill, account });
  }
  for (const account of accounts) {
    for (const { resetAt, expired, validUntil, observedAt, label, key } of account.windows) {
      if (!resetAt || !Number.isFinite(resetAt) || resetAt <= now || expired ||
          (validUntil != null && (!Number.isFinite(validUntil) || validUntil <= now)) ||
          (observedAt != null && (!Number.isFinite(observedAt) || observedAt <= 0 || observedAt > now))) continue;
      const day = localDay(new Date(resetAt * 1000));
      if (day >= from && day <= to) events.push({ day, account, amount: null, resetAt, label: label && key !== label ? L(label) : windowName(key), pool: key });
    }
  }
  return events.sort(eventOrder);
}

const dayLabel = (day: string) => day.slice(5).replace("-", "/");
function eventTitle(event: Event) {
  return [accountName(event.account), event.resetAt
    ? event.label + " · " + L("重置 %@", reset(event.resetAt))
    : L("续费") + " · " + dayLabel(event.day) + " · " + money(event.amount)].join(" · ");
}

function EventAccount({ event }: { event: Event }) {
  const { account, pool, label } = event;
  const platform = account.platform;
  const branded = platform === "codex" || platform === "antigravity";
  const subtitle = [branded && platforms[platform], pool && label ? label : account.plan].filter(Boolean).join(" · ");
  return <>
    {branded ? <PlatformMark platform={platform}/> :
      <span className="cal-event-icon" aria-hidden="true">{pool ? <RotateCw size={15}/> : <CreditCard size={15}/>}</span>}
    <span><strong>{accountName(account)}</strong><small>{subtitle}</small></span>
  </>;
}

function Reading({ value, metric, accounts, platform, show }: {
  value: CalendarDay; metric: Metric; accounts: Account[]; platform: Platform | "all"; show?: () => void;
}) {
  const { day, source, requests, cost, tokens, unknown, partial } = value;
  const rows = source && requests ? usageAt(source, platform, accounts, day).accounts.sort(byUsage(metric)) : [];
  const first = rows[0];
  const name = first?.hidden ? L("已隐藏账号") : first?.account && !first.account.pendingLogin
    ? accountName(first.account) : L("未归属");
  const model = first?.parts?.slice().sort(byUsage(metric))[0]?.model;
  const caption = first?.platform && !first.hidden ? [platforms[first.platform], model].filter(Boolean).join(" · ") : "";
  const unit = (d: Daily) => metric === "cost" ? dailyAmount(d) : metric === "tokens"
    ? human(d.tokens) + " Tokens" : L("%@ 次请求", grouped(d.requests));
  const known = !partial || !!requests;
  const note = [partial && L("本机记录未读全"), unknown > 0 && L("缺少模型单价")].filter(Boolean).join(" · ");
  return <>
    {known && <div className="cal-data">
      <div title={grouped(tokens) + " Tokens"}><span>{L("Token 用量")}</span><strong>{human(tokens)}</strong></div>
      <div><span>{L("请求数")}</span><strong>{grouped(requests)}</strong></div>
      <div title={unknown >= requests && requests ? undefined : money(cost)}><span>{L("API 估价")}</span><strong>{dailyAmount(value)}</strong></div>
    </div>}
    {note && <small className="cal-note">{note}</small>}
    {first && <div className="cal-lead" title={[name, caption, unit(first)].filter(Boolean).join(" · ")}>
      {first.platform && !first.hidden ? <PlatformMark platform={first.platform}/> : <span className="cal-event-icon"><EyeOff size={15}/></span>}
      <span><strong>{name}</strong>{caption && <small>{caption}</small>}</span>
      <span><strong>{unit(first)}</strong>{show && <button type="button" onClick={show}>{L("查看明细")}<ChevronRight size={12}/></button>}</span>
    </div>}
  </>;
}

export default function SubscriptionCalendar({ accounts, now, rows, view, navigate, edit, details, incomplete,
  metric = "tokens", changeMetric, extend, snapshot, platform = "all", showDay }: {
  incomplete?: boolean; metric?: Metric; extend?: {label:string; open:()=>void};
  snapshot?: Snapshot; platform?: Platform | "all"; changeMetric?: (metric: Metric) => void; showDay?: () => void;
  accounts: Account[]; now: number; rows: Daily[]; view: CalendarView; navigate: (next: CalendarView) => void;
  edit: (target: EditorTarget) => void; details: (account: Account, key?: string) => void;
}) {
  const today = localDay(new Date(now * 1000));
  const current = today.slice(0, 7);
  const { month, day: selected } = view;
  const grid = monthGrid(month);
  const title = new Intl.DateTimeFormat(currentLanguage(), { year: "numeric", month: "long", timeZone: "UTC" })
    .format(new Date(month + "-01T00:00:00Z"));
  const weekday = new Intl.DateTimeFormat(currentLanguage(), { weekday: "narrow", timeZone: "UTC" });
  const events = schedule(accounts, now, grid[0].day, grid[grid.length - 1].day);
  const [kind, selectKind] = useState<"bill" | "reset">();
  const upcoming = selected ? events.filter(event => event.day === selected) : month === current
    ? schedule(accounts, now, today, localDay(new Date((now + 365 * 86400) * 1000)))
    : events.filter(event => event.day.startsWith(month));
  // Keep only the next renewal per account in the upcoming list.
  const seen = new Set<string>();
  const bills = upcoming.filter(e => {
    if (e.pool || seen.has(e.account.id)) return false;
    seen.add(e.account.id);
    return true;
  });
  const resets = upcoming.filter(e => e.pool);
  const showBills = kind ? kind === "bill" : bills.length > 0 || !resets.length;
  const list = selected ? upcoming : showBills ? bills : resets;
  const due = bills.filter(e => e.day.startsWith(month));
  const values = calendarDays(rows,snapshot,platform,incomplete);
  const chosen = selected ? values.get(selected) : undefined;
  const active = Array.from(values.values()).filter(row => row.day.startsWith(month) && row.day <= today && row.requests);
  const high = active.filter(d => dayNumber(d,metric) != null).sort((a,b) => b[metric]-a[metric])[0];
  const peak = high?.[metric] ?? 0;
  const intensity = metric === "tokens" ? L("Token 用量") : metric === "requests" ? L("请求数") : L("API 估价");
  const open = (day: string) => navigate({ month: day.slice(0, 7), day: selected === day && !view.hour ? undefined : day });
  const jump = (by: number) => {
    const next = by ? shiftMonth(month, by) : current;
    selectKind(undefined);
    if (next && next >= "1900-01" && next < "9999-01") navigate({ month: next });
  };
  return <aside className="ql-calendar ql-pane" aria-label={L("订阅日历")}>
    <header><h2>{title}</h2><div>
      {changeMetric && <label className="cal-metric" title={L("颜色越深，%@越高",intensity)}>
        <select aria-label={L("日历指标")} value={metric} onChange={e=>changeMetric(e.target.value as Metric)}>
          <option value="cost">{L("费用")}</option><option value="tokens">Tokens</option><option value="requests">{L("请求数")}</option>
        </select><ChevronDown size={12}/>
      </label>}
      {(month !== current || selected) && <button className="cal-today" type="button" onClick={() => jump(0)}>{L("今天")}</button>}
      <button type="button" aria-label={L("上个月")} onClick={() => jump(-1)}><ChevronLeft size={17}/></button>
      <button type="button" aria-label={L("下个月")} onClick={() => jump(1)}><ChevronRight size={17}/></button>
    </div></header>
    <div className="cal-grid">
      {Array.from({ length: 7 }, (_, i) => <span key={i}>{weekday.format(Date.UTC(2024, 0, i + 1))}</span>)}
      {grid.map(({ day, inMonth }) => {
        const scheduled = events.filter(ev => ev.day === day);
        const usage = day <= today ? values.get(day) : undefined;
        const value = usage && inMonth ? dayNumber(usage,metric) : null;
        const label = usage && inMonth ? calendarLabel(usage,metric) : "";
        const info = usage ? [
          ...(usage.requests || !usage.partial ? [dailyAmount(usage),grouped(usage.tokens)+" Tokens",L("%@ 次请求",grouped(usage.requests))] : []),
          usage.partial && L("本机记录未读全"), usage.unknown > 0 && L("缺少模型单价")
        ] : day <= today ? [L("超出用量记录范围")] : [];
        const text = [day,...info,...scheduled.map(eventTitle)].filter(Boolean).join("\n");
        return <button key={day} type="button" title={text} aria-label={text} data-day={day}
          style={value && peak ? {"--heat": (3 + 43 * Math.pow(value/peak,.8)).toFixed(1) + "%"} as CSSProperties : undefined}
          className={inMonth ? day > today ? "cal-future" : "" : "cal-out"} aria-current={day === today ? "date" : undefined}
          aria-pressed={selected === day} onClick={() => open(day)}>
          <span>{Number(day.slice(8))}</span>
          {label && <small data-long={label.length > 5}>{label}</small>}
          <span className="cal-signs" aria-hidden="true">{scheduled.some(e => !e.pool) && <i className="pay"/>}
            {scheduled.some(e => e.pool) && <i className="refill"/>}</span>
        </button>;
      })}
    </div>
    <div className="cal-body">
    {!selected && !!active.length && <div className="cal-recap">
      <span>{L("活跃 %@ 天",active.length)}</span>
      {high && peak > 0 && <button type="button" onClick={() => open(high.day)} title={L("查看明细")}>
        {L("峰值")} {dayLabel(high.day)}<strong>{calendarLabel(high,metric)}</strong><ChevronRight size={13}/></button>}
    </div>}
    <div className="cal-legend">
      <strong>{selected ? dayLabel(selected) + (view.hour ? " · " + L("全天") : "") : month === current ? L("即将到来") : L("本月日程")}</strong>
      {selected ? <div className="cal-pick">
        <button type="button" disabled={!accounts.length} title={L("登记续费")} onClick={() => edit({ day: selected })}>
          <CalendarPlus2 size={15}/>{L("登记续费")}</button>
        <button aria-label={L("取消选择")} onClick={() => navigate({ month })}><X size={15}/></button>
      </div> : <div className="cal-kinds">
        <button aria-pressed={showBills} onClick={() => selectKind("bill")}><i className="pay"/>{L("续费")} {bills.length}</button>
        <button aria-pressed={!showBills} onClick={() => selectKind("reset")}><i className="refill"/>{L("额度重置")} {resets.length}</button>
      </div>}
    </div>
    {!selected && showBills && month >= current && due.some(e => e.amount != null) && <div className="cal-due">
      {L("本月待付 %@", money(due.reduce((n,e) => n + (e.amount ?? 0), 0)) + (due.some(e => e.amount == null) ? "*" : ""))}
    </div>}
    {chosen && selected && selected <= today && <Reading value={chosen} metric={metric} accounts={accounts}
      platform={platform} show={showDay ?? extend?.open}/>}
    {selected && selected <= today && !chosen && (extend
      ? <button type="button" className="cal-more" onClick={extend.open}>
          {L("切换到「%@」查看当天用量",extend.label)}<ChevronRight size={14}/></button>
      : <span className="cal-note">{L("超出用量记录范围")}</span>)}
    <div className="cal-events" key={[month, selected, showBills].join("-")} aria-live="polite">
      {list.map(ev => <button key={[ev.day, ev.account.id, ev.pool].join("/")} type="button"
        title={eventTitle(ev)} className={ev.pool ? "cal-reset" : "cal-bill"}
        onClick={() => ev.pool ? details(ev.account, ev.pool) : edit({ id: ev.account.id })}>
        <EventAccount event={ev}/>
        <span><strong>{ev.pool ? L("重置") : ev.amount == null ? L("续费") : money(ev.amount)}</strong>
          <small>{ev.resetAt ? reset(ev.resetAt).replace("-", "/") : dayLabel(ev.day) + " · " + L("续费")}</small></span>
      </button>)}
      {!list.length && <div className="cal-empty"><span>{selected ? L("当日没有续费或重置") : L("暂无日程")}</span>
        {!selected && !!accounts.length && <button onClick={() => edit({ day: selected })}><CalendarPlus2 size={15}/>{L("登记续费")}</button>}</div>}
    </div>
    </div>
  </aside>;
}
