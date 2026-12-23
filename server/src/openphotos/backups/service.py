"""Encrypted database backups and restore (design 5.5).

Backup: ``pg_dump --format=custom`` writes to a pipe; its output is encrypted chunk by chunk
(OPHE v1, role ``db_backup``, KEK = the system key, owner id = instance id, object id = backup
id, a UUIDv7) and streamed into the bucket at ``backups/<backup id>``. Plaintext never touches
the disk. The final chunk is only written after ``pg_dump`` exited 0, so a failed or truncated
dump never becomes a valid-looking backup object.

Restore needs only the bucket and the kit, never the ``db_backups`` table:

1. read ``meta/instance.json``. The kit normally is the one it names; until a master-key
   rotation is finished the bucket opens with the kit before it as well;
2. read ``keys/sys/v<n>.<MKID>.json`` for the version the backup's header names, unwrap the
   system key, and pick the newest object under ``backups/`` (or the one asked for);
3. stream-decrypt it into ``pg_restore --single-transaction`` on an **empty** database; any
   authentication failure kills ``pg_restore`` before it sees the end of its input, so nothing
   is committed;
4. reconcile keys: if the dump predates a master-key rotation, its wrapped key rows are
   replaced by the bucket envelopes for the current MKID (the bucket is authoritative);
5. run the startup checks against the restored database.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.backups.pg import (
    READ_SIZE,
    Connection,
    PgToolError,
    PgTools,
    child_environment,
    connection_for,
    describe_failure,
    drain,
    stop,
)
from openphotos.backups.restores import backup_time, note_restore
from openphotos.config import Settings
from openphotos.crypto.errors import AuthError, CryptoError, FormatError
from openphotos.crypto.keks import KekKind, unwrap_kek
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import HEADER_LEN, Expect, Header, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.ids import uuid7
from openphotos.keys import envelopes as env
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring, KeyStatus
from openphotos.keys.publish import publish_envelopes
from openphotos.keys.repo import (
    KEY_RETIRED,
    S_BACKUP_FAILURE,
    S_BACKUP_LAST_SUCCESS,
    S_INSTANCE_ID,
    S_KIT_CHALLENGE,
    S_KIT_CONFIRMED_KEY,
    S_MASTER_KEY_ID,
    S_ROTATION,
    BackupRow,
    KeyRepository,
    KeyRow,
    parse_time,
    utcnow,
)
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.errors import NotFound, StorageError
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.backups")

BACKUP_PREFIX = "backups/"
WEEKLY_EVERY = timedelta(days=7) - timedelta(hours=1)  # a little slack for a nightly schedule
BACKUP_EVERY = timedelta(days=1)
#: The worker looks once an hour. Without the slack every backup would be later than the last one.
BACKUP_SLACK = timedelta(hours=1)
#: Sooner than after a day when this many photos and albums changed since the last backup, nothing
#: changed for a while (half an import would be the wrong moment), and the last one is this old.
CHANGES_ENOUGH = 25
CHANGES_SETTLED = timedelta(minutes=30)
CHANGES_EVERY = timedelta(hours=6)
#: Retention keeps one daily backup for each day, but every backup of the newest days.
KEEP_ALL_DAYS = 7
BACKUP_SECONDS = 2 * 3600.0
DETAIL_LIMIT = 500


class BackupError(Exception):
    """A backup or restore was refused or failed. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def backup_key(backup_id: uuid.UUID) -> str:
    return f"{BACKUP_PREFIX}{backup_id}"


# --- create -------------------------------------------------------------------------------


async def choose_kind(repo: KeyRepository, now: datetime) -> str:
    """``weekly`` if no weekly backup was made in the last week, otherwise ``daily``."""
    for row in await repo.list_backups():
        if row.kind == "weekly" and now - row.created_at < WEEKLY_EVERY:
            return "daily"
    return "weekly"


async def _dump_stream(
    proc: asyncio.subprocess.Process, stderr: "asyncio.Task[bytes]"
) -> AsyncIterator[bytes]:
    if proc.stdout is None:
        raise RuntimeError("pg_dump has no stdout pipe")
    while chunk := await proc.stdout.read(READ_SIZE):
        yield chunk
    code = await proc.wait()
    if code != 0:
        # Raising here, before the source ends, stops the encryptor from writing the final
        # chunk, so the store discards the object instead of keeping a truncated dump.
        raise PgToolError(describe_failure("pg_dump", code, await stderr))


async def create_backup(
    keyring: Keyring,
    repo: KeyRepository,
    store: ObjectStore,
    *,
    database_url: str,
    tools: PgTools,
    kind: str | None = None,
    actor_id: uuid.UUID | None = None,
    environ: Mapping[str, str] | None = None,
) -> BackupRow:
    """Dump the database, encrypt it under the system key and store it at ``backups/<id>``."""
    master, instance_id = keyring.require_master()
    # The bucket must hold the system-key envelope before a backup is of any use for restore.
    published = await publish_envelopes(master, instance_id, repo, store)
    await repo.commit()
    system_key = await keyring.system_kek(repo)
    published.require(
        env.envelope_key(KekKind.SYSTEM, instance_id, system_key.version, master.key_id_hex)
    )
    now = utcnow()
    if kind is None:
        kind = await choose_kind(repo, now)
    if kind not in ("daily", "weekly"):
        raise ValueError("kind must be daily or weekly")
    await repo.rollback()

    conn = connection_for(database_url)
    backup_id = uuid7()
    key = backup_key(backup_id)
    proc = await asyncio.create_subprocess_exec(
        *tools.dump_command(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_environment(conn, environ),
    )
    stderr = asyncio.ensure_future(drain(proc.stderr))
    try:
        stored = await EncryptedStore(store).put(
            key,
            _dump_stream(proc, stderr),
            kek=system_key,
            role=Role.DB_BACKUP,
            object_id=backup_id,
        )
    except BaseException:
        await stop(proc)
        stderr.cancel()
        raise
    await stderr
    row = BackupRow(
        backup_id,
        key,
        stored.ciphertext_bytes,
        stored.plaintext_bytes,
        stored.header,
        kind,
        utcnow(),
    )
    try:
        await repo.insert_backup(row)
        await repo.set_setting(S_BACKUP_LAST_SUCCESS, row.created_at.isoformat(), actor_id=actor_id)
        await repo.delete_setting(S_BACKUP_FAILURE)
        await repo.audit(
            "backup.created",
            actor_id=actor_id,
            target=backup_id,
            kind=kind,
            bytes=row.bytes,
            system_key_version=system_key.version,
        )
        await repo.commit()
    except BaseException:
        await repo.rollback()
        log.error("backup %s is in the bucket but could not be recorded", backup_id)
        raise
    log.info(
        "database backup stored",
        extra={"backup_id": str(backup_id), "bytes": row.bytes, "backup_kind": kind},
    )
    return row


async def prune_backups(
    repo: KeyRepository,
    store: ObjectStore,
    *,
    keep_daily: int,
    keep_weekly: int,
    actor_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Apply the retention policy to the backups recorded in ``db_backups``.

    Keeps the newest ``keep_weekly`` weekly backups, one daily backup (the newest) for each of the
    last ``keep_daily`` days besides those, always the newest backup of all, and every backup of
    the last week (or of ``keep_daily`` days, if fewer): there can be several a day, and they must
    not push out the older days, nor take the place of the one from before a mistake. Objects under
    ``backups/`` that the table does not know are left alone. Returns the ids deleted.
    """
    rows = await repo.list_backups()
    await repo.rollback()
    keep: set[uuid.UUID] = set()
    if rows:
        keep.add(rows[0].id)
        recent = rows[0].created_at - timedelta(days=min(KEEP_ALL_DAYS, keep_daily))
        keep.update(r.id for r in rows if r.created_at > recent)
    weekly = [r for r in rows if r.kind == "weekly"][:keep_weekly]
    keep.update(r.id for r in weekly)
    # A day with a weekly backup is covered. Counting it would make the daily ones reach less far.
    covered = {_day(r) for r in weekly}
    days: dict[date, uuid.UUID] = {}
    for row in rows:  # newest first
        if row.kind == "daily" and _day(row) not in covered:
            days.setdefault(_day(row), row.id)
    keep.update(list(days.values())[:keep_daily])
    deleted: list[uuid.UUID] = []
    for row in rows:
        if row.id in keep:
            continue
        await store.delete([row.key])
        await repo.delete_backup(row.id)
        await repo.audit("backup.pruned", actor_id=actor_id, target=row.id, kind=row.kind)
        await repo.commit()
        deleted.append(row.id)
    return deleted


def _day(row: BackupRow) -> date:
    return row.created_at.astimezone(UTC).date()


# --- the scheduled backup -----------------------------------------------------------------


async def backup_due(repo: KeyRepository, store: ObjectStore, now: datetime | None = None) -> bool:
    """Whether the last good backup is about a day old, or is not in this bucket, or is
    ``CHANGES_EVERY`` old and much has changed since (``CHANGES_ENOUGH``, ``CHANGES_SETTLED``)."""
    now = now or utcnow()
    last = parse_time(await repo.get_setting(S_BACKUP_LAST_SUCCESS))
    rows = await repo.list_backups()
    await repo.rollback()
    if last is None or not rows:
        return True
    if not -BACKUP_SLACK < now - last < BACKUP_EVERY - BACKUP_SLACK:
        return True
    if now - last >= CHANGES_EVERY:
        # Since it was begun: what changed while it ran may not be in it.
        count, newest = await repo.changed_since(backup_time(rows[0].id))
        await repo.rollback()
        if count >= CHANGES_ENOUGH and newest is not None and now - newest >= CHANGES_SETTLED:
            return True
    return not await store.exists(rows[0].key)


async def run_backup(
    keyring: Keyring,
    repo: KeyRepository,
    store: ObjectStore,
    settings: Settings,
    *,
    kind: str | None = None,
    actor_id: uuid.UUID | None = None,
    seconds: float = BACKUP_SECONDS,
) -> BackupRow:
    """``create_backup`` with the tools for the server's version. A failure is recorded for the
    status (``openphotos.backups.health``), then raised; the next success clears it."""
    keyring.require_master()  # not set up yet: that is no failure of the backup
    try:
        async with asyncio.timeout(seconds):
            tools = await PgTools.for_database(settings, settings.database_url)
            return await create_backup(
                keyring,
                repo,
                store,
                database_url=settings.database_url,
                tools=tools,
                kind=kind,
                actor_id=actor_id,
            )
    except Exception as exc:
        code, detail = _describe(exc, seconds)
        try:
            await repo.rollback()
            await repo.set_setting(
                S_BACKUP_FAILURE, {"code": code, "detail": detail, "at": utcnow().isoformat()}
            )
            await repo.commit()
        except Exception:  # the original error matters more
            log.warning("could not record the failed backup", exc_info=True)
        log.error("database backup failed: %s", code, extra={"detail": detail})
        raise


def _describe(exc: Exception, seconds: float) -> tuple[str, str]:
    if isinstance(exc, PgToolError | BackupError | KeyLifecycleError):
        return exc.code, str(exc).replace("\x00", "")[:DETAIL_LIMIT]
    if isinstance(exc, TimeoutError):
        return "backup_timed_out", f"not finished after {seconds:g} seconds"
    if isinstance(exc, StorageError):
        return "storage_unavailable", type(exc).__name__
    return "backup_failed", type(exc).__name__


# --- list (bucket) ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BucketBackup:
    id: uuid.UUID
    key: str
    bytes: int
    last_modified: datetime


async def list_bucket_backups(store: ObjectStore) -> list[BucketBackup]:
    """Every ``backups/<uuid>`` object, newest first (UUIDv7 ids sort by creation time)."""
    found: list[BucketBackup] = []
    async for info in store.list(BACKUP_PREFIX):
        name = info.key[len(BACKUP_PREFIX) :]
        try:
            backup_id = uuid.UUID(name)
        except ValueError:
            continue
        if str(backup_id) != name:
            continue
        found.append(BucketBackup(backup_id, info.key, info.size, info.last_modified))
    found.sort(key=lambda b: b.id.hex, reverse=True)
    return found


# --- restore ------------------------------------------------------------------------------


class RestoreTarget(Protocol):
    """The (empty) database a backup is restored into."""

    connection: Connection

    async def is_empty(self) -> bool: ...

    def repo(self) -> AbstractAsyncContextManager[KeyRepository]: ...


# A hosted database is never quite empty: the provider's own schemas and the views of its extensions
# do not count. Anything where the restore writes, or that this role owns, does.
_EMPTY_SQL = text(
    "SELECT count(*) FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg_toast%' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
    "AND (n.nspname = current_schema() OR pg_has_role(c.relowner, 'USAGE')) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d WHERE d.deptype = 'e' "
    "AND d.classid = 'pg_catalog.pg_class'::regclass AND d.objid = c.oid)"
)


class SqlRestoreTarget:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.connection = connection_for(database_url)

    async def is_empty(self) -> bool:
        engine = create_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                return (await conn.scalar(_EMPTY_SQL)) == 0
        finally:
            await engine.dispose()

    @asynccontextmanager
    async def repo(self) -> AsyncIterator[KeyRepository]:
        engine = create_engine(self.database_url)
        try:
            session: AsyncSession
            async with create_sessionmaker(engine)() as session:
                yield SqlKeyRepository(session)
        finally:
            await engine.dispose()


@dataclass(frozen=True, slots=True)
class RestoreResult:
    backup_id: uuid.UUID
    instance_id: uuid.UUID
    plaintext_bytes: int
    reconciled: bool
    status: KeyStatus


async def _read_header(store: ObjectStore, key: str) -> Header:
    try:
        source = await store.get(key, byte_range=ByteRange(0, HEADER_LEN - 1))
    except NotFound:
        raise BackupError("backup_not_found", f"{key} is not in the bucket.") from None
    data = b"".join([piece async for piece in source])
    try:
        return Header.parse(data)
    except FormatError as exc:
        raise BackupError("backup_damaged", f"{key} has no valid header ({exc}).") from None


async def restore_backup(
    store: ObjectStore,
    master: MasterKey,
    target: RestoreTarget,
    *,
    tools: PgTools,
    keyring_environ: Mapping[str, str],
    backup_id: uuid.UUID | None = None,
    environ: Mapping[str, str] | None = None,
) -> RestoreResult:
    """Rebuild an empty database from the bucket and the master key (design 5.5)."""
    marker = await env.read_marker(store)
    if marker is None:
        raise BackupError(
            "bucket_marker_missing",
            f"{env.META_KEY} is not in the bucket; is this the right bucket and prefix?",
        )
    instance_id = marker.instance_id

    if backup_id is None:
        backups = await list_bucket_backups(store)
        if not backups:
            raise BackupError("backup_not_found", "The bucket holds no backups.")
        backup_id = backups[0].id
    key = backup_key(backup_id)
    header = await _read_header(store, key)
    if (
        header.role is not Role.DB_BACKUP
        or header.kek_kind is not KekKind.SYSTEM
        or header.owner_id != instance_id
        or header.object_id != backup_id
    ):
        raise BackupError("backup_damaged", f"{key} is not a backup of instance {instance_id}.")
    envelope = await env.read_envelope(
        store, KekKind.SYSTEM, instance_id, header.kek_version, master.key_id_hex
    )
    if envelope is None and marker.master_key_id != master.key_id_hex:
        raise BackupError(
            "master_key_mismatch",
            f"This kit is for key {master.key_id_hex}, but the bucket's instance uses key "
            f"{marker.master_key_id}. Use the newest recovery kit.",
        )
    if envelope is None:
        raise BackupError(
            "envelope_missing",
            f"The bucket has no system key v{header.kek_version} for key {master.key_id_hex}.",
        )
    try:
        system_key = unwrap_kek(
            master,
            envelope.wrapped,
            instance_id=instance_id,
            kind=KekKind.SYSTEM,
            owner_id=instance_id,
            version=header.kek_version,
        )
    except (AuthError, FormatError):
        raise BackupError(
            "keystore_auth_failed", "The system key in the bucket fails authentication."
        ) from None

    if not await target.is_empty():
        raise BackupError(
            "restore_target_not_empty",
            f"The database {target.connection.dbname!r} is not empty. Restore only into a new, "
            f"empty database.",
        )

    expect = Expect(Role.DB_BACKUP, instance_id, backup_id, header.kek_version, KekKind.SYSTEM)
    plaintext = await EncryptedStore(store).get(
        key, kek=system_key, expect=expect, header=None, plaintext_bytes=None
    )
    proc = await asyncio.create_subprocess_exec(
        *tools.restore_command(target.connection.dbname),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_environment(target.connection, environ),
    )
    out = asyncio.ensure_future(drain(proc.stdout))
    err = asyncio.ensure_future(drain(proc.stderr))
    total = 0
    if proc.stdin is None:
        await stop(proc)
        raise RuntimeError("pg_restore has no stdin pipe")
    try:
        async for piece in plaintext:
            total += len(piece)
            proc.stdin.write(piece)
            await proc.stdin.drain()
    except CryptoError as exc:
        # Kill before EOF: pg_restore never commits its single transaction.
        await stop(proc)
        raise BackupError(
            "backup_auth_failed", f"Backup {backup_id} failed to decrypt ({exc}); nothing restored."
        ) from None
    except (BrokenPipeError, ConnectionResetError):
        pass  # pg_restore exited early; its exit code says why
    except BaseException:
        await stop(proc)
        raise
    finally:
        aclose = getattr(plaintext, "aclose", None)
        if aclose is not None:
            await aclose()
    try:
        proc.stdin.close()
        await proc.stdin.wait_closed()
    except (BrokenPipeError, ConnectionResetError):
        pass
    code = await proc.wait()
    await out
    stderr = await err
    if code != 0:
        raise BackupError("pg_restore_failed", describe_failure("pg_restore", code, stderr))

    async with target.repo() as repo:
        await note_restore(repo, backup_id)  # first: from now on nothing newer is cleaned up
        await repo.commit()
        reconciled = await reconcile_keys(repo, master, instance_id, store)
        keyring = Keyring(keyring_environ)
        status = await keyring.check(repo)
        await repo.audit(
            "backup.restored",
            target=backup_id,
            master_key_id=master.key_id_hex,
            reconciled=reconciled,
        )
        await repo.commit()
    log.info("database restored", extra={"backup_id": str(backup_id), "status": status.code})
    return RestoreResult(backup_id, instance_id, total, reconciled, status)


async def reconcile_keys(
    repo: KeyRepository, master: MasterKey, instance_id: uuid.UUID, store: ObjectStore
) -> bool:
    """Design 5.5 step 4 (``reconcile_rows``). Commits. Returns ``True`` if the dump's key rows
    had to be replaced."""
    await repo.lock()
    try:
        dump_instance = await repo.get_setting(S_INSTANCE_ID)
        if dump_instance != str(instance_id):
            raise BackupError(
                "restore_instance_mismatch",
                f"The restored database belongs to instance {dump_instance}, not {instance_id}.",
            )
        if await repo.get_setting(S_MASTER_KEY_ID) == master.key_id_hex:
            await repo.rollback()
            return False
        await reconcile_rows(repo, master, instance_id, store)
        await repo.commit()
    except BaseException:
        await repo.rollback()
        raise
    return True


async def reconcile_rows(
    repo: KeyRepository, master: MasterKey, instance_id: uuid.UUID, store: ObjectStore
) -> None:
    """Make ``master`` the key of a database copy that names another one, from the bucket's copies
    of the keys. In the caller's transaction, under the key lock.

    For each key row of an older MKID, the envelope of the same kind, owner and version under
    the current MKID is fetched and unwrapped (which verifies it) and inserted with the dump's
    state. Retired rows carry over without a wrapped key. Sealed storage credentials made under
    the old key cannot be opened and are cleared: re-enter them after the restore.
    """
    dump_mkid = await repo.get_setting(S_MASTER_KEY_ID)
    current = master.key_id
    for kind in (KekKind.SYSTEM, KekKind.LIBRARY):
        have = {(r.owner_id, r.version) for r in await repo.key_rows(kind, master_key_id=current)}
        for row in await repo.key_rows(kind):
            if row.master_key_id == current or (row.owner_id, row.version) in have:
                continue
            owner = row.owner(instance_id)
            wrapped: bytes | None = None
            if row.state != KEY_RETIRED:
                envelope = await env.read_envelope(
                    store, kind, owner, row.version, master.key_id_hex
                )
                if envelope is None:
                    raise BackupError(
                        "envelope_missing",
                        f"The bucket has no envelope for {kind.name.lower()} key {owner} "
                        f"v{row.version} under key {master.key_id_hex}; cannot reconcile.",
                    )
                try:
                    unwrap_kek(
                        master,
                        envelope.wrapped,
                        instance_id=instance_id,
                        kind=kind,
                        owner_id=owner,
                        version=row.version,
                    )
                except (AuthError, FormatError):
                    raise BackupError(
                        "keystore_auth_failed",
                        f"The bucket envelope for {owner} v{row.version} fails authentication.",
                    ) from None
                wrapped = envelope.wrapped
            await repo.insert_key_row(
                KeyRow(
                    kind,
                    row.owner_id,
                    row.version,
                    current,
                    wrapped,
                    row.state,
                    row.created_at,
                    row.retired_at,
                )
            )
            have.add((row.owner_id, row.version))
    await repo.delete_key_rows_except(current)
    cleared = 0
    for config_id, blob in await repo.sealed_credentials():
        if blob is not None and blob[1:9] != current:
            await repo.set_sealed_credentials(config_id, None)
            cleared += 1
    if await repo.get_setting(S_KIT_CONFIRMED_KEY) is None:
        # From before the id was noted: the kit confirmed then was the one of the dump's key.
        await repo.set_setting(S_KIT_CONFIRMED_KEY, dump_mkid)
    await repo.set_setting(S_MASTER_KEY_ID, master.key_id_hex)
    await repo.delete_setting(S_ROTATION)
    await repo.delete_setting(S_KIT_CHALLENGE)
    await repo.audit(
        "backup.restore.keys_reconciled",
        previous_master_key_id=dump_mkid,
        master_key_id=master.key_id_hex,
        credentials_cleared=cleared,
    )
    if cleared:
        log.warning(
            "stored bucket credentials were sealed under an older master key and were cleared; "
            "enter them again"
        )
