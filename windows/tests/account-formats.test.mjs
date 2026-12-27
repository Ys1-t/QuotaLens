import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime=await testRuntime(), saved=globalThis.fetch;
const {prepareImports,importRows,discardImports,takeRegistrationEmails}=await runtime.load("src/lib/accountImports.ts");
const {perform,actionState}=await runtime.load("src/lib/quotaActions.ts");
const {invalidateAccounts}=await runtime.load("src/lib/accountUsage.ts");
const {importLogin,importAntigravity}=await runtime.load("src/lib/accountConnect.ts");
afterEach(()=>{globalThis.fetch=saved;invalidateAccounts();runtime.clear();});
after(()=>runtime.close());

const id="a".repeat(16), second="b".repeat(16);
const email="qa@example.org";
const tokens={id_token:"fixture-id",access_token:"fixture-access",refresh_token:"fixture-refresh"};
const cpa={...tokens,email,account_id:"workspace",last_refresh:"",expired:"",type:"codex",codex_fingerprint_mode:"ignore"};
const sub={platform:"openai",type:"oauth",name:"private-tag",proxy_key:"ignore",priority:50,concurrency:3,
  credentials:{...tokens,email,chatgpt_account_id:"workspace",chatgpt_user_id:"user",organization_id:"org",client_id:"ignored"},
  extra:{quota:100,notes:"untrusted"}};
const agToken="1//fiction-account-a";
const cpaAG={type:"antigravity",access_token:"discard",refresh_token:agToken,oauth_client:"unified",project_id:"discard",email};
const subAG={platform:"antigravity",type:"oauth",credentials:{refresh_token:agToken,access_token:"discard",email,plan_type:"untrusted",project_id:"discard"}};
const envelope=accounts=>({type:"sub2api-data",version:1,exported_at:"2026-01-01T00:00:00Z",
  accounts,proxies:[{url:"https://invalid.example",password:"secret-never-sent"}]});
const docs=(...items)=>items.map(item=>({text:typeof item==="string"?item:JSON.stringify(item)}));
const choose=(platform,...items)=>prepareImports(docs(...items),platform);
const codex=(...items)=>choose("codex",...items);
const ag=(...items)=>choose("antigravity",...items);
const verified={ok:true,platform:"codex",id,verified:true,existing:false,count:2};
const run={platform:"codex",progress:()=>{},stopped:()=>false,send:async()=>verified};

test("CPA, Cockpit portable exports and native auth.json preserve the sign-in and drop metadata",()=>{
  for(const [v,format] of [[cpa,"CPA"],[{...cpa,tags:["private-tag"],account_name:"private-tag"},"Cockpit"],
      [{type:"codex",tokens,OPENAI_API_KEY:null,last_refresh:""},"auth.json"],
      [{auth_mode:"oauth",email,tokens,api_provider_mode:"openai_builtin",quota:100},"Cockpit"]]){
    const p=codex(v);
    assert.equal(p.preview.ready,1);assert.deepEqual(p.preview.formats,[format]);
    assert.doesNotMatch(p.rows[0].payload,/ignore|fingerprint|private-tag|quota/);
    const data=JSON.parse(p.rows[0].payload);
    assert.equal((data.tokens??data).access_token,tokens.access_token);
    discardImports(p.rows);assert.doesNotMatch(JSON.stringify(p),/fixture|@/);
  }
});

test("both platforms parse real Sub2API envelope shapes and filter only the selected OAuth rows",()=>{
  const bundle=envelope([sub,subAG,{platform:"gemini",type:"oauth",credentials:{refresh_token:agToken}}]);
  for(const value of [bundle,bundle.accounts,{...bundle,type:"sub2api-bundle"},
    {accounts:bundle.accounts,exported_at:bundle.exported_at,proxies:[],skipped_shadows:1},
    {code:0,message:"success",data:bundle},{data:{accounts:bundle.accounts},skip_default_group_bind:true},
    {type:"",version:0,accounts:bundle.accounts}]) {
    for(const platform of ["codex","antigravity"]) {
      const p=choose(platform,value);
      assert.deepEqual(p.preview.formats,["Sub2API"]);
      assert.equal(p.preview.total,3);assert.equal(p.preview.ready,1);
      assert.equal(p.preview.other,2);assert.equal(p.preview.invalid,0);
      const payload=p.rows.find(r=>r.payload).payload;
      assert.doesNotMatch(payload,/ignore|discard|proxy|extra|private-tag|secret|untrusted|https:|plan_type/);
      const item=JSON.parse(payload);
      if(platform==="codex") {
        assert.equal(item.platform,"openai");assert.equal(item.credentials.chatgpt_account_id,"workspace");
        assert.equal(item.credentials.access_token,tokens.access_token);
        assert.equal(item.credentials.refresh_token,tokens.refresh_token);
      } else {
        assert.equal(item.platform,"antigravity");assert.equal(item.credentials.refresh_token,agToken);
        assert.equal(item.credentials.access_token,undefined);
      }
    }
  }
});

test("CPA Antigravity preserves client-family hints, pending entries remain distinct and access tokens stay private",()=>{
  const p=ag(cpaAG,{...cpaAG,oauth_client:"consumer",refresh_token:"1//fiction-account-b"},{email,pending_oauth:true});
  assert.deepEqual(p.preview.formats,["CPA","Cockpit"]);assert.equal(p.preview.pending,1);
  assert.equal(JSON.parse(p.rows[0].payload).oauth_client,"unified");
  assert.equal(JSON.parse(p.rows[1].payload).oauth_client,"consumer");
  assert.doesNotMatch(JSON.stringify(p),/discard/);
  for (const entry of [{type:"antigravity",email},{...cpaAG,refresh_token:undefined},
    {...subAG,credentials:{email,access_token:"discard"}},{email,pending_oauth:true,access_token:"discard"},
    {...cpaAG,platform:"gemini"},{...cpaAG,oauth_type:"google-one"},{...subAG,credentials:{refresh_token:agToken,client_secret:"private"}}])
    assert.equal(ag(entry).preview.ready,0);
});

test("mixed exports never join the wrong platform or import API keys, agent identities, URLs or incomplete grants",()=>{
  assert.equal(codex(cpaAG).preview.error,"other_platform");
  assert.equal(ag(cpa).preview.error,"other_platform");
  for(const v of [{...sub,type:"apikey"},{...sub,credentials:{api_key:"private"}},
    {...sub,credentials:{...tokens,base_url:"https://invalid.example"}},{...cpa,agent_identity:{}},
    {...cpa,auth_mode:"agentIdentity"},{...cpa,personal_access_token:"private"},{...sub,refresh_token:"conflict"},
    {...sub,credentials:{...sub.credentials,account_id:"other"}},{...cpa,accessToken:"conflict"},
    {...cpa,session_token:"private"},{...sub,credentials:{...tokens,openai_auth_mode:"personal_access_token"}},
    {...envelope([sub]),version:2},{...envelope([sub]),proxies:{}},{code:1,data:envelope([sub])},
    {...envelope([sub]),unexpected:3},{type:"sub2api-data",accounts:[cpa]}]) assert.equal(codex(v).preview.ready,0);
  for(const key of Object.keys(tokens)){
    assert.equal(codex({...cpa,[key]:""}).preview.error,"json_incomplete");
    assert.equal(codex({...sub,credentials:{...sub.credentials,[key]:undefined}}).preview.error,"json_incomplete");
  }
  assert.equal(prepareImports(docs(envelope([sub,subAG])),"codex",true).preview.error,"json_multiple");
  assert.equal(codex('{"type":"codex","type":"antigravity"}').preview.error,"json_invalid");
});

test("a repeated Codex set across CPA and Sub2API runs once, without joining different workspaces",async()=>{
  const alternate={...sub,credentials:{...sub.credentials,chatgpt_account_id:"other"}};
  const p=codex(cpa,envelope([sub,alternate,subAG]));
  assert.equal(p.preview.duplicates,1);assert.equal(p.preview.ready,2);assert.equal(p.preview.other,1);
  assert.deepEqual(p.preview.formats,["CPA","Sub2API"]);
  const calls=[];
  const res=await importRows(p.rows,{...run,send:async text=>{
    calls.push(JSON.parse(text).type);
    return calls.length===1?verified:{ok:false,error:"identity_mismatch"};
  }});
  assert.deepEqual(calls,["codex","oauth"]);
  assert.deepEqual(res.imports.map(r=>r.status),["connected","duplicate","failed","other"]);
  assert.doesNotMatch(JSON.stringify([res,p]),/fixture|private|example.org/);
});

test("only labeled incomplete OAuth records can offer email registration and a selected target never does",()=>{
  const incomplete={...sub,credentials:{access_token:"temporary",email}};
  const data=codex(envelope([incomplete,subAG,{...incomplete,type:"apikey"},incomplete,
    {...sub,credentials:{email:"other@example.org",access_token:"temporary"}}]));
  assert.equal(data.preview.ready,0);
  assert.doesNotMatch(JSON.stringify(data.preview),/example.org|temporary/);
  assert.deepEqual(takeRegistrationEmails(data.rows),[email,"other@example.org"]);
  assert.deepEqual(takeRegistrationEmails(data.rows),[]);
  assert.doesNotMatch(JSON.stringify(data),/example.org|temporary/);
  const a=ag({...cpaAG,refresh_token:undefined});
  assert.deepEqual(takeRegistrationEmails(a.rows),[email]);
  assert.equal(takeRegistrationEmails(prepareImports(docs(incomplete),"codex",true).rows).length,0);
  for(const rejected of [subAG,{...incomplete,type:"apikey"},{...incomplete,credentials:{email,api_key:"a"}},
     {...incomplete,email:"conflicting@example.org"},{email},{...incomplete,credentials:{email:"e@x.test\nmore@x.test"}}])
    assert.equal(takeRegistrationEmails(codex(rejected).rows).length,0);
});

test("Codex batch is one desktop-only operation, one report update, partial failures survive and stop discards leftovers",async()=>{
  const requests=[];
  globalThis.fetch=async url=>{
    requests.push(new URL(url,"https://test.invalid").searchParams.getAll("arg"));
    return new Response(JSON.stringify({period:"today",now:Math.floor(Date.now()/1000),since:1,
      warnings:[],unassigned:[],accounts:[{id,platform:"codex",active:false,windows:[]}]}));
  };
  assert.equal((await importLogin(JSON.stringify(envelope([sub])))).error,"desktop_only");
  assert.equal((await importAntigravity(JSON.stringify(cpaAG))).error,"desktop_only");
  assert.deepEqual(requests,[]);
  const other={...cpa,refresh_token:"fixture-alternate"};
  const p=codex([cpa,subAG,other,{...cpa,refresh_token:""}, {...cpa,id_token:"fixture-new"}]);
  const operation=["import-json","codex"];
  let count=0;
  const result=await perform(operation,{period:"today",connect:()=>importRows(p.rows,{...run,stopped:()=>count>=2,send:async()=>{
    assert.deepEqual(actionState().pending,operation);
    assert.doesNotMatch(JSON.stringify(actionState()),/fixture|example.org/);
    return ++count===1?verified:{...verified,id:second};
  }})});
  assert.equal(result.failed,false);
  assert.equal(count,2);assert.equal(actionState().selected,id);
  assert.deepEqual(result.reply.imports.map(r=>r.status),["connected","other","connected","failed","skipped"]);
  assert.deepEqual(requests,[["--account-usage","today","--local-only","--all-periods"]]);
  assert.doesNotMatch(JSON.stringify([p,result.reply]),/fixture|example.org/);
  for (const reply of [{...verified,count:0},{...verified,id:second},{...verified,platform:"antigravity"},
    {...verified,pending:true,verified:false,count:0}]) {
    const bad=await importRows(codex(cpa).rows,{...run,expected:id,send:async()=>reply});
    assert.equal(bad.ok,false);
  }
});
