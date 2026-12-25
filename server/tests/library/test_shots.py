"""Similar shots on ``/api/duplicates`` (OP-066), from the stored thumbnail through the ``embed``
job, with a model in miniature that knows four colours."""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who
from sqlalchemy import event, update
from test_search import T0, be, index, on, photo  # noqa: F401  (``on`` is a fixture)

from openphotos.db.models import Asset, AssetVector
from openphotos.media.derive import to_signed64

pytestmark = pytest.mark.anyio

SCENE = 0xF0A1B2C3D4E5968F


async def shot(app: FastAPI, lib: uuid.UUID, colour: str, second: int, **columns: Any) -> uuid.UUID:
    """A photo whose hash is unlike every other, unless it is given."""
    values = {
        "phash": to_signed64(uuid.uuid4().int & ((1 << 64) - 1)),
        "taken_at_source": "exif",
        "taken": T0 + timedelta(seconds=second),
    }
    return await photo(app, lib, colour, **(values | columns))


async def listed(api: httpx.AsyncClient) -> dict[str, Any]:
    r = await api.get("/api/duplicates")
    assert r.status_code == 200, r.text
    return r.json()


async def both(api: httpx.AsyncClient) -> tuple[list[list[str]], list[list[str]]]:
    out = await listed(api)
    assert out["shots"]["state"] == "ready"
    return out["groups"], out["shots"]["groups"]


def ids(*assets: uuid.UUID) -> list[str]:
    return [str(a) for a in assets]


async def test_similar_shots_are_apart_from_what_is_nearly_identical(
    on: FastAPI,  # noqa: F811
    api: httpx.AsyncClient,
    who: Who,
) -> None:
    lib = who.library()
    first = await shot(on, lib, "red", 0)
    green = [await shot(on, lib, "green", n, phash=to_signed64(SCENE)) for n in (5, 6)]
    jpeg = await shot(on, lib, "red", 60, file_name="DSC_1.JPG")
    raw = await shot(on, lib, "red", 60, file_name="DSC_1.NEF", is_raw=True, paired_with=jpeg)
    async with on.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    much_later = await shot(on, lib, "red", 86400)
    await shot(on, who.library("bob"), "red", 30)

    before = await listed(api)  # nothing has been looked at
    assert before["groups"] == [ids(*green)]
    assert before["shots"] == {
        "groups": [],
        "totalGroups": 0,
        "totalPhotos": 0,
        "state": "ready",
        "unseen": 5,
    }

    await index(on)
    out = await listed(api)
    assert out["groups"] == [ids(*green)]
    assert out["shots"] == {
        "groups": [ids(first, jpeg)],
        "totalGroups": 1,
        "totalPhotos": 2,
        "state": "ready",
        "unseen": 0,
    }
    # The pair goes to the trash as one, and Undo brings the group back.
    r = await api.post(
        "/api/duplicates/resolve", json={"keep": ids(first), "trash": ids(jpeg, much_later)}
    )
    assert r.json() == {"count": 3}
    assert await both(api) == ([ids(*green)], [])
    await api.post("/api/assets/restore", json={"assetIds": ids(jpeg, much_later)})
    assert await both(api) == ([ids(*green)], [ids(first, jpeg)])

    be(who, "bob")
    assert await both(api) == ([], [])


async def test_shots_that_were_kept_do_not_come_back(
    on: FastAPI,  # noqa: F811
    api: httpx.AsyncClient,
    who: Who,
) -> None:
    lib = who.library()
    alike = [await shot(on, lib, "blue", n, phash=to_signed64(SCENE)) for n in (0, 1)]
    other = await shot(on, lib, "blue", 300)
    await index(on)
    assert await both(api) == ([], [ids(*alike, other)])
    await api.post("/api/duplicates/resolve", json={"keep": ids(*alike, other)})
    assert await both(api) == ([], [])

    # Not either with smart search switched off or on again.
    on.state.settings.smart_search = "off"
    out = await listed(api)
    assert (out["groups"], out["shots"]["state"]) == ([], "off")
    on.state.settings.smart_search = "on"
    assert await both(api) == ([], [])

    new = await shot(on, lib, "blue", 400)
    assert (await listed(api))["shots"]["unseen"] == 1
    await index(on)
    assert await both(api) == ([], [ids(*alike, other, new)])


async def test_switched_off_the_hashes_alone_decide(
    on: FastAPI,  # noqa: F811
    api: httpx.AsyncClient,
    who: Who,
) -> None:
    lib = who.library()
    alike = [await shot(on, lib, "blue", n, phash=to_signed64(SCENE)) for n in (0, 1)]
    await shot(on, lib, "blue", 300)
    await index(on)
    r = await api.put("/api/ml/server", json={"search": False})
    assert r.status_code == 200, r.text
    out = await listed(api)
    assert (out["groups"], out["shots"]["state"]) == ([ids(*alike)], "off")


async def test_while_vectors_are_read_the_hashes_answer(
    on: FastAPI,  # noqa: F811
    api: httpx.AsyncClient,
    who: Who,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lib = who.library()
    alike = [await shot(on, lib, "blue", n, phash=to_signed64(SCENE)) for n in (0, 1)]
    other = await shot(on, lib, "blue", 300)
    await index(on)
    monkeypatch.setattr("openphotos.ml.index.BATCH", 2)
    monkeypatch.setattr("openphotos.api.duplicates.PATIENCE", -1.0)
    out = await listed(api)
    assert (out["groups"], out["shots"]["state"]) == ([ids(*alike)], "loading")
    assert out["shots"]["groups"] == []
    # Each request goes on where the last one stopped.
    assert await both(api) == ([], [ids(*alike, other)])


async def test_the_round_trips(
    on: FastAPI,  # noqa: F811
    api: httpx.AsyncClient,
    who: Who,
) -> None:
    """The database is 235 ms away. What it takes does not grow with the number of photos, until a
    batch of vectors is full."""
    lib = who.library()
    for n in range(6):
        await shot(on, lib, "white", n * 30)
    await index(on)
    statements: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    engine = on.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        assert len((await both(api))[1]) == 1
        first = len(statements)
        statements.clear()
        assert len((await both(api))[1]) == 1
        again = list(statements)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    print(f"statements: {first} the first time, then {len(again)}")
    assert not any(AssetVector.__tablename__ + ".vector_enc" in s for s in again)
    assert first - len(again) <= 3, statements
    assert len(again) <= 6, again
