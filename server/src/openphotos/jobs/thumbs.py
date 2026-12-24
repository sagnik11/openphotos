"""The ``thumb`` stage: thumbnail, preview, placeholder and perceptual hash of a photo.

How the original reaches the decoder depends on its size and kind:

* up to ``decode_max_original_bytes`` (256 MiB by default): decrypted into memory, never to disk,
  and handed to the sandboxed decoder child (``openphotos.media.sandbox``: separate process,
  deadline, memory limit, no network);
* above that, up to ``decode_max_scratch_bytes`` (4 GiB): streamed, decrypted, into a private
  scratch file (``jobs/scratch.py``: 0700 directory, 0600 file, free-space check, removed in a
  ``finally``, stale sweep; the operator keeps the directory on tmpfs or an encrypted volume,
  README "Heavy files") that the child opens by path with sequential access and shrink-on-load, so
  its memory does not grow with the file;
* a RAW file first tries the cheap way: ranged reads through the decrypting store find the
  largest embedded JPEG (``media/rawscan.py``) and only that byte range is read and sent to the
  child (a few MB of I/O for a 100 MB RAW). Only a RAW without a usable embedded preview (under
  1600 px) is read whole (memory or scratch as above) and developed by LibRaw (``media/raw.py``).

The child's answer is written as:

* encrypted derived objects: ``thumb256`` (256 px WebP, the original thumbnail), the sized set
  ``thumb_s`` and ``thumb_m`` (WebP, short edge 200 and 400 px, ``media/sizes.py``) and, when a
  preview is wanted, ``preview2048`` (2048 px WebP), each under a fresh data key with its own
  ``stored_objects`` row; metadata is stripped, so there is no EXIF or GPS in a derivative;
* on ``assets``: ``width`` and ``height`` after orientation, ``thumbhash`` (placeholder),
  ``phash`` (64-bit dHash, signed bigint), ``dominant_color``, ``preview_status`` and
  ``preview_error``.

While other photos wait for the decoder, only the thumbnails are made, which takes less than half
the time, and the ``preview`` stage (same code, queued behind every waiting thumbnail) adds the
preview. So a big upload fills the grid first. Until then the viewer shows the largest thumbnail.

The database may be far away and a decoder slot is precious, so a job reads what it needs in one
query, holds no connection while it downloads, decodes and uploads, and writes at the end, in the
transaction that completes the job.

Re-running replaces the derivatives: the new objects are written first, the database switches to
them in one commit, and only then are the old objects deleted from the bucket, so a crash leaves
either the old set or the new one, plus at worst an unreferenced object. The handler version
(``DERIVE_VERSION``) changes with the sizes, quality or hashes; ``rerun_stale(stage="thumb")``
re-queues everything made under an older one.

Failures never leave an asset without a reason. ``preview_status`` is ``failed`` with
``preview_error`` one of ``corrupt``, ``pixel_limit``, ``too_large``, ``timeout``, ``memory``,
``crashed`` or ``unsupported`` (the job then fails permanently so it is visible in the dead-letter
list; ``retry_dead`` re-runs it after limits are raised). A RAW that LibRaw does not know (a newer
camera, no usable embedded JPEG) gets ``preview_status = 'unsupported'`` with ``preview_error =
'raw_undecodable'`` and succeeds, so the UI shows a placeholder and the reason; a damaged RAW fails
like any other file. ``assets.preview_source`` says which pixels the derivatives came from
(``image``, ``embedded`` or ``demosaic``). Videos are left alone: the ``video`` stage
(``jobs/video.py``, OP-028) makes their poster, thumbnails and proxy.
"""

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import Any

from sqlalchemy import delete, exists, update

from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.scratch import job_directory, write_stream
from openphotos.jobs.source import Source, load_source
from openphotos.jobs.stages import STAGE_PREVIEW, STAGE_THUMB
from openphotos.media import rawscan
from openphotos.media.derive import DERIVE_VERSION, Derived, to_signed64
from openphotos.media.sandbox import SandboxError, SandboxLimits, SandboxResult, decode
from openphotos.ml import features
from openphotos.storage.types import ByteRange

PREVIEW_STATUS_READY = "ready"
PREVIEW_STATUS_FAILED = "failed"
PREVIEW_STATUS_UNSUPPORTED = "unsupported"
RAW_UNDECODABLE = "raw_undecodable"
EMBEDDED_MIN = 1600  # long edge of an embedded RAW preview worth using (media/raw.py)
SCRATCH_SLACK = 64 * 1024 * 1024  # free space wanted beyond the original itself

WantPreview = Callable[[], bool]  # asked when the decoder is about to start

# In flight, not decoding: with the database 230 ms away, two cores need about this many.
THUMBS_AT_ONCE = 12


def derived_key(object_id: uuid.UUID) -> str:
    """``d/<2 hex>/<object id>``: derived files, apart from originals (``o/``), per 03 section 4."""
    return f"d/{object_id.hex[-2:]}/{object_id}"


async def _read_original(ctx: JobContext, encrypted: EncryptedStore, source: Source) -> bytearray:
    cap = ctx.settings.decode_max_original_bytes
    original = source.original
    stream = await encrypted.get(
        original.key,
        kek=source.original_kek,
        expect=source.expect,
        header=original.crypto_header,
        plaintext_bytes=original.plaintext_bytes,
    )
    data = bytearray()
    async for chunk in stream:
        data += chunk
        if len(data) > cap:
            raise SandboxError("too_large", f"the original is over the {cap} byte limit")
    return data


def _ranged_reader(
    encrypted: EncryptedStore, source: Source
) -> Callable[[int, int], Coroutine[Any, Any, bytes]]:
    """``read(offset, length)`` over the decrypted original: only the 64 KiB chunks that cover
    the range are fetched and decrypted."""
    original, expect = source.original, source.expect
    size = original.plaintext_bytes

    async def read(offset: int, length: int) -> bytes:
        length = min(length, size - offset)
        if offset < 0 or length <= 0:
            return b""
        stream = await encrypted.get_range(
            original.key,
            ByteRange(offset, offset + length - 1),
            kek=source.original_kek,
            expect=expect,
            header=original.crypto_header,
            plaintext_bytes=size,
        )
        return b"".join([chunk async for chunk in stream])

    return read


def _limits_for(ctx: JobContext, size: int, *, on_disk: bool) -> SandboxLimits:
    """The deadline grows with the file, and so does the address space when the child maps the
    file (libvips maps what it reads; the mapping counts against ``RLIMIT_AS``)."""
    settings = ctx.settings
    mib = size / (1024 * 1024)
    return SandboxLimits(
        timeout=settings.decode_timeout_seconds + settings.decode_seconds_per_mb * mib,
        memory_bytes=settings.decode_memory_mb * 1024 * 1024 + (size if on_disk else 0),
        max_pixels=settings.decode_max_pixels,
    )


async def _decode_whole(
    ctx: JobContext,
    encrypted: EncryptedStore,
    source: Source,
    *,
    mode: str,
    want_preview: WantPreview,
) -> SandboxResult:
    """Decode the whole original: from memory up to ``decode_max_original_bytes``, from a
    scratch file up to ``decode_max_scratch_bytes``."""
    settings, original = ctx.settings, source.original
    size = original.plaintext_bytes
    if size > settings.decode_max_scratch_bytes:
        raise SandboxError(
            "too_large", f"the original is over the {settings.decode_max_scratch_bytes} byte limit"
        )
    if size <= settings.decode_max_original_bytes:
        async with ctx.buffer(size):
            data = await _read_original(ctx, encrypted, source)
            async with ctx.decoder():
                return await decode(
                    data,
                    _limits_for(ctx, size, on_disk=False),
                    want_preview=want_preview(),
                    mode=mode,
                )
    try:
        # One file of this size at a time: the whole budget stands for the scratch space.
        async with ctx.buffer(size):
            return await _decode_from_scratch(ctx, encrypted, source, mode, want_preview)
    except OverflowError:
        raise SandboxError("too_large", "the original is larger than it was stored") from None


async def _decode_from_scratch(
    ctx: JobContext,
    encrypted: EncryptedStore,
    source: Source,
    mode: str,
    want_preview: WantPreview,
) -> SandboxResult:
    original = source.original
    size = original.plaintext_bytes
    with job_directory(ctx.settings, need_bytes=size + SCRATCH_SLACK) as workdir:
        path = workdir / "input"
        stream = await encrypted.get(
            original.key,
            kek=source.original_kek,
            expect=source.expect,
            header=original.crypto_header,
            plaintext_bytes=size,
        )
        await write_stream(path, stream, limit=size)
        ctx.log.info("decoding from scratch", extra={"bytes": size})
        async with ctx.decoder():
            return await decode(
                None,
                _limits_for(ctx, size, on_disk=True),
                want_preview=want_preview(),
                mode=mode,
                path=str(path),
            )


async def _decode_raw(
    ctx: JobContext, encrypted: EncryptedStore, source: Source, *, want_preview: WantPreview
) -> SandboxResult:
    """Embedded JPEG by ranged reads when there is one of at least ``EMBEDDED_MIN`` px; else the
    whole file for LibRaw (the child still prefers a smaller embedded JPEG over nothing)."""
    size = source.original.plaintext_bytes
    read = _ranged_reader(encrypted, source)
    ranges = rawscan.AsyncRangeSource(read, size, asyncio.get_running_loop())
    scan = await asyncio.to_thread(rawscan.scan_raw, ranges)
    best = scan.best() if scan else None
    if scan is not None and best is not None and best.long_edge >= EMBEDDED_MIN:
        try:
            async with ctx.buffer(best.length):
                jpeg = await read(best.offset, best.length)
                ctx.log.info(
                    "raw preview by ranged reads",
                    extra={
                        "where": best.where,
                        "preview_bytes": len(jpeg),
                        "scan_bytes": ranges.bytes_read,
                        "original_bytes": size,
                    },
                )
                async with ctx.decoder():
                    result = await decode(
                        jpeg,
                        _limits_for(ctx, len(jpeg), on_disk=False),
                        want_preview=want_preview(),
                        mode="embedded",
                        hint=rawscan.hint_of(scan),
                    )
        except SandboxError as exc:
            if exc.code not in ("corrupt", "unsupported"):
                raise
            ctx.log.info("embedded preview unusable", extra={"code": exc.code})
            jpeg = b""  # its part of the memory budget is given back already
        else:
            return replace(result, derived=replace(result.derived, format="raw"))
    return await _decode_whole(ctx, encrypted, source, mode="raw", want_preview=want_preview)


async def _record_failure(
    ctx: JobContext, asset: Asset, status: str, reason: str, **values: Any
) -> None:
    """Why there is no thumbnail. A rerun that fails keeps the derivatives it already has."""
    has_thumb = exists().where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
    await ctx.session.execute(
        update(Asset)
        .where(Asset.id == asset.id, ~has_thumb)
        .values(preview_status=status, preview_error=reason, **values)
        .execution_options(synchronize_session=False)
    )


async def _fail(ctx: JobContext, asset: Asset, code: str, message: str) -> None:
    """Record why there is no preview, commit that, then fail the job for good."""
    await _record_failure(ctx, asset, PREVIEW_STATUS_FAILED, code)
    await ctx.session.commit()
    ctx.log.warning("thumbnail failed", extra={"code": code, "detail": message[:200]})
    raise PermanentError(f"{code}: {message}"[:500])


async def _mark_unsupported(ctx: JobContext, asset: Asset, reason: str) -> None:
    await _record_failure(ctx, asset, PREVIEW_STATUS_UNSUPPORTED, reason, preview_source=None)
    ctx.log.info("no thumbnail: undecodable", extra={"reason": reason})


@register(
    STAGE_THUMB, version=DERIVE_VERSION, concurrency=THUMBS_AT_ONCE, timeout=1800, decodes=True
)
async def thumb(ctx: JobContext) -> None:
    eager = ctx.settings.previews == "eager"
    asked = bool(ctx.job.payload.get("preview"))
    decoders, mine = ctx.limits.decoders, ctx.job.priority
    # Decided when the decoder is free: is a full round of other photos waiting for it?
    await _derive(ctx, lambda: asked or (eager and decoders.waiting(mine) < decoders.slots))


@register(STAGE_PREVIEW, version=DERIVE_VERSION, concurrency=2, timeout=1800, decodes=True)
async def preview(ctx: JobContext) -> None:
    """The preview of a photo whose thumbnails went ahead."""
    await _derive(ctx, lambda: True, only=Role.PREVIEW2048)


async def _derive(ctx: JobContext, want_preview: WantPreview, *, only: Role | None = None) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError(f"{ctx.job.stage} job has no asset")
    payload = ctx.job.payload
    store = EncryptedStore(await ctx.object_store())
    async with ctx.reader() as db:
        source = await load_source(ctx, db, ctx.job.asset_id)
    if source is None:
        raise PermanentError("asset no longer exists")
    asset = source.asset
    # Videos are the ``video`` stage's (OP-028): poster, thumbnails and proxy come from there.
    if asset.kind == "video" or payload.get("kind") == "video":
        ctx.log.info("video: thumbnails come from the video stage")
        return
    is_raw = bool(asset.is_raw or payload.get("raw"))

    try:
        if is_raw:
            result = await _decode_raw(ctx, store, source, want_preview=want_preview)
        else:
            result = await _decode_whole(
                ctx, store, source, mode="image", want_preview=want_preview
            )
    except SandboxError as exc:
        if exc.code == "unavailable":  # libvips is missing here: retry after a fix, do not mark
            raise RuntimeError(f"image decoder unavailable: {exc.message}") from None
        if exc.stderr:
            ctx.log.warning("decoder stderr", extra={"stderr": exc.stderr})
        if is_raw and exc.code == "unsupported":
            return await _mark_unsupported(ctx, asset, RAW_UNDECODABLE)
        return await _fail(ctx, asset, exc.code, exc.message)
    derived = result.derived
    if result.network == "none":
        ctx.log.debug("decoder ran without a network namespace")

    files = [(Role.THUMB256, derived.thumb)]
    files += [(Role.from_label(t.name), t.data) for t in derived.sized]
    if derived.preview is not None:
        files.append((Role.PREVIEW2048, derived.preview))
    if only is not None:
        files = [(role, body) for role, body in files if role is only]
    rows = await _put_all(ctx, store, source, files)
    if not await _switch(ctx, store, asset, derived, rows):
        await _delete_quietly(ctx, store, [r.key for r in rows])
        ctx.log.info("asset gone while its thumbnails were made")
        return
    if only is None:
        await _queue_next(ctx, asset, derived)
    ctx.log.info(
        "thumbnails made" if only is None else "preview made",
        extra={
            "format": derived.format,
            "source": derived.source,
            "width": derived.width,
            "height": derived.height,
            "preview": derived.preview is not None,
        },
    )


async def _put_all(
    ctx: JobContext, store: EncryptedStore, source: Source, files: list[tuple[Role, bytes]]
) -> list[StoredObject]:
    """Write the files as new objects, all at once. They go again if the job does not commit."""
    named = [(uuid7(), role, body) for role, body in files]

    async def forget() -> None:
        await _delete_quietly(ctx, store, [derived_key(i) for i, _, _ in named])

    ctx.on_rollback(forget)

    async def put(object_id: uuid.UUID, role: Role, body: bytes) -> StoredObject:
        key = derived_key(object_id)
        stored = await store.put(
            key, body, kek=source.kek, role=role, object_id=object_id, size=len(body)
        )
        return StoredObject(
            id=object_id,
            library_id=source.asset.library_id,
            asset_id=source.asset.id,
            role=role.label,
            key=key,
            bytes=stored.ciphertext_bytes,
            crypto_header=stored.header,
            plaintext_bytes=stored.plaintext_bytes,
            library_key_version=source.kek.version,
        )

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(put(*file)) for file in named]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from failed  # its type says whether to retry
    return [task.result() for task in tasks]


async def _switch(
    ctx: JobContext,
    store: EncryptedStore,
    asset: Asset,
    derived: Derived,
    rows: list[StoredObject],
) -> bool:
    """Point the asset at the new files, in the job's transaction; the old ones are deleted once it
    is committed. False when the asset is gone or about to be purged."""
    session = ctx.session
    found = await session.execute(
        update(Asset)
        .where(Asset.id == asset.id, Asset.purge_requested_at.is_(None))
        .values(
            width=derived.width,
            height=derived.height,
            thumbhash=derived.thumbhash,
            phash=to_signed64(derived.phash),
            dominant_color=derived.color,
            preview_status=PREVIEW_STATUS_READY,
            preview_error=None,
            preview_source=derived.source,
        )
        .returning(Asset.id)
        .execution_options(synchronize_session=False)
    )
    if found.first() is None:
        return False
    old_keys = list(
        await session.scalars(
            delete(StoredObject)
            .where(
                StoredObject.asset_id == asset.id,
                StoredObject.role.in_([r.role for r in rows]),
            )
            .returning(StoredObject.key)
            .execution_options(synchronize_session=False)
        )
    )
    session.add_all(rows)
    await session.flush()
    if old_keys:
        ctx.on_commit(lambda: _delete_quietly(ctx, store, old_keys))
    return True


async def _queue_next(ctx: JobContext, asset: Asset, derived: Derived) -> None:
    """What follows the thumbnails, committed with this job's completion."""
    from openphotos.jobs.tiles import queue_tiles  # (jobs.tiles imports this module)

    if derived.preview is None and ctx.settings.previews == "eager":
        await queue.enqueue(
            ctx.session,
            library_id=asset.library_id,
            stage=STAGE_PREVIEW,
            asset_id=asset.id,
            payload={"raw": bool(asset.is_raw or ctx.job.payload.get("raw"))},
            # A rerun of the whole library stays behind new uploads with its previews as well.
            priority=max(queue.PRIORITY_PREVIEW, ctx.job.priority),
            force=True,
        )
    # Deep zoom (OP-039) for large photos.
    await queue_tiles(
        ctx.session,
        ctx.settings,
        library_id=asset.library_id,
        asset_id=asset.id,
        kind=asset.kind,
        width=derived.width,
        height=derived.height,
    )
    # A rerun of the whole library stays behind new uploads with these as well.
    await features.queue_new(
        ctx.session, ctx.settings, asset.id, priority=max(queue.PRIORITY_ML, ctx.job.priority)
    )


async def _delete_quietly(ctx: JobContext, store: EncryptedStore, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await store.store.delete(keys)
    except Exception:
        ctx.log.warning("could not delete replaced derivatives", extra={"keys": len(keys)})
