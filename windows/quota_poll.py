"""Standalone desktop quota operations. No third-party bridge or credential import."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import sqlite3
import time

import quota_local as local
import quota_timeline as timeline
import quota_local_agy as ag
import quota_clients as discovery
import quota_codex_cli as codex
import quota_agy_cli as agy
from quota_codex_profiles import agy_home, profile_home, create_profile, CodexProfileError
from quota_store import COD_KEYS, PLATFORMS

ID = re.compile("[a-f0-9]{16}")
POLL_INTERVAL = 45
AUTO_INTERVAL = 600
_LEASE_SECONDS = 75
_LOGIN_ERRORS = {"no_account", "account_changed", "invalid_profile", "unverified", "identity_mismatch",
                 "isolation_failed"}


@contextmanager
def _slot(db, platform, aid=None, *, automatic=False, default=False):
    """Coordinate CLI reads across processes without locking the ledger during I/O.

    Before we know the default identity, its read conflicts with every login
    for that platform. Distinct verified subscriptions can run concurrently.
    """
    now = int(time.time())
    prefix = "refreshing:" + platform + ":"
    key = prefix + (aid or "current") + ":" + os.urandom(8).hex()
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM local_settings WHERE key GLOB ? AND (value<=? OR value>?)",
                   (prefix + "*", now - _LEASE_SECONDS, now + _LEASE_SECONDS))
        held = {row[0].split(":")[2] for row in db.execute(
            "SELECT key FROM local_settings WHERE key GLOB ?", (prefix + "*",))}
        granted = not held or (aid is not None and aid not in held and "current" not in held)
        if automatic:
            recent = "queried:" + aid if aid else "recent:" + platform
            granted = granted and local.setting(db, "auto") and _due(db, now, recent, AUTO_INTERVAL)
            if default:
                granted = granted and _due(db, now, "default-refresh:" + platform, AUTO_INTERVAL)
        if granted:
            local.set_value(db, key, now)
            if automatic and default:
                # Throttle actual attempts, including failures. An identity-only
                # deferral is not an attempt and must not restart the interval.
                local.set_value(db, "default-refresh:" + platform, now)
                local.set_value(db, "last_refresh", now)
            if automatic and aid:
                local.set_value(db, "queried:" + aid, now)
                local.set_value(db, "recent:" + platform, now)
    if not granted:
        yield False
        return
    try:
        with db:
            yield True
    finally:
        # The nonce prevents a slow or stale process from releasing a successor.
        with db:
            db.execute("DELETE FROM local_settings WHERE key=?", (key,))


def _read(home, platform, *, profile=None, limits=True, owner=None):
    """No database lock while a system CLI is starting or using the network."""
    try:
        exe = discovery.executable(platform, home)
        if not exe:
            return None, "unavailable"
        if platform == "codex":
            root = profile or Path(os.environ.get("CODEX_HOME") or home / ".codex")
            if not root.is_absolute() or str(root).startswith(("\\\\", "//")) or not root.is_dir():
                return None, "no_account"
            if limits:
                return codex.read_account(exe, root, with_context=True, allow_empty=True), None
            return codex.read_identity(exe, root, with_context=True), None
        fn = agy.read_account if limits else agy.read_identity
        if profile is not None:
            if not owner:
                return None, "identity_mismatch"
            agy.require_profile_support(exe, profile)
            return fn(exe, profile, isolated=True,
                      matches=lambda email: local._address(platform, email) == owner), None
        return fn(exe, home), None
    except (codex.CodexQuotaError, agy.AgyQuotaError) as exc:
        return None, exc.code
    except OSError:
        return None, "unavailable"


def _current(db, home, platform, at, aid):
    if platform == "codex":
        timeline.sample(db, at, aid)
    else:
        ag.sample(db, home, at, aid)


def _binding(db, handle):
    """Only a handle already registered in exactly one client index can be used."""
    if not isinstance(handle, str) or not ID.fullmatch(handle):
        return None
    found = db.execute("""SELECT account,expected,'codex' FROM local_profiles WHERE profile=?
        UNION ALL SELECT account,NULL,'antigravity' FROM local_ag_profiles WHERE profile=?""",
                       (handle, handle)).fetchall()
    return found[0] if len(found) == 1 else None


def _set_profile_state(db, platform, aid, mode):
    """Disable private quota queries only. Keep CLI grants, ledger and timeline intact."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM local_accounts WHERE platform=? AND id=?",
                          (platform, aid)).fetchone() or not any(
                p["id"] == aid and p.get("platform", "codex") == platform and not p.get("expected")
                for p in local.profiles(db)):
            return dict(ok=False, error="invalid_profile")
        local.set_value(db, "paused-profile:" + aid, int(mode == "pause"))
    return dict(ok=True, platform=platform, id=aid, paused=mode == "pause")


def _accept(db, home, platform, result, now, *, expected=None, profile=None, identity_only=False, pending=False):
    from account_antigravity import WINDOWS
    # CLI reads can overlap. Re-check a pending binding under the write lock
    # before registering a new identity or attaching any of its readings.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if profile:
        binding = _binding(db, profile)
        if not binding or binding[2] != platform:
            return dict(ok=False, error="invalid_profile")
        bound = binding[0] or binding[1]
        if expected and bound and expected != bound:
            return dict(ok=False, error="account_changed")
        expected = bound or expected
        if local.profile_paused(db, expected):
            return dict(ok=False, error="profile_paused")
    account = local.identify(db, platform, result.get("email"), result.get("plan"),
                             expected=expected, context=result.get("_context"))
    aid = account["id"] if account else None
    if not profile:
        _current(db, home, platform, now, aid)
    if expected and aid != expected:
        return dict(ok=False, error="account_changed")
    if (profile or identity_only) and not account:
        return dict(ok=False, error="identity_mismatch" if result.get("email") else "unverified")
    if profile and platform == "codex":
        # A profile refresh never changes the identity of the default client.
        db.execute("UPDATE local_profiles SET account=?,expected=NULL WHERE profile=? AND account IS NULL",
                   (aid, profile))
        if not expected and local.profile_paused(db, aid):
            return dict(ok=False, error="profile_paused")
    if identity_only:
        return dict(ok=True, verified=True, id=aid, platform=platform, count=0, existing=account["existing"])
    keys = COD_KEYS if platform == "codex" else WINDOWS
    count = 0
    extra = []
    for w in result.get("windows", []):
        at = w.get("observedAt")
        if (account and w.get("key") in keys and type(at) is int
                and max(now-local.LIMIT, account["created"]) <= at <= now
                and local.put(db, aid, w["key"], at, w.get("remaining"), w.get("resetAt"),
                              "codex-cli" if platform == "codex" else "agy-cli")):
            count += 1
        elif not account or w.get("key") not in keys or w.get("remainingAmount") is not None:
            extra.append({k:w[k] for k in ("key","observedAt","resetAt","remaining","remainingAmount") if k in w})
    if count:
        # Include explicit refreshes and successful logins in auto throttling.
        local.set_value(db, "queried:" + aid, now)
        local.set_value(db, "recent:" + platform, now)
    if not count and not extra:
        if account and (pending or (not profile and not expected and not db.execute(
                "SELECT 1 FROM local_readings WHERE id=? LIMIT 1", (aid,)).fetchone())):
            return dict(ok=True, verified=True, platform=platform, id=aid, count=0,
                        existing=account["existing"], warning="no_limits")
        return dict(ok=False, error="no_limits")
    response = dict(ok=True, count=count, platform=platform, id=aid,
                    transient=extra, verified=bool(aid))
    if profile:
        response["existing"] = account["existing"]
    return response


def _query(db, home, platform, *, expected=None, profile=None, directory=None,
           identity_only=False, pending=False):
    if identity_only:
        return _fetch(db, home, platform, expected=expected, identity_only=True)
    with _slot(db, platform, expected) as granted:
        if not granted and not pending:
            return dict(ok=False, error="refresh_in_progress")
        return _fetch(db, home, platform, expected=expected, profile=profile, directory=directory,
                      identity_only=not granted, pending=pending,
                      warning=None if granted else "refresh_in_progress")


def _fetch(db, home, platform, *, expected=None, profile=None, directory=None,
           identity_only=False, pending=False, warning=None):
    options = {}
    if profile and not directory:
        return dict(ok=False, error="invalid_profile")
    if profile and platform == "antigravity":
        row = db.execute("SELECT address FROM local_accounts WHERE id=? AND platform=?",
                         (expected, platform)).fetchone()
        if not row or not row[0]:
            return dict(ok=False, error="identity_mismatch")
        options["owner"] = row[0]
    result, error = _read(home, platform, profile=directory, limits=not identity_only, **options)
    if (not identity_only and error and error not in _LOGIN_ERRORS
            and (pending or (not profile and not expected and error == "no_limits"))):
        # Browser login already succeeded. If limits are unavailable, confirm
        # the same isolated identity separately without another login or fetch.
        warning = error
        result, error = _read(home, platform, profile=directory, limits=False, **options)
        identity_only = True
    if error:
        if not profile and error in ("no_account", "account_changed"):
            _current(db, home, platform, int(time.time()), None)
        return dict(ok=False, error=error)
    response = _accept(db, home, platform, result, int(time.time()), expected=expected, profile=profile,
                       identity_only=identity_only, pending=pending)
    if warning and response["ok"]:
        response["warning"] = warning
    return response


def _profile(db, home, state, profile=None, expected=None, *, cancelled=None):
    try:
        if profile is None:
            if expected and not db.execute(
                    "SELECT 1 FROM local_accounts WHERE platform='codex' AND id=? AND address IS NOT NULL",
                    (expected,)).fetchone():
                return dict(ok=False, error="identity_mismatch")
            if local.profile_paused(db, expected):
                return dict(ok=False, error="profile_paused")
            exe = discovery.executable("codex", home)
            if not exe:
                return dict(ok=False, error="unavailable")
            directory = (create_profile(exe, state) if cancelled is None
                         else create_profile(exe, state, cancelled=cancelled))
            profile = directory.name
            # Persist the expectation before querying, including on timeout.
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("""SELECT 1 FROM local_profiles WHERE profile=?
                        UNION ALL SELECT 1 FROM local_ag_profiles WHERE profile=?""",
                        (profile, profile)).fetchone():
                    return dict(ok=False, error="invalid_profile")
                db.execute("INSERT INTO local_profiles VALUES(?,NULL,?)", (profile, expected))
        else:
            row = _binding(db, profile)
            if not row:
                return dict(ok=False, error="invalid_profile")
            if row[0]:
                return _bound_profiles(db, home, state, row[0], requested=profile)
            if row[2] != "codex":
                return dict(ok=False, error="invalid_profile")
            expected = row[1]
            directory = profile_home(state, profile)
        return _query(db, home, "codex", expected=expected, profile=profile, directory=directory,
                      pending=True)
    except CodexProfileError as exc:
        return dict(ok=False, error=exc.code)


def _bound_profiles(db, home, state, aid, *, requested=None, automatic=False, handles=None):
    """Retry an expired connection only through another *bound* login for the same ID."""
    if local.profile_paused(db, aid):
        return dict(ok=False, error="profile_paused")
    account = db.execute("SELECT platform FROM local_accounts WHERE id=?", (aid,)).fetchone()
    if not account or account[0] not in PLATFORMS:
        return dict(ok=False, error="invalid_profile")
    platform = account[0]
    if handles is None:
        handles = [p["profile"] for p in local.profiles(db)
                   if p["id"] == aid and p.get("platform", "codex") == platform]
    if not handles or (requested and requested not in handles):
        return dict(ok=False, error="invalid_profile")
    if requested:
        handles.sort(key=lambda p: p != requested)
    started = time.monotonic()
    with _slot(db, platform, aid, automatic=automatic) as granted:
        if not granted:
            return dict(ok=False, error="refresh_in_progress")
        reply = dict(ok=False, error="invalid_profile")
        for handle in handles:
            if (time.monotonic() - started >= 20
                    or (automatic and not local.setting(db, "auto"))):
                break
            if local.profile_paused(db, aid):
                return dict(ok=False, error="profile_paused")
            if _binding(db, handle) != (aid, None, platform):
                continue
            try:
                directory = (profile_home if platform == "codex" else agy_home)(state, handle)
                reply = _fetch(db, home, platform, profile=handle, directory=directory, expected=aid)
            except CodexProfileError as exc:
                reply = dict(ok=False, error=exc.code)
            if reply.get("error") != "profile_paused":
                with db:
                    local.profile_status(db, handle, reply.get("error"), int(time.time()))
            if reply.get("error") not in _LOGIN_ERRORS:
                break  # Do not fan out service failures or timeouts to other profiles.
        return reply


def _observe(home, platform, limits):
    result, error = _read(home, platform, limits=limits)
    if limits and error and error not in ("account_changed", "no_account"):
        # An offline quota service need not prevent local identity checks.
        result, _ = _read(home, platform, limits=False)
    return result, error, int(time.time())


def _due(db, now, key, period):
    last = local.setting(db, key)
    return not last or now < last or now-last >= period


def _visible(db, now):
    # Ignore heartbeat timestamps. Only identity, subscription state or
    # actual quota writes warrant a new report when live refresh is off.
    ag_active = frozenset((src, aid) for src, aid in db.execute(
        "SELECT source,aid FROM agy_live WHERE observed BETWEEN ? AND ? AND aid<>''",
        (now - ag.FRESH, now)))
    accounts = frozenset(tuple(r) for r in db.execute("""SELECT a.id,a.platform,a.created,a.plan,s.value
        FROM local_accounts a LEFT JOIN local_settings s ON s.key='reserved:'||a.id"""))
    return timeline.active_id(db, now), ag_active, accounts


def _live_window(platform, key, at, pct, end, source, born, now):
    duration = 30*86400 if key == "30d" else 7*86400 if key.endswith("weekly") else 18000
    if (source in local.READING_SOURCES[platform] and type(at) is int and max(1, born) <= at <= now
            and type(end) is int and now < end <= at + duration + 120
            and type(pct) in (int, float) and 0 <= pct <= 100):
        return dict(key=key, remaining=pct, observedAt=at, resetAt=end)


def _summary(db, visible, now):
    """Return only current, unambiguous account windows, with no history or labels."""
    from account_antigravity import WINDOWS
    current, ag_sources, accounts = visible
    ag_ids = {aid for _, aid in ag_sources}
    ag_current = next(iter(ag_ids)) if len(ag_ids) == 1 else None
    confirmed = {(aid, platform): born for aid, platform, born, _, reserved in accounts
                 if reserved != 1 and type(born) is int and born >= 0}
    result = []
    for platform, aid, keys in (("codex", current, ("weekly", "short", "30d")),
                                ("antigravity", ag_current, WINDOWS)):
        if not isinstance(aid, str) or not ID.fullmatch(aid) or (aid, platform) not in confirmed:
            continue
        for key in keys:
            # The primary key ends in observed. Never fall back to an older,
            # still-live value if the newest sample has an unknown deadline,
            # a future timestamp or an untrusted source.
            row = db.execute("""SELECT observed,remaining,deadline,source FROM local_readings
                WHERE id=? AND pool=? ORDER BY observed DESC LIMIT 1""", (aid, key)).fetchone()
            if not row:
                continue
            window = _live_window(platform, key, *row, confirmed[aid, platform], now)
            if window:
                result.append(dict(id=aid, platform=platform, **window))
    return result


def current_summary(db):
    """A manual desktop report can update the tray without another CLI poll."""
    stamp = int(time.time())
    if db.in_transaction:
        return _summary(db, _visible(db, stamp), stamp)
    with db:
        db.execute("BEGIN")
        return _summary(db, _visible(db, stamp), stamp)


def _preview_plan(platform, plan):
    # Imported plan text may contain an organization, address or other free text.
    if not isinstance(plan, str) or not plan.isascii():
        return ""
    name = plan.strip()
    key = name.lower()
    if platform == "codex":
        known = key == "pro 100" or (key in codex._PLANS and key != "unknown")
    else:
        known = key in {"free", "plus", "pro", "ultra", "standard", "premium", "enterprise",
                        "google ai free", "google ai plus", "google ai pro", "google ai ultra",
                        "google one ai premium"}
    return name if known else ""


def _quick_preview(db, home, visible, now):
    """Small, read-only projection of the heartbeat's existing ledger snapshot."""
    from account_antigravity import WINDOWS, _source_id
    current, ag_sources, accounts = visible
    # Match the source digests already used by quota_local_agy, without opening
    # any directories. Unknown or disagreeing roots cannot select an account.
    cli = _source_id(str(home / ".gemini" / "antigravity-cli"))
    known = {cli, *(_source_id(str(home / ".gemini" / root)) for root in ag.IDE_ROOTS)}
    ag_ids = {aid for src, aid in ag_sources if src in known}
    ag_current = next(iter(ag_ids)) if len(ag_ids) == 1 else None
    bound = {}
    for profile in local.profiles(db):
        if profile["id"] and not profile.get("expected"):
            bound.setdefault((profile.get("platform", "codex"), profile["id"]), profile)
    rows, created = {}, {}
    for aid, platform, born, plan, reserved in accounts:
        if (reserved == 1 or platform not in PLATFORMS or not isinstance(aid, str)
                or not ID.fullmatch(aid) or type(born) is not int or not 0 <= born <= now):
            continue
        is_codex = platform == "codex"
        active = aid == (current if is_codex else ag_current)
        connection = bound.get((platform, aid))
        rows[aid] = dict(id=aid, platform=platform, plan=_preview_plan(platform, plan),
                         active=active, cliActive=active and (is_codex or (cli, aid) in ag_sources),
                         connected=bool(connection and not connection.get("paused")), windows=[])
        if connection and connection.get("paused"):
            rows[aid]["profilePaused"] = True
        elif connection and connection.get("error"):
            rows[aid]["profileError"] = connection["error"]
        created[aid] = born
    if not rows:
        return dict(now=now, accounts=[])

    # One indexed last-row lookup per account/window, in a single query.
    # Pick the newest row *before* validation, even for a future observation:
    # a broken/expired latest sample must not resurrect an older balance.
    pools = [("codex", k) for k in ("weekly", "short", "30d")]
    pools.extend(("antigravity", k) for k in WINDOWS)
    placeholders = ",".join("(?,?)" for _ in pools)
    latest = db.execute(f"""WITH pools(platform,pool) AS (VALUES {placeholders})
        SELECT a.id,p.pool,r.observed,r.remaining,r.deadline,r.source
        FROM local_accounts a CROSS JOIN pools p CROSS JOIN local_readings r
        WHERE p.platform=a.platform AND r.id=a.id AND r.pool=p.pool AND r.observed=(
            SELECT observed FROM local_readings WHERE id=a.id AND pool=p.pool
            ORDER BY observed DESC LIMIT 1)""", [v for pair in pools for v in pair])
    for aid, key, at, pct, end, source in latest:
        row = rows.get(aid)
        if not row:
            continue
        window = _live_window(row["platform"], key, at, pct, end, source, created[aid], now)
        if window:
            row["windows"].append(dict(window, source=source))
    return dict(now=now, accounts=[rows[aid] for aid in sorted(rows)])


def _poll(db, home, state, core, now):
    with local.watch_readings(db) as changed:
        reply = _poll_accounts(db, home, state, core, now)
    if changed:
        reply["changed"] = True
    return reply


def _poll_accounts(db, home, state, core, now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not _due(db, now, "last_poll", POLL_INTERVAL):
            return dict(ok=True, skipped=True)
        previous = _visible(db, now)
        local.set_value(db, "last_poll", now)
        automatic = bool(local.setting(db, "auto"))
        # Respect the previous version's last global attempt on the first run.
        # After that, a delayed Codex read must not shift Antigravity's clock.
        due = set()
        if automatic:
            for platform in PLATFORMS:
                key = "default-refresh:" + platform
                if local.setting(db, key, -1) < 0:
                    local.set_value(db, key, local.setting(db, "last_refresh"))
                if _due(db, now, key, AUTO_INTERVAL):
                    due.add(platform)
    active = {}
    refreshed = 0
    with ExitStack() as slots:
        fetch = {p: p in due and slots.enter_context(_slot(db, p, automatic=True, default=True))
                 for p in PLATFORMS}
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {p: pool.submit(_observe, home, p, fetch[p]) for p in PLATFORMS}
            replies = {p: f.result() for p, f in futures.items()}
        with db:
            for p, (result, error, stamp) in replies.items():
                if not result:
                    _current(db, home, p, stamp, None)
                    continue
                reply = _accept(db, home, p, result, stamp, identity_only=not fetch[p] or bool(error),
                                pending=fetch[p])
                if reply.get("id"):
                    active[p] = reply["id"]
                    if fetch[p] and not reply.get("count"):
                        local.set_value(db, "queried:" + reply["id"], now)
                refreshed += int(bool(reply.get("count")))
            local.capture_native(db, home, int(time.time()))
    # A recent or overlapping explicit refresh on this platform means we
    # first needed identity only. A different account may still be due.
    for platform, aid in active.items():
        if platform in due and not fetch[platform]:
            with _slot(db, platform, aid, automatic=True, default=True) as granted:
                if granted:
                    reply = _fetch(db, home, platform, expected=aid)
                    refreshed += int(bool(reply.get("count")))
    # Save local reset evidence before a later session update overwrites it.
    if core is not None:
        try:
            import account_usage as usage
            stamp = int(time.time())
            _, hints, _ = usage.tokei_events(core, stamp-600, stamp, [], hints_only=True)
            if hints:
                with db:
                    local.capture_codex(db, timeline.index(db, stamp), local._codex_accounts(db), hints, stamp)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass  # The full account refresh retries the same signed-in interval.
    if automatic:
        # Spread a large set across ticks. A single account is never polled
        # twice because of a repeated sign-in or a matching default profile.
        grouped = {}
        for p in local.profiles(db):
            if p["id"] and not p.get("paused"):
                grouped.setdefault((p.get("platform", "codex"), p["id"]), []).append(p["profile"])
        # Oldest attempts first so one slow login cannot starve another client.
        for platform, aid in sorted(grouped, key=lambda key: local.setting(db, "queried:" + key[1])):
            if not local.setting(db, "auto"):
                break
            if aid == active.get(platform) or not _due(db, now, "queried:" + aid, AUTO_INTERVAL):
                continue
            reply = _bound_profiles(db, home, state, aid, automatic=True, handles=grouped[platform, aid])
            refreshed += int(bool(reply.get("count")))
            if time.time()-now > 24:
                break
    stamp = int(time.time())
    with db:
        db.execute("BEGIN")
        visible = _visible(db, stamp)
        reply = dict(ok=True, updated=refreshed, observed=len(active),
                     changed=previous != visible, summary=_summary(db, visible, stamp))
        try:
            reply["quick"] = _quick_preview(db, home, visible, stamp)
        except (sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
            pass  # The full local report can still populate the panel.
        return reply


def dispatch(home, state, args, *, core=None):
    if not isinstance(args, (list, tuple)) or not all(isinstance(arg, str) for arg in args):
        return dict(ok=False, error="invalid_argument")
    if not state or not args or "--local-only" in args or "--dry-run" in args:
        return dict(ok=False, error="desktop_only")
    # Strict allowlist. The old bridge and an arbitrary filesystem path cannot
    # be requested by a webview or by a stale action in a different window.
    name = args[0]
    if name in ("recover", "recover-startup"):
        import quota_cockpit as recovery
        if name == "recover-startup" and len(args) == 1:
            action = "startup"
        elif name == "recover" and len(args) == 2 and args[1] in recovery.OPERATIONS:
            action = args[1]
        else:
            return dict(ok=False, error="invalid_argument")
        try:
            return recovery.run(home, state, core, action, int(time.time()))
        except TimeoutError:
            return dict(ok=False, error="busy")
        except sqlite3.Error as exc:
            return dict(ok=False, error="busy" if recovery._error(exc) == "busy" else "storage")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return dict(ok=False, error="storage")
    if name in ("reserve", "sign-in", "cancel-login"):
        from quota_signup import dispatch as signup
        try:
            return signup(home, state, args)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RuntimeError):
            return dict(ok=False, error="storage")
    allowed = ((len(args)==1 and name in ("initialize","poll","cache"))
               or (len(args)==2 and name=="auto" and args[1] in ("on","off"))
               or (len(args)==4 and name=="profile-state" and args[1] in PLATFORMS
                   and ID.fullmatch(args[2]) and args[3] in ("pause","resume"))
               or (len(args)==2 and name=="profile" and ID.fullmatch(args[1]))
               or (len(args)==2 and name in ("direct","join-current") and args[1] in PLATFORMS)
               or (len(args)==3 and name in ("refresh-current","join-current")
                   and args[1] in PLATFORMS and ID.fullmatch(args[2]))
               or (name=="login-confirmed" and len(args) in (2,3) and args[1]=="codex"
                   and (len(args)==2 or ID.fullmatch(args[2]))))
    if not allowed:
        return dict(ok=False, error="invalid_argument")
    if name == "login-confirmed":
        import secrets
        return dispatch(home, state, ["sign-in", "codex", secrets.token_hex(16), *args[2:]], core=core)
    now = int(time.time())
    try:
        with local.ledger(home, state, now) as db:
            if name == "poll":
                result = _poll(db, home, state, core, now)
                if local.setting(db, "cockpit:startup"):
                    result["recoverOnOpen"] = True
                return result
            if name in ("initialize","cache"):
                local.capture_native(db, home, now)
                summary = local.info(db)
                return dict(ok=True, updated=summary["count"], total=summary["count"], standalone=summary)
            if name == "auto":
                local.set_value(db, "auto", args[1]=="on")
                if args[1] == "on":
                    local.set_value(db, "last_poll", 0)
                return dict(ok=True, autoRefresh=args[1]=="on")
            if name == "profile":
                return _profile(db, home, state, args[1])
            if name == "profile-state":
                return _set_profile_state(db, *args[1:])
            result = _query(db, home, args[1], expected=args[2] if len(args)==3 else None,
                            identity_only=name=="join-current")
            if name == "refresh-current" and result.get("error") == "no_account":
                handles = [p["profile"] for p in local.profiles(db)
                           if p["id"] == args[2] and not p.get("paused")
                           and p.get("platform", "codex") == args[1]]
                if handles:
                    return _bound_profiles(db, home, state, args[2], handles=handles)
            return result
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, RuntimeError):
        return dict(ok=False, error="storage")
