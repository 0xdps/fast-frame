"""General-purpose, session-cookie-based auth for *any* FastAPI route.

This is the shared engine behind both the admin's login/logout/me
(:mod:`fastframe.admin.auth`, which additionally requires
``can_access_admin``) and the plain ``/api/auth/login`` endpoints
(:mod:`fastframe.contrib.auth.views`) — same session cookie, same
server-side session lookup (:mod:`fastframe.contrib.auth.session`). App code can depend on
:func:`get_current_user`, :func:`login_required`, or
:func:`permission_required` directly in its own routers, without going
through admin at all::

    from fastframe.contrib.auth.dependencies import login_required

    @router.get("/my-profile")
    def my_profile(user: Any = Depends(login_required)):
        return {"username": user.username}
"""

from __future__ import annotations

import types
from typing import Any

from fastapi import HTTPException, Request, Response

# Same cookie for the admin ("/api/admin/login", additionally gated on
# can_access_admin) and general-purpose ("/api/auth/login") logins — one
# session serves both surfaces.
SESSION_COOKIE_NAME = "ff_session"


def _debug_setting() -> bool:
    try:
        from fastframe.conf import settings

        return bool(getattr(settings, "DEBUG", False))
    except (ImportError, AttributeError):
        return False


def snapshot_user(user: Any) -> Any:
    """Copy the fields we need off a live user into a session-free snapshot.

    Includes the *flattened* effective permission set (own + every group's)
    computed now, while ``user`` is still attached to a session — the
    snapshot itself has no ``.groups`` relationship to walk later.
    """
    from fastframe.admin.serializers import get_pk_name

    from .access import can_access_admin, is_superuser
    from .permissions import get_effective_permissions

    pk_name = get_pk_name(type(user))
    return types.SimpleNamespace(
        id=getattr(user, pk_name, None),
        username=getattr(user, "username", None),
        email=getattr(user, "email", None),
        is_active=bool(getattr(user, "is_active", True)),
        is_superuser=is_superuser(user),
        can_access_admin=can_access_admin(user),
        permissions=get_effective_permissions(user),
    )


def get_current_user(request: Request) -> Any | None:
    """Return the authenticated user for this request, or ``None``.

    Looks the session cookie up in the session table (it must exist and be
    unexpired), then loads and snapshots the user, who must be active.
    Never raises — use :func:`login_required` or
    :func:`permission_required` as a route dependency to enforce auth.
    """
    key = request.cookies.get(SESSION_COOKIE_NAME)
    if not key:
        return None

    from fastframe.admin.serializers import get_pk_name
    from fastframe_orm.session import session_scope

    from . import get_user_model
    from .session import get_session_user_id

    user_model = get_user_model()
    pk_name = get_pk_name(user_model)
    try:
        with session_scope():
            user_id = get_session_user_id(key)
            if user_id is None:
                return None
            user = user_model.objects.get(**{pk_name: user_id})
            if not getattr(user, "is_active", True):
                return None
            return snapshot_user(user)
    except Exception:  # noqa: BLE001 - any lookup failure => no session user
        return None


def login_required(request: Request) -> Any:
    """FastAPI dependency: require *any* active, logged-in user.

    Unlike :func:`fastframe.admin.auth.require_admin_user`, this does not
    check ``can_access_admin`` — any active user with a valid session
    cookie passes.

    Raises:
        HTTPException(401): No valid session.
    """
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


def permission_required(perm: str):
    """Build a FastAPI dependency requiring ``login_required`` plus ``perm``.

    Args:
        perm: A permission string, e.g. ``"blog.change_post"`` (see
            :mod:`fastframe.contrib.auth.permissions`). Superusers always
            pass regardless of ``perm``.

    Example:
        @router.post("/posts/{id}/publish")
        def publish(id: int, user=Depends(permission_required("blog.change_post"))):
            ...
    """

    def dependency(request: Request) -> Any:
        from .permissions import user_has_perm

        user = login_required(request)
        if not user_has_perm(user, perm):
            raise HTTPException(status_code=403, detail=f"Missing permission: {perm}")
        return user

    return dependency


def start_session(response: Response, *, user_id: Any) -> None:
    """Create a server-side session for ``user_id`` and set its cookie.

    A fresh key on every login, so a key planted before login (session
    fixation) never becomes authenticated.
    """
    from fastframe_orm.session import session_scope

    from .session import create_session, session_max_age

    with session_scope():
        key = create_session(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=key,
        max_age=session_max_age(),
        httponly=True,
        samesite="lax",
        secure=not _debug_setting(),
        path="/",
    )


def end_session(request: Request, response: Response) -> None:
    """Delete this request's server-side session and clear its cookie."""
    from fastframe_orm.session import session_scope

    from .session import delete_session

    key = request.cookies.get(SESSION_COOKIE_NAME)
    if key:
        with session_scope():
            delete_session(key)
    clear_session_cookie(response)


def clear_session_cookie(response: Response) -> None:
    """Clear the shared session cookie (without touching the server side)."""
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")


__all__ = [
    "SESSION_COOKIE_NAME",
    "snapshot_user",
    "get_current_user",
    "login_required",
    "permission_required",
    "start_session",
    "end_session",
    "clear_session_cookie",
]
