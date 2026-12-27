"""On-demand audit of Codex main-pool counters, never a ledger repair.

Read the scanner's committed per-file days, not retained ledger sources,
recovered requests or raw rollouts. The only cross-app join is a complete
local path. Neither paths nor per-file results leave this process.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import quota_cockpit_points as source, token_series
else:
    import quota_cockpit_points as source
    import token_series


_DB = "codex_session_usage.sqlite"
_MAX_FILES = 100_000
_MAX_ROWS = 750_000
_MAX_BYTES = 256 * 1024 * 1024
# Optional event replay has its own ceiling. Exceeding it must never affect
# the much cheaper, already verified per-file report.
_MATCH_FILES = 4096
_MATCH_ROWS = 150_000
_MATCH_BYTES = 96 * 1024 * 1024
_MS_EPOCH = 100_000_000_000
_MAX_INT = 2**53 - 1
_BAD = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError)


@dataclass(slots=True)
class _Trace:
    digest: bytes
    count: int
    drop: int
    size: int | None
    version: list | None


@dataclass(slots=True)
class _File:
    requests: int = 0
    tokens: int = 0
    last: int | None = None
    size: int | None = None
    trace: _Trace | None = field(default=None, repr=False, compare=False)


def _number(value):
    return type(value) is int and 0 <= value <= _MAX_INT


def _path(name):
    """Lexical only. Never resolve or stat a path supplied by either cache."""
    if not isinstance(name, str) or not 1 <= len(name) <= 32768 or not name.isprintable():
        return None
    path = name.replace("\\", "/").removeprefix("//?/")
    if re.match(r"^[a-zA-Z]:/", path):
        path = path.lower()
    elif not path.startswith("/") or path.startswith("//"):
        return None
    if any(p in ("", ".", "..") or ":" in p for p in path.split("/")[1:]):
        return None
    return sha256(path.encode()).digest()


def _cache_rows(core, state):
    # Honor the active collector configuration. No legacy-file migration,
    # stock-installation fallback or repair on a diagnostic read.
    filename = Path(getattr(core, "_SCAN_CACHE_FILE", state / "cache" / "scan_cache.json"))
    root = filename.with_suffix(".d")
    manifest = root / "manifest.json"
    if not root.is_absolute() or ".." in root.parts or str(root).startswith(("//", "\\\\")):
        raise source.CockpitPointsError("unsafe")
    for folder in (*reversed(root.parents), root):
        if not source._checked(folder, directory=True):
            raise source.CockpitPointsError("cache")
    if not source._checked(manifest):
        raise source.CockpitPointsError("cache")
    stat = manifest.stat()
    if stat.st_size > 16 * 1024 * 1024:
        raise source.CockpitPointsError("limit")
    if source._checked(filename) and filename.stat().st_mtime_ns > stat.st_mtime_ns:
        raise source.CockpitPointsError("cache")
    with manifest.open(encoding="utf-8") as stream:
        header = json.load(stream)
    if header.get("format") != 1 or header["meta"].get("v") != core._SCAN_CACHE_VERSION:
        raise source.CockpitPointsError("cache")
    names = header["shards"]["codex"]
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not names or len(names) > 512:
        raise source.CockpitPointsError("cache")
    total = 0
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"codex(?:\.b\d{3})?\.[a-f0-9]{16}\.json", name):
            raise source.CockpitPointsError("unsafe")
        part = root / name
        if not source._checked(part):
            raise source.CockpitPointsError("cache")
        size = part.stat().st_size
        total += size
        if total > _MAX_BYTES or size > 64 * 1024 * 1024:
            raise source.CockpitPointsError("limit")
        # One verified shard at a time. Canonical days already account for
        # parent replays, mirror files and overlapping pages within a session.
        yield from core._read_scan_shards(str(root), "codex", name, verify=True).items()
    if manifest.stat().st_mtime_ns != stat.st_mtime_ns:
        raise source.CockpitPointsError("busy")


def _trace(name, entry):
    # The scanner keys files by their canonical path. Hash that string here
    # instead of resolving potentially untrusted paths in the source tree.
    index = entry.get("quota_index")
    version = index.get("file") if isinstance(index, dict) else None
    return _Trace(sha256(os.path.normcase(name).encode("utf-8", "surrogatepass")).digest(),
                  entry.get("event_count"), entry.get("drop_count", 0),
                  entry.get("event_cache_size"), version)


def _sidecar(core, trace, days, start, end, budget, visit=None):
    """Replay counted cache rows. This never opens a rollout or joins a basename."""
    root = Path(core._codex_event_cache_dir())
    path = root / (trace.digest.hex() + ".jsonl")
    if not source._checked(root, directory=True) or not source._checked(path):
        raise ValueError("missing sidecar")
    size = path.stat().st_size
    count, drop = trace.count, trace.drop
    if (not _number(count) or not _number(drop) or count < drop
            or trace.size is not None and trace.size != size):
        raise ValueError("invalid sidecar")
    budget[0] -= size
    budget[1] -= count
    if min(budget) < 0 or size > 64 * 1024 * 1024:
        raise source.CockpitPointsError("limit")
    result = _File()
    whole_tokens = whole_count = 0
    with path.open(encoding="utf-8") as stream:
        if visit:
            before = core._codex_sidecar_id(os.fstat(stream.fileno()))
            if trace.version is not None and before != trace.version:
                raise ValueError("stale index")
        read = 0
        for row in core._codex_read_rows(stream, drop, count - drop):
            read += 1
            if not days[0] <= row[1] < days[1] or core._codex_is_reserve_model(row[11]):
                continue
            at = core._iso_to_epoch(row[0])
            if not at or not _number(row[6]) or not _number(row[8]):
                raise ValueError("invalid counts")
            whole_tokens += row[6] + row[8]
            whole_count += 1
            if not start <= at < end:
                continue
            result.requests += 1
            result.tokens += row[6] + row[8]
            result.last = max(at, result.last or 0)
            if visit:
                visit(at, row)
        if visit and (read != count - drop or stream.read(1)
                      or before != core._codex_sidecar_id(os.fstat(stream.fileno()))):
            raise ValueError("incomplete replay")
    return result, whole_tokens, whole_count


def _local_file(core, name, entry, days, start, end, budget):
    row = _File(trace=_trace(name, entry))
    sig = entry.get("sig")
    if isinstance(sig, str) and re.fullmatch(r"\d{1,25}:\d{1,16}", sig):
        row.size = int(sig.split(":")[1])
    if (entry.get("accounting_version") != core._CODEX_ACCOUNTING_VERSION
            or entry.get("parser_version") != core._CODEX_PARSER_VERSION):
        raise ValueError("obsolete")
    counts_known = True
    mixed = False
    for stamp, values in entry["days"].items():
        if not days[0] <= stamp < days[1]:
            continue
        main, reserve = core._codex_split_day(values)
        if not _number(main["in"]) or not _number(main["out"]):
            raise ValueError("counts")
        tokens = main["in"] + main["out"]
        row.tokens += tokens
        mixed |= bool(reserve["in"] or reserve["out"])
        covered = requests = 0
        for tiers in main.get("tier_usage", {}).values():
            for stats in tiers.values():
                if not _number(stats["tokens"]) or not _number(stats["requests"]):
                    raise ValueError("tier")
                covered += stats["tokens"]
                requests += stats["requests"]
        row.requests += requests
        counts_known &= covered == tokens and (not tokens or requests > 0)
    if row.tokens:
        last = core._iso_to_epoch(entry.get("last_event_ts"))
        if not mixed and last and start <= last < end:
            row.last = last
        if not counts_known or not row.last:
            try:
                detail, tokens, requests = _sidecar(core, row.trace, days, start, end, budget)
            except (*_BAD, source.CockpitPointsError):
                detail = None
            # A raw sidecar can still contain cross-page duplicates. The
            # scanner's final day totals always win, including on a rescan.
            if detail and tokens == row.tokens and (not counts_known or requests == row.requests):
                row.requests, row.tokens, row.last = detail.requests, detail.tokens, detail.last
            elif not counts_known or (last and not start <= last < end
                                      and days[0] <= date.fromtimestamp(last).isoformat() < days[1]):
                raise ValueError("incomplete tiers")
    return row


def _local(core, state, days, start, end):
    rows, bad = {}, set()
    incomplete = False
    budget = [_MAX_BYTES, _MAX_ROWS]
    for i, (name, entry) in enumerate(_cache_rows(core, state)):
        if i >= _MAX_FILES:
            raise source.CockpitPointsError("limit")
        if not isinstance(entry, dict) or not isinstance(entry.get("canonical"), bool):
            incomplete = True
            continue
        if not entry["canonical"]:
            continue
        key = _path(name)
        if not key or key in bad:
            incomplete = True
            continue
        try:
            row = _local_file(core, name, entry, days, start, end, budget)
            if key in rows and row != rows[key]:
                raise ValueError("conflicting path")
            if key in rows and row.trace != rows[key].trace:
                row.trace = None
        except _BAD:
            incomplete = True
            rows.pop(key, None)
            bad.add(key)
            continue
        rows[key] = row
        incomplete |= bool(row.tokens and not row.last)
    if not rows and incomplete:
        raise source.CockpitPointsError("cache")
    return rows, incomplete


def _location(home):
    for root in (home / ".cockpit_tools", home / ".antigravity_cockpit"):
        # Same fixed, same-profile Windows junction as quota_cockpit._manifest.
        if os.name == "nt" and getattr(root, "is_junction", lambda: False)():
            target = Path(os.readlink(root).removeprefix("\\\\?\\"))
            if root == home / ".cockpit_tools" and target == home / ".antigravity_cockpit":
                continue
            raise source.CockpitPointsError("unsafe")
        uri = source._uri(home, root, _DB)
        if uri:
            return root, uri
    raise source.CockpitPointsError("unavailable")


def _columns(db, table, columns):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table' AND rootpage>0",
                      (table,)).fetchone():
        return False
    return columns <= {r[1] for r in db.execute(f"PRAGMA table_xinfo({table})") if r[6] == 0}


def _cockpit(core, home, start, end, now, local):
    root, uri = _location(home)
    rows = {}
    incomplete = False
    synced = None
    path_key = lru_cache(maxsize=256)(_path)
    with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
        source._prepare(db, "session_usage_events",
                        {"instance_id", "timestamp", "file_path", "model", "input_tokens", "output_tokens"})
        if _columns(db, "session_usage_meta", {"key", "value"}):
            meta = db.execute("SELECT value FROM session_usage_meta WHERE key='last_synced_at' LIMIT 2").fetchall()
            if len(meta) == 1 and re.fullmatch(r"[0-9]{1,11}", str(meta[0][0])):
                value = int(meta[0][0])
                if 0 < value <= now:
                    synced = value
        if _columns(db, "session_log_sync", {"file_path", "instance_id", "last_size"}):
            for i, (name, size) in enumerate(db.execute("""SELECT file_path,last_size FROM session_log_sync
                    WHERE instance_id='__default__' COLLATE BINARY LIMIT ?""", (_MAX_FILES+1,))):
                if i >= _MAX_FILES:
                    raise source.CockpitPointsError("limit")
                key = path_key(name)
                if key:
                    size = size if _number(size) else None
                    current = rows.setdefault(key, _File(size=size))
                    if current.size != size:
                        current.size = None
                        incomplete = True
        has_cache = _columns(db, "session_usage_events", {"cached_input_tokens"})
        calls = Counter() if has_cache else None
        recorded = 0
        cache = "cached_input_tokens" if has_cache else "NULL"
        query = f"""SELECT file_path,timestamp,model,input_tokens,output_tokens,{cache}
            FROM session_usage_events WHERE instance_id='__default__' COLLATE BINARY
            AND ((timestamp>=? AND timestamp<?) OR (timestamp>=? AND timestamp<?)) LIMIT ?"""
        # Integer Unix seconds are standard. Keep milliseconds intact where
        # supplied, while applying the same half-open interval to both units.
        bounds = (start, end, max(start*1000, _MS_EPOCH), end*1000, _MAX_ROWS+1)
        for i, (name, stamp, model, inp, out, cached) in enumerate(db.execute(query, bounds)):
            if i >= _MAX_ROWS or len(rows) > _MAX_FILES:
                raise source.CockpitPointsError("limit")
            if core._codex_is_reserve_model(model):
                continue
            key = path_key(name)
            at = stamp // 1000 if type(stamp) is int and stamp >= _MS_EPOCH else stamp
            if (not key or type(at) is not int or not start <= at < end or not _number(inp)
                    or not _number(out) or not 0 < inp+out <= _MAX_INT):
                incomplete = True
                continue
            if key not in rows:
                if len(rows) >= _MAX_FILES:
                    raise source.CockpitPointsError("limit")
                rows[key] = _File()
            current = rows[key]
            current.requests += 1
            current.tokens += inp + out
            current.last = max(at, current.last or 0)
            if calls is not None and key in local:
                recorded += 1
                if recorded > _MATCH_ROWS or not _number(cached) or cached > inp:
                    calls = None
                else:
                    calls[key, stamp, inp, cached, out] += 1
        if "immutable=1" in uri and source._uri(home, root, _DB) != uri:
            raise source.CockpitPointsError("busy")
    return rows, incomplete, synced, calls


def _summary(rows, keys):
    requests = tokens = last = 0
    unknown = False
    for key in keys:
        item = rows[key]
        requests += item.requests
        tokens += item.tokens
        unknown |= bool(item.requests and not item.last)
        last = max(last, item.last or 0)
    if not _number(tokens) or not _number(requests):
        raise source.CockpitPointsError("limit")
    return dict(requests=requests, tokens=tokens, lastAt=None if unknown else last or None)


def _matches(core, shared, left, right, calls, a, b, days, start, end):
    """Count intersections, not identities. A timestamp mismatch is not proof of loss.

    Match exact millisecond rows first. A seconds-only Cockpit row can match
    any subsecond of that second, once, with the identical input/cache/output.
    Compare the tail to each file's last observed *second*, independently.
    """
    if (calls is None or len(shared) > _MATCH_FILES or a["requests"] > _MATCH_ROWS
            or any(left[key].trace is None for key in shared)):
        return None
    budget = [_MATCH_BYTES, _MATCH_ROWS]
    matched = tokens = later = tail = files = 0

    def visit(at, row):
        nonlocal matched, tokens, later, tail
        inp, cached, out = row[6:9]
        if not _number(cached) or cached > inp or not 0 < inp + out <= _MAX_INT:
            raise ValueError("incomplete composition")
        if last is not None and at > last:
            later += 1
            tail += inp + out
        ms = at * 1000 + datetime.fromisoformat(row[0]).microsecond // 1000
        for stamp in (ms, at):
            signature = key, stamp, inp, cached, out
            if calls[signature]:
                calls[signature] -= 1
                matched += 1
                tokens += inp + out
                break

    try:
        for key in shared:
            expected = left[key]
            last = right[key].last
            replay, _, _ = _sidecar(core, expected.trace, days, start, end, budget, visit)
            if ((replay.requests, replay.tokens, replay.last)
                    != (expected.requests, expected.tokens, expected.last)):
                # The page may still contain a cross-page mirror, or have
                # changed since the scanner committed its per-file counters.
                return None
            if last is not None and replay.last is not None and replay.last > last:
                files += 1
    except (*_BAD, source.CockpitPointsError):
        return None
    if sum(calls.values()) != b["requests"] - matched:
        return None
    return dict(matchedRequests=matched, matchedTokens=tokens,
                localOnlyRequests=a["requests"]-matched, localOnlyTokens=a["tokens"]-tokens,
                cockpitOnlyRequests=b["requests"]-matched, cockpitOnlyTokens=b["tokens"]-tokens,
                localAfterRequests=later, localAfterTokens=tail, localAfterFiles=files)


def collect(core, home: Path, state: Path, period: str, now: int) -> dict:
    """Local half-open calendar period, capped at the current second inclusive."""
    if period not in token_series._PERIODS or type(now) is not int or not 0 < now < 32503680000:
        raise ValueError("invalid period")
    today = date.fromtimestamp(now)
    first, until = token_series._bounds(core, period, today)
    start = int(datetime.combine(first, datetime.min.time()).timestamp())
    end = min(now+1, int(datetime.combine(until, datetime.min.time()).timestamp()))
    days = first.isoformat(), min(until, today+timedelta(days=1)).isoformat()
    result = dict(period=period, now=now, start=start, end=end, available=False, partial=True,
                  reason="cache", local=dict(files=0, requests=0, tokens=0, lastAt=None),
                  cockpit=None, shared=None, syncedAt=None)
    try:
        left, incomplete = _local(core, state, days, start, end)
        local = {k for k, row in left.items() if row.requests}
        result["local"] = dict(files=len(local), **_summary(left, local))
    except (*_BAD, source.CockpitPointsError):
        return result
    try:
        right, damaged, synced, calls = _cockpit(core, home, start, end, now, left)
        remote = {k for k, row in right.items() if row.requests}
        cockpit = dict(files=len(remote), **_summary(right, remote))
        shared = (local | remote) & left.keys() & right.keys()
        comparison = None
        if shared:
            a, b = _summary(left, shared), _summary(right, shared)
            progress = [k for k in shared if left[k].size is not None and right[k].size is not None]
            incomplete |= 0 < len(progress) < len(shared)
            comparison = dict(files=len(shared), local=a, cockpit=b, deltaTokens=a["tokens"]-b["tokens"],
                              deltaRequests=a["requests"]-b["requests"],
                              behindFiles=sum(left[k].size > right[k].size for k in progress) if progress else None,
                              aheadFiles=sum(left[k].size < right[k].size for k in progress) if progress else None)
            comparison["matches"] = (None if damaged else
                                     _matches(core, shared, left, right, calls, a, b, days, start, end))
        reason = ("partial" if incomplete or damaged else "no_shared" if not shared
                  else "scope" if shared != (local | remote) else None)
        result.update(available=True, partial=bool(reason), reason=reason,
                      cockpit=cockpit, shared=comparison, syncedAt=synced)
    except source.CockpitPointsError as exc:
        result["reason"] = exc.code
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        result["reason"] = ("busy" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY)
                            else "limit" if code in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG)
                            else "invalid")
    except _BAD:
        result["reason"] = "invalid"
    return result
