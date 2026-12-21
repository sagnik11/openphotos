"""Fixtures for the upload API tests.

They need Postgres and follow the skip/require pattern of ``database_url`` in the top-level
conftest. Authentication is stubbed at ``current_principal``, so these tests depend only on that
dependency's interface (the signed-in user's id), not on how sessions work. Keys are set up as
if first-run setup had finished: the keyring holds a fresh master key and every test library has
a wrapped library key in the database. The bucket is an in-memory store with fault injection.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from uploadkit import PART, Actor, TestStore

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import Principal, current_principal
from openphotos.config import Settings
from openphotos.crypto import MasterKey
from openphotos.db.models import Base, Library, User
from openphotos.db.models import Session as AuthSession
from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.sql import SqlKeyRepository


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _truncate(url: str) -> None:
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            names = ", ".join(t.name for t in Base.metadata.sorted_tables)
            conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
    finally:
        engine.dispose()


@pytest.fixture
def migrated_url(alembic_config: Config, database_url: str) -> Iterator[str]:
    command.upgrade(alembic_config, "head")
    _truncate(database_url)
    yield database_url
    # Migration 0003 refuses to downgrade while wrapped keys exist (tests/test_migrations.py).
    _truncate(database_url)


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        upload_part_size_bytes=PART,
    )


@pytest.fixture
def store() -> TestStore:
    return TestStore()


@pytest.fixture
async def app(settings: Settings, store: TestStore) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    master, _kit = MasterKey.generate()
    application.state.keyring.adopt(master, uuid7(), confirmed=True)
    application.state.store = store
    yield application
    await application.state.storage.aclose()
    await application.state.engine.dispose()


@pytest.fixture
async def users(app: FastAPI) -> dict[str, tuple[uuid.UUID, uuid.UUID]]:
    """``name -> (user id, library id)`` for two users, each with a keyed library."""
    out: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
    async with app.state.sessionmaker() as db:
        for name, role in (("alice", "owner"), ("bob", "member")):
            user = User(id=uuid7(), email=f"{name}@example.test", display_name=name, role=role)
            db.add(user)
            await db.flush()
            library = Library(id=uuid7(), owner_id=user.id, name=f"{name}'s library")
            db.add(library)
            await db.flush()
            await lifecycle.create_library_key(
                app.state.keyring, SqlKeyRepository(db), library.id, actor_id=None
            )
            out[name] = (user.id, library.id)
        await db.commit()
    return out


@pytest.fixture
def actor(app: FastAPI, users: dict[str, tuple[uuid.UUID, uuid.UUID]]) -> Actor:
    state = Actor(user_id=users["alice"][0], users=users)

    async def principal() -> Principal:
        user = User(id=state.user_id, role="member", email="x", display_name="x")
        session = AuthSession(user_id=state.user_id, created_at=datetime.now(UTC))
        return Principal(user=user, session=session)

    app.dependency_overrides[current_principal] = principal
    return state


@pytest.fixture
async def api(app: FastAPI, actor: Actor) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.10", 50000)),
        base_url="https://testserver",
        headers={CSRF_HEADER: "1"},
        timeout=60,
    ) as client:
        yield client
