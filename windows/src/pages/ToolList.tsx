import { useEffect, useRef, useState } from "react";
import { Search, Settings2, X } from "lucide-react";
import { CARDS } from "../cards/registry";
import { cardLabel, type CardSpec } from "../cards/spec";
import { L } from "../lib/i18n";
import { rgba } from "../ui/theme";
import "./toolList.css";

type Props = {
  shown: CardSpec[]; visible: CardSpec[]; busy: boolean; failed: boolean;
  onClose: () => void; settings: () => void;
};

export default function ToolList({ shown, visible, busy, failed, onClose, settings }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [query, setQuery] = useState("");
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);
  const term = query.trim().toLowerCase();
  // Reuse the exact same classification as the card grid. Never query an
  // inactive provider or change its visibility just to list its name.
  const groups: [string, CardSpec[]][] = [
    [L("正在显示"), shown],
    [busy ? L("等待更新") : failed ? L("待确认") : L("暂无记录"), visible.filter(c => !shown.includes(c))],
    [L("已隐藏"), CARDS.filter(c => !visible.includes(c))],
  ];
  const results = groups.map(([title, specs]) => ({
    title, entries: specs.filter(c => !term || [cardLabel(c), c.id, ...(c.aliases?.() ?? [])]
      .some(alias => alias.toLowerCase().includes(term))),
  })).filter(g => g.entries.length);
  return <dialog ref={dialog} className="tl-dialog" aria-labelledby="tl-title"
    onCancel={e => { e.preventDefault(); onClose(); }}
    onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="tl-body">
      <header><h2 id="tl-title">{L("工具列表")}</h2>
        <button type="button" className="tl-x" aria-label={L("关闭")} onClick={onClose}><X size={17}/></button>
      </header>
      <label className="tl-find"><Search size={15} aria-hidden="true" />
        <input type="search" maxLength={72} aria-label={L("搜索工具")} placeholder={L("搜索工具")}
          value={query} onChange={e => setQuery(e.target.value)} />
      </label>
      <div className="tl-groups" tabIndex={0} role="region" aria-label={L("工具列表")}>
        {results.map(({ title, entries }) => <section key={title}>
          <h3>{title}<span>{entries.length}</span></h3>
          <ul>{entries.map(c => <li key={c.id}><i aria-hidden="true" style={{ backgroundColor: rgba(c.tint) }}/>{cardLabel(c)}</li>)}</ul>
        </section>)}
        {!results.length && <p role="status">{L("没有匹配的工具")}</p>}
      </div>
      <footer><span>{L("有记录且已启用的工具会自动显示。")}</span>
        <button type="button" onClick={settings}><Settings2 size={15}/>{L("显示设置")}</button>
      </footer>
    </div>
  </dialog>;
}
