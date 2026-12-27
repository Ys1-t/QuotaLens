"""Synthetic Antigravity imports. No real CLI, login, profile or filesystem."""
from contextlib import ExitStack, closing, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_usage  # Lazy local label helpers.
    import quota_agy_json as importer
    import quota_local as local
    import quota_local_agy as local_ag
    import quota_poll as poll
    from quota_agy_cli import AgyQuotaError
finally:
    sys.path.pop(0)


NOW = 1_800_000_000
HOME = Path("fixture-home").absolute()
STATE, EXE = HOME / "state", HOME / "fixture.exe"
TOKEN = "1//Synthetic_test-token.fixture"
EMAIL = "fixture@example.org"
SECRET = "private-fixture-never-echo"
PLATFORM = "antigravity"


class ImportTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.db = stack.enter_context(closing(sqlite3.connect(":memory:")))
        for sql in (*local._SCHEMA, local._AG_PROFILES):
            self.db.execute(sql)
        local_ag.initialize(self.db)
        self.db.execute("INSERT INTO agy_live VALUES ('working',1,2,3,'unchanged')")
        self.db.commit()
        self.ledger = stack.enter_context(patch.object(local, "ledger", return_value=nullcontext(self.db)))
        stack.enter_context(patch.object(importer.profiles, "_state_root", return_value=STATE))
        stack.enter_context(patch.object(importer.time, "time", return_value=NOW))
        self.client = stack.enter_context(patch.object(importer.quota_clients, "executable", return_value=EXE))
        self.current = stack.enter_context(patch.object(poll, "_current", side_effect=AssertionError))
        self.acquire = Mock(side_effect=self.grant)
        stack.enter_context(patch.dict(sys.modules, {"quota_agy_grant": SimpleNamespace(import_grant=self.acquire)}))
        self.account = dict(email=EMAIL, plan=None, windows=[
            dict(key="gemini-weekly", remaining=87.2, observedAt=NOW, resetAt=NOW+1800)])
        self.handles, self.checked, self.kept, self.discarded = [], [], [], []
        self.verify_error = None
        self.on_query = None

    @contextmanager
    def grant(self, exe, state, token, unified):
        self.assertFalse(self.db.in_transaction)
        handle = f"{len(self.handles) + 1:016x}"
        self.handles.append(handle)

        def verify():
            self.assertTrue(self.db.in_transaction)
            self.checked.append(handle)
            if self.verify_error:
                raise self.verify_error

        def keep():
            self.assertFalse(self.db.in_transaction)
            self.assertIn(handle, self.checked)
            self.kept.append(handle)

        try:
            if self.on_query:
                self.on_query()
            yield SimpleNamespace(directory=state / "agy-profiles" / handle, account=self.account,
                                  verify=verify, keep=keep)
        finally:
            if handle not in self.kept:
                self.discarded.append(handle)

    def call(self, record, expected=None):
        text = record if isinstance(record, str) else json.dumps(record)
        stream = io.StringIO()
        with (redirect_stderr(stream), redirect_stdout(stream),
              patch.object(Path, "open", side_effect=AssertionError("unexpected file access"))):
            reply = importer.dispatch(HOME, STATE, text, expected)
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(self.db.execute("SELECT * FROM agy_live").fetchall(), [("working", 1, 2, 3, "unchanged")])
        self.current.assert_not_called()
        for private in (SECRET, TOKEN, EMAIL):
            self.assertNotIn(private, repr(reply))
            self.assertNotIn(private, "\n".join(self.db.iterdump()))
        if not reply["ok"]:
            self.assertEqual(set(reply), {"ok", "error"})
        return reply

    def test_nested_token_only_passes_refresh_and_hint_ignoring_other_secrets(self):
        record = dict(email=EMAIL.upper(), token=dict(refreshToken=TOKEN, email=EMAIL, access_token=SECRET,
                                                    oauth_client_key="antigravity_unified"),
                      unified=True, account_password=SECRET, two_factor_secret=SECRET, phone_number=SECRET,
                      aux_email=SECRET, tags=[SECRET], mail_url="https://example.invalid/" + SECRET,
                      proxy=SECRET, session=SECRET, notes=SECRET, plan="Pro", quota={"remaining": 96})
        result = self.call(record)
        self.assertRegex(result["id"], "^[a-f0-9]{16}$")
        self.assertEqual(result, dict(ok=True, verified=True, id=result["id"], count=1,
                                      platform=PLATFORM, existing=False))
        self.client.assert_called_once_with(PLATFORM, HOME)
        self.acquire.assert_called_once_with(EXE, STATE, TOKEN, True)
        self.assertEqual(self.kept, self.handles)
        self.assertEqual(self.db.execute("SELECT remaining,source FROM local_readings").fetchall(), [(87.2, "agy-cli")])
        self.assertEqual(local.records(self.db, PLATFORM)[0]["plan"], "套餐未知")

    def test_raw_token_and_both_client_keys_deduplicate_without_erasing_old_connections(self):
        initial = self.call(" \n" + TOKEN + "\r\n")
        self.acquire.assert_called_once_with(EXE, STATE, TOKEN, None)
        duplicate = self.call(dict(refresh_token=TOKEN, oauthClientKey="antigravity_enterprise"))
        self.acquire.assert_called_with(EXE, STATE, TOKEN, False)
        self.assertTrue(duplicate["existing"])
        self.assertEqual(duplicate["id"], initial["id"])
        self.assertEqual(self.discarded, [self.handles[1]])
        with self.db:
            local.profile_status(self.db, self.handles[0], "no_account", NOW)
        restored = self.call(dict(token=dict(refresh_token=TOKEN, unified=True)), initial["id"])
        self.assertTrue(restored["existing"])
        self.assertEqual(self.kept, [self.handles[0], self.handles[2]])
        self.assertEqual({p["profile"] for p in local.profiles(self.db)}, set(self.kept))
        self.assertEqual(len(local.records(self.db, PLATFORM)), 1)

    def test_cpa_flat_and_nested_grants_only_pass_the_correct_client_hint(self):
        account = dict(type=PLATFORM, refresh_token=TOKEN, email=EMAIL, access_token=SECRET,
                       project_id=SECRET, scope=SECRET, expires_in=3600, paid_tier="Enterprise",
                       quota={"remaining": 8}, notes=SECRET)
        for hint, expected in ((None, None), ("unified", True), ("enterprise", True),
                               ("gcp", True), ("consumer", False), ("legacy", False)):
            with self.subTest(client=hint):
                row = dict(account, oauth_client=hint) if hint else account
                self.assertTrue(self.call(row)["verified"])
                self.acquire.assert_called_with(EXE, STATE, TOKEN, expected)
        nested = dict(type=PLATFORM, email=EMAIL.upper(),
                      token=dict(refreshToken=TOKEN, oauthClient="legacy", accessToken=SECRET))
        self.assertTrue(self.call([nested])["verified"])
        self.acquire.assert_called_with(EXE, STATE, TOKEN, False)
        self.assertEqual(len(self.kept), 1)
        self.assertEqual(local.records(self.db, PLATFORM)[0]["plan"], "套餐未知")

    def test_sub2api_export_envelopes_ignore_proxies_and_external_balances(self):
        account = dict(name="billing alias", platform=PLATFORM, type="oauth", notes=SECRET,
                       proxy_key=SECRET, rate_multiplier=3, extra={"quota": 3, "password": SECRET},
                       credentials=dict(refresh_token=TOKEN, email=EMAIL.upper(), access_token=SECRET,
                                        expires_at="1800000000", plan_type="Ultra", token_type="Bearer",
                                        model_mapping={"gemini": "demo"}, project_id=SECRET))
        payload = dict(exported_at="2026-05-13T12:00:00Z", skipped_shadows=0,
                       proxies=[{"username": SECRET, "password": SECRET}], accounts=[account])
        for record in (account, {"accounts": [account]}, payload,
                       dict(payload, type="sub2api-data", version=1),
                       dict(payload, type="sub2api-bundle", version=0),
                       dict(code=0, message="success", data=payload)):
            result = self.call(record)
            self.assertTrue(result.get("verified"), result)
            self.acquire.assert_called_with(EXE, STATE, TOKEN, None)
        self.assertEqual(local.records(self.db, PLATFORM)[0]["plan"], "套餐未知")
        self.assertEqual(self.db.execute("SELECT remaining,source FROM local_readings").fetchall(),
                         [(87.2, "agy-cli")])
        self.assertEqual(len(self.kept), 1)

    def test_mixed_envelopes_and_other_oauth_platforms_never_open_a_ledger(self):
        record = dict(platform=PLATFORM, type="oauth", credentials={"refresh_token":TOKEN})
        cases = [
            ({"accounts":[record,record]}, "json_multiple"),
            ({"data":{"accounts":[record,record]}}, "json_multiple"),
            ({"accounts": [], "type":"sub2api-data"}, "agy_json_unsupported"),
            ({"accounts":[record],"type":"foreign"}, "agy_json_unsupported"),
            ({"accounts":[record],"version":True}, "agy_json_unsupported"),
            ({"accounts":[record],"version":2}, "agy_json_unsupported"),
            ({"data":{"accounts":[record]},"code":500}, "agy_json_unsupported"),
            ({"platform":"codex","accounts":[record]}, "agy_json_unsupported"),
            ({"credentials":record["credentials"]}, "agy_json_unsupported"),
            (dict(record, platform="gemini"), "agy_json_unsupported"),
            (dict(record, type="api_key"), "agy_json_unsupported"),
            (dict(record, token={"refresh_token":TOKEN}), "agy_json_unsupported"),
            (dict(record, credentials=dict(platform="codex",refresh_token=TOKEN)), "agy_json_unsupported"),
            (dict(type="gemini-cli",refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(type="google",refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(provider="google",refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(type="oauth",refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(refresh_token=TOKEN,expiry_date=NOW,access_token=SECRET), "agy_json_unsupported"),
            (dict(type=PLATFORM,oauth_client="unknown",refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(type=PLATFORM,oauth_client="consumer",unified=True,refresh_token=TOKEN), "agy_ambiguous"),
            (dict(record,email="other@example.org",credentials=dict(email=EMAIL,refresh_token=TOKEN)),
                "agy_ambiguous"),
            (dict(record,refresh_token=TOKEN + ".different"), "agy_ambiguous"),
        ]
        for index, (obj, code) in enumerate(cases):
            with self.subTest(index=index):
                self.assertEqual(self.call(obj), dict(ok=False,error=code))
        self.ledger.assert_not_called()
        self.acquire.assert_not_called()

    def test_custom_routes_api_keys_and_gemini_settings_rejected_at_either_level(self):
        for key in ("api_key","apiKey","GOOGLE_API_KEY","GEMINI_API_KEY","client_secret","clientId",
                    "oauth_type","oauthType","base_url","baseUrl","api-base-url","token_uri",
                    "endpoint","auth_url","custom_route","upstream","headers","private_key"):
            with self.subTest(field=key):
                row = dict(refresh_token=TOKEN, **{key:SECRET})
                for obj in (dict(row, type=PLATFORM), dict(type=PLATFORM, token=row),
                            dict(type="oauth",platform=PLATFORM,credentials=row)):
                    self.assertEqual(self.call(obj), dict(ok=False,error="agy_json_unsupported"))
        self.ledger.assert_not_called()
        self.acquire.assert_not_called()

    def test_access_only_and_truncated_exports_never_create_pending_accounts(self):
        for data in ({"access_token":SECRET}, {"idToken":SECRET}, {}):
            for record in (dict(data, email=EMAIL, type=PLATFORM),
                           dict(type=PLATFORM, token=dict(data, email=EMAIL)),
                           dict(platform=PLATFORM, type="oauth", credentials=dict(data,email=EMAIL))):
                self.assertEqual(self.call(record), dict(ok=False, error="agy_invalid_token"))
        self.ledger.assert_not_called()
        self.acquire.assert_not_called()
        self.assertTrue(self.call(dict(email=EMAIL, pending_oauth=True, token=None))["pending"])
        self.assertTrue(self.call(dict(email=EMAIL, pending_oauth=True,
                                       token=dict(access_token="", refresh_token=None)))["pending"])

    def test_sub2api_claim_mismatch_and_verification_failure_do_not_bind(self):
        account = dict(platform=PLATFORM, type="oauth", credentials=dict(
            refresh_token=TOKEN,email="different@example.org"))
        self.assertEqual(self.call(account)["error"],"identity_mismatch")
        account["credentials"]["email"] = EMAIL
        self.verify_error = AgyQuotaError("account_changed")
        self.assertEqual(self.call(account)["error"],"account_changed")
        self.assertEqual(self.handles,self.discarded)
        self.assertEqual(self.kept,[])
        self.assertEqual(local.records(self.db,PLATFORM),[])
        self.assertEqual(local.profiles(self.db),[])
        self.assertFalse(self.db.execute("SELECT 1 FROM local_readings").fetchone())

    def test_email_only_and_pending_never_contact_cli(self):
        first = self.call({"email": EMAIL})
        self.assertEqual(first, dict(ok=True, id=first["id"], platform=PLATFORM, pending=True,
                                     verified=False, count=0, existing=False))
        for extra in (dict(pending_oauth=True, refresh_token=""), dict(pendingOAuth=True, token=None),
                      dict(authorizationStatus="pending", refreshToken=TOKEN),
                      dict(authorization_status="pending_oauth", token={"refresh_token": None})):
            self.assertEqual(self.call(dict(email=EMAIL, **extra)), dict(first, existing=True))
        self.assertEqual(self.call(dict(email=EMAIL), first["id"])["error"], "agy_pending_only")
        self.assertEqual(local.setting(self.db, "reserved:" + first["id"]), 1)
        self.assertEqual(local.profiles(self.db), [])
        self.client.assert_not_called()
        self.acquire.assert_not_called()
        self.account["windows"] = []
        linked = self.call(TOKEN, first["id"])
        self.assertEqual(linked, dict(ok=True, platform=PLATFORM, verified=True, count=0,
                                      warning="no_limits", id=first["id"], existing=True))
        self.assertEqual(local.setting(self.db, "reserved:" + first["id"]), 0)

    def test_rejects_unsupported_platforms_bad_tokens_duplicate_fields_and_conflicts(self):
        cases = [
            ("{", "json_invalid"), ("中" * 90_000, "json_too_large"),
            ('{"email":"a@b.io","email":"b@c.io"}', "json_invalid"),
            ('{"token":{"refresh_token":"x","refresh_token":"y"}}', "json_invalid"),
            (dict(email=EMAIL, auth_mode="chatgpt", tokens={"refresh_token": TOKEN}), "agy_json_unsupported"),
            (dict(platform="codex", email=EMAIL, refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(type="claude", email=EMAIL), "agy_json_unsupported"),
            (dict(oauth_client_key="other", refreshToken=TOKEN), "agy_json_unsupported"),
            (dict(unified="true", refresh_token=TOKEN), "agy_json_unsupported"),
            (dict(unified=False, token={"oauth_client_key": "antigravity_unified"}), "agy_ambiguous"),
            (dict(email=EMAIL, token={"email": "someone@example.org"}), "agy_ambiguous"),
            (dict(refreshToken=TOKEN, token={"refresh_token": TOKEN + "2"}), "agy_ambiguous"),
            (dict(email="a@b..org", refresh_token=TOKEN), "identity_mismatch"),
            (dict(email=EMAIL, pending_oauth=True, refresh_token="bad"), "agy_invalid_token"),
            (dict(email=EMAIL, access_token=SECRET), "agy_invalid_token"),
            (dict(email=EMAIL, refresh_token=None), "agy_invalid_token"),
            (dict(email=EMAIL, token={"refreshToken": SECRET}), "agy_invalid_token"),
            (dict(email=EMAIL, refreshToken=TOKEN + "\n" + TOKEN), "agy_invalid_token"),
            ("1//x", "agy_invalid_token"), ("1//" + "x"*8190, "agy_invalid_token"),
            ([dict(email=EMAIL), dict(email=EMAIL)], "json_multiple"),
        ]
        for i, (record, error) in enumerate(cases):
            with self.subTest(index=i):
                self.assertEqual(self.call(record), dict(ok=False, error=error))
        self.assertEqual(self.call(TOKEN, "../other")["error"], "invalid_argument")
        self.ledger.assert_not_called()
        self.client.assert_not_called()
        self.acquire.assert_not_called()

    def test_verified_identity_must_match_both_claim_and_target(self):
        aid = self.call({"email": EMAIL})["id"]
        other = "different@example.net"
        self.assertEqual(self.call(dict(email=other, refresh_token=TOKEN), aid)["error"], "account_changed")
        self.acquire.assert_not_called()
        self.account["email"] = other
        self.assertEqual(self.call(dict(email=EMAIL, refresh_token=TOKEN))["error"], "identity_mismatch")
        self.assertEqual(self.call(TOKEN, aid)["error"], "account_changed")
        self.assertEqual(self.kept, [])
        self.assertEqual(self.handles, self.discarded)
        self.assertEqual(local.setting(self.db, "reserved:" + aid), 1)
        self.assertEqual(len(local.records(self.db, PLATFORM)), 1)

    def test_paused_target_and_concurrent_pause_block_binding(self):
        aid = self.call(TOKEN)["id"]
        def pause():
            with self.db:
                local.set_value(self.db, "paused-profile:" + aid, 1)
        self.on_query = pause
        self.assertEqual(self.call(TOKEN, aid)["error"], "profile_paused")
        calls = self.acquire.call_count
        self.assertEqual(self.call(dict(email=EMAIL, refreshToken=TOKEN))["error"], "profile_paused")
        self.assertEqual(self.acquire.call_count, calls)
        self.assertEqual(self.kept, self.handles[:1])
        self.assertEqual(self.discarded, self.handles[1:])
        self.assertEqual(len(local.profiles(self.db)), 1)

    def test_final_verification_failure_rolls_back_account_and_quota(self):
        pending = self.call(dict(email=EMAIL))
        self.verify_error = AgyQuotaError("isolation_failed")
        self.assertEqual(self.call(TOKEN, pending["id"])["error"], "isolation_failed")
        self.assertEqual(local.profiles(self.db), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM local_readings").fetchone()[0], 0)
        self.assertEqual(local.setting(self.db, "reserved:" + pending["id"]), 1)
        self.assertEqual(self.handles, self.discarded)

    def test_ambiguous_owner_and_existing_profile_id_cannot_be_reclaimed(self):
        with self.db:
            for aid in ("a"*16, "b"*16):
                local.register(self.db, PLATFORM, aid=aid, label="fixture", plan=None, email=EMAIL)
        self.assertEqual(self.call(dict(email=EMAIL, refresh_token=TOKEN))["error"], "agy_ambiguous")
        self.assertEqual(self.call(dict(email=EMAIL))["error"], "agy_ambiguous")
        self.acquire.assert_not_called()
        with self.db:
            self.db.execute("INSERT INTO local_profiles VALUES (?,NULL,NULL)", (f"{1:016x}",))
        self.account["email"] = "someone@example.org"
        self.assertEqual(self.call(TOKEN)["error"], "invalid_profile")
        self.assertEqual(self.discarded, self.handles)
        self.assertEqual(len(local.records(self.db, PLATFORM)), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM local_profiles").fetchone()[0], 1)

    def test_error_codes_never_expose_exception_details_or_fall_back_to_reserving(self):
        for failure, error in ((AgyQuotaError("invalid_grant"), "agy_invalid_grant"),
                               (AgyQuotaError("timeout"), "timeout"),
                               (AgyQuotaError(SECRET), "storage"), (RuntimeError(SECRET), "storage")):
            self.acquire.side_effect = failure
            self.assertEqual(self.call(dict(email=EMAIL, refresh_token=TOKEN))["error"], error)
        self.assertEqual(local.records(self.db, PLATFORM), [])
        self.assertFalse(self.db.execute("SELECT * FROM local_settings").fetchall())


if __name__ == "__main__":
    unittest.main()
