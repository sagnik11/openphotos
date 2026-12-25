"""What a connected app can change (``openphotos.agents.organise``): the person's own photos and the
albums they may change in the app, nothing of anybody else, and never without the permission."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, make_album, share
from sqlalchemy import func, select, update
from test_connected_apps import run, trash

from agentkit import APP, LOOK, ORGANISE, PUBLIC_URL, Mcp, connect, no_cookies, token
from openphotos.agents import organise, registry
from openphotos.db.models import (
    Album,
    AlbumAsset,
    AlbumShare,
    Asset,
    AssetTag,
    Job,
    OauthConsent,
    Tag,
    TagRefusal,
)
from openphotos.library import tags as tag_service
from openphotos.uploads.runtime import RateLimiter

pytestmark = pytest.mark.anyio
BOB = "bob@example.test"
BOTH = (LOOK, ORGANISE, "offline_access")
CHANGES = [t for t in registry.load().values() if t.permission == ORGANISE]


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"auth_secret": "s" * 40}


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with no_cookies(app) as client:
        yield client


async def app_of(app: FastAPI, who: Who, http: httpx.AsyncClient, name: str = "alice") -> Mcp:
    await connect(app, who.user(name), scopes=BOTH)
    return Mcp(http, token(who.user(name), scope=" ".join(BOTH)))


def texts(*ids: uuid.UUID) -> list[str]:
    return [str(i) for i in ids]


async def members(app: FastAPI, album: str) -> set[uuid.UUID]:
    async with app.state.sessionmaker() as db:
        return set(
            await db.scalars(
                select(AlbumAsset.asset_id).where(AlbumAsset.album_id == uuid.UUID(album))
            )
        )


async def count(app: FastAPI, model: Any) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(model)) or 0


async def favorites(app: FastAPI) -> set[uuid.UUID]:
    async with app.state.sessionmaker() as db:
        return set(await db.scalars(select(Asset.id).where(Asset.favorite.is_(True))))


async def tagged(app: FastAPI) -> set[tuple[uuid.UUID, str]]:
    async with app.state.sessionmaker() as db:
        rows = await db.execute(
            select(AssetTag.asset_id, Tag.name).join(Tag, Tag.id == AssetTag.tag_id)
        )
        return {(asset, name) for asset, name in rows.tuples()}


async def test_nothing_is_changed_without_the_permission(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library())
    album = await make_album(api, "Lisbon", [])
    alice = who.user()
    connection = await connect(app, alice)
    # Also when the token says more than what the person has allowed.
    asks = {"photo_ids": texts(photo)}
    arguments: dict[str, dict[str, Any]] = {
        "create_album": {"name": "Porto"},
        "add_to_album": {"album_id": album, **asks},
        "remove_from_album": {"album_id": album, **asks},
        "set_favorite": {"favorite": True, **asks},
        "add_tags": {"tags": ["beach"], **asks},
        "remove_tags": {"tags": ["beach"], **asks},
    }
    assert list(arguments) == [t.name for t in CHANGES]
    for scope in (LOOK, " ".join(BOTH)):
        mcp = Mcp(http, token(alice, scope=scope))
        listed = (await mcp.post("tools/list")).json()["result"]["tools"]
        assert all(t["annotations"]["readOnlyHint"] for t in listed)
        for tool, given in arguments.items():
            r = await mcp.post("tools/call", {"name": tool, "arguments": given})
            assert r.status_code == 403, tool
            challenge = r.headers["www-authenticate"]
            assert 'error="insufficient_scope"' in challenge
            assert f'scope="{LOOK} {ORGANISE}"' in challenge  # and never offline_access
            assert f'resource_metadata="{PUBLIC_URL}/.well-known/' in challenge
            assert "Organise. Connect again and tick it." in r.json()["error_description"]
    assert await count(app, Album) == 1
    assert (await members(app, album), await favorites(app), await tagged(app)) == (
        set(),
        set(),
        set(),
    )

    # The app cannot see that there is more, so it is told how the person gets it.
    said = (await mcp.post("server/discover")).json()["result"]["instructions"]
    assert "tick Organise" in said

    # The person says yes to more: the same connection, and a new token. Then to less again.
    def allow(*scopes: str) -> Any:
        return update(OauthConsent).where(OauthConsent.id == connection).values(scopes=scopes)

    await run(app, allow(*BOTH))
    assert (await Mcp(http, token(alice)).post("tools/list")).json()["result"]["tools"] == listed
    assert (await mcp.call("set_favorite", **asks, favorite=True))["changed"] == texts(photo)
    said = (await mcp.post("server/discover")).json()["result"]["instructions"]
    assert "only when the person has asked for it" in said and "tick Organise" not in said
    await run(app, allow(LOOK, "offline_access"))
    r = await mcp.post(
        "tools/call", {"name": "set_favorite", "arguments": {**asks, "favorite": False}}
    )
    assert r.status_code == 403
    assert await favorites(app) == {photo}


async def test_an_album_of_ones_own(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    one, two, binned = [await add_asset(app, alice) for _ in range(3)]
    foreign, nowhere = await add_asset(app, bob), uuid.uuid4()
    await trash(app, binned)
    mcp = await app_of(app, who, http)

    made = await mcp.call(
        "create_album", name="  Lisbon ", photo_ids=texts(one, foreign, binned, nowhere, one)
    )
    album = made["created"]["id"]
    assert made["created"] == {
        "id": album,
        "name": "Lisbon",
        "photos": 1,
        "link": f"{PUBLIC_URL}/albums/{album}",
    }
    # The same words for what is somebody else's and for what does not exist.
    assert made["skipped"]["ids"] == texts(foreign, binned, nowhere)
    assert await members(app, album) == {one}

    # The same request once more makes no second one.
    assert album in await mcp.refusal("create_album", name="LISBON")
    # And one that cannot be done makes no empty one.
    assert "Nothing was changed" in await mcp.refusal(
        "create_album", name="Porto", photo_ids=texts(foreign)
    )
    assert await count(app, Album) == 1

    added = await mcp.call("add_to_album", album_id=album, photo_ids=texts(one, two, foreign))
    assert (added["added"], added["already_there"]) == (texts(two), 1)
    assert added["skipped"]["ids"] == texts(foreign)
    assert added["album"]["photos"] == 2 and "seen_by_others" not in added
    again = await mcp.call("add_to_album", album_id=album, photo_ids=texts(one, two))
    assert (again["added"], again["already_there"]) == ([], 2)

    out = await mcp.call("remove_from_album", album_id=album, photo_ids=texts(two, foreign))
    assert out["taken_out"] == texts(two) and out["skipped"]["ids"] == texts(foreign)
    assert "not in this album" in await mcp.refusal(
        "remove_from_album", album_id=album, photo_ids=texts(two)
    )
    out = await mcp.call("remove_from_album", album_id=album, photo_ids=texts(one))
    assert out["album"]["photos"] == 0
    # The album stays, and so do the photos.
    assert (await api.get(f"/api/albums/{album}")).json()["count"] == 0
    assert (await mcp.call("search_photos"))["total"] == 2
    assert (await count(app, AlbumShare), await count(app, Job)) == (0, 0)


async def test_an_album_that_others_see_changes_only_when_that_is_known(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    alice = who.library()
    shown, new = await add_asset(app, alice), await add_asset(app, alice, checked=False)
    album = await make_album(api, "Lisbon", [shown])
    share_id = (await share(api, album, BOB)).json()["share"]["id"]
    mcp = await app_of(app, who, http)

    async def refused(tool: str, photo: uuid.UUID) -> str:
        given: dict[str, Any] = {"album_id": album, "photo_ids": texts(photo)}
        said = await mcp.refusal(tool, **given)
        assert await mcp.refusal(tool, **given, shared_with_others_ok=False) == said
        assert "Nothing was changed" in said and "shared_with_others_ok" in said
        assert await members(app, album) == {shown}
        return said

    for tool, photo in (("add_to_album", new), ("remove_from_album", shown)):
        assert "shared with 1 person." in await refused(tool, photo)
    # An invitation nobody has accepted yet counts: they will see it.
    assert (await share(api, album, "later@example.test")).status_code == 201
    assert "shared with 2 people." in await refused("add_to_album", new)
    changed = await api.patch(
        f"/api/albums/{album}/shares/{share_id}", json={"includeLocation": True}
    )
    assert changed.status_code == 200, changed.text
    assert "1 of them with the locations" in await refused("add_to_album", new)

    added = await mcp.call(
        "add_to_album", album_id=album, photo_ids=texts(new), shared_with_others_ok=True
    )
    assert added["added"] == texts(new) and added["album"]["shared_with"] == 2
    assert "shared with 2 people" in added["seen_by_others"]
    assert await count(app, AlbumShare) == 2
    who.be("bob")
    assert (await api.get(f"/api/assets/{new}")).status_code == 200


async def test_an_album_of_somebody_else(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    hers, private, his = (
        await add_asset(app, alice),
        await add_asset(app, alice),
        await add_asset(app, bob),
    )
    album = await make_album(api, "Family", [hers])
    secret = await make_album(api, "Birthday surprise", [private])
    share_id = (await share(api, album, BOB)).json()["share"]["id"]
    mcp = await app_of(app, who, http, "bob")
    ok = {"shared_with_others_ok": True}

    # Not his, and what does not exist: the same answer.
    said = {
        await mcp.refusal(tool, album_id=which, photo_ids=texts(his), **ok)
        for tool in ("add_to_album", "remove_from_album")
        for which in (secret, str(uuid.uuid4()), "nonsense")
    }
    assert len(said) == 1

    # Only to look at.
    for tool in ("add_to_album", "remove_from_album"):
        assert "to look at only" in await mcp.refusal(
            tool, album_id=album, photo_ids=texts(his), **ok
        )

    # He may add photos: his own, when he knows that others see them.
    r = await api.patch(f"/api/albums/{album}/shares/{share_id}", json={"role": "contributor"})
    assert r.status_code == 200, r.text
    warned = await mcp.refusal("add_to_album", album_id=album, photo_ids=texts(his))
    assert "belongs to somebody else" in warned
    assert "Family" not in warned and "Alice" not in warned  # names are data
    added = await mcp.call("add_to_album", album_id=album, photo_ids=texts(his, private), **ok)
    assert added["added"] == texts(his) and added["skipped"]["ids"] == texts(private)
    assert (added["album"]["shared_by"], added["album"]["photos"]) == ("Alice", 2)
    assert await members(app, album) == {hers, his}

    # And take out his own, but none of hers.
    assert "Nothing was changed" in await mcp.refusal(
        "remove_from_album", album_id=album, photo_ids=texts(hers), **ok
    )
    out = await mcp.call("remove_from_album", album_id=album, photo_ids=texts(hers, his), **ok)
    assert out["taken_out"] == texts(his) and out["skipped"]["ids"] == texts(hers)
    assert await members(app, album) == {hers}

    # The owner may take out what he has added.
    await mcp.call("add_to_album", album_id=album, photo_ids=texts(his), **ok)
    owner = await app_of(app, who, http)
    out = await owner.call("remove_from_album", album_id=album, photo_ids=texts(his), **ok)
    assert out["taken_out"] == texts(his)

    # No longer shared: gone, like one that never was.
    assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code == 204
    assert await mcp.refusal("add_to_album", album_id=album, photo_ids=texts(his), **ok) in said


async def test_favorites(app: FastAPI, who: Who, http: httpx.AsyncClient) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    jpeg, plain, binned = [await add_asset(app, alice) for _ in range(3)]
    raw = await add_asset(
        app, alice, file_name="IMG_1.NEF", mime="image/x-nikon-nef", is_raw=True, paired_with=jpeg
    )
    await run(app, update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
    foreign = await add_asset(app, bob)
    await trash(app, binned)
    mcp = await app_of(app, who, http)

    first = await mcp.call("set_favorite", photo_ids=texts(plain), favorite=True)
    assert (first["changed"], first["already_so"]) == (texts(plain), 0)
    # The mark of a pair is on its JPEG.
    both = await mcp.call(
        "set_favorite", photo_ids=texts(raw, plain, foreign, binned), favorite=True
    )
    assert (both["changed"], both["already_so"]) == (texts(jpeg), 1)
    assert both["skipped"]["ids"] == texts(foreign, binned)
    assert await favorites(app) == {jpeg, plain}
    assert (await mcp.call("search_photos", favorites_only=True))["total"] == 2
    # What was changed is what undoes it.
    undone = [uuid.UUID(i) for i in both["changed"]]
    await mcp.call("set_favorite", photo_ids=texts(*undone), favorite=False)
    assert await favorites(app) == {plain}
    said = await mcp.refusal("set_favorite", photo_ids=texts(foreign), favorite=True)
    assert await mcp.refusal("set_favorite", photo_ids=texts(uuid.uuid4()), favorite=True) == said


async def test_tags(
    app: FastAPI,
    who: Who,
    api: httpx.AsyncClient,
    http: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, bob = who.library("alice"), who.library("bob")
    one, two, foreign = (
        await add_asset(app, alice),
        await add_asset(app, alice),
        await add_asset(app, bob),
    )
    mcp, other = await app_of(app, who, http), await app_of(app, who, http, "bob")
    r = await api.post("/api/tags/apply", json={"assetIds": texts(one), "add": ["Snow"]})
    assert r.status_code == 200, r.text
    await other.call("add_tags", photo_ids=texts(foreign), tags=["bobs-word"])

    # A tag keeps the spelling that it has; a name is cleaned as in the app.
    done = await mcp.call(
        "add_tags", photo_ids=texts(one, two, foreign), tags=["snow", " Summer  2025 "]
    )
    assert sorted(done["tags"]) == ["Snow", "Summer 2025"]
    assert done["new_tags"] == ["Summer 2025"]
    assert (done["changed"], done["already_so"]) == (texts(one, two), 0)
    assert done["skipped"]["ids"] == texts(foreign)
    again = await mcp.call("add_tags", photo_ids=texts(one, two), tags=["SNOW"])
    assert (again["changed"], again["already_so"], again["new_tags"]) == ([], 2, [])
    assert (foreign, "Snow") not in await tagged(app)

    # One unknown name: nothing is done. Somebody else's tag is unknown.
    for name in ("bobs-word", "nothing"):
        assert "no tag" in await mcp.refusal(
            "remove_tags", photo_ids=texts(one), tags=["snow", name]
        )
    before = await tagged(app)
    gone = await mcp.call("remove_tags", photo_ids=texts(two, foreign), tags=["snow"])
    assert gone["tags"] == ["Snow"] and gone["changed"] == texts(two)
    assert before - await tagged(app) == {(two, "Snow")}
    # As in the app, that is a "no" to the suggestion as well, for the photo that had the tag.
    async with app.state.sessionmaker() as db:
        refused = (await db.execute(select(TagRefusal.asset_id, TagRefusal.word))).tuples().all()
    assert refused == [(two, "snow")]
    gone = await mcp.call("remove_tags", photo_ids=texts(one, two), tags=["Summer 2025", "snow"])
    assert gone["changed"] == texts(one, two)
    # The words themselves stay.
    names = [t["name"] for t in (await api.get("/api/tags")).json()["items"]]
    assert names == ["Snow", "Summer 2025"]

    for bad in ([""], ["\n"], ["x" * 201], [], ["a"] * 21):
        assert "do not work" in await mcp.refusal("add_tags", photo_ids=texts(one), tags=bad)
    for module in (tag_service, organise):
        monkeypatch.setattr(module, "MAX_TAGS", 2)
    assert "at most 2" in await mcp.refusal("add_tags", photo_ids=texts(one), tags=["third"])
    assert await tagged(app) == {(foreign, "bobs-word")}


async def test_how_much_at_once(app: FastAPI, who: Who, http: httpx.AsyncClient) -> None:
    alice = who.library()
    photos = [await add_asset(app, alice, data=b"x") for _ in range(3)]
    mcp = await app_of(app, who, http)
    app.state.agent_limiter = RateLimiter(clock=lambda: 0.0)
    many = [*texts(*photos), *(str(uuid.uuid4()) for _ in range(197))]
    done = await mcp.call("set_favorite", photo_ids=many, favorite=True)
    assert len(done["changed"]) == 3 and len(done["skipped"]["ids"]) == 197
    one_more = [*many, str(uuid.uuid4())]
    for tool, given in (
        ("set_favorite", {"favorite": False}),
        ("create_album", {"name": "All"}),
        ("add_tags", {"tags": ["all"]}),
    ):
        said = await mcp.refusal(tool, photo_ids=one_more, **given)
        assert "photo_ids: List should have at most 200 items" in said
    assert len(await favorites(app)) == 3

    given = {"photo_ids": texts(photos[0]), "favorite": True}
    for _ in range(registry.CHANGES.per_minute - 1):
        await mcp.call("set_favorite", **given)
    assert "a minute" in await mcp.refusal("set_favorite", **given)
    assert (await mcp.call("search_photos"))["total"] == 3  # looking still works


async def test_a_disconnected_app_changes_nothing(
    app: FastAPI, who: Who, api: httpx.AsyncClient, http: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library())
    mcp = await app_of(app, who, http)
    (one,) = (await api.get("/api/agents")).json()["connections"]
    assert (one["permissions"], one["site"]) == ([LOOK, ORGANISE], httpx.URL(APP).host)
    assert (await api.delete(f"/api/agents/connections/{one['id']}")).status_code == 204
    arguments = {"photo_ids": texts(photo), "favorite": True}
    r = await mcp.post("tools/call", {"name": "set_favorite", "arguments": arguments})
    assert r.status_code == 401
    assert await favorites(app) == set()
