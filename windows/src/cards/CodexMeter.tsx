import { lazy, Suspense, useState } from "react";
import { ChevronRight, ListChecks } from "lucide-react";
import { codexBilling } from "../lib/codexBilling";
import { grouped } from "../lib/fmt";
import { L } from "../lib/i18n";
import { money } from "../lib/subscription";
import type { CodexRange, RangeKey } from "../lib/types";
import "./codexMeter.css";

const Audit = lazy(() => import("./UsageAudit"));

export function CodexMeter({ stats, range, label }: { stats: CodexRange; range: RangeKey; label: string }) {
  const [show, open] = useState(false);
  const bill = codexBilling(stats);
  const tokens = stats.in + stats.cached + stats.out;
  return <div className="cm-area">
    <details>
      <summary><ChevronRight size={13} />{L("计价明细")}
        {bill && <span>{bill.fast ? L("加速 %@ 次", grouped(bill.fast)) : L("%@ 次请求", grouped(bill.requests))}</span>}
      </summary>
      <div className="cm-prices">
        <div><span>{L("按记录档位")}</span><strong>{money(stats.cost)}</strong></div>
        <div><span>{L("同量按标准短上下文价")}</span><strong>{money(bill?.base)}</strong></div>
        {bill ? <p>{L("共 %@ 次请求，含加速 %@ 次、长上下文 %@ 次。两类可重叠。", grouped(bill.requests), grouped(bill.fast), grouped(bill.long))}</p> :
          <p>{L("部分记录缺少档位或可核对的单价，暂不计算标准价对照。")}</p>}
        <p>{L("估值按模型单价折算，缓存只计一次，输出已含推理。订阅余量以账号读数为准。")}</p>
      </div>
    </details>
    {range !== "all" && <button className="plain cm-check" type="button" aria-haspopup="dialog" onClick={() => open(true)}>
      <ListChecks size={14} />{L("本机对账")}</button>}
    {show && <Suspense fallback={<span role="status">{L("正在读取…")}</span>}>
      <Audit range={range} label={label} tokens={tokens} close={() => open(false)} />
    </Suspense>}
  </div>;
}
