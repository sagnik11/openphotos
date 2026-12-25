"""The shared filter model without a database (OP-036): request validation and its error types,
the query-string form, cursors per order, ETag inputs, and that every filter and order compiles
to SQL."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import pytest
from fastapi import FastAPI, Query
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from openphotos.api.filters import FilterBody, FilterParams
from openphotos.api.library import AssetListParams, AssetQuery
from openphotos.api.main import validation_errors
from openphotos.api.timeline import IndexQuery
from openphotos.db.models import Asset
from openphotos.ids import uuid7
from openphotos.library import facets, filters, timeline
from openphotos.library.filters import BBox, Circle, Filter
from openphotos.library.listing import (
    BadCursor,
    _after,  # pyright: ignore[reportPrivateUsage]
    encode_sort_cursor,
)

VIEWER = uuid.UUID(int=1)


def types(exc: ValidationError) -> set[str]:
    return {e["type"] for e in exc.errors()}


def test_every_model_refuses_unknown_fields() -> None:
    for model in (FilterBody, AssetQuery, IndexQuery):
        with pytest.raises(ValidationError) as caught:
            model.model_validate({"colour": "red"})
        assert types(caught.value) == {"extra_forbidden"}


def test_the_value_errors_have_their_own_types() -> None:
    cases: dict[str, dict[str, Any]] = {
        "invalid_month": {"months": ["2024-13"]},
        "invalid_on_this_day": {"onThisDay": "02-30"},
        "date_range_inverted": {"takenFrom": "2024-02-01", "takenTo": "2024-01-01"},
        "invalid_bbox": {"bbox": {"west": 0, "south": 10, "east": 5, "north": -10}},
        "literal_error": {"kinds": ["live"]},
        "greater_than_equal": {"years": [0]},
        "too_long": {"kinds": ["photo", "video", "raw", "screenshot", "photo"]},
        "uuid_parsing": {"albumIds": ["nope"]},
        "datetime_from_date_parsing": {"takenFrom": "yesterday"},
    }
    for expected, body in cases.items():
        with pytest.raises(ValidationError) as caught:
            FilterBody.model_validate(body)
        assert expected in types(caught.value) or (
            expected == "datetime_from_date_parsing" and "datetime_parsing" in types(caught.value)
        ), (expected, caught.value.errors())
    with pytest.raises(ValidationError) as caught:
        FilterBody.model_validate({"bbox": {"west": 0, "south": 0, "east": 1, "north": 91}})
    assert "less_than_equal" in types(caught.value)
    with pytest.raises(ValidationError) as caught:
        IndexQuery.model_validate({"sort": "random"})
    assert "literal_error" in types(caught.value)
    with pytest.raises(ValidationError) as caught:
        FilterBody.model_validate({"takenFrom": "2024-01-01T10:00:00+02:00"})
    assert types(caught.value) == {"timezone_naive"}


def test_valid_edges() -> None:
    body = FilterBody.model_validate(
        {
            "onThisDay": "02-29",
            "months": ["2024-12", "0001-01"],
            "years": [1, 9998],
            "bbox": {"west": 170, "south": -10, "east": -170, "north": 10},  # antimeridian
            "fileTypes": [" Image/JPEG "],
            "lenses": [""],
        }
    )
    flt = body.to_filter()
    assert flt.file_types == ("image/jpeg",)
    assert flt.bbox == BBox(170, -10, -170, 10)
    assert flt.lenses == ("",)


def test_earlier_names_fold_into_the_lists() -> None:
    a, b = uuid7(), uuid7()
    flt = FilterBody.model_validate(
        {"albumId": str(a), "albumIds": [str(b), str(a)], "kind": "video", "kinds": ["raw"]}
    ).to_filter()
    assert flt.albums == (b, a)
    assert flt.kinds == ("raw", "video")
    assert flt.album_id is None  # two albums
    assert Filter(albums=(a,)).album_id == a


def test_canonical_ignores_order_and_case() -> None:
    a, b = uuid7(), uuid7()
    one = Filter(albums=(a, b), years=(2024, 2023), camera_makes=("Sony", "Canon"), q="IMG")
    two = Filter(albums=(b, a), years=(2023, 2024), camera_makes=("Canon", "Sony"), q="img")
    assert one.canonical() == two.canonical()
    assert one.canonical() != Filter(albums=(a,), years=(2023, 2024)).canonical()
    me = uuid7()
    tag = timeline.index_etag(me, one, {me: 1})
    assert tag == timeline.index_etag(me, two, {me: 1})
    assert tag != timeline.index_etag(me, one, {me: 1}, "uploaded-desc")
    assert tag != timeline.index_etag(me, Filter(bbox=BBox(0, 0, 1, 1)), {me: 1})
    assert Filter(has_location=True).canonical() != Filter(has_location=False).canonical()
    assert Filter(has_location=None).canonical() != Filter(has_location=False).canonical()


def make_app() -> TestClient:
    app = FastAPI()
    app.add_exception_handler(RequestValidationError, validation_errors)  # type: ignore[arg-type]

    @app.get("/list")
    def listing(params: Annotated[AssetListParams, Query()]) -> dict[str, Any]:
        flt = params.to_filter()
        return {
            "years": flt.years,
            "albums": [str(a) for a in flt.albums],
            "bbox": flt.bbox and flt.bbox.__dict__,
            "sort": params.sort,
            "limit": params.limit,
            "favorite": flt.favorite,
            "includeRawPairs": flt.include_raw_pairs,
            "kinds": flt.kinds,
            "camera": flt.camera_models,
        }

    @app.get("/plain")
    def plain(params: Annotated[FilterParams, Query()]) -> dict[str, Any]:
        return {"q": params.q}

    return TestClient(app)


def test_the_query_string_form() -> None:
    client = make_app()
    album = uuid7()
    r = client.get(
        "/list",
        params=[
            ("years", "2023"),
            ("years", "2024"),
            ("album", str(album)),
            ("bbox", "-10.5,20,30,40.25"),
            ("sort", "size-desc"),
            ("limit", "5"),
            ("favorite", "true"),
            ("includeRawPairs", "1"),
            ("kinds", "video"),
            ("cameraModels", "EOS R5, Mark II"),  # a comma belongs to the value
        ],
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "years": [2023, 2024],
        "albums": [str(album)],
        "bbox": {"west": -10.5, "south": 20.0, "east": 30.0, "north": 40.25},
        "sort": "size-desc",
        "limit": 5,
        "favorite": True,
        "includeRawPairs": True,
        "kinds": ["video"],
        "camera": ["EOS R5, Mark II"],
    }
    defaults = client.get("/list").json()
    assert defaults["sort"] == "taken-desc"
    assert defaults["limit"] == 100


def test_the_query_string_is_validated_too() -> None:
    client = make_app()
    unknown = client.get("/list", params={"bogus": "1"})
    assert unknown.status_code == 200  # unknown parameters of a GET are ignored
    bad = client.get("/list", params={"sort": "nope", "bbox": "1,2,3", "months": "2024-13"})
    assert bad.status_code == 422
    found = {(e["loc"][-1], e["type"]) for e in bad.json()["detail"]}
    assert found == {
        ("sort", "literal_error"),
        ("bbox", "invalid_bbox"),
        ("months", "invalid_month"),
    }
    assert client.get("/list", params={"limit": "0"}).status_code == 422
    assert client.get("/list", params={"limit": "501"}).status_code == 422


# --- Cursors ----------------------------------------------------------------------------------


def asset(**over: Any) -> Asset:
    values: dict[str, Any] = {
        "id": uuid.UUID("018f0000-0000-7000-8000-000000000001"),
        "file_name": "IMG_0001.jpg",
        "bytes": 1234,
        "taken_at_sort": datetime(2024, 5, 1, 9, 0, 0, 123456),
        "uploaded_at": datetime(2026, 12, 1, 12, 0, 0, 5, tzinfo=UTC),
    }
    return Asset(**{**values, **over})


def test_cursors_per_order() -> None:
    a = asset()
    for sort in filters.SORTS:
        cursor = encode_sort_cursor(sort, a)
        _after(sort, cursor)  # decodes
    # The default order's cursor is the one the listing always issued.
    assert encode_sort_cursor("taken-desc", a) == encode_sort_cursor("taken-asc", a)
    import base64
    import json

    raw = json.loads(base64.urlsafe_b64decode(encode_sort_cursor("size-asc", a) + "=="))
    assert raw == [1234, str(a.id)]
    raw = json.loads(base64.urlsafe_b64decode(encode_sort_cursor("uploaded-desc", a) + "=="))
    assert raw[0] == "2026-12-01T12:00:00.000005+00:00"
    # A cursor of another order does not decode as this one.
    for sort, cursor_of in (
        ("size-desc", "taken-desc"),
        ("taken-desc", "uploaded-desc"),
        ("uploaded-desc", "taken-desc"),
        ("name-asc", "size-asc"),
        ("size-asc", "name-asc"),
    ):
        with pytest.raises(BadCursor):
            _after(sort, encode_sort_cursor(cursor_of, a))
    for junk in ("", "abc", "W10", "WzEsMiwzXQ"):
        for sort in filters.SORTS:
            with pytest.raises(BadCursor):
                _after(sort, junk)


# --- SQL --------------------------------------------------------------------------------------

EVERYTHING = Filter(
    favorite=True,
    albums=(uuid7(), uuid7()),
    q="img_%",
    taken_from=datetime(2024, 1, 1),
    taken_to=datetime(2025, 1, 1),
    years=(2023,),
    months=("2024-12",),
    on_this_day="12-20",
    kinds=("photo", "video", "raw", "screenshot"),
    camera_makes=("Canon",),
    camera_models=("EOS R5",),
    lenses=("RF24-70mm",),
    has_location=True,
    bbox=BBox(170, -10, -170, 10),
    places=(3017382, 2988507),
    personal_places=(uuid7(),),
    circles=(Circle(-16.8, 179.99, 5000),),
    place_none=True,
    place_unnamed=True,
    file_types=("image/jpeg",),
    orientations=("landscape", "portrait", "square", "panorama"),
    uploaded_by=(uuid7(),),
    people=(uuid7(), uuid7()),
    people_all=True,
    tags=(uuid7(), uuid7()),
    tags_all=True,
)


def sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_every_filter_and_order_compiles() -> None:
    for flt in (Filter(), EVERYTHING):
        for sort in filters.SORTS:
            text = sql(timeline.index_select(VIEWER, flt, sort))
            assert "ORDER BY" in text
        assert "WITH r AS" in sql(facets._statement(VIEWER, flt))  # pyright: ignore[reportPrivateUsage]
        sql(facets._album_statement(VIEWER, uuid7(), flt))  # pyright: ignore[reportPrivateUsage]


def test_the_predicates_stay_where_the_indexes_are() -> None:
    names = set(filters.facet_conditions(VIEWER, EVERYTHING))
    assert names == set(filters.FACETS) - {"album"}
    assert filters.facet_conditions(VIEWER, Filter()) == {}
    # A year is a range on the timeline key, not a function of it.
    text = sql(filters.facet_conditions(VIEWER, Filter(years=(2024,)))["date"])
    assert "EXTRACT" not in text.upper()
    # Only the selected facets set a bit in the facet statement.
    plain = sql(facets._statement(VIEWER, Filter()))  # pyright: ignore[reportPrivateUsage]
    assert "CAST(%(param_1)s::INTEGER AS INTEGER)" in plain or "AS miss" in plain


def test_every_location_condition_is_limited_to_what_the_viewer_may_know() -> None:
    """OP-063: coordinates are only ever tested together with ``location_visible``."""
    rule = sql(filters.location_visible(VIEWER)).split("%")[0]
    for flt in (
        Filter(has_location=True),
        Filter(has_location=False),
        Filter(bbox=BBox(0, 0, 1, 1)),
        Filter(bbox=BBox(170, 0, -170, 1)),
    ):
        text = sql(filters.facet_conditions(VIEWER, flt)["location"])
        assert rule in text and "gps_lat" in text
    for flt in (
        Filter(places=(1,)),
        Filter(place_none=True),
        Filter(place_unnamed=True),
        Filter(personal_places=(uuid.UUID(int=1),), circles=(Circle(1.0, 2.0, 100),)),
    ):
        assert rule in sql(filters.facet_conditions(VIEWER, flt)["place"])
    # A personal place that was not found selects nothing, rather than everything.
    unknown = Filter(personal_places=(uuid.UUID(int=1),))
    assert sql(filters.facet_conditions(VIEWER, unknown)["place"]) == "false"


def test_facet_bits_are_distinct() -> None:
    bits = list(facets.BIT.values())
    assert len(set(bits)) == len(bits)
    assert set(facets.BIT) == set(filters.FACETS) - {"album"}
