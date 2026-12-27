"""Offline desktop commands against isolated Codex and Antigravity logins."""
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000
CX, AG = "codex", "antigravity"
DEFAULT = "member-default@example.invalid"
EXTRA = "member-second@example.invalid"
OTHER = "member-another@example.invalid"


class MultiProfileTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import quota_local as local
        import quota_poll as poll
        self.local, self.poll = local, poll
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.state = self.home / ".tokei-accounts"
        self.cx_home = self.home / ".codex"
        self.cx_home.mkdir()
        mock = self.enterContext
        mock(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.cx_home), APPDATA=str(self.home / "data"),
                        LOCALAPPDATA=str(self.home / "local")))
        mock(patch.object(subprocess, "Popen", side_effect=AssertionError("Unexpected process")))
        mock(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network")))
        self.clock = mock(patch.object(poll.time, "time", return_value=NOW))
        self.missing = set()
        mock(patch.object(poll.discovery, "executable", side_effect=lambda platform, home:
                          None if platform in self.missing else self.home / (platform + ".exe")))
        mock(patch.object(poll.agy, "require_profile_support", create=True, return_value=True))
        mock(patch.object(poll, "create_profile", side_effect=self.create_codex))
        mock(patch.object(poll.agy, "login_if_signed_out", side_effect=self.login_ag))
        for platform, client in ((CX, poll.codex), (AG, poll.agy)):
            for operation in ("read_identity", "read_account"):
                mock(patch.object(client, operation,
                                  side_effect=self.reader(platform, operation == "read_account")))
        self.ticket = 0
        self.next_email = {CX: EXTRA, AG: EXTRA}
        self.defaults = {CX: self.cx_home, AG: self.home}
        self.logins = {CX: [], AG: []}
        self.users = {(p, d): DEFAULT for p, d in self.defaults.items()}
        self.limits = []
        self.failures = {}

    def reader(self, platform, limits):
        def read(exe, directory, **kwargs):
            directory = Path(directory)
            self.assertEqual(exe, self.home / (platform + ".exe"))
            email = self.users.get((platform, directory))
            error = self.poll.codex.CodexQuotaError if platform == CX else self.poll.agy.AgyQuotaError
            if not email:
                raise error("no_account")
            result = dict(email=email, plan="plus" if platform == CX else None)
            if limits:
                self.limits.append((platform, directory, email))
                failure = self.failures.get((platform, directory))
                if failure:
                    raise error(failure)
                pct = {CX: 82, AG: 71}[platform] if directory == self.defaults[platform] else {CX: 39, AG: 0}[platform]
                stamp = self.clock.return_value
                result["windows"] = [dict(key="weekly" if platform == CX else "gemini-weekly",
                                          remaining=pct, observedAt=stamp, resetAt=stamp + 3600)]
            return result
        return read

    def remember_login(self, platform, directory):
        directory = Path(directory)
        self.assertTrue(directory.is_relative_to(self.home))
        self.assertNotIn(directory, self.defaults.values())
        self.assertNotIn(directory, self.logins[CX] + self.logins[AG])
        self.logins[platform].append(directory)
        self.users[platform, directory] = self.next_email[platform]

    def create_codex(self, exe, state, **kwargs):
        directory = state / "codex-profiles" / f"{len(self.logins[CX]) + 1:016x}"
        directory.mkdir(parents=True)
        self.remember_login(CX, directory)
        return directory

    def login_ag(self, exe, directory, *, cancelled, **kwargs):
        self.assertFalse(cancelled())
        self.remember_login(AG, directory)
        return dict(email=self.next_email[AG], plan=None)

    def command(self, *args):
        return self.poll.dispatch(self.home, self.state, list(args))

    def sign_in(self, platform, expected=None):
        self.ticket += 1
        args = ["sign-in", platform, f"{self.ticket:032x}"]
        if expected is not None:
            args.append(expected)
        return self.command(*args)

    def reserve(self, platform, email=EXTRA):
        digest = sha256(("quotalens\0" + platform + "\0" + email).encode()).hexdigest()
        payload = json.dumps([[digest, "mem***@example.invalid"]])
        return self.command("reserve", platform, payload)["entries"][0]["id"]

    def snapshot(self):
        now = self.clock.return_value
        with self.local.ledger(self.home, self.state, now) as db:
            report = dict(accounts=[r for p in (CX, AG) for r in self.local.records(db, p)], warnings=[])
            self.local.enrich(report, self.home, db)
            current = {w["platform"]: w["id"] for w in self.poll.current_summary(db)}
            history = sorted((p, aid, key, at, pct) for p in (CX, AG)
                             for aid, key, at, pct, _, _ in self.local.points(db, p, now))
        for secret in (DEFAULT, EXTRA, OTHER, self.home.name):
            self.assertNotIn(secret, json.dumps(report))
        return report, current, history

    def handles(self, report):
        return {(p.get("platform", CX), p["id"]): p["profile"]
                for p in report["profiles"] if p.get("id")}

    def test_same_email_on_two_platforms_and_profile_refresh_leave_both_defaults_alone(self):
        current = {p: self.command("direct", p)["id"] for p in (CX, AG)}
        self.clock.return_value += 5
        expected = {p: self.reserve(p) for p in (CX, AG)}
        self.assertEqual(len(set([*current.values(), *expected.values()])), 4)
        for platform in (CX, AG):
            reply = self.sign_in(platform, expected[platform])
            self.assertTrue(reply["ok"] and reply["verified"], reply)
            self.assertEqual((reply["platform"], reply["id"], reply["count"]),
                             (platform, expected[platform], 1))
        report, active, history = self.snapshot()
        self.assertEqual(active, current)
        self.assertFalse(any(a.get("pendingLogin") for a in report["accounts"]))
        handles = self.handles(report)
        self.assertEqual(set(handles), set(expected.items()))
        self.assertEqual(len(set(handles.values())), 2)
        self.assertEqual(len(history), 4)
        self.limits.clear()
        self.clock.return_value += 10
        for platform in (AG, CX):
            reply = self.command("profile", handles[platform, expected[platform]])
            self.assertEqual((reply["platform"], reply["id"], reply["count"]),
                             (platform, expected[platform], 1))
        self.assertEqual(self.limits, [(p, self.logins[p][0], EXTRA) for p in (AG, CX)])
        _, active, history = self.snapshot()
        self.assertEqual(active, current)
        self.assertEqual([r for r in history if r[3] == NOW+15], [
            (AG, expected[AG], "gemini-weekly", NOW+15, 0),
            (CX, expected[CX], "weekly", NOW+15, 39)])

    def test_expected_account_rejects_wrong_platform_or_different_login_before_writing_quota(self):
        cx, ag = self.reserve(CX), self.reserve(AG)
        other = self.reserve(AG, OTHER)
        for platform, wrong in ((CX, ag), (AG, cx)):
            reply = self.sign_in(platform, wrong)
            self.assertFalse(reply["ok"], reply)
            self.assertIn(reply["error"], ("identity_mismatch", "invalid_argument", "account_changed"))
        self.assertFalse(self.logins[CX] or self.logins[AG])
        self.next_email[AG] = OTHER
        reply = self.sign_in(AG, ag)
        self.assertFalse(reply["ok"], reply)
        self.assertIn(reply["error"], ("identity_mismatch", "account_changed"))
        report, active, history = self.snapshot()
        self.assertEqual({a["id"] for a in report["accounts"] if a.get("pendingLogin")}, {cx, ag, other})
        self.assertFalse(self.handles(report) or active or history)

    def test_wrong_identity_then_expiry_cannot_overwrite_history_and_same_handle_can_retry(self):
        active = self.command("direct", AG)["id"]
        self.clock.return_value += 5
        aid = self.sign_in(AG)["id"]
        report, _, original = self.snapshot()
        handle = self.handles(report)[AG, aid]
        directory = self.logins[AG][0]
        self.clock.return_value += 10
        self.users[AG, directory] = DEFAULT
        wrong = self.command("profile", handle)
        self.assertIn(wrong.get("error"), ("account_changed", "identity_mismatch"), wrong)
        self.users[AG, directory] = EXTRA
        for error in ("no_account", "request_failed"):
            self.clock.return_value += 10
            self.failures[AG, directory] = error
            failed = self.command("profile", handle)
            self.assertFalse(failed["ok"], failed)
            report, current, history = self.snapshot()
            self.assertEqual(current, {AG: active})
            self.assertEqual(history, original)
            self.assertEqual(self.handles(report), {(AG, aid): handle})
        self.failures.clear()
        self.clock.return_value += 10
        self.assertEqual(self.command("profile", handle)["id"], aid)
        _, current, history = self.snapshot()
        self.assertEqual(current, {AG: active})
        self.assertEqual(history, sorted(original + [(AG, aid, "gemini-weekly", NOW+45, 0)]))
        self.assertEqual(self.logins[AG], [directory])

    def test_missing_client_cannot_borrow_codex_and_recovers_without_another_login(self):
        codex = self.sign_in(CX)["id"]
        expected = self.reserve(AG)
        self.missing.add(AG)
        self.assertEqual(self.sign_in(AG, expected)["error"], "unavailable")
        self.assertFalse(self.logins[AG])
        self.missing.clear()
        self.assertEqual(self.sign_in(AG, expected)["id"], expected)
        report, _, history = self.snapshot()
        handles = self.handles(report)
        self.missing.add(AG)
        self.clock.return_value += 5
        self.assertEqual(self.command("profile", handles[AG, expected])["error"], "unavailable")
        self.assertEqual(self.snapshot()[2], history)
        self.assertEqual(self.command("profile", handles[CX, codex])["id"], codex)
        self.missing.clear()
        self.assertEqual(self.command("profile", handles[AG, expected])["id"], expected)
        self.assertEqual([len(self.logins[p]) for p in (CX, AG)], [1, 1])

    def test_pause_rejects_stale_clicks_and_survives_reopen_then_resumes_without_relogin(self):
        a = self.sign_in(AG)["id"]
        b = self.sign_in(CX)["id"]
        self.assertEqual(self.sign_in(AG)["id"], a)
        report, _, history = self.snapshot()
        handles = [p["profile"] for p in report["profiles"] if p["id"] == a]
        self.assertEqual(len(handles), 2)
        self.limits.clear()
        self.assertEqual(self.command("profile-state", CX, a, "pause")["error"], "invalid_profile")
        self.assertEqual(self.command("profile-state", AG, a, "delete")["error"], "invalid_argument")
        self.assertEqual(self.command("profile-state", AG, a, "pause"),
                         dict(ok=True, platform=AG, id=a, paused=True))
        for handle in handles:
            self.assertEqual(self.command("profile", handle)["error"], "profile_paused")
        self.assertFalse(self.limits)
        self.assertEqual(self.snapshot()[2], history)
        self.command("auto", "on")
        self.clock.return_value += 601
        pulse = self.command("poll")
        preview = {row["id"]:row for row in pulse["quick"]["accounts"]}
        self.assertTrue(preview[a]["profilePaused"])
        self.assertFalse(preview[a]["connected"])
        self.assertTrue(preview[b]["connected"])
        self.assertNotIn((AG, EXTRA), [(p, email) for p, _, email in self.limits])
        self.assertIn((CX, EXTRA), [(p, email) for p, _, email in self.limits])
        entries = [p for p in self.snapshot()[0]["profiles"] if p["id"] == a]
        self.assertTrue(all(p["paused"] for p in entries))
        self.assertFalse(self.command("profile-state", AG, a, "resume")["paused"])
        self.assertTrue(self.command("profile",handles[0])["ok"])
        self.assertEqual(len(self.logins[AG]), 2)

    def test_pausing_independent_profiles_does_not_sign_out_the_current_account(self):
        for platform in (AG, CX):
            self.next_email[platform] = DEFAULT
            aid = self.sign_in(platform)["id"]
            self.assertTrue(self.command("profile-state",platform,aid,"pause")["ok"])
            self.limits.clear()
            self.assertEqual(self.command("refresh-current",platform,aid)["id"], aid)
            self.assertEqual(self.limits, [(platform,self.defaults[platform],DEFAULT)])
            self.assertEqual(self.snapshot()[1][platform], aid)

    def test_heartbeat_requires_opt_in_and_refreshes_each_distinct_subscription_once(self):
        cx = self.sign_in(CX)["id"]
        ag = self.sign_in(AG)["id"]
        self.assertEqual(self.sign_in(AG)["id"], ag)
        self.limits.clear()
        self.clock.return_value += 60
        self.assertTrue(self.command("poll")["ok"])
        self.assertFalse(self.limits)
        self.clock.return_value = NOW + 601
        self.assertTrue(self.command("auto", "on")["ok"])
        reply = self.command("poll")
        self.assertTrue(reply["ok"])
        self.assertCountEqual([(p, email) for p, _, email in self.limits],
                              [(p, email) for p in (CX, AG) for email in (DEFAULT, EXTRA)])
        report, active, _ = self.snapshot()
        self.assertEqual(set(self.handles(report)), {(CX, cx), (AG, ag)})
        self.assertEqual(set(active), {CX, AG})
        self.assertTrue({cx, ag}.isdisjoint(active.values()))
        self.clock.return_value += 60
        self.assertTrue(self.command("poll")["ok"])
        self.assertEqual(len(self.limits), 4)
        self.assertFalse(self.command("auto", "off")["autoRefresh"])
        self.clock.return_value += 601
        self.assertTrue(self.command("poll")["ok"])
        self.assertEqual(len(self.limits), 4)

    def test_matching_default_and_isolated_login_share_the_same_auto_refresh_budget(self):
        self.next_email[AG] = DEFAULT
        aid = self.sign_in(AG)["id"]
        self.limits.clear()
        self.assertTrue(self.command("auto", "on")["ok"])
        self.clock.return_value += 60
        self.assertTrue(self.command("poll")["ok"])
        self.assertFalse([r for r in self.limits if r[0] == AG])
        self.clock.return_value = NOW + 601
        self.assertTrue(self.command("poll")["ok"])
        self.assertEqual([(p, email) for p, _, email in self.limits if p == AG], [(AG, DEFAULT)])
        self.assertEqual(self.snapshot()[1][AG], aid)


if __name__ == "__main__":
    unittest.main()
