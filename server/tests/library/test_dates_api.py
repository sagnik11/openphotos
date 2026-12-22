"""Correcting capture dates against Postgres (OP-042): single and bulk edits in every mode,
daylight-saving edges, RAW+JPEG pairs, revert, If-Match conflicts, owner-only access, and that the
edit reaches the change feed, the listing order and the timeline index."""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import select, update

from openphotos.db.models import AlbumShare, Asset
from openphotos.ids import uuid7

T0 = datetime(2023, 7, 14, 10, 2, 0)
EXIF = {"taken_at_source": "exif", "taken_at_confidence": "high", "tz_offset_min": 120}


async def fresh(app: FastAPI, asset_id: uuid.UUID) -> Asset:
    async with app.state.sessionmaker() as db:
        return (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()


async def with_exif(app: FastAPI, lib: uuid.UUID, taken: datetime = T0, **kw: object) -> uuid.UUID:
    utc = (taken - timedelta(minutes=120)).replace(tzinfo=UTC)
    return await add_asset(app, lib, taken=taken, taken_at_utc=utc, **EXIF, **kw)  # type: ignore[arg-type]


async def pair(app: FastAPI, lib: uuid.UUID, taken: datetime) -> tuple[uuid.UUID, uuid.UUID]:
    jpeg = await with_exif(app, lib, taken, file_name="DSC_0001.JPG")
    raw = await with_exif(
        app,
        lib,
        taken,
        file_name="DSC_0001.NEF",
        mime="image/x-nikon-nef",
        is_raw=True,
        paired_with=jpeg,
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    return jpeg, raw


async def patch(
    api: httpx.AsyncClient, asset: uuid.UUID, taken_at: object, **headers: str
) -> httpx.Response:
    return await api.patch(f"/api/assets/{asset}", json={"takenAt": taken_at}, headers=headers)


async def bulk(api: httpx.AsyncClient, ids: list[uuid.UUID], **body: object) -> httpx.Response:
    return await api.post("/api/assets/dates", json={"assetIds": [str(i) for i in ids], **body})


@pytest.mark.anyio
async def test_patch_sets_the_date_and_keeps_the_original(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await with_exif(app, who.library())
    r = await patch(api, a, {"local": "2023-07-14T11:02:00"}, **{"If-Match": '"1"'})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["takenAt"] == {
        "local": "2023-07-14T11:02:00",
        "tzOffsetMin": 120,  # omitted: the photo keeps its own zone
        "source": "user",
    }
    assert row["takenAtOriginal"] == {
        "local": "2023-07-14T10:02:00",
        "tzOffsetMin": 120,
        "source": "exif",
    }
    assert row["sortKey"] == "2023-07-14T11:02:00.000000"
    assert row["rev"] == 2 and r.headers["etag"] == '"2"'
    stored = await fresh(app, a)
    assert stored.taken_at_utc == datetime(2023, 7, 14, 9, 2, tzinfo=UTC)
    assert stored.taken_at_confidence == "high"

    # A second edit keeps the first original, not the first edit.
    r2 = await patch(api, a, {"local": "2020-01-01T00:00:00", "tzOffsetMin": -300})
    assert r2.json()["takenAtOriginal"]["local"] == "2023-07-14T10:02:00"
    assert r2.json()["takenAt"]["tzOffsetMin"] == -300
    assert (await fresh(app, a)).taken_at_utc == datetime(2020, 1, 1, 5, 0, tzinfo=UTC)


@pytest.mark.anyio
async def test_patch_with_a_named_zone_and_unknown_zone(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await with_exif(app, who.library())
    winter = await patch(api, a, {"local": "2024-01-15T12:00:00", "timeZone": "Europe/Berlin"})
    assert winter.json()["takenAt"]["tzOffsetMin"] == 60
    summer = await patch(api, a, {"local": "2024-07-15T12:00:00", "timeZone": "Europe/Berlin"})
    assert summer.json()["takenAt"]["tzOffsetMin"] == 120
    gap = await patch(api, a, {"local": "2024-03-31T02:30:00", "timeZone": "Europe/Berlin"})
    assert gap.json()["takenAt"]["tzOffsetMin"] == 60  # the wall clock that never happened
    unknown = await patch(api, a, {"local": "2024-07-15T12:00:00", "tzOffsetMin": None})
    assert unknown.json()["takenAt"]["tzOffsetMin"] is None
    assert (await fresh(app, a)).taken_at_utc is None


@pytest.mark.anyio
async def test_patch_validation(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    a = await with_exif(app, who.library())
    for bad in (
        {"local": "yesterday"},
        {"local": "2023-07-14T11:02:00+02:00"},
        {"local": "2023-07-14T11:02:00", "tzOffsetMin": 900},
        {"local": "2023-07-14T11:02:00", "timeZone": "Mars/Base"},
        {"local": "2023-07-14T11:02:00", "timeZone": "Europe/Berlin", "tzOffsetMin": 60},
        {"local": "2023-07-14T11:02:00", "extra": 1},
    ):
        assert (await patch(api, a, bad)).status_code == 422, bad
    out_of_range = await patch(api, a, {"local": "1850-01-01T00:00:00"})
    assert out_of_range.status_code == 422
    assert out_of_range.json()["detail"]["code"] == "invalid_date"
    assert (await patch(api, uuid.uuid4(), {"local": "2023-07-14T11:02:00"})).status_code == 404
    assert (await fresh(app, a)).taken_at_source == "exif"  # nothing was written


@pytest.mark.anyio
async def test_patch_conflict_412_with_the_current_row(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await with_exif(app, who.library())
    ok = await patch(api, a, {"local": "2023-07-14T11:02:00"}, **{"If-Match": '"1"'})
    assert ok.status_code == 200
    stale = await patch(api, a, {"local": "2023-07-14T12:02:00"}, **{"If-Match": '"1"'})
    assert stale.status_code == 412
    detail = stale.json()["detail"]
    assert detail["code"] == "conflict"
    assert detail["asset"]["rev"] == 2
    assert detail["asset"]["takenAt"]["local"] == "2023-07-14T11:02:00"
    assert (await fresh(app, a)).taken_at_local == datetime(2023, 7, 14, 11, 2)
    # Without If-Match the write applies.
    assert (await patch(api, a, {"local": "2023-07-14T12:02:00"})).status_code == 200


@pytest.mark.anyio
async def test_revert_restores_the_extracted_date(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await with_exif(app, who.library())
    assert (await patch(api, a, None)).status_code == 200  # never edited: nothing to do
    assert (await fresh(app, a)).rev == 1
    await patch(api, a, {"local": "2001-02-03T04:05:06", "tzOffsetMin": 0})
    r = await patch(api, a, None, **{"If-Match": '"2"'})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["takenAt"] == {"local": "2023-07-14T10:02:00", "tzOffsetMin": 120, "source": "exif"}
    assert row["takenAtOriginal"] is None and row["rev"] == 3
    stored = await fresh(app, a)
    assert stored.taken_at_utc == datetime(2023, 7, 14, 8, 2, tzinfo=UTC)
    assert (stored.taken_at_confidence, stored.taken_at_original) == ("high", None)


@pytest.mark.anyio
async def test_revert_without_a_known_original_is_409(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    # Edited before the metadata stage ran: nothing was extracted yet.
    a = await add_asset(app, who.library(), taken=None)
    assert (await patch(api, a, {"local": "2023-07-14T11:02:00"})).status_code == 200
    r = await patch(api, a, None)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_original"


@pytest.mark.anyio
async def test_the_edit_moves_the_photo_in_every_view(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    old = await with_exif(app, lib, T0 - timedelta(days=10))
    mid = await with_exif(app, lib, T0)
    new = await with_exif(app, lib, T0 + timedelta(days=10))
    token = (await api.get("/api/library")).json()["syncToken"]
    index = await api.post("/api/timeline/index", json={})
    etag = index.headers["etag"]
    assert (
        await api.post("/api/timeline/index", json={}, headers={"If-None-Match": etag})
    ).status_code == 304

    r = await patch(api, old, {"local": "2024-01-01T00:00:00"})
    assert r.status_code == 200

    order = [row["id"] for row in (await api.get("/api/assets")).json()["items"]]
    assert order == [str(old), str(new), str(mid)]
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [row["id"] for row in changes["assets"]] == [str(old)]
    assert changes["assets"][0]["takenAt"]["source"] == "user"
    assert changes["assets"][0]["sortKey"] == "2024-01-01T00:00:00.000000"
    assert changes["removedAssets"] == []
    after = await api.post("/api/timeline/index", json={}, headers={"If-None-Match": etag})
    assert after.status_code == 200 and after.headers["etag"] != etag


@pytest.mark.anyio
async def test_the_edit_touches_the_albums_that_hold_the_photo(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a = await with_exif(app, lib)
    album = (await api.post("/api/albums", json={"name": "Trip", "assetIds": [str(a)]})).json()
    token = (await api.get("/api/library")).json()["syncToken"]
    await patch(api, a, {"local": "2024-01-01T00:00:00"})
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [x["id"] for x in changes["albums"]] == [album["id"]]


@pytest.mark.anyio
async def test_bulk_set(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    ids = [await with_exif(app, lib, T0 + timedelta(hours=i)) for i in range(3)]
    r = await bulk(api, ids, mode="set", takenAt={"local": "2022-02-02T02:02:00"})
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 3 and r.json()["skipped"] == []
    assert r.json()["syncToken"]
    for i in ids:
        row = await fresh(app, i)
        assert row.taken_at_local == datetime(2022, 2, 2, 2, 2)
        assert (row.taken_at_source, row.tz_offset_min) == ("user", 120)  # own zone kept
        assert row.taken_at_original is not None


@pytest.mark.anyio
async def test_bulk_shift_a_camera_clock_one_hour_wrong(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a = await with_exif(app, lib, T0)
    b = await with_exif(app, lib, datetime(2023, 12, 31, 23, 30))
    undated = await add_asset(app, lib, taken=None)
    r = await bulk(api, [a, b, undated], mode="shift", hours=1)
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 2
    assert r.json()["skipped"] == [{"id": str(undated), "reason": "no_date"}]
    assert (await fresh(app, a)).taken_at_local == datetime(2023, 7, 14, 11, 2)
    assert (await fresh(app, b)).taken_at_local == datetime(2024, 1, 1, 0, 30)  # across the year
    assert (await fresh(app, a)).taken_at_utc == datetime(2023, 7, 14, 9, 2, tzinfo=UTC)
    back = await bulk(api, [a], mode="shift", days=-1, hours=-1, minutes=-2)
    assert back.status_code == 200
    assert (await fresh(app, a)).taken_at_local == datetime(2023, 7, 13, 10, 0)


@pytest.mark.anyio
async def test_bulk_shift_validation(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    a = await with_exif(app, who.library())
    assert (await bulk(api, [a], mode="shift")).status_code == 422  # zero shift
    assert (await bulk(api, [a], mode="shift", days=1000000)).status_code == 422
    assert (await bulk(api, [a], mode="nap")).status_code == 422
    assert (await bulk(api, [], mode="revert")).status_code == 422
    too_many = [uuid.uuid4() for _ in range(1001)]
    assert (await bulk(api, too_many, mode="revert")).status_code == 422
    r = await bulk(api, [a], mode="shift", days=36500)  # lands in 2123
    assert r.status_code == 200
    assert r.json()["count"] == 0 and r.json()["skipped"][0]["reason"] == "out_of_range"


@pytest.mark.anyio
async def test_bulk_zone_keep_wall_clock_or_keep_instant(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    summer = await with_exif(app, lib, datetime(2024, 7, 15, 12, 0))
    winter = await with_exif(app, lib, datetime(2024, 1, 15, 12, 0))
    unknown = await add_asset(app, lib, taken=datetime(2024, 1, 15, 12, 0))

    wall = await bulk(api, [summer, winter], mode="zone", timeZone="America/New_York", keep="wall")
    assert wall.json()["count"] == 2
    s, w = await fresh(app, summer), await fresh(app, winter)
    assert (s.taken_at_local, s.tz_offset_min) == (datetime(2024, 7, 15, 12, 0), -240)
    assert (w.taken_at_local, w.tz_offset_min) == (datetime(2024, 1, 15, 12, 0), -300)
    assert s.taken_at_utc == datetime(2024, 7, 15, 16, 0, tzinfo=UTC)

    # Back to the camera's zone, keeping the moment: the wall clock follows the DST rule per photo.
    inst = await bulk(api, [summer, winter], mode="zone", tzOffsetMin=60, keep="instant")
    assert inst.json()["count"] == 2
    s, w = await fresh(app, summer), await fresh(app, winter)
    assert s.taken_at_local == datetime(2024, 7, 15, 17, 0) and s.tz_offset_min == 60
    assert w.taken_at_local == datetime(
        2024, 1, 15, 18, 0
    )  # 12:00 in New York in winter is 17:00 UTC

    skipped = await bulk(api, [unknown], mode="zone", tzOffsetMin=60, keep="instant")
    assert skipped.json()["skipped"] == [{"id": str(unknown), "reason": "unknown_instant"}]
    # Keeping the wall clock needs no instant: the zone is just assigned.
    assigned = await bulk(api, [unknown], mode="zone", tzOffsetMin=60, keep="wall")
    assert assigned.json()["count"] == 1
    assert (await fresh(app, unknown)).taken_at_utc == datetime(2024, 1, 15, 11, 0, tzinfo=UTC)

    for bad in ({}, {"tzOffsetMin": 60, "timeZone": "Europe/Berlin"}, {"timeZone": "No/Where"}):
        assert (await bulk(api, [summer], mode="zone", keep="wall", **bad)).status_code == 422
    assert (await bulk(api, [summer], mode="zone", tzOffsetMin=60)).status_code == 422  # keep


@pytest.mark.anyio
async def test_bulk_revert(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    edited = await with_exif(app, lib)
    untouched = await with_exif(app, lib, T0 + timedelta(days=1))
    early = await add_asset(app, lib, taken=None)
    await bulk(api, [edited, early], mode="shift", hours=1)  # early has no date: skipped
    await bulk(api, [early], mode="set", takenAt={"local": "2022-01-01T00:00:00"})
    r = await bulk(api, [edited, untouched, early], mode="revert")
    assert r.status_code == 200
    assert r.json()["count"] == 1  # the untouched one is not counted
    assert r.json()["skipped"] == [{"id": str(early), "reason": "no_original"}]
    reverted = await fresh(app, edited)
    assert (reverted.taken_at_local, reverted.taken_at_source) == (T0, "exif")
    assert (await fresh(app, early)).taken_at_source == "user"


@pytest.mark.anyio
async def test_a_pair_is_edited_together(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    jpeg, raw = await pair(app, lib, T0)
    r = await patch(api, raw, {"local": "2022-02-02T02:02:00"})  # named by the hidden RAW
    assert r.status_code == 200 and r.json()["id"] == str(jpeg)
    for i in (jpeg, raw):
        row = await fresh(app, i)
        assert (row.taken_at_local, row.taken_at_source) == (datetime(2022, 2, 2, 2, 2), "user")

    shifted = await bulk(api, [jpeg], mode="shift", minutes=30)
    assert shifted.json()["count"] == 2  # both files
    assert (await fresh(app, raw)).taken_at_local == datetime(2022, 2, 2, 2, 32)

    reverted = await patch(api, jpeg, None)
    assert reverted.status_code == 200
    for i in (jpeg, raw):
        assert (await fresh(app, i)).taken_at_local == T0
    token = (await api.get("/api/library")).json()["syncToken"]
    await patch(api, jpeg, {"local": "2021-01-01T00:00:00"})
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert [x["id"] for x in changes["assets"]] == [str(jpeg)]
    assert changes["removedAssets"] == [str(raw)]  # the RAW stays hidden behind its JPEG


@pytest.mark.anyio
async def test_only_the_owner_can_edit_dates(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library()
    mine = await with_exif(app, alice, file_name="a.jpg")
    album = (await api.post("/api/albums", json={"name": "Shared", "assetIds": [str(mine)]})).json()
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=uuid.UUID(album["id"]),
                library_id=alice,
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()
    who.be("bob")
    assert (await api.get(f"/api/assets/{mine}")).status_code == 200  # he can read it
    assert (await patch(api, mine, {"local": "2000-01-01T00:00:00"})).status_code == 404
    r = await bulk(api, [mine], mode="shift", hours=1)
    assert r.status_code == 200
    assert r.json()["count"] == 0 and r.json()["skipped"] == [
        {"id": str(mine), "reason": "not_found"}
    ]
    assert (await fresh(app, mine)).taken_at_local == T0


@pytest.mark.anyio
async def test_trashed_assets_are_not_edited(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    a = await with_exif(app, who.library())
    assert (await api.post("/api/assets/trash", json={"assetIds": [str(a)]})).status_code == 200
    assert (await patch(api, a, {"local": "2000-01-01T00:00:00"})).status_code == 404
    r = await bulk(api, [a], mode="revert")
    assert r.json()["skipped"] == [{"id": str(a), "reason": "not_found"}]
