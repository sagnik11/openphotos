"""``/api/assets/{id}``: decrypting media delivery (OP-029).

Routes (the client contract and header rules are in server/README.md, "Media delivery"):

* ``GET|HEAD /api/assets/{id}/{variant}``: ``original``, ``thumb``, ``preview``, ``poster`` or
  ``video``, as decrypted bytes with Range, ETag and cache headers (``openphotos.media.delivery``).
  ``video`` is the H.264 proxy, or the original itself when the video needed no proxy
  (``asset_videos.proxy_status`` ``direct``, ``off`` or ``skipped``, OP-028).
  The variant-to-role mapping is ``openphotos.media.delivery.VARIANTS``.
* ``GET /api/assets/{id}``: the asset's basic facts and which variants exist, with their ETag,
  size and type, plus the compact row the library listing returns (``row``, OP-030: the
  viewer opens a deep link with it), and ``thumbs``: the thumbnails with their pixel sizes, for
  ``srcset``. Listing is ``GET /api/assets`` (``openphotos.api.library``).

Every route needs a signed-in user (``current_user_id``, shared with the upload routes: it also
makes sure the library exists) and finished key setup. An asset that does not exist, is not the
user's, or has no such variant answers 404 with the same body.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store, require_keys_ready
from openphotos.api.schemas import ApiModel
from openphotos.api.uploads import UserId
from openphotos.auth.deps import Db
from openphotos.auth.library import library_of
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.rows import AssetRow, load_rows, to_row
from openphotos.media import access
from openphotos.media.delivery import VARIANTS, VIDEO_ORIGINAL, Target, deliver, etag_of
from openphotos.media.sizes import thumb_entries
from openphotos.storage.protocol import ObjectStore

router = APIRouter(
    prefix="/assets",
    tags=["media"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 404, 409),
)


def _not_found() -> Exception:
    return api_error(404, "not_found", "No such file.")


def _asset_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise _not_found() from None


async def _store(request: Request) -> ObjectStore:
    store = await get_store(request)
    if store is None:
        raise api_error(
            503,
            "storage_unavailable",
            "No storage bucket is connected.",
            headers={"Retry-After": "30"},
        )
    return store


@router.api_route(
    "/{asset_id}/{variant}",
    methods=["GET", "HEAD"],
    response_class=Response,
    responses={
        200: {"description": "The decrypted file", "content": {"*/*": {}}},
        206: {"description": "Part of the file (Range)"},
        304: {"description": "Not modified (If-None-Match)"},
        412: {"description": "If-Match failed"},
        416: {"description": "Range outside the file; Content-Range: bytes */size"},
    },
)
async def get_media(
    request: Request,
    asset_id: str,
    variant: str,
    user_id: UserId,
    db: Db,
    download: Annotated[bool, Query(description="Send as an attachment (1 or true)")] = False,
    v: Annotated[
        str | None,
        Query(
            max_length=128,
            description="The variant's `version` from the asset detail. A derivative at its "
            "current version is cached as immutable.",
        ),
    ] = None,
) -> Response:
    spec = VARIANTS.get(variant)
    if spec is None:
        raise _not_found()
    asset = await access.readable_asset(db, user_id, _asset_id(asset_id))
    if asset is None:
        raise _not_found()
    objects = await access.stored_objects_of(db, asset)
    stored = objects.get(spec.role)
    if stored is None and spec.name == "video" and await access.video_is_original(db, asset):
        stored, spec = objects.get("original"), VIDEO_ORIGINAL  # no proxy: the original plays
    if stored is None:
        raise _not_found()  # not made yet (or not for this kind of file)
    target = Target(
        asset_id=asset.id,
        library_id=asset.library_id,
        object_id=stored.id,
        key=stored.key,
        role=stored.role,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        key_version=stored.library_key_version,
        variant=spec,
        mime=asset.mime,
        file_name=asset.file_name,
    )
    try:
        kek = await request.app.state.keyring.library_kek(
            SqlKeyRepository(db), target.library_id, target.key_version
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    # Release the connection before streaming: a video can take minutes.
    await db.rollback()
    estore = EncryptedStore(await _store(request))
    return await deliver(
        request,
        target,
        estore,
        kek,
        download=download,
        requested_version=v,
        cache=getattr(request.app.state, "ciphertext_cache", None),
    )


class VariantOut(ApiModel):
    etag: str
    size: int
    mime: str
    version: str


class ThumbOut(ApiModel):
    """A thumbnail for ``srcset``: ``/api/assets/{id}/{variant}?v={version}``, ``width`` wide."""

    variant: str
    width: int
    height: int
    version: str
    url: str


class AssetOut(ApiModel):
    id: uuid.UUID
    file_name: str
    mime: str
    kind: str
    is_raw: bool
    # The other file of a RAW+JPEG pair (OP-027). The JPEG is the display item; a RAW that has a
    # partner is not shown on its own. Each downloads its own original.
    paired_with: uuid.UUID | None
    bytes: int
    width: int | None
    height: int | None
    duration_ms: int | None
    preview_status: str | None
    preview_error: str | None
    preview_source: str | None  # image, embedded (a RAW's JPEG) or demosaic (LibRaw)
    variants: dict[str, VariantOut]
    row: AssetRow  # as in GET /api/assets
    # The thumbnails that exist, narrowest first, with their sizes: what a client needs for
    # ``<img srcset>`` (server/README.md, "Thumbnail sizes"). Empty until the thumbnail is made.
    thumbs: list[ThumbOut]


@router.get("/{asset_id}", response_model=AssetOut)
async def asset_detail(asset_id: str, user_id: UserId, db: Db) -> AssetOut:
    asset = await access.readable_asset(db, user_id, _asset_id(asset_id))
    if asset is None:
        raise _not_found()
    stored = await access.stored_objects_of(db, asset)
    variants = {
        spec.name: VariantOut(
            etag=etag_of(row.id, row.library_key_version),
            size=row.plaintext_bytes,
            mime=spec.mime or asset.mime,
            version=etag_of(row.id, row.library_key_version).strip('"'),
        )
        for spec in VARIANTS.values()
        if (row := stored.get(spec.role)) is not None
    }
    original = stored.get("original")
    if (
        "video" not in variants
        and original is not None
        and await access.video_is_original(db, asset)
    ):
        tag = etag_of(original.id, original.library_key_version)
        variants["video"] = VariantOut(
            etag=tag, size=original.plaintext_bytes, mime=asset.mime, version=tag.strip('"')
        )
    # A recipient of a shared album reads someone else's asset: its row does not carry the
    # owner's favorite flag (favorites are per user).
    viewer_library = await library_of(db, user_id)
    rows = await load_rows(
        db, asset.library_id, [asset.id], include_hidden=True, viewer_library=viewer_library
    )
    (row,) = rows or [None]
    if row is None:  # in the trash: listed nowhere, still readable by its owner until purged
        row = to_row(asset, None, {name: v.version for name, v in variants.items()})
    return _asset_out(asset, variants, row)


def _thumbs_out(asset: Asset, variants: dict[str, VariantOut]) -> list[ThumbOut]:
    versions = {name: v.version for name, v in variants.items()}
    return [
        ThumbOut(
            variant=e.variant,
            width=e.width,
            height=e.height,
            version=e.version,
            url=f"/api/assets/{asset.id}/{e.variant}?v={e.version}",
        )
        for e in thumb_entries(asset.width or 0, asset.height or 0, versions)
    ]


def _asset_out(asset: Asset, variants: dict[str, VariantOut], row: AssetRow) -> AssetOut:
    return AssetOut(
        row=row,
        id=asset.id,
        file_name=asset.file_name,
        mime=asset.mime,
        kind=asset.kind,
        is_raw=asset.is_raw,
        paired_with=asset.paired_with,
        bytes=asset.bytes,
        width=asset.width,
        height=asset.height,
        duration_ms=asset.duration_ms,
        preview_status=asset.preview_status,
        preview_error=asset.preview_error,
        preview_source=asset.preview_source,
        variants=variants,
        thumbs=_thumbs_out(asset, variants),
    )
