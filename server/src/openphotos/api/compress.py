"""gzip for the large JSON answers: rows of the library, changes and facet counts.

The first page of 150 rows is about 137 KB. Caddy or Cloudflare compress it on the way to the
browser, but the way from this server to them is as long as the owner chose to make it
(OPENPHOTOS_CF_SERVER_PLACE), and a connection that was idle sends 14 KB before it waits for the
first answer from the other side.

Only routes marked ``compressed`` are touched, and only an answer whose body is there as a whole:
a stream (events, a download, a byte range) is passed on piece by piece, as it comes.
"""

import gzip
from collections.abc import Callable
from typing import Any, TypeVar

import anyio
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: Below this the headers and the time cost more than the bytes.
MIN_BYTES = 1024
#: Ids and hashes are most of a row, so higher levels cost time and save little.
LEVEL = 4

Endpoint = TypeVar("Endpoint", bound=Callable[..., Any])


def compressed(endpoint: Endpoint) -> Endpoint:
    """Marks a route whose JSON is sent compressed. Goes below the route decorator. Not for an
    answer that holds a secret next to something a stranger can choose."""
    endpoint.__dict__["compressed"] = True
    return endpoint


def accepts_gzip(header: str | None) -> bool:
    wanted: dict[str, bool] = {}
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        q = params.strip().lower()
        try:
            wanted[name.strip().lower()] = not q.startswith("q=") or float(q[2:]) > 0
        except ValueError:
            wanted[name.strip().lower()] = False
    return wanted.get("gzip", wanted.get("*", False))  # `*` is for what is not named


class CompressMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: Message | None = None  # held back until its body is seen

        async def pack(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start" and _eligible(scope, message):
                start = message
                return
            if start is not None:
                held, start = start, None
                body = message.get("body", b"")
                headers = MutableHeaders(raw=held["headers"])
                headers.add_vary_header("Accept-Encoding")
                whole = message["type"] == "http.response.body" and not message.get("more_body")
                accepted = accepts_gzip(Headers(scope=scope).get("accept-encoding"))
                if whole and accepted and len(body) >= MIN_BYTES:
                    body = await anyio.to_thread.run_sync(_gzip, body)
                    headers["Content-Encoding"] = "gzip"
                    headers["Content-Length"] = str(len(body))
                    message = {**message, "body": body}
                await send(held)
            await send(message)

        await self.app(scope, receive, pack)


def _eligible(scope: Scope, start: Message) -> bool:
    if not getattr(scope.get("endpoint"), "compressed", False) or start["status"] != 200:
        return False
    headers = Headers(raw=start["headers"])
    is_json = headers.get("content-type", "").startswith("application/json")
    return is_json and "content-encoding" not in headers


def _gzip(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=LEVEL, mtime=0)
