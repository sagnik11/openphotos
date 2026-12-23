"""Alembic environment. Runs migrations with a synchronous psycopg 3 engine.

Online runs take a Postgres advisory lock inside the migration transaction, so concurrent
``alembic upgrade`` runs (the compose ``migrate`` service started twice, an operator running it by
hand while the stack starts) are serialized: the second waits for the first to commit, then reads
``alembic_version`` again and finds nothing left to do. Postgres runs DDL inside the transaction
and no revision uses an autocommit block, so the transaction-scoped lock covers the whole run.

The site may be in use meanwhile. An ``ALTER TABLE`` that waits for a table (a backup reads them all
for minutes) makes everyone who comes after it wait too, so it waits ``LOCK_TIMEOUT`` at most. Then
the run is rolled back, which lets the others through, and tried again.
"""

import time
from typing import Any

from alembic import context
from alembic.runtime.migration import MigrationContext
from psycopg.errors import LockNotAvailable
from sqlalchemy import Connection, create_engine, pool, text
from sqlalchemy.exc import OperationalError

from openphotos.config import get_settings
from openphotos.db import MIGRATION_LOCK_ID
from openphotos.db.models import Base
from openphotos.db.session import with_system_roots

config = context.config
target_metadata = Base.metadata

LOCK_TIMEOUT = "15s"  # another: alembic -x lock_timeout=60s upgrade head
ATTEMPTS = 12
PAUSE_S = 10.0
# If the connection of this run is lost without a word, the server ends the transaction, and with it
# the locks. No revision may work this long between two statements.
IDLE_TIMEOUT = "2min"


def _url() -> str:
    # Verified TLS (sslmode=verify-full, e.g. PlanetScale) gets the system CA bundle as roots.
    return with_system_roots(
        config.get_main_option("sqlalchemy.url") or get_settings().database_url
    )


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _limit_waiting(connection: Connection) -> None:
    connection.execute(
        text(
            "SELECT set_config('lock_timeout', :lock, true), "
            "set_config('idle_in_transaction_session_timeout', :idle, true)"
        ),
        {
            "lock": context.get_x_argument(as_dictionary=True).get("lock_timeout", LOCK_TIMEOUT),
            "idle": IDLE_TIMEOUT,
        },
    )


def _after_revision(ctx: MigrationContext, step: Any, heads: Any, run_args: Any) -> None:
    if ctx.connection is not None:  # 0024 and 0025 set the timeout back to the server's
        _limit_waiting(ctx.connection)


def _migrate(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=target_metadata, on_version_apply=_after_revision
    )
    with context.begin_transaction():
        # Before Alembic reads alembic_version; released when the transaction ends. Waiting for
        # another run has no limit: nobody waits behind this lock but other runs.
        connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
        _limit_waiting(connection)
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_url(), poolclass=pool.NullPool)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with connectable.connect() as connection:
                _migrate(connection)
            return
        except OperationalError as exc:
            if not isinstance(exc.orig, LockNotAvailable) or attempt == ATTEMPTS:
                raise
        config.print_stdout(
            "A table is in use for longer than the migration may wait for it (a backup?). "
            "Nothing was changed. Trying again (%d of %d).",
            attempt + 1,
            ATTEMPTS,
        )
        time.sleep(PAUSE_S)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
