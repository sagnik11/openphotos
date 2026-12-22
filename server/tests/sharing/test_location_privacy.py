"""Location privacy in shared albums (OP-063): what the asset detail and the rows say about where
another person's photo was taken. The filters, facets and index: library/test_facets_api.py."""

from datetime import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, make_album, share
from sqlalchemy import update

from openphotos.db.models import Asset

T0 = datetime(2024, 5, 1, 9, 0, 0)
GPS: dict[str, Any] = {"gps_lat": 48.8584, "gps_lon": 2.2945, "gps_alt": 35.0, "gps_source": "exif"}
SHOWN = (48.8584, 2.2945, 35.0)
HIDDEN = (None, None, None)


async def detail(api: httpx.AsyncClient, asset: object) -> dict[str, Any]:
    r = await api.get(f"/api/assets/{asset}")
    assert r.status_code == 200, r.text
    return r.json()


def position(body: dict[str, Any]) -> tuple[Any, Any, Any]:
    meta = body["metadata"]
    return meta["latitude"], meta["longitude"], meta["altitude"]


@pytest.mark.anyio
async def test_the_detail_gives_coordinates_to_the_owner_only(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    jpeg = await add_asset(app, alice, taken=T0, file_name="IMG_7.JPG", **GPS)
    raw = await add_asset(
        app, alice, taken=T0, file_name="IMG_7.CR3", mime="image/x-canon-cr3", is_raw=True, **GPS
    )
    plain = await add_asset(app, alice, taken=T0, file_name="plain.jpg")
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    album = await make_album(api, "Paris", [jpeg, plain])
    await share(api, album, "bob@example.test", "contributor")
    for asset in (jpeg, raw):  # the owner: as before
        body = await detail(api, asset)
        assert position(body) == SHOWN
        assert body["row"]["location"] == {"lat": 48.8584, "lon": 2.2945}

    who.be("bob")
    for asset in (jpeg, raw, plain):  # the RAW is readable through its partner
        body = await detail(api, asset)
        assert position(body) == HIDDEN
        assert body["row"]["location"] is None
        assert "48.858" not in str(body) and "2.2945" not in str(body)

    # What Bob contributes is his: Alice owns the album, not his photo's location.
    theirs = await add_asset(app, who.library("bob"), taken=T0, file_name="bob.jpg", **GPS)
    r = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(theirs)]})
    assert r.status_code == 200, r.text
    assert position(await detail(api, theirs)) == SHOWN
    who.be("alice")
    assert position(await detail(api, theirs)) == HIDDEN


@pytest.mark.anyio
async def test_a_date_from_the_gps_clock_does_not_say_so_to_others(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    photo = await add_asset(app, alice, taken=T0, taken_at_source="gps", **GPS)
    edited = await add_asset(
        app,
        alice,
        taken=T0,
        taken_at_source="user",
        taken_at_original={"local": "2024-05-01T08:00:00", "source": "gps"},
        **GPS,
    )
    album = await make_album(api, "Paris", [photo, edited])
    await share(api, album, "bob@example.test")

    async def sources() -> list[str | None]:
        rows = (await api.get("/api/assets", params={"album": album})).json()["items"]
        by_id = {r["id"]: r for r in rows}
        assert (await detail(api, photo))["row"]["takenAt"] == by_id[str(photo)]["takenAt"]
        original = by_id[str(edited)]["takenAtOriginal"]
        assert original["local"] == "2024-05-01T08:00:00"
        return [by_id[str(photo)]["takenAt"]["source"], original["source"]]

    assert await sources() == ["gps", "gps"]
    who.be("bob")
    assert await sources() == ["exif-other", "exif-other"]
