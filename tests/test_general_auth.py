"""Tests for general-purpose session auth (outside /admin).

/api/auth/login|logout|me (fastframe.contrib.auth.views) and the
login_required/permission_required dependencies any app route can use
(fastframe.contrib.auth.dependencies) — same session cookie as the admin,
but without requiring can_access_admin.
"""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from fastframe.contrib.auth.dependencies import login_required, permission_required
from fastframe.contrib.auth.models import User
from fastframe.contrib.auth.views import get_auth_router
from fastframe.models import Model
from fastframe_orm.session import session_scope


@pytest.fixture
def app(miniproject_env):
    from fastframe_orm.engine import get_engine

    Model.metadata.create_all(bind=get_engine())

    fastapi_app = FastAPI()
    fastapi_app.include_router(get_auth_router())

    @fastapi_app.get("/whoami")
    def whoami(user=Depends(login_required)):
        return {"username": user.username}

    @fastapi_app.get("/reports")
    def reports(user=Depends(permission_required("reports.view_report"))):
        return {"username": user.username}

    with session_scope():
        for user in list(User.objects.all()):
            user.delete()

    return fastapi_app


@pytest.fixture
def client(app):
    return TestClient(app)


def _create_user(username="dana", password="s3cret-pass", *, can_access_admin=False):
    with session_scope():
        user = User(username=username, email=f"{username}@example.com", password="")
        user.set_password(password)
        user.can_access_admin = can_access_admin
        user.save()
        return user.id


def test_login_sets_cookie_and_unlocks_app_route(client):
    _create_user()

    login = client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert login.status_code == 200
    assert login.json()["data"]["username"] == "dana"

    who = client.get("/whoami")
    assert who.status_code == 200
    assert who.json()["username"] == "dana"


def test_login_does_not_require_admin_access(client):
    """Unlike /api/admin/login, this succeeds for a non-admin user."""
    _create_user(can_access_admin=False)
    login = client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert login.status_code == 200


def test_login_required_route_401_without_session(client):
    resp = client.get("/whoami")
    assert resp.status_code == 401


def test_me_endpoint(client):
    _create_user()
    client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    resp = client.get("/api/auth/me")
    assert resp.status_code == 200
    assert resp.json()["data"]["username"] == "dana"


def test_logout_clears_session(client):
    _create_user()
    client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert client.get("/whoami").status_code == 200

    client.post("/api/auth/logout")
    assert client.get("/whoami").status_code == 401


def test_permission_required_denies_without_permission(client):
    _create_user()
    client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    resp = client.get("/reports")
    assert resp.status_code == 403


def test_permission_required_allows_with_permission(client):
    with session_scope():
        user = User(username="rob", email="rob@example.com", password="")
        user.set_password("s3cret-pass")
        user.permissions = ["reports.view_report"]
        user.save()

    client.post("/api/auth/login", json={"username": "rob", "password": "s3cret-pass"})
    resp = client.get("/reports")
    assert resp.status_code == 200


def test_admin_session_also_works_on_general_routes(client):
    """One session, both surfaces: an admin-login cookie also passes
    login_required on a plain app route."""
    from fastframe.admin.auth import get_admin_auth_router

    client.app.include_router(get_admin_auth_router())
    _create_user(username="adminish", can_access_admin=True)

    login = client.post("/api/admin/login", json={"username": "adminish", "password": "s3cret-pass"})
    assert login.status_code == 200

    who = client.get("/whoami")
    assert who.status_code == 200
    assert who.json()["username"] == "adminish"


def test_invalidate_sessions_revokes_existing_cookie(client):
    """User.invalidate_sessions() makes a previously issued session cookie
    stop working immediately, without touching other users' sessions."""
    _create_user()
    client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert client.get("/whoami").status_code == 200

    with session_scope():
        user = User.objects.get(username="dana")
        user.invalidate_sessions()

    assert client.get("/whoami").status_code == 401


def test_inactive_user_session_rejected(client):
    _create_user()
    client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert client.get("/whoami").status_code == 200

    with session_scope():
        user = User.objects.get(username="dana")
        user.is_active = False
        user.save()

    assert client.get("/whoami").status_code == 401


# ----------------------------------------------------------------------
# Server-side sessions
# ----------------------------------------------------------------------


def _login(app, username="dana", password="s3cret-pass") -> TestClient:
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
    return client


def _cookie(client: TestClient) -> str:
    from fastframe.contrib.auth.dependencies import SESSION_COOKIE_NAME

    return client.cookies[SESSION_COOKIE_NAME]


def _with_cookie(app, key: str) -> TestClient:
    from fastframe.contrib.auth.dependencies import SESSION_COOKIE_NAME

    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, key)
    return client


def test_logout_revokes_the_session_server_side(app):
    """A copy of the cookie taken before logout (stolen, or another tab) is dead after it."""
    _create_user()
    client = _login(app)
    stolen = _cookie(client)
    assert client.post("/api/auth/logout").status_code == 200
    assert _with_cookie(app, stolen).get("/whoami").status_code == 401


def test_logout_ends_only_that_session(app):
    _create_user()
    laptop, phone = _login(app), _login(app)
    laptop.post("/api/auth/logout")
    assert laptop.get("/whoami").status_code == 401
    assert phone.get("/whoami").status_code == 200


def test_login_issues_a_fresh_key_planted_keys_stay_dead(app):
    """Session fixation: a key set before login never becomes authenticated."""
    _create_user()
    from fastframe.contrib.auth.dependencies import SESSION_COOKIE_NAME

    client = _with_cookie(app, "attacker-chosen-key")
    response = client.post("/api/auth/login", json={"username": "dana", "password": "s3cret-pass"})
    assert response.cookies[SESSION_COOKIE_NAME] != "attacker-chosen-key"
    assert _with_cookie(app, "attacker-chosen-key").get("/whoami").status_code == 401


def test_only_a_hash_of_the_key_is_stored(app):
    from fastframe.contrib.auth.access import UserSession
    from fastframe.contrib.auth.session import hash_session_key

    _create_user()
    key = _cookie(_login(app))
    with session_scope():
        stored = [row.key_hash for row in UserSession.objects.all()]
    assert stored == [hash_session_key(key)]
    assert key not in stored


def test_expired_session_is_rejected_and_pruned(app):
    from fastframe.contrib.auth.access import UserSession
    from fastframe.contrib.auth.session import create_session

    user_id = _create_user()
    with session_scope():
        expired = create_session(user_id, max_age=-1)
    assert _with_cookie(app, expired).get("/whoami").status_code == 401
    _login(app)  # creating a session prunes expired ones
    with session_scope():
        assert UserSession.objects.count() == 1


def test_deleting_the_user_deletes_their_sessions(app):
    from fastframe.contrib.auth.access import UserSession

    _create_user()
    _login(app)
    with session_scope():
        User.objects.get(username="dana").delete()
    with session_scope():
        assert UserSession.objects.count() == 0
