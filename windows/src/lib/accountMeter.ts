import { poolValue, sumModels, type Account, type AccountPrefs, type AccountProfile, type Platform, type Pool } from "./accountUsage";
import { data as localized, L } from "./i18n";
import { antigravityEstimateIssue } from "./antigravityAccountQuota";
import { availableReading, preferredPool, windowExpiry, recentReading } from "./quotaSources";
import { usePref } from "./prefs";
import { monthlyFee } from "./billingCalendar";
import { accountPlan, money, percent as pct, platforms } from "./subscription";
import { useSyncExternalStore } from "react";
import { actionState, onActionChange, refreshStatus } from "./quotaActions";

export type AccountTarget = { id: string; key?: string; platform: Platform };
export type OpenCurve = (target: AccountTarget) => void;

function codexWindow(pool: Pool) {
  return pool.key === "short" || pool.key === "weekly" || pool.key === "30d";
}

export function estimateProgressLabels(pool: Pool) {
  const drop = pool.sampleDrop;
  if (!codexWindow(pool) || pool.expired || pool.reason !== "有效样本未满 3 个百分点" || // l10n-ignore: match the collector's raw reason
    drop == null || !Number.isFinite(drop) || drop <= 0 || drop >= 3) return null;
  // The qualifying drop is measured in percentage points. Never round it to zero or the threshold.
  const amount = drop < 0.01 ? "<0.01" : drop > 2.99 ? ">2.99" : String(Number(drop.toFixed(2)));
  return { full: L("有效降幅 %@ / 3 个百分点", amount), compact: L("%@/3 百分点", amount) };
}

export function estimateProgress(pool: Pool): string | null {
  return estimateProgressLabels(pool)?.full ?? null;
}

export function fluctuationNote(pool: Pool): string | null {
  const count = pool.excludedFluctuations;
  return codexWindow(pool) && !pool.expired && count != null && Number.isSafeInteger(count) && count > 0
    ? L("已排除 %@ 段短时回升", String(count)) : null;
}

export function useAccountMeter(account: Account, profile: AccountProfile | undefined, now: number, key = "", offline = false) {
  const [prefs, save] = usePref<AccountPrefs>("aq-v1-" + account.id, {});
  const { windows, platform, active, models } = account;
  const current = active ? account.cliActive === false ? L("编辑器") : L("当前") : "";
  const independent = profile?.paused ? L("独立登录已暂停") : profile?.error ? refreshStatus(profile.error) : profile ? L("独立登录") : "";
  const badge = account.pendingLogin ? L("待连接") : current || independent;
  const planTitle = [platforms[platform], account.plan, current && independent].filter(Boolean).join(" · ");
  const pool = preferredPool(windows,now,key,account.imported) ?? windows[0];
  const value = poolValue(platform, pool, now, prefs.manual?.[pool?.key]);
  const expired = pool?.expired || (!!pool?.observedAt && pool.observedAt <= now && !(windowExpiry(pool) > now));
  const remaining = pool && availableReading(pool, now) ? pool.remaining : null;
  const fee = monthlyFee(accountPlan(account));
  const sum = sumModels(models);
  const stale = () => actionState().stale.has(account.id);
  const failed = useSyncExternalStore(onActionChange, stale, stale);
  const previousOnly = offline || failed || (!!profile?.error && !profile.paused) || (!active && (!profile || profile.paused));
  const old = !!pool?.observedAt && (previousOnly || !recentReading(pool, now, account.imported));
  const issue = platform === "antigravity" && !value ? antigravityEstimateIssue(pool, expired) : undefined;
  const progress = platform === "codex" && !value && remaining != null ? estimateProgress(pool) : null;
  const reason = issue || progress || (expired ? L("旧窗口已结束，等待新的额度读数。") :
    pool?.reason ? localized(pool.reason) : L("等待足够的同周期样本"));
  const state = value?.manual ? L("手填参照") : value ? (pool.manualCount ? L("含手动补录") : L("按样本估算"))
    : expired ? L("已过期") : remaining == null ? L("暂无读数") : issue ? L("待估值") : L("样本不足");
  const name = prefs.alias || account.label;
  const formula = value && !value.manual && pool?.sampleCost && pool?.sampleDrop
    ? L("样本成本 %@ ÷ 有效降幅 %@ ≈ %@", money(pool.sampleCost), pct(pool.sampleDrop), money(value.full))
    : "";
  return { prefs, save, windows, platform, active, models, badge, planTitle, pool, value, expired, remaining,
    fee, sum, old, previousOnly, reason, state, name, formula };
}
