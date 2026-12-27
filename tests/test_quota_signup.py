"""Offline registration through the desktop dispatcher, with a real temporary SQLite ledger."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000
AG = "antigravity"
CX = "codex"
A, B = "alpha-one@example.invalid", "alpha-two@example.invalid"
TICKET, OTHER = "a" * 32, "b" * 32
PROFILE = "d" * 16
POPEN = subprocess.Popen


def entry(email, platform=CX):
    email = email.strip().casefold()
    name, domain = email.split("@")
    digest = sha256(("quotalens\0" + platform + "\0" + email).encode()).hexdigest()
    return [digest, name[:min(3, max(1, len(name) - 1))] + "***@" + domain]


def reading(email, platform=CX):
    key = "weekly" if platform == CX else "gemini-weekly"
    return dict(email=email, plan="plus" if platform == CX else None, windows=[
        dict(key=key, observedAt=NOW, remaining=83.5, resetAt=NOW + 12000)])


# A separate Python process simulates a second desktop command while the first
# one is blocked in a mock browser flow. Neither process may start a client.
SECOND_WINDOW = """
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import quota_poll as poll
def blocked(*args, **kwargs):
    raise AssertionError('unexpected client launch')
subprocess.Popen = poll.discovery.executable = poll.create_profile = blocked
poll.agy.login_if_signed_out = poll.agy.read_identity = poll.agy.read_account = blocked
poll.codex.read_identity = poll.codex.read_account = blocked
home = Path.cwd()
poll.time.time = lambda: int(sys.argv[2])
print(json.dumps([poll.dispatch(home, home / '.tokei-accounts', args)
                  for args in json.loads(sys.argv[3])]))
"""


class SignupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import quota_local as local
        import quota_poll as poll
        import quota_signup as signup
        self.local, self.poll, self.signup = local, poll, signup
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.state = self.home / ".tokei-accounts"
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        profile = self.home / "fixture-profiles" / PROFILE
        profile.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(codex_home), HOME=str(self.home),
                                     USERPROFILE=str(self.home)))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("client launch")))
        mock = self.enterContext
        self.clock = mock(patch.object(poll.time, "time", return_value=NOW))
        self.exe = mock(patch.object(poll.discovery, "executable", return_value=self.home / "mock.exe"))
        self.cx_identity = mock(patch.object(poll.codex, "read_identity", return_value=dict(email=A, plan="plus")))
        self.cx_limits = mock(patch.object(poll.codex, "read_account", return_value=reading(A)))
        self.cx_login = mock(patch.object(poll, "create_profile", return_value=profile))
        mock(patch.object(poll, "profile_home", return_value=profile))
        self.ag_identity = mock(patch.object(poll.agy, "read_identity", return_value=dict(email=A, plan=None)))
        self.ag_limits = mock(patch.object(poll.agy, "read_account", return_value=reading(A, AG)))
        self.ag_support = mock(patch.object(poll.agy, "require_profile_support"))
        self.ag_login = mock(patch.object(poll.agy, "login_if_signed_out", return_value=dict(email=A, plan=None)))

    def command(self, *args):
        return self.poll.dispatch(self.home, self.state, list(args))

    def db(self):
        return self.local.ledger(self.home, self.state, self.clock.return_value)

    def reserve(self, platform, *mails):
        data = json.dumps([entry(mail, platform) for mail in mails])
        return self.command("reserve", platform, data)

    def other_window(self, commands):
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "CODEX_HOME")
               if key in os.environ}
        argv = [sys.executable, "-I", "-B", "-S", "-c", SECOND_WINDOW,
                str(ROOT / "windows"), str(NOW), json.dumps(commands)]
        with POPEN(argv, cwd=self.home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            try:
                out, err = child.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                self.fail("Browser login retained a database lock across processes")
            self.assertEqual(child.returncode, 0, err.decode("utf8", "replace"))
        return json.loads(out)

    def test_batch_is_scoped_by_digest_not_mask_and_keeps_billing_and_identity_private(self):
        first = self.reserve(CX, A, B, "x@example.invalid")
        self.assertEqual(first["added"], 3)
        ids = [e["id"] for e in first["entries"]]
        self.assertEqual(3, len(set(ids)))
        for aid in ids:
            self.assertRegex(aid, "^[0-9a-f]{16}$")
        again = self.reserve(CX, " " + B.upper() + " ", A)
        self.assertEqual(again["entries"], [{"status": "existing", "id": aid} for aid in (ids[1], ids[0])])
        self.assertEqual(again["added"], 0)
        self.assertNotIn(self.reserve(AG, A)["entries"][0]["id"], ids)
        self.exe.assert_not_called()
        with self.db() as db:
            rows = self.local.records(db, CX)
            self.assertEqual([r["label"] for r in rows], ["alp***@example.invalid"] * 2 + ["x***@example.invalid"])
            self.assertTrue(all(r["created"] == NOW and r["plan"] == "套餐未知" for r in rows))
            view = {"accounts": rows, "warnings": []}
            self.local.enrich(view, self.home, db)
            self.assertTrue(all(r["pendingLogin"] for r in rows))
            self.assertEqual(self.local.profiles(db), [])
            self.assertEqual(self.local.info(db)["samples"], 0)
            self.assertIsNone(self.poll.timeline.index(db, NOW).active_id)
            self.assertFalse(db.execute("SELECT 1 FROM agy_live").fetchone())
        for secret in (A, B, entry(A)[0], entry(B)[0]):
            self.assertNotIn(secret, json.dumps([first, again, view]))
            self.assertNotIn(secret.encode(), (self.state / self.local.NAME).read_bytes())
        self.cx_login.assert_not_called()
        self.ag_login.assert_not_called()

    def test_batch_limit_and_distinct_repeated_display_masks(self):
        batch = [f"alpha-{n}@example.invalid" for n in range(100)]
        self.assertEqual(self.reserve(AG, *batch)["added"], 100)
        self.assertEqual(self.reserve(AG, *batch)["added"], 0)
        self.assertEqual(self.reserve(AG, *batch, B)["error"], "invalid_argument")
        with self.db() as db:
            self.assertEqual(len(self.local.records(db, AG)), 100)

    def test_invalid_or_unmasked_payload_rejected_whole_before_ledger_open(self):
        digest, mask = entry(A)
        invalid = [[], {}, None, [entry(A)] * 2, [entry(A), [digest, "b***@example.invalid"]],
                   [[digest, mask, "billing-note"]], [[A, mask]], [[digest.upper(), mask]],
                   [[None, mask]], [[digest, 3]], [[digest[:-1], mask]]]
        invalid.extend([entry(B), [digest, label]] for label in
                       (A, "***@example.invalid", "a**@example.invalid", "alph***@example.invalid",
                        "a****@example.invalid", "a***@example.invalid\n", "a***@example"))
        for data in invalid:
            with self.subTest(data=data):
                self.assertEqual(self.command("reserve", CX, json.dumps(data))["error"], "invalid_argument")
        for text in ("", "{", " " * 21001, json.dumps([entry(A)]) + " trailing"):
            self.assertEqual(self.command("reserve", CX, text)["error"], "invalid_argument")
        self.assertFalse(self.state.exists())
        self.exe.assert_not_called()

    def test_dispatch_allowlist_and_desktop_only(self):
        for args in (["reserve", "other", "[]"], ["join-current", AG, A], ["sign-in", CX],
                     ["sign-in", AG, TICKET, "c"*15], ["sign-in", CX, TICKET, A], ["sign-in", AG, "../"],
                     ["sign-in", CX, TICKET.upper()], ["cancel-login", 1], ["cancel-login", TICKET, OTHER],
                     ["sign-in", "other", TICKET], ["join-current", "other"]):
            self.assertEqual(self.command(*args)["error"], "invalid_argument")
        for args in (["sign-in", AG, TICKET, "--local-only"], ["join-current", CX, "--dry-run"]):
            self.assertEqual(self.command(*args)["error"], "desktop_only")
        self.assertEqual(self.poll.dispatch(self.home, None, ["sign-in", CX, TICKET])["error"], "desktop_only")
        self.assertFalse(self.state.exists())
        self.exe.assert_not_called()

    def test_random_id_collision_rolls_back_the_entire_batch(self):
        with patch.object(self.signup.secrets, "token_hex", return_value="e"*16):
            self.assertEqual(self.reserve(CX, A, B)["error"], "storage")
        with self.db() as db:
            self.assertEqual(self.local.records(db, CX), [])
            self.assertFalse(db.execute("SELECT 1 FROM local_settings WHERE key GLOB 'reserved:*'").fetchone())

    def test_reserving_an_existing_login_keeps_label_plan_and_readings(self):
        previous = self.command("direct", CX)
        aid = previous["id"]
        digest = entry(A)[0]
        payload = json.dumps([[digest, "oth***@example.invalid"], entry(B)])
        result = self.command("reserve", CX, payload)
        self.assertEqual(result["entries"][0], dict(status="existing", id=aid))
        self.assertEqual(result["added"], 1)
        with self.db() as db:
            account = next(r for r in self.local.records(db, CX) if r["id"] == aid)
            self.assertEqual((account["label"], account["plan"]), (entry(A)[1], "Plus"))
            self.assertEqual(self.local.setting(db, "reserved:" + aid), 0)
            self.assertEqual([r[3] for r in self.local.points(db, CX, NOW)], [83.5])

    def test_ambiguous_address_never_uses_a_mask_or_first_matching_row(self):
        with self.db() as db:
            for aid in ("1"*16, "2"*16):
                self.local.register(db, AG, aid=aid, label=entry(A)[1], email=A, plan="Pro", imported=True)
        result = self.reserve(AG, A, B)
        self.assertEqual(result["entries"][0], {"status": "ambiguous"})
        self.assertEqual(result["added"], 1)
        self.assertEqual(self.command("join-current", AG)["error"], "identity_mismatch")
        self.assertEqual(self.command("sign-in", AG, TICKET)["error"], "identity_mismatch")
        self.ag_limits.assert_not_called()
        with self.db() as db:
            self.assertEqual(len(self.local.records(db, AG)), 3)
            self.assertFalse(db.execute("SELECT 1 FROM agy_live WHERE aid<>''").fetchone())

    def test_join_current_only_confirms_the_matching_reservation_without_quota_or_browser(self):
        one, two = [v["id"] for v in self.reserve(CX, A, B)["entries"]]
        digest = sha256(b"synthetic-workspace").digest()
        self.cx_identity.return_value = dict(email=A.upper(), plan="plus", _context=(digest, None))
        joined = self.command("join-current", CX)
        self.assertEqual((joined["id"], joined["existing"], joined["count"]), (one, True, 0))
        self.assertEqual(self.command("join-current", CX)["id"], one)
        self.cx_identity.return_value = dict(email=A, plan="plus", _context=(b"z"*32, None))
        self.assertEqual(self.command("join-current", CX)["error"], "identity_mismatch")
        self.cx_identity.return_value = dict(email=A, plan="team")
        self.assertEqual(self.command("join-current", CX)["error"], "identity_mismatch")
        self.ag_identity.return_value = dict(email=None, plan=None)
        self.assertEqual(self.command("join-current", AG)["error"], "unverified")
        self.ag_identity.return_value = dict(email=A, plan=None)
        ag = self.command("join-current", AG)
        self.assertFalse(ag["existing"])
        self.assertNotIn(ag["id"], (one, two))
        self.cx_login.assert_not_called()
        self.ag_login.assert_not_called()
        self.cx_limits.assert_not_called()
        self.ag_limits.assert_not_called()
        with self.db() as db:
            self.assertEqual(self.local.setting(db, "reserved:" + one), 0)
            self.assertEqual(self.local.setting(db, "reserved:" + two), 1)
            self.assertEqual(len(self.local.records(db, CX)), 2)
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.assertNotIn(A.encode(), (self.state / self.local.NAME).read_bytes())
        self.assertNotIn(A, json.dumps([joined, ag]))

    def test_cross_process_login_lock_ticket_isolation_cancel_and_release(self):
        checks = []
        def pending(executable, home, *, cancelled, isolated):
            self.assertTrue(isolated)
            self.assertFalse(cancelled())
            checks.extend(self.other_window([
                ["sign-in", CX, OTHER], ["login-confirmed", CX], ["cancel-login", OTHER],
                ["cancel-login", TICKET], ["sign-in", AG, OTHER],
            ]))
            self.assertTrue(cancelled())
            raise self.poll.agy.AgyQuotaError("cancelled")
        self.ag_login.side_effect = pending
        self.assertEqual(self.command("sign-in", AG, TICKET)["error"], "cancelled")
        busy = {"ok": False, "error": "login_in_progress"}
        self.assertEqual(checks, [busy, busy, {"ok": False, "error": "not_waiting"}, {"ok": True}, busy])
        self.assertEqual(self.command("cancel-login", TICKET)["error"], "not_waiting")
        self.ag_limits.assert_not_called()
        self.assertTrue(self.command("sign-in", CX, OTHER)["ok"])
        with self.db() as db:
            self.assertEqual(self.local.records(db, AG), [])
            self.assertFalse(db.execute("SELECT 1 FROM local_settings WHERE key GLOB 'signin:*'").fetchone())

    def test_cancel_codex_uses_same_ticket_channel_and_releases_lock_on_failure(self):
        def pending(executable, state, *, cancelled):
            self.assertFalse(cancelled())
            self.assertEqual(self.command("cancel-login", TICKET), {"ok": True})
            self.assertTrue(cancelled())
            raise self.poll.CodexProfileError("cancelled")
        self.cx_login.side_effect = pending
        self.assertEqual(self.command("sign-in", CX, TICKET)["error"], "cancelled")
        self.cx_limits.assert_not_called()
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [])
            self.local.set_value(db, "signin:" + TICKET, -(NOW - 181))
        self.assertTrue(self.command("sign-in", AG, OTHER)["ok"])
        self.assertEqual(self.command("cancel-login", TICKET)["error"], "not_waiting")

    def test_codex_profile_conflict_is_retriable_without_changing_default(self):
        active = self.command("join-current", CX)["id"]
        expected = self.reserve(CX, B)["entries"][0]["id"]
        wrong = self.command("sign-in", CX, TICKET, expected)
        self.assertEqual(wrong["error"], "account_changed")
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile=PROFILE, id=None, expected=expected)])
            self.assertEqual(self.local.setting(db, "reserved:" + expected), 1)
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.cx_limits.return_value = reading(B)
        self.assertEqual(self.command("profile", PROFILE)["id"], expected)
        self.cx_limits.return_value = reading(A)
        self.assertEqual(self.command("profile", PROFILE)["error"], "account_changed")
        self.cx_login.assert_called_once()
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile=PROFILE, id=expected, error="account_changed")])
            self.assertEqual(self.poll.timeline.index(db, NOW).active_id, active)
            self.assertEqual([p[0] for p in self.local.points(db, CX, NOW)], [expected])

    def test_bound_by_other_window_while_waiting_for_the_cli(self):
        first = self.command("join-current", CX)["id"]
        with self.db() as db:
            db.execute("INSERT INTO local_profiles VALUES(?,NULL,NULL)", (PROFILE,))
        def raced(*args, **kwargs):
            with self.db() as concurrent:
                concurrent.execute("UPDATE local_profiles SET account=? WHERE profile=?", (first, PROFILE))
            return reading(B)
        self.cx_limits.side_effect = raced
        self.assertEqual(self.command("profile", PROFILE)["error"], "account_changed")
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile=PROFILE, id=first)])
            self.assertEqual(len(self.local.records(db, CX)), 1)
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_pending_codex_profile_uses_identity_only_if_limits_offline(self):
        expected = self.reserve(CX, A)["entries"][0]["id"]
        self.cx_limits.side_effect = self.poll.codex.CodexQuotaError("request_failed")
        reply = self.command("sign-in", CX, TICKET, expected)
        self.assertTrue(reply["ok"])
        self.assertEqual((reply["id"], reply["warning"], reply["count"]), (expected, "request_failed", 0))
        self.cx_identity.assert_called_once()
        self.cx_login.assert_called_once()
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile=PROFILE, id=expected)])
            self.assertIsNone(self.poll.timeline.index(db, NOW).active_id)

    def test_antigravity_keeps_verified_identity_when_limits_offline_or_account_changes(self):
        aid = self.reserve(AG, A)["entries"][0]["id"]
        self.ag_limits.side_effect = self.poll.agy.AgyQuotaError("no_limits")
        result = self.command("sign-in", AG, TICKET)
        self.assertTrue(result["ok"] and result["existing"] and result["verified"])
        self.assertEqual((result["id"], result["count"], result["warning"]), (aid, 0, "no_limits"))
        self.ag_limits.side_effect = None
        self.ag_limits.return_value = reading(B, AG)
        changed = self.command("sign-in", AG, OTHER)
        self.assertEqual((changed["id"], changed["warning"]), (aid, "account_changed"))
        with self.db() as db:
            self.assertEqual([r["id"] for r in self.local.records(db, AG)], [aid])
            self.assertEqual(self.local.setting(db, "reserved:" + aid), 0)
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_antigravity_no_account_switch_or_fallback_on_existing_login(self):
        aid = self.command("join-current", AG)["id"]
        self.ag_login.side_effect = self.poll.agy.AgyQuotaError("already_signed_in")
        self.assertEqual(self.command("sign-in", AG, TICKET), dict(ok=False, error="already_signed_in"))
        self.ag_login.side_effect = None
        self.ag_login.return_value = dict(email=None, plan=None)
        self.assertEqual(self.command("sign-in", AG, OTHER)["error"], "unverified")
        self.ag_identity.assert_called_once()
        self.ag_limits.assert_not_called()
        self.cx_login.assert_not_called()
        with self.db() as db:
            self.assertEqual(self.local.info(db)["count"], 1)
            self.assertEqual(db.execute("SELECT aid FROM agy_live").fetchone(), (aid,))
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_antigravity_count_only_keeps_verified_account_without_fabricating_percent(self):
        window = dict(key="extra-credit", observedAt=NOW, remaining=None, remainingAmount=23, resetAt=None)
        self.ag_limits.return_value = dict(email=A, plan=None, windows=[dict(window, private=A)])
        joined = self.command("sign-in", AG, TICKET)
        self.assertTrue(joined["ok"] and joined["verified"])
        self.assertEqual(joined["count"], 0)
        self.assertEqual(joined["transient"], [window])
        self.assertNotIn(A, json.dumps(joined))
        self.ag_limits.return_value = dict(email=None, plan=None, windows=[window])
        anonymous = self.command("direct", AG)
        self.assertFalse(anonymous["verified"])
        self.assertIsNone(anonymous["id"])
        with self.db() as db:
            self.assertEqual([r["id"] for r in self.local.records(db, AG)], [joined["id"]])
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_antigravity_reservation_waits_for_current_login_before_accepting_native_quota(self):
        aid = self.reserve(AG, A)["entries"][0]["id"]
        quota = dict(account=A, plan="Ultra", available=True, updated=NOW,
                     windows=[dict(id="antigravity-gemini-weekly", remaining_pct=63, reset=NOW+500)])
        path = self.state / "provider_quota_cache.json"
        path.write_text(json.dumps({"providers": {AG: {"quota": quota}}}), encoding="utf8")
        self.assertTrue(self.command("cache")["ok"])
        with self.db() as db:
            self.assertEqual(self.local.setting(db, "reserved:" + aid), 1)
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.assertEqual(self.command("join-current", AG)["id"], aid)
        self.assertTrue(self.command("cache")["ok"])
        with self.db() as db:
            self.assertEqual(self.local.setting(db, "reserved:" + aid), 0)
            self.assertEqual([(r[0], r[3]) for r in self.local.points(db, AG, NOW)], [(aid, 63)])


if __name__ == "__main__":
    unittest.main()
