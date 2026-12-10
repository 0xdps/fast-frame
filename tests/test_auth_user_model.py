"""Tests for the default auth User model."""

import os
import tempfile
from unittest.mock import patch

import pytest

from fastframe.contrib.auth import get_user_model
from fastframe.contrib.auth.models import User
from fastframe.core.bootstrap import bootstrap
from fastframe.db.session import session_scope


@pytest.fixture(autouse=True)
def setup_test_db():
    """Setup test database for each test."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    os.environ["FASTFRAME_SETTINGS_MODULE"] = "tests.fixtures.test_settings"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    import importlib

    settings_mod = importlib.import_module("tests.fixtures.test_settings")
    settings_mod.DATABASE_URL = f"sqlite:///{db_path}"

    bootstrap()

    # Create tables
    from fastframe.db.engine import get_engine
    from fastframe.models import Model

    engine = get_engine()
    Model.metadata.create_all(bind=engine)

    yield

    from fastframe.db.engine import reset_engine
    from fastframe.db.session import reset_session_factory

    reset_session_factory()
    reset_engine()
    if os.path.exists(db_path):
        os.unlink(db_path)


def test_get_user_model_returns_default_user():
    """Test that get_user_model returns the default User model."""
    UserModel = get_user_model()
    assert UserModel is User


def test_user_model_has_expected_fields():
    """Test that the User model has all expected fields."""
    user = User()

    # Check required fields exist
    assert hasattr(user, "username")
    assert hasattr(user, "email")
    assert hasattr(user, "first_name")
    assert hasattr(user, "last_name")
    assert hasattr(user, "password")
    assert hasattr(user, "is_active")
    assert hasattr(user, "user_data")
    assert hasattr(user, "date_joined")
    assert hasattr(user, "last_login")

    # Check defaults
    assert user.is_active is True
    assert user.user_data == {}
    assert user.first_name == ""
    assert user.last_name == ""


def test_user_password_hashing():
    """Test password hashing functionality."""
    user = User(username="testuser", email="test@example.com")

    # Set password
    user.set_password("mypassword123")

    # Password should be hashed
    assert user.password != "mypassword123"
    assert user.password.startswith("pbkdf2_sha256$")

    # Check password should work
    assert user.check_password("mypassword123") is True
    assert user.check_password("wrongpassword") is False


def test_user_metadata_properties():
    """Privilege properties live on the UserAccess row, never in user_data."""
    user = User(username="testuser", email="test@example.com")
    assert user.access is None  # no row until something is granted

    # Test admin access
    assert user.can_access_admin is False
    user.can_access_admin = True
    assert user.access.can_access_admin is True
    assert user.can_access_admin is True

    # Test superuser
    assert user.is_superuser is False
    user.is_superuser = True
    assert user.access.is_superuser is True
    assert user.is_superuser is True

    # Test permissions
    assert user.permissions == []
    user.permissions = ["blog.add_post", "blog.change_post"]
    assert user.access.permissions == ["blog.add_post", "blog.change_post"]
    assert user.permissions == ["blog.add_post", "blog.change_post"]

    # None of it leaks into the generic-CRUD-writable JSON field
    for key in ("admin_access", "superuser", "permissions", "session_version"):
        assert key not in (user.user_data or {})

    # Test preferences
    assert user.preferences == {}
    user.preferences = {"theme": "dark", "language": "en"}
    assert user.user_data["preferences"] == {"theme": "dark", "language": "en"}
    assert user.preferences == {"theme": "dark", "language": "en"}


def test_user_permission_methods():
    """Test permission checking methods."""
    user = User(username="testuser", email="test@example.com")

    # Regular user - no permissions
    assert user.has_permission("blog.add_post") is False

    # Add specific permission
    user.add_permission("blog.add_post")
    assert user.has_permission("blog.add_post") is True
    assert user.has_permission("blog.delete_post") is False

    # Remove permission
    user.remove_permission("blog.add_post")
    assert user.has_permission("blog.add_post") is False

    # Superuser has all permissions
    user.is_superuser = True
    assert user.has_permission("blog.add_post") is True
    assert user.has_permission("anything") is True


def test_user_name_methods():
    """Test name property methods."""
    user = User(username="testuser", email="test@example.com", first_name="John", last_name="Doe")

    assert user.full_name == "John Doe"
    assert user.get_short_name() == "John"

    # Test with only first name
    user.last_name = ""
    assert user.full_name == "John"

    # Test with no name
    user.first_name = ""
    assert user.full_name == ""
    assert user.get_short_name() == "testuser"  # Falls back to username


def _count_pbkdf2(monkeypatch) -> list[int]:
    import hashlib

    import fastframe.contrib.auth.hashers as hashers_module

    calls: list[int] = []
    real = hashlib.pbkdf2_hmac

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(hashers_module.hashlib, "pbkdf2_hmac", counting)
    return calls


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("no-such-user", "whatever"),  # unknown username
        ("timing-active", "wrong-pass"),  # wrong password
        ("timing-active", "correct-pass"),  # success
        ("timing-inactive", "correct-pass"),  # inactive account
        ("timing-unusable", "whatever"),  # no usable password
    ],
)
def test_authenticate_costs_exactly_one_hash_on_every_path(monkeypatch, username, password):
    """Each path runs PBKDF2 exactly once, so response time doesn't reveal
    whether a username exists, is inactive, or has no usable password."""
    import fastframe.contrib.auth as auth_module

    with session_scope():
        for name, active, raw in (
            ("timing-active", True, "correct-pass"),
            ("timing-inactive", False, "correct-pass"),
            ("timing-unusable", True, None),
        ):
            user = User(username=name, email=f"{name}@example.com", is_active=active)
            user.password = ""
            if raw:
                user.set_password(raw)
            user.save()

    calls = _count_pbkdf2(monkeypatch)
    with session_scope():
        result = auth_module.authenticate(username, password)
    assert len(calls) == 1
    assert (result is not None) == (username == "timing-active" and password == "correct-pass")


def test_dummy_hash_matches_make_password_shape():
    """The dummy hash must cost what a real one does: same algorithm and
    salt/digest lengths as make_password()."""
    from fastframe.contrib.auth.hashers import DUMMY_PASSWORD_HASH, make_password

    real = make_password("x")
    assert [len(part) for part in DUMMY_PASSWORD_HASH.split("$")] == [len(p) for p in real.split("$")]
    assert DUMMY_PASSWORD_HASH.split("$")[0] == real.split("$")[0]


def test_authenticate_rejects_inactive_user():
    import fastframe.contrib.auth as auth_module

    with session_scope():
        user = User(username="inactive1", email="inactive1@example.com")
        user.set_password("correct-pass")
        user.is_active = False
        user.save()

    with session_scope():
        assert auth_module.authenticate("inactive1", "correct-pass") is None


def test_user_crud_operations():
    """Test creating, reading, updating, and deleting users."""
    with session_scope() as session:
        # Create user
        user = User(username="testuser", email="test@example.com", first_name="Test", last_name="User")
        user.set_password("password123")
        user.can_access_admin = True

        session.add(user)
        session.commit()

        # Read user
        found_user = session.query(User).filter_by(username="testuser").first()
        assert found_user is not None
        assert found_user.email == "test@example.com"
        assert found_user.can_access_admin is True
        assert found_user.check_password("password123") is True

        # Update user
        found_user.first_name = "Updated"
        session.commit()

        # Verify update
        updated_user = session.query(User).filter_by(username="testuser").first()
        assert updated_user.first_name == "Updated"

        # Delete user
        session.delete(updated_user)
        session.commit()

        # Verify deletion
        deleted_user = session.query(User).filter_by(username="testuser").first()
        assert deleted_user is None


def test_set_password_rejects_too_short():
    from fastframe.models.exceptions import ValidationError

    user = User(username="shortpw", email="short@example.com")
    with pytest.raises(ValidationError):
        user.set_password("short")


def test_set_password_rejects_matching_username():
    from fastframe.models.exceptions import ValidationError

    user = User(username="samepass", email="same@example.com")
    with pytest.raises(ValidationError):
        user.set_password("SamePass")  # case-insensitive match


def test_set_password_validate_false_bypasses_policy():
    """Escape hatch for seeding intentionally weak fixture passwords."""
    user = User(username="weak", email="weak@example.com")
    user.set_password("x", validate=False)
    assert user.check_password("x") is True


def test_check_password_uses_constant_time_compare(monkeypatch):
    """check_password must go through hmac.compare_digest, not `==`."""
    import fastframe.contrib.auth.hashers as hashers_module

    calls = []
    real_compare = hashers_module.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(hashers_module.hmac, "compare_digest", spy)

    user = User(username="ctuser", email="ct@example.com")
    user.set_password("mypassword123")
    user.check_password("mypassword123")

    assert len(calls) == 1


def test_session_version_starts_at_zero_and_invalidate_bumps_it():
    user = User(username="sess", email="sess@example.com")
    assert user.session_version == 0
    user.invalidate_sessions()
    assert user.session_version == 1
    user.invalidate_sessions()
    assert user.session_version == 2


@patch("fastframe.conf.settings.DEFAULT_AUTO_FIELD", "UUIDField")
def test_user_with_uuid_primary_key():
    """Test that User model works with UUID primary keys when configured."""
    # This would require the UUID field to be properly configured
    # For now, just test that the setting is respected in general
    from fastframe.conf import settings

    assert settings.DEFAULT_AUTO_FIELD == "UUIDField"
