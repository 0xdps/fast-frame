from __future__ import annotations

import importlib

from fastframe.core.apps import AppsRegistry
from fastframe_orm.base import Model
from fastframe_orm.engine import get_engine


def import_app_models(registry: AppsRegistry) -> None:
    for app_config in registry.app_configs:
        try:
            importlib.import_module(f"{app_config.name}.models")
        except ModuleNotFoundError:
            continue


def create_tables(settings_module: str | None, registry: AppsRegistry) -> None:
    import_app_models(registry)
    engine = get_engine()
    Model.metadata.create_all(bind=engine)
