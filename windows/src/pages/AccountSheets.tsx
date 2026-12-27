import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChartNoAxesCombined, Check, ChevronDown, History, Link2, PencilLine, ShieldCheck, X } from "lucide-react";
import { accountProfile, positive, sumModels, type Account, type Platform, type Snapshot } from "../lib/accountUsage";
import { fluctuationNote, useAccountMeter, type AccountTarget, type OpenCurve } from "../lib/accountMeter";
import { L } from "../lib/i18n";
import { availableReading, recentReading, sourceName, windowName } from "../lib/quotaSources";
import { grouped, human, reset } from "../lib/fmt";
import { SubscriptionEditor } from "./SubscriptionEditor";
import type { EditorTarget } from "./SubscriptionCalendar";
import { money, percent as pct, platforms, spentMoney, subscriptionTotals, subtotal } from "../lib/subscription";
import AccountLinks from "./AccountLinks";
import BalanceTrend from "../ui/BalanceTrend";
import PlatformMark from "../ui/PlatformMark";
import ModelTable from "./ModelTable";

function Sheet({ title, onClose, children, compact }: { compact?: boolean; title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} aria-label={title} className={compact ? "aq-sheet aq-modal" : "aq-sheet"}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="aq-sheet-body">
      <div className="aq-sheet-heading"><h2>{title}</h2>
        <button type="button" aria-label={L("关闭")} onClick={onClose}><X size={19} /></button></div>
      <div className="aq-sheet-scroll">{children}</div>
    </div>
  </dialog>;
}

function Field({ title, value, onSave, numeric, hint }: {
  title: string; value: string; onSave: (value: string) => void; numeric?: boolean; hint?: string;
}) {
  const [text, setText] = useState(value);
  const invalid = !!numeric && !!text && !positive(text);
  return <label className="aq-field"><span>{title}</span>
    <input type="text" inputMode={numeric ? "decimal" : "text"} value={text} autoComplete="off"
      maxLength={numeric ? 14 : 28} placeholder={hint} aria-invalid={invalid}
      onChange={event => setText(event.target.value)}
      onBlur={() => {
        if (invalid) setText(value);
        else { setText(text.trim()); onSave(text.trim()); }
      }}
      onKeyDown={e => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") { e.stopPropagation(); setText(value); }
      }} />
    {invalid && <small>{L("请输入有效的正数")}</small>}
  </label>;
}

export type SheetName = "method" | "unassigned" | "billing" | "models" | "detail";
type Props = {
  data: Snapshot; accounts: Account[]; visibleAccounts: Account[]; platform: Platform | "all";
  offline?: boolean; sheet: SheetName; rangeTitle: string; now: number; selected?: AccountTarget;
  editor: EditorTarget; edit: (target: EditorTarget) => void; connect?: (a: Account) => void;
  onCurve: OpenCurve; close: () => void; refresh: () => void; busy: boolean; recover: () => void;
};

function AccountDetail({ account, data, selected, offline, now, rangeTitle, close, edit, connect, onCurve }:
  Pick<Props,"data"|"offline"|"selected"|"now"|"rangeTitle"|"close"|"edit"|"connect"|"onCurve"> & {account: Account}) {
  const [key, setKey] = useState(selected?.key ?? "");
  const { period } = data;
  const profile = accountProfile(data,account);
  const { prefs, save, windows, platform, active, models, badge, planTitle, pool, value, remaining, fee, sum,
    old, previousOnly, reason, state, name, formula } = useAccountMeter(account, profile, now, key, offline);
  const fluctuations = platform === "codex" && remaining != null && !value?.manual ? fluctuationNote(pool) : null;
  return <Sheet title={L("账号详情")} onClose={close}>
      <div className={"aq-detail " + platform}>
        <div className="aq-detail-id">
          <PlatformMark platform={platform} />
          <div><h3>{name}</h3><span>{planTitle} · {account.id.slice(0, 4)}</span></div>
          {badge && <b>{!profile?.paused && !profile?.error && !account.pendingLogin && <Check size={12}/>}{badge}</b>}
        </div>
        {windows.length > 1 && <div className="aq-pools">{windows.map(p => <button key={p.key}
          type="button" aria-pressed={p.key === pool.key} onClick={() => setKey(p.key)}>
          {windowName(p.key, p.label)} · {availableReading(p, now) ? (!previousOnly && recentReading(p,now,account.imported) ? "" : L("上次") + " ") + pct(p.remaining) : p.observedAt && p.observedAt <= now ? L("已过期") : "—"}
        </button>)}</div>}
        <section className="aq-focus">
          <div className="aq-focus-head"><strong>{pool ? windowName(pool.key, pool.label) : L("暂无读数")}{remaining != null && " · " + (old ? L("上次剩余 %@", pct(remaining)) : L("剩余 %@", pct(remaining)))}</strong><b>{state}</b></div>
          <div className="aq-focus-values">
            <div><span>{L("满额估值")}</span><strong>{money(value?.full)}</strong></div>
            <div><span>{L("已用估值")}</span><strong>{spentMoney(value)}</strong></div>
            <div><span>{L("剩余估值")}</span><strong>{money(value?.left)}</strong></div>
          </div>
          {pool && <BalanceTrend pool={pool} />}
          <div className="aq-timestamp">
            <span className={old ? "aq-stale" : ""}>{pool?.observedAt && pool.observedAt <= now ? sourceName(pool.source ?? (account.imported ? "imported" : undefined)) + " · " + L("采样 %@", reset(pool.observedAt)) : L("暂无读数")}</span>
            <span>{pool?.resetAt && remaining != null ? L("重置 %@", reset(pool.resetAt)) : remaining != null ? L("未提供重置时间") : ""}</span>
          </div>
          <div className="aq-sample">
            {formula && <span>{L("%@ 段有效样本", grouped(pool.sampleCount ?? 0))} · {formula}</span>}
            {formula && pool.sampleDrop === 3 && <span>{L("刚达到估算门槛，满额估值可能波动。")}</span>}
            {value?.tokens != null && value.remainingTokens != null &&
              <span title={grouped(value.tokens) + " / " + grouped(value.remainingTokens)}>
                {L("按当前模型和缓存比例，预计满额 %@ Token，剩余 %@ Token。", human(value.tokens), human(value.remainingTokens))}
              </span>}
            {value && !value.manual && !!pool.manualCount && <span>{L("其中 %@ 个估值样本含手动补录用量。", grouped(pool.manualCount))}</span>}
            {value?.manual && <span>{L("此窗口正在使用手填满额参照")}</span>}
            {!value && <span>{reason}</span>}
            {value?.month != null && <span>{L("按周额度持续用满，30 天约 %@", money(value.month))}</span>}
            {value && <strong>{L("美元金额为 API 等价估值，订阅余量看上方百分比。")}</strong>}
            {pool?.skipped ? <span>{fluctuations ? L("%@ 段降幅未用于估值", String(pool.skipped))
              : L("已排除 %@ 段缺失或冲突的记录", String(pool.skipped))}</span> : null}
            {fluctuations && <span>{fluctuations}</span>}
          </div>
        </section>
        <div className="aq-detail-actions">
          {(!profile || (!profile.paused && profile.error)) && <button className="ql-button" type="button" aria-haspopup="dialog"
            disabled={!connect} onClick={() => connect?.(account)}>
            <Link2 size={14}/>{profile ? L("重新连接") : active ? L("独立登录") : L("连接账号")}
          </button>}
          <button className="ql-button" type="button" onClick={() => edit({ id: account.id })}>
            <PencilLine size={14}/>{L("编辑订阅")}{fee ? " · " + money(fee) : ""}
          </button>
          {pool && <button className="ql-button" type="button" onClick={() => onCurve({ id: account.id, platform, key: pool.key })}>
            <ChartNoAxesCombined size={15}/>{L("额度曲线")}
          </button>}
        </div>
        <div className="aq-detail-head"><strong>{L("按模型统计")}</strong><span>{rangeTitle} · {L("%@ 次请求", grouped(sum.requests))}</span></div>
        <ModelTable models={models} />
        <div className="aq-detail-note">
          <span><ShieldCheck size={15} />{account.basis}</span>
          {fee != null && period === "month" && sum.requests > 0 && !sum.unknown &&
            <strong>{L("本月用量相当于月费的 %@ 倍", (sum.cost / fee).toFixed(2))}</strong>}
        </div>
        <details className="aq-edit">
          <summary><PencilLine size={15}/>{L("账号备注与满额参照")}<ChevronDown size={15}/></summary>
          <div className="aq-fields">
            <Field title={L("账号备注")} value={prefs.alias ?? ""} hint={account.label} onSave={alias => save({ ...prefs, alias })} />
            {pool && <Field key={pool.key} title={L("%@满额参照（美元）", windowName(pool.key, pool.label))} numeric value={prefs.manual?.[pool.key] ?? ""}
              hint={L("留空使用自动估值")} onSave={text => save({ ...prefs, manual: { ...prefs.manual, [pool.key]: text } })} />}
          </div>
          <p>{account.label} · {L("离开输入框即保存。满额参照只影响所选窗口，清空后恢复自动估值。")}</p>
        </details>
      </div>
  </Sheet>;
}

export default function AccountSheets(props: Props) {
  const { sheet, data, accounts, selected, visibleAccounts, rangeTitle, editor, platform, close, refresh, busy, recover } = props;
  const selectedAccount = accounts.find(a => a.platform === selected?.platform && a.id === selected?.id);
  const unassigned = data.unassigned.filter(u => platform === "all" || platform === u.platform);
  const summary = sumModels(unassigned.flatMap(u => u.models));
  const comparison = data.period === "month" && sheet === "method" ? subscriptionTotals(accounts) : null;
  return <>
      {sheet === "detail" && selectedAccount &&
        <AccountDetail key={selectedAccount.id} account={selectedAccount} {...props}/>}
      {sheet === "billing" && <Sheet compact title={L("登记订阅")} onClose={close}>
        <SubscriptionEditor accounts={visibleAccounts} target={editor} close={close} />
      </Sheet>}
      {sheet === "models" && <Sheet title={rangeTitle + " · " + L("模型费用")} onClose={close}>
        <div className="aq-explain">
          <p>{L("按 API 单价折算，包含未归属用量。点开模型查看计费明细。")}</p>
          {(["codex","antigravity"] as const).filter(p => platform === "all" || p === platform).map(p => {
            const models = [...accounts, ...unassigned].filter(a => a.platform === p).flatMap(a => a.models);
            return <div key={p}><h3>{platforms[p]} · {subtotal(models)}</h3>
              <p>{L("%@ 次请求", grouped(sumModels(models).requests))}</p><ModelTable models={models}/></div>;
          })}
        </div>
      </Sheet>}
      {sheet === "unassigned" && <Sheet title={L("未归属用量")} onClose={close}>
        <div className="aq-explain">
          <div className="aq-review">
            {summary.requests > 0 && <div>
              <strong>{rangeTitle} · {L("%@ 次请求", grouped(summary.requests))} · {human(summary.tokens)} Tokens</strong>
              <p>{L("这些请求无法可靠地匹配到某个账号，已计入总用量，不参与任何账号的额度估算。")}</p>
            </div>}
            {data.standalone?.enabled && <button type="button" className="ql-button" disabled={busy} onClick={recover}>
              <History size={15}/>{L("从 Cockpit 补录")}
            </button>}
          </div>
          {platform !== "antigravity" && <AccountLinks data={data} busy={busy} refresh={refresh}/>}
          {unassigned.map(u => <div key={u.platform}>
            <h3>{platforms[u.platform]} · {L("%@ 次请求", grouped(sumModels(u.models).requests))} · {subtotal(u.models)}</h3>
            <p>{Object.entries(u.reasons).map(([reason, count]) => reason + " × " + grouped(count)).join(" · ") || L("缺少可核对的账号绑定时段。")}</p>
            <ModelTable models={u.models} /></div>)}
        </div>
      </Sheet>}
      {sheet === "method" && <Sheet title={L("估值方法与数据来源")} onClose={close}>
        <div className="aq-explain">
          <h3>{L("回本倍数")}</h3>
          {comparison?.multiple != null && <strong className="ql-profit">
            {L("已登记账号的本月 API 估价 %@ ÷ 折合月费 %@", comparison.matchedCost, money(comparison.fees))}
            {" = " + comparison.multiple.toFixed(2) + "×" + (comparison.partial ? "*" : "")}
          </strong>}
          <p>{L("只计算已登记费用的账号。将本月已归属的 API 估价除以这些账号的折合月费，年费按 12 个月平摊。未归属用量只计入总览。")}</p>
          <h3>{L("满额估值")}</h3>
          <p>{L("满额估值等于同一周期内有效样本的 API 估价除以对应的额度降幅。剩余估值按最近一次剩余比例计算，受模型组合、缓存、采样延迟和其他设备用量影响。")}</p>
          <h3>{L("用量时段")}</h3>
          <p>{L("时间筛选只影响本机用量和分模型明细。不同窗口可能共享额度，请勿相加。未归属请求不参与估值，星号表示仅汇总有单价的模型。")}</p>
          <p>{L("总览刷新只读取本机记录。可到「账号额度」单独查询或刷新。月度折算假设每周用满，不代表实付费用。")}</p>
          <h3>{L("本机数据")}</h3>
          {data.source && <p>Codex · {data.source}{data.latest ? " · " + L("最近请求 %@", reset(data.latest)) : ""}</p>}
          {data.warnings.map((w, i) => <p key={i}>{w}</p>)}
        </div>
      </Sheet>}
  </>;
}
