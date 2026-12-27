import { useEffect, useRef, useState } from "react";
import { ArrowLeft, CheckCircle2, ChevronDown, ChevronRight, CircleAlert, Clock3, RefreshCw, X } from "lucide-react";
import { L } from "../lib/i18n";
import { human } from "../lib/fmt";
import { perform, type RecoveredSource, type Recovery, type RecoveryStep } from "../lib/quotaActions";
import { loadAccounts, notifyAccountsChanged, sameScan, type Snapshot } from "../lib/accountUsage";
import { recentPreview, savePreview } from "../lib/recovery";
import { accountName } from "../lib/subscription";
import { useAccountDisplay } from "../lib/accountDisplay";
import { windowName } from "../lib/quotaSources";
import AccountLinks from "./AccountLinks";
import PlatformMark from "../ui/PlatformMark";
import "./cockpitRecovery.css";

function issue(code: string) {
  switch (code) {
    case "busy": return L("文件正被占用，稍后可重试。");
    case "unsafe": return L("已跳过不安全的文件路径。");
    case "limit": return L("历史文件超出本次读取上限。");
    case "links": return L("请先检查手动归属记录。");
    case "native": return L("本机用量索引不完整，请同步本机后重试。");
    default: return L("部分历史格式无法识别。");
  }
}

const count = (n: number) => n.toLocaleString();
function stamp(epoch: number, time = false) {
  const d = new Date(epoch * 1000);
  const pad = (n: number) => String(n).padStart(2,"0");
  return pad(d.getMonth() + 1) + "/" + pad(d.getDate()) +
    (time ? " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) : "");
}

function reason(row: RecoveredSource) {
  if (row.noCodexRequests)
    return L("这段时间 Cockpit 没有可用的 Codex 调用明细。本机已有用量仍会计入。");
  if (row.owners || row.revoked || row.issues.length || !row.matched) return "";
  switch (row.reason) {
    case "no_switch_pair": return L("缺少前后两次可靠的切号记录，无法确认请求属于哪个账号。");
    case "no_evidence": return L("没有找到可用的账号使用时段。");
    case "no_accounts": return L("使用时段与本机账号不匹配。");
    case "no_requests": return L("这段时间没有可核对的调用明细。");
    case "no_match": return L("调用时间或实例与账号使用时段不匹配。");
    case "conflict": return L("归属证据存在冲突，相关请求保持未归属。");
    case "no_eligible_requests": return row.requests ? L("没有符合归属条件的请求。") : "";
    default: return "";
  }
}

function Breakdown({ row, data }: { row: RecoveredSource; data: Snapshot }) {
  const { hidden } = useAccountDisplay();
  const accounts = new Map(data.accounts.filter(a => a.platform === row.platform).map(a => [a.id,a]));
  return <div className="cr-accounts" id={"cr-" + row.platform}>
    {row.accounts?.map(item => {
      const a = accounts.get(item.id);
      const pools = Object.entries(item.pools).map(([k,n]) => windowName(k) + " × " + count(n));
      const start = item.first && stamp(item.first,true), end = item.last && stamp(item.last,true);
      const counts = [
        item.readings ? L("%@ 条采样",count(item.readings)) : "",
        item.owners ? L("%@ 条归属",count(item.owners)) : "",
        item.owners && item.tokens != null ? human(item.tokens) + " Tokens" : "",
      ].filter(Boolean);
      const skipped = [
        item.existing ? L("已有 %@ 条采样",count(item.existing)) : "",
        item.conflicts ? L("%@ 条采样冲突",count(item.conflicts)) : "",
      ].filter(Boolean);
      return <div className="cr-account" key={item.id}>
        <div>
          <span className="cr-name"><b>{hidden.has(item.id) ? L("已隐藏账号") : a ? accountName(a) : L("本机账号")}</b>
            <small>{hidden.has(item.id) ? "" : (a?.plan ?? "—") + " · "}{item.id.slice(0,4)}</small></span>
          <span className="cr-change" title={item.tokens != null && item.owners ? count(item.tokens) + " Tokens" : undefined} data-new={!!counts.length}>{counts.length ? counts.join(" · ") : L("无新增")}</span>
        </div>
        {(start || pools.length > 0 || skipped.length > 0) && <div>
          <small>{[...pools,...skipped].join(" · ")}</small>
          {start && <small className="cr-dates">{start}{end && start !== end && " – " + end}</small>}
        </div>}
      </div>;
    })}
    {(row.requests > 0 || row.owners > 0) && <small className="cr-note">{L("明细按平台统计。这里的 Token 只算新确认归属的请求，已有用量不会重复计入。")}</small>}
  </div>;
}

function Source({ row, data, done }: { row: RecoveredSource; data: Snapshot; done: boolean }) {
  const [open, expand] = useState(false);
  const canOpen = !!row.accounts?.length;
  const name = row.platform === "codex" ? "Codex" : "Antigravity";
  const status = row.matched ? L("匹配 %@ 个账号", count(row.matched)) :
    row.issues.length ? L("未能完整读取") : row.found ? L("没有匹配的账号") : L("未发现本机记录");
  const explain = reason(row);
  const notes = [
    row.unmatched ? L("跳过 %@ 个未匹配账号", count(row.unmatched)) : "",
    row.conflicts > (row.revoked ?? 0) ? L("跳过 %@ 项冲突", count(row.conflicts - (row.revoked ?? 0))) : "",
    ...row.issues.map(issue),
  ].filter(Boolean);
  return <div className="cr-source">
    <button className="cr-line" type="button" disabled={!canOpen}
      aria-expanded={canOpen ? open : undefined} aria-controls={canOpen && open ? "cr-" + row.platform : undefined}
      onClick={() => expand(!open)}>
      <span className="cr-platform">
        <PlatformMark platform={row.platform}/>
        <span><strong>{name}{canOpen && <ChevronDown size={13}/>}</strong><small>{status}</small></span>
      </span>
      {[row.readings, row.requests, row.owners].map((n,i) =>
        <b key={i} data-new={n > 0}>{row.matched ? count(n) : "—"}</b>)}
    </button>
    {canOpen && open && <Breakdown row={row} data={data}/>}
    {explain && <small className="cr-explain">{explain}</small>}
    {!!row.revoked && <small className="cr-issue"><CircleAlert size={13}/>{done ?
      L("已撤回 %@ 条冲突归属，保留原始用量。", count(row.revoked)) :
      L("将撤回 %@ 条已被新证据推翻的补录归属，保留原始用量。", count(row.revoked))}</small>}
    {notes.length > 0 && <small className="cr-issue"><CircleAlert size={13}/>{notes.join(" · ")}</small>}
  </div>;
}

function Receipt({ report }: { report: Recovery }) {
  const last = report.lastChange;
  if (!last || report.applied && (report.added || report.revoked)) return null;
  const summary = [
    last.readings ? L("%@ 条采样", count(last.readings)) : "",
    last.requests ? L("%@ 条调用", count(last.requests)) : "",
    last.owners ? L("%@ 条归属", count(last.owners)) : "",
    last.tokens ? human(last.tokens) + " Tokens" : "",
    last.revoked ? L("撤回 %@ 条归属", count(last.revoked)) : "",
  ].filter(Boolean);
  return <small className="cr-receipt">
    <span>{last.automatic ? L("上次自动补录 %@", stamp(last.at,true)) : L("上次手动补录 %@", stamp(last.at,true))}</span>
    <span>{summary.join(" · ")}</span>
  </small>;
}

export default function CockpitRecovery({ data, close }: { data: Snapshot; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const started = useRef(false);
  const [report, setReport] = useState<Recovery | undefined>(() => recentPreview(data));
  const [editing, edit] = useState(false);
  const [saved, markSaved] = useState(false);
  const [saving, lock] = useState(false);
  const [sync, setSync] = useState<"pending" | "failed">();
  const review: Snapshot = sameScan(data, "30d") ?? data;
  const candidateCount = review.eligible?.length ?? 0;
  const canReview = !!(candidateCount || review.links?.length || review.linksInvalid);
  async function syncReview() {
    savePreview(data);
    markSaved(true);
    setSync("pending");
    try {
      await loadAccounts("7d");
      notifyAccountsChanged(true);
      setSync(undefined);
    } catch { setSync("failed"); }
  }
  function back() {
    if (saving || sync === "pending") return;
    edit(false);
    if (saved) {
      markSaved(false);
      setReport(undefined);
      void run("preview");
    }
  }
  const [pending, setPending] = useState<RecoveryStep>();
  const [failed, setFailed] = useState("");
  async function run(step: RecoveryStep) {
    if (pending) return;
    savePreview(data);
    setFailed("");
    setPending(step);
    try {
      const receipt = await perform(["recover", step]);
      const next = receipt?.reply.recovery;
      if (!receipt || receipt.failed || !next) {
        setFailed(receipt?.reply.error === "busy" ? issue("busy") : L("本次操作未完成，请稍后重试。"));
        return;
      }
      if (step === "preview") savePreview(data, next);
      setReport(prev => step === "on" || step === "off" ? { ...prev, ...next } : next);
    } catch { setFailed(L("本次操作未完成，请稍后重试。")); }
    finally { setPending(undefined); }
  }
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    if (!started.current && !report) {
      started.current = true;
      void run("preview");
    }
    return () => dialog.close();
  }, []);
  const rows = report?.platforms ?? [];
  const reading = pending === "preview";
  const applying = pending === "apply";
  const fixed = (!!pending && !reading) || saving || sync === "pending";
  const retract = !!report?.revoked;
  const gaps = (report?.added ?? 0) > 0 || retract;
  const done = report?.applied;
  const available = rows.some(row => row.matched > 0);
  const missing = rows.some(row => row.issues.length || row.conflicts);
  const existing = rows.reduce((n, row) => n + row.existing, 0);
  const result = applying ? L("正在复核并补录…") : reading ? L("正在比对本机记录…") :
    retract && !report?.added ? done ? L("已更新归属") : L("有归属需要纠正") :
    done && gaps ? L("已补录 %@ 项",count(report!.added!)) :
    gaps ? L("可补录 %@ 项",count(report!.added!)) :
    missing ? L("暂无可确认的缺失记录") :
    available ? L("没有需要补录的新记录") : rows.some(r=>r.found) ? L("请先添加对应的账号") : L("未发现 Cockpit 记录");
  return <dialog ref={ref} className="qq-dialog cr-dialog" aria-labelledby="cr-title"
    onCancel={e => {e.preventDefault(); if (!fixed) editing ? back() : close();}}
    onMouseDown={e => {if (!fixed && e.target === e.currentTarget) close();}}>
    {editing ? <div className="cr-review">
      <header><button type="button" className="cr-back" disabled={fixed} onClick={back}>
        <ArrowLeft size={15}/>{L("返回")}</button>
        <h2 id="cr-title">{L("核对未归属用量")}</h2>
        <button type="button" disabled={fixed} aria-label={L("关闭")} onClick={close}><X size={18}/></button>
      </header>
      <small>{L("本机用量")} · {stamp(review.since)} – {stamp(review.now,true)}</small>
      {sync === "failed" && <p className="cr-issue" role="alert">{L("读取最新用量失败，请刷新后再试。")}
        <button type="button" className="ql-button" onClick={syncReview}>{L("重新读取")}</button></p>}
      <AccountLinks data={review} busy={!!sync} refresh={syncReview} onSaving={lock}/>
      {!canReview && <p role="status">{L("当前没有需要确认的时段。")}</p>}
    </div> : <div className="cr-main">
      <header><h2 id="cr-title">{L("从 Cockpit 补录")}</h2>
        <button type="button" disabled={fixed} aria-label={L("关闭")} onClick={close}><X size={18}/></button>
      </header>
      <div className="cr-body">
      <p>{L("补回 QuotaLens 退出期间漏掉的记录。保留本机用量和手动归属。")}</p>
      <section className="cr-summary" aria-busy={reading || applying}>
        <div className="cr-title">
          <strong role="status" data-done={!!done && gaps}>
            {(reading || applying) ? <RefreshCw className="aq-spinning" size={15}/> :
              done && gaps ? <CheckCircle2 size={16}/> : null}
            {failed && !report ? L("比对未完成") : result}
          </strong>
          {report?.since && report.until && <small>{stamp(report.since,true)} – {stamp(report.until,true)}</small>}
        </div>
        {rows.length > 0 && <>
          <div className="cr-line cr-labels"><span>{L("平台")}</span><span>{L("额度采样")}</span>
            <span>{L("调用明细")}</span><span>{L("归属证据")}</span></div>
          {rows.map(row => <Source key={row.platform} row={row} data={data} done={!!done}/>)}
        </>}
        {existing > 0 && <div className="cr-skip">{L("已跳过 %@ 条已有记录",count(existing))}</div>}
      </section>
      {failed && <p className="cr-issue" role="alert">
        <CircleAlert size={15}/>{failed}</p>}
      <p className="cr-limit">{L("最多核对近 35 天。缺少账号证据的调用会保留为未归属，缺失的百分比不会推算。")}</p>
      {canReview && <button type="button" className="cr-manual" disabled={!!pending} onClick={() => edit(true)}>
        <Clock3 size={15}/><span>{L("核对 Codex 未归属用量")}</span>
        <small>{review.linksInvalid ? L("请先检查手动归属记录。") :
          candidateCount === 100 ? L("最近 100 个时段") :
          candidateCount ? L("%@ 个待确认时段", count(candidateCount)) : L("查看已补录时段")}</small>
        <ChevronRight size={15}/>
      </button>}
      <div className="cr-option">
        <span><strong id="cr-automatic">{L("启动时自动补录")}</strong>
          <small>{report?.lastRun ? L("上次检查 %@ · 补录 %@ 项",stamp(report.lastRun,true),count(report.lastAdded))
            : L("每次打开软件时检查一次，不需要启动 Cockpit。")}</small>
          {!!report?.lastIssues && !done && <small className="cr-issue">
            {L("上次有 %@ 项未能读取，请以本次比对为准。", count(report.lastIssues))}
          </small>}
        </span>
        <button type="button" role="switch" aria-labelledby="cr-automatic" className="qq-auto"
          disabled={!!pending || !report} aria-checked={!!report?.automatic} data-on={!!report?.automatic}
          onClick={() => run(report?.automatic ? "off" : "on")}><i aria-hidden="true"/></button>
      </div>
      {report && <Receipt report={report}/>}
      </div>
      <footer>
        <button type="button" className="ql-button cr-retry" disabled={!!pending} onClick={() => run("preview")}>
          <RefreshCw size={14}/>{L("重新比对")}</button>
        {gaps && !done && <button type="button" className="ql-button" disabled={fixed} onClick={close}>{L("取消")}</button>}
        {gaps && !done ? <button type="button" className="ql-button qq-primary cr-apply"
          disabled={!!pending || !!failed} onClick={() => run("apply")}>
          {applying ? L("正在补录…") : retract ? report?.added ? L("补录并纠正归属") : L("纠正归属") : L("仅补缺失记录")}</button> :
          <button type="button" className="ql-button qq-primary" disabled={fixed} onClick={close}>
            {done ? L("完成") : L("关闭")}</button>}
      </footer>
    </div>}
  </dialog>;
}
