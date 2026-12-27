// 账号额度使用独立的账号、窗口采样。原生工具快照保留周期、模型活动和长期账本。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accountCurves, hasReadings, pickCurveAccount, pickCurvePool, type CurveAccount } from "../lib/accountCurve";
import { displayReport, isCommittedRefresh, loadAccounts, recentReport, sameScan, type Snapshot } from "../lib/accountUsage";
import { subtotal } from "../lib/subscription";
import { L } from "../lib/i18n";
import { usePrefsVersion } from "../lib/prefs";
import { displayAccounts, useAccountDisplay } from "../lib/accountDisplay";
import { isForeground } from "../lib/desktopBackground";
import { isQuickSurface } from "../lib/surface";
import type { ProviderQuotaStat } from "../cards/providerQuota";
import { accountHistory, historyAccountID, historyAccountIDs, useQuotaHistory, type QuotaHistoryPoint } from "../lib/quotaHistory";
import { useUsageStore } from "../lib/store";
import { Card, HStack, VStack } from "../ui/kit";
import { fs, T } from "../ui/theme";
import { dayKey, quotaSelect } from "./quotaHistory/chartKit";
import { AccountCurve } from "./quotaHistory/AccountCurve";
import { CycleSection } from "./quotaHistory/CycleSection";
import {
  ActivitySection,
  ChangesSection,
  DailyConsumptionSection,
  DailyTokensSection,
  QuotaEmptyState,
  QuotaSummary,
  seriesColor,
  toolTint,
} from "./quotaHistory/curveSections";
import { loadQuotaDetail, useQuotaDetail, type QuotaDailyPoint } from "./quotaHistory/detail";
import { ANTIGRAVITY_WINDOWS, dailyConsumption, nativeChoices, recentQuotaProjection, QUOTA_HISTORY_TOOLS, type QuotaHistoryTool } from "./quotaHistory/projection";
import { QuotaHistoryChart } from "./quotaHistory/QuotaChart";

/** 跨度（小时）。 */
type QuotaHistorySpan = 1 | 6 | 24 | 168 | 720 | 8760;

const SPANS: QuotaHistorySpan[] = [1, 6, 24, 168, 720, 8760];

/** Keep short histories legible without dropping any readings. An explicit range always wins. */
export function curveSpan(now: number, oldest?: number): QuotaHistorySpan {
  if (oldest == null) return 168;
  return SPANS.find(hours => hours <= 168 && now - oldest <= hours * 3600) ?? 168;
}

function spanLabel(span: QuotaHistorySpan): string {
  switch (span) {
    case 1:
      return "1h";
    case 6:
      return "6h";
    case 24:
      return "24h";
    case 168:
      return L("1周");
    case 720:
      return L("1月");
    default:
      return L("1年");
  }
}

function axisStride(span: QuotaHistorySpan): number {
  switch (span) {
    case 1:
      return 0.25;
    case 6:
      return 1;
    case 24:
      return 6;
    default:
      return 24;
  }
}

/** 额度% 快照只留 7 天，再长的跨度没有曲线可画，改用账本里的每日消耗。 */
const showsDailyTokens = (span: QuotaHistorySpan) => span === 720 || span === 8760;
const spanDays = (span: QuotaHistorySpan) => Math.max(Math.floor(span / 24), 1);

type Source = "account" | "native";

function Controls({ tool, setTool, span, setSpan, source, setSource, hasAccounts, accountTrace }: {
  tool: QuotaHistoryTool; setTool: (tool: QuotaHistoryTool) => void;
  span: QuotaHistorySpan; setSpan: (span: QuotaHistorySpan) => void;
  source: Source; setSource: (source: Source) => void; hasAccounts: boolean; accountTrace: boolean;
}) {
  const daily = showsDailyTokens(span);
  const short = source === "account" || tool === "Antigravity";
  return (
    <header className="qc-toolbar">
      <div>
        <h1>{L("额度曲线")}</h1>
        {source === "native" && !accountTrace && <span>
          {daily ? L("按天聚合 · 真实 token 消耗") : L("按分钟聚合 · 剩余额度")}
        </span>}
      </div>
      <div className="qc-filters">
        {!daily && <>
          <select aria-label={L("额度轨迹")} value={tool} onChange={event => setTool(event.target.value as QuotaHistoryTool)}>
            {QUOTA_HISTORY_TOOLS.map(value => <option key={value} value={value}>{value}</option>)}
          </select>
          {hasAccounts && <div role="group" className="qc-toggle" aria-label={L("数据来源")}>
            <button type="button" aria-pressed={source === "account"} onClick={() => setSource("account")}>{L("账号额度")}</button>
            <button type="button" aria-pressed={source === "native"} onClick={() => setSource("native")}>{L("工具快照")}</button>
          </div>}
        </>}
        <div role="group" className="qc-toggle qc-ranges" aria-label={L("时间范围")}>
          {SPANS.filter(value => !short || !showsDailyTokens(value)).map(value =>
            <button type="button" key={value} aria-pressed={span === value} onClick={() => setSpan(value)}>{spanLabel(value)}</button>)}
        </div>
      </div>
    </header>
  );
}

function QuotaCurveSection({ tool, span, allPoints, now, choices }: {
  tool: QuotaHistoryTool; span: QuotaHistorySpan; allPoints: QuotaHistoryPoint[]; now: number;
  choices: ReturnType<typeof nativeChoices>;
}) {
  const quota = useUsageStore().usage?.antigravity as ProviderQuotaStat | undefined;
  const accounts = quota?.accounts ?? [];
  const storedIDs = useMemo(() => tool === "Antigravity" ? historyAccountIDs(allPoints) : [], [allPoints, tool]);
  const ids = [...new Set([...storedIDs, ...accounts.flatMap(item => historyAccountID(item) ?? [])])].sort();
  const [selected, setSelected] = useState<string>();
  const [manualWindow, chooseWindow] = useState<string>();
  const account = selected != null && ids.includes(selected) ? selected :
    choices.windows.keys().next().value ?? ids.find(Boolean) ?? "";
  const points = useMemo(() => tool === "Antigravity" ? accountHistory(allPoints, account) : allPoints,
    [tool, allPoints, account]);
  const antigravityWindow = manualWindow ?? choices.windows.get(account) ?? ANTIGRAVITY_WINDOWS[0].title;
  const selectedWindow = tool === "Antigravity" ? antigravityWindow : undefined;
  const start = now - span * 3600;
  // 点都在整分钟上，按「起点向上取整到分钟」缓存，过滤结果与按精确起点过滤一致
  const startMinute = Math.ceil(start / 60) * 60;
  const projection = recentQuotaProjection(points, startMinute, tool, selectedWindow, now);
  // 每天用了多少额度取本机留着的全部快照（最多 7 天），不跟着跨度走，否则选 24h 时只剩今天和半个昨天
  const daily = useMemo(() => dailyConsumption(points, tool), [points, tool]);
  const colors = Object.fromEntries(projection.windowNames.map((window) => [window, seriesColor(tool, window)]));
  return (
    <>
      <Card tint={toolTint(tool)}>
        <VStack gap={12}>
          {tool === "Antigravity" && (
            <HStack gap={8} style={{ flexWrap: "wrap" }}>
              {ids.length > 1 && (
                <select aria-label={L("账号")} value={account} onChange={event => {
                  setSelected(event.target.value); chooseWindow(undefined);
                }} style={quotaSelect}>
                  {ids.map(id => <option key={id} value={id}>{id ? accounts.find(item => historyAccountID(item) === id)?.account ?? id.slice(0, 8) : L("未归属")}</option>)}
                </select>
              )}
              <select aria-label={L("额度窗口")} value={antigravityWindow} onChange={event => chooseWindow(event.target.value)} style={quotaSelect}>
                {ANTIGRAVITY_WINDOWS.map(window => <option key={window.id} value={window.title}>{L(window.title)}</option>)}
              </select>
            </HStack>
          )}
          <QuotaSummary projection={projection} tool={tool} />
          {projection.lineData.length === 0 ? (
            <QuotaEmptyState tool={tool} activity={projection.activityEvents.length > 0}
              outside={span < 168 && recentQuotaProjection(points, now - 604800, tool, selectedWindow, now).points.length > 0} />
          ) : (
            <QuotaHistoryChart
              projection={projection}
              start={start}
              end={now}
              span={{ axisStride: axisStride(span), axisShowsDate: span >= 168 }}
              colors={colors}
            />
          )}
          {projection.points.length === 1 && <span style={{ color: T.secondary, fontSize: fs(11) }}>
            {L("仅有一个采样点，下一次读数到达后可查看变化。")}
          </span>}
        </VStack>
      </Card>
      <DailyConsumptionSection daily={daily} tool={tool} selectedWindow={selectedWindow} />
      {projection.points.length > 1 && <ChangesSection projection={projection} tool={tool} />}
      {tool !== "Antigravity" && <ActivitySection projection={projection} />}
    </>
  );
}

// Reuse the main window's existing refresh clock. Activity detaches effects on
// hidden pages; a tray webview never has permission to run this collector.
function useCurveAccounts(updatedAt: number | null) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(() => displayReport());
  const [status, setStatus] = useState<"loading" | "ready" | "error">(snapshot ? "ready" : "loading");
  const request = useRef(0);
  const last = useRef(snapshot ? snapshot.now * 1000 : 0);
  const refresh = useCallback(() => {
    if (isQuickSurface || !isForeground()) return;
    const seq = ++request.current;
    last.current = Date.now();
    setStatus("loading");
    loadAccounts("7d").then(next => {
      if (seq !== request.current) return;
      setSnapshot(next);
      setStatus("ready");
    }).catch(() => {
      if (seq !== request.current) return;
      setSnapshot(null);
      setStatus("error");
    });
  }, []);
  useEffect(() => {
    const onRefresh = (event?: Event) => {
      const committed = event && isCommittedRefresh(event) && recentReport();
      if (committed) {
        ++request.current;
        last.current = committed.now * 1000;
        setSnapshot(committed);
        setStatus("ready");
        return;
      }
      // On a possible account change do not label the old selection as active.
      setSnapshot(null);
      setStatus("loading");
      refresh();
    };
    const onVisibility = () => {
      if (!isForeground()) { ++request.current; return; }
      const cached = recentReport();
      if (cached) {
        ++request.current;
        last.current = cached.now * 1000;
        setSnapshot(cached);
        setStatus("ready");
      } else refresh();
    };
    if (!last.current || Date.now() - last.current > 30_000) refresh();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("quotalens:visibility", onVisibility);
    window.addEventListener("tokei:account-refresh", onRefresh);
    return () => {
      ++request.current;
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("quotalens:visibility", onVisibility);
      window.removeEventListener("tokei:account-refresh", onRefresh);
    };
  }, [refresh]);
  useEffect(() => {
    if (updatedAt && updatedAt - last.current >= 60_000) refresh();
  }, [updatedAt, refresh]);
  return { snapshot, status, refresh };
}

type Choice = { tool?: QuotaHistoryTool; source?: Source; id?: string; key?: string };
type PageProps = { initialAccount?: { id: string; key?: string; platform: "codex" | "antigravity" } };

export function curveSource(curves: CurveAccount[], native: Set<QuotaHistoryTool>, choice: Choice) {
  const best = pickCurveAccount(curves);
  const firstTool = native.values().next().value;
  const tool: QuotaHistoryTool = choice.tool ??
    (best && hasReadings(best) ? (best.account.platform === "codex" ? "Codex" : "Antigravity")
      : firstTool ?? (best?.account.platform === "antigravity" ? "Antigravity" : "Codex"));
  const options = curves.filter(a => a.account.platform === tool.toLowerCase());
  const selected = choice.id ? options.find(a => a.account.id === choice.id) : pickCurveAccount(options);
  const useAccount = choice.source ? choice.source === "account" : options.some(hasReadings);
  const missing = !!(useAccount && choice.id && (!selected ||
    (choice.key && !selected.pools.some(p => p.pool.key === choice.key))));
  const source: Source = (selected || missing) && useAccount ? "account" : "native";
  return { tool, source, options, selected, missing };
}

// A display-only alternative to an empty tool graph. Never add these samples to
// the minute store: it has no Codex owner ID and feeds the tool-wide cycle ledger.
export function snapshotFallback({ tool, options, choice, hidden, points, now, span, native }: {
  tool: QuotaHistoryTool; options: CurveAccount[]; choice: Choice; hidden: ReadonlySet<string>;
  points: QuotaHistoryPoint[]; now: number; span: QuotaHistorySpan; native: Set<QuotaHistoryTool>;
}) {
  if (showsDailyTokens(span) || tool === "Claude Code" || !options.length) return;
  // Antigravity has its own native account/window picker. Never replace a
  // selected native account with an unrelated local subscription.
  if (tool === "Antigravity" && native.has(tool)) return;
  const start = now - span * 3600;
  const activity = tool === "Codex" ? recentQuotaProjection(points, Math.ceil(start / 60) * 60, tool, undefined, now) : null;
  if (activity?.points.length) return; // Includes a real 0% reading.
  const accounts = options.filter(a => a.account.platform === tool.toLowerCase() &&
    !hidden.has(a.account.id) && !a.account.pendingLogin && hasReadings(a));
  if (!accounts.length) return;
  const inRange = (p: CurveAccount["pools"][number]) => p.samples.some(s => s.timestamp >= start);
  const selected = choice.id ? accounts.find(a => a.account.id === choice.id)
    : pickCurveAccount(accounts.filter(a => a.pools.some(inRange))) ?? pickCurveAccount(accounts);
  if (!selected || (choice.key && !selected.pools.some(p => p.pool.key === choice.key))) {
    return { missing: true, activity } as const;
  }
  const windowKey = choice.key ?? pickCurvePool(selected.pools.filter(inRange), now)?.pool.key;
  return { missing: false, selected, accounts, windowKey, activity } as const;
}

export function SnapshotAccountCurve({ fallback, tool, now, span, select, today }: {
  today?: string;
  fallback: Extract<ReturnType<typeof snapshotFallback>, { missing: false }>;
  tool: QuotaHistoryTool; now: number; span: QuotaHistorySpan; select: (id: string, key?: string) => void;
}) {
  return <VStack gap={12}>
    <span data-quota-source="account" style={{ color: T.secondary, fontSize: fs(11) }}>
      {L("此时段没有 %@ 的工具额度快照，曲线仅显示所选账号和窗口的读数。", tool)}
    </span>
    <AccountCurve key={tool + fallback.selected.account.id} selected={fallback.selected} accounts={fallback.accounts} today={today}
      windowKey={fallback.windowKey} select={select} tool={tool} now={now} start={now - span * 3600}
      span={{ axisStride: axisStride(span), axisShowsDate: span >= 168 }} />
    {fallback.activity && <ActivitySection projection={fallback.activity} toolScope={tool} />}
  </VStack>;
}

export default function QuotaHistoryPage({ initialAccount }: PageProps) {
  return <HistoryView key={initialAccount && [initialAccount.platform, initialAccount.id, initialAccount.key].join(":")}
    initialAccount={initialAccount} />;
}

function HistoryView({ initialAccount }: PageProps) {
  usePrefsVersion();
  const { usage, updatedAt } = useUsageStore();
  const quota = usage?.antigravity as ProviderQuotaStat | undefined;
  const { snapshot, status, refresh } = useCurveAccounts(updatedAt);
  const [choice, choose] = useState<Choice>(() => initialAccount ? {
    tool: initialAccount.platform === "codex" ? "Codex" : "Antigravity", source: "account",
    id: initialAccount.id, key: initialAccount.key,
  } : {});
  const [range, setSpan] = useState<QuotaHistorySpan>();
  const now = Math.floor(Date.now() / 1000);
  const points = useQuotaHistory();
  const display = useAccountDisplay();
  const curves = useMemo(() => {
    if (!snapshot) return [];
    const accounts = displayAccounts(snapshot.accounts,display);
    // A user who deliberately opened a hidden card can inspect just that curve.
    const explicit = initialAccount?.id && choice.source === "account" && choice.id === initialAccount.id &&
      choice.tool?.toLowerCase() === initialAccount.platform && display.hidden.has(initialAccount.id) &&
      snapshot.accounts.find(a => a.id===initialAccount.id && a.platform===initialAccount.platform);
    if(explicit) accounts.unshift(explicit);
    return accountCurves({...snapshot,accounts},now);
  }, [snapshot, now, display, initialAccount, choice.source, choice.id, choice.tool]);
  const choices = useMemo(() => nativeChoices(points, now - 604800, now), [points, now]);
  const { tool, source, selected, options, missing: missingAccount } = curveSource(curves, choices.tools, choice);
  const oldest = source === "account" && selected
    ? pickCurvePool(selected.pools, now, choice.key)?.samples[0]?.timestamp
    : choices.oldest.get(tool);
  const span = range ?? curveSpan(now, oldest);
  const fallback = source === "native" && snapshot ? snapshotFallback({
    tool, options, choice, hidden: display.hidden, points, now, span, native: choices.tools,
  }) : undefined;
  const missing = missingAccount || fallback?.missing;
  // Today's usage is for this account across all its pools, separate from calibration.
  // Only use the matching snapshot. No new scans when a chart range changes.
  const displayed = (source === "account" ? selected : fallback?.selected)?.account;
  const day = sameScan(snapshot, "today");
  const today = displayed && !day?.incomplete?.includes(displayed.platform)
    ? day?.accounts.find(a => a.id === displayed.id && a.platform === displayed.platform) : undefined;
  const dayAmount = today?.models.length ? subtotal(today.models) : undefined;
  const loading = !snapshot && status === "loading" && choice.source !== "native";
  const select = (id: string, key?: string) => choose({ tool, source, id, key });
  return (
    <VStack gap={12}>
      <Controls tool={tool} setTool={tool => choose({ tool })} span={span} setSpan={value => {
        if (showsDailyTokens(value)) choose({ ...choice, tool, source: "native" });
        setSpan(value);
      }} source={source} setSource={source => choose({ ...choice, source, tool })}
        accountTrace={!!fallback} hasAccounts={options.length > 0 || !!missing} />
      {status === "loading" && !snapshot && <span role="status" style={{ color: T.secondary, fontSize: fs(11) }}>
        {L("正在读取账号额度…")}
      </span>}
      {status === "error" && <HStack gap={10} style={{ flexWrap: "wrap", color: T.secondary, fontSize: fs(11) }}>
        <span>{L("账号额度读取失败，可刷新重试。")}</span>
        <button type="button" className="plain" onClick={refresh} style={{ color: "var(--blue)" }}>{L("刷新订阅读数")}</button>
      </HStack>}
      {missing && status === "ready" && <HStack gap={10} style={{ flexWrap: "wrap", color: T.secondary, fontSize: fs(11) }}>
        <span>{L("未找到指定账号或额度窗口，请重新选择。")}</span>
        <button type="button" className="plain" onClick={() => choose({ tool, source: "account" })}
          style={{ color: "var(--blue)" }}>{L("账号额度")}</button>
      </HStack>}
      {fallback?.missing && fallback.activity && <ActivitySection projection={fallback.activity} toolScope={tool} />}
      {!loading && !missing && (source === "account" && selected
        ? <AccountCurve key={tool + selected.account.id} selected={selected} accounts={options} windowKey={choice.key} today={dayAmount}
            select={select} tool={tool} now={now} start={now - span * 3600}
            span={{ axisStride: axisStride(span), axisShowsDate: span >= 168 }} />
        : fallback && !fallback.missing
          ? <SnapshotAccountCurve fallback={fallback} tool={tool} now={now} span={span} select={select} today={dayAmount} />
          : <NativeHistory quota={quota} tool={tool} span={span} points={points} now={now} choices={choices} />)}
    </VStack>
  );
}

function NativeHistory({ quota, tool, span, points, now, choices }: {
  quota?: ProviderQuotaStat; tool: QuotaHistoryTool; span: QuotaHistorySpan; points: QuotaHistoryPoint[];
  now: number; choices: ReturnType<typeof nativeChoices>;
}) {
  const detail = useQuotaDetail();
  const mixed = !!(quota?.mixed_since || (quota?.accounts?.length ?? 0) > 1);
  // The last on-disk cycle may still describe the previous account while refreshing.
  const visibleDetail = useMemo(() => !mixed || !detail.payload ? detail : {
    ...detail, payload: { ...detail.payload, cycles: detail.payload.cycles.filter(
      cycle => cycle.tool !== "antigravity" || !cycle.current) }
  }, [mixed, detail]);
  useEffect(() => {
    const refresh = () => {
      if (!isQuickSurface && isForeground()) loadQuotaDetail();
    };
    refresh();
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("quotalens:visibility", refresh);
    window.addEventListener("tokei:account-refresh", refresh);
    return () => {
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("quotalens:visibility", refresh);
      window.removeEventListener("tokei:account-refresh", refresh);
    };
  }, []);

  return (
    <VStack gap={12}>
      {mixed && (tool === "Antigravity" || showsDailyTokens(span)) &&
        <span style={{ color: T.secondary, fontSize: fs(10) }}>{L("Antigravity 周额度按账号记录。本周期的本机 Token 无法区分账号，暂不预测。")}</span>}
      <CycleSection detail={visibleDetail} tool={showsDailyTokens(span) ? undefined : tool} />
      {showsDailyTokens(span)
        ? <DailyHistory span={span} daily={detail.payload?.daily} />
        : <QuotaCurveSection tool={tool} span={span} allPoints={points} now={now} choices={choices} />}
      <span style={{ fontSize: fs(9.5), color: T.tertiary }}>
        {showsDailyTokens(span)
          ? L("长跨度画的是每日真实 token 消耗，已合并所有设备的账本（CLI 清理旧日志也不缩水）；额度百分比快照只保留 7 天，画不了这么长。")
          : tool === "Antigravity"
          ? L("Antigravity 额度来自本机定时快照；不同额度窗口分别记录，缺失或过期读数会跳过。历史从开始采集后逐步积累。")
          : L(
              "额度曲线来自本机定时快照；每日用量是当天剩余额度下降之和，回满不抵扣，当天有一头没采到的标「约」；模型标记来自同一分钟内本地会话 token 增量，仅表示相关活动，不等同于官方逐模型扣费归因。",
            )}
      </span>
    </VStack>
  );
}

function DailyHistory({ span, daily }: { span: QuotaHistorySpan; daily?: QuotaDailyPoint[] }) {
  // 账本只存有用量的日子，按行数取后 N 条会跨出区间，必须按日期截断
  const cutoff = new Date();
  cutoff.setDate(cutoff.getDate() - (spanDays(span) - 1));
  const cutoffKey = dayKey(cutoff);
  const recentDaily = useMemo(() => daily?.filter(point => point.d >= cutoffKey) ?? [], [daily, cutoffKey]);
  return <DailyTokensSection points={recentDaily} />;
}
