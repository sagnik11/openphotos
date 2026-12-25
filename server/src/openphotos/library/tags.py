"""Tags: a user's own words for their own photos. Contract: server/README.md, "Tags".

* A name is there once in a library, however it is written ("beach" is "Beach"). It keeps the
  spelling it was made with until it is renamed.
* Both files of a RAW+JPEG pair are given a tag and lose it. ``tagged`` reads a tag of either one as
  a tag of the pair, since a file can have been tagged before the pair was found.
* Tags are not part of a photo's row and do not move the library's change sequence: the change feed
  of an album goes to the people it is shared with, and nothing about tags may.
"""

import re
import unicodedata
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import (
    ColumnElement,
    Numeric,
    Subquery,
    Text,
    bindparam,
    cast,
    delete,
    func,
    literal,
    or_,
    select,
    union,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, AssetTag, SmartAlbum, SuggestedWord, Tag
from openphotos.ids import uuid7
from openphotos.library.albums import owned_assets
from openphotos.library.pairs import display_ids, displayed, with_partners

MAX_TAGS = 5000  # per library
MAX_NAME = 200

_SPACE = re.compile(r"\s+")


class TooManyTags(Exception):
    """The library has ``MAX_TAGS`` already."""


class Missing(Exception):
    """No such tag in this library."""


class NameTaken(Exception):
    def __init__(self, tag_id: uuid.UUID) -> None:
        super().__init__("a tag with this name exists")
        self.tag_id = tag_id


@dataclass(frozen=True, slots=True)
class Counted:
    id: uuid.UUID
    name: str
    count: int


def clean(name: str) -> str:
    """The form a name is kept in: one line, no outer or double spaces. Empty: no name."""
    text = _SPACE.sub(" ", unicodedata.normalize("NFC", name))
    # Not the other invisible characters: joiners are part of some words and emoji.
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs")).strip()


# --- Reading ----------------------------------------------------------------------------------


def tagged(library_id: uuid.UUID, tags: ColumnElement[bool] | None = None) -> Subquery:
    """``asset_id`` and ``tag_id``: a tag is on a photo if it is on either file of its pair.
    ``tags``: only these."""
    where = [AssetTag.library_id == library_id]
    if tags is not None:
        where.append(tags)
    return union(
        select(AssetTag.asset_id, AssetTag.tag_id).where(*where),
        select(Asset.paired_with, AssetTag.tag_id)
        .join(AssetTag, AssetTag.asset_id == Asset.id)
        .where(*where, Asset.paired_with.is_not(None)),
    ).subquery("tagged")


def named_like(library_id: uuid.UUID, pattern: str) -> ColumnElement[bool]:
    """Rows of ``asset_tags`` whose tag has a name like this (an escaped ``ILIKE`` pattern)."""
    return AssetTag.tag_id.in_(
        select(Tag.id).where(Tag.library_id == library_id, Tag.name.ilike(pattern, escape="\\"))
    )


def has_tag_like(library_id: uuid.UUID, pattern: str) -> ColumnElement[bool]:
    """For a search by name: the viewer's own photos with such a tag."""
    return Asset.id.in_(select(tagged(library_id, named_like(library_id, pattern)).c.asset_id))


async def state_of(
    db: AsyncSession, library_id: uuid.UUID, tags: Collection[uuid.UUID], pattern: str | None
) -> str:
    """Changes when one of these tags, or one with such a name, is on another photo or on one less:
    what the timeline's ``ETag`` needs, since the library's sequence does not move."""
    which: list[ColumnElement[bool]] = [AssetTag.tag_id.in_(list(tags))]
    if pattern is not None:
        which.append(named_like(library_id, pattern))
    pair = cast(AssetTag.tag_id, Text) + cast(AssetTag.asset_id, Text)
    hashes = func.sum(cast(func.hashtextextended(pair, 0), Numeric))
    count, total = (
        await db.execute(
            select(func.count(), hashes).where(AssetTag.library_id == library_id, or_(*which))
        )
    ).one()
    return f"{count}:{total}"


async def all_tags(db: AsyncSession, library_id: uuid.UUID) -> list[Counted]:
    """Every tag by name, with the number of photos the library shows for it."""
    on = tagged(library_id)
    counts = (
        select(on.c.tag_id, func.count().label("n"))
        .join(Asset, Asset.id == on.c.asset_id)
        .where(Asset.trashed_at.is_(None), displayed())
        .group_by(on.c.tag_id)
        .subquery()
    )
    rows = await db.execute(
        select(Tag.id, Tag.name, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.tag_id == Tag.id)
        .where(Tag.library_id == library_id)
        .order_by(func.lower(Tag.name), Tag.id)
    )
    return [Counted(i, name, int(n)) for i, name, n in rows.tuples()]


async def of_photos(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[uuid.UUID, str]]]:
    """The tags of each of these files of the library, by name."""
    if not asset_ids:
        return {}
    on = tagged(library_id)
    rows = await db.execute(
        select(on.c.asset_id, Tag.id, Tag.name)
        .join(Tag, Tag.id == on.c.tag_id)
        .where(on.c.asset_id.in_(list(asset_ids)))
        .order_by(func.lower(Tag.name), Tag.id)
    )
    out: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {}
    for asset_id, tag_id, name in rows.tuples():
        out.setdefault(asset_id, []).append((tag_id, name))
    return out


async def _shown(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> list[uuid.UUID]:
    """The photos the library shows for these ids: the user's own, not in the trash."""
    owned = await owned_assets(db, library_id, asset_ids)
    shown = await display_ids(db, library_id, sorted(owned))
    return list(dict.fromkeys(shown.values()))


async def of_selection(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> tuple[int, list[Counted]]:
    """How many of these are the user's own photos, and on how many of those each tag is."""
    photos = await _shown(db, library_id, asset_ids)
    counts: dict[tuple[uuid.UUID, str], int] = {}
    for tags in (await of_photos(db, library_id, photos)).values():
        for tag in tags:
            counts[tag] = counts.get(tag, 0) + 1
    by_name = sorted(counts.items(), key=lambda kv: (kv[0][1].lower(), kv[0][0]))
    return len(photos), [Counted(i, name, n) for (i, name), n in by_name]


# --- Writing. Nothing here commits ------------------------------------------------------------


async def _find(
    db: AsyncSession, library_id: uuid.UUID, names: Sequence[str]
) -> dict[str, tuple[uuid.UUID, str]]:
    """The tag of each name that has one. They cannot be deleted before the commit."""
    given = (
        func.unnest(bindparam("given", list(names), ARRAY(Text)))
        .table_valued("name")
        .render_derived(name="given")
    )
    rows = await db.execute(
        select(given.c.name, Tag.id, Tag.name)
        .join(Tag, func.lower(Tag.name) == func.lower(given.c.name))
        .where(Tag.library_id == library_id)
        .order_by(Tag.id)
        .with_for_update(key_share=True, read=True, of=Tag)
    )
    return {name: (tag_id, spelled) for name, tag_id, spelled in rows.tuples()}


async def ensure(
    db: AsyncSession, library_id: uuid.UUID, names: Iterable[str], *, all_or_none: bool = True
) -> dict[str, tuple[uuid.UUID, str]]:
    """The tag for each of these (clean) names, made if there is none. ``all_or_none`` False: at
    ``MAX_TAGS`` the rest is left out instead of ``TooManyTags``."""
    wanted = list(dict.fromkeys(names))
    if not wanted:
        return {}
    found = await _find(db, library_id, wanted)
    new = [name for name in wanted if name not in found]
    if not new:
        return found
    there = await db.scalar(
        select(func.count()).select_from(Tag).where(Tag.library_id == library_id)
    )
    room = max(0, MAX_TAGS - (there or 0))
    different = list(dict.fromkeys(name.lower() for name in new))
    if len(different) > room:
        if all_or_none:
            raise TooManyTags
        fits = set(different[:room])
        new = [name for name in new if name.lower() in fits]
    if new:
        # In one order, so that two requests with the same names wait for each other.
        rows = [
            {"id": uuid7(), "library_id": library_id, "name": name}
            for name in sorted(new, key=lambda n: (n.lower(), n))
        ]
        await db.execute(insert(Tag).values(rows).on_conflict_do_nothing())
    return await _find(db, library_id, wanted)


async def put(
    db: AsyncSession,
    library_id: uuid.UUID,
    asset_ids: Collection[uuid.UUID],
    tag_ids: Collection[uuid.UUID],
) -> None:
    """Every one of these tags on every one of these photos of the library."""
    if not asset_ids or not tag_ids:
        return
    files = await with_partners(db, library_id, list(asset_ids))
    rows = select(Asset.id, Tag.id, Asset.library_id).where(
        Asset.library_id == library_id,
        Asset.id.in_(files),
        Tag.library_id == library_id,
        Tag.id.in_(list(tag_ids)),
    )
    await db.execute(
        insert(AssetTag)
        .from_select(["asset_id", "tag_id", "library_id"], rows)
        .on_conflict_do_nothing()
    )


async def apply(
    db: AsyncSession,
    library_id: uuid.UUID,
    asset_ids: Sequence[uuid.UUID],
    *,
    add: Sequence[str],
    remove: Sequence[uuid.UUID],
) -> tuple[int, list[tuple[uuid.UUID, str]]]:
    """Adds tags by (clean) name and takes others away. Files that are not the user's, or are in the
    trash, are skipped. Returns how many photos it was about, and the tags that were added."""
    photos = await _shown(db, library_id, asset_ids)
    if not photos:
        return 0, []
    tags = await ensure(db, library_id, add)
    if remove:
        await db.execute(
            delete(AssetTag).where(
                AssetTag.library_id == library_id,
                AssetTag.tag_id.in_(list(remove)),
                AssetTag.asset_id.in_(await with_partners(db, library_id, photos)),
            )
        )
    added = {tag_id: name for tag_id, name in tags.values()}
    await put(db, library_id, photos, added)
    return len(photos), list(added.items())


async def rename(
    db: AsyncSession, library_id: uuid.UUID, tag_id: uuid.UUID, name: str, *, merge: bool
) -> tuple[uuid.UUID, str]:
    """Gives the tag this (clean) name. If another tag has it: ``NameTaken``, or with ``merge``
    that one gets the photos and keeps its spelling, and this one is gone. Returns the tag that has
    the name now."""
    rows = await db.execute(
        select(Tag.id, Tag.name)
        .where(
            Tag.library_id == library_id,
            or_(Tag.id == tag_id, func.lower(Tag.name) == func.lower(name)),
        )
        .order_by(Tag.id)
        .with_for_update()
    )
    found = {i: spelled for i, spelled in rows.tuples()}
    if found.pop(tag_id, None) is None:
        raise Missing
    if not found:
        await db.execute(update(Tag).where(Tag.id == tag_id).values(name=name))
        return tag_id, name
    ((other, spelled),) = found.items()
    if not merge:
        raise NameTaken(other)
    photos = select(
        AssetTag.asset_id, literal(other, UUID(as_uuid=True)), AssetTag.library_id
    ).where(AssetTag.tag_id == tag_id)
    await db.execute(
        insert(AssetTag)
        .from_select(["asset_id", "tag_id", "library_id"], photos)
        .on_conflict_do_nothing()
    )
    await _follow(db, library_id, tag_id, other)
    await db.execute(
        update(SuggestedWord).where(SuggestedWord.tag_id == tag_id).values(tag_id=other)
    )
    await db.execute(delete(Tag).where(Tag.id == tag_id))
    return other, spelled


async def _follow(db: AsyncSession, library_id: uuid.UUID, old: uuid.UUID, new: uuid.UUID) -> None:
    """Smart albums with the tag that is going look for the other one."""
    albums = await db.execute(
        select(SmartAlbum.id, SmartAlbum.filter)
        .where(
            SmartAlbum.library_id == library_id,
            SmartAlbum.filter["tagIds"].contains([str(old)]),
        )
        .order_by(SmartAlbum.id)
        .with_for_update()
    )
    for album_id, saved in albums.tuples().all():
        ids = dict.fromkeys(str(new) if i == str(old) else i for i in saved["tagIds"])
        await db.execute(
            update(SmartAlbum)
            .where(SmartAlbum.id == album_id)
            .values(filter={**saved, "tagIds": list(ids)})
        )


async def remove(db: AsyncSession, library_id: uuid.UUID, tag_id: uuid.UUID) -> bool:
    """Takes the tag from every photo and forgets it."""
    gone = await db.scalar(
        delete(Tag).where(Tag.id == tag_id, Tag.library_id == library_id).returning(Tag.id)
    )
    return gone is not None
