"""The tools that look into videos: still pictures of moments, and a link to a short piece.

The work is that of ``openphotos.media.clips``, which reads only the parts of a file that it needs.
An app never gets video data in an answer: it sees pictures, and a clip is behind a link
(``links.CLIP``), which is cut when somebody opens it. Who may see the video, and whether a clip
has to be without its location, is asked in ``links.video_of``, here and again for the link.
"""

import uuid
from typing import Annotated, Any

from pydantic import Field

from openphotos.agents import links
from openphotos.agents.look import PhotoId, no_such_photo, photo_id
from openphotos.agents.pictures import MAX_BYTES
from openphotos.agents.registry import (
    CLIPS,
    FRAMES,
    LOOK,
    Args,
    Context,
    Picture,
    Result,
    ToolError,
    tool,
)
from openphotos.api.keys import require_store
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.store import EncryptedStore
from openphotos.media.clips import MAX_SECONDS, ClipError, Quality, Video, VideoCuts
from openphotos.media.delivery import storage_failure
from openphotos.storage.errors import StorageError

OVERVIEW = 16  # pictures on a sheet of the whole video
CLOSER = 9  # and of a part of it
MOST = 25
SIDE = 1500

VideoId = Annotated[PhotoId, Field(description="The id of a video, as search_photos returns it")]
#: More than any video has, so that a clip's times are always a few digits.
Seconds = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]

#: What else would help, after the sentence of ``ClipError``.
_INSTEAD = {
    "not_a_video": "view_photos shows it.",
    "cannot_decode": "get_download_link gives the original file.",
    "no_room": "get_download_link gives the original file.",
}


def _told(exc: ClipError) -> ToolError:
    return ToolError(" ".join(part for part in (exc.message, _INSTEAD.get(exc.code)) if part))


async def _opened(ctx: Context, asset_id: uuid.UUID) -> tuple[EncryptedStore, Video, bool]:
    """The video, and whether a clip of it has to be cleaned. Holds no database connection after."""
    try:
        found = await links.video_of(ctx.request, ctx.db, ctx.lib, asset_id)
    except ClipError as exc:
        raise _told(exc) from None
    if found is None:
        raise no_such_photo()
    store = EncryptedStore(await require_store(ctx.request, ctx.db))
    await ctx.db.rollback()
    return store, *found


class ViewVideo(Args):
    id: VideoId
    start: Annotated[
        Seconds | None, Field(description="Seconds from the beginning. Leave out for all of it")
    ] = None
    end: Annotated[
        Seconds | None,
        Field(description="Seconds from the beginning. Leave out for the one moment at start"),
    ] = None
    frames: Annotated[
        int | None,
        Field(
            ge=1,
            le=MOST,
            description=f"How many pictures. Fewer are larger. Usually {OVERVIEW} of the whole "
            f"video and {CLOSER} of a part",
        ),
    ] = None


@tool(
    "view_video",
    title="Look into a video",
    permission=LOOK,
    args=ViewVideo,
    limit=FRAMES,
    description="""Shows moments of a video as one picture with several frames in reading order; the
    time is printed on each. First without start and end, for frames from the whole video, then
    with them, to look closer at the part that matters. There is no sound.""",
)
async def view_video(ctx: Context, args: ViewVideo) -> Result:
    if args.start is None and args.end is not None:
        raise ToolError("end needs a start.")
    store, video, _ = await _opened(ctx, photo_id(args.id))
    looks: VideoCuts = ctx.state.agent_looks
    try:
        if args.start is None:
            sheet = await looks.contact_sheet(
                store, video, count=args.frames or OVERVIEW, max_bytes=MAX_BYTES, max_edge=SIDE
            )
        else:
            end = args.start if args.end is None else args.end
            count = 1 if args.end is None else args.frames or CLOSER
            sheet = await looks.frames(
                store, video, args.start, end, count=count, max_bytes=MAX_BYTES, max_edge=SIDE
            )
    except ClipError as exc:
        raise _told(exc) from None
    except (CryptoError, StorageError) as exc:
        raise storage_failure(exc, video.for_pictures()[0].target) from None
    data: dict[str, Any] = {
        "id": str(video.asset_id),
        "file_name": video.file_name,
        "length_seconds": sheet.length,
        "frame_times": sheet.times,
        "frames_in_a_row": sheet.columns,
        "width": sheet.width,
        "height": sheet.height,
    }
    return Result({"video": data}, [Picture(sheet.picture, "image/webp")])


class GetVideoClip(Args):
    id: VideoId
    start: Annotated[Seconds, Field(description="Seconds from the beginning of the video")]
    end: Annotated[
        Seconds, Field(description=f"Seconds from the beginning, at most {MAX_SECONDS} after start")
    ]
    quality: Annotated[
        Quality,
        Field(
            description="preview: a small file that plays everywhere. original: the camera's own "
            "quality, large"
        ),
    ] = "preview"


@tool(
    "get_video_clip",
    title="Cut a clip out of a video",
    permission=LOOK,
    args=GetVideoClip,
    limit=CLIPS,
    description=f"""Makes a link to a piece of a video of at most {MAX_SECONDS} seconds, for the
    person to watch or keep. It works for ten minutes and without signing in, for whoever has it.
    You cannot watch it: find the moment with view_video first. The video is not encoded again, so
    the clip begins a little before start: starts_at says where. Nothing changes in the library.
    Another person's video comes without its location unless they chose to include it.""",
)
async def get_video_clip(ctx: Context, args: GetVideoClip) -> Result:
    asset_id = photo_id(args.id)
    store, video, clean = await _opened(ctx, asset_id)
    # With the looks: a clip that somebody downloads slowly keeps its turn, and this is quick.
    looks: VideoCuts = ctx.state.agent_looks
    try:
        plan = await looks.plan(
            store, video, args.start, args.end, quality=args.quality, remove_location=clean
        )
    except ClipError as exc:
        raise _told(exc) from None
    except (CryptoError, StorageError) as exc:
        raise storage_failure(exc, video.for_clip(args.quality)[0].target) from None
    async with ctx.writer() as db:
        made = await links.create(
            db,
            ctx.caller,
            asset_id,
            links.CLIP,
            {"start": args.start, "end": args.end, "quality": args.quality},
        )
    data: dict[str, Any] = {
        "url": ctx.address(links.path_of(made.token)),
        "expires_at": made.expires_at.isoformat(timespec="seconds"),
    }
    if plan is None:
        data["note"] = (
            "This kind of file has to be read as a whole first. How long the clip is and where it "
            "starts is known when the link is opened, which takes longer than usual and may fail."
        )
    else:
        data |= {
            "file_name": links.clip_name(video, plan),
            "type": plan.mime,
            "bytes": plan.size,
            "starts_at": plan.start,
            "length_seconds": plan.length,
            "quality": plan.quality,
            "video_length_seconds": plan.video_length,
        }
    return Result(data)
