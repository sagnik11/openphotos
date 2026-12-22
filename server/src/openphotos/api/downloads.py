"""ZIP downloads of an album or a selection (SHR-5). Contract: server/README.md, "Downloads".

* ``POST /api/downloads`` ``{albumId}`` or ``{assetIds}``: the archive itself, for clients that
  stream a fetch response to disk. Like every POST it needs ``X-OpenPhotos-CSRF: 1``.
* ``POST /api/downloads/links`` (same body): ``{url, expiresAt}``, a link valid for
  ``OPENPHOTOS_DOWNLOAD_LINK_SECONDS`` (5 minutes). The web client points the browser at it (an
  ``<a href download>`` or ``location.assign``), so the browser's own download manager writes the
  file to disk with progress, nothing is held in page memory, and no custom header is needed.
* ``GET /api/downloads/{token}``: the archive. The link only works with the session of the user
  who made it, and access is checked again, so it is safe against CSRF (another site cannot know
  or make a token) and useless if it leaks.

Other people's files come without their location unless they included it
(``openphotos.sharing.cleaning``). Those whose location cannot be removed are left out: ``leftOut``
of ``/links`` and the ``X-OpenPhotos-Left-Out`` header say how many.

The answer is ``application/zip`` with ``Content-Disposition: attachment`` and an exact
``Content-Length``. Errors before the first byte are JSON: 404 ``not_found`` (an album the user
cannot see, or an id they cannot read), 413 ``too_many_files`` (with ``limit``; ``/links`` says it
too), 403 ``location_not_removable`` (nothing may be sent), 503 ``location_check_pending`` or
``storage_unavailable``. A failure while streaming (bucket error, damaged object) resets the
connection, so a browser shows the download as failed rather than saving a broken archive as
complete.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from openphotos.api.assets import _store
from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Album
from openphotos.keys.errors import KeyLifecycleError
from openphotos.media.delivery import SECURITY_HEADERS, Target, content_disposition
from openphotos.sharing import cleaning
from openphotos.sharing import downloads as service
from openphotos.sharing.access import album_access
from openphotos.sharing.downloads import DownloadError, Planned
from openphotos.sharing.zipstream import archive_size, stream_zip
from openphotos.storage.errors import StorageError

log = logging.getLogger("openphotos.downloads")

router = APIRouter(
    prefix="/downloads",
    tags=["sharing"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409, 413, 503),
)

MAX_SELECTION = 10_000
LEFT_OUT_HEADER = "X-OpenPhotos-Left-Out"


class DownloadRequest(RequestModel):
    album_id: uuid.UUID | None = None
    asset_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_SELECTION)] | None = (
        None
    )

    @model_validator(mode="after")
    def _one_scope(self) -> "DownloadRequest":
        if (self.album_id is None) == (self.asset_ids is None):
            raise ValueError("give either albumId or assetIds")
        return self


class DownloadLinkOut(ApiModel):
    url: str  # relative: /api/downloads/{token}
    expires_at: str
    # Files of other people that the archive will not hold, because their location cannot be
    # removed and their owner did not allow sending them as they are.
    left_out: int


def _too_many_files(limit: int) -> HTTPException:
    return HTTPException(
        status_code=413,
        detail={
            "code": "too_many_files",
            "message": f"A download can hold at most {limit} files.",
            "limit": limit,
        },
    )


def _not_found() -> Exception:
    return api_error(404, "not_found", "No such album or file.")


async def _planned(
    request: Request,
    db: Db,
    lib: Lib,
    settings: AppSettings,
    *,
    album_id: uuid.UUID | None,
    asset_ids: list[uuid.UUID] | None,
) -> tuple[Album | None, Planned]:
    """What the archive will hold for this reader. Raises the errors of the module docstring."""
    album: Album | None = None
    if album_id is not None:
        access = await album_access(db, lib.user_id, lib.library_id, album_id)
        if access is None:
            raise _not_found()
        album = access.album
        assets = await service.album_assets(db, lib.user_id, album.id)
    else:
        found = await service.selected_assets(db, lib.user_id, asset_ids or [])
        if found is None:
            raise _not_found()
        assets = found

    async def store() -> EncryptedStore:
        return EncryptedStore(await _store(request))

    try:
        planned = await service.plan(
            db, request.app.state.keyring, assets, max_files=settings.download_max_files
        )
        if album is not None:
            db.expunge(album)  # its name is needed after ``decide`` ended the transaction
        decision = await cleaning.decide(
            db,
            viewer_library=lib.library_id,
            targets=[e.ref for e in planned.entries if isinstance(e.ref, Target)],
            keks=planned.keks,
            store=store,
            gate=request.app.state.location_checks,
        )
    except DownloadError as exc:
        if exc.code == "too_many_files":
            raise _too_many_files(settings.download_max_files) from None
        raise api_error(exc.status, exc.code, exc.message) from None
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    except cleaning.ChecksPending:
        raise api_error(
            503,
            "location_check_pending",
            "These photos are still being checked for a location. Try again in a few minutes.",
            headers={"Retry-After": "60"},
        ) from None
    except (StorageError, CryptoError) as exc:
        log.error("checking files for a location failed: %s", type(exc).__name__)
        raise api_error(
            503, "storage_unavailable", "The bucket is not reachable.", headers={"Retry-After": "5"}
        ) from None
    planned = service.apply_decision(planned, decision)
    if planned.left_out and not planned.entries:
        raise api_error(
            403,
            "location_not_removable",
            "The location cannot be removed from these files, so they are not sent.",
        )
    return album, planned


async def _archive(
    request: Request,
    db: Db,
    lib: Lib,
    settings: AppSettings,
    *,
    album_id: uuid.UUID | None,
    asset_ids: list[uuid.UUID] | None,
) -> Response:
    album, planned = await _planned(
        request, db, lib, settings, album_id=album_id, asset_ids=asset_ids
    )
    name = f"{album.name}.zip" if album is not None else f"OpenPhotos ({len(planned.entries)}).zip"
    await db.rollback()  # no pooled connection is held while the archive streams
    estore = EncryptedStore(await _store(request))
    body = stream_zip(planned.entries, service.opener(estore, planned.keks))
    headers = {
        **SECURITY_HEADERS,
        "Content-Disposition": content_disposition("attachment", name),
        "Content-Length": str(archive_size(planned.entries)),
        "Cache-Control": "no-store",
        LEFT_OUT_HEADER: str(planned.left_out),
    }
    return StreamingResponse(_logged(body), media_type="application/zip", headers=headers)


async def _logged(body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    try:
        async for chunk in body:
            yield chunk
    except Exception as exc:
        log.error("ZIP download stopped: %s", type(exc).__name__)
        raise
    finally:
        close = getattr(body, "aclose", None)
        if close is not None:
            await close()


_ZIP: dict[int | str, dict[str, Any]] = {
    200: {"description": "The ZIP archive", "content": {"application/zip": {}}}
}


@router.post("", response_class=StreamingResponse, responses=_ZIP)
async def download(
    body: DownloadRequest, request: Request, lib: Lib, db: Db, settings: AppSettings
) -> Response:
    """The archive as the response body (for clients that stream ``fetch`` to disk)."""
    return await _archive(
        request, db, lib, settings, album_id=body.album_id, asset_ids=body.asset_ids
    )


@router.post("/links", response_model=DownloadLinkOut, status_code=201)
async def create_download_link(
    body: DownloadRequest, request: Request, lib: Lib, db: Db, settings: AppSettings
) -> DownloadLinkOut:
    """A short-lived link for a native browser download of the same archive. Access is checked
    now (so the client gets a clean 404) and again when the link is used."""
    _album, planned = await _planned(
        request, db, lib, settings, album_id=body.album_id, asset_ids=body.asset_ids
    )
    token, expires = await service.create_link(
        db,
        user_id=lib.user_id,
        album_id=body.album_id,
        asset_ids=body.asset_ids,
        ttl_seconds=settings.download_link_seconds,
    )
    await db.commit()
    return DownloadLinkOut(
        url=f"/api/downloads/{token}",
        expires_at=expires.isoformat(),
        left_out=planned.left_out,
    )


@router.get("/{token}", response_class=StreamingResponse, responses=_ZIP)
async def download_by_link(
    token: str, request: Request, lib: Lib, db: Db, settings: AppSettings
) -> Response:
    """The archive for a link from ``POST /api/downloads/links`` (same user, not expired)."""
    link = await service.find_link(db, user_id=lib.user_id, token=token)
    if link is None:
        raise api_error(404, "not_found", "This download link is not valid any more.")
    return await _archive(
        request, db, lib, settings, album_id=link.album_id, asset_ids=link.asset_ids
    )
