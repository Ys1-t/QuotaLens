import type { ReactNode } from "react";
import { usePanelState } from "../lib/panelMemory";
import { ArrowDownWideNarrow, ChevronDown, Link2, Pin, RefreshCw } from "lucide-react";
import { accountProfile, poolValue, type Account, type Pool, type Snapshot } from "../lib/accountUsage";
import { estimateProgressLabels, fluctuationNote } from "../lib/accountMeter";
import { connection, perform, refreshStatus, type QuotaAction } from "../lib/quotaActions";
import { usePref } from "../lib/prefs";
import { compareKeys, comparing, COMPARE, headroom, inFamily, nextReset, orderQuotaRows, ORDER_KEYS, priorReading, quotaTracks, type QuotaOrder, type Track } from "../lib/quotaList";
import { isLow, validBalance, validReading } from "../lib/quickQuota";
import { antigravityEstimateIssue } from "../lib/antigravityAccountQuota";
import { sourceName, windowName } from "../lib/quotaSources";
import { accountPrefs, money, percent, platforms, spentMoney } from "../lib/subscription";
import { human, reset } from "../lib/fmt";
import { L, data as localized } from "../lib/i18n";
import PlatformMark from "../ui/PlatformMark";
import "./quotaList.css";

type Props = {
  data: Snapshot; accounts: Account[]; now: number; limit: number;
  checked: Set<string> | null; toggle: (id: string) => void; pinned: ReadonlySet<string>;
  errorFor: (a: Account) => string | undefined; selected?: string; pending?: QuotaAction;
  onConnect: (a: Account) => void; onCurve: (a: Account, p: Pool) => void;
  renderCard: (a: Account) => ReactNode; refreshing?: string;
};

function trackName(t: Track) {
  return t.family === "30d" ? L("30 天额度") : t.family;
}

function Bar({ account, pool, live, name, now, limit, onCurve, active }: {
  account: Account; pool?: Pool; live: boolean; name: string; active: boolean;
} & Pick<Props,"now"|"limit"|"onCurve">) {
  if (!pool) return <span className="qv-none">—</span>;
  const label = windowName(pool.key, pool.label);
  const valid = validBalance(pool, now);
  const old = priorReading(account,pool,now,live);
  const formatted = valid ? percent(pool.remaining) : validReading(pool, now) ? L("已过期") : "—";
  const title = [label, old && valid ? L("上次读数") : "", formatted, sourceName(pool.source ?? (account.imported ? "imported" : undefined)), validReading(pool,now) ? L("采样 %@",reset(pool.observedAt!)) : "",
    pool.resetAt ? L("%@ 重置",reset(pool.resetAt)) : L("未提供重置时间")].filter(Boolean).join(" · ");
  return <button className="qv-bar" type="button" data-old={old} data-low={valid && !old && isLow(pool,now,limit)}
    data-active={active} aria-label={name + " · " + title} title={title} onClick={() => onCurve(account,pool)}>
    <span className="qv-track">{valid && <i style={{width: pool.remaining + "%"}}/>}</span>
    <span>{valid && old && <small>{L("上次")} </small>}{formatted}</span>
  </button>;
}

function TrackLine({ track, account, name, live, now, limit, onCurve, sort, manual, limiting, toggleDetail }: {
  track: Track; account: Account; name: string; live: boolean; sort: QuotaOrder;
  manual?: Record<string,string>; limiting?: Pool; toggleDetail: () => void;
} & Pick<Props,"now"|"limit"|"onCurve">) {
  const { long, short } = track;
  const next = nextReset([short, long], now, p => !priorReading(account, p, now, live)) ?? nextReset([short, long], now);
  const value = long && poolValue(account.platform,long,now,manual?.[long.key]);
  const old = long && priorReading(account,long,now,live);
  const pending = long && !value && validBalance(long,now) ? long : undefined;
  const codex = account.platform === "codex" && pending;
  const progress = codex ? estimateProgressLabels(codex) : null;
  const reason = pending ? [
    progress?.full || antigravityEstimateIssue(pending) || (pending.reason ? localized(pending.reason) : L("等待足够的同周期样本")),
    codex && fluctuationNote(codex)
  ].filter(Boolean).join(" · ") : undefined;
  const hint = value && long ? [windowName(long.key), value.manual ? L("手填参照") : L("API 等价估值"),
    L("满额估值") + " " + money(value.full), L("已用估值") + " " + spentMoney(value),
    value.tokens != null && value.remainingTokens != null ?
      L("按当前模型和缓存比例，预计满额 %@ Token，剩余 %@ Token。", human(value.tokens), human(value.remainingTokens)) : ""
  ].filter(Boolean).join(" · ") : reason;
  const resets = [short,long].flatMap(p => p && p.resetAt && validBalance(p,now) ?
    [windowName(p.key) + " · " + L("%@ 重置",reset(p.resetAt))] : []);
  return <div className="qv-track-line">
    <span className="qv-family">{trackName(track)}</span>
    <Bar {...{account,name,live,now,limit,onCurve}} pool={short} active={sort === short?.key || (!!limiting && limiting === short)}/>
    <Bar {...{account,name,live,now,limit,onCurve}} pool={long} active={sort === long?.key || (!!limiting && limiting === long)}/>
    <span className="qv-amount" data-old={old} title={hint}>
      {value ? (value.manual ? L("手填") + " " : "≈ ") + money(value.left) : reason ?
        <button type="button" className="qv-reason" onClick={toggleDetail}
          aria-label={[name,trackName(track),L("待估值"),reason].join(" · ")}>{progress?.compact ?? L("待估值")}</button> : "—"}
    </span>
    <span className="qv-next" data-label={L("下次重置")} data-old={next && priorReading(account,next,now,live)}
      title={resets.join("\n") || L("未提供重置时间")}>
      {next ? <>{reset(next.resetAt!)}<small>{next === short ? "5h" : next.key === "30d" ? "30d" : "7d"}</small></> : "—"}
    </span>
  </div>;
}

export default function QuotaList({ data, accounts, now, limit, checked, toggle, pinned, errorFor, selected,
  pending, onConnect, onCurve, renderCard, refreshing }: Props) {
  const [opened, open] = usePanelState<string | null>("quota.opened",selected ?? null);
  const [order, changeOrder] = usePref<QuotaOrder>("ql-quota-order", "default");
  const keys = new Set(accounts.flatMap(a => a.windows.map(w => w.key)));
  const choices = ORDER_KEYS.filter(key => keys.has(key));
  const groups = compareKeys.filter(group => choices.some(key => inFamily(group,key)));
  const sort = order === "reset" || (comparing(order) ? groups.includes(order) : choices.some(k => k === order)) ? order : "default";
  const group = comparing(sort) ? sort : undefined;
  const live = (a: Account) => !a.pendingLogin && !errorFor(a) && (a.active || !!connection(data, a));
  const results = new Map<string, ReturnType<typeof headroom>>();
  const rows = orderQuotaRows(accounts,sort,now,live,results);
  let complete = 0, partial = 0, empty = 0, unknown = 0;
  for (const {state} of results.values()) {
    if (state === "paired") complete++;
    if (state === "partial") partial++;
    if (state === "empty") empty++;
    if (state === "unknown") unknown++;
  }
  return <div className="qv-list ql-pane">
    <div className="qv-head qv-grid">
      <label className="qv-sort">
        <ArrowDownWideNarrow size={15}/>
        <select aria-label={L("额度排序")} value={sort} onChange={e => changeOrder(e.target.value as QuotaOrder)}>
          <option value="default">{L("默认顺序")}</option>
          <option value="reset">{L("最近重置优先")}</option>
          {!!groups.length && <optgroup label={L("综合余量")}>
            {groups.map(key => <option key={key} value={key}>{L("%@ · 综合余量",COMPARE[key].name)}</option>)}
          </optgroup>}
          {!!choices.length && <optgroup label={L("单个额度池")}>{choices.map(key => <option key={key} value={key}>
            {L("%@ 剩余优先",(["short","weekly","30d"].includes(key) ? "Codex · " : "") + windowName(key))}
          </option>)}</optgroup>}
        </select>
      </label>
      <div className="qv-track-line">
        <span>{L("额度池")}</span><span>{L("5 小时")}</span><span>{L("周 / 30 天")}</span>
        <span className="qv-amount" title={L("只显示周或 30 天窗口的 API 等价剩余估值。")}>{L("剩余估值")}</span>
        <span>{L("下次重置")}</span>
      </div>
      <span>{L("操作")}</span>
    </div>
    {group && <div className="qv-compare" role="status">
      <b>{COMPARE[group].name}</b>
      <span>{L("两项可用 %@ · 部分读数 %@ · 已用完 %@",String(complete),String(partial),String(empty))}
        {unknown > 0 && " · " + L("待更新") + " " + unknown}</span>
      <span>{L("优先比较 5 小时和长周期中较低的余量。只采用近 1 小时的有效读数。")}</span>
      <button type="button" onClick={() => changeOrder("default")}>{L("恢复默认")}</button>
    </div>}
    {rows.map(a => {
      const profile = accountProfile(data,a);
      const available = connection(data,a);
      const { alias, manual } = accountPrefs(a);
      const label = alias || a.label;
      const limiting = results.get(a.id)?.limit;
      const tracks = quotaTracks(a);
      const expanded = opened === a.id;
      const toggleDetail = () => open(expanded ? null : a.id);
      const stale = errorFor(a);
      const badge = a.pendingLogin ? L("待连接") : stale ? refreshStatus(stale) :
        a.active ? a.cliActive === false ? L("编辑器") : L("当前") :
        profile?.paused ? L("已暂停") : profile ? L("独立登录") : L("历史记录");
      const reading = refreshing === a.id || (pending?.[0] === "profile" && pending[1] === profile?.profile)
        || (pending?.[0] === "refresh-current" && pending[2] === a.id);
      const active = live(a);
      return <div key={a.platform+a.id} className={"qv-entry " + a.platform}
        data-highlight={checked?.has(a.id) || selected === a.id} data-expanded={expanded}>
        <div className="qv-grid qv-line">
          <div className="qv-who">
            {checked && <label className="qq-row-check"><input type="checkbox" className="qq-check"
              checked={checked.has(a.id)} aria-label={L("选择 %@",label)} onChange={() => toggle(a.id)}/></label>}
            <button className="qv-name" type="button" aria-expanded={expanded}
              aria-controls={expanded ? "qv-detail-" + a.id : undefined} onClick={toggleDetail}
              title={[label,platforms[a.platform],a.plan,a.id.slice(0,4),badge].join(" · ")}>
              {!checked && <PlatformMark platform={a.platform}/>}
              <span className="qv-label">
                <span>{pinned.has(a.id) && <Pin size={12}/>}<b>{label}</b></span>
                <small><em data-current={a.active && !stale} data-error={!!stale || a.pendingLogin}>{badge}</em>
                  <span>{L(a.plan)}</span></small>
              </span>
            </button>
          </div>
          <div className="qv-groups">
            {tracks.length ? tracks.map(t => <TrackLine key={t.family} track={t} account={a} live={active}
              name={label} {...{now,limit,onCurve,sort,manual,limiting,toggleDetail}}/>) :
              <span className="qv-empty">{a.pendingLogin ? L("核实身份后即可读取额度") :
                a.windows.length ? L("展开查看其他额度窗口") : L("暂无读数")}</span>}
          </div>
          <div className="qv-ops">
            {available ? <button type="button" disabled={!!pending} aria-label={L("刷新 %@ 的额度",label)}
              title={L("刷新 %@ 的额度",label)}
              onClick={() => void perform(available,{accountId:a.id,platform:a.platform})}>
              <RefreshCw size={15} className={reading ? "aq-spinning" : ""}/>
            </button> : !profile?.paused && <button type="button" disabled={!!pending} aria-label={L("连接 %@",label)}
              title={L("连接 %@",label)} onClick={() => onConnect(a)}><Link2 size={16}/></button>}
            <button type="button" aria-expanded={expanded} onClick={toggleDetail}
              aria-label={L("查看 %@ 的账号详情",label)} title={L("账号详情")}><ChevronDown size={16}/></button>
          </div>
        </div>
        {expanded && <div id={"qv-detail-" + a.id} className="qv-detail">{renderCard(a)}</div>}
      </div>;
    })}
  </div>;
}
