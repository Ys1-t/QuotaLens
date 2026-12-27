"""Local-only account view for Tokei. No login state or message content is queried."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from account_identity import build_index, retain_owners, valid_counts
from quota_store import annotate, merge
from quota_clients import enrich
from quota_codex_cli import is_main_limits
from account_antigravity import (PeriodDays, collect as collect_antigravity,
                                 prepare_usage as prepare_antigravity, quota_trace)

DAY = 86400
WEEK = 7 * DAY
SHORT = 5 * 3600
_MAX_COST_GAP = 6 * 3600
DEFAULT = "__default__"
PERIODS = ("today", "7d", "30d", "month")
WINDOWS = {"weekly": ("周额度", WEEK), "short": ("5 小时", SHORT), "30d": ("30 天额度", 30 * DAY)}
PLAN_NAMES = {"prolite": "Pro 100", "pro": "Pro", "plus": "Plus", "team": "Team", "chatgptteamplan": "Team",
              "business": "Business", "free": "Free", "enterprise": "Enterprise"}


def plan_key(raw: str | None) -> str:
    if not isinstance(raw, str):
        return ""
    normalized = raw.strip().lower().removeprefix("chatgpt").removesuffix("plan").strip(" _-")
    return {"pro 100": "prolite", "pro_100": "prolite"}.get(normalized, normalized)


def public_id(account: str) -> str:
    return sha256(("codex:" + account).encode()).hexdigest()[:16]


def label(email: str, account: str) -> str:
    user, sep, domain = (email or "").partition("@")
    if sep and user and re.fullmatch(r"[a-zA-Z0-9.-]{1,100}", domain):
        return f"{user[:min(3, max(1, len(user) - 1))]}***@{domain}"
    return "Codex · " + public_id(account)[:4]


def epoch(value) -> int:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value / 1000 if value > 100_000_000_000 else value)
    return 0


@contextmanager
def database(path: Path):
    if not path.is_file():
        raise FileNotFoundError()
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.7)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def observe(state: Path, now: int, account: str | None, *, history: bool = True) -> list[tuple[int, str]]:
    """Short observation gaps are usable. A missing login explicitly breaks the chain."""
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / "account-observations.sqlite", timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS samples (at INTEGER PRIMARY KEY, owner TEXT NOT NULL)")
        db.execute("DELETE FROM samples WHERE at < ?", (now - 35 * DAY,))
        owner = public_id(account) if account else ""
        last = db.execute("SELECT at,owner FROM samples ORDER BY at DESC LIMIT 1").fetchone()
        if not last or now - last[0] >= 30 or last[1] != owner:
            db.execute("INSERT OR REPLACE INTO samples VALUES (?,?)", (now, owner))
        return db.execute("SELECT at,owner FROM samples WHERE at <= ? ORDER BY at", (now,)).fetchall() if history else []


def index_for(home: Path, now: int, state: Path | None):
    if state is None:
        return build_index(home, now)
    from account_identity import read_active
    try:
        samples = observe(state, now, read_active(home))
        return build_index(home, now, samples)
    except (OSError, sqlite3.Error):
        index = build_index(home, now)
        index.warnings.append("无法保存本机账号采样，仍可使用已有切换记录。")
        return index


def _link_fields(fields: list) -> dict:
    row = dict(fields)
    if len(row) != len(fields):
        raise ValueError("Duplicate link field")
    return row


def read_links(state: Path | None, now: int) -> tuple[list[dict], bool]:
    """Load all overrides or none. The collector never creates or repairs the rules file."""
    if state is None:
        return [], False
    path = state / "account-links.json"
    try:
        if path.is_symlink():
            return [], True
        with path.open("rb") as handle:
            raw = handle.read(65537)
        if len(raw) > 65536:
            return [], True
        links = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_link_fields)
        if not isinstance(links, list) or len(links) > 128:
            return [], True
        for link in links:
            if not isinstance(link, dict) or link.keys() != {"id", "start", "end"}:
                return [], True
            owner, start, end = link["id"], link["start"], link["end"]
            # The end is exclusive so the last covered second is end - 1.
            if (not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{16}", owner)
                    or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= now + 1 or end - start > 35 * DAY):
                return [], True
            link["requests"] = 0
        ordered = sorted(links, key=lambda row: row["start"])
        if any(a["end"] > b["start"] for a, b in zip(ordered, ordered[1:])):
            return [], True
        return links, False
    except FileNotFoundError:
        return [], False
    except (OSError, ValueError, RecursionError):
        return [], True


class ManualAttribution:
    """Walk already deduplicated, time-ordered Codex events. Never persist derived owners."""

    def __init__(self, links: list[dict], accounts: dict, since: int, *, other_links=()):
        self.rules = sorted(links, key=lambda row: row["start"])
        self.starts = [rule["start"] for rule in self.rules]
        self.owners = {}
        for aid, row in accounts.items():
            key = row["id"]
            self.owners[key] = None if key in self.owners else (aid, row["_created"])
        self.created = sorted(row["_created"] for row in accounts.values())
        self.since = since
        self.first = since
        self.other_rules = defaultdict(list)
        for start, rows in other_links:
            self.first = min(self.first, start)
            for rule in rows:
                self.other_rules[rule["start"]].append((start, rule))
        self.eligible = deque(maxlen=100)
        self.usage = deque(maxlen=self.eligible.maxlen)
        self.candidate = None
        self.group = None

    def match(self, at: int) -> str | None:
        self.candidate = None
        pos = bisect_right(self.starts, at) - 1
        if pos >= 0 and at < self.rules[pos]["end"]:
            rule = self.rules[pos]
            target = self.owners.get(rule["id"])
            if target and target[1] <= at:
                if at >= self.since:
                    rule["requests"] += 1
                for start, item in self.other_rules.get(rule["start"], ()):
                    if at >= start:
                        item["requests"] += 1
                return target[0]
            # A deleted account or a later import cannot claim an earlier event.
            return None

        available = bisect_right(self.created, at)
        if at < self.first or not available:
            return None
        # Split across saved ranges (even empty ones), midnight and new account creation.
        group = (pos, datetime.fromtimestamp(at).date(), available)
        previous = self.eligible[-1] if self.eligible else None
        # A protected request interleaved at this exact second cannot split
        # two eligible requests into overlapping proposals.
        if previous and previous["end"] == at + 1:
            previous["requests"] += 1
        elif not previous or group != self.group or at - (previous["end"] - 1) >= 1800:
            self.group = group
            self.eligible.append(dict(start=at, end=at + 1, requests=1))
            self.usage.append(dict(tokens=0, cost=0.0, unknown=0, models=Counter()))
        else:
            previous["end"] = at + 1
            previous["requests"] += 1
        self.candidate = self.usage[-1]
        return None

    @staticmethod
    def record(slot, event):
        # Cached input is included in inp. Never charge or count it twice.
        tokens = event.inp + event.out
        slot["tokens"] += tokens
        slot["models"][event.model] += tokens
        if event.cost is None:
            slot["unknown"] += 1
        else:
            slot["cost"] += event.cost

    def summaries(self, cutoff):
        # The same capped window and midnight split as eligible. Only aggregates
        # cross the desktop bridge. Partial prices never become a total.
        return {str(item["start"]): dict(
                    end=item["end"], requests=item["requests"], tokens=info["tokens"],
                    cost=None if info["unknown"] else info["cost"], unknown=info["unknown"],
                    models=[dict(model=name, tokens=count) for name, count in info["models"].most_common(5)],
                    otherModels=max(0, len(info["models"]) - 5))
                for item, info in zip(self.eligible, self.usage, strict=True) if item["start"] >= cutoff}


@dataclass(slots=True)
class Event:
    at: int
    instance: str
    session: str
    model: str
    inp: int
    cached: int
    out: int
    tier: str | None = None
    cost: float | None = None
    manual: bool = False
    routed: bool = False
    recovered_key: bytes | None = None


@dataclass(slots=True)
class _ModelEvent(Event):
    """Extra evidence only for the on-demand local version report."""
    requested: str | None = None
    direct: bool = False
    public_owner: dict | None = None
    # Volatile lookup only, never part of the accounting key or public payload.
    legacy: tuple | None = None


def cockpit_events(folder: Path, start: int, now: int):
    with database(folder / "codex_session_usage.sqlite") as db:
        for row in db.execute("""SELECT timestamp,instance_id,session_id,model,
            input_tokens,cached_input_tokens,output_tokens FROM session_usage_events
            WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp""", (start, now)):
            yield Event(*row)


def _indexed_days(entry, days, *, probe=False):
    """Only opt into seeking on a complete date index. The core verifies the file identity."""
    index = entry.get("quota_index")
    if not days or not isinstance(index, dict):
        return None
    known = index.get("days")
    bounds = index.get("bounds")
    if (not isinstance(known, list) or not known or not isinstance(bounds, dict)
            or index.get("count") != entry.get("event_count")
            or not all(isinstance(day, str) and day in bounds for day in known)
            or (not probe and days.isdisjoint(known))):
        return None
    return days


def _accounting_dates(start, now):
    # The index uses local dates. Cover both adjacent UTC days including DST.
    first = datetime.fromtimestamp(start, timezone.utc).date()
    last = datetime.fromtimestamp(now, timezone.utc).date()
    return {(first + timedelta(days=i)).isoformat() for i in range(-1, (last-first).days + 2)}


def _newer_candidate(core, cache, start, after, now):
    """An older cache cannot beat a complete series, even on a timestamp tie.

    Probe the recent tail before decoding another month of events. The core
    checks each index against the current file and falls back to a full read
    if it changed. Out-of-order rows, replay offsets and adjacent days matter.
    A positive or inconclusive probe always runs the normal selection logic.
    """
    days = _accounting_dates(after, now)
    try:
        for path, entry in cache.items():
            if not isinstance(entry, dict) or not entry.get("canonical") or not entry.get("event_count"):
                continue
            last = core._iso_to_epoch(entry.get("last_event_ts"))
            if last and last < start:
                continue
            if last and after < last <= now:
                return True
            for row in core._codex_quota_rows(path, entry, _indexed_days(entry, days, probe=True)):
                if len(row) < 12:
                    return True
                stamp = core._iso_to_epoch(row[0])
                if stamp and after < stamp <= now:
                    return True
    except (OSError, TypeError, ValueError, IndexError, KeyError, AttributeError):
        return True
    return False


def tokei_events(core, start: int, now: int, warnings: list[str], *, hints_only=False, model_versions=False):
    """Reuse Tokei's canonical segments, fork replay offsets and per-request speed tiers."""
    originals = core._SCAN_CACHE_FILE
    caches = [Path(originals), Path(core.HOME) / ".tokei" / "cache" / "scan_cache.json"]
    buckets = []
    unreadable = False
    hints = []
    days = _accounting_dates(start, now) if not hints_only and 0 <= now - start <= 35 * DAY else None

    @lru_cache(maxsize=256)
    def reuse_label(text):
        # Avoid one copy per JSON row. Do not intern session or response IDs.
        return text

    try:
        for file in dict.fromkeys(caches):
            if not file.parent.is_dir():
                continue
            core._SCAN_CACHE_FILE = str(file)
            # Different installations may use different price tables. Only read
            # verified raw events and reprice them with this installation's rates.
            root = Path(core._scan_shard_dir())
            manifest = root / core._SCAN_SHARD_MANIFEST
            if root.is_symlink() or manifest.is_symlink():
                continue
            header = core._load_json(str(manifest), {})
            shards = header.get("shards", {}).get("codex")
            if header.get("format") != 1 or header.get("meta", {}).get("v") != core._SCAN_CACHE_VERSION or not shards:
                continue
            try:
                cache = core._read_scan_shards(str(root), "codex", shards, verify=True)
            except (OSError, TypeError, ValueError, IndexError, KeyError, AttributeError):
                # An unavailable cache must not discard a healthy secondary
                # cache, or turn the entire report into an apparent zero.
                unreadable = True
                continue
            if not cache:
                continue
            only_hints = hints_only
            if days and buckets:
                best, completeness, _ = max(buckets, key=lambda b: (b[0], b[1]))
                if not completeness and best - start > 2 * DAY:
                    only_hints = not _newer_candidate(core, cache, start, best, now)
            seen = set()
            legacy_sources = {} if model_versions else None
            events = []
            missing = 0
            for path, entry in cache.items():
                if not isinstance(entry, dict) or not entry.get("canonical"):
                    continue
                session = str(entry.get("session_id") or "")
                at = core._iso_to_epoch(entry.get("limits_ts"))
                limits = entry.get("limits") or {}
                if at and start <= at <= now and isinstance(limits, dict) and limits.get("limit_id") == "codex":
                    hints.append((int(at), session, limits))
                if only_hints:
                    continue
                if not entry.get("event_count") or (core._iso_to_epoch(entry.get("last_event_ts")) or now) < start:
                    continue
                try:
                    for row in core._codex_quota_rows(path, entry, _indexed_days(entry, days)):
                        if len(row) < 12:
                            missing += 1
                            continue
                        stamp = core._iso_to_epoch(row[0])
                        if not stamp or not start <= stamp <= now:
                            continue
                        if len(row) > 12 and row[12]:
                            if row[12] in seen:
                                # A replay can have a different owning path, time or
                                # context. Never upgrade just one copy of that digest.
                                if legacy_sources is not None and row[12] in legacy_sources:
                                    legacy_sources.pop(row[12]).legacy = None
                                continue
                            seen.add(row[12])
                        model = row[11] or "unknown"
                        tier = row[15] if len(row) > 15 else None
                        # After route backfill [11] is the served model. [16] still
                        # marks a group request, never evidence for a subscription.
                        routed = len(row) > 16 and isinstance(row[16], str) and row[16].startswith("group/")
                        if isinstance(model, str) and len(model) <= 256:
                            model = reuse_label(model)
                        if isinstance(tier, str) and len(tier) <= 64:
                            tier = reuse_label(tier)
                        if model_versions:
                            # Older rows have only [11]. A response digest at [12] does
                            # not prove that the underlying record included a model.
                            raw = row[17] if len(row) > 17 else (None if routed else model)
                            legacy = None
                            if (12 < len(row) <= 17 and not routed and isinstance(row[0], str)
                                    and len(row[0]) <= 40 and isinstance(row[12], str)
                                    and re.fullmatch("[0-9a-f]{64}", row[12])):
                                legacy = (path, row[12], row[0], tuple(row[2:6]), row[9])
                            events.append(_ModelEvent(int(stamp), DEFAULT, session, model,
                                row[6], row[7], row[8], tier, routed=routed,
                                requested=reuse_label(raw) if isinstance(raw, str) and len(raw) <= 120 else None,
                                direct=len(row) > 18 and row[18] is True, legacy=legacy))
                            if legacy:
                                legacy_sources[row[12]] = events[-1]
                        else:
                            events.append(Event(int(stamp), DEFAULT, session, model,
                                                row[6], row[7], row[8], tier, routed=routed))
                except (OSError, TypeError, ValueError, IndexError):
                    missing += 1
            if missing and not events:
                unreadable = True
            if events:
                latest = max(e.at for e in events)
                buckets.append((latest, -missing, events))
                if missing == 0 and file == Path(originals) and latest >= now - 120:
                    break
    finally:
        core._SCAN_CACHE_FILE = originals
    latest, completeness, events = max(buckets, default=(0, 0, []), key=lambda b: (b[0], b[1]))
    damaged = unreadable or completeness < 0
    if damaged:
        warnings.append("部分用量记录暂不可用，本次仅汇总可核对的请求。")
    return events, hints, damaged


def events_and_limits(core, folder: Path, start: int, now: int, warnings: list[str]):
    try:
        native, hints, damaged = tokei_events(core, start, now, warnings)
    except (OSError, TypeError, ValueError, AttributeError, KeyError):
        warnings.append("读取 Tokei 事件缓存失败，改用本机 Cockpit 会话统计。")
        native, hints, damaged = [], [], True
    try:
        cockpit = list(cockpit_events(folder, start, now))
    except (OSError, sqlite3.Error):
        cockpit = []
        if not native:
            warnings.append("暂无本机请求记录。请等待 Tokei 首次扫描完成。")
    default = [e for e in cockpit if e.instance == DEFAULT]
    others = [e for e in cockpit if e.instance != DEFAULT]
    # Both collectors see the same rollouts. Select one source for the default
    # instance, never union two partially overlapping copies of the same requests.
    prefer_native = bool(native) and (not default or (
        not damaged and max(e.at for e in native) >= default[-1].at - 120
        and min(e.at for e in native) <= default[0].at + 300))
    selected = (native if prefer_native else default) + others
    source = "Tokei" if prefer_native else "Cockpit"
    if prefer_native and others:
        source += " + Cockpit"
    if not prefer_native and default:
        warnings.append("默认实例使用 Cockpit 统计，缺少速度档位的请求按 Tokei 标准价估算。")
    return sorted(selected, key=lambda event: event.at), hints, source


def account_rows(folder: Path, warnings: list[str]):
    rows = {}
    try:
        with database(folder / "codex_accounts.sqlite") as db:
            for aid, email, plan, created in db.execute("""SELECT account_id,email,plan_type,created_at
                FROM summaries WHERE upper(coalesce(plan_type,'')) NOT IN ('API_KEY','APIKEY')
                ORDER BY source,position"""):
                if not aid:
                    continue
                rows.setdefault(aid, {"id": public_id(aid), "platform": "codex", "label": label(email, aid),
                                      "plan": PLAN_NAMES.get(plan_key(plan), plan or "套餐未知"),
                                      "_plan": plan_key(plan), "_created": epoch(created)})
    except (OSError, sqlite3.Error):
        warnings.append("没有可读的 Cockpit Codex 账号索引。请在 Cockpit 中同步账号和配额。")
    return rows


def read_history(folder: Path, accounts: dict, now: int, warnings: list[str]):
    history = defaultdict(lambda: defaultdict(list))
    try:
        with database(folder / "codex-quota-history-v1.sqlite") as db:
            # Re-importing an account can change its identity. Never merge those series.
            seen = {}
            for aid, identity, raw, short, weekly in db.execute("""SELECT account_id,identity,
                    observed_at,short_remaining,weekly_remaining FROM quota_samples ORDER BY observed_at DESC"""):
                at = epoch(raw)
                if aid not in accounts or at > now or at < accounts[aid]["_created"] - 60:
                    continue
                if identity != seen.setdefault(aid, identity):
                    continue
                for key, val in (("weekly", weekly), ("short", short)):
                    if type(val) in (int, float) and 0 <= val <= 100:
                        series = history[aid][key]
                        # Descending millisecond order: keep the latest reading within a second.
                        if not series or (at >= now - 32 * DAY and at != series[-1][0]):
                            series.append((at, val, None))
    except (OSError, sqlite3.Error):
        warnings.append("Codex 账号额度历史暂不可用，仅展示有归属的本地读数。")
    return history


def add_hints(hints, index, accounts, history, origins=None):
    for at, session, limits in hints:
        if not is_main_limits(limits):
            continue
        aid, _ = index.resolve(DEFAULT, at, session)
        if (aid not in accounts or at < accounts[aid]["_created"]
                or plan_key(limits.get("plan_type")) != accounts[aid]["_plan"]):
            continue
        for slot in ("primary", "secondary"):
            window = limits.get(slot)
            if not isinstance(window, dict):
                continue
            minutes = window.get("window_minutes")
            if type(minutes) not in (int, float):
                continue
            key = {300: "short", 10080: "weekly", 43200: "30d"}.get(minutes)
            used, reset = window.get("used_percent"), epoch(window.get("resets_at"))
            if not key or type(used) not in (int, float) or not 0 <= used <= 100:
                continue
            if at < reset <= at + WINDOWS[key][1] + 120:
                history[aid][key].append((at, 100 - used, reset))
                if origins is not None:
                    origins[(aid, key)][at] = "codex-log"


def _exclude_rounding_conflicts(points, sources):
    """A legacy 1% dip that immediately reverses under the same verified reset.

    Keep every raw point on the trace. Exclude the disputed interval from both
    cost and drop, so a transient change cannot erase or inflate an entire week.
    """
    if not sources or len(points) < 3:
        return points, []
    trusted, excluded = [points[0]], []
    deadline = points[0][2]
    i = 1
    while i < len(points):
        at, value, end = points[i]
        if sources.get(at) == "imported" and trusted[-1][1] == value+1 and type(deadline) is int:
            # Several copies of the same dip are one observation conflict.
            # Measure the timeout from the first, and check *every* deadline.
            j = i + 1
            while j < len(points) and points[j][1] == value and sources.get(points[j][0]) == "imported":
                j += 1
            if j < len(points):
                right, rebound, confirmed = points[j]
                if (sources.get(right) in {"codex-log", "codex-cli"}
                        and right-at <= 120 and rebound == value+1
                        and type(confirmed) is int and deadline > right and abs(deadline-confirmed) <= 120
                        and all(d is None or (type(d) is int and abs(d-confirmed) <= 120)
                                for _, _, d in points[i:j])):
                    excluded.append(at)
                    i = j
                    continue
        trusted.append(points[i])
        deadline = end or deadline
        i += 1
    return trusted, excluded


def _exclude_brief_rises(points, duration, now, sources=None):
    """Exclude short reversals from pricing, without changing the raw trace.

    Late imports sometimes repeat the return before the next native snapshot.
    They cannot prove a reset or a return. Require matching native anchors when
    looking past such a row. A dispute invalidates the entire crossing decline.
    """
    kept, disputed = [points[0]], []
    gap = min(duration // 2, _MAX_COST_GAP)
    source = (sources or {}).get
    native = {"codex-log", "codex-cli"}

    def undated_import(point):
        return point[2] is None and source(point[0]) == "imported"

    i = 1
    while i < len(points):
        first, high, _ = points[i]
        baseline = kept[-1][1]
        if not 0 < high - baseline <= 2:
            kept.append(points[i])
            i += 1
            continue
        # An imported duplicate at the end of a plateau must not hide the
        # native baseline. Never look back across a different percentage.
        anchor = len(kept) - 1
        while anchor and undated_import(kept[anchor]) and kept[anchor-1][1] == baseline:
            anchor -= 1
        left, _, reset = kept[anchor]
        if type(reset) is not int or not now < reset <= left + duration or first - left > gap:
            kept.append(points[i])
            i += 1
            continue

        mixed = anchor != len(kept) - 1
        confirmed = False
        lowest = baseline
        j = i
        while j < len(points):
            at, value, deadline = points[j]
            if at - first > 120 or at - left > gap or value - baseline > 2:
                break
            if undated_import(points[j]):
                # An import cannot extend the clock. A lower reading needs
                # corroboration too, never extrapolate over a large jump.
                if baseline - value > 2:
                    break
                mixed = True
                lowest = min(lowest, value)
            elif type(deadline) is not int or deadline != reset:
                break
            elif value <= baseline:
                confirmed = value <= lowest and (not mixed or source(at) in native)
                break
            j += 1
        pending = j == len(points) and now - first < 120 and now - left <= gap
        if (confirmed or pending) and (not mixed or source(left) in native):
            disputed.append(first)
            if pending:
                break  # Keep the actual latest balance, price only up to the baseline.
            kept.append(points[j])
            i = j + 1
            continue
        # Keep the disqualifying reading, too. Otherwise e.g. 42 → 43 → 45
        # could be reclassified on the next pass as a separate 43 → 45 rise.
        kept.extend(points[i:j+1])
        i = j + 1
    return kept, disputed


def window_stats(key, samples, events: list[Event], now: int, unowned: list[int] | None = None,
                 sources=None):
    """Pair only adjacent readings in one quota pool; don't divide a whole month by one week's %."""
    title, duration = WINDOWS[key]
    # Prefer explicit reset metadata for otherwise identical timestamps.
    by_second = {}
    for t, value, end in samples:
        if (type(t) is not int or not 0 < t <= now
                or type(value) not in (int, float) or not 0 <= value <= 100):
            continue
        if t not in by_second or end is not None or by_second[t][2] is None:
            by_second[t] = (t, value, end)
    points = [by_second[t] for t in sorted(by_second)]
    stamp, remaining, latest_end = points[-1] if points else (None, None, None)
    trace, breaks = quota_trace(points, now, duration)
    result = dict(key=key, label=title, remaining=remaining, observedAt=stamp, resetAt=None,
                  sampleCost=None, sampleDrop=None, sampleTokens=0, reason="", history=[],
                  trace=trace, traceBreaks=breaks,
                  sampleCount=0, manualCount=0, skipped=0)
    if not points:
        return dict(result, reason="尚无这个窗口的额度读数")
    if latest_end is not None and (type(latest_end) is not int or not stamp < latest_end <= stamp + duration + 120):
        # Keep a stale observation visible in history, never in the live balance.
        if type(latest_end) is int and 0 < latest_end < 32503680000:
            result["resetAt"] = latest_end
        reason = ("上次读数已过期，请刷新账号额度" if result["resetAt"] and latest_end <= stamp
                  else "额度重置时间超出当前周期，暂不估算。")
        return dict(result, expired=True, history=[[stamp, remaining]], reason=reason)
    result["resetAt"] = latest_end
    if latest_end is None:
        # A prior deadline can stop an unconfirmed balance from living past
        # the reset. It is not a new reset reported by the latest source.
        for at, _, end in reversed(points):
            if end is not None:
                if type(end) is int and stamp < end <= at + duration + 120:
                    result["validUntil"] = end
                break
    points, disputed = _exclude_rounding_conflicts(points, sources)
    points, rises = _exclude_brief_rises(points, duration, now, sources)
    series = []
    reset = None
    # Walk backwards from the last observation. Stop at a replenishment or reset transition.
    for at, value, end in reversed(points):
        if at <= stamp - duration or (reset and at < reset - duration):
            break
        if series and value < series[-1][1]:
            break
        if end is not None:
            if (type(end) is not int or not stamp < end <= at + duration + 120
                    or (reset and abs(reset - end) > 120)):
                break
            reset = reset or end
        series.append((at, value))
    series.reverse()
    stride = max(1, math.ceil(len(series) / 240))
    result["history"] = [list(p) for p in series[:-1:stride]] + [list(series[-1])]
    if (latest_end or result.get("validUntil") or stamp + duration) <= now:
        return dict(result, expired=True, reason="上次读数已过期，请刷新账号额度")
    if rises and (count := len(rises) - bisect_right(rises, series[0][0])):
        result["excludedFluctuations"] = count
        disputed.extend(rises)
    if len(series) < 2:
        return dict(result, reason="等待同一周期的下一次额度变化")
    times = [e.at for e in events]
    unknown = sorted([*(unowned or []), *disputed]) if disputed else unowned or []
    total, drop, tokens = 0.0, 0.0, 0
    # Equal readings are a baseline, not a second spend. Keep the first
    # timestamp in a plateau to capture the usage that produced the next tick.
    start, before = series[0]
    # A rapid A -> B -> A reversal can end on the lower reading. Keep both
    # observations visible but never use that apparent drop to price the pool.
    preceding = points[len(points) - len(series) - 1] if len(points) > len(series) else None
    # A verified refill can legitimately be followed by spending down to the
    # previous cycle's last value. A jump alone is not evidence of that reset.
    if (preceding and type(preceding[2]) is int and preceding[0] < preceding[2] <= start
            and reset and reset - preceding[2] > 120):
        preceding = None
    for at, after in series[1:]:
        if before == after:
            continue
        first = bisect_right(times, start)
        last = bisect_right(times, at)
        batch = events[first:last]
        incomplete = bisect_right(unknown, at) != bisect_right(unknown, start)
        unstable = (preceding and before - after >= 25 and at - preceding[0] <= 600
                    and abs(preceding[1] - after) <= 2)
        if (unstable or at - start > min(duration // 2, _MAX_COST_GAP) or not batch or incomplete
                or any(e.cost is None for e in batch)):
            result["skipped"] += 1
        else:
            subtotal = sum(e.cost for e in batch)
            if subtotal > 0:
                total += subtotal
                drop += before - after
                tokens += sum(e.inp + e.out for e in batch)
                result["sampleCount"] += 1
                result["manualCount"] += int(any(e.manual for e in batch))
            else:
                result["skipped"] += 1
        start, before = at, after
    if not drop:
        return dict(result, reason=("缺少同时有额度下降和可归属用量的区间" if result["skipped"]
                                    else "等待同一周期的下一次额度变化"))
    result.update(sampleCost=round(total, 8), sampleDrop=round(drop, 4), sampleTokens=tokens)
    if drop < 3:
        result["reason"] = "有效样本未满 3 个百分点"
    return result


def _charge_rates(tier, resolved):
    """Validate rate metadata once per immutable price lookup in this report."""
    try:
        price, high, fallback, _ = resolved
        if (tier not in ("standard", "fast", "ultrafast", "unknown")
                or type(high) is not bool or type(fallback) is not bool):
            return None
        rates = price["in"], price["cache_read"], price["out"]
        if not all(type(r) in (int, float) and math.isfinite(r) and r >= 0 for r in rates):
            return None
        pin, pcr, pout = rates
        if not pin or not pout:
            return None
        return tier, high, fallback, pin, pcr, pout
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
        return None


def _verified_rate(core, e: Event, resolved=None, prepared=None):
    """Accept a breakdown only when the same request's existing estimate reconciles."""
    if e.cost is None or e.model.startswith("group/"):
        return None
    try:
        if prepared is None:
            tier = core._codex_service_tier(e.tier)
            prepared = _charge_rates(tier, resolved or core._codex_rate(e.model, tier, e.inp))
            if prepared is None:
                return None
        _, _, _, pin, pcr, pout = prepared
        subtotal = ((e.inp - e.cached) * pin + e.cached * pcr + e.out * pout) / 1e6
        if math.isclose(subtotal, e.cost, rel_tol=1e-10, abs_tol=1e-12):
            return prepared
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
        # Older collectors may only expose total costs.
        pass
    return None


def _charges(groups, cost):
    if not groups or cost is None:
        return None
    tiers = []
    savings = 0.0
    for (tier, high, fallback, pin, pcr, pout), counts in sorted(groups.items()):
        tiers.append(dict(tier=tier, long=high, fallback=fallback, requests=counts["requests"],
                          inputRate=pin, cacheRate=pcr, outputRate=pout,
                          fresh=counts["fresh"] * pin / 1e6, cached=counts["cached"] * pcr / 1e6,
                          output=counts["output"] * pout / 1e6))
        savings += counts["cached"] * (pin - pcr) / 1e6
    totals = {name: math.fsum(t[name] for t in tiers) for name in ("fresh", "cached", "output")}
    if not math.isfinite(savings) or not math.isclose(sum(totals.values()), cost, rel_tol=1e-10, abs_tol=1e-12):
        return None
    return dict(**totals, savings=savings, tiers=tiers)


def model_add(bucket: dict, e: Event, core=None, resolved=None, *, prepared=None):
    _add_priced_model(bucket, e, _verified_rate(core, e, resolved, prepared))


def _add_priced_model(bucket, e, key):
    if e.model not in bucket:
        bucket[e.model] = dict(model=e.model, requests=0, input=0, cached=0, output=0, cost=0.0, _groups={})
    row = bucket[e.model]
    row["requests"] += 1
    row["input"] += e.inp
    row["cached"] += e.cached
    row["output"] += e.out
    row["cost"] = row["cost"] + e.cost if row["cost"] is not None and e.cost is not None else None
    groups = row["_groups"]
    if groups is not None:
        if key is None:
            # A partial split would appear to explain the entire model cost.
            row["_groups"] = None
        else:
            if key not in groups:
                groups[key] = dict(requests=0, fresh=0, cached=0, output=0)
            counts = groups[key]
            counts["requests"] += 1
            counts["fresh"] += e.inp - e.cached
            counts["cached"] += e.cached
            counts["output"] += e.out


def ordered_models(bucket):
    for row in bucket.values():
        if "_groups" in row:
            row["charges"] = _charges(row.pop("_groups"), row["cost"])
    return sorted(bucket.values(), key=lambda m: -(m["input"] + m["output"]))


def _codex_scan_start(db, now, since):
    start = min(since, now - WEEK)
    month = now - 30 * DAY
    if start <= month:
        return start
    # Restrict each lookup to the account + pool prefix of the readings primary key.
    if db.execute("""
            SELECT 1 FROM local_accounts a WHERE platform='codex' AND EXISTS (
                SELECT 1 FROM local_readings r WHERE r.id=a.id AND pool='30d' AND observed BETWEEN ? AND ?
                GROUP BY r.id HAVING min(remaining)<max(remaining)) LIMIT 1""", (month, now)).fetchone():
        return month
    # The first 30-day drop may be in a log hint that this very scan will
    # capture. Include its preceding baseline so the first estimate also sees
    # the calls just before the scan boundary. Longer gaps cannot be priced.
    edge = db.execute("""SELECT min((SELECT min(observed) FROM local_readings r
            WHERE r.id=a.id AND pool='30d' AND observed>=? AND observed<?
              AND (deadline IS NULL OR deadline>?)))
        FROM local_accounts a WHERE platform='codex'""",
                      (max(month, start - _MAX_COST_GAP), start, now)).fetchone()[0]
    return edge if edge is not None else start


def _prepare_codex(core, start, now):
    warnings = []
    try:
        events, hints, _ = tokei_events(core, start, now, warnings)
        events.sort(key=lambda e: e.at)
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, KeyError, IndexError, OverflowError):
        events, hints = [], []
        warnings.append("用量记录暂不可用，已保留账号和额度历史。")
    return start, events, hints, warnings


def collect_codex(core, home: Path, now: int, since: int, index, *, hourly: bool = False,
                  links: list[dict] | None = None, state: Path | None = None, db=None, _prepared=None,
                  _token_observer=None, _periods=None, _request_observer=None) -> dict:
    warnings = list(index.warnings)
    ranges = {None: (since, hourly), **(_periods or {})}
    first = min(cut for cut, _ in ranges.values())
    observing = _token_observer is not None or _request_observer is not None
    floor = now - WEEK
    start = min(first, floor)
    if db is not None:
        from quota_local import load_codex
        # A concurrent refresh could have recorded the first 30-day drop during the scan.
        if observing:
            start = since
        elif _periods:
            floor = _codex_scan_start(db, now, now)
            start = min(first, now - 30 * DAY)
        else:
            start = _codex_scan_start(db, now, since)
            floor = start
        if _prepared is None or _prepared[0] != start:
            _prepared = _prepare_codex(core, start, now)
        _, events, hints, issues = _prepared
        warnings.extend(issues)
        source = "QuotaLens"
        if hasattr(index, "protect_links"):
            index.protect_links(links or [])
        # The tools graph has a native-only denominator. Never mix backup
        # rows into that owner breakdown without adding them to its total.
        if not observing:
            from quota_cockpit_usage import merge_codex
            events, recovered = merge_codex(db, events, start, now)
            if recovered:
                source = "QuotaLens + Cockpit"
                warnings.append("含 Cockpit 补录的 Codex 请求，缺少速度档位时按标准价估算。")
        accounts, hist, origins, owners = load_codex(db, index, now, events, hints, warnings,
                                                    with_quota=not observing)
    else:
        folder = home / ".cockpit_tools"
        if not folder.is_dir():
            folder = home / ".antigravity_cockpit"
        accounts = account_rows(folder, warnings)
        hist = read_history(folder, accounts, now, warnings)
        events, hints, source = events_and_limits(core, folder, start, now, warnings)
        origins = defaultdict(dict)
        add_hints(hints, index, accounts, hist, origins)
        owners = retain_owners(index, events, accounts, state, now, warnings)
    eligible = accounts
    if db is not None:
        pending = {key[9:] for key, in db.execute(
            "SELECT key FROM local_settings WHERE key GLOB 'reserved:*' AND value=1")}
        eligible = {aid: a for aid, a in accounts.items() if a["id"] not in pending}
    period_links = {name: [dict(link, requests=0) for link in links or []] for name in _periods or {}}
    manual = ManualAttribution(links or [], eligible, since,
                               other_links=((ranges[p][0], rows) for p, rows in period_links.items()))

    @lru_cache(maxsize=512)
    def model_info(model):
        reserve = core._codex_is_reserve_model(model)
        normalized = core._normalize(model)
        known = bool(core._exact_pricing_id(normalized) or core._exact_pricing_id(core._override_alias(model)))
        return reserve, known

    # The bundled collector uses one threshold per (model, service tier). Resolve
    # both sides through its price book, including flat rates and Fast fallbacks.
    # Scope the cache to this snapshot so a price change is visible on refresh.
    can_resolve = all(callable(getattr(core, name, None)) for name in
                      ("_codex_rate", "_codex_service_tier", "_codex_token_cost"))

    @lru_cache(maxsize=512)
    def rate(model, tier, representative_input):
        resolved = core._codex_rate(model, tier, representative_input)
        return resolved, _charge_rates(tier, resolved)

    @lru_cache(maxsize=32)
    def service_tier(value):
        return core._codex_service_tier(value)

    models = {p: defaultdict(dict) for p in ranges}
    daily = defaultdict(lambda: PeriodDays(ranges, {} if _periods else None))
    bases = {p: defaultdict(Counter) for p in ranges}
    split = defaultdict(list)
    unknown_times = []
    reasons = {p: Counter() for p in ranges}
    for event, (aid, why) in zip(events, owners, strict=True):
        if not valid_counts(event) or not isinstance(event.model, str):
            unknown_times.append(event.at)
            for p, (cut, _) in ranges.items():
                if event.at >= min(cut, floor):
                    reasons[p]["无效用量"] += 1
            continue
        routed = event.routed or event.model.startswith("group/")
        event.manual = False
        slot = None
        # Only fill a genuinely missing owner. A known owner missing from the
        # current account list, a switch boundary and conflicting evidence all stay protected.
        if (event.instance == DEFAULT and aid is None and why == "缺少该时段的账号证据"
                and not getattr(index, "conflict", False)
                and not routed):
            aid = manual.match(event.at)
            slot = manual.candidate
            if aid is not None:
                why = "按时段手动归属"
                event.manual = True
        elif event.instance == DEFAULT:
            manual.group = None
        if aid not in eligible or event.at < eligible[aid]["_created"] or routed:
            aid = None
            why = "非订阅路由" if routed else (why or "身份信息不足")
        # The tools view reuses the exact owner decision, including manual
        # ranges and group exclusions. No need to price or calibrate windows.
        if observing:
            if event.at >= since:
                if _request_observer is not None:
                    _request_observer(event, eligible.get(aid), why)
                else:
                    _token_observer(event.at, event.model, event.inp + event.out, eligible.get(aid))
            continue
        reserve, known = model_info(event.model)
        event.cost = None
        resolved = prepared = None
        if known or reserve:
            if can_resolve:
                tier = service_tier(event.tier if isinstance(event.tier, str) else None)
                resolved, prepared = rate(event.model, tier, 0)
                threshold = resolved[3]
                if event.inp > threshold:
                    resolved, prepared = rate(event.model, tier, threshold + 1)
                cost = core._codex_token_cost(resolved[0], event.inp, event.cached, event.out)
            else:
                cost = core._codex_estimated_cost(event.model, event.inp, event.cached, event.out, event.tier)
            event.cost = core._quota_cost_value(cost)
        if not reserve:
            if aid:
                split[aid].append(event)
            elif event.instance == DEFAULT:
                unknown_times.append(event.at)
        if event.at < first:
            continue
        if slot is not None:
            manual.record(slot, event)
        # Price and verify once. Keep each model's original addition order
        # and rate eligibility, even when an earlier request had no price.
        verified = _verified_rate(core, event, resolved, prepared)
        daily[aid].add(event.at, event.model, event.inp, event.cached, event.out, event.cost)
        for p, (cut, _) in ranges.items():
            if event.at < cut:
                continue
            _add_priced_model(models[p][aid], event, verified)
            if aid:
                bases[p][aid][why] += 1
            else:
                reasons[p][why] += 1
    if observing:
        return {"warnings": warnings}
    if db is None:
        merge(state, "codex", now, accounts, hist, origins, warnings)

    def summary(p, aid):
        return dict(id=accounts[aid]["id"], models=ordered_models(models[p][aid]),
                    daily=daily[aid].rows(*ranges[p]),
                    basis=" · ".join(bases[p][aid]) or "所选时间内没有可归属的请求")

    for aid, row in accounts.items():
        row["active"] = aid in eligible and aid == index.active_id
        row.update(summary(None, aid))
        # A reservation has no known plan or quota period. Do not create a
        # placeholder weekly pool just because a Codex address was registered.
        row["windows"] = []
        if aid in eligible:
            for key in WINDOWS:
                if hist[aid].get(key) or (key == "weekly" and not hist[aid].get("30d")):
                    origin = origins[(aid, key)]
                    stats = window_stats(key, hist[aid][key], split[aid], now, unknown_times, origin)
                    row["windows"].append(annotate(stats, origin))
        row["createdAt"] = row.pop("_created")
        row.pop("_plan")
    def report(p, rows):
        cutoff = ranges[p][0]
        # Eligible runs split at local midnight. Filtering the newest 100
        # runs gives exactly the same candidates for each later cutoff.
        slots = [item for item in reversed(manual.eligible) if item["start"] >= cutoff]
        latest = events[-1].at if events and events[-1].at >= min(cutoff, floor) else None
        return dict(accounts=rows, warnings=warnings, unassigned=ordered_models(models[p][None]),
                    unassignedDaily=daily[None].rows(*ranges[p]), reasons=dict(reasons[p]),
                    source=source, latest=latest, eligible=slots, slotUsage=manual.summaries(cutoff))

    result = report(None, list(accounts.values()))
    if db is not None and issues:
        result["_usageIncomplete"] = True
    if _periods:
        result["_slices"] = {accounts[aid]["id"] if aid else "codex": days.slices
                             for aid, days in daily.items() if days.slices}
        result["_periods"] = {p: dict(report(p, [summary(p, aid) for aid in accounts]), links=period_links[p])
                              for p in _periods}
    return result


def period_start(period: str, now: int) -> int:
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        return int(today.replace(day=1).timestamp())
    return int((today - timedelta(days={"today": 0, "7d": 6, "30d": 29}[period])).timestamp())


def collect(core, home: Path, now: int, period: str, state: Path | None = None, *, db=None,
            all_periods: bool = False) -> dict:
    if db is None and state and (state / "standalone-v1.sqlite").is_file():
        # Direct programmatic callers also respect a completed cutover.
        from quota_local import ledger
        with ledger(home, state, now) as owned:
            return collect(core, home, now, period, state, db=owned, all_periods=all_periods)
    since = period_start(period, now)
    hourly = period == "today"
    ranges = {p: (period_start(p, now), p == "today") for p in PERIODS if all_periods and p != period}
    first = min([since, *(cut for cut, _ in ranges.values())])
    links, invalid = read_links(state, now)
    data = {"now": now, "since": since, "period": period, "accounts": [], "warnings": [], "unassigned": [],
            "links": links, "linksInvalid": invalid, "eligible": []}
    if db is not None:
        import quota_local as local
        import quota_timeline
        # Deserialize both providers' local files before the first write. Keep all
        # identity checks and ownership changes together in the caller's transaction.
        try:
            # The all-period view already covers 30 calendar dates. Include
            # the entire rolling quota window so a concurrent 30d reading
            # cannot force a second scan after the transaction has begun.
            start = min(first, now - 30 * DAY) if ranges else _codex_scan_start(db, now, since)
            codex_files = _prepare_codex(core, start, now)
        except sqlite3.Error:
            # Retry the time-range lookup inside the per-provider error boundary.
            codex_files = None
        ag_files = prepare_antigravity(home, first, now, persistent=True)
        data["warnings"].extend(local.capture_native(db, home, now))
    if invalid:
        data["warnings"].append("手动归属记录无法校验，已保留原文件并暂停应用。")
    extras = {p: dict(period=p, since=cut, accounts=[], unassigned=[], eligible=[],
                      warnings=data["warnings"].copy(), links=[dict(link, requests=0) for link in links])
              for p, (cut, _) in ranges.items()}
    period_args = {"_periods": ranges} if ranges else {}
    slices = {}

    def append(target, report, platform):
        if platform == "codex":
            if not invalid:
                target["eligible"] = report["eligible"]
                target["slotUsage"] = report.get("slotUsage", {})
            target["source"] = report["source"]
            target["latest"] = report["latest"]
            if "links" in report:
                target["links"] = report["links"]
        target["accounts"].extend(report["accounts"])
        target["warnings"].extend(report["warnings"])
        if report["unassigned"]:
            target["unassigned"].append({"platform": platform, "models": report["unassigned"],
                                         "daily": report["unassignedDaily"],
                                         "reasons": report.get("reasons", {})})

    for platform in ("codex", "antigravity"):
        try:
            if platform == "codex":
                index = quota_timeline.index(db, now) if db is not None else index_for(home, now, state)
                result = collect_codex(core, home, now, since, index, hourly=hourly, links=links, state=state, **period_args,
                                       **({"db": db, "_prepared": codex_files} if db is not None else {}))
                if db is not None:
                    del codex_files
            else:
                result = collect_antigravity(home, now, since, hourly=hourly, state=state, **period_args,
                                             **({"db": db, "_prepared": ag_files} if db is not None else {}))
            if result.get("_usageIncomplete"):
                data.setdefault("incomplete", []).append(platform)
            append(data, result, platform)
            for p, target in extras.items():
                append(target, result["_periods"][p], platform)
            slices.update(result.get("_slices", {}))
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            if platform not in data.get("incomplete", ()):
                data.setdefault("incomplete", []).append(platform)
            for target in (data, *extras.values()):
                target["warnings"].append(f"{platform} 本机统计暂不可用（{type(exc).__name__}），请刷新重试。")
    before = len(data["warnings"])
    if db is not None:
        local.enrich(data, home, db)
    else:
        enrich(data, home, state)
    data["accounts"].sort(key=lambda x: (x["platform"] != "codex", not x["active"],
                               -max((w.get("observedAt") or 0 for w in x["windows"]), default=0)))
    if extras:
        order = {row["id"]: i for i, row in enumerate(data["accounts"])}
        for target in extras.values():
            target["accounts"].sort(key=lambda row: order[row["id"]])
            target["warnings"].extend(data["warnings"][before:])
        data["_periods"] = extras
        data["_slices"] = slices
    return data


def main(core, args: list[str]):
    now = int(time.time())
    home = Path(core.HOME)
    desktop = core.os.environ.get("TOKEI_HOST") == "tauri"
    preview = "--dry-run" in args or not desktop
    state = Path(core._USER_DIR) if desktop else None
    if args[:1] == ["quota"]:
        if preview or "--local-only" in args:
            data = dict(ok=False, error="desktop_only")
        else:
            from quota_poll import dispatch
            data = dispatch(home, state, args[1:], core=core)
    else:
        from quota_local import ledger
        period = next((x for x in args if x in PERIODS), "7d")
        # A preview of an initialized ledger is simulated entirely in RAM.
        with ledger(home, state, now, transient=preview) as db:
            data = collect(core, home, now, period, state, db=db, all_periods="--all-periods" in args)
            if not preview:
                from quota_poll import current_summary
                data["traySummary"] = current_summary(db)
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))
