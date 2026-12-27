import { useId, useMemo, useState, type CSSProperties } from "react";
import { ArrowLeftRight, ChevronRight, X } from "lucide-react";
import { cardLabel, type CardSpec } from "../cards/spec";
import type { AccountPrefs } from "../lib/accountUsage";
import { useAccountDisplay } from "../lib/accountDisplay";
import { useTokenReport } from "../lib/tokenReports";
import { grouped, human, tokenCompanion, tokenUnitKey } from "../lib/fmt";
import { L } from "../lib/i18n";
import { getPref, usePref } from "../lib/prefs";
import { money } from "../lib/subscription";
import { toolTokenRows, type ToolTokenModel } from "../lib/toolTokenRows";
import { accumulate, curvePaths, modelDetail, percentOf, pointsFor, scaleMaximum, timelineFor, visibleShares,
  type Owner, type OwnerReport, type Point, type Timeline } from "../lib/tokenTrend";
import type { RangeKey, Usage } from "../lib/types";
import { rgba } from "../ui/theme";
import "./toolTokenTrends.css";

type Tool = { id: string; name: string; color: string; total: number; models: ToolTokenModel[] };
type Row = { tool: Tool; model: ToolTokenModel; key: string };
type Line = { color: string; name: string; points?: Point[] };
type Props = { cards: CardSpec[]; usage: Usage; range: RangeKey; busy: boolean };
const color = (c: string) => ({ "--line": c }) as CSSProperties;
const title = (m: ToolTokenModel) => m.unknown ? L("模型未识别") : m.name;
const granularity = (s: Timeline) => s.granularity === "hour" ? L("按小时") : s.granularity === "month" ? L("按月") : L("按天");
const axisPercent = (i: number, n: number) => 100 * i / Math.max(n - 1, 1) + "%";

function mark(key: string, granularity: Timeline["granularity"], full = false) {
  if (granularity === "hour") return (full ? key.slice(5, 10).replace("-", "/") + " " : "") + key.slice(-2) + ":00";
  return granularity === "month" ? (full ? key : L("%@月", String(+key.slice(-2)))) : key.slice(5).replace("-", "/");
}
function Graph({ series, lines, cumulative }: { series: Timeline; lines: Line[]; cumulative: boolean }) {
  const prefix = useId().replace(/[^a-z0-9]/gi, "");
  const [cursor, setCursor] = useState<number | null>(null);
  const { labels } = series, count = labels.length;
  const view = lines.flatMap(l => l.points ? [{ ...l, points: cumulative ? accumulate(l.points) : l.points }] : []);
  const top = scaleMaximum(Math.max(...view.map(l => Math.max(...l.points.map(p => p ?? 0)))));
  const known = labels.map((_, i) => i).filter(i => view.some(l => l.points[i] != null));
  const last = known[known.length - 1] ?? 0;
  const active = cursor != null && known.includes(cursor) ? cursor : null;
  const ticks = count === 24 ? [0, 4, 8, 12, 16, 20, 23] : count === 7 ? [0, 1, 2, 3, 4, 5, 6] :
    count === 12 ? [0, 2, 4, 6, 8, 11] : [0, 5, 10, 15, 20, 25, count - 1].filter(i => i !== 25 || count >= 30);
  const y = (p: number) => (1 - p / top) * 100 + "%";
  const spoken = active ?? last;
  return <div className="tt-graph" role="slider" tabIndex={0}
    aria-label={L("Token 用量曲线")} aria-valuemin={known[0] ?? 0} aria-valuemax={last} aria-valuenow={spoken}
    aria-valuetext={mark(labels[spoken], series.granularity, true) + " " + view.map(l =>
      l.name + " " + (l.points[spoken] == null ? "—" : human(l.points[spoken]!))).join(", ")}
    onPointerMove={e => {
      const bounds = e.currentTarget.getBoundingClientRect();
      const index = Math.round((e.clientX - bounds.left) / bounds.width * (count - 1));
      setCursor(known.includes(index) ? index : null);
    }}
    onPointerLeave={() => setCursor(null)} onFocus={() => setCursor(c => c ?? last)} onBlur={() => setCursor(null)}
    onKeyDown={e => {
      const pos = Math.max(0, known.indexOf(spoken));
      if (e.key === "Escape") setCursor(null);
      else if (e.key === "End") setCursor(last);
      else if (e.key === "Home") setCursor(known[0]);
      else if (e.key === "ArrowLeft" || e.key === "ArrowDown") setCursor(known[Math.max(0, pos - 1)]);
      else if (e.key === "ArrowRight" || e.key === "ArrowUp") setCursor(known[Math.min(known.length - 1, pos + 1)]);
      else return;
      e.preventDefault(); e.stopPropagation();
    }}>
    {[0, 1, 2, 3, 4].map(i => <div key={i} className="tt-rule" style={{ top: i * 25 + "%" }}>
      <span>{human(top * (4 - i) / 4)}</span></div>)}
    {ticks.map(i => <span className="tt-tick" key={i} style={{ left: axisPercent(i, count) }}>
      {mark(labels[i], series.granularity)}</span>)}
    <svg aria-hidden="true" className="tt-canvas" viewBox="0 0 600 144" preserveAspectRatio="none">
      {view.map((l, i) => {
        const id = prefix + "fill" + i;
        return <g key={id}>
          <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={l.color} stopOpacity=".18" />
            <stop offset="100%" stopColor={l.color} stopOpacity=".015" />
          </linearGradient></defs>
          {curvePaths(l.points, top).map(s => <g key={s.from}>
            <path d={s.area} fill={"url(#" + id + ")"} />
            <path d={s.line} fill="none" stroke={l.color} strokeWidth="2.15" vectorEffect="non-scaling-stroke"
              strokeLinecap="round" strokeLinejoin="round" />
          </g>)}
        </g>;
      })}
    </svg>
    {active != null && <div className="tt-guide" style={{ left: axisPercent(active, count) }} />}
    {view.map((l, i) => l.points.map((p, h) => p != null &&
      (active === h || (active == null && (l.points[h + 1] == null || count < 13))) ?
      <i key={i + "-" + h} className={"tt-point" + (active === h ? " hot" : "")}
        style={{ left: axisPercent(h, count), top: y(p), background: l.color }} /> : null))}
    {active != null && <div className="tt-tip" role="tooltip" style={{ left: "clamp(0px, calc(" + axisPercent(active, count) +
      (active >= count / 2 ? " - var(--tip-size) - 12px" : " + 12px") + "), 100% - var(--tip-size))" }}>
      <b>{mark(labels[active], series.granularity, true)} · {cumulative ? L("累计") : "Token"}</b>
      {view.slice(0, 6).map((l, i) => <span key={i}><i className="tt-dot" style={color(l.color)} />
        <span>{l.name}</span><strong>{l.points[active] == null ? "—" : human(l.points[active]!)}</strong></span>)}
      {view.length > 6 && <small>{L("选择单个工具查看明细")}</small>}
    </div>}
  </div>;
}

function ownerLabel(row: Owner) {
  if (!row.account) return L("未归属");
  if (row.account === "hidden") return L("已隐藏账号");
  const alias = getPref<AccountPrefs>("aq-v1-" + row.account, {}).alias;
  return alias || (row.label && /^[^@\s]{1,3}\*{3}@[\w.-]{1,100}$/.test(row.label) ? row.label : "QL " + row.account.slice(0, 4));
}

function Detail({ selected, detail, owners, linked, close }: { selected: Row; detail: ReturnType<typeof modelDetail>;
  owners?: OwnerReport | null; linked: boolean; close: () => void }) {
  const { model: m, tool } = selected;
  const shares = visibleShares(detail.shares, useAccountDisplay().hidden);
  const labels = shares.map(ownerLabel);
  const metrics: [string, number][] = [[L("输入"), m.input], [L("缓存"), m.cached], [L("输出"), m.output]];
  if (m.reasoning) metrics.push([m.input + m.cached + m.output === m.tokens ? L("其中推理") : L("推理"), m.reasoning]);
  if (m.requests != null) metrics.push([L("请求数"), m.requests]);
  return <section className="tt-detail">
    <div className="tt-meta"><strong>{title(m)}</strong><span>{tool.name}</span>
      {m.id && m.id !== m.name && <code>{m.id}</code>}
      <span className="tt-mobile-price">{L("API 估值")} {money(m.cost)}</span>
      <button type="button" className="plain" aria-label={L("收起模型明细")} onClick={close}><X size={15} /></button></div>
    <div className="tt-details">
      {m.input + m.cached + m.output + m.reasoning > 0 && <div className="tt-metrics">{metrics.map(([k, v]) =>
        <span key={k} title={grouped(v)}>{k}<b>{k === L("请求数") ? grouped(v) : human(v)}</b></span>)}</div>}
      {linked && <div className="tt-owners">
        <strong>{L("按账号分布")}</strong>
        {!owners ? <span>{owners === null ? L("暂时无法核对账号用量") : L("正在核对账号用量…")}</span> :
        <>{shares.map((o, i) => <span key={o.account || "?"}>
          {labels[i]}{o.account && o.account !== "hidden" && labels.indexOf(labels[i]) !== labels.lastIndexOf(labels[i]) ?
            " · " + o.account.slice(0, 4) : ""}<b title={grouped(o.tokens)}>{human(o.tokens)}</b>
        </span>)}
        {detail.conflict && <small>{L("部分时段有新记录，刷新后可重新核对。")}</small>}
        {owners.partial && <small>{owners.partialReason === "antigravity_ledger_too_large" ?
          L("部分用量文件过大，已跳过账号匹配。") : owners.period === "year" ?
          L("账号归属最多核对最近 35 天。") : L("仅展示可核实的账号归属。")}</small>}</>}
      </div>}
    </div>
  </section>;
}

export default function ToolTokenTrends({ cards, usage, range, busy }: Props) {
  const [filter, setFilter] = useState("");
  const [selection, select] = useState("");
  const [han, setHan] = usePref(tokenUnitKey, false);
  const [cumulative, setCumulative] = useState(false);
  const tools = useMemo(() => cards.flatMap(spec => {
    const data = toolTokenRows(spec.id, usage, range);
    return data.total ? [{ ...data, name: cardLabel(spec), id: spec.id, color: rgba(spec.tint) }] : [];
  }), [cards, usage, range]);
  const single = tools.find(t => t.id === filter);
  const visible = single ? [single] : tools;
  const total = visible.reduce((n, t) => n + t.total, 0);
  const rows = visible.flatMap(tool => tool.models.map(model => ({ tool, model, key: tool.id + ":" + model.id })))
    .sort((a, b) => Number(!!a.model.unknown) - Number(!!b.model.unknown) || b.model.tokens - a.model.tokens);
  const selected = rows.find(r => r.key === selection);
  const companion = tokenCompanion(selected?.model.tokens ?? total);
  const linked = !!selected && !selected.model.unknown && ["codex", "gemini"].includes(selected.tool.id);
  const embedded = timelineFor(usage._token_trends?.[range], range);
  const fallback = useTokenReport("series", range, usage, !!total && !busy && !embedded);
  const timeline = embedded || timelineFor(fallback, range);
  const report = useTokenReport("owners", range, usage, linked && !busy);
  const owners = report && !Array.isArray(report.rows) ? null : report;
  const detail = selected && modelDetail(selected.tool.id, selected.model, timeline, owners || undefined, selected.tool.total);
  if (!total) return null;
  const lines = selected ? [{ name: title(selected.model), color: selected.tool.color, points: detail?.points }] :
    visible.map(t => ({ name: t.name, color: t.color,
      points: pointsFor(timeline?.tools.find(s => s.id === t.id), timeline?.labels.length ?? 0, t.total) }));
  const shown = lines.filter(l => !!l.points).length;
  const waiting = (!timeline && (busy || fallback === undefined)) || (linked && owners === undefined);
  function change(id: string) { select(""); setFilter(id); }
  return <section className="tt-panel" aria-label={L("Token 用量曲线")}>
    <div className="tt-top">
      <div className="tt-left">
        <div className="tt-heading"><h3>{L("Token 用量")}</h3>
          <b title={grouped(selected?.model.tokens ?? total) + " Token"}>{human(selected?.model.tokens ?? total)}</b>
          {companion && <button type="button" className="plain tt-alt"
            title={L("切换 Token 单位，数字悬停可查看精确值")} aria-label={L("切换 Token 单位")}
            aria-pressed={han} onClick={() => setHan(!han)}>≈ {companion}<ArrowLeftRight size={12} /></button>}
          {timeline && <span className="tt-step">{granularity(timeline)}</span>}
          <div className="tt-options">{[false, true].map(v => <button type="button" key={String(v)}
            className="plain" aria-pressed={cumulative === v} onClick={() => setCumulative(v)}>
            {v ? L("累计") : L("分时")}</button>)}</div>
        </div>
        <div className="tt-legend">
          {selected ? <button type="button" className="plain" aria-pressed="true" onClick={() => select("")}>
            <i className="tt-dot" style={color(selected.tool.color)} /><span>{title(selected.model)}</span><X size={12} /></button> :
            <>{tools.length > 1 && <button type="button" className="plain" aria-pressed={!single} onClick={() => change("")}>{L("全部工具")}</button>}
            {tools.map(t => <button type="button" className="plain" key={t.id} aria-pressed={single === t}
              title={t.name + " · " + grouped(t.total) + " Token"} onClick={() => change(t === single ? "" : t.id)}>
              <i className="tt-dot" style={color(t.color)} />{t.name}<strong>{human(t.total)}</strong></button>)}</>}
        </div>
        {timeline && shown ? <Graph key={range + ":" + selection + ":" + filter} series={timeline} lines={lines} cumulative={cumulative} /> :
          <div className="tt-blank" role="status">{waiting ? L("正在核对用量…") : selected ?
            L("已记录模型总量，暂时没有匹配的分时数据。") : L("已记录总量，暂时没有匹配的分时数据。")}</div>}
        {shown > 0 && shown < lines.length && <small>{L("部分工具只有总量，曲线仅包含可核实的时段。")}</small>}
        {detail?.partialCurve && <small>{L("曲线仅显示已核对的小时，模型总量包含本时段。")}</small>}
      </div>
      <div className="tt-right">
        <div className="tt-heading"><h3>{L("模型用量")}</h3><span className="tt-count">{rows.filter(r => !r.model.unknown).length}</span>
          <span className="tt-hint">{L("点击模型查看明细")}</span></div>
        <div className="tt-row tt-columns"><span>{L("模型")}</span><span>Token</span><span>{L("占比")}</span><span>{L("API 估值")}</span><i /></div>
        <div className="tt-list">{rows.map(({ tool, model: m, key }) => <button type="button" key={key} className="plain tt-row"
          style={color(tool.color)} aria-pressed={selected?.key === key} onClick={() => select(selected?.key === key ? "" : key)}
          title={title(m) + " · " + grouped(m.tokens) + " Token"}>
          <span className="tt-model"><i className="tt-dot" /><span><b>{title(m)}</b><small>{tool.name}</small></span></span>
          <strong>{human(m.tokens)}</strong><span className="tt-pct">{percentOf(m.tokens, total)}
            <span><i style={{ width: m.tokens * 100 / total + "%" }} /></span></span>
          <span className="tt-price">{money(m.cost)}</span><ChevronRight size={13} />
        </button>)}</div>
      </div>
    </div>
    {selected && detail && <Detail selected={selected} detail={detail} owners={owners} linked={linked} close={() => select("")} />}
  </section>;
}
