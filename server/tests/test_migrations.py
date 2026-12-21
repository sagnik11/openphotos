"""Migration tests. Need a real Postgres; skipped when none is configured (see conftest)."""

import threading

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from openphotos.db import MIGRATION_LOCK_ID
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


def _fresh_config(alembic_config: Config) -> Config:
    """A separate Config per thread (Alembic keeps per-run state on it)."""
    assert alembic_config.config_file_name is not None
    cfg = Config(alembic_config.config_file_name)
    for key in ("script_location", "sqlalchemy.url"):
        value = alembic_config.get_main_option(key)
        assert value is not None
        cfg.set_main_option(key, value.replace("%", "%%"))
    return cfg


def test_upgrade_waits_for_the_migration_lock(alembic_config: Config, database_url: str) -> None:
    """An upgrade blocks while another session holds the migration advisory lock."""
    engine = create_engine(database_url)
    try:
        command.downgrade(alembic_config, "base")
        errors: list[BaseException] = []

        def upgrade() -> None:
            try:
                command.upgrade(_fresh_config(alembic_config), "head")
            except BaseException as exc:  # reported by the main thread
                errors.append(exc)

        worker = threading.Thread(target=upgrade)
        with engine.connect() as holder:
            holder.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            holder.commit()
            worker.start()
            worker.join(timeout=3)
            assert worker.is_alive(), "the upgrade did not wait for the migration lock"
            assert "users" not in inspect(engine).get_table_names()
            holder.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_LOCK_ID})
            holder.commit()
        worker.join(timeout=120)
        assert not worker.is_alive()
        assert not errors, errors
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_concurrent_upgrades_from_empty(alembic_config: Config, database_url: str) -> None:
    """Two upgrades started together on an empty database both succeed (one does the work)."""
    engine = create_engine(database_url)
    try:
        command.downgrade(alembic_config, "base")
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def upgrade() -> None:
            try:
                cfg = _fresh_config(alembic_config)
                barrier.wait(timeout=30)
                command.upgrade(cfg, "head")
            except BaseException as exc:  # reported by the main thread
                errors.append(exc)

        threads = [threading.Thread(target=upgrade) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=180)
        assert not errors, errors
        with engine.connect() as conn:
            heads = set(MigrationContext.configure(conn).get_current_heads())
        assert heads == set(ScriptDirectory.from_config(alembic_config).get_heads())
    finally:
        engine.dispose()
