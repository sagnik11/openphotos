"""Bring a database that was restored outside OpenPhotos back to the current master key.

A database host can restore its own older copy of the database (PlanetScale does). If the master
key was rotated since, that copy names the old key and holds the keys wrapped under it, while the
server has only the new key: ``master_key_mismatch``. Nothing is lost, because the bucket has a
copy of every key under the new one. ``repair_keys`` puts those back into the database.

It is offered, never started by itself, and refuses unless the bucket's own marker names the key
this server has. The bucket credentials in that database are sealed under the old key too, so the
owner enters them again.
"""

import logging
import uuid

from openphotos.backups.restores import note_outside_restore
from openphotos.backups.service import BackupError, reconcile_rows
from openphotos.crypto.master import MasterKey
from openphotos.keys import envelopes
from openphotos.keys.repo import S_INSTANCE_ID, S_MASTER_KEY_ID, KeyRepository
from openphotos.storage.connection import Credentials
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.saved import seal_credentials

log = logging.getLogger("openphotos.keys")


async def repair_keys(
    repo: KeyRepository,
    store: ObjectStore,
    master: MasterKey,
    *,
    actor_id: uuid.UUID | None,
    credentials: tuple[uuid.UUID, Credentials] | None = None,
) -> None:
    """Replace the database's keys with the bucket's copies under ``master``, in one transaction.
    Every copy is opened first; if one that the database needs is missing or does not open, nothing
    changes. Writes nothing to the bucket. ``credentials``: the ``storage_config`` row and what the
    owner entered for it. Commits."""
    marker = await envelopes.read_marker(store)
    await repo.lock()
    try:
        instance = await repo.get_setting(S_INSTANCE_ID)
        if marker is None:
            raise BackupError(
                "bucket_marker_missing",
                f"{envelopes.META_KEY} is not in the bucket. Is this the right bucket?",
            )
        if str(marker.instance_id) != instance:
            raise BackupError(
                "bucket_instance_mismatch",
                "This bucket belongs to another OpenPhotos server. Nothing was changed.",
            )
        if marker.master_key_id != master.key_id_hex:
            raise BackupError(
                "master_key_mismatch",
                f"The bucket uses key {marker.master_key_id}, and this server has key "
                f"{master.key_id_hex}. Give the server the recovery kit of the bucket's key. "
                f"Nothing was changed.",
            )
        previous = await repo.get_setting(S_MASTER_KEY_ID)
        await note_outside_restore(repo)
        await reconcile_rows(repo, master, marker.instance_id, store)
        if credentials is not None:
            row_id, entered = credentials
            sealed = seal_credentials(
                master, entered, row_id=row_id, instance_id=marker.instance_id
            )
            await repo.set_sealed_credentials(row_id, sealed)
        await repo.audit(
            "keys.repaired",
            actor_id=actor_id,
            previous_master_key_id=previous,
            master_key_id=master.key_id_hex,
        )
        await repo.notify_changed("repaired")
        await repo.commit()
    except BaseException:
        await repo.rollback()
        raise
    log.warning(
        "the keys in the database were replaced with the bucket's copies",
        extra={"previous_master_key_id": previous, "master_key_id": master.key_id_hex},
    )
