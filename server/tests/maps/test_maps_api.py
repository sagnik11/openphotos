"""``/api/maps``: auth, Range semantics, the style, glyphs and the admin view.

These tests need no database: the session check is stubbed at ``current_principal`` (the real
role check still runs) and the bucket is a ``FileStore`` in a temporary directory.
"""

import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mapskit import write_archive

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import Principal, current_principal, get_db
from openphotos.config import DEFAULT_MAPS_DIR, Settings
from openphotos.db.models import Session as AuthSession
from openphotos.db.models import User
from openphotos.maps import registry
from openphotos.maps.bundled import BUNDLED_FILE, load_bundled
from openphotos.storage.factory import StorageNotConfigured
from openphotos.storage.file import FileStore

ORIGIN = "http://testserver"
WORLD = load_bundled(DEFAULT_MAPS_DIR)
assert WORLD is not None
WORLD_BYTES = (DEFAULT_MAPS_DIR / BUNDLED_FILE).read_bytes()
WORLD_URL = f"/api/maps/{WORLD.name}.pmtiles"


class FakeDb:
    """Enough of a session for the audit row and the commit."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None: ...


@pytest.fixture
def bucket(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "bucket")


@pytest.fixture
def app(bucket: FileStore) -> FastAPI:
    application = create_app(Settings(log_format="console", environment="test"))
    application.state.store = bucket  # what get_store() returns
    return application


@pytest.fixture
def db(app: FastAPI) -> FakeDb:
    fake = FakeDb()
    app.dependency_overrides[get_db] = lambda: fake
    return fake


@pytest.fixture
def as_role(app: FastAPI) -> Callable[[str], None]:
    def switch(role: str) -> None:
        async def principal() -> Principal:
            user = User(email="u@example.test", display_name="u", role=role)
            return Principal(user=user, session=AuthSession(created_at=datetime.now(UTC)))

        app.dependency_overrides[current_principal] = principal

    switch("member")
    return switch


@pytest.fixture
def api(app: FastAPI, as_role: Callable[[str], None]) -> Iterator[TestClient]:
    yield TestClient(app, headers={CSRF_HEADER: "1"})  # no lifespan: no database needed


@pytest.fixture
def anonymous(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_extract(bucket: FileStore, tmp_path: Path, label: str = "region") -> tuple[str, bytes]:
    src = tmp_path / f"{label}.pmtiles"
    data = write_archive(src, tiles=40, max_zoom=9)
    record = asyncio.run(registry.add_archive(bucket, registry.file_source(src), label=label))
    return record.name, data


# --- Auth -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/maps",
        "/api/maps/style.json",
        WORLD_URL,
        "/api/maps/fonts/Noto%20Sans%20Regular/0-255.pbf",
        "/api/admin/maps",
    ],
)
def test_nothing_is_public(anonymous: TestClient, path: str) -> None:
    r = anonymous.get(path)
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "unauthenticated"
    # Not even the headers of the archive leak to an anonymous caller.
    assert anonymous.head(WORLD_URL).status_code == 401
    assert anonymous.get(WORLD_URL, headers={"Range": "bytes=0-9"}).status_code == 401


def test_a_forged_cookie_is_not_a_session(anonymous: TestClient) -> None:
    anonymous.cookies.set("openphotos.session_token", "x.y")
    r = anonymous.get(WORLD_URL)
    assert r.status_code == 401


def test_admin_routes_are_owner_only(api: TestClient, as_role: Callable[[str], None]) -> None:
    assert api.get("/api/admin/maps").status_code == 403
    assert api.put("/api/admin/maps/active", json={"name": None}).status_code == 403
    as_role("owner")
    assert api.get("/api/admin/maps").status_code == 200


# --- Range semantics --------------------------------------------------------------------------


def test_full_response_advertises_ranges_and_caching(api: TestClient) -> None:
    r = api.get(WORLD_URL)
    assert r.status_code == 200
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-length"] == str(len(WORLD_BYTES))
    assert r.headers["etag"] == f'"{WORLD.name}"'  # type: ignore[union-attr]
    assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content == WORLD_BYTES


def test_single_range(api: TestClient) -> None:
    size = len(WORLD_BYTES)
    r = api.get(WORLD_URL, headers={"Range": "bytes=0-126"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-126/{size}"
    assert r.headers["content-length"] == "127"
    assert r.headers["accept-ranges"] == "bytes"
    assert r.content == WORLD_BYTES[:127] and r.content.startswith(b"PMTiles")

    mid = api.get(WORLD_URL, headers={"Range": "bytes=1000-70000"})  # crosses read chunks
    assert mid.status_code == 206
    assert mid.content == WORLD_BYTES[1000:70001]

    open_ended = api.get(WORLD_URL, headers={"Range": f"bytes={size - 10}-"})
    assert open_ended.status_code == 206
    assert open_ended.headers["content-range"] == f"bytes {size - 10}-{size - 1}/{size}"
    assert open_ended.content == WORLD_BYTES[-10:]

    clamped = api.get(WORLD_URL, headers={"Range": f"bytes={size - 5}-{size + 1000}"})
    assert clamped.status_code == 206
    assert clamped.content == WORLD_BYTES[-5:]


def test_suffix_range(api: TestClient) -> None:
    size = len(WORLD_BYTES)
    r = api.get(WORLD_URL, headers={"Range": "bytes=-100"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes {size - 100}-{size - 1}/{size}"
    assert r.content == WORLD_BYTES[-100:]

    whole = api.get(WORLD_URL, headers={"Range": f"bytes=-{size * 2}"})
    assert whole.status_code == 206  # a suffix longer than the file is the whole file
    assert whole.headers["content-range"] == f"bytes 0-{size - 1}/{size}"


def test_out_of_range_is_416(api: TestClient) -> None:
    size = len(WORLD_BYTES)
    for header in (f"bytes={size}-", f"bytes={size + 5}-{size + 9}", "bytes=-0"):
        r = api.get(WORLD_URL, headers={"Range": header})
        assert r.status_code == 416, header
        assert r.headers["content-range"] == f"bytes */{size}"
        assert r.json()["detail"]["code"] == "range_not_satisfiable"


def test_unusable_range_headers_are_ignored(api: TestClient) -> None:
    for header in ("bytes=5-2", "items=0-9", "bytes=abc", "bytes=0-9,20-29"):
        r = api.get(WORLD_URL, headers={"Range": header})
        assert r.status_code == 200, header  # RFC 9110: a server may ignore Range
        assert len(r.content) == len(WORLD_BYTES)


def test_head_and_conditional_requests(api: TestClient) -> None:
    head = api.head(WORLD_URL)
    assert head.status_code == 200
    assert head.headers["content-length"] == str(len(WORLD_BYTES))
    assert head.headers["accept-ranges"] == "bytes"
    assert head.content == b""

    etag = head.headers["etag"]
    assert api.get(WORLD_URL, headers={"If-None-Match": etag}).status_code == 304
    assert api.get(WORLD_URL, headers={"If-None-Match": '"other"'}).status_code == 200

    ranged = api.head(WORLD_URL, headers={"Range": "bytes=10-19"})
    assert ranged.status_code == 206 and ranged.headers["content-length"] == "10"

    # If-Range with another version: the range is ignored and the whole file is sent.
    r = api.get(WORLD_URL, headers={"Range": "bytes=0-9", "If-Range": '"old-version"'})
    assert r.status_code == 200
    r2 = api.get(WORLD_URL, headers={"Range": "bytes=0-9", "If-Range": etag})
    assert r2.status_code == 206


def test_unknown_archives_are_404(api: TestClient) -> None:
    for name in ("nope", "world", "world-00000000", "..%2Fetc", "A B"):
        assert api.get(f"/api/maps/{name}.pmtiles").status_code == 404, name
    assert api.get("/api/maps/manifest.pmtiles").status_code == 404  # the manifest is not served


def test_bucket_archive_ranges_match_the_file(
    api: TestClient, bucket: FileStore, tmp_path: Path
) -> None:
    name, data = add_extract(bucket, tmp_path)
    url = f"/api/maps/{name}.pmtiles"
    size = len(data)

    assert api.get(url).content == data
    r = api.get(url, headers={"Range": "bytes=10-60"})
    assert r.status_code == 206 and r.content == data[10:61]
    assert r.headers["content-range"] == f"bytes 10-60/{size}"
    assert r.headers["etag"] == f'"{name}"'
    suffix = api.get(url, headers={"Range": "bytes=-17"})
    assert suffix.status_code == 206 and suffix.content == data[-17:]
    out = api.get(url, headers={"Range": f"bytes={size}-"})
    assert out.status_code == 416 and out.headers["content-range"] == f"bytes */{size}"
    assert api.head(url).headers["content-length"] == str(size)
    assert api.get(url, headers={"If-None-Match": f'"{name}"'}).status_code == 304


def test_bucket_archive_missing_object_is_a_clean_502(
    api: TestClient, bucket: FileStore, tmp_path: Path
) -> None:
    name, _ = add_extract(bucket, tmp_path)
    asyncio.run(bucket.delete([registry.archive_key(name)]))
    r = api.get(f"/api/maps/{name}.pmtiles", headers={"Range": "bytes=0-9"})
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "map_missing"


def test_without_a_bucket_only_the_bundled_map_is_served(app: FastAPI, api: TestClient) -> None:
    class NoBucket:
        async def get(self, _db: object) -> None:
            raise StorageNotConfigured("no bucket yet")

    app.state.store = None
    app.state.storage = NoBucket()  # get_store logs and returns None when the provider fails
    assert api.get(WORLD_URL, headers={"Range": "bytes=0-6"}).content == b"PMTiles"
    assert api.get("/api/maps/europe-12345678.pmtiles").status_code == 404
    info = api.get("/api/maps").json()
    assert info["extract"] is None


# --- Info, style, glyphs ----------------------------------------------------------------------


def test_maps_info_has_the_attribution(api: TestClient) -> None:
    r = api.get("/api/maps")
    assert r.status_code == 200
    body = r.json()
    assert body["styleUrl"] == "/api/maps/style.json"
    assert body["attribution"] == {
        "text": "© OpenStreetMap contributors",
        "url": "https://www.openstreetmap.org/copyright",
        "license": "ODbL-1.0",
    }
    world = body["world"]
    assert world["name"] == WORLD.name  # type: ignore[union-attr]
    assert world["url"] == WORLD_URL
    assert (world["minZoom"], world["maxZoom"], world["bundled"]) == (0, 5, True)
    assert world["sizeBytes"] == len(WORLD_BYTES)
    assert body["extract"] is None


def urls_in(doc: Any) -> list[str]:
    """Every string in the style that is, or contains, a URL."""
    found: list[str] = []
    if isinstance(doc, dict):
        for k, v in doc.items():  # pyright: ignore[reportUnknownVariableType]
            if k == "attribution":
                continue  # HTML credit text; its link is shown, never fetched
            found += urls_in(v)
    elif isinstance(doc, list):
        for v in doc:  # pyright: ignore[reportUnknownVariableType]
            found += urls_in(v)
    elif isinstance(doc, str) and ("://" in doc or doc.startswith("/")):
        found.append(doc)
    return found


def test_style_only_references_this_server(
    api: TestClient, bucket: FileStore, tmp_path: Path
) -> None:
    def check(doc: dict[str, Any]) -> None:
        assert doc["version"] == 8
        assert "sprite" not in doc  # no icons: nothing to fetch
        urls = urls_in(doc)
        assert urls, "the style must name its sources and glyphs"
        for url in urls:
            assert url.removeprefix("pmtiles://").startswith(f"{ORIGIN}/api/maps/"), url
        for source in doc["sources"].values():
            assert source["type"] == "vector"
            assert source["url"].startswith(f"pmtiles://{ORIGIN}/api/maps/")
            assert "tiles" not in source  # no template that could point elsewhere
        assert doc["glyphs"] == f"{ORIGIN}/api/maps/fonts/{{fontstack}}/{{range}}.pbf"
        # Every layer reads a source that exists, and every font is one that is served.
        for layer in doc["layers"]:
            if layer["type"] != "background":
                assert layer["source"] in doc["sources"]
            for font in layer.get("layout", {}).get("text-font", []):
                assert api.get(f"/api/maps/fonts/{font}/0-255.pbf").status_code == 200

    r = api.get("/api/maps/style.json")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    doc = r.json()
    assert list(doc["sources"]) == ["world"]
    assert doc["sources"]["world"]["url"] == f"pmtiles://{ORIGIN}{WORLD_URL}"
    assert "OpenStreetMap contributors" in doc["sources"]["world"]["attribution"]
    check(doc)

    # With an active extract the style draws it over the world map; still only this server.
    name, _ = add_extract(bucket, tmp_path)
    api.app.state.maps.invalidate()  # type: ignore[attr-defined]
    with_extract = api.get("/api/maps/style.json").json()
    assert list(with_extract["sources"]) == ["world", "extract"]
    assert (
        with_extract["sources"]["extract"]["url"] == f"pmtiles://{ORIGIN}/api/maps/{name}.pmtiles"
    )
    ids = [layer["id"] for layer in with_extract["layers"]]
    assert len(ids) == len(set(ids))
    check(with_extract)
    info = api.get("/api/maps").json()
    assert info["extract"]["name"] == name and info["extract"]["attribution"] == "© Test"


def test_style_is_cacheable_by_validator_and_follows_lang(api: TestClient) -> None:
    r = api.get("/api/maps/style.json")
    assert r.headers["cache-control"] == "private, no-cache"
    assert (
        api.get("/api/maps/style.json", headers={"If-None-Match": r.headers["etag"]}).status_code
        == 304
    )

    de = api.get("/api/maps/style.json", params={"lang": "de"}).json()
    fields = [layer["layout"]["text-field"] for layer in de["layers"] if layer["type"] == "symbol"]
    assert fields and all(f[1] == ["get", "name:de"] for f in fields)
    assert api.get("/api/maps/style.json", params={"lang": "../x"}).status_code == 422


def test_style_has_a_dark_theme(api: TestClient) -> None:
    light = api.get("/api/maps/style.json")
    dark = api.get("/api/maps/style.json", params={"theme": "dark"})
    assert dark.headers["etag"] != light.headers["etag"]

    def rest(style: dict) -> list:
        return [{k: v for k, v in layer.items() if k != "paint"} for layer in style["layers"]]

    # The same map in other colours.
    assert rest(dark.json()) == rest(light.json())
    assert dark.json()["layers"] != light.json()["layers"]
    assert api.get("/api/maps/style.json", params={"theme": "sepia"}).status_code == 422


def test_glyphs(api: TestClient) -> None:
    r = api.get("/api/maps/fonts/Noto%20Sans%20Medium/0-255.pbf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/x-protobuf"
    assert r.headers["cache-control"].endswith("immutable")
    assert len(r.content) > 1000
    # A valid range that is not shipped (another script) is an empty glyph set, not an error.
    empty = api.get("/api/maps/fonts/Noto%20Sans%20Regular/19968-20223.pbf")
    assert empty.status_code == 200 and empty.content == b""
    for bad in (
        "/api/maps/fonts/Comic%20Sans/0-255.pbf",
        "/api/maps/fonts/Noto%20Sans%20Regular/0-256.pbf",
        "/api/maps/fonts/Noto%20Sans%20Regular/1-256.pbf",
        "/api/maps/fonts/..%2F..%2Fworld/0-255.pbf",
        "/api/maps/fonts/Noto%20Sans%20Regular/70000-70255.pbf",
    ):
        assert api.get(bad).status_code == 404, bad


# --- Admin ------------------------------------------------------------------------------------


def test_admin_lists_archives_and_switches_the_active_one(
    api: TestClient,
    as_role: Callable[[str], None],
    bucket: FileStore,
    tmp_path: Path,
    db: FakeDb,
) -> None:
    as_role("owner")
    first, _ = add_extract(bucket, tmp_path, "alpha")
    second, _ = add_extract(bucket, tmp_path, "beta")

    body = api.get("/api/admin/maps").json()
    assert body["bucketAvailable"] is True
    assert body["active"] == second  # the latest add is active
    assert body["world"]["bundled"] is True and body["world"]["active"] is False
    assert body["world"]["sha256"] == WORLD.sha256  # type: ignore[union-attr]
    assert [a["name"] for a in body["archives"]] == [first, second]
    assert [a["active"] for a in body["archives"]] == [False, True]
    assert body["archives"][0]["source"] == "alpha.pmtiles"
    assert "T" in body["archives"][0]["addedAt"]

    r = api.put("/api/admin/maps/active", json={"name": first})
    assert r.status_code == 200 and r.json()["active"] == first
    assert api.get("/api/maps").json()["extract"]["name"] == first
    assert db.added and db.added[-1].action == "maps.activate"

    r = api.put("/api/admin/maps/active", json={"name": None})
    assert r.status_code == 200
    assert r.json()["active"] is None and r.json()["world"]["active"] is True
    assert api.get("/api/maps").json()["extract"] is None

    r = api.put("/api/admin/maps/active", json={"name": "nope-12345678"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "unknown_archive"
    assert json.dumps(api.put("/api/admin/maps/active", json={}).json())  # 422, a body is required
