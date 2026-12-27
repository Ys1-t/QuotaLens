"""Isolated Codex homes for explicitly requested ChatGPT browser sign-ins.

Only create_profile starts a process. The official CLI owns the sign-in flow,
the callback and its credential store. No login data is parsed here.
https://developers.openai.com/codex/auth/
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time


class CodexProfileError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _directory(path: Path) -> Path:
    """Reject redirected directories, including Windows junctions on Python 3.11."""
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise CodexProfileError("invalid_profile")
    return path


def _state_root(state: Path) -> Path:
    if not state.is_absolute() or ".." in state.parts or state.drive.startswith("\\\\"):
        raise CodexProfileError("invalid_profile")
    for parent in reversed(state.parents):
        _directory(parent)
    return _directory(state)


def _lookup(state: Path, profile_id: str, folder: str = "codex-profiles") -> Path:
    if folder not in ("codex-profiles", "agy-profiles"):
        raise CodexProfileError("invalid_profile")
    if not isinstance(profile_id, str) or not re.fullmatch(r"[0-9a-f]{16}", profile_id):
        raise CodexProfileError("invalid_profile")
    base = _directory(_state_root(state) / folder)
    home = _directory(base / profile_id)
    expected = state.resolve(strict=True) / folder / profile_id
    if home.resolve(strict=True) != expected:
        raise CodexProfileError("invalid_profile")
    return home


def profile_home(state: Path, profile_id: str) -> Path:
    """Validate an existing profile path without launching Codex or opening files."""
    try:
        return _lookup(state, profile_id)
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError, CodexProfileError):
        pass
    raise CodexProfileError("invalid_profile")


def _private_directory(path: Path) -> None:
    if os.name != "nt" or sys.version_info >= (3, 13):
        path.mkdir(mode=0o700)
        return

    # Older Python on Windows can ignore mode. Match the private ACL used by
    # Python 3.13, applying it atomically when the directory is created.
    import ctypes as c
    from ctypes import wintypes as w

    class Security(c.Structure):
        _fields_ = [("size", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]

    advapi = c.WinDLL("advapi32.dll", use_last_error=True)
    kernel = c.WinDLL("kernel32.dll", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), c.POINTER(w.DWORD)]
    convert.restype = w.BOOL
    create = kernel.CreateDirectoryW
    create.argtypes = [w.LPCWSTR, c.POINTER(Security)]
    create.restype = w.BOOL
    free = kernel.LocalFree
    free.argtypes = [w.LPVOID]
    free.restype = w.LPVOID
    descriptor = w.LPVOID()
    acl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"
    if not convert(acl, 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        attributes = Security(c.sizeof(Security), descriptor, False)
        if not create(str(path), c.byref(attributes)):
            raise c.WinError(c.get_last_error())
    finally:
        free(descriptor)


def _allocate(state: Path, folder: str = "codex-profiles") -> Path:
    if folder not in ("codex-profiles", "agy-profiles"):
        raise CodexProfileError("invalid_profile")
    base = _state_root(state) / folder
    try:
        _private_directory(base)
    except FileExistsError:
        pass
    _directory(base)
    for _ in range(8):
        profile_id = secrets.token_hex(8)
        try:
            _private_directory(base / profile_id)
        except FileExistsError:
            continue  # A collision must never turn into a login to an old profile.
        return _lookup(state, profile_id, folder)
    raise CodexProfileError("unavailable")


def agy_home(state: Path, profile_id: str | None = None) -> Path:
    """Share directory checks and private ACLs, never the two clients' login homes."""
    try:
        if profile_id is None:
            return _allocate(state, "agy-profiles")
        return _lookup(state, profile_id, "agy-profiles")
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError, CodexProfileError):
        pass
    raise CodexProfileError("invalid_profile")


_OS_ENV = (
    "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "SESSIONNAME", "HOME", "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
)


def _login(executable: Path, home: Path, timeout: float, cancelled=None) -> int:
    # In particular, never forward API keys, auth tokens, custom issuers, browser
    # commands or settings from another Codex instance.
    env = {k: os.environ[k] for k in _OS_ENV if k in os.environ}
    env.update(CODEX_HOME=str(home), RUST_LOG="off", NO_COLOR="1")
    if os.name == "nt" and env.get("SYSTEMROOT"):
        env["PATH"] = os.pathsep.join((os.path.join(env["SYSTEMROOT"], "System32"), env["SYSTEMROOT"]))
    else:
        env["PATH"] = os.defpath
    args = [
        str(executable), "-c", 'forced_login_method="chatgpt"',
        "-c", 'cli_auth_credentials_store="file"', "-c", 'model_provider="openai"',
        "-c", "analytics.enabled=false", "-c", "check_for_update_on_startup=false",
        "-c", "features.hooks=false", "-c", "features.plugins=false", "-c", "features.apps=false",
        "login",
    ]
    options = dict(
        shell=False, cwd=home, env=env, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if cancelled is None:
        return subprocess.run(args, check=False, timeout=timeout, **options).returncode
    if cancelled():
        raise CodexProfileError("cancelled")
    # The only process we can stop is the login child created in this call.
    # Never send a signal to a browser, an existing Codex session, or a stored PID.
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(args, **options)
    try:
        while proc.poll() is None:
            if cancelled():
                raise CodexProfileError("cancelled")
            left = deadline - time.monotonic()
            if left <= 0:
                raise CodexProfileError("timeout")
            try:
                return proc.wait(timeout=min(.35, left))
            except subprocess.TimeoutExpired:
                continue
        return proc.returncode
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def create_profile(executable: Path, state: Path, *, timeout: float = 110, cancelled=None) -> Path:
    """Call only in response to Add Codex account, with a prevalidated native CLI.

    The caller records home.name only after success. Never reuse or recursively
    remove a failed home: it may already contain CLI-managed login state.
    """
    try:
        if (not executable.is_absolute() or executable.suffix.lower() in {".cmd", ".bat", ".ps1"}
                or (os.name == "nt" and executable.suffix.lower() != ".exe")):
            raise CodexProfileError("unavailable")
        if not math.isfinite(timeout) or timeout <= 0:
            raise CodexProfileError("timeout")
        home = _allocate(state)
        if _login(executable, home, timeout, cancelled) != 0:
            raise CodexProfileError("login_failed")
        return _lookup(state, home.name)
    except subprocess.TimeoutExpired:
        code = "timeout"
    except CodexProfileError as exc:
        code = exc.code
    except Exception:
        code = "unavailable"
    # Raise outside the handler to avoid chaining CLI messages, arguments or URLs.
    raise CodexProfileError(code)
