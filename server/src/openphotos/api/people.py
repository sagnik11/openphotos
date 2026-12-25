"""People (docs/design/search-and-people.md, section 7.3): who the server thinks is who in the
caller's own photos, and the caller's corrections.

* ``GET /api/people``, ``GET /api/people/{id}``, ``GET /api/people/{id}/faces``: lists.
* ``PATCH``, ``DELETE /api/people/{id}``, ``POST /api/people/merge`` and ``/merge/undo``.
* ``GET``, ``POST /api/people/suggestions``: what the server is not sure about.
* ``POST /api/faces/move``, ``DELETE /api/faces/{id}``, ``GET /api/faces/{id}/picture``.
* ``GET /api/assets/{id}/faces``: the faces in one photo.

Everything is about the caller's own library. A person or a face of another one answers 404, like
one that does not exist, and a photo somebody shared shows no faces. When people is switched off, by
the operator, the owner or the caller, none of these routes exists.
"""

import uuid
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store, require_keys_ready, require_store
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db, reads_only
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, Face, Person, StoredObject
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import people as service
from openphotos.library.listing import BadCursor, decode_cursor, encode_cursor
from openphotos.library.people import Listed, Missing, NameTaken
from openphotos.library.rows import sort_key_of
from openphotos.media import access
from openphotos.media.delivery import FACE_PICTURE, Target, deliver
from openphotos.ml import erase, features
from openphotos.ml import people as grouping
from openphotos.ml.features import PEOPLE

router = APIRouter(
    tags=["people"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(400, 401, 403, 404, 409, 422),
)

MAX_FACES = 500  # moved at once
MAX_PEOPLE = 100  # merged at once
MAX_SUGGESTIONS = 50
FACES_PAGE = 100
PICTURE_SECONDS = 5.0  # for deleting the picture of what is no face

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _off() -> HTTPException:
    return api_error(404, "not_found", "People is switched off.")


def _missing() -> HTTPException:
    return api_error(404, "not_found", "No such person, face or photo.")


def _name_taken(exc: NameTaken) -> HTTPException:
    error = api_error(409, "name_taken", "Somebody has this name already.")
    error.detail = {**dict[str, Any](error.detail), "personId": str(exc.person_id)}  # type: ignore[arg-type]
    return error


def _available(settings: AppSettings) -> None:
    if PEOPLE not in features.available(settings):
        raise _off()


async def _people_on(lib: Lib, db: Db, settings: AppSettings) -> None:
    _available(settings)
    if not await db.scalar(select(features.switched_on(PEOPLE, lib.library_id))):
        raise _off()


On = Depends(_people_on)


# --- Bodies ----------------------------------------------------------------------------------


class PersonOut(ApiModel):
    id: uuid.UUID
    name: str | None = Field(description="Null: nobody has said who it is")
    count: int = Field(description="Photos and videos the person is in")
    cover_face_id: uuid.UUID | None
    hidden: bool


class PersonDetail(PersonOut):
    first_taken_at: str | None = Field(description="Like ``sortKey`` of a photo")
    last_taken_at: str | None


class PeopleOut(ApiModel):
    items: list[PersonOut]


class PersonPatch(RequestModel):
    name: Name | None = None
    hidden: bool | None = None
    cover_face_id: uuid.UUID | None = None


class Merge(RequestModel):
    target_id: uuid.UUID
    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_PEOPLE)

    @model_validator(mode="after")
    def _others(self) -> Self:
        if self.target_id in self.source_ids:
            raise PydanticCustomError("merge_with_itself", "A person cannot be merged with itself")
        return self


class Merged(ApiModel):
    undo_id: uuid.UUID = Field(description="For ``/people/merge/undo``, valid for a minute")


class Undo(RequestModel):
    undo_id: uuid.UUID


class FaceOut(ApiModel):
    id: uuid.UUID
    asset_id: uuid.UUID
    quality: float
    assigned_by: str | None


class FacesPage(ApiModel):
    items: list[FaceOut]
    next_cursor: str | None


class PersonRef(ApiModel):
    id: uuid.UUID
    name: str | None


class FaceInPhoto(ApiModel):
    id: uuid.UUID
    box: list[float] = Field(description="x, y, width and height, 0 to 1, of the upright picture")
    person: PersonRef | None


class FacesInPhoto(ApiModel):
    items: list[FaceInPhoto]


class SuggestedFace(ApiModel):
    id: uuid.UUID
    asset_id: uuid.UUID


class FaceSuggestion(ApiModel):
    kind: Literal["face"] = "face"
    face: SuggestedFace
    person: PersonOut


class SameSuggestion(ApiModel):
    kind: Literal["same"] = "same"
    a: PersonOut
    b: PersonOut


class Suggestions(ApiModel):
    items: list[FaceSuggestion | SameSuggestion]


class Answer(RequestModel):
    kind: Literal["face", "same"]
    face_id: uuid.UUID | None = None
    person_id: uuid.UUID | None = None
    a: uuid.UUID | None = None
    b: uuid.UUID | None = None
    answer: Literal["yes", "no"]

    @model_validator(mode="after")
    def _whole(self) -> Self:
        face, same = (self.face_id, self.person_id), (self.a, self.b)
        asked, other = (face, same) if self.kind == "face" else (same, face)
        if None in asked or other != (None, None) or asked[0] == asked[1]:
            raise PydanticCustomError(
                "incomplete_answer", "face needs faceId and personId, same needs a and b"
            )
        return self


class Answered(ApiModel):
    undo_id: uuid.UUID | None = None  # when two people became one


class Move(RequestModel):
    """One of ``personId`` (null: not the person they have now) and ``newPerson`` (its name, or
    null)."""

    face_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_FACES)
    person_id: uuid.UUID | None = None
    new_person: Name | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if len(self.model_fields_set & {"person_id", "new_person"}) != 1:
            raise PydanticCustomError("move_where", "Exactly one of personId and newPerson")
        return self


class Moved(ApiModel):
    person_id: uuid.UUID | None


def _fields(person: Listed) -> dict[str, Any]:
    return {
        "id": person.id,
        "name": person.name,
        "count": person.count,
        "cover_face_id": person.cover_face_id,
        "hidden": person.hidden,
    }


def _out(person: Listed) -> PersonOut:
    return PersonOut(**_fields(person))


# --- People ----------------------------------------------------------------------------------


@router.get("/people", response_model=PeopleOut, dependencies=[On])
@reads_only
async def list_people(lib: Lib, db: Db, hidden: bool = False) -> PeopleOut:
    """Named first, then by the number of photos. A group nobody has named is listed from three
    photos on. ``hidden``: those the caller has hidden, and only those."""
    found = await service.people(db, lib.library_id, hidden=hidden)
    return PeopleOut(items=[_out(p) for p in found if hidden or p.shown])


@router.get("/people/suggestions", response_model=Suggestions, dependencies=[Depends(_available)])
@reads_only
async def get_suggestions(request: Request, lib: Lib, db: Db) -> Suggestions:
    """At most 50, computed now from the people as they are."""
    try:
        found = await grouping.suggestions(
            db, request.app.state.keyring, lib.library_id, MAX_SUGGESTIONS
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    if found is None:
        raise _off()
    return Suggestions(
        items=[
            FaceSuggestion(
                face=SuggestedFace(id=one.face_id, asset_id=one.asset_id), person=_out(one.person)
            )
            if isinstance(one, grouping.IsThis)
            else SameSuggestion(a=_out(one.a), b=_out(one.b))
            for one in found
        ]
    )


@router.post("/people/suggestions", response_model=Answered, dependencies=[On])
async def answer_suggestion(body: Answer, lib: Lib, db: Db) -> Answered:
    """Yes gives the face to the person, or merges ``b`` into ``a``. No is remembered."""
    library, undo_id = lib.library_id, None
    try:
        if body.kind == "face":
            assert body.face_id is not None and body.person_id is not None  # noqa: S101
            if body.answer == "yes":
                await service.give(db, library, [body.face_id], body.person_id)
            else:
                await service.not_theirs(db, library, [body.face_id], body.person_id)
        else:
            assert body.a is not None and body.b is not None  # noqa: S101
            if body.answer == "yes":
                undo_id = await service.merge(db, library, body.a, [body.b])
            else:
                await service.keep_apart(db, library, body.a, body.b)
    except Missing:
        raise _missing() from None
    await _changed(db, library)
    return Answered(undo_id=undo_id)


@router.post("/people/merge", response_model=Merged, dependencies=[On])
async def merge_people(body: Merge, lib: Lib, db: Db) -> Merged:
    """The sources become the target. A target without a name takes theirs."""
    try:
        undo_id = await service.merge(
            db, lib.library_id, body.target_id, list(dict.fromkeys(body.source_ids))
        )
    except Missing:
        raise _missing() from None
    await _changed(db, lib.library_id)
    return Merged(undo_id=undo_id)


@router.post("/people/merge/undo", response_model=Answered, dependencies=[On])
async def undo_merge(body: Undo, lib: Lib, db: Db) -> Answered:
    """The people are back with their ids, names and faces. 404 after a minute."""
    try:
        await service.undo(db, lib.library_id, body.undo_id)
    except Missing:
        raise _missing() from None
    await _changed(db, lib.library_id)
    return Answered()


@router.get("/people/{person_id}", response_model=PersonDetail, dependencies=[On])
@reads_only
async def get_person(person_id: uuid.UUID, lib: Lib, db: Db) -> PersonDetail:
    try:
        person = await service.person(db, lib.library_id, person_id)
    except Missing:
        raise _missing() from None
    return PersonDetail(
        **_fields(person),
        first_taken_at=sort_key_of(person.first) if person.first else None,
        last_taken_at=sort_key_of(person.last) if person.last else None,
    )


@router.patch("/people/{person_id}", response_model=PersonOut, dependencies=[On])
async def change_person(person_id: uuid.UUID, body: PersonPatch, lib: Lib, db: Db) -> PersonOut:
    """Only the fields that are sent. ``name: null`` takes the name away, ``coverFaceId: null``
    leaves the choice of the picture to the server. A name somebody else has: 409 ``name_taken``
    with ``personId``."""
    values = body.model_dump(exclude_unset=True)
    if values.get("hidden", True) is None:
        del values["hidden"]
    try:
        await service.change(db, lib.library_id, person_id, values)
        person = await service.person(db, lib.library_id, person_id)
    except Missing:
        raise _missing() from None
    except NameTaken as exc:
        raise _name_taken(exc) from None
    await db.commit()
    return _out(person)


@router.delete("/people/{person_id}", status_code=204, response_class=Response, dependencies=[On])
async def remove_person(person_id: uuid.UUID, lib: Lib, db: Db) -> Response:
    """Forgets the group and its name. No photo is touched. Its faces form no group again, but can
    be given to somebody one by one."""
    try:
        await service.remove(db, lib.library_id, person_id)
    except Missing:
        raise _missing() from None
    await db.commit()
    return Response(status_code=204)


@router.get("/people/{person_id}/faces", response_model=FacesPage, dependencies=[On])
@reads_only
async def list_faces(
    person_id: uuid.UUID,
    lib: Lib,
    db: Db,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = FACES_PAGE,
) -> FacesPage:
    """The faces of a person, those in the newest photos first."""
    try:
        after = decode_cursor(cursor) if cursor else None
        rows = await service.faces_of(db, lib.library_id, person_id, after=after, limit=limit + 1)
    except BadCursor:
        raise api_error(400, "bad_cursor", "The cursor is not one of this list.") from None
    except Missing:
        raise _missing() from None
    page = rows[:limit]
    return FacesPage(
        items=[
            FaceOut(id=r.id, asset_id=r.asset_id, quality=r.quality, assigned_by=r.assigned_by)
            for r in page
        ],
        next_cursor=encode_cursor(page[-1].taken_at_sort, page[-1].id)
        if len(rows) > limit
        else None,
    )


# --- Faces -----------------------------------------------------------------------------------


@router.post("/faces/move", response_model=Moved, dependencies=[On])
async def move_faces(body: Move, lib: Lib, db: Db) -> Moved:
    """To a person, to a new one, or (``personId: null``) away from the person they have. The
    server never changes that again."""
    faces, library = list(dict.fromkeys(body.face_ids)), lib.library_id
    person_id = body.person_id
    try:
        if "new_person" in body.model_fields_set:
            person_id = await service.give_to_new(db, library, faces, body.new_person)
        elif person_id is not None:
            await service.give(db, library, faces, person_id)
        else:
            await service.not_theirs(db, library, faces)
    except Missing:
        raise _missing() from None
    except NameTaken as exc:
        raise _name_taken(exc) from None
    await _changed(db, library)
    return Moved(person_id=person_id)


@router.delete("/faces/{face_id}", status_code=204, response_class=Response, dependencies=[On])
async def not_a_face(face_id: uuid.UUID, request: Request, lib: Lib, db: Db) -> Response:
    """Deletes its vector and its picture. It is not found again."""
    try:
        await service.forget(db, lib.library_id, face_id)
    except Missing:
        raise _missing() from None
    await db.commit()
    store = await get_store(request, db)
    if store is not None:
        cache = getattr(request.app.state, "ciphertext_cache", None)

        async def bucket():  # noqa: ANN202
            return store

        # What does not go now is deleted by ``ml-backfill``.
        await erase.loose_pictures(
            db,
            bucket,
            library_id=lib.library_id,
            seconds=PICTURE_SECONDS,
            evict=cache.evict if cache is not None else None,
        )
    return Response(status_code=204)


@router.api_route(
    "/faces/{face_id}/picture",
    methods=["GET", "HEAD"],
    response_class=Response,
    responses={200: {"description": "160 x 160", "content": {"image/webp": {}}}},
)
@reads_only
async def face_picture(
    face_id: uuid.UUID,
    request: Request,
    lib: Lib,
    db: Db,
    settings: AppSettings,
    v: Annotated[str | None, Query(max_length=128)] = None,
) -> Response:
    """The face and a little around it. Private, and checked again each time, like a thumbnail
    without its version."""
    if PEOPLE not in features.available(settings):
        raise _off()
    row = (
        await db.execute(
            select(StoredObject, Asset.mime, Asset.file_name)
            .join(Face, Face.crop_object_id == StoredObject.id)
            .join(Asset, Asset.id == Face.asset_id)
            .where(
                Face.id == face_id,
                Face.library_id == lib.library_id,
                Face.forgotten_at.is_(None),
                StoredObject.library_id == lib.library_id,
                StoredObject.role == FACE_PICTURE.role,
                Asset.trashed_at.is_(None),
                features.switched_on(PEOPLE, lib.library_id),
            )
        )
    ).one_or_none()
    if row is None:
        raise _missing()
    stored: StoredObject = row[0]
    target = Target(
        asset_id=face_id,
        library_id=lib.library_id,
        object_id=stored.id,
        key=stored.key,
        role=stored.role,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        key_version=stored.library_key_version,
        variant=FACE_PICTURE,
        mime=row.mime,
        file_name=row.file_name,
    )
    try:
        kek = await request.app.state.keyring.library_kek(
            SqlKeyRepository(db), target.library_id, target.key_version
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    await db.rollback()
    return await deliver(
        request,
        target,
        EncryptedStore(await require_store(request, db)),
        kek,
        requested_version=v,
        cache=getattr(request.app.state, "ciphertext_cache", None),
    )


@router.get("/assets/{asset_id}/faces", response_model=FacesInPhoto, dependencies=[On])
@reads_only
async def faces_in_photo(asset_id: uuid.UUID, lib: Lib, db: Db) -> FacesInPhoto:
    """Always empty for a photo somebody shared with the caller. A face of a hidden person is
    there, without the person."""
    rows = (
        await db.execute(
            select(Asset.trashed_at, Face.id, Face.box, Person.id, Person.name)
            .select_from(Asset)
            .outerjoin(
                Face,
                and_(
                    Face.asset_id == Asset.id,
                    Face.library_id == lib.library_id,
                    Face.forgotten_at.is_(None),
                ),
            )
            .outerjoin(Person, and_(Person.id == Face.person_id, Person.hidden.is_(False)))
            .where(
                Asset.id == asset_id,
                Asset.library_id == lib.library_id,
                Asset.purge_requested_at.is_(None),
            )
            # As one reads: from left to right.
            .order_by(Face.frame, Face.box[1], Face.id)
        )
    ).all()
    if not rows:
        if await access.readable_asset(db, lib.user_id, asset_id) is None:
            raise _missing()
        return FacesInPhoto(items=[])
    return FacesInPhoto(
        items=[
            FaceInPhoto(
                id=face_id,
                box=box,
                person=None if person_id is None else PersonRef(id=person_id, name=name),
            )
            for trashed, face_id, box, person_id, name in rows
            if trashed is None and face_id is not None
        ]
    )


async def _changed(db: AsyncSession, library_id: uuid.UUID) -> None:
    """Commits. What the user has said may help with the faces that have nobody."""
    await grouping.queue_grouping(db, library_id)
    await db.commit()
