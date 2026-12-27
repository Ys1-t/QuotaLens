import { useMemo, useState } from "react";
import { ArrowDownWideNarrow, Clock3, Undo2 } from "lucide-react";
import { useAccountDisplay } from "../lib/accountDisplay";
import { invalidateAccounts, linkIssue, localDateTime, slotSummary, type Account, type AccountPrefs, type Link, type Snapshot, type TimeSlot } from "../lib/accountUsage";
import { inTauri } from "../lib/collector";
import { grouped, human } from "../lib/fmt";
import { money } from "../lib/subscription";
import { L } from "../lib/i18n";
import { readTokeiFile, writeTokeiFile } from "../lib/native";
import { getPref } from "../lib/prefs";

const FILE = "account-links.json";
const showTime = (epoch: number) => localDateTime(epoch).slice(5).replace("T", " ");
function slotText({ start, end }: TimeSlot) {
  const a = showTime(start), b = showTime(end);
  return a + " – " + (a.slice(0, 5) === b.slice(0, 5) ? b.slice(6) : b);
}
function nameOf(a: Account) {
  const alias = getPref<AccountPrefs>("aq-v1-" + a.id, {}).alias;
  return (alias || a.label) + " · " + a.plan + " · " + a.id.slice(0, 4);
}
const plain = ({ id, start, end }: Link) => ({ id, start, end });

export default function AccountLinks({ data, busy, refresh, onSaving }: {
  data: Snapshot; busy: boolean; refresh: () => void; onSaving?: (value: boolean) => void;
}) {
  const [owner, choose] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const { hidden } = useAccountDisplay();
  const [largeFirst, setLargeFirst] = useState(false);
  const accounts = data.accounts.filter(a => a.platform === "codex" && !a.pendingLogin && !hidden.has(a.id));
  const suggestions = data.eligible ?? [];
  // Sort only the options. The selected interval is identified by timestamps
  // and must not silently change when another usage scan arrives.
  const slots = useMemo(() => {
    const options = (data.eligible ?? []).map((s, i) => {
      const summary = data.slotUsage?.[String(s.start)];
      const tokens = summary && summary.end === s.end && summary.requests === s.requests ? summary.tokens : undefined;
      return { ...s, i, tokens };
    });
    return largeFirst ? options.sort((a,b) => (b.tokens ?? -1) - (a.tokens ?? -1)) : options;
  }, [data.eligible, data.slotUsage, largeFirst]);
  const records = data.links ?? [];
  const start = Date.parse(from) / 1000, end = Date.parse(to) / 1000;
  const selected = suggestions.findIndex(s => s.start === start && s.end === end);
  const summary = slotSummary(data, start, end);
  const draft = { id: owner, start, end };
  const issue = hidden.has(owner) ? "account" : linkIssue(draft, data);
  const errors = {
    limit: L("已达到 128 条上限，请先撤销不再需要的时段。"),
    time: L("请填写所选日期范围内的过去时段，结束时间须晚于开始时间。"),
    overlap: L("这段时间与已补录的时段重叠。"),
    created: L("开始时间早于该账号的登记时间。"),
    empty: L("这段时间没有可补录的请求。"),
    account: L("请选择使用这段额度的账号"),
  };
  function selectSlot(index: string) {
    const item = index ? suggestions[Number(index)] : undefined;
    choose("");
    setFrom(item ? localDateTime(item.start) : "");
    setTo(item ? localDateTime(item.end) : "");
    setMessage("");
  }
  async function commit(remove?: number) {
    if (saving || busy || data.linksInvalid || (remove == null && issue)) return;
    setSaving(true);
    onSaving?.(true);
    setMessage("");
    try {
      if (!inTauri) { setMessage(L("请在桌面版中保存时段。")); return; }
      const existing = await readTokeiFile(FILE);
      const saved = existing === null ? [] : JSON.parse(existing.replace(/^\uFEFF/, ""));
      if (!Array.isArray(saved) || saved.some(x => !x || Object.keys(x).length !== 3)
          || JSON.stringify(saved.map(plain)) !== JSON.stringify(records.map(plain))) {
        setMessage(L("记录已发生变化，请刷新后再试。"));
        refresh();
        return;
      }
      const next = records.map(plain);
      if (remove == null) next.push(draft);
      else next.splice(remove, 1);
      await writeTokeiFile(FILE, JSON.stringify(next));
      invalidateAccounts();
      selectSlot("-1");
      setMessage(remove == null ? L("已保存到本机。") : L("已撤销这条补录。"));
      refresh();
    } catch {
      setMessage(L("保存失败，请检查本地记录后重试。"));
    } finally { setSaving(false); onSaving?.(false); }
  }
  if (data.linksInvalid) return <p role="alert" className="aq-alert">{L("手动归属记录异常，已保留原文件并暂停补录。")}</p>;
  if (!suggestions.length && !records.length) return null;
  return <section className="aq-links">
    <h3><Clock3 size={16}/>{L("按时段补录 Codex")}</h3>
    <p>{L("仅当你确定该时段默认实例只用了一个账号时才补录。只处理缺少账号证据的请求，跳过切号边界和冲突记录。")}</p>
    {suggestions.length > 0 && <form aria-busy={saving} onSubmit={e => { e.preventDefault(); void commit(); }}>
      <div className="aq-slot-sort">
        <span>{L("待确认时段")} · {grouped(slots.length)}</span>
        {slots.length > 1 && slots.some(s => s.tokens != null) && <button type="button" aria-pressed={largeFirst}
          onClick={() => setLargeFirst(b => !b)}><ArrowDownWideNarrow size={14}/>{L("Token 多的优先")}</button>}
      </div>
      <label className="aq-field">
        <select aria-label={L("待确认时段")} disabled={busy || saving} value={String(selected)} onChange={e => selectSlot(e.target.value)}>
          <option value="-1">{L("选择时段或手动填写时间")}</option>
          {slots.map(s => <option value={s.i} key={s.start}>{slotText(s)} · {L("%@ 次请求", grouped(s.requests))}
            {s.tokens != null ? " · " + human(s.tokens) + " Tokens" : ""}</option>)}
        </select>
      </label>
      {summary && <div className="aq-slot-info" role="status">
        <div><b title={grouped(summary.tokens)}>{human(summary.tokens)} Tokens</b>
          <span>{L("%@ 次请求", grouped(summary.requests))}</span>
          <span>{summary.cost == null ? L("%@ 次请求缺少定价", grouped(summary.unknown)) :
            L("API 估价约 %@", money(summary.cost))}</span>
        </div>
        {summary.models.map(m => <div key={m.model}>
          <span>{m.model}</span><b title={grouped(m.tokens)}>{human(m.tokens)}</b>
        </div>)}
        {summary.otherModels > 0 && <small>{L("另有 %@ 个模型，已计入总量", grouped(summary.otherModels))}</small>}
      </div>}
      <div className="aq-link-range">
        <label className="aq-field"><span>{L("开始时间（含）")}</span>
          <input disabled={busy || saving} type="datetime-local" step="1" value={from} min={localDateTime(data.since)}
            max={localDateTime(data.now)} onChange={e => { setFrom(e.target.value); setMessage(""); }} />
        </label>
        <label className="aq-field"><span>{L("结束时间（不含）")}</span>
          <input disabled={busy || saving} type="datetime-local" step="1" value={to} min={localDateTime(data.since)}
            max={localDateTime(data.now + 1)} onChange={e => { setTo(e.target.value); setMessage(""); }} />
        </label>
      </div>
      <label className="aq-field"><span>{L("归属账号")}</span>
        <select disabled={busy || saving} value={owner} onChange={e => { choose(e.target.value); setMessage(""); }}>
          <option value="">{errors.account}</option>
          {accounts.map(a => <option key={a.id} value={a.id}>{nameOf(a)}</option>)}
        </select>
      </label>
      <div className="aq-link-save">
        <span>{issue && (issue === "limit" || (from && to && issue !== "account")) ? errors[issue] : L("按本机时间计算，补录后可撤销。")}</span>
        <button type="submit" className="aq-primary" disabled={busy || saving || !!issue}>{L("确认归属")}</button>
      </div>
    </form>}
    {message && <p role="status">{message}</p>}
    {records.length > 0 && <div className="aq-saved">
      <h3>{L("已补录的时段")}</h3>
      {records.map((r, i) => {
        const account = accounts.find(a => a.id === r.id);
        return <div key={r.start}>
          <span>{hidden.has(r.id) ? L("已隐藏账号") + " · " + r.id.slice(0,4) : account ? nameOf(account) : L("账号已移除")}<small>{slotText(r)} · {L("本次筛选命中 %@ 条", grouped(r.requests))}</small></span>
          <button disabled={busy || saving} onClick={() => void commit(i)}><Undo2 size={14}/>{L("撤销补录")}</button>
        </div>;
      })}
    </div>}
  </section>;
}
