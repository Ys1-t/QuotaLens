import { type AccountPrefs, type Platform, positive } from "./accountUsage";
import { validDay } from "./billingCalendar";
import { getPref, setPref } from "./prefs";

type Entry = { email: string; label: string; prefs: AccountPrefs };
export type Preview = { rows: Entry[]; duplicates: number; invalid: number[]; tooMany: boolean };
export type Enrollment = { status: "added" | "existing" | "ambiguous"; id?: string };
export const MAX_INPUT = 48 * 1024;
const EMAIL = /^[a-z0-9._%+-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+$/;
const COLUMNS = ["email", "alias", "fee", "renewal"];
const REJECT = /(?:bearer\b|refresh[_ -]?token|access[_ -]?token|password|api[_ -]?key|^sk-)/i;

// Reject common credential exports before a file can populate the preview.
export function containsCredentials(value: string) {
  return /(?:\b(?:1\/\/[a-z0-9._~-]+|bearer\s+|sk-[a-z0-9_-]{15,}|eyJ[a-zA-Z0-9_-]{12,}\.)|(?:^|[\s,"'{])(?:access[_-]?token|id[_-]?token|refresh[_-]?token|api[_-]?key|password|cookie|authorization|client_secret)["']?\s*[:,=])/im.test(value);
}

function parseRow(values: unknown[]): Entry | null {
  if (!values.length || values.length > COLUMNS.length ||
      values.some(x => typeof x !== "string" && typeof x !== "number")) return null;
  const [raw, alias = "", fee = "", renewal = ""] = values.map(x => String(x).trim());
  const email = raw.toLowerCase();
  const [local, domain] = email.split("@");
  if (!EMAIL.test(email) || domain.length > 100 || email.includes("..") ||
      local.startsWith(".") || local.endsWith(".") || domain.split(".").some(part =>
        part.startsWith("-") || part.endsWith("-") || part.length > 63)) return null;
  if (alias && (!/^[\p{L}\p{N} ._()（）-]{1,32}$/u.test(alias) || REJECT.test(alias))) return null;
  if ((fee && !positive(fee)) || (renewal && !validDay(renewal))) return null;
  const prefs: AccountPrefs = {};
  if (alias) prefs.alias = alias;
  if (fee) { prefs.fee = fee; prefs.cycle = "monthly"; }
  if (renewal) prefs.renewal = renewal;
  return { email, label: local.slice(0, 3) + "***@" + domain, prefs };
}

// Only accept the four documented, non-secret fields. Never walk a client's
// configuration, nested account exports, cookies, auth JSON or key material.
export function previewRegistration(text: string): Preview {
  const out: Preview = { rows: [], duplicates: 0, invalid: [], tooMany: false };
  if (text.length > MAX_INPUT) return { ...out, tooMany: true };
  if (containsCredentials(text)) return { ...out, invalid: [1] };
  const seen = new Set<string>();
  const append = (values: unknown[], i: number) => {
    const item = parseRow(values);
    if (!item) out.invalid.push(i);
    else if (seen.has(item.email)) out.duplicates++;
    else { seen.add(item.email); out.rows.push(item); }
  };
  const cleaned = text.replace(/^\uFEFF/, "").trim();
  if (cleaned.startsWith("[") || cleaned.startsWith("{")) {
    try {
      const value = JSON.parse(cleaned);
      (Array.isArray(value) ? value : [value]).forEach((row, i) => {
        if (typeof row === "string") append([row], i+1);
        else if (row && typeof row === "object" && !Array.isArray(row)
              && Object.keys(row).every(k => COLUMNS.includes(k))) {
          append(COLUMNS.map(k => row[k] ?? ""), i+1);
        } else out.invalid.push(i+1);
      });
    } catch { out.invalid.push(1); }
  } else {
    cleaned.split(/\r?\n/).forEach((line, i) => {
      if (!line.trim()) return;
      const fields = line.split(/[,\t，]/).map(s => s.trim().replace(/^"([^"]*)"$/, "$1"));
      if (!i && fields.every((key, n) => key.toLowerCase() === COLUMNS[n])) return;
      append(fields, i+1);
    });
  }
  out.tooMany = out.rows.length + out.duplicates + out.invalid.length > 100;
  return out;
}

export async function registrationPayload(platform: Platform, data: Preview) {
  if (!data.rows.length || data.tooMany || data.invalid.length) throw new Error("Invalid registration");
  const encoder = new TextEncoder();
  const payload = await Promise.all(data.rows.map(async row => {
    const input = encoder.encode("quotalens\0" + platform + "\0" + row.email);
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", input));
    return [Array.from(digest, n => n.toString(16).padStart(2, "0")).join(""), row.label];
  }));
  return JSON.stringify(payload);
}

export function saveNewPreferences(preview: Preview, entries: Enrollment[]) {
  if (entries.length !== preview.rows.length || entries.some(entry => !entry ||
    (entry.status !== "ambiguous" && (!["added","existing"].includes(entry.status) ||
      !/^[0-9a-f]{16}$/.test(entry.id ?? ""))))) return false;
  entries.forEach(({ status, id }, n) => {
    if (status !== "added") return;
    const prefs = preview.rows[n].prefs;
    const key = "aq-v1-" + id;
    if (Object.keys(prefs).length) setPref(key, { ...prefs, ...getPref<AccountPrefs>(key, {}) });
  });
  return true;
}
