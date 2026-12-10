"""Privilege state kept in its own table, out of reach of generic CRUD.

``UserAccess`` holds everything that decides what a user may do:
superuser status, admin access, direct permission grants, and the session
version used for "log out everywhere". It is one row per user, keyed by the
user's primary key, and it is **never registered with** ``admin_site`` — so
neither the admin API nor the generic REST API (which only expose
registered models) can read or write it. Change it through
:func:`set_access`, ``manage.py createadminuser``, or the built-in
``User`` properties in trusted code.

A user without a row has no privileges. Ordinary sign-ups never create one.

The table follows ``AUTH_USER_MODEL``. For the built-in ``auth.User`` it is
registered (and migrated) automatically via ``fastframe.contrib.auth.models``.
A project with a custom user model adds one line to the ``models.py`` of the
app that defines it, after the user class::

    from fastframe.contrib.auth.access import UserAccess  # noqa: E402,F401

``manage.py check`` reports an error when that line is missing.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import relationship

from fastframe.models import Model, fields

ACCESS_TABLE = "auth_user_access"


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
    session_version = fields.IntegerField(
        default=0,
        help_text="Bumped to invalidate every session cookie issued so far.",
    )
    updated_at = fields.DateTimeField(auto_now=True, null=True, blank=True)

    class Meta:
        db_table = ACCESS_TABLE
        app_label = "auth"
        verbose_name = "User access"
        verbose_name_plural = "User access"

    def __repr__(self) -> str:
        return f"<UserAccess user={self.user_id} superuser={self.is_superuser} admin={self.can_access_admin}>"


# Expose the table on the built-in models module when that's the active user
# model, so migration ownership (which scans ``<app>.models``) assigns it to
# the auth app whichever of the two modules was imported first.
if _UserModel.__module__ == "fastframe.contrib.auth.models":
    import sys as _sys

    _sys.modules[_UserModel.__module__].UserAccess = UserAccess  # type: ignore[attr-defined]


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


def session_version(user: Any) -> int:
    """The user's current session version (0 when there is no row)."""
    if isinstance(user, Model):
        row = get_access(user)
        return int(row.session_version or 0) if row is not None else 0
    return int(getattr(user, "session_version", 0) or 0)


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
        row = UserAccess(is_superuser=False, can_access_admin=False, permissions=[], session_version=0)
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
    """Make every session cookie issued to ``user`` so far stop working."""
    row = ensure_access(user)
    row.session_version = int(row.session_version or 0) + 1


# ----------------------------------------------------------------------
# Moving pre-0.2 data out of user_data
# ----------------------------------------------------------------------

#: Keys FastFrame <= 0.1.x stored privileges under, inside ``user_data``.
LEGACY_KEYS = ("admin_access", "superuser", "permissions", "session_version")


def move_legacy_privileges(*, apply: bool = False) -> list[dict[str, Any]]:
    """Move privilege keys out of every user's ``user_data`` into ``UserAccess``.

    Must run inside a session (``session_scope()``), after the
    ``auth_user_access`` table has been migrated. Returns one report entry
    per user that had legacy keys. With ``apply=False`` (the default)
    nothing is written — review the report first: until this release
    ``user_data`` was writable through the admin and REST APIs, so a key
    found there may have been set by someone who should not have it.

    Merging is additive: flags are OR-ed with any existing row, permission
    lists are unioned, and the larger session version wins (so existing
    session cookies stay valid). The legacy keys are then removed from
    ``user_data`` so they can never be read again by mistake.
    """
    from . import get_user_model

    user_model = get_user_model()
    report: list[dict[str, Any]] = []
    for user in user_model.objects.all():
        data = dict(getattr(user, "user_data", None) or {})
        legacy = {key: data.pop(key) for key in LEGACY_KEYS if key in data}
        if not legacy:
            continue
        report.append({"user": str(user), "pk": getattr(user, _user_pk_name()), "legacy": legacy})
        if not apply:
            continue

        row = ensure_access(user)
        if legacy.get("superuser"):
            row.is_superuser = True
        if legacy.get("admin_access"):
            row.can_access_admin = True
        perms = legacy.get("permissions")
        if isinstance(perms, list) and perms:
            row.permissions = sorted(set(row.permissions or []) | {str(p) for p in perms})
        try:
            legacy_version = int(legacy.get("session_version", 0) or 0)
        except (TypeError, ValueError):
            legacy_version = 0
        row.session_version = max(int(row.session_version or 0), legacy_version)
        user.user_data = data  # type: ignore[attr-defined]  # new dict: marks the JSON column changed
        user.save()
    return report


def _user_pk_name() -> str:
    from fastframe.admin.serializers import get_pk_name

    return get_pk_name(_UserModel)


__all__ = [
    "ACCESS_TABLE",
    "LEGACY_KEYS",
    "move_legacy_privileges",
    "UserAccess",
    "get_access",
    "is_superuser",
    "can_access_admin",
    "direct_permissions",
    "session_version",
    "ensure_access",
    "set_access",
    "invalidate_sessions",
]
