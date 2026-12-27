// 活跃热力（DashboardView 的 heatmapSection）：周 = 最近 7 天竖条，月 = 35 天、年 = 371 天的
// 周一起始方格；点格子展开当天各工具的明细卡（HeatDetailCard）。
import { CircleX } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import * as Fmt from "../../lib/fmt";
import { currentLanguage, L } from "../../lib/i18n";
import { fill, fs, rgba, T, Theme } from "../../ui/theme";
import { SectionTitle } from "./Sections";
import type { DailyCost } from "./types";
import "./heatmap.css";

import { toolLabels } from "./toolLabels";

const n = (value: number | null | undefined) => value ?? 0;
const pad = (value: number) => String(value).padStart(2, "0");
const ymd = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const addDays = (d: Date, days: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + days);

/** 色阶随主题更新，SVG 与图例共用同一组颜色。 */
const HEAT_COLORS = [
  "color-mix(in srgb, var(--ink) 7.5%, transparent)",
  "color-mix(in srgb, var(--positive) 24%, transparent)",
  "color-mix(in srgb, var(--positive) 47%, transparent)",
  "color-mix(in srgb, var(--positive) 72%, transparent)",
  "var(--positive)",
];

function heatColor(activity: number, max: number): string {
  if (activity <= 0 || max <= 0) return HEAT_COLORS[0];
  const ratio = Math.min(activity / max, 1);
  if (ratio < 0.15) return HEAT_COLORS[1];
  if (ratio < 0.35) return HEAT_COLORS[2];
  if (ratio < 0.6) return HEAT_COLORS[3];
  return HEAT_COLORS[4];
}

function toolColor(id: string) {
  if (id === "codex_reserve") return rgba(Theme.codex);
  return Object.prototype.hasOwnProperty.call(Theme,id) ? rgba(Theme[id as keyof typeof Theme]) : T.secondary;
}

function costText(usd: number | null, cny?: number | null) {
  return (usd && usd > 0) || (cny && cny > 0) ? Fmt.nativeMoney(usd ?? 0,cny) : "—";
}

/** Only list tools whose local counts explain this day's total. Avoid deriving
 * the split from live counters when the ledger retained a more complete day. */
export function dayTools(day: DailyCost) {
  const entries = Object.entries(day.by_tool ?? {});
  if (!entries.length || entries.some(([id,pair]) => !/^[a-z][a-z0-9_]{0,32}$/.test(id) ||
    !Array.isArray(pair) || pair.length !== 2 || !Number.isSafeInteger(pair[0]) || pair[0] <= 0 ||
    !(pair[1] === null || (Number.isFinite(pair[1]) && pair[1] >= 0))) ||
    entries.reduce((sum,[,[count]]) => sum+count,0) !== tokens(day)) return [];
  return entries.map(([id,[count,usd]]) => ({
    id, count, name:id === "codex_reserve" ? "Luna Reserve" : id === "gemini" ? "Gemini / Antigravity" : toolLabels.get(id) ?? id,
    amount:id === "codebuddy" && n(day.cb_credits) > 0 ? Fmt.credits(n(day.cb_credits))+" Credits" : costText(usd, day.cny_by_tool?.[id])
  })).sort((a,b) => b.count - a.count);
}

export function HeatDetailCard({ day, onClose }: { day: DailyCost; onClose: () => void }) {
  const tools = dayTools(day);
  const value = tokens(day);
  return <div className="dh-detail">
    <div>
      <strong>{day.date}</strong>
      {value != null && <b title={Fmt.grouped(value)+" Tokens"}>{Fmt.human(value)} Tokens</b>}
      <span>{L("API 估价")} {costText(day.total,day.cost_cny)}</span>
      <button type="button" className="plain" aria-label={L("关闭")} onClick={onClose}><CircleX size={16}/></button>
    </div>
    {!!tools.length && <ul>{tools.map(tool => <li key={tool.id}>
      <i style={{background:toolColor(tool.id)}}/><span>{tool.name}</span>
      <strong title={Fmt.grouped(tool.count)+" Tokens"}>{Fmt.human(tool.count)}</strong>
      <span>{tool.amount}</span>
    </li>)}</ul>}
  </div>;
}

/** 0 = 周（最近 7 天），1 = 月，2 = 年。 */
type HeatRange = 0 | 1 | 2;

function MiniSegmented({ value, onChange }: { value: HeatRange; onChange: (value: HeatRange) => void }) {
  const options: [HeatRange, string][] = [
    [0, L("周")],
    [1, L("月")],
    [2, L("年")],
  ];
  return (
    <div className="segmented" style={{ width: 120, padding: 2, borderRadius: 7, background: fill(0.06), flex: "none" }}>
      {options.map(([key, label]) => (
        <button
          key={key}
          type="button"
          aria-pressed={key === value}
          className={`segment${key === value ? " on" : ""}`}
          style={{ fontSize: fs(12), padding: "4px 0", borderRadius: 6 }}
          onClick={() => onChange(key)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

// The period is a rolling count of local calendar days. Keep all seven
// weekday rows aligned, without drawing padding as observed zeroes.
const daysInRange = [7, 35, 371] as const;
const localNoon = (date: string) => new Date(date + "T12:00:00");
const mondayIndex = (date: Date) => (date.getDay() + 6) % 7;
function tokens(day?: DailyCost) {
  return day?.tokens != null && Number.isFinite(day.tokens) && day.tokens >= 0 ? day.tokens : undefined;
}

export function heatPeriod(daily: DailyCost[], range: HeatRange, end: string) {
  const days = daysInRange[range];
  const start = addDays(localNoon(end), 1 - days);
  const first = ymd(start);
  const records = new Map<string, DailyCost>();
  for (const day of daily) {
    if (day.date >= first && day.date <= end) records.set(day.date, day);
  }
  let peak = 0, total = 0, active = 0;
  const dates = Array.from({ length: days }, (_, index) => {
    const date = ymd(addDays(start, index));
    const value = tokens(records.get(date));
    if (value != null && value > 0) {
      active++;
      total += value;
      peak = Math.max(peak, value);
    }
    return date;
  });
  return { first, end, dates, records, peak, active, total, offset: mondayIndex(start) };
}
type HeatPeriod = ReturnType<typeof heatPeriod>;

type Selection = {
  period: HeatPeriod;
  selected: string | null;
  onSelect: (date: string) => void;
};

function WeekStrip({ period, selected, onSelect }: Selection) {
  const labels = Fmt.weekdayLabels();
  return <div className="dh-week">
    {period.dates.map((date, index) => {
      const day = period.records.get(date);
      const value = tokens(day);
      const fill = heatColor(value ?? 0, period.peak);
      return <button key={date} type="button" aria-pressed={selected === date} onClick={() => onSelect(date)}>
        <span>{labels[(period.offset + index) % 7]}</span>
        <span>{date.slice(-5)}</span>
        <span className="dh-track"><i style={{ width: period.peak ? ((value ?? 0) / period.peak * 100) + "%" : 0, background: fill }}/></span>
        <strong>{value == null ? "—" : Fmt.human(value) + " Tokens"}</strong>
        <span>{day && (day.total > 0 || n(day.cost_cny) > 0) ? Fmt.nativeMoney(day.total, day.cost_cny) : ""}</span>
      </button>;
    })}
  </div>;
}

export function heatLayout(period: HeatPeriod) {
  const monthly = period.dates.length === 35;
  const size = monthly ? 24 : 12;
  const gap = monthly ? 4 : 2;
  const radius = monthly ? 4 : 2.5;
  const stride = size + gap;
  const columns = Math.ceil((period.dates.length + period.offset) / 7);
  const paths = new Map<string, string>();
  const edge = size - radius * 2;
  const arc = `a${radius},${radius} 0 0 1 `;
  const tile = `h${edge}${arc}${radius},${radius}v${edge}${arc}-${radius},${radius}h-${edge}${arc}-${radius},-${radius}v-${edge}${arc}${radius},-${radius}z`;
  // At most five paths, even for a full year. Hit testing uses this same geometry.
  for (const [index, date] of period.dates.entries()) {
    const i = index + period.offset;
    const color = heatColor(tokens(period.records.get(date)) ?? 0, period.peak);
    const x = Math.floor(i / 7) * stride + radius, y = i % 7 * stride;
    paths.set(color, (paths.get(color) ?? "") + `M${x},${y}${tile}`);
  }
  return { period, monthly, size, radius, stride, paths, width: columns * stride - gap, height: 7 * stride - gap };
}
type Layout = ReturnType<typeof heatLayout>;

export function heatHitTest(grid: Layout, rect: Pick<DOMRect,"left"|"top"|"width"|"height">, clientX: number, clientY: number) {
  if (rect.width <= 0 || rect.height <= 0) return;
  const { width, height, stride, size, radius, period } = grid;
  const x = (clientX - rect.left) * width / rect.width;
  const y = (clientY - rect.top) * height / rect.height;
  if (x < 0 || y < 0 || x >= width || y >= height) return;
  const u = x % stride, v = y % stride;
  if (u >= size || v >= size) return;
  const dx = Math.max(radius - u, u + radius - size, 0);
  const dy = Math.max(radius - v, v + radius - size, 0);
  if (dx * dx + dy * dy > radius * radius) return;
  return period.dates[Math.floor(x / stride) * 7 + Math.floor(y / stride) - period.offset];
}

function monthLabels(grid: Layout, language: string) {
  const formatter = new Intl.DateTimeFormat(language, { month: "short" });
  return <div className="dh-months" aria-hidden>
    {grid.period.dates.map((date, index) => {
      if (!date.endsWith("-01") && (index > 0 || Number(date.slice(-2)) > 8)) return null;
      const x = Math.floor((index + grid.period.offset) / 7) * grid.stride;
      const position = grid.width - x < grid.stride * 3 ? {right: 0} : {left: (100 * x / grid.width) + "%"};
      return <span key={date} style={position}>{formatter.format(localNoon(date))}</span>;
    })}
  </div>;
}

/** Aligned with the Monday–Sunday rows of the rolling five-week view. */
function WeekdayTotals({ period }: { period: HeatPeriod }) {
  const rows = Array.from({length:7}, () => ({sum:0, count:0, active:0}));
  period.dates.forEach((date,i) => {
    const value = tokens(period.records.get(date));
    if (value == null) return;
    const row = rows[(period.offset+i)%7];
    row.count++;
    row.sum += value;
    if (value) row.active++;
  });
  const max = Math.max(1,...rows.map(r=>r.sum));
  return <>
    <div className="dh-byday-title">{L("按星期汇总")}</div>
    <div className="dh-byday">
      {rows.map(({sum,count,active},i) => <div key={i}>
        <div className="dh-track"><i style={{width:sum/max*100+"%"}}/></div>
        <span>{count ? L("活跃 %@ 天",active) : "—"}</span>
        <strong title={count ? Fmt.grouped(sum)+" Tokens" : undefined}>{count ? Fmt.human(sum)+" Tokens" : "—"}</strong>
      </div>)}
    </div>
  </>;
}

function HeatGraph({ period, selected, onSelect }: Selection) {
  const scroll = useRef<HTMLDivElement>(null);
  const mark = useRef<SVGRectElement>(null);
  const grid = useMemo(() => heatLayout(period), [period]);
  const { monthly, size, radius, stride, width, height, paths } = grid;
  const language = currentLanguage();
  const weekdays = useMemo(() => Fmt.weekdayLabels(), [language]);
  const months = useMemo(() => !monthly && monthLabels(grid, language), [grid, language, monthly]);
  const selectedIndex = selected ? period.dates.indexOf(selected) : -1;
  const [hover, setHover] = useState<string>();
  useLayoutEffect(() => {
    if (scroll.current) scroll.current.scrollLeft = 0;
  }, [monthly, period.end]);
  useLayoutEffect(() => {
    if (selectedIndex >= 0) mark.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [selectedIndex]);
  const outline = (index: number, picked: boolean) => {
    if (index < 0) return null;
    const i = index + period.offset;
    return <rect ref={picked ? mark : undefined}
      x={Math.floor(i / 7) * stride + 1} y={i % 7 * stride + 1} width={size-2} height={size-2}
      rx={radius-1} fill="none" stroke={picked ? T.accent : T.secondary} strokeWidth={picked ? 2 : 1}/>;
  };
  const date = hover ?? selected;
  const value = date ? tokens(period.records.get(date)) : undefined;
  return <>
    <div className="dh-scroll dash-hscroll" ref={scroll} onScroll={() => setHover(undefined)}>
      <div className="dh-board" style={{minWidth: `calc(3em + ${width}px)`, gridTemplateColumns: monthly ? `3em ${width}px minmax(0, 1fr)` : "3em minmax(0, 1fr)"}}>
        {monthly ? <WeekdayTotals period={period}/> : months}
        <div className="dh-axis" aria-hidden>
          {weekdays.map((label,i) => (
            <span key={i} style={{top: (100 * (i * stride + size/2) / height) + "%"}}>{label}</span>
          ))}
        </div>
        <svg role="group" aria-label={L("活跃热力")} tabIndex={0}
          className="dh-plot" viewBox={`0 0 ${width} ${height}`} width="100%" style={{aspectRatio: width + " / " + height}}
          onClick={event => {
            const date = heatHitTest(grid,event.currentTarget.getBoundingClientRect(),event.clientX,event.clientY);
            if (date) onSelect(date);
          }}
          onPointerMove={event => setHover(heatHitTest(grid,event.currentTarget.getBoundingClientRect(),event.clientX,event.clientY))}
          onPointerLeave={() => setHover(undefined)}
          onKeyDown={event => {
            const step: Record<string,number> = { ArrowLeft:-7, ArrowRight:7, ArrowUp:-1, ArrowDown:1 };
            if (!(event.key in step)) return;
            event.preventDefault();
            setHover(undefined);
            const date = selectedIndex < 0 ? period.end : period.dates[selectedIndex + step[event.key]];
            if (date) onSelect(date);
          }}>
          {Array.from(paths, ([fill,d]) => <path key={fill} fill={fill} d={d}/>)}
          {outline(selectedIndex,true)}
          {hover && hover !== selected && outline(period.dates.indexOf(hover),false)}
        </svg>
      </div>
    </div>
    <HeatmapLegend title={value != null ? Fmt.grouped(value)+" Tokens" : undefined}>
      {date ? date + " · " + (value == null ? L("暂无用量") : Fmt.human(value) + " Tokens") : period.first + " — " + period.end}
    </HeatmapLegend>
  </>;
}

function HeatmapLegend({children,title}: {children: string; title?: string}) {
  return <div className="dh-footer">
    <span aria-live="polite" title={title}>{children}</span>
    <div>
      <span>{L("少")}</span>
      {HEAT_COLORS.map((color, i) => <i key={i} style={{background:color}}/>)}
      <span>{L("多")}</span>
    </div>
  </div>;
}

export function HeatmapSection({ daily }: { daily: DailyCost[] }) {
  const [heatRange, setHeatRange] = useState<HeatRange>(2);
  const [selected, setSelected] = useState<string | null>(null);
  const end = ymd(new Date());
  const period = useMemo(() => heatPeriod(daily, heatRange, end), [daily, heatRange, end]);
  const toggle = (date: string) => setSelected(current => current === date ? null : date);
  const selectedDay = selected ? period.records.get(selected) : undefined;
  return <section className="dh-heat">
    <div className="dh-head">
      <SectionTitle>{L("活跃热力")}</SectionTitle>
      <span className="dh-summary" title={Fmt.grouped(period.total)+" Tokens"}>{L("活跃 %@ 天",period.active)} · {Fmt.human(period.total)} Tokens</span>
      <MiniSegmented value={heatRange} onChange={value => {
        setHeatRange(value);
        setSelected(null);
      }}/>
    </div>
    {heatRange === 0 ? <>
      <WeekStrip period={period} selected={selected} onSelect={toggle}/>
      <HeatmapLegend>{period.first + " — " + period.end}</HeatmapLegend>
    </> : (
      <HeatGraph key={heatRange} period={period} selected={selected} onSelect={toggle}/>
    )}
    {selectedDay && <HeatDetailCard day={selectedDay} onClose={() => setSelected(null)}/>}
  </section>;
}
