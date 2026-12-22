"""The bundled gazetteer (OP-025): the file, coordinates to a place, and search. No database."""

import hashlib
import json
import math
import random
import time
import warnings

import pytest

from openphotos.config import DEFAULT_PLACES_DIR
from openphotos.library.filters import Filter
from openphotos.library.places import MAX_PLACE_ID, info_chain, parse_place_id
from openphotos.places import gazetteer as gz
from openphotos.places.gazetteer import (
    ATTRIBUTION,
    DATASET,
    GAZETTEER_FILE,
    GAZETTEER_INFO,
    Gazetteer,
    GazetteerError,
    distance_km,
    load_gazetteer,
    lon_ranges,
    lon_reach,
    normalize,
)

G = load_gazetteer(DEFAULT_PLACES_DIR)


class TimingReport(UserWarning):
    """Measurements printed in the warnings summary."""


def named(lat: float, lon: float) -> list[str]:
    node = G.locate(lat, lon)
    return [n.name for n in G.lineage(node)] if node is not None else []


# --- The file ---------------------------------------------------------------------------------


def test_the_file_is_the_recorded_one() -> None:
    info = json.loads((DEFAULT_PLACES_DIR / GAZETTEER_INFO).read_text("utf-8"))
    data = (DEFAULT_PLACES_DIR / GAZETTEER_FILE).read_bytes()
    assert hashlib.sha256(data).hexdigest() == info["sha256"]
    assert len(data) == info["size"]
    assert info["dataset"] == DATASET == G.dataset
    assert G.count == info["countries"] + info["regions"] + info["cities"]
    assert G.points == info["cities"] + info["sections"]
    assert (info["attribution"], info["license"]) == (ATTRIBUTION.text, "CC-BY-4.0")
    assert all(len(s["sha256"]) == 64 and "web.archive.org" in s["url"] for s in info["sources"])


def test_the_tables_are_consistent() -> None:
    previous = -1
    for index in range(0, G.count, 97):
        node = G.node(index)
        assert previous == -1 or node.population <= previous  # by population, descending
        previous = node.population
        assert G.by_id(node.id) == node
        kinds = [n.kind for n in G.lineage(node)]
        assert kinds[-1] == "country"
        assert kinds in (["country"], ["region", "country"], ["city", "country"],
                         ["city", "region", "country"])  # fmt: skip
        assert {n.country_code for n in G.lineage(node)} == {node.country_code}
        assert 0 < node.id <= MAX_PLACE_ID
    assert G.by_id(1) is None
    assert G.by_id(MAX_PLACE_ID) is None


def test_a_wrong_file_is_refused(tmp_path) -> None:  # noqa: ANN001
    data = (DEFAULT_PLACES_DIR / GAZETTEER_FILE).read_bytes()
    for bad in (b"", data[:40], data[:-1], b"XXXX" + data[4:], data[:4] + b"\x09\x00" + data[6:]):
        with pytest.raises(GazetteerError):
            Gazetteer(bad)
    with pytest.raises(GazetteerError):
        load_gazetteer(tmp_path)
    old = data[:24] + b"2020-01-01" + data[34:]
    assert Gazetteer(old).dataset == "2020-01-01"
    (tmp_path / GAZETTEER_FILE).write_bytes(old)
    with pytest.raises(GazetteerError, match="2020-01-01"):
        load_gazetteer(tmp_path)


# --- Coordinates to a place -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (48.8584, 2.2945, ["Paris", "Île-de-France", "France"]),
        (15.0100, 74.0230, ["Kānkon", "Goa", "India"]),  # Palolem beach
        # Sections of a city are the city.
        (35.6595, 139.7005, ["Tokyo", "Tokyo", "Japan"]),  # Shibuya
        (51.5007, -0.1246, ["London", "England", "United Kingdom"]),  # not the City of London
        (43.2965, 5.3698, ["Marseille", "Provence-Alpes-Côte d'Azur", "France"]),
        # Coastlines: a beach, a harbour, and an island town.
        (-33.8908, 151.2743, ["Sydney", "New South Wales", "Australia"]),  # Bondi
        (-37.0676, -12.3116, ["Edinburgh of the Seven Seas", "Tristan da Cunha", "Saint Helena"]),
        # Borders: the two sides of a bridge, and enclaves.
        (48.5734, 7.7521, ["Strasbourg", "Grand Est", "France"]),
        (48.5746, 7.8157, ["Kehl", "Baden-Wurttemberg", "Germany"]),
        (47.6633, 9.1753, ["Konstanz", "Baden-Wurttemberg", "Germany"]),
        (47.6500, 9.1750, ["Kreuzlingen", "Thurgau", "Switzerland"]),
        (41.9022, 12.4533, ["Vatican City", "Vatican"]),  # Rome is bigger and as near
        # No region: the city is directly in its country.
        (1.2834, 103.8607, ["Singapore", "Singapore"]),
        # The far north.
        (78.2232, 15.6267, ["Longyearbyen", "Svalbard", "Svalbard and Jan Mayen"]),
    ],
)
def test_known_places(lat: float, lon: float, expected: list[str]) -> None:
    assert named(lat, lon) == expected


@pytest.mark.parametrize(
    ("lat", "lon"),
    [
        (0.0, 0.0),  # a camera without a fix; also the Gulf of Guinea
        (30.0, -40.0),  # mid Atlantic
        (70.0, -40.0),  # the Greenland ice sheet
        (90.0, 0.0),
        (90.0, 180.0),
        (-90.0, 0.0),
        (-90.0, -179.9),
        (math.nan, 10.0),
        (91.0, 0.0),
        (0.0, 181.0),
    ],
)
def test_nowhere(lat: float, lon: float) -> None:
    assert G.locate(lat, lon) is None


def test_far_from_a_city_only_what_everything_near_agrees_on() -> None:
    # Off the coast of Goa: no city, and never one from across the sea.
    assert named(15.2, 73.25) == ["India"]
    # Old Faithful: the nearest town is in Montana, the geyser in Wyoming.
    assert named(44.4605, -110.8281) == ["United States"]
    # The English Channel, between two countries.
    assert named(50.2, -0.5) == []


def test_the_antimeridian() -> None:
    assert named(-16.80, 179.99)[-1] == "Fiji"
    assert named(-16.80, -179.99) == named(-16.80, 179.99)
    assert named(66.0, -179.0)[-1] == "Russia"  # the nearest places lie on both sides


def brute(lat: float, lon: float, km: float) -> set[int]:
    lats, lons = G._point_lat, G._point_lon  # pyright: ignore[reportPrivateUsage]
    reach = km / gz.KM_PER_DEGREE + 0.01
    return {
        G._point_node[i]  # pyright: ignore[reportPrivateUsage]
        for i in range(G.points)
        if abs(lats[i] / gz.SCALE - lat) <= reach
        and distance_km(lat, lon, lats[i] / gz.SCALE, lons[i] / gz.SCALE) <= km
    }


@pytest.mark.parametrize(
    ("lat", "lon", "km"),
    [
        (51.5, -0.1, 12.0),
        (-17.0, 179.95, 100.0),
        (-17.0, -179.95, 100.0),
        (65.0, 179.9, 500.0),
        (78.2, 15.6, 100.0),
        (89.5, 40.0, 1500.0),  # the circle holds the pole: every longitude
        (-89.0, 0.0, 4000.0),
    ],
)
def test_the_index_finds_what_a_full_scan_finds(lat: float, lon: float, km: float) -> None:
    near = G._near(lat, lon, km)  # pyright: ignore[reportPrivateUsage]
    assert {i for _, i in near} == brute(lat, lon, km)
    assert near == sorted(near)
    assert near  # each of these has something to find


def test_longitude_ranges() -> None:
    assert lon_ranges(10, 5) == ((5, 15),)
    assert lon_ranges(178, 5) == ((173, 180.0), (-180.0, -177))
    assert lon_ranges(-178, 5) == ((-180.0, -173), (177, 180.0))
    assert lon_ranges(175, 5) == ((170, 180.0), (-180.0, -180))  # the same meridian, twice
    assert lon_ranges(-175, 5) == ((-180.0, -170), (180, 180.0))
    assert lon_ranges(20, 180) == ((-180.0, 180.0),)
    assert lon_reach(0, gz.KM_PER_DEGREE) == pytest.approx(1, rel=1e-3)
    assert lon_reach(60, gz.KM_PER_DEGREE) == pytest.approx(2, rel=1e-2)
    assert lon_reach(89.9, 100) == 180


def test_lookup_speed() -> None:
    rng = random.Random(25)
    points = [
        (min(90.0, max(-90.0, n.lat + rng.gauss(0, 0.05))), min(180.0, max(-180.0, n.lon)))
        for n in (G.node(rng.randrange(G.count)) for _ in range(3000))
    ]
    started = time.perf_counter()
    for point in points:
        G.locate(*point)
    per_second = len(points) / (time.perf_counter() - started)
    warnings.warn(TimingReport(f"gazetteer: {per_second:.0f} lookups/s"), stacklevel=1)
    assert per_second > 500  # a guard against a scan of everything, not a target


# --- Search -----------------------------------------------------------------------------------


def test_normalize() -> None:
    assert normalize("Saint-Étienne") == "saint etienne"
    assert normalize("  ŁÓDŹ ") == "lodz"
    assert normalize("Tromsø") == "tromso"
    assert normalize("Xi’an") == normalize("xi'an") == "xian"
    assert normalize("STRASSE") == normalize("Straße")
    assert normalize("Đà Nẵng") == "da nang"
    assert normalize("東京") == "東京"
    assert normalize("!?") == ""


@pytest.mark.parametrize(
    ("query", "name", "code"),
    [
        ("sao paulo", "São Paulo", "BR"),
        ("SÃO PAULO", "São Paulo", "BR"),
        ("munchen", "Munich", "DE"),
        ("münchen", "Munich", "DE"),
        ("lodz", "Łódź", "PL"),
        ("reykjavik", "Reykjavík", "IS"),
        ("bombay", "Mumbai", "IN"),
        ("東京", "Tokyo", "JP"),
        ("москва", "Moscow", "RU"),
        ("goa", "Goa", "IN"),
        ("usa", "United States", "US"),
        ("uk", "United Kingdom", "GB"),
        ("kingdom", "United Kingdom", "GB"),  # a word inside the name
        ("hampi, india", "Hampi", "IN"),
        ("paris", "Paris", "FR"),
        ("paris, texas", "Paris", "US"),
        ("paris texas", "Paris", "US"),
    ],
)
def test_search(query: str, name: str, code: str) -> None:
    first = G.search(query)[0]
    assert (first.name, first.country_code) == (name, code)


def test_search_edges() -> None:
    assert G.search("") == []
    assert G.search(" , ") == []
    assert G.search("paris", 0) == []
    assert G.search("zzzzqqqq") == []
    assert G.search("paris, narnia") == []
    assert G.search("\t\n") == []  # the separators of the key section
    found = G.search("san", 25)
    assert len(found) == len({n.id for n in found}) == 25


# --- Ids --------------------------------------------------------------------------------------


def test_place_ids() -> None:
    assert parse_place_id("1271157") == 1271157
    assert parse_place_id("0193f3a0-0000-7000-8000-000000000001") is not None
    for bad in ("", "0", "-1", "1.5", "x", "99999999999", str(MAX_PLACE_ID + 1), "٣", "none"):
        assert parse_place_id(bad) is None, bad


def test_info_chain() -> None:
    node = G.locate(48.8584, 2.2945)
    assert node is not None
    city, region, country = info_chain(G, node)
    assert (city.region_id, city.country_id) == (region.id, country.id)
    assert (region.region_id, region.country_id) == (None, country.id)
    assert (country.region_id, country.country_id) == (None, None)
    assert city.parent_id == region.id


def test_the_filter_text_names_the_places() -> None:
    texts = {
        f.canonical()
        for f in (
            Filter(),
            Filter(places=(1,)),
            Filter(places=(2,)),
            Filter(place_none=True),
            Filter(place_unnamed=True),
        )
    }
    assert len(texts) == 5
    assert Filter(places=(1, 2)).canonical() == Filter(places=(2, 1)).canonical()
