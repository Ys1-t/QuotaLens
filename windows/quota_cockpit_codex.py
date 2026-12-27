"""Optional offline Codex replay. No current account, path or project inference.

Cockpit Tools v1.6.9 codex_session_usage.rs has no owner column. Only a
request strictly between two completed default switches in the same log can
be considered. Keep that evidence separate from the verified owner cache.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import account_identity as identity, quota_cockpit_points as source
else:
    import account_identity as identity
    import quota_cockpit_points as source


_REASON = "Cockpit 两次成功切号之间的同一请求"
_MISSING = (None, "缺少该时段的账号证据")
_MAX_ROWS = 150_000
_MAX_LOG_BYTES = 128 * 1024 * 1024
_GUARD = identity._GUARD
_PUBLIC = re.compile(r"[0-9a-f]{16}")
_START = re.compile(
    rb"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))"
    rb"\s+INFO\s+\[Codex Switch\]\[Backend\] switch_codex_account started: "
    rb"account_id=([\w.:-]+)\s*$"
)


class CockpitCodexError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _first(since, now):
    if type(since) is not int or type(now) is not int or not 0 <= since <= now < 32503680000:
        raise CockpitCodexError("invalid")
    return max(1, since, now - identity._RETENTION)


def _eligible(e, first, now):
    return (e.instance == identity._DEFAULT and type(e.at) is int and first <= e.at <= now
            and not getattr(e, "routed", False) and not getattr(e, "manual", False)
            and getattr(e, "recovered_key", None) is None
            and isinstance(e.session, str) and 0 < len(e.session) <= 256 and e.session.strip()
            and isinstance(e.model, str) and 0 < len(e.model) <= 256 and e.model.strip()
            and not e.model.startswith("group/") and identity.valid_counts(e)
            and 0 < e.inp + e.out <= 2**53 - 1)


def read_events(home: Path, root: Path, since: int, now: int) -> list:
    """Read only default subscription event fields, preserving duplicates for comparison."""
    from account_usage import Event
    first = _first(since, now)
    try:
        uri = source._uri(Path(home), Path(root), "codex_session_usage.sqlite")
        if not uri:
            return []
        with closing(sqlite3.connect(uri, uri=True, timeout=.3)) as src:
            columns = ("timestamp", "instance_id", "session_id", "model", "input_tokens",
                       "cached_input_tokens", "output_tokens")
            source._prepare(src, "session_usage_events", set(columns))
            rows = src.execute(f"""SELECT {','.join(columns)} FROM session_usage_events
                WHERE instance_id=? COLLATE BINARY AND timestamp BETWEEN ? AND ?
                ORDER BY timestamp LIMIT ?""", (identity._DEFAULT, first, now, _MAX_ROWS + 1))
            events = []
            for n, row in enumerate(rows):
                if n >= _MAX_ROWS:
                    raise CockpitCodexError("limit")
                event = Event(*row)
                if _eligible(event, first, now):
                    events.append(event)
            return events
    except source.CockpitPointsError as exc:
        code = exc.code
    except sqlite3.Error as exc:
        rc = getattr(exc, "sqlite_errorcode", 0) & 255
        if rc in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY):
            code = "busy"
        elif rc in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
            code = "limit"
        else:
            code = "invalid"
    except PermissionError:
        code = "busy"
    except (OSError, UnicodeError):
        code = "invalid"
    raise CockpitCodexError(code)


def protected_ranges(links):
    return tuple(sorted((link["start"], link["end"]) for link in links))


def _protected(ranges, at):
    i = bisect_right(ranges, (at + 1,)) - 1
    return i >= 0 and at < ranges[i][1]


def _lines(directory, first, now):
    # Cockpit logger.rs uses daily UTC file rotation and RFC3339 local timestamps.
    # Never bridge rotated files: an intervening file could have been removed.
    if not source._checked(directory, directory=True):
        return
    days = [datetime.fromtimestamp(t, timezone.utc).date().isoformat() for t in (first, now)]
    remaining = _MAX_LOG_BYTES
    for path in directory.glob("app.log*"):
        match = re.fullmatch(r"app\.log(?:\.(\d{4}-\d\d-\d\d))?", path.name)
        if not match or match[1] and not days[0] <= match[1] <= days[1]:
            continue
        if not source._checked(path):
            continue
        with path.open("rb") as log:
            continuation = False
            while line := log.readline(2048):
                remaining -= len(line)
                if remaining < 0:
                    raise CockpitCodexError("limit")
                skip, continuation = continuation, not line.endswith(b"\n")
                if skip or b"[Codex Switch][Backend] switch_" not in line:
                    continue
                if (b"switch_account_managed finished:" not in line
                        and b"switch_codex_account started:" not in line):
                    continue
                # A malformed switch in the middle is not evidence of continuity.
                hit = identity._COMPLETE.fullmatch(line) or _START.fullmatch(line)
                if not hit or continuation:
                    raise CockpitCodexError("invalid")
                stamp = int(datetime.fromisoformat(hit[1].decode().replace("Z", "+00:00")).timestamp())
                if first <= stamp <= now:
                    duration = None if hit.re is _START else int(line.rsplit(b"=", 1)[1])
                    yield path.name, stamp, hit[2].decode(), duration


def _switches(home, root, first, now):
    try:
        if (not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\"))
                or root not in (home / ".cockpit_tools", home / ".antigravity_cockpit")):
            raise CockpitCodexError("unsafe")
        for folder in (*reversed(root.parents), root):
            if not source._checked(folder, directory=True):
                return {}, {}
        done, starts = defaultdict(set), defaultdict(set)
        for n, (file, at, uid, duration) in enumerate(_lines(root / "logs", first, now)):
            if n >= 65_536:
                raise CockpitCodexError("limit")
            if duration is None:
                starts[at].add((file, uid))
            else:
                # total_ms measures from switch_codex_account started. Round
                # down the start, excluding the whole transition and both guards.
                done[at].add((file, uid, at - (duration + 999) // 1000))
        return done, starts
    except source.CockpitPointsError as exc:
        code = exc.code
    except PermissionError:
        code = "busy"
    except (OSError, ValueError, OverflowError):
        code = "invalid"
    raise CockpitCodexError(code)


def _consistent(samples, owner, opened, stop):
    times, users = samples
    return all(users[i] == owner for i in range(
        bisect_right(times, opened + _GUARD), bisect_left(times, stop - _GUARD)))


def _spans(done, starts, targets, samples):
    """Check new spans and recheck previous ones even when a log has rotated."""
    times, begins = sorted(done), sorted(starts)
    # A later completion can reveal a long, overlapping switch even if its
    # start line is missing. Check these intervals without rescanning the log.
    earliest = [float("inf")] * (len(times) + 1)
    for i in reversed(range(len(times))):
        earliest[i] = min(earliest[i + 1], min(t for _, _, t in done[times[i]]))
    by_owner = {aid: uid for uid, (aid, _) in targets.items()}

    @lru_cache(maxsize=4096)
    def contradicted(aid, opened, stop, closed):
        # Absence is not contrary evidence. The two original success markers
        # need not still be available to check a newly observed contradiction.
        if (bisect_right(times, opened) < bisect_left(times, closed)
                or earliest[bisect_right(times, closed)] < stop
                or not _consistent(samples, aid, opened, stop)):
            return True
        left = done.get(opened, ())
        right = done.get(closed, ())
        if len(left) > 1 or len(right) > 1:
            return True
        if left:
            file, uid, _ = next(iter(left))
            if (aid in by_owner and by_owner[aid] != uid
                    or uid in targets and (targets[uid][0] != aid or targets[uid][1] > opened)
                    or opened in starts and starts[opened] != {(file, uid)}):
                return True
        elif opened in starts and any(uid in targets and targets[uid][0] != aid
                                      for _, uid in starts[opened]):
            return True
        if right:
            file, target, began = next(iter(right))
            if began < stop:
                return True
        # A failed or abandoned attempt can change the binding. Accept at most
        # the matching start of the closing switch, within one second of the
        # recorded duration. A start on its own never establishes an owner.
        i, j = bisect_right(begins, opened), bisect_right(begins, closed)
        if i < j:
            at = begins[i]
            if (j - i > 1 or at < stop or len(starts[at]) != 1
                    or right and (starts[at] != {(file, target)} or abs(at - began) > 1)):
                return True
        return False

    spans, clashes = {}, set()
    for opened, closed in zip(times, times[1:]):
        if len(done[opened]) != 1 or len(done[closed]) != 1:
            clashes.add(opened)
            continue
        file, uid, _ = next(iter(done[opened]))
        other, target, stop = next(iter(done[closed]))
        if (file != other or closed - opened > 86400 or uid not in targets
                or target not in targets or targets[target][1] > closed):
            continue
        i = bisect_right(begins, opened)
        if i < len(begins) and begins[i] <= closed:
            stop = min(stop, begins[i])
        aid, created = targets[uid]
        if contradicted(aid, opened, stop, closed):
            clashes.add(opened)
        elif created <= opened and stop > opened + 2 * _GUARD:
            spans[opened] = (aid, stop, closed)
    return times, spans, clashes, contradicted


def _exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone())


def _boundary(db):
    cutoff = db.execute("SELECT cutoff FROM quota_timeline_meta WHERE singleton=1").fetchone()
    initialized = None
    if _exists(db, "local_settings"):
        initialized = db.execute("SELECT value FROM local_settings WHERE key='initialized'").fetchone()
    return max((row[0] for row in (cutoff, initialized) if row), default=0)


def _targets(db, ids, created):
    counts = Counter(aid for aid in ids.values() if isinstance(aid, str))
    rows = dict(db.execute("""SELECT id,created FROM local_accounts
        WHERE platform='codex' AND NOT EXISTS (SELECT 1 FROM local_settings
            WHERE key='reserved:'||id AND value=1)"""))
    result = {}
    for uid, aid in ids.items():
        if (not isinstance(uid, str) or not re.fullmatch(r"[\w.:-]{1,255}", uid, re.ASCII)
                or not isinstance(aid, str) or not _PUBLIC.fullmatch(aid) or counts[aid] != 1):
            continue
        local = rows.get(aid)
        born = local if created is None else created.get(uid)
        if type(local) is int and type(born) is int and min(local, born) >= 0:
            result[uid] = (aid, max(local, born))
    return result


def _summary(details, reason, *, added=0, owners=None, revoked=0, conflicts=0):
    if details is not None:
        details.clear()
        details.update(byAccount=owners or {}, revoked=revoked, reason=None if added else reason)
    return dict(added=added, conflicts=conflicts)


def _prior(db, first, now):
    if not _exists(db, "quota_cockpit_codex"):
        return {}
    db.execute("DELETE FROM quota_cockpit_codex WHERE opened < ?", (now - identity._RETENTION,))
    return {key: (aid, opened, stop, closed) for key, aid, opened, stop, closed in db.execute("""
        SELECT fingerprint,owner,opened,stop,closed FROM quota_cockpit_codex
        WHERE at BETWEEN ? AND ?""", (first, now))}


def _native_tags(db):
    # Migrations preserve the old creation-bound digest. Direct accounts use
    # the public ID and creation time, exactly as quota_timeline.retain does.
    columns = {r[1] for r in db.execute("PRAGMA table_info(local_accounts)")}
    tag = "owner" if "owner" in columns else "NULL"
    return {aid: saved if saved is not None else identity._digest(("codex", aid, born))
            for aid, born, saved in db.execute(
                f"SELECT id,created,{tag} FROM local_accounts WHERE platform='codex'")}


def backfill(db, home: Path, root: Path, ids: dict, since: int, now: int, *,
             links=(), events=None, created=None, details=None) -> dict:
    """Record exact request evidence. The caller owns savepoints and commits.

    events must be original read_events() rows. An empty batch still permits
    rechecking old evidence. Optional details contains only local public IDs,
    accepted request and token counts, time bounds, revocations and a status code.
    """
    first = _first(since, now)
    if (not isinstance(ids, dict) or created is not None and not isinstance(created, dict)
            or details is not None and not isinstance(details, dict)):
        raise CockpitCodexError("invalid")
    if len(ids) > 1024 or events is not None and len(events) > _MAX_ROWS:
        raise CockpitCodexError("limit")
    cutoff = _boundary(db)
    first = max(first, cutoff + 1)
    if not ids or cutoff <= 0 or first >= now:
        return _summary(details, "no_eligible_requests")
    targets = _targets(db, ids, created)
    if not targets:
        return _summary(details, "no_eligible_requests")
    if events is None:
        events = read_events(home, root, first, now)
    prior = _prior(db, first, now)
    if not events and not any(row[0] for row in prior.values()):
        return _summary(details, "no_eligible_requests")

    current = identity.AccountIndex(now)
    samples = db.execute("""SELECT at,owner FROM quota_timeline_samples
        WHERE legacy=0 AND at BETWEEN ? AND ? ORDER BY at""", (max(cutoff, now - identity._RETENTION), now))
    for stamp, owner in samples:
        current.samples[0].append(stamp)
        current.samples[1].append(owner)
    protected = protected_ranges(links)
    verified = dict(db.execute("SELECT fingerprint,owner FROM codex_owners WHERE at BETWEEN ? AND ?",
                               (first, now)))
    # A native fingerprint is final for this request. It cannot expire before
    # the earlier opening switch. Never alter native owners or manual ranges.
    disputed, review = set(), {}
    tags = None
    for key, proof in prior.items():
        if proof[0] is None:
            continue
        if key not in verified:
            review[key] = proof
        else:
            if tags is None:
                tags = _native_tags(db)
            if not verified[key] or verified[key] != tags.get(proof[0]):
                disputed.add(key)

    pending, seen = {}, set()
    blocked = covered = False
    for e in events:
        if not _eligible(e, first, now):
            continue
        if _protected(protected, e.at):
            covered = True
            continue
        if current.samples[0]:
            decision = current.resolve(e.instance, e.at)
            if decision != _MISSING:
                covered |= decision[0] is not None
                blocked |= decision[0] is None
                continue
        key = identity._request_key(e, first, now)
        if key is None:
            continue
        if key in verified:
            covered |= bool(verified[key])
            blocked |= not verified[key]
        elif key in seen:
            disputed.add(key)
            pending.pop(key, None)
        elif key in prior:
            if prior[key][0] is None:
                blocked = True
            else:
                covered = True
        else:
            pending[key] = e
        seen.add(key)

    # Inspect logs only for genuine gaps or still-live supplementary evidence.
    # An old proof must be checked even if the source usage row has disappeared.
    accepted, owners = [], {}
    reason = "already_owned" if covered else "no_eligible_requests"
    if pending or review:
        oldest = min(min((e.at for e in pending.values()), default=now) - 86400,
                     min((proof[1] for proof in review.values()), default=now))
        done, starts = _switches(Path(home), Path(root), max(first, oldest), now)
        times, spans, clashes, contradicted = _spans(done, starts, targets, current.samples)
        for key, proof in review.items():
            if contradicted(*proof):
                disputed.add(key)
        if pending:
            reason = "no_eligible_requests" if spans else "no_switch_pair"
        for key, e in pending.items():
            at = e.at
            pos = bisect_right(times, at) - 1
            if pos < 0 or pos + 1 >= len(times):
                continue
            opened = times[pos]
            if opened in clashes and opened + _GUARD < at < times[pos + 1] - _GUARD:
                disputed.add(key)
            if opened in spans:
                aid, stop, closed = spans[opened]
                if opened + _GUARD < at < stop - _GUARD:
                    accepted.append((key, at, aid, opened, stop, closed))
                    if details is not None:
                        entry = owners.setdefault(aid, dict(owners=0, tokens=0, first=at, last=at))
                        entry["owners"] += 1
                        entry["tokens"] += e.inp + e.out  # Cached tokens are part of input.
                        entry["first"] = min(entry["first"], at)
                        entry["last"] = max(entry["last"], at)

    revoked = 0
    if disputed and prior:
        revoked = db.executemany("""UPDATE quota_cockpit_codex SET owner=NULL
            WHERE fingerprint=? AND owner IS NOT NULL""",
            ((key,) for key in disputed if key in prior)).rowcount
    if accepted:
        db.execute("""CREATE TABLE IF NOT EXISTS quota_cockpit_codex (
            fingerprint BLOB PRIMARY KEY, at INTEGER NOT NULL, owner TEXT,
            opened INTEGER NOT NULL, stop INTEGER NOT NULL, closed INTEGER NOT NULL
        ) WITHOUT ROWID""")
        db.executemany("INSERT INTO quota_cockpit_codex VALUES(?,?,?,?,?,?)", accepted)
    if disputed or blocked:
        reason = "conflict"
    return _summary(details, reason, added=len(accepted), owners=owners,
                    revoked=revoked, conflicts=len(disputed))


def supplement(db, index, events, accounts, now, verified):
    """Final fallback only. A matched row never becomes an identity sample."""
    if index.conflict or not events or not _exists(db, "quota_cockpit_codex"):
        return verified
    first = max(index._old.now + 1, _boundary(db) + 1, now - identity._RETENTION)
    wanted = {e.at for e, decision in zip(events, verified, strict=True) if decision == _MISSING
              and e.instance == identity._DEFAULT and first <= e.at <= now}
    if not wanted:
        return verified
    pending = {key[9:] for key, in db.execute(
        "SELECT key FROM local_settings WHERE key GLOB 'reserved:*' AND value=1")}

    @lru_cache(maxsize=256)
    def valid(aid, opened, stop):
        born = accounts.get(aid, {}).get("_created")
        return (isinstance(aid, str) and _PUBLIC.fullmatch(aid) and aid not in pending
                and type(born) is int and 0 <= born <= opened
                and _consistent(index._current.samples, aid, opened, stop))

    saved = {}
    for key, at, aid, opened, stop, closed in db.execute("""SELECT fingerprint,at,owner,opened,stop,closed
            FROM quota_cockpit_codex WHERE owner IS NOT NULL AND opened>=? AND closed<=?
            AND at BETWEEN ? AND ?""", (first, now, min(wanted), max(wanted))):
        if (at in wanted and all(type(t) is int for t in (at, opened, stop, closed))
                and first <= opened < stop <= closed <= min(now, opened + 86400)
                and opened + _GUARD < at < stop - _GUARD and valid(aid, opened, stop)):
            saved[key] = (at, aid)
    if not saved:
        return verified
    times = {at for at, _ in saved.values()}
    unique = {}
    for i, event in enumerate(events):
        if (verified[i] != _MISSING or event.at not in times or event.instance != identity._DEFAULT
                or getattr(event, "manual", False) or getattr(event, "routed", False)
                or _protected(index._protected, event.at)):
            continue
        key = identity._request_key(event, first, now)
        proof = saved.get(key)
        if proof and proof[0] == event.at:
            unique[key] = None if key in unique else (i, proof[1])
    result = verified.copy()
    for pair in unique.values():
        if pair:
            result[pair[0]] = pair[1], _REASON
    return result
