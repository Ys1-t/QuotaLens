import { useEffect, useRef, useState } from "react";
import { ArrowLeft, RefreshCw } from "lucide-react";
import { collectJSON } from "../../../lib/collector";
import { isForeground } from "../../../lib/desktopBackground";
import { L } from "../../../lib/i18n";
import { normalizePayload, type DashboardPayload } from "../types";
import { YearPicker, acknowledgeYear } from "./Entry";
import { selectableYears } from "./season";
import { annualData, type Annual } from "./annual";
import AnnualReport from "./AnnualReport";
import "./annualReport.css";

interface Props {
  initialYear: number;
  knownYears: number[];
  onBack: () => void;
}

type Result = { data: Annual; years: number[] };
const pending = new Map<number, Promise<Result>>();
function loadYear(year: number) {
  const existing = pending.get(year);
  if (existing) return existing;
  const request = collectJSON<DashboardPayload>(["--dashboard", "--period", String(year), "--separate-cursor"])
    .then(raw => {
      if (raw.wrapped?.period !== String(year) || !Number.isSafeInteger(raw.wrapped.total_tokens) ||
          raw.wrapped.total_tokens < 0) throw new Error("Unexpected annual report");
      // Keep only aggregated data, never project names or individual conversations.
      return { data: annualData(normalizePayload(raw),year), years: selectableYears(raw.wrapped_years) };
    })
    .finally(() => pending.delete(year));
  pending.set(year, request);
  return request;
}

export default function YearWrapped({ initialYear, knownYears, onBack }: Props) {
  const [year, setYear] = useState(initialYear);
  const [known, setKnown] = useState(knownYears);
  const cache = useRef(new Map<number, Annual>());
  const [failed, setFailed] = useState(false);
  const [active, show] = useState(isForeground);
  const [visit, refresh] = useState(0);
  const [waiting, setWaiting] = useState(false);
  const [, update] = useState(0);
  const selected = active && cache.current.get(year);

  useEffect(() => {
    if (!active) return;
    if (cache.current.has(year) && !visit) { setWaiting(false); return; }
    let current = true;
    setWaiting(true);
    setFailed(false);
    loadYear(year).then(({data,years}) => {
      if (!current) return;
      setKnown(prev => selectableYears([...years,...prev]));
      const results = cache.current;
      results.delete(year);
      results.set(year,data);
      if (results.size > 3) results.delete(results.keys().next().value!);
      update(v=>v+1);
    }).catch(() => { if (current) setFailed(true); })
      .finally(() => { if (current) setWaiting(false); });
    return () => { current = false; };
  }, [year, visit, active]);

  useEffect(() => {
    const visibility = () => {
      const open = isForeground();
      if (!open) cache.current.clear();
      show(open);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !event.isComposing) {
        event.preventDefault();
        onBack();
      }
    };
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("quotalens:visibility",visibility);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("quotalens:visibility",visibility);
      document.removeEventListener("keydown", escape);
    };
  }, [onBack]);

  return <section className="ar-page" aria-label={L("年度用量报告")}>
    <header className="ar-toolbar">
      <button type="button" onClick={onBack} aria-keyshortcuts="Escape"><ArrowLeft size={16}/>{L("返回")}</button>
      <h1>{L("年度用量报告")}</h1>
      <YearPicker year={year} years={selectableYears([...known,year])} choose={next => {
        acknowledgeYear(next); setFailed(false); setYear(next); refresh(0);
      }} />
      <button type="button" disabled={waiting} onClick={() => refresh(v=>v+1)} title={L("刷新")} aria-label={L("刷新")}>
        <RefreshCw className={waiting ? "ar-busy" : undefined} size={15}/></button>
      <span className="ar-source">QuotaLens · {L("这台设备")}</span>
    </header>
    {failed && <p className="ar-message" role="alert">{selected ? L("刷新失败，保留上次报告。") : L("无法读取年度用量，请重试。")}
      <button type="button" onClick={() => refresh(v=>v+1)}>{L("重试")}</button></p>}
    {selected ? selected.total > 0 ? <AnnualReport data={selected} key={year} /> :
      <p className="ar-message" role="status">{L("本机在 %@ 年没有可统计的用量。",year)}</p> :
      active && !failed && <p className="ar-message" role="status">{L("正在汇总年度用量…")}</p>}
  </section>;
}
