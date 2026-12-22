"""``/api/assets`` against Postgres (OP-029): ownership, variants, detail, and the headers over the
real routes. Needs a database (skipped without one, required in CI). The delivery rules
themselves (ranges, validators, safety headers, streaming) are tested in test_delivery.py."""

import hashlib
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import Principal, current_principal
from openphotos.config import Settings
from openphotos.crypto import MasterKey
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    AssetMetadata,
    AssetVideo,
    Camera,
    Library,
    StoredObject,
    User,
)
from openphotos.db.models import Session as AuthSession
from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage import MemoryStore
from openphotos.storage.ciphertext_cache import CiphertextCache
from openphotos.storage.types import ByteRange

CHUNK = 64 * 1024
L = 2 * CHUNK + 777
DATA = bytes((i * 31 + i // 97) % 256 for i in range(L))


@dataclass
class Who:
    user_id: uuid.UUID
    users: dict[str, tuple[uuid.UUID, uuid.UUID]] = field(default_factory=dict)

    def be(self, name: str) -> None:
        self.user_id = self.users[name][0]


@pytest.fixture
async def app(migrated_url: str) -> AsyncIterator[FastAPI]:
    application = create_app(Settings(database_url=migrated_url, log_format="console"))
    master, _kit = MasterKey.generate()
    application.state.keyring.adopt(master, uuid7(), confirmed=True)
    application.state.store = MemoryStore()
    yield application
    await application.state.storage.aclose()
    await application.state.engine.dispose()


@pytest.fixture
async def who(app: FastAPI) -> Who:
    users: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
    async with app.state.sessionmaker() as db:
        for name, role in (("alice", "owner"), ("bob", "member")):
            user = User(id=uuid7(), email=f"{name}@example.test", display_name=name, role=role)
            db.add(user)
            await db.flush()
            library = Library(id=uuid7(), owner_id=user.id, name=f"{name}'s library")
            db.add(library)
            await db.flush()
            await lifecycle.create_library_key(
                app.state.keyring, SqlKeyRepository(db), library.id, actor_id=None
            )
            users[name] = (user.id, library.id)
        await db.commit()
    state = Who(users["alice"][0], users)

    async def principal() -> Principal:
        user = User(id=state.user_id, role="member", email="x", display_name="x")
        session = AuthSession(user_id=state.user_id, created_at=datetime.now(UTC))
        return Principal(user=user, session=session)

    app.dependency_overrides[current_principal] = principal
    return state


@pytest.fixture
async def api(app: FastAPI, who: Who) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.10", 50000)),
        base_url="https://testserver",
        headers={CSRF_HEADER: "1"},
        timeout=60,
    ) as client:
        yield client


async def add_asset(
    app: FastAPI,
    library_id: uuid.UUID,
    data: bytes = DATA,
    *,
    mime: str = "image/jpeg",
    file_name: str = "IMG_0001.jpg",
    kind: str = "photo",
) -> uuid.UUID:
    asset_id = uuid7()
    async with app.state.sessionmaker() as db:
        db.add(
            Asset(
                id=asset_id,
                library_id=library_id,
                sha256=hashlib.sha256(asset_id.bytes).hexdigest(),
                file_name=file_name,
                mime=mime,
                kind=kind,
                bytes=len(data),
            )
        )
        await db.commit()
    await add_object(app, library_id, asset_id, "original", data)
    return asset_id


async def add_object(
    app: FastAPI, library_id: uuid.UUID, asset_id: uuid.UUID, role: str, data: bytes
) -> uuid.UUID:
    object_id = uuid7()
    prefix = "o" if role == "original" else "d"  # as the upload and thumb stages name them
    key = f"{prefix}/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library_id)
        written = await EncryptedStore(app.state.store).put(
            key, data, kek=kek, role=Role.from_label(role), object_id=object_id
        )
        db.add(
            StoredObject(
                id=object_id,
                library_id=library_id,
                asset_id=asset_id,
                role=role,
                key=key,
                bytes=written.ciphertext_bytes,
                crypto_header=written.header,
                plaintext_bytes=written.plaintext_bytes,
                library_key_version=kek.version,
                format_version=1,
            )
        )
        await db.commit()
    return object_id


def code(r: httpx.Response) -> str:
    return r.json()["detail"]["code"]


@pytest.mark.anyio
async def test_owner_reads_the_original(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    r = await api.get(f"/api/assets/{asset}/original")
    assert r.status_code == 200
    assert r.content == DATA
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-length"] == str(L)
    assert r.headers["cache-control"] == "private, no-cache, no-transform"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r.headers["content-disposition"].startswith("inline;")
    assert r.headers["accept-ranges"] == "bytes"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("spec", "start", "end"),
    [
        ("0-0", 0, 0),
        (f"{CHUNK - 1}-{CHUNK}", CHUNK - 1, CHUNK),
        (f"{L - 1}-", L - 1, L - 1),
        ("-500", L - 500, L - 1),
        ("1000-", 1000, L - 1),
    ],
)
async def test_ranges(
    app: FastAPI, who: Who, api: httpx.AsyncClient, spec: str, start: int, end: int
) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    r = await api.get(f"/api/assets/{asset}/original", headers={"Range": f"bytes={spec}"})
    assert r.status_code == 206
    assert r.content == DATA[start : end + 1]
    assert r.headers["content-range"] == f"bytes {start}-{end}/{L}"


@pytest.mark.anyio
async def test_unsatisfiable_range_and_if_range_and_304(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    url = f"/api/assets/{asset}/original"
    r = await api.get(url, headers={"Range": f"bytes={L}-"})
    assert r.status_code == 416
    assert r.headers["content-range"] == f"bytes */{L}"
    etag = (await api.head(url)).headers["etag"]
    full = await api.get(url, headers={"Range": "bytes=0-9", "If-Range": '"stale"'})
    assert full.status_code == 200 and full.content == DATA
    part = await api.get(url, headers={"Range": "bytes=0-9", "If-Range": etag})
    assert part.status_code == 206
    cached = await api.get(url, headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""


@pytest.mark.anyio
async def test_head_has_no_body(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    r = await api.head(f"/api/assets/{asset}/original")
    assert r.status_code == 200
    assert r.content == b""
    assert r.headers["content-length"] == str(L)


@pytest.mark.anyio
async def test_another_users_asset_is_a_404_like_a_missing_one(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    await add_object(app, who.users["alice"][1], asset, "thumb256", b"thumb")
    who.be("bob")
    missing = await api.get(f"/api/assets/{uuid.uuid4()}/original")
    for path in ("original", "thumb"):
        for method in (api.get, api.head):
            r = await method(f"/api/assets/{asset}/{path}")
            assert r.status_code == 404
    other = await api.get(f"/api/assets/{asset}/original")
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
    detail = await api.get(f"/api/assets/{asset}")
    assert detail.status_code == 404
    assert (await api.get("/api/assets/not-a-uuid/original")).status_code == 404
    who.be("alice")
    assert (await api.get(f"/api/assets/{asset}/original")).status_code == 200


@pytest.mark.anyio
async def test_unknown_variant_and_missing_variant_are_404(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    for variant in ("thumb", "preview", "video", "poster", "nope", "thumb256", "facecrop"):
        r = await api.get(f"/api/assets/{asset}/{variant}")
        assert r.status_code == 404, variant
        assert code(r) == "not_found"


@pytest.mark.anyio
async def test_unauthenticated_is_401(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    app.dependency_overrides.pop(current_principal)
    r = await api.get(f"/api/assets/{asset}/original")
    assert r.status_code == 401


@pytest.mark.anyio
async def test_derivatives_are_immutable_at_their_version_and_regeneration_changes_it(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library)
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(300)
    first = await add_object(app, library, asset, "thumb256", webp)
    await add_object(app, library, asset, "preview2048", webp + bytes(50))

    detail = (await api.get(f"/api/assets/{asset}")).json()
    assert set(detail["variants"]) == {"original", "thumb", "preview"}
    thumb = detail["variants"]["thumb"]
    assert thumb["size"] == len(webp) and thumb["mime"] == "image/webp"
    assert detail["variants"]["original"]["mime"] == "image/jpeg"
    assert detail["fileName"] == "IMG_0001.jpg"

    versioned = await api.get(f"/api/assets/{asset}/thumb", params={"v": thumb["version"]})
    assert versioned.status_code == 200 and versioned.content == webp
    assert versioned.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert versioned.headers["etag"] == thumb["etag"]
    assert versioned.headers["content-type"] == "image/webp"
    plain = await api.get(f"/api/assets/{asset}/thumb")
    assert plain.headers["cache-control"] == "private, no-cache"

    # The thumbnail job replaces the object: a new row (and a new etag) for the same role.
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(StoredObject)
            .where(StoredObject.id == first)
            .values(created_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await db.commit()
    await add_object(app, library, asset, "thumb256", webp[::-1])
    newer = await api.get(f"/api/assets/{asset}/thumb", params={"v": thumb["version"]})
    assert newer.content == webp[::-1]
    assert newer.headers["etag"] != thumb["etag"]
    assert newer.headers["cache-control"] == "private, no-cache"  # the old URL is not immutable
    assert (await api.get(f"/api/assets/{asset}")).json()["variants"]["thumb"]["etag"] == (
        newer.headers["etag"]
    )


@pytest.mark.anyio
async def test_svg_original_is_never_inline(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'
    asset = await add_asset(
        app, who.users["alice"][1], svg, mime="image/svg+xml", file_name="x.svg"
    )
    r = await api.get(f"/api/assets/{asset}/original")
    assert r.content == svg
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-type"] == "application/octet-stream"


@pytest.mark.anyio
async def test_download_flag(app: FastAPI, who: Who, api: httpx.AsyncClient) -> None:
    asset = await add_asset(app, who.users["alice"][1], file_name='we"ird\nname.jpg')
    r = await api.get(f"/api/assets/{asset}/original", params={"download": "1"})
    assert r.headers["content-disposition"].startswith("attachment;")
    assert "\n" not in r.headers["content-disposition"]


@pytest.mark.anyio
async def test_nothing_in_the_answers_names_the_bucket(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    asset = await add_asset(app, who.users["alice"][1])
    async with app.state.sessionmaker() as db:
        key = await db.scalar(select(StoredObject.key).limit(1))
    assert key is not None
    for r in (
        await api.get(f"/api/assets/{asset}"),
        await api.get(f"/api/assets/{asset}/original"),
    ):
        assert key.encode() not in r.content
        assert not any(key in v for v in r.headers.values())


async def set_proxy_status(app: FastAPI, asset_id: uuid.UUID, status: str) -> None:
    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        db.add(AssetVideo(asset_id=asset_id, library_id=asset.library_id, proxy_status=status))
        await db.commit()


@pytest.mark.anyio
async def test_video_variant_serves_the_proxy_and_poster(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library, DATA, mime="video/quicktime", kind="video")
    proxy = bytes(range(256)) * 600
    await add_object(app, library, asset, "video720", proxy)
    await add_object(app, library, asset, "poster", b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(99))
    await set_proxy_status(app, asset, "ready")

    detail = (await api.get(f"/api/assets/{asset}")).json()
    version = detail["variants"]["video"]["version"]
    r = await api.get(f"/api/assets/{asset}/video", params={"v": version})
    assert r.status_code == 200 and r.content == proxy  # the proxy, not the original
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["cache-control"] == "private, max-age=86400"
    part = await api.get(f"/api/assets/{asset}/video", headers={"Range": "bytes=1000-1999"})
    assert part.status_code == 206 and part.content == proxy[1000:2000]
    poster = await api.get(f"/api/assets/{asset}/poster")
    assert poster.status_code == 200 and poster.headers["content-type"] == "image/webp"
    detail = (await api.get(f"/api/assets/{asset}")).json()
    assert set(detail["variants"]) == {"original", "video", "poster"}
    assert detail["variants"]["video"]["size"] == len(proxy)
    assert detail["variants"]["video"]["mime"] == "video/mp4"


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["direct", "off", "skipped"])
async def test_video_variant_is_the_original_when_there_is_no_proxy(
    app: FastAPI, who: Who, api: httpx.AsyncClient, status: str
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library, DATA, mime="video/mp4", file_name="a.mp4", kind="video")
    await set_proxy_status(app, asset, status)

    detail = (await api.get(f"/api/assets/{asset}")).json()
    r = await api.get(
        f"/api/assets/{asset}/video", params={"v": detail["variants"]["video"]["version"]}
    )
    assert r.status_code == 200 and r.content == DATA
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["cache-control"] == "private, max-age=86400"  # cached like a proxy
    part = await api.get(f"/api/assets/{asset}/video", headers={"Range": f"bytes={L - 10}-"})
    assert part.status_code == 206 and part.content == DATA[-10:]
    assert part.headers["content-range"] == f"bytes {L - 10}-{L - 1}/{L}"
    original = await api.get(f"/api/assets/{asset}/original")
    assert r.headers["etag"] == original.headers["etag"]
    detail = (await api.get(f"/api/assets/{asset}")).json()
    assert detail["variants"]["video"]["size"] == L
    assert detail["variants"]["video"]["mime"] == "video/mp4"


@pytest.mark.anyio
@pytest.mark.parametrize("status", [None, "pending", "failed"])
async def test_video_variant_is_404_until_there_is_something_to_play(
    app: FastAPI, who: Who, api: httpx.AsyncClient, status: str | None
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library, DATA, mime="video/mp4", file_name="a.mp4", kind="video")
    if status is not None:
        await set_proxy_status(app, asset, status)
    assert (await api.get(f"/api/assets/{asset}/video")).status_code == 404
    assert "video" not in (await api.get(f"/api/assets/{asset}")).json()["variants"]


@pytest.mark.anyio
async def test_a_proxy_wins_over_a_stale_direct_status_and_photos_never_fall_back(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library, DATA, mime="video/mp4", file_name="a.mp4", kind="video")
    await add_object(app, library, asset, "video720", b"proxy" * 100)
    await set_proxy_status(app, asset, "pending")  # a rerun is making a new one
    assert (await api.get(f"/api/assets/{asset}/video")).content == b"proxy" * 100

    photo = await add_asset(app, library)
    assert (await api.get(f"/api/assets/{photo}/video")).status_code == 404


class CountingStore(MemoryStore):
    """A MemoryStore that counts the reads of every key."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: Counter[str] = Counter()

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        self.reads[key] += 1
        return await super().get(key, byte_range=byte_range)


async def set_size(app: FastAPI, asset: uuid.UUID, width: int, height: int) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == asset).values(width=width, height=height))
        await db.commit()


@pytest.mark.anyio
async def test_detail_lists_the_thumbnails_with_their_sizes_for_srcset(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    library = who.users["alice"][1]
    asset = await add_asset(app, library)
    assert (await api.get(f"/api/assets/{asset}")).json()["thumbs"] == []  # nothing made yet
    await set_size(app, asset, 6000, 4000)
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(300)
    await add_object(app, library, asset, "thumb256", webp)
    detail = (await api.get(f"/api/assets/{asset}")).json()
    assert [t["variant"] for t in detail["thumbs"]] == ["thumb"]  # a library not regenerated yet

    await add_object(app, library, asset, "thumb_m", webp + b"m")
    await add_object(app, library, asset, "thumb_s", webp + b"s")
    detail = (await api.get(f"/api/assets/{asset}")).json()
    assert set(detail["variants"]) == {"original", "thumb", "thumb_s", "thumb_m"}
    assert [(t["variant"], t["width"], t["height"]) for t in detail["thumbs"]] == [
        ("thumb", 256, 171),
        ("thumb_s", 300, 200),
        ("thumb_m", 600, 400),
    ]
    for entry in detail["thumbs"]:
        assert entry["version"] == detail["variants"][entry["variant"]]["version"]
        assert entry["url"] == f"/api/assets/{asset}/{entry['variant']}?v={entry['version']}"
        reply = await api.get(entry["url"])
        assert reply.status_code == 200 and reply.headers["content-type"] == "image/webp"
        assert reply.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert reply.headers["etag"] == f'"{entry["version"]}"'
    assert (await api.get(f"/api/assets/{asset}/thumb_s")).headers["cache-control"] == (
        "private, no-cache"
    )


@pytest.mark.anyio
async def test_small_derivatives_come_through_the_ciphertext_cache_and_originals_never_do(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = CountingStore()
    app.state.store = store
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    library = who.users["alice"][1]
    asset = await add_asset(app, library)
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(range(256)) * 50
    await add_object(app, library, asset, "thumb_s", webp)
    stored = (await api.get(f"/api/assets/{asset}")).json()["variants"]

    for _ in range(4):
        reply = await api.get(
            f"/api/assets/{asset}/thumb_s", params={"v": stored["thumb_s"]["version"]}
        )
        assert reply.status_code == 200 and reply.content == webp
        original = await api.get(f"/api/assets/{asset}/original")
        assert original.status_code == 200 and original.content == DATA
    by_role = {key[0]: n for key, n in Counter(k[:1] for k in store.reads.elements()).items()}
    assert by_role == {"d": 1, "o": 4}  # the thumbnail once, the original every time
    assert cache.stats.entries == 1 and cache.stats.hits == 3
    for path in cache.directory.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            assert raw[:4] == b"OPHE" and b"WEBP" not in raw  # ciphertext, as in the bucket


@pytest.mark.anyio
async def test_the_cache_is_off_by_default(app: FastAPI) -> None:
    assert app.state.ciphertext_cache is None


@pytest.mark.anyio
async def test_detail_carries_the_info_panel_metadata_and_own_albums(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    """OP-039: camera, lens, exposure and location for the viewer's info panel, and the albums
    of the reader's own library that hold the photo."""
    library_id = who.users["alice"][1]
    asset = await add_asset(app, library_id)
    bare = (await api.get(f"/api/assets/{asset}")).json()
    assert bare["metadata"]["cameraMake"] is None
    assert bare["metadata"]["latitude"] is None
    assert bare["albums"] == []

    async with app.state.sessionmaker() as db:
        camera = Camera(id=uuid7(), library_id=library_id, make="Nikon", model="Z 8", lens="")
        db.add(camera)
        await db.flush()
        await db.execute(
            update(Asset)
            .where(Asset.id == asset)
            .values(camera_id=camera.id, gps_lat=48.8584, gps_lon=2.2945, gps_alt=35.0)
        )
        db.add(
            AssetMetadata(
                asset_id=asset,
                library_id=library_id,
                raw={},
                parser_version="test",
                lens="NIKKOR Z 24-70mm f/2.8 S",
                exposure_time_s=1 / 250,
                f_number=2.8,
                iso=400,
                focal_length_mm=50.0,
                focal_length_35mm=50.0,
            )
        )
        album = Album(id=uuid7(), library_id=library_id, name="Paris")
        db.add(album)
        await db.flush()
        db.add(AlbumAsset(album_id=album.id, asset_id=asset, library_id=library_id))
        await db.commit()

    detail = (await api.get(f"/api/assets/{asset}")).json()
    meta = detail["metadata"]
    assert (meta["cameraMake"], meta["cameraModel"]) == ("Nikon", "Z 8")
    assert meta["lens"] == "NIKKOR Z 24-70mm f/2.8 S"
    assert meta["exposureTimeS"] == pytest.approx(0.004)
    assert (meta["fNumber"], meta["iso"], meta["focalLengthMm"]) == (2.8, 400, 50.0)
    assert meta["focalLength35mm"] == 50.0
    assert (meta["latitude"], meta["longitude"], meta["altitude"]) == (48.8584, 2.2945, 35.0)
    assert detail["albums"] == [{"id": str(album.id), "name": "Paris"}]
