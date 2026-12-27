"""Join local usage counters to observed Antigravity accounts, without login files.

Tokei's retained event ledger has no account field. A source path in the
metadata cache and a verified account interval are required for attribution.
Ambiguous events contribute only to the unassigned totals.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator


DAY = 86_400
RETENTION = 35 * DAY
OWNER_DB = "antigravity-attribution.sqlite"
LEDGER = "antigravity_quota_usage.json"
MODEL_ALIASES = {
    "gemini-pro-orchestrator-g1-pro": "google/gemini-4-argon",
    "gemini-pro-orchestrator-argon": "google/gemini-4-argon",
    "gemini-pro-orchestrator": "google/gemini-4-carbon",
    "gemini-pro-orchestrator-neon": "google/gemini-4-neon",
    "gemini-flash-worker-agy": "google/gemini-4-hydrogen",
}
WINDOWS = {
    "gemini-weekly": "Gemini · 周",
    "gemini-5h": "Gemini · 5 小时",
    "gemini-argon-weekly": "Argon · 周",
    "3p-weekly": "Claude / GPT · 周",
    "3p-5h": "Claude / GPT · 5 小时",
}
METRICS = {**{k: k for k in WINDOWS}, "gemini-argon-wtu-weekly": "gemini-argon-weekly"}
Point = tuple[int, float, int | None]
Event = tuple[int, str, int, int, int, float | None]
Span = tuple[int, int, str]
PriceBook = tuple[dict, dict]


def quota_trace(points: list[Point], now: int, duration: int) -> tuple[list[list], list[int]]:
    """Observed points and the first visible timestamp after each confirmed reset."""
    recent, boundaries = [], []
    deadline = None
    for at, value, end in points:
        if at > now or not _number(value) or value > 100:
            continue
        # A missing deadline carries no new evidence. Keep the last credible
        # deadline until it passes, allowing the estimator's 120s clock jitter.
        next_end = end if _number(end) and at < end <= at + duration + 120 else None
        crossed = deadline is not None and (at >= deadline or
                                            (next_end is not None and abs(next_end - deadline) > 120))
        if crossed or next_end is not None:
            deadline = next_end
        if at >= now - 7 * DAY:
            if crossed and recent:
                boundaries.append(len(recent))
            recent.append([at, value])
    limit = 256
    if len(recent) <= limit:
        return recent, [recent[i][0] for i in boundaries]

    # A rise without reset metadata is visually important, not proof of a reset.
    keep = {0, len(recent) - 1}
    # Don't reduce a quiet account to one dot in the 1h, 6h or 24h view.
    # Reserve a few real observations within each selectable time range.
    stamps = [p[0] for p in recent]
    for hours in (1, 6, 24, 168):
        first = bisect_left(stamps, now - hours * 3600)
        if first < len(recent):
            keep.update(first + (len(recent) - first - 1) * i // 6 for i in range(7))
    confirmed = set(boundaries)
    rises, changes = [], []
    for i in range(1, len(recent)):
        if i in confirmed:
            continue
        before, after = recent[i - 1][1], recent[i][1]
        if after > before + 1:
            rises.append(i)
        elif after != before:
            changes.append(i)
    for edges in (boundaries, rises, changes):
        slots = min(len(edges), (limit - len(keep)) // 2)
        for j in range(slots):
            start, stop = j * len(edges) // slots, (j + 1) * len(edges) // slots
            i = max(edges[start:stop], key=lambda k: abs(recent[k][1] - recent[k - 1][1]))
            keep.update((i - 1, i))
    kept = sorted(keep)
    # Even when a boundary itself was discarded, no visible line may cross it.
    breaks = {recent[kept[bisect_left(kept, i)]][0] for i in boundaries}
    return [recent[i] for i in kept], sorted(breaks)


def _json(path: Path) -> dict:
    if path.is_symlink():
        return {}
    with path.open(encoding="utf-8-sig") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def _db(path: Path) -> sqlite3.Connection:
    # Do not create a database or sidecars, and include committed WAL changes.
    wal = Path(str(path) + "-wal").is_file()
    if wal and not Path(str(path) + "-shm").is_file():
        raise sqlite3.OperationalError("Shared-memory index unavailable")
    query = "?mode=ro" if wal else "?mode=ro&immutable=1"
    db = sqlite3.connect(path.as_uri() + query, uri=True, timeout=0.3)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _number(value: Any) -> bool:
    return type(value) in (float, int) and 0 <= value < 1e18


def _plan(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[\w .+()-]{1,56}", value) else "套餐未知"


def _account(uid: str, email: str, plan: Any, active: bool) -> dict:
    anon = _digest("antigravity:" + uid)[:16]
    name, _, domain = email.partition("@")
    label = "Antigravity " + anon[:4]
    if name and re.fullmatch(r"[\w.-]+", domain):
        label = name[:min(3, max(1, len(name) - 1))] + "***@" + domain
    return dict(id=anon, platform="antigravity", label=label, plan=_plan(plan), active=active,
                windows=[], models=[], basis="Cockpit 额度历史 · Tokei 本机用量")


def _summaries(root: Path, accounts: dict, emails: dict, created: dict) -> None:
    with closing(_db(root / "antigravity_accounts.sqlite")) as db:
        try:
            row = db.execute("SELECT json_extract(state,'$.current_id') "
                             "FROM account_index_state WHERE singleton=1").fetchone()
        except sqlite3.OperationalError:
            row = None
        for uid, email, plan, stamp in db.execute(
            "SELECT account_id,email,plan_type,created_at FROM summaries WHERE source=0"
        ):
            if not isinstance(uid, str) or not uid or not _number(stamp):
                continue
            addr = str(email or "").strip().casefold()
            accounts[uid] = _account(uid, addr, plan, bool(row and row[0] == uid))
            created[uid] = int(stamp)
            if addr:
                emails[addr] = uid if addr not in emails else None


def _observations(root: Path, accounts: dict, created: dict, first: int, now: int,
                  history: dict, *, preserve_history: bool = False) -> None:
    """Seek via the composite primary key, never scan millions of per-model rows."""
    path = root / "platform-quota-history-v1.sqlite"
    if not path.is_file():
        return
    with closing(_db(path)) as db:
        prefix = " FROM quota_observations WHERE platform='antigravity' AND account_id=?"
        if not accounts:
            last = ""
            for _ in range(512):
                row = db.execute("SELECT account_id FROM quota_observations "
                                 "WHERE platform='antigravity' AND account_id>? "
                                 "ORDER BY account_id LIMIT 1", (last,)).fetchone()
                if not row:
                    break
                last = row[0]
                created[last] = db.execute("SELECT max(account_created_at)" + prefix, (last,)).fetchone()[0]
        query = ("SELECT observed_at,remaining,reset_at" + prefix +
                 " AND account_created_at=? AND metric=? AND observed_at<=?")
        for uid, born in created.items():
            for metric, key in METRICS.items():
                args = (uid, born, metric, now * 1000 + 999)
                latest = db.execute(query + " ORDER BY observed_at DESC LIMIT 1", args).fetchone()
                if not latest or (uid not in accounts and latest[0] < first * 1000):
                    continue
                rows = db.execute(query + " AND observed_at>=? ORDER BY observed_at",
                                  args + (first * 1000,)) if latest[0] >= first * 1000 else [latest]
                points = history[uid][key]
                for at, remaining, reset in rows:
                    if _number(at) and at >= born * 1000 and _number(remaining) and remaining <= 100:
                        points[int(at / 1000)] = (remaining, int(reset / 1000)
                                                  if _number(reset) and reset else None)
            current = max((max(rows) for rows in history[uid].values() if rows), default=0)
            if current and uid not in accounts:
                accounts[uid] = _account(uid, "", None, False)
            if preserve_history:
                continue
            for key, rows in list(history[uid].items()):
                # A more recently refreshed pool must not erase a week of
                # observations from another pool, including expired 5h windows.
                if not rows or max(rows) < min(current - DAY, now - 7 * DAY):
                    del history[uid][key]


def _snapshot_points(quota: dict) -> Iterator[tuple[str, float, int | None]]:
    if not isinstance(quota.get("windows"), list):
        return
    readings = {}
    for item in quota["windows"]:
        if not isinstance(item, dict) or item.get("usage_known") is False:
            continue
        key = METRICS.get(str(item.get("id")).removeprefix("antigravity-"))
        if not key:
            continue
        rem, used = item.get("remaining_pct"), item.get("used_pct")
        if rem is None and _number(used):
            rem = round(100 - used, 6)
        reset = item.get("reset")
        if _number(rem) and rem <= 100:
            row = (key, rem, int(reset) if _number(reset) and reset else None)
            # A pre-upgrade snapshot may still contain both Argon aliases.
            # Never choose a percentage by the order of those entries.
            if readings.setdefault(key, row) != row:
                readings[key] = None
    yield from (row for row in readings.values() if row is not None)


def _recent_snapshot(path: Path, accounts: dict, emails: dict, history: dict, now: int, created: dict,
                     origins=None) -> None:
    if not path.is_file():
        return
    record = _json(path).get("providers", {}).get("antigravity", {}).get("quota", {})
    for entry in record.get("entries", [{"quota": record}]):
        quota = entry.get("quota", {})
        email = str(quota.get("account") or "").strip().casefold()
        at = quota.get("updated")
        if not email or not _number(at) or at > now or not quota.get("available"):
            continue
        uid = emails.get(email, "local:" + email)
        if not uid or at < created.get(uid, 0):
            continue
        if uid not in accounts:
            accounts[uid] = _account(uid, email, quota.get("plan"), not accounts and not quota.get("stale"))
            accounts[uid]["basis"] = "Tokei 本机额度快照"
        # Same one-way key as the native quota collector. Only exact,
        # unambiguous identities can acquire a dollar estimate in a tool card.
        if not quota.get("stale"):
            accounts[uid]["providerRef"] = _digest("antigravity-account\0" + email)
        if quota.get("plan"):
            accounts[uid]["plan"] = _plan(quota["plan"])
        for key, rem, reset in _snapshot_points(quota):
            points = history[uid][key]
            if int(at) > max(points, default=0):
                points[int(at)] = (rem, reset)
                if origins is not None:
                    origins[(uid, key)][int(at)] = "antigravity-local"


def _path_key(path: str) -> str:
    return path.replace("\\", "/").removeprefix("//?/").rstrip("/").casefold()


def _source_id(path: str) -> str:
    return _digest("antigravity:source:" + _path_key(path))


def _sources(tokei: Path, *, read_json=_json, inspect_event=None) -> Iterator[tuple[str, str, str]]:
    """Rejoin only the Gemini usage metadata shards, never open session transcripts."""
    directory = tokei / "cache" / "scan_cache.d"
    manifest = read_json(directory / "manifest.json")
    names = manifest.get("shards", {}).get("gemini", [])
    for name in ([names] if isinstance(names, str) else names):
        if not re.fullmatch(r"gemini(?:\.b\d{3})?\.[a-f0-9]{16}\.json", name):
            raise ValueError("Unexpected Gemini shard")
        data = read_json(directory / name)
        entries = ((path, item) for _, path, item in data["items"]) if "items" in data else data.items()
        for path, item in entries:
            if not path.endswith(".db") or item.get("rank") != 3:
                continue
            parts = _path_key(path).rsplit("/", 2)
            if len(parts) != 3 or parts[1] != "conversations":
                continue
            source = parts[0]
            sid = str(item.get("sid") or path.replace("\\", "/").rsplit("/", 1)[-1])
            for event in item.get("events", []):
                legacy = _digest(sid + ":" + str(event["id"]))[:32] if event.get("id") else ""
                key = event.get("response_key")
                response = event.get("response_id")
                if not key and isinstance(response, str) and 0 < len(response) <= 128 and (
                        response.isprintable() and response == response.strip()):
                    key = _digest("resp:" + response)[:32]
                if not isinstance(key, str) or not key:
                    if not legacy:
                        continue
                    key, legacy = legacy, ""
                if inspect_event is not None:
                    inspect_event(path, sid, event, key, legacy)
                yield key, legacy, source


def _bindings(root: Path, created: dict, accounts: dict) -> dict[str, list[Span]]:
    by_root: dict[str, list[Span]] = defaultdict(list)
    path = root / "account_usage_attribution.json"
    for name, rows in (_json(path) if path.is_file() else {}).items():
        if not name.startswith("antigravity:") or not isinstance(rows, list):
            continue
        source = _path_key(name.split(":", 1)[1])
        for row in rows:
            start, stop, uid = row.get("from"), row.get("to"), row.get("account_id")
            if isinstance(uid, str) and uid and _number(start) and _number(stop) and stop > start:
                # Ledger timestamps have second precision. Avoid assigning a
                # second that straddles a login change to either account.
                for edge in (start, stop):
                    if edge % 1000:
                        second = int(edge // 1000)
                        by_root[source].append((second, second + 1, ""))
                by_root[source].append((max(math.ceil(start / 1000), created.get(uid, 0)),
                                        int(stop / 1000), uid))
    for uid in created:
        if uid in accounts:
            cli = root / "antigravity_cli_profiles" / _digest(uid) / ".gemini" / "antigravity-cli"
            by_root[_path_key(str(cli))].append((created[uid], 2**40, uid))
    return by_root


def _prices(roots: list[Path], warnings: list[str]) -> PriceBook:
    # Reprice both ledger versions with one table. File mtime must not decide
    # whether the very same request is priced or which rate is used.
    models, aliases = {}, MODEL_ALIASES.copy()
    # In source the script lives in windows/, while packaged releases put
    # both price files beside this module in collector/.
    folder = Path(__file__).resolve().parent
    bundled = folder.parent if folder.name.casefold() == "windows" else folder
    for filename in ("pricing.json", "pricing_overrides.json"):
        for source in (bundled, *roots):
            path = source / filename
            if not path.is_file():
                continue
            try:
                data = _json(path)
                rates, names = data.get("models", {}), data.get("aliases", {})
                if not isinstance(rates, dict) or not isinstance(names, dict):
                    raise ValueError("Invalid price table")
                models.update(rates)
                aliases.update({k: v for k, v in names.items() if isinstance(v, str)})
            except (OSError, ValueError):
                warnings.append("Antigravity 价格表不完整，无法确认单价的请求仅统计用量。")
    return models, aliases


def _canonical(name: str, aliases: dict) -> str:
    model = name.lower().removeprefix("google/")
    if model in aliases:
        return aliases[model]
    model = re.sub(r"-(?:tiered-)?(?:low|medium|high|xhigh)$", "", model)
    if model.startswith("gemini-"):
        return "google/" + re.sub(r"^(gemini-4-(?:argon|neon))-(?:trial|control)$", r"\1", model)
    if model.startswith("claude-"):
        return "anthropic/" + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model)
    return "openai/" + model if model.startswith("gpt-") else model


def _rates(model: str, pricing: PriceBook) -> dict | None:
    prices, aliases = pricing
    rates = prices[model] if model in prices else prices.get(_canonical(model, aliases))
    if isinstance(rates, dict) and all(_number(rates.get(k)) for k in ("in", "out")):
        return rates
    return None


_LEDGER_UNAVAILABLE = "一份 Antigravity 本机账本不可用。"
_LEDGER_INCOMPLETE = "一份 Antigravity 本机账本不可用，已保留其他有效记录。"


def _ledgers(roots: list[Path], first: int, now: int, warnings: list[str],
             pricing: PriceBook, *, read_json=_json, inspect_source=None) -> tuple[dict, dict, dict]:
    """The account build and stock app may both retain the same response."""
    # Scope lookup results, including unknown prices, to this report's price book.
    @lru_cache(maxsize=256)
    def lookup(model):
        return _rates(model, pricing)

    records: dict[str, Event] = {}
    sources: dict[str, str | None] = {}
    upgrades: dict[str, str | None] = {}
    files = []
    for root in roots:
        try:
            files.append(((root / LEDGER).stat().st_mtime_ns, root))
        except FileNotFoundError:
            continue
        except OSError:
            warnings.append(_LEDGER_UNAVAILABLE)
    # Stable sort gives the account edition precedence on identical mtimes.
    for _, root in sorted(files, key=lambda item: item[0]):
        try:
            ledger = read_json(root / LEDGER)
            if ledger.get("version", 2) not in (1, 2):
                raise ValueError("Unsupported ledger")
            for key, row in ledger["events"].items():
                event = _read_event(row, first, now, pricing, lookup)
                if key and event is not None:
                    if key in records and records[key][0] != event[0]:
                        sources[key] = None
                    records[key] = event
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            warnings.append(_LEDGER_INCOMPLETE)
    if not records:
        return {}, {}, {}
    # Either installation may have retained the only source metadata, even
    # if its ledger is absent or corrupted. Join after loading both ledgers.
    inspect_event = None
    if inspect_source is not None:
        def inspect_event(path, sid, event, key, legacy):
            recorded = records.get(key) or records.get(legacy)
            if recorded is not None:
                inspect_source(path, sid, event, key, legacy, recorded)
    for root in roots:
        if not (root / "cache" / "scan_cache.d" / "manifest.json").is_file():
            continue
        try:
            for key, old, source in _sources(root, read_json=read_json, inspect_event=inspect_event):
                if key not in records and old not in records:
                    continue
                for ident in (key, old):
                    if ident:
                        sources[ident] = source if sources.get(ident, source) == source else None
                if old and old != key:
                    upgrades[old] = key if upgrades.get(old, key) == key else None
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            warnings.append("Antigravity 会话来源记录不完整，缺少依据的请求暂列未归属。")
    linked = defaultdict(list)
    legacy_primaries = {}
    for old, key in upgrades.items():
        # A v1 session/step key and v2 response key are equivalent only with
        # an explicit metadata link. Never coalesce merely similar requests.
        if key is None:
            sources[old] = None
            continue
        if key not in records and old in records:
            # Forks can expose several old step IDs for a single verified
            # response before the v2 ledger row arrives. Retain one real
            # primary and route its siblings through the usual equality and
            # source-conflict checks below. Keep the response as an alias.
            primary = legacy_primaries.setdefault(key, old)
            if primary != old:
                key = primary
        if old in records and key in records:
            if records[old] != records[key]:
                sources[old] = sources[key] = None
                continue
            del records[old]
        primary, alternate = (key, old) if key in records else (old, key)
        if sources.get(alternate) != sources.get(primary):
            sources[primary] = None
        linked[primary].append(alternate)
    return records, sources, linked


def _read_event(row: Any, first: int, now: int, pricing: PriceBook, lookup=None) -> Event | None:
    if not isinstance(row, list) or len(row) != 6:
        return None
    at, model, inp, out, cached, thoughts = row
    if (not isinstance(model, str) or not re.fullmatch(r"[\w./:() +_-]{1,120}", model)
            or type(at) is not int or not first <= at <= now
            or not all(type(n) is int and 0 <= n <= 100_000_000 for n in row[2:])
            or cached > inp or inp + out + thoughts == 0):
        return None
    rates = lookup(model) if lookup is not None else _rates(model, pricing)
    cost = None
    if rates and (not cached or _number(rates.get("cache_read"))):
        cost = ((inp - cached) * rates["in"] + (cached * rates["cache_read"] if cached else 0)
                + (out + thoughts) * rates["out"]) / 1e6
    return at, model, inp, cached, out + thoughts, cost


@contextmanager
def _owner_store(state: Path | None, local: sqlite3.Connection | None):
    if local is not None:
        # The standalone collector owns the transaction and its lifetime.
        yield local, "agy_ownership"
        return
    path = state / OWNER_DB
    state.mkdir(parents=True, exist_ok=True)
    if state.is_symlink() or any(Path(str(path) + suffix).is_symlink()
                                 for suffix in ("", "-journal", "-wal", "-shm")):
        raise OSError("Invalid state location")
    with closing(sqlite3.connect(path, timeout=0.5)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS ownership (
                     event TEXT NOT NULL, at INTEGER NOT NULL, owner TEXT NOT NULL, canonical TEXT NOT NULL,
                     PRIMARY KEY(event, at)) WITHOUT ROWID""")
        yield db, "ownership"


def _disjoint_links(records, linked) -> bool:
    """A shortcut is safe only if every current alias belongs to one primary."""
    seen = set()
    for names in linked.values():
        for name in names:
            if name in records or name in seen:
                return False
            seen.add(name)
    return True


def _retain(state: Path | None, now: int, records: dict[str, Event], linked: dict,
            live: dict[str, str], unverified: dict[str, str], *,
            local: sqlite3.Connection | None = None, read_only=False) -> dict[str, str]:
    """Merge evidence under a single writer lock. Empty owner is a conflict
    marker, distinct from absent evidence. Never retain usage or source paths.
    """
    if local is None and (state is None or not live and not (state / OWNER_DB).exists()):
        return {}
    cutoff = now - RETENTION
    resolved = live.copy()
    duplicates: set[str] = set()
    with _owner_store(state, local) as (db, table):
        if not read_only:
            db.execute(f"DELETE FROM {table} WHERE at < ?", (cutoff,))
        if not records:
            return resolved
        independent = _disjoint_links(records, linked)
        prior, owners = {}, {}
        aliases = defaultdict(list)
        for key, at, owner, master in db.execute(
                f"SELECT event,at,owner,canonical FROM {table} WHERE at BETWEEN ? AND ?", (cutoff, now)):
            identity = key, at
            prior[identity] = owners.setdefault(owner, owner), master or key
            if master and master != key:
                # (event, at) is unique in both schemas. Reuse its tuple.
                aliases[master, at].append(identity)
        # A previously verified v1/v2 link must still collapse duplicate
        # ledger rows when Cockpit and the scan cache have both rolled over.
        groups = defaultdict(list)
        updates = []
        valid = {aid for aid in (*owners, *set(live.values()))
                 if isinstance(aid, str) and re.fullmatch("[0-9a-f]{16}", aid)}
        for key, event in records.items():
            at = event[0]
            if at < cutoff:
                continue
            identity = (_digest("antigravity:event:" + key), at)
            identities = [identity]
            identities.extend((_digest("antigravity:event:" + k), at) for k in linked.get(key, ()))
            if independent and key not in unverified:
                previous = prior.get(identity)
                if previous is None and not any(k in prior or k in aliases for k in identities):
                    # New, independent group. No other current or retained
                    # primary can claim any of these keys, even after rotation.
                    if key in live:
                        owner = live[key] if live[key] in valid else ""
                        resolved[key] = owner
                        if not read_only:
                            updates.extend((digest, at, owner, "" if digest == identity[0] else identity[0])
                                           for digest, _ in identities)
                    continue
                if previous is not None:
                    owner, master = previous
                    # A warm result is final only when *all* stored aliases
                    # are present, agree on owner, and live evidence agrees.
                    # Any missing copy still needs the full merge below.
                    if ((owner in valid or owner == "") and live.get(key, owner) == owner
                            and (master, at) in identities
                            and len(identities) == 1 + len(aliases.get((master, at), ()))
                            and all(prior.get(k) == previous for k in identities[1:])):
                        resolved[key] = owner
                        continue
            canonical = next((prior[k][1] for k in identities if k in prior), identities[0][0])
            groups[canonical, at].append((key, identities))
        for (canonical, at), members in groups.items():
            keys = [key for key, _ in members]
            identities = {ident for _, group in members for ident in group}
            # Conflicting evidence on one key invalidates all old copies,
            # including an alias whose ledger is temporarily unavailable.
            identities.update(aliases.get((canonical, at), ()))
            identities.add((canonical, at))
            known = {prior[k][0] for k in identities if k in prior}
            known.update(live[k] for k in keys if k in live)
            if not known:
                continue
            # A stale span can contradict existing evidence, but cannot
            # establish an owner without a registered account.
            known.update(unverified[k] for k in keys if k in unverified)
            if len(keys) > 1:
                if all(records[k] == records[keys[0]] for k in keys[1:]):
                    duplicates.update(keys[1:])
                else:
                    known.add("")
            owner = known.pop() if len(known) == 1 else ""
            if not isinstance(owner, str) or not re.fullmatch("[0-9a-f]{16}", owner):
                owner = ""
            for key in keys:
                resolved[key] = owner
            if not read_only:
                updates.extend((*k, owner, canonical if k[0] != canonical else "")
                               for k in identities if prior.get(k) != (owner, canonical))
        if not read_only:
            db.executemany(f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?)", updates)
    for key in duplicates:
        del records[key]
        # The count below controls whether late native requests still need
        # their exact Cockpit evidence. Only surviving keys count as resolved.
        resolved.pop(key, None)
    return resolved


def prepare_usage(home: Path, since: int, now: int, *, persistent: bool):
    """Read prices and usage metadata without taking the account ledger's write lock."""
    warnings: list[str] = []
    try:
        home = Path(home).absolute()
        roots = [home / ".tokei", home / ".tokei-accounts"]
        pricing = _prices(roots, warnings)
        # Retain older evidence even on a today-only refresh before metadata rolls off.
        first = min(now - (RETENTION if persistent else 8 * DAY), since)
        return pricing, _ledgers(roots, first, now, warnings, pricing), warnings
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        warnings.append("Antigravity 用量记录暂不可用。")
        return ({}, {}), None, warnings


def _binding_index(spans: list[Span]) -> tuple[list[int], list[str | None]]:
    """Index half-open spans. None is absence, "" is conflicting evidence."""
    times, owners = [], []
    active = Counter()
    changes = sorted((at, delta, uid) for start, stop, uid in spans if start < stop
                     for at, delta in ((start, 1), (stop, -1)))
    for at, delta, uid in changes:
        active[uid] += delta
        if not active[uid]:
            del active[uid]
        if not times or times[-1] != at:
            times.append(at)
            owners.append(None)
        owners[-1] = None if not active else next(iter(active)) if len(active) == 1 else ""
    return times, owners


def _usage(ledgers, bindings: dict, since: int, now: int, warnings: list[str],
           reasons: Counter, state: Path | None, accounts: dict, created: dict,
           db: sqlite3.Connection | None = None, *, other_reasons=(), observe_request=None) -> dict:
    records, sources, linked = ledgers
    by_id = {a["id"]: uid for uid, a in accounts.items()}
    live: dict[str, str] = {}
    unverified: dict[str, str] = {}
    conflicts: dict[str, str] = {}
    paths, indexes = {}, {}
    for key, event in records.items():
        source = sources.get(key)
        if db is not None and source:
            if key.startswith("cockpit:") and re.fullmatch(r"digest:[a-f0-9]{64}", source):
                source = source[7:]
            else:
                if source not in paths:
                    paths[source] = _source_id(source)
                source = paths[source]
        if source not in indexes:
            indexes[source] = _binding_index(bindings.get(source, []))
        times, owners = indexes[source]
        pos = bisect_right(times, event[0]) - 1
        uid = owners[pos] if pos >= 0 else None
        if key in sources and source is None:
            conflicts[key] = "来源记录冲突"
        elif uid == "":
            conflicts[key] = "切号边界或多个账号绑定重叠"
        elif uid is not None:
            if uid in accounts:
                live[key] = accounts[uid]["id"]
            else:
                unverified[key] = uid if db is not None else _digest("antigravity:" + uid)[:16]
        if key in conflicts:
            live[key] = ""
    resolved = live
    if db is not None or state is not None:
        try:
            resolved = _retain(state, now, records, linked, live, unverified, local=db,
                               read_only=observe_request is not None)
            if db is not None and len(resolved) < len(records):
                if __package__:
                    from .quota_cockpit_usage import returning_agy_owners
                else:
                    from quota_cockpit_usage import returning_agy_owners
                returning_agy_owners(db, records, sources, resolved, unverified)
        except (OSError, sqlite3.Error):
            warnings.append("Antigravity 归属缓存忙或不可用，未核实的请求暂列未归属。")
            # A competing writer may possess contrary evidence.
            if db is not None or (state / OWNER_DB).exists():
                resolved = {}
    events: dict[str, list[Event]] = defaultdict(list)
    for key, event in records.items():
        anon = resolved.get(key)
        owner = by_id.get(anon, "")
        if owner and created.get(owner, 0) > event[0]:
            owner = ""
            conflicts[key] = "早于当前账号的登记时间"
        if anon and anon not in by_id and event[0] >= since:
            # The profile has been removed. Keep verified usage visible without
            # attaching it to a new login, even if the email address is reused.
            owner = by_id[anon] = "retained:" + anon
            accounts[owner] = dict(id=anon, platform="antigravity", label="Antigravity " + anon[:4],
                                   plan="套餐未知", active=False, windows=[], models=[],
                                   basis="历史账号 · 已核实的本机用量")
        if not owner and event[0] >= since:
            if key in conflicts:
                reason = conflicts[key]
            elif anon == "":
                reason = "历史归属与当前记录冲突"
            elif key in unverified:
                reason = "账号已移除或无法核实"
            elif not sources.get(key):
                reason = "缺少来源或会话已清理"
            else:
                reason = "缺少对应时间的账号绑定"
            reasons[reason] += 1
            for cutoff, counts in other_reasons:
                if event[0] >= cutoff:
                    counts[reason] += 1
        if observe_request is None:
            events[owner].append(event)
        else:
            observe_request(key, event, accounts.get(owner))
    return events


_TOKEN_LEDGER_LIMIT = 64 * 1024 * 1024
TOKEN_LEDGER_TOO_LARGE = "antigravity_ledger_too_large"


def observe_tokens(db: sqlite3.Connection, home: Path, now: int, start: int, stop: int,
                   observer: Callable[[int, str, int, dict | None], None]) -> list[str]:
    """Use the same evidence and cross-installation dedupe for a bounded token-only read."""
    if __package__:
        from .quota_local_agy import load_context
    else:
        from quota_local_agy import load_context
    home = home.absolute()
    warnings: list[str] = []
    # A missing price never changes token ownership. Exclude other Gemini
    # sources: the combined tool ledger cannot prove which account ran them.
    # The legacy event file is a single JSON object with no date index. Only
    # this optional query limits its decoding footprint, never account scans.
    roots = []
    for root in (home / ".tokei", home / ".tokei-accounts"):
        try:
            if (root / LEDGER).stat().st_size > _TOKEN_LEDGER_LIMIT:
                warnings.append(TOKEN_LEDGER_TOO_LARGE)
                continue
        except OSError:
            pass  # A missing event file can still have useful source metadata.
        roots.append(root)
    ledgers = _ledgers(roots, start, stop - 1, warnings, ({}, {}))
    if not ledgers[0]:
        return warnings
    accounts, created, bindings = load_context(db, home, now)
    usage = _usage(ledgers, bindings, start, now, warnings, Counter(), None, accounts, created, db)
    for uid, events in usage.items():
        owner = accounts.get(uid)
        for at, model, inp, _, out, _ in events:
            observer(at, model, inp + out, owner)
    return warnings


def add_daily(bucket: dict, at: int, tokens: int, cost: float | None, hourly: bool) -> None:
    """Shared chart buckets for both providers, after deduplication and attribution."""
    local = datetime.fromtimestamp(at)
    day = local.isoformat(timespec="hours") if hourly else local.date().isoformat()
    _add_bucket(bucket, day, tokens, cost)


def _add_bucket(bucket, day, tokens, cost):
    if day not in bucket:
        bucket[day] = dict(day=day, tokens=0, requests=0, cost=0.0, unknown=0)
    row = bucket[day]
    row["tokens"] += tokens
    row["requests"] += 1
    if cost is None:
        row["unknown"] += 1
    else:
        row["cost"] += cost


def ordered_days(bucket: dict) -> list[dict]:
    return [bucket[day] for day in sorted(bucket)]


class PeriodDays:
    """One local-day series per account plus today's hours, shared by all periods."""

    def __init__(self, ranges, slices=None):
        self.slices = slices
        self.days, self.hours = {}, {}
        self.hour_start = next((start for start, hourly in ranges.values() if hourly), None)
        self.dates = {start: datetime.fromtimestamp(start).date().isoformat()
                      for start, hourly in ranges.values() if not hourly}

    def add(self, at, model, inp, cached, out, cost):
        local = datetime.fromtimestamp(at)
        tokens = inp + out  # input already includes cached tokens
        if self.hour_start is not None and at >= self.hour_start:
            stamp = local.isoformat(timespec="hours")
            _add_bucket(self.hours, stamp, tokens, cost)
        else:
            stamp = local.date().isoformat()
        if self.dates:
            _add_bucket(self.days, stamp[:10], tokens, cost)
        # One sparse series per public account, not per reporting range. Today
        # appears once (by hour); roll it up on demand when a whole day is selected.
        if self.slices is None:
            return
        if stamp not in self.slices:
            self.slices[stamp] = {}
        series = self.slices[stamp]
        if series is None:
            return
        if model not in series:
            if len(series) >= 128 or len(model) > 256:
                self.slices[stamp] = None  # use the exact account total, never truncate a list
                return
            series[model] = [0, 0, 0, 0, 0.0, 0]
        row = series[model]
        row[0] += 1
        row[1] += inp
        row[2] += cached
        row[3] += out
        if cost is None:
            row[5] += 1
        else:
            row[4] += cost

    def rows(self, since, hourly):
        if hourly:
            return ordered_days(self.hours)
        return [self.days[day] for day in sorted(self.days) if day >= self.dates[since]]


def _charges(row: dict, pricing: PriceBook) -> dict | None:
    """All Antigravity requests for a model use one set of rates per report."""
    rates = _rates(row["model"], pricing)
    if row["cost"] is None or not rates or not _number(rates.get("cache_read")):
        return None
    fresh = (row["input"] - row["cached"]) * rates["in"] / 1e6
    cached = row["cached"] * rates["cache_read"] / 1e6
    output = row["output"] * rates["out"] / 1e6
    # The uncached comparison can be negative. It never alters actual cost.
    savings = row["cached"] * (rates["in"] - rates["cache_read"]) / 1e6
    tier = dict(tier="standard", long=False, fallback=False, requests=row["requests"],
                inputRate=rates["in"], cacheRate=rates["cache_read"], outputRate=rates["out"],
                fresh=fresh, cached=cached, output=output)
    return dict(fresh=fresh, cached=cached, output=output, savings=savings, tiers=[tier])


def _breakdowns(events: list[Event], ranges: dict, pricing: PriceBook, *, slices=None) -> dict:
    """One pass over priced events. Preserve the original summation order per range."""
    buckets = {name: {} for name in ranges}
    daily = PeriodDays(ranges, slices)
    first = min(start for start, _ in ranges.values())
    for at, model, inp, cached, out, cost in events:
        if at < first:
            continue
        daily.add(at, model, inp, cached, out, cost)
        for name, (start, _) in ranges.items():
            if at < start:
                continue
            models = buckets[name]
            if model not in models:
                models[model] = dict(model=model, requests=0, input=0, cached=0, output=0, cost=0.0)
            row = models[model]
            row["requests"] += 1
            row["input"] += inp
            row["cached"] += cached
            row["output"] += out
            row["cost"] = row["cost"] + cost if row["cost"] is not None and cost is not None else None
    result = {}
    for name, models in buckets.items():
        for row in models.values():
            charges = _charges(row, pricing)
            if charges is not None:
                row["charges"] = charges
        ordered = sorted(models.values(), key=lambda m: m["input"] + m["output"], reverse=True)
        result[name] = ordered, daily.rows(*ranges[name])
    return result


def _breakdown(events: list[Event], since: int, hourly: bool,
               pricing: PriceBook) -> tuple[list[dict], list[dict]]:
    return _breakdowns(events, {None: (since, hourly)}, pricing)[None]


def _in_pool(model: str, key: str, separate_argon: bool) -> bool | None:
    """None means the family is unknown, so no pool is safe to calibrate."""
    name = _canonical(model, MODEL_ALIASES).rsplit("/", 1)[-1]
    if name.startswith(("claude-", "gpt-")):
        return key.startswith("3p-")
    if name.startswith("gemini-"):
        if key.startswith("3p-"):
            return False
        return not (key.endswith("weekly") and separate_argon) or ("argon" in name) == ("argon" in key)
    return None


def _window(key: str, raw: dict, now: int, events: list[Event], unknown: list[Event],
            separate_argon: bool, sources: dict | None = None, *, orphan_times: dict | None = None,
            argon_history: dict | None = None) -> dict:
    points: list[Point] = [(t, *values) for t, values in sorted(raw.items())]
    at, remaining, reset = points[-1]
    duration = 7 * DAY if key.endswith("weekly") else 18000
    trace, breaks = quota_trace(points, now, duration)
    result = dict(key=key, label=WINDOWS[key], remaining=remaining, observedAt=at, resetAt=reset, expired=False,
                  history=[[at, remaining]], trace=trace, traceBreaks=breaks,
                  sampleCost=None, sampleDrop=None, sampleTokens=0,
                  sampleCount=0, skipped=0, reason="")
    if not reset:
        # An omitted deadline cannot renew a balance beyond the previously
        # observed cycle. This is only a freshness bound, never a new reset
        # observation or evidence for estimating a subscription value.
        for stamp, _, prior in reversed(points):
            if prior is not None:
                if type(prior) is int and at < prior <= stamp + duration + 120:
                    result["validUntil"] = prior
                break
    if (reset and reset <= now) or (not reset and result.get("validUntil", at + duration) <= now):
        return {**result, "expired": True, "estimateIssue": "expired", "reason": "额度快照已过期，请刷新账号额度。"}
    if not reset:
        return {**result, "estimateIssue": "full_no_reset" if remaining == 100 else "missing_reset",
                "reason": "缺少该额度池的重置时间。"}
    if reset > at + duration + 120:
        return {**result, "expired": True, "estimateIssue": "invalid_reset",
                "reason": "额度重置时间超出当前周期，暂不估算。"}
    # Cockpit records integer percentages. Alternating floor/round samples
    # can move up by one point. Compare against the entire suffix maximum
    # so a gradual refill of several points still starts a new segment.
    first = len(points) - 1
    peak, peak_time = remaining, at
    sources = sources or {}
    while first > 0:
        t, value, end = points[first - 1]
        # A native 58.3% may follow alternating 57/58% integer records.
        # Compare in the coarser unit for this boundary only, retaining
        # the precise percentages for the chart and all dollar calculations.
        previous = sources.get(t, "cockpit")
        mixed = (sources.get(peak_time) in ("antigravity-local", "agy-cli")
                 and (previous == "imported" or previous.startswith("cockpit")) and value == int(value))
        rise = (int(peak) if mixed else peak) - value
        # The 120s allowance covers clock corrections *before* the deadline.
        # Never bridge a reset already crossed by the next reading, or a
        # jump between adjacent deadlines that the trace marks as a break.
        next_at, _, next_end = points[first]
        if (not end or end <= next_at or abs(end - next_end) > 120
                or abs(end - reset) > 120 or rise > 1 or t < reset - duration):
            break
        if value > peak:
            peak, peak_time = value, t
        first -= 1
    series = points[first:]
    if len(series) == 1:
        return {**result, "estimateIssue": "no_drop", "reason": "等待同一周期的下一次额度变化"}
    stride = max(1, math.ceil(len(series) / 240))
    result["history"] = [[t, value] for t, value, _ in series[:-1:stride]] + [[at, remaining]]
    # Only drops evidenced by priced, account-bound events in this specific
    # pool can calibrate a capacity estimate. Unmatched drops remain visible.
    active = []
    begin, end = series[0][0], series[-1][0]

    @lru_cache(maxsize=256)
    def pool_for(model):
        # An older Argon window is still Argon-only even if the current
        # Gemini readings no longer have a distinct Argon pool.
        return _in_pool(model, key, separate_argon or key == "gemini-argon-weekly")

    # An expired Argon window may still overlap older samples of the active
    # shared week. Its expiry cannot move those past calls to another pool.
    # Limit the exclusion to actually observed [reading, deadline) ranges.
    split = []
    if key == "gemini-weekly" and not separate_argon and argon_history:
        for stamp, (_, deadline) in sorted(argon_history.items()):
            if not deadline or not stamp < deadline <= stamp + duration + 120 or deadline <= begin or stamp > end:
                continue
            if split and stamp <= split[-1]:
                split[-1] = max(split[-1], deadline)
            else:
                split.extend((stamp, deadline))

    def prior_argon(event):
        return bisect_right(split, event[0]) % 2 and _in_pool(event[1], "gemini-argon-weekly", True)

    if orphan_times is None or split:
        # Mixed historical periods are account-specific, so cannot share
        # the generic pool index with another account.
        unassigned = sorted(e[0] for e in unknown if begin < e[0] <= end and pool_for(e[1]) is not False
                            and not (split and prior_argon(e)))
    else:
        # Unknown requests are shared by every account. Only the weekly
        # Gemini family changes its membership when Argon is split out.
        pool = key, separate_argon and key == "gemini-weekly"
        if pool not in orphan_times:
            earliest = now - duration - 120
            orphan_times[pool] = sorted(e[0] for e in unknown
                                        if earliest < e[0] <= now and pool_for(e[1]) is not False)
        unassigned = orphan_times[pool]
    uncertain = []
    for event in events:
        if not begin < event[0] <= end:
            continue
        belongs = pool_for(event[1])
        if belongs is None:
            uncertain.append(event[0])
        elif belongs and not (split and prior_argon(event)):
            active.append(event)
    active.sort(key=lambda e: e[0])
    times = [e[0] for e in active]
    uncertain.sort()
    cost, drop = 0.0, 0.0
    # Older local snapshots may round a CLI percentage to four decimals. For
    # each repeated coarse value, prefer an adjoining, more precise reading
    # from the other source. Keep both the chart and same-source ticks intact.
    values = [v for _, v, _ in series]
    i = 0
    while i < len(values):
        j = i + 1
        while j < len(values) and values[j] == values[i]:
            j += 1
        for neighbor, edge in ((i - 1, i), (j, j - 1)):
            if not 0 <= neighbor < len(values):
                continue
            stamp, precise, _ = series[neighbor]
            if (precise != values[i] and round(precise, 4) == values[i]
                    and sources.get(stamp) != sources.get(series[edge][0])):
                values[i:j] = [precise] * (j - i)
                break
        i = j
    # A 95 → 94 → 95 blip must not be double-counted with a subsequent drop.
    stable = values.copy()
    for i in range(len(stable) - 2, -1, -1):
        stable[i] = max(stable[i], stable[i + 1])
    start, before = series[0][0], stable[0]
    issues = Counter()
    # The shared list can include requests outside this account's cycle.
    orphan_start = bisect_right(unassigned, begin)
    left = uncertain_start = intervals = 0
    for i in range(1, len(series)):
        stop, after = series[i][0], stable[i]
        right = bisect_right(times, stop)
        orphan_end = bisect_right(unassigned, stop)
        uncertain_end = bisect_right(uncertain, stop)
        if after >= before:
            # A long idle plateau can have a recent reliable baseline. Never
            # discard a request still waiting for the next quota update, or
            # treat the bottom of a smoothed rounding blip as that baseline.
            if (values[i] == before and left == right and orphan_start == orphan_end
                    and uncertain_start == uncertain_end):
                start = stop
            continue
        intervals += 1
        if orphan_end > orphan_start:
            issues["unassigned"] += orphan_end - orphan_start
        elif uncertain_end > uncertain_start:
            issues["unknown_model"] += uncertain_end - uncertain_start
        elif left == right:
            issues["no_usage"] += 1
        elif stop - start > min(duration // 2, 6 * 3600):
            issues["gap"] += 1
        else:
            batch = active[left:right]
            subtotal = sum(e[-1] for e in batch) if all(e[-1] is not None for e in batch) else 0
            if subtotal > 0:
                cost += subtotal
                drop += before - after
                result["sampleCount"] += 1
                result["sampleTokens"] += sum(e[2] + e[4] for e in batch)
            else:
                issues["missing_price"] += 1
        left, orphan_start, uncertain_start = right, orphan_end, uncertain_end
        start, before = stop, after
    result["skipped"] = intervals - result["sampleCount"]
    if not drop:
        result["reason"] = ("缺少同时有额度下降和可归属用量的区间" if result["skipped"]
                            else "等待同一周期的下一次额度变化")
        result["estimateIssue"] = next((code for code in (
            "unassigned", "unknown_model", "missing_price", "gap", "no_usage") if issues[code]), "no_drop")
    else:
        result.update(sampleDrop=round(drop, 6), sampleCost=round(cost, 8))
        # Adding disjoint decimal drops can put an exact 3 pp a few ulps
        # below the threshold. Keep the tolerance well below one CLI tick.
        if drop < 3 and not math.isclose(drop, 3, rel_tol=0, abs_tol=1e-10):
            result["reason"] = "有效样本未满 3 个百分点"
            result["estimateIssue"] = "unassigned" if issues["unassigned"] else "insufficient_drop"
    if result.get("estimateIssue") in ("unassigned", "unknown_model"):
        result["issueCount"] = issues[result["estimateIssue"]]
    return result


def _legacy(home: Path, roots: list[Path], now: int, warnings: list[str]) -> tuple:
    root = home / ".cockpit_tools"
    if not (root / "antigravity_accounts.sqlite").is_file() and not (root / "platform-quota-history-v1.sqlite").is_file():
        root = home / ".antigravity_cockpit"
    accounts: dict[str, dict] = {}
    created: dict[str, int] = {}
    emails: dict[str, str | None] = {}
    history: dict = defaultdict(lambda: defaultdict(dict))
    first = now - 8 * DAY
    errors = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError)
    if (root / "antigravity_accounts.sqlite").is_file():
        try:
            _summaries(root, accounts, emails, created)
        except errors:
            warnings.append("Antigravity 账号摘要暂不可用。")
    try:
        _observations(root, accounts, created, first, now, history)
    except errors:
        warnings.append("Cockpit 的 Antigravity 额度历史暂不可用。")
    origins = defaultdict(dict)
    for tokei in roots:
        try:
            _recent_snapshot(tokei / "provider_quota_cache.json", accounts, emails, history, now, created, origins)
        except errors:
            warnings.append("Tokei 的 Antigravity 额度快照暂不可用。")
    try:
        bindings = _bindings(root, created, accounts)
    except errors:
        bindings = {}
        warnings.append("Antigravity 账号绑定记录不可用。")
    return accounts, created, history, origins, bindings


def collect(home: Path, now: int, since: int, *, hourly: bool = False, state: Path | None = None,
            db: sqlite3.Connection | None = None, _prepared=None, _periods=None) -> dict:
    """Standalone reports consume only the caller's database and the local usage ledgers."""
    home = Path(home).absolute()
    roots = [home / ".tokei", home / ".tokei-accounts"]
    warnings: list[str] = []
    if db is None:
        accounts, created, history, origins, bindings = _legacy(home, roots, now, warnings)
    else:
        if __package__:
            from .quota_local_agy import load
        else:
            from quota_local_agy import load
        accounts, created, history, origins, bindings = load(db, home, now)
    ranges = {None: (since, hourly), **(_periods or {})}
    reasons = {name: Counter() for name in ranges}
    oldest = min(ranges, key=lambda name: ranges[name][0])
    first = ranges[oldest][0]
    extra_reasons = [(start, reasons[name]) for name, (start, _) in ranges.items() if name != oldest]
    if _prepared is None:
        _prepared = prepare_usage(home, first, now, persistent=db is not None or state is not None)
    pricing, ledgers, issues = _prepared
    warnings.extend(issues)
    incomplete = ledgers is None or _LEDGER_UNAVAILABLE in issues or _LEDGER_INCOMPLETE in issues
    try:
        if db is not None and ledgers is not None:
            if __package__:
                from .quota_cockpit_usage import merge_agy
            else:
                from quota_cockpit_usage import merge_agy
            merge_agy(db, ledgers, min(first, now - RETENTION), now, pricing)
        usage = {} if ledgers is None else _usage(
            ledgers, bindings, first, now, warnings, reasons[oldest], state, accounts, created, db,
            other_reasons=extra_reasons)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        usage = {}
        incomplete = True
        warnings.append("Antigravity 用量记录暂不可用。")
    if __package__:
        from .quota_store import merge, annotate
    else:
        from quota_store import merge, annotate
    if db is None:
        merge(state, "antigravity", now, accounts, history, origins, warnings, created=created)
    unknown = usage.get("", [])
    orphan_times = {}
    extras = {name: [] for name in _periods or {}}
    slices = {}
    for uid, account in accounts.items():
        events = usage.get(uid, [])
        detail = slices.setdefault(account["id"], {}) if extras and events else None
        summaries = _breakdowns(events, ranges, pricing, slices=detail)
        account["models"], account["daily"] = summaries[None]
        windows = history[uid]
        # A separately observed Argon week can remain valid even if only
        # other pools refreshed in the past day. Do not price it a second
        # time in the shared Gemini week. Old expired traces do not suffice.
        newest = max((max(rows) for rows in windows.values() if rows), default=0)
        argon = windows.get("gemini-argon-weekly")
        separate = False
        if argon:
            last = max(argon)
            end = argon[last][1]
            separate = last >= newest - DAY or (end is not None and now < end <= last + 7*DAY + 120)
        account["windows"] = [annotate(_window(k, windows[k], now, events, unknown, separate,
                                                 origins[(uid, k)], orphan_times=orphan_times,
                                                 argon_history=argon), origins[(uid, k)])
                              for k in WINDOWS if windows.get(k)]
        if not windows and not uid.startswith("retained:"):
            account["basis"] = "账号已登记，暂无额度快照"
        for name, rows in extras.items():
            models, daily = summaries[name]
            rows.append(dict(id=account["id"], models=models, daily=daily, basis=account["basis"]))
    detail = slices.setdefault("antigravity", {}) if extras and unknown else None
    missing = _breakdowns(unknown, ranges, pricing, slices=detail)

    def report(name, rows):
        models, daily = missing[name]
        notices = warnings.copy()
        if models:
            notices.append("Antigravity 仅按明确的实例和账号绑定时段归属用量，其余记录单列。")
        return dict(accounts=rows, warnings=notices, unassigned=models, unassignedDaily=daily,
                    reasons=dict(reasons[name]))

    result = report(None, sorted(accounts.values(), key=lambda x: not x["active"]))
    if incomplete:
        result["_usageIncomplete"] = True
    if extras:
        result["_slices"] = {key: rows for key, rows in slices.items() if rows}
        result["_periods"] = {name: report(name, rows) for name, rows in extras.items()}
    return result
