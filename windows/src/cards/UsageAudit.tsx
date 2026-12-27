import { useEffect, useId, useRef, useState } from "react";
import { RefreshCw, X } from "lucide-react";
import { collectJSON } from "../lib/collector";
import { grouped, human, reset, tokenCompanion } from "../lib/fmt";
import { L } from "../lib/i18n";
import type { RangeKey } from "../lib/types";

type Counts = { tokens: number; requests: number; lastAt: number | null };
type Source = Counts & { files: number };
type Matches = {
  matchedRequests: number; matchedTokens: number; localOnlyRequests: number; localOnlyTokens: number;
  cockpitOnlyRequests: number; cockpitOnlyTokens: number; localAfterRequests: number; localAfterTokens: number; localAfterFiles: number;
};
type Report = {
  now: number; period: RangeKey; start: number; end: number; available: boolean; partial: boolean;
  reason: string | null; syncedAt: number | null; local: Source; cockpit: Source | null;
  shared: { files: number; local: Counts; cockpit: Counts; deltaTokens: number; deltaRequests: number;
    behindFiles: number | null; aheadFiles: number | null; matches?: Matches | null } | null;
};
const pending = new Map<RangeKey, Promise<Report>>();
function compare(range: RangeKey) {
  const current = pending.get(range);
  if (current) return current;
  const work = collectJSON<Report>(["--token-usage", "audit", range, "--local-only"]).then(result => {
    if (result.period !== range || !result.local || !Number.isFinite(result.start) || result.end <= result.start)
      throw Error("Invalid local audit");
    return result;
  }).finally(() => pending.delete(range));
  pending.set(range, work);
  return work;
}
function note(reason: string | null) {
  switch (reason) {
    case "cache": return L("用量缓存尚未就绪，请先在工具用量页刷新。");
    case "unavailable": return L("没有找到可读取的 Cockpit 记录。本机统计可独立使用。");
    case "busy": return L("Cockpit 数据库正忙，稍后可重试。");
    case "limit": return L("记录较多，请在工具用量页选择更短的区间。");
    case "scope": return L("两边收录的文件范围不同。差额只对比共同文件。");
    case "partial": return L("部分文件缺少可核对的记录，以下结果仅覆盖可读部分。");
    case "no_shared": return L("在所选区间找不到可匹配的文件，无法计算差额。");
    case null: return null;
    default: return L("无法安全读取 Cockpit 的本地统计，仅显示本机记录。");
  }
}
const signed = (n: number) => (n > 0 ? "+" : "") + grouped(n);
const stamp = (s: number | null) => s ? reset(s) : "—";
function SourceRow({ title, source, shared }: { title: string; source: Source; shared?: Counts }) {
  return <tr><th scope="row">{title}<small>{L("共 %@ 个活跃文件", grouped(source.files))}</small></th>
    <td title={grouped(source.tokens)}>{human(source.tokens)}<small>{L("%@ 次请求", grouped(source.requests))}</small></td>
    {shared && <td title={grouped(shared.tokens)}>{human(shared.tokens)}
      <small>{L("%@ 次请求", grouped(shared.requests))}</small></td>}
    <td>{stamp(source.lastAt)}</td></tr>;
}
export function AuditResults({ row, tokens }: { row: Report; tokens: number }) {
  const shared = row.available ? row.shared : null;
  const warning = note(row.reason);
  const split = shared && (shared.local.tokens !== row.local.tokens || shared.cockpit.tokens !== row.cockpit?.tokens ||
    shared.local.requests !== row.local.requests || shared.cockpit.requests !== row.cockpit?.requests);
  const extra = shared?.matches;
  const other = shared && tokenCompanion(shared.deltaTokens);
  return <>
    <p className="cm-date">{stamp(row.start)} – {stamp(row.end - 1)} · {L("本地时间")}</p>
    {warning && <p className="cm-note">{warning}</p>}
    {row.reason !== "cache" && <>
      <table><thead><tr><th>{L("来源")}</th><th>{split ? L("全部文件") : L("Token 用量")}</th>{split && <th>{L("共同文件")}</th>}<th>{L("最后请求")}</th></tr></thead>
        <tbody>
          <SourceRow title="QuotaLens" source={row.local} shared={split ? shared.local : undefined} />
          {row.available && row.cockpit && <SourceRow title="Cockpit" source={row.cockpit} shared={split ? shared.cockpit : undefined} />}
        </tbody>
      </table>
      {shared && <div className="cm-delta">
        <span>{L("%@ 个共同文件 · QuotaLens 减 Cockpit", grouped(shared.files))}</span>
        <b title={signed(shared.deltaTokens) + " Token"}>{shared.deltaTokens>0?"+":""}{human(shared.deltaTokens)} Token
          {other && <small> ≈ {other}</small>}</b>
        <span>{L("请求数差额 %@ 次", signed(shared.deltaRequests))}</span>
        {extra && extra.localAfterRequests > 0 && <div className="cm-after">
          <span title={grouped(extra.localAfterTokens) + " Token"}>{L("%@ 个文件中，晚于 Cockpit 最后记录的用量",grouped(extra.localAfterFiles))}
            <strong>{human(extra.localAfterTokens)} Token</strong></span>
          <span title={signed(shared.deltaTokens - extra.localAfterTokens) + " Token"}>{L("扣除这些记录后的差额")}
            <strong>{shared.deltaTokens>extra.localAfterTokens?"+":""}{human(shared.deltaTokens - extra.localAfterTokens)} Token</strong></span>
        </div>}
      </div>}
      {extra && <details className="cm-match">
        <summary>{L("按请求核对")}</summary>
        <p>{L("同一文件、时间和 Token 构成一致的记录有 %@ 次，合计 %@ Token。",grouped(extra.matchedRequests),human(extra.matchedTokens))}</p>
        {extra.localAfterRequests>0 && <p>{L("逐文件比较，QuotaLens 有 %@ 次请求晚于 Cockpit 的最后一条。",grouped(extra.localAfterRequests))}</p>}
        <p>{L("两边记录请求的时刻可能不同。未匹配不等于漏记，不会自动相加。")}</p>
      </details>}
      {!!shared && (!!shared.behindFiles || !!shared.aheadFiles) && <p>
        {L("按扫描时的文件大小，Cockpit 落后 %@ 个，领先 %@ 个。进度差不能证明漏记请求。", grouped(shared.behindFiles ?? 0), grouped(shared.aheadFiles ?? 0))}</p>}
      {row.local.tokens !== tokens && <p>{L("卡片合计 %@ Token。这里仅核对可定位到源文件的缓存，历史留存与刷新时刻可能造成差异。", grouped(tokens))}</p>}
      {row.syncedAt != null && <p>{L("Cockpit 上次同步 %@", stamp(row.syncedAt))}</p>}
    </>}
    <p className="cm-scope">{L("仅核对 Codex 常规用量和 Cockpit 默认实例，排除 Reserve、历史留存及补录。全程只读，不影响账号余额。")}</p>
  </>;
}

export default function UsageAudit({ range, label, tokens, close }: { range: RangeKey; label: string; tokens: number; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const title = useId();
  const [data, set] = useState<Report | null>();
  const [nonce, refresh] = useState(0);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => { dialog.close(); };
  }, []);
  useEffect(() => {
    let active = true;
    set(undefined);
    compare(range).then(result => { if (active) set(result); }, () => { if (active) set(null); });
    return () => { active = false; };
  }, [range, nonce]);
  return <dialog className="cm-audit" aria-labelledby={title} ref={ref}
    onCancel={close} onClick={event => { if (event.target === ref.current) close(); }}>
    <div>
      <header><h3 id={title}>Codex · {L("本机对账")} · {label}</h3>
        <button type="button" className="plain" aria-label={L("关闭")} onClick={close}><X size={18}/></button></header>
      {data === undefined ? <p role="status">{L("正在核对本机用量…")}</p> : !data || data.period !== range ?
        <p role="alert">{L("暂时无法核对本机用量，请稍后重试。")}</p> : <AuditResults row={data} tokens={tokens} />}
      <footer><button type="button" className="plain" disabled={data === undefined} onClick={() => refresh(n => n + 1)}>
        <RefreshCw size={14} />{L("重新核对")}</button></footer>
    </div>
  </dialog>;
}
