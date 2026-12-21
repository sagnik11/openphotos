"""Delivery through the ciphertext cache: identical answers, one bucket read per thumbnail, no
cache for originals and large files, and what it saves (bucket reads and latency)."""

import asyncio
import time
from pathlib import Path

import pytest
from deliverykit import World, call

from openphotos.storage.ciphertext_cache import CiphertextCache

pytestmark = pytest.mark.anyio

THUMB = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes((i * 13) % 256 for i in range(14_000))
PREVIEW = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes((i * 29) % 256 for i in range(300_000))
ORIGINAL = b"\xff\xd8\xff\xe0" + bytes((i * 7) % 256 for i in range(90_000))


@pytest.fixture
def cache(tmp_path: Path) -> CiphertextCache:
    return CiphertextCache(tmp_path / "cache", max_bytes=50 * 1024 * 1024)


@pytest.fixture
async def world(cache: CiphertextCache) -> World:
    w = World(cache=cache)
    await w.add("s", THUMB, variant="thumb_s", mime="image/webp")
    await w.add("m", THUMB[::-1], variant="thumb_m", mime="image/webp")
    await w.add("preview", PREVIEW, variant="preview", mime="image/webp")
    await w.add("img", ORIGINAL)
    return w


def uncached(world: World) -> World:
    """The same objects and targets, served without a cache."""
    twin = World(store=world.store, targets=world.targets, plain=world.plain)
    return twin


# --- Same answers -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"range": "bytes=0-99"}, 206),
        ({"range": "bytes=5000-"}, 206),
        ({"range": "bytes=-300"}, 206),
        ({"range": "bytes=100000-200000"}, 416),
    ],
)
async def test_bytes_and_headers_are_identical_with_and_without_the_cache(
    world: World, headers: dict[str, str], status: int
) -> None:
    plain = uncached(world)
    version = world.targets["s"].version
    direct = await call(plain.app(), "/m/s", headers=headers, query=f"v={version}")
    first = await call(world.app(), "/m/s", headers=headers, query=f"v={version}")  # miss
    second = await call(world.app(), "/m/s", headers=headers, query=f"v={version}")  # hit
    assert direct.status == first.status == second.status == status
    assert direct.body == first.body == second.body
    assert direct.headers == first.headers == second.headers
    if status == 200:
        assert second.body == THUMB


async def test_the_whole_thumbnail_is_the_plaintext_on_a_hit(world: World) -> None:
    await call(world.app(), "/m/m")
    hit = await call(world.app(), "/m/m")
    assert hit.status == 200 and hit.body == THUMB[::-1]
    assert hit.headers["content-type"] == "image/webp"
    assert hit.headers["cache-control"] == "private, no-cache"  # no ?v=


async def test_conditional_and_head_requests_do_not_touch_the_bucket_or_the_cache(
    world: World, cache: CiphertextCache
) -> None:
    etag = world.targets["s"].etag
    not_modified = await call(world.app(), "/m/s", headers={"if-none-match": etag})
    head = await call(world.app(), "/m/s", method="HEAD")
    assert not_modified.status == 304 and head.status == 200 and head.body == b""
    assert world.store.opened == 0 and cache.stats.fetches == 0


# --- Bucket reads -----------------------------------------------------------------------------


async def test_a_thumbnail_is_read_from_the_bucket_once(
    world: World, cache: CiphertextCache
) -> None:
    for _ in range(5):
        reply = await call(world.app(), "/m/s")
        assert reply.status == 200 and reply.body == THUMB
    assert world.store.opened == 1 and cache.stats.hits == 4
    assert world.store.range_gets == 0  # the cache reads whole objects, never a range


async def test_ranges_of_a_cached_thumbnail_cost_no_bucket_read(
    world: World, cache: CiphertextCache
) -> None:
    await call(world.app(), "/m/s")
    for spec in ("bytes=0-0", "bytes=70000-70001", "bytes=-5"):
        reply = await call(world.app(), "/m/s", headers={"range": spec})
        assert reply.status in (206, 416)
    assert world.store.opened == 1


async def test_fifty_simultaneous_requests_for_one_thumbnail_do_one_bucket_get(
    world: World, cache: CiphertextCache
) -> None:
    world.store.delay = 0.05
    replies = await asyncio.gather(*(call(world.app(), "/m/s") for _ in range(50)))
    assert all(r.status == 200 and r.body == THUMB for r in replies)
    assert world.store.opened == 1
    assert cache.stats.fetches == 1 and cache.stats.waits == 49


async def test_originals_never_enter_the_cache(world: World, cache: CiphertextCache) -> None:
    for _ in range(3):
        assert (await call(world.app(), "/m/img")).body == ORIGINAL
    assert world.store.opened == 3  # every request goes to the bucket
    assert cache.stats.entries == 0
    assert not [p for p in cache.directory.rglob("*") if p.is_file()]


async def test_a_derivative_over_the_size_limit_is_not_cached(world: World, tmp_path: Path) -> None:
    small = CiphertextCache(tmp_path / "small", max_bytes=10**7, max_object_bytes=64 * 1024)
    w = World(store=world.store, targets=world.targets, plain=world.plain, cache=small)
    for _ in range(2):
        assert (await call(w.app(), "/m/preview")).body == PREVIEW  # 300 KB ciphertext
        assert (await call(w.app(), "/m/s")).body == THUMB
    assert small.stats.entries == 1  # the thumbnail
    assert world.store.opened == 3  # preview twice, thumbnail once


# --- Damage -----------------------------------------------------------------------------------


async def test_a_damaged_cached_file_is_replaced_from_the_bucket(
    world: World, cache: CiphertextCache
) -> None:
    await call(world.app(), "/m/s")
    (path,) = [p for p in cache.directory.rglob("*") if p.is_file()]
    raw = bytearray(path.read_bytes())
    raw[200] ^= 0xFF  # a flipped bit in the first chunk
    path.write_bytes(bytes(raw))
    reply = await call(world.app(), "/m/s")
    assert reply.status == 200 and reply.body == THUMB
    assert world.store.opened == 2  # the retry read the bucket
    healed = await call(world.app(), "/m/s")
    assert healed.body == THUMB and world.store.opened == 2
    assert path.read_bytes() != bytes(raw)


async def test_a_damaged_bucket_object_is_an_integrity_error_and_is_not_kept_broken(
    world: World, cache: CiphertextCache
) -> None:
    key = world.targets["m"].key
    world.store.corrupt(key, 150)
    bad = await call(world.app(), "/m/m")
    assert bad.status == 500 and b"integrity_error" in bad.body
    world.store.corrupt(key, 150)  # flipped back: the bucket is healthy again
    assert cache.stats.entries == 0  # the damaged copy was not kept
    good = await call(world.app(), "/m/m")
    assert good.status == 200 and good.body == THUMB[::-1]


async def test_evicting_a_key_forces_a_new_bucket_read(
    world: World, cache: CiphertextCache
) -> None:
    await call(world.app(), "/m/s")
    assert cache.evict([world.targets["s"].key]) == 1
    await call(world.app(), "/m/s")
    assert world.store.opened == 2


# --- What the cache buys ----------------------------------------------------------------------


async def test_bucket_gets_and_latency_with_and_without_the_cache(
    cache: CiphertextCache, capsys: pytest.CaptureFixture[str]
) -> None:
    """A grid screen of 40 thumbnails opened twice (scroll away and back), bucket round trip 20 ms
    (a nearby S3-compatible bucket; remote ones are slower, so this understates the gain)."""
    count, rtt = 40, 0.02
    world = World(cache=cache)
    for n in range(count):
        await world.add(f"t{n}", bytes((n + i) % 256 for i in range(12_000)), variant="thumb_s")
    world.store.delay = rtt

    async def screen(app_world: World) -> float:
        app = app_world.app()  # one app: building it per request would be measured too
        start = time.perf_counter()
        for n in range(count):
            reply = await call(app, f"/m/t{n}")
            assert reply.status == 200 and reply.body == world.plain[f"t{n}"]
        return time.perf_counter() - start

    without = uncached(world)
    cold_plain, warm_plain = await screen(without), await screen(without)
    gets_plain = world.store.opened
    world.store.opened = 0
    # Three visits with the cache: the first fills it. (The second can still be slow on Windows,
    # where the virus scanner holds a file that was just written; the third is steady state.)
    cold, warm, hot = await screen(world), await screen(world), await screen(world)
    gets_cached = world.store.opened

    with capsys.disabled():
        print(
            f"\n[thumb cache] {count} thumbnails per screen, bucket round trip {rtt * 1000:.0f}ms:"
            f" without cache {gets_plain} bucket GETs for 2 screens, {cold_plain:.2f} s"
            f" then {warm_plain:.2f} s; with cache {gets_cached} bucket GETs for 3 screens,"
            f" {cold:.2f} s, {warm:.2f} s, {hot:.2f} s"
        )
    assert gets_plain == 2 * count and gets_cached == count
    assert warm_plain >= count * rtt  # every request waits for the bucket
    assert hot < warm_plain / 4 and hot < count * rtt / 2  # a hit does not
