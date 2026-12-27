"""Sparse request fallback for the account ledger.

Persist missing count tuples and, for collisions only, the exact companion
that already consumed a native call. Recheck coverage at read time because
the local scan can catch up after an import. No transcript, project,
absolute path or raw session ID is stored.
"""
from __future__ import annotations

from collections import Counter, namedtuple
from functools import lru_cache
from hashlib import sha256
import re

import account_antigravity as ag
import account_identity as identity
from quota_cockpit_points import CockpitPointsError

_TABLE = """CREATE TABLE IF NOT EXISTS cockpit_requests(
    platform TEXT NOT NULL, fingerprint BLOB NOT NULL, origin BLOB NOT NULL,
    at INTEGER NOT NULL, model TEXT NOT NULL, inp INTEGER NOT NULL, cached INTEGER NOT NULL,
    out INTEGER NOT NULL, thoughts INTEGER NOT NULL,
    PRIMARY KEY(platform,fingerprint)) WITHOUT ROWID"""
_INSERT = "INSERT INTO cockpit_requests VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING"
_SELECT = """SELECT fingerprint,origin,at,model,inp,cached,out,thoughts FROM cockpit_requests
    WHERE platform=? AND at BETWEEN ? AND ? ORDER BY at"""
_MODEL = re.compile(r"[\w./:() +_-]{1,120}")
_MAX = 100_000_000


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='cockpit_requests'").fetchone())


def _store(db, rows):
    if not rows:
        return 0
    db.execute(_TABLE)
    db.execute("CREATE INDEX IF NOT EXISTS cockpit_requests_at ON cockpit_requests(platform,at)")
    return db.executemany(_INSERT, rows).rowcount


def _safe(model, inp, cached, out, thoughts=0):
    return (isinstance(model, str) and _MODEL.fullmatch(model) and model.isprintable()
            and not model.startswith("group/") and not any(
                type(n) is not int or not 0 <= n <= _MAX for n in (inp, cached, out, thoughts))
            and cached <= inp and inp + out + thoughts > 0)


@lru_cache(maxsize=512)
def _session(name):
    return sha256(("quotalens:codex:session:" + name).encode()).digest()


def _codex_native(events, exact, first, now, wanted):
    buckets = set()
    counts = set()
    for e in events:
        if e.instance != identity._DEFAULT:
            continue
        if isinstance(e.session, str) and e.session:
            if e.at in wanted:
                key = identity._request_key(e, first, now)
                if key in exact:
                    exact[key] += 1
                    if exact[key] == 1:
                        # Reserve a single native request for its exact row.
                        # Extra indistinguishable copies remain ambiguous.
                        continue
            buckets.add((e.at, _session(e.session)))
        if identity.valid_counts(e):
            counts.add((e.at, e.inp, e.cached, e.out))
    return buckets, counts


def _covered(buckets, counts, at, origin, inp, cached, out):
    # Different collectors can round an ISO timestamp to opposite seconds.
    # In a collision we keep the native event, even if its served model,
    # routing metadata, or fork/session identity was subsequently corrected.
    return ((at, origin) in buckets or any((t, inp, cached, out) in counts for t in (at, at-1, at+1)))


def codex_requests(db, core, candidates, first, now, *, rejected=None):
    import account_usage as usage
    if not candidates:
        return {}
    if core is None:
        raise CockpitPointsError("native")
    warnings = []
    native, _, damaged = usage.tokei_events(core, first, now, warnings)
    if damaged or warnings:
        raise CockpitPointsError("native")
    keys = [identity._request_key(e, first, now)
            if e.instance == identity._DEFAULT and _safe(e.model, e.inp, e.cached, e.out)
            else None for e in candidates]
    frequency = Counter(keys)
    exact = {key: 0 for key, n in frequency.items() if key is not None and n == 1}
    wanted = {e.at for e in candidates if type(e.at) is int}
    buckets, counts = _codex_native(native, exact, first, now, wanted)
    rows, existing, conflicts = [], 0, 0
    previous, changed_slots = set(), set()
    if available(db):
        for key, origin, at in db.execute("""SELECT fingerprint,origin,at FROM cockpit_requests
                WHERE platform='codex' AND at BETWEEN ? AND ?""", (first, now)):
            if key in exact:
                previous.add(key)
            else:
                changed_slots.add((origin, at))
    need_companions = any(n == 1 and key not in previous for key, n in exact.items())
    overlap_slots, overlap_counts = set(), set()
    for pos, (key, e) in enumerate(zip(keys, candidates, strict=True)):
        if key is None:
            conflicts += 1
            if rejected is not None:
                rejected.add(pos)
            continue
        if frequency[key] > 1:
            # Pass both duplicates on so a previous proof can be challenged.
            conflicts += 1
            continue
        if exact[key] == 1:
            existing += 1
            continue
        origin = _session(e.session)
        if _covered(buckets, counts, e.at, origin, e.inp, e.cached, e.out):
            # A near collision is enough to avoid a second charge but cannot
            # identify a native request for the per-account recovery preview.
            if rejected is not None:
                rejected.add(pos)
                conflicts += 1
            else:
                existing += 1
            continue
        slot = (origin, e.at)
        if key not in previous and slot in changed_slots:
            # Without the old tuple in this batch, a revised count in the
            # same session second is not proof of an additional call.
            conflicts += 1
            if rejected is not None:
                rejected.add(pos)
            continue
        if need_companions:
            overlap_slots.add((e.at, origin))
            overlap_counts.add((e.at, e.inp, e.cached, e.out))
        if key in previous:
            existing += 1
            continue
        rows.append(("codex", key, origin, e.at, e.model, e.inp, e.cached, e.out, 0))
    added = _store(db, rows)
    # Otherwise the next report, no longer seeing this source batch, would
    # pair a near neighbour to the already consumed native call again.
    if overlap_slots:
        companions = []
        for key, e in zip(keys, candidates, strict=True):
            if exact.get(key) == 1 and key not in previous:
                origin = _session(e.session)
                if _covered(overlap_slots, overlap_counts, e.at, origin, e.inp, e.cached, e.out):
                    companions.append(("codex", key, origin, e.at, e.model, e.inp, e.cached, e.out, 0))
        _store(db, companions)
    return dict(requests=added, existing=existing + len(rows) - added, conflicts=conflicts)


def _pair_codex(pending, native, feature, offsets):
    """Consume both sides of a match. Each pass is linear even for a busy second."""
    if not pending or not native:
        return
    slots = {}
    for pos, (at, origin, counts) in native.items():
        label = feature(origin, counts)
        if label is not None:
            slots.setdefault((at, label), []).append(pos)
    # _SELECT supplies increasing seconds. Consume the oldest compatible
    # second first: if all fork timestamps shifted by one second, grabbing
    # the middle pair first can leave an extra charge at the end of the run.
    matched = []
    for key, (at, origin, counts, _) in pending.items():
        label = feature(origin, counts)
        for offset in offsets:
            if positions := slots.get((at + offset, label)):
                del native[positions.pop()]
                matched.append(key)
                break
        if not native:
            break
    for key in matched:
        del pending[key]


def _match_codex(pending, events, start, now):
    # Reserve exact matches across the entire batch before an earlier row can
    # claim the same native call by session or a one-second rounding collision.
    stamps = {row[0] for row in pending.values()}
    exact, native = set(), {}
    for pos, e in enumerate(events):
        at = e.at
        if (e.instance != identity._DEFAULT or type(at) is not int
                or at not in stamps and at - 1 not in stamps and at + 1 not in stamps):
            continue
        if at in stamps:
            key = identity._request_key(e, start, now)
            if key in pending and key not in exact:
                exact.add(key)
                continue
        if getattr(e, "recovered_key", None) is not None:
            continue
        origin = _session(e.session) if isinstance(e.session, str) and e.session else None
        counts = (e.inp, e.cached, e.out) if identity.valid_counts(e) else None
        native[pos] = at, origin, counts
    for key in exact:
        del pending[key]
    # Preserve the importer's collision guards for corrected models, routes,
    # counts and fork IDs. Approximate matches only suppress a fallback here.
    # They never copy the fallback's fingerprint or owner to a native row.
    _pair_codex(pending, native, lambda origin, counts: (origin, counts), (-1, 0, 1))
    _pair_codex(pending, native, lambda origin, counts: origin, (0,))
    _pair_codex(pending, native, lambda origin, counts: counts, (-1, 0, 1))


def merge_codex(db, events, start, now):
    """Return a new list only if the report still needs offline fallbacks."""
    from account_usage import Event
    if not available(db):
        return events, 0
    pending = {}
    for key, origin, at, model, inp, cached, out, thoughts in db.execute(_SELECT, ("codex", start, now)):
        if (type(key) is bytes and len(key) == 32 and type(origin) is bytes and len(origin) == 32
                and type(at) is int and type(thoughts) is int and thoughts == 0
                and _safe(model, inp, cached, out)):
            pending[key] = at, origin, (inp, cached, out), model
    if pending and events:
        _match_codex(pending, events, start, now)
    extra = [Event(at, identity._DEFAULT, origin.hex(), model, *counts, recovered_key=key)
             for key, (at, origin, counts, model) in pending.items()]
    if not extra:
        return events, 0
    return sorted(events + extra, key=lambda e: e.at), len(extra)


_DESKTOP = "/.gemini/antigravity"
_INSTANCES = "/appdata/local/cockpittools-antigravity/"
_INSTANCE = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_AGCoverage = namedtuple("_AGCoverage", "stamps concurrent counts origins matched")


def _desktop(path):
    """Match the two layouts in collector.rs recovery_tags, without touching disk."""
    if not isinstance(path, str):
        return None
    path = ag._path_key(path)
    if (not path.endswith(_DESKTOP) or not re.match(r"^(?:[a-z]:)?/[^/]", path)
            or not path.isprintable() or any(p in ("", ".", "..") for p in path.split("/")[1:])):
        return None
    base = path[:-len(_DESKTOP)]
    if _INSTANCES in base:
        home, _, instance = base.rpartition(_INSTANCES)
        if home and _INSTANCE.fullmatch(instance):
            return home, instance
        return None
    return (base, "default") if base else None


def _agy_native(records, sources, candidates):
    # A digest mismatch alone cannot distinguish a mirror, redirected home
    # or Windows short name. Recognize only roots proved by ledger metadata.
    # A UUID path also identifies that same profile's default desktop path.
    paths, origins = {}, {}
    for path in set(sources.values()):
        role = _desktop(path)
        if role:
            home, instance = role
            paths[path] = role
            origins[bytes.fromhex(ag._source_id(path))] = role
            if instance != "default":
                origins[bytes.fromhex(ag._source_id(home + _DESKTOP))] = (home, "default")
    for origin, role in origins.items():
        paths["digest:" + origin.hex()] = role
    # There is no common response key between the two collectors. A complete
    # tuple, including the original desktop, must identify just one message.
    expected = {}
    if origins:
        for key, origin, at, model, inp, cached, out, thoughts in candidates:
            if origin in origins:
                exact = (origin, at, model, inp, cached, out + thoughts)
                if expected.setdefault(exact, key) != key:
                    expected[exact] = None
    matched = set()
    by_role = {role: origin for origin, role in origins.items()}
    stamps, concurrent, counts = {}, set(), {}
    wanted = {row[2] for row in candidates}
    for key, (at, model, inp, cached, out, _) in records.items():
        if key.startswith("cockpit:") or (at not in wanted and at-1 not in wanted and at+1 not in wanted):
            continue
        role = paths.get(sources.get(key))
        consumed = None
        if role:
            origin = by_role[role]
            match = expected.get((origin, at, model, inp, cached, out))
            if match is not None and match not in matched:
                matched.add(match)
                consumed = origin
                # Keep the profile witness. Reserving a call for a sibling
                # on this desktop cannot validate an unknown desktop.
                role = (role[0], None)
        signature = (at, inp, out)
        if counts.setdefault(signature, consumed) != consumed:
            counts[signature] = None
        first = stamps.setdefault(at, role)
        if first != role:
            if not first or not role or first[0] != role[0]:
                stamps[at] = None
            else:
                concurrent.add((at, role))
    return _AGCoverage(stamps, concurrent, counts, origins, matched)


def _agy_covered(native, key, at, origin, inp, out):
    stamps, concurrent, counts, origins, matched = native
    if key in matched:
        return True
    # Different rounding, model labels or cache breakdowns are not proof of
    # separate calls. Suppress potential mirrored counts across all roots.
    if any(counts.get((t, inp, out), origin) != origin for t in (at, at - 1, at + 1)):
        return True
    if at not in stamps:
        return False
    first, role = stamps[at], origins.get(origin)
    return (not first or not role or first[0] != role[0] or first == role
            or (at, role) in concurrent)


def _agy_candidates(home, candidates, first, now):
    conflicts = 0
    ready = []
    if candidates:
        profile = ag._path_key(str(home))
        allowed = {}
        for digest, row, path in candidates:
            at, model, inp, out, cached, thoughts = row
            if path not in allowed:
                role = _desktop(path)
                allowed[path] = bytes.fromhex(ag._source_id(path)) if role and role[0] == profile else None
            source = allowed[path]
            if (type(at) is not int or not first <= at <= now or not _safe(model, inp, cached, out, thoughts)
                    or not source or not digest):
                conflicts += 1
                continue
            key = sha256(("quotalens:antigravity:" + digest).encode()).digest()
            ready.append((key, source, at, model, inp, cached, out, thoughts))
    return ready, conflicts


def _agy_store(db, ready, native):
    rows, companions = [], []
    overlap_slots, overlap_counts = set(), set()
    matched = native.matched if native else None
    for item in ready:
        key, source, at, _, inp, _, out, thoughts = item
        if native and _agy_covered(native, key, at, source, inp, out + thoughts):
            continue
        rows.append(("antigravity", *item))
        if matched:
            overlap_slots.add((at, source))
            overlap_counts.add((at, inp, out + thoughts))
    if matched and overlap_slots:
        for item in ready:
            key, source, at, _, inp, _, out, thoughts = item
            if key in matched and ((at, source) in overlap_slots or any(
                    (t, inp, out + thoughts) in overlap_counts for t in (at-1, at, at+1))):
                companions.append(("antigravity", *item))
        _store(db, companions)
    return _store(db, rows)


def agy_requests(db, home, root, first, now):
    import quota_cockpit_agy as owners
    from quota_cockpit_cache import read_events
    ledgers = owners._events(home, first, now)
    ready, conflicts = _agy_candidates(home, read_events(home, root, first, now), first, now)
    saved = available(db) and db.execute("""SELECT 1 FROM cockpit_requests
        WHERE platform='antigravity' AND at BETWEEN ? AND ? LIMIT 1""", (first, now)).fetchone()
    native = _agy_native(ledgers[0], ledgers[1], ready) if ready and ledgers[0] else None
    added = _agy_store(db, ready, native)
    existing = len(ready) - added
    # A previous batch can contain additional companions. Recheck the
    # persisted set, not just the rows still in Cockpit's rolling cache.
    if saved:
        native = None
    del ready
    merge_agy(db, ledgers, first, now, ({}, {}), native=native)
    return dict(requests=added, existing=existing, conflicts=conflicts), ledgers


def _agy_saved(db, start, now):
    for row in db.execute(_SELECT, ("antigravity", start, now)):
        key, origin, at, model, inp, cached, out, thoughts = row
        if (type(key) is bytes and len(key) == 32 and type(origin) is bytes and len(origin) == 32
                and type(at) is int and _safe(model, inp, cached, out, thoughts)):
            yield row


def _agy_recheck(rows, records, sources, native):
    if native is not None or not records:
        for row in rows:
            yield row, native
        return
    # Only buffer potential collisions. The usual missing offline interval
    # has no native rows at all and can be streamed from SQLite as before.
    stamps, pending = None, []
    for row in rows:
        if stamps is None:
            stamps = {e[0] for key, e in records.items() if not key.startswith("cockpit:")}
        at = row[2]
        if at in stamps or at - 1 in stamps or at + 1 in stamps:
            pending.append(row)
        else:
            yield row, None
    if pending:
        del stamps
        coverage = _agy_native(records, sources, pending)
        for row in pending:
            yield row, coverage


def merge_agy(db, ledgers, start, now, pricing, *, native=None):
    if ledgers is None or not available(db):
        return 0
    records, sources, _ = ledgers
    added = 0
    saved = _agy_saved(db, start, now)
    for row, coverage in _agy_recheck(saved, records, sources, native):
        key, origin, at, model, inp, cached, out, thoughts = row
        name = "cockpit:" + key.hex()
        if coverage and _agy_covered(coverage, key, at, origin, inp, out + thoughts):
            # Rechecking a previously merged ledger may now find the native
            # call. Drop only our own matching fallback from the report.
            if (sources.get(name) == "digest:" + origin.hex() and name in records
                    and records[name][:5] == (at, model, inp, cached, out + thoughts)):
                del records[name], sources[name]
            continue
        if name in records:
            continue
        event = ag._read_event([at, model, inp, out, cached, thoughts], start, now, pricing)
        if event:
            records[name] = event
            sources[name] = "digest:" + origin.hex()
            added += 1
    return added


def returning_agy_owners(db, records, sources, resolved, unverified):
    """Preserve a recovered identity when a late native row wins the count.

    This is a report-only match, never a binding. A timestamp or model alone
    cannot join two accounts. Require exactly one record on each side and
    equality of the full original source digest, second, model and counts.
    """
    if not records or not available(db):
        return
    earliest = min(e[0] for e in records.values())
    latest = max(e[0] for e in records.values())
    backups = {}
    for key, origin, at, model, inp, cached, out, thoughts in db.execute(_SELECT, ("antigravity", earliest, latest)):
        if type(key) is not bytes or type(origin) is not bytes or not _safe(model, inp, cached, out, thoughts):
            continue
        exact = (origin.hex(), at, model, inp, cached, out + thoughts)
        backups[exact] = None if exact in backups else key
    if not backups:
        return
    candidates = {}
    locations = {}
    for key, (at, model, inp, cached, out, _) in records.items():
        path = sources.get(key)
        if key.startswith("cockpit:") or not path:
            continue
        if path not in locations:
            locations[path] = (path[7:] if re.fullmatch(r"digest:[a-f0-9]{64}", path) else ag._source_id(path))
        exact = (locations[path], at, model, inp, cached, out)
        if backups.get(exact):
            candidates[exact] = None if exact in candidates else key
    for exact, key in candidates.items():
        if not key or key in resolved or key in unverified:
            continue
        event = ag._digest("antigravity:event:cockpit:" + backups[exact].hex())
        row = db.execute("SELECT owner FROM agy_ownership WHERE event=? AND at=?", (event, exact[1])).fetchone()
        if row and isinstance(row[0], str) and re.fullmatch("[a-f0-9]{16}", row[0]):
            resolved[key] = row[0]
