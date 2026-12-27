import { useState } from "react";
import { Check } from "lucide-react";
import { positive, type Account, type AccountPrefs } from "../lib/accountUsage";
import { monthlyFee, validDay } from "../lib/billingCalendar";
import { accountName, accountPrefs, money, platforms } from "../lib/subscription";
import { L } from "../lib/i18n";
import { setPref } from "../lib/prefs";
import type { EditorTarget } from "./SubscriptionCalendar";

export function SubscriptionForm({ account, day, close }: { account: Account; day?: string; close: () => void }) {
  const prefs = accountPrefs(account);
  const [cycle, setCycle] = useState<"monthly" | "yearly">(prefs.cycle ?? "monthly");
  const [fee, setFee] = useState(prefs.fee ?? "");
  const [renewal, setRenewal] = useState(day || prefs.renewal || "");
  const [alias, setAlias] = useState(prefs.alias ?? "");
  const validAmount = !fee.trim() || positive(fee) != null;
  const valid = validAmount && (!renewal || validDay(renewal));
  const monthly = monthlyFee({ id: account.id, fee, cycle });
  const save = (changes: AccountPrefs) => {
    setPref("aq-v1-" + account.id, { ...accountPrefs(account), ...changes });
    close();
  };
  return <form className="billing-form" onSubmit={event => {
    event.preventDefault();
    if (valid) save({ alias: alias.trim(), fee: fee.trim(), cycle, renewal });
  }}>
    <label className="aq-field"><span>{L("账号备注")}</span>
      <input maxLength={32} autoComplete="off" value={alias} placeholder={account.label} onChange={e => setAlias(e.target.value)} />
    </label>
    <div className="billing-pair">
      <label className="aq-field"><span>{L("付费周期")}</span>
        <select value={cycle} onChange={e => setCycle(e.target.value === "yearly" ? "yearly" : "monthly")}>
          <option value="monthly">{L("按月")}</option><option value="yearly">{L("按年")}</option>
        </select>
      </label>
      <label className="aq-field"><span>{cycle === "yearly" ? L("实付年费（美元）") : L("实付月费（美元）")}</span>
        <input value={fee} inputMode="decimal" maxLength={14} aria-invalid={!validAmount} placeholder={L("按实际账单填写")}
          onChange={e => setFee(e.target.value)} />
      </label>
    </div>
    {!validAmount && <small role="alert">{L("请输入有效的正数")}</small>}
    {monthly != null && cycle === "yearly" && <div className="billing-normalized">{L("折合月费 %@", money(monthly))}</div>}
    <label className="aq-field"><span>{L("续费日期")}</span>
      <input type="date" value={renewal} min="1900-01-01" max="9998-12-31" onChange={e => setRenewal(e.target.value)} />
    </label>
    <p>{L("日期按付费周期重复。留空不提醒。记录仅保存在本机，不会扣费。")}</p>
    <div className="billing-save">
      <button type="button" className="billing-cancel" onClick={close}>{L("取消")}</button>
      <button className="aq-primary" disabled={!valid} type="submit"><Check size={16}/>{L("保存")}</button>
    </div>
  </form>;
}

export function SubscriptionEditor({ accounts, target, close }: {
  accounts: Account[]; target: EditorTarget; close: () => void;
}) {
  const [id, setId] = useState(target.id || accounts.find(a => !accountPrefs(a).renewal)?.id || accounts[0]?.id);
  const account = accounts.find(a => a.id === id);
  return <div className="billing-editor">
    <label className="aq-field"><span>{L("订阅账号")}</span>
      <select value={id} onChange={e => setId(e.target.value)}>
        {accounts.map(a => <option key={a.id} value={a.id}>{platforms[a.platform]} · {accountName(a)} · {a.plan} · {a.id.slice(0, 4)}</option>)}
      </select>
    </label>
    {account ? <SubscriptionForm key={id} account={account} day={target.day} close={close}/> : <p>{L("没有匹配的账号")}</p>}
  </div>;
}
