"""Import one explicitly supplied Antigravity grant, or reserve one email.

No file discovery or login export. Only the refresh token and an optional
client-family hint cross the grant boundary. Only verified CLI observations
can create a profile binding or a quota reading.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import re
import time

import quota_clients
import quota_codex_profiles as profiles
import quota_local as local
import quota_poll as poll
import quota_signup as signup
from quota_agy_cli import AgyQuotaError


PLATFORM = "antigravity"
LIMIT = 256 * 1024
_REFRESH = re.compile(r"1//[A-Za-z0-9._~-]{13,8189}")
_CLIENTS = {"antigravity_unified": True, "antigravity_enterprise": False}
# CLIProxyAPI's oauth_client is a different namespace from Cockpit's
# oauth_client_key. In particular, "enterprise" means unified in CPA.
_CPA_CLIENTS = {"unified": True, "enterprise": True, "gcp": True, "consumer": False, "legacy": False}
_SUB_HEADER = {"type", "version", "exported_at", "accounts", "proxies", "skipped_shadows"}
_FOREIGN = frozenset("""
    tokens accounts chatgptaccountid openaiapikey geminiapikey googleapikey apikey
    oauthtype clientid clientsecret oauthclientid oauthclientsecret serviceaccount
    privatekey privatekeyid privatekeyfile authorizeduser geminicli
    baseurl apibase apibaseurl apiurl upstream upstreamurl endpoint endpointurl serviceurl
    custombaseurl customendpoint tokenurl tokenuri authurl authuri oauthurl
    oauthendpoint tokenendpoint route customroute headers customheaders
""".split())
_MAILBOX = re.compile(r"[a-z0-9_%+-]+(?:\.[a-z0-9_%+-]+)*")
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ERRORS = frozenset("""
    agy_invalid_token agy_invalid_grant agy_ambiguous agy_pending_only agy_json_unsupported
    json_invalid json_multiple json_too_large desktop_only invalid_argument identity_mismatch
    account_changed profile_paused refresh_in_progress storage invalid_profile isolation_failed
    cleanup_failed unsupported_cli request_failed timeout unavailable protocol no_account
    unverified cancelled
""".split())


class _Rejected(Exception):
    pass


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _Rejected("json_invalid")
    return obj


def _nonfinite(_):
    raise _Rejected("json_invalid")


def _fields(objects, *aliases):
    for obj in objects:
        keys = [key for key in aliases if key in obj]
        if len(keys) > 1:
            raise _Rejected("agy_ambiguous")
        if keys:
            yield obj[keys[0]]


def _one(values):
    distinct = set(values)
    if len(distinct) > 1:
        raise _Rejected("agy_ambiguous")
    return next(iter(distinct), None)


def _email(value):
    if not isinstance(value, str) or not value.isascii() or not value.isprintable():
        raise _Rejected("identity_mismatch")
    email = value.strip().lower()
    user, _, domain = email.partition("@")
    if (not 1 <= len(user) <= 64 or not _MAILBOX.fullmatch(user)
            or len(domain) > 100 or "." not in domain
            or not all(_DOMAIN.fullmatch(part) for part in domain.split("."))):
        raise _Rejected("identity_mismatch")
    return email


def _flags(objects):
    modes = []
    for key in _fields(objects, "oauth_client_key", "oauthClientKey"):
        if key is not None:
            if not isinstance(key, str) or key not in _CLIENTS:
                raise _Rejected("agy_json_unsupported")
            modes.append(_CLIENTS[key])
    for client in _fields(objects, "oauth_client", "oauthClient"):
        if not isinstance(client, str) or client.strip().lower() not in _CPA_CLIENTS:
            raise _Rejected("agy_json_unsupported")
        modes.append(_CPA_CLIENTS[client.strip().lower()])
    for hint in _fields(objects, "unified"):
        if type(hint) is not bool:
            raise _Rejected("agy_json_unsupported")
        modes.append(hint)
    pending = []
    for flag in _fields(objects, "pending_oauth", "pendingOAuth"):
        if type(flag) is not bool:
            raise _Rejected("agy_json_unsupported")
        pending.append(flag)
    for status in _fields(objects, "authorization_status", "authorizationStatus"):
        if not isinstance(status, str):
            raise _Rejected("agy_json_unsupported")
        pending.append(status.strip().lower() in ("pending", "pending_oauth"))
    return _one(modes), _one(pending)


def _single(items):
    if isinstance(items, list) and len(items) > 1:
        raise _Rejected("json_multiple")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise _Rejected("agy_json_unsupported")
    return items[0]


def _record(root):
    """Unwrap only a single account. Ignore the export's proxy inventory."""
    if isinstance(root, list):
        root = _single(root)
    if not isinstance(root, dict):
        raise _Rejected("agy_json_unsupported")
    if "data" in root:
        if (not root.keys() <= {"data", "code", "message", "skip_default_group_bind"}
                or type(root.get("code", 0)) is not int or root.get("code", 0) != 0
                or not isinstance(root["data"], dict) or "accounts" not in root["data"]):
            raise _Rejected("agy_json_unsupported")
        root = root["data"]
    if "accounts" in root:
        if (not root.keys() <= _SUB_HEADER
                or root.get("type", "") not in ("", "sub2api-data", "sub2api-bundle")
                or type(root.get("version", 0)) is not int or root.get("version", 0) not in (0, 1)):
            raise _Rejected("agy_json_unsupported")
        sub = len(root) > 1
        root = _single(root["accounts"])
        if sub and "credentials" not in root:
            raise _Rejected("agy_json_unsupported")
    return root


def _objects(root):
    # Only the exact Antigravity OAuth account type makes Sub2API credentials
    # eligible. A Gemini CLI or custom provider may carry a similar grant.
    sub = "credentials" in root
    if sub and (root.get("platform") != PLATFORM or root.get("type") != "oauth" or "token" in root):
        raise _Rejected("agy_json_unsupported")
    nested = root["credentials"] if sub else root.get("token", {})
    if not sub and nested is None and _flags((root,))[1]:
        nested = {}  # A pending export may explicitly lack a token object.
    if not isinstance(nested, dict):
        raise _Rejected("agy_invalid_token")
    if "credentials" in nested or "token" in nested:
        raise _Rejected("agy_json_unsupported")
    objects = root, nested
    tagged = any(obj.get(key) in (PLATFORM, "agy") for obj in objects for key in ("platform", "provider", "type"))
    for obj in objects:
        if (any(key.replace("_", "").replace("-", "").lower() in _FOREIGN for key in obj)
                or obj.get("platform", PLATFORM) not in (PLATFORM, "agy")
                or obj.get("provider", PLATFORM) not in (PLATFORM, "agy", "google")
                or obj.get("type", PLATFORM) not in (PLATFORM, "agy", "oauth")
                or any(obj.get(k, "oauth") != "oauth" for k in ("auth_mode", "authMode", "auth_type", "authType"))
                or any(obj.get(k) not in (None, "", "Bearer", "bearer") for k in ("token_type", "tokenType"))
                or not tagged and (obj.get("provider") == "google" or obj.get("type") == "oauth"
                                   or "expiry_date" in obj or "expiryDate" in obj)):
            raise _Rejected("agy_json_unsupported")
    return objects


def _parse(payload):
    if not isinstance(payload, str):
        raise _Rejected("json_invalid")
    if len(payload) > LIMIT or len(payload.encode("utf-8")) > LIMIT:
        raise _Rejected("json_too_large")
    text = payload.removeprefix("\ufeff").strip()
    if text.startswith("1//"):
        if not _REFRESH.fullmatch(text):
            raise _Rejected("agy_invalid_token")
        return text, None, None
    root = _record(json.loads(text, object_pairs_hook=_unique, parse_constant=_nonfinite))
    objects = _objects(root)
    email = _one(_email(v) for v in _fields(objects, "email", "account_email", "accountEmail"))
    unified, pending = _flags(objects)
    refresh = []
    for value in _fields(objects, "refresh_token", "refreshToken"):
        # Empty placeholders are only valid in an explicit pending record.
        if pending and value in (None, ""):
            continue
        if not isinstance(value, str) or not _REFRESH.fullmatch(value):
            raise _Rejected("agy_invalid_token")
        refresh.append(value)
    token = _one(refresh)
    # An incomplete login export must not silently become an email-only
    # reservation. Pending Cockpit records can include empty placeholders.
    if pending or not token:
        access = any(obj.get(k) not in (None, "") for obj in objects
                     for k in ("access_token", "accessToken", "id_token", "idToken"))
        if access or (not pending and "type" in root):
            raise _Rejected("agy_invalid_token")
    if "credentials" in root and not pending and not {"refresh_token", "refreshToken"}.intersection(objects[1]):
        raise _Rejected("agy_invalid_token")
    if pending or not token:
        if not email:
            raise _Rejected("agy_pending_only" if pending else "agy_json_unsupported")
        return None, email, None
    return token, email, unified


def _reserve(db, email):
    user, domain = email.split("@")
    label = user[:min(3, max(1, len(user)-1))] + "***@" + domain
    entry = (local._address(PLATFORM, email), label)
    row, = signup._reserve(db, PLATFORM, [entry], int(time.time()))["entries"]
    if row["status"] not in ("added", "existing") or not poll.ID.fullmatch(row["id"]):
        raise _Rejected("agy_ambiguous")
    return dict(ok=True, platform=PLATFORM, verified=False, pending=True, id=row["id"],
                count=0, existing=row["status"] == "existing")


def _target(db, expected, email):
    address = local._address(PLATFORM, email) if email else None
    if expected:
        row = db.execute("SELECT address FROM local_accounts WHERE platform=? AND id=?",
                         (PLATFORM, expected)).fetchone()
        if not row or not row[0]:
            raise _Rejected("identity_mismatch")
        if address and address != row[0]:
            raise _Rejected("account_changed")
    if address:
        matches = db.execute("SELECT id FROM local_accounts WHERE platform=? AND address=?",
                             (PLATFORM, address)).fetchall()
        if len(matches) > 1:
            raise _Rejected("agy_ambiguous")
        if matches:
            expected = matches[0][0]
    if local.profile_paused(db, expected):
        raise _Rejected("profile_paused")


def _bind(db, home, state, grant, expected, claimed):
    directory = grant.directory
    if (not isinstance(directory, Path) or directory.parent != state / "agy-profiles"
            or not poll.ID.fullmatch(directory.name)):
        raise _Rejected("invalid_profile")
    handle = directory.name
    account = grant.account
    if not isinstance(account, dict) or not account.get("email"):
        raise _Rejected("unverified")
    email = _email(account["email"])
    if claimed and email != claimed:
        raise _Rejected("identity_mismatch")
    windows = account.get("windows")
    if not isinstance(windows, list) or not all(isinstance(w, dict) for w in windows):
        raise _Rejected("protocol")
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Recheck both the intended target and the CLI identity after the
        # network round trip. Failed checks roll back pending-account changes.
        _target(db, expected, email)
        if db.execute("""SELECT 1 FROM local_profiles WHERE profile=?
                         UNION ALL SELECT 1 FROM local_ag_profiles WHERE profile=?""",
                      (handle, handle)).fetchone():
            raise _Rejected("invalid_profile")
        joined = local.identify(db, PLATFORM, email, None, expected=expected)
        if not joined or not poll.ID.fullmatch(joined["id"]):
            raise _Rejected("identity_mismatch")
        aid = joined["id"]
        if local.profile_paused(db, aid):
            raise _Rejected("profile_paused")
        # Preserve every prior grant. A usable connection needs no additional
        # stored copy; a failed one may be superseded without deleting it.
        duplicate = any(p.get("platform") == PLATFORM and p.get("id") == aid and not p.get("error")
                        for p in local.profiles(db))
        db.execute("INSERT INTO local_ag_profiles(profile,account) VALUES(?,?)", (handle, aid))
        observed = dict(email=email, plan=None, windows=windows)
        accepted = poll._accept(db, home, PLATFORM, observed, int(time.time()), expected=aid,
                                profile=handle, pending=True)
        if not accepted.get("ok") or accepted.get("id") != aid or not accepted.get("verified"):
            raise _Rejected(accepted.get("error") or "unverified")
        if duplicate:
            db.execute("DELETE FROM local_ag_profiles WHERE profile=?", (handle,))
        grant.verify()
    if not duplicate:
        grant.keep()
    reply = dict(ok=True, platform=PLATFORM, verified=True, id=aid, count=accepted["count"],
                 existing=joined["existing"])
    if not reply["count"]:
        reply["warning"] = "no_limits"
    return reply


def dispatch(home, state, payload: str, expected=None) -> dict:
    if not state:
        return dict(ok=False, error="desktop_only")
    if expected is not None and (not isinstance(expected, str) or not poll.ID.fullmatch(expected)):
        return dict(ok=False, error="invalid_argument")
    try:
        token, email, unified = _parse(payload)
    except _Rejected as exc:
        return dict(ok=False, error=exc.args[0])
    except (TypeError, ValueError, OverflowError, RecursionError):
        return dict(ok=False, error="json_invalid")
    if not token and expected:
        return dict(ok=False, error="agy_pending_only")
    try:
        home, state = Path(home), Path(state)
        try:
            profiles._state_root(state)
        except FileNotFoundError:
            profiles._state_root(state.parent)
            profiles._private_directory(state)
            profiles._state_root(state)
        with local.ledger(home, state, int(time.time())) as db:
            if not token:
                return _reserve(db, email)
            _target(db, expected, email)
            exe = quota_clients.executable(PLATFORM, home)
            if not exe:
                raise _Rejected("unavailable")
            from quota_agy_grant import import_grant
            with ExitStack() as scopes:
                # Never hold the SQLite writer lock during CLI verification.
                with poll._slot(db, PLATFORM, expected) as granted:
                    if not granted:
                        raise _Rejected("refresh_in_progress")
                    grant = scopes.enter_context(import_grant(exe, state, token, unified))
                return _bind(db, home, state, grant, expected, email)
    except _Rejected as exc:
        code = exc.args[0]
    except AgyQuotaError as exc:
        code = "agy_invalid_grant" if exc.code == "invalid_grant" else exc.code
    except profiles.CodexProfileError:
        code = "invalid_profile"
    except Exception:
        code = "storage"
    return dict(ok=False, error=code if isinstance(code, str) and code in _ERRORS else "storage")
