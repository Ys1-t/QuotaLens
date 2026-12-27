import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowUpRight, ChevronDown, ChevronLeft, ChevronRight, EyeOff, X } from "lucide-react";
import { incompleteUsage, type Account, type Platform, type Snapshot } from "../lib/accountUsage";
import { byUsage, intervalAccounts, usageAt, type Metric, type UsageRow } from "../lib/usageSlices";
import { accountName, dailyAmount, platforms } from "../lib/subscription";
import { grouped, human } from "../lib/fmt";
import { L } from "../lib/i18n";
import AccountExport from "./AccountExport";
import PlatformMark from "../ui/PlatformMark";
import "./usageBreakdown.css";

type Props = {
  snapshot: Snapshot; platform: Platform | "all"; visible: Account[];
  metric: Metric; setMetric: (key: Metric) => void;
  fromChart?: boolean; reveal?: boolean; stamp: string; stamps: string[]; choose: (stamp:string) => void; close: () => void;
  details: (account:Account) => void; showUnassigned: () => void;
};

function label(row: UsageRow) {
  if (row.hidden) return L("已隐藏账号");
  if (row.model !== undefined) return row.model || L("模型未识别");
  if (row.account) return accountName(row.account);
  return platforms[row.platform!] + " · " + L("未归属");
}

function Values({row,metric}:{row:UsageRow;metric:Metric}) {
  return <>
    <span title={grouped(row.tokens) + " Tokens"} data-on={metric === "tokens"}>{human(row.tokens)}</span>
    <span data-on={metric === "requests"}>{grouped(row.requests)}</span>
    <span data-on={metric === "cost"}>{dailyAmount(row)}</span>
  </>;
}

export default function UsageBreakdown({ snapshot, platform, visible, metric, setMetric, stamp, stamps, choose,
  close, details, showUnassigned, fromChart, reveal }: Props) {
  const {total, accounts, models, complete} = useMemo(() => usageAt(snapshot, platform, visible, stamp),
    [snapshot, platform, visible, stamp]);
  const [byModel, group] = useState(false);
  const [opened, expand] = useState<string>();
  const modelView = byModel && models.length > 0;
  const rows = (modelView ? models : accounts).slice().sort(byUsage(metric));
  const incomplete = incompleteUsage(snapshot,platform).length > 0;
  const unavailable = !total.requests && incomplete;
  const exportRows = complete && !incomplete ? intervalAccounts(accounts) : [];
  const position = stamps.indexOf(stamp);
  const hourly = stamp.includes("T");
  const top = useRef<HTMLElement>(null);
  useEffect(() => {
    const box = top.current, panel = box?.closest(".panel-scroll");
    if (!reveal || !box || !panel) return;
    const amount = box.getBoundingClientRect().top + Math.min(box.offsetHeight,215) - panel.getBoundingClientRect().bottom;
    if (amount > 0) panel.scrollBy({top:amount + 12});
  }, [stamp,reveal]);
  const share = (row: UsageRow, base: UsageRow) => {
    const n = base[metric] > 0 ? row[metric] / base[metric] * 100 : 0;
    const text = !base[metric] || (metric === "cost" && row.unknown === row.requests) ? "—" :
      n > 0 && n < .1 ? "<0.1%" : Number(n.toFixed(1)) + "%";
    return <span className="qb-share"><i><i style={{width:n+"%"}}/></i>{text}</span>;
  };
  const action = (row:UsageRow) => row.account || row.unassigned ?
    <button className="qb-go" onClick={() => row.account ? details(row.account) : showUnassigned()}
      title={row.account ? L("账号详情") : L("查看未归属用量")}
      aria-label={row.account ? L("查看 %@ 的账号详情",label(row)) : L("查看未归属用量")}><ArrowUpRight size={15}/></button> : null;
  const columns: Record<Metric,string> = {tokens:"Tokens",requests:L("请求数"),cost:L("API 估价")};
  const setGroup = (value:boolean) => { group(value); expand(undefined); };
  return <section ref={top} className="qb ql-pane" data-chart={fromChart} aria-label={L("时段用量明细")}>
    <div className="qb-head">
      <div className="qb-when">
        <button type="button" disabled={position < 1} aria-label={L("上一时段")} onClick={() => choose(stamps[position-1])}><ChevronLeft size={16}/></button>
        <h2 aria-live="polite">{stamp.slice(0,10).replace(/-/g,"/")}{hourly && " · " + stamp.slice(11) + ":00"}</h2>
        <button type="button" disabled={position < 0 || position >= stamps.length - 1} aria-label={L("下一时段")}
          onClick={() => choose(stamps[position+1])}><ChevronRight size={16}/></button>
      </div>
      {hourly && <button className="qb-day" onClick={() => choose(stamp.slice(0,10))}>{L("查看全天")}</button>}
      {unavailable ? <span className="qb-total">{L("本机记录未读全")}</span> : <div className="qb-total" title={grouped(total.tokens) + " Tokens"}>
        <strong>{human(total.tokens)} Tokens</strong><span>{L("%@ 次请求",grouped(total.requests))}</span><span>{dailyAmount(total)}</span>
      </div>}
      {!!models.length && <div className="ql-switch">
        <button type="button" aria-pressed={!modelView} onClick={() => setGroup(false)}>{L("按账号")}</button>
        <button type="button" aria-pressed={modelView} onClick={() => setGroup(true)}>{L("按模型")}</button>
      </div>}
      {!!exportRows.length && <AccountExport usageOnly accounts={exportRows} now={snapshot.now}
        range={stamp.replace("T"," ") + (hourly ? ":00–" + stamp.slice(11) + ":59" : "")}/>}
      <button type="button" className="qb-close" onClick={close} aria-label={L("关闭时段明细")}><X size={16}/></button>
    </div>
    {rows.length ? <>
      <div className="qb-grid qb-cols">
        <span>{modelView ? L("模型") : L("账号")}</span>
        <span>{metric === "tokens" ? L("Token 占比") : metric === "requests" ? L("请求占比") : L("估价占比")}</span>
        {(Object.keys(columns) as Metric[]).map(key => <button type="button" key={key}
          aria-pressed={metric === key} onClick={() => setMetric(key)}>
          {columns[key]}{metric === key && <ArrowDown size={12}/>}
        </button>)}
      </div>
      <div className="qb-body" key={stamp + modelView}>
        {rows.map(row => {
          const open = opened === row.key && !!row.parts?.length;
          const name = label(row);
          const title = <>{row.hidden ? <EyeOff size={16}/> : <PlatformMark platform={row.platform!}/>}<b>{name}</b></>;
          return <div className="qb-item" key={row.key} data-platform={row.platform} data-open={open}>
            <div className="qb-grid">
              <div className="qb-who">
                {row.parts?.length ? <button type="button" className="qb-expand" aria-expanded={open} title={name}
                  onClick={() => expand(open ? undefined : row.key)}>
                  {title}<ChevronDown size={14}/>
                </button> : <span className="qb-expand" title={name}>{title}</span>}
                {action(row)}
              </div>
              {share(row,total)}<Values row={row} metric={metric}/>
            </div>
            {open && row.parts!.slice().sort(byUsage(metric)).map(part => <div className="qb-grid qb-child" key={part.key}>
              <div className="qb-who">
                <div className="qb-child-label"><b title={label(part)}>{label(part)}</b>
                  <small title={L("输入包含缓存读取")}>
                    {L("输入")} {human(part.input!)} · {L("缓存")} {human(part.cached!)} · {L("输出")} {human(part.output!)}
                  </small>
                </div>{action(part)}
              </div>
              {share(part,row)}<Values row={part} metric={metric}/>
            </div>)}
          </div>;
        })}
      </div>
      {total.unknown > 0 && <p>{L("有 %@ 次请求缺少单价，星号金额仅计已知费用。",grouped(total.unknown))}</p>}
      {!complete && <p>{L("部分模型明细无法与本时段核对，仅保留已确认的账号合计。")}</p>}
    </> : !unavailable && <div className="qb-zero">{L("这段时间没有请求记录")}</div>}
  </section>;
}
