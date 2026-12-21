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
  ``stored_objects`` row; metadata is stripped, so there
  is no EXIF or GPS in a derivative;
* on ``assets``: ``width`` and ``height`` after orientation, ``thumbhash`` (placeholder),
  ``phash`` (64-bit dHash, signed bigint), ``dominant_color``, ``preview_status`` and
  ``preview_error``.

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

from sqlalchemy import delete, select

from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.scratch import job_directory, write_stream
from openphotos.jobs.stages import STAGE_THUMB
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import rawscan
from openphotos.media.derive import DERIVE_VERSION, to_signed64
from openphotos.media.sandbox import SandboxError, SandboxLimits, SandboxResult, decode
from openphotos.storage.types import ByteRange

PREVIEW_STATUS_READY = "ready"
PREVIEW_STATUS_FAILED = "failed"
PREVIEW_STATUS_UNSUPPORTED = "unsupported"
RAW_UNDECODABLE = "raw_undecodable"
EMBEDDED_MIN = 1600  # long edge of an embedded RAW preview worth using (media/raw.py)
SCRATCH_SLACK = 64 * 1024 * 1024  # free space wanted beyond the original itself


def derived_key(object_id: uuid.UUID) -> str:
    """``d/<2 hex>/<object id>``: derived files, apart from originals (``o/``), per 03 section 4."""
    return f"d/{object_id.hex[-2:]}/{object_id}"


async def _expect(ctx: JobContext, asset: Asset, original: StoredObject):  # noqa: ANN202
    kek = await ctx.keyring.library_kek(
        SqlKeyRepository(ctx.session), asset.library_id, original.library_key_version
    )
    expect = Expect.for_kek(
        kek,
        role=Role.from_label(original.role),
        object_id=uuid.UUID(original.key.rsplit("/", 1)[-1]),
    )
    return kek, expect


async def _read_original(
    ctx: JobContext, encrypted: EncryptedStore, asset: Asset, original: StoredObject
) -> bytes:
    cap = ctx.settings.decode_max_original_bytes
    kek, expect = await _expect(ctx, asset, original)
    stream = await encrypted.get(
        original.key,
        kek=kek,
        expect=expect,
        header=original.crypto_header,
        plaintext_bytes=original.plaintext_bytes,
    )
    data = bytearray()
    async for chunk in stream:
        data += chunk
        if len(data) > cap:
            raise SandboxError("too_large", f"the original is over the {cap} byte limit")
    return bytes(data)


def _ranged_reader(
    ctx: JobContext, encrypted: EncryptedStore, asset: Asset, original: StoredObject
) -> Callable[[int, int], Coroutine[Any, Any, bytes]]:
    """``read(offset, length)`` over the decrypted original: only the 64 KiB chunks that cover
    the range are fetched and decrypted."""
    size = original.plaintext_bytes
    state: dict[str, object] = {}

    async def read(offset: int, length: int) -> bytes:
        length = min(length, size - offset)
        if offset < 0 or length <= 0:
            return b""
        if "kek" not in state:
            state["kek"], state["expect"] = await _expect(ctx, asset, original)
        stream = await encrypted.get_range(
            original.key,
            ByteRange(offset, offset + length - 1),
            kek=state["kek"],  # type: ignore[arg-type]
            expect=state["expect"],  # type: ignore[arg-type]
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
    asset: Asset,
    original: StoredObject,
    *,
    mode: str,
    want_preview: bool,
) -> SandboxResult:
    """Decode the whole original: from memory up to ``decode_max_original_bytes``, from a
    scratch file up to ``decode_max_scratch_bytes``."""
    settings = ctx.settings
    size = original.plaintext_bytes
    if size > settings.decode_max_scratch_bytes:
        raise SandboxError(
            "too_large", f"the original is over the {settings.decode_max_scratch_bytes} byte limit"
        )
    if size <= settings.decode_max_original_bytes:
        data = await _read_original(ctx, encrypted, asset, original)
        return await decode(
            data, _limits_for(ctx, size, on_disk=False), want_preview=want_preview, mode=mode
        )
    kek, expect = await _expect(ctx, asset, original)
    try:
        with job_directory(settings, need_bytes=size + SCRATCH_SLACK) as workdir:
            path = workdir / "input"
            stream = await encrypted.get(
                original.key,
                kek=kek,
                expect=expect,
                header=original.crypto_header,
                plaintext_bytes=size,
            )
            await write_stream(path, stream, limit=size)
            ctx.log.info("decoding from scratch", extra={"bytes": size})
            return await decode(
                None,
                _limits_for(ctx, size, on_disk=True),
                want_preview=want_preview,
                mode=mode,
                path=str(path),
            )
    except OverflowError:
        raise SandboxError("too_large", "the original is larger than it was stored") from None


async def _decode_raw(
    ctx: JobContext,
    encrypted: EncryptedStore,
    asset: Asset,
    original: StoredObject,
    *,
    want_preview: bool,
) -> SandboxResult:
    """Embedded JPEG by ranged reads when there is one of at least ``EMBEDDED_MIN`` px; else the
    whole file for LibRaw (the child still prefers a smaller embedded JPEG over nothing)."""
    size = original.plaintext_bytes
    read = _ranged_reader(ctx, encrypted, asset, original)
    source = rawscan.AsyncRangeSource(read, size, asyncio.get_running_loop())
    scan = await asyncio.to_thread(rawscan.scan_raw, source)
    best = scan.best() if scan else None
    if scan is not None and best is not None and best.long_edge >= EMBEDDED_MIN:
        jpeg = await read(best.offset, best.length)
        ctx.log.info(
            "raw preview by ranged reads",
            extra={
                "where": best.where,
                "preview_bytes": len(jpeg),
                "scan_bytes": source.bytes_read,
                "original_bytes": size,
            },
        )
        try:
            result = await decode(
                jpeg,
                _limits_for(ctx, len(jpeg), on_disk=False),
                want_preview=want_preview,
                mode="embedded",
                hint=rawscan.hint_of(scan),
            )
        except SandboxError as exc:
            if exc.code not in ("corrupt", "unsupported"):
                raise
            ctx.log.info("embedded preview unusable", extra={"code": exc.code})
        else:
            return replace(result, derived=replace(result.derived, format="raw"))
    return await _decode_whole(
        ctx, encrypted, asset, original, mode="raw", want_preview=want_preview
    )


async def _fail(ctx: JobContext, asset: Asset, code: str, message: str) -> None:
    """Record why there is no preview, commit that, then fail the job for good."""
    has_thumb = await ctx.session.scalar(
        select(StoredObject.id)
        .where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
        .limit(1)
    )
    if has_thumb is None:  # a rerun that fails keeps the derivatives it already has
        asset.preview_status = PREVIEW_STATUS_FAILED
        asset.preview_error = code
    await ctx.session.commit()
    ctx.log.warning("thumbnail failed", extra={"code": code, "detail": message[:200]})
    raise PermanentError(f"{code}: {message}"[:500])


async def _mark_unsupported(ctx: JobContext, asset: Asset, reason: str) -> None:
    has_thumb = await ctx.session.scalar(
        select(StoredObject.id)
        .where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
        .limit(1)
    )
    if has_thumb is None:
        asset.preview_status = PREVIEW_STATUS_UNSUPPORTED
        asset.preview_error = reason
        asset.preview_source = None
    await ctx.session.flush()
    ctx.log.info("no thumbnail: undecodable", extra={"reason": reason})


@register(STAGE_THUMB, version=DERIVE_VERSION, concurrency=2, timeout=1800)
async def thumb(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("thumb job has no asset")
    session = ctx.session
    asset = (
        await session.execute(select(Asset).where(Asset.id == ctx.job.asset_id).with_for_update())
    ).scalar_one_or_none()
    if asset is None:
        raise PermanentError("asset no longer exists")
    payload = ctx.job.payload
    # Videos are the ``video`` stage's (OP-028): poster, thumbnails and proxy come from there.
    if asset.kind == "video" or payload.get("kind") == "video":
        ctx.log.info("video: thumbnails come from the video stage")
        return
    is_raw = bool(asset.is_raw or payload.get("raw"))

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

    settings = ctx.settings
    store = EncryptedStore(await ctx.object_store())
    want_preview = settings.previews == "eager" or bool(payload.get("preview"))
    try:
        if is_raw:
            result = await _decode_raw(ctx, store, asset, original, want_preview=want_preview)
        else:
            result = await _decode_whole(
                ctx, store, asset, original, mode="image", want_preview=want_preview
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

    kek = await ctx.keyring.library_kek(SqlKeyRepository(session), asset.library_id)
    new_rows: list[StoredObject] = []
    roles = [(Role.THUMB256, derived.thumb)]
    roles += [(Role.from_label(t.name), t.data) for t in derived.sized]
    if derived.preview is not None:
        roles.append((Role.PREVIEW2048, derived.preview))
    try:
        for role, body in roles:
            object_id = uuid7()
            key = derived_key(object_id)
            stored = await store.put(
                key, body, kek=kek, role=role, object_id=object_id, size=len(body)
            )
            new_rows.append(
                StoredObject(
                    id=object_id,
                    library_id=asset.library_id,
                    asset_id=asset.id,
                    role=role.label,
                    key=key,
                    bytes=stored.ciphertext_bytes,
                    crypto_header=stored.header,
                    plaintext_bytes=stored.plaintext_bytes,
                    library_key_version=kek.version,
                )
            )
        old = (
            (
                await session.execute(
                    select(StoredObject).where(
                        StoredObject.asset_id == asset.id,
                        StoredObject.role.in_([r.label for r, _ in roles]),
                    )
                )
            )
            .scalars()
            .all()
        )
        old_keys = [o.key for o in old]
        if old:
            await session.execute(
                delete(StoredObject).where(StoredObject.id.in_([o.id for o in old]))
            )
        session.add_all(new_rows)
        asset.width, asset.height = derived.width, derived.height
        asset.thumbhash = derived.thumbhash
        asset.phash = to_signed64(derived.phash)
        asset.dominant_color = derived.color
        asset.preview_status = PREVIEW_STATUS_READY
        asset.preview_error = None
        asset.preview_source = derived.source
        await session.commit()  # the database now points at the new set
    except BaseException:
        await session.rollback()
        await _delete_quietly(ctx, store, [r.key for r in new_rows])
        raise
    await _delete_quietly(ctx, store, old_keys)  # after the switch; a failure leaves an orphan
    from openphotos.jobs.tiles import queue_tiles  # (jobs.tiles imports this module)

    # Deep zoom (OP-039) for large photos; committed with this job's completion.
    await queue_tiles(
        session,
        settings,
        library_id=asset.library_id,
        asset_id=asset.id,
        kind=asset.kind,
        width=derived.width,
        height=derived.height,
    )
    ctx.log.info(
        "thumbnails made",
        extra={
            "format": derived.format,
            "source": derived.source,
            "width": derived.width,
            "height": derived.height,
            "preview": derived.preview is not None,
            "replaced": len(old_keys),
        },
    )


async def _delete_quietly(ctx: JobContext, store: EncryptedStore, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await store.store.delete(keys)
    except Exception:
        ctx.log.warning("could not delete replaced derivatives", extra={"keys": len(keys)})
