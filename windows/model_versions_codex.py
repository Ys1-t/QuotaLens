"""On-demand Codex request evidence from the existing native usage cache."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

import account_usage as usage
import quota_timeline
from token_series import _model_name


_BAD_SOURCE = (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError)
_ID = re.compile(r"[0-9a-f]{16}")
_MASK = re.compile(r"[\w.+-]{1,3}\*{3}@[\w.-]{1,100}")
_SLUG = re.compile(r"(?:openai/)?(?:gpt|chatgpt|codex|o[0-9]{1,2})(?:[-.][a-z0-9]{1,24})*",
                   re.ASCII | re.IGNORECASE)
_TAIL_FILES = 6
_TAIL_BYTES = 4 * 1024 * 1024
_TOTAL_BYTES = 20 * 1024 * 1024
_TAIL_SECONDS = 0.4
_HEADER = re.compile(
    rb'[ \t]*\{[ \t]*"timestamp"\s*:\s*"[\dT:Z.+-]{20,40}"\s*,\s*'
    rb'(?:"ordinal"\s*:\s*\d+\s*,\s*)?"type"\s*:\s*"token_usage_record"\s*,\s*"payload"\s*:\s*\{')
_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def _tail(path, root, limit):
    """Read one bounded regular-file tail. Never enumerate or follow cached paths."""
    parts = path.relative_to(root).parts
    if (not 1 <= len(parts) <= 6 or not re.fullmatch(r"rollout-[\w.-]+\.jsonl", parts[-1], re.ASCII)
            or any(not re.fullmatch(r"[\w-]+", item, re.ASCII) for item in parts[:-1])):
        raise ValueError
    reparse = stat.FILE_ATTRIBUTE_REPARSE_POINT
    for folder in reversed(path.parents):
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & reparse:
            raise ValueError
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or getattr(before, "st_file_attributes", 0) & reparse):
        raise ValueError
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1 or getattr(opened, "st_file_attributes", 0) & reparse):
            raise ValueError
        offset = max(0, opened.st_size - limit)
        os.lseek(fd, offset, os.SEEK_SET)
        data = os.read(fd, opened.st_size - offset)
        after = os.fstat(fd)
        stable = (opened.st_mtime_ns == after.st_mtime_ns and opened.st_size == after.st_size
                  and len(data) == opened.st_size - offset)
        return data, offset, stable
    finally:
        os.close(fd)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _counts(obj):
    if not isinstance(obj, dict) or not {"input_tokens", "output_tokens"} <= obj.keys():
        return None
    values = tuple(obj.get(k, 0) for k in _KEYS)
    return values if all(type(n) is int and n >= 0 for n in values) else None


def _confirmed(core, event, stamp, body):
    _, _, original, total, reasoning = event.legacy
    model = body.get("model")
    if (not isinstance(model, str) or len(model) > 120 or not _SLUG.fullmatch(model)
            or _model_name(model) == "unknown" or model.lower().endswith("gpt-reserve")
            or body.get("thread_id") not in (None, event.session)):
        return None
    ts = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if (not ts.tzinfo or ts.isoformat() != original or type(reasoning) is not int
            or _counts(body.get("usage")) != (event.inp, event.cached, event.out, reasoning)):
        return None
    cumulative = body.get("thread_token_usage")
    if total == (None,) * 4:
        if cumulative not in (None, {}):
            return None
    elif any(type(n) is not int for n in total) or _counts(cumulative) != total:
        return None
    # A dated raw selector can have been normalized to a catalog name at scan time.
    canonical = event.model.lower().removeprefix("openai/")
    if model.lower().removeprefix("openai/") != canonical:
        normalize = getattr(core, "_model_identity_id", None)
        if not callable(normalize) or normalize(model) != event.model:
            return None
    return model


def _matches(core, data, offset, wanted, deadline):
    """Decode only complete, typed usage lines. Never look inside a message JSON object."""
    found = {}
    marker = b'"token_usage_record"'
    pos = 0
    while (hit := data.find(marker, pos)) >= 0:
        if time.monotonic() >= deadline:
            raise TimeoutError
        pos = hit + len(marker)
        start = data.rfind(b"\n", max(0, hit - 256), hit) + 1
        if (start == 0 and offset) or hit - start > 256:
            continue
        end = data.find(b"\n", pos, start + 16384)
        if end < 0 or not _HEADER.match(data, start, min(end, start + 320)):
            continue
        pos = end + 1
        line = json.loads(data[start:end], object_pairs_hook=_unique)
        body = line["payload"]
        response = body.get("response_id")
        if not isinstance(response, str) or not 1 <= len(response) <= 512:
            continue
        digest = sha256(response.encode()).hexdigest()
        event = wanted.get(digest)
        if event is None:
            continue
        model = _confirmed(core, event, line["timestamp"], body)
        found[digest] = model if found.get(digest, model) == model else None
    return found


def _recover(core, home, events):
    """Opportunistic only. No new requests, accounts, saved metadata or source scans."""
    if not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\\\")):
        return
    deadline = time.monotonic() + _TAIL_SECONDS
    root = home / ".codex" / "sessions"
    prefix = os.path.normcase(str(root) + os.sep)
    files = {}
    for event in reversed(events):
        if (not event.legacy or not _SLUG.fullmatch(event.model) or event.model.lower().endswith("gpt-reserve")):
            continue
        path, digest = event.legacy[:2]
        if not isinstance(path, str) or not path.endswith(".jsonl") or len(path) > 1024:
            continue
        if path not in files and (len(files) >= _TAIL_FILES or not os.path.normcase(path).startswith(prefix)):
            continue
        files.setdefault(path, {})[digest] = event
    remaining = _TOTAL_BYTES
    for path, wanted in files.items():
        if remaining <= 0 or time.monotonic() >= deadline:
            break
        try:
            data, offset, stable = _tail(Path(path), root, min(_TAIL_BYTES, remaining))
            remaining -= len(data)
            if not stable:
                continue
            found = _matches(core, data, offset, wanted, deadline)
            if time.monotonic() >= deadline:
                break
        except (*_BAD_SOURCE, RecursionError):
            continue
        # Commit a complete file's unambiguous matches only to the private view.
        for digest, model in found.items():
            if model:
                wanted[digest].requested, wanted[digest].direct = model, True


def _attach_owners(core, db, home, start, now, events, links):
    public = {}

    def bind(event, account, why):
        # Do not upgrade the migration's last-launch heuristic into account evidence.
        if not account or why == "按最近启用时间推断":
            return
        aid = account.get("id")
        if not isinstance(aid, str) or not _ID.fullmatch(aid):
            return
        if aid not in public:
            label = account.get("label")
            if not isinstance(label, str) or not _MASK.fullmatch(label):
                label = "Codex · " + aid[:4]
            public[aid] = {"id": aid, "label": label}
        event.public_owner = public[aid]

    # The caller supplies a transient ledger. Discard any intermediate owner
    # retention writes as well, without committing or disturbing its transaction.
    db.execute("SAVEPOINT model_versions_codex")
    try:
        return usage.collect_codex(
            core, home, now, start, quota_timeline.index(db, now), db=db, links=links,
            _prepared=(start, events, [], []), _request_observer=bind,
        )["warnings"]
    finally:
        db.execute("ROLLBACK TO model_versions_codex")
        db.execute("RELEASE model_versions_codex")


def collect(core, db: sqlite3.Connection, home: Path, state: Path, start: int, now: int, emit) -> list[str]:
    """Emit one row per native request. Diagnostic logs have no exact join key."""
    if type(start) is not int or type(now) is not int or not 0 <= start <= now:
        return ["codex_usage_unavailable"]
    issues = []
    try:
        events, _, damaged = usage.tokei_events(core, start, now, issues, model_versions=True)
    except _BAD_SOURCE:
        return ["codex_usage_unavailable"]
    # No timestamp or model deduplication: consecutive calls in the same second
    # can have identical counts. Only the native reader has the response digest.
    valid = [e for e in events if usage.valid_counts(e) and isinstance(e.model, str)
             and e.inp + e.out < 2 ** 53]
    warnings = ["codex_usage_partial"] if damaged or issues or len(valid) != len(events) else []
    if not valid:
        return warnings
    valid.sort(key=lambda e: e.at)
    owners_ready = False
    if db is not None:
        try:
            links, invalid = usage.read_links(state, now)
            if invalid:
                warnings.append("codex_links_invalid")
            if _attach_owners(core, db, home, start, now, valid, links):
                warnings.append("codex_owners_partial")
            owners_ready = True
        except _BAD_SOURCE:
            pass
    if not owners_ready:
        warnings.append("codex_owners_partial")
    _recover(core, home, valid)

    @lru_cache(maxsize=256)
    def slug(value):
        if value and _SLUG.fullmatch(value) and _model_name(value) != "unknown":
            return value
        return None

    for event in valid:
        routed = event.routed or event.model.startswith("group/")
        requested = None if routed else slug(event.requested)
        direct = event.direct and requested is not None
        # A Reserve mirror can arrive after a primary-model request record.
        if not routed and event.model.lower() in ("gpt-reserve", "openai/gpt-reserve"):
            if not requested or requested.lower() not in ("gpt-reserve", "openai/gpt-reserve"):
                requested, direct = "gpt-reserve", False
        owner = event.public_owner if owners_ready and not routed else None
        # token_usage_record.model identifies the selected sampling model, not
        # the server deployment. Never infer a backend by thread or wall clock.
        emit(event.at, requested, None, "requested" if direct else "context", event.inp + event.out, owner)
    return warnings
