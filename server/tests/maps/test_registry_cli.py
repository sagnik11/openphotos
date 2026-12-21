"""``openphotos maps add|list|remove|use`` and the registry behind them, on the file adapter."""

import functools
import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from mapskit import make_archive, write_archive

from openphotos import cli
from openphotos.config import DEFAULT_MAPS_DIR
from openphotos.maps import registry
from openphotos.maps.bundled import load_bundled
from openphotos.storage.file import FileStore

pytestmark = pytest.mark.anyio


@pytest.fixture
def store(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "bucket")


async def keys(store: FileStore) -> list[str]:
    return [o.key async for o in store.list("maps/")]


async def test_add_uploads_checks_and_registers(
    store: FileStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "Europe West.pmtiles"
    data = write_archive(src, tiles=9, max_zoom=4)

    rc = await cli.maps_add(store, str(src), name=None, attribution=None, activate=True)

    assert rc == 0
    manifest = await registry.load_manifest(store)
    (record,) = manifest.archives.values()
    assert record.name.startswith("europe-west-")
    assert record.size == len(data)
    assert (record.min_zoom, record.max_zoom) == (0, 4)
    assert (
        record.attribution == "© Test"
    )  # tags and entities of the file's HTML are reduced to text
    assert record.source == "Europe West.pmtiles"  # a file name, not the local path
    assert manifest.active == record.name
    assert sorted(await keys(store)) == sorted(
        ["maps/manifest.json", f"maps/{record.name}.pmtiles"]
    )
    # Stored as it is, byte for byte, so range reads of the object equal range reads of the file.
    stored = b"".join([c async for c in await store.get(f"maps/{record.name}.pmtiles")])
    assert stored == data
    assert "Added europe-west-" in capsys.readouterr().out


async def test_add_refuses_what_is_not_pmtiles_and_stores_nothing(
    store: FileStore, tmp_path: Path
) -> None:
    junk = tmp_path / "x.pmtiles"
    junk.write_bytes(b"<html>" + b"0" * 1000)
    with pytest.raises(registry.MapsError) as exc:
        await cli.maps_add(store, str(junk), name=None, attribution=None, activate=True)
    assert exc.value.code == "not_pmtiles"

    cut = tmp_path / "cut.pmtiles"
    cut.write_bytes(make_archive()[:-30])
    with pytest.raises(registry.MapsError, match="incomplete"):
        await cli.maps_add(store, str(cut), name=None, attribution=None, activate=True)

    # A file whose header is fine but whose directory is not: found after the upload, then removed.
    bad = tmp_path / "bad.pmtiles"
    bad.write_bytes(make_archive(metadata_bytes=b"not gzip at all"))
    with pytest.raises(registry.MapsError) as exc2:
        await cli.maps_add(store, str(bad), name=None, attribution=None, activate=True)
    assert exc2.value.code == "not_pmtiles"
    assert await keys(store) == []


async def test_add_rejects_reserved_and_missing(store: FileStore, tmp_path: Path) -> None:
    src = tmp_path / "a.pmtiles"
    write_archive(src)
    with pytest.raises(registry.MapsError) as exc:
        await cli.maps_add(store, str(src), name="World", attribution=None, activate=True)
    assert exc.value.code == "invalid_name"
    with pytest.raises(registry.MapsError) as exc2:
        await cli.maps_add(
            store, str(tmp_path / "nope.pmtiles"), name=None, attribution=None, activate=True
        )
    assert exc2.value.code == "source_unreadable"


async def test_list_use_and_remove(
    store: FileStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = tmp_path / "a.pmtiles", tmp_path / "b.pmtiles"
    write_archive(a)
    write_archive(b, tiles=3)
    await cli.maps_add(store, str(a), name="alpha", attribution="Alpha data", activate=True)
    await cli.maps_add(store, str(b), name="beta", attribution=None, activate=False)
    manifest = await registry.load_manifest(store)
    alpha = next(r for r in manifest.archives.values() if r.label == "alpha")
    beta = next(r for r in manifest.archives.values() if r.label == "beta")
    assert manifest.active == alpha.name  # --no-activate left it alone
    assert alpha.attribution == "Alpha data"  # --attribution wins over the file

    capsys.readouterr()
    await cli.maps_list(store, load_bundled(DEFAULT_MAPS_DIR))
    out = capsys.readouterr().out
    assert "bundled" in out and alpha.name in out and beta.name in out
    assert next(ln for ln in out.splitlines() if alpha.name in ln).startswith("*")
    assert not next(ln for ln in out.splitlines() if beta.name in ln).startswith("*")

    await cli.maps_use(store, beta.name)
    assert (await registry.load_manifest(store)).active == beta.name
    await cli.maps_use(store, "world")
    assert (await registry.load_manifest(store)).active is None
    with pytest.raises(registry.MapsError) as exc:
        await cli.maps_use(store, "nope")
    assert exc.value.code == "unknown_archive"

    await cli.maps_use(store, alpha.name)
    await cli.maps_remove(store, alpha.name)
    after = await registry.load_manifest(store)
    assert set(after.archives) == {beta.name}
    assert after.active is None  # the active one went away: back to the world map
    assert await keys(store) == sorted([f"maps/{beta.name}.pmtiles", "maps/manifest.json"])
    with pytest.raises(registry.MapsError):
        await cli.maps_remove(store, alpha.name)


async def test_damaged_manifest_is_never_overwritten(store: FileStore, tmp_path: Path) -> None:
    await store.put("maps/manifest.json", b"{ not json")
    src = tmp_path / "a.pmtiles"
    write_archive(src)
    with pytest.raises(registry.MapsError) as exc:
        await cli.maps_add(store, str(src), name=None, attribution=None, activate=True)
    assert exc.value.code == "manifest_unreadable"
    assert await keys(store) == ["maps/manifest.json"]  # nothing uploaded either


async def test_manifest_paths_and_names_are_safe() -> None:
    assert registry.archive_key("europe-1a2b3c4d") == "maps/europe-1a2b3c4d.pmtiles"
    for bad in ("../x", "A", "a b", "a/b", "", "-a", "a" * 64):
        assert not registry.is_valid_name(bad)
    assert registry.slugify("Éire & Ísland 2026!") == "ire-sland-2026"
    assert registry.slugify("!!!") == "map"


def test_attribution_is_reduced_to_text() -> None:
    evil = {
        "attribution": '<img src=x onerror="alert(1)"><a href="http://x">&copy; Acme &amp; Co</a>'
    }
    assert registry.plain_attribution(evil) == "© Acme & Co"
    assert registry.plain_attribution({}) == registry.DEFAULT_ATTRIBUTION
    assert registry.plain_attribution({"attribution": "<b></b>"}) == registry.DEFAULT_ATTRIBUTION


@pytest.fixture
def web(tmp_path: Path) -> Iterator[str]:
    root = tmp_path / "www"
    root.mkdir()
    write_archive(root / "region.pmtiles", tiles=4)
    (root / "page.html").write_text("<html></html>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


async def test_add_from_a_url(store: FileStore, web: str) -> None:
    rc = await cli.maps_add(
        store, f"{web}/region.pmtiles?token=secret", name=None, attribution=None, activate=True
    )
    assert rc == 0
    (record,) = (await registry.load_manifest(store)).archives.values()
    assert record.label == "region"
    # No query string (it may hold a signed token) and no credentials in the recorded source.
    assert record.source == f"{web}/region.pmtiles"
    raw = b"".join([c async for c in await store.get("maps/manifest.json")])
    assert b"secret" not in raw


async def test_url_errors(store: FileStore, web: str) -> None:
    with pytest.raises(registry.MapsError) as exc:
        await cli.maps_add(
            store, f"{web}/missing.pmtiles", name=None, attribution=None, activate=True
        )
    assert exc.value.code == "download_failed"
    with pytest.raises(registry.MapsError) as exc2:
        await cli.maps_add(store, f"{web}/page.html", name=None, attribution=None, activate=True)
    assert exc2.value.code == "not_pmtiles"
    with pytest.raises(registry.MapsError):
        registry.url_source("ftp://example.test/a.pmtiles")
    assert await keys(store) == []


def test_parser() -> None:
    args = cli.build_parser().parse_args(
        ["maps", "add", "https://h/x.pmtiles", "--name", "X", "--no-activate"]
    )
    assert (args.group, args.command, args.source, args.name, args.no_activate) == (
        "maps",
        "add",
        "https://h/x.pmtiles",
        "X",
        True,
    )
    assert cli.build_parser().parse_args(["maps", "remove", "x-1"]).name == "x-1"
