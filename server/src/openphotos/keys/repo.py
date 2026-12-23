"""Persistence for the key lifecycle: the ``KeyRepository`` interface and an in-memory version.

The lifecycle code (``openphotos.keys.lifecycle``, ``openphotos.keys.keyring``,
``openphotos.backups``) talks to Postgres only through this interface, so the same logic runs
against ``SqlKeyRepository`` (``openphotos.keys.sql``) in production and against
``MemoryKeyRepository`` in unit tests. Both are transactional: nothing a caller writes is
visible to others until ``commit``, and ``rollback`` discards it. ``lock`` serializes key
operations across processes (a Postgres advisory transaction lock) until the transaction ends.

Settings (``settings`` table, encryption design section 8):

* ``instance.id``: the instance id (UUID text)
* ``crypto.master_key_id``: MKID of the current master key (16 hex characters)
* ``crypto.created_at``: when key setup ran
* ``crypto.kit_confirmed_at``: when the owner last proved they hold the current kit; null until
  the first confirmation, and the instance is in setup until then
* ``crypto.kit_confirmed_key_id``: the MKID of that kit. Nothing that only an older key opens
  is deleted unless this is the current key (``openphotos.keys.rotation``)
* ``crypto.kit_reminded_at``: start of the reminder period (6 months by default)
* ``crypto.kit_challenge``: the two group numbers the owner must type (never kit text)
* ``crypto.rotation``: master-key rotation state, ``{"state": "prepared" | "committed", ...}``
* ``crypto.process.<name>``: which key ids a process (``api``, ``worker``) was started with,
  written only while a rotation of an external key is offered or under way
* ``crypto.disk_encryption_ack``: the owner ticked "this host uses disk encryption"
* ``crypto.bucket_keys``: which keys have a confirmed copy in the bucket, when that was last
  checked and what went wrong (``openphotos.keys.publish``); names and versions only
* ``backup.last_success_at``: when the last database backup finished
* ``backup.restores``: the backups this database was restored from (``openphotos.backups.restores``)
* ``storage.held_files``: originals that no row names, as of the last ``openphotos.library.orphans``
* ``storage.bring_back``: the last run that made such files photos again
  (``openphotos.library.bring_back``)
* ``trash.hold``, ``trash.confirmed``: signs that the database is an older copy, open and settled
  by the owner (``openphotos.library.trash_hold``)
* ``backup.failure``: why the last try did not, ``{"code", "detail", "at"}``; gone after a success

``notify_changed`` tells other processes that the key state changed (setup, kit confirmation, a
rotation, a restored key file). On Postgres it is a ``NOTIFY openphotos_keys`` sent with the
transaction, so it arrives only if the change commits; the worker listens for it and checks the
keys again instead of waiting for its periodic re-check.
"""

import asyncio
import copy
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol

from openphotos.crypto.keks import KekKind

S_INSTANCE_ID = "instance.id"
S_MASTER_KEY_ID = "crypto.master_key_id"
S_CREATED_AT = "crypto.created_at"
S_KIT_CONFIRMED_AT = "crypto.kit_confirmed_at"
S_KIT_CONFIRMED_KEY = "crypto.kit_confirmed_key_id"
S_KIT_REMINDED_AT = "crypto.kit_reminded_at"
S_KIT_CHALLENGE = "crypto.kit_challenge"
S_ROTATION = "crypto.rotation"
S_PROCESS = "crypto.process."  # + the name of the process
S_DISK_ENCRYPTION_ACK = "crypto.disk_encryption_ack"
S_BUCKET_KEYS = "crypto.bucket_keys"
S_BACKUP_LAST_SUCCESS = "backup.last_success_at"
S_BACKUP_FAILURE = "backup.failure"
S_RESTORES = "backup.restores"
S_HELD_FILES = "storage.held_files"
S_BRING_BACK = "storage.bring_back"
S_TRASH_HOLD = "trash.hold"
S_TRASH_CONFIRMED = "trash.confirmed"

# ``BackupRow`` has a field named ``bytes``, which shadows the builtin inside the class body.
Blob = bytes

#: Postgres channel for ``notify_changed``; the payload is the event name, never key material.
KEYS_NOTIFY_CHANNEL = "openphotos_keys"

KEY_ACTIVE = "active"
KEY_RETIRING = "retiring"
KEY_RETIRED = "retired"


def utcnow() -> datetime:
    return datetime.now(UTC)


def parse_time(value: object) -> datetime | None:
    """A time from a setting; ``None`` if it is missing or not one."""
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


@dataclass(slots=True)
class KeyRow:
    """One row of ``library_keys`` (``kind=LIBRARY``, ``owner_id`` = library id) or of
    ``system_keys`` (``kind=SYSTEM``, ``owner_id=None``: the owner is the instance id)."""

    kind: KekKind
    owner_id: uuid.UUID | None
    version: int
    master_key_id: bytes
    wrapped_key: bytes | None = field(repr=False)
    state: str
    created_at: datetime | None = None
    retired_at: datetime | None = None

    @property
    def ident(self) -> tuple[KekKind, uuid.UUID | None, int, bytes]:
        return (self.kind, self.owner_id, self.version, self.master_key_id)

    def owner(self, instance_id: uuid.UUID) -> uuid.UUID:
        """The owner id in the wrap AAD: the library id, or the instance id for the system key."""
        if self.kind is KekKind.SYSTEM:
            return instance_id
        if self.owner_id is None:
            raise ValueError("a library key row has no library id")
        return self.owner_id


@dataclass(slots=True)
class BackupRow:
    """One row of ``db_backups``: a convenience index of ``backups/`` in the bucket."""

    id: uuid.UUID
    key: str
    bytes: int
    plaintext_bytes: int
    crypto_header: Blob = field(repr=False)
    kind: str
    created_at: datetime


class KeyRepository(Protocol):
    async def lock(self) -> None:
        """Serialize key operations until ``commit`` or ``rollback``."""
        ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def get_setting(self, key: str) -> Any: ...

    async def get_settings(self, keys: Collection[str]) -> dict[str, Any]:
        """Several settings in one query; those that are not set are left out."""
        ...

    async def set_setting(
        self, key: str, value: Any, *, actor_id: uuid.UUID | None = None
    ) -> None: ...

    async def delete_setting(self, key: str) -> None: ...

    async def key_rows(
        self,
        kind: KekKind,
        *,
        owner_id: uuid.UUID | None = None,
        master_key_id: bytes | None = None,
    ) -> list[KeyRow]:
        """Rows of one kind, optionally filtered, ordered by owner then version."""
        ...

    async def insert_key_row(self, row: KeyRow) -> None: ...

    async def update_key_state(
        self,
        kind: KekKind,
        owner_id: uuid.UUID | None,
        version: int,
        master_key_id: bytes,
        *,
        state: str,
        retired_at: datetime | None = None,
    ) -> None: ...

    async def delete_key_rows_except(self, master_key_id: bytes) -> int:
        """Delete every key row (both tables) whose MKID is not ``master_key_id``."""
        ...

    async def library_ids(self) -> list[uuid.UUID]: ...

    async def library_key_version(self, library_id: uuid.UUID) -> int | None:
        """``libraries.key_version``, or ``None`` if the library does not exist."""
        ...

    async def set_library_key_version(self, library_id: uuid.UUID, version: int) -> None: ...

    async def sealed_credentials(self) -> list[tuple[uuid.UUID, bytes | None]]:
        """``(storage_config.id, credentials_enc)`` for every row."""
        ...

    async def set_sealed_credentials(
        self, storage_config_id: uuid.UUID, blob: bytes | None
    ) -> None: ...

    async def audit(
        self,
        action: str,
        *,
        actor_id: uuid.UUID | None = None,
        target: uuid.UUID | str | None = None,
        **detail: Any,
    ) -> None: ...

    async def notify_changed(self, event: str) -> None:
        """Tell other processes, when this transaction commits, that the key state changed."""
        ...

    async def insert_backup(self, row: BackupRow) -> None: ...

    async def list_backups(self) -> list[BackupRow]:
        """Newest first."""
        ...

    async def delete_backup(self, backup_id: uuid.UUID) -> None: ...

    async def changed_since(self, since: datetime) -> tuple[int, datetime | None]:
        """How many different photos and albums, of everyone, changed after ``since`` (new ones,
        and photos put into an album, too), and when the last change was."""
        ...

    async def photos_since_backup(self) -> int:
        """Photos and videos added after the newest backup was begun, as the library shows them."""
        ...


@dataclass
class _MemoryState:
    settings: dict[str, Any] = field(default_factory=dict)
    keys: dict[tuple[KekKind, uuid.UUID | None, int, bytes], KeyRow] = field(default_factory=dict)
    libraries: dict[uuid.UUID, int] = field(default_factory=dict)
    credentials: dict[uuid.UUID, bytes | None] = field(default_factory=dict)
    audit: list[tuple[str, uuid.UUID | None, str | None, dict[str, Any]]] = field(
        default_factory=list
    )
    backups: dict[uuid.UUID, BackupRow] = field(default_factory=dict)
    notifications: list[str] = field(default_factory=list)  # ``notify_changed`` events


class MemoryKeyRepository:
    """Dict-backed ``KeyRepository`` for tests, with real commit and rollback semantics.

    ``fault`` is a test hook: it is called with the name of every write (``"insert_key_row"``,
    ``"set_setting"`` and so on) before the write happens and may raise to simulate a crash.
    """

    def __init__(self) -> None:
        self._committed = _MemoryState()
        self._work: _MemoryState | None = None
        self._lock = asyncio.Lock()
        self._locked = False
        self.fault: Callable[[str], None] | None = None
        #: For tests: when each photo or album last changed.
        self.changes: list[datetime] = []

    # --- transaction ---------------------------------------------------------------------

    @property
    def _state(self) -> _MemoryState:
        if self._work is None:
            self._work = copy.deepcopy(self._committed)
        return self._work

    def _write(self, op: str) -> _MemoryState:
        if self.fault is not None:
            self.fault(op)
        return self._state

    async def lock(self) -> None:
        if not self._locked:
            await self._lock.acquire()
            self._locked = True

    def _release(self) -> None:
        if self._locked:
            self._locked = False
            self._lock.release()

    async def commit(self) -> None:
        if self._work is not None:
            self._committed = self._work
            self._work = None
        self._release()

    async def rollback(self) -> None:
        self._work = None
        self._release()

    @property
    def committed(self) -> _MemoryState:
        """What another session would see (for assertions)."""
        return self._committed

    # --- test setup helpers --------------------------------------------------------------

    def _seeded(self) -> list[_MemoryState]:
        """Seed rows are committed by "another session": visible to an open transaction too."""
        return [self._committed] if self._work is None else [self._committed, self._work]

    def add_library(self, library_id: uuid.UUID, key_version: int = 1) -> None:
        for state in self._seeded():
            state.libraries[library_id] = key_version

    def add_credentials(self, storage_config_id: uuid.UUID, blob: bytes | None) -> None:
        for state in self._seeded():
            state.credentials[storage_config_id] = blob

    # --- settings ------------------------------------------------------------------------

    async def get_setting(self, key: str) -> Any:
        return copy.deepcopy(self._state.settings.get(key))

    async def get_settings(self, keys: Collection[str]) -> dict[str, Any]:
        found = {key: await self.get_setting(key) for key in keys}
        return {key: value for key, value in found.items() if value is not None}

    async def set_setting(self, key: str, value: Any, *, actor_id: uuid.UUID | None = None) -> None:
        self._write("set_setting").settings[key] = copy.deepcopy(value)

    async def delete_setting(self, key: str) -> None:
        self._write("delete_setting").settings.pop(key, None)

    # --- key rows ------------------------------------------------------------------------

    async def key_rows(
        self,
        kind: KekKind,
        *,
        owner_id: uuid.UUID | None = None,
        master_key_id: bytes | None = None,
    ) -> list[KeyRow]:
        rows = [
            replace(row)
            for row in self._state.keys.values()
            if row.kind == kind
            and (owner_id is None or row.owner_id == owner_id)
            and (master_key_id is None or row.master_key_id == master_key_id)
        ]
        rows.sort(key=lambda r: (str(r.owner_id), r.version, r.master_key_id))
        return rows

    async def insert_key_row(self, row: KeyRow) -> None:
        state = self._write("insert_key_row")
        if row.ident in state.keys:
            raise ValueError("duplicate key row")
        if row.kind is KekKind.LIBRARY and row.owner_id not in state.libraries:
            raise ValueError("library does not exist")
        state.keys[row.ident] = replace(row, created_at=row.created_at or utcnow())

    async def update_key_state(
        self,
        kind: KekKind,
        owner_id: uuid.UUID | None,
        version: int,
        master_key_id: bytes,
        *,
        state: str,
        retired_at: datetime | None = None,
    ) -> None:
        keys = self._write("update_key_state").keys
        row = keys[(kind, owner_id, version, master_key_id)]
        row.state = state
        row.retired_at = retired_at
        if state == KEY_RETIRED:
            row.wrapped_key = None

    async def delete_key_rows_except(self, master_key_id: bytes) -> int:
        keys = self._write("delete_key_rows_except").keys
        doomed = [ident for ident, row in keys.items() if row.master_key_id != master_key_id]
        for ident in doomed:
            del keys[ident]
        return len(doomed)

    # --- libraries and credentials -------------------------------------------------------

    async def library_ids(self) -> list[uuid.UUID]:
        return sorted(self._state.libraries, key=str)

    async def library_key_version(self, library_id: uuid.UUID) -> int | None:
        return self._state.libraries.get(library_id)

    async def set_library_key_version(self, library_id: uuid.UUID, version: int) -> None:
        self._write("set_library_key_version").libraries[library_id] = version

    async def sealed_credentials(self) -> list[tuple[uuid.UUID, bytes | None]]:
        return sorted(self._state.credentials.items(), key=lambda item: str(item[0]))

    async def set_sealed_credentials(
        self, storage_config_id: uuid.UUID, blob: bytes | None
    ) -> None:
        self._write("set_sealed_credentials").credentials[storage_config_id] = blob

    # --- audit and backups ---------------------------------------------------------------

    async def audit(
        self,
        action: str,
        *,
        actor_id: uuid.UUID | None = None,
        target: uuid.UUID | str | None = None,
        **detail: Any,
    ) -> None:
        self._write("audit").audit.append(
            (action, actor_id, None if target is None else str(target), detail)
        )

    async def notify_changed(self, event: str) -> None:
        self._state.notifications.append(event)

    async def insert_backup(self, row: BackupRow) -> None:
        self._write("insert_backup").backups[row.id] = replace(row)

    async def list_backups(self) -> list[BackupRow]:
        rows = [replace(row) for row in self._state.backups.values()]
        rows.sort(key=lambda r: (r.created_at, str(r.id)), reverse=True)
        return rows

    async def delete_backup(self, backup_id: uuid.UUID) -> None:
        self._write("delete_backup").backups.pop(backup_id, None)

    async def changed_since(self, since: datetime) -> tuple[int, datetime | None]:
        changes = [at for at in self.changes if at > since]
        return len(changes), max(changes, default=None)

    async def photos_since_backup(self) -> int:
        return 0
