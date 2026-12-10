"""Privileges live in the UserAccess table, not in user_data.

Covers the model and helpers, eager loading, cascade on user delete, the
legacy-data mover (``manage.py moveuseraccess``), the E006 check, and the
regression that made this necessary: writing ``user_data`` through the
REST API must not grant anything.
"""

from __future__ import annotations

import argparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastframe.admin import ensure_audit_log_registered
from fastframe.admin.api import get_admin_api_router
from fastframe.admin.auth import get_admin_auth_router
from fastframe.admin.site import AdminSite, admin_site
from fastframe.api import get_rest_api_router, get_rest_auth_router
from fastframe.contrib.auth.access import (
    UserAccess,
    can_access_admin,
    is_superuser,
    move_legacy_privileges,
    session_version,
    set_access,
)
from fastframe.contrib.auth.admin import UserAdmin
from fastframe.contrib.auth.dependencies import snapshot_user
from fastframe.contrib.auth.models import User
from fastframe.contrib.auth.tokens import Token  # noqa: F401 - registers the table
from fastframe.core.apps import AppConfig, AppsRegistry
from fastframe.core.checks import run_checks
from fastframe.core.ratelimit import reset_rate_limiters
from fastframe.db.session import session_scope
from fastframe.models import Model


@pytest.fixture
def db(miniproject_env):
    from fastframe.db.engine import get_engine

    ensure_audit_log_registered()
    Model.metadata.create_all(bind=get_engine())
    with session_scope():
        for user in list(User.objects.all()):
            user.delete()
    yield


def _make_user(username: str, *, password: str = "long-enough-pw", **flags: bool) -> object:
    with session_scope():
        user = User(username=username, email=f"{username}@example.com", password="")
        user.set_password(password)
        if flags:
            set_access(user, **flags)
        user.save()
        return user.id


# ----------------------------------------------------------------------
# Model and helpers
# ----------------------------------------------------------------------


def test_access_table_name_and_not_registered_with_admin():
    assert UserAccess.__tablename__ == "auth_user_access"
    assert not admin_site.is_registered(UserAccess)


def test_user_without_row_has_no_privileges(db):
    user_id = _make_user("plain")
    with session_scope():
        user = User.objects.get(id=user_id)
        assert user.access is None
        assert user.is_superuser is False
        assert user.can_access_admin is False
        assert user.permissions == []
        assert user.session_version == 0
        assert UserAccess.objects.count() == 0


def test_flags_set_before_first_save_are_persisted(db):
    with session_scope():
        user = User(username="boss", email="boss@example.com", password="")
        user.set_password("long-enough-pw")
        user.can_access_admin = True
        user.is_superuser = True
        user.add_permission("blog.change_post")
        user.save()
        user_id = user.id

    with session_scope():
        row = UserAccess.objects.get(user_id=user_id)
        assert row.is_superuser and row.can_access_admin
        assert row.permissions == ["blog.change_post"]
        user = User.objects.get(id=user_id)
        for key in ("admin_access", "superuser", "permissions", "session_version"):
            assert key not in (user.user_data or {})


def test_access_is_loaded_with_the_user(db):
    """``user.access`` comes back in the same query (LEFT JOIN), not lazily."""
    from sqlalchemy import event

    from fastframe.db.engine import get_engine

    user_id = _make_user("eager", superuser=True, admin=True)
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        with session_scope():
            user = User.objects.get(id=user_id)
            assert "access" in vars(user)  # already populated, no lazy load pending
            loaded = len(statements)
            assert is_superuser(user) and can_access_admin(user)
            assert len(statements) == loaded  # reading flags issued no query
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert any("auth_user_access" in s for s in statements)


def test_invalidate_sessions_bumps_version(db):
    user_id = _make_user("bump", admin=True)
    with session_scope():
        user = User.objects.get(id=user_id)
        user.invalidate_sessions()
        user.save()
    with session_scope():
        assert session_version(User.objects.get(id=user_id)) == 1


def test_snapshot_carries_flags(db):
    user_id = _make_user("snap", superuser=True, admin=False)
    with session_scope():
        snap = snapshot_user(User.objects.get(id=user_id))
    assert snap.is_superuser is True
    assert snap.can_access_admin is False
    assert is_superuser(snap) and not can_access_admin(snap)


def test_deleting_user_deletes_access_row(db):
    user_id = _make_user("gone", superuser=True)
    with session_scope():
        User.objects.get(id=user_id).delete()
    with session_scope():
        assert UserAccess.objects.filter(user_id=user_id).count() == 0


def test_bulk_user_delete_cascades_in_database(db):
    """A queryset DELETE skips ORM cascades; the FK's ON DELETE CASCADE must do it."""
    user_id = _make_user("bulk", admin=True)
    with session_scope():
        User.objects.filter(id=user_id).delete()
    with session_scope():
        assert UserAccess.objects.filter(user_id=user_id).count() == 0


# ----------------------------------------------------------------------
# Legacy user_data mover
# ----------------------------------------------------------------------


def _legacy_user(username: str, data: dict) -> object:
    with session_scope():
        user = User(username=username, email=f"{username}@example.com", password="", user_data=data)
        user.save()
        return user.id


def test_move_legacy_privileges_dry_run_writes_nothing(db):
    user_id = _legacy_user("old", {"admin_access": True, "superuser": True, "theme": "dark"})
    with session_scope():
        report = move_legacy_privileges()
    assert [entry["user"] for entry in report] == ["old"]
    with session_scope():
        user = User.objects.get(id=user_id)
        assert user.access is None
        assert user.user_data["superuser"] is True


def test_move_legacy_privileges_apply_merges_and_strips(db):
    user_id = _legacy_user(
        "old",
        {
            "admin_access": True,
            "superuser": False,
            "permissions": ["b.x", "a.y"],
            "session_version": 3,
            "theme": "dark",
        },
    )
    with session_scope():
        set_access(User.objects.get(id=user_id), permissions=["a.y", "c.z"])
    with session_scope():
        move_legacy_privileges(apply=True)
    with session_scope():
        user = User.objects.get(id=user_id)
        assert user.can_access_admin is True
        assert user.is_superuser is False
        assert user.permissions == ["a.y", "b.x", "c.z"]
        assert user.session_version == 3  # existing cookies stay valid
        assert user.user_data == {"theme": "dark"}
    with session_scope():
        assert move_legacy_privileges(apply=True) == []  # idempotent


def test_moveuseraccess_command_reports(db, capsys):
    from fastframe.cli.commands import moveuseraccess

    _legacy_user("old", {"superuser": True})
    moveuseraccess.execute(argparse.Namespace(apply=False))
    out = capsys.readouterr().out
    assert "old" in out and "superuser=True" in out and "--apply" in out
    with session_scope():
        assert UserAccess.objects.count() == 0


# ----------------------------------------------------------------------
# check E006
# ----------------------------------------------------------------------


def _app(name: str) -> AppConfig:
    config = AppConfig()
    config.name = name
    config.label = name.rsplit(".", 1)[-1]
    return config


def _registry(*names: str) -> AppsRegistry:
    from types import ModuleType

    settings = ModuleType("fake_settings")
    settings.INSTALLED_APPS = list(names)
    settings.DATABASE_URL = "sqlite:///:memory:"
    return AppsRegistry(settings=settings, app_configs=[_app(name) for name in names])


def test_check_flags_unowned_access_table():
    messages = [m for m in run_checks(_registry("fastframe.admin")) if m.id == "fastframe.E006"]
    assert len(messages) == 1
    assert "fastframe.contrib.auth" in (messages[0].hint or "")


def test_check_passes_when_auth_app_installed():
    registry = _registry("fastframe.contrib.auth", "fastframe.admin")
    assert not [m for m in run_checks(registry) if m.id == "fastframe.E006"]


def test_check_silent_without_auth_apps():
    assert not [m for m in run_checks(_registry("fastframe.health")) if m.id == "fastframe.E006"]


# ----------------------------------------------------------------------
# Regression: writing user_data through the REST API grants nothing
# ----------------------------------------------------------------------


@pytest.fixture
def client(db, monkeypatch):
    site = AdminSite(name="user-access-test")
    site.register(User, UserAdmin)
    monkeypatch.setattr("fastframe.admin.api.admin_site", site)
    reset_rate_limiters()
    app = FastAPI()
    app.include_router(get_rest_auth_router())
    app.include_router(get_rest_api_router())
    app.include_router(get_admin_auth_router())
    app.include_router(get_admin_api_router())
    return TestClient(app)


def test_user_data_write_does_not_grant_admin(client):
    user_id = _make_user("alice", password="alice-pass-123")
    token = client.post("/api/auth/token", json={"username": "alice", "password": "alice-pass-123"})
    headers = {"Authorization": f"Bearer {token.json()['data']['token']}"}

    client.put(
        f"/api/v1/user/{user_id}",
        json={"user_data": {"admin_access": True, "superuser": True}},
        headers=headers,
    )

    response = client.post("/api/admin/login", json={"username": "alice", "password": "alice-pass-123"})
    assert response.status_code == 403
    with session_scope():
        user = User.objects.get(id=user_id)
        assert user.is_superuser is False and user.can_access_admin is False
