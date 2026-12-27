"""Synthetic private homes and a memory-only agy double. No executable is run."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
REFRESH = "1//synthetic-grant-only"
ACCESS = "simulated-authorization"
EMAIL = "verified@example.invalid"
UNIFIED = "antigravity-oauth-token-unified"
LEGACY = "antigravity-oauth-token"
STATUS = ("login", "--status")
USAGE = ("usage", "--json")
VERSION = ("--version",)


class Child:
    def __init__(self, status, text):
        self.stdout = io.BytesIO(text.encode("utf-8"))
        self.code = status

    def poll(self):
        return self.code

    def wait(self, timeout):
        return self.code


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import quota_agy_grant as grants
        self.grants = grants
        self.cli = grants.cli
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.exe = self.root / "simulated.exe"
        self.exe.touch()
        self.state = self.root / "state"
        self.state.mkdir()
        self.default = self.root / "default"
        self.default.mkdir()
        (self.default / "keep").write_text("untouched")
        self.enterContext(patch.dict(os.environ, HOME=str(self.default), USERPROFILE=str(self.default),
                                     GEMINI_HOME=str(self.default), AGY_UNIFIED_LOGIN="untrusted",
                                     GEMINI_API_KEY=ACCESS, HTTPS_PROXY=ACCESS))
        self.enterContext(patch.object(self.cli, "_checked_binaries", set()))
        self.popen = self.enterContext(patch.object(subprocess, "Popen", side_effect=self.launch))
        self.stream = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stream))
        self.enterContext(contextlib.redirect_stderr(self.stream))
        self.calls, self.dirs, self.seeded, self.status_calls = [], [], [], 0
        self.fixture = "normal"

    def tearDown(self):
        self.assertEqual(self.stream.getvalue(), "")
        self.assertEqual(list(self.default.iterdir()), [self.default / "keep"])
        self.assertEqual((self.default / "keep").read_text(), "untouched")

    def launch(self, cmd, **opts):
        env, root = opts["env"], opts["cwd"]
        self.calls.append((tuple(cmd[1:]), env.get("AGY_UNIFIED_LOGIN")))
        self.dirs.append(root)
        operation, mode = self.calls[-1]
        if operation == VERSION:
            return Child(0, "1.5.27" if self.fixture == "unsupported" else "1.6.4")
        folder = root / ".gemini" / "antigravity-cli"
        store = folder / (UNIFIED if mode == "1" else LEGACY)
        if operation == STATUS:
            self.status_calls += 1
            if self.fixture == "anonymous":
                return Child(0, "Signed in.")
            if self.fixture == "api":
                return Child(0, "Signed in with an API key.")
            if self.fixture == "signed-out":
                return Child(1, "Not signed in.")
            email = "other@example.invalid" if self.fixture == "switch" and self.status_calls > 1 else EMAIL
            return Child(0, f"Signed in as {email} (Google OAuth).")
        if operation != USAGE:
            return Child(1, "unexpected")
        original = json.loads(store.read_text(encoding="ascii"))
        token = original["token"]
        if not token.get("access_token"):
            self.seeded.append((root, original.copy(), (folder / (UNIFIED+"-session")).exists()))
            if self.fixture == "invalid" or (self.fixture == "legacy" and mode == "1"):
                return Child(1, 'Error: oauth2: "invalid_grant"')
            if self.fixture == "json-rejection":
                store.unlink()
                return Child(0, '{"status":"ERROR","error":{"code":"invalid_grant"}}')
            if self.fixture == "network":
                return Child(1, "temporary error " + REFRESH)
            if self.fixture == "timeout":
                raise subprocess.TimeoutExpired(cmd, 1, output=REFRESH)
            if self.fixture == "invalid-client":
                return Child(1, 'Error: oauth2: "invalid_client"')
            if self.fixture == "unchanged":
                return Child(0, "ignored")
            if self.fixture == "bad-json":
                store.write_text("{" + REFRESH)
                return Child(0, "ignored")
            renewed = dict(original, token=dict(token, access_token=ACCESS, refresh_token=REFRESH + ".rotated"))
            if self.fixture == "empty":
                renewed["token"]["access_token"] = ""
            if self.fixture == "missing-refresh":
                renewed["token"].pop("refresh_token")
            if self.fixture == "swapped":
                renewed["unified"] = mode != "1"
            store.write_text(json.dumps(renewed), encoding="ascii")
            if self.fixture == "hardlink":
                os.link(store, self.root / "alias")
            if self.fixture == "no-quota":
                return Child(1, "No quotas available.")
            fraction = 0.99  # Never use this first, unverified interval.
        else:
            if self.fixture == "no-quota":
                return Child(1, "No quotas available.")
            if self.fixture == "malformed":
                return Child(0, '{"private":"' + ACCESS + '"}')
            fraction = 0.4
        groups = [] if self.fixture == "empty-groups" else [
            dict(buckets=[dict(id="gemini-weekly", remaining_fraction=fraction)])]
        return Child(0, json.dumps(dict(status="SUCCESS", command=dict(name="usage", data=dict(
            email="ignored@example.invalid", plan=ACCESS, groups=groups)))))

    def request(self, mode=None, token=REFRESH):
        return self.grants.import_grant(self.exe, self.state, token, mode)

    def assert_error(self, code, mode=None, token=REFRESH):
        with self.assertRaises(self.cli.AgyQuotaError) as failure:
            with self.request(mode, token):
                self.fail("unverified grant")
        self.assertEqual(failure.exception.code, code)
        self.assertIsNone(failure.exception.__context__)
        for value in (REFRESH, ACCESS, EMAIL):
            self.assertNotIn(value, "".join(traceback.format_exception(failure.exception)))
        self.assertFalse(list((self.state / "agy-profiles").glob("*")))

    def assert_isolated(self):
        for item in self.popen.call_args_list:
            opts, args = item.kwargs, item.args[0]
            env = opts["env"]
            self.assertEqual(args[0], str(self.exe))
            self.assertFalse(opts["shell"])
            self.assertEqual(opts["stdin"], subprocess.DEVNULL)
            self.assertEqual(env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
            self.assertEqual(opts["cwd"].parent, self.state / "agy-profiles")
            self.assertEqual(Path(env["GEMINI_HOME"]), opts["cwd"] / ".gemini")
            for key in ("HOME","USERPROFILE","TMP","TEMP","TMPDIR"):
                self.assertEqual(Path(env[key]), opts["cwd"])
            if tuple(args[1:]) == USAGE:
                self.assertEqual(env["AGY_CLI_NONINTERACTIVE_HEADLESS"], "1")
            for value in (REFRESH, ACCESS, EMAIL, "untrusted"):
                self.assertNotIn(value, repr(item))

    def test_verified_unified_and_later_refresh_using_existing_api(self):
        with self.request() as grant:
            self.assertEqual(grant.account["email"], EMAIL)
            self.assertIsNone(grant.account["plan"])
            row, = grant.account["windows"]
            self.assertEqual((row["key"], row["remaining"]), ("gemini-weekly", 40))
            self.assertNotIn(ACCESS, repr(grant.account))
            self.assertNotIn(REFRESH, repr(grant.account))
            directory, seed, marker = self.seeded[0]
            self.assertEqual(directory, grant.directory)
            self.assertTrue(marker)
            self.assertEqual(seed, dict(unified=True, auth_method="consumer",
                                        token=dict(refresh_token=REFRESH, token_type="Bearer")))
            grant.verify()
            grant.keep()
        self.assertTrue(directory.exists())
        self.assertEqual(self.calls, [(VERSION,None), (USAGE,"1"), (STATUS,"1"), (USAGE,"1"), (STATUS,"1")])
        data = self.cli.read_account(self.exe, directory, isolated=True, matches=lambda email:email == EMAIL)
        self.assertEqual(data["email"], EMAIL)
        self.assertEqual(self.calls[-3:], [(STATUS,"1"),(USAGE,"1"),(STATUS,"1")])
        self.assert_isolated()

    def test_explicit_legacy_skips_unified_and_stays_legacy(self):
        with self.request(False) as grant:
            self.assertFalse(self.seeded[0][-1])
            self.assertNotIn("unified", self.seeded[0][1])
            grant.keep()
        self.cli.read_account(self.exe, grant.directory, isolated=True)
        self.assertEqual([mode for command,mode in self.calls if command != VERSION], ["0"]*7)
        self.assert_isolated()

    def test_only_a_rejected_unspecified_grant_can_retry_in_a_new_home(self):
        self.fixture = "legacy"
        with self.request() as grant:
            original, success = self.seeded
            self.assertNotEqual(original[0], success[0])
            self.assertFalse(original[0].exists())
            self.assertEqual(grant.directory, success[0])
            self.assertEqual(grant.account["email"], EMAIL)
        self.assertEqual(self.calls[:3], [(VERSION,None),(USAGE,"1"),(USAGE,"0")])
        self.assertFalse(grant.directory.exists())
        self.assert_isolated()

    def test_no_fallback_on_explicit_mode_or_other_errors(self):
        for fixture, mode, error in (("invalid",True,"invalid_grant"), ("invalid",False,"invalid_grant"),
                                    ("network",None,"request_failed"), ("invalid-client",None,"request_failed"),
                                    ("timeout",None,"timeout"), ("bad-json",None,"protocol"),
                                    ("unchanged",None,"unverified"), ("empty",None,"unverified"),
                                    ("missing-refresh",None,"unverified"), ("swapped",None,"unverified")):
            with self.subTest(fixture=fixture, mode=mode):
                self.fixture = fixture
                self.seeded.clear()
                self.assert_error(error,mode)
                self.assertEqual(len(self.seeded),1)
        self.fixture = "json-rejection"
        self.seeded.clear()
        self.assert_error("invalid_grant")
        self.assertEqual(len(self.seeded),2)

    def test_no_identity_or_malformed_quota_or_switch_fails(self):
        for self.fixture, code in (("api","no_account"), ("anonymous","unverified"), ("malformed","protocol"),
                                   ("signed-out","no_account"), ("switch","account_changed")):
            with self.subTest(fixture=self.fixture):
                self.status_calls = 0
                self.assert_error(code)

    def test_verified_persisted_login_without_limits(self):
        for self.fixture in ("no-quota","empty-groups"):
            with self.request() as grant:
                self.assertEqual(grant.account,dict(email=EMAIL,plan=None,windows=[]))
                self.assertEqual(self.calls[-3:],[(STATUS,"1"),(USAGE,"1"),(STATUS,"1")])
            self.assertFalse(grant.directory.exists())

    def test_caller_rollback_deletes_only_owned_files(self):
        with self.assertRaisesRegex(RuntimeError,"rollback"):
            with self.request() as grant:
                (grant.directory / "unrelated").write_text("keep")
                raise RuntimeError("rollback")
        self.assertEqual(list(grant.directory.iterdir()), [grant.directory / "unrelated"])

    def test_replaced_authorization_between_verification_and_commit(self):
        with self.assertRaisesRegex(self.cli.AgyQuotaError, "account_changed"):
            with self.request() as grant:
                path = grant.directory / ".gemini" / "antigravity-cli" / UNIFIED
                record = json.loads(path.read_text())
                record["token"]["access_token"] = "synthetic-different-grant"
                path.write_text(json.dumps(record))
                grant.verify()
        self.assertFalse(grant.directory.exists())

    def test_unverified_directory_acl_refuses_before_writing_or_starting(self):
        with patch.object(self.grants, "_private", side_effect=self.cli.AgyQuotaError("isolation_failed")):
            self.assert_error("isolation_failed")
        self.popen.assert_not_called()

    def test_invalid_grant_classification_excludes_transient_and_success_messages(self):
        check = self.grants._rejected
        self.assertTrue(check(0, b'{"status":"ERROR","error":{"message":"oauth2: invalid_grant"}}'))
        self.assertFalse(check(0, b'{"status":"SUCCESS","error":"invalid_grant"}'))
        self.assertFalse(check(1, b"transport error: invalid_grant_unrelated"))
        self.assertFalse(check(1, b"invalid_client"))

    def test_hardlinks_and_replaced_home_fail_closed(self):
        self.fixture = "hardlink"
        self.assert_error("invalid_profile")
        self.assertTrue((self.root / "alias").is_file())
        self.fixture = "normal"
        with self.assertRaisesRegex(self.cli.AgyQuotaError,"cleanup_failed"):
            with self.request() as grant:
                grant.directory.rename(self.root / "original")
                grant.directory.mkdir()
                (grant.directory / "keep").touch()
                with self.assertRaisesRegex(self.cli.AgyQuotaError,"invalid_profile"):
                    grant.verify()
        self.assertTrue((grant.directory / "keep").exists())

    def test_unsupported_and_invalid_grants_never_sent(self):
        for token in ("",None,"plain","1//short",REFRESH+" ",REFRESH+"\\path",REFRESH+"X"*8192):
            self.assert_error("invalid_argument",token=token)
        self.assert_error("invalid_argument",mode=1)
        self.popen.assert_not_called()
        self.fixture = "unsupported"
        self.assert_error("unsupported_cli")
        self.assertEqual(self.calls, [(VERSION,None)])
        self.assertFalse(self.seeded)


if __name__ == "__main__":
    unittest.main()
