"""Fixtures for the accounts tests.

The API tests need Postgres and follow the skip/require pattern of ``database_url`` in the
top-level conftest. Each test starts from a migrated, empty schema.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from authkit import TEST_SETUP_TOKEN, ClientFactory
from fastapi import FastAPI
from pydantic import SecretStr

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.config import Settings
from openphotos.db.models import Base


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def migrated_url(alembic_config: Config, database_url: str) -> str:
    command.upgrade(alembic_config, "head")
    engine = sa.create_engine(database_url)
    try:
        with engine.begin() as conn:
            names = ", ".join(t.name for t in Base.metadata.sorted_tables)
            conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
    finally:
        engine.dispose()
    return database_url


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        setup_token=SecretStr(TEST_SETUP_TOKEN),
        public_url="https://photos.example.test",
    )


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def clients(app: FastAPI) -> AsyncIterator[ClientFactory]:
    """Factory for clients with their own cookie jar; ``csrf=False`` omits the CSRF header."""
    opened: list[httpx.AsyncClient] = []

    def make(ip: str = "203.0.113.10", csrf: bool = True) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(ip, 50000)),
            base_url="https://testserver",
            headers={CSRF_HEADER: "1"} if csrf else {},
        )
        opened.append(client)
        return client

    yield make
    for client in opened:
        await client.aclose()


@pytest.fixture
def api(clients: ClientFactory) -> httpx.AsyncClient:
    return clients()
