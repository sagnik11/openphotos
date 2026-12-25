"""People, from the stored preview through the two jobs to every route, for two users
(docs/design/search-and-people.md, sections 4, 5, 7.3 and 9). The faces are made up:
``peoplekit``."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import peoplekit as kit
import pytest
import tinysearch
from fastapi import FastAPI
from librarykit import Who, bucket, keys_of, run_stage
from sqlalchemy import delete, func, select, update

from openphotos.crypto.vectors import key_version
from openphotos.db.models import (
    AlbumShare,
    Asset,
    Base,
    Face,
    FaceNotPerson,
    FaceVector,
    Job,
    PeopleApart,
    PeopleMerge,
    Person,
    SmartAlbum,
    StoredObject,
)
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.faces import DecidedMeanwhile
from openphotos.jobs.registry import NotWanted, load_handlers
from openphotos.keys import lifecycle
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import people as service
from openphotos.ml import faces_embed, files, looking, manifest
from openphotos.ml import people as grouping
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import SESSIONS

pytestmark = pytest.mark.anyio

TABLES = (Face, FaceVector, Person, FaceNotPerson, PeopleApart, PeopleMerge)


@pytest.fixture
async def on(app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    async def fetch(_file: ModelFile) -> bytes:
        return kit.TINY

    monkeypatch.setattr(files, "fetch", fetch)
    monkeypatch.setattr(faces_embed, "detect", kit.detect)
    monkeypatch.setattr(faces_embed, "embed", kit.embed)
    SESSIONS._entries.clear()  # pyright: ignore[reportPrivateUsage]
    load_handlers()
    app.state.settings.faces = "on"
    who.role = "owner"
    with manifest.using(kit.models()):
        yield app


def be(who: Who, name: str) -> None:
    who.be(name)
    who.role = "owner" if name == "alice" else "member"


async def ask(api: httpx.AsyncClient, method: str, path: str, status: int = 200, **kw: Any) -> Any:
    answer = await api.request(method, f"/api{path}", **kw)
    assert answer.status_code == status, f"{method} {path}: {answer.status_code} {answer.text}"
    return answer.json() if answer.content else None


async def people(api: httpx.AsyncClient, *, hidden: bool = False) -> list[dict[str, Any]]:
    return (await ask(api, "GET", f"/people?hidden={str(hidden).lower()}"))["items"]


async def faces_in(api: httpx.AsyncClient, asset: uuid.UUID) -> list[dict[str, Any]]:
    return (await ask(api, "GET", f"/assets/{asset}/faces"))["items"]


async def person_in(api: httpx.AsyncClient, asset: uuid.UUID, nth: int = 0) -> str | None:
    person = (await faces_in(api, asset))[nth]["person"]
    return None if person is None else person["id"]


async def name(api: httpx.AsyncClient, person: str, to: str) -> dict[str, Any]:
    return await ask(api, "PATCH", f"/people/{person}", json={"name": to})


async def move(api: httpx.AsyncClient, *faces: str, status: int = 200, **to: Any) -> Any:
    return await ask(api, "POST", "/faces/move", status, json={"faceIds": list(faces), **to})


async def listed(api: httpx.AsyncClient, **filter_: Any) -> list[str]:
    return [a["id"] for a in (await ask(api, "POST", "/assets/query", json=filter_))["items"]]


async def count(app: FastAPI, *tables: type[Base]) -> list[int]:
    async with app.state.sessionmaker() as db:
        return [int(await db.scalar(select(func.count()).select_from(t))) for t in tables]


async def crops(app: FastAPI) -> list[str]:
    async with app.state.sessionmaker() as db:
        return sorted(await db.scalars(select(StoredObject.key).filter_by(role="facecrop")))


async def again(app: FastAPI, *assets: uuid.UUID) -> None:
    """Looks at photos once more, as after a new version of the handler."""
    async with app.state.sessionmaker() as db:
        for asset in assets:
            library = await db.scalar(select(Asset.library_id).where(Asset.id == asset))
            await queue.enqueue(db, library_id=library, stage="faces", asset_id=asset, force=True)
        await db.commit()
    await run_stage(app, "faces")
    await run_stage(app, "people-group")


async def album(api: httpx.AsyncClient, *assets: uuid.UUID) -> str:
    body = {"name": "Trip", "assetIds": [str(a) for a in assets]}
    return (await ask(api, "POST", "/albums", 201, json=body))["id"]


async def share(app: FastAPI, who: Who, album_id: str) -> None:
    """Alice's album, with Bob."""
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=uuid.UUID(album_id),
                library_id=who.library("alice"),
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()


# --- Finding and grouping -----------------------------------------------------------------------


async def test_three_photos_make_a_person(
    on: FastAPI, api: httpx.AsyncClient, who: Who, caplog: pytest.LogCaptureFixture
) -> None:
    first, _, third = await kit.photos(on, who.library(), [["ann"], ["ann", "ben"], ["ann", "ben"]])
    (ann,) = await people(api)  # two photos are not enough for Ben
    assert (ann["name"], ann["count"], ann["hidden"]) == (None, 3, False)
    assert set(ann) == {"id", "name", "count", "coverFaceId", "hidden"}
    detail = await ask(api, "GET", f"/people/{ann['id']}")
    assert detail == ann | {
        "firstTakenAt": "2026-07-01T12:00:00.000000",
        "lastTakenAt": "2026-07-03T12:00:00.000000",
    }

    left, right = await faces_in(api, third)
    assert left["box"] == pytest.approx(kit.LEFT)
    assert left["person"] == {"id": ann["id"], "name": None}
    assert right["person"] is None

    # Two photos of Ben more: he is a person now, and Ann, who has a name, is recognised.
    with caplog.at_level(logging.DEBUG, logger="openphotos"):
        await name(api, ann["id"], " Ann-Kathrin ")
        both = await kit.photo(on, who.library(), "ben", "ann", day=9)
        await kit.find(on)
    assert "Kathrin" not in caplog.text
    found = await people(api)
    assert [(p["name"], p["count"]) for p in found] == [("Ann-Kathrin", 4), (None, 3)]
    assert await person_in(api, both, 1) == ann["id"]

    page = await ask(api, "GET", f"/people/{ann['id']}/faces?limit=3")
    rest = await ask(api, "GET", f"/people/{ann['id']}/faces?cursor={page['nextCursor']}")
    assert [f["assetId"] for f in page["items"] + rest["items"]][0::3] == [str(both), str(first)]
    assert rest["nextCursor"] is None
    assert set(page["items"][0]) == {"id", "assetId", "quality", "assignedBy"}
    assert {f["assignedBy"] for f in page["items"]} == {"auto"}
    await ask(api, "GET", f"/people/{ann['id']}/faces?cursor=junk", 400)
    await ask(api, "GET", f"/people/{uuid7()}/faces", 404)
    await ask(api, "GET", f"/people/{uuid7()}", 404)

    # Nothing changes when it is done again.
    before = await count(on, *TABLES), await crops(on)
    await kit.find(on)
    assert (await count(on, *TABLES), await crops(on)) == before


async def test_the_picture_of_a_face_is_encrypted_and_private(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    (photo, *_) = await kit.photos(on, who.library(), [["ann", "ben"]])
    face = (await faces_in(api, photo))[1]["id"]
    answer = await api.get(f"/api/faces/{face}/picture")
    assert answer.status_code == 200
    assert (answer.headers["content-type"], answer.content[8:12]) == ("image/webp", b"WEBP")
    assert "private" in answer.headers["cache-control"]
    etag = {"If-None-Match": answer.headers["etag"]}
    assert (await api.get(f"/api/faces/{face}/picture", headers=etag)).status_code == 304
    keys = await crops(on)
    assert len(keys) == 2 and set(keys) < set(await keys_of(on, photo))
    for key in keys:
        body = b"".join([chunk async for chunk in await on.state.store.get(key)])
        assert b"WEBP" not in body
    async with on.state.sessionmaker() as db:
        sealed = (await db.scalars(select(FaceVector.vector_enc))).all()
    assert len(sealed) == 2 and all(len(v) > 256 for v in sealed)


async def test_a_new_library_key_during_a_job_is_used_at_once(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From looking to storing takes a while. What is stored then has the key of then, and what was
    stored before can still be read."""
    old = await kit.photos(on, who.library(), [["ann"], ["ann"]])
    rgb, versions = looking.rgb, list[int]()

    async def slow(*args: Any, **kwargs: Any) -> Any:
        async with on.state.sessionmaker() as db:
            repo = SqlKeyRepository(db)
            versions.append(
                await lifecycle.rotate_library_key(
                    on.state.keyring, repo, who.library(), actor_id=None
                )
            )
        return await rgb(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(looking, "rgb", slow)
        new = await kit.photo(on, who.library(), "ann", day=2)
        await kit.backfill(on)
        assert await run_stage(on, "faces") == 1
    assert versions == [2]
    async with on.state.sessionmaker() as db:
        rows = await db.execute(
            select(Face.asset_id, FaceVector.vector_enc, StoredObject.library_key_version)
            .join(FaceVector, FaceVector.face_id == Face.id)
            .join(StoredObject, StoredObject.id == Face.crop_object_id)
        )
        used = {asset: (key_version(sealed), crop) for asset, sealed, crop in rows}
    assert used == {old[0]: (1, 1), old[1]: (1, 1), new: (2, 2)}

    # Vectors of both keys are compared, and pictures of both are shown.
    await run_stage(on, "people-group")
    assert [p["count"] for p in await people(api)] == [3]
    for asset in (old[0], new):
        face = (await faces_in(api, asset))[0]["id"]
        answer = await api.get(f"/api/faces/{face}/picture")
        assert (answer.status_code, answer.content[8:12]) == (200, b"WEBP")


async def test_a_photo_that_is_looked_at_again_keeps_its_faces_and_corrections(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"], ["ann"], ["ann", "ben"]])
    photo = ids[-1]
    before = await faces_in(api, photo)
    ben = (await move(api, before[1]["id"], newPerson="Ben"))["personId"]
    old = await crops(on)
    with manifest.using(kit.models("tiny-people.2")):  # a new model: every vector is made again
        with pytest.raises(NotWanted):  # it would make everybody anew
            await run_stage(on, "people-group")
        after = await faces_in(api, photo)
        assert [f["person"] for f in after] == [before[0]["person"], {"id": ben, "name": "Ben"}]
        await again(on, *ids)
        after = await faces_in(api, photo)
        assert [f["id"] for f in after] == [f["id"] for f in before]
        assert [f["person"] for f in after] == [before[0]["person"], {"id": ben, "name": "Ben"}]
        assert len(await crops(on)) == len(old) and await crops(on) != old
        assert await bucket(on.state.store, "d/") == sorted(await all_keys(on))
    assert len(await people(api)) == 2


async def all_keys(app: FastAPI) -> list[str]:
    async with app.state.sessionmaker() as db:
        return list(await db.scalars(select(StoredObject.key)))


async def test_after_a_restore_names_stay_and_vectors_come_back(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    photos = await kit.photos(on, who.library(), [["ann"]] * 3)
    (ann,) = await people(api)
    await name(api, ann["id"], "Ann")
    async with on.state.sessionmaker() as db:
        await db.execute(delete(FaceVector))
        await grouping.queue_grouping(db, who.library())
        await db.commit()
    with pytest.raises(NotWanted):  # it would make a second Ann
        await run_stage(on, "people-group")
    async with on.state.sessionmaker() as db:
        await db.execute(update(Job).values(updated_at=datetime.now(UTC) - timedelta(hours=2)))
        await db.execute(update(Job).where(Job.stage == "people-group").values(status="cancelled"))
        await db.commit()
    await kit.photo(on, who.library(), "ann", day=5)
    await kit.find(on)
    (ann,) = await people(api)
    assert (ann["name"], ann["count"]) == ("Ann", len(photos) + 1)
    assert await count(on, Face, FaceVector) == [4, 4]


async def test_many_photos_are_grouped_once(on: FastAPI, who: Who) -> None:
    for day in range(3):
        await kit.photo(on, who.library(), "ann", day=day)
    await kit.backfill(on)
    assert await run_stage(on, "faces") == 3
    async with on.state.sessionmaker() as db:
        (job,) = (await db.scalars(select(Job).filter_by(stage="people-group"))).all()
        assert timedelta() < job.run_after - job.created_at <= timedelta(minutes=15)
    assert await run_stage(on, "people-group") == 1
    await kit.photo(on, who.library(), "ann", day=4)
    await kit.find(on)
    async with on.state.sessionmaker() as db:  # the row is used again
        assert len((await db.scalars(select(Job).filter_by(stage="people-group"))).all()) == 1


# --- Corrections --------------------------------------------------------------------------------


async def test_names_are_unique_and_can_be_taken_away(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    await kit.photos(on, who.library(), [["ann", "ben"]] * 3)
    ann, ben = await people(api)
    assert (await name(api, ann["id"], "Zoë"))["name"] == "Zoë"
    refused = await ask(api, "PATCH", f"/people/{ben['id']}", 409, json={"name": "zoë"})
    assert refused["detail"]["code"] == "name_taken"
    assert refused["detail"]["personId"] == ann["id"]
    face = await faces_of(api, ben["id"])
    refused = await move(api, face[0], newPerson="ZOË", status=409)
    assert refused["detail"]["personId"] == ann["id"]
    for bad in ({"name": "  "}, {"name": "x" * 201}, {"nme": "x"}, {"coverFaceId": "x"}):
        await ask(api, "PATCH", f"/people/{ben['id']}", 422, json=bad)
    await ask(api, "PATCH", f"/people/{uuid7()}", 404, json={"name": "Nobody"})
    assert (await ask(api, "PATCH", f"/people/{ann['id']}", json={"name": None}))["name"] is None
    assert (await name(api, ben["id"], "Zoë"))["name"] == "Zoë"

    # The cover: one of their own faces.
    chosen = face[-1]
    changed = await ask(api, "PATCH", f"/people/{ben['id']}", json={"coverFaceId": chosen})
    assert changed["coverFaceId"] == chosen
    other = (await faces_of(api, ann["id"]))[0]
    await ask(api, "PATCH", f"/people/{ben['id']}", 404, json={"coverFaceId": other})
    await move(api, chosen, personId=ann["id"])
    assert (await ask(api, "GET", f"/people/{ben['id']}"))["coverFaceId"] not in (None, chosen)


async def faces_of(api: httpx.AsyncClient, person: str) -> list[str]:
    return [f["id"] for f in (await ask(api, "GET", f"/people/{person}/faces"))["items"]]


async def test_hidden_people_are_in_their_own_list_only(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    photo, *_ = await kit.photos(on, who.library(), [["ann", "ben"]] * 3)
    ann, ben = await people(api)
    await ask(api, "PATCH", f"/people/{ann['id']}", json={"hidden": True})
    assert [p["id"] for p in await people(api)] == [ben["id"]]
    assert [p["id"] for p in await people(api, hidden=True)] == [ann["id"]]
    assert {(f["person"] or {}).get("id") for f in await faces_in(api, photo)} == {None, ben["id"]}
    facet = (await ask(api, "POST", "/facets", json={}))["facets"]["people"]
    assert [p["id"] for p in facet] == [ben["id"]]


async def test_moving_faces(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 5 + [["ben"]] * 3)
    ann, ben = await people(api)
    first, second, *_ = [(await faces_in(api, i))[0]["id"] for i in ids]

    # Not this person: remembered, and the grouping does not bring it back.
    await move(api, first, personId=None)
    assert await person_in(api, ids[0]) is None
    await kit.find(on)
    assert await person_in(api, ids[0]) is None
    # The user may change their mind.
    assert await move(api, first, personId=ann["id"]) == {"personId": ann["id"]}
    assert await person_in(api, ids[0]) == ann["id"]
    assert await count(on, FaceNotPerson) == [0]

    # To somebody else, against what the server thinks: it stays that way.
    await move(api, first, second, personId=ben["id"])
    await kit.find(on)
    assert await person_in(api, ids[1]) == ben["id"]
    nobody = (await move(api, second, newPerson=None))["personId"]
    assert (await ask(api, "GET", f"/people/{nobody}"))["count"] == 1
    assert nobody not in [p["id"] for p in await people(api)]  # one photo, and no name

    await move(api, first, str(uuid7()), personId=ann["id"], status=404)
    await move(api, first, personId=str(uuid7()), status=404)
    assert await person_in(api, ids[0]) == ben["id"]
    for bad in ({}, {"personId": None, "newPerson": "x"}, {"newPerson": ""}):
        await move(api, first, status=422, **bad)
    await move(api, personId=None, status=422)


async def test_what_is_no_face_goes_and_does_not_come_back(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    photo, *_ = await kit.photos(on, who.library(), [["ann", "ben"]] * 3)
    ann, ben = await faces_in(api, photo)
    await ask(api, "PATCH", f"/people/{ann['person']['id']}", json={"coverFaceId": ann["id"]})
    before = await crops(on)
    await ask(api, "DELETE", f"/faces/{ann['id']}", 204)
    assert [f["id"] for f in await faces_in(api, photo)] == [ben["id"]]
    await ask(api, "GET", f"/faces/{ann['id']}/picture", 404)
    await ask(api, "DELETE", f"/faces/{ann['id']}", 404)
    await move(api, ann["id"], personId=ben["person"]["id"], status=404)
    after = await crops(on)
    assert len(after) == len(before) - 1
    (gone,) = set(before) - set(after)
    assert gone not in await bucket(on.state.store)
    assert await count(on, Face, FaceVector) == [6, 5]
    await again(on, photo)
    assert [f["id"] for f in await faces_in(api, photo)] == [ben["id"]]
    assert await count(on, Face, FaceVector) == [6, 5]


async def test_a_removed_person_does_not_come_back(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 4)
    (ann,) = await people(api)
    await name(api, ann["id"], "Ann")
    await ask(api, "DELETE", f"/people/{ann['id']}", 204)
    await ask(api, "DELETE", f"/people/{ann['id']}", 404)
    await kit.find(on)
    assert await people(api) == []
    assert await count(on, Asset, Face) == [4, 4]
    # But each face can be given to somebody by hand.
    face = (await faces_in(api, ids[0]))[0]
    assert face["person"] is None
    await move(api, face["id"], newPerson="Ann")
    assert [(p["name"], p["count"]) for p in await people(api)] == [("Ann", 1)]
    # New photos of her are found again.
    await kit.photo(on, who.library(), "ann", day=9)
    await kit.find(on)
    assert [(p["name"], p["count"]) for p in await people(api)] == [("Ann", 2)]


async def test_a_merge_and_its_undo(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    ids = await kit.photos(on, who.library(), [["ann", "ben"]] * 3 + [["cleo"]] * 3)
    found = {await person_in(api, ids[0], 0): "Ann", await person_in(api, ids[0], 1): None}
    ann, ben = found
    cleo = await person_in(api, ids[5])
    assert ann and ben and cleo
    await name(api, ann, "Ann")
    await ask(api, "PATCH", f"/people/{ann}", json={"hidden": True})
    # Things that were said about Ann: a face that is not hers, and that she is not Cleo.
    not_hers = (await faces_in(api, ids[4]))[0]["id"]
    said = {"kind": "face", "faceId": not_hers, "personId": ann, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=said)
    two = {"kind": "same", "a": ann, "b": cleo, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=two)
    saved = {"name": "Us", "filter": {"personIds": [ann, cleo], "peopleMatch": "all"}}
    smart = await ask(api, "POST", "/smart-albums", 201, json=saved)

    async def said_now() -> tuple[set[Any], set[Any]]:
        async with on.state.sessionmaker() as db:
            refused = await db.execute(select(FaceNotPerson.face_id, FaceNotPerson.person_id))
            apart = await db.execute(select(PeopleApart.person_a, PeopleApart.person_b))
            return (
                {(str(f), str(p)) for f, p in refused.tuples()},
                {frozenset(map(str, pair)) for pair in apart.tuples()},
            )

    before = await people(api), await people(api, hidden=True), await said_now()
    body = {"targetId": ben, "sourceIds": [ann]}
    undo = (await ask(api, "POST", "/people/merge", json=body))["undoId"]
    (one, _) = await people(api)
    assert (one["id"], one["name"], one["count"]) == (ben, "Ann", 3)
    assert {await person_in(api, ids[0], n) for n in (0, 1)} == {ben}
    assert await said_now() == ({(not_hers, ben)}, {frozenset((ben, cleo))})
    (album_,) = await ask(api, "GET", "/smart-albums")
    assert album_["filter"]["personIds"] == [ben, cleo]
    await ask(api, "GET", f"/people/{ann}", 404)

    await ask(api, "POST", "/people/merge/undo", json={"undoId": undo})
    assert (await people(api), await people(api, hidden=True), await said_now()) == before
    assert await ask(api, "GET", "/smart-albums") == [smart]
    await ask(api, "POST", "/people/merge/undo", 404, json={"undoId": undo})

    # What was changed since the merge stays, and after a minute it is too late.
    undo = (await ask(api, "POST", "/people/merge", json=body))["undoId"]
    face = (await faces_in(api, ids[1]))[0]["id"]
    await move(api, face, personId=cleo)
    await ask(api, "POST", "/people/merge/undo", json={"undoId": undo})
    assert await person_in(api, ids[1], 0) == cleo
    undo = (await ask(api, "POST", "/people/merge", json=body))["undoId"]
    async with on.state.sessionmaker() as db:
        late = datetime.now(UTC) - timedelta(seconds=90)
        await db.execute(update(PeopleMerge).values(created_at=late))
        await db.commit()
    await ask(api, "POST", "/people/merge/undo", 404, json={"undoId": undo})
    await kit.backfill(on)
    assert await count(on, PeopleMerge) == [0]

    await ask(api, "POST", "/people/merge", 404, json={"targetId": ben, "sourceIds": [ann]})
    await ask(api, "POST", "/people/merge", 422, json={"targetId": ben, "sourceIds": [ben]})


async def test_two_jobs_that_find_faces_at_once_queue_one_grouping(on: FastAPI, who: Who) -> None:
    async with on.state.sessionmaker() as first, on.state.sessionmaker() as second:
        await grouping.queue_grouping(first, who.library())
        waits = asyncio.create_task(grouping.queue_grouping(second, who.library()))
        await asyncio.sleep(0.3)
        assert not waits.done()
        await first.commit()
        await waits
        await second.commit()
        rows = await first.scalars(select(Job.status).where(Job.stage == "people-group"))
        assert list(rows) == ["queued"]


async def test_suggestions(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 3 + [["like ann"]])
    (ann,) = await people(api)
    assert (await ask(api, "GET", "/people/suggestions")) == {"items": []}  # she has no name
    ann = await name(api, ann["id"], "Ann")
    (asked,) = (await ask(api, "GET", "/people/suggestions"))["items"]
    face = (await faces_in(api, ids[3]))[0]["id"]
    assert asked == {"kind": "face", "face": {"id": face, "assetId": str(ids[3])}, "person": ann}
    answer = {"kind": "face", "faceId": face, "personId": ann["id"]}
    await ask(api, "POST", "/people/suggestions", json=answer | {"answer": "no"})
    assert (await ask(api, "GET", "/people/suggestions"))["items"] == []
    await ask(api, "POST", "/people/suggestions", json=answer | {"answer": "yes"})
    assert (await ask(api, "GET", f"/people/{ann['id']}"))["count"] == 4
    await move(api, face, personId=None)

    # Somebody who looks like her, with three photos: may they be one?
    for day in range(5, 8):
        await kit.photo(on, who.library(), "like ann", day=day)
    await kit.find(on)
    named, other = await people(api)
    with_same = manifest.pinned()["people"].settings
    looser = dict(with_same, people=dict(with_same["people"], same=0.45))
    models = kit.models()
    models["people"] = type(models["people"])(
        models["people"].model, 128, models["people"].files, looser
    )
    with manifest.using(models):
        (same,) = [
            s
            for s in (await ask(api, "GET", "/people/suggestions"))["items"]
            if s["kind"] == "same"
        ]
        assert same == {"kind": "same", "a": named, "b": other}
        pair = {"kind": "same", "a": named["id"], "b": other["id"]}
        await ask(api, "POST", "/people/suggestions", json=pair | {"answer": "no"})
        left = (await ask(api, "GET", "/people/suggestions"))["items"]
        assert [s for s in left if s["kind"] == "same"] == []
    done = await ask(api, "POST", "/people/suggestions", json=pair | {"answer": "yes"})
    assert [p["count"] for p in await people(api)] == [named["count"] + other["count"]]
    await ask(api, "POST", "/people/merge/undo", json={"undoId": done["undoId"]})
    assert await people(api) == [named, other]
    for bad in ({"kind": "same", "a": named["id"]}, {"kind": "face", "a": 1}, pair):
        await ask(api, "POST", "/people/suggestions", 422, json=bad)


# --- What the user has said is never lost ---------------------------------------------------------


def blind(patch: pytest.MonkeyPatch) -> None:
    """The model finds nobody any more."""
    patch.setattr(faces_embed, "detect", lambda *_: [])


async def test_what_was_said_about_a_face_outlives_a_model_that_does_not_find_it(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    shows = [["ann"]] * 4 + [["ben"]] * 4
    ids = await kit.photos(on, who.library(), shows)
    ann, ben = await person_in(api, ids[0]), await person_in(api, ids[4])
    assert ann and ben
    await ask(api, "DELETE", f"/people/{ann}", 204)  # Ann is removed, and one face is not Ben's
    refused = (await faces_in(api, ids[4]))[0]["id"]
    await move(api, refused, personId=None)
    decided = [(await faces_in(api, i))[0]["id"] for i in ids[:5]]

    for model in ("tiny-people.2", "tiny-people.3"):  # one that finds nobody, and one that does
        with manifest.using(kit.models(model)), monkeypatch.context() as patch:
            if model == "tiny-people.2":
                blind(patch)
                with pytest.raises(NotWanted):  # Ben's other photos have not been looked at yet
                    await again(on, *ids[:5])
            else:
                await again(on, *ids)
            assert [(await faces_in(api, i))[0]["id"] for i in ids[:5]] == decided
            assert [p["id"] for p in await people(api)] == [ben]
            assert [await person_in(api, i) for i in ids[:5]] == [None] * 5
            async with on.state.sessionmaker() as db:
                made = await db.scalars(
                    select(FaceVector.model).where(FaceVector.face_id.in_(map(uuid.UUID, decided)))
                )
                assert set(made) == {model}  # they can still be compared, and given by hand
            assert await count(on, FaceNotPerson) == [1]


async def test_a_face_nobody_said_anything_about_goes_when_it_is_not_found(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo, *_ = await kit.photos(on, who.library(), [["ann"]] * 3)
    with monkeypatch.context() as patch:
        blind(patch)
        await again(on, photo)
    assert await faces_in(api, photo) == []


@pytest.mark.parametrize("said", ["not hers", "removed", "given"])
async def test_what_is_said_while_a_photo_is_looked_at(
    on: FastAPI,
    api: httpx.AsyncClient,
    who: Who,
    monkeypatch: pytest.MonkeyPatch,
    said: str,
) -> None:
    photo, *_ = await kit.photos(on, who.library(), [["ann"]] * 4)
    face = (await faces_in(api, photo))[0]
    ann = face["person"]["id"]
    rgb = looking.rgb

    async def meanwhile(*args: Any, **kwargs: Any) -> Any:
        if said == "not hers":
            await move(api, face["id"], personId=None)
        elif said == "removed":
            await ask(api, "DELETE", f"/people/{ann}", 204)
        else:
            await move(api, face["id"], newPerson="Zoe")
        return await rgb(*args, **kwargs)

    with monkeypatch.context() as patch:
        blind(patch)
        patch.setattr(looking, "rgb", meanwhile)
        with pytest.raises(DecidedMeanwhile):
            await again(on, photo)
        patch.setattr(looking, "rgb", rgb)
        async with on.state.sessionmaker() as db:  # what the worker does with a job that failed
            await db.execute(
                update(Job)
                .where(Job.stage == "faces", Job.status == "running")
                .values(status="queued", locked_by=None, lease_expires_at=None)
            )
            await db.commit()
        assert await run_stage(on, "faces") == 1
    (kept,) = await faces_in(api, photo)
    assert kept["id"] == face["id"]
    assert (kept["person"] or {}).get("name") == ("Zoe" if said == "given" else None)
    assert await count(on, FaceVector) == [4]


async def test_a_group_that_lost_a_face_meanwhile_is_none(
    on: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [await kit.photo(on, who.library(), "ann", day=day) for day in range(3)]
    await kit.backfill(on)
    await run_stage(on, "faces")
    first = (await faces_in(api, ids[0]))[0]["id"]
    in_thread, decisions = grouping.in_thread, list[tuple[int, int]]()

    async def meanwhile(work: Any) -> Any:
        decided = await in_thread(work)
        decisions.append((len(decided.given), len(decided.groups)))
        if len(decisions) == 1:
            await move(api, first, newPerson="Ann")
        return decided

    with monkeypatch.context() as patch:
        patch.setattr(grouping, "in_thread", meanwhile)
        await run_stage(on, "people-group")
    # The other two were left where they were, so the grouping that followed the move saw them.
    assert decisions == [(0, 1), (2, 0)]
    assert [(p["name"], p["count"]) for p in await people(api)] == [("Ann", 3)]
    assert await count(on, Person) == [1]


async def test_what_is_said_after_a_merge_is_not_undone_with_it(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    shows = [["ann"]] * 3 + [["ben"]] * 3 + [["cleo"]] * 3
    ids = await kit.photos(on, who.library(), shows)
    ann, ben, cleo = [await person_in(api, ids[i]) for i in (0, 3, 6)]
    hers, _, never = [(await faces_in(api, ids[i]))[0]["id"] for i in (0, 3, 6)]
    assert ann and ben and cleo
    for face, person in ((never, ann), (hers, ben)):
        said = {"kind": "face", "faceId": face, "personId": person, "answer": "no"}
        await ask(api, "POST", "/people/suggestions", json=said)
    two = {"kind": "same", "a": ann, "b": cleo, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=two)

    body = {"targetId": ben, "sourceIds": [ann]}
    undo = (await ask(api, "POST", "/people/merge", json=body))["undoId"]
    # The merge has said all of this about Ben already. Now the user does.
    await move(api, hers, personId=ben)
    said = {"kind": "face", "faceId": never, "personId": ben, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=said)
    await ask(api, "POST", "/people/suggestions", json={**two, "a": ben})
    await ask(api, "POST", "/people/merge/undo", json={"undoId": undo})

    assert [await person_in(api, i) for i in ids[:2]] == [ben, ann]
    async with on.state.sessionmaker() as db:
        refused = {
            (str(r.face_id), str(r.person_id)) for r in await db.scalars(select(FaceNotPerson))
        }
        apart = {
            frozenset((str(r.person_a), str(r.person_b)))
            for r in await db.scalars(select(PeopleApart))
        }
    assert refused == {(never, ann), (never, ben)}
    assert apart == {frozenset((ann, cleo)), frozenset((ben, cleo))}


async def test_an_empty_group_stays_while_its_merge_can_be_undone(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 3 + [["ben"]] * 3 + [["cleo"]] * 3)
    ann, ben, cleo = [await person_in(api, ids[i]) for i in (0, 3, 6)]
    async with on.state.sessionmaker() as db:
        await db.execute(update(Person).values(created_at=datetime.now(UTC) - timedelta(days=1)))
        await db.commit()
    body = {"targetId": ben, "sourceIds": [ann]}
    undo = (await ask(api, "POST", "/people/merge", json=body))["undoId"]
    await move(api, *[(await faces_in(api, i))[0]["id"] for i in ids[:6]], personId=cleo)
    await kit.backfill(on)
    await ask(api, "POST", "/people/merge/undo", json={"undoId": undo})
    assert (await ask(api, "GET", f"/people/{ann}"))["count"] == 0
    await kit.backfill(on)
    await ask(api, "GET", f"/people/{ben}", 404)


@pytest.mark.parametrize("what", ["give", "not theirs", "not the one", "remove"])
async def test_a_face_moves_while_its_person_is_merged(
    on: FastAPI, api: httpx.AsyncClient, who: Who, what: str
) -> None:
    """The second one waits for the first, and neither fails."""
    ids = await kit.photos(on, who.library(), [["ann"]] * 3 + [["ben"]] * 3)
    ann, ben = [uuid.UUID(await person_in(api, ids[i]) or "") for i in (0, 3)]
    face, library = uuid.UUID((await faces_in(api, ids[0]))[0]["id"]), who.library()

    async def other() -> None:
        async with on.state.sessionmaker() as db:
            if what == "give":
                await service.give(db, library, [face], ben)
            elif what == "remove":
                await service.remove(db, library, ben)
            else:
                named = ben if what == "not the one" else None
                await service.not_theirs(db, library, [face], named)
            await db.commit()

    async with on.state.sessionmaker() as db:
        await service._locked(db, library, [ann, ben])  # pyright: ignore[reportPrivateUsage]
        waiting = asyncio.create_task(other())
        await asyncio.wait({waiting}, timeout=1)
        assert not waiting.done()
        await service.merge(db, library, ben, [ann])
        await db.commit()
    async with asyncio.timeout(10):
        await waiting
    async with on.state.sessionmaker() as db:
        row = (
            await db.execute(select(Face.person_id, Face.assigned_by).where(Face.id == face))
        ).one()
    expected = {"give": (ben, "user"), "remove": (None, "user")}
    assert tuple(row) == expected.get(what, (None, None))


async def test_a_smart_album_that_changes_during_a_merge_keeps_the_change(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 3 + [["ben"]] * 3)
    ann, ben = [await person_in(api, ids[i]) for i in (0, 3)]
    assert ann and ben
    saved = {"name": "Ann", "filter": {"personIds": [ann], "years": [2025]}}
    await ask(api, "POST", "/smart-albums", 201, json=saved)

    async def merging() -> None:
        async with on.state.sessionmaker() as db:
            await service.merge(db, who.library(), uuid.UUID(ben), [uuid.UUID(ann)])
            await db.commit()

    async with on.state.sessionmaker() as db:
        await db.execute(update(SmartAlbum).values(filter={"personIds": [ann], "years": [2026]}))
        waiting = asyncio.create_task(merging())
        await asyncio.wait({waiting}, timeout=1)
        assert not waiting.done()
        await db.commit()
    async with asyncio.timeout(10):
        await waiting
    (album_,) = await ask(api, "GET", "/smart-albums")
    assert album_["filter"] == {"personIds": [ben], "years": [2026]}


async def test_the_faces_of_somebody_who_is_not_there(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 3)
    ann = await person_in(api, ids[0])
    page = await ask(api, "GET", f"/people/{ann}/faces?limit=2")
    cursor = {"cursor": page["nextCursor"]}
    assert cursor["cursor"]
    await ask(api, "GET", f"/people/{uuid7()}/faces", 404, params=cursor)
    be(who, "bob")
    await ask(api, "GET", f"/people/{ann}/faces", 404, params=cursor)
    be(who, "alice")
    await move(api, (await faces_in(api, ids[0]))[0]["id"], personId=None)  # the last one
    end = await ask(api, "GET", f"/people/{ann}/faces", params=cursor)
    assert end == {"items": [], "nextCursor": None}


# --- The filter ---------------------------------------------------------------------------------


async def test_photos_of_people_in_every_list(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    shows = [["ann"], ["ann", "ben"], ["ann", "ben"], ["ben"], [], ["cleo"]]
    ids = [str(i) for i in await kit.photos(on, who.library(), shows)]
    ann, ben = [p["id"] for p in await people(api)]
    if await person_in(api, uuid.UUID(ids[0])) != ann:
        ann, ben = ben, ann
    any_, all_ = {"personIds": [ann, ben]}, {"personIds": [ann, ben], "peopleMatch": "all"}
    assert await listed(api, personIds=[ann]) == [ids[2], ids[1], ids[0]]
    assert await listed(api, **any_) == [ids[3], ids[2], ids[1], ids[0]]
    assert await listed(api, **all_) == [ids[2], ids[1]]
    assert await listed(api, personIds=[ann, str(uuid7())], peopleMatch="all") == []
    assert await listed(api, personIds=[str(uuid7())]) == []
    assert await listed(api, personIds=[ann], takenTo="2026-07-02T00:00:00") == [ids[0]]
    page = await ask(api, "GET", f"/assets?personIds={ann}&personIds={ben}&peopleMatch=all")
    assert [a["id"] for a in page["items"]] == [ids[2], ids[1]]
    await ask(api, "POST", "/assets/query", 422, json={"personIds": ["ann"]})
    await ask(api, "POST", "/assets/query", 422, json={"peopleMatch": "some"})

    facets = await ask(api, "POST", "/facets", json={"personIds": [ann]})
    assert facets["total"] == 3
    named = {p["id"]: p["count"] for p in facets["facets"]["people"]}
    assert named == {ann: 3, ben: 3}  # its own selection left out
    assert set(facets["facets"]["people"][0]) == {"id", "name", "count", "coverFaceId"}
    facets = await ask(api, "POST", "/facets", json={"years": [1999], "personIds": [ann]})
    assert [(p["id"], p["count"]) for p in facets["facets"]["people"]] == [(ann, 0)]
    # Somebody without a name in two photos is not listed, unless they are the filter.
    await move(api, (await faces_in(api, uuid.UUID(ids[0])))[0]["id"], personId=None)
    for chosen, listed_ in (([], {ben: 3}), ([ann], {ann: 2, ben: 3})):
        facets = await ask(api, "POST", "/facets", json={"personIds": chosen})
        shown = {p["id"]: p["count"] for p in facets["facets"]["people"]}
        assert shown == listed_
    await move(api, (await faces_in(api, uuid.UUID(ids[0])))[0]["id"], personId=ann)

    smart = {"name": "Both", "filter": all_}
    kept = await ask(api, "POST", "/smart-albums", 201, json=smart)
    assert kept["filter"] == all_
    assert await listed(api, **kept["filter"]) == [ids[2], ids[1]]
    kept = await ask(api, "POST", "/smart-albums", 201, json={"name": "Ann", "filter": any_})
    assert kept["filter"] == any_


async def test_the_timeline_knows_when_somebody_is_found_in_another_photo(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 3 + [["ben"]])
    (ann,) = await people(api)

    async def index(etag: str = "") -> httpx.Response:
        headers = {"If-None-Match": etag} if etag else {}
        return await api.post(
            "/api/timeline/index", json={"personIds": [ann["id"]]}, headers=headers
        )

    before = await index()
    assert before.status_code == 200
    assert (await index(before.headers["etag"])).status_code == 304
    await move(api, (await faces_in(api, ids[3]))[0]["id"], personId=ann["id"])
    after = await index(before.headers["etag"])
    assert after.status_code == 200 and len(after.content) > len(before.content)


# --- Two users ----------------------------------------------------------------------------------


async def test_a_partner_learns_nothing(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    hers = await kit.photos(on, alice, [["ann"], ["ann"], ["ann", "ben"]])
    his = await kit.photos(on, bob, [["ann"]] * 2)
    (ann,) = await people(api)
    await name(api, ann["id"], "Ann")
    face = (await faces_in(api, hers[0]))[0]["id"]
    trip = await album(api, *hers)
    await share(on, who, trip)

    be(who, "bob")
    # The same face in his photos: his own library has two of her, which is not enough.
    assert await people(api) == await people(api, hidden=True) == []
    assert await faces_in(api, hers[0]) == []  # he may see the photo, and nothing about it
    assert [f["person"] for f in await faces_in(api, his[0])] == [None]
    for method, path, body in (
        ("GET", f"/people/{ann['id']}", None),
        ("GET", f"/people/{ann['id']}/faces", None),
        ("PATCH", f"/people/{ann['id']}", {"name": "Mine"}),
        ("DELETE", f"/people/{ann['id']}", None),
        ("GET", f"/faces/{face}/picture", None),
        ("DELETE", f"/faces/{face}", None),
        ("POST", "/faces/move", {"faceIds": [face], "newPerson": "Mine"}),
        ("POST", "/faces/move", {"faceIds": [face], "personId": None}),
        ("GET", f"/assets/{uuid7()}/faces", None),
        (
            "POST",
            "/people/suggestions",
            {"kind": "face", "faceId": face, "personId": ann["id"], "answer": "yes"},
        ),
    ):
        await ask(api, method, path, 404, json=body)
    mine = (await move(api, (await faces_in(api, his[0]))[0]["id"], newPerson="Ann"))["personId"]
    body = {"targetId": mine, "sourceIds": [ann["id"]]}
    await ask(api, "POST", "/people/merge", 404, json=body)
    body = {"faceIds": [(await faces_in(api, his[1]))[0]["id"]], "personId": ann["id"]}
    await ask(api, "POST", "/faces/move", 404, json=body)

    # Not by any filter either.
    assert await listed(api, personIds=[ann["id"]]) == []
    in_album = {"albumIds": [trip], "personIds": [mine]}
    for path in ("/assets/query", "/timeline/index", "/facets"):
        refused = await ask(api, "POST", path, 422, json=in_album)
        assert refused["detail"]["code"] == "people_not_here"
    refused = await ask(api, "POST", "/smart-albums", 422, json={"name": "Ann", "filter": in_album})
    assert refused["detail"]["code"] == "people_not_here"
    seen = await ask(api, "POST", "/facets", json={"albumIds": [trip]})
    assert (seen["total"], seen["facets"]["people"]) == (3, [])
    for path in ("/facets", "/assets/query", "/changes?since=0"):
        method = "GET" if "?" in path else "POST"
        body = None if method == "GET" else {"albumIds": [trip]}
        assert ann["id"] not in json.dumps(await ask(api, method, path, json=body))

    be(who, "alice")
    assert [(p["name"], p["count"]) for p in await people(api)] == [("Ann", 3)]
    own = {"albumIds": [trip], "personIds": [ann["id"]]}  # her own album: as everywhere
    assert len(await listed(api, **own)) == 3
    async with on.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(Face.library_id, Person.library_id).join(Person, Person.id == Face.person_id)
            )
        ).tuples()
        assert all(face_library == library for face_library, library in rows)


@pytest.fixture
async def searching(on: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    """Smart search beside people, each with its own model."""

    async def fetch(file: ModelFile) -> bytes:
        return tinysearch.BY_HASH.get(file.sha256, kit.TINY)

    monkeypatch.setattr(files, "fetch", fetch)
    on.state.settings.smart_search = "on"
    with manifest.using({**kit.models(), "search": tinysearch.MODEL}):
        yield on


async def found(api: httpx.AsyncClient, filter_: dict[str, Any], **what: Any) -> set[str]:
    answer = await ask(api, "POST", "/search", json={**what, "filter": filter_})
    return {hit["asset"]["id"] for hit in answer["items"]}


@pytest.mark.parametrize("level", ["operator", "owner", "me"])
async def test_a_search_keeps_to_the_people_in_the_filter(
    searching: FastAPI, api: httpx.AsyncClient, who: Who, level: str
) -> None:
    app, alice = searching, who.library()
    named = str(await kit.photo(app, alice, "ben", file_name="red.jpg"))
    shows = [["ann"], ["ann"], ["ann", "ben"], ["ben"]]  # Ann is a red square, Ben a green one
    first, second, both, _ = [str(i) for i in await kit.photos(app, alice, shows)]
    await run_stage(app, "embed")
    ann = await person_in(api, uuid.UUID(first))
    ben = await person_in(api, uuid.UUID(named))
    assert ann and ben and ann != ben

    red = {"text": "red"}
    assert await found(api, {}, **red) == {named, first, second, both}
    assert await found(api, {"personIds": [ann]}, **red) == {first, second, both}
    assert await found(api, {"personIds": [ben]}, **red) == {named, both}
    together = {"personIds": [ann, ben], "peopleMatch": "all"}
    assert await found(api, together, **red) == {both}
    assert await found(api, {"personIds": [ben]}, similarTo=first) == {both}

    trip = await album(api, uuid.UUID(both))
    await share(app, who, trip)
    be(who, "bob")
    theirs = {"albumIds": [trip]}
    assert await found(api, theirs, **red) == {both}
    refused = {"text": "red", "filter": {**theirs, "personIds": [ann]}}
    answer = await ask(api, "POST", "/search", 422, json=refused)
    assert answer["detail"]["code"] == "people_not_here"
    assert await found(api, {"personIds": [ann]}, **red) == set()
    be(who, "alice")

    if level == "operator":
        app.state.settings.faces = "off"
    else:
        await ask(api, "PUT", path_of(level), json={"people": False})
    assert await found(api, {"personIds": [ann]}, **red) == set()
    assert await found(api, {"personIds": [ben]}, similarTo=first) == set()
    assert await found(api, {}, **red) == {named, first, second, both}  # search itself goes on


# --- Off, and gone ------------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["operator", "owner", "me"])
async def test_off_means_off(on: FastAPI, api: httpx.AsyncClient, who: Who, level: str) -> None:
    photo, *_ = await kit.photos(on, who.library(), [["ann"]] * 3)
    (ann,) = await people(api)
    face = (await faces_in(api, photo))[0]["id"]
    kept = await count(on, *TABLES)
    smart = {"name": "Ann", "filter": {"personIds": [ann["id"]]}}
    await ask(api, "POST", "/smart-albums", 201, json=smart)
    if level == "operator":
        on.state.settings.faces = "off"
    else:
        path = "/ml/server" if level == "owner" else "/ml/me"
        await ask(api, "PUT", path, json={"people": False})
    for method, path, body in (
        ("GET", "/people", None),
        ("GET", f"/people/{ann['id']}", None),
        ("GET", f"/people/{ann['id']}/faces", None),
        ("GET", "/people/suggestions", None),
        ("PATCH", f"/people/{ann['id']}", {"name": "Ann"}),
        ("DELETE", f"/people/{ann['id']}", None),
        ("POST", "/people/merge", {"targetId": ann["id"], "sourceIds": [str(uuid7())]}),
        ("POST", "/people/merge/undo", {"undoId": ann["id"]}),
        ("POST", "/faces/move", {"faceIds": [face], "newPerson": "Ann"}),
        ("DELETE", f"/faces/{face}", None),
        ("GET", f"/faces/{face}/picture", None),
        ("GET", f"/assets/{photo}/faces", None),
    ):
        await ask(api, method, path, 404, json=body)
    assert await listed(api, **smart["filter"]) == []
    assert len(await listed(api)) == 3
    for body in ({}, smart["filter"]):
        assert (await ask(api, "POST", "/facets", json=body))["facets"]["people"] == []

    # The work stops, the data stays.
    await kit.photo(on, who.library(), "ann", day=8)
    await kit.find(on)
    assert await count(on, *TABLES) == kept
    on.state.settings.faces = "on"
    if level != "operator":
        await ask(api, "PUT", path_of(level), json={"people": True})
    await kit.find(on)
    assert [p["count"] for p in await people(api)] == [4]


def path_of(level: str) -> str:
    return "/ml/server" if level == "owner" else "/ml/me"


async def test_a_grouping_that_was_not_wanted_is_made_up_for(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    for day in range(3):
        await kit.photo(on, who.library(), "ann", day=day)
    await kit.backfill(on)
    await run_stage(on, "faces")
    await ask(api, "PUT", "/ml/server", json={"paused": True})
    assert await run_stage(on, "people-group") == 0
    assert await people(api) == []  # paused is not off
    await ask(api, "PUT", "/ml/server", json={"paused": False})
    await kit.find(on)
    assert [p["count"] for p in await people(api)] == [3]


async def test_after_delete_nothing_is_left(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    await kit.photos(on, who.library("alice"), [["ann", "ben"]] * 3 + [["cleo"]] * 3)
    await kit.photos(on, who.library("bob"), [["ann"]] * 3)
    ann, ben, cleo = [p["id"] for p in await people(api)]
    said = {"kind": "same", "a": ann, "b": cleo, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=said)
    face = (await faces_of(api, cleo))[0]
    said = {"kind": "face", "faceId": face, "personId": ann, "answer": "no"}
    await ask(api, "POST", "/people/suggestions", json=said)
    await ask(api, "POST", "/people/merge", json={"targetId": ann, "sourceIds": [ben]})
    assert 0 not in await count(on, *TABLES)
    gone = await ask(api, "POST", "/ml/people/delete", json={"scope": "me"})
    assert gone == {"faces": 9, "people": 2, "pictures": 9, "vectors": 9}
    # Bob's are still there.
    assert await count(on, *TABLES) == [3, 3, 1, 0, 0, 0]
    assert len(await crops(on)) == 3
    await ask(api, "POST", "/ml/people/delete", json={"scope": "server"})
    assert await count(on, *TABLES) == [0] * len(TABLES)
    assert await crops(on) == []
    assert await bucket(on.state.store, "d/") == sorted(await all_keys(on))
    async with on.state.sessionmaker() as db:
        left = await db.scalars(select(Job.stage).where(Job.stage.in_(["faces", "people-group"])))
        assert left.all() == []


async def test_trash_and_purge(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    ids = await kit.photos(on, who.library(), [["ann"]] * 4)
    (ann,) = await people(api)
    face = (await faces_in(api, ids[3]))[0]["id"]
    pictures = set(await crops(on))
    await ask(api, "POST", "/assets/trash", json={"assetIds": [str(ids[3])]})
    detail = await ask(api, "GET", f"/people/{ann['id']}")
    assert (detail["count"], detail["lastTakenAt"][:10]) == (3, "2026-07-03")
    assert len(await faces_of(api, ann["id"])) == 3
    assert await faces_in(api, ids[3]) == []
    await ask(api, "GET", f"/faces/{face}/picture", 404)

    async with on.state.sessionmaker() as db:
        now = datetime.now(UTC)
        await db.execute(update(Asset).where(Asset.id == ids[3]).values(purge_requested_at=now))
        await queue.enqueue(db, library_id=who.library(), stage="trash-purge")
        await db.commit()
    await run_stage(on, "trash-purge")
    assert await count(on, Face, FaceVector) == [3, 3]
    after = set(await crops(on))
    assert after < pictures and len(after) == 3
    assert not (pictures - after) & set(await bucket(on.state.store))


async def test_a_photo_that_goes_to_the_trash_meanwhile_gets_no_faces(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    photo = await kit.photo(on, who.library(), "ann")
    await kit.backfill(on)
    await ask(api, "POST", "/assets/trash", json={"assetIds": [str(photo)]})
    with pytest.raises(NotWanted):  # not "done": it may come back
        await run_stage(on, "faces")
    assert (await count(on, Face), await crops(on)) == ([0], [])
