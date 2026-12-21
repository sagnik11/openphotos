"""The saved bucket connection: ``storage_config`` rows, sealed credentials, the instance id.

Credentials are sealed with ``seal_secret`` under ``K_secrets``, bound to the row (the AAD carries
the instance id and ``storage_config.credentials:<row id>``), so a sealed blob copied to another
row, or another instance, does not open.
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto import (
    AuthError,
    FormatError,
    MasterKey,
    open_secret,
    seal_secret,
    storage_credentials_name,
)
from openphotos.db.models import StorageConfig, StoredObject
from openphotos.storage.connection import ChecksumMode, Credentials, Provider, StorageSettings


class CredentialsUnreadable(Exception):  # noqa: N818
    """The stored credentials do not open with this master key (wrong key or damaged row)."""


async def load_row(db: AsyncSession, *, lock: bool = False) -> StorageConfig | None:
    stmt = select(StorageConfig).order_by(StorageConfig.created_at).limit(1)
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def objects_exist(db: AsyncSession) -> bool:
    """Whether any object has been stored (and so provider and bucket are fixed)."""
    return await db.scalar(select(StoredObject.id).limit(1)) is not None


def row_settings(row: StorageConfig) -> StorageSettings:
    options: dict[str, Any] = row.options or {}
    provider: Provider = "gcs" if row.provider == "gcs" else "s3"
    # Rows saved before the per-endpoint default store an explicit mode; newer rows store None
    # unless the owner chose one, and the mode is then picked per endpoint.
    mode: ChecksumMode | None = None
    if options.get("checksum_mode") == "when_required":
        mode = "when_required"
    elif options.get("checksum_mode") == "when_supported":
        mode = "when_supported"
    return StorageSettings(
        provider=provider,
        bucket=row.bucket,
        prefix=row.key_prefix,
        region=row.region,
        endpoint=row.endpoint,
        path_style=row.path_style,
        checksum_mode=mode,
    )


def seal_credentials(
    master: MasterKey, credentials: Credentials, *, row_id: uuid.UUID, instance_id: uuid.UUID
) -> bytes:
    return seal_secret(
        master,
        credentials.to_bytes(),
        instance_id=instance_id,
        name=storage_credentials_name(row_id),
    )


def open_credentials(
    master: MasterKey, row: StorageConfig, *, instance_id: uuid.UUID
) -> Credentials | None:
    """The row's credentials, or ``None`` when it uses the provider's ambient credentials."""
    if row.credentials_enc is None:
        return None
    try:
        raw = open_secret(
            master,
            bytes(row.credentials_enc),
            instance_id=instance_id,
            name=storage_credentials_name(row.id),
        )
        return Credentials.from_bytes(raw)
    except (AuthError, FormatError, ValueError, KeyError):
        raise CredentialsUnreadable from None
