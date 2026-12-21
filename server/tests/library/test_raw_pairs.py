"""RAW+JPEG pairs in the library (OP-030 over OP-027's pairing): one item, the JPEG, badged with
its RAW; favorites and albums land on the JPEG; the trash takes both."""

import uuid
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import func, insert, select, update

from openphotos.db.models import AlbumAsset, Asset

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def pair(app: FastAPI, lib: uuid.UUID, taken: datetime) -> tuple[uuid.UUID, uuid.UUID]:
    """A JPEG and its RAW, linked both ways as the metadata stage does."""
    jpeg = await add_asset(app, lib, taken=taken, file_name="DSC_0001.JPG", roles=("original",))
    raw = await add_asset(
        app,
        lib,
        taken=taken,
        file_name="DSC_0001.NEF",
        mime="image/x-nikon-nef",
        is_raw=True,
        paired_with=jpeg,
        roles=("original",),
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    return jpeg, raw


async def ids(api: httpx.AsyncClient, **params: str) -> list[str]:
    r = await api.get("/api/assets", params=params)
    assert r.status_code == 200, r.text
    return [row["id"] for row in r.json()["items"]]


@pytest.mark.anyio
async def test_a_pair_lists_as_its_jpeg_with_the_raw_named(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    single = await add_asset(app, lib, taken=T0 + timedelta(days=1))
    jpeg, raw = await pair(app, lib, T0)

    page = (await api.get("/api/assets")).json()
    assert [r["id"] for r in page["items"]] == [str(single), str(jpeg)]
    row = page["items"][1]
    assert row["isRaw"] is False
    assert row["pair"]["id"] == str(raw)
    assert row["pair"]["isRaw"] is True
    assert row["pair"]["fileName"] == "DSC_0001.NEF"
    assert row["pair"]["original"]  # the RAW's original downloads with its own version
    assert page["items"][0]["pair"] is None
    summary = (await api.get("/api/library")).json()
    assert summary["assets"] == 2

    # Asked for, the RAW is listed too, naming its JPEG.
    both = (await api.get("/api/assets", params={"includeRawPairs": "true"})).json()["items"]
    assert {r["id"] for r in both} == {str(single), str(jpeg), str(raw)}
    assert next(r for r in both if r["id"] == str(raw))["pair"]["id"] == str(jpeg)
    # The asset detail still answers for the RAW.
    detail = await api.get(f"/api/assets/{raw}")
    assert detail.status_code == 200 and detail.json()["row"]["isRaw"] is True


@pytest.mark.anyio
async def test_the_change_feed_reports_the_raw_twin_as_removed(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    token = (await api.get("/api/library")).json()["syncToken"]
    jpeg, raw = await pair(app, lib, T0)
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [r["id"] for r in changes["assets"]] == [str(jpeg)]
    assert changes["assets"][0]["pair"]["id"] == str(raw)
    assert changes["removedAssets"] == [str(raw)]


@pytest.mark.anyio
async def test_favorites_and_albums_apply_to_the_displayed_jpeg(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    jpeg, raw = await pair(app, lib, T0)

    # A favorite sent for the RAW lands on the JPEG.
    r = await api.put(f"/api/assets/{raw}/favorite")
    assert r.status_code == 200 and r.json()["id"] == str(jpeg) and r.json()["favorite"] is True
    assert await ids(api, favorite="true") == [str(jpeg)]

    created = await api.post("/api/albums", json={"name": "Shoot", "assetIds": [str(raw)]})
    assert created.status_code == 201 and created.json()["count"] == 1
    album = created.json()["id"]
    assert await ids(api, album=album) == [str(jpeg)]
    added = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(jpeg)]})
    assert added.json() == {"count": 0}  # already in it as the pair

    # Membership recorded on the RAW (before the pair was linked) still shows the pair.
    async with app.state.sessionmaker() as db:
        await db.execute(
            insert(AlbumAsset).values(album_id=uuid.UUID(album), asset_id=raw, library_id=lib)
        )
        await db.commit()
    assert await ids(api, album=album) == [str(jpeg)]
    assert (await api.get(f"/api/albums/{album}")).json()["count"] == 1
    removed = await api.post(f"/api/albums/{album}/assets/remove", json={"assetIds": [str(jpeg)]})
    assert removed.json() == {"count": 2}
    assert await ids(api, album=album) == []


@pytest.mark.anyio
async def test_trashing_the_pair_takes_both_files_and_a_lone_raw_shows_again(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    jpeg, raw = await pair(app, lib, T0)
    r = await api.post("/api/assets/trash", json={"assetIds": [str(jpeg)]})
    assert r.json() == {"count": 2}
    assert await ids(api) == []

    jpeg2, raw2 = await pair(app, lib, T0 + timedelta(days=1))
    # The JPEG alone goes to the trash some other way: the RAW is shown by itself again.
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg2).values(trashed_at=func.now()))
        await db.commit()
        assert await db.scalar(select(Asset.trashed_at).where(Asset.id == raw2)) is None
    page = (await api.get("/api/assets")).json()["items"]
    assert [r["id"] for r in page] == [str(raw2)]
    assert page[0]["pair"] is None
