"""Read an Antigravity CLI account or explicitly start its first sign-in.

https://antigravity.google/docs/cli/commands/usage/
https://antigravity.google/docs/install/?tab=cli#signing-in-and-checking-status-from-the-shell
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time


class AgyQuotaError(Exception):
    """A local error code, never CLI output or a subprocess exception."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_STATUS = ("login", "--status")
_USAGE = ("usage", "--json")
_LOGIN = ("login",)
_VERSION = ("--version",)
_MIN_ISOLATED = (1, 5, 28)
_LEGACY_FILE = "antigravity-oauth-token"
_UNIFIED_FILE = "antigravity-oauth-token-unified"
_SESSION_FILE = _UNIFIED_FILE + "-session"
_checked_binaries = set()
_LABELS = {
    "gemini-weekly": "Gemini · 周",
    "gemini-5h": "Gemini · 5 小时",
    "gemini-argon-weekly": "Argon · 周",
    "3p-weekly": "Claude / GPT · 周",
    "3p-5h": "Claude / GPT · 5 小时",
}
_ACCOUNT = re.compile(
    r"Signed in as ([A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+) "
    r"\(Google OAuth\)\.?"
)


def _profile_files(home: Path, *, required: bool) -> bool | None:
    """An empty private home must never fall back to the Windows user's login.

    Read only filesystem metadata. No token or browser response is opened here.
    """
    from quota_codex_profiles import agy_home, CodexProfileError
    try:
        if agy_home(home.parent.parent, home.name) != home:
            raise AgyQuotaError("invalid_profile")
        cli = home / ".gemini" / "antigravity-cli"
        for path in (cli.parent, cli):
            try:
                info = path.lstat()
            except FileNotFoundError:
                if required:
                    raise AgyQuotaError("isolation_failed")
                return
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise AgyQuotaError("invalid_profile")
        present = set()
        for name in (_UNIFIED_FILE, _LEGACY_FILE, _SESSION_FILE):
            try:
                info = (cli / name).lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise AgyQuotaError("invalid_profile")
            if name != _SESSION_FILE and info.st_size > 0:
                present.add(name)
        if required and not present:
            raise AgyQuotaError("isolation_failed")
        if not required and present:
            raise AgyQuotaError("already_signed_in")
        # An isolated import has exactly one store. Preserve its mode even if
        # the CLI's default changes. Leave dual-store browser profiles alone.
        return (_UNIFIED_FILE in present) if len(present) == 1 else None
    except (CodexProfileError, OSError, ValueError, RuntimeError):
        raise AgyQuotaError("invalid_profile") from None


def _start(executable: Path, home: Path, command: tuple[str, ...], *,
           isolated: bool = False, unified: bool | None = None, renewal: bool = False) -> subprocess.Popen:
    # Do not inherit API keys, CLI overrides, project-specific settings or proxies.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PROGRAMDATA", "TEMP", "TMP")
           if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), NO_COLOR="1", TERM="dumb")
    if isolated:
        # One dedicated CLI home per grant, including temp files. The default
        # system identity and browser's profile are never used for storage.
        env.update(GEMINI_HOME=str(home / ".gemini"), TMP=str(home), TEMP=str(home),
                   TMPDIR=str(home), AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1",
                   AGY_CLI_DISABLE_AUTO_UPDATE="true")
        if unified is not None:
            env["AGY_UNIFIED_LOGIN"] = "1" if unified else "0"
        if command == _USAGE:
            env["AGY_CLI_NONINTERACTIVE_HEADLESS"] = "1"
    if os.name == "nt":
        env.update(APPDATA=str(home / "AppData" / "Roaming"),
                   LOCALAPPDATA=str(home / "AppData" / "Local"))
        # Some Windows browser launchers resolve a system helper by name. Give
        # only the explicit login command that directory, never the user's PATH.
        system = env.get("SYSTEMROOT")
        if command == _LOGIN and system and Path(system).is_absolute():
            env["PATH"] = str(Path(system) / "System32")
    return subprocess.Popen(
        [str(executable), *command], cwd=home if isolated else executable.parent, shell=False, env=env,
        close_fds=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if command == _LOGIN else subprocess.PIPE,
        stderr=subprocess.STDOUT if command == _STATUS or renewal else subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None:
        try:
            if not cancelled():
                return
        except Exception:
            pass  # Fail closed if the requesting window cannot confirm the request.
        raise AgyQuotaError("cancelled")


def _probe(executable: Path, home: Path, command: tuple[str, ...], deadline: float,
           cancelled: Callable[[], bool] | None = None, *, isolated: bool = False,
           unified: bool | None = None, renewal: bool = False) -> tuple[int, bytes]:
    if time.monotonic() >= deadline:
        raise AgyQuotaError("timeout")
    limit = 512 * 1024 if command == _USAGE else 8192
    proc = _start(executable, home, command, isolated=isolated, unified=unified, renewal=renewal)
    # A partial line or a child inheriting stdout must not hang the collector.
    result = []

    def receive():
        try:
            with proc.stdout:
                result.append(proc.stdout.read(limit + 1))
        except OSError:
            pass

    reader = threading.Thread(target=receive, name="agy-quota-stdout", daemon=True)
    try:
        reader.start()
        while reader.is_alive() and time.monotonic() < deadline:
            _check_cancelled(cancelled)
            remaining = max(0, deadline - time.monotonic())
            reader.join(min(0.15, remaining) if cancelled is not None else remaining)
        if reader.is_alive() or time.monotonic() >= deadline:
            raise AgyQuotaError("timeout")
        if not result:
            raise AgyQuotaError("unavailable")
        if len(result[0]) > limit:
            raise AgyQuotaError("protocol")
        exit_code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        if type(exit_code) is not int:
            raise AgyQuotaError("unavailable")
        return exit_code, result[0]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
        if reader.ident is None:
            proc.stdout.close()
        elif reader.is_alive():
            reader.join(0.2)


def require_profile_support(executable: Path, home: Path) -> None:
    """Check once per binary revision per collector, including before the first login."""
    try:
        info = executable.stat()
        fingerprint = (executable, info.st_mtime_ns, info.st_size, info.st_ino)
        if fingerprint in _checked_binaries:
            return
        status, output = _probe(executable, home, _VERSION, _deadline(executable, home, 5), isolated=True)
        match = re.fullmatch(rb"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:[-+][\w.+-]{1,40})?", output.strip())
        if status or not match or tuple(map(int, match.groups())) < _MIN_ISOLATED:
            raise AgyQuotaError("unsupported_cli")
        _checked_binaries.add(fingerprint)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise AgyQuotaError("unavailable") from None


def _run(executable: Path, home: Path, command: tuple[str, str], deadline: float, *,
         isolated: bool = False) -> str:
    mode = _profile_files(home, required=True) if isolated else None
    exit_code, data = _probe(executable, home, command, deadline, isolated=isolated, unified=mode)
    status = command == _STATUS
    if status and exit_code == 1:
        raise AgyQuotaError("no_account")
    if exit_code:
        raise AgyQuotaError("unavailable" if status else "request_failed")
    return data.decode("utf-8-sig", errors="replace" if status else "strict")


def _identity(status: str) -> str | None:
    # Only the exit status is documented. Do not infer an email from a display
    # name, a warning containing an address, or a line in a different format.
    if re.search(r"\bapi[ -]key\b", status, re.IGNORECASE):
        raise AgyQuotaError("no_account")
    lines = [line.strip() for line in status.splitlines() if line.strip().startswith("Signed in")]
    match = _ACCOUNT.fullmatch(lines[0]) if len(lines) == 1 else None
    return match[1].lower() if match and len(match[1]) <= 254 else None


def _reset(value: object) -> int | None:
    if not isinstance(value, str) or len(value) > 48:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        seconds = int(stamp.timestamp())
    except (ValueError, OverflowError, OSError):
        return None
    # An untouched window can have a Unix epoch reset.
    return seconds if seconds > 0 else None


def _windows(response: str, observed: int) -> list[dict]:
    payload = json.loads(response)
    if not isinstance(payload, dict):
        raise AgyQuotaError("protocol")
    if payload.get("status") == "ERROR":
        raise AgyQuotaError("request_failed")
    command = payload.get("command")
    if (payload.get("status") != "SUCCESS" or not isinstance(command, dict)
            or command.get("name") != "usage" or not isinstance(command.get("data"), dict)):
        raise AgyQuotaError("protocol")
    groups = command["data"].get("groups")
    if not isinstance(groups, list):
        raise AgyQuotaError("protocol")
    windows = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets", []), list):
            raise AgyQuotaError("protocol")
        for item in group.get("buckets", []):
            if not isinstance(item, dict) or item.get("disabled"):
                continue
            key = item.get("id")
            if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key):
                continue
            if key == "gemini-argon-wtu-weekly":
                key = "gemini-argon-weekly"
            # The server assigns independent pool IDs. Never merge by group
            # name or by duration, even if both pools reset at the same time.
            row = dict(key=key, label=_LABELS.get(key, key), observedAt=observed,
                       resetAt=_reset(item.get("reset_time")), remaining=None)
            fraction = item.get("remaining_fraction")
            amount = item.get("remaining_amount")
            if type(fraction) in (int, float) and 0 <= fraction <= 1:
                row["remaining"] = round(fraction * 100, 6)
            elif type(amount) is int and 0 <= amount < 2**53:
                row["remainingAmount"] = amount
            else:
                continue
            if key in windows and windows[key] != row:
                raise AgyQuotaError("protocol")
            windows[key] = row
    if not windows:
        raise AgyQuotaError("no_limits")
    return list(windows.values())


def _deadline(executable: Path, home: Path, timeout: float) -> float:
    if (not executable.is_absolute() or not home.is_absolute()
            or executable.suffix.lower() in {".bat", ".cmd", ".ps1"}
            or (os.name == "nt" and executable.suffix.lower() != ".exe")):
        raise AgyQuotaError("unavailable")
    if not math.isfinite(timeout) or timeout <= 0:
        raise AgyQuotaError("timeout")
    return time.monotonic() + timeout


def _read(executable: Path, home: Path, timeout: float, with_usage: bool, *,
          isolated: bool, matches: Callable[[str], bool] | None) -> dict:
    deadline = _deadline(executable, home, timeout)
    before = _identity(_run(executable, home, _STATUS, deadline, isolated=isolated))
    if isolated and not before:
        raise AgyQuotaError("unverified")
    if matches and (not before or not matches(before)):
        raise AgyQuotaError("account_changed")
    if not with_usage:
        return dict(email=before, plan=None)
    response = _run(executable, home, _USAGE, deadline, isolated=isolated)
    windows = _windows(response, int(time.time()))
    after = _identity(_run(executable, home, _STATUS, deadline, isolated=isolated))
    if isolated:
        _profile_files(home, required=True)
        if not after:
            raise AgyQuotaError("unverified")
    if before and after and before != after:
        raise AgyQuotaError("account_changed")
    # The usage JSON does not guarantee a plan or identity. Without two
    # matching checks the result can only be shown as an anonymous live view.
    return dict(email=before if before == after else None, plan=None, windows=windows)


def _checked_read(executable: Path, home: Path, timeout: float, *, with_usage: bool,
                  isolated: bool, matches: Callable[[str], bool] | None) -> dict:
    try:
        return _read(executable, home, timeout, with_usage, isolated=isolated, matches=matches)
    except AgyQuotaError as exc:
        code = exc.code
    except subprocess.TimeoutExpired:
        code = "timeout"
    except (ValueError, RecursionError):
        code = "protocol"
    except Exception:
        code = "unavailable"
    # Do not retain parser exceptions containing private CLI response data.
    raise AgyQuotaError(code)


def read_identity(executable: Path, home: Path, *, timeout: float = 6, isolated: bool = False,
                  matches: Callable[[str], bool] | None = None) -> dict:
    """Check only the current login with one `agy login --status` call.

    A successful status may omit the address. The CLI does not promise a plan.
    Changing home alone is not enough. Isolated mode requires a private CLI grant.
    """
    return _checked_read(executable, home, timeout, with_usage=False, isolated=isolated, matches=matches)


def read_account(executable: Path, home: Path, *, timeout: float = 16, isolated: bool = False,
                 matches: Callable[[str], bool] | None = None) -> dict:
    """Use a caller-approved native executable and the signed-in user's home.

    All three calls share one deadline. No output is persisted. The caller must
    redact the optional address and keep anonymous observations unassigned.
    """
    return _checked_read(executable, home, timeout, with_usage=True, isolated=isolated, matches=matches)


def _login(executable: Path, home: Path, deadline: float, cancelled: Callable[[], bool] | None,
           *, isolated: bool) -> dict:
    _check_cancelled(cancelled)
    if isolated:
        _profile_files(home, required=False)
    # read_identity() also raises no_account for API key mode. Only the
    # documented status exit code 1 can authorize a login, never a parser error.
    status, data = _probe(executable, home, _STATUS, min(deadline, time.monotonic() + 6), cancelled,
                          isolated=isolated)
    if status == 0 or re.search(rb"(?im)\bapi[ -]key\b|^\s*signed in\b", data):
        raise AgyQuotaError("already_signed_in")
    # agy 1.6.x uses the Error: prefix even for its ordinary signed-out message.
    signed_out = re.fullmatch(
        rb"Error: not signed in; run 'agy(?:\.exe)? login' to sign in\.?", data.strip(), re.I)
    if status != 1 or (not signed_out and re.search(
            rb"(?im)^\s*(?:error|fatal|usage)\b|(?:flag|option|command).*--status", data)):
        raise AgyQuotaError("unavailable")
    _check_cancelled(cancelled)
    if time.monotonic() >= deadline:
        raise AgyQuotaError("timeout")
    try:
        if isolated:
            _profile_files(home, required=False)
        proc = _start(executable, home, _LOGIN, isolated=isolated)
    except OSError:
        raise AgyQuotaError("login_failed")
    try:
        while True:
            _check_cancelled(cancelled)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AgyQuotaError("timeout")
            try:
                result = proc.wait(timeout=min(0.15, remaining))
                break
            except subprocess.TimeoutExpired:
                pass
    finally:
        # Own only this child. Never close the browser or stop a shared server.
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
    _check_cancelled(cancelled)
    if result != 0:
        raise AgyQuotaError("login_failed")
    try:
        account = read_identity(executable, home, timeout=min(6, deadline - time.monotonic()),
                                isolated=isolated)
    except AgyQuotaError as exc:
        if exc.code in ("timeout", "isolation_failed", "invalid_profile", "unverified"):
            raise
        raise AgyQuotaError("login_failed")
    _check_cancelled(cancelled)
    if not account.get("email"):
        raise AgyQuotaError("unverified")
    return account


def login_if_signed_out(executable: Path, home: Path, *, timeout: float = 110,
                        cancelled: Callable[[], bool] | None = None, isolated: bool = False) -> dict:
    """Explicitly request a first sign-in through the official CLI's browser flow.

    Never invoked by quota polling. Existing logins are left in place. Return
    only the identity checked after success, with no browser or login output.
    """
    try:
        return _login(executable, home, _deadline(executable, home, timeout), cancelled,
                      isolated=isolated)
    except AgyQuotaError as exc:
        code = exc.code
    except subprocess.TimeoutExpired:
        code = "timeout"
    except Exception:
        code = "unavailable"
    raise AgyQuotaError(code)
