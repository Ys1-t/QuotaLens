"""Synthetic diagnostics only. No Codex installation is required."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


TARGET = "codex_core::session"
MATCH = "server reported model gpt-5.4 (matches requested model)"
CHANGED = "server reported model gpt-5.2 while requested model was gpt-5.3-codex"
NOW = 1_800_000_000
SAME = {"at": NOW, "observed": "gpt-5.4", "requested": "gpt-5.4"}
OTHER = {"at": NOW, "observed": "gpt-5.2", "requested": "gpt-5.3-codex"}
UNAVAILABLE = ([], ["codex_reports_unavailable"])
SCHEMA = """
CREATE TABLE logs(
    id INTEGER PRIMARY KEY, ts INTEGER, ts_nanos INTEGER, level TEXT,
    target TEXT, feedback_log_body TEXT, module_path TEXT, file TEXT,
    line INTEGER, thread_id TEXT, process_uuid TEXT, estimated_bytes INTEGER);
CREATE INDEX by_time ON logs(ts,ts_nanos,id);
"""


class ModelReportTests(unittest.TestCase):
    def setUp(self):
        windows = Path(__file__).resolve().parents[1] / "windows"
        with patch.object(sys, "path", [str(windows), *sys.path]):
            import model_reports
        self.reader = model_reports
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / ".codex"
        self.path = self.root / "logs_2.sqlite"

    def database(self, path=None):
        self.root.mkdir(exist_ok=True)
        db = self.enterContext(closing(sqlite3.connect(path or self.path, isolation_level=None)))
        db.executescript(SCHEMA)
        return db

    @staticmethod
    def event(db, body=MATCH, level="INFO", *, at=NOW, nanos=0, target=TARGET, module=TARGET):
        db.execute("INSERT INTO logs (ts,ts_nanos,level,target,feedback_log_body,module_path,"
                   "thread_id,process_uuid) VALUES (?,?,?,?,?,?,'private-thread','private-pid')",
                   (at, nanos, level, target, body, module))

    def collect(self):
        return self.reader.collect(self.home, NOW - 60, NOW)

    def test_missing_db_and_unrelated_files(self):
        self.assertEqual(self.collect(), ([], []))
        self.assertFalse(self.root.exists())
        for name in ("logs_backup.sqlite", "logs_2.sqlite.old", "logs_02.sqlite"):
            self.event(self.database(self.root / name))
        self.assertEqual(self.collect(), ([], []))

    def test_inclusive_time_and_distinct_reports_without_request_or_identity(self):
        db = self.database()
        self.event(db, at=NOW - 61)
        self.event(db, at=NOW + 1)
        self.event(db, at=NOW - 60, module=None)
        self.event(db, at=NOW, nanos=99)
        scope = ('session_loop{thread_id=private}:submission_dispatch:'
                 'turn{otel.name="user_turn" turn.id=private model=gpt-5.3-codex}:'
                 'try_run_sampling_request{turn_id=private}: ')
        self.event(db, scope + CHANGED, "WARN", nanos=42)
        self.event(db, CHANGED, "WARN", nanos=42)
        self.assertEqual(self.collect(), ([dict(SAME, at=NOW - 60), OTHER, OTHER, SAME], []))

    def test_exact_model_spelling_and_versions(self):
        db = self.database()
        models = ["GPT-5.3-Codex-Spark", "gpt-6-astra-pro-20260903",
                  "gpt-5.6-sol-2026-09-03", "openai/gpt-4.1-mini", "o4-mini",
                  "codex-mini-latest", "gpt-5.1-codex-max", "gpt-6.3-astra-v2",
                  "gpt-7.1-example-2027-01-12", "gpt-10.2-preview-20280229"]
        for name in models:
            self.event(db, MATCH.replace("gpt-5.4", name))
        self.assertEqual(self.collect(), ([{"at": NOW, "observed": m, "requested": m}
                                          for m in models], []))

    def test_reject_wrong_origins_and_lookalikes(self):
        db = self.database()
        self.event(db, target="codex_core::other")
        self.event(db, module="codex_core::other")
        self.event(db, target="CODEX_CORE::SESSION")
        self.event(db, level="WARN")
        self.event(db, CHANGED)
        self.event(db, CHANGED.replace("gpt-5.3-codex", "GPT-5.2"), "WARN")
        self.event(db, CHANGED.replace("gpt-5.3-codex", "private@example.org"), "WARN")
        for body in (MATCH + "\n", MATCH + "\x00private", MATCH.encode(), "user: " + MATCH,
                     "diagnostics " + MATCH, "turn{private\n}: " + MATCH,
                     "turn{nested{user}}: " + MATCH, "turn{" + "x" * 4096 + "}: " + MATCH,
                     "session_loop: user quoted " + MATCH, MATCH + "\n" + MATCH):
            self.event(db, body)
        for model in ("gpt-5.4-private", "gpt-5.4-2026-02-31", "gpt-5.4-12345678",
                      "openai/sk-private", "http://example.org", "gpt-5.4/private", "gpt-５.４"):
            self.event(db, MATCH.replace("gpt-5.4", model))
        self.assertEqual(self.collect(), ([], []))

    def test_only_latest_schema_not_backup(self):
        self.event(self.database())
        self.event(self.database(self.root / "logs_10.sqlite"), CHANGED, "WARN")
        self.assertEqual(self.collect(), ([OTHER], []))

    def test_closed_and_live_wal_are_read_only(self):
        db = self.database()
        self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.event(db)
        db.execute("BEGIN IMMEDIATE")
        self.event(db, CHANGED, "WARN")
        self.assertEqual(self.collect(), ([SAME], []))
        db.rollback()
        db.close()
        before = self.path.read_bytes()
        self.assertEqual(self.collect(), ([SAME], []))
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), before)

    def test_locked_or_unsafe_sidecar_is_unavailable(self):
        db = self.database()
        self.event(db)
        db.execute("BEGIN EXCLUSIVE")
        self.assertEqual(self.collect(), UNAVAILABLE)
        db.rollback()
        (self.root / "logs_2.sqlite-wal").write_bytes(b"test")
        self.assertEqual(self.collect(), UNAVAILABLE)
        self.assertFalse((self.root / "logs_2.sqlite-shm").exists())

    def test_unsupported_schema_does_not_disclose_error(self):
        db = self.database()
        db.executescript("ALTER TABLE logs RENAME TO private_data;"
                         "CREATE VIEW logs AS SELECT * FROM private_data;")
        self.assertEqual(self.collect(), UNAVAILABLE)
        db.close()
        self.path.write_bytes(b"synthetic-private-data")
        self.assertEqual(self.collect(), UNAVAILABLE)

    def test_reject_hard_link(self):
        self.database().close()
        try:
            (self.home / "external.sqlite").hardlink_to(self.path)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertEqual(self.collect(), UNAVAILABLE)

    def test_bounded_recent_results_and_query_timeout(self):
        db = self.database()
        self.event(db, at=NOW - 1)
        self.event(db, CHANGED, "WARN")
        with patch.object(self.reader, "_MAX_REPORTS", 1):
            self.assertEqual(self.collect(), ([OTHER], ["codex_reports_partial"]))
        db.execute("WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<3000)"
                   " INSERT INTO logs(ts,ts_nanos,target) SELECT ?,1,'other' FROM seq", (NOW,))
        with patch.object(self.reader, "_MAX_SECONDS", 0):
            self.assertEqual(self.collect(), ([], ["codex_reports_partial"]))

    def test_missing_index_still_bounds_malformed_candidates(self):
        db = self.database()
        db.execute("DROP INDEX by_time")
        self.event(db, at=NOW - 2)
        self.event(db, "not a span: " + MATCH, at=NOW - 1)
        self.event(db, CHANGED, "WARN")
        with patch.object(self.reader, "_MAX_CANDIDATES", 2):
            self.assertEqual(self.collect(), ([OTHER], ["codex_reports_partial"]))


if __name__ == "__main__":
    unittest.main()
