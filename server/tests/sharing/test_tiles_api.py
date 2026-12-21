"""Deep-zoom delivery against Postgres (OP-039): the manifest and tiles of a pack, the cache
headers, the access rules (owner, shared-album recipient, a revoked recipient, strangers, the
trash), the ciphertext cache's tile windows, and a purge removing the pack.

Needs a database (skipped without one, required in CI). The packs here are made directly (tile
bytes are filler): making real ones is ``tests/media/test_tiles_job.py``.
"""

import uuid
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sharekit import Who, add_asset, code, make_album, share
from sqlalchemy import func, select, update

from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore, window_key
from openphotos.db.models import Asset, AssetTile, StoredObject
from openphotos.ids import uuid7
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import purge
from openphotos.media.pyramid import Pyramid, encode_offsets
from openphotos.storage import ciphertext_cache
from openphotos.storage.ciphertext_cache import CiphertextCache

pytestmark = pytest.mark.anyio
W, H = 1500, 1000  # 9 tiles: levels 9 (1), 10 (2 x 1), 11 (3 x 2)
T0 = datetime(2026, 6, 1, 12, 0)


def tile_bytes(i: int) -> bytes:
    """Distinct filler, about 600 KB in all: over the cache's 512 KiB per object, so the pack is
    cached as tile windows, as a real one would be. Tile 0 starts at chunk 0 (its window includes
    the header); tile 4 is 70,000 bytes."""
    size = 70_000 if i == 4 else 60_000 + 997 * i
    return bytes([i]) * 12 + bytes((i * 7 + j) % 251 for j in range(size - 12))


TILES = [tile_bytes(i) for i in range(Pyramid(W, H).count)]


async def add_pack(
    app: FastAPI, library_id: uuid.UUID, asset_id: uuid.UUID, tiles: list[bytes] = TILES
) -> uuid.UUID:
    object_id = uuid7()
    key = f"d/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library_id)
        body = b"".join(tiles)
        written = await EncryptedStore(app.state.store).put(
            key, body, kek=kek, role=Role.TILES, object_id=object_id
        )
        db.add(
            StoredObject(
                id=object_id,
                library_id=library_id,
                asset_id=asset_id,
                role="tiles",
                key=key,
                bytes=written.ciphertext_bytes,
                crypto_header=written.header,
                plaintext_bytes=written.plaintext_bytes,
                library_key_version=kek.version,
                format_version=1,
            )
        )
        await db.flush()
        db.add(
            AssetTile(
                asset_id=asset_id,
                library_id=library_id,
                object_id=object_id,
                width=W,
                height=H,
                tile_size=512,
                overlap=1,
                format="webp",
                source="image",
                offsets=encode_offsets([len(t) for t in tiles]),
                version="test",
            )
        )
        await db.commit()
    return object_id


async def big_photo(app: FastAPI, who: Who, name: str = "alice") -> uuid.UUID:
    lib = who.library(name)
    photo = await add_asset(app, lib, taken=T0, width=W, height=H)
    await add_pack(app, lib, photo)
    return photo


async def test_the_owner_gets_the_manifest_and_every_tile(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await big_photo(app, who)
    detail = (await api.get(f"/api/assets/{photo}")).json()
    version = detail["variants"]["tiles"]["version"]
    rows = (await api.get("/api/assets")).json()["items"]
    assert [r["variants"]["tiles"] for r in rows if r["id"] == str(photo)] == [version]

    r = await api.get(f"/api/assets/{photo}/tiles/manifest", params={"v": version})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
    manifest = r.json()
    assert manifest["width"] == W and manifest["height"] == H
    assert (manifest["tileSize"], manifest["overlap"], manifest["format"]) == (512, 1, "webp")
    assert (manifest["minLevel"], manifest["maxLevel"], manifest["tileCount"]) == (9, 11, 9)
    assert manifest["levels"][-1] == {
        "level": 11,
        "width": W,
        "height": H,
        "columns": 3,
        "rows": 2,
    }
    assert manifest["version"] == version and manifest["source"] == "image"
    assert manifest["tileUrl"] == f"/api/assets/{photo}/tiles/{{level}}/{{x}}_{{y}}?v={version}"

    for i, (level, x, y) in enumerate(Pyramid(W, H).tiles()):
        r = await api.get(f"/api/assets/{photo}/tiles/{level}/{x}_{y}", params={"v": version})
        assert r.status_code == 200, (level, x, y)
        assert r.content == TILES[i]
        assert r.headers["content-type"] == "image/webp"
        assert r.headers["content-length"] == str(len(TILES[i]))
        assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
        assert r.headers["x-content-type-options"] == "nosniff"
    r = await api.get(f"/api/assets/{photo}/tiles/11/2_1.webp")
    assert r.content == TILES[-1]
    assert r.headers["cache-control"] == "private, no-cache"  # no or old ?v=


async def test_validators_head_and_bad_addresses(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    photo = await big_photo(app, who)
    base = f"/api/assets/{photo}/tiles"
    r = await api.get(f"{base}/10/1_0")
    etag = r.headers["etag"]
    r = await api.get(f"{base}/10/1_0", headers={"If-None-Match": etag})
    assert r.status_code == 304 and r.content == b""
    assert r.headers["etag"] == etag
    assert (await api.get(f"{base}/10/0_0", headers={"If-None-Match": etag})).status_code == 200
    r = await api.head(f"{base}/11/0_0")
    assert r.status_code == 200 and r.content == b""
    assert r.headers["content-length"] == str(len(TILES[3]))
    m = await api.get(f"{base}/manifest")
    assert m.headers["cache-control"] == "private, no-cache"
    again = await api.get(f"{base}/manifest", headers={"If-None-Match": m.headers["etag"]})
    assert again.status_code == 304
    for path in (
        "12/0_0",  # above the top level
        "8/0_0",  # below the one-tile level
        "11/3_0",  # past the right edge
        "11/0_2",  # past the bottom
        "11/a_0",
        "11/0_0.jpeg",  # the pack is WebP
        "11/0-0",
        "x/0_0",
        "-1/0_0",
    ):
        r = await api.get(f"{base}/{path}")
        assert r.status_code == 404 and code(r) == "not_found", path


async def test_no_pyramid_strangers_and_the_trash_get_404(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    small = await add_asset(app, who.library(), taken=T0)
    photo = await big_photo(app, who)
    assert "tiles" not in (await api.get(f"/api/assets/{small}")).json()["variants"]
    assert (await api.get(f"/api/assets/{small}/tiles/manifest")).status_code == 404
    assert (await api.get(f"/api/assets/{small}/tiles/9/0_0")).status_code == 404
    assert (await api.get(f"/api/assets/{photo}/tiles")).status_code == 404  # not a variant
    who.be("bob")
    for path in (f"/api/assets/{photo}/tiles/manifest", f"/api/assets/{photo}/tiles/9/0_0"):
        r = await api.get(path)
        assert r.status_code == 404 and code(r) == "not_found"
    # In the trash: the owner still sees it (the trash view), a recipient no longer does, as for
    # every other variant (``media.access.readable_asset``).
    who.be("alice")
    album = await make_album(api, "Trip", [photo])
    await share(api, album, "bob@example.test")
    who.be("bob")
    assert (await api.get(f"/api/assets/{photo}/tiles/9/0_0")).status_code == 200
    async with app.state.sessionmaker() as db:
        await db.execute(update(Asset).where(Asset.id == photo).values(trashed_at=func.now()))
        await db.commit()
    for path in (f"/api/assets/{photo}/tiles/manifest", f"/api/assets/{photo}/tiles/9/0_0"):
        assert (await api.get(path)).status_code == 404
    who.be("alice")
    assert (await api.get(f"/api/assets/{photo}/tiles/9/0_0")).status_code == 200


async def test_a_recipient_reads_tiles_until_the_share_is_revoked(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    """The cache sits below the access check: a revoked recipient gets 404 for a tile that is
    still cached."""
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    photo = await big_photo(app, who)
    album = await make_album(api, "Panoramas", [photo])
    share_id = (await share(api, album, "bob@example.test")).json()["share"]["id"]
    who.be("bob")
    version = (await api.get(f"/api/assets/{photo}")).json()["variants"]["tiles"]["version"]
    manifest = await api.get(f"/api/assets/{photo}/tiles/manifest", params={"v": version})
    assert manifest.status_code == 200
    tile = f"/api/assets/{photo}/tiles/11/1_0"
    for _ in range(2):
        r = await api.get(tile, params={"v": version})
        assert r.status_code == 200 and r.content == TILES[4]
    assert cache.stats.hits >= 1
    who.be("alice")
    assert (await api.delete(f"/api/albums/{album}/shares/{share_id}")).status_code == 204
    who.be("bob")
    for path in (tile, f"/api/assets/{photo}/tiles/manifest"):
        r = await api.get(path, params={"v": version})
        assert r.status_code == 404 and code(r) == "not_found"


async def test_tiles_are_cached_as_windows_and_work_without_the_cache(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    photo = await big_photo(app, who)
    base = f"/api/assets/{photo}/tiles"
    assert (await api.get(f"{base}/11/1_0")).content == TILES[4]  # no cache configured
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    async with app.state.sessionmaker() as db:
        stored = (
            await db.execute(select(StoredObject).where(StoredObject.role == "tiles"))
        ).scalar_one()
        names = await purge.tile_window_keys(db, [photo])
    assert len(names) == len(TILES)
    assert stored.key not in cache
    for _ in range(2):
        for level, x, y in Pyramid(W, H).tiles():
            assert (await api.get(f"{base}/{level}/{x}_{y}")).status_code == 200
    assert cache.stats.hits >= len(TILES)
    assert all(name in cache for name in names)  # the purge's names are the cache's names
    assert stored.key not in cache  # the pack itself is never cached whole
    log2 = bytes(stored.crypto_header)[6]
    start = sum(len(t) for t in TILES[:4])
    assert names[4] == window_key(
        stored.key, start, start + 70_000 - 1, stored.plaintext_bytes, log2
    )


async def test_a_damaged_cached_window_is_read_again(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    photo = await big_photo(app, who)
    tile = f"/api/assets/{photo}/tiles/11/1_0"
    assert (await api.get(tile)).content == TILES[4]
    async with app.state.sessionmaker() as db:
        name = (await purge.tile_window_keys(db, [photo]))[4]
    assert name in cache
    path = cache._path(ciphertext_cache._name(name))  # pyright: ignore[reportPrivateUsage]
    data = bytearray(path.read_bytes())
    data[-5] ^= 0xFF  # inside the last chunk's tag
    path.write_bytes(bytes(data))
    r = await api.get(tile)
    assert r.status_code == 200 and r.content == TILES[4]


async def test_a_purge_deletes_the_pack_its_index_and_its_cached_tiles(
    app: FastAPI, who: Who, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    lib = who.library()
    cache = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    app.state.ciphertext_cache = cache
    photo = await big_photo(app, who)
    keep = await big_photo(app, who)
    for asset in (photo, keep):
        for level, x, y in Pyramid(W, H).tiles():
            assert (await api.get(f"/api/assets/{asset}/tiles/{level}/{x}_{y}")).status_code == 200
    async with app.state.sessionmaker() as db:
        doomed_windows = await purge.tile_window_keys(db, [photo])
        kept_windows = await purge.tile_window_keys(db, [keep])
        pack_key = await db.scalar(
            select(StoredObject.key).where(
                StoredObject.asset_id == photo, StoredObject.role == "tiles"
            )
        )
        await db.execute(
            update(Asset)
            .where(Asset.id == photo)
            .values(trashed_at=func.now(), purge_requested_at=func.now())
        )
        await db.commit()
    assert pack_key is not None and await app.state.store.head(pack_key) is not None
    async with app.state.sessionmaker() as db:
        result = await purge.purge_batch(db, app.state.store, lib, cache_dir=tmp_path / "cache")
    assert result.assets == 1
    assert await app.state.store.head(pack_key) is None
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(AssetTile)) == 1
        assert await db.scalar(select(AssetTile.asset_id)) == keep
    reopened = CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)
    assert not any(n in reopened for n in doomed_windows)
    assert all(n in reopened for n in kept_windows)
    assert (await api.get(f"/api/assets/{keep}/tiles/9/0_0")).status_code == 200


async def test_trash_empty_names_tile_windows_for_the_api_cache(app: FastAPI, who: Who) -> None:
    photo = await big_photo(app, who)
    async with app.state.sessionmaker() as db:
        keys = await purge.derivative_keys(db, who.library(), [photo])
        windows = await purge.tile_window_keys(db, [photo])
    assert set(windows) <= set(keys) and len(windows) == len(TILES)
    assert any(k.startswith("d/") and "#" not in k for k in keys)  # the pack's own key too
