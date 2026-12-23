"""The safety rules of a master-key rotation (design 5.4), for both key modes.

The order (steps 2 and 3 under one hold of the key lock):

1. the owner proves they hold the new kit (``openphotos.keys.lifecycle``);
2. every live key is wrapped under the new master key and **put in the bucket and read back**
   (``copy_keys``). The old copies and ``meta/instance.json`` stay;
3. one transaction adds the new wraps to the database, reseals the bucket credentials and names
   the new key. The old wraps stay;
4. the processes use the new key;
5. ``drop_old_keys`` deletes the old wraps, and the next publish the old copies.

Until step 5 the bucket opens with either kit. Step 5 cannot be undone, so it first checks
everything again (``check_droppable``).

**External key mode** (``OPENPHOTOS_MASTER_KEY``, for example a Cloudflare Worker secret).
OpenPhotos cannot write the secret, so the owner puts the new key next to the old one, as
``OPENPHOTOS_MASTER_KEY_NEXT``. A process uses the one of the two that the database names. After
step 3 the owner makes the new key ``OPENPHOTOS_MASTER_KEY``, removes the other variable and asks
for step 5, which is refused until every process was started that way. A running process never sees
a changed secret, so the worker reports the key ids it was started with (``report_process``).
"""

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from openphotos.crypto.errors import MasterKeyError
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import (
    ENV_KEY,
    ENV_KEY_NEXT,
    MasterKey,
    is_external,
    load_master_key,
    load_next_key,
)
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.publish import confirm_copies, is_kit_confirmed, publish_envelopes
from openphotos.keys.repo import (
    KEY_RETIRED,
    S_BUCKET_KEYS,
    S_MASTER_KEY_ID,
    S_PROCESS,
    S_ROTATION,
    KeyRepository,
    parse_time,
    utcnow,
)
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.keys")

#: Names of the processes (``Keyring(name=...)``).
API = "api"
WORKER = "worker"


# --- external keys: what a process was started with ----------------------------------------


@dataclass(frozen=True, slots=True)
class ProcessKeys:
    """The key ids of the variables a process was started with. Public ids, never keys."""

    name: str
    key_id: str | None  # OPENPHOTOS_MASTER_KEY; None: damaged
    next_key_id: str | None  # OPENPHOTOS_MASTER_KEY_NEXT; None: not set, or damaged
    next_problem: str | None = None  # why OPENPHOTOS_MASTER_KEY_NEXT cannot be read
    seen_at: datetime | None = None

    def has(self, key_id: str) -> bool:
        return key_id in (self.key_id, self.next_key_id)

    def only(self, key_id: str) -> bool:
        """Started with this key as the main one and no other."""
        return self.key_id == key_id and self.next_key_id is None and self.next_problem is None

    def to_json(self) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "next_key_id": self.next_key_id,
            "next_problem": self.next_problem,
        }


def external_keys(environ: Mapping[str, str], name: str = API) -> ProcessKeys:
    """What this process was started with."""
    try:
        key_id = load_master_key(environ).key_id_hex
    except MasterKeyError:
        key_id = None
    try:
        nxt = load_next_key(environ)
    except MasterKeyError as exc:
        return ProcessKeys(name, key_id, None, str(exc))
    return ProcessKeys(name, key_id, nxt.key_id_hex if nxt is not None else None)


def next_key_if(environ: Mapping[str, str], mkid: bytes) -> MasterKey | None:
    """The key in ``OPENPHOTOS_MASTER_KEY_NEXT``, if it is the one with this id."""
    try:
        nxt = load_next_key(environ)
    except MasterKeyError:
        return None
    return nxt if nxt is not None and nxt.key_id == mkid else None


async def report_process(repo: KeyRepository, environ: Mapping[str, str], name: str) -> None:
    """Note which keys this process was started with, for the owner's screen and for step 5.
    Writes (and commits) only when there is an external rotation to follow and something changed:
    a normal start writes nothing."""
    if not is_external(environ):
        return
    now = external_keys(environ, name)
    offered = now.next_key_id is not None or now.next_problem is not None
    settings = await repo.get_settings((S_PROCESS + name, S_ROTATION))
    old = settings.get(S_PROCESS + name)
    known = isinstance(old, dict) and {k: old.get(k) for k in now.to_json()} == now.to_json()
    if known or not (offered or settings.get(S_ROTATION) is not None):
        await repo.rollback()
        return
    await repo.set_setting(S_PROCESS + name, now.to_json() | {"seen_at": utcnow().isoformat()})
    await repo.commit()


async def reported_process(repo: KeyRepository, name: str) -> ProcessKeys | None:
    return process_from(name, await repo.get_setting(S_PROCESS + name))


def process_from(name: str, raw: Any) -> ProcessKeys | None:
    """``ProcessKeys`` from the setting ``report_process`` wrote."""
    if not isinstance(raw, dict):
        return None
    return ProcessKeys(
        name,
        raw.get("key_id"),
        raw.get("next_key_id"),
        raw.get("next_problem"),
        parse_time(raw.get("seen_at")),
    )


async def check_worker_has(repo: KeyRepository, key_id: str) -> None:
    """Before step 3 in external key mode: the worker can go on with the new key."""
    worker = await reported_process(repo, WORKER)
    if worker is None or not worker.has(key_id):
        raise KeyLifecycleError(
            "worker_key_old",
            f"The worker has not started with {ENV_KEY_NEXT} yet. It restarts by itself a few "
            f"minutes after the secret was added. Try again then; nothing was changed.",
        )


async def check_restarted(
    repo: KeyRepository, environ: Mapping[str, str], master: MasterKey
) -> None:
    """Before step 5 in external key mode: every process was started with the new key alone.
    Otherwise deleting the old wraps would leave nothing to go back to when the secret is wrong."""
    mine = external_keys(environ)
    if mine.key_id != master.key_id_hex:
        raise KeyLifecycleError(
            "main_key_old",
            f"{ENV_KEY} still holds another key ({mine.key_id or 'unreadable'}). Set it to the "
            f"new recovery kit (key id {master.key_id_hex}), then finish.",
        )
    if not mine.only(master.key_id_hex):
        raise KeyLifecycleError(
            "next_key_present",
            f"{ENV_KEY_NEXT} is still set. Delete it, so that the server is proven to run with "
            f"{ENV_KEY} alone, then finish.",
        )
    worker = await reported_process(repo, WORKER)
    if worker is None or not worker.only(master.key_id_hex):
        raise KeyLifecycleError(
            "worker_key_old",
            "The worker has not started with the new key alone yet. It restarts by itself a few "
            "minutes after the secrets changed. Try again then; nothing was deleted.",
        )


# --- the rules -----------------------------------------------------------------------------


async def require_bucket(repo: KeyRepository, store: ObjectStore | None) -> None:
    """Without a store, go on only if this instance never had a bucket."""
    if store is not None:
        return
    if await repo.get_setting(S_BUCKET_KEYS) is not None or await repo.sealed_credentials():
        raise KeyLifecycleError(
            "rotation_needs_bucket",
            "The bucket cannot be reached. A copy of every key must be there first, so nothing "
            "was changed. Try again when it answers.",
            status=503,
        )


async def copy_keys(
    repo: KeyRepository, store: ObjectStore, master: MasterKey, instance_id: uuid.UUID
) -> None:
    """Step 2: a confirmed copy of every live key under ``master``, whose rows the open
    transaction has just added. Changes nothing else in the bucket."""
    rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=master.key_id)
    rows += await repo.key_rows(KekKind.LIBRARY, master_key_id=master.key_id)
    (await confirm_copies(store, master, instance_id, rows)).require()


async def check_droppable(
    repo: KeyRepository, store: ObjectStore | None, master: MasterKey, instance_id: uuid.UUID
) -> None:
    """Right before keys are deleted for good, under the key lock: the current key is ``master``,
    the owner confirmed its kit, every live key is wrapped under it, and the bucket has a copy of
    each that opens with it (read back now, not remembered). Raises otherwise."""
    if await repo.get_setting(S_MASTER_KEY_ID) != master.key_id_hex:
        raise KeyLifecycleError(
            "master_key_changed", "The master key changed; nothing was deleted.", status=503
        )
    if not await is_kit_confirmed(repo, master.key_id_hex):
        raise KeyLifecycleError(
            "kit_not_confirmed",
            f"The recovery kit of the current key ({master.key_id_hex}) has not been confirmed. "
            f"Confirm it first; nothing was deleted.",
        )
    for kind in (KekKind.SYSTEM, KekKind.LIBRARY):
        rows = await repo.key_rows(kind)
        current = {
            (r.owner_id, r.version)
            for r in rows
            if r.master_key_id == master.key_id
            and (r.wrapped_key is not None or r.state == KEY_RETIRED)
        }
        for row in rows:
            if row.state != KEY_RETIRED and (row.owner_id, row.version) not in current:
                raise KeyLifecycleError(
                    "key_not_rewrapped",
                    f"A {kind.name.lower()} key (version {row.version}) is stored only under an "
                    f"older master key. Nothing was deleted.",
                    status=503,
                )
    await require_bucket(repo, store)
    if store is not None:
        (await publish_envelopes(master, instance_id, repo, store)).require()


async def drop_old_keys(
    repo: KeyRepository,
    store: ObjectStore | None,
    master: MasterKey,
    instance_id: uuid.UUID,
    *,
    actor_id: uuid.UUID | None = None,
) -> None:
    """Step 5. Commits. Repeating it after a crash does no harm: the old wraps go in one
    transaction with the end of the rotation, and any publish after that (this one, or the
    worker's every 15 minutes) deletes the old copies from the bucket."""
    await repo.lock()
    rotation = await repo.get_setting(S_ROTATION)
    if not isinstance(rotation, dict) or rotation.get("state") != "committed":
        await repo.rollback()
        return  # another process was faster
    await check_droppable(repo, store, master, instance_id)
    deleted = await repo.delete_key_rows_except(master.key_id)
    await repo.delete_setting(S_ROTATION)
    await repo.delete_setting(S_PROCESS + WORKER)
    await repo.audit(
        "keys.rotation.finished",
        actor_id=actor_id,
        master_key_id=master.key_id_hex,
        previous_master_key_id=rotation.get("prev_mkid"),
        old_rows_deleted=deleted,
    )
    await repo.notify_changed("rotation_finished")
    await repo.commit()
    if store is not None:
        await publish_envelopes(master, instance_id, repo, store)
        await repo.commit()
