"""The ``embed`` stage: what a photo or a video shows, as vectors for the search.

A photo has one vector, from its 400 px thumbnail (the model looks at 224 x 224 pixels, so more
would only be thrown away). A video has up to three, from frames spread over it. They are sealed
and stored in ``asset_vectors``; rows of another model are replaced.
"""

import uuid

from sqlalchemy import delete, exists, select

from openphotos.db.models import AssetVector
from openphotos.jobs.limits import QUIET_AT_ONCE
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.stages import STAGE_EMBED
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import looking, vectors, work
from openphotos.ml.features import SEARCH

STILL = ("thumb_m", "preview2048", "poster", "thumb256")
VERSION = "1"
FOR_THE_API = ("text", "tokenizer")  # which never asks the source of the models itself


@register(STAGE_EMBED, version=VERSION, concurrency=QUIET_AT_ONCE, timeout=900.0, quiet=True)
async def embed(ctx: JobContext) -> None:
    asset_id = ctx.job.asset_id
    if asset_id is None:
        raise PermanentError("embed job has no asset")
    async with work.item(ctx, SEARCH) as item:
        async with ctx.reader() as db:
            if await _done(db, asset_id, item.model.model):
                return item.skip()
            look = await looking.load(ctx, db, asset_id)
        if look is None:
            return item.skip()
        still = None if look.kind == "video" else await looking.still(ctx, look, STILL)
        async with ctx.turn():
            encoded = [still] if still is not None else await looking.frames(ctx, look)
            found = await _vectors(ctx, item, encoded)
            await item.keep(*FOR_THE_API)
        await _store(ctx, look, item.model.model, found)


async def _done(db, asset_id: uuid.UUID, model: str) -> bool:  # noqa: ANN001
    where = AssetVector.asset_id == asset_id, AssetVector.model == model
    return bool(await db.scalar(select(exists().where(*where))))


async def _vectors(ctx: JobContext, item: work.Item, encoded: list[bytes]) -> list[bytes]:
    from openphotos.ml.siglip import SIDE, pixel_values

    pictures = [
        await looking.rgb(ctx, data, width=SIDE, height=SIDE, squash=True) for data in encoded
    ]
    out: list[bytes] = []
    async with item.onnx("image") as session:
        for picture in pictures:  # one by one: a batch takes three times the memory
            (made,) = await session.run(
                {session.inputs[0]: pixel_values([picture])}, [item.model.settings["output"]]
            )
            out.append(vectors.pack(made[0]))
    return out


async def _store(ctx: JobContext, look: looking.Look, model: str, found: list[bytes]) -> None:
    db = ctx.session
    # Asks for the active key: it may have changed since ``look``.
    sealer = await vectors.sealer(ctx.keyring, SqlKeyRepository(db), look.library_id)
    await db.execute(delete(AssetVector).where(AssetVector.asset_id == look.asset_id))
    db.add_all(
        AssetVector(
            asset_id=look.asset_id,
            library_id=look.library_id,
            model=model,
            part=part,
            vector_enc=sealer.seal(
                data, kind=vectors.VectorKind.ASSET, row_id=look.asset_id, model=model, part=part
            ),
        )
        for part, data in enumerate(found)
    )
    await db.flush()
