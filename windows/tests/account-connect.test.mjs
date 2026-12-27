import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const original = globalThis.fetch;
const { loginJSONError, importLogin, authorizeDevice, MAX_LOGIN_JSON } = await runtime.load("src/lib/accountConnect.ts");
const { perform, actionState, cancelLogin, loginTicket } = await runtime.load("src/lib/quotaActions.ts");
const { invalidateAccounts } = await runtime.load("src/lib/accountUsage.ts");
const tokens = {id_token:"fiction-01", access_token:"fiction-02",refresh_token:"fiction-03"};
const sample = JSON.stringify({auth_mode:"chatgpt",tokens});
const id = "b".repeat(16);
const operation = ["import-json","codex"];
const ok = {ok:true,platform:"codex",verified:true,id,count:1,existing:false};
afterEach(() => {globalThis.fetch = original; invalidateAccounts(); runtime.clear();});
after(() => runtime.close());

test("only one sign-in at a time and no generic fetch fallback for login material",async () => {
  assert.equal(loginJSONError(sample),undefined);
  assert.equal(loginJSONError('\ufeff'+JSON.stringify([{credentials:tokens}])),undefined);
  assert.equal(loginJSONError(JSON.stringify({data:[{idToken:"a",accessToken:"b",refreshToken:"c"}]})),undefined);
  assert.equal(loginJSONError(JSON.stringify({accounts:[tokens,tokens]})),"json_multiple");
  for (const value of [{},null,[],{accessToken:"a"},{OPENAI_API_KEY:"fixture"}])
    assert.equal(loginJSONError(JSON.stringify(value)),"json_unsupported");
  assert.equal(loginJSONError("invalid"),"json_invalid");
  assert.equal(loginJSONError("字".repeat(MAX_LOGIN_JSON / 2)),"json_too_large");
  let count = 0;
  globalThis.fetch = async () => { count++; throw Error(); };
  assert.equal((await importLogin(sample)).error,"desktop_only");
  assert.equal((await authorizeDevice(loginTicket(),undefined,()=>{})).error,"desktop_only");
  assert.equal(await perform(operation),undefined);
  assert.equal(count,0);
});

test("private login failure never discloses payload, rescans or rebinds an unrelated target",async () => {
  let calls = 0;
  globalThis.fetch = async () => {calls++; throw Error();};
  for (const outcome of [() => {throw new Error(sample);},()=>({...ok,verified:false}),
    ()=>({...ok,platform:"antigravity"}),()=>({...ok,id:"c".repeat(16)}),()=>({ok:false,error:"json_invalid"})]) {
    const result = await perform(operation,{accountId:id,connect:async () => {
      assert.deepEqual(actionState().pending,operation);
      assert.ok(!JSON.stringify(actionState()).includes("fiction"));
      return outcome();
    }});
    assert.ok(result.failed);
    assert.ok(!JSON.stringify(result).includes("fiction"));
    assert.equal(actionState().selected,undefined);
    assert.equal(actionState().pending,undefined);
  }
  assert.equal(calls,0);
});

test("success reloads exactly one grouped account snapshot and never sends JSON to the collector",async () => {
  const seen = [];
  globalThis.fetch = async url => {
    const args = new URL(url,"https://test.invalid").searchParams.getAll("arg");
    seen.push(args);
    return new Response(JSON.stringify({period:"today",now:Math.floor(Date.now()/1000),since:1,
      warnings:[],unassigned:[],accounts:[{id,platform:"codex",active:false,windows:[]}]}));
  };
  const result = await perform(operation,{period:"today",connect:async () => ok});
  assert.equal(result.failed,false);
  assert.equal(actionState().selected,id);
  assert.deepEqual(seen,[["--account-usage","today","--local-only","--all-periods"]]);
});

test("device login accepts cancellation only for its own ticket and rejects concurrent imports",async () => {
  const ticket = loginTicket();
  const seen = [];
  let finish;
  globalThis.fetch = async url => {
    seen.push(new URL(url,"https://test.invalid").searchParams.getAll("arg"));
    finish({ok:false,error:"cancelled"});
    return new Response(JSON.stringify({ok:true}));
  };
  const job = perform(["oauth-device","codex",ticket],{connect:()=>new Promise(resolve=>{finish=resolve;})});
  assert.equal(await perform(operation,{connect:async()=>ok}),undefined);
  await Promise.all([cancelLogin(),cancelLogin()]);
  assert.equal((await job).reply.error,"cancelled");
  assert.deepEqual(seen,[["--account-usage","quota","cancel-login",ticket]]);
});
