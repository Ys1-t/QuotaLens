import { useId, useMemo, useState } from "react";
import { ChevronRight } from "lucide-react";
import type { ChargeParts, ChargeTier, Model } from "../lib/accountUsage";
import { grouped, human } from "../lib/fmt";
import { L } from "../lib/i18n";
import "./modelTable.css";

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 8 });
const dollars = (n: number) => n !== 0 && Math.abs(n) < 1e-8
  ? (n < 0 ? ">-$0.00000001" : "<$0.00000001") : usd.format(n);
const cents = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
function Charge({ value }: { value: number }) {
  const precise = dollars(value);
  // Keep sub-cent calls visible, and retain the full rate under the pointer.
  return <span title={precise}>{Math.abs(value) < .01 ? precise : cents.format(value)}</span>;
}
const amount = (n: number) => Number.isFinite(n) && n >= 0;
const total = (parts: ChargeParts) => parts.fresh + parts.cached + parts.output;
const validParts = (parts: ChargeParts) => [parts.fresh, parts.cached, parts.output].every(amount);
const matches = (a: number, b: number) => Math.abs(a - b) <= Math.max(1e-10 * Math.abs(b), 1e-12);

function detailFor(model: Model) {
  const c = model.charges;
  if (!c || model.cost == null || !validParts(c) || !matches(total(c), model.cost)
      || !Number.isFinite(c.savings) || !Array.isArray(c.tiers) || !c.tiers.length) return null;
  let requests = 0;
  const sum = { fresh: 0, cached: 0, output: 0 };
  for (const t of c.tiers) {
    if (!t || typeof t.tier !== "string" || typeof t.long !== "boolean" || typeof t.fallback !== "boolean"
        || !validParts(t) || ![t.inputRate, t.cacheRate, t.outputRate].every(amount)
        || !Number.isInteger(t.requests) || t.requests < 1) return null;
    requests += t.requests;
    sum.fresh += t.fresh;
    sum.cached += t.cached;
    sum.output += t.output;
  }
  return requests === model.requests && matches(sum.fresh, c.fresh) && matches(sum.cached, c.cached)
    && matches(sum.output, c.output) ? c : null;
}

function emptyRow(model: string) {
  return {
    model, requests: 0, input: 0, cached: 0, output: 0, cost: null as number | null,
    unknown: 0, totalOnly: 0, totalOnlyCost: 0, fresh: 0, cacheCost: 0, outputCost: 0, savings: 0,
    tiers: new Map<string, ChargeTier>(),
  };
}
type Row = ReturnType<typeof emptyRow>;

/** Merge account subtotals within one platform. A missing split must not
 * obscure a valid total, and a missing total must never become a free call. */
function mergeModels(models: Model[]) {
  const rows = new Map<string, Row>();
  for (const m of models) {
    const name = m.model.replace(/^openai\//, "");
    const row = rows.get(name) ?? emptyRow(name);
    rows.set(name, row);
    row.requests += m.requests;
    row.input += m.input;
    row.cached += m.cached;
    row.output += m.output;
    if (m.cost == null || !amount(m.cost)) {
      row.unknown += m.requests;
      continue;
    }
    row.cost = (row.cost ?? 0) + m.cost;
    const charges = detailFor(m);
    if (!charges) {
      row.totalOnly += m.requests;
      row.totalOnlyCost += m.cost;
      continue;
    }
    row.fresh += charges.fresh;
    row.cacheCost += charges.cached;
    row.outputCost += charges.output;
    row.savings += charges.savings;
    for (const t of charges.tiers) {
      const key = JSON.stringify([t.tier, t.long, t.fallback, t.inputRate, t.cacheRate, t.outputRate]);
      const existing = row.tiers.get(key);
      if (!existing) row.tiers.set(key, { ...t });
      else {
        existing.requests += t.requests;
        existing.fresh += t.fresh;
        existing.cached += t.cached;
        existing.output += t.output;
      }
    }
  }
  return [...rows.values()].sort((a, b) => b.input + b.output - a.input - a.output);
}

function tierName(tier: string) {
  switch (tier) {
    case "standard": return "Standard";
    case "fast": return "Fast";
    case "ultrafast": return "Ultrafast";
    case "unknown": case "": return L("速度未知");
    default: return tier;
  }
}

function Pricing({ row }: { row: Row }) {
  return <div className="qlm-detail">
    {row.unknown > 0 && <p>{L("%@ 次请求的费用无法确认，未计入估价。", grouped(row.unknown))}</p>}
    {row.totalOnly > 0 && <p>{L("%@ 次请求仅有合计 %@，不含在分项中。", grouped(row.totalOnly), dollars(row.totalOnlyCost))}</p>}
    {row.tiers.size > 0 && <>
      <dl className="qlm-charges">
        <div><dt>{L("非缓存输入")}</dt><dd><Charge value={row.fresh}/></dd></div>
        <div><dt>{L("缓存读取")}</dt><dd><Charge value={row.cacheCost}/></dd></div>
        <div><dt>{L("输出")}</dt><dd><Charge value={row.outputCost}/></dd></div>
        <div><dt>{L("缓存节省预估")}</dt><dd className={row.savings > 0 ? "qlm-saved" : undefined}><Charge value={row.savings}/></dd></div>
      </dl>
      <table className="qlm-rates">
        <caption>{L("每百万 token 的美元单价")}</caption>
        <thead><tr>
          <th scope="col">{L("计费明细")}</th><th scope="col">{L("请求数")}</th>
          <th scope="col">{L("非缓存输入")}</th><th scope="col">{L("缓存输入")}</th>
          <th scope="col">{L("输出")}</th><th scope="col">{L("API 估算合计")}</th>
        </tr></thead>
        <tbody>{Array.from(row.tiers, ([key, t]) => <tr key={key}>
          <th scope="row">{tierName(t.tier)}
            {t.long && <span>{L("长上下文")}</span>}
            {t.fallback && <span>{L("回退价")}</span>}
          </th>
          <td>{grouped(t.requests)}</td><td>{dollars(t.inputRate)}</td><td>{dollars(t.cacheRate)}</td>
          <td>{dollars(t.outputRate)}</td><td><Charge value={total(t)}/></td>
        </tr>)}</tbody>
      </table>
      <small>{L("缓存节省按非缓存输入价对比，不计入费用合计。")}</small>
    </>}
  </div>;
}

function ModelRow({ row }: { row: Row }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return <tbody>
    <tr className="qlm-summary" data-open={open} onClick={event => {
      if ((event.target as Element).closest("button") || window.getSelection()?.isCollapsed === false) return;
      const button = event.currentTarget.querySelector("button");
      button?.focus({ preventScroll: true });
      setOpen(!open);
    }}>
      <th scope="row">
        <button type="button" className="qlm-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          <ChevronRight size={14} aria-hidden="true" />
          <span>{row.model}</span>
        </button>
      </th>
      <td>{grouped(row.requests)}</td>
      {[row.input - row.cached, row.cached, row.output].map((v,i) =>
        <td key={i} title={grouped(v) + " Token"}>{human(v)}</td>)}
      <td className="qlm-cost">{row.cost == null ? "—" : <Charge value={row.cost}/>}
        {row.cost != null && row.unknown > 0 && <small>{L("部分计价")}</small>}
      </td>
    </tr>
    <tr id={id} hidden={!open}><td colSpan={6} className="qlm-expanded"><Pricing row={row} /></td></tr>
  </tbody>;
}

export default function ModelTable({ models }: { models: Model[] }) {
  const rows = useMemo(() => mergeModels(models), [models]);
  if (!rows.length) return <p className="qlm-empty">{L("这段时间没有能归到此账号的请求。")}</p>;
  return <div className="qlm-wrap" role="region" aria-label={L("按模型统计")} tabIndex={0}>
    <table className="qlm-table">
      <thead><tr>
        <th scope="col">{L("模型")}</th><th scope="col">{L("请求数")}</th>
        <th scope="col">{L("非缓存输入")}</th><th scope="col">{L("缓存输入")}</th>
        <th scope="col">{L("输出")}</th><th scope="col">{L("API 估价")}</th>
      </tr></thead>
      {rows.map(row => <ModelRow key={row.model} row={row} />)}
    </table>
  </div>;
}
