"""Fixtures for the session tests that need Postgres.

They follow the skip/require pattern of ``database_url`` in the top-level conftest. Each test
starts from a migrated, empty schema. Users and sessions are inserted directly, the way the
auth service (Better Auth) writes them; the end-to-end path through the real auth service runs
in CI (.github/workflows/auth.yml, job "integration").
"""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from sessionkit import SECRET, Seeder
from sitekit import PART, Bucket, Site

from openphotos.api.main import create_app
from openphotos.config import Settings
from openphotos.db.models import Base
from openphotos.storage import runtime
from openphotos.storage.factory import StorageConfigError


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
def engine(migrated_url: str) -> Iterator[sa.Engine]:
    eng = sa.create_engine(migrated_url)
    yield eng
    eng.dispose()


@pytest.fixture
def seed(engine: sa.Engine) -> Seeder:
    return Seeder(engine)


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        auth_secret=SecretStr(SECRET),
    )


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    ) as client:
        yield client


@pytest.fixture
async def site(
    migrated_url: str, seed: Seeder, engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Site]:
    settings = Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        auth_secret=SecretStr(SECRET),
        upload_part_size_bytes=PART,
    )
    site = Site(settings, seed, Bucket())

    def unusable(_settings: Settings) -> None:  # as in production: no bucket until one is saved
        raise StorageConfigError("no bucket in the environment")

    monkeypatch.setattr(runtime, "create_store", unusable)
    monkeypatch.setattr(runtime, "build_store", lambda _settings, _credentials: site.bucket)
    site.process()
    yield site
    await site.aclose()
    # Migration 0003 refuses to downgrade while wrapped keys exist (tests/test_migrations.py).
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE library_keys, system_keys, settings CASCADE"))
