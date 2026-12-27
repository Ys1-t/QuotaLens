"""Synthetic Cockpit responses only. Child processes use isolated Python."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from windows import quota_cockpit_cli as cli


EXE = Path(__file__).absolute().with_name("fake-cockpit-cli.exe")
ACCOUNT = "fixture-private-account"
AT = 1_700_000_000
MARKER = "fixture-untrusted-text"


def wire(data, *, platform="codex", owner=ACCOUNT, at=AT, status="available"):
    return json.dumps(dict(platform=platform, accountId=owner, email=MARKER,
                           quota=dict(status=status, updatedAt=at, data=data))).encode()


class CockpitQuotaTests(unittest.TestCase):
    def check_error(self, expected, action):
        with self.assertRaises(cli.CockpitQuotaError) as caught:
            action()
        self.assertEqual(caught.exception.code, expected)
        self.assertEqual(str(caught.exception), expected)
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.__cause__)

    def read(self, raw, platform="codex", refresh=False):
        with patch.object(cli, "_invoke", return_value=raw):
            return cli.read_account(EXE, platform, ACCOUNT, refresh=refresh)

    def fake(self, script, *, refresh=False, timeout=5):
        # Never execute the supplied adapter path, even on a failed assertion.
        launch = subprocess.Popen

        def start(command, **options):
            expected = [str(EXE), "account", "quota", "codex", ACCOUNT]
            if refresh:
                expected.append("--refresh")
            self.assertEqual(command, [*expected, "--json"])
            self.assertFalse(options["shell"])
            self.assertEqual(options["stderr"], subprocess.DEVNULL)
            self.assertEqual(options["stdin"], subprocess.DEVNULL)
            self.assertNotIn("FAKE_PRIVATE_SETTING", options["env"])
            child = launch([sys.executable, "-I", "-S", "-B", "-c", script,
                            *command[1:]], **options)
            self.addCleanup(lambda: self.assertIsNotNone(child.poll()))
            return child

        with patch.dict(os.environ, FAKE_PRIVATE_SETTING=MARKER), \
                patch.object(cli.subprocess, "Popen", side_effect=start) as spawn:
            try:
                return cli.read_account(EXE, "codex", ACCOUNT, refresh=refresh, timeout=timeout)
            finally:
                spawn.assert_called_once()

    def test_cached_command_and_sanitized_windows(self):
        raw = wire({"hourly": {"remainingPercent": 0, "windowMinutes": 300, "resetAt": AT + 900},
                    "weekly": {"remainingPercent": 100, "resetAt": (AT + 30000) * 1000},
                    "resetCreditsAvailable": 4, "opaque": MARKER}, at=AT * 1000 + 42)
        result = self.fake(f"import sys; print({MARKER!r}, file=sys.stderr); sys.stdout.buffer.write({raw!r})")
        self.assertEqual(result, {"status": "available", "windows": [
            dict(key="short", remaining=0, resetAt=AT + 900, observedAt=AT),
            dict(key="weekly", remaining=100, resetAt=AT + 30000, observedAt=AT),
        ]})
        self.assertNotIn(ACCOUNT, json.dumps(result))
        self.assertNotIn(MARKER, json.dumps(result))

    def test_explicit_refresh_accepts_sole_weekly_primary_with_original_time(self):
        raw = wire({"hourly": {"remainingPercent": 73, "windowMinutes": 10080}})
        result = self.fake(f"import sys; sys.stdout.buffer.write({raw!r})", refresh=True)
        self.assertEqual(result["windows"], [
            dict(key="weekly", remaining=73, resetAt=None, observedAt=AT)])

    def test_thirty_day_primary_preserves_its_own_reset_and_does_not_replace_weekly(self):
        reset = AT + 30 * 86400
        monthly = {"windowMinutes": 43200, "remainingPercent": 42, "resetAt": reset}
        expected = dict(key="30d", remaining=42, resetAt=reset, observedAt=AT)
        self.assertEqual(self.read(wire({"hourly": monthly}), refresh=True)["windows"], [expected])
        both = self.read(wire({"hourly": monthly, "weekly": {
            "windowMinutes": 10080, "remainingPercent": 14, "resetAt": AT + 3600}}))
        self.assertEqual(both["windows"], [
            expected, dict(key="weekly", remaining=14, resetAt=AT + 3600, observedAt=AT)])
        monthly["resetAt"] = reset + 121
        self.assertIsNone(self.read(wire({"hourly": monthly}))["windows"][0]["resetAt"])

    def test_antigravity_metrics_alias_and_timezones(self):
        models = [
            dict(name="gemini-5h", percentage=25, reset_time="2023-11-15T06:18:20+08:00"),
            dict(name="gemini-argon-wtu-weekly", percentage=55, reset_time="2023-11-14T22:18:20.700Z"),
            dict(name="3p-weekly", percentage=80, reset_time="2023-11-14T22:18:20"),
            dict(name=MARKER, percentage=77),
        ]
        result = self.read(wire(dict(models=models), platform="antigravity"), "antigravity")
        self.assertEqual(result["windows"], [
            dict(key="gemini-5h", remaining=25, resetAt=AT + 300, observedAt=AT),
            dict(key="gemini-argon-weekly", remaining=55, resetAt=AT + 300, observedAt=AT),
            dict(key="3p-weekly", remaining=80, resetAt=None, observedAt=AT),
        ])

    def test_stale_failed_or_unavailable_never_backfill_or_claim_refresh(self):
        for status in ("stale", "unavailable", "failed"):
            raw = wire({"hourly": {"remainingPercent": 20}}, status=status)
            self.assertEqual(self.read(raw), dict(status=status, windows=[]))
            self.check_error("refresh_failed", lambda: self.read(raw, refresh=True))
        for flag in ("forbidden", "summaryStale"):
            raw = wire({flag: True, "models": [{"name": "gemini-5h", "percentage": 25}]},
                       platform="antigravity")
            self.assertEqual(self.read(raw, "antigravity"), dict(status="stale", windows=[]))

    def test_missing_or_future_observation_is_never_sampled(self):
        with patch.object(cli.time, "time", return_value=AT):
            for stamp in (None, 0, True, "1700000000", -1, AT + 1, (AT + 1) * 1000):
                raw = wire({"hourly": {"remainingPercent": 25}}, at=stamp)
                self.assertEqual(self.read(raw)["windows"], [])
                self.check_error("missing_timestamp", lambda: self.read(raw, refresh=True))

    def test_bad_percent_duration_reset_and_conflicting_readings(self):
        for value in (None, -1, 101, True, "12", float("nan")):
            raw = wire({"hourly": {"remainingPercent": value}})
            self.assertEqual(self.read(raw)["windows"], [])
        raw = wire({"hourly": {"remainingPercent": 43, "windowMinutes": 1440}})
        self.check_error("no_windows", lambda: self.read(raw, refresh=True))
        for stamp in (AT, AT + 60000, MARKER, True):
            result = self.read(wire({"hourly": {"remainingPercent": 34, "resetAt": stamp}}))
            self.assertIsNone(result["windows"][0]["resetAt"])
        self.check_error("invalid_response", lambda: self.read(wire({
            "hourly": {"remainingPercent": 34, "windowMinutes": 10080},
            "weekly": {"remainingPercent": 78},
        })))

    def test_identity_platform_and_protocol_fail_closed(self):
        for raw in (wire({}, owner="other"), wire({}, platform="antigravity")):
            self.check_error("identity_mismatch", lambda: self.read(raw))
        for raw in (b"[]", b"\xff", MARKER.encode(), wire({}, status=MARKER),
                    b'{"accountId":"other","accountId":"fixture-private-account"}'):
            self.check_error("invalid_response", lambda: self.read(raw))

    def test_invalid_parameters_never_start_a_process(self):
        with patch.object(cli.subprocess, "Popen") as spawn:
            for path, platform, account in [
                (Path("relative.exe"), "codex", ACCOUNT), (EXE.with_suffix(".cmd"), "codex", ACCOUNT),
                (EXE, "unsupported", ACCOUNT), (EXE, "codex", "../other"),
                (EXE, "codex", "--refresh"), (EXE, "codex", "x\n"), (EXE, "codex", "x:y"),
                (EXE, "codex", "a & b"), (EXE, "codex", ""), (EXE, "codex", None),
            ]:
                self.check_error("invalid_argument", lambda: cli.read_account(path, platform, account))
            for args in (dict(refresh=1), dict(timeout=0), dict(timeout=float("nan"))):
                self.check_error("invalid_argument", lambda: cli.read_account(EXE, "codex", ACCOUNT, **args))
            spawn.assert_not_called()

    def test_nonzero_exit_never_falls_back_or_exposes_diagnostics(self):
        script = f"import sys; print({MARKER!r}); print({MARKER!r}, file=sys.stderr); sys.exit(1)"
        self.check_error("refresh_failed", lambda: self.fake(script, refresh=True))
        self.check_error("query_failed", lambda: self.fake(script))
        with patch.object(cli.subprocess, "Popen", side_effect=FileNotFoundError(MARKER)):
            self.check_error("cli_unavailable", lambda: cli.read_account(EXE, "codex", ACCOUNT))

    def test_hung_or_oversized_output_is_terminated(self):
        self.check_error("timeout", lambda: self.fake("import time; time.sleep(15)", timeout=0.12))
        self.check_error("invalid_response", lambda: self.fake("print('x' * 600000)"))


if __name__ == "__main__":
    unittest.main()
