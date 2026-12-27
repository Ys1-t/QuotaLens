"""Subscription view tests using synthetic usage only."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_usage as account
    from account_identity import AccountIndex
finally:
    sys.path.pop(0)

NOW = 1_790_000_000


def event(at, cost=40, model="gpt-X"):
    return account.Event(at, "__default__", "same-project-and-thread", model, 100, 80, 20, cost=cost)


class AccountUsageTests(unittest.TestCase):
    def test_native_plan_aliases_and_local_plan_have_one_identity(self):
        for name in ("Pro 100", "ChatGPT Pro_100 Plan", "prolite"):
            self.assertEqual(account.plan_key(name), "prolite")
        for malformed in (None, 7, [], {}):
            self.assertEqual(account.plan_key(malformed), "")
        self.assertNotEqual(account.plan_key("Pro"), account.plan_key("Pro 100"))

    def test_reversed_jump_is_visible_but_not_a_sixty_eight_point_charge(self):
        conflict = [(NOW-250, 32, None), (NOW-180, 100, None), (NOW-120, 32, None)]
        pool = account.window_stats("weekly", conflict, [event(NOW-150, 12)], NOW)
        self.assertEqual(len(pool["trace"]), 3)
        self.assertIsNone(pool["sampleDrop"])
        self.assertEqual(pool["skipped"], 1)
        settled = account.window_stats("weekly", conflict + [(NOW, 29, None)],
                                       [event(NOW-150, 12), event(NOW-60, 3)], NOW)
        self.assertEqual((settled["sampleDrop"], settled["sampleCost"]), (3, 3))

    def test_reversal_across_a_confirmed_reset_keeps_only_new_cycle_usage(self):
        reset = NOW-180
        for key, (_, duration) in account.WINDOWS.items():
            with self.subTest(key=key):
                readings = [(reset-10, 32, reset), (reset+1, 100, reset+duration),
                            (NOW-10, 32, reset+duration)]
                manual = event(NOW-100, 20)
                manual.manual = True
                batch = [event(reset-5, None), manual]
                pool = account.window_stats(key, readings, batch, NOW, [reset-6])
                self.assertEqual((pool["sampleDrop"], pool["sampleCost"], pool["skipped"]), (68, 20, 0))
                self.assertEqual((pool["manualCount"], pool["sampleTokens"]), (1, 120))
                self.assertEqual(pool["history"], [[reset+1, 100], [NOW-10, 32]])
                for incomplete, unknown in ((batch + [event(NOW-50, None)], []), (batch, [NOW-50])):
                    blocked = account.window_stats(key, readings, incomplete, NOW, unknown)
                    self.assertIsNone(blocked["sampleCost"])
                    self.assertEqual((blocked["manualCount"], blocked["skipped"]), (0, 1))
                same_cycle = [(reset-10, 32, reset+duration), *readings[1:]]
                same = account.window_stats(key, same_cycle, batch, NOW)
                self.assertIsNone(same["sampleCost"])

    def test_trace_crosses_resets_but_calibration_and_history_do_not(self):
        start = NOW - 7 * account.DAY
        raw = [(NOW, 80, NOW+100), (NOW-90, 100, NOW+100),
               (NOW-100, 0, NOW-95), (start, 43, start+100),
               (NOW-90, 98, None), (NOW-190, 30, NOW-95),
               (start-1, 65, None), (NOW+1, 99, None), (NOW-30, 105, None),
               (NOW-29, -1, None), (NOW-28, float("nan"), None), (NOW-27, True, None)]
        pool = account.window_stats("short", raw, [event(NOW-180, 100), event(NOW-80, 5)], NOW)
        self.assertEqual(pool["trace"], [[start, 43], [NOW-190, 30], [NOW-100, 0], [NOW-90, 100], [NOW, 80]])
        self.assertEqual(pool["history"], [[NOW-90, 100], [NOW, 80]])
        self.assertEqual((pool["sampleDrop"], pool["sampleCost"]), (20, 5))

    def test_expired_and_sparse_trace_never_synthesizes_today(self):
        for samples, expected in [
                ([(NOW-60, 70, NOW-60)], [[NOW-60, 70]]),
                ([(NOW-account.DAY, 30, None)], [[NOW-account.DAY, 30]]),
                ([(NOW-8*account.DAY, 40, None)], [])]:
            pool = account.window_stats("short", samples, [], NOW)
            self.assertTrue(pool["expired"])
            self.assertEqual(pool["trace"], expected)
            self.assertIsNone(pool["sampleCost"])
        empty = account.window_stats("weekly", [(NOW+1, 1, None)], [], NOW)
        self.assertEqual(empty["trace"], [])
        self.assertIsNone(empty["remaining"])

    def test_trace_budget_uses_only_real_points_and_keeps_sides_of_a_reset(self):
        # More changes than the payload budget permits; most are single-point drops.
        raw = [(NOW-999+i, 100 - (i % 101), None) for i in range(1000)]
        pool = account.window_stats("short", raw, [], NOW)
        trace = pool["trace"]
        self.assertLessEqual(len(trace), 256)
        self.assertEqual([trace[0], trace[-1]], [list(raw[0][:2]), list(raw[-1][:2])])
        self.assertEqual(sorted({at for at, _ in trace}), [at for at, _ in trace])
        self.assertTrue({tuple(p) for p in trace} <= {r[:2] for r in raw})
        for i in range(101, len(raw), 101):
            self.assertIn(list(raw[i-1][:2]), trace)
            self.assertIn(list(raw[i][:2]), trace)
        self.assertEqual(pool["traceBreaks"], [])  # percentage jumps alone do not establish reset times

    def test_dense_quiet_windows_have_recent_samples_on_every_time_scale(self):
        raw = [(NOW - i * 60, 70, None) for i in range(7 * 24 * 60, -1, -1)]
        trace = account.window_stats("weekly", raw, [], NOW)["trace"]
        self.assertLessEqual(len(trace), 256)
        for hours in (1, 6, 24, 168):
            self.assertIn([NOW - hours * 3600, 70], trace)
            self.assertGreaterEqual(sum(t >= NOW - hours * 3600 for t, value in trace), 7)

    def test_trace_breaks_follow_deadlines_across_missing_readings_and_lower_values(self):
        raw = [(NOW-500, 91, NOW-250), (NOW-400, 82, None),
               (NOW-250, 69, None), (NOW-220, 60, None), (NOW-180, 59, NOW+300),
               (NOW-160, 56, NOW+400), (NOW-140, 50, NOW+1200), (NOW-80, 90, None)]
        pool = account.window_stats("short", raw, [], NOW)
        self.assertEqual(pool["traceBreaks"], [NOW-250, NOW-140])
        self.assertEqual(pool["trace"], [list(row[:2]) for row in raw])

    def test_trace_breaks_are_remapped_after_downsampling(self):
        raw = [(NOW-999+i, 90 if i < 491 else 70,
                NOW-509 if i == 0 else None) for i in range(1000)]
        pool = account.window_stats("short", raw, [], NOW)
        self.assertEqual(pool["traceBreaks"], [NOW-509])
        self.assertIn([NOW-509, 90], pool["trace"])
        # More explicit boundaries than the point budget. Every kept pair
        # straddles at least one deadline, even if intermediate points were dropped.
        dense = [(NOW-999+i, 50, NOW-998+i) for i in range(1000)]
        pool = account.window_stats("short", dense, [], NOW)
        self.assertLessEqual(len(pool["trace"]), 256)
        self.assertEqual(pool["traceBreaks"], [p[0] for p in pool["trace"][1:]])

    def test_trace_does_not_merge_identities_or_revert_subsecond_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            db = sqlite3.connect(path / "codex-quota-history-v1.sqlite")
            db.execute("CREATE TABLE quota_samples(account_id, identity, observed_at, short_remaining, weekly_remaining)")
            db.executemany("INSERT INTO quota_samples VALUES(?,?,?,?,?)", [
                ("A", "old", (NOW-1000)*1000, 30, 40), ("A", "new", (NOW-60)*1000, 90, 60),
                ("A", "new", (NOW-60)*1000+950, 82, 54), ("A", "future", (NOW+2)*1000, 5, 4),
                ("B", "second", (NOW-60)*1000, 3, 8)])
            db.commit()
            db.close()
            groups = account.read_history(path, {"A": {"_created": 1}, "B": {"_created": 1}}, NOW, [])
        for aid, key, expected in [("A", "short", 82), ("A", "weekly", 54), ("B", "short", 3)]:
            self.assertEqual(account.window_stats(key, groups[aid][key], [], NOW)["trace"], [[NOW-60, expected]])

    def test_spend_belongs_only_to_the_matched_interval(self):
        readings = [(NOW - 300, 80, None), (NOW - 170, 80, None), (NOW - 100, 60, None)]
        result = account.window_stats("weekly", readings,
                                      [event(NOW - 301, 100), event(NOW - 280), event(NOW - 80, 55)], NOW)
        self.assertEqual(result["sampleCost"], 40)
        self.assertEqual(result["sampleTokens"], 120)
        self.assertEqual(result["sampleDrop"], 20)
        self.assertEqual(result["remaining"], 60)
        self.assertEqual(result["reason"], "")

    def test_replenishment_reset_gap_and_expiration(self):
        points = [(NOW - 1900, 70, None), (NOW - 1600, 40, None),
                  (NOW - 200, 100, None), (NOW - 100, 90, None)]
        result = account.window_stats("weekly", points, [event(NOW - 1800), event(NOW - 110, 3)], NOW)
        self.assertEqual((result["sampleDrop"], result["sampleCost"]), (10, 3))
        self.assertEqual(len(result["history"]), 2)
        self.assertTrue(account.window_stats("short", points, [], NOW + 19000)["expired"])
        result = account.window_stats("weekly", [(NOW-80, 80, NOW+400), (NOW-20, 60, NOW+1600)],
                                      [event(NOW-50)], NOW)
        self.assertIsNone(result["sampleDrop"])
        result = account.window_stats("short", [(NOW-12000, 80, None), (NOW, 60, None)],
                                      [event(NOW-10)], NOW)
        self.assertEqual(result["skipped"], 1)

    def test_unassigned_and_unpriced_requests_poison_only_their_interval(self):
        points = [(NOW-350, 70, None), (NOW-250, 60, None), (NOW-150, 50, None), (NOW-50, 49, None)]
        result = account.window_stats("weekly", points, [event(NOW-300), event(NOW-200, None),
                                      event(NOW-100, 1.42)], NOW, [NOW-260])
        self.assertEqual(result["sampleCost"], 1.42)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["sampleDrop"], 1)
        self.assertIn("3", result["reason"])

    def test_flat_readings_are_waiting_not_missing_attribution(self):
        readings = [(NOW-200, 80, None), (NOW-100, 80, None)]
        flat = account.window_stats("weekly", readings, [event(NOW-150)], NOW)
        self.assertEqual((flat["sampleCount"], flat["skipped"], flat["sampleCost"]), (0, 0, None))
        self.assertEqual(flat["reason"], "等待同一周期的下一次额度变化")
        readings.append((NOW-10, 75, None))
        no_cost = account.window_stats("weekly", readings, [event(NOW-50, 0)], NOW)
        self.assertEqual((no_cost["skipped"], no_cost["sampleDrop"]), (1, None))
        self.assertIn("缺少", no_cost["reason"])

    def test_account_sampling_is_hashed_and_pruned(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            rows = account.observe(state, NOW - 36 * 86400, "pruned")
            self.assertEqual(len(rows), 1)
            rows = account.observe(state, NOW, "first-secret-id")
            self.assertEqual(rows, [(NOW, account.public_id("first-secret-id"))])
            self.assertEqual(account.observe(state, NOW+1, "first-secret-id"), rows)
            rows = account.observe(state, NOW+2, None)
            self.assertEqual(rows[-1], (NOW+2, ""))
            self.assertNotIn(b"first-secret-id", (state / "account-observations.sqlite").read_bytes())

    def test_plan_alias_and_same_instance_multi_account(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            folder = home / ".cockpit_tools"
            folder.mkdir()
            db = sqlite3.connect(folder / "codex_accounts.sqlite")
            db.execute("CREATE TABLE summaries(account_id, email, plan_type, created_at, source, position)")
            db.executemany("INSERT INTO summaries VALUES(?,?,?,0,0,0)", [
                ("account-a", "secretA@example.org", "chatgptprolite"),
                ("account-b", "secretB@example.org", "plus"),
                ("not-a-sub", "key@example.org", "API_KEY")])
            db.commit()
            db.close()
            db = sqlite3.connect(folder / "codex-quota-history-v1.sqlite")
            db.execute("CREATE TABLE quota_samples(account_id, identity, observed_at, short_remaining, weekly_remaining)")
            db.executemany("INSERT INTO quota_samples VALUES(?,?,?,NULL,?)", [
                ("account-a", "old", (NOW-400)*1000, 100), ("account-a", "new", (NOW-300)*1000, 80),
                ("account-a", "new", (NOW-205)*1000, 60), ("account-b", "b", (NOW-170)*1000, 100),
                ("account-b", "b", (NOW-70)*1000, 92)])
            db.commit()
            db.close()
            identity = AccountIndex(NOW)
            identity.switches["__default__"] = ([NOW-350, NOW-190], ["account-a", "account-b"])
            identity.active_id = "account-b"
            events = [event(NOW-250), event(NOW-190), event(NOW-100), event(NOW-30, model="unknown")]
            hints = [(NOW-205, "same-project-and-thread", {"plan_type": "prolite", "primary": {
                      "resets_at": NOW+10000, "window_minutes": 10080, "used_percent": 40}})]
            core = SimpleNamespace(_normalize=str, _exact_pricing_id=lambda m: m if m == "gpt-X" else None,
                                   _override_alias=str, _codex_is_reserve_model=lambda m:False,
                                   _quota_cost_value=float, _codex_estimated_cost=lambda *args: 40)
            with patch.object(account, "events_and_limits", return_value=(events, hints, "Tokei")):
                result = account.collect_codex(core, home, NOW, NOW-500, identity)
            self.assertEqual(len(result["accounts"]), 2)
            self.assertNotIn("secretA", json.dumps(result))
            self.assertNotIn("account-a", json.dumps(result))
            a,b = result["accounts"]
            self.assertEqual(a["plan"], "Pro 100")
            self.assertEqual(a["windows"][0]["sampleDrop"], 20)
            self.assertEqual(a["windows"][0]["resetAt"], NOW+10000)
            self.assertEqual(b["windows"][0]["sampleDrop"], 8)
            self.assertEqual(b["models"][1]["cost"], None)
            self.assertEqual(result["unassigned"][0]["requests"], 1)
            self.assertEqual(b["models"][0]["cached"], 80)
            self.assertEqual(sum(r["tokens"] for r in a["daily"]), 120)
            self.assertEqual(sum(r["tokens"] for r in b["daily"]), 240)
            self.assertEqual(sum(r["cost"] for r in b["daily"]), 40)
            self.assertEqual(sum(r["unknown"] for r in b["daily"]), 1)
            self.assertEqual(sum(r["requests"] for r in result["unassignedDaily"]), 1)

    def test_local_chart_uses_selected_period_and_deduplicated_events(self):
        # On the first day of a month, "today" and "month" share a start time but not a granularity.
        midnight = int(datetime(2026, 5, 1).timestamp())
        now = midnight + 12 * 3600
        identity = AccountIndex(now)
        identity.active_id = "private"
        identity.switches["__default__"] = ([midnight - 900], ["private"])
        core = SimpleNamespace(_normalize=str, _exact_pricing_id=lambda m: m if m == "gpt-X" else None,
                               _override_alias=str, _codex_is_reserve_model=lambda m: False,
                               _quota_cost_value=float, _codex_estimated_cost=lambda *args: 0.25)
        native = [event(midnight - 1), event(midnight), event(midnight + 3, model="unknown"), event(now)]
        unowned = event(now - 90, model="unknown")
        unowned.instance = "other-instance"

        def rows(*_):
            return {"private": {"id": "masked", "platform": "codex", "_created": 0, "_plan": "pro"}}

        with patch.object(account, "index_for", return_value=identity), \
                patch.object(account, "account_rows", side_effect=rows), \
                patch.object(account, "read_history", return_value={"private": {"weekly": [], "short": []}}), \
                patch.object(account, "tokei_events", return_value=(native, [], False)), \
                patch.object(account, "cockpit_events", return_value=[event(midnight), unowned]), \
                patch.object(account, "collect_antigravity",
                             return_value={"accounts": [], "warnings": [], "unassigned": []}) as other:
            today = account.collect(core, Path("."), now, "today")
            self.assertTrue(other.call_args.kwargs["hourly"])
            month = account.collect(core, Path("."), now, "month")
            self.assertFalse(other.call_args.kwargs["hourly"])
            week = account.collect(core, Path("."), now, "7d")

        self.assertEqual((today["now"], today["since"], today["period"]), (now, midnight, "today"))
        self.assertEqual(today["accounts"][0]["daily"], [
            dict(day="2026-05-01T00", tokens=240, requests=2, cost=0.25, unknown=1),
            dict(day="2026-05-01T12", tokens=120, requests=1, cost=0.25, unknown=0),
        ])
        self.assertEqual(today["unassigned"][0]["daily"], [
            dict(day="2026-05-01T11", tokens=120, requests=1, cost=0.0, unknown=1),
        ])
        self.assertEqual(month["accounts"][0]["daily"], [
            dict(day="2026-05-01", tokens=360, requests=3, cost=0.50, unknown=1),
        ])
        self.assertEqual([r["day"] for r in week["accounts"][0]["daily"]], ["2026-04-30", "2026-05-01"])
        for owner in today["accounts"] + today["unassigned"]:
            self.assertEqual(sum(r["tokens"] for r in owner["daily"]),
                             sum(m["input"] + m["output"] for m in owner["models"]))
            self.assertEqual(sum(r["requests"] for r in owner["daily"]),
                             sum(m["requests"] for m in owner["models"]))
        self.assertNotIn("private", json.dumps(today))

    def test_period_boundaries(self):
        now = int(datetime(2026, 5, 4, 14, 32).timestamp())
        self.assertEqual(datetime.fromtimestamp(account.period_start("month", now)), datetime(2026,5,1))
        self.assertEqual(datetime.fromtimestamp(account.period_start("7d", now)), datetime(2026,4,28))

    def test_duplicate_sources_do_not_double_count(self):
        a = event(NOW-100)
        b = event(NOW-100)
        c = event(NOW-99)
        c.instance = "secondary"
        with patch.object(account, "tokei_events", return_value=([a], [], False)), \
             patch.object(account, "cockpit_events", return_value=[b, c]):
            rows, _, source = account.events_and_limits(None, Path("."), NOW-200, NOW, [])
        self.assertEqual(len(rows), 2)
        self.assertIs(rows[0], a)
        self.assertIn("Tokei", source)


class StandaloneReportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "windows"), *sys.path]))
        import account_antigravity as ag
        import quota_clients
        import quota_local as local
        self.ag, self.local = ag, local
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(quota_clients, "executable", return_value=None))
        self.enterContext(patch.object(ag, "_prices", return_value=({}, {})))
        self.state = self.home / "ledger"
        self.db = self.enterContext(local.ledger(self.home, self.state, NOW))

    def report(self):
        return account.collect(SimpleNamespace(), self.home, NOW, "today", self.state, db=self.db)

    def core(self, rows):
        base = str(self.home / "scan_cache.json")
        entry = {"event_count": len(rows), "canonical": True, "session_id": "same-session"}
        return SimpleNamespace(HOME=str(self.home), _SCAN_CACHE_FILE=base,
                               _scan_shard_dir=lambda: self.home, _SCAN_SHARD_MANIFEST="manifest.json",
                               _SCAN_CACHE_VERSION=3, _load_json=lambda *_: {
                                   "format": 1, "meta": {"v": 3}, "shards": {"codex": ["synthetic"]}},
                               _read_scan_shards=lambda *_, **kwargs: {"path": entry}, entry=entry,
                               _codex_quota_rows=lambda *_: rows, _iso_to_epoch=lambda x: x,
                               _normalize=str, _exact_pricing_id=str, _override_alias=str,
                               _codex_is_reserve_model=lambda _: False, _quota_cost_value=float,
                               _codex_estimated_cost=lambda model, inp, *_: inp / 100)

    def test_entire_unreadable_segment_never_looks_like_a_successful_empty_day(self):
        for failed_where in ("_codex_quota_rows", "_read_scan_shards"):
            with self.subTest(failed_where=failed_where):
                core = self.core([[NOW] + [0]*11])
                with patch.object(core, failed_where, side_effect=OSError("untrusted details")):
                    warnings = []
                    rows, _, damaged = account.tokei_events(core, NOW-100, NOW, warnings)
                    self.assertTrue(damaged)
                    self.assertEqual(rows, [])
                    self.assertEqual(len(warnings), 1)
                    self.assertNotIn("untrusted details", repr(warnings))
                    report = account.collect(core, self.home, NOW, "today", self.state, db=self.db)
                    self.assertEqual(report["incomplete"], ["codex"])

    def test_same_session_switch_keeps_backfilled_group_spend_out_of_both_subscriptions(self):
        import quota_timeline as timeline
        # All synthetic observations below must postdate migration.
        self.db.execute("UPDATE quota_timeline_meta SET cutoff=?", (NOW-1000,))
        a, b = "a"*16, "b"*16
        for aid, points in ((a, [(300, 100), (235, 95), (180, 92)]), (b, [(170, 100), (40, 90)])):
            self.local.register(self.db, "codex", aid=aid, label="fixture", plan="plus")
            for ago, remaining in points:
                timeline.sample(self.db, NOW-ago, aid)
                self.local.put(self.db, aid, "weekly", NOW-ago, remaining, NOW+900, "codex-cli")

        def row(ago, inp, route=None):
            return [NOW-ago, "", 0, 0, 0, 0, inp, 0, 10, 0, None, "served", ago, 0, 0, "standard", route]

        core = self.core([row(275, 100), row(200, 900, "group/private-route"), row(130, 200)])
        report = account.collect(core, self.home, NOW, "7d", self.state, db=self.db)
        accounts = {a["id"]: a for a in report["accounts"]}
        for aid, amount, drop, skipped in ((a, 1, 5, 1), (b, 2, 10, 0)):
            pool = accounts[aid]["windows"][0]
            self.assertEqual((pool["sampleCost"], pool["sampleDrop"], pool["skipped"]), (amount, drop, skipped))
            self.assertEqual(accounts[aid]["models"][0]["cost"], amount)
        extra = report["unassigned"][0]
        self.assertEqual(extra["reasons"], {"非订阅路由": 1})
        self.assertEqual((extra["models"][0]["model"], extra["models"][0]["cost"]), ("served", 9))
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 2)
        self.assertNotIn("private-route", repr(report))

    def test_older_alternate_cache_probes_recent_days_and_keeps_quota_hints(self):
        start = NOW - 30*account.DAY
        stamp = NOW - 3600
        folder = self.home / ".tokei" / "cache"
        folder.mkdir(parents=True)
        def row(at):
            return [at, "", 0, 0, 0, 0, 15, 2, 1, 0, None, "served"]
        core = self.core([row(stamp)])
        primary = core._SCAN_CACHE_FILE
        last_day = datetime.fromtimestamp(stamp,timezone.utc).date().isoformat()
        old_day = datetime.fromtimestamp(start,timezone.utc).date().isoformat()
        fallback = {"canonical":True, "session_id":"secondary", "event_count":2,
                    "limits_ts":stamp+20, "limits":{"limit_id":"codex"},
                    "last_event_ts":stamp-100, "quota_index":{"count":2,"days":[old_day,last_day],
                    "bounds":{old_day:[0,0,1],last_day:[1,10,2]}}}
        def shards(*args,**kwargs):
            return {"p":core.entry} if core._SCAN_CACHE_FILE == primary else {"q":fallback}
        core._read_scan_shards=shards
        for last in (stamp-1,stamp,stamp+1,NOW+1):
            with self.subTest(last=last):
                reads = []
                def collect(path,entry,days):
                    if path == "p":
                        return [row(stamp)]
                    reads.append(days)
                    return ([row(start)] if old_day in days else []) + [row(last)]
                core._codex_quota_rows = collect
                events,hints,damaged = account.tokei_events(core,start,NOW,[])
                self.assertFalse(damaged)
                self.assertEqual(hints,[(stamp+20,"secondary",{"limit_id":"codex"})])
                self.assertNotIn(old_day,reads[0])
                self.assertIn(last_day,reads[0])
                if stamp < last <= NOW:
                    self.assertEqual([e.at for e in events],[start,last])
                    self.assertIn(old_day,reads[1])
                else:
                    self.assertEqual([e.at for e in events],[stamp])
                    self.assertEqual(len(reads),1)
                self.assertEqual(core._SCAN_CACHE_FILE,primary)

    def test_verified_calendar_index_only_narrows_io_and_epochs_still_filter_rows(self):
        start = NOW - account.WEEK
        first = datetime.fromtimestamp(start, timezone.utc).date()
        early = (first-timedelta(days=1)).isoformat()
        late = (datetime.fromtimestamp(NOW, timezone.utc).date()+timedelta(days=1)).isoformat()
        old = (first-timedelta(days=60)).isoformat()
        rows = [[stamp, "", 0, 0, 0, 0, 100, 0, 10, 0, None, "served"]
                for stamp in (start-1, start, NOW, NOW+1)]
        core = self.core(rows)
        index = core.entry["quota_index"] = {"count": 4, "days": [old, early, late],
                                            "bounds": {old: [0, 0, 1], early: [1, 10, 2], late: [2, 20, 4]}}
        with patch.object(core, "_codex_quota_rows", return_value=rows) as read:
            events, _, _ = account.tokei_events(core, start, NOW, [])
            self.assertEqual([e.at for e in events], [start, NOW])
            wanted = read.call_args.args[2]
            self.assertTrue(early in wanted and late in wanted and old not in wanted)
            for invalid in (None, {}, {**index, "count": 3}, {**index, "bounds": {}}, {**index, "days": []}):
                core.entry["quota_index"] = invalid
                account.tokei_events(core, start, NOW, [])
                self.assertIsNone(read.call_args.args[2])

    def test_codex_report_reprices_unchanged_events_and_checks_each_breakdown(self):
        rows = [[NOW-i, "", 0, 0, 0, 0, 100, 20, 10, 0, None, "served", i, 0, 0, "fast"]
                for i in range(10, 110)]
        core = self.core(rows)
        price = {"in": 3, "cache_read": 1, "out": 8}
        core._codex_service_tier = str
        core._codex_rate = lambda *_: (price, False, False, 10000)
        core._codex_token_cost = lambda p, inp, cached, out: (
            (inp-cached)*p["in"] + cached*p["cache_read"] + out*p["out"])/1e6

        def result():
            return account.collect(core, self.home, NOW, "7d", self.state, db=self.db)["unassigned"][0]["models"][0]

        first = result()
        self.assertAlmostEqual(first["cost"], 0.034)
        self.assertIsNotNone(first["charges"])
        price = {field: 2*value for field, value in price.items()}
        second = result()
        self.assertAlmostEqual(second["cost"], 0.068)
        self.assertIsNotNone(second["charges"])
        rows[5][6] += 1
        actual = core._codex_token_cost
        core._codex_token_cost = lambda p, n, c, o: actual(p, n, c, o) + (1 if n == 101 else 0)
        self.assertIsNone(result()["charges"])

    def test_external_scans_allow_another_writer_and_ledger_updates_roll_back(self):
        other = sqlite3.connect(self.state / self.local.NAME, timeout=0)
        self.addCleanup(other.close)
        seen = []

        def scan(name):
            self.assertFalse(self.db.in_transaction)
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            seen.append(name)
            return ([], [], False) if name == "codex" else ({}, {}, {})

        with patch.object(account, "tokei_events", side_effect=lambda *_: scan("codex")), \
                patch.object(self.ag, "_ledgers", side_effect=lambda *_: scan("ag")):
            self.report()
        self.assertCountEqual(seen, ["codex", "ag"])
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.local.setting(self.db, "purged"), NOW)
        self.db.rollback()
        self.assertEqual(self.local.setting(self.db, "purged"), 0)
        self.db.execute("BEGIN IMMEDIATE")
        self.local.set_value(self.db, "caller_marker", 1)
        with patch.object(account, "tokei_events", return_value=([], [], False)):
            self.report()
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.local.setting(self.db, "caller_marker"), 0)

    def test_first_monthly_drop_during_scan_extends_period_without_losing_the_new_reading(self):
        aid = "a"*16
        with self.db:
            self.local.register(self.db, "codex", aid=aid, label="example", plan="free")
            self.local.put(self.db, aid, "30d", NOW-100, 90, NOW+500, "codex-cli")
        other = sqlite3.connect(self.state / self.local.NAME, timeout=0)
        self.addCleanup(other.close)
        starts = []

        def scan(core, start, now, warnings):
            starts.append(start)
            if len(starts) == 1:
                with other:
                    self.local.put(other, aid, "30d", NOW-60, 80, NOW+500, "codex-cli")
            return [], [], False

        with patch.object(account, "tokei_events", side_effect=scan):
            report = self.report()
        self.assertEqual(starts, [NOW - account.WEEK, NOW - 30*account.DAY])
        self.assertEqual(report["accounts"][0]["windows"][0]["remaining"], 80)

    def test_unreadable_usage_files_keep_both_accounts_and_their_quota_readings(self):
        with self.db:
            for platform, aid, key in (("codex", "a"*16, "weekly"), ("antigravity", "b"*16, "gemini-weekly")):
                self.local.register(self.db, platform, aid=aid, label="example", plan="plus")
                self.local.put(self.db, aid, key, NOW-100, 90, NOW+500, "imported")
        with patch.object(account, "tokei_events", side_effect=sqlite3.OperationalError("fixture")), \
                patch.object(self.ag, "_ledgers", side_effect=IndexError("fixture")):
            report = self.report()
        self.assertEqual([(a["platform"], a["windows"][0]["remaining"]) for a in report["accounts"]],
                         [("codex", 90), ("antigravity", 90)])
        self.assertTrue(all(not a["models"] for a in report["accounts"]))
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual(report["incomplete"], ["codex","antigravity"])
        self.assertNotIn("fixture", repr(report))


class CodexChargeTests(unittest.TestCase):
    def test_real_rate_selection_and_estimate_with_synthetic_prices(self):
        # Import the stock collector under an isolated home; never use local rollouts or pricing caches.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp,
                TOKEI_CACHE_DIR=tmp, TOKEI_AUTO_PRICING="0", TOKEI_HOST=""):
            script = Path(__file__).resolve().parents[1] / "usage.30s.py"
            spec = importlib.util.spec_from_file_location("tokei_charge_fixture", script)
            core = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(core)
            model = "openai/gpt-5.5"
            standard = {"in": 2, "cache_read": 0.5, "out": 8}
            core._OVERRIDES = {}
            core._OV_MODELS = {model: standard}
            core._OFFICIAL_PRICING_DB = {model: {
                **standard, "long_context": {"threshold": 100, "in": 4, "cache_read": 1, "out": 12},
                "service_tiers": {"fast": {"in": 4, "cache_read": 1, "out": 16}},
            }}
            identity = AccountIndex(NOW)
            identity.switches["__default__"] = ([NOW-250], ["private-owner"])
            rows = {"private-owner": {"id": "masked", "_created": 0, "_plan": "plus"}}
            events = [
                account.Event(NOW-400, account.DEFAULT, "secret", model, 10, 5, 3),
                account.Event(NOW-200, account.DEFAULT, "secret", model, 100, 80, 20, "priority"),
                account.Event(NOW-150, account.DEFAULT, "secret", model, 100, 80, 20, "fast"),
                account.Event(NOW-130, account.DEFAULT, "secret", model, 101, 90, 15, "priority"),
                account.Event(NOW-70, account.DEFAULT, "secret", model, 100, 20, 30, "default"),
                event(NOW-50, model="not-a-catalog-model"),
            ]
            with patch.object(account, "account_rows", return_value=rows), \
                    patch.object(account, "events_and_limits", return_value=(events, [], "Tokei")):
                result = account.collect_codex(core, Path(tmp), NOW, NOW-500, identity)
        owner = result["accounts"][0]
        priced, missing = owner["models"]
        self.assertIsNone(missing["cost"])
        self.assertIsNone(missing["charges"])
        self.assertAlmostEqual(priced["cost"], 1684 / 1e6)
        self.assertAlmostEqual(sum(d["cost"] for d in owner["daily"]), priced["cost"])
        self.assertEqual(sum(d["unknown"] for d in owner["daily"]), 1)
        split = priced["charges"]
        self.assertEqual(set(split), {"fresh", "cached", "output", "savings", "tiers"})
        for key, micros in (("fresh", 364), ("cached", 260), ("output", 1060), ("savings", 780)):
            self.assertAlmostEqual(split[key], micros / 1e6)
        tiers = {(row["tier"], row["long"]): row for row in split["tiers"]}
        self.assertEqual(len(tiers), 3)
        self.assertEqual(tiers["fast", False]["requests"], 2)
        self.assertFalse(tiers["fast", False]["fallback"])
        self.assertTrue(tiers["fast", True]["fallback"])
        self.assertEqual(tiers["fast", True]["outputRate"], 12)
        self.assertEqual(tiers["standard", False]["cacheRate"], 0.5)
        self.assertEqual(tiers["standard", False]["inputRate"], 2)
        for key in ("fresh", "cached", "output"):
            self.assertAlmostEqual(split[key], sum(t[key] for t in split["tiers"]))
        self.assertEqual(result["unassigned"][0]["charges"]["tiers"][0]["tier"], "unknown")
        serialized = json.dumps(result, allow_nan=False)
        for hidden in ("private-owner", "secret", "_groups", "priority"):
            self.assertNotIn(hidden, serialized)

    def test_distinct_prices_in_same_tier_and_negative_cache_savings(self):
        bucket = {}
        for rate in (3, 5):
            core = SimpleNamespace(_codex_service_tier=lambda _: "ultrafast",
                                   _codex_rate=lambda *_: ({"in": 2, "out": 8, "cache_read": rate},
                                                           False, False, 100))
            account.model_add(bucket, event(NOW, (20 * 2 + 80 * rate + 20 * 8) / 1e6), core)
        row = account.ordered_models(bucket)[0]
        charges = row["charges"]
        self.assertEqual(len(charges["tiers"]), 2)
        self.assertAlmostEqual(charges["savings"], -320 / 1e6)
        self.assertAlmostEqual(row["cost"], charges["fresh"] + charges["cached"] + charges["output"])

    def test_incomplete_or_inconsistent_rates_never_publish_a_partial_breakdown(self):
        valid = {"in": 2, "cache_read": 1, "out": 8}
        for bad in ({"in": 2, "out": 8}, dict(valid, out=7), dict(valid, cache_read=float("nan")),
                    dict(valid, cache_read=False), dict(valid, out=-8), None):
            with self.subTest(bad=bad):
                prices = iter([valid, bad])
                core = SimpleNamespace(_codex_service_tier=lambda _: "standard",
                                       _codex_rate=lambda *_: (next(prices), False, False, 100))
                bucket = {}
                for at in (NOW - 1, NOW):
                    account.model_add(bucket, event(at, 280 / 1e6), core)
                row = account.ordered_models(bucket)[0]
                self.assertIsNone(row["charges"])
                self.assertAlmostEqual(row["cost"], 560 / 1e6)
                self.assertEqual(row["requests"], 2)


class ManualAccountLinksTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.path = self.state / "account-links.json"
        self.now = int(datetime(2026, 5, 7, 12).timestamp())
        self.midnight = account.period_start("today", self.now)
        self.created = {"first": self.midnight - 2 * account.DAY, "second": self.midnight - account.DAY}
        self.index = AccountIndex(self.now)
        self.history = {}
        self.core = SimpleNamespace(_normalize=str, _exact_pricing_id=lambda m: None if m == "unknown" else m,
                                    _override_alias=str, _codex_is_reserve_model=lambda m: m == "reserve",
                                    _quota_cost_value=float, _codex_estimated_cost=lambda *args: 2)

    @staticmethod
    def rule(owner, start, end):
        return dict(id=account.public_id(owner), start=start, end=end)

    def save(self, *rules):
        self.path.write_text(json.dumps(rules), encoding="utf8")

    def snapshot(self, events, period="today"):
        accounts = {k: {"id": account.public_id(k), "platform": "codex", "_created": v, "_plan": "plus"}
                    for k, v in self.created.items()}
        hist = {k: {"weekly": self.history.get(k, []), "short": []} for k in accounts}
        with patch.object(account, "index_for", return_value=self.index), \
                patch.object(account, "account_rows", return_value=accounts), \
                patch.object(account, "read_history", return_value=hist), \
                patch.object(account, "events_and_limits", return_value=(events, [], "Tokei")), \
                patch.object(account, "collect_antigravity",
                             return_value={"accounts": [], "warnings": [], "unassigned": []}) as other:
            result = account.collect(self.core, self.state, self.now, period, state=self.state)
        self.assertEqual(other.call_args.kwargs["state"], self.state)
        self.assertEqual(len(result["accounts"]), len(self.created))
        return result

    @staticmethod
    def owner(result, name):
        return next(a for a in result["accounts"] if a["id"] == account.public_id(name))

    def test_apply_and_undo_preserve_totals_and_restore_unassigned(self):
        t = self.now - 500
        events = [event(t), event(t+10), event(t+50), event(t+80)]
        self.history["first"] = [(t-10, 80, None), (t+30, 75, None)]
        rule = self.rule("first", t, t+50)
        before = self.snapshot(events)
        self.assertEqual(before["eligible"], [dict(start=t, end=t+81, requests=4)])
        self.assertFalse(self.path.exists())
        self.save(rule)
        after = self.snapshot(events)
        self.assertFalse(after["linksInvalid"])
        self.assertEqual(after["links"], [dict(rule, requests=2)])
        self.assertEqual(after["eligible"], [dict(start=t+50, end=t+81, requests=2)])
        first = self.owner(after, "first")
        self.assertEqual(first["createdAt"], self.created["first"])
        self.assertEqual(first["basis"], "按时段手动归属")
        self.assertEqual(first["daily"][0]["tokens"], 240)
        self.assertEqual(first["models"][0]["requests"], 2)
        pool = first["windows"][0]
        self.assertEqual((pool["sampleCount"], pool["manualCount"], pool["sampleCost"]), (1, 1, 4))
        self.assertEqual(after["unassigned"][0]["daily"][0]["tokens"], 240)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf8")), [rule])
        self.assertNotIn("first", json.dumps(after))
        self.save()
        self.assertEqual(self.snapshot(events), before)
        self.assertTrue(all(not e.manual for e in events))

    def test_slot_usage_is_identical_to_eligible_calls_not_total_unassigned(self):
        t = self.midnight
        events = [event(t-3), event(t), event(t+1, model="unknown"), event(t+2, model="group/relay"),
                  event(t+2, model="ignored"), event(t+3), event(t+4), event(t+5, model="second-model")]
        events[4].instance = "another"
        before = self.snapshot(events, "7d")
        summaries = before["slotUsage"]
        self.assertEqual(set(summaries), {str(t-3), str(t), str(t+3)})
        self.assertEqual(summaries[str(t)], dict(end=t+2, requests=2, tokens=240, cost=None,
                         unknown=1, models=[dict(model="gpt-X", tokens=120), dict(model="unknown", tokens=120)],
                         otherModels=0))
        self.assertEqual(summaries[str(t+3)], dict(end=t+6, requests=3, tokens=360, cost=6,
                         unknown=0, models=[dict(model="gpt-X", tokens=240), dict(model="second-model", tokens=120)],
                         otherModels=0))
        self.save(self.rule("first", t+3, t+6))
        after = self.snapshot(events)
        self.assertEqual(after["slotUsage"], {str(t): summaries[str(t)]})
        self.assertEqual(self.owner(after, "first")["daily"][0]["tokens"], 360)

    def test_only_top_five_slot_models_are_sent_but_all_counts_retained(self):
        t = self.midnight
        row = self.snapshot([event(t+i, model=f"model-{i}") for i in range(8)])["slotUsage"][str(t)]
        self.assertEqual((row["tokens"], row["requests"], row["cost"]), (960, 8, 16))
        self.assertEqual((len(row["models"]), row["otherModels"]), (5, 3))

    def test_rules_cannot_override_evidence_or_capture_other_sources(self):
        t = self.now - 500
        self.created["second"] = t+20
        self.save(self.rule("second", t, t+150))
        # Includes a pre-creation request, one valid manual match, a known
        # owner, an unlisted but known owner, and a conflicting switch.
        self.index.switches["__default__"] = ([t+70, t+95, t+120], ["first", "deleted", None])
        events = [event(t), event(t+20), event(t+25, model="group/relay"), event(t+30),
                  event(t+70), event(t+80), event(t+105), event(t+130)]
        events[3].instance = "other"
        result = self.snapshot(events)
        self.assertEqual(result["links"][0]["requests"], 1)
        self.assertEqual([e.at for e in events if e.manual], [t+20])
        self.assertEqual(self.owner(result, "first")["models"][0]["requests"], 1)
        self.assertEqual(self.owner(result, "second")["models"][0]["requests"], 1)
        self.assertEqual(sum(m["requests"] for m in result["unassigned"][0]["models"]), 6)
        self.assertEqual(result["eligible"], [])
        self.save()
        self.assertEqual(self.snapshot(events)["eligible"], [dict(start=t+20, end=t+21, requests=1),
                                                             dict(start=t, end=t+1, requests=1)])

    def test_current_binding_conflict_protects_unknown_timestamps(self):
        t = self.now - 100
        self.index.conflict = True
        self.save(self.rule("first", t, t+10))
        result = self.snapshot([event(t), event(t+20)])
        self.assertEqual(result["links"][0]["requests"], 0)
        self.assertEqual(result["eligible"], [])
        self.assertEqual(result["unassigned"][0]["models"][0]["requests"], 2)

    def test_manual_link_cannot_capture_a_backfilled_group_request(self):
        t = self.now - 100
        self.save(self.rule("first", t, t+10))
        routed = event(t)
        routed.routed = True
        result = self.snapshot([routed, event(t+1)])
        self.assertFalse(routed.manual)
        self.assertEqual(result["links"][0]["requests"], 1)
        self.assertEqual(result["unassigned"][0]["reasons"], {"非订阅路由": 1})

    def test_only_effective_calibration_samples_are_flagged(self):
        t = self.now - 500
        self.save(self.rule("first", t, t+200))
        self.history["first"] = [(t-5, 90, None), (t+20, 75, None), (t+60, 70, None), (t+120, 67, None)]
        events = [event(t), event(t+10, model="unknown"), event(t+30, model="reserve"),
                  event(t+90), event(t+100, model="group/relay")]
        result = self.snapshot(events)
        pool = self.owner(result, "first")["windows"][0]
        self.assertEqual((pool["manualCount"], pool["sampleCount"], pool["skipped"]), (0, 0, 3))
        self.assertEqual(result["links"][0]["requests"], 4)

    def test_period_counts_and_adjacent_ranges_stay_separate(self):
        t = self.midnight
        old = self.rule("first", t-100, t)
        a = self.rule("first", t, t+30)
        b = self.rule("second", t+30, t+70)
        inactive = self.rule("removed", t+70, t+99)
        self.save(b, old, a, inactive)
        events = [event(t-50), event(t), event(t+30), event(t+40), event(t+70)]
        today = self.snapshot(events)
        self.assertEqual(today["links"], [dict(b, requests=2), dict(old, requests=0),
                                          dict(a, requests=1), dict(inactive, requests=0)])
        self.assertEqual(self.owner(today, "first")["models"][0]["requests"], 1)
        self.assertEqual(self.owner(today, "second")["models"][0]["requests"], 2)
        self.assertEqual(today["eligible"], [])
        self.assertEqual(self.snapshot(events, "7d")["links"][1]["requests"], 1)

    def test_eligible_splits_midnight_idle_and_unused_saved_ranges(self):
        t = self.midnight
        self.save(self.rule("first", t+30, t+70))
        events = [event(t-1), event(t), event(t+20), event(t+90),
                  event(t+90, model="group/relay"), event(t+90), event(t+1890)]
        result = self.snapshot(events, "7d")
        self.assertEqual(result["eligible"], [
            dict(start=t+1890, end=t+1891, requests=1), dict(start=t+90, end=t+91, requests=2),
            dict(start=t, end=t+21, requests=2), dict(start=t-1, end=t, requests=1),
        ])
        self.save()
        self.created["first"] = t - 7 * account.DAY
        result = self.snapshot([event(t - i * 1801) for i in range(120, -1, -1)], "7d")
        self.assertEqual(len(result["eligible"]), 100)
        self.assertEqual(result["eligible"][-1]["start"], t - 99 * 1801)
        self.assertEqual(set(result["slotUsage"]), {str(r["start"]) for r in result["eligible"]})

    def test_invalid_records_are_never_applied_or_rewritten(self):
        t = self.now - 500
        valid = self.rule("first", t, t+60)
        cases = [
            {}, [None], [dict(valid, id="A"*16)], [dict(valid, id="short")],
            [dict(valid, start=False)], [dict(valid, start="0")], [dict(valid, start=-1)],
            [dict(valid, end=t+0.5)], [dict(valid, start=t+60)], [dict(valid, end=self.now+2)],
            [dict(valid, start=t-35*account.DAY)], [dict(valid, requests=1)],
            [valid, self.rule("second", t+59, t+70)],
            [self.rule("first", t+i, t+i+1) for i in range(129)],
        ]
        raw_cases = [json.dumps(case) for case in cases] + [
            "{", '[{"id":"0000000000000000","start":1,"start":2,"end":3}]',
        ]
        for raw in raw_cases:
            with self.subTest(raw=raw[:120]):
                self.path.write_text(raw, encoding="utf8")
                result = self.snapshot([event(t+10)])
                self.assertTrue(result["linksInvalid"])
                self.assertEqual((result["links"], result["eligible"]), ([], []))
                self.assertEqual(result["unassigned"][0]["models"][0]["requests"], 1)
                self.assertEqual(self.path.read_text(encoding="utf8"), raw)
        self.save(self.rule("first", self.now + 1 - 35 * account.DAY, self.now+1))
        self.assertEqual(self.snapshot([event(self.now)])["links"][0]["requests"], 1)
