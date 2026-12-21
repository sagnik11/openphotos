#!/usr/bin/env python3
"""Cut the low-zoom part of a Protomaps basemap build into the archive the server image ships.

This is how ``server/assets/maps/world.pmtiles`` was made (OP-044). It reads the source over HTTP
range requests, so only the few megabytes it keeps are downloaded, copies every tile up to
``--max-zoom`` byte for byte (no re-encoding) and writes a new PMTiles v3 archive with a fresh
directory, header and metadata. It needs nothing but the standard library and
``openphotos.maps.pmtiles`` (run it with ``uv run`` inside ``server/``)::

    cd server
    uv run python ../scripts/build_world_basemap.py \\
        --source https://build.protomaps.com/20261221.pmtiles \\
        --out assets/maps/world.pmtiles
    # then update server/assets/maps/world.json with the printed sha256 and size

Tiles of zoom 0..z are exactly the tile ids below ``(4**(z+1) - 1) / 3``: PMTiles orders tiles by
a Hilbert curve that visits every zoom level in turn. That makes the cut a prefix of the source's
tile ids, and for a clustered archive (the Protomaps builds are) a prefix of its tile data too.

The source (Protomaps basemap, data (c) OpenStreetMap contributors under the ODbL, plus Natural
Earth, public domain) is a daily build and the host keeps only the latest few, so the result is
committed with a checksum instead of being rebuilt in CI. See docs/self-hosting.md "Maps".
"""

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

from openphotos.maps import pmtiles as pm

USER_AGENT = "openphotos-build-world-basemap/1.0"
CHUNK = 8 * 1024 * 1024
LEAF_ENTRIES = 1024  # entries per leaf directory when the root does not fit in the first 16 KiB


def fetch(url: str, offset: int, length: int) -> bytes:
    req = urllib.request.Request(  # noqa: S310 - https only, checked in main()
        url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={offset}-{offset + length - 1}"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 - https URL from the CLI
        if resp.status != 206:
            raise SystemExit(f"{url} does not support range requests (status {resp.status})")
        data = resp.read()
    if len(data) != length:
        raise SystemExit(f"short read at {offset}: wanted {length}, got {len(data)}")
    return data


def max_tile_id(max_zoom: int) -> int:
    return (4 ** (max_zoom + 1) - 1) // 3 - 1


def collect(url: str, h: pm.Header, last_id: int) -> list[pm.Entry]:
    """Every tile entry with ``tile_id <= last_id``, run lengths clipped, in order."""
    root = pm.decode_directory(
        pm.decompress(
            fetch(url, h.root_offset, h.root_length), h.internal_compression, limit=1 << 26
        )
    )
    tiles: list[pm.Entry] = []

    def walk(entries: list[pm.Entry], bound: int) -> None:
        for i, e in enumerate(entries):
            if e.tile_id > last_id:
                return
            if e.run_length == 0:
                nxt = entries[i + 1].tile_id if i + 1 < len(entries) else bound
                if nxt <= e.tile_id:
                    continue
                raw = fetch(url, h.leaf_offset + e.offset, e.length)
                leaf = pm.decode_directory(
                    pm.decompress(raw, h.internal_compression, limit=1 << 26)
                )
                walk(leaf, nxt)
            else:
                run = min(e.run_length, last_id - e.tile_id + 1)
                tiles.append(pm.Entry(e.tile_id, e.offset, e.length, run))

    walk(root, 1 << 62)
    return tiles


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--source", required=True, help="URL of a Protomaps basemap .pmtiles build")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--max-zoom", type=int, default=6)
    args = ap.parse_args()
    url: str = args.source
    if not url.startswith("https://"):
        raise SystemExit("--source must be an https:// URL")

    h = pm.parse_header(fetch(url, 0, pm.HEADER_BYTES))
    if h.tile_type != pm.TILE_TYPE_MVT or h.tile_compression != pm.COMPRESSION_GZIP:
        raise SystemExit("the source must hold gzip-compressed vector tiles")
    last_id = max_tile_id(args.max_zoom)
    tiles = collect(url, h, last_id)
    print(f"{len(tiles)} tile entries up to zoom {args.max_zoom}", file=sys.stderr)

    # Unique tile bodies in source order, copied back to back.
    unique = sorted({(t.offset, t.length) for t in tiles})
    new_offset: dict[int, int] = {}
    cursor = 0
    for offset, length in unique:
        new_offset[offset] = cursor
        cursor += length
    data_length = cursor
    entries = [pm.Entry(t.tile_id, new_offset[t.offset], t.length, t.run_length) for t in tiles]

    meta = json.loads(
        pm.decompress(
            fetch(url, h.metadata_offset, h.metadata_length), h.internal_compression, limit=1 << 24
        )
    )
    meta["name"] = "OpenPhotos world basemap"
    meta["description"] = (
        f"Zoom 0-{args.max_zoom} of the Protomaps basemap, cut from {url.rsplit('/', 1)[-1]}. "
        "Basemap layers derived from OpenStreetMap and Natural Earth."
    )
    meta["maxzoom"] = str(args.max_zoom)
    for key in [k for k in meta if k.startswith("planetiler:") and k != "planetiler:version"]:
        if not key.startswith("planetiler:osm:osmosisreplicationtime"):
            del meta[key]
    meta_blob = pm.compress(json.dumps(meta, separators=(",", ":"), sort_keys=True).encode())

    root_blob = pm.compress(pm.encode_directory(entries))
    leaves = b""
    if len(root_blob) > pm.ROOT_FETCH_BYTES - pm.HEADER_BYTES:
        root_entries: list[pm.Entry] = []
        for i in range(0, len(entries), LEAF_ENTRIES):
            part = entries[i : i + LEAF_ENTRIES]
            blob = pm.compress(pm.encode_directory(part))
            root_entries.append(pm.Entry(part[0].tile_id, len(leaves), len(blob), 0))
            leaves += blob
        root_blob = pm.compress(pm.encode_directory(root_entries))
        if len(root_blob) > pm.ROOT_FETCH_BYTES - pm.HEADER_BYTES:
            raise SystemExit("the root directory still does not fit in 16 KiB; use bigger leaves")

    root_offset = pm.HEADER_BYTES
    meta_offset = root_offset + len(root_blob)
    leaf_offset = meta_offset + len(meta_blob)
    data_offset = leaf_offset + len(leaves)
    header = pm.Header(
        root_offset, len(root_blob), meta_offset, len(meta_blob),
        leaf_offset, len(leaves), data_offset, data_length,
        sum(t.run_length for t in tiles), len(tiles), len(unique),
        True, pm.COMPRESSION_GZIP, pm.COMPRESSION_GZIP, pm.TILE_TYPE_MVT,
        0, args.max_zoom,
        h.min_lon_e7, h.min_lat_e7, h.max_lon_e7, h.max_lat_e7,
        0, 0, 0,
    )  # fmt: skip

    args.out.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with args.out.open("wb") as out:

        def emit(b: bytes) -> None:
            out.write(b)
            digest.update(b)

        emit(header.pack())
        emit(root_blob)
        emit(meta_blob)
        emit(leaves)
        # Fetch bodies in runs of adjacent tiles (all of them, in a clustered source).
        i = 0
        while i < len(unique):
            start_off, length = unique[i]
            end_off = start_off + length
            j = i + 1
            while j < len(unique) and unique[j][0] == end_off and end_off - start_off < CHUNK:
                end_off += unique[j][1]
                j += 1
            emit(fetch(url, h.data_offset + start_off, end_off - start_off))
            i = j

    size = args.out.stat().st_size
    print(json.dumps({"sha256": digest.hexdigest(), "size": size}), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
