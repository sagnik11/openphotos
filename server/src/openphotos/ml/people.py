"""The faces of one library, from the database to ``faces_people`` and back.

``load`` reads and opens the vectors, ``decide`` says who is who (in a thread), ``keep`` writes it.
What a user has decided is never read as a question: a face that has a person stays with them, and a
face of a person who was removed is not even loaded.

Vectors live in memory for as long as one grouping or one request for suggestions takes, and are
never logged.
"""

import asyncio
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import ARRAY, Boolean, bindparam, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.stages import STAGE_PEOPLE_GROUP
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import vectors
from openphotos.ml.features import LISTED
from openphotos.ml.manifest import Model

if TYPE_CHECKING:
    from openphotos.keys.keyring import Keyring
    from openphotos.ml.faces_detect import DetectRules
    from openphotos.ml.faces_people import Faces, Rules

T = TypeVar("T")

BATCH = 5000
UUIDS = ARRAY(UUID(as_uuid=True))
# A grouping starts when no face was found for so long, but does not wait longer than that.
SETTLE = timedelta(seconds=45)
AT_MOST = timedelta(minutes=15)


def rules_of(model: Model) -> "tuple[DetectRules, Rules]":
    """The thresholds that belong to the model, from the manifest."""
    from openphotos.ml.faces_detect import DetectRules
    from openphotos.ml.faces_people import Rules

    return DetectRules(**model.settings.get("detect", {})), Rules(**model.settings.get("people", {}))


async def in_thread(work: Callable[[Callable[[], None]], T]) -> T:
    """Runs ``work(check)`` in a thread. It calls ``check`` now and then, which ends it when nobody
    waits for the answer any more."""
    stop = threading.Event()

    def check() -> None:
        if stop.is_set():
            raise RuntimeError("cancelled")

    try:
        return await asyncio.to_thread(work, check)
    except asyncio.CancelledError:
        stop.set()
        raise


# --- Reading ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Loaded:
    ids: list[uuid.UUID]  # of the faces, a row each
    assets: list[uuid.UUID]
    faces: "Faces"
    unreadable: int = 0


_FACES = text(
    f"""
SELECT v.seq, v.vector_enc, f.id, f.person_id, f.asset_id, f.frame, f.quality
FROM face_vectors v JOIN faces f ON f.id = v.face_id JOIN assets a ON a.id = f.asset_id
WHERE v.library_id = :library AND v.model = :model AND v.seq > :after
  AND f.forgotten_at IS NULL AND (f.person_id IS NOT NULL OR f.assigned_by IS NULL) AND {LISTED}
ORDER BY v.seq LIMIT :limit"""  # noqa: S608
).bindparams(bindparam("library", type_=UUID(as_uuid=True)))

# For suggestions: the best faces of each person, and the best that have nobody.
_BEST_FACES = text(
    f"""
WITH ranked AS (
    SELECT f.id, f.person_id, f.asset_id, f.frame, f.quality,
           row_number() OVER (PARTITION BY f.person_id ORDER BY f.quality DESC, f.id) AS place
    FROM faces f JOIN assets a ON a.id = f.asset_id
    WHERE f.library_id = :library AND f.forgotten_at IS NULL AND {LISTED}
      AND (f.person_id = ANY(:people)
           OR (f.person_id IS NULL AND f.assigned_by IS NULL AND f.quality >= :good))
)
SELECT v.seq, v.vector_enc, r.id, r.person_id, r.asset_id, r.frame, r.quality
FROM ranked r JOIN face_vectors v ON v.face_id = r.id AND v.model = :model
WHERE r.place <= CASE WHEN r.person_id IS NULL THEN 4000 ELSE 40 END
ORDER BY v.seq"""  # noqa: S608
).bindparams(bindparam("library", type_=UUID(as_uuid=True)), bindparam("people", type_=UUIDS))

_NOT_PEOPLE = text(
    "SELECT face_id, person_id FROM face_not_person WHERE library_id = :library"
).bindparams(bindparam("library", type_=UUID(as_uuid=True)))


async def load(
    db: AsyncSession, keyring: "Keyring", library_id: uuid.UUID, model: Model
) -> Loaded:
    """All faces that may shape a person: of photos that Photos shows, and with a vector of the
    current model."""
    rows: list[Any] = []
    parts: list[Any] = []
    after = 0
    while True:
        params = {"library": library_id, "model": model.model, "after": after, "limit": BATCH}
        batch = (await db.execute(_FACES, params)).all()
        if batch:
            after = batch[-1].seq
            opened = await _open(db, keyring, library_id, model, batch)
            parts.append(opened[0])
            rows += opened[1]
        if len(batch) < BATCH:
            break
    return await _loaded(db, library_id, model, parts, rows)


async def load_best(
    db: AsyncSession,
    keyring: "Keyring",
    library_id: uuid.UUID,
    model: Model,
    people: Sequence[uuid.UUID],
    good: float,
) -> Loaded:
    """Enough to say who may be who: not more than some thousand faces."""
    params = {"library": library_id, "model": model.model, "people": list(people), "good": good}
    batch = (await db.execute(_BEST_FACES, params)).all()
    matrix, rows = await _open(db, keyring, library_id, model, batch)
    return await _loaded(db, library_id, model, [matrix], rows)


async def _open(
    db: AsyncSession, keyring: "Keyring", library_id: uuid.UUID, model: Model, rows: Sequence[Any]
) -> tuple[Any, list[Any]]:
    """The vectors, and the rows they belong to, without the sealed bytes."""
    sealer = await vectors.sealer(
        keyring, SqlKeyRepository(db), library_id, [row.vector_enc for row in rows]
    )

    def opening() -> tuple[Any, list[Any]]:
        import numpy as np

        kind, found, kept = vectors.VectorKind.FACE, bytearray(), list[Any]()
        for seq, sealed, *row in rows:
            try:
                data = sealer.open(sealed, kind=kind, row_id=row[0], model=model.model)
            except (AuthError, FormatError):
                data = b""
            if len(data) == 2 * model.dim:
                found += data
                kept.append(row)
            else:
                kept.append(None)
                del seq
        matrix = np.frombuffer(bytes(found), dtype="<f2").reshape(-1, model.dim)
        return matrix.astype(np.float32), kept

    return await asyncio.to_thread(opening)


async def _loaded(
    db: AsyncSession, library_id: uuid.UUID, model: Model, parts: list[Any], rows: list[Any]
) -> Loaded:
    import numpy as np

    from openphotos.ml.faces_people import Faces

    kept = [row for row in rows if row is not None]
    at = {row[0]: i for i, row in enumerate(kept)}
    not_people: dict[int, set[uuid.UUID]] = {}
    for face, person in (await db.execute(_NOT_PEOPLE, {"library": library_id})).tuples():
        if face in at:
            not_people.setdefault(at[face], set()).add(person)
    empty = np.zeros((0, model.dim), dtype=np.float32)
    return Loaded(
        ids=[row[0] for row in kept],
        assets=[row[2] for row in kept],
        faces=Faces(
            library_id=library_id,
            vectors=np.concatenate([empty, *parts]),
            quality=np.array([row[4] for row in kept], dtype=np.float32),
            pictures=[(row[2], row[3]) for row in kept],
            people=[row[1] for row in kept],
            not_people=not_people,
        ),
        unreadable=len(rows) - len(kept),
    )


# --- Grouping --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    given: dict[int, uuid.UUID]  # row to a person there is
    groups: list[list[int]]  # rows that are a new person each


def learn(faces: "Faces", rules: "Rules", check: Callable[[], None]) -> Any:
    """What the people of these faces look like, as a ``PeopleIndex``."""
    import numpy as np

    from openphotos.ml.faces_people import PeopleIndex

    rows_of: dict[Any, list[int]] = {}
    for row, person in enumerate(faces.people):
        if person is not None:
            rows_of.setdefault(person, []).append(row)
    index = PeopleIndex(faces.library_id, rules)
    for person, rows in rows_of.items():
        check()
        at = np.array(rows, dtype=np.intp)
        index.set_person(person, faces.vectors[at], faces.quality[at])
    return index


def decide(faces: "Faces", rules: "Rules", check: Callable[[], None]) -> Decision:
    """First the people there are, then new groups of those who are left."""
    from openphotos.ml.faces_people import new_groups

    given: dict[int, Any] = learn(faces, rules, check).assign(faces, check)
    people = [given.get(row, person) for row, person in enumerate(faces.people)]
    return Decision(given, new_groups(replace(faces, people=people), rules, check))


# Only what is still nobody's: the user may have been faster.
_KEEP = text(
    """
WITH made AS (
    INSERT INTO people (id, library_id) SELECT unnest(:new), :library
), given AS (
    UPDATE faces f SET person_id = g.person, assigned_by = 'auto'
    FROM unnest(:faces, :people) AS g(face, person)
    WHERE f.id = g.face AND f.library_id = :library AND f.person_id IS NULL
      AND f.assigned_by IS NULL AND f.forgotten_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM face_not_person n
                      WHERE n.face_id = g.face AND n.person_id = g.person)
    RETURNING 1
)
SELECT count(*) FROM given"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)),
    *(bindparam(name, type_=UUIDS) for name in ("new", "faces", "people")),
)


async def keep(
    db: AsyncSession, library_id: uuid.UUID, ids: Sequence[uuid.UUID], decision: Decision
) -> int:
    """Returns how many faces were given to somebody."""
    new = [uuid7() for _ in decision.groups]
    pairs = [(ids[row], person) for row, person in decision.given.items()]
    pairs += [(ids[row], new[i]) for i, rows in enumerate(decision.groups) for row in rows]
    if not pairs:
        return 0
    params = {
        "library": library_id,
        "new": new,
        "faces": [face for face, _ in pairs],
        "people": [person for _, person in pairs],
    }
    return int(await db.scalar(_KEEP, params) or 0)


_VECTORS_MISSING = text(
    f"""
SELECT EXISTS (
    SELECT 1 FROM faces f JOIN assets a ON a.id = f.asset_id
    WHERE f.library_id = :library AND f.person_id IS NOT NULL AND f.forgotten_at IS NULL
      AND {LISTED} AND a.preview_status = 'ready'
      AND NOT EXISTS (SELECT 1 FROM face_vectors v WHERE v.face_id = f.id AND v.model = :model)
      AND NOT EXISTS (SELECT 1 FROM jobs d WHERE d.asset_id = a.id AND d.stage = 'faces'
                      AND d.status = 'dead' AND d.model_version = :version))"""  # noqa: S608
).bindparams(bindparam("library", type_=UUID(as_uuid=True)))


async def vectors_missing(
    db: AsyncSession, library_id: uuid.UUID, model: Model, version: str
) -> bool:
    """Whether people who are there will only be known again when their photos have been looked at
    once more: after a restored backup, or with a new model. A grouping before that would make
    everybody anew."""
    params = {"library": library_id, "model": model.model, "version": version}
    return bool(await db.scalar(_VECTORS_MISSING, params))


# --- Queueing --------------------------------------------------------------------------------

_QUEUE = text(
    """
WITH waiting AS (
    UPDATE jobs SET run_after = LEAST(created_at + :at_most, CAST(:now AS timestamptz) + :settle),
                    updated_at = :now
    WHERE library_id = :library AND stage = :stage AND status = 'queued'
    RETURNING 1
)
INSERT INTO jobs (id, library_id, stage, status, priority, model_version, max_attempts, run_after,
                  created_at, updated_at)
SELECT gen_random_uuid(), :library, :stage, 'queued', :priority, :version, :attempts,
       CAST(:now AS timestamptz) + :settle, :now, :now
WHERE :enabled AND NOT EXISTS (SELECT 1 FROM waiting)"""
).bindparams(
    bindparam("library", type_=UUID(as_uuid=True)), bindparam("enabled", type_=Boolean())
)


async def queue_grouping(db: AsyncSession, library_id: uuid.UUID) -> None:
    """Group the faces of the library when things have settled. It wakes no worker that sleeps: what
    is new came from a job, or can wait for the next one."""
    from openphotos.jobs.registry import load_handlers

    spec = load_handlers()[STAGE_PEOPLE_GROUP]
    params = {
        "library": library_id,
        "stage": STAGE_PEOPLE_GROUP,
        "priority": queue.PRIORITY_ML,
        "version": spec.version,
        "attempts": spec.max_attempts,
        "now": queue.utcnow(),
        "settle": SETTLE,
        "at_most": AT_MOST,
        "enabled": True,
    }
    await db.execute(_QUEUE, params)


_TIDY = text(
    """
WITH old AS (
    DELETE FROM people_merges WHERE created_at < now() - interval '1 minute'
)
DELETE FROM people p WHERE p.name IS NULL AND p.created_at < now() - interval '1 hour'
    AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.person_id = p.id)"""
)


async def tidy(db: AsyncSession) -> None:
    """Merges that can no longer be undone, and groups nobody named that have no face left."""
    await db.execute(_TIDY)
