"""Synthetic metadata only. Never exercise a live login or language server."""

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from windows.account_antigravity import DAY, OWNER_DB, _window, collect


NOW = 1_800_000_000
START = NOW - 3600
RESET = NOW + DAY
MODEL = "gemini-4-neon"
SOURCE = r"C:\fixture\.gemini\antigravity"
USER = "private-account-uid"


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


class AntigravityWindowTests(unittest.TestCase):
    """In-memory samples only. Offsets are seconds before NOW."""

    @staticmethod
    def event(seconds, cost=8.5, model=MODEL):
        return (NOW - seconds, model, 100, 30, 20, cost)

    @staticmethod
    def check(rows, events=(), unknown=(), origins=None, key="gemini-weekly", reset=RESET):
        points = {NOW - seconds: (pct, reset) for seconds, pct in rows}
        return _window(key, points, NOW, events, unknown, False, origins)

    def test_idle_plateau_rebases_but_pending_spend_and_ambiguous_events_do_not(self):
        rows = [(7*3600, 100), (120, 100), (0, 93.83)]
        recent = self.event(45, 57.89)
        valid = self.check(rows, [recent])
        self.assertEqual((valid["sampleCost"], valid["sampleDrop"], valid["skipped"]), (57.89, 6.17, 0))
        self.assertNotIn("estimateIssue", valid)
        self.assertEqual(valid["history"], [[NOW - dt, pct] for dt, pct in rows])
        self.assertEqual(self.check(rows, [self.event(120), recent])["estimateIssue"], "gap")
        self.assertEqual(self.check(rows, [recent], [self.event(130)])["estimateIssue"], "unassigned")
        self.assertEqual(self.check(rows, [self.event(130, model="mystery"), recent])["estimateIssue"],
                         "unknown_model")
        short = self.check([(350, 100), (120, 100), (0, 90)], [self.event(140), recent])
        self.assertAlmostEqual(short["sampleCost"], 66.39)
        self.assertEqual(short["sampleTokens"], 240)

    def test_unassigned_and_no_usage_are_not_inferred_from_period_spend(self):
        rows = [(5340, 100), (0, 93.83)]
        unrelated = [self.event(6000, 57.89), self.event(60, model="claude-haiku")]
        unknown = [self.event(i * 100) for i in range(1, 37)]
        unknown += [self.event(5340), self.event(25, model="gpt-5")]
        main = self.check(rows, unrelated, unknown)
        self.assertEqual((main["estimateIssue"], main["issueCount"], main["skipped"]), ("unassigned", 36, 1))
        self.assertEqual(main["reason"], "缺少同时有额度下降和可归属用量的区间")
        self.assertIsNone(main["sampleDrop"])
        other = self.check([(5340, 100), (0, 98)], [self.event(6000, 1.23)])
        self.assertEqual(other["estimateIssue"], "no_usage")
        self.assertNotIn("issueCount", other)
        self.assertIsNone(other["sampleCost"])
        matched = self.check([(5340, 100), (0, 98)], [self.event(200, 1.23)])
        self.assertEqual((matched["estimateIssue"], matched["sampleDrop"]), ("insufficient_drop", 2))

    def test_noisy_sources_preserve_cost_and_original_measurements(self):
        rows = [(400, 93.8699), (300, 93.8699), (200, 93.869883), (100, 93.8699), (0, 90)]
        origins = {NOW - dt: "agy-cli" if dt == 200 else "antigravity-local" for dt, _ in rows}
        events = [self.event(250), self.event(50)]
        valid = self.check(rows, events, origins=origins)
        self.assertEqual((valid["sampleCost"], valid["sampleDrop"]), (17, 3.869883))
        self.assertEqual((valid["skipped"], valid["sampleCount"]), (0, 1))
        self.assertEqual(valid["history"], [[NOW - dt, pct] for dt, pct in rows])
        noise = self.check(rows[:-1], events, origins=origins)
        self.assertEqual((noise["estimateIssue"], noise["skipped"]), ("no_drop", 0))
        fine = [(300, 93.8699), (200, 93.869883), (100, 93.86986), (0, 90)]
        precise = self.check(fine, [self.event(250), self.event(150), self.event(50)],
                             origins={NOW - dt: "agy-cli" for dt, _ in fine})
        self.assertEqual((precise["sampleCount"], precise["sampleDrop"], precise["sampleCost"]),
                         (3, 3.8699, 25.5))

    def test_only_the_affected_interval_is_skipped_and_unassigned_takes_priority(self):
        rows = [(400, 100), (300, 99), (200, 95), (100, 92), (0, 90)]
        events = [self.event(250, None), self.event(50)]
        unknown = [self.event(350), self.event(350)]
        partial = self.check(rows, events, unknown)
        self.assertEqual((partial["estimateIssue"], partial["issueCount"]), ("unassigned", 2))
        self.assertEqual((partial["skipped"], partial["sampleCount"], partial["sampleDrop"]), (3, 1, 2))
        self.assertEqual(partial["reason"], "有效样本未满 3 个百分点")
        complete = self.check(rows, events + [self.event(150)], unknown)
        self.assertEqual((complete["skipped"], complete["sampleCount"], complete["sampleDrop"]), (2, 2, 5))
        self.assertNotIn("estimateIssue", complete)
        self.assertNotIn("issueCount", complete)
        no_price = self.check(rows, events[:1])
        self.assertEqual((no_price["estimateIssue"], no_price["skipped"]), ("missing_price", 4))

    def test_disjoint_drops_exactly_at_three_points_are_usable(self):
        rows = [(300, 100), (200, 99.9), (100, 99.8)]
        events = [self.event(250), self.event(50)]
        exact = self.check(rows + [(0, 96.9)], events)
        self.assertEqual((exact["sampleDrop"], exact["sampleCount"], exact["skipped"]), (3, 2, 1))
        self.assertNotIn("estimateIssue", exact)
        below = self.check(rows + [(0, 96.900001)], events)
        self.assertEqual((below["sampleDrop"], below["estimateIssue"]), (2.999999, "insufficient_drop"))

    def test_reset_age_pool_and_no_change_are_distinct(self):
        for pct, reset, issue in ((100, None, "full_no_reset"), (95, None, "missing_reset"),
                                  (95, NOW - 1, "expired"), (95, NOW + 8 * DAY, "invalid_reset"),
                                  (95, RESET, "no_drop")):
            with self.subTest(issue=issue):
                result = self.check([(200, pct), (0, pct)], [self.event(70)], reset=reset)
                self.assertEqual(result["estimateIssue"], issue)
                self.assertEqual(result["resetAt"], reset)
                self.assertEqual(result["expired"], issue in ("expired", "invalid_reset"))
                self.assertIsNone(result["sampleCost"])
        rows = [(36*3600 + 180, 99), (36*3600, 95)]
        older = self.check(rows, [self.event(36*3600 + 90)], key="gemini-argon-weekly")
        self.assertEqual(older["estimateIssue"], "no_usage")
        argon = self.check(rows, [self.event(36*3600 + 90, model="gemini-4-argon")], key="gemini-argon-weekly")
        self.assertEqual((argon["sampleCount"], argon["sampleDrop"]), (1, 4))

    def test_missing_reset_does_not_extend_an_old_balance_past_its_known_deadline(self):
        for key in ("gemini-weekly", "gemini-5h", "gemini-argon-weekly", "3p-weekly", "3p-5h"):
            with self.subTest(key=key):
                points = {NOW-180: (72, NOW+600), NOW-120: (66, NOW), NOW-90: (62, None), NOW-10: (60, None)}
                for at, expired in ((NOW-1, False), (NOW, True), (NOW+1, True)):
                    pool = _window(key, points, at, [self.event(30)], [], False)
                    self.assertEqual(pool["validUntil"], NOW)
                    self.assertEqual(pool["expired"], expired)
                    self.assertEqual(pool["estimateIssue"], "expired" if expired else "missing_reset")
                    self.assertEqual((pool["remaining"], pool["observedAt"]), (60, NOW-10))
                    self.assertIsNone(pool["resetAt"])
                    self.assertIsNone(pool["sampleCost"])
                # A fresh reading at the boundary cannot inherit yesterday's deadline.
                points[NOW] = (100, None)
                fresh = _window(key, points, NOW+10, [], [], False)
                self.assertFalse(fresh["expired"])
                self.assertNotIn("validUntil", fresh)
                self.assertEqual(fresh["estimateIssue"], "full_no_reset")

    def test_an_invalid_deadline_cannot_override_the_nominal_window_limit(self):
        for key, duration in (("gemini-5h", 18000), ("3p-weekly", 7*DAY)):
            with self.subTest(key=key):
                for end in (NOW-1, NOW, NOW+duration+121):
                    stale = _window(key, {NOW: (76, end)}, NOW, [], [], False)
                    self.assertTrue(stale["expired"])
                    self.assertEqual(stale["resetAt"], end)
                valid = _window(key, {NOW: (76, NOW+duration+120)}, NOW, [], [], False)
                self.assertFalse(valid["expired"])
                unknown = {NOW-1: (80, NOW+duration+121), NOW: (76, None)}
                self.assertNotIn("validUntil", _window(key, unknown, NOW+10, [], [], False))
                self.assertTrue(_window(key, unknown, NOW+duration, [], [], False)["expired"])


class AccountAntigravityTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.cockpit = self.home / ".cockpit_tools"
        self.tokei = self.home / ".tokei"
        self.state = self.home / ".tokei-accounts"
        self.cockpit.mkdir()
        self.quota = self.cockpit / "platform-quota-history-v1.sqlite"
        with closing(sqlite3.connect(self.cockpit / "antigravity_accounts.sqlite")) as db:
            db.executescript("""
                CREATE TABLE summaries(source,account_id,email,plan_type,created_at);
                INSERT INTO summaries VALUES(0,'private-account-uid','alice@example.org',NULL,123),
                                            (0,'second','bob@example.net','Ultra',142);
                CREATE TABLE account_index_state(singleton,state);
                INSERT INTO account_index_state VALUES(1,'{"current_id":"private-account-uid"}');
            """)
        with closing(sqlite3.connect(self.quota)) as db:
            db.execute("""CREATE TABLE quota_observations(
                platform, account_id, account_created_at, metric, observed_at, remaining, reset_at,
                PRIMARY KEY(platform,account_id,account_created_at,metric,observed_at)
            ) WITHOUT ROWID""")
        write(self.tokei / "pricing.json",
              {"models": {"google/gemini-4-neon": {"in": 2, "out": 4, "cache_read": 0.5}}})
        self.spans = [{"from": START * 1000, "to": NOW * 1000, "account_id": USER}]
        self.events = {"event": [NOW - 30, MODEL, 1_000, 100, 500, 50]}

    def observe(self, points: list[tuple], metric: str = "gemini-weekly",
                uid: str = USER, created: int = 123) -> None:
        with closing(sqlite3.connect(self.quota)) as db:
            db.executemany("INSERT INTO quota_observations VALUES('antigravity',?,?,?,?,?,?)",
                           [(uid, created, metric, t * 1000, remaining, end * 1000 if end else None)
                            for t, remaining, end in points])
            db.commit()

    def report(self, since: int = START, *, persist: bool = False) -> dict:
        write(self.cockpit / "account_usage_attribution.json", {"antigravity:" + SOURCE: self.spans})
        write(self.tokei / "antigravity_quota_usage.json", {"version": 2, "events": self.events})
        shards = self.tokei / "cache" / "scan_cache.d"
        name = "gemini.b001.1234567812345678.json"
        write(shards / "manifest.json", {"shards": {"gemini": [name]}})
        entry = {"rank": 3, "events": [{"response_key": k} for k in self.events]}
        write(shards / name, {"items": [[0, SOURCE + r"\conversations\example.db", entry]]})
        return collect(self.home, NOW, since, state=self.state if persist else None)

    def test_warm_report_rechecks_prices_and_conflicting_identity(self) -> None:
        self.events["other"] = [NOW-20, MODEL, 1000, 100, 500, 50]
        self.observe([(NOW-60, 80, RESET), (NOW-10, 75, RESET)])
        first = self.report(persist=True)
        self.assertEqual(first, self.report(persist=True))
        a = first["accounts"][0]
        self.assertEqual(a["models"][0]["requests"], 2)
        original = a["windows"][0]
        self.assertEqual((original["sampleCount"], original["sampleDrop"]), (1, 5))
        write(self.tokei / "pricing.json", {"models": {
            "google/gemini-4-neon": {"in": 4, "out": 8, "cache_read": 1}}})
        updated = self.report(persist=True)["accounts"][0]["windows"][0]
        self.assertAlmostEqual(updated["sampleCost"], original["sampleCost"] * 2)
        self.spans = [{"from": START * 1000, "to": NOW * 1000, "account_id": "second"}]
        disputed = self.report(persist=True)
        self.assertTrue(all(not r["models"] for r in disputed["accounts"]))
        self.assertIsNone(disputed["accounts"][0]["windows"][0]["sampleCost"])
        self.assertEqual(disputed["unassigned"][0]["requests"], 2)

    def test_retained_ownership_outlives_source_cleanup_and_respects_period(self) -> None:
        old = NOW - 29 * DAY
        self.spans[0]["from"] = (old - 60) * 1000
        self.events["sensitive-response-key"] = [old, MODEL, 25, 12, 0, 3]
        self.report()
        self.assertFalse(self.state.exists())
        today = self.report(persist=True)
        self.assertEqual(1, today["accounts"][0]["models"][0]["requests"])
        db_path = self.state / OWNER_DB
        self.assertEqual([db_path], list(self.state.iterdir()))
        content = db_path.read_bytes()
        for item in [USER, SOURCE, MODEL, "alice@example.org", "sensitive-response-key", "example.db"]:
            self.assertNotIn(item.encode(), content)
        with closing(sqlite3.connect(db_path)) as db:
            rows = db.execute("SELECT event, at, owner FROM ownership ORDER BY at").fetchall()
            self.assertEqual([old, NOW - 30], [r[1] for r in rows])
            for key, _, owner in rows:
                self.assertRegex(key, "^[a-f0-9]{64}$")
                self.assertEqual(today["accounts"][0]["id"], owner)
        (self.cockpit / "account_usage_attribution.json").unlink()
        (self.tokei / "cache" / "scan_cache.d" / "manifest.json").unlink()
        monthly = collect(self.home, NOW, old, state=self.state)
        self.assertFalse(monthly["unassigned"])
        self.assertEqual(2, len(monthly["accounts"][0]["daily"]))
        self.assertEqual(1025, monthly["accounts"][0]["models"][0]["input"])
        self.assertEqual(2, collect(self.home, NOW, old)["unassigned"][0]["requests"])
        hourly = collect(self.home, NOW, START, hourly=True, state=self.state)
        self.assertEqual(1, hourly["accounts"][0]["daily"][0]["requests"])
        expired = collect(self.home, old + 35 * DAY + 1, old, state=self.state)
        self.assertEqual(25, expired["unassigned"][0]["input"])
        self.assertEqual(1000, expired["accounts"][0]["models"][0]["input"])
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual([(NOW - 30,)], db.execute("SELECT at FROM ownership").fetchall())

    def test_persistence_never_overrules_conflicting_live_evidence(self) -> None:
        self.report(persist=True)
        self.spans[0]["account_id"] = "second"
        result = self.report(persist=True)
        self.assertEqual(1, result["unassigned"][0]["requests"])
        self.assertTrue(all(not account["models"] for account in result["accounts"]))
        self.assertIn("历史归属与当前记录冲突", result["reasons"])
        self.spans.clear()
        self.assertEqual(1, self.report(persist=True)["unassigned"][0]["requests"])
        self.assertEqual(1, self.report(persist=True)["unassignedDaily"][0]["requests"])

    def test_conflicting_sources_survive_refresh_and_busy_cache_does_not_guess(self) -> None:
        self.report(persist=True)
        with closing(sqlite3.connect(self.state / OWNER_DB)) as db:
            db.execute("BEGIN IMMEDIATE")
            result = self.report(persist=True)
            self.assertEqual(1, result["unassigned"][0]["requests"])
            self.assertTrue(any("缓存忙" in warning for warning in result["warnings"]))
        shards = self.state / "cache" / "scan_cache.d"
        name = "gemini.1234567812345678.json"
        write(shards / "manifest.json", {"shards": {"gemini": name}})
        write(shards / name, {"C:/elsewhere/conversations/chat.db": {
            "rank": 3, "events": [{"response_key": "event"}]}})
        result = self.report(persist=True)
        self.assertEqual({"来源记录冲突": 1}, result["reasons"])
        (shards / "manifest.json").unlink()
        self.assertTrue(self.report(persist=True)["unassigned"])

    def test_reused_key_and_recreated_account_cannot_claim_past_usage(self) -> None:
        self.report(persist=True)
        self.spans.clear()
        self.events["event"][0] += 1
        self.assertEqual(1, self.report(persist=True)["unassigned"][0]["requests"])
        self.events["event"][0] -= 1
        with closing(sqlite3.connect(self.cockpit / "antigravity_accounts.sqlite")) as db:
            db.execute("UPDATE summaries SET created_at=? WHERE account_id=?", (NOW, USER))
            db.commit()
        result = self.report(persist=True)
        self.assertEqual({"早于当前账号的登记时间": 1}, result["reasons"])
        self.assertTrue(all(not a["models"] for a in result["accounts"]))

    def test_removed_profile_only_shows_previously_verified_period_usage(self) -> None:
        anon = self.report(persist=True)["accounts"][0]["id"]
        with closing(sqlite3.connect(self.cockpit / "antigravity_accounts.sqlite")) as db:
            db.execute("DELETE FROM summaries WHERE account_id=?", (USER,))
            db.commit()
        result = self.report(persist=True)
        historical = next(a for a in result["accounts"] if a["id"] == anon)
        self.assertEqual("Antigravity " + anon[:4], historical["label"])
        self.assertEqual(1, historical["models"][0]["requests"])
        self.assertFalse(historical["active"])
        self.assertEqual(1, len(self.report(NOW - 5, persist=True)["accounts"]))

    def test_v1_and_v2_keys_merge_only_with_a_verified_upgrade(self) -> None:
        old_key = hashlib.sha256(b"session:1").hexdigest()[:32]
        response = "synthetic-private-response"
        new_key = hashlib.sha256(("resp:" + response).encode()).hexdigest()[:32]
        row = self.events.pop("event")
        self.events[old_key] = row
        self.report(persist=True)
        write(self.tokei / "antigravity_quota_usage.json", {"version": 1, "events": self.events})
        write(self.state / "antigravity_quota_usage.json", {"version": 2, "events": {
            new_key: row, "different-at-same-time": row}})
        shards = self.state / "cache" / "scan_cache.d"
        name = "gemini.1234567812345678.json"
        write(shards / "manifest.json", {"shards": {"gemini": name}})
        write(shards / name, {SOURCE + r"\conversations\example.db": {
            "rank": 3, "sid": "session", "events": [{"response_id": response, "id": 1}]}})
        (self.cockpit / "account_usage_attribution.json").unlink()
        merged = collect(self.home, NOW, START, state=self.state)
        self.assertEqual(1, merged["accounts"][0]["models"][0]["requests"])
        self.assertEqual(1, merged["unassigned"][0]["requests"])
        (shards / "manifest.json").unlink()
        (self.tokei / "cache" / "scan_cache.d" / "manifest.json").unlink()
        restored = collect(self.home, NOW, START, state=self.state)
        self.assertEqual(1, restored["accounts"][0]["models"][0]["requests"])
        self.assertEqual(1, restored["unassigned"][0]["requests"])
        (self.tokei / "antigravity_quota_usage.json").unlink()
        later = collect(self.home, NOW, START, state=self.state)
        self.assertEqual(1, later["accounts"][0]["models"][0]["requests"])
        self.assertEqual(1, later["unassigned"][0]["requests"])
        self.assertNotIn(response.encode(), (self.state / OWNER_DB).read_bytes())
        # A later contradiction for the new key invalidates its offline v1 copy.
        write(shards / "manifest.json", {"shards": {"gemini": name}})
        write(shards / name, {SOURCE + r"\conversations\example.db": {
            "rank": 3, "events": [{"response_key": new_key}]}})
        write(self.cockpit / "account_usage_attribution.json", {
            "antigravity:" + SOURCE: [dict(self.spans[0], account_id="second")]})
        conflict = collect(self.home, NOW, START, state=self.state)
        self.assertEqual(2, conflict["unassigned"][0]["requests"])
        (self.state / "antigravity_quota_usage.json").unlink()
        write(self.tokei / "antigravity_quota_usage.json", {"version": 1, "events": self.events})
        reverted = collect(self.home, NOW, START, state=self.state)
        self.assertEqual(1, reverted["unassigned"][0]["requests"])

    def test_reuse_metadata_across_roots_and_never_price_unknown_families(self) -> None:
        self.observe([(NOW - 120, 90, RESET), (NOW, 80, RESET)])
        self.events["other"] = [NOW - 30, "unknown", 10, 20, 0, 0]
        self.report()
        path = self.tokei / "antigravity_quota_usage.json"
        write(self.state / path.name, {"events": self.events})
        path.unlink()
        account = collect(self.home, NOW, START)["accounts"][0]
        self.assertEqual(2, account["daily"][0]["requests"])
        self.assertEqual(1, account["daily"][0]["unknown"])
        self.assertIsNone(account["windows"][0]["sampleCost"])
        self.assertAlmostEqual(0.00185, account["models"][0]["cost"])
        write(self.state / "pricing_overrides.json", {"models": {"google/" + MODEL: None}})
        account = collect(self.home, NOW, START)["accounts"][0]
        self.assertEqual(2, account["daily"][0]["unknown"])
        self.assertIsNone(account["models"][0]["cost"])

    def test_reset_boundary_and_argon_alias_do_not_mix_samples(self) -> None:
        new_reset = NOW - 60 + 7 * DAY
        self.observe([(NOW - 120, 95, new_reset), (NOW, 80, new_reset)])
        self.observe([(NOW - 120, 90, RESET), (NOW, 80, RESET)], metric="gemini-argon-weekly")
        self.events["worker"] = [NOW - 40, "gemini-pro-orchestrator-g1-pro", 10, 20, 0, 0]
        write(self.tokei / "pricing_overrides.json",
              {"models": {"google/gemini-4-argon": {"in": 4, "out": 20, "cache_read": 0.2}}})
        weekly, argon = self.report()["accounts"][0]["windows"]
        self.assertEqual([[NOW, 80]], weekly["history"])
        self.assertIsNone(weekly["sampleCost"])
        self.assertEqual(30, argon["sampleTokens"])
        self.assertAlmostEqual(0.00044, argon["sampleCost"])

    def test_trace_keeps_seven_days_across_resets_but_cost_uses_current_cycle(self) -> None:
        start = NOW - 7 * DAY
        self.observe([(start-1, 22, NOW-220), (start, 21, NOW-220), (NOW-240, 0, NOW-220),
                      (NOW-160, 100, RESET), (NOW, 90, RESET), (NOW+1, 1, RESET),
                      (NOW-60, -1, RESET), (NOW-50, 105, RESET)])
        self.observe([(NOW-160, 7, RESET)], uid="second", created=142)
        self.observe([(NOW-90, 9, RESET)], created=100)
        self.events["old"] = [NOW-250, MODEL, 20000, 30, 300, 0]
        a, b = self.report(NOW-10)["accounts"]
        current = a["windows"][0]
        self.assertEqual([[start, 21], [NOW-240, 0], [NOW-160, 100], [NOW, 90]], current["trace"])
        self.assertEqual(current["traceBreaks"], [NOW-160])
        self.assertEqual([[NOW-160, 100], [NOW, 90]], current["history"])
        self.assertEqual((10, 1150), (current["sampleDrop"], current["sampleTokens"]))
        self.assertEqual([[NOW-160, 7]], b["windows"][0]["trace"])
        self.assertEqual(b["windows"][0]["traceBreaks"], [])

    def test_expired_pool_still_marks_lower_reading_after_changed_reset(self) -> None:
        self.observe([(NOW-600, 90, NOW-150), (NOW-500, 81, NOW-20),
                      (NOW-400, 79, NOW-20)], metric="gemini-5h")
        pool = self.report()["accounts"][0]["windows"][0]
        self.assertTrue(pool["expired"])
        self.assertEqual(pool["traceBreaks"], [NOW-500])

    def test_expired_5h_trace_survives_more_recent_weekly_refreshes(self) -> None:
        self.observe([(NOW-2*DAY, 40, NOW-DAY), (NOW-2*DAY+5, 35, NOW-DAY)], metric="gemini-5h")
        self.observe([(NOW, 80, RESET)])
        windows = {w["key"]: w for w in self.report()["accounts"][0]["windows"]}
        expired = windows["gemini-5h"]
        self.assertTrue(expired["expired"])
        self.assertIsNone(expired["sampleDrop"])
        self.assertEqual(expired["trace"], [[NOW-2*DAY, 40], [NOW-2*DAY+5, 35]])
        self.assertEqual(windows["gemini-weekly"]["trace"], [[NOW, 80]])

    def test_snapshot_before_reimport_does_not_add_a_previous_accounts_trace(self) -> None:
        with closing(sqlite3.connect(self.cockpit / "antigravity_accounts.sqlite")) as db:
            db.execute("UPDATE summaries SET created_at=? WHERE account_id=?", (NOW-30, USER))
            db.commit()
        write(self.tokei / "provider_quota_cache.json", {"providers": {"antigravity": {"quota": {
            "account": "alice@example.org", "available": True, "updated": NOW-60,
            "windows": [{"id": "antigravity-gemini-weekly", "used_pct": 23.5, "reset": RESET}]}}}})
        self.assertEqual(self.report()["accounts"][0]["windows"], [])

    def test_stable_id_masking_and_cost(self) -> None:
        self.observe([(NOW - 120, 90, RESET), (NOW, 80, RESET)])
        self.observe([(NOW, 1, RESET)], metric="gemini-4-neon")  # model card is not a quota pool
        self.observe([(NOW, 11, RESET)], created=100)  # earlier incarnation of the account
        result = self.report()
        self.assertEqual(2, len(result["accounts"]))
        self.assertFalse(result["unassigned"])
        first, second = result["accounts"]
        self.assertTrue(first["active"])
        self.assertEqual(hashlib.sha256(("antigravity:" + USER).encode()).hexdigest()[:16], first["id"])
        self.assertEqual("ali***@example.org", first["label"])
        self.assertNotIn("alice", json.dumps(result))
        self.assertNotIn(USER, json.dumps(result))
        self.assertEqual(len(first["windows"]), 1)
        window = first["windows"][0]
        self.assertEqual([[NOW - 120, 90], [NOW, 80]], window["history"])
        self.assertEqual(10, window["sampleDrop"])
        self.assertAlmostEqual(0.00185, window["sampleCost"])
        self.assertEqual(1150, window["sampleTokens"])
        self.assertEqual(150, first["models"][0]["output"])
        self.assertEqual([], second["models"])
        self.assertEqual([], second["daily"])
        self.assertEqual([], second["windows"])

    def test_model_charges_reconcile_across_requests_and_exclude_other_dates(self) -> None:
        self.events["second"] = [NOW - 20, MODEL, 200, 50, 0, 50]
        self.events["excluded"] = [NOW - 90, MODEL, 1_000_000, 200, 100, 0]
        result = self.report(NOW - 40)
        account = result["accounts"][0]
        model = account["models"][0]
        fees = model["charges"]
        self.assertEqual(dict(fresh=0.0014, cached=0.00025, output=0.001, savings=0.00075,
                              tiers=[dict(tier="standard", long=False, fallback=False, requests=2,
                                          inputRate=2, cacheRate=0.5, outputRate=4,
                                          fresh=0.0014, cached=0.00025, output=0.001)]), fees)
        self.assertAlmostEqual(model["cost"], fees["fresh"] + fees["cached"] + fees["output"])
        self.assertAlmostEqual(0.00265, model["cost"])
        self.assertAlmostEqual(model["cost"], sum(d["cost"] for d in account["daily"]))
        self.spans.clear()
        self.assertEqual(fees, self.report(NOW - 40)["unassigned"][0]["charges"])

    def test_missing_or_invalid_rate_does_not_fabricate_charges(self) -> None:
        write(self.state / "pricing_overrides.json", {"models": {
            "google/" + MODEL: {"in": 2, "out": 4},
            "google/gemini-incomplete": {"in": 2, "out": 4, "cache_read": False},
        }})
        self.events["uncached"] = [NOW - 25, "gemini-incomplete", 100, 2, 0, 3]
        self.events["unknown"] = [NOW - 40, "gemini-unlisted", 10, 2, 0, 3]
        rows = {m["model"]: m for m in self.report()["accounts"][0]["models"]}
        self.assertTrue(all("charges" not in m for m in rows.values()))
        self.assertIsNone(rows[MODEL]["cost"])
        self.assertIsNone(rows["gemini-unlisted"]["cost"])
        self.assertAlmostEqual(0.00022, rows["gemini-incomplete"]["cost"])

    def test_source_and_packaged_price_tables_with_local_override(self) -> None:
        self.events = {"base": [NOW - 30, "gemini-base", 1000, 100, 500, 50],
                       "alias": [NOW - 20, "gemini-alias", 1000, 100, 500, 50]}
        for layout in ("collector", "windows"):
            with self.subTest(layout=layout):
                package = self.home / layout / layout
                bundled = package if layout == "collector" else package.parent
                write(bundled / "pricing.json", {"models": {
                    "google/gemini-base": {"in": 7, "out": 8, "cache_read": 1},
                    "google/gemini-synthetic": {"in": 10, "out": 11, "cache_read": 9},
                }})
                write(bundled / "pricing_overrides.json", {
                    "models": {"google/gemini-synthetic": {"in": 2, "cache_read": 3, "out": 4}},
                    "aliases": {"gemini-alias": "google/gemini-synthetic"}})
                with patch("windows.account_antigravity.__file__", str(package / "account_antigravity.py")):
                    rows = {m["model"]: m for m in self.report()["accounts"][0]["models"]}
                    self.assertEqual(7, rows["gemini-base"]["charges"]["tiers"][0]["inputRate"])
                    fees = rows["gemini-alias"]["charges"]
                    self.assertEqual(3, fees["tiers"][0]["cacheRate"])
                    self.assertAlmostEqual(-0.0005, fees["savings"])
                    self.assertAlmostEqual(0.0031, rows["gemini-alias"]["cost"])
                    local = self.state / "pricing_overrides.json"
                    write(local, {"models": {"google/gemini-synthetic": {"in": 6, "cache_read": 0, "out": 1}}})
                    rows = {m["model"]: m for m in self.report()["accounts"][0]["models"]}
                    self.assertAlmostEqual(0.00315, rows["gemini-alias"]["cost"])
                    self.assertEqual(0, rows["gemini-alias"]["charges"]["cached"])
                    local.unlink()

    def test_daily_and_hourly_costs_keep_only_selected_events(self) -> None:
        self.events["unknown"] = [NOW - 30, "gemini-unknown", 12, 10, 2, 3]
        self.events["older"] = [NOW - 80, MODEL, 10000, 20000, 5000, 100]
        stamp = datetime.fromtimestamp(NOW - 30)
        result = self.report(NOW - 40)
        expected = dict(day=stamp.date().isoformat(), tokens=1175, requests=2, cost=0.00185, unknown=1)
        self.assertEqual(result["accounts"][0]["daily"], [expected])
        hourly = collect(self.home, NOW, NOW - 40, hourly=True)
        self.assertEqual(hourly["accounts"][0]["daily"],
                         [dict(expected, day=stamp.isoformat(timespec="hours"))])
        self.spans = []
        unowned = self.report(NOW - 40)
        self.assertEqual(unowned["unassignedDaily"], [expected])
        self.assertFalse(any(a["daily"] for a in unowned["accounts"]))

    def test_unknown_and_conflicting_accounts_remain_unassigned(self) -> None:
        self.observe([(NOW - 120, 90, RESET), (NOW, 80, RESET)])
        self.spans.append(dict(self.spans[0], account_id="second"))
        for spans in (self.spans, [], [dict(self.spans[0], to=(NOW - 30) * 1000 + 900)]):
            self.spans = spans
            result = self.report()
            self.assertEqual(1, result["unassigned"][0]["requests"])
            self.assertTrue(all(not a["models"] for a in result["accounts"]))
            self.assertIsNone(result["accounts"][0]["windows"][0]["sampleCost"])

    def test_refill_rounding_noise_and_unknown_price(self) -> None:
        self.observe([(NOW - 400, 40, RESET), (NOW - 300, 20, RESET), (NOW - 180, 95, RESET),
                      (NOW - 100, 94, RESET), (NOW - 60, 95, RESET), (NOW, 80, RESET)])
        self.events["before"] = [NOW - 330, MODEL, 9999, 0, 0, 0]
        window = self.report()["accounts"][0]["windows"][0]
        self.assertEqual((15, 1150), (window["sampleDrop"], window["sampleTokens"]))
        self.events["unpriced"] = [NOW - 45, "gemini-unknown", 2, 3, 0, 1]
        record = self.report()["accounts"][0]
        self.assertIsNone(record["windows"][0]["sampleCost"])
        self.assertIsNone(record["models"][-1]["cost"])

    def test_precise_native_update_after_integer_rounding_preserves_the_cycle(self):
        from windows.account_antigravity import _window
        end = NOW + 2400
        points = {NOW - 300: (99, end), NOW - 200: (57, end), NOW - 100: (58, end), NOW: (58.38, end)}
        events = [(NOW - 225, MODEL, 400, 0, 100, 12.0)]
        origins = {NOW: "antigravity-local"}
        def check():
            return _window("gemini-5h", points, NOW, events, [], False, origins)
        self.assertAlmostEqual(check()["sampleDrop"], 40.62)
        self.assertEqual(check()["sampleCost"], 12.0)
        self.assertEqual(check()["remaining"], 58.38)
        points[NOW] = (59.1, end)
        self.assertIsNone(check()["sampleDrop"])
        points[NOW] = (58.38, end + 601)
        self.assertIsNone(check()["sampleDrop"])
        points[NOW] = (58.38, end)
        origins[NOW - 200] = "agy-cli"
        self.assertIsNone(check()["sampleDrop"])

    def test_distinct_quota_pools_and_filter(self) -> None:
        for metric in ("gemini-weekly", "gemini-argon-wtu-weekly", "3p-weekly"):
            self.observe([(NOW - 120, 90, RESET), (NOW, 80, RESET)], metric=metric)
        self.events["argon"] = [NOW - 50, "gemini-4-argon-trial", 100, 10, 50, 10]
        write(self.tokei / "pricing_overrides.json",
              {"models": {"google/gemini-4-argon": {"in": 4, "out": 20, "cache_read": 0.2}}})
        record = self.report(NOW - 40)["accounts"][0]
        self.assertEqual([MODEL], [m["model"] for m in record["models"]])
        self.assertEqual([1150, 120, 0], [w["sampleTokens"] for w in record["windows"]])
        self.assertIsNone(record["windows"][2]["sampleCost"])

    def test_local_quota_and_stale_remain_distinct(self) -> None:
        self.observe([(NOW - 12 * DAY, 15, NOW - 8 * DAY)], uid="second", created=142)
        write(self.tokei / "provider_quota_cache.json", {"providers": {"antigravity": {"quota": {
            "entries": [{"quota": {"account": "Alice@example.org", "plan": "Google AI Pro",
                                   "available": True, "updated": NOW, "windows": [
                                       {"id": "antigravity-gemini-weekly", "used_pct": 23.5,
                                        "reset": RESET}]}}]}}}})
        first, second = self.report()["accounts"]
        self.assertEqual("Google AI Pro", first["plan"])
        self.assertEqual(76.5, first["windows"][0]["remaining"])
        self.assertEqual(NOW - 8 * DAY, second["windows"][0]["resetAt"])
        self.assertEqual(second["windows"][0]["trace"], [])
        self.assertIn("过期", second["windows"][0]["reason"])
        self.assertTrue(second["windows"][0]["expired"])

    def test_merge_build_ledgers_by_event_identity_and_ignore_corrupt_replacement(self) -> None:
        self.events["previous"] = [NOW - 120, MODEL, 20, 3, 0, 0]
        self.report()
        path = self.home / ".tokei-accounts" / "antigravity_quota_usage.json"
        write(path, {"events": {"event": [NOW - 30, MODEL, 60, 1, 0, 0],
                                "new": [NOW - 20, MODEL, 100, 1, 0, 0]}})
        os.utime(path, (NOW, NOW))
        os.utime(self.tokei / path.name, (NOW - 1, NOW - 1))
        result = collect(self.home, NOW, START)
        rec = result["accounts"][0]["models"][0]
        self.assertEqual((2, 80), (rec["requests"], rec["input"]))
        self.assertEqual(100, result["unassigned"][0]["input"])
        self.assertEqual(2, sum(d["requests"] for d in result["accounts"][0]["daily"]))
        self.assertEqual(84, sum(d["tokens"] for d in result["accounts"][0]["daily"]))
        self.assertEqual(101, sum(d["tokens"] for d in result["unassignedDaily"]))
        path.write_text("{", encoding="utf8")
        fallback = collect(self.home, NOW, START)
        self.assertEqual(1020, fallback["accounts"][0]["models"][0]["input"])
        self.assertTrue(fallback["warnings"])

    def test_missing_source_does_not_infer_owner_or_create_database(self) -> None:
        self.report()
        manifest = self.tokei / "cache" / "scan_cache.d" / "manifest.json"
        write(manifest, {"shards": {"gemini": "../other-file.json"}})
        result = collect(self.home, NOW, START)
        self.assertEqual(1, result["unassigned"][0]["requests"])
        untouched = self.home / "no-data"
        self.assertFalse(collect(untouched, NOW, START)["accounts"])
        self.assertFalse(untouched.exists())


if __name__ == "__main__":
    unittest.main()
