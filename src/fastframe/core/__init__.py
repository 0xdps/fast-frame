"""Application core: settings, apps registry, bootstrap.

Attributes are imported on first use, so importing a submodule such as
``fastframe.core.settings`` doesn't load FastAPI.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastframe.core.app import create_app
    from fastframe.core.apps import AppConfig
    from fastframe.core.bootstrap import bootstrap, get_apps_registry

_LAZY = {
    "create_app": "fastframe.core.app",
    "AppConfig": "fastframe.core.apps",
    "bootstrap": "fastframe.core.bootstrap",
    "get_apps_registry": "fastframe.core.bootstrap",
}

__all__ = ["AppConfig", "bootstrap", "create_app", "get_apps_registry"]


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value
