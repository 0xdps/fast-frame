"""PBKDF2 password hashes: cost, format, and upgrading old hashes at login."""

from __future__ import annotations

import pytest

from fastframe.contrib.auth import hashers
from fastframe.contrib.auth.hashers import check_password, make_password, password_needs_rehash


def test_production_default_is_owasp_600k(monkeypatch):
    from conftest import REAL_HASH_ITERATIONS

    from fastframe.conf import global_settings

    assert global_settings.PASSWORD_HASH_ITERATIONS == 600_000
    monkeypatch.setattr(hashers, "hash_iterations", REAL_HASH_ITERATIONS)
    assert hashers.hash_iterations() == 600_000


def test_hash_records_its_iteration_count():
    algorithm, iterations, salt, digest = make_password("s3cret-pass", iterations=1234).split("$")
    assert (algorithm, iterations) == ("pbkdf2_sha256", "1234")
    assert len(salt) == 32 and len(digest) == 64


def test_hash_made_with_other_count_still_verifies(monkeypatch):
    encoded = make_password("s3cret-pass", iterations=500)
    monkeypatch.setattr(hashers, "hash_iterations", lambda: 5000)
    assert check_password("s3cret-pass", encoded)
    assert not check_password("wrong", encoded)
    assert password_needs_rehash(encoded)
    assert not password_needs_rehash(make_password("x"))


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "pbkdf2_sha256$abc$deadbeef",  # 0.1.x format, no iteration count
        "pbkdf2_sha256$many$salt$digest",
        "pbkdf2_sha256$0$salt$digest",
        "md5$1000$salt$digest",
    ],
)
def test_malformed_or_foreign_hashes_never_verify(encoded):
    assert not check_password("anything", encoded)
    assert not password_needs_rehash(encoded)


@pytest.fixture
def user_model(miniproject_env):
    from fastframe.contrib.auth.models import User
    from fastframe.models import Model
    from fastframe_orm.engine import get_engine
    from fastframe_orm.session import session_scope

    Model.metadata.create_all(bind=get_engine())
    with session_scope():
        User.objects.all().delete()
    return User


def _stored_hash(user_model, username: str) -> str:
    from fastframe_orm.session import session_scope

    with session_scope():
        return user_model.objects.get(username=username).password


def test_login_upgrades_a_weaker_hash(user_model, monkeypatch):
    from fastframe.contrib.auth import authenticate
    from fastframe_orm.session import session_scope

    with session_scope():
        user = user_model(username="old", email="old@example.com")
        user.password = make_password("s3cret-pass", iterations=500)
        user.save()

    monkeypatch.setattr(hashers, "hash_iterations", lambda: 2000)
    with session_scope():
        assert authenticate("old", "wrong-pass") is None
    assert _stored_hash(user_model, "old").split("$")[1] == "500"  # not on a failed login

    with session_scope():
        assert authenticate("old", "s3cret-pass") is not None
    upgraded = _stored_hash(user_model, "old")
    assert upgraded.split("$")[1] == "2000"
    assert check_password("s3cret-pass", upgraded)


def test_login_leaves_a_current_hash_alone(user_model):
    from fastframe.contrib.auth import authenticate
    from fastframe_orm.session import session_scope

    with session_scope():
        user = user_model(username="cur", email="cur@example.com")
        user.set_password("s3cret-pass")
        user.save()
    before = _stored_hash(user_model, "cur")
    with session_scope():
        assert authenticate("cur", "s3cret-pass") is not None
    assert _stored_hash(user_model, "cur") == before
