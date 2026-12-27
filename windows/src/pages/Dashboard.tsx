// 数据面板（Mac 版 DashboardView）：回顾、模型用量、账号 Provider 模型、项目排行、活跃热力。
// 五个自然时段由 `--dashboard --periods` 一次返回。固定年份的回顾有独立入口。
import { useEffect, useState } from "react";
import { localDay } from "../lib/billingCalendar";
import { isForeground } from "../lib/desktopBackground";
import { L } from "../lib/i18n";
import { usePrefsVersion } from "../lib/prefs";
import { useUsageStore } from "../lib/store";
import { getRange, type TokenModelStat, type TokenUsageRange, type Usage } from "../lib/types";
import { HeatmapSection } from "./dashboard/Heatmap";
import { cachedDashboard, dashboardFailed, loadDashboard, useDashboardVersion } from "./dashboard/repository";
import { ModelSection, ProjectsSection, ProviderModelSection } from "./dashboard/Sections";
import { DashboardStyles } from "./dashboard/styles";
import { rangeKeyFor, type ModelCost, type WrappedPeriod } from "./dashboard/types";
import { PeriodPicker, WrappedView } from "./dashboard/Wrapped";
import YearEntry, { type OpenYear } from "./dashboard/year/Entry";

/**
 * Grok Bot 的模型行跟着面板的额度数据走（usage.grok_bot.quota.usage），与额度卡片保持一致；
 * 拿不到账号用量时退回 `--dashboard` 自带的 grok_bot 行（grokBotModelsForCurrentScope）。
 */
function grokBotModels(usage: Usage | null, period: WrappedPeriod, base: ModelCost[]): ModelCost[] {
  const ranges = usage?.grok_bot?.quota?.usage?.ranges;
  if (!ranges) return base.filter((m) => m.tool === "grok_bot");
  const range = getRange<TokenUsageRange>(ranges, rangeKeyFor(period), {});
  return (range.models ?? []).map((model: TokenModelStat) => {
    const input = model.in ?? 0;
    const out = model.out ?? 0;
    const cr = model.cr ?? 0;
    const cw = model.cw ?? 0;
    const reason = model.reason ?? 0;
    const tokens = model.tokens ?? input + out + cr + cw + reason;
    const outputThousands = out / 1_000;
    return {
      name: model.name,
      cost: model.cost ?? 0,
      tool: "grok_bot",
      in: input,
      out,
      cr,
      cw,
      reason,
      tokens,
      cost_per_k: outputThousands > 0 ? (model.cost ?? 0) / outputThousands : 0,
      out_ratio: tokens > 0 ? (out / tokens) * 100 : 0,
    };
  });
}

export default function DashboardPage({ onOpenYear }: { onOpenYear: OpenYear }) {
  const { usage, updatedAt, refreshing, previewing } = useUsageStore();
  usePrefsVersion();
  useDashboardVersion();
  const [period, setPeriod] = useState<WrappedPeriod>("all");
  const [visibleDay, setVisibleDay] = useState("");
  const [attempt, retry] = useState(0);

  // 托盘隐藏、切页期间不预热。跨午夜或从睡眠恢复时重新核对本地自然日。
  useEffect(() => {
    let timer: number | undefined;
    function check() {
      window.clearTimeout(timer);
      const now = new Date();
      const visible = isForeground();
      setVisibleDay(visible ? localDay(now) : "");
      if (visible) timer = window.setTimeout(check, now.setHours(24, 0, 0, 0) - Date.now());
    }
    check();
    window.addEventListener("focus", check);
    window.addEventListener("quotalens:visibility", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", check);
      window.removeEventListener("quotalens:visibility", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, []);

  // 等主刷新写完 Provider 的模型天数再读，跳过中间预览。时段切换无需请求。
  useEffect(() => {
    if (!visibleDay) return;
    const controller = new AbortController();
    void loadDashboard({ updatedAt, refreshing, previewing }, controller.signal);
    return () => controller.abort();
  }, [updatedAt, refreshing, previewing, visibleDay, attempt]);

  const base = cachedDashboard(period);
  const failed = dashboardFailed();
  const providerModels = (base?.provider_models ?? []).filter((m) => m.tool !== "grok_bot");
  const models = base ? base.models.filter((m) => m.tool !== "grok_bot").concat(grokBotModels(usage, period, base.models)) : [];
  const daily = base?.daily ?? [];
  // The heatmap has its own range. A short review must not erase older
  // months from the same cached report.
  const heatDays = cachedDashboard("all")?.daily;
  const wrapped = base?.wrapped;
  const showProjects = !!wrapped && daily.length > 0 && (wrapped.projects.length > 0 ||
    (wrapped.total_tokens > 0 && wrapped.project_tokens != null));

  return (
    <div className="dash-layout">
      <DashboardStyles />
      {failed && (
        <div role="alert" style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {L("加载失败")}
          <button onClick={() => retry(n => n + 1)}>{L("重试")}</button>
        </div>
      )}
      {!!heatDays?.length && <div className="dash-surface"><HeatmapSection daily={heatDays} /></div>}
      <YearEntry open={onOpenYear} known={base?.wrapped_years} />
      {wrapped && wrapped.total_tokens > 0 ? <WrappedView data={wrapped} period={period} onPeriodChange={setPeriod} /> : (
        <div className="dash-surface">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 5 }}>
            <strong>{L("回顾")}</strong>
            <PeriodPicker period={period} onChange={setPeriod} />
          </div>
          {(!failed || base) && (
            <div role="status" style={{ height: 120, display: "grid", placeItems: "center" }}>
              {base ? L("暂无用量") : <span className="spinner" aria-label={L("加载中…")} />}
            </div>
          )}
        </div>
      )}
      {wrapped && (models.length > 0 || providerModels.length > 0 || showProjects) && (
        <div className="dash-panels">
          {models.length > 0 && <ModelSection models={models} />}
          {providerModels.length > 0 && <ProviderModelSection models={providerModels} />}
          {showProjects && <ProjectsSection report={wrapped} />}
        </div>
      )}
    </div>
  );
}
