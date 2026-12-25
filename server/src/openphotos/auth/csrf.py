"""CSRF protection for state-changing requests (03-architecture.md section 7).

Every ``POST``, ``PUT``, ``PATCH`` and ``DELETE`` request must carry the header
``X-OpenPhotos-CSRF: 1``. A page on another origin cannot add a custom header without a CORS
preflight, and the server answers no preflight (there is no CORS configuration), so a forged
form post or ``fetch`` from another site never reaches a handler with the user's cookie. This
is a middleware rather than a per-route dependency so that new routes cannot forget it, and it
also covers unauthenticated routes such as sign-in (login CSRF) and setup. It deliberately does
not filter by path: a path prefix check could be sidestepped by a ``root_path`` deployment or a
future route outside ``/api``.

One address is left out, by its whole name: ``/mcp`` (``openphotos.api.agents``). Apps, not
browsers, send to it, and it knows them by a bearer token only. It reads no cookie, so there is
nothing that a forged request could use, and it refuses the ``Origin`` of any other site itself.

Defence in depth: when the browser sends ``Sec-Fetch-Site`` and it says ``cross-site`` or
``same-site``, the request is refused even with the header. ``SameSite=Lax`` on the cookie is a
third layer. A double-submit token was not chosen: for a same-origin JSON API it adds state and
a token round trip without protecting more than the custom header does.
"""

import json

from starlette.types import ASGIApp, Receive, Scope, Send

CSRF_HEADER = "X-OpenPhotos-CSRF"
CSRF_VALUE = "1"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_HEADER_KEY = CSRF_HEADER.lower().encode()
#: Takes a bearer token and no cookie. Nothing else may be added here that reads one.
NO_COOKIE_ROUTES = frozenset({"/mcp"})
_REFUSED_FETCH_SITES = frozenset({b"cross-site", b"same-site"})


class CSRFMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in UNSAFE_METHODS
            and scope["path"] not in NO_COOKIE_ROUTES
        ):
            headers: dict[bytes, bytes] = dict(scope["headers"])
            if headers.get(b"sec-fetch-site") in _REFUSED_FETCH_SITES:
                await _forbid(send, "Cross-site requests are not allowed.")
                return
            if headers.get(_HEADER_KEY) != CSRF_VALUE.encode():
                await _forbid(send, f"Missing the {CSRF_HEADER} header.")
                return
        await self.app(scope, receive, send)


async def _forbid(send: Send, message: str) -> None:
    body = json.dumps({"detail": {"code": "csrf_failed", "message": message}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
