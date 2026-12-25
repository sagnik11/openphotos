"""Deleting what a feature has stored: vectors, faces, people, face pictures and texts.

The switch goes off first and in its own transaction, so nothing is queued any more. Then, in one
transaction, the jobs and the rows go. A job that is running at that moment either finished before
(its rows are deleted with the others) or finds its own row gone when it wants to finish, and
everything it wrote is rolled back.

Face pictures go last: the object in the bucket, then its row in ``stored_objects``, in committed
batches, so that a crash leaves the rows that say what is still to delete. A request does that for
``REQUEST_SECONDS``; the rest is ``ml-backfill``'s. The backups that exist already keep names and
boxes until they are replaced; they never had vectors
or texts.
"""

import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import ARRAY, Text, bindparam, delete, exists, select, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Face, StoredObject
from openphotos.ml.features import Feature
from openphotos.storage.protocol import ObjectStore

BATCH = 500
REQUEST_SECONDS = 15.0


@dataclass(frozen=True)
class Erased:
    faces: int = 0
    people: int = 0
    pictures: int = 0
    vectors: int = 0  # of search: the photos and videos that had some; of text: the photos


_MINE = "(CAST(:library AS uuid) IS NULL OR library_id = :library)"
_LIBRARY = bindparam("library", type_=UUID(as_uuid=True))
_JOBS = text(
    f"DELETE FROM jobs WHERE stage = ANY(:stages) AND {_MINE}"  # noqa: S608
).bindparams(bindparam("stages", type_=ARRAY(Text)), _LIBRARY)
_ROWS = {
    "search": text(
        f"""
WITH v AS (DELETE FROM asset_vectors WHERE {_MINE} RETURNING asset_id)
SELECT 0 AS faces, 0 AS people, 0 AS pictures,
       (SELECT count(DISTINCT asset_id) FROM v) AS vectors"""  # noqa: S608
    ).bindparams(_LIBRARY),
    "text": text(
        f"""
WITH t AS (DELETE FROM asset_texts WHERE {_MINE} RETURNING text_enc)
SELECT 0 AS faces, 0 AS people, 0 AS pictures, (SELECT count(text_enc) FROM t) AS vectors"""  # noqa: S608
    ).bindparams(_LIBRARY),
    # Deleting the faces takes their vectors and the "not this person" rows along, and deleting the
    # people "not the same person" and the merges. The counts of vectors and pictures are those from
    # when the statement began.
    "people": text(
        f"""
WITH f AS (DELETE FROM faces WHERE {_MINE} RETURNING 1)
SELECT (SELECT count(*) FROM f) AS faces,
       (SELECT count(*) FROM people WHERE {_MINE}) AS people,
       (SELECT count(*) FROM stored_objects WHERE role = 'facecrop' AND {_MINE}) AS pictures,
       (SELECT count(*) FROM face_vectors WHERE {_MINE}) AS vectors"""  # noqa: S608
    ).bindparams(_LIBRARY),
}
_PEOPLE = text(f"DELETE FROM people WHERE {_MINE}").bindparams(_LIBRARY)  # noqa: S608


async def rows(db: AsyncSession, feature: Feature, library_id: uuid.UUID | None) -> Erased:
    """Delete the jobs and rows of one library, or of all, and commit."""
    # The jobs in a statement of their own: it waits for one that is just finishing, and the next
    # statement then sees what that one has written.
    await db.execute(_JOBS, {"stages": list(feature.stages), "library": library_id})
    row = (await db.execute(_ROWS[feature.name], {"library": library_id})).one()
    if row.people:
        # Not in the statement above: people and faces point at each other, and one statement must
        # not change a row twice.
        await db.execute(_PEOPLE, {"library": library_id})
    await db.commit()
    return Erased(row.faces, row.people, row.pictures, row.vectors)


async def loose_pictures(
    db: AsyncSession,
    store: Callable[[], Awaitable[ObjectStore]],
    *,
    library_id: uuid.UUID | None = None,
    seconds: float,
    evict: Callable[[Sequence[str]], object] | None = None,
) -> int:
    """Delete the face pictures no face refers to, for ``seconds`` at most. Commits. ``store`` is
    asked only when there are any; ``evict`` takes the keys out of the ciphertext cache. Returns how
    many went."""
    started = time.monotonic()
    done = 0
    where = [
        StoredObject.role == "facecrop",
        ~exists().where(Face.crop_object_id == StoredObject.id),
    ]
    if library_id is not None:
        where.append(StoredObject.library_id == library_id)
    while True:
        found = await db.execute(
            select(StoredObject.id, StoredObject.key).where(*where).limit(BATCH)
        )
        batch = dict(found.tuples().all())
        if not batch:
            return done
        await (await store()).delete(list(batch.values()))
        if evict is not None:
            evict(list(batch.values()))
        await db.execute(delete(StoredObject).where(StoredObject.id.in_(list(batch))))
        await db.commit()
        done += len(batch)
        if len(batch) < BATCH or time.monotonic() - started > seconds:
            return done
