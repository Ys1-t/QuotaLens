import { useId, useState } from "react";
import { ChevronDown, Clock3, Info, TimerReset } from "lucide-react";
import { curveBalance, pickCurvePool, type CurveAccount, type CurvePool } from "../../lib/accountCurve";
import { estimateProgress, fluctuationNote } from "../../lib/accountMeter";
import { antigravityEstimateIssue } from "../../lib/antigravityAccountQuota";
import type { Account } from "../../lib/accountUsage";
import { reset } from "../../lib/fmt";
import { accountName, accountPrefs, money, percent, spentMoney } from "../../lib/subscription";
import { L, data as localized } from "../../lib/i18n";
import { recentReading, sourceName, windowName } from "../../lib/quotaSources";
import PlatformMark from "../../ui/PlatformMark";
import AccountTrend from "./AccountTrend";
import type { QuotaHistoryTool } from "./projection";
import type { QuotaChartSpan } from "./QuotaChart";

function Balance({ account, series, now, today }: {
  account: Account; series: CurvePool; now: number; today?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const evidenceId = useId();
  const { samples, pool } = series;
  const last = samples[samples.length - 1];
  const balance = curveBalance(account.platform, pool, now, accountPrefs(account)?.manual?.[pool.key]);
  const value = balance?.value;
  if (!balance && !last) return null;
  const remaining = balance?.remaining ?? last.remaining;
  const active = balance && recentReading(pool, now, account.imported);
  const method = value?.manual ? L("手填参照") : pool.manualCount ? L("含手动补录") : L("按样本估算");
  const note = balance && !value?.manual ? fluctuationNote(pool) : null;
  const formula = value && !value.manual && pool.sampleCost && pool.sampleDrop
    ? L("样本成本 %@ ÷ 有效降幅 %@ ≈ %@", money(pool.sampleCost), percent(pool.sampleDrop), money(value.full))
    : null;
  const reason = !value && balance && (estimateProgress(pool) || antigravityEstimateIssue(pool) ||
    (pool.reason ? localized(pool.reason) : L("暂无足够样本估算金额")));
  const details = !!(formula || note || today || value?.manual || pool.manualCount || pool.skipped);
  return <>
    <div className="qc-metrics" data-valued={!!value}>
      <div className="qc-main" data-live={!!active}>
        <svg width="50" height="50" viewBox="0 0 50 50" aria-hidden="true">
          <circle cx="25" cy="25" r="21" fill="none" stroke="var(--edge)" strokeOpacity=".63" strokeWidth="5"/>
          {remaining > 0 && <circle cx="25" cy="25" r="21" pathLength="100" fill="none"
            stroke="currentColor" strokeWidth="5" strokeLinecap="round" strokeDasharray={remaining+" 100"} transform="rotate(-90 25 25)"/>}
        </svg>
        <div><span>{active ? L("%@剩余",windowName(pool.key,pool.label)) : L("最近读数")}</span>
          <strong>{percent(remaining)}</strong></div>
      </div>
      <div className="qc-stat">
        <span><TimerReset size={14}/>{L("重置时间")}</span>
        {balance?.resetAt ? <strong>{reset(balance.resetAt)}</strong> :
          <em>{balance ? L("未提供重置时间") : L("上次读数已过期")}</em>}
      </div>
      {value ? <>
        <div className="qc-stat"><span>{L("满额估值")}</span><strong>{money(value.full)}</strong></div>
        <div className="qc-stat"><span>{L("已用估值")}</span><strong>{spentMoney(value)}</strong></div>
        <div className="qc-stat qc-left"><span>{L("剩余估值")}</span><strong>{money(value.left)}</strong></div>
      </> : <div className="qc-stat qc-wait">
        <span>{balance ? L("待估值") : L("已过期")}</span>
        <em>{reason || L("旧窗口已结束，等待新的额度读数。")}</em>
      </div>}
    </div>
    <div className="qc-foot">
      <span><Clock3 size={13}/>{sourceName(pool.source)} · {L("采样 %@",reset(balance?.observedAt ?? last.timestamp))}</span>
      {value && <span className="qc-method">{method}</span>}
      {note && <span className="qc-note">{note}</span>}
      {details && <button type="button" className="qc-details" aria-expanded={expanded}
        aria-controls={evidenceId} onClick={() => setExpanded(v => !v)}>
        <Info size={13}/>{L("估值依据")}<ChevronDown size={13}/>
      </button>}
      {details && <div className="qc-evidence" hidden={!expanded} id={evidenceId}>
          {value?.manual && <span>{L("手填参照")} · {money(value.full)}</span>}
          {formula && <span>{formula}</span>}
          {!!balance && !value?.manual && !!pool.skipped && <span>{L("%@ 段降幅未用于估值", pool.skipped)}</span>}
          {today && <span>{L("账号今日 API 用量")} · <b>{today}</b></span>}
          <p>{L("账号用量按本地自然日统计。自动估值只用同一额度窗口内可核对的降幅和费用。")}</p>
      </div>}
    </div>
  </>;
}

export function AccountCurve({ accounts, selected, select, tool, now, start, span, windowKey, today }: {
  accounts: CurveAccount[]; selected: CurveAccount; select: (id: string, key?: string) => void;
  tool: QuotaHistoryTool; now: number; start: number; span: QuotaChartSpan; windowKey?: string;
  today?: string;
}) {
  const { account, pools } = selected;
  const series = pickCurvePool(pools, now, windowKey);
  const label = series ? windowName(series.pool.key,series.pool.label) : "";
  const hasSamples = series?.samples.some(p => p.timestamp >= start && p.timestamp <= now);
  return <div className="qc-view" data-tool={tool}>
    <section className="qc-card qc-balance">
      <header className="qc-picker">
        <label className="qc-account-picker">
          <PlatformMark platform={account.platform} />
          <b>{accountName(account)}</b><ChevronDown size={15}/>
          <select aria-label={L("账号")} value={account.id} onChange={e => select(e.target.value)}>
            {accounts.map(({ account: a }) => <option key={a.id} value={a.id}>
              {[accountName(a),a.plan,a.id.slice(0,4),a.active && L("当前账号")].filter(Boolean).join(" · ")}
            </option>)}
          </select>
        </label>
        <span className="qc-identity">{account.plan} · {account.id.slice(0,4)}</span>
        {account.active && <span className="qc-active">{L("当前账号")}</span>}
        {series && <label className="qc-window">
          <span>{label}</span><ChevronDown size={14}/>
          <select aria-label={L("额度窗口")} value={series.pool.key}
            onChange={e => select(account.id, e.target.value)}>
            {pools.map(({ pool }) => <option key={pool.key} value={pool.key}>{windowName(pool.key,pool.label)}</option>)}
          </select>
        </label>}
      </header>
      {series && <Balance key={series.pool.key} account={account} series={series} now={now} today={today} />}
    </section>
    <section className="qc-card qc-chart">
      {series && hasSamples ? <AccountTrend key={series.pool.key + "/" + (now-start)}
        samples={series.samples} start={start} end={now} span={span} label={label}/> :
        <span className="qc-empty">{series?.samples.length
          ? L("此时段没有额度读数，可切换到更长的时间范围。")
          : L("最近 7 天暂无读数，可在「账号额度」页刷新。")}</span>}
    </section>
  </div>;
}
