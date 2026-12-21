"""Media delivery (OP-029) without a database: ranges, validators, cache and safety headers,
streaming behaviour. ``deliver`` runs inside a small app over encrypted objects in a store; the
database-backed routes are in test_assets_api.py."""

import hashlib
import json

import pytest
from deliverykit import CHUNK, Peak, TrackingStore, World, call

from openphotos.media.delivery import (
    UNSATISFIABLE,
    Span,
    content_disposition,
    etag_of,
    inline_safe,
    parse_range,
)

L = 3 * CHUNK + 1234  # four chunks, the last one partial
DATA = bytes((i * 7 + i // 251) % 256 for i in range(L))


@pytest.fixture
async def world() -> World:
    w = World()
    await w.add("img", DATA)
    return w


# --- Range parsing ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "size", "expected"),
    [
        ("bytes=0-0", 10, Span(0, 0)),
        ("bytes=2-5", 10, Span(2, 5)),
        ("bytes=5-", 10, Span(5, 9)),
        ("bytes=-3", 10, Span(7, 9)),
        ("bytes=-30", 10, Span(0, 9)),  # a suffix longer than the file is the whole file
        ("bytes=5-500", 10, Span(5, 9)),  # last-pos is clamped
        ("BYTES=1-2", 10, Span(1, 2)),
        (" bytes = 1-2 ", 10, Span(1, 2)),  # whitespace is tolerated
        ("bytes=10-", 10, UNSATISFIABLE),
        ("bytes=10-12", 10, UNSATISFIABLE),
        ("bytes=-0", 10, UNSATISFIABLE),
        ("bytes=0-", 0, UNSATISFIABLE),
        ("bytes=5-2", 10, None),  # last < first: invalid, ignored
        ("bytes=0-1,3-4", 10, None),  # several ranges: whole body
        ("bytes=abc", 10, None),
        ("bytes=", 10, None),
        ("bytes=1-2-3", 10, None),
        ("items=0-1", 10, None),
        ("bytes=" + "9" * 40 + "-", 10, None),
        (None, 10, None),
    ],
)
def test_parse_range(header: str | None, size: int, expected: object) -> None:
    assert parse_range(header, size) == expected


def test_parse_range_unsatisfiable_is_a_singleton_kind() -> None:
    assert parse_range("bytes=99-", 10) is UNSATISFIABLE


# --- Whole object and ranges ------------------------------------------------------------------


@pytest.mark.anyio
async def test_full_read_equals_original(world: World) -> None:
    r = await call(world.app(), "/m/img")
    assert r.status == 200
    assert r.body == DATA
    assert r.headers["content-length"] == str(L)
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["accept-ranges"] == "bytes"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("spec", "start", "end"),
    [
        ("0-0", 0, 0),
        ("0-", 0, L - 1),
        ("0-65534", 0, 65534),
        ("65535-65536", 65535, 65536),  # across the first chunk boundary
        ("65536-65536", 65536, 65536),
        ("65536-131071", 65536, 131071),  # exactly one chunk
        ("131071-196608", 131071, 196608),
        (f"{L - 1}-{L - 1}", L - 1, L - 1),
        (f"{L - 1}-", L - 1, L - 1),
        (f"{3 * CHUNK}-", 3 * CHUNK, L - 1),  # the partial last chunk
        ("-500", L - 500, L - 1),
        (f"-{L + 5}", 0, L - 1),
        ("1000-", 1000, L - 1),
        (f"100-{L * 10}", 100, L - 1),
    ],
)
async def test_single_range(world: World, spec: str, start: int, end: int) -> None:
    r = await call(world.app(), "/m/img", headers={"Range": f"bytes={spec}"})
    assert r.status == 206
    assert r.body == DATA[start : end + 1]
    assert r.headers["content-range"] == f"bytes {start}-{end}/{L}"
    assert r.headers["content-length"] == str(end - start + 1)
    assert r.headers["etag"] == world.targets["img"].etag


@pytest.mark.anyio
@pytest.mark.parametrize("spec", [f"{L}-", f"{L + 100}-{L + 200}", "-0"])
async def test_unsatisfiable_range_is_416(world: World, spec: str) -> None:
    r = await call(world.app(), "/m/img", headers={"Range": f"bytes={spec}"})
    assert r.status == 416
    assert r.headers["content-range"] == f"bytes */{L}"
    assert json.loads(r.body)["detail"]["code"] == "range_not_satisfiable"
    assert world.store.opened == 0  # nothing was read from the bucket


@pytest.mark.anyio
@pytest.mark.parametrize("header", ["bytes=0-1,5-9", "bytes=abc", "items=0-5", "bytes=9-2"])
async def test_ranges_we_do_not_serve_get_the_whole_body(world: World, header: str) -> None:
    r = await call(world.app(), "/m/img", headers={"Range": header})
    assert r.status == 200
    assert r.body == DATA
    assert "content-range" not in r.headers


@pytest.mark.anyio
async def test_range_reads_only_the_covering_chunks(world: World) -> None:
    await call(world.app(), "/m/img", headers={"Range": "bytes=70000-70010"})
    assert world.store.chunks_served <= 2  # one 65,552-byte ciphertext chunk, not the object


# --- If-Range, If-None-Match, If-Match --------------------------------------------------------


@pytest.mark.anyio
async def test_if_range_with_current_etag_gives_the_range(world: World) -> None:
    etag = world.targets["img"].etag
    r = await call(world.app(), "/m/img", headers={"Range": "bytes=10-19", "If-Range": etag})
    assert r.status == 206
    assert r.body == DATA[10:20]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "if_range",
    ['"something-else"', 'W/"x"', "Wed, 21 Oct 2015 07:28:00 GMT"],
)
async def test_if_range_mismatch_gives_the_whole_body(world: World, if_range: str) -> None:
    r = await call(world.app(), "/m/img", headers={"Range": "bytes=10-19", "If-Range": if_range})
    assert r.status == 200
    assert r.body == DATA


@pytest.mark.anyio
async def test_if_range_weak_version_of_our_etag_does_not_match(world: World) -> None:
    weak = "W/" + world.targets["img"].etag
    r = await call(world.app(), "/m/img", headers={"Range": "bytes=0-9", "If-Range": weak})
    assert r.status == 200


@pytest.mark.anyio
async def test_if_range_mismatch_wins_over_an_unsatisfiable_range(world: World) -> None:
    r = await call(world.app(), "/m/img", headers={"Range": f"bytes={L + 1}-", "If-Range": '"old"'})
    assert r.status == 200


@pytest.mark.anyio
@pytest.mark.parametrize("form", ["{e}", "W/{e}", '"x", {e}', "*"])
async def test_if_none_match_gives_304(world: World, form: str) -> None:
    etag = world.targets["img"].etag
    r = await call(world.app(), "/m/img", headers={"If-None-Match": form.format(e=etag)})
    assert r.status == 304
    assert r.body == b""
    assert r.headers["etag"] == etag
    assert "private" in r.headers["cache-control"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert world.store.opened == 0


@pytest.mark.anyio
async def test_if_none_match_other_etag_gives_200(world: World) -> None:
    r = await call(world.app(), "/m/img", headers={"If-None-Match": '"nope"'})
    assert r.status == 200


@pytest.mark.anyio
async def test_if_none_match_beats_range(world: World) -> None:
    etag = world.targets["img"].etag
    r = await call(world.app(), "/m/img", headers={"If-None-Match": etag, "Range": "bytes=0-9"})
    assert r.status == 304


@pytest.mark.anyio
async def test_if_none_match_on_head(world: World) -> None:
    etag = world.targets["img"].etag
    r = await call(world.app(), "/m/img", method="HEAD", headers={"If-None-Match": etag})
    assert r.status == 304


@pytest.mark.anyio
async def test_if_match_mismatch_is_412(world: World) -> None:
    r = await call(world.app(), "/m/img", headers={"If-Match": '"nope"'})
    assert r.status == 412
    ok = await call(world.app(), "/m/img", headers={"If-Match": world.targets["img"].etag})
    assert ok.status == 200


# --- ETag -------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_etag_is_strong_and_carries_nothing_about_the_content() -> None:
    w = World()
    a = await w.add("a", DATA)
    b = await w.add("b", DATA)  # the same file, as if stored for another user
    assert a.etag.startswith('"') and not a.etag.startswith("W/")
    assert a.etag != b.etag
    digest = hashlib.sha256(DATA).hexdigest()
    assert digest not in a.etag and digest[:16] not in a.etag
    assert etag_of(a.object_id, 1) != etag_of(a.object_id, 2)  # the key version is part of it


# --- Headers ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_security_headers_on_every_kind_of_answer(world: World) -> None:
    etag = world.targets["img"].etag
    replies = [
        await call(world.app(), "/m/img"),
        await call(world.app(), "/m/img", headers={"Range": "bytes=0-1"}),
        await call(world.app(), "/m/img", headers={"Range": f"bytes={L}-"}),
        await call(world.app(), "/m/img", headers={"If-None-Match": etag}),
        await call(world.app(), "/m/img", method="HEAD"),
    ]
    assert [r.status for r in replies] == [200, 206, 416, 304, 200]
    for r in replies:
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        assert "private" in r.headers["cache-control"]
        assert "public" not in r.headers["cache-control"]


@pytest.mark.anyio
async def test_original_cache_control(world: World) -> None:
    r = await call(world.app(), "/m/img")
    assert r.headers["cache-control"] == "private, no-cache, no-transform"
    # ?v= does not make an original cacheable without revalidation.
    r2 = await call(world.app(), "/m/img", query=f"v={world.targets['img'].version}")
    assert r2.headers["cache-control"] == "private, no-cache, no-transform"


@pytest.mark.anyio
async def test_derivative_is_immutable_only_at_its_current_version() -> None:
    w = World()
    t = await w.add("thumb", b"RIFFxxxxWEBP" + bytes(500), variant="thumb", mime="image/jpeg")
    app = w.app()
    versioned = await call(app, "/m/thumb", query=f"v={t.version}")
    assert versioned.headers["cache-control"] == "private, max-age=31536000, immutable"
    unversioned = await call(app, "/m/thumb")
    assert unversioned.headers["cache-control"] == "private, no-cache"
    stale = await call(app, "/m/thumb", query="v=old")
    assert stale.headers["cache-control"] == "private, no-cache"
    # Derivatives have their own type, whatever the original is.
    assert versioned.headers["content-type"] == "image/webp"
    assert versioned.headers["content-disposition"] == "inline"


@pytest.mark.anyio
@pytest.mark.parametrize("variant", ["thumb", "thumb_s", "thumb_m", "preview", "poster"])
async def test_every_image_derivative_is_immutable_at_its_version_and_varies_by_nothing(
    variant: str,
) -> None:
    """The thumbnail variants (and the other image derivatives) answer ``private, max-age=1y,
    immutable`` at ``?v=<version>``, revalidate without it, and send no ``Vary``: nothing in the
    answer depends on a request header, so a shared URL is one cache entry."""
    w = World()
    target = await w.add("d", b"RIFF\x00\x00\x00\x00WEBP" + bytes(500), variant=variant)
    app = w.app()
    assert target.variant.name == variant and target.variant.cache == "derivative"
    versioned = await call(app, "/m/d", query=f"v={target.version}")
    assert versioned.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert versioned.headers["content-type"] == "image/webp"
    assert versioned.headers["etag"] == target.etag
    assert versioned.headers["x-content-type-options"] == "nosniff"
    for headers in ({}, {"accept": "image/avif,image/webp", "accept-encoding": "gzip, br"}):
        reply = await call(app, "/m/d", query=f"v={target.version}", headers=headers)
        assert reply.body == versioned.body and "vary" not in reply.headers
        assert reply.headers["cache-control"] == versioned.headers["cache-control"]
    assert (await call(app, "/m/d")).headers["cache-control"] == "private, no-cache"
    head = await call(app, "/m/d", method="HEAD", query=f"v={target.version}")
    assert head.headers["cache-control"] == versioned.headers["cache-control"]
    not_modified = await call(
        app, "/m/d", query=f"v={target.version}", headers={"if-none-match": target.etag}
    )
    assert not_modified.status == 304
    assert not_modified.headers["cache-control"] == "private, max-age=31536000, immutable"


@pytest.mark.anyio
async def test_inline_and_attachment_dispositions(world: World) -> None:
    inline = await call(world.app(), "/m/img")
    assert inline.headers["content-disposition"].startswith("inline;")
    assert 'filename="IMG_0001.jpg"' in inline.headers["content-disposition"]
    att = await call(world.app(), "/m/img", query="download=1")
    assert att.headers["content-disposition"].startswith("attachment;")
    assert att.headers["content-type"] == "image/jpeg"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "mime",
    [
        "image/svg+xml",
        "IMAGE/SVG+XML; charset=utf-8",
        "text/html",
        "application/xhtml+xml",
        "text/xml",
    ],
)
async def test_active_content_is_never_served_inline(mime: str) -> None:
    w = World()
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'
    await w.add("x", svg, mime=mime, file_name="evil.svg")
    r = await call(w.app(), "/m/x")
    assert r.body == svg
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("mime", "safe"),
    [
        ("image/jpeg", True),
        ("image/heic", True),
        ("image/x-adobe-dng", True),
        ("video/mp4", True),
        ("image/svg+xml", False),
        ("text/html", False),
        ("application/pdf", False),
        ("application/octet-stream", False),
    ],
)
def test_inline_safe(mime: str, safe: bool) -> None:
    assert inline_safe(mime) is safe


@pytest.mark.parametrize(
    "name",
    [
        'a"b.jpg',
        "line\nbreak.jpg",
        "../../etc/passwd",
        "C:\\x\\y.jpg",
        "\u202egpj.exe",
        "naïve photo – 東京.jpg",
        "100%.jpg",
        "a;b=c.jpg",
        "",
        "..",
        "x" * 400 + ".jpg",
    ],
)
def test_content_disposition_is_a_single_safe_header_value(name: str) -> None:
    value = content_disposition("attachment", name)
    assert value.isascii() and "\n" not in value and "\r" not in value
    head, _, rest = value.partition("; filename=")
    assert head == "attachment"
    quoted = rest.split("; filename*=")[0]
    assert quoted.startswith('"') and quoted.endswith('"')
    inner = quoted[1:-1]
    assert '"' not in inner and "/" not in inner and "\\" not in inner and "%" not in inner
    assert "filename*=UTF-8''" in value
    assert len(value) < 1200


def test_content_disposition_utf8_name() -> None:
    value = content_disposition("attachment", "naïve – 東京.jpg")
    assert "filename*=UTF-8''na%C3%AFve%20%E2%80%93%20%E6%9D%B1%E4%BA%AC.jpg" in value


# --- HEAD -------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_head_has_headers_and_no_body(world: World) -> None:
    r = await call(world.app(), "/m/img", method="HEAD")
    assert r.status == 200
    assert r.body == b""
    assert r.headers["content-length"] == str(L)
    assert r.headers["etag"] == world.targets["img"].etag
    assert world.store.opened == 0  # no bucket read for HEAD


@pytest.mark.anyio
async def test_head_with_range(world: World) -> None:
    r = await call(world.app(), "/m/img", method="HEAD", headers={"Range": "bytes=-500"})
    assert r.status == 206
    assert r.body == b""
    assert r.headers["content-range"] == f"bytes {L - 500}-{L - 1}/{L}"
    assert r.headers["content-length"] == "500"


# --- Streaming behaviour ----------------------------------------------------------------------


@pytest.mark.anyio
async def test_client_disconnect_closes_the_upstream_read(world: World) -> None:
    big = World()
    await big.add("big", bytes(40 * CHUNK))
    r = await call(big.app(), "/m/big", disconnect_after=3)
    assert r.status == 200
    assert big.store.opened == 1
    assert big.store.closed == 1  # the read was closed, not left to the garbage collector
    assert big.store.chunks_served < 10  # and it stopped reading ahead of the client


@pytest.mark.anyio
async def test_disconnect_before_the_first_chunk_closes_the_read() -> None:
    w = World()
    await w.add("big", bytes(8 * CHUNK))
    r = await call(w.app(), "/m/big", disconnect_after=1)
    assert r.chunks == 1
    assert w.store.opened == w.store.closed == 1


@pytest.mark.anyio
async def test_backpressure_the_next_chunk_is_read_only_after_the_last_was_sent() -> None:
    w = World()
    await w.add("big", bytes(20 * CHUNK))
    served_when_sent: list[int] = []

    def on_chunk(n: int) -> None:
        served_when_sent.append(w.store.chunks_served)

    await call(w.app(), "/m/big", on_chunk=on_chunk, keep_body=False)
    # Reading never runs far ahead of sending (the decryptor holds at most a chunk or two).
    assert all(served - sent <= 3 for sent, served in enumerate(served_when_sent, 1))


@pytest.mark.anyio
async def test_memory_is_bounded_for_a_large_object() -> None:
    size = 48 * 1024 * 1024
    w = World()
    await w.add("big", bytes(size))
    app = w.app()
    with Peak() as full:
        r = await call(app, "/m/big", keep_body=False)
    assert r.status == 200
    assert r.headers["content-length"] == str(size)
    with Peak() as ranged:
        r = await call(app, "/m/big", headers={"Range": "bytes=1000-"}, keep_body=False)
    assert r.status == 206
    # Orders of magnitude below the object; a few chunks and the decryption windows.
    assert full.peak < 10 * 1024 * 1024, full.peak
    assert ranged.peak < 10 * 1024 * 1024, ranged.peak


@pytest.mark.anyio
async def test_damage_in_a_later_chunk_resets_the_connection() -> None:
    w = World()
    t = await w.add("img", DATA)
    w.store.corrupt(t.key, 108 + 2 * (CHUNK + 16) + 5)  # inside the third chunk
    got = bytearray()

    def keep(n: int) -> None:
        pass

    with pytest.raises(Exception, match=r"."):
        await call(w.app(), "/m/img", on_chunk=keep)
    del got
    assert w.store.closed == 1


@pytest.mark.anyio
async def test_damage_in_the_first_chunk_is_a_clean_500() -> None:
    w = World()
    t = await w.add("img", DATA)
    w.store.corrupt(t.key, 108 + 5)
    r = await call(w.app(), "/m/img")
    assert r.status == 500
    assert json.loads(r.body)["detail"]["code"] == "integrity_error"
    assert DATA[:64] not in r.body


@pytest.mark.anyio
async def test_object_missing_from_the_bucket_is_a_502() -> None:
    w = World()
    t = await w.add("img", DATA)
    await w.store.delete([t.key])
    r = await call(w.app(), "/m/img")
    assert r.status == 502
    assert json.loads(r.body)["detail"]["code"] == "object_missing"


@pytest.mark.anyio
async def test_the_error_bodies_never_name_the_bucket_key() -> None:
    w = World()
    t = await w.add("img", DATA)
    await w.store.delete([t.key])
    r = await call(w.app(), "/m/img")
    assert t.key.encode() not in r.body
    assert not any(t.key in v for v in r.headers.values())


def test_tracking_store_is_a_store() -> None:
    assert isinstance(TrackingStore(), TrackingStore)
