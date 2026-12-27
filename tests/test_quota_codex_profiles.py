"""Offline browser-login adapter checks with a synthetic child process."""
import contextlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import quota_codex_profiles as profiles
finally:
    sys.path.pop(0)


EXE = Path(__file__).resolve().parent / "fake codex.exe"
POPEN = subprocess.Popen
SECRET = "synthetic-secret"
ID = "0123456789abcdef"
STUB = r"""
import os, sys, time
assert os.path.samefile(os.getcwd(), os.environ["CODEX_HOME"])
assert os.path.basename(os.getcwd()) != "default"
assert not os.listdir(".")
assert not any(k in os.environ for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
                                        "BROWSER", "AGENT_TOKEN", "OPENAI_BASE_URL"))
assert sys.stdin.buffer.read(1) == b""
print("https://example.invalid/?synthetic-secret", flush=True)
print("synthetic-secret", file=sys.stderr, flush=True)
if sys.argv[1] == "wait":
    time.sleep(60)
sys.exit(0 if sys.argv[1] == "ok" else 1)
"""


class CodexProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        self.base = self.state / "codex-profiles"
        self.original = self.state / "default"
        self.original.mkdir()
        self.env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        self.env.update(USERPROFILE=str(self.state), APPDATA=str(self.state), LOCALAPPDATA=str(self.state),
                        CODEX_HOME=str(self.original), BROWSER=SECRET, AGENT_TOKEN=SECRET, CODEX_API_KEY=SECRET,
                        OPENAI_API_KEY=SECRET, CODEX_ACCESS_TOKEN=SECRET, OPENAI_BASE_URL=SECRET)

    def login(self, mode="ok", timeout=5, cancelled=None):
        children = []

        def launch(args, **options):
            self.assertEqual(args[0], str(EXE))
            self.assertEqual(args[-1], "login")
            self.assertIn('forced_login_method="chatgpt"', args)
            self.assertIn('cli_auth_credentials_store="file"', args)
            self.assertFalse(any(arg.startswith("--") for arg in args))
            self.assertNotIn(SECRET, repr((args, options)))
            self.assertFalse(options["shell"])
            self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for name in ("stdin", "stdout", "stderr"):
                self.assertEqual(options[name], subprocess.DEVNULL)
            home = Path(options["env"]["CODEX_HOME"])
            self.assertEqual(home, options["cwd"])
            self.assertEqual(home.parent, self.base)
            self.assertEqual(options["env"]["USERPROFILE"], str(self.state))
            self.assertRegex(home.name, r"^[0-9a-f]{16}$")
            child = POPEN([sys.executable, "-I", "-B", "-S", "-c", STUB, mode], **options)
            children.append(child)
            return child

        output = io.StringIO()
        with (patch.object(profiles.subprocess, "Popen", side_effect=launch),
              patch.object(profiles.os, "environ", self.env),
              patch.object(Path, "open", side_effect=AssertionError("unexpected file access")),
              contextlib.redirect_stdout(output), contextlib.redirect_stderr(output)):
            try:
                return profiles.create_profile(EXE, self.state, timeout=timeout, cancelled=cancelled)
            finally:
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].poll())
                self.assertEqual(self.env["CODEX_HOME"], str(self.original))
                self.assertEqual(list(self.original.iterdir()), [])
                self.assertEqual(output.getvalue(), "")

    def test_cancellable_browser_login_stops_only_its_own_child(self):
        checks = iter([False, False, True])
        start = time.monotonic()
        with self.assertRaisesRegex(profiles.CodexProfileError, "^cancelled$"):
            self.login("wait", timeout=10, cancelled=lambda: next(checks))
        self.assertLess(time.monotonic() - start, 4)
        self.assertTrue(self.login(cancelled=lambda: False).is_dir())

    def test_separate_homes_and_lookup_never_launches_cli(self):
        first, second = self.login(), self.login()
        self.assertNotEqual(first, second)
        with patch.object(profiles.subprocess, "run") as launch:
            for home in (first, second):
                self.assertEqual(profiles.profile_home(self.state, home.name), home)
                if os.name != "nt":
                    self.assertEqual(home.stat().st_mode & 0o077, 0)
            launch.assert_not_called()

    def test_existing_random_name_is_never_reused(self):
        self.base.mkdir()
        (self.base / ID).mkdir()
        with patch.object(profiles.secrets, "token_hex", side_effect=[ID, "a" * 16]):
            self.assertEqual(self.login(), self.base / ("a" * 16))
        with (patch.object(profiles.secrets, "token_hex", return_value=ID),
              patch.object(profiles.subprocess, "run") as launch):
            with self.assertRaisesRegex(profiles.CodexProfileError, "^unavailable$"):
                profiles.create_profile(EXE, self.state)
            launch.assert_not_called()

    def test_failure_and_timeout_do_not_return_a_profile_or_cli_output(self):
        for mode, code, timeout in (("fail", "login_failed", 5), ("wait", "timeout", 0.4)):
            with self.subTest(mode=mode):
                start = time.monotonic()
                with self.assertRaises(profiles.CodexProfileError) as caught:
                    self.login(mode, timeout)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(str(caught.exception), code)
                self.assertIsNone(caught.exception.__context__)
                self.assertLess(time.monotonic() - start, timeout + 2)

    def test_launch_errors_and_script_wrappers_never_invoke_a_shell(self):
        with patch.object(profiles.subprocess, "run", side_effect=OSError(SECRET)) as launch:
            with self.assertRaises(profiles.CodexProfileError) as caught:
                profiles.create_profile(EXE, self.state)
            self.assertEqual(str(caught.exception), "unavailable")
            self.assertIsNone(caught.exception.__context__)
            for bad in (Path("codex"), EXE.with_suffix(".cmd"), EXE.with_suffix(".bat"), EXE.with_suffix(".ps1")):
                with self.assertRaisesRegex(profiles.CodexProfileError, "^unavailable$"):
                    profiles.create_profile(bad, self.state)
            self.assertEqual(launch.call_count, 1)

    def test_invalid_id_missing_directory_or_parent_traversal(self):
        self.base.mkdir()
        (self.base / ID).mkdir()
        for bad in (None, "", ID.upper(), "0" * 15, "0" * 17, ID + "\n", ID + ":stream",
                    "../" + ID, "..\\" + ID, str(self.base / ID), "e" * 16):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(profiles.CodexProfileError, "^invalid_profile$"):
                    profiles.profile_home(self.state, bad)
        for state in (self.state / "default" / "..", Path(".")):
            with self.assertRaisesRegex(profiles.CodexProfileError, "^invalid_profile$"):
                profiles.profile_home(state, ID)

    def test_symlink_to_another_directory(self):
        self.base.mkdir()
        try:
            (self.base / ID).symlink_to(self.original, target_is_directory=True)
        except OSError:
            self.skipTest("Directory symlinks unavailable")
        with self.assertRaisesRegex(profiles.CodexProfileError, "^invalid_profile$"):
            profiles.profile_home(self.state, ID)

    def test_windows_junction_rejected_at_every_level(self):
        self.base.mkdir()
        (self.base / ID).mkdir()
        original = Path.lstat
        for redirected in (self.state, self.base, self.base / ID):
            def fake_lstat(path):
                if path == redirected:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original(path)

            with (self.subTest(redirected=redirected), patch.object(Path, "lstat", fake_lstat),
                  patch.object(profiles.subprocess, "run") as launch):
                with self.assertRaisesRegex(profiles.CodexProfileError, "^invalid_profile$"):
                    profiles.profile_home(self.state, ID)
                if redirected in (self.state, self.base):
                    with self.assertRaisesRegex(profiles.CodexProfileError, "^invalid_profile$"):
                        profiles.create_profile(EXE, self.state)
                launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows ACL fallback")
    def test_legacy_python_private_directory_and_collision(self):
        with patch.object(profiles, "sys", SimpleNamespace(version_info=(3, 11))):
            profiles._private_directory(self.base)
            self.assertTrue(self.base.is_dir())
            with self.assertRaises(FileExistsError):
                profiles._private_directory(self.base)


if __name__ == "__main__":
    unittest.main()
