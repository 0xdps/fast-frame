"""A small in-memory rate limiter, used to blunt brute-forcing on the
login/token endpoints (``/api/admin/login``, ``/api/auth/login``,
``/api/auth/token``).

Single-process, in-memory only — state isn't shared across worker
processes or instances. That's an intentional, documented limitation (see
``docs/ADMIN_SECURITY_WARNING.md``): this is meant to blunt naive scripted
attacks against a single dev/small deployment, not to be a production-grade
distributed rate limiter. Swap in a Redis- or database-backed
:class:`RateLimiter` subclass for multi-process deployments.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import Request

#: Identifiers (usernames) are truncated to this many characters in keys,
#: so an attacker can't spend memory on huge usernames.
MAX_IDENTIFIER_LENGTH = 150


@dataclass
class _Bucket:
    attempts: deque[float] = field(default_factory=deque)
    locked_until: float = 0.0


class RateLimiter:
    """Sliding-window limiter: at most ``max_attempts`` per ``window_seconds``.

    Exceeding the limit starts a ``lockout_seconds`` cooldown during which
    every call to :meth:`hit` keeps returning "blocked", even after the
    original window has rolled off — a few more failed attempts right at
    the edge of the window don't quietly restart a fresh, shorter window.

    Memory is bounded: at most ``max_keys`` buckets are kept. When full,
    buckets with nothing left to remember (no attempts in the window, no
    lockout) are dropped first, then the least recently used.
    """

    def __init__(
        self,
        *,
        max_attempts: int,
        window_seconds: float,
        lockout_seconds: float,
        max_keys: int = 10_000,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self.max_keys = max(1, max_keys)
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = Lock()

    def __len__(self) -> int:
        return len(self._buckets)

    def _is_stale(self, bucket: _Bucket, now: float) -> bool:
        if bucket.locked_until > now:
            return False
        return not bucket.attempts or bucket.attempts[-1] < now - self.window_seconds

    def _make_room(self, now: float) -> None:
        if len(self._buckets) < self.max_keys:
            return
        for key in [k for k, b in self._buckets.items() if self._is_stale(b, now)]:
            del self._buckets[key]
        while len(self._buckets) >= self.max_keys:
            self._buckets.popitem(last=False)

    def is_blocked(self, key: str) -> tuple[bool, float]:
        """Return ``(blocked, retry_after_seconds)`` for ``key`` without recording a hit."""
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is not None and bucket.locked_until > now:
                return True, bucket.locked_until - now
            return False, 0.0

    def hit(self, key: str) -> tuple[bool, float]:
        """Record an attempt for ``key``; return ``(blocked, retry_after_seconds)``.

        Call this once per attempt; on success call :meth:`reset` or
        :meth:`forgive`, so a genuine user isn't punished for earlier typos.
        """
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                self._make_room(now)
                bucket = self._buckets[key] = _Bucket()
            else:
                self._buckets.move_to_end(key)
            if bucket.locked_until > now:
                return True, bucket.locked_until - now

            window_start = now - self.window_seconds
            while bucket.attempts and bucket.attempts[0] < window_start:
                bucket.attempts.popleft()
            bucket.attempts.append(now)

            if len(bucket.attempts) > self.max_attempts:
                bucket.locked_until = now + self.lockout_seconds
                bucket.attempts.clear()
                return True, self.lockout_seconds
            return False, 0.0

    def forgive(self, key: str) -> None:
        """Un-count the most recent attempt for ``key`` (it succeeded).

        Unlike :meth:`reset`, earlier failures still count, and a lockout
        stays in place.
        """
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is not None and bucket.attempts:
                bucket.attempts.pop()

    def reset(self, key: str) -> None:
        """Clear any recorded attempts/lockout for ``key`` (call on success)."""
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        """Drop all recorded state for every key."""
        with self._lock:
            self._buckets.clear()


_limiters: dict[str, RateLimiter] = {}
_limiters_lock = Lock()

#: Limiter name -> (max-attempts setting, its default). All share the
#: window, lockout and max-keys settings.
_LOGIN_LIMITERS = {
    # One client guessing one account's password.
    "login": ("RATE_LIMIT_LOGIN_MAX_ATTEMPTS", 5),
    # One client trying many usernames (password spraying).
    "login_ip": ("RATE_LIMIT_LOGIN_IP_MAX_ATTEMPTS", 30),
    # Many clients guessing one account's password.
    "login_username": ("RATE_LIMIT_LOGIN_USERNAME_MAX_ATTEMPTS", 20),
}


def _get_limiter(name: str) -> RateLimiter:
    with _limiters_lock:
        limiter = _limiters.get(name)
        if limiter is None:
            from fastframe.conf import settings

            attempts_setting, default = _LOGIN_LIMITERS[name]
            limiter = RateLimiter(
                max_attempts=int(getattr(settings, attempts_setting, default)),
                window_seconds=float(getattr(settings, "RATE_LIMIT_LOGIN_WINDOW_SECONDS", 60)),
                lockout_seconds=float(getattr(settings, "RATE_LIMIT_LOGIN_LOCKOUT_SECONDS", 300)),
                max_keys=int(getattr(settings, "RATE_LIMIT_MAX_KEYS", 10_000)),
            )
            _limiters[name] = limiter
        return limiter


def get_login_rate_limiter() -> RateLimiter:
    """The shared per-(IP, username) limiter for login/token endpoints.

    Built once per process (from whatever ``RATE_LIMIT_LOGIN_*`` settings
    are active at first use) and cached — call :func:`reset_rate_limiters`
    after changing those settings (mainly relevant in tests) to pick up
    new thresholds.
    """
    return _get_limiter("login")


def reset_rate_limiters() -> None:
    """Drop every cached limiter (and its state). Mainly for tests."""
    with _limiters_lock:
        _limiters.clear()


def _normalize_identifier(identifier: str) -> str:
    return (identifier or "").strip().lower()[:MAX_IDENTIFIER_LENGTH]


def rate_limit_key(request_ip: str | None, identifier: str) -> str:
    """Key for the per-(IP, identifier) bucket."""
    return f"{request_ip or 'unknown'}:{_normalize_identifier(identifier)}"


def _login_keys(request: Request, identifier: str) -> dict[str, str]:
    client_ip = (request.client.host if request.client else None) or "unknown"
    return {
        "login": rate_limit_key(client_ip, identifier),
        "login_ip": client_ip,
        "login_username": _normalize_identifier(identifier),
    }


def _enabled() -> bool:
    from fastframe.conf import settings

    return bool(getattr(settings, "RATE_LIMIT_LOGIN_ENABLED", True))


def enforce_login_rate_limit(request: Request, identifier: str) -> None:
    """Raise ``HTTPException(429)`` if this attempt is over any login limit,
    otherwise record it. Call at the very top of a login/token-obtain
    handler, before checking credentials, then call
    :func:`record_login_success` if credentials turn out to be valid.

    Three buckets are counted, each with its own limit: the (IP, username)
    pair, the IP alone (spraying many usernames), and the username alone
    (many IPs on one account). A request blocked by one bucket isn't
    counted in the others.

    No-ops entirely when ``RATE_LIMIT_LOGIN_ENABLED`` is false.
    """
    from fastapi import HTTPException

    if not _enabled():
        return

    keys = _login_keys(request, identifier)
    limiters = {name: _get_limiter(name) for name in keys}
    retry_after = max(limiters[name].is_blocked(key)[1] for name, key in keys.items())
    if not retry_after:
        retry_after = max(limiters[name].hit(key)[1] for name, key in keys.items())
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Try again later.",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )


def record_login_success(request: Request, identifier: str) -> None:
    """After a successful login: clear the (IP, username) bucket and
    un-count this attempt in the IP and username buckets, so genuine
    logins (many users behind one NAT, say) never add up to a lockout.
    No-ops when rate limiting is disabled.
    """
    if not _enabled():
        return

    keys = _login_keys(request, identifier)
    _get_limiter("login").reset(keys["login"])
    _get_limiter("login_ip").forgive(keys["login_ip"])
    _get_limiter("login_username").forgive(keys["login_username"])


__all__ = [
    "MAX_IDENTIFIER_LENGTH",
    "RateLimiter",
    "get_login_rate_limiter",
    "reset_rate_limiters",
    "rate_limit_key",
    "enforce_login_rate_limit",
    "record_login_success",
]
