"""List filters are an allow-list, secrets can't be filtered/sorted/searched,
and LIKE wildcards in user input match literally.

Reproduces the password-hash oracle that remained after the user-access
change: any model with a ForeignKey to User let a token holder filter on
``author__password__startswith=...`` and read the answer from ``total``.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastframe.admin import ensure_audit_log_registered
from fastframe.admin.api import get_admin_api_router
from fastframe.admin.site import AdminSite, ModelAdmin
from fastframe.api import get_rest_api_router, get_rest_auth_router
from fastframe.contrib.auth.models import User
from fastframe.contrib.auth.tokens import Token  # noqa: F401 - registers the table
from fastframe.core.ratelimit import reset_rate_limiters
from fastframe.models import Model, fields
from fastframe_orm.session import session_scope


class FaArticle(Model):
    title = fields.CharField(max_length=100)
    status = fields.CharField(max_length=10, choices=[("draft", "Draft"), ("live", "Live")], default="draft")
    secret = fields.CharField(max_length=100, write_only=True, default="")
    author_id = fields.ForeignKey(User, null=True, blank=True, on_delete="SET_NULL")

    class Meta:
        db_table = "fa_articles"
        ordering = ["title"]


class FaArticleAdmin(ModelAdmin):
    list_filter = ["status", "secret"]  # "secret" is write-only: must be dropped
    filter_fields = ["title"]


class FaReadOnly(Model):
    owner_id = fields.ForeignKey(User, null=True, blank=True, on_delete="SET_NULL")

    class Meta:
        db_table = "fa_read_only"


class FaReadOnlyAdmin(ModelAdmin):
    has_add_permission = False
    has_change_permission = False


site = AdminSite(name="filter-allowlist")
site.register(FaArticle, FaArticleAdmin)
site.register(FaReadOnly, FaReadOnlyAdmin)


@pytest.fixture
def client(miniproject_env, monkeypatch):
    from fastframe_orm.engine import get_engine

    monkeypatch.setattr("fastframe.admin.api.admin_site", site)
    ensure_audit_log_registered()
    Model.metadata.create_all(bind=get_engine())
    reset_rate_limiters()
    with session_scope():
        for model in (FaArticle, FaReadOnly, User):
            for obj in list(model.objects.all()):
                obj.delete()
        root = User(username="root", email="root@example.com", password="")
        root.set_password("root-pass-123")
        root.save()
        alice = User(username="alice", email="alice@example.com", password="")
        alice.set_password("alice-pass-123")
        alice.save()
        for title, status, secret in [
            ("100% cotton", "live", "s1"),
            ("1000 cotton", "draft", "s3"),
            ("snake_case", "live", "s2"),
            ("snakeXcase", "draft", "s0"),
        ]:
            FaArticle(title=title, status=status, secret=secret, author_id=root.id).save()

    app = FastAPI()
    app.include_router(get_rest_auth_router())
    app.include_router(get_rest_api_router())
    app.include_router(get_admin_api_router())
    test_client = TestClient(app)
    token = test_client.post("/api/auth/token", json={"username": "alice", "password": "alice-pass-123"})
    test_client.headers["Authorization"] = f"Bearer {token.json()['data']['token']}"
    return test_client


def _titles(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()["data"]]


def test_relationship_path_filter_is_rejected(client):
    """The 0.1.x hash oracle through a ForeignKey to User."""
    response = client.get("/api/v1/faarticle", params={"author__password__startswith": "pbkdf2_sha256$"})
    assert response.status_code == 400
    assert "author__password__startswith" in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    "key",
    ["status__in", "title__startswith", "no_such_field", "__class__", "objects", "secret", "author_id"],
)
def test_unlisted_keys_and_lookups_are_rejected(client, key):
    response = client.get("/api/v1/faarticle", params={key: "x"})
    assert response.status_code == 400
    assert response.json()["detail"]["allowed"] == ["status", "title"]


def test_listed_filters_still_work(client):
    assert sorted(_titles(client.get("/api/v1/faarticle", params={"status": "live"}))) == [
        "100% cotton",
        "snake_case",
    ]
    assert sorted(_titles(client.get("/api/v1/faarticle", params={"status": ["live", "draft"]}))) == sorted(
        ["100% cotton", "1000 cotton", "snake_case", "snakeXcase"]
    )


def test_filter_fields_allow_api_only_filters(client):
    assert _titles(client.get("/api/v1/faarticle", params={"title": "snake"})) == ["snakeXcase", "snake_case"]


def test_write_only_field_not_in_filter_drawer_or_schema(client):
    names = [f["name"] for f in client.get("/api/v1/faarticle/filters").json()["data"]]
    assert names == ["status"]
    schema = {m["resource"]: m for m in client.get("/api/v1/schema").json()["models"]}
    assert schema["faarticle"]["listFilter"] == ["status"]


def test_sorting_on_write_only_field_is_ignored(client):
    default = _titles(client.get("/api/v1/faarticle"))
    by_secret = _titles(client.get("/api/v1/faarticle", params={"sortField": "secret", "sortOrder": "DESC"}))
    assert by_secret == default == sorted(default)


def test_like_wildcards_match_literally(client):
    # "%" and "_" used to be LIKE wildcards: "100%" matched "1000 cotton",
    # "snake_case" matched "snakeXcase".
    assert _titles(client.get("/api/v1/faarticle", params={"title": "100%"})) == ["100% cotton"]
    assert _titles(client.get("/api/v1/faarticle", params={"title": "snake_case"})) == ["snake_case"]


def test_orm_lookups_escape_wildcards(client):
    with session_scope():
        assert FaArticle.objects.filter(title__startswith="100%").count() == 1
        assert FaArticle.objects.filter(title__icontains="E_C").count() == 1
        assert FaArticle.objects.filter(title__iexact="SNAKE_CASE").count() == 1
        assert FaArticle.objects.filter(title__endswith="cotton").count() == 2


def test_fk_choices_do_not_search_passwords(client):
    response = client.get("/api/v1/faarticle/choices/author_id", params={"q": "pbkdf2_sha256$"})
    assert response.status_code == 200
    assert response.json()["data"] == []
    labels = [o["label"] for o in client.get("/api/v1/faarticle/choices/author_id", params={"q": "ali"}).json()["data"]]
    assert labels == ["alice"]


def test_fk_choices_need_add_or_change_permission(client):
    assert client.get("/api/v1/fareadonly/choices/owner_id").status_code == 403
