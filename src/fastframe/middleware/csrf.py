"""Cross-site request forgery protection, from request headers alone.

Browsers label every request with where it came from: ``Sec-Fetch-Site``
(all current browsers) and, for cross-origin unsafe requests, ``Origin``.
A forged request from another site can't remove or fake either. So for
unsafe methods (anything but GET, HEAD, OPTIONS, TRACE) this middleware:

1. allows a trusted ``Origin`` (``CSRF_TRUSTED_ORIGINS``, plus explicit
   ``CORS_ALLOWED_ORIGINS`` entries);
2. else, if ``Sec-Fetch-Site`` is present, allows only ``same-origin`` and
   ``none`` (typed URL, bookmark) and rejects ``same-site`` and
   ``cross-site``;
3. else, if ``Origin`` is present, allows it only when its host matches
   the request's ``Host``;
4. else allows the request: it isn't from a browser that could be forged
   into sending it (curl, server-to-server, test clients).

This is the same algorithm as Go's ``http.CrossOriginProtection``. Unlike
``SameSite=Lax`` cookies alone, it also stops requests from sibling
subdomains (same-site but not same-origin) and login CSRF (no cookie yet),
and needs no token in forms or JavaScript.

Requests that carry an ``Authorization`` header and no cookies are
exempt: bearer-token clients have no ambient credentials to abuse.

Rejected requests get ``403``.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def trusted_origins(settings: Any) -> set[str]:
    """Origins allowed to make unsafe cross-origin requests."""
    origins = list(getattr(settings, "CSRF_TRUSTED_ORIGINS", None) or [])
    origins += [o for o in getattr(settings, "CORS_ALLOWED_ORIGINS", None) or [] if o != "*"]
    return {_normalize_origin(str(o)) for o in origins}


def is_cross_origin(method: str, headers: dict[str, str], trusted: set[str]) -> bool:
    """Whether a request must be rejected as a cross-origin forgery.

    ``headers`` maps lower-case header names to values.
    """
    if method.upper() in SAFE_METHODS:
        return False
    if "authorization" in headers and "cookie" not in headers:
        return False
    origin = headers.get("origin")
    if origin and _normalize_origin(origin) in trusted:
        return False
    fetch_site = headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.strip().lower() not in _ALLOWED_FETCH_SITES
    if origin is None:
        return False
    origin_host = urlsplit(origin.strip()).netloc.lower()
    return not origin_host or origin_host != headers.get("host", "").strip().lower()


class CrossOriginProtectionMiddleware:
    """ASGI middleware applying :func:`is_cross_origin` to every HTTP request."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method", "GET").upper() in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        from fastframe.conf import settings

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if not is_cross_origin(scope["method"], headers, trusted_origins(settings)):
            await self.app(scope, receive, send)
            return

        body = json.dumps({"detail": "Cross-origin request blocked."}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})


__all__ = ["CrossOriginProtectionMiddleware", "SAFE_METHODS", "is_cross_origin", "trusted_origins"]
