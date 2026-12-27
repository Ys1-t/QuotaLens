import { useState, type KeyboardEvent } from "react";
import { Copy, Download, Pencil } from "lucide-react";
import { grouped, human, tokenCompanion } from "../../../lib/fmt";
import { L, currentLanguage } from "../../../lib/i18n";
import { money } from "../../../lib/subscription";
import { positive } from "../../../lib/accountUsage";
import { getPref, usePref } from "../../../lib/prefs";
import { annualRatio, type Annual } from "./annual";
import { annualCard, annualLogo } from "./annualCard";
import { copyReceipt, saveReceipts } from "./export";

function AnnualPayment({data}: {data:Annual}) {
  const key = "ql-annual-paid-v1-" + data.year;
  const [record, save] = usePref<string>(key,"");
  const stored = typeof record === "string" && positive(record) ? record : "";
  const [draft, edit] = useState<string>();
  const [failure, fail] = useState(false);
  const ratio = annualRatio(data,stored);
  const valid = draft == null || !draft.trim() || !!positive(draft);
  return <div className="ar-payment">
    {draft == null ? <>
      <button type="button" onClick={()=>edit(stored)}>
        <Pencil size={13}/>{stored ? L("已登记实付 %@", money(Number(stored))) : L("登记全年实付")}
      </button>
      {ratio != null && <span>{L("API 估值 / 实付")} <b>{ratio < .01 ? "<0.01" : ratio.toFixed(2)}×</b></span>}
      {stored && ratio == null && <span>{L("计价不完整，暂不计算倍数。")}</span>}
    </> : <form className="ql-unsaved" onKeyDown={e=>{
      if (e.key === "Escape") {e.preventDefault();edit(undefined);fail(false);}
    }} onSubmit={e=>{
      e.preventDefault();
      if (!valid) return;
      const raw = draft.trim();
      save(raw);
      if (getPref<string>(key,"")!==raw) fail(true);
      else {edit(undefined);fail(false);}
    }}>
      <label>{L("%@ 年累计实付（美元）",data.year)}
        <input type="text" autoFocus inputMode="decimal" value={draft} aria-invalid={!valid} maxLength={14}
          placeholder="0.00" onChange={e=>edit(e.target.value)}/></label>
      <button type="submit" disabled={!valid}>{L("保存")}</button>
      <button type="button" onClick={()=>{edit(undefined);fail(false);}}>{L("取消")}</button>
      <small>{L("填写与本机全年用量对应的合计金额。仅保存在本机，留空可清除。")}</small>
      {(!valid || failure) && <small role="alert">{failure ? L("保存失败，请重试。") : L("请输入有效的正数。")}</small>}
    </form>}
  </div>;
}

function Activity({ data }: { data:Annual }) {
  const [chosen, choose] = useState(data.initial);
  const [hover, preview] = useState<number>();
  const day = data.dates[hover ?? chosen] || data.dates[data.initial];
  const max = Math.max(1, ...data.months);
  const weekdays = new Intl.DateTimeFormat(currentLanguage(),{weekday:"short",timeZone:"UTC"});
  const monthName = new Intl.DateTimeFormat(currentLanguage(),{month:"short",timeZone:"UTC"});
  const month = (i:number) => monthName.format(Date.UTC(data.year,i,1));
  function jump(e:KeyboardEvent<HTMLButtonElement>, index:number) {
    const delta:Record<string,number> = { ArrowUp:-1, ArrowDown:1, ArrowLeft:-7, ArrowRight:7 };
    if (delta[e.key] == null) return;
    e.preventDefault();
    const next = index + delta[e.key];
    if (data.dates[next]?.tokens == null) return;
    preview(undefined);choose(next);
    e.currentTarget.parentElement?.querySelector<HTMLButtonElement>('[data-day="'+next+'"]')?.focus();
  }
  return <>
    <section className="ar-hero">
      <div className="ar-total">
        <span>{L("年度 Token 总量")}</span>
        <b title={grouped(data.total) + " Token"}>{human(data.total)}</b>
        <small>{tokenCompanion(data.total) && "≈ " + tokenCompanion(data.total) + " · "}
          {data.year}/01/01 – {data.through?.replace(/-/g,"/")}</small>
      </div>
      <div className="ar-bars">
        <div className="ar-row"><h2>{L("月度用量")}</h2><span>{month(day.month)} · <b>{human(data.months[day.month])}</b> Token</span></div>
        <div className="ar-months" onMouseLeave={()=>preview(undefined)}>
          {data.months.map((v,i) => <button key={i} type="button" disabled={data.peaks[i]<0}
            aria-label={month(i)+" · "+grouped(v)+" Token"} title={month(i)+" · "+grouped(v)+" Token"}
            aria-pressed={day.month===i} onMouseEnter={()=>{if(v)preview(data.peaks[i]);}}
            onClick={()=>{choose(data.peaks[i]);preview(undefined);}}>
            <i style={{height:v ? "max(3px, "+v/max*100+"%)" : "1px"}}/>
            <span>{String(i+1).padStart(2,"0")}</span></button>)}
        </div>
      </div>
    </section>
    <section className="ar-calendar">
      <div className="ar-row"><h2>{L("每日用量")}</h2>
        <div className="ar-readout" aria-live="polite">{day.date}
          <b title={day.tokens == null ? "" : grouped(day.tokens)}>{day.tokens == null ? "—" : human(day.tokens) + " Token"}</b>
        </div>
        <div className="ar-legend">{L("少")}{[0,1,2,3,4,5].map(n=><i key={n} data-level={n}/>)}{L("多")}</div>
      </div>
      <div className="ar-scroll">
        <div className="ar-map" style={{gridTemplateColumns:"38px repeat("+data.weeks+",minmax(0, 1fr))"}} onMouseLeave={()=>preview(undefined)}>
          {[0,2,4,6].map(n=><small key={n} style={{gridColumn:1,gridRow:n+2}}>{weekdays.format(Date.UTC(2024,0,1+n))}</small>)}
          {data.dates.filter(d=>d.date.endsWith("-01")).map(d=><span key={"m"+d.month}
            style={{gridRow:1,gridColumn:2+Math.floor((data.offset+d.index)/7)}}>{month(d.month)}</span>)}
          {data.dates.map(d=><button key={d.index} type="button" aria-pressed={day.index===d.index}
            aria-label={d.date+" · "+(d.tokens==null ? "—" : grouped(d.tokens)+" Token")}
            title={d.date+" · "+(d.tokens==null ? "—" : grouped(d.tokens)+" Token")}
            data-day={d.index} data-level={d.level} disabled={d.tokens==null} tabIndex={chosen===d.index ? 0 : -1}
            style={{gridColumn:2+Math.floor((data.offset+d.index)/7),gridRow:2+(data.offset+d.index)%7}}
            onMouseEnter={()=>{if(d.tokens!=null)preview(d.index);}} onKeyDown={e=>jump(e,d.index)}
            onClick={()=>{choose(d.index);preview(undefined);}}/>)}
        </div>
      </div>
      {!data.complete && <p className="ar-note">{L("部分用量缺少可核对的日期，月度和日历仅显示已知明细。")}</p>}
    </section>
  </>;
}

function Ranking({label,rows,total}:{label:string;rows:Annual["tools"];total:number}) {
  const [expanded, more]=useState(false);
  return <section className="ar-rank">
    <div className="ar-row"><h2>{label}</h2><span>{L("占比")}</span><span>Token</span></div>
    {rows.items.slice(0,expanded?undefined:5).map(r=><div className="ar-ranked" key={r.name}>
      <b title={r.name}>{r.name}</b><div><i style={{width:r.share+"%"}}/></div>
      <span>{r.share<.1 ? "<0.1" : r.share.toFixed(1)}%</span>
      <strong title={grouped(r.tokens)+" Token"}>{human(r.tokens)}</strong>
    </div>)}
    {rows.items.length>5 && <button type="button" onClick={()=>more(!expanded)} aria-expanded={expanded}>
      {expanded ? L("收起") : L("查看全部 %@ 项",rows.items.length)}</button>}
    {rows.total!==total && <p className="ar-note">{L("明细未覆盖全部用量，排名仅供参考。")}</p>}
  </section>;
}

function Output({data}:{data:Annual}) {
  const [show, include] = useState(false);
  const [busy, run] = useState(false);
  const [message, notify] = useState("");
  async function output(copy:boolean) {
    if (busy) return;
    run(true);notify("");
    try {
      const canvas = annualCard(data, show, await annualLogo());
      if (copy) await copyReceipt(canvas);
      else await saveReceipts(data.year,"feed",[{canvas,index:0,slide:"summary"}]);
      notify(copy ? L("图片已复制") : L("图片已保存到下载文件夹"));
    } catch { notify(L("图片导出失败，请重试。")); }
    finally { run(false); }
  }
  return <footer className="ar-output">
    <span role="status">{message || L("图片不包含账号、项目、模型名和实付金额。")}</span>
    {!!data.cost && <label><input type="checkbox" checked={show} disabled={busy}
      onChange={e=>{include(e.target.checked);notify("");}}/>{L("图片含 API 估值")}</label>}
    <button type="button" disabled={busy} onClick={()=>void output(true)}><Copy size={14}/>{L("复制图片")}</button>
    <button type="button" className="ar-primary" disabled={busy} onClick={()=>void output(false)}><Download size={15}/>{L("保存图片")}</button>
  </footer>;
}

export default function AnnualReport({data}:{data:Annual}) {
  return <>
    <article className="ar-sheet">
      <Activity data={data}/>
      <section className="ar-stats">
        <div><span>{L("活跃天数")}</span><strong>{L("%@ 天",data.days)}</strong></div>
        <div><span>{L("最长连续使用")}</span><strong>{L("%@ 天",data.longest)}</strong></div>
        <div><span>{L("单日最高")}{data.peak && " · "+data.peak.date.slice(5)}</span>
          <strong title={data.peak ? grouped(data.peak.tokens!) : undefined}>{data.peak ? human(data.peak.tokens!) : "—"}</strong></div>
        <div><span>{data.partial ? L("API 美元估值（部分）") : L("API 等价估值")}</span><strong>{money(data.cost)}</strong></div>
      </section>
      <AnnualPayment data={data}/>
    </article>
    <div className="ar-ranks"><Ranking label={L("工具用量")} rows={data.tools} total={data.total}/>
      <Ranking label={L("模型用量")} rows={data.models} total={data.total}/></div>
    <Output data={data}/>
  </>;
}
