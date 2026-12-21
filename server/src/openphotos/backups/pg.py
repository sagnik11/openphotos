"""Running ``pg_dump`` and ``pg_restore`` as subprocesses.

* No shell is ever involved: arguments are passed as a list to ``create_subprocess_exec``.
* The password never appears on a command line (process listings show those): connection
  details go into the child's environment as ``PGHOST``, ``PGPORT``, ``PGUSER``, ``PGPASSWORD``
  and ``PGDATABASE``, built from the SQLAlchemy URL.
* The child gets no ``OPENPHOTOS_*`` variable (in particular never ``OPENPHOTOS_MASTER_KEY``) and
  no inherited ``PG*`` variable that could point it at another database.
"""

import asyncio
import contextlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.engine import make_url

from openphotos.config import Settings
from openphotos.db.session import with_system_roots

#: URL query parameters passed on to libpq, and the variable each becomes.
_LIBPQ_QUERY = {
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "host": "PGHOST",
    "port": "PGPORT",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
}
_STDERR_LIMIT = 8 * 1024
READ_SIZE = 64 * 1024


class PgToolError(Exception):
    """``pg_dump`` or ``pg_restore`` failed. The message has the exit code and the tail of its
    stderr (which names databases and tables, never the password)."""


@dataclass(frozen=True, slots=True)
class PgTools:
    pg_dump: Sequence[str] = ("pg_dump",)
    pg_restore: Sequence[str] = ("pg_restore",)

    @classmethod
    def from_settings(cls, settings: Settings) -> "PgTools":
        return cls((settings.pg_dump_path,), (settings.pg_restore_path,))


@dataclass(frozen=True, slots=True)
class Connection:
    """libpq connection settings for one database. ``repr`` hides the environment."""

    env: Mapping[str, str]
    dbname: str

    def __repr__(self) -> str:
        return f"Connection(dbname={self.dbname!r})"


def connection_for(database_url: str) -> Connection:
    url = make_url(with_system_roots(database_url))
    if not url.drivername.startswith("postgresql"):
        raise ValueError("backups need a PostgreSQL database URL")
    if not url.database:
        raise ValueError("the database URL names no database")
    env: dict[str, str] = {"PGDATABASE": url.database, "PGAPPNAME": "openphotos-backup"}
    if url.host:
        env["PGHOST"] = url.host
    if url.port:
        env["PGPORT"] = str(url.port)
    if url.username:
        env["PGUSER"] = url.username
    if url.password is not None:
        env["PGPASSWORD"] = str(url.password)
    for name, value in url.query.items():
        variable = _LIBPQ_QUERY.get(name)
        if variable is None:
            continue
        env[variable] = value if isinstance(value, str) else value[-1]
    return Connection(env, url.database)


def child_environment(conn: Connection, base: Mapping[str, str] | None = None) -> dict[str, str]:
    source = os.environ if base is None else base
    env = {
        k: v
        for k, v in source.items()
        if not k.upper().startswith("OPENPHOTOS_") and not k.upper().startswith("PG")
    }
    env.update(conn.env)
    return env


async def drain(stream: asyncio.StreamReader | None) -> bytes:
    """Read a stream to the end, keeping only the last few KiB (for error messages)."""
    if stream is None:
        return b""
    tail = bytearray()
    while chunk := await stream.read(READ_SIZE):
        tail += chunk
        if len(tail) > _STDERR_LIMIT:
            del tail[: len(tail) - _STDERR_LIMIT]
    return bytes(tail)


def describe_failure(tool: str, code: int | None, stderr: bytes) -> str:
    text = stderr.decode("utf-8", "replace").strip()
    lines = text.splitlines()[-5:]
    detail = " | ".join(line.strip() for line in lines) if lines else "no output"
    return f"{tool} failed (exit code {code}): {detail}"


async def stop(proc: asyncio.subprocess.Process) -> None:
    """Kill a child that is still running and reap it."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(ProcessLookupError):
        await proc.wait()
