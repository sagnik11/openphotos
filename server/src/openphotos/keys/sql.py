"""``KeyRepository`` on Postgres, over one ``AsyncSession``.

The session's transaction is the repository's transaction: ``commit`` and ``rollback`` end it.
``lock`` takes a transaction-scoped advisory lock, so key operations in different processes
(API, worker, CLI) run one at a time; the lock is released at commit or rollback.
"""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, text, union, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.auth.audit import audit as write_audit
from openphotos.crypto.keks import KekKind
from openphotos.db.models import (
    AlbumAsset,
    Asset,
    DbBackup,
    Library,
    LibraryChange,
    LibraryKey,
    Setting,
    StorageConfig,
    SystemKey,
)
from openphotos.keys.repo import KEY_RETIRED, KEYS_NOTIFY_CHANNEL, BackupRow, KeyRow
from openphotos.library.pairs import displayed

#: Advisory lock id for key operations ("OPKEYS" in ASCII, distinct from the setup lock).
KEYS_LOCK_ID = 0x4F504B455953

# Rows are changed with Core statements, so ORM reads must not reuse stale identity-map objects.
_FRESH = {"populate_existing": True}


def _row(model: LibraryKey | SystemKey) -> KeyRow:
    if isinstance(model, LibraryKey):
        return KeyRow(
            KekKind.LIBRARY,
            model.library_id,
            model.version,
            bytes(model.master_key_id),
            None if model.wrapped_key is None else bytes(model.wrapped_key),
            model.state,
            model.created_at,
            model.retired_at,
        )
    return KeyRow(
        KekKind.SYSTEM,
        None,
        model.version,
        bytes(model.master_key_id),
        None if model.wrapped_key is None else bytes(model.wrapped_key),
        model.state,
        model.created_at,
        model.retired_at,
    )


class SqlKeyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def lock(self) -> None:
        await self.session.execute(select(func.pg_advisory_xact_lock(KEYS_LOCK_ID)))

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()

    # --- settings ------------------------------------------------------------------------

    async def get_setting(self, key: str) -> Any:
        return await self.session.scalar(select(Setting.value).where(Setting.key == key))

    async def get_settings(self, keys: Collection[str]) -> dict[str, Any]:
        rows = await self.session.execute(
            select(Setting.key, Setting.value).where(Setting.key.in_(keys))
        )
        return {row.key: row.value for row in rows}

    async def set_setting(self, key: str, value: Any, *, actor_id: uuid.UUID | None = None) -> None:
        stmt = insert(Setting).values(key=key, value=value, updated_by=actor_id)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Setting.key],
            set_={"value": stmt.excluded.value, "updated_by": actor_id, "updated_at": func.now()},
        )
        await self.session.execute(stmt)

    async def delete_setting(self, key: str) -> None:
        await self.session.execute(delete(Setting).where(Setting.key == key))

    # --- key rows ------------------------------------------------------------------------

    async def key_rows(
        self,
        kind: KekKind,
        *,
        owner_id: uuid.UUID | None = None,
        master_key_id: bytes | None = None,
    ) -> list[KeyRow]:
        if kind is KekKind.LIBRARY:
            stmt = select(LibraryKey).order_by(
                LibraryKey.library_id, LibraryKey.version, LibraryKey.master_key_id
            )
            if owner_id is not None:
                stmt = stmt.where(LibraryKey.library_id == owner_id)
            if master_key_id is not None:
                stmt = stmt.where(LibraryKey.master_key_id == master_key_id)
            return [_row(m) for m in await self.session.scalars(stmt, execution_options=_FRESH)]
        sys_stmt = select(SystemKey).order_by(SystemKey.version, SystemKey.master_key_id)
        if master_key_id is not None:
            sys_stmt = sys_stmt.where(SystemKey.master_key_id == master_key_id)
        return [_row(m) for m in await self.session.scalars(sys_stmt, execution_options=_FRESH)]

    async def insert_key_row(self, row: KeyRow) -> None:
        values: dict[str, Any] = {
            "version": row.version,
            "master_key_id": row.master_key_id,
            "wrapped_key": row.wrapped_key,
            "state": row.state,
            "retired_at": row.retired_at,
        }
        if row.created_at is not None:
            values["created_at"] = row.created_at
        if row.kind is KekKind.LIBRARY:
            await self.session.execute(insert(LibraryKey).values(library_id=row.owner_id, **values))
        else:
            await self.session.execute(insert(SystemKey).values(**values))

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
        values: dict[str, Any] = {"state": state, "retired_at": retired_at}
        if state == KEY_RETIRED:
            values["wrapped_key"] = None
        if kind is KekKind.LIBRARY:
            stmt = update(LibraryKey).where(
                LibraryKey.library_id == owner_id,
                LibraryKey.version == version,
                LibraryKey.master_key_id == master_key_id,
            )
        else:
            stmt = update(SystemKey).where(
                SystemKey.version == version, SystemKey.master_key_id == master_key_id
            )
        await self.session.execute(stmt.values(**values))

    async def delete_key_rows_except(self, master_key_id: bytes) -> int:
        a = await self.session.execute(
            delete(LibraryKey).where(LibraryKey.master_key_id != master_key_id)
        )
        b = await self.session.execute(
            delete(SystemKey).where(SystemKey.master_key_id != master_key_id)
        )
        return int(getattr(a, "rowcount", 0) or 0) + int(getattr(b, "rowcount", 0) or 0)

    # --- libraries and credentials -------------------------------------------------------

    async def library_ids(self) -> list[uuid.UUID]:
        return list(await self.session.scalars(select(Library.id).order_by(Library.id)))

    async def library_key_version(self, library_id: uuid.UUID) -> int | None:
        return await self.session.scalar(
            select(Library.key_version).where(Library.id == library_id)
        )

    async def set_library_key_version(self, library_id: uuid.UUID, version: int) -> None:
        await self.session.execute(
            update(Library).where(Library.id == library_id).values(key_version=version)
        )

    async def sealed_credentials(self) -> list[tuple[uuid.UUID, bytes | None]]:
        rows = await self.session.execute(
            select(StorageConfig.id, StorageConfig.credentials_enc).order_by(StorageConfig.id)
        )
        out: list[tuple[uuid.UUID, bytes | None]] = []
        for config_id, blob in rows:
            out.append((config_id, None if blob is None else bytes(blob)))
        return out

    async def set_sealed_credentials(
        self, storage_config_id: uuid.UUID, blob: bytes | None
    ) -> None:
        await self.session.execute(
            update(StorageConfig)
            .where(StorageConfig.id == storage_config_id)
            .values(credentials_enc=blob)
        )

    # --- audit and backups ---------------------------------------------------------------

    async def audit(
        self,
        action: str,
        *,
        actor_id: uuid.UUID | None = None,
        target: uuid.UUID | str | None = None,
        **detail: Any,
    ) -> None:
        write_audit(self.session, action, actor_id=actor_id, target=target, **detail)

    async def notify_changed(self, event: str) -> None:
        # Postgres delivers a NOTIFY when the transaction commits, and drops it on rollback.
        await self.session.execute(
            text("SELECT pg_notify(:channel, :event)"),
            {"channel": KEYS_NOTIFY_CHANNEL, "event": event},
        )

    async def insert_backup(self, row: BackupRow) -> None:
        self.session.add(
            DbBackup(
                id=row.id,
                key=row.key,
                bytes=row.bytes,
                plaintext_bytes=row.plaintext_bytes,
                crypto_header=row.crypto_header,
                kind=row.kind,
                created_at=row.created_at,
            )
        )
        await self.session.flush()

    async def list_backups(self) -> list[BackupRow]:
        models = await self.session.scalars(
            select(DbBackup).order_by(DbBackup.created_at.desc(), DbBackup.id.desc()),
            execution_options=_FRESH,
        )
        return [
            BackupRow(
                m.id,
                m.key,
                m.bytes,
                m.plaintext_bytes,
                bytes(m.crypto_header),
                m.kind,
                m.created_at,
            )
            for m in models
        ]

    async def delete_backup(self, backup_id: uuid.UUID) -> None:
        await self.session.execute(delete(DbBackup).where(DbBackup.id == backup_id))

    async def changed_since(self, since: datetime) -> tuple[int, datetime | None]:
        # The change feed has one row per photo or album. Photos put into an album change only the
        # album there, so they are added; a new photo in an album still counts once.
        changed = union(
            select(LibraryChange.entity_id).where(LibraryChange.changed_at > since),
            select(AlbumAsset.asset_id).where(AlbumAsset.added_at > since),
        ).subquery()
        found = await self.session.execute(
            select(
                select(func.count()).select_from(changed).scalar_subquery(),
                select(func.max(LibraryChange.changed_at))
                .where(LibraryChange.changed_at > since)
                .scalar_subquery(),
            )
        )
        count, newest = found.one()
        return count, newest

    async def photos_since_backup(self) -> int:
        # Both ids are UUIDv7, so they compare by time. ``uploaded_at`` would miss the photos that
        # were brought back from the bucket: it is when the file was first stored.
        newest = (
            select(DbBackup.id)
            .order_by(DbBackup.created_at.desc(), DbBackup.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        count = await self.session.scalar(
            select(func.count(Asset.id)).where(
                Asset.id > newest, Asset.trashed_at.is_(None), displayed()
            )
        )
        return count or 0
