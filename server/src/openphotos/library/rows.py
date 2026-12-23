"""Compact asset rows: what a grid tile, the viewer and the sync feed need about one asset."""

import base64
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, NamedTuple

from sqlalchemy import ScalarSelect, Select, Text, and_, cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased, load_only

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


class Found(NamedTuple):
    """What ``row_select`` reads for one row: the asset and what a row needs from other tables."""

    asset: Asset
    proxy_status: str | None
    camera_make: str | None
    camera_model: str | None
    objects: str | None  # ``_objects_of``
    # The other file of its pair, while that is live (not in the trash).
    partner_name: str | None
    partner_mime: str | None
    partner_is_raw: bool | None
    partner_objects: str | None


RowSelect = Select[Asset, str, str, str, str, str, str, bool, str]

_Partner = aliased(Asset, name="row_partner")
_PARTNER_ROLES = ("original",)

# The columns of ``assets`` that rows are made of (and the cursors, ``library.listing``, and the
# trash). The others stay in the database: a page of rows was a quarter of a megabyte, which takes
# as long as several more round trips when the database is far away, because a connection sends
# only 14 KB before it waits for the first answer, then twice that, and so on.
_COLUMNS = (
    Asset.id,
    Asset.library_id,
    Asset.kind,
    Asset.mime,
    Asset.file_name,
    Asset.is_raw,
    Asset.paired_with,
    Asset.bytes,
    Asset.width,
    Asset.height,
    Asset.duration_ms,
    Asset.taken_at_local,
    Asset.tz_offset_min,
    Asset.taken_at_source,
    Asset.taken_at_original,
    Asset.taken_at_sort,
    Asset.uploaded_at,
    Asset.favorite,
    Asset.trashed_at,
    Asset.gps_lat,
    Asset.gps_lon,
    Asset.dominant_color,
    Asset.thumbhash,
    Asset.preview_status,
    Asset.preview_error,
    Asset.rev,
)


def _objects_of(
    asset_id: InstrumentedAttribute[uuid.UUID], roles: Sequence[str]
) -> ScalarSelect[str]:
    """The stored objects of an asset in one column, oldest first: ``n id keyVersion,...``, short
    because there are five or six for every row. ``n`` is the place of the role in ``roles``,
    from 1, and ``id`` has no dashes."""
    one = func.concat_ws(
        " ",
        func.array_position(cast(list(roles), ARRAY(Text)), StoredObject.role),
        func.replace(cast(StoredObject.id, Text), "-", ""),
        StoredObject.library_key_version,
    )
    order = aggregate_order_by(literal_column("','"), StoredObject.created_at, StoredObject.id)
    return (
        select(func.string_agg(one, order))
        .where(StoredObject.asset_id == asset_id, StoredObject.role.in_(roles))
        .correlate_except(StoredObject)
        .scalar_subquery()
    )


_ROLES = tuple(VARIANT_OF_ROLE)


def _versions(objects: str | None, roles: Sequence[str] = _ROLES) -> dict[str, str]:
    """Variant name -> version, from ``_objects_of``."""
    out: dict[str, str] = {}
    for one in objects.split(",") if objects else ():
        place, object_id, key_version = one.split(" ")
        tag = etag_of(uuid.UUID(object_id), int(key_version))
        out[VARIANT_OF_ROLE[roles[int(place) - 1]]] = tag.strip('"')  # later ones win
    return out


def row_select() -> RowSelect:
    """All that ``build_rows`` needs, in one statement (``Found``): a round trip to the database
    can take a quarter of a second."""
    return (
        select(
            Asset,
            AssetVideo.proxy_status,
            Camera.make,
            Camera.model,
            _objects_of(Asset.id, _ROLES),
            _Partner.file_name,
            _Partner.mime,
            _Partner.is_raw,
            _objects_of(_Partner.id, _PARTNER_ROLES),
        )
        .outerjoin(AssetVideo, AssetVideo.asset_id == Asset.id)
        .outerjoin(Camera, Camera.id == Asset.camera_id)
        .outerjoin(_Partner, and_(_Partner.id == Asset.paired_with, _Partner.trashed_at.is_(None)))
        .options(load_only(*_COLUMNS, raiseload=True))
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


def _pair_of(found: Found) -> PairRef | None:
    if found.asset.paired_with is None or found.partner_name is None:
        return None
    return PairRef(
        id=found.asset.paired_with,
        file_name=found.partner_name,
        mime=found.partner_mime or "",
        is_raw=bool(found.partner_is_raw),
        original=_versions(found.partner_objects, _PARTNER_ROLES).get("original"),
    )


async def build_rows(
    db: AsyncSession,
    found: Sequence[Found],
    *,
    viewer_library: uuid.UUID | None = None,
) -> list[AssetRow]:
    """With ``viewer_library``, rows of assets from another library (a shared album) say
    ``favorite: false``: favorites are per user, and the owner's are not shown to recipients.
    They also say ``mine: false`` and the owner's name, and, unless the owner chose to include
    locations, nothing about one: neither where the photo was taken nor whether the file knows
    (07 section 8)."""
    rows = [
        to_row(
            f.asset,
            f.proxy_status,
            _versions(f.objects),
            _pair_of(f),
            (f.camera_make, f.camera_model),
        )
        for f in found
    ]
    if viewer_library is not None:
        foreign = {
            f.asset.id: f.asset.library_id for f in found if f.asset.library_id != viewer_library
        }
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
    found = [Found(*row) for row in result.tuples()]
    return await build_rows(db, found, viewer_library=viewer_library)
