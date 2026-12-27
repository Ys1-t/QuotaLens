"""Explicit single-account Codex import. The input is never a path or a command.

Only a successful official quota read can authorize a binding. Local token
claims serve solely to reject mismatched exports, never to enroll an identity.
"""
from __future__ import annotations

import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import time

import quota_codex_profiles as profiles
import quota_local as local
import quota_poll as poll


LIMIT = 256 * 1024
_ALIASES = {
    "access_token": ("access_token", "accessToken"),
    "refresh_token": ("refresh_token", "refreshToken"),
    "id_token": ("id_token", "idToken"),
    "account_id": ("account_id", "accountId"),
}
_TOKEN_FIELDS = {key for pair in _ALIASES.values() for key in pair}
_METADATA = set("""
    id name email label plan plan_type planType user_id userId expires_at expiresAt
    expired disabled createdAt created_at updatedAt updated_at
""".split())
# Export labels and scheduling information are tolerated only in their own
# formats. They are never part of the auth.json written to a private profile.
_PORTABLE = {"codex_fingerprint_mode", "account_name", "account_structure", "group"}
_SUB_ENVELOPE = {"accounts", "type", "version", "exported_at", "proxies", "skipped_shadows"}
_SUB_ACCOUNT = set("""
    platform type credentials name notes extra proxy_key concurrency priority
    rate_multiplier expires_at auto_pause_on_expired
""".split())
_SUB_FIELDS = _TOKEN_FIELDS | set("""
    chatgpt_account_id chatgptAccountId chatgpt_user_id chatgptUserId email
    client_id organization_id plan_type subscription_expires_at expires_at extra
""".split())
_ERRORS = frozenset("""
    json_invalid json_too_large json_multiple json_unsupported json_incomplete invalid_argument
    desktop_only unavailable invalid_profile identity_mismatch account_changed
    profile_paused refresh_in_progress no_account no_limits protocol timeout
    request_failed cancelled storage cleanup_failed
""".split())
_CONFIG = b'cli_auth_credentials_store = "file"\nforced_login_method = "chatgpt"\n'


class _Rejected(Exception):
    pass


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise _Rejected("json_invalid")
    return value


def _nonfinite(_):
    raise _Rejected("json_invalid")


def _alias(obj, names, default=None):
    found = [obj.pop(key) for key in names if key in obj]
    if len(found) > 1:
        raise _Rejected("json_invalid")
    return found[0] if found else default


def _one(value):
    if isinstance(value, list):
        if len(value) > 1:
            raise _Rejected("json_multiple")
        value = value[0] if value else None
    if not isinstance(value, dict):
        raise _Rejected("json_unsupported")
    return value


def _entry(value):
    """Unwrap at most one account. Never use a proxy, endpoint or auxiliary credential."""
    obj = _one(value)
    if isinstance(obj.get("data"), dict) and "accounts" in obj["data"]:
        if (obj.keys() - {"data", "code", "message", "skip_default_group_bind"}
                or type(obj.get("code", 0)) is not int or obj.get("code", 0) != 0):
            raise _Rejected("json_unsupported")
        obj = obj["data"]
    elif len(obj) == 1 and next(iter(obj)) in ("account", "auth", "data"):
        obj = _one(next(iter(obj.values())))
    envelope = "accounts" in obj and len(obj) > 1
    if envelope:
        # Sub2API's exporter omits type/version in some releases.
        if (obj.keys() - _SUB_ENVELOPE
                or obj.get("type", "") not in ("", "sub2api-data", "sub2api-bundle")
                or type(obj.get("version", 0)) is not int or obj.get("version", 0) not in (0, 1)
                or not isinstance(obj["accounts"], list)
                or obj.get("proxies") is not None and not isinstance(obj["proxies"], list)):
            raise _Rejected("json_unsupported")
    if "accounts" in obj:
        obj = _one(obj["accounts"])
    if envelope or "platform" in obj or obj.get("type") == "oauth":
        if (obj.get("platform") != "openai" or obj.get("type") != "oauth"
                or obj.keys() - _SUB_ACCOUNT):
            raise _Rejected("json_unsupported")
        fields = obj.get("credentials", {})
        if not isinstance(fields, dict) or fields.keys() - _SUB_FIELDS:
            raise _Rejected("json_unsupported")
        # The export's account ID is a workspace constraint, never a source of
        # identity. _check_pair will compare it against the token claims.
        workspace = _alias(fields, ("chatgpt_account_id", "chatgptAccountId", "account_id", "accountId"))
        tokens = {key: fields[key] for key in _TOKEN_FIELDS if key in fields}
        tokens["account_id"] = workspace
        return {"type": "codex", "tokens": tokens}
    if obj.get("type") == "codex":
        # CPA and Cockpit Tools use flat credentials. Cockpit's portable
        # variant adds labels, while the official auth.json variant uses tokens.
        for key in _PORTABLE:
            item = obj.pop(key, None)
            if item is not None and (not isinstance(item, str) or len(item) > 512):
                raise _Rejected("json_unsupported")
        tags = obj.pop("tags", [])
        if (not isinstance(tags, list) or not all(isinstance(t, str) and len(t) <= 512 for t in tags)
                or obj.pop("use_siwc", False) is not False):
            raise _Rejected("json_unsupported")
    return obj


def _claims(token):
    # Do not verify a signature using a key or endpoint supplied by the file.
    # These unverified claims only rule out inconsistent token pairs.
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        raise _Rejected("json_invalid")
    header, body, _ = token.split(".")

    def part(segment):
        raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite)
        if not isinstance(value, dict):
            raise _Rejected("json_invalid")
        return value

    info, claims = part(header), part(body)
    if (info.get("alg") not in ("RS256", "ES256", "PS256", "EdDSA")
            or claims.get("iss") not in ("https://auth.openai.com", "https://auth.openai.com/")):
        raise _Rejected("json_unsupported")
    return claims


def _check_pair(tokens):
    identity, access = _claims(tokens["id_token"]), _claims(tokens["access_token"])

    def address(claims):
        # Match Codex's two supported email locations. A conflicting pair
        # cannot identify one subscription unambiguously.
        profile = claims.get("https://api.openai.com/profile", {})
        if not isinstance(profile, dict):
            raise _Rejected("json_invalid")
        emails = [obj["email"] for obj in (claims, profile) if obj.get("email") is not None]
        if not emails or not all(local._address("codex", value) for value in emails):
            raise _Rejected("identity_mismatch")
        if len({value.casefold() for value in emails}) != 1:
            raise _Rejected("identity_mismatch")
        return emails[0].casefold()

    email = address(identity)
    if email != address(access):
        raise _Rejected("identity_mismatch")
    contexts = [item.get("https://api.openai.com/auth", {}) for item in (identity, access)]
    if not all(isinstance(value, dict) for value in contexts):
        raise _Rejected("json_invalid")
    for key in ("chatgpt_account_id", "chatgpt_user_id", "chatgpt_plan_type"):
        values = [record[key] for record in contexts if record.get(key) is not None]
        if key == "chatgpt_account_id" and tokens.get("account_id"):
            if not contexts[1].get(key):
                raise _Rejected("identity_mismatch")
            values.append(tokens["account_id"])
        if any(not isinstance(v, str) or v != values[0] for v in values):
            raise _Rejected("identity_mismatch")
    return email


def _parse(payload):
    if not isinstance(payload, str):
        raise _Rejected("json_invalid")
    if len(payload) > LIMIT or len(payload.encode("utf-8")) > LIMIT:
        raise _Rejected("json_too_large")
    obj = _entry(json.loads(payload.removeprefix("\ufeff"), object_pairs_hook=_unique, parse_constant=_nonfinite))
    exported = "type" in obj
    mode = _alias(obj, ("auth_mode", "authMode"), "chatgpt")
    if (obj.pop("type", "codex") not in ("codex", "chatgpt") or mode not in ("chatgpt", "oauth")
            or any(obj.pop(k, None) not in (None, "") for k in
                   ("OPENAI_API_KEY", "openai_api_key", "agent_identity", "personal_access_token",
                    "bedrock_api_key", "bedrock_access_keys"))):
        raise _Rejected("json_unsupported")
    if mode == "oauth":
        # Cockpit's Codex account export is a much larger record than auth.json.
        # Take only the OAuth token set and its account identity. Never import a
        # route, provider options, quota, billing metadata or a second secret.
        if (not isinstance(obj.get("tokens"), dict) or any(k in obj for k in
                (_TOKEN_FIELDS - set(_ALIASES["account_id"])) | {"credentials"})
                or obj.get("api_provider_mode") not in (None, "openai_builtin")
                or any(obj.get(k) for k in ("account_password", "two_factor_secret", "api_base_url",
                                             "api_key", "session_token", "endpoint", "egress_proxy_url"))):
            raise _Rejected("json_unsupported")
        obj = {k: v for k, v in obj.items()
               if k in ("tokens", "account_id", "accountId", "last_refresh", "lastRefresh")}
    nested = "tokens" in obj or "credentials" in obj
    fields = _alias(obj, ("tokens", "credentials"), {})
    if not isinstance(fields, dict):
        raise _Rejected("json_unsupported")
    for key in _TOKEN_FIELDS:
        if key in obj:
            if key in fields or (nested and key not in _ALIASES["account_id"]):
                raise _Rejected("json_invalid")
            fields[key] = obj.pop(key)
    tokens = {name: _alias(fields, keys) for name, keys in _ALIASES.items()}
    # Recent official clients may record OAuth provenance. The document must
    # never choose an endpoint, login owner, client configuration or provider.
    provenance = fields.pop("oauth_provenance", None)
    if provenance is not None and (not isinstance(provenance, dict)
            or set(provenance) != {"issuer", "client_id"}
            or provenance["issuer"] not in ("https://auth.openai.com", "https://auth.openai.com/")
            or not isinstance(provenance["client_id"], str) or len(provenance["client_id"]) > 256):
        raise _Rejected("json_unsupported")
    owner = fields.pop("login_owner_id", None)
    if fields or owner is not None and (not isinstance(owner, str) or len(owner) > 256):
        raise _Rejected("json_unsupported")
    last = _alias(obj, ("last_refresh", "lastRefresh"))
    if any(key not in _METADATA or type(value) not in (str, bool, int, type(None))
           or isinstance(value, str) and len(value) > 512 for key, value in obj.items()):
        raise _Rejected("json_unsupported")
    if tokens["account_id"] == "":
        tokens["account_id"] = None
    for key, token in tokens.items():
        if key == "account_id":
            if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[\w-]{1,160}", token, re.ASCII)):
                raise _Rejected("json_invalid")
        elif exported and (token is None or isinstance(token, str) and not token.strip()):
            raise _Rejected("json_incomplete")
        elif not isinstance(token, str) or not 1 <= len(token) <= 65536:
            raise _Rejected("json_invalid")
    refresh = tokens["refresh_token"]
    if refresh.startswith("sk-") or not re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", refresh):
        raise _Rejected("json_invalid")
    auth = dict(auth_mode="chatgpt", OPENAI_API_KEY=None, tokens=tokens)
    if last not in (None, ""):
        if (not isinstance(last, str) or len(last) > 40 or "T" not in last
                or datetime.fromisoformat(last).tzinfo is None):
            raise _Rejected("json_invalid")
        auth["last_refresh"] = last
    return json.dumps(auth, separators=(",", ":")).encode("ascii"), _check_pair(tokens)


class _Profile:
    """Own only files created exclusively inside one newly allocated private home."""
    def __init__(self, state):
        self.state = state
        self.path = profiles._allocate(state)
        self.original = self.path.lstat()
        self.files = []
        self.keep = False
        if next(self.verify().iterdir(), None) is not None:
            raise _Rejected("invalid_profile")

    def _directory(self):
        path = profiles.profile_home(self.state, self.path.name)
        if not os.path.samestat(self.original, path.lstat()):
            raise _Rejected("invalid_profile")
        return path

    def verify(self):
        path = self._directory()
        for file in self.files:
            info = file.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise _Rejected("invalid_profile")
        return path

    def write(self, name, content):
        path = self.verify() / name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        self.files.append(path)
        try:
            with os.fdopen(fd, "wb", closefd=False) as file:
                file.write(content)
        finally:
            os.close(fd)

    def discard(self):
        # The official CLI may atomically replace auth.json while refreshing.
        # Unlink only our two names, never follow a link or recursively delete.
        if self.keep:
            return
        try:
            for file in reversed(self.files):
                for attempt in range(4):
                    self._directory()
                    try:
                        file.unlink(missing_ok=True)
                        break
                    except PermissionError:
                        if attempt == 3:
                            raise
                        time.sleep(0.08)
            self.files.clear()
            self._directory()
        except (OSError, profiles.CodexProfileError, _Rejected):
            raise _Rejected("cleanup_failed") from None
        try:
            self.path.rmdir()
        except OSError:
            pass  # CLI-created noncredential files can keep a directory nonempty.


def _preflight(db, expected):
    if expected and not db.execute(
            "SELECT 1 FROM local_accounts WHERE platform='codex' AND id=? AND address IS NOT NULL",
            (expected,)).fetchone():
        raise _Rejected("identity_mismatch")
    if local.profile_paused(db, expected):
        raise _Rejected("profile_paused")


def _bind(db, home, profile, expected, verified, cancelled):
    handle = profile.path.name
    with db:
        db.execute("BEGIN IMMEDIATE")
        _preflight(db, expected)
        if db.execute("""SELECT 1 FROM local_profiles WHERE profile=?
                         UNION ALL SELECT 1 FROM local_ag_profiles WHERE profile=?""",
                      (handle, handle)).fetchone():
            raise _Rejected("invalid_profile")
        db.execute("INSERT INTO local_profiles VALUES(?, NULL, ?)", (handle, expected))
        result = poll._accept(db, home, "codex", verified, int(time.time()), profile=handle, expected=expected)
        if not result.get("ok"):
            raise _Rejected(result.get("error"))
        if not result.get("count") or not result.get("verified"):
            raise _Rejected("no_limits")
        aid = result["id"]
        duplicate = any(p.get("id") == aid and p["profile"] != handle and not p.get("expected")
                        and p.get("platform", "codex") == "codex" and not p.get("error")
                        for p in local.profiles(db))
        if duplicate:
            db.execute("DELETE FROM local_profiles WHERE profile=?", (handle,))
        if cancelled and cancelled():
            raise _Rejected("cancelled")
        profile.verify()
    profile.keep = not duplicate
    return dict(ok=True, verified=True, platform="codex", id=aid, count=result["count"],
                existing=result["existing"])


def dispatch(home, state, payload: str, expected=None, *, cancelled=None) -> dict:
    """Import only user-supplied JSON. Never query or change the default Codex profile."""
    if not state:
        return dict(ok=False, error="desktop_only")
    if expected is not None and (not isinstance(expected, str) or not poll.ID.fullmatch(expected)):
        return dict(ok=False, error="invalid_argument")
    try:
        auth, email = _parse(payload)
    except _Rejected as exc:
        return dict(ok=False, error=exc.args[0])
    except (TypeError, ValueError, RecursionError, OverflowError):
        return dict(ok=False, error="json_invalid")
    try:
        if cancelled and cancelled():
            raise _Rejected("cancelled")
        home, state = Path(home), Path(state)
        try:
            profiles._state_root(state)
        except FileNotFoundError:
            profiles._state_root(state.parent)
            profiles._private_directory(state)
            profiles._state_root(state)
        with local.ledger(home, state, int(time.time())) as db:
            _preflight(db, expected)
            profile = None
            try:
                with poll._slot(db, "codex", expected) as granted:
                    if not granted:
                        raise _Rejected("refresh_in_progress")
                    profile = _Profile(state)
                    profile.write("config.toml", _CONFIG)
                    profile.write("auth.json", auth)
                    result, error = poll._read(home, "codex", profile=profile.verify(), limits=True)
                    if cancelled and cancelled():
                        raise _Rejected("cancelled")
                    if error:
                        raise _Rejected(error)
                    if not result or result.get("email", "").casefold() != email:
                        raise _Rejected("identity_mismatch")
                    if not result.get("windows"):
                        raise _Rejected("no_limits")
                # Release the query lease before committing any binding. A
                # failed lease cleanup must not produce a hidden login.
                return _bind(db, home, profile, expected, result, cancelled)
            finally:
                if profile is not None:
                    profile.discard()
    except _Rejected as exc:
        code = exc.args[0]
    except profiles.CodexProfileError:
        code = "invalid_profile"
    except KeyboardInterrupt:
        code = "cancelled"
    except Exception:
        code = "storage"
    return dict(ok=False, error=code if isinstance(code, str) and code in _ERRORS else "storage")
