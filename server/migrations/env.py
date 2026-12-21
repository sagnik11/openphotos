"""Alembic environment. Runs migrations with a synchronous psycopg 3 engine.

Online runs take a Postgres advisory lock inside the migration transaction, so concurrent
``alembic upgrade`` runs (the compose ``migrate`` service started twice, an operator running it by
hand while the stack starts) are serialized: the second waits for the first to commit, then reads
``alembic_version`` again and finds nothing left to do. Postgres runs DDL inside the transaction
and no revision uses an autocommit block, so the transaction-scoped lock covers the whole run.
"""

from alembic import context
from sqlalchemy import create_engine, pool, text

from openphotos.config import get_settings
from openphotos.db import MIGRATION_LOCK_ID
from openphotos.db.models import Base
from openphotos.db.session import with_system_roots

config = context.config
target_metadata = Base.metadata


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


def run_migrations_online() -> None:
    connectable = create_engine(_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            # Before Alembic reads alembic_version; released when the transaction ends.
            connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
