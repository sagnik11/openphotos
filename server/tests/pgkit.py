"""More databases on the test server: empty ones to restore into, and ones set up like a hosting
provider's, where OpenPhotos has an ordinary role and the provider keeps things of its own."""

import os
import secrets
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from openphotos.ids import uuid7

SERVER_DIR = Path(__file__).resolve().parent.parent


def upgrade_process(database_url: str, *options: str) -> subprocess.Popen[bytes]:
    """`alembic upgrade head` in its own process, as the compose `migrate` service runs it.

    Separate processes, not threads: Alembic's ``context`` proxy is process-global, so two runs in
    one process would share it."""
    env = os.environ | {"OPENPHOTOS_DATABASE_URL": database_url}
    return subprocess.Popen(
        [sys.executable, "-m", "alembic", *options, "upgrade", "head"],
        cwd=SERVER_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def finish(proc: subprocess.Popen[bytes], timeout: float = 180) -> str:
    """Wait for an upgrade, which must succeed. Returns what it wrote."""
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        raise AssertionError(f"alembic did not finish: {out.decode(errors='replace')}") from None
    assert proc.returncode == 0, out.decode(errors="replace")
    return out.decode(errors="replace")


class Databases:
    def __init__(self, admin_url: str) -> None:
        self.admin_url = admin_url
        self._databases: list[str] = []
        self._roles: list[str] = []

    def _run(self, *statements: str, database: str | None = None) -> None:
        url = make_url(self.admin_url)
        if database is not None:
            url = url.set(database=database)
        engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
        try:
            with engine.connect() as conn:
                for statement in statements:
                    conn.exec_driver_sql(statement)
        finally:
            engine.dispose()

    def empty(self, *, like: str = "template1") -> str:
        """A new database; ``like``: the URL of one to copy, which nobody may be connected to."""
        template = make_url(like).database if "://" in like else like
        name = f"openphotos_test_{uuid7().hex[-12:]}"
        self._run(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
        self._databases.append(name)
        return make_url(self.admin_url).set(database=name).render_as_string(hide_password=False)

    def hosted(self) -> str:
        """An empty database owned by a role without privileges, as PlanetScale gives one out. The
        provider's schema cannot be read, its extension and event trigger cannot be recreated."""
        url = make_url(self.empty())
        name, role, password = str(url.database), f"tenant_{uuid7().hex[-12:]}", secrets.token_hex()
        self._run(
            f"CREATE ROLE \"{role}\" LOGIN NOSUPERUSER NOCREATEDB PASSWORD '{password}'",
            f'ALTER DATABASE "{name}" OWNER TO "{role}"',
        )
        self._roles.append(role)
        self._run(
            "CREATE SCHEMA provider",
            "CREATE TABLE provider.internal (id int PRIMARY KEY)",
            "CREATE FUNCTION provider.audit() RETURNS event_trigger LANGUAGE plpgsql "
            "AS $$ BEGIN END $$",
            "CREATE EVENT TRIGGER provider_audit ON ddl_command_end "
            "EXECUTE FUNCTION provider.audit()",
            "CREATE EXTENSION pg_stat_statements",  # brings views, in the public schema
            database=name,
        )
        return url.set(username=role, password=password).render_as_string(hide_password=False)

    def migrate(self, url: str, revision: str = "head") -> str:
        config = Config(str(SERVER_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(SERVER_DIR / "migrations"))
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        command.upgrade(config, revision)
        return url

    def drop(self) -> None:
        for name in self._databases:
            self._run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        for role in self._roles:
            self._run(f'DROP ROLE IF EXISTS "{role}"')
