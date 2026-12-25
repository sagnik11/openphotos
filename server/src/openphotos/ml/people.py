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
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import ARRAY, bindparam, select, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.stages import STAGE_PEOPLE_GROUP
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.people import PEOPLE_PARAMS, PEOPLE_SQL, Listed
from openphotos.ml import manifest, vectors
from openphotos.ml.features import LISTED, PEOPLE, switched_on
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

    return DetectRules(**model.settings.get("detect", {})), Rules(
        **model.settings.get("people", {})
    )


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


async def load(db: AsyncSession, keyring: "Keyring", library_id: uuid.UUID, model: Model) -> Loaded:
    """All faces that may shape a person: of photos that Photos shows, and with a vector of the
    current model."""
    rows: list[Any] = []
    parts: list[Any] = []
    after = seen = 0
    while True:
        params = {"library": library_id, "model": model.model, "after": after, "limit": BATCH}
        batch = (await db.execute(_FACES, params)).all()
        if batch:
            after = batch[-1].seq
            matrix, opened = await _open(db, keyring, library_id, model, batch)
            parts.append(matrix)
            rows += opened
            seen += len(batch)
        if len(batch) < BATCH:
            break
    refused = (await db.execute(_NOT_PEOPLE, {"library": library_id})).tuples()
    return _loaded(library_id, model, parts, rows, seen, refused)


async def load_best(
    db: AsyncSession,
    keyring: "Keyring",
    library_id: uuid.UUID,
    model: Model,
    people: Sequence[uuid.UUID],
    good: float,
    *,
    refused: Iterable[tuple[uuid.UUID, uuid.UUID]],
    key_version: int,
) -> Loaded:
    """Enough to say who may be who: not more than some thousand faces. One statement:
    ``key_version`` is the active one, and ``refused`` who is not whom, read before."""
    params = {"library": library_id, "model": model.model, "people": list(people), "good": good}
    batch = (await db.execute(_BEST_FACES, params)).all()
    matrix, rows = await _open(db, keyring, library_id, model, batch, version=key_version)
    return _loaded(library_id, model, [matrix], rows, len(batch), refused)


async def _open(
    db: AsyncSession,
    keyring: "Keyring",
    library_id: uuid.UUID,
    model: Model,
    rows: Sequence[Any],
    *,
    version: int | None = None,
) -> tuple[Any, list[Any]]:
    """The vectors, and the rows they belong to, without the sealed bytes."""
    sealer = await vectors.sealer(
        keyring, SqlKeyRepository(db), library_id, [r.vector_enc for r in rows], version=version
    )

    def opening() -> tuple[Any, list[Any]]:
        import numpy as np

        found, kept = bytearray(), list[Any]()
        for row in rows:
            try:
                data = sealer.open(
                    row.vector_enc, kind=vectors.VectorKind.FACE, row_id=row.id, model=model.model
                )
            except (AuthError, FormatError):
                continue
            if len(data) == 2 * model.dim:
                found += data
                kept.append((row.id, row.person_id, row.asset_id, row.frame, row.quality))
        matrix = np.frombuffer(bytes(found), dtype="<f2").reshape(-1, model.dim)
        return matrix.astype(np.float32), kept

    return await asyncio.to_thread(opening)


def _loaded(
    library_id: uuid.UUID,
    model: Model,
    parts: list[Any],
    kept: list[Any],
    seen: int,
    refused: Iterable[tuple[uuid.UUID, uuid.UUID]],
) -> Loaded:
    import numpy as np

    from openphotos.ml.faces_people import Faces

    at = {row[0]: i for i, row in enumerate(kept)}
    not_people: dict[int, set[uuid.UUID]] = {}
    for face, person in refused:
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
        unreadable=seen - len(kept),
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


# Only what is still nobody's: the user may have been faster. Locked in a statement of its own, so
# that the next one sees everything that was said about them until then.
_FREE = text(
    """
SELECT id FROM faces
WHERE id = ANY(:faces) AND library_id = :library AND person_id IS NULL AND assigned_by IS NULL
  AND forgotten_at IS NULL
ORDER BY id FOR UPDATE"""
).bindparams(bindparam("library", type_=UUID(as_uuid=True)), bindparam("faces", type_=UUIDS))

_KEEP = text(
    """
WITH made AS (
    INSERT INTO people (id, library_id) SELECT unnest(:new), :library
), given AS (
    UPDATE faces f SET person_id = g.person, assigned_by = 'auto'
    FROM unnest(:faces, :people) AS g(face, person)
    WHERE f.id = g.face AND f.library_id = :library AND f.person_id IS NULL
      AND f.assigned_by IS NULL AND f.forgotten_at IS NULL
      AND (g.person = ANY(:new) OR EXISTS (
          SELECT 1 FROM people p WHERE p.id = g.person AND p.library_id = :library))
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
    db: AsyncSession,
    library_id: uuid.UUID,
    ids: Sequence[uuid.UUID],
    decision: Decision,
    *,
    smallest: int,
) -> int:
    """Returns how many faces were given to somebody. A new group that has fewer than ``smallest``
    faces left is none."""
    rows = [*decision.given, *(row for group in decision.groups for row in group)]
    if not rows:
        return 0
    asked = {"library": library_id, "faces": [ids[row] for row in rows]}
    free = set(await db.scalars(_FREE, asked))
    groups = [[ids[row] for row in group if ids[row] in free] for group in decision.groups]
    groups = [group for group in groups if len(group) >= smallest]
    new = [uuid7() for _ in groups]
    pairs = [(ids[row], who) for row, who in decision.given.items() if ids[row] in free]
    pairs += [(face, new[i]) for i, group in enumerate(groups) for face in group]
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


# --- Suggestions -----------------------------------------------------------------------------


@dataclass(frozen=True)
class IsThis:
    """Is this face that person?"""

    face_id: uuid.UUID
    asset_id: uuid.UUID
    person: Listed


@dataclass(frozen=True)
class SamePerson:
    a: Listed
    b: Listed


MOST_PEOPLE = 500  # that are compared
SAME_FIRST = 20  # of the suggestions, if there are others too

# All but the faces, in one statement: the database may be a quarter of a second away.
_KNOWN = [
    text("(SELECT key_version FROM libraries WHERE id = :library) AS key_version"),
    text(f"(SELECT jsonb_agg(l) FROM ({PEOPLE_SQL}) l) AS people").bindparams(  # noqa: S608
        *PEOPLE_PARAMS
    ),
    text(
        "(SELECT jsonb_agg(jsonb_build_array(person_a, person_b)) FROM people_apart "
        "WHERE library_id = :library) AS apart"
    ),
    text(
        "(SELECT jsonb_agg(jsonb_build_array(face_id, person_id)) FROM face_not_person "
        "WHERE library_id = :library) AS refused"
    ),
]


def _pairs(found: list[list[str]] | None) -> list[tuple[uuid.UUID, uuid.UUID]]:
    return [(uuid.UUID(a), uuid.UUID(b)) for a, b in found or []]


def _day(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


async def suggestions(
    db: AsyncSession, keyring: "Keyring", library_id: uuid.UUID, limit: int
) -> list[IsThis | SamePerson] | None:
    """What the grouping was not sure about: people who may be one, and faces that may be somebody
    who has a name. Never what the user has said no to. ``None``: people is switched off. Two
    statements, and the connection is given back before comparing."""
    asked = select(switched_on(PEOPLE, library_id).label("on"), *_KNOWN)
    row = (await db.execute(asked, {"library": library_id, "hidden": False, "ids": None})).one()
    if not row.on:
        return None
    listed = [
        Listed(
            id=uuid.UUID(p["id"]),
            name=p["name"],
            hidden=p["hidden"],
            count=p["photos"],
            cover_face_id=uuid.UUID(p["cover"]) if p["cover"] else None,
            first=_day(p["first"]),
            last=_day(p["last"]),
        )
        for p in (row.people or [])[:MOST_PEOPLE]
    ]
    known = {p.id: p for p in listed if p.shown}
    if not known:
        return []
    model = manifest.model("people")
    _, rules = rules_of(model)
    apart = {frozenset(pair) for pair in _pairs(row.apart)}
    loaded = await load_best(
        db,
        keyring,
        library_id,
        model,
        list(known),
        rules.good,
        refused=_pairs(row.refused),
        key_version=row.key_version,
    )
    await db.rollback()

    def compare(check: Callable[[], None]) -> tuple[list[Any], list[Any]]:
        index = learn(loaded.faces, rules, check)
        if not len(index):
            return [], []
        return (
            index.suggest_same(4 * limit, apart, check),
            index.suggest_faces(loaded.faces, 4 * limit, check),
        )

    pairs, faces = await in_thread(compare)
    # Two names are two people: the user has said so.
    same = [
        SamePerson(*sorted((known[a], known[b]), key=lambda p: (p.name is None, -p.count)))
        for a, b in pairs
        if known[a].name is None or known[b].name is None
    ]
    who = [
        IsThis(loaded.ids[row], loaded.assets[row], known[person])
        for row, person in faces
        if known[person].name is not None
    ]
    return [*same[:SAME_FIRST], *who, *same[SAME_FIRST:]][:limit]


# --- Queueing --------------------------------------------------------------------------------

# One row for a library, used again and again. One that runs is left alone: what is new may come
# too late for it. The id is made of the library: two jobs that find faces at the same time queue
# one grouping, not two.
_QUEUE = text(
    """
WITH waiting AS (
    UPDATE jobs SET
        status = 'queued', priority = :priority, model_version = :version, max_attempts = :attempts,
        attempts = 0, error = NULL, locked_by = NULL, lease_expires_at = NULL,
        created_at = CASE WHEN status = 'queued' THEN created_at ELSE :now END,
        run_after = CASE WHEN status = 'queued'
            THEN LEAST(created_at + :at_most, CAST(:now AS timestamptz) + :settle)
            ELSE CAST(:now AS timestamptz) + :settle END,
        updated_at = :now
    WHERE id = (SELECT id FROM jobs WHERE library_id = :library AND stage = :stage
                    AND status <> 'running'
                ORDER BY status = 'queued' DESC, updated_at DESC LIMIT 1)
      AND status <> 'running'
    RETURNING 1
)
INSERT INTO jobs (id, library_id, stage, status, priority, model_version, max_attempts, run_after,
                  created_at, updated_at)
SELECT CAST(md5(:library || CAST(:stage AS text) || (
           SELECT count(*) FROM jobs WHERE library_id = :library AND stage = :stage)) AS uuid),
       :library, :stage, 'queued', :priority, :version, :attempts,
       CAST(:now AS timestamptz) + :settle, :now, :now
WHERE NOT EXISTS (SELECT 1 FROM waiting)
ON CONFLICT (id) DO NOTHING"""
).bindparams(bindparam("library", type_=UUID(as_uuid=True)))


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
    }
    await db.execute(_QUEUE, params)


_TIDY = text(
    """
WITH old AS (
    DELETE FROM people_merges WHERE created_at < now() - interval '1 minute'
)
DELETE FROM people p WHERE p.name IS NULL AND p.created_at < now() - interval '1 hour'
    AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.person_id = p.id)
    AND NOT EXISTS (SELECT 1 FROM people_merges m
                    WHERE m.target_id = p.id AND m.created_at >= now() - interval '1 minute')"""
)


async def tidy(db: AsyncSession) -> None:
    """Merges that can no longer be undone, and groups nobody named that have no face left."""
    await db.execute(_TIDY)
