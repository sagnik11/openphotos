"""``/api/uploads``: resumable, encrypted uploads with de-duplication (OP-023).

The client contract is in server/README.md, "Uploads". Every route needs a signed-in user
(``current_principal``; only ``user.id`` and ``user.display_name`` are used, so the routes do
not depend on how sessions are implemented; the user's library is created on first use) and
finished key setup (``require_keys_ready``: 409 ``setup_incomplete``).
Sessions belong to the user who created them; anyone else gets 404.
"""

import base64
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response
from pydantic import AfterValidator, Field, StringConstraints
from starlette.requests import ClientDisconnect

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready, require_store
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, CurrentPrincipal, Db, reads_only
from openphotos.auth.library import ensure_library
from openphotos.crypto.upload import MAX_PARTS
from openphotos.db.models import Upload
from openphotos.keys.errors import KeyLifecycleError
from openphotos.storage.protocol import ObjectStore
from openphotos.uploads import service
from openphotos.uploads.media import BadFileName, UnsupportedMedia, classify, clean_file_name
from openphotos.uploads.runtime import UploadRuntime
from openphotos.uploads.service import UploadError

router = APIRouter(
    prefix="/uploads",
    tags=["uploads"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 409, 503),
)

#: Carries what ``POST /uploads`` takes as its body when the body is the file itself.
FILE_INFO_HEADER = "X-OpenPhotos-File"

Sha256Hex = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-fA-F]{64}$"), AfterValidator(str.lower)
]


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _http(exc: UploadError) -> HTTPException:
    detail: dict[str, Any] = {"code": exc.code, "message": exc.message, **exc.extra}
    return HTTPException(status_code=exc.status, detail=detail, headers=exc.headers)


# --- Dependencies -----------------------------------------------------------------------------


async def current_user_id(principal: CurrentPrincipal, request: Request, db: Db) -> uuid.UUID:
    """The signed-in user's id, read once: later commits must not lazy-load the user row.

    Also makes sure the user has a library: the auth service creates users only, and this
    server creates each library (with its key) on the user's first request that needs it.
    """
    user_id, display_name = principal.user.id, principal.user.display_name
    if principal.library_id is not None:
        return user_id
    # In a session of its own: this writes, and ``Db`` may be one that only reads. ``Db`` gives its
    # connection back first (nothing was written): waiting for a second one while holding the first
    # could take for ever.
    await db.commit()
    try:
        async with request.app.state.sessionmaker() as writer:
            await ensure_library(
                writer, request.app.state.keyring, user_id=user_id, display_name=display_name
            )
    except KeyLifecycleError as exc:
        raise api_error(503, exc.code, exc.message) from None
    return user_id


UserId = Annotated[uuid.UUID, Depends(current_user_id)]


def get_runtime(request: Request) -> UploadRuntime:
    state = request.app.state
    runtime = getattr(state, "uploads", None)
    if runtime is None:
        runtime = state.uploads = UploadRuntime(state.settings)
    return runtime


Runtime = Annotated[UploadRuntime, Depends(get_runtime)]


Store = Annotated[ObjectStore, Depends(require_store)]


def rate_limit(action: str) -> Callable[..., Awaitable[None]]:
    async def dependency(user_id: UserId, runtime: Runtime, settings: AppSettings) -> None:
        per_minute = (
            settings.upload_rate_parts_per_minute
            if action == "parts"
            else settings.upload_rate_create_per_minute
        )
        wait = runtime.limiter.take(action, user_id, per_minute)
        if wait > 0:
            raise HTTPException(
                429,
                detail={"code": "rate_limited", "message": "Too many requests; slow down."},
                headers={"Retry-After": str(max(1, round(wait)))},
            )

    return dependency


# --- Bodies -----------------------------------------------------------------------------------


class CaptureHints(RequestModel):
    """What the client knows about the file that the bytes may not say. Hints only: the
    ``metadata`` stage decides the capture time and keeps these as a fallback."""

    relative_path: Annotated[str, StringConstraints(max_length=1024)] | None = Field(
        default=None, description="Folder path within a dropped folder, for import"
    )
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)
    taken_at: datetime | None = Field(
        default=None, description="A capture time the client inferred (for example a file name)"
    )


class CreateUploadRequest(RequestModel):
    file_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    size: int = Field(ge=1, description="Plaintext size in bytes")
    mime: Annotated[str, StringConstraints(max_length=255)] | None = None
    sha256: Sha256Hex | None = Field(
        default=None,
        description="SHA-256 of the whole file, hex. Strongly recommended: a known file is "
        "skipped without uploading, and completion checks the server's hash against it.",
    )
    last_modified: datetime | None = Field(
        default=None,
        description="The file's last-modified time (ISO 8601, or Unix time in ms as File."
        "lastModified gives it); a fallback for the capture date. No zone means UTC.",
    )
    hints: CaptureHints | None = None


class UploadOut(ApiModel):
    id: uuid.UUID
    state: str
    file_name: str
    size: int
    mime: str
    kind: str
    is_raw: bool
    part_size: int = Field(description="Every part but the last has exactly this many bytes")
    part_count: int
    received_parts: list[int] = Field(description="Part numbers stored so far, ascending")
    received_bytes: int
    created_at: datetime
    expires_at: datetime
    asset_id: uuid.UUID | None
    duplicate: bool
    failure: str | None


class CreateUploadOut(ApiModel):
    duplicate: bool = Field(description="The library already has this file; nothing to upload")
    restored: bool = Field(default=False, description="The duplicate was in the trash until now")
    asset_id: uuid.UUID | None
    upload: UploadOut | None


class PartOut(ApiModel):
    part_number: int
    size: int = Field(description="Plaintext bytes stored for this part")
    sha256: str
    already_stored: bool = Field(description="An identical re-send; nothing was written again")


class CompleteOut(ApiModel):
    state: str = Field(description="complete, or verifying while the server hashes the file")
    asset_id: uuid.UUID | None
    duplicate: bool
    restored: bool = Field(default=False, description="The duplicate was in the trash until now")


class CheckRequest(RequestModel):
    sha256: list[Sha256Hex] = Field(min_length=1, max_length=1000)


class CheckOut(ApiModel):
    known: dict[str, uuid.UUID] = Field(description="Hashes already in your library -> asset id")


def _create_request(body: CreateUploadRequest) -> service.CreateRequest:
    try:
        name = clean_file_name(body.file_name)
        media = classify(name, body.mime)
    except BadFileName as exc:
        raise _http(UploadError(400, "file_name_invalid", str(exc))) from None
    except UnsupportedMedia as exc:
        raise _http(UploadError(415, "unsupported_media_type", str(exc))) from None
    return service.CreateRequest(
        file_name=name,
        size=body.size,
        media=media,
        sha256=body.sha256,
        client_modified_at=_aware(body.last_modified),
        hints=body.hints.model_dump(mode="json", by_alias=True, exclude_none=True)
        if body.hints
        else {},
    )


def _content_length(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    try:
        return None if raw is None else int(raw)
    except ValueError:
        raise _http(UploadError(400, "length_invalid", "Bad Content-Length header.")) from None


def _out(upload: Upload, parts: list[int]) -> UploadOut:
    return UploadOut(
        id=upload.id,
        state=upload.state,
        file_name=upload.file_name,
        size=upload.bytes,
        mime=upload.mime,
        kind=upload.kind,
        is_raw=upload.is_raw,
        part_size=upload.part_size,
        part_count=upload.part_count,
        received_parts=parts,
        received_bytes=upload.received_bytes,
        created_at=upload.created_at,
        expires_at=upload.expires_at,
        asset_id=upload.asset_id,
        duplicate=upload.outcome == "duplicate",
        failure=upload.failure,
    )


# --- Routes -----------------------------------------------------------------------------------


@router.post(
    "",
    status_code=201,
    responses=error_responses(400, 413, 415, 429, 503),
    dependencies=[Depends(rate_limit("create"))],
)
async def create_upload(
    body: CreateUploadRequest,
    user_id: UserId,
    db: Db,
    request: Request,
    response: Response,
    store: Store,
    settings: AppSettings,
) -> CreateUploadOut:
    """Start a session, or report that the library already has the file (``duplicate``, 200)."""
    try:
        result = await service.create_upload(
            db,
            keyring=request.app.state.keyring,
            store=store,
            settings=settings,
            user_id=user_id,
            request=_create_request(body),
        )
    except UploadError as exc:
        raise _http(exc) from None
    if result.upload is None:
        response.status_code = 200
        return CreateUploadOut(
            duplicate=True, restored=result.restored, asset_id=result.duplicate_of, upload=None
        )
    return CreateUploadOut(duplicate=False, asset_id=None, upload=_out(result.upload, []))


def _file_info(raw: str | None) -> CreateUploadRequest:
    try:
        return CreateUploadRequest.model_validate_json(base64.b64decode(raw or "", validate=True))
    except ValueError:  # bad base64, bad JSON or a bad field
        raise _http(
            UploadError(400, "file_info_invalid", f"The {FILE_INFO_HEADER} header is not valid.")
        ) from None


@router.put(
    "/file",
    responses=error_responses(400, 411, 413, 415, 429, 502, 503),
    dependencies=[Depends(rate_limit("create"))],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_file(
    user_id: UserId,
    db: Db,
    request: Request,
    runtime: Runtime,
    store: Store,
    settings: AppSettings,
    info: Annotated[
        str | None,
        Header(alias=FILE_INFO_HEADER, description="Base64 of the JSON that creates a session"),
    ] = None,
) -> CompleteOut:
    """Store a file no larger than one part, without a session. The body is the raw file; what
    ``POST /uploads`` takes (with ``sha256``) comes in the ``X-OpenPhotos-File`` header.

    413 ``too_large_for_one_request`` means the file needs a session. Safe to repeat: a file that
    is already stored is a duplicate."""
    body = _file_info(info)
    try:
        outcome = await service.store_file(
            db,
            runtime=runtime,
            keyring=request.app.state.keyring,
            store=store,
            settings=settings,
            user_id=user_id,
            request=_create_request(body),
            content_length=_content_length(request),
            body=_body(request),
        )
    except UploadError as exc:
        raise _http(exc) from None
    return _complete_out(outcome)


@router.post("/check", responses=error_responses(429), dependencies=[Depends(rate_limit("create"))])
async def check_known(body: CheckRequest, user_id: UserId, db: Db) -> CheckOut:
    """Which of these SHA-256 hashes your library already has, so the client can skip them."""
    try:
        return CheckOut(known=await service.known_hashes(db, user_id, body.sha256))
    except UploadError as exc:
        raise _http(exc) from None


@router.get("")
@reads_only
async def list_uploads(user_id: UserId, db: Db) -> list[UploadOut]:
    """Your open sessions, newest first, to resume after a reload."""
    uploads = await service.open_uploads(db, user_id, service.utcnow())
    return [_out(u, await service.stored_parts(db, u.id)) for u in uploads]


@router.get("/{upload_id}", responses=error_responses(404))
async def upload_status(upload_id: uuid.UUID, user_id: UserId, db: Db) -> UploadOut:
    """State, received parts and bytes: everything needed to resume or redraw progress."""
    try:
        upload = await service.get_upload(db, user_id, upload_id)
    except UploadError as exc:
        raise _http(exc) from None
    return _out(upload, await service.stored_parts(db, upload_id))


async def _body(request: Request) -> AsyncIterator[bytes]:
    try:
        async for piece in request.stream():
            yield piece
    except ClientDisconnect:
        raise UploadError(400, "part_incomplete", "The connection closed mid-part.") from None


@router.put(
    "/{upload_id}/parts/{part_number}",
    responses=error_responses(400, 404, 410, 411, 413, 429, 503),
    dependencies=[Depends(rate_limit("parts"))],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def put_part(
    upload_id: uuid.UUID,
    part_number: Annotated[int, Path(ge=1, le=MAX_PARTS)],
    user_id: UserId,
    db: Db,
    request: Request,
    runtime: Runtime,
    store: Store,
) -> PartOut:
    """Send part ``part_number`` (1-based) as the raw body with an exact ``Content-Length``.

    Parts may be sent in any order and in parallel. Re-sending a stored part with the same bytes
    is a no-op; with different bytes it is refused with 409 ``part_mismatch`` and the session is
    cancelled (encryption design 7.1): start a new session.
    """
    content_length = _content_length(request)
    try:
        result = await service.put_part(
            db,
            runtime=runtime,
            keyring=request.app.state.keyring,
            store=store,
            user_id=user_id,
            upload_id=upload_id,
            part_number=part_number,
            content_length=content_length,
            body=_body(request),
        )
    except UploadError as exc:
        raise _http(exc) from None
    return PartOut(
        part_number=result.part_number,
        size=result.size,
        sha256=result.sha256,
        already_stored=result.already_stored,
    )


@router.post(
    "/{upload_id}/complete",
    responses={
        202: {"model": CompleteOut, "description": "Assembled; the server is hashing it"},
        **error_responses(404, 410, 429, 502, 503),
    },
    dependencies=[Depends(rate_limit("create"))],
)
async def complete_upload(
    upload_id: uuid.UUID,
    user_id: UserId,
    db: Db,
    request: Request,
    response: Response,
    runtime: Runtime,
    store: Store,
    settings: AppSettings,
) -> CompleteOut:
    """Assemble, hash, de-duplicate and create the asset. Safe to repeat.

    ``state: verifying`` (202) means the server is reading the file back to hash it; poll
    ``GET /uploads/{id}`` until it is ``complete`` or ``failed``. Completing it again meanwhile
    starts the check again if it had stopped.
    """
    try:
        outcome = await service.complete_upload(
            db,
            runtime=runtime,
            keyring=request.app.state.keyring,
            store=store,
            settings=settings,
            user_id=user_id,
            upload_id=upload_id,
        )
    except UploadError as exc:
        raise _http(exc) from None
    if outcome.state == "verifying":
        response.status_code = 202
    return _complete_out(outcome)


def _complete_out(outcome: service.Outcome) -> CompleteOut:
    if outcome.state == "failed":
        code = outcome.failure or "upload_failed"
        raise _http(
            UploadError(
                409,
                code,
                "The file's SHA-256 differs from the one declared when the upload started; "
                "nothing was stored."
                if code == "hash_mismatch"
                else "This upload failed; start it again.",
                extra={"failure": outcome.failure},
            )
        )
    return CompleteOut(
        state=outcome.state,
        asset_id=outcome.asset_id,
        duplicate=outcome.duplicate,
        restored=outcome.restored,
    )


@router.delete(
    "/{upload_id}",
    status_code=204,
    responses=error_responses(404),
    dependencies=[Depends(rate_limit("create"))],
)
async def abort_upload(
    upload_id: uuid.UUID, user_id: UserId, db: Db, runtime: Runtime, store: Store
) -> Response:
    """Cancel a session and remove what it stored in the bucket. Idempotent."""
    try:
        await service.abort_upload(
            db, runtime=runtime, store=store, user_id=user_id, upload_id=upload_id
        )
    except UploadError as exc:
        raise _http(exc) from None
    return Response(status_code=204)
