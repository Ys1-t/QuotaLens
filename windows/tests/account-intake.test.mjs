import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createHash } from "node:crypto";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const keepFetch = globalThis.fetch;
const { containsCredentials, MAX_INPUT, previewRegistration, registrationPayload, saveNewPreferences } =
  await runtime.load("src/lib/accountIntake.ts");
const { cancelLogin, signIn, actionState, connection, perform, refreshTargets, retryTargets, stopRefresh, refreshStatus } =
  await runtime.load("src/lib/quotaActions.ts");
const { accountProfile, linkIssue, invalidateAccounts, loadAccounts, recentReport, getRecentSnapshot, retryableProfile } =
  await runtime.load("src/lib/accountUsage.ts");
const { default: AccountAddDialog } = await runtime.load("src/pages/AccountAddDialog.tsx");
const { detectionIssue } = await runtime.load("src/pages/AccountImport.tsx");
afterEach(() => { globalThis.fetch = keepFetch; invalidateAccounts(); runtime.clear(); });
after(() => runtime.close());

const active = { platform: "codex", id: "a".repeat(16), plan:"Plus", active:true, windows:[] };
const profile = { ...active, active:false, id:"b".repeat(16) };
const ag = { ...active, platform:"antigravity", id:"c".repeat(16) };
const pending = { ...profile, pendingLogin:true, id:"d".repeat(16) };
const makeReport = (period = "7d") => ({
  period, now:Math.floor(Date.now()/1000), since:1, unassigned:[], warnings:[],
  accounts:[active,profile,ag,pending], connectors:{codex:true,antigravity:true},
  profiles:[{id:profile.id,profile:"1".repeat(16)},{id:active.id,profile:"2".repeat(16)},
    {id:profile.id,profile:"3".repeat(16)},{expected:pending.id,profile:"4".repeat(16)}],
});
const response = value => new Response(JSON.stringify(value));
const mock = (handler) => {
  const calls = [];
  globalThis.fetch = async url => {
    const args = new URL(url,"https://test.invalid").searchParams.getAll("arg");
    assert.equal(args[0],"--account-usage");
    calls.push(args.slice(1));
    return response(args[1] === "quota" ? await handler(args.slice(2)) : makeReport(args[1]));
  };
  return calls;
};

test("registration normalizes a CSV/TSV list and only sends scoped digests and masked names",async () => {
  const data = previewRegistration('\uFEFFemail,alias,fee,renewal\r\n"Alex+Lab@Example.org",团队,20.50,2028-02-29\nalex+lab@example.org\nnew@example.org\tSecond');
  assert.equal(data.duplicates,1);
  assert.deepEqual(data.invalid,[]);
  assert.deepEqual(data.rows[0].prefs,{alias:"团队",fee:"20.50",cycle:"monthly",renewal:"2028-02-29"});
  const payload = await registrationPayload("codex",data);
  assert.doesNotMatch(payload,/alex|团队|20\.50|Second|2028-/i);
  const [key,label] = JSON.parse(payload)[0];
  assert.equal(key,createHash("sha256").update("quotalens\0codex\0alex+lab@example.org").digest("hex"));
  assert.equal(label,"ale***@example.org");
  assert.notEqual(JSON.parse(await registrationPayload("antigravity",data))[0][0],key);
});

test("JSON accepts billing metadata without credentials, corrects neither dates nor invalid amounts",async () => {
  const data = previewRegistration('[{"email":"first@example.org","fee":25,"alias":"Project 1"},"again@example.org"]');
  assert.equal(data.rows.length,2);
  assert.equal(data.rows[0].prefs.fee,"25");
  for (const bad of ['[{"email":"a@example.org","extra":"no"}]','[{"email":"a@example.org","alias":{"key":1}}]',
    "a@example.org,A,-1","a@example.org,,,2026-02-29","a@example.org,a,,2026-04-31","a@-bad.com","foo..foo@example.com",
    "x@example.org,sk-TEST","a@example.org,=external","[not json","a@b.com,ok,20,2026-02-19,other"]) {
    const check = previewRegistration(bad);
    assert.ok(check.invalid.length > 0,bad);
    await assert.rejects(registrationPayload("codex",check));
  }
  for (const sample of ['{"access_token":"DEMO"}','email,refreshToken,fee','Authorization: Bearer DEMO',
    'first@example.com,sk-testtesttesttesttest','{"password":"demo"}']) {
    assert.equal(containsCredentials(sample),true);
    assert.equal(previewRegistration(sample).rows.length,0);
  }
});

test("registration limits apply before duplicate filtering and reject partial imports",async () => {
  const rows = Array.from({length:100},(_,i) => "name"+i+"@example.com");
  const good = previewRegistration(rows.join("\n"));
  assert.equal(JSON.parse(await registrationPayload("codex",good)).length,100);
  for (const text of [rows.concat(rows[0]).join("\n")," ".repeat(MAX_INPUT+1)]) {
    const preview=previewRegistration(text);
    assert.ok(preview.tooMany);
    await assert.rejects(registrationPayload("codex",preview));
  }
  const invalid=previewRegistration("ok@example.com\nbad\nok2@example.net");
  assert.deepEqual(invalid.invalid,[2]);
  await assert.rejects(registrationPayload("codex",invalid));
});

test("plain registration rejects bare Google grants before showing any rows",()=>{
  const grant="1//synthetic-ONLY_a.b~c";
  for (const raw of [grant, "user@example.org\n  "+grant, 'user@example.org,"'+grant+'"',
    '["user@example.org","'+grant+'"]', " ".repeat(MAX_INPUT-5)+grant]) {
    assert.equal(containsCredentials(raw),true);
    assert.equal(previewRegistration(raw).rows.length,0);
  }
  assert.equal(containsCredentials("team1@example.org,Team 1,15,2028-01-01"),false);
});

test("checking the CLI is local, platform-specific and distinguishes read errors from missing CLIs",async()=>{
  const calls=mock(()=>({ok:true,updated:0}));
  const receipt=await perform(["cache"],{platform:"codex",period:"month"});
  assert.deepEqual(calls,[["quota","cache"],["month","--local-only","--all-periods"]]);
  assert.equal(detectionIssue("codex",receipt),"");
  receipt.report.connectors={codex:false,antigravity:true};
  assert.equal(detectionIssue("codex",receipt),"未检测到官方 CLI");
  assert.equal(detectionIssue("antigravity",receipt),"");
  assert.equal(detectionIssue("codex",{...receipt,failed:true,report:null,message:"读取失败"}),"读取失败");
});

test("save registration preferences only after matching a complete reply, preserving previous subscriptions",() => {
  const preview=previewRegistration("a1@example.org,New,15\nb1@example.org,Work,33\nc1@example.org");
  const oldKey="aq-v1-"+active.id;
  const newKey="aq-v1-"+profile.id;
  runtime.pref(oldKey,{alias:"Keep",fee:"55"});
  const entries = [{status:"existing",id:active.id},{status:"added",id:profile.id},{status:"ambiguous"}];
  assert.equal(saveNewPreferences(preview,entries.slice(0,2)),false);
  assert.equal(saveNewPreferences(preview,[...entries.slice(0,2),{status:"unexpected",id:ag.id}]),false);
  assert.equal(localStorage.getItem(newKey),null);
  assert.equal(saveNewPreferences(preview,entries),true);
  assert.deepEqual(JSON.parse(localStorage.getItem(oldKey)),{alias:"Keep",fee:"55"});
  assert.deepEqual(JSON.parse(localStorage.getItem(newKey)),{alias:"Work",fee:"33",cycle:"monthly"});
});

test("pending identities cannot receive usage or participate in online refresh",() => {
  const snapshot = makeReport();
  snapshot.eligible = [{start:20,end:30}];
  assert.equal(linkIssue({start:20,end:30,id:pending.id},snapshot),"account");
  assert.equal(linkIssue({start:20,end:30,id:active.id},snapshot),null);
  const result = refreshTargets(snapshot,[profile,active,profile,pending,{...ag,active:false},{...ag,cliActive:false}]);
  assert.deepEqual(result,[{id:profile.id,platform:"codex",action:["profile","1".repeat(16)]},
    {id:active.id,platform:"codex",action:["refresh-current","codex",active.id]}]);
  assert.deepEqual(refreshTargets({...snapshot,connectors:{}},snapshot.accounts),[]);
});

test("verified login survives quota timeout, but a mismatched or unverified profile is rejected",async () => {
  const reply={ok:true,platform:"codex",verified:true,id:profile.id,count:0,warning:"timeout"};
  const calls=mock(() => reply);
  const receipt=await perform(signIn("codex",profile.id),{period:"month"});
  assert.equal(receipt.failed,false);
  assert.equal(actionState().stale.get(profile.id),"timeout");
  assert.equal(receipt.report.period,"month");
  assert.deepEqual(calls[1],["month","--local-only","--all-periods"]);
  Object.assign(reply,{id:active.id,count:1,warning:undefined});
  const run = () => perform(["profile","1".repeat(16)],{accountId:profile.id});
  assert.equal((await run()).failed,true);
  assert.equal(actionState().selected,undefined);
  assert.equal(actionState().stale.get(profile.id),"identity_mismatch");
  Object.assign(reply,{id:profile.id,verified:false});
  assert.equal((await run()).failed,true);
  reply.verified=true;
  assert.equal((await run()).failed,false);
  assert.equal(actionState().stale.has(profile.id),false);
});

test("cancellation uses its own sign-in ticket, ignoring repeated clicks and avoiding a report scan",async () => {
  let finish;
  const action=signIn("codex",profile.id);
  assert.match(action[2],/^[0-9a-f]{32}$/);
  assert.notEqual(signIn("codex")[2],action[2]);
  const calls=mock(async args => {
    if(args[0]==="sign-in")return new Promise(resolve=>{finish=resolve;});
    finish({ok:false,error:"cancelled"});
    return {ok:true};
  });
  const pending=perform(action);
  await Promise.all([cancelLogin(),cancelLogin()]);
  assert.equal((await pending).reply.error,"cancelled");
  assert.deepEqual(calls,[["quota",...action],["quota","cancel-login",action[2]]]);
  assert.equal(actionState().pending,undefined);
});

test("one failure does not stop the batch, and only verified readings for the selected identity count",async () => {
  const report = makeReport();
  const targets = refreshTargets(report,report.accounts);
  const calls = mock(([op])=>op==="profile"?{ok:false,error:"timeout"}:{ok:true,verified:true,count:1,id:active.id,platform:"codex"});
  const result = await perform(["refresh-all"],{targets});
  assert.equal(result.reply.updated,1);
  assert.equal(result.reply.total,3);
  assert.equal(result.failed,false);
  assert.equal(actionState().stale.get(profile.id),"timeout");
  assert.ok(actionState().stale.has(ag.id));
  const retry = actionState().retry;
  const candidates = retryTargets(targets,retry);
  assert.deepEqual(candidates.map(t => t.id),[profile.id]);
  assert.deepEqual(retryTargets(targets.filter(t => t.id !== profile.id),retry),[]);
  assert.deepEqual(retryTargets([{...candidates[0],action:["profile","2".repeat(16)]}],retry),[]);
  assert.equal(calls.length,4);
  assert.deepEqual(calls.at(-1),["7d","--local-only","--all-periods"]);
});

test("stopping a batch lets the in-flight result finish and never sends the remaining requests",async () => {
  const report=makeReport();
  const targets=refreshTargets(report,report.accounts);
  const calls=mock(() => {
    stopRefresh();
    return {ok:true,verified:true,count:1,id:active.id,platform:"codex"};
  });
  const result=await perform(["refresh-all"],{targets});
  assert.equal(result.reply.results.length,1);
  assert.equal(actionState().retry.size,0);
  assert.equal(result.reply.updated,1);
  assert.equal(result.reply.total,3);
  assert.equal(calls.length,2);
});

test("late reports cannot overwrite a new identity, and cached periods expire on an account change",async () => {
  let finish;
  globalThis.fetch=()=>new Promise(resolve=>{finish=resolve;});
  const pending=loadAccounts("month");
  assert.equal(pending,loadAccounts("month"));
  invalidateAccounts();
  const changed=makeReport("month");
  changed.accounts=[profile];
  globalThis.fetch=async()=>response(changed);
  const fresh=await loadAccounts("month");
  finish(response(makeReport("month")));
  await assert.rejects(pending,/changed/);
  assert.equal(recentReport("month"),fresh);
  assert.equal(getRecentSnapshot(),fresh);
  globalThis.fetch=async()=>response({...changed,period:"7d"});
  await loadAccounts("7d");
  assert.equal(recentReport("month"),fresh);
  globalThis.fetch=async()=>response(makeReport("today"));
  await loadAccounts("today");
  assert.equal(recentReport("month"),null);
  assert.equal(recentReport("7d"),null);
});

test("Antigravity signs in independently even with a current account, with target-specific retries", () => {
  const data = makeReport();
  const target = { ...pending, platform:"antigravity", label:"pending-label" };
  data.accounts.push(target);
  data.profiles.push(
    {profile:"5".repeat(16),platform:"antigravity",expected:target.id,id:null,error:"timeout"},
    {profile:"6".repeat(16),platform:"antigravity",expected:ag.id,id:null});
  const dialog = target => renderToStaticMarkup(createElement(AccountAddDialog, {
    data, platform:"antigravity", target, close() {},
  }));
  const initial = dialog();
  assert.match(initial,/通过 Google 登录反重力/);
  assert.match(initial,/授权后会核对账号并查询额度，已有套餐信息会保留。/);
  assert.doesNotMatch(initial,/完成后自动读取套餐/);
  assert.match(initial,/独立登录（实验性）.*专用目录.*请勿分享/);
  assert.match(initial,/打开官方登录页/);
  assert.doesNotMatch(initial,/已有登录时将停止|反重力使用系统登录|请先在反重力中切换/);
  const scoped = dialog(target);
  assert.match(scoped,/通过 Google 连接此账号/);
  assert.equal((scoped.match(/重新查询独立登录/g) ?? []).length,1);
  assert.match(scoped,/pending-label · 上次刷新失败/);
  assert.match(scoped,/本机添加/);
  assert.deepEqual(signIn("antigravity", target.id).slice(3),[target.id]);
  assert.equal(signIn("antigravity").length,3);
});

test("profile routing respects platform, priority, pending identities, editor and current CLI", () => {
  const data = makeReport();
  const editor = {...ag,id:profile.id,cliActive:false};
  const handle = "5".repeat(16);
  assert.equal(connection(data,editor),undefined);
  data.profiles.push(
    {id:editor.id,profile:"invalid",platform:"antigravity"},
    {id:editor.id,profile:"8".repeat(16),platform:"antigravity",expected:editor.id},
    {id:editor.id,profile:handle,platform:"antigravity"},
    {id:editor.id,profile:"6".repeat(16),platform:"antigravity",error:"no_account"});
  assert.equal(accountProfile(data,editor).profile,handle);
  assert.equal(accountProfile(data,editor).error,undefined);
  assert.deepEqual(connection(data,editor),["profile",handle]);
  assert.deepEqual(connection(data,{...editor,active:false}),["profile",handle]);
  assert.deepEqual(connection(data,{...editor,cliActive:true}),["refresh-current","antigravity",editor.id]);
  assert.equal(connection(data,{...editor,pendingLogin:true}),undefined);
  assert.equal(connection({...data,connectors:{codex:true}},editor),undefined);
  assert.deepEqual(refreshTargets(data,[editor,editor,profile]).map(t=>t.action),
    [["profile",handle],["profile","1".repeat(16)]]);
});

test("both batch and explicit profile refresh reject another provider's replies, then recover",async () => {
  const data = makeReport();
  const editor={...ag,cliActive:false};
  const handle = "7".repeat(16);
  data.profiles.push({id:ag.id,profile:handle,platform:"antigravity"});
  const targets=refreshTargets(data,[editor]);
  const reply={ok:true,id:ag.id,platform:"codex",verified:true,count:1};
  const calls=mock(()=>reply);
  const batch=await perform(["refresh-all"],{targets});
  assert.equal(batch.reply.updated,0);
  assert.equal(actionState().stale.get(ag.id),"identity_mismatch");
  const check=()=>perform(["profile",handle],{accountId:ag.id,platform:"antigravity"});
  assert.equal((await check()).failed,true);
  reply.platform="antigravity";
  assert.equal((await check()).failed,false);
  assert.equal(actionState().stale.has(ag.id),false);
  for(const args of calls.filter(a=>a[0]==="quota"))assert.deepEqual(args,["quota","profile",handle]);
});

test("AG sign-in refuses wrong identities or unsafe CLI versions without falling back to a system login",async () => {
  const sign=signIn("antigravity",ag.id);
  for (const [error,hint] of [["unsupported_cli",/1\.5\.28/],["isolation_failed",/未绑定账号/],
      ["already_signed_in",/核实当前账号/]]) {
    const calls=mock(()=>({ok:false,error}));
    const result=await perform(sign);
    assert.equal(result.failed,true);
    assert.match(result.message,hint);
    assert.deepEqual(calls,[["quota",...sign]]);
  }
  mock(()=>({ok:true,id:profile.id,platform:"antigravity",verified:true,count:1}));
  assert.equal((await perform(sign)).failed,true);
  assert.equal(actionState().selected,undefined);
  const current=["join-current","antigravity",ag.id];
  const calls=mock(()=>({ok:true,id:ag.id,platform:"antigravity",verified:true,count:0}));
  assert.equal((await perform(current)).failed,false);
  assert.deepEqual(calls[0],["quota",...current]);
});

test("profile changes and recovered authorizations invalidate cached ranges even with unchanged readings",async () => {
  const data=makeReport();
  const entry={platform:"antigravity",profile:"8".repeat(16),id:ag.id};
  data.profiles.push(entry);
  const load=period=>{
    globalThis.fetch=async()=>response({...data,period});
    return loadAccounts(period);
  };
  await load("month");
  entry.error="invalid_profile";
  await load("today");
  assert.equal(recentReport("month"),null);
  assert.equal(refreshStatus(entry.error),"需重连");
  assert.equal(refreshStatus("unsupported_cli"),"需升级");
  assert.equal(refreshStatus("request_failed"),"上次刷新失败");
  delete entry.error;
  await load("7d");
  assert.equal(recentReport("today"),null);
  entry.platform="codex";
  await load("30d");
  assert.equal(recentReport("7d"),null);
});

test("persisted errors yield to a later background recovery instead of leaving a stale manual warning",async () => {
  const data=makeReport();
  const handle={id:ag.id,platform:"antigravity",profile:"9".repeat(16),error:"unsupported_cli"};
  data.profiles.push(handle);
  globalThis.fetch=async url=>{
    const args = new URL(url,"https://test.invalid").searchParams.getAll("arg");
    return response(args[1]==="quota" ? {ok:false,error:handle.error} : data);
  };
  const result=await perform(["profile",handle.profile],{accountId:ag.id,platform:"antigravity"});
  assert.equal(result.failed,true);
  assert.equal(accountProfile(result.report,ag).error,"unsupported_cli");
  assert.equal(actionState().stale.has(ag.id),false);
  delete handle.error;
  const refreshed=await loadAccounts("7d");
  assert.equal(accountProfile(refreshed,ag).error,undefined);
});

test("paused profiles stay linked without authorizing manual, orphaned or batch profile queries", () => {
  const data=makeReport();
  const inactive={...ag,active:false},editor={...ag,cliActive:false};
  const held={profile:"7".repeat(16),platform:"antigravity",id:ag.id,paused:true};
  const orphan={profile:"8".repeat(16),platform:"antigravity",id:null,expected:ag.id};
  data.profiles.push(held,orphan);
  assert.equal(accountProfile(data,inactive).paused,true);
  assert.equal(connection(data,inactive),undefined);
  assert.equal(connection(data,editor),undefined);
  assert.equal(retryableProfile(data,held),false);
  assert.equal(retryableProfile(data,orphan),false);
  assert.equal(retryableProfile(data,{...orphan,platform:"codex"}),true);
  assert.deepEqual(refreshTargets(data,[inactive,editor,profile]).map(t=>t.action),[["profile","1".repeat(16)]]);
  assert.deepEqual(connection(data,ag),["refresh-current","antigravity",ag.id]);
  assert.deepEqual(refreshTargets(data,[ag,ag]).map(t=>t.action),[["refresh-current","antigravity",ag.id]]);
  const html=renderToStaticMarkup(createElement(AccountAddDialog,{data,platform:"antigravity",target:inactive,close(){}}));
  assert.match(html,/这个独立登录已暂停，请先在账号额度页恢复/);
  assert.doesNotMatch(html,/重新查询独立登录/);
  held.paused=false;
  assert.deepEqual(connection(data,editor),["profile",held.profile]);
});

test("pause and resume check the returned ID, platform and state and send no login or refresh commands",async () => {
  for(const platform of ["codex","antigravity"]) {
    const id=platform==="codex"?profile.id:ag.id;
    for(const mode of ["pause","resume"]) {
      const command=["profile-state",platform,id,mode];
      const ack={ok:true,platform,id,paused:mode==="pause"};
      const calls=mock(()=>ack);
      const result=await perform(command);
      assert.equal(result.failed,false);
      assert.match(result.message,mode==="pause"?/已暂停独立登录/:/已恢复独立登录/);
      assert.deepEqual(calls,[["quota",...command],["7d","--local-only","--all-periods"]]);
      for(const change of [{id:pending.id},{platform:platform==="codex"?"antigravity":"codex"},
        {paused:!ack.paused},{paused:undefined}]) {
        mock(()=>({...ack,...change}));
        assert.equal((await perform(command)).failed,true);
        assert.equal(actionState().selected,undefined);
      }
    }
  }
});

test("pause changes invalidate cached periods and a racing refresh gets a pause explanation",async () => {
  const data=makeReport();
  const load=period=>{
    globalThis.fetch=async()=>response({...data,period});
    return loadAccounts(period);
  };
  await load("month");
  data.profiles[0].paused=true;
  await load("7d");
  assert.equal(recentReport("month"),null);
  data.profiles[0].paused=false;
  await load("today");
  assert.equal(recentReport("7d"),null);
  mock(()=>({ok:false,error:"profile_paused"}));
  const result=await perform(["profile",data.profiles[0].profile],{accountId:profile.id,platform:"codex"});
  assert.equal(result.failed,true);
  assert.match(result.message,/已暂停，请先在账号额度页恢复/);
  assert.equal(actionState().stale.has(profile.id),false);
});
