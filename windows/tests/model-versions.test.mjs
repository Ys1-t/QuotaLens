import { test, after, afterEach } from "node:test";
import assert from "node:assert/strict";
import { testRuntime } from "./runtime.mjs";

const runtime = await testRuntime();
const { crossAccountDifferences, invalidateVersions, lastVersions, readVersions, unseenVersions, versionView } = await runtime.load("src/lib/modelVersions.ts");
const oldFetch = globalThis.fetch;
afterEach(() => {
  invalidateVersions();
  globalThis.fetch = oldFetch;
});
after(() => runtime.close());
const now = 1_801_234_000;
const day = 86400;
const [a,b,c] = ["1","2","3"].map(s => s.repeat(16));
const identities = [a,b,c].map((id,i) => ({platform:i===2?"codex":"antigravity",id,label:["a","b","c"][i]+"***@example.com"}));
const group = (account,requested,observed,kind="internal") => ({
  platform:account === c ? "codex":"antigravity", account, requested, observed, kind,
});
const groups = [
  group(a,"Neon (High)","gemini-neon"),
  group(a,"Neon (High)","gemini-neon-control"),
  group(b,"Neon (High)","gemini-neon-control"),
  group(null,"Neon (High)","gemini-neon-control"),
  group(c,"gpt-6.3-astra",null,"context"),
  group(c,"gpt-6.3-astra",null,"requested"),
  group(a,"Neon (Low)","gemini-neon-low"),
  group(null,"Neon (High)","gemini-neon"),
  group(a,null,"gemini-neon"),
  group(a,null,"gemini-neon-control"),
];
const data = rows => ({
  version:1,start:now-30*day,now,accounts:identities,groups,
  rows:rows.map(([ago,id,tokens=100])=>[now-ago,id,tokens]),
  reports:[{at:now, requested:"gpt-6.3-astra",observed:"gpt-6.3-astra-2026-12-15"}],
  warnings:[],
});
const display = { hidden: new Set(), pinned: new Set() };
const filters = { days:7, account:"", search:"", platform:"all" };
const fixture = data([[0,5],[0,4],[0,5],[3,0],[4,6],[5,1],[6,3],[7,2],[8,7],[8*day,0],[9*day,2]]);

test("do not synthesize a backend version or assign diagnostics to requests", () => {
  const all = versionView(fixture, filters, display);
  assert.equal(all.rows.length,9);
  assert.equal(all.reports.length,1);
  assert.equal(all.unassigned,2);
  const codex = versionView(fixture, {...filters,account:c},display);
  assert.equal(codex.rows.length,3);
  assert.equal(codex.reports.length,0);
  assert.equal(codex.compare.length,1);
  assert.equal(codex.compare[0].direct,2);
  assert.equal(codex.compare[0].observed,null);
  assert.equal(codex.changes.length,0);
  assert.equal(codex.activities.get("codex").bars.reduce((a,b)=>a+b),3);
  assert.equal(codex.activities.get("codex").bars.at(-1),3);
  assert.equal(codex.activities.get("codex").latest.kind,"requested");
  assert.deepEqual(versionView(fixture,{...filters,account:"unassigned"},display).firsts,[]);
});
test("preserve return transitions and the 30-day baseline across filters", () => {
  const view = versionView(fixture, filters, display);
  assert.deepEqual(view.changes.map(x=>[x.at,x.account,x.previous,x.observed]),[
    [now-3,a,"gemini-neon-control","gemini-neon"], [now-5,a,"gemini-neon","gemini-neon-control"]]);
  assert.equal(view.firsts.some(x=>x.account===a && x.observed==="gemini-neon"),false);
  const hit = versionView(fixture,{...filters,search:"  CoNtRol ",account:a},display);
  assert.equal(hit.compare[0].variants,2);
  assert.equal(hit.compare[0].first,now-5);
  assert.equal(hit.firsts[0].previous,"gemini-neon");
  assert.equal(hit.changes.length,1);
  assert.equal(hit.changes[0].previous,"gemini-neon");
  assert.equal(hit.rows.length,1);
  assert.equal(hit.reports.length,0);
});
test("different accounts can have different IDs without either changing models", () => {
  const snap = data([[0,0],[2,0],[3,2],[4,7],[5,4],[12,3],[20,6]]);
  const view = versionView(snap,filters,display);
  const diff = crossAccountDifferences(view.compare);
  assert.equal(diff.names,1);
  assert.deepEqual(diff.matches.map(r=>[r.account,r.count]),[[a,2],[b,1]]);
  assert.deepEqual(view.changes,[]);
  assert.equal(crossAccountDifferences(versionView(snap,filters,{...display,hidden:new Set([b])}).compare).names,0);
  const sameSets = data([[0,0],[2,1],[3,2],[4,2],[5,10]]);
  sameSets.groups=[...groups,group(b,"Neon (High)","gemini-neon")];
  assert.equal(crossAccountDifferences(versionView(sameSets,filters,display).compare).names,0);
});
test("same-second ambiguity, missing display names and anonymous accounts cannot yield a switch", () => {
  for(const same of [[[5,0],[5,1]],[[5,1],[5,0]]]) {
    const view = versionView(data([[0,1],[1,8],[3,9],...same,[6,0],[7,3],[8,7]]),filters,display);
    assert.deepEqual(view.changes,[]);
    assert.ok(view.firsts.every(x=>x.previous===null));
    assert.equal(view.rows.length,8);
  }
});
test("respect hidden accounts, pinned ordering and inclusive clock boundaries", () => {
  const shows = {hidden:new Set([a]),pinned:new Set([b])};
  const view = versionView(fixture,filters,shows);
  assert.equal(view.compare[0].account,b);
  assert.ok(!view.accounts.some(x=>x.id===a));
  assert.equal(view.changes.length,0);
  assert.equal(view.rows.length,6);
  const cut = versionView(data([[0,5],[day,5],[day+1,5]]),{...filters,days:1},display);
  assert.equal(cut.rows.length,2);
  assert.equal(cut.activities.get("codex").bars[0],1);
  assert.equal(cut.activities.get("codex").bars.at(-1),1);
});
test("coalesce the local query, reuse all ranges and keep the last snapshot on failure", async () => {
  let calls = 0;
  globalThis.fetch = async input => {
    calls++;
    assert.deepEqual(new URL(input,"http://localhost").searchParams.getAll("arg"),["--token-usage","versions","30d","--local-only"]);
    return Response.json(fixture);
  };
  const [one,two] = await Promise.all([readVersions(),readVersions(true)]);
  assert.equal(one,two);
  assert.equal(await readVersions(),one);
  for (const days of [1,7,30]) versionView(one,{...filters,days},display);
  assert.equal(calls,1);
  for (const payload of [{error:"invalid_argument"}, {...fixture,rows:[[now,5555,100]]},
    {...fixture,rows:[[now,1,-30]]},data([[1,0],[0,0]])]) {
    globalThis.fetch = async () => Response.json(payload);
    await assert.rejects(readVersions(true));
    assert.equal(lastVersions(),one);
  }
});
test("dropping an account invalidates in-flight results", async () => {
  let done;
  globalThis.fetch=()=>new Promise(resolve=>{done=resolve});
  const previous = readVersions();
  invalidateVersions();
  done(Response.json(fixture));
  await assert.rejects(previous);
  assert.equal(lastVersions(),undefined);
});
test("alert only once per new ID and account, keeping device-only signals separate", () => {
  const recent = data([[0,1],[1,1],[2,2],[2,5],[3,3],[4,4],[9,9],[12,0]]);
  assert.deepEqual(unseenVersions(recent,0,new Set()),[]);
  assert.deepEqual(unseenVersions(recent,now,new Set()),[]);
  const visible = unseenVersions(recent, now-6, new Set());
  assert.deepEqual(visible.map(x=>[x.name,x.standalone]), [
    ["gpt-6.3-astra-2026-12-15",true],["gemini-neon-control",false],["gpt-6.3-astra",false]]);
  const hidden = unseenVersions(recent, now-6, new Set([b,c]));
  assert.equal(hidden.length,1);
  assert.ok(hidden[0].standalone);
  assert.deepEqual(unseenVersions(recent,now-3,new Set([b])),[hidden[0]]);
});
