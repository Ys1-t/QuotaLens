import type { Pool, QuotaSource } from "./accountUsage";
import { knownBalance } from "./balance";
import { L } from "./i18n";

export function importedSource(source?: QuotaSource) {
  return source === "imported" || source?.startsWith("cockpit") === true;
}

// The balance may still be valid until reset; only recent native evidence
// should look live or trigger a low-quota indicator.
export function recentReading(w: Pool, now: number, _imported = false) {
  const native = w.key === "weekly" || w.key === "short" || w.key === "30d"
    ? w.source === "codex-log" || w.source === "codex-cli"
    : /^(gemini-(argon-)?weekly|gemini-5h|3p-(weekly|5h))$/.test(w.key)
      && (w.source === "agy-cli" || w.source === "antigravity-local");
  return native && !!w.observedAt && w.observedAt > 0 && w.observedAt <= now && now - w.observedAt <= 3600
    && !w.expired && knownBalance(w.remaining) && windowExpiry(w) > now;
}

export function sourceName(source?: QuotaSource) {
  if (importedSource(source)) return L("历史导入");
  switch (source) {
    case "codex-cli": return "Codex CLI";
    case "codex-log": return L("Codex 会话");
    case "agy-cli": return "Antigravity CLI";
    case "antigravity-local": return L("本机快照");
    default: return L("本机记录");
  }
}

export function windowName(key: string, fallback?: string) {
  switch (key) {
    case "weekly": return L("周额度");
    case "short": return L("5 小时");
    case "30d": return L("30 天额度");
    case "gemini-5h": return L("Gemini · 5 小时");
    case "gemini-weekly": return L("Gemini · 周");
    case "gemini-argon-weekly": return L("Argon · 周");
    case "3p-5h": return L("Claude / GPT · 5 小时");
    case "3p-weekly": return L("Claude / GPT · 周");
    default: return fallback ? L(fallback) : key;
  }
}

// A fallback lifetime is a cut-off for display, never a provider reset prediction.
export function windowExpiry(pool: Pool) {
  if (!pool.observedAt || !Number.isFinite(pool.observedAt) || pool.observedAt <= 0) return 0;
  const cutoff = pool.resetAt ?? pool.observedAt + (pool.key === "30d" ? 30 * 86400 : pool.key.endsWith("weekly") ? 604800 : 18000);
  if (!Number.isFinite(cutoff) || cutoff <= pool.observedAt) return 0;
  if (pool.validUntil == null) return cutoff;
  return Number.isFinite(pool.validUntil) && pool.validUntil > pool.observedAt ? Math.min(pool.validUntil, cutoff) : 0;
}

export function availableReading(p: Pool, now: number) {
  return !p.expired && knownBalance(p.remaining) && p.observedAt != null && p.observedAt > 0 &&
    p.observedAt <= now && windowExpiry(p) > now;
}

/** Choose a current observation before considering old windows. A dollar estimate cannot
 * promote a stale pool or change the account card's selected limit. */
export function preferredPool(windows: Pool[], now: number, key = "", imported = false) {
  const picked = key && windows.find(p => p.key === key);
  if (picked) return picked;
  const priority = (p: Pool) => p.key === "weekly" || p.key === "gemini-weekly" ? 0
    : p.key === "30d" ? 1 : p.key === "short" || p.key === "gemini-5h" ? 2
    : p.key.endsWith("weekly") ? 3 : 4;
  const rank = (p: Pool) => (recentReading(p, now, imported) ? 0 : availableReading(p,now) ? 10 : 20) + priority(p);
  return windows.reduce<Pool | undefined>((best, p) => !best || rank(p) < rank(best) ? p : best, undefined);
}
