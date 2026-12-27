"""Offline AGY quota fixtures. Only synthetic, isolated Python subprocesses run."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import quota_agy_cli as cli
finally:
    sys.path.pop(0)


EXE = Path(__file__).resolve().parent / "synthetic agy.exe"
HOME = EXE.parent / "synthetic user"
NOW = 1_800_000_000
PRIVATE = "synthetic-private-value"
POPEN = subprocess.Popen


def fixture(*groups):
    return json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {
        "groups": groups, "email": "ignored@example.invalid", "plan": PRIVATE,
    }}})


SAMPLE = fixture(
    {"name": "Gemini Models", "description": PRIVATE, "buckets": [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.433333333333,
         "reset_time": "2027-01-15T17:00:00+08:00"},
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0,
         "reset_time": "2027-01-15T09:00:00Z"},
    ]},
    {"name": "Claude and GPT models", "buckets": [
        {"id": "3p-5h", "window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
        {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.31},
    ]},
    {"name": "Gemini Argon", "buckets": [
        {"id": "gemini-argon-wtu-weekly", "remaining_fraction": 0.68},
    ]},
    {"name": PRIVATE, "buckets": [
        {"id": "extra-daily", "remaining_fraction": 0.5, "name": PRIVATE},
        {"id": "extra-credit", "remaining_amount": 23},
    ]},
)

STUB = r"""
import os, sys, time
i, mode, sample = sys.argv[1:]
assert not sys.stdin.buffer.read()
assert os.environ["HOME"].endswith("synthetic user")
assert os.environ["USERPROFILE"] == os.environ["HOME"]
assert not {"GEMINI_API_KEY", "GEMINI_HOME", "GOOGLE_API_KEY", "HTTPS_PROXY"} & set(os.environ)
private = "synthetic-private-value"
print(private, file=sys.stderr)
if i != "1":
    if mode == "signed_out":
        sys.exit(1)
    if mode == "status_error":
        sys.exit(2)
    if mode == "api":
        print("Signed in (Gemini API key).")
    elif mode == "anonymous" or mode == "lost" and i == "2":
        print("Signed in.")
    elif mode == "ambiguous":
        print("Signed in as first@example.invalid (Google OAuth).")
        print("Signed in as second@example.invalid (Google OAuth).")
    elif mode == "warning":
        print("Warning: Signed in as first@example.invalid (Google OAuth).")
    else:
        user = "Switched" if mode == "switch" and i == "2" else "A.B+Test"
        print("Signed in as " + user + "@Example.invalid (Google OAuth).",
              file=sys.stderr if i == "2" else sys.stdout)
elif mode == "hang":
    print("partial", end="", flush=True)
    time.sleep(40)
elif mode == "oversize":
    print(private * 40000)
elif mode == "malformed":
    print(private)
elif mode == "rejected":
    sys.exit(1)
else:
    print(sample)
"""


class AgyQuotaTests(unittest.TestCase):
    def run_stub(self, mode="ok", sample=SAMPLE, timeout=5, identity_only=False):
        children = []

        def launch(args, **kwargs):
            step = len(children)
            if identity_only:
                self.assertEqual(step, 0)
            command = ["usage", "--json"] if step == 1 else ["login", "--status"]
            self.assertEqual(args, [str(EXE), *command])
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs["cwd"], EXE.parent)
            self.assertNotIn(PRIVATE, repr((args, kwargs)))
            child = POPEN([sys.executable, "-B", "-I", "-S", "-u", "-c", STUB,
                           str(step), mode, sample], **kwargs)
            children.append(child)
            return child

        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(GEMINI_API_KEY=PRIVATE, GEMINI_HOME=PRIVATE, GOOGLE_API_KEY=PRIVATE, HTTPS_PROXY=PRIVATE)
        stream = io.StringIO()
        with (patch.object(cli.subprocess, "Popen", side_effect=launch),
              patch.object(cli.os, "environ", env), patch.object(cli.time, "time", return_value=NOW),
              contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream)):
            try:
                read = cli.read_identity if identity_only else cli.read_account
                result = read(EXE, HOME, timeout=timeout)
                self.assertEqual(len(children), 1 if identity_only else 3)
                self.assertNotIn(PRIVATE, repr(result))
                return result
            finally:
                self.assertEqual(stream.getvalue(), "")
                if mode in {"signed_out", "status_error", "api"}:
                    self.assertEqual(len(children), 1)
                for proc in children:
                    self.assertIsNotNone(proc.poll())
                    self.assertTrue(proc.stdout.closed)

    def failure(self, mode, code, **kwargs):
        with self.assertRaises(cli.AgyQuotaError) as caught:
            self.run_stub(mode, **kwargs)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        self.assertIsNone(error.__context__)
        self.assertNotIn(PRIVATE, "".join(traceback.format_exception(error)))

    def test_independent_windows_and_account(self):
        result = self.run_stub()
        self.assertEqual(result["email"], "a.b+test@example.invalid")
        self.assertIsNone(result["plan"])
        by_key = {row["key"]: row for row in result["windows"]}
        self.assertEqual({k: r["remaining"] for k, r in by_key.items()}, {
            "gemini-weekly": 43.333333, "gemini-5h": 0, "3p-5h": 100, "3p-weekly": 31,
            "gemini-argon-weekly": 68, "extra-daily": 50, "extra-credit": None,
        })
        self.assertEqual({row["observedAt"] for row in by_key.values()}, {NOW})
        self.assertEqual(by_key["gemini-weekly"]["resetAt"], NOW + 3600)
        self.assertEqual(by_key["gemini-5h"]["resetAt"], by_key["gemini-weekly"]["resetAt"])
        self.assertIsNone(by_key["3p-5h"]["resetAt"])
        self.assertIsNone(by_key["3p-weekly"]["resetAt"])
        self.assertEqual(by_key["extra-credit"]["remainingAmount"], 23)

    def test_identity_unverified_and_switch(self):
        for mode in ("anonymous", "lost", "warning", "ambiguous"):
            with self.subTest(mode=mode):
                self.assertIsNone(self.run_stub(mode)["email"])
        self.failure("switch", "account_changed")

    def test_identity_only_checks_status_once_without_requesting_usage(self):
        self.assertEqual(self.run_stub(identity_only=True),
                         {"email": "a.b+test@example.invalid", "plan": None})
        for mode in ("anonymous", "warning", "ambiguous"):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_stub(mode, identity_only=True), {"email": None, "plan": None})

    def test_identity_errors_and_no_login_fallback(self):
        self.failure("signed_out", "no_account", identity_only=True)
        self.failure("api", "no_account", identity_only=True)
        self.failure("status_error", "unavailable", identity_only=True)
        with patch.object(cli.subprocess, "Popen", side_effect=OSError(PRIVATE)) as launch:
            with self.assertRaisesRegex(cli.AgyQuotaError, "^timeout$"):
                cli.read_identity(EXE, HOME, timeout=0)
            launch.assert_not_called()
            with self.assertRaisesRegex(cli.AgyQuotaError, "^unavailable$") as caught:
                cli.read_identity(EXE, HOME)
            self.assertIsNone(caught.exception.__context__)
            self.assertEqual(launch.call_count, 1)

    def test_signed_out_or_key_mode_does_not_request_usage(self):
        self.failure("signed_out", "no_account")
        self.failure("api", "no_account")
        self.failure("status_error", "unavailable")

    def test_unknown_fraction_not_exhausted_and_disabled_not_active(self):
        bad = [{"id": "bad", "remaining_fraction": value}
               for value in (False, None, "0.1", -1, float("nan"), float("inf"), 50)]
        bad += [{"id": "bad", "disabled": True, "remaining_fraction": 0.9},
                {"id": "bad", "remaining_amount": True},
                {"id": "bad", "remaining_amount": -1},
                {"id": "invalid id", "remaining_fraction": 0.6}]
        rows = cli._windows(fixture({"buckets": bad + [{"id": "daily", "remaining_amount": 0}]}), NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["remainingAmount"], 0)
        self.assertIsNone(rows[0]["remaining"])
        self.failure("ok", "no_limits", sample=fixture({"description": PRIVATE, "buckets": []}))

    def test_protocol_errors_are_redacted(self):
        self.failure("malformed", "protocol")
        self.failure("oversize", "protocol")
        self.failure("rejected", "request_failed")
        self.failure("ok", "request_failed", sample=json.dumps({"status": "ERROR", "error": PRIVATE}))
        self.failure("ok", "protocol", sample=SAMPLE.replace('"usage"', '"other"'))
        self.failure("ok", "protocol", sample=fixture({"buckets": [
            {"id": "gemini-argon-weekly", "remaining_fraction": 0.2},
            {"id": "gemini-argon-wtu-weekly", "remaining_fraction": 0.8},
        ]}))

    def test_timeout_kills_partial_output_and_closes_pipe(self):
        started = time.monotonic()
        self.failure("hang", "timeout", timeout=0.6)
        self.assertLess(time.monotonic() - started, 3)

    def test_spawn_failure_and_no_shell_fallback(self):
        with patch.object(cli.subprocess, "Popen", side_effect=OSError(PRIVATE)) as launch:
            for bad in (Path("agy"), EXE.with_suffix(".cmd"), EXE.with_suffix(".bat"), EXE.with_suffix(".ps1")):
                with self.assertRaisesRegex(cli.AgyQuotaError, "^unavailable$"):
                    cli.read_account(bad, HOME)
            with self.assertRaisesRegex(cli.AgyQuotaError, "^timeout$"):
                cli.read_account(EXE, HOME, timeout=0)
            launch.assert_not_called()
            with self.assertRaisesRegex(cli.AgyQuotaError, "^unavailable$") as caught:
                cli.read_account(EXE, HOME)
            self.assertIsNone(caught.exception.__context__)
            self.assertEqual(launch.call_count, 1)


LOGIN_STUB = r"""
import sys, time
step, mode = sys.argv[1:]
private = "synthetic-private-value"
assert not sys.stdin.buffer.read()
if step == "0":
    if mode == "status_error":
        print(private, file=sys.stderr)
        sys.exit(2)
    if mode == "unsupported":
        print("unknown flag: --status", file=sys.stderr)
        sys.exit(1)
    if mode == "api" or mode == "api_exit_one":
        print("Signed in (Gemini API key).")
        sys.exit(int(mode == "api_exit_one"))
    if mode == "existing":
        print("Signed in as existing@example.invalid (Google OAuth).")
        sys.exit(0)
    if mode == "unknown":
        print(private)
        sys.exit(0)
    if mode == "silent":
        sys.exit(0)
    if mode == "cancel_check":
        time.sleep(45)
    print("Not signed in.")
    sys.exit(1)
if step == "1":
    print(private, file=sys.stderr)
    print("Signed in as unreliable@example.invalid (Google OAuth).")
    if mode in ("hang", "cancel"):
        time.sleep(45)
    sys.exit(3 if mode == "failed" else 0)
if mode == "lost":
    sys.exit(1)
if mode == "unverified":
    print("Signed in.")
else:
    print("Signed in as NewUser@Example.invalid (Google OAuth).")
"""


class AgyLoginTests(unittest.TestCase):
    def run_login(self, mode, steps, timeout=5):
        calls, children = [], []

        def launch(args, **kwargs):
            position = len(calls)
            calls.append(args)
            if mode == "spawn_error" and position == 1:
                raise OSError(PRIVATE)
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertNotIn(PRIVATE, repr((args, kwargs)))
            if position == 1:
                self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                if os.name == "nt" and env.get("SYSTEMROOT"):
                    self.assertEqual(kwargs["env"]["PATH"], str(Path(env["SYSTEMROOT"]) / "System32"))
            else:
                self.assertNotIn("PATH", kwargs["env"])
            child = POPEN([sys.executable, "-I", "-B", "-S", "-u", "-c", LOGIN_STUB,
                           str(position), mode], **kwargs)
            children.append(child)
            return child

        def cancelled():
            if mode == "callback_error":
                raise OSError(PRIVATE)
            return (mode == "cancel_before" or mode == "cancel_check" and len(children) == 1
                    or mode == "cancel" and len(children) == 2)

        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(GEMINI_API_KEY=PRIVATE, BROWSER=PRIVATE, GEMINI_HOME=PRIVATE, HTTPS_PROXY=PRIVATE, PATH=PRIVATE)
        stream = io.StringIO()
        with (patch.object(cli.subprocess, "Popen", side_effect=launch),
              patch.object(cli.os, "environ", env),
              patch.object(cli, "read_identity", wraps=cli.read_identity) as verify,
              contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream)):
            try:
                callback = cancelled if mode.startswith("cancel") or mode == "callback_error" else None
                return cli.login_if_signed_out(EXE, HOME, timeout=timeout, cancelled=callback)
            finally:
                self.assertEqual(stream.getvalue(), "")
                self.assertEqual(len(calls), steps)
                self.assertEqual(verify.call_count, int(steps == 3))
                for i, args in enumerate(calls):
                    self.assertEqual(args, [str(EXE), "login"] if i == 1 else [str(EXE), "login", "--status"])
                for child in children:
                    self.assertIsNotNone(child.poll())
                    self.assertTrue(child.stdout is None or child.stdout.closed)

    def failure(self, mode, code, steps, timeout=5):
        with self.assertRaises(cli.AgyQuotaError) as caught:
            self.run_login(mode, steps, timeout)
        self.assertEqual(caught.exception.code, code)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn(PRIVATE, "".join(traceback.format_exception(caught.exception)))

    def test_only_post_login_status_can_supply_the_address(self):
        self.assertEqual(self.run_login("success", 3), {"email": "newuser@example.invalid", "plan": None})

    def test_every_signed_in_mode_and_uncertain_status_reject_login(self):
        for mode in ("existing", "unknown", "silent", "api", "api_exit_one"):
            with self.subTest(mode=mode):
                self.failure(mode, "already_signed_in", 1)
        for mode in ("status_error", "unsupported"):
            with self.subTest(mode=mode):
                self.failure(mode, "unavailable", 1)

    def test_login_errors_or_missing_verified_address(self):
        self.failure("failed", "login_failed", 2)
        self.failure("spawn_error", "login_failed", 2)
        self.failure("lost", "login_failed", 3)
        self.failure("unverified", "unverified", 3)

    def test_cancel_and_timeout_stop_only_the_owned_process(self):
        self.failure("cancel_before", "cancelled", 0)
        self.failure("callback_error", "cancelled", 0)
        self.failure("cancel_check", "cancelled", 1)
        self.failure("cancel", "cancelled", 2)
        self.failure("hang", "timeout", 2, timeout=0.7)

    def test_login_never_uses_shell_or_relative_executable(self):
        with patch.object(cli.subprocess, "Popen", side_effect=AssertionError) as launch:
            for bad in (Path("agy"), EXE.with_suffix(".cmd"), EXE.with_suffix(".bat"), EXE.with_suffix(".ps1")):
                with self.assertRaisesRegex(cli.AgyQuotaError, "^unavailable$"):
                    cli.login_if_signed_out(bad, HOME)
            with self.assertRaisesRegex(cli.AgyQuotaError, "^timeout$"):
                cli.login_if_signed_out(EXE, HOME, timeout=0)
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
