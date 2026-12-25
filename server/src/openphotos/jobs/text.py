"""The ``text`` stage: what is written in a photo, for the search and the info panel of its owner.

It looks at the 2048 px preview, never at the original: every word of a full page or a screenshot
of a large screen can still be read there. The first model finds the lines, which is quick, and only
where it found some the second one reads them, which takes 0.06 s for each. A photo without text
has a row in ``asset_texts`` too, without a value, and is not looked at again.

What was read is in no log and no error; the log says how many lines there were.
"""

import asyncio
import uuid
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import AssetText
from openphotos.jobs.limits import QUIET_AT_ONCE
from openphotos.jobs.registry import JobContext, NotWanted, PermanentError, register
from openphotos.jobs.stages import STAGE_TEXT
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import looking, photo_text, vectors, work
from openphotos.ml.features import TEXT

if TYPE_CHECKING:
    from openphotos.media.sandbox import Picture

STILL = ("preview2048", "thumb_m", "thumb256")
SIDE = 2048


@register(STAGE_TEXT, version="1", concurrency=QUIET_AT_ONCE, timeout=900.0, quiet=True)
async def text(ctx: JobContext) -> None:
    asset_id = ctx.job.asset_id
    if asset_id is None:
        raise PermanentError("text job has no asset")
    async with work.item(ctx, TEXT) as item:
        async with ctx.reader() as db:
            if await _done(db, asset_id, item.model.model):
                return item.skip()
            look = await looking.load(ctx, db, asset_id)
        if look is None or look.kind != "photo":
            # In the trash. Not "done": if it comes back somebody has to look at it.
            raise NotWanted
        still = await looking.still(ctx, look, STILL)
        async with ctx.turn():
            picture = await looking.rgb(ctx, still, width=SIDE, height=SIDE)
            lines = await _lines(item, picture)
        await _store(ctx, look, item.model.model, lines)
        ctx.log.info("text looked for", extra={"count": len(lines)})


async def _done(db: AsyncSession, asset_id: uuid.UUID, model: str) -> bool:
    where = AssetText.asset_id == asset_id, AssetText.model == model
    return bool(await db.scalar(sa.select(sa.exists().where(*where))))


async def _lines(item: work.Item, picture: "Picture") -> list[str]:
    import numpy as np

    from openphotos.ml import text_lines

    rules = text_lines.Rules.of(item.model.settings)
    shape = picture.height, picture.width, 3
    pixels = np.frombuffer(picture.rgb, dtype=np.uint8).reshape(shape)
    async with item.onnx("find") as finder:
        places = await asyncio.to_thread(text_lines.find, finder.raw, pixels, rules)
    if not places:
        return []
    async with (
        item.opened("letters", text_lines.letters) as known,
        item.onnx("read") as reader,
    ):
        found = await asyncio.to_thread(text_lines.read, reader.raw, pixels, places, known, rules)
    return [line.text for line in found]


async def _store(ctx: JobContext, look: looking.Look, model: str, lines: list[str]) -> None:
    db, sealed = ctx.session, None
    if lines:
        # Asks for the active key: it may have changed since ``look``.
        sealer = await vectors.sealer(ctx.keyring, SqlKeyRepository(db), look.library_id)
        sealed = photo_text.seal(sealer, look.asset_id, model, lines)
    # Not changed in place: a new row has a new number, by which the api sees that it is new.
    await db.execute(sa.delete(AssetText).where(AssetText.asset_id == look.asset_id))
    db.add(
        AssetText(asset_id=look.asset_id, library_id=look.library_id, model=model, text_enc=sealed)
    )
    await db.flush()
