"""Isolated native AG metadata, never a user profile or live client."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "windows"))
import account_antigravity as ag
import model_versions_agy as versions
import quota_local as local


NOW = 1_800_000_000
START = NOW - 120
A, B = "a"*16, "b"*16
TRIAL = "gemini-4-argon-trial"
DISPLAY = "Gemini 4 Argon (High)"


def varint(value):
    prefix = bytearray()
    while value > 127:
        prefix.append(128 | (value & 127))
        value >>= 7
    return bytes(prefix) + bytes([value])


def field(index, value):
    if isinstance(value, int):
        return varint(index << 3) + varint(value)
    data = value.encode() if isinstance(value, str) else value
    return varint((index << 3) | 2) + varint(len(data)) + data


def step(at, model=TRIAL, display=DISPLAY, key="private-response", fresh=55):
    usage = field(2, fresh) + field(3, 24) + field(5, 40) + field(9, 6) + field(10, 18)
    if key:
        usage += field(7, key)
    raw = field(4, usage)
    if at:
        raw += field(9, field(4, field(1, at)))
    if model:
        raw += field(19, model)
    if display:
        raw += field(21, display)
    return field(1, raw)


class NativeLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        env = {k: str(root) for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")}
        env.update(TOKEI_AUTO_PRICING="0", TOKEI_WINDOWS_STATE_DIR=str(root / ".tokei-accounts"),
                   SystemRoot=os.environ.get("SystemRoot", "C:/Windows"))
        spec = importlib.util.spec_from_file_location("model_label_core", ROOT / "usage.30s.py")
        cls.core = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            spec.loader.exec_module(cls.core)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.state = self.home / ".tokei-accounts"
        self.stock = self.home / ".tokei"
        self.path = self.home / ".gemini" / "antigravity" / "conversations" / "private-session.db"
        self.db = self.enterContext(local.ledger(self.home, None, NOW, transient=True))
        for aid in (A, B):
            local.register(self.db, "antigravity", aid=aid, label=aid[:2]+"***@example.invalid",
                           plan="Pro", created=START-20)
        for mod, name in [(ag, "_prices"), (ag, "_legacy"), (self.core, "_load_gemini_usage_file"),
                          (self.core, "_load_antigravity_db"), (self.core, "_gemini_session_files")]:
            self.enterContext(patch.object(mod, name, side_effect=AssertionError(name)))

    def bind(self, aid, start=START, end=NOW, path=None):
        source = ag._source_id(str((path or self.path).parent.parent))
        self.db.execute("INSERT INTO agy_bindings VALUES (?,?,?,?)", (source, start, end, aid))

    def database(self, rows, path=None):
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY,data BLOB)")
            db.executemany("INSERT INTO gen_metadata VALUES (?,?)", rows)

    def fixture(self, rows, *, root=None, path=None, legacy=False, no_key=False, new_cache=False):
        root, path = root or self.state, path or self.path
        sid = path.stem
        data = self.core._antigravity_metadata_events(rows, sid, {})
        records = {}
        for event in data["events"]:
            if not new_cache:
                event.pop("model_display", None)
            key = self.core._antigravity_event_identity(sid, event)
            if legacy:
                key = ag._digest(sid + ":" + event["id"])[:32]
            if no_key:
                event.pop("response_key", None)
            tok = event["tokens"]
            records[key] = [self.core._iso_to_epoch(event["timestamp"]), event["model"],
                            tok["input"], tok["output"], tok["cached"], tok["thoughts"]]
        cache = root / "cache" / "scan_cache.d"
        cache.mkdir(parents=True, exist_ok=True)
        name = "gemini.b003." + "a"*16 + ".json"
        (root / ag.LEDGER).write_text(json.dumps({"version": 1 if legacy else 2, "events": records}))
        (cache / name).write_text(json.dumps({"items": [[0, str(path), data]]}))
        (cache / "manifest.json").write_text(json.dumps({"shards": {"gemini": [name]}}))
        return records

    def report(self, *, partial=False):
        def snapshot():
            return {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        before = snapshot()
        rows = []
        changes = self.db.total_changes
        self.db.execute("PRAGMA query_only=ON")
        warnings = versions.collect(self.core, self.db, self.home, self.state, START, NOW,
                                    lambda *args: rows.append(args))
        self.assertEqual(warnings, ["agy_partial"] if partial else [])
        self.assertEqual(changes, self.db.total_changes)
        self.assertEqual(before, snapshot())
        for marker in ("private-response", "private-session", str(self.home), "providerRef", "plain@example.invalid"):
            self.assertNotIn(marker, json.dumps([rows, warnings]))
        return sorted(rows, key=lambda row: row[0])

    def test_native_fields_boundaries_account_switch_and_unknowns(self):
        control = "gemini-4-neon-control"
        rows = [(4, step(START-1, key="before")), (6, step(START) + step(START+1, control, None, "second")),
                (8, step(START+2, None, "Gemini Neon", "third")), (10, step(NOW, None, None, "last")),
                (13, step(NOW+1, key="after"))]
        self.fixture(rows)
        self.database(rows)
        self.bind(A, START, START+1)
        self.bind(B, START+1, START+2)
        self.assertEqual(self.report(), [
            (START, DISPLAY, TRIAL, "internal", 119, {"id": A, "label": "aa***@example.invalid"}),
            (START+1, None, control, "internal", 119, {"id": B, "label": "bb***@example.invalid"}),
            (START+2, "Gemini Neon", None, "display", 119, None),
            (NOW, None, None, "unknown", 119, None)])

    def test_late_native_metadata_and_v1_aliases_across_installations_count_once(self):
        rows = [(42, step(START))]
        self.fixture(rows, root=self.stock, legacy=True, no_key=True)
        self.fixture(rows)
        self.database(rows)
        self.bind(A)
        with patch.object(ag, "_db", wraps=ag._db) as read:
            result = self.report()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(result, [(START, DISPLAY, TRIAL, "internal", 119, {"id": A, "label": "aa***@example.invalid"})])

    def test_new_cache_preserves_checked_and_absent_labels_across_old_and_new_installations(self):
        rows = [(8, step(START)), (9, step(START+1, None, DISPLAY, "other")),
                (10, step(START+2, TRIAL, None, "none")), (11, step(NOW, TRIAL, "plain@example.invalid", "bad"))]
        self.fixture(rows, root=self.stock, legacy=True, no_key=True)
        self.fixture(rows, new_cache=True)
        with patch.object(ag, "_db", side_effect=AssertionError("unexpected metadata query")), \
                patch.object(versions._Evidence, "database", side_effect=AssertionError("redundant replay")):
            self.assertEqual(self.report(), [(START, DISPLAY, TRIAL, "internal", 119, None),
                                             (START+1, DISPLAY, None, "display", 119, None),
                                             (START+2, None, TRIAL, "internal", 119, None),
                                             (NOW, None, TRIAL, "internal", 119, None)])

    def test_duplicate_display_field_is_never_a_version_and_cannot_change_token_accounting(self):
        row = self.core._parse_proto_fields(step(START))[0][2]
        original = self.core._antigravity_gen_step(row)
        labels = {}
        with_duplicate = self.core._antigravity_gen_step(row + field(21, "Another"), labels=labels)
        self.assertEqual(with_duplicate, original)
        self.assertIsNone(labels["model_display"])

    def test_most_recent_session_gets_priority_under_optional_lookup_budget(self):
        old, new = [(1, step(START))], [(2, step(NOW, key="today"))]
        path = self.path.with_name("new.db")
        self.fixture(old, root=self.stock)
        self.fixture(new, path=path)
        self.database(old)
        self.database(new, path)
        with patch.object(versions, "_MAX_FILES", 1):
            self.assertEqual(self.report(partial=True), [(START, None, TRIAL, "internal", 119, None),
                                                        (NOW, DISPLAY, TRIAL, "internal", 119, None)])

    def test_forked_generation_has_one_identity_and_no_guessed_owner(self):
        cli = self.home / ".gemini" / "antigravity-cli" / "conversations" / "fork.db"
        for path, aid, root in ((self.path, A, self.state), (cli, B, self.stock)):
            self.fixture([(4, step(START))], root=root, path=path)
            self.database([(4, step(START))], path)
            self.bind(aid, path=path)
        self.assertEqual(self.report(), [(START, DISPLAY, TRIAL, "internal", 119, None)])

    def test_legacy_record_with_no_response_id_keeps_verified_index_and_label(self):
        rows = [(17, step(START, key=None))]
        self.fixture(rows, legacy=True)
        self.database(rows)
        self.assertEqual(self.report(), [(START, DISPLAY, TRIAL, "internal", 119, None)])

    def test_removed_session_still_reports_original_label_and_verified_history(self):
        records = self.fixture([(3, step(START, model="gemini-3.8-flash-n"))])
        digest = ag._digest("antigravity:event:" + next(iter(records)))
        self.db.execute("INSERT INTO agy_ownership VALUES(?,?,?,'')", (digest, START, B))
        self.assertEqual(self.report(), [(START, None, "gemini-3.8-flash-n", "internal", 119,
                                         {"id": B, "label": "bb***@example.invalid"})])

    def test_malformed_and_pending_owners_never_expose_an_address(self):
        self.fixture([(3, step(START)), (4, step(START+1, key="second"))])
        self.db.execute("UPDATE local_accounts SET label='plain@example.invalid'")
        self.bind(A, START, START+1)
        self.bind(B, START+1, NOW)
        local.set_value(self.db, "reserved:" + B, 1)
        output = self.report()
        self.assertEqual(output[0][-1], {"id": A, "label": "Antigravity aaaa"})
        self.assertIsNone(output[1][-1])

    def test_changed_database_does_not_attach_another_responses_label(self):
        self.fixture([(i, step(START+i, key=f"k{i}")) for i in range(4)])
        self.database([(0, step(START, key="new")), (1, step(START+1, key="k1", fresh=90)),
                       (2, step(START+4, key="k2")), (3, step(START+3, model="other", key="k3"))])
        self.assertEqual(self.report(), [(START+i, None, TRIAL, "internal", 119, None) for i in range(4)])

    def test_unsupported_path_or_oversized_metadata_cannot_discard_ledger_rows(self):
        other = self.home / "private" / "conversations" / "private-session.db"
        rows = [(1, step(START))]
        self.fixture(rows, path=other)
        self.database(rows, other)
        expected = [(START, None, TRIAL, "internal", 119, None)]
        with patch.object(ag, "_db", side_effect=AssertionError("unexpected database")):
            self.assertEqual(self.report(), expected)
        self.fixture(rows)
        self.database(rows)
        for name in ("_MAX_BLOB", "_MAX_METADATA", "_MAX_FILES", "_MAX_SECONDS", "_MAX_EVENTS"):
            with self.subTest(name=name), patch.object(versions, name, 0):
                self.assertEqual(self.report(partial=True), expected)

    def test_no_observations_do_not_imply_a_model_or_account(self):
        self.bind(A)
        self.assertEqual(self.report(), [])
        self.fixture([(1, step(START-1))])
        self.assertEqual(self.report(), [])

    def test_shared_scan_manifest_without_native_ag_entries_is_not_an_error(self):
        cache = self.state / "cache" / "scan_cache.d"
        cache.mkdir(parents=True)
        name = "gemini." + "a"*16 + ".json"
        (cache / "manifest.json").write_text(json.dumps({"shards": {"gemini": [name]}}))
        (cache / name).write_text(json.dumps({"session.jsonl": {"rank": 2, "events": [{"id": "one"}]}}))
        self.assertEqual(self.report(), [])
        (cache / name).write_text(json.dumps({str(self.path): {"rank": 3, "events": [{"id": "one"}]}}))
        self.assertEqual(self.report(partial=True), [])

    def test_overlapping_account_bindings_preserve_events_without_an_owner(self):
        self.fixture([(41, step(START))], new_cache=True)
        self.bind(A)
        self.bind(B)
        self.assertEqual(self.report(), [(START, DISPLAY, TRIAL, "internal", 119, None)])

    def test_unreadable_cache_retains_unassigned_raw_labels_only(self):
        self.fixture([(1, step(START))])
        self.bind(A)
        (self.state / "cache" / "scan_cache.d" / "manifest.json").write_text("invalid")
        self.assertEqual(self.report(partial=True), [(START, None, TRIAL, "internal", 119, None)])


if __name__ == "__main__":
    unittest.main()
