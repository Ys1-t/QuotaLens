"""One-shot recovery of missing Antigravity request owners in the caller's transaction.

Cockpit v1.6.9 account_usage_attribution.rs records consecutive same-process
observations for exact desktop roots. Its switch log and quota-drop heuristic
cannot identify the source of a request and are intentionally not consulted.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import account_antigravity as ag, quota_local as local, quota_cockpit_points as files
    from .quota_local_agy import FRESH
else:
    import account_antigravity as ag
    import quota_local as local
    import quota_cockpit_points as files
    from quota_local_agy import FRESH


class BackfillError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_INSTANCE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/\.gemini/antigravity")
_SHARD = re.compile(r"gemini(?:\.b\d{3})?\.[a-f0-9]{16}\.json")


def _check(path: Path, *, directory=False, limit=None):
    if not files._checked(path, directory=directory):
        return False
    if limit and path.lstat().st_size > limit:
        raise BackfillError("limit")
    return True


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise BackfillError("invalid")
    return data


def _read(path: Path):
    if not _check(path, limit=ag._TOKEN_LEDGER_LIMIT):
        return {}
    with path.open("rb") as stream:
        raw = stream.read(ag._TOKEN_LEDGER_LIMIT + 1)
    if len(raw) > ag._TOKEN_LEDGER_LIMIT:
        raise BackfillError("limit")
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise BackfillError("invalid")
    return obj


def _home_names(home):
    # Some Windows launchers pass an 8.3 USERPROFILE while Cockpit stores
    # the long name. Only resolve our own already-validated home, never a
    # path taken from the history file.
    base = ag._path_key(str(home))
    expanded = ag._path_key(str(home.resolve(strict=True))) if "~" in str(home) and home.drive else base
    return base, expanded


def _intervals(names, root, first, now):
    # v1.6.9 antigravity_token_usage/account_cost.rs:13-34 (Windows).
    # Compare strings only. Never follow any source directory supplied in JSON.
    base, expanded = names
    default = base + "/.gemini/antigravity"
    instances = base + "/appdata/local/cockpittools-antigravity/"
    spans = defaultdict(list)
    for name, rows in _read(root / "account_usage_attribution.json").items():
        if not name.startswith("antigravity:"):
            continue
        source = ag._path_key(name.split(":", 1)[1])
        if base != expanded and source.startswith(expanded + "/"):
            source = base + source[len(expanded):]
        if source != default and not (source.startswith(instances) and _INSTANCE.fullmatch(source[len(instances):])):
            continue
        if not isinstance(rows, list):
            raise BackfillError("invalid")
        for item in rows:
            if not isinstance(item, dict):
                raise BackfillError("invalid")
            begin, end, uid = item.get("from"), item.get("to"), item.get("account_id")
            if end is None:  # No observation proving an end.
                continue
            if type(begin) is not int or type(end) is not int or not isinstance(uid, str):
                raise BackfillError("invalid")
            if not 0 < begin < end < (now + 1) * 1000 or end <= first * 1000:
                continue
            # Tokei retains whole seconds. A fractional cut cannot establish
            # ownership of the second containing it, including on overlaps.
            start, stop = max(first, (begin+999)//1000), end//1000
            if start < stop:
                spans[source].append((start, stop, uid))
            for edge in (begin, end):
                if edge % 1000:
                    spans[source].append((edge//1000, edge//1000+1, ""))
    return spans


def _locations(names, spans):
    """Prefer one desktop identity even if the same home has two Windows names."""
    origins, paths = {}, {}
    for path in spans:
        suffix = path[len(names[0]):]
        for base in set(names):
            location = base + suffix
            digest = ag._source_id(location)
            origins[digest] = path
            paths[location] = paths["digest:" + digest] = path
    return origins, paths


def _matches(db, home, root, ids, now, created):
    # An address reservation alone does not authorize attribution.
    accounts = {aid: created for aid, created in db.execute("""
        SELECT id,created FROM local_accounts a WHERE platform='antigravity'
        AND NOT EXISTS (SELECT 1 FROM local_settings WHERE key='reserved:'||a.id AND value=1)
        """) if type(created) is int and 0 <= created <= now}
    births = defaultdict(set)
    uri = files._uri(home, root, "antigravity_accounts.sqlite") if created is None else None
    if uri:
        with closing(sqlite3.connect(uri, uri=True, timeout=.3)) as source:
            files._prepare(source, "summaries", {"account_id", "created_at", "source"})
            for uid, at in source.execute("SELECT account_id,created_at FROM summaries WHERE source=0"):
                if uid in ids:
                    if type(at) is not int or not 0 <= at <= now:
                        raise BackfillError("invalid")
                    births[uid].add(at)
    counts = Counter(aid for aid in ids.values() if isinstance(aid, str))
    accepted = {}
    for uid, aid in ids.items():
        if (not isinstance(uid, str) or not 0 < len(uid) <= 255 or not uid.isprintable()
                or not isinstance(aid, str) or not re.fullmatch("[0-9a-f]{16}", aid)
                or aid not in accounts or counts[aid] != 1):
            continue
        # A reused raw ID must never merge two account generations.
        if uri and len(births[uid]) != 1:
            continue
        born = created.get(uid) if created is not None else next(iter(births[uid]), 0)
        if (type(born) is not int or not 0 <= born <= now
                or born and accounts[aid] and born != accounts[aid]):
            continue
        accepted[uid] = aid, max(born, accounts[aid])
    return accepted


def _events(home, first, now):
    # Use exactly the same cross-installation IDs and v1/v2 aliases as the
    # account report. Never import if part of that join is malformed.
    roots = []
    for root in (home / ".tokei", home / ".tokei-accounts"):
        if not _check(root, directory=True):
            continue
        roots.append(root)
        _check(root / ag.LEDGER, limit=ag._TOKEN_LEDGER_LIMIT)
        folder = root / "cache" / "scan_cache.d"
        if not _check(folder.parent, directory=True) or not _check(folder, directory=True):
            continue
        manifest = _read(folder / "manifest.json")
        names = manifest.get("shards", {}).get("gemini", [])
        for name in ([names] if isinstance(names, str) else names):
            if not isinstance(name, str) or not _SHARD.fullmatch(name):
                raise BackfillError("unsafe")
            if not _check(folder / name, limit=ag._TOKEN_LEDGER_LIMIT):
                raise BackfillError("busy")
    warnings = []
    data = ag._ledgers(roots, first, now, warnings, ({}, {}))
    if warnings:
        raise BackfillError("invalid")
    return data


def _coverage(rows, requests):
    """Walk half-open intervals and sorted requests without expanding seconds."""
    changes = sorted((at, step, uid) for start, stop, uid in rows if start < stop
                     for at, step in ((start, 1), (stop, -1)))
    active = Counter()
    index = 0
    for at, _ in requests:
        while index < len(changes) and changes[index][0] <= at:
            _, step, uid = changes[index]
            active[uid] += step
            if not active[uid]:
                del active[uid]
            index += 1
        yield None if not active else next(iter(active)) if len(active) == 1 else ""


def _native_spans(db, origins, first, now):
    protected = defaultdict(list)
    for source, start, stop, aid in db.execute(
            "SELECT source,start,stop,aid FROM agy_bindings WHERE stop>? AND start<?", (first, now)):
        if source in origins:
            protected[origins[source]].append((start, stop, aid))
    # An ongoing observation can still form a local interval next tick.
    for source, at, aid in db.execute("SELECT source,observed,aid FROM agy_live"):
        if source in origins:
            protected[origins[source]].append((at, now if aid and now-at <= FRESH else at+1, aid))
    return protected


def _overlap(db, origins, requests, records, prior):
    """An exact late native counterpart is not a second recovered owner.

    Compare the same tuple as quota_cockpit_usage.returning_agy_owners. Use
    matches only to veto a duplicate, never to infer a new owner. Keys from
    different desktops remain independent even at the same second.
    """
    if not any(not key.startswith("cockpit:") for group in requests.values() for _, key in group):
        return set(), {}
    visible = defaultdict(list)
    known = {}

    def remember(exact, key):
        event = ag._digest("antigravity:event:" + key)
        if event in prior and known.setdefault(exact, prior[event]) != prior[event]:
            known[exact] = None

    first, last = None, None
    for path, group in requests.items():
        for at, key in group:
            if key.startswith("cockpit:"):
                exact = (path, *records[key][:5])
                visible[exact].append(key)
                remember(exact, key)
            else:
                first = at if first is None else min(first, at)
                last = at if last is None else max(last, at)
    if prior and db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='cockpit_requests'").fetchone():
        # Previously imported rows may now be hidden by native data. Check
        # the local index only, without re-reading the external scan cache.
        if __package__:
            from . import quota_cockpit_usage as usage
        else:
            import quota_cockpit_usage as usage
        for key, origin, at, model, inp, cached, out, thoughts in db.execute(
                usage._SELECT, ("antigravity", first, last)):
            if (isinstance(key, bytes) and len(key) == 32 and isinstance(origin, bytes)
                    and origin.hex() in origins and usage._safe(model, inp, cached, out, thoughts)):
                remember((origins[origin.hex()], at, model, inp, cached, out + thoughts), "cockpit:" + key.hex())
    skipped, protected = set(), {}
    if visible or known:
        for path, group in requests.items():
            for _, key in group:
                if not key.startswith("cockpit:"):
                    exact = (path, *records[key][:5])
                    skipped.update(visible.get(exact, ()))
                    if exact in known:
                        protected[key] = known[exact]
    return skipped, protected


def _disputed_aliases(records, aliases, sources, paths):
    # The ordinary ledger join already rejects ambiguous aliases. A caller
    # supplying a merged ledger must not let iteration order pick a winner.
    claimed, disputed = {}, set()
    for key, linked in aliases.items():
        if key not in records:
            continue
        for other in linked:
            if other == key:
                continue
            if other in records:
                disputed.update((key, other))
            if claimed.setdefault(other, key) != key:
                disputed.update((key, claimed[other]))
            if other in sources and paths.get(sources[other]) != paths.get(sources.get(key)):
                disputed.add(key)
    return disputed


def _backfill(db, home, root, ids, since, now, ledgers, created, by_account):
    result = dict(added=0, conflicts=0)
    if (type(since) is not int or type(now) is not int or not 0 <= since <= now < 32503680000
            or not isinstance(ids, dict) or created is not None and not isinstance(created, dict)):
        raise BackfillError("invalid")
    if len(ids) > 1024:
        raise BackfillError("limit")
    if (not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\\\"))
            or root not in (home / ".cockpit_tools", home / ".antigravity_cockpit")):
        raise BackfillError("unsafe")
    first = max(1, since, now-ag.RETENTION, local.setting(db, "initialized"))
    if not ids:
        return result, "no_accounts"
    if first >= now:
        return result, "no_requests"
    if not all(_check(folder, directory=True) for folder in (*reversed(root.parents), root)):
        return result, "no_evidence"
    names = _home_names(home)
    spans = _intervals(names, root, first, now)
    if not any(uid for rows in spans.values() for _, _, uid in rows):
        return result, "no_evidence"
    matches = _matches(db, home, root, ids, now, created)
    if not matches:
        return result, "no_accounts"
    records, sources, aliases = ledgers if ledgers is not None else _events(home, first, now)
    # A caller may have kept only the source digest. Resolve it to
    # one of the approved, actually observed roots, never to arbitrary paths.
    origins, paths = _locations(names, spans)
    requests = defaultdict(list)
    in_range = source_conflict = False
    for key, event in records.items():
        if type(event[0]) is not int or not first <= event[0] < now:
            continue
        in_range = True
        if key in sources and sources[key] is None:
            source_conflict = True
        source = paths.get(sources.get(key))
        if source:
            requests[source].append((event[0], key))
    if not requests:
        return result, "conflict" if source_conflict else "no_match" if in_range else "no_requests"

    # Include reverse aliases too. Empty owners are permanent conflict markers.
    prior = {}
    for event, at, owner, parent in db.execute(
            "SELECT event,at,owner,canonical FROM agy_ownership WHERE at BETWEEN ? AND ?",
            (now-ag.RETENTION, now)):
        evidence = (at, owner)
        for item in (event, parent) if parent else (event,):
            # A disagreement in either the time or owner blocks all aliases.
            if prior.setdefault(item, evidence) != evidence:
                prior[item] = None
    skipped, protected = _overlap(db, origins, requests, records, prior)
    disputed = _disputed_aliases(records, aliases, sources, paths)
    local_spans = _native_spans(db, origins, first, now)
    additions = []
    covered = False
    for path, group in requests.items():
        group.sort()
        for (at, key), uid, native in zip(group, _coverage(spans[path], group), _coverage(local_spans[path], group)):
            if uid is None or key in skipped:
                continue
            if not uid or key in disputed:
                result["conflicts"] += 1
                continue
            if uid not in matches:
                continue
            aid, born = matches[uid]
            if at < born:
                continue
            events = [ag._digest("antigravity:event:" + item)
                      for item in dict.fromkeys((key, *aliases.get(key, ())))]
            existing = [prior[item] for item in events if item in prior]
            if key in protected:
                existing.append(protected[key])
            if native is not None or existing:
                covered = True
                result["conflicts"] += int(native not in (None, aid)
                                           or any(value != (at, aid) for value in existing))
                continue
            for item in events:
                additions.append((item, at, aid, "" if item == events[0] else events[0]))
                prior[item] = (at, aid)
            result["added"] += 1
            if by_account is not None:
                row = by_account.setdefault(aid, dict(owners=0, first=at, last=at, tokens=0))
                row["owners"] += 1
                # The normalized input includes cache reads, and the output
                # already includes reasoning. Count the primary request once.
                event = records[key]
                row["tokens"] += event[2] + event[4]
                row["first"] = min(at, row["first"])
                row["last"] = max(at, row["last"])
    if additions:
        saved = db.executemany("INSERT INTO agy_ownership(event,at,owner,canonical) VALUES(?,?,?,?)", additions)
        if saved.rowcount != len(additions):
            raise BackfillError("invalid")
        return result, None
    if result["conflicts"]:
        return result, "conflict"
    return result, "already_covered" if covered else "no_match"


def backfill(db: sqlite3.Connection, home: Path, root: Path, ids: dict[str, str], since: int, now: int,
             *, ledgers=None, created: dict | None = None, details: dict | None = None) -> dict:
    """Add only missing request owners. The caller owns the transaction.

    Optional ledgers is a pre-joined (records, sources, aliases) from ag._ledgers.
    Optional created maps raw IDs to the source generation already verified by the caller.
    Optional details receives only new request counts, tokens and times by local account,
    and an empty-result reason. Never publish staged counts if a write fails.
    """
    if details is not None:
        if not isinstance(details, dict):
            raise BackfillError("invalid")
        details.clear()
    by_account = {} if details is not None else None
    try:
        result, reason = _backfill(db, Path(home), Path(root), ids, since, now, ledgers, created, by_account)
        if details is not None:
            details.update(byAccount=by_account, reason=reason)
        return result
    except files.CockpitPointsError as exc:
        code = exc.code
    except sqlite3.OperationalError as exc:
        rc = getattr(exc, "sqlite_errorcode", 0) & 255
        if rc in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY):
            code = "busy"
        elif rc in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
            code = "limit"
        else:
            code = "invalid"
    except PermissionError:
        code = "unsafe"
    except OSError:
        code = "busy"
    except (sqlite3.Error, TypeError, ValueError, RecursionError, OverflowError, KeyError, IndexError, AttributeError):
        code = "invalid"
    raise BackfillError(code)
