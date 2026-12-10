"""Password hashing for FastFrame authentication.

Hashes use PBKDF2-HMAC-SHA256 and record their own iteration count, in the
same format as Django::

    pbkdf2_sha256$<iterations>$<salt>$<hex digest>

So ``PASSWORD_HASH_ITERATIONS`` can be raised at any time: existing hashes
still verify with the count they were made with, and
:func:`fastframe.contrib.auth.authenticate` re-hashes a password with the
current count the next time its owner logs in.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from functools import lru_cache

ALGORITHM = "pbkdf2_sha256"

#: OWASP's recommendation for PBKDF2-HMAC-SHA256 (2023 Password Storage
#: Cheat Sheet). About 60 ms per hash on a current laptop core.
DEFAULT_ITERATIONS = 600_000


def hash_iterations() -> int:
    """``PASSWORD_HASH_ITERATIONS`` (default :data:`DEFAULT_ITERATIONS`)."""
    from fastframe.conf import settings

    return int(getattr(settings, "PASSWORD_HASH_ITERATIONS", DEFAULT_ITERATIONS))


def _digest(password: str, salt: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()


def make_password(password: str, salt: str | None = None, iterations: int | None = None) -> str:
    """Hash ``password`` (``""`` for an empty one, which never verifies).

    Args:
        password: The plaintext password to hash.
        salt: Optional salt (random 128 bits if not given).
        iterations: PBKDF2 rounds (default: ``PASSWORD_HASH_ITERATIONS``).
    """
    if not password:
        return ""
    if salt is None:
        salt = secrets.token_hex(16)
    if iterations is None:
        iterations = hash_iterations()
    return f"{ALGORITHM}${iterations}${salt}${_digest(password, salt, iterations)}"


def _split(encoded: str) -> tuple[int, str, str] | None:
    """``(iterations, salt, digest)`` of a well-formed hash, else ``None``."""
    parts = (encoded or "").split("$")
    if len(parts) != 4 or parts[0] != ALGORITHM:
        return None
    try:
        iterations = int(parts[1])
    except ValueError:
        return None
    if iterations < 1:
        return None
    return iterations, parts[2], parts[3]


def check_password(password: str, encoded: str) -> bool:
    """Whether ``password`` matches ``encoded``, compared in constant time."""
    if not password:
        return False
    parsed = _split(encoded)
    if parsed is None:
        return False
    iterations, salt, digest = parsed
    return hmac.compare_digest(_digest(password, salt, iterations), digest)


def password_needs_rehash(encoded: str) -> bool:
    """Whether ``encoded`` was made with fewer rounds than the current setting."""
    parsed = _split(encoded)
    return parsed is not None and parsed[0] < hash_iterations()


@lru_cache(maxsize=4)
def _dummy_hash(iterations: int) -> str:
    return make_password(secrets.token_urlsafe(32), iterations=iterations)


def dummy_password_hash() -> str:
    """A valid hash of a random, discarded password, at the current cost.

    ``authenticate()`` checks unknown usernames against it, so they cost the
    same one hash as a real user. Made once per process (per setting).
    """
    return _dummy_hash(hash_iterations())


__all__ = [
    "ALGORITHM",
    "DEFAULT_ITERATIONS",
    "hash_iterations",
    "make_password",
    "check_password",
    "password_needs_rehash",
    "dummy_password_hash",
]
