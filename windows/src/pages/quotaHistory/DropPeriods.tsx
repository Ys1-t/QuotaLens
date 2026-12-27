import { ChartColumn, Info, Minimize2 } from "lucide-react";
import { credits } from "../../lib/fmt";
import { L } from "../../lib/i18n";
import { percent } from "../../lib/subscription";
import { axisDate, hhmm } from "./chartKit";
import type { BucketStep, PeriodDrop } from "./consumption";

function stepLabel(step: BucketStep) {
  if (step === 86400) return L("按天");
  if (step === 3600) return L("按小时");
  return L("每 %@ 分钟", step / 60);
}

export function rangeName(bin: PeriodDrop) {
  const day = axisDate(bin.start);
  const end = axisDate(bin.end) === day ? hhmm(bin.end) : "24:00";
  return day + " · " + hhmm(bin.start) + " – " + end;
}

const points = (value: number) => L("%@ 个百分点", credits(value));

type Props = {
  bins: PeriodDrop[]; peak?: PeriodDrop; step: BucketStep; width: number;
  active?: PeriodDrop; preview: (key?: number) => void; zoom: (key?: number) => void;
  hovered?: PeriodDrop;
};

export function DropPeriods({ bins, peak, step, width, active, preview, zoom, hovered }: Props) {
  if (!bins.some(b => b.pairs > 0)) return <div className="qt-no-drop">{L("还没有可比较的相邻读数。")}</div>;
  if (!peak) return <div className="qt-no-drop">{L("当前时间范围内还没有检测到额度下降")}</div>;
  const shown = hovered ?? active ?? peak;
  const cellWidth = width > 680 ? (width - 290) / bins.length : width / bins.length;
  const spacing = Math.max(1, Math.ceil(53 / Math.max(1, cellWidth)));
  const help = L("按后一次采样时间统计相邻读数的降幅，单位为百分点。跳过重置、异常波动和过长间隔。横线表示缺少可比较的读数。");
  return <div className="qt-usage" onMouseLeave={() => preview()}>
    <section className="qt-distribution">
      <header>
        <strong>{L("时段消耗")}</strong>
        <span>{stepLabel(step)} · {L("百分点")}</span>
        <button type="button" className="qt-info" aria-label={help}>
          <Info size={14}/><span role="tooltip">{help}</span>
        </button>
        {active
          ? <button type="button" className="qt-return" onClick={() => { zoom(); preview(); }}>
            <Minimize2 size={13}/>{L("返回全图")}
          </button>
          : <small>{L("点击柱形放大曲线")}</small>}
      </header>
      <div className="qt-bins" role="group" aria-label={L("时段消耗")}>
        {bins.map((bin, index) => {
          const title = rangeName(bin) + " · " + (bin.pairs ? points(bin.drop) : L("无可比读数"));
          const current = shown === bin, showNumber = cellWidth > 37 || current;
          const top = bin.drop > 0 ? Math.max(5, 100 * bin.drop / peak.drop) : 0;
          return <button key={bin.key} type="button" className="qt-bin" aria-label={title}
            data-period-start={bin.key} data-emphasis={current} data-peak={bin === peak}
            aria-pressed={active === bin} disabled={!bin.pairs}
            onMouseEnter={() => preview(bin.key)} onFocus={() => preview(bin.key)} onBlur={() => preview()}
            onClick={() => { zoom(active === bin ? undefined : bin.key); preview(); }}
            onKeyDown={event => {
              if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
              const delta = event.key === "ArrowLeft" ? -1 : 1;
              let next = index + delta;
              while (bins[next] && !bins[next].pairs) next += delta;
              const button = event.currentTarget.parentElement?.children[next] as HTMLButtonElement | undefined;
              if (button) { button.focus(); event.preventDefault(); }
            }}>
            <span className="qt-bar-space">
              <i style={{ height: top + "%" }}>
                {(showNumber || !bin.pairs) && <b>{bin.pairs ? credits(bin.drop) : "—"}</b>}
              </i>
            </span>
            <span className="qt-bin-label">{index % spacing === 0
              ? (step === 86400 ? axisDate(bin.key) : hhmm(bin.start)) : ""}</span>
          </button>;
        })}
      </div>
    </section>
    <aside className="qt-insight" aria-live="polite">
      <div><ChartColumn size={15} />{shown === peak ? L("降幅最大") : L("所选时段")}</div>
      <time>{rangeName(shown)}</time>
      <strong>{credits(shown.drop)} <small>{L("个百分点")}</small></strong>
      <span>{shown.changes === 1 && shown.largest
        ? percent(shown.largest.before.remaining) + " → " + percent(shown.largest.after.remaining)
        : L("%@ 次下降", shown.changes)} · {L("%@ 个采样点", shown.count)}</span>
    </aside>
  </div>;
}
