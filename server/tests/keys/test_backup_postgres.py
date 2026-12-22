"""Real pg_dump -> OPHE -> bucket -> pg_restore round trip into a fresh database.

Needs Postgres (``OPENPHOTOS_TEST_DATABASE_URL``) and the PostgreSQL client tools on PATH. CI
has both and sets ``OPENPHOTOS_REQUIRE_PG_DUMP=1`` so a missing ``pg_dump`` fails instead of
skipping.
"""

import asyncio
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from keyharness import SqlHarness
from keykit import Env, answers_for, setup_and_confirm

from openphotos.backups import service as backups
from openphotos.backups.pg import PgTools
from openphotos.config import Settings
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import Expect, Role, decrypt_object
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.keys import lifecycle
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import BackupRow
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.file import FileStore
from pgkit import Databases

pytestmark = pytest.mark.anyio

CANARY_NAME = "Backup Canary 5d1e"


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


async def _contents(
    store: FileStore, row: BackupRow, keyring: Keyring, source: SqlHarness, tools: PgTools
) -> str:
    """What ``pg_restore --list`` says about a stored backup."""
    system_key = await keyring.system_kek(source.repo)
    dump = decrypt_object(
        b"".join([p async for p in await store.get(row.key)]),
        system_key,
        Expect.for_kek(system_key, role=Role.DB_BACKUP, object_id=row.id),
    )
    done = await asyncio.to_thread(
        subprocess.run, [*tools.pg_restore, "--list"], input=dump, capture_output=True, check=True
    )
    return done.stdout.decode()


async def test_pg_dump_round_trip_into_a_fresh_database(
    source: SqlHarness,
    migrated_url: str,
    env: Env,
    tmp_path: Path,
    pg_tools: PgTools,
    databases: Databases,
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

    # The version was read from the live server: its own pg_dump made this, its pg_restore reads it.
    major = await _scalar(migrated_url, "SELECT current_setting('server_version_num')::int / 10000")
    for tool in (pg_tools.pg_dump, pg_tools.pg_restore):
        assert Path(tool[0]).parts[-3:-1] == (str(major), "bin")
    contents = await _contents(store, row, keyring, source, pg_tools)
    assert f"Dumped from database version: {major}." in contents
    assert f"Dumped by pg_dump version: {major}." in contents

    # Restore into a new, empty database.
    target_url = databases.empty()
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
    databases: Databases,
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

    target_url = databases.empty()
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


async def test_an_ordinary_role_on_a_hosted_database(
    env: Env, tmp_path: Path, pg_tools: PgTools, databases: Databases
) -> None:
    source_url, target_url = databases.migrate(databases.hosted()), databases.hosted()
    settings = Settings(database_url=source_url)
    store = FileStore(tmp_path / "bucket")
    engine = create_engine(source_url)
    try:
        async with create_sessionmaker(engine)() as session:
            source = SqlHarness(session)
            await source.add_library()
            keyring = Keyring(env.mapping)
            await keyring.check(source.repo)
            issued = await setup_and_confirm(keyring, source.repo, store=store)
            await backups.run_backup(keyring, source.repo, store, settings)
    finally:
        await engine.dispose()

    result = await backups.restore_backup(
        store,
        MasterKey.from_kit(issued.kit),
        backups.SqlRestoreTarget(target_url),
        tools=await PgTools.for_database(settings, target_url),
        keyring_environ=env.mapping,
    )
    assert result.status.code == "ready", result.status.message
    assert await _scalar(target_url, "SELECT count(*) FROM library_keys") == 1
    assert not await backups.SqlRestoreTarget(target_url).is_empty()
    # Nothing is missing: every table, index, trigger and constraint of the original is there.
    for sql in (
        "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace",
        "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal",
        "SELECT count(*) FROM pg_constraint WHERE connamespace = 'public'::regnamespace",
        "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace",
    ):
        assert await _scalar(target_url, sql) == await _scalar(source_url, sql), sql
    databases.migrate(target_url)  # an upgrade goes on from here
