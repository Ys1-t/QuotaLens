"""Main-window private pipe. No credential bytes on argv, stderr or the ledger."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def _dispatch(home, state, stream, send):
    # UTF-8 JSON strings may be escaped on the wire. Cap both representations.
    limit = 256 * 1024
    raw = stream.read(6 * limit + 1025)
    if len(raw) > 6 * limit + 1024:
        return dict(ok=False, error="json_too_large")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        return dict(ok=False, error="invalid_argument")
    bad = dict(ok=False, error="invalid_argument")
    if not isinstance(obj, dict):
        return bad
    expected = obj.get("expected")
    if expected is not None and not (isinstance(expected, str) and re.fullmatch("[a-f0-9]{16}", expected)):
        return bad
    if obj.get("kind") in ("json", "antigravity") and obj.keys() <= {"kind", "payload", "expected"}:
        payload = obj.get("payload")
        if not isinstance(payload, str):
            return bad
        if len(payload.encode("utf-8")) > limit:
            return dict(ok=False, error="json_too_large")
        if obj["kind"] == "antigravity":
            import quota_agy_json
            return quota_agy_json.dispatch(home, state, payload, expected=expected)
        import quota_json
        return quota_json.dispatch(home, state, payload, expected=expected)
    if obj.get("kind") == "device" and obj.keys() <= {"kind", "ticket", "expected"}:
        ticket = obj.get("ticket")
        if not isinstance(ticket, str) or not re.fullmatch("[a-f0-9]{32}", ticket):
            return bad
        import quota_oauth
        return quota_oauth.dispatch(home, state, ticket, expected, lambda code: send({"code": code}))
    return bad


def main(core, args):
    def send(message):
        print(json.dumps(message, ensure_ascii=True, allow_nan=False, separators=(",", ":")), flush=True)

    state = core.os.environ.get("TOKEI_WINDOWS_STATE_DIR", "")
    if (args or core.os.environ.get("TOKEI_HOST") != "tauri" or not Path(state).is_absolute()
            or Path(core._USER_DIR) != Path(state)):
        send(dict(ok=False, error="desktop_only"))
        return
    try:
        reply = _dispatch(Path(core.HOME), Path(state), sys.stdin.buffer, send)
        # Return only the enrollment receipt. Do not include CLI frames or paths.
        send({k: reply[k] for k in ("ok", "id", "platform", "count", "verified", "existing",
                                    "warning", "error", "pending") if k in reply})
    except Exception:
        send(dict(ok=False, error="storage"))
