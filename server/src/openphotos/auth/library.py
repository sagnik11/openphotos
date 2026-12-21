"""Each user's private library (09 Q19 default: one library per user), created by this server.

The auth service creates users but never libraries: once key setup is complete a new library
needs its library key in the same transaction (OP-019), and library keys are wrapped under the
master key, which only this server holds. So the library is created here, on the user's first
authenticated request that needs it (``GET /api/me`` and, later, every library-scoped route),
in one transaction with its key.

The guarantee "no library exists without a key once keys are set up" holds because:

- creation takes the key-lifecycle advisory lock (the one kit confirmation and rotation take),
  so it cannot interleave with the transaction that completes setup;
- under that lock, "set up" is read from the database (``crypto.kit_confirmed_at``), not from
  this process's in-memory key status, so a confirmation that has just committed is seen;
- if keys are set up but the master key is not usable here, or is not the current one (rotated
  by another process), creation fails (503) and nothing is written. Before setup the library is
  created without a key; kit confirmation creates keys for every library then.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Library
from openphotos.ids import uuid7
from openphotos.keys import lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import S_KIT_CONFIRMED_AT, S_MASTER_KEY_ID
from openphotos.keys.sql import SqlKeyRepository


async def library_of(db: AsyncSession, user_id: uuid.UUID) -> uuid.UUID | None:
    return await db.scalar(
        select(Library.id).where(Library.owner_id == user_id).order_by(Library.created_at).limit(1)
    )


async def ensure_library(
    db: AsyncSession, keyring: Keyring, *, user_id: uuid.UUID, display_name: str
) -> uuid.UUID:
    """The user's library id, creating the library (and its key, once keys are set up) first if
    the user has none. Commits when it creates; raises ``KeyLifecycleError`` (nothing written)
    when keys are set up but the master key cannot be used."""
    existing = await library_of(db, user_id)
    if existing is not None:
        return existing
    repo = SqlKeyRepository(db)
    await keyring.ensure_checked(repo)
    try:
        await repo.lock()
        existing = await library_of(db, user_id)  # a concurrent first request may have won
        if existing is not None:
            await db.commit()  # nothing written; ends the transaction and releases the lock
            return existing
        library = Library(id=uuid7(), owner_id=user_id, name=f"{display_name}'s library")
        db.add(library)
        await db.flush()
        keys_set_up = await repo.get_setting(S_KIT_CONFIRMED_AT) is not None
        if keys_set_up:
            # Raises unless the master key is loaded; the rollback below undoes the library row,
            # so no library without a key is ever committed.
            master, _ = keyring.require_master(allow_unconfirmed=True)
            # The key must be wrapped under the current master key. Another process may have
            # rotated it (or this one is between the rotation commit and adopting the new key);
            # a key wrapped under the old one would not be rewrapped and would be lost at cleanup.
            if await repo.get_setting(S_MASTER_KEY_ID) != master.key_id_hex:
                raise KeyLifecycleError(
                    "master_key_changed",
                    "The master key changed; restart the server.",
                    status=503,
                )
            await lifecycle.create_library_key(keyring, repo, library.id, actor_id=user_id)
        await repo.audit(
            "library.created", actor_id=user_id, target=library.id, with_key=keys_set_up
        )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return library.id
