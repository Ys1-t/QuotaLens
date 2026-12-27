import { useId, useMemo } from "react";
import type { Pool } from "../lib/accountUsage";
import { balanceTrend } from "../lib/balanceTrend";
import { reset } from "../lib/fmt";
import { L } from "../lib/i18n";
import { percent } from "../lib/subscription";
import "./balanceTrend.css";

export default function BalanceTrend({ pool, compact }: { pool: Pool; compact?: boolean }) {
  const id = "balance-" + useId().replace(/:/g, "");
  const chart = useMemo(() => balanceTrend(pool), [pool]);
  if (!chart) return null;
  const { first, last, line, area, dots } = chart;
  const endpoints = [first, last].map(([at, value]) => {
    const stamp = reset(at);
    const seconds = String(new Date(at * 1000).getSeconds()).padStart(2, "0");
    const full = stamp + ":" + seconds;
    return { full, time: last[0] - first[0] < 60 ? full : stamp, amount: percent(value) };
  });
  const title = L("剩余额度变化");
  const label = [title, ...endpoints.map(p => p.full + " · " + p.amount)].join("，");
  return <span className={"balance-trend" + (compact ? " balance-trend-compact" : "")}
    role="img" aria-label={label}>
    {compact && <span className="balance-trend-title">{title}</span>}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <defs><linearGradient id={id} x1="0" x2="0" y1="0" y2="100" gradientUnits="userSpaceOnUse">
        <stop stopColor="currentColor" stopOpacity=".17" />
        <stop offset="1" stopColor="currentColor" stopOpacity=".025" />
      </linearGradient></defs>
      <path d="M0,50H1000M0,100H1000" vectorEffect="non-scaling-stroke" stroke="var(--edge)" strokeDasharray="3 4"/>
      {line && <>
        <path d={area} fill={"url(#" + id + ")"}/>
        <path d={line} fill="none" stroke="currentColor" strokeWidth={1.8}
          strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke"/>
      </>}
      <path d={dots} stroke="currentColor" strokeWidth={4.5} strokeLinecap="round" vectorEffect="non-scaling-stroke"/>
    </svg>
    <span className="balance-trend-labels">
      {endpoints.map((p, i) => <span key={i} title={p.full + " · " + p.amount}>
        <span>{p.time}</span><strong>{p.amount}</strong>
      </span>)}
    </span>
  </span>;
}
