"""Full recovery flow, with synthetic Cockpit files and an isolated local ledger."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000
START = NOW - 1200
BIRTH = NOW - 20_000
COD, OTHER, AG = "raw-private-A", "raw-private-B", "raw-private-G"
EMAIL, MAIL2, MAIL3 = "one@example.invalid", "two@example.invalid", "ag@example.invalid"
INPUT, CACHE, OUTPUT = 1215, 750, 199
TAG = "a1"*8


def setup_source(home, root, now, birth, *, accounts=True):
    """Only public schema columns, plus unused decoys to detect leakage."""
    root.mkdir(exist_ok=True)
    if accounts:
        for platform, users in (("codex", [(COD, EMAIL, "plus"), (OTHER, MAIL2, "plus")]),
                                ("antigravity", [(AG, MAIL3, "Google AI Pro")])):
            with closing(sqlite3.connect(root/(platform+"_accounts.sqlite"))) as source, source:
                source.execute("""CREATE TABLE summaries(account_id,email,plan_type,created_at,source,position,
                                secret TEXT DEFAULT 'never-copy-secret')""")
                source.executemany("INSERT INTO summaries VALUES(?,?,?,?,0,0,'never-copy-secret')",
                                   [(uid, mail, plan, birth) for uid, mail, plan in users])
    with closing(sqlite3.connect(root/"codex-quota-history-v1.sqlite")) as source, source:
        source.execute("CREATE TABLE quota_samples(account_id,identity,observed_at,short_remaining,weekly_remaining)")
        source.executemany("INSERT INTO quota_samples VALUES(?,?,?,NULL,?)",
                           [(COD, "private-identity", (now+t)*1000, pct)
                            for t, pct in [(-920, 88), (-700, 80), (-460, 75)]])
    with closing(sqlite3.connect(root/"codex_session_usage.sqlite")) as source, source:
        source.execute("""CREATE TABLE session_usage_events(timestamp,instance_id,session_id,model,input_tokens,
                        cached_input_tokens,output_tokens,file_path TEXT DEFAULT 'sensitive-local-path')""")
        source.execute("INSERT INTO session_usage_events VALUES(?,?,?,?,?,?,?,'sensitive-local-path')",
                       (now-820, "__default__", "private-session-id", "gpt-5", INPUT, CACHE, OUTPUT))
    (root/"logs").mkdir(exist_ok=True)
    def switch(t, uid):
        stamp = datetime.fromtimestamp(now+t, timezone.utc).isoformat()
        return f"{stamp}  INFO [Codex Switch][Backend] switch_account_managed finished: account_id={uid}, elapsed_ms=0, total_ms=0\n"
    (root/"logs"/"app.log").write_text(switch(-1030, COD)+switch(-520, OTHER), encoding="utf-8")
    with closing(sqlite3.connect(root/"platform-quota-history-v1.sqlite")) as source, source:
        source.execute("""CREATE TABLE quota_observations(platform,account_id,account_created_at,metric,
                        observed_at,remaining,reset_at)""")
        source.executemany("INSERT INTO quota_observations VALUES(?,?,?,?,?,?,?)",
                           [("antigravity", AG, birth, "gemini-weekly", (now+t)*1000, pct, (now+3200)*1000)
                            for t, pct in [(-620, 92), (-360, 87)]])
    data = {"antigravity:"+str(home/".gemini"/"antigravity"):
            [{"from": (now-603)*1000, "to": (now-470)*1000, "account_id": AG}]}
    (root/"account_usage_attribution.json").write_text(json.dumps(data), encoding="utf-8")
    folder = root/"antigravity_token_usage"
    folder.mkdir(exist_ok=True)
    payload = {"strings": ["gemini-2.5-pro"], "entry": {"src": "sqlite_db",
               "t": [[(now-550)*1000,1,0,1,0,42,5,900,75,25,400,0]], "g": []}}
    with closing(sqlite3.connect(folder/f"scan-cache-v6-{TAG}.sqlite")) as source, source:
        source.execute("CREATE TABLE conversation(id TEXT PRIMARY KEY,payload BLOB NOT NULL,checkpoint BLOB)")
        source.execute("INSERT INTO conversation VALUES(?,?,?)",
                       ("private-conversation-id", json.dumps(payload).encode(), b"never-copy-checkpoint"))


class Recovery(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT/"windows"), *sys.path]))
        import account_usage
        import account_antigravity
        import quota_local
        import quota_poll
        import quota_cockpit
        import quota_timeline
        self.local, self.poll, self.repair, self.timeline = quota_local, quota_poll, quota_cockpit, quota_timeline
        self.usage, self.ag = account_usage, account_antigravity
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home/".tokei-accounts"
        self.root = self.home/".cockpit_tools"
        self.core = SimpleNamespace(HOME=str(self.home), _SCAN_CACHE_FILE=str(self.state/"cache"/"scan_cache.json"))
        self.enterContext(patch.dict(os.environ, QUOTALENS_AG_CACHE_HASHES=json.dumps({"default":TAG})))
        self.enterContext(patch.object(quota_poll.time, "time", return_value=NOW))
        with quota_local.ledger(self.home, self.state, START) as db:
            self.first = quota_local.identify(db, "codex", EMAIL, "plus")["id"]
            self.second = quota_local.identify(db, "codex", MAIL2, "plus")["id"]
            self.agid = quota_local.identify(db, "antigravity", MAIL3, "Google AI Pro")["id"]
        self.file = self.state/quota_local.NAME

    def make(self):
        setup_source(self.home, self.root, NOW, BIRTH)

    def dispatch(self, *args):
        return self.poll.dispatch(self.home, self.state, args, core=self.core)

    def recover(self, mode="preview"):
        result = self.dispatch("recover", mode)
        self.assertTrue(result["ok"], result)
        return result["recovery"]

    def db(self):
        return self.local.ledger(self.home, self.state, NOW)

    def test_preview_apply_repeat_and_native_return(self):
        self.make()
        original = self.file.read_bytes()
        snapshot = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.recover()
        self.assertEqual(original, self.file.read_bytes())
        self.assertFalse(result["applied"])
        self.assertEqual(result["since"], START)
        self.assertEqual(result["added"], 9, result)
        c, g = result["platforms"]
        for entry, matched, readings in ((c,2,3),(g,1,2)):
            self.assertEqual([entry[k] for k in ("matched","readings","requests","owners","issues")],
                             [matched,readings,1,1,[]])
        done = self.recover("apply")
        self.assertEqual(result["platforms"], done["platforms"])
        self.assertEqual(done["lastAdded"], 9)
        self.assertTrue(done["applied"])
        self.assertEqual(self.recover("apply")["added"], 0)
        self.assertEqual(snapshot, {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        import quota_cockpit_usage as supplemental
        with self.db() as db:
            events, total = supplemental.merge_codex(db, [], START, NOW)
            self.assertEqual(total,1)
            index = self.timeline.index(db,NOW)
            assigned = self.local.load_codex(db,index,NOW,events,[],[])[-1]
            self.assertEqual(assigned[0][0], self.first)
            self.assertIsNone(index.active_id)
            native = self.usage.Event(NOW-820, "__default__", "private-session-id", "gpt-5", INPUT, CACHE, OUTPUT, "fast")
            events, total = supplemental.merge_codex(db,[native],START,NOW)
            self.assertEqual((total,events), (0,[native]))
            self.assertEqual(self.local.load_codex(db,index,NOW,events,[],[])[-1][0][0], self.first)
            report = self.ag.collect(self.home, NOW, START, db=db)
            account = next(a for a in report["accounts"] if a["id"]==self.agid)
            self.assertEqual(len(account["models"]),1,report)
            self.assertEqual(account["models"][0]["input"],1300)
            self.assertEqual(account["models"][0]["output"],100)
            ledgers = ({"native-id":(NOW-550, "gemini-2.5-pro",1300,400,100,None)}, {}, {})
            self.assertEqual(supplemental.merge_agy(db,ledgers,START,NOW,({},{})),0)
            self.assertEqual(len(ledgers[0]),1)
        persisted = self.file.read_bytes() + json.dumps(done).encode()
        for value in (COD, OTHER, AG, EMAIL, MAIL2, MAIL3, "private-session-id", "never-copy-secret",
                      "private-identity","sensitive-local-path","private-conversation-id","never-copy-checkpoint",
                      str(self.home)):
            self.assertNotIn(value.encode(), persisted)

    def test_account_breakdown_and_last_real_change_survive_empty_rescans(self):
        self.make()
        preview = self.recover()
        self.assertIsNone(preview["lastChange"])
        c, g = preview["platforms"]
        self.assertEqual(c["accounts"], [
            dict(id=self.first, readings=3, owners=1, tokens=INPUT+OUTPUT, first=NOW-920, last=NOW-460,
                 pools={"weekly": 3}, existing=0, conflicts=0),
            dict(id=self.second, readings=0, owners=0, tokens=0, first=None, last=None,
                 pools={}, existing=0, conflicts=0)])
        self.assertEqual(g["accounts"], [dict(id=self.agid, readings=2, owners=1, tokens=1400, first=NOW-620,
                         last=NOW-360, pools={"gemini-weekly": 2}, existing=0, conflicts=0)])
        exposed = json.dumps(preview)
        for value in (EMAIL, MAIL2, MAIL3, "never-copy-secret", "private-session-id", "sensitive-local-path"):
            self.assertNotIn(value, exposed)
        self.assertIsNone(self.recover("on")["lastChange"])
        receipt = dict(at=NOW, automatic=True, readings=5, requests=2, owners=2, revoked=0, tokens=2814)
        self.assertEqual(self.dispatch("recover-startup")["recovery"]["lastChange"], receipt)
        for result in (self.recover("apply"), self.recover(), self.recover("off")):
            self.assertEqual(result["lastChange"], receipt)
            self.assertEqual(result["lastAdded"], 0)
        repeated = self.recover()["platforms"][0]
        row = next(a for a in repeated["accounts"] if a["id"] == self.first)
        self.assertEqual((row["existing"], row["first"], row["last"]), (3, None, None))

    def test_only_retraction_after_cockpit_usage_rotation_is_a_change(self):
        self.make()
        self.recover("apply")
        with closing(sqlite3.connect(self.root/"codex_session_usage.sqlite")) as db, db:
            db.execute("DELETE FROM session_usage_events")
        log = self.root/"logs"/"app.log"
        first = log.read_text(encoding="utf-8").splitlines()[0]
        with log.open("a", encoding="utf-8") as f:
            f.write(first.replace(COD, OTHER) + "\n")
        preview = self.recover()
        self.assertEqual((preview["added"], preview["revoked"]), (0, 1))
        self.assertTrue(preview["platforms"][0]["noCodexRequests"])
        self.assertEqual(preview["lastChange"]["revoked"], 0)
        done = self.dispatch("recover", "apply")
        self.assertTrue(done["changed"])
        self.assertEqual(done["recovery"]["lastChange"],
                         dict(at=NOW, automatic=False, readings=0, requests=0, owners=0, revoked=1, tokens=0))
        self.assertFalse(self.dispatch("recover", "apply")["changed"])

    def test_antigravity_late_native_request_keeps_a_strictly_matching_owner(self):
        self.make()
        self.recover("apply")
        with self.db() as db:
            model = db.execute("SELECT model FROM cockpit_requests WHERE platform='antigravity'").fetchone()[0]
            actual = (NOW-550, model, 1300, 400, 100, None)
            def native(path, row=actual, duplicate=False):
                rows = {"primary":row}
                src = {"primary":str(path)}
                if duplicate:
                    rows["another"] = row
                    src["another"] = str(path)
                report = self.ag.collect(self.home, NOW, START, db=db,
                    _prepared=(({},{}),(rows,src,{}),[]))
                return next(a["models"] for a in report["accounts"] if a["id"] == self.agid)
            source = self.home/".gemini"/"antigravity"
            self.assertEqual(native(source)[0]["requests"],1)
            self.assertFalse(native(self.home/".gemini"/"antigravity-cli"))
            self.assertFalse(native(source, actual[:2]+(1301,400,100,None)))
            self.assertFalse(native(source, duplicate=True))

    def test_revised_codex_row_does_not_double_spend_the_original(self):
        self.make()
        self.recover("apply")
        with closing(sqlite3.connect(self.root/"codex_session_usage.sqlite")) as db, db:
            db.execute("UPDATE session_usage_events SET input_tokens=input_tokens+1")
        c = self.recover("apply")["platforms"][0]
        self.assertEqual(c["requests"],0)
        self.assertGreaterEqual(c["conflicts"],1)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cockpit_requests WHERE platform='codex'").fetchone()[0],1)

    def test_no_matching_codex_calls_is_not_a_failed_read(self):
        self.make()
        with closing(sqlite3.connect(self.root/"codex_session_usage.sqlite")) as db, db:
            db.execute("UPDATE session_usage_events SET timestamp=?", (START-60,))
        c = self.recover()["platforms"][0]
        self.assertTrue(c["noCodexRequests"])
        self.assertEqual(c["readings"],3)
        self.assertFalse(c["issues"])

    def test_day_batches_are_atomic_on_late_failure(self):
        import quota_cockpit_points as pts
        self.make()
        with self.db() as db:
            original = pts._read
            def fail_second(src, platform, targets, now, stats, budget):
                if now == NOW:
                    raise pts.CockpitPointsError("busy")
                return original(src, platform, targets, now, stats, budget)
            with closing(sqlite3.connect(self.root/"platform-quota-history-v1.sqlite")) as old, old:
                old.execute("INSERT INTO quota_observations VALUES(?,?,?,?,?,?,?)",
                      ("antigravity",AG,BIRTH,"gemini-weekly",(NOW-1000)*1000,95,(NOW+3200)*1000))
            with patch.object(pts,"_DAY",600), patch.object(pts,"_read",side_effect=fail_second):
                with self.assertRaisesRegex(pts.CockpitPointsError,"busy"):
                    pts.backfill(db,self.home,self.root,"antigravity",{AG:self.agid},START,NOW,{AG:BIRTH})
            self.assertEqual(db.execute("SELECT count(*) FROM local_readings").fetchone()[0],0)

    @unittest.skipUnless(os.name == "nt", "Cockpit directory aliases are specific to Windows")
    def test_known_windows_junction_alias_uses_only_the_other_fixed_folder(self):
        self.make()
        self.root.rename(self.home/".antigravity_cockpit")
        with patch.object(Path,"is_junction",lambda p:p==self.root), patch.object(
                os,"readlink",return_value=str(self.home/".antigravity_cockpit")):
            self.assertEqual(self.recover()["added"],9)
        with patch.object(Path,"is_junction",lambda p:p==self.root), patch.object(
                os,"readlink",return_value=str(self.home/"unrelated")):
            self.assertEqual(self.recover()["platforms"][0]["issues"],["unsafe"])

    def test_startup_respects_preference_even_when_poll_skipped(self):
        self.make()
        with self.db() as db:
            self.local.set_value(db, "last_poll", NOW-5)
        with patch.object(self.repair, "_manifest", side_effect=AssertionError):
            self.assertTrue(self.dispatch("recover-startup")["skipped"])
            self.assertNotIn("recoverOnOpen", self.dispatch("poll"))
            self.assertTrue(self.recover("on")["automatic"])
        self.assertTrue(self.dispatch("poll")["recoverOnOpen"])
        self.assertTrue(self.dispatch("recover-startup")["changed"])
        self.assertFalse(self.dispatch("recover-startup")["changed"])
        self.assertFalse(self.recover("off")["automatic"])
        self.assertTrue(self.dispatch("recover-startup")["skipped"])

    def test_changed_source_between_preview_and_write_and_delayed_publication(self):
        self.make()
        self.assertEqual(self.recover()["added"],9)
        with self.db() as db:
            self.local.put(db,self.first,"weekly",NOW-700,91,NOW+500,"codex-cli")
        done = self.recover("apply")
        self.assertEqual(done["added"],8)
        self.assertEqual(done["platforms"][0]["conflicts"],1)
        with self.db() as db:
            pct, source = db.execute("SELECT remaining,source FROM local_readings WHERE observed=?", (NOW-700,)).fetchone()
            self.assertEqual((pct,source),(91,"codex-cli"))
        with closing(sqlite3.connect(self.root/"codex-quota-history-v1.sqlite")) as db, db:
            db.executemany("INSERT INTO quota_samples VALUES(?,?,?,NULL,?)", [
                (COD,"private-identity",(NOW-880)*1000,85),(COD,"private-identity",(START-60)*1000,99)])
        self.assertEqual(self.recover("apply")["added"],1)
        self.assertEqual(self.recover()["added"],0)

    def test_busy_preview_stops_and_reopens_without_touching_the_real_ledger(self):
        self.make()
        before = self.file.read_bytes()
        with closing(sqlite3.connect(self.file)) as writer, patch.object(self.local, "_COPY_WAIT", .03):
            writer.execute("BEGIN EXCLUSIVE")
            try:
                self.assertEqual(self.dispatch("recover", "preview"), dict(ok=False, error="busy"))
            finally:
                writer.rollback()
        result = self.recover()
        self.assertEqual(result["added"], 9)
        self.assertIsNone(result["lastRun"])
        self.assertEqual(before, self.file.read_bytes())

    def test_busy_source_then_retry_preserves_partial_startup_and_avoids_duplicates(self):
        self.make()
        self.recover("on")
        with closing(sqlite3.connect(self.root/"codex_session_usage.sqlite")) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            partial = self.dispatch("recover-startup")
            self.assertTrue(partial["changed"])
            self.assertEqual(partial["recovery"]["platforms"][0]["issues"], ["busy"])
            self.assertEqual(partial["recovery"]["added"], 7)
            writer.rollback()
        retry = self.dispatch("recover-startup")
        self.assertEqual(retry["recovery"]["added"], 2)
        self.assertEqual(retry["recovery"]["lastIssues"], 0)
        self.assertEqual(retry["recovery"]["lastChange"]["tokens"], INPUT+OUTPUT)
        self.assertFalse(self.dispatch("recover-startup")["changed"])

    def test_damaged_optional_files_do_not_cancel_other_sources(self):
        self.make()
        (self.root/"codex_session_usage.sqlite").write_bytes(b"not a database")
        (self.root/"account_usage_attribution.json").write_text("bad json")
        result = self.recover("apply")
        a,b = result["platforms"]
        self.assertEqual((a["readings"],a["requests"],b["requests"],b["owners"]), (3,0,1,0))
        self.assertEqual((a["issues"],b["issues"]),(["invalid"],["invalid"]))
        self.assertEqual(result["lastIssues"],2)
        self.assertFalse(self.dispatch("recover","apply","/tmp/raw")["ok"])
        self.assertFalse(self.dispatch("recover","startup")["ok"])

    def test_no_new_accounts_or_ambiguous_matches(self):
        self.make()
        with self.db() as db:
            self.local.set_value(db, "reserved:"+self.second, 1)
        with closing(sqlite3.connect(self.root/"codex_accounts.sqlite")) as db, db:
            db.execute("INSERT INTO summaries VALUES(?,?,?,?,0,0,'')",("duplicate",EMAIL,"plus",BIRTH))
        a,b = self.recover("apply")["platforms"]
        self.assertEqual((a["matched"],a["unmatched"],a["readings"],a["requests"]), (0,3,0,0))
        self.assertEqual(b["matched"],1)
        with self.db() as db:
            self.assertEqual(self.local.info(db)["count"],3)

    def test_no_data_is_harmless(self):
        self.assertTrue(all(not x["found"] for x in self.recover()["platforms"]))
        self.assertFalse(self.root.exists())
        self.assertFalse((self.home/".antigravity_cockpit").exists())

    def test_recreated_identity_does_not_trust_new_raw_id_or_birth(self):
        self.make()
        state = self.home/"alternate-state"
        with self.local.ledger(self.home,state,START) as db:
            source, rows = self.repair._manifest(self.home,"codex",NOW)
            self.assertEqual(len(self.repair._match(db,"codex",rows)[0]),2)
            for change in (("replaced",*rows[0][1:]), (*rows[0][:3],BIRTH+1),
                           (rows[0][0],rows[1][1],*rows[0][2:])):
                self.assertFalse(self.repair._match(db,"codex",[change])[0])

    def test_approximate_native_collision_is_never_new_ownership(self):
        self.make()
        def event(offset=0, model="gpt-5", origin="private-session-id"):
            return self.usage.Event(NOW-820+offset, "__default__", origin, model, INPUT, CACHE, OUTPUT)
        for native in ([event(-1)], [event(1)], [event(model="other")], [event(origin="another")],
                       [event(), event()], [event(model="group/routed")]):
            with self.subTest(rows=len(native)), patch.object(
                    self.usage,"tokei_events",return_value=(native,[],False)):
                c = self.recover()["platforms"][0]
                self.assertEqual((c["requests"], c["owners"], c["conflicts"]), (0, 0, 1))
                self.assertEqual(sum(a["tokens"] for a in c["accounts"]), 0)
        with patch.object(self.usage,"tokei_events",return_value=([event()],[],False)):
            c = self.recover()["platforms"][0]
            self.assertEqual((c["requests"], c["owners"], c["conflicts"]), (0, 1, 0))
            self.assertEqual(sum(a["tokens"] for a in c["accounts"]), INPUT+OUTPUT)

    def test_malformed_count_or_model_cannot_supply_a_preview_owner(self):
        self.make()
        with closing(sqlite3.connect(self.root/"codex_session_usage.sqlite")) as db, db:
            db.execute("UPDATE session_usage_events SET model='not-a-model?'")
        c = self.recover()["platforms"][0]
        self.assertEqual((c["requests"], c["owners"], c["conflicts"]), (0, 0, 1))

    def test_existing_local_requests_and_manual_attribution_are_protected(self):
        self.make()
        native = self.usage.Event(NOW-820, "__default__", "private-session-id", "gpt-5", INPUT, CACHE, OUTPUT, "fast")
        (self.state/"account-links.json").write_text(json.dumps([dict(id=self.second,start=NOW-880,end=NOW-750)]))
        with patch.object(self.usage,"tokei_events",return_value=([native],[],False)):
            c = self.recover("apply")["platforms"][0]
        self.assertEqual((c["requests"],c["owners"],c["existing"]),(0,0,1))


if __name__ == "__main__":
    unittest.main()
