import type { CodexRange } from "./types";

const amount = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n) && n >= 0;
const count = (n: unknown): n is number => amount(n) && Number.isSafeInteger(n);
const close = (a: number, b: number) => Math.abs(a - b) <= Math.max(1e-7, Math.abs(b) * 1e-9);

/** Compare identical token composition. Never scale up a partly priced sample. */
export function codexBilling(r: CodexRange) {
  const models = r.models || [];
  let fresh = 0, cached = 0, output = 0, cost = 0, base = 0;
  let requests = 0, fast = 0, long = 0;
  let complete = !!models.length && amount(r.cost);
  for (const m of models) {
    const tiers = m.service_tiers || [];
    let subtotal = 0, events = 0;
    for (const tier of tiers) {
      if (!count(tier.requests) || tier.requests === 0 || !amount(tier.cost) ||
          !["standard", "fast", "ultrafast"].includes(tier.tier) || tier.fallback !== false ||
          ![tier.pin, tier.pcr, tier.pout].every(amount)) {
        complete = false;
        continue;
      }
      events += tier.requests;
      subtotal += tier.cost;
      if (tier.tier === "fast" || tier.tier === "ultrafast") fast += tier.requests;
      if (tier.long_context) long += tier.requests;
    }
    const rates = m.standard_rates;
    if (!events || m.pref || m.cw || !count(m.in) || !count(m.cr ?? 0) || !count(m.out) ||
        !amount(m.cost) || !close(subtotal, m.cost) || !amount(m.standard_cost) ||
        !rates || rates.length !== 3 || !rates.every(amount) ||
        !close((m.in * rates[0] + (m.cr ?? 0) * rates[1] + m.out * rates[2]) / 1e6, m.standard_cost) ||
        (m.requests != null && m.requests > 0 && m.requests !== events)) {
      complete = false;
      continue;
    }
    requests += events;
    fresh += m.in;
    cached += m.cr ?? 0;
    output += m.out;
    cost += m.cost;
    base += m.standard_cost;
  }
  if (!complete || !requests || fresh !== r.in || cached !== r.cached || output !== r.out ||
      !close(cost, r.cost) || !amount(base)) return null;
  return { base, cost: r.cost, requests, fast, long };
}
