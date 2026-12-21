"""Deleting trashed assets for good (OP-031): the ``trash-purge`` job's work, and its safety rules.

An asset is purged in four steps, in this order, in one transaction per batch:

1. lock the asset rows (``FOR UPDATE SKIP LOCKED``: a job that is processing an asset holds its
   row, and that asset waits for the next run; the lock also keeps a late derivative insert from
   slipping in between steps 2 and 4);
2. delete every bucket object of the assets, by ``stored_objects`` (the original, each sized
   thumbnail, preview, poster, video proxy, RAW preview ...), except keys that a row outside the
   batch still refers to;
3. evict the derivatives from the ciphertext cache;
4. delete the ``stored_objects`` rows, then the ``assets`` rows. ``album_assets``,
   ``asset_metadata``, ``asset_videos`` and ``jobs`` go with the asset (``ON DELETE CASCADE``);
   ``uploads.asset_id`` and ``albums.cover_asset_id`` are set to null.

Objects first, rows last, so a crash leaves the rows (and ``purge_requested_at``) in place and the
retry finds the work list intact: deleting an object that is already gone is a no-op for every
adapter (``ObjectStore.delete``), so the retry just finishes. Nothing here can lose a live photo:
only assets marked ``purge_requested_at`` are touched, and only trashed assets can be marked
(``openphotos.library.trash``).

Sharing: object keys are random per stored object (``o/<2 hex>/<uuid>``, ``d/...``) and
``stored_objects.key`` is unique, so two assets never share a key today. Upload de-duplication
works on the plaintext hash within a library: the second copy becomes a ``duplicate`` upload whose
object is deleted by the upload cleanup and never gets an asset or a ``stored_objects`` row. The
shared-key check in step 2 is the guard that keeps purging correct if keys ever become
content-addressed.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.store import window_key
from openphotos.db.models import Asset, AssetTile, Job, StoredObject
from openphotos.jobs import queue
from openphotos.jobs.stages import STAGE_TRASH_PURGE
from openphotos.media.pyramid import offsets_count, span
from openphotos.storage.ciphertext_cache import CACHEABLE_PREFIX, evict_files
from openphotos.storage.errors import StorageError
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.purge")

BATCH_ASSETS = 50  # assets per transaction: bounded locks, and a crash redoes little
LOCK_TIMEOUT = "30s"


@dataclass(frozen=True)
class PurgeResult:
    assets: int = 0  # asset rows deleted
    objects: int = 0  # bucket objects deleted (keys others still use are not counted)
    bytes: int = 0  # ciphertext bytes of those objects


def deletable_keys(
    rows: list[tuple[uuid.UUID, str, int]], shared: set[str]
) -> tuple[list[str], int]:
    """The distinct keys of ``(object id, key, bytes)`` rows that no one else uses, and their
    total size."""
    keys: dict[str, int] = {}
    for _, key, size in rows:
        if key not in shared:
            keys.setdefault(key, size)
    return sorted(keys), sum(keys.values())


async def purge_batch(
    db: AsyncSession,
    store: ObjectStore,
    library_id: uuid.UUID,
    *,
    limit: int = BATCH_ASSETS,
    cache_dir: Path | None = None,
    after_objects: Callable[[], None] | None = None,
) -> PurgeResult:
    """Purges up to ``limit`` marked assets of the library and commits. Returns what was done
    (``assets == 0``: nothing was available to take). ``after_objects`` runs between deleting the
    objects and deleting the rows (tests crash there)."""
    await db.execute(select(func.set_config("lock_timeout", LOCK_TIMEOUT, True)))
    ids = list(
        await db.scalars(
            select(Asset.id)
            .where(Asset.library_id == library_id, Asset.purge_requested_at.is_not(None))
            .order_by(Asset.purge_requested_at, Asset.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    if not ids:
        await db.rollback()
        return PurgeResult()
    rows = [
        (object_id, key, size)
        for object_id, key, size in (
            await db.execute(
                select(StoredObject.id, StoredObject.key, StoredObject.bytes).where(
                    StoredObject.asset_id.in_(ids)
                )
            )
        ).tuples()
    ]
    object_ids = [r[0] for r in rows]
    keys = sorted({r[1] for r in rows})
    shared: set[str] = set()
    if keys:
        shared = set(
            await db.scalars(
                select(StoredObject.key).where(
                    StoredObject.key.in_(keys), StoredObject.id.not_in(object_ids)
                )
            )
        )
        if shared:
            log.warning("purge keeps %d object(s) another row still uses", len(shared))
    doomed, doomed_bytes = deletable_keys(rows, shared)
    windows = await tile_window_keys(db, ids) if cache_dir is not None else []
    if doomed:
        await store.delete(doomed)  # a missing object is already gone
        if cache_dir is not None:
            evict_files(cache_dir, (k for k in doomed if k.startswith(CACHEABLE_PREFIX)))
    if windows and cache_dir is not None:
        evict_files(cache_dir, windows)
    if after_objects is not None:
        after_objects()
    if object_ids:
        await db.execute(delete(StoredObject).where(StoredObject.id.in_(object_ids)))
    await db.execute(delete(Asset).where(Asset.id.in_(ids)))
    await db.commit()
    return PurgeResult(assets=len(ids), objects=len(doomed), bytes=doomed_bytes)


async def pending_count(db: AsyncSession, library_id: uuid.UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(Asset)
            .where(Asset.library_id == library_id, Asset.purge_requested_at.is_not(None))
        )
        or 0
    )


async def derivative_keys(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: list[uuid.UUID]
) -> list[str]:
    """Bucket keys of the cacheable derivatives of the assets (what the API evicts from its
    ciphertext cache when a purge is requested)."""
    if not asset_ids:
        return []
    keys = list(
        await db.scalars(
            select(StoredObject.key).where(
                StoredObject.library_id == library_id,
                StoredObject.asset_id.in_(asset_ids),
                StoredObject.key.startswith(CACHEABLE_PREFIX, autoescape=True),
            )
        )
    )
    return keys + await tile_window_keys(db, asset_ids, library_id=library_id)


async def tile_window_keys(
    db: AsyncSession, asset_ids: list[uuid.UUID], *, library_id: uuid.UUID | None = None
) -> list[str]:
    """The ciphertext cache names of every tile of the assets' deep-zoom packs (OP-039): the
    API caches a tile as the window of pack chunks it was read from, not as the whole pack."""
    if not asset_ids:
        return []
    query = (
        select(StoredObject.key, StoredObject.crypto_header, StoredObject.plaintext_bytes)
        .add_columns(AssetTile.offsets)
        .join(AssetTile, AssetTile.object_id == StoredObject.id)
        .where(AssetTile.asset_id.in_(asset_ids))
    )
    if library_id is not None:
        query = query.where(AssetTile.library_id == library_id)
    out: list[str] = []
    for key, header, plaintext_bytes, offsets in (await db.execute(query)).tuples():
        log2 = bytes(header)[6]  # OPHE header byte 6: log2 of the chunk size
        for i in range(offsets_count(bytes(offsets))):
            try:
                start, end = span(bytes(offsets), i)
                out.append(window_key(key, start, end - 1, plaintext_bytes, log2))
            except (ValueError, IndexError, StorageError):
                break  # a damaged index: nothing more to name
    return out


async def enqueue_purge(db: AsyncSession, library_id: uuid.UUID) -> bool:
    """Queues a ``trash-purge`` job for the library unless one is already waiting to start (it
    will find the new marks; a running one may have looked already). Does not commit."""
    waiting = await db.scalar(
        select(Job.id)
        .where(
            Job.library_id == library_id,
            Job.stage == STAGE_TRASH_PURGE,
            Job.status == "queued",
        )
        .limit(1)
    )
    if waiting:
        return False
    await queue.enqueue(
        db, library_id=library_id, stage=STAGE_TRASH_PURGE, priority=queue.PRIORITY_DERIVED
    )
    return True
