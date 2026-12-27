"""User-initiated Codex device grants. The official CLI owns the OAuth exchange.

Only the validated short code crosses the UI bridge, once. The app never
receives a credential, opens the default Codex home or follows a supplied URL.
https://developers.openai.com/codex/app-server/
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from typing import Callable

import quota_codex_cli as cli
import quota_codex_profiles as profiles
import quota_local as local
import quota_poll as poll
import quota_signup as signup


_URL = "https://auth.openai.com/codex/device"
_CODE = re.compile(r"[A-Z0-9-]{8,20}")
_LOGIN = re.compile(r"[a-zA-Z0-9_-]{1,128}")
_TIMEOUT = 107.0  # Leave room for child cleanup and ticket release within 110 s.
_ERRORS = frozenset(("unavailable", "device_unsupported", "login_failed", "isolation_failed",
                     "protocol", "cancelled", "timeout", "invalid_profile", "identity_mismatch",
                     "unverified", "profile_paused", "account_changed", "request_failed", "no_account"))
_Fail = profiles.CodexProfileError


def _invalid_number(_):
    raise _Fail("protocol")


def _fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _Fail("protocol")
        result[key] = value
    return result


def _exchange(stdin, stdout, publish) -> None:
    total = count = 0

    def send(message):
        stdin.write(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")
        stdin.flush()

    def receive():
        nonlocal total, count
        line = stdout.readline(cli._FRAME + 1)
        total += len(line)
        count += 1
        if not line:
            raise _Fail("login_failed")
        if len(line) > cli._FRAME or total > cli._TOTAL or count > 64 or not line.endswith(b"\n"):
            raise _Fail("protocol")
        message = json.loads(line.decode("utf-8"), object_pairs_hook=_fields, parse_constant=_invalid_number)
        if not isinstance(message, dict):
            raise _Fail("protocol")
        if "method" in message and (not isinstance(message["method"], str)
                or "id" in message or "result" in message or "error" in message):
            raise _Fail("protocol")
        return message

    def rpc(seq, method, params):
        send(dict(id=seq, method=method, params=params))
        while True:
            message = receive()
            if "method" in message:
                if message["method"] == "account/login/completed":
                    raise _Fail("protocol")
                continue
            if type(message.get("id")) is not int or message["id"] != seq:
                raise _Fail("protocol")
            if "error" in message:
                error = message["error"]
                if "result" in message or not isinstance(error, dict):
                    raise _Fail("protocol")
                if seq == 3 and error.get("code") in (-32601, -32602):
                    raise _Fail("device_unsupported")
                raise _Fail("login_failed")
            if not isinstance(message.get("result"), dict):
                raise _Fail("protocol")
            return message["result"]

    rpc(1, "initialize", {"clientInfo": {"name": "quotalens", "title": "QuotaLens", "version": "1.0"}})
    send({"method": "initialized", "params": {}})
    status = rpc(2, "account/read", {"refreshToken": False})
    if "account" not in status or status["account"] is not None or status.get("userId") is not None:
        raise _Fail("isolation_failed")
    grant = rpc(3, "account/login/start", {"type": "chatgptDeviceCode"})
    code, login = grant.get("userCode"), grant.get("loginId")
    if (grant.get("type") != "chatgptDeviceCode" or grant.get("verificationUrl") not in (_URL, _URL + "/")
            or not isinstance(login, str) or not _LOGIN.fullmatch(login)
            or not isinstance(code, str) or not _CODE.fullmatch(code) or not code.strip("-")):
        raise _Fail("protocol")
    publish(code)
    while True:
        message = receive()
        if "method" not in message:
            raise _Fail("protocol")
        if message["method"] != "account/login/completed":
            continue
        done = message.get("params")
        if not isinstance(done, dict) or done.get("loginId") != login or type(done.get("success")) is not bool:
            raise _Fail("protocol")
        if not done["success"] or done.get("error") is not None:
            raise _Fail("login_failed")
        return


def _remaining(cancelled, deadline):
    if cancelled():
        raise _Fail("cancelled")
    left = deadline - time.monotonic()
    if left <= 0:
        raise _Fail("timeout")
    return left


def _grant(executable, directory, emit, cancelled, deadline):
    """Keep blocking reads off the ticket owner's thread. No raw errors escape."""
    _remaining(cancelled, deadline)
    proc = cli._start(executable, directory)
    replies = queue.SimpleQueue()

    def worker():
        try:
            with proc.stdin, proc.stdout:
                _exchange(proc.stdin, proc.stdout, lambda code: replies.put(("code", code)))
            replies.put(("done", None))
        except _Fail as error:
            replies.put(("error", error.code))
        except Exception:
            replies.put(("error", "protocol"))

    thread = threading.Thread(target=worker, daemon=True, name="codex-device-stdio")
    try:
        thread.start()
        while True:
            wait = min(0.2, _remaining(cancelled, deadline))
            try:
                kind, value = replies.get(timeout=wait)
            except queue.Empty:
                continue
            _remaining(cancelled, deadline)
            if kind == "error":
                raise _Fail(value)
            if kind == "done":
                break
            try:
                sent = emit(value)
            except Exception:
                sent = False
            if sent is False:
                raise _Fail("cancelled")
        try:
            proc.wait(timeout=min(0.35, _remaining(cancelled, deadline)))
        except subprocess.TimeoutExpired:
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=0.5)
        if thread.ident is None:
            proc.stdin.close()
            proc.stdout.close()
        else:
            thread.join(0.15)


def _check_directory(state, directory, original):
    path = profiles.profile_home(state, directory.name)
    if path != directory or not os.path.samestat(original, path.lstat()):
        raise _Fail("invalid_profile")


def _occupied(db, handle):
    return db.execute("""SELECT 1 FROM local_profiles WHERE profile=?
                         UNION ALL SELECT 1 FROM local_ag_profiles WHERE profile=?""",
                      (handle, handle)).fetchone()


def _enroll(db, home, state, expected, emit, cancelled, deadline):
    if expected and not db.execute(
            "SELECT 1 FROM local_accounts WHERE platform='codex' AND id=? AND address IS NOT NULL",
            (expected,)).fetchone():
        raise _Fail("identity_mismatch")
    if local.profile_paused(db, expected):
        raise _Fail("profile_paused")
    executable = poll.discovery.executable("codex", home)
    if not executable:
        raise _Fail("unavailable")
    directory = profiles._allocate(state)
    original = directory.lstat()
    handle = directory.name
    _check_directory(state, directory, original)
    if _occupied(db, handle) or any(directory.iterdir()):
        # A reused or replaced home is never eligible for failure cleanup.
        raise _Fail("invalid_profile")
    bound = False
    try:
        # File storage is local to this newly allocated private home. Do not
        # let the OS-wide credential store select a pre-existing CLI account.
        with (directory / "config.toml").open("x", encoding="ascii") as config:
            config.write('forced_login_method = "chatgpt"\ncli_auth_credentials_store = "file"\n')
        _grant(executable, directory, emit, cancelled, deadline)
        _check_directory(state, directory, original)
        # Reopen that exact home through the CLI. A completed notification
        # alone does not prove that it persisted a usable ChatGPT identity.
        identity = cli.read_identity(executable, directory, with_context=True,
                                     timeout=min(6, _remaining(cancelled, deadline)))
        if not identity.get("email"):
            raise _Fail("unverified")
        with db:
            db.execute("BEGIN IMMEDIATE")
            _remaining(cancelled, deadline)
            _check_directory(state, directory, original)
            if _occupied(db, handle):
                raise _Fail("invalid_profile")
            joined = local.identify(db, "codex", identity["email"], identity.get("plan"),
                                    expected=expected, context=identity.get("_context"))
            if not joined:
                raise _Fail("identity_mismatch")
            if local.profile_paused(db, joined["id"]):
                raise _Fail("profile_paused")
            db.execute("INSERT INTO local_profiles VALUES(?,?,NULL)", (handle, joined["id"]))
        bound = True
        return dict(ok=True, id=joined["id"], existing=joined["existing"], handle=handle)
    finally:
        if not bound:
            # Never follow a replaced directory, touch a competing registration
            # or attempt to log out any client. Remove only our new home.
            try:
                _check_directory(state, directory, original)
                if not _occupied(db, handle):
                    shutil.rmtree(directory)
            except (OSError, sqlite3.Error, _Fail):
                pass


def _refresh(db, home, state, joined, deadline):
    aid, handle = joined["id"], joined["handle"]
    reply = dict(ok=True, verified=True, platform="codex", id=aid, existing=joined["existing"], count=0)
    # Binding has committed and the ticket has been released. A failed first
    # quota read cannot turn the completed grant into an invitation to retry login.
    if deadline - time.monotonic() < 19:
        return dict(reply, warning="timeout")
    try:
        directory = profiles.profile_home(state, handle)
        result = poll._query(db, home, "codex", expected=aid, profile=handle, directory=directory)
        if result.get("ok") and result.get("id") == aid:
            return dict(reply, count=result["count"])
        error = result.get("error")
        if not error or (error not in local._PROFILE_ERRORS and error != "refresh_in_progress"):
            error = "request_failed"
        if error != "refresh_in_progress":
            with db:
                local.profile_status(db, handle, error, int(time.time()))
        return dict(reply, warning=error)
    except (_Fail, OSError, sqlite3.Error, ValueError, KeyError):
        return dict(reply, warning="request_failed")


def dispatch(home: Path, state: Path, ticket: str, expected: str | None, emit: Callable[[str], None]) -> dict:
    """Start a grant only from an explicit desktop request. No account switching."""
    if not state:
        return dict(ok=False, error="desktop_only")
    if (not isinstance(ticket, str) or not signup._TICKET.fullmatch(ticket) or not callable(emit)
            or expected is not None and (not isinstance(expected, str) or not signup._ID.fullmatch(expected))):
        return dict(ok=False, error="invalid_argument")
    now, deadline = int(time.time()), time.monotonic() + _TIMEOUT
    try:
        with local.ledger(home, state, now) as db:
            db.execute("PRAGMA busy_timeout=500")
            joined = signup.with_login_ticket(db, ticket, now, lambda cancelled:
                _enroll(db, home, state, expected, emit, cancelled, deadline))
            return _refresh(db, home, state, joined, deadline) if joined["ok"] else joined
    except (_Fail, cli.CodexQuotaError) as exc:
        error = exc.code if isinstance(exc.code, str) and exc.code in _ERRORS else "login_failed"
    except subprocess.TimeoutExpired:
        error = "timeout"
    except sqlite3.Error:
        error = "storage"
    except Exception:
        error = "unavailable"
    return dict(ok=False, error=error)
