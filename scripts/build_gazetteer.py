#!/usr/bin/env python3
"""Pack GeoNames data into the gazetteer the server image ships (OP-025, OP-046).

This is how ``server/assets/places/places.bin`` and ``places.json`` were made. It needs only the
standard library and ``openphotos.places.gazetteer`` (the file format and the name folding), so
run it inside ``server/``::

    cd server
    uv run python ../scripts/build_gazetteer.py --cache <directory for the downloads>

GeoNames replaces its dumps in place every day and keeps no old ones, so a plain URL cannot be
pinned. ``SOURCES`` therefore names the Internet Archive's copies by timestamp, each with its
SHA-256: the script downloads what the cache lacks, refuses anything whose checksum differs, and
writes the same bytes every time. (The search keys follow the Unicode version of the Python that
runs it; ``places.json`` records that version.)

To update: pick newer captures (https://web.archive.org/cdx/search/cdx?url=<file URL>), change
``SOURCES`` here and ``DATASET`` in ``gazetteer.py`` together, run the script and commit both
files. Servers then place their existing photos again in the background.

What it keeps:

* ``countryInfo.txt``: every country, with its ISO codes and a few everyday names as search keys.
* ``admin1CodesASCII.txt``: the regions (first-level divisions) that have a place in them.
* ``cities500.zip``: populated places with 500 people or more, and seats of divisions. Abandoned,
  destroyed and historical ones are dropped. A section of a city (``PPLX``, ``PPLA5``, and the
  numbered districts of Paris and Marseille) is not a city of its own: it becomes one more point
  of the city it belongs to, the nearest larger place in its region for the size of that place.
* Alternate names, as search keys only: all in Latin script, and other scripts for places of
  15 000 people or more.
"""

import argparse
import hashlib
import json
import math
import re
import struct
import sys
import unicodedata
import urllib.request
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from openphotos.places import gazetteer as gz

ARCHIVE = "https://web.archive.org/web/{stamp}id_/https://download.geonames.org/export/dump/{file}"
SOURCES = {
    "cities500.zip": (
        "20261220025839",
        "3f832b32e414194bee9e98e9c78a592f1397e8f3dc6cb4bfd703d7cd79588e7a",
    ),
    "admin1CodesASCII.txt": (
        "20261215122921",
        "2e4867f5397acb056ea26377601b57af37cb4c81399770225018e9e439e91ad3",
    ),
    "countryInfo.txt": (
        "20261118110012",
        "79f8f59ea01cbb40438bf1856dd6c2ff201f03f8fc72d0530b2646aaf603ef04",
    ),
}
USER_AGENT = "openphotos-build-gazetteer/1.0"
OUT = Path(__file__).resolve().parent.parent / "server" / "assets" / "places"

GONE = {"PPLH", "PPLQ", "PPLW", "PPLCH"}  # historical, abandoned, destroyed, former capital
SECTIONS = {"PPLX", "PPLA5"}
NUMBERED = re.compile(r"^(\D+) \d\d\b")  # "Paris 15 Vaugirard", "Marseille 05"
SECTION_KM = 35.0
OTHER_SCRIPTS_FROM = 15_000  # population
MAX_KEY = 60  # characters
# What people type for a country besides its name and ISO codes (which GeoNames lists).
ALIASES = {
    "US": ("america", "united states of america"),
    "GB": ("uk", "great britain", "britain"),
    "AE": ("emirates",),
    "CZ": ("czech republic",),
    "TR": ("turkey",),
    "NL": ("holland", "netherlands"),
    "CI": ("cote d ivoire",),
    "MM": ("burma",),
}


@dataclass
class Entry:
    id: int
    kind: str
    name: str
    code: str
    lat: float
    lon: float
    population: int
    parent: "Entry | None" = None
    keys: set[str] = field(default_factory=set)
    index: int = -1


def fetch(name: str, cache: Path) -> bytes:
    stamp, sha256 = SOURCES[name]
    path = cache / name
    if not path.exists():
        url = ARCHIVE.format(stamp=stamp, file=name)
        print(f"downloading {url}", file=sys.stderr)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
        with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310 - https above
            path.write_bytes(response.read())
    data = path.read_bytes()
    found = hashlib.sha256(data).hexdigest()
    if found != sha256:
        raise SystemExit(f"{path}: sha256 is {found}, expected {sha256}")
    return data


def table(data: bytes) -> list[list[str]]:
    lines = data.decode("utf-8").split("\n")
    return [line.rstrip("\r").split("\t") for line in lines if line and not line.startswith("#")]


def is_latin(key: str) -> bool:
    return all(ord(c) < 0x250 for c in key)


def influence(section: Entry, city: Entry) -> float:
    """How far the section is from the city, in units of the radius a city of that population
    has: a suburb belongs to the big city 12 km away before the small town 6 km away."""
    radius_km = max(0.5, 0.0175 * math.sqrt(max(city.population, 1)))
    return gz.distance_km(section.lat, section.lon, city.lat, city.lon) / radius_km


def assign_sections(sections: list[Entry], cities: list[Entry]) -> dict[int, Entry]:
    """Section id -> the city it is part of. A section with no such city is left out."""
    by_region: dict[int, list[Entry]] = defaultdict(list)
    for city in cities:
        by_region[id(city.parent)].append(city)
    out: dict[int, Entry] = {}
    for section in sections:
        best: tuple[float, int, Entry] | None = None
        named = NUMBERED.match(section.name)
        for city in by_region[id(section.parent)]:
            if city.population < section.population or abs(city.lat - section.lat) > 0.4:
                continue
            km = gz.distance_km(section.lat, section.lon, city.lat, city.lon)
            if km > SECTION_KM:
                continue
            if named and city.name == named[1]:
                best = (0.0, city.id, city)
                break
            candidate = (influence(section, city), city.id, city)
            if best is None or candidate[:2] < best[:2]:
                best = candidate
        if best is not None and best[0] <= 2.0:
            out[section.id] = best[2]
    return out


def read(cache: Path) -> tuple[list[Entry], list[tuple[float, float, Entry]], dict[str, int]]:
    countries: dict[str, Entry] = {}
    for row in table(fetch("countryInfo.txt", cache)):
        code = row[0]
        country = Entry(int(row[16]), "country", row[4], code, 0, 0, int(row[7] or 0))
        country.keys = {code.lower(), row[1].lower(), gz.normalize(row[4])}
        country.keys |= {gz.normalize(a) for a in ALIASES.get(code, ())}
        countries[code] = country

    regions: dict[str, Entry] = {}
    for code, name, ascii_name, place_id in table(fetch("admin1CodesASCII.txt", cache)):
        cc, _, short = code.partition(".")
        region = Entry(int(place_id), "region", name, cc, 0, 0, 0, countries[cc])
        region.keys = {gz.normalize(name), gz.normalize(ascii_name)}
        if short.isalpha():  # "il" for Illinois, "eng" for England; not the numbered FIPS codes
            region.keys.add(short.lower())
        regions[code] = region

    cities: list[Entry] = []
    sections: list[Entry] = []
    with zipfile.ZipFile(BytesIO(fetch("cities500.zip", cache))) as archive:
        rows = table(archive.read("cities500.txt"))
    for row in rows:
        feature, cc = row[7], row[8]
        if feature in GONE:
            continue
        parent = regions.get(f"{cc}.{row[10]}") or countries[cc]
        population = int(row[14])
        city = Entry(
            int(row[0]), "city", row[1], cc, float(row[4]), float(row[5]), population, parent
        )
        city.keys = {gz.normalize(row[1]), gz.normalize(row[2])}
        for alternate in row[3].split(","):
            key = gz.normalize(alternate)
            if is_latin(key) or population >= OTHER_SCRIPTS_FROM:
                city.keys.add(key)
        is_section = feature in SECTIONS or NUMBERED.match(row[1])
        (sections if is_section else cities).append(city)

    belongs = assign_sections(sections, cities)
    cities += [s for s in sections if s.id not in belongs]  # a place in its own right after all
    points = [(c.lat, c.lon, c) for c in cities]
    points += [(s.lat, s.lon, belongs[s.id]) for s in sections if s.id in belongs]

    # A region's size is its places'; its position (and a country's) is its largest place's.
    largest: dict[int, Entry] = {}
    for city in cities:
        above = city.parent
        while above is not None:
            if above.kind == "region":
                above.population += city.population
            top = largest.get(above.id)
            if top is None or (city.population, -city.id) > (top.population, -top.id):
                largest[above.id] = city
            above = above.parent
    areas = [a for a in (*countries.values(), *regions.values()) if a.id in largest]
    for area in areas:
        area.lat, area.lon = largest[area.id].lat, largest[area.id].lon
    counts = {
        "countries": sum(a.kind == "country" for a in areas),
        "regions": sum(a.kind == "region" for a in areas),
        "cities": len(cities),
        "sections": len(belongs),
    }
    return [*areas, *cities], points, counts


def pack(nodes: list[Entry], points: list[tuple[float, float, Entry]]) -> bytes:
    rank = {"country": 0, "region": 1, "city": 2}
    nodes.sort(key=lambda e: (-e.population, rank[e.kind], e.id))
    for index, node in enumerate(nodes):
        node.index = index
    if len({e.id for e in nodes}) != len(nodes):
        raise SystemExit("two places share an id")

    names, name_at = bytearray(), [0]
    keys, keys_at = bytearray(), [0]
    for node in nodes:
        names += node.name.encode()
        name_at.append(len(names))
        kept = sorted(k for k in node.keys if k and len(k) <= MAX_KEY)
        keys += ("\t" + "".join(f"{k}\t" for k in kept) + "\n").encode()
        keys_at.append(len(keys))

    def scaled(degrees: float) -> int:
        return round(degrees * gz.SCALE)

    placed = sorted(
        (gz.band_of(lat), scaled(lon), scaled(lat), city.index) for lat, lon, city in points
    )
    band_at = [0] * (gz.BANDS + 1)
    for band, *_ in placed:
        band_at[band + 1] += 1
    for band in range(gz.BANDS):
        band_at[band + 1] += band_at[band]

    values: dict[str, bytes | bytearray | list[int]] = {
        "id": [e.id for e in nodes],
        "lat": [scaled(e.lat) for e in nodes],
        "lon": [scaled(e.lon) for e in nodes],
        "population": [e.population for e in nodes],
        "parent": [e.parent.index if e.parent else gz.NONE for e in nodes],
        "name_at": name_at,
        "keys_at": keys_at,
        "by_id": [e.index for e in sorted(nodes, key=lambda e: e.id)],
        "band_at": band_at,
        "point_lat": [p[2] for p in placed],
        "point_lon": [p[1] for p in placed],
        "point_node": [p[3] for p in placed],
        "kind": bytes(gz.KINDS.index(e.kind) for e in nodes),  # type: ignore[arg-type]
        "country_code": "".join(e.code for e in nodes).encode("ascii"),
        "names": names,
        "keys": keys,
    }
    sizes = (len(nodes), len(points), len(names), len(keys))
    spans, total = gz.sections(*sizes)
    out = bytearray(total)
    gz.HEADER.pack_into(out, 0, gz.MAGIC, gz.FORMAT, 0, *sizes, gz.DATASET.encode("ascii"))
    for name, (start, end, code) in spans.items():
        value = values[name]
        if isinstance(value, list):
            value = struct.pack(f"<{len(value)}{code}", *value)
        if len(value) != end - start:
            raise SystemExit(f"section {name} has the wrong size")
        out[start:end] = value
    return bytes(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--cache", type=Path, required=True, help="where the downloads are kept")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)

    stamp = SOURCES["cities500.zip"][0]
    if f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}" != gz.DATASET:
        raise SystemExit("DATASET in gazetteer.py is not the date of the cities500.zip capture")
    nodes, points, counts = read(args.cache)
    data = pack(nodes, points)
    gz.Gazetteer(data)  # it reads back
    (args.out / gz.GAZETTEER_FILE).write_bytes(data)
    info = {
        "file": gz.GAZETTEER_FILE,
        "dataset": gz.DATASET,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        **counts,
        "attribution": gz.ATTRIBUTION.text,
        "attributionUrl": gz.ATTRIBUTION.url,
        "license": gz.ATTRIBUTION.license,
        "licenseUrl": gz.ATTRIBUTION.license_url,
        "builtBy": "scripts/build_gazetteer.py",
        "unicode": unicodedata.unidata_version,
        "sources": [
            {"url": ARCHIVE.format(stamp=stamp, file=name), "sha256": sha256}
            for name, (stamp, sha256) in SOURCES.items()
        ],
    }
    text = json.dumps(info, indent=2, ensure_ascii=False) + "\n"
    (args.out / gz.GAZETTEER_INFO).write_bytes(text.encode())
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
