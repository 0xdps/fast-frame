"""System check framework.

Mirrors the shape of Django's ``manage.py check``: apps and the framework
itself register lightweight, structured messages instead of raising
exceptions or printing ad-hoc text. ``manage.py check`` collects and prints
them, and exits non-zero if any ERROR/CRITICAL messages were found.

Apps opt in by overriding :meth:`fastframe.core.apps.AppConfig.checks`.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastframe.core.apps import AppsRegistry

# Severity levels, ordered like Python's logging module / Django's checks.
DEBUG = 10
INFO = 20
WARNING = 30
ERROR = 40
CRITICAL = 50

_LEVEL_NAMES = {
    DEBUG: "DEBUG",
    INFO: "INFO",
    WARNING: "WARNING",
    ERROR: "ERROR",
    CRITICAL: "CRITICAL",
}


@dataclass
class CheckMessage:
    """A single result from a system check.

    Attributes:
        level: One of the module-level constants (DEBUG..CRITICAL).
        message: Human-readable description of the issue.
        hint: Optional actionable suggestion (e.g. "Run manage.py migrate").
        id: Optional stable identifier (e.g. "fastframe.W001") for silencing
            or documentation cross-referencing later.
        obj: Optional label for what the message is about (e.g. an app
            label). Defaults to "?" when printed if unset.
    """

    level: int
    message: str
    hint: str | None = None
    id: str | None = None
    obj: str | None = None

    @property
    def level_name(self) -> str:
        return _LEVEL_NAMES.get(self.level, str(self.level))

    def __str__(self) -> str:
        label = self.obj or "?"
        prefix = f"{self.id}: " if self.id else ""
        text = f"{label}: {prefix}{self.message}"
        if self.hint:
            text += f"\n\tHINT: {self.hint}"
        return text


def is_serious(messages: list[CheckMessage]) -> bool:
    """True if any message is ERROR level or above (should fail CI/exit 1)."""
    return any(m.level >= ERROR for m in messages)


def run_checks(
    registry: AppsRegistry,
    *,
    include_database: bool = False,
    include_deploy: bool = False,
    settings_module: str | None = None,
) -> list[CheckMessage]:
    """Run built-in framework checks plus every app's ``checks()`` hook.

    Structural checks (settings shape, duplicate app labels) always run and
    require no I/O. Database checks (connectivity, pending migrations) only
    run when ``include_database=True``, matching Django's opt-in
    ``check --database`` behavior — so a plain ``manage.py check`` stays
    fast and safe to run before a database even exists.

    ``include_deploy=True`` adds production-readiness checks (``check
    --deploy``): DEBUG, SECRET_KEY strength, headers, CORS, rate limiting.
    """
    messages: list[CheckMessage] = []

    messages.extend(_check_installed_apps(registry))
    messages.extend(_check_duplicate_labels(registry))
    messages.extend(_check_apps_importable(registry))
    messages.extend(_check_database_url(registry))
    messages.extend(_check_user_access_table(registry))
    messages.extend(_check_secret_key(registry))

    if include_deploy:
        messages.extend(_check_deploy(registry))

    if include_database:
        messages.extend(_check_database_connection(registry, settings_module))
        messages.extend(_check_pending_migrations(registry, settings_module))

    for app_config in registry.app_configs:
        hook = getattr(app_config, "checks", None)
        if not callable(hook):
            continue
        try:
            app_messages = hook() or []
        except Exception as exc:  # noqa: BLE001 - isolate a broken app's checks
            messages.append(
                CheckMessage(
                    level=CRITICAL,
                    message=f"checks() raised an exception: {exc!r}",
                    id="fastframe.C001",
                    obj=app_config.label,
                )
            )
            continue
        for msg in app_messages:
            if msg.obj is None:
                msg.obj = app_config.label
            messages.append(msg)

    return messages


# --- Built-in checks -------------------------------------------------------

_AUTH_DEPENDENT_APPS = ("fastframe.admin", "fastframe.contrib.auth", "fastframe.api")


def _check_user_access_table(registry: AppsRegistry) -> list[CheckMessage]:
    """The privilege table must be owned by an installed app, or it is never migrated."""
    if not any(registry.is_installed(name) for name in _AUTH_DEPENDENT_APPS):
        return []
    try:
        from fastframe.db.init import import_app_models
        from fastframe.migrations.ownership import table_owners

        import_app_models(registry)
        from fastframe.contrib.auth.access import ACCESS_TABLE, SESSIONS_TABLE

        owners = table_owners(registry)
        owned = ACCESS_TABLE in owners and SESSIONS_TABLE in owners
    except Exception as exc:  # noqa: BLE001 - report, don't crash `check`
        return [
            CheckMessage(
                level=ERROR,
                message=f"Could not load the user access table: {exc!r}",
                id="fastframe.E006",
                obj="settings.AUTH_USER_MODEL",
            )
        ]
    if owned:
        return []
    from fastframe.conf import settings

    user_model = str(getattr(settings, "AUTH_USER_MODEL", "auth.User"))
    if user_model == "auth.User":
        hint = 'Add "fastframe.contrib.auth" to INSTALLED_APPS.'
    else:
        app_label = user_model.split(".", 1)[0]
        hint = (
            f"At the bottom of {app_label}/models.py, after the user class, add: "
            "from fastframe.contrib.auth.access import UserAccess, UserSession  # noqa: E402,F401"
        )
    return [
        CheckMessage(
            level=ERROR,
            message="The auth_user_access and auth_sessions tables (privileges, sign-ins) are not owned "
            "by an installed app, so makemigrations will never create them.",
            hint=hint,
            id="fastframe.E006",
            obj="settings.AUTH_USER_MODEL",
        )
    ]


_SECRET_KEY_HINT = (
    "Set SECRET_KEY in the environment to a long random value, e.g. "
    'python -c "import secrets; print(secrets.token_urlsafe(50))".'
)


def _check_secret_key(registry: AppsRegistry) -> list[CheckMessage]:
    """E007: the app would refuse to start (DEBUG off, forgeable key)."""
    from fastframe.core.security import effective_setting, is_debug, secret_key_problem

    if is_debug(registry.settings):
        return []
    problem = secret_key_problem(effective_setting(registry.settings, "SECRET_KEY"))
    if not problem:
        return []
    return [
        CheckMessage(
            level=ERROR,
            message=f"{problem} and DEBUG is off; the app will refuse to start.",
            hint=_SECRET_KEY_HINT + " Use DEBUG=true only for local development.",
            id="fastframe.E007",
            obj="settings",
        )
    ]


def _check_deploy(registry: AppsRegistry) -> list[CheckMessage]:
    """Production-readiness checks, run by ``check --deploy`` (W1xx)."""
    from fastframe.core.security import (
        RECOMMENDED_SECRET_KEY_LENGTH,
        effective_setting,
        is_debug,
        secret_key_problem,
    )

    settings = registry.settings
    messages: list[CheckMessage] = []

    def warn(code: str, message: str, hint: str) -> None:
        messages.append(CheckMessage(level=WARNING, message=message, hint=hint, id=f"fastframe.{code}", obj="settings"))

    key = effective_setting(settings, "SECRET_KEY")
    if is_debug(settings):
        warn(
            "W101",
            "DEBUG is on. Session cookies lose the Secure flag and errors are more verbose.",
            "Leave DEBUG unset (off) in production.",
        )
        problem = secret_key_problem(key)
        if problem:
            # E007 only fires with DEBUG off; in deploy mode report it either way.
            messages.append(
                CheckMessage(
                    level=ERROR,
                    message=f"{problem}.",
                    hint=_SECRET_KEY_HINT,
                    id="fastframe.E007",
                    obj="settings",
                )
            )
    if not secret_key_problem(key) and len(str(key)) < RECOMMENDED_SECRET_KEY_LENGTH:
        warn(
            "W102",
            f"SECRET_KEY is shorter than {RECOMMENDED_SECRET_KEY_LENGTH} characters.",
            _SECRET_KEY_HINT,
        )
    if not effective_setting(settings, "SECURE_HEADERS"):
        warn(
            "W103",
            "SECURE_HEADERS is off: no HSTS, X-Frame-Options, nosniff or CSP headers.",
            "Set SECURE_HEADERS = True.",
        )
    origins = effective_setting(settings, "CORS_ALLOWED_ORIGINS") or []
    if "*" in origins and effective_setting(settings, "CORS_ALLOW_CREDENTIALS"):
        warn(
            "W104",
            "CORS allows any origin with credentials.",
            "List the exact origins in CORS_ALLOWED_ORIGINS.",
        )
    if not effective_setting(settings, "RATE_LIMIT_LOGIN_ENABLED"):
        warn(
            "W105",
            "Login rate limiting is off; passwords can be brute-forced.",
            "Set RATE_LIMIT_LOGIN_ENABLED = True.",
        )
    return messages


def _check_installed_apps(registry: AppsRegistry) -> list[CheckMessage]:
    if not registry.app_configs:
        return [
            CheckMessage(
                level=WARNING,
                message="INSTALLED_APPS is empty.",
                hint="Add at least one app to INSTALLED_APPS in settings.",
                id="fastframe.W001",
                obj="settings",
            )
        ]
    return []


def _check_duplicate_labels(registry: AppsRegistry) -> list[CheckMessage]:
    seen: dict[str, int] = {}
    for app_config in registry.app_configs:
        seen[app_config.label] = seen.get(app_config.label, 0) + 1
    duplicates = [label for label, count in seen.items() if count > 1]
    if not duplicates:
        return []
    return [
        CheckMessage(
            level=ERROR,
            message=(
                f"Duplicate app label '{label}' used by {seen[label]} apps. Set a unique `label` on each AppConfig."
            ),
            id="fastframe.E001",
            obj="settings",
        )
        for label in duplicates
    ]


def _check_apps_importable(registry: AppsRegistry) -> list[CheckMessage]:
    """Catch a typo'd `INSTALLED_APPS` entry.

    Without this, a misspelled app name fails silently: `populate_apps()`
    falls back to a bare `AppConfig` for any app whose `<app>.apps` module
    can't be imported (by design, since `apps.py` is optional), and
    migration discovery does the same for `<app>.models`. Nothing ever
    raises — the app is just quietly never used. This check surfaces that.
    """
    messages = []
    for app_config in registry.app_configs:
        if not app_config.name:
            continue
        try:
            importlib.import_module(app_config.name)
        except ModuleNotFoundError as exc:
            messages.append(
                CheckMessage(
                    level=ERROR,
                    message=f"App '{app_config.name}' could not be imported: {exc}",
                    hint="Check for a typo in INSTALLED_APPS, or that the app package exists.",
                    id="fastframe.E005",
                    obj=app_config.label,
                )
            )
    return messages


def _check_database_url(registry: AppsRegistry) -> list[CheckMessage]:
    database_url = getattr(registry.settings, "DATABASE_URL", None)
    if not database_url:
        return [
            CheckMessage(
                level=ERROR,
                message="DATABASE_URL is not set.",
                hint="Set DATABASE_URL in settings (e.g. sqlite:///./db.sqlite3).",
                id="fastframe.E002",
                obj="settings",
            )
        ]
    return []


def _check_database_connection(
    registry: AppsRegistry,
    settings_module: str | None,
) -> list[CheckMessage]:
    from fastframe.db.engine import get_engine

    try:
        engine = get_engine(settings_module)
        with engine.connect():
            pass
    except Exception as exc:  # noqa: BLE001 - report, don't crash `check`
        return [
            CheckMessage(
                level=ERROR,
                message=f"Could not connect to the database: {exc}",
                hint="Check DATABASE_URL and that the database server is reachable.",
                id="fastframe.E003",
                obj="database",
            )
        ]
    return []


def _check_pending_migrations(
    registry: AppsRegistry,
    settings_module: str | None,
) -> list[CheckMessage]:
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from fastframe.db.engine import get_engine
    from fastframe.migrations.runner import build_alembic_config

    try:
        cfg = build_alembic_config(settings_module)
        script = ScriptDirectory.from_config(cfg)
        heads = set(script.get_heads())

        engine = get_engine(settings_module)
        with engine.connect() as conn:
            context = MigrationContext.configure(conn)
            current_heads = set(context.get_current_heads())
    except Exception as exc:  # noqa: BLE001 - report, don't crash `check`
        return [
            CheckMessage(
                level=ERROR,
                message=f"Could not determine migration status: {exc}",
                id="fastframe.E004",
                obj="migrations",
            )
        ]

    pending = heads - current_heads
    if not pending:
        return []
    return [
        CheckMessage(
            level=WARNING,
            message=f"You have {len(pending)} unapplied migration(s).",
            hint="Run `manage.py migrate`.",
            id="fastframe.W002",
            obj="migrations",
        )
    ]
