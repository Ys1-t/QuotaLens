"""Only synthetic scanner shards and Cockpit tables, never live rollouts."""
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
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
import usage_audit as audit


NOW = int(datetime(2027, 3, 10, 15, 22, 10).timestamp())  # Wednesday, local time.
DAY = datetime.fromtimestamp(NOW).replace(hour=0, minute=0, second=0)
ONE = r"D:\AuditPrivate\sessions\rollout-a.jsonl"
TWO = r"D:\AuditPrivate\sessions\rollout-b.jsonl"
OTHER = r"D:\AuditPrivate\archived_sessions\rollout-a.jsonl"
DEFAULT = "__default__"


def stamp(at):
    return datetime.fromtimestamp(at).astimezone().isoformat()


class Audit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        env = {k: str(root) for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")}
        env.update(TOKEI_AUTO_PRICING="0", TOKEI_WINDOWS_STATE_DIR=str(root / ".tokei-accounts"),
                   SystemRoot=os.environ.get("SystemRoot", "C:/Windows"))
        spec = importlib.util.spec_from_file_location("audit_core", ROOT / "usage.30s.py")
        cls.core = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, env, clear=True):
            spec.loader.exec_module(cls.core)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.state = self.home / ".tokei-accounts"
        self.root = self.state / "cache" / "scan_cache.d"
        self.root.mkdir(parents=True)
        self.enterContext(patch.object(self.core, "_SCAN_CACHE_FILE", str(self.root.with_suffix(".json"))))
        for name in ("_load_ledger", "_load_scan_cache", "_codex_rollout_files", "_open_codex_rollout",
                     "_codex_event_cache_path", "ledger_flush"):
            self.enterContext(patch.object(self.core, name, side_effect=AssertionError(name)))
        self.db = self.home / ".cockpit_tools" / "codex_session_usage.sqlite"

    def file(self, *calls, size=512, canonical=True):
        days = {}
        for at, inp, out, model in calls:
            key = datetime.fromtimestamp(at).date().isoformat()
            day = days.setdefault(key, {"models": {}, "tier_usage": {}})
            usage = day["models"].setdefault(model, {"in": 0, "out": 0, "cr": 0, "reason": 0})
            cached = inp // 2
            usage["in"] += inp - cached
            usage["cr"] += cached
            usage["out"] += out
            usage["reason"] += out // 2
            if not self.core._codex_is_reserve_model(model):
                tier = day["tier_usage"].setdefault(model, {"standard": {"requests": 0, "tokens": 0}})["standard"]
                tier["tokens"] += inp + out
                tier["requests"] += 1
        return dict(canonical=canonical, days=days, sig=f"11111:{size}", event_count=len(calls),
                    last_event_ts=stamp(calls[-1][0]) if calls else None, session_id="private-session",
                    parser_version=self.core._CODEX_PARSER_VERSION, accounting_version=self.core._CODEX_ACCOUNTING_VERSION)

    def shards(self, entries, *, split=False):
        names = []
        groups = list(entries.items())
        for i, payload in enumerate(([{"items": [[i, k, v]]} for i, (k, v) in enumerate(groups)]
                                     if split else [entries])):
            raw = json.dumps(payload).encode()
            name = self.core._scan_shard_name(f"codex.b{i:03d}" if split else "codex", raw)
            (self.root / name).write_bytes(raw)
            names.append(name)
        manifest = {"format": 1, "shards": {"codex": names if split else names[0]},
                    "meta": {"v": self.core._SCAN_CACHE_VERSION}}
        (self.root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return self.root / names[0]

    def cockpit(self, events, sync=None, synced=None, *, wal=False):
        self.db.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db, db:
            if wal:
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE session_usage_events (
                request_id, instance_id, instance_name, session_id, model, timestamp INTEGER,
                input_tokens INTEGER, cached_input_tokens INTEGER, output_tokens INTEGER, file_path)""")
            db.executemany("INSERT INTO session_usage_events VALUES (?,?,'private-inst','private-session',?,?,?,?,?,?)",
                           [(i, owner, model, at, inp, inp//2, out, path)
                            for i, (path, at, inp, out, model, owner) in enumerate(events)])
            if sync is not None:
                db.execute("CREATE TABLE session_log_sync(file_path,instance_id,last_modified,last_size,last_line_offset)")
                db.executemany("INSERT INTO session_log_sync VALUES(?,?,0,?,0)", sync)
            if synced is not None:
                db.execute("CREATE TABLE session_usage_meta(key,value)")
                db.execute("INSERT INTO session_usage_meta VALUES('last_synced_at',?)", (str(synced),))

    def read(self, period="week"):
        before = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        report = audit.collect(self.core, self.home, self.state, period, NOW)
        after = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        public = json.dumps(report).lower()
        for secret in ("auditprivate", "private-session", "private-inst", ".jsonl", "gpt-5", str(self.home).lower()):
            self.assertNotIn(secret, public)
        return report

    def test_same_file_progress_deltas_and_masking(self):
        self.shards({ONE: self.file((NOW-50, 100, 10, "gpt-5"), (NOW, 60, 3, "gpt-5")),
                     TWO: self.file((NOW-60, 40, 9, "gpt-5"), size=120),
                     OTHER: self.file((NOW, 5000, 30, "gpt-5"), canonical=False)}, split=True)
        alias = "\\\\?\\" + ONE.upper()
        self.cockpit([(alias, NOW-50, 100, 10, "gpt-5", DEFAULT),
                      (TWO, NOW-60, 40, 9, "gpt-5", DEFAULT),
                      (ONE, NOW-70, 900, 10, "gpt-5", "another-instance"),
                      (ONE, NOW-10, 100, 2, "gpt-reserve", DEFAULT)],
                     [(ONE, DEFAULT, 201), (TWO, DEFAULT, 150), (ONE, "another-instance", 4096)],
                     NOW-4, wal=True)
        result = self.read()
        self.assertTrue(result["available"])
        self.assertFalse(result["partial"])
        self.assertEqual(result["syncedAt"], NOW-4)
        self.assertEqual(result["local"], dict(files=2, requests=3, tokens=222, lastAt=NOW))
        self.assertEqual(result["cockpit"], dict(files=2, requests=2, tokens=159, lastAt=NOW-50))
        shared = result["shared"]
        self.assertEqual((shared["files"], shared["behindFiles"], shared["aheadFiles"]), (2, 1, 1))
        self.assertEqual((shared["deltaTokens"], shared["deltaRequests"]), (63, 1))
        self.assertIsNone(shared["matches"])
        self.assertEqual(self.read(), result)

    def test_same_basename_different_folder_and_sync_only_matching(self):
        self.shards({ONE: self.file((NOW-3, 40, 2, "gpt-5")), TWO: self.file((NOW-2, 60, 2, "gpt-5"))})
        self.cockpit([(OTHER, NOW, 10000, 1, "gpt-5", DEFAULT)], [(TWO, DEFAULT, 0)])
        result = self.read()
        self.assertTrue(result["partial"])
        self.assertEqual(result["reason"], "scope")
        self.assertIsNone(result["syncedAt"])
        self.assertEqual(result["shared"]["files"], 1)
        self.assertEqual(result["shared"]["deltaTokens"], 62)
        self.assertEqual(result["shared"]["behindFiles"], 1)
        self.assertIsNone(result["shared"]["cockpit"]["lastAt"])

    def test_empty_or_different_files_never_invent_a_zero_delta(self):
        self.shards({ONE: self.file((NOW, 3, 2, "gpt-5"))})
        self.cockpit([(OTHER, NOW, 3, 2, "gpt-5", DEFAULT)])
        result = self.read()
        self.assertIsNone(result["shared"])
        self.assertEqual(result["reason"], "no_shared")

    def test_missing_optional_tables_and_signed_delta(self):
        self.shards({ONE: self.file((NOW, 1, 4, "gpt-5"))})
        self.cockpit([(ONE, NOW, 2, 4, "gpt-5", DEFAULT), (ONE, NOW, 20, 10, "gpt-5", DEFAULT)])
        result = self.read()
        self.assertEqual(result["shared"]["deltaTokens"], -31)
        self.assertEqual(result["shared"]["deltaRequests"], -1)
        self.assertIsNone(result["shared"]["behindFiles"])
        self.assertIsNone(result["shared"]["aheadFiles"])

    def test_local_calendar_boundaries_and_second_inclusion(self):
        starts = {"today": DAY, "yesterday": DAY-timedelta(days=1), "week": DAY-timedelta(days=2),
                  "last_week": DAY-timedelta(days=9), "month": DAY.replace(day=1), "year": DAY.replace(day=1, month=1)}
        for period, start in starts.items():
            with self.subTest(period=period):
                stop = int({"yesterday": DAY, "last_week": starts["week"]}.get(period, DAY).timestamp())
                if period not in ("last_week", "yesterday"):
                    stop = NOW+1
                at = int(start.timestamp())
                self.db = self.home / f"case-{period}" / ".cockpit_tools" / "codex_session_usage.sqlite"
                real = self.home
                self.home = self.db.parent.parent
                self.home.mkdir()
                calls = [(at-1, 30, 1, "gpt-5"), (at, 100, 5, "gpt-5"), (stop-1, 20, 15, "gpt-5")]
                self.shards({ONE: self.file(*calls)})
                self.cockpit([(ONE, *call, DEFAULT) for call in [*calls, (stop, 50, 4, "gpt-5")]])
                report = self.read(period)
                self.home = real
                self.assertEqual((report["start"], report["end"]), (at, stop))
                self.assertEqual(report["local"]["tokens"], 140)
                self.assertEqual(report["shared"]["deltaTokens"], 0)

    def test_no_cockpit_preserves_local_summary_without_ledger_or_raw_rollouts(self):
        self.shards({ONE: self.file((NOW, 150, 2, "gpt-5"))})
        (self.state / "ledger.json").write_text("unreadable history only")
        result = self.read()
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "unavailable")
        self.assertEqual(result["local"], dict(files=1, requests=1, tokens=152, lastAt=NOW))
        self.assertIsNone(result["shared"])
        self.assertIsNone(result["cockpit"])

    def sidecar(self, calls, name=ONE):
        side = Path(self.core._codex_event_cache_dir())
        side.mkdir(exist_ok=True)
        key = sha256(os.path.normcase(name).encode()).hexdigest()
        rows = [[stamp(at), datetime.fromtimestamp(at).date().isoformat(), 0, 0, 0, 0, inp, inp//2, out, 0, 0, model]
                for at, inp, out, model in calls]
        path = side / (key + ".jsonl")
        path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf-8")
        return path

    def test_multiset_intersection_and_tail_are_per_shared_path(self):
        local = {
            ONE: [(NOW-30, 100, 10, "gpt-5")] * 2 + [(NOW-15, 20, 5, "gpt-5"), (NOW-1, 40, 5, "gpt-5")],
            TWO: [(NOW-20, 60, 1, "gpt-5"), (NOW, 80, 4, "gpt-5")],
            OTHER: [(NOW-5, 30, 3, "gpt-5")],
        }
        self.shards({name: self.file(*calls) for name, calls in local.items()})
        for name, calls in local.items():
            self.sidecar(calls, name)
        self.cockpit([("\\\\?\\" + ONE.upper(), NOW-30, 100, 10, "gpt-5", DEFAULT),
                      (ONE, NOW-25, 20, 5, "gpt-5", DEFAULT),
                      (ONE, NOW-20, 60, 1, "gpt-5", DEFAULT),  # matches TWO but not ONE
                      (ONE, NOW, 20, 5, "gpt-reserve", DEFAULT),
                      (ONE, NOW, 20, 5, "gpt-5", "other-instance"),
                      (TWO, NOW-10, 100, 8, "gpt-5", DEFAULT),
                      (TWO, NOW, 80, 4, "gpt-5", DEFAULT)],
                     [(OTHER, DEFAULT, 0)])  # shared sync path without events cannot have a known tail
        report = self.read()
        self.assertEqual(report["shared"]["matches"],
                         dict(matchedRequests=2, matchedTokens=194,
                              localOnlyRequests=5, localOnlyTokens=274,
                              cockpitOnlyRequests=3, cockpitOnlyTokens=194,
                              localAfterRequests=2, localAfterTokens=70, localAfterFiles=1))
        self.assertEqual(self.read(), report)

    def test_millisecond_precision_precedes_coarse_matches_and_tail_is_strict_to_the_second(self):
        calls = [(NOW+.123456, 100, 2, "gpt-5"), (NOW+.456, 100, 2, "gpt-5"), (NOW+.901, 30, 6, "gpt-5")]
        self.shards({ONE: self.file(*calls)})
        self.sidecar(calls)
        self.cockpit([(ONE, NOW, 100, 2, "gpt-5", DEFAULT),
                      (ONE, NOW*1000+123, 100, 2, "gpt-5", DEFAULT),
                      (ONE, NOW*1000+900, 30, 6, "gpt-5", DEFAULT),
                      (ONE, NOW*1000+1000, 30, 6, "gpt-5", DEFAULT)])
        report = self.read("today")
        self.assertEqual(report["cockpit"], dict(files=1, requests=3, tokens=240, lastAt=NOW))
        self.assertEqual(report["shared"]["matches"],
                         dict(matchedRequests=2, matchedTokens=204,
                              localOnlyRequests=1, localOnlyTokens=36,
                              cockpitOnlyRequests=1, cockpitOnlyTokens=36,
                              localAfterRequests=0, localAfterTokens=0, localAfterFiles=0))

    def test_equal_totals_are_not_proof_of_equal_composition(self):
        calls = [(NOW-1, 30, 1, "gpt-5"), (NOW, 24, 10, "gpt-5")]
        self.shards({ONE: self.file(*calls)})
        self.sidecar(calls)
        self.cockpit([(ONE, NOW-1, 29, 2, "gpt-5", DEFAULT), (ONE, NOW, 24, 10, "gpt-5", DEFAULT)])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE session_usage_events SET cached_input_tokens=5 WHERE timestamp=?", (NOW,))
        shared = self.read()["shared"]
        self.assertEqual(shared["deltaTokens"], 0)
        self.assertEqual(shared["matches"]["matchedRequests"], 0)
        self.assertEqual(shared["matches"]["cockpitOnlyTokens"], 65)
        self.assertEqual(shared["matches"]["localOnlyTokens"], 65)

    def test_incomplete_or_stale_sidecar_only_suppresses_optional_breakdown(self):
        calls = [(NOW, 30, 2, "gpt-5")]
        self.cockpit([(ONE, *calls[0], DEFAULT)])
        entry = self.file(*calls)
        path = self.sidecar(calls)
        self.shards({ONE: dict(entry, quota_index={"file": self.core._codex_sidecar_id(path.stat())})})
        expected = self.read()["shared"]
        self.assertEqual(expected["matches"]["matchedRequests"], 1)
        expected["matches"] = None
        for change, rows in [({"quota_index": {"file": [0, 0, 0, 0]}}, calls),
                             ({"event_count": 2}, calls), ({}, calls*2),
                             ({}, [(NOW-1, 30, 2, "gpt-5")]), ({}, [(NOW, 30, 3, "gpt-5")])]:
            with self.subTest(change=change, rows=rows):
                self.shards({ONE: dict(entry, **change)})
                self.sidecar(rows)
                self.assertEqual(self.read()["shared"], expected)

    def test_optional_budget_and_absent_or_invalid_cached_input_preserve_file_counts(self):
        calls = [(NOW, 60, 4, "gpt-5")]
        self.shards({ONE: self.file(*calls)})
        self.sidecar(calls)
        self.cockpit([(ONE, *calls[0], DEFAULT)]*2)
        expected = self.read()
        self.assertEqual(expected["shared"]["matches"]["matchedRequests"], 1)
        self.assertEqual(expected["shared"]["matches"]["cockpitOnlyRequests"], 1)
        expected["shared"]["matches"] = None
        for name in ("_MATCH_BYTES", "_MATCH_FILES", "_MATCH_ROWS"):
            with self.subTest(name=name), patch.object(audit, name, 0):
                self.assertEqual(self.read(), expected)
        for statement in ("UPDATE session_usage_events SET cached_input_tokens=61",
                          "ALTER TABLE session_usage_events RENAME COLUMN cached_input_tokens TO ignored"):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute(statement)
            self.assertEqual(self.read(), expected)

    def test_same_day_future_tail_is_not_included_as_of_now(self):
        calls = [(NOW, 200, 20, "gpt-5"), (NOW+1, 60, 3, "gpt-5")]
        self.shards({ONE: self.file(*calls)})
        self.sidecar(calls)
        self.cockpit([(ONE, *row, DEFAULT) for row in calls])
        result = self.read("today")
        self.assertEqual(result["local"], dict(files=1, requests=1, tokens=220, lastAt=NOW))
        self.assertEqual(result["shared"]["deltaTokens"], 0)
        self.assertEqual(result["shared"]["matches"]["matchedRequests"], 1)

    def test_cached_event_fallback_uses_fork_offset_and_ignores_reserve(self):
        day = int(DAY.timestamp())
        calls = [(day-50, 150, 2, "gpt-5"), (day-5, 100, 10, "gpt-reserve"), (NOW, 80, 8, "gpt-5")]
        entry = self.file(*calls)
        entry["days"][datetime.fromtimestamp(day-1).date().isoformat()].pop("tier_usage")
        entry.update(drop_count=1, event_count=4)
        self.shards({ONE: entry})
        self.sidecar([calls[0], *calls])
        self.cockpit([(ONE, *calls[0], DEFAULT)])
        report = self.read("yesterday")
        self.assertEqual(report["local"], dict(files=1, requests=1, tokens=152, lastAt=day-50))
        self.assertEqual(report["shared"]["deltaTokens"], 0)
        self.assertEqual(report["shared"]["matches"]["matchedTokens"], 152)

    def test_broken_inputs_and_limits_are_reported_without_data_leakage(self):
        self.assertEqual(self.read()["reason"], "cache")
        part = self.shards({ONE: self.file((NOW, 150, 2, "gpt-5"))})
        self.cockpit([(ONE, NOW, 3, 2, "gpt-5", DEFAULT)])
        with patch.object(audit, "_MAX_ROWS", 0):
            report = self.read()
            self.assertEqual(report["reason"], "limit")
            self.assertIsNone(report["shared"])
        self.db.write_bytes(b"invalid database")
        self.assertEqual(self.read()["reason"], "invalid")
        part.write_bytes(b"{}")
        self.assertEqual(self.read()["reason"], "cache")

    def test_partial_coverage_never_matches_unsafe_or_relative_paths(self):
        self.shards({ONE: self.file((NOW-1, 60, 9, "gpt-5"))})
        names = [r"rollout-a.jsonl", r"\\server\share\rollout-a.jsonl", r"D:\AuditPrivate\..\sessions\rollout-a.jsonl"]
        self.cockpit([(path, NOW-1, 60, 9, "gpt-5", DEFAULT) for path in [ONE, *names]])
        report = self.read()
        self.assertEqual(report["reason"], "partial")
        self.assertEqual(report["shared"]["files"], 1)
        self.assertEqual(report["cockpit"]["requests"], 1)

    def test_unknown_last_time_never_uses_a_different_period_or_an_older_file(self):
        yesterday = int(DAY.timestamp()) - 60
        self.shards({ONE: self.file((yesterday, 10, 1, "gpt-5"), (NOW, 3000, 25, "gpt-5")),
                     TWO: self.file((yesterday-600, 30, 7, "gpt-5"))})
        self.cockpit([(ONE, yesterday, 10, 1, "gpt-5", DEFAULT),
                      (TWO, yesterday-600, 30, 7, "gpt-5", DEFAULT)])
        report = self.read("yesterday")
        self.assertEqual(report["local"], dict(files=2, requests=2, tokens=48, lastAt=None))
        self.assertEqual(report["reason"], "partial")
        self.assertEqual(report["shared"]["deltaTokens"], 0)
        self.assertIsNone(report["shared"]["local"]["lastAt"])

    def test_invalid_table_and_locked_sqlite_never_report_a_zero_cockpit_count(self):
        self.shards({ONE: self.file((NOW, 50, 6, "gpt-5"))})
        self.cockpit([])
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.read()["reason"], "busy")
            db.rollback()
            db.execute("ALTER TABLE session_usage_events RENAME TO stored")
            db.execute("CREATE VIEW session_usage_events AS SELECT * FROM stored")
        report = self.read()
        self.assertEqual(report["reason"], "invalid")
        self.assertEqual(report["local"]["tokens"], 56)
        self.assertIsNone(report["cockpit"])

    def test_ambiguous_alias_and_outdated_local_cache_do_not_justify_a_comparison(self):
        entry = self.file((NOW, 50, 6, "gpt-5"))
        self.shards({ONE: entry, ONE.upper(): self.file((NOW, 5000, 6, "gpt-5"))})
        self.cockpit([(ONE, NOW, 50, 6, "gpt-5", DEFAULT)])
        self.assertEqual(self.read()["reason"], "cache")
        self.shards({ONE: dict(entry, accounting_version=0)})
        self.assertEqual(self.read()["reason"], "cache")


if __name__ == "__main__":
    unittest.main()
