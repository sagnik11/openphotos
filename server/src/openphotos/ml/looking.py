"""The pictures a model looks at: a photo's own, and up to three frames of a video.

Everything comes from what the server has made already (thumbnails and previews, the proxy of a
video), so an original is read only for a video that plays as it is. Pictures are opened in the
sandboxed decoder and nowhere else: ``rgb``.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, Library, StoredObject
from openphotos.jobs.registry import JobContext, PermanentError
from openphotos.jobs.scratch import capacity, job_directory, write_stream
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import ffmpeg as ff
from openphotos.media.sandbox import Picture, SandboxError, SandboxLimits, pixels

FRAMES_AT = (1 / 6, 1 / 2, 5 / 6)  # of the duration
SHORT_VIDEO = 2.0  # seconds; a shorter one is looked at once
MIB = 1024 * 1024


@dataclass(frozen=True)
class Look:
    """An asset, its files by role (the newest of each) and their keys."""

    asset_id: uuid.UUID
    library_id: uuid.UUID
    kind: str
    mime: str
    files: dict[str, StoredObject]
    keks: dict[int, Kek]
    key_version: int  # the library's active one

    async def read(self, ctx: JobContext, role: str):  # noqa: ANN201
        """The decrypted file, as a stream."""
        file = self.files[role]
        kek = self.keks[file.library_key_version]
        return await EncryptedStore(await ctx.object_store()).get(
            file.key,
            kek=kek,
            expect=Expect.for_kek(
                kek, role=Role.from_label(role), object_id=uuid.UUID(file.key.rsplit("/", 1)[-1])
            ),
            header=file.crypto_header,
            plaintext_bytes=file.plaintext_bytes,
        )

    def first(self, roles: Sequence[str]) -> str | None:
        return next((r for r in roles if r in self.files), None)


async def load(ctx: JobContext, db: AsyncSession, asset_id: uuid.UUID) -> Look | None:
    """One statement, and one more for each library key that is not in memory yet. None: the asset
    is gone, or in the trash."""
    rows = (
        await db.execute(
            select(Asset.library_id, Asset.kind, Asset.mime, Library.key_version, StoredObject)
            .join(Library, Library.id == Asset.library_id)
            .outerjoin(StoredObject, StoredObject.asset_id == Asset.id)
            .where(Asset.id == asset_id, Asset.trashed_at.is_(None))
            .order_by(StoredObject.created_at)
        )
    ).all()
    if not rows:
        return None
    library_id, kind, mime, active = rows[0][:4]
    files = {file.role: file for *_, file in rows if file is not None}
    repo = SqlKeyRepository(db)
    keks = {
        v: await ctx.keyring.library_kek(repo, library_id, v)
        for v in sorted({f.library_key_version for f in files.values()})
    }
    return Look(asset_id, library_id, kind, mime, files, keks, active)


async def still(ctx: JobContext, look: Look, roles: Sequence[str]) -> bytes:
    """The encoded picture: the first of ``roles`` that is there."""
    role = look.first(roles)
    if role is None:
        raise PermanentError("there is no picture to look at")
    return b"".join([chunk async for chunk in await look.read(ctx, role)])


async def rgb(
    ctx: JobContext, encoded: bytes, *, width: int, height: int, squash: bool = False
) -> Picture:
    """The pixels: made to fit inside ``width`` x ``height``, or with ``squash`` exactly that."""
    settings = ctx.settings
    limits = SandboxLimits(
        timeout=settings.decode_timeout_seconds,
        memory_bytes=settings.decode_memory_mb * MIB,
        max_pixels=settings.decode_max_pixels,
    )
    try:
        return await pixels(encoded, limits, width=width, height=height, squash=squash)
    except SandboxError as exc:
        if exc.code in ("corrupt", "unsupported", "pixel_limit"):
            raise PermanentError(f"{exc.code}: {exc.message}"[:500]) from None
        raise


async def frames(ctx: JobContext, look: Look) -> list[bytes]:
    """Up to three encoded frames of a video, in order. When it cannot be opened here (too large
    for the scratch space, or damaged): the poster."""
    role = look.first(("video720", "original"))
    settings = ctx.settings
    if role is not None:
        size = look.files[role].plaintext_bytes
        need = size + 64 * MIB
        if size <= settings.video_max_original_bytes and need <= capacity(settings):
            try:
                with job_directory(settings, need_bytes=need) as workdir:
                    found = await _frames(ctx, look, role, workdir)
                if found:
                    return found
            except ff.ToolError as exc:
                if exc.code == "unavailable":
                    raise RuntimeError(exc.message) from None
                ctx.log.info("no frames of this video, using its poster", extra={"code": exc.code})
    return [await still(ctx, look, ("poster", "preview2048", "thumb_m", "thumb256"))]


async def _frames(ctx: JobContext, look: Look, role: str, workdir: Path) -> list[bytes]:
    settings = ctx.settings
    ffmpeg, ffprobe = ff.find_tool(settings.ffmpeg_path), ff.find_tool(settings.ffprobe_path)
    memory = settings.video_memory_mb * MIB
    source = workdir / ff.INPUT_NAME
    await write_stream(source, await look.read(ctx, role), limit=look.files[role].plaintext_bytes)
    with source.open("rb") as f:
        head = f.read(ff.HEAD_BYTES)
    demuxer = ff.detect_demuxer(head, "video/mp4" if role == "video720" else look.mime)
    if demuxer is None:
        return []
    result = await ff.run_tool(
        ff.probe_command(ffprobe, demuxer),
        cwd=workdir,
        timeout=settings.video_probe_timeout_seconds,
        max_file_bytes=MIB,
        memory_bytes=memory,
    )
    if result.returncode != 0:
        raise ff.failure(result, "ffprobe")
    probe = ff.parse_probe(result.stdout)
    seconds = probe.duration_s or 0.0
    times = [seconds * at for at in FRAMES_AT] if seconds >= SHORT_VIDEO else [0.0]
    out, found = workdir / "poster.png", list[bytes]()
    for at in times:
        for tonemap in (True, False) if probe.hdr else (False,):
            out.unlink(missing_ok=True)
            result = await ff.run_tool(
                ff.poster_command(
                    ffmpeg, demuxer, probe, at=at, threads=settings.video_threads, tonemap=tonemap
                ),
                cwd=workdir,
                timeout=120.0,
                threads=settings.video_threads,
                max_file_bytes=256 * MIB,
                memory_bytes=memory,
            )
            if result.returncode == 0 and out.exists() and out.stat().st_size:
                found.append(out.read_bytes())
                break
    return found
