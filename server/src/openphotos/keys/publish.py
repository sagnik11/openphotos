"""Publishing the wrapped keys to the bucket (design 2.2 and rotation step 4)."""

import logging
import uuid

from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.keys import envelopes as env
from openphotos.keys.repo import KEY_RETIRED, S_CREATED_AT, KeyRepository
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.keys")


async def publish_envelopes(
    master: MasterKey, instance_id: uuid.UUID, repo: KeyRepository, store: ObjectStore
) -> int:
    """Make the bucket match the database for the current master key.

    Writes ``meta/instance.json`` and one envelope per non-retired key row of the current MKID,
    then deletes envelopes made under any other MKID and those of retired versions. Idempotent.
    Returns the number of envelopes written.
    """
    mkid = master.key_id
    created_at = await repo.get_setting(S_CREATED_AT)
    await env.write_marker(
        store,
        env.InstanceMarker(
            instance_id, master.key_id_hex, created_at if isinstance(created_at, str) else None
        ),
    )
    rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=mkid)
    rows += await repo.key_rows(KekKind.LIBRARY, master_key_id=mkid)
    wanted: set[str] = set()
    written = 0
    for row in rows:
        if row.state == KEY_RETIRED or row.wrapped_key is None:
            continue
        owner = row.owner(instance_id)
        envelope = env.Envelope(
            row.kind, instance_id, owner, row.version, master.key_id_hex, row.wrapped_key
        )
        wanted.add(envelope.key)
        if await env.put_envelope(store, envelope):
            written += 1
    stale = [key for key in await env.envelope_keys(store) if key not in wanted]
    # Only delete names this code writes; anything else under keys/ is left for the operator.
    stale = [key for key in stale if env.envelope_mkid(key) is not None]
    if stale:
        await store.delete(stale)
        log.info("deleted stale key envelopes", extra={"count": len(stale)})
    return written
