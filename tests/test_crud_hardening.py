"""Generic CRUD hardening: auth models deny by default, passwords are always
hashed, primary keys can't be rewritten.

Each test reproduces an attack that worked against 0.1.3 through the
token-authenticated REST API (any active user) or the admin API.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastframe.admin import ensure_audit_log_registered
from fastframe.admin.api import get_admin_api_router
from fastframe.admin.auth import get_admin_auth_router
from fastframe.admin.site import AdminSite, ModelAdmin, is_auth_model
from fastframe.api import get_rest_api_router, get_rest_auth_router
from fastframe.contrib.auth.access import UserAccess, set_access
from fastframe.contrib.auth.admin import GroupAdmin, UserAdmin
from fastframe.contrib.auth.hashers import make_password
from fastframe.contrib.auth.models import Group, User
from fastframe.contrib.auth.tokens import Token  # noqa: F401 - registers the table
from fastframe.core.ratelimit import reset_rate_limiters
from fastframe.models import Model, fields
from fastframe_orm.session import session_scope


class HardenedNote(Model):
    title = fields.CharField(max_length=100)

    class Meta:
        db_table = "hardened_notes"


site = AdminSite(name="crud-hardening")
site.register(User, UserAdmin)
site.register(Group, GroupAdmin)
site.register(HardenedNote, ModelAdmin)


@pytest.fixture
def app(miniproject_env, monkeypatch):
    from fastframe_orm.engine import get_engine

    monkeypatch.setattr("fastframe.admin.api.admin_site", site)
    ensure_audit_log_registered()
    Model.metadata.create_all(bind=get_engine())
    reset_rate_limiters()
    with session_scope():
        for model in (HardenedNote, Group, User):
            for obj in list(model.objects.all()):
                obj.delete()
    application = FastAPI()
    application.include_router(get_rest_auth_router())
    application.include_router(get_rest_api_router())
    application.include_router(get_admin_auth_router())
    application.include_router(get_admin_api_router())
    return application


def _user(username: str, password: str, **access: object) -> object:
    with session_scope():
        user = User(username=username, email=f"{username}@example.com", password="")
        user.set_password(password)
        if access:
            set_access(user, **access)
        user.save()
        return user.id


def _token_headers(app: FastAPI, username: str, password: str) -> dict[str, str]:
    response = TestClient(app).post("/api/auth/token", json={"username": username, "password": password})
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['data']['token']}"}


def _admin_client(app: FastAPI, username: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/admin/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return client


def _can_login(app: FastAPI, username: str, password: str) -> bool:
    response = TestClient(app).post("/api/auth/token", json={"username": username, "password": password})
    return response.status_code == 201


# ----------------------------------------------------------------------
# Auth models deny by default
# ----------------------------------------------------------------------


def test_auth_models_are_recognized():
    assert is_auth_model(User)
    assert is_auth_model(Group)
    assert is_auth_model(UserAccess)
    assert not is_auth_model(HardenedNote)


def test_token_user_cannot_read_or_write_users(app):
    root_id = _user("root", "root-pass-123", superuser=True, admin=True)
    alice_id = _user("alice", "alice-pass-123")
    client = TestClient(app)
    headers = _token_headers(app, "alice", "alice-pass-123")

    assert client.get("/api/v1/user", headers=headers).status_code == 403
    assert client.get(f"/api/v1/user/{root_id}", headers=headers).status_code == 403
    # The 0.1.3 password-hash oracle: filtering users on their password column.
    assert client.get("/api/v1/user", params={"password__startswith": "pbkdf2"}, headers=headers).status_code == 403
    assert client.put(f"/api/v1/user/{alice_id}", json={"is_active": True}, headers=headers).status_code == 403
    assert (
        client.put(
            f"/api/v1/user/{root_id}", json={"password": make_password("attacker-chosen")}, headers=headers
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/user/{root_id}", headers=headers).status_code == 403
    assert _can_login(app, "root", "root-pass-123")


def test_token_user_cannot_edit_group_permissions(app):
    _user("alice", "alice-pass-123")
    with session_scope():
        group = Group(name="editors", permissions=["blog.view_post"])
        group.save()
        group_id = group.id
    client = TestClient(app)
    headers = _token_headers(app, "alice", "alice-pass-123")

    response = client.put(f"/api/v1/group/{group_id}", json={"permissions": ["blog.delete_post"]}, headers=headers)
    assert response.status_code == 403
    assert client.post("/api/v1/group", json={"name": "mine"}, headers=headers).status_code == 403


def test_non_auth_models_keep_their_static_permissions(app):
    _user("alice", "alice-pass-123")
    headers = _token_headers(app, "alice", "alice-pass-123")
    response = TestClient(app).post("/api/v1/hardenednote", json={"title": "hi"}, headers=headers)
    assert response.status_code == 201


def test_plain_admin_cannot_manage_users_without_permission(app):
    _user("staff", "staff-pass-123", admin=True)
    client = _admin_client(app, "staff", "staff-pass-123")

    assert client.get("/api/admin/schema").status_code == 200
    assert client.get("/api/admin/user").status_code == 403
    schema = {m["resource"]: m for m in client.get("/api/admin/schema").json()["models"]}
    assert schema["user"]["permissions"] == {"create": False, "edit": False, "delete": False, "view": False}


def test_admin_with_view_permission_can_list_but_not_edit_users(app):
    staff_id = _user("staff", "staff-pass-123", admin=True, permissions=["auth.view_user"])
    client = _admin_client(app, "staff", "staff-pass-123")

    assert client.get("/api/admin/user").status_code == 200
    assert client.put(f"/api/admin/user/{staff_id}", json={"first_name": "x"}).status_code == 403


# ----------------------------------------------------------------------
# Passwords are hashed through set_password(), never stored raw
# ----------------------------------------------------------------------


def test_admin_password_change_is_hashed(app):
    _user("root", "root-pass-123", superuser=True, admin=True)
    target_id = _user("bob", "bob-pass-123")
    client = _admin_client(app, "root", "root-pass-123")

    response = client.put(f"/api/admin/user/{target_id}", json={"password": "brand-new-pass"})
    assert response.status_code == 200, response.text
    assert "password" not in response.json()["data"]
    with session_scope():
        assert User.objects.get(id=target_id).password.startswith("pbkdf2_sha256$")
    assert _can_login(app, "bob", "brand-new-pass")
    assert not _can_login(app, "bob", "bob-pass-123")


def test_password_change_signs_the_user_out_everywhere(app):
    _user("root", "root-pass-123", superuser=True, admin=True)
    target_id = _user("bob", "bob-pass-123", admin=True)
    bob = _admin_client(app, "bob", "bob-pass-123")
    admin = _admin_client(app, "root", "root-pass-123")

    assert admin.put(f"/api/admin/user/{target_id}", json={"password": "brand-new-pass"}).status_code == 200
    assert bob.get("/api/admin/me").status_code == 401
    assert admin.get("/api/admin/me").status_code == 200


def test_changing_own_password_keeps_the_current_session_only(app):
    root_id = _user("root", "root-pass-123", superuser=True, admin=True)
    here = _admin_client(app, "root", "root-pass-123")
    elsewhere = _admin_client(app, "root", "root-pass-123")

    assert here.put(f"/api/admin/user/{root_id}", json={"password": "brand-new-pass"}).status_code == 200
    assert here.get("/api/admin/me").status_code == 200
    assert elsewhere.get("/api/admin/me").status_code == 401


def test_supplied_hash_is_hashed_again_not_planted(app):
    _user("root", "root-pass-123", superuser=True, admin=True)
    target_id = _user("bob", "bob-pass-123")
    client = _admin_client(app, "root", "root-pass-123")

    planted = make_password("attacker-chosen")
    assert client.put(f"/api/admin/user/{target_id}", json={"password": planted}).status_code == 200
    with session_scope():
        assert User.objects.get(id=target_id).password != planted
    assert not _can_login(app, "bob", "attacker-chosen")


def test_weak_password_rejected_with_422(app):
    _user("root", "root-pass-123", superuser=True, admin=True)
    target_id = _user("bob", "bob-pass-123")
    client = _admin_client(app, "root", "root-pass-123")

    response = client.put(f"/api/admin/user/{target_id}", json={"password": "short"})
    assert response.status_code == 422
    assert "password" in response.json()["detail"]["errors"]
    assert _can_login(app, "bob", "bob-pass-123")


def test_created_user_password_is_hashed(app):
    _user("root", "root-pass-123", superuser=True, admin=True)
    client = _admin_client(app, "root", "root-pass-123")

    response = client.post(
        "/api/admin/user",
        json={"username": "carol", "email": "carol@example.com", "password": "carol-pass-123"},
    )
    assert response.status_code == 201, response.text
    with session_scope():
        assert User.objects.get(username="carol").password.startswith("pbkdf2_sha256$")
    assert _can_login(app, "carol", "carol-pass-123")


# ----------------------------------------------------------------------
# Primary keys are immutable through generic CRUD
# ----------------------------------------------------------------------


def test_update_cannot_change_primary_key(app):
    _user("alice", "alice-pass-123")
    with session_scope():
        note = HardenedNote(title="keep my id")
        note.save()
        note_id = note.id
    headers = _token_headers(app, "alice", "alice-pass-123")

    response = TestClient(app).put(
        f"/api/v1/hardenednote/{note_id}", json={"id": 4242, "title": "renamed"}, headers=headers
    )
    assert response.status_code == 200
    assert response.json()["data"]["id"] == note_id
    with session_scope():
        assert HardenedNote.objects.get(id=note_id).title == "renamed"
        assert HardenedNote.objects.filter(id=4242).count() == 0
