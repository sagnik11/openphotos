"""Suggested tags through every route, for two users, with the model in miniature of ``test_search``
that knows four colours: from the stored thumbnail through the ``embed`` job to the user's answer.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
import pytest
import tinysearch
from fastapi import FastAPI
from librarykit import Who
from sqlalchemy import delete, event, func, select, update
from test_search import be, index, on, photo  # noqa: F401  (``on`` is a fixture)

from openphotos.db.models import Asset, AssetVector, SuggestedWord, Tag, TagRefusal
from openphotos.ml import suggest, tag_words
from openphotos.ml.tag_words import TagWords, Word

pytestmark = pytest.mark.anyio

UNIT = np.array([tinysearch.WORDS[c] for c in ("red", "blue", "white")], np.float32) / 3**0.5
WORDS = TagWords(
    tinysearch.MODEL.model,
    {
        "red": Word(("Red", "Reds", "Rosso"), "red", 0.5),  # pink is .55 like it
        "blue": Word(("Blue",), "blue", 0.9),
        "white": Word(("White",), "white", 0.5),  # and pink .60 like this
    },
    UNIT,
)


@pytest.fixture
async def app_with_words(on: FastAPI) -> AsyncIterator[FastAPI]:  # noqa: F811
    with tag_words.using(WORDS):
        yield on


async def ask(api: httpx.AsyncClient, method: str, path: str, status: int = 200, **kw: Any) -> Any:
    answer = await api.request(method, f"/api{path}", **kw)
    assert answer.status_code == status, f"{method} {path}: {answer.status_code} {answer.text}"
    return answer.json() if answer.content else None


async def counts(api: httpx.AsyncClient) -> dict[str, int]:
    out = await ask(api, "GET", "/tags/suggested")
    assert out["state"] == "ready"
    return {item["word"]: item["count"] for item in out["items"]}


async def shown(api: httpx.AsyncClient, word: str) -> list[str]:
    return (await ask(api, "GET", f"/tags/suggested/{word}"))["assetIds"]


async def words(api: httpx.AsyncClient, asset: object) -> list[str]:
    items = (await ask(api, "GET", f"/assets/{asset}/suggested-tags"))["items"]
    return [item["word"] for item in items]


async def say(api: httpx.AsyncClient, word: str, **body: Any) -> Any:
    return await ask(api, "POST", f"/tags/suggested/{word}", json=body)


async def tags(api: httpx.AsyncClient) -> dict[str, int]:
    return {t["name"]: t["count"] for t in (await ask(api, "GET", "/tags"))["items"]}


async def tag_id(api: httpx.AsyncClient, name: str) -> str:
    items = (await ask(api, "GET", "/tags"))["items"]
    return next(t["id"] for t in items if t["name"] == name)


async def some(app: FastAPI, library: uuid.UUID, *colours: str) -> list[str]:
    made = [str(await photo(app, library, colour)) for colour in colours]
    await index(app)
    return made


async def test_words_for_the_library_and_for_a_photo(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    app = app_with_words
    pink, red, green, blue = await some(app, who.library(), "pink", "red", "green", "blue")
    theirs = await some(app, who.library("bob"), "blue", "blue")

    out = await ask(api, "GET", "/tags/suggested")
    assert out == {
        "state": "ready",
        "items": [
            {"word": "red", "name": "Red", "tag": None, "count": 2},
            {"word": "blue", "name": "Blue", "tag": None, "count": 1},
            {"word": "white", "name": "White", "tag": None, "count": 1},
        ],
        "off": [],
    }
    assert await ask(api, "GET", "/tags/suggested/red") == {
        "word": "red",
        "name": "Red",
        "tag": None,
        "count": 2,
        "state": "ready",
        "assetIds": [red, pink],  # the likeliest first
    }
    first = await ask(api, "GET", "/tags/suggested/red?limit=1")
    assert (first["count"], first["assetIds"]) == (2, [red])
    assert set(await words(api, pink)) == {"red", "white"}
    assert await words(api, blue) == ["blue"]
    assert await words(api, green) == []

    # Photos of somebody else: nothing, and no answer about them either.
    assert await words(api, theirs[0]) == []
    assert (await say(api, "blue", yes=[theirs[0]], no=[theirs[1]]))["count"] == 0
    be(who, "bob")
    assert await counts(api) == {"blue": 2}
    assert await words(api, theirs[0]) == ["blue"]
    assert await words(api, blue) == []
    assert await tags(api) == {}


async def test_yes_and_no(app_with_words: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    app = app_with_words
    pink, red, other = await some(app, who.library(), "pink", "red", "red")
    answer = await say(api, "red", yes=[red], no=[pink], name="  Rot ")
    assert answer == {"count": 1, "tag": {"id": await tag_id(api, "Rot"), "name": "Rot"}}
    assert await tags(api) == {"Rot": 1}
    out = await ask(api, "GET", "/tags/suggested/red")
    assert (out["assetIds"], out["tag"]) == ([other], answer["tag"])
    assert await words(api, pink) == ["white"]
    assert await words(api, red) == []

    # A second time, nothing changes; and the name counts only for a new tag.
    assert await say(api, "red", yes=[red, other], no=[pink], name="Different") == {
        "count": 2,
        "tag": answer["tag"],
    }
    assert await counts(api) == {"white": 1}

    # Taking the tag off again is a "no" too.
    body = {"assetIds": [red], "remove": [answer["tag"]["id"]]}
    await ask(api, "POST", "/tags/apply", json=body)
    assert await words(api, red) == []
    assert await counts(api) == {"white": 1}

    # Only no: no tag is made.
    assert await say(api, "white", no=[pink]) == {"count": 0, "tag": None}
    assert (await tags(api), await counts(api)) == ({"Rot": 1}, {})


async def test_a_tag_that_is_there_is_used(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    app = app_with_words
    a, b, c, d = await some(app, who.library(), "red", "red", "red", "red")
    await ask(api, "POST", "/tags/apply", json={"assetIds": [a], "add": ["rosso"]})
    out = await ask(api, "GET", "/tags/suggested/red")
    assert (out["count"], out["tag"]["name"]) == (3, "rosso")
    await say(api, "red", yes=[b], name="Red")
    assert await tags(api) == {"rosso": 2}

    # Renamed to what is none of the word's names, it is still the one for the word.
    rosso = f"/tags/{await tag_id(api, 'rosso')}"
    await ask(api, "PATCH", rosso, json={"name": "Autumn walk"})
    await say(api, "red", yes=[c], name="Red")
    assert await tags(api) == {"Autumn walk": 3}

    # Merged into another one: that one.
    await ask(api, "POST", "/tags/apply", json={"assetIds": [a], "add": ["Trip"]})
    await ask(api, "PATCH", rosso, json={"name": "Trip", "merge": True})
    out = await ask(api, "GET", "/tags/suggested/red")
    assert (out["assetIds"], out["tag"]["name"]) == ([d], "Trip")

    # Deleted as a whole: the word may be suggested again, and a new tag gets the word's name.
    await ask(api, "DELETE", f"/tags/{await tag_id(api, 'Trip')}", 204)
    out = await ask(api, "GET", "/tags/suggested/red")
    assert (out["count"], out["tag"]) == (4, None)
    assert (await say(api, "red", yes=[a]))["tag"]["name"] == "Red"


async def test_a_word_is_switched_off_and_on(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    app = app_with_words
    pink, red = await some(app, who.library(), "pink", "red")
    await say(api, "red", no=[red])
    await ask(api, "PUT", "/tags/suggested/red", 204, json={"off": True})
    out = await ask(api, "GET", "/tags/suggested")
    assert [item["word"] for item in out["items"]] == ["white"]
    assert out["off"] == [{"word": "red", "name": "Red", "tag": None}]
    assert await shown(api, "red") == []
    assert await words(api, pink) == ["white"]
    be(who, "bob")
    assert (await ask(api, "GET", "/tags/suggested"))["off"] == []
    be(who, "alice")
    await ask(api, "PUT", "/tags/suggested/red", 204, json={"off": False})
    assert await shown(api, "red") == [pink]  # the "no" from before still counts


async def test_the_trash_and_pairs(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    app, lib = app_with_words, who.library()
    jpeg = await photo(app, lib, "blue", file_name="DSC_1.JPG")
    raw = await photo(app, lib, "blue", file_name="DSC_1.NEF", is_raw=True, paired_with=jpeg)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.commit()
    (single,) = await some(app, lib, "blue")
    assert set(await shown(api, "blue")) == {str(jpeg), single}

    await ask(api, "POST", "/assets/trash", json={"assetIds": [single]})
    assert await shown(api, "blue") == [str(jpeg)]
    assert await words(api, single) == []
    await ask(api, "POST", "/assets/restore", json={"assetIds": [single]})
    assert await counts(api) == {"blue": 2}

    # An answer is for both files.
    await say(api, "blue", no=[str(jpeg)])
    async with app.state.sessionmaker() as db:
        said = set(await db.scalars(select(TagRefusal.asset_id)))
        assert said == {jpeg, raw}
        # It goes with the photo.
        await db.execute(delete(Asset).where(Asset.id == raw))
        assert await db.scalar(select(func.count()).select_from(TagRefusal)) == 1
        await db.rollback()
    assert await words(api, raw) == []


async def test_switched_off_or_deleted_there_are_none(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    app = app_with_words
    red, pink, new = await some(app, who.library(), "red", "pink", "red")
    await say(api, "red", yes=[red], no=[pink])

    async def nothing() -> None:
        out = await ask(api, "GET", "/tags/suggested")
        assert out == {"state": "off", "items": [], "off": []}
        out = await ask(api, "GET", "/tags/suggested/red")
        assert (out["state"], out["assetIds"]) == ("off", [])
        assert await words(api, new) == []

    app.state.settings.smart_search = "off"  # the operator
    await nothing()
    app.state.settings.smart_search = "on"
    assert await shown(api, "red") == [new]
    await ask(api, "PUT", "/ml/server", json={"search": False})  # the owner
    await nothing()

    # What was computed goes; what the user has said stays.
    await ask(api, "POST", "/ml/search/delete")
    await nothing()
    assert app.state.vector_index.bytes == 0
    await ask(api, "PUT", "/ml/server", json={"search": True})
    assert await counts(api) == {}
    assert await words(api, new) == []
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(AssetVector)) == 0
        assert await db.scalar(select(func.count()).select_from(TagRefusal)) == 1
        assert await db.scalar(select(func.count()).select_from(SuggestedWord)) == 1
    assert await tags(api) == {"Red": 1}
    await index(app)
    assert await shown(api, "red") == [new]


async def test_words_of_another_model_suggest_nothing(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    (red,) = await some(app_with_words, who.library(), "red")
    with tag_words.using(TagWords("another.1", WORDS.words, WORDS.vectors)):
        assert (await ask(api, "GET", "/tags/suggested"))["state"] == "off"
        assert await words(api, red) == []


async def test_while_vectors_are_read(
    app_with_words: FastAPI,
    api: httpx.AsyncClient,
    who: Who,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await some(app_with_words, who.library(), "red", "red", "red")
    monkeypatch.setattr("openphotos.ml.index.BATCH", 2)
    monkeypatch.setattr("openphotos.api.suggested_tags.PATIENCE", -1.0)
    out = await ask(api, "GET", "/tags/suggested")
    assert out["state"] == "loading"
    assert sum(item["count"] for item in out["items"]) < 3
    for _ in range(3):
        out = await ask(api, "GET", "/tags/suggested")
    assert (out["state"], out["items"][0]["count"]) == ("ready", 3)


async def test_what_is_refused(
    app_with_words: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    (red,) = await some(app_with_words, who.library(), "red")
    await ask(api, "GET", "/tags/suggested/purple", 404)
    await ask(api, "PUT", "/tags/suggested/purple", 404, json={"off": True})
    await ask(api, "POST", "/tags/suggested/purple", 404, json={"yes": [red]})
    for body in ({}, {"yes": [red], "no": [red]}, {"yes": [red], "name": "  "}, {"yes": "all"}):
        await ask(api, "POST", "/tags/suggested/red", 422, json=body)
    monkeypatch.setattr("openphotos.library.tags.MAX_TAGS", 0)
    await ask(api, "POST", "/tags/suggested/red", 409, json={"yes": [red]})
    async with app_with_words.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Tag)) == 0


async def test_the_round_trips(
    app_with_words: FastAPI,
    api: httpx.AsyncClient,
    who: Who,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The database is 235 ms away, and a picture is compared with the words once."""
    app = app_with_words
    pink, *_ = await some(app, who.library(), "pink", "red", "blue", "white", "red")
    statements: list[str] = []
    compared: list[int] = []
    plain = suggest.match

    def count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    def match(words_: Any, block: Any) -> Any:
        compared.append(len(block.ids))
        return plain(words_, block)

    monkeypatch.setattr(suggest, "match", match)
    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        taken: dict[str, int] = {}
        for what, path in (
            ("first", "/tags/suggested"),
            ("list", "/tags/suggested"),
            ("word", "/tags/suggested/red"),
            ("photo", f"/assets/{pink}/suggested-tags"),
        ):
            statements.clear()
            await ask(api, "GET", path)
            taken[what] = len(statements)
            if what != "first":
                everything = "\n".join(statements)
                assert (AssetVector.__tablename__ in everything) or what != "photo"
                assert taken[what] <= 5, statements
    finally:
        event.remove(engine, "before_cursor_execute", count)
    print("statements:", taken)
    assert compared == [5, 1]  # the library once, and the photo
    # One new photo: only that one is compared.
    compared.clear()
    await some(app, who.library(), "red")
    assert await counts(api) == {"red": 4, "white": 2, "blue": 1}
    assert compared == [1]
