"""Exporting the caller's own photos (OP-064). Contract: server/README.md, "Export".

* ``POST /api/exports/plan``: what an export of everything, an album or a selection holds, cut into
  parts of a given size. Nothing is stored: the answer is all there is to an export.
* ``POST /api/exports/links``: a short-lived link to one of those parts, made and guarded exactly
  like a ZIP download's (``api/downloads.py``): only with this user's session, checked again when
  it is used.
* ``GET /api/exports/{token}``: the part, a ZIP of the originals with their sidecars.
* ``GET /api/exports/{token}/progress``: how far this server got with sending it, for a page that
  gave the link to the browser's download manager.

Only photos of the caller's own library are ever in an export (``openphotos.export.service``).
"""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready, require_store
from openphotos.api.library import Lib, LibraryRef
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Album
from openphotos.export import service
from openphotos.export.progress import State, Transfer, Transfers
from openphotos.export.service import Archive, Labels, Reader, Scope
from openphotos.ids import uuid7
from openphotos.keys.errors import KeyLifecycleError
from openphotos.media.delivery import SECURITY_HEADERS, content_disposition
from openphotos.ml.features import PEOPLE, TEXT, switched_on
from openphotos.sharing import downloads
from openphotos.sharing.zipstream import ZipSizeError, archive_size, stream_zip
from openphotos.storage.errors import StorageError

log = logging.getLogger("openphotos.export")

router = APIRouter(
    prefix="/exports",
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409, 503),
)

MAX_SELECTION = 10_000
MAX_PARTS = 100_000
# About 7 minutes at 20 Mbit/s. One request on Cloudflare is not known to last longer than 15
# (docs/deploy-cloudflare.md section 19), and a part that breaks off starts again.
DEFAULT_PART_BYTES = 1_000_000_000


class ScopeIn(RequestModel):
    """Neither: everything."""

    album_id: uuid.UUID | None = None
    asset_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_SELECTION)] | None = (
        None
    )

    @model_validator(mode="after")
    def _one_scope(self) -> "ScopeIn":
        if self.album_id is not None and self.asset_ids is not None:
            raise ValueError("give albumId or assetIds, not both")
        return self

    def scope(self) -> Scope:
        ids = tuple(dict.fromkeys(self.asset_ids)) if self.asset_ids is not None else None
        return Scope(self.album_id, ids)


class PlanIn(ScopeIn):
    part_bytes: int = Field(default=DEFAULT_PART_BYTES, ge=1_000_000, le=1_000_000_000_000)


class PartOut(ApiModel):
    part: int  # from 1
    first_id: uuid.UUID
    last_id: uuid.UUID
    files: int
    bytes: int = Field(description="The originals; the sidecars add a few KB per photo")


class PlanOut(ApiModel):
    export_id: uuid.UUID
    started: date
    parts: list[PartOut]  # empty when there is nothing to export
    files: int  # a RAW+JPEG pair is two
    bytes: int
    albums: int
    # Photos of other people in this album or selection. They are never in an export.
    left_out: int
    # Own photos the server has no original of: something is wrong with them.
    missing: int


class LinkIn(ScopeIn):
    export_id: uuid.UUID
    started: date
    part: int = Field(ge=1, le=MAX_PARTS)
    parts: int = Field(ge=1, le=MAX_PARTS)
    first_id: uuid.UUID
    last_id: uuid.UUID
    include_people: bool = Field(
        False,
        description="Write the names of the people in each photo into its files: only people the "
        "user has named and not hidden, and none while people is switched off",
    )
    include_text: bool = Field(
        False,
        description="Write the text that was read in each photo into its JSON file. None while "
        "text in photos is switched off",
    )
    leave_out: list[uuid.UUID] = Field(
        default_factory=list,
        max_length=1000,
        description="Photos to go without, because their file in the bucket is damaged",
    )


class LinkOut(ApiModel):
    url: str  # relative: /api/exports/{token}?...
    expires_at: str
    file_name: str
    files: int
    bytes: int  # of the archive, exactly


class PartLabels(RequestModel):
    """The rest of a link: what the archive says about itself (``service.Labels``), and whether the
    names of people and the text in the photos are in it, which are the caller's own."""

    export: uuid.UUID
    started: date
    part: int = Field(ge=1, le=MAX_PARTS)
    parts: int = Field(ge=1, le=MAX_PARTS)
    album: uuid.UUID | None = None
    library: bool = False
    left_out: int = Field(default=0, ge=0, le=1000)
    people: bool = False
    text: bool = False

    def labels(self) -> Labels:
        return Labels(
            export_id=self.export,
            started=self.started,
            part=self.part,
            parts=self.parts,
            album_id=self.album,
            library=self.library,
            left_out=self.left_out,
        )


class ProblemOut(ApiModel):
    asset_id: uuid.UUID
    file_name: str


class ProgressOut(ApiModel):
    state: State
    sent: int
    total: int
    # Where it stopped, when a file could not be read from the bucket.
    problem: ProblemOut | None


def _transfers(request: Request) -> Transfers:
    return request.app.state.exports


def _not_found(what: str) -> Exception:
    return api_error(404, "not_found", what)


async def _own_album(db: AsyncSession, lib: LibraryRef, scope: Scope) -> None:
    """An album shared with the user is not theirs to export: 404 like one that does not exist."""
    if scope.album_id is None:
        return
    found = await db.scalar(
        select(Album.id).where(Album.id == scope.album_id, Album.library_id == lib.library_id)
    )
    if found is None:
        raise _not_found("No such album.")


async def _build(
    request: Request, db: AsyncSession, lib: LibraryRef, ids: list[uuid.UUID], part: PartLabels
) -> Archive:
    keyring = request.app.state.keyring
    people = part.people and lib.people
    if people:
        people = bool(await db.scalar(select(switched_on(PEOPLE, lib.library_id))))
    text = part.text and TEXT.allowed(request.app.state.settings)
    if text:
        text = bool(await db.scalar(select(switched_on(TEXT, lib.library_id))))
    try:
        return await service.build(
            db, keyring, lib.library_id, ids, part.labels(), people=people, text=text
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None


@router.post("/plan", response_model=PlanOut)
async def plan_export(body: PlanIn, lib: Lib, db: Db) -> PlanOut:
    """What an export holds and how it is cut into parts. Reads only the database."""
    scope = body.scope()
    await _own_album(db, lib, scope)
    plan = await service.plan(db, lib.library_id, scope, part_bytes=body.part_bytes)
    return PlanOut(
        export_id=uuid7(),
        started=datetime.now(UTC).date(),
        parts=[
            PartOut(part=n, first_id=p.first, last_id=p.last, files=p.files, bytes=p.bytes)
            for n, p in enumerate(plan.parts, start=1)
        ],
        files=plan.files,
        bytes=plan.bytes,
        albums=plan.albums,
        left_out=plan.left_out,
        missing=plan.missing,
    )


@router.post("/links", response_model=LinkOut, status_code=201)
async def create_export_link(
    body: LinkIn, request: Request, lib: Lib, db: Db, settings: AppSettings
) -> LinkOut:
    """A link to one part of a plan. 409 ``export_changed`` when the part has grown far beyond
    what a plan makes (photos came back from the trash): plan again. 404 when none of its photos
    are left."""
    scope = body.scope()
    await _own_album(db, lib, scope)
    ids = await service.ids_between(db, lib.library_id, scope, body.first_id, body.last_id)
    damaged = set(body.leave_out)
    left_out = len(damaged.intersection(ids))
    ids = [i for i in ids if i not in damaged]
    if not ids:
        raise _not_found("There is nothing left to export in this part.")
    if len(ids) > 2 * service.MAX_PART_FILES:
        raise api_error(409, "export_changed", "The library has changed. Start the export again.")
    rest = PartLabels(
        export=body.export_id,
        started=body.started,
        part=body.part,
        parts=body.parts,
        album=scope.album_id,
        library=scope.kind == "library",
        left_out=left_out,
        people=body.include_people,
        text=body.include_text,
    )
    archive = await _build(request, db, lib, ids, rest)
    size = archive_size(archive.planned.entries)
    token, expires = await downloads.create_link(
        db,
        user_id=lib.user_id,
        album_id=None,
        asset_ids=ids,
        ttl_seconds=settings.download_link_seconds,
    )
    await db.commit()
    _transfers(request).open(lib.user_id, token, size)
    query = urlencode(rest.model_dump(mode="json", by_alias=True, exclude_none=True))
    return LinkOut(
        url=f"/api/exports/{token}?{query}",
        expires_at=expires.isoformat(),
        file_name=archive.name,
        files=archive.photos,
        bytes=size,
    )


async def _tracked(
    body: AsyncIterator[bytes], transfer: Transfer, reader: Reader
) -> AsyncIterator[bytes]:
    """Passes the archive on and notes how far it got. A failure resets the connection, so that
    no browser takes a broken archive for a whole one."""
    transfer.state = "sending"
    try:
        async for chunk in body:
            yield chunk
            transfer.sent += len(chunk)
        transfer.state = "sent"
    except (StorageError, CryptoError, ZipSizeError) as exc:
        transfer.problem = reader.at
        log.error("export stopped: %s", type(exc).__name__)
        raise
    finally:
        if transfer.state != "sent":
            transfer.state = "stopped"
        close = getattr(body, "aclose", None)
        if close is not None:
            await close()


_ZIP: dict[int | str, dict[str, Any]] = {
    200: {"description": "The ZIP archive", "content": {"application/zip": {}}}
}


@router.get("/{token}", response_class=StreamingResponse, responses=_ZIP)
async def download_export(
    token: str, request: Request, lib: Lib, db: Db, labels: Annotated[PartLabels, Query()]
) -> Response:
    """The part, for a link from ``POST /api/exports/links`` (same user, not expired)."""
    link = await downloads.find_link(db, user_id=lib.user_id, token=token)
    if link is None or link.asset_ids is None:
        raise _not_found("This download link is not valid any more.")
    archive = await _build(request, db, lib, link.asset_ids, labels)
    await db.rollback()  # no pooled connection is held while the archive streams
    reader = Reader(EncryptedStore(await require_store(request, db)), archive.planned)
    entries = archive.planned.entries
    size = archive_size(entries)
    transfer = _transfers(request).open(lib.user_id, token, size)
    headers = {
        **SECURITY_HEADERS,
        "Content-Disposition": content_disposition("attachment", archive.name),
        "Content-Length": str(size),
        "Cache-Control": "no-store",
    }
    return StreamingResponse(
        _tracked(stream_zip(entries, reader), transfer, reader),
        media_type="application/zip",
        headers=headers,
    )


@router.get("/{token}/progress", response_model=ProgressOut)
async def export_progress(token: str, request: Request, lib: Lib) -> ProgressOut:
    """How far this server got with the part. 404 when it does not know (it was restarted)."""
    transfer = _transfers(request).get(lib.user_id, token)
    if transfer is None:
        raise _not_found("Nothing is known about this download.")
    problem = transfer.problem
    return ProgressOut(
        state=transfer.state,
        sent=transfer.sent,
        total=transfer.total,
        problem=ProblemOut(asset_id=problem.asset_id, file_name=problem.file_name)
        if problem
        else None,
    )
