"""Built-in routes that touch the (synchronous) database run in the
threadpool, so one slow request can't stall the event loop for everyone."""

from __future__ import annotations

import asyncio
import inspect
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute


def _routers():
    from fastframe.admin.api import get_admin_api_router
    from fastframe.admin.auth import get_admin_auth_router
    from fastframe.api import get_rest_auth_router
    from fastframe.contrib.auth.views import get_auth_router

    return [get_admin_api_router(), get_admin_auth_router(), get_rest_auth_router(), get_auth_router()]


def test_no_builtin_database_route_is_async(miniproject_env):
    async_routes = [
        f"{sorted(route.methods)} {route.path}"
        for router in _routers()
        for route in router.routes
        if isinstance(route, APIRoute) and inspect.iscoroutinefunction(route.endpoint)
    ]
    assert async_routes == []


def test_slow_login_does_not_block_other_requests(miniproject_env, monkeypatch):
    """While one login burns CPU/IO in authenticate(), the event loop still
    answers other requests."""
    import fastframe.contrib.auth as auth_module
    from fastframe.contrib.auth.views import get_auth_router

    def slow_authenticate(username, password):
        time.sleep(0.6)
        return None

    monkeypatch.setattr(auth_module, "authenticate", slow_authenticate)
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_ENABLED", False)

    app = FastAPI()
    app.include_router(get_auth_router())

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    async def scenario() -> float:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            started = time.perf_counter()
            login = asyncio.create_task(client.post("/api/auth/login", json={"username": "u", "password": "p"}))
            await asyncio.sleep(0.05)  # let the login reach authenticate()
            assert (await client.get("/ping")).status_code == 200
            elapsed = time.perf_counter() - started
            assert (await login).status_code == 401
            return elapsed

    # Blocked, /ping would wait for the whole 0.6s login.
    assert asyncio.run(scenario()) < 0.4


@pytest.mark.parametrize("body", ["not json", "[1, 2]"])
def test_login_still_rejects_bad_bodies(miniproject_env, body):
    from fastapi.testclient import TestClient

    from fastframe.contrib.auth.views import get_auth_router

    app = FastAPI()
    app.include_router(get_auth_router())
    response = TestClient(app).post("/api/auth/login", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 400
