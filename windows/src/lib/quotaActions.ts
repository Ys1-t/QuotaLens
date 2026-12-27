import { collectJSON } from "./collector";
import { accountProfile, invalidateAccounts, loadAccounts, notifyAccountsChanged, type Account, type Period, type Platform, type Snapshot } from "./accountUsage";
import type { Enrollment } from "./accountIntake";
import type { ImportResult } from "./accountImports";
import { L } from "./i18n";

export type InstantReading = {
  key: string; remaining: number | null; remainingAmount?: number; observedAt: number; resetAt?: number | null;
};
export type RecoveryStep = "preview" | "apply" | "on" | "off";
export type RecoveredAccount = {
  id: string; readings: number; owners: number; tokens?: number; existing: number; conflicts: number;
  first: number | null; last: number | null; pools: Record<string,number>;
};
export type RecoveredSource = {
  accounts?: RecoveredAccount[]; reason?: string | null; revoked?: number;
  platform: Platform; found: boolean; matched: number; unmatched: number; issues: string[];
  readings: number; requests: number; owners: number; conflicts: number; existing: number; noCodexRequests?: boolean;
};
export type Recovery = { automatic: boolean; lastRun: number | null; lastAdded: number; lastIssues: number;
  lastChange?: { at: number; automatic: boolean; readings: number; owners: number; requests: number; revoked: number; tokens?: number } | null;
  revoked?: number; platforms?: RecoveredSource[]; since?: number; until?: number; added?: number; applied?: boolean };
type Status = { id: string; count: number; error?: string | null };
export type QuotaReply = {
  ok: boolean; recovery?: Recovery; changed?: boolean; count?: number; updated?: number; total?: number; error?: string; results?: Status[];
  warning?: string; existing?: boolean; entries?: Enrollment[]; added?: number;
  pending?: boolean; imports?: ImportResult[];
  id?: string; platform?: Platform; verified?: boolean; transient?: InstantReading[]; paused?: boolean;
};
export type QuotaAction = ["recover", RecoveryStep] | ["cache"] | ["direct", Platform] | ["profile", string] |
  ["profile-state", Platform, string, "pause" | "resume"] |
  ["refresh-current", Platform, string] | ["login-confirmed", "codex"] |
  ["login-confirmed", "codex", string] | ["auto", "on" | "off"] |
  ["sign-in", Platform, string] | ["sign-in", Platform, string, string] |
  ["oauth-device", "codex", string] | ["import-json", "codex"] | ["import-agy", "antigravity"] |
  ["join-current", Platform] | ["join-current", Platform, string] |
  ["reserve", Platform, string] | ["refresh-all"];
type State = { pending?: QuotaAction; message?: string; failed?: boolean; selected?: string;
  transient?: InstantReading[]; transientContext?: string; verified?: boolean; progress?: {done:number; total:number; id?:string};
  retry?: ReadonlySet<string>;
  cancelling?: boolean; stale: Map<string, string>; version: number };
function identitySet(snapshot: Snapshot) {
  return JSON.stringify(snapshot.accounts.filter(a => a.active || a.cliActive)
    .map(a => [a.platform, a.id, !!a.active, !!a.cliActive]).sort());
}
export function transientUntil(w: InstantReading) {
  return Math.min(w.observedAt + 3601, w.resetAt ?? Infinity);
}
export function currentExtras(job: State, report: Snapshot | null, now: number): InstantReading[] {
  if (!report || !job.transient?.length || job.transientContext !== identitySet(report) ||
      (job.selected && !report.accounts.some(a => a.id === job.selected))) return [];
  return job.transient.filter(w => Number.isFinite(w.observedAt) && w.observedAt > 0 &&
    w.observedAt <= Math.min(now, report.now) && transientUntil(w) > now &&
    (w.remaining == null ? Number.isFinite(w.remainingAmount) && w.remainingAmount! >= 0 :
      Number.isFinite(w.remaining) && w.remaining >= 0 && w.remaining <= 100));
}
let current: State = { version: 0, stale: new Map() };
const listeners = new Set<() => void>();

export const actionState = () => current;
export function onActionChange(notify: () => void) {
  listeners.add(notify);
  return () => { listeners.delete(notify); };
}
function publish(next: State) {
  current = next;
  for (const notify of listeners) notify();
}

export function errorText(error?: string) {
  switch (error) {
    case "json_invalid": return L("JSON 格式有误，请选择完整的登录文件。");
    case "json_too_large": return L("请选择不超过 256 KB 的 JSON 文件。");
    case "json_multiple": return L("一次只能导入一个登录账号。多个邮箱可使用「批量登记」。");
    case "json_unsupported": return L("缺少 ChatGPT 登录字段，请使用完整的 auth.json 或改用 OAuth 授权。");
    case "device_unsupported": return L("当前 Codex 不支持设备码，请升级 CLI 或使用「官方登录」。");
    case "cleanup_failed": return L("未能清理本次导入的临时登录目录。请检查文件占用和权限。");
    case "refresh_in_progress": return L("此账号正在刷新，请稍后重试。");
    case "unsupported_cli": return L("请将 agy 更新至 1.5.28 或更高版本，再尝试独立登录。也可选择「本机添加」。");
    case "profile_paused": return L("这个独立登录已暂停，请先在账号额度页恢复。");
    case "isolation_failed": return L("无法确认登录目录已隔离，未绑定账号。请检查 agy 安装，或选择「本机添加」。");
    case "already_signed_in": return L("已有登录，请选择「本机添加」核实当前账号。");
    case "unverified": return L("未能核实账号身份。请检查官方客户端中的登录状态。");
    case "cancelled": return L("已取消本次登录。");
    case "login_in_progress": return L("另一个登录窗口正在等待授权，请先完成或取消。");
    case "no_account": return L("请先在官方客户端登录订阅账号。");
    case "account_changed":
    case "identity_mismatch": return L("账号信息发生变化，本次读数未合并。");
    case "login_failed": return L("登录未完成，请在浏览器中完成官方授权。");
    case "timeout": return L("查询超时，已保留原来的读数。");
    case "request_failed": return L("查询失败，已保留上次读数。请稍后重试。");
    case "cli_unavailable":
    case "unavailable": return L("未发现可用的官方客户端，请检查本机安装。");
    case "invalid_profile": return L("找不到这个独立登录目录，请重新添加账号。");
    case "storage": return L("本机额度记录暂时无法保存，请稍后重试。");
    case "desktop_only": return L("请在 QuotaLens 桌面版中操作。");
    case "no_windows":
    case "missing_timestamp":
    case "stale":
    case "no_limits": return L("没有可核实的新读数，已保留原来的记录。");
    default: return L("未能完成查询，已保留原来的读数。");
  }
}

export function needsLogin(error?: string) {
  return !!error && ["no_account", "invalid_profile", "identity_mismatch", "account_changed", "unverified",
    "login_failed", "isolation_failed", "already_signed_in"].includes(error);
}

export function refreshStatus(error: string) {
  return error === "unsupported_cli" ? L("需升级") : needsLogin(error) ? L("需重连") : L("上次刷新失败");
}

type RefreshAction = ["profile",string] | ["refresh-current", Platform, string];
export function connection(data: Snapshot, account: Account): RefreshAction | undefined {
  if (!data.connectors?.[account.platform] || account.pendingLogin) return;
  if (account.active && account.cliActive !== false) return ["refresh-current",account.platform,account.id];
  const profile = accountProfile(data, account);
  if (profile && !profile.paused) return ["profile",profile.profile];
}
export function refreshTargets(data: Snapshot, scope: Account[]) {
  const result: { id: string; platform: Platform; action: RefreshAction }[] = [];
  const seen = new Set<string>();
  for (const account of scope) {
    const action = connection(data, account);
    const key = account.platform + ":" + account.id;
    if (!action || seen.has(key)) continue;
    seen.add(key);
    result.push({ id: account.id, platform: account.platform, action });
  }
  return result;
}

type RefreshTarget = ReturnType<typeof refreshTargets>[number];
const routeKey = (row:RefreshTarget) => [row.platform, row.id, ...row.action].join(":");
const retryable = (error?: string) => !!error && !needsLogin(error) &&
  !["profile_paused","unsupported_cli","missing_cli","cancelled"].includes(error);

// Re-resolve the visible scope and login route. A changed profile must be
// explicitly selected again. An interrupted batch never queues untried rows.
export function retryTargets(scope: RefreshTarget[], retry: ReadonlySet<string> | undefined) {
  return retry?.size ? scope.filter(t => retry.has(routeKey(t))) : [];
}

async function request(action: string[]): Promise<QuotaReply> {
  try {
    const result = await collectJSON<QuotaReply>(["--account-usage", "quota", ...action]);
    if (typeof result?.ok === "boolean") return result;
  } catch { /* Do not reflect a CLI exception or authorization URL in the UI. */ }
  return { ok: false };
}

export function loginTicket() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
}
export function signIn(platform: Platform, target?: string): QuotaAction {
  const ticket = loginTicket();
  return target ? ["sign-in",platform,ticket,target] : ["sign-in",platform,ticket];
}
export async function cancelLogin() {
  const job = current.pending;
  if ((job?.[0] !== "sign-in" && job?.[0] !== "oauth-device") || current.cancelling) return;
  publish({ ...current, cancelling: true });
  // The second, tiny command may overtake Python startup on a cold machine.
  for (let i = 0; i < 4 && current.pending === job; i++) {
    const reply = await request(["cancel-login",job[2]]);
    if (reply.ok) return;
    if (reply.error !== "not_waiting") break;
    await new Promise(resolve => setTimeout(resolve, 350));
  }
  if (current.pending === job) publish({ ...current, cancelling: false });
}

let stopBatch = false;
export function stopRefresh() {
  if (current.pending?.[0] === "refresh-all") {
    stopBatch = true;
    publish({ ...current, cancelling: true });
  }
}
async function refreshGroup(targets: ReturnType<typeof refreshTargets>) {
  const results: Status[] = [];
  stopBatch = false;
  // Keep CLI subprocesses and requests bounded. Every individual failure is
  // recoverable and is attributed to that row only, never the next account.
  for (const {id,platform,action} of targets) {
    if (stopBatch) break;
    publish({ ...current, progress: {done: results.length,total: targets.length,id} });
    const reply = await request(action);
    const mismatch = reply.ok && (reply.id !== id || reply.platform !== platform || reply.verified !== true);
    const count = reply.ok && !mismatch && Number.isSafeInteger(reply.count) && reply.count! > 0 ? reply.count! : 0;
    results.push({ id, count, error: count ? undefined : mismatch ? "identity_mismatch"
      : reply.error ?? reply.warning ?? "refresh_failed" });
  }
  return { ok: true, results, total: targets.length, updated: results.filter(row => row.count).length };
}

export type Receipt = { reply: QuotaReply; report: Snapshot | null; message?: string; failed: boolean };
type Options = { period?: Period; accountId?: string; platform?: Platform; targets?: ReturnType<typeof refreshTargets>;
  connect?: () => Promise<QuotaReply> };

// One user-initiated job across all tabs. A browser login stays alive when the
// user changes pages. A result has to be bound to the intended identity.
export async function perform(action: QuotaAction, options: Options = {}): Promise<Receipt | undefined> {
  if (current.pending) return;
  const op = action[0];
  if (!["recover", "cache", "direct", "profile", "profile-state", "refresh-current", "login-confirmed", "auto",
        "sign-in", "join-current", "reserve", "refresh-all", "import-json", "import-agy", "oauth-device"].includes(op)) return;
  if (op === "refresh-all" && !options.targets?.length) return;
  if (op === "recover" && (action.length !== 2 || !["preview","apply","on","off"].includes(action[1]))) return;
  const privateLogin = op === "import-json" || op === "import-agy" || op === "oauth-device";
  if (privateLogin && !options.connect) return;
  const stale = new Map(current.stale);
  publish({ pending: action, stale, version: current.version });
  // Only the operation name and non-secret cancellation ticket are observable.
  // Never pass a login document or device code to the general collector.
  const reply: QuotaReply = privateLogin ? await Promise.resolve().then(options.connect!).catch(() => ({ ok: false }))
    : op === "refresh-all" ? await refreshGroup(options.targets!) : await request(action);
  if (op === "recover") {
    const r = reply.recovery;
    const scan = action[1] === "apply" || action[1] === "preview";
    const count = (n: number) => Number.isSafeInteger(n) && n >= 0;
    const failed = !reply.ok || typeof r?.automatic !== "boolean" ||
      (r.lastChange != null && (typeof r.lastChange.automatic !== "boolean" ||
        ![r.lastChange.at,r.lastChange.readings,r.lastChange.owners,r.lastChange.requests,r.lastChange.revoked,r.lastChange.tokens ?? 0].every(count))) ||
      (scan ? !Array.isArray(r.platforms) || r.applied !== (action[1] === "apply") || !count(r.added!) || !count(r.revoked ?? 0)
        || !r.platforms.every(row => row && ["codex","antigravity"].includes(row.platform) && Array.isArray(row.issues) &&
            [row.matched,row.unmatched,row.readings,row.requests,row.owners,row.conflicts,row.existing,row.revoked ?? 0].every(count)
            && (row.accounts == null || (Array.isArray(row.accounts) && row.accounts.every(a => a &&
              /^[a-f0-9]{16}$/.test(a.id) && [a.readings,a.owners,a.existing,a.conflicts,a.first ?? 0,a.last ?? 0,a.tokens ?? 0].every(count)
              && a.pools && !Array.isArray(a.pools) && typeof a.pools === "object" && Object.values(a.pools).every(count)))))
        : r.automatic !== (action[1] === "on"));
    const changed = !failed && action[1] === "apply" && reply.changed === true;
    // A preview and the startup preference do not invalidate displayed reports.
    // Release the job first so mounted account views can receive the refresh.
    publish({ stale, version: current.version + Number(changed) });
    if (changed) notifyAccountsChanged();
    return { reply, report: null, failed };
  }
  let message: string | undefined;
  let failed = !reply.ok;
  const target = op === "profile" || privateLogin ? options.accountId : op === "sign-in" ? action[3]
    : op === "refresh-current" || op === "login-confirmed" || op === "join-current" ? action[2] : undefined;
  const id = reply.id;
  for (const row of reply.results ?? []) {
    if (row.count || row.error === "profile_paused") stale.delete(row.id);
    else stale.set(row.id, row.error ?? "refresh_failed");
  }
  const isRefresh = op === "refresh-current" || op === "profile";
  const expectedPlatform = op === "profile" ? options.platform ?? "codex" : op === "refresh-current" ? action[1] : undefined;
  const invalidReply = isRefresh && reply.ok && (!reply.verified || !id || reply.platform !== expectedPlatform);
  if (target && isRefresh && reply.error === "profile_paused") stale.delete(target);
  else if (target && isRefresh && (!reply.ok || invalidReply || id !== target || !reply.count))
    stale.set(target, reply.error ?? (invalidReply || (id && id !== target) ? "identity_mismatch" : "no_limits"));
  if (op === "profile-state") {
    const pause = action[3] === "pause";
    failed = !reply.ok || reply.platform !== action[1] || id !== action[2] || reply.paused !== pause;
    if (failed) message = reply.error ? errorText(reply.error) : L("无法核实独立登录状态，请同步本机后重试。");
    else {
      stale.delete(action[2]);
      message = pause ? L("已暂停独立登录，授权和历史记录已保留。") : L("已恢复独立登录，可以刷新额度。");
    }
  } else if (target && (reply.error === "identity_mismatch" || reply.error === "account_changed" || (id && target !== id))) {
    failed = true;
    message = op === "login-confirmed" || op === "sign-in" || privateLogin
      ? L("登录的账号与所选账号不一致。请使用所选账号重新连接。")
      : L("当前登录的账号已变更，未更新所选账号的额度。");
  } else if (!reply.ok) {
    message = op === "import-json" && ["no_limits","no_account","unverified","protocol","request_failed"].includes(reply.error ?? "")
      ? L("无法用此文件核实订阅额度。请检查登录是否过期，或使用 OAuth 授权。")
      : privateLogin && op !== "import-agy" && reply.error === "isolation_failed" ? L("无法确认 Codex 登录目录已隔离，未添加账号。")
      : op === "oauth-device" && ["login_failed","protocol","timeout"].includes(reply.error ?? "")
      ? L("授权未完成。请确认已开启设备代码登录，或改用「官方登录」。")
      : errorText(reply.error);
  } else if ((op === "import-agy" || op === "import-json") && reply.imports) {
    const primary = reply.imports.find(r => r.id === id && r.status === (reply.verified ? "connected" : "pending"));
    failed = !!target || !id || !primary || reply.platform !== action[1] ||
      !(reply.verified === true || (op === "import-agy" && reply.verified === false && reply.pending && !reply.count));
    if (failed) message = errorText("unverified");
    else for (const row of reply.imports) {
      if (row.status !== "connected" || !row.id) continue;
      if (row.count) stale.delete(row.id);
      else stale.set(row.id, "no_limits");
    }
  } else if (invalidReply) {
    failed = true;
    message = errorText("unverified");
  } else if (op === "refresh-all") {
    const done = reply.results?.length ?? 0;
    const updated = reply.updated ?? 0;
    const skipped = (reply.total ?? done) - done;
    message = skipped ? L("已更新 %@ 个账号，%@ 个未更新，%@ 个未查询。",String(updated),String(done - updated),String(skipped))
      : updated === done ? L("已更新 %@ 个账号的额度。",String(updated))
      : L("已更新 %@ 个账号，%@ 个未更新。请查看卡片中的原因。",String(updated),String(done-updated));
    failed = !!done && !reply.updated;
  } else if (op === "auto") {
    message = action[1] === "on" ? L("已开启自动同步，每 10 分钟联网查询一次。") : L("已关闭自动同步。");
  } else if (op === "cache") {
    const count = reply.updated ?? reply.count ?? reply.total;
    message = count == null ? L("已同步本机记录。") : L("已同步 %@ 个账号的本机记录。", String(count));
  } else if (op === "reserve") {
    failed = !Array.isArray(reply.entries);
    message = failed ? errorText() : L("已登记 %@ 个新账号。", String(reply.added ?? 0));
  } else if ((privateLogin || op === "sign-in" || op === "join-current" || op === "login-confirmed") &&
      (!id || !reply.verified || reply.platform !== action[1])) {
    failed = true;
    message = errorText("unverified");
  } else if (id) {
    if (reply.warning) {
      stale.set(id, reply.warning);
      message = L("账号已连接，暂未读到额度。可以直接刷新，无需重新登录。");
    } else {
      if (reply.count) stale.delete(id);
      message = op === "join-current" ? L("已核实本机账号。") : reply.count
        ? L("已读取 %@ 个额度窗口。", String(reply.count)) : L("已核实账号，暂无可保存的额度窗口。");
    }
  }
  // Aborted or refused sign-ins have nothing to re-scan. A successful login
  // must never be turned into a login failure by a slow usage report.
  let report: Snapshot | null = null;
  if ((privateLogin && failed) || ((op === "sign-in" || op === "login-confirmed") &&
      ["cancelled","already_signed_in","login_in_progress","login_failed","unsupported_cli","isolation_failed"].includes(reply.error ?? ""))) {
    report = null;
  } else {
    invalidateAccounts();
    try {
      report = await loadAccounts(options.period ?? "7d");
      // The ordered profiles now own persisted failures. Retaining a duplicate
      // in memory would hide a healthy fallback or a later automatic recovery.
      for (const p of report.profiles ?? []) {
        if (p.id && !p.paused && p.error && stale.get(p.id) === p.error) stale.delete(p.id);
      }
      notifyAccountsChanged(true);
      if (reply.ok && op === "auto" && action[1] === "on" && typeof window.dispatchEvent === "function")
        window.dispatchEvent(new Event("tokei:poll-now"));
    } catch {
      message = L("额度列表读取失败，请再同步一次。");
      if (!(reply.verified && reply.id) && op !== "reserve" && !(op === "import-agy" && reply.imports)) failed = true;
    }
  }
  const retry = op === "refresh-all" && report ? new Set(reply.results?.flatMap((row,i) => {
    const original = options.targets?.[i];
    return original && row.id === original.id && !row.count && retryable(row.error ?? undefined) ? [routeKey(original)] : [];
  })) : undefined;
  publish({ message, failed, stale, retry, selected: failed ? undefined : id, transient: failed ? undefined : reply.transient,
    transientContext: !failed && report && reply.transient?.length ? identitySet(report) : undefined,
    verified: !failed && reply.verified, version: current.version + 1 });
  return { reply, report, message, failed };
}
export function dismissMessage() {
  if (!current.pending) publish({ stale: current.stale, version: current.version });
}
