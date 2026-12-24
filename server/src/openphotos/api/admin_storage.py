"""/api/admin/storage: connect, check and inspect the bucket. Owner only.

* ``POST /test``: run the connection checks with the settings and credentials in the request.
  Nothing is stored.
* ``PUT /``: run the checks again and save the connection, credentials sealed under ``K_secrets``,
  only if no step failed and the bucket then holds a copy of every encryption key.
* ``GET /``: the current connection. Credentials are never returned, only whether they exist and
  the last four characters of the key id.
* ``GET /distance``: where the server runs, and how long the database and the bucket take to answer
  it.
* ``POST /recheck``: run the checks again on the saved connection, store the report and confirm the
  key copies.

Provider and bucket cannot change once objects exist: moving data between buckets is out of
scope. The checks need the owner's access to the bucket and nothing else.
"""

import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr, StringConstraints
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.audit import audit
from openphotos.auth.deps import AppSettings, Db, Owner, client_address
from openphotos.backups.restores import backup_time
from openphotos.crypto import MasterKey
from openphotos.db.models import Setting, StorageConfig
from openphotos.ids import uuid7
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.lifecycle import try_publish
from openphotos.keys.publish import publish_envelopes
from openphotos.keys.repo import S_HELD_FILES, parse_time
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import bring_back, trash, trash_hold
from openphotos.storage.checks import CheckReport, run_checks
from openphotos.storage.connection import (
    ChecksumMode,
    Connection,
    Credentials,
    Provider,
    StorageSettings,
    connect,
)
from openphotos.storage.errors import StorageError
from openphotos.storage.runtime import StoreProvider, is_environment_managed
from openphotos.storage.s3 import resolve_checksum_mode
from openphotos.storage.saved import (
    CredentialsUnreadable,
    load_row,
    objects_exist,
    open_credentials,
    row_settings,
    seal_credentials,
)

log = logging.getLogger("openphotos.api.storage")

STORAGE_LOCK_ID = 7_160_001  # pg_advisory_xact_lock: one storage change at a time
CHECK_TIMEOUT_S = 90.0
DISTANCE_TIMEOUT_S = 10.0
DISTANCE_ASKED = 4  # the fastest counts: the others may have waited for something else


async def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/admin/storage",
    tags=["storage"],
    dependencies=[Depends(no_store)],
    responses=error_responses(400, 401, 403, 409, 503),
)

# --- Bodies -----------------------------------------------------------------------------------

BucketName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=222, pattern=r"^[A-Za-z0-9._-]+$"
    ),
]
# Secrets are SecretStr: a repr, a log line or a validation error shows asterisks.
Secret = Annotated[SecretStr, Field(min_length=1, max_length=16384)]


class CredentialsIn(RequestModel):
    """S3: ``accessKeyId`` and ``secretAccessKey``. GCS: ``serviceAccountJson``."""

    access_key_id: Secret | None = None
    secret_access_key: Secret | None = None
    service_account_json: Secret | None = None


class StorageSettingsIn(RequestModel):
    provider: Literal["s3", "gcs"]
    bucket: BucketName
    prefix: Annotated[str, StringConstraints(max_length=200)] = ""
    region: Annotated[str, StringConstraints(max_length=64)] | None = None
    # Custom S3-compatible endpoint (MinIO, R2, B2, Wasabi) or a GCS emulator. Omit for AWS or GCS.
    endpoint: Annotated[str, StringConstraints(max_length=2048)] | None = None
    path_style: bool = False
    # Omit to have it picked per endpoint: "when_required" for Cloudflare R2
    # (*.r2.cloudflarestorage.com), "when_supported" (the SDK default) otherwise.
    checksum_mode: ChecksumMode | None = None
    # Omit both to use the provider's ambient credentials (AWS default chain, GCP ADC).
    credentials: CredentialsIn | None = None
    # Reuse the saved credentials (to change other settings or re-test without retyping them).
    keep_credentials: bool = False


class CheckStepOut(ApiModel):
    id: str
    title: str
    status: Literal["ok", "info", "warn", "fail", "unknown", "skipped"]
    message: str
    remediation: str | None = None
    details: dict[str, Any] = {}
    duration_ms: int = 0


class CheckReportOut(ApiModel):
    provider: str
    bucket: str
    checked_at: datetime
    can_save: bool
    overall: Literal["ok", "warn", "unknown", "fail"]
    counts: dict[str, int]
    results: list[CheckStepOut]


class CredentialsOut(ApiModel):
    stored: bool
    kind: Literal["access_key", "service_account", "ambient", "environment"] | None = None
    hint: str | None = None  # last four characters of the key id


class HeldFilesOut(ApiModel):
    """Originals in the bucket that the database does not know. They are never deleted."""

    checked_at: datetime
    count: int
    bytes: int
    #: When the first and the last of them were stored.
    first_at: datetime | None
    last_at: datetime | None
    #: The bucket has database backups that this database has not recorded: it looks like an older
    #: copy, from about ``set_back_to`` (null: unknown).
    set_back: bool
    set_back_to: datetime | None
    #: The newest backup from before the older copy was put back, and when it was made.
    backup_id: uuid.UUID | None
    backup_at: datetime | None


class BringBackOut(ApiModel):
    """The run that makes such files photos again: the one going on, or the last one. Only counts:
    whose photos they are is not said."""

    #: ``stopped``: it failed too often; starting it again goes on where it was.
    state: Literal["running", "stopped", "done"]
    started_at: datetime
    finished_at: datetime | None
    found: int
    found_bytes: int
    handled: int
    handled_bytes: int
    added: int
    #: These stay in the bucket as they are.
    duplicate: int
    damaged: int
    unknown_library: int
    unknown_key: int
    unknown_type: int


class TrashHoldOut(ApiModel):
    """The database looks like an older copy, so the trash is not emptied by itself."""

    since: datetime
    #: About when that copy was made (null: unknown).
    set_back_to: datetime | None
    #: Files in anyone's trash whose time is over.
    waiting: int
    retention_days: int
    #: What it was seen by. Sent back to say that the trash is in order.
    signs: list[str]


class TrashConfirmIn(RequestModel):
    signs: Annotated[list[Annotated[str, StringConstraints(max_length=100)]], Field(max_length=500)]


class StorageConfigOut(ApiModel):
    configured: bool
    source: Literal["database", "environment", "none"]
    provider: str | None = None
    bucket: str | None = None
    prefix: str = ""
    region: str | None = None
    endpoint: str | None = None
    path_style: bool = False
    # The mode in effect (an unset mode is resolved per endpoint).
    checksum_mode: str = "when_supported"
    credentials: CredentialsOut
    # Provider and bucket can no longer change because objects exist.
    locked: bool = False
    last_check_at: datetime | None = None
    report: CheckReportOut | None = None
    updated_at: datetime | None = None
    # From the last orphan sweep. Null when every original has a row.
    held_files: HeldFilesOut | None = None
    # Null when it was never started.
    bring_back: BringBackOut | None = None
    # From the last trash sweep that had something to delete. Null when nothing is held back.
    trash_hold: TrashHoldOut | None = None


class DistanceOut(ApiModel):
    """Each page waits for the database at least twice, so the way there matters more than
    anything else about where the server runs."""

    #: Where the container of the api runs, as Cloudflare calls it. Null anywhere else.
    location: str | None
    region: str | None
    country: str | None
    #: Milliseconds there and back.
    database_ms: float
    #: Null without a bucket, or when it does not answer.
    bucket_ms: float | None


def report_out(report: CheckReport) -> CheckReportOut:
    return CheckReportOut(
        provider=report.provider,
        bucket=report.bucket,
        checked_at=report.checked_at,
        can_save=report.can_save,
        overall=report.overall,
        counts=report.counts,
        results=[CheckStepOut.model_validate(r, from_attributes=True) for r in report.results],
    )


# --- Helpers ----------------------------------------------------------------------------------


async def _check_keys(request: Request, db: AsyncSession) -> None:
    """Make sure the key checks have run (they end the open transaction, so call this first)."""
    keyring: Keyring = request.app.state.keyring
    await keyring.ensure_checked(SqlKeyRepository(db))


def _keys(request: Request) -> tuple[MasterKey, uuid.UUID]:
    """The master key and instance id, for sealing and opening credentials. The answer says what
    to do when they are not available (setup not finished, key missing or wrong)."""
    keyring: Keyring = request.app.state.keyring
    try:
        return keyring.require_master(allow_unconfirmed=True)
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None


def _refuse_if_environment_managed(settings: AppSettings) -> None:
    if is_environment_managed(settings):
        raise api_error(
            409,
            "storage_managed_by_environment",
            "The bucket is configured through OPENPHOTOS_STORAGE_* environment variables. "
            "Change them and restart, or remove them to use this page.",
        )


def _credentials_from(body: CredentialsIn | None, provider: Provider) -> Credentials | None:
    if body is None:
        return None
    if provider == "s3":
        ok = (
            body.access_key_id is not None
            and body.secret_access_key is not None
            and body.service_account_json is None
        )
        if not ok:
            raise api_error(
                400,
                "invalid_credentials",
                "S3 needs accessKeyId and secretAccessKey (and nothing else).",
            )
        return Credentials(
            access_key_id=body.access_key_id, secret_access_key=body.secret_access_key
        )
    ok = (
        body.service_account_json is not None
        and body.access_key_id is None
        and body.secret_access_key is None
    )
    if not ok:
        raise api_error(
            400, "invalid_credentials", "GCS needs serviceAccountJson (and nothing else)."
        )
    return Credentials(service_account_json=body.service_account_json)


def _settings_from(body: StorageSettingsIn) -> StorageSettings:
    return StorageSettings(
        provider=body.provider,
        bucket=body.bucket,
        prefix=body.prefix,
        region=body.region or None,
        endpoint=body.endpoint or None,
        path_style=body.path_style,
        checksum_mode=body.checksum_mode,
    )


def _stored_credentials(request: Request, row: StorageConfig | None) -> Credentials | None:
    if row is None or row.credentials_enc is None:
        raise api_error(
            400,
            "no_stored_credentials",
            "There are no saved credentials to reuse. Enter them, or leave them out to use the "
            "server's own cloud identity.",
        )
    master, instance_id = _keys(request)
    try:
        return open_credentials(master, row, instance_id=instance_id)
    except CredentialsUnreadable:
        raise _unreadable() from None


def _unreadable() -> HTTPException:
    return api_error(
        409,
        "credentials_unreadable",
        "The saved credentials cannot be opened with this server's master key. Restore the "
        "right master key from your recovery kit, or enter the credentials again.",
    )


async def _run(
    request: Request, settings: StorageSettings, credentials: Credentials | None
) -> CheckReport:
    """Connect, run every check and release the connection. Never raises for provider problems."""
    builder = getattr(request.app.state, "connect", connect)
    try:
        connection: Connection = builder(settings, credentials)
    except StorageError as exc:
        raise api_error(400, "invalid_storage_settings", str(exc)) from None
    try:
        with anyio.fail_after(CHECK_TIMEOUT_S):
            return await run_checks(
                connection.store,
                connection.inspector,
                provider=settings.provider,
                bucket=settings.bucket,
            )
    except TimeoutError:
        raise api_error(
            504,
            "storage_check_timeout",
            "The bucket did not answer in time. Check the endpoint and network, then try again.",
        ) from None
    finally:
        await connection.aclose()


async def _publish_keys(
    request: Request, db: AsyncSession, settings: StorageSettings, credentials: Credentials | None
) -> None:
    """Put a copy of every key into the bucket about to be saved, in the caller's transaction."""
    keyring: Keyring = request.app.state.keyring
    if not keyring.status.usable:
        return  # no keys yet: confirming the kit publishes them, and uploads wait for that
    master, instance_id = keyring.require_master(allow_unconfirmed=True)
    connection: Connection = getattr(request.app.state, "connect", connect)(settings, credentials)
    try:
        report = await publish_envelopes(
            master, instance_id, SqlKeyRepository(db), connection.store
        )
        report.require()
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    except StorageError as exc:
        log.warning("could not store the key copies in the new bucket: %s", type(exc).__name__)
        raise api_error(
            503,
            "storage_keys_not_saved",
            "The bucket works, but the copies of your encryption keys could not be stored in it, "
            "so nothing was saved. Try again.",
        ) from None
    finally:
        await connection.aclose()


async def _recheck_keys(
    request: Request, db: AsyncSession, settings: StorageSettings, credentials: Credentials | None
) -> None:
    """Recheck also confirms the key copies; the key status shows the outcome."""
    keyring: Keyring = request.app.state.keyring
    if not keyring.status.usable:
        return
    connection: Connection = getattr(request.app.state, "connect", connect)(settings, credentials)
    try:
        await try_publish(keyring, SqlKeyRepository(db), connection.store)
    finally:
        await connection.aclose()


def _config_out(row: StorageConfig, *, locked: bool) -> StorageConfigOut:
    options: dict[str, Any] = row.options or {}
    kind = options.get("credentials_kind", "ambient")
    report = CheckReport.from_json(row.last_check_report) if row.last_check_report else None
    return StorageConfigOut(
        configured=True,
        source="database",
        provider=row.provider,
        bucket=row.bucket,
        prefix=row.key_prefix,
        region=row.region,
        endpoint=row.endpoint,
        path_style=row.path_style,
        checksum_mode=resolve_checksum_mode(row.endpoint, row_settings(row).checksum_mode),
        credentials=CredentialsOut(
            stored=row.credentials_enc is not None,
            kind=kind,
            hint=options.get("credentials_hint"),
        ),
        locked=locked,
        last_check_at=row.last_check_at,
        report=report_out(report) if report else None,
        updated_at=row.updated_at,
    )


def _held_files(raw: Any) -> HeldFilesOut | None:
    if not isinstance(raw, dict):
        return None
    found: dict[str, Any] = raw
    checked_at = parse_time(found.get("checked_at"))
    if checked_at is None or not (found.get("count") or found.get("set_back")):
        return None
    backup = found.get("backup")
    backup_id = uuid.UUID(backup) if isinstance(backup, str) else None
    return HeldFilesOut(
        checked_at=checked_at,
        count=int(found.get("count") or 0),
        bytes=int(found.get("bytes") or 0),
        first_at=parse_time(found.get("from")),
        last_at=parse_time(found.get("to")),
        set_back=bool(found.get("set_back")),
        set_back_to=parse_time(found.get("set_back_to")),
        backup_id=backup_id,
        backup_at=backup_time(backup_id) if backup_id else None,
    )


def _environment_out(settings: AppSettings) -> StorageConfigOut:
    if settings.storage_provider == "s3":
        return StorageConfigOut(
            configured=True,
            source="environment",
            provider="s3",
            bucket=settings.storage_s3_bucket,
            prefix=settings.storage_s3_prefix,
            region=settings.storage_s3_region,
            endpoint=settings.storage_s3_endpoint_url,
            path_style=settings.storage_s3_path_style,
            checksum_mode=resolve_checksum_mode(
                settings.storage_s3_endpoint_url, settings.storage_s3_checksum_mode
            ),
            credentials=CredentialsOut(stored=False, kind="environment"),
        )
    if settings.storage_provider == "gcs":
        return StorageConfigOut(
            configured=True,
            source="environment",
            provider="gcs",
            bucket=settings.storage_gcs_bucket,
            prefix=settings.storage_gcs_prefix,
            endpoint=settings.storage_gcs_endpoint_url,
            credentials=CredentialsOut(stored=False, kind="environment"),
        )
    return StorageConfigOut(
        configured=False, source="none", credentials=CredentialsOut(stored=False)
    )


def _environment_settings(settings: AppSettings) -> tuple[StorageSettings, Credentials | None]:
    if settings.storage_provider == "s3" and settings.storage_s3_bucket:
        creds = None
        if settings.storage_s3_access_key_id and settings.storage_s3_secret_access_key:
            creds = Credentials(
                access_key_id=settings.storage_s3_access_key_id,
                secret_access_key=settings.storage_s3_secret_access_key,
            )
        return (
            StorageSettings(
                "s3",
                settings.storage_s3_bucket,
                settings.storage_s3_prefix,
                settings.storage_s3_region,
                settings.storage_s3_endpoint_url,
                settings.storage_s3_path_style,
                settings.storage_s3_checksum_mode,
            ),
            creds,
        )
    if settings.storage_provider == "gcs" and settings.storage_gcs_bucket:
        creds = None
        if settings.storage_gcs_credentials_json:
            creds = Credentials(service_account_json=settings.storage_gcs_credentials_json)
        return (
            StorageSettings(
                "gcs",
                settings.storage_gcs_bucket,
                settings.storage_gcs_prefix,
                endpoint=settings.storage_gcs_endpoint_url,
            ),
            creds,
        )
    raise api_error(409, "storage_not_configured", "No bucket is connected yet.")


def _check_counts(report: CheckReport) -> dict[str, int]:
    return {k: v for k, v in report.counts.items() if v}


def _resolve(
    request: Request, body: StorageSettingsIn, row: StorageConfig | None
) -> tuple[StorageSettings, Credentials | None, str]:
    """Settings and credentials to use, and where the credentials come from:
    ``provided``, ``stored`` or ``ambient``."""
    settings = _settings_from(body)
    if body.keep_credentials:
        if body.credentials is not None:
            raise api_error(
                400, "invalid_credentials", "Send credentials or keepCredentials, not both."
            )
        if row is not None and row.provider != settings.provider:
            raise api_error(
                400,
                "no_stored_credentials",
                "The saved credentials belong to another provider. Enter new ones.",
            )
        return settings, _stored_credentials(request, row), "stored"
    credentials = _credentials_from(body.credentials, body.provider)
    return settings, credentials, "provided" if credentials else "ambient"


# --- Routes -----------------------------------------------------------------------------------


@router.get("")
async def get_config(_: Owner, db: Db, settings: AppSettings) -> StorageConfigOut:
    """The current connection, without credentials."""
    row = await load_row(db)
    held = _held_files(await db.scalar(select(Setting.value).where(Setting.key == S_HELD_FILES)))
    if row is not None and not is_environment_managed(settings):
        out = _config_out(row, locked=await objects_exist(db))
    else:
        out = _environment_out(settings)
    return out.model_copy(
        update={
            "held_files": held,
            "bring_back": await _bring_back(db),
            "trash_hold": await _trash_hold(db, settings),
        }
    )


async def _fastest(ask: Callable[[], Awaitable[object]]) -> float:
    took: list[float] = []
    for _ in range(DISTANCE_ASKED):
        started = time.perf_counter()
        await ask()
        took.append(time.perf_counter() - started)
    return round(min(took) * 1000, 1)


@router.get("/distance")
async def distance(request: Request, _: Owner, db: Db) -> DistanceOut:
    """Where the server runs, and how long the database and the bucket take to answer it."""
    database_ms = await _fastest(lambda: db.execute(text("SELECT 1")))
    store = await get_store(request, db)
    await db.rollback()  # give the connection back
    bucket_ms = None
    if store is not None:
        try:
            with anyio.fail_after(DISTANCE_TIMEOUT_S):
                bucket_ms = await _fastest(lambda: store.exists("distance/nothing"))
        except (StorageError, TimeoutError) as exc:
            log.warning("could not measure the way to the bucket: %s", type(exc).__name__)
    # https://developers.cloudflare.com/containers/configuration/environment-variables/
    return DistanceOut(
        location=os.environ.get("CLOUDFLARE_LOCATION") or None,
        region=os.environ.get("CLOUDFLARE_REGION") or None,
        country=os.environ.get("CLOUDFLARE_COUNTRY_A2") or None,
        database_ms=database_ms,
        bucket_ms=bucket_ms,
    )


async def _bring_back(db: AsyncSession) -> BringBackOut | None:
    run = await bring_back.current(db)
    if run is None:
        return None
    if run.finished_at is not None:
        state = "done"
    else:
        state = "running" if await bring_back.has_job(db) else "stopped"
    return BringBackOut.model_validate({**asdict(run), "state": state})


@router.post("/bring-back", status_code=202)
async def start_bring_back(request: Request, principal: Owner, db: Db) -> BringBackOut | None:
    """Make the originals the database does not know photos again, each in the library it belongs
    to (a job; see ``bringBack`` in ``GET /api/admin/storage``). While that is going on, this
    changes nothing."""
    if await bring_back.start(db, actor_id=principal.user.id):
        audit(
            db,
            "storage.bring_back",
            actor_id=principal.user.id,
            ip=client_address(request),
        )
    await db.commit()
    return await _bring_back(db)


async def _trash_hold(db: AsyncSession, settings: AppSettings) -> TrashHoldOut | None:
    hold = await trash_hold.current(db)
    if hold is None:
        return None
    days = settings.trash_retention_days
    waiting = await trash.expired_count(db, retention_days=days, now=datetime.now(UTC))
    return TrashHoldOut(
        since=hold.since,
        set_back_to=hold.set_back_to,
        waiting=waiting,
        retention_days=days,
        signs=list(hold.signs),
    )


@router.post("/trash-confirm", status_code=204, responses=error_responses(409))
async def confirm_trash(body: TrashConfirmIn, request: Request, principal: Owner, db: Db) -> None:
    """The owner has looked through the trash after the database went back to an older copy: it is
    emptied by itself again. 409 ``trash_hold_changed`` if ``signs`` are not the ones in
    ``GET /api/admin/storage`` any more."""
    if not await trash_hold.confirm(db, body.signs, actor_id=principal.user.id):
        raise api_error(
            409, "trash_hold_changed", "Something new was found. Reload the page and look again."
        )
    audit(
        db,
        "trash.confirmed",
        actor_id=principal.user.id,
        signs=len(body.signs),
        ip=client_address(request),
    )
    await db.commit()


@router.post("/test")
async def test_config(
    body: StorageSettingsIn, request: Request, _: Owner, db: Db
) -> CheckReportOut:
    """Run the connection checks. Stores nothing; credentials are used for this request only."""
    await _check_keys(request, db)
    row = await load_row(db)
    settings, credentials, _source = _resolve(request, body, row)
    return report_out(await _run(request, settings, credentials))


@router.put("", responses=error_responses(409, 422, 503, 504))
async def save_config(
    body: StorageSettingsIn,
    request: Request,
    principal: Owner,
    db: Db,
    app_settings: AppSettings,
) -> StorageConfigOut:
    """Save the connection if the checks pass (no step failed). Warnings do not block.

    Credentials are sealed with ``seal_secret`` under ``K_secrets`` and bound to the row. Fails
    with 409 ``storage_locked`` when objects exist and the provider, bucket, endpoint or prefix
    would change.

    The copies of the encryption keys are written to the bucket and read back first; if that
    fails, nothing is saved (503 ``storage_keys_not_saved``, or 409 ``bucket_instance_mismatch``
    for a bucket another OpenPhotos server uses).
    """
    _refuse_if_environment_managed(app_settings)
    await _check_keys(request, db)
    # The key lock first, as in a master-key rotation, which reseals the row locked below.
    await SqlKeyRepository(db).lock()
    # Held until commit: concurrent saves queue up, so there is only ever one row.
    await db.execute(select(func.pg_advisory_xact_lock(STORAGE_LOCK_ID)))
    row = await load_row(db, lock=True)
    settings, credentials, source = _resolve(request, body, row)

    locked = row is not None and await objects_exist(db)
    if locked and row is not None and not row_settings(row).same_bucket(settings):
        raise api_error(
            409,
            "storage_locked",
            "Photos are already stored in this bucket, so the provider, bucket, endpoint and "
            "key prefix cannot change. Moving a library to another bucket is not supported "
            "yet. You can still change credentials, region and other settings.",
        )

    report = await _run(request, settings, credentials)
    if not report.can_save:
        failed = [r.id for r in report.results if r.status == "fail"]
        raise HTTPException(
            status_code=422,
            detail={
                "code": "storage_check_failed",
                "message": "The bucket did not pass the connection checks, so nothing was saved. "
                f"Failed: {', '.join(failed)}.",
                "report": report_out(report).model_dump(mode="json", by_alias=True),
            },
        )

    await _publish_keys(request, db, settings, credentials)

    old_options: dict[str, Any] = (row.options or {}) if row else {}
    if row is None:
        row = StorageConfig(id=uuid7(), provider=settings.provider, bucket=settings.bucket)
        db.add(row)
    row.provider, row.bucket = settings.provider, settings.bucket
    row.key_prefix = settings.prefix.strip("/") + "/" if settings.prefix.strip("/") else ""
    row.region, row.endpoint, row.path_style = (
        settings.region,
        settings.endpoint,
        settings.path_style,
    )
    options: dict[str, Any] = {"checksum_mode": settings.checksum_mode}
    if source == "provided" and credentials is not None:
        keyring: Keyring = request.app.state.keyring
        try:  # under the key lock: not with a key that a rotation has just replaced
            master, instance_id = await keyring.hold_master(
                SqlKeyRepository(db), allow_unconfirmed=True
            )
        except KeyLifecycleError as exc:
            raise api_error(exc.status, exc.code, exc.message) from None
        row.credentials_enc = seal_credentials(
            master, credentials, row_id=row.id, instance_id=instance_id
        )
        options |= {"credentials_kind": credentials.kind, "credentials_hint": credentials.hint()}
    elif source == "stored":
        options |= {
            "credentials_kind": old_options.get("credentials_kind"),
            "credentials_hint": old_options.get("credentials_hint"),
        }
    else:
        row.credentials_enc = None
        options["credentials_kind"] = "ambient"
    row.options = options
    row.last_check_at = report.checked_at
    row.last_check_report = report.to_json()
    audit(
        db,
        "storage.save",
        actor_id=principal.user.id,
        target=row.id,
        provider=settings.provider,
        bucket=settings.bucket,
        key_prefix=row.key_prefix,
        credentials_changed=source != "stored",
        credentials_source=source,
        checks=_check_counts(report),
        ip=client_address(request),
    )
    await db.commit()
    await db.refresh(row)
    provider: StoreProvider = request.app.state.storage
    provider.reload()
    return _config_out(row, locked=locked)


@router.post("/recheck", responses=error_responses(504))
async def recheck(
    request: Request, principal: Owner, db: Db, app_settings: AppSettings
) -> CheckReportOut:
    """Run the checks again on the saved connection and store the report. Also confirms that the
    bucket holds a copy of every key (``bucketKeys`` in ``GET /api/admin/keys``)."""
    if is_environment_managed(app_settings):
        env_settings, env_credentials = _environment_settings(app_settings)
        report = await _run(request, env_settings, env_credentials)
        await _recheck_keys(request, db, env_settings, env_credentials)
        return report_out(report)
    await _check_keys(request, db)
    row = await load_row(db, lock=True)
    if row is None:
        raise api_error(409, "storage_not_configured", "No bucket is connected yet.")
    credentials = None
    if row.credentials_enc is not None:
        master, instance_id = _keys(request)
        try:
            credentials = open_credentials(master, row, instance_id=instance_id)
        except CredentialsUnreadable:
            raise _unreadable() from None
    settings = row_settings(row)
    report = await _run(request, settings, credentials)
    row.last_check_at = report.checked_at
    row.last_check_report = report.to_json()
    audit(
        db,
        "storage.recheck",
        actor_id=principal.user.id,
        target=row.id,
        provider=row.provider,
        bucket=row.bucket,
        overall=report.overall,
        checks=_check_counts(report),
        ip=client_address(request),
    )
    await db.commit()
    await _recheck_keys(request, db, settings, credentials)
    return report_out(report)
