"""Helpers for the tests of connected apps: tokens signed as the auth service signs them, the rows
it writes when a person says yes, and a very small MCP client."""

import base64
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from sqlalchemy.dialects.postgresql import insert

from openphotos.db.models import Jwks, OauthClient, OauthConsent
from openphotos.ids import uuid7

PUBLIC_URL = "https://photos.example.test"
APP = "https://claude.ai/oauth/claude-code-client-metadata"
LOOK = "photos.read"
ORGANISE = "photos.organise"
KEY = Ed25519PrivateKey.from_private_bytes(b"openphotos test key, not secret!")
KEY_ID = uuid.UUID("01890000-0000-7000-8000-000000000001")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwk(key: Ed25519PrivateKey = KEY) -> str:
    """``jwks.public_key`` as Better Auth stores it."""
    return json.dumps(
        {"crv": "Ed25519", "x": b64(key.public_key().public_bytes_raw()), "kty": "OKP"}
    )


def token(
    user_id: uuid.UUID,
    *,
    client_id: str = APP,
    scope: str = f"{LOOK} offline_access",
    issued: datetime | None = None,
    valid: timedelta = timedelta(minutes=15),
    key: Ed25519PrivateKey = KEY,
    header: dict[str, Any] | None = None,
    **claims: Any,
) -> str:
    issued = issued or datetime.now(UTC)
    head = {"alg": "EdDSA", "typ": "at+jwt", "kid": str(KEY_ID), **(header or {})}
    body = {
        "sub": str(user_id),
        "aud": f"{PUBLIC_URL}/mcp",
        "client_id": client_id,
        "azp": client_id,
        "scope": scope,
        "iss": f"{PUBLIC_URL}/api/auth",
        "iat": int(issued.timestamp()),
        "exp": int((issued + valid).timestamp()),
        "jti": uuid.uuid4().hex,
    } | claims
    body = {k: v for k, v in body.items() if v is not None}
    signed = f"{b64(json.dumps(head).encode())}.{b64(json.dumps(body).encode())}"
    return f"{signed}.{b64(key.sign(signed.encode()))}"


async def connect(
    app: FastAPI,
    user_id: uuid.UUID,
    *,
    client_id: str = APP,
    name: str = "Claude Code",
    scopes: tuple[str, ...] = (LOOK, "offline_access"),
    at: datetime | None = None,
) -> uuid.UUID:
    """What the auth service writes when the person says yes. Returns the connection's id."""
    connection_id = uuid7()
    at = (at or datetime.now(UTC)).replace(microsecond=0)
    async with app.state.sessionmaker() as db:
        await db.execute(
            insert(Jwks)
            .values(id=KEY_ID, public_key=jwk(), private_key="sealed")
            .on_conflict_do_nothing()
        )
        await db.execute(
            insert(OauthClient)
            .values(id=uuid7(), client_id=client_id, name=name, redirect_uris=[], created_at=at)
            .on_conflict_do_nothing()
        )
        db.add(
            OauthConsent(
                id=connection_id,
                client_id=client_id,
                user_id=user_id,
                scopes=list(scopes),
                created_at=at,
                updated_at=at,
            )
        )
        await db.commit()
    return connection_id


MODERN = "2026-07-28"
LEGACY = "2025-11-25"


@dataclass
class Mcp:
    """An app: asks ``/mcp`` with its token, without a cookie or the header against CSRF."""

    http: httpx.AsyncClient
    token: str | None
    version: str = MODERN
    headers: dict[str, str] = field(default_factory=dict)

    async def post(
        self, method: str, params: dict[str, Any] | None = None, **headers: str
    ) -> httpx.Response:
        params = dict(params or {})
        sent = {"MCP-Protocol-Version": self.version, **self.headers}
        if self.token is not None:
            sent["Authorization"] = f"Bearer {self.token}"
        if self.version == MODERN:
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": MODERN,
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
            sent["Mcp-Method"] = method
            if method == "tools/call":
                sent["Mcp-Name"] = params["name"]
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return await self.http.post(
            "/mcp",
            json=message,
            headers={**sent, **{k.replace("_", "-"): v for k, v in headers.items()}},
        )

    async def result(self, name: str, /, **arguments: Any) -> dict[str, Any]:
        """The whole result of a tool, which may be an error."""
        response = await self.post("tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    async def call(self, name: str, /, **arguments: Any) -> dict[str, Any]:
        """What a tool found."""
        result = await self.result(name, **arguments)
        assert result["isError"] is False, result
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result["structuredContent"]

    async def refusal(self, name: str, /, **arguments: Any) -> str:
        """Why a tool said no."""
        result = await self.result(name, **arguments)
        assert result["isError"] is True, result
        return result["content"][0]["text"]


def no_cookies(app: FastAPI) -> httpx.AsyncClient:
    """A client as apps have it: nothing of a browser."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.20", 50000)),
        base_url=PUBLIC_URL,
        timeout=60,
    )
