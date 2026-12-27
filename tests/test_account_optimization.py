"""In-memory, synthetic coverage of repeated Codex report and token loads."""
from collections import defaultdict
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


NOW = 1_799_999_700
A, B = "a" * 16, "b" * 16


def window(minutes, used, reset=NOW + 10):
    return dict(window_minutes=minutes, used_percent=used, resets_at=reset)


def hint(at, primary, secondary=None, plan="plus"):
    return (at, "same-session", dict(limit_id="codex", plan_type=plan,
                                     primary=primary, secondary=secondary))


class AccountOptimizationTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root / "windows"), *sys.path]))
        import account_usage as usage
        import quota_local as local
        import quota_timeline as timeline
        self.usage, self.local, self.timeline = usage, local, timeline
        self.db = self.ledger()

    def ledger(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for sql in self.local._SCHEMA:
            db.execute(sql)
        self.timeline.initialize(db)
        for aid in (A, B):
            self.local.register(db, "codex", aid=aid, label="fixture", plan="plus")
        return db

    def observe(self, observations):
        for at, owner in observations:
            self.timeline.sample(self.db, at, owner)
        return self.timeline.index(self.db, NOW)

    def capture(self, index, hints):
        accounts = self.local._codex_accounts(self.db)
        with self.local.watch_readings(self.db) as writes:
            self.local.capture_codex(self.db, index, accounts, hints, NOW)
        return writes

    def test_large_same_session_replay_matches_rowwise_writes_then_needs_no_writer(self):
        start = NOW - 7000
        index = self.observe((start + i * 100, A if i < 35 else B) for i in range(71))
        hints = [hint(start + i * 5, window(300, i % 30), window(10080, i % 70))
                 for i in range(1400)]
        reference = self.ledger()
        groups = defaultdict(lambda: defaultdict(list))
        self.usage.add_hints(hints, index, self.local._codex_accounts(reference), groups)
        for aid, windows in groups.items():
            for key, rows in windows.items():
                for at, pct, end in rows:
                    self.local.put(reference, aid, key, at, pct, end, "codex-log")
        self.assertEqual(self.capture(index, hints), {A, B})
        self.assertEqual(list(self.local.points(self.db, "codex", NOW)),
                         list(self.local.points(reference, "codex", NOW)))
        self.db.commit()
        statements = []
        self.db.set_trace_callback(lambda sql: statements.append(sql.split()[0].upper()))
        before = self.db.total_changes
        self.assertEqual(self.capture(index, hints + hints[::-1]), set())
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(before, self.db.total_changes)
        self.assertFalse({"INSERT", "UPDATE", "DELETE"}.intersection(statements))
        self.assertLess(len(statements), 25)
        self.db.set_trace_callback(None)
        self.assertEqual(self.capture(index, hints + [hint(NOW - 1, window(300, 84))]), {B})
        self.assertEqual(self.db.total_changes - before, 1)

    def test_cli_wins_conflicting_seconds_do_not_depend_on_cache_order(self):
        index = self.observe([(NOW - 90, A), (NOW, A)])
        self.local.put(self.db, A, "short", NOW - 70, 95, NOW + 30, "codex-cli")
        self.local.put(self.db, A, "weekly", NOW - 60, 71, None, "imported")
        rows = [
            hint(NOW - 70, window(300, 60)),
            hint(NOW - 60, window(10080, 17)),
            hint(NOW - 50, window(300, 33), window(10080, 20)),
            hint(NOW - 50, window(300, 34), window(10080, 20)),
            hint(NOW - 40, window(300, 15, NOW + 10)),
            hint(NOW - 40, window(300, 15, NOW + 50)),
            hint(NOW - 30, window([43200], 12)),
            hint(NOW - 20, window(43200, 55), plan="free"),
        ]
        self.assertEqual(self.capture(index, rows), {A})
        self.assertEqual(self.capture(index, rows[::-1]), set())
        self.assertEqual(list(self.local.points(self.db, "codex", NOW)), [
            (A, "short", NOW - 70, 95, NOW + 30, "codex-cli"),
            (A, "weekly", NOW - 60, 83, NOW + 10, "codex-log"),
            (A, "weekly", NOW - 50, 80, NOW + 10, "codex-log"),
        ])

    def test_first_monthly_log_drop_spanning_scan_start_matches_repeat(self):
        usage = self.usage
        edge = NOW - usage.WEEK
        index = self.observe([(edge - 90, A), (edge, A), (edge + 90, A)])
        self.db.execute("UPDATE local_accounts SET plan='Free' WHERE id=?", (A,))
        self.local.put(self.db, A, "weekly", edge - 90, 70, None, "imported")
        self.local.put(self.db, A, "30d", edge - 100, 83, NOW + 86400, "codex-cli")
        rows = [hint(edge + 50, window(43200, 25, NOW + 86400), plan="free")]
        events = [usage.Event(edge + offset, usage.DEFAULT, "same-session", "model", 100, 30, 1)
                  for offset in (-10, 10)]
        starts = []

        def scan(core, first, now, warnings):
            starts.append(first)
            return [e for e in events if e.at >= first], rows, False

        core = SimpleNamespace(_normalize=str, _exact_pricing_id=str, _override_alias=str,
                               _codex_is_reserve_model=lambda _: False, _quota_cost_value=float,
                               _codex_estimated_cost=lambda *args: 2.)
        with patch.object(usage, "tokei_events", side_effect=scan):
            for _ in range(2):
                result = usage.collect_codex(core, Path("."), NOW, NOW - 60, index, db=self.db)
                owner = next(row for row in result["accounts"] if row["id"] == A)
                self.assertEqual(owner["models"], [])
                self.assertEqual([p["key"] for p in owner["windows"]], ["30d"])
                pool = owner["windows"][0]
                self.assertEqual((pool["sampleCost"], pool["sampleDrop"], pool["sampleTokens"]),
                                 (4, 8, 202))
        self.assertEqual(starts, [edge - 100, NOW - 30 * usage.DAY])

    def test_unusable_or_non_monthly_baseline_does_not_expand_scan(self):
        edge = NOW - self.usage.WEEK
        self.local.put(self.db, A, "weekly", edge - 60, 75, None, "imported")
        self.local.put(self.db, A, "30d", edge - 6 * 3600 - 1, 75, NOW + 60, "codex-cli")
        self.local.put(self.db, B, "30d", edge - 20, 60, NOW - 5, "codex-cli")
        self.assertEqual(self.usage._codex_scan_start(self.db, NOW, NOW), edge)
        self.assertEqual(self.usage._codex_scan_start(self.db, NOW, NOW-31*86400), NOW-31*86400)

    def test_token_observer_only_reads_identity_and_keeps_switch_gap(self):
        usage = self.usage
        start = NOW - 180
        index = self.observe([(start, A), (start + 60, A), (start + 120, B), (NOW, B)])
        events = [usage.Event(start + sec, usage.DEFAULT, "same", "test", 80, 45, 20)
                  for sec in (30, 90, 150)]
        hints = [hint(start + 30, window(10080, 45))]
        seen = []
        with patch.object(self.local, "capture_codex", side_effect=AssertionError("unexpected replay")), \
                patch.object(self.local, "points", side_effect=AssertionError("unexpected history")):
            result = usage.collect_codex(
                object(), Path("."), NOW, start, index, db=self.db, _prepared=(start, events, hints, []),
                _token_observer=lambda _, __, total, owner: seen.append((total, owner and owner["id"])))
        self.assertEqual(result, {"warnings": []})
        self.assertEqual(seen, [(100, A), (100, None), (100, B)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM local_readings").fetchone()[0], 0)

    def test_same_second_conflicting_logins_do_not_become_a_manual_gap(self):
        usage = self.usage
        at = NOW - 600
        index = self.observe([(at, A), (at, B), (at, None), (at, A)])
        self.assertIsNone(self.timeline.active_id(self.db, at))
        self.assertIsNone(self.timeline.index(self.db, at).active_id)
        self.assertEqual(index.resolve(usage.DEFAULT, at), (None, "账号证据冲突"))
        self.assertEqual(index.resolve("other", at), (None, "缺少独立实例绑定历史"))
        index = self.observe([(NOW - 5, B)])
        self.assertEqual(index.active_id, B)
        events = [usage.Event(at + sec, usage.DEFAULT, "same", "test", 90, 10, 10) for sec in (0, 1)]
        links = [dict(id=A, start=at - 10, end=at + 10, requests=0)]
        core = SimpleNamespace(_normalize=str, _exact_pricing_id=str, _override_alias=str,
                               _codex_is_reserve_model=lambda _: False, _quota_cost_value=float,
                               _codex_estimated_cost=lambda *args: 2.)
        result = usage.collect_codex(core, Path("."), NOW, at - 20, index, db=self.db, links=links,
                                     _prepared=(NOW-usage.WEEK, events, [], []))
        self.assertEqual(result["reasons"], {"账号证据冲突": 1})
        self.assertEqual(links[0]["requests"], 1)
        self.assertEqual([e.manual for e in events], [False, True])
        self.assertEqual(result["eligible"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 0)

    def test_unchanged_owner_replay_is_read_only_and_empty_table_skips_fingerprints(self):
        usage, db = self.usage, self.db
        events = [usage.Event(NOW - 60, usage.DEFAULT, "same", "test", i + 20, 5, 10)
                  for i in range(1100)]
        accounts = self.local._codex_accounts(db)
        warnings = []

        def retain(index):
            return self.timeline.retain(db, index, events, accounts, NOW, warnings, {})

        index = self.observe([])
        db.commit()
        with patch.object(self.timeline.identity, "_request_key", side_effect=AssertionError("empty ledger")):
            self.assertEqual(retain(index), [(None, "缺少该时段的账号证据")] * len(events))
        self.assertFalse(db.in_transaction)
        index = self.observe([(NOW - 120, A), (NOW - 60, A)])
        self.assertEqual(retain(index), [(A, "相邻两次同号采样")] * len(events))
        self.assertEqual(db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], len(events))
        db.commit()
        self.assertEqual(retain(index), [(A, "相邻两次同号采样")] * len(events))
        self.assertFalse(db.in_transaction)
        # A real conflict for the same second still invalidates retained proofs.
        index = self.observe([(NOW - 60, B)])
        self.assertEqual(retain(index), [(None, "账号证据冲突")] * len(events))
        self.assertEqual(db.execute("SELECT count(*) FROM codex_owners WHERE length(owner)=0").fetchone()[0],
                         len(events))
        self.assertEqual(warnings, [])

    def test_another_report_saves_a_conflicting_owner_before_the_write(self):
        usage, timeline = self.usage, self.timeline
        identity = timeline.identity
        index = self.observe([(NOW - 120, A), (NOW - 60, A)])
        accounts = self.local._codex_accounts(self.db)
        event = usage.Event(NOW - 90, usage.DEFAULT, "same", "test", 100, 50, 5)
        key = identity._request_key(event, NOW - 120, NOW)
        tag = timeline.ownertag(B, accounts[B]["_created"])
        uri = f"file:retained-owner-{id(self)}?mode=memory&cache=shared"
        current, other = [sqlite3.connect(uri, uri=True) for _ in range(2)]
        self.addCleanup(current.close)
        self.addCleanup(other.close)
        self.db.commit()
        self.db.backup(current)
        lookup = identity._stored_owners
        warnings = []

        def competing_write(*args, **kwargs):
            rows = list(lookup(*args, **kwargs))
            if not current.in_transaction:
                other.execute("INSERT INTO codex_owners VALUES(?,?,?)", (key, event.at, tag))
                other.commit()
            return iter(rows)

        with patch.object(identity, "_stored_owners", side_effect=competing_write):
            owners = timeline.retain(current, index, [event], accounts, NOW, warnings, {})
        self.assertEqual(owners, [(None, "本机已核实记录与当前证据冲突")])
        self.assertEqual(current.execute("SELECT owner FROM codex_owners").fetchone(), (b"",))
        self.assertEqual(warnings, [])

    def test_identify_reads_only_the_matched_record_and_still_rejects_ambiguous_addresses(self):
        db, local = self.db, self.local
        for n in range(200):
            local.register(db, "codex", aid=f"{n:016x}", label="test", plan="plus",
                           email=f"account-{n}@example.invalid", created=NOW - 100, imported=True, until=NOW + n)
        email = "account-199@example.invalid"
        target = local.records(db, "codex")[-1]
        local.register(db, "antigravity", aid="c"*16, label="test", plan="pro", email=email)
        local.set_value(db, "reserved:" + target["id"], 1)
        with patch.object(local, "records", side_effect=AssertionError("unexpected full account scan")):
            self.assertIsNone(local.identify(db, "codex", email, "plus", expected=A))
            self.assertEqual(local.setting(db, "reserved:" + target["id"]), 1)
            self.assertEqual(local.identify(db, "codex", email.upper(), "plus", expected=target["id"]),
                             dict(target, existing=True))
            self.assertEqual(local.setting(db, "reserved:" + target["id"]), 0)
            local.register(db, "codex", aid="d"*16, label="other", plan="plus", email=email)
            self.assertIsNone(local.identify(db, "codex", email, "plus", expected=target["id"]))
            new_email = "new@example.invalid"
            joined = local.identify(db, "codex", new_email, None)
            self.assertFalse(joined["existing"])
            upgraded = local.identify(db, "codex", new_email, "plus", expected=joined["id"])
            self.assertEqual(upgraded, dict(joined, existing=True, plan="Plus"))


if __name__ == "__main__":
    unittest.main()
