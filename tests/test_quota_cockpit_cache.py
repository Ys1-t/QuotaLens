"""Synthetic Cockpit scan-cache-v6 fixtures. Never inspect a real home."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


NOW = 1_800_000_000
SINCE = NOW - 600
ENV = "QUOTALENS_AG_CACHE_HASHES"
DEFAULT = "a1" * 8
INSTANCE = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
OTHER = "b2" * 8
SCHEMA = """CREATE TABLE conversation (
    id TEXT PRIMARY KEY,payload BLOB NOT NULL,checkpoint_kind INTEGER,checkpoint BLOB)"""
POOL = ["Gemini 4 Argon (High)", "MODEL_PLACEHOLDER_M418", "gemini-flash-worker-agy", "provider"]


def turn(key=1, *, at=NOW*1000, fresh=1024, cached=512, write=0):
    return [at, 1, 2, 3, 4, 2**64-1, key, fresh, 75, 25, cached, write]


def payload(*rows, strings=POOL, src="sqlite_db", **fields):
    return json.dumps({"strings": strings, "entry": {"src": src, "t": rows, "g": [], **fields}}).encode()


class CockpitCacheTests(unittest.TestCase):
    def setUp(self):
        windows = Path(__file__).resolve().parents[1] / "windows"
        self.enterContext(patch.object(sys, "path", [str(windows), *sys.path]))
        import quota_cockpit_cache as cache
        self.mod = cache
        self.enterContext(patch.dict(os.environ, {ENV: json.dumps({"default": DEFAULT})}))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Synthetic Home"
        self.root = self.home / ".cockpit_tools"
        self.base = self.root / "antigravity_token_usage"
        self.base.mkdir(parents=True)
        self.default = self.base / f"scan-cache-v6-{DEFAULT}.sqlite"
        self.other = self.base / "instance_cache" / INSTANCE / f"scan-cache-v6-{OTHER}.sqlite"
        self.prices = ({
            "google/gemini-4-argon": {"in": 4, "out": 20, "cache_read": .2},
            "google/gemini-4-hydrogen": {"in": 1.5, "out": 7.5, "cache_read": .075},
            "anthropic/claude-opus-4.6": {"in": 5, "out": 25, "cache_read": .5},
        }, self.mod.ag.MODEL_ALIASES)
        self.pricing = self.enterContext(patch.object(self.mod.ag, "_prices", return_value=self.prices))

    def create(self, *entries, path=None):
        path = path or self.default
        path.parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(SCHEMA)
            db.execute("CREATE TABLE auxiliary(id INTEGER PRIMARY KEY,data BLOB NOT NULL)")
            db.execute("INSERT INTO auxiliary VALUES(1,?)", (b"never-read-auxiliary",))
            db.executemany("INSERT INTO conversation VALUES(?,?,2,?)",
                           [(f"secret-conversation-{i}", entry, b"never-read-checkpoint")
                            for i, entry in enumerate(entries)])

    def read(self, since=SINCE, now=NOW):
        return self.mod.read_events(self.home, self.root, since, now)

    def test_exact_turn_one_based_indices_and_no_double_count(self):
        self.create(payload(turn(at=NOW*1000+999), g=[[9]*14], steps=40))
        source = self.mod.ag._path_key(str(self.home / ".gemini/antigravity"))
        expected = [NOW, "gemini-flash-worker-agy", 1536, 75, 512, 25]
        self.assertEqual(self.read(), [("cockpit:ffffffffffffffff0000000000000001", expected, source)])
        self.pricing.assert_called_once_with([], [])
        event = self.mod.ag._read_event(expected, SINCE, NOW, self.prices)
        self.assertEqual(event[:5], (NOW, "gemini-flash-worker-agy", 1536, 512, 100))
        self.assertAlmostEqual(event[5], (1024*1.5 + 512*.075 + 100*7.5) / 1_000_000)

    def test_only_known_default_and_instance_not_cli_or_unmapped_paths(self):
        self.create(payload(turn(1), turn(2)))
        self.create(payload(turn(2), turn(3, at=SINCE*1000)), path=self.other)
        self.create(payload(turn(4)), path=self.base / f"scan-cache-v6-{OTHER}.sqlite")
        self.create(payload(turn(5)), path=self.base / "cli_cache" / self.default.name)
        self.assertEqual(len(self.read()), 2)
        os.environ[ENV] = json.dumps({"default": DEFAULT, INSTANCE: OTHER})
        actual = self.read()
        # The same hash in two separate installations lacks a reliable source.
        self.assertEqual([key[-1] for key, _, _ in actual], ["3", "1"])
        self.assertEqual(actual[0][2], self.mod.ag._path_key(str(
            self.home / "AppData/Local/CockpitTools-Antigravity" / INSTANCE / ".gemini/antigravity")))

    def test_fork_duplicates_collapse_and_conflicts_never_resurface(self):
        self.create(payload(turn(1), turn(2), turn(3), turn(4)),
                    payload(turn(1), turn(2, fresh=1025), turn(3, at=NOW*1000+1), turn(4, write=2)),
                    payload(turn(2), turn(3), turn(4)))
        actual = self.read()
        self.assertEqual([key[-1] for key, _, _ in actual], ["1"])

    def test_skips_invalid_or_inexact_usage_and_missing_or_future_timestamps(self):
        bad = [turn(1, at=-(2**63)), turn(2, at=NOW), turn(3, at=NOW*1000+1000),
               turn(4, write=5), turn(5, cached=True), turn(6, fresh=-1), turn(7, fresh=100_000_000),
               turn(8, at=SINCE*1000-1), turn(9)[:-1], [0]*14, "not-a-row"]
        for n, (pos, value) in enumerate([(2, 5), (3, -1), (1, True), (5, 2**64), (6, -1),
                                           (7, "25"), (8, 2.5), (9, False), (10, 100_000_001)]):
            row = turn(20+n)
            row[pos] = value
            bad.append(row)
        zero, anonymous = turn(40), turn(0)
        zero[7:] = [0]*5
        anonymous[5] = 0
        self.create(payload(*bad, zero, anonymous, g=[[NOW*1000] + [1]*13]),
                    payload(turn(41), src="summary_only"), payload(turn(42), src="cli"),
                    json.dumps({"strings": POOL, "entry": {"g": [turn(43)]}}).encode())
        self.assertEqual(self.read(), [])

    def test_safe_model_fallback_and_no_display_text_or_paths(self):
        enum_only = turn(2)
        enum_only[1:5] = [0, 1, 0, 0]
        self.create(payload(turn(1), strings=["Claude Opus 4.6 (Thinking)", "123", "placeholder", "ignore"]),
                    payload(enum_only, strings=["MODEL_PLACEHOLDER_M417"]),
                    payload(turn(3), strings=["unknown", "x", "Gemini 4 Helium (High)", "ignore"]),
                    payload(turn(4), strings=["gemini-private-session", "x", "C:/private/info", "ignore"]),
                    payload(turn(5), strings=["user@example.invalid", "x", "google/gemini-4-argon-trial", "ignore"]))
        self.assertEqual([row[1] for _, row, _ in self.read()],
                         ["claude-opus-4.6", "gemini-4-argon", "gemini-4-helium-high", "gemini-4-argon"])

    def test_mapping_is_mandatory_unique_and_limited_to_known_names(self):
        self.create(payload(turn()))
        with patch.object(self.mod, "_cache_uri") as uri:
            os.environ.pop(ENV)
            self.assertEqual(self.read(), [])
            os.environ[ENV] = "{}"
            self.assertEqual(self.read(), [])
            for raw in ("[1]", "bad", '{"default":"x","default":"y"}',
                        json.dumps({"../instance": DEFAULT}), json.dumps({"cli": DEFAULT}),
                        json.dumps({"default": DEFAULT.upper()}), json.dumps({"default": DEFAULT + ".db"}),
                        json.dumps({"default": DEFAULT, INSTANCE: DEFAULT})):
                os.environ[ENV] = raw
                with self.assertRaisesRegex(self.mod.CockpitPointsError, "^invalid$"):
                    self.read()
            uri.assert_not_called()
        os.environ[ENV] = json.dumps({INSTANCE: OTHER})
        self.assertEqual(self.read(), [])

    def test_sql_projection_restricts_reads_to_payload(self):
        self.create(payload(turn(), ignored="private"))
        original = sqlite3.connect
        reads = set()

        def connect(database, **kwargs):
            self.assertIn("?mode=ro", database)
            db = original(database, **kwargs)

            def authorize(action, table, column, *_):
                if action == sqlite3.SQLITE_READ:
                    reads.add((table, column))
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db

        before = self.default.read_bytes()
        with patch.object(sqlite3, "connect", connect):
            events = self.read()
        self.assertEqual(len(events), 1)
        self.assertNotIn("private", repr(events))
        self.assertEqual({column for table, column in reads if table == "conversation"}, {"payload"})
        self.assertFalse(any(table == "auxiliary" for table, _ in reads))
        self.assertEqual(before, self.default.read_bytes())
        self.assertEqual(list(self.base.iterdir()), [self.default])

    def test_valid_payload_above_64kb_and_bounds_do_not_return_a_partial_scan(self):
        big = payload(turn(), g=[[1]*14]*2100)
        self.assertGreater(len(big), 65536)
        self.create(payload(turn(2)), big)
        self.assertEqual(len(self.read()), 2)
        for name in ("_MAX_EVENTS", "_MAX_TURNS", "_MAX_BYTES", "_MAX_ROWS", "_MAX_PAYLOAD"):
            with self.subTest(name=name), patch.object(self.mod, name, 1):
                with self.assertRaisesRegex(self.mod.CockpitPointsError, "^limit$"):
                    self.read()

    def test_locked_and_bad_input_errors_do_not_echo_payloads(self):
        self.create(payload(turn(1)), b'{"strings":["secret"],"entry":')
        with closing(sqlite3.connect(self.default)) as db:
            db.execute("BEGIN EXCLUSIVE")
            with self.assertRaisesRegex(self.mod.CockpitPointsError, "^busy$"):
                self.read()
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^invalid$") as caught:
            self.read()
        self.assertIsNone(caught.exception.__context__)
        with self.assertRaisesRegex(self.mod.CockpitPointsError, "^invalid$"):
            self.read(now=SINCE-1)


if __name__ == "__main__":
    unittest.main()
