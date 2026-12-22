"""The ``metadata`` stage: read the original, resolve the capture date, store what it says.

Reads the decrypted original with ranged reads (``EncryptedStore.get_range``), only the bytes the
parser needs, never the whole file for the formats that keep metadata at the start or in a
``moov``/``meta`` box. Writes, in the job's transaction:

* ``asset_metadata``: the sanitized tag dump (binary dropped, size capped), the parser version and
  typed columns (lens, exposure, ISO, focal length, GPS direction, stored dimensions);
* ``assets``: capture date (``taken_at_local``, ``tz_offset_min``, ``taken_at_utc``,
  ``taken_at_source``, ``taken_at_confidence``), GPS, camera, orientation, dimensions (when the
  thumbnail stage has not set them), duration, video codec and audio flag;
* a ``place`` job, when the asset has a position (``openphotos.jobs.places``).

An asset whose date the user edited (``taken_at_source = 'user'``) keeps its date. A file that is
none of the supported formats gets the fallback date (file name, upload hint, upload time), that
is committed, and then the job fails permanently so it is visible rather than silently skipped.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetMetadata, Camera, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.places import queue_place
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.stages import STAGE_METADATA
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.dates import Stamp
from openphotos.library.locations import Position
from openphotos.media.cameras import normalize_camera, normalize_lens
from openphotos.media.dates import ResolvedDate, TzLookup, resolve_capture_date
from openphotos.media.extract import (
    PARSER_VERSION,
    Extracted,
    extract_metadata,
    sanitize_raw,
)
from openphotos.media.pairing import link_pair
from openphotos.storage.types import ByteRange

EXTRACT_TIMEOUT = 90.0  # seconds for all reads and parsing of one file
MAX_READ = 64 * 1024 * 1024  # no single ranged read is larger than this

# Optional hook: ``(lat, lon, local) -> offset minutes``, e.g. backed by timezonefinder. Not set
# by default (see media/dates.py).
tz_lookup: TzLookup | None = None


def _parse_hint(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@register(STAGE_METADATA, version=PARSER_VERSION, concurrency=4, timeout=120)
async def metadata(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("metadata job has no asset")
    session = ctx.session
    asset = (
        await session.execute(select(Asset).where(Asset.id == ctx.job.asset_id).with_for_update())
    ).scalar_one_or_none()
    if asset is None:
        raise PermanentError("asset no longer exists")
    original = (
        await session.execute(
            select(StoredObject)
            .where(StoredObject.asset_id == asset.id, StoredObject.role == "original")
            .order_by(StoredObject.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if original is None:
        raise PermanentError("asset has no stored original")

    client_modified = _parse_hint(ctx.job.payload.get("client_modified_at"))
    kek = await ctx.keyring.library_kek(
        SqlKeyRepository(session), asset.library_id, original.library_key_version
    )
    encrypted = EncryptedStore(await ctx.object_store())  # the bucket the API writes to
    expect = Expect.for_kek(
        kek,
        role=Role.from_label(original.role),
        object_id=uuid.UUID(original.key.rsplit("/", 1)[-1]),
    )
    size = original.plaintext_bytes

    async def read(offset: int, length: int) -> bytes:
        length = min(length, MAX_READ, size - offset)
        if offset < 0 or length <= 0:
            return b""
        stream = await encrypted.get_range(
            original.key,
            ByteRange(offset, offset + length - 1),
            kek=kek,
            expect=expect,
            header=original.crypto_header,
            plaintext_bytes=size,
        )
        return b"".join([chunk async for chunk in stream])

    extracted = await asyncio.wait_for(extract_metadata(read, size), EXTRACT_TIMEOUT)

    resolved = resolve_capture_date(
        extracted.dates,
        file_name=asset.file_name,
        client_modified_at=client_modified,
        uploaded_at=asset.uploaded_at or datetime.now(UTC),
        tz_lookup=tz_lookup,
    )
    ctx.log.info(
        "metadata extracted",
        extra={
            "format": extracted.format,
            "date_source": resolved.source.value,
            "confidence": resolved.confidence.value,
            "errors": len(extracted.errors),
        },
    )
    await _store(ctx, asset, extracted, resolved)
    if not extracted.recognized:
        # Keep the fallback date, then fail for good: retrying cannot make the bytes parseable.
        await session.commit()
        reason = "; ".join(extracted.errors) or "unrecognized file"
        raise PermanentError(f"cannot read metadata: {reason}"[:500])


async def _camera_id(ctx: JobContext, asset: Asset, x: Extracted) -> uuid.UUID | None:
    make, model = normalize_camera(x.make, x.model)
    if not make and not model:
        return None
    lens = normalize_lens(x.lens)
    insert = (
        pg_insert(Camera)
        .values(id=uuid7(), library_id=asset.library_id, make=make, model=model, lens=lens)
        .on_conflict_do_nothing(index_elements=["library_id", "make", "model", "lens"])
    )
    await ctx.session.execute(insert)
    return (
        await ctx.session.execute(
            select(Camera.id).where(
                Camera.library_id == asset.library_id,
                Camera.make == make,
                Camera.model == model,
                Camera.lens == lens,
            )
        )
    ).scalar_one()


async def _store(ctx: JobContext, asset: Asset, x: Extracted, date: ResolvedDate) -> None:
    session = ctx.session
    values: dict[str, Any] = {
        "raw": sanitize_raw(x.raw),
        "parser_version": PARSER_VERSION,
        "lens": normalize_lens(x.lens) or None,
        "software": x.software,
        "exposure_time_s": x.exposure_time,
        "f_number": x.f_number,
        "iso": x.iso,
        "focal_length_mm": x.focal_length,
        "focal_length_35mm": x.focal_length_35mm,
        "gps_direction": x.gps.direction if x.gps else None,
        "width": x.width,
        "height": x.height,
    }
    if x.recognized:  # an unreadable file says nothing, also not that it has no position
        values["gps_original"] = (
            Position(x.gps.lat, x.gps.lon, x.gps.alt).snapshot() if x.gps else None
        )
    upsert = pg_insert(AssetMetadata).values(
        asset_id=asset.id, library_id=asset.library_id, **values
    )
    await session.execute(upsert.on_conflict_do_update(index_elements=["asset_id"], set_=values))

    if asset.taken_at_source != "user":
        asset.taken_at_local = date.taken_at_local
        asset.tz_offset_min = date.tz_offset_min
        asset.taken_at_utc = date.taken_at_utc
        asset.taken_at_source = date.source.value
        asset.taken_at_confidence = date.confidence.value
    else:
        # The user's date stays; what the file says now becomes the value "Revert" restores.
        asset.taken_at_original = Stamp(
            date.taken_at_local, date.tz_offset_min, date.taken_at_utc
        ).snapshot(date.source.value, date.confidence.value)
    if x.gps and asset.gps_source != "user":  # the user's stays (OP-047), gps_original has this one
        asset.gps_lat, asset.gps_lon, asset.gps_alt = x.gps.lat, x.gps.lon, x.gps.alt
        asset.gps_source = "exif"
    if x.orientation:
        asset.orientation = x.orientation
    size = x.oriented_size()
    if size and asset.width is None:  # the thumbnail stage, when it runs, has the final say
        asset.width, asset.height = size
    if x.duration_ms is not None:
        asset.duration_ms = x.duration_ms
    if x.video_codec:
        asset.video_codec = x.video_codec
    if x.has_audio is not None:
        asset.has_audio = x.has_audio
    camera = await _camera_id(ctx, asset, x)
    if camera is not None:
        asset.camera_id = camera
    await session.flush()
    partner = await link_pair(session, asset)  # RAW+JPEG of one shot (OP-027)
    if partner is not None:
        ctx.log.info("paired", extra={"partner": str(partner.id), "raw": asset.is_raw})
    if asset.gps_lat is not None and asset.gps_lon is not None:
        await queue_place(session, asset)  # after pairing: it places both files
