"""Fixtures for the key-lifecycle tests.

Most tests run twice: against ``MemoryKeyRepository`` (always) and against Postgres through
``SqlKeyRepository`` (when a test database is configured, as in CI; skipped otherwise, like the
other database tests).
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from keyharness import MemoryHarness, SqlHarness
from keykit import Env, Harness

from openphotos.db.models import Base
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.keys.keyring import Keyring
from openphotos.storage.memory import MemoryStore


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


@pytest.fixture(params=["memory", "postgres"])
async def harness(request: pytest.FixtureRequest) -> AsyncIterator[Harness]:
    if request.param == "memory":
        yield MemoryHarness()
        return
    url: str = request.getfixturevalue("migrated_url")
    engine = create_engine(url)
    try:
        async with create_sessionmaker(engine)() as session:
            yield SqlHarness(session)
    finally:
        await engine.dispose()


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path / "master.key")


@pytest.fixture
def keyring(env: Env) -> Keyring:
    return Keyring(env.mapping)


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()
