"""Album sharing against Postgres (SHR-5): sharing by email, invites for new people, managing
shares, what recipients can list and read (and what they cannot), contributors, revoke, and the
optional mail job."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, add_object, code, make_album, share
from sqlalchemy import select, update

from openphotos.auth.deps import current_principal
from openphotos.auth.session import cookie_name
from openphotos.db.models import AlbumAsset, AlbumShare, Asset, AuditLog, Invite, Job, User
from openphotos.ids import uuid7
from openphotos.storage.ciphertext_cache import CiphertextCache

T0 = datetime(2024, 5, 1, 9, 0, 0)


async def ids_in(api: httpx.AsyncClient, album_id: str, **params: str) -> list[str]:
    r = await api.get("/api/assets", params={"album": album_id, **params})
    assert r.status_code == 200, r.text
    return [row["id"] for row in r.json()["items"]]


# --- Sharing and managing ---------------------------------------------------------------------


@pytest.mark.anyio
async def test_share_with_an_existing_account_is_active_at_once(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await add_asset(app, who.library("alice"), taken=T0)
    album = await make_album(api, "Goa", [photo])

    r = await share(api, album, "  Bob@Example.TEST ")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "shared"
    assert body["inviteUrl"] is None and body["emailSent"] is False
    assert body["share"] | {"id": None, "createdAt": None, "acceptedAt": None} == {
        "id": None,
        "email": "bob@example.test",
        "name": "Bob",
        "userId": str(who.user("bob")),
        "role": "viewer",
        "includeLocation": False,
        "sendUncleaned": False,
        "status": "active",
        "createdAt": None,
        "acceptedAt": None,
        "inviteExpiresAt": None,
    }
    assert body["share"]["acceptedAt"] is not None

    # Sharing again updates the role (200, same share).
    again = await share(api, album, "bob@example.test", "contributor")
    assert again.status_code == 200
    assert again.json()["share"]["id"] == body["share"]["id"]
    assert again.json()["share"]["role"] == "contributor"

    listed = (await api.get(f"/api/albums/{album}/shares")).json()
    assert [(s["email"], s["role"], s["status"]) for s in listed] == [
        ("bob@example.test", "contributor", "active")
    ]
    mine = (await api.get(f"/api/albums/{album}")).json()
    assert mine["role"] == "owner" and mine["sharedWith"] == 1 and mine["ownerName"] is None

    async with app.state.sessionmaker() as db:
        actions = list(await db.scalars(select(AuditLog.action).order_by(AuditLog.at)))
    assert actions.count("album.share") == 2


@pytest.mark.anyio
async def test_refusals(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    album = await make_album(api, "Goa", [])
    assert code(await share(api, album, "alice@example.test")) == "cannot_share_with_self"
    assert code(await share(api, album, "ALICE@example.test ")) == "cannot_share_with_self"
    assert (await share(api, album, "not an email")).status_code == 422
    assert (await share(api, album, "bob@example.test", "owner")).status_code == 422
    # Not the owner: someone else's album is invisible; a shared one is owner-only.
    who.be("bob")
    assert (await share(api, album, "carol@example.test")).status_code == 404
    assert (await api.get(f"/api/albums/{album}/shares")).status_code == 404
    who.be("alice")
    await share(api, album, "bob@example.test")
    who.be("bob")
    r = await share(api, album, "carol@example.test")
    assert r.status_code == 403 and code(r) == "owner_only"
    assert code(await api.get(f"/api/albums/{album}/shares")) == "owner_only"
    assert code(await api.patch(f"/api/albums/{album}", json={"name": "x"})) == "owner_only"
    assert code(await api.delete(f"/api/albums/{album}")) == "owner_only"


@pytest.mark.anyio
async def test_unknown_email_by_owner_creates_an_invite(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    r = await share(api, album, "Maya@example.test")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "invited"
    assert body["share"]["status"] == "pending" and body["share"]["userId"] is None
    assert body["share"]["name"] is None
    url = body["inviteUrl"]
    assert url.startswith("https://photos.example.test/invite#")
    token = url.split("#", 1)[1]
    assert len(token) == 43
    assert body["inviteExpiresAt"] is not None
    assert datetime.fromisoformat(body["share"]["inviteExpiresAt"]) == datetime.fromisoformat(
        body["inviteExpiresAt"]
    )

    async with app.state.sessionmaker() as db:
        invite = (await db.scalars(select(Invite))).one()
        assert bytes(invite.token_hash) == hashlib.sha256(token.encode()).digest()
        assert (invite.role, invite.purpose, invite.created_by) == (
            "member",
            "invite",
            who.user("alice"),
        )
        share_row = (await db.scalars(select(AlbumShare))).one()
        assert share_row.invite_id == invite.id and share_row.email == "maya@example.test"
        audits = list(await db.scalars(select(AuditLog)))
    assert {a.action for a in audits} >= {"invite.create", "album.share"}
    assert all(token not in str(a.detail) for a in audits)

    # Sharing again gives a fresh link and retires the old invite.
    again = (await share(api, album, "maya@example.test", "contributor")).json()
    assert again["status"] == "invited" and again["inviteUrl"] != url
    async with app.state.sessionmaker() as db:
        assert len(list(await db.scalars(select(Invite)))) == 1

    # The person signs up (the auth service attaches the share); now it is active.
    async with app.state.sessionmaker() as db:
        maya = User(id=uuid7(), email="maya@example.test", display_name="Maya", role="member")
        db.add(maya)
        await db.flush()
        await db.execute(
            update(AlbumShare)
            .where(AlbumShare.email == "maya@example.test")
            .values(user_id=maya.id, accepted_at=datetime.now(UTC), invite_id=None)
        )
        await db.commit()
    listed = (await api.get(f"/api/albums/{album}/shares")).json()
    assert listed[0]["status"] == "active" and listed[0]["name"] == "Maya"


@pytest.mark.anyio
async def test_resharing_a_pending_email_that_now_has_an_account_attaches(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    await share(api, album, "erin@example.test")
    async with app.state.sessionmaker() as db:
        erin = User(id=uuid7(), email="erin@example.test", display_name="Erin", role="member")
        db.add(erin)
        await db.commit()
    r = await share(api, album, "erin@example.test")
    assert r.status_code == 200 and r.json()["status"] == "shared"
    assert r.json()["share"]["userId"] == str(erin.id)
    async with app.state.sessionmaker() as db:
        # The unused invite made for the pending share is gone.
        assert list(await db.scalars(select(Invite))) == []


@pytest.mark.anyio
async def test_members_need_permission_to_invite(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    who.be("bob")
    album = await make_album(api, "Bob's", [])
    r = await share(api, album, "stranger@example.test")
    assert r.status_code == 403 and code(r) == "invite_required"
    # Members can still share with existing accounts.
    assert (await share(api, album, "carol@example.test")).json()["status"] == "shared"
    async with app.state.sessionmaker() as db:
        assert list(await db.scalars(select(Invite))) == []
    # Admins can invite.
    who.be("dave")
    admin_album = await make_album(api, "Dave's", [])
    assert (await share(api, admin_album, "stranger@example.test")).json()["status"] == "invited"


@pytest.mark.anyio
@pytest.mark.parametrize("settings_overrides", [{"members_can_invite": True}])
async def test_operator_can_let_members_invite(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    who.be("bob")
    album = await make_album(api, "Bob's", [])
    r = await share(api, album, "stranger@example.test")
    assert r.status_code == 201 and r.json()["status"] == "invited"


@pytest.mark.anyio
async def test_an_invite_needs_a_recent_sign_in(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    who.session_created_at = datetime.now(UTC) - timedelta(hours=13)
    assert code(await share(api, album, "new@example.test")) == "reauth_required"
    # Sharing with an existing account does not create an account, so it needs no fresh sign-in.
    assert (await share(api, album, "bob@example.test")).status_code == 201


@pytest.mark.anyio
@pytest.mark.parametrize("settings_overrides", [{"share_rate_per_minute": 3}])
async def test_share_creation_is_rate_limited(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    statuses = [(await share(api, album, "bob@example.test")).status_code for _ in range(4)]
    assert statuses == [201, 200, 200, 429]
    r = await share(api, album, "carol@example.test")
    assert code(r) == "rate_limited" and int(r.headers["retry-after"]) >= 1


@pytest.mark.anyio
async def test_patch_and_revoke(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    album = await make_album(api, "Goa", [])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    patched = await api.patch(
        f"/api/albums/{album}/shares/{share_id}", json={"role": "contributor"}
    )
    assert patched.status_code == 200 and patched.json()["role"] == "contributor"
    assert (
        await api.patch(f"/api/albums/{album}/shares/{uuid.uuid4()}", json={"role": "viewer"})
    ).status_code == 404
    pending_id = (await share(api, album, "new@example.test")).json()["share"]["id"]

    assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code == 204
    assert (await api.delete(f"/api/albums/{album}/shares/{pending_id}")).status_code == 204
    assert (await api.get(f"/api/albums/{album}/shares")).json() == []
    async with app.state.sessionmaker() as db:
        assert list(await db.scalars(select(Invite))) == []  # the pending share's link is dead
        actions = set(await db.scalars(select(AuditLog.action)))
    assert "album.share.revoke" in actions and "album.share.role" in actions


# --- Recipients -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_recipient_lists_and_reads_the_shared_album_only(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    shared_photo = await add_asset(app, alice, taken=T0, thumb=b"thumb-bytes" * 10, favorite=True)
    trashed = await add_asset(app, alice, taken=T0 - timedelta(hours=1))
    private = await add_asset(app, alice, taken=T0 - timedelta(hours=2))
    album = await make_album(api, "Goa", [shared_photo, trashed])
    await api.post("/api/assets/trash", json={"assetIds": [str(trashed)]})
    other_album = await make_album(api, "Private", [private])
    await share(api, album, "bob@example.test")

    who.be("bob")
    shared = (await api.get("/api/shared-albums")).json()
    assert len(shared) == 1
    entry = shared[0]
    assert entry["id"] == album and entry["name"] == "Goa" and entry["count"] == 1
    assert entry["role"] == "viewer" and entry["ownerName"] == "Alice"
    assert entry["sharedWith"] is None and entry["sharedAt"] is not None
    assert entry["cover"]["assetId"] == str(shared_photo)
    assert (await api.get(f"/api/albums/{album}")).json()["role"] == "viewer"
    rows = (await api.get("/api/assets", params={"album": album})).json()["items"]
    assert [r["id"] for r in rows] == [str(shared_photo)]
    assert rows[0]["favorite"] is False  # the owner's favorites are not the recipient's
    assert await ids_in(api, album, favorite="true") == []
    query = await api.post("/api/assets/query", json={"albumId": album})
    assert [r["id"] for r in query.json()["items"]] == [str(shared_photo)]

    # Reads: thumbnail, original as a download, detail.
    assert (await api.get(f"/api/assets/{shared_photo}/thumb")).content == b"thumb-bytes" * 10
    original = await api.get(f"/api/assets/{shared_photo}/original", params={"download": "1"})
    assert original.status_code == 200
    assert original.headers["content-disposition"].startswith("attachment;")
    detail = (await api.get(f"/api/assets/{shared_photo}")).json()
    assert detail["row"]["favorite"] is False

    # Not readable: the trashed asset of the shared album, the owner's other assets and albums.
    for asset in (trashed, private):
        assert (await api.get(f"/api/assets/{asset}/original")).status_code == 404
        assert (await api.get(f"/api/assets/{asset}/thumb")).status_code == 404
        assert (await api.get(f"/api/assets/{asset}")).status_code == 404
    assert (await api.get(f"/api/albums/{other_album}")).status_code == 404
    assert (await api.get("/api/assets", params={"album": other_album})).status_code == 404
    # The recipient's own library listing does not include the owner's library.
    assert (await api.get("/api/assets")).json()["items"] == []
    assert (await api.get("/api/albums")).json() == []
    assert (await api.get("/api/changes", params={"since": 0})).json()["assets"] == []
    # Favorites stay per user: the owner's asset cannot be favorited by a recipient.
    assert (await api.put(f"/api/assets/{shared_photo}/favorite")).status_code == 404
    # Trash is the owner's.
    trash = await api.post("/api/assets/trash", json={"assetIds": [str(shared_photo)]})
    assert trash.json() == {"count": 0}
    # Viewers cannot change membership.
    mine = await add_asset(app, who.library("bob"))
    add = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(mine)]})
    assert add.status_code == 403 and code(add) == "read_only"
    remove = await api.post(
        f"/api/albums/{album}/assets/remove", json={"assetIds": [str(shared_photo)]}
    )
    assert code(remove) == "read_only"

    # Someone the album is not shared with sees nothing.
    who.be("carol")
    assert (await api.get("/api/shared-albums")).json() == []
    assert (await api.get(f"/api/albums/{album}")).status_code == 404
    assert (await api.get(f"/api/assets/{shared_photo}/original")).status_code == 404


@pytest.mark.anyio
async def test_revoke_is_effective_at_once(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    photo = await add_asset(app, who.library("alice"), taken=T0, thumb=b"t" * 300)
    album = await make_album(api, "Goa", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    who.be("bob")
    assert (await api.get(f"/api/assets/{photo}/original")).status_code == 200
    who.be("alice")
    assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code == 204
    who.be("bob")
    for path in (f"/api/assets/{photo}/original", f"/api/assets/{photo}/thumb"):
        assert (await api.get(path)).status_code == 404
    assert (await api.get(f"/api/albums/{album}")).status_code == 404
    assert (await api.get("/api/assets", params={"album": album})).status_code == 404
    assert (await api.get("/api/shared-albums")).json() == []


@pytest.mark.anyio
async def test_a_cached_thumbnail_is_not_served_after_revoke(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    """The ciphertext cache sits below the access check: a revoked recipient gets 404 even
    though the thumbnail is still in the cache."""
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    photo = await add_asset(app, who.library("alice"), taken=T0)
    await add_object(app, who.library("alice"), photo, "thumb_s", b"RIFF" + bytes(range(256)) * 8)
    album = await make_album(api, "Goa", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    who.be("bob")
    version = (await api.get(f"/api/assets/{photo}")).json()["variants"]["thumb_s"]["version"]
    for _ in range(2):
        r = await api.get(f"/api/assets/{photo}/thumb_s", params={"v": version})
        assert r.status_code == 200
    assert cache.stats.hits >= 1
    who.be("alice")
    await api.delete(f"/api/albums/{album}/shares/{share_id}")
    who.be("bob")
    r = await api.get(f"/api/assets/{photo}/thumb_s", params={"v": version})
    assert r.status_code == 404 and code(r) == "not_found"


@pytest.mark.anyio
async def test_raw_jpeg_pair_shows_once_and_both_originals_are_readable(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    alice = who.library("alice")
    jpeg = await add_asset(app, alice, taken=T0, file_name="IMG_1.JPG")
    raw = await add_asset(
        app, alice, taken=T0, file_name="IMG_1.CR3", mime="image/x-canon-cr3", is_raw=True
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == jpeg).values(paired_with=raw))
        await db.execute(update(Asset).where(Asset.id == raw).values(paired_with=jpeg))
        await db.commit()
    album = await make_album(api, "Pairs", [jpeg])
    await share(api, album, "bob@example.test")
    who.be("bob")
    rows = (await api.get("/api/assets", params={"album": album})).json()["items"]
    assert [r["id"] for r in rows] == [str(jpeg)]
    assert rows[0]["pair"]["id"] == str(raw)
    assert (await api.get(f"/api/albums/{album}")).json()["count"] == 1
    for asset in (jpeg, raw):
        r = await api.get(f"/api/assets/{asset}/original", params={"download": "1"})
        assert r.status_code == 200


@pytest.mark.anyio
async def test_contributors_add_and_remove_their_own_assets(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    owner_photo = await add_asset(app, who.library("alice"), taken=T0)
    album = await make_album(api, "Trip", [owner_photo])
    await share(api, album, "bob@example.test", "contributor")
    await share(api, album, "carol@example.test", "viewer")

    who.be("bob")
    bobs = await add_asset(app, who.library("bob"), taken=T0 + timedelta(hours=1))
    not_bobs = await add_asset(app, who.library("carol"), taken=T0)
    assert (
        await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(not_bobs)]})
    ).status_code == 404
    added = await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
    assert added.status_code == 200 and added.json() == {"count": 1}
    assert await ids_in(api, album) == [str(bobs), str(owner_photo)]
    async with app.state.sessionmaker() as db:
        row = (await db.scalars(select(AlbumAsset).where(AlbumAsset.asset_id == bobs))).one()
        assert row.library_id == who.library("alice")  # the album's library
        asset = (await db.scalars(select(Asset).where(Asset.id == bobs))).one()
        assert asset.library_id == who.library("bob")  # the asset stays in Bob's library
    # Bob cannot take the owner's photo out.
    removed = await api.post(
        f"/api/albums/{album}/assets/remove", json={"assetIds": [str(owner_photo)]}
    )
    assert removed.json() == {"count": 0}

    # The owner and the other recipient see and read Bob's photo.
    for name in ("alice", "carol"):
        who.be(name)
        assert await ids_in(api, album) == [str(bobs), str(owner_photo)]
        assert (await api.get(f"/api/assets/{bobs}/original")).status_code == 200
    who.be("alice")
    assert (await api.get(f"/api/albums/{album}")).json()["count"] == 2
    # ... but not the rest of Bob's library.
    other_bob = await add_asset(app, who.library("bob"))
    assert (await api.get(f"/api/assets/{other_bob}/original")).status_code == 404

    # Bob removes his own photo, adds it again; revoking takes his contributions out.
    who.be("bob")
    assert (
        await api.post(f"/api/albums/{album}/assets/remove", json={"assetIds": [str(bobs)]})
    ).json() == {"count": 1}
    await api.post(f"/api/albums/{album}/assets", json={"assetIds": [str(bobs)]})
    who.be("alice")
    shares = (await api.get(f"/api/albums/{album}/shares")).json()
    bob_share = next(s for s in shares if s["email"] == "bob@example.test")
    await api.delete(f"/api/albums/{album}/shares/{bob_share['id']}")
    assert await ids_in(api, album) == [str(owner_photo)]
    who.be("carol")
    assert (await api.get(f"/api/assets/{bobs}/original")).status_code == 404
    who.be("bob")
    assert (await api.get(f"/api/assets/{bobs}/original")).status_code == 200  # still his


@pytest.mark.anyio
async def test_recipient_can_leave(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    album = await make_album(api, "Goa", [])
    await share(api, album, "bob@example.test")
    who.be("bob")
    assert (await api.delete(f"/api/shared-albums/{album}")).status_code == 204
    assert (await api.get("/api/shared-albums")).json() == []
    assert (await api.delete(f"/api/shared-albums/{album}")).status_code == 404


@pytest.mark.anyio
async def test_deleting_the_album_ends_its_shares(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    await share(api, album, "bob@example.test")
    assert (await api.delete(f"/api/albums/{album}")).status_code == 204
    async with app.state.sessionmaker() as db:
        assert list(await db.scalars(select(AlbumShare))) == []


# --- Mail -------------------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(
    "settings_overrides",
    [{"smtp_host": "smtp.example.test", "smtp_from": "photos@example.test"}],
)
async def test_mail_is_queued_as_a_job_when_smtp_is_configured(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    album = await make_album(api, "Goa", [])
    r = await share(api, album, "newcomer@example.test")
    assert r.json()["emailSent"] is True
    token = r.json()["inviteUrl"].split("#", 1)[1]
    async with app.state.sessionmaker() as db:
        job = (await db.scalars(select(Job).where(Job.stage == "share-email"))).one()
        assert job.payload == {"share_id": r.json()["share"]["id"], "invite_token": token}
        assert job.max_attempts == 3


@pytest.mark.anyio
async def test_no_mail_without_smtp(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    album = await make_album(api, "Goa", [])
    assert (await share(api, album, "bob@example.test")).json()["emailSent"] is False
    async with app.state.sessionmaker() as db:
        assert list(await db.scalars(select(Job).where(Job.stage == "share-email"))) == []


@pytest.mark.anyio
async def test_an_unaccepted_invite_token_reads_nothing(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """Everyone needs an account: the invite link only creates one. Before sign-up and sign-in
    the token opens no album, thumbnail, original or download, in any place a token could go."""
    photo = await add_asset(app, who.library("alice"), taken=T0, thumb=b"t" * 300)
    album = await make_album(api, "Goa", [photo])
    token = (await share(api, album, "newcomer@example.test")).json()["inviteUrl"].split("#")[1]
    paths: list[tuple[str, dict[str, str]]] = [
        (f"/api/assets/{photo}/thumb", {}),
        (f"/api/assets/{photo}/original", {}),
        (f"/api/assets/{photo}", {}),
        (f"/api/albums/{album}", {}),
        ("/api/assets", {"album": album}),
        ("/api/shared-albums", {}),
        (f"/api/downloads/{token}", {}),
    ]
    carriers: list[dict[str, Any]] = [
        {"params": {"token": token, "invite": token}},
        {"headers": {"Authorization": f"Bearer {token}"}},
        {"headers": {"Cookie": f"{cookie_name(True)}={token}; {cookie_name(False)}={token}"}},
    ]

    async def get(path: str, params: dict[str, str], carrier: dict[str, Any]) -> httpx.Response:
        merged = {**params, **carrier.get("params", {})}
        return await api.get(path, params=merged, headers=carrier.get("headers"))

    # A signed-in user who is not the recipient gets nothing from holding the token.
    who.be("carol")
    for path, params in paths:
        for carrier in carriers:
            r = await get(path, params, carrier)
            assert r.status_code in (200, 404), (path, r.status_code)
            if r.status_code == 200:
                assert path == "/api/shared-albums" and r.json() == []
    r = await api.post("/api/downloads", json={"albumId": album}, params={"token": token})
    assert r.status_code == 404

    # Without a session (the invitee before signing up) every route is 401.
    app.dependency_overrides.pop(current_principal)
    for path, params in paths:
        for carrier in carriers:
            r = await get(path, params, carrier)
            assert r.status_code == 401, (path, r.status_code)
    r = await api.post("/api/downloads", json={"albumId": album}, params={"token": token})
    assert r.status_code == 401
    async with app.state.sessionmaker() as db:
        pending = (await db.scalars(select(AlbumShare))).one()
        assert pending.user_id is None and pending.accepted_at is None
