"""Compatibility for Direct-edition tests. Not bundled in QuotaLens Standalone."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import re
import sqlite3
import time

from quota_store import COD_KEYS, PLATFORMS, DB, public_id, save, summaries
from contextlib import closing

from quota_clients import _key, _display, profiles, enrich, _exe, executable as _official


def executable(platform: str, home: Path):
    if platform == "cockpit":
        root = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        name = "cockpit-cli-bundled.exe"
        return _exe(root, root / "Cockpit Tools" / name, name)
    return _official(platform, home)


def _bind(state, profile, aid):
    with closing(sqlite3.connect(state / DB, timeout=2)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("CREATE TABLE IF NOT EXISTS codex_profiles(profile TEXT PRIMARY KEY, account TEXT)")
        db.execute("INSERT OR REPLACE INTO codex_profiles VALUES(?,?)", (profile, aid))


def registered(home, state, profile=None):
    from quota_codex_profiles import profile_home, create_profile, CodexProfileError
    try:
        if profile is None:
            exe = executable("codex", home)
            if not exe:
                return dict(ok=False, error="unavailable")
            state.mkdir(parents=True, exist_ok=True)
            directory = create_profile(exe, state)
            _bind(state, directory.name, None)
            expected = None
        else:
            item = next((r for r in profiles(state) if r["profile"] == profile), None)
            if not item:
                return dict(ok=False, error="invalid_profile")
            directory = profile_home(state, profile)
            expected = item["id"]
        result = direct(home, state, "codex", profile=directory, expected=expected)
        if result.get("id") and result.get("ok"):
            _bind(state, directory.name, result["id"])
        return result
    except CodexProfileError as exc:
        return dict(ok=False, error=exc.code)


def _direct_identity(platform, reply, home):
    email, plan = reply.get("email"), reply.get("plan")
    if not email:
        return None
    email = email.strip().casefold()
    matches = [r for r in summaries(home, platform).values() if r["email"] == email]
    # Never choose among same-address workspaces by newest activity or by plan.
    if len(matches) > 1:
        return None
    if matches:
        row = matches[0]
        if platform == "codex" and _key(row["plan"]) != _key(plan):
            return None
        return _display(row)
    # Persist only an opaque ID and masked label. Compatible with existing local
    # Antigravity snapshots when Cockpit Tools has never been installed.
    key = "local:" + email if platform == "antigravity" else "cli:" + email + ":" + _key(plan)
    return _display(dict(id=public_id(platform, key), uid=key, created=0, platform=platform,
                         email=email, plan=plan))


def direct(home, state, platform, *, profile=None, expected=None):
    from quota_codex_cli import read_account as codex, CodexQuotaError
    from quota_agy_cli import read_account as agy, AgyQuotaError
    from account_antigravity import WINDOWS
    exe = executable(platform, home)
    if not exe:
        return dict(ok=False, error="unavailable")
    try:
        if platform == "codex":
            root = profile or Path(os.environ.get("CODEX_HOME") or home / ".codex")
            if not root.is_absolute() or str(root).startswith(("\\\\", "//")) or not root.is_dir():
                return dict(ok=False, error="no_account")
            result = codex(exe, root)
        else:
            result = agy(exe, home)
    except (CodexQuotaError, AgyQuotaError) as exc:
        return dict(ok=False, error=exc.code)
    account = _direct_identity(platform, result, home)
    if expected and (not account or account["id"] != expected):
        return dict(ok=False, error="account_changed")
    known = COD_KEYS if platform == "codex" else WINDOWS
    persist = [w for w in result["windows"] if account and w["key"] in known and w.get("remaining") is not None]
    extra = [{k: w[k] for k in ("key", "observedAt", "resetAt", "remaining", "remainingAmount") if k in w}
             for w in result["windows"] if w not in persist]
    count = 0
    if persist:
        count = save(state, account, persist, "codex-cli" if platform == "codex" else "agy-cli", int(time.time()))
    if not count and not extra:
        return dict(ok=False, error="no_limits")
    return dict(ok=True, count=count, platform=platform, id=account["id"] if count else None,
                transient=extra, verified=bool(account))


def cockpit(home, state, *, platform=None, target=None, refresh=False):
    from quota_cockpit_cli import read_account, CockpitQuotaError
    exe = executable("cockpit", home)
    if not exe:
        return dict(ok=False, error="cli_unavailable")
    rows = [r for p in PLATFORMS if not platform or platform == p for r in summaries(home, p).values()
            if not target or target == r["id"]]
    if not rows or (target and len(rows) != 1) or (refresh and not target):
        return dict(ok=False, error="identity_mismatch")
    if len(rows) > 128:
        return dict(ok=False, error="too_many")
    started = time.monotonic()
    def fetch(row):
        budget = (24 if refresh else 32) - (time.monotonic() - started)
        if budget < 1:
            return row, [], "timeout"
        try:
            r = read_account(exe, row["platform"], row["uid"], refresh=refresh,
                             timeout=min(budget, 22 if refresh else 7))
            if r["status"] != "available":
                return row, [], "stale"
            return row, r["windows"], None
        except CockpitQuotaError as exc:
            return row, [], exc.code

    # Read caches concurrently but serialize journal updates; no batch live refresh.
    result = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for row, windows, error in pool.map(fetch, rows):
            count = 0
            if windows:
                check = summaries(home, row["platform"]).get(row["id"])
                if check and all(check[k] == row[k] for k in ("uid", "email", "plan", "created")):
                    count = save(state, _display(row), windows,
                                 "cockpit-live" if refresh else "cockpit-cache", int(time.time()))
                else:
                    error = "account_changed"
            result.append(dict(id=row["id"], count=count, error=None if count else error or "no_windows"))
    updated = sum(bool(r["count"]) for r in result)
    return dict(ok=bool(updated), updated=updated, count=sum(r["count"] for r in result), total=len(result),
                error=None if updated else result[0]["error"], results=result)


def dispatch(home, state, args):
    # Only the packaged desktop host may opt into the side-effecting commands.
    if not state or not args or "--local-only" in args or "--dry-run" in args:
        return dict(ok=False, error="desktop_only")
    try:
        if args == ["login-confirmed", "codex"]:
            return registered(home, state)
        if len(args) == 2 and args[0] == "profile" and re.fullmatch(r"[a-f0-9]{16}", args[1]):
            return registered(home, state, args[1])
        if args == ["cache"]:
            return cockpit(home, state)
        if len(args) == 2 and args[0] == "direct" and args[1] in PLATFORMS:
            return direct(home, state, args[1])
        if (len(args) == 3 and args[0] == "refresh-confirmed" and args[1] in PLATFORMS
                and re.fullmatch(r"[0-9a-f]{16}", args[2])):
            return cockpit(home, state, platform=args[1], target=args[2], refresh=True)
        return dict(ok=False, error="invalid_argument")
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RuntimeError):
        return dict(ok=False, error="storage")
