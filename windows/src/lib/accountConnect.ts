import { Channel, invoke } from "@tauri-apps/api/core";
import { inTauri } from "./collector";
import type { QuotaReply } from "./quotaActions";
import { MAX_LOGIN_JSON, prepareImports, discardImports } from "./accountImports";

export { MAX_LOGIN_JSON };
export const DEVICE_URL = "https://auth.openai.com/codex/device";

// Native import commands handle one account per call. The document picker
// splits a batch before delivery, then we validate each private request.
function loginDocument(value: string) {
  if (value.length > MAX_LOGIN_JSON || new TextEncoder().encode(value).length > MAX_LOGIN_JSON)
    return {error:"json_too_large"};
  const {rows,preview}=prepareImports([{text:value}],"codex",true);
  const payload=rows[0]?.payload;
  discardImports(rows);
  if (payload) return {payload};
  // The older single-file interface distinguishes unsupported JSON from
  // broken syntax. The batch picker offers more specific per-row guidance.
  if (preview.error==="json_invalid") {
    try { if (typeof JSON.parse(value.trim())!=="object" || value.trim()==="null") return {error:"json_unsupported"}; }
    catch { /* Invalid syntax remains json_invalid. */ }
  }
  if (["json_envelope","non_oauth","json_incomplete"].includes(preview.error ?? ""))
    return {error:"json_unsupported"};
  return {error:preview.error ?? "json_unsupported"};
}

export function loginJSONError(value:string) {
  return loginDocument(value).error;
}

// This path deliberately has no Vite/fetch fallback. Arguments stay out of
// URLs, generic collection messages, diagnostics and the page's store.
async function connect(name: "import_account_json" | "import_antigravity_json" | "authorize_account_device",
                       args: Record<string, unknown>): Promise<QuotaReply> {
  if (!inTauri) return { ok: false, error: "desktop_only" };
  try {
    const reply = JSON.parse(await invoke<string>(name, args));
    if (typeof reply?.ok === "boolean") return reply;
  } catch { /* Transport errors may contain sensitive detail. */ }
  return { ok: false, error: "request_failed" };
}

export function importAntigravity(payload: string, expected?: string) {
  return connect("import_antigravity_json", { payload, expected: expected ?? null });
}

export function importLogin(payload: string, expected?: string) {
  const file = loginDocument(payload);
  if (!file.payload) return Promise.resolve({ ok: false, error:file.error });
  return connect("import_account_json", { payload:file.payload, expected:expected ?? null });
}

export async function authorizeDevice(ticket: string, expected: string | undefined,
                                      show: (value: string) => void): Promise<QuotaReply> {
  if (!inTauri) return { ok: false, error: "desktop_only" };
  const onCode = new Channel<string>();
  let sent = false;
  onCode.onmessage = value => {
    if (sent || typeof value !== "string" || !/^[A-Z0-9-]{8,20}$/.test(value) || !/[A-Z0-9]/.test(value)) return;
    sent = true;
    show(value);
  };
  try {
    return await connect("authorize_account_device", { ticket, expected: expected ?? null, onCode });
  } finally {
    onCode.onmessage = () => {};
    show("");
  }
}
