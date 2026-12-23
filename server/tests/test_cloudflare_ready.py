"""Running on a managed Postgres (PlanetScale) and an ephemeral container disk (CF-2).

Pool settings, TLS against the system roots, the PgBouncer warning, the LISTEN reconnect
backoff, scratch and cache on a fresh empty disk, and migrations as a role that is not a
superuser (the last one needs a test database).
"""

import asyncio
import os
import ssl
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from openphotos.backups.pg import connection_for
from openphotos.config import Settings
from openphotos.db import session as db_session
from openphotos.db.session import (
    DEFAULT_MAX_OVERFLOW,
    DEFAULT_POOL_SIZE,
    api_engine,
    create_reader,
    engine_from_settings,
    pool_size_for,
    pooler_warning,
    system_ca_bundle,
    with_system_roots,
    worker_engine,
)
from openphotos.jobs import scratch
from openphotos.jobs.runner import Worker, listen_dsn
from openphotos.storage.ciphertext_cache import open_ciphertext_cache

URL = "postgresql+psycopg://app:pw@db.example.test:5432/postgres"


# Pools


def test_pool_defaults_are_conservative() -> None:
    settings = Settings(database_url=URL)
    assert settings.db_pool_size is None
    assert settings.db_max_overflow == DEFAULT_MAX_OVERFLOW == 5
    assert pool_size_for(settings) == DEFAULT_POOL_SIZE == 5
    # The worker asks for a connection per job slot plus its loop.
    assert pool_size_for(settings, min_pool_size=9) == 9


@pytest.mark.anyio
async def test_pool_settings_reach_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHOTOS_DB_POOL_SIZE", "3")
    monkeypatch.setenv("OPENPHOTOS_DB_MAX_OVERFLOW", "1")
    monkeypatch.setenv("OPENPHOTOS_DB_POOL_TIMEOUT_SECONDS", "7.5")
    monkeypatch.setenv("OPENPHOTOS_DB_POOL_RECYCLE_SECONDS", "600")
    settings = Settings(database_url=URL)
    assert pool_size_for(settings, min_pool_size=20) == 3  # an explicit size wins
    engine = engine_from_settings(settings, min_pool_size=20)
    try:
        pool = engine.sync_engine.pool
        assert pool.size() == 3  # pyright: ignore[reportAttributeAccessIssue]
        assert pool._max_overflow == 1  # pyright: ignore[reportAttributeAccessIssue]
        assert pool._timeout == 7.5  # pyright: ignore[reportAttributeAccessIssue]
        assert pool._recycle == 600
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_worker_keeps_the_connections_it_may_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("OPENPHOTOS_DB_POOL_SIZE", "OPENPHOTOS_DB_MAX_OVERFLOW"):
        monkeypatch.delenv(name, raising=False)
    engine = worker_engine(Settings(database_url=URL), slots=2)
    try:
        pool = engine.sync_engine.pool
        assert pool.size() == 10  # pyright: ignore[reportAttributeAccessIssue]
        assert pool._max_overflow == 0  # pyright: ignore[reportAttributeAccessIssue]
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_api_keeps_the_connections_it_may_open(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENPHOTOS_DB_POOL_SIZE", "OPENPHOTOS_DB_MAX_OVERFLOW"):
        monkeypatch.delenv(name, raising=False)
    engine = api_engine(Settings(database_url=URL))
    try:
        pool = engine.sync_engine.pool
        assert pool.size() == 10  # pyright: ignore[reportAttributeAccessIssue]
        assert pool._max_overflow == 0  # pyright: ignore[reportAttributeAccessIssue]
        reader = create_reader(engine)()
        assert reader.get_bind().pool is pool  # pyright: ignore[reportAttributeAccessIssue]
        assert reader.get_bind().get_execution_options()["isolation_level"] == "AUTOCOMMIT"
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_reader_behind_a_transaction_pooler_uses_transactions() -> None:
    engine = api_engine(Settings(database_url=URL.replace(":5432", ":6432")))
    try:
        assert "isolation_level" not in create_reader(engine)().get_bind().get_execution_options()
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_a_connection_that_broke_while_idle_is_replaced(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first use after an idle time finds a dead connection and opens another; a connection
    in constant use is not tried out again each time."""
    admin = db_session.create_engine(database_url)
    engine = create_async_engine(database_url, pool_size=1, max_overflow=0)
    db_session.ping_idle_connections(engine, after=0.3)
    pings = 0
    dialect = engine.sync_engine.dialect
    do_ping = dialect.do_ping

    def counted(connection: Any) -> bool:
        nonlocal pings
        pings += 1
        return do_ping(connection)

    monkeypatch.setattr(dialect, "do_ping", counted)
    try:
        pids = []
        for _ in range(3):
            async with engine.connect() as db:
                pids.append(await db.scalar(sa.text("SELECT pg_backend_pid()")))
        assert len(set(pids)) == 1 and pings == 0
        async with admin.connect() as db:
            await db.execute(sa.text("SELECT pg_terminate_backend(:pid)"), {"pid": pids[0]})
        await asyncio.sleep(0.5)
        async with engine.connect() as db:
            assert await db.scalar(sa.text("SELECT pg_backend_pid()")) != pids[0]
        assert pings == 1
    finally:
        await engine.dispose()
        await admin.dispose()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENPHOTOS_DB_POOL_SIZE", "0"),
        ("OPENPHOTOS_DB_MAX_OVERFLOW", "-1"),
        ("OPENPHOTOS_DB_POOL_TIMEOUT_SECONDS", "0"),
        ("OPENPHOTOS_DB_POOL_RECYCLE_SECONDS", "5"),
        ("OPENPHOTOS_WORKER_HEALTH_PORT", "70000"),
    ],
)
def test_bad_pool_settings_are_refused(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


# TLS


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A CA bundle named by SSL_CERT_FILE, as in the image."""
    path = tmp_path / "ca-certificates.crt"
    path.write_text("-----BEGIN CERTIFICATE-----\n")
    monkeypatch.setenv("SSL_CERT_FILE", str(path))
    return str(path)


def test_the_system_bundle_follows_ssl_cert_file(bundle: str) -> None:
    assert ssl.get_default_verify_paths().cafile == bundle
    assert system_ca_bundle() == bundle


def test_verified_tls_gets_the_system_roots(bundle: str) -> None:
    for mode in ("verify-full", "verify-ca"):
        url = make_url(with_system_roots(f"{URL}?sslmode={mode}"))
        assert url.query["sslmode"] == mode
        assert url.query["sslrootcert"] == bundle
        assert url.password == "pw"  # not masked
    # A named root, libpq's own "system", and the modes that do not verify are left alone.
    for unchanged in (
        f"{URL}?sslmode=verify-full&sslrootcert=/etc/ca.pem",
        f"{URL}?sslmode=verify-full&sslrootcert=system",
        f"{URL}?sslmode=require",
        f"{URL}?sslmode=disable",
        URL,
        "not a url",
    ):
        assert with_system_roots(unchanged) == unchanged


def test_without_a_bundle_libpq_reports_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db_session, "system_ca_bundle", lambda: None)
    assert with_system_roots(f"{URL}?sslmode=verify-full") == f"{URL}?sslmode=verify-full"


def test_every_connection_path_uses_the_system_roots(bundle: str) -> None:
    url = f"{URL}?sslmode=verify-full"
    # API and worker engines.
    assert make_url(with_system_roots(url)).query["sslrootcert"] == bundle
    # The worker's LISTEN connection (libpq URL).
    dsn = listen_dsn(url)
    assert dsn.startswith("postgresql://") and f"sslrootcert={bundle}" in unquote(dsn)
    # pg_dump / psql for backups get it as PG* variables.
    env = connection_for(url).env
    assert env["PGSSLMODE"] == "verify-full"
    assert env["PGSSLROOTCERT"] == bundle


@pytest.mark.anyio
async def test_the_engine_passes_tls_to_psycopg(bundle: str) -> None:
    engine = engine_from_settings(Settings(database_url=f"{URL}?sslmode=verify-full"))
    try:
        _, params = engine.sync_engine.dialect.create_connect_args(engine.url)
        assert params["sslmode"] == "verify-full"
        assert params["sslrootcert"] == bundle
    finally:
        await engine.dispose()


def test_pgbouncer_port_is_called_out() -> None:
    assert pooler_warning(URL) is None
    assert pooler_warning(f"{URL}?sslmode=verify-full") is None
    warning = pooler_warning(URL.replace(":5432", ":6432"))
    assert warning is not None and "5432" in warning and "LISTEN" in warning
    assert pooler_warning(f"{URL}?pgbouncer=true") is not None
    assert pooler_warning("not a url") is None


# LISTEN reconnects


def test_listen_reconnects_back_off_with_jitter_and_a_cap() -> None:
    worker = Worker.__new__(Worker)
    worker._listen_reconnect = 1.0
    worker._listen_max_reconnect = 60.0
    for failures, base in ((1, 1.0), (2, 2.0), (3, 4.0), (6, 32.0), (7, 60.0), (40, 60.0)):
        delays = [worker._listen_delay(failures) for _ in range(50)]
        assert all(0.75 * base <= d <= 1.25 * base for d in delays), (failures, delays)
    assert len({worker._listen_delay(3) for _ in range(20)}) > 1  # jittered


# An ephemeral disk


def test_scratch_on_a_fresh_empty_disk(tmp_path: Path) -> None:
    root = tmp_path / "var" / "lib" / "openphotos" / "scratch"  # nothing exists yet
    settings = Settings(scratch_dir=root)
    with scratch.job_directory(settings, need_bytes=1024) as job:
        (job / "input").write_bytes(b"x")
        assert job.parent == root
    assert os.listdir(root) == []  # cleaned up per job
    if os.name == "posix":
        assert root.stat().st_mode & 0o777 == 0o700
    assert scratch.filesystem_kind(root) in ("disk", "tmpfs")


def test_cache_on_a_fresh_empty_disk_or_none(tmp_path: Path) -> None:
    assert open_ciphertext_cache(Settings()) is None  # optional: off when unset
    root = tmp_path / "var" / "cache" / "openphotos"
    cache = open_ciphertext_cache(Settings(ciphertext_cache_dir=root))
    assert cache is not None and root.is_dir()


# No superuser


def test_migrations_run_as_an_owner_that_is_not_a_superuser(
    database_url: str, alembic_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PlanetScale (and most managed Postgres) gives no superuser. Create a plain role that owns a
    fresh database and migrate it as that role."""
    suffix = uuid.uuid4().hex[:8]
    role, dbname, password = f"op_owner_{suffix}", f"op_cf_{suffix}", "pw-" + suffix
    admin = sa.create_engine(database_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            superuser = conn.execute(
                sa.text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            ).scalar()
            creator = conn.execute(
                sa.text(
                    "SELECT rolcreaterole AND rolcreatedb FROM pg_roles"
                    " WHERE rolname = current_user"
                )
            ).scalar()
            if not (superuser or creator):
                pytest.skip("the test database role cannot create roles and databases")
            conn.execute(
                sa.text(
                    f"CREATE ROLE {role} LOGIN PASSWORD '{password}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                )
            )
            conn.execute(sa.text(f"CREATE DATABASE {dbname} OWNER {role}"))
        owner_url = (
            make_url(database_url)
            .set(username=role, password=password, database=dbname)
            .render_as_string(hide_password=False)
        )
        cfg = Config(alembic_config.config_file_name)
        cfg.set_main_option(
            "script_location", alembic_config.get_main_option("script_location") or ""
        )
        cfg.set_main_option("sqlalchemy.url", owner_url.replace("%", "%%"))
        monkeypatch.setenv("OPENPHOTOS_DATABASE_URL", owner_url)
        command.upgrade(cfg, "head")
        owner = sa.create_engine(owner_url)
        try:
            with owner.connect() as conn:
                assert (
                    conn.execute(sa.text("SELECT current_setting('is_superuser')")).scalar()
                    == "off"
                )
                assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
                extensions = (
                    conn.execute(sa.text("SELECT extname FROM pg_extension")).scalars().all()
                )
                assert set(extensions) <= {"plpgsql"}  # nothing PlanetScale must enable today
        finally:
            owner.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE IF EXISTS {dbname} WITH (FORCE)"))
            conn.execute(sa.text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()
