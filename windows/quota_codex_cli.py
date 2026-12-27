"""Read a signed-in ChatGPT subscription through the official Codex stdio API.

The caller validates the native executable and chooses CODEX_HOME. The CLI owns
authentication. No thread, turn, login, token export or reset is requested.
https://developers.openai.com/codex/app-server/
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time


class CodexQuotaError(Exception):
    """Only fixed local error codes may cross the subprocess boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_DURATIONS = {10080: "weekly", 300: "short", 43200: "30d"}
_FRAME = 128 * 1024
_TOTAL = 512 * 1024
# The generated PlanType enum is intentionally closed. Never forward arbitrary
# provider text in place of a plan name.
_PLANS = frozenset("""
    free go plus pro prolite promax team self_serve_business_prolite
    self_serve_business_usage_based business ent26 hc_consumption law finserv
    enterprise_cbp_automation enterprise_cbp_usage_based enterprise edu edu_plus
    edu_pro sci sci_plus unknown
""".split())

# Per-process overrides only. In particular, the default provider can otherwise
# route account/rateLimits/read to a custom provider's usage_url.
_OVERRIDES = (
    'model_provider="openai"', 'chatgpt_base_url="https://chatgpt.com/backend-api"',
    "features.apps=false", "features.plugins=false", "features.hooks=false",
    "mcp_servers={}", "check_for_update_on_startup=false", "analytics.enabled=false",
    'otel.exporter="none"', 'otel.trace_exporter="none"', 'otel.metrics_exporter="none"',
)
_ENV_NAMES = (
    "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOME",
)


def _start(executable: Path, home: Path) -> subprocess.Popen:
    if (not executable.is_absolute() or not home.is_absolute()
            or executable.suffix.lower() in {".bat", ".cmd", ".ps1"}
            or (os.name == "nt" and executable.suffix.lower() != ".exe")):
        raise CodexQuotaError("unavailable")
    args = [str(executable)]
    for setting in _OVERRIDES:
        args.extend(("-c", setting))
    # Default app-server transport is stdio, including older releases.
    args.append("app-server")
    env = {k: os.environ[k] for k in _ENV_NAMES if k in os.environ}
    env.update(CODEX_HOME=str(home), RUST_LOG="off", NO_COLOR="1")
    # Recent CLIs otherwise restore persisted remote-control enrollment even
    # for stdio. This process-only marker is ignored by older versions.
    env["CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED"] = "1"
    return subprocess.Popen(
        args, shell=False, cwd=executable.parent, env=env, close_fds=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _identity(reply: dict) -> tuple:
    account = reply.get("account")
    if not isinstance(account, dict) or account.get("type") != "chatgpt":
        raise CodexQuotaError("no_account")
    email = account.get("email")
    if (not isinstance(email, str) or len(email) > 254 or not email.isprintable()
            or not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", email)):
        raise CodexQuotaError("no_account")
    plan = account.get("planType")
    if not isinstance(plan, str):
        raise CodexQuotaError("protocol")
    # Optional context is negative evidence only. A matching display name
    # cannot disambiguate two subscriptions. Never expose raw workspace info.
    def marker(kind, value):
        if not isinstance(value, str) or not value.strip() or len(value) > 512:
            return None
        return hashlib.sha256(("quotalens:codex:" + kind + "\0" + value.strip()).encode()).digest()

    return (email.lower(), plan, marker("workspace", account.get("workspaceName")),
            marker("user", reply.get("userId")))


def is_main_limits(bucket: dict) -> bool:
    """Accept older unnamed main windows, never an explicit Reserve bucket."""
    if not isinstance(bucket, dict) or any(bucket.get(key) not in (None, "codex")
                                           for key in ("limitId", "limit_id")):
        return False
    # App-server replies use camelCase, while native quota logs use snake_case.
    return not any(isinstance(name, str) and name.strip().lower() == "gpt-reserve"
                   for name in (bucket.get("limitName"), bucket.get("limit_name")))


def _windows(reply: dict, observed: int) -> list[dict]:
    buckets = reply.get("rateLimitsByLimitId")
    if buckets is not None and not isinstance(buckets, dict):
        raise CodexQuotaError("protocol")
    bucket = buckets.get("codex") if buckets else reply.get("rateLimits")
    if not is_main_limits(bucket):
        raise CodexQuotaError("no_limits")
    found = {}
    for slot in ("primary", "secondary"):
        window = bucket.get(slot)
        if not isinstance(window, dict):
            continue
        minutes = window.get("windowDurationMins")
        used = window.get("usedPercent")
        reset = window.get("resetsAt")
        if type(minutes) is not int or minutes not in _DURATIONS:
            continue
        if type(used) not in (int, float) or not 0 <= used <= 100:
            continue
        if reset is not None and (type(reset) is not int or not observed < reset <= observed + minutes * 60 + 120):
            continue
        key = _DURATIONS[minutes]
        if key in found:
            raise CodexQuotaError("protocol")
        found[key] = dict(key=key, remaining=round(100 - used, 6), resetAt=reset, observedAt=observed)
    if not found:
        raise CodexQuotaError("no_limits")
    return [found[k] for k in _DURATIONS.values() if k in found]


def _exchange(stdin, stdout, *, include_limits: bool) -> dict:
    total = count = 0

    def send(message: dict):
        stdin.write(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")
        stdin.flush()

    def rpc(seq: int, method: str, params: dict | None = None) -> dict:
        nonlocal total, count
        request = {"id": seq, "method": method}
        if params is not None:
            request["params"] = params
        send(request)
        while True:
            line = stdout.readline(_FRAME + 1)
            total += len(line)
            count += 1
            if not line:
                raise CodexQuotaError("unavailable")
            if len(line) > _FRAME or total > _TOTAL or count > 64 or not line.endswith(b"\n"):
                raise CodexQuotaError("protocol")
            message = json.loads(line.decode("utf-8"))
            if not isinstance(message, dict):
                raise CodexQuotaError("protocol")
            if "method" in message and "id" not in message:
                # Notifications (including sparse usage updates) are not replies.
                continue
            if "method" in message or type(message.get("id")) is not int or message["id"] != seq:
                raise CodexQuotaError("protocol")
            if "error" in message:
                raise CodexQuotaError("request_failed")
            if not isinstance(message.get("result"), dict):
                raise CodexQuotaError("protocol")
            return message["result"]

    rpc(1, "initialize", {"clientInfo": {"name": "quotalens", "title": "QuotaLens", "version": "1.0"}})
    send({"method": "initialized", "params": {}})
    before = _identity(rpc(2, "account/read", {"refreshToken": False}))
    email, plan = before[:2]
    result = dict(email=email, plan=plan if plan in _PLANS else "unknown")
    if any(before[2:]):
        result["_context"] = before[2:]
    if not include_limits:
        return result
    # A parameterless read is supported by both legacy and current app-servers.
    reply = rpc(3, "account/rateLimits/read")
    observed = int(time.time())
    after = _identity(rpc(4, "account/read", {"refreshToken": False}))
    if before != after:
        raise CodexQuotaError("account_changed")
    try:
        result["windows"] = _windows(reply, observed)
    except CodexQuotaError as exc:
        if exc.code != "no_limits":
            raise
        # Both identity checks succeeded. Keep that verified identity instead
        # of reopening another process that could already have switched users.
        result["windows"] = []
    return result


def _read(executable: Path, home: Path, timeout: float, *, include_limits: bool) -> dict | str:
    if not math.isfinite(timeout) or timeout <= 0:
        return "timeout"
    deadline = time.monotonic() + timeout
    proc = _start(executable, home)
    result = []

    def exchange():
        # The worker owns both streams. Only the sanitized result or an error
        # code leaves it, never a decoder exception containing the original JSON.
        try:
            with proc.stdin, proc.stdout:
                result.append(_exchange(proc.stdin, proc.stdout, include_limits=include_limits))
        except CodexQuotaError as exc:
            result.append(exc.code)
        except OSError:
            result.append("unavailable")
        except Exception:
            result.append("protocol")

    worker = threading.Thread(target=exchange, name="codex-quota-stdio", daemon=True)
    try:
        worker.start()
        worker.join(max(0, deadline - time.monotonic()))
        if worker.is_alive() or time.monotonic() >= deadline:
            return "timeout"
        # EOF on stdin lets a healthy CLI shut down normally.
        try:
            proc.wait(timeout=min(0.3, max(0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            pass
        return result[0] if result else "protocol"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
        if worker.ident is None:
            proc.stdin.close()
            proc.stdout.close()
        elif worker.is_alive():
            worker.join(0.3)


def _request(executable: Path, home: Path, timeout: float, *, include_limits: bool,
             with_context: bool) -> dict:
    try:
        result = _read(executable, home, timeout, include_limits=include_limits)
    except Exception:
        result = "unavailable"
    if isinstance(result, str):
        raise CodexQuotaError(result)
    if not with_context:
        result.pop("_context", None)
    return result


def read_identity(executable: Path, home: Path, *, timeout: float = 6, with_context: bool = False) -> dict:
    """Read ChatGPT identity without requesting a refresh or quota windows."""
    return _request(executable, home, timeout, include_limits=False, with_context=with_context)


def read_account(executable: Path, home: Path, *, timeout: float = 16, with_context: bool = False,
                 allow_empty: bool = False) -> dict:
    """Return the current CLI account and observed quota windows in memory only.

    observedAt is local receipt time in Unix seconds, not a server timestamp.
    A missing reset stays None. The caller must not log the returned address.
    """
    result = _request(executable, home, timeout, include_limits=True, with_context=with_context)
    if not result["windows"] and not allow_empty:
        raise CodexQuotaError("no_limits")
    return result
