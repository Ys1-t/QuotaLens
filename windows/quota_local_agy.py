"""Standalone Antigravity observations and source-specific identity intervals.

Only migrate() examines the old account index. All writes use the caller's
transaction. The ledger keeps masked labels and digests, never paths or mail.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import account_antigravity as ag, quota_local as local, quota_store as legacy
else:
    import account_antigravity as ag
    import quota_local as local
    import quota_store as legacy


PLATFORM = "antigravity"
IDE_ROOTS = ("antigravity", "antigravity-ide")
FRESH = 180
_ID = re.compile("[0-9a-f]{16}")
_HASH = re.compile("[0-9a-f]{64}")


def initialize(db: sqlite3.Connection) -> None:
    # Avoid executescript: it can commit the enclosing migration prematurely.
    db.execute("""CREATE TABLE IF NOT EXISTS agy_ownership (
        event TEXT NOT NULL, at INTEGER NOT NULL, owner TEXT NOT NULL, canonical TEXT NOT NULL,
        PRIMARY KEY(event,at)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS agy_bindings (
        source TEXT NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL, aid TEXT NOT NULL,
        PRIMARY KEY(source,start,aid)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS agy_live (
        source TEXT PRIMARY KEY, start INTEGER NOT NULL, previous INTEGER NOT NULL,
        observed INTEGER NOT NULL, aid TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS agy_refs (
        aid TEXT PRIMARY KEY, ref TEXT NOT NULL, observed INTEGER NOT NULL)""")


@contextmanager
def _optional(warnings: list[str], message: str):
    """Retry temporary locks. Unusable legacy inputs cannot block a fresh install."""
    try:
        yield
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and any(
                word in str(exc).casefold() for word in ("locked", "busy", "shared-memory")):
            raise
        warnings.append(message)


def _old_owners(path: Path, now: int):
    if not path.is_file() or path.is_symlink():
        return
    with closing(ag._db(path)) as old:
        for event, at, owner, alias in old.execute(
                "SELECT event,at,owner,canonical FROM ownership WHERE at BETWEEN ? AND ?",
                (now - ag.RETENTION, now)):
            if (type(at) is int and isinstance(event, str) and _HASH.fullmatch(event)
                    and isinstance(owner, str) and (not owner or _ID.fullmatch(owner))
                    and isinstance(alias, str) and (not alias or _HASH.fullmatch(alias))):
                yield event, at, owner, alias


def _span(db, source: str, start: int, stop: int, aid: str) -> None:
    if start < stop:
        db.execute("""INSERT INTO agy_bindings VALUES(?,?,?,?)
            ON CONFLICT(source,start,aid) DO UPDATE SET stop=max(stop,excluded.stop)""",
                   (source, start, stop, aid))


def migrate(db: sqlite3.Connection, home: Path, state: Path, now: int) -> list[str]:
    warnings = []
    root = home / ".cockpit_tools"
    if not (root / "antigravity_accounts.sqlite").is_file() and not (root / "platform-quota-history-v1.sqlite").is_file():
        root = home / ".antigravity_cockpit"
    accounts, emails, created = {}, {}, {}
    history = defaultdict(lambda: defaultdict(dict))
    cutoff = now - ag.RETENTION
    if (root / "antigravity_accounts.sqlite").is_file():
        with _optional(warnings, "部分 Antigravity 账号摘要未能导入。"):
            ag._summaries(root, accounts, emails, created)
    catalog = legacy.summaries(home, PLATFORM)
    for entry in catalog.values():
        uid = entry["uid"]
        accounts.setdefault(uid, ag._account(uid, entry["email"], entry["plan"], False))
        created[uid] = entry["created"]
    with _optional(warnings, "部分 Antigravity 额度历史未能导入。"):
        ag._observations(root, accounts, created, cutoff, now, history, preserve_history=True)
    addresses = {uid: email for email, uid in emails.items() if uid}
    for uid, account in accounts.items():
        aid = account["id"]
        entry = catalog.get(aid, {})
        born = created[uid]
        if (type(born) is not int or not 0 <= born <= now
                or account["plan"].casefold().replace("_", "") == "apikey"):
            continue
        local.register(db, PLATFORM, aid=aid, label=account["label"], plan=account["plan"],
                       created=born, email=entry.get("email", addresses.get(uid, "")),
                       until=entry.get("until"), imported=True)
        for key, series in history[uid].items():
            for at, (pct, reset) in series.items():
                # _observations already selects only the newest row when a
                # pool has no readings within retention. Keep that expired
                # snapshot with its real timestamp for offline inspection.
                if born <= at <= now:
                    local.put(db, aid, key, at, pct, reset, "imported")

    spans = {}
    with _optional(warnings, "部分 Antigravity 账号绑定未能导入。"):
        spans = ag._bindings(root, created, accounts)
    for path, intervals in spans.items():
        source = ag._source_id(path)
        for start, stop, uid in intervals:
            # Include conflict markers but never extend old open-ended bindings.
            aid = legacy.public_id(PLATFORM, uid) if uid else ""
            _span(db, source, max(start, cutoff), min(stop, now), aid)

    saved = []
    with _optional(warnings, "部分 Antigravity 独立额度记录未能导入。"):
        saved = legacy.saved(state, PLATFORM, now)
    known = {r["id"]: r for r in local.records(db, PLATFORM)}
    for aid, label, plan, born, direct, key, at, pct, end, source in saved:
        if (not isinstance(aid, str) or not _ID.fullmatch(aid) or type(born) is not int
                or type(at) is not int or not 0 <= born <= at <= now or key not in ag.WINDOWS
                or source not in {"agy-cli", "cockpit-cache", "cockpit-live"}):
            continue
        plan = ag._plan(plan)
        prior = known.get(aid)
        if prior and (prior["created"] != born or
                      prior["plan"] != plan and "套餐未知" not in (prior["plan"], plan)):
            continue
        if not prior:
            local.register(db, PLATFORM, aid=aid, label=label, plan=plan, created=born, imported=not direct)
            known[aid] = dict(created=born, plan=plan)
        local.put(db, aid, key, at, pct, end, "agy-cli" if source == "agy-cli" else "imported")
    with _optional(warnings, "部分 Antigravity 用量归属记录未能导入。"):
        db.executemany("INSERT OR IGNORE INTO agy_ownership VALUES(?,?,?,?)",
                       _old_owners(state / ag.OWNER_DB, now))
    return warnings


def _record(db, home: Path, root: str, now: int, aid: str | None) -> None:
    """Extend a confirmed run only between adjacent readings of the same root."""
    source = ag._source_id(str(home / ".gemini" / root))
    previous = db.execute("SELECT start,previous,observed,aid FROM agy_live WHERE source=?",
                          (source,)).fetchone()
    aid = aid or ""
    start = prior = now
    if previous:
        first, penultimate, last, owner = previous
        if now < last or (now == last and owner == aid):
            return
        if now == last:
            # Contradictory evidence in one second also cancels the interval
            # which just depended on that reading. Never guess a tie-breaker.
            _span(db, source, penultimate, now, "")
            aid = ""
        elif aid and aid == owner and now - last <= FRESH:
            start, prior = first, last
            _span(db, source, start, now, aid)
    elif not aid:
        return
    db.execute("INSERT OR REPLACE INTO agy_live VALUES(?,?,?,?,?)", (source, start, prior, now, aid))


def sample(db: sqlite3.Connection, home: Path, now: int, aid: str | None) -> None:
    """The official CLI identifies only the default CLI conversation directory."""
    if aid and not any(row["id"] == aid and row["created"] <= now for row in local.records(db, PLATFORM)):
        aid = None
    _record(db, home, "antigravity-cli", now, aid)


def _snapshots(record: dict):
    if isinstance(record.get("entries"), list):
        for item in record["entries"]:
            if isinstance(item, dict):
                yield item.get("quota")
    else:
        yield record
    if isinstance(record.get("accounts"), list):
        yield from record["accounts"]


def capture(db: sqlite3.Connection, home: Path, now: int) -> list[str]:
    """Ingest original observation times, separate from the IDE identity clock."""
    warnings = []
    snapshots, evidence = [], {}
    for root in (home / ".tokei-accounts", home / ".tokei"):
        provider = root / "provider_quota_cache.json"
        if provider.is_file():
            with _optional(warnings, "Antigravity 本机额度快照暂不可用。"):
                providers = ag._json(provider).get("providers", {})
                record = providers.get(PLATFORM, {}).get("quota", {})
                native = root.name == ".tokei-accounts"
                if native and isinstance(record.get("agevidence"), dict):
                    evidence = record["agevidence"]
                snapshots.extend((q, native) for q in _snapshots(record)
                                 if isinstance(q, dict) and q.get("available") is True)
        cache = root / "antigravity_accounts_cache.json"
        if cache.is_file():
            with _optional(warnings, "Antigravity 本机历史快照暂不可用。"):
                for email, row in ag._json(cache).get("accounts", {}).items():
                    if isinstance(row, dict) and email.casefold() == str(row.get("account")).strip().casefold():
                        snapshots.append((dict(row, stale=True), False))

    # Only a verified CLI response may confirm an explicitly reserved address.
    # identify() clears its pending flag, so filter before calling it, under
    # the same writer lock as a concurrent registration. Historical imports
    # and previously verified identities still accept original snapshot times.
    pending = set()
    if snapshots:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        pending = {address for address, in db.execute("""
            SELECT a.address FROM local_accounts a JOIN local_settings s ON s.key='reserved:'||a.id
            WHERE a.platform=? AND s.value=1 AND a.address IS NOT NULL""", (PLATFORM,))}
    refs, seen, identified, observed_refs = {}, set(), {}, {}
    for q, native in snapshots:
        email, at = q.get("account"), q.get("updated")
        if (not isinstance(email, str) or not ag._number(at)
                or not max(1, now - ag.RETENTION) <= at <= now):
            continue
        at = int(at)
        email = email.strip().casefold()
        if pending and local._address(PLATFORM, email) in pending:
            continue
        ref = ag._digest("antigravity-account\0" + email)
        if q.get("account_id") not in (None, ref):
            continue
        # The provider, account cache and stock installation often repeat
        # the same account. Reuse its verified identity only in this writer
        # transaction. Each original reading still retains its own clock.
        plan = q.get("plan")
        identity = ref, plan if isinstance(plan, str) else None
        if identity not in identified:
            identified[identity] = local.identify(db, PLATFORM, email, plan)
        account = identified[identity]
        if not account or at < account["created"]:
            continue
        aid = account["id"]
        if not q.get("stale"):
            if at > observed_refs.get(aid, 0):
                db.execute("""INSERT INTO agy_refs VALUES(?,?,?) ON CONFLICT(aid) DO UPDATE SET
                    ref=excluded.ref, observed=excluded.observed WHERE excluded.observed>agy_refs.observed""",
                           (aid, ref, at))
                observed_refs[aid] = at
            if native:
                refs[ref] = aid if refs.get(ref, aid) == aid else None
        for key, pct, reset in ag._snapshot_points(q):
            stamp = (aid, key, at)
            if stamp not in seen:
                local.put(db, aid, key, at, pct, reset, "antigravity-local")
                seen.add(stamp)

    observed, roots = evidence.get("at"), evidence.get("roots")
    valid = type(observed) is int and 0 <= now - observed <= FRESH and isinstance(roots, dict)
    for root in IDE_ROOTS:
        ref = roots.get(root) if valid else None
        aid = refs.get(ref) if isinstance(ref, str) else None
        _record(db, home, root, observed if valid else now, aid)
    db.execute("DELETE FROM agy_bindings WHERE stop<?", (now - ag.RETENTION,))
    db.execute("DELETE FROM agy_live WHERE observed<?", (now - ag.RETENTION,))
    db.execute("DELETE FROM agy_refs WHERE observed<?", (now - ag.RETENTION,))
    return warnings


def load_context(db: sqlite3.Connection, home: Path, now: int) -> tuple:
    """Shared owner evidence, without decoding quota series for token-only queries."""
    accounts, created = {}, {}
    bindings = defaultdict(list)
    cli = ag._source_id(str(home / ".gemini" / "antigravity-cli"))
    sources = {ag._source_id(str(home / ".gemini" / root)) for root in IDE_ROOTS}
    sources.add(cli)
    live = {source: aid for source, aid in db.execute(
        "SELECT source,aid FROM agy_live WHERE observed BETWEEN ? AND ?", (now - FRESH, now))
        if source in sources and aid}
    active = set(live.values())
    refs = dict(db.execute("SELECT aid,ref FROM agy_refs WHERE observed BETWEEN ? AND ?",
                           (now - ag.RETENTION, now)))
    for record in local.records(db, PLATFORM):
        aid = record["id"]
        created[aid] = record.pop("created")
        record.update(active=aid in active, cliActive=aid == live.get(cli), createdAt=created[aid], windows=[], models=[],
                      basis="本机额度历史 · 已核实的用量")
        if aid in refs and _HASH.fullmatch(refs[aid]):
            record["providerRef"] = refs[aid]
        accounts[aid] = record
    for source, start, stop, aid in db.execute(
            "SELECT source,start,stop,aid FROM agy_bindings WHERE stop>=? AND start<?",
            (now - ag.RETENTION, now)):
        bindings[source].append((start, min(stop, now), aid))
    return accounts, created, bindings


def load(db: sqlite3.Connection, home: Path, now: int) -> tuple:
    accounts, created, bindings = load_context(db, home, now)
    history = defaultdict(lambda: defaultdict(dict))
    origins = defaultdict(dict)
    for aid, key, at, pct, reset, source in local.points(db, PLATFORM, now):
        if (aid in accounts and at >= created[aid] and key in ag.WINDOWS
                and source in {"imported", "agy-cli", "antigravity-local"}):
            history[aid][key][at] = pct, reset
            origins[aid, key][at] = source
    return accounts, created, history, origins, bindings
