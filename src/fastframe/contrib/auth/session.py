"""Server-side browser sessions.

Signing in creates a :class:`~fastframe.contrib.auth.access.UserSession`
row and gives the browser a random key in the session cookie. Every request
looks the key up, so a session ends the moment its row is gone: on logout,
:func:`delete_user_sessions` ("sign out everywhere", password changes),
deleting the user, or expiry.

Only ``sha256(key)`` is stored. The key has 256 bits of entropy, so a
salted or keyed hash adds nothing, and a leaked table can't be replayed as
cookies.

Every function here runs in the current database session
(``session_scope()`` or the request's session).
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any

# 14 days, matches common "remember me" session lifetimes.
DEFAULT_MAX_AGE = 60 * 60 * 24 * 14


def session_max_age() -> int:
    """``SESSION_COOKIE_AGE`` in seconds (default 14 days)."""
    from fastframe.conf import settings

    return int(getattr(settings, "SESSION_COOKIE_AGE", DEFAULT_MAX_AGE))


def hash_session_key(key: str) -> str:
    """The stored form of a session key."""
    return hashlib.sha256(key.encode()).hexdigest()


def _model() -> Any:
    from .access import UserSession

    return UserSession


def create_session(user_id: Any, *, max_age: int | None = None) -> str:
    """Start a session for ``user_id`` and return its cookie key.

    Also deletes expired sessions, so the table doesn't grow without bound.
    """
    user_session = _model()
    now = int(time.time())
    user_session.objects.filter(expires_at__lt=now).delete()
    key = secrets.token_urlsafe(32)
    user_session.objects.create(
        key_hash=hash_session_key(key),
        user_id=user_id,
        expires_at=now + (session_max_age() if max_age is None else max_age),
    )
    return key


def get_session_user_id(key: str | None) -> Any | None:
    """The user id of the live session ``key`` belongs to, else ``None``."""
    if not key or len(key) > 128:
        return None
    row = _model().objects.filter(key_hash=hash_session_key(key)).first()
    if row is None or row.expires_at < time.time():
        return None
    return row.user_id


def delete_session(key: str | None) -> None:
    """End the session ``key`` belongs to (logout). Unknown keys are ignored."""
    if key and len(key) <= 128:
        _model().objects.filter(key_hash=hash_session_key(key)).delete()


def delete_user_sessions(user_id: Any, *, keep: str | None = None) -> None:
    """End every session of ``user_id``, except the one keyed ``keep``."""
    rows = _model().objects.filter(user_id=user_id)
    if keep:
        rows = rows.exclude(key_hash=hash_session_key(keep))
    rows.delete()


__all__ = [
    "DEFAULT_MAX_AGE",
    "session_max_age",
    "hash_session_key",
    "create_session",
    "get_session_user_id",
    "delete_session",
    "delete_user_sessions",
]
