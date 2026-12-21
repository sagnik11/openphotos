"""ZIP downloads against Postgres (SHR-5): album and selection archives, the download link flow,
access checks, the file cap, and RAW+JPEG pairs."""

import io
import zipfile
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, code, data_of, make_album, share
from sqlalchemy import update

from openphotos.db.models import Asset, DownloadLink

T0 = datetime(2024, 5, 1, 9, 0, 0)


def unzip(content: bytes) -> dict[str, bytes]:
    archive = zipfile.ZipFile(io.BytesIO(content))
    assert archive.testzip() is None
    assert all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist())
    return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.anyio
async def test_recipient_downloads_the_whole_album(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    first = await add_asset(app, alice, taken=T0, file_name="IMG_0001.jpg", data=data_of(1))
    same_name = await add_asset(app, alice, taken=T0, file_name="img_0001.JPG", data=data_of(2))
    jpeg = await add_asset(app, alice, taken=T0, file_name="IMG_7.JPG", data=data_of(3))
    raw = await add_asset(
        app, alice, taken=T0, file_name="IMG_7.CR3", mime="image/x-canon-cr3", is_raw=True,
        data=data_of(4, 300_000),
    )  # fmt: skip
    trashed = await add_asset(app, alice, taken=T0, file_name="gone.jpg")
    await add_asset(app, alice, taken=T0, file_name="private.jpg")  # not in the album
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    album = await make_album(api, "Goa 2024", [first, same_name, jpeg, trashed])
    await api.post("/api/assets/trash", json={"assetIds": [str(trashed)]})
    await share(api, album, "bob@example.test")

    who.be("bob")
    r = await api.post("/api/downloads", json={"albumId": album})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].startswith('attachment; filename="Goa 2024.zip"')
    assert r.headers["content-length"] == str(len(r.content))
    assert r.headers["cache-control"] == "no-store"
    files = unzip(r.content)
    assert files == {
        "IMG_0001.jpg": data_of(1),
        "img_0001 (2).JPG": data_of(2),
        "IMG_7.JPG": data_of(3),
        "IMG_7.CR3": data_of(4, 300_000),
    }


@pytest.mark.anyio
async def test_selection_needs_every_id_readable(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    shared = await add_asset(app, alice, file_name="a.jpg", data=data_of(5))
    private = await add_asset(app, alice, file_name="b.jpg")
    album = await make_album(api, "Goa", [shared])
    await share(api, album, "bob@example.test")
    who.be("bob")
    mine = await add_asset(app, who.library("bob"), file_name="mine.jpg", data=data_of(6))
    ok = await api.post("/api/downloads", json={"assetIds": [str(shared), str(mine)]})
    assert ok.status_code == 200
    assert unzip(ok.content) == {"a.jpg": data_of(5), "mine.jpg": data_of(6)}
    assert ok.headers["content-disposition"].startswith('attachment; filename="OpenPhotos (2).zip"')
    bad = await api.post("/api/downloads", json={"assetIds": [str(shared), str(private)]})
    assert bad.status_code == 404 and code(bad) == "not_found"
    assert (await api.post("/api/downloads", json={})).status_code == 422
    both = {"albumId": album, "assetIds": [str(shared)]}
    assert (await api.post("/api/downloads", json=both)).status_code == 422


@pytest.mark.anyio
async def test_download_link_flow(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    photo = await add_asset(app, who.library("alice"), file_name="a.jpg", data=data_of(7))
    album = await make_album(api, "Goa", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    who.be("bob")
    link = await api.post("/api/downloads/links", json={"albumId": album})
    assert link.status_code == 201
    url = link.json()["url"]
    assert url.startswith("/api/downloads/") and link.json()["expiresAt"]
    # A plain GET without the CSRF header (a browser navigation), usable more than once.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    ) as browser:
        for _ in range(2):
            r = await browser.get(url)
            assert r.status_code == 200 and unzip(r.content) == {"a.jpg": data_of(7)}
        # Someone else's session cannot use it.
        who.be("carol")
        assert (await browser.get(url)).status_code == 404
        # After a revoke, the link no longer works for Bob either.
        who.be("alice")
        await api.delete(f"/api/albums/{album}/shares/{share_id}")
        who.be("bob")
        assert (await browser.get(url)).status_code == 404
        assert (await browser.get("/api/downloads/not-a-real-token-at-all")).status_code == 404
    who.be("alice")
    url = (await api.post("/api/downloads/links", json={"albumId": album})).json()["url"]
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(DownloadLink).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    assert (await api.get(url)).status_code == 404
    # Links are only made for what the user can see.
    who.be("carol")
    assert (await api.post("/api/downloads/links", json={"albumId": album})).status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize("settings_overrides", [{"download_max_files": 2}])
async def test_file_cap(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library("alice")
    ids = [await add_asset(app, lib, file_name=f"{i}.jpg") for i in range(3)]
    album = await make_album(api, "Big", ids)
    r = await api.post("/api/downloads", json={"albumId": album})
    assert r.status_code == 413 and code(r) == "too_many_files"
    assert r.json()["detail"]["limit"] == 2
    # The link is refused up front too, for an album and for a selection.
    r = await api.post("/api/downloads/links", json={"albumId": album})
    assert r.status_code == 413 and code(r) == "too_many_files"
    assert r.json()["detail"]["limit"] == 2
    r = await api.post("/api/downloads/links", json={"assetIds": [str(i) for i in ids]})
    assert r.status_code == 413 and code(r) == "too_many_files"
    ok = await api.post("/api/downloads/links", json={"assetIds": [str(i) for i in ids[:2]]})
    assert ok.status_code == 201


@pytest.mark.anyio
async def test_owner_downloads_include_contributions(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    mine = await add_asset(app, who.library("alice"), file_name="a.jpg", data=data_of(8))
    album = await make_album(api, "Trip", [mine])
    await share(api, album, "bob@example.test", "contributor")
    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), file_name="a.jpg", data=data_of(9))
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
    who.be("alice")
    r = await api.post("/api/downloads", json={"albumId": album})
    assert sorted(unzip(r.content).values()) == sorted([data_of(8), data_of(9)])
