"""What a photo job reads before it starts: the asset, its original and the keys, in one query."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import Expect, Role
from openphotos.db.models import Asset, Library, StoredObject
from openphotos.jobs.registry import JobContext, PermanentError
from openphotos.keys.sql import SqlKeyRepository


@dataclass(frozen=True)
class Source:
    """An asset and its original, with the keys to read it and to write what is made from it."""

    asset: Asset
    original: StoredObject
    original_kek: Kek
    kek: Kek  # the library's active one

    @property
    def expect(self) -> Expect:
        return Expect.for_kek(
            self.original_kek,
            role=Role.from_label(self.original.role),
            object_id=uuid.UUID(self.original.key.rsplit("/", 1)[-1]),
        )


async def load_source(ctx: JobContext, db: AsyncSession, asset_id: uuid.UUID) -> Source | None:
    """Everything a job needs to know before it starts, in one query (the keys are cached). None
    when there is no such asset; ``PermanentError`` when it has no original."""
    row = (
        await db.execute(
            select(Asset, StoredObject, Library.key_version)
            .join(Library, Library.id == Asset.library_id)
            .outerjoin(
                StoredObject,
                (StoredObject.asset_id == Asset.id) & (StoredObject.role == "original"),
            )
            .where(Asset.id == asset_id)
            .order_by(StoredObject.created_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    asset, original, version = row
    if original is None:
        raise PermanentError("asset has no stored original")
    repo = SqlKeyRepository(db)
    kek = await ctx.keyring.library_kek(repo, asset.library_id, version)
    if original.library_key_version == version:
        return Source(asset, original, kek, kek)
    old = await ctx.keyring.library_kek(repo, asset.library_id, original.library_key_version)
    return Source(asset, original, old, kek)
