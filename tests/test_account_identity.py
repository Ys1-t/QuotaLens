"""Offline tests with synthetic Cockpit databases, no user data or on-disk fixtures."""

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from windows import account_identity as identity


START = 1_770_000_000


def observation(offset, account):
    return START + offset, hashlib.sha256(("codex:" + account).encode()).hexdigest()[:16]


class AccountIdentityTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE account_index_state (state TEXT);
            CREATE TABLE summaries (account_id TEXT, created_at INTEGER, last_used INTEGER);
            CREATE TABLE current_refs (platform TEXT, account_id TEXT);
            CREATE TABLE instance_registry (registry TEXT, active INTEGER, state TEXT);
            CREATE TABLE instance_profiles (registry TEXT, instance_id TEXT, account_id TEXT, profile TEXT);
            CREATE TABLE history (scope TEXT, timestamp INTEGER, payload TEXT);
            CREATE TABLE quota_samples (account_id TEXT);
            INSERT INTO current_refs VALUES ('cursor','unrelated');
        """)
        for name in ("A", "B"):
            self.db.execute("INSERT INTO summaries VALUES (?,?,?)", (name, START, START))

    def build(self, observations=None, log=b""):
        def rows(path, sql, warnings):
            return self.db.execute(sql).fetchall()

        with patch.object(identity, "_rows", side_effect=rows), \
                patch.object(Path, "is_dir", return_value=True), \
                patch.object(Path, "glob", return_value=[Path("app.log.2026-02-01")]), \
                patch.object(Path, "open", return_value=io.BytesIO(log)):
            return identity.build_index(Path("fake-home"), START + 1000, observations)

    def switch(self, offset, account, instance="__default__", scope="codex", **overrides):
        payload = dict(instanceId=instance, accountId=account, success=True)
        payload.update(overrides)
        self.db.execute("INSERT INTO history VALUES (?,?,?)",
                        (scope, (START + offset) * 1000, json.dumps(payload)))

    def current(self, account, binding=None, used=None):
        self.db.execute("INSERT INTO account_index_state VALUES (?)",
                        (json.dumps({"current_id": account, "complete": True}),))
        self.db.execute("INSERT INTO instance_registry VALUES ('codex_instances.json',1,?)",
                        (json.dumps({"defaults": {"bindAccountId": binding}}),))
        if used is not None:
            self.db.execute("UPDATE summaries SET last_used=? WHERE account_id=?", (START + used, account))

    def test_repeated_switches_split_even_one_continuing_session(self):
        self.current("A", "A")
        self.switch(100, "A")
        self.switch(200, "B")
        self.switch(250, "A", success=False)
        self.switch(270, "A", localOk=False)
        self.switch(280, "A", scope="antigravity")
        self.switch(300, "A")
        index = self.build([observation(170, "A"), observation(230, "B")])
        self.assertEqual("A", index.active_id)
        for offset, account in [(90, None), (100, None), (160, "A"), (185, "A"),
                                (195, None), (200, None), (205, None), (220, "B"),
                                (290, "B"), (310, "A"), (1010, None)]:
            with self.subTest(offset=offset):
                self.assertEqual(account, index.resolve("__default__", START + offset, "same-thread")[0])
        self.assertIsNone(index.resolve("other", START + 310)[0])

    def test_log_success_only_with_time_zone_and_milliseconds(self):
        self.current("B", "B")
        date = datetime.fromtimestamp(START + 100, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        good = (date + ".457710500+00:00  INFO [Codex Switch][Backend] "
                "switch_account_managed finished: account_id=B, elapsed_ms=7, total_ms=23\r\n").encode()
        fake = good.replace(b"finished", b"started").replace(b"account_id=B", b"account_id=A")
        index = self.build(log=fake + b"x" * 2048 + good.replace(b"account_id=B", b"account_id=A") + good)
        self.assertIsNone(index.resolve("", START + 80)[0])
        self.assertEqual(("B", "切号成功记录"), index.resolve("default", START + 120))

    def test_binding_and_current_must_agree_for_inference(self):
        self.current("A", "A", 100)
        index = self.build()
        self.assertIsNone(index.resolve("", START + 50)[0])
        self.assertIsNone(index.resolve("", START + 100)[0])
        self.assertEqual(("A", "按最近启用时间推断"), index.resolve("", START + 200))
        self.db.execute("INSERT INTO current_refs VALUES ('codex', 'B')")
        index = self.build()
        self.assertIsNone(index.active_id)
        self.assertTrue(index.warnings)
        self.assertIsNone(index.resolve("", START + 200)[0])

    def test_current_account_is_not_retrospective_evidence(self):
        self.current("A", "A", 0)
        index = self.build()
        self.assertIsNone(index.resolve("", START + 10)[0])
        self.assertTrue(index.warnings)

    def test_fast_sampler_only_reads_current_references_and_default_binding(self):
        self.current("A", "A")

        def read_current(path, sql, warnings):
            self.assertIn(path.name, {"codex_accounts.sqlite", "provider_current_accounts.sqlite",
                                      "instance_registry.sqlite"})
            self.assertNotIn("summaries", sql)
            self.assertNotIn("instance_profiles", sql)
            return self.db.execute(sql).fetchall()

        with patch.object(identity, "_rows", side_effect=read_current), \
                patch.object(Path, "is_dir", return_value=True), \
                patch.object(Path, "glob", side_effect=AssertionError("unexpected log scan")):
            self.assertEqual(identity.read_active(Path("fake-home")), "A")
            self.db.execute("UPDATE instance_registry SET state=?",
                            (json.dumps({"defaults": {"bindAccountId": "B"}}),))
            self.assertIsNone(identity.read_active(Path("fake-home")))

    def test_observation_pairs_are_bounded_and_account_specific(self):
        self.db.execute("INSERT INTO quota_samples VALUES ('C')")
        index = self.build([observation(100, "A"), observation(280, "A"),
                            observation(461, "A"), observation(500, "C"),
                            observation(550, "C"), observation(560, "unknown"), observation(580, "C")])
        for offset, expected in [(90, None), (100, "A"), (240, "A"), (280, "A"), (350, None),
                                 (490, None), (530, "C"), (570, None), (590, None)]:
            with self.subTest(offset=offset):
                self.assertEqual(expected, index.resolve("", START + offset)[0])
        self.assertIsNone(index.resolve("independent", START + 120)[0])

    def test_conflicting_records_are_not_guessed(self):
        self.switch(100, "A")
        self.switch(400, "B")
        self.switch(400, "A")
        self.switch(500, "B")
        self.current("A", "A")
        index = self.build([observation(120, "A"), observation(180, "B"), observation(240, "B")])
        for offset in (160, 200, 460, 600):
            self.assertIsNone(index.resolve("", START + offset)[0])

    def test_distinct_instance_uses_its_own_launch_and_switches(self):
        self.current("A", "A", 10)
        self.db.execute("INSERT INTO instance_profiles VALUES ('codex_instances.json','work','B',?)",
                        (json.dumps({"lastLaunchedAt": (START + 50) * 1000}),))
        index = self.build()
        self.assertIsNone(index.resolve("work", START + 25)[0])
        self.assertEqual("B", index.resolve("work", START + 120)[0])
        self.switch(120, "A", "work")
        self.switch(220, "B", "work")
        index = self.build()
        self.assertIsNone(index.resolve("work", START + 100)[0])
        self.assertEqual("A", index.resolve("work", START + 150)[0])
        self.assertEqual("B", index.resolve("work", START + 250)[0])

    def test_same_second_samples_do_not_degrade_to_an_inferred_owner(self):
        self.current("A", "A", 10)
        observations = [observation(200, name) for name in ("A", "B", "A")]
        index = self.build(observations)
        self.assertEqual(index.resolve("", START + 200), (None, "账号证据冲突"))
        self.assertEqual(index.resolve("", START + 201), ("A", "按最近启用时间推断"))
        self.assertEqual(index.resolve("work", START + 200), (None, "缺少独立实例绑定历史"))


class RetainedOwnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.path = self.state / "account-observations.sqlite"
        self.accounts = {"private-owner-a": {"_created": START}, "private-owner-b": {"_created": START}}
        self.index = identity.AccountIndex(START + 1000)
        self.index.switches["__default__"] = ([START + 10, START + 200], list(self.accounts))
        self.warnings = []

    def event(self, t=100, **changes):
        fields = dict(at=START+t, session="secret-session", model="secret-model", instance="__default__",
                      inp=10, cached=4, out=6, manual=False)
        return SimpleNamespace(**{**fields, **changes})

    def run_index(self, events, now=START+1000):
        return identity.retain_owners(self.index, events, self.accounts, self.state, now, self.warnings)

    def test_stored_fingerprints_remain_compatible_for_escaped_and_repeated_labels(self):
        events = [self.event(inp=i+10, instance="跨工作区", session='会话\n"\\' + str(i % 150),
                             model="模型 \U0001f310") for i in range(1100)]
        events.extend([self.event(session="x"*1024), self.event(session="\ud800")])
        with identity.closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE codex_owners(fingerprint,at,owner)")
            matches = list(identity._stored_owners(db, events, START, START+1000))
        for e, (key, existing) in zip(events, matches, strict=True):
            raw = (e.instance, e.session, e.at, e.model, e.inp, e.cached, e.out)
            old = hashlib.sha256(json.dumps(raw, separators=(",", ":")).encode()).digest()
            self.assertEqual(key, old)
            self.assertIsNone(existing)
        for change in (dict(inp=True), dict(cached=11), dict(out=-1), dict(routed=True)):
            self.assertIsNone(identity._request_key(self.event(**change), START, START+1000))

    def test_log_rotation_order_and_strict_match(self):
        events = [self.event(300), self.event()]
        self.assertEqual([x[0] for x in self.run_index(events)], ["private-owner-b", "private-owner-a"])
        original = self.path.read_bytes()
        self.run_index(events)
        self.assertEqual(original, self.path.read_bytes())
        for raw in (b"private-owner", b"secret-model", b"secret-session", b"__default__"):
            self.assertNotIn(raw, original)
        self.index.switches.clear()
        variants = [self.event(101)] + [self.event(**{name: value}) for name, value in
                    dict(session="another", instance="secondary", model="other", inp=11, cached=2, out=5).items()]
        result = self.run_index(events + variants)
        self.assertEqual(result[:2], [("private-owner-b", "本机已核实记录"), ("private-owner-a", "本机已核实记录")])
        self.assertTrue(all(owner is None for owner, why in result[2:]))
        self.assertEqual(self.warnings, [])

    def test_conflict_and_new_boundaries_fail_closed(self):
        events = [self.event(50), self.event(60)]
        self.run_index(events)
        self.index.switches["__default__"] = ([START+50], ["private-owner-b"])
        current = self.run_index(events)
        self.assertEqual(current[0], (None, "切号边界"))
        self.assertIsNone(current[1][0])
        self.index.switches.clear()
        self.assertTrue(all(not owner for owner, _ in self.run_index(events)))

    def test_sampling_deleted_recreated_and_expired(self):
        events = [self.event(), self.event(300)]
        self.index.switches.clear()
        self.index.samples = ([START+90, START+110], ["private-owner-a"]*2)
        self.assertEqual(self.run_index(events)[0][1], "相邻两次同号采样")
        self.index.samples = ([], [])
        self.assertEqual(self.run_index(events)[0][1], "本机已核实记录")
        self.accounts.pop("private-owner-a")
        self.assertIsNone(self.run_index(events)[0][0])
        self.accounts["private-owner-a"] = {"_created": START + 50}
        self.assertIsNone(self.run_index(events)[0][0])
        self.run_index([], START + 36 * 86400)
        self.accounts["private-owner-a"] = {"_created": START}
        self.assertIsNone(self.run_index(events)[0][0])
        with identity.closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 0)

    def test_no_untrusted_sources_or_manual_pollution(self):
        self.accounts["private-owner-b"]["_created"] = START+350
        events = [self.event(1), self.event(manual=True), self.event(model="group/relay"),
                  self.event(session=""), self.event(300)]
        self.run_index(events)
        self.index.switches.clear()
        self.index.active_id = "private-owner-a"
        self.index.inferred_start = START + 5
        self.run_index([self.event(500)])
        self.index.inferred_start = 0
        self.assertTrue(all(not owner for owner, _ in self.run_index(events + [self.event(500)])))

    def test_disabled_and_corrupt_store_return_live_evidence(self):
        event = self.event()
        expected = [self.index.resolve(event.instance, event.at, event.session)]
        result = identity.retain_owners(self.index, [event], self.accounts, None, START+1000, self.warnings)
        self.assertEqual(result, expected)
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"damaged")
        self.assertEqual(self.run_index([event]), expected)
        self.assertTrue(self.warnings)
        self.assertEqual(self.path.read_bytes(), b"damaged")


if __name__ == "__main__":
    unittest.main()
