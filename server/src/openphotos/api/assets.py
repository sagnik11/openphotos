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
* ``GET /api/assets/{id}/tiles/manifest`` and ``GET|HEAD /api/assets/{id}/tiles/{level}/{x}_{y}``:
  the deep-zoom pyramid of a large photo (OP-039; README "Deep zoom"), under the same access
  rules. A photo has one once its row's ``variants`` lists ``tiles``.

Every route needs a signed-in user (``current_user_id``, shared with the upload routes: it also
makes sure the library exists) and finished key setup. An asset that does not exist, is not the
user's, or has no such variant answers 404 with the same body.
"""

import re
import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field
from sqlalchemy import select

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready, require_store
from openphotos.api.library import Lib
from openphotos.api.places import PersonalPlaceRef, PlaceOut, Places, asset_place
from openphotos.api.schemas import ApiModel
from openphotos.api.uploads import UserId
from openphotos.auth.deps import Db, reads_only
from openphotos.auth.library import library_of
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    AssetMetadata,
    Camera,
    StoredObject,
)
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.locations import originals
from openphotos.library.rows import AssetRow, Location, load_rows, to_row
from openphotos.media import access
from openphotos.media.delivery import (
    TILE_MIMES,
    VARIANTS,
    VIDEO_ORIGINAL,
    Target,
    TilePack,
    Variant,
    deliver,
    deliver_manifest,
    deliver_tile,
    etag_of,
    storage_failure,
)
from openphotos.media.sizes import thumb_entries
from openphotos.media.tiles import FORMAT
from openphotos.sharing import cleaning
from openphotos.sharing.location import granted_among
from openphotos.storage.errors import StorageError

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


_TILE = re.compile(r"^(\d{1,6})_(\d{1,6})(?:\.(webp|jpeg|jpg))?$")
_VERSION_QUERY = Query(
    max_length=128,
    description="The `tiles` variant's version (asset row `variants.tiles`). With it the "
    "response is cached as immutable.",
)


async def _tile_pack(db: Db, user_id: uuid.UUID, raw_id: str) -> TilePack:
    """The pack of an asset the user may read, or 404 (no such asset, not readable, in the
    purge, or no pyramid yet: the same answer for all)."""
    found = await access.readable_tiles(db, user_id, _asset_id(raw_id))
    if found is None:
        raise _not_found()
    tiles, stored = found
    return TilePack(
        asset_id=tiles.asset_id,
        library_id=stored.library_id,
        object_id=stored.id,
        key=stored.key,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        key_version=stored.library_key_version,
        width=tiles.width,
        height=tiles.height,
        tile_size=tiles.tile_size,
        overlap=tiles.overlap,
        format=tiles.format,
        source=tiles.source,
        offsets=bytes(tiles.offsets),
    )


class TileLevelOut(ApiModel):
    level: int  # Deep Zoom level number
    width: int
    height: int
    columns: int
    rows: int


class TileManifestOut(ApiModel):
    """A deep-zoom pyramid (server/README.md "Deep zoom"). Coordinates are those of the tiled
    picture, ``width`` x ``height`` (the asset's own size unless it was halved to fit)."""

    width: int
    height: int
    tile_size: int
    overlap: int
    format: str  # webp
    mime: str
    min_level: int
    max_level: int
    levels: list[TileLevelOut]  # smallest first; min_level..max_level
    tile_count: int
    version: str
    source: str  # image, embedded (a RAW's camera JPEG) or demosaic (LibRaw)
    tile_url: str  # template: replace {level}, {x} and {y}


@router.get(
    "/{asset_id}/tiles/manifest",
    response_model=TileManifestOut,
    responses={304: {"description": "Not modified (If-None-Match)"}},
)
@reads_only
async def tile_manifest(
    request: Request,
    asset_id: str,
    user_id: UserId,
    db: Db,
    v: Annotated[str | None, _VERSION_QUERY] = None,
) -> Response:
    pack = await _tile_pack(db, user_id, asset_id)
    await db.rollback()
    return deliver_manifest(request, pack, requested_version=v)


@router.api_route(
    "/{asset_id}/tiles/{level}/{tile}",
    methods=["GET", "HEAD"],
    response_class=Response,
    responses={
        200: {"description": "One tile (WebP)", "content": {"image/webp": {}}},
        304: {"description": "Not modified (If-None-Match)"},
    },
)
@reads_only
async def get_tile(
    request: Request,
    asset_id: str,
    level: str,
    tile: str,
    user_id: UserId,
    db: Db,
    v: Annotated[str | None, _VERSION_QUERY] = None,
) -> Response:
    """``{tile}`` is ``{x}_{y}``, optionally with the format's extension (``3_2.webp``)."""
    m = _TILE.match(tile)
    if m is None or not level.isdigit() or len(level) > 3:
        raise _not_found()
    pack = await _tile_pack(db, user_id, asset_id)
    if m.group(3) is not None and m.group(3).replace("jpg", "jpeg") != pack.format:
        raise _not_found()
    try:
        kek = await request.app.state.keyring.library_kek(
            SqlKeyRepository(db), pack.library_id, pack.key_version
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    await db.rollback()
    return await deliver_tile(
        request,
        pack,
        int(level),
        int(m.group(1)),
        int(m.group(2)),
        EncryptedStore(await require_store(request, db)),
        kek,
        requested_version=v,
        cache=getattr(request.app.state, "ciphertext_cache", None),
    )


def media_target(asset: Asset, stored: StoredObject, spec: Variant) -> Target:
    """``access.readable_objects`` found it for this reader: what ``deliver`` needs."""
    return Target(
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


async def media_key(request: Request, db: Db, target: Target) -> Kek:
    try:
        return await request.app.state.keyring.library_kek(
            SqlKeyRepository(db), target.library_id, target.key_version
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None


async def without_location(
    request: Request, viewer_library: uuid.UUID, target: Target, kek: Kek
) -> Target:
    """Someone else's file as this reader may have it: unchanged if its owner included locations,
    else with the location taken out. 403 ``location_not_removable`` when that is not possible and
    the owner did not allow such files. It may write, so it takes a session of its own: the caller
    must hold no connection."""

    async with request.app.state.sessionmaker() as db:

        async def store() -> EncryptedStore:
            return EncryptedStore(await require_store(request, db))

        try:
            decision = await cleaning.decide(
                db,
                viewer_library=viewer_library,
                targets=[target],
                keks={(target.library_id, target.key_version): kek},
                store=store,
                gate=request.app.state.location_checks,
            )
        except (StorageError, CryptoError) as exc:
            raise storage_failure(exc, target) from None
    if target.asset_id in decision.refused:
        raise api_error(
            403,
            "location_not_removable",
            "The location cannot be removed from this file, so it is not sent.",
        )
    return replace(target, patches=decision.patches.get(target.asset_id))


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
@reads_only
async def get_media(
    request: Request,
    asset_id: str,
    variant: str,
    lib: Lib,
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
    roles = (spec.role, "original") if spec.name == "video" else (spec.role,)
    found = await access.readable_objects(db, lib.user_id, _asset_id(asset_id), roles)
    if found is None:
        raise _not_found()
    asset, objects, proxy_status = found
    stored = objects.get(spec.role)
    if stored is None and spec.name == "video" and proxy_status in access.ORIGINAL_PLAYS:
        stored, spec = objects.get("original"), VIDEO_ORIGINAL  # no proxy: the original plays
    if stored is None:
        raise _not_found()  # not made yet (or not for this kind of file)
    target = media_target(asset, stored, spec)
    kek = await media_key(request, db, target)
    # Release the connection before streaming: a video can take minutes.
    await db.rollback()
    if target.role == "original" and target.library_id != lib.library_id:
        # Someone else's file goes out without its location.
        target = await without_location(request, lib.library_id, target, kek)
    estore = EncryptedStore(await require_store(request, db))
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


class MetadataOut(ApiModel):
    """What the viewer's info panel shows from the file (OP-039). Each field is null when the
    file did not say; ``latitude``/``longitude`` are the stored GPS position, on the reader's own
    files and on those whose owner chose to include locations in a shared album. For any other
    file they are null, whether it has a position or not."""

    camera_make: str | None
    camera_model: str | None
    lens: str | None
    exposure_time_s: float | None
    f_number: float | None
    iso: int | None
    focal_length_mm: float | None
    focal_length_35mm: float | None = Field(serialization_alias="focalLength35mm")
    latitude: float | None
    longitude: float | None
    altitude: float | None


class LocationEditOut(ApiModel):
    """The user set or removed this photo's location (OP-047)."""

    original: Location | None  # what the file says, which "Reset to original" restores


class AlbumRefOut(ApiModel):
    id: uuid.UUID
    name: str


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
    metadata: MetadataOut | None = None
    # Albums of the reader's own library that hold the asset (a recipient of a shared album
    # sees none of the owner's albums), by name.
    albums: list[AlbumRefOut] = []
    # Where it was taken (OP-046): null and [] on another person's file, whether or not it has a
    # location, unless they included locations in the album. ``customName`` and ``personalPlaces``
    # are always the reader's own names. ``place`` is null without a
    # location, far from any place, and for the moment after an upload before it was looked up.
    place: PlaceOut | None = None
    personal_places: list[PersonalPlaceRef] = []
    # Only ever on the reader's own files: whether the location is theirs or the file's is not
    # for anyone else, whatever the album includes.
    location_edit: LocationEditOut | None = None


@router.get("/{asset_id}", response_model=AssetOut)
async def asset_detail(asset_id: str, user_id: UserId, db: Db, gazetteer: Places) -> AssetOut:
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
    pack = stored.get("tiles")
    if pack is not None:  # deep zoom (OP-039): GET /api/assets/{id}/tiles/manifest?v=<version>
        tag = etag_of(pack.id, pack.library_key_version)
        variants["tiles"] = VariantOut(
            etag=tag, size=pack.plaintext_bytes, mime=TILE_MIMES[FORMAT], version=tag.strip('"')
        )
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
    own = asset.library_id == viewer_library
    if row is None and not own:  # trashed since the check above
        raise _not_found()
    if row is None:  # in the trash: listed nowhere, still readable by its owner until purged
        row = to_row(asset, None, {name: v.version for name, v in variants.items()})
    out = _asset_out(asset, variants, row)
    located = own or (
        viewer_library is not None and bool(await granted_among(db, viewer_library, [asset.id]))
    )
    out.metadata = await _metadata_out(db, asset, show_location=located)
    if viewer_library is not None:
        albums = await db.execute(
            select(Album.id, Album.name)
            .join(AlbumAsset, AlbumAsset.album_id == Album.id)
            .where(AlbumAsset.asset_id == asset.id, Album.library_id == viewer_library)
            .order_by(Album.name, Album.id)
        )
        out.albums = [AlbumRefOut(id=a.id, name=a.name) for a in albums]
    if located and viewer_library is not None:
        out.place, out.personal_places = await asset_place(db, viewer_library, gazetteer, asset)
    if own and asset.gps_source == "user":
        original = (await originals(db, [asset.id])).get(asset.id)
        out.location_edit = LocationEditOut(
            original=Location(lat=original.lat, lon=original.lon) if original else None
        )
    return out


async def _metadata_out(db: Db, asset: Asset, *, show_location: bool) -> MetadataOut:
    meta = await db.get(AssetMetadata, asset.id)
    camera = await db.get(Camera, asset.camera_id) if asset.camera_id is not None else None
    return MetadataOut(
        camera_make=camera.make if camera else None,
        camera_model=camera.model if camera else None,
        lens=(meta.lens if meta else None) or (camera.lens if camera else None) or None,
        exposure_time_s=meta.exposure_time_s if meta else None,
        f_number=meta.f_number if meta else None,
        iso=meta.iso if meta else None,
        focal_length_mm=meta.focal_length_mm if meta else None,
        focal_length_35mm=meta.focal_length_35mm if meta else None,
        latitude=asset.gps_lat if show_location else None,
        longitude=asset.gps_lon if show_location else None,
        altitude=asset.gps_alt if show_location else None,
    )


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
