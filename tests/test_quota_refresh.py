"""Synthetic CLI replies through quota dispatch, the journal and account reports."""
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_usage as usage
    import quota_agy_cli
    import quota_cockpit_cli
    import quota_codex_cli
    import quota_codex_profiles as profiles
    import quota_refresh as refresh
    import quota_store as store
finally:
    sys.path.pop(0)


DAY = 86400
NOW = 1_790_000_000
AT = NOW - 120
END = NOW + 2400
UID = "private-fixture-id"
MAIL = "synthetic-owner@example.invalid"


def public(platform, uid=UID):
    return sha256(f"{platform}:{uid}".encode()).hexdigest()[:16]


def point(key, pct=60, at=AT, end=END):
    return dict(key=key, remaining=pct, observedAt=at, resetAt=end)


def reply(platform="codex", uid=UID, pct=60, at=AT, minutes=300, end=END, status="available"):
    if platform == "codex":
        data = {"hourly": dict(remainingPercent=pct, resetAt=end, windowMinutes=minutes)}
    else:
        iso = datetime.fromtimestamp(end, timezone.utc).isoformat()
        data = {"models": [dict(name="gemini-5h", percentage=pct, reset_time=iso)]}
    return json.dumps(dict(platform=platform, accountId=uid, email=MAIL,
                           quota=dict(status=status, updatedAt=at, data=data))).encode()


class QuotaRefreshTests(unittest.TestCase):
    def mock(self, target):
        obj = target.start()
        self.addCleanup(target.stop)
        return obj

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.root = self.home / ".cockpit_tools"
        self.state = self.home / "state"
        self.journal = self.state / store.DB
        codex = self.home / ".codex"
        codex.mkdir()
        self.mock(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                             CODEX_HOME=str(codex), LOCALAPPDATA=str(self.home),
                             PROGRAMFILES=str(self.home)))
        self.mock(patch("subprocess.Popen", side_effect=AssertionError("Unexpected child process")))
        self.mock(patch("socket.socket.connect", side_effect=AssertionError("Unexpected connection")))
        self.mock(patch("time.time", return_value=NOW))
        self.mock(patch.object(refresh, "executable", return_value=self.home / "fake.exe"))
        self.cli = self.mock(patch.object(quota_cockpit_cli, "_invoke", return_value=reply()))
        self.codex = self.mock(patch.object(quota_codex_cli, "read_account"))
        self.agy = self.mock(patch.object(quota_agy_cli, "read_account"))
        self.index = SimpleNamespace(warnings=[], active_id=None, resolve=Mock(return_value=(UID, "fixture")))
        self.mock(patch.object(usage, "index_for", return_value=self.index))
        self.events = self.mock(patch.object(usage, "events_and_limits", return_value=([], [], "fixture")))

    def summary(self, platform="codex", uid=UID, plan="plus", email=MAIL, born=NOW-2*DAY, source=0):
        self.root.mkdir(exist_ok=True)
        path = self.root / (platform + "_accounts.sqlite")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS summaries(
                source,position,account_id,email,plan_type,created_at,subscription_active_until)""")
            db.execute("INSERT INTO summaries VALUES(?,0,?,?,?,?,?)",
                       (source, uid, email, plan, born, str((NOW + DAY) * 1000)))
        return path

    def historical(self, key="short", at=AT-60, pct=80):
        with closing(sqlite3.connect(self.root / "codex-quota-history-v1.sqlite")) as db, db:
            db.execute("""CREATE TABLE quota_samples(
                account_id,identity,observed_at,short_remaining,weekly_remaining)""")
            db.execute("INSERT INTO quota_samples VALUES(?,?,?,?,?)",
                       (UID, "fixture", at * 1000, pct if key == "short" else None,
                        pct if key == "weekly" else None))

    def dispatch(self, *args):
        return refresh.dispatch(self.home, self.state, list(args))

    def snapshots(self):
        data = usage.collect(SimpleNamespace(), self.home, NOW, "7d", state=self.state)
        self.assertNotIn(MAIL, json.dumps(data))
        self.assertNotIn(UID, json.dumps(data))
        return {acct["id"]: acct for acct in data["accounts"]}

    def rows(self):
        with closing(sqlite3.connect(self.journal.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT id,pool,observed,remaining,deadline,source "
                              "FROM readings ORDER BY id,pool,observed").fetchall()

    def test_cached_batch_only_reads_visible_subscriptions_and_preserves_sources(self):
        paths = [self.summary(), self.summary("antigravity", plan="Ultra")]
        self.summary(uid="api", plan="API_KEY")
        self.summary(uid="hidden", source=1)
        self.historical()
        before = [p.read_bytes() for p in paths]
        self.cli.side_effect = lambda cmd, *_: reply(cmd[3], cmd[4], at=AT * 1000 + 900)
        for _ in range(2):
            result = self.dispatch("cache")
            self.assertTrue(result["ok"])
            self.assertEqual(result["total"], 2)
            self.assertNotIn(UID, json.dumps(result))
        self.assertEqual(self.cli.call_count, 4)
        for call in self.cli.call_args_list:
            cmd, live, timeout = call.args
            self.assertFalse(live)
            self.assertEqual(cmd[1:], ["account", "quota", cmd[3], UID, "--json"])
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertEqual(self.rows(), sorted([
            (public("codex"), "short", AT, 60, END, "cockpit-cache"),
            (public("antigravity"), "gemini-5h", AT, 60, END, "cockpit-cache")]))
        data = self.snapshots()
        for platform, key in (("codex", "short"), ("antigravity", "gemini-5h")):
            acct = data[public(platform)]
            self.assertTrue(acct["saved"])
            self.assertEqual(acct["subscriptionUntil"], NOW + DAY)
            pool = next(w for w in acct["windows"] if w["key"] == key)
            self.assertEqual((pool["source"], pool["observedAt"], pool["resetAt"]),
                             ("cockpit-cache", AT, END))
            if platform == "codex":
                self.assertEqual(pool["trace"], [[AT - 60, 80], [AT, 60]])
                self.assertEqual(pool["traceSources"], ["cockpit", "cockpit-cache"])
            else:
                self.assertEqual(pool["traceSources"], ["cockpit-cache"])

    def test_confirmed_refresh_only_targets_one_hashed_id_and_cache_cannot_overwrite_it(self):
        self.summary()
        self.summary(uid="second", email="second@example.invalid")
        self.summary("antigravity")
        self.cli.return_value = reply(pct=42)
        result = self.dispatch("refresh-confirmed", "codex", public("codex"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["total"], 1)
        self.cli.assert_called_once()
        command, live, timeout = self.cli.call_args.args
        self.assertTrue(live)
        self.assertEqual(command[1:], ["account", "quota", "codex", UID, "--refresh", "--json"])
        self.cli.return_value = reply(pct=89)
        self.dispatch("cache")
        self.assertEqual(self.rows(), [(public("codex"), "short", AT, 42, END, "cockpit-live")])
        self.assertEqual(next(w for w in self.snapshots()[public("codex")]["windows"]
                              if w["key"] == "short")["source"], "cockpit-live")

    def test_wrong_identity_or_changed_summary_never_persists(self):
        path = self.summary()
        for raw in (reply(uid="another"), reply("antigravity")):
            self.cli.return_value = raw
            self.assertEqual(self.dispatch("cache")["error"], "identity_mismatch")
        self.assertFalse(self.journal.exists())

        def replaced(*_):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE summaries SET created_at=created_at+1")
            return reply()

        self.cli.side_effect = replaced
        self.assertEqual(self.dispatch("cache")["error"], "account_changed")
        self.assertFalse(self.journal.exists())

    def test_time_bounds_and_failed_refresh_do_not_manufacture_readings(self):
        self.summary()
        for stamp in (None, 0, NOW + 1, NOW - 3 * DAY):
            self.cli.return_value = reply(at=stamp)
            self.assertFalse(self.dispatch("cache")["ok"])
        self.cli.return_value = reply(status="stale")
        self.assertEqual(self.dispatch("cache")["error"], "stale")
        self.assertFalse(self.journal.exists())
        self.cli.return_value = reply()
        self.assertTrue(self.dispatch("cache")["ok"])
        before = self.rows()
        self.cli.return_value = "refresh_failed"
        result = self.dispatch("refresh-confirmed", "codex", public("codex"))
        self.assertEqual(result["error"], "refresh_failed")
        self.assertEqual(self.rows(), before)

    def test_free_thirty_day_reading_excludes_ambiguous_cockpit_weekly_history(self):
        self.summary(plan="free")
        self.historical(key="weekly")
        end = AT + 30 * DAY
        self.cli.return_value = reply(minutes=43200, end=end)
        self.assertTrue(self.dispatch("cache")["ok"])
        pools = self.snapshots()[public("codex")]["windows"]
        self.assertEqual([p["key"] for p in pools], ["30d"])
        self.assertEqual((pools[0]["resetAt"], pools[0]["trace"]), (end, [[AT, 60]]))

    def test_thirty_day_codex_hint_alone_also_excludes_ambiguous_weekly_history(self):
        self.summary(plan="free")
        self.historical(key="weekly")
        limits = dict(plan_type="free", primary=dict(window_minutes=43200, used_percent=23,
                                                     resets_at=AT + 30 * DAY))
        self.events.return_value = ([], [(AT, "session", limits)], "fixture")
        pools = self.snapshots()[public("codex")]["windows"]
        self.assertEqual([p["key"] for p in pools], ["30d"])
        self.assertEqual((pools[0]["source"], pools[0]["remaining"]), ("codex-log", 77))

    def test_direct_reads_work_without_cockpit_and_only_store_masked_identities(self):
        self.codex.return_value = dict(email=MAIL, plan="plus", windows=[point("short")])
        self.agy.return_value = dict(email=MAIL, plan=None, windows=[point("3p-weekly")])
        for platform in ("codex", "antigravity"):
            result = self.dispatch("direct", platform)
            self.assertTrue(result["verified"])
            self.assertTrue(result["ok"])
            self.assertNotIn(MAIL, json.dumps(result))
        self.assertFalse(self.root.exists())
        self.cli.assert_not_called()
        data = self.snapshots()
        self.assertEqual(len(data), 2)
        for platform, key, source in (("codex", "short", "codex-cli"),
                                      ("antigravity", "3p-weekly", "agy-cli")):
            acct = next(a for a in data.values() if a["platform"] == platform)
            self.assertTrue(acct["independent"])
            pool = next(w for w in acct["windows"] if w["key"] == key)
            self.assertEqual((pool["source"], pool["remaining"]), (source, 60))
        self.assertNotIn(MAIL.encode(), self.journal.read_bytes())

    def test_two_independent_signins_refresh_separately_without_a_cockpit_or_default_login(self):
        names = iter(["1"*16, "2"*16])
        def login(exe, state):
            directory = state / "codex-profiles" / next(names)
            directory.mkdir(parents=True)
            return directory
        fake_login = self.mock(patch.object(profiles, "create_profile", side_effect=login))
        first, second = MAIL, "other.account@example.invalid"
        for address in (first, second):
            self.codex.return_value = dict(email=address, plan="plus", windows=[point("weekly")])
            answer = self.dispatch("login-confirmed", "codex")
            self.assertTrue(answer["ok"])
            self.assertNotIn(address, json.dumps(answer))
        bindings = refresh.profiles(self.state)
        self.assertEqual(len(bindings), 2)
        self.assertNotEqual(bindings[0]["id"], bindings[1]["id"])
        self.assertEqual(len(self.snapshots()), 2)
        self.assertEqual(self.dispatch("profile", "1"*16)["error"], "account_changed")
        self.codex.return_value = dict(email=first, plan="plus", windows=[point("weekly", pct=46, at=NOW)])
        self.assertTrue(self.dispatch("profile", "1"*16)["ok"])
        self.assertEqual(self.codex.call_args.args[1], self.state / "codex-profiles" / ("1"*16))
        self.assertEqual(fake_login.call_count, 2)
        self.assertFalse(self.dispatch("profile", "3"*16)["ok"])
        self.assertNotIn(first.encode(), self.journal.read_bytes())
        self.assertNotIn(second.encode(), self.journal.read_bytes())
        self.assertFalse(self.root.exists())
        self.cli.assert_not_called()

    def test_anonymous_ag_and_ambiguous_codex_stay_transient(self):
        self.agy.return_value = dict(email=None, plan=None, windows=[point("gemini-5h")])
        self.summary()
        self.summary(uid="other", plan="team")
        self.codex.return_value = dict(email=MAIL, plan="plus", windows=[point("weekly")])
        for platform in ("antigravity", "codex"):
            result = self.dispatch("direct", platform)
            self.assertTrue(result["ok"])
            self.assertFalse(result["verified"])
            self.assertIsNone(result["id"])
            self.assertEqual(result["count"], 0)
            self.assertEqual(result["transient"][0]["observedAt"], AT)
            self.assertFalse(self.journal.exists())

    def test_direct_identity_mismatch_cannot_update_the_expected_subscription(self):
        self.summary()
        self.codex.return_value = dict(email=MAIL, plan="team", windows=[point("short")])
        failed = refresh.direct(self.home, self.state, "codex", expected=public("codex"))
        self.assertEqual(failed, dict(ok=False, error="account_changed"))
        self.assertFalse(self.journal.exists())

    def test_only_verified_direct_replaces_cache_for_same_second_and_reimport_isolated(self):
        path = self.summary()
        self.assertTrue(self.dispatch("cache")["ok"])
        self.codex.return_value = dict(email=MAIL.upper(), plan="plus", windows=[point("short", 27)])
        self.assertTrue(self.dispatch("direct", "codex")["ok"])
        self.dispatch("cache")
        self.assertEqual(self.rows(), [(public("codex"), "short", AT, 27, END, "codex-cli")])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE summaries SET created_at=?", (NOW - 10,))
        pools = self.snapshots()[public("codex")]["windows"]
        self.assertFalse(any(p["observedAt"] for p in pools))

    def test_invalid_or_unconfirmed_requests_never_call_cli(self):
        self.summary()
        aid = public("codex")
        for args in ([], ["cache", "--refresh"], ["refresh", "codex", aid],
                     ["refresh-confirmed", "codex"], ["refresh-confirmed", "codex", UID],
                     ["refresh-confirmed", "codex", aid.upper()], ["refresh-confirmed", "codex", "0"*16],
                     ["refresh-confirmed", "antigravity", aid], ["refresh-confirmed", "codex", aid, "x"],
                     ["direct", "unknown"], ["direct", "codex", "fake.exe"],
                     ["profile", "../outside"], ["login", "codex"], ["--local-only", "cache"]):
            with self.subTest(args=args):
                self.assertFalse(self.dispatch(*args)["ok"])
        for host, args in (("other", ["quota", "cache"]), ("tauri", ["quota", "cache", "--dry-run"])):
            core = SimpleNamespace(HOME=self.home, _USER_DIR=self.state,
                                   os=SimpleNamespace(environ={"TOKEI_HOST": host}))
            with redirect_stdout(StringIO()) as output:
                usage.main(core, args)
            self.assertEqual(json.loads(output.getvalue()), dict(ok=False, error="desktop_only"))
        for reader in (self.cli, self.agy, self.codex):
            reader.assert_not_called()
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    unittest.main()
