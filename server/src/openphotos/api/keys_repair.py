"""``/api/admin/keys/repair``: the way out of ``master_key_mismatch`` after the database was
replaced by an older copy of itself (``openphotos.backups.repair``). Owner only.

These are the only routes besides ``/api/health`` that answer in that state (``api.keygate``), so
they check it themselves and use nothing that needs the keys.
"""

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request

from openphotos.api.admin_storage import (
    CredentialsIn,
    _credentials_from,
    _environment_settings,
    no_store,
)
from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import ActorId, KeyringDep, Owner, Repo
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.backups.repair import repair_keys
from openphotos.backups.service import BackupError
from openphotos.crypto.errors import MasterKeyError
from openphotos.crypto.master import load_master_key
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import MASTER_KEY_MISMATCH, Keyring
from openphotos.storage.connection import Connection, Credentials, StorageSettings, connect
from openphotos.storage.errors import StorageError
from openphotos.storage.runtime import is_environment_managed
from openphotos.storage.saved import load_row, row_settings

log = logging.getLogger("openphotos.api")

router = APIRouter(prefix="/admin/keys/repair", tags=["keys"], dependencies=[Depends(no_store)])


class RepairOut(ApiModel):
    """What a repair would use. No credentials and no keys."""

    database_key_id: str | None
    provider: Literal["s3", "gcs"]
    bucket: str
    endpoint: str | None
    needs_credentials: bool


class RepairIn(RequestModel):
    credentials: CredentialsIn | None = None


class RepairedOut(ApiModel):
    status: str
    message: str
    master_key_id: str | None


def _require_mismatch(keyring: Keyring) -> None:
    if keyring.status.code != MASTER_KEY_MISMATCH:
        raise api_error(409, "repair_not_needed", "The master key fits this database.")


async def _connection(
    db: Db, settings: AppSettings
) -> tuple[StorageSettings, Credentials | None, uuid.UUID | None, bool]:
    """Bucket, credentials from the environment, the saved row, whether the owner must enter
    credentials (the saved ones are sealed under the old key)."""
    if is_environment_managed(settings):
        bucket, credentials = _environment_settings(settings)
        return bucket, credentials, None, False
    row = await load_row(db)
    if row is None:
        raise api_error(409, "storage_not_configured", "This database has no bucket connected.")
    return row_settings(row), None, row.id, row.credentials_enc is not None


@router.get("", responses=error_responses(401, 403, 409))
async def repair_info(_: Owner, keyring: KeyringDep, db: Db, settings: AppSettings) -> RepairOut:
    """Which bucket a repair would read, and whether its credentials must be entered again."""
    _require_mismatch(keyring)
    bucket, _credentials, _row, needed = await _connection(db, settings)
    return RepairOut(
        database_key_id=keyring.status.master_key_id,
        provider=bucket.provider,
        bucket=bucket.bucket,
        endpoint=bucket.endpoint,
        needs_credentials=needed,
    )


@router.post("", responses=error_responses(400, 401, 403, 409, 503))
async def repair(
    body: RepairIn,
    request: Request,
    actor_id: ActorId,
    keyring: KeyringDep,
    repo: Repo,
    db: Db,
    settings: AppSettings,
) -> RepairedOut:
    """Replace the keys in the database with the bucket's copies under this server's master key.
    Every copy is opened first; if one is missing, nothing changes. The bucket is only read."""
    await keyring.check(repo)
    _require_mismatch(keyring)
    bucket, credentials, row_id, needed = await _connection(db, settings)
    entered = _credentials_from(body.credentials, bucket.provider)
    if needed and entered is None:
        raise api_error(400, "credentials_required", "Enter the bucket's credentials again.")
    await db.rollback()
    try:
        master = load_master_key(keyring.environ)
    except MasterKeyError as exc:
        raise api_error(503, exc.code, str(exc)) from None
    connection: Connection = getattr(request.app.state, "connect", connect)(
        bucket, entered if row_id is not None else credentials
    )
    try:
        await repair_keys(
            repo,
            connection.store,
            master,
            actor_id=actor_id,
            credentials=(row_id, entered) if row_id is not None and entered is not None else None,
        )
    except BackupError as exc:
        raise api_error(409, exc.code, str(exc)) from None
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    except StorageError as exc:
        log.warning("the bucket could not be read for a key repair: %s", type(exc).__name__)
        raise api_error(
            503,
            "storage_unavailable",
            "The bucket could not be read, so nothing was changed. Check the credentials and try "
            "again.",
        ) from None
    finally:
        await connection.aclose()
    request.app.state.storage.reload()
    status = await keyring.check(repo)
    return RepairedOut(
        status=status.code, message=status.message, master_key_id=status.master_key_id
    )
