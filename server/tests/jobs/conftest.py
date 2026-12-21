"""Fixtures for the job queue tests. DB tests skip without Postgres (see the top-level conftest)."""

import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from jobkit import AssetFactory
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.db.models import Asset, Base, Library, User
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.ids import uuid7


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def truncate_all(database_url: str) -> None:
    engine = sa.create_engine(database_url)
    try:
        with engine.begin() as conn:
            names = ", ".join(t.name for t in Base.metadata.sorted_tables)
            conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
    finally:
        engine.dispose()


@pytest.fixture
def migrated_url(alembic_config: Config, database_url: str) -> Iterator[str]:
    """A migrated, empty database; emptied again afterwards, because migration 0003 refuses to
    downgrade (tests/test_migrations.py) while wrapped keys exist (tests/jobs/test_key_gate.py
    sets keys up)."""
    command.upgrade(alembic_config, "head")
    truncate_all(database_url)
    yield database_url
    truncate_all(database_url)


@pytest.fixture
async def sessionmaker(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(migrated_url)
    yield create_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
async def library_id(sessionmaker: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with sessionmaker() as db:
        user = User(email="owner@example.test", display_name="Owner", role="owner")
        db.add(user)
        await db.flush()
        library = Library(owner_id=user.id, name="Test")
        db.add(library)
        await db.commit()
        return library.id


@pytest.fixture
def new_asset(
    sessionmaker: async_sessionmaker[AsyncSession], library_id: uuid.UUID
) -> AssetFactory:
    async def make() -> uuid.UUID:
        async with sessionmaker() as db:
            asset = Asset(
                library_id=library_id,
                sha256=uuid7().hex + uuid7().hex,
                file_name="a.jpg",
                mime="image/jpeg",
                kind="photo",
                bytes=1,
            )
            db.add(asset)
            await db.commit()
            return asset.id

    return make
