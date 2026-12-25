"""People: ``faces`` finds the faces in a photo or video, ``people-group`` says who is who.

``faces`` looks at the large preview, or at up to three frames of a video. Of each face it stores
where it is, how much it says (its quality), a sealed vector and a small encrypted picture. When it
looks at a photo again, a face in the same place stays the same face, with its person. One that a
user said is no face is not found again.

``people-group`` runs once for a library, when no more faces were found for a while. It compares
the faces that have nobody with the people of the library, and makes new people of those left. It
changes nothing that a person or a user has decided (``openphotos.ml.people``).

Nothing here derives anything else about anybody: no age, no gender, no mood.
"""

import asyncio
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import bindparam, delete, exists, insert, select, text, update
from sqlalchemy.dialects.postgresql import UUID

from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Face, FaceNotPerson, FaceVector, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.limits import QUIET_AT_ONCE
from openphotos.jobs.registry import JobContext, NotWanted, PermanentError, register
from openphotos.jobs.stages import STAGE_FACES, STAGE_PEOPLE_GROUP
from openphotos.jobs.thumbs import derived_key
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media.sandbox import SandboxLimits, webps
from openphotos.ml import looking, manifest, people, vectors, work
from openphotos.ml.features import PEOPLE, wanted

if TYPE_CHECKING:
    from openphotos.ml.faces_embed import Face as Seen
    from openphotos.ml.faces_image import Pixels
    from openphotos.ml.faces_people import Rules

STILL = ("preview2048", "thumb_m", "thumb256")
SIDE = 2048
SAME_FACE = 0.5  # intersection over union from which it is the face that was there before
DECIDED = 0.4  # the same for one the user has said something about
AT_ONCE = 8  # objects written at the same time
MIB = 1024 * 1024

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Known:
    """A face that is stored already."""

    id: uuid.UUID
    frame: int
    box: Box
    # The user has said who it is or is not, or has removed who it was. The row must stay: what was
    # said would be lost with it.
    decided: bool
    forgotten: bool
    crop_id: uuid.UUID | None


@dataclass(frozen=True)
class Spotted:
    frame: int
    face: "Seen"
    known: Known | None = None


@register(STAGE_FACES, version="1", concurrency=QUIET_AT_ONCE, timeout=900.0, quiet=True)
async def faces(ctx: JobContext) -> None:
    asset_id = ctx.job.asset_id
    if asset_id is None:
        raise PermanentError("faces job has no asset")
    async with work.item(ctx, PEOPLE) as item:
        async with ctx.reader() as db:
            look = await looking.load(ctx, db, asset_id)
            if look is None:
                # In the trash. Not "done": if it comes back somebody has to look at it.
                raise NotWanted
            known = await _known(db, asset_id)
        still = None if look.kind == "video" else await looking.still(ctx, look, STILL)
        async with ctx.turn():
            encoded = [still] if still is not None else await looking.frames(ctx, look)
            found = await _faces(ctx, item, encoded, known)
            crops = await _encoded(ctx, [one.face.picture.tobytes() for one in found])
        if found or known:
            await _store(ctx, look, item.model, found, crops, known)
        ctx.log.info("faces looked for", extra={"count": len(found)})


async def _faces(
    ctx: JobContext, item: work.Item, encoded: list[bytes], known: list[Known]
) -> list[Spotted]:
    pictures = [await _pixels(ctx, data) for data in encoded]
    detecting, grouping = people.rules_of(item.model)
    async with item.onnx("detect") as detector, item.onnx("embed") as recogniser:

        def looks() -> list[Spotted]:
            from openphotos.ml.faces_embed import look_at

            found = [
                Spotted(frame, face)
                for frame, picture in enumerate(pictures)
                for face in look_at(detector.raw, recogniser.raw, picture, detecting)
            ]
            found = settle(found, known, grouping)
            return found + again(recogniser.raw, pictures, found, known)

        return await asyncio.to_thread(looks)


async def _pixels(ctx: JobContext, encoded: bytes) -> "Pixels":
    import numpy as np

    picture = await looking.rgb(ctx, encoded, width=SIDE, height=SIDE)
    return np.frombuffer(picture.rgb, dtype=np.uint8).reshape(picture.height, picture.width, 3)


async def _known(db: Any, asset_id: uuid.UUID) -> list[Known]:
    rows = await db.execute(
        select(
            Face.id,
            Face.frame,
            Face.box,
            Face.assigned_by,
            Face.forgotten_at,
            Face.crop_object_id,
            exists().where(FaceNotPerson.face_id == Face.id).label("refused"),
        ).where(Face.asset_id == asset_id)
    )
    return [
        Known(
            id=row.id,
            frame=row.frame,
            box=tuple(row.box),
            decided=row.assigned_by == "user" or row.refused,
            forgotten=row.forgotten_at is not None,
            crop_id=row.crop_object_id,
        )
        for row in rows
    ]


# --- Which face is which ---------------------------------------------------------------------


def overlap(a: Box, b: Box) -> float:
    """Intersection over union."""
    across = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    down = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if across <= 0 or down <= 0:
        return 0.0
    shared = across * down
    return shared / (a[2] * a[3] + b[2] * b[3] - shared)


def once_each(found: list[Spotted], rules: "Rules") -> list[Spotted]:
    """Somebody who is in several frames of a video, once: where they were the last time, else where
    they are seen best."""

    def rank(one: Spotted) -> tuple[bool, bool, bool, float]:
        old = one.known
        return (
            old is None or not old.forgotten,
            old is None or not old.decided,
            old is None,
            -one.face.quality,
        )

    kept: list[Spotted] = []
    for one in sorted(found, key=rank):
        if not any(
            one.frame != other.frame and float(one.face.vector @ other.face.vector) >= rules.link
            for other in kept
        ):
            kept.append(one)
    return sorted(kept, key=lambda seen: seen.frame)


def match(found: list[Spotted], known: list[Known]) -> list[Spotted]:
    """Finds each face among those of the last time."""
    pairs = sorted(
        (
            (overlap(one.face.box, old.box), i, old)
            for i, one in enumerate(found)
            for old in known
            if old.frame == one.frame
        ),
        key=lambda pair: (-pair[0], pair[1]),
    )
    of: dict[int, Known] = {}
    taken: set[uuid.UUID] = set()
    for alike, i, old in pairs:
        enough = DECIDED if old.forgotten or old.decided else SAME_FACE
        if i in of or old.id in taken or alike < enough:
            continue
        of[i] = old
        taken.add(old.id)
    return [replace(one, known=of.get(i)) for i, one in enumerate(found)]


def settle(found: list[Spotted], known: list[Known], rules: "Rules") -> list[Spotted]:
    """The faces to store. What a user said is no face is left out, in the other frames too."""
    once = once_each(match(found, known), rules)
    return [one for one in once if one.known is None or not one.known.forgotten]


def again(
    recogniser: Any, pictures: "list[Pixels]", found: list[Spotted], known: list[Known]
) -> list[Spotted]:
    """The faces a user has decided about that were not found this time: with another model perhaps.
    They stay where they are. Their quality is 0, so they say nothing about what the person looks
    like."""
    import numpy as np

    from openphotos.ml.faces_embed import ALIGNED_SIDE, TEMPLATE, align, embed, face_picture
    from openphotos.ml.faces_embed import Face as Seen

    there = {one.known.id for one in found if one.known is not None}
    out: list[Spotted] = []
    for old in known:
        if not old.decided or old.forgotten or old.id in there:
            continue
        picture = pictures[min(old.frame, len(pictures) - 1)]
        size = np.array([picture.shape[1], picture.shape[0]] * 2) * np.array(old.box)
        aligned = align(picture, size[:2] + TEMPLATE / ALIGNED_SIDE * size[2:])
        vector = None if aligned is None else embed(recogniser, aligned)
        if vector is None:
            continue
        crop = face_picture(picture, old.box)
        out.append(Spotted(old.frame, Seen(old.box, 0.0, 0.0, vector, crop), old))
    return out


# --- Writing ---------------------------------------------------------------------------------

# The photo is still there, and the user has not said anything about its faces meanwhile that this
# would undo: from here on they wait.
_STILL_THERE = text(
    """
SELECT a.id, f.id AS face, f.forgotten_at IS NOT NULL AS forgotten,
       f.assigned_by = 'user' AS by_user
FROM (SELECT id FROM assets WHERE id = :asset AND trashed_at IS NULL
          AND purge_requested_at IS NULL FOR KEY SHARE) a
    LEFT JOIN (SELECT id, asset_id, forgotten_at, person_id, assigned_by FROM faces
               WHERE asset_id = :asset FOR UPDATE) f ON f.asset_id = a.id"""
).bindparams(bindparam("asset", type_=UUID(as_uuid=True)))


class DecidedMeanwhile(Exception):  # noqa: N818 - not a failure: the next attempt sees it
    """The user has said something about a face that this job did not find."""

    def __init__(self) -> None:
        super().__init__("a face was corrected while the photo was looked at; looking again")


async def _store(
    ctx: JobContext,
    look: looking.Look,
    model: manifest.Model,
    found: list[Spotted],
    encoded: list[bytes],
    known: list[Known],
) -> None:
    # The active key, asked for only now: it may have changed since ``look``.
    async with ctx.reader() as reader:
        repo = SqlKeyRepository(reader)
        kek = await ctx.keyring.library_kek(repo, look.library_id)
        sealer = await vectors.sealer(ctx.keyring, repo, look.library_id, version=kek.version)
    crops = await _put_crops(ctx, look, kek, encoded)
    db = ctx.session
    rows = (await db.execute(_STILL_THERE, {"asset": look.asset_id})).all()
    if not rows:
        raise NotWanted
    now = {row.face: row for row in rows if row.face is not None}
    stored = [
        (one, crop)
        for one, crop in zip(found, crops, strict=True)
        if one.known is None or (one.known.id in now and not now[one.known.id].forgotten)
    ]
    kept = {one.known.id for one, _ in stored if one.known is not None}
    gone = [
        old.id
        for old in known
        if old.id in now and old.id not in kept and not old.decided and not now[old.id].forgotten
    ]
    if gone and (
        any(now[face].by_user for face in gone)
        # Asked only now that the faces are locked: nothing more can be said about them.
        or await db.scalar(select(exists().where(FaceNotPerson.face_id.in_(gone))))
    ):
        raise DecidedMeanwhile
    old_crops = [old.crop_id for old in known if old.crop_id and (old.id in kept or old.id in gone)]
    wanted_crops = {crop.id for _, crop in stored}
    db.add_all(crop for crop in crops if crop.id in wanted_crops)
    await db.flush()
    new: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    seals: list[dict[str, Any]] = []
    for one, crop in stored:
        face_id = uuid7() if one.known is None else one.known.id
        values = {
            "id": face_id,
            "box": [float(side) for side in one.face.box],
            "score": float(one.face.score),
            "quality": float(one.face.quality),
            "crop_object_id": crop.id,
        }
        if one.known is None:
            place = {
                "library_id": look.library_id,
                "asset_id": look.asset_id,
                "frame": one.frame,
            }
            new.append(values | place)
        else:
            changed.append(values)
        data = vectors.pack(one.face.vector)
        sealed = sealer.seal(data, kind=vectors.VectorKind.FACE, row_id=face_id, model=model.model)
        seals.append(
            {
                "face_id": face_id,
                "library_id": look.library_id,
                "model": model.model,
                "vector_enc": sealed,
            }
        )
    if new:
        await db.execute(insert(Face), new)
    if changed:
        await db.execute(update(Face), changed)
    if gone:
        await db.execute(delete(Face).where(Face.id.in_(gone)))
    if kept:
        # Not changed in place: a new row has a new number, by which others see that it is new.
        await db.execute(delete(FaceVector).where(FaceVector.face_id.in_(list(kept))))
    if seals:
        await db.execute(insert(FaceVector), seals)
    unused = [crop.key for crop in crops if crop.id not in wanted_crops]
    if old_crops:
        unused += await db.scalars(
            delete(StoredObject)
            .where(StoredObject.id.in_(old_crops), StoredObject.role == Role.FACECROP.label)
            .returning(StoredObject.key)
        )
    if unused:
        ctx.on_commit(lambda: _delete_quietly(ctx, unused))
    await people.queue_grouping(db, look.library_id)


async def _encoded(ctx: JobContext, pictures: list[bytes]) -> list[bytes]:
    """The face pictures as files."""
    if not pictures:
        return []
    from openphotos.ml.faces_embed import PICTURE_SIDE

    settings = ctx.settings
    limits = SandboxLimits(
        timeout=settings.decode_timeout_seconds,
        memory_bytes=settings.decode_memory_mb * MIB,
        max_pixels=settings.decode_max_pixels,
    )
    return await webps(pictures, limits, width=PICTURE_SIDE, height=PICTURE_SIDE)


async def _put_crops(
    ctx: JobContext, look: looking.Look, kek: Kek, encoded: list[bytes]
) -> list[StoredObject]:
    """The face pictures, written as new objects. They go again if the job does not commit."""
    if not encoded:
        return []
    store = EncryptedStore(await ctx.object_store())
    ids = [uuid7() for _ in encoded]
    ctx.on_rollback(lambda: _delete_quietly(ctx, [derived_key(i) for i in ids]))
    turns = asyncio.Semaphore(AT_ONCE)

    async def put(object_id: uuid.UUID, body: bytes) -> StoredObject:
        key = derived_key(object_id)
        async with turns:
            stored = await store.put(
                key, body, kek=kek, role=Role.FACECROP, object_id=object_id, size=len(body)
            )
        return StoredObject(
            id=object_id,
            library_id=look.library_id,
            asset_id=look.asset_id,
            role=Role.FACECROP.label,
            key=key,
            bytes=stored.ciphertext_bytes,
            crypto_header=stored.header,
            plaintext_bytes=stored.plaintext_bytes,
            library_key_version=kek.version,
        )

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(put(i, body)) for i, body in zip(ids, encoded, strict=True)]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from failed  # its type says whether to retry
    return [task.result() for task in tasks]


async def _delete_quietly(ctx: JobContext, keys: list[str]) -> None:
    try:
        await (await ctx.object_store()).delete(keys)
    except Exception:  # the orphan sweep finds them
        ctx.log.warning("could not delete face pictures", extra={"keys": len(keys)})


# --- Grouping --------------------------------------------------------------------------------


@register(STAGE_PEOPLE_GROUP, version="1", concurrency=1, timeout=1800.0, quiet=True)
async def people_group(ctx: JobContext) -> None:
    library_id, model = ctx.job.library_id, manifest.model(PEOPLE.name)
    _, rules = people.rules_of(model)
    async with ctx.reader() as db:
        if not PEOPLE.allowed(ctx.settings) or not await wanted(db, PEOPLE, library_id):
            raise NotWanted
        if await people.vectors_missing(db, library_id, model, PEOPLE.version):
            # The last ``faces`` job, or ``ml-backfill`` when nothing is left to do, asks again.
            raise NotWanted
        loaded = await people.load(db, ctx.keyring, library_id, model)
    if loaded.unreadable:
        ctx.log.warning("face vectors that do not open", extra={"count": loaded.unreadable})
    async with ctx.turn():
        decision = await people.in_thread(lambda check: people.decide(loaded.faces, rules, check))
    given = await people.keep(
        ctx.session, library_id, loaded.ids, decision, smallest=rules.min_group
    )
    ctx.log.info(
        "faces grouped",
        extra={"faces": len(loaded.ids), "given": given, "groups": len(decision.groups)},
    )
