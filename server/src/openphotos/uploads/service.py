"""Resumable upload sessions (OP-023; 03-architecture.md 9.1; encryption design 7.1).

Life of a session::

    create ──► uploading ──(all parts stored)──► complete ──► complete (asset, or duplicate)
                  │  │                              │
                  │  └─ part re-sent with other     └─► verifying ──(upload-verify job)──► complete
                  │     bytes ──► failed                                                   or failed
                  └─ abort ──► aborted;  expiry ──► expired

Every part goes through ``openphotos.crypto.upload``: its plaintext SHA-256 is recorded in
``upload_parts`` (first writer wins, committed) before the part is encrypted, and a part whose
bytes differ from its record is never encrypted; the session is invalidated instead. Parts are
encrypted in memory (at most about two parts per request, and ``upload_max_parallel_parts``
requests per process) and sent to the bucket as multipart parts. Plaintext never touches disk.
From three parts on, the bucket's parts all have one size, as Cloudflare R2 requires: each begins
with the last 108 bytes of the ciphertext before it (``PartPlan.equal_parts``), so a part waits
until the one before it has been encrypted, here or in another process.

Completion assembles the object, takes the whole-file SHA-256 (from the running hash when this
process saw every part in order, otherwise by reading the object back and decrypting it),
compares it with the hash the client declared, de-duplicates within the library, and creates the
asset, its ``stored_objects`` row and the first pipeline jobs in one transaction.

A file no larger than one part needs none of this: ``store_file`` takes it in one request.

No upload starts or completes under a library key that has no confirmed copy in the bucket
(``confirm_key_copy``): with the recovery kit and the bucket every accepted file can be read, even
without the database.

Bucket objects that no asset uses (aborted, expired, failed and duplicate sessions) are removed
after the database says so; if that fails, an ``upload-cleanup`` job retries.

The functions take an ``AsyncSession`` and commit themselves where the protocol needs a durable
step (the write-ahead record above all). They raise ``UploadError`` with the HTTP status and code.
"""

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.crypto.errors import AuthError, FormatError
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, OpenedObject, Role
from openphotos.crypto.store import CONTENT_TYPE, EncryptedStore
from openphotos.crypto.upload import (
    PartMismatch,
    PartPlan,
    PartRecord,
    PartSealer,
    PartSizeError,
    choose_part_size,
    new_upload_header,
)
from openphotos.db.models import Asset, Job, Library, StoredObject, Upload, UploadPart
from openphotos.db.session import autocommit_session, engine_of
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.stages import (
    STAGE_METADATA,
    STAGE_THUMB,
    STAGE_UPLOAD_CLEANUP,
    STAGE_UPLOAD_VERIFY,
    STAGE_VIDEO,
)
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import trash
from openphotos.storage.errors import InvalidPart, NotFound, StorageError
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ObjectInfo, PartRef
from openphotos.uploads.media import MediaType
from openphotos.uploads.runtime import PartSlot, UploadRuntime

log = logging.getLogger("openphotos.uploads")

# Stages this module enqueues (names in openphotos.jobs.stages). The upload-* stages are handled
# in openphotos.uploads.jobs.
STAGE_VERIFY = STAGE_UPLOAD_VERIFY
STAGE_CLEANUP = STAGE_UPLOAD_CLEANUP

OPEN_STATES = ("created", "uploading", "completing", "verifying")
# A verifying session waits for the queue, not for the client: it does not expire.
EXPIRABLE_STATES = ("created", "uploading", "completing")
CLEANABLE_STATES = ("aborted", "expired", "failed")
CLEANUP_RETRY = timedelta(minutes=5)
PURGE_RETRY = timedelta(seconds=30)
# ``uploads.bucket_layout``
LAYOUT_AS_SENT, LAYOUT_EQUAL = 1, 2
CARRY_POLL_S = 1.0  # how often a waiting part looks for what another process stored
EXPIRY_GRACE = timedelta(minutes=1)

# Advisory lock namespace for one user's session count ("OPUPLD").
_USER_LOCK = "openphotos:uploads:"


def utcnow() -> datetime:
    return datetime.now(UTC)


class UploadError(Exception):
    """A refused upload request: HTTP status, stable code, English message, optional extras."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers
        self.extra = extra or {}


def _key_error(exc: KeyLifecycleError) -> UploadError:
    return UploadError(exc.status, exc.code, exc.message)


def _storage_error(exc: StorageError) -> UploadError:
    # A StorageError's text holds the operation, the HTTP status and the provider's error code
    # (``map_s3_error``), never credentials.
    log.warning("upload storage operation failed: %s: %s", type(exc).__name__, exc)
    if not exc.retryable:
        return UploadError(
            409,
            "bucket_refused",
            "The storage bucket refused this file, and trying again does not change that. The "
            "server log has the provider's error code.",
        )
    return UploadError(
        503,
        "storage_unavailable",
        "The storage bucket did not accept the request; try again.",
        headers={"Retry-After": "5"},
    )


def object_key(object_id: uuid.UUID) -> str:
    """``o/<2 hex>/<object id>``; the prefix comes from the random tail of the UUIDv7 (3.7)."""
    return f"o/{object_id.hex[-2:]}/{object_id}"


def plan_of(upload: Upload) -> PartPlan:
    equal = upload.bucket_layout == LAYOUT_EQUAL
    return PartPlan(upload.bytes, upload.part_size, equal_parts=equal)


def expect_of(upload: Upload) -> Expect:
    return Expect(
        Role.ORIGINAL, upload.library_id, upload.object_id, upload.library_key_version,
        KekKind.LIBRARY,
    )  # fmt: skip


async def library_kek(keyring: Keyring, db: AsyncSession, upload: Upload) -> Kek:
    try:
        return await keyring.library_kek(
            SqlKeyRepository(db), upload.library_id, upload.library_key_version
        )
    except KeyLifecycleError as exc:
        raise _key_error(exc) from None


async def _active_kek(keyring: Keyring, db: AsyncSession, library_id: uuid.UUID) -> Kek:
    """The key that new files of the library are encrypted with."""
    try:
        return await keyring.library_kek(SqlKeyRepository(db), library_id)
    except KeyLifecycleError as exc:
        raise _key_error(exc) from None


async def confirm_key_copy(
    keyring: Keyring, db: AsyncSession, store: ObjectStore, library_id: uuid.UUID, version: int
) -> None:
    """Refuse (503, worth retrying) unless the bucket holds a copy of this library key, writing it
    first if it is missing. Without one, a lost database would take the photo with it. Ends the
    transaction."""
    try:
        master, instance_id = keyring.require_master()
        await keyring.copies.ensure(
            master,
            instance_id,
            SqlKeyRepository(db),
            store,
            library_id=library_id,
            version=version,
        )
    except KeyLifecycleError as exc:
        log.error("upload refused: no copy of the library key in the bucket (%s)", exc.code)
        raise UploadError(503, exc.code, exc.message, headers={"Retry-After": "30"}) from None
    except StorageError as exc:
        log.warning("upload refused: could not confirm the key copy: %s", type(exc).__name__)
        raise UploadError(
            503,
            "key_copy_unavailable",
            "The storage bucket did not confirm this library's key, so nothing was uploaded. "
            "Try again.",
            headers={"Retry-After": "5"},
        ) from None


# --- Lookups ----------------------------------------------------------------------------------


async def library_for(db: AsyncSession, user_id: uuid.UUID) -> uuid.UUID:
    library_id = await db.scalar(
        select(Library.id)
        .where(Library.owner_id == user_id)
        .order_by(Library.created_at, Library.id)
        .limit(1)
    )
    if library_id is None:
        raise UploadError(409, "no_library", "Your account has no library.")
    return library_id


async def find_asset(db: AsyncSession, library_id: uuid.UUID, sha256: str) -> uuid.UUID | None:
    """The library's asset with this content hash. An asset in the trash still counts (the upload
    is a duplicate of it); one marked for purge does not: it is being deleted (OP-031)."""
    return await db.scalar(
        select(Asset.id).where(
            Asset.library_id == library_id,
            Asset.sha256 == sha256,
            Asset.purge_requested_at.is_(None),
        )
    )


@dataclass(frozen=True)
class Existing:
    asset_id: uuid.UUID
    restored: bool  # it was in the trash until now


async def existing_asset(db: AsyncSession, library_id: uuid.UUID, sha256: str) -> Existing | None:
    """``find_asset`` for a file the user is adding: one in the trash comes back out of it, with
    the other file of its pair. Adding a file again means they want it in the library. Does not
    commit."""
    found = await find_asset(db, library_id, sha256)
    if found is None:
        return None
    # Does nothing when it is not in the trash.
    restored = await trash.restore(db, library_id, [found])
    # Look again: the restore may have waited for a purge request that took the file.
    found = await find_asset(db, library_id, sha256)
    return None if found is None else Existing(found, found in restored)


def _being_deleted_error() -> UploadError:
    return UploadError(
        503,
        "asset_being_deleted",
        "This file is still being deleted; try again in a moment.",
        headers={"Retry-After": "15"},
    )


async def being_deleted(db: AsyncSession, library_id: uuid.UUID, sha256: str) -> bool:
    """The file was deleted for good and the purge job has not removed it yet."""
    return bool(
        await db.scalar(
            select(
                exists().where(
                    Asset.library_id == library_id,
                    Asset.sha256 == sha256,
                    Asset.purge_requested_at.is_not(None),
                )
            )
        )
    )


async def known_hashes(
    db: AsyncSession, user_id: uuid.UUID, hashes: Sequence[str]
) -> dict[str, uuid.UUID]:
    """Which of ``hashes`` (lower-case hex) the user's library already has (POST /check). A file
    in the trash is not one of them, so the client goes on to create an upload, which takes it
    out of the trash instead of sending it again."""
    library_id = await library_for(db, user_id)
    rows = await db.execute(
        select(Asset.sha256, Asset.id).where(
            Asset.library_id == library_id,
            Asset.sha256.in_(sorted(set(hashes))),
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
        )
    )
    return {row.sha256: row.id for row in rows}


async def get_upload(
    db: AsyncSession, user_id: uuid.UUID, upload_id: uuid.UUID, *, lock: bool = False
) -> Upload:
    """The user's session. Another user's session is reported as not found."""
    query = select(Upload).where(Upload.id == upload_id, Upload.user_id == user_id)
    if lock:
        query = query.with_for_update()
    upload = (
        await db.execute(query.execution_options(populate_existing=True))
    ).scalar_one_or_none()
    if upload is None:
        raise UploadError(404, "upload_not_found", "No such upload.")
    return upload


async def stored_parts(db: AsyncSession, upload_id: uuid.UUID) -> list[int]:
    rows = await db.scalars(
        select(UploadPart.part_number)
        .where(UploadPart.upload_id == upload_id, UploadPart.etag.is_not(None))
        .order_by(UploadPart.part_number)
    )
    return list(rows)


async def open_uploads(db: AsyncSession, user_id: uuid.UUID, now: datetime) -> list[Upload]:
    rows = await db.scalars(
        select(Upload)
        .where(
            Upload.user_id == user_id,
            Upload.state.in_(OPEN_STATES),
            Upload.expires_at > now,
        )
        .order_by(Upload.created_at.desc())
        .limit(200)
    )
    return list(rows)


def require_uploading(upload: Upload, now: datetime) -> None:
    if upload.state == "uploading" and upload.expires_at > now:
        return
    if upload.state in ("uploading", "expired"):
        raise UploadError(410, "upload_expired", "This upload has expired; start it again.")
    if upload.state == "failed":
        raise UploadError(
            409,
            "upload_failed",
            "This upload was invalidated; start it again with a new upload.",
            extra={"failure": upload.failure},
        )
    raise UploadError(
        409, "upload_not_active", f"This upload is {upload.state}.", extra={"state": upload.state}
    )


# --- Create -----------------------------------------------------------------------------------


@dataclass
class CreateRequest:
    file_name: str
    size: int
    media: MediaType
    sha256: str | None = None
    client_modified_at: datetime | None = None
    hints: dict[str, Any] = field(default_factory=dict)


@dataclass
class CreateResult:
    upload: Upload | None = None
    duplicate_of: uuid.UUID | None = None
    restored: bool = False  # the duplicate was in the trash until now


async def create_upload(
    db: AsyncSession,
    *,
    keyring: Keyring,
    store: ObjectStore,
    settings: Settings,
    user_id: uuid.UUID,
    request: CreateRequest,
    now: datetime | None = None,
) -> CreateResult:
    now = now or utcnow()
    if request.size > settings.upload_max_file_bytes:
        raise UploadError(
            413,
            "file_too_large",
            f"Files can be at most {settings.upload_max_file_bytes} bytes.",
            extra={"maxBytes": settings.upload_max_file_bytes},
        )
    library_id = await library_for(db, user_id)
    if request.sha256 is not None:
        existing = await existing_asset(db, library_id, request.sha256)
        if existing is not None:
            await db.commit()  # it may have come out of the trash
            return CreateResult(duplicate_of=existing.asset_id, restored=existing.restored)
        if await being_deleted(db, library_id, request.sha256):
            # Completing fails while the old row holds the hash: wait before sending it all.
            raise _being_deleted_error()
    kek = await _active_kek(keyring, db, library_id)
    await confirm_key_copy(keyring, db, store, library_id, kek.version)

    # One user's creates run one at a time, so the open-session count is exact.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{_USER_LOCK}{user_id}"},
    )
    open_count = await db.scalar(
        select(func.count())
        .select_from(Upload)
        .where(Upload.user_id == user_id, Upload.state.in_(OPEN_STATES), Upload.expires_at > now)
    )
    if (open_count or 0) >= settings.upload_max_sessions_per_user:
        raise UploadError(
            429,
            "too_many_uploads",
            "Too many uploads are open at once; start this one when another finishes.",
            headers={"Retry-After": "5"},
            extra={"limit": settings.upload_max_sessions_per_user},
        )

    object_id = uuid7()
    key = object_key(object_id)
    plan = PartPlan(request.size, choose_part_size(request.size, settings.upload_part_size_bytes))
    header = new_upload_header(kek, object_id=object_id)
    try:
        multipart_id = await store.create_multipart(key, content_type=CONTENT_TYPE)
    except StorageError as exc:
        raise _storage_error(exc) from None
    expires_at = now + timedelta(hours=settings.upload_session_ttl_hours)
    upload = Upload(
        id=uuid7(),
        library_id=library_id,
        user_id=user_id,
        file_name=request.file_name,
        bytes=request.size,
        received_bytes=0,
        client_modified_at=request.client_modified_at,
        multipart_id=multipart_id,
        state="uploading",
        created_at=now,
        updated_at=now,
        expires_at=expires_at,
        mime=request.media.mime,
        kind=request.media.kind,
        is_raw=request.media.is_raw,
        object_id=object_id,
        object_key=key,
        crypto_header=header,
        library_key_version=kek.version,
        part_size=plan.part_size,
        part_count=plan.part_count,
        # One or two parts satisfy every provider as they are, and need not wait for each other.
        bucket_layout=LAYOUT_EQUAL if plan.part_count > 2 else LAYOUT_AS_SENT,
        declared_sha256=request.sha256,
        capture_hints=request.hints,
    )
    db.add(upload)
    try:
        await db.flush()
        # Expiry runs through the job queue: this job fires when the session expires and sweeps
        # every stale session of the library (openphotos.uploads.jobs).
        await queue.enqueue(
            db,
            library_id=library_id,
            stage=STAGE_CLEANUP,
            payload={"uploadId": str(upload.id)},
            priority=queue.PRIORITY_DERIVED,
            run_after=expires_at + EXPIRY_GRACE,
            now=now,
        )
        await db.commit()
    except BaseException:
        await db.rollback()
        with anyio.CancelScope(shield=True):
            try:
                await store.abort_multipart(key, multipart_id)
            except StorageError:
                log.warning("could not abort the multipart upload of a failed create")
        raise
    return CreateResult(upload=upload)


# --- Parts ------------------------------------------------------------------------------------


class SqlPartLedger:
    """``PartLedger`` on ``upload_parts``: insert first-writer-wins, commit, return the record.

    The session row is read ``FOR SHARE``, so part records serialize with completion, abort
    and invalidation (which lock it ``FOR UPDATE``): no part is recorded for a session that has
    left the ``uploading`` state. The parts of a session do not wait for each other. All this is
    one statement that commits itself: with the database far away, every round trip under a lock
    would be time in which no other part gets on.

    ``db`` must not hold a connection: the statement runs on one of its own.
    """

    def __init__(
        self, db: AsyncSession, upload_id: uuid.UUID, library_id: uuid.UUID, now: datetime
    ) -> None:
        self._db = db
        self._upload_id = upload_id
        self._library_id = library_id
        self._now = now
        self.stored_etag: str | None = None
        self.existed = False

    async def record_once(self, part_number: int, record: PartRecord) -> PartRecord:
        values = {
            "upload_id": self._upload_id,
            "part_number": part_number,
            "library_id": self._library_id,
            "sha256": record.sha256,
            "bytes": record.size,
            "now": self._now,
        }
        async with autocommit_session(engine_of(self._db)) as db:
            row = (await db.execute(_RECORD_PART, values)).one_or_none()
            if row is None or row.state != "uploading" or row.expires_at <= self._now:
                state = "expired" if row is not None and row.state == "uploading" else None
                stub = Upload(
                    state=state or (row.state if row else "aborted"),
                    expires_at=row.expires_at if row else self._now,
                    failure=row.failure if row else None,
                )
                require_uploading(stub, self._now)
                raise AssertionError("unreachable")  # pragma: no cover
            self.existed = not row.inserted
            if row.inserted:
                return record
            # A statement of its own: the first one does not see a record that was committed
            # while it waited for it.
            stored = (
                await db.execute(
                    select(UploadPart.sha256, UploadPart.plaintext_bytes, UploadPart.etag).where(
                        UploadPart.upload_id == self._upload_id,
                        UploadPart.part_number == part_number,
                    )
                )
            ).one()
        self.stored_etag = stored.etag
        return PartRecord(bytes(stored.sha256), stored.plaintext_bytes)


_RECORD_PART = text("""
WITH session AS (
    SELECT state, expires_at, failure FROM uploads WHERE id = :upload_id FOR SHARE
), inserted AS (
    INSERT INTO upload_parts
        (upload_id, part_number, library_id, sha256, plaintext_bytes, hashed_at)
    SELECT :upload_id, :part_number, :library_id, :sha256, :bytes, :now
    FROM session WHERE state = 'uploading' AND expires_at > :now
    ON CONFLICT (upload_id, part_number) DO NOTHING
    RETURNING part_number
)
SELECT state, expires_at, failure, EXISTS (SELECT FROM inserted) AS inserted FROM session
""")


@dataclass
class PartResult:
    part_number: int
    size: int
    sha256: str
    already_stored: bool


async def read_body(body: AsyncIterator[bytes], expected: int) -> bytes:
    """Exactly ``expected`` bytes from the request stream, refusing a byte more (no trust in the
    header alone). The whole part is held, as the write-ahead hash requires; no more."""
    pieces: list[bytes] = []
    total = 0
    async for piece in body:
        if not piece:
            continue
        total += len(piece)
        if total > expected:
            raise UploadError(413, "part_too_large", f"This part must be exactly {expected} bytes.")
        pieces.append(piece)
    if total != expected:
        raise UploadError(
            400,
            "part_incomplete",
            f"The part ended after {total} of {expected} bytes; send it again.",
        )
    data = b"".join(pieces)
    pieces.clear()
    return data


class MixedCut(Exception):  # noqa: N818
    """A server from before the equal cut took one of this session's parts, during an update."""


async def _stored_carry(db: AsyncSession, upload_id: uuid.UUID, part_number: int) -> bytes | None:
    """``db`` must not hold a connection (``SqlPartLedger``)."""
    async with autocommit_session(engine_of(db)) as own:
        row = (
            await own.execute(
                select(UploadPart.etag, UploadPart.carry).where(
                    UploadPart.upload_id == upload_id, UploadPart.part_number == part_number
                )
            )
        ).one_or_none()
    if row is None or row.etag is None:
        return None
    if row.carry is None:
        raise MixedCut(f"part {part_number} was not cut to the common size")
    return bytes(row.carry)


async def _previous_carry(
    db: AsyncSession, runtime: UploadRuntime, slot: PartSlot, upload_id: uuid.UUID, number: int
) -> bytes:
    """What bucket part ``number`` starts with: the carry of the part before it. That part is
    usually being sent at the same time, so wait for it a little, without the slot: the part this
    one waits for may need it. No part waits before it has published its own carry, so waiting
    parts never wait for each other."""
    carries, before = runtime.carries, number - 1
    carry = carries.get(upload_id, before) or await _stored_carry(db, upload_id, before)
    if carry is None and carries.waiting < runtime.max_waiting:
        slot.release()
        carries.waiting += 1
        try:
            deadline = time.monotonic() + runtime.carry_wait_s
            while carry is None and (left := deadline - time.monotonic()) > 0:
                carry = await carries.wait(upload_id, before, min(left, CARRY_POLL_S))
                carry = carry or await _stored_carry(db, upload_id, before)
            if carry is not None:
                await slot.acquire()
        finally:
            carries.waiting -= 1
    if carry is None:
        raise UploadError(
            503,
            "previous_part_missing",
            f"Part {before} has not arrived yet; send part {number} again after it.",
            headers={"Retry-After": "2"},
            extra={"partNumber": before},
        )
    return carry


async def _lost(
    db: AsyncSession,
    store: ObjectStore,
    runtime: UploadRuntime,
    upload_id: uuid.UUID,
    reason: Exception,
    now: datetime,
) -> UploadError:
    """The bucket can never assemble what this session has sent: cancel it, so that the client
    starts again with a new one. Ends the transaction."""
    log.warning(
        "upload cannot be finished: %s: %s",
        type(reason).__name__,
        reason,
        extra={"upload_id": str(upload_id)},
    )
    await invalidate(db, store, upload_id, "bucket_parts", runtime=runtime)
    upload = await db.get(Upload, upload_id, populate_existing=True)
    if upload is None:
        return UploadError(404, "upload_not_found", "No such upload.")
    try:
        require_uploading(upload, now)
    except UploadError as exc:
        return exc
    return UploadError(409, "upload_not_active", "This upload is no longer active.")


async def put_part(
    db: AsyncSession,
    *,
    runtime: UploadRuntime,
    keyring: Keyring,
    store: ObjectStore,
    user_id: uuid.UUID,
    upload_id: uuid.UUID,
    part_number: int,
    content_length: int | None,
    body: AsyncIterator[bytes],
    now: datetime | None = None,
) -> PartResult:
    now = now or utcnow()
    upload = await get_upload(db, user_id, upload_id)
    require_uploading(upload, now)
    plan = plan_of(upload)
    try:
        expected = plan.part_length(part_number)
    except PartSizeError:
        raise UploadError(
            400,
            "part_number_invalid",
            f"Part numbers run from 1 to {plan.part_count}.",
            extra={"partCount": plan.part_count},
        ) from None
    if content_length is None:
        raise UploadError(411, "length_required", "Send the part with a Content-Length header.")
    if content_length != expected:
        raise UploadError(
            400,
            "part_size_invalid",
            f"Part {part_number} must be exactly {expected} bytes.",
            extra={"expectedBytes": expected},
        )
    kek = await library_kek(keyring, db, upload)
    try:
        sealer = PartSealer(upload.crypto_header, kek, expect_of(upload), plan)
    except (AuthError, FormatError):
        log.error("upload header failed its checks", extra={"upload_id": str(upload_id)})
        raise UploadError(500, "upload_damaged", "This upload's key material is damaged.") from None
    library_id, key, multipart_id = upload.library_id, upload.object_key, upload.multipart_id
    if multipart_id is None:  # pragma: no cover - every uploading session has one
        raise UploadError(500, "upload_damaged", "This upload has no multipart upload.")
    # Release the pooled connection while the body streams in (slow clients, large parts).
    await db.commit()

    async with PartSlot(runtime.parts) as slot:
        data = await read_body(body, expected)
        claim = await anyio.to_thread.run_sync(sealer.claim, part_number, data)
        del data
        ledger = SqlPartLedger(db, upload_id, library_id, now)
        try:
            commitment = await sealer.commit(claim, ledger)
        except PartMismatch:
            await invalidate(db, store, upload_id, "part_mismatch", runtime=runtime)
            raise UploadError(
                409,
                "part_mismatch",
                f"Part {part_number} differs from the bytes received for it before (the file "
                "changed). This upload is cancelled; start a new one.",
                extra={"partNumber": part_number},
            ) from None
        del claim
        record = commitment.record
        await anyio.to_thread.run_sync(
            runtime.hashes.offer, upload_id, part_number, commitment.plaintext
        )
        if ledger.stored_etag is not None:
            return PartResult(part_number, record.size, record.sha256.hex(), True)
        ciphertext = await anyio.to_thread.run_sync(sealer.seal, commitment)
        del commitment
        carry, previous = plan.carry(part_number, ciphertext), b""
        if plan.equal_parts:
            runtime.carries.put(upload_id, part_number, carry)
        if plan.equal_parts and part_number > 1:
            try:
                previous = await _previous_carry(db, runtime, slot, upload_id, part_number)
            except MixedCut as exc:
                raise await _lost(db, store, runtime, upload_id, exc, now) from None
        content = plan.bucket_part(part_number, previous, ciphertext)
        del ciphertext
        try:
            ref = await store.upload_part(key, multipart_id, part_number, content)
        except NotFound as exc:  # the multipart upload is gone (a lifecycle rule, or an abort)
            raise await _lost(db, store, runtime, upload_id, exc, now) from None
        except StorageError as exc:
            raise _storage_error(exc) from None
        size = len(content)
        del content

    await _record_stored(db, upload_id, part_number, ref.etag, size, carry, now)
    return PartResult(part_number, record.size, record.sha256.hex(), False)


async def _record_stored(
    db: AsyncSession,
    upload_id: uuid.UUID,
    part_number: int,
    etag: str,
    ciphertext_bytes: int,
    carry: bytes,
    now: datetime,
) -> None:
    """``db`` must not hold a connection (``SqlPartLedger``)."""
    # Shared, so that the parts of a session do not wait for each other, only for whoever ends it.
    still_open = (
        select(Upload.id)
        .where(Upload.id == upload_id, Upload.state == "uploading")
        .with_for_update(read=True)
        .subquery()
    )
    # Two parts may count at the same time. Whoever stores the last part counts them all, and a
    # count that began before and ends after that must not take any away again.
    counted = (
        select(func.coalesce(func.sum(UploadPart.plaintext_bytes), 0))
        .where(UploadPart.upload_id == upload_id, UploadPart.etag.is_not(None))
        .scalar_subquery()
    )
    async with autocommit_session(engine_of(db)) as own:
        recorded = await own.scalar(
            update(UploadPart)
            .where(UploadPart.upload_id == still_open.c.id, UploadPart.part_number == part_number)
            .values(etag=etag, ciphertext_bytes=ciphertext_bytes, carry=carry, stored_at=now)
            .returning(UploadPart.part_number)
            .execution_options(synchronize_session=False)
        )
        if recorded is not None:
            await own.execute(
                update(Upload)
                .where(Upload.id == upload_id, Upload.state == "uploading")
                .values(
                    updated_at=now, received_bytes=func.greatest(Upload.received_bytes, counted)
                )
                .execution_options(synchronize_session=False)
            )
            return
    # The session left "uploading" meanwhile: nothing is recorded.
    upload = await db.get(Upload, upload_id, populate_existing=True)
    if upload is None:
        raise UploadError(404, "upload_not_found", "No such upload.")
    require_uploading(upload, now)
    raise UploadError(409, "upload_not_active", "This upload is no longer active.")


async def invalidate(
    db: AsyncSession,
    store: ObjectStore,
    upload_id: uuid.UUID,
    failure: str,
    *,
    runtime: UploadRuntime | None = None,
    now: datetime | None = None,
) -> None:
    """Mark an open session failed (it can never be resumed) and remove its bucket state."""
    now = now or utcnow()
    try:
        changed = await db.scalar(
            update(Upload)
            .where(Upload.id == upload_id, Upload.state.in_(OPEN_STATES))
            .values(state="failed", failure=failure, updated_at=now)
            .returning(Upload.id)
        )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if runtime is not None:
        runtime.hashes.forget(upload_id)
    if changed is not None:
        log.warning("upload invalidated", extra={"upload_id": str(upload_id), "failure": failure})
        await clean_up_now(db, store, upload_id, now=now)


# --- Completion -------------------------------------------------------------------------------


@dataclass
class Outcome:
    state: str  # complete, verifying, failed
    asset_id: uuid.UUID | None = None
    duplicate: bool = False
    restored: bool = False  # the duplicate was in the trash until now
    failure: str | None = None
    clean_up: bool = False


def outcome_of(upload: Upload) -> Outcome:
    return Outcome(
        upload.state,
        asset_id=upload.asset_id,
        duplicate=upload.outcome == "duplicate",
        failure=upload.failure,
    )


async def plaintext_sha256(store: ObjectStore, upload: Upload, kek: Kek) -> str:
    """Read the assembled object back, decrypt (which authenticates every chunk) and hash it."""
    opened = OpenedObject(upload.crypto_header, kek, expect_of(upload))
    source = await store.get(upload.object_key)
    digest = hashlib.sha256()
    async for piece in opened.decrypt_stream(source, plaintext_len=upload.bytes):
        digest.update(piece)
    return digest.hexdigest()


async def _head(store: ObjectStore, key: str) -> ObjectInfo | None:
    try:
        return await store.head(key)
    except StorageError as exc:
        raise _storage_error(exc) from None


async def _assemble(
    db: AsyncSession, store: ObjectStore, runtime: UploadRuntime, upload: Upload, now: datetime
) -> None:
    """Complete the multipart upload (unless an earlier, interrupted completion did)."""
    plan = plan_of(upload)
    rows = (
        await db.execute(
            select(
                UploadPart.part_number,
                UploadPart.etag,
                UploadPart.plaintext_bytes,
                UploadPart.ciphertext_bytes,
                UploadPart.carry,
            )
            .where(UploadPart.upload_id == upload.id)
            .order_by(UploadPart.part_number)
        )
    ).all()
    stored = {r.part_number: r for r in rows if r.etag is not None}
    missing = [n for n in range(1, plan.part_count + 1) if n not in stored]
    if missing:
        raise UploadError(
            409,
            "parts_missing",
            f"{len(missing)} part(s) have not been received yet.",
            extra={"missingParts": missing[:100]},
        )
    if sum(r.plaintext_bytes for r in stored.values()) != upload.bytes:  # pragma: no cover
        raise UploadError(409, "size_mismatch", "The parts do not add up to the declared size.")
    if any(r.ciphertext_bytes != plan.bucket_part_length(n) for n, r in stored.items()):
        raise await _lost(db, store, runtime, upload.id, MixedCut("sizes differ"), now)
    try:
        info = await store.head(upload.object_key)
        if info is None:
            if upload.multipart_id is None:  # pragma: no cover
                raise UploadError(500, "upload_damaged", "This upload has no multipart upload.")
            refs = [PartRef(n, str(stored[n].etag)) for n in range(1, plan.part_count + 1)]
            rest = stored[plan.part_count].carry
            if rest:  # the last part sticks out of its bucket part: it gets one more
                refs.append(
                    await store.upload_part(
                        upload.object_key, upload.multipart_id, plan.bucket_part_count, bytes(rest)
                    )
                )
            info = await store.complete_multipart(upload.object_key, upload.multipart_id, refs)
    except NotFound as exc:
        info = await _head(store, upload.object_key)  # assembled, but the answer was lost?
        if info is None:
            raise await _lost(db, store, runtime, upload.id, exc, now) from None
    except InvalidPart as exc:
        if plan.equal_parts or plan.part_count < 3:
            raise _storage_error(exc) from None
        # Sent by a server that did not cut equal parts, to a bucket that insists on them.
        raise await _lost(db, store, runtime, upload.id, exc, now) from None
    except StorageError as exc:
        raise _storage_error(exc) from None
    if info.size != plan.ciphertext_bytes:
        raise UploadError(
            502, "storage_integrity", "The bucket assembled an object of the wrong size."
        )


async def finalize(db: AsyncSession, upload: Upload, sha256: str, *, now: datetime) -> Outcome:
    """Compare, de-duplicate and create the asset, in the caller's transaction (not committed).

    ``upload`` must be locked by the caller and be ``uploading`` or ``verifying``. Raises 503
    ``asset_being_deleted``, to be tried again, while a purge of the same file is not done.
    """
    upload.sha256 = sha256
    upload.updated_at = now
    if upload.declared_sha256 is not None and upload.declared_sha256 != sha256:
        upload.state, upload.failure = "failed", "hash_mismatch"
        return Outcome("failed", failure="hash_mismatch", clean_up=True)
    asset_id = await db.scalar(
        pg_insert(Asset)
        .values(
            id=uuid7(),
            library_id=upload.library_id,
            sha256=sha256,
            file_name=upload.file_name,
            mime=upload.mime,
            kind=upload.kind,
            is_raw=upload.is_raw,
            bytes=upload.bytes,
            uploaded_at=now,
            uploaded_by=upload.user_id,
        )
        .on_conflict_do_nothing(index_elements=["library_id", "sha256"])
        .returning(Asset.id)
    )
    if asset_id is None:  # the library has the file
        existing = await existing_asset(db, upload.library_id, sha256)
        if existing is None:  # ... and is deleting it for good (OP-031)
            # Everything was sent, and for a long video that took hours: the session stays as it
            # is, and completing it again after the purge works.
            raise _being_deleted_error()
        upload.state, upload.outcome = "complete", "duplicate"
        upload.asset_id, upload.completed_at = existing.asset_id, now
        return Outcome(
            "complete",
            asset_id=existing.asset_id,
            duplicate=True,
            restored=existing.restored,
            clean_up=True,
        )

    plan = plan_of(upload)
    db.add(
        StoredObject(
            id=upload.object_id,
            library_id=upload.library_id,
            asset_id=asset_id,
            role=Role.ORIGINAL.label,
            key=upload.object_key,
            bytes=plan.ciphertext_bytes,
            crypto_header=upload.crypto_header,
            plaintext_bytes=upload.bytes,
            library_key_version=upload.library_key_version,
            format_version=1,
        )
    )
    await enqueue_pipeline(db, upload, asset_id, now=now)
    upload.state, upload.outcome = "complete", "created"
    upload.asset_id, upload.completed_at, upload.cleaned_at = asset_id, now, now
    return Outcome("complete", asset_id=asset_id)


async def enqueue_pipeline(
    db: AsyncSession, upload: Upload, asset_id: uuid.UUID, *, now: datetime
) -> None:
    """The first stages for a new asset (03-architecture.md 9.2 and 9.5). Capture time stays
    unknown until ``metadata`` has run. Its payload carries the file's last-modified time from
    the client (``client_modified_at``, ISO 8601, a fallback in the date chain) and the client's
    other hints."""
    metadata: dict[str, Any] = {"hints": dict(upload.capture_hints or {})}
    if upload.client_modified_at is not None:
        metadata["client_modified_at"] = upload.client_modified_at.isoformat()
    stages: list[tuple[str, int, dict[str, Any]]] = [
        (STAGE_METADATA, queue.PRIORITY_FRESH, metadata),
        # libvips, LibRaw for RAW and an ffmpeg poster frame for video (9.2).
        (STAGE_THUMB, queue.PRIORITY_FRESH, {"raw": upload.is_raw, "kind": upload.kind}),
    ]
    if upload.kind == "video":
        stages.append((STAGE_VIDEO, queue.PRIORITY_VIDEO, {}))
    for stage, priority, payload in stages:
        await queue.enqueue(
            db,
            library_id=upload.library_id,
            asset_id=asset_id,
            stage=stage,
            payload=payload,
            priority=priority,
            now=now,
        )


async def _queue_verify(
    db: AsyncSession,
    library_id: uuid.UUID,
    upload_id: uuid.UUID,
    *,
    now: datetime,
    run_after: datetime | None = None,
) -> None:
    await queue.enqueue(
        db,
        library_id=library_id,
        stage=STAGE_VERIFY,
        payload={"uploadId": str(upload_id)},
        priority=queue.PRIORITY_FRESH,
        run_after=run_after,
        now=now,
    )


async def _verify_queued(db: AsyncSession, upload: Upload) -> bool:
    return bool(
        await db.scalar(
            select(
                exists().where(
                    Job.library_id == upload.library_id,
                    Job.stage == STAGE_VERIFY,
                    Job.status.in_(("queued", "running")),
                    Job.payload["uploadId"].astext == str(upload.id),
                )
            )
        )
    )


async def complete_upload(
    db: AsyncSession,
    *,
    runtime: UploadRuntime,
    keyring: Keyring,
    store: ObjectStore,
    settings: Settings,
    user_id: uuid.UUID,
    upload_id: uuid.UUID,
    now: datetime | None = None,
) -> Outcome:
    now = now or utcnow()
    upload = await get_upload(db, user_id, upload_id)
    if upload.state == "uploading":  # the session may be older than the bucket connection
        await confirm_key_copy(keyring, db, store, upload.library_id, upload.library_key_version)
    try:
        upload = await get_upload(db, user_id, upload_id, lock=True)
        if upload.state == "verifying" and not await _verify_queued(db, upload):
            # The job ran out of tries. The file is in the bucket: check it again.
            await _queue_verify(db, upload.library_id, upload_id, now=now)
            await db.commit()
            return Outcome("verifying")
        if upload.state in ("complete", "verifying"):
            outcome = outcome_of(upload)
            await db.rollback()
            return outcome
        require_uploading(upload, now)
        await _assemble(db, store, runtime, upload, now)
        kek = await library_kek(keyring, db, upload)
        digest = runtime.hashes.digest(upload_id, upload.part_count)
        if digest is None and upload.bytes <= settings.upload_inline_verify_max_bytes:
            try:
                digest = await plaintext_sha256(store, upload, kek)
            except (AuthError, FormatError):
                upload.state, upload.failure, upload.updated_at = "failed", "integrity", now
                await db.commit()
                await clean_up_now(db, store, upload_id, now=now)
                raise UploadError(
                    502,
                    "upload_damaged",
                    "The assembled object failed authentication; start the upload again.",
                ) from None
            except StorageError as exc:
                raise _storage_error(exc) from None
        if digest is None:
            upload.state, upload.updated_at = "verifying", now
            await _queue_verify(db, upload.library_id, upload_id, now=now)
            await db.commit()
            return Outcome("verifying")
        outcome = await finalize(db, upload, digest, now=now)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    runtime.hashes.forget(upload_id)
    if outcome.clean_up:
        await clean_up_now(db, store, upload_id, now=now)
    return outcome


# --- A whole file in one request ---------------------------------------------------------------


@dataclass
class _Ready:
    """What ``store_file`` has to know before it stores anything."""

    library_id: uuid.UUID
    kek: Kek
    existing: Existing | None = None


async def _ready(
    db: AsyncSession, keyring: Keyring, store: ObjectStore, user_id: uuid.UUID, sha256: str
) -> _Ready:
    library_id = await library_for(db, user_id)
    kek = await _active_kek(keyring, db, library_id)
    known = (
        await db.execute(
            select(Asset.purge_requested_at).where(
                Asset.library_id == library_id, Asset.sha256 == sha256
            )
        )
    ).one_or_none()
    if known is not None:
        if known.purge_requested_at is not None:
            raise _being_deleted_error()
        existing = await existing_asset(db, library_id, sha256)
        await db.commit()  # it may have come out of the trash
        return _Ready(library_id, kek, existing)
    await db.commit()  # hold no connection while the file comes in
    await confirm_key_copy(keyring, db, store, library_id, kek.version)
    return _Ready(library_id, kek)


def _hex_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def store_file(
    db: AsyncSession,
    *,
    runtime: UploadRuntime,
    keyring: Keyring,
    store: ObjectStore,
    settings: Settings,
    user_id: uuid.UUID,
    request: CreateRequest,
    content_length: int | None,
    body: AsyncIterator[bytes],
    now: datetime | None = None,
) -> Outcome:
    """A file that is no larger than one part, without a session: it is checked, encrypted under
    a key of its own, stored and turned into an asset by one request.

    A session costs a small file four requests and some fifty trips to the database, which may be
    far away; this costs one and about a dozen, half of them while the bytes come in. There is
    nothing to resume. A request that failed is sent again as a whole and encrypted with a new
    key, so no key ever encrypts two versions of the file. An object left by a crash between the
    bucket and the database has no row; it stays, and the orphan sweep reports it.
    """
    now = now or utcnow()
    sha256 = request.sha256
    if sha256 is None:
        raise UploadError(400, "hash_required", "A file sent in one request needs its SHA-256.")
    limit = min(settings.upload_part_size_bytes, settings.upload_max_file_bytes)
    if request.size > limit:
        raise UploadError(
            413,
            "too_large_for_one_request",
            f"Files over {limit} bytes need an upload session.",
            extra={"maxBytes": limit},
        )
    if content_length is None:
        raise UploadError(411, "length_required", "Send the file with a Content-Length header.")
    if content_length != request.size:
        raise UploadError(
            400,
            "part_size_invalid",
            f"The body must be exactly {request.size} bytes.",
            extra={"expectedBytes": request.size},
        )

    async with PartSlot(runtime.parts):
        reading = asyncio.create_task(read_body(body, request.size))
        try:
            ready = await _ready(db, keyring, store, user_id, sha256)
            data = await reading
        finally:
            reading.cancel()
            await asyncio.gather(reading, return_exceptions=True)
        if ready.existing is not None:
            return Outcome(
                "complete",
                asset_id=ready.existing.asset_id,
                duplicate=True,
                restored=ready.existing.restored,
            )
        digest = await anyio.to_thread.run_sync(_hex_sha256, data)
        if digest != sha256:
            return Outcome("failed", failure="hash_mismatch")
        object_id = uuid7()
        key = object_key(object_id)
        try:
            stored = await EncryptedStore(store).put(
                key,
                data,
                kek=ready.kek,
                role=Role.ORIGINAL,
                object_id=object_id,
                size=request.size,
            )
        except StorageError as exc:
            raise _storage_error(exc) from None
        del data

    # ``finalize`` works on an upload; this one is never saved.
    upload = Upload(
        library_id=ready.library_id,
        user_id=user_id,
        file_name=request.file_name,
        bytes=request.size,
        client_modified_at=request.client_modified_at,
        state="uploading",
        mime=request.media.mime,
        kind=request.media.kind,
        is_raw=request.media.is_raw,
        object_id=object_id,
        object_key=key,
        crypto_header=stored.header,
        library_key_version=ready.kek.version,
        part_size=settings.upload_part_size_bytes,  # the file is its first and only part
        part_count=1,
        bucket_layout=LAYOUT_AS_SENT,
        declared_sha256=sha256,
        capture_hints=request.hints,
    )
    try:
        outcome = await finalize(db, upload, digest, now=now)
        await db.commit()
    except BaseException:
        await db.rollback()
        # The commit may have gone through although its answer was lost: look before deleting.
        with anyio.CancelScope(shield=True):
            await _drop_unused(db, store, key)
        raise
    if outcome.clean_up:
        await _drop_unused(db, store, key)
    return outcome


async def _drop_unused(db: AsyncSession, store: ObjectStore, key: str) -> None:
    """Remove an object that this request stored and that did not become an asset. If that fails,
    it stays: the orphan sweep only reports originals."""
    try:
        if not await _referenced(db, key):
            await store.delete([key])
        await db.rollback()
    except Exception as exc:
        log.warning("left an unused object in the bucket: %s", type(exc).__name__)


# --- Abort, cleanup, expiry -------------------------------------------------------------------


async def abort_upload(
    db: AsyncSession,
    *,
    runtime: UploadRuntime,
    store: ObjectStore,
    user_id: uuid.UUID,
    upload_id: uuid.UUID,
    now: datetime | None = None,
) -> None:
    now = now or utcnow()
    try:
        upload = await get_upload(db, user_id, upload_id, lock=True)
        if upload.state == "complete":
            raise UploadError(409, "upload_complete", "This upload has already completed.")
        if upload.state in OPEN_STATES:
            upload.state, upload.updated_at = "aborted", now
        cleaned = upload.cleaned_at is not None
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    runtime.hashes.forget(upload_id)
    if not cleaned:
        await clean_up_now(db, store, upload_id, now=now)


async def _referenced(db: AsyncSession, key: str) -> bool:
    return bool(await db.scalar(select(exists().where(StoredObject.key == key))))


async def _is_useless(db: AsyncSession, store: ObjectStore, upload: Upload) -> bool:
    """Whether the server has read the assembled file, and it is damaged, not what the client
    announced, or a second copy of a file that is in the bucket."""
    if upload.state == "failed":
        return upload.failure in ("hash_mismatch", "integrity")
    if upload.state != "complete" or upload.outcome != "duplicate":
        return False
    first = await db.scalar(
        select(StoredObject.key).where(
            StoredObject.asset_id == upload.asset_id, StoredObject.role == Role.ORIGINAL.label
        )
    )
    return first is not None and await store.exists(first)


async def clean_bucket(db: AsyncSession, store: ObjectStore, upload: Upload) -> None:
    """Abort the multipart upload, and delete the assembled object if it is of no use.

    Both are idempotent, so this can run again after a crash or a failed attempt. A session that
    was aborted or has expired normally has no assembled object. If it has one, the server crashed
    between the bucket and the database, or the database is an older copy and the upload was
    completed since. Then it is a photo, perhaps the only copy: it stays, whatever the session
    says, and the orphan sweep reports it.
    """
    if upload.state == "complete" and upload.outcome != "duplicate":
        return
    if upload.multipart_id is not None:
        await store.abort_multipart(upload.object_key, upload.multipart_id)
    key = upload.object_key
    if await _referenced(db, key):
        return
    if await _is_useless(db, store, upload):
        await store.delete([key])
    elif await store.exists(key):
        log.warning(
            "kept a finished file that no photo uses",
            extra={"upload_id": str(upload.id), "state": upload.state},
        )


async def clean_up_now(
    db: AsyncSession, store: ObjectStore, upload_id: uuid.UUID, *, now: datetime
) -> None:
    """After the state change is committed: remove the bucket leftovers, or queue a retry."""
    try:
        upload = await db.get(Upload, upload_id, populate_existing=True)
        if upload is None or upload.cleaned_at is not None:
            await db.rollback()
            return
        try:
            await clean_bucket(db, store, upload)
        except StorageError as exc:
            log.warning(
                "upload cleanup failed; queued a retry (%s)",
                type(exc).__name__,
                extra={"upload_id": str(upload_id)},
            )
            await queue.enqueue(
                db,
                library_id=upload.library_id,
                stage=STAGE_CLEANUP,
                payload={"uploadId": str(upload_id)},
                priority=queue.PRIORITY_DERIVED,
                run_after=now + CLEANUP_RETRY,
                now=now,
            )
        else:
            upload.cleaned_at = now
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


@dataclass
class SweepResult:
    expired: int = 0
    cleaned: int = 0
    failed: int = 0


async def sweep(
    db: AsyncSession,
    store: ObjectStore,
    library_id: uuid.UUID,
    *,
    now: datetime | None = None,
    limit: int = 200,
) -> SweepResult:
    """Expire the library's stale sessions and remove the bucket leftovers of finished ones.

    Commits after each step, so progress survives a failure part way through.
    """
    now = now or utcnow()
    result = SweepResult()
    try:
        expired = await db.scalars(
            update(Upload)
            .where(
                Upload.library_id == library_id,
                Upload.state.in_(EXPIRABLE_STATES),
                Upload.expires_at <= now,
            )
            .values(state="expired", updated_at=now)
            .returning(Upload.id)
        )
        result.expired = len(list(expired))
        await db.commit()
        pending = list(
            await db.scalars(
                select(Upload)
                .where(
                    Upload.library_id == library_id,
                    Upload.cleaned_at.is_(None),
                    (Upload.state.in_(CLEANABLE_STATES))
                    | ((Upload.state == "complete") & (Upload.outcome == "duplicate")),
                )
                .order_by(Upload.updated_at)
                .limit(limit)
                .execution_options(populate_existing=True)
            )
        )
        for upload in pending:
            try:
                await clean_bucket(db, store, upload)
            except StorageError as exc:
                log.warning("upload cleanup failed (%s)", type(exc).__name__)
                result.failed += 1
                continue
            upload.cleaned_at = now
            await db.commit()
            result.cleaned += 1
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return result


async def verify(
    db: AsyncSession,
    *,
    keyring: Keyring,
    store: ObjectStore,
    upload_id: uuid.UUID,
    now: datetime | None = None,
) -> Outcome | None:
    """The ``upload-verify`` stage: hash a ``verifying`` session by reading it back, then
    finalize it like an inline completion. ``None`` when there is nothing to do.

    Commits; a duplicate or failed outcome queues an ``upload-cleanup`` job in the same
    transaction (the job removes the object once the outcome is committed).
    """
    now = now or utcnow()
    upload = await db.get(Upload, upload_id, populate_existing=True)
    if upload is None or upload.state != "verifying":
        await db.rollback()
        return None
    kek = await library_kek(keyring, db, upload)
    await db.commit()  # no transaction stays open during the read-back
    failure = None
    try:
        # Set when an earlier run read the object and had to wait for a purge.
        digest: str | None = upload.sha256 or await plaintext_sha256(store, upload, kek)
    except (AuthError, FormatError):
        digest, failure = None, "integrity"
    try:
        locked = (
            await db.execute(
                select(Upload)
                .where(Upload.id == upload_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if locked is None or locked.state != "verifying":
            await db.rollback()
            return None
        if digest is None:
            locked.state, locked.failure, locked.updated_at = "failed", failure, now
            outcome = Outcome("failed", failure=failure, clean_up=True)
        else:
            outcome = await finalize(db, locked, digest, now=now)
        if outcome.clean_up:
            await queue.enqueue(
                db,
                library_id=locked.library_id,
                stage=STAGE_CLEANUP,
                payload={"uploadId": str(upload_id)},
                priority=queue.PRIORITY_DERIVED,
                now=now,
            )
        await db.commit()
    except UploadError as exc:
        await db.rollback()
        if exc.code != "asset_being_deleted" or digest is None:
            raise
        await _verify_later(db, upload_id, digest, now)
        return None
    except BaseException:
        await db.rollback()
        raise
    return outcome


async def _verify_later(db: AsyncSession, upload_id: uuid.UUID, digest: str, now: datetime) -> None:
    """The purge of the same file has not finished: keep the hash, so that the object is not read
    again, and look again soon."""
    try:
        library_id = await db.scalar(
            update(Upload)
            .where(Upload.id == upload_id, Upload.state == "verifying")
            .values(sha256=digest, updated_at=now)
            .returning(Upload.library_id)
        )
        if library_id is not None:
            await _queue_verify(db, library_id, upload_id, now=now, run_after=now + PURGE_RETRY)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
