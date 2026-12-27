"""Read one Cockpit account through the official v1.6.9 account quota command.

https://github.com/jlcodes99/cockpit-tools/blob/v1.6.9/src-tauri/src/modules/automation/quotas.rs
The caller selects a trusted executable. Only --refresh can request a live
update and trigger the desktop app's existing post-refresh automation.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time

if __package__:
    from .account_antigravity import METRICS
else:
    from account_antigravity import METRICS


class CockpitQuotaError(Exception):
    """A fixed code, never the command, response or untrusted diagnostics."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
        "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOME")
_MAX_BYTES = 512 * 1024
_MINUTES = {300: "short", 10080: "weekly", 43200: "30d"}


def _invoke(command: list[str], refresh: bool, timeout: float) -> bytes | str:
    env = {name: os.environ[name] for name in _ENV if name in os.environ}
    env.update(RUST_LOG="off", NO_COLOR="1")
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(
        command, cwd=Path(command[0]).parent, env=env, shell=False, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = []

    def receive():
        try:
            with proc.stdout:
                output.append(proc.stdout.read(_MAX_BYTES + 1))
        except OSError:
            pass

    reader = threading.Thread(target=receive, name="cockpit-quota-stdout", daemon=True)
    try:
        reader.start()
        reader.join(max(0, deadline - time.monotonic()))
        if reader.is_alive():
            return "timeout"
        if not output or len(output[0]) > _MAX_BYTES:
            return "invalid_response"
        if proc.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            return "refresh_failed" if refresh else "query_failed"
        return output[0]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
        if reader.ident is None:
            proc.stdout.close()
        elif reader.is_alive():
            reader.join(0.3)


def _seconds(raw) -> int | None:
    if type(raw) is not int or raw <= 0:
        return None
    return raw // 1000 if raw >= 1_000_000_000_000 else raw


def _reset_time(raw) -> int | None:
    if not isinstance(raw, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", raw):
        return None
    try:
        return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except (ValueError, OSError, OverflowError):
        return None


def _readings(platform: str, data: dict):
    if platform == "codex":
        # The primary slot can carry a weekly or a 30-day allowance.
        for slot, default in (("hourly", 300), ("weekly", 10080)):
            item = data.get(slot)
            if isinstance(item, dict):
                minutes = item.get("windowMinutes", default)
                if type(minutes) is int and minutes in _MINUTES:
                    yield (_MINUTES[minutes], item.get("remainingPercent"),
                           _seconds(item.get("resetAt")), minutes * 60)
    else:
        models = data.get("models", [])
        if not isinstance(models, list):
            raise ValueError()
        for model in models:
            if isinstance(model, dict) and isinstance(model.get("name"), str):
                key = METRICS.get(model["name"])
                if key:
                    duration = 604800 if key.endswith("weekly") else 18000
                    yield key, model.get("percentage"), _reset_time(model.get("reset_time")), duration


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _decode(raw: bytes, platform: str, account_id: str, refresh: bool) -> dict | str:
    reply = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    if not isinstance(reply, dict):
        return "invalid_response"
    if reply.get("platform") != platform or reply.get("accountId") != account_id:
        return "identity_mismatch"
    quota = reply.get("quota")
    if not isinstance(quota, dict):
        return "invalid_response"
    status, data = quota.get("status"), quota.get("data")
    if status not in ("available", "stale", "failed", "unavailable"):
        return "invalid_response"
    if isinstance(data, dict) and (data.get("forbidden") or data.get("summaryStale")):
        status = "stale"
    if status != "available":
        return "refresh_failed" if refresh else dict(status=status, windows=[])
    if not isinstance(data, dict):
        return "invalid_response"
    observed = _seconds(quota.get("updatedAt"))
    if not observed or observed > int(time.time()):
        return "missing_timestamp" if refresh else dict(status=status, windows=[])

    windows = {}
    for key, remaining, reset, duration in _readings(platform, data):
        if type(remaining) not in (int, float) or not 0 <= remaining <= 100:
            continue
        if reset is not None and not observed < reset <= observed + duration + 120:
            reset = None
        window = dict(key=key, remaining=remaining, resetAt=reset, observedAt=observed)
        if key in windows and windows[key] != window:
            return "invalid_response"
        windows[key] = window
    if refresh and not windows:
        return "no_windows"
    return dict(status=status, windows=list(windows.values()))


def read_account(executable: Path, platform: str, account_id: str, *,
                 refresh: bool = False, timeout: float = 20) -> dict:
    """Return {status, windows}. Only timestamped, available windows are usable.

    Times are Unix seconds. A missing reset stays None. Never retry a refresh
    automatically or stamp a previously cached result with the call time.
    """
    if (not isinstance(executable, Path) or not executable.is_absolute()
            or ".." in executable.parts or "\x00" in str(executable)
            or str(executable).startswith(("//", "\\\\"))
            or executable.suffix.lower() in (".cmd", ".bat", ".ps1")
            or (os.name == "nt" and executable.suffix.lower() != ".exe")
            or platform not in ("codex", "antigravity")
            or not isinstance(account_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_@.+-]{0,254}", account_id)
            or type(refresh) is not bool or type(timeout) not in (int, float)
            or not 0 < timeout <= 125):
        raise CockpitQuotaError("invalid_argument")
    command = [str(executable), "account", "quota", platform, account_id]
    if refresh:
        command.append("--refresh")
    command.append("--json")
    try:
        raw = _invoke(command, refresh, timeout)
        result = raw if isinstance(raw, str) else _decode(raw, platform, account_id, refresh)
    except subprocess.TimeoutExpired:
        result = "timeout"
    except (OSError, RuntimeError):
        result = "cli_unavailable"
    except (ValueError, OverflowError):
        result = "invalid_response"
    # Leave the exception handlers before raising so no command or CLI output
    # can escape via a chained subprocess or JSON decoding exception.
    if isinstance(result, str):
        raise CockpitQuotaError(result)
    return result
