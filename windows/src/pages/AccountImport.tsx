import { useEffect, useRef, useState } from "react";
import { CheckCircle2, CircleAlert, FileJson, FileUp, LockKeyhole, X } from "lucide-react";
import type { Account, Platform } from "../lib/accountUsage";
import { discardImports, importRows, MAX_IMPORT_BYTES, MAX_IMPORT_ROWS, prepareImports, takeRegistrationEmails,
  type ImportDocument, type ImportPreview, type ImportResult, type Prepared } from "../lib/accountImports";
import { importAntigravity, importLogin } from "../lib/accountConnect";
import { previewRegistration, type Preview } from "../lib/accountIntake";
import { errorText, type Receipt } from "../lib/quotaActions";
import { L } from "../lib/i18n";

export function detectionIssue(platform: Platform, receipt: Receipt) {
  if (receipt.failed || !receipt.report) return receipt.message || L("操作未完成，请检查本机环境后重试。");
  return receipt.report.connectors?.[platform] ? "" : L("未检测到官方 CLI");
}

export function importIssue(platform:Platform,error?:string) {
  switch(error) {
    case "json_envelope": return L("未识别的账号包。请选择原始账号 JSON 或 Sub2API 导出文件。");
    case "json_incomplete": return L("缺少完整的 Codex 授权。请改用 OAuth 授权，或导入完整的 auth.json。");
    case "other_platform": return L("属于其他平台，已跳过。");
    case "non_oauth": return L("仅支持个人订阅的 OAuth 授权，已跳过其他类型或自定义路由。");
    case "isolation_failed": return platform==="codex" ? L("无法确认 Codex 登录目录已隔离，未添加账号。") : errorText(error);
    case "json_batch_limit": return L("请分批导入，每次最多 100 条、总计 4 MB。");
    case "json_file": return L("无法读取文件，请选择 UTF-8 编码的 JSON 文件。");
    case "agy_invalid_token": return L("请使用完整的 Google Refresh Token。仅有 Access Token 无法续期。");
    case "agy_invalid_grant": return L("授权已失效或客户端不匹配，请改用 Google OAuth 重新授权。");
    case "agy_pending_only": return L("连接账号需要有效授权。请使用含 Refresh Token 的文件，或改用 Google OAuth。");
    case "agy_ambiguous": return L("文件里的账号或授权信息有冲突，请检查后再导入。");
    case "agy_json_unsupported": return L("请使用反重力账号 JSON，至少提供邮箱或 Refresh Token。");
    case "identity_mismatch":
    case "account_changed": return L("文件或所选账号与实际登录身份不一致，已跳过。");
    case "no_account":
    case "unverified":
    case "protocol": return platform==="codex" ? L("无法用此文件核实订阅额度。请检查登录是否过期，或使用 OAuth 授权。") : L("agy 未能核实这个账号，请改用 Google OAuth。");
    default: return errorText(error);
  }
}

export function useAccountImport(platform:Platform,expected?:string) {
  const rows=useRef<Prepared["rows"]>([]);
  const addresses=useRef<Preview | undefined>(undefined);
  const [addressCount,setAddressCount]=useState(0);
  const epoch=useRef(0), stopped=useRef(false);
  const [preview,setPreview]=useState<ImportPreview>();
  const [reading,readingNow]=useState(false);
  const [progress,setProgress]=useState({index:0,total:0,stopping:false});
  const drop=()=>{ ++epoch.current; discardImports(rows.current); rows.current=[]; addresses.current=undefined; };
  useEffect(()=>()=>{stopped.current=true;drop();},[]);
  const clear=()=>{ drop();setAddressCount(0);setPreview(undefined);readingNow(false);setProgress({index:0,total:0,stopping:false}); };
  const prepare=(docs:ImportDocument[])=>{
    drop();
    const result=prepareImports(docs,platform,!!expected);
    const emails=takeRegistrationEmails(result.rows);
    if (!expected && emails.length) {
      const list=previewRegistration(JSON.stringify(emails));
      if (!list.tooMany && list.rows.length) addresses.current={...list,invalid:[]};
    }
    setAddressCount(addresses.current?.rows.length ?? 0);
    rows.current=result.rows;setPreview(result.preview);readingNow(false);
  };
  const read=async(files:File[])=>{
    if (!files.length) return;
    clear();
    const start=epoch.current;
    if (files.length>MAX_IMPORT_ROWS || files.reduce((n,f)=>n+f.size,0)>MAX_IMPORT_BYTES) {
      setPreview({total:0,ready:0,pending:0,duplicates:0,invalid:0,error:"json_batch_limit"});return;
    }
    readingNow(true);
    const docs:ImportDocument[]=[];
    const decode=new TextDecoder("utf-8",{fatal:true});
    for (const file of files) {
      if (start!==epoch.current) return;
      if (!/\.json$/i.test(file.name)) {docs.push({error:"json_file"});continue;}
      try { docs.push({text:decode.decode(await file.arrayBuffer()),file:true}); }
      catch {docs.push({error:"json_file"});}
    }
    if (start===epoch.current) prepare(docs);
  };
  const run=async()=>{
    const entries=rows.current;
    rows.current=[];setPreview(undefined);stopped.current=false;
    return importRows(entries,{platform,expected,send:platform==="codex"?importLogin:importAntigravity,stopped:()=>stopped.current,
      progress:(index,total)=>setProgress({index,total,stopping:false})});
  };
  const stop=()=>{stopped.current=true;setProgress(prev=>({...prev,stopping:true}));};
  return {platform,ready:!!preview?.ready,preview,read,prepare,reading,clear,run,stop,progress,
    addressCount, registration:()=>addresses.current};
}
type Picker=ReturnType<typeof useAccountImport>;

export function AccountDocument({picker,single,reset,authorize,register}:{
  picker:Picker;single:boolean;reset:()=>void;authorize:()=>void;register:()=>void
}) {
  const file=useRef<HTMLInputElement>(null);
  const {preview,reading,ready,platform}=picker;
  const codex=platform==="codex";
  const formats=codex ? ["auth.json","Cockpit","CPA","Sub2API"] : ["Cockpit","CPA","Sub2API","Refresh Token"];
  const canAuthorize=preview?.error==="json_incomplete" || preview?.error==="agy_invalid_token" ||
    preview?.issues?.some(i=>i.error==="json_incomplete" || i.error==="agy_invalid_token");
  function accept(text:string) {reset();picker.prepare([{text}]);}
  return <div className={"add-body add-document "+(codex?"codex-document":"ag-document")}>
    <div className="add-legend">
      <h3>{codex ? L("导入 Codex 账号") : L("导入反重力账号")}</h3>
      <button type="button" onClick={()=>file.current?.click()}>
        <FileUp size={15}/>{ready ? L("更换文件") : L("选择文件")}
      </button>
      <input hidden type="file" accept=".json,application/json" multiple={!single} ref={file} onChange={e=>{
        const files=Array.from(e.currentTarget.files ?? []);e.currentTarget.value="";
        if (files.length) {reset();void picker.read(files);}
      }}/>
    </div>
    <div className="add-formats">
      <span>{ready ? L("已识别") : L("支持格式")}</span>
      {(ready && preview?.formats?.length ? preview.formats : formats).map(name=>
        <span key={name} data-ready={ready}>{name}</span>)}
    </div>
    <p>{single ? codex ? L("请提供上方账号的单条登录记录，身份一致后才会连接。")
      : L("请提供上方账号的 JSON 或 Refresh Token。核对身份一致后才会连接。")
      : codex ? L("可多选文件，也可粘贴单个账号、数组或账号包。仅核验其中的 Codex 订阅。")
      : L("可多选文件或粘贴账号包。仅核验反重力授权，只有邮箱的清单会先登记。")}</p>
    {reading ? <p role="status">{L("正在核对账号清单…")}</p> : preview && ready ?
      <div className="add-file-ready" role="status">
        <CheckCircle2 size={19}/><div>
          <strong>{L("待核验 %@ 条",String(preview.ready-preview.pending))}
            {!!preview.pending && " · "+L("仅登记 %@ 条",String(preview.pending))}</strong>
          {!!preview.other && <p>{L("已跳过其他平台的 %@ 条记录。",String(preview.other))}</p>}
          {!!preview.duplicates && <p>{L("已去除 %@ 条重复记录。",String(preview.duplicates))}</p>}
          {!!preview.invalid && <p>{L("另有 %@ 条无法导入，结果中可查看原因。",String(preview.invalid))}</p>}
        </div>
        <button type="button" className="add-close" onClick={reset} aria-label={L("移除文件")}><X size={16}/></button>
      </div> : <div className="add-paste">
        <FileJson size={20}/>
        <textarea rows={2} spellCheck={false} autoComplete="off" autoCorrect="off" autoCapitalize="off"
          aria-label={codex?L("粘贴登录 JSON"):L("粘贴反重力 JSON 或 Refresh Token")} value="" maxLength={MAX_IMPORT_BYTES+1}
          placeholder={codex?L("在这里粘贴 JSON，内容会自动隐藏"):L("粘贴 JSON 或 Refresh Token，内容会自动隐藏")}
          onDrop={e=>e.preventDefault()}
          onPaste={e=>{e.preventDefault();accept(e.clipboardData.getData("text/plain"));}}
          onChange={e=>{const text=e.currentTarget.value;e.currentTarget.value="";if(text)accept(text);}}/>
      </div>}
    {preview?.issues?.length ? <ol className="ag-results" role="alert">
      {preview.issues.map(row=><li key={row.index} data-state="failed"><span>{row.index}</span><div>{importIssue(platform,row.error)}</div></li>)}
    </ol> : preview && !ready && <div className="add-warn" role="alert"><CircleAlert size={16}/>
      {importIssue(platform,preview.error)}</div>}
    {canAuthorize && <div className="add-recovery">
      <button type="button" className="add-alt-login" onClick={authorize}>{L("改用 OAuth 授权")}</button>
      {!!picker.addressCount && <button type="button" className="add-alt-login" onClick={register}>
        {L("仅登记 %@ 个邮箱",String(picker.addressCount))}</button>}
    </div>}
    <details><summary>{L("所需字段和文件限制")}</summary>
      <p>{codex ? L("需包含 id_token、access_token、refresh_token。支持 CPA 顶层字段、auth.json 的 tokens 和 Sub2API 的 credentials。")
        : L("需提供 refresh_token，支持顶层、token 或 credentials 内的字段。原生清单的待授权记录只登记邮箱。")}</p>
      <p>{L("Sub2API 按平台筛选 OAuth 账号。忽略导出文件里的代理、分组和余额。")}</p>
      <p>{single ? L("一次只能导入一个登录账号。多个邮箱可使用「批量登记」。") :
        codex ? L("每条最多 256 KB，每批最多 100 条、4 MB。") :
        L("每条最多 256 KB，每批最多 100 条、4 MB。直接粘贴多个令牌时，每行一个。")}</p>
    </details>
    <p className="add-privacy"><LockKeyhole size={14}/>{codex
      ? L("登录凭据以明文保存在本机独立目录。请勿分享，多端共用可能导致登录失效。")
      : L("通过官方 agy 核验。授权以明文保存在本机独立目录，请勿分享。无需提供密码或验证码。")}</p>
  </div>;
}

export function ImportProgress({picker}:{picker:Picker}) {
  const {index,total,stopping}=picker.progress;
  if (!total) return null;
  return <>
    <p>{L("正在处理第 %@ 条，共 %@ 条",String(index),String(total))}</p>
    <progress className="ag-meter" value={index-1} max={total}/>
    {index<total && <button type="button" className="ql-button" disabled={stopping} onClick={picker.stop}>
      {stopping ? L("当前条目完成后停止") : L("停止后续导入")}</button>}
  </>;
}

export function ImportSummary({platform,rows,accounts}:{platform:Platform;rows:ImportResult[];accounts?:Account[]}) {
  const count=(s:ImportResult["status"])=>rows.filter(row=>row.status===s).length;
  const labels=new Map(accounts?.filter(a=>a.platform===platform).map(a=>[a.id,a.label]));
  function label(r:ImportResult) {
    switch(r.status) {
      case "failed":return importIssue(platform,r.error);
      case "other":return importIssue(platform,"other_platform");
      case "duplicate":return L("已跳过重复项");
      case "skipped":return L("已停止");
      case "pending":return r.existing ? L("已登记，未更改授权") : L("待授权");
      case "connected":return !r.count ? L("已连接，暂无额度读数") :
        L("已读取 %@ 个额度窗口。",String(r.count));
    }
  }
  return <>
    <div className="add-totals">
      <span><strong>{count("connected")}</strong>{L("已核验")}</span>
      {platform==="antigravity" && <span><strong>{count("pending")}</strong>{L("仅登记")}</span>}
      <span><strong>{count("duplicate")+count("skipped")+count("other")}</strong>{L("已跳过")}</span>
      <span><strong>{count("failed")}</strong>{L("失败")}</span>
    </div>
    <ol className="ag-results">{rows.map(row=><li key={row.index} data-state={row.status}>
      <span>{String(row.index).padStart(2,"0")}</span>
      <div>{row.id && labels.has(row.id) && <strong>{labels.get(row.id)}</strong>}{label(row)}</div>
    </li>)}</ol>
    {count("pending")>0 && <p>{L("待授权的账号需要完成 Google OAuth 才能查询额度。")}</p>}
  </>;
}
