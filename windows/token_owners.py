"""On-demand, read-only attribution of the tools view's local token counters."""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime, timedelta
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
from typing import Callable

import account_antigravity as ag
import account_usage as usage
import quota_local as local
import quota_timeline
from token_series import model_id


_UNAVAILABLE = (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError)
_PUBLIC = re.compile("[0-9a-f]{16}")
_MASKED = re.compile(r"[^@\s]{1,3}\*{3}@[\w.-]{1,100}")
_PERIODS = ("today", "yesterday", "week", "last_week", "month", "year")


def _dates(period: str, now: int) -> tuple[date, date]:
    today = date.fromtimestamp(now)
    day = timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    if period == "today":
        return today, today + day
    if period == "yesterday":
        return today - day, today
    if period == "week":
        return monday, today + day
    if period == "last_week":
        return monday - 7 * day, monday
    if period == "month":
        return today.replace(day=1), today + day
    if period == "year":
        return today.replace(month=1, day=1), today + day
    raise ValueError("unsupported token period")


def _calendar(core, state: Path | None) -> tuple[Callable[[int], datetime], int]:
    """Use the collector's original accounting zone, never a sync backup or a new observation."""
    clock = getattr(core, "_usage_local_time", datetime.fromtimestamp)
    cached = getattr(core, "_LEDGER_CACHE", {}).get("data")
    if cached is not None:
        past = cached.get("_usage_calendar", {}).get("past")
        return clock, int(past[-1][0]) if past else 0
    # A standalone command normally runs before the daily aggregate is loaded.
    # Only inspect its optional calendar. _load_ledger() may try remote backups.
    if state is None or not hasattr(core, "_valid_usage_calendar"):
        return clock, 0
    path = state / "ledger.json"
    try:
        if not path.is_file() or path.is_symlink():
            return clock, 0
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        calendar = data.get("_usage_calendar")
        if data.get("v") != core._LEDGER_VERSION or not core._valid_usage_calendar(calendar) or not calendar["past"]:
            return clock, 0
        past = calendar["past"]
    except _UNAVAILABLE:
        return clock, 0

    def historical(at: int) -> datetime:
        if at > past[-1][0]:
            return clock(at)
        _, zone, offset = past[bisect_left(past, [at])]
        return datetime.fromtimestamp(at, core._usage_zone(zone, offset)).replace(tzinfo=None)

    return historical, int(past[-1][0])


def collect(core, home: Path, state: Path | None, period: str, now: int) -> dict:
    """Resolve only observed requests. Other Gemini sources remain outside this supplement."""
    return _collect(core, home, state, (period,), now)[period]


def collect_periods(core, home: Path, state: Path | None, now: int) -> dict:
    """Build all model views from one bounded, read-only attribution snapshot."""
    return _collect(core, home, state, _PERIODS, now)


def _collect(core, home: Path, state: Path | None, periods: tuple[str, ...], now: int) -> dict:
    calendar = {p: _dates(p, now) for p in periods}
    clock, last_change = _calendar(core, state)
    oldest = now - 35 * usage.DAY
    truncated = set()
    windows = {}
    rows: dict[str, dict[tuple, dict]] = {p: {} for p in periods}
    for period, (first, end) in calendar.items():
        start = int(datetime.combine(first, datetime.min.time()).timestamp())
        stop = int(datetime.combine(end, datetime.min.time()).timestamp())
        # Historical accounting dates may overlap after a change of zone. Read a
        # bounded margin only then and test the actual wall date for every event.
        if last_change and last_change >= start - 2 * usage.DAY:
            start -= 2 * usage.DAY
            stop += 2 * usage.DAY
        if start < oldest:
            truncated.add(period)
        windows[period] = max(start, oldest), min(stop, now + 1)

    # In early January, last week and yesterday can precede the year boundary.
    start = min(lo for lo, _ in windows.values())
    stop = max(hi for _, hi in windows.values())
    partial = False
    reason = None
    pending: set[str] = set()
    identities: dict[str, str] = {}

    @lru_cache(maxsize=40)
    def targets(day: date):
        # Cache references to output buckets only, never requests or identities.
        return tuple((*windows[p], rows[p], p in ("today", "yesterday"))
                     for p, (first, end) in calendar.items() if first <= day < end)

    def observer(tool: str):
        def record(at: int, name: str, tokens: int, owner: dict | None) -> None:
            if not start <= at < stop or tokens <= 0 or not name or not name.isprintable():
                return
            wall = clock(at)
            buckets = targets(wall.date())
            if not buckets:
                return
            aid = owner.get("id") if owner else None
            if not isinstance(aid, str) or not _PUBLIC.fullmatch(aid) or aid in pending:
                aid = None
            if name not in identities:
                identities[name] = model_id(core, name)
            name = identities[name]
            key = tool, name, aid
            for lo, hi, bucket, hourly in buckets:
                if not lo <= at < hi:
                    continue
                if key not in bucket:
                    label = owner.get("label") if owner and aid else None
                    if aid and not (isinstance(label, str) and (_MASKED.fullmatch(label) or
                            label == ("Codex · " if tool == "codex" else "Antigravity ") + aid[:4])):
                        label = None
                    bucket[key] = dict(tool=tool, name=name, account=aid, label=label, tokens=0,
                                       hours=[0] * 24 if hourly else None)
                row = bucket[key]
                row["tokens"] += tokens
                if hourly:
                    row["hours"][wall.hour] += tokens
        return record

    try:
        with local.ledger(home, state, now, transient=True) as db:
            # A provider's unavailable ledger must not hide the other provider.
            try:
                partial |= bool(local.capture_native(db, home, now))
            except _UNAVAILABLE:
                partial = True
            pending.update(key[9:] for key, in db.execute(
                "SELECT key FROM local_settings WHERE key GLOB 'reserved:*' AND value=1"))
            try:
                links, invalid = usage.read_links(state, now)
                events = usage._prepare_codex(core, start, stop - 1)
                result = usage.collect_codex(core, home, now, start, quota_timeline.index(db, now),
                                             db=db, links=links, _prepared=events, _token_observer=observer("codex"))
                partial |= invalid or bool(result["warnings"])
                del events
            except _UNAVAILABLE:
                partial = True
            try:
                warnings = ag.observe_tokens(db, home, now, start, stop, observer("gemini"))
                partial |= bool(warnings)
                if ag.TOKEN_LEDGER_TOO_LARGE in warnings:
                    reason = ag.TOKEN_LEDGER_TOO_LARGE
            except _UNAVAILABLE:
                partial = True
    except _UNAVAILABLE:
        partial = True
    reports = {}
    for period, bucket in rows.items():
        ordered = sorted(bucket.values(), key=lambda r: (r["tool"], r["name"], -r["tokens"], r["account"] or ""))
        reports[period] = dict(period=period, now=now, partial=partial or period in truncated, rows=ordered)
        if reason:
            reports[period]["partialReason"] = reason
    return reports
