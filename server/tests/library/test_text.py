"""Text in photos with models in miniature (``ml/tinytext.py``): from the stored preview through the
``text`` job to the search and the info panel, for two users who share an album."""

import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import pyvips
import tinysearch
import tinytext
from fastapi import FastAPI
from librarykit import Who, add_asset, run_stage
from peoplekit import store_picture
from sqlalchemy import delete, func, select, update

from openphotos.db.models import AlbumShare, Asset, AssetText, Job, MlProgress
from openphotos.ids import uuid7
from openphotos.jobs.registry import NotWanted, load_handlers
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import features, files, manifest, photo_text, vectors
from openphotos.ml.features import TEXT
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import SESSIONS

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 7, 1, 12, 0)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[ModelFile]:
    """What the source of the models was asked for."""
    found: list[ModelFile] = []

    async def fetch(file: ModelFile) -> bytes:
        found.append(file)
        return (tinytext.BY_HASH | tinysearch.BY_HASH)[file.sha256]

    monkeypatch.setattr(files, "fetch", fetch)
    return found


@pytest.fixture
async def there(app: FastAPI, who: Who, asked: list[ModelFile]) -> AsyncIterator[FastAPI]:
    """The operator allows it. Nobody has turned it on."""
    SESSIONS._entries.clear()  # pyright: ignore[reportPrivateUsage]
    load_handlers()
    app.state.settings.text = "on"
    who.role = "owner"
    with manifest.using({"search": tinysearch.MODEL, "text": tinytext.MODEL}):
        yield app


@pytest.fixture
async def on(there: FastAPI, api: httpx.AsyncClient) -> FastAPI:
    await put(api, text=True)
    return there


def be(who: Who, name: str) -> None:
    who.be(name)
    who.role = "owner" if name == "alice" else "member"


async def put(api: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    answer = await api.put("/api/ml/server", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def state(api: httpx.AsyncClient) -> dict[str, Any]:
    answer = await api.get("/api/ml")
    assert answer.status_code == 200, answer.text
    return answer.json()["text"]


async def photo(app: FastAPI, library: uuid.UUID, *lines: str, **columns: Any) -> uuid.UUID:
    """A photo with these lines in its preview."""
    asset = await add_asset(app, library, **{"preview_status": "ready", "taken": T0, **columns})
    await store_picture(app, library, asset, tinytext.page(*lines))
    return asset


async def index(app: FastAPI) -> int:
    """Returns how many photos were looked at."""
    async with app.state.sessionmaker() as db:
        await features.arm_backfill(db)
        await db.commit()
    await run_stage(app, "ml-backfill")
    return await run_stage(app, "text")


async def ask(api: httpx.AsyncClient, text: str, **body: Any) -> dict[str, Any]:
    answer = await api.post("/api/search", json={"text": text, **body})
    assert answer.status_code == 200, answer.text
    return answer.json()


def hits(answer: dict[str, Any]) -> list[tuple[uuid.UUID, str]]:
    return [(uuid.UUID(i["asset"]["id"]), i["match"]) for i in answer["items"]]


async def text_of(api: httpx.AsyncClient, asset: uuid.UUID) -> Any:
    answer = await api.get(f"/api/assets/{asset}/text")
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "private, no-store"
    return answer.json()["text"]


async def stored(app: FastAPI) -> Sequence[AssetText]:
    async with app.state.sessionmaker() as db:
        return (await db.scalars(select(AssetText).order_by(AssetText.seq))).all()


async def shared(
    app: FastAPI, api: httpx.AsyncClient, who: Who, *assets: uuid.UUID
) -> dict[str, list[str]]:
    """Alice's album with these, for Bob too: the filter for it."""
    made = await api.post(
        "/api/albums", json={"name": "Trip", "assetIds": [str(asset) for asset in assets]}
    )
    assert made.status_code == 201, made.text
    async with app.state.sessionmaker() as db:
        db.add(
            AlbumShare(
                id=uuid7(),
                album_id=uuid.UUID(made.json()["id"]),
                library_id=who.library("alice"),
                email="bob@example.test",
                user_id=who.users["bob"][0],
                role="contributor",
                accepted_at=datetime.now(UTC),
            )
        )
        await db.commit()
    return {"albumIds": [made.json()["id"]]}


# --- Switches -----------------------------------------------------------------------------------


async def test_nothing_is_read_until_the_owner_turns_it_on(
    there: FastAPI, api: httpx.AsyncClient, who: Who, asked: list[ModelFile]
) -> None:
    asset = await photo(there, who.library(), "invoice")
    async with there.state.sessionmaker() as db:
        await features.queue_new(db, there.state.settings, asset)
        await db.commit()
    assert await index(there) == 0
    assert (await stored(there), asked) == ([], [])
    found = await state(api)
    assert (found["available"], found["on"], found["state"]) == (True, False, "off")
    assert await text_of(api, asset) is None
    assert (await api.post("/api/search", json={"text": "invoice"})).status_code == 404

    assert (await put(api, text=True))["text"]["state"] == "waiting"
    assert await index(there) == 1
    assert (await state(api))["state"] == "idle"
    assert await text_of(api, asset) == "invoice"
    # A new photo needs nobody to look for it now.
    new = await photo(there, who.library(), "nice")
    async with there.state.sessionmaker() as db:
        await features.queue_new(db, there.state.settings, new)
        await db.commit()
    assert await run_stage(there, "text") == 1


async def test_only_the_owner_has_the_switch(
    there: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    be(who, "bob")
    assert (await api.put("/api/ml/server", json={"text": True})).status_code == 403
    assert (await api.post("/api/ml/text/delete")).status_code == 403
    assert (await state(api))["on"] is None


async def test_switched_off_by_the_operator_there_is_nothing(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    asset = await photo(on, who.library(), "invoice")
    assert await index(on) == 1
    on.state.settings.text = "off"
    assert not (await state(api))["available"]
    assert (await api.get(f"/api/assets/{asset}/text")).status_code == 404
    assert (await api.put("/api/ml/server", json={"text": True})).status_code == 404
    assert (await api.post("/api/ml/text/delete")).status_code == 404
    assert (await api.post("/api/search", json={"text": "invoice"})).status_code == 404


async def test_a_job_that_was_queued_before_the_switch_does_nothing(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    asset = await photo(on, who.library(), "invoice")
    async with on.state.sessionmaker() as db:
        await features.queue_new(db, on.state.settings, asset)
        await SqlKeyRepository(db).set_setting(TEXT.setting, False)
        await db.commit()
    with pytest.raises(NotWanted):
        await run_stage(on, "text")
    assert await stored(on) == []


async def test_turned_off_the_text_stays_but_shows_nowhere(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.smart_search = "on"
    asset = await photo(on, who.library(), "invoice")
    await index(on)
    assert hits(await ask(api, "invoice")) == [(asset, "text")]
    await put(api, text=False)
    assert hits(await ask(api, "invoice")) == []
    assert await text_of(api, asset) is None
    assert len(await stored(on)) == 1
    await put(api, text=True)
    assert hits(await ask(api, "invoice")) == [(asset, "text")]


# --- Reading ------------------------------------------------------------------------------------


async def test_every_photo_is_looked_at_once_and_what_is_read_is_sealed(
    on: FastAPI,
    api: httpx.AsyncClient,
    who: Who,
    asked: list[ModelFile],
    caplog: pytest.LogCaptureFixture,
) -> None:
    plain = await photo(on, who.library())
    video = await photo(on, who.library(), "invoice", kind="video")
    with caplog.at_level(logging.DEBUG):
        assert await index(on) == 1
        # Only where there is text the second model is needed.
        assert asked == [tinytext.PINNED["find"]]
        invoice = await photo(on, who.library(), "nice invoice", "once")
        assert await index(on) == 1
        assert await index(on) == 0
        assert hits(await ask(api, "once")) == [(invoice, "text")]
    assert (await state(api))["total"] == 2  # the video is none of them
    assert await text_of(api, plain) is None and await text_of(api, video) is None
    assert await text_of(api, invoice) == "nice invoice\nonce"

    nothing, sealed = await stored(on)
    assert (nothing.asset_id, nothing.text_enc) == (plain, None)
    assert sealed.asset_id == invoice and sealed.text_enc is not None
    assert b"nice" not in sealed.text_enc and b"once" not in sealed.text_enc
    logged = "\n".join(
        str(r.__dict__) for r in caplog.records if r.name.startswith(("openphotos", "test"))
    )
    assert "text looked for" in logged
    assert "invoice" not in logged


async def test_a_new_model_reads_again(on: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    asset = await photo(on, who.library(), "invoice")
    await index(on)
    async with on.state.sessionmaker() as db:
        await db.execute(update(AssetText).values(model="older"))
        await db.commit()
    assert await index(on) == 0  # not at once: the job has just succeeded
    async with on.state.sessionmaker() as db:
        await db.execute(update(Job).where(Job.stage == "text").values(model_version="0"))
        await db.commit()
    assert await index(on) == 1
    assert [row.model for row in await stored(on)] == ["tiny-text.1"]
    assert await text_of(api, asset) == "invoice"


async def test_the_cost_is_asked_about_like_that_of_the_others(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    await photo(on, who.library(), "invoice")
    async with on.state.sessionmaker() as db:
        db.add(MlProgress(feature="text", state="needs_ok"))
        await db.commit()
        assert not await features.wanted(db, TEXT, who.library())
    assert (await state(api))["state"] == "needs_ok"
    # What the owner agrees to for another feature says nothing about this one.
    assert (await put(api, **{"continue": "people"}))["text"]["state"] == "needs_ok"
    assert (await put(api, **{"continue": "text"}))["text"]["state"] != "needs_ok"
    assert (await api.put("/api/ml/server", json={"continue": "x"})).status_code == 422


# --- Finding ------------------------------------------------------------------------------------


async def test_words_and_their_beginnings_after_the_names(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    library = who.library()
    old = await photo(on, library, "nice invoice", taken=datetime(2020, 1, 1))
    new = await photo(on, library, "invoice once")
    named = await photo(on, library, "voice", file_name="Invoice.jpg")
    await index(on)
    assert hits(await ask(api, "INVOICE")) == [(named, "name"), (new, "text"), (old, "text")]
    assert hits(await ask(api, "inv")) == [(named, "name"), (new, "text"), (old, "text")]
    assert hits(await ask(api, "invoice nic")) == [(old, "text")]
    # Once, although the word is in both; and not the middle of a word in the others.
    assert hits(await ask(api, "voice")) == [(named, "name")]
    assert len(hits(await ask(api, "invoice", limit=2))) == 2
    # The other filters count as for everything else.
    only = {"takenTo": "2021-01-01T00:00:00"}
    assert hits(await ask(api, "invoice", filter=only)) == [(old, "text")]


async def test_with_the_search_by_description_the_text_goes_before_what_is_alike(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.smart_search = "on"
    asset = await photo(on, who.library(), "invoice")
    await index(on)
    await run_stage(on, "embed")
    found = await ask(api, "invoice")
    assert hits(found)[0] == (asset, "text")
    assert (found["indexed"], found["total"]) == (1, 1)


async def test_what_shows_it_clearly_goes_first_also_with_a_limit(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.smart_search = "on"
    red = await photo(on, who.library(), taken=datetime(2020, 1, 1))
    plain = (pyvips.Image.black(400, 300, bands=3) + [255, 0, 0]).cast("uchar")
    image = plain.copy(interpretation="srgb").webpsave_buffer(lossless=True)
    await store_picture(on, who.library(), red, image, role="thumb_m")
    written = await photo(on, who.library())
    await index(on)
    await run_stage(on, "embed")
    async with on.state.sessionmaker() as db:
        sealer = await vectors.sealer(on.state.keyring, SqlKeyRepository(db), who.library())
        sealed = photo_text.seal(sealer, written, tinytext.MODEL.model, ["red"])
        await db.execute(
            update(AssetText).where(AssetText.asset_id == written).values(text_enc=sealed)
        )
        await db.commit()
    assert hits(await ask(api, "red")) == [(red, "strong"), (written, "text")]
    assert hits(await ask(api, "red", limit=1)) == [(red, "strong")]


async def test_what_is_new_is_found_and_what_is_gone_is_not(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    first = await photo(on, who.library(), "invoice")
    await index(on)
    assert hits(await ask(api, "invoice")) == [(first, "text")]
    second = await photo(on, who.library(), "invoice", taken=datetime(2026, 8, 1))
    await index(on)
    assert hits(await ask(api, "invoice")) == [(second, "text"), (first, "text")]
    async with on.state.sessionmaker() as db:
        await db.execute(delete(Asset).where(Asset.id == second))
        await db.execute(update(Asset).where(Asset.id == first).values(trashed_at=func.now()))
        await db.commit()
    assert hits(await ask(api, "invoice")) == []
    assert len(on.state.text_index._held[who.library()].photos) == 1


async def test_what_is_written_in_a_photo_is_the_owners_alone(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    """In an album that both can add to, each finds the words in their own photos only."""
    alices = await photo(on, who.library("alice"), "invoice")
    bobs = await photo(on, who.library("bob"), "invoice")
    await index(on)
    album = await shared(on, api, who, alices)
    be(who, "bob")
    (album_id,) = album["albumIds"]
    added = await api.post(f"/api/albums/{album_id}/assets", json={"assetIds": [str(bobs)]})
    assert added.status_code in (200, 201, 204), added.text

    found = await ask(api, "invoice", filter=album)
    assert hits(found) == [(bobs, "text")]
    # Nothing about it says that there was more: the same as for a word that is nowhere.
    other = await ask(api, "cove", filter=album)
    assert {k: found[k] for k in ("indexed", "total", "ready")} == {
        k: other[k] for k in ("indexed", "total", "ready")
    }
    assert await text_of(api, alices) is None
    assert await text_of(api, bobs) == "invoice"

    be(who, "alice")
    assert hits(await ask(api, "invoice", filter=album)) == [(alices, "text")]
    assert await text_of(api, bobs) is None
    assert (await api.get(f"/api/assets/{uuid7()}/text")).status_code == 404


async def test_a_photo_that_is_not_shared_is_not_there(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    asset = await photo(on, who.library("alice"), "invoice")
    await index(on)
    be(who, "bob")
    assert (await api.get(f"/api/assets/{asset}/text")).status_code == 404
    assert hits(await ask(api, "invoice")) == []


# --- Deleting -----------------------------------------------------------------------------------


async def test_deleting_leaves_nothing_and_turns_it_off(
    on: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    on.state.settings.smart_search = "on"
    for library in ("alice", "bob"):
        await photo(on, who.library(library), "invoice")
    await photo(on, who.library())
    assert await index(on) == 3
    assert len(hits(await ask(api, "invoice"))) == 1
    done = await api.post("/api/ml/text/delete")
    assert done.status_code == 200, done.text
    assert done.json() == {"faces": 0, "people": 0, "pictures": 0, "vectors": 2}
    assert await stored(on) == []
    assert on.state.text_index.bytes == 0
    assert hits(await ask(api, "invoice")) == []
    found = await state(api)
    assert (found["on"], found["state"]) == (False, "off")
    assert await index(on) == 0
