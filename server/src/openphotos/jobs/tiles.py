"""The ``tiles`` stage: a deep-zoom pyramid for a large photo (OP-039), and its backfill.

Which photos: ``kind = 'photo'`` whose long edge (``assets.width``/``height``, known once the
``thumb`` stage has run) is above ``tiles_min_long_edge`` (4096 px). ``thumb`` queues this stage
for such photos when it succeeds; ``tiles-backfill`` queues it for photos that predate it.

How:

1. The original goes to the sandboxed decoder child as for thumbnails (``jobs/thumbs.py``): in
   memory up to ``decode_max_original_bytes``, else decrypted into a private scratch file that is
   removed when the job ends (scratch is only ever used during the job). For a RAW whose embedded
   JPEG is the camera's full-size rendering, ranged reads find it and only that JPEG is sent; any
   other RAW is sent whole and the child develops it (``media/tiles.py`` says which picture).
2. The child builds the pyramid (``media/tiles.py``) and streams the tiles back; the job
   encrypts them **as they arrive** into one new object, the pack (``d/<2 hex>/<object id>``,
   OPHE role ``tiles``, a fresh data key), so neither process holds the whole pyramid and no
   plaintext tile touches the disk.
3. One transaction switches the asset to the new pack: the old ``tiles`` row is deleted (its
   ``asset_tiles`` row goes with it), the new ``stored_objects`` and ``asset_tiles`` rows are
   inserted, then the old pack is deleted from the bucket. A crash leaves the old pyramid or the
   new one, plus at worst an unreferenced object for the orphan sweep.

Why one object per photo and not one per tile (server/README.md "Deep zoom", codecs.md 10): a
60 MP photo has about 350 tiles. As objects that is 350 PUTs, 350 ``stored_objects`` rows and 350
change-feed trigger runs per photo; as a pack it is one object, one row and one ranged GET per
tile, with OPHE's 64 KiB chunks giving random access.

Failures: a picture the decoder cannot read fails the job for good (``PermanentError``, visible
in the dead-letter list) and the photo simply has no ``tiles`` variant; the viewer then stops at
the preview. A RAW with nothing worth tiling (LibRaw does not know the camera and the embedded
JPEG is small) succeeds without tiles.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedObject, EncryptedStore
from openphotos.db.models import Asset, AssetTile, Job, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.scratch import job_directory, write_stream
from openphotos.jobs.stages import STAGE_TILES, STAGE_TILES_BACKFILL
from openphotos.jobs.thumbs import derived_key
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import rawscan
from openphotos.media.pyramid import OVERLAP, TILE_SIZE, encode_offsets
from openphotos.media.sandbox import SandboxError, SandboxLimits, TileHeader, make_tiles
from openphotos.media.tiles import EFFORT, FORMAT, FULL_SIZE_RATIO, QUALITY, TileParams
from openphotos.storage.types import ByteRange

# Bump with anything that changes the tiles (size, overlap, format, quality, which picture of a
# RAW); the backfill then makes them again, a batch at a time.
TILES_VERSION = f"1:{TILE_SIZE}+{OVERLAP}:{FORMAT}:q{QUALITY}:e{EFFORT}"
HEADROOM = 1024**3  # of the child's address space, kept free of the in-memory picture budget
SCRATCH_SLACK = 64 * 1024 * 1024
LIVE = ("queued", "running", "succeeded")


def wants_tiles(settings: Settings, kind: str, width: int | None, height: int | None) -> bool:
    """Is this asset big enough for a deep-zoom pyramid (and are pyramids switched on)?"""
    return (
        settings.tiles == "on"
        and kind == "photo"
        and width is not None
        and height is not None
        and max(width, height) > settings.tiles_min_long_edge
    )


async def queue_tiles(
    db: AsyncSession,
    settings: Settings,
    *,
    library_id: uuid.UUID,
    asset_id: uuid.UUID,
    kind: str,
    width: int | None,
    height: int | None,
    priority: int = queue.PRIORITY_TILES,
) -> bool:
    """Queue the ``tiles`` stage for one asset if it needs a pyramid it does not have yet (a job
    at the current version that is queued, running or done counts as having it). Does not
    commit. Returns whether a job was queued."""
    if not wants_tiles(settings, kind, width, height):
        return False
    have = await db.scalar(
        select(Job.id)
        .where(
            Job.asset_id == asset_id,
            Job.stage == STAGE_TILES,
            Job.model_version == TILES_VERSION,
            Job.status.in_(LIVE),
        )
        .limit(1)
    )
    if have is not None:
        return False
    await queue.enqueue(
        db,
        library_id=library_id,
        stage=STAGE_TILES,
        asset_id=asset_id,
        priority=priority,
        version=TILES_VERSION,
    )
    return True


# --- Backfill ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class BackfillResult:
    pending: int  # tiles jobs of the library already queued or running
    queued: int  # jobs queued by this run


async def backfill(
    db: AsyncSession, settings: Settings, library_id: uuid.UUID, *, now: datetime | None = None
) -> BackfillResult:
    """Top the library up to ``tiles_backfill_batch`` queued ``tiles`` jobs, at backfill
    priority, newest photos first. Photos with a job at the current version (whatever its
    outcome) are skipped, so a dead one is not retried forever and a version bump re-tiles
    everything. Does not commit."""
    if settings.tiles != "on":
        return BackfillResult(0, 0)
    pending = int(
        await db.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.library_id == library_id,
                Job.stage == STAGE_TILES,
                Job.status.in_(("queued", "running")),
            )
        )
        or 0
    )
    room = settings.tiles_backfill_batch - pending
    if room <= 0:
        return BackfillResult(pending, 0)
    done = (
        select(Job.id)
        .where(
            Job.asset_id == Asset.id,
            Job.stage == STAGE_TILES,
            Job.model_version == TILES_VERSION,
        )
        .correlate(Asset)
        .exists()
    )
    ids = list(
        await db.scalars(
            select(Asset.id)
            .where(
                Asset.library_id == library_id,
                Asset.kind == "photo",
                Asset.trashed_at.is_(None),
                Asset.purge_requested_at.is_(None),
                Asset.preview_status == "ready",
                func.greatest(Asset.width, Asset.height) > settings.tiles_min_long_edge,
                ~done,
            )
            .order_by(Asset.uploaded_at.desc(), Asset.id.desc())
            .limit(room)
        )
    )
    for asset_id in ids:
        await queue.enqueue(
            db,
            library_id=library_id,
            stage=STAGE_TILES,
            asset_id=asset_id,
            priority=queue.PRIORITY_BACKFILL,
            version=TILES_VERSION,
            now=now,
        )
    return BackfillResult(pending, len(ids))


@register(STAGE_TILES_BACKFILL, version="1", concurrency=1, timeout=600.0)
async def tiles_backfill(ctx: JobContext) -> None:
    result = await backfill(ctx.session, ctx.settings, ctx.job.library_id)
    if result.queued:
        ctx.log.info(
            "deep-zoom backfill queued", extra={"queued": result.queued, "pending": result.pending}
        )


# --- The stage ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Original:
    key: str
    header: bytes
    plaintext_bytes: int
    kek: Kek
    expect: Expect


@dataclass(frozen=True)
class _Input:
    mode: str  # image, raw or embedded
    data: bytes | None
    path: str | None
    hint: dict[str, int | None] | None
    size: int  # bytes sent or opened
    on_disk: bool


def params_for(settings: Settings) -> TileParams:
    return TileParams(
        max_tiles=settings.tiles_max_tiles,
        min_long_edge=settings.tiles_min_long_edge,
        memory_budget=max(512 * 1024**2, settings.decode_memory_mb * 1024**2 - HEADROOM),
    )


def limits_for(settings: Settings, width: int, height: int, inp: _Input) -> SandboxLimits:
    """The deadline grows with the pixels; the address space as for thumbnails (plus the file
    when the child maps it from scratch)."""
    megapixels = width * height / 1e6
    return SandboxLimits(
        timeout=settings.tiles_timeout_seconds + settings.tiles_seconds_per_mp * megapixels,
        memory_bytes=settings.decode_memory_mb * 1024 * 1024 + (inp.size if inp.on_disk else 0),
        max_pixels=settings.decode_max_pixels,
    )


async def _read(store: EncryptedStore, original: _Original, cap: int) -> bytes:
    stream = await store.get(
        original.key,
        kek=original.kek,
        expect=original.expect,
        header=original.header,
        plaintext_bytes=original.plaintext_bytes,
    )
    data = bytearray()
    async for chunk in stream:
        data += chunk
        if len(data) > cap:
            raise SandboxError("too_large", f"the original is over the {cap} byte limit")
    return bytes(data)


async def _read_range(
    store: EncryptedStore, original: _Original, offset: int, length: int
) -> bytes:
    length = min(length, original.plaintext_bytes - offset)
    if offset < 0 or length <= 0:
        return b""
    stream = await store.get_range(
        original.key,
        ByteRange(offset, offset + length - 1),
        kek=original.kek,
        expect=original.expect,
        header=original.header,
        plaintext_bytes=original.plaintext_bytes,
    )
    return b"".join([chunk async for chunk in stream])


@contextlib.asynccontextmanager
async def _input(
    ctx: JobContext,
    store: EncryptedStore,
    original: _Original,
    *,
    is_raw: bool,
    long_edge: int,
) -> AsyncIterator[_Input]:
    settings = ctx.settings
    size = original.plaintext_bytes
    if is_raw:

        async def read(offset: int, length: int) -> bytes:
            return await _read_range(store, original, offset, length)

        source = rawscan.AsyncRangeSource(read, size, asyncio.get_running_loop())
        scan = await asyncio.to_thread(rawscan.scan_raw, source)
        best = scan.best() if scan else None
        if scan is not None and best is not None and best.long_edge >= FULL_SIZE_RATIO * long_edge:
            jpeg = await read(best.offset, best.length)
            ctx.log.info("tiling the raw's full-size jpeg", extra={"bytes": len(jpeg)})
            yield _Input("embedded", jpeg, None, rawscan.hint_of(scan), len(jpeg), False)
            return
    mode = "raw" if is_raw else "image"
    if size > settings.decode_max_scratch_bytes:
        raise SandboxError(
            "too_large", f"the original is over the {settings.decode_max_scratch_bytes} byte limit"
        )
    if size <= settings.decode_max_original_bytes:
        data = await _read(store, original, settings.decode_max_original_bytes)
        yield _Input(mode, data, None, None, len(data), False)
        return
    with job_directory(settings, need_bytes=size + SCRATCH_SLACK) as workdir:
        path = workdir / "input"
        stream = await store.get(
            original.key,
            kek=original.kek,
            expect=original.expect,
            header=original.header,
            plaintext_bytes=size,
        )
        try:
            await write_stream(path, stream, limit=size)
        except OverflowError:
            raise SandboxError("too_large", "the original is larger than it was stored") from None
        yield _Input(mode, None, str(path), None, size, True)


@register(
    STAGE_TILES, version=TILES_VERSION, concurrency=1, timeout=3600.0, lease=timedelta(minutes=15)
)
async def tiles(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("tiles job has no asset")
    session, settings = ctx.session, ctx.settings
    asset_id = ctx.job.asset_id
    asset = await session.scalar(select(Asset).where(Asset.id == asset_id))
    if asset is None or asset.purge_requested_at is not None:
        ctx.log.info("asset gone: no tiles")
        return
    if not wants_tiles(settings, asset.kind, asset.width, asset.height):
        ctx.log.info("no deep zoom for this asset", extra={"w": asset.width, "h": asset.height})
        return
    library_id, is_raw = asset.library_id, bool(asset.is_raw)
    width, height = int(asset.width or 0), int(asset.height or 0)
    stored = await session.scalar(
        select(StoredObject)
        .where(StoredObject.asset_id == asset_id, StoredObject.role == "original")
        .order_by(StoredObject.created_at.desc())
        .limit(1)
    )
    if stored is None:
        raise PermanentError("asset has no stored original")
    repo = SqlKeyRepository(session)
    original_kek = await ctx.keyring.library_kek(repo, library_id, stored.library_key_version)
    original = _Original(
        key=stored.key,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        kek=original_kek,
        expect=Expect.for_kek(
            original_kek,
            role=Role.from_label(stored.role),
            object_id=uuid.UUID(stored.key.rsplit("/", 1)[-1]),
        ),
    )
    kek = await ctx.keyring.library_kek(repo, library_id)
    store = EncryptedStore(await ctx.object_store())
    await session.rollback()  # no transaction (or row lock) held while the decoder works

    object_id = uuid7()
    key = derived_key(object_id)
    params = params_for(settings)

    async def sink(header: TileHeader, body: AsyncIterator[bytes]) -> EncryptedObject:
        return await store.put(
            key, body, kek=kek, role=Role.TILES, object_id=object_id, size=header.total
        )

    started = time.monotonic()
    try:
        async with _input(ctx, store, original, is_raw=is_raw, long_edge=max(width, height)) as inp:
            header, written = await make_tiles(
                inp.data,
                limits_for(settings, width, height, inp),
                params,
                sink,
                mode=inp.mode,
                path=inp.path,
                hint=inp.hint,
            )
    except SandboxError as exc:
        await _delete_quietly(ctx, store, [key])
        if exc.code == "unavailable":
            raise RuntimeError(f"image decoder unavailable: {exc.message}") from None
        if exc.stderr:
            ctx.log.warning("decoder stderr", extra={"stderr": exc.stderr})
        if exc.code == "unsupported" and is_raw:
            ctx.log.info("no full-resolution picture in this raw: no tiles")
            return
        ctx.log.warning("tiles failed", extra={"code": exc.code, "detail": exc.message[:200]})
        raise PermanentError(f"{exc.code}: {exc.message}"[:500]) from None
    except BaseException:
        await _delete_quietly(ctx, store, [key])
        raise
    seconds = time.monotonic() - started
    try:
        old_keys = await _switch(ctx, asset_id, library_id, kek, header, written)
    except BaseException:
        await session.rollback()
        await _delete_quietly(ctx, store, [key])
        raise
    if old_keys is None:  # purged meanwhile
        await _delete_quietly(ctx, store, [key])
        ctx.log.info("asset purged while its tiles were made")
        return
    await _delete_quietly(ctx, store, old_keys)
    ctx.log.info(
        "tiles made",
        extra={
            "source": header.source,
            "width": header.width,
            "height": header.height,
            "tiles": len(header.lengths),
            "bytes": header.total,
            "seconds": round(seconds, 1),
            "replaced": len(old_keys),
        },
    )


async def _switch(
    ctx: JobContext,
    asset_id: uuid.UUID,
    library_id: uuid.UUID,
    kek: Kek,
    header: TileHeader,
    written: EncryptedObject,
) -> list[str] | None:
    """Point the asset at the new pack in one commit. Returns the replaced packs' keys, or None
    when the asset was purged (or marked for purge) meanwhile."""
    session = ctx.session
    asset = await session.scalar(select(Asset).where(Asset.id == asset_id).with_for_update())
    if asset is None or asset.purge_requested_at is not None:
        await session.rollback()
        return None
    old = (
        await session.execute(
            select(StoredObject.id, StoredObject.key).where(
                StoredObject.asset_id == asset_id, StoredObject.role == Role.TILES.label
            )
        )
    ).all()
    if old:  # their asset_tiles row goes with them (ON DELETE CASCADE)
        await session.execute(delete(StoredObject).where(StoredObject.id.in_([o.id for o in old])))
    await session.execute(delete(AssetTile).where(AssetTile.asset_id == asset_id))
    session.add(
        StoredObject(
            id=written.object_id,
            library_id=library_id,
            asset_id=asset_id,
            role=Role.TILES.label,
            key=written.key,
            bytes=written.ciphertext_bytes,
            crypto_header=written.header,
            plaintext_bytes=written.plaintext_bytes,
            library_key_version=kek.version,
        )
    )
    await session.flush()
    session.add(
        AssetTile(
            asset_id=asset_id,
            library_id=library_id,
            object_id=written.object_id,
            width=header.width,
            height=header.height,
            tile_size=header.tile_size,
            overlap=header.overlap,
            format=header.format,
            source=header.source,
            offsets=encode_offsets(header.lengths),
            version=TILES_VERSION,
        )
    )
    await session.commit()
    return [o.key for o in old]


async def _delete_quietly(ctx: JobContext, store: EncryptedStore, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await store.store.delete(keys)
    except Exception:
        ctx.log.warning("could not delete tile packs", extra={"keys": len(keys)})
