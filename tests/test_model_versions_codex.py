"""Synthetic native Codex caches and an isolated in-memory attribution ledger."""
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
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
START = NOW - 86400
A, B = "a" * 16, "b" * 16


def row(at, model="openai/gpt-5.4", digest=None, route=None):
    return [at, "", 0, 0, 0, 0, 80, 60, 20, 4, None, model, digest, None, None, None, route]


class CodexVersionsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import account_usage as usage
        import model_versions_codex as versions
        import quota_local as local
        import quota_timeline as timeline
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home / "state"
        self.state.mkdir()
        self.versions, self.timeline, self.local = versions, timeline, local
        self.db = self.enterContext(local.ledger(self.home, None, NOW, transient=True))
        local.register(self.db, "codex", aid=A, label="ax***@example.invalid", plan="plus")
        local.register(self.db, "codex", aid=B, label="sensitive-person@example.invalid", plan="pro")
        self.events = []
        self.core = SimpleNamespace(
            HOME=str(self.home), _SCAN_CACHE_FILE=str(self.state / "scan_cache.json"),
            _scan_shard_dir=lambda: self.state, _SCAN_SHARD_MANIFEST="manifest.json", _SCAN_CACHE_VERSION=1,
            _load_json=lambda *_: {"format": 1, "meta": {"v": 1}, "shards": {"codex": ["synthetic"]}},
            _read_scan_shards=lambda *_, **kwargs: {"path": {
                "canonical": True, "session_id": "private-session", "event_count": len(self.events)}},
            _codex_quota_rows=lambda *_: self.events, _iso_to_epoch=lambda x: x,
        )
        for name in ("_prepare_codex", "_codex_scan_start", "account_rows", "window_stats", "model_add"):
            self.enterContext(patch.object(usage, name, side_effect=AssertionError(name)))

    def report(self):
        rows = []
        warnings = self.versions.collect(self.core, self.db, self.home, self.state, START, NOW,
                                         lambda *args: rows.append(args))
        return rows, warnings

    def legacy_fixture(self, path=None, *, tag="fixture", at=NOW-30):
        if path is None:
            path = self.home / ".codex" / "sessions" / "2027" / "01" / "15" / "rollout-unit.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(at, timezone.utc).replace(microsecond=222000).isoformat()
        record = {"timestamp": stamp.replace("+00:00", "Z"), "ordinal": 5, "type": "token_usage_record",
                  "payload": {"thread_id": "private-session", "response_id": tag,
                              "model": "gpt-5.4-2026-03-05",
                              "usage": {"input_tokens": 80, "cached_input_tokens": 60,
                                        "output_tokens": 20, "reasoning_output_tokens": 4},
                              "thread_token_usage": {"input_tokens": 160, "cached_input_tokens": 120,
                                                     "output_tokens": 40, "reasoning_output_tokens": 8}}}
        event = row(stamp, digest=sha256(tag.encode()).hexdigest())
        event[2:6] = [160, 120, 40, 8]
        self.events = [event]
        self.core._read_scan_shards = lambda *_, **kw: {str(path): {
            "canonical": True, "session_id": "private-session", "event_count": len(self.events)}}
        self.core._iso_to_epoch = lambda x: int(datetime.fromisoformat(x).timestamp()) if x else None
        self.core._model_identity_id = lambda m: "openai/gpt-5.4" if m.startswith("gpt-5.4-") else m
        return path, record

    def test_legacy_tail_exact_match_only_never_decorates_body_or_persists(self):
        path, data = self.legacy_fixture()
        self.timeline.sample(self.db, NOW-50, A)
        self.timeline.sample(self.db, NOW, A)
        before = list(self.db.iterdump())
        body = json.dumps({"timestamp": data["timestamp"], "type": "event_msg", "payload": {
            "type": "user_message", "nested": data, "message": "private text"}})
        line = json.dumps(data)
        path.write_bytes((body + "\n" + line + "\n" + line + "\n").encode())
        original = path.read_bytes()
        with patch.object(self.versions.json, "loads", wraps=json.loads) as loads:
            rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual([(NOW-30, "gpt-5.4-2026-03-05", None, "requested", 100,
                           {"id": A, "label": "ax***@example.invalid"})], rows)
        self.assertTrue(all(b"private text" not in c.args[0] for c in loads.call_args_list))
        self.assertEqual(before, list(self.db.iterdump()))
        self.assertEqual(original, path.read_bytes())
        self.assertEqual([], list(self.state.iterdir()))
        path.write_bytes((body + "\n" + line).encode())  # a partial write without newline
        fallback, _ = self.report()
        self.assertEqual((NOW-30, "openai/gpt-5.4", None, "context", 100, rows[0][-1]), fallback[0])

    def test_legacy_digest_alone_does_not_override_conflicting_evidence(self):
        path, data = self.legacy_fixture()
        unrelated = json.loads(json.dumps(data))
        unrelated["payload"]["response_id"] = "other"
        variants = [("timestamp", data["timestamp"].replace("222000", "222100")),
                    ("payload.thread_id", "fork"), ("payload.model", "gpt-6.1"),
                    ("payload.usage.reasoning_output_tokens", 5), ("payload.usage.input_tokens", "80"),
                    ("payload.thread_token_usage.output_tokens", 50), ("payload.model", "gpt-5.4-2026-05-05")]
        for key, value in variants:
            with self.subTest(key=key, value=value):
                other = json.loads(json.dumps(data))
                ref = other
                for part in key.split(".")[:-1]:
                    ref = ref[part]
                ref[key.split(".")[-1]] = value
                path.write_bytes("".join(json.dumps(r)+"\n" for r in (data, unrelated, other)).encode())
                self.assertEqual(([(NOW-30, "openai/gpt-5.4", None, "context", 100, None)], []), self.report())
        path.write_bytes((json.dumps(unrelated)+"\n").encode())
        self.assertEqual("context", self.report()[0][0][3])
        path.write_bytes((json.dumps(data)+"\n").encode())
        replay = self.events[0].copy()
        replay[11] = "openai/gpt-6.1"
        self.events.append(replay)
        self.assertEqual(([(NOW-30, "openai/gpt-5.4", None, "context", 100, None)], []), self.report())

    def test_only_legacy_native_rows_with_valid_digests_can_open_a_tail(self):
        path, data = self.legacy_fixture()
        path.write_bytes((json.dumps(data)+"\n").encode())
        old = self.events[0]
        self.events = [old[:12], old[:12]+["wrong"], old[:12]+["1"*63], old[:12]+["A"*64],
                       old + ["gpt-5.4", False]]
        with patch.object(self.versions, "_tail", side_effect=AssertionError("must not read")):
            rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual(["context"]*5, [r[3] for r in rows])

    def test_rejects_unscoped_files_and_reparse_points_before_opening(self):
        folder = self.home / ".codex" / "sessions"
        for path in (self.home / "rollout-other.jsonl", folder / ".." / "rollout-escape.jsonl",
                     folder / "other.jsonl", folder / "rollout-unit.jsonl.zst"):
            with self.subTest(name=path.name):
                self.legacy_fixture(path)
                with patch.object(self.versions.os, "open", side_effect=AssertionError("out of scope")):
                    self.assertEqual("context", self.report()[0][0][3])
        path, _ = self.legacy_fixture()
        path.write_bytes(b"\n")
        original = Path.lstat
        for blocked in (folder, path):
            def attrs(item):
                if item == blocked:
                    return SimpleNamespace(st_mode=original(item).st_mode, st_nlink=1, st_file_attributes=0x400)
                return original(item)
            with patch.object(Path, "lstat", attrs), patch.object(self.versions.os, "open",
                                                                 side_effect=AssertionError("link")):
                self.assertEqual("context", self.report()[0][0][3])

    def test_tail_budgets_newest_first_skips_midline_and_aborts_incomplete_scans(self):
        folder = self.home / ".codex" / "sessions"
        files = {}
        for i in range(3):
            path, data = self.legacy_fixture(folder / f"rollout-{i}.jsonl", tag=str(i), at=NOW-5+i)
            line = (json.dumps(data)+"\n").encode()
            path.write_bytes(b"partial"+line)
            files[str(path)] = [self.events[0]]
        self.core._read_scan_shards = lambda *_, **kw: {path: {
            "canonical": True, "session_id": "private-session", "event_count": 1} for path in files}
        self.core._codex_quota_rows = lambda path, *_: files[path]
        with patch.object(self.versions, "_TOTAL_BYTES", len(line)):
            self.assertEqual(["context"]*3, [r[3] for r in self.report()[0]])
        path.write_bytes(b"\n"+line)
        with patch.object(self.versions, "_TOTAL_BYTES", len(line)+1), \
                patch.object(self.versions, "_tail", wraps=self.versions._tail) as tail:
            self.assertEqual(["context", "context", "requested"], [r[3] for r in self.report()[0]])
            self.assertEqual(1, tail.call_count)
            self.assertEqual(path, tail.call_args.args[0])
        with patch.object(self.versions, "_TAIL_FILES", 1), \
                patch.object(self.versions.time, "monotonic", side_effect=[0, 0, 1]):
            self.assertEqual(["context"]*3, [r[3] for r in self.report()[0]])

    def test_requested_and_context_switch_boundaries_inclusive_dates_no_owner_writes(self):
        for at, aid in ((NOW-400, A), (NOW-300, A), (NOW-200, B), (NOW-100, B)):
            self.timeline.sample(self.db, at, aid)
        self.events = [
            row(NOW-130, digest="old-opaque-digest")[:16],
            row(NOW-345, digest="selected") + ["gpt-5.4-2026-03-05", True],
            row(NOW-245) + ["GPT-5.4", False],
            row(START-1), row(START, None), row(NOW, "gpt-reserve"), row(NOW+1),
        ]
        before = list(self.db.iterdump())
        rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual(rows, [
            (START, None, None, "context", 100, None),
            (NOW-345, "gpt-5.4-2026-03-05", None, "requested", 100,
             {"id": A, "label": "ax***@example.invalid"}),
            (NOW-245, "GPT-5.4", None, "context", 100, None),
            (NOW-130, "openai/gpt-5.4", None, "context", 100, {"id": B, "label": "Codex · bbbb"}),
            (NOW, "gpt-reserve", None, "context", 100, None),
        ])
        self.assertEqual(before, list(self.db.iterdump()))
        self.assertEqual([], list(self.state.iterdir()))

    def test_legacy_same_second_rows_only_deduplicate_explicit_response_ids(self):
        self.events = [row(NOW)[:12 + i % 6] for i in range(12000)]
        self.events += [row(NOW, digest="first")[:16], row(NOW, digest="first")[:16],
                        row(NOW, digest="second"), row(NOW, digest="third") + ["gpt-5.4", True]]
        rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual(12003, len(rows))
        self.assertEqual(12002, rows.count((NOW, "openai/gpt-5.4", None, "context", 100, None)))
        self.assertEqual((NOW, "gpt-5.4", None, "requested", 100, None), rows[-1])

    def test_manual_rules_only_missing_owners_and_no_group_or_pending(self):
        for at, aid in ((NOW-400, A), (NOW-300, A), (NOW-200, B), (NOW-100, B)):
            self.timeline.sample(self.db, at, aid)
        self.local.set_value(self.db, "reserved:" + B, 1)
        links = self.state / "account-links.json"
        links.write_text(json.dumps([{"id": A, "start": NOW-600, "end": NOW}]), encoding="utf-8")
        self.events = [row(NOW-500), row(NOW-350, route="group/private") + ["gpt-5", True],
                       row(NOW-340, "group/another"), row(NOW-150)]
        rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual([A, None, None, None], [r[-1] and r[-1]["id"] for r in rows])
        self.assertEqual([None, None], [r[1] for r in rows[1:3]])
        links.write_text("invalid", encoding="utf-8")
        rows, warnings = self.report()
        self.assertIn("codex_links_invalid", warnings)
        self.assertTrue(all(r[-1] is None for r in rows))

    def test_last_launch_alone_is_not_an_account_match(self):
        self.db.execute("INSERT INTO quota_timeline_meta VALUES (1,?,?,0,?)", (NOW, A, NOW-500))
        self.events = [row(NOW-350)]
        rows, warnings = self.report()
        self.assertEqual([], warnings)
        self.assertEqual([(NOW-350, "openai/gpt-5.4", None, "context", 100, None)], rows)

    def test_bad_counts_missing_model_untrusted_alias_and_ledger_failure(self):
        bad = row(NOW)
        bad[7] = 90
        self.events = [bad, row(NOW, "user@example.invalid"), row(NOW) + ["gpt-" + "f"*24, True],
                       row(NOW) + ["private-alias", True], row(NOW, "gpt-reserve") + ["gpt-5.4", True],
                       row(NOW, "gpt-reserve") + ["gpt-reserve", True]]
        with patch.object(self.timeline, "index", side_effect=sqlite3.Error("sensitive error")):
            rows, warnings = self.report()
        self.assertEqual(["codex_usage_partial", "codex_owners_partial"], warnings)
        self.assertEqual([(NOW, None, None, "context", 100, None)] * 3, rows[:3])
        self.assertEqual([(NOW, "gpt-reserve", None, kind, 100, None)
                          for kind in ("context", "requested")], rows[3:])
        self.assertEqual(5, len(rows))
        self.core._read_scan_shards = lambda *args, **kwargs: (_ for _ in ()).throw(OSError("private"))
        self.assertEqual(([], ["codex_usage_partial"]), self.report())

    def test_real_scanner_preserves_slug_across_append_and_legacy_mirror_without_rescan(self):
        # All module-level paths and application settings must resolve to this fixture.
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "USERPROFILE": str(self.home), "TOKEI_WINDOWS_STATE_DIR": str(self.state),
            "TOKEI_AUTO_PRICING": "0", "TOKEI_CODEX_LIVE_QUOTA": "0",
        }))
        spec = importlib.util.spec_from_file_location("model_version_fixture", ROOT / "usage.30s.py")
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        sessions = self.home / "sessions"
        sessions.mkdir()
        path = sessions / "rollout-unit.jsonl"
        self.enterContext(patch.multiple(core, HOME=str(self.home), CODEX_DIR=str(sessions),
            CODEX_ARCHIVED_DIR=str(self.home / "archive"), _SCAN_CACHE_FILE=str(self.state / "scan-cache.json"),
            _LEDGER_FILE=str(self.state / "ledger.json"), _MAGPIE_USAGE_FILE=str(self.state / "gateway"),
            _codex_is_custom_provider=lambda: False))
        cache = {"v": core._SCAN_CACHE_VERSION}

        def append(kind, body):
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"timestamp": "2026-11-07T01:00:00Z",
                                         "type": kind, "payload": body}) + "\n")

        def scan():
            core.scan_codex(core.range_bounds(), cache, local_only=True)
            return list(core._iter_codex_cached_events(str(path)))

        counts = {"input_tokens": 82, "cached_input_tokens": 35, "output_tokens": 18,
                  "reasoning_output_tokens": 6}
        append("session_meta", {"id": "synthetic"})
        append("turn_context", {"model": "gpt-4.1-2025-04-14"})
        append("event_msg", {"type": "token_count", "info": {
            "last_token_usage": counts, "total_token_usage": counts}})
        first, = scan()
        self.assertEqual(["gpt-4.1-2025-04-14", False], first[17:19])
        append("token_usage_record", {"thread_id": "synthetic", "response_id": "opaque",
               "usage": counts, "thread_token_usage": counts, "model": "gpt-5.4-2026-03-05"})
        second, = scan()
        self.assertEqual(["gpt-5.4-2026-03-05", True], second[17:19])
        self.assertEqual(first[:12], second[:12])
        self.assertNotIn("opaque", json.dumps(second))
        append("token_usage_record", {"thread_id": "synthetic", "response_id": "next",
               "usage": counts, "thread_token_usage": {k: 2*v for k, v in counts.items()}, "model": "gpt-5.4"})
        merged, selected = scan()
        self.assertEqual(second[17:], merged[17:])
        self.assertEqual(["gpt-5.4", True], selected[17:19])
        with patch.object(core, "_iter_codex_usage_records", side_effect=AssertionError("reparsed")):
            self.assertEqual([merged, selected], scan())
        self.assertTrue(core._codex_reclassify_reserve_event(selected))
        self.assertEqual(["gpt-reserve", False], selected[17:19])
        append("turn_context", {"model": "group/private-route"})
        append("token_usage_record", {"thread_id": "synthetic", "model": "gpt-5.4",
               "usage": counts, "thread_token_usage": {k: 3*v for k, v in counts.items()}})
        routed = scan()[-1]
        self.assertEqual("group/", routed[16])
        self.assertNotIn("private-route", json.dumps(routed))
        self.events = [[NOW-30, *routed[1:]]]
        self.timeline.sample(self.db, NOW-50, A)
        self.timeline.sample(self.db, NOW, A)
        self.assertEqual(([(NOW-30, None, None, "context", 100, None)], []), self.report())


if __name__ == "__main__":
    unittest.main()
