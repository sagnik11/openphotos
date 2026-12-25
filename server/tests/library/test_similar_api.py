"""Reviewing photos that look alike, against Postgres (OP-066): what is compared, what a decision
does, who can touch what, and the time for 100 000 photos."""

import asyncio
import time
import uuid
import warnings
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from openphotos.db.models import Asset
from openphotos.media.derive import to_signed64

T0 = datetime(2024, 5, 1, 9, 0, 0)
SCENE = 0xF0A1B2C3D4E5968F  # negative as a signed bigint
# Smart search is off here; test_shots.py has it on.
NO_SHOTS = {"groups": [], "totalGroups": 0, "totalPhotos": 0, "state": "off", "unseen": 0}


async def shot(app: FastAPI, lib: uuid.UUID, second: int = 0, **columns: Any) -> uuid.UUID:
    """A processed photo of the scene."""
    values: dict[str, Any] = {
        "phash": to_signed64(SCENE),
        "taken_at_source": "exif",
        "preview_status": "ready",
    }
    return await add_asset(app, lib, taken=T0 + timedelta(seconds=second), **(values | columns))


async def listed(api: httpx.AsyncClient) -> dict[str, Any]:
    r = await api.get("/api/duplicates")
    assert r.status_code == 200, r.text
    return r.json()


async def groups(api: httpx.AsyncClient) -> list[list[str]]:
    return (await listed(api))["groups"]


async def resolve(
    api: httpx.AsyncClient, keep: list[uuid.UUID], trash: list[uuid.UUID]
) -> httpx.Response:
    body = {"keep": [str(i) for i in keep], "trash": [str(i) for i in trash]}
    return await api.post("/api/duplicates/resolve", json=body)


async def live(app: FastAPI) -> set[uuid.UUID]:
    async with app.state.sessionmaker() as db:
        return set(await db.scalars(select(Asset.id).where(Asset.trashed_at.is_(None))))


async def raw_pair(app: FastAPI, lib: uuid.UUID, second: int) -> tuple[uuid.UUID, uuid.UUID]:
    jpeg = await shot(app, lib, second, file_name="DSC_1.JPG")
    raw = await shot(app, lib, second, file_name="DSC_1.NEF", is_raw=True, paired_with=jpeg)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    return jpeg, raw


@pytest.mark.anyio
async def test_what_is_compared(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    lib = who.library()
    jpeg, _raw = await raw_pair(app, lib, 0)
    # A pair is one photo: on its own it is no group.
    assert await listed(api) == {
        "groups": [],
        "totalGroups": 0,
        "totalPhotos": 0,
        "compared": 1,
        "waiting": 0,
        "shots": NO_SHOTS,
    }
    second = await shot(app, lib, 2, phash=to_signed64(SCENE ^ 0b111))
    await shot(app, lib, 3, kind="video", mime="video/mp4")
    await shot(app, lib, 4, trashed_at=datetime.now().astimezone())
    await shot(app, lib, 5, phash=None, preview_status=None)  # no thumbnail yet
    await shot(app, lib, 6, taken_at_source=None)  # its RAW could still be found
    await shot(app, lib, 7, phash=None, preview_status="failed")  # never will be
    await shot(app, who.library("bob"), 1)
    assert await listed(api) == {
        "groups": [[str(jpeg), str(second)]],
        "totalGroups": 1,
        "totalPhotos": 2,
        "compared": 2,
        "waiting": 2,
        "shots": NO_SHOTS,
    }
    who.be("bob")
    assert await groups(api) == []


@pytest.mark.anyio
async def test_the_time_of_a_fallback_date_is_not_a_capture_time(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    near = to_signed64(SCENE ^ 0b11111)  # more than a copy differs by
    await shot(app, lib, 0, taken_at_source="upload-time")
    await shot(app, lib, 1, taken_at_source="upload-time", phash=near)
    assert await groups(api) == []


@pytest.mark.anyio
async def test_keep_best_trash_others_and_undo(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    best = await shot(app, lib, 0)
    jpeg, raw = await raw_pair(app, lib, 1)
    other = await shot(app, lib, 2)
    album = (await api.post("/api/albums", json={"name": "A", "assetIds": [str(other)]})).json()
    token = (await api.get("/api/library")).json()["syncToken"]

    r = await resolve(api, [best], [jpeg, other])
    assert (r.status_code, r.json()) == (200, {"count": 3}), r.text
    assert await live(app) == {best}
    assert await groups(api) == []
    changes = (await api.get("/api/changes", params={"since": token})).json()
    assert {str(jpeg), str(other)} <= set(changes["removedAssets"])
    assert [(a["id"], a["count"]) for a in changes["albums"]] == [(album["id"], 0)]

    r = await api.post("/api/assets/restore", json={"assetIds": [str(jpeg), str(other)]})
    assert r.json() == {"count": 3}
    assert await live(app) == {best, jpeg, raw, other}
    assert await groups(api) == [[str(best), str(jpeg), str(other)]]


@pytest.mark.anyio
async def test_photos_kept_together_are_not_shown_until_another_joins(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a, b, c = [await shot(app, lib, n) for n in range(3)]
    before = (await api.get("/api/library")).json()["syncToken"]
    assert (await resolve(api, [a, b, c, a], [])).json() == {"count": 0}
    assert await groups(api) == []
    # A review is not a change to the photos.
    assert (await api.get("/api/library")).json()["syncToken"] == before
    d = await shot(app, lib, 4)
    assert await groups(api) == [[str(i) for i in (a, b, c, d)]]
    assert (await resolve(api, [a, d], [b, c])).json() == {"count": 2}
    assert await groups(api) == []
    # Its only companion goes: there is nothing left to compare it with, and no old mark.
    assert (await resolve(api, [a], [d])).json() == {"count": 1}
    await shot(app, lib, 5)
    assert len(await groups(api)) == 1


@pytest.mark.anyio
async def test_nothing_moves_when_a_kept_photo_is_gone_or_on_both_lists(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    a, b = await shot(app, lib, 0), await shot(app, lib, 1)
    jpeg, raw = await raw_pair(app, lib, 2)
    foreign = await shot(app, who.library("bob"), 0)
    everything = await live(app)

    for keep in (foreign, uuid.uuid4()):  # the same answer for both
        r = await resolve(api, [a, keep], [b])
        assert (r.status_code, r.json()["detail"]["code"]) == (409, "keep_gone")
    for keep, trash in ((a, a), (raw, jpeg), (jpeg, raw)):
        r = await resolve(api, [keep], [trash])
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "keep_and_trash")
    assert (await resolve(api, [], [a])).status_code == 422
    assert await live(app) == everything

    # Somebody else's photo is skipped, not trashed.
    assert (await resolve(api, [a], [b, foreign])).json() == {"count": 1}
    assert await live(app) == everything - {b}
    r = await resolve(api, [b], [a])
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "keep_gone")


@pytest.mark.anyio
async def test_two_decisions_at_once_never_trash_the_whole_group(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    for n in range(5):
        a, b = await shot(app, lib, n * 1000), await shot(app, lib, n * 1000 + 1)
        replies = await asyncio.gather(resolve(api, [a], [b]), resolve(api, [b], [a]))
        assert sorted(r.status_code for r in replies) == [200, 409]
        assert len({a, b} & await live(app)) == 1


class TimingReport(UserWarning):
    """Measurements printed in the warnings summary."""


BULK = """
INSERT INTO assets (
    id, library_id, sha256, file_name, mime, kind, bytes, phash, preview_status,
    taken_at_local, taken_at_source, taken_at_sort
)
SELECT gen_random_uuid(), :lib, lpad(to_hex(g), 64, '0'), 'IMG_' || g || '.jpg', 'image/jpeg',
    'photo', 1000, hashtextextended((g / 4)::text, 0), 'ready', t, 'exif', t
FROM (
    SELECT g, timestamp '2020-01-01' + (g / 4) * interval '10 minutes'
        + (g % 4) * interval '1 second' AS t
    FROM generate_series(0, :n - 1) AS g
) AS shots
"""


@pytest.mark.anyio
async def test_a_100k_library_of_bursts(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    n = 100_000
    async with app.state.engine.begin() as conn:
        try:
            async with conn.begin_nested():
                await conn.execute(text("SET LOCAL session_replication_role = replica"))
        except DBAPIError:
            pass  # not a superuser: the triggers write the change log too, which is only slower
        await conn.execute(text(BULK), {"lib": who.library(), "n": n})
    async with app.state.engine.begin() as conn:
        await conn.execute(text("ANALYZE assets"))
    started = time.perf_counter()
    out = await listed(api)
    seconds = time.perf_counter() - started
    assert (out["compared"], out["totalGroups"], out["totalPhotos"]) == (n, n // 4, n)
    assert len(out["groups"]) == 500
    assert all(len(g) == 4 for g in out["groups"])
    warnings.warn(TimingReport(f"100k look-alikes: {seconds:.2f} s"), stacklevel=1)
    assert seconds < 20
