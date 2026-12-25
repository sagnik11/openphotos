import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient

from openphotos.api.main import create_app
from openphotos.backups.pg import PgTools, PgUnusable
from openphotos.config import Settings
from pgkit import Databases

# Off unless a test wants them: nothing then looks for photos to index, or for a model to fetch.
for feature in ("SMART_SEARCH", "FACES", "TEXT"):
    os.environ[f"OPENPHOTOS_{feature}"] = "off"

SERVER_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(log_format="console")))


@pytest.fixture
def database_url() -> str:
    """URL of a throwaway Postgres database; skips the test when none is configured.

    The migration test downgrades to an empty schema, so never point this at real data.
    """
    url = os.environ.get("OPENPHOTOS_TEST_DATABASE_URL") or os.environ.get(
        "OPENPHOTOS_DATABASE_URL"
    )
    if not url and os.environ.get("OPENPHOTOS_REQUIRE_DB"):
        pytest.fail("OPENPHOTOS_REQUIRE_DB is set but no database URL is configured")
    if not url:
        pytest.skip(
            "no Postgres configured: set OPENPHOTOS_TEST_DATABASE_URL (or "
            "OPENPHOTOS_DATABASE_URL) to a throwaway database, e.g. "
            "postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos"
        )
    return url


@pytest.fixture
def alembic_config(database_url: str) -> Config:
    cfg = Config(str(SERVER_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


@pytest.fixture
async def pg_tools(database_url: str) -> PgTools:
    """``pg_dump`` and ``pg_restore`` for the test server's version, chosen as the server does."""
    try:
        return await PgTools.for_database(Settings(), database_url)
    except PgUnusable as exc:
        if os.environ.get("OPENPHOTOS_REQUIRE_PG_DUMP"):
            pytest.fail(f"OPENPHOTOS_REQUIRE_PG_DUMP is set, but: {exc}")
        pytest.skip(str(exc))


@pytest.fixture
def databases(database_url: str) -> Iterator[Databases]:
    created = Databases(database_url)
    yield created
    created.drop()
