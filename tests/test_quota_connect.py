"""Exercise the private stdin boundary with synthetic grants and no account I/O."""
import contextlib
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
import quota_connect as connect


class ConnectTests(unittest.TestCase):
    def setUp(self):
        state = str(Path(__file__).resolve().parent)
        self.env = {"TOKEI_HOST": "tauri", "TOKEI_WINDOWS_STATE_DIR": state}
        self.core = types.SimpleNamespace(os=types.SimpleNamespace(environ=self.env), HOME=state, _USER_DIR=state)

    def invoke(self, obj, extra=None):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        stdin = types.SimpleNamespace(buffer=io.BytesIO(raw))
        buf = io.StringIO()
        with patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(buf):
            connect.main(self.core, extra or [])
        return [json.loads(v) for v in buf.getvalue().splitlines()]

    def test_private_channel_only(self):
        for data in [b"\xff", b"[", b"{}", {"kind": "device", "ticket": 7},
                     {"kind": "device", "ticket": "a"*32, "payload": "no"},
                     {"kind": "json", "expected": "../", "payload": "{}"}]:
            self.assertEqual(self.invoke(data), [dict(ok=False, error="invalid_argument")])
        self.assertEqual(self.invoke({"kind": "json", "payload": "字"*90000})[0]["error"], "json_too_large")
        self.assertEqual(self.invoke({}, ["--local-only"])[0]["error"], "desktop_only")
        self.env.clear()
        self.assertEqual(self.invoke({})[0]["error"], "desktop_only")

    def test_device_code_first_then_allowlisted_receipt(self):
        aid = "e"*16
        def run(home, state, ticket, expected, emit):
            self.assertEqual(expected, aid)
            self.assertEqual(ticket, "c"*32)
            emit("DEMO-1234")
            return dict(ok=True, id=expected, platform="codex", verified=True,
                        count=1, existing=True, email="private", auth="not part of the reply")
        with patch.dict(sys.modules, quota_oauth=types.SimpleNamespace(dispatch=run)):
            self.assertEqual(self.invoke(dict(kind="device", ticket="c"*32, expected=aid)), [
                dict(code="DEMO-1234"), dict(ok=True, id=aid, platform="codex", verified=True, count=1, existing=True)])

    def test_antigravity_receipt_never_includes_a_grant(self):
        aid = "f" * 16
        sample = "1//synthetic-fixture-only"
        def dispatch(home, state, payload, expected):
            self.assertEqual(payload, sample)
            self.assertIn(expected, (aid, None))
            return dict(ok=True, id=aid, platform="antigravity", verified=bool(expected),
                        pending=not expected, count=1 if expected else 0, existing=False,
                        token=payload, email="private", stdout=payload)
        with patch.dict(sys.modules, quota_agy_json=types.SimpleNamespace(dispatch=dispatch)):
            for expected in (None, aid):
                self.assertEqual(self.invoke(dict(kind="antigravity", payload=sample, expected=expected)),
                                 [dict(ok=True, id=aid, platform="antigravity", verified=bool(expected),
                                       pending=not expected, count=1 if expected else 0, existing=False)])
            for bad in [dict(payload=sample, expected="wrong"), dict(payload=sample, cli="no"),
                        dict(payload=[sample]), dict(ticket="a"*32)]:
                self.assertEqual(self.invoke(dict(kind="antigravity", **bad)), [dict(ok=False, error="invalid_argument")])
            self.assertEqual(self.invoke(dict(kind="antigravity", payload="字"*88000)),
                             [dict(ok=False, error="json_too_large")])

    def test_document_never_echoed_on_exception(self):
        def run(home, state, payload, expected):
            raise ValueError("private " + payload)
        with patch.dict(sys.modules, quota_json=types.SimpleNamespace(dispatch=run)):
            self.assertEqual(self.invoke(dict(kind="json", payload="fixture")),
                             [dict(ok=False, error="storage")])
        with patch.dict(sys.modules, quota_agy_json=types.SimpleNamespace(dispatch=run)):
            self.assertEqual(self.invoke(dict(kind="antigravity", payload="fixture")),
                             [dict(ok=False, error="storage")])


if __name__ == "__main__":
    unittest.main()
