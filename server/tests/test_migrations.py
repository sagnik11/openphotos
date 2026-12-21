"""Migration tests. Need a real Postgres; skipped when none is configured (see conftest)."""

import os
import subprocess
import sys
import time
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from openphotos.db import MIGRATION_LOCK_ID
from openphotos.db.models import Base

SERVER_DIR = Path(__file__).resolve().parent.parent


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


def _upgrade_process(database_url: str) -> subprocess.Popen[bytes]:
    """`alembic upgrade head` in its own process, as the compose `migrate` service runs it.

    Separate processes, not threads: Alembic's ``context`` proxy is process-global, so two runs in
    one process would share it."""
    env = os.environ | {"OPENPHOTOS_DATABASE_URL": database_url}
    return subprocess.Popen(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SERVER_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def _finish(proc: subprocess.Popen[bytes], timeout: float = 180) -> None:
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        raise AssertionError(f"alembic did not finish: {out.decode(errors='replace')}") from None
    assert proc.returncode == 0, out.decode(errors="replace")


def test_upgrade_waits_for_the_migration_lock(alembic_config: Config, database_url: str) -> None:
    """An upgrade blocks while another session holds the migration advisory lock."""
    engine = create_engine(database_url)
    proc: subprocess.Popen[bytes] | None = None
    try:
        command.downgrade(alembic_config, "base")
        with engine.connect() as holder:
            holder.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            holder.commit()
            try:
                proc = _upgrade_process(database_url)
                time.sleep(5)
                assert proc.poll() is None, "the upgrade did not wait for the migration lock"
                assert "users" not in inspect(engine).get_table_names()
            finally:
                holder.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_LOCK_ID})
                holder.commit()
        _finish(proc)
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        engine.dispose()


def test_concurrent_upgrades_from_empty(alembic_config: Config, database_url: str) -> None:
    """Two upgrades started together on an empty database both succeed (one does the work)."""
    engine = create_engine(database_url)
    procs: list[subprocess.Popen[bytes]] = []
    try:
        command.downgrade(alembic_config, "base")
        procs = [_upgrade_process(database_url) for _ in range(2)]
        for proc in procs:
            _finish(proc)
        with engine.connect() as conn:
            heads = set(MigrationContext.configure(conn).get_current_heads())
        assert heads == set(ScriptDirectory.from_config(alembic_config).get_heads())
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        engine.dispose()
