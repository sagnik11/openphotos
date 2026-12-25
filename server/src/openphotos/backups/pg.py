"""Running ``pg_dump`` and ``pg_restore`` as subprocesses.

* No shell is ever involved: arguments are passed as a list to ``create_subprocess_exec``.
* The password never appears on a command line (process listings show those): connection
  details go into the child's environment as ``PGHOST``, ``PGPORT``, ``PGUSER``, ``PGPASSWORD``
  and ``PGDATABASE``, built from the SQLAlchemy URL.
* The child gets no ``OPENPHOTOS_*`` variable (in particular never ``OPENPHOTOS_MASTER_KEY``) and
  no inherited ``PG*`` variable that could point it at another database.

The tools must match the server they talk to: an older ``pg_dump`` refuses a newer server, and
``pg_restore`` writes settings an older server rejects (``transaction_timeout``, from 17). A path
with ``{major}`` in it, as in the image, is filled in with the major version of the server.

Only the schema OpenPhotos lives in is dumped and restored. A hosted database (PlanetScale) can hold
schemas, extensions and event triggers of the provider, which an ordinary role can neither read
nor create again. OpenPhotos uses no extension; the migration that adds one (pgvector) has to make
``restore_backup`` create it first, and the round-trip tests fail until it does.
"""

import asyncio
import contextlib
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from openphotos.config import Settings
from openphotos.db.session import create_engine, with_system_roots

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
# Vectors of pictures and faces: large, and what a backup should not carry around. What was read in
# photos: deleting it has to reach it, and it can be read again. And what is kept
# for a minute only, to undo a merge of two people.
REMADE_TABLES = ("asset_vectors", "face_vectors", "asset_texts", "people_merges")


MAJOR = "{major}"


class PgToolError(Exception):
    """``pg_dump`` or ``pg_restore`` failed. The message has the exit code and the tail of its
    stderr (which names databases and tables, never the password)."""

    code = "pg_tool_failed"


class PgUnusable(PgToolError):  # noqa: N818 - reads as a state
    """There is no tool for this server; trying again does not help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PgUnreachable(PgToolError):  # noqa: N818 - reads as a state
    code = "database_unreachable"


@dataclass(frozen=True, slots=True)
class Server:
    major: int
    schema: str | None  # where unqualified names go: OpenPhotos's tables


async def server_facts(database_url: str) -> Server:
    engine = create_engine(database_url, pool_size=1, max_overflow=0)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    sa.text(
                        "SELECT current_setting('server_version_num')::int / 10000 AS major, "
                        "current_schema() AS schema"
                    )
                )
            ).one()
    except SQLAlchemyError as exc:
        reason = str(getattr(exc, "orig", None) or type(exc).__name__).strip().splitlines()
        raise PgUnreachable(f"the database did not answer: {reason[0] if reason else ''}") from None
    finally:
        await engine.dispose()
    return Server(row.major, row.schema)


def _installed(template: str) -> list[int]:
    """The major versions there is a tool for."""
    head, tail = template.split(MAJOR, 1)
    folder = Path(head) if head.endswith(("/", os.sep)) else Path(head).parent
    if not folder.is_dir():
        return []
    found = {int(m) for entry in folder.iterdir() for m in re.findall(r"\d+", entry.name)}
    return sorted(m for m in found if Path(f"{head}{m}{tail}").is_file())


def _tool(path: str, major: int) -> tuple[str]:
    if MAJOR not in path:
        if shutil.which(path) is None:
            raise PgUnusable("pg_tools_missing", f"{path} was not found.")
        return (path,)
    chosen = path.replace(MAJOR, str(major), 1)
    if Path(chosen).is_file():
        return (chosen,)
    have = _installed(path)
    if not have:
        raise PgUnusable("pg_tools_missing", f"{chosen} was not found.")
    raise PgUnusable(
        "postgres_version_unsupported",
        f"The database runs PostgreSQL {major}. This version of OpenPhotos can back up and restore "
        f"PostgreSQL {', '.join(map(str, have))}.",
    )


def newest_pg_restore(settings: Settings) -> tuple[str]:
    """The ``pg_restore`` that reads the most backups, for reading one without a server: it knows
    the format of its own version and all older ones."""
    path = settings.pg_restore_path
    if MAJOR not in path:
        return _tool(path, 0)
    have = _installed(path)
    if not have:
        raise PgUnusable("pg_tools_missing", f"{path} was not found.")
    return _tool(path, have[-1])


@dataclass(frozen=True, slots=True)
class PgTools:
    pg_dump: Sequence[str] = ("pg_dump",)
    pg_restore: Sequence[str] = ("pg_restore",)
    schema: str | None = None  # None: everything in the database

    @classmethod
    def for_server(cls, settings: Settings, server: Server) -> "PgTools":
        return cls(
            _tool(settings.pg_dump_path, server.major),
            _tool(settings.pg_restore_path, server.major),
            server.schema,
        )

    @classmethod
    async def for_database(cls, settings: Settings, database_url: str) -> "PgTools":
        """The tools for the version this database runs. Raises ``PgToolError``."""
        return cls.for_server(settings, await server_facts(database_url))

    def dump_command(self) -> list[str]:
        command = [*self.pg_dump, "--format=custom", "--no-password"]
        # The tables without their rows: made again from the photos after a restore.
        command += [f"--exclude-table-data=*.{table}" for table in REMADE_TABLES]
        if self.schema is not None:  # a pattern: quoted, it means exactly this name
            quoted = self.schema.replace('"', '""')
            command.append(f'--schema="{quoted}"')
        return command

    def restore_command(self, dbname: str) -> list[str]:
        command = [
            *self.pg_restore,
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
            "--single-transaction",
            "--no-password",
            f"--dbname={dbname}",
        ]
        if self.schema is not None:  # a plain name; also leaves out CREATE SCHEMA
            command.append(f"--schema={self.schema}")
        return command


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
    # ``wait`` returns when the pipes have ended, too. asyncio stops reading a pipe whose buffer is
    # full, so what is in there has to go, or it would wait for ever.
    with contextlib.suppress(RuntimeError):  # somebody else is reading it already
        await drain(proc.stdout)
    with contextlib.suppress(ProcessLookupError):
        await proc.wait()
