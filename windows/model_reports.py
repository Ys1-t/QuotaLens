"""Read Codex's native server-model diagnostics, separately from billable usage.

openai/codex 1febf8ac, core/src/session/mod.rs (maybe_warn_on_server_model_mismatch)
and state/src/log_db.rs (format_feedback_log_body). Neither message contains a
response ID. A turn can have several reports, or stop reporting after a mismatch.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import os
from pathlib import Path
import re
import sqlite3
import stat
from time import monotonic


_TARGET = "codex_core::session"
_UNAVAILABLE = "codex_reports_unavailable"
_PARTIAL = "codex_reports_partial"
_MAX_REPORTS = 2048
_MAX_CANDIDATES = 4096
# A month of high-volume sessions can take a full second on a cold SQLite
# page cache. Still fail fast on locks and bound the query with a deadline.
_MAX_SECONDS = 1.75
_PREFIX = "server reported model "
_MATCH = " (matches requested model)"
_CHANGE = " while requested model was "
# Codex tracing formats the scope from root to leaf as name{fields}:name: .
# Require a known scope, and discard all fields, including any thread/turn IDs.
_SCOPE = re.compile(r"([a-zA-Z_][a-zA-Z_0-9.-]{0,63})(?:\{[^\x00-\x1f{}]*\})?:")
_SCOPES = {"session_loop", "submission_dispatch", "turn", "run_sampling_request",
           "try_run_sampling_request"}
_MODEL = re.compile(
    r"(?:openai/)?(?:"
    r"gpt-(?:4o|(?:[4-9]|[1-9]\d)(?:\.\d{1,2})?)(?:-(?:codex(?:-mini|-max|-spark)?|mini|nano|pro"
    r"|chat-latest|(?:astra|sol|terra|luna)(?:-pro)?))?"
    r"|o(?:[1-9]|[1-9]\d)(?:-mini|-pro|-preview)?|codex-(?:mini-latest|auto-review))"
    r"(?:-(?:preview|experimental|canary|beta|trial|control|v\d{1,4}))?"
    r"(?:-(20\d\d-\d\d-\d\d|20\d{6}))?", re.ASCII | re.IGNORECASE)
# A future dated selector may have a family we have never priced. Accept the
# short, typed GPT snapshot shape without treating free-form aliases as logs.
_DATED = re.compile(r"(?:openai/)?gpt-\d{1,2}(?:\.\d{1,2})?(?:-[a-z]{2,12}){1,3}"
                    r"-(20\d\d-\d\d-\d\d|20\d{6})", re.ASCII | re.IGNORECASE)


def _model(value):
    match = _MODEL.fullmatch(value) or _DATED.fullmatch(value)
    if not match:
        return False
    if match[1]:
        try:
            date.fromisoformat(match[1])
        except ValueError:
            return False
    return True


def _report(level, body):
    if not body.startswith(_PREFIX):
        scope, sep, message = body.partition(": " + _PREFIX)
        if not sep:
            return None
        scope += ":"
        pos = 0
        known = False
        while pos < len(scope):
            span = _SCOPE.match(scope, pos)
            if not span:
                return None
            known |= span[1] in _SCOPES
            pos = span.end()
        if not known:
            return None
    else:
        message = body[len(_PREFIX):]
    if level == "INFO" and message.endswith(_MATCH):
        # The original request spelling isn't present. Codex compared ASCII
        # case-insensitively and explicitly confirmed the same model.
        observed = requested = message[:-len(_MATCH)]
    elif level == "WARN":
        observed, sep, requested = message.partition(_CHANGE)
        if not sep or observed.lower() == requested.lower():
            return None
    else:
        return None
    if _model(observed) and _model(requested):
        return requested, observed
    return None


def _exists(path, *, directory=False):
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return False
    if (getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(attrs.st_mode) if directory else stat.S_ISREG(attrs.st_mode))
            or not directory and attrs.st_nlink != 1):
        raise ValueError
    return True


def _database(home):
    if not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\\\")):
        raise ValueError
    folder = home / ".codex"
    for parent in (*reversed(folder.parents), folder):
        if not _exists(parent, directory=True):
            return None
    # The numeric suffix is the DB version. Never combine a migration's
    # superseded database with its replacement or open a backup by name.
    version = 0
    with os.scandir(folder) as entries:
        for n, entry in enumerate(entries):
            if n >= 4096:
                raise ValueError
            match = re.fullmatch(r"logs_([1-9][0-9]{0,3})\.sqlite", entry.name)
            if match:
                version = max(version, int(match[1]))
    return folder / f"logs_{version}.sqlite" if version else None


def _uri(path):
    if not _exists(path):
        raise ValueError
    wal, shm, journal = (_exists(path.with_name(path.name + tail))
                         for tail in ("-wal", "-shm", "-journal"))
    if wal != shm or journal:
        raise ValueError
    with path.open("rb") as stream:
        header = stream.read(20)
    if len(header) != 20 or not header.startswith(b"SQLite format 3\0"):
        raise ValueError
    # Avoid creating sidecars for a closed WAL database. A live WAL needs
    # normal read-only locking to include its committed, uncheckpointed rows.
    closed_wal = not wal and header[18:20] == b"\x02\x02"
    return path.as_uri() + "?mode=ro" + ("&immutable=1" if closed_wal else "")


def _read(db, start, now, reports):
    deadline = monotonic() + _MAX_SECONDS
    db.set_progress_handler(lambda: monotonic() >= deadline, 4000)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1 << 20)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("BEGIN")
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='logs' AND type='table' "
                      "AND rootpage>0").fetchone():
        raise ValueError
    columns = {row[1] for row in db.execute("PRAGMA table_xinfo(logs)") if row[6] == 0}
    if not {"ts", "level", "target", "feedback_log_body"} <= columns:
        raise ValueError
    # The native index starts with ts, ts_nanos, id. Read newest first so
    # truncation preserves recent evidence. Never select request/thread data.
    sql = """SELECT ts, level, feedback_log_body FROM logs
             WHERE ts BETWEEN ? AND ? AND typeof(ts)='integer'
               AND target COLLATE BINARY = ? AND level COLLATE BINARY IN ('INFO','WARN')
               AND typeof(feedback_log_body)='text'
               AND length(CAST(feedback_log_body AS BLOB)) BETWEEN 32 AND 4096
               AND instr(feedback_log_body, ?) > 0"""
    if "module_path" in columns:
        sql += " AND (module_path IS NULL OR module_path COLLATE BINARY = target)"
    sql += " ORDER BY ts DESC"
    if {"ts_nanos", "id"} <= columns:
        sql += ", ts_nanos DESC, id DESC"
    # Bound the sort as well, even for a damaged DB missing its time index.
    rows = db.execute(sql + " LIMIT ?", (start, now, _TARGET, _PREFIX, _MAX_CANDIDATES + 1))
    for n, (at, level, body) in enumerate(rows):
        if n >= _MAX_CANDIDATES or monotonic() >= deadline:
            return [_PARTIAL]
        match = _report(level, body)
        if match:
            if len(reports) >= _MAX_REPORTS:
                return [_PARTIAL]
            requested, observed = match
            reports.append({"at": at, "requested": requested, "observed": observed})
    return []


def collect(home: Path, start: int, now: int) -> tuple[list[dict], list[str]]:
    """Return independent reports in chronological order within [start, now]."""
    if type(start) is not int or type(now) is not int or not 0 <= start <= now < 2**63:
        return [], []
    reports = []
    try:
        path = _database(Path(home))
        if not path:
            return [], []
        uri = _uri(path)
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            warnings = _read(db, start, now, reports)
        if "immutable=1" in uri and _uri(path) != uri:
            return [], [_UNAVAILABLE]
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
            return [], [_UNAVAILABLE]
        warnings = [_PARTIAL]
    except (OSError, ValueError, TypeError):
        return [], [_UNAVAILABLE]
    reports.reverse()
    return reports, warnings
