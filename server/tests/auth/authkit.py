"""Helpers shared by the accounts API tests."""

from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import Executable, select

from openphotos.auth.cookies import SECURE_NAME
from openphotos.db.models import AuditLog

OWNER_EMAIL = "owner@example.test"
OWNER_PASSWORD = "lantern-orchard-copper-91"
MEMBER_EMAIL = "maya@example.test"
MEMBER_PASSWORD = "harbour-violet-tandem-38"
TEST_SETUP_TOKEN = "test-setup-token-0123456789abcdef"

ClientFactory = Callable[..., httpx.AsyncClient]


async def setup_owner(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/setup",
        json={
            "setupToken": TEST_SETUP_TOKEN,
            "email": OWNER_EMAIL,
            "displayName": "Dev",
            "password": OWNER_PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_invite(client: httpx.AsyncClient, role: str = "member") -> dict[str, Any]:
    response = await client.post("/api/users/invites", json={"role": role})
    assert response.status_code == 201, response.text
    return response.json()


async def accept_invite(
    client: httpx.AsyncClient,
    token: str,
    email: str = MEMBER_EMAIL,
    password: str = MEMBER_PASSWORD,
    display_name: str = "Maya",
) -> httpx.Response:
    return await client.post(
        "/api/auth/invites/accept",
        json={
            "token": token,
            "email": email,
            "displayName": display_name,
            "password": password,
            "acknowledgeOperatorAccess": True,
        },
    )


async def join(
    owner: httpx.AsyncClient,
    client: httpx.AsyncClient,
    role: str = "member",
    email: str = MEMBER_EMAIL,
    password: str = MEMBER_PASSWORD,
) -> dict[str, Any]:
    """Owner invites, ``client`` accepts and ends up signed in."""
    invite = await create_invite(owner, role)
    response = await accept_invite(client, invite["token"], email=email, password=password)
    assert response.status_code == 201, response.text
    return response.json()


async def login(client: httpx.AsyncClient, email: str, password: str) -> httpx.Response:
    return await client.post("/api/auth/login", json={"email": email, "password": password})


def session_cookie(client: httpx.AsyncClient) -> str:
    value = client.cookies.get(SECURE_NAME)
    assert value, "no session cookie in the client jar"
    return value


async def execute(app: FastAPI, statement: Executable) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(statement)
        await db.commit()


async def scalars(app: FastAPI, statement: Any) -> list[Any]:
    async with app.state.sessionmaker() as db:
        return list((await db.scalars(statement)).all())


async def audit_actions(app: FastAPI) -> list[str]:
    rows = await scalars(app, select(AuditLog).order_by(AuditLog.at, AuditLog.id))
    return [r.action for r in rows]


def error_code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]
