"""Compact asset rows: what a grid tile, the viewer and the sync feed need about one asset."""

import base64
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.schemas import ApiModel
from openphotos.db.models import Asset, AssetVideo, Camera, StoredObject
from openphotos.library.pairs import displayed
from openphotos.media.access import ORIGINAL_PLAYS
from openphotos.media.delivery import VARIANTS, etag_of
from openphotos.sharing.access import owner_names
from openphotos.sharing.location import granted_among

PreviewStatus = Literal["pending", "ready", "failed", "unsupported"]
VideoStatus = Literal["pending", "ready", "failed"]

# Stored-object role -> variant name (``original``, ``thumb``, ``preview``, ``poster``, ``video``),
# plus ``tiles``: the deep-zoom pyramid (OP-039), read through ``/api/assets/{id}/tiles/...``
# rather than as one file. Its version goes into the tile URLs' ``?v=``.
VARIANT_OF_ROLE = {spec.role: spec.name for spec in VARIANTS.values()} | {"tiles": "tiles"}


class TakenAt(ApiModel):
    """The capture time as read from the file: a wall clock, never converted to UTC."""

    local: str | None  # YYYY-MM-DDTHH:MM:SS, null until the metadata stage has run
    tz_offset_min: int | None
    source: str | None


class PairRef(ApiModel):
    """The other file of a RAW+JPEG pair (openphotos.library.pairs)."""

    id: uuid.UUID
    file_name: str
    mime: str
    is_raw: bool
    original: str | None  # version of its original, for ``/api/assets/{id}/original?v=``


class Location(ApiModel):
    """Where the photo was taken, in degrees (WGS 84), for the map (OP-045)."""

    lat: float
    lon: float


class AssetRow(ApiModel):
    id: uuid.UUID
    kind: str  # photo | video
    mime: str
    file_name: str
    is_raw: bool
    # Set on the displayed file of a RAW+JPEG pair (the JPEG): the RAW, which the listing leaves
    # out. With ``includeRawPairs`` a listed RAW names its JPEG here.
    pair: PairRef | None = None
    taken_at: TakenAt
    # Only on a row whose date the user edited (``takenAt.source == "user"``): the value the
    # metadata stage extracted, which "Revert to original" restores. Null when it is not known.
    taken_at_original: TakenAt | None = None
    # The timeline key (``taken_at_sort``): rows are ordered by (sortKey desc, id desc). ISO
    # wall clock with microseconds, so strings compare in the same order.
    sort_key: str
    uploaded_at: datetime
    width: int | None  # after orientation; null until the thumbnail (or probe) has run
    height: int | None
    duration_ms: int | None
    thumbhash: str | None  # base64 ThumbHash, the placeholder while the thumbnail loads
    color: str | None  # dominant colour, #rrggbb
    favorite: bool
    rev: int  # for If-Match on edits
    # pending: not processed yet; ready; failed (previewError says why); unsupported (no image
    # can be made for this kind of file yet).
    preview_status: PreviewStatus
    preview_error: str | None
    # Videos only: ready once ``GET /api/assets/{id}/video`` plays (the proxy, or the original
    # when it plays as it is); pending while it is being made; failed when no proxy could be made.
    video_status: VideoStatus | None
    # Variant name -> version, for ``GET /api/assets/{id}/{variant}?v=<version>``. Only variants
    # that exist are listed. ``tiles`` (large photos, OP-039) means a deep-zoom pyramid exists:
    # ``GET /api/assets/{id}/tiles/manifest?v=<version>``.
    variants: dict[str, str]
    # Whose file it is, for rows listed in a shared album. ``mine`` is false for another
    # person's file and ``ownerName`` is then that person's display name; own rows say
    # ``mine: true`` and no name (smaller than a user object on every row).
    mine: bool = True
    owner_name: str | None = None
    # GPS position for the map (OP-045), null when the file has none. Only on the viewer's own
    # files: a row of another person's file in a shared album carries none (07 section 8, "Between
    # members").
    location: Location | None = None
    # The original's size and the camera that took it, for the list view's columns (OP-038).
    bytes: int = 0
    camera_make: str | None = None
    camera_model: str | None = None


def _original(value: dict[str, Any] | None) -> TakenAt | None:
    if not value or not value.get("local"):
        return None
    return TakenAt(
        local=str(value["local"])[:19],
        tz_offset_min=value.get("tzOffsetMin"),
        source=value.get("source"),
    )


def row_select() -> Select[Asset, str]:
    """Assets with their video proxy status (left join)."""
    return (
        select(Asset, AssetVideo.proxy_status)
        .outerjoin(AssetVideo, AssetVideo.asset_id == Asset.id)
        # Rows must reflect the database even if the session already holds these assets.
        .execution_options(populate_existing=True)
    )


def sort_key_of(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _color(value: bytes | None) -> str | None:
    if value is None or len(value) != 3:
        return None
    return "#" + bytes(value).hex()


def _preview_status(value: str | None) -> PreviewStatus:
    if value in ("ready", "failed", "unsupported"):
        return value  # type: ignore[return-value]
    return "pending"


async def variant_versions(
    db: AsyncSession, asset_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, str]]:
    """The newest stored object per role for each asset, as variant name -> version."""
    out: dict[uuid.UUID, dict[str, str]] = {i: {} for i in asset_ids}
    if not asset_ids:
        return out
    rows = await db.execute(
        select(
            StoredObject.asset_id,
            StoredObject.role,
            StoredObject.id,
            StoredObject.library_key_version,
        )
        .where(StoredObject.asset_id.in_(list(asset_ids)))
        .order_by(StoredObject.created_at, StoredObject.id)
    )
    for asset_id, role, object_id, key_version in rows:
        name = VARIANT_OF_ROLE.get(role)
        if asset_id is not None and name is not None:
            out[asset_id][name] = etag_of(object_id, key_version).strip('"')  # later rows win
    return out


def to_row(
    asset: Asset,
    proxy_status: str | None,
    versions: dict[str, str],
    pair: PairRef | None = None,
    camera: tuple[str | None, str | None] = (None, None),
) -> AssetRow:
    variants = dict(versions)
    video_status: VideoStatus | None = None
    if asset.kind == "video":
        if "video" not in variants and proxy_status in ORIGINAL_PLAYS and "original" in variants:
            variants["video"] = variants["original"]  # the original plays as it is
        if "video" in variants:
            video_status = "ready"
        elif proxy_status == "failed":
            video_status = "failed"
        else:
            video_status = "pending"
    local = asset.taken_at_local
    original = asset.taken_at_original if asset.taken_at_source == "user" else None
    return AssetRow(
        id=asset.id,
        kind=asset.kind,
        mime=asset.mime,
        file_name=asset.file_name,
        is_raw=bool(asset.is_raw),
        pair=pair,
        taken_at=TakenAt(
            local=local.replace(microsecond=0).isoformat() if local else None,
            tz_offset_min=asset.tz_offset_min,
            source=asset.taken_at_source,
        ),
        taken_at_original=_original(original),
        sort_key=sort_key_of(asset.taken_at_sort),
        uploaded_at=asset.uploaded_at,
        width=asset.width,
        height=asset.height,
        duration_ms=asset.duration_ms,
        thumbhash=base64.b64encode(bytes(asset.thumbhash)).decode() if asset.thumbhash else None,
        color=_color(asset.dominant_color),
        favorite=asset.favorite,
        rev=asset.rev,
        preview_status=_preview_status(asset.preview_status),
        preview_error=asset.preview_error,
        video_status=video_status,
        variants=variants,
        location=Location(lat=asset.gps_lat, lon=asset.gps_lon)
        if asset.gps_lat is not None and asset.gps_lon is not None
        else None,
        bytes=asset.bytes or 0,  # unset on an asset that was never saved
        camera_make=camera[0],
        camera_model=camera[1],
    )


def _without_gps_source(taken: TakenAt | None) -> TakenAt | None:
    """A date read from the GPS clock says that the file has a GPS position. To someone who may
    not know that, it is a date from the camera, like any other EXIF date."""
    if taken is None or taken.source != "gps":
        return taken
    return taken.model_copy(update={"source": "exif-other"})


async def _details(
    db: AsyncSession, assets: Sequence[Asset]
) -> tuple[
    dict[uuid.UUID, dict[str, str]],
    dict[uuid.UUID, PairRef],
    dict[uuid.UUID, tuple[str | None, str | None]],
]:
    """What a row needs from other tables, by asset id, in one statement: the variants
    (``variant_versions``), the live partner for the assets that have one, and the camera."""
    partner_of = {a.id: a.paired_with for a in assets if a.paired_with is not None}
    versions: dict[uuid.UUID, dict[str, str]] = {
        i: {} for i in (*(a.id for a in assets), *partner_of.values())
    }
    if not versions:
        return versions, {}, {}
    cameras: dict[uuid.UUID, tuple[str | None, str | None]] = {}
    partners: dict[uuid.UUID, tuple[str, str, bool]] = {}
    read = await db.execute(
        select(
            Asset.id,
            Asset.trashed_at.is_(None),
            Asset.file_name,
            Asset.mime,
            Asset.is_raw,
            Camera.make,
            Camera.model,
            StoredObject.role,
            StoredObject.id,
            StoredObject.library_key_version,
        )
        .outerjoin(Camera, Camera.id == Asset.camera_id)
        .outerjoin(StoredObject, StoredObject.asset_id == Asset.id)
        .where(Asset.id.in_(list(versions)))
        .order_by(StoredObject.created_at, StoredObject.id)
    )
    for ident, live, file_name, mime, is_raw, make, model, role, object_id, key_version in read:
        cameras[ident] = (make, model)
        if live:
            partners[ident] = (file_name, mime, is_raw)
        name = VARIANT_OF_ROLE.get(role) if role is not None else None
        if name is not None:
            versions[ident][name] = etag_of(object_id, key_version).strip('"')  # later rows win
    pairs = {
        ident: PairRef(
            id=partner,
            file_name=partners[partner][0],
            mime=partners[partner][1],
            is_raw=partners[partner][2],
            original=versions[partner].get("original"),
        )
        for ident, partner in partner_of.items()
        if partner in partners
    }
    return versions, pairs, cameras


async def build_rows(
    db: AsyncSession,
    found: Sequence[tuple[Asset, str | None]],
    *,
    viewer_library: uuid.UUID | None = None,
) -> list[AssetRow]:
    """With ``viewer_library``, rows of assets from another library (a shared album) say
    ``favorite: false``: favorites are per user, and the owner's are not shown to recipients.
    They also say ``mine: false`` and the owner's name, and, unless the owner chose to include
    locations, nothing about one: neither where the photo was taken nor whether the file knows
    (07 section 8)."""
    versions, pairs, cameras = await _details(db, [a for a, _ in found])
    rows = [
        to_row(
            asset,
            status,
            versions[asset.id],
            pairs.get(asset.id),
            cameras.get(asset.id, (None, None)),
        )
        for asset, status in found
    ]
    if viewer_library is not None:
        foreign = {a.id: a.library_id for a, _ in found if a.library_id != viewer_library}
        if foreign:
            names = await owner_names(db, set(foreign.values()))
            located = await granted_among(db, viewer_library, foreign)
            rows = [
                r.model_copy(
                    update={
                        "favorite": False,
                        "mine": False,
                        "owner_name": names.get(foreign[r.id], ""),
                        **(
                            {}
                            if r.id in located
                            else {
                                "location": None,
                                "taken_at": _without_gps_source(r.taken_at),
                                "taken_at_original": _without_gps_source(r.taken_at_original),
                            }
                        ),
                    }
                )
                if r.id in foreign
                else r
                for r in rows
            ]
    return rows


async def load_rows(
    db: AsyncSession,
    library_id: uuid.UUID,
    asset_ids: Sequence[uuid.UUID],
    *,
    include_hidden: bool = False,
    viewer_library: uuid.UUID | None = None,
) -> list[AssetRow]:
    """Rows for these assets of the library that are not in the trash (any order). The RAW of a
    pair is left out unless ``include_hidden``, so the change feed reports it as removed.
    ``viewer_library``: see ``build_rows``."""
    if not asset_ids:
        return []
    where = [
        Asset.library_id == library_id,
        Asset.id.in_(list(asset_ids)),
        Asset.trashed_at.is_(None),
    ]
    if not include_hidden:
        where.append(displayed())
    result = await db.execute(row_select().where(*where))
    found = [(a, s) for a, s in result.tuples()]
    return await build_rows(db, found, viewer_library=viewer_library)
