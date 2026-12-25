"""What a person gets clips from (``openphotos.media.clips.load_video``), and whether the location
has to be removed for them (``openphotos.sharing.cleaning.must_clean``)."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, add_object, make_album, share
from sqlalchemy import update

from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, AssetVideo
from openphotos.media.clips import NotAVideo, NotReady, Source, Video, load_video
from openphotos.sharing.cleaning import must_clean

pytestmark = pytest.mark.anyio
BOB = "bob@example.test"


async def add_video(app: FastAPI, library: uuid.UUID, status: str | None) -> uuid.UUID:
    film = await add_asset(
        app, library, file_name="b.mp4", mime="video/mp4", data=b"original", gps_lat=48.5,
        gps_lon=2.25, gps_source="container",
    )  # fmt: skip
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == film).values(kind="video"))
        if status:
            db.add(AssetVideo(asset_id=film, library_id=library, proxy_status=status))
        await db.commit()
    return film


async def load(app: FastAPI, who: Who, asset: uuid.UUID) -> Video | None:
    async with app.state.sessionmaker() as db:
        return await load_video(db, app.state.keyring, who.user(), asset)


async def clean(app: FastAPI, who: Who, video: Video) -> bool:
    async with app.state.sessionmaker() as db:
        return await must_clean(
            db,
            viewer_library=who.library(),
            library_id=video.library_id,
            asset_id=video.asset_id,
        )


async def read(app: FastAPI, source: Source) -> bytes:
    stream = await EncryptedStore(app.state.store).get(
        source.target.key,
        kek=source.kek,
        expect=source.target.expect,
        header=source.target.header,
        plaintext_bytes=source.target.plaintext_bytes,
    )
    return b"".join([piece async for piece in stream])


async def test_the_files_of_a_video(app: FastAPI, who: Who) -> None:
    alice = who.library("alice")
    waiting = await add_video(app, alice, None)
    video = await load(app, who, waiting)
    assert video is not None and video.original is not None and video.preview is None
    assert await read(app, video.original) == b"original"
    with pytest.raises(NotReady):
        video.for_clip("preview")
    await add_object(app, alice, waiting, "video720", b"small copy")
    video = await load(app, who, waiting)
    assert video is not None and video.preview is not None
    assert await read(app, video.preview) == b"small copy"

    video = await load(app, who, await add_video(app, alice, "direct"))
    assert video is not None and video.final
    with pytest.raises(NotAVideo):
        await load(app, who, await add_asset(app, alice))


async def test_who_gets_it_and_whether_with_its_location(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    film = await add_video(app, who.library("alice"), "direct")
    own = await load(app, who, film)
    assert own is not None and not await clean(app, who, own)
    who.be("bob")
    assert await load(app, who, film) is None

    who.be("alice")
    album = await make_album(api, "Paris", [film])
    share_id = (await share(api, album, BOB)).json()["share"]["id"]
    who.be("bob")
    video = await load(app, who, film)
    assert video is not None and await clean(app, who, video)

    who.be("alice")
    r = await api.patch(f"/api/albums/{album}/shares/{share_id}", json={"includeLocation": True})
    assert r.status_code == 200, r.text
    who.be("bob")
    assert not await clean(app, who, video)
    who.be("carol")
    assert await clean(app, who, video)

    who.be("alice")  # took the position back: the file still says it
    r = await api.patch(f"/api/assets/{film}/location", json={"mode": "remove"})
    assert r.status_code == 200, r.text
    who.be("bob")
    assert await clean(app, who, video)
