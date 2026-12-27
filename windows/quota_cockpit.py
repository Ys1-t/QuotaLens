"""Optional gap repair. No credentials, API calls, or writes to Cockpit.

The desktop passes an action, never a filename or account ID. A preview runs
all the same matching and conflict checks on an isolated copy. A real import
is recomputed under one SQLite transaction so stale previews cannot overwrite
a native observation or another import.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3

import quota_local as local
from quota_store import PLATFORMS, public_id, timestamp
from quota_cockpit_points import CockpitPointsError, _prepare, _uri

OPERATIONS = ("preview", "apply", "on", "off")
AUTO = "cockpit:startup"
_MAX_ACCOUNTS = 5000
_CODES = {"busy", "unsafe", "invalid", "limit", "links", "native"}
_FIELDS = ("readings", "requests", "owners", "conflicts", "existing")
_FAILURES = (sqlite3.Error, OSError, ValueError, KeyError, IndexError, AttributeError,
             TypeError, OverflowError, RuntimeError, CockpitPointsError)


def _manifest(home, platform, now):
    """Read only source account summaries. A broken primary is not a fallback."""
    for root in (home / ".cockpit_tools", home / ".antigravity_cockpit"):
        # On Windows Cockpit creates a directory junction between the two
        # supported names. Never traverse it. Open the regular directory
        # directly only for that exact same-profile alias.
        if os.name == "nt" and getattr(root, "is_junction", lambda: False)():
            target = Path(os.readlink(root).removeprefix("\\\\?\\"))
            if root == home / ".cockpit_tools" and target == home / ".antigravity_cockpit":
                continue
            raise CockpitPointsError("unsafe")
        uri = _uri(home, root, platform + "_accounts.sqlite")
        if not uri:
            continue
        with closing(sqlite3.connect(uri, uri=True, timeout=.35)) as db:
            _prepare(db, "summaries", {"account_id", "email", "plan_type", "created_at"})
            columns = {r[1] for r in db.execute("PRAGMA table_xinfo(summaries)") if r[6] == 0}
            where = " WHERE source=0" if "source" in columns else ""
            rows = []
            for i, (uid, email, plan, born) in enumerate(db.execute(
                    "SELECT account_id,email,plan_type,created_at FROM summaries" + where)):
                if i >= _MAX_ACCOUNTS:
                    raise CockpitPointsError("limit")
                if not isinstance(uid, str) or not 0 < len(uid) <= 255 or not uid.isprintable() or uid != uid.strip():
                    continue
                if not isinstance(plan, str):
                    plan = ""
                if plan.casefold().replace("_", "") == "apikey":
                    continue
                created = timestamp(born)
                if not created or created > now:
                    continue
                rows.append((uid, local._address(platform, email), local._plan(platform, plan), created))
            return root, rows
    return None, []


def _match(db, platform, rows):
    """Keep the ID and birth of migrated accounts. Never match a masked label."""
    from quota_timeline import ownertag
    from quota_clients import _key
    targets = {}
    addresses = defaultdict(list)
    for aid, born, address, plan, imported, tag, pending in db.execute("""
        SELECT a.id,a.created,a.address,a.plan,a.imported,a.owner,s.value
          FROM local_accounts a LEFT JOIN local_settings s ON s.key='reserved:'||a.id
         WHERE a.platform=?""", (platform,)):
        targets[aid] = born, address, plan, imported, tag, pending
        if address:
            addresses[address].append(aid)
    by_id = Counter(uid for uid, *_ in rows)
    by_email = Counter(address for _, address, *_ in rows if address)
    ids, created = {}, {}
    for uid, email, plan, birth in rows:
        if by_id[uid] != 1:
            continue
        aid = public_id(platform, uid)
        if aid in targets:
            born, address, _, imported, tag, pending = targets[aid]
            if (pending or not imported or born != birth or (address and email != address)
                    or tag is not None and tag != ownertag(uid, birth)):
                continue
        elif email and by_email[email] == 1 and len(addresses[email]) == 1:
            # A locally verified independent login has no Cockpit ID. Do not
            # relink an old imported ID if a third-party profile was recreated.
            aid = addresses[email][0]
            born, _, local_plan, imported, tag, pending = targets[aid]
            if pending or imported or tag or not re.fullmatch("[a-f0-9]{16}", aid):
                continue
            if platform == "codex":
                if plan == "套餐未知" or _key(plan) != _key(local_plan):
                    continue
                # Shared/team workspace labels are not unique account evidence.
                if _key(plan) not in {"free", "go", "plus", "pro", "prolite"}:
                    continue
            elif "套餐未知" not in (plan, local_plan) and plan.casefold() != local_plan.casefold():
                continue
        else:
            continue
        ids[uid], created[uid] = aid, birth
    return ids, created


def _error(exc):
    code = getattr(exc, "code", None)
    if code in _CODES:
        return code
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return "busy"
        if code in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
            return "limit"
    return "invalid"


def _part(db, out, operation):
    """One absent or locked history file never discards the other sources."""
    db.execute("SAVEPOINT cockpit_part")
    try:
        changes = operation()
    except Exception as exc:
        db.execute("ROLLBACK TO cockpit_part")
        if not isinstance(exc, _FAILURES) and getattr(exc, "code", None) not in _CODES:
            raise
        code = _error(exc)
        if code not in out["issues"]:
            out["issues"].append(code)
    else:
        for key in _FIELDS:
            out[key] += changes.get(key, 0)
    finally:
        db.execute("RELEASE cockpit_part")


def _accounts(ids, quotas, ownership):
    """Join only confirmed local IDs. Unassigned requests stay at platform level."""
    result = []
    for aid in set(ids.values()):
        q, o = quotas.get(aid, {}), ownership.get("byAccount", {}).get(aid, {})
        times = [r[k] for r in (q, o) for k in ("first", "last") if r.get(k)]
        result.append(dict(id=aid, readings=q.get("readings", 0), owners=o.get("owners", 0),
                           tokens=o.get("tokens", 0), existing=q.get("existing", 0), conflicts=q.get("conflicts", 0),
                           first=min(times, default=None), last=max(times, default=None),
                           pools=q.get("pools", {})))
    return sorted(result, key=lambda r: (-(r["readings"] + r["owners"]), r["id"]))


def _platform(db, home, state, core, platform, since, now):
    import quota_cockpit_points as points
    import quota_cockpit_usage as usage
    row = dict(platform=platform, found=False, matched=0, unmatched=0, issues=[], accounts=[], revoked=0,
               **dict.fromkeys(_FIELDS, 0))
    try:
        root, rows = _manifest(home, platform, now)
        if not root:
            return row
        row["found"] = True
        ids, birth = _match(db, platform, rows)
        row.update(matched=len(ids), unmatched=len(rows) - len(ids))
    except _FAILURES as exc:
        row["issues"].append(_error(exc))
        return row
    if not ids:
        return row

    quotas, attribution = {}, {}

    def quota():
        result = points.backfill(db, home, root, platform, ids, since, now, created=birth, details=quotas)
        return {"readings": result["added"], "conflicts": result["conflicts"], "existing": result["existing"]}

    _part(db, row, quota)
    if platform == "codex":
        import account_usage
        import quota_cockpit_codex as codex
        events = None

        def requests():
            nonlocal events
            source = codex.read_events(home, root, since, now)
            rejected = set()
            stats = usage.codex_requests(db, core, source, since, now, rejected=rejected)
            events = [e for i, e in enumerate(source) if i not in rejected] if rejected else source
            if not source:
                row["noCodexRequests"] = True
            return stats

        def owners():
            links, invalid = account_usage.read_links(state, now)
            if invalid:
                raise CockpitPointsError("links")
            r = codex.backfill(db, home, root, ids, since, now, links=links, events=events,
                               created=birth, details=attribution)
            return dict(owners=r["added"], conflicts=r["conflicts"])

        _part(db, row, requests)
        if events is not None:
            # Even after rotation, late switch records can invalidate old evidence.
            _part(db, row, owners)
    else:
        import quota_cockpit_agy as agy
        ledgers = None

        def requests():
            nonlocal ledgers
            stats, ledgers = usage.agy_requests(db, home, root, since, now)
            return stats

        def owners():
            r = agy.backfill(db, home, root, ids, since, now, ledgers=ledgers, created=birth,
                             details=attribution)
            return dict(owners=r["added"], conflicts=r["conflicts"])

        _part(db, row, requests)
        _part(db, row, owners)
    row.update(accounts=_accounts(ids, quotas, attribution), reason=attribution.get("reason"),
               revoked=attribution.get("revoked", 0))
    return row


def history(db):
    receipt = None
    changed_at = local.setting(db, "cockpit:change")
    if changed_at:
        receipt = dict(at=changed_at, automatic=bool(local.setting(db, "cockpit:change:auto")),
                       **{k: local.setting(db, "cockpit:change:" + k)
                          for k in ("readings", "requests", "owners", "revoked", "tokens")})
    return {"lastChange": receipt, "automatic": bool(local.setting(db, AUTO)),
            "lastRun": local.setting(db, "cockpit:run") or None,
            "lastAdded": local.setting(db, "cockpit:added"),
            "lastIssues": local.setting(db, "cockpit:issues")}


def run(home, state, core, action, now):
    if action not in (*OPERATIONS, "startup"):
        return dict(ok=False, error="invalid_argument")
    preview = action == "preview"
    with local.ledger(home, state, now, transient=preview) as db:
        db.execute("BEGIN IMMEDIATE")
        if action in ("on", "off"):
            local.set_value(db, AUTO, int(action == "on"))
            return dict(ok=True, recovery=history(db))
        if action == "startup" and not local.setting(db, AUTO):
            return dict(ok=True, skipped=True)
        # Revisit the bounded window, not just entries newer than the last
        # import. Cockpit can publish a missing request well after it occurred.
        since = max(1, now - local.LIMIT, local.setting(db, "initialized"))
        rows = [_platform(db, home, state, core, p, since, now) for p in PLATFORMS]
        totals = {k: sum(r[k] for r in rows) for k in ("readings", "requests", "owners", "revoked")}
        totals["tokens"] = sum(a["tokens"] for row in rows for a in row["accounts"])
        added = totals["readings"] + totals["requests"] + totals["owners"]
        changed = bool(added or totals["revoked"])
        errors = sum(len(r["issues"]) for r in rows)
        if not preview:
            local.set_value(db, "cockpit:run", now)
            local.set_value(db, "cockpit:added", added)
            local.set_value(db, "cockpit:issues", errors)
            if changed:
                # Keep the last real repair through subsequent empty startup scans.
                local.set_value(db, "cockpit:change", now)
                local.set_value(db, "cockpit:change:auto", int(action == "startup"))
                for key, value in totals.items():
                    local.set_value(db, "cockpit:change:" + key, value)
        return dict(ok=True, changed=not preview and changed,
                    recovery=dict(**history(db), since=since, until=now, platforms=rows,
                                  added=added, revoked=totals["revoked"], applied=not preview))
