"""The per-request database transaction commits only on success."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient


@pytest.fixture
def client(miniproject_env):
    from users.models import User

    from fastframe.http.asgi import get_asgi_application
    from fastframe.models.exceptions import DoesNotExist

    app = get_asgi_application()

    @app.post("/write-then/{outcome}")
    def write_then(outcome: str):
        User.objects.create(email=f"{outcome}@example.com")
        if outcome == "http-error":
            raise HTTPException(status_code=400, detail="bad input")
        if outcome == "handled-exception":
            raise DoesNotExist("nothing here")  # turned into a 404 by a registered handler
        if outcome == "error-response":
            return JSONResponse(status_code=409, content={"detail": "conflict"})
        if outcome == "crash":
            raise RuntimeError("boom")
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False)


def _emails() -> set[str]:
    from users.models import User

    from fastframe.db.session import session_scope

    with session_scope():
        return {u.email for u in User.objects.all()}


def test_success_commits(client):
    assert client.post("/write-then/ok").status_code == 200
    assert "ok@example.com" in _emails()


@pytest.mark.parametrize(
    ("outcome", "status"),
    [("http-error", 400), ("handled-exception", 404), ("error-response", 409), ("crash", 500)],
)
def test_error_responses_roll_back(client, outcome, status):
    assert client.post(f"/write-then/{outcome}").status_code == status
    assert f"{outcome}@example.com" not in _emails()
