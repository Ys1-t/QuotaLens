"""Synthetic desktop origins and exact call tuples, with no filesystem discovery."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "windows"))

import account_antigravity as ag
import account_usage as accounts
import quota_cockpit_agy as owners
import quota_cockpit_cache as cache
import quota_cockpit_usage as usage
import quota_local_agy as local

HOME = Path("D:/Synthetic User")
ROOT_DIR = HOME / ".cockpit_tools"
DEFAULT = str(HOME / ".gemini/antigravity")
INSTANCES = HOME / "AppData/Local/CockpitTools-Antigravity"
ONE = str(INSTANCES / "12345678-abcd-1234-1234-a123456789ab" / ".gemini/antigravity")
TWO = str(INSTANCES / "12345678-abcd-1234-1234-b123456789ab" / ".gemini/antigravity")
AT = 1_800_000_000
MODEL = "gemini-2.5-pro"
NATIVE = (AT, MODEL, 1000, 150, 120, None)


class CodexMerge(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.first = accounts.Event(AT, "__default__", "test-session-a", "mock", 40, 8, 9)

    def seed(self, *events):
        with patch.object(accounts, "tokei_events", return_value=([], [], False)):
            saved = usage.codex_requests(self.db, object(), events, AT - 60, AT + 60)
        self.assertEqual(saved["requests"], len(events))

    def replay(self, native, *events):
        rejected = set()
        with patch.object(accounts, "tokei_events", return_value=(native, [], False)):
            stats = usage.codex_requests(self.db, object(), events, AT - 60, AT + 60, rejected=rejected)
        return stats, rejected

    def merge(self, native):
        return usage.merge_codex(self.db, native, AT - 60, AT + 60)

    def key(self, e):
        return usage.identity._request_key(e, AT - 60, AT + 60)

    def assert_pair(self, first, second, total):
        self.seed(first, second)
        before = self.db.total_changes
        for native, missing in (([], [first, second]), ([second], [first]),
                                ([first], [second]), ([first, second], []), ([], [first, second])):
            merged, count = self.merge(native)
            self.assertEqual((len(merged), count), (2, len(missing)))
            self.assertEqual(sum(e.inp + e.out for e in merged), total)
            self.assertEqual({e.recovered_key for e in merged if e.recovered_key},
                             {self.key(e) for e in missing})
            self.assertEqual(self.merge(merged), (merged, 0))
            self.assertTrue(all(e.recovered_key is None for e in native))
        self.assertEqual(self.db.total_changes, before)

    def test_distinct_sessions_with_identical_counts_survive_partial_native_return(self):
        self.assert_pair(self.first, replace(self.first, session="test-session-b"), 98)

    def test_exact_return_reserves_the_later_row_before_rounding_match(self):
        self.assert_pair(self.first, replace(self.first, session="test-session-b", at=AT + 1), 98)

    def test_distinct_same_session_calls_in_one_second_survive_partial_return(self):
        self.assert_pair(self.first, replace(self.first, inp=97), 155)

    def test_native_first_exact_overlap_preview_repeat_and_read_agree(self):
        a = self.first
        for b in (replace(a, session="test-session-b"), replace(a, inp=97),
                  replace(a, at=AT+1), replace(a, at=AT-1)):
            with self.subTest(event=b):
                self.db.execute("BEGIN")
                preview = self.replay([a], b, a)
                self.db.rollback()
                self.assertFalse(usage.available(self.db))
                self.assertEqual(preview, (dict(requests=1, existing=1, conflicts=0), set()))
                self.db.execute("BEGIN")
                self.assertEqual(self.replay([a], a, b), preview)
                before = self.db.total_changes
                for native in ([a], [b], [], [b, a]):
                    self.assertEqual(self.replay(native, b, a), (dict(requests=0, existing=2, conflicts=0), set()))
                    rows, extra = self.merge(native)
                    self.assertEqual((len(rows), extra), (2, 2-len(native)))
                    self.assertEqual(sum(e.inp+e.out for e in rows), a.inp+a.out+b.inp+b.out)
                    self.assertEqual({e.recovered_key for e in rows if e.recovered_key},
                                     {self.key(e) for e in (a, b) if e not in native})
                    self.assertTrue(all(e.recovered_key is None for e in native))
                self.assertEqual(self.db.total_changes, before)
                self.assertNotIn(a.session, str(list(self.db.iterdump())))
                self.db.rollback()

    def test_disjoint_rotation_is_not_evidence_of_a_second_call(self):
        a = self.first
        b = replace(a, inp=80)
        self.assertEqual(self.replay([a], a), (dict(requests=0, existing=1, conflicts=0), set()))
        # A disappeared from the source: B alone could just be corrected counts.
        self.assertEqual(self.replay([a], b), (dict(requests=0, existing=0, conflicts=1), {0}))
        self.assertFalse(usage.available(self.db))
        self.seed(a)
        self.assertEqual(self.replay([], b), (dict(requests=0, existing=0, conflicts=1), {0}))
        # The later complete batch does prove that the two calls coexisted.
        self.assertEqual(self.replay([a], a, b), (dict(requests=1, existing=1, conflicts=0), set()))
        self.assertEqual(self.merge([a])[1], 1)

    def test_invalid_or_duplicate_rows_do_not_release_near_collisions(self):
        a, b = self.first, replace(self.first, session="test-session-b")
        malformed = replace(a, model="not?valid")
        self.assertEqual(self.replay([malformed], malformed, b)[1], {0, 1})
        self.assertEqual(self.replay([a], a, a, b)[0]["requests"], 0)
        self.assertEqual(self.replay([a, a], a, b)[1], {0, 1})
        self.assertFalse(usage.available(self.db))

    def test_codex_only_the_exact_companion_of_a_missing_call_is_kept(self):
        a, b, c = self.first, replace(self.first, inp=71), replace(self.first, at=AT+3)
        self.assertEqual(self.replay([a, c], a, b, c), (dict(requests=1, existing=2, conflicts=0), set()))
        self.assertEqual({e.recovered_key for e in self.merge([])[0]}, {self.key(a), self.key(b)})
        rows, count = self.merge([a, a, c])
        self.assertEqual((len(rows), count), (3, 0))

    def test_one_model_or_route_correction_never_cancels_two_fallbacks(self):
        other = replace(self.first, session="test-session-b")
        self.seed(self.first, other)
        for native in (replace(other, model="new"), replace(other, routed=True),
                       replace(other, model="group/route"), replace(other, at=AT-1),
                       replace(other, inp=90)):
            merged, count = self.merge([native])
            self.assertEqual((len(merged), count), (2, 1))
            self.assertEqual([row.recovered_key for row in merged if row.recovered_key],
                             [self.key(self.first)])
            self.assertIsNone(native.recovered_key)
        corrected = [replace(self.first, model="renamed"), replace(other, inp=85)]
        self.assertEqual(self.merge(corrected), (corrected, 0))

    def test_fork_and_rounding_still_deduplicate_without_transferring_ownership(self):
        self.seed(self.first)
        for offset in (-1, 0, 1):
            fork = replace(self.first, session="other-session", model="other", at=AT + offset)
            native = [fork]
            merged, count = self.merge(native)
            self.assertIs(merged, native)
            self.assertEqual(count, 0)
            self.assertIsNone(fork.recovered_key)
        for event in (replace(self.first, at=AT + 2), replace(self.first, instance="other")):
            self.assertEqual(self.merge([event])[1], 1)

    def test_full_run_of_rounded_forks_does_not_leave_an_extra_charge(self):
        self.seed(self.first, replace(self.first, session="second", at=AT+1))
        for shift in (-1, 1):
            forks = [replace(self.first, session="new-a", at=AT+shift),
                     replace(self.first, session="new-b", at=AT+shift+1)]
            self.assertEqual(self.merge(forks), (forks, 0))
            self.assertEqual(self.merge(forks[:1])[1], 1)

    def test_invalid_stored_rows_do_not_consume_a_valid_native_match(self):
        events = [replace(self.first, session=f"synthetic-{i}") for i in range(6)]
        self.seed(*events)
        for event, (column, value) in zip(events, [
                ("origin", b"x"), ("cached", 41), ("thoughts", 1), ("model", "group/a"), ("out", -1)]):
            self.db.execute(f"UPDATE cockpit_requests SET {column}=? WHERE fingerprint=?",
                            (value, self.key(event)))
        merged, count = self.merge([])
        self.assertEqual((count, len(merged), merged[0].recovered_key), (1, 1, self.key(events[-1])))
        self.assertEqual(self.merge([events[-1]]), ([events[-1]], 0))


def digest(path):
    return "digest:" + ag._source_id(path)


def candidate(path, key=1, at=AT, inp=1400, out=100, cached=250, model=MODEL):
    return f"cockpit:{key:032x}", [at, model, inp, out-20, cached, 20], ag._path_key(path)


def ledger(path, *known):
    records, sources = {"main": NATIVE}, {"main": path}
    for i, other in enumerate(known):
        key = f"earlier-{i}"
        records[key] = (AT-120-i, *NATIVE[1:])
        sources[key] = other
    return records, sources, {}


class DesktopMerge(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))

    def replay(self, native, *events):
        with patch.object(owners, "_events", return_value=native), \
                patch.object(cache, "read_events", return_value=list(events)):
            return usage.agy_requests(self.db, HOME, ROOT_DIR, AT-1000, AT+20)

    def merge(self, native):
        return usage.merge_agy(self.db, native, AT-1000, AT+20, ({}, {}))

    def test_same_desktop_same_second_native_at_import_or_late_keeps_exact_sibling(self):
        a = candidate(DEFAULT, inp=1000, out=120, cached=150)
        b = candidate(DEFAULT, 2)
        other = (AT, MODEL, 1400, 250, 100, None)
        for have in (False, True):
            with self.subTest(native_first=have):
                self.db.execute("BEGIN")
                preview, _ = self.replay(ledger(DEFAULT) if have else ({}, {}, {}), b, a)
                self.db.rollback()
                self.assertFalse(usage.available(self.db))
                self.db.execute("BEGIN")
                applied, data = self.replay(ledger(DEFAULT) if have else ({}, {}, {}), a, b)
                self.assertEqual(applied, dict(requests=2-int(have), existing=int(have), conflicts=0))
                self.assertEqual(applied, preview)
                self.assertCountEqual(data[0].values(), [NATIVE, other])
                before = self.db.total_changes
                for calls in ([], [NATIVE], [other], [NATIVE, other]):
                    records = {str(i): row for i, row in enumerate(calls)}
                    native = records, dict.fromkeys(records, DEFAULT), {}
                    repeat, merged = self.replay(native, b, a)
                    self.assertEqual(repeat, dict(requests=0, existing=2, conflicts=0))
                    self.assertEqual(self.merge(merged), 0)
                    self.assertCountEqual(merged[0].values(), [NATIVE, other])
                    self.assertEqual(sum(r[2]+r[4] for r in merged[0].values()), 2620)
                    self.assertEqual(sum(k.startswith("cockpit:") for k in merged[0]), 2-len(calls))
                self.assertEqual(self.db.total_changes, before)
                self.assertNotIn("synthetic", str(list(self.db.iterdump())).lower())
                self.db.rollback()

    def test_exact_overlap_does_not_clear_an_ambiguous_desktop_or_mirror(self):
        a = candidate(DEFAULT, inp=1000, out=120, cached=150)
        b = candidate(DEFAULT, 2)
        duplicate = candidate(DEFAULT, 3, inp=1000, out=120, cached=150)
        mirror = candidate(ONE, 4, inp=1000, out=120, cached=170)
        self.assertEqual(self.replay(ledger(DEFAULT), a, b, duplicate)[0]["requests"], 0)
        self.assertEqual(self.replay(ledger(DEFAULT), a, candidate(ONE, 5))[0]["requests"], 0)
        self.assertEqual(self.replay(ledger(DEFAULT, ONE), a, mirror)[0]["requests"], 0)
        for path in (None, DEFAULT):
            data = ledger(DEFAULT)
            data[0]["unresolved"] = NATIVE
            data[1]["unresolved"] = path
            self.assertEqual(self.replay(data, a, b)[0]["requests"], 0)
        self.assertFalse(usage.available(self.db))

    def test_disjoint_rotation_cannot_use_an_unrecorded_companion(self):
        a = candidate(DEFAULT, inp=1000, out=120, cached=150)
        b = candidate(DEFAULT, 2)
        for row in (a, b):
            stats, _ = self.replay(ledger(DEFAULT), row)
            self.assertEqual(stats, dict(requests=0, existing=1, conflicts=0))
        self.assertFalse(usage.available(self.db))
        stats, merged = self.replay(ledger(DEFAULT), b, a)
        self.assertEqual((stats["requests"], len(merged[0])), (1, 2))
        stats, merged = self.replay(ledger(DEFAULT), b)
        self.assertEqual((stats["requests"], len(merged[0])), (0, 2))

    def test_nearby_same_count_messages_keep_only_the_overlapping_companion(self):
        a, b, c = [candidate(DEFAULT, i+1, at=AT+shift, inp=1000, out=120, cached=150)
                   for i, shift in enumerate((0, 1, 3))]
        data = ledger(DEFAULT)
        data[0]["separate"] = (AT+3, *NATIVE[1:])
        data[1]["separate"] = DEFAULT
        stats, merged = self.replay(data, b, a, c)
        self.assertEqual(stats, dict(requests=1, existing=2, conflicts=0))
        self.assertEqual(sorted(r[0] for r in merged[0].values()), [AT, AT+1, AT+3])
        offline = {}, {}, {}
        self.assertEqual(self.merge(offline), 2)
        self.assertEqual(sorted(r[0] for r in offline[0].values()), [AT, AT+1])
        offline[0]["late"] = (AT+1, *NATIVE[1:])
        offline[1]["late"] = DEFAULT
        self.assertEqual(self.merge(offline), 0)
        self.assertEqual(sorted(r[0] for r in offline[0].values()), [AT, AT+1])
        self.assertIn("late", offline[0])

    def test_known_distinct_desktops_import_and_recheck_without_directory_reads(self):
        stats, data = self.replay(ledger(DEFAULT, ONE), candidate(ONE))
        self.assertEqual(stats, dict(requests=1, existing=0, conflicts=0))
        key, = [k for k in data[0] if k.startswith("cockpit:")]
        self.assertEqual(data[1][key], digest(ONE))
        self.assertEqual(data[0][key], (AT, MODEL, 1400, 250, 100, None))
        self.assertEqual(self.merge(data), 0)
        next_read = ledger(DEFAULT, ONE)
        self.assertEqual(self.merge(next_read), 1)
        self.assertEqual(next_read, data)
        stats, again = self.replay(ledger(DEFAULT, ONE), candidate(ONE))
        self.assertEqual(stats, dict(requests=0, existing=1, conflicts=0))
        self.assertEqual(again, data)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cockpit_requests").fetchone(), (1,))
        self.assertNotIn("synthetic", str(list(self.db.iterdump())).lower())
        self.assertEqual(self.merge(ledger(DEFAULT)), 0)  # Lost the independent instance witness.

    def test_uuid_path_proves_its_own_default_and_normalizes_windows_prefix(self):
        native = ledger("//?/"+ONE.upper())
        stats, data = self.replay(native, candidate(DEFAULT))
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(len(data[0]), 2)
        self.assertEqual(self.merge(ledger(ONE)), 1)
        self.assertEqual(self.merge(ledger(DEFAULT)), 0)

    def test_unknown_ambiguous_and_aliases_never_prove_separate_origins(self):
        short = ONE.replace("Synthetic User", "SYNTHE~1")
        for value in (None, "", str(HOME / ".gemini/antigravity-cli"), DEFAULT,
                      ONE.replace("Synthetic User", "Different User"), short, digest(ONE),
                      ONE.replace("12345678-abcd", "not-an-id"), "digest:"+"c"*64):
            with self.subTest(kind=str(value)):
                stats, _ = self.replay(ledger(value), candidate(DEFAULT))
                self.assertEqual(stats["requests"], 0)
        self.assertFalse(usage.available(self.db))
        # Even with two paths known, an unresolved native at the same second
        # can still be a copy of the candidate.
        native = ledger(ONE, TWO)
        native[0]["ambiguous"] = NATIVE
        native[1]["ambiguous"] = None
        self.assertEqual(self.replay(native, candidate(TWO))[0]["requests"], 0)
        self.assertFalse(usage.available(self.db))

    def test_digest_is_accepted_only_with_corresponding_native_origin_witness(self):
        stats, data = self.replay(ledger(digest(ONE), ONE, TWO), candidate(TWO))
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(len(data[0]), 4)
        self.assertEqual(self.merge(ledger(digest(ONE), TWO)), 0)
        self.assertEqual(self.merge(ledger(digest(TWO), ONE, TWO)), 0)
        self.assertEqual(self.merge(ledger(digest(ONE), ONE, TWO)), 1)

    def test_multiple_same_second_native_roots_block_each_present_origin(self):
        native = ledger(DEFAULT, TWO)
        native[0]["other"] = (AT, MODEL, 700, 100, 80, None)
        native[1]["other"] = ONE
        stats, data = self.replay(native, candidate(DEFAULT, 1), candidate(ONE, 2), candidate(TWO, 3))
        self.assertEqual(stats, dict(requests=1, existing=2, conflicts=0))
        self.assertEqual([v for k, v in data[1].items() if k.startswith("cockpit:")], [digest(TWO)])

    def test_mirror_or_rounding_remains_suppressed_across_different_desktops(self):
        rows = [candidate(DEFAULT, i+1, AT+offset, inp=1000, out=120, cached=50,
                          model="gemini-3.1-pro") for i, offset in enumerate((-1, 0, 1, 2))]
        stats, data = self.replay(ledger(ONE), *rows)
        self.assertEqual(stats, dict(requests=1, existing=3, conflicts=0))
        self.assertEqual([v[0] for k, v in data[0].items() if k.startswith("cockpit:")], [AT+2])
        late = ledger(ONE)
        late[0]["main"] = (AT+1, *NATIVE[1:])
        self.assertEqual(self.merge(late), 0)

    def test_late_native_suppresses_only_the_matching_fallback_in_memory(self):
        _, data = self.replay(({}, {}, {}), candidate(DEFAULT))
        self.assertEqual(self.merge(data), 0)
        data[0]["new"] = NATIVE
        data[1]["new"] = DEFAULT
        self.assertEqual(self.merge(data), 0)
        self.assertEqual(data, ({"new": NATIVE}, {"new": DEFAULT}, {}))
        self.assertEqual(self.merge(data), 0)
        self.assertEqual(self.merge(({}, {}, {})), 1)  # Original offline fallback is untouched.

    def test_reappearing_native_digest_requires_exact_unambiguous_owner(self):
        local.initialize(self.db)
        _, data = self.replay(({}, {}, {}), candidate(ONE))
        key, = data[0]
        aid = "a"*16
        owner = ag._digest("antigravity:event:" + key)
        self.db.execute("INSERT INTO agy_ownership VALUES(?,?,?,?)", (owner, AT, aid, ""))
        records = {"native": data[0][key]}
        for path, expected in ((digest(ONE), {"native": aid}), (digest(TWO), {}), (None, {})):
            resolved = {}
            usage.returning_agy_owners(self.db, records, {"native": path}, resolved, {})
            self.assertEqual(resolved, expected)
        live = {"native": "b"*16}
        usage.returning_agy_owners(self.db, records, {"native": digest(ONE)}, live, {})
        self.assertEqual(live, {"native": "b"*16})
        resolved = {}
        records["duplicate"] = records["native"]
        usage.returning_agy_owners(self.db, records, dict.fromkeys(records, digest(ONE)), resolved, {})
        self.assertFalse(resolved)


if __name__ == "__main__":
    unittest.main()
