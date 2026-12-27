import { RefreshCw, ArrowUpRight } from "lucide-react";
import { accountProfile, type Snapshot, type Account, type Pool } from "../lib/accountUsage";
import { actionState, connection, perform, refreshStatus } from "../lib/quotaActions";
import { accountName, percent, platforms } from "../lib/subscription";
import { availableReading, recentReading, sourceName, windowName } from "../lib/quotaSources";
import { L } from "../lib/i18n";
import { reset } from "../lib/fmt";
import PlatformMark from "../ui/PlatformMark";
import "./currentBalances.css";

type Props = {
  data: Snapshot; accounts: Account[]; now: number; stale: boolean;
  details: (account: Account, key?: string) => void;
};

function sampling(p: Pool, a: Account, now: number) {
  if (!p.observedAt || p.observedAt > now) return L("暂无读数");
  return sourceName(p.source ?? (a.imported ? "imported" : undefined)) + " · " + L("采样 %@",reset(p.observedAt));
}

function CurrentAccount({ data, account: a, now, stale, details }: Omit<Props,"accounts"> & {account: Account}) {
  const job = actionState();
  const login = connection(data,a);
  const profile = accountProfile(data,a);
  const error = job.stale.get(a.id) || (!profile?.paused && profile?.error);
  const reading = job.progress?.id === a.id || (job.pending?.[0] === "refresh-current" && job.pending[2] === a.id)
    || (job.pending?.[0] === "profile" && job.pending[1] === profile?.profile);
  const name = accountName(a);
  const windows = a.windows;
  const stamps = new Set(windows.map(p => sampling(p,a,now)));
  const shared = stamps.size === 1;
  const info = shared ? sampling(windows[0],a,now) : windows.length ? L("分窗口采样") : L("暂无读数");
  return <section className={"qc-current " + a.platform} aria-label={platforms[a.platform] + " · " + name}>
    <header>
      <button type="button" className="qc-account" onClick={() => details(a)} title={name}>
        <PlatformMark platform={a.platform}/>
        <span><b>{platforms[a.platform]}</b><small>{a.cliActive === false ? L("编辑器") : L("当前")}</small></span>
        <span className="qc-alias">{name}</span><ArrowUpRight size={13}/>
      </button>
      <span className="qc-sample" title={info}>{error && <b>{refreshStatus(error)} · </b>}{info}</span>
      {login && <button className="qc-refresh" type="button" disabled={!!job.pending} title={L("通过官方客户端查询额度")}
        aria-label={L("刷新 %@ 的额度",name)}
        onClick={() => void perform(login,{accountId:a.id,platform:a.platform})}>
        <RefreshCw size={14} className={reading?"aq-spinning":""}/></button>}
    </header>
    {windows.length ? <div className="qc-windows">{windows.map(p => {
      const valid = availableReading(p,now) && p.observedAt! <= data.now;
      const prior = !!error || stale || !recentReading(p,now,a.imported);
      const period = windowName(p.key,p.label);
      const resetLabel = p.resetAt && valid ? L("重置 %@",reset(p.resetAt)) : L("未提供重置时间");
      const caption = !valid ? (p.observedAt && p.observedAt <= Math.min(data.now,now) ? L("已过期") : L("暂无读数")) :
        (prior ? L("上次剩余 %@",percent(p.remaining)) : L("剩余 %@",percent(p.remaining)));
      const stamp = sampling(p,a,now);
      const title = [period,caption,stamp,valid ? resetLabel : ""].filter(Boolean).join(" · ");
      return <button type="button" key={p.key} data-old={prior} data-low={valid && !prior && p.remaining! <= 10}
        onClick={() => details(a,p.key)} title={title} aria-label={title}>
        <span className="qc-meter"><span>{period}</span>{valid && <small>{resetLabel}</small>}<b>{caption}</b></span>
        <span className="qc-line">{valid && <i style={{width:p.remaining+"%"}}/>}</span>
        {!shared && <small>{stamp}</small>}
      </button>;
    })}</div> : <span className="qc-none">{L("等待客户端返回额度")}</span>}
  </section>;
}

// The caller subscribes to refreshes and selects current accounts matching the list filters.
export default function CurrentBalances({accounts,...props}: Props) {
  return <div className="qc-band ql-pane" role="group" aria-label={L("当前账号剩余额度")}>
    {accounts.map(a => <CurrentAccount {...props} key={a.platform+a.id} account={a}/>)}
  </div>;
}
