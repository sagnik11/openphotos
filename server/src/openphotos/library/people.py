"""The people of one library, for ``openphotos.api.people``: lists, and what a user decides.

Every statement here names the library, so nothing of another one is ever read or changed. What a
photo in the Trash shows counts nowhere, as does the RAW of a pair (``ml.features.LISTED``).

What a user decides is written down and never changed by the grouping (``openphotos.ml.people``):

* a face given to somebody: ``assigned_by`` is ``user``;
* "not this person": a row in ``face_not_person``;
* "not the same person": a row in ``people_apart``;
* "not a face": ``forgotten_at``, without vector and picture;
* a person who was removed: their faces have nobody, and ``assigned_by`` is ``user``. The grouping
  leaves them alone, so the group does not come back.

The functions do not commit. ``None`` or ``Missing`` means that something is not there for this
library.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    bindparam,
    delete,
    func,
    insert,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import (
    Asset,
    Face,
    FaceNotPerson,
    FaceVector,
    PeopleApart,
    PeopleMerge,
    Person,
    SmartAlbum,
)
from openphotos.library.pairs import displayed
from openphotos.ml.features import LISTED

MIN_PHOTOS = 3  # a group nobody has named is shown from so many photos
UNDO_SECONDS = 60
UUIDS = ARRAY(UUID(as_uuid=True))


class Missing(Exception):  # noqa: N818 - an answer, not a failure
    """A person, a face or a merge that is not there for this library."""


class NameTaken(Exception):  # noqa: N818
    """Somebody in the library has this name, whatever the case of its letters."""

    def __init__(self, person_id: uuid.UUID) -> None:
        super().__init__("the name is taken")
        self.person_id = person_id


@dataclass(frozen=True)
class Listed:
    id: uuid.UUID
    name: str | None = field(repr=False)
    hidden: bool
    count: int  # photos
    cover_face_id: uuid.UUID | None
    first: datetime | None  # wall clock (``taken_at_sort``)
    last: datetime | None

    @property
    def shown(self) -> bool:
        return self.name is not None or self.count >= MIN_PHOTOS


# --- Reading ---------------------------------------------------------------------------------

# The cover is the face the user chose, as long as it is there, else the best one.
PEOPLE_SQL = f"""
SELECT p.id, p.name, p.hidden, count(DISTINCT l.asset_id) AS photos,
       (array_agg(l.id ORDER BY (l.id IS NOT DISTINCT FROM p.cover_face_id) DESC, l.quality DESC,
                                l.id) FILTER (WHERE l.crop_object_id IS NOT NULL))[1] AS cover,
       min(l.taken_at_sort) AS first, max(l.taken_at_sort) AS last
FROM people p LEFT JOIN (
    SELECT f.id, f.person_id, f.asset_id, f.quality, f.crop_object_id, a.taken_at_sort
    FROM faces f JOIN assets a ON a.id = f.asset_id
    WHERE f.library_id = :library AND f.person_id IS NOT NULL AND f.forgotten_at IS NULL
      AND {LISTED}
) l ON l.person_id = p.id
WHERE p.library_id = :library AND (CAST(:hidden AS boolean) IS NULL OR p.hidden = :hidden)
  AND (CAST(:ids AS uuid[]) IS NULL OR p.id = ANY(:ids))
GROUP BY p.id
ORDER BY p.name IS NULL, photos DESC, lower(p.name), p.id"""  # noqa: S608
PEOPLE_PARAMS = (bindparam("library", type_=UUID(as_uuid=True)), bindparam("ids", type_=UUIDS))
_PEOPLE = text(PEOPLE_SQL).bindparams(*PEOPLE_PARAMS)


async def people(
    db: AsyncSession,
    library_id: uuid.UUID,
    *,
    hidden: bool | None = None,
    ids: Sequence[uuid.UUID] | None = None,
) -> list[Listed]:
    """Named first, then by the number of photos. Groups without a name are all in it: whether they
    are worth showing is ``Listed.shown``."""
    params = {"library": library_id, "hidden": hidden, "ids": None if ids is None else list(ids)}
    rows = await db.execute(_PEOPLE, params)
    return [Listed(r.id, r.name, r.hidden, r.photos, r.cover, r.first, r.last) for r in rows]


async def person(db: AsyncSession, library_id: uuid.UUID, person_id: uuid.UUID) -> Listed:
    found = await people(db, library_id, ids=[person_id])
    if not found:
        raise Missing
    return found[0]


_NAMES = text(
    """
SELECT DISTINCT f.asset_id, p.name FROM faces f JOIN people p ON p.id = f.person_id
WHERE f.asset_id = ANY(:assets) AND f.library_id = :library AND p.library_id = :library
  AND f.forgotten_at IS NULL AND p.name IS NOT NULL AND NOT p.hidden
ORDER BY p.name"""
).bindparams(bindparam("library", type_=UUID(as_uuid=True)), bindparam("assets", type_=UUIDS))


async def names_in(
    db: AsyncSession, library_id: uuid.UUID, assets: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    """Who is in these photos, for an export: only people the user has named, and has not hidden."""
    found: dict[uuid.UUID, list[str]] = {}
    for asset_id, name in await db.execute(_NAMES, {"library": library_id, "assets": list(assets)}):
        found.setdefault(asset_id, []).append(name)
    return found


async def faces_of(
    db: AsyncSession,
    library_id: uuid.UUID,
    person_id: uuid.UUID,
    *,
    after: tuple[datetime, uuid.UUID] | None,
    limit: int,
) -> Sequence[Any]:
    """The faces of a person, in the newest photos first."""
    where = [
        Face.library_id == library_id,
        Face.person_id == person_id,
        Face.forgotten_at.is_(None),
        Asset.trashed_at.is_(None),
        displayed(),
    ]
    if after is not None:
        where.append(tuple_(Asset.taken_at_sort, Face.id) < tuple_(*after))
    rows = await db.execute(
        select(Face.id, Face.asset_id, Face.quality, Face.assigned_by, Asset.taken_at_sort)
        .join(Asset, Asset.id == Face.asset_id)
        .where(*where)
        .order_by(Asset.taken_at_sort.desc(), Face.id.desc())
        .limit(limit)
    )
    found = rows.all()
    if not found:
        known = await db.scalar(
            select(Person.id).where(Person.id == person_id, Person.library_id == library_id)
        )
        if known is None:
            raise Missing
    return found


# --- Changing a person -----------------------------------------------------------------------


async def _name_holder(db: AsyncSession, library_id: uuid.UUID, name: str) -> uuid.UUID:
    """After the unique index has refused a name. The transaction is over."""
    await db.rollback()
    holder = await db.scalar(
        select(Person.id).where(
            Person.library_id == library_id, func.lower(Person.name) == func.lower(name)
        )
    )
    if holder is None:  # gone again
        raise Missing
    return holder


async def change(
    db: AsyncSession, library_id: uuid.UUID, person_id: uuid.UUID, values: dict[str, Any]
) -> None:
    """``values``: some of ``name``, ``hidden`` and ``cover_face_id``."""
    where = [Person.id == person_id, Person.library_id == library_id]
    cover = values.get("cover_face_id")
    if cover is not None:
        where.append(
            select(Face.id)
            .where(Face.id == cover, Face.person_id == person_id, Face.forgotten_at.is_(None))
            .exists()
        )
    try:
        found = await db.scalar(
            update(Person)
            .where(*where)
            .values(**(values or {"hidden": Person.hidden}))
            .returning(Person.id)
            .execution_options(synchronize_session=False)
        )
    except IntegrityError:
        raise NameTaken(await _name_holder(db, library_id, values["name"])) from None
    if found is None:
        raise Missing


async def remove(db: AsyncSession, library_id: uuid.UUID, person_id: uuid.UUID) -> None:
    """Forgets the group. Its faces have nobody from now on, unless the user says so."""
    await _locked(db, library_id, [person_id])
    await db.execute(
        update(Face)
        .where(Face.library_id == library_id, Face.person_id == person_id)
        .values(person_id=None, assigned_by="user")
        .execution_options(synchronize_session=False)
    )
    await db.execute(delete(Person).where(Person.id == person_id))


# --- Faces -----------------------------------------------------------------------------------

# Everywhere here people are locked before faces, and both before a merge that can be undone. So
# requests about the same people wait for each other, and never each for the other.


async def _mine(
    db: AsyncSession, library_id: uuid.UUID, face_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """The faces, locked, with their person. All of them must be there."""
    rows = await db.execute(
        select(Face.id, Face.person_id)
        .where(Face.library_id == library_id, Face.id.in_(face_ids), Face.forgotten_at.is_(None))
        .order_by(Face.id)
        .with_for_update()
    )
    found = {row.id: row.person_id for row in rows}
    if set(found) != set(face_ids):
        raise Missing
    return found


async def give(
    db: AsyncSession, library_id: uuid.UUID, face_ids: Sequence[uuid.UUID], person_id: uuid.UUID
) -> None:
    """The user says who it is."""
    known = await db.scalar(
        select(Person.id)
        .where(Person.id == person_id, Person.library_id == library_id)
        .with_for_update(key_share=True, read=True)
    )
    if known is None:
        raise Missing
    await _mine(db, library_id, face_ids)
    await _give(db, face_ids, person_id)
    params = {"library": library_id, "person": person_id, "faces": list(face_ids)}
    await db.execute(_GIVEN_SINCE, params)


async def _give(db: AsyncSession, face_ids: Sequence[uuid.UUID], person_id: uuid.UUID) -> None:
    await db.execute(
        delete(FaceNotPerson).where(
            FaceNotPerson.face_id.in_(face_ids), FaceNotPerson.person_id == person_id
        )
    )
    await db.execute(
        update(Face)
        .where(Face.id.in_(face_ids))
        .values(person_id=person_id, assigned_by="user")
        .execution_options(synchronize_session=False)
    )


async def give_to_new(
    db: AsyncSession, library_id: uuid.UUID, face_ids: Sequence[uuid.UUID], name: str | None
) -> uuid.UUID:
    try:
        person_id = (
            await db.execute(
                insert(Person).values(library_id=library_id, name=name).returning(Person.id)
            )
        ).scalar_one()
    except IntegrityError:
        if name is None:
            raise
        raise NameTaken(await _name_holder(db, library_id, name)) from None
    await _mine(db, library_id, face_ids)
    await _give(db, face_ids, person_id)
    return person_id


async def not_theirs(
    db: AsyncSession,
    library_id: uuid.UUID,
    face_ids: Sequence[uuid.UUID],
    person_id: uuid.UUID | None = None,
) -> None:
    """These faces are not ``person_id`` (default: the person they have). They may be anybody else,
    so the grouping looks at them again."""
    whose = select(Face.person_id).where(Face.id.in_(face_ids), Face.library_id == library_id)
    known = await db.scalars(
        select(Person.id)
        .where(
            Person.library_id == library_id,
            Person.id.in_(whose) if person_id is None else Person.id == person_id,
        )
        .order_by(Person.id)
        .with_for_update(key_share=True, read=True)
    )
    if not known.all() and person_id is not None:
        raise Missing
    now = await _mine(db, library_id, face_ids)
    refused = [
        {"face_id": face, "person_id": who, "library_id": library_id}
        for face in face_ids
        if (who := person_id or now[face]) is not None
    ]
    if not refused:
        return
    await db.execute(upsert(FaceNotPerson).values(refused).on_conflict_do_nothing())
    await db.execute(
        _REFUSED_SINCE,
        {
            "library": library_id,
            "faces": [row["face_id"] for row in refused],
            "people": [row["person_id"] for row in refused],
        },
    )
    theirs = [row["face_id"] for row in refused if now[row["face_id"]] == row["person_id"]]
    if theirs:
        await db.execute(
            update(Face)
            .where(Face.id.in_(theirs))
            .values(person_id=None, assigned_by=None)
            .execution_options(synchronize_session=False)
        )


async def forget(db: AsyncSession, library_id: uuid.UUID, face_id: uuid.UUID) -> None:
    """Not a face. The row stays, with its place only, so that it is not found again. Its picture
    has no face any more: ``ml.erase.loose_pictures`` deletes it."""
    await _mine(db, library_id, [face_id])
    await db.execute(delete(FaceVector).where(FaceVector.face_id == face_id))
    await db.execute(delete(FaceNotPerson).where(FaceNotPerson.face_id == face_id))
    await db.execute(
        update(Face)
        .where(Face.id == face_id)
        .values(person_id=None, assigned_by=None, crop_object_id=None, forgotten_at=func.now())
        .execution_options(synchronize_session=False)
    )


# --- Merging ---------------------------------------------------------------------------------


async def keep_apart(db: AsyncSession, library_id: uuid.UUID, a: uuid.UUID, b: uuid.UUID) -> None:
    """They are not the same person."""
    await _locked(db, library_id, [a, b])
    await _apart(db, library_id, [(a, b)])
    await db.execute(_APART_SINCE, {"library": library_id, "a": a, "b": b})


# What the user says within the minute after a merge is no longer the merge's to undo, even where it
# changes nothing because the merge has said the same.
_GIVEN_SINCE = text(
    """
UPDATE people_merges m SET before = m.before || jsonb_build_object(
    'faces', (SELECT coalesce(jsonb_agg(x), CAST('[]' AS jsonb))
              FROM jsonb_array_elements(m.before -> 'faces') x
              WHERE NOT CAST(x ->> 0 AS uuid) = ANY(:faces)),
    'refused', (SELECT coalesce(jsonb_agg(x), CAST('[]' AS jsonb))
                FROM jsonb_array_elements(m.before -> 'refused') x
                WHERE NOT (CAST(x ->> 0 AS uuid) = ANY(:faces)
                           AND CAST(x ->> 1 AS uuid) = m.target_id)))
WHERE m.library_id = :library AND m.target_id = :person"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)),
    bindparam("person", type_=UUID(as_uuid=True)),
    bindparam("faces", type_=UUIDS),
)
_REFUSED_SINCE = text(
    """
UPDATE people_merges m SET before = m.before || jsonb_build_object(
    'refusedNow', (SELECT coalesce(jsonb_agg(x), CAST('[]' AS jsonb))
                   FROM jsonb_array_elements_text(m.before -> 'refusedNow') x
                   WHERE NOT EXISTS (SELECT 1 FROM unnest(:faces, :people) AS s(face, person)
                                     WHERE s.face = CAST(x AS uuid) AND s.person = m.target_id)))
WHERE m.library_id = :library AND m.target_id = ANY(:people)"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)),
    bindparam("faces", type_=UUIDS),
    bindparam("people", type_=UUIDS),
)
_APART_SINCE = text(
    """
UPDATE people_merges m SET before = m.before || jsonb_build_object(
    'apartNow', (m.before -> 'apartNow')
                - CASE WHEN m.target_id = :a THEN CAST(:b AS text) ELSE CAST(:a AS text) END)
WHERE m.library_id = :library AND m.target_id IN (:a, :b)"""
).bindparams(*(bindparam(name, type_=UUID(as_uuid=True)) for name in ("library", "a", "b")))


def _ordered(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    return (a, b) if a < b else (b, a)


async def _apart(
    db: AsyncSession, library_id: uuid.UUID, pairs: Sequence[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    if pairs:
        rows = [
            {"person_a": a, "person_b": b, "library_id": library_id}
            for a, b in {_ordered(*pair) for pair in pairs}
        ]
        await db.execute(upsert(PeopleApart).values(rows).on_conflict_do_nothing())


async def _refuse(
    db: AsyncSession, library_id: uuid.UUID, pairs: Sequence[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    """(face, person): it is not them. Without the faces and people that are gone."""
    if pairs:
        await db.execute(
            text(
                "INSERT INTO face_not_person (face_id, person_id, library_id) "
                "SELECT f.id, p.id, :library FROM unnest(:faces, :people) AS n(face, person) "
                "JOIN faces f ON f.id = n.face AND f.library_id = :library "
                "JOIN people p ON p.id = n.person AND p.library_id = :library "
                "ON CONFLICT DO NOTHING"
            ).bindparams(
                bindparam("library", type_=UUID(as_uuid=True)),
                bindparam("faces", type_=UUIDS),
                bindparam("people", type_=UUIDS),
            ),
            {
                "library": library_id,
                "faces": [face for face, _ in pairs],
                "people": [who for _, who in pairs],
            },
        )


async def _locked(
    db: AsyncSession, library_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Any]:
    """The people, locked in one order, so that two merges at once wait for each other."""
    rows = await db.execute(
        select(Person.id, Person.name, Person.hidden, Person.cover_face_id, Person.created_at)
        .where(Person.library_id == library_id, Person.id.in_(ids))
        .order_by(Person.id)
        .with_for_update()
    )
    found = {row.id: row for row in rows}
    if set(found) != set(ids):
        raise Missing
    return found


# What hangs on the people of a merge, as JSON: one row instead of four statements.
_BEFORE = text(
    """
SELECT
    (SELECT jsonb_agg(jsonb_build_array(id, person_id)) FROM faces
     WHERE library_id = :library AND person_id = ANY(:sources)) AS faces,
    (SELECT jsonb_agg(jsonb_build_array(n.face_id, n.person_id, f.person_id))
     FROM face_not_person n JOIN faces f ON f.id = n.face_id
     WHERE n.library_id = :library AND n.person_id = ANY(:everybody)) AS refused,
    (SELECT jsonb_agg(jsonb_build_array(person_a, person_b)) FROM people_apart
     WHERE library_id = :library
       AND (person_a = ANY(:everybody) OR person_b = ANY(:everybody))) AS apart,
    (SELECT jsonb_agg(jsonb_build_array(id, filter)) FROM (
        SELECT id, filter FROM smart_albums
        WHERE library_id = :library AND filter ? 'personIds' ORDER BY id FOR UPDATE) s) AS albums"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)),
    bindparam("sources", type_=UUIDS),
    bindparam("everybody", type_=UUIDS),
)


def _pairs(rows: Sequence[Sequence[str]]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    return [(uuid.UUID(a), uuid.UUID(b)) for a, b in rows]


async def merge(
    db: AsyncSession, library_id: uuid.UUID, target: uuid.UUID, sources: Sequence[uuid.UUID]
) -> uuid.UUID:
    """The sources become the target, with their faces and with what the user has said about them.
    A target without a name takes that of the first source that has one. Smart albums follow.

    Returns the id under which ``undo`` finds what it was like before."""
    rows = await _locked(db, library_id, [target, *sources])
    before = (
        await db.execute(
            _BEFORE,
            {
                "library": library_id,
                "sources": list(sources),
                "everybody": [target, *sources],
            },
        )
    ).one()
    group = {str(i) for i in (target, *sources)}
    faces = before.faces or []
    # What was said about a source is now said about the target; but not about its own faces.
    lifted = [(f, p) for f, p, who in before.refused or [] if p == str(target) and who in group]
    said = {f for f, p, _ in before.refused or [] if p == str(target)}
    refused = {
        f for f, p, who in before.refused or [] if p != str(target) and who not in group
    } - said
    apart_from = {
        other
        for pair in before.apart or []
        for one, other in (pair, pair[::-1])
        if one in group and one != str(target) and other not in group
    } - {other for pair in before.apart or [] if str(target) in pair for other in pair}
    albums: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for album, was in before.albums or []:
        now = dict.fromkeys(str(target) if p in group else p for p in was["personIds"])
        if list(now) != was["personIds"]:
            albums.append((album, was, {**was, "personIds": list(now)}))
    named = next((rows[i].name for i in sources if rows[i].name is not None), None)
    takes = named if rows[target].name is None else None

    await db.execute(
        update(Face)
        .where(Face.library_id == library_id, Face.person_id.in_(sources))
        .values(person_id=target)
        .execution_options(synchronize_session=False)
    )
    if lifted:
        await db.execute(
            delete(FaceNotPerson).where(
                FaceNotPerson.person_id == target,
                FaceNotPerson.face_id.in_([uuid.UUID(f) for f, _ in lifted]),
            )
        )
    await _refuse(db, library_id, [(uuid.UUID(f), target) for f in refused])
    await _apart(db, library_id, [(target, uuid.UUID(other)) for other in apart_from])
    for album, _, now_ in albums:
        await db.execute(
            update(SmartAlbum).where(SmartAlbum.id == uuid.UUID(album)).values(filter=now_)
        )
    await db.execute(delete(Person).where(Person.id.in_(sources)))
    if takes is not None:
        await db.execute(
            update(Person)
            .where(Person.id == target)
            .values(name=takes)
            .execution_options(synchronize_session=False)
        )
    await db.execute(delete(PeopleMerge).where(PeopleMerge.library_id == library_id, _too_late()))
    snapshot = {
        "took": takes,
        "people": [
            {
                "id": str(row.id),
                "name": row.name,
                "hidden": row.hidden,
                "cover": str(row.cover_face_id) if row.cover_face_id else None,
                "created": row.created_at.isoformat(),
            }
            for row in (rows[i] for i in sources)
        ],
        "faces": faces,
        "refused": [[f, p] for f, p, _ in before.refused or [] if p != str(target)] + lifted,
        "refusedNow": sorted(refused),
        "apart": [pair for pair in before.apart or [] if set(pair) & (group - {str(target)})],
        "apartNow": sorted(apart_from),
        "albums": albums,
    }
    merged = await db.execute(
        insert(PeopleMerge)
        .values(library_id=library_id, target_id=target, before=snapshot)
        .returning(PeopleMerge.id)
    )
    return merged.scalar_one()


def _too_late():  # noqa: ANN202
    return PeopleMerge.created_at < func.now() - func.make_interval(0, 0, 0, 0, 0, 0, UNDO_SECONDS)


async def undo(db: AsyncSession, library_id: uuid.UUID, merge_id: uuid.UUID) -> None:
    """The people of a merge are back, with their ids and with those faces that are still where the
    merge has put them. What the user has changed since stays."""
    where = PeopleMerge.id == merge_id, PeopleMerge.library_id == library_id, ~_too_late()
    target = await db.scalar(
        select(Person.id)
        .where(Person.id.in_(select(PeopleMerge.target_id).where(*where)))
        .with_for_update()
    )
    was = await db.scalar(select(PeopleMerge.before).where(*where).with_for_update())
    if target is None or was is None:
        raise Missing
    if was["took"] is not None:
        await db.execute(
            update(Person)
            .where(Person.id == target, Person.name == was["took"])
            .values(name=None)
            .execution_options(synchronize_session=False)
        )
    names = [p["name"].lower() for p in was["people"] if p["name"] is not None]
    taken: set[str] = set()
    if names:
        held = await db.scalars(
            select(func.lower(Person.name)).where(
                Person.library_id == library_id, func.lower(Person.name).in_(names)
            )
        )
        taken = set(held)
    await db.execute(
        insert(Person),
        [
            {
                "id": uuid.UUID(p["id"]),
                "library_id": library_id,
                "name": None if p["name"] is None or p["name"].lower() in taken else p["name"],
                "hidden": p["hidden"],
                "created_at": datetime.fromisoformat(p["created"]),
            }
            for p in was["people"]
        ],
    )
    params = {
        "library": library_id,
        "target": target,
        "faces": [uuid.UUID(face) for face, _ in was["faces"]],
        "people": [uuid.UUID(who) for _, who in was["faces"]],
    }
    await db.execute(_BACK, params)
    covers = [
        {"id": uuid.UUID(p["id"]), "cover_face_id": uuid.UUID(p["cover"])}
        for p in was["people"]
        if p["cover"] is not None
    ]
    if covers:
        there = set(
            await db.scalars(
                select(Face.id).where(Face.id.in_([c["cover_face_id"] for c in covers]))
            )
        )
        if covers := [c for c in covers if c["cover_face_id"] in there]:
            await db.execute(update(Person), covers)
    if was["refusedNow"]:
        await db.execute(
            delete(FaceNotPerson).where(
                FaceNotPerson.person_id == target,
                FaceNotPerson.face_id.in_([uuid.UUID(f) for f in was["refusedNow"]]),
            )
        )
    await _refuse(db, library_id, _pairs(was["refused"]))
    if was["apartNow"]:
        others = [uuid.UUID(other) for other in was["apartNow"]]
        await db.execute(
            delete(PeopleApart).where(
                or_(
                    (PeopleApart.person_a == target) & PeopleApart.person_b.in_(others),
                    (PeopleApart.person_b == target) & PeopleApart.person_a.in_(others),
                )
            )
        )
    if pairs := _pairs(was["apart"]):
        everybody = {i for pair in pairs for i in pair}
        there = set(await db.scalars(select(Person.id).where(Person.id.in_(everybody))))
        await _apart(db, library_id, [pair for pair in pairs if there.issuperset(pair)])
    for album, before, now in was["albums"]:
        await db.execute(
            update(SmartAlbum)
            .where(
                SmartAlbum.id == uuid.UUID(album),
                SmartAlbum.library_id == library_id,
                SmartAlbum.filter == now,
            )
            .values(filter=before)
        )
    await db.execute(delete(PeopleMerge).where(PeopleMerge.id == merge_id))


_BACK = text(
    """
UPDATE faces f SET person_id = b.person FROM unnest(:faces, :people) AS b(face, person)
WHERE f.id = b.face AND f.library_id = :library AND f.person_id = :target"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)),
    bindparam("target", type_=UUID(as_uuid=True)),
    bindparam("faces", type_=UUIDS),
    bindparam("people", type_=UUIDS),
)
