"""Synthetic Cockpit v1.6.9 switches and session_usage_events only."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
try:
    import account_identity as identity
    from account_usage import Event
    import quota_cockpit_codex as cockpit
    import quota_cockpit_usage as usage
    import quota_timeline as timeline
finally:
    sys.path.pop(0)


CUT = 1_790_000_000
NOW = CUT + 1000
OPEN = CUT + 100
CLOSE = CUT + 600
AT = CUT + 250
A, B = "mock-private-A", "mock-private-B"
X, Y = "a" * 16, "b" * 16
IDS = {A: X, B: Y}
MISSING = (None, "缺少该时段的账号证据")


def event(at=AT, **changes):
    return replace(Event(at, "__default__", "fixture-session", "fixture-model", 30, 25, 7), **changes)


def switch(at, uid=A, total=0):
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
    prefix = f"{stamp}  INFO [Codex Switch][Backend] "
    if total is None:
        return prefix + f"switch_codex_account started: account_id={uid}\n"
    return prefix + (f"switch_account_managed finished: account_id={uid}, "
                     f"elapsed_ms=0, total_ms={total}\n")


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / ".cockpit_tools"
        self.log = self.root / "logs" / "app.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_text(switch(OPEN) + switch(CLOSE, B), encoding="utf-8")
        self.store = self.root / "codex_session_usage.sqlite"
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        timeline.initialize(db)
        db.execute("CREATE TABLE local_accounts(id,platform,created)")
        db.execute("CREATE TABLE local_settings(key,value)")
        db.execute("INSERT INTO quota_timeline_meta VALUES(1,?,NULL,0,0)", (CUT,))
        db.execute("INSERT INTO local_settings VALUES('initialized',?)", (CUT,))
        db.executemany("INSERT INTO local_accounts VALUES(?,'codex',?)",
                       [(aid, CUT - 100) for aid in IDS.values()])
        self.accounts = {aid: {"_created": CUT - 100} for aid in IDS.values()}
        db.commit()

    def usage(self, *rows):
        with closing(sqlite3.connect(self.store)) as src, src:
            src.execute("""CREATE TABLE session_usage_events (
                timestamp,instance_id,session_id,model,input_tokens,cached_input_tokens,output_tokens,
                file_path TEXT DEFAULT 'file-private-value')""")
            src.executemany("INSERT INTO session_usage_events VALUES(?,?,?,?,?,?,?,'private-path')",
                            [(e.at, e.instance, e.session, e.model, e.inp, e.cached, e.out) for e in rows])

    def fill(self, events=None, links=(), ids=IDS, since=CUT - 100, now=NOW, details=None):
        return cockpit.backfill(self.db, self.home, self.root, ids, since, now,
                                events=events, links=links, details=details)

    def retain(self, *events, links=(), now=NOW):
        index = timeline.index(self.db, now)
        index.protect_links(links)
        warnings = []
        result = timeline.retain(self.db, index, events, self.accounts, now, warnings, {})
        self.assertEqual(warnings, [])
        return result

    def test_offline_rows_preview_rollback_and_exact_match_only(self):
        self.usage(event(), event(AT + 1, instance="elsewhere"), event(session=""),
                   event(model="group/pooled"), event(cached=99), event(NOW + 1), event(CUT - 200))
        original = self.store.read_bytes()
        rows = cockpit.read_events(self.home, self.root, CUT, NOW)
        self.assertEqual(rows, [event()])
        self.db.execute("SAVEPOINT preview")
        self.assertEqual(self.fill(rows), {"added": 1, "conflicts": 0})
        self.assertEqual(self.retain(event()), [(X, cockpit._REASON)])
        self.db.execute("ROLLBACK TO preview")
        self.assertEqual(self.retain(event()), [MISSING])
        self.db.execute("RELEASE preview")
        self.assertEqual(self.fill()["added"], 1)
        self.assertEqual(self.fill()["added"], 0)
        self.assertEqual(self.store.read_bytes(), original)
        self.assertEqual(list(self.root.glob("*.sqlite-*")), [])
        self.log.unlink()
        self.store.unlink()
        self.assertEqual(self.fill()["added"], 0)
        self.assertEqual(self.retain(event()), [(X, cockpit._REASON)])
        self.assertEqual(self.retain(event(AT+1), event(session="other"), event(model="other"),
                                     event(inp=31), event(cached=24), event(out=6),
                                     event(manual=True), event(routed=True)), [MISSING] * 8)
        self.assertEqual(self.retain(event(), event()), [MISSING, MISSING])
        idx = timeline.index(self.db, NOW)
        self.assertEqual(idx.resolve("__default__", AT), MISSING)
        self.assertIsNone(idx.active_id)
        self.assertFalse(idx.conflict)
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 0)
        dump = "\n".join(self.db.iterdump())
        for private in (A, B, "fixture-session", "fixture-model", "private-path", str(self.home)):
            self.assertNotIn(private, dump)

    def test_same_thread_bounded_successes_and_full_transition_guard(self):
        self.log.write_text(switch(OPEN) + switch(CLOSE - 60, B, None) + switch(CLOSE, B, 60_000)
                            + switch(CLOSE + 100, A), encoding="utf-8")
        rows = [event(t) for t in (OPEN - 10, OPEN, OPEN + 5, OPEN + 6, CLOSE - 66, CLOSE - 65,
                                  CLOSE - 30, CLOSE, CLOSE + 5, CLOSE + 6, CLOSE + 100, CLOSE + 300)]
        self.assertEqual(self.fill(rows), {"added": 3, "conflicts": 0})
        self.assertEqual([a for a, _ in self.retain(*rows)],
                         [None, None, None, X, X, None, None, None, None, Y, None, None])

    def test_restored_request_matches_its_fingerprint_until_native_usage_returns(self):
        self.usage(event())
        rows = cockpit.read_events(self.home, self.root, CUT, NOW)
        with patch("account_usage.tokei_events", return_value=([], [], False)):
            counts = usage.codex_requests(self.db, object(), rows, CUT, NOW)
        self.assertEqual(counts["requests"], 1)
        self.assertEqual(self.fill(rows)["added"], 1)
        restored, count = usage.merge_codex(self.db, [], CUT, NOW)
        self.assertEqual(count, 1)
        self.assertNotEqual(restored[0].session, rows[0].session)
        self.assertEqual(self.retain(*restored), [(X, cockpit._REASON)])
        native, count = usage.merge_codex(self.db, [event()], CUT, NOW)
        self.assertEqual(count, 0)
        self.assertEqual(self.retain(*native), [(X, cockpit._REASON)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM codex_owners").fetchone()[0], 0)

    def test_no_owner_from_unbounded_ambiguous_or_interrupted_switches(self):
        for log in (switch(OPEN), switch(OPEN, A, None) + switch(CLOSE, B),
                    switch(OPEN) + switch(AT + 20, B, None) + switch(CLOSE, B),
                    switch(OPEN) + switch(OPEN, B, None) + switch(CLOSE, B),
                    switch(OPEN) + switch(OPEN, B) + switch(CLOSE, B),
                    switch(OPEN) + switch(CLOSE, B) + switch(CLOSE),
                    switch(OPEN) + switch(AT + 10, "not-known") + switch(CLOSE, B),
                    switch(OPEN) + switch(NOW + 1, B)):
            with self.subTest(log=log):
                self.log.write_text(log, encoding="utf-8")
                self.assertEqual(self.fill([event()])["added"], 0)
                self.assertEqual(self.retain(event()), [MISSING])
        self.log.write_text(switch(OPEN), encoding="utf-8")
        day = datetime.fromtimestamp(CLOSE, timezone.utc).date()
        self.log.with_name(f"app.log.{day}").write_text(switch(CLOSE, B), encoding="utf-8")
        self.assertEqual(self.fill([event()])["added"], 0)

    def test_manual_rule_priority_in_both_directions(self):
        links = [dict(start=AT, end=AT + 1, id=Y)]
        self.assertEqual(self.fill([event()], links=links)["added"], 0)
        self.assertEqual(self.fill([event(), event(AT + 1)])["added"], 2)
        self.assertEqual(self.retain(event(), event(AT + 1), links=links), [MISSING, (X, cockpit._REASON)])
        self.assertEqual(self.retain(event()), [(X, cockpit._REASON)])

    def test_local_evidence_conflicts_and_original_fingerprints_are_final(self):
        key = identity._request_key(event(), CUT, NOW)
        tag = timeline.ownertag(Y, CUT - 100)
        self.db.execute("INSERT INTO codex_owners VALUES(?,?,?)", (key, AT, tag))
        self.assertEqual(self.fill([event()])["added"], 0)
        self.assertEqual(self.retain(event()), [(Y, "本机已核实记录")])
        self.db.execute("UPDATE codex_owners SET owner=X''")
        self.assertEqual(self.fill([event()])["added"], 0)
        self.assertEqual(self.retain(event()), [(None, "本机已核实记录与当前证据冲突")])
        self.assertEqual(self.fill([event(AT + 1)])["added"], 1)
        timeline.sample(self.db, AT - 30, X)
        timeline.sample(self.db, AT + 30, Y)
        self.assertEqual(self.retain(event(AT + 1)), [(None, "两次采样之间发生切号")])
        self.assertEqual(self.fill([event(AT + 260)])["added"], 0)
        timeline.sample(self.db, AT + 90, Y)
        self.assertEqual(self.retain(event(AT + 60)), [(Y, "相邻两次同号采样")])
        self.assertEqual(self.retain(event(AT + 260)), [MISSING])

    def test_later_contradiction_and_duplicated_rows_never_retarget(self):
        self.assertEqual(self.fill([event(), event(), event(AT + 1)]), {"added": 1, "conflicts": 1})
        self.log.write_text(switch(OPEN, B) + switch(CLOSE), encoding="utf-8")
        self.assertEqual(self.fill([event(AT + 1)]), {"added": 0, "conflicts": 1})
        self.assertEqual(self.retain(event(AT + 1)), [MISSING])
        self.log.write_text(switch(OPEN) + switch(CLOSE, B), encoding="utf-8")
        self.assertEqual(self.fill([event(AT + 1)])["added"], 0)
        self.assertEqual(self.retain(event(AT + 1)), [MISSING])

    def test_new_intervening_switch_revokes_even_if_original_file_rotated(self):
        self.assertEqual(self.fill([event()])["added"], 1)
        self.log.write_text(switch(AT - 20, B), encoding="utf-8")
        self.assertEqual(self.fill([]), {"added": 0, "conflicts": 1})
        self.assertEqual(self.retain(event()), [MISSING])

    def test_birth_pending_expiry_and_initialization_boundaries(self):
        self.assertEqual(self.fill([event()], since=AT)["added"], 0)
        self.assertEqual(self.fill([event()], ids={A: X, B: X})["added"], 0)
        late = cockpit.backfill(self.db, self.home, self.root, IDS, CUT, NOW, events=[event()],
                                created={A: AT + 1, B: CUT})
        self.assertEqual(late["added"], 0)
        self.db.execute("UPDATE local_settings SET value=?", (AT,))
        self.assertEqual(self.fill([event()])["added"], 0)
        self.db.execute("UPDATE local_settings SET value=?", (CUT,))
        self.db.execute("INSERT INTO local_settings VALUES(?,1)", ("reserved:" + X,))
        self.assertEqual(self.fill([event()])["added"], 0)
        self.db.execute("DELETE FROM local_settings WHERE key GLOB 'reserved:*'")
        self.assertEqual(self.fill([event()])["added"], 1)
        self.assertEqual(self.retain(event(), now=NOW + 35 * 86400), [MISSING])
        self.accounts[X]["_created"] = AT + 1
        self.assertEqual(self.retain(event()), [MISSING])
        self.accounts.pop(X)
        self.assertEqual(self.retain(event()), [MISSING])

    def test_read_only_errors_are_bounded_and_closed(self):
        self.assertEqual(cockpit.read_events(self.home, self.root, CUT, NOW), [])
        with self.assertRaises(cockpit.CockpitCodexError) as caught:
            cockpit.read_events(self.home, self.home / "other", CUT, NOW)
        self.assertEqual(caught.exception.code, "unsafe")
        self.usage(event(), event(AT + 1))
        with patch.object(cockpit, "_MAX_ROWS", 1), self.assertRaises(cockpit.CockpitCodexError) as caught:
            cockpit.read_events(self.home, self.root, CUT, NOW)
        self.assertEqual(caught.exception.code, "limit")
        marker = Path(str(self.store) + "-wal")
        marker.touch()
        with self.assertRaises(cockpit.CockpitCodexError) as caught:
            self.fill()
        self.assertEqual(caught.exception.code, "busy")
        marker.unlink()
        self.log.write_text(switch(OPEN) + switch(AT, "bad id") + switch(CLOSE, B), encoding="utf-8")
        with self.assertRaises(cockpit.CockpitCodexError) as caught:
            self.fill()
        self.assertEqual(str(caught.exception), "invalid")

    def test_details_only_count_new_unique_owners_and_seconds(self):
        self.log.write_text(switch(OPEN) + switch(CLOSE, B) + switch(CLOSE + 200, A),
                            encoding="utf-8")
        details = {}
        self.assertEqual(self.fill([event(AT - 40)])["added"], 1)
        duplicate = event(AT + 5, inp=12_345, cached=10_000, out=400)
        rows = [event(CLOSE + 50, inp=100, cached=100, out=0),
                event(AT + 90, inp=500, cached=460, out=101), event(AT),
                event(AT - 40), event(AT - 10), duplicate, duplicate,
                event(CLOSE + 120, instance="other"), event(CLOSE + 110, routed=True),
                event(NOW - 5, inp=2000)]
        links = [dict(start=AT - 10, end=AT, id=Y)]
        self.assertEqual(self.fill(rows, links=links, details=details), dict(added=3, conflicts=1))
        self.assertEqual(details, dict(byAccount={
            X: dict(owners=2, tokens=638, first=AT, last=AT + 90),
            Y: dict(owners=1, tokens=100, first=CLOSE + 50, last=CLOSE + 50),
        }, revoked=0, reason=None))
        self.assertIs(type(details["byAccount"][X]["tokens"]), int)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(quota_cockpit_codex)")}
        self.assertEqual(columns, {"fingerprint", "at", "owner", "opened", "stop", "closed"})
        self.assertEqual(self.fill(rows[:4], details=details), dict(added=0, conflicts=0))
        self.assertEqual(details, dict(byAccount={}, revoked=0, reason="already_owned"))

    def test_status_reasons_and_no_log_scan_for_protected_or_empty_batches(self):
        details = {}
        with patch.object(cockpit, "_switches", side_effect=AssertionError("unnecessary scan")):
            for rows in ([], [event(routed=True)], [event(recovered_key=b"x" * 32)], [event(CUT)]):
                self.fill(rows, details=details)
                self.assertEqual(details, dict(byAccount={}, reason="no_eligible_requests", revoked=0))
            self.fill([event()], links=[dict(start=AT, end=AT + 1, id=Y)], details=details)
            self.assertEqual(details["reason"], "already_owned")
            key = identity._request_key(event(), CUT, NOW)
            tag = timeline.ownertag(Y, CUT - 100)
            self.db.execute("INSERT INTO codex_owners VALUES(?,?,?)", (key, AT, tag))
            self.fill([event()], details=details)
            self.assertEqual(details["reason"], "already_owned")
            timeline.sample(self.db, AT + 10, X)
            timeline.sample(self.db, AT + 40, X)
            self.fill([event(AT + 20)], details=details)
            self.assertEqual(details["reason"], "already_owned")
        self.fill([event(CLOSE + 30)], details=details)
        self.assertEqual(details["reason"], "no_eligible_requests")
        self.log.write_text(switch(OPEN), encoding="utf-8")
        self.fill([event(AT + 110)], details=details)
        self.assertEqual(details, dict(byAccount={}, reason="no_switch_pair", revoked=0))

    def test_conflict_rechecks_old_proof_without_usage_and_revokes_only_once(self):
        self.assertEqual(self.fill([event(), event(AT + 1)])["added"], 2)
        self.log.write_text(switch(OPEN) + switch(OPEN, B, None) + switch(CLOSE, B), encoding="utf-8")
        details = {}
        self.db.execute("SAVEPOINT preview")
        self.assertEqual(self.fill([], details=details), dict(added=0, conflicts=2))
        self.assertEqual(details, dict(byAccount={}, revoked=2, reason="conflict"))
        self.assertEqual(self.retain(event()), [MISSING])
        self.db.execute("ROLLBACK TO preview")
        self.db.execute("RELEASE preview")
        self.assertEqual(self.retain(event()), [(X, cockpit._REASON)])
        self.fill([], details=details)
        self.assertEqual(details["revoked"], 2)
        with patch.object(cockpit, "_switches", side_effect=AssertionError("already invalidated")):
            self.fill([event()], details=details)
            self.assertEqual(details, dict(byAccount={}, revoked=0, reason="conflict"))
            self.fill([], details=details)
            self.assertEqual(details["revoked"], 0)
        self.assertEqual(self.retain(event(), event(AT + 1)), [MISSING, MISSING])

    def test_late_completion_reveals_overlapping_switch_even_if_start_rotated(self):
        self.assertEqual(self.fill([event()])["added"], 1)
        # The third switch actually began before AT, not after CLOSE.
        self.log.write_text(switch(OPEN) + switch(CLOSE, B) + switch(CLOSE + 30, A, 450_000),
                            encoding="utf-8")
        details = {}
        self.assertEqual(self.fill([event(AT + 30)], details=details), dict(added=0, conflicts=2))
        self.assertEqual(details, dict(byAccount={}, revoked=1, reason="conflict"))
        self.assertEqual(self.retain(event(), event(AT + 30)), [MISSING, MISSING])

    def test_fingerprint_supersedes_prior_and_never_gets_modified(self):
        self.assertEqual(self.fill([event(), event(AT + 1)])["added"], 2)
        self.db.execute("ALTER TABLE local_accounts ADD COLUMN owner BLOB")
        tags = {aid: timeline.ownertag(uid, CUT - 100) for uid, aid in IDS.items()}
        self.db.executemany("UPDATE local_accounts SET owner=? WHERE id=?",
                            [(tag, aid) for aid, tag in tags.items()])
        records = [(identity._request_key(event(at), CUT, NOW), at, tags[aid])
                   for at, aid in [(AT, X), (AT + 1, Y)]]
        self.db.executemany("INSERT INTO codex_owners VALUES(?,?,?)", records)
        details = {}
        with patch.object(cockpit, "_switches", side_effect=AssertionError("permanent local evidence")):
            self.assertEqual(self.fill([event(), event(AT + 1)], details=details), dict(added=0, conflicts=1))
            self.assertEqual(details, dict(byAccount={}, revoked=1, reason="conflict"))
            self.fill([event(), event(AT + 1)], details=details)
            self.assertEqual(details, dict(byAccount={}, revoked=0, reason="already_owned"))
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM codex_owners ORDER BY at")],
                         records)

    def test_local_conflict_revokes_old_span_and_allows_new_disjoint_span(self):
        self.assertEqual(self.fill([event()])["added"], 1)
        timeline.sample(self.db, AT + 50, Y)
        self.log.write_text(switch(CLOSE, B) + switch(CLOSE + 150, A), encoding="utf-8")
        details = {}
        stamp = CLOSE + 50
        fresh = event(stamp, inp=80, cached=70, out=11)
        self.assertEqual(self.fill([event(), fresh], details=details), dict(added=1, conflicts=1))
        self.assertEqual(details, dict(byAccount={Y: dict(owners=1, tokens=91, first=stamp, last=stamp)},
                                       revoked=1, reason=None))
        self.assertEqual(self.retain(event(), fresh), [MISSING, (Y, cockpit._REASON)])


if __name__ == "__main__":
    unittest.main()
