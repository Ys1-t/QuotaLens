"""Offline integration tests for the standalone ledger and packaged command surface."""
import importlib.util
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

NOW = 1_800_000_000
A = "synth-1@example.invalid"
B = "synth-2@example.invalid"
OLD = "raw-private-id"
ROOT = Path(__file__).resolve().parents[1]


def identity(email=A):
    return dict(email=email, plan="plus")


def quota(at=NOW, email=A, pct=70, key="weekly"):
    return dict(**identity(email), windows=[dict(key=key, remaining=pct, observedAt=at, resetAt=NOW+2400)])


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT/"windows"), *sys.path]))
        import quota_local as local
        import quota_poll as poll
        import account_usage as usage
        import quota_local_agy as ag
        self.local, self.poll, self.usage, self.ag = local, poll, usage, ag
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root/".tokei-accounts"
        self.home = self.root/".codex"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.clock = self.enterContext(patch.object(poll.time, "time", return_value=NOW))
        self.exe = self.enterContext(patch.object(poll.discovery, "executable", return_value=self.root/"mock.exe"))
        self.cod = self.enterContext(patch.object(poll.codex, "read_identity", return_value=identity()))
        self.agy = self.enterContext(patch.object(poll.agy, "read_identity",
                                  return_value=dict(email=B, plan=None)))
        self.cod_limits = self.enterContext(patch.object(poll.codex, "read_account", return_value=quota()))
        self.ag_limits = self.enterContext(patch.object(poll.agy, "read_account",
                                  return_value=quota(email=B, key="gemini-weekly")))
        self.login = self.enterContext(patch.object(poll, "create_profile",
                                  return_value=self.state/"codex-profiles"/("a"*16)))

    def command(self, *args):
        return self.poll.dispatch(self.root, self.state, list(args))

    def db(self):
        return self.local.ledger(self.root, self.state, int(self.clock.return_value))

    def legacy(self):
        root = self.root/".cockpit_tools"
        root.mkdir()
        p = root/"codex_accounts.sqlite"
        with closing(sqlite3.connect(p)) as db, db:
            db.execute("CREATE TABLE summaries(account_id,email,plan_type,created_at,last_used,source,position)")
            db.execute("INSERT INTO summaries VALUES(?,?,?,?,?,0,0)",(OLD,A,"plus",NOW-5000,NOW-300))
        with closing(sqlite3.connect(root/"codex-quota-history-v1.sqlite")) as db, db:
            db.execute("CREATE TABLE quota_samples(account_id,identity,observed_at,short_remaining,weekly_remaining)")
            for at, pct in ((NOW-150, 90),(NOW-105, 75)):
                db.execute("INSERT INTO quota_samples VALUES(?,?,?,NULL,?)",(OLD,"old-identity",at*1000,pct))
        self.state.mkdir()
        self.usage.observe(self.state, NOW-180, OLD)
        self.usage.observe(self.state, NOW-70, OLD)
        return p

    def test_migrate_once_without_id_or_address_and_retain_history(self):
        p = self.legacy()
        initial = p.read_bytes()
        self.assertEqual(self.command("initialize")["standalone"]["imported"], 1)
        self.assertEqual(initial, p.read_bytes())
        aid = self.usage.public_id(OLD)
        real = Path.__truediv__
        def deny(path, key):
            if key in (".cockpit_tools", ".antigravity_cockpit", "Cockpit Tools",
                       "subscription-readings.sqlite", "account-observations.sqlite"):
                raise AssertionError("A legacy input was requested")
            return real(path, key)
        with patch.object(Path, "__truediv__", deny):
            self.assertTrue(self.command("cache")["ok"])
            with self.db() as db:
                idx = self.poll.timeline.index(db, NOW)
                self.assertIsNone(idx.active_id)
                self.assertEqual(idx.resolve("__default__", NOW-120)[0], aid)
                self.assertEqual([r[3] for r in self.local.points(db,"codex",NOW)], [90,75])
            self.assertEqual(self.command("direct","codex")["id"], aid)
            with self.db() as db:
                self.assertEqual(len(self.local.records(db,"codex")), 1)
                self.assertEqual(self.poll.timeline.index(db, NOW).active_id, aid)
                self.assertEqual([r[-1] for r in self.local.points(db,"codex",NOW)],
                                 ["imported","imported","codex-cli"])
        raw = (self.state/self.local.NAME).read_bytes()
        for secret in (A,OLD,"old-identity","access_token","auth.json"):
            self.assertNotIn(secret.encode(),raw)

    def test_clean_install_never_requires_bridge_and_no_implicit_live_read(self):
        self.assertEqual(self.command("initialize")["updated"], 0)
        self.assertTrue(self.command("poll")["ok"])
        self.assertTrue(self.command("poll")["skipped"])
        self.cod.assert_called_once()
        self.agy.assert_called_once()
        self.cod_limits.assert_not_called()
        self.ag_limits.assert_not_called()
        self.login.assert_not_called()
        self.assertNotIn("cockpit", [args.args[0] for args in self.exe.call_args_list])
        with self.db() as db:
            self.assertEqual(self.local.info(db)["count"], 2)
            self.assertEqual(self.local.info(db)["samples"], 0)
            self.assertFalse(self.local.info(db)["autoRefresh"])

    def test_join_current_is_identity_only_and_idempotent_for_both_platforms(self):
        for platform in ("codex", "antigravity"):
            result = self.command("join-current", platform)
            self.assertEqual(result, dict(ok=True, verified=True, platform=platform, id=result["id"],
                                          existing=False, count=0))
            self.assertEqual(self.command("join-current", platform), dict(result, existing=True))
        self.assertEqual(self.cod.call_count, 2)
        self.assertEqual(self.agy.call_count, 2)
        self.cod_limits.assert_not_called()
        self.ag_limits.assert_not_called()
        self.login.assert_not_called()
        with self.db() as db:
            self.assertEqual(self.local.info(db)["count"], 2)
            self.assertEqual(self.local.info(db)["samples"], 0)
        for secret in (A, B):
            self.assertNotIn(secret.encode(), (self.state/self.local.NAME).read_bytes())

    def test_join_requires_unambiguous_identity_and_rejects_unverified_profiles(self):
        self.agy.return_value = {"email": None, "plan": None}
        self.assertEqual(self.command("join-current", "antigravity"), dict(ok=False, error="unverified"))
        self.cod.side_effect = self.poll.codex.CodexQuotaError("no_account")
        self.assertEqual(self.command("join-current", "codex"), dict(ok=False, error="no_account"))
        self.cod.side_effect = None
        with self.db() as db:
            for aid in ("1"*16, "2"*16):
                self.local.register(db, "codex", aid=aid, email=A, label="hidden", plan="plus")
        self.assertEqual(self.command("join-current", "codex")["error"], "identity_mismatch")
        self.cod_limits.assert_not_called()
        self.login.return_value.mkdir(parents=True)
        self.assertEqual(self.command("login-confirmed", "codex")["error"], "identity_mismatch")
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile="a"*16, id=None)])
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_profile_can_bind_after_failed_limits_without_losing_existing_default(self):
        active = self.command("join-current", "codex")["id"]
        self.login.return_value.mkdir(parents=True)
        self.cod_limits.side_effect = self.poll.codex.CodexQuotaError("timeout")
        self.cod.return_value = identity(B)
        result = self.command("login-confirmed", "codex")
        self.assertEqual(result, dict(ok=True, verified=True, platform="codex", count=0,
                                      id=result["id"], existing=False, warning="timeout"))
        self.assertNotEqual(result["id"], active)
        self.assertEqual(self.cod.call_args.args[1], self.login.return_value)
        self.assertEqual(self.cod_limits.call_count, 1)
        with self.db() as db:
            self.assertEqual(self.poll.timeline.index(db, NOW).active_id, active)
            self.assertEqual(self.local.profiles(db), [dict(profile="a"*16, id=result["id"])])
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.assertEqual(self.command("profile", "a"*16), dict(ok=False, error="timeout"))
        self.cod_limits.side_effect = None
        self.cod_limits.return_value = quota(email=B)
        self.assertEqual(self.command("profile", "a"*16)["id"], result["id"])
        self.login.assert_called_once()

    def test_profile_mismatch_is_not_converted_to_an_identity_only_success(self):
        aid = self.command("join-current", "codex")["id"]
        self.login.return_value.mkdir(parents=True)
        self.cod.reset_mock()
        self.cod_limits.side_effect = self.poll.codex.CodexQuotaError("account_changed")
        self.assertEqual(self.command("login-confirmed", "codex", aid)["error"], "account_changed")
        self.cod.assert_not_called()
        self.cod_limits.side_effect = self.poll.codex.CodexQuotaError("request_failed")
        self.cod.return_value = identity(B)
        self.assertEqual(self.command("profile", "a"*16)["error"], "account_changed")
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile="a"*16, id=None, expected=aid)])
            self.assertEqual(len(self.local.records(db, "codex")), 1)
        self.cod.return_value = identity(A)
        connected = self.command("profile", "a"*16)
        self.assertEqual(connected, dict(ok=True, verified=True, platform="codex", id=aid,
                                         existing=True, warning="request_failed", count=0))
        self.cod_limits.side_effect = None
        self.cod_limits.return_value = quota(email=B)
        self.assertEqual(self.command("profile", "a"*16)["error"], "account_changed")
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile="a"*16, id=aid, error="account_changed")])
            self.assertFalse(list(self.local.points(db, "codex", NOW)))
        self.cod_limits.return_value = quota(email=A)
        self.assertEqual(self.command("profile", "a"*16)["id"], aid)
        with self.db() as db:
            self.assertEqual(self.local.profiles(db), [dict(profile="a"*16, id=aid)])

    def test_codex_context_mismatch_never_relabels_known_workspace(self):
        aid = self.command("join-current", "codex")["id"]
        self.cod.return_value = dict(identity(), _context=(b"w"*32, None))
        self.assertEqual(self.command("join-current", "codex")["id"], aid)
        self.cod.return_value = dict(identity(), _context=(None, b"u"*32))
        self.assertEqual(self.command("join-current", "codex")["id"], aid)
        self.cod.return_value = identity()
        self.assertTrue(self.command("join-current", "codex")["existing"])
        for conflict in ((b"x"*32, b"u"*32), (b"w"*32, b"v"*32)):
            self.cod.return_value = dict(identity(), _context=conflict)
            self.assertEqual(self.command("join-current", "codex")["error"], "identity_mismatch")
            self.cod_limits.return_value = dict(quota(), _context=conflict)
            self.assertEqual(self.command("refresh-current", "codex", aid)["error"], "account_changed")
            result = self.command("direct", "codex")
            self.assertFalse(result["verified"])
            self.assertIsNone(result["id"])
            self.assertEqual(len(result["transient"]), 1)
        with self.db() as db:
            self.assertEqual(len(self.local.records(db, "codex")), 1)
            self.assertEqual(self.local.info(db)["samples"], 0)
            self.assertEqual(db.execute("SELECT workspace,user FROM local_codex_context").fetchone(),
                             (b"w"*32, b"u"*32))

    def test_reservation_has_no_assumed_quota_period_before_verification(self):
        payload = json.dumps([[self.local._address("codex", A).hex(), "syn***@example.invalid"]])
        registered = self.command("reserve", "codex", payload)
        self.assertEqual(registered["added"], 1)
        with patch.object(self.usage, "tokei_events", return_value=([], [], False)):
            with self.db() as db:
                view = self.usage.collect(SimpleNamespace(), self.root, NOW, "7d", self.state, db=db)
        row, = view["accounts"]
        self.assertTrue(row["pendingLogin"])
        self.assertFalse(row["active"])
        self.assertEqual(row["windows"], [])
        self.assertEqual(row["models"], [])
        self.assertEqual(view["unassigned"], [])

    def test_reserved_entry_only_leaves_pending_state_on_verified_match(self):
        aid = "7"*16
        data = {"accounts": [{"id": aid}], "warnings": []}
        with self.db() as db:
            self.local.register(db, "codex", aid=aid, label="hidden", email=A, plan="plus")
            self.local.set_value(db, "reserved:" + aid, 1)
            self.local.enrich(data, self.root, db)
            self.assertTrue(data["accounts"][0]["pendingLogin"])
        self.cod.return_value = dict(identity(), plan="free")
        self.assertEqual(self.command("join-current", "codex")["error"], "identity_mismatch")
        with self.db() as db:
            self.assertEqual(self.local.setting(db, "reserved:" + aid), 1)
        self.cod.return_value = identity()
        self.assertEqual(self.command("join-current", "codex")["id"], aid)
        with self.db() as db:
            self.local.enrich(data, self.root, db)
            self.assertNotIn("pendingLogin", data["accounts"][0])
            self.assertIsNone(db.execute("SELECT value FROM local_settings WHERE key=?",
                                         ("reserved:" + aid,)).fetchone())

    def test_duplicate_profiles_retry_an_older_connection_when_newest_is_expired(self):
        self.login.return_value.mkdir(parents=True)
        self.cod_limits.return_value = quota(email=B)
        aid = self.command("login-confirmed", "codex")["id"]
        self.login.return_value = self.state/"codex-profiles"/("b"*16)
        self.login.return_value.mkdir()
        self.assertEqual(self.command("login-confirmed", "codex")["id"], aid)
        self.clock.return_value = NOW + self.poll.AUTO_INTERVAL + 1
        self.cod_limits.reset_mock()
        self.cod_limits.side_effect = [quota(email=A), self.poll.codex.CodexQuotaError("no_account"),
                                       quota(email=B, pct=55)]
        self.command("auto", "on")
        self.assertTrue(self.command("poll")["changed"])
        self.assertEqual([call.args[1].name for call in self.cod_limits.call_args_list],
                         [".codex", "b"*16, "a"*16])
        with self.db() as db:
            self.assertEqual([p[3] for p in self.local.points(db, "codex", NOW) if p[0] == aid], [55])

    def two_profiles(self):
        self.login.return_value.mkdir(parents=True)
        self.cod_limits.return_value = quota(email=B)
        aid = self.command("login-confirmed", "codex")["id"]
        self.login.return_value = self.state/"codex-profiles"/("b"*16)
        self.login.return_value.mkdir()
        self.assertEqual(self.command("login-confirmed", "codex")["id"], aid)
        self.cod_limits.reset_mock()
        return aid

    def test_manual_profile_recovers_only_through_another_confirmed_login_for_same_account(self):
        aid = self.two_profiles()
        other = self.command("join-current", "codex")["id"]
        with self.db() as db:
            db.execute("INSERT INTO local_profiles VALUES(?,?,NULL)", ("c"*16, other))
        self.cod_limits.side_effect = [self.poll.codex.CodexQuotaError("no_account"), quota(email=B, pct=35)]
        result = self.command("profile", "b"*16)
        self.assertEqual((result.get("id"), result.get("count")), (aid, 1))
        self.assertEqual([c.args[1].name for c in self.cod_limits.call_args_list], ["b"*16, "a"*16])
        with self.db() as db:
            self.assertEqual(self.poll.timeline.index(db, NOW).active_id, other)
            self.assertEqual([r[3] for r in self.local.points(db, "codex", NOW)], [35])
            self.assertEqual(len(self.local.records(db, "codex")), 2)
            self.assertEqual(next(p["profile"] for p in self.local.profiles(db) if p["id"] == aid), "a"*16)
        self.cod_limits.side_effect = self.poll.codex.CodexQuotaError("timeout")
        self.cod_limits.reset_mock()
        self.assertEqual(self.command("profile", "b"*16)["error"], "timeout")
        self.cod_limits.assert_called_once()

    def test_expired_default_falls_back_to_its_bound_profile_without_switching_the_default(self):
        aid = self.two_profiles()
        self.cod_limits.side_effect = [self.poll.codex.CodexQuotaError("no_account"), quota(email=B, pct=39)]
        reply = self.command("refresh-current", "codex", aid)
        self.assertEqual((reply.get("id"), reply.get("count")), (aid, 1))
        with self.db() as db:
            self.assertIsNone(self.poll.timeline.index(db, NOW).active_id)
        self.cod_limits.side_effect = None
        self.cod_limits.return_value = quota(email=A)
        self.cod_limits.reset_mock()
        self.assertEqual(self.command("refresh-current", "codex", aid)["error"], "account_changed")
        self.cod_limits.assert_called_once()

    def test_overlapping_manual_while_auto_runs_and_lease_expiry(self):
        aid = self.command("join-current", "codex")["id"]
        self.command("auto", "on")
        replies = []

        def in_progress(*args, **kwargs):
            if not replies:
                replies.append(None)
                replies[0] = self.command("refresh-current", "codex", aid)
            return quota()

        self.cod_limits.side_effect = in_progress
        self.assertTrue(self.command("poll")["ok"])
        self.assertEqual(replies, [dict(ok=False, error="refresh_in_progress")])
        self.cod_limits.assert_called_once()
        self.cod_limits.side_effect = None
        with self.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM local_settings WHERE key GLOB 'refreshing:*'").fetchone())
            self.local.set_value(db, "refreshing:codex:" + aid + ":stale", NOW - 500)
        self.assertTrue(self.command("refresh-current", "codex", aid)["ok"])

    def test_failed_profile_never_uses_unbound_login_or_changes_owner(self):
        aid = self.two_profiles()
        pending = "c"*16
        with self.db() as db:
            db.execute("INSERT INTO local_profiles VALUES(?,NULL,?)", (pending, aid))
        self.cod_limits.side_effect = [quota(email=A), self.poll.codex.CodexQuotaError("no_account")]
        self.assertFalse(self.command("profile", "b"*16)["ok"])
        self.assertEqual([c.args[1].name for c in self.cod_limits.call_args_list], ["b"*16, "a"*16])
        with self.db() as db:
            self.assertEqual([p[3] for p in self.local.points(db, "codex", NOW)], [70])
            self.assertEqual({p["id"] for p in self.local.profiles(db)}, {None, aid})

    def test_poll_summary_only_contains_current_verified_live_window_values(self):
        cx = self.command("direct", "codex")["id"]
        ag = self.command("direct", "antigravity")["id"]
        with self.db() as db:
            self.local.put(db, cx, "short", NOW-10, 50, NOW+100, "codex-cli")
            self.local.put(db, cx, "short", NOW-5, 45, None, "codex-cli")
            self.local.put(db, ag, "3p-weekly", NOW-10, 86, NOW, "agy-cli")
            self.local.put(db, ag, "3p-5h", NOW-5, 0, NOW+120, "agy-cli")
        reply = self.command("poll")
        self.assertCountEqual(reply["summary"], [
            dict(id=cx, platform="codex", key="weekly", remaining=70, observedAt=NOW, resetAt=NOW+2400),
            dict(id=ag, platform="antigravity", key="gemini-weekly", remaining=70, observedAt=NOW, resetAt=NOW+2400),
            dict(id=ag, platform="antigravity", key="3p-5h", remaining=0, observedAt=NOW-5, resetAt=NOW+120),
        ])
        with self.db() as db:
            from quota_poll import current_summary
            self.assertCountEqual(current_summary(db), reply["summary"])
        self.assertNotIn("summary", self.command("poll"))
        self.clock.return_value = NOW + 60
        self.cod.return_value = identity(B)
        ide = dict(available=True, account=A, updated=NOW + 60,
                   agevidence=dict(at=NOW + 60, roots={
                       "antigravity": self.ag.ag._digest("antigravity-account\0" + A)}))
        (self.state/"provider_quota_cache.json").write_text(
            json.dumps({"providers": {"antigravity": {"quota": ide}}}), encoding="utf8")
        self.assertEqual(self.command("poll")["summary"], [])
        self.clock.return_value = NOW + 2401
        self.cod.return_value = identity(A)
        self.assertEqual(self.command("poll")["summary"], [])

    def test_initial_empty_or_unusable_windows_preserve_verified_identity(self):
        self.login.return_value.mkdir(parents=True)
        self.cod_limits.return_value = dict(identity(B), windows=[])
        connected = self.command("login-confirmed", "codex")
        self.assertTrue(connected["ok"] and connected["verified"])
        self.assertEqual((connected["count"], connected["warning"]), (0, "no_limits"))
        with self.db() as db:
            self.assertEqual(self.local.profiles(db)[0]["id"], connected["id"])
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.cod_limits.return_value = quota(at=NOW + 100)
        direct = self.command("direct", "codex")
        self.assertTrue(direct["ok"] and direct["verified"])
        self.assertEqual((direct["count"], direct["warning"]), (0, "no_limits"))
        with self.db() as db:
            self.assertEqual(self.local.info(db)["samples"], 0)

    def test_overlap_with_auto_and_manual_queries_never_holds_db_or_repeats_limits(self):
        aid = self.two_profiles()
        self.clock.return_value = NOW + 601
        self.command("auto", "on")
        seen = []

        def manual(exe, directory, **kwargs):
            seen.append(directory.name)
            # A second process can acquire and release a write transaction
            # while the first is waiting for a client response.
            with closing(sqlite3.connect(self.state/self.local.NAME, timeout=.05)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self.local.set_value(db, "test-other-writer", NOW)
            if len(seen) == 1:
                other = self.command("profile", "a"*16)
                self.assertEqual(other, dict(ok=False, error="refresh_in_progress"))
                self.assertTrue(self.command("poll")["ok"])
            return quota(at=NOW + 601, email=B if directory.name != ".codex" else A)

        self.cod_limits.side_effect = manual
        self.assertEqual(self.command("profile", "b"*16)["id"], aid)
        self.assertEqual(seen, ["b"*16, ".codex"])
        self.clock.return_value += 60
        self.command("poll")
        self.assertEqual(seen, ["b"*16, ".codex"])

    def test_manual_refresh_defers_automatic_duplicate_but_other_accounts_remain_due(self):
        self.two_profiles()
        self.cod_limits.return_value = quota(email=A, pct=38)
        active = self.command("direct", "codex")["id"]
        self.cod_limits.reset_mock()
        self.command("auto", "on")
        self.clock.return_value = NOW + 60
        self.assertTrue(self.command("poll")["ok"])
        self.cod_limits.assert_not_called()
        self.assertEqual(self.ag_limits.call_count, 1)
        with self.db() as db:
            self.assertEqual(self.poll.timeline.index(db, NOW + 60).active_id, active)

    def test_deferred_default_uses_real_deadline_without_restarting_the_full_throttle(self):
        self.command("direct", "codex")
        self.cod_limits.reset_mock()
        self.command("auto", "on")
        # A manual refresh nine minutes ago need not wait *another* ten.
        self.clock.return_value = NOW + 540
        self.command("poll")
        self.cod_limits.assert_not_called()
        self.ag_limits.assert_called_once()
        self.clock.return_value = NOW + 600
        self.cod_limits.return_value = quota(at=NOW+600)
        self.command("poll")
        self.cod_limits.assert_called_once()
        self.ag_limits.assert_called_once()
        # The other provider keeps its own ten-minute cadence.
        self.clock.return_value = NOW + 1140
        self.cod.return_value = identity(B)
        self.command("poll")
        self.cod_limits.assert_called_once()
        self.assertEqual(self.ag_limits.call_count, 2)

    def test_automatic_failure_and_signed_out_client_wait_while_local_identity_sampling_continues(self):
        self.command("auto", "on")
        self.cod_limits.side_effect = self.poll.codex.CodexQuotaError("request_failed")
        self.ag_limits.side_effect = self.poll.agy.AgyQuotaError("no_account")
        self.agy.side_effect = self.poll.agy.AgyQuotaError("no_account")
        for delta in (0, 60, 120, 480, 540):
            self.clock.return_value = NOW + delta
            reply = self.command("poll")
            self.assertEqual(reply["observed"], 1)
            self.assertEqual(reply["summary"], [])
        self.assertEqual(self.cod.call_count, 5)
        self.cod_limits.assert_called_once()
        self.ag_limits.assert_called_once()
        with self.db() as db:
            aid = self.local.records(db, "codex")[0]["id"]
            self.assertEqual(self.poll.timeline.index(db, NOW + 540).resolve("", NOW + 90)[0], aid)
            self.assertEqual(self.local.info(db)["samples"], 0)
        self.clock.return_value = NOW + 600
        self.command("poll")
        self.assertEqual(self.cod_limits.call_count, 2)
        self.assertEqual(self.ag_limits.call_count, 2)

    def test_poll_detects_ag_switches_and_actual_snapshot_changes_without_auto_refresh(self):
        self.assertTrue(self.command("poll")["changed"])

        def tick():
            self.clock.return_value += 60
            return self.command("poll")["changed"]

        self.assertFalse(tick())
        self.agy.return_value = {"email": A, "plan": None}
        self.assertTrue(tick())
        self.assertFalse(tick())
        path = self.state/"provider_quota_cache.json"

        def snapshot(pct):
            q = dict(account=A, updated=NOW, available=True,
                     windows=[dict(id="antigravity-gemini-weekly", remaining_pct=pct, reset=NOW+500)])
            path.write_text(json.dumps({"providers": {"antigravity": {"quota": q}}}), encoding="utf8")

        snapshot(87)
        self.assertTrue(tick())
        self.assertFalse(tick())
        snapshot(86)
        self.assertTrue(tick())
        self.assertFalse(tick())
        self.cod_limits.assert_not_called()
        self.ag_limits.assert_not_called()

    def test_cancellation_is_forwarded_only_for_new_logins(self):
        stop = object()
        self.login.return_value.mkdir(parents=True)
        with self.db() as db:
            result = self.poll._profile(db, self.root, self.state, cancelled=stop)
            self.assertTrue(result["verified"])
            self.assertIs(self.login.call_args.kwargs["cancelled"], stop)
        self.command("profile", "a"*16)
        self.login.assert_called_once()

    def test_two_accounts_same_project_only_bracketed_intervals_are_attributed(self):
        for second, addr in [(0,A),(60,A),(120,B),(180,B),(600,B)]:
            self.clock.return_value = NOW+second
            self.cod.return_value = identity(addr)
            self.assertTrue(self.command("poll")["ok"])
        with self.db() as db:
            idx = self.poll.timeline.index(db,NOW+600)
            accounts=self.local.records(db,"codex")
            self.assertEqual(len(accounts),2)
            # Same exact session, no project name, and two different accounts.
            who=lambda t:idx.resolve("__default__",NOW+t,"one-session")[0]
            self.assertEqual(who(30),accounts[0]["id"])
            self.assertIsNone(who(90))
            self.assertEqual(who(150),accounts[1]["id"])
            self.assertIsNone(who(260))
            self.assertIsNone(idx.resolve("different-instance", NOW+30, "one-session")[0])
            hints=[(NOW+t,"one-session",dict(plan_type="plus",primary=dict(
                window_minutes=10080,used_percent=20,resets_at=NOW+2000))) for t in (30,90,150,260)]
            self.local.capture_codex(db,idx,self.local._codex_accounts(db),hints,NOW+600)
            points=list(self.local.points(db,"codex",NOW+600))
            self.assertEqual(sorted((p[2],p[3],p[-1]) for p in points),
                             [(NOW+30,80,"codex-log"),(NOW+150,80,"codex-log")])

    def test_verified_cost_and_unassigned_same_session_survive_reopen(self):
        self.legacy()
        self.command("initialize")
        event = self.usage.Event
        data = [event(NOW-121,"__default__","same","testmodel",100,20,70),
                event(NOW-20,"__default__","same","testmodel",100,20,70)]
        core = SimpleNamespace(_normalize=lambda x:x, _exact_pricing_id=lambda x:True,
            _codex_is_reserve_model=lambda x:False, _codex_estimated_cost=lambda *a:12,
            _quota_cost_value=lambda x:x)
        with patch.object(self.usage,"tokei_events",return_value=(data,[],False)):
            with self.db() as db:
                report=self.usage.collect(core,self.root,NOW,"7d",self.state,db=db)
        self.assertEqual(report["source"], "QuotaLens")
        self.assertNotIn("cockpit",report["connectors"])
        owner=report["accounts"][0]
        self.assertEqual(owner["models"][0]["requests"],1)
        self.assertEqual(report["unassigned"][0]["models"][0]["requests"],1)
        weekly=owner["windows"][0]
        self.assertAlmostEqual(weekly["sampleCost"]*100/weekly["sampleDrop"],80)
        self.assertEqual(weekly["traceSources"],["imported","imported"])
        self.assertNotIn(A,json.dumps(report))
        self.assertNotIn(OLD,json.dumps(report))

    def test_connected_profile_does_not_change_default_or_reassign_existing_record(self):
        self.legacy()
        self.command("poll")
        aid = self.usage.public_id(OLD)
        self.login.return_value.mkdir(parents=True)
        self.cod_limits.return_value=quota(email=B)
        self.assertEqual(self.command("login-confirmed","codex",aid)["error"], "account_changed")
        self.assertEqual(self.command("profile","a"*16)["error"], "account_changed")
        with self.db() as db:
            self.assertEqual(len(self.local.records(db,"codex")),1)
            self.assertIsNone(self.local.profiles(db)[0]["id"])
        self.cod_limits.return_value=quota(email=A)
        self.assertEqual(self.command("profile","a"*16)["id"],aid)
        self.login.return_value=self.state/"codex-profiles"/("b"*16)
        self.login.return_value.mkdir()
        self.cod_limits.return_value=quota(email=B)
        other=self.command("login-confirmed","codex")
        self.assertTrue(other["ok"])
        self.assertNotEqual(other["id"],aid)
        with self.db() as db:
            self.assertEqual(len(self.local.records(db,"codex")),2)
            self.assertEqual(self.poll.timeline.index(db,NOW).active_id,aid)

    def test_explicit_auto_refresh_throttle_and_opt_out(self):
        self.assertTrue(self.command("auto","on")["ok"])
        self.command("poll")
        self.assertEqual(self.cod_limits.call_count,1)
        self.assertEqual(self.ag_limits.call_count,1)
        self.clock.return_value=NOW+60
        self.command("poll")
        self.cod.assert_called_once()
        self.assertEqual(self.cod_limits.call_count,1)
        self.clock.return_value=NOW+601
        self.command("poll")
        self.assertEqual(self.ag_limits.call_count,2)
        self.assertEqual(self.cod_limits.call_count,2)
        self.assertFalse(self.command("auto","off")["autoRefresh"])
        self.clock.return_value=NOW+1300
        self.command("poll")
        self.assertEqual(self.ag_limits.call_count,2)
        self.assertEqual(self.cod_limits.call_count,2)
        self.login.assert_not_called()

    def test_offline_or_failures_do_not_retimestamp_or_invent_active_user(self):
        first=self.command("direct","codex")
        self.assertTrue(first["ok"])
        self.clock.return_value=NOW+75
        self.cod.side_effect=self.poll.codex.CodexQuotaError("no_account")
        self.cod_limits.side_effect=self.poll.codex.CodexQuotaError("request_failed")
        self.command("poll")
        self.assertFalse(self.command("direct","codex")["ok"])
        with self.db() as db:
            self.assertIsNone(self.poll.timeline.index(db,NOW+75).active_id)
            self.assertEqual([p[2] for p in self.local.points(db,"codex",NOW+75)],[NOW])

    def test_address_collision_and_wrong_plan_cannot_claim_a_subscription(self):
        self.legacy()
        self.command("initialize")
        self.cod_limits.return_value=dict(quota(),plan="team")
        self.assertIsNone(self.command("direct","codex")["id"])
        with self.db() as db:
            self.local.register(db,"codex",aid="b"*16,label="sec***@example.invalid",
                                plan="plus",email=A)
        self.cod_limits.return_value=quota()
        r=self.command("direct","codex")
        self.assertIsNone(r["id"])
        self.assertFalse(r["verified"])
        self.assertNotIn(A,json.dumps(r))
        with self.db() as db:
            self.assertEqual(len(list(self.local.points(db,"codex",NOW))),2)

    def test_old_commands_and_invalid_arguments_cannot_read_users_or_launch(self):
        for args in (["refresh-confirmed","codex","0"*16],["profile","../outside"],["auto","yes"],
                     ["join-current"], ["join-current", "unknown"], ["join-current", "codex", "extra"],
                     ["join-current", None],
                     ["direct","antigravity","extra"],["login-confirmed","codex","bad"],["poll","--dry-run"],
                     ["poll","--local-only"],["login-confirmed","antigravity"],["initialize","extra"]):
            self.assertFalse(self.command(*args)["ok"])
        self.assertFalse(self.state.exists())
        self.exe.assert_not_called()
        self.cod.assert_not_called()
        self.login.assert_not_called()

    def test_mixed_source_rounding_dip_does_not_erase_or_overprice_the_whole_week(self):
        end=NOW+86400
        raw=[(NOW-500,80,end),(NOW-400,64,None),(NOW-200,63,None),
             (NOW-179,64,end+1),(NOW-150,63,end),(NOW,62,end)]
        sources={t:("imported" if i<3 else "codex-log") for i,(t,_,_) in enumerate(raw)}
        events=[self.usage.Event(NOW-t,"__default__","same","model",10,5,3,cost=cost)
                for t,cost in ((450,16),(310,1000),(190,1000),(163,1000),(50,1))]
        week=self.usage.window_stats("weekly",raw,events,NOW,sources=sources)
        self.assertEqual(week["trace"],[[t,x] for t,x,_ in raw])
        self.assertEqual((week["sampleCost"],week["sampleDrop"],week["skipped"]),(17,17,1))
        self.assertEqual(week["reason"],"")
        for changed in [raw[:3]+[(NOW-179,64,end+700)]+raw[4:],
                        raw[:2]+[(NOW-200,60,None)]+raw[3:],
                        [(NOW-500,80,None)]+raw[1:]]:
            w=self.usage.window_stats("weekly",changed,events,NOW,sources=sources)
            self.assertNotEqual(w["reason"],"")

    def test_preview_reads_own_copy_without_changing_any_file(self):
        self.legacy()
        self.command("initialize")
        path=self.state/self.local.NAME
        old=path.read_bytes()
        with self.local.ledger(self.root,self.state,NOW,transient=True) as db:
            self.assertEqual(len(self.local.records(db,"codex")),1)
            self.local.identify(db,"codex",B,"plus")
            self.assertEqual(len(self.local.records(db,"codex")),2)
        self.assertEqual(old,path.read_bytes())
        with self.db() as db:
            self.assertEqual(len(self.local.records(db,"codex")),1)

    def test_malformed_old_sources_do_not_prevent_a_new_install(self):
        old=self.root/".cockpit_tools"
        old.mkdir()
        (old/"codex_accounts.sqlite").write_bytes(b"broken legacy file"*30)
        self.state.mkdir()
        (self.state/"subscription-readings.sqlite").write_bytes(b"not a database"*20)
        ready=self.command("initialize")
        self.assertTrue(ready["ok"])
        self.assertGreater(ready["standalone"]["importIssues"],0)
        self.assertEqual(self.command("poll")["observed"],2)

    def test_thirty_day_pool_can_pair_older_activity_in_today_report(self):
        self.command("initialize")
        with self.db() as db:
            a=self.local.identify(db,"codex",A,"plus")
            for days,pct in [(18,80),(12,50)]:
                self.local.put(db,a["id"],"30d",NOW-86400*days,pct,NOW+86400,"codex-cli")
            with patch.object(self.usage,"tokei_events",return_value=([],[],False)) as scan:
                self.usage.collect(SimpleNamespace(), self.root, NOW, "today", self.state, db=db)
            self.assertEqual(scan.call_args.args[1],NOW-30*86400)

    def test_migration_rolls_back_a_busy_source_and_retries_once(self):
        self.legacy()
        with patch.object(self.ag,"migrate",side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.command("initialize")["error"],"storage")
        for _ in range(2):
            self.assertEqual(self.command("initialize")["standalone"]["imported"],1)
        with self.db() as db:
            self.assertEqual(len(list(self.local.points(db,"codex",NOW))),2)

    def test_native_ide_evidence_is_unique_and_never_relabels_quota_timestamp(self):
        spec=importlib.util.spec_from_file_location("qa_local_usage", ROOT/"usage.30s.py")
        core=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name:core}):
            spec.loader.exec_module(core)
        def make(mail):
            quota=dict(available=True,account=mail,updated=NOW-300)
            quota["account_id"]=core._antigravity_account_id(quota,"")
            return quota
        one,two=make(A),make(B)
        p=dict(kind="ide",usage_root="antigravity")
        evidence=core._antigravity_usage_evidence
        self.assertEqual(evidence([p],[one],NOW)["roots"]["antigravity"],one["account_id"])
        self.assertEqual(one["updated"],NOW-300)
        for items in ([one,two],[one,None],[one,dict(one,stale=True)]):
            self.assertFalse(evidence([p,p],items,NOW)["roots"]["antigravity"])
        self.assertNotIn(A,json.dumps(evidence([p],[one],NOW)))
        self.assertEqual(evidence([p,dict(p,usage_root="antigravity-ide")],[one,two],NOW)["roots"],
                         {"antigravity":one["account_id"],"antigravity-ide":two["account_id"]})


if __name__ == "__main__":
    unittest.main()
