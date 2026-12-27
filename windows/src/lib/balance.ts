/** Keep the distinction between an exact boundary and a very small remainder.
 * Values are percentages, not ratios. Never repair damaged readings by clamping. */
export function knownBalance(value?: number | null): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 100;
}

export function balancePercent(value?: number | null): string {
  if (!knownBalance(value)) return "—";
  const rounded = Math.round(value * 100) / 100;
  if (value > 0 && rounded === 0) return "<0.01%";
  if (value < 100 && rounded === 100) return ">99.99%";
  return rounded + "%";
}

export function passedReset(reset?: number | null, nowMs = Date.now()) {
  return reset != null && Number.isFinite(reset) && reset > 0 && reset * 1000 <= nowMs;
}
