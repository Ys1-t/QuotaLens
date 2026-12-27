"""Import one explicitly supplied grant into a new, private Antigravity CLI home.

The file layout is a compatibility assumption, not an agy public import API.
Only agy contacts the provider. No caller-supplied identity or access token
is used, and no existing profile is opened for import.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import quota_agy_cli as cli
import quota_codex_profiles as profiles


_Error = cli.AgyQuotaError
_REFRESH = re.compile(r"1//[A-Za-z0-9._~-]{13,8189}")
_MAX = 128 * 1024
_CODES = frozenset(("invalid_argument", "invalid_profile", "isolation_failed", "unsupported_cli",
                    "invalid_grant", "cleanup_failed", "protocol", "no_account", "account_changed",
                    "unverified", "request_failed", "timeout", "unavailable"))


def _windows_private(path: Path) -> None:
    """Fail closed on a missing or permissive inherited DACL, including on non-NTFS volumes."""
    import ctypes as c
    from ctypes import wintypes as w

    api = c.WinDLL("advapi32", use_last_error=True)
    free = c.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [w.LPVOID]
    free.restype = w.LPVOID
    descriptor, dacl, owner, text = w.LPVOID(), w.LPVOID(), w.LPVOID(), w.LPWSTR()
    try:
        # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
        if (api.GetNamedSecurityInfoW(str(path), 1, 5, c.byref(owner), None, c.byref(dacl), None,
                                      c.byref(descriptor)) or not dacl or not owner
                or not api.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, 1, 5, c.byref(text), None)):
            raise _Error("isolation_failed")
        acl = re.fullmatch(r"O:([A-Z]{2}|S-[0-9-]+)D:[A-Z]*((?:\([^()]+\))+)", text.value)
        if not acl:
            raise _Error("isolation_failed")
        # The private ACL used by Python 3.13+ and profiles._private_directory
        # grants access to SYSTEM, administrators and the owner only.
        allowed = {"SY", "BA", "OW", acl[1]}
        for ace in acl[2][1:-1].split(")("):
            fields = ace.split(";")
            if len(fields) != 6 or fields[0] != "A" or fields[-1] not in allowed:
                raise _Error("isolation_failed")
    finally:
        if text:
            free(text)
        if descriptor:
            free(descriptor)


def _private(path: Path, *, folder=False) -> os.stat_result:
    info = path.lstat()
    kind = stat.S_ISDIR if folder else stat.S_ISREG
    if (not kind(info.st_mode) or (not folder and info.st_nlink != 1)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise _Error("invalid_profile")
    if os.name == "nt":
        _windows_private(path)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise _Error("isolation_failed")
    return info


_REJECTED = re.compile(
    rb'(?im)(?:^\s*(?:error:\s*)?|(?:\berror(?:_code)?["\x27]?|\boauth2)\s*[:=]\s*)'
    rb'["\x27]?invalid_grant["\x27]?(?:\s|$|[,}:])')


def _rejected(status: int, output: bytes) -> bool:
    """Only an explicit invalid_grant permits a second, legacy attempt."""
    try:
        data = json.loads(output)
    except (ValueError, RecursionError):
        return bool(status and _REJECTED.search(output))
    if not isinstance(data, dict) or (not status and data.get("status") != "ERROR"):
        return False
    error = data.get("error")
    if data.get("error_code") == "invalid_grant" or (isinstance(error, dict) and error.get("code") == "invalid_grant"):
        return True
    message = error.get("message") if isinstance(error, dict) else error
    return isinstance(message, str) and bool(_REJECTED.search(message.encode("utf-8", errors="replace")))


class _Grant:
    def __init__(self, state: Path, unified: bool):
        self._state = state
        self._unified = unified
        self.directory = profiles.agy_home(state)
        self._dirs = {self.directory: profiles._directory(self.directory).lstat()}
        if any(self.directory.iterdir()):
            raise _Error("invalid_profile")
        self._files = []
        self._store = self.directory / ".gemini" / "antigravity-cli"
        self._file = self._store / (cli._UNIFIED_FILE if unified else cli._LEGACY_FILE)
        self._keep = False
        self._seal = None
        self.account = {}

    def _check_dirs(self):
        if profiles.agy_home(self._state, self.directory.name) != self.directory:
            raise _Error("invalid_profile")
        for path, original in self._dirs.items():
            if not os.path.samestat(original, profiles._directory(path).lstat()):
                raise _Error("invalid_profile")

    def _write(self, path, data):
        self._check_dirs()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o600)
        self._files.append(path)
        try:
            if not os.path.samestat(os.fstat(fd), _private(path)):
                raise _Error("invalid_profile")
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
        finally:
            os.close(fd)

    def seed(self, refresh_token: str):
        for path in (self._store.parent, self._store):
            self._check_dirs()
            try:
                profiles._private_directory(path)
            except FileExistsError:
                profiles._directory(path)
            self._dirs[path] = _private(path, folder=True)
        if any(path.name in {cli._LEGACY_FILE, cli._UNIFIED_FILE, cli._SESSION_FILE}
               for path in self._store.iterdir()):
            raise _Error("invalid_profile")
        data = dict(token=dict(token_type="Bearer", refresh_token=refresh_token), auth_method="consumer")
        if self._unified:
            data["unified"] = True
            self._write(self._store / cli._SESSION_FILE, b"")
        self._write(self._file, json.dumps(data, separators=(",", ":")).encode("ascii"))

    def _renewed(self) -> bool:
        # Check only the new store we created. Never retain, return or send
        # its fields. agy can rotate the refresh grant during the first read.
        self._check_dirs()
        try:
            info = _private(self._file)
        except FileNotFoundError:
            return False
        if not 0 < info.st_size <= _MAX:
            return False
        fd = os.open(self._file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        try:
            if not os.path.samestat(os.fstat(fd), info):
                raise _Error("invalid_profile")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(_MAX + 1)
        finally:
            os.close(fd)
        if len(raw) != info.st_size:
            return False
        if self._seal is not None:
            if self._seal != hashlib.sha256(raw).digest():
                raise _Error("account_changed")
            return True
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("auth_method", "consumer") != "consumer"
                or data.get("unified", self._unified) is not self._unified):
            return False
        token = data.get("token")
        if not isinstance(token, dict):
            return False
        access, refresh = token.get("access_token"), token.get("refresh_token")
        renewed = (isinstance(access, str) and bool(access.strip()) and isinstance(refresh, str)
                   and bool(refresh.strip()) and access != refresh)
        if renewed and self.account:
            # In-memory only. No CLI is running between this last check and
            # commit, so a concurrent replacement must invalidate the binding.
            self._seal = hashlib.sha256(raw).digest()
        return renewed

    def verify(self) -> None:
        """Recheck isolation and durable renewal before committing a binding."""
        try:
            self._check_dirs()
            for path in self._dirs:
                _private(path, folder=True)
            if cli._profile_files(self.directory, required=True) is not self._unified:
                raise _Error("isolation_failed")
            if self._unified:
                _private(self._store / cli._SESSION_FILE)
            if not self._renewed():
                raise _Error("unverified")
            return
        except (OSError, profiles.CodexProfileError):
            code = "invalid_profile"
        except (ValueError, RecursionError):
            code = "protocol"
        raise _Error(code)

    def keep(self) -> None:
        """Called only after the caller's binding transaction commits."""
        self._keep = True

    def discard(self):
        if self._keep:
            return
        try:
            # agy may atomically replace its file. Only unlink our own names,
            # never recursively delete a profile or follow a replaced directory.
            for path in reversed(self._files):
                for attempt in range(3):
                    self._check_dirs()
                    try:
                        path.unlink(missing_ok=True)
                        break
                    except PermissionError:
                        if attempt == 2:
                            raise
                        time.sleep(0.06)
            self._check_dirs()
        except (OSError, _Error, profiles.CodexProfileError):
            raise _Error("cleanup_failed") from None
        for path in reversed(self._dirs):
            try:
                if os.path.samestat(path.lstat(), self._dirs[path]):
                    path.rmdir()
            except OSError:
                pass  # Do not remove unrelated CLI-created noncredential files.


def _verify(executable, grant, deadline):
    home = grant.directory
    if cli._profile_files(home, required=True) is not grant._unified:
        raise _Error("isolation_failed")
    # A status query alone may verify but not persist a refresh. Discard
    # this first usage reply, which is not bracketed by identity checks.
    status, raw = cli._probe(executable, home, cli._USAGE, min(deadline, time.monotonic()+18),
                             isolated=True, unified=grant._unified, renewal=True)
    if _rejected(status, raw):
        raise _Error("invalid_grant")
    if status and not grant._renewed():
        raise _Error("request_failed")
    grant.verify()
    before = cli._identity(cli._run(executable, home, cli._STATUS, deadline, isolated=True))
    if not before:
        raise _Error("unverified")
    try:
        response = cli._run(executable, home, cli._USAGE, deadline, isolated=True)
        windows = cli._windows(response, int(time.time()))
    except _Error as exc:
        if exc.code not in ("no_limits", "request_failed"):
            raise
        windows = []
    after = cli._identity(cli._run(executable, home, cli._STATUS, deadline, isolated=True))
    if not after:
        raise _Error("unverified")
    if before != after:
        raise _Error("account_changed")
    grant.account = dict(email=before, plan=None, windows=windows)
    grant.verify()


def _prepare(executable, state, refresh_token, unified):
    if (not isinstance(refresh_token, str) or not _REFRESH.fullmatch(refresh_token)
            or (unified is not None and type(unified) is not bool)):
        raise _Error("invalid_argument")
    try:
        deadline = cli._deadline(executable, state, 55)
        for mode in ((True, False) if unified is None else (unified,)):
            grant = _Grant(state, mode)
            try:
                _private(grant.directory, folder=True)
                cli.require_profile_support(executable, grant.directory)
                grant.seed(refresh_token)
                _verify(executable, grant, deadline)
                if time.monotonic() >= deadline:
                    raise _Error("timeout")
                return grant
            except BaseException as exc:
                grant.discard()
                if unified is None and mode and isinstance(exc, _Error) and exc.code == "invalid_grant":
                    continue
                raise
    except _Error as exc:
        code = exc.code if exc.code in _CODES else "request_failed"
    except profiles.CodexProfileError:
        code = "invalid_profile"
    except subprocess.TimeoutExpired:
        code = "timeout"
    except (ValueError, RecursionError):
        code = "protocol"
    except Exception:
        code = "unavailable"
    # Avoid leaking decoder errors, CLI output, paths or input through exception chains.
    raise _Error(code)


@contextmanager
def import_grant(executable: Path, state: Path, refresh_token: str, unified: bool | None):
    grant = _prepare(executable, state, refresh_token, unified)
    try:
        yield grant
    finally:
        grant.discard()
