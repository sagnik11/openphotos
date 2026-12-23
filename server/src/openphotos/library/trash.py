"""The trash (OP-031): listing, restore and the purge request.

Moving to the trash is ``POST /api/assets/trash`` (OP-030, ``api/library.py``): ``trashed_at`` is
set on the asset and on the other file of its RAW+JPEG pair. This module is the rest:

* **Listing**, newest trashed first, keyset paged on ``(trashed_at desc, id desc)``. A pair is one
  item (the JPEG, naming its RAW in ``pair``), as in the library. Items marked for purge are not
  listed: they are on their way out.
* **Restore** clears ``trashed_at`` on the asset and its partner. The change feed and the live
  stream report the assets as changed (migration 0013's triggers), and the albums they belong to
  are touched so their counts reach clients too.
* **Purge request** sets ``purge_requested_at`` on trashed assets (and partners) and nothing else;
  ``openphotos.library.purge`` does the deleting in the ``trash-purge`` job. Only assets that are
  in the trash can be marked, so a purge can never take a live photo.
"""

import base64
import binascii
import json
import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import ColumnElement, and_, exists, func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from openphotos.db.models import Asset
from openphotos.library import albums as album_service
from openphotos.library.listing import BadCursor
from openphotos.library.pairs import with_partners
from openphotos.library.rows import (
    AssetRow,
    Found,
    PairRef,
    build_rows,
    row_select,
    variant_versions,
)

DEFAULT_LIMIT = 100
MAX_LIMIT = 500

_Partner = aliased(Asset, name="trash_partner")


class TrashRow(AssetRow):
    """A library row plus what the Trash page shows."""

    trashed_at: datetime
    purge_at: datetime  # when the retention sweep will delete it
    days_remaining: int  # whole days left, rounded up; 0 when it goes at the next sweep


@dataclass(frozen=True)
class TrashPage:
    items: list[TrashRow]
    next_cursor: str | None
    total: int  # items in the trash (a pair counts once)


def purge_at(trashed_at: datetime, retention_days: int) -> datetime:
    return trashed_at + timedelta(days=retention_days)


def days_remaining(trashed_at: datetime, now: datetime, retention_days: int) -> int:
    left = (purge_at(trashed_at, retention_days) - now).total_seconds()
    return max(0, math.ceil(left / 86_400))


def in_trash() -> ColumnElement[bool]:
    """Assets the Trash page lists or can restore: trashed, and not already being purged."""
    return and_(Asset.trashed_at.is_not(None), Asset.purge_requested_at.is_(None))


def shown_in_trash() -> ColumnElement[bool]:
    """``in_trash`` minus the RAW of a pair whose JPEG is in the trash too (one item per pair)."""
    twin = and_(
        Asset.is_raw.is_(True),
        Asset.paired_with.is_not(None),
        exists().where(
            _Partner.id == Asset.paired_with,
            _Partner.trashed_at.is_not(None),
            _Partner.purge_requested_at.is_(None),
        ),
    )
    return and_(in_trash(), ~twin)


def encode_cursor(trashed_at: datetime, asset_id: uuid.UUID) -> str:
    raw = json.dumps([trashed_at.isoformat(timespec="microseconds"), str(asset_id)])
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        key, ident = json.loads(base64.urlsafe_b64decode(padded.encode()))
        when = datetime.fromisoformat(key)
        if when.tzinfo is None:
            raise ValueError("naive timestamp")
        return when, uuid.UUID(ident)
    except (ValueError, TypeError, AttributeError, OverflowError, binascii.Error):
        raise BadCursor(cursor) from None


async def _partner_refs(db: AsyncSession, assets: Sequence[Asset]) -> dict[uuid.UUID, PairRef]:
    """Asset id -> its partner, whether or not the partner is in the trash."""
    partner_ids = [a.paired_with for a in assets if a.paired_with is not None]
    if not partner_ids:
        return {}
    found = {
        pid: (name, mime, raw)
        for pid, name, mime, raw in (
            await db.execute(
                select(Asset.id, Asset.file_name, Asset.mime, Asset.is_raw).where(
                    Asset.id.in_(partner_ids)
                )
            )
        ).tuples()
    }
    versions = await variant_versions(db, list(found))
    out: dict[uuid.UUID, PairRef] = {}
    for asset in assets:
        if asset.paired_with is not None and asset.paired_with in found:
            name, mime, raw = found[asset.paired_with]
            out[asset.id] = PairRef(
                id=asset.paired_with,
                file_name=name,
                mime=mime,
                is_raw=raw,
                original=versions[asset.paired_with].get("original"),
            )
    return out


async def list_trash(
    db: AsyncSession,
    library_id: uuid.UUID,
    *,
    retention_days: int,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    now: datetime | None = None,
) -> TrashPage:
    limit = max(1, min(limit, MAX_LIMIT))
    now = now or datetime.now(UTC)
    where = [Asset.library_id == library_id, shown_in_trash()]
    total = int(await db.scalar(select(func.count()).select_from(Asset).where(*where)) or 0)
    page_where = list(where)
    if cursor:
        when, ident = decode_cursor(cursor)
        page_where.append(tuple_(Asset.trashed_at, Asset.id) < tuple_(when, ident))
    result = await db.execute(
        row_select()
        .where(and_(*page_where))
        .order_by(Asset.trashed_at.desc(), Asset.id.desc())
        .limit(limit + 1)
    )
    found = [Found(*row) for row in result.tuples()]
    more = len(found) > limit
    found = found[:limit]
    rows = await build_rows(db, found)
    partners = await _partner_refs(db, [f.asset for f in found])
    items: list[TrashRow] = []
    for (asset, *_), row in zip(found, rows, strict=True):
        trashed_at = cast(datetime, asset.trashed_at)  # shown_in_trash() matches trashed assets
        items.append(
            TrashRow(
                **{**row.model_dump(), "pair": partners.get(asset.id)},
                trashed_at=trashed_at,
                purge_at=purge_at(trashed_at, retention_days),
                days_remaining=days_remaining(trashed_at, now, retention_days),
            )
        )
    next_cursor = None
    if more and found:
        last = found[-1].asset
        next_cursor = encode_cursor(cast(datetime, last.trashed_at), last.id)
    return TrashPage(items=items, next_cursor=next_cursor, total=total)


async def restore(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> list[uuid.UUID]:
    """Takes the assets, and the other file of each pair, out of the trash. Ids that are not in
    the trash (or are being purged) are skipped. Does not commit."""
    ids = await with_partners(db, library_id, asset_ids)
    result = await db.execute(
        update(Asset)
        .where(Asset.library_id == library_id, Asset.id.in_(ids), in_trash())
        .values(trashed_at=None)
        .returning(Asset.id)
    )
    restored = list(result.scalars())
    await album_service.touch_albums_of(db, library_id, restored)
    return restored


async def request_purge(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID] | None
) -> list[uuid.UUID]:
    """Marks trashed assets (and their partners) for purge; ``None`` marks the whole trash.
    Returns the ids marked. Does not commit; queue the job with ``purge.enqueue_purge``."""
    where = [Asset.library_id == library_id, in_trash()]
    if asset_ids is not None:
        where.append(Asset.id.in_(await with_partners(db, library_id, asset_ids)))
    result = await db.execute(
        update(Asset).where(*where).values(purge_requested_at=func.now()).returning(Asset.id)
    )
    return list(result.scalars())


def expired(retention_days: int, now: datetime) -> ColumnElement[bool]:
    """In the trash for more than ``retention_days`` before ``now``."""
    return and_(in_trash(), Asset.trashed_at < now - timedelta(days=retention_days))


async def expired_count(
    db: AsyncSession, *, retention_days: int, now: datetime, library_id: uuid.UUID | None = None
) -> int:
    """How many files that is, in one library or in all."""
    query = select(func.count()).select_from(Asset).where(expired(retention_days, now))
    if library_id is not None:
        query = query.where(Asset.library_id == library_id)
    return int(await db.scalar(query) or 0)


async def expire(
    db: AsyncSession, library_id: uuid.UUID, *, retention_days: int, now: datetime
) -> list[uuid.UUID]:
    """Marks for purge everything trashed more than ``retention_days`` before ``now``, with the
    partners of those (they were trashed together). Does not commit."""
    old = list(
        await db.scalars(
            select(Asset.id).where(Asset.library_id == library_id, expired(retention_days, now))
        )
    )
    if not old:
        return []
    return await request_purge(db, library_id, old)
