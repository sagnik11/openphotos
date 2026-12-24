"""Vectors as they are stored, and the arithmetic of the cost. No database."""

import uuid

import numpy as np
import pytest

from openphotos.config import Settings
from openphotos.crypto import AuthError, FormatError, Kek, KekKind
from openphotos.ml import progress, vectors
from openphotos.ml.prices import price

LIBRARY, ROW = uuid.UUID(int=1), uuid.UUID(int=2)


def kek(version: int = 1, library: uuid.UUID = LIBRARY) -> Kek:
    return Kek(KekKind.LIBRARY, library, version, bytes([version]) * 32)


def test_a_vector_is_stored_at_length_one() -> None:
    packed = vectors.pack([3.0, 0.0, -4.0])
    assert len(packed) == 6
    back = vectors.unpack(packed, 3)
    assert back.dtype == np.float32 and np.allclose(back, [0.6, 0, -0.8], atol=1e-3)
    with pytest.raises(FormatError):
        vectors.unpack(packed, 4)
    for nothing in ([0.0, 0.0], [float("nan"), 1.0], [float("inf"), 1.0]):
        with pytest.raises(ValueError):
            vectors.pack(nothing)


def test_a_vector_opens_only_where_it_belongs() -> None:
    kind = vectors.VectorKind.ASSET
    sealer = vectors.VectorSealer(kek())
    data = vectors.pack([1.0, 2.0])
    sealed = sealer.seal(data, kind=kind, row_id=ROW, model="m", part=1)
    assert data not in sealed
    assert sealed != sealer.seal(data, kind=kind, row_id=ROW, model="m", part=1)
    assert sealer.open(sealed, kind=kind, row_id=ROW, model="m", part=1) == data

    face = vectors.VectorKind.FACE
    for wrong in (
        {"kind": face, "row_id": ROW, "model": "m", "part": 1},
        {"kind": kind, "row_id": LIBRARY, "model": "m", "part": 1},
        {"kind": kind, "row_id": ROW, "model": "n", "part": 1},
        {"kind": kind, "row_id": ROW, "model": "m", "part": 0},
    ):
        with pytest.raises(AuthError):
            sealer.open(sealed, **wrong)
    elsewhere = vectors.VectorSealer(kek(library=ROW))
    with pytest.raises(AuthError):
        elsewhere.open(sealed, kind=kind, row_id=ROW, model="m", part=1)
    with pytest.raises(AuthError):
        flipped = sealed[:-1] + bytes([sealed[-1] ^ 1])
        sealer.open(flipped, kind=kind, row_id=ROW, model="m", part=1)
    for broken in (b"", sealed[:33], b"\x02" + sealed[1:]):
        with pytest.raises(FormatError):
            sealer.open(broken, kind=kind, row_id=ROW, model="m", part=1)


def test_after_a_new_library_key_old_vectors_still_open() -> None:
    where = {"kind": vectors.VectorKind.FACE, "row_id": ROW, "model": "m"}
    old = vectors.VectorSealer(kek(1)).seal(b"old", **where)
    both = vectors.VectorSealer(kek(2), {1: kek(1)})
    new = both.seal(b"new", **where)
    assert (both.open(old, **where), both.open(new, **where)) == (b"old", b"new")
    with pytest.raises(FormatError):
        vectors.VectorSealer(kek(2)).open(old, **where)
    with pytest.raises(ValueError):
        vectors.VectorSealer(kek(2), {1: kek(1, ROW)})


# --- Cost ---------------------------------------------------------------------------------------


def on(worker_price: str | None) -> Settings:
    return Settings(worker_price=worker_price)


def timed(items: int, seconds: float, cost: float | None = 0.0, allowance: float = 1.0):  # noqa: ANN201
    return {
        "items_timed": items,
        "seconds": seconds,
        "cpu_seconds": 2 * seconds,
        "cost_usd": cost,
        "allowance_usd": allowance,
    }


def test_an_hour_of_the_worker_costs_what_the_documents_say() -> None:
    rate = price("cloudflare/standard-4")
    assert rate is not None
    assert rate.cost(3600, 0) == pytest.approx(0.113, abs=0.001)
    assert rate.cost(3600, 4 * 3600) == pytest.approx(0.40, abs=0.01)
    for unknown in (None, "", "cloudflare", "cloudflare/huge", "elsewhere/x", "read/standard-4"):
        assert price(unknown) is None


def test_the_owner_is_asked_above_a_dollar_and_only_once() -> None:
    settings = on("cloudflare/standard-4")
    row = timed(20, 20.0)  # a second each, on two processors: 0.0000714 dollars
    each = progress.cost_of(settings, row, 1)
    assert each is not None and each == pytest.approx(7.14e-5, rel=0.01)
    assert not progress.must_ask(settings, row, 13_000)
    assert progress.must_ask(settings, row, 15_000)
    assert not progress.must_ask(settings, timed(19, 19.0), 15_000)  # still timing
    assert not progress.must_ask(settings, None, 15_000)

    allowed = progress.allowance(settings, row, 15_000)
    assert allowed == pytest.approx(1.5 * 15_000 * each)
    assert not progress.must_ask(settings, timed(20, 20.0, allowance=allowed), 15_000)
    assert progress.must_ask(settings, timed(20, 20.0, 1.0, allowed), 15_000)


def test_without_a_price_nobody_is_asked() -> None:
    row = timed(20, 2000.0, None)
    assert progress.cost_of(on(None), row, 10**6) is None
    assert not progress.must_ask(on(None), row, 10**6)
