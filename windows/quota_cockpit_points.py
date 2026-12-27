"""Explicit, read-only replay of Cockpit v1.6.9 quota history.

Source schemas: src-tauri/src/modules/{codex,platform}_quota_history.rs.
Only already matched subscriptions can receive points. The caller owns the
local transaction, including rolling back a preview.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import stat

if __package__:
    from .account_antigravity import METRICS
else:
    from account_antigravity import METRICS


_SOURCES = {
    "codex": ("codex-quota-history-v1.sqlite", "quota_samples",
              {"account_id", "identity", "observed_at", "short_remaining", "weekly_remaining"}),
    "antigravity": ("platform-quota-history-v1.sqlite", "quota_observations",
                    {"platform", "account_id", "account_created_at", "metric",
                     "observed_at", "remaining", "reset_at"}),
}
_MAX_ROWS = 150_000
# One 24-hour block at a time. Real installations can exceed 250,000
# eligible observations in a month even after filtering unrelated metrics.
_MAX_HISTORY = 600_000
_DAY = 86_400


class CockpitPointsError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _checked(path, *, directory=False):
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return False
    if (getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(attrs.st_mode) if directory else stat.S_ISREG(attrs.st_mode))
            or not directory and attrs.st_nlink != 1):
        raise CockpitPointsError("unsafe")
    return True


def _database_uri(home, root, components, filename):
    if (not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\\\"))
            or root not in (home / ".cockpit_tools", home / ".antigravity_cockpit")):
        raise CockpitPointsError("unsafe")
    directory = root.joinpath(*components)
    for folder in (*reversed(directory.parents), directory):
        if not _checked(folder, directory=True):
            return None
    path = directory / filename
    if not _checked(path):
        return None
    wal, shm, journal = (_checked(path.with_name(filename + tail))
                         for tail in ("-wal", "-shm", "-journal"))
    if wal != shm or journal:
        raise CockpitPointsError("busy")
    with path.open("rb") as stream:
        header = stream.read(20)
    if not header.startswith(b"SQLite format 3\0") or len(header) != 20:
        raise CockpitPointsError("invalid")
    # A cleanly closed WAL database has no sidecars. Opening it normally can
    # create them even with mode=ro. Keep normal locking for rollback journals.
    immutable = not wal and header[18:20] == b"\x02\x02"
    return path.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")


def _uri(home, root, filename):
    if not isinstance(filename, str) or not re.fullmatch(r"[a-z0-9_-]+\.sqlite", filename):
        raise CockpitPointsError("unsafe")
    return _database_uri(home, root, (), filename)


def _cache_uri(home, root, components, filename):
    """Only the three local Antigravity scan-cache locations in v1.6.9."""
    if (not isinstance(components, tuple) or not isinstance(filename, str)
            or not re.fullmatch(r"scan-cache-v6-[0-9a-f]{16}\.sqlite", filename)):
        raise CockpitPointsError("unsafe")
    base = ("antigravity_token_usage",)
    if components not in (base, (*base, "cli_cache")):
        if (len(components) != 3 or components[:2] != (*base, "instance_cache")
                or not isinstance(components[2], str)
                or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", components[2])):
            raise CockpitPointsError("unsafe")
    return _database_uri(home, root, components, filename)


def _prepare(src, table, required):
    if not isinstance(table, str) or not re.fullmatch("[a-z_][a-z0-9_]*", table):
        raise CockpitPointsError("invalid")
    src.execute("PRAGMA query_only=ON")
    src.execute("PRAGMA trusted_schema=OFF")
    src.execute("PRAGMA temp_store=MEMORY")
    src.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
    steps = 0

    def stop():
        nonlocal steps
        steps += 1
        return steps > 4000

    src.set_progress_handler(stop, 10_000)
    src.execute("BEGIN")
    # No views, virtual tables or computed expressions, even if the columns
    # appear to have the right names.
    if not src.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table' AND rootpage>0",
                       (table,)).fetchone():
        raise CockpitPointsError("invalid")
    columns = {c[1] for c in src.execute(f"PRAGMA table_xinfo({table})") if c[6] == 0}
    if not required <= columns:
        raise CockpitPointsError("invalid")


def _targets(db, ids, platform, created, since, now, stats):
    counts = Counter(aid for aid in ids.values() if isinstance(aid, str))
    for uid, aid in ids.items():
        if (not isinstance(uid, str) or not 0 < len(uid) <= 255 or not uid.isprintable()
                or not isinstance(aid, str) or not re.fullmatch("[a-f0-9]{16}", aid)
                or counts[aid] != 1):
            stats["conflicts"] += 1
            continue
        account = db.execute("SELECT created FROM local_accounts WHERE id=? AND platform=?",
                             (aid, platform)).fetchone()
        local = account[0] if account else None
        born = local if created is None else created.get(uid)
        if any(type(t) is not int or not 0 <= t <= now for t in (local, born)):
            stats["conflicts"] += 1
            continue
        first = max(1, since, born, local)
        if first <= now:
            yield uid, aid, born, first


def _codex(src, uid, start, end, limit, stats):
    # Identity changes on re-import or workspace changes. Use only the latest
    # series in range, consistent with account_usage.read_history.
    recent = src.execute("""SELECT identity,observed_at FROM quota_samples
        WHERE account_id=? COLLATE BINARY AND observed_at BETWEEN ? AND ?
        AND typeof(observed_at)='integer' ORDER BY observed_at DESC LIMIT 2""",
        (uid, start, end)).fetchall()
    if not recent:
        return
    identity, stamp = recent[0]
    if (not isinstance(identity, str) or not 0 < len(identity) <= 256 or not identity.isprintable()
            or len(recent) == 2 and recent[1][1] == stamp and recent[1][0] != identity):
        stats["conflicts"] += 1
        return
    for at, short, long in src.execute("""SELECT observed_at,short_remaining,weekly_remaining
            FROM quota_samples WHERE account_id=? COLLATE BINARY AND identity=? COLLATE BINARY
            AND observed_at BETWEEN ? AND ? LIMIT ?""", (uid, identity, start, end, limit)):
        yield at, (("short", short, None), ("weekly", long, None))


def _agy(src, uid, born, start, end, limit):
    for metric, at, pct, reset in src.execute(f"""SELECT metric,observed_at,remaining,reset_at
            FROM quota_observations WHERE platform='antigravity' COLLATE BINARY
            AND account_id=? COLLATE BINARY AND account_created_at=? AND typeof(account_created_at)='integer'
            AND metric COLLATE BINARY IN ({','.join('?' for _ in METRICS)})
            AND observed_at BETWEEN ? AND ? LIMIT ?""", (uid, born, *METRICS, start, end, limit)):
        yield at, ((METRICS[metric], pct, reset),)


def _read(src, platform, targets, now, reports, budget):
    points = defaultdict(dict)
    left = min(budget[0], _MAX_ROWS)
    initial = left
    end = now * 1000 + 999
    for uid, aid, born, first in targets:
        start = first * 1000
        rows = (_codex(src, uid, start, end, left + 1, reports[aid]) if platform == "codex"
                else _agy(src, uid, born, start, end, left + 1))
        for raw, windows in rows:
            left -= 1
            if left < 0:
                raise CockpitPointsError("limit")
            if type(raw) is not int or not start <= raw <= end:
                continue
            at = raw // 1000
            for pool, pct, reset in windows:
                if type(pct) not in (int, float) or not 0 <= pct <= 100:
                    continue
                deadline = None
                if reset is not None and reset != 0:
                    duration = 7 * _DAY if pool.endswith("weekly") else 18000
                    if type(reset) is not int or not at < reset // 1000 <= at + duration + 120:
                        continue
                    deadline = reset // 1000
                # The destination stores whole seconds. Keep the newest actual
                # sample in each second. Conflicting aliases at the same
                # millisecond must never be resolved by query order.
                series = points[aid, pool]
                old = series.get(at)
                if not old or raw > old[0]:
                    series[at] = (raw, pct, deadline)
                elif raw == old[0] and old[1:] != (pct, deadline):
                    series[at] = (raw, None, None)
    budget[0] -= initial - left
    return points


def _source(home, root, platform, targets, now, reports):
    filename, table, required = _SOURCES[platform]
    try:
        uri = _uri(home, root, filename)
        if not uri:
            return
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as src:
            _prepare(src, table, required)
            budget = [_MAX_HISTORY]
            if platform == "codex":
                # Codex identity selection must consider the complete window.
                yield _read(src, platform, targets, now, reports, budget)
            else:
                start = min(item[3] for item in targets)
                for first in range(start, now + 1, _DAY):
                    end = min(first + _DAY - 1, now)
                    active = ((uid, aid, birth, max(cut, first))
                              for uid, aid, birth, cut in targets if cut <= end)
                    yield _read(src, platform, active, end, reports, budget)
        if "immutable=1" in uri and _uri(home, root, filename) != uri:
            raise CockpitPointsError("busy")
        return
    except sqlite3.Error as exc:
        rc = getattr(exc, "sqlite_errorcode", 0) & 255
        if rc in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY):
            error = "busy"
        elif rc in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
            error = "limit"
        else:
            error = "invalid"
    except PermissionError:
        error = "busy"
    except (OSError, UnicodeError):
        error = "invalid"
    raise CockpitPointsError(error)


def _long_windows(db, aid, since, now, series, report):
    # Cockpit stores *all* windows >= 7 days in weekly_remaining. Only explicit
    # official duration + reset evidence can disambiguate a 30-day cycle.
    cycles = {"30d": set(), "weekly": set()}
    exact = {"30d": set(), "weekly": set()}
    for pool, at, end, origin in db.execute("""SELECT pool,observed,deadline,source FROM local_readings
            WHERE id=? AND pool IN ('30d','weekly') AND (pool='30d' OR source IN ('codex-cli','codex-log'))
            AND observed BETWEEN ? AND ?""", (aid, since - 30 * _DAY - 120, now)):
        # A missing deadline gives no evidence about adjacent samples. It
        # must not cause an existing 30d sample to be replayed as weekly.
        if at in series:
            exact[pool].add(at)
        if origin not in ("codex-cli", "codex-log"):
            continue
        duration = (30 if pool == "30d" else 7) * _DAY
        if type(end) is int and type(at) is int and max(at, since) < end <= at + duration + 120:
            cycles[pool].add(end)
    if not cycles["30d"] and not exact["30d"]:
        yield "weekly", series
        return
    ends = {pool: sorted(values) for pool, values in cycles.items()}
    weekly, monthly = {}, {}
    for at, sample in series.items():
        if at in exact["30d"] or _covers(ends["30d"], at, 30):
            if at in exact["weekly"] or _covers(ends["weekly"], at, 7):
                report["conflicts"] += 1
                continue
            monthly[at] = sample
        else:
            weekly[at] = sample
    yield "weekly", weekly
    yield "30d", monthly


def _covers(ends, at, days):
    pos = bisect_right(ends, at)
    return pos < len(ends) and ends[pos] <= at + days * _DAY


def backfill(db, home: Path, root: Path, platform: str, ids: dict, since: int, now: int,
             created: dict | None = None, *, details: dict | None = None) -> dict:
    """Append missing observations only. Times are Unix seconds, both ends inclusive.

    ids and optional source creation times are keyed by original UID. Missing
    history is normal. Source errors are busy, invalid, limit or unsafe. Local
    DB errors propagate to the transaction owner. No raw source IDs are stored.
    On success details receives this call's counts per validated local account.
    Rejected mappings count as global conflicts without an account assignment.
    """
    stats = dict(added=0, conflicts=0, existing=0)
    if (platform not in _SOURCES or type(since) is not int or type(now) is not int
            or not 0 <= since <= now < 32503680000 or not isinstance(ids, dict)
            or created is not None and not isinstance(created, dict)
            or details is not None and not isinstance(details, dict)):
        raise CockpitPointsError("invalid")
    if len(ids) > 1024:
        raise CockpitPointsError("limit")
    targets = list(_targets(db, ids, platform, created, since, now, stats))
    if not targets:
        return stats
    reports = {aid: dict(readings=0, existing=0, conflicts=0, first=None, last=None, pools={})
               for _, aid, _, _ in targets}
    # If a late chunk fails the source must contribute no rows at all.
    # The caller still owns the outer transaction on both success and failure.
    if not db.in_transaction:
        db.execute("BEGIN")
    db.execute("SAVEPOINT history_readings")
    try:
        with closing(_source(Path(home), Path(root), platform, targets, now, reports)) as batches:
            for batch in batches:
                _store_batch(db, batch, since, now, reports)
                del batch
    except BaseException:
        db.execute("ROLLBACK TO history_readings")
        raise
    finally:
        db.execute("RELEASE history_readings")
    for report in reports.values():
        stats["added"] += report["readings"]
        stats["existing"] += report["existing"]
        stats["conflicts"] += report["conflicts"]
    if details is not None:
        details.update(reports)
    return stats


def _store_batch(db, points, since, now, reports):
    for (aid, key), series in points.items():
        report = reports[aid]
        if key == "weekly":
            for pool, samples in _long_windows(db, aid, since, now, series, report):
                _store_pool(db, aid, pool, samples, report)
        else:
            _store_pool(db, aid, key, series, report)


def _store_pool(db, aid, pool, samples, report):
    # Remove collisions directly from this batch. A second full dictionary of
    # old observations is unnecessary even on repeated imports of dense data.
    for at in [t for t, (_, pct, _) in samples.items() if pct is None]:
        del samples[at]
        report["conflicts"] += 1
    if not samples:
        return
    for at, value, deadline in db.execute("""SELECT observed,remaining,deadline FROM local_readings
            WHERE id=? AND pool=? AND observed BETWEEN ? AND ?""",
            (aid, pool, min(samples), max(samples))):
        sample = samples.pop(at, None)
        if sample is not None:
            _, pct, reset = sample
            different = value != pct or (reset is not None and deadline is not None and deadline != reset)
            report["conflicts" if different else "existing"] += 1
    if not samples:
        return
    count = db.executemany("""INSERT INTO local_readings(id,pool,observed,remaining,deadline,source)
        VALUES (?,?,?,?,?,'imported') ON CONFLICT(id,pool,observed) DO NOTHING""",
        ((aid, pool, at, pct, reset) for at, (_, pct, reset) in samples.items())).rowcount
    # All observed keys were checked inside this same transaction. Never
    # publish a guessed time span if a write was skipped unexpectedly.
    if count != len(samples):
        raise sqlite3.IntegrityError("incomplete quota batch")
    report["readings"] += count
    report["pools"][pool] = report["pools"].get(pool, 0) + count
    lo, hi = min(samples), max(samples)
    report["first"] = lo if report["first"] is None else min(report["first"], lo)
    report["last"] = hi if report["last"] is None else max(report["last"], hi)
