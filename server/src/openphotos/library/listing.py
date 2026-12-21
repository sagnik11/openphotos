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
"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, LibrarySequence
from openphotos.library.pairs import album_scope, displayed
from openphotos.library.rows import AssetRow, build_rows, row_select, sort_key_of

DEFAULT_LIMIT = 100
MAX_LIMIT = 500


class BadCursor(ValueError):
    pass


@dataclass(frozen=True)
class Filter:
    favorite: bool = False
    album_id: uuid.UUID | None = None
    q: str | None = None  # substring of the file name, case-insensitive
    # The RAW of a RAW+JPEG pair is normally left out (the JPEG shows the pair).
    include_raw_pairs: bool = False


@dataclass(frozen=True)
class Page:
    items: list[AssetRow]
    next_cursor: str | None
    sync_token: int


def encode_cursor(sort_key: datetime, asset_id: uuid.UUID) -> str:
    raw = json.dumps([sort_key_of(sort_key), str(asset_id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        key, ident = json.loads(base64.urlsafe_b64decode(padded.encode()))
        when = datetime.fromisoformat(key)
        if when.tzinfo is not None:  # the sort key is a naive wall clock (see sort_key_of)
            raise ValueError("timestamp with a zone")
        return when, uuid.UUID(ident)
    except (ValueError, TypeError, AttributeError, OverflowError, binascii.Error):
        raise BadCursor(cursor) from None


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def conditions(library_id: uuid.UUID, flt: Filter) -> list[ColumnElement[bool]]:
    """``library_id`` is the viewer's library. With ``album_id`` the scope is the album instead,
    including assets that live in other libraries (a shared album's owner and contributors);
    the caller has checked that the viewer may see the album. Favorites are always the viewer's
    own: a recipient never sees or filters on the owner's favorite flags."""
    where: list[ColumnElement[bool]] = [Asset.trashed_at.is_(None)]
    if flt.album_id is not None:
        where.append(album_scope(flt.album_id))
    else:
        where.append(Asset.library_id == library_id)
    if flt.favorite:
        where.append(Asset.favorite.is_(True))
        where.append(Asset.library_id == library_id)
    if not flt.include_raw_pairs:
        where.append(displayed())
    if flt.q:
        where.append(Asset.file_name.ilike(f"%{_like_escape(flt.q)}%", escape="\\"))
    return where


async def last_seq(db: AsyncSession, library_id: uuid.UUID) -> int:
    value = await db.scalar(
        select(LibrarySequence.last_seq).where(LibrarySequence.library_id == library_id)
    )
    return int(value or 0)


async def list_assets(
    db: AsyncSession,
    library_id: uuid.UUID,
    flt: Filter,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page:
    """One page. ``sync_token`` is read before the rows, so changes after it may already show in
    the page (applying them again is harmless) but none before it is missing."""
    limit = max(1, min(limit, MAX_LIMIT))
    token = await last_seq(db, library_id)
    where = conditions(library_id, flt)
    if cursor:
        key, ident = decode_cursor(cursor)
        where.append(tuple_(Asset.taken_at_sort, Asset.id) < tuple_(key, ident))
    result = await db.execute(
        row_select()
        .where(and_(*where))
        .order_by(Asset.taken_at_sort.desc(), Asset.id.desc())
        .limit(limit + 1)
    )
    found = [(a, s) for a, s in result.tuples()]
    more = len(found) > limit
    found = found[:limit]
    items = await build_rows(db, found, viewer_library=library_id)
    next_cursor = None
    if more and found:
        last = found[-1][0]
        next_cursor = encode_cursor(last.taken_at_sort, last.id)
    return Page(items=items, next_cursor=next_cursor, sync_token=token)


async def count_assets(db: AsyncSession, library_id: uuid.UUID, flt: Filter) -> int:
    value = await db.scalar(
        select(func.count()).select_from(Asset).where(*conditions(library_id, flt))
    )
    return int(value or 0)
