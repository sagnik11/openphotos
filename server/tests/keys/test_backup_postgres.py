"""Real pg_dump -> OPHE -> bucket -> pg_restore round trip into a fresh database.

Needs Postgres (``OPENPHOTOS_TEST_DATABASE_URL``) and the PostgreSQL client tools on PATH. CI
has both and sets ``OPENPHOTOS_REQUIRE_PG_DUMP=1`` so a missing ``pg_dump`` fails instead of
skipping.
"""

import os
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from keyharness import SqlHarness
from keykit import Env, answers_for, setup_and_confirm
from sqlalchemy.engine import make_url

from openphotos.backups import service as backups
from openphotos.backups.pg import PgTools
from openphotos.config import Settings
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.file import FileStore

pytestmark = pytest.mark.anyio

CANARY_NAME = "Backup Canary 5d1e"


@pytest.fixture
def pg_tools() -> PgTools:
    """The client tools from ``OPENPHOTOS_PG_DUMP_PATH``/``_PG_RESTORE_PATH`` (default: PATH).

    Use the server's major version: a newer pg_dump writes settings (for example
    ``transaction_timeout`` from 17) that an older server rejects during the restore.
    """
    tools = PgTools.from_settings(Settings())
    if shutil.which(tools.pg_dump[0]) is None or shutil.which(tools.pg_restore[0]) is None:
        if os.environ.get("OPENPHOTOS_REQUIRE_PG_DUMP"):
            pytest.fail("OPENPHOTOS_REQUIRE_PG_DUMP is set but pg_dump/pg_restore were not found")
        pytest.skip("pg_dump and pg_restore are not installed")
    return tools


@pytest.fixture
def fresh_databases(migrated_url: str) -> Iterator[list[str]]:
    """Factory list of new empty databases on the same server, dropped afterwards."""
    created: list[str] = []
    yield created
    admin = sa.create_engine(migrated_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            for url in created:
                name = make_url(url).database
                conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


def new_database(base_url: str, created: list[str]) -> str:
    name = f"openphotos_restore_{uuid7().hex[:12]}"
    admin = sa.create_engine(base_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()
    url = make_url(base_url).set(database=name).render_as_string(hide_password=False)
    created.append(url)
    return url


@pytest.fixture
async def source(migrated_url: str) -> AsyncIterator[SqlHarness]:
    engine = create_engine(migrated_url)
    try:
        async with create_sessionmaker(engine)() as session:
            yield SqlHarness(session)
    finally:
        await engine.dispose()


async def _scalar(url: str, sql: str) -> object:
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(sa.text(sql))
    finally:
        await engine.dispose()


async def test_pg_dump_round_trip_into_a_fresh_database(
    source: SqlHarness,
    migrated_url: str,
    env: Env,
    tmp_path: Path,
    pg_tools: PgTools,
    fresh_databases: list[str],
) -> None:
    library_id = await source.add_library()
    await source.session.execute(sa.text("UPDATE users SET display_name = :n"), {"n": CANARY_NAME})
    await source.session.commit()
    keyring = Keyring(env.mapping)
    await keyring.check(source.repo)
    root = tmp_path / "bucket"
    store = FileStore(root)
    issued = await setup_and_confirm(keyring, source.repo, store=store)

    row = await backups.create_backup(
        keyring, source.repo, store, database_url=migrated_url, tools=pg_tools
    )
    assert row.plaintext_bytes > 1000

    # Nothing readable in the bucket: no canary, no dump magic, every backup object is OPHE.
    for path in root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert CANARY_NAME.encode() not in data
            assert b"PGDMP" not in data
            assert issued.kit.encode() not in data
    stored = b"".join([p async for p in await store.get(row.key)])
    assert stored[:4] == b"OPHE"

    # Restore into a new, empty database.
    target_url = new_database(migrated_url, fresh_databases)
    result = await backups.restore_backup(
        store,
        MasterKey.from_kit(issued.kit),
        backups.SqlRestoreTarget(target_url),
        tools=pg_tools,
        keyring_environ=env.mapping,
    )
    assert result.status.code == "ready", result.status.message
    assert not result.reconciled
    assert await _scalar(target_url, "SELECT display_name FROM users") == CANARY_NAME
    assert await _scalar(target_url, "SELECT count(*) FROM library_keys") == 1
    assert await _scalar(target_url, "SELECT version_num FROM alembic_version") is not None

    # The restored instance unwraps the same library key.
    engine = create_engine(target_url)
    try:
        async with create_sessionmaker(engine)() as session:
            restored = Keyring(env.mapping)
            assert (await restored.check(SqlKeyRepository(session))).code == "ready"
            lk = await restored.library_kek(SqlKeyRepository(session), library_id)
            original = await keyring.library_kek(source.repo, library_id)
            assert lk.key == original.key
    finally:
        await engine.dispose()

    # A database that is not empty is refused.
    with pytest.raises(backups.BackupError) as caught:
        await backups.restore_backup(
            store,
            MasterKey.from_kit(issued.kit),
            backups.SqlRestoreTarget(target_url),
            tools=pg_tools,
            keyring_environ=env.mapping,
        )
    assert caught.value.code == "restore_target_not_empty"


async def test_restore_after_master_rotation_reconciles(
    source: SqlHarness,
    migrated_url: str,
    env: Env,
    tmp_path: Path,
    pg_tools: PgTools,
    fresh_databases: list[str],
) -> None:
    library_id = await source.add_library()
    keyring = Keyring(env.mapping)
    await keyring.check(source.repo)
    store = FileStore(tmp_path / "bucket")
    await setup_and_confirm(keyring, source.repo, store=store)
    row = await backups.create_backup(
        keyring, source.repo, store, database_url=migrated_url, tools=pg_tools
    )
    issued = await lifecycle.prepare_master_rotation(keyring, source.repo, actor_id=None)
    await lifecycle.commit_master_rotation(
        keyring,
        source.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=store,
    )

    target_url = new_database(migrated_url, fresh_databases)
    result = await backups.restore_backup(
        store,
        MasterKey.from_kit(issued.kit),
        backups.SqlRestoreTarget(target_url),
        tools=pg_tools,
        keyring_environ=env.mapping,
        backup_id=row.id,
    )
    assert result.reconciled
    assert result.status.code == "ready", result.status.message
    engine = create_engine(target_url)
    try:
        async with create_sessionmaker(engine)() as session:
            repo = SqlKeyRepository(session)
            rows = await repo.key_rows(KekKind.LIBRARY)
            assert {r.master_key_id.hex() for r in rows} == {issued.master_key_id}
            restored = Keyring(env.mapping)
            await restored.check(repo)
            assert (await restored.library_kek(repo, library_id)).version == 1
    finally:
        await engine.dispose()
