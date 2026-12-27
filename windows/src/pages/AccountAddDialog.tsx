import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { ArrowRight, Check, CheckCircle2, CircleAlert, ExternalLink, FileUp,
  FileJson, Globe, KeyRound, Laptop, ListPlus, LockKeyhole, PencilLine, RefreshCw, X } from "lucide-react";
import { accountProfile, profilePlatform, retryableProfile, type Account, type Platform, type Snapshot } from "../lib/accountUsage";
import { containsCredentials, MAX_INPUT, previewRegistration, registrationPayload, saveNewPreferences, type Preview } from "../lib/accountIntake";
import { actionState, cancelLogin, connection, dismissMessage, errorText, loginTicket, onActionChange, perform, refreshStatus, signIn, type Receipt, type QuotaAction } from "../lib/quotaActions";
import { authorizeDevice } from "../lib/accountConnect";
import { DeviceCode, DeviceIntro } from "./AccountConnect";
import { AccountDocument, detectionIssue, importIssue, ImportProgress, ImportSummary, useAccountImport } from "./AccountImport";
import { SubscriptionForm } from "./SubscriptionEditor";
import { windowExpiry, windowName } from "../lib/quotaSources";
import { accountName, money, percent, platforms } from "../lib/subscription";
import { L } from "../lib/i18n";
import PlatformMark from "../ui/PlatformMark";
import "./accountAdd.css";

type Source = "browser" | "local" | "batch" | "json" | "device";
type Props = {
  data: Snapshot; platform: Platform | "all"; target?: Account; close: (selected?: string) => void;
};
const initialSource = (p: Platform, data: Snapshot): Source => data.connectors?.[p] ? "browser" : "local";

function ImportRows({ text, update, preview }: { text: string; update: (text: string) => void; preview: Preview }) {
  const [error, setError] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const accept = (value: string) => {
    if (containsCredentials(value)) {
      update("");setError(L("这段内容可能包含登录凭据，已清空。请仅提供邮箱和订阅信息。"));
    } else {
      update(value.slice(0,MAX_INPUT+1));setError("");
    }
  };
  const read = async (f?: File) => {
    if (!f) return;
    if (!/\.(csv|txt|json)$/i.test(f.name) || f.size > MAX_INPUT) {
      update(""); setError(L("请选择不超过 48 KB 的 CSV、TXT 或 JSON 文件。")); return;
    }
    try { accept(await f.text()); }
    catch { update(""); setError(L("无法读取文件，请检查后重试。")); }
  };
  return <div className="add-import">
    <div className="add-legend">
      <label htmlFor="add-list">{L("每行一个邮箱")}</label>
      <button type="button" onClick={() => file.current?.click()}><FileUp size={14}/>{L("选择文件")}</button>
      <input hidden ref={file} type="file" accept=".csv,.txt,.json" onChange={e => {
        void read(e.currentTarget.files?.[0]); e.currentTarget.value = "";
      }}/>
    </div>
    <textarea id="add-list" autoComplete="off" spellCheck={false} maxLength={MAX_INPUT + 1}
      value={text} placeholder={"alex@example.com\n" + L("team@example.com,团队,100,2027-01-15")}
      onPaste={event => {
        const value = event.clipboardData.getData("text/plain");
        if (value.length > MAX_INPUT || containsCredentials(value)) {
          event.preventDefault();accept(value);
        }
      }}
      onChange={e => accept(e.target.value)} />
    <p>{L("顺序为邮箱、备注、月费（美元）、续费日。仅邮箱必填，每次最多 100 行。")}</p>
    <details><summary>{L("支持的文件格式")}</summary><p>{L("TXT 支持邮箱列表，CSV 支持逗号或制表符分隔。JSON 数组仅接受 email、alias、fee、renewal 四个字段。请勿粘贴密码、密钥或登录文件。")}</p></details>
    {error ? <div className="add-warn" role="alert">{error}</div> : preview.tooMany ?
      <div className="add-warn" role="alert">{L("请分批登记，每次最多 100 行、48 KB。")}</div> :
      preview.invalid.length ? <div className="add-warn" role="alert">{L("第 %@ 行格式有误，请修改后再登记。",preview.invalid.slice(0,8).join(", "))}</div>
      : preview.rows.length > 0 && <div className="add-review" role="status">
        <strong>{L("待核对 %@ 个，已过滤 %@ 个重复项", String(preview.rows.length),String(preview.duplicates))}</strong>
        <div>{preview.rows.map((r,i) => <span key={i}><span>{r.label}{r.prefs.alias && " · " + r.prefs.alias}</span>
          <small>{r.prefs.fee && money(Number(r.prefs.fee))} {r.prefs.renewal}</small></span>)}</div>
      </div>}
    <p className="add-privacy"><LockKeyhole size={14}/>{L("只在本机登记。已有账号会跳过，待连接账号不会分配用量。")}</p>
  </div>;
}

export default function AccountAddDialog({data, platform, target, close}: Props) {
  const first = target?.platform ?? (platform === "all" ? (data.connectors?.codex === false && data.connectors?.antigravity ? "antigravity" : "codex") : platform);
  const [service, setService] = useState<Platform>(first);
  const [source, setSource] = useState<Source>(initialSource(first,data));
  const [text, update] = useState("");
  const [receipt, done] = useState<Receipt>();
  const [problem, setProblem] = useState("");
  const [working, setWorking] = useState(false);
  const [editing, edit] = useState(false);
  const ref = useRef<HTMLDialogElement>(null);
  const picker = useAccountImport(service,target?.id);
  const [code, setCode] = useState("");
  const lock = useRef(false);
  const job = useSyncExternalStore(onActionChange, actionState, actionState);
  const preview = useMemo(() => previewRegistration(text), [text]);
  const current = data.accounts.find(a => a.platform === service && a.active && a.cliActive !== false);
  const cli = !!data.connectors?.[service];
  const codex = service === "codex";
  const browser = source === "browser";
  const device = source === "device";
  const json = source === "json";
  const agJSON = json && !codex;
  const isolated = browser || device || json;
  const batch = source === "batch";
  const paused = !!target && !!accountProfile(data,target)?.paused;
  const activeLogin = job.pending?.[0] === "sign-in" || job.pending?.[0] === "oauth-device";
  const handles = data.profiles?.filter(h => profilePlatform(h) === service && !h.id &&
    (!target || h.expected === target.id) && retryableProfile(data,h)) ?? [];
  const selected = receipt?.reply.id;
  const picked = receipt?.report?.accounts.find(a => a.platform === service && a.id === selected);
  const readings = picked?.windows.filter(w => !w.expired && windowExpiry(w) > Date.now()/1000 &&
    w.remaining != null && Number.isFinite(w.remaining) && w.remaining >= 0 && w.remaining <= 100) ?? [];
  const ready = Boolean(receipt && !receipt.failed);
  const successful = ready && !!selected;
  const blocked = working || !!job.pending;
  const enrolled = receipt?.reply.entries;
  const imported = receipt?.reply.imports;
  const title = editing ? L("编辑订阅") : target ? L("连接账号") : L("添加账号");
  const exit = () => {
    if (lock.current) return;
    if (editing) { edit(false); return; }
    if (receipt) dismissMessage();
    close(ready ? selected ?? enrolled?.find(row => row.status === "added")?.id : undefined);
  };
  const clear = () => { picker.clear(); setProblem(""); done(undefined); dismissMessage(); setCode(""); };
  const change = (next: Source) => { if (next !== source) { setSource(next);clear(); } };
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => { dialog.close(); };
  }, []);
  useEffect(() => { if (ref.current) ref.current.scrollTop = 0; }, [service,source,receipt,working,editing]);

  const run = async (custom?: QuotaAction, emailOnly?: Preview) => {
    if (lock.current || actionState().pending) return;
    if (paused && (custom ? custom[0] === "profile" : isolated)) { setProblem(errorText("profile_paused")); return; }
    if (!custom && !emailOnly && ((json && !picker.ready) || (device && !codex))) return;
    if (emailOnly && (target || !json || !emailOnly.rows.length)) return;
    const registration=emailOnly ?? preview;
    lock.current = true;
    const confirmed = custom && ready && selected ? receipt : undefined;
    setWorking(true);setProblem("");if (!confirmed) done(undefined);
    try {
      const action: QuotaAction = custom ?? (batch || emailOnly ? ["reserve", service, await registrationPayload(service,registration)]
        : agJSON ? ["import-agy","antigravity"] : json ? ["import-json","codex"] : device ? ["oauth-device","codex",loginTicket()]
        : browser ? signIn(service,target?.id)
        : target ? ["join-current",service,target.id] : ["join-current",service]);
      const retry = action[0] === "profile" ? handles.find(h => h.profile === action[1]) : undefined;
      const connect = action[0] === "import-agy" || action[0] === "import-json" ? picker.run
        : action[0] === "oauth-device" ? () => authorizeDevice(action[2],target?.id,setCode) : undefined;
      const response = await perform(action, {period:data.period,platform:service,connect,
        accountId:confirmed?.reply.id ?? target?.id ?? retry?.expected});
      if (!response) { setProblem(L("另一个操作正在进行，请稍后重试。")); return; }
      if (action[0] === "cache") {
        // The existing modal lock prevents a stale result reaching a different
        // platform. Rechecking the CLI must not consume the prepared document.
        setProblem(detectionIssue(service,response));
        dismissMessage();
        return;
      }
      if (confirmed) {
        // A failed follow-up check must not send a verified user back to login.
        const report = response.report ?? confirmed.report;
        if (response.failed || response.reply.id !== confirmed.reply.id) {
          done({...confirmed, report});
          setProblem(response.message || L("暂未读到额度，可以稍后再试。"));
        } else {
          done({...response, report, reply:{...response.reply, existing:confirmed.reply.existing}});
        }
        return;
      }
      if (!response.failed && action[0] === "reserve") {
        if (!response.reply.entries || !saveNewPreferences(registration,response.reply.entries)) {
          setProblem(L("无法核对登记结果，请刷新账号列表。"));return;
        }
        if (emailOnly) picker.clear();
        else update("");
      }
      if ((action[0] === "import-agy" || action[0] === "import-json") && response.failed && !response.reply.imports)
        setProblem(importIssue(service,response.reply.error));
      done(response);
    } catch {setProblem(L("操作未完成，请检查本机环境后重试。"));}
    finally { setCode(""); lock.current = false; setWorking(false); }
  };

  const registerEmails=()=>{
    const list=picker.registration();
    if (list) void run(undefined,list);
  };
  const sources = [
    { key:"browser" as const, title:codex ? L("官方登录") : "Google OAuth", Icon:Globe },
    ...(codex ? [
      { key:"device" as const, title:L("OAuth 授权"), Icon:KeyRound },
      { key:"json" as const, title:L("JSON 导入"), Icon:FileJson },
    ] : [{ key:"json" as const, title:"JSON / Token", Icon:FileJson }]),
    { key:"local" as const, title:L("本机添加"), Icon:Laptop },
    ...(!target ? [{ key:"batch" as const, title:L("批量登记"), Icon:ListPlus }] : []),
  ];
  const isNew = !receipt?.reply.existing;
  const needsClient = json && !cli && !!picker.preview && picker.preview.ready>picker.preview.pending;
  const unavailable = (!batch && !json && !cli) || needsClient;
  const invalid = (isolated && paused) || (json && !picker.ready) || (batch && (!preview.rows.length || preview.tooMany || preview.invalid.length > 0));
  const canQuery = successful && picked && !receipt?.reply.count && receipt?.report && connection(receipt.report, picked);
  const checkQuota = () => { if (canQuery) void run(canQuery); };

  return <dialog ref={ref} className="ql-add" aria-labelledby="add-title"
    onCancel={event => {event.preventDefault();exit();}} onMouseDown={e => {if(e.target===e.currentTarget) exit();}}>
    <div>
      <header>
        <h2 id="add-title">{title}</h2>
        <button type="button" className="add-close" disabled={working} aria-label={L("关闭")} onClick={exit}><X size={18}/></button>
      </header>
      {editing && picked ? <div className="add-edit">
        <div className="add-identity"><PlatformMark platform={service}/>
          <div><strong>{accountName(picked)}</strong><small>{platforms[service]} · {L(picked.plan)} · {picked.id.slice(0,4)}</small></div>
        </div>
        <SubscriptionForm account={picked} close={() => edit(false)}/>
      </div> : working ? <div className="add-status" role="status">
        <span className="add-step"><PlatformMark platform={service}/><span className="add-ring"/></span>
        <h3>{job.cancelling ? L("正在取消登录…") : activeLogin && device && !code ? L("正在等待官方确认…") :
          activeLogin ? L("请在浏览器完成授权") :
          batch || job.pending?.[0]==="reserve" ? L("正在核对账号清单…") : ready ? L("正在查询额度…") : L("正在核实账号并读取本机记录…")}</h3>
        {json && (job.pending?.[0]==="import-agy" || job.pending?.[0]==="import-json") && <ImportProgress picker={picker}/>}
        {activeLogin && <>{device ? (code && !job.cancelling && <DeviceCode value={code}/>) :
          <p>{codex ? L("请使用要添加的 ChatGPT 账号登录。完成后会自动查询订阅额度。") :
          L("请在 Google 登录页确认授权。登录完成后会返回本机读取额度。")}</p>}
          <button type="button" className="ql-button" disabled={job.cancelling} onClick={() => void cancelLogin()}>{L("取消登录")}</button></>}
      </div> : imported ? <>
        <div className="add-status" role="status">
          <h3>{ready ? L("导入结果") : L("本次没有导入账号")}</h3>
          <ImportSummary platform={service} rows={imported} accounts={receipt?.report?.accounts}/>
          {imported.some(row=>row.error==="json_incomplete" || row.error==="agy_invalid_token") && <div className="add-recovery">
            <button type="button" className="ql-button" onClick={()=>change(codex?"device":"browser")}>{L("改用 OAuth 授权")}</button>
            {!!picker.addressCount && <button type="button" className="ql-button" onClick={registerEmails}>
              {L("仅登记 %@ 个邮箱",String(picker.addressCount))}</button>}
          </div>}
          {ready && !receipt?.report && <p>{receipt?.message}</p>}
        </div>
        <footer><button type="button" className="ql-button" onClick={clear}><ListPlus size={15}/>{L("继续添加")}</button>
          <button type="button" className="ql-button add-primary" onClick={exit}>{L("完成")}<Check size={15}/></button></footer>
      </> : ready ? <>
        <div className="add-status" role="status">
          <span className="add-step"><PlatformMark platform={service}/><CheckCircle2 className="add-ok" size={22}/></span>
          <h3>{enrolled ? L("登记完成") : isNew && !target ? L("账号已添加") : L("账号已确认")}</h3>
          {enrolled ? <>
            <div className="add-totals">
              <span><strong>{enrolled.filter(r=>r.status==="added").length}</strong>{L("新登记")}</span>
              <span><strong>{enrolled.filter(r=>r.status==="existing").length}</strong>{L("已存在")}</span>
              <span><strong>{enrolled.filter(r=>r.status==="ambiguous").length}</strong>{L("匹配冲突")}</span>
            </div>
            <p>{L("已跳过重复和冲突的账号。连接待确认的账号后，就能读取实际额度。")}</p>
          </> : <>
            {picked && <strong>{accountName(picked)} · {L(picked.plan)}</strong>}
            {problem ? <div className="add-warn" role="alert"><CircleAlert size={16}/>{problem}</div>
              : <p>{receipt?.message || L("已核实本机账号。")}</p>}
            {!!readings.length && <dl className="add-readings">
              {readings.map(w => <div key={w.key}><dt>{windowName(w.key,w.label)}</dt>
                <dd>{L("剩余 %@",percent(w.remaining!))}</dd></div>)}
            </dl>}
            {!!receipt?.reply.transient?.length && <>
              <dl className="add-readings">{receipt.reply.transient.map(w => <div key={w.key}>
                <dt>{windowName(w.key)}</dt><dd>{w.remaining != null ? percent(w.remaining) : w.remainingAmount}</dd></div>)}</dl>
              <p>{L("仅本次显示，不合并到账号历史。")}</p>
            </>}
            {receipt?.reply.existing && <p>{L("已使用原有记录，保留备注和订阅设置。")}</p>}
          </>}
          {picked && <div className="add-choices">
            {canQuery && <button type="button" className="ql-button" onClick={checkQuota}><RefreshCw size={14}/>{L("联网查询额度")}</button>}
            <button type="button" className="ql-button add-edit-plan" onClick={() => edit(true)}><PencilLine size={14}/>{L("编辑订阅")}</button>
          </div>}
        </div>
        <footer>{!target && <button type="button" className="ql-button" onClick={clear}><ListPlus size={15}/>{L("继续添加")}</button>}
          <button type="button" className="ql-button add-primary" onClick={exit}>{L("完成")}<Check size={15}/></button></footer>
      </> : <>
        {target ? <div className="add-identity"><PlatformMark platform={service}/>
          <div><strong>{accountName(target)}</strong><small>{platforms[service]} · {target.label} · {target.id.slice(0,4)}</small></div>
        </div> : <div className="add-platforms">
          {(["codex","antigravity"] as const).map(p=><button key={p} type="button" aria-pressed={service===p} onClick={()=>{
            if(p===service)return;
            setService(p);if(!batch)setSource(initialSource(p,data));clear();
          }}><PlatformMark platform={p}/><span>{platforms[p]}</span>
            <i>{service===p && <Check size={12} strokeWidth={3}/>}</i></button>)}
        </div>}
        <div className="add-methods" data-count={sources.length} role="group" aria-label={L("添加方式")}>
          {sources.map(({key,title,Icon})=><button type="button" key={key} aria-pressed={key===source}
            onClick={()=>change(key)}><Icon size={15}/>{title}</button>)}
        </div>
        {batch ? <ImportRows text={text} update={update} preview={preview}/> :
          <div className="add-body">
            {isolated && paused ? <p>{errorText("profile_paused")}</p> : json ? <>
              <AccountDocument picker={picker} single={!!target} reset={clear} register={registerEmails} authorize={()=>change(codex?"device":"browser")}/>
              {!cli && <p className="add-warn"><CircleAlert size={16}/>{codex ?
                L("请安装 %@ 官方客户端，然后重新检测。也可以先批量登记账号。","Codex CLI") :
                L("未检测到 agy。可先登记邮箱，核验授权前请安装官方 CLI。")}</p>}
            </> : unavailable ? <>
              <h3>{L("未检测到官方 CLI")}</h3>
              <p>{L("请安装 %@ 官方客户端，然后重新检测。也可以先批量登记账号。",codex ? "Codex CLI" : "Antigravity CLI")}</p>
            </> : device ? <DeviceIntro/> : browser ? <>
              <h3>{codex ? target ? L("通过 ChatGPT 连接此账号") : L("登录另一个 ChatGPT 账号")
                : target ? L("通过 Google 连接此账号") : L("通过 Google 登录反重力")}</h3>
              <p>{target ? L("请在浏览器中登录上方账号。核对一致后才会连接，其他账号的额度不会合并到这条记录。") :
                codex ? L("在浏览器里选择账号并授权，完成后自动读取套餐和可用额度。")
                  : L("授权后会核对账号并查询额度，已有套餐信息会保留。")}</p>
              <div className="add-route"><span><Globe size={16}/>{L("浏览器授权")}</span><ArrowRight size={14}/>
                <span><LockKeyhole size={16}/>{L("独立登录")}</span><ArrowRight size={14}/><span><CheckCircle2 size={16}/>{L("读取额度")}</span></div>
              <p className="add-privacy"><LockKeyhole size={14}/>{codex
                ? L("官方 CLI 将登录信息保存在独立目录，不会切换工作中的 Codex 账号。")
                : L("通过官方 agy 浏览器登录。独立登录（实验性）会把授权保存在此设备的专用目录，请勿分享。")}</p>
            </> : <>
              <h3>{L("读取本机已登录的账号")}</h3>
              <p>{L("通过官方 CLI 核实身份，先加入账号。需要最新额度时可以单独联网查询。")}</p>
              {current && <div className="add-local"><PlatformMark platform={service}/><span><strong>{accountName(current)}</strong>
                <small>{L(current.plan)} · {L("最近识别")}</small></span><span>{L("已在列表中")}</span></div>}
              <p className="add-privacy"><Laptop size={14}/>{L("如需连接其他账号，请选择「官方登录」。")}</p>
            </>}
            {!unavailable && !json && !device && !!handles.length && <details className="add-handles">
              <summary>{L("待核实的独立登录")} · {handles.length}</summary>
              {handles.map(h => {
                const expected = data.accounts.find(a => a.platform === service && a.id === h.expected);
                return <button type="button" key={h.profile} onClick={() => void run(["profile",h.profile])}>
                  <RefreshCw size={14}/>{L("重新查询独立登录")} · {expected ? accountName(expected) : h.profile.slice(0,4)}
                  {h.error && " · " + refreshStatus(h.error)}
                </button>;
              })}
            </details>}
          </div>}
        {(problem || receipt?.failed) && <div className="add-warn" role="alert"><CircleAlert size={16}/>
          <span>{problem || receipt?.message}</span></div>}
        <footer>
          <button type="button" className="ql-button" onClick={exit}>{L("取消")}</button>
          {unavailable ? <button type="button" className="ql-button add-primary" disabled={blocked}
            onClick={() => void run(["cache"])}>
            <RefreshCw size={15}/>{L("重新检测")}</button> :
              <button type="button" className="ql-button add-primary" disabled={blocked || invalid} onClick={() => void run()}>
                {agJSON && picker.preview?.ready && picker.preview.ready===picker.preview.pending ? L("登记 %@ 个账号",String(picker.preview.ready)) :
                  json && picker.preview && picker.preview.ready>1 ? L("导入 %@ 条",String(picker.preview.ready)) :
                  json ? L("核实并导入") : device ? L("获取设备码") : batch ? L("登记 %@ 个账号", String(preview.rows.length)) : browser ?
                  L("打开官方登录页") : target ? L("核实并连接") : L("加入当前账号")}
                {browser ? <ExternalLink size={15}/> : <ArrowRight size={15}/>}</button>}
        </footer>
      </>}
    </div>
  </dialog>;
}
