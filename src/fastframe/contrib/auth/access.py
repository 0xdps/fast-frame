"""Privilege and session state kept in their own tables, out of reach of generic CRUD.

``UserAccess`` holds everything that decides what a user may do:
superuser status, admin access and direct permission grants. It is one row
per user, keyed by the user's primary key. ``UserSession`` holds one row
per signed-in browser session (see :mod:`fastframe.contrib.auth.session`).
Neither is **ever registered with** ``admin_site`` — so neither the admin
API nor the generic REST API (which only expose registered models) can read
or write them. Change it through
:func:`set_access`, ``manage.py createadminuser``, or the built-in
``User`` properties in trusted code.

A user without a row has no privileges. Ordinary sign-ups never create one.

The table follows ``AUTH_USER_MODEL``. For the built-in ``auth.User`` it is
registered (and migrated) automatically via ``fastframe.contrib.auth.models``.
A project with a custom user model adds one line to the ``models.py`` of the
app that defines it, after the user class::

    from fastframe.contrib.auth.access import UserAccess, UserSession  # noqa: E402,F401

``manage.py check`` reports an error when that line is missing.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import relationship

from fastframe.models import Model, fields

ACCESS_TABLE = "auth_user_access"
SESSIONS_TABLE = "auth_sessions"


def _active_user_model() -> type[Model]:
    from . import get_user_model

    return get_user_model()


_UserModel = _active_user_model()

# ``user.access``: scalar, eager-loaded (one LEFT JOIN when a user is loaded,
# so the flags stay readable after the session closes), and cascading, so
# ``user.access = UserAccess(...)`` on an unsaved user is inserted together
# with it. Installed before ``UserAccess`` exists (the lambda defers the
# lookup); the ForeignKey's ``related_name="access"`` then pairs with it
# instead of creating its own lazy reverse relationship.
if "access" not in _UserModel.__dict__:
    _UserModel.access = relationship(  # type: ignore[attr-defined]
        lambda: UserAccess,
        uselist=False,
        lazy="joined",
        cascade="all, delete-orphan",
        back_populates="user",
    )


class UserAccess(Model):
    """Privileges for one user. Absent row = no privileges."""

    user_id = fields.ForeignKey(_UserModel, primary_key=True, on_delete="CASCADE", related_name="access")
    is_superuser = fields.BooleanField(default=False)
    can_access_admin = fields.BooleanField(default=False)
    permissions = fields.JSONField(
        default=list,
        help_text="Direct permission grants, e.g. ['blog.change_post'].",
    )
    updated_at = fields.DateTimeField(auto_now=True, null=True, blank=True)

    class Meta:
        db_table = ACCESS_TABLE
        app_label = "auth"
        verbose_name = "User access"
        verbose_name_plural = "User access"

    def __repr__(self) -> str:
        return f"<UserAccess user={self.user_id} superuser={self.is_superuser} admin={self.can_access_admin}>"


class UserSession(Model):
    """One signed-in browser session. Deleting the row signs it out.

    The cookie holds a random key; only its SHA-256 is stored, so a
    database leak doesn't hand out live sessions.
    """

    key_hash = fields.CharField(max_length=64, primary_key=True)
    user_id = fields.ForeignKey(_UserModel, on_delete="CASCADE")
    created_at = fields.DateTimeField(auto_now_add=True, null=True, blank=True)
    expires_at = fields.IntegerField(help_text="Unix time after which the session is invalid.")

    class Meta:
        db_table = SESSIONS_TABLE
        app_label = "auth"

    def __repr__(self) -> str:
        return f"<UserSession user={self.user_id} expires_at={self.expires_at}>"


# Expose the tables on the built-in models module when that's the active user
# model, so migration ownership (which scans ``<app>.models``) assigns it to
# the auth app whichever of the two modules was imported first.
if _UserModel.__module__ == "fastframe.contrib.auth.models":
    import sys as _sys

    _sys.modules[_UserModel.__module__].UserAccess = UserAccess  # type: ignore[attr-defined]
    _sys.modules[_UserModel.__module__].UserSession = UserSession  # type: ignore[attr-defined]


# ----------------------------------------------------------------------
# Reading privileges — accept a live user instance or a session snapshot
# ----------------------------------------------------------------------


def get_access(user: Any) -> UserAccess | None:
    """The user's ``UserAccess`` row, or ``None`` if it has none."""
    if not isinstance(user, Model):
        return None
    return getattr(user, "access", None)


def _flag(user: Any, name: str) -> bool:
    if user is None:
        return False
    if isinstance(user, Model):
        row = get_access(user)
        return bool(row is not None and getattr(row, name))
    # Session/token snapshots (SimpleNamespace) carry already-resolved flags.
    return bool(getattr(user, name, False))


def is_superuser(user: Any) -> bool:
    """True if ``user`` (instance or snapshot) is a superuser."""
    return _flag(user, "is_superuser")


def can_access_admin(user: Any) -> bool:
    """True if ``user`` (instance or snapshot) may use the admin."""
    return _flag(user, "can_access_admin")


def direct_permissions(user: Any) -> list[str]:
    """Permission strings granted to ``user`` directly (not via groups)."""
    if isinstance(user, Model):
        row = get_access(user)
        return list(row.permissions or []) if row is not None else []
    return list(getattr(user, "permissions", None) or [])


# ----------------------------------------------------------------------
# Changing privileges — trusted code only
# ----------------------------------------------------------------------


def ensure_access(user: Model) -> UserAccess:
    """Return the user's row, attaching a new one if it has none.

    Works on unsaved users too: the row is inserted with the user on the
    next flush. Saving is the caller's job, as with any attribute change.
    """
    row = get_access(user)
    if row is None:
        row = UserAccess(is_superuser=False, can_access_admin=False, permissions=[])
        user.access = row  # type: ignore[attr-defined]
    return row


_UNSET: Any = object()


def set_access(
    user: Model,
    *,
    superuser: bool = _UNSET,
    admin: bool = _UNSET,
    permissions: list[str] = _UNSET,
) -> UserAccess:
    """Grant or revoke privileges on ``user``. Unpassed values are unchanged."""
    row = ensure_access(user)
    if superuser is not _UNSET:
        row.is_superuser = bool(superuser)
    if admin is not _UNSET:
        row.can_access_admin = bool(admin)
    if permissions is not _UNSET:
        row.permissions = list(permissions)
    return row


def invalidate_sessions(user: Model) -> None:
    """Sign ``user`` out of every browser session, now."""
    from fastframe.admin.serializers import get_pk_name

    from .session import delete_user_sessions

    delete_user_sessions(getattr(user, get_pk_name(type(user))))


__all__ = [
    "ACCESS_TABLE",
    "SESSIONS_TABLE",
    "UserAccess",
    "UserSession",
    "get_access",
    "is_superuser",
    "can_access_admin",
    "direct_permissions",
    "ensure_access",
    "set_access",
    "invalidate_sessions",
]
