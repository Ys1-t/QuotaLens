import type { ReactNode } from "react";
import { useAccountSnapshot } from "./useAccountSnapshot";
import { QuotaAmounts } from "../ui/QuotaAmounts";
import { sourceName } from "../lib/quotaSources";
import { codexReference, type CodexReference } from "../lib/codexAccountQuota";
import { reset } from "../lib/fmt";
import { money, percent } from "../lib/subscription";
import { L } from "../lib/i18n";
import { isQuickSurface } from "../lib/surface";
import { Icon } from "../ui/Icon";
import { QuotaLoading } from "../ui/kit";
import { fs } from "../ui/theme";

export function SubscriptionReadout({ data, refresh }: { data: CodexReference; refresh?: ReactNode }) {
  return <section style={{ display: "grid", gap: 10, color: "var(--ink)", fontSize: fs(11) }}>
    <header style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6 }}>
      <strong>{L("当前订阅 · API 等价估值")}</strong>
      {data.plan && <span style={{ color: "var(--blue)", background: "var(--blue-bg)", padding: "1px 6px",
        borderRadius: 5, overflowWrap: "anywhere" }}>{data.plan}</span>}
      {refresh}
    </header>
    {data.rows.map(row => {
      const method = row.manual ? L("手填参照") : row.linked ? L("含手动补录") : L("按样本估算");
      const formula = row.full != null && !row.manual && row.sampleCost && row.sampleDrop
        ? L("样本成本 %@ ÷ 有效降幅 %@ ≈ %@", money(row.sampleCost), percent(row.sampleDrop), money(row.full))
        : undefined;
      return <div key={row.key} style={{ display: "grid", gap: 4 }}>
        <div style={{ display: "flex", alignItems: "baseline", gap: 5, flexWrap: "wrap" }}>
          <span>{row.key === "weekly" ? L("周剩余") : row.key === "30d" ? L("30 天剩余") : L("5h 剩余")}</span>
          <strong style={{ fontFamily: "var(--mono)" }}>{row.previous && <small>{L("上次")} </small>}{percent(row.remaining)}</strong>
          <span title={formula} style={{ marginLeft: "auto", color: "var(--secondary)" }}>
            {row.left == null ? L("样本不足") : formula && row.sampleCount && !row.linked
              ? L("%@ 段有效样本", String(row.sampleCount)) : method}
          </span>
        </div>
        <div aria-hidden="true" style={{ borderRadius: 4, height: 5, background: "var(--edge)", overflow: "hidden" }}>
          <div style={{ background: "var(--blue)", width: row.remaining + "%", height: "100%", borderRadius: 4 }} />
        </div>
        <QuotaAmounts value={row} method={formula ?? method} reason={row.reason} />
        <div style={{ display: "flex", gap: "2px 8px", justifyContent: "space-between", flexWrap: "wrap",
          color: "var(--dim)", fontSize: fs(10) }}>
          <span>{sourceName(row.source)} · {L("采样 %@", reset(row.observedAt))}</span>
          <span>{row.resetAt ? L("重置 %@", reset(row.resetAt)) : L("未提供重置时间") + " · " + L("读数有效至 %@", reset(row.validUntil))}</span>
        </div>
      </div>;
    })}
    <span style={{ color: "var(--secondary)", fontSize: fs(10) }}>{L("上方用量汇总了所有路由，未全部归入此订阅。")}</span>
  </section>;
}

export default function CodexAccountQuota({ empty }: { empty: ReactNode }) {
  const { snapshot, now, state, refresh } = useAccountSnapshot("codex");
  const data = codexReference(snapshot, now);
  if (state === "busy") return <QuotaLoading />;
  const button = !isQuickSurface && <button type="button" className="plain" onClick={() => refresh(true)}
    aria-label={L("刷新订阅读数")} title={L("刷新订阅读数")}
    style={{ marginLeft: "auto", padding: 4, color: "var(--secondary)" }}>
    <Icon name="arrow.clockwise" size={fs(13)} />
  </button>;
  if (!data) return empty && <>{empty}{!isQuickSurface &&
    <button className="plain" type="button" onClick={() => refresh(true)}
      style={{ color: "var(--blue)", fontSize: fs(11), alignSelf: "flex-start" }}>{L("刷新订阅读数")}</button>}</>;
  return <SubscriptionReadout data={data} refresh={button} />;
}
