"""Exercise timeline import with synthetic identities, logs and SQLite fixtures."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_identity as identity
    import quota_timeline as timeline
finally:
    sys.path.pop(0)


CUT = 1_790_000_000
BORN = CUT - 10000
A, B = "private-raw-id-A", "private-raw-id-B"
IDS = {uid: hashlib.sha256(("codex:" + uid).encode()).hexdigest()[:16] for uid in (A, B)}
INSTANCE = "/fixture/not-a-real-instance"
MAIL = "fixture-private@example.invalid"


def event(at, **changes):
    fields = dict(at=at, instance="__default__", model="private-model", session="private-session",
                  inp=15, cached=10, out=7, manual=False)
    return SimpleNamespace(**{**fields, **changes})


class TimelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / ".cockpit_tools"
        self.root.mkdir()
        self.state = self.home / "legacy"
        self.state.mkdir()
        self.observations = self.state / "account-observations.sqlite"
        self.path = self.home / "independent.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        timeline.initialize(self.db)
        self.accounts = {aid: {"_created": BORN} for aid in IDS.values()}
        self.tags = {aid: timeline.ownertag(uid, BORN) for uid, aid in IDS.items()}
        self.warnings = []

    def sources(self, current=A, binding=A, used=BORN):
        with closing(sqlite3.connect(self.root / "codex_accounts.sqlite")) as src, src:
            src.execute("CREATE TABLE summaries(account_id,email,created_at,last_used)")
            src.executemany("INSERT INTO summaries VALUES(?,?,?,?)", [(u, MAIL, BORN, used) for u in (A, B)])
            src.execute("CREATE TABLE account_index_state(state)")
            src.execute("INSERT INTO account_index_state VALUES(?)", (json.dumps({"current_id": current}),))
        with closing(sqlite3.connect(self.root / "instance_registry.sqlite")) as src, src:
            src.execute("CREATE TABLE instance_registry(registry,active,state)")
            src.execute("INSERT INTO instance_registry VALUES('codex_instances.json',1,?)",
                        (json.dumps({"defaults": {"bindAccountId": binding}}),))
            src.execute("CREATE TABLE instance_profiles(registry,instance_id,account_id,profile)")
            src.execute("INSERT INTO instance_profiles VALUES('codex_instances.json',?,?,?)",
                        (INSTANCE, B, json.dumps({"lastLaunchedAt": (CUT - 500) * 1000})))

    def switches(self, *entries):
        with closing(sqlite3.connect(self.root / "switch_history.sqlite")) as src, src:
            src.execute("CREATE TABLE history(scope,timestamp,payload)")
            for at, uid, instance in entries:
                src.execute("INSERT INTO history VALUES('codex',?,?)", (at * 1000, json.dumps(
                    dict(instanceId=instance, accountId=uid, success=True, localOk=True))))

    def samples(self, *records):
        with closing(sqlite3.connect(self.observations)) as src, src:
            src.execute("CREATE TABLE samples(at INTEGER PRIMARY KEY, owner TEXT)")
            src.executemany("INSERT INTO samples VALUES(?,?)", records)

    def migrate(self):
        return timeline.migrate(self.db, self.home, self.state, CUT, IDS)

    def observe(self, *entries):
        for at, owner in entries:
            timeline.sample(self.db, at, IDS.get(owner))

    def retain(self, events, now=CUT + 300):
        return timeline.retain(self.db, timeline.index(self.db, now), events, self.accounts,
                               now, self.warnings, self.tags)

    def assert_private(self):
        self.db.commit()
        raw = self.path.read_bytes()
        for val in (A, B, MAIL, INSTANCE, str(self.home), "private-model", "private-session", "__default__"):
            self.assertNotIn(val.encode(), raw)

    def test_switches_bindings_exact_log_success_and_cutoff_survive_removal(self):
        self.sources()
        self.switches((CUT - 500, A, ""), (CUT - 300, B, None),
                      (CUT - 200, A, "other"), (CUT + 10, B, ""))
        logs = self.root / "logs"
        logs.mkdir()
        stamp = datetime.fromtimestamp(CUT - 100, timezone.utc).isoformat()
        (logs / "app.log").write_text(
            f"{stamp}  INFO [Codex Switch][Backend] switch_account_managed finished: "
            f"account_id={A}, elapsed_ms=1, total_ms=4\n", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(self.migrate(), [])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.assert_private()
        with patch.object(identity, "build_index", side_effect=AssertionError("Legacy rescan")):
            self.assertEqual(timeline.migrate(self.db, self.home, self.state, CUT + 200, IDS), [])
            idx = timeline.index(self.db, CUT + 200)
        self.assertIsNone(idx.active_id)
        for delta, expected in ((-506, None), (-490, A), (-305, None), (-303, None),
                                (-290, B), (-100, None), (-80, A), (0, A), (1, None), (190, None)):
            self.assertEqual(idx.resolve("default", CUT + delta, "one-thread")[0], IDS.get(expected))
        self.assertEqual(idx.resolve(INSTANCE, CUT - 10), (IDS[B], "独立实例启动绑定"))
        self.assertEqual(idx.resolve("other", CUT - 10), (IDS[A], "切号成功记录"))
        self.assertIsNone(idx.resolve(INSTANCE, CUT + 1)[0])
        self.assertIsNone(idx.resolve("other", CUT + 1)[0])

    def test_inferred_start_and_legacy_conflict_never_propagate(self):
        self.sources(used=CUT - 450)
        self.migrate()
        self.observe((CUT, B), (CUT + 100, B))
        idx = timeline.index(self.db, CUT + 100)
        self.assertEqual(idx.active_id, IDS[B])
        self.assertEqual(idx.resolve("", CUT), (IDS[A], "按最近启用时间推断"))
        self.assertEqual(idx.resolve("", CUT + 5), (IDS[B], "相邻两次同号采样"))
        self.assertIsNone(idx.resolve("", CUT - 454)[0])

    def test_old_samples_are_separate_from_new_even_with_the_same_owner(self):
        self.sources()
        self.samples((CUT - 100, IDS[A]), (CUT - 20, IDS[A]), (CUT + 2, IDS[A]))
        original = self.observations.read_bytes()
        self.migrate()
        self.observe((CUT - 5, A), (CUT + 10, A), (CUT + 190, A), (CUT + 371, A))
        idx = timeline.index(self.db, CUT + 400)
        self.assertEqual(idx.resolve("", CUT - 40), (IDS[A], "相邻两次同号采样"))
        self.assertIsNone(idx.resolve("", CUT - 10)[0])
        self.assertIsNone(idx.resolve("", CUT + 5)[0])
        self.assertEqual(idx.resolve("", CUT + 100)[0], IDS[A])
        self.assertIsNone(idx.resolve("", CUT + 200)[0])
        self.assertIsNone(idx.resolve(INSTANCE, CUT + 100)[0])
        self.assertEqual(self.observations.read_bytes(), original)

    def test_current_account_expires_and_unknowns_and_collisions_break_runs(self):
        self.observe((CUT, A))
        self.assertEqual(timeline.index(self.db, CUT + 180).active_id, IDS[A])
        self.assertIsNone(timeline.index(self.db, CUT + 181).active_id)
        self.observe((CUT + 30, None), (CUT + 60, A), (CUT + 90, B), (CUT + 90, A))
        idx = timeline.index(self.db, CUT + 95)
        self.assertIsNone(idx.active_id)
        for at in (CUT + 5, CUT + 40, CUT + 80, CUT + 100):
            self.assertIsNone(idx.resolve("", at)[0])
        self.observe((CUT + 110, B), (CUT + 150, B))
        self.assertEqual(timeline.index(self.db, CUT + 160).resolve("", CUT + 130)[0], IDS[B])
        with self.assertRaises(ValueError):
            timeline.sample(self.db, CUT + 180, A)
        self.assert_private()

    def test_poll_lookup_matches_timeline_at_cutoff_conflicts_and_expiry(self):
        self.assertIsNone(timeline.active_id(self.db, CUT))
        self.observe((CUT - 1, B))
        self.assertEqual(timeline.active_id(self.db, CUT), IDS[B])
        self.migrate()
        self.db.execute("INSERT INTO quota_timeline_samples VALUES(1,?,?)", (CUT, IDS[B]))
        self.assertIsNone(timeline.active_id(self.db, CUT))
        self.observe((CUT, A), (CUT + 181, None), (CUT + 200, A), (CUT + 201, A),
                     (CUT + 201, B), (CUT + 300, B), (CUT + 700, A))
        self.db.execute("INSERT INTO quota_timeline_samples VALUES(0,?,?)", (CUT + 400.5, IDS[A]))
        self.db.execute("INSERT INTO quota_timeline_samples VALUES(0,?,?)", (CUT + 720, "bad-id"))
        for offset in (-1, 0, 180, 181, 199, 200, 201, 300, 401, 480, 481, 699, 700, 720):
            now = CUT + offset
            self.assertEqual(timeline.active_id(self.db, now), timeline.index(self.db, now).active_id)
        self.observe((CUT + 36*86400, B))
        self.assertEqual(self.db.execute("SELECT count(*) FROM quota_timeline_samples").fetchone()[0], 1)

    def test_missing_mapped_owner_still_interrupts_previous_switch(self):
        self.sources()
        self.switches((CUT - 300, A, ""), (CUT - 150, "removed-identity", ""),
                      (CUT - 50, A, ""), (CUT - 50, B, ""))
        self.migrate()
        idx = timeline.index(self.db, CUT + 100)
        self.assertEqual(idx.resolve("", CUT - 250)[0], IDS[A])
        self.assertIsNone(idx.resolve("", CUT - 100)[0])
        self.assertEqual(idx.resolve("", CUT - 10), (None, "账号证据冲突"))
        self.assert_private()
        self.assertNotIn(b"removed-identity", self.path.read_bytes())

    def test_conflicting_old_current_id_cannot_own_new_events(self):
        self.sources(current=A, binding=B)
        self.switches((CUT - 300, A, ""))
        self.assertTrue(self.migrate())
        self.observe((CUT + 10, B), (CUT + 100, B))
        idx = timeline.index(self.db, CUT + 150)
        self.assertTrue(idx.warnings)
        self.assertFalse(idx.conflict)
        self.assertIsNone(idx.resolve("", CUT - 100)[0])
        self.assertEqual(idx.resolve("", CUT + 50)[0], IDS[B])

    def test_exact_request_owners_remain_compatible_and_creation_time_is_bound(self):
        old = identity.AccountIndex(CUT)
        old.switches["__default__"] = ([CUT - 180], [A])
        e = event(CUT - 90)
        identity.retain_owners(old, [e], {A: {"_created": BORN}}, self.state, CUT, [])
        original = self.observations.read_bytes()
        self.migrate()
        tag = self.db.execute("SELECT owner FROM codex_owners").fetchone()[0]
        self.assertEqual(tag, self.tags[IDS[A]])
        self.assertEqual(self.observations.read_bytes(), original)
        events = [e, event(e.at, cached=5), event(e.at, session="other"), event(e.at + 1)]
        owners = self.retain(events)
        self.assertEqual(owners[0], (IDS[A], "本机已核实记录"))
        self.assertTrue(all(owner is None for owner, _ in owners[1:]))
        self.accounts[IDS[A]]["_created"] = BORN + 1
        self.tags[IDS[A]] = timeline.ownertag(A, BORN + 1)
        self.assertIsNone(self.retain([e])[0][0])
        self.assertFalse(self.warnings)
        self.assert_private()

    def test_retained_conflicts_are_permanent_and_manual_events_are_not_retained(self):
        self.observe((CUT, A), (CUT + 90, A))
        real = event(CUT + 30)
        self.tags.clear()  # Direct accounts can first appear after migration.
        self.retain([real, event(CUT + 35, manual=True), event(CUT + 40, model="group/synthetic")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 1)
        self.db.execute("DELETE FROM quota_timeline_samples")
        self.assertEqual(self.retain([real])[0], (IDS[A], "本机已核实记录"))
        self.observe((CUT, B), (CUT + 90, B))
        self.assertIsNone(self.retain([real])[0][0])
        self.db.execute("DELETE FROM quota_timeline_samples")
        self.assertIsNone(self.retain([real])[0][0])
        self.retain([], now=CUT + 36 * 86400)
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 0)
        self.assert_private()

    def test_exact_lookups_are_batched_without_reading_unrelated_owners(self):
        self.observe((CUT, A), (CUT + 90, A))
        requests = [event(CUT + 30, inp=20+i) for i in range(1002)]
        self.retain(requests)
        self.db.execute("DELETE FROM quota_timeline_samples")
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            self.retain([])
            self.retain([event(CUT + 30, model="group/relay")])
            self.assertFalse(any("SELECT fingerprint" in sql for sql in statements))
            result = self.retain([*requests, requests[0], event(CUT + 30, inp=9999)])
        finally:
            self.db.set_trace_callback(None)
        lookups = [sql for sql in statements if "SELECT fingerprint" in sql]
        self.assertTrue(1 < len(lookups) < 10)
        self.assertTrue(all("WHERE fingerprint IN" in sql for sql in lookups))
        self.assertEqual(result[:-1], [(IDS[A], "本机已核实记录")] * (len(requests) + 1))
        self.assertIsNone(result[-1][0])
        self.assertFalse(self.warnings)

    def test_invalid_expired_or_future_legacy_fingerprints_are_not_imported(self):
        with closing(sqlite3.connect(self.observations)) as src, src:
            src.execute("CREATE TABLE codex_owners(fingerprint,at,owner)")
            src.executemany("INSERT INTO codex_owners VALUES(?,?,?)", [
                (b"a"*32, CUT - 1, b""), (b"b"*32, CUT + 1, b"x"*32),
                (b"c"*32, CUT - 36*86400, b"x"*32), (b"d"*32, CUT - 1, MAIL),
                (MAIL, CUT - 1, b"x"*32)])
        self.assertTrue(self.migrate())
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM codex_owners")],
                         [(b"a"*32, CUT - 1, b"")])
        self.assert_private()

    def test_caller_controls_transactions(self):
        self.sources()
        self.db.execute("BEGIN")
        timeline.initialize(self.db)
        self.migrate()
        self.observe((CUT, A), (CUT + 80, A))
        self.retain([event(CUT + 40)])
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        for table in ("quota_timeline_meta", "quota_timeline_samples", "quota_timeline_bindings", "codex_owners"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
