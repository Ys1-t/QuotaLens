import type { QuotaReply } from "./quotaActions";
import type { Platform } from "./accountUsage";

import { isObject, normalizeRecord, rawGrant, repetitionKey, type PrivateRow as Row, type Format } from "./importFormats";

export const MAX_IMPORT_ROWS = 100;
export const MAX_IMPORT_BYTES = 4 * 1024 * 1024;
export const MAX_LOGIN_JSON = 256 * 1024;
const encoder = new TextEncoder();
export type ImportDocument = {text:string; file?:boolean} | {error:"json_file"};
export type ImportResult = {
  index:number; status:"other"|"connected"|"pending"|"duplicate"|"failed"|"skipped";
  id?:string; count?:number; existing?:boolean; error?:string;
};
export type ImportPreview = { total:number; ready:number; pending:number; duplicates:number; invalid:number; error?:string;
  formats?:Format[]; other?:number; issues?:{index:number;error:string}[] };
export type Prepared = {rows:Row[]; preview:ImportPreview};
const refuse = (error:string):Prepared =>
  ({rows:[],preview:{total:0,ready:0,pending:0,duplicates:0,invalid:0,error}});

// JSON.parse alone silently takes the last duplicate email or grant. Check
// escaped keys too, before splitting an array into individual native requests.
function uniqueKeys(text:string) {
  const seen:Set<string>[] = [];
  let depth=0;
  for (const m of text.matchAll(/"(?:[^"\\]|\\.)*"|[\[\]{}]/g)) {
    const item=m[0];
    if (item==="{" || item==="[") {
      if (++depth>32) return false;
      if (item==="{") seen.push(new Set());
    } else if (item==="}" || item==="]") {
      depth--;
      if (item==="}") seen.pop();
    } else {
      let i=m.index!+item.length;
      while (i<text.length && /\s/.test(text[i])) i++;
      if (text[i]!==":") continue;
      const key=JSON.parse(item);
      const keys=seen[seen.length-1];
      if (!keys || keys.has(key)) return false;
      keys.add(key);
    }
  }
  return true;
}

const header=new Set(["type","version","exported_at","proxies","accounts","skipped_shadows"]);
const dataHeader=new Set(["code","message","data","skip_default_group_bind"]);

// A Sub2API export can omit both type and version. Only unwrap documented
// collections, never search through arbitrary metadata for a token-like value.
function unwrap(value:unknown,platform:Platform) {
  let root=value;
  if (isObject(root) && isObject(root.data) && "accounts" in root.data) {
    if (Object.keys(root).some(k=>!dataHeader.has(k)) || ("code" in root && root.code!==0)) return null;
    root=root.data;
  } else if (isObject(root) && platform==="codex" && Object.keys(root).length===1) {
    const key=Object.keys(root)[0];
    if (["auth","account","data"].includes(key)) root=root[key];
  }
  if (isObject(root) && "accounts" in root) {
    if (Object.keys(root).some(k=>!header.has(k)) ||
        ("type" in root && root.type!=="" && root.type!=="sub2api-data" && root.type!=="sub2api-bundle") ||
        ("version" in root && root.version!==0 && root.version!==1) ||
        (root.proxies!=null && !Array.isArray(root.proxies))) return null;
    const sub=Object.keys(root).length>1;
    if (!Array.isArray(root.accounts)) {
      if (sub || platform!=="codex" || !isObject(root.accounts)) return null;
      return {list:[root.accounts],sub:false};
    }
    return {list:root.accounts,sub};
  }
  return {list:Array.isArray(root)?root:[root],sub:false};
}

function parseDocument(text:string,platform:Platform,file:boolean,available:number):Row[] {
  if (!text) return [{error:"json_invalid"}];
  if (!text.startsWith("[") && !text.startsWith("{")) {
    if (file || platform==="codex") return [{error:"json_invalid"}];
    // Count records, not physical lines. Stop as soon as the remaining
    // batch limit is exceeded, without silently dropping the end of a paste.
    const rows: Row[] = [];
    for (const [line] of text.matchAll(/[^\r\n]+/g)) {
      const token = line.trim();
      if (!token) continue;
      if (rows.length >= available) return [{error:"json_batch_limit"}];
      rows.push(rawGrant(token));
    }
    return rows;
  }
  try {
    const root:unknown=JSON.parse(text);
    if (!uniqueKeys(text)) return [{error:"json_invalid"}];
    const group=unwrap(root,platform);
    if (!group || !group.list.length) return [{error:"json_envelope"}];
    if (group.list.length>available) return [{error:"json_batch_limit"}];
    return group.list.map((item:unknown)=>{
      const raw=JSON.stringify(item);
      if (raw.length>MAX_LOGIN_JSON || encoder.encode(raw).length>MAX_LOGIN_JSON)
        return {error:"json_too_large"};
      return normalizeRecord(item,platform,group.sub);
    });
  } catch {return [{error:"json_invalid"}];}
}

export function prepareImports(documents:ImportDocument[],platform:Platform,target=false):Prepared {
  const rows:Row[]=[];
  let bytes=0;
  if (documents.length>MAX_IMPORT_ROWS) return refuse("json_batch_limit");
  for (const doc of documents) {
    if ("error" in doc) rows.push({error:doc.error});
    else {
      if (doc.text.length>MAX_IMPORT_BYTES || (bytes+=encoder.encode(doc.text).length)>MAX_IMPORT_BYTES)
        return refuse("json_batch_limit");
      const batch=parseDocument(doc.text.trim(),platform,!!doc.file,MAX_IMPORT_ROWS-rows.length);
      if (batch[0]?.error==="json_batch_limit") return refuse("json_batch_limit");
      rows.push(...batch);
    }
    if (rows.length>MAX_IMPORT_ROWS) return refuse("json_batch_limit");
  }
  if (target && rows.length!==1) return refuse("json_multiple");
  if (target && rows[0]?.pending) return refuse("agy_pending_only");
  const seen=new Set<string>(), formats=new Set<Format>();
  for (const row of rows) if (row.payload) {
    if (row.format) formats.add(row.format);
    const key=repetitionKey(row.payload,platform);
    if (seen.has(key)) {delete row.payload;row.duplicate=true;}
    else seen.add(key);
  }
  const ready=seen.size;
  const other=rows.filter(r=>r.error==="other_platform").length;
  if (!ready && rows.length===1) {
    const failed=refuse(rows[0].error ?? "json_invalid");
    if (!target && rows[0].registrationEmail) failed.rows=rows;
    return failed;
  }
  const preview:ImportPreview={total:rows.length,ready,pending:rows.filter(r=>r.payload && r.pending).length,
    duplicates:rows.filter(r=>r.duplicate).length, invalid:rows.filter(r=>r.error && r.error!=="other_platform").length,
    other,formats:[...formats]};
  if (!ready) preview.issues=rows.map(({error},i)=>({index:i+1,error:error ?? "json_invalid"}));
  return {rows,preview};
}

export function takeRegistrationEmails(rows:Row[]) {
  const emails=new Set<string>();
  for (const row of rows) {
    if (row.registrationEmail) emails.add(row.registrationEmail);
    delete row.registrationEmail;
  }
  return [...emails];
}
export function discardImports(rows:Row[]) {
  for (const row of rows) {delete row.payload; delete row.registrationEmail;}
}

const errors = new Set(("agy_invalid_token agy_invalid_grant agy_ambiguous agy_pending_only agy_json_unsupported "+
  "json_invalid json_multiple json_too_large json_incomplete json_unsupported no_limits desktop_only invalid_argument identity_mismatch account_changed "+
  "profile_paused refresh_in_progress storage invalid_profile isolation_failed cleanup_failed unsupported_cli "+
  "request_failed timeout unavailable protocol no_account unverified cancelled").split(" "));
type Run = {platform:Platform; expected?:string; send:(payload:string, expected?:string)=>Promise<QuotaReply>;
  progress:(index:number,total:number)=>void; stopped:()=>boolean};
export async function importRows(rows:Row[],run:Run):Promise<QuotaReply> {
  const imports:ImportResult[]=[];
  try {
    if (!rows.length || rows.length>MAX_IMPORT_ROWS || (run.expected && rows.length!==1))
      return {ok:false,error:"json_multiple"};
    for (const [i,row] of rows.entries()) {
      const index=i+1;
      if (row.error==="other_platform") {imports.push({index,status:"other"});continue;}
      if (row.duplicate) {imports.push({index,status:"duplicate"});continue;}
      if (!row.payload) {imports.push({index,status:"failed",error:row.error ?? "json_invalid"});continue;}
      if (run.stopped()) {imports.push({index,status:"skipped"});continue;}
      run.progress(index,rows.length);
      let out:QuotaReply;
      try { out=await run.send(row.payload,run.expected); }
      catch { out={ok:false,error:"request_failed"}; }
      finally { delete row.payload; }
      const {id,count,existing}=out;
      const known=out.ok===true && out.platform===run.platform && typeof id==="string" && /^[0-9a-f]{16}$/.test(id) &&
        typeof existing==="boolean" && typeof count==="number" && Number.isSafeInteger(count) && count>=0;
      if (known && run.platform==="antigravity" && !run.expected && row.pending && out.pending===true && out.verified===false && count===0) {
        imports.push({index,status:"pending",id,count,existing});
      } else if (known && !row.pending && out.verified===true && !out.pending && (run.platform==="antigravity" || count>0) && (!run.expected || id===run.expected)) {
        imports.push({index,status:"connected",id,count,existing});
      } else {
        const error=out.ok && run.expected && id!==run.expected ? "identity_mismatch" :
          !out.ok && out.error && errors.has(out.error) ? out.error : "unverified";
        imports.push({index,status:"failed",error});
      }
    }
    const first=imports.find(r=>r.status==="connected") ?? imports.find(r=>r.status==="pending");
    if (!first) return {ok:false,error:imports[0]?.error ?? "unverified",imports:imports.length>1?imports:undefined};
    const verified=first.status==="connected";
    return {ok:true,platform:run.platform,id:first.id,verified,pending:!verified,count:first.count,
      existing:first.existing,warning:verified && !first.count?"no_limits":undefined,
      imports:imports.length>1 || !verified ? imports:undefined};
  } finally { discardImports(rows); }
}
