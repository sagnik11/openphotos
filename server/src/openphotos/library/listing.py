"""The timeline listing: keyset pagination over (taken_at_sort desc, id desc).

Order, ties and missing dates (documented in server/README.md, "Library API"):

* ``taken_at_sort`` is the capture time as read (``taken_at_local``, a wall clock). Until the
  metadata stage has run, and for files with no date anywhere (the metadata stage then records the
  upload time with source ``upload-time``), it is the upload time as a UTC wall clock. So an asset
  without a known date sits where its upload put it, never at an arbitrary end.
* Ties on the timestamp (bursts, copies) break on ``id`` descending. Ids are UUIDv7, so among equal
  capture times the later upload comes first, and the order is total: a cursor never skips or
  repeats a row.
* Assets in the trash are never listed, nor (unless asked) the RAW of a RAW+JPEG pair, which
  shows as its JPEG (openphotos.library.pairs).

A cursor is the (sort key, id) of the last row of a page, base64url-encoded JSON. It stays valid
while rows change: a page boundary is a position in the order, not an offset.

Other orders (``sort``, openphotos.library.filters): upload time, file name (case-folded) and size,
each with ``id`` breaking ties, in either direction. The filter is the shared one (OP-036).
"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ScalarSelect, and_, func, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, LibrarySequence
from openphotos.library.filters import DEFAULT_SORT, Filter, conditions, no_jit, sort_spec
from openphotos.library.rows import (
    AssetRow,
    Found,
    RowSelect,
    build_rows,
    row_select,
    sort_key_of,
)

DEFAULT_LIMIT = 100
MAX_LIMIT = 500

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "BadCursor",
    "Filter",
    "Page",
    "conditions",
    "count_of",
    "decode_cursor",
    "encode_cursor",
    "last_seq",
    "list_assets",
    "seq_of",
]


class BadCursor(ValueError):
    pass


@dataclass(frozen=True)
class Page:
    items: list[AssetRow]
    next_cursor: str | None
    sync_token: int


def _pack(values: list[object]) -> str:
    raw = json.dumps(values, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _unpack(cursor: str) -> list[object]:
    padded = cursor + "=" * (-len(cursor) % 4)
    values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    if not isinstance(values, list) or len(values) != 2:
        raise ValueError("not a cursor")
    return values


def encode_cursor(sort_key: datetime, asset_id: uuid.UUID) -> str:
    """The cursor of the default order (capture time)."""
    return _pack([sort_key_of(sort_key), str(asset_id)])


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        key, ident = _unpack(cursor)
        when = datetime.fromisoformat(str(key))
        if when.tzinfo is not None:  # the sort key is a naive wall clock (see sort_key_of)
            raise ValueError("timestamp with a zone")
        return when, uuid.UUID(str(ident))
    except (ValueError, TypeError, AttributeError, OverflowError, binascii.Error):
        raise BadCursor(cursor) from None


def encode_sort_cursor(sort: str, asset: Asset) -> str:
    """The position of ``asset`` in the order ``sort``: ``[key, id]``."""
    kind = sort_spec(sort).kind
    key: object
    if kind == "taken":
        key = sort_key_of(asset.taken_at_sort)
    elif kind == "uploaded":
        key = asset.uploaded_at.isoformat(timespec="microseconds")
    elif kind == "name":
        key = asset.file_name  # lower-cased by the database when compared
    else:
        key = asset.bytes
    return _pack([key, str(asset.id)])


def _after(sort: str, cursor: str):
    spec = sort_spec(sort)
    try:
        key, ident = _unpack(cursor)
        asset_id = uuid.UUID(str(ident))
        value: object
        if spec.kind == "taken":
            value = datetime.fromisoformat(str(key))
            if value.tzinfo is not None:
                raise ValueError("timestamp with a zone")
        elif spec.kind == "uploaded":
            value = datetime.fromisoformat(str(key))
            if value.tzinfo is None:
                raise ValueError("timestamp without a zone")
        elif spec.kind == "name":
            if not isinstance(key, str):
                raise ValueError("name")
            value = func.lower(key)
        else:
            if isinstance(key, bool) or not isinstance(key, int):
                raise ValueError("size")
            value = key
    except (ValueError, TypeError, AttributeError, OverflowError, binascii.Error):
        raise BadCursor(cursor) from None
    here = tuple_(spec.key(), Asset.id)
    there = tuple_(value, asset_id)
    return here < there if spec.descending else here > there


def seq_of(library_id: uuid.UUID) -> ScalarSelect[int]:
    """``last_seq`` as a column, for a statement that reads rows: both are then as of the same
    moment. Null when nothing ever changed."""
    return (
        select(LibrarySequence.last_seq)
        .where(LibrarySequence.library_id == library_id)
        .scalar_subquery()
    )


async def last_seq(db: AsyncSession, library_id: uuid.UUID) -> int:
    value = await db.scalar(
        select(LibrarySequence.last_seq).where(LibrarySequence.library_id == library_id)
    )
    return int(value or 0)


async def rows_and_seq(
    db: AsyncSession, library_id: uuid.UUID, statement: RowSelect
) -> tuple[list[Found], int]:
    """The rows of ``statement`` (a ``row_select``) and ``last_seq``, as of the same moment. When
    nothing matches, no row carries the number: it is then read first and the rows again, so that a
    photo that arrives in between is in the answer or comes after its number, never neither."""
    with_seq = statement.add_columns(seq_of(library_id))
    read = (await db.execute(with_seq)).tuples().all()
    if not read:
        seq = await last_seq(db, library_id)
        read = (await db.execute(with_seq)).tuples().all()
        if not read:
            return [], seq
    return [Found(*row[:-1]) for row in read], int(read[0][-1] or 0)


async def list_assets(
    db: AsyncSession,
    library_id: uuid.UUID,
    flt: Filter,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    sort: str = DEFAULT_SORT,
) -> Page:
    """One page. ``sync_token`` is read with the rows: no change before it is missing."""
    limit = max(1, min(limit, MAX_LIMIT))
    await no_jit(db)
    where = conditions(library_id, flt)
    if cursor:
        where.append(_after(sort, cursor))
    if flt.libraries and not flt.albums:
        # The first ones of each library, which an index has in this order, then the first of
        # those: no index has the order of several libraries together.
        first = (
            select(Asset.id.label("id"))
            .where(Asset.library_id == one, *where)
            .order_by(*sort_spec(sort).order_by())
            .limit(limit + 1)
            .correlate(None)
            .subquery()
            for one in (library_id, *flt.libraries)
        )
        ids = union_all(*(select(f.c.id) for f in first)).subquery("page")
        where = [Asset.id.in_(select(ids.c.id))]
    found, token = await rows_and_seq(
        db,
        library_id,
        row_select().where(and_(*where)).order_by(*sort_spec(sort).order_by()).limit(limit + 1),
    )
    more = len(found) > limit
    found = found[:limit]
    items = await build_rows(db, found, viewer_library=library_id)
    next_cursor = None
    if more and found:
        next_cursor = encode_sort_cursor(sort, found[-1].asset)
    return Page(items=items, next_cursor=next_cursor, sync_token=token)


def count_of(library_id: uuid.UUID, flt: Filter) -> ScalarSelect[int]:
    """How many assets match, as a column."""
    return (
        select(func.count())
        .select_from(Asset)
        .where(*conditions(library_id, flt))
        .scalar_subquery()
    )
