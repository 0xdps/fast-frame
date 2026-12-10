"""Migrations cover every table an installed app owns: models outside
``{app}.models`` (the admin's audit log, the API's tokens) and
many-to-many join tables (``User.groups``)."""

from __future__ import annotations

import importlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from fastframe.cli.commands.startproject import run_startproject
from fastframe.core.apps import AppConfig, AppsRegistry
from fastframe.migrations.ownership import table_owners
from fastframe.migrations.paths import FRAMEWORK_MIGRATION_APP


def _registry(*names: str) -> AppsRegistry:
    for name in names:
        importlib.import_module(name)
    configs = []
    for name in names:
        config = AppConfig()
        config.name = name
        configs.append(config)
    return AppsRegistry(settings=ModuleType("s"), app_configs=configs)


def test_owned_tables_include_package_models_and_join_tables() -> None:
    importlib.import_module("fastframe.contrib.auth.models")
    importlib.import_module("fastframe.contrib.auth.tokens")
    importlib.import_module("fastframe.admin.audit")
    registry = _registry("fastframe.contrib.auth", "fastframe.admin")

    owners = table_owners(registry)
    for table in ("auth_users", "auth_user_access", "auth_users_groups", "auth_tokens", "admin_audit_log"):
        assert owners.get(table) == FRAMEWORK_MIGRATION_APP, table


def test_models_of_apps_not_installed_are_not_owned() -> None:
    importlib.import_module("fastframe.admin.audit")
    owners = table_owners(_registry("fastframe.contrib.auth"))
    assert "admin_audit_log" not in owners


def _manage(project: Path, *args: str) -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(project),
        "FASTFRAME_SETTINGS_MODULE": "config.settings",
        "DATABASE_URL": f"sqlite:///{project / 'db.sqlite3'}",
    }
    result = subprocess.run(
        [sys.executable, "manage.py", *args], cwd=project, capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_fresh_project_migrates_admin_api_and_join_tables(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    run_startproject("demo", str(project))
    settings = project / "config" / "settings.py"
    text = settings.read_text(encoding="utf-8")
    settings.write_text(
        text.replace(
            '    "fastframe.health",\n',
            '    "fastframe.health",\n    "fastframe.contrib.auth",\n    "fastframe.admin",\n    "fastframe.api",\n',
        ),
        encoding="utf-8",
    )

    _manage(project, "makemigrations")
    _manage(project, "migrate")

    with sqlite3.connect(project / "db.sqlite3") as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"auth_users", "auth_users_groups", "auth_sessions", "auth_tokens", "admin_audit_log"} <= tables


def test_failed_audit_insert_does_not_roll_back_the_audited_change(tmp_path: Path) -> None:
    from sqlalchemy import Column, Integer, String, create_engine
    from sqlalchemy.orm import Session, declarative_base

    from fastframe.admin.audit import record_audit

    base = declarative_base()

    class Thing(base):  # pylint: disable=too-few-public-methods
        __tablename__ = "things"
        id = Column(Integer, primary_key=True)
        name = Column(String)

    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    Thing.__table__.create(engine)  # no admin_audit_log table
    with Session(engine) as session:
        session.add(Thing(name="kept"))
        session.flush()
        record_audit(
            session,
            user=None,
            action="create",
            model_name="Thing",
            object_id="1",
            object_repr="kept",
            changes=None,
            source="admin",
        )
        session.commit()
    with Session(engine) as session:
        assert [t.name for t in session.query(Thing)] == ["kept"]
