"""The ``location-check`` job (OP-063): how to send each photo of a library's shared albums without
its location. One job per library; the database is the work list (``sharing/cleaning.py``).

Reading is by ranges, so memory stays small whatever the file's size. A JPEG is read once from
start to end (what follows the picture matters); a RAW or a video costs a few reads. Each result
is committed on its own, so an interrupted run carries on where it stopped."""

import uuid
from datetime import timedelta

from sqlalchemy import select

from openphotos.crypto.errors import CryptoError
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.jobs.registry import JobContext, register
from openphotos.jobs.stages import STAGE_LOCATION_CHECK
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media.delivery import VARIANTS, Target
from openphotos.sharing import cleaning
from openphotos.storage.errors import StorageError

BATCH = 100


@register(
    STAGE_LOCATION_CHECK, version="1", concurrency=1, timeout=3600.0, lease=timedelta(minutes=15)
)
async def location_check(ctx: JobContext) -> None:
    session = ctx.session
    library_id = ctx.job.library_id
    store: EncryptedStore | None = None
    skip: list[uuid.UUID] = []
    failed = 0
    counts = {"clean": 0, "patched": 0, "unsafe": 0}
    while ids := await cleaning.unchecked(session, library_id, limit=BATCH, skip=skip):
        if store is None:
            store = EncryptedStore(await ctx.object_store())
        for asset_id in ids:
            target = await _target(ctx, asset_id)
            if target is None:
                skip.append(asset_id)
                continue
            kek = await ctx.keyring.library_kek(
                SqlKeyRepository(session), target.library_id, target.key_version
            )
            await session.rollback()  # no transaction held while reading from the bucket
            try:
                plan = await cleaning.plan_of(target, store, kek)
            except (StorageError, CryptoError) as exc:
                ctx.log.warning(
                    "location check failed",
                    extra={"asset": str(asset_id), "error": type(exc).__name__},
                )
                skip.append(asset_id)
                failed += 1
                continue
            await cleaning.save_plan(session, asset_id, target.library_id, plan)
            await session.commit()
            counts[plan.verdict] += 1
            if plan.verdict == "unsafe":
                ctx.log.info(
                    "location cannot be removed",
                    extra={"asset": str(asset_id), "reason": plan.reason},
                )
    if any(counts.values()):
        ctx.did_work()
        ctx.log.info("locations checked", extra=counts)
    if failed:
        raise RuntimeError(f"{failed} files could not be read")


async def _target(ctx: JobContext, asset_id: uuid.UUID) -> Target | None:
    row = (
        await ctx.session.execute(
            select(StoredObject, Asset.mime, Asset.file_name)
            .join(Asset, Asset.id == StoredObject.asset_id)
            .where(StoredObject.asset_id == asset_id, StoredObject.role == "original")
            .order_by(StoredObject.created_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    stored, mime, file_name = row
    return Target(
        asset_id=asset_id,
        library_id=stored.library_id,
        object_id=stored.id,
        key=stored.key,
        role=stored.role,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        key_version=stored.library_key_version,
        variant=VARIANTS["original"],
        mime=mime,
        file_name=file_name,
    )
