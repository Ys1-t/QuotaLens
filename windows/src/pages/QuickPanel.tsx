import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AlarmClock, ArrowUpRight, Check, ChevronRight, Gauge, LayoutGrid, Pin, RefreshCw, X } from "lucide-react";
import { call, inTauri } from "../lib/collector";
import { L, currentLanguage } from "../lib/i18n";
import { hideQuickPanel } from "../lib/surface";
import { getPref, usePrefsVersion } from "../lib/prefs";
import { useAccountDisplay } from "../lib/accountDisplay";
import { loadAccounts, type AccountPrefs } from "../lib/accountUsage";
import { ALERT_KEY, isLow, quickReport, quickRows, quickValue, threshold, type Focus, type QuickReport } from "../lib/quickQuota";
import { refreshStatus } from "../lib/quotaActions";
import { recentReading, sourceName, windowName } from "../lib/quotaSources";
import { money, percent, platforms } from "../lib/subscription";
import { BrandMark } from "../ui/BrandMark";
import PlatformMark from "../ui/PlatformMark";
import "./quickQuota.css";

const FullTools = lazy(() => import("../App"));
const ready = Promise.resolve();
const pad = (n:number) => String(n).padStart(2,"0");
const time = (at:number) => {
  const d = new Date(at*1000);
  return pad(d.getHours())+":"+pad(d.getMinutes());
};
const stamp = (at:number) => {
  const d = new Date(at*1000);
  return (d.getMonth()+1)+"/"+d.getDate()+" "+time(at);
};

async function query(force:boolean): Promise<QuickReport> {
  if(inTauri){
    const data=await call<QuickReport>("quick_accounts",{force});
    if (!data || !Array.isArray(data.accounts) || !Number.isFinite(data.now)) throw new Error("No tray data");
    return data;
  }
  return quickReport(await loadAccounts("7d"));
}

export function QuickBalances({row, now, prefs, limit, preview}: {
  row: ReturnType<typeof quickRows>[number]; now: number; prefs: AccountPrefs; limit: number; preview?: boolean;
}) {
  return <span className="qp-windows">
    {row.readings.map(w=>{
      const amount=quickValue(row,w,now,prefs);
      const low=row.low&&isLow(w,now,limit,row.imported);
      const old=!row.live||!!row.profileError||!recentReading(w,now,row.imported);
      const source=sourceName(w.source??(row.imported?"imported":undefined));
      const at=w.observedAt!;
      const sameDay=new Date(at*1000).toDateString()===new Date(now*1000).toDateString();
      const sample=old ? L("上次读数")+" · "+stamp(at) : L("采样 %@",sameDay?time(at):stamp(at));
      const reset=w.resetAt ? L("%@ 重置",stamp(w.resetAt)) : L("未提供重置时间");
      return <span key={w.key} className={"qp-pool"+(low?" qp-low":"")}>
        <span>{windowName(w.key,w.label)}<b title={L("剩余额度")}>{percent(w.remaining)}</b></span>
        <i><i style={{width:w.remaining+"%"}}/></i>
        <small className="qp-observed">
          <span>{source}</span><span>{sample}</span>
        </small>
        <small>
          <span>{reset}</span>
          {!amount && !preview && !old && <span>{L("待估值")}</span>}
        </small>
        {amount && <small className="qp-estimate">
          <span>{amount.manual ? L("手填参照") : L("满额估值")} <b>{money(amount.full)}</b></span>
          <strong>{L("剩余")} {money(amount.left)}</strong>
        </small>}
      </span>;
    })}
  </span>;
}

function QuickAccounts({ tools }: { tools:()=>void }) {
  const [report,setReport] = useState<QuickReport>();
  const [loading,setLoading]=useState(true);
  const [failed,fail]=useState(false);
  const [clock,tick]=useState(()=>Date.now());
  const [focus,setFocus]=useState<Focus>("live");
  const display=useAccountDisplay();
  const last=useRef(0);
  const reload=useRef<(force:boolean)=>void>(()=>{});
  const limit=threshold(getPref(ALERT_KEY,20));
  useEffect(()=>{
    let disposed=false, pending=false, dirty=false, hidden=false;
    let off:(()=>void)[]=[];
    const request=async(force=false)=>{
      if(disposed)return;
      if(force)dirty=true;
      if(pending||hidden||(!dirty&&Date.now()-last.current<25_000))return;
      pending=true;
      setLoading(true);
      try {
        // Changes while a read is in flight coalesce into one fresh read.
        do {
          const bypass=dirty;
          dirty=false;
          if(inTauri && !last.current && !bypass){
            const instant=await call<QuickReport | null>("get_quick_preview").catch(()=>null);
            if(disposed||dirty)continue;
            if(instant&&Array.isArray(instant.accounts)&&Number.isFinite(instant.now)){
              setReport(instant);tick(Date.now());fail(false);
              if(!instant.preview){last.current=Date.now();break;}
              // A glance at the percentages need not launch another collector.
              await new Promise(resolve=>window.setTimeout(resolve,550));
              if(disposed||dirty||hidden)continue;
            }
          }
          let data:QuickReport;
          try {data=await query(bypass);}
          catch (error) {
            if(dirty)continue;
            throw error;
          }
          if(!disposed&&!dirty){
            setReport(data);tick(Date.now());fail(false);last.current=Date.now();
          }
        } while(dirty&&!disposed&&!hidden);
      } catch {
        if(!disposed)fail(true);
      } finally {
        pending=false;
        if(!disposed)setLoading(false);
      }
    };
    reload.current=request;
    const invalidate=()=>{
      last.current=0;
      dirty=true;
      setReport(undefined);
      if(!hidden)void request();
    };
    const resume=()=>{hidden=false;tick(Date.now());void request();};
    const pause=()=>{hidden=true;};
    const visibility=()=>{if(document.visibilityState==="visible")resume();else pause();};
    const timer=window.setInterval(()=>{
      if(!hidden&&document.visibilityState==="visible"){
        tick(Date.now());
        if(dirty||Date.now()-last.current>=60_000)void request();
      }
    },15_000);
    document.addEventListener("visibilitychange",visibility);
    if (inTauri) void import("@tauri-apps/api/event").then(async({listen})=>{
      const handlers=await Promise.all([
        listen("quotalens://quick-shown",resume),
        listen("quotalens://quick-hidden",pause),
        listen("quotalens://accounts",invalidate),
      ]);
      if(disposed)handlers.forEach(stop=>stop());else {off=handlers;void request();}
    }).catch(()=>{if(!disposed)void request();});
    else void request();
    return ()=>{disposed=true;off.forEach(stop=>stop());window.clearInterval(timer);
      document.removeEventListener("visibilitychange",visibility);};
  },[]);
  const open=(account?:string)=>{
    if(!inTauri){window.location.assign("/?page=accountQuotas"+(account?"&account="+account:""));return;}
    void call("open_account_window",{account:account??null}).catch(()=>fail(true));
  };
  const now=Math.floor(clock/1000);
  const rows=report ? quickRows(report,display,now,limit) : [];
  const live=rows.filter(a=>a.frequent);
  const low=rows.filter(a=>a.low);
  const selected=focus==="low" && !limit ? "all" : focus==="live" && !live.length ? "all" : focus;
  const filtered=selected==="low" ? low : selected==="live" ? live : rows;
  const tabs:[Focus,string,number][]=[["live",L("常用"),live.length],["all",L("全部"),rows.length]];
  if(limit>0)tabs.push(["low",L("低额度"),low.length]);
  return <section className="qp">
    <header><BrandMark quick/><strong>QuotaLens</strong><span>{L("额度速览")}</span>
      <button type="button" className="qp-tools" onClick={tools}><LayoutGrid size={14}/>{L("工具用量")}</button>
      <button type="button" disabled={loading} className="qp-icon" onClick={()=>reload.current(true)}
        aria-label={L("刷新本机数据")} title={L("刷新本机数据")}><RefreshCw className={loading ? "qp-spin":""} size={16}/></button>
      <button type="button" className="qp-icon" aria-label={L("关闭快捷面板")} onClick={()=>void hideQuickPanel()}><X size={17}/></button>
    </header>
    <div className="qp-line">
      <nav>{tabs.map(([key,label,count])=><button key={key} type="button"
        aria-pressed={selected===key}
        disabled={key==="live"&&!live.length} onClick={()=>setFocus(key)}>{label}<b>{count}</b></button>)}</nav>
      <small role="status" title={L("只读取本机记录")}>{loading ? report?.preview ? L("核对估值中…") : L("读取中") :
        report ? L("本机记录")+" · "+time(report.now) : ""}</small>
    </div>
    <main aria-busy={loading}>
      {failed && <div role="alert" className="qp-failure">{L("读取失败，点击刷新重试。")}</div>}
      {filtered.map(row=>{
        const prefs=getPref<AccountPrefs>("aq-v1-"+row.id,{});
        const active=row.active ? row.cliActive===false ? L("编辑器") : L("当前") : "";
        const status=[active,row.profilePaused ? L("独立登录已暂停") : row.profileError ? refreshStatus(row.profileError) : row.connected ? L("独立登录") : ""]
          .filter(Boolean).join(" · ") || L("历史记录");
        const name=prefs.alias || platforms[row.platform]+" · "+row.id.slice(0,4).toUpperCase();
        return <button key={row.platform+row.id} type="button" className={"qp-card "+row.platform} onClick={()=>open(row.id)}>
          <span className="qp-head"><PlatformMark platform={row.platform}/><strong title={name}>{name}</strong>
            {row.pinned&&<Pin size={12}/>}<span>{L(row.plan)}</span><b title={status}>{status}</b><ChevronRight size={15}/></span>
          {!row.readings.length && <span className="qp-none">{L("暂无有效读数，打开账号页查询")}</span>}
          <QuickBalances row={row} now={now} prefs={prefs} limit={limit} preview={report?.preview}/>
        </button>;
      })}
      {!filtered.length && !failed && <div className="qp-empty">
        {loading ? <RefreshCw className="qp-spin" size={22}/> : selected==="low"?<Check size={24}/>:<Gauge size={25}/>}
        <strong>{loading ? L("正在读取账号额度…") : selected==="low" ? L("暂无低额度账号") : L("暂无可显示账号")}</strong>
        {!loading&&selected!=="low"&&<button type="button" onClick={()=>open()}>{L("管理账号")}</button>}
      </div>}
    </main>
    <footer><AlarmClock size={14}/><span>{limit ? L("低额度 ≤ %@ · 金额为 API 估值",limit+"%") : L("金额按 API 单价估算")}</span>
      <button type="button" onClick={()=>open()}>{L("账号额度")}<ArrowUpRight size={15}/></button>
    </footer>
  </section>;
}

export default function QuickPanel(){
  const [tools,showTools]=useState(false);
  usePrefsVersion();
  useLayoutEffect(()=>{
    document.documentElement.dataset.theme=getPref<string>("ql-theme","light")==="dark"?"dark":"light";
    document.documentElement.dataset.font=getPref<string>("panelFontSize","small")==="large"?"large":"small";
    document.documentElement.lang=currentLanguage();
  });
  useEffect(()=>{
    const back=()=>showTools(false);
    const close=(event:KeyboardEvent)=>{if(!tools&&event.key==="Escape")void hideQuickPanel();};
    window.addEventListener("quotalens:quick-accounts",back);
    window.addEventListener("keydown",close);
    return ()=>{window.removeEventListener("quotalens:quick-accounts",back);window.removeEventListener("keydown",close);};
  },[tools]);
  return tools ? <Suspense fallback={<div className="page-loading"><span className="spinner"/></div>}>
    <FullTools collectorReady={ready}/></Suspense> : <QuickAccounts tools={()=>showTools(true)}/>;
}
