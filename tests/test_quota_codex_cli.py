"""Synthetic stdio process only. No installed CLI, account, network, or home files."""
import contextlib
import io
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
    import quota_codex_cli as cli
finally:
    sys.path.pop(0)


EXE = Path(__file__).resolve().parent / "synthetic codex.exe"
HOME = EXE.parent / "synthetic CLI home"
NOW = 1_800_000_000
SECRET = "synthetic-private-value"
POPEN = subprocess.Popen

# Run this isolated Python stub instead of any executable supplied to the
# adapter. It responds only to the expected sequence and never touches disk.
STUB = r"""
import json, os, sys, time

mode = sys.argv[1]
secret = "synthetic-private-value"
assert os.environ["CODEX_HOME"].endswith("synthetic CLI home")
assert os.environ["CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED"] == "1"
assert not any(k in os.environ for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "EXTRA_PRIVATE", "HTTPS_PROXY"))
print(secret, file=sys.stderr)
def request(method, seq):
    q = json.loads(sys.stdin.buffer.readline())
    assert q.get("method") == method and q.get("id") == seq
    if method == "account/read":
        assert q["params"] == {"refreshToken": False}
    return q
def reply(seq, data):
    print(json.dumps({"id": seq, "result": data}), flush=True)

q = request("initialize", 1)
assert q["params"]["clientInfo"]["name"] == "quotalens"
if mode == "hang":
    print("partial", end="", flush=True)
    time.sleep(60)
if mode == "malformed":
    print("bad-json-" + secret, flush=True)
    sys.exit()
if mode == "oversize":
    print("x" * 150000 + secret, flush=True)
    sys.exit()
if mode == "flood":
    for _ in range(10):
        print(json.dumps({"method": "ignored", "params": "x" * 64000}), flush=True)
    sys.exit()
if mode == "wrong_id":
    reply(999, {"sensitive": secret})
    sys.exit()
if mode == "server_request":
    print(json.dumps({"id": 1, "method": "unexpected", "params": {"value": secret}}), flush=True)
    sys.exit()
if mode == "exit":
    sys.exit(9)
reply(1, {"userAgent": secret})
request("initialized", None)
request("account/read", 2)
if mode == "account_error":
    print(json.dumps({"id": 2, "error": {"message": secret}}), flush=True)
    assert not sys.stdin.buffer.readline()
    sys.exit()
account = {"type": "chatgpt", "email": "Test@Example.invalid", "planType": "plus",
           "workspaceName": "a", "token": secret}
if mode == "no_account": account = None
if mode == "api": account = {"type": "apiKey", "apiKey": secret}
if mode == "no_email": account["email"] = None
if mode == "unknown_plan": account["planType"] = secret
if mode == "free": account["planType"] = "free"
reply(2, {"account": account, "userId": "one"})
if sys.argv[2] == "identity" or mode in ("no_account", "api", "no_email"):
    # No rate-limit call, second account read or other commands may follow.
    assert not sys.stdin.buffer.readline()
    sys.exit()
request("account/rateLimits/read", 3)
if mode == "error":
    print(json.dumps({"id": 3, "error": {"message": secret, "data": {"token": secret}}}), flush=True)
    sys.exit()
short = {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1800000500}
week = {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 1800001000}
other = {"limitId": "other", "primary": dict(short, usedPercent=80)}
bucket = {"limitId": "codex", "primary": week, "secondary": short, "credits": {"balance": secret}}
answer = {"rateLimitsByLimitId": {"codex": bucket, "other": other},
          "rateLimits": other, "accountId": secret, "token": secret}
if mode == "legacy":
    answer = {"rateLimits": {"primary": dict(short, usedPercent=0, resetsAt=None), "secondary": None}}
if mode == "weekly": bucket["secondary"] = None
if mode == "free":
    bucket["primary"] = {"usedPercent": 15, "windowDurationMins": 43200, "resetsAt": 1802592000}
    bucket["secondary"] = None
if mode == "no_limits": answer = {"rateLimits": {"primary": None, "secondary": None}}
if mode == "other": answer = {"rateLimitsByLimitId": {"other": other}, "rateLimits": other}
if mode == "other_legacy": answer = {"rateLimits": other}
if mode == "duplicate": bucket["secondary"] = dict(week, usedPercent=20)
print(json.dumps({"method": "account/rateLimits/updated", "params": {"rateLimits": other}}), flush=True)
reply(3, answer)
request("account/read", 4)
if mode == "switch": account["email"] = "alternate@example.invalid"
if mode == "workspace": account["workspaceName"] = "b"
if mode == "plan": account["planType"] = "team"
reply(4, {"account": account, "userId": "two" if mode == "user" else "one"})
assert not sys.stdin.buffer.readline()
"""


class CodexQuotaTests(unittest.TestCase):
    def run_stub(self, mode, timeout=4, *, identity=False, with_context=False, allow_empty=False):
        children = []

        def launch(args, **kwargs):
            self.assertEqual(args[0], str(EXE))
            self.assertEqual(args[-1], "app-server")
            self.assertIn('model_provider="openai"', args)
            self.assertNotIn("proxy", args)
            self.assertNotIn("auth", args)
            self.assertNotIn(SECRET, repr((args, kwargs)))
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            operation = "identity" if identity else "account"
            child = POPEN([sys.executable, "-I", "-B", "-S", "-u", "-c", STUB, mode, operation], **kwargs)
            children.append(child)
            return child

        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(OPENAI_API_KEY=SECRET, CODEX_API_KEY=SECRET, EXTRA_PRIVATE=SECRET, HTTPS_PROXY=SECRET)
        stream = io.StringIO()
        with (patch.object(cli.subprocess, "Popen", side_effect=launch),
              patch.object(cli.time, "time", return_value=NOW),
              patch.object(cli.os, "environ", env),
              patch.object(Path, "open", side_effect=AssertionError("unexpected file access")),
              contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream)):
            try:
                if identity:
                    return cli.read_identity(EXE, HOME, timeout=timeout, with_context=with_context)
                return cli.read_account(EXE, HOME, timeout=timeout, with_context=with_context,
                                        allow_empty=allow_empty)
            finally:
                self.assertEqual(stream.getvalue(), "")
                self.assertEqual(len(children), 1)
                child = children[0]
                self.assertIsNotNone(child.poll())
                self.assertTrue(child.stdin.closed and child.stdout.closed)
                if mode not in {"hang", "flood", "oversize", "exit"}:
                    self.assertEqual(child.returncode, 0)

    def failure(self, mode, code, timeout=4, *, identity=False):
        with self.assertRaises(cli.CodexQuotaError) as caught:
            self.run_stub(mode, timeout=timeout, identity=identity)
        err = caught.exception
        self.assertEqual(err.code, code)
        self.assertEqual(str(err), code)
        self.assertIsNone(err.__context__)
        self.assertNotIn(SECRET, "".join(traceback.format_exception(err)))

    def test_identity_returns_only_email_and_plan_and_stops_after_one_read(self):
        for mode, plan in (("dual", "plus"), ("free", "free"), ("unknown_plan", "unknown")):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_stub(mode, identity=True),
                                 {"email": "test@example.invalid", "plan": plan})

    def test_context_is_opt_in_and_only_contains_opaque_markers(self):
        ident = self.run_stub("dual", identity=True, with_context=True)
        full = self.run_stub("dual", with_context=True)
        self.assertEqual(ident["_context"], full["_context"])
        self.assertEqual(len(ident["_context"]), 2)
        self.assertTrue(all(type(v) is bytes and len(v) == 32 for v in ident["_context"]))
        self.assertNotIn(SECRET, repr(ident))
        minimal = {"type": "chatgpt", "email": "test@example.invalid", "planType": "plus"}
        self.assertEqual(cli._identity({"account": minimal})[2:], (None, None))
        second = cli._identity({"account": dict(minimal, workspaceName="another"), "userId": "one"})
        self.assertNotEqual(ident["_context"][0], second[2])
        self.assertEqual(ident["_context"][1], second[3])

    def test_identity_unavailable_and_errors_are_sanitized(self):
        for mode, code in (("no_account", "no_account"), ("api", "no_account"), ("no_email", "no_account"),
                           ("account_error", "request_failed"), ("malformed", "protocol")):
            with self.subTest(mode=mode):
                self.failure(mode, code, identity=True)
        self.failure("hang", "timeout", timeout=0.4, identity=True)

    def test_dual_windows_use_the_codex_bucket_and_durations_not_slot_order(self):
        self.assertEqual(self.run_stub("dual"), {
            "email": "test@example.invalid", "plan": "plus",
            "windows": [
                {"key": "weekly", "remaining": 0, "resetAt": NOW + 1000, "observedAt": NOW},
                {"key": "short", "remaining": 88, "resetAt": NOW + 500, "observedAt": NOW},
            ],
        })

    def test_legacy_single_window_unknown_reset_and_weekly_only(self):
        self.assertEqual(self.run_stub("legacy")["windows"], [
            {"key": "short", "remaining": 100, "resetAt": None, "observedAt": NOW}])
        self.assertEqual([w["key"] for w in self.run_stub("weekly")["windows"]], ["weekly"])
        self.assertEqual(self.run_stub("unknown_plan")["plan"], "unknown")

    def test_no_signed_in_chatgpt_account(self):
        for mode in ("api", "no_account", "no_email"):
            with self.subTest(mode=mode):
                self.failure(mode, "no_account")

    def test_free_account_exact_30_day_primary(self):
        self.assertEqual(self.run_stub("free"), {
            "email": "test@example.invalid", "plan": "free",
            "windows": [{"key": "30d", "remaining": 85, "resetAt": NOW + 30 * 86400, "observedAt": NOW}],
        })

    def test_identity_must_be_stable_for_the_entire_read(self):
        for mode in ("switch", "workspace", "plan", "user"):
            with self.subTest(mode=mode):
                self.failure(mode, "account_changed")

    def test_no_other_model_or_unsupported_bucket(self):
        for mode in ("other", "other_legacy", "no_limits"):
            with self.subTest(mode=mode):
                self.failure(mode, "no_limits")
        self.failure("duplicate", "protocol")

    def test_explicit_reserve_never_becomes_an_unnamed_main_window(self):
        window = {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": NOW + 1}
        main = {"primary": window}
        self.assertEqual(cli._windows({"rateLimits": main}, NOW)[0]["remaining"], 100)
        for marker in (dict(limitName=" GPT-Reserve "), dict(limit_id="base_model_inference"),
                       dict(limitId="codex", limit_name="gpt-reserve")):
            bucket = dict(main, **marker)
            for reply in ({"rateLimits": bucket},
                          {"rateLimitsByLimitId": {"codex": bucket}, "rateLimits": main}):
                with self.subTest(reply=reply), self.assertRaisesRegex(cli.CodexQuotaError, "^no_limits$"):
                    cli._windows(reply, NOW)

    def test_empty_windows_opt_in_only_returns_a_stable_identity(self):
        reply = self.run_stub("no_limits", allow_empty=True)
        self.assertEqual(reply, {"email": "test@example.invalid", "plan": "plus", "windows": []})
        with self.assertRaisesRegex(cli.CodexQuotaError, "^account_changed$"):
            self.run_stub("switch", allow_empty=True)

    def test_invalid_percentages_resets_and_windows_are_not_samples(self):
        valid = {"usedPercent": 3.5, "windowDurationMins": 10080, "resetsAt": NOW + 1}
        for bad in ({"usedPercent": v} for v in (None, False, -1, 101, "90", float("nan"))):
            reply = {"rateLimits": {"primary": dict(valid, **bad), "secondary": valid}}
            self.assertEqual(cli._windows(reply, NOW)[0]["remaining"], 96.5)
        for field, value in (("resetsAt", NOW), ("resetsAt", NOW * 1000), ("resetsAt", False),
                             ("windowDurationMins", 43800), ("windowDurationMins", "300")):
            with self.assertRaisesRegex(cli.CodexQuotaError, "^no_limits$"):
                cli._windows({"rateLimits": {"primary": dict(valid, **{field: value})}}, NOW)

    def test_untrusted_output_and_cli_errors_never_escape(self):
        for mode in ("malformed", "oversize", "flood", "wrong_id", "server_request"):
            with self.subTest(mode=mode):
                self.failure(mode, "protocol")
        self.failure("error", "request_failed")
        self.failure("exit", "unavailable")

    def test_partial_line_timeout_terminates_and_reaps(self):
        start = time.monotonic()
        self.failure("hang", "timeout", timeout=0.4)
        self.assertLess(time.monotonic() - start, 2.5)

    def test_spawn_failure_no_context_and_no_shell_fallback(self):
        with patch.object(cli.subprocess, "Popen", side_effect=OSError(SECRET)) as spawn:
            with self.assertRaises(cli.CodexQuotaError) as caught:
                cli.read_account(EXE, HOME)
            self.assertEqual(str(caught.exception), "unavailable")
            self.assertIsNone(caught.exception.__context__)
            for bad in (Path("codex"), EXE.with_suffix(".cmd"), EXE.with_suffix(".bat")):
                with self.assertRaises(cli.CodexQuotaError):
                    cli.read_account(bad, HOME)
            self.assertEqual(spawn.call_count, 1)


if __name__ == "__main__":
    unittest.main()
