"""QuotaLens' own account catalog, quota series and migration boundary.

The public ID remains stable across upgrades so existing local preferences
continue to work. A login match is always exact, never a label or project.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
import hashlib
from pathlib import Path
import re
import sqlite3
import time

from quota_store import COD_KEYS, DAY, PLATFORMS, public_id

NAME = "standalone-v1.sqlite"
LIMIT = 35 * DAY
_COPY_WAIT = 2.0
READING_SOURCES = {
    "codex": frozenset({"imported", "codex-cli", "codex-log"}),
    "antigravity": frozenset({"imported", "agy-cli", "antigravity-local"}),
}
SOURCES = set().union(*READING_SOURCES.values())
# Keep the 2.1 index exclusively Codex. Older binaries ignore this table and
# cannot accidentally send an Antigravity handle to the Codex launcher.
_AG_PROFILES = """CREATE TABLE IF NOT EXISTS local_ag_profiles(
    profile TEXT PRIMARY KEY,account TEXT NOT NULL REFERENCES local_accounts(id))"""
_PROFILE_ERRORS = ("", "no_account", "account_changed", "invalid_profile", "unverified",
                   "identity_mismatch", "unsupported_cli", "isolation_failed", "request_failed",
                   "timeout", "unavailable", "no_limits", "protocol")
_ID = re.compile("[0-9a-f]{16}")
_SCHEMA = (
    "CREATE TABLE local_settings(key TEXT PRIMARY KEY, value INTEGER NOT NULL)",
    """CREATE TABLE local_accounts(
        id TEXT PRIMARY KEY, platform TEXT NOT NULL, label TEXT NOT NULL, plan TEXT NOT NULL,
        created INTEGER NOT NULL, address BLOB, expiry INTEGER, imported INTEGER NOT NULL,
        owner BLOB, CHECK(platform IN ('codex','antigravity')))""",
    "CREATE INDEX local_match ON local_accounts(platform,address)",
    """CREATE TABLE local_readings(
        id TEXT NOT NULL REFERENCES local_accounts(id), pool TEXT NOT NULL,
        observed INTEGER NOT NULL, remaining REAL NOT NULL, deadline INTEGER, source TEXT NOT NULL,
        PRIMARY KEY(id,pool,observed)) WITHOUT ROWID""",
    "CREATE INDEX local_at ON local_readings(observed)",
    "CREATE TABLE local_profiles(profile TEXT PRIMARY KEY, account TEXT, expected TEXT)",
)


def _address(platform, email):
    if not isinstance(email, str):
        return None
    email = email.strip().casefold()
    if not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", email) or not email.isprintable() or len(email) > 254:
        return None
    return hashlib.sha256(("quotalens\0" + platform + "\0" + email).encode()).digest()


def _plan(platform, plan):
    from account_antigravity import _plan as clean
    if not isinstance(plan, str) or plan.casefold() in ("", "unknown"):
        return "套餐未知"
    if platform == "codex":
        from account_usage import PLAN_NAMES
        from quota_clients import _key
        return PLAN_NAMES.get(_key(plan), clean(plan))
    return clean(plan)


def register(db, platform, *, aid, label, plan, created=0, email="", until=None, imported=False, owner=None):
    if platform not in PLATFORMS or not _ID.fullmatch(aid) or type(created) is not int or created < 0:
        raise ValueError("invalid subscription")
    if not isinstance(label, str) or not re.fullmatch(r"[^@\s]{1,3}\*{3}@[\w.-]{1,100}", label):
        label = ("Codex · " if platform == "codex" else "Antigravity ") + aid[:4]
    plan = _plan(platform, plan)
    db.execute("""INSERT INTO local_accounts(id,platform,label,plan,created,address,expiry,imported,owner)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        address=coalesce(local_accounts.address,excluded.address),expiry=coalesce(excluded.expiry,local_accounts.expiry),
        owner=coalesce(local_accounts.owner,excluded.owner),imported=max(local_accounts.imported,excluded.imported),
        plan=CASE WHEN local_accounts.plan='套餐未知' THEN excluded.plan ELSE local_accounts.plan END
        WHERE excluded.platform=local_accounts.platform AND local_accounts.created=excluded.created""",
        (aid, platform, label, plan, created, _address(platform, email),
         until if type(until) is int and 0 < until < 32503680000 else None, int(imported), owner))


_ACCOUNT_SELECT = "SELECT id,label,plan,created,imported,expiry FROM local_accounts WHERE platform=?"


def _record(platform, row):
    aid, label, plan, born, old, expiry = row
    return dict(id=aid, platform=platform, label=label, plan=plan, created=born, imported=bool(old),
                subscriptionUntil=expiry, independent=True)


def records(db, platform):
    return [_record(platform, row) for row in db.execute(_ACCOUNT_SELECT + " ORDER BY rowid", (platform,))]


def _matches_context(db, aid, context):
    """Remember only hashed comparisons provided by the official account response."""
    if context is None:
        return True
    if (not isinstance(context, tuple) or len(context) != 2
            or any(v is not None and (type(v) is not bytes or len(v) != 32) for v in context)):
        return False
    # Lazy, additive schema for v1 ledgers. Missing fields in older CLI builds
    # neither invalidate an existing account nor erase a known comparison.
    db.execute("""CREATE TABLE IF NOT EXISTS local_codex_context (
        id TEXT PRIMARY KEY, workspace BLOB, user BLOB) WITHOUT ROWID""")
    old = db.execute("SELECT workspace,user FROM local_codex_context WHERE id=?", (aid,)).fetchone()
    previous = tuple(old) if old else (None, None)
    if any(a and b and a != b for a, b in zip(previous, context)):
        return False
    merged = tuple(a or b for a, b in zip(previous, context))
    if merged != previous:
        db.execute("INSERT OR REPLACE INTO local_codex_context VALUES(?,?,?)", (aid, *merged))
    return True


def identify(db, platform, email, plan, *, expected=None, context=None):
    """Do not guess between workspaces, including two with matching plans."""
    digest = _address(platform, email)
    if not digest or platform not in PLATFORMS:
        return None
    email = email.strip().casefold()
    from quota_clients import _key, _display
    matches = db.execute("SELECT id,plan FROM local_accounts WHERE platform=? AND address=? LIMIT 2",
                         (platform, digest)).fetchall()
    if len(matches) > 1:
        return None
    shown = _plan(platform, plan)
    if matches:
        aid, existing = matches[0]
        if expected and aid != expected:
            return None
        if platform == "codex" and _key(existing) != _key(shown) and existing != "套餐未知":
            return None
        known = True
    else:
        key = "local:" + email if platform == "antigravity" else "cli:" + email + ":" + _key(plan)
        aid = public_id(platform, key)
        if expected and aid != expected:
            return None
        # A previous version can contain a direct CLI profile with a masked
        # label only. Its deterministic public ID may be re-established here.
        exists = db.execute("SELECT platform,address,created FROM local_accounts WHERE id=?", (aid,)).fetchone()
        if exists and (exists[0] != platform or exists[1] or exists[2] != 0):
            return None
        known = bool(exists)
    if platform == "codex" and not _matches_context(db, aid, context):
        return None
    if not matches:
        display = _display(dict(id=aid, uid=key, platform=platform, email=email, plan=plan, created=0))
        register(db, platform, aid=aid, label=display["label"], plan=display["plan"], email=email)
    elif existing == "套餐未知" and shown != existing:
        db.execute("UPDATE local_accounts SET plan=? WHERE id=?", (shown, aid))
    db.execute("DELETE FROM local_settings WHERE key=? AND value=1", ("reserved:" + aid,))
    row = db.execute(_ACCOUNT_SELECT + " AND id=?", (platform, aid)).fetchone()
    return dict(_record(platform, row), existing=known) if row else None


_reading_watch = ContextVar("quota_reading_watch", default=None)


@contextmanager
def watch_readings(db):
    """Observe actual quota writes during a poll, including native cache imports."""
    changed = set()
    token = _reading_watch.set((db, changed))
    try:
        yield changed
    finally:
        _reading_watch.reset(token)


def put(db, aid, key, at, percent, reset, source):
    """Treat identical cache snapshots as one reading. A replay is never 'now'."""
    from account_antigravity import WINDOWS
    if (not isinstance(aid, str) or not _ID.fullmatch(aid) or not isinstance(source, str)
            or not isinstance(key, str) or key not in COD_KEYS and key not in WINDOWS
            or source not in READING_SOURCES["codex" if key in COD_KEYS else "antigravity"]
            or type(at) is not int or not 0 < at < 32503680000
            or type(percent) not in (int, float) or not 0 <= percent <= 100):
        return False
    # A reported deadline that has passed or exceeds the window is evidence
    # against using the reading. Keep it for the window validator. Dropping
    # it would make the observation look valid for another full cycle.
    if reset is not None and (type(reset) is not int or not 0 < reset < 32503680000):
        return False
    # Within one second an official read wins as a whole, even when the
    # provider omitted the reset. Never attach a log's deadline to that value.
    written = db.execute("""INSERT INTO local_readings VALUES(?,?,?,?,?,?)
        ON CONFLICT(id,pool,observed) DO UPDATE SET remaining=excluded.remaining,
        deadline=excluded.deadline,source=excluded.source
        WHERE (excluded.source IN ('codex-cli','agy-cli')
               OR (local_readings.source NOT IN ('codex-cli','agy-cli')
                   AND (excluded.deadline IS NOT NULL OR local_readings.deadline IS NULL)))
          AND (excluded.remaining<>local_readings.remaining OR excluded.source<>local_readings.source
               OR excluded.deadline IS NOT local_readings.deadline)""",
        (aid, key, at, percent, reset, source))
    watch = _reading_watch.get()
    if written.rowcount > 0 and watch is not None and watch[0] is db:
        watch[1].add(aid)
    return True


def points(db, platform, now):
    """Keep all raw samples on disk, but decode only the visible window and last reading."""
    from account_antigravity import WINDOWS
    pools = sorted(COD_KEYS) if platform == "codex" else WINDOWS
    allowed = READING_SOURCES[platform]
    for aid, born in db.execute("SELECT id,created FROM local_accounts WHERE platform=?", (platform,)):
        if type(born) is not int or not 0 <= born <= now:
            continue
        for pool in pools:
            since = max(born, now - (32 if pool == "30d" else 8) * DAY)
            query = """SELECT id,pool,observed,remaining,deadline,source FROM local_readings
                       WHERE id=? AND pool=?"""
            # Validate the newest row first, just like the tray. Filtering
            # future timestamps in SQL could resurrect an older balance after
            # a clock rollback. Never substitute another source for this row.
            last = db.execute(query+" ORDER BY observed DESC LIMIT 1", (aid, pool)).fetchone()
            if (not last or type(last[2]) is not int or not max(1, born) <= last[2] <= now
                    or type(last[3]) not in (int, float) or not 0 <= last[3] <= 100
                    or last[5] not in allowed):
                continue
            if last[2] > since:
                rows = db.execute(query+" AND observed>=? AND observed<? ORDER BY observed",
                                  (aid, pool, since, last[2]))
                yield from (row for row in rows if row[5] in allowed)
            yield last


def setting(db, key, fallback=0):
    row = db.execute("SELECT value FROM local_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else fallback


def set_value(db, key, value):
    db.execute("INSERT OR REPLACE INTO local_settings VALUES(?,?)", (key, int(value)))


def _legacy_rows(read, warnings):
    """A damaged optional Direct database must not block a clean workspace."""
    try:
        return read()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and any(
                word in str(exc).casefold() for word in ("busy", "locked", "shared-memory")):
            raise
        warnings.append("部分历史资料不可读。")
        return []


def _migration_codex(db, home, state, now):
    # Later repairs use a separate, opt-in, insert-only reader.
    import account_usage as usage
    import quota_timeline as timeline
    from quota_store import saved, summaries, summary_root
    warnings = []
    root = summary_root(home, "codex")
    catalog = summaries(home, "codex")
    ids = {}
    for aid, row in catalog.items():
        raw = row["uid"]
        ids[raw] = aid
        register(db, "codex", aid=aid, label=usage.label(row["email"], raw), plan=row["plan"],
                 email=row["email"], created=row["created"], until=row["until"], imported=True,
                 owner=timeline.ownertag(raw, row["created"]))
    if (root / "codex_accounts.sqlite").is_file() and not catalog:
        # An empty account store is legitimate. A schema or read failure is not.
        def check_empty():
            with usage.database(root / "codex_accounts.sqlite") as conn:
                conn.execute("SELECT email,account_id,plan_type,created_at FROM summaries LIMIT 0")
        _legacy_rows(check_empty, warnings)
    if (root / "codex-quota-history-v1.sqlite").is_file() and ids:
        accounts = {uid: {"_created": catalog[aid]["created"]} for uid, aid in ids.items()}
        history = usage.read_history(root, accounts, now, warnings)
        for uid, windows in history.items():
            for key, series in windows.items():
                for at, pct, reset in series:
                    if at >= now - LIMIT or at == series[0][0]:
                        put(db, ids[uid], key, at, pct, reset, "imported")
    # Includes any independent profiles added in Direct, even on a machine
    # that never had a third-party account database.
    saved_rows = _legacy_rows(lambda: saved(state, "codex", now), warnings)
    for aid, label, plan, born, direct, key, at, pct, end, source in saved_rows:
        if (not isinstance(aid, str) or not _ID.fullmatch(aid) or type(born) is not int or type(at) is not int
                or not 0 <= born <= at <= now or key not in COD_KEYS
                or source not in {"codex-cli", "cockpit-cache", "cockpit-live"}):
            continue
        if aid not in catalog:
            register(db, "codex", aid=aid, label=label, plan=plan, created=born, imported=not direct)
        elif catalog[aid]["created"] != born or _plan("codex", catalog[aid]["plan"]) != _plan("codex", plan):
            continue
        put(db, aid, key, at, pct, end, source if source == "codex-cli" else "imported")
    # Keep profile handles, never copy the contents of a CLI's login directory.
    from quota_clients import profiles
    for p in profiles(state):
        db.execute("INSERT OR IGNORE INTO local_profiles VALUES(?,?,NULL)", (p["profile"], p["id"]))
    issues = timeline.migrate(db, home, state, now, ids)
    if ids:
        warnings.extend(issues)
    return warnings


def _path(state):
    path = state / NAME
    if state.is_symlink() or getattr(state, "is_junction", lambda: False)() or any(
            Path(str(path)+suffix).is_symlink() for suffix in ("", "-wal", "-shm", "-journal")):
        raise OSError("unsafe storage")
    return path


def _preview_copy(source, target):
    # sqlite3.backup retries SQLITE_BUSY internally even after the connection
    # timeout. Bound contention so an open preview cannot pin the single job
    # queue indefinitely. An incomplete copy is discarded with the RAM DB.
    started = time.monotonic()
    last_progress = started

    def check(status, remaining, total):
        nonlocal last_progress
        now = time.monotonic()
        if status == sqlite3.SQLITE_DONE:
            return
        if status == sqlite3.SQLITE_OK:
            last_progress = now
        if now - last_progress >= _COPY_WAIT or now - started > 12:
            raise TimeoutError("ledger busy")

    source.backup(target, pages=512, progress=check, sleep=.05)


@contextmanager
def ledger(home: Path, state: Path | None, now: int, *, transient=False):
    """One initial migration. Ordinary ledger opens never inspect third-party history."""
    import quota_local_agy as ag
    import quota_timeline as timeline
    target = _path(state) if state else None
    ram = transient or target is None
    if not ram:
        state.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(":memory:" if ram else target, timeout=10)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if ram and target and target.is_file():
            with closing(sqlite3.connect(target.absolute().as_uri()+"?mode=ro", uri=True, timeout=.2)) as read:
                _preview_copy(read, db)
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    for sql in _SCHEMA:
                        db.execute(sql)
                    timeline.initialize(db)
                    ag.initialize(db)
                    warns = []
                    if state is not None and not ram:
                        warns.extend(_migration_codex(db, home, state, now))
                        warns.extend(ag.migrate(db, home, state, now))
                    set_value(db, "initialized", now)
                    set_value(db, "import_issues", len(warns))
                    db.execute("PRAGMA user_version=1")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1 or not setting(db, "initialized"):
            raise ValueError("unknown database")
        db.execute(_AG_PROFILES)
        with db:
            yield db


def info(db):
    return dict(enabled=True, autoRefresh=bool(setting(db, "auto")), initialized=setting(db, "initialized"),
                imported=db.execute("SELECT count(*) FROM local_accounts WHERE imported=1").fetchone()[0],
                count=db.execute("SELECT count(*) FROM local_accounts").fetchone()[0],
                samples=db.execute("SELECT count(*) FROM local_readings").fetchone()[0],
                lastPoll=setting(db, "last_poll") or None, lastRefresh=setting(db, "last_refresh") or None,
                importIssues=setting(db, "import_issues"))


def profile_status(db, handle, error, now):
    """Persist only a stable local code, never CLI responses or account details."""
    key = "profile-error:" + handle
    failure = "failed-profile:" + handle
    if not error:
        changed = db.execute("DELETE FROM local_settings WHERE key IN (?,?)", (failure, key)).rowcount
    else:
        code = _PROFILE_ERRORS.index(error if error in _PROFILE_ERRORS else "request_failed")
        changed = setting(db, key) != code
        set_value(db, key, code)
        set_value(db, failure, now)
    watch = _reading_watch.get()
    if changed and watch is not None and watch[0] is db:
        watch[1].add(handle)


def profile_paused(db, aid):
    return bool(aid and setting(db, "paused-profile:" + aid))


def profiles(db):
    rows = []
    for p, aid, expected, platform, error, paused in db.execute("""
            WITH bindings AS (
                SELECT profile,account,expected,'codex' AS platform,rowid AS seq FROM local_profiles
                UNION ALL
                SELECT profile,account,NULL,'antigravity',rowid FROM local_ag_profiles)
            SELECT p.profile,p.account,p.expected,p.platform,e.value,s.value FROM bindings p
            LEFT JOIN local_settings f ON f.key='failed-profile:'||p.profile
            LEFT JOIN local_settings e ON e.key='profile-error:'||p.profile
            LEFT JOIN local_settings s ON s.key='paused-profile:'||p.account
            ORDER BY coalesce(f.value,0),p.seq DESC"""):
        if (not isinstance(p, str) or not _ID.fullmatch(p)
                or any(v is not None and (not isinstance(v, str) or not _ID.fullmatch(v))
                       for v in (aid, expected))):
            continue
        item = dict(profile=p, id=aid)
        if platform == "antigravity":
            item["platform"] = platform
        if paused:
            item["paused"] = True
        elif type(error) is int and 0 < error < len(_PROFILE_ERRORS):
            item["error"] = _PROFILE_ERRORS[error]
        if expected:
            item["expected"] = expected
        rows.append(item)
    return rows


def enrich(data, home, db):
    from quota_clients import executable
    data["profiles"] = profiles(db)
    data["standalone"] = info(db)
    data["connectors"] = {}
    for account in data.get("accounts", []):
        if setting(db, "reserved:" + account["id"]) == 1:
            account["pendingLogin"] = True
        else:
            account.pop("pendingLogin", None)
    for platform in PLATFORMS:
        try:
            data["connectors"][platform] = bool(executable(platform, home))
        except OSError:
            data["connectors"][platform] = False
    if data["standalone"]["importIssues"]:
        data["warnings"].append("有部分历史记录未能核实，已保留可确认的数据。")


def _codex_accounts(db):
    from quota_clients import _key
    rows = {}
    for record in records(db, "codex"):
        record["_created"] = record.pop("created")
        record["_plan"] = _key(record["plan"])
        rows[record["id"]] = record
    return rows


def _changed_codex_hints(db, aid, pool, series, now):
    # Multiple sessions or scan caches may repeat one observation. The cache
    # timestamp is only precise to a second, so never break a tie by file order.
    unique = {}
    for at, pct, end in series:
        if now - LIMIT <= at <= now:
            point = (pct, end)
            if unique.setdefault(at, point) != point:
                unique[at] = None
    rows = [(at, *point) for at, point in unique.items() if point is not None]
    # A no-op UPSERT still takes a writer lock. Compare a batch of exact
    # primary keys before taking one, without scanning unrelated history.
    for i in range(0, len(rows), 300):
        batch = rows[i:i+300]  # 902 parameters at most, including id and pool.
        values = ",".join(["(?,?,?)"] * len(batch))
        args = [field for row in batch for field in row]
        args.extend((aid, pool))
        changed = db.execute(f"""WITH hints(at,pct,reset) AS (VALUES {values})
            SELECT at,pct,reset FROM hints h WHERE NOT EXISTS (
                SELECT 1 FROM local_readings r WHERE r.id=? AND r.pool=? AND r.observed=h.at
                AND (r.source IN ('codex-cli','agy-cli') OR
                     (r.source='codex-log' AND r.remaining=h.pct AND r.deadline=h.reset)))""",
                             args).fetchall()
        yield from changed


def capture_codex(db, index, accounts, hints, now):
    import account_usage as usage
    if not hints:
        return
    history = defaultdict(lambda: defaultdict(list))
    usage.add_hints(hints, index, accounts, history)
    for aid, windows in history.items():
        for key, series in windows.items():
            for at, pct, end in _changed_codex_hints(db, aid, key, series, now):
                # put() still protects a newer CLI observation if a concurrent
                # reader updated this second since the preflight query.
                put(db, aid, key, at, pct, end, "codex-log")


def load_codex(db, index, now, events, hints, warnings, *, with_quota=True):
    import quota_timeline as timeline
    accounts = _codex_accounts(db)
    hist = defaultdict(lambda: defaultdict(list))
    origins = defaultdict(dict)
    if with_quota:
        capture_codex(db, index, accounts, hints, now)
        for aid, key, at, pct, end, source in points(db, "codex", now):
            if key in COD_KEYS:
                hist[aid][key].append((at, pct, end))
                origins[(aid, key)][at] = source
        for aid, windows in hist.items():
            if windows.get("30d"):
                windows["weekly"] = [p for p in windows.get("weekly", [])
                                     if p[2] or origins[(aid, "weekly")].get(p[0]) != "imported"]
    tags = dict(db.execute("SELECT id,owner FROM local_accounts WHERE platform='codex' AND owner IS NOT NULL"))
    owners = timeline.retain(db, index, events, accounts, now, warnings, tags)
    return accounts, hist, origins, owners


def capture_native(db, home, now):
    import quota_local_agy as ag
    if now - setting(db, "purged") > DAY:
        # A dormant account retains its last explicitly expired reading.
        db.execute("""DELETE FROM local_readings AS r WHERE observed<? AND EXISTS (
                       SELECT 1 FROM local_readings n WHERE n.id=r.id AND n.pool=r.pool AND n.observed>r.observed)""",
                   (now-LIMIT,))
        for table in ("cockpit_requests", "quota_cockpit_codex"):
            if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
                db.execute(f"DELETE FROM {table} WHERE at<?", (now-LIMIT,))
        set_value(db, "purged", now)
    return ag.capture(db, home, now)
