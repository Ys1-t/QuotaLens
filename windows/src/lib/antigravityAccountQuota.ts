import type { ProviderQuotaStat, ProviderQuotaWindow } from "../cards/providerQuota";
import { poolValue, type Pool, type Snapshot } from "./accountUsage";
import { grouped } from "./fmt";
import { data, L } from "./i18n";
import { accountPrefs } from "./subscription";
import { windowExpiry } from "./quotaSources";

// Report only the cause identified for this pool. The account-wide count of
// unassigned requests can include other models, windows and billing cycles.
export function antigravityEstimateIssue(pool?: Pool, expired = false): string | undefined {
  if (!pool?.estimateIssue) return;
  if (expired || pool.expired) return L("上次读数已过期");
  const n = pool.issueCount;
  const count = n != null && Number.isSafeInteger(n) && n > 0 ? grouped(n) : "";
  switch (pool.estimateIssue) {
    case "full_no_reset": return L("额度已满，平台暂未提供重置时间");
    case "missing_reset": return L("平台暂未提供重置时间，无法确认周期");
    case "unassigned": return count ? L("额度下降时有 %@ 条用量未归属", count) : L("额度下降时有用量未归属");
    case "no_usage": return L("额度下降时没有可归属到此额度池的用量");
    case "gap": return L("两次读数间隔过长，无法匹配用量");
    case "missing_price": return L("部分用量缺少模型单价");
    case "insufficient_drop": return L("有效降幅不足 3 个百分点");
    case "no_drop": return L("本周期尚未观察到有效降幅");
    case "expired": return L("上次读数已过期");
    case "invalid_reset": return L("重置时间超出当前额度周期");
    case "unknown_model": return L("模型未识别，无法确定使用了哪个额度池") + (count ? " · " + L("请求数 %@", count) : "");
  }
}

// The native collector and the subscription index use different IDs. Match the
// shared provider digest, not an "active" badge, masked address or project name.
export function antigravityReference(snapshot: Snapshot | null, q: ProviderQuotaStat, win: ProviderQuotaWindow, now: number) {
  const used = win.used_pct;
  const noEstimate = (reason: string) => ({ value: null, reason });
  if (!q.available || q.stale || (q.updated != null && (!Number.isFinite(q.updated) || q.updated > now)) || !win.id || win.usage_known === false ||
      used == null || !Number.isFinite(used) || used < 0 || used > 100) return noEstimate(L("等待读数更新"));
  if (win.reset && win.reset <= now) return noEstimate(L("上次读数已过期"));
  if (!snapshot || snapshot.now > now || !q.account_id || !/^[a-f0-9]{64}$/.test(q.account_id))
    return noEstimate(L("等待核实账号和额度窗口"));
  const accounts = snapshot.accounts.filter(a => a.platform === "antigravity" && a.providerRef === q.account_id);
  if (accounts.length !== 1) return noEstimate(L("等待核实账号和额度窗口"));
  const a = accounts[0];
  const key = win.id.replace(/^antigravity-/, "").replace(/^gemini-argon-wtu-weekly$/, "gemini-argon-weekly");
  const pools = a.windows.filter(p => p.key === key);
  if (pools.length !== 1) return noEstimate(L("暂无这个窗口的估值样本"));
  const p = pools[0];
  if (!p.observedAt || p.observedAt > snapshot.now || p.remaining == null)
    return noEstimate(L("等待读数更新"));
  if (p.expired || windowExpiry(p) <= now) return noEstimate(L("上次读数已过期"));
  const reference = accountPrefs(a).manual?.[key];
  const value = poolValue(a.platform, p, now, reference);
  const sameWindow = !!win.reset && !!p.resetAt && Math.abs(win.reset - p.resetAt) <= 120;
  if (!value) {
    const issue = antigravityEstimateIssue(p);
    if (issue) {
      if ((win.reset || p.resetAt) && !sameWindow) return noEstimate(L("重置时间不一致，暂不合并。"));
      if (p.estimateIssue === "full_no_reset" && used !== 0) return noEstimate(L("等待读数更新"));
      return noEstimate(issue);
    }
    if (used === 0 && !win.reset) return noEstimate(L("尚无额度降幅或重置时间，暂不能估值。"));
    return noEstimate(p.reason ? data(p.reason) : L("等待足够的同周期样本"));
  }
  if (!sameWindow && (!value.manual || win.reset != null || p.resetAt != null))
    return noEstimate(L("重置时间不一致，暂不合并。"));
  // The tool card may have received a newer percentage since calibration.
  // Show amounts at the percentage actually rendered in this window.
  const left = value.full * (100 - used) / 100;
  return { value: { ...value, left, spent: value.full - left }, reason: "" };
}
