"""Small, local account quota journal. No tokens, login files or full addresses."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

DB = "subscription-readings.sqlite"
SOURCES = {"codex-cli", "agy-cli", "cockpit-cache", "cockpit-live"}
PLATFORMS = ("codex", "antigravity")
COD_KEYS = {"weekly", "short", "30d"}
DAY = 86400


def public_id(platform, uid):
    return sha256(f"{platform}:{uid}".encode()).hexdigest()[:16]


def timestamp(value):
    if isinstance(value, str):
        try:
            value = int(value) if value.isdecimal() else datetime.fromisoformat(
                value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OSError, OverflowError):
            return None
    if type(value) not in (int, float) or not 0 < value < 10**14:
        return None
    t = int(value / 1000 if value > 10**11 else value)
    return t if t < 32503680000 else None


def summary_root(home, platform):
    root = home / ".cockpit_tools"
    if not (root / (platform + "_accounts.sqlite")).is_file():
        root = home / ".antigravity_cockpit"
    return root


def summaries(home: Path, platform: str):
    """Only non-secret summary columns. Raw IDs stay on this side of the bridge."""
    if platform not in PLATFORMS:
        return {}
    db_file = summary_root(home, platform) / (platform + "_accounts.sqlite")
    if not db_file.is_file():
        return {}
    rows = {}
    try:
        with closing(sqlite3.connect(db_file.absolute().as_uri() + "?mode=ro", uri=True, timeout=.7)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            cols = {c[1] for c in db.execute("PRAGMA table_info(summaries)")}
            expiry = "subscription_active_until" if "subscription_active_until" in cols else "NULL"
            where = " WHERE source=0" if "source" in cols else ""
            for uid, email, plan, born, until in db.execute(
                    "SELECT account_id,email,plan_type,created_at," + expiry + " FROM summaries" + where):
                if not isinstance(uid, str) or not uid or str(plan).casefold().replace("_", "") == "apikey":
                    continue
                aid = public_id(platform, uid)
                rows[aid] = dict(uid=uid, id=aid, platform=platform, email=str(email or "").strip().casefold(),
                                 plan=plan, created=timestamp(born) or 0, until=timestamp(until))
    except (sqlite3.Error, OSError):
        return {}
    return rows


def save(state: Path, account: dict, windows: list, source: str, now: int):
    """Commit a successful group atomically. Never renew the timestamp of a cache hit."""
    if __package__:
        from .account_antigravity import WINDOWS
    else:
        from account_antigravity import WINDOWS
    platform, aid = account["platform"], account["id"]
    if (platform not in PLATFORMS or source not in SOURCES or not re.fullmatch(r"[a-f0-9]{16}", aid)
            or not account["label"] or len(account["label"]) > 140 or len(account["plan"]) > 60):
        raise ValueError()
    keys = COD_KEYS if platform == "codex" else WINDOWS
    valid = []
    for w in windows:
        key, pct, at, end = w["key"], w["remaining"], w["observedAt"], w.get("resetAt")
        if (key not in keys or type(at) is not int or not max(1, account["created"], now - 35*DAY) <= at <= now
                or type(pct) not in (float, int) or not 0 <= pct <= 100):
            continue
        if end is not None and (type(end) is not int or end <= at or end > at + 30 * DAY + 120):
            end = None
        valid.append((aid, key, at, pct, end, source))
    if not valid:
        return 0
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / DB, timeout=2)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("""CREATE TABLE IF NOT EXISTS subscriptions(
            id TEXT PRIMARY KEY, platform TEXT, label TEXT, plan TEXT, created INTEGER, direct INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS readings(
            id TEXT, pool TEXT, observed INTEGER, remaining REAL, deadline INTEGER, source TEXT,
            PRIMARY KEY(id, pool, observed)) WITHOUT ROWID""")
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT created,plan,direct FROM subscriptions WHERE id=?", (aid,)).fetchone()
        if prior and (prior[0] != account["created"] or prior[1] != account["plan"]):
            # Never let a re-import, workspace change or plan change inherit a previous pool.
            db.execute("DELETE FROM readings WHERE id=?", (aid,))
        direct = int(source in {"codex-cli", "agy-cli"} or bool(prior and prior[2]))
        db.execute("INSERT OR REPLACE INTO subscriptions VALUES(?,?,?,?,?,?)",
                   (aid, platform, account["label"], account["plan"], account["created"], direct))
        db.executemany("""INSERT INTO readings VALUES(?,?,?,?,?,?)
            ON CONFLICT(id,pool,observed) DO UPDATE SET remaining=excluded.remaining,
            deadline=coalesce(excluded.deadline,readings.deadline),source=excluded.source
            WHERE readings.source NOT IN ('codex-cli','agy-cli','cockpit-live')
               OR excluded.source IN ('codex-cli','agy-cli')""", valid)
        db.execute("DELETE FROM readings WHERE observed<?", (now - 35*DAY,))
        db.execute("DELETE FROM subscriptions WHERE id NOT IN (SELECT id FROM readings)")
    return len(valid)


def saved(state: Path | None, platform: str, now: int):
    if state is None or not (state / DB).is_file():
        return []
    with closing(sqlite3.connect((state / DB).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        return db.execute("""SELECT s.id,s.label,s.plan,s.created,s.direct,r.pool,r.observed,
                          r.remaining,r.deadline,r.source FROM subscriptions s JOIN readings r USING(id)
                          WHERE s.platform=? AND r.observed BETWEEN ? AND ? ORDER BY r.observed""",
                          (platform, now-35*DAY, now)).fetchall()


def merge(state, platform, now, accounts, history, origins, warnings, *, created=None):
    """Join by stable public subscription ID, never by the project or a display name."""
    if __package__:
        from .account_antigravity import WINDOWS
    else:
        from account_antigravity import WINDOWS
    is_codex = platform == "codex"
    keys = COD_KEYS if is_codex else WINDOWS
    lookup = {a["id"]: uid for uid, a in accounts.items()}
    try:
        records = saved(state, platform, now)
    except (sqlite3.Error, OSError):
        warnings.append("独立额度记录暂不可用，已保留其他本机读数。")
        return
    for aid, label, plan, born, direct, key, at, pct, end, source in records:
        if (source not in SOURCES or key not in keys or type(at) is not int or type(born) is not int
                or not 0 <= born <= at or type(pct) not in (int, float) or not 0 <= pct <= 100
                or (end is not None and type(end) is not int) or not isinstance(aid, str)
                or not re.fullmatch(r"[a-f0-9]{16}", aid)):
            continue
        uid = lookup.get(aid)
        if uid is None:
            if not direct:
                continue
            uid = lookup[aid] = "cli:" + aid
            accounts[uid] = dict(id=aid, platform=platform, label=label, plan=plan, active=False,
                                 basis="CLI", models=[], daily=[], windows=[], independent=True)
            if is_codex:
                accounts[uid].update(_created=born, _plan="")
            else:
                created[uid] = born
        a = accounts[uid]
        known = a.get("_created") if is_codex else created.get(uid)
        if (known and known != born) or (a["plan"] != plan and "套餐未知" not in (a["plan"], plan)):
            continue
        if is_codex:
            series = history[uid][key]
            if end is None and any(t == at and deadline is not None for t, _, deadline in series):
                continue
            series.append((at, pct, end))
        else:
            history[uid][key][at] = (pct, end)
        origins[(uid, key)][at] = source
    if is_codex:
        for uid, windows in history.items():
            if not windows.get("30d"):
                continue
            # Cockpit's historical weekly column is ambiguous for a 30-day account.
            # Keep only independent weekly evidence and never re-label raw history.
            trusted = origins.get((uid, "weekly"), {})
            windows["weekly"] = [p for p in windows.get("weekly", []) if p[2] is not None or p[0] in trusted]


def annotate(pool: dict, sources: dict):
    if pool.get("observedAt"):
        pool["source"] = sources.get(pool["observedAt"], "cockpit")
    if pool.get("trace"):
        pool["traceSources"] = [sources.get(t, "cockpit") for t, _ in pool["trace"]]
    return pool
