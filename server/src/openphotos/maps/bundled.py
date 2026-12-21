"""The world basemap that ships with the server image (``server/assets/maps``).

``world.pmtiles`` is a zoom 0-5 cut of the Protomaps basemap (data (c) OpenStreetMap contributors,
ODbL; see ``scripts/build_world_basemap.py`` and THIRD_PARTY_NOTICES.md). ``world.json`` records
what it is: its checksum, size, zoom range, attribution and source. The archive is served from
local disk; the checksum in ``world.json`` is checked by the test suite and the build, not on every
start.
"""

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("openphotos.maps")

BUNDLED_FILE = "world.pmtiles"
BUNDLED_INFO = "world.json"
SLUG = "world"
FONTS_DIR = "fonts"


@dataclass(frozen=True, slots=True)
class Bundled:
    name: str  # "world-<first 8 hex of the sha256>": a new archive is a new URL
    path: Path
    size: int
    sha256: str
    min_zoom: int
    max_zoom: int
    bounds: tuple[float, float, float, float]
    attribution: str
    attribution_url: str
    license: str
    source: dict[str, Any]


def bundled_name(sha256: str) -> str:
    return f"{SLUG}-{sha256[:8]}"


def load_bundled(maps_dir: Path) -> Bundled | None:
    """The bundled archive, or ``None`` when the directory does not hold a consistent one."""
    info_path = maps_dir / BUNDLED_INFO
    path = maps_dir / BUNDLED_FILE
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        size = path.stat().st_size
        sha256 = str(info["sha256"])
        if size != int(info["size"]):
            log.error("%s is %d bytes, %s says %d", path, size, BUNDLED_INFO, info["size"])
            return None
        w, s, e, n = (float(v) for v in info["bounds"])
        return Bundled(
            name=bundled_name(sha256),
            path=path,
            size=size,
            sha256=sha256,
            min_zoom=int(info["minZoom"]),
            max_zoom=int(info["maxZoom"]),
            bounds=(w, s, e, n),
            attribution=str(info["attribution"]),
            attribution_url=str(info["attributionUrl"]),
            license=str(info["license"]),
            source=dict(info.get("source", {})),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.error("the bundled world basemap is unusable (%s): %s", maps_dir, type(exc).__name__)
        return None
