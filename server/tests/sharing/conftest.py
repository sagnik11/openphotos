"""Fixtures for the album sharing tests (SHR-5). Database tests skip without Postgres (top-level
conftest) and are required in CI."""

from collections.abc import AsyncIterator

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sharekit import Person, Who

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
from openphotos.storage import MemoryStore

PEOPLE = (("alice", "owner"), ("bob", "member"), ("carol", "member"), ("dave", "admin"))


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
def settings_overrides() -> dict[str, object]:
    return {}


@pytest.fixture
async def app(migrated_url: str, settings_overrides: dict[str, object]) -> AsyncIterator[FastAPI]:
    settings = Settings(
        database_url=migrated_url,
        log_format="console",
        events_heartbeat_seconds=0.2,
        public_url="https://photos.example.test",
        **settings_overrides,  # type: ignore[arg-type]
    )
    application = create_app(settings)
    master, _kit = MasterKey.generate()
    application.state.keyring.adopt(master, uuid7(), confirmed=True)
    application.state.store = MemoryStore()
    yield application
    await application.state.events.aclose()
    await application.state.storage.aclose()
    await application.state.engine.dispose()


@pytest.fixture
async def who(app: FastAPI) -> Who:
    people: dict[str, Person] = {}
    async with app.state.sessionmaker() as db:
        for name, role in PEOPLE:
            email = f"{name}@example.test"
            user = User(id=uuid7(), email=email, display_name=name.title(), role=role)
            db.add(user)
            await db.flush()
            library = Library(id=uuid7(), owner_id=user.id, name=f"{name}'s library")
            db.add(library)
            await db.flush()
            await lifecycle.create_library_key(
                app.state.keyring, SqlKeyRepository(db), library.id, actor_id=None
            )
            people[name] = Person(user.id, library.id, email, role)
        await db.commit()
    state = Who("alice", people)

    async def principal() -> Principal:
        person = state.people[state.current]
        user = User(
            id=person.user_id,
            role=person.role,
            email=person.email,
            display_name=state.current.title(),
        )
        session = AuthSession(user_id=person.user_id, created_at=state.session_created_at)
        return Principal(user=user, session=session)

    app.dependency_overrides[current_principal] = principal
    return state


@pytest.fixture
async def api(app: FastAPI, who: Who) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.10", 50000)),
        base_url="https://testserver",
        headers={CSRF_HEADER: "1"},
        timeout=60,
    ) as client:
        yield client
