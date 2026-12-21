"""Fixtures for the /api/admin/storage tests.

They need Postgres and follow the skip/require pattern of ``database_url`` in the top-level
conftest. Authentication is stubbed at ``current_principal`` so these tests depend only on the
role check (``require_role``), not on how sessions work: each test acts as a user it inserted
with the chosen role, and the real ``require_role("owner")`` dependency still runs.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from storagekit import Actor, Backend

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import Principal, current_principal
from openphotos.config import Settings
from openphotos.crypto import MasterKey
from openphotos.db.models import Base, Library, StoredObject, User
from openphotos.db.models import Session as AuthSession
from openphotos.ids import uuid7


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
def backend() -> Backend:
    backend = Backend()
    backend.inspector.set("public_access", "ok")
    return backend


@pytest.fixture
def master() -> MasterKey:
    return MasterKey.generate()[0]


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(database_url=migrated_url, log_format="console", environment="test")


@pytest.fixture
def instance_id() -> uuid.UUID:
    return uuid7()


@pytest.fixture
async def app(
    settings: Settings, backend: Backend, master: MasterKey, instance_id: uuid.UUID
) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    application.state.connect = backend
    # As if first-run key setup had finished (OP-019): the keyring holds the master key.
    application.state.keyring.adopt(master, instance_id, confirmed=True)
    yield application
    await application.state.storage.aclose()
    await application.state.engine.dispose()


@pytest.fixture
async def users(app: FastAPI) -> dict[str, uuid.UUID]:
    ids: dict[str, uuid.UUID] = {}
    async with app.state.sessionmaker() as db:
        for role in ("owner", "admin", "member"):
            user = User(id=uuid7(), email=f"{role}@example.test", display_name=role, role=role)
            db.add(user)
            ids[role] = user.id
        await db.commit()
    return ids


@pytest.fixture
def actor(app: FastAPI, users: dict[str, uuid.UUID]) -> Actor:
    state = Actor(user_id=users["owner"])

    async def principal() -> Principal:
        now = datetime.now(UTC)
        user = User(id=state.user_id, role=state.role, email="x", display_name="x")
        session = AuthSession(
            user_id=state.user_id,
            created_at=now - timedelta(hours=state.session_age_hours),
        )
        return Principal(user=user, session=session)

    app.dependency_overrides[current_principal] = principal
    return state


@pytest.fixture
async def api(app: FastAPI, actor: Actor) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.10", 50000)),
        base_url="https://testserver",
        headers={CSRF_HEADER: "1"},
    ) as client:
        yield client


@pytest.fixture
def as_role(actor: Actor, users: dict[str, uuid.UUID]) -> Callable[[str], None]:
    def switch(role: str) -> None:
        actor.role, actor.user_id = role, users[role]

    return switch


@pytest.fixture
def add_object(app: FastAPI, users: dict[str, uuid.UUID]) -> Callable[[], Any]:
    """Insert one stored object, which locks provider and bucket."""

    async def add() -> None:
        async with app.state.sessionmaker() as db:
            library = Library(id=uuid7(), owner_id=users["owner"], name="lib")
            db.add(library)
            await db.flush()
            db.add(
                StoredObject(
                    id=uuid7(),
                    library_id=library.id,
                    role="original",
                    key="o/ab/" + uuid.uuid4().hex,
                    bytes=10,
                    crypto_header=b"\x00" * 108,
                    plaintext_bytes=1,
                    library_key_version=1,
                )
            )
            await db.commit()

    return add
