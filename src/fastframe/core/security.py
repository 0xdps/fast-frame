"""Settings safety rules shared by app startup, session signing, and ``check``.

The rule FastFrame enforces at runtime is small and fail-closed: with
``DEBUG`` off, ``SECRET_KEY`` must be set and must not be a publicly known
value. Everything signed with it (session cookies, including the admin's)
is forgeable otherwise. ``manage.py check --deploy`` reports the softer
issues (short keys, disabled headers, …) without stopping the app.
"""

from __future__ import annotations

from typing import Any

#: Keys that are published in FastFrame's own source and docs.
KNOWN_INSECURE_SECRET_KEYS = frozenset(
    {
        "dev-secret-key-change-in-production",
        "change-me",
        "changeme",
        "secret",
    }
)

#: Below this length ``check --deploy`` warns (``startproject`` generates 67).
RECOMMENDED_SECRET_KEY_LENGTH = 50


class ImproperlyConfigured(RuntimeError):
    """Settings are unsafe or inconsistent; the app refuses to run with them."""


def secret_key_problem(key: Any) -> str | None:
    """Why ``key`` can't protect signed data, or ``None`` if it can."""
    if not key or not str(key).strip():
        return "SECRET_KEY is empty"
    if str(key) in KNOWN_INSECURE_SECRET_KEYS:
        return "SECRET_KEY is a publicly known default value"
    return None


def effective_setting(settings: Any, name: str) -> Any:
    """``settings.<name>``, else FastFrame's global default for it.

    ``settings`` may be a raw project settings module (as on the app
    registry), which lacks names the project didn't override.
    """
    if hasattr(settings, name):
        return getattr(settings, name)
    from fastframe.conf import global_settings

    return getattr(global_settings, name, None)


def is_debug(settings: Any) -> bool:
    """Effective ``DEBUG``; missing means off (the safe side)."""
    return bool(effective_setting(settings, "DEBUG"))


def assert_secure_settings(settings: Any) -> None:
    """Refuse to run with a forgeable ``SECRET_KEY`` when ``DEBUG`` is off.

    Raises:
        ImproperlyConfigured: With what's wrong and how to fix it.
    """
    if is_debug(settings):
        return
    problem = secret_key_problem(effective_setting(settings, "SECRET_KEY"))
    if problem:
        raise ImproperlyConfigured(
            f"{problem}, and DEBUG is off. Session cookies (including the admin's) "
            "would be forgeable. Set SECRET_KEY in the environment to a long random value, "
            'e.g. python -c "import secrets; print(secrets.token_urlsafe(50))". '
            "Set DEBUG=true only for local development."
        )


__all__ = [
    "KNOWN_INSECURE_SECRET_KEYS",
    "RECOMMENDED_SECRET_KEY_LENGTH",
    "ImproperlyConfigured",
    "secret_key_problem",
    "effective_setting",
    "is_debug",
    "assert_secure_settings",
]
