"""ORM configuration: which database, and model-definition defaults.

The ORM never reads framework settings itself. It gets its configuration
in one of two ways, in this order:

1. :func:`configure`, called by the program (standalone use)::

       from fastframe.models import configure
       configure("postgresql+psycopg://app@localhost/app")

2. A *provider* registered with :func:`set_config_provider`, asked each
   time a value is needed. FastFrame registers one that reads its
   settings (``DATABASE_URL``, ``DEFAULT_AUTO_FIELD``, ``UUID_GENERATION``),
   so projects never call :func:`configure`.

Model-definition defaults (``default_auto_field``, ``uuid_generation``)
fall back to built-in defaults when neither is available, because models
are usually defined at import time, before anything is configured. The
database URL has no default: opening a session without one is an error.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

AUTO_FIELDS = ("AutoField", "BigAutoField", "UUIDField")
UUID_GENERATIONS = ("python", "database")


class ConfigurationError(RuntimeError):
    """The ORM isn't configured, or was configured with invalid values."""


@dataclass(frozen=True)
class DatabaseConfig:
    """Everything the ORM needs to know.

    Attributes:
        url: SQLAlchemy database URL, e.g. ``sqlite:///app.db``.
        default_auto_field: Primary key added to models that declare none:
            ``"AutoField"``, ``"BigAutoField"`` or ``"UUIDField"``.
        uuid_generation: Where ``UUIDField`` values come from:
            ``"python"`` or ``"database"``.
        engine_options: Extra keyword arguments for
            ``sqlalchemy.create_engine`` (``echo``, ``pool_size``, ...).
    """

    url: str | None = None
    default_auto_field: str = "AutoField"
    uuid_generation: str = "python"
    engine_options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.default_auto_field not in AUTO_FIELDS:
            raise ConfigurationError(
                f"default_auto_field must be one of {', '.join(AUTO_FIELDS)}; got {self.default_auto_field!r}"
            )
        if self.uuid_generation not in UUID_GENERATIONS:
            raise ConfigurationError(f"uuid_generation must be 'python' or 'database'; got {self.uuid_generation!r}")


_DEFAULTS = DatabaseConfig()
_config: DatabaseConfig | None = None
_provider: Callable[[], DatabaseConfig | None] | None = None


def configure(
    url: str,
    *,
    default_auto_field: str = "AutoField",
    uuid_generation: str = "python",
    engine_options: Mapping[str, Any] | None = None,
) -> DatabaseConfig:
    """Configure the ORM explicitly. Replaces any earlier configuration.

    Disposes of the current engine and session factory, so the next session
    uses the new database. Models defined before this call keep the primary
    key type they were created with.
    """
    global _config
    if not url:
        raise ConfigurationError("configure() needs a database URL.")
    config = DatabaseConfig(
        url=url,
        default_auto_field=default_auto_field,
        uuid_generation=uuid_generation,
        engine_options=dict(engine_options or {}),
    )
    _dispose()
    _config = config
    return config


def set_config_provider(provider: Callable[[], DatabaseConfig | None] | None) -> None:
    """Register a function that supplies configuration when :func:`configure`
    wasn't called (for frameworks). The provider returns ``None`` when it has
    nothing to offer. Passing ``None`` removes it."""
    global _provider
    _provider = provider


def get_config() -> DatabaseConfig:
    """The configuration to connect with.

    Raises:
        ConfigurationError: No URL from :func:`configure` or the provider.
    """
    config = _config if _config is not None else (_provider() if _provider is not None else None)
    if config is None or not config.url:
        raise ConfigurationError(
            "The database isn't configured. Call fastframe.models.configure('<database url>') first."
        )
    return config


def model_option(name: str) -> Any:
    """A model-definition default (``default_auto_field``, ``uuid_generation``).

    Read live, at model-definition time: explicit configuration, else the
    provider, else the built-in default. Never raises for a missing
    configuration.
    """
    if _config is not None:
        return getattr(_config, name)
    if _provider is not None:
        try:
            provided = _provider()
        except ConfigurationError:
            raise  # configured, but with an invalid value: say so
        except Exception:  # noqa: BLE001 - a provider that can't answer yet means "use the default"
            provided = None
        if provided is not None:
            return getattr(provided, name)
    return getattr(_DEFAULTS, name)


def is_configured() -> bool:
    """Whether :func:`configure` was called (a provider doesn't count)."""
    return _config is not None


def reset() -> None:
    """Forget the explicit configuration and dispose of the engine (tests)."""
    global _config
    _dispose()
    _config = None


def _dispose() -> None:
    from fastframe.db.engine import reset_engine
    from fastframe.db.session import reset_session_factory

    reset_session_factory()
    reset_engine()


__all__ = [
    "ConfigurationError",
    "DatabaseConfig",
    "configure",
    "get_config",
    "is_configured",
    "model_option",
    "reset",
    "set_config_provider",
]
