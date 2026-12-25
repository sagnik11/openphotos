"""Tags that are suggested for the user's own photos (docs/design/search-and-people.md, section 11).

A word (``ml.tag_words``) is suggested for a photo when the photo's vector is at least as much like
it as the word's limit says. No picture is looked at for that and no model is needed. The result is
in no table: it is computed from the vectors that ``ml.index`` holds, once for each block of them.

What the user says is written down: "no" for a photo and a word (``tag_refusals``), a word that is
switched off, and which tag a word has become (``suggested_words``), so that it is found again after
it was renamed. A tag whose name is one of the word's is used as well. Nothing here puts a tag on a
photo but ``answer``, with the photos the user has confirmed.

The database may be far away: a list takes two statements, a photo one.
"""

import base64
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

import anyio
from sqlalchemy import (
    LargeBinary,
    Text,
    cast,
    exists,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, AssetVector, Library, SuggestedWord, Tag, TagRefusal
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import tags
from openphotos.library.pairs import hidden_twin
from openphotos.ml import vectors
from openphotos.ml.index import Block, VectorIndex, open_block
from openphotos.ml.manifest import Model
from openphotos.ml.shots import search_switch, stamp_columns, stamp_of
from openphotos.ml.tag_words import TagWords, spelled, tag_words

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from openphotos.keys.keyring import Keyring

FOR_A_PHOTO = 5
AT_ONCE = 8192  # vectors turned into float32 at a time

TagName = tuple[uuid.UUID, str]


# --- Comparing --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Matches:
    """Photos and the words they show, one row for each pair, in no order."""

    ids: "NDArray[np.bytes_]"  # the 16 bytes of the photo's id
    words: "NDArray[np.intp]"  # the word's place among ``TagWords.keys``
    over: "NDArray[np.float32]"  # by how much it is over the word's limit


def match(words: TagWords, block: Block) -> Matches:
    import numpy as np

    rows: list[NDArray[np.intp]] = []
    columns: list[NDArray[np.intp]] = []
    over: list[NDArray[np.float32]] = []
    for start in range(0, len(block.ids), AT_ONCE):
        some = block.matrix[start : start + AT_ONCE].astype(np.float32)
        scores = some @ words.vectors.T - words.limits
        row, column = np.nonzero(scores >= 0)
        rows.append(row + start)
        columns.append(column)
        over.append(scores[row, column])
    found = np.concatenate(rows).tolist() if rows else []
    return Matches(
        _ids(b"".join(block.ids[i].bytes for i in found)),
        np.concatenate(columns) if columns else np.empty(0, np.intp),
        np.concatenate(over) if over else np.empty(0, np.float32),
    )


def _ids(data: bytes) -> "NDArray[np.bytes_]":
    import numpy as np

    return np.frombuffer(data, "S16")


@dataclass(frozen=True)
class LeftOut:
    """Photos that are not suggested, as the bytes of their ids after each other."""

    everywhere: bytes = b""
    of_word: Mapping[str, Sequence[bytes]] = field(default_factory=dict[str, Sequence[bytes]])


def gather(
    words: TagWords, parts: Sequence[Matches], without: Collection[str], left_out: LeftOut
) -> dict[str, "NDArray[np.bytes_]"]:
    """The photos of each word that has some, the likeliest first."""
    import numpy as np

    if not parts:
        return {}
    ids = np.concatenate([p.ids for p in parts])
    word = np.concatenate([p.words for p in parts])
    over = np.concatenate([p.over for p in parts])
    if left_out.everywhere:
        stay = ~np.isin(ids, _ids(left_out.everywhere))
        ids, word, over = ids[stay], word[stay], over[stay]
    order = np.lexsort((-over, word))
    ids, word = ids[order], word[order]
    out: dict[str, NDArray[np.bytes_]] = {}
    ends = np.searchsorted(word, np.arange(len(words.keys) + 1))
    for key, start, end in zip(words.keys, ends[:-1].tolist(), ends[1:].tolist(), strict=True):
        if start == end or key in without:
            continue
        mine = ids[start:end]
        gone = b"".join(left_out.of_word.get(key, ()))
        if gone:
            mine = mine[~np.isin(mine, _ids(gone))]
        # A video has up to three vectors: the best one counts.
        _, first = np.unique(mine, return_index=True)
        if len(first):
            out[key] = mine[np.sort(first)]
    return out


def _uuids(ids: "NDArray[np.bytes_]") -> list[uuid.UUID]:
    data = ids.tobytes()
    return [uuid.UUID(bytes=data[at : at + 16]) for at in range(0, len(data), 16)]


# --- What the user has said -------------------------------------------------------------------


@dataclass(frozen=True)
class Known:
    off: set[str]
    tags: dict[str, list[TagName]]  # those that mean a word; the first is the one to use

    def tag(self, word: str) -> TagName | None:
        found = self.tags.get(word)
        return found[0] if found else None


def _known_columns(library_id: uuid.UUID) -> tuple[Any, Any]:
    """The tags are compared here and not in the database, which knows nothing of accents."""
    said = select(
        func.jsonb_agg(
            func.jsonb_build_array(SuggestedWord.word, SuggestedWord.off, SuggestedWord.tag_id)
        )
    ).where(SuggestedWord.library_id == library_id)
    names = select(func.jsonb_agg(func.jsonb_build_array(Tag.id, Tag.name))).where(
        Tag.library_id == library_id
    )
    return said.scalar_subquery(), names.scalar_subquery()


def _known(words: TagWords, said: Any, names: Any) -> Known:
    tags_there = {uuid.UUID(i): str(name) for i, name in names or ()}
    found: dict[str, list[TagName]] = {}
    for tag in sorted(tags_there.items(), key=lambda t: (t[1].lower(), t[0])):
        if (named := words.by_name.get(spelled(tag[1]))) is not None:
            found.setdefault(named, []).append(tag)
    for key, some in found.items():
        some.sort(key=lambda t: spelled(t[1]) != spelled(words.words[key].names[0]))
    off = set[str]()
    for word, is_off, tag_id in said or ():
        if is_off:
            off.add(word)
        if tag_id is not None and (became := uuid.UUID(tag_id)) in tags_there:
            others = [t for t in found.get(word, []) if t[0] != became]
            found[word] = [(became, tags_there[became]), *others]
    return Known(off, found)


# --- The whole library ------------------------------------------------------------------------


@dataclass(frozen=True)
class Suggested:
    words: TagWords
    known: Known
    photos: "dict[str, NDArray[np.bytes_]]"
    complete: bool  # False: not all vectors are in memory yet

    def of(self, word: str, limit: int) -> list[uuid.UUID]:
        found = self.photos.get(word)
        return [] if found is None else _uuids(found[:limit])


_all_ids = partial(func.string_agg, type_=LargeBinary)


def _joined(column: Any) -> Any:
    """Ids as 16 bytes each: a tenth of what a row for each takes."""
    return _all_ids(func.uuid_send(column), literal(b"", LargeBinary))


async def _left_out(db: AsyncSession, library_id: uuid.UUID, known: Known) -> LeftOut:
    """What is not on the Photos page, what has the tag already, and what was answered with no."""
    not_shown = select(
        literal("hidden").label("why"), cast(null(), Text).label("key"), _joined(Asset.id)
    ).where(
        Asset.library_id == library_id,
        or_(Asset.trashed_at.is_not(None), Asset.purge_requested_at.is_not(None), hidden_twin()),
    )
    refused = (
        select(literal("no"), TagRefusal.word, _joined(TagRefusal.asset_id))
        .where(TagRefusal.library_id == library_id)
        .group_by(TagRefusal.word)
    )
    asked = [not_shown, refused]
    words_of: dict[str, list[str]] = {}
    for word, some in known.tags.items():
        for tag_id, _ in some:
            words_of.setdefault(str(tag_id), []).append(word)
    if words_of:
        on = tags.tagged(library_id, tags.AssetTag.tag_id.in_([uuid.UUID(i) for i in words_of]))
        asked.append(
            select(literal("tag"), cast(on.c.tag_id, Text), _joined(on.c.asset_id)).group_by(
                on.c.tag_id
            )
        )
    everywhere, of_word = b"", dict[str, list[bytes]]()
    for why, key, ids in (await db.execute(union_all(*asked))).tuples():
        if ids is None:
            continue
        if why == "hidden":
            everywhere = bytes(ids)
        for word in words_of[key] if why == "tag" else [key] if why == "no" else []:
            of_word.setdefault(word, []).append(bytes(ids))
    return LeftOut(everywhere, of_word)


async def suggested(
    db: AsyncSession,
    *,
    index: VectorIndex,
    keyring: "Keyring",
    library_id: uuid.UUID,
    model: Model,
    deadline: float,
) -> Suggested | None:
    """For all photos of the library. None: smart search is switched off, or the words were made
    for another model."""
    words = tag_words()
    if words.model != model.model:
        return None
    row = (
        await db.execute(
            select(*stamp_columns(library_id), *_known_columns(library_id)).where(
                Library.id == library_id
            )
        )
    ).one()
    *columns, said, names = row
    stamp = stamp_of(*columns)
    if stamp is None:
        return None
    known = _known(words, said, names)
    if not stamp.rows:
        index.forget([library_id])
        return Suggested(words, known, {}, True)
    complete = await index.refresh(db, keyring, library_id, stamp, model, deadline=deadline)
    complete &= index.holds(library_id)
    parts = await index.from_each(library_id, words, partial(match, words))
    left_out = await _left_out(db, library_id, known)
    await db.rollback()  # nothing to write; frees the connection before the CPU work
    found = await anyio.to_thread.run_sync(gather, words, parts, known.off, left_out)
    return Suggested(words, known, found, complete)


# --- One photo --------------------------------------------------------------------------------


async def of_photo(
    db: AsyncSession,
    *,
    keyring: "Keyring",
    library_id: uuid.UUID,
    asset_id: uuid.UUID,
    model: Model,
) -> list[tuple[str, TagName | None]]:
    """At most ``FOR_A_PHOTO`` words, the likeliest first, each with the tag the user has for it.
    Nothing for a photo that is not in the library or is in the trash."""
    words = tag_words()
    if words.model != model.model:
        return []
    sealed = (
        select(
            func.jsonb_agg(
                func.jsonb_build_array(
                    AssetVector.part, func.encode(AssetVector.vector_enc, "base64")
                )
            )
        )
        .where(AssetVector.asset_id == asset_id, AssetVector.model == model.model)
        .scalar_subquery()
    )
    on = tags.tagged(library_id)
    here = select(func.jsonb_agg(on.c.tag_id)).where(on.c.asset_id == asset_id).scalar_subquery()
    refused = (
        select(func.jsonb_agg(TagRefusal.word))
        .where(TagRefusal.asset_id == asset_id)
        .scalar_subquery()
    )
    mine = exists().where(
        Asset.id == asset_id,
        Asset.library_id == library_id,
        Asset.trashed_at.is_(None),
        Asset.purge_requested_at.is_(None),
    )
    row = (
        await db.execute(
            select(
                search_switch(),
                Library.key_version,
                sealed,
                here,
                refused,
                *_known_columns(library_id),
            ).where(Library.id == library_id, mine)
        )
    ).one_or_none()
    if row is None or row[0] is False or not row[2]:
        return []
    _, key_version, parts, on_it, said_no, *rest = row
    known = _known(words, *rest)
    rows = [(0, asset_id, part, model.model, base64.b64decode(data)) for part, data in parts]
    sealer = await vectors.sealer(
        keyring, SqlKeyRepository(db), library_id, [r[4] for r in rows], version=key_version
    )
    block, _ = open_block(sealer, rows, model.dim)
    if block is None:
        return []
    there = {uuid.UUID(i) for i in on_it or ()}
    without = known.off | set(said_no or ())
    without |= {word for word, some in known.tags.items() if there & {i for i, _ in some}}
    found = match(words, block)
    best: dict[str, float] = {}
    for place, over in zip(found.words.tolist(), found.over.tolist(), strict=True):
        key = words.keys[place]
        if key not in without:
            best[key] = max(over, best.get(key, 0.0))
    chosen = sorted(best, key=lambda key: -best[key])[:FOR_A_PHOTO]
    return [(key, known.tag(key)) for key in chosen]


# --- Answers. Nothing here commits ------------------------------------------------------------


async def _read_known(db: AsyncSession, library_id: uuid.UUID) -> Known:
    return _known(tag_words(), *(await db.execute(select(*_known_columns(library_id)))).one())


async def _say(db: AsyncSession, library_id: uuid.UUID, word: str, **values: Any) -> None:
    await db.execute(
        insert(SuggestedWord)
        .values(library_id=library_id, word=word, **values)
        .on_conflict_do_update(
            index_elements=[SuggestedWord.library_id, SuggestedWord.word], set_=values
        )
    )


async def refuse(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID], words: Sequence[str]
) -> None:
    """Never suggest these words for these photos of the library again. Both files of a pair."""
    if not asset_ids or not words:
        return
    ids = list(asset_ids)
    for word in words:
        photos = select(Asset.id, literal(word, Text), Asset.library_id).where(
            Asset.library_id == library_id, or_(Asset.id.in_(ids), Asset.paired_with.in_(ids))
        )
        await db.execute(
            insert(TagRefusal)
            .from_select(["asset_id", "word", "library_id"], photos)
            .on_conflict_do_nothing()
        )


async def answer(
    db: AsyncSession,
    library_id: uuid.UUID,
    word: str,
    *,
    name: str | None,
    yes: Sequence[uuid.UUID],
    no: Sequence[uuid.UUID],
) -> tuple[int, TagName | None]:
    """The tag on the photos in ``yes``, and never again a suggestion for those in ``no``. The tag
    is the one the user has for the word; if there is none, it is made with the (clean) ``name``.
    Returns how many photos got it. Raises ``tags.TooManyTags``."""
    count, tag = 0, None
    if yes:
        there = (await _read_known(db, library_id)).tag(word)
        wanted = there[1] if there else name or tag_words().words[word].names[0]
        count, added = await tags.apply(db, library_id, yes, add=[wanted], remove=[])
        if added:
            tag = added[0]
            await _say(db, library_id, word, tag_id=tag[0])
    await refuse(db, library_id, no, [word])
    return count, tag


async def taken_off(
    db: AsyncSession,
    library_id: uuid.UUID,
    asset_ids: Sequence[uuid.UUID],
    tag_ids: Sequence[uuid.UUID],
) -> None:
    """The user took these tags off these photos: that is a "no" to their words as well."""
    known, gone = await _read_known(db, library_id), set(tag_ids)
    words = [word for word, some in known.tags.items() if gone & {i for i, _ in some}]
    await refuse(db, library_id, asset_ids, words)


async def switch(db: AsyncSession, library_id: uuid.UUID, word: str, *, off: bool) -> None:
    await _say(db, library_id, word, off=off)
