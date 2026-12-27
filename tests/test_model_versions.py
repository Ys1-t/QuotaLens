"""The version tab must not invent service evidence or change the usage ledger."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


NOW = 1_800_000_000
START = NOW - 30 * 86400
A, B, PENDING = (c * 16 for c in "abc")


class ModelVersionsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "windows"), *sys.path]))
        import model_versions as mv
        self.v = mv
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / ".tokei-accounts"
        with mv.local.ledger(self.root, self.state, NOW) as db:
            mv.local.register(db, "codex", aid=A, label="abc***@example.test", plan="plus")
            mv.local.register(db, "antigravity", aid=B, label="private@example.test", plan="pro")
            mv.local.register(db, "codex", aid=PENDING, label="new***@example.test", plan="plus")
            mv.local.set_value(db, "reserved:" + PENDING, 1)
        self.codex = self.enterContext(patch.object(mv.model_versions_codex, "collect", return_value=[]))
        self.agy = self.enterContext(patch.object(mv.model_versions_agy, "collect", return_value=[]))
        self.server = self.enterContext(patch.object(mv.model_reports, "collect", return_value=([], [])))

    def collect(self):
        return self.v.collect(object(), self.root, self.state, NOW)

    def test_account_scope_rows_and_reports_are_independent(self):
        def local(core, db, home, state, start, now, emit):
            self.assertEqual((start, now), (START, NOW))
            for _ in range(2):
                emit(now, "gpt-5", "not-verified", "requested", 800, {"id": A})
            emit(start, "gpt-5", None, "context", 1, {"id": PENDING})
            emit(now, "gpt-5", None, "context", 1, {"id": B})
            emit(start-1, "gpt-5", None, "requested", 5, None)
            emit(now+1, "gpt-5", None, "requested", 5, None)
            # A provider may retain fingerprints but only in the transient copy.
            db.execute("DELETE FROM local_settings")
            return []

        def agy(*args):
            args[-1](NOW-100, "Gemini (High)", "gemini-x-control", "internal", 6, {"id":B})
            return []

        self.codex.side_effect = local
        self.agy.side_effect = agy
        self.server.return_value = ([dict(at=NOW, requested="gpt-5", observed="gpt-5-2026-01-01",
                                          thread_id="raw_private_thread")], [])
        path = self.state / self.v.local.NAME
        before = path.read_bytes()
        report = self.collect()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([r[0] for r in report["rows"]], [NOW, NOW, NOW, NOW-100, START])
        self.assertEqual(len(report["groups"]), 3)
        self.assertEqual(sum(r[2] for r in report["rows"]),1608)
        self.assertEqual(len(report["reports"]), 1)
        self.assertEqual(set(report["reports"][0]), {"at","requested","observed"})
        self.assertTrue(all(g["observed"] is None for g in report["groups"] if g["platform"] == "codex"))
        self.assertEqual({a["id"] for a in report["accounts"]}, {A,B})
        self.assertEqual(sum(1 for _,idx,_ in report["rows"] if not report["groups"][idx]["account"]), 2)
        public = json.dumps(report)
        for private in ("private@example.test", "new***", "raw_private_thread", "not-verified"):
            self.assertNotIn(private, public)

    def test_invalid_labels_cannot_become_backend_evidence(self):
        def bad(*args):
            emit = args[-1]
            emit(NOW,"sk-test",r"C:\secrets","server",1,{"id":"personal@email.com"})
            emit(NOW,"gpt-5",None,"requested",-1,{"id":A})
            return ["private details"]
        self.codex.side_effect = bad
        self.server.return_value = ([{"at":NOW, "requested":"gpt-5", "observed":"sk-test"}], [])
        report = self.collect()
        self.assertEqual(report["warnings"], ["codex_partial"])
        self.assertEqual(report["reports"], [])
        self.assertEqual(report["groups"], [dict(platform="codex",account=None,kind="unknown",requested=None,observed=None)])
        self.assertEqual(len(report["rows"]),1)

    def test_failure_isolated_and_bounded(self):
        self.codex.side_effect = sqlite3.DatabaseError("private path")
        def agy(*args):
            for sec in (20, 3, 15, 1, 2):
                args[-1](NOW-sec, None, "gemini-4", "internal", 6, {"id":B})
            return []
        self.agy.side_effect = agy
        self.server.return_value = ([],["codex_reports_partial"])
        with patch.object(self.v,"_MAX_EVENTS",3):
            report = self.collect()
        self.assertEqual(report["warnings"],["antigravity_truncated","codex_unavailable","reports_partial"])
        self.assertEqual([r[0] for r in report["rows"]],[NOW-1,NOW-2,NOW-3])
        self.assertNotIn("private path",json.dumps(report))

    def test_bad_or_absent_attribution_still_leaves_raw_activity_unassigned(self):
        (self.state / self.v.local.NAME).write_bytes(b"invalid sqlite")
        def sample(*args):
            args[-1](NOW, "gpt-5", None, "requested", 4, {"id": A})
            return []
        self.codex.side_effect = sample
        result = self.collect()
        self.assertEqual(result["warnings"], ["accounts_unavailable"])
        self.assertIsNone(result["groups"][0]["account"])
        self.assertEqual(result["rows"], [(NOW,0,4)])
        self.assertEqual((self.state / self.v.local.NAME).read_bytes(),b"invalid sqlite")
