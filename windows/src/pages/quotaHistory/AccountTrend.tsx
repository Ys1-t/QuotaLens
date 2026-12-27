import { useId, useMemo, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { L } from "../../lib/i18n";
import { percent } from "../../lib/subscription";
import type { Reading } from "../../lib/accountCurve";
import { sourceName } from "../../lib/quotaSources";
import { axisDate, hhmm, useElementWidth } from "./chartKit";
import { hourTicks, type QuotaChartSpan } from "./QuotaChart";
import { guides, pathThrough, segments, type Plotted } from "./trendGeometry";
import { ChartSpline, Undo2 } from "lucide-react";
import { dropPeriods } from "./consumption";
import { DropPeriods, rangeName } from "./DropPeriods";
import "./accountTrend.css";

type Props = { samples: Reading[]; start: number; end: number; span: QuotaChartSpan; label: string };

// Reserve space for the time distribution on shorter desktop windows. Change the
// plot geometry itself so labels, pointer targets and tooltips keep their size.
function onResize(notify: () => void) {
  window.addEventListener("resize", notify);
  return () => window.removeEventListener("resize", notify);
}
const plotBottom = () => Math.min(233, Math.max(152, window.innerHeight - 632));

function annotations(points: Plotted[], left: number, right: number) {
  const marks: { x: number; place: number; label: string; alert: boolean }[] = [];
  for (let i = 1; i < points.length; i++) {
    const p = points[i], old = points[i - 1];
    if (!p.breakBefore) continue;
    const alert = !!p.fluctuation;
    const label = alert ? L("读数波动") : p.remaining > old.remaining ? L("额度回升") : L("窗口变化");
    const place = Math.min(right - 39, Math.max(left + 39, p.x));
    if (place - (marks[marks.length - 1]?.place ?? -100) < 92) continue;
    marks.push({ x: p.x, place, label, alert });
  }
  return marks;
}

export default function AccountTrend({ samples, start: from, end: until, span, label }: Props) {
  const [ref, size] = useElementWidth<HTMLDivElement>();
  const [raw, setRaw] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const [zoom, setZoom] = useState<number>();
  const [hover, setHover] = useState<number>();
  const summary = useMemo(() => dropPeriods(samples, from, until), [samples, from, until]);
  const active = summary.bins.find(b => b.key === zoom && b.pairs > 0);
  const hovered = summary.bins.find(b => b.key === hover && b.pairs > 0);
  const start = active ? Math.min(active.start, active.baseline ?? active.start) : from;
  const end = active ? active.end : until;
  const hours = (end - start) / 3600;
  const stride = hours <= 1/6 ? 1/60 : hours <= .5 ? 1/12 : hours <= 1 ? .25 : hours <= 6 ? 1 : 4;
  const id = "trace" + useId().replace(/[^a-z0-9]/gi, "");
  const width = Math.max(200, size || 940), short = width < 580;
  const left = short ? 34 : 44, right = width - (short ? 13 : 74);
  const extent = useSyncExternalStore(onResize, plotBottom, () => 233);
  const top = 35, bottom = short ? Math.min(extent, 194) : extent;
  const x = (t: number) => left + (t - start) * (right - left) / Math.max(1, end - start);
  const y = (p: number) => bottom - p * (bottom - top) / 100;
  const inclusiveEnd = !active || active === summary.bins[summary.bins.length - 1];
  const points = samples.filter(p => p.timestamp >= start && (p.timestamp < end || (inclusiveEnd && p.timestamp === end)))
    .map(p => ({ ...p, x: x(p.timestamp), y: y(p.remaining) }));
  const trend = points.filter(p => !p.unconfirmedRise);
  const groups = segments(trend);
  const last = points[points.length - 1];
  const focus = points.find(p => p.timestamp === selected);
  const tally = new Map<string, number>();
  for (const p of points) tally.set(sourceName(p.source), (tally.get(sourceName(p.source)) ?? 0) + 1);
  const titles = annotations(trend, left, right);
  const times = hourTicks(start, end, active ? stride : span.axisStride);
  const tickStride = Math.max(1, Math.ceil(times.length * 60 / (right - left)));
  const tipWidth = short ? 157 : 183;
  function pointer(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const xx = (event.clientX - box.left) * width / box.width;
    const yy = event.clientY - box.top;
    const nearest = points.reduce<Plotted | null>((best, p) => {
      if (!best) return p;
      const dx = Math.abs(xx - p.x), distance = Math.abs(xx - best.x);
      if (dx <= 3 && distance <= 3 && Math.abs(yy - p.y) < Math.abs(yy - best.y)) return p;
      return dx < distance && !(distance <= 3 && Math.abs(yy - best.y) < Math.abs(yy - p.y)) ? p : best;
    }, null);
    setSelected(nearest?.timestamp ?? null);
  }
  function navigate(event: KeyboardEvent<SVGSVGElement>) {
    if (!last) return;
    let i = focus ? points.indexOf(focus) : points.length - 1;
    switch (event.key) {
      case "Home": i = 0; break;
      case "End": i = points.length - 1; break;
      case "ArrowLeft": i = Math.max(0, i - 1); break;
      case "ArrowRight": i = Math.min(points.length - 1, i + 1); break;
      default: return;
    }
    event.preventDefault();
    setSelected(points[i].timestamp);
  }
  if (!last) return null;
  const lastLabel = percent(last.remaining);
  const back = () => { setZoom(undefined); setHover(undefined); };
  const tip = focus ? Math.min(width - tipWidth, Math.max(0, focus.x + tipWidth + 16 < width ? focus.x + 14 : focus.x - tipWidth - 14)) : 0;
  return <section className="qt" onKeyDown={e => {
    if (e.key !== "Escape" || (!focus && !active && !hovered)) return;
    e.preventDefault();
    setSelected(null);
    back();
  }}>
    <div className="qt-top">
      <div className="qt-heading">
        <ChartSpline size={17} aria-hidden /><strong>{L("剩余额度变化")}</strong>
        {active ? <button type="button" className="qt-back" onClick={back}>
          <Undo2 size={13}/>{rangeName(active)} · {L("返回全图")}</button> : <span>{label}</span>}
      </div>
      {points.length > 1 && <div className="qt-switch" role="group" aria-label={L("曲线视图")}>
        <button onClick={() => setRaw(false)} aria-pressed={!raw}>{L("趋势")}</button>
        <button onClick={() => setRaw(true)} aria-pressed={raw}>{L("原始点")}</button>
      </div>}
    </div>
    <div ref={ref} className="qt-plot">
      <svg width="100%" height={bottom + 34} role="img" aria-label={L("剩余额度变化")} tabIndex={0}
        aria-describedby={id + "info"} onPointerMove={pointer} onPointerDown={pointer}
        onPointerLeave={() => setSelected(null)} onBlur={() => setSelected(null)}
        onFocus={e => { if (e.target.matches(":focus-visible")) setSelected(last.timestamp); }}
        onKeyDown={navigate}>
        <defs>
          <linearGradient id={id} x1={0} x2={0} y1={top} y2={bottom} gradientUnits="userSpaceOnUse">
            <stop offset="0" stopColor="var(--plot)" stopOpacity=".17"/>
            <stop offset=".75" stopColor="var(--plot)" stopOpacity=".06"/>
            <stop offset="1" stopColor="var(--plot)" stopOpacity=".012"/>
          </linearGradient>
        </defs>
        {active && start < active.start && <rect x={left} width={x(active.start)-left}
          y={top} height={bottom-top} fill="var(--dim)" opacity=".07" rx="3" data-prior-baseline=""/>}
        {hovered && !active && <rect x={x(hovered.start)} width={Math.max(1,x(hovered.end)-x(hovered.start))}
          y={top} height={bottom-top} fill="var(--plot)" opacity=".085" rx="3" data-range-highlight="" />}
        {[100,75,50,25,0].map(p => <g key={p}>
          <line x1={left} y1={y(p)} x2={right} y2={y(p)} stroke="var(--edge)"
            strokeOpacity={p ? .82 : 1} strokeDasharray={p ? "3 4" : undefined} />
          <text x={left - 9} y={y(p) + 4} textAnchor="end" fill="var(--dim)">{p}%</text>
        </g>)}
        {times.filter((_, i) => i % tickStride === 0).map(t => <text key={t} y={bottom + 23}
          fill="var(--dim)" x={Math.min(width - 20, x(t))} textAnchor="middle">{!active && span.axisShowsDate
            ? axisDate(t) : active && t === end && hhmm(t) === "00:00" ? "24:00" : hhmm(t)}</text>)}
        {titles.map(mark => <g key={mark.x} className={mark.alert ? "qt-warn" : "qt-up"}>
          <line x1={mark.x} x2={mark.x} y1={25} y2={bottom} stroke="currentColor" strokeOpacity=".4" strokeDasharray="3 5" />
          <rect x={mark.place - 40} y={1} width={80} height={21} rx={10.5} fill="currentColor" fillOpacity=".09" />
          <text x={mark.place} y={15.2} textAnchor="middle" fill="currentColor">{mark.label}</text>
        </g>)}
        {!raw && groups.map((group, i) => {
          const first = group[0], tail = group[group.length - 1];
          if (group.length < 2) return first === last ? null : <circle key={first.timestamp} cx={first.x} cy={first.y} r={3}
            fill="var(--paper)" stroke="var(--plot)" strokeWidth="1.6" />;
          const path = pathThrough(guides(group));
          return <g key={first.timestamp} opacity={i === groups.length - 1 ? 1 : .88}>
            <path d={path + "L" + tail.x + " " + bottom + "L" + first.x + " " + bottom + "Z"} fill={"url(#" + id + ")"}/>
            <path data-trend="segment" d={path} stroke="var(--plot)" strokeWidth={2.5} strokeLinecap="round" fill="none" />
            {i > 0 && <circle cx={first.x} cy={first.y} r={3.3} stroke="var(--plot)" fill="var(--paper)" strokeWidth="1.8" />}
          </g>;
        })}
        {points.map(p => (raw || p.fluctuation) && <circle key={p.timestamp} cx={p.x} cy={p.y} data-sample="true"
          r={p.fluctuation ? 3.2 : 2.65} fill={p.fluctuation ? "var(--paper)" : "var(--plot)"}
          stroke={p.fluctuation ? "var(--amber)" : "var(--paper)"} strokeWidth={p.fluctuation ? 1.6 : .65} />)}
        {!short && <g>
          <line x1={last.x} x2={right+8} y1={last.y} y2={last.y} stroke="var(--plot)" opacity=".5" strokeDasharray="3 4"/>
          <rect x={right+9} y={last.y-11} width={64} height={22} rx={6} fill="var(--blue-bg)" />
          <text y={last.y+4} x={right+41} textAnchor="middle" fill="var(--blue)" fontSize="12" fontWeight="650">{lastLabel}</text>
        </g>}
        <circle cx={last.x} cy={last.y} r={9} fill="var(--plot)" opacity=".15" />
        <circle cx={last.x} cy={last.y} r={4.8} fill="var(--plot)" stroke="var(--paper)" strokeWidth={2} />
        {focus && <g>
          <line x1={focus.x} x2={focus.x} y1={top} y2={bottom} stroke="var(--secondary)" strokeOpacity=".6" strokeDasharray="3 3" />
          <circle cx={focus.x} cy={focus.y} r={5} fill="var(--paper)" stroke="var(--plot)" strokeWidth={2.4} />
        </g>}
      </svg>
      {focus && <aside className="qt-tip" role="tooltip" style={{ left: tip, width: tipWidth, top: Math.max(6, Math.min(bottom-88, focus.y-36)) }}>
        <time>{axisDate(focus.timestamp)} · {hhmm(focus.timestamp) + ":" + String(new Date(focus.timestamp * 1000).getSeconds()).padStart(2,"0")}</time>
        <div><span>{label}</span><strong>{percent(focus.remaining)}</strong></div>
        <span>{sourceName(focus.source)}{focus.fluctuation ? " · " + L("读数波动") : ""}</span>
      </aside>}
    </div>
    <div className="qt-bottom" id={id + "info"}>
      <div>{[...tally].map(([name, n]) => <span key={name}>{name} <b>{n}</b></span>)}</div>
      <span>{L("采样点")} <b>{points.length}</b></span>
    </div>
    <span className="qt-assist" aria-live="polite">{focus && [axisDate(focus.timestamp),hhmm(focus.timestamp),
      percent(focus.remaining),sourceName(focus.source)].join(" ")}</span>
    {summary.bins.length > 0 && samples.filter(p => p.timestamp >= from && p.timestamp <= until).length > 1 &&
      <DropPeriods {...summary} active={active} hovered={hovered} width={width}
        preview={setHover} zoom={key => { setSelected(null); if (key == null) back(); else setZoom(key); }} />}
    {points.length === 1 && <div className="qt-note">{L("仅有一个采样点，下一次读数到达后可查看变化。")}</div>}
  </section>;
}
