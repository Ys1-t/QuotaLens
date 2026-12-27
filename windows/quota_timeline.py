"""One-time Codex attribution import and independent, local-only observations.

The caller owns the database transaction. Only migrate() reads legacy sources.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import account_identity as identity
    from . import quota_cockpit_codex as cockpit
else:
    import account_identity as identity
    import quota_cockpit_codex as cockpit


_PUBLIC = re.compile(r"[0-9a-f]{16}")
_UNKNOWN = "!"  # An unregistered owner still interrupts the previous account.
_CLASH = "?"  # Two verified owners in one second must never become a manual gap.
_DEFAULT = identity._DEFAULT
_DEFAULT_KEY = identity._digest(("instance", _DEFAULT))


def ownertag(aid: str, created: int) -> bytes:
    """Byte-compatible with account_identity's saved Codex owner digest."""
    return identity._digest(("codex", aid, created))


def _instance_key(instance):
    return _DEFAULT_KEY if identity._instance(instance) == _DEFAULT else identity._digest(("instance", instance))


def _public(value):
    return isinstance(value, str) and _PUBLIC.fullmatch(value) is not None


def initialize(db: sqlite3.Connection):
    # executescript() would commit the caller's pending changes.
    db.execute("""CREATE TABLE IF NOT EXISTS quota_timeline_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), cutoff INTEGER NOT NULL,
        current_id TEXT, conflict INTEGER NOT NULL, inferred_start INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS quota_timeline_switches (
        instance BLOB, at INTEGER, owner TEXT, PRIMARY KEY(instance,at)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS quota_timeline_bindings (
        instance BLOB PRIMARY KEY, owner TEXT, launched INTEGER NOT NULL) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS quota_timeline_samples (
        legacy INTEGER, at INTEGER, owner TEXT, PRIMARY KEY(legacy,at)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS codex_owners (
        fingerprint BLOB PRIMARY KEY, at INTEGER NOT NULL, owner BLOB NOT NULL) WITHOUT ROWID""")


def _legacy_state(state, now, warnings):
    path = state / "account-observations.sqlite"
    samples, owners = [], []
    if not path.is_file():
        return samples, owners
    try:
        if state.is_symlink() or path.is_symlink():
            raise OSError()
        wal = Path(str(path) + "-wal").is_file()
        if wal and not Path(str(path) + "-shm").is_file():
            raise OSError()
        query = "?mode=ro" if wal else "?mode=ro&immutable=1"
        bounds = (max(1, now - identity._RETENTION), now)
        with closing(sqlite3.connect(path.absolute().as_uri() + query, uri=True, timeout=.5)) as src:
            src.execute("PRAGMA query_only=ON")
            src.execute("PRAGMA trusted_schema=OFF")
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "samples" in tables:
                samples = [(at, owner if _public(owner) else "") for at, owner in src.execute(
                    "SELECT at,owner FROM samples WHERE at BETWEEN ? AND ? ORDER BY at", bounds)
                           if type(at) is int]
            if "codex_owners" in tables:
                for fingerprint, at, tag in src.execute(
                        "SELECT fingerprint,at,owner FROM codex_owners WHERE at BETWEEN ? AND ?", bounds):
                    if (type(at) is int and type(fingerprint) is bytes and len(fingerprint) == 32
                            and type(tag) is bytes and len(tag) in (0, 32)):
                        owners.append((fingerprint, at, tag))
                    elif "部分历史请求指纹无效，已跳过。" not in warnings:
                        warnings.append("部分历史请求指纹无效，已跳过。")
    except (sqlite3.Error, OSError):
        warnings.append("旧账号采样或已核实记录暂不可读，部分历史归属可能缺失。")
    return samples, owners


def migrate(db: sqlite3.Connection, home: Path, state: Path, now: int,
            ids: dict[str, str]) -> list[str]:
    """Freeze legacy evidence once. Retrying must never extend the old timeline."""
    if db.execute("SELECT 1 FROM quota_timeline_meta WHERE singleton=1").fetchone():
        return []
    if (type(now) is not int or now <= 0 or not all(_public(a) for a in ids.values())
            or len(set(ids.values())) != len(ids)):
        raise ValueError("Invalid migration metadata")
    warnings = []
    snapshots, owners = _legacy_state(state, now, warnings)
    old = identity.build_index(home, now, snapshots)
    warnings.extend(old.warnings)

    def mapped(aid):
        return ids.get(aid, _UNKNOWN) if aid else None

    db.execute("INSERT INTO quota_timeline_meta VALUES(1,?,?,?,?)",
               (now, mapped(old.active_id), int(old.conflict), old.inferred_start))
    db.executemany("INSERT INTO quota_timeline_switches VALUES(?,?,?)",
                   ((_instance_key(key), at, mapped(owner)) for key, (times, users) in old.switches.items()
                    for at, owner in zip(times, users) if 0 < at <= now))
    db.executemany("INSERT INTO quota_timeline_bindings VALUES(?,?,?)",
                   ((_instance_key(key), mapped(owner), launched)
                    for key, (owner, launched) in old.bindings.items()))

    # Preserve gaps even when an account is no longer listed. Old samples use
    # the original public digest and can survive loss of the old summary file.
    by_digest = {hashlib.sha256(("codex:" + uid).encode()).hexdigest()[:16]: aid
                 for uid, aid in ids.items()}
    observed = {}
    for at, digest in snapshots:
        owner = by_digest.get(digest)
        if observed.setdefault(at, owner) != owner:
            observed[at] = None
    for at, owner in zip(*old.samples):
        if owner:
            observed[at] = mapped(owner)
    db.executemany("INSERT INTO quota_timeline_samples VALUES(1,?,?)", observed.items())
    db.executemany("""INSERT INTO codex_owners VALUES(?,?,?)
        ON CONFLICT(fingerprint) DO UPDATE SET owner=X''
        WHERE codex_owners.owner!=excluded.owner OR codex_owners.at!=excluded.at""", owners)
    return warnings


def sample(db: sqlite3.Connection, now: int, public_id_or_None: str | None):
    """Observe the default account. Unknowns and same-second conflicts break a run."""
    if (type(now) is not int or now <= 0
            or (public_id_or_None is not None and not _public(public_id_or_None))):
        raise ValueError("Invalid quota observation")
    db.execute("""INSERT INTO quota_timeline_samples(legacy,at,owner)
        SELECT 0,?,? WHERE ? >= COALESCE((SELECT cutoff FROM quota_timeline_meta),0)
        ON CONFLICT(legacy,at) DO UPDATE SET owner=CASE
            WHEN quota_timeline_samples.owner IS NOT NULL AND excluded.owner IS NOT NULL
            THEN ? ELSE NULL END
        WHERE quota_timeline_samples.owner IS NOT excluded.owner
          AND quota_timeline_samples.owner IS NOT ?""",
               (now, public_id_or_None, now, _CLASH, _CLASH))
    # Use both ranges of the (legacy, at) key instead of scanning 35 days per tick.
    db.execute("DELETE FROM quota_timeline_samples WHERE legacy IN (0,1) AND at < ?",
               (now - identity._RETENTION,))


def active_id(db: sqlite3.Connection, now: int) -> str | None:
    """Poll-time equivalent of index(db, now).active_id, without rebuilding the timeline."""
    first = max(1, now - identity._MAX_SAMPLE_GAP, now - identity._RETENTION)
    row = db.execute("""SELECT owner FROM quota_timeline_samples
        WHERE legacy=0 AND at BETWEEN max(?, coalesce(
            (SELECT cutoff FROM quota_timeline_meta WHERE singleton=1), 0)) AND ?
        AND typeof(at)='integer' ORDER BY at DESC LIMIT 1""", (first, now)).fetchone()
    # An unknown or disputed latest observation invalidates any earlier identity.
    return row[0] if row and _public(row[0]) else None


def _read_samples(db, legacy, first, last, conflicts):
    times, owners = [], []
    for at, owner in db.execute("""SELECT at,owner FROM quota_timeline_samples
            WHERE legacy=? AND at BETWEEN ? AND ? ORDER BY at""", (legacy, first, last)):
        if type(at) is int:
            if owner == _CLASH:
                conflicts.add(at)
            times.append(at)
            owners.append(owner if _public(owner) or (legacy and owner == _UNKNOWN) else None)
    return times, owners


class _Timeline:
    def __init__(self, old, current):
        self.now = current.now
        self._old, self._current = old, current
        self._protected = ()
        self.active_id = current.active_id
        self.conflict = self.now <= old.now and old.conflict
        self.warnings = []
        if old.conflict:
            self.warnings.append("迁移时的账号和绑定不一致，相关历史归属保持待定。")

    def protect_links(self, links):
        """Manual ranges are applied by the collector after exact-event lookup."""
        self._protected = cockpit.protected_ranges(links)

    def resolve(self, instance_id, timestamp, session_id=""):
        if timestamp > self._old.now:
            return self._current.resolve(instance_id, timestamp, session_id)
        key = _DEFAULT if identity._instance(instance_id) == _DEFAULT else _instance_key(instance_id)
        aid, why = self._old.resolve(key, timestamp, session_id)
        if aid is not None and not _public(aid):
            return None, "历史账号未迁移"
        if self._old.conflict and why in identity._MISSING:
            return None, "当前账号证据冲突"
        return aid, why


def index(db: sqlite3.Connection, now: int):
    """Rebuild both disjoint indexes once. Event resolution performs no SQL."""
    row = db.execute("""SELECT cutoff,current_id,conflict,inferred_start
                        FROM quota_timeline_meta WHERE singleton=1""").fetchone()
    cutoff, active, conflict, start = row or (0, None, 0, 0)
    old = identity.AccountIndex(min(cutoff, now))
    old.active_id, old.conflict, old.inferred_start = active, bool(conflict), start
    for key, at, owner in db.execute("""SELECT instance,at,owner FROM quota_timeline_switches
                                        WHERE at<=? ORDER BY instance,at""", (old.now,)):
        key = _DEFAULT if key == _DEFAULT_KEY else key
        times, owners = old.switches.setdefault(key, ([], []))
        times.append(at)
        owners.append(owner)
    for key, owner, launched in db.execute("SELECT instance,owner,launched FROM quota_timeline_bindings"):
        old.bindings[key] = owner, launched
    first = max(1, now - identity._RETENTION)
    old.samples = _read_samples(db, 1, first, old.now, old.sample_conflicts)
    current = identity.AccountIndex(now)
    current.samples = _read_samples(db, 0, max(first, cutoff), now, current.sample_conflicts)
    times, owners = current.samples
    if times and now - times[-1] <= identity._MAX_SAMPLE_GAP:
        current.active_id = owners[-1]
    return _Timeline(old, current)


def retain(db, index, events, accounts, now, warnings, owner_tags):
    """Apply old and new exact fingerprints using public account IDs."""
    events = list(events)
    live = [index.resolve(e.instance, e.at, e.session) for e in events]
    tags = {}
    for aid, account in accounts.items():
        born = account.get("_created")
        if not _public(aid) or type(born) is not int or born < 0:
            continue
        tag = owner_tags.get(aid)
        if tag is None:
            tag = ownertag(aid, born)
        if type(tag) is bytes and len(tag) == 32:
            tags[aid] = tag
    try:
        verified = identity._retain_verified(db, index, events, accounts, now, live, tags)
    except (sqlite3.Error, ValueError):
        warnings.append("本机已核实记录暂不可用，仅采用当前可核对的归属。")
        return live
    # Never turn supplementary evidence into a verified owner, identity sample
    # or quota hint. It applies to the exact, otherwise unassigned request only.
    if isinstance(index, _Timeline):
        try:
            return cockpit.supplement(db, index, events, accounts, now, verified)
        except (sqlite3.Error, ValueError):
            warnings.append("Cockpit 补录证据暂不可用，已保留原有归属。")
    return verified
