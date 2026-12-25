"""What a connected app gets of a video: frames as a picture, and clips behind a link
(``openphotos.agents.video``, ``links.CLIP``). The cutting itself is in ``tests/media``."""

import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import clipkit as ck
import httpx
import pytest
import pyvips
import videokit as vk
from fastapi import FastAPI
from sharekit import Who, add_asset, add_object, make_album, share
from sqlalchemy import select, update
from test_connected_apps import app_of, run, trash

from agentkit import Mcp, no_cookies
from openphotos.agents import links, registry
from openphotos.db.models import AgentLink, Asset, AssetVideo
from openphotos.media.clips import VideoCuts
from openphotos.uploads.runtime import RateLimiter

pytestmark = pytest.mark.anyio
BOB = "bob@example.test"
WHERE = b"CANARY-SEI-0123+12.3456+078.9012"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"auth_secret": "s" * 40}


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with no_cookies(app) as client:
        yield client


def film(**how: Any) -> bytes:
    """Ten seconds with a key picture every second, and a position inside some of the pictures."""

    def unit(i: int) -> bytes:
        note = b"\x06\x05\x20" + WHERE + b"\x80"
        return note if i % 3 == 1 else b"\x65" + bytes([i % 200 + 1]) * 40

    return ck.Handmade(unit=unit, **how).build()


async def add_video(
    app: FastAPI,
    library: uuid.UUID,
    data: bytes,
    *,
    status: str | None = "direct",
    small: bytes | None = None,
    **columns: Any,
) -> uuid.UUID:
    columns = {"file_name": "beach.mov", "mime": "video/quicktime", **columns}
    video = await add_asset(app, library, data=data, checked=False, **columns)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == video).values(kind="video"))
        if status:
            db.add(AssetVideo(asset_id=video, library_id=library, proxy_status=status))
        await db.commit()
    if small is not None:
        await add_object(app, library, video, "video720", small)
    return video


async def test_an_app_looks_only_into_videos_the_person_sees(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    shown, private, binned = [await add_video(app, alice, film()) for _ in range(3)]
    own_binned = await add_video(app, bob, film())
    photo_binned, photo = await add_asset(app, bob), await add_asset(app, bob)
    album = await make_album(api, "Beach", [shown, binned])
    share_id = (await share(api, album, BOB)).json()["share"]["id"]
    for asset in (binned, own_binned, photo_binned):
        await trash(app, asset)
    mcp = await app_of(app, who, http, "bob")

    refusals: set[str] = set()
    for asset in (private, binned, own_binned, photo_binned, uuid.uuid4()):
        app.state.agent_limiter = RateLimiter()
        refusals.add(await mcp.refusal("view_video", id=str(asset)))
        refusals.add(await mcp.refusal("view_video", id=str(asset), start=1, end=2))
        refusals.add(await mcp.refusal("get_video_clip", id=str(asset), start=1, end=2))
    assert len(refusals) == 1 and "no photo with this id" in refusals.pop()
    times: dict[str, Any]
    for tool, times in (("view_video", {}), ("get_video_clip", {"start": 1, "end": 2})):
        assert "This is a photo" in await mcp.refusal(tool, id=str(photo), **times)
        assert "not the id" in await mcp.refusal(tool, id="beach.mov", **times)

    # Hers without the position; the same with it once she includes locations, by the same link.
    made = await mcp.call("get_video_clip", id=str(shown), start=2.5, end=4)
    r = await http.get(made["url"])
    assert r.status_code == 200, r.text
    assert len(r.content) == made["bytes"]
    assert b"CANARY" not in r.content and b"\x65" + bytes([64]) * 40 in r.content
    who.be("alice")
    for included in (True, False):
        r = await api.patch(
            f"/api/albums/{album}/shares/{share_id}", json={"includeLocation": included}
        )
        assert r.status_code == 200, r.text
        assert (WHERE in (await http.get(made["url"])).content) is included
    # One's own is as it is.
    hers = await (await app_of(app, who, http)).call(
        "get_video_clip", id=str(shown), start=2.5, end=4
    )
    assert WHERE in (await http.get(hers["url"])).content
    # No longer shared: over, for him.
    assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code in (200, 204)
    assert (await http.get(made["url"])).status_code == 404
    assert (await http.get(hers["url"])).status_code == 200


async def test_the_link_to_a_clip(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    video = await add_video(app, who.library(), film(), file_name='Évora "1".mov')
    mcp = await app_of(app, who, http)
    result = await mcp.result("get_video_clip", id=str(video), start=2.5, end=4, quality="original")
    made = result["structuredContent"]
    assert [c["type"] for c in result["content"]] == ["text"]  # never video data
    assert (made["starts_at"], made["length_seconds"]) == (2, 2)
    assert (made["type"], made["quality"]) == ("video/quicktime", "original")
    assert (made["file_name"], made["video_length_seconds"]) == ('Évora "1" 2s.mov', 10)
    left = datetime.fromisoformat(made["expires_at"]) - datetime.now(UTC)
    assert timedelta(minutes=9) < left <= timedelta(minutes=10)

    r = await http.get(made["url"], headers={"Range": "bytes=0-9"})
    assert r.status_code == 200 and len(r.content) == made["bytes"]  # there are no parts of it
    assert r.headers["content-length"] == str(made["bytes"])
    assert r.headers["content-type"] == "video/quicktime"
    assert r.headers["accept-ranges"] == "none"
    assert r.headers["cache-control"] == "private, no-store, no-transform"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-content-type-options"] == "nosniff"
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment;") and '"1"' not in disposition
    head = await http.head(made["url"])
    assert (head.status_code, head.content) == (200, b"")
    assert head.headers["content-length"] == str(made["bytes"])

    # The times are not in the address: nothing in it can be changed to get another piece.
    secret = made["url"].rsplit("/", 1)[1]
    changed = secret[:-1] + ("a" if secret[-1] != "a" else "b")
    assert (await http.get(f"/api/agents/files/{changed}")).status_code == 404
    assert (await http.get(made["url"] + "?start=0&end=10")).content == r.content

    async def status() -> int:
        return (await http.get(made["url"])).status_code

    await trash(app, video)
    assert await status() == 404
    await run(app, update(Asset).where(Asset.id == video).values(trashed_at=None))
    assert await status() == 200
    now = datetime.now(UTC)
    for minutes, answer in ((-1, 404), (9, 200)):
        over = now + timedelta(minutes=minutes)
        await run(app, update(AgentLink).values(expires_at=over))
        assert await status() == answer
    (one,) = (await api.get("/api/agents")).json()["connections"]
    assert (await api.delete(f"/api/agents/connections/{one['id']}")).status_code == 204
    assert await status() == 404


async def test_what_cannot_be_had_is_said_before_there_is_a_link(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    alice = who.library()
    video = await add_video(app, alice, film())
    waiting = await add_video(app, alice, film(), status=None)
    both = await add_video(app, alice, film(), status="ready", small=film(brand=b"isom"))
    raw = await add_video(app, alice, b"R3D", file_name="A001.r3d", mime="video/x-r3d")
    odd = await add_video(app, alice, film(codec=b"av01"))
    await share(api, await make_album(api, "Odd", [odd]), BOB)
    mcp, his = await app_of(app, who, http), await app_of(app, who, http, "bob")

    async def refused(of: Mcp, asset: uuid.UUID, start: float, end: float, **more: str) -> str:
        app.state.agent_limiter = RateLimiter()  # so many in a minute are not allowed
        return await of.refusal("get_video_clip", id=str(asset), start=start, end=end, **more)

    assert "at most 60 seconds" in await refused(mcp, video, 0, 61)
    assert "only 10.0 seconds" in await refused(mcp, video, 10, 20)
    assert "after the start" in await refused(mcp, video, 5, 4)
    assert "start: " in await refused(mcp, video, -1, 4)
    assert "quality: " in await refused(mcp, video, 1, 4, quality="4k")
    assert "still being made" in await refused(mcp, waiting, 1, 4)
    assert "get_download_link" in await refused(mcp, raw, 1, 4)
    assert "location cannot be removed" in await refused(his, odd, 1, 4)
    assert "end needs a start" in await mcp.refusal("view_video", id=str(video), end=3)
    assert "get_download_link" in await mcp.refusal("view_video", id=str(raw))
    assert "frames: " in await mcp.refusal("view_video", id=str(video), frames=26)
    async with app.state.sessionmaker() as db:
        assert (await db.scalars(select(AgentLink))).all() == []

    app.state.agent_limiter = RateLimiter()
    times = {"start": 1, "end": 4}
    assert (await mcp.call("get_video_clip", id=str(odd), **times))["quality"] == "original"
    small = await mcp.call("get_video_clip", id=str(both), **times)
    assert (small["type"], small["quality"]) == ("video/mp4", "preview")
    large = await mcp.call("get_video_clip", id=str(both), quality="original", **times)
    assert (large["type"], large["quality"]) == ("video/quicktime", "original")
    # The small copy is not there yet, the original is.
    assert "url" in await mcp.call("get_video_clip", id=str(waiting), quality="original", **times)


async def test_a_file_without_an_index_is_only_read_when_the_link_is_opened(
    app: FastAPI, who: Who, http: httpx.AsyncClient
) -> None:
    vk.require_ffmpeg()
    junk = b"\x1a\x45\xdf\xa3" + bytes(100_000)
    video = await add_video(app, who.library(), junk, file_name="a.mkv", mime="video/x-matroska")
    mcp = await app_of(app, who, http)
    made = await mcp.call("get_video_clip", id=str(video), start=1, end=4)
    assert "may fail" in made["note"] and "bytes" not in made
    head = await http.head(made["url"])
    assert head.status_code == 200 and "content-length" not in head.headers
    r = await http.get(made["url"])
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "cannot_decode")


async def test_slow_downloads_and_many_of_them(
    app: FastAPI, who: Who, http: httpx.AsyncClient
) -> None:
    video = await add_video(app, who.library(), film())
    mcp = await app_of(app, who, http)

    async def ask() -> dict[str, Any]:
        return await mcp.call("get_video_clip", id=str(video), start=1, end=4)

    url = (await ask())["url"]
    # All turns for clips are taken: a link says so, and asking for the next one still works.
    turns = app.state.agent_clips
    app.state.agent_clips = VideoCuts(app.state.settings, at_once=0, wait_seconds=0.05)
    r = await http.get(url)
    assert (r.status_code, r.headers["retry-after"]) == (503, "60")
    assert "bytes" in await ask()
    app.state.agent_clips = turns
    for _ in range(links.CLIP_FILES.per_minute - 1):
        assert (await http.get(url)).status_code == 200
    assert (await http.get(url)).status_code == 429
    for _ in range(registry.CLIPS.per_minute - 2):
        await ask()
    assert "a minute" in await mcp.refusal("get_video_clip", id=str(video), start=1, end=4)


async def test_frames_of_a_real_video(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient, tmp_path: Path
) -> None:
    path = tmp_path / "noise.mp4"  # noise, which is hard to make small
    source = "testsrc2=size=640x360:rate=30:duration=20,noise=alls=30:allf=t"
    vk.ffmpeg("-f", "lavfi", "-i", source, *vk.H264, "-crf", "28", "-g", "30", path)
    video = await add_video(
        app, who.library(), path.read_bytes(), file_name="noise.mp4", mime="video/mp4"
    )
    await share(api, await make_album(api, "Noise", [video]), BOB)

    async def look(mcp: Mcp, **times: Any) -> list[float]:
        arguments = {"id": str(video), **times}
        r = await mcp.post("tools/call", {"name": "view_video", "arguments": arguments})
        result = r.json()["result"]
        assert result["isError"] is False, result
        assert len(json.dumps(result)) < registry.MAX_RESULT
        assert [c["type"] for c in result["content"]] == ["text", "image"]
        picture = result["content"][1]
        assert picture["mimeType"] == "image/webp"
        said = result["structuredContent"]["video"]
        image = pyvips.Image.new_from_buffer(base64.b64decode(picture["data"]), "")
        assert (image.width, image.height) == (said["width"], said["height"])
        assert 640 <= max(image.width, image.height) <= 1500  # never larger than the video
        assert (said["file_name"], round(said["length_seconds"])) == ("noise.mp4", 20)
        return said["frame_times"]

    for name in ("alice", "bob"):
        mcp = await app_of(app, who, http, name)
        whole = await look(mcp)
        assert len(whole) == 16 and whole[0] < 2 and whole[-1] > 18
        part = await look(mcp, start=5, end=7)
        assert len(part) == 9 and 4.95 < part[0] < 5.05 and 6.95 < part[-1] < 7.05
        (one,) = await look(mcp, start=6.5)
        assert abs(one - 6.5) < 0.05
        assert len(await look(mcp, start=5, end=7, frames=4)) == 4
        assert "only 20.0 seconds" in await mcp.refusal("view_video", id=str(video), start=30)
