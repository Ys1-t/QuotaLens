"""Offline project attribution tests. Every log, sidecar and ledger is synthetic."""
import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

try:
    from .test_codex_limits import USAGE
except ImportError:
    from test_codex_limits import USAGE


def line(kind, payload, stamp):
    return (json.dumps({"timestamp": stamp, "type": kind, "payload": payload}) + "\n").encode()


def usage(stamp, amount=100, previous=0):
    def counts(total):
        return {"input_tokens": total, "cached_input_tokens": total // 2,
                "output_tokens": total // 10, "reasoning_output_tokens": total // 20}
    return line("event_msg", {"type": "token_count", "info": {
        "total_token_usage": counts(amount + previous), "last_token_usage": counts(amount),
    }}, stamp)


def rollout(sid, cwd, stamp, amount=100, padding=0):
    meta = {"id": sid, "base_instructions": "a" * padding, "cwd": cwd}
    return (line("session_meta", meta, stamp)
            + line("turn_context", {"model": "gpt-5.5", "cwd": "/not-the-project"}, stamp)
            + usage(stamp, amount))


class CodexProjectBackfillTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.logs = self.root / "sessions"
        self.logs.mkdir()
        for key, value in {
            "CODEX_DIR": str(self.logs),
            "CODEX_ARCHIVED_DIR": str(self.root / "archive"),
            "_SCAN_CACHE_DIR": str(self.root / "cache"),
            "_SCAN_CACHE_FILE": str(self.root / "cache" / "scan_cache.json"),
            "_LEDGER_FILE": str(self.root / "ledger.json"),
            "_LEDGER_CACHE": {"data": None, "dirty": False, "urgent": False},
        }.items():
            stack.enter_context(mock.patch.object(USAGE, key, value))
        stack.enter_context(mock.patch.object(USAGE, "_codex_rollout_files",
                            side_effect=lambda: sorted(str(p) for p in self.logs.iterdir())))
        stack.enter_context(mock.patch.object(USAGE, "_load_tokei_config", return_value={}))
        stack.enter_context(mock.patch.object(USAGE, "_codex_is_custom_provider", return_value=False))
        stack.enter_context(mock.patch.object(USAGE, "fetch_codex_live_limits",
                            side_effect=AssertionError("unexpected network")))
        self.reader = stack.enter_context(mock.patch.object(
            USAGE, "_codex_session_cwd", wraps=USAGE._codex_session_cwd))
        self.cache = {"v": USAGE._SCAN_CACHE_VERSION, "_pricing_fingerprint": USAGE._PRICING_FINGERPRINT}
        self.old = "2020-01-01T10:00:00Z"

    def scan(self):
        self.reader.reset_mock()
        return USAGE.scan_codex(USAGE.range_bounds(), self.cache, local_only=True)["ranges"]["all"]

    def compress(self, data):
        try:
            from compression import zstd
            return zstd.compress(data)
        except ImportError:
            try:
                import zstandard
            except ImportError:
                self.skipTest("no Python zstd decoder")
            return zstandard.ZstdCompressor().compress(data)

    def test_legacy_blank_zstd_project_updates_day_shard_once_without_changing_usage(self):
        path = self.logs / "rollout-old.jsonl.zst"
        folder = r"D:\synthetic\workspace"
        path.write_bytes(self.compress(rollout("old", folder, self.old, padding=240_000)))
        with mock.patch.object(USAGE, "_SCAN_SHARD_BUCKET_BYTES", 64):
            with mock.patch.object(USAGE, "_CODEX_PROJECT_BACKFILL_HISTORY", 0):
                original = self.scan()
            self.assertEqual((original["in"], original["out"]), (100, 10))
            self.cache["codex"][str(path)]["proj"] = ""
            USAGE._save_scan_cache(self.cache)

            def summary():
                return USAGE._read_scan_view(day_summaries=True)["codex"][str(path)]

            before = summary()
            self.assertEqual(set(before), {"days", "proj"})
            self.assertEqual(before["proj"], "")
            self.cache = USAGE._load_scan_cache()
            self.assertEqual(self.scan(), original)
            self.reader.assert_called_once()
            self.assertTrue(self.cache["_dirty"])
            USAGE._save_scan_cache(self.cache)
            self.assertEqual(summary(), {**before, "proj": folder})
            self.cache = USAGE._load_scan_cache()
            self.assertEqual(self.scan(), original)
            self.reader.assert_not_called()

    def test_both_queues_progress_newest_first_and_empty_logs_do_not_consume_slots(self):
        recent = datetime.now(timezone.utc)
        stamps = [recent.isoformat(), (recent-timedelta(days=1)).isoformat(),
                  "2020-02-01T08:00:00Z", self.old]
        for i, stamp in enumerate(stamps):
            (self.logs / f"rollout-{i}.jsonl").write_bytes(
                rollout(str(i), f"/repo/{i}", stamp, amount=100 * (i+1)))
        (self.logs / "rollout-empty.jsonl").write_bytes(b"")
        with mock.patch.object(USAGE, "_CODEX_PROJECT_BACKFILL_PER_SCAN", 2), \
                mock.patch.object(USAGE, "_CODEX_PROJECT_BACKFILL_HISTORY", 1):
            for expected in [(0, 2), (1, 3), ()]:
                self.scan()
                self.assertEqual([Path(c.args[0]).name for c in self.reader.call_args_list],
                                 [f"rollout-{i}.jsonl" for i in expected])

    def test_append_keeps_the_known_project_but_replacement_rechecks_the_session(self):
        path = self.logs / "rollout-writer.jsonl"
        path.write_bytes(rollout("writer", "/repo/one", self.old))
        self.scan()
        with path.open("ab") as writer:
            writer.write(usage("2020-01-01T10:05:00Z", amount=200, previous=100))
        self.assertEqual(self.scan()["in"], 300)
        self.reader.assert_not_called()
        self.assertEqual(self.cache["codex"][str(path)]["proj"], "/repo/one")
        path.write_bytes(rollout("replacement", "/repo/two", self.old))
        self.scan()
        self.reader.assert_called_once()
        self.assertEqual(self.cache["codex"][str(path)]["proj"], "/repo/two")

    def test_missing_metadata_is_cached_and_never_guessed_from_a_turn(self):
        path = self.logs / "rollout-absent.jsonl"
        path.write_bytes(rollout("absent", None, self.old))
        self.scan()
        self.reader.assert_called_once()
        USAGE._save_scan_cache(self.cache)
        self.cache = USAGE._load_scan_cache()
        self.scan()
        self.reader.assert_not_called()
        self.assertEqual(self.cache["codex"][str(path)]["proj"], "")

    def test_first_incomplete_header_can_recover_on_append(self):
        path = self.logs / "rollout-partial.jsonl"
        data = rollout("partial", "/repo/complete", self.old)
        path.write_bytes(data[:30])
        self.scan()
        self.reader.assert_not_called()
        self.scan()
        self.reader.assert_not_called()
        with path.open("ab") as writer:
            writer.write(data[30:])
        self.assertEqual(self.scan()["in"], 100)
        self.reader.assert_called_once()
        self.assertEqual(self.cache["codex"][str(path)]["proj"], "/repo/complete")

    def test_only_matching_complete_session_headers_count(self):
        path = self.root / "header.jsonl"
        insider = {"type": "session_meta", "cwd": "/untrusted"}
        for data in (
            line("event_msg", insider, self.old),
            line("turn_context", insider, self.old),
            line("session_meta", {"cwd": "relative"}, self.old),
            line("session_meta", {"cwd": "/foo\x00bar"}, self.old),
            b'\n' * 8 + rollout("ninth", "/late", self.old),
            b'{"type":"session_meta","payload":{"cwd":"/truncated"',
        ):
            path.write_bytes(data)
            self.assertIsNone(USAGE._codex_session_cwd(path))
        path.write_bytes(rollout("different", "/wrong", self.old))
        self.assertIsNone(USAGE._codex_session_cwd(path, session_id="expected"))
        self.assertIsNone(USAGE._codex_session_cwd(path, max_line_bytes=30))

    def test_bad_frames_and_overlong_compressed_headers_are_skipped(self):
        path = self.root / "header.jsonl.zst"
        path.write_bytes(self.compress(rollout("large", "/ignored", self.old, padding=2*1024*1024)))
        self.assertIsNone(USAGE._codex_session_cwd(path))
        path.write_bytes(b"not a valid frame")
        self.assertIsNone(USAGE._codex_session_cwd(path))
