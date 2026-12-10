"""FastFrame's bridge to the ORM: configuration from project settings.

The ORM modules never import framework code. This module (framework glue,
not part of the ORM) registers a provider so the ORM reads ``DATABASE_URL``,
``DEFAULT_AUTO_FIELD`` and ``UUID_GENERATION`` from the project's settings
whenever ``configure()`` wasn't called explicitly.
"""

from __future__ import annotations

import os
import sys

from fastframe_orm.config import DatabaseConfig, set_config_provider


def _project_active() -> bool:
    """Whether a FastFrame project is in play: bootstrap() ran, the settings
    module is named in the environment, or FastFrame already loaded ``.env``.

    Checked without importing the framework, so a plain script that only uses
    the ORM never loads FastFrame settings or its ``.env`` file.
    """
    if os.environ.get("FASTFRAME_SETTINGS_MODULE"):
        return True
    core_settings = sys.modules.get("fastframe.core.settings")
    if core_settings is None:
        return False
    return bool(
        getattr(core_settings, "_active_settings_module", None) or getattr(core_settings, "_dotenv_loaded", False)
    )


def settings_config() -> DatabaseConfig | None:
    """ORM configuration built from the active FastFrame settings, or ``None``
    when no FastFrame project is active."""
    if not _project_active():
        return None

    from fastframe.conf import settings
    from fastframe.core.settings import load_settings

    # The URL comes from the module bootstrap() loaded (it may have been
    # passed explicitly); model defaults from the merged, patchable settings.
    project = load_settings()
    return DatabaseConfig(
        url=getattr(project, "DATABASE_URL", None) or getattr(settings, "DATABASE_URL", None),
        default_auto_field=getattr(settings, "DEFAULT_AUTO_FIELD", "AutoField"),
        uuid_generation=getattr(settings, "UUID_GENERATION", "python"),
    )


def install() -> None:
    """Make the ORM read FastFrame settings (idempotent)."""
    set_config_provider(settings_config)


__all__ = ["install", "settings_config"]
