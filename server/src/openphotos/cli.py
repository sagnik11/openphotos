"""The ``openphotos`` command: key lifecycle and database backups (OP-019).

::

    openphotos keys init               new master key for OPENPHOTOS_MASTER_KEY (no database needed)
    openphotos keys check [--stdin]    validate OPENPHOTOS_MASTER_KEY(_FILE), or a value on stdin
    openphotos keys status
    openphotos keys setup              first run: write the key file, show the kit once, confirm
    openphotos keys confirm            type two groups of the kit (setup or 6-monthly check)
    openphotos keys rotate             new master key and kit; rewraps keys, no object rewrite
    openphotos keys rotate --abandon   drop a prepared rotation
    openphotos keys cleanup            delete <keyfile>.prev after a rotation
    openphotos keys rotate-library ID  new library key version
    openphotos keys restore-file       write the key file from a typed kit
    openphotos keys publish            write keys/ envelopes and meta/instance.json to the bucket
    openphotos backup create [--kind daily|weekly] [--no-prune]
    openphotos backup list [--bucket]
    openphotos backup prune
    openphotos backup restore [--backup ID] [--database-url-file PATH] [--key-file PATH]
    openphotos recover --out DIR [--key-file PATH] [--jobs N]
    openphotos storage sweep-orphans [--dry-run | --no-dry-run] [--grace-hours N]
    openphotos maps add <url|file> [--name LABEL] [--attribution TEXT] [--no-activate]
    openphotos maps list
    openphotos maps remove NAME
    openphotos maps use NAME|world
    openphotos worker                  run the job worker (same as the ``worker`` script)

Settings come from the usual ``OPENPHOTOS_*`` environment (``OPENPHOTOS_DATABASE_URL``, the
storage settings, ``OPENPHOTOS_MASTER_KEY_FILE``). The kit is printed only by ``init``, ``setup``
and ``rotate``, and read back only through a prompt that does not echo.

``keys init`` and ``keys check`` need no database, bucket or network, so they run anywhere the
image runs (``docker run --rm --network none openphotos-server:local openphotos keys init``).
``init`` creates a key for external key mode (design cloudflare-native.md section 4): it prints
the recovery kit once, which is also the value of ``OPENPHOTOS_MASTER_KEY``; store it offline and
save it as the platform's secret. ``check`` validates a value (the kit's checksum catches a
truncated, garbled or mistyped value) and prints only its public key id, never the key.

``backup create``, ``list --bucket``, ``prune`` and ``keys publish`` use the bucket connection the
owner saved in the setup wizard, else the ``OPENPHOTOS_STORAGE_*`` settings (as the API and the
worker do). ``storage sweep-orphans`` reports bucket objects under ``o/`` and ``d/`` that no row
refers to and, with ``--no-dry-run``, deletes the derivatives among them, never an original; it is
a dry run unless told otherwise, and never touches an object younger than 24 hours. ``maps``
manages optional PMTiles map extracts in the bucket under ``maps/`` (server/README.md "Maps"); like
``backup create`` it uses the bucket the owner saved in the setup wizard, else the
``OPENPHOTOS_STORAGE_*`` settings. ``backup restore`` starts from an empty database, which has no
saved connection, so it always takes the bucket from the ``OPENPHOTOS_STORAGE_*`` settings. With
those set, ``list --bucket`` needs no database at all, so both work on any computer. The database
URL contains a password: it comes from ``OPENPHOTOS_DATABASE_URL`` or a file, never from the
command line.

``recover`` writes every original file to a folder, decrypted and checked, with only the bucket
(``OPENPHOTOS_STORAGE_*``) and the recovery kit: no database (``openphotos.recovery``). It asks for
the kit unless ``OPENPHOTOS_MASTER_KEY(_FILE)`` or ``--key-file`` has it. It exits with 0 when
nothing is missing, 1 when something could not be recovered (``RECOVERY-REPORT.txt`` says what) and
2 when it had to stop; the same command then goes on where it stopped.
"""

import argparse
import asyncio
import getpass
import os
import sys
import textwrap
import uuid
import warnings
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import TextIO

from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.backups import service as backups
from openphotos.backups.pg import PgToolError, PgTools, newest_pg_restore
from openphotos.backups.repair import repair_keys
from openphotos.config import Settings, get_settings
from openphotos.crypto.errors import FormatError, MasterKeyError
from openphotos.crypto.master import (
    ENV_KEY,
    ENV_KEY_FILE,
    ENV_KEY_NEXT,
    MasterKey,
    key_source,
    load_master_key,
    parse_key_value,
)
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.keys import keyfile, lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import MASTER_KEY_MISMATCH, READY, SETUP_REQUIRED, Keyring
from openphotos.keys.kit import kit_groups
from openphotos.keys.repo import KeyRepository
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import orphans
from openphotos.maps import registry as maps_registry
from openphotos.maps.bundled import Bundled, load_bundled
from openphotos.recovery.bucket import NoKeys
from openphotos.recovery.output import OutputError
from openphotos.recovery.service import (
    DEFAULT_JOBS,
    REPORT,
    Recovery,
    Stop,
    summary_lines,
)
from openphotos.storage.connection import Credentials, build_store
from openphotos.storage.errors import StorageError
from openphotos.storage.factory import StorageNotConfigured, create_store
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.runtime import StoreProvider, is_environment_managed
from openphotos.storage.saved import load_row, row_settings

EXIT_OK = 0
EXIT_INCOMPLETE = 1  # recover: it is through, and something is missing
EXIT_ERROR = 2
_MAX_STDIN_BYTES = 64 * 1024

Prompt = Callable[[str], str]


@asynccontextmanager
async def _repo(database_url: str) -> AsyncIterator[KeyRepository]:
    engine = create_engine(database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            yield SqlKeyRepository(session)
    finally:
        await engine.dispose()


@asynccontextmanager
async def _environment_store(settings: Settings) -> AsyncIterator[ObjectStore]:
    """The bucket of the ``OPENPHOTOS_STORAGE_*`` settings: no database involved."""
    store = create_store(settings)
    try:
        yield store
    finally:
        if (closer := getattr(store, "aclose", None)) is not None:
            await closer()


def _read_database_url(path: Path) -> str:
    try:
        return path.read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise backups.BackupError(
            "database_url_unreadable", f"{path} could not be read ({type(exc).__name__})."
        ) from None


@asynccontextmanager
async def _keys_and_bucket(
    settings: Settings,
) -> AsyncIterator[tuple[KeyRepository, Keyring, ObjectStore]]:
    """The key repository, a checked keyring and the bucket the API and the worker use.

    The bucket is the connection saved through the setup wizard (credentials unsealed with the
    master key), else the ``OPENPHOTOS_STORAGE_*`` settings: the same rule as
    ``StoreProvider``, so ``backup create`` run from cron finds the bucket the owner connected.
    """
    engine = create_engine(settings.database_url)
    sessionmaker = create_sessionmaker(engine)
    keyring = Keyring(name="cli")
    storage = StoreProvider(
        settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
    )
    try:
        async with sessionmaker() as session:
            repo = SqlKeyRepository(session)
            await keyring.check(repo)
            yield repo, keyring, await storage.get()
    finally:
        await storage.aclose()
        await engine.dispose()


@asynccontextmanager
async def _db_and_bucket(settings: Settings) -> AsyncIterator[tuple[AsyncSession, ObjectStore]]:
    """A database session and the bucket the API and the worker use (see ``_keys_and_bucket``)."""
    engine = create_engine(settings.database_url)
    sessionmaker = create_sessionmaker(engine)
    keyring = Keyring(name="cli")
    storage = StoreProvider(
        settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
    )
    try:
        async with sessionmaker() as session:
            await keyring.check(SqlKeyRepository(session))
            await session.rollback()
            yield session, await storage.get()
    finally:
        await storage.aclose()
        await engine.dispose()


@asynccontextmanager
async def _keys_and_any_bucket(
    settings: Settings,
) -> AsyncIterator[tuple[KeyRepository, Keyring, ObjectStore | None]]:
    """Like ``_keys_and_bucket``, but goes on without a bucket if none is connected. One that is
    connected and cannot be opened is an error."""
    engine = create_engine(settings.database_url)
    sessionmaker = create_sessionmaker(engine)
    keyring = Keyring(name="cli")
    storage = StoreProvider(
        settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
    )
    try:
        async with sessionmaker() as session:
            repo = SqlKeyRepository(session)
            await keyring.check(repo)
            try:
                store = await storage.get()
            except StorageNotConfigured:
                store = None
            yield repo, keyring, store
    finally:
        await storage.aclose()
        await engine.dispose()


def _optional_store(settings: Settings) -> ObjectStore | None:
    try:
        return create_store(settings)
    except StorageError as exc:
        print(f"note: no bucket configured ({exc}); envelopes are published later", file=sys.stderr)
        return None


def _print_kit(issued: lifecycle.KitIssued) -> None:
    if issued.shown_kit is None:
        print()
        print(
            f"External master key {issued.master_key_id} ({ENV_KEY}) registered for instance "
            f"{issued.instance_id}."
        )
        print("Have the recovery kit printed by `openphotos keys init` at hand.")
        print()
        return
    print()
    print("OpenPhotos recovery kit")
    print(f"  instance  {issued.instance_id}")
    print(f"  key id    {issued.master_key_id}")
    print(f"  key file  {issued.key_file}")
    print()
    print(f"  {issued.kit}")
    print()
    print(keyfile.KIT_WARNING)
    print("Write it down or store it in a password manager now. It is not shown again.")
    print()


def _ask_groups(challenge_groups: tuple[int, int], prompt: Prompt) -> list[str]:
    return [prompt(f"Type group {n} of the kit: ") for n in challenge_groups]


def keys_init(out: TextIO | None = None) -> int:
    """A new master key for external key mode, printed once. No database, bucket or network.

    The output is meant for a person: comment lines with the recovery kit in numbered groups and
    the warning, then one ``OPENPHOTOS_MASTER_KEY=<kit>`` line, the only line that is not a
    comment, so the output also works as an env file. The value is the kit itself.
    """
    master, kit = MasterKey.generate()
    groups = kit_groups(kit)
    lines = [
        f"# OpenPhotos master key (new). Key id: {master.key_id_hex}",
        "#",
        "# Recovery kit. It IS the key: store it offline now (printed, or in a password manager),",
        "# never in the bucket or next to a database backup. It is shown only this once.",
        "#",
        f"#   {kit}",
        "#",
        *(
            "#   " + "  ".join(f"{n:>2} {groups[n - 1]}" for n in range(first, first + 6))
            for first in (1, 7)
        ),
        "#",
        *(f"# {line}" for line in textwrap.wrap(keyfile.KIT_WARNING, 92)),
        "#",
        f"# Save the value below as the secret {ENV_KEY} of the api and worker containers, for",
        f"# example: wrangler secret put {ENV_KEY}   (paste everything after the '=').",
        "# The setup wizard then asks for two groups of this kit. Check a value later with",
        f"# `openphotos keys check` (reads {ENV_KEY}) or `openphotos keys check --stdin`.",
        f"{ENV_KEY}={kit}",
    ]
    print("\n".join(lines), file=out, flush=True)  # ``out`` None: standard output
    if os.environ.get(ENV_KEY):
        print(
            f"note: {ENV_KEY} is already set in this environment; the new key replaces nothing "
            f"until you change the secret.",
            file=sys.stderr,
        )
    return EXIT_OK


def _value_from_stdin(stream: TextIO) -> str:
    text = stream.read(_MAX_STDIN_BYTES + 1)
    if len(text) > _MAX_STDIN_BYTES:
        raise MasterKeyError("master_key_damaged", "The value on stdin is too long.")
    # The whole `keys init` output, or a bare kit: the OPENPHOTOS_MASTER_KEY= line if there is
    # one, else the text as it is (one kit line, with optional comment lines).
    prefix = f"{ENV_KEY}="
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped[len(prefix) :]
    return text


def keys_check(*, stdin: bool, stream: TextIO | None = None) -> int:
    """Validate a master key value without printing it: from stdin, else from the environment
    (``OPENPHOTOS_MASTER_KEY`` or ``OPENPHOTOS_MASTER_KEY_FILE``, as the server reads it)."""
    if stdin:
        try:
            master = parse_key_value(_value_from_stdin(stream or sys.stdin))
        except FormatError as exc:
            raise MasterKeyError(
                "master_key_damaged", f"The value is not a valid master key ({exc})."
            ) from None
        print(f"ok: a valid OpenPhotos master key, key id {master.key_id_hex} (from stdin)")
        return EXIT_OK
    master = load_master_key(os.environ)
    if key_source(os.environ) == "environment":
        where = ENV_KEY
    else:
        where = f"{ENV_KEY_FILE} ({os.environ.get(ENV_KEY_FILE)})"
    print(f"ok: a valid OpenPhotos master key, key id {master.key_id_hex} (from {where})")
    return EXIT_OK


async def keys_status(settings: Settings) -> int:
    async with _repo(settings.database_url) as repo:
        keyring = Keyring(name="cli")
        await keyring.check(repo)
        report = await lifecycle.report(
            keyring,
            repo,
            reminder_days=settings.kit_reminder_days,
            backup_warn_hours=settings.backup_warn_hours,
        )
    print(f"status:           {report.status}")
    print(f"message:          {report.message}")
    print(f"key id:           {report.master_key_id or '-'}")
    print(f"instance:         {report.instance_id or '-'}")
    if report.key_source == "environment":
        print(f"key file:         - (external key: {ENV_KEY})")
    else:
        print(f"key file:         {report.key_file or '-'}")
    print(f"kit confirmed:    {report.kit_confirmed_at or 'no'}")
    print(f"kit check due:    {'yes' if report.kit_reminder_due else 'no'}")
    print(f"rotation:         {report.rotation or '-'}")
    if report.external is not None:
        for name, process in (
            ("this command", report.external.api),
            ("the worker", report.external.worker),
        ):
            if process is not None:
                nxt = process.next_key_id or process.next_problem or "-"
                print(f"keys of {name}: {process.key_id or 'unreadable'}, next: {nxt}")
    print(f"old key file:     {'present' if report.previous_key_file_present else 'no'}")
    if not report.disk_encryption_ack_required:
        print("disk encryption:  not applicable (no key file)")
    else:
        ack = "acknowledged" if report.disk_encryption_ack else "not confirmed"
        print(f"disk encryption:  {ack}")
    copies = report.bucket_keys
    if copies is None:
        print("keys in bucket:   -")
    else:
        why = f" ({copies.problem})" if copies.problem else ""
        print(f"keys in bucket:   {copies.state}, {copies.missing} missing{why}")
        print(f"keys checked:     {copies.checked_at or 'never'}")
    print(f"last backup:      {report.backup_last_success_at or 'never'}")
    print(f"backup overdue:   {'yes' if report.backup_overdue else 'no'}")
    if report.backup is not None and report.backup.problem:
        failure = report.backup
        print(f"backup failed:    {failure.failed_at} ({failure.problem}): {failure.detail}")
    return (
        EXIT_ERROR if report.status not in (READY, "kit_unconfirmed", SETUP_REQUIRED) else EXIT_OK
    )


async def _confirm(
    keyring: Keyring, repo: KeyRepository, store: ObjectStore | None, prompt: Prompt
) -> int:
    challenge = await lifecycle.current_challenge(keyring, repo, actor_id=None)
    try:
        answers = _ask_groups(challenge.groups, prompt)
    except EOFError:
        print("Not confirmed. Run `openphotos keys confirm` when you have the kit at hand.")
        return EXIT_ERROR
    await lifecycle.confirm_kit(keyring, repo, answers, actor_id=None, store=store)
    print("Recovery kit confirmed.")
    return EXIT_OK


async def keys_setup(settings: Settings, prompt: Prompt) -> int:
    store = _optional_store(settings)
    async with _repo(settings.database_url) as repo:
        keyring = Keyring(name="cli")
        status = await keyring.check(repo)
        if status.code != SETUP_REQUIRED:
            print(f"Key setup is not possible ({status.code}): {status.message}", file=sys.stderr)
            return EXIT_ERROR
        issued = await lifecycle.setup_keys(keyring, repo, actor_id=None)
        _print_kit(issued)
        return await _confirm(keyring, repo, store, prompt)


async def keys_confirm(settings: Settings, prompt: Prompt) -> int:
    store = _optional_store(settings)
    async with _repo(settings.database_url) as repo:
        keyring = Keyring(name="cli")
        await keyring.check(repo)
        return await _confirm(keyring, repo, store, prompt)


async def keys_rotate(settings: Settings, prompt: Prompt, *, abandon: bool) -> int:
    async with _keys_and_any_bucket(settings) as (repo, keyring, store):
        if abandon:
            await lifecycle.abandon_master_rotation(keyring, repo, actor_id=None)
            print("Rotation abandoned; the kit it showed is void.")
            return EXIT_OK
        issued = await lifecycle.prepare_master_rotation(keyring, repo, actor_id=None)
        _print_kit(issued)
        try:
            answers = _ask_groups(issued.challenge.groups, prompt)
        except EOFError:
            print("Not confirmed; nothing changed. Run `openphotos keys rotate --abandon`.")
            return EXIT_ERROR
        mkid = await lifecycle.commit_master_rotation(
            keyring, repo, answers, actor_id=None, store=store
        )
        print(f"Master key rotated; the instance now uses key {mkid}. No photo was rewritten.")
        if issued.external:
            print(f"1. Set {ENV_KEY} to the new recovery kit.")
            print(f"2. Delete {ENV_KEY_NEXT}.")
            print("3. When both processes have restarted, run `openphotos keys finish`.")
            print("Keep the old recovery kit until then: both kits work.")
            return EXIT_OK
        print("Restart the other OpenPhotos processes so they load the new key file.")
        print("Once the new kit is stored safely, run `openphotos keys cleanup`.")
        return EXIT_OK


async def keys_finish(settings: Settings) -> int:
    async with _keys_and_any_bucket(settings) as (repo, keyring, store):
        await lifecycle.finish_master_rotation(keyring, repo, actor_id=None, store=store)
    print("Rotation finished. Only the new recovery kit opens the bucket now.")
    return EXIT_OK


async def keys_repair(settings: Settings, prompt: Prompt, secret_prompt: Prompt) -> int:
    """After an older copy of the database was restored (``openphotos.backups.repair``)."""
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            repo = SqlKeyRepository(session)
            keyring = Keyring(name="cli")
            status = await keyring.check(repo)
            if status.code != MASTER_KEY_MISMATCH:
                print(f"No repair needed ({status.code}).")
                return EXIT_OK
            master = load_master_key()
            row = None if is_environment_managed(settings) else await load_row(session)
            entered: Credentials | None = None
            if row is None:
                store = create_store(settings)
            else:
                if row.credentials_enc is not None:
                    if row.provider != "s3":
                        print("error: use the web page to repair with this bucket", file=sys.stderr)
                        return EXIT_ERROR
                    print(f"Bucket {row.bucket}: enter its access key again.")
                    entered = Credentials(
                        access_key_id=SecretStr(prompt("Access key id: ").strip()),
                        secret_access_key=SecretStr(
                            secret_prompt("Secret access key (input hidden): ").strip()
                        ),
                    )
                store = build_store(row_settings(row), entered)
            row_id = row.id if row is not None else None
            await session.rollback()
            try:
                await repair_keys(
                    repo,
                    store,
                    master,
                    actor_id=None,
                    credentials=(row_id, entered) if row_id and entered else None,
                )
            finally:
                if (closer := getattr(store, "aclose", None)) is not None:
                    await closer()
            status = await keyring.check(repo)
    finally:
        await engine.dispose()
    print(f"Repaired ({status.code}). Restart OpenPhotos, then confirm your recovery kit.")
    return EXIT_OK if status.usable else EXIT_ERROR


async def keys_cleanup(settings: Settings) -> int:
    async with _repo(settings.database_url) as repo:
        keyring = Keyring(name="cli")
        await keyring.check(repo)
        removed = await lifecycle.cleanup_previous_key(keyring, repo, actor_id=None)
    print("Previous key file deleted." if removed else "No previous key file.")
    return EXIT_OK


async def keys_rotate_library(settings: Settings, library_id: uuid.UUID) -> int:
    store = _optional_store(settings)
    async with _repo(settings.database_url) as repo:
        keyring = Keyring(name="cli")
        await keyring.check(repo)
        version = await lifecycle.rotate_library_key(
            keyring, repo, library_id, actor_id=None, store=store
        )
    print(f"Library {library_id} now writes with key version {version}.")
    return EXIT_OK


async def keys_restore_file(settings: Settings, secret_prompt: Prompt) -> int:
    kit = secret_prompt("Recovery kit (input hidden): ")
    async with _repo(settings.database_url) as repo:
        mkid = await lifecycle.restore_key_file(Keyring(name="cli"), repo, kit)
    print(f"Key file written for key {mkid}. Restart OpenPhotos.")
    return EXIT_OK


async def keys_publish(settings: Settings) -> int:
    async with _keys_and_bucket(settings) as (repo, keyring, store):
        report = await lifecycle.publish_keys(keyring, repo, store)
        report.require()
    print(f"Key envelopes published: {len(report.confirmed)} key(s) confirmed in the bucket.")
    return EXIT_OK


async def backup_create(settings: Settings, *, kind: str | None, prune: bool) -> int:
    async with _keys_and_bucket(settings) as (repo, keyring, store):
        row = await backups.run_backup(keyring, repo, store, settings, kind=kind)
        print(f"backup {row.id} ({row.kind}, {row.bytes} bytes) stored at {row.key}")
        if prune:
            deleted = await backups.prune_backups(
                repo,
                store,
                keep_daily=settings.backup_keep_daily,
                keep_weekly=settings.backup_keep_weekly,
            )
            for backup_id in deleted:
                print(f"pruned {backup_id}")
    return EXIT_OK


async def backup_list(settings: Settings, *, bucket: bool) -> int:
    if bucket:
        if is_environment_managed(settings):
            async with _environment_store(settings) as store:
                found = await backups.list_bucket_backups(store)
        else:
            async with _keys_and_bucket(settings) as (_, _, store):
                found = await backups.list_bucket_backups(store)
        for item in found:
            print(f"{item.id}  {item.bytes:>14}  {item.last_modified.isoformat()}")
        return EXIT_OK
    async with _repo(settings.database_url) as repo:
        rows = await repo.list_backups()
    for row in rows:
        print(f"{row.id}  {row.kind:<6}  {row.bytes:>14}  {row.created_at.isoformat()}")
    return EXIT_OK


async def backup_prune(settings: Settings) -> int:
    async with _keys_and_bucket(settings) as (repo, _, store):
        deleted = await backups.prune_backups(
            repo,
            store,
            keep_daily=settings.backup_keep_daily,
            keep_weekly=settings.backup_keep_weekly,
        )
    for backup_id in deleted:
        print(f"pruned {backup_id}")
    return EXIT_OK


async def backup_restore(
    settings: Settings,
    *,
    backup_id: uuid.UUID | None,
    database_url_file: Path | None,
    key_file: Path | None,
) -> int:
    environ = dict(os.environ)
    database_url = settings.database_url
    if database_url_file is not None:
        database_url = _read_database_url(database_url_file)
    if key_file is not None:
        environ.pop(ENV_KEY, None)
        environ[ENV_KEY_FILE] = str(key_file)
        master = keyfile.read_master_key(key_file)
    else:
        master = load_master_key(environ)
    tools = await PgTools.for_database(settings, database_url)
    async with _environment_store(settings) as store:
        result = await backups.restore_backup(
            store,
            master,
            backups.SqlRestoreTarget(database_url),
            tools=tools,
            keyring_environ=environ,
            backup_id=backup_id,
        )
    print(
        f"restored backup {result.backup_id} of instance {result.instance_id} "
        f"({result.plaintext_bytes} bytes)"
        + ("; key rows reconciled with the bucket" if result.reconciled else "")
    )
    print(f"key status: {result.status.code}: {result.status.message}")
    print("Run `alembic upgrade head` if this server is newer than the backup, then start it.")
    return EXIT_ERROR if result.status.refused else EXIT_OK


def _ask_kit(secret_prompt: Prompt) -> MasterKey:
    for _ in range(3):
        try:
            with warnings.catch_warnings():
                # Without a terminal, getpass would warn and then read the kit in plain view.
                warnings.simplefilter("error", getpass.GetPassWarning)
                typed = secret_prompt("Recovery kit (it stays hidden as you type): ")
        except (getpass.GetPassWarning, EOFError):
            raise MasterKeyError(
                "master_key_missing",
                "The recovery kit cannot be typed here. Run it in a terminal, with -it after "
                "docker run, or use --key-file.",
            ) from None
        try:
            return parse_key_value(typed)
        except FormatError:
            print("That is not a whole recovery kit. It starts with OPK1-. Try again.")
    raise MasterKeyError("master_key_missing", "No valid recovery kit was given.")


async def recover(
    settings: Settings, *, out: Path, key_file: Path | None, jobs: int, secret_prompt: Prompt
) -> int:
    if not is_environment_managed(settings):
        raise Stop(
            "bucket_missing",
            "No bucket is set. Put OPENPHOTOS_STORAGE_PROVIDER, the bucket and its credentials in "
            "the environment (docs/deploy-cloudflare.md, section 23).",
        )
    if key_file is not None:
        master = keyfile.read_master_key(key_file)
    elif os.environ.get(ENV_KEY) or os.environ.get(ENV_KEY_FILE):
        master = load_master_key()
    else:
        master = _ask_kit(secret_prompt)
    async with _environment_store(settings) as store:
        recovery = Recovery(
            store,
            master,
            out,
            pg_restore=lambda: newest_pg_restore(settings),
            jobs=jobs,
            say=lambda line: print(line, flush=True),
        )
        summary = await recovery.run()
    print()
    for line in summary_lines(summary):
        print(line)
    print(f"The details are in {REPORT} in that folder.")
    return EXIT_OK if summary.complete else EXIT_INCOMPLETE


SHOWN_ORPHANS = 50


async def storage_sweep_orphans(
    settings: Settings, *, dry_run: bool, grace_hours: int | None
) -> int:
    grace = timedelta(hours=grace_hours if grace_hours is not None else settings.orphan_grace_hours)
    async with _db_and_bucket(settings) as (session, store):
        report = await orphans.sweep_orphans(session, store, grace=grace, dry_run=dry_run)
    verb = "would delete" if dry_run else "deleted"
    for item in report.sample[:SHOWN_ORPHANS]:
        print(f"{verb} {item.key}  {item.size} bytes  modified {item.last_modified.isoformat()}")
    if report.orphans > SHOWN_ORPHANS:
        print(f"... and {report.orphans - SHOWN_ORPHANS} more")
    print(
        f"scanned {report.scanned} objects: {report.referenced} in use, {report.young} newer than "
        f"{report.grace}, {report.orphans} orphaned ({report.orphan_bytes} bytes)"
    )
    if report.held:
        print(
            f"kept {report.held} originals without a row ({report.held_bytes} bytes): they may be "
            "photos this database does not know, and are never deleted here"
        )
    if report.missed:
        print(
            "The bucket has database backups that this database has not recorded. It looks like an "
            f"older copy. The newest backup from before is {report.missed_backups[-1]} "
            "(docs/deploy-cloudflare.md, section 22)."
        )
    if report.kept:
        print(f"kept {report.kept} derivatives from a time this database may have missed")
    if dry_run:
        print("Dry run: nothing was deleted. Run with --no-dry-run to delete the orphans.")
    else:
        print(f"Deleted {report.deleted} object(s).")
    return EXIT_OK


def _format_bytes(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB" if value < 1024 else f"{value / 1024:.1f} TiB"


def _progress() -> Callable[[int, int | None], None]:
    """Progress on stderr: a rewritten line on a terminal, a line per 256 MiB otherwise."""
    state = {"next": 0}
    tty = sys.stderr.isatty()

    def report(done: int, total: int | None) -> None:
        if tty:
            of = f" of {_format_bytes(total)}" if total else ""
            print(f"\r  {_format_bytes(done)}{of}", end="", file=sys.stderr, flush=True)
        elif done >= state["next"]:
            state["next"] = done + 256 * 1024 * 1024
            print(f"  {_format_bytes(done)} uploaded", file=sys.stderr, flush=True)

    return report


async def maps_add(
    store: ObjectStore,
    source: str,
    *,
    name: str | None,
    attribution: str | None,
    activate: bool,
) -> int:
    if source.startswith(("http://", "https://")):
        src = maps_registry.url_source(source)
    else:
        src = maps_registry.file_source(Path(source))
    print(f"Checking and uploading {src.origin} to the bucket under maps/ ...", file=sys.stderr)
    record = await maps_registry.add_archive(
        store,
        src,
        label=name,
        attribution=attribution,
        activate=activate,
        progress=_progress(),
    )
    if sys.stderr.isatty():
        print(file=sys.stderr)
    print(
        f"Added {record.name}: {_format_bytes(record.size)}, "
        f'zoom {record.min_zoom}-{record.max_zoom}, attribution "{record.attribution}".'
    )
    if activate:
        print("It is now the active map.")
    else:
        print(f"Not active. Switch with: openphotos maps use {record.name}")
    return EXIT_OK


async def maps_list(store: ObjectStore | None, bundled: Bundled | None) -> int:
    manifest = await maps_registry.load_manifest(store) if store is not None else None
    active = manifest.active if manifest else None
    if bundled is not None:
        mark = "*" if active is None else " "
        print(
            f"{mark} {bundled.name}  bundled  {_format_bytes(bundled.size)}  "
            f"zoom {bundled.min_zoom}-{bundled.max_zoom}  world"
        )
    if manifest is None:
        print("(no bucket configured: only the bundled map is available)")
        return EXIT_OK
    records = sorted(manifest.archives.values(), key=lambda r: (r.added_at, r.name))
    for r in records:
        mark = "*" if r.name == active else " "
        print(
            f"{mark} {r.name}  bucket   {_format_bytes(r.size)}  zoom {r.min_zoom}-{r.max_zoom}  "
            f"added {r.added_at.date()}  {r.source}"
        )
    if not records:
        print("(no extra maps in the bucket; add one with: openphotos maps add <url|file>)")
    print("* = the map drawn (an active extract is drawn over the bundled world map)")
    return EXIT_OK


async def maps_remove(store: ObjectStore, name: str) -> int:
    record = await maps_registry.remove_archive(store, name)
    print(f"Removed {record.name} ({_format_bytes(record.size)}) from the bucket.")
    return EXIT_OK


async def maps_use(store: ObjectStore, name: str) -> int:
    await maps_registry.set_active(store, None if name == "world" else name)
    print("Only the bundled world map is drawn." if name == "world" else f"{name} is now active.")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openphotos", description="OpenPhotos administration")
    groups = parser.add_subparsers(dest="group", required=True)

    keys = groups.add_parser("keys", help="master key, recovery kit and rotation")
    k = keys.add_subparsers(dest="command", required=True)
    k.add_parser(
        "init",
        help=f"print a new master key for {ENV_KEY} and its recovery kit, once (no database)",
    )
    check = k.add_parser(
        "check", help="validate the configured master key (or one on stdin) without printing it"
    )
    check.add_argument(
        "--stdin",
        action="store_true",
        help=f"read the value (the kit, or the output of `keys init`) from stdin, not {ENV_KEY}",
    )
    k.add_parser("status", help="show the key state")
    k.add_parser("setup", help="first run: create the master key and show the kit once")
    k.add_parser("confirm", help="type two groups of the recovery kit")
    rotate = k.add_parser("rotate", help="rotate the master key (new kit, no object rewrite)")
    rotate.add_argument("--abandon", action="store_true", help="drop a prepared rotation")
    k.add_parser("finish", help="end a rotation: from then on only the new kit works")
    k.add_parser(
        "repair",
        help="after an older copy of the database was restored: take the keys from the bucket",
    )
    k.add_parser("cleanup", help="delete the previous key file after a rotation")
    lib = k.add_parser("rotate-library", help="create a new library key version")
    lib.add_argument("library_id", type=uuid.UUID)
    k.add_parser("restore-file", help="write the key file from a typed recovery kit")
    k.add_parser("publish", help="write keys/ envelopes and meta/instance.json to the bucket")

    backup = groups.add_parser("backup", help="encrypted database backups")
    b = backup.add_subparsers(dest="command", required=True)
    create = b.add_parser("create", help="dump, encrypt and store a backup")
    create.add_argument("--kind", choices=("daily", "weekly"))
    create.add_argument("--no-prune", action="store_true", help="skip the retention policy")
    listing = b.add_parser("list", help="list backups")
    listing.add_argument("--bucket", action="store_true", help="list the bucket, not the table")
    b.add_parser("prune", help="apply the retention policy")
    restore = b.add_parser(
        "restore",
        help="restore a backup into an empty database",
        allow_abbrev=False,  # --database-url, which older versions had, is not --database-url-file
    )
    restore.add_argument("--backup", type=uuid.UUID, dest="backup_id")
    restore.add_argument(
        "--database-url-file",
        type=Path,
        help="file with the URL of the target database (default: OPENPHOTOS_DATABASE_URL)",
    )
    restore.add_argument("--key-file", type=Path, help="kit file to use instead of the configured")
    rescue = groups.add_parser(
        "recover",
        help="write every original to a folder, with only the bucket and the recovery kit",
        allow_abbrev=False,
    )
    rescue.add_argument("--out", type=Path, required=True, help="an existing, empty folder")
    rescue.add_argument("--key-file", type=Path, help="kit file to use instead of the configured")
    rescue.add_argument(
        "--jobs",
        type=int,
        choices=range(1, 17),
        default=DEFAULT_JOBS,
        metavar="1-16",
        help=f"downloads at the same time (default: {DEFAULT_JOBS})",
    )
    storage = groups.add_parser("storage", help="bucket housekeeping")
    st = storage.add_subparsers(dest="command", required=True)
    sweep = st.add_parser(
        "sweep-orphans", help="find (and with --no-dry-run delete) bucket objects with no row"
    )
    sweep.add_argument(
        "--dry-run",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="only report (the default); --no-dry-run deletes",
    )
    sweep.add_argument(
        "--grace-hours",
        type=int,
        help="skip objects younger than this (default OPENPHOTOS_ORPHAN_GRACE_HOURS; minimum 24)",
    )
    maps = groups.add_parser("maps", help="optional map extracts in the bucket (PMTiles)")
    mp = maps.add_subparsers(dest="command", required=True)
    madd = mp.add_parser("add", help="check a PMTiles file or URL and upload it to maps/")
    madd.add_argument("source", help="a path or an http(s) URL of a .pmtiles vector-tile archive")
    madd.add_argument("--name", help="label, used in the archive's name (default: the file name)")
    madd.add_argument("--attribution", help="credit to show (default: from the file, else OSM)")
    madd.add_argument(
        "--no-activate", action="store_true", help="register it but keep the current map"
    )
    mp.add_parser("list", help="the bundled map and the archives in the bucket")
    mrm = mp.add_parser("remove", help="delete an archive from the bucket")
    mrm.add_argument("name")
    muse = mp.add_parser("use", help="choose the archive drawn over the world map")
    muse.add_argument("name", help="an archive name from `maps list`, or 'world' for none")
    groups.add_parser("worker", help="run the job worker (exit 3 in key-error mode)")
    return parser


async def dispatch(
    args: argparse.Namespace,
    settings: Settings,
    prompt: Prompt = input,
    secret_prompt: Prompt = getpass.getpass,
) -> int:
    if args.group == "recover":
        return await recover(
            settings,
            out=args.out,
            key_file=args.key_file,
            jobs=args.jobs,
            secret_prompt=secret_prompt,
        )
    match (args.group, args.command):
        case ("keys", "status"):
            return await keys_status(settings)
        case ("keys", "setup"):
            return await keys_setup(settings, prompt)
        case ("keys", "confirm"):
            return await keys_confirm(settings, prompt)
        case ("keys", "rotate"):
            return await keys_rotate(settings, prompt, abandon=args.abandon)
        case ("keys", "finish"):
            return await keys_finish(settings)
        case ("keys", "repair"):
            return await keys_repair(settings, prompt, secret_prompt)
        case ("keys", "cleanup"):
            return await keys_cleanup(settings)
        case ("keys", "rotate-library"):
            return await keys_rotate_library(settings, args.library_id)
        case ("keys", "restore-file"):
            return await keys_restore_file(settings, secret_prompt)
        case ("keys", "publish"):
            return await keys_publish(settings)
        case ("storage", "sweep-orphans"):
            return await storage_sweep_orphans(
                settings, dry_run=args.dry_run, grace_hours=args.grace_hours
            )
        case ("maps", "add"):
            async with _db_and_bucket(settings) as (_, store):
                return await maps_add(
                    store,
                    args.source,
                    name=args.name,
                    attribution=args.attribution,
                    activate=not args.no_activate,
                )
        case ("maps", "list"):
            async with _db_and_bucket(settings) as (_, store):
                return await maps_list(store, load_bundled(settings.maps_dir))
        case ("maps", "remove"):
            async with _db_and_bucket(settings) as (_, store):
                return await maps_remove(store, args.name)
        case ("maps", "use"):
            async with _db_and_bucket(settings) as (_, store):
                return await maps_use(store, args.name)
        case ("backup", "create"):
            return await backup_create(settings, kind=args.kind, prune=not args.no_prune)
        case ("backup", "list"):
            return await backup_list(settings, bucket=args.bucket)
        case ("backup", "prune"):
            return await backup_prune(settings)
        case ("backup", "restore"):
            return await backup_restore(
                settings,
                backup_id=args.backup_id,
                database_url_file=args.database_url_file,
                key_file=args.key_file,
            )
    raise AssertionError("unreachable")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.group == "worker":
        from openphotos import worker

        return worker.main()
    if args.group == "keys" and args.command in ("init", "check"):
        # No settings, database, bucket or network: these work in a bare `docker run`.
        try:
            if args.command == "init":
                return keys_init()
            return keys_check(stdin=args.stdin)
        except MasterKeyError as exc:
            print(f"error ({exc.code}): {exc}", file=sys.stderr)
            return EXIT_ERROR
    try:
        return asyncio.run(dispatch(args, get_settings()))
    except KeyboardInterrupt:
        if args.group != "recover":
            raise
        print("\nStopped. Run the same command again: it goes on where it stopped.")
        return 130
    except (NoKeys, OutputError, Stop) as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
    except (KeyLifecycleError, backups.BackupError, MasterKeyError) as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
    except maps_registry.MapsError as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
    except PgToolError as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
    except StorageError as exc:
        print(f"error (storage): {exc}", file=sys.stderr)
    except SQLAlchemyError as exc:
        print(f"error (database): {type(exc).__name__}", file=sys.stderr)
    return EXIT_ERROR


def run() -> None:
    sys.exit(main())
