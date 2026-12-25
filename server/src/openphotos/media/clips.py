"""Pictures and short clips out of a video, without fetching all of it.

An original can have tens of gigabytes, the bucket is 260 ms away and the disk is small. So the
index of the file is read (``mp4index``), the samples that are needed are worked out from it, and
only those are fetched, in a few large ranges (``ranges``). What is fetched becomes a small video of
its own (``mp4cut``):

* **pictures** (``VideoCuts.contact_sheet``, ``VideoCuts.frames``): the small video goes to ffmpeg
  through a pipe, in the sandbox of ``openphotos.media.ffmpeg``. ffmpeg sends bare pixels back, they
  are laid out on one sheet with the time in the corner of each, and the decoder child makes a WebP
  or JPEG of it. Nothing is written to a disk;
* **clips** (``VideoCuts.clip``): the small video *is* the clip. No ffmpeg, no disk: it is sent
  while it is read, like any other file. Its size is known before the first byte.

Files without a usable index (Matroska, AVI, MPEG-TS, MXF, fragmented MP4, odd edit lists) are read
whole if that stays within ``MAX_READ``, and ffmpeg packs them into an ordinary MOV or MP4 in a
scratch directory, without encoding. Then the same code goes on with that file. This is the only
case in which decrypted video touches the scratch space; the directory goes when the call ends,
however it ends.

Limits: ``MAX_READ`` bytes from the bucket for one call, ``AT_ONCE`` calls at a time in a process (a
clip counts until its last byte is sent or it is closed), ``MAX_SECONDS`` for a clip.

The caller has checked that the person may see the video. Whether the location has to go from a clip
is for the caller to say too (``remove_location``; ``openphotos.sharing.cleaning.must_clean`` knows
the answer). A clip never has more than one picture and one sound track, and nothing of the file's
metadata. With ``remove_location`` user data inside the pictures goes as well, and a codec in which
that cannot be done is refused with ``LocationNotRemovable``.

Every refusal is a ``ClipError`` with a ``code`` and a sentence that may be shown. Errors of the
bucket and of decryption come through as they are (``StorageError``, ``CryptoError``).
"""

import asyncio
import logging
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Any, Literal, TypeVar

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import StoredObject
from openphotos.jobs.scratch import ScratchBusy, ScratchFull, job_directory, write_stream
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import access, mp4cut, ranges
from openphotos.media import ffmpeg as ff
from openphotos.media import frames as fr
from openphotos.media.delivery import VARIANTS, Target
from openphotos.media.frames import Shot
from openphotos.media.mp4index import Movie, Unindexed, read_index
from openphotos.media.sandbox import SandboxError, SandboxLimits, fitted
from openphotos.uploads.media import NO_DECODER

log = logging.getLogger("openphotos.clips")

MAX_READ = 300_000_000
AT_ONCE = 2
WAIT_SECONDS = 20.0  # for a turn
MAX_SECONDS = 60
MAX_LEAD = 30  # seconds a clip may begin earlier than asked, for its key picture
CLIP_LIFETIME = 600.0  # seconds until a clip that nobody reads is given up
MAX_COUNT = 64
MIN_PICTURE_BYTES = 10_000
DECODE_TIMEOUT = 90.0
COPY_TIMEOUT = 90.0
CALL_TIMEOUT = 150.0  # for everything until there is an answer
TOOL_MEMORY = 2 * 1024**3  # address space of one ffmpeg here; the api has two at most
MIB = 1024 * 1024

Quality = Literal["preview", "original"]
T = TypeVar("T")


class ClipError(Exception):
    """A clip or picture that cannot be had. ``message`` may be shown to the person."""

    code = "failed"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotAVideo(ClipError):  # noqa: N818
    code = "not_a_video"


class NotReady(ClipError):  # noqa: N818
    code = "not_ready"


class OutsideVideo(ClipError):  # noqa: N818
    """``length``: how long the video is, in seconds, when that is known."""

    code = "outside_video"

    def __init__(self, message: str, length: float | None = None) -> None:
        super().__init__(message)
        self.length = length


class TooLong(ClipError):  # noqa: N818
    code = "too_long"


class TooMuch(ClipError):  # noqa: N818
    """More to read or to decode than one call may. ``seconds``: a length that would do."""

    code = "too_much"

    def __init__(self, message: str, seconds: int | None = None) -> None:
        super().__init__(message)
        self.seconds = seconds


class CannotDecode(ClipError):  # noqa: N818
    code = "cannot_decode"


class LocationNotRemovable(ClipError):  # noqa: N818
    code = "location_not_removable"


class Busy(ClipError):  # noqa: N818
    code = "busy"


class NoRoom(ClipError):  # noqa: N818
    code = "no_room"


class Expired(ClipError):  # noqa: N818
    code = "expired"


@dataclass(frozen=True)
class Source:
    """One stored file of a video, with the key to read it."""

    target: Target
    kek: Kek


@dataclass(frozen=True)
class Video:
    asset_id: uuid.UUID
    library_id: uuid.UUID
    file_name: str
    mime: str  # of the original
    original: Source | None
    preview: Source | None  # the 720p copy
    # There will be no 720p copy: the original plays as it is, or none could be made.
    final: bool

    def for_pictures(self) -> tuple[Source, Quality]:
        if self.preview is not None:
            return self.preview, "preview"
        return self._original(), "original"

    def for_clip(self, quality: Quality) -> tuple[Source, Quality]:
        if quality == "preview" and self.preview is not None:
            return self.preview, "preview"
        if quality == "preview" and not self.final:
            raise NotReady("The small copy of this video is still being made. Try again later.")
        return self._original(), "original"

    def _original(self) -> Source:
        if self.mime in NO_DECODER:
            raise CannotDecode(
                "This is a camera RAW video that nothing here can open. Only the original file "
                "can be downloaded."
            )
        if self.original is None:
            raise NotReady("This video is not stored completely yet.")
        return self.original


@dataclass(frozen=True)
class Reading:
    """What a call cost, for logs and tests."""

    bytes: int
    requests: int


@dataclass(frozen=True)
class Sheet:
    """One picture with several moments of the video on it, in reading order."""

    picture: bytes
    mime: str
    width: int
    height: int
    columns: int
    times: list[float]  # seconds, as printed; fewer than asked when moments share a picture
    length: float  # of the video, seconds
    quality: Quality  # what the pictures were taken from
    reading: Reading


@dataclass(frozen=True)
class Plan:
    """What a clip will be, known from the index of the file."""

    start: float  # where it really begins: at the key picture before the time that was asked for
    length: float
    size: int  # bytes, exactly
    mime: str
    extension: str  # .mp4 or .mov
    quality: Quality  # ``original`` also when ``preview`` was asked for and the original plays
    video_length: float


@dataclass(frozen=True)
class Clip(Plan):
    body: "ClipBody"  # read it to its end or ``aclose`` it: until then it takes one of the turns


class ClipBody:
    """The bytes of a clip, once. Reading to the end, an error, ``aclose`` and ``CLIP_LIFETIME`` all
    end the reading from the bucket, remove what was in scratch space and free the turn. Send it
    with ``openphotos.media.delivery.DecryptedStream``, which closes it when the client is gone."""

    def __init__(
        self, pieces: AsyncIterator[bytes], held: AsyncExitStack[bool | None], lifetime: float
    ) -> None:
        self._pieces, self._held = pieces, held
        self._reading = self._closed = self._expired = False
        self._closing: asyncio.Task[None] | None = None
        self._timer = asyncio.get_running_loop().call_later(lifetime, self._expire)

    def _expire(self) -> None:
        self._expired = True
        if not self._reading:
            self._closing = asyncio.ensure_future(self.aclose())

    def __aiter__(self) -> "ClipBody":
        return self

    async def __anext__(self) -> bytes:
        if self._expired:
            await self.aclose()
            raise Expired("The clip was not fetched in time. Ask for it again.")
        if self._closed:
            raise StopAsyncIteration
        self._reading = True
        try:
            return await anext(self._pieces)
        except BaseException:
            self._reading = False
            await self.aclose()
            raise
        finally:
            self._reading = False

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._timer.cancel()
        with anyio.CancelScope(shield=True):
            try:
                await _close(self._pieces)
            finally:
                await self._held.aclose()


async def _close(it: object) -> None:
    close = getattr(it, "aclose", None)
    if close is not None:
        await close()


# --- What the caller loads first ----------------------------------------------------------------


async def load_video(
    db: AsyncSession, keyring: Keyring, user_id: uuid.UUID, asset_id: uuid.UUID
) -> Video | None:
    """The video with its files, or ``None`` if there is no such asset for this user. One statement
    (and one for a key that is not in memory). ``NotAVideo`` for a photo."""
    found = await access.readable_objects(db, user_id, asset_id, ("video720", "original"))
    if found is None:
        return None
    asset, objects, status = found
    if asset.kind != "video":
        raise NotAVideo("This is a photo, not a video.")

    async def source(name: str) -> Source | None:
        stored: StoredObject | None = objects.get(VARIANTS[name].role)
        if stored is None:
            return None
        kek = await keyring.library_kek(
            SqlKeyRepository(db), asset.library_id, stored.library_key_version
        )
        target = Target(
            asset_id=asset.id,
            library_id=asset.library_id,
            object_id=stored.id,
            key=stored.key,
            role=stored.role,
            header=bytes(stored.crypto_header),
            plaintext_bytes=stored.plaintext_bytes,
            key_version=stored.library_key_version,
            variant=VARIANTS[name],
            mime=asset.mime,
            file_name=asset.file_name,
        )
        return Source(target, kek)

    return Video(
        asset_id=asset.id,
        library_id=asset.library_id,
        file_name=asset.file_name,
        mime=asset.mime,
        original=await source("original"),
        preview=await source("video"),
        final=status in (*access.ORIGINAL_PLAYS, "failed"),
    )


# --- The work -------------------------------------------------------------------------------------


@dataclass
class _Open:
    """A video whose index has been read."""

    movie: Movie
    reader: ranges.Reader


@dataclass
class _Cutting:
    """A clip that can be made, and how."""

    cut: mp4cut.Cut
    movie: Movie
    reader: ranges.Reader
    fetches: list[ranges.Fetch]
    cleaner: mp4cut.SeiCleaner | None

    def facts(self, quality: Quality) -> dict[str, Any]:
        """The fields of ``Plan``."""
        return {
            "start": _ms(self.cut.start),
            "length": _ms(self.cut.length),
            "size": self.cut.size,
            "mime": "video/quicktime" if self.movie.quicktime else "video/mp4",
            "extension": ".mov" if self.movie.quicktime else ".mp4",
            "quality": quality,
            "video_length": _ms(self.movie.length),
        }


class _MustPack(Exception):  # noqa: N818
    """Only the file as a whole could say more."""


class VideoCuts:
    """One for the whole process: it counts who is at work."""

    def __init__(
        self,
        settings: Settings,
        *,
        at_once: int = AT_ONCE,
        wait_seconds: float = WAIT_SECONDS,
        clip_lifetime: float = CLIP_LIFETIME,
        max_read: int = MAX_READ,
    ) -> None:
        self._settings = settings
        self._turns = asyncio.Semaphore(at_once)
        self._wait, self._lifetime, self._max_read = wait_seconds, clip_lifetime, max_read

    # --- Pictures -----------------------------------------------------------------------------

    async def contact_sheet(
        self,
        store: EncryptedStore,
        video: Video,
        *,
        max_bytes: int,
        count: int = 16,
        max_edge: int = 1500,
        jpeg: bool = False,
    ) -> Sheet:
        """``count`` pictures from the whole video at even distances. A key picture close to each
        moment is taken when there is one; the time printed is that of the picture."""
        _check_picture(count, max_edge, max_bytes)

        def moments(length: Fraction) -> tuple[list[Fraction], Fraction]:
            return fr.middles(length, count), length / (4 * count)

        return await self._sheet(store, video, moments, max_bytes, max_edge, jpeg)

    async def frames(
        self,
        store: EncryptedStore,
        video: Video,
        start: float,
        end: float,
        *,
        count: int,
        max_bytes: int,
        max_edge: int = 1500,
        jpeg: bool = False,
    ) -> Sheet:
        """``count`` pictures from ``start`` to ``end`` (seconds, both included; past the end of the
        video means its end), exactly at those moments unless that is too much to decode."""
        _check_picture(count, max_edge, max_bytes)
        begin, until = _times(start, end)
        if until < begin:
            raise OutsideVideo("The end is before the start.")

        def moments(length: Fraction) -> tuple[list[Fraction], Fraction]:
            _inside(begin, length)
            return fr.spread(begin, min(until, length), count), Fraction(0)

        return await self._sheet(store, video, moments, max_bytes, max_edge, jpeg)

    async def _sheet(
        self,
        store: EncryptedStore,
        video: Video,
        moments: Callable[[Fraction], tuple[list[Fraction], Fraction]],
        max_bytes: int,
        max_edge: int,
        jpeg: bool,
    ) -> Sheet:
        source, quality = video.for_pictures()
        budget = ranges.Budget(self._max_read)

        async def work(opened: _Open) -> Sheet:
            movie = opened.movie
            times, slack = moments(movie.length)
            shots = await asyncio.to_thread(self._choose, opened, budget, times, slack)
            pixels, grid = await self._decode(opened, shots, max_edge)
            shots = [s for s in shots if s.sample in pixels]
            if not shots:
                raise CannotDecode("The pictures of this video cannot be decoded.")
            grid = fr.layout(len(shots), grid.width, grid.height, max_edge)
            width, height = grid.sheet
            rows = await asyncio.to_thread(
                fr.draw, [pixels[s.sample] for s in shots], [s.time for s in shots], grid
            )
            limits = SandboxLimits(
                timeout=self._settings.decode_timeout_seconds,
                memory_bytes=min(self._settings.decode_memory_mb * MIB, TOOL_MEMORY),
            )
            try:
                got, picture = await fitted(
                    rows, limits, width=width, height=height, max_bytes=max_bytes, jpeg=jpeg
                )
            except SandboxError as exc:
                raise ClipError(f"The picture could not be made ({exc.code}).") from exc
            return Sheet(
                picture=picture,
                mime="image/jpeg" if jpeg else "image/webp",
                width=got,
                height=round(height * got / width),
                columns=grid.columns,
                times=[_ms(s.time) for s in shots],
                length=_ms(movie.length),
                quality=quality,
                reading=Reading(budget.spent, budget.requests),
            )

        async with AsyncExitStack[bool | None]() as held:
            await held.enter_async_context(self._turn())
            async with _in_time():
                return await self._opened(store, source, budget, held, work)

    def _choose(
        self,
        opened: _Open,
        budget: ranges.Budget,
        times: Sequence[Fraction],
        slack: Fraction,
    ) -> list[Shot]:
        """The pictures to decode: the ones asked for, or the key pictures closest to them when
        everything in between would be too much."""
        movie = opened.movie
        exact = fr.pick(movie, times, slack)
        for shots in (exact, fr.pick(movie, times, None)):
            wanted = fr.stretches(movie.video, shots)
            if len(shots) == 1 < len(exact) or not fr.affordable(movie.video, wanted):
                continue
            cut, _ = mp4cut.pictures(movie, wanted)
            fetches = ranges.plan(cut.offsets, cut.sizes)
            # Twice: one key picture is read first, and a second try must be possible.
            if ranges.affordable(opened.reader, fetches, budget.left * 2 // 5):
                return shots
        raise TooMuch(
            "This video has too few key pictures to look into it without reading most of it. "
            "Ask for fewer pictures or a shorter part."
        )

    async def _decode(
        self, opened: _Open, shots: Sequence[Shot], max_edge: int
    ) -> tuple[dict[int, bytes], fr.Layout]:
        """The pixels of each picture, by its sample, in the size of a cell."""
        movie = opened.movie
        ffmpeg, ffprobe = self._tools()
        key = movie.video.samples.key_for(shots[0].sample)
        first, _ = mp4cut.pictures(movie, [mp4cut.Stretch(key, key + 1)])
        fetches = ranges.plan(first.offsets, first.sizes)
        probed = await self._run(
            [*ff.probe_command(ffprobe, "mov")[:-1], "pipe:0"],
            _chain(first.head, ranges.stream(opened.reader, fetches)),
            timeout=self._settings.video_probe_timeout_seconds,
            cap=ff.MAX_PROBE_BYTES,
        )
        if probed.returncode != 0:
            raise _refusal(ff.failure(probed, "ffprobe"))
        try:
            probe = ff.parse_probe(probed.stdout)
        except ff.ToolError as exc:
            raise _refusal(exc) from None
        if probe.video_codec is None:
            raise CannotDecode("Nothing here can decode the pictures of this video.")
        grid = fr.layout(len(shots), probe.width, probe.height, max_edge)

        async def attempt(part: Sequence[Shot], tonemap: bool) -> dict[int, bytes]:
            cut, shown = await asyncio.to_thread(
                mp4cut.pictures, movie, fr.stretches(movie.video, part)
            )
            fetches = await asyncio.to_thread(ranges.plan, cut.offsets, cut.sizes)
            order = sorted(part, key=lambda s: shown[s.sample])
            size = grid.width * grid.height * 3
            result = await self._run(
                fr.decode_command(
                    ffmpeg,
                    [shown[s.sample] for s in order],
                    grid,
                    threads=self._settings.video_threads,
                    tonemap=tonemap,
                ),
                _chain(cut.head, ranges.stream(opened.reader, fetches)),
                timeout=DECODE_TIMEOUT,
                cap=size * len(order),
            )
            if result.returncode != 0:
                raise ff.failure(result, "ffmpeg")
            if len(result.stdout) != size * len(order):
                return {}
            return {s.sample: result.stdout[i * size : (i + 1) * size] for i, s in enumerate(order)}

        tonemap = probe.hdr
        try:
            try:
                pixels = await attempt(shots, tonemap)
            except ff.ToolError as exc:
                if not tonemap or exc.code in ("timeout", "memory", "undecodable"):
                    raise
                tonemap = False  # as for posters: washed out beats nothing
                pixels = await attempt(shots, tonemap)
            if not pixels and len(shots) > 1:
                # A damaged picture took others with it: each on its own, those that work.
                for shot in shots:
                    try:
                        pixels |= await attempt([shot], tonemap)
                    except ff.ToolError as exc:
                        if exc.code in ("timeout", "memory"):
                            raise
        except ff.ToolError as exc:
            raise _refusal(exc) from None
        return pixels, grid

    # --- Clips --------------------------------------------------------------------------------

    async def clip(
        self,
        store: EncryptedStore,
        video: Video,
        start: float,
        end: float,
        *,
        quality: Quality,
        remove_location: bool,
    ) -> Clip:
        """The video from ``start`` to ``end`` (seconds), not encoded again. It begins at the key
        picture before ``start``: ``Clip.start`` says where. ``preview`` is cut from the 720p copy,
        or from the original when that plays as it is."""
        begin, until = _stretch(start, end)
        source, got = video.for_clip(quality)
        budget = ranges.Budget(self._max_read)
        work = _cutting(begin, until, budget, remove_location)
        held = AsyncExitStack[bool | None]()
        await held.__aenter__()
        try:
            await held.enter_async_context(self._turn())
            async with _in_time():
                made = await self._opened(store, source, budget, held, work)
                pieces = _clip_bytes(made.reader, made.cut, made.fetches, made.cleaner)
                try:
                    first = await anext(pieces)  # a missing file is an error, not half a clip
                except BaseException:
                    await _close(pieces)
                    raise
        except BaseException:
            with anyio.CancelScope(shield=True):
                await held.aclose()
            raise
        body = ClipBody(_chain(first, pieces), held, self._lifetime)
        return Clip(**made.facts(got), body=body)

    async def plan(
        self,
        store: EncryptedStore,
        video: Video,
        start: float,
        end: float,
        *,
        quality: Quality,
        remove_location: bool,
    ) -> Plan | None:
        """What ``clip`` would give, or its refusal, from the index of the file alone. ``None``: the
        file has none that will do, so that only ``clip`` itself, which packs it, can say."""
        begin, until = _stretch(start, end)
        source, got = video.for_clip(quality)
        budget = ranges.Budget(self._max_read)
        work = _cutting(begin, until, budget, remove_location)
        async with self._turn(), _in_time():
            try:
                made = await self._opened(store, source, budget, None, work)
            except _MustPack:
                return None
        return Plan(**made.facts(got))

    # --- Common -------------------------------------------------------------------------------

    @asynccontextmanager
    async def _turn(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self._wait):
                await self._turns.acquire()
        except TimeoutError:
            raise Busy("The server is busy with other videos. Try again in a minute.") from None
        try:
            yield
        finally:
            self._turns.release()

    async def _opened(
        self,
        store: EncryptedStore,
        source: Source,
        budget: ranges.Budget,
        held: AsyncExitStack[bool | None] | None,
        work: Callable[[_Open], Awaitable[T]],
    ) -> T:
        """``work`` with the index of the file. If the file has none that will do, the whole file is
        read, when it is small enough, and packed again; ``held`` then keeps the copy. Without
        ``held`` that ends in ``_MustPack`` instead."""
        reader = ranges.BucketReader(store, source.target, source.kek, budget)
        try:
            try:
                return await work(_Open(await read_index(reader.read, reader.size), reader))
            except Unindexed as exc:
                reason = str(exc)
            log.info("video without a usable index", extra={"reason": reason, "bytes": reader.size})
            whole = ranges.plan(*_everything(reader.size))
            if ranges.total_cost(reader, whole) > budget.left:
                raise TooMuch(
                    "This file would have to be read whole, and it is too large for that."
                )
            if held is None:
                raise _MustPack
            plain = await held.enter_async_context(self._packed(reader, whole, source.target.mime))
            try:
                return await work(_Open(await read_index(plain.read, plain.size), plain))
            except Unindexed as exc:
                log.warning("video cannot be cut", extra={"reason": str(exc), "first": reason})
                raise CannotDecode(
                    "This video is damaged or of a kind that cannot be cut."
                ) from None
        except ranges.OverBudget as exc:
            raise TooMuch("This would read too much of the video.") from exc

    @asynccontextmanager
    async def _packed(
        self, reader: ranges.Reader, whole: list[ranges.Fetch], mime: str
    ) -> AsyncIterator[ranges.FileReader]:
        """The file as an ordinary MOV or MP4 in scratch space: pictures and sound, as they are."""
        ffmpeg, ffprobe = self._tools()
        try:
            directory = job_directory(self._settings, need_bytes=2 * reader.size + 16 * MIB)
            with directory as workdir:
                yield await self._pack(workdir, reader, whole, mime, ffmpeg, ffprobe)
        except ScratchBusy:
            raise Busy("The server is busy with other videos. Try again in a minute.") from None
        except ScratchFull:
            raise NoRoom("The server has no room to work on this video.") from None

    async def _pack(
        self,
        workdir: Path,
        reader: ranges.Reader,
        whole: list[ranges.Fetch],
        mime: str,
        ffmpeg: str,
        ffprobe: str,
    ) -> ranges.FileReader:
        source = workdir / ff.INPUT_NAME
        pieces = ranges.stream(reader, whole)
        try:
            await write_stream(source, pieces, limit=reader.size)
        finally:
            await _close(pieces)
        with source.open("rb") as f:
            demuxer = ff.detect_demuxer(f.read(ff.HEAD_BYTES), mime)
        if demuxer is None:
            raise CannotDecode("This file is not a video of a kind that can be opened here.")
        tool = {"memory_bytes": self._memory(), "cwd": workdir}
        try:
            probed = await ff.run_tool(
                _politely(ff.probe_command(ffprobe, demuxer)),
                timeout=self._settings.video_probe_timeout_seconds,
                max_file_bytes=MIB,
                **tool,
            )
            if probed.returncode != 0:
                raise ff.failure(probed, "ffprobe")
            probe = ff.parse_probe(probed.stdout)
            last: ff.ToolError | None = None
            for kind in ("mov", "mp4"):  # neither takes every codec
                out = workdir / f"packed.{kind}"
                done = await ff.run_tool(
                    _politely(_pack_command(ffmpeg, demuxer, probe, kind, out.name)),
                    timeout=COPY_TIMEOUT,
                    max_file_bytes=reader.size + 16 * MIB,
                    **tool,
                )
                if done.returncode == 0:
                    source.unlink()
                    return ranges.FileReader(out)
                last = ff.failure(done, "ffmpeg")
                out.unlink(missing_ok=True)
            raise last or ff.ToolError("failed", "ffmpeg wrote nothing")
        except ff.ToolError as exc:
            raise _refusal(exc) from None

    def _tools(self) -> tuple[str, str]:
        try:
            return ff.find_tool(self._settings.ffmpeg_path), ff.find_tool(
                self._settings.ffprobe_path
            )
        except ff.ToolError as exc:
            raise ClipError("This server has no ffmpeg.") from exc

    def _memory(self) -> int:
        return min(self._settings.video_memory_mb * MIB, TOOL_MEMORY)

    async def _run(
        self,
        command: list[str],
        source: AsyncIterator[bytes],
        *,
        timeout: float,  # noqa: ASYNC109
        cap: int,
    ) -> ff.ToolResult:
        """A tool that gets its video through a pipe and may write no file."""
        with tempfile.TemporaryDirectory(prefix="openphotos-frames-") as cwd:
            try:
                return await ff.run_tool(
                    _politely(command),
                    cwd=Path(cwd),
                    timeout=timeout,
                    memory_bytes=self._memory(),
                    max_file_bytes=MIB,
                    threads=self._settings.video_threads,
                    stdout_cap=cap,
                    stdin=source,
                )
            except ff.ToolError as exc:
                raise _refusal(exc) from None
            finally:
                await _close(source)


@asynccontextmanager
async def _in_time() -> AsyncIterator[None]:
    """Whatever takes long, a slow bucket or a file made for it, ends here."""
    limit = asyncio.timeout(CALL_TIMEOUT)
    try:
        async with limit:
            yield
    except TimeoutError:
        if not limit.expired():
            raise
        raise TooMuch("This takes too long. Ask for fewer pictures or a shorter part.") from None


def _politely(command: list[str]) -> list[str]:
    """Behind whatever else the server does: uploads and playback go first."""
    nice = shutil.which("nice")
    return command if nice is None else [nice, "-n", "10", *command]


def _pack_command(ffmpeg: str, demuxer: str, probe: ff.Probe, kind: str, out: str) -> list[str]:
    command = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-v", "error"]
    command += ["-protocol_whitelist", ff.PROTOCOLS, "-fflags", "+genpts"]
    command += ["-f", demuxer, "-i", f"file:{ff.INPUT_NAME}", "-map", f"0:{probe.video_index}"]
    if probe.audio_index is not None:
        command += ["-map", f"0:{probe.audio_index}"]
    command += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-c", "copy"]
    return [*command, "-f", kind, "-y", f"file:{out}"]


def _refusal(exc: ff.ToolError) -> ClipError:
    log.warning("video tool failed", extra={"code": exc.code, "stderr": exc.stderr[-300:]})
    if exc.code == "timeout":
        return TooMuch("This takes too long to decode. Ask for fewer pictures or a shorter part.")
    if exc.code == "undecodable":
        return CannotDecode("Nothing here can decode the pictures of this video.")
    return CannotDecode("This video cannot be decoded here.")


def _cutting(
    begin: Fraction, until: Fraction, budget: ranges.Budget, remove_location: bool
) -> Callable[[_Open], Awaitable[_Cutting]]:
    """Works out a clip. Nothing but the index has been read then."""

    async def work(opened: _Open) -> _Cutting:
        movie = opened.movie
        _inside(begin, movie.length)
        if movie.audio_problem is not None:
            raise Unindexed(movie.audio_problem)
        cleaner: mp4cut.SeiCleaner | None = None
        if remove_location:
            cleaner = _cleaner(movie)
        cut = await asyncio.to_thread(
            mp4cut.clip, movie, begin, min(until, movie.length), clean=remove_location
        )
        if cut.length > MAX_SECONDS + MAX_LEAD:
            raise TooMuch(
                "This video has its key pictures too far apart to cut it here without "
                "encoding it again."
            )
        fetches = await asyncio.to_thread(
            ranges.plan, cut.offsets, cut.sizes, whole=cleaner is not None
        )
        cost = ranges.total_cost(opened.reader, fetches)
        if cost > budget.left:
            seconds = int(cut.length * budget.left / cost)
            raise TooMuch(
                f"That is {cost // 1_000_000} MB, more than the {MAX_READ // 1_000_000} MB a "
                f"clip may have. About {seconds} seconds would do.",
                seconds,
            )
        if not ranges.affordable(opened.reader, fetches, cost):
            raise TooMuch("The pieces of this clip are too far apart in the file.")
        return _Cutting(cut, movie, opened.reader, fetches, cleaner)

    return work


def _cleaner(movie: Movie) -> mp4cut.SeiCleaner | None:
    codec = movie.video.codec
    refused = LocationNotRemovable(
        "The location cannot be removed from this video with certainty, so no clip of the original "
        "is made. The 720p copy never has one."
    )
    if not mp4cut.cleanable(codec):
        raise refused
    if codec in mp4cut.PLAIN:
        return None
    try:
        return mp4cut.SeiCleaner(movie.video.stsd)
    except Unindexed:
        raise refused from None


async def _chain(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    try:
        yield first
        async for piece in rest:
            yield piece
    finally:
        await _close(rest)


async def _clip_bytes(
    reader: ranges.Reader,
    cut: mp4cut.Cut,
    fetches: list[ranges.Fetch],
    cleaner: mp4cut.SeiCleaner | None,
) -> AsyncIterator[bytes]:
    """The file: its head goes out together with the first samples."""
    pieces = ranges.stream(reader, fetches)
    pictures = iter(cut.pictures[cut.sizes > 0].tolist())
    head = cut.head
    try:
        async for piece in pieces:
            if cleaner is not None and next(pictures):
                try:
                    piece = cleaner.clean(piece)
                except Unindexed:
                    raise LocationNotRemovable("The pictures of this video are damaged.") from None
            yield head + piece if head else piece
            head = b""
    finally:
        await _close(pieces)


def _everything(size: int) -> tuple[ranges.Ints, ranges.Ints]:
    return mp4cut.ints([0]), mp4cut.ints([size])


# --- Checking what was asked for ------------------------------------------------------------------


def _check_picture(count: int, max_edge: int, max_bytes: int) -> None:
    """Mistakes of the caller, not of the person."""
    if not 1 <= count <= MAX_COUNT:
        raise ValueError(f"1 to {MAX_COUNT} pictures")
    if not 256 <= max_edge <= 2048:
        raise ValueError("max_edge from 256 to 2048")
    if max_bytes < MIN_PICTURE_BYTES:
        raise ValueError(f"max_bytes of at least {MIN_PICTURE_BYTES}")


def _times(start: float, end: float) -> tuple[Fraction, Fraction]:
    limit = 10.0**7
    if not (-limit < start < limit and -limit < end < limit):  # and not NaN
        raise OutsideVideo("These are not times in a video.")
    if start < 0:
        raise OutsideVideo("The start is before the beginning of the video.")
    return Fraction(start), Fraction(end)


def _stretch(start: float, end: float) -> tuple[Fraction, Fraction]:
    """The times of a clip."""
    begin, until = _times(start, end)
    if until <= begin:
        raise OutsideVideo("The end must be after the start.")
    if until - begin > MAX_SECONDS:
        raise TooLong(f"A clip can be at most {MAX_SECONDS} seconds long.")
    return begin, until


def _inside(start: Fraction, length: Fraction) -> None:
    if start >= length:
        raise OutsideVideo(
            f"The video is only {float(length):.1f} seconds long.", length=_ms(length)
        )


def _ms(time: Fraction) -> float:
    """Rounded up, so that the picture that begins then is on."""
    return ceil(time * 1000) / 1000
