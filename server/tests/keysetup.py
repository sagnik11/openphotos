"""A server whose first-run key setup is done, for tests of everything but the keys. The master key
is in the keyring *and* its id is in the database, as after the real setup: nothing is wrapped
with a key that the database does not name (``Keyring.hold_master``)."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from openphotos.crypto import MasterKey
from openphotos.ids import uuid7
from openphotos.keys.repo import S_INSTANCE_ID, S_MASTER_KEY_ID
from openphotos.keys.sql import SqlKeyRepository


@asynccontextmanager
async def keys_set_up(
    app: FastAPI, master: MasterKey | None = None, instance_id: uuid.UUID | None = None
) -> AsyncIterator[MasterKey]:
    master = master or MasterKey.generate()[0]
    instance_id = instance_id or uuid7()
    await forget_keys(app)
    async with app.state.sessionmaker() as db:
        repo = SqlKeyRepository(db)
        await repo.set_setting(S_INSTANCE_ID, str(instance_id))
        await repo.set_setting(S_MASTER_KEY_ID, master.key_id_hex)
        await db.commit()
    app.state.keyring.adopt(master, instance_id, confirmed=True)
    try:
        yield master
    finally:
        await forget_keys(app)  # other tests start on this database without a key


async def forget_keys(app: FastAPI) -> None:
    """What the database names, as before the setup. The keyring is left alone."""
    async with app.state.sessionmaker() as db:
        repo = SqlKeyRepository(db)
        await repo.delete_setting(S_INSTANCE_ID)
        await repo.delete_setting(S_MASTER_KEY_ID)
        await db.commit()
