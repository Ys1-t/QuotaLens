"""QuotaLens enrollment. No access to a client's credentials or browser URLs."""
from __future__ import annotations

import json
import re
import secrets
import time

import quota_local as local
from quota_store import PLATFORMS

_TICKET = re.compile(r"[0-9a-f]{32}")
_ID = re.compile(r"[0-9a-f]{16}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_LABEL = re.compile(r"[a-z0-9._%+-]{1,3}\*{3}@[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_PREFIX = "signin:"
_MAX_AGE = 180


def _rows(payload):
    # Only masked labels + the same platform-scoped address digest used by
    # quota_local.identify can arrive here. The webview keeps any billing notes.
    if not isinstance(payload, str) or not 0 < len(payload) <= 21000:
        return None
    try:
        rows = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        return None
    unique = set()
    checked = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            return None
        digest, label = row
        if (not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
                or not isinstance(label, str) or len(label) > 107 or not _LABEL.fullmatch(label)
                or digest in unique):
            return None
        unique.add(digest)
        checked.append((bytes.fromhex(digest), label))
    return checked


def _reserve(db, platform, entries, now):
    out = []
    # A single writer resolves duplicates in the same transaction as the insert.
    # No observed identity, profile, timeline or percentage is fabricated.
    with db:
        db.execute("BEGIN IMMEDIATE")
        for address, label in entries:
            matches = db.execute(
                "SELECT id FROM local_accounts WHERE platform=? AND address=?", (platform, address)
            ).fetchall()
            if matches:
                out.append(dict(status="existing", id=matches[0][0]) if len(matches) == 1
                           else dict(status="ambiguous"))
                continue
            aid = secrets.token_hex(8)
            if db.execute("SELECT 1 FROM local_accounts WHERE id=?", (aid,)).fetchone():
                raise ValueError("id collision")
            local.register(db, platform, aid=aid, label=label, plan="unknown", created=now)
            db.execute("UPDATE local_accounts SET address=? WHERE id=?", (address, aid))
            local.set_value(db, "reserved:" + aid, 1)
            out.append(dict(status="added", id=aid))
    return dict(ok=True, platform=platform, entries=out, added=sum(v["status"] == "added" for v in out))


def _cancel(db, ticket):
    with db:
        result = db.execute("UPDATE local_settings SET value=-abs(value) WHERE key=?",
                            (_PREFIX + ticket,))
    return dict(ok=True) if result.rowcount else dict(ok=False, error="not_waiting")


def _login(db, home, state, platform, ticket, expected, now):
    return with_login_ticket(db, ticket, now, lambda cancelled:
                             _finish_login(db, home, state, platform, expected, cancelled))


def with_login_ticket(db, ticket, now, run):
    """Both official grants share one cancellable slot across all app windows."""
    key = _PREFIX + ticket
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM local_settings WHERE key GLOB 'signin:*' AND abs(value)<?", (now-_MAX_AGE,))
        if db.execute("SELECT 1 FROM local_settings WHERE key GLOB 'signin:*' LIMIT 1").fetchone():
            return dict(ok=False, error="login_in_progress")
        local.set_value(db, key, now)

    def cancelled():
        return local.setting(db, key) != now

    try:
        with db:
            return run(cancelled)
    finally:
        with db:
            db.execute("DELETE FROM local_settings WHERE key=?", (key,))


def _finish_login(db, home, state, platform, expected, cancelled):
    import quota_poll as poll
    if platform == "codex":
        return poll._profile(db, home, state, expected=expected, cancelled=cancelled)
    if expected and not db.execute(
            "SELECT 1 FROM local_accounts WHERE platform=? AND id=? AND address IS NOT NULL",
            (platform, expected)).fetchone():
        return dict(ok=False, error="identity_mismatch")
    if local.profile_paused(db, expected):
        return dict(ok=False, error="profile_paused")
    exe = poll.discovery.executable(platform, home)
    if not exe:
        return dict(ok=False, error="unavailable")
    try:
        directory = poll.agy_home(state)
        poll.agy.require_profile_support(exe, directory)
        identity = poll.agy.login_if_signed_out(exe, directory, cancelled=cancelled, isolated=True)
        handle = directory.name
        poll.agy_home(state, handle)
    except (poll.agy.AgyQuotaError, poll.CodexProfileError) as error:
        return dict(ok=False, error=error.code)
    if not identity or not identity.get("email"):
        return dict(ok=False, error="unverified")
    # One atomic binding after the CLI confirms the grant. Never update agy_live:
    # a successful quota-only login does not identify the active work session.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if cancelled():
            return dict(ok=False, error="cancelled")
        if db.execute("""SELECT 1 FROM local_profiles WHERE profile=?
                      UNION ALL SELECT 1 FROM local_ag_profiles WHERE profile=?""", (handle, handle)).fetchone():
            return dict(ok=False, error="invalid_profile")
        joined = local.identify(db, platform, identity["email"], identity.get("plan"), expected=expected)
        if not joined:
            return dict(ok=False, error="identity_mismatch")
        if local.profile_paused(db, joined["id"]):
            return dict(ok=False, error="profile_paused")
        db.execute("INSERT INTO local_ag_profiles(profile,account) VALUES(?,?)", (handle, joined["id"]))
    existing = joined["existing"]
    aid = joined["id"]
    reply = poll._query(db, home, platform, expected=aid, profile=handle, directory=directory)
    if reply.get("error") and reply["error"] != "refresh_in_progress":
        with db:
            local.profile_status(db, handle, reply["error"], int(time.time()))
    if reply.get("id") == aid and reply.get("ok"):
        return dict(reply, existing=existing)
    return dict(ok=True, id=aid, platform=platform, verified=True, existing=existing,
                count=0, warning=reply.get("error") or "no_limits")


def dispatch(home, state, args):
    if not state or not args or "--local-only" in args or "--dry-run" in args:
        return dict(ok=False, error="desktop_only")
    name = args[0]
    now = int(time.time())
    valid_login = (name == "sign-in" and len(args) in (3, 4) and args[1] in PLATFORMS
                   and _TICKET.fullmatch(args[2])
                   and (len(args) == 3 or _ID.fullmatch(args[3])))
    valid_cancel = name == "cancel-login" and len(args) == 2 and _TICKET.fullmatch(args[1])
    entries = _rows(args[2]) if name == "reserve" and len(args) == 3 and args[1] in PLATFORMS else None
    if not (valid_login or valid_cancel or entries):
        return dict(ok=False, error="invalid_argument")
    with local.ledger(home, state, now) as db:
        if valid_cancel:
            return _cancel(db, args[1])
        if entries:
            return _reserve(db, args[1], entries, now)
        return _login(db, home, state, args[1], args[2], args[3] if len(args) == 4 else None, now)
