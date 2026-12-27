"""The shared library: the owner's switches, who belongs to it, and what a member is told
(``openphotos.sharing.library`` has the rule).

* ``GET /api/shared-library``: whether the caller is in one, with locations or not, and whether
  they still have to be told. For somebody who has only albums the answer is the one of a server
  without a shared library: they must not learn that there is one.
* ``POST /api/shared-library/notice``: they have read it.
* ``GET`` and ``PUT /api/admin/shared-library``: the owner's switches, and what each member has. The
  ``PUT`` can set some people's access in the same transaction, so that switching on never shows
  anybody more than the owner said. Nobody is widened without being named.
* ``PUT /api/admin/users/{id}/library-access``: one person, later on.

Only the owner may change any of it; an admin may not. All of it is audited and counts from the
next request on.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel, Role
from openphotos.auth.audit import audit
from openphotos.auth.deps import Db, Owner, reads_only
from openphotos.db.models import Library, Setting, User
from openphotos.keys.sql import SqlKeyRepository
from openphotos.sharing.cleaning import enqueue_check
from openphotos.sharing.library import (
    ALL,
    ALWAYS_ALL,
    S_LOCATIONS,
    S_SHARED,
    has_whole_library,
    notice_setting,
    switches,
)

router = APIRouter(
    tags=["shared library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

Access = Literal["all", "albums"]


class SharedLibraryOut(ApiModel):
    on: bool  # the caller sees the photos of the others, and they see the caller's
    locations: bool
    notice: bool  # not told yet


class NoticeOut(ApiModel):
    notice: bool


class MemberOut(ApiModel):
    id: uuid.UUID
    name: str
    email: str
    role: Role
    access: Access  # what counts: always ``all`` for the owner and admins
    fixed: bool  # their role decides: it cannot be changed
    disabled: bool


class SharedLibraryAdminOut(ApiModel):
    on: bool
    locations: bool
    members: list[MemberOut]


class AccessChange(RequestModel):
    user_id: uuid.UUID
    access: Access


class SharedLibraryChange(RequestModel):
    on: bool | None = None
    locations: bool | None = None
    # People to change along with it. Whoever is not named keeps what they have.
    access: Annotated[list[AccessChange], Field(max_length=1000)] = []


class AccessBody(RequestModel):
    access: Access


async def _is_member(db: AsyncSession, user_id: uuid.UUID) -> bool:
    return bool(await db.scalar(select(has_whole_library()).where(User.id == user_id)))


@router.get("/shared-library", response_model=SharedLibraryOut)
@reads_only
async def get_shared_library(lib: Lib, db: Db) -> SharedLibraryOut:
    now = await switches(db)
    if not now.on or not await _is_member(db, lib.user_id):
        return SharedLibraryOut(on=False, locations=False, notice=False)
    told = await db.scalar(
        select(Setting.updated_at).where(Setting.key == notice_setting(lib.user_id))
    )
    since = [at for at in (now.on_since, now.locations_since) if at is not None]
    return SharedLibraryOut(
        on=True, locations=now.locations, notice=told is None or any(at > told for at in since)
    )


@router.post("/shared-library/notice", response_model=NoticeOut)
async def answer_notice(lib: Lib, db: Db) -> NoticeOut:
    await SqlKeyRepository(db).set_setting(notice_setting(lib.user_id), True, actor_id=lib.user_id)
    await db.commit()
    return NoticeOut(notice=False)


async def _describe(db: AsyncSession) -> SharedLibraryAdminOut:
    now = await switches(db)
    users = await db.scalars(select(User).order_by(User.created_at, User.id))
    return SharedLibraryAdminOut(
        on=now.on,
        locations=now.on and now.locations,
        members=[
            MemberOut(
                id=u.id,
                name=u.display_name,
                email=u.email,
                role=u.role,  # type: ignore[arg-type]
                access=ALL if u.role in ALWAYS_ALL else u.library_access,  # type: ignore[arg-type]
                fixed=u.role in ALWAYS_ALL,
                disabled=u.banned,
            )
            for u in users
        ],
    )


async def _set_access(
    db: AsyncSession, actor_id: uuid.UUID, wanted: dict[uuid.UUID, Access]
) -> None:
    users = await db.scalars(
        select(User).where(User.id.in_(list(wanted))).order_by(User.id).with_for_update()
    )
    found = {user.id: user for user in users}
    if len(found) != len(wanted):
        raise api_error(404, "not_found", "That person has no account here.")
    for user_id, access in wanted.items():
        user = found[user_id]
        if user.role in ALWAYS_ALL:
            raise api_error(
                409, "access_fixed", "The owner and admins always see everyone's photos."
            )
        if user.library_access == access:
            continue
        user.library_access = access
        if access == ALL:
            # They have not been told, whatever they were told before.
            await db.execute(delete(Setting).where(Setting.key == notice_setting(user_id)))
        audit(
            db,
            "user.library_access",
            actor_id=actor_id,
            target=str(user_id),
            access=access,
        )
    await db.flush()


async def _check_files(db: AsyncSession) -> None:
    """Files that must lose their location for the others are looked at now, not on the first
    download. The hourly job finds what comes later."""
    libraries = await db.scalars(
        select(Library.id).join(User, User.id == Library.owner_id).where(has_whole_library())
    )
    for library_id in list(libraries):
        await enqueue_check(db, library_id)


@router.get("/admin/shared-library", response_model=SharedLibraryAdminOut)
@reads_only
async def get_admin_shared_library(owner: Owner, db: Db) -> SharedLibraryAdminOut:
    return await _describe(db)


@router.put("/admin/shared-library", response_model=SharedLibraryAdminOut)
async def put_admin_shared_library(
    body: SharedLibraryChange, owner: Owner, db: Db
) -> SharedLibraryAdminOut:
    me = owner.user.id
    now = await switches(db)
    on = now.on if body.on is None else body.on
    # Locations belong to it: off with it, so that switching it on again asks again.
    locations = on and (now.locations if body.locations is None else body.locations)
    await _set_access(db, me, {one.user_id: one.access for one in body.access})
    repo = SqlKeyRepository(db)
    if on != now.on:
        await repo.set_setting(S_SHARED, on, actor_id=me)
        audit(db, "library.shared", actor_id=me, on=on)
    if locations != now.locations:
        await repo.set_setting(S_LOCATIONS, locations, actor_id=me)
        audit(db, "library.shared_locations", actor_id=me, on=locations)
    await db.flush()
    if (on, locations) != (now.on, now.locations):
        # The person who switched it knows.
        await repo.set_setting(notice_setting(me), True, actor_id=me)
    if on:
        await _check_files(db)
    await db.commit()
    return await _describe(db)


@router.put("/admin/users/{user_id}/library-access", response_model=SharedLibraryAdminOut)
async def put_library_access(
    user_id: uuid.UUID, body: AccessBody, owner: Owner, db: Db
) -> SharedLibraryAdminOut:
    await _set_access(db, owner.user.id, {user_id: body.access})
    if (await switches(db)).on:
        await _check_files(db)
    await db.commit()
    return await _describe(db)
