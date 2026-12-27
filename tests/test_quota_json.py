"""Synthetic imports only. Never invoke Codex or look at an installed profile."""
from contextlib import closing, ExitStack, nullcontext, redirect_stderr, redirect_stdout
import base64
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_usage  # Lazy plan/label helpers used by local.identify.
    import quota_json as importer
    import quota_local as local
    import quota_poll as poll
finally:
    sys.path.pop(0)


NOW = 1_800_000_000
EMAIL = "fixture@example.org"
OWNER = "1" * 16
SECRET = "synthetic-private-refresh"


def token(access=False, email=EMAIL, workspace="workspace-fixture", issuer="https://auth.openai.com"):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    data = {"iss": issuer, "https://api.openai.com/auth": {"chatgpt_account_id": workspace}}
    if access:
        data["https://api.openai.com/profile"] = {"email": email}
    else:
        data["email"] = email
    return ".".join((encode({"alg": "RS256"}), encode(data), "FAKE"))


def auth():
    return dict(auth_mode="chatgpt", OPENAI_API_KEY=None, last_refresh="2026-01-02T03:04:05Z",
                tokens=dict(id_token=token(), access_token=token(True),
                            refresh_token=SECRET, account_id="workspace-fixture"))


def sub2api():
    fields = auth()["tokens"]
    fields.update(chatgpt_account_id=fields.pop("account_id"), email=EMAIL, client_id="ignored-client",
                  chatgpt_user_id="ignored-user", organization_id="ignored-organization", plan_type="Pro",
                  subscription_expires_at="2030-03-02T10:20:00Z", expires_at="2030-03-01T10:20:00Z")
    return dict(name="display", platform="openai", type="oauth", credentials=fields,
                extra={"codex_fingerprint_mode": "ignored", "auth_provider": "ignored"},
                priority=50, concurrency=5, rate_multiplier=2, expires_at=NOW, auto_pause_on_expired=True)


def verified():
    return dict(email=EMAIL, plan="plus", _context=(b"a"*32, b"b"*32),
                windows=[dict(key="weekly", remaining=80.5, resetAt=NOW+3600, observedAt=NOW)])


class QuotaJsonTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.state = self.home / "state"
        self.state.mkdir()
        self.base = self.state / "codex-profiles"
        self.db = stack.enter_context(closing(sqlite3.connect(":memory:")))
        for statement in (*local._SCHEMA, local._AG_PROFILES):
            self.db.execute(statement)
        self.db.commit()
        self.ledger = stack.enter_context(patch.object(local, "ledger", return_value=nullcontext(self.db)))
        stack.enter_context(patch.object(importer.time, "time", return_value=NOW))
        stack.enter_context(patch.object(poll.discovery, "executable", return_value=self.home / "stub.exe"))
        self.read = stack.enter_context(patch.object(poll.codex, "read_account", return_value=verified()))
        self.identity = stack.enter_context(patch.object(poll.codex, "read_identity", side_effect=AssertionError))
        self.current = stack.enter_context(patch.object(poll, "_current", side_effect=AssertionError))

    def run_import(self, payload=None, **options):
        data = auth() if payload is None else payload
        raw = data if isinstance(data, str) else json.dumps(data)
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            result = importer.dispatch(self.home, self.state, raw, **options)
        self.assertEqual(stream.getvalue(), "")
        self.identity.assert_not_called()
        self.current.assert_not_called()
        for private in (SECRET, EMAIL, token(), token(True), "workspace-fixture"):
            self.assertNotIn(private, repr(result))
            self.assertNotIn(private, "\n".join(self.db.iterdump()))
        return result

    def empty(self):
        self.assertEqual(local.profiles(self.db), [])
        self.assertFalse(self.db.execute("SELECT 1 FROM local_readings").fetchall())
        self.assertFalse(list(self.base.glob("*/auth.json")))

    def test_official_shape_cli_only_binding_and_duplicate(self):
        data = auth()
        data["tokens"].update(login_owner_id="discarded",
                              oauth_provenance={"issuer": "https://auth.openai.com", "client_id": "ignored"})
        first = self.run_import(data)
        self.assertTrue(first["ok"])
        self.assertFalse(first["existing"])
        self.assertEqual((first["count"], first["platform"]), (1, "codex"))
        profile = self.read.call_args.args[1]
        self.assertEqual(profile.parent, self.base)
        self.assertEqual(self.read.call_args.kwargs, {"allow_empty": True, "with_context": True})
        self.assertEqual(json.loads((profile / "auth.json").read_bytes()), auth())
        self.assertIn(b'cli_auth_credentials_store = "file"', (profile / "config.toml").read_bytes())
        if os.name != "nt":
            self.assertFalse((profile / "auth.json").stat().st_mode & 0o077)
        account, = local.records(self.db, "codex")
        self.assertEqual((account["id"], account["plan"]), (first["id"], "Plus"))
        self.assertEqual(self.db.execute("SELECT remaining,source FROM local_readings").fetchone(),
                         (80.5, "codex-cli"))
        duplicate = self.run_import()
        self.assertTrue(duplicate["existing"])
        self.assertEqual(duplicate["id"], first["id"])
        self.assertNotEqual(self.read.call_args.args[1], profile)
        self.assertEqual(local.profiles(self.db), [dict(profile=profile.name, id=first["id"])])
        self.assertEqual(list(self.base.glob("*/auth.json")), [profile / "auth.json"])
        self.assertFalse((self.home / ".codex").exists())

    def test_camel_export_singleton_and_untrusted_metadata(self):
        data = dict(accountId="workspace-fixture", accessToken=token(True), idToken=token(),
                    refreshToken=SECRET, type="codex", email="someone@example.net", plan="pro")
        for wrapper in (data, [data], {"accounts": [data]}, {"auth": data}):
            with self.subTest(wrapper=type(wrapper).__name__):
                result = self.run_import("\ufeff" + json.dumps(wrapper))
                self.assertTrue(result["ok"])
        account, = local.records(self.db, "codex")
        self.assertEqual(account["plan"], "Plus")
        path, = self.base.glob("*/auth.json")
        saved = json.loads(path.read_bytes())
        self.assertNotIn("email", saved)
        self.assertNotIn("plan", saved)
        self.assertEqual(saved["tokens"], auth()["tokens"])

    def test_explicit_cockpit_oauth_export_uses_only_official_login_fields(self):
        tokens = auth()["tokens"].copy()
        row = dict(auth_mode="oauth", id="export-id", email="untrusted@example.net",
                   api_provider_mode="openai_builtin", account_id=tokens.pop("account_id"),
                   quota={"weekly_percentage": 4}, plan_type="untrusted", tokens=tokens,
                   tags=["example"], last_used=NOW, subscription_active_until="unknown")
        for invalid in (dict(row, account_password="fake"), dict(row, api_provider_mode="custom"),
                        dict(row, egress_proxy_url="https://example.invalid"),
                        dict(row, two_factor_secret="unrelated")):
            self.assertEqual(self.run_import(invalid)["error"], "json_unsupported")
        self.read.assert_not_called()
        self.assertTrue(self.run_import({"accounts": [row]})["ok"])
        path, = self.base.glob("*/auth.json")
        document = json.loads(path.read_bytes())
        self.assertEqual(document, dict(auth_mode="chatgpt", OPENAI_API_KEY=None, tokens=auth()["tokens"]))
        self.assertEqual(local.records(self.db, "codex")[0]["plan"], "Plus")

    def test_cpa_and_cockpit_portable_labels_are_never_imported(self):
        row = dict(auth()["tokens"], type="codex", email=EMAIL, expired="2030-03-01T10:20:00Z",
                   last_refresh=auth()["last_refresh"], codex_fingerprint_mode="discard", plan_type="pro",
                   tags=["discard"], account_name="discard", account_structure="discard", group="discard",
                   disabled=False, use_siwc=False)
        self.assertTrue(self.run_import([row])["ok"])
        path, = self.base.glob("*/auth.json")
        self.assertEqual(json.loads(path.read_bytes()), auth())
        self.assertNotIn("discard", "\n".join(self.db.iterdump()))
        self.assertEqual(local.records(self.db, "codex")[0]["plan"], "Plus")

    def test_official_empty_optional_fields_do_not_invent_a_workspace_or_timestamp(self):
        data = auth()
        data.update(type="codex", last_refresh="")
        data["tokens"]["account_id"] = ""
        self.assertTrue(self.run_import(data)["ok"])
        path, = self.base.glob("*/auth.json")
        saved = json.loads(path.read_bytes())
        self.assertNotIn("last_refresh", saved)
        self.assertIsNone(saved["tokens"]["account_id"])

    def test_sub2api_envelopes_and_standalone_entries_use_only_official_tokens(self):
        row = sub2api()
        wrapped = dict(type="sub2api-data", version=1, exported_at="2030-01-01T00:00:00Z",
                       proxies=[], accounts=[row])
        for i, data in enumerate((wrapped, row, dict(wrapped, type="sub2api-bundle"),
                                  dict(exported_at=wrapped["exported_at"], proxies=[], accounts=[row]),
                                  dict(wrapped, type="", version=0),
                                  dict(code=0, message="success", data=wrapped),
                                  {"data": wrapped})):
            with self.subTest(case=i):
                result = self.run_import(data)
                self.assertTrue(result["ok"])
                self.assertEqual(result["existing"], i != 0)
        path, = self.base.glob("*/auth.json")
        self.assertEqual(json.loads(path.read_bytes()), dict(auth_mode="chatgpt", OPENAI_API_KEY=None,
                                                           tokens=auth()["tokens"]))
        self.assertNotIn("ignored", "\n".join(self.db.iterdump()))
        self.assertEqual(len(local.profiles(self.db)), 1)
        self.assertEqual(self.db.execute("SELECT remaining FROM local_readings").fetchall(), [(80.5,)])

    def test_only_tagged_incomplete_exports_prompt_for_official_oauth(self):
        for key in ("id_token", "access_token", "refresh_token"):
            data = sub2api()
            data["credentials"].pop(key)
            self.assertEqual(self.run_import(data)["error"], "json_incomplete")
            self.assertEqual(self.run_import(dict(auth()["tokens"], type="codex", **{key: ""}))["error"],
                             "json_incomplete")
            untagged = auth()
            untagged["tokens"].pop(key)
            self.assertEqual(self.run_import(untagged)["error"], "json_invalid")
        self.read.assert_not_called()
        self.ledger.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_new_formats_reject_conflicting_workspaces_and_non_oauth_credentials(self):
        sub = sub2api()
        fields = sub["credentials"]
        flat = dict(auth()["tokens"], type="codex")
        rejected = [
            (dict(sub, platform="antigravity"), "json_unsupported"),
            (dict(sub, type="apikey"), "json_unsupported"),
            (dict(sub, credentials=dict(fields, api_key=SECRET)), "json_unsupported"),
            (dict(sub, credentials=dict(fields, base_url="https://invalid.example")), "json_unsupported"),
            (dict(sub, credentials=dict(fields, auth_mode="agentIdentity")), "json_unsupported"),
            (dict(sub, credentials=dict(fields, chatgpt_account_id="different")), "identity_mismatch"),
            (dict(sub, credentials=dict(fields, account_id="different")), "json_invalid"),
            (dict(sub, refresh_token=SECRET), "json_unsupported"),
            (dict(type="sub2api-data", version=2, accounts=[sub]), "json_unsupported"),
            (dict(code=1, data=dict(accounts=[sub])), "json_unsupported"),
            (dict(code=0, api_key=SECRET, data=dict(accounts=[sub])), "json_unsupported"),
            (dict(flat, use_siwc=True), "json_unsupported"),
            (dict(type="sub2api-data", version=1, accounts=[flat]), "json_unsupported"),
            (dict(type="sub2api-data", accounts=[sub, sub]), "json_multiple"),
            (dict(flat, account_password=SECRET), "json_unsupported"),
            (dict(flat, two_factor_secret=SECRET), "json_unsupported"),
            (dict(flat, proxy_url="https://invalid.example"), "json_unsupported"),
            (dict(flat, personal_access_token=SECRET), "json_unsupported"),
        ]
        for i, (row, expected) in enumerate(rejected):
            with self.subTest(index=i):
                self.assertEqual(self.run_import(row), dict(ok=False, error=expected))
        self.read.assert_not_called()
        self.ledger.assert_not_called()

    def test_invalid_duplicate_oversized_or_untrusted_fields_never_touch_storage(self):
        cases = [
            ("{", "json_invalid"), ('{"tokens": {}, "tokens": {}}', "json_invalid"),
            ("中" * 90000, "json_too_large"), ([auth(), auth()], "json_multiple"),
            (dict(auth(), accessToken=token(True)), "json_invalid"),
            (dict(auth(), tokens=dict(auth()["tokens"], refreshToken=SECRET)), "json_invalid"),
            (dict(auth(), OPENAI_API_KEY=SECRET), "json_unsupported"),
            (dict(auth(), auth_mode="apikey"), "json_unsupported"),
            (dict(auth(), endpoint="https://invalid.example"), "json_unsupported"),
            (dict(auth(), quota={"weekly": 100}), "json_unsupported"),
            (dict(auth(), tokens=dict(auth()["tokens"], refresh_token="x" * 65537)), "json_invalid"),
            (dict(auth(), tokens=dict(auth()["tokens"], access_token=token(True, "wrong@example.net"))),
             "identity_mismatch"),
            (dict(auth(), tokens=dict(auth()["tokens"], access_token=token(True, workspace="other"))),
             "identity_mismatch"),
            (dict(auth(), tokens=dict(auth()["tokens"], id_token=token(issuer="https://invalid.example"))),
             "json_unsupported"),
        ]
        for number, (data, code) in enumerate(cases):
            with self.subTest(case=number):
                self.assertEqual(self.run_import(data), dict(ok=False, error=code))
        self.assertEqual(self.run_import(expected="../bad")["error"], "invalid_argument")
        self.ledger.assert_not_called()
        self.read.assert_not_called()
        self.assertFalse(self.base.exists())

    def test_unavailable_failed_empty_or_changed_identity_leaves_no_credentials(self):
        for error in ("no_account", "timeout", "protocol", "request_failed", "account_changed", SECRET):
            with self.subTest(public=error if error != SECRET else "redacted"):
                self.read.side_effect = poll.codex.CodexQuotaError(error)
                self.assertEqual(self.run_import()["error"], "storage" if error == SECRET else error)
                self.empty()
        self.read.side_effect = None
        for result, expected in ((dict(verified(), windows=[]), "no_limits"),
                                 (dict(verified(), email="other@example.org"), "identity_mismatch"),
                                 (dict(verified(), windows=[{"key": "wrong"}]), "no_limits")):
            self.read.return_value = result
            self.assertEqual(self.run_import()["error"], expected)
            self.empty()
            self.assertFalse(local.records(self.db, "codex"))

    def test_atomic_expected_binding_mismatch_pause_and_cancellation(self):
        with self.db:
            local.register(self.db, "codex", aid=OWNER, label="test", plan="unknown", email=EMAIL)
            local.set_value(self.db, "reserved:" + OWNER, 1)
            local.set_value(self.db, "paused-profile:" + OWNER, 1)
        self.assertEqual(self.run_import(expected=OWNER)["error"], "profile_paused")
        self.read.assert_not_called()
        with self.db:
            local.set_value(self.db, "paused-profile:" + OWNER, 0)
        checks = iter([False, False, True])
        self.assertEqual(self.run_import(expected=OWNER, cancelled=lambda: next(checks))["error"], "cancelled")
        self.empty()
        self.assertEqual(local.setting(self.db, "reserved:" + OWNER), 1)
        self.assertEqual(self.run_import(expected=OWNER)["id"], OWNER)
        self.assertEqual(local.setting(self.db, "reserved:" + OWNER), 0)
        self.read.return_value = dict(verified(), _context=(b"c"*32, b"b"*32))
        self.assertEqual(self.run_import(expected=OWNER)["error"], "account_changed")
        self.assertEqual(len(local.profiles(self.db)), 1)
        self.assertEqual(len(list(self.base.glob("*/auth.json"))), 1)

    def test_cleanup_keeps_other_files_and_removes_replaced_login(self):
        def failed(_, profile, **kwargs):
            (profile / "unrelated.txt").write_bytes(b"fixture")
            rotated = profile / "rotated"
            rotated.write_bytes(b"synthetic-only")
            rotated.replace(profile / "auth.json")
            raise RuntimeError(SECRET)
        self.read.side_effect = failed
        self.assertEqual(self.run_import(), dict(ok=False, error="storage"))
        self.empty()
        residual, = self.base.glob("*/unrelated.txt")
        self.assertEqual(residual.read_bytes(), b"fixture")

    def test_profile_collision_never_reuses_other_files(self):
        prior = self.base / ("d" * 16)
        prior.mkdir(parents=True)
        (prior / "auth.json").write_bytes(b"unrelated-fixture")
        with patch.object(importer.profiles.secrets, "token_hex", return_value=prior.name):
            self.assertEqual(self.run_import()["error"], "invalid_profile")
        self.assertEqual((prior / "auth.json").read_bytes(), b"unrelated-fixture")
        self.read.assert_not_called()

    def test_busy_file_cleanup_retries_without_deleting_unrelated_files(self):
        self.read.side_effect = poll.codex.CodexQuotaError("timeout")
        blocked = []
        unlink = Path.unlink

        def temporary_lock(file, **kw):
            if file.name == "auth.json" and not blocked:
                blocked.append(file)
                raise PermissionError("simulated short lock")
            return unlink(file, **kw)

        with patch.object(Path, "unlink", temporary_lock), patch.object(importer.time, "sleep"):
            self.assertEqual(self.run_import()["error"], "timeout")
        self.assertEqual(len(blocked), 1)
        self.empty()

    def test_replaced_directory_never_removes_files_from_the_new_location(self):
        def swapped(_, profile, **kwargs):
            profile.rename(profile.parent / "moved-fixture")
            profile.mkdir()
            (profile / "auth.json").write_bytes(b"unrelated-fixture")
            return verified()
        self.read.side_effect = swapped
        self.assertEqual(self.run_import()["error"], "cleanup_failed")
        self.assertFalse(local.records(self.db, "codex"))
        self.assertEqual(local.profiles(self.db), [])
        swapped_path = self.read.call_args.args[1]
        self.assertEqual((swapped_path / "auth.json").read_bytes(), b"unrelated-fixture")

    def test_hardlinked_credential_is_rejected_and_target_preserved(self):
        other = self.home / "other-fixture"
        other.write_bytes(b"unrelated-fixture")
        def linked(_, profile, **kwargs):
            inside = profile / "auth.json"
            inside.unlink()
            os.link(other, inside)
            return verified()
        self.read.side_effect = linked
        self.assertEqual(self.run_import()["error"], "invalid_profile")
        self.assertEqual(other.read_bytes(), b"unrelated-fixture")
        self.empty()


if __name__ == "__main__":
    unittest.main()
