import { curveBalance, pickCurvePool, type CurveAccount, type CurvePool } from "../../lib/accountCurve";
import type { Account, AccountPrefs } from "../../lib/accountUsage";
import { credits, reset } from "../../lib/fmt";
import { money, percent, spentMoney } from "../../lib/subscription";
import { L } from "../../lib/i18n";
import { getPref } from "../../lib/prefs";
import { Card, HStack, VStack } from "../../ui/kit";
import { fs } from "../../ui/theme";
import { quotaSelect } from "./chartKit";
import AccountTrend from "./AccountTrend";
import { sourceName, windowName } from "../../lib/quotaSources";
import { ChangesSection, toolTint } from "./curveSections";
import { projectAccountCurve, type QuotaHistoryTool } from "./projection";
import type { QuotaChartSpan } from "./QuotaChart";

const prefs = (a: Account) => getPref<AccountPrefs>("aq-v1-" + a.id, {});
const subtle = { fontSize: fs(11), color: "var(--secondary)" };

function Metric({ title, value, color }: { title: string; value: string; color?: string }) {
  return <VStack gap={4} style={{ flex: "1 0 auto" }}>
    <span style={subtle}>{title}</span>
    <strong style={{ color: color ?? "var(--ink)", fontSize: fs(17), fontFamily: "var(--display)" }}>{value}</strong>
  </VStack>;
}

function AccountBalance({ account, series, now }: { account: Account; series: CurvePool; now: number }) {
  const { samples, pool } = series;
  const last = samples[samples.length - 1];
  const balance = curveBalance(account.platform, pool, now, prefs(account)?.manual?.[pool.key]);
  const value = balance?.value;
  const method = value?.manual ? L("手填参照") : pool.manualCount ? L("含手动补录") : L("按样本估算");
  if (!balance && !last) return null;
  const remaining = balance?.remaining ?? last.remaining;
  return <VStack gap={10} style={{ paddingTop: 12, borderTop: "1px solid var(--edge)" }}>
    <HStack gap={14} style={{ flexWrap: "wrap" }}>
      <Metric title={balance ? L("%@剩余", windowName(pool.key,pool.label)) : L("最近读数")} value={credits(remaining) + "%"}
        color={balance ? "var(--blue)" : "var(--secondary)"} />
      <Metric title={L("重置时间")} value={!balance ? L("上次读数已过期")
        : balance.resetAt ? reset(balance.resetAt) : L("未提供重置时间")} />
      {value && <>
        <Metric title={L("满额估值")} value={"≈ " + money(value.full)} />
        <Metric title={L("已用估值")} value={"≈ " + spentMoney(value)} />
        <Metric title={L("剩余估值")} value={"≈ " + money(value.left)} color="var(--positive)" />
      </>}
    </HStack>
    <div style={{ height: 5, background: "var(--soft)", borderRadius: 4, overflow: "hidden" }}>
      <div style={{ height: "100%", width: remaining + "%", background: balance ? "var(--blue)" : "var(--secondary)" }} />
    </div>
    <HStack gap={8} style={{ ...subtle, flexWrap: "wrap", justifyContent: "space-between" }}>
      <span>{sourceName(pool.source)} · {L("采样 %@", reset(balance?.observedAt ?? last.timestamp))}</span>
      {balance && <span>{value && !value.manual && !pool.manualCount && pool.sampleCost && pool.sampleDrop
        ? L("样本成本 %@ ÷ 有效降幅 %@ ≈ %@", money(pool.sampleCost), percent(pool.sampleDrop), money(value.full))
        : value ? method : L("暂无足够样本估算金额")}</span>}
    </HStack>
  </VStack>;
}

export function AccountCurve({ accounts, selected, select, tool, now, start, span, windowKey }: {
  accounts: CurveAccount[]; selected: CurveAccount; select: (id: string, key?: string) => void;
  tool: QuotaHistoryTool; now: number; start: number; span: QuotaChartSpan; windowKey?: string;
}) {
  const { account, pools } = selected;
  const series = pickCurvePool(pools, now, windowKey);
  const label = series ? windowName(series.pool.key,series.pool.label) : "";
  const projection = projectAccountCurve(series?.samples ?? [], label, start);
  const count = projection.hoverSamples.length;
  return <>
    <Card tint={toolTint(tool)}>
      <VStack gap={12}>
        <HStack gap={8} style={{ flexWrap: "wrap" }}>
          <select aria-label={L("账号")} value={account.id} onChange={event => select(event.target.value)}
            style={{ ...quotaSelect, flex: "1 1 180px", minWidth: 0 }}>
            {accounts.map(({ account: a }) => <option key={a.id} value={a.id}>
              {[prefs(a)?.alias || a.label, a.plan, a.id.slice(0, 4), a.active && L("当前账号")].filter(Boolean).join(" · ")}
            </option>)}
          </select>
          {series && <select aria-label={L("额度窗口")} value={series.pool.key}
            onChange={event => select(account.id, event.target.value)} style={{ ...quotaSelect, flex: "0 1 176px" }}>
            {pools.map(({ pool }) => <option key={pool.key} value={pool.key}>{windowName(pool.key,pool.label)}</option>)}
          </select>}
        </HStack>
        {series && <AccountBalance account={account} series={series} now={now} />}
      </VStack>
    </Card>
    <Card tint={toolTint(tool)}>
      <VStack gap={10}>
        {count > 0 ? <AccountTrend key={series!.pool.key} samples={series!.samples} start={start}
          end={now} span={span} label={label} /> : <span style={subtle}>{series?.samples.length
          ? L("此时段没有额度读数，可切换到更长的时间范围。")
          : L("最近 7 天暂无读数，可在「账号额度」页刷新。")}</span>}
      </VStack>
    </Card>
    {projection.dropEvents.length > 0 && <ChangesSection tool={tool} projection={projection} />}
  </>;
}
