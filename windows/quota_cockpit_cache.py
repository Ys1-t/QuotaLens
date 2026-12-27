"""Read only the exact, message-keyed turns of known Antigravity desktop caches.

Cockpit v1.6.9 antigravity_token_usage/scanner_cache.rs stores one string
pool per conversation. The conversation ID, checkpoints and auxiliary data
are not required. No file or folder is discovered from cache contents.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import account_antigravity as ag
    from .quota_cockpit_points import CockpitPointsError, _cache_uri, _prepare
else:
    import account_antigravity as ag
    from quota_cockpit_points import CockpitPointsError, _cache_uri, _prepare


_ENV = "QUOTALENS_AG_CACHE_HASHES"
_MAX_ROWS = 20_000
_MAX_PAYLOAD = 2 * 1024 * 1024
_MAX_BYTES = 64 * 1024 * 1024
_MAX_TURNS = 250_000
_MAX_EVENTS = 100_000
_INSTANCE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")

# Only known enum families with a stable identity in v1.6.9 models.rs.
# Adapted and regrouped from jlcodes99 / Cockpit Tools, CC BY-NC-SA 4.0.
# See THIRD_PARTY_NOTICES.md for the source and changes.
# Do not use the auxiliary table's dynamic mappings or arbitrary display text.
_ENUM = {
    key: model
    for model, keys in {
        "gemini-2.5-pro": (246, 327, 331), "gemini-2.5-flash": (312, 313, 329, 332),
        "gemini-2.5-flash-lite": (330,), "gemini-3-pro": (1007, 1008),
        "gemini-3-flash": (1018,), "gemini-3.1-pro": (1036, 1037),
        "gemini-3.8-flash": (1318, 1319, 1320, 1322),
        "gemini-4-argon": (1417, 1418, 1419, 1668, 1681),
        "gemini-4-carbon": (1427, 1670), "gemini-4-neon": (1437, 1438),
        "gemini-4-hydrogen": (1525, 1526, 1527, 1528, 1530, 1531, 1578),
        "gemini-4-helium": (1556, 1557, 1558, 1559),
        "gemini-pro-orchestrator": (1667,), "gemini-flash-worker-agy": (1669,),
        "claude-sonnet-4": (281, 282), "claude-opus-4": (290, 291),
        "claude-sonnet-4-5": (333, 334), "claude-haiku-4-5": (340, 341),
        "claude-opus-4-5": (1012,), "claude-opus-4-6": (1026,), "claude-sonnet-4-6": (1035,),
        "claude-opus-5-5": (1400, 1401, 1402), "claude-sonnet-5-5": (1403, 1404, 1405),
        "gpt-oss-120b": (342,),
    }.items() for key in keys
}
_PUBLIC_MODEL = re.compile(
    r"(?:gemini-\d(?:\.\d)?-(?:argon|neon|carbon|hydrogen|helium|pro|flash(?:-lite)?)(?:-preview)?"
    r"|claude-(?:opus|sonnet|haiku)-\d(?:[.-]\d)?|gpt-(?:oss-120b|\d(?:\.\d)?(?:-codex)?))"
    r"(?:-(?:low|medium|high|xhigh))?"
)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _mapping():
    raw = os.environ.get(_ENV)
    if not raw:
        return {}
    if len(raw) > 16384:
        raise CockpitPointsError("limit")
    mapping = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(mapping, dict):
        raise CockpitPointsError("invalid")
    if len(mapping) > 128:
        raise CockpitPointsError("limit")
    for name, digest in mapping.items():
        if ((name != "default" and not _INSTANCE.fullmatch(name))
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{16}", digest)):
            raise CockpitPointsError("invalid")
    if len(set(mapping.values())) != len(mapping):
        raise CockpitPointsError("invalid")
    return mapping


def _model(raw):
    if not raw or len(raw) > 120 or not raw.isascii() or not raw.isprintable():
        return None
    name = raw.strip().lower()
    if re.fullmatch("[0-9]{3,4}", name):
        return _ENUM.get(int(name))
    enum = re.fullmatch("model_placeholder_m([0-9]{1,3})", name)
    if enum:
        return _ENUM.get(1000 + int(enum[1]))
    for prefix, family in (("google/", "gemini-"), ("models/", "gemini-"),
                           ("anthropic/", "claude-"), ("openai/", "gpt-")):
        if name.startswith(prefix + family):
            name = name[len(prefix):]
            break
    name = re.sub(r"[ _()]+", "-", name).rstrip("-")
    if name in ag.MODEL_ALIASES:
        return name
    if name == "gemini-argon-orchestrator":
        return "gemini-4-argon"
    if name in ("gemini-3.8-flash-control", "gemini-3.8-flash-n", "gemini-3.8-flash-tiered"):
        return "gemini-3.8-flash"
    if name.startswith("claude-"):
        name = name.removesuffix("-thinking")
    if name.startswith("gemini-"):
        name = name.replace("gemini-helium", "gemini-4-helium")
        name = name.replace("-extra-high", "-xhigh").replace("-tiered-", "-")
        name = re.sub(r"^(gemini-4-(?:argon|neon))-(?:control|trial)$", r"\1", name)
    return name if _PUBLIC_MODEL.fullmatch(name) else None


def _resolver():
    # Only the bundled price book. No user settings, account files or CLI.
    pricing = ag._prices([], [])

    @lru_cache(maxsize=256)
    def choose(response, friendly, enum, cached):
        fallback = None
        for raw in (response, friendly, enum):
            name = _model(raw)
            if not name:
                continue
            if fallback is None:
                fallback = name
            rates = ag._rates(name, pricing)
            if rates and (not cached or ag._number(rates.get("cache_read"))):
                return name
        return fallback

    return choose


def _decode(raw):
    # Bound nesting and the number of small objects before expanding JSON.
    if raw.count(b"[") + raw.count(b"{") > 50_000 or raw.count(b",") > 500_000:
        raise CockpitPointsError("limit")
    saved = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(saved, dict) or not isinstance(saved.get("entry"), dict):
        raise CockpitPointsError("invalid")
    entry, strings = saved["entry"], saved.get("strings")
    turns = entry.get("t", [])
    if not isinstance(turns, list) or not isinstance(strings, list):
        raise CockpitPointsError("invalid")
    if len(strings) > 4096 or len(turns) > 32_768:
        raise CockpitPointsError("limit")
    if not all(isinstance(s, str) and len(s) <= 512 for s in strings):
        raise CockpitPointsError("invalid")
    if entry.get("src") not in (None, "sqlite_db", "rpc_cache", "transcript_jsonl"):
        return [], []
    # The zero slot represents a missing field. No other strings leave this row.
    return ["", *strings], turns


def _turn(row, strings, choose, first, now):
    # CompactExactTurnTuple: timestamp, four one-based string indices, two
    # message-hash words, uncached input, pure output, thoughts, read, write.
    stamp, friendly, enum, response, _, _, _, fresh, output, thinking, cached, write = row
    if (type(stamp) is not int or not first <= stamp // 1000 <= now
            or not all(type(i) is int and 0 <= i < len(strings) for i in row[1:5])
            or not all(type(n) is int and 0 <= n <= 100_000_000 for n in row[7:])
            or write or fresh + cached > 100_000_000 or fresh + cached + output + thinking == 0):
        return None
    name = choose(strings[response], strings[friendly], strings[enum], bool(cached))
    if not name:
        return None
    # QuotaLens includes cache reads in input and stores thoughts separately.
    return [stamp // 1000, name, fresh + cached, output, cached, thinking]


def _rows(home, root, mapping):
    count = total = 0
    for name, digest in mapping.items():
        parts = ("antigravity_token_usage",)
        base = home
        if name != "default":
            parts += ("instance_cache", name)
            base = home / "AppData/Local/CockpitTools-Antigravity" / name
        source = ag._path_key(str(base / ".gemini/antigravity"))
        filename = f"scan-cache-v6-{digest}.sqlite"
        uri = _cache_uri(home, root, parts, filename)
        if not uri:
            continue
        with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
            _prepare(db, "conversation", {"payload"})
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_PAYLOAD + 4096)
            for kind, size, raw in db.execute("""SELECT typeof(payload), length(payload),
                    CASE WHEN typeof(payload)='blob' AND length(payload)<=? THEN payload END
                    FROM conversation LIMIT ?""", (_MAX_PAYLOAD, _MAX_ROWS - count + 1)):
                if kind != "blob":
                    raise CockpitPointsError("invalid")
                count += 1
                total += size
                if count > _MAX_ROWS or size > _MAX_PAYLOAD or total > _MAX_BYTES:
                    raise CockpitPointsError("limit")
                yield source, raw
        if "immutable=1" in uri and _cache_uri(home, root, parts, filename) != uri:
            raise CockpitPointsError("busy")


def _collect(home, root, mapping, first, now):
    choose = _resolver()
    seen = {}
    count = events = 0
    with closing(_rows(home, root, mapping)) as rows:
        for source, raw in rows:
            strings, turns = _decode(raw)
            count += len(turns)
            if count > _MAX_TURNS:
                raise CockpitPointsError("limit")
            for row in turns:
                if not isinstance(row, list) or len(row) != 12:
                    continue
                hi, lo = row[5:7]
                if not all(type(n) is int and 0 <= n < 2**64 for n in (hi, lo)) or not (hi or lo):
                    continue
                key = f"cockpit:{hi:016x}{lo:016x}"
                event = _turn(row, strings, choose, first, now)
                item = (row[0], event, source) if event else None
                # Do not choose between diverging fork copies, even if a third
                # copy or another installation agrees with one of them.
                if key in seen:
                    if seen[key] != item:
                        seen[key] = None
                else:
                    seen[key] = item
                    if event:
                        events += 1
                        if events > _MAX_EVENTS:
                            raise CockpitPointsError("limit")
    return sorted(((key, row[1], row[2]) for key, row in seen.items() if row is not None),
                  key=lambda item: (item[1][0], item[0]))


def read_events(home: Path, root: Path, since: int, now: int) -> list[tuple[str, list, str]]:
    """Return anonymous message ID, AG ledger fields and normalized source path.

    Time bounds are inclusive Unix seconds. Only Rust-mapped desktop caches
    are eligible. Errors use fixed codes and never include a file or raw row.
    """
    if type(since) is not int or type(now) is not int or not 0 <= since <= now < 32503680000:
        raise CockpitPointsError("invalid")
    try:
        mapping = _mapping()
        if not mapping:
            return []
        return _collect(Path(home), Path(root), mapping, max(1, since), now)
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
    except RecursionError:
        code = "limit"
    except (OSError, ValueError):
        code = "invalid"
    raise CockpitPointsError(code)
