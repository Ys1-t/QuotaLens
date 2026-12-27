"""Compare the two direct tray projections without polling or opening a client."""
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch


NOW = 1_800_000_000
ACCOUNT = "a" * 16


class QuotaPollProjectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root / "windows"), *sys.path]))
        import quota_poll as poll
        self.poll = poll
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for sql in poll.local._SCHEMA:
            self.db.execute(sql)
        self.db.execute(poll.local._AG_PROFILES)
        poll.local.register(self.db, "codex", aid=ACCOUNT, label="test", plan="plus")
        self.visible = (ACCOUNT, set(), {(ACCOUNT, "codex", 0, "Plus", None)})
        poll.local.put(self.db, ACCOUNT, "weekly", NOW - 100, 88, NOW + 600, "codex-cli")

    def project(self, now):
        summary = self.poll._summary(self.db, self.visible, now)
        quick = self.poll._quick_preview(self.db, Path("synthetic-home"), self.visible, now)
        fields = ("key", "remaining", "observedAt", "resetAt")
        def extract(rows):
            return [tuple(r[k] for k in fields) for r in rows]
        self.assertEqual(extract(summary), extract(quick["accounts"][0]["windows"]))
        return extract(summary)

    def test_newest_reading_must_be_usable_before_showing_a_balance(self):
        self.assertEqual(self.project(NOW), [("weekly", 88, NOW - 100, NOW + 600)])
        for at, end, source in [(NOW - 60, None, "codex-cli"), (NOW - 50, NOW, "codex-log"),
                                (NOW - 40, NOW + 8 * 86400, "imported"),
                                (NOW - 20, NOW + 500, "agy-cli")]:
            with self.subTest(at=at):
                # A foreign-source row simulates a corrupted ledger, bypassing put().
                self.db.execute("INSERT INTO local_readings VALUES(?,?,?,?,?,?)",
                                (ACCOUNT, "weekly", at, 0, end, source))
                self.assertEqual(self.project(NOW), [])

    def test_clock_rollback_never_resurrects_an_older_balance(self):
        self.poll.local.put(self.db, ACCOUNT, "weekly", NOW + 1, 0, NOW + 200, "codex-cli")
        self.assertEqual(self.project(NOW), [])
        self.assertEqual(self.project(NOW + 1), [("weekly", 0, NOW + 1, NOW + 200)])
        self.assertEqual(self.project(NOW + 200), [])


if __name__ == "__main__":
    unittest.main()
