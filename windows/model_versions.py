"""Local, on-demand model evidence. No request/response IDs or raw logs cross the bridge."""
from __future__ import annotations

from contextlib import ExitStack
import heapq
import re
import sqlite3
from pathlib import Path

import model_reports
import model_versions_agy
import model_versions_codex
import quota_local as local
from token_series import _model_name

_DAYS = 30
_MAX_EVENTS = 100_000  # Per provider. Keep the newest even when a cache is read out of order.
_MAX_GROUPS = 4096
_MAX_REPORTS = 2048
_BAD_SOURCE = (ValueError, TypeError, OSError, sqlite3.Error, KeyError, IndexError, OverflowError, AttributeError)
_ID = re.compile(r"[a-f0-9]{16}")
_MASK = re.compile(r"[\w.+-]{1,3}\*{3}@[\w.-]{1,100}")
_ALLOWED = {
    "codex": ("requested", "context", "server", "unknown"),
    "antigravity": ("display", "internal", "unknown"),
}


def _model(value):
    name = _model_name(value)
    return name if name.casefold() not in ("unknown", "unavailable", "none") else None


def _accounts(db, tool):
    pending = {key[9:] for key, in db.execute(
        "SELECT key FROM local_settings WHERE key GLOB 'reserved:*' AND value=1")}
    result = {}
    for row in local.records(db, tool):
        aid = row.get("id")
        if not isinstance(aid, str) or not _ID.fullmatch(aid) or aid in pending:
            continue
        label = row.get("label")
        result[aid] = label if isinstance(label, str) and _MASK.fullmatch(label) else None
    return result


def _provider(module, core, db, home, state, tool, start, now, out):
    """Intern repeated labels once. Never merge requests, even with identical timestamps."""
    warnings = out["warnings"]
    try:
        accounts = _accounts(db, tool)
    except _BAD_SOURCE:
        accounts = {}
        warnings.add("accounts_partial")
    out["accounts"].extend(dict(platform=tool, id=aid, label=label) for aid, label in accounts.items())
    indices = {}
    groups = out["groups"]
    recent = []

    def emit(at, requested, observed, kind, tokens, owner):
        if type(at) is not int or not start <= at <= now:
            return
        if type(tokens) is not int or not 0 <= tokens < 2 ** 53 or kind not in _ALLOWED[tool]:
            warnings.add(tool + "_partial")
            return
        aid = owner.get("id") if isinstance(owner, dict) else None
        if not isinstance(aid, str) or aid not in accounts:
            aid = None
        requested = _model(requested)
        observed = _model(observed) if kind in ("server", "internal") else None
        if not observed and kind in ("server", "internal"):
            kind = "display" if tool == "antigravity" else "requested"
        if not requested and not observed:
            kind = "unknown"
        key = (aid, requested, observed, kind)
        idx = indices.get(key)
        if idx is None:
            if len(indices) >= _MAX_GROUPS:
                warnings.add(tool + "_truncated")
                return
            idx = indices[key] = len(groups)
            groups.append(dict(platform=tool, account=aid, requested=requested, observed=observed, kind=kind))
        event = (at, idx, tokens)
        if len(recent) < _MAX_EVENTS:
            heapq.heappush(recent, event)
        else:
            warnings.add(tool + "_truncated")
            heapq.heappushpop(recent, event)

    try:
        problems = module.collect(core, db, home, state, start, now, emit)
        if problems:
            warnings.add(tool + ("_unavailable" if "codex_usage_unavailable" in problems else "_partial"))
    except _BAD_SOURCE:
        warnings.add(tool + "_partial" if recent else tool + "_unavailable")
    out["rows"].extend(recent)


def collect(core, home: Path, state: Path, now: int) -> dict:
    """One read for the three rolling filters. Reuse the ledger only in a private RAM copy."""
    start = now - _DAYS * 86400
    warnings = set()
    out = dict(version=1, start=start, now=now, accounts=[], groups=[], rows=[], reports=[], warnings=warnings)
    with ExitStack() as stack:
        try:
            db = stack.enter_context(local.ledger(home, state, now, transient=True))
        except _BAD_SOURCE:
            # The event caches may still be usable if the attribution database is locked.
            warnings.add("accounts_unavailable")
            db = stack.enter_context(local.ledger(home, None, now, transient=True))
        else:
            try:
                if local.capture_native(db, home, now):
                    warnings.add("accounts_partial")
            except _BAD_SOURCE:
                warnings.add("accounts_partial")
        for tool, module in (("codex", model_versions_codex), ("antigravity", model_versions_agy)):
            _provider(module, core, db, home, state, tool, start, now, out)
    out["rows"].sort(key=lambda row: row[0], reverse=True)
    # These diagnostics carry no response key. Do not join by time, even if there
    # was only one request in the same second. Never add them to usage totals.
    try:
        reports, problems = model_reports.collect(home, start, now)
        if problems:
            warnings.add("reports_partial" if "codex_reports_partial" in problems else "reports_unavailable")
        for item in reports:
            at = item.get("at")
            requested, observed = _model(item.get("requested")), _model(item.get("observed"))
            if type(at) is int and start <= at <= now and requested and observed:
                out["reports"].append(dict(at=at, requested=requested, observed=observed))
        out["reports"].sort(key=lambda row: row["at"], reverse=True)
        if len(out["reports"]) > _MAX_REPORTS:
            del out["reports"][_MAX_REPORTS:]
            warnings.add("reports_partial")
    except _BAD_SOURCE:
        warnings.add("reports_unavailable")
    out["warnings"] = sorted(warnings)
    return out
