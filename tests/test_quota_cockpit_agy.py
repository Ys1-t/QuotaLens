"""Only synthetic ledger metadata and an in-memory QuotaLens database."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "windows"))

import account_antigravity as ag
import quota_cockpit_agy as recovery
import quota_cockpit_usage as usage
import quota_local as local
import quota_local_agy as agy

NOW = 1_800_000_000
UID = "raw-synthetic-account"
A, B = "a" * 16, "b" * 16
EMPTY = {"added": 0, "conflicts": 0}


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def span(start, end, uid=UID):
    return {"from": (NOW+start)*1000, "to": (NOW+end)*1000, "account_id": uid}


def digest(key):
    return ag._digest("antigravity:event:" + key)


class Replay(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.root = self.home / ".cockpit_tools"
        self.desktop = self.home / ".gemini" / "antigravity"
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        for sql in (*local._SCHEMA, local._AG_PROFILES):
            self.db.execute(sql)
        agy.initialize(self.db)
        for aid in (A, B):
            local.register(self.db, "antigravity", aid=aid, label="abc***@example.invalid", plan="Pro")
        local.set_value(self.db, "initialized", NOW-3600)
        self.db.commit()

    def intervals(self, *spans):
        write(self.root / "account_usage_attribution.json", {"antigravity:"+str(self.desktop): spans})

    def joined(self, *offsets, source=None):
        events = {str(offset): (NOW+offset, "demo", 1000, 200, 100, None) for offset in offsets}
        return events, dict.fromkeys(events, ag._path_key(str(source or self.desktop))), {}

    def replay(self, *, ids=None, since=0, **options):
        return recovery.backfill(self.db, self.home, self.root, {UID: A} if ids is None else ids,
                                 since, NOW, **options)

    def rows(self, table="agy_ownership"):
        return list(self.db.execute("SELECT * FROM " + table))

    def ledger(self, root, events, source=None, metadata=None):
        write(root / ag.LEDGER, {"version": 2, "events": {
            key: [NOW+offset, "demo", 1000, 100, 200, 0] for key, offset in events.items()}})
        directory = root / "cache" / "scan_cache.d"
        name = "gemini.1234567890abcdef.json"
        write(directory / "manifest.json", {"shards": {"gemini": [name]}})
        write(directory / name, {str((source or self.desktop) / "conversations" / "synthetic.db"): {
            "rank": 3, "sid": "synthetic", "events": metadata or [{"response_key": k} for k in events]}})

    def test_two_ledgers_and_aliases_record_one_request_in_caller_transaction(self):
        old = ag._digest("synthetic:step")[:32]
        self.intervals(span(-200, -100))
        self.ledger(self.home / ".tokei", {old: -120})
        self.ledger(self.home / ".tokei-accounts", {"new": -120},
                    metadata=[{"id": "step", "response_key": "new"}])
        with patch.object(ag, "_prices", side_effect=AssertionError):
            self.assertEqual(self.replay(), dict(added=1, conflicts=0))
        self.assertTrue(self.db.in_transaction)
        self.assertCountEqual(self.rows(), [(digest("new"), NOW-120, A, ""),
                                             (digest(old), NOW-120, A, digest("new"))])
        self.assertEqual(self.replay(), EMPTY)
        self.db.rollback()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.replay()["added"], 1)
        self.db.commit()
        self.intervals()  # Evidence rolled off, but the ordinary report retains ownership.
        accounts, born, _, _, bindings = agy.load(self.db, self.home, NOW)
        ledgers = ag._ledgers([self.home / ".tokei", self.home / ".tokei-accounts"], 0, NOW, [], ({}, {}))
        usage = ag._usage(ledgers, bindings, 0, NOW, [], Counter(), None, accounts, born, self.db)
        self.assertEqual(len(usage[A]), 1)

    def test_requires_complete_whole_second_and_bounded_end(self):
        row = span(-150, -130)
        row["from"] += 1
        row["to"] += 999
        self.intervals(row, span(-100, -90), span(-80, -80), span(-70, 1),
                       {"account_id": UID, "from": (NOW-60)*1000})
        data = self.joined(-151, -150, -149, -131, -130, -100, -90, -80, -65, -35, 0)
        self.assertEqual(self.replay(ledgers=data), dict(added=3, conflicts=2))
        self.assertEqual(sorted(at-NOW for _, at, *_ in self.rows()), [-149, -131, -100])

    def test_only_observed_desktop_roots_on_both_paths(self):
        self.root = self.home / ".antigravity_cockpit"
        named = self.home / "AppData/Local/CockpitTools-Antigravity"
        isolated = named / "12345678-90ab-cdef-1234-0123456789ab" / ".gemini/antigravity"
        candidates = [self.desktop, isolated, self.home / ".gemini/antigravity-ide",
                      self.home / ".gemini/antigravity-cli",
                      self.root / "antigravity_cli_profiles" / ag._digest(UID) / ".gemini/antigravity-cli",
                      self.home / "custom/.gemini/antigravity", named / "bad/.gemini/antigravity"]
        data = self.joined(*range(-150, -150+len(candidates)))
        spans = {}
        for key, path in zip(data[0], candidates):
            data[1][key] = ag._path_key(str(path))
            spans["antigravity://?/" + str(path).upper()] = [span(-180, -100)]
        write(self.root / "account_usage_attribution.json", spans)
        self.assertEqual(self.replay(ledgers=data), dict(added=2, conflicts=0))
        self.assertEqual(sorted(at-NOW for _, at, *_ in self.rows()), [-150, -149])

    def test_switch_or_other_platform_or_missing_source_never_sufficient(self):
        data = self.joined(-140)
        self.assertEqual(self.replay(ledgers=data), EMPTY)
        write(self.root / "antigravity_switch_history.json", [span(-200, -100)])
        write(self.root / "account_usage_attribution.json", {"codex:"+str(self.desktop): [span(-200, -100)]})
        self.assertEqual(self.replay(ledgers=data), EMPTY)
        self.intervals(span(-200, -100))
        self.assertEqual(self.replay(), EMPTY)
        self.ledger(self.home / ".tokei", {"same": -140}, self.home / ".gemini/antigravity-cli")
        self.ledger(self.home / ".tokei-accounts", {"same": -140})
        self.assertEqual(self.replay(), EMPTY)
        self.assertEqual(self.rows(), [])

    def test_prejoined_ledgers_and_creation_filter_without_another_scan(self):
        self.intervals(span(-5000, -10))
        data = self.joined(-4000, -2000, -1500, -1200, -900)
        with patch.object(recovery, "_events", side_effect=AssertionError), \
                patch.object(recovery.files, "_uri", side_effect=AssertionError):
            self.assertEqual(self.replay(ledgers=data, created={}), EMPTY)
            self.assertEqual(self.replay(ledgers=data, created={UID: NOW-1200}, since=NOW-1600)["added"], 2)
        self.assertEqual(sorted(at-NOW for _, at, *_ in self.rows()), [-1200, -900])
        self.assertEqual(self.replay(ledgers=data, since=NOW-1600)["added"], 1)
        self.assertEqual(self.replay(ledgers=data)["added"], 1)
        self.assertNotIn(NOW-4000, [at for _, at, *_ in self.rows()])

    def test_only_digests_of_legitimate_observed_roots_match_existing_samples(self):
        self.intervals(span(-200, -50))
        source = ag._source_id(str(self.desktop))
        self.db.execute("INSERT INTO agy_bindings VALUES(?,?,?,?)", (source, NOW-165, NOW-155, B))
        data = self.joined(-180, -160, -140, -120)
        data[1].update({"-180": "digest:"+source, "-160": "digest:"+source,
                        "-140": "digest:"+ag._source_id(str(self.desktop)+"-cli"), "-120": "digest:"+"f"*64})
        self.assertEqual(self.replay(ledgers=data), dict(added=1, conflicts=1))
        self.assertEqual(self.rows(), [(digest("-180"), NOW-180, A, "")])

    def test_retention_and_singleton_alias_conflict(self):
        local.set_value(self.db, "initialized", NOW-2*ag.RETENTION)
        self.intervals(span(-2*ag.RETENTION, -1))
        data = self.joined(-ag.RETENTION-1, -ag.RETENTION, -100, -90)
        data[2]["-100"] = ["alias"]
        self.db.executemany("INSERT INTO agy_ownership VALUES(?,?,?,?)",
                            [(digest("alias"), NOW-100, "", ""), (digest("-90"), NOW-110, B, "")])
        initial = self.rows()
        self.assertEqual(self.replay(ledgers=data), dict(added=1, conflicts=2))
        self.assertCountEqual(self.rows(), initial + [(digest(str(-ag.RETENTION)), NOW-ag.RETENTION, A, "")])

    def test_existing_bindings_pending_sample_conflict_and_owner_never_changed(self):
        self.intervals(span(-350, -2))
        source = ag._source_id(str(self.desktop))
        for start, stop, aid in ((-315, -300, B), (-300, -270, ""), (-270, -250, A)):
            self.db.execute("INSERT INTO agy_bindings VALUES(?,?,?,?)", (source, NOW+start, NOW+stop, aid))
        agy._record(self.db, self.home, "antigravity", NOW-100, B)
        self.db.execute("INSERT INTO agy_ownership VALUES(?,?,?,?)", (digest("-230"), NOW-230, B, ""))
        self.db.execute("INSERT INTO agy_refs VALUES(?,?,?)", (A, "f"*64, NOW-5))
        tables = ("agy_live", "agy_refs", "agy_bindings", "local_accounts", "local_readings", "local_settings")
        before = {table: self.rows(table) for table in tables}
        data = self.joined(-310, -295, -265, -230, -120, -50)
        self.assertEqual(self.replay(ledgers=data), dict(added=1, conflicts=4))
        self.assertEqual(before, {table: self.rows(table) for table in tables})
        self.assertCountEqual(self.rows(), [(digest("-230"), NOW-230, B, ""), (digest("-120"), NOW-120, A, "")])

    def test_conflicting_claims_and_ineligible_identities(self):
        self.intervals(span(-180, -100), span(-180, -130), span(-160, -120, "unknown"))
        data = self.joined(-170, -140)
        self.assertEqual(self.replay(ids={UID: A, "alias": A}, ledgers=data), EMPTY)
        self.assertEqual(self.replay(ids={UID: "c"*16}, ledgers=data), EMPTY)
        local.set_value(self.db, "reserved:"+A, 1)
        self.assertEqual(self.replay(ledgers=data), EMPTY)
        local.set_value(self.db, "reserved:"+A, 0)
        self.assertEqual(self.replay(ledgers=data), dict(added=1, conflicts=1))
        self.assertEqual(self.rows(), [(digest("-170"), NOW-170, A, "")])

    def test_generation_mismatch_ambiguous_summary_and_empty_table(self):
        self.intervals(span(-180, -100))
        data = self.joined(-140)
        self.db.execute("UPDATE local_accounts SET created=? WHERE id=?", (NOW-180, A))
        self.assertEqual(self.replay(ledgers=data, created={UID: NOW-200}), EMPTY)
        with closing(sqlite3.connect(self.root / "antigravity_accounts.sqlite")) as db:
            db.execute("CREATE TABLE summaries(account_id,source,created_at)")
            self.assertEqual(self.replay(ledgers=data), EMPTY)
            db.executemany("INSERT INTO summaries VALUES(?,0,?)", [(UID, NOW-180), (UID, NOW-200)])
            db.commit()
            self.assertEqual(self.replay(ledgers=data), EMPTY)
            db.execute("DELETE FROM summaries WHERE created_at=?", (NOW-200,))
            db.commit()
            self.assertEqual(self.replay(ledgers=data)["added"], 1)

    def test_reasons_do_not_trigger_another_ledger_read(self):
        details = {}

        def check(reason, **options):
            with patch.object(recovery, "_events", side_effect=AssertionError):
                self.assertEqual(self.replay(details=details, **options)["added"], 0)
            self.assertEqual(details, {"byAccount": {}, "reason": reason})

        check("no_accounts", ids={})
        check("no_evidence")
        self.intervals(span(-100, -100), {"account_id": UID, "from": (NOW-50)*1000})
        check("no_evidence")
        self.intervals({"account_id": UID, "from": (NOW-50)*1000+10, "to": (NOW-50)*1000+500})
        check("no_evidence")
        self.intervals(span(-200, -100))
        check("no_accounts", ids={UID: "c"*16})
        check("no_requests", ledgers=self.joined())
        check("no_requests", ledgers=self.joined(-4000, 1))
        check("no_match", ledgers=self.joined(-220))
        check("no_match", ledgers=self.joined(-150, source=self.home / ".gemini/antigravity-cli"))
        check("no_match", ledgers=self.joined(-150), created={UID: NOW-120})
        conflict = self.joined(-120)
        conflict[1]["-120"] = None
        check("conflict", ledgers=conflict)
        self.intervals(span(-200, -100), span(-140, -80, "unmatched"))
        check("conflict", ledgers=self.joined(-120))
        self.assertEqual(self.rows(), [])

    def test_details_count_only_inserted_requests_not_aliases_or_replays(self):
        details = {"old": "must disappear"}
        self.intervals(span(-350, -200), span(-200, -110, "other"), span(-110, -40))
        data = self.joined(-75, -315, -250, -150, -170, -90)
        data[0]["-75"] = (NOW-75, "test", 37, 32, 13, None)
        data[0]["-250"] = (NOW-250, "test", 20, 20, 0, 0.001)
        data[0]["-150"] = (NOW-150, "test", 0, 0, 6, None)
        data[2]["-75"] = ["former", "former"]
        self.db.execute("INSERT INTO agy_ownership VALUES(?,?,?,?)", (digest("-315"), NOW-315, A, ""))
        source = ag._source_id(str(self.desktop))
        self.db.execute("INSERT INTO agy_bindings VALUES(?,?,?,?)", (source, NOW-190, NOW-160, B))
        opts = dict(ids={UID: A, "other": B}, ledgers=data, details=details)
        self.assertEqual(self.replay(**opts), {"added": 4, "conflicts": 0})
        self.assertEqual(details, {"reason": None, "byAccount": {
            A: {"owners": 3, "first": NOW-250, "last": NOW-75, "tokens": 1170},
            B: {"owners": 1, "first": NOW-150, "last": NOW-150, "tokens": 6}}})
        self.assertEqual(self.replay(**opts), EMPTY)
        self.assertEqual(details, {"byAccount": {}, "reason": "already_covered"})
        self.assertEqual(len(self.rows()), 6)

    def test_different_instances_same_second_equal_counts_and_duplicate_digest(self):
        details = {}
        isolated = (self.home / "AppData/Local/CockpitTools-Antigravity" /
                    "12345678-90ab-cdef-1234-0123456789ab" / ".gemini/antigravity")
        write(self.root / "account_usage_attribution.json", {
            "antigravity:"+str(self.desktop): [span(-180, -100)],
            "antigravity:"+str(isolated): [span(-180, -100, "other")]})
        event = self.joined(-140)[0]["-140"]
        paths = {"original": ag._path_key(str(self.desktop)),
                 "cockpit:duplicate": "digest:"+ag._source_id(str(self.desktop)),
                 "cockpit:other": "digest:"+ag._source_id(str(isolated))}
        ids = {UID: A, "other": B}
        data = dict.fromkeys(paths, event), paths, {}
        self.assertEqual(self.replay(ids=ids, ledgers=data, details=details), dict(added=2, conflicts=0))
        self.assertCountEqual(self.rows(), [(digest("original"), NOW-140, A, ""),
                                             (digest("cockpit:other"), NOW-140, B, "")])
        self.assertEqual(details["byAccount"], {
            aid: dict(owners=1, first=NOW-140, last=NOW-140, tokens=1100) for aid in (A, B)})
        self.assertEqual(self.replay(ids=ids, ledgers=data, details=details), EMPTY)
        self.assertEqual(details, {"reason": "already_covered", "byAccount": {}})

    def test_late_native_does_not_recount_exact_cockpit_owner_after_digest_only_replay(self):
        self.intervals(span(-200, -100))
        details = {}
        origin = ag._source_id(str(self.desktop))
        key = b"x"*32
        usage._store(self.db, [("antigravity", key, bytes.fromhex(origin), NOW-140, "demo", 1000, 200, 80, 20)])
        early = ({}, {}, {})
        self.assertEqual(usage.merge_agy(self.db, early, NOW-500, NOW, ({}, {})), 1)
        self.assertEqual(self.replay(ledgers=early, details=details)["added"], 1)
        self.assertEqual(details["byAccount"][A]["tokens"], 1100)  # 1000 + (80 + 20), including 200 cached.
        initial = self.rows()
        self.assertEqual(initial, [(digest("cockpit:"+key.hex()), NOW-140, A, "")])
        late = self.joined(-140)
        self.assertEqual(usage.merge_agy(self.db, late, NOW-500, NOW, ({}, {})), 0)
        for source in (ag._path_key(str(self.desktop)), "digest:"+origin):
            late[1]["-140"] = source
            self.assertEqual(self.replay(ledgers=late, details=details), EMPTY)
            self.assertEqual(details, {"byAccount": {}, "reason": "already_covered"})
        self.intervals(span(-200, -100, "other"))
        self.assertEqual(self.replay(ids={"other": B}, ledgers=late, details=details), dict(added=0, conflicts=1))
        self.assertEqual(details, {"byAccount": {}, "reason": "conflict"})
        self.assertEqual(self.rows(), initial)
        # A different model at that second has no verified duplicate.
        late[0]["-140"] = (NOW-140, "other-model", 1000, 200, 100, None)
        self.assertEqual(self.replay(ids={"other": B}, ledgers=late, details=details)["added"], 1)
        self.assertEqual(set(details["byAccount"]), {B})

    def test_claimed_alias_cannot_pick_an_owner_by_iteration_order(self):
        self.intervals(span(-200, -150), span(-150, -100, "other"))
        for offsets in ((-170, -140), (-140, -170)):
            data = self.joined(*offsets)
            data[2].update({"-170": ["same"], "-140": ["same"]})
            details = {}
            self.assertEqual(self.replay(ids={UID: A, "other": B}, ledgers=data, details=details),
                             dict(added=0, conflicts=2))
            self.assertEqual(details, {"byAccount": {}, "reason": "conflict"})
            self.assertEqual(self.rows(), [])

    def test_83_home_alias_preserves_binding_and_live_sample(self):
        self.home = self.home / "SYNTH~1"
        self.root = self.home / ".cockpit_tools"
        self.desktop = self.home / ".gemini/antigravity"
        expanded = self.home.with_name("synthetic-long-home")
        long_path = expanded / ".gemini/antigravity"
        write(self.root / "account_usage_attribution.json", {"antigravity:"+str(long_path): [span(-200, -40)]})
        source = ag._source_id(str(long_path))
        self.db.execute("INSERT INTO agy_bindings VALUES(?,?,?,?)", (source, NOW-160, NOW-140, B))
        agy._record(self.db, self.home, "antigravity", NOW-100, A)
        live = self.rows("agy_live")
        data = self.joined(-180, -150, -75)
        data[1]["-180"] = "digest:"+source
        data[1]["-75"] = ag._path_key(str(long_path))
        details = {}
        names = ag._path_key(str(self.home)), ag._path_key(str(expanded))
        with patch.object(recovery, "_home_names", return_value=names):
            self.assertEqual(self.replay(ledgers=data, details=details), dict(added=1, conflicts=1))
        self.assertEqual(details, {"byAccount": {
            A: dict(owners=1, first=NOW-180, last=NOW-180, tokens=1100)}, "reason": None})
        self.assertEqual(self.rows("agy_live"), live)

    def test_error_does_not_publish_staged_or_old_counts(self):
        self.intervals(span(-200, -100))
        details = {"byAccount": {A: dict(owners=9)}, "reason": "old"}
        self.db.execute("""CREATE TRIGGER refuse_insert BEFORE INSERT ON agy_ownership
            BEGIN SELECT RAISE(ABORT,'synthetic rejection'); END""")
        with self.assertRaisesRegex(recovery.BackfillError, "^invalid$"):
            self.replay(ledgers=self.joined(-170, -140), details=details)
        self.assertEqual(details, {})
        self.assertEqual(self.rows(), [])
        self.db.execute("DROP TRIGGER refuse_insert")
        self.db.execute("""CREATE TRIGGER ignore_insert BEFORE INSERT ON agy_ownership
            BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaisesRegex(recovery.BackfillError, "^invalid$"):
            self.replay(ledgers=self.joined(-170), details=details)
        self.assertEqual(details, {})
        self.assertEqual(self.rows(), [])
        self.db.execute("DROP TRIGGER ignore_insert")
        self.assertEqual(self.replay(ledgers=self.joined(-170), details=details)["added"], 1)
        evidence = self.root / "account_usage_attribution.json"
        evidence.write_text("malformed", encoding="utf-8")
        with self.assertRaisesRegex(recovery.BackfillError, "^invalid$"):
            self.replay(ledgers=self.joined(-140), details=details)
        self.assertEqual(details, {})

    def test_sanitized_errors_never_store_paths_or_change_owners(self):
        def expect(code):
            with self.assertRaises(recovery.BackfillError) as error:
                self.replay()
            self.assertEqual((error.exception.code, str(error.exception)), (code, code))
            self.assertEqual(self.rows(), [])

        self.root = self.home / "other"
        expect("unsafe")
        self.root = self.home / ".cockpit_tools"
        self.intervals(span(-250, -100))
        with patch.object(ag, "_TOKEN_LEDGER_LIMIT", 40):
            expect("limit")
        manifest = self.home / ".tokei/cache/scan_cache.d/manifest.json"
        write(manifest, {"shards": {"gemini": ["gemini.1234567890abcdef.json"]}})
        expect("busy")
        write(manifest, {"shards": {"gemini": ["../bad"]}})
        expect("unsafe")
        evidence = self.root / "account_usage_attribution.json"
        evidence.write_text('{"duplicate": [], "duplicate": []}', encoding="utf-8")
        expect("invalid")
        (self.home / "linked").hardlink_to(evidence)
        expect("unsafe")


if __name__ == "__main__":
    unittest.main()
