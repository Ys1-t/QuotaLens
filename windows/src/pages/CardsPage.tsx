import { lazy, Suspense, useEffect } from "react";
import { LayoutGrid } from "lucide-react";
import { CARDS } from "../cards/registry";
import type { CardContext, CardSpec } from "../cards/spec";
import { sortedUsageCards } from "../lib/cardOrder";
import { getPref, usePrefsVersion } from "../lib/prefs";
import { L } from "../lib/i18n";
import { loadQuotaDetail, useQuotaDetail } from "../lib/quotaDetail";
import { rangeLabel, useUsageStore } from "../lib/store";
import { DISPLAY_RANGES, type RangeKey } from "../lib/types";
import { isQuickSurface, openMainWindow } from "../lib/surface";
import { Icon } from "../ui/Icon";
import { Card, CardHeadTrailing } from "../ui/kit";
import { fill, fs, rgba, T } from "../ui/theme";
import type { Copy } from "../App";

const ToolList = lazy(() => import("./ToolList"));
const ToolTokenTrends = lazy(() => import("./ToolTokenTrends"));

function Loading() {
  return <div className="page-loading" role="status"><span className="spinner" /><span>{L("加载中…")}</span></div>;
}

function SegmentedTabs({ value, onChange }: { value: RangeKey; onChange: (k: RangeKey) => void }) {
  return (
    <div className="segmented" style={{ background: fill(0.06) }}>
      {DISPLAY_RANGES.map((key) => (
        <button key={key} className={`segment${key === value ? " on" : ""}`} style={{ fontSize: fs(12) }} onClick={() => onChange(key)}>
          {rangeLabel(key)}
        </button>
      ))}
    </div>
  );
}

/** 卡头右侧的「复制此工具用量图」（Mac 版 cardCopyButton）。 */
function CardCopyButton({ spec, range, copy }: { spec: CardSpec; range: RangeKey; copy: Copy }) {
  const { usage, lastUpdated } = useUsageStore();
  const done = copy.state.tool === spec.id;
  const onClick = async () => {
    const { copySingleToolImage, currentShareVisibility } = await import("../lib/share");
    let targetRange = range;
    if (spec.id === "grok-bot" && usage) {
      const { grokBotDisplay } = await import("../cards/grok");
      targetRange = grokBotDisplay(usage, range).key;
    }
    if (usage && (await copySingleToolImage(spec.id, usage, targetRange, currentShareVisibility(), lastUpdated))) copy.markTool(spec.id);
  };
  return (
    <button
      className="plain"
      title={done ? L("已复制图片") : L("复制此工具用量图")}
      onClick={onClick}
      style={{
        width: 22,
        height: 22,
        borderRadius: 11,
        flex: "none",
        display: "grid",
        placeItems: "center",
        background: fill(done ? 0.1 : 0.06),
        color: done ? rgba(spec.tint) : T.tertiary,
      }}
    >
      <Icon name={done ? "checkmark" : "photo.on.rectangle"} size={fs(10)} strokeWidth={2.6} />
    </button>
  );
}

export default function CardsPage({ range, setRange, copy, closeList, settings }: {
  range: RangeKey; setRange: (k: RangeKey) => void; copy: Copy; closeList?: () => void; settings: () => void;
}) {
  const { usage, error, refreshing, previewing, refresh } = useUsageStore();
  const detail = useQuotaDetail();
  const prefsVersion = usePrefsVersion();
  useEffect(() => {
    // 首批完整用量到达后再读周期缓存和统计，共用刷新去重，不阻塞首屏或预览。
    if (usage && !refreshing && !previewing &&
        ((getPref("showClaude", true) && usage.claude.q7 != null) ||
         (getPref("showCodex", true) && usage.codex.pw != null) ||
         (getPref("showGrok", true) && usage.grok?.pct != null))) loadQuotaDetail(false, isQuickSurface);
  }, [usage, refreshing, previewing, prefsVersion]);
  const ctx: CardContext | null = usage &&
    { usage, range, rangeLabel: rangeLabel(range), refreshing, previewing, pref: getPref, quotaDetail: detail.payload };
  const visible = CARDS.filter((spec) => getPref(spec.visibleKey, spec.visibleDefault));
  const ordered = ctx ? sortedUsageCards(visible.filter(spec => safe(() => spec.active(ctx), false)), ctx.usage, range) : [];
  const loading = refreshing || previewing || (!usage && !error);
  const render = (spec: CardSpec, ctx: CardContext) => (
    <Card key={spec.id} tint={spec.tint}>
      <CardHeadTrailing.Provider
        value={safe(() => spec.copyable?.(ctx) ?? true, false) ? <CardCopyButton spec={spec} range={range} copy={copy} /> : null}
      >
        {safe(() => spec.render(ctx), <span style={{ color: T.tertiary, fontSize: fs(10) }}>{L("暂无数据")}</span>)}
      </CardHeadTrailing.Provider>
    </Card>
  );
  return (
    <>
      <SegmentedTabs value={range} onChange={setRange} />
      {!isQuickSurface && ctx && ordered.length > 0 && <Suspense fallback={null}>
        <ToolTokenTrends cards={ordered} usage={ctx.usage} range={range} busy={!!(refreshing || previewing)} />
      </Suspense>}
      {ctx && ordered.length ? <div className={ordered.length === 1 ? "grid one" : "grid"}>{ordered.map(spec => render(spec, ctx))}</div>
        : loading && visible.length > 0 ? <Loading /> : (
          <section className="ql-tools-empty" role="status">
            <LayoutGrid size={23} aria-hidden="true" />
            <strong>{!visible.length ? L("所有工具卡片已隐藏") : error ? L("工具用量更新失败") : L("暂无工具用量")}</strong>
            <span>{!visible.length ? L("在设置中选择要显示的工具。") :
              error ? L("请稍后重试，或在设置中查看诊断。") : L("使用工具后刷新，有记录的卡片会自动出现。")}</span>
            {error && visible.length > 0 && <details><summary>{L("错误详情")}</summary>{error}</details>}
            <div>{visible.length > 0 && !isQuickSurface &&
              <button type="button" onClick={refresh}>{L("刷新")}</button>}
              <button type="button" onClick={() => isQuickSurface ? void openMainWindow(range) : settings()}>
                {isQuickSurface ? L("打开主窗口") : L("显示设置")}</button>
            </div>
          </section>
        )}
      {closeList && <Suspense fallback={null}>
        <ToolList shown={ordered} visible={visible} busy={loading} failed={!!error} onClose={closeList} settings={settings} />
      </Suspense>}
    </>
  );
}

function safe<T>(fn: () => T, fallback: T): T {
  try {
    return fn();
  } catch (err) {
    console.error(err);
    return fallback;
  }
}
