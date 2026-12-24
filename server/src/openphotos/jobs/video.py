"""The ``video`` stage: probe, poster frame and H.264 proxy of a video (OP-028).

Order of work, each step committed on its own so that the grid shows a tile long before a long
transcode ends:

1. The decrypted original is streamed into a private scratch directory (``jobs/scratch.py``;
   encryption design 7.3 and the README "Video" explain why a video cannot stay in memory).
2. ``ffprobe`` (sandboxed child, deadline, demuxer allow-list; ``openphotos.media.ffmpeg``) gives
   duration, codecs, size with the rotation applied, frame rate, bitrate, HDR and audio. They go to
   ``assets`` (width, height, duration_ms, video_codec, has_audio) and ``asset_videos``.
3. One frame at 10 % of the duration, upright and tone-mapped to SDR if the video is HDR, goes
   through the photo pipeline (``openphotos.media.sandbox.decode``): ``thumb256``, ``thumb_s``,
   ``thumb_m``, ``poster`` (WebP, 2048 px), ``preview2048`` (eager mode), ThumbHash, dHash and
   colour. ``preview_status`` becomes ``ready``. This is the first commit.
4. The proxy: skipped when the original already plays in a browser (``direct``), when
   ``OPENPHOTOS_VIDEO_PROXY=off`` or when the video is longer than the limit (``skipped``);
   otherwise ``ffmpeg`` makes an H.264 High/AAC MP4 with ``+faststart`` and no metadata, which is
   checked with ffprobe and stored as the encrypted ``video720`` object. This is the second
   commit. Media delivery serves the proxy for the ``video`` variant, or the original for
   ``direct``, ``off`` and ``skipped``.

Large videos are stored whatever their size, and processed as far as the scratch directory allows
(``jobs/scratch.py``, ``capacity``). One that fits there, but not together with a proxy, gets its
poster and thumbnails and no proxy. One that does not fit at all, or is over
``OPENPHOTOS_VIDEO_MAX_ORIGINAL_BYTES``, is not opened: ``preview_status = unsupported`` with
``too_large``, and the job succeeds, because nothing went wrong and trying again would not help.
Both are ``skipped`` with the reason ``size``, so the player gets the original.

A format that nothing here can open is stored the same way, with the reason ``format``: cinema RAW
(``uploads/media.py``, ``NO_DECODER``), of which only the first bytes are read, and any other file
whose codec this ffmpeg has no decoder for.

Everything is replaced, never edited: new objects are written first, the database switches in
one commit, then the old objects are deleted (a crash leaves at worst an unreferenced object), so
a rerun after a crash or after ``rerun_stale`` is safe. Failures name their reason: a poster that
cannot be made sets ``preview_status = failed`` and the job fails for good; a proxy that cannot be
made sets ``proxy_status = failed`` (the poster stays) and the job fails for good, so both show in
the dead-letter list. A missing ffmpeg, a full scratch disk or a lost database connection retry.
"""

import time
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from openphotos.config import Settings
from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetVideo, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.scratch import (
    capacity,
    filesystem_kind,
    job_directory,
    read_file,
    scratch_root,
    write_stream,
)
from openphotos.jobs.stages import STAGE_VIDEO
from openphotos.jobs.thumbs import (
    PREVIEW_STATUS_FAILED,
    PREVIEW_STATUS_READY,
    PREVIEW_STATUS_UNSUPPORTED,
    derived_key,
)
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import ffmpeg as ff
from openphotos.media.containers import container_of
from openphotos.media.derive import to_signed64
from openphotos.media.sandbox import SandboxError, SandboxLimits, decode
from openphotos.ml import features
from openphotos.storage.types import ByteRange
from openphotos.uploads.media import NO_DECODER

# Bump with the poster position, the proxy parameters or the direct-play rule, then call
# ``rerun_stale(stage="video")``. Settings (height, CRF) are not in it: change them and rerun
# with ``enqueue`` for the assets you want redone.
VIDEO_VERSION = "1:poster10:h264high-crf:aac128"
PROGRESS_EVERY = 30.0  # seconds between progress log lines


class _Failed(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Undecodable(Exception):  # noqa: N818
    """The file is sound and ffmpeg has no decoder for its pictures."""

    def __init__(self, probe: ff.Probe) -> None:
        super().__init__("no decoder")
        self.probe = probe


def _mib(n: int) -> int:
    return n * 1024 * 1024


async def _open_original(
    ctx: JobContext,
    store: EncryptedStore,
    asset: Asset,
    original: StoredObject,
    *,
    first: int | None = None,
) -> AsyncIterator[bytes]:
    """The decrypted original, or only its ``first`` bytes."""
    kek = await ctx.keyring.library_kek(
        SqlKeyRepository(ctx.session), asset.library_id, original.library_key_version
    )
    expect = Expect.for_kek(
        kek,
        role=Role.from_label(original.role),
        object_id=uuid.UUID(original.key.rsplit("/", 1)[-1]),
    )
    if first is not None:
        return await store.get_range(
            original.key,
            ByteRange(0, first - 1),
            kek=kek,
            expect=expect,
            header=original.crypto_header,
            plaintext_bytes=original.plaintext_bytes,
        )
    return await store.get(
        original.key,
        kek=kek,
        expect=expect,
        header=original.crypto_header,
        plaintext_bytes=original.plaintext_bytes,
    )


async def _save_facts(
    ctx: JobContext,
    asset: Asset,
    probe: ff.Probe,
    status: str,
    reason: str | None,
) -> None:
    values: dict[str, Any] = {
        "container": probe.container,
        "video_profile": probe.video_profile,
        "pix_fmt": probe.pix_fmt,
        "audio_codec": probe.audio_codec,
        "fps": probe.fps,
        "fps_variable": probe.fps_variable,
        "bitrate_bps": probe.bit_rate,
        "rotation": probe.rotation,
        "hdr": probe.hdr,
        "proxy_status": status,
        "proxy_reason": reason,
    }
    upsert = pg_insert(AssetVideo).values(asset_id=asset.id, library_id=asset.library_id, **values)
    await ctx.session.execute(
        upsert.on_conflict_do_update(index_elements=["asset_id"], set_=values)
    )
    asset.width, asset.height = probe.width, probe.height
    if probe.duration_ms is not None:
        asset.duration_ms = probe.duration_ms
    asset.video_codec = probe.video_codec
    asset.has_audio = probe.audio_index is not None


async def _set_status(ctx: JobContext, asset: Asset, status: str, reason: str | None) -> None:
    row = await ctx.session.get(AssetVideo, asset.id)
    if row is None:
        row = AssetVideo(
            asset_id=asset.id, library_id=asset.library_id, proxy_status=status, proxy_reason=reason
        )
        ctx.session.add(row)
    row.proxy_status, row.proxy_reason = status, reason
    await ctx.session.flush()


async def _put_object(
    store: EncryptedStore,
    kek: Kek,
    asset: Asset,
    role: Role,
    body: bytes | AsyncIterable[bytes],
    size: int,
) -> StoredObject:
    object_id = uuid7()
    key = derived_key(object_id)
    stored = await store.put(key, body, kek=kek, role=role, object_id=object_id, size=size)
    return StoredObject(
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


async def _replace(
    ctx: JobContext, asset: Asset, roles: list[str], new: list[StoredObject]
) -> list[str]:
    """Swap the rows of ``roles`` for ``new`` in the open transaction; returns the old keys."""
    old = (
        (
            await ctx.session.execute(
                select(StoredObject).where(
                    StoredObject.asset_id == asset.id, StoredObject.role.in_(roles)
                )
            )
        )
        .scalars()
        .all()
    )
    if old:
        await ctx.session.execute(
            delete(StoredObject).where(StoredObject.id.in_([o.id for o in old]))
        )
    ctx.session.add_all(new)
    return [o.key for o in old]


async def _delete_quietly(ctx: JobContext, store: EncryptedStore, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await store.store.delete(keys)
    except Exception:
        ctx.log.warning("could not delete replaced video objects", extra={"keys": len(keys)})


async def _lock(ctx: JobContext, asset_id: uuid.UUID) -> Asset:
    asset = await ctx.session.get(Asset, asset_id, with_for_update=True, populate_existing=True)
    if asset is None:
        raise PermanentError("asset no longer exists")
    return asset


async def _fail_preview(ctx: JobContext, asset: Asset, code: str, message: str) -> None:
    """Record why there is no poster, commit that, then fail the job for good."""
    asset = await _lock(ctx, asset.id)
    has_thumb = await ctx.session.scalar(
        select(StoredObject.id)
        .where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
        .limit(1)
    )
    if has_thumb is None:  # a rerun that fails keeps the derivatives it already has
        asset.preview_status = PREVIEW_STATUS_FAILED
        asset.preview_error = code
    await ctx.session.commit()
    ctx.log.warning("video failed", extra={"code": code, "detail": message[:200]})
    raise PermanentError(f"{code}: {message}"[:500])


async def _store_only(
    ctx: JobContext, asset: Asset, reason: str, error: str, probe: ff.Probe | None = None
) -> None:
    """Nothing can be made from it here: say why on the asset. The original is stored, and the
    ``video`` variant is the original."""
    asset = await _lock(ctx, asset.id)
    has_thumb = await ctx.session.scalar(
        select(StoredObject.id)
        .where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
        .limit(1)
    )
    if has_thumb is None:  # a rerun on a smaller worker keeps what a larger one made
        if probe is None:
            await _set_status(ctx, asset, "skipped", reason)
        else:
            await _save_facts(ctx, asset, probe, "skipped", reason)
        asset.preview_status = PREVIEW_STATUS_UNSUPPORTED
        asset.preview_error = error


async def _no_decoder(
    ctx: JobContext, store: EncryptedStore, asset: Asset, original: StoredObject
) -> None:
    """A format nothing here can open. Its first bytes must still be what its name says; the rest,
    often tens of gigabytes, stays in the bucket."""
    stream = await _open_original(ctx, store, asset, original, first=ff.HEAD_BYTES)
    head = b"".join([chunk async for chunk in stream])
    if container_of(head) != ("r3d" if asset.mime == "video/x-r3d" else "mov"):
        return await _fail_preview(ctx, asset, "unsupported", f"this is not {asset.mime}")
    await _store_only(ctx, asset, "format", "format")
    ctx.log.info("no decoder for this format; the original is stored", extra={"mime": asset.mime})


def _memory(settings: Settings) -> int:
    return _mib(settings.video_memory_mb)


async def _poster(
    ctx: JobContext, workdir: Path, ffmpeg_path: str, demuxer: str, probe: ff.Probe
) -> bytes:
    """The poster frame as PNG bytes (at most 2048 px, upright, SDR)."""
    settings = ctx.settings
    out = workdir / "poster.png"
    attempts: list[tuple[float, bool]] = []
    at = ff.poster_time(probe)
    attempts.append((at, probe.hdr))
    if probe.hdr:
        attempts.append((at, False))  # no zscale in this build: washed out beats nothing
    if at > 0:
        attempts.append((0.0, False))
    last: ff.ToolError | None = None
    for position, tonemap in attempts:
        out.unlink(missing_ok=True)
        command = ff.poster_command(
            ffmpeg_path,
            demuxer,
            probe,
            at=position,
            threads=settings.video_threads,
            tonemap=tonemap,
        )
        result = await ff.run_tool(
            command,
            cwd=workdir,
            timeout=120.0,
            threads=settings.video_threads,
            max_file_bytes=_mib(256),
            memory_bytes=_memory(settings),
        )
        if result.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return out.read_bytes()
        last = ff.failure(result, "ffmpeg") if result.returncode != 0 else None
        if result.stderr:
            ctx.log.debug("poster attempt failed", extra={"stderr": result.stderr[-300:]})
    raise last or ff.ToolError("corrupt", "ffmpeg found no frame to use as a poster")


async def _transcode(
    ctx: JobContext, workdir: Path, ffmpeg_path: str, ffprobe_path: str, demuxer: str,
    probe: ff.Probe,
) -> Path:  # fmt: skip
    settings = ctx.settings
    out = workdir / "proxy.mp4"
    total = probe.duration_s
    timeout = ff.transcode_timeout(probe, settings)
    started = time.monotonic()
    state = {"last": started}

    def progress(line: str) -> None:
        if not line.startswith("out_time_us=") and not line.startswith("out_time_ms="):
            return
        now = time.monotonic()
        if now - state["last"] < PROGRESS_EVERY:
            return
        state["last"] = now
        try:
            seconds = int(line.split("=", 1)[1]) / 1_000_000
        except ValueError:
            return
        extra: dict[str, Any] = {"seconds": round(seconds), "elapsed": round(now - started)}
        if total:
            extra["percent"] = min(99, round(100 * seconds / total))
        ctx.log.info("transcoding", extra=extra)

    attempts = [True, False] if probe.hdr else [False]
    last: ff.ToolError | None = None
    made_it = False
    for n, tonemap in enumerate(attempts):
        out.unlink(missing_ok=True)
        result = await ff.run_tool(
            ff.proxy_command(ffmpeg_path, demuxer, probe, settings, tonemap=tonemap),
            cwd=workdir,
            timeout=timeout,
            threads=settings.video_threads,
            max_file_bytes=ff.proxy_size_cap(probe, settings),
            on_stdout_line=progress,
            memory_bytes=_memory(settings),
        )
        if result.returncode == 0 and out.exists() and out.stat().st_size > 0:
            made_it = True
            break
        last = ff.failure(result, "ffmpeg")
        if last.code in ("unavailable", "memory") or n == len(attempts) - 1:
            break
        ctx.log.warning(
            "tone mapping failed, retrying without", extra={"stderr": result.stderr[-300:]}
        )
    if not made_it:
        raise last or ff.ToolError("failed", "ffmpeg wrote no proxy")
    # Trust nothing: the proxy must itself be a readable H.264 video of about the same length.
    check = await ff.run_tool(
        ff.probe_command(ffprobe_path, "mov", "proxy.mp4"),
        cwd=workdir,
        timeout=settings.video_probe_timeout_seconds,
        max_file_bytes=_mib(1),
        memory_bytes=_memory(settings),
    )
    if check.returncode != 0:
        raise ff.ToolError("failed", "the proxy cannot be read back", stderr=check.stderr)
    made = ff.parse_probe(check.stdout)
    if made.video_codec != "h264" or (
        total and (made.duration_s is None or made.duration_s < total * 0.5 - 1)
    ):
        raise ff.ToolError("failed", "the proxy is not the video that was asked for")
    return out


@register(
    STAGE_VIDEO,
    version=VIDEO_VERSION,
    concurrency=1,
    timeout=86400,
    lease=timedelta(hours=2),
    decodes=True,
)
async def video(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("video job has no asset")
    settings = ctx.settings
    session = ctx.session
    asset = await session.get(Asset, ctx.job.asset_id)
    if asset is None:
        raise PermanentError("asset no longer exists")
    if asset.kind != "video":
        raise PermanentError("asset is not a video")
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
    if asset.mime in NO_DECODER:
        return await _no_decoder(ctx, EncryptedStore(await ctx.object_store()), asset, original)
    size = original.plaintext_bytes
    room = capacity(settings)
    # The poster and other small files, then the proxy: rarely more than the original.
    need = size + _mib(64)
    need_with_proxy = need + min(size, 4 * 1024**3)
    if size > settings.video_max_original_bytes or need > room:
        await _store_only(ctx, asset, "size", "too_large")
        ctx.log.warning(
            "video too large to process here; the original is stored",
            extra={"bytes": size, "scratch_capacity": room},
        )
        return
    with_proxy = need_with_proxy <= room
    try:
        ffmpeg_path = ff.find_tool(settings.ffmpeg_path)
        ffprobe_path = ff.find_tool(settings.ffprobe_path)
    except ff.ToolError as exc:  # not the file's fault: retry after the image is fixed
        raise RuntimeError(exc.message) from None

    store = EncryptedStore(await ctx.object_store())
    await session.commit()  # no transaction stays open while it waits its turn
    try:
        # The slot first, then the disk space: a video that waited with its claim would keep
        # large photos out of the scratch directory for as long as the wait takes.
        async with ctx.decoder(long=True):
            with job_directory(
                settings, need_bytes=need_with_proxy if with_proxy else need
            ) as workdir:
                ctx.log.info(
                    "video started",
                    extra={
                        "bytes": size,
                        "room_for_proxy": with_proxy,
                        "scratch": filesystem_kind(scratch_root(settings)),
                    },
                )
                await _process(
                    ctx, store, asset, original, workdir, ffmpeg_path, ffprobe_path, with_proxy
                )
    except _Failed as exc:
        await _fail_preview(ctx, asset, exc.code, exc.message)
    except _Undecodable as exc:
        await _store_only(ctx, asset, "format", "format", exc.probe)
        ctx.log.warning(
            "no decoder for this codec; the original is stored",
            extra={"container": exc.probe.container, "codec": exc.probe.video_codec},
        )


async def _queue_next(ctx: JobContext, asset_id: uuid.UUID) -> None:
    """Smart search and people look at the proxy when there is one, so they come after it."""
    await features.queue_new(
        ctx.session, ctx.settings, asset_id, priority=max(queue.PRIORITY_ML, ctx.job.priority)
    )


async def _process(
    ctx: JobContext,
    store: EncryptedStore,
    asset: Asset,
    original: StoredObject,
    workdir: Path,
    ffmpeg_path: str,
    ffprobe_path: str,
    with_proxy: bool,
) -> None:
    settings = ctx.settings
    session = ctx.session

    # 1. The decrypted original, in the scratch directory.
    source = workdir / ff.INPUT_NAME
    try:
        stream = await _open_original(ctx, store, asset, original)
        await session.commit()  # no transaction stays open while the file is written and probed
        await write_stream(source, stream, limit=settings.video_max_original_bytes)
    except OverflowError:
        raise _Failed("too_large", "the original is larger than it was stored") from None
    with source.open("rb") as f:
        head = f.read(ff.HEAD_BYTES)
    demuxer = ff.detect_demuxer(head, asset.mime)
    if demuxer is None:
        raise _Failed("unsupported", "the content is not a video of a type this server opens")

    # 2. Probe.
    try:
        result = await ff.run_tool(
            ff.probe_command(ffprobe_path, demuxer),
            cwd=workdir,
            timeout=settings.video_probe_timeout_seconds,
            max_file_bytes=_mib(1),
            memory_bytes=_memory(settings),
        )
        if result.returncode != 0:
            raise ff.failure(result, "ffprobe")
        probe = ff.parse_probe(result.stdout)
    except ff.ToolError as exc:
        if exc.code == "unavailable":
            raise RuntimeError(exc.message) from None
        raise _Failed(exc.code, exc.message) from None
    if probe.video_codec is None:
        raise _Undecodable(probe)
    faststart = demuxer == "mov" and ff.moov_first(source)
    plan = ff.plan_proxy(
        probe,
        brand=ff.major_brand(head),
        size=original.plaintext_bytes,
        faststart=faststart,
        settings=settings,
    )
    if plan.status == "transcode" and not with_proxy:
        plan = ff.ProxyPlan("skipped", "size")
    ctx.log.info(
        "video probed",
        extra={
            "codec": probe.video_codec,
            "width": probe.width,
            "height": probe.height,
            "rotation": probe.rotation,
            "duration_ms": probe.duration_ms,
            "hdr": probe.hdr,
            "audio": probe.audio_codec,
            "plan": plan.status,
            "reason": plan.reason,
        },
    )

    # 3. Poster, thumbnail and preview from one frame.
    try:
        png = await _poster(ctx, workdir, ffmpeg_path, demuxer, probe)
        limits = SandboxLimits(
            timeout=settings.decode_timeout_seconds,
            memory_bytes=settings.decode_memory_mb * 1024 * 1024,
            max_pixels=settings.decode_max_pixels,
        )
        derived = (await decode(png, limits, want_preview=True)).derived
    except ff.ToolError as exc:
        if exc.code == "unavailable":
            raise RuntimeError(exc.message) from None
        if exc.code == "undecodable":
            raise _Undecodable(probe) from None
        raise _Failed(exc.code, exc.message) from None
    except SandboxError as exc:
        if exc.code == "unavailable":
            raise RuntimeError(f"image decoder unavailable: {exc.message}") from None
        raise _Failed(exc.code, exc.message) from None
    del png
    if derived.preview is None:
        raise _Failed("internal", "the decoder returned no preview")
    kek = await ctx.keyring.library_kek(SqlKeyRepository(session), asset.library_id)
    new_rows: list[StoredObject] = []
    roles = [(Role.THUMB256, derived.thumb), (Role.POSTER, derived.preview)]
    roles += [(Role.from_label(t.name), t.data) for t in derived.sized]
    if settings.previews == "eager":
        roles.append((Role.PREVIEW2048, derived.preview))
    try:
        for role, body in roles:
            new_rows.append(await _put_object(store, kek, asset, role, body, len(body)))
        asset = await _lock(ctx, asset.id)
        old_keys = await _replace(ctx, asset, [r.label for r, _ in roles], new_rows)
        pending = plan.status == "transcode"
        await _save_facts(
            ctx,
            asset,
            probe,
            "pending" if pending else plan.status,
            None if pending else plan.reason,
        )
        if not pending:  # a proxy from an earlier run must not shadow the original
            old_keys += await _replace(ctx, asset, ["video720"], [])
        asset.thumbhash = derived.thumbhash
        asset.phash = to_signed64(derived.phash)
        asset.dominant_color = derived.color
        asset.preview_status = PREVIEW_STATUS_READY
        asset.preview_error = None
        if not pending:
            await _queue_next(ctx, asset.id)
        await session.commit()
    except BaseException:
        await session.rollback()
        await _delete_quietly(ctx, store, [r.key for r in new_rows])
        raise
    await _delete_quietly(ctx, store, old_keys)
    ctx.log.info("video poster made", extra={"objects": len(new_rows)})
    if plan.status != "transcode":
        return

    # 4. Proxy.
    try:
        proxy = await _transcode(ctx, workdir, ffmpeg_path, ffprobe_path, demuxer, probe)
    except ff.ToolError as exc:
        if exc.code == "unavailable":
            raise RuntimeError(exc.message) from None
        await _set_status(ctx, asset, "failed", exc.code)
        await _queue_next(ctx, asset.id)
        await session.commit()
        ctx.log.warning("proxy failed", extra={"code": exc.code, "stderr": exc.stderr[-300:]})
        raise PermanentError(f"{exc.code}: {exc.message}"[:500]) from None
    size = proxy.stat().st_size
    row: StoredObject | None = None
    try:
        row = await _put_object(store, kek, asset, Role.VIDEO720, read_file(proxy), size)
        asset = await _lock(ctx, asset.id)
        old_keys = await _replace(ctx, asset, ["video720"], [row])
        await _set_status(ctx, asset, "ready", None)
        await _queue_next(ctx, asset.id)
        await session.commit()
    except BaseException:
        await session.rollback()
        if row is not None:
            await _delete_quietly(ctx, store, [row.key])
        raise
    await _delete_quietly(ctx, store, old_keys)
    ctx.log.info(
        "video proxy made", extra={"bytes": size, "source_bytes": original.plaintext_bytes}
    )
