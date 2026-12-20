"""Migration tests. Need a real Postgres; skipped when none is configured (see conftest)."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from openphotos.db.models import Base


def test_upgrade_downgrade_upgrade(alembic_config: Config, database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        command.upgrade(alembic_config, "head")
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())

        command.downgrade(alembic_config, "base")
        assert set(inspect(engine).get_table_names()) <= {"alembic_version"}

        command.upgrade(alembic_config, "head")
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_models_match_migration(alembic_config: Config, database_url: str) -> None:
    """After upgrading, autogenerate must find nothing to change (no model/migration drift)."""
    engine = create_engine(database_url)
    try:
        command.upgrade(alembic_config, "head")
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == []
    finally:
        engine.dispose()
