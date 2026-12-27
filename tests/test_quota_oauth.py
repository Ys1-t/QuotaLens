"""Offline device grants. The server, persisted identity and quota are synthetic."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000
TICKET, OTHER = "a" * 32, "b" * 32
EMAIL, SECRET = "person@example.invalid", "sensitive-synthetic-response"
CODE = "Q4MT-2X7W"
URL = "https://auth.openai.com/codex/device"
LOGIN = "12345678-1234-1234-1234-123456789abc"


def frames():
    return [
        {"id": 1, "result": {"userAgent": SECRET}},
        {"id": 2, "result": {"account": None}},
        {"id": 3, "result": {"type": "chatgptDeviceCode", "loginId": LOGIN, "userCode": CODE,
                             "verificationUrl": URL, "extra": SECRET}},
        {"method": "account/updated", "params": {"data": SECRET}},
        {"method": "account/login/completed", "params": {"loginId": LOGIN, "success": True, "error": None}},
    ]


class Lines(io.BytesIO):
    def __init__(self, messages, stall):
        super().__init__(b"".join((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n" for m in messages))
        self.stall = stall
        self.killed = threading.Event()

    def readline(self, *args):
        data = super().readline(*args)
        if self.stall and not data:
            self.killed.wait(timeout=3)
        return data


class Input(io.BytesIO):
    def close(self):
        self.commands = [json.loads(line) for line in self.getvalue().splitlines()]
        super().close()


class Server:
    def __init__(self, messages, stall):
        self.stdin = Input()
        self.stdout = Lines(messages, stall)
        self.returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = 1
        self.stdout.killed.set()

    def wait(self, timeout):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class DeviceGrantTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import quota_oauth as oauth
        import quota_local_agy as agy
        self.auth, self.local, self.poll = oauth, oauth.local, oauth.poll
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.state = self.home / ".tokei-accounts"
        self.default = self.home / ".codex"
        self.default.mkdir()
        (self.default / "keep").write_text("untouched", encoding="ascii")
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.default), OPENAI_API_KEY=SECRET,
                                    HOME=str(self.home), USERPROFILE=str(self.home)))
        mock = self.enterContext
        mock(patch.object(oauth.time, "time", return_value=NOW))
        mock(patch.object(self.local, "_migration_codex", return_value=[]))
        mock(patch.object(agy, "migrate", return_value=[]))
        self.exe = self.home / "synthetic.exe"
        self.discover = mock(patch.object(self.poll.discovery, "executable", return_value=self.exe))
        self.start = mock(patch.object(subprocess, "Popen", side_effect=self.launch))
        self.identity = mock(patch.object(oauth.cli, "read_identity", return_value=dict(email=EMAIL, plan="plus")))
        self.limits = mock(patch.object(oauth.cli, "read_account", return_value=dict(
            email=EMAIL, plan="plus", windows=[dict(key="weekly", remaining=77, observedAt=NOW, resetAt=NOW+1800)])))
        self.messages, self.stall, self.codes = frames(), False, []
        self.address = self.local._address("codex", EMAIL)

    def launch(self, args, **kwargs):
        self.cmd, self.options = args, kwargs
        self.directory = Path(kwargs["env"]["CODEX_HOME"])
        self.settings = (self.directory / "config.toml").read_text(encoding="ascii")
        self.proc = Server(self.messages, self.stall)
        return self.proc

    def db(self):
        return self.local.ledger(self.home, self.state, NOW)

    def grant(self, expected=None, emit=None):
        return self.auth.dispatch(self.home, self.state, TICKET, expected, emit or self.codes.append)

    def reserve(self):
        with self.db() as db:
            return self.auth.signup._reserve(db, "codex", [(self.address, "per***@example.invalid")], NOW)["entries"][0]["id"]

    def assert_clean(self):
        self.assertEqual((self.default / "keep").read_text(encoding="ascii"), "untouched")
        self.assertEqual(list((self.state / "codex-profiles").glob("*")), [])
        with self.db() as db:
            self.assertFalse(self.local.profiles(db))
            self.assertFalse(db.execute("SELECT 1 FROM local_settings WHERE key GLOB 'signin:*'").fetchone())

    def test_official_request_sequence_masked_binding_and_no_default_change(self):
        expected = self.reserve()
        self.messages[2]["result"]["verificationUrl"] += "/"
        response = self.grant(expected)
        self.assertEqual(response, dict(ok=True, platform="codex", id=expected, count=1, verified=True, existing=True))
        self.assertEqual(self.codes, [CODE])
        self.assertEqual(self.directory.parent, self.state / "codex-profiles")
        self.assertIn('cli_auth_credentials_store = "file"', self.settings)
        self.assertIn('forced_login_method = "chatgpt"', self.settings)
        self.assertEqual(self.cmd[-1], "app-server")
        self.assertFalse(self.options["shell"])
        self.assertEqual(self.options["stderr"], subprocess.DEVNULL)
        self.assertNotIn("OPENAI_API_KEY", self.options["env"])
        commands = self.proc.stdin.commands
        self.assertEqual([cmd["method"] for cmd in commands],
                         ["initialize", "initialized", "account/read", "account/login/start"])
        self.assertEqual(commands[2]["params"], {"refreshToken": False})
        self.assertEqual(commands[3]["params"], {"type":"chatgptDeviceCode"})
        self.assertEqual(self.identity.call_args.args, (self.exe, self.directory))
        self.assertEqual(self.limits.call_args.args, (self.exe, self.directory))
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile=self.directory.name, id=expected)])
            self.assertEqual(self.local.setting(db, "reserved:" + expected), 0)
            self.assertIsNone(self.poll.timeline.index(db, NOW).active_id)
            self.assertEqual(len(list(self.local.points(db, "codex", NOW))), 1)
            persisted = "\n".join(db.iterdump())
        for value in (CODE, LOGIN, URL, EMAIL, SECRET):
            self.assertNotIn(value, repr((self.cmd, commands, response, self.settings, persisted)))

    def test_malformed_urls_codes_and_grant_types_never_reach_ui(self):
        for field, values in (
            ("verificationUrl", ["http"+URL[5:], URL+"?a=1", URL+"//", URL+"#test",
                                 URL.replace(".com/", ".com.invalid/"), None]),
            ("userCode", ["short", "A"*21, "A"*8+"\n", "abcde-123", "ＡBCDE-FGH", "--------", None, 123]),
            ("loginId", ["", None, "with space", "Z"*129]),
            ("type", ["chatgpt", "apiKey", None]),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.messages = frames()
                    self.messages[2]["result"][field] = value
                    self.assertEqual(self.grant(), dict(ok=False, error="protocol"))
                    self.assert_clean()
        self.assertEqual(self.codes, [])
        self.identity.assert_not_called()

    def test_completion_must_be_matching_success_without_error(self):
        for patch_data, error in (({"loginId": None}, "protocol"), ({"loginId":"other"}, "protocol"),
                                  ({"success": 1}, "protocol"), ({"success":False}, "login_failed"),
                                  ({"error": SECRET}, "login_failed")):
            with self.subTest(change=patch_data):
                self.messages, self.codes = frames(), []
                self.messages[-1]["params"].update(patch_data)
                self.assertEqual(self.grant(), dict(ok=False, error=error))
                self.assertEqual(self.codes, [CODE])
                self.assert_clean()
        self.identity.assert_not_called()
        self.limits.assert_not_called()

    def test_wrong_sequence_unsupported_duplicate_or_oversize_reply_fails_closed(self):
        for message, error in (
            ({"id": 3, "error": {"code":-32602, "message": SECRET}}, "device_unsupported"),
            ({"id": 3, "error": {"code":-32000, "message": SECRET}}, "login_failed"),
            ({"id": 4, "result":{}}, "protocol"), ({"id": 3, "method":"approval"}, "protocol"),
            (frames()[-1], "protocol"), (b'{"id":3,"id":3,"result":{}}', "protocol"),
            (b'{"id":3,"result":{"number":NaN}}', "protocol"),
            (b"x"*132000, "protocol"), (b"bad json", "protocol"),
        ):
            self.messages = [*frames()[:2], message]
            self.assertEqual(self.grant(), dict(ok=False, error=error))
            self.assert_clean()
        self.assertEqual(self.codes, [])
        self.messages = frames()[:3] * 2
        self.assertEqual(self.grant(), dict(ok=False, error="protocol"))
        self.assertEqual(self.codes, [CODE])
        self.identity.assert_not_called()

    def test_cancel_from_another_connection_shares_browser_ticket(self):
        self.messages, self.stall = frames()[:3], True
        checks = []
        def emit(code):
            checks.append(self.poll.dispatch(self.home, self.state, ["sign-in", "codex", OTHER]))
            checks.append(self.poll.dispatch(self.home, self.state, ["cancel-login", OTHER]))
            checks.append(self.poll.dispatch(self.home, self.state, ["cancel-login", TICKET]))
        self.assertEqual(self.grant(emit=emit), dict(ok=False, error="cancelled"))
        self.assertEqual(checks, [dict(ok=False, error="login_in_progress"),
                                  dict(ok=False, error="not_waiting"), dict(ok=True)])
        self.assertTrue(self.proc.stdout.killed.is_set())
        self.identity.assert_not_called()
        self.assert_clean()

    def test_timeout_and_disconnected_ui_cleanup(self):
        self.messages, self.stall = frames()[:3], True
        with patch.object(self.auth, "_TIMEOUT", .1):
            self.assertEqual(self.grant(), dict(ok=False, error="timeout"))
        self.assertTrue(self.proc.stdout.killed.is_set())
        self.assert_clean()
        self.assertEqual(self.grant(emit=lambda _:False), dict(ok=False, error="cancelled"))
        self.assert_clean()

    def test_existing_or_ambiguous_preflight_does_not_start_login(self):
        for result in ({"account":{"type":"apiKey"}}, {"account":{"type":"chatgpt"}},
                       {"account": None, "userId": SECRET}, {}):
            self.messages[1]["result"] = result
            self.assertEqual(self.grant(), dict(ok=False, error="isolation_failed"))
            self.assertEqual(self.proc.stdin.commands[-1]["method"], "account/read")
            self.assert_clean()
        self.assertEqual(self.codes, [])

    def test_wrong_identity_and_late_cancel_preserve_reservation(self):
        aid = self.reserve()
        self.identity.return_value = dict(email="other@example.invalid", plan="plus")
        self.assertEqual(self.grant(aid), dict(ok=False, error="identity_mismatch"))
        self.assert_clean()
        def cancel(*args, **kwargs):
            self.poll.dispatch(self.home, self.state, ["cancel-login", TICKET])
            return dict(email=EMAIL, plan="plus")
        self.identity.side_effect = cancel
        self.assertEqual(self.grant(aid), dict(ok=False, error="cancelled"))
        self.assert_clean()
        with self.db() as db:
            self.assertEqual(self.local.setting(db, "reserved:"+aid), 1)
            self.assertEqual(len(self.local.records(db, "codex")), 1)
        self.limits.assert_not_called()

    def test_replaced_directory_is_not_removed(self):
        def replace(*args, **kwargs):
            self.directory.rename(self.directory.parent / "original")
            self.directory.mkdir()
            (self.directory / "keep").write_text("external", encoding="ascii")
            return dict(email=EMAIL, plan="plus")
        self.identity.side_effect = replace
        self.assertEqual(self.grant(), dict(ok=False, error="invalid_profile"))
        self.assertEqual((self.directory / "keep").read_text(encoding="ascii"), "external")
        self.limits.assert_not_called()

    def test_preexisting_profile_is_neither_used_nor_removed(self):
        with self.db():
            occupied = self.auth.profiles._allocate(self.state)
        (occupied / "keep").write_text("untouched", encoding="ascii")
        with patch.object(self.auth.profiles, "_allocate", return_value=occupied):
            self.assertEqual(self.grant(), dict(ok=False, error="invalid_profile"))
        self.assertEqual((occupied / "keep").read_text(encoding="ascii"), "untouched")
        self.start.assert_not_called()

    def test_unexpected_identity_error_does_not_escape_or_bind(self):
        self.identity.side_effect = self.auth.cli.CodexQuotaError(SECRET)
        self.assertEqual(self.grant(), dict(ok=False, error="login_failed"))
        self.limits.assert_not_called()
        self.assert_clean()

    def test_late_success_defers_limits_instead_of_exceeding_deadline(self):
        with patch.object(self.auth, "_TIMEOUT", 10):
            reply = self.grant()
        self.assertTrue(reply["ok"] and reply["verified"])
        self.assertEqual((reply["count"], reply["warning"]), (0, "timeout"))
        self.limits.assert_not_called()

    def test_verified_login_survives_unavailable_limits(self):
        self.limits.return_value = dict(email=EMAIL, plan="plus", windows=[])
        reply = self.grant()
        self.assertTrue(reply["ok"] and reply["verified"])
        self.assertEqual((reply["count"], reply["warning"], reply["existing"]), (0, "no_limits", False))
        with self.db() as db:
            self.assertEqual(self.local.profiles(db)[0]["id"], reply["id"])
            self.assertFalse(list(self.local.points(db, "codex", NOW)))

    def test_invalid_paused_or_unknown_target_rejected_before_process(self):
        self.assertEqual(self.grant("invalid")["error"], "invalid_argument")
        self.assertEqual(self.grant("a"*16)["error"], "identity_mismatch")
        aid = self.reserve()
        with self.db() as db:
            self.local.set_value(db, "paused-profile:"+aid, 1)
        self.assertEqual(self.grant(aid)["error"], "profile_paused")
        self.start.assert_not_called()
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
