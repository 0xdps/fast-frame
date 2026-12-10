"""Cross-origin request forgery protection (fastframe.middleware.csrf)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastframe.middleware.csrf import CrossOriginProtectionMiddleware, is_cross_origin


@pytest.fixture
def client(monkeypatch) -> TestClient:
    monkeypatch.setattr("fastframe.conf.settings.CSRF_TRUSTED_ORIGINS", ["https://app.example.com"], raising=False)
    monkeypatch.setattr("fastframe.conf.settings.CORS_ALLOWED_ORIGINS", ["https://spa.example.com", "*"], raising=False)
    app = FastAPI()
    app.add_middleware(CrossOriginProtectionMiddleware)

    @app.post("/transfer")
    def transfer():
        return {"ok": True}

    @app.get("/balance")
    def balance():
        return {"ok": True}

    return TestClient(app, base_url="https://bank.example.com")


COOKIE = {"Cookie": "ff_session=abc"}


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site", **COOKIE},
        {"Sec-Fetch-Site": "same-site", "Origin": "https://evil.bank.example.com", **COOKIE},  # sibling subdomain
        {"Origin": "https://evil.example.net", **COOKIE},  # older browser: no Sec-Fetch-Site
        {"Origin": "null", **COOKIE},  # sandboxed iframe / data: URL
        {"Sec-Fetch-Site": "cross-site"},  # login CSRF: no cookie yet
    ],
)
def test_forged_unsafe_requests_are_rejected(client, headers):
    response = client.post("/transfer", headers=headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "Cross-origin request blocked."}


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://bank.example.com", **COOKIE},
        {"Sec-Fetch-Site": "none", **COOKIE},  # typed into the address bar
        {"Origin": "https://bank.example.com", **COOKIE},  # same host, no Sec-Fetch-Site
        {**COOKIE},  # not a browser: curl, server-to-server
        {"Sec-Fetch-Site": "cross-site", "Origin": "https://app.example.com", **COOKIE},  # CSRF_TRUSTED_ORIGINS
        {"Sec-Fetch-Site": "cross-site", "Origin": "https://SPA.example.com/", **COOKIE},  # CORS_ALLOWED_ORIGINS
        {"Sec-Fetch-Site": "cross-site", "Authorization": "Bearer t"},  # bearer client, no ambient credentials
    ],
)
def test_legitimate_requests_pass(client, headers):
    assert client.post("/transfer", headers=headers).status_code == 200


def test_safe_methods_are_never_blocked(client):
    assert client.get("/balance", headers={"Sec-Fetch-Site": "cross-site", **COOKIE}).status_code == 200


def test_wildcard_cors_origin_is_not_trusted(client):
    """ "*" in CORS_ALLOWED_ORIGINS must not turn CSRF protection off."""
    response = client.post("/transfer", headers={"Origin": "https://evil.example.net", **COOKIE})
    assert response.status_code == 403


def test_bearer_header_with_cookie_is_still_checked():
    assert is_cross_origin("POST", {"authorization": "Bearer t", "cookie": "x", "sec-fetch-site": "cross-site"}, set())


def test_asgi_app_installs_the_middleware(miniproject_env):
    from fastframe.http.asgi import get_asgi_application

    app = get_asgi_application()
    assert any(m.cls is CrossOriginProtectionMiddleware for m in app.user_middleware)


def test_middleware_can_be_disabled(miniproject_env, monkeypatch):
    import sys

    from fastframe.http.asgi import get_asgi_application

    monkeypatch.setattr(sys.modules["config.settings"], "CSRF_PROTECTION", False, raising=False)
    app = get_asgi_application()
    assert not any(m.cls is CrossOriginProtectionMiddleware for m in app.user_middleware)
