import { useId, useRef, useState } from "react";
import { CheckCircle2, Download, X } from "lucide-react";
import type { ExportInput, ExportKind } from "../lib/accountExport";
import { exportableAccounts } from "../lib/accountDisplay";
import { L } from "../lib/i18n";
import "./accountExport.css";

export default function AccountExport(props: ExportInput & { usageOnly?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  const initial = props.usageOnly ? "usage" : "quota";
  const [kind, setKind] = useState<ExportKind>(initial);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [saved, setSaved] = useState<string | null>();
  const rows = exportableAccounts(props.accounts);
  const models = rows.reduce((n, a) => n + a.models.length, 0);
  const empty = !rows.length || (kind === "usage" && !models);
  const close = () => { if (!saving) dialog.current?.close(); };
  const open = () => {
    setFailed(false);
    setSaved(undefined);
    setKind(initial);
    dialog.current?.showModal();
  };
  const save = async () => {
    if (empty || saving) return;
    setFailed(false);
    setSaving(true);
    try {
      const { saveAccountCsv } = await import("../lib/accountExport");
      setSaved(await saveAccountCsv(kind, props));
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  };
  const title = props.usageOnly ? L("导出时段明细") : L("导出 CSV");
  return <>
    <button type="button" className="aq-export-open" aria-label={title} aria-haspopup="dialog" disabled={!rows.length}
      title={rows.length ? title : L("当前筛选下没有已核实的账号")} onClick={open}>
      <Download size={14} aria-hidden/>{!props.usageOnly && title}
    </button>
    <dialog className="aq-sheet aq-modal aq-export" aria-busy={saving} aria-labelledby={id} ref={dialog}
      onCancel={event => { if (saving) event.preventDefault(); }}
      onMouseDown={event => { if (event.target === event.currentTarget) close(); }}>
      <div className="aq-sheet-body">
        <div className="aq-sheet-heading">
          <h2 id={id}>{title}</h2>
          <button type="button" disabled={saving} aria-label={L("关闭")} onClick={close}><X size={18}/></button>
        </div>
        <div className="aq-sheet-scroll">
          {saved !== undefined ? <>
            <div role="status" className="aq-export-success"><CheckCircle2 size={18} aria-hidden/>
              {saved ? L("CSV 已保存到本机") : L("已发起 CSV 下载")}</div>
            {saved && <p className="aq-export-path">{saved}</p>}
            <div className="billing-save"><button type="button" className="aq-primary" onClick={close}>{L("完成")}</button></div>
          </> : <>
            <p>{L("当前筛选内的 %@ 个已核实账号", String(rows.length))}</p>
            {!props.usageOnly && <label className="aq-export-choice">
              <input type="radio" name={id} checked={kind === "quota"} disabled={saving}
                onChange={() => setKind("quota")}/>
              <span><strong>{L("账号与额度窗口")}</strong>
                {L("最新快照，每个窗口一行。月费只列一次，过期读数留空。")}</span>
            </label>}
            <label className="aq-export-choice">
              {!props.usageOnly && <input type="radio" name={id} checked={kind === "usage"} disabled={saving || !models}
                onChange={() => setKind("usage")}/>}
              <span><strong>{L("账号与模型")} · {props.range}</strong>
                {models ? L("按模型列出请求、Token 和 API 等值，未知单价留空。") : L("这段时间没有已归属的模型用量。")}</span>
            </label>
            <p className="aq-export-note">{L("仅使用账号短码。排除隐藏、待核验账号和未归属用量。")}</p>
            {failed && <p role="alert">{L("CSV 保存失败，请检查保存位置是否可写。")}</p>}
            <div className="billing-save">
              <button type="button" className="billing-cancel" disabled={saving} onClick={close}>{L("取消")}</button>
              <button type="button" className="aq-primary" disabled={saving || empty} onClick={save}>
                <Download size={15} aria-hidden/>{saving ? L("正在保存…") : title}
              </button>
            </div>
          </>}
        </div>
      </div>
    </dialog>
  </>;
}
