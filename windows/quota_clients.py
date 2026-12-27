"""Trusted native clients, masked labels and Direct-era profile handles."""
from __future__ import annotations

from pathlib import Path
import os
import re
import sqlite3

from quota_store import PLATFORMS, DB, summaries
from contextlib import closing

CLI_NAMES = {"codex": "codex.exe", "antigravity": "agy.exe"}


def _exe(root: Path, candidate: Path, name: str):
    if not root.is_absolute() or str(root).startswith(("\\\\", "//")):
        return None
    try:
        path = candidate.resolve(strict=True)
        if (path.name.casefold() == name.casefold() and path.is_file()
                and path.is_relative_to(root.resolve(strict=True))):
            return path
    except (OSError, RuntimeError):
        pass
    return None


def executable(platform: str, home: Path):
    # Ignore PATH, shell shims and arbitrary filenames supplied by a webview.
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
    if platform not in CLI_NAMES:
        return None
    name = CLI_NAMES[platform]
    if platform == "antigravity":
        path = _exe(local, local / "agy/bin" / name, name)
        if path:
            return path
        packages = local / "Microsoft/WinGet/Packages"
        for candidate in packages.glob("Google.AntigravityCLI_*/agy.exe"):
            path = _exe(packages, candidate, name)
            if path:
                return path
        return None
    root = local / "OpenAI/Codex/bin"
    try:
        candidates = sorted((p for p in root.glob("*/codex.exe")
                             if re.fullmatch(r"[0-9a-fA-F]{8,64}", p.parent.name)),
                            key=lambda p: p.stat().st_mtime, reverse=True)
        for candidate in candidates:
            path = _exe(root, candidate, name)
            if path:
                return path
    except OSError:
        pass
    pf = Path(os.environ.get("ProgramFiles") or "C:/Program Files")
    for path in (local / "OpenAI/Codex/bin/codex.exe", local / "Programs/Codex/resources/codex.exe"):
        result = _exe(local, path, name)
        if result:
            return result
    for candidate in (pf / "WindowsApps").glob("OpenAI.Codex_*/app/resources/codex.exe"):
        result = _exe(pf, candidate, name)
        if result:
            return result
    return None


def profiles(state):
    if not state or not (state / DB).is_file():
        return []
    try:
        with closing(sqlite3.connect((state / DB).absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            return [dict(profile=p, id=a) for p, a in db.execute("SELECT profile,account FROM codex_profiles ORDER BY rowid DESC")
                    if isinstance(p, str) and re.fullmatch(r"[0-9a-f]{16}", p)
                    and (a is None or (isinstance(a, str) and re.fullmatch(r"[0-9a-f]{16}", a)))]
    except (sqlite3.Error, OSError):
        return []


def enrich(data, home, state=None):
    # Compatibility for the Direct report reader, not the standalone command.
    data["profiles"] = profiles(state)
    data["connectors"] = {}
    for tool in CLI_NAMES:
        try:
            data["connectors"][tool] = bool(executable(tool, home))
        except OSError:
            data["connectors"][tool] = False
    for platform in PLATFORMS:
        index = summaries(home, platform)
        for a in data["accounts"]:
            if a["platform"] == platform and (r := index.get(a["id"])):
                a["saved"] = True
                if r["until"]:
                    a["subscriptionUntil"] = r["until"]


def _key(plan):
    from account_usage import plan_key
    return plan_key(plan)


def _display(row):
    from account_usage import PLAN_NAMES, label
    from account_antigravity import _account
    if row["platform"] == "codex":
        plan = row["plan"]
        return dict(id=row["id"], created=row["created"], platform="codex",
                    label=label(row["email"], row["uid"]), plan=PLAN_NAMES.get(_key(plan), plan or "套餐未知"))
    a = _account(row["uid"], row["email"], row["plan"], False)
    return dict(id=row["id"], created=row["created"], platform="antigravity", label=a["label"], plan=a["plan"])
