"""Looking for photos by a description, or by another photo.

What may be found is decided by the same conditions as in a listing (``library.filters``) and,
for the photo to compare with, by ``media.access``. The vectors only decide the order: every id that
comes out of the comparison passes through those conditions before it is answered.

Words written in a photo are looked for in the caller's own library only (``ml.photo_text``): what
is written in a photo of somebody else is not found, however it was shared, nor counted.
"""

import asyncio
import logging
import math
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import Text, and_, bindparam, case, cast, exists, func, literal, null, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import (
    Album,
    AlbumAsset,
    Asset,
    AssetText,
    AssetVector,
    Library,
    Setting,
)
from openphotos.library.filters import (
    Filter,
    base_conditions,
    conditions,
    name_pattern,
    no_jit,
    scope_condition,
)
from openphotos.library.rows import AssetRow, Found, build_rows, row_select
from openphotos.library.tags import has_tag_like
from openphotos.media.access import can_read_filter
from openphotos.ml import files, siglip
from openphotos.ml.features import SEARCH, TEXT, switched_on
from openphotos.ml.index import Stamp, VectorIndex
from openphotos.ml.manifest import Model
from openphotos.ml.photo_text import TextIndex
from openphotos.ml.sessions import SESSIONS, Sessions, from_bucket
from openphotos.sharing.access import visible_album_ids
from openphotos.sharing.library import shared_libraries
from openphotos.storage.protocol import ObjectStore

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from openphotos.keys.keyring import Keyring

log = logging.getLogger("openphotos.ml")

Match = Literal["name", "text", "strong", "weak"]

PATIENCE = 6.0  # seconds a request waits for the model and the vectors; then it says "not ready"
CANDIDATES = 2000  # best ones that are checked against the database
FEW = 12  # weak matches that are shown when none is strong
_A_PHOTO_OF = re.compile(r"^(an? |the )?(photo|picture|image)s? of (?=.)")  # the phrases say it
ORDINARY = 150  # vectors; the thresholds of the manifest are for a library of this size


@dataclass(frozen=True)
class Hit:
    asset: AssetRow
    match: Match


@dataclass(frozen=True)
class Scope:
    """What a search is about, read in one statement."""

    on: bool  # the owner's switch
    total: int  # photos in the library, or in the albums of the filter
    indexed: int
    stamps: dict[uuid.UUID, Stamp]  # of the libraries they are in
    source: uuid.UUID | None  # the library of the photo to compare with, if the user may see it
    texts: Stamp | None = None  # of the user's library in ``asset_texts``; None: switched off


async def look(
    db: AsyncSession,
    user_id: uuid.UUID,
    library_id: uuid.UUID,
    flt: Filter,
    model: Model | None,
    similar_to: uuid.UUID | None,
    *,
    texts: bool = False,
) -> Scope:
    """``model`` None: this server has no search by description. ``texts``: it reads text."""
    whole = Filter(
        albums=flt.albums, include_raw_pairs=flt.include_raw_pairs, libraries=flt.libraries
    )
    shown = (
        scope_condition(library_id, whole),
        *base_conditions(library_id, whole),
        Asset.preview_status == "ready",
    )
    has_vector = exists().where(
        AssetVector.asset_id == Asset.id,
        AssetVector.model == (model.model if model is not None else None),
    )
    source = (
        select(Asset.library_id)
        .join(Library, Library.id == Asset.library_id)
        .where(
            Asset.id == similar_to,
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
            can_read_filter(user_id),
        )
    )
    libraries = AssetVector.library_id == library_id
    if flt.albums:
        members = select(Asset.library_id).where(scope_condition(library_id, whole))
        libraries = AssetVector.library_id.in_(members)
    elif flt.libraries:
        libraries = or_(
            libraries,
            and_(
                AssetVector.library_id.in_(flt.libraries),
                AssetVector.library_id.in_(shared_libraries(viewer_library=library_id)),
            ),
        )
    each = (
        select(
            AssetVector.library_id.label("id"),
            func.count().label("rows"),
            func.sum(AssetVector.seq).label("seqs"),
        )
        .where(libraries)
        .group_by(AssetVector.library_id)
        .subquery()
    )
    stamps = (
        select(
            func.jsonb_agg(
                func.jsonb_build_array(
                    each.c.id, each.c.rows, cast(each.c.seqs, Text), Library.key_version
                )
            )
        )
        .select_from(each)
        .join(Library, Library.id == each.c.id)
    )
    count = select(func.count()).select_from(Asset).where(*shown)
    read = (
        select(
            func.jsonb_build_array(
                func.count(),
                cast(func.coalesce(func.sum(AssetText.seq), 0), Text),
                select(Library.key_version).where(Library.id == library_id).scalar_subquery(),
            )
        )
        .where(AssetText.library_id == library_id, AssetText.text_enc.is_not(None))
        .scalar_subquery()
    )
    row = (
        await db.execute(
            select(
                select(Setting.value).where(Setting.key == SEARCH.setting).scalar_subquery(),
                count.scalar_subquery(),
                count.where(has_vector).scalar_subquery(),
                stamps.scalar_subquery(),
                source.scalar_subquery(),
                case((switched_on(TEXT, library_id), read)) if texts else null(),
            )
        )
    ).one()
    switch, total, indexed, found, source_library, words_read = row
    return Scope(
        on=model is not None and switch is not False,
        total=total,
        indexed=indexed,
        stamps={uuid.UUID(i): Stamp(n, int(seqs), key) for i, n, seqs, key in found or ()},
        source=source_library,
        texts=Stamp(words_read[0], int(words_read[1]), words_read[2]) if words_read else None,
    )


# --- The text ---------------------------------------------------------------------------------


async def embed_text(
    store: ObjectStore, model: Model, text: str, sessions: Sessions = SESSIONS
) -> "NDArray[np.float32]":
    """The text as a vector, one row: the mean of what the model says to it in several phrases. The
    model comes from the bucket, never from its source."""
    import numpy as np

    obtain = from_bucket(store)
    subject = _A_PHOTO_OF.sub("", siglip.plain(text))
    phrases = [str(p).replace("{}", subject) for p in model.settings["phrases"]]
    async with (
        sessions.tokenizer(model.files["tokenizer"], obtain) as tokenizer,
        sessions.onnx(model.files["text"], obtain) as session,
    ):
        given, vector = session.inputs[0], np.zeros((1, model.dim), np.float32)
        for ids in siglip.input_ids(tokenizer, phrases):
            # One by one: in a batch the 8 bit model rounds each one differently.
            (out,) = await session.run({given: ids[None]}, [model.settings["output"]])
            vector += _unit(np.asarray(out, np.float32).reshape(1, -1))
    return _unit(vector)


def _unit(vector: "NDArray[np.float32]") -> "NDArray[np.float32]":
    import numpy as np

    return vector / max(float(np.linalg.norm(vector)), 1e-9)


def less(scores: "NDArray[np.float32]", limits: Mapping[str, float]) -> float:
    """What to take off the scores of a text before the thresholds apply.

    Letters without a meaning are a little like every picture, more so than a real word is like the
    pictures that do not show it. So what a text has in common with the whole library counts against
    it (``usual`` times), but only up to ``most``: a library can really be full of what is asked
    for. And the best of many chance matches is better than the best of a few, so more is asked of a
    match in a large library (``grow``). Measured with up to 4000 pictures: docs/design/
    search-and-people.md, section 7.2."""
    usual = min(max(float(scores.mean()), limits.get("least", -1.0)), limits.get("most", 1.0))
    size = max(-1.0, math.log(len(scores) / ORDINARY))  # no less strict below 55
    return limits.get("usual", 0.0) * usual + limits.get("grow", 0.0) * size


_running: set["asyncio.Task[Any]"] = set()  # asyncio itself does not keep them alive


def _start(store: ObjectStore, model: Model, text: str) -> "asyncio.Task[Any]":
    """The model goes on loading after the request that asked for it has been answered."""
    task = asyncio.create_task(embed_text(store, model, text))
    _running.add(task)
    task.add_done_callback(_done)
    return task


def _done(task: "asyncio.Task[Any]") -> None:
    _running.discard(task)
    if task.cancelled() or (error := task.exception()) is None:
        return
    level = logging.INFO if isinstance(error, files.ModelMissing) else logging.WARNING
    log.log(level, "the search model cannot be used: %s", type(error).__name__)


# --- The answer -------------------------------------------------------------------------------


def _named(user_id: uuid.UUID, library_id: uuid.UUID, text: str, *, tags: bool):  # noqa: ANN202
    """The text is in the name of the file, of an album that the user can open, or (``tags``) of a
    tag that the user gave the photo."""
    pattern = name_pattern(text)
    albums = (
        select(AlbumAsset.asset_id)
        .join(Album, Album.id == AlbumAsset.album_id)
        .where(
            Album.name.ilike(pattern, escape="\\"),
            AlbumAsset.album_id.in_(visible_album_ids(user_id)),
        )
    )
    return or_(
        Asset.file_name.ilike(pattern, escape="\\"),
        Asset.id.in_(albums),
        has_tag_like(library_id, pattern) if tags else literal(False),
    )


async def _rows(
    db: AsyncSession,
    user_id: uuid.UUID,
    library_id: uuid.UUID,
    flt: Filter,
    text: str | None,
    read: list[uuid.UUID],
    ranked: list[tuple[uuid.UUID, float]],
    strong: float,
    limit: int,
) -> list[Hit]:
    ids = bindparam("ranked", [i for i, _ in ranked], ARRAY(UUID(as_uuid=True)))
    order = (
        func.unnest(ids).table_valued("id", with_ordinality="place").render_derived(name="ranked")
    )
    named = _named(user_id, library_id, text, tags=flt.tags_here) if text else literal(False)
    has_text = literal(False)
    if read:
        mine = bindparam("read", read, ARRAY(UUID(as_uuid=True)))
        has_text = and_(Asset.library_id == library_id, Asset.id.in_(select(func.unnest(mine))))
    # As the app shows them, and before the limit: a word that is written in hundreds of photos
    # must not push out those that show it.
    clearly = sum(score >= strong for _, score in ranked)
    group = case((named, 0), (has_text, 2), (order.c.place <= clearly, 1), else_=3)
    statement = (
        row_select()
        .add_columns(named.label("named"), has_text.label("has_text"))
        .outerjoin(order, order.c.id == Asset.id)
        .where(
            *conditions(library_id, flt),
            # Asked again: a share may have ended while the model was loading.
            *(literal(album).in_(visible_album_ids(user_id)) for album in flt.albums),
            or_(named, has_text, order.c.id.is_not(None)),
        )
        .order_by(
            group,
            case((or_(named, has_text), Asset.taken_at_sort)).desc().nulls_last(),
            order.c.place,
            Asset.id.desc(),
        )
        .limit(limit)
    )
    found = (await db.execute(statement)).tuples().all()
    rows = await build_rows(db, [Found(*r[:-2]) for r in found], viewer_library=library_id)
    scores, by_name = dict(ranked), {r[0].id for r in found if r[-2]}
    by_text = {r[0].id for r in found if r[-1]}

    def match(asset_id: uuid.UUID) -> Match:
        if asset_id in by_name:
            return "name"
        if asset_id in by_text:
            return "text"
        return "strong" if scores[asset_id] >= strong else "weak"

    return [Hit(row, match(row.id)) for row in rows]


@dataclass(frozen=True)
class Answer:
    hits: list[Hit]
    indexed: int
    total: int
    ready: bool


async def _read(
    db: AsyncSession,
    keyring: "Keyring",
    texts: TextIndex,
    library_id: uuid.UUID,
    stamp: Stamp,
    text: str,
    deadline: float,
) -> tuple[list[uuid.UUID], bool]:
    """The user's photos in which the words are written, and whether all were looked through."""
    if not stamp.rows:
        return [], True
    complete = await texts.refresh(db, keyring, library_id, stamp, deadline=deadline)
    return await texts.find(library_id, text), complete


async def search(
    db: AsyncSession,
    *,
    index: VectorIndex,
    texts: TextIndex | None = None,
    keyring: "Keyring",
    store: ObjectStore | None,
    model: Model | None,
    user_id: uuid.UUID,
    library_id: uuid.UUID,
    flt: Filter,
    text: str | None,
    similar_to: uuid.UUID | None,
    limit: int,
) -> Answer | Literal["no such photo"] | None:
    """``flt`` has been through ``prepare_filter``. ``model`` and ``texts`` are None where the
    server does not have that feature. None: search is switched off."""
    deadline = time.monotonic() + PATIENCE
    await no_jit(db)
    scope = await look(
        db, user_id, library_id, flt, model, similar_to, texts=texts is not None and bool(text)
    )
    if not scope.on or model is None:
        if scope.texts is None or texts is None or not text:
            return None
        read = await _read(db, keyring, texts, library_id, scope.texts, text, deadline)
        hits = await _rows(db, user_id, library_id, flt, text, read[0], [], 0.0, limit)
        return Answer(hits=hits, indexed=scope.total, total=scope.total, ready=read[1])
    if similar_to is not None and scope.source is None:
        return "no such photo"

    task: asyncio.Task[Any] | None = None
    if text and scope.indexed and store is not None:
        task = _start(store, model, text)
    compared = set(scope.stamps) if flt.albums or flt.libraries else {library_id}
    index.forget(compared - set(scope.stamps))
    complete = True
    for one, stamp in scope.stamps.items():
        complete &= await index.refresh(db, keyring, one, stamp, model, deadline=deadline)
    written, all_read = list[uuid.UUID](), True
    if texts is not None and scope.texts is not None and text:
        written, all_read = await _read(db, keyring, texts, library_id, scope.texts, text, deadline)
    query = None
    if task is not None:
        if not task.done():
            await db.commit()  # nothing was written; others can have the connection meanwhile
            await asyncio.wait({task}, timeout=max(0.0, deadline - time.monotonic()))
        if task.done() and task.exception() is None:
            query = task.result()
    elif similar_to is not None and scope.source is not None:
        if scope.source in compared:
            query = index.of(scope.source, similar_to)
        if query is None:
            query = await index.one(db, keyring, scope.source, similar_to, model)

    limits = model.settings["similar" if similar_to is not None else "text"]
    # Without a filter the best ones are checked afterwards, which saves a statement. With one that
    # could leave none of them, so the photos it leaves are asked for first.
    # ``people_here`` and ``tags_here`` leave nothing out: they say what a filter by them means.
    plain = replace(flt, include_raw_pairs=False, people_here=True, tags_here=True)
    first = plain != Filter()
    while True:
        ranked: list[tuple[uuid.UUID, float]] = []
        if query is not None:
            among = None
            if first:
                found = await db.scalars(select(Asset.id).where(*conditions(library_id, flt)))
                among = found.all()
            ranked = await index.nearest(
                compared,
                query,
                floor=limits["weak"],
                limit=CANDIDATES,
                among=among,
                apart_from=similar_to,
                less=None if similar_to is not None else lambda scores: less(scores, limits),
                # Nothing about the photos of others that this person does not see.
                less_from_all=not flt.albums and not flt.libraries,
            )
        hits: list[Hit] = []
        if ranked or text:  # which finds names and what is written, too
            strong = limits["strong"]
            hits = await _rows(db, user_id, library_id, flt, text, written, ranked, strong, limit)
        if first or len(ranked) < CANDIDATES or len(hits) >= limit:
            break
        first = True  # so many of the best are in the trash
    if text and not any(hit.match == "strong" for hit in hits):
        named = sum(hit.match in ("name", "text") for hit in hits)  # they come first
        hits = hits[: named + FEW]
    complete &= all(index.holds(one) for one in scope.stamps)
    return Answer(
        hits=hits,
        indexed=scope.indexed,
        total=scope.total,
        ready=all_read and (not scope.total or (query is not None and complete)),
    )
