"""A tiny valid PMTiles archive for the maps tests (the real writer is in ``scripts/``)."""

import json
from pathlib import Path

from openphotos.maps import pmtiles as pm


def make_archive(
    tiles: int = 5,
    *,
    tile_type: int = pm.TILE_TYPE_MVT,
    metadata: dict[str, object] | None = None,
    metadata_bytes: bytes | None = None,
    max_zoom: int = 3,
    bounds: tuple[int, int, int, int] = (-1_800_000_000, -850_000_000, 1_800_000_000, 850_000_000),
) -> bytes:
    bodies = [bytes([i]) * (50 + i) for i in range(tiles)]
    entries: list[pm.Entry] = []
    offset = 0
    for i, body in enumerate(bodies):
        entries.append(pm.Entry(i, offset, len(body), 1))
        offset += len(body)
    root = pm.compress(pm.encode_directory(entries))
    meta = metadata_bytes
    if meta is None:
        doc = metadata if metadata is not None else {"attribution": '<a href="x">&copy; Test</a>'}
        meta = pm.compress(json.dumps(doc).encode())
    data = b"".join(bodies)
    root_offset = pm.HEADER_BYTES
    meta_offset = root_offset + len(root)
    data_offset = meta_offset + len(meta)
    header = pm.Header(
        root_offset, len(root), meta_offset, len(meta), data_offset, 0, data_offset, len(data),
        tiles, tiles, tiles, True, pm.COMPRESSION_GZIP, pm.COMPRESSION_GZIP, tile_type,
        0, max_zoom, bounds[0], bounds[1], bounds[2], bounds[3], 0, 0, 0,
    )  # fmt: skip
    return header.pack() + root + meta + data


def write_archive(path: Path, **kwargs: object) -> bytes:
    data = make_archive(**kwargs)  # type: ignore[arg-type]
    path.write_bytes(data)
    return data
