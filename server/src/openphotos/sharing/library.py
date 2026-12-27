"""The shared library: when the members of a server see each other's photos.

Off unless the owner switches it on (``S_SHARED`` in ``settings``). Then a person sees the photos of
another one if both have access to the whole library:

* owners and admins always have it, whatever their column says, also when promoted later;
* a member has it when ``users.library_access`` is ``all``: they came with an invite to the server,
  or the owner gave it to them. ``albums`` is somebody who was invited by sharing an album. They see
  the albums shared with them and nothing else, and nobody sees what they upload except through an
  album.

What others never see: what is in the trash or marked for purge, and what this server failed to
process. Nobody ever changes a photo of somebody else: whatever writes compares the library.

``shared_libraries`` is the rule and the only place that has it. It is SQL on the settings and the
accounts themselves, so every statement decides anew: a switch or an access that was taken away
counts from the next statement on. ``in_shared_library`` is what every reader builds on:
``media.access`` (bytes), ``library.filters`` (rows, counts, facets, search) and
``sharing.location`` (places, files).

``others_of`` reads the same libraries as ids. A listing is planned with them
(``Filter.libraries``), because a list of ids can use an index and a subquery cannot be estimated.
They never widen anything: the condition above is always there too.

Albums are apart from all this (``sharing.access``). Where somebody sees a photo both ways, they get
the more generous of the two.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from openphotos.db.models import Asset, Library, Setting, User

#: The owner's two switches: ``true``, or off. The triggers of migration 0034 know these names.
S_SHARED = "library.shared"
S_LOCATIONS = "library.shared_locations"

ALL = "all"
ALBUMS = "albums"
ALWAYS_ALL = ("owner", "admin")


def notice_setting(user_id: uuid.UUID) -> str:
    """When this person was last told what others see of theirs."""
    return f"library.notice.{user_id}"


def is_on(key: str) -> ColumnElement[bool]:
    said = aliased(Setting)
    return (
        select(said.key)
        .where(said.key == key, said.value == literal_column("'true'::jsonb"))
        .correlate(None)
        .exists()
    )


def has_whole_library(user: Any = User) -> ColumnElement[bool]:
    """This account sees the shared library and is seen in it."""
    return or_(user.role.in_(ALWAYS_ALL), user.library_access == ALL)


def shared_libraries(
    *,
    viewer: uuid.UUID | InstrumentedAttribute[uuid.UUID] | None = None,
    viewer_library: uuid.UUID | None = None,
) -> Select[uuid.UUID]:
    """Ids of the other libraries whose photos this person sees, given as a user or by their
    library. Empty while the switch is off, and for somebody who has only albums."""
    if (viewer is None) == (viewer_library is None):
        raise ValueError("give the viewer or their library")
    mine, me = aliased(Library), aliased(User)
    theirs, them = aliased(Library), aliased(User)
    who = me.id == viewer if viewer is not None else mine.id == viewer_library
    query = (
        select(theirs.id)
        .select_from(theirs)
        .join(them, them.id == theirs.owner_id)
        .join(me, me.id != them.id)
        .join(mine, mine.owner_id == me.id)
        .where(who, has_whole_library(me), has_whole_library(them), is_on(S_SHARED))
    )
    # Never against an enclosing query, except for the user of a statement that reads who asks.
    if isinstance(viewer, InstrumentedAttribute):
        return query.correlate(viewer.class_)
    return query.correlate(None)


def in_shared_library(
    *, viewer: uuid.UUID | None = None, viewer_library: uuid.UUID | None = None
) -> ColumnElement[bool]:
    """Condition on ``assets``: somebody else's photo, which this person sees in the shared
    library."""
    return and_(
        Asset.library_id.in_(shared_libraries(viewer=viewer, viewer_library=viewer_library)),
        Asset.trashed_at.is_(None),
        Asset.purge_requested_at.is_(None),
        Asset.preview_status.is_distinct_from("failed"),
    )


def located_in_shared_library(viewer_library: uuid.UUID) -> ColumnElement[bool]:
    """The same, and the owner of the server chose to show where these photos were taken."""
    return and_(in_shared_library(viewer_library=viewer_library), is_on(S_LOCATIONS))


def to_be_cleaned(library_id: uuid.UUID) -> ColumnElement[bool]:
    """Condition on ``assets`` of this library: others may download it, but not as it is, because
    they get no locations, or because its owner set or removed this one."""
    lib, owner = aliased(Library), aliased(User)
    shared = (
        select(lib.id)
        .join(owner, owner.id == lib.owner_id)
        .where(lib.id == library_id, has_whole_library(owner), is_on(S_SHARED))
        .correlate(None)
        .exists()
    )
    return and_(shared, or_(~is_on(S_LOCATIONS), Asset.gps_source == "user"))


def others_of(viewer: InstrumentedAttribute[uuid.UUID]) -> ColumnElement[Any]:
    """``shared_libraries`` as an array, for a statement that reads who asks."""
    ids = shared_libraries(viewer=viewer).scalar_subquery()
    return func.array(ids, type_=ARRAY(UUID(as_uuid=True)))


async def read_others(db: AsyncSession, user_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
    return tuple(sorted(set(await db.scalars(shared_libraries(viewer=user_id)))))


# --- The switches -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Switches:
    on: bool
    locations: bool
    on_since: datetime | None
    locations_since: datetime | None


async def switches(db: AsyncSession) -> Switches:
    rows = await db.execute(
        select(Setting.key, Setting.value, Setting.updated_at).where(
            Setting.key.in_([S_SHARED, S_LOCATIONS])
        )
    )
    since = {key: at for key, value, at in rows.tuples() if value is True}
    return Switches(
        on=S_SHARED in since,
        locations=S_LOCATIONS in since,
        on_since=since.get(S_SHARED),
        locations_since=since.get(S_LOCATIONS),
    )
