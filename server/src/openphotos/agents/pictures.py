"""Pictures for a connected app to look at: smaller copies of what the viewer shows, in a size that
fits into one answer. The originals never go this way, and the copies hold nothing but pixels.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence

from openphotos.agents.registry import MAX_RESULT, Context, ToolError
from openphotos.api.assets import media_key, media_target
from openphotos.api.keys import require_store
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.store import EncryptedStore
from openphotos.media import access
from openphotos.media.delivery import VARIANTS, storage_failure
from openphotos.media.sandbox import SandboxError, SandboxLimits, Shrunk, shrunk
from openphotos.storage.errors import StorageError

log = logging.getLogger("openphotos.agents")

#: The first of these that a file has: a photo's preview, a video's poster, else a thumbnail.
_VARIANTS = ("preview", "poster", "thumb_m", "thumb")
#: The longer side, by the number of pictures in the answer.
SIDES = {1: 1500, 2: 1100, 3: 900, 4: 768}
#: For all pictures of an answer together. Base64 makes them a third longer, and the rest of
#: ``MAX_RESULT`` is for the words.
MAX_BYTES = MAX_RESULT * 5 // 8
#: How many answers are made at once: a child process with a decoded picture for each.
AT_ONCE = 2
MIB = 1024 * 1024


async def of(ctx: Context, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Shrunk]:
    """The pictures of these photos, which the person may see. One is missing when there is no
    picture of it (yet)."""
    if not ids:
        return {}
    await ctx.db.rollback()  # each file is read with a connection of its own
    store = EncryptedStore(await require_store(ctx.request, ctx.db))
    await ctx.db.rollback()
    gate: asyncio.Semaphore = ctx.state.agent_pictures
    async with gate:
        read = await asyncio.gather(*(_encoded(ctx, store, i) for i in ids))
        there = [(i, data) for i, data in zip(ids, read, strict=True) if data is not None]
        if not there:
            return {}
        settings = ctx.settings
        limits = SandboxLimits(
            timeout=settings.decode_timeout_seconds,
            memory_bytes=settings.decode_memory_mb * MIB,
            max_pixels=settings.decode_max_pixels,
        )
        try:
            made = await shrunk(
                [data for _, data in there],
                limits,
                side=SIDES[len(there)],
                max_bytes=MAX_BYTES // len(there),
            )
        except SandboxError as exc:
            log.warning("no pictures for an app: %s", exc.code)
            raise ToolError("The pictures could not be made just now. Try again.") from None
    return {i: one for (i, _), one in zip(there, made, strict=True) if one is not None}


async def _encoded(ctx: Context, store: EncryptedStore, asset_id: uuid.UUID) -> bytes | None:
    roles = {VARIANTS[name].role: VARIANTS[name] for name in _VARIANTS}
    async with ctx.reader() as db:
        found = await access.readable_objects(db, ctx.lib.user_id, asset_id, list(roles))
        if found is None:
            return None
        asset, objects, _ = found
        role = next((r for r in roles if r in objects), None)
        if role is None:
            return None
        target = media_target(asset, objects[role], roles[role])
        kek = await media_key(ctx.request, db, target)
    try:
        stream = await store.get(
            target.key,
            kek=kek,
            expect=target.expect,
            header=target.header,
            plaintext_bytes=target.plaintext_bytes,
            cache=getattr(ctx.state, "ciphertext_cache", None),
        )
        return b"".join([chunk async for chunk in stream])
    except (CryptoError, StorageError) as exc:
        raise storage_failure(exc, target) from None
