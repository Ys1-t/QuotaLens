"""Quota evidence checks using only synthetic, in-memory readings."""
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch


NOW = 1_800_000_000
ACCOUNT = "a" * 16


class CodexEvidenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root / "windows"), *sys.path]))
        import account_usage as usage
        import quota_local as local
        import quota_timeline as timeline
        self.usage, self.local, self.timeline = usage, local, timeline
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for sql in local._SCHEMA:
            self.db.execute(sql)
        timeline.initialize(self.db)
        local.register(self.db, "codex", aid=ACCOUNT, label="test", plan="plus")

    def window(self, key, now=NOW):
        points, sources = [], {}
        for _, pool, at, pct, end, source in self.local.points(self.db, "codex", now):
            if key == pool:
                points.append((at, pct, end))
                sources[at] = source
        result = self.usage.window_stats(key, points, [], now, sources=sources)
        return self.usage.annotate(result, sources)

    def test_same_second_official_zero_without_deadline_wins_in_both_orders(self):
        for key, order in (("weekly", ("codex-log", "codex-cli")), ("short", ("codex-cli", "imported"))):
            with self.subTest(key=key):
                for source in order:
                    pct, reset = (0, None) if source == "codex-cli" else (45, NOW + 60)
                    self.assertTrue(self.local.put(self.db, ACCOUNT, key, NOW, pct, reset, source))
                win = self.window(key)
                self.assertEqual((win["remaining"], win["source"], win["resetAt"]), (0, "codex-cli", None))
                self.assertNotIn("validUntil", win)
                self.assertEqual(win["trace"], [[NOW, 0]])
                self.assertEqual(win["traceSources"], ["codex-cli"])

    def test_unknown_reset_uses_prior_deadline_for_expiry_only(self):
        for key in self.usage.WINDOWS:
            with self.subTest(key=key):
                end = NOW + 30
                self.local.put(self.db, ACCOUNT, key, NOW - 120, 70, end, "codex-log")
                self.local.put(self.db, ACCOUNT, key, NOW - 90, 54, None, "codex-cli")
                self.local.put(self.db, ACCOUNT, key, NOW - 60, 54, None, "codex-cli")
                win = self.window(key)
                self.assertEqual((win["remaining"], win["observedAt"]), (54, NOW - 60))
                self.assertEqual((win["resetAt"], win["validUntil"]), (None, end))
                self.assertFalse(win.get("expired"))
                self.assertTrue(self.window(key, end)["expired"])
                self.local.put(self.db, ACCOUNT, key, end, 100, None, "codex-cli")
                later = self.window(key, end)
                self.assertFalse(later.get("expired"))
                self.assertNotIn("validUntil", later)
                self.assertIsNone(later["resetAt"])

    def test_expired_or_out_of_range_deadlines_are_not_treated_as_missing(self):
        for key, (_, duration) in self.usage.WINDOWS.items():
            for at, end in ((NOW - 10, NOW - 20), (NOW - 9, NOW - 9), (NOW - 1, NOW + duration + 120)):
                with self.subTest(key=key, at=at):
                    self.assertTrue(self.local.put(self.db, ACCOUNT, key, at, 75, end, "imported"))
                    win = self.window(key)
                    self.assertTrue(win["expired"])
                    self.assertEqual((win["resetAt"], win["observedAt"], win["remaining"]), (end, at, 75))
                    self.assertIsNone(win["sampleDrop"])
            self.local.put(self.db, ACCOUNT, key, NOW, 65, NOW + duration, "codex-cli")
            win = self.window(key)
            self.assertFalse(win.get("expired"))
            self.assertEqual(win["history"], [[NOW, 65]])

    def test_incompatible_sources_and_non_epoch_deadlines_do_not_become_new_readings(self):
        for invalid in (True, "later", NOW * 1000, -1):
            self.assertFalse(self.local.put(self.db, ACCOUNT, "weekly", NOW, 90, invalid, "imported"))
        self.assertFalse(self.local.put(self.db, ACCOUNT, "weekly", NOW, 90, NOW + 60, "agy-cli"))
        self.assertFalse(self.local.put(self.db, ACCOUNT, "3p-5h", NOW, 90, NOW + 60, "codex-cli"))
        self.assertIsNone(self.window("weekly")["remaining"])

    def test_full_report_never_falls_back_after_bad_latest_or_clock_rollback(self):
        for key in self.usage.WINDOWS:
            self.local.put(self.db, ACCOUNT, key, NOW - 10, 88, NOW + 30, "codex-cli")
        for key, at, value, source in (("weekly", NOW + 1, 0, "codex-cli"),
                                       ("short", NOW, 30, "agy-cli"), ("30d", NOW, 101, "imported")):
            self.db.execute("INSERT INTO local_readings VALUES(?,?,?,?,?,?)",
                            (ACCOUNT, key, at, value, NOW + 30, source))
            self.assertIsNone(self.window(key)["remaining"])
        self.assertEqual(self.window("weekly", NOW + 1)["remaining"], 0)
        self.assertEqual(self.window("weekly", NOW + 1)["trace"], [[NOW - 10, 88], [NOW + 1, 0]])

    def test_pre_creation_samples_cannot_supply_a_deadline_or_balance(self):
        self.db.execute("UPDATE local_accounts SET created=?", (NOW - 20,))
        self.local.put(self.db, ACCOUNT, "short", NOW - 21, 88, NOW + 30, "imported")
        self.assertIsNone(self.window("short")["remaining"])
        self.local.put(self.db, ACCOUNT, "short", NOW - 20, 55, None, "codex-cli")
        win = self.window("short")
        self.assertEqual(win["trace"], [[NOW - 20, 55]])
        self.assertNotIn("validUntil", win)

    def test_reserve_name_in_a_log_cannot_replace_main_even_with_confirmed_owner(self):
        for at in (NOW - 90, NOW):
            self.timeline.sample(self.db, at, ACCOUNT)
        limits = dict(limit_id="codex", plan_type="plus",
                      primary=dict(window_minutes=300, used_percent=80, resets_at=NOW + 500))
        hints = [(NOW - 70, "same", limits),
                 (NOW - 60, "same", dict(limits, limit_name="gpt-reserve")),
                 (NOW - 30, "same", dict(limits, limit_id="base_model_inference"))]
        self.local.capture_codex(self.db, self.timeline.index(self.db, NOW),
                                 self.local._codex_accounts(self.db), hints, NOW)
        self.assertEqual(self.window("short")["trace"], [[NOW - 70, 20]])


if __name__ == "__main__":
    unittest.main()
