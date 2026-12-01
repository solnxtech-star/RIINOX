"""
Sign-in sessions, kept in the cache (Redis in production), never in the database.

A session is one sign-in on one device. It lives under three keys:

    auth:session:{sid}        the record: user, device, IP, created, the fingerprint
                              of the current refresh token and of the previous one.
                              Kept only a little longer than the activity key (renewed
                              with it), never past the session's absolute maximum age:
                              an idle-expired session leaves nothing behind for long.
    auth:session:{sid}:seen   last activity. Expires after the idle timeout, and is
                              renewed (at most once a minute) by every request, so
                              a session idle for SESSION_IDLE_TIMEOUT_MINUTES ends.
    auth:session:{sid}:grace  the pair handed to a second tab refreshing at the same
                              moment, encrypted, kept for SESSION_REFRESH_GRACE_SECONDS.
    auth:user:{uid}:sessions  the user's session ids (log out everywhere, device list);
                              ended sessions are pruned at each sign-in.

Activity has its own key so that a request can never overwrite a refresh that is
rotating the record at the same moment.

Refresh rotation, per session, under a short lock:
* the current refresh token: a new pair is minted, the old one becomes "previous";
* the previous one within SESSION_REFRESH_GRACE_SECONDS (two tabs refreshing at
  once): the same new pair again, kept encrypted for those seconds;
* anything else: a retired token was replayed, which means it was copied. The
  session ends on every device holding it and the user is emailed.

Only fingerprints (HMAC with SECRET_KEY) of refresh tokens are stored: a copy of
the store gives nobody a usable token.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings

from core.applications.users.session_tokens import REFRESH_ID_CLAIM
from core.applications.users.session_tokens import SESSION_CLAIM
from core.applications.users.session_tokens import SessionAccessToken
from core.applications.users.session_tokens import SessionRefreshToken
from core.helper.fields import _decrypt
from core.helper.fields import _encrypt

logger = logging.getLogger(__name__)

__all__ = [
    "SessionEnded",
    "SessionTokens",
    "end_session",
    "end_session_of_refresh_token",
    "list_sessions",
    "refresh_session",
    "revoke_all_sessions",
    "session_is_alive",
    "start_session",
    "touch_session",
]

_PREFIX = "auth:session:"
_USER_PREFIX = "auth:user:"


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def _idle() -> int:
    return int(getattr(settings, "SESSION_IDLE_TIMEOUT_MINUTES", 20)) * 60


def _grace() -> int:
    return int(getattr(settings, "SESSION_REFRESH_GRACE_SECONDS", 30))


def _touch_every() -> int:
    return int(getattr(settings, "SESSION_TOUCH_INTERVAL_SECONDS", 60))


def _max_age() -> int:
    return int(api_settings.REFRESH_TOKEN_LIFETIME.total_seconds())


# --------------------------------------------------------------------------- #
# Errors and results
# --------------------------------------------------------------------------- #
class SessionEnded(AuthenticationFailed):
    """401: the session is gone (signed out, idle too long, or revoked)."""

    default_detail = "Your session has ended. Please sign in again."
    default_code = "SESSION_ENDED"


class SessionBusy(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Your session is being updated. Try again."
    default_code = "SESSION_BUSY"


@dataclass(frozen=True, slots=True)
class SessionTokens:
    access: str
    refresh: str
    session_id: str


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #
def _key(sid: str) -> str:
    return f"{_PREFIX}{sid}"


def _seen_key(sid: str) -> str:
    return f"{_PREFIX}{sid}:seen"


def _grace_key(sid: str) -> str:
    return f"{_PREFIX}{sid}:grace"


def _record_ttl(expires_at: float) -> int:
    """
    How long the record is kept from now: just past the activity key (idle timeout + the touch
    interval + a minute of slack), and never past the session's absolute end. A live session
    renews it with its activity; a dead one is gone within minutes instead of up to 30 days.
    """
    return int(min(expires_at - time.time(), _idle() + _touch_every() + 60))


def _user_key(user_id: Any) -> str:
    return f"{_USER_PREFIX}{user_id}:sessions"


def _fingerprint(value: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"refresh:{value}".encode(), hashlib.sha256).hexdigest()


@contextmanager
def _locked(name: str, *, hold: int = 5, wait: float = 3.0):
    """A short cross-process lock (SET NX in Redis) so rotations of one session run one at a time."""
    key, owner = f"auth:lock:{name}", secrets.token_hex(8)
    deadline = time.monotonic() + wait
    while not cache.add(key, owner, hold):
        if time.monotonic() > deadline:
            raise SessionBusy
        time.sleep(0.02)
    try:
        yield
    finally:
        if cache.get(key) == owner:
            cache.delete(key)


def _save(record: dict[str, Any]) -> None:
    ttl = _record_ttl(record["expires_at"])
    if ttl > 0:
        cache.set(_key(record["sid"]), record, ttl)


def _index(user_id: Any, *, add: str | None = None, remove: set[str] | None = None) -> list[str]:
    with _locked(f"user:{user_id}"):
        sids = [sid for sid in cache.get(_user_key(user_id), []) if not remove or sid not in remove]
        if add:
            # Prune sessions that have ended (no activity key), so the index doesn't grow with
            # every sign-in forever. One MGET for all of them.
            alive = cache.get_many([_seen_key(sid) for sid in sids])
            sids = [sid for sid in sids if _seen_key(sid) in alive]
            if add not in sids:
                sids.append(add)
        if sids:
            cache.set(_user_key(user_id), sids, _max_age())
        else:
            cache.delete(_user_key(user_id))
        return sids


def _client(request: Any) -> dict[str, str]:
    if request is None:
        return {"ip": "", "user_agent": ""}
    from core.applications.notification.audit.context import get_client_ip

    return {
        "ip": get_client_ip(request) or "",
        "user_agent": (request.headers.get("user-agent") or "")[:200],
    }


# --------------------------------------------------------------------------- #
# Tokens
# --------------------------------------------------------------------------- #
def _mint(user: Any, sid: str, rid: str, expires_at: float) -> SessionTokens:
    from datetime import datetime
    from datetime import timezone as dt_timezone

    refresh = SessionRefreshToken.for_user(user)
    refresh[SESSION_CLAIM] = sid
    refresh[REFRESH_ID_CLAIM] = rid
    refresh.set_exp(from_time=datetime.fromtimestamp(expires_at, dt_timezone.utc), lifetime=timedelta(0))

    access = SessionAccessToken.for_user(user)
    access[SESSION_CLAIM] = sid
    if access["exp"] > expires_at:  # never outlive the session
        access.set_exp(from_time=datetime.fromtimestamp(expires_at, dt_timezone.utc), lifetime=timedelta(0))
    return SessionTokens(access=str(access), refresh=str(refresh), session_id=sid)


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #
def start_session(user: Any, request: Any = None) -> SessionTokens:
    """Sign `user` in on this device: a new session and its first token pair."""
    sid, rid = secrets.token_urlsafe(18), secrets.token_urlsafe(32)
    now = time.time()
    record = {
        "sid": sid,
        "user_id": str(user.pk),
        "created_at": now,
        "expires_at": now + _max_age(),
        "current": _fingerprint(rid),
        "previous": None,
        "rotated_at": None,
        "grace": None,
        **_client(request),
    }
    _save(record)
    cache.set(_seen_key(sid), now, _idle())
    _index(user.pk, add=sid)
    return _mint(user, sid, rid, record["expires_at"])


def refresh_session(raw_refresh: str, request: Any = None) -> SessionTokens:
    """Exchange a refresh token for a new pair (see the module docstring for the rules)."""
    try:
        token = SessionRefreshToken(raw_refresh)
    except TokenError as exc:
        raise SessionEnded from exc
    sid, rid = token.get(SESSION_CLAIM), token.get(REFRESH_ID_CLAIM)
    user_id = str(token.get(api_settings.USER_ID_CLAIM))
    if not sid or not rid:
        raise SessionEnded  # a token from before sessions existed: sign in again

    with _locked(f"session:{sid}"):
        record = cache.get(_key(sid))
        if record is None or cache.get(_seen_key(sid)) is None or record["user_id"] != user_id:
            end_session(sid, user_id)
            raise SessionEnded

        user = _active_user(user_id)
        if user is None:
            end_session(sid, user_id)
            raise SessionEnded

        presented, now = _fingerprint(rid), time.time()
        if hmac.compare_digest(presented, record["current"]):
            new_rid = secrets.token_urlsafe(32)
            tokens = _mint(user, sid, new_rid, record["expires_at"])
            record.update(
                previous=record["current"],
                current=_fingerprint(new_rid),
                rotated_at=now,
                grace=None,  # now in its own key below
            )
            _save(record)
            cache.set(_grace_key(sid), _encrypt(json.dumps([tokens.access, tokens.refresh])), _grace())
            cache.set(_seen_key(sid), now, _idle())
            return tokens

        # Sessions rotated before this change keep the pair inside the record.
        grace = cache.get(_grace_key(sid)) or record.get("grace")
        if (
            record["previous"]
            and hmac.compare_digest(presented, record["previous"])
            and record["rotated_at"]
            and now - record["rotated_at"] <= _grace()
            and grace
        ):
            access, refresh = json.loads(_decrypt(grace))  # the other tab's pair
            return SessionTokens(access=access, refresh=refresh, session_id=sid)

    # A retired refresh token came back: someone holds a copy. End it everywhere.
    logger.warning("auth.refresh_token_reuse session=%s user=%s", sid, user_id)
    end_session(sid, user_id)
    _notify_reuse(user_id, record)
    raise SessionEnded("For your safety we signed this device out. Please sign in again.", code="SESSION_REVOKED")


def touch_session(sid: str | None, user_id: Any) -> bool:
    """Called on every authenticated request: is the session alive? Renews idle time at most once a minute."""
    if not sid:
        return False
    # One round trip (MGET) instead of two: this runs on every authenticated request.
    found = cache.get_many([_seen_key(sid), _key(sid)])
    seen, record = found.get(_seen_key(sid)), found.get(_key(sid))
    if seen is None:
        return False
    if record is None or record["user_id"] != str(user_id):
        return False
    now = time.time()
    if now - seen >= _touch_every():
        cache.set(_seen_key(sid), now, _idle())
        ttl = _record_ttl(record["expires_at"])
        if ttl > 0:
            cache.touch(_key(sid), ttl)  # the record lives as long as the session is active
    return True


def session_is_alive(sid: str | None, user_id: Any) -> bool:
    """Like touch_session but never renews (for token verification)."""
    if not sid:
        return False
    found = cache.get_many([_seen_key(sid), _key(sid)])
    record = found.get(_key(sid))
    return found.get(_seen_key(sid)) is not None and record is not None and record["user_id"] == str(user_id)


def end_session(sid: str, user_id: Any) -> None:
    cache.delete_many([_key(sid), _seen_key(sid), _grace_key(sid)])
    _index(user_id, remove={sid})


def end_session_of_refresh_token(user: Any, raw_refresh: str) -> None:
    """Log out the device holding `raw_refresh`. It must be one of the user's own sessions."""
    try:
        token = SessionRefreshToken(raw_refresh, verify=False)
        token.verify_token_type()
    except TokenError as exc:
        raise SessionEnded("This refresh token isn't valid.") from exc
    if str(token.get(api_settings.USER_ID_CLAIM)) != str(user.pk):
        from core.helper.custom_exceptions import CustomError

        raise CustomError.BadRequest({"refresh": "This refresh token belongs to another account."})
    sid = token.get(SESSION_CLAIM)
    if sid:
        end_session(sid, user.pk)


def revoke_all_sessions(user: Any) -> int:
    """Log the user out everywhere (logout-all, password change or reset). Returns how many ended."""
    sids = cache.get(_user_key(user.pk), [])
    for sid in sids:
        cache.delete_many([_key(sid), _seen_key(sid), _grace_key(sid)])
    cache.delete(_user_key(user.pk))
    return len(sids)


def list_sessions(user: Any, *, current_sid: str | None = None) -> list[dict[str, Any]]:
    """The user's signed-in devices, newest activity first. Drops ended sessions from the index."""
    alive, dead = [], set()
    for sid in cache.get(_user_key(user.pk), []):
        record, seen = cache.get(_key(sid)), cache.get(_seen_key(sid))
        if record is None or seen is None:
            dead.add(sid)
            continue
        alive.append({
            "id": sid,
            "current": sid == current_sid,
            "ip": record.get("ip", ""),
            "user_agent": record.get("user_agent", ""),
            "signed_in_at": record["created_at"],
            "last_active_at": seen,
        })
    if dead:
        _index(user.pk, remove=dead)
    return sorted(alive, key=lambda s: s["last_active_at"], reverse=True)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _active_user(user_id: str):
    from core.applications.users.models import User

    return User.objects.filter(pk=user_id, is_active=True).first()


def _notify_reuse(user_id: str, record: dict[str, Any] | None) -> None:
    """
    Email the user that a device was signed out for a replayed token (best effort).

    Sent right away, not on commit: the request that detects the reuse ends in a 401,
    which rolls its transaction back and would silently drop an on-commit email.
    """
    from django.core.mail import send_mail

    from core.applications.users.models import User

    def _send() -> None:
        user = User.objects.filter(pk=user_id).first()
        if user is None or not user.email:
            return
        device = (record or {}).get("user_agent") or "a device"
        try:
            send_mail(
                "We signed a device out of your RIINOX account",
                (
                    f"Hi {user.name or user.email},\n\n"
                    f"Someone tried to reuse an old sign-in from {device}, so we signed that device out to "
                    "protect your account. If this was you, just sign in again.\n\n"
                    "If it wasn't, change your password now: that signs you out everywhere.\n"
                ),
                None,
                [user.email],
                fail_silently=True,
            )
        except Exception:  # never let a notice break the response
            logger.exception("auth.reuse_notice_failed user=%s", user_id)

    _send()
