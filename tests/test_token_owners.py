"""Synthetic fixtures only. Never initialize or migrate the machine's ledger."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def stamp(day, hour=0, minute=0):
    return int(datetime(2026, 5, day, hour, minute).timestamp())


NOW = stamp(13, 14, 30)  # Wednesday, local wall clock.
A, B, G = "a" * 16, "b" * 16, "c" * 16


def event(at, model="openai/demo", inp=80, cached=30, out=20, *, key=None, route=None):
    return [at, "", 0, 0, 0, 0, inp, cached, out, 0, None, model, key, 0, 0, None, route]


class TokenOwnersTests(unittest.TestCase):
    def setUp(self):
        helpers = Path(__file__).resolve().parents[1] / "windows"
        self.enterContext(patch.object(sys, "path", [str(helpers), *sys.path]))
        import account_antigravity as ag
        import account_usage as usage
        import quota_local as local
        import quota_local_agy as agy
        import quota_timeline as timeline
        import token_owners
        self.ag, self.usage, self.local, self.agy, self.timeline = ag, usage, local, agy, timeline
        self.collect = token_owners.collect
        self.collect_periods = token_owners.collect_periods
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home / ".tokei-accounts"
        self.state.mkdir()
        self.events = []
        self.core = SimpleNamespace(
            HOME=str(self.home), _SCAN_CACHE_FILE=str(self.state / "scan_cache.json"),
            _scan_shard_dir=lambda: self.state, _SCAN_SHARD_MANIFEST="manifest.json", _SCAN_CACHE_VERSION=1,
            _load_json=lambda *_: {"format": 1, "meta": {"v": 1}, "shards": {"codex": ["synthetic"]}},
            _read_scan_shards=lambda *_, **kwargs: {"path": {
                "canonical": True, "session_id": "fixture-session", "event_count": len(self.events)}},
            _codex_quota_rows=lambda *_: self.events, _iso_to_epoch=lambda x: x,
        )
        # Alert on accidental rerouting to the full report or to a migration.
        for module, name in ((local, "_migration_codex"), (agy, "migrate"), (ag, "_legacy"),
                             (usage, "account_rows"), (usage, "window_stats"), (ag, "_window"),
                             (ag, "_prices"), (usage, "model_add"), (usage, "_codex_scan_start")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))

    def fixture(self, seed):
        with self.local.ledger(self.home, None, NOW, transient=True) as db:
            self.local.register(db, "codex", aid=A, label="ax***@example.invalid", plan="plus")
            self.local.register(db, "codex", aid=B, label="fixture", plan="pro")
            self.local.register(db, "antigravity", aid=G, label="ag***@example.invalid", plan="Pro")
            seed(db)
            db.commit()
            target = sqlite3.connect(self.state / self.local.NAME)
            try:
                db.backup(target)
            finally:
                target.close()

    def report(self, period="today", now=NOW):
        return self.collect(self.core, self.home, self.state, period, now)

    def periods(self, now=NOW):
        return self.collect_periods(self.core, self.home, self.state, now)

    def ledger(self, entries, metadata, *, root=None):
        root = root or self.state
        cache = root / "cache" / "scan_cache.d"
        cache.mkdir(parents=True, exist_ok=True)
        name = "gemini." + "1" * 16 + ".json"
        (root / self.ag.LEDGER).write_text(json.dumps({"events":entries,"version":2}),encoding="utf-8")
        (cache / "manifest.json").write_text(json.dumps({"shards":{"gemini":[name]}}),encoding="utf-8")
        session = self.home / ".gemini" / "antigravity-cli" / "conversations" / "fixture.db"
        (cache / name).write_text(json.dumps({str(session):{
            "rank":3,"events":[{"response_key":key} for key in metadata]}}),encoding="utf-8")

    def test_codex_uses_exact_owner_masks_and_event_counts_without_mutating_state(self):
        def seed(db):
            for at, aid in [(NOW-400, A), (NOW-300, A), (NOW-200, B), (NOW-100, B)]:
                self.timeline.sample(db,at,aid)
        self.fixture(seed)
        duplicate = event(NOW-340,key="copy")
        self.events = [duplicate,duplicate,event(NOW-335),event(NOW-155),event(NOW-250),
                       event(NOW-350,route="group/test"),event(NOW-320,model="gpt-reserve"),
                       event(NOW-125,cached=1000)]
        before = {p.name:p.read_bytes() for p in self.state.iterdir()}
        data = self.report()
        self.assertEqual((data["period"],data["now"],data["partial"]),("today",NOW,False))
        rows = {(r["account"],r["name"]):r for r in data["rows"]}
        self.assertEqual({k:r["tokens"] for k,r in rows.items()},
                         {(A,"openai/demo"):200,(B,"openai/demo"):100,(None,"openai/demo"):200,
                          (A,"gpt-reserve"):100})
        self.assertEqual(rows[A,"openai/demo"]["label"],"ax***@example.invalid")
        self.assertEqual(rows[B,"openai/demo"]["label"],"Codex · bbbb")
        self.assertIsNone(rows[None,"openai/demo"]["label"])
        for row in rows.values():
            self.assertEqual(row["tool"],"codex")
            self.assertEqual(len(row["hours"]),24)
            self.assertEqual(row["hours"][14],row["tokens"])
            self.assertEqual(sum(row["hours"]),row["tokens"])
        self.assertEqual(self.report(),data)
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.state.iterdir()})
        self.assertNotIn("fixture-session",json.dumps(data))

    def test_antigravity_source_binding_half_open_dedup_and_thoughts(self):
        def seed(db):
            for at in (NOW-150, NOW-40):
                self.agy.sample(db,self.home,at,G)
        self.fixture(seed)
        entries = {k:[at,"gemini-demo",100,20,60,7] for k,at in (
            ("start",NOW-150),("inside",NOW-80),("end",NOW-40),("no-source",NOW-70))}
        self.ledger(entries,["start","inside","end"])
        self.ledger({"inside":entries["inside"]},[],root=self.home/".tokei")
        data=self.report()
        self.assertFalse(data["partial"])
        rows={r["account"]:r for r in data["rows"]}
        self.assertEqual(set(rows),{G,None})
        self.assertEqual(rows[G]["label"],"ag***@example.invalid")
        self.assertIsNone(rows[None]["label"])
        for r in rows.values():
            self.assertEqual((r["tool"],r["name"],r["tokens"]),("gemini","gemini-demo",254))
            self.assertEqual(r["hours"][14],254)
        self.assertNotIn(str(self.home),json.dumps(data))

    def test_manual_links_are_half_open_and_do_not_override_pending_or_routed_events(self):
        self.fixture(lambda db:self.local.set_value(db,"reserved:"+B,1))
        links=[{"id":A,"start":NOW-400,"end":NOW-300},{"id":B,"start":NOW-300,"end":NOW-250}]
        (self.state/"account-links.json").write_text(json.dumps(links),encoding="utf-8")
        self.events=[event(NOW-400),event(NOW-399,route="group/test"),event(NOW-300),event(NOW-275)]
        self.assertEqual({r["account"]:r["tokens"] for r in self.report()["rows"]},{A:100,None:300})

    def test_calendar_edges_for_daily_weekly_and_monthly_views(self):
        self.events=[event(t) for t in [stamp(1)-1,stamp(1),stamp(4)-1,stamp(4),stamp(11)-1,
                     stamp(11),stamp(12),stamp(13)-1,stamp(13),NOW,NOW+1]]
        for period,count in (("today",2),("yesterday",2),("week",5),("last_week",2),("month",9)):
            with self.subTest(period=period):
                data=self.report(period)
                self.assertFalse(data["partial"])
                row,=data["rows"]
                self.assertEqual(row["tokens"],count*100)
                self.assertIsNone(row["account"])
                if period in ("today","yesterday"):
                    self.assertEqual(sum(row["hours"]),count*100)
                    self.assertEqual(row["hours"][0],100)
                    self.assertEqual(row["hours"][14 if period=="today" else 23],100)
                else:
                    self.assertIsNone(row["hours"])
        self.assertFalse((self.state/self.local.NAME).exists())
        with self.assertRaises(ValueError):
            self.report("all")

    def test_all_periods_share_one_scan_snapshot_and_owner_decision_per_tool(self):
        def seed(db):
            self.local.set_value(db, "reserved:" + B, 1)
            for at in (NOW - 150, NOW - 40):
                self.agy.sample(db, self.home, at, G)
        self.fixture(seed)
        links = [{"id": A, "start": stamp(11), "end": stamp(12)},
                 {"id": B, "start": stamp(12), "end": stamp(13)}]
        (self.state / "account-links.json").write_text(json.dumps(links), encoding="utf-8")
        oldest = NOW - 35 * 86400
        self.events = [event(t) for t in (oldest - 1, oldest, stamp(1)-1, stamp(1), stamp(4),
                                           stamp(11)-1, stamp(11), stamp(12), stamp(13), NOW, NOW+1)]
        self.events += [event(stamp(11)+1, route="group/test"), event(NOW-1, model="private@example.invalid")]
        entries = {key: [at, "gemini-demo", 100, 20, 60, 7]
                   for key, at in (("start", NOW-150), ("unbound", NOW-40), ("last", stamp(4)))}
        self.ledger(entries, entries)
        before = {p:p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        once = [self.enterContext(patch.object(module, name, wraps=getattr(module, name)))
                for module, name in ((self.local, "ledger"), (self.local, "capture_native"),
                    (self.usage, "read_links"), (self.usage, "_prepare_codex"), (self.usage, "collect_codex"),
                    (self.core, "_read_scan_shards"), (self.timeline, "index"), (self.timeline, "retain"),
                    (self.ag, "observe_tokens"), (self.ag, "_ledgers"), (self.ag, "_usage"))]
        reports = self.periods()
        for call in once:
            call.assert_called_once()
        once[3].assert_called_once_with(self.core, oldest, NOW)
        self.assertEqual(set(reports), {"today", "yesterday", "week", "last_week", "month", "year"})
        for period, expected in (("today", 554), ("yesterday", 100), ("week", 854),
                                 ("last_week", 327), ("month", 1281), ("year", 1481)):
            with self.subTest(period=period):
                report = reports[period]
                self.assertEqual(report, self.report(period))
                self.assertEqual(report["partial"], period == "year")
                self.assertEqual(sum(row["tokens"] for row in report["rows"]), expected)
                for row in report["rows"]:
                    self.assertEqual(set(row), {"tool", "name", "account", "label", "tokens", "hours"})
                    self.assertNotEqual(row["account"], B)
                    if period in ("today", "yesterday"):
                        self.assertEqual(len(row["hours"]), 24)
                        self.assertEqual(sum(row["hours"]), row["tokens"])
                    else:
                        self.assertIsNone(row["hours"])
        bound = {r["account"]: r["tokens"] for r in reports["year"]["rows"] if r["account"]}
        self.assertEqual(bound, {A: 100, G: 127})
        for private in ("fixture-session", "private@example.invalid", "group/test", "unbound"):
            self.assertNotIn(private, json.dumps(reports))
        self.assertEqual(before, {p:p.read_bytes() for p in self.home.rglob("*") if p.is_file()})

    def test_batch_at_new_year_includes_yesterday_and_last_week_but_not_in_year(self):
        jan = int(datetime(2026, 1, 1).timestamp())
        monday = int(datetime(2025, 12, 29).timestamp())
        self.events = [event(t) for t in (monday-1, monday, jan-1, jan, jan+1)]
        reports = self.periods(jan)
        for period, expected in (("today", 100), ("yesterday", 100), ("week", 300),
                                 ("last_week", 100), ("month", 100), ("year", 100)):
            self.assertEqual(reports[period], self.report(period, jan))
            self.assertFalse(reports[period]["partial"])
            self.assertEqual(reports[period]["rows"][0]["tokens"], expected)

    def test_year_scans_at_most_35_days_and_marks_truncation(self):
        oldest = NOW-35*86400
        self.events=[event(t) for t in (oldest-1,oldest,NOW-1,NOW)]
        with patch.object(self.usage,"_prepare_codex",wraps=self.usage._prepare_codex) as prepare:
            report=self.report("year")
        prepare.assert_called_once_with(self.core,oldest,NOW)
        self.assertTrue(report["partial"])
        self.assertEqual(report["rows"][0]["tokens"],300)
        jan=int(datetime(2026,1,2,18).timestamp())
        self.events=[event(jan-2*86400),event(jan)]
        self.assertEqual(self.report("year",jan)["rows"][0]["tokens"],100)

    def test_previous_accounting_zone_controls_both_calendar_day_and_hour(self):
        stamp_before=stamp(13)-1800
        self.events=[event(stamp_before),event(stamp(13)+60)]
        shifted=datetime.fromtimestamp(stamp_before)+timedelta(hours=2)
        offset=int((shifted-datetime.fromtimestamp(stamp_before,timezone.utc).replace(tzinfo=None)).total_seconds())
        calendar={"past":[[stamp_before,"synthetic",offset]]}
        (self.state/"ledger.json").write_text(json.dumps({"v":1,"_usage_calendar":calendar}),encoding="utf-8")
        self.core._LEDGER_VERSION=1
        self.core._valid_usage_calendar=lambda c: c==calendar
        self.core._usage_zone=lambda zone,sec: timezone(timedelta(seconds=sec))
        self.core._load_ledger=lambda: self.fail("must not access unrelated sync paths")
        row,=self.report()["rows"]
        self.assertEqual(row["hours"][:2],[100,100])
        self.assertEqual(self.report("yesterday")["rows"],[])
        reports = self.periods()
        self.assertEqual(reports["today"]["rows"], [row])
        self.assertEqual(reports["yesterday"]["rows"], [])

    def test_missing_identity_and_malformed_provider_are_isolated(self):
        self.events=[event(NOW)]
        (self.state/self.ag.LEDGER).write_text("{broken",encoding="utf-8")
        report=self.report()
        self.assertTrue(report["partial"])
        row,=report["rows"]
        self.assertEqual((row["account"],row["label"],row["tokens"]),(None,None,100))

    def test_oversized_event_file_keeps_other_sources_and_reports_why(self):
        self.events=[event(NOW)]
        self.ledger({"small":[NOW-10,"demo",20,10,0,0]},[],root=self.home/".tokei")
        (self.state/self.ag.LEDGER).write_text("x"*1025,encoding="utf-8")
        with patch.object(self.ag,"_TOKEN_LEDGER_LIMIT",1024):
            data=self.report()
            reports=self.periods()
        self.assertTrue(data["partial"])
        self.assertEqual(data["partialReason"],"antigravity_ledger_too_large")
        self.assertEqual({r["tool"]:r["tokens"] for r in data["rows"]},{"codex":100,"gemini":30})
        self.assertEqual(data, reports["today"])
        for report in reports.values():
            self.assertTrue(report["partial"])
            self.assertEqual(report["partialReason"], data["partialReason"])


if __name__ == "__main__":
    unittest.main()
