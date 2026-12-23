"""Database engines, and the connection URL rules shared by every Postgres client of the server.

TLS (design cloudflare-native.md section 4): ``OPENPHOTOS_DATABASE_URL`` takes libpq's TLS
parameters in its query string, for example a PlanetScale Postgres URL ending in
``?sslmode=verify-full``. ``verify-ca`` and ``verify-full`` need trusted roots: libpq's default
is ``~/.postgresql/root.crt``, which no container has, so ``with_system_roots`` points
``sslrootcert`` at the system CA bundle when the URL does not name one. ``sslrootcert=system``
(libpq 16 and later) is left as it is. ``sslmode=require`` encrypts without checking the
certificate, as libpq does. The same URL reaches every client: the SQLAlchemy engines, the LISTEN
connections (``jobs.runner.listen_dsn``), Alembic and ``pg_dump``/``pg_restore`` (as ``PGSSL*``
variables, ``backups.pg``).

Pools: one ``QueuePool`` per process of ``OPENPHOTOS_DB_POOL_SIZE`` connections plus up to
``OPENPHOTOS_DB_MAX_OVERFLOW`` more under load; the LISTEN connections are separate, one each in
the API and the worker. Hosted Postgres plans limit connections, so the defaults are small.
"""

import contextlib
import os
import ssl
import time
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import event, exc
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from openphotos.config import Settings

DEFAULT_POOL_SIZE = 5
DEFAULT_MAX_OVERFLOW = 5
DEFAULT_POOL_TIMEOUT = 30.0
DEFAULT_POOL_RECYCLE = 1800
#: A connection that sat in the pool for longer than this is tried out before it is used.
PING_AFTER_SECONDS = 10.0

#: What the statements that scan a whole library run with (``library.filters.no_jit`` says why).
SCAN_SETTINGS = {"jit": "off", "work_mem": "64MB", "plan_cache_mode": "force_custom_plan"}
#: Set in ``Connection.info`` of connections that have ``SCAN_SETTINGS`` for good.
SCANS_READY = "openphotos_scans_ready"

#: libpq ``sslmode`` values that check the server certificate against trusted roots.
VERIFYING_MODES = frozenset({"verify-ca", "verify-full"})
#: Where Linux distributions keep the system CA bundle (Debian first: the server image).
SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)
#: The PgBouncer port of PlanetScale Postgres (and the PgBouncer default): transaction pooling,
#: which breaks ``LISTEN``. The server needs the direct port (5432).
POOLER_PORTS = frozenset({6432})


def system_ca_bundle() -> str | None:
    """The CA bundle OpenSSL would use by default (``SSL_CERT_FILE`` wins), or ``None``."""
    paths = ssl.get_default_verify_paths()
    for candidate in (paths.cafile, paths.openssl_cafile, *SYSTEM_CA_BUNDLES):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def with_system_roots(database_url: str) -> str:
    """``database_url`` with ``sslrootcert`` set to the system CA bundle when it asks for a
    verified TLS connection (``sslmode=verify-ca`` or ``verify-full``) without naming the roots.

    Any other URL is returned unchanged, as is one without a bundle to point at (libpq then
    reports the missing root certificate itself).
    """
    try:
        url = make_url(database_url)
    except ArgumentError:  # not a URL we can rewrite; the driver reports it
        return database_url
    query = url.query
    if query.get("sslmode") not in VERIFYING_MODES or query.get("sslrootcert"):
        return database_url
    bundle = system_ca_bundle()
    if bundle is None:
        return database_url
    return url.update_query_dict({"sslrootcert": bundle}).render_as_string(hide_password=False)


def is_pooled(database_url: str | URL) -> bool:
    """Whether the URL points at a transaction-pooling PgBouncer: each transaction may then run on
    another connection of the server, so nothing that is set for a session lasts."""
    try:
        url = make_url(database_url)
    except ArgumentError:
        return False
    return url.port in POOLER_PORTS or str(url.query.get("pgbouncer", "")).lower() == "true"


def pooler_warning(database_url: str) -> str | None:
    """A warning when the URL points at a transaction-pooling PgBouncer port, else ``None``."""
    if is_pooled(database_url):
        port = make_url(database_url).port
        return (
            f"OPENPHOTOS_DATABASE_URL uses port {port}, a PgBouncer (transaction pooling) "
            "port. LISTEN/NOTIFY does not work through it: live updates and job wake-ups fall back "
            "to polling. Use the direct Postgres port (5432)."
        )
    return None


def create_engine(
    database_url: str,
    *,
    pool_size: int = DEFAULT_POOL_SIZE,
    max_overflow: int = DEFAULT_MAX_OVERFLOW,
    pool_timeout: float = DEFAULT_POOL_TIMEOUT,
    pool_recycle: int = DEFAULT_POOL_RECYCLE,
    connect_args: dict[str, Any] | None = None,
) -> AsyncEngine:
    """An engine for ``database_url``. ``ping_idle_connections`` replaces a connection the server
    or a proxy closed while it sat in the pool; ``pool_recycle`` retires connections before idle
    timeouts in between can cut them."""
    engine = create_async_engine(
        with_system_roots(database_url),
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        pool_recycle=pool_recycle,
        pool_use_lifo=True,  # the one used last: the others stay idle, and need no ping
        connect_args=connect_args or {},
    )
    ping_idle_connections(engine)
    return engine


def ping_idle_connections(engine: AsyncEngine, after: float = PING_AFTER_SECONDS) -> None:
    """What ``pool_pre_ping`` does, but only for connections that were idle for ``after`` seconds.
    The plain option costs every transaction a round trip, which is a quarter of a second when the
    database is on another continent. A connection that broke less than ``after`` seconds ago fails
    the statement that finds out, and SQLAlchemy then replaces the whole pool."""
    dialect = engine.sync_engine.dialect

    @event.listens_for(engine.sync_engine, "checkin")
    def returned(_connection: Any, record: Any) -> None:
        record.info["idle_since"] = time.monotonic()

    @event.listens_for(engine.sync_engine, "checkout")
    def taken(connection: Any, record: Any, _proxy: Any) -> None:
        idle_since = record.info.pop("idle_since", None)
        if idle_since is None or time.monotonic() - idle_since < after:
            return
        try:
            alive = dialect.do_ping(connection)
        except Exception as error:
            if not dialect.is_disconnect(error, connection, None):  # type: ignore[arg-type]
                raise
            alive = False
        if not alive:
            raise exc.InvalidatePoolError()


def engine_of(session: AsyncSession) -> AsyncEngine:
    """The engine a session from ``create_sessionmaker`` takes its connections from."""
    bind = session.get_bind()
    return AsyncEngine(bind if isinstance(bind, Engine) else bind.engine)


@contextlib.asynccontextmanager
async def autocommit_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session whose every statement is a transaction of its own: one round trip instead of
    three (``BEGIN``, the statement, ``COMMIT``)."""
    async with (
        engine.connect() as connection,
        AsyncSession(
            await connection.execution_options(isolation_level="AUTOCOMMIT"),
            expire_on_commit=False,
        ) as session,
    ):
        yield session


def pool_size_for(settings: Settings, *, min_pool_size: int = 0) -> int:
    """``OPENPHOTOS_DB_POOL_SIZE`` if set, else the default raised to ``min_pool_size`` (the
    worker asks for one connection per job slot plus its own loop)."""
    if settings.db_pool_size is not None:
        return settings.db_pool_size
    return max(DEFAULT_POOL_SIZE, min_pool_size)


def engine_from_settings(settings: Settings, *, min_pool_size: int = 0) -> AsyncEngine:
    """The engine of a long-running process (API, worker, CLI), sized by the ``OPENPHOTOS_DB_*``
    settings."""
    return _engine(
        settings, pool_size_for(settings, min_pool_size=min_pool_size), settings.db_max_overflow
    )


def worker_engine(settings: Settings, *, slots: int) -> AsyncEngine:
    """The worker's engine. Jobs hold a connection only while they write, and share as many as
    ``engine_from_settings`` would open at most. All of them are kept: opening one takes half a
    dozen round trips, and an overflow connection is closed after every use. Statements are not
    prepared, which would cost each of them another round trip on each connection."""
    size = pool_size_for(settings, min_pool_size=slots + 2) + settings.db_max_overflow
    return _engine(settings, size, 0, connect_args={"prepare_threshold": None})


def api_engine(settings: Settings) -> AsyncEngine:
    """The engine of the API. The app opens with half a dozen requests at once, and each waits for
    every round trip to a database that may be 230 ms away. So all connections are kept and no
    statement is prepared, as in ``worker_engine``, and ``SCAN_SETTINGS`` are set once for each
    connection instead of in every transaction. Through a transaction pooler they would be lost, or
    land on someone else's connection: there ``library.filters.no_jit`` sets them for each scan."""
    engine = _engine(
        settings,
        pool_size_for(settings) + settings.db_max_overflow,
        0,
        connect_args={"prepare_threshold": None},
    )

    if is_pooled(settings.database_url):
        return engine

    @event.listens_for(engine.sync_engine, "connect")
    def opened(connection: Any, record: Any) -> None:
        connection.autocommit = True
        with contextlib.closing(connection.cursor()) as cursor:
            cursor.execute(
                "SELECT "
                + ", ".join(
                    f"set_config('{name}', '{value}', false)"
                    for name, value in SCAN_SETTINGS.items()
                )
            )
        connection.autocommit = False
        record.info[SCANS_READY] = True

    return engine


def create_reader(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Sessions for requests that only read: every statement is a transaction of its own, which
    saves the round trips of ``BEGIN`` and ``ROLLBACK``. Each statement sees what was committed
    when it began, as it does in the default isolation level (read committed) anyway.

    Behind a transaction pooler they are ordinary sessions: ``SCAN_SETTINGS`` then last for one
    transaction, which has to hold the statement they are for."""
    if is_pooled(engine.url):
        return create_sessionmaker(engine)
    return create_sessionmaker(engine.execution_options(isolation_level="AUTOCOMMIT"))


def _engine(
    settings: Settings,
    pool_size: int,
    max_overflow: int,
    connect_args: dict[str, Any] | None = None,
) -> AsyncEngine:
    return create_engine(
        settings.database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_recycle=settings.db_pool_recycle_seconds,
        connect_args=connect_args,
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        yield session
