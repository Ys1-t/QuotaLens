"""Isolated agy CLI round trips. Only synthetic child processes and temporary homes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
REAL_POPEN = subprocess.Popen
CLIENT = r"""
import json, os, sys
from pathlib import Path
mode, *args = sys.argv[1:]
root = Path.cwd()
assert root == Path(os.environ["HOME"]) == Path(os.environ["USERPROFILE"])
assert root.parent.name == 'agy-profiles'
assert Path(os.environ["GEMINI_HOME"]) == root / ".gemini"
assert os.environ['AGY_CLI_FORCE_FILE_TOKEN_STORAGE']=='1'
assert os.environ["AGY_CLI_DISABLE_AUTO_UPDATE"] == 'true'
for key in ("TMP", "TEMP", "TMPDIR"):
    assert Path(os.environ[key]) == root
assert not {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
            "AGY_ADC_AUTH", "CLOUD_CODE_URL", "HTTPS_PROXY", "BROWSER", "NO_BROWSER"} & set(os.environ)
folder = root / ".gemini/antigravity-cli"
marker = folder / ("antigravity-oauth-token" if mode == 'legacy' else 'antigravity-oauth-token-unified')
if args == ['--version']:
    print('1.5.27' if mode == 'old' else '1.6.4')
elif args == ['login','--status']:
    if mode == "shared":
        print("Signed in as unexpected@example.invalid (Google OAuth).")
    elif not marker.is_file():
        print("Error: not signed in; run 'agy.exe login' to sign in",file=sys.stderr)
        if mode == "fatal":
            print('Error: could not load settings',file=sys.stderr)
        sys.exit(1)
    else:
        who = "second" if mode == "switch" and (root/"requested").exists() else "first"
        print("Signed in as "+who+"@example.invalid (Google OAuth).")
elif args == ['login']:
    assert not marker.exists()
    assert 'AGY_CLI_NONINTERACTIVE_HEADLESS' not in os.environ
    folder.mkdir(exist_ok=True, parents=True)
    if mode != 'no-store':
        marker.write_text('synthetic-fixture')
    else:
        (folder / "settings.json").write_text("{}")
elif args == ['usage','--json']:
    assert os.environ['AGY_CLI_NONINTERACTIVE_HEADLESS']=='1'
    assert marker.is_file()
    (root/"requested").touch()
    print(json.dumps(dict(status='SUCCESS',command=dict(name='usage',data=dict(groups=[
        dict(buckets=[dict(id="gemini-weekly",remaining_fraction=0),
                      dict(id="3p-5h",remaining_fraction=.73)])])))))
else:
    raise RuntimeError('unexpected call')
"""


class IsolatedAgyCli(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT / "windows"), *sys.path]))
        import quota_agy_cli as agy
        import quota_codex_profiles as profiles
        import quota_poll as poll
        self.agy, self.profiles, self.poll = agy, profiles, poll
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "work"
        self.state = self.home / ".tokei-accounts"
        self.state.mkdir(parents=True)
        self.exe = self.root / "mock agy.exe"
        self.exe.touch()
        self.mode = "normal"
        self.calls = []
        settings = {k: "never-inherit" for k in (
            "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
            "AGY_ADC_AUTH", "CLOUD_CODE_URL", "HTTPS_PROXY", "BROWSER", "NO_BROWSER")}
        self.enterContext(patch.dict(os.environ, settings))
        self.enterContext(patch.object(agy, "_checked_binaries", set()))
        self.enterContext(patch.object(poll.discovery, "executable", return_value=self.exe))
        self.enterContext(patch.object(agy.subprocess, "Popen", side_effect=self.launch))

    def launch(self, args, **kwargs):
        self.assertEqual(args[0], str(self.exe))
        self.assertFalse(kwargs["shell"])
        self.assertNotIn('never-inherit', repr(kwargs["env"]))
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["cwd"].is_relative_to(self.state / "agy-profiles"))
        self.calls.append(args[1:])
        return REAL_POPEN([sys.executable, '-I', '-B', '-S', '-u', '-c', CLIENT,
                           self.mode, *args[1:]], **kwargs)

    def request(self, *args):
        return self.poll.dispatch(self.home, self.state, list(args))

    def login(self):
        return self.request("sign-in", "antigravity", "0"*32)

    def connections(self):
        with self.poll.local.ledger(self.home, self.state, 1_800_000_000) as db:
            return self.poll.local.profiles(db), self.poll.local.info(db)["samples"]

    def test_cli_managed_login_persists_with_identity_guard(self):
        reply = self.login()
        self.assertTrue(reply['ok'] and reply['verified'], reply)
        self.assertEqual(reply["count"], 2)
        self.assertNotIn("@",json.dumps(reply))
        self.assertEqual(self.calls[:4], [["--version"],["login","--status"],["login"],["login","--status"]])
        profiles, count = self.connections()
        self.assertEqual(count, 2)
        self.assertEqual(profiles[0]["platform"], "antigravity")
        handle = profiles[0]["profile"]
        self.calls.clear()
        self.assertEqual(self.request("profile",handle)["id"], reply["id"])
        self.assertEqual(self.calls, [["login","--status"],["usage","--json"],["login","--status"]])
        self.calls.clear()
        self.mode = "shared"
        self.assertEqual(self.request("profile",handle)["error"], "account_changed")
        self.assertEqual(self.calls, [["login","--status"]])
        self.assertEqual(self.connections()[0][0].get("error"), "account_changed")
        self.mode = "normal"
        self.assertTrue(self.request("profile",handle)["ok"])
        self.assertNotIn("error", self.connections()[0][0])

    def test_legacy_file_is_recognized_without_token_parsing(self):
        self.mode = "legacy"
        self.assertEqual(self.login().get("count"), 2)

    def test_change_during_read_drops_the_sample(self):
        self.mode = "switch"
        reply = self.login()
        self.assertEqual(reply["warning"], "account_changed")
        self.assertEqual(self.connections()[1], 0)

    def test_version_gate_fails_before_starting_browser(self):
        self.mode = "old"
        self.assertEqual(self.login()["error"], "unsupported_cli")
        self.assertEqual(self.calls, [["--version"]])

    def test_already_authenticated_fresh_home_does_not_attach_default(self):
        self.mode = "shared"
        self.assertEqual(self.login()["error"], "already_signed_in")
        self.assertNotIn(["login"], self.calls)
        self.assertEqual(self.connections(), ([],0))

    def test_unrelated_error_does_not_start_login(self):
        self.mode = "fatal"
        self.assertEqual(self.login()["error"], "unavailable")
        self.assertNotIn(["login"], self.calls)

    def test_no_proof_of_private_storage_refuses_to_bind(self):
        self.mode = "no-store"
        self.assertEqual(self.login()["error"], "isolation_failed")
        self.assertEqual(self.connections(), ([],0))

    def test_no_shared_hard_link_or_other_home(self):
        self.assertTrue(self.login()["ok"])
        handle = self.connections()[0][0]["profile"]
        directory = self.profiles.agy_home(self.state,handle)
        path = directory / ".gemini/antigravity-cli/antigravity-oauth-token-unified"
        os.link(path, self.root / "synthetic-hard-link")
        self.calls.clear()
        self.assertEqual(self.request("profile",handle)["error"],"invalid_profile")
        self.assertNotIn(["usage","--json"],self.calls)
        self.assertEqual(self.request("profile","../outside")["error"],"invalid_argument")

if __name__ == "__main__":
    unittest.main()
