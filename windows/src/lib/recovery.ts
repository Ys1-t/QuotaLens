import type { Snapshot } from "./accountUsage";
import type { Recovery } from "./quotaActions";

// No persisted history or credentials. A new account scan always bypasses
// this cache, even if it happens during the same second as a previous scan.
const previews = new WeakMap<Snapshot, { at: number; report: Recovery }>();
const lifetime = 45_000;

export function recentPreview(data: Snapshot, now = Date.now()) {
  const hit = previews.get(data);
  if (!hit || now < hit.at || now - hit.at >= lifetime) return;
  return hit.report;
}

export function savePreview(data: Snapshot, report?: Recovery, now = Date.now()) {
  previews.delete(data);
  if (report?.applied === false && report.platforms?.length && !report.platforms.some(r => r.issues.length))
    previews.set(data, { at: now, report });
}
