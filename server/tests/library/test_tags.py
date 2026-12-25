"""Tags through every route, for two users (server/README.md, "Tags"). The counts under many filters
are in ``test_facets_api``, the search in ``test_search``, export and import in their own files."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, run_stage
from sqlalchemy import func, select, update

from openphotos.db.models import AlbumShare, Asset, AssetTag, Library, LibrarySequence, Tag, User
from openphotos.ids import uuid7
from openphotos.library import tags as service

T0 = datetime(2026, 7, 1, 10, 0)


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("  Beach  ", "Beach"),
        ("New\n York\t ", "New York"),
        ("Zoe\u0308", "Zoë"),
        ("\u00a0 \u2003", ""),
        ("a\x00b\x07", "ab"),
        ("👩\u200d👧", "👩\u200d👧"),
        ("50% #1, a/b", "50% #1, a/b"),
    ],
)
def test_the_form_a_name_is_kept_in(given: str, kept: str) -> None:
    assert service.clean(given) == kept


async def ask(api: httpx.AsyncClient, method: str, path: str, status: int = 200, **kw: Any) -> Any:
    answer = await api.request(method, f"/api{path}", **kw)
    assert answer.status_code == status, f"{method} {path}: {answer.status_code} {answer.text}"
    return answer.json() if answer.content else None


async def photos(app: FastAPI, library: uuid.UUID, n: int) -> list[str]:
    """The first is the oldest."""
    made = [
        await add_asset(app, library, taken=T0 + timedelta(days=i), file_name=f"IMG_{i}.jpg")
        for i in range(n)
    ]
    return [str(i) for i in made]


async def pair(app: FastAPI, library: uuid.UUID) -> tuple[str, str]:
    jpeg = await add_asset(app, library, taken=T0, file_name="P7.JPG")
    raw = await add_asset(app, library, taken=T0, file_name="P7.CR3", is_raw=True)
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    return str(jpeg), str(raw)


async def tag(api: httpx.AsyncClient, ids: list[str], *names: str) -> dict[str, str]:
    """The ids of the tags by name."""
    body = {"assetIds": ids, "add": list(names)}
    added = (await ask(api, "POST", "/tags/apply", json=body))["added"]
    return {t["name"]: t["id"] for t in added}


async def untag(api: httpx.AsyncClient, ids: list[str], *tags: str) -> int:
    body = {"assetIds": ids, "remove": list(tags)}
    return (await ask(api, "POST", "/tags/apply", json=body))["count"]


async def counts(api: httpx.AsyncClient) -> dict[str, int]:
    return {t["name"]: t["count"] for t in (await ask(api, "GET", "/tags"))["items"]}


async def on(api: httpx.AsyncClient, asset: str) -> list[str]:
    return [t["name"] for t in (await ask(api, "GET", f"/assets/{asset}/tags"))["items"]]


async def listed(api: httpx.AsyncClient, **filter_: Any) -> list[str]:
    return [a["id"] for a in (await ask(api, "POST", "/assets/query", json=filter_))["items"]]


async def faceted(api: httpx.AsyncClient, **filter_: Any) -> dict[str, int]:
    facets = (await ask(api, "POST", "/facets", json=filter_))["facets"]["tags"]
    return {t["name"]: t["count"] for t in facets}


async def album(api: httpx.AsyncClient, *assets: str) -> str:
    body = {"name": "Trip", "assetIds": list(assets)}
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


async def rows(app: FastAPI) -> tuple[int, int]:
    async with app.state.sessionmaker() as db:
        return (
            await db.scalar(select(func.count()).select_from(Tag)),
            await db.scalar(select(func.count()).select_from(AssetTag)),
        )


# --- Tagging ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_add_and_remove(app: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    a, b, c = await photos(app, who.library(), 3)
    assert await counts(api) == {}
    ids = await tag(api, [a, b], " Beach ", "To  print")
    assert set(ids) == {"Beach", "To print"}
    assert await on(api, a) == await on(api, b) == ["Beach", "To print"]
    # The same word in another spelling is the same tag, also twice in one request.
    assert await tag(api, [b, c], "BEACH", "beach") == {"Beach": ids["Beach"]}
    assert await counts(api) == {"Beach": 3, "To print": 2}
    chosen = await ask(api, "POST", "/tags/selection", json={"assetIds": [a, c, str(uuid7())]})
    assert chosen["photos"] == 2
    assert [(t["name"], t["count"]) for t in chosen["items"]] == [("Beach", 2), ("To print", 1)]

    assert await untag(api, [a, b, c], ids["Beach"]) == 3
    assert await on(api, b) == ["To print"]
    assert await counts(api) == {"Beach": 0, "To print": 2}  # it stays until it is deleted
    body = {"assetIds": [c], "add": ["Sand"], "remove": [ids["To print"], str(uuid7())]}
    assert (await ask(api, "POST", "/tags/apply", json=body))["count"] == 1
    assert await on(api, c) == ["Sand"]

    await ask(api, "DELETE", f"/tags/{ids['To print']}", 204)
    await ask(api, "DELETE", f"/tags/{ids['To print']}", 404)
    assert await on(api, a) == [] and await counts(api) == {"Beach": 0, "Sand": 1}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        {"assetIds": [], "add": ["a"]},
        {"assetIds": [str(uuid7())], "add": ["  "]},
        {"assetIds": [str(uuid7())], "add": ["x" * 201]},
        {"assetIds": [str(uuid7())], "add": ["\u0344" * 101]},  # two signs each, as it is kept
        {"assetIds": [str(uuid7())], "add": ["x"] * 101},
        {"assetIds": [str(uuid7())], "tags": ["x"]},
        {"assetIds": ["x"], "add": ["x"]},
    ],
)
async def test_mistakes(api: httpx.AsyncClient, body: dict[str, Any]) -> None:
    await ask(api, "POST", "/tags/apply", 422, json=body)


@pytest.mark.anyio
async def test_a_library_has_so_many_tags(
    app: FastAPI, api: httpx.AsyncClient, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    (a,) = await photos(app, who.library(), 1)
    monkeypatch.setattr(service, "MAX_TAGS", 2)
    await tag(api, [a], "one")
    body = {"assetIds": [a], "add": ["two", "three"]}
    refused = await ask(api, "POST", "/tags/apply", 409, json=body)
    assert refused["detail"]["code"] == "too_many_tags"
    assert await counts(api) == {"one": 1}
    # One tag in two spellings needs room for one.
    body = {"assetIds": [a], "add": ["Beach", "BEACH"]}
    added = (await ask(api, "POST", "/tags/apply", json=body))["added"]
    assert len(added) == 1
    await ask(api, "DELETE", f"/tags/{added[0]['id']}", 204)
    # An import puts back what there is room for.
    fact = {"assetId": a, "tags": ["ONE", "two", "three"]}
    assert (await ask(api, "POST", "/imports/photos", json={"photos": [fact]}))["found"] == 1
    assert await counts(api) == {"one": 1, "two": 1}


@pytest.mark.anyio
async def test_a_pair_is_one_photo(app: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    jpeg, raw = await pair(app, who.library())
    ids = await tag(api, [raw], "Sharp")
    assert await on(api, jpeg) == await on(api, raw) == ["Sharp"]
    assert await counts(api) == await faceted(api) == {"Sharp": 1}
    assert await listed(api, tagIds=[ids["Sharp"]]) == [jpeg]
    both = {"tagIds": [ids["Sharp"]], "includeRawPairs": True}
    assert set(await listed(api, **both)) == {jpeg, raw}
    # A tag from before the two were known to belong together counts as well, and can be removed.
    async with app.state.sessionmaker() as db:
        await db.execute(
            AssetTag.__table__.delete().where(AssetTag.asset_id == uuid.UUID(jpeg))  # type: ignore[attr-defined]
        )
        await db.commit()
    assert await on(api, jpeg) == ["Sharp"] and await counts(api) == {"Sharp": 1}
    assert await listed(api, tagIds=[ids["Sharp"]], tagsMatch="all") == [jpeg]
    await untag(api, [jpeg], ids["Sharp"])
    assert await on(api, raw) == [] and (await rows(app))[1] == 0


@pytest.mark.anyio
async def test_two_requests_make_one_tag(app: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    ids = await photos(app, who.library(), 6)
    names = ["Beach", "Sand", "Sea"]
    made = await asyncio.gather(
        *(tag(api, [i], *(names if n % 2 else reversed(names))) for n, i in enumerate(ids))
    )
    assert all(m == made[0] for m in made)
    assert await counts(api) == {"Beach": 6, "Sand": 6, "Sea": 6}


# --- Renaming and merging -----------------------------------------------------------------------


@pytest.mark.anyio
async def test_rename_and_merge(app: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    a, b, c = await photos(app, who.library(), 3)
    beach = (await tag(api, [a, b], "Beach"))["Beach"]
    strand = (await tag(api, [b, c], "Strand"))["Strand"]
    sea = (await tag(api, [c], "Sea"))["Sea"]
    saved = {"name": "Both", "filter": {"tagIds": [strand, beach], "tagsMatch": "all"}}
    await ask(api, "POST", "/smart-albums", 201, json=saved)
    other = {"name": "Sea", "filter": {"tagIds": [sea], "years": [2026]}}
    await ask(api, "POST", "/smart-albums", 201, json=other)

    same = await ask(api, "PATCH", f"/tags/{beach}", json={"name": " beach  2026 "})
    assert same == {"id": beach, "name": "beach 2026"}
    assert (await ask(api, "PATCH", f"/tags/{beach}", json={"name": "BEACH"}))["name"] == "BEACH"
    taken = await ask(api, "PATCH", f"/tags/{strand}", 409, json={"name": "beach"})
    assert (taken["detail"]["code"], taken["detail"]["tagId"]) == ("name_taken", beach)
    assert await counts(api) == {"BEACH": 2, "Sea": 1, "Strand": 2}

    merged = await ask(api, "PATCH", f"/tags/{strand}", json={"name": "beach", "merge": True})
    assert merged == {"id": beach, "name": "BEACH"}
    assert await counts(api) == {"BEACH": 3, "Sea": 1}
    assert await listed(api, tagIds=[beach]) == [c, b, a]
    albums = {s["name"]: s["filter"] for s in await ask(api, "GET", "/smart-albums")}
    assert albums == {
        "Both": {"tagIds": [beach], "tagsMatch": "all"},
        "Sea": {"tagIds": [sea], "years": [2026]},
    }
    await ask(api, "PATCH", f"/tags/{strand}", 404, json={"name": "New"})
    # Merging where there is nothing to merge with is a rename.
    renamed = await ask(api, "PATCH", f"/tags/{sea}", json={"name": "Ocean", "merge": True})
    assert renamed == {"id": sea, "name": "Ocean"}
    await ask(api, "PATCH", f"/tags/{sea}", 422, json={"name": "\n"})


# --- The filter -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_photos_with_tags_in_every_list(
    app: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    a, b, c, d = await photos(app, who.library(), 4)
    ids = await tag(api, [a, b], "Beach") | await tag(api, [b, c], "100% sea")
    beach, sea = ids["Beach"], ids["100% sea"]
    any_, all_ = {"tagIds": [beach, sea]}, {"tagIds": [beach, sea], "tagsMatch": "all"}
    assert await listed(api, tagIds=[beach]) == [b, a]
    assert await listed(api, **any_) == [c, b, a]
    assert await listed(api, **all_) == [b]
    assert await listed(api, tagIds=[beach, str(uuid7())], tagsMatch="all") == []
    assert await listed(api, tagIds=[str(uuid7())]) == []
    assert await listed(api, tagIds=[beach], takenTo="2026-07-02T00:00:00") == [a]
    page = await ask(api, "GET", f"/assets?tagIds={beach}&tagIds={sea}&tagsMatch=all")
    assert [row["id"] for row in page["items"]] == [b]
    assert beach not in json.dumps(page) and "Beach" not in json.dumps(page)  # not in the rows
    await ask(api, "POST", "/assets/query", 422, json={"tagIds": ["Beach"]})
    await ask(api, "POST", "/assets/query", 422, json={"tagsMatch": "some"})

    facets = await ask(api, "POST", "/facets", json={"tagIds": [beach]})
    assert facets["total"] == 2
    assert facets["facets"]["tags"] == [  # its own selection left out
        {"id": sea, "name": "100% sea", "count": 2},
        {"id": beach, "name": "Beach", "count": 2},
    ]
    assert await faceted(api, years=[1999]) == {}
    assert await faceted(api, years=[1999], tagIds=[beach]) == {"Beach": 0}
    await ask(api, "POST", "/assets/trash", json={"assetIds": [a]})
    assert await faceted(api) == await counts(api) == {"100% sea": 2, "Beach": 1}
    await ask(api, "POST", "/assets/restore", json={"assetIds": [a]})
    assert await counts(api) == {"100% sea": 2, "Beach": 2}

    # The search by name finds them too, with "%" as a character.
    assert await listed(api, q="bEa") == [b, a]
    assert await listed(api, q="0%") == [c, b]
    assert await listed(api, q="IMG_3") == [d]
    assert (await ask(api, "POST", "/facets", json={"q": "beach"}))["total"] == 2

    kept = await ask(api, "POST", "/smart-albums", 201, json={"name": "Both", "filter": all_})
    assert kept["filter"] == all_
    assert await listed(api, **kept["filter"]) == [b]


@pytest.mark.anyio
async def test_the_timeline_knows_when_a_tag_changes(
    app: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    a, b, c = await photos(app, who.library(), 3)
    beach = (await tag(api, [a], "Beach"))["Beach"]

    async def index(body: dict[str, Any], etag: str = "") -> httpx.Response:
        headers = {"If-None-Match": etag} if etag else {}
        return await api.post("/api/timeline/index", json=body, headers=headers)

    for body, more in (({"tagIds": [beach]}, b), ({"q": "beach"}, c)):
        before = await index(body)
        assert before.status_code == 200
        assert (await index(body, before.headers["etag"])).status_code == 304
        await tag(api, [more], "beach")
        after = await index(body, before.headers["etag"])
        assert after.status_code == 200 and len(after.content) > len(before.content)
    plain = await index({})
    await ask(api, "PATCH", f"/tags/{beach}", json={"name": "Sand"})
    gone = await index({"q": "beach"}, after.headers["etag"])
    assert gone.status_code == 200 and len(gone.content) < len(after.content)
    # Nothing else has to be read again because of a tag.
    assert (await index({}, plain.headers["etag"])).status_code == 304


# --- Two users ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_partner_learns_nothing(app: FastAPI, api: httpx.AsyncClient, who: Who) -> None:
    a, b, c = await photos(app, who.library("alice"), 3)
    (his,) = await photos(app, who.library("bob"), 1)
    trip = await album(api, a, b)
    await share(app, who, trip)
    async with app.state.sessionmaker() as db:
        seqs = dict(
            (await db.execute(select(LibrarySequence.library_id, LibrarySequence.last_seq)))
            .tuples()
            .all()
        )
    secret = (await tag(api, [a, b, c], "Surprise"))["Surprise"]
    await tag(api, [a], "Present")
    async with app.state.sessionmaker() as db:  # so no event, and nothing in the change feed
        now = await db.execute(select(LibrarySequence.library_id, LibrarySequence.last_seq))
        assert dict(now.tuples().all()) == seqs

    who.be("bob")
    assert await counts(api) == {} and await on(api, a) == []
    await ask(api, "GET", f"/assets/{c}/tags", 404)  # not shared
    await ask(api, "GET", f"/assets/{uuid7()}/tags", 404)
    await ask(api, "PATCH", f"/tags/{secret}", 404, json={"name": "Mine"})
    await ask(api, "PATCH", f"/tags/{secret}", 404, json={"name": "Mine", "merge": True})
    await ask(api, "DELETE", f"/tags/{secret}", 404)
    chosen = await ask(api, "POST", "/tags/selection", json={"assetIds": [a, b, his]})
    assert chosen == {"photos": 1, "items": []}
    # He cannot tag her photos, nor use or remove her tags, and is not told either.
    body = {"assetIds": [a, b], "add": ["Mine"], "remove": [secret]}
    assert await ask(api, "POST", "/tags/apply", json=body) == {"count": 0, "added": []}
    assert await counts(api) == {}
    assert (await tag(api, [his, a], "surprise"))["surprise"] != secret
    assert await counts(api) == {"surprise": 1}

    # Not by any filter either.
    assert await listed(api, tagIds=[secret]) == []
    for path in ("/assets/query", "/timeline/index", "/facets"):
        inside = {"albumIds": [trip], "tagIds": [secret]}
        refused = await ask(api, "POST", path, 422, json=inside)
        assert refused["detail"]["code"] == "tags_not_here"
    saved = {"name": "Hers", "filter": {"albumIds": [trip], "tagIds": [secret]}}
    refused = await ask(api, "POST", "/smart-albums", 422, json=saved)
    assert refused["detail"]["code"] == "tags_not_here"
    assert await listed(api, albumIds=[trip], q="surprise") == []
    seen = await ask(api, "POST", "/facets", json={"albumIds": [trip]})
    assert (seen["total"], seen["facets"]["tags"]) == (2, [])
    for method, path, body in (
        ("POST", "/facets", {"albumIds": [trip]}),
        ("POST", "/assets/query", {"albumIds": [trip]}),
        ("POST", "/assets/rows", {"ids": [a, b]}),
        ("GET", "/changes?since=0", None),
        ("GET", f"/assets/{a}", None),
    ):
        text = json.dumps(await ask(api, method, path, json=body))
        assert secret not in text and "Surprise" not in text and "Present" not in text

    # Her own album is like the rest of her library.
    who.be("alice")
    assert await on(api, a) == ["Present", "Surprise"]
    assert await listed(api, albumIds=[trip], tagIds=[secret]) == [b, a]
    assert await faceted(api, albumIds=[trip]) == {"Surprise": 2, "Present": 1}
    # His photo in her album has no tags for her.
    who.be("bob")
    await ask(api, "POST", f"/albums/{trip}/assets", json={"assetIds": [his]})
    # Nor for himself there: her album is not his library.
    assert await listed(api, albumIds=[trip], q="surprise") == []
    assert await listed(api, q="surprise") == [his]
    who.be("alice")
    assert await on(api, his) == [] and "surprise" not in await faceted(api, albumIds=[trip])
    assert await listed(api, albumIds=[trip], q="surprise") == [b, a]
    async with app.state.sessionmaker() as db:
        found = await db.execute(
            select(AssetTag.library_id, Tag.library_id, Asset.library_id)
            .join(Tag, Tag.id == AssetTag.tag_id)
            .join(Asset, Asset.id == AssetTag.asset_id)
        )
        assert all(len(set(ids)) == 1 for ids in found.tuples())


# --- What is left behind ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_nothing_stays_of_what_is_deleted(
    app: FastAPI, api: httpx.AsyncClient, who: Who
) -> None:
    a, b = await photos(app, who.library("alice"), 2)
    await tag(api, [a, b], "Beach")
    who.be("bob")
    (his,) = await photos(app, who.library("bob"), 1)
    await tag(api, [his], "Beach")
    who.be("alice")
    assert await rows(app) == (2, 3)

    await ask(api, "POST", "/assets/trash", json={"assetIds": [a]})
    await ask(api, "POST", "/trash/empty", 202)
    await run_stage(app, "trash-purge")
    assert await rows(app) == (2, 2)
    assert await counts(api) == {"Beach": 1}

    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(Library, who.library("alice")))
        await db.commit()
    assert await rows(app) == (1, 1)
    async with app.state.sessionmaker() as db:
        for model, ident in ((Library, who.library("bob")), (User, who.users["bob"][0])):
            await db.delete(await db.get(model, ident))
            await db.flush()
        await db.commit()
    assert await rows(app) == (0, 0)
