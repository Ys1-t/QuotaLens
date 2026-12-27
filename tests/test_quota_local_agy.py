"""Synthetic metadata only. No native client, credential files or live accounts."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


NOW = 1_800_000_000
DAY = 86400
MAIL = "alice@example.invalid"
SECOND = "bob@example.invalid"
UID = "synthetic-old-user"
PLATFORM = "antigravity"
KEY = "gemini-weekly"
MODEL = "gemini-4-neon"


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data), encoding="utf8")


def ref(email):
    return sha256(("antigravity-account\0" + email.casefold()).encode()).hexdigest()


def quota(email, at=NOW - 300, pct=80):
    return dict(account=email, account_id=ref(email), plan="Google AI Pro", updated=at, available=True,
                windows=[dict(id="antigravity-" + KEY, used_pct=100 - pct, reset=NOW + DAY)])


class LocalAntigravityTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parent
        imports = patch.object(sys, "path", [str(base.parent / "windows"), *sys.path])
        imports.start()
        self.addCleanup(imports.stop)
        import account_antigravity as ag
        import quota_local as local
        import quota_local_agy as adapter
        import quota_store as old
        self.ag, self.local, self.adapter, self.old = ag, local, adapter, old
        root = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(root.cleanup)
        self.home = Path(root.name)
        self.state = self.home / ".tokei-accounts"
        self.stock = self.home / ".tokei"
        self.legacy = self.home / ".cockpit_tools"
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("BEGIN IMMEDIATE")
        for sql in local._SCHEMA:
            self.db.execute(sql)
        adapter.initialize(self.db)
        self.assertTrue(self.db.in_transaction)

    def snapshots(self, at, roots, *items, directory=None):
        record = {"entries": [{"quota": q} for q in items]}
        if at is not None:
            record["agevidence"] = dict(at=at, roots=roots)
        write((directory or self.state) / "provider_quota_cache.json",
              {"providers": {PLATFORM: {"quota": record}}})

    def events(self, *rows):
        # Each row is (opaque event key, offset from NOW, directory name).
        events, files = {}, {}
        for key, offset, root in rows:
            events[key] = [NOW + offset, MODEL, 1000, 100, 200, 0]
            if root:
                path = str(self.home / ".gemini" / root / "conversations" / "synthetic.db")
                files.setdefault(path, {"rank": 3, "events": []})["events"].append({"response_key": key})
        write(self.state / self.ag.LEDGER, {"version": 2, "events": events})
        directory = self.state / "cache" / "scan_cache.d"
        name = "gemini.1234567890abcdef.json"
        write(directory / "manifest.json", {"shards": {"gemini": name}})
        write(directory / name, files)
        write(self.state / "pricing.json", {"models": {MODEL: {"in": 3, "out": 5, "cache_read": 0.5}}})

    def report(self, at=NOW):
        return self.ag.collect(self.home, at, NOW - DAY, state=self.state, db=self.db)

    def test_migration_cutoff_subscription_retained_models_and_no_legacy_reads_afterwards(self):
        self.legacy.mkdir()
        source = str(self.home / ".gemini" / PLATFORM)
        with closing(sqlite3.connect(self.legacy / "antigravity_accounts.sqlite")) as db, db:
            db.execute("CREATE TABLE summaries(source,account_id,email,plan_type,created_at,subscription_active_until)")
            db.execute("INSERT INTO summaries VALUES(0,?,?,'Ultra',123,?)", (UID, MAIL, NOW + 30 * DAY))
        with closing(sqlite3.connect(self.legacy / "platform-quota-history-v1.sqlite")) as db, db:
            db.execute("""CREATE TABLE quota_observations(
                platform,account_id,account_created_at,metric,observed_at,remaining,reset_at)""")
            for metric, at, pct, reset in [(KEY, NOW - 300, 92, NOW + DAY), (KEY, NOW - 60, 85, NOW + DAY),
                                           ("gemini-5h", NOW - 70 * DAY, 33, NOW - 70 * DAY + 1000),
                                           ("gemini-5h", NOW - 54 * DAY, 17, NOW - 54 * DAY + 1000)]:
                db.execute("INSERT INTO quota_observations VALUES(?,?,?,?,?,?,?)",
                           (PLATFORM, UID, 123, metric, at * 1000, pct, reset * 1000))
        write(self.legacy / "account_usage_attribution.json", {"antigravity:" + source: [
            {"account_id": UID, "from": (NOW - 600) * 1000, "to": (NOW + 9999) * 1000}]})
        first_id = self.old.public_id(PLATFORM, UID)
        direct_id = self.old.public_id(PLATFORM, "local:" + SECOND)
        self.old.save(self.state, dict(platform=PLATFORM, id=direct_id, plan="Plus", label="bo***@example.invalid",
                                       created=0), [dict(key=KEY, remaining=65, observedAt=NOW, resetAt=NOW+DAY)],
                      "agy-cli", NOW)
        self.ag._retain(self.state, NOW, {"forgotten-event": (NOW - 500,)}, {},
                        {"forgotten-event": first_id}, {})
        original = self.state / self.ag.OWNER_DB
        before = original.read_bytes()
        self.assertEqual([], self.adapter.migrate(self.db, self.home, self.state, NOW))
        self.assertTrue(self.db.in_transaction)
        self.events(("forgotten-event", -500, None), ("eligible", -120, PLATFORM), ("boundary", 0, PLATFORM),
                    ("late", 25, PLATFORM))
        def check_path(path):
            if any(name in path.parts for name in (".cockpit_tools", ".antigravity_cockpit",
                                                   self.ag.OWNER_DB, self.old.DB)):
                raise AssertionError("Touched legacy data")
            return original_is_file(path)
        original_is_file = Path.is_file
        with (patch.object(Path, "is_file", check_path),
              patch.object(self.old, "merge", side_effect=AssertionError("legacy merge"))):
            self.assertEqual([], self.adapter.capture(self.db, self.home, NOW + 30))
            result = self.report(NOW + 30)
        accounts = {a["id"]: a for a in result["accounts"]}
        first = accounts[first_id]
        self.assertEqual(NOW + 30 * DAY, first["subscriptionUntil"])
        self.assertFalse(first["active"])
        self.assertEqual(2, first["models"][0]["requests"])
        self.assertEqual(2, result["unassigned"][0]["requests"])
        weekly, old_short = first["windows"]
        self.assertTrue(old_short["expired"])
        self.assertEqual(NOW - 54 * DAY, old_short["observedAt"])
        self.assertEqual(17, old_short["remaining"])
        self.assertEqual([], old_short["trace"])
        self.assertEqual(1, self.db.execute(
            "SELECT count(*) FROM local_readings WHERE id=? AND pool='gemini-5h'", (first_id,)).fetchone()[0])
        self.assertEqual("imported", weekly["source"])
        self.assertEqual(7, weekly["sampleDrop"])
        self.assertEqual("agy-cli", accounts[direct_id]["windows"][0]["source"])
        self.assertEqual(before, original.read_bytes())
        dump = "\n".join(self.db.iterdump())
        for value in (UID, MAIL, SECOND, source, "forgotten-event", "synthetic.db", MODEL):
            self.assertNotIn(value, dump)

    def test_native_snapshots_do_not_refresh_old_times_or_promote_stale_to_active(self):
        first = quota(MAIL.upper())
        first["windows"].extend([{"id": "antigravity-3p-weekly", "remaining_pct": 0, "usage_known": False},
                                 {"id": "antigravity-gemini-argon-wtu-weekly", "remaining_pct": 0}])
        self.snapshots(None, {}, first, dict(quota(SECOND, NOW - 200), stale=True),
                       dict(quota("mismatch@example.invalid"), account_id=ref(MAIL)),
                       quota("future@example.invalid", NOW + DAY))
        write(self.stock / "provider_quota_cache.json",
              {"providers": {PLATFORM: {"quota": quota(MAIL, NOW - 450, 92)}}})
        other = quota("legacy@example.invalid", NOW - 800)
        other.pop("available")
        write(self.stock / "antigravity_accounts_cache.json", {"accounts": {other["account"]: other}})
        for at in (NOW, NOW + 60):
            self.assertEqual([], self.adapter.capture(self.db, self.home, at))
        records = self.report(NOW + 60)["accounts"]
        self.assertEqual(3, len(records))
        self.assertFalse(any(a["active"] for a in records))
        first = next(a for a in records if a.get("providerRef") == ref(MAIL))
        self.assertEqual([KEY, "gemini-argon-weekly"], [w["key"] for w in first["windows"]])
        self.assertEqual([[NOW - 450, 92], [NOW - 300, 80]], first["windows"][0]["trace"])
        self.assertEqual("antigravity-local", first["windows"][0]["source"])
        self.assertEqual(5, len(list(self.local.points(self.db, PLATFORM, NOW + 60))))
        self.assertFalse((self.state / self.ag.OWNER_DB).exists())
        self.assertNotIn(MAIL, "\n".join(self.db.iterdump()))

    def test_cli_contiguous_intervals_never_infer_ide_or_custom_profile_owner(self):
        one, two = [self.local.identify(self.db, PLATFORM, address, None)["id"] for address in (MAIL, SECOND)]
        sample = self.adapter.sample
        for offset, aid in [(-700, one), (-520, one), (-500, None), (-490, one), (-460, two),
                            (-410, two), (-200, two), (-60, one), (0, one)]:
            sample(self.db, self.home, NOW + offset, aid)
        self.events(("a", -550, "antigravity-cli"), ("b", -515, "antigravity-cli"),
                    ("c", -475, "antigravity-cli"), ("d", -420, "antigravity-cli"),
                    ("e", -250, "antigravity-cli"), ("f", -10, "antigravity-cli"),
                    ("g", -10, "antigravity"), ("h", -10, "custom"))
        result = self.report()
        accounts = {a["id"]: a for a in result["accounts"]}
        self.assertEqual(2, accounts[one]["models"][0]["requests"])
        self.assertEqual(1, accounts[two]["models"][0]["requests"])
        self.assertTrue(accounts[one]["active"])
        self.assertFalse(accounts[two]["active"])
        self.assertEqual(5, result["unassigned"][0]["requests"])
        self.assertFalse(any(a["active"] for a in self.report(NOW + 181)["accounts"]))

    def test_reserved_address_ignores_old_stale_missing_and_live_snapshots_until_cli_confirmation(self):
        aid = "a" * 16
        self.local.register(self.db, PLATFORM, aid=aid, label="ali***@example.invalid", email=MAIL,
                            plan=None, created=NOW)
        self.local.set_value(self.db, "reserved:" + aid, 1)
        self.db.commit()
        no_time = quota(MAIL)
        del no_time["updated"]
        other = quota(SECOND, NOW - DAY)
        write(self.stock / "antigravity_accounts_cache.json",
              {"accounts": {MAIL: quota(MAIL, NOW), SECOND: other}})
        for i, item in enumerate([quota(MAIL, NOW - 30), dict(quota(MAIL, NOW), stale=True),
                                  no_time, quota(MAIL.upper(), NOW + 45)]):
            at = NOW + i * 30
            self.snapshots(at, {PLATFORM: ref(MAIL)}, item)
            with self.subTest(index=i), self.db:
                self.assertEqual([], self.adapter.capture(self.db, self.home, at))
                self.assertEqual(1, self.local.setting(self.db, "reserved:" + aid))
                rows = self.adapter.load(self.db, self.home, at)[0]
                self.assertEqual("套餐未知", rows[aid]["plan"])
                self.assertNotIn("providerRef", rows[aid])
                self.assertFalse(rows[aid]["active"])
                self.assertEqual(2, len(rows))
                imported = next(key for key in rows if key != aid)
                self.assertEqual([(imported, NOW - DAY)],
                                 [(r[0], r[2]) for r in self.local.points(self.db, PLATFORM, at)])
        self.assertFalse(self.db.execute("SELECT 1 FROM agy_bindings").fetchone())
        # An official identity check resolves the original ID. Later observations
        # can then contribute history without reviving pre-registration usage.
        self.assertEqual(aid, self.local.identify(self.db, PLATFORM, MAIL, None)["id"])
        self.assertEqual(0, self.local.setting(self.db, "reserved:" + aid))
        self.snapshots(NOW + 120, {PLATFORM: ref(MAIL)}, quota(MAIL, NOW - 30), quota(MAIL, NOW + 120))
        self.adapter.capture(self.db, self.home, NOW + 120)
        self.assertEqual([NOW, NOW + 120], [r[2] for r in self.local.points(self.db, PLATFORM, NOW + 120)
                                          if r[0] == aid])
        account = self.adapter.load(self.db, self.home, NOW + 120)[0][aid]
        self.assertTrue(account["active"])
        self.assertEqual(ref(MAIL), account["providerRef"])

    def test_live_ide_account_is_not_a_target_of_another_cli_login(self):
        self.snapshots(NOW, {"antigravity": ref(MAIL)}, quota(MAIL), quota(SECOND))
        self.adapter.capture(self.db, self.home, NOW)
        cli = self.local.identify(self.db, PLATFORM, SECOND, None)["id"]
        self.adapter.sample(self.db, self.home, NOW, cli)
        accounts = self.report()["accounts"]
        self.assertEqual(2, sum(a["active"] for a in accounts))
        self.assertEqual([cli], [a["id"] for a in accounts if a["cliActive"]])
        self.adapter.sample(self.db, self.home, NOW + 1, None)
        accounts = self.report(NOW + 1)["accounts"]
        self.assertEqual(1, sum(a["active"] for a in accounts))
        self.assertFalse(any(a["cliActive"] for a in accounts))

    def test_ide_evidence_separate_roots_and_clocks(self):
        roots = {"antigravity": ref(MAIL), "antigravity-ide": ref(SECOND)}
        first, second = quota(MAIL), quota(SECOND)
        for offset in (-120, -60, 0):
            self.snapshots(NOW + offset, roots if offset else {"antigravity": ""}, first, second)
            self.adapter.capture(self.db, self.home, NOW + offset)
        self.events(("first", -100, "antigravity"), ("second", -90, "antigravity-ide"),
                    ("third", -25, "antigravity"), ("fourth", -30, "antigravity-ide"))
        result = self.report()
        self.assertEqual(2, result["unassigned"][0]["requests"])
        for account in result["accounts"]:
            self.assertFalse(account["active"])
            self.assertEqual(1, account["models"][0]["requests"])
            self.assertEqual(NOW - 300, account["windows"][0]["observedAt"])
            self.assertEqual(1, len(account["windows"][0]["trace"]))

    def test_late_identity_cannot_cross_a_newer_unknown_reading(self):
        aid = self.local.identify(self.db, PLATFORM, MAIL, None)["id"]
        for offset, owner in ((-150, aid), (-110, None), (-100, None), (-105, aid), (-20, aid)):
            self.adapter.sample(self.db, self.home, NOW + offset, owner)
        self.events(("unconfirmed", -85, "antigravity-cli"))
        result = self.report()
        self.assertTrue(result["accounts"][0]["active"])
        self.assertEqual(1, result["unassigned"][0]["requests"])
        accounts = self.adapter.load(self.db, self.home / "other-home", NOW)[0]
        self.assertFalse(accounts[aid]["active"])

    def test_snapshot_alias_conflicts_leave_independent_balances_and_precision_intact(self):
        item = quota(MAIL, NOW-40)
        item["windows"][0]["used_pct"] = 6.130117
        item["windows"].extend([
            {"id": "antigravity-gemini-argon-wtu-weekly", "remaining_pct": 25, "reset": NOW+60},
            {"id": "antigravity-gemini-argon-weekly", "remaining_pct": 50, "reset": NOW+60},
            {"id": "antigravity-3p-weekly", "remaining_pct": 0, "reset": NOW+1800},
            {"id": "antigravity-3p-weekly", "remaining_pct": 0, "reset": NOW+1800},
        ])
        self.snapshots(None, {}, item)
        self.assertFalse(self.adapter.capture(self.db, self.home, NOW))
        account, = self.report()["accounts"]
        self.assertEqual({w["key"]: w["remaining"] for w in account["windows"]},
                         {KEY: 93.869883, "3p-weekly": 0})

    def test_snapshot_without_deadline_expires_at_previous_verified_reset(self):
        older, newer = quota(MAIL, NOW-150), quota(MAIL, NOW-15, 72)
        older["windows"][0]["reset"] = NOW
        newer["windows"][0].pop("reset")
        self.snapshots(None, {}, newer, older)
        self.assertFalse(self.adapter.capture(self.db, self.home, NOW))
        row, = self.report()["accounts"][0]["windows"]
        self.assertEqual((row["expired"], row["validUntil"], row["resetAt"]), (True, NOW, None))
        self.assertEqual((row["observedAt"], row["remaining"]), (NOW-15, 72))
        self.assertEqual(row["source"], "antigravity-local")

    def test_report_keeps_stale_and_unreasonable_deadlines_out_of_the_live_balance(self):
        item = quota(MAIL, NOW-40)
        item["windows"][0]["reset"] = NOW-50
        item["windows"].append({"id": "antigravity-3p-5h", "remaining_pct": 90, "reset": NOW + DAY})
        self.snapshots(None, {}, item)
        self.assertFalse(self.adapter.capture(self.db, self.home, NOW))
        account, = self.report()["accounts"]
        rows = {w["key"]: w for w in account["windows"]}
        for key, reset, issue in ((KEY, NOW-50, "expired"), ("3p-5h", NOW+DAY, "invalid_reset")):
            self.assertTrue(rows[key]["expired"])
            self.assertEqual((rows[key]["resetAt"], rows[key]["estimateIssue"]), (reset, issue))
            self.assertIsNone(rows[key]["sampleCost"])
        # A confirmed new reading supersedes the stale balance immediately.
        self.local.put(self.db, account["id"], KEY, NOW, 100, NOW+DAY, "agy-cli")
        latest, stale = self.report()["accounts"][0]["windows"]
        self.assertFalse(latest["expired"])
        self.assertTrue(stale["expired"])
        self.assertEqual(latest["history"], [[NOW, 100]])

    def test_repeated_snapshots_reuse_only_this_capture_identity_and_keep_snapshot_times(self):
        readings = (quota(MAIL, NOW-80, 84), quota(MAIL, NOW-130, 87))
        self.snapshots(NOW-65, {PLATFORM: ref(MAIL)}, *readings)
        self.snapshots(None, {}, *readings, directory=self.stock)
        write(self.state / "antigravity_accounts_cache.json", {"accounts": {MAIL: quota(MAIL, NOW-20, 81)}})
        with patch.object(self.local, "identify", wraps=self.local.identify) as identify:
            with self.local.watch_readings(self.db) as writes:
                self.assertEqual(self.adapter.capture(self.db, self.home, NOW), [])
            self.assertEqual(identify.call_count, 1)
            account, = self.local.records(self.db, PLATFORM)
            self.assertEqual(writes, {account["id"]})
            with self.local.watch_readings(self.db) as writes:
                self.adapter.capture(self.db, self.home, NOW)
            self.assertEqual(identify.call_count, 2)
            self.assertFalse(writes)
        self.assertEqual(self.db.execute("SELECT observed FROM agy_refs").fetchone(), (NOW-80,))
        self.assertEqual(self.db.execute("SELECT observed FROM agy_live").fetchone(), (NOW-65,))
        self.assertEqual(list(self.db.execute("SELECT observed,remaining FROM local_readings ORDER BY observed")),
                         [(NOW-130, 87), (NOW-80, 84), (NOW-20, 81)])

    def test_tool_owner_lookup_skips_quota_history_and_keeps_subscription_evidence(self):
        aid = self.local.identify(self.db, PLATFORM, MAIL, None)["id"]
        for at in (NOW-150, NOW):
            self.adapter.sample(self.db, self.home, at, aid)
            self.local.put(self.db, aid, KEY, at, 98, NOW+3600, "agy-cli")
        self.events(("matched", -75, "antigravity-cli"), ("other", -70, PLATFORM),
                    ("at-end", 0, "antigravity-cli"))
        rows = []
        with patch.object(self.local, "points", side_effect=AssertionError("token-only query read quota history")):
            warnings = self.ag.observe_tokens(self.db, self.home, NOW, NOW-120, NOW,
                                               lambda t, m, n, a: rows.append((t, m, n, a and a["id"])))
        self.assertFalse(warnings)
        self.assertCountEqual(rows, [(NOW-75, MODEL, 1100, aid), (NOW-70, MODEL, 1100, None)])
        account, = self.report()["accounts"]
        self.assertEqual(account["id"], aid)
        self.assertEqual(account["windows"][0]["remaining"], 98)
        self.assertEqual(account["models"][0]["requests"], 1)

    def test_live_argon_week_older_than_a_day_never_calibrates_two_weekly_pools(self):
        first = self.local.identify(self.db, PLATFORM, MAIL, None)["id"]
        second = self.local.identify(self.db, PLATFORM, SECOND, None)["id"]
        argon = "gemini-argon-weekly"
        at = NOW-2*DAY
        records, sources = {}, {}
        for aid, root in ((first, "antigravity"), (second, "antigravity-cli")):
            path = str(self.home / ".gemini" / root)
            self.adapter._span(self.db, self.ag._source_id(path), at-300, at, aid)
            for stamp, remaining in ((at-300, 99), (at, 86)):
                self.local.put(self.db, aid, KEY, stamp, remaining, NOW+DAY, "agy-cli")
                # Only the first account still has a valid separate Argon week.
                deadline = NOW+DAY if aid == first else at+1800
                self.local.put(self.db, aid, argon, stamp, remaining, deadline, "agy-cli")
            self.local.put(self.db, aid, KEY, NOW-400, 86, NOW+DAY, "agy-cli")
            self.local.put(self.db, aid, KEY, NOW-20, 86 if aid == first else 79, NOW+DAY, "agy-cli")
            records[root+"a"] = (at-150, "gemini-pro-orchestrator-g1-pro", 1000, 200, 100, 3.5)
            records[root+"b"] = (at-151, MODEL, 20, 10, 5, 0.1)
            sources[root+"a"] = sources[root+"b"] = path
            if aid == second:
                # The earlier dedicated week was active at the time of
                # the first drop. The later shared period has no such pool.
                self.adapter._span(self.db, self.ag._source_id(path), NOW-400, NOW, aid)
                records["after-expiry"] = (NOW-100, "gemini-4-argon", 200, 90, 30, .8)
                sources["after-expiry"] = path
        result = self.ag.collect(self.home, NOW, NOW-3*DAY, db=self.db,
                                 _prepared=(({}, {}), (records, sources, {}), []))
        windows = {a["id"]: {w["key"]: w for w in a["windows"]} for a in result["accounts"]}
        self.assertEqual((windows[first][KEY]["sampleTokens"], windows[first][argon]["sampleTokens"]), (25, 1100))
        self.assertEqual((windows[first][KEY]["sampleCost"], windows[first][argon]["sampleCost"]), (.1, 3.5))
        self.assertEqual(windows[second][KEY]["sampleTokens"], 25 + 230)
        self.assertEqual(windows[second][KEY]["sampleCost"], .9)
        self.assertTrue(windows[second][argon]["expired"])
        self.assertIsNone(windows[second][argon]["sampleCost"])

    def test_missing_unverified_or_stock_evidence_breaks_ide_runs_only(self):
        aid = self.local.identify(self.db, PLATFORM, SECOND, None)["id"]
        self.adapter.sample(self.db, self.home, NOW - 120, aid)
        for offset, observed, token in [(-120, -120, ref(MAIL)), (-90, -90, ref(SECOND)),
                                        (-60, -60, ref(MAIL)), (-45, None, None), (-30, -30, ref(MAIL)),
                                        (-20, -300, ref(MAIL)), (0, 0, ref(MAIL))]:
            self.snapshots(None if observed is None else NOW + observed,
                           {PLATFORM: token}, quota(MAIL))
            self.snapshots(NOW + offset, {PLATFORM: ref(SECOND)}, quota(SECOND), directory=self.stock)
            self.adapter.capture(self.db, self.home, NOW + offset)
        self.adapter.sample(self.db, self.home, NOW, aid)
        self.events(("cli", -60, "antigravity-cli"), ("one", -70, PLATFORM),
                    ("two", -50, PLATFORM), ("three", -10, PLATFORM))
        result = self.report()
        self.assertEqual(3, result["unassigned"][0]["requests"])
        self.assertEqual(1, next(a for a in result["accounts"] if a["id"] == aid)["models"][0]["requests"])

    def test_duplicate_accounts_and_contradictory_status_are_not_guessed(self):
        for account in ("a" * 16, "b" * 16):
            self.local.register(self.db, PLATFORM, aid=account, label="demo", plan=None, email=MAIL)
        for at in (NOW - 60, NOW):
            self.snapshots(at, {PLATFORM: ref(MAIL)}, quota(MAIL))
            self.adapter.capture(self.db, self.home, at)
            self.adapter.sample(self.db, self.home, at, "a" * 16)
        self.events(("cli", -30, "antigravity-cli"), ("ide", -30, PLATFORM))
        self.assertEqual(1, self.report()["unassigned"][0]["requests"])
        self.adapter.sample(self.db, self.home, NOW, "b" * 16)
        result = self.report()
        self.assertEqual(2, result["unassigned"][0]["requests"])
        self.assertFalse(any(a["windows"] or a["active"] for a in result["accounts"]))

    def test_corruption_isolated_and_temporary_lock_retried(self):
        self.legacy.mkdir()
        (self.legacy / "antigravity_accounts.sqlite").write_bytes(b"invalid")
        with patch.object(self.ag, "_summaries", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.adapter.migrate(self.db, self.home, self.state, NOW)
        self.assertTrue(self.adapter.migrate(self.db, self.home, self.state, NOW))
        self.snapshots(None, {}, quota(MAIL))
        self.adapter.capture(self.db, self.home, NOW)
        self.assertEqual(1, len(self.report()["accounts"]))


if __name__ == "__main__":
    unittest.main()
