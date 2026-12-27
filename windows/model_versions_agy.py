"""On-demand Antigravity generation labels, without a rescan or network access.

The retained six-column ledger contains the original field 19. Field 21 is
optional. Only consult a known generation row in the native metadata DB to
recover it. Neither label proves a deployment version or experiment group.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import time

if __package__:
    from . import account_antigravity as ag, quota_local_agy
    from .quota_cockpit_points import CockpitPointsError, _checked, _prepare
    from .token_series import _model_name
else:
    import account_antigravity as ag
    import quota_local_agy
    from quota_cockpit_points import CockpitPointsError, _checked, _prepare
    from token_series import _model_name


_PARTIAL = "agy_partial"
_MAX_CACHE = 256 * 1024 * 1024
_MAX_METADATA = 64 * 1024 * 1024
_MAX_BLOB = 4 * 1024 * 1024
_MAX_FILES = 512
_MAX_EVENTS = 100_000
_MAX_SECONDS = 3.0  # Optional field 21 only. Return field 19 even on timeout.
_INVALID = (OSError, ValueError, TypeError, OverflowError, IndexError, AttributeError,
            KeyError, RecursionError, sqlite3.Error, CockpitPointsError)
_ROOTS = {"antigravity", "antigravity-ide", "antigravity-cli", "gemini-cli"}
_MASKED = re.compile(r"[\w.+-]{1,3}\*{3}@[\w.-]{1,100}")
_ID = re.compile(r"[0-9a-f]{16}")


def _label(raw):
    # Apply the existing UI allowlist without resolving a pricing alias.
    raw = _model_name(raw)
    if raw != raw.strip() or raw.startswith("ya29.") or ".." in raw:
        return None
    if raw.casefold() in {"unknown", "unavailable", "unspecified", "null", "none", "auto", "default"}:
        return None
    return raw


def _owner(record, pending):
    if not record:
        return None
    aid = record.get("id")
    if not isinstance(aid, str) or not _ID.fullmatch(aid) or aid in pending:
        return None
    label = record.get("label")
    if not isinstance(label, str) or not _MASKED.fullmatch(label):
        label = "Antigravity " + aid[:4]
    return {"id": aid, "label": label}


def _directory(folder):
    if not folder.is_absolute() or ".." in folder.parts or str(folder).startswith(("//", "\\\\")):
        return False
    return all(_checked(p, directory=True) for p in (*reversed(folder.parents), folder))


class _Evidence:
    def __init__(self, home):
        self.roots = {home / ".gemini" / name / "conversations" for name in _ROOTS}
        self.targets = {}
        self.latest = {}
        self.cached = {}
        self.labels = {}
        self.partial = False
        self.cache = _MAX_CACHE
        self.bytes = _MAX_METADATA
        self.count = 0
        self.deadline = 0.0

    def read(self, path):
        # Called on the fixed ledger/manifest and the manifest's validated
        # Gemini shard names. Never follow a cache link to a different file.
        try:
            if not _directory(path.parent) or not _checked(path):
                raise ValueError()
            size = path.stat().st_size
            if size > ag._TOKEN_LEDGER_LIMIT or size > self.cache:
                raise ValueError()
            self.cache -= size
            result = ag._json(path)
            if path.name == "manifest.json":
                names = result.get("shards", {}).get("gemini", [])
                if not isinstance(names, (list, str)) or len(names) > _MAX_FILES:
                    raise ValueError()
            return result
        except _INVALID:
            self.partial = True
            raise ValueError("unavailable metadata") from None

    def source(self, filename, sid, event, key, legacy, recorded):
        # Only the rows already selected for the requested time range reach
        # this hook. Keep indexes, not the shard, messages or session IDs.
        if self.count >= _MAX_EVENTS:
            self.partial = True
            return
        at, model, inp, cached, out, _ = recorded
        if "model_display" in event and event.get("model") == model:
            tok = event.get("tokens")
            value = event["model_display"]
            if (isinstance(tok, dict) and (value is None or _label(value))
                    and all(type(tok.get(k)) is int for k in ("input", "output", "cached", "thoughts"))
                    and (tok["input"], tok["cached"], tok["output"] + tok["thoughts"]) == (inp, cached, out)
                    and event.get("timestamp") == datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")):
                self.cached[key] = value if self.cached.get(key, value) == value else None
                return
        name = event.get("id")
        if not isinstance(name, str) or not name.startswith(sid + ".db:"):
            return
        match = re.fullmatch(r"([0-9]{1,18}):([0-9]{1,6})", name[len(sid)+4:])
        if not match:
            return
        path = Path(filename)
        if (path.parent not in self.roots or not re.fullmatch(r"[\w.-]{1,256}\.db", path.name)
                or path.name.casefold() == "conversation_summaries.db"):
            return
        self.latest[path] = max(at, self.latest.get(path, 0))
        idx, ordinal = map(int, match.groups())
        slot = self.targets.setdefault(path, {}).setdefault(idx, {})
        ref = key, legacy
        if ordinal not in slot:
            slot[ordinal] = ref
            self.count += 1
        elif slot[ordinal] != ref and slot[ordinal] is not None:
            prior = slot[ordinal]
            if legacy and prior == (legacy, ""):
                slot[ordinal] = ref  # The rollout scanner gained response IDs.
            elif not prior[1] or ref != (prior[1], ""):
                slot[ordinal] = None  # Two installations disagree about the row.

    def row(self, core, data, refs, records, primary):
        ordinal = 0
        for field, wire, raw in core._parse_proto_fields(data):
            if (field, wire) != (1, 2):
                continue
            ref = refs.get(ordinal)
            ordinal += 1
            if not ref:
                continue
            key, legacy = ref
            event_key = primary.get(key, key)
            event = records.get(event_key)
            if event is None:
                continue
            # The row may have been replaced after the scanner committed it.
            # Validate the indexed generation, never match on time alone.
            at, model, inp, cached, out, _ = event
            labels = {}
            step = core._antigravity_gen_step(raw, fallback_ts=at if legacy else None, labels=labels)
            if step is None:
                continue
            raw_model, fresh, reply, cache, thoughts, stamp, _, response = step
            if (stamp, fresh + cache, cache, reply + thoughts) != (at, inp, cached, out):
                continue
            if legacy and (not response or ag._digest("resp:" + response)[:32] != key):
                continue
            if raw_model != model and model != "unknown":
                continue
            requested = _label(labels.get("model_display"))
            observed = _label(raw_model)
            if not requested and not observed:
                continue
            previous = self.labels.get(event_key)
            if previous is None:
                self.labels[event_key] = requested, observed
            elif previous != (requested, observed):
                self.labels[event_key] = None, None

    def database(self, core, path, targets, records, primary):
        if not _directory(path.parent) or not _checked(path):
            return  # Closed/deleted sessions still have an authoritative ledger.
        wal, shm, journal = (_checked(Path(str(path) + suffix)) for suffix in ("-wal", "-shm", "-journal"))
        if journal or wal != shm:
            raise ValueError()
        with closing(ag._db(path)) as source:
            _prepare(source, "gen_metadata", {"idx", "data"})
            source.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BLOB + 4096)
            source.set_progress_handler(lambda: time.monotonic() >= self.deadline, 10_000)
            # One query per database even on old tables without an index.
            # SQLite evaluates CASE lazily, so unrelated blobs stay on disk.
            keys = list(targets)
            if len(keys) <= min(source.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 2, 16_384):
                clause = "idx IN (" + ",".join("?" for _ in keys) + ")"
            else:
                clause = "idx BETWEEN ? AND ?"
                keys = [min(keys), max(keys)]
            rows = source.execute(f"""SELECT idx, CASE WHEN typeof(data)='blob'
                AND length(data) BETWEEN 1 AND ? THEN data END FROM gen_metadata
                WHERE typeof(idx)='integer' AND {clause} LIMIT ?""", (_MAX_BLOB, *keys, _MAX_EVENTS+1))
            for i, (idx, data) in enumerate(rows):
                if i >= _MAX_EVENTS or time.monotonic() >= self.deadline:
                    self.partial = True
                    return
                if idx not in targets:
                    continue
                if not data:
                    self.partial = True
                    continue
                self.bytes -= len(data)
                if self.bytes < 0:
                    self.partial = True
                    return
                self.row(core, data, targets[idx], records, primary)

    def fill(self, core, records, aliases):
        primary = {alias: key for key, names in aliases.items() for alias in names}
        for key, display in self.cached.items():
            event_key = primary.get(key, key)
            pair = display, None
            self.labels[event_key] = pair if self.labels.get(event_key, pair) == pair else (None, None)
        if not self.targets:
            return
        known = set(self.labels)
        self.deadline = time.monotonic() + _MAX_SECONDS
        for i, path in enumerate(sorted(self.targets, key=self.latest.get, reverse=True)):
            targets = self.targets[path]
            if known:
                # A newer scan of the same generation may include a checked
                # field 21 even when the legacy installation lacks it.
                targets = {idx: {n: ref for n, ref in slots.items() if ref and
                                 primary.get(ref[0], ref[0]) not in known}
                           for idx, slots in targets.items()}
                targets = {idx: slots for idx, slots in targets.items() if slots}
                if not targets:
                    continue
            if i >= _MAX_FILES or self.bytes <= 0 or time.monotonic() >= self.deadline:
                self.partial = True
                break
            try:
                self.database(core, path, targets, records, primary)
            except _INVALID:
                self.partial = True


def collect(core, db: sqlite3.Connection, home: Path, state: Path, start: int, now: int, emit) -> list[str]:
    """Emit one row per native ledger generation, including unassigned and unknown rows."""
    home = Path(home).absolute()
    evidence = _Evidence(home)
    warnings = []
    roots = []
    for root in dict.fromkeys([home / ".tokei", Path(state).absolute() if state else home / ".tokei-accounts"]):
        try:
            if _directory(root):
                roots.append(root)
        except _INVALID:
            evidence.partial = True
    try:
        ledgers = ag._ledgers(roots, start, now, warnings, ({}, {}),
                              read_json=evidence.read, inspect_source=evidence.source)
        records, _, aliases = ledgers
        if not records and not any((root / ag.LEDGER).is_file() for root in roots):
            # A manifest also exists on Codex-only machines. Only signal a
            # missing ledger for actual DB events, not Gemini CLI messages.
            for root in roots:
                manifest = root / "cache" / "scan_cache.d" / "manifest.json"
                if manifest.is_file() and next(ag._sources(root, read_json=evidence.read), None):
                    evidence.partial = True
                    break
        if records:
            evidence.fill(core, records, aliases)
    except _INVALID:
        return [_PARTIAL]
    if records:
        try:
            accounts, created, bindings = quota_local_agy.load_context(db, home, now)
            pending = {k[9:] for k, in db.execute(
                "SELECT key FROM local_settings WHERE key GLOB 'reserved:*' AND value=1")}
        except _INVALID:
            accounts, created, bindings, pending = {}, {}, {}, set()
            db = None
            evidence.partial = True

        def observe(key, event, account):
            at, model, inp, _, out, _ = event
            requested, raw = evidence.labels.get(key, (None, None))
            observed = _label(model) or raw
            kind = "internal" if observed else "display" if requested else "unknown"
            emit(at, requested, observed, kind, inp + out, _owner(account, pending))

        ag._usage(ledgers, bindings, start, now, warnings, Counter(), None, accounts, created, db,
                  observe_request=observe)
    return [_PARTIAL] if warnings or evidence.partial else []
