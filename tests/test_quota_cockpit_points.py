"""Offline fixtures for the v1.6.9 Codex and Antigravity history tables."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

NOW = 1_800_000_000
DAY = 86400
UID, OTHER = "synthetic", "other"
COD, AG = "ab" * 8, "cd" * 8
CODEX = """CREATE TABLE quota_samples(
    account_id TEXT NOT NULL,identity TEXT NOT NULL,minute INTEGER NOT NULL,
    observed_at INTEGER NOT NULL,short_remaining INTEGER,weekly_remaining INTEGER,
    PRIMARY KEY(account_id,identity,minute))"""
AGY = """CREATE TABLE quota_observations(
    platform TEXT NOT NULL,account_id TEXT NOT NULL,account_created_at INTEGER NOT NULL,
    metric TEXT NOT NULL,label TEXT NOT NULL,observed_at INTEGER NOT NULL,remaining INTEGER NOT NULL,
    reset_at INTEGER,PRIMARY KEY(platform,account_id,account_created_at,metric,observed_at))
    WITHOUT ROWID"""


class CockpitPointsTests(unittest.TestCase):
    def setUp(self):
        windows = Path(__file__).resolve().parents[1] / "windows"
        self.enterContext(patch.object(sys, "path", [str(windows), *sys.path]))
        import quota_cockpit_points as points
        import quota_local
        self.mod = points
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        for sql in quota_local._SCHEMA:
            self.db.execute(sql)
        self.db.executemany("""INSERT INTO local_accounts(id,platform,label,plan,created,imported)
            VALUES(?,?,'test','Free',?,1)""", [(COD, "codex", NOW-2400), (AG, "antigravity", NOW-3600)])
        self.db.commit()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / ".cockpit_tools"
        self.root.mkdir()
        self.codex = self.root / "codex-quota-history-v1.sqlite"
        self.agy = self.root / "platform-quota-history-v1.sqlite"

    def source(self, path, schema, *, wal=False):
        db = self.enterContext(closing(sqlite3.connect(path)))
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute(schema)
        return db

    def codex_rows(self, rows):
        with self.source(self.codex, CODEX) as db:
            db.executemany("INSERT INTO quota_samples VALUES(?,?,?,?,?,?)",
                           [(uid, identity, stamp//60000, stamp, short, long)
                            for uid, identity, stamp, short, long in rows])

    def replay(self, platform="codex", ids=None, **options):
        if ids is None:
            ids = {UID: COD if platform == "codex" else AG}
        return self.mod.backfill(self.db, self.home, options.pop("root", self.root), platform,
                                 ids, options.pop("since", NOW-35*DAY), NOW, **options)

    def readings(self):
        return self.db.execute("""SELECT pool,observed,remaining,deadline,source
            FROM local_readings ORDER BY observed,pool""").fetchall()

    def test_codex_latest_identity_unchanged_existing_and_original_timestamps(self):
        self.codex_rows([
            (UID, "new", (NOW-2401)*1000, 30, 40),  # before local registration
            (UID, "old", (NOW-600)*1000, 31, 41),
            (UID, "new", (NOW-220)*1000, -1, 101),
            (UID, "new", (NOW-100)*1000+257, 92, 83),
            (UID, "new", NOW*1000+999, 72, 73),
            (UID, "future", (NOW+1)*1000, 32, 42),
            (OTHER, "new", NOW*1000, 33, 43)])
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (COD, "short", NOW-100, 90, NOW+120, "codex-cli"),
            (COD, "weekly", NOW-100, 83, None, "imported")])
        before = self.readings()
        self.assertEqual(self.replay(), dict(added=2, conflicts=1, existing=1))
        self.assertEqual(self.readings(), before + [
            ("short", NOW, 72, None, "imported"), ("weekly", NOW, 73, None, "imported")])
        self.assertEqual(self.replay(), dict(added=0, conflicts=1, existing=3))
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.readings(), [])

    def test_codex_30d_needs_explicit_official_cycle_not_plan_or_import(self):
        self.codex_rows([(UID, "key", (NOW-offset)*1000, None, 60) for offset in (1800, 600, 60)])
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (COD, "30d", NOW-1980, 99, NOW+10*DAY, "imported"),
            (COD, "30d", NOW-720, 82, NOW+30*DAY-900, "codex-log")])
        self.assertEqual(self.replay()["added"], 3)
        self.assertEqual([(key, at) for key, at, _, _, src in self.readings() if src == "imported"
                          and at != NOW-1980],
                         [("weekly", NOW-1800), ("30d", NOW-600), ("30d", NOW-60)])
        self.assertEqual(self.replay()["added"], 0)

    def test_codex_conflicting_cycles_or_tied_identities_are_not_merged(self):
        self.codex_rows([(UID, "first", NOW*1000, None, 91), (UID, "second", NOW*1000, None, 70)])
        details = {}
        self.assertEqual(self.replay(details=details), dict(added=0, existing=0, conflicts=1))
        self.assertEqual(details, {COD: dict(readings=0, existing=0, conflicts=1,
                                            first=None, last=None, pools={})})
        with closing(sqlite3.connect(self.codex)) as src, src:
            src.execute("DELETE FROM quota_samples WHERE identity='second'")
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (COD, "30d", NOW-100, 95, NOW+20*DAY, "codex-cli"),
            (COD, "weekly", NOW-70, 92, NOW+4*DAY, "codex-log")])
        self.assertEqual(self.replay(details=details), dict(added=0, existing=0, conflicts=1))
        self.assertEqual(details[COD]["conflicts"], 1)

    def test_codex_exact_30d_without_reset_is_not_replayed_as_weekly(self):
        self.codex_rows([(UID, "current", (NOW-offset)*1000+123, None, 82)
                         for offset in (600, 420, 240, 120, 0)])
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (COD, "30d", NOW-600, 82, None, "codex-cli"),
            (COD, "30d", NOW-420, 80, None, "codex-log"),
            (COD, "30d", NOW-240, 82, None, "imported"),
            (COD, "30d", NOW, 82, NOW+30*DAY+10, "codex-cli")])
        before = self.readings()
        details = {}
        result = self.replay(details=details)
        self.assertEqual(result, dict(added=1, existing=3, conflicts=1))
        self.assertEqual(details[COD], dict(readings=1, existing=3, conflicts=1,
                                           first=NOW-120, last=NOW-120, pools={"weekly": 1}))
        # None of these deadlines can label the adjacent second as monthly.
        self.assertEqual(self.readings(), before[:-1] + [("weekly", NOW-120, 82, None, "imported")] + before[-1:])
        self.assertEqual(self.replay(details=details), dict(added=0, existing=4, conflicts=1))
        self.assertEqual(details[COD], dict(readings=0, existing=4, conflicts=1, first=None, last=None, pools={}))

    def test_codex_account_details_use_only_added_timestamps_and_resolved_pools(self):
        second = "f0" * 8
        self.db.execute("""INSERT INTO local_accounts(id,platform,label,plan,created,imported)
            VALUES(?,'codex','test','Free',?,1)""", (second, NOW-2000))
        self.codex_rows([
            (UID, "current", (NOW-1500)*1000, 90, None),
            (UID, "current", (NOW-1200)*1000, 85, 80),
            (UID, "current", (NOW-300)*1000, 60, 50),
            (UID, "current", NOW*1000, 10, None),
            (OTHER, "current", (NOW-300)*1000, 60, 50)])
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (COD, "short", NOW-1500, 90, None, "imported"),
            (COD, "short", NOW-1200, 85, None, "codex-cli"),
            (COD, "30d", NOW-500, 70, NOW+30*DAY-900, "codex-log"),
            (COD, "short", NOW, 11, None, "codex-cli")])
        details = {AG: {"previous": 1}}
        result = self.replay(ids={UID: COD, OTHER: second}, details=details)
        self.assertEqual(result, dict(added=5, existing=2, conflicts=1))
        self.assertEqual(details, {
            AG: {"previous": 1},
            COD: dict(readings=3, existing=2, conflicts=1, first=NOW-1200, last=NOW-300,
                      pools={"weekly": 1, "short": 1, "30d": 1}),
            second: dict(readings=2, existing=0, conflicts=0, first=NOW-300, last=NOW-300,
                         pools={"weekly": 1, "short": 1})})
        self.assertNotIn(UID, repr(details))
        self.assertNotIn(OTHER, repr(details))

    def test_antigravity_exact_creation_and_pools_with_bounded_resets(self):
        born = NOW-5000
        with self.source(self.agy, AGY) as src:
            def add(metric, offset, pct, duration, *, platform="antigravity", uid=UID, created=born):
                stamp = (NOW-offset)*1000
                reset = None if duration is None else stamp+duration*1000
                src.execute("INSERT INTO quota_observations VALUES(?,?,?,?,?,?,?,?)",
                            (platform, uid, created, metric, "ignored", stamp, pct, reset))
            add("gemini-weekly", 3601, 10, DAY)
            add("gemini-weekly", 3600, 90, 7*DAY)
            add("gemini-5h", 700, 86.125, 18000)
            add("gemini-argon-wtu-weekly", 600, 84, DAY)
            add("3p-5h", 500, 0, None)
            add("3p-weekly", 400, 100, 3*DAY)
            add("gemini-weekly", 310, 50, DAY, created=born+1)
            add("gemini-weekly", 300, 10, DAY, uid=OTHER)
            add("gemini-weekly", 300, 13, DAY, platform="cursor")
            add("total", 300, 10, DAY)
            add("3p-5h", 300, 11, DAY)
            add("gemini-weekly", 300, 12, -100)
            add("gemini-weekly", 100, 101, DAY)
            add("gemini-weekly", -1, 20, DAY)
        self.assertEqual(self.replay("antigravity", created={UID: born}), dict(added=5, conflicts=0, existing=0))
        self.assertEqual(self.readings(), [
            ("gemini-weekly", NOW-3600, 90, NOW-3600+7*DAY, "imported"),
            ("gemini-5h", NOW-700, 86.125, NOW-700+18000, "imported"),
            ("gemini-argon-weekly", NOW-600, 84, NOW-600+DAY, "imported"),
            ("3p-5h", NOW-500, 0, None, "imported"),
            ("3p-weekly", NOW-400, 100, NOW-400+3*DAY, "imported")])
        self.assertEqual(self.replay("antigravity", created={UID: born}, since=NOW-450),
                         dict(added=0, conflicts=0, existing=1))

    def test_millisecond_deduplication_and_conflicting_aliases(self):
        with self.source(self.agy, AGY) as src:
            for metric, raw, pct in [
                ("gemini-5h", NOW*1000+123, 71), ("gemini-5h", NOW*1000+789, 69),
                ("gemini-argon-weekly", NOW*1000, 80), ("gemini-argon-wtu-weekly", NOW*1000, 81)]:
                src.execute("INSERT INTO quota_observations VALUES('antigravity',?,?,?,'',?,?,NULL)",
                            (UID, NOW-3600, metric, raw, pct))
        details = {}
        self.assertEqual(self.replay("antigravity", details=details), dict(added=1, conflicts=1, existing=0))
        self.assertEqual(details[AG], dict(readings=1, conflicts=1, existing=0, first=NOW,
                                          last=NOW, pools={"gemini-5h": 1}))
        self.assertEqual(self.readings(), [("gemini-5h", NOW, 69, None, "imported")])

    def test_antigravity_daily_blocks_keep_boundaries_and_separate_accounts(self):
        second = "09" * 8
        born = NOW-3*DAY
        self.db.execute("UPDATE local_accounts SET created=? WHERE id=?", (born, AG))
        self.db.execute("""INSERT INTO local_accounts(id,platform,label,plan,created,imported)
            VALUES(?,'antigravity','test','Free',?,1)""", (second, born))
        with self.source(self.agy, AGY) as src:
            src.executemany("INSERT INTO quota_observations VALUES('antigravity',?,?,?,'',?,?,NULL)", [
                (UID, born, "gemini-weekly", born*1000, 90),
                (UID, born, "gemini-weekly", (born+DAY)*1000-1, 89),
                (UID, born, "gemini-weekly", (born+DAY)*1000, 80),
                (UID, born, "3p-5h", (NOW-DAY)*1000, 70),
                (UID, born, "3p-5h", NOW*1000, 50),
                (OTHER, born, "gemini-weekly", (born+DAY)*1000, 53)])
        self.db.executemany("INSERT INTO local_readings VALUES(?,?,?,?,?,?)", [
            (AG, "gemini-weekly", born, 90, None, "agy-cli"),
            (AG, "3p-5h", NOW, 51, None, "agy-cli")])
        details = {}
        ids = {UID: AG, OTHER: second}
        result = self.replay("antigravity", ids=ids, details=details)
        self.assertEqual(result, dict(added=4, existing=1, conflicts=1))
        self.assertEqual(details, {
            AG: dict(readings=3, existing=1, conflicts=1, first=born+DAY-1, last=NOW-DAY,
                     pools={"gemini-weekly": 2, "3p-5h": 1}),
            second: dict(readings=1, existing=0, conflicts=0, first=born+DAY, last=born+DAY,
                         pools={"gemini-weekly": 1})})
        self.assertEqual(self.replay("antigravity", ids=ids, details=details),
                         dict(added=0, existing=5, conflicts=1))
        self.assertTrue(all(not row["pools"] and row["first"] is row["last"] is None for row in details.values()))

    def test_late_block_failure_rolls_back_rows_and_never_publishes_details(self):
        born = NOW-2*DAY
        self.db.execute("UPDATE local_accounts SET created=? WHERE id=?", (born, AG))
        with self.source(self.agy, AGY) as src:
            src.executemany("INSERT INTO quota_observations VALUES('antigravity',?,?,?,'',?,?,NULL)",
                            [(UID, born, "gemini-weekly", stamp*1000, 50) for stamp in (born, NOW)])
        details = {AG: {"previous": 1}}
        with patch.object(self.mod, "_MAX_HISTORY", 1):
            with self.assertRaisesRegex(self.mod.CockpitPointsError, "^limit$"):
                self.replay("antigravity", details=details)
        self.assertEqual(details, {AG: {"previous": 1}})
        self.assertEqual(self.readings(), [])
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT created FROM local_accounts WHERE id=?", (AG,)).fetchone(),
                         (born,))

    def test_invalid_or_ambiguous_mapping_and_newer_source_registration(self):
        self.codex_rows([(UID, "one", (NOW-620)*1000, 90, 80), (UID, "one", NOW*1000, 80, 70)])
        for ids in ({UID: AG}, {UID: "0"*16}, {UID: COD, OTHER: COD}, {UID: "bad"}):
            details = {}
            self.assertEqual(self.replay(ids=ids, details=details)["added"], 0)
            self.assertEqual(details, {})
        self.assertEqual(self.replay(created={})["added"], 0)
        self.assertEqual(self.replay(created={UID: NOW-600})["added"], 2)
        self.assertEqual({row[1] for row in self.readings()}, {NOW})

    def test_read_only_wal_includes_committed_rows_without_creating_sidecars(self):
        src = self.source(self.codex, CODEX, wal=True)
        with src:
            src.execute("INSERT INTO quota_samples VALUES(?,?,0,?,95,NULL)", (UID, "new", NOW*1000))
        src.execute("INSERT INTO quota_samples VALUES(?,?,1,?,94,NULL)", (UID, "new", (NOW-60)*1000))
        self.assertEqual(self.replay()["added"], 1)
        src.rollback()
        src.close()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        self.assertEqual(self.replay()["existing"], 1)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_legacy_root_and_no_access_to_unrelated_columns_or_tables(self):
        self.root = self.home / ".antigravity_cockpit"
        self.root.mkdir()
        self.agy = self.root / self.agy.name
        with self.source(self.agy, AGY) as src:
            src.execute("CREATE TABLE unrelated(secret TEXT)")
            src.execute("INSERT INTO quota_observations VALUES('antigravity',?,?,?,'private',?,100,NULL)",
                        (UID, NOW-3600, "3p-weekly", NOW*1000))
        original = sqlite3.connect
        reads = set()

        def connect(*args, **kwargs):
            self.assertIn("mode=ro", args[0])
            conn = original(*args, **kwargs)

            def authorize(action, table, column, *rest):
                if action == sqlite3.SQLITE_READ:
                    reads.add((table, column))
                return sqlite3.SQLITE_OK
            conn.set_authorizer(authorize)
            return conn
        with patch.object(sqlite3, "connect", connect):
            self.assertEqual(self.replay("antigravity")["added"], 1)
        self.assertIn(("quota_observations", "remaining"), reads)
        self.assertNotIn(("quota_observations", "label"), reads)
        self.assertNotIn("unrelated", {table for table, _ in reads})

    def test_absence_busy_schema_and_unsafe_paths(self):
        self.assertEqual(self.replay(), dict(added=0, conflicts=0, existing=0))
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
            self.replay(root=self.home / "elsewhere")
        src = self.source(self.codex, CODEX)
        src.execute("BEGIN EXCLUSIVE")
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^busy$"):
            self.replay()
        src.rollback()
        with src:
            src.execute("ALTER TABLE quota_samples RENAME TO other")
            src.execute("CREATE VIEW quota_samples AS SELECT * FROM other")
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^invalid$"):
            self.replay()
        src.close()
        Path(str(self.codex) + "-wal").touch()
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^busy$"):
            self.replay()
        self.agy.write_bytes(b"synthetic invalid database")
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^invalid$"):
            self.replay("antigravity")
        self.assertEqual(self.readings(), [])

    def test_source_row_cap_precedes_writes_and_preserves_transaction(self):
        self.codex_rows([(UID, "one", (NOW-620)*1000, 90, 80), (UID, "one", NOW*1000, 80, 70)])
        self.db.execute("INSERT INTO local_settings VALUES('preview',1)")
        with patch.object(self.mod, "_MAX_ROWS", 1):
            with self.assertRaisesRegex(self.mod.CockpitPointsError, "^limit$"):
                self.replay()
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.readings(), [])
        self.assertEqual(self.db.execute("SELECT * FROM local_settings").fetchall(), [("preview", 1)])

    def test_only_known_antigravity_scan_cache_locations(self):
        base = ("antigravity_token_usage",)
        uuid = "00000000-aaaa-bbbb-cccc-111111111111"
        name = "scan-cache-v6-0123456789abcdef.sqlite"
        for parts in (base, (*base, "cli_cache"), (*base, "instance_cache", uuid)):
            path = self.root.joinpath(*parts, name)
            self.assertIsNone(self.mod._cache_uri(self.home, self.root, parts, name))
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as src:
                src.execute("CREATE TABLE observations(x)")
            self.assertEqual(self.mod._cache_uri(self.home, self.root, parts, name), path.as_uri() + "?mode=ro")
        for parts in ((), ("other",), (*base, ".."), (*base, "instance_cache"),
                      (*base, "instance_cache", "../escape"), (*base, "instance_cache", uuid, "elsewhere")):
            with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
                self.mod._cache_uri(self.home, self.root, parts, name)
        for invalid in ("../" + name, "scan-cache-v6-0123456789ABCDEF.sqlite", name + "-wal",
                        "scan-cache-v6-0123456789abcd.sqlite", "quota.sqlite"):
            with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
                self.mod._cache_uri(self.home, self.root, base, invalid)
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
            self.mod._uri(self.home, self.root, "../" + name)

    def test_refuses_linked_source_and_sidecar_before_connecting(self):
        self.codex_rows([(UID, "A", NOW*1000, 80, 65)])
        linked = self.home / "other.sqlite"
        linked.hardlink_to(self.codex)
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
            self.replay()
        self.agy.write_bytes(b"not accessed")
        Path(str(self.agy) + "-wal").hardlink_to(linked)
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^unsafe$"):
            self.replay("antigravity")
        self.assertEqual(self.readings(), [])


if __name__ == "__main__":
    unittest.main()
