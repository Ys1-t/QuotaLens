import type { Platform } from "./accountUsage";

type RecordJSON = Record<string,unknown>;
export type Format = "CPA" | "Sub2API" | "Cockpit" | "auth.json" | "Refresh Token" | "JSON";
export type PrivateRow = {
  payload?: string; error?: string; duplicate?: boolean; pending?: boolean; format?: Format;
  registrationEmail?:string;
};
export const isObject = (v:unknown):v is RecordJSON => v!==null && typeof v==="object" && !Array.isArray(v);
const has = (v:RecordJSON, keys:string[]) => keys.some(k=>Object.prototype.hasOwnProperty.call(v,k));
const kind = (v:unknown) => typeof v==="string" ? v.trim().toLowerCase() : "";
const compact = (key:string)=>key.replace(/[-_]/g,"").toLowerCase();
const grant = /^1\/\/[A-Za-z0-9._~-]{13,8189}$/;
const refresh = ["refresh_token","refreshToken"], access = ["access_token","accessToken"], id = ["id_token","idToken"];
const tokens = [...id,...access,...refresh];
const common = ["type","platform","provider","auth_mode","authMode","email"];
const routeKeys = new Set(("baseurl apibase apibaseurl apiurl upstream upstreamurl endpoint endpointurl "+
  "custombaseurl customendpoint tokenurl tokenuri authurl authuri oauthurl oauthendpoint tokenendpoint "+
  "route customroute headers customheaders clientsecret oauthclientsecret").split(" "));
const nonOAuth = new Set(("apikey googleapikey geminiapikey openaiapikey personalaccesstoken agentidentity "+
  "bedrockapikey bedrockaccesskeys serviceaccount privatekey privatekeyid privatekeyfile authorizeduser "+
  "sessiontoken cookie").split(" "));

function blocked(o:RecordJSON) {
  return Object.keys(o).some(k=>{
    const n=compact(k);
    return (nonOAuth.has(n)||routeKeys.has(n)) && o[k]!=null && o[k]!=="";
  }) || ["openai_auth_mode","openaiAuthMode"].some(k=>k in o && !["oauth","chatgpt"].includes(kind(o[k])));
}

// Project only supported scalar fields. Selections never copy arbitrary profile
// data, proxy inventories, fingerprints, password notes, quotas or API URLs.
function select(o:RecordJSON,keys:string[]):RecordJSON {
  const out:RecordJSON={};
  for (const k of keys) if (Object.prototype.hasOwnProperty.call(o,k)) {
    const v=o[k];
    if (v!==null && typeof v!=="string" && typeof v!=="boolean" && typeof v!=="number")
      throw new TypeError("invalid_field");
    out[k]=["type","platform","provider"].includes(k) && typeof v==="string" ? kind(v) : v;
  }
  return out;
}

const codexIdentity = ["account_id","accountId","chatgpt_account_id","chatgptAccountId","chatgpt_user_id","chatgptUserId"];
function codex(root:RecordJSON,sub:boolean):PrivateRow {
  const container="tokens" in root?"tokens":"credentials" in root?"credentials":null;
  const nested=container?root[container]:root;
  if (!isObject(nested) || ("tokens" in root && "credentials" in root) || "token" in root ||
      (container && (has(root,tokens) || has(nested,["token","tokens","credentials"])))) return {error:"json_invalid"};
  if (blocked(nested) || (root.api_provider_mode!=null && root.api_provider_mode!=="openai_builtin") ||
      ("type" in root && !["codex","chatgpt",...(sub?["oauth"]:[])].includes(kind(root.type))) ||
      (sub && (kind(root.platform)!=="openai" || kind(root.type)!=="oauth" || container!=="credentials")) ||
      [root,nested].some(o=>("provider" in o && !["openai","codex","chatgpt"].includes(kind(o.provider))) ||
        ("platform" in o && !["openai","codex","chatgpt"].includes(kind(o.platform))) ||
        ["auth_mode","authMode"].some(k=>k in o && !["chatgpt","oauth"].includes(kind(o[k]))) ||
        !!(o.account_password||o.two_factor_secret||o.egress_proxy_url||o.proxy_url||o.use_siwc||o.siwc) ||
        ["agent_identity","personal_access_token","agentIdentity","personalAccessToken"].some(k=>!!o[k])) ||
      (container && "type" in nested && !["codex","chatgpt","oauth"].includes(kind(nested.type))))
    return {error:"json_unsupported"};
  const format:Format=sub?"Sub2API":kind(root.auth_mode??root.authMode)==="oauth" ||
    has(root,["tags","account_structure","account_name","group"])?"Cockpit":
    container==="tokens"?"auth.json":kind(root.type)==="codex"?"CPA":"JSON";
  for (const names of [id,access,refresh]) {
    const keys=names.filter(k=>k in nested);
    if (keys.length>1) return {error:"json_invalid",format};
    const v=nested[keys[0]];
    if (typeof v!=="string" || !v.trim()) return {
      error:sub || has(nested,tokens) || has(root,["type","auth_mode","authMode"])?"json_incomplete":"json_unsupported",format
    };
  }
  if (grant.test(String(nested.refresh_token??nested.refreshToken))) return {error:"other_platform"};
  // Reject duplicate aliases before deduplication so a contradictory entry
  // can never hide the sound one in a later file.
  const workspace=["account_id","accountId","chatgpt_account_id","chatgptAccountId"];
  const contexts=(container ? [root,nested] : [root]).flatMap(o=>workspace.filter(k=>k in o));
  if (contexts.length>1) return {error:"json_invalid",format};
  if (sub && has(root,[...codexIdentity,"auth_mode","authMode","provider"])) return {error:"json_unsupported",format};
  const cleaned=select(root,[...common,...codexIdentity,"last_refresh","lastRefresh"]);
  const body=select(nested,[...tokens,...codexIdentity,"email","login_owner_id"]);
  if (container && "oauth_provenance" in nested) {
    const meta=nested.oauth_provenance;
    if (meta!=null && (!isObject(meta)||Object.keys(meta).some(k=>!["issuer","client_id"].includes(k))))
      return {error:"json_unsupported"};
    if (isObject(meta)) body.oauth_provenance=select(meta,["issuer","client_id"]);
  }
  if (container) cleaned[container]=body;
  else Object.assign(cleaned,body);
  return {payload:JSON.stringify(cleaned),format};
}

const agFields=[...common,...refresh,"account_email","accountEmail","oauth_client","oauthClient","oauth_client_key",
  "oauthClientKey","unified","pending_oauth","pendingOAuth","authorization_status","authorizationStatus",
  "auth_type","authType","token_type","tokenType"];
const agForeign = new Set("clientid oauthclientid oauthtype chatgptaccountid geminicli".split(" "));
function antigravity(root:RecordJSON,sub:boolean):PrivateRow {
  const container=sub?"credentials":"token";
  if ("tokens" in root || (sub && ("token" in root || kind(root.platform)!=="antigravity" || kind(root.type)!=="oauth")) ||
      (!sub && "credentials" in root)) return {error:"agy_json_unsupported"};
  const nested=root[container];
  if (isObject(nested) && has(nested,["tokens","token","credentials","accounts"])) return {error:"agy_json_unsupported"};
  const objects=isObject(nested)?[root,nested]:[root];
  const tagged=objects.some(o=>[o.platform,o.provider,o.type].some(t=>["antigravity","agy"].includes(kind(t))));
  let hasEmail=false, pending=false, hasAccess=false;
  const grants:string[]=[];
  for (const o of objects) {
    if (blocked(o) || Object.keys(o).some(k=>agForeign.has(compact(k))) ||
      ("platform" in o && !["antigravity","agy"].includes(kind(o.platform))) ||
      ("provider" in o && !["antigravity","agy","google"].includes(kind(o.provider))) ||
      ("type" in o && !["antigravity","agy","oauth"].includes(kind(o.type))) ||
      (!tagged && (kind(o.provider)==="google" || kind(o.type)==="oauth" || has(o,["expiry_date","expiryDate"]))))
      return {error:"agy_json_unsupported"};
    hasEmail ||= [o.email,o.account_email,o.accountEmail].some(v=>typeof v==="string" && v.includes("@"));
    pending ||= o.pending_oauth===true || o.pendingOAuth===true ||
      [o.authorization_status,o.authorizationStatus].some(x=>["pending","pending_oauth"].includes(kind(x)));
    hasAccess ||= [...access,...id].some(k => o[k]!=null && o[k]!=="");
    if (refresh.every(k=>k in o)) return {error:"agy_ambiguous"};
    for (const k of refresh) if (k in o) {
      const value=o[k];
      if (value!==null && typeof value!=="string") return {error:"agy_invalid_token"};
      grants.push(value ?? "");
    }
  }
  const format:Format=sub?"Sub2API":kind(root.type)==="antigravity"?"CPA":"Cockpit";
  const invalid:PrivateRow={error:"agy_invalid_token",format};
  if (container in root && !isObject(nested) && !(pending && !sub && nested===null)) return invalid;
  if (grants.some(v=>(v || !pending) && !grant.test(v))) return invalid;
  if (new Set(grants.filter(Boolean)).size>1) return {error:"agy_ambiguous",format};
  if ((!grants.some(Boolean) || pending) && hasAccess) return invalid;
  if (!pending && ((!grants.length && tagged) || (sub && (!isObject(nested) || !has(nested,refresh)))))
    return invalid;
  if (!hasEmail && (pending || !grants.length)) return {error:pending?"agy_pending_only":"agy_json_unsupported",format};
  const picked=objects.map(o=>select(o,agFields));
  if (pending) for (const o of picked) for (const k of refresh) delete o[k];
  if (picked[1]) picked[0][container]=picked[1];
  return {payload:JSON.stringify(picked[0]),pending:pending||!grants.length,format};
}

export function normalizeRecord(value:unknown,platform:Platform,envelope=false):PrivateRow {
  const unsupported={error:platform==="codex"?"json_unsupported":"agy_json_unsupported"};
  if (!isObject(value) || "accounts" in value) return unsupported;
  const service=kind(value.platform), type=kind(value.type);
  const sub=envelope || ("credentials" in value && ("platform" in value || type==="oauth"));
  if (service && !(platform==="codex"?["openai","codex","chatgpt"]:["antigravity","agy"]).includes(service))
    return {error:"other_platform"};
  if ((!service && ((platform==="codex" && ["antigravity","agy","gemini"].includes(type)) ||
      (platform==="antigravity" && ["codex","chatgpt"].includes(type)))) ||
      (platform==="codex" && !type && !service && (has(value,["pending_oauth","pendingOAuth","oauth_client_key"]) ||
        (typeof value.refresh_token==="string" && grant.test(value.refresh_token))))) return {error:"other_platform"};
  if (sub && (type!=="oauth" || !isObject(value.credentials))) return {error:"non_oauth"};
  if (blocked(value) || (type && ["api_key","apikey","agentidentity","personalaccesstoken"].includes(type))) return {error:"non_oauth"};
  if (sub && blocked(value.credentials as RecordJSON)) return {error:"non_oauth"};
  try {
    const result=platform==="codex" ? codex(value,sub) : antigravity(value,sub);
    // An incomplete export is never a verified sign-in. Offer a separate,
    // explicit address-only registration for unambiguous, labeled entries.
    if ((sub || ["codex","chatgpt","antigravity","agy"].includes(type)) &&
        (result.error==="json_incomplete" || result.error==="agy_invalid_token")) {
      const nested=value[sub?"credentials":platform==="codex"?"tokens":"token"];
      const objects=isObject(nested)?[value,nested]:[value];
      const emails=objects.flatMap(o=>["email","account_email","accountEmail"].filter(k=>k in o).map(k=>o[k]));
      const clean=emails.map(v=>typeof v==="string"?v.trim().toLowerCase():"");
      const missingGrant=platform==="codex" || objects.every(o=>refresh.every(k=>o[k]==null || o[k]===""));
      if (missingGrant && new Set(clean).size===1 && clean[0]?.length<=165 && /^[^\s@]+@[^\s@]+$/.test(clean[0]))
        result.registrationEmail=clean[0];
    }
    return result;
  }
  catch { return {error:"json_invalid"}; }
}

export function rawGrant(value:string):PrivateRow {
  return grant.test(value) ? {payload:value,format:"Refresh Token"} : {error:"agy_invalid_token"};
}

// In-memory comparisons only. A repeated export of the same Codex token set
// often has different file metadata, but must not refresh the grant twice.
export function repetitionKey(payload:string,platform:Platform):string {
  if (platform!=="codex") return payload;
  const o=JSON.parse(payload);
  const t=o.tokens??o.credentials??o;
  return JSON.stringify([t.id_token??t.idToken, t.access_token??t.accessToken,
    t.refresh_token??t.refreshToken, t.account_id??t.accountId??t.chatgpt_account_id??
    t.chatgptAccountId??o.account_id??o.accountId, t.oauth_provenance, t.login_owner_id]);
}
