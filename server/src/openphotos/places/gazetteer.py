"""The offline gazetteer: coordinates to Country > Region > City, and place search (OP-025, OP-046).

``server/assets/places/places.bin`` is GeoNames data (CC BY 4.0) packed by
``scripts/build_gazetteer.py``; ``places.json`` records its checksum and sources. It is mapped into
memory read-only and never loaded into Postgres: the processes of a container share the pages, the
kernel drops them under pressure, and a lookup touches a few kilobytes. Nothing here uses the
network.

**File.** Little-endian. A 64-byte header (``HEADER``), then the sections of ``_layout`` back to
back, each padded to 4 bytes. ``n`` nodes (countries, regions and cities in one table, by
population descending, so the first search match is the biggest) and ``m`` points. A point is a
position and the city it names: every city is one, and so is every section of a city (GeoNames
``PPLX``: Shibuya, Spandau), which names the city it belongs to. That gives a large city its real
shape instead of losing its outskirts to the nearest village. Points are sorted by tenth of a
degree of latitude and then longitude, so the points near a position are a few short runs found by
bisection.

**Rules** (07-map-and-places.md section 5), in ``Gazetteer.locate``:

* The nearest point within ``CITY_KM`` gives the city; among the points within ``PREFER_KM`` in the
  same region, the most populous city wins (the City of London is London).
* Farther out, up to ``AREA_KM``, there is no city. The region and the country are given only when
  every place about as near agrees on them, so a boat between two countries gets neither, and
  Yellowstone gets "United States" rather than the state of the nearest town.
* Beyond that: nothing (open sea, ice sheets, and the (0, 0) of a camera without a fix).

A country is the nearest place's, not a surveyed border: a photo within a few kilometres of a
border can be named after the town on the other side.
"""

import math
import mmap
import struct
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

DATASET = "2026-12-20"  # the date of the GeoNames dump in places.bin
RULES = 1  # bump when ``locate`` or the build changes which place a position gets
# What ``assets.place_version`` records. Another value makes the backfill place every photo again.
PLACE_VERSION = f"{RULES}:{DATASET}"

GAZETTEER_FILE = "places.bin"
GAZETTEER_INFO = "places.json"

MAGIC = b"OPGZ"
FORMAT = 1
# magic, format, zero, nodes, points, name bytes, key bytes, dataset date
HEADER = struct.Struct("<4sHHIIII10s30x")
NONE = 0xFFFF_FFFF
SCALE = 100_000  # stored degrees: 1e-5, about a metre
BANDS_PER_DEGREE = 10
BANDS = 180 * BANDS_PER_DEGREE

CITY_KM = 30.0
PREFER_KM = 2.0
AREA_KM = 100.0
AGREE_KM = 60.0  # "about as near": at most this much farther than the nearest place
RINGS_KM = (4.0, 12.0, CITY_KM, AREA_KM)
EARTH_KM = 6371.0088
KM_PER_DEGREE = EARTH_KM * math.pi / 180

MAX_LOOKED = 10_000  # search matches examined per pass: bounds one letter with a qualifier

Kind = Literal["country", "region", "city"]
KINDS: tuple[Kind, ...] = ("country", "region", "city")


@dataclass(frozen=True, slots=True)
class Attribution:
    """The credit CC BY 4.0 asks for, shown where place names are (07 section 7)."""

    text: str
    url: str
    license: str
    license_url: str


ATTRIBUTION = Attribution(
    text="Place names from GeoNames",
    url="https://www.geonames.org/",
    license="CC-BY-4.0",
    license_url="https://creativecommons.org/licenses/by/4.0/",
)


class GazetteerError(Exception):
    """The bundled file is missing or is not one this version reads."""


# --- Text -------------------------------------------------------------------------------------

# Letters that Unicode does not decompose into a base letter and an accent, and apostrophes.
_FOLD = str.maketrans(
    {
        "ø": "o",
        "đ": "d",
        "ł": "l",
        "æ": "ae",
        "œ": "oe",
        "ı": "i",
        "þ": "th",
        "ð": "d",
        "ħ": "h",
        "ŧ": "t",
        "ə": "e",
        **dict.fromkeys("'\u2019\u2018\u02bb\u02bc`\u00b4\u02b9\u02ba", ""),
    }
)


def _word_char(c: str) -> bool:
    return c.isalnum() or unicodedata.category(c)[0] == "M"  # vowel signs of Indic scripts


def normalize(text: str) -> str:
    """The form names are searched in: case and accents folded, apostrophes dropped, any other
    punctuation a space. ``Saint-Étienne`` is ``saint etienne``. Done here because the database
    may not have ``unaccent``."""
    folded = unicodedata.normalize("NFKD", text.casefold().translate(_FOLD))
    kept = (c for c in folded if not unicodedata.combining(c))
    return " ".join("".join(c if _word_char(c) else " " for c in kept).split())


# --- Geometry ---------------------------------------------------------------------------------


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = (
        math.sin((b - a) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(h)))


def lon_reach(lat: float, km: float) -> float:
    """How many degrees of longitude a circle of ``km`` around latitude ``lat`` spans to each
    side; 180 when it holds a pole."""
    angle = km / EARTH_KM
    if abs(lat) + math.degrees(angle) >= 90:
        return 180.0
    return math.degrees(math.asin(min(1.0, math.sin(angle) / math.cos(math.radians(lat)))))


def lon_ranges(lon: float, reach: float) -> tuple[tuple[float, float], ...]:
    """``lon`` plus and minus ``reach`` as ranges within -180..180 (two across the
    antimeridian). -180 and 180 are the same meridian: a range that ends on one has the other."""
    if reach >= 180:
        return ((-180.0, 180.0),)
    west, east = lon - reach, lon + reach
    if west <= -180:
        return ((-180.0, east), (west + 360, 180.0))
    if east >= 180:
        return ((west, 180.0), (-180.0, east - 360))
    return ((west, east),)


# --- The file ---------------------------------------------------------------------------------


def _layout(n: int, m: int, names: int, keys: int) -> dict[str, tuple[str, int]]:
    """Section -> (item type, item count), in file order."""
    return {
        "id": ("I", n),  # GeoNames id
        "lat": ("i", n),
        "lon": ("i", n),
        "population": ("I", n),
        "parent": ("I", n),  # city -> region (or country), region -> country; NONE for a country
        "name_at": ("I", n + 1),
        "keys_at": ("I", n + 1),
        "by_id": ("I", n),  # node indexes in ascending id order
        "band_at": ("I", BANDS + 1),
        "point_lat": ("i", m),
        "point_lon": ("i", m),
        "point_node": ("I", m),
        "kind": ("B", n),
        "country_code": ("B", 2 * n),
        "names": ("B", names),
        # Per node: TAB, then each search key followed by TAB, then a newline.
        "keys": ("B", keys),
    }


def sections(n: int, m: int, names: int, keys: int) -> tuple[dict[str, tuple[int, int, str]], int]:
    """Section -> (start, end, item type), and the size of the whole file."""
    at = HEADER.size
    out: dict[str, tuple[int, int, str]] = {}
    for name, (code, count) in _layout(n, m, names, keys).items():
        end = at + struct.calcsize(code) * count
        out[name] = (at, end, code)
        at = end + (-end % 4)
    return out, at


def band_of(lat: float) -> int:
    return min(BANDS - 1, max(0, math.floor((lat + 90) * BANDS_PER_DEGREE)))


@dataclass(frozen=True, slots=True)
class Node:
    """A country, a region (first-level division) or a city. ``lat`` and ``lon`` of a country or
    a region are those of its largest city: a point in it, for the map."""

    index: int
    id: int
    kind: Kind
    name: str
    country_code: str
    lat: float
    lon: float
    population: int


class Gazetteer:
    """One mapped file. Safe to use from several threads (it is never written)."""

    def __init__(self, data: bytes | mmap.mmap) -> None:
        if sys.byteorder != "little":  # pragma: no cover - every supported server is
            raise GazetteerError("the gazetteer needs a little-endian machine")
        if len(data) < HEADER.size:
            raise GazetteerError("the gazetteer is truncated")
        magic, version, _, n, m, names, keys, dataset = HEADER.unpack_from(data, 0)
        if magic != MAGIC or version != FORMAT:
            raise GazetteerError("not a gazetteer of this version")
        spans, size = sections(n, m, names, keys)
        if len(data) != size:
            raise GazetteerError(f"the gazetteer is {len(data)} bytes, expected {size}")
        self.dataset = dataset.decode("ascii")
        self.count = n
        self.points = m
        self._data = data
        view = memoryview(data)

        def section(name: str) -> memoryview:
            start, end, code = spans[name]
            return view[start:end].cast(code)  # type: ignore[call-overload]

        self._id = section("id")
        self._lat, self._lon = section("lat"), section("lon")
        self._population = section("population")
        self._parent = section("parent")
        self._name_at, self._keys_at = section("name_at"), section("keys_at")
        self._by_id = section("by_id")
        self._band_at = section("band_at")
        self._point_lat, self._point_lon = section("point_lat"), section("point_lon")
        self._point_node = section("point_node")
        self._kind = section("kind")
        self._code = section("country_code")
        self._name_text = section("names")
        self._keys_start = spans["keys"][0]

    # --- Nodes ---

    def node(self, index: int) -> Node:
        return Node(
            index=index,
            id=self._id[index],
            kind=KINDS[self._kind[index]],
            name=bytes(self._name_text[self._name_at[index] : self._name_at[index + 1]]).decode(),
            country_code=bytes(self._code[2 * index : 2 * index + 2]).decode("ascii"),
            lat=self._lat[index] / SCALE,
            lon=self._lon[index] / SCALE,
            population=self._population[index],
        )

    def by_id(self, place_id: int) -> Node | None:
        at = bisect_left(self._by_id, place_id, key=self._id.__getitem__)
        if at < self.count and self._id[self._by_id[at]] == place_id:
            return self.node(self._by_id[at])
        return None

    def _chain(self, index: int) -> Iterator[int]:
        while index != NONE:
            yield index
            index = self._parent[index]

    def lineage(self, node: Node) -> list[Node]:
        """The node, then what contains it: city, region, country."""
        return [self.node(i) for i in self._chain(node.index)]

    # --- Coordinates to a place ---

    def _near(self, lat: float, lon: float, km: float) -> list[tuple[float, int]]:
        """(distance, node index) of every point within ``km``, nearest first."""
        reach = km / KM_PER_DEGREE
        ranges = [
            (math.floor(w * SCALE), math.ceil(e * SCALE))
            for w, e in lon_ranges(lon, lon_reach(lat, km))
        ]
        south, north = math.floor((lat - reach) * SCALE), math.ceil((lat + reach) * SCALE)
        out: list[tuple[float, int]] = []
        lats, lons, nodes = self._point_lat, self._point_lon, self._point_node
        for band in range(band_of(lat - reach), band_of(lat + reach) + 1):
            lo, hi = self._band_at[band], self._band_at[band + 1]
            for west, east in ranges:
                first, last = bisect_left(lons, west, lo, hi), bisect_right(lons, east, lo, hi)
                for i in range(first, last):
                    if not south <= lats[i] <= north:
                        continue
                    d = distance_km(lat, lon, lats[i] / SCALE, lons[i] / SCALE)
                    if d <= km:
                        out.append((d, nodes[i]))
        out.sort()
        return out

    def locate(self, lat: float, lon: float) -> Node | None:
        """The most specific place of a position: a city, or far from one a region or a country,
        or None. See the module text for the rules."""
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):  # also refuses NaN
            return None
        near: list[tuple[float, int]] = []
        for ring in RINGS_KM:
            near = self._near(lat, lon, ring)
            if near:
                break
        else:
            return None
        nearest, first = near[0]
        if nearest <= CITY_KM:
            best = first
            for d, i in near:
                if d > PREFER_KM:
                    break
                if self._parent[i] == self._parent[first] and i < best:  # by population
                    best = i
            return self.node(best)
        around = [set(self._chain(i)) for _, i in self._near(lat, lon, nearest + AGREE_KM)]
        agreed = set.intersection(*around)
        for i in self._chain(self._parent[first]):  # its region, then its country
            if i in agreed:
                return self.node(i)
        return None

    # --- Search ---

    def _find(self, needle: bytes, start: int, end: int) -> int:
        """Where ``needle`` is in the search keys (offsets within the section), or -1."""
        at = self._data.find(needle, self._keys_start + start, self._keys_start + end)
        return at - self._keys_start if at >= 0 else -1

    def _scan(self, needle: bytes) -> Iterator[int]:
        """Nodes whose keys hold ``needle``, most populous first. A plain scan of the mapped 10 MB:
        some 15 ms when nothing matches, and no index to keep in memory."""
        at, end = 0, self._keys_at[self.count]
        while (at := self._find(needle, at, end)) >= 0:
            index = bisect_right(self._keys_at, at) - 1
            yield index
            at = self._keys_at[index + 1]

    def _names(self, area: int, qualifier: str) -> bool:
        """Is the region or country (or the country of the region) called that: a name with a
        word that starts so, or its code?"""
        needles = (f"\t{qualifier}".encode(), f" {qualifier}".encode())
        return any(
            self._find(needle, self._keys_at[i], self._keys_at[i + 1]) >= 0
            for i in self._chain(area)
            for needle in needles
        )

    def _match(self, name: str, qualifiers: list[str], limit: int) -> list[int]:
        found: dict[int, None] = {}
        allowed: dict[int, bool] = {}  # region or country -> does it satisfy the qualifiers

        def within(index: int) -> bool:
            area = self._parent[index]
            if area not in allowed:
                allowed[area] = all(self._names(area, q) for q in qualifiers)
            return allowed[area]

        # The whole name, then a name that starts with it, then one with a word that does.
        for needle in (f"\t{name}\t", f"\t{name}", f" {name}"):
            for looked, index in enumerate(self._scan(needle.encode())):
                if looked >= MAX_LOOKED:
                    break
                if index not in found and within(index):
                    found[index] = None
                    if len(found) >= limit:
                        return list(found)
        return list(found)

    def search(self, query: str, limit: int = 10) -> list[Node]:
        """Places by name or the start of a word in it, in any case and with or without accents:
        exact names first, then the larger place first. ``paris, texas`` (or ``paris texas``)
        narrows by region or country."""
        parts = [p for p in (normalize(p) for p in query.split(",")) if p]
        if not parts or limit < 1:
            return []
        found = self._match(parts[0], parts[1:], limit)
        words = parts[0].split()
        for cut in range(len(words) - 1, 0, -1):
            if found:
                break
            name, qualifier = " ".join(words[:cut]), " ".join(words[cut:])
            found = self._match(name, [qualifier, *parts[1:]], limit)
        return [self.node(i) for i in found]


@lru_cache(maxsize=2)
def load_gazetteer(places_dir: Path) -> Gazetteer:
    """The bundled gazetteer, mapped once per process."""
    path = places_dir / GAZETTEER_FILE
    try:
        with path.open("rb") as f:
            data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError) as exc:
        raise GazetteerError(f"cannot read {path}: {type(exc).__name__}") from None
    gazetteer = Gazetteer(data)
    if gazetteer.dataset != DATASET:
        raise GazetteerError(f"{path} holds {gazetteer.dataset}, this version expects {DATASET}")
    return gazetteer
