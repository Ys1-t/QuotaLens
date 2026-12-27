import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime=await testRuntime();
const original=globalThis.fetch;
const {prepareImports:prepare,importRows:run,MAX_IMPORT_BYTES,discardImports}=await runtime.load("src/lib/accountImports.ts");
const prepareImports=(docs,target=false)=>prepare(docs,"antigravity",target);
const importRows=(rows,options)=>run(rows,{platform:"antigravity",...options});
const {importAntigravity}=await runtime.load("src/lib/accountConnect.ts");
const {perform,actionState}=await runtime.load("src/lib/quotaActions.ts");
const {invalidateAccounts}=await runtime.load("src/lib/accountUsage.ts");
const token="1//synthetic-fixture-a", next="1//synthetic-fixture-b", id="a".repeat(16);
const pendingId="d".repeat(16), email="fixture@example.com";
const record={refresh_token:token,oauth_client_key:"antigravity_unified",email};
const verified={ok:true,id,platform:"antigravity",verified:true,count:2,existing:false};
const registered={...verified,id:pendingId,verified:false,pending:true,count:0};
const input=data=>({text:typeof data==="string"?data:JSON.stringify(data)});
const prep=(...data)=>prepareImports(data.map(input));
const job={stopped:()=>false,progress:()=>{},send:async()=>verified};
const op=["import-agy","antigravity"];
afterEach(()=>{globalThis.fetch=original;invalidateAccounts();runtime.clear();});
after(()=>runtime.close());

test("Cockpit exports support BOM, arrays, multiple documents, nested aliases, direct grants and pending entries",()=>{
  const p=prep("\ufeff"+JSON.stringify([record,record]),{accounts:[{token:{refreshToken:next,email}}]},
    {email,pending_oauth:true,refresh_token:token},token+"\n"+next);
  assert.deepEqual(p.preview,{total:6,ready:5,pending:1,invalid:0,duplicates:1,other:0,formats:["Cockpit","Refresh Token"]});
  assert.equal(JSON.parse(p.rows[0].payload).oauth_client_key,"antigravity_unified");
  assert.equal(p.rows[1].payload,undefined);
  assert.equal(JSON.parse(p.rows[2].payload).token.refreshToken,next);
  assert.equal(p.rows[3].payload.includes(token),false);
  assert.equal(p.rows[4].payload,token);
  assert.ok(!JSON.stringify(p.preview).includes("fixture"));
  discardImports(p.rows);
  assert.ok(!JSON.stringify(p).includes("fixture"));
});

test("strip extraneous secrets and quota hints, block foreign login shapes, escaped duplicate keys and target batches",()=>{
  const p=prep({...record,account_password:"private",access_token:"private",two_factor_secret:"private",
    mail_url:"private",tags:["private"],notes:"private",quota:{remaining:80},token:{phone_number:"private"}});
  assert.deepEqual(JSON.parse(p.rows[0].payload),{...record,token:{}});
  for (const v of [{...record,tokens:{}},{...record,OPENAI_API_KEY:"x"},{email,access_token:"access"},
    {email,refresh_token:""},{token:"bad"},{refreshToken:token,refresh_token:next},
    {refreshToken:token,token:{refresh_token:next}},null,"{}", "[", ["bad"], "1//bad", {email,pendingOAuth:true,refreshToken:7}])
    assert.equal(prep(v).preview.ready,0);
  assert.equal(prep('{"email":"a@example.com","\\u0065mail":"b@example.com"}').preview.error,"json_invalid");
  assert.equal(prepareImports([input([record,record])],true).preview.error,"json_multiple");
  assert.equal(prepareImports([input({email})],true).preview.error,"agy_pending_only");
  assert.equal(prepareImports([input([record])],true).preview.ready,1);
});

test("bound count, total size, depth and byte size per entry before dispatch",()=>{
  assert.equal(prep(Array(101).fill({email})).preview.error,"json_batch_limit");
  assert.equal(prep("x".repeat(MAX_IMPORT_BYTES+1)).preview.error,"json_batch_limit");
  assert.equal(prep({...record,notes:"字".repeat(90000)}).preview.error,"json_too_large");
  assert.equal(prep("[".repeat(34)+"0"+"]".repeat(34)).preview.error,"json_invalid");
  assert.equal(prep(Array(100).fill({email})).preview.total,100);
  assert.equal(prepareImports([{text:token,file:true}]).preview.error,"json_invalid");
  const issues=prep([{...record,platform:"codex"},{email,access_token:"short-lived"}]).preview.issues;
  assert.deepEqual(issues,[{index:1,error:"other_platform"},{index:2,error:"agy_invalid_token"}]);
});

test("pasted grants count non-empty records across blank lines and documents before deduplication",()=>{
  const lines=Array.from({length:100},(_,i)=>token+"-"+i);
  const paste=lines.join("\r\n  \r\n\n");
  const all=prep(paste);
  assert.equal(all.preview.total,100);
  assert.equal(all.preview.ready,100);
  assert.deepEqual(all.rows.map(row=>row.payload),lines);
  discardImports(all.rows);
  for (const result of [prep(paste+"\n\n"+token),prep(paste+"\n"+lines[0]),prep(token,paste)]) {
    assert.equal(result.preview.error,"json_batch_limit");
    assert.deepEqual(result.rows,[]);
  }
  const target=prepareImports([input(token+"\n".repeat(200)+next)],true);
  assert.equal(target.preview.error,"json_multiple");
  assert.deepEqual(target.rows,[]);
});

test("send serially and continue on individual invalid, unreadable and refused entries, suppress raw backend errors",async()=>{
  const p=prepareImports([input([record,record,{email}]),{error:"json_file"},input("bad"),input(next)]);
  const indices=[];
  let active=false;
  const res=await importRows(p.rows,{...job,progress:i=>indices.push(i),send:async value=>{
    assert.equal(active,false);active=true;await Promise.resolve();active=false;
    if(value===next)return {ok:false,error:"raw "+next};
    return value.includes(token)?{...verified,access_token:"private",email}:registered;
  }});
  assert.deepEqual(indices,[1,3,6]);
  assert.deepEqual(res.imports.map(r=>r.status),["connected","duplicate","pending","failed","failed","failed"]);
  assert.equal(res.imports.at(-1).error,"unverified");
  assert.equal(res.id,id);
  assert.doesNotMatch(JSON.stringify([p,res]),/fixture|private/);
});

test("stop after the active row, discard leftovers and validate receipts against the chosen identity",async()=>{
  let sent=0;
  const {rows}=prep(token,next);
  const res=await importRows(rows,{...job,stopped:()=>sent>0,send:async()=>{sent++;return verified;}});
  assert.equal(sent,1);
  assert.deepEqual(res.imports.map(r=>r.status),["connected","skipped"]);
  assert.doesNotMatch(JSON.stringify(rows),/fixture/);
  for (const val of [registered,{...verified,id:pendingId},{...verified,platform:"codex"},{...verified,verified:false},
     {...verified,count:-1},{...verified,existing:undefined}]) {
    const result=await importRows(prep(record).rows,{...job,expected:id,send:async()=>val});
    assert.equal(result.ok,false);
  }
  assert.equal((await importRows(prep({email}).rows,job)).ok,false);
  assert.equal((await importRows(prep(token).rows,{...job,send:async()=>{throw Error(next);}})).error,"request_failed");
});

test("no URL fallback and no secrets in shared state, only one grouped reload per batch",async()=>{
  const seen=[];
  globalThis.fetch=async url=>{
    seen.push(new URL(url,"https://test.invalid").searchParams.getAll("arg"));
    return new Response(JSON.stringify({period:"today",now:Math.floor(Date.now()/1000),since:1,
      warnings:[],unassigned:[],accounts:[{id,platform:"antigravity",active:false,windows:[]}]}));
  };
  assert.deepEqual(await importAntigravity(token),{ok:false,error:"desktop_only"});
  assert.equal(await perform(op),undefined);
  assert.equal(seen.length,0);
  const result=await perform(op,{period:"today",connect:async()=>importRows(prep(token,{email}).rows,
    {...job,send:async payload=>{
      assert.deepEqual(actionState().pending,op);
      assert.doesNotMatch(JSON.stringify(actionState()),/fixture/);
      return payload===token?verified:registered;
    }})});
  assert.equal(result.failed,false);
  assert.equal(result.reply.imports.length,2);
  assert.equal(actionState().selected,id);
  assert.deepEqual(seen,[["--account-usage","today","--local-only","--all-periods"]]);
  const refused=await perform(op,{accountId:pendingId,connect:async()=>({...registered,imports:[{index:1,status:"pending",id:pendingId}]})});
  assert.equal(refused.failed,true);
  assert.equal(seen.length,1);
});
