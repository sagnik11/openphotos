"""Key-error mode (design 5.3): while the key checks refuse, only ``/api/health`` answers (and
for a key that does not belong to the database, ``/api/admin/keys/repair``).

When the startup checks end in a refusal (missing, damaged or wrong master key, stored keys
that fail authentication), every request to ``/api/*`` or ``/mcp`` gets ``503`` with the
machine-readable code and the explanation, so no route reads or writes user data. ``/api/health``
answers ``503`` with the same code, which the client shows with the fix. Other paths (the static
client) are not affected.

The checks run in the lifespan. If the database was unreachable then, they are run again on
the next API request (at most every few seconds) with a fresh database session. Until they reach
a verdict requests pass, but none that needs the keys can succeed: ``Keyring.require_master``
refuses, and the key routes run the checks themselves first.
"""

import asyncio
import json
import logging
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Receive, Scope, Send

from openphotos import __version__
from openphotos.keys.keyring import MASTER_KEY_MISMATCH, Keyring
from openphotos.keys.sql import SqlKeyRepository

log = logging.getLogger("openphotos.api")

HEALTH = "/api/health"
#: Connected apps (``openphotos.api.agents``): the only way to the library outside ``/api``.
MCP = "/mcp"
#: Answers only when the database may be an older copy of itself (``api.keys_repair``).
REPAIR = "/api/admin/keys/repair"
#: Seconds a check waits for its database connection. The next one is due soon after.
CONNECT_LIMIT = 10.0
_EXEMPT = frozenset({HEALTH, "/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"})


async def run_key_checks(app: Any) -> None:
    keyring: Keyring = app.state.keyring
    async with app.state.sessionmaker() as db:
        # Its connection first: requests that hold theirs may wait for the check to end. One short
        # attempt, outside the check: within it, everyone else would wait for a second one too.
        try:
            async with asyncio.timeout(CONNECT_LIMIT):
                await db.connection()
        except (SQLAlchemyError, TimeoutError) as exc:
            log.warning("key checks could not reach the database: %s", type(exc).__name__)
            keyring.database_unreachable()
            return
        await keyring.check(SqlKeyRepository(db))


class KeyGateMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (
            scope["path"].startswith("/api/") or scope["path"] == MCP
        ):
            await self.app(scope, receive, send)
            return
        application = scope.get("app")
        keyring: Keyring | None = getattr(getattr(application, "state", None), "keyring", None)
        if keyring is None:
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path == HEALTH:
            status = keyring.status
            if status.refused:
                await _respond(
                    send,
                    {
                        "status": "key_error",
                        "version": __version__,
                        "code": status.code,
                        "message": status.message,
                    },
                )
                return
            await self.app(scope, receive, send)
            return
        if path in _EXEMPT:
            await self.app(scope, receive, send)
            return
        if keyring.recheck_due():
            await run_key_checks(application)
        status = keyring.status
        if path == REPAIR and status.code == MASTER_KEY_MISMATCH:
            await self.app(scope, receive, send)
            return
        if status.refused:
            await _respond(send, {"detail": {"code": status.code, "message": status.message}})
            return
        await self.app(scope, receive, send)


async def _respond(send: Send, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
