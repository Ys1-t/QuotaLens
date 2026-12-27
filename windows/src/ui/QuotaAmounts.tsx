import { L } from "../lib/i18n";
import { money, spentMoney } from "../lib/subscription";
import "./quotaAmounts.css";

export type Amounts = { full: number | null; spent: number | null; left: number | null };

export function QuotaAmounts({ value, method, reason }: { value?: Amounts | null; method?: string; reason?: string }) {
  if (!value || value.full == null || value.spent == null || value.left == null) {
    return <div className="qa-reason">{reason || L("等待足够的同周期样本")}</div>;
  }
  return <div className="qa-amounts" title={method ?? L("按样本估算")}>
    <span>{L("满额估值")}<strong>{money(value.full)}</strong></span>
    <span>{L("已用估值")}<strong>{spentMoney(value)}</strong></span>
    <span>{L("剩余估值")}<strong>{money(value.left)}</strong></span>
  </div>;
}
