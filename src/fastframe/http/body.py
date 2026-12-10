"""Request-body helpers for routes that run in the threadpool.

FastFrame's ORM is synchronous, so a route that touches the database must
be a plain ``def`` (FastAPI runs it in a worker thread), never ``async def``
(it would block the event loop for every other request). Reading the body
is the one thing that needs ``await``; do it in this async dependency::

    @router.post("/things")
    def create(body: dict[str, Any] = Depends(json_object_body)): ...
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request


async def json_object_body(request: Request) -> dict[str, Any]:
    """The request's JSON body, which must be an object; else ``400``."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any parse failure is the client's
        raise HTTPException(status_code=400, detail="Invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    return body


__all__ = ["json_object_body"]
