"""Read-only Codex sources with optional pseudonymous retention in Tokei's own state."""

from bisect import bisect_left, bisect_right
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3


_DEFAULT = "__default__"
_GUARD = 5
_MAX_SAMPLE_GAP = 180
_REGISTRY = "codex_instances.json"
_RETENTION = 35 * 86400
_VERIFIED = {"切号成功记录", "相邻两次同号采样"}
_MISSING = {"缺少该时段的账号证据", "缺少独立实例绑定历史"}
_COMPLETE = re.compile(
    rb"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))"
    rb"\s+INFO\s+\[Codex Switch\]\[Backend\] switch_account_managed finished: "
    rb"account_id=([\w.:-]+), elapsed_ms=\d+, total_ms=\d+\s*$"
)


def _seconds(value):
    try:
        value = int(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    return value // 1000 if value >= 100_000_000_000 else value


def _instance(value):
    return _DEFAULT if value in (None, "", "default", _DEFAULT) else value


def _rows(path, sql, warnings):
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA query_only=ON")
            return db.execute(sql).fetchall()
    except (sqlite3.Error, OSError):
        message = f"{path.name} 暂不可读，部分账号归属可能缺失"
        if message not in warnings:
            warnings.append(message)
        return []


def _completed_switches(directory, warnings):
    """Only the backend's exact success marker, never raw log text or a start marker."""
    for path in sorted(directory.glob("app.log*")):
        if not re.fullmatch(r"app\.log(?:\.\d{4}-\d\d-\d\d)?", path.name):
            continue
        try:
            with path.open("rb") as log:
                # Ignore overlong records including all their continuations.
                continuation = False
                while line := log.readline(2048):
                    skip, continuation = continuation, not line.endswith(b"\n")
                    if skip or continuation or b"switch_account_managed finished:" not in line:
                        continue
                    match = _COMPLETE.fullmatch(line)
                    if match:
                        try:
                            date = datetime.fromisoformat(match[1].decode().replace("Z", "+00:00"))
                            yield int(date.timestamp()), match[2].decode()
                        except (ValueError, OverflowError, OSError):
                            continue
        except OSError:
            warnings.append("部分 Cockpit 切号记录不可读")


class AccountIndex:
    def __init__(self, now):
        self.now = now
        self.active_id: str | None = None
        self.warnings: list[str] = []
        self.bindings = {}
        self.switches = {}
        self.samples = ([], [])
        self.sample_conflicts = set()
        self.conflict = False
        self.inferred_start = 0

    def _sample(self, timestamp):
        times, ids = self.samples
        i = bisect_left(times, timestamp)
        # A single observation, even at the exact event second, is insufficient.
        for j in (i - 1, i):
            if (0 <= j < len(times) - 1 and times[j] <= timestamp <= times[j + 1]
                    and times[j + 1] - times[j] <= _MAX_SAMPLE_GAP):
                if ids[j] and ids[j] == ids[j + 1]:
                    return ids[j], False
        crossing = (0 < i < len(times) and times[i] - times[i - 1] <= _MAX_SAMPLE_GAP
                    and ids[i] != ids[i - 1])
        if crossing:
            switches = self.switches.get(_DEFAULT, ((), ()))[0]
            # Exact switch times split the sampling gap more precisely.
            crossing = bisect_left(switches, times[i - 1]) == bisect_right(switches, times[i])
        return None, crossing

    def resolve(self, instance_id: str, timestamp: int, session_id: str = "") -> tuple[str | None, str]:
        # A thread can outlive several switches. Its creator is not the payer of later turns.
        if timestamp <= 0 or timestamp > self.now:
            return None, "时间超出采样范围"
        key = _instance(instance_id)
        default = key == _DEFAULT
        times, ids = self.switches.get(key, ((), ()))
        pos = bisect_right(times, timestamp) - 1
        if ((pos >= 0 and timestamp - times[pos] <= _GUARD)
                or (pos + 1 < len(times) and times[pos + 1] - timestamp <= _GUARD)):
            return None, "切号边界"
        if default and timestamp in self.sample_conflicts:
            return None, "账号证据冲突"
        sample, crossing = self._sample(timestamp) if default else (None, False)
        if crossing:
            return None, "两次采样之间发生切号"
        binding, launch = self.bindings.get(key, (None, 0))
        if pos >= 0:
            chosen = ids[pos]
            if not chosen or (sample and sample != chosen):
                return None, "账号证据冲突"
            if pos == len(times) - 1:
                current = self.active_id if default else binding
                if (default and self.conflict) or (current and current != chosen):
                    return None, "切号记录与当前绑定冲突"
            return chosen, "切号成功记录"
        if not default:
            if not times and binding and launch > 0 and timestamp > launch + _GUARD:
                return binding, "独立实例启动绑定"
            return None, "缺少独立实例绑定历史"
        if self.inferred_start and timestamp >= self.inferred_start - _GUARD:
            if timestamp <= self.inferred_start + _GUARD:
                return None, "切号边界"
            if sample and sample != self.active_id:
                return None, "采样与最近启用记录冲突"
            if not sample:
                return self.active_id, "按最近启用时间推断"
        if sample:
            return sample, "相邻两次同号采样"
        return None, "缺少该时段的账号证据"


def _cockpit_root(home):
    home = home.absolute()
    root = home / ".cockpit_tools"
    return root if root.is_dir() else home / ".antigravity_cockpit"


def _current_state(root, warnings):
    # The Codex-specific index is separate from the generic provider references.
    current = _rows(root / "codex_accounts.sqlite", """
        SELECT json_extract(state, '$.current_id') FROM account_index_state
        WHERE COALESCE(json_extract(state, '$.complete'), 1) = 1""", warnings)
    current += _rows(root / "provider_current_accounts.sqlite",
                     "SELECT account_id FROM current_refs WHERE lower(platform)='codex'", warnings)
    refs = {account for account, in current if account}
    defaults = _rows(root / "instance_registry.sqlite", f"""
        SELECT json_extract(state,'$.defaults.bindAccountId'),
               json_extract(state,'$.defaults.followLocalAccount')
        FROM instance_registry WHERE registry='{_REGISTRY}' AND active=1""", warnings)
    bound = {account for account, follow in defaults if account and not follow}
    candidates = refs | bound
    if len(candidates) > 1:
        warnings.append("当前账号与实例绑定不一致，暂停据此分配用量")
        return None, True, False
    return next(iter(candidates), None), False, bool(refs & bound)


def read_active(home: Path) -> str | None:
    """Fast sampler path. No history, logs, instance list, or account summaries."""
    return _current_state(_cockpit_root(home), [])[0]


_encode_fields = json.JSONEncoder(separators=(",", ":")).encode


def _digest(fields):
    return hashlib.sha256(_encode_fields(fields).encode()).digest()


def valid_counts(event):
    return (type(event.inp) is int and type(event.cached) is int and type(event.out) is int
            and 0 <= event.cached <= event.inp and event.out >= 0)


def _request_key(event, oldest, now, encoded_labels=None):
    if (type(event.at) is not int or not oldest <= event.at <= now
            or not isinstance(event.instance, str) or not event.instance.strip()
            or not isinstance(event.session, str) or not event.session.strip()
            or not isinstance(event.model, str) or not event.model.strip()
            or event.model.startswith("group/") or getattr(event, "routed", False)
            or not valid_counts(event)):
        return None
    # A missing call restored from an exact count tuple retains its original
    # digest. Its raw conversation ID was deliberately never written locally.
    restored = getattr(event, "recovered_key", None)
    if restored is not None:
        return restored if type(restored) is bytes and len(restored) == 32 else None
    # Reuse JSON escaping of repeated labels only during this lookup. All four
    # numeric fields above are exact ints, so this produces byte-for-byte the
    # legacy compact JSON array, including non-ASCII and quoted session names.
    if encoded_labels is not None and len(event.instance) + len(event.session) + len(event.model) <= 512:
        prefix, model = encoded_labels(event.instance, event.session, event.model)
        payload = f"{prefix},{event.at},{model},{event.inp},{event.cached},{event.out}]"
        return hashlib.sha256(payload.encode()).digest()
    return _digest((event.instance, event.session, event.at, event.model, event.inp, event.cached, event.out))


def _stored_owners(db, events, oldest, now, *, lookup=True):
    """Keep only one batch of exact matches in memory, including disputed owners."""
    @lru_cache(maxsize=128)
    def encoded_labels(instance, session, model):
        return _encode_fields((instance, session))[:-1], _encode_fields(model)

    for start in range(0, len(events), 500):
        keys = [_request_key(e, oldest, now, encoded_labels) for e in events[start:start + 500]]
        wanted = tuple(dict.fromkeys(key for key in keys if key is not None)) if lookup else ()
        stored = {}
        if wanted:
            placeholders = ",".join("?" for _ in wanted)
            stored = {key: (stamp, owner) for key, stamp, owner in db.execute(
                f"SELECT fingerprint,at,owner FROM codex_owners WHERE fingerprint IN ({placeholders})", wanted)}
        for key in keys:
            yield key, stored.get(key)


def _retain_verified(db, index, events, accounts, now, live, tags):
    """Apply the same exact-event rules inside the caller's transaction."""
    oldest = max(1, now - _RETENTION)
    owners = {tag: aid for aid, tag in tags.items()}
    if len(owners) != len(tags):
        raise ValueError("Duplicate owner tag")
    db.execute("""CREATE TABLE IF NOT EXISTS codex_owners (
        fingerprint BLOB PRIMARY KEY, at INTEGER NOT NULL, owner BLOB NOT NULL
    ) WITHOUT ROWID""")
    # Also upgrades existing ledgers, without changing the caller's transaction.
    db.execute("CREATE INDEX IF NOT EXISTS codex_owners_at ON codex_owners(at)")
    # Even a no-op DELETE or empty executemany would start a writer transaction
    # for every report. The first index entry is enough to test both cases.
    version = None if db.in_transaction else db.execute("PRAGMA data_version").fetchone()[0]
    first = db.execute("SELECT at < ? FROM codex_owners ORDER BY at LIMIT 1", (oldest,)).fetchone()
    if first and first[0]:
        db.execute("DELETE FROM codex_owners WHERE at < ?", (oldest,))
        first = db.execute("SELECT 1 FROM codex_owners LIMIT 1").fetchone()
    if first is None and not any(why in _VERIFIED and aid in tags for aid, why in live):
        return live
    result = live.copy()
    inserts, disputed = {}, set()
    # Apply writes only after all batches, so repeated events see the same prior evidence.
    rows = _stored_owners(db, events, oldest, now, lookup=first is not None)
    for i, (event, (key, stored), (aid, why)) in enumerate(zip(events, rows, live, strict=True)):
        if key is None:
            continue
        if stored is None:
            if (why in _VERIFIED and aid in tags and accounts[aid]["_created"] <= event.at
                    and not getattr(event, "manual", False)):
                inserts[key] = (event.at, tags[aid])
            continue
        stamp, digest = stored
        if stamp != event.at or type(digest) is not bytes or len(digest) not in (0, 32):
            raise ValueError("Corrupt retained owner")
        prior = owners.get(digest)
        if not digest or (aid is not None and aid != prior):
            result[i] = (None, "本机已核实记录与当前证据冲突")
            if digest:
                disputed.add(key)
        elif aid is None and why not in _MISSING:
            # A newly established switch boundary must also survive log rotation.
            disputed.add(key)
        elif prior is None or accounts[prior]["_created"] > event.at:
            result[i] = (None, "已核实账号已移除或重新建立")
        elif aid is None and getattr(index, "conflict", False):
            result[i] = (None, "当前账号证据冲突")
        elif aid is None or why == "按最近启用时间推断":
            result[i] = (prior, "本机已核实记录")
    if (inserts or disputed) and not db.in_transaction:
        # A concurrent collector might have verified (or disputed) one of
        # these exact requests during our read-only pass. Reconcile once under
        # the writer lock instead of treating a duplicate insert as a failure.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA data_version").fetchone()[0] != version:
            return _retain_verified(db, index, events, accounts, now, live, tags)
    if inserts:
        db.executemany("INSERT INTO codex_owners VALUES (?,?,?)",
                       ((key, stamp, owner) for key, (stamp, owner) in inserts.items()))
    # Empty digest means permanently disputed for this exact event until expiry.
    if disputed:
        db.executemany("UPDATE codex_owners SET owner=X'' WHERE fingerprint=?",
                       ((key,) for key in disputed))
    return result


def retain_owners(index, events, accounts, state: Path | None, now: int, warnings: list[str]):
    """Retain exact verified events, never project ownership onto nearby events or sessions."""
    events = list(events)
    live = [index.resolve(e.instance, e.at, e.session) for e in events]
    if state is None:
        return live
    # Include the creation time so a deleted and re-imported ID cannot inherit old events.
    tags = {aid: _digest(("codex", aid, row["_created"])) for aid, row in accounts.items()
            if type(row.get("_created")) is int and row["_created"] >= 0}
    path = state / "account-observations.sqlite"
    try:
        if state.is_symlink() or path.is_symlink():
            raise OSError("Invalid state location")
        state.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE")
            return _retain_verified(db, index, events, accounts, now, live, tags)
    except (OSError, sqlite3.Error, ValueError):
        warnings.append("本机已核实记录暂不可用，仅采用当前可核对的归属。")
        return live


def build_index(home: Path, now: int, observations: list[tuple[int, str]] | None = None) -> AccountIndex:
    """Index once per refresh. resolve() does no disk IO and uses binary searches."""
    result = AccountIndex(now)
    root = _cockpit_root(home)
    if not root.is_dir():
        result.warnings.append("未找到 Cockpit 本地统计目录")
        return result

    def read(name, sql):
        return _rows(root / (name + ".sqlite"), sql, result.warnings)

    result.active_id, result.conflict, verified = _current_state(root, result.warnings)
    last_used = {account: (_seconds(created), _seconds(used)) for account, created, used in
                 read("codex_accounts", "SELECT account_id,created_at,last_used FROM summaries")}
    for key, account, launched in read("instance_registry", f"""
            SELECT instance_id, account_id, json_extract(profile,'$.lastLaunchedAt')
            FROM instance_profiles WHERE registry='{_REGISTRY}'
            AND EXISTS (SELECT 1 FROM instance_registry WHERE registry='{_REGISTRY}' AND active=1)"""):
        if _instance(key) != _DEFAULT and account:
            result.bindings[key] = (account, _seconds(launched))

    changes = {}

    def record(key, when, account):
        when = _seconds(when)
        if account and 0 < when <= now:
            changes.setdefault(_instance(key), {}).setdefault(when, set()).add(account)

    for key, when, account in read("switch_history", """
            SELECT json_extract(payload,'$.instanceId'), timestamp, json_extract(payload,'$.accountId')
            FROM history WHERE lower(scope)='codex' AND json_valid(payload)
            AND json_extract(payload,'$.success')=1
            AND COALESCE(json_extract(payload,'$.localOk'),1)=1"""):
        record(key, when, account)
    for when, account in _completed_switches(root / "logs", result.warnings):
        record(_DEFAULT, when, account)
    known = set(last_used)
    if result.active_id:
        known.add(result.active_id)
    for key, timeline in changes.items():
        times = sorted(timeline)
        ids = [next(iter(timeline[t])) if len(timeline[t]) == 1 else None for t in times]
        result.switches[key] = (times, ids)
        known.update(account for account in ids if account)

    # Never use last_used alone: importing an account can set it to created_at.
    if _DEFAULT not in changes and verified:
        created, used = last_used.get(result.active_id, (0, 0))
        if 0 < created < used <= now:
            result.inferred_start = used

    if observations:
        known.update(account for account, in read("codex-quota-history-v1",
                     "SELECT DISTINCT account_id FROM quota_samples") if account)
    by_hash = {hashlib.sha256(("codex:" + account).encode()).hexdigest()[:16]: account
               for account in known}
    snapshots = {}
    for stamp, digest in observations or ():
        if 0 < stamp <= now:
            account = by_hash.get(digest)
            if snapshots.setdefault(stamp, account) != account:
                if snapshots[stamp] and account:
                    result.sample_conflicts.add(stamp)
                snapshots[stamp] = None
    times = sorted(snapshots)
    result.samples = times, [snapshots[t] for t in times]
    if not changes and not result.inferred_start and not result.bindings and not snapshots:
        result.warnings.append("没有可核对的切号记录，直连用量需等待同号采样")
    return result
