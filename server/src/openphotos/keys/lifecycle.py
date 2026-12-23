"""Key lifecycle operations: first-run setup, kit confirmation, library keys and rotation.

Design sections 5.1 (first run), 5.2 (kit and its confirmation), 5.4 (master-key rotation) and
5.6 (library-key rotation). Every operation:

* takes the key lock (``KeyRepository.lock``) so two processes cannot interleave;
* commits exactly once, or rolls back;
* writes an audit row with the actor and the MKID or key version, never key material;
* returns a kit string only from ``setup_keys`` and ``prepare_master_rotation``, the two places
  the design allows. There is no way to read a kit back later: an owner who lost it rotates.
"""

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from openphotos.backups.health import BACKUP_SETTINGS, BackupHealth, health_from
from openphotos.crypto.errors import AuthError, FormatError, MasterKeyError
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek, wrap_kek
from openphotos.crypto.master import (
    ENV_KEY,
    ENV_KEY_NEXT,
    KeySource,
    MasterKey,
    is_external,
    key_source,
    kit_decode,
    kit_encode,
    load_master_key,
    load_next_key,
)
from openphotos.crypto.sealed import open_secret, seal_secret, storage_credentials_name
from openphotos.ids import uuid7
from openphotos.keys import keyfile
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import READY, Keyring, finish_rotation
from openphotos.keys.kit import Challenge, Purpose, check_answers
from openphotos.keys.publish import (
    CONFIRMED_KIT,
    BucketKeys,
    PublishReport,
    bucket_keys,
    copy_unknown,
    failure_code,
    is_kit_confirmed,
    kit_confirmed,
    publish_envelopes,
    record_failure,
)
from openphotos.keys.repo import (
    KEY_ACTIVE,
    KEY_RETIRED,
    KEY_RETIRING,
    S_BUCKET_KEYS,
    S_CREATED_AT,
    S_DISK_ENCRYPTION_ACK,
    S_INSTANCE_ID,
    S_KIT_CHALLENGE,
    S_KIT_CONFIRMED_AT,
    S_KIT_CONFIRMED_KEY,
    S_KIT_REMINDED_AT,
    S_MASTER_KEY_ID,
    S_PROCESS,
    S_ROTATION,
    KeyRepository,
    KeyRow,
    parse_time,
    utcnow,
)
from openphotos.keys.rotation import (
    WORKER,
    ProcessKeys,
    check_restarted,
    check_worker_has,
    copy_keys,
    drop_old_keys,
    external_keys,
    process_from,
    require_bucket,
)
from openphotos.storage.errors import StorageError
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.keys")

#: The worker confirms the bucket copies of the keys this often (``openphotos.jobs.keys``). The
#: key status says so when no check has finished for much longer.
KEY_COPIES_EVERY = timedelta(minutes=15)
KEY_COPIES_OVERDUE = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class KitIssued:
    """A new recovery kit, returned exactly once. ``repr`` never shows the kit.

    In external key mode setup registers a key OpenPhotos did not make: ``shown_kit`` and
    ``key_file`` are ``None`` (the owner already holds the kit from ``openphotos keys init``) and
    ``external`` is true. The challenge is the same: two groups of that kit.
    """

    shown_kit: str | None
    master_key_id: str
    instance_id: uuid.UUID
    key_file: Path | None
    challenge: Challenge
    external: bool = False

    @property
    def kit(self) -> str:
        """The kit OpenPhotos just made. Raises ``ValueError`` for an external key, which has no
        kit to show; use ``shown_kit`` where both cases are possible."""
        if self.shown_kit is None:
            raise ValueError("the master key is external: OpenPhotos has no kit to show")
        return self.shown_kit

    def __repr__(self) -> str:
        return f"KitIssued(id={self.master_key_id}, instance={self.instance_id})"

    __str__ = __repr__


async def _guard(repo: KeyRepository) -> None:
    await repo.lock()


async def _rollback(repo: KeyRepository) -> None:
    try:
        await repo.rollback()
    except Exception:  # the original error matters more
        log.debug("rollback failed", exc_info=True)


def _iso(value: datetime) -> str:
    return value.isoformat()


# --- first run (5.1) ----------------------------------------------------------------------


async def setup_keys(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> KitIssued:
    """Generate the master key, write the key file, create the instance and the system key.

    Only for a database with no instance. The key file is created with ``O_EXCL`` (never
    overwritten). The kit is returned here and nowhere else; the instance stays in setup
    (``kit_unconfirmed``) until ``confirm_kit`` succeeds.

    External key mode (``OPENPHOTOS_MASTER_KEY``): nothing is generated or written. The
    configured key (checked by its checksum) becomes the instance's master key, and the
    returned ``KitIssued`` has no kit: the owner confirms two groups of the kit they saved.
    """
    external = is_external(keyring.environ)
    if external:
        path = None
        try:
            configured: MasterKey | None = load_master_key(keyring.environ)
        except MasterKeyError as exc:
            raise KeyLifecycleError(exc.code, str(exc), status=503) from None
    else:
        path = keyfile.require_key_file(keyring.environ)
        configured = None
    await _guard(repo)
    committing = False
    created = False
    try:
        if (
            await repo.get_setting(S_INSTANCE_ID) is not None
            or await repo.get_setting(S_MASTER_KEY_ID) is not None
        ):
            raise KeyLifecycleError(
                "keys_already_set_up",
                "This instance already has a master key. Key setup runs only once; to replace "
                "the key, rotate it.",
            )
        instance_id = uuid7()
        kit: str | None
        if configured is not None:
            master, kit = configured, None
        elif path is not None:
            master, kit = MasterKey.generate()
            keyfile.write_kit_file(
                path, kit, instance_id=str(instance_id), master_key_id=master.key_id_hex
            )
            created = True
        else:  # pragma: no cover - external mode always loads a key or raises above
            raise AssertionError("no key to set up")
        now = utcnow()
        await repo.set_setting(S_INSTANCE_ID, str(instance_id), actor_id=actor_id)
        await repo.set_setting(S_MASTER_KEY_ID, master.key_id_hex, actor_id=actor_id)
        await repo.set_setting(S_CREATED_AT, _iso(now), actor_id=actor_id)
        system_key = Kek.generate(KekKind.SYSTEM, instance_id, 1)
        await repo.insert_key_row(
            KeyRow(
                KekKind.SYSTEM,
                None,
                1,
                master.key_id,
                wrap_kek(master, system_key, instance_id=instance_id),
                KEY_ACTIVE,
                now,
            )
        )
        challenge = Challenge.new("setup", master.key_id_hex)
        await repo.set_setting(S_KIT_CHALLENGE, challenge.to_json(), actor_id=actor_id)
        await repo.audit(
            "keys.setup",
            actor_id=actor_id,
            target=str(instance_id),
            master_key_id=master.key_id_hex,
            system_key_version=1,
        )
        await repo.notify_changed("setup")
        committing = True
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        if created and path is not None and not committing:
            # Created by this call a moment ago; nothing was ever encrypted under it.
            keyfile.remove_key_file(path)
        elif created:
            log.error(
                "key setup failed while committing; the key file at %s was kept. If the "
                "instance reports master_key_unregistered, remove it and run setup again.",
                path,
            )
        raise
    keyring.adopt(master, instance_id, confirmed=False)
    keyring.remember(system_key)
    log.info(
        "key setup done; waiting for kit confirmation",
        extra={
            "master_key_id": master.key_id_hex,
            "instance_id": str(instance_id),
            "external_key": external,
        },
    )
    return KitIssued(kit, master.key_id_hex, instance_id, path, challenge, external)


# --- kit confirmation (5.2) ---------------------------------------------------------------


def _purpose_for(keyring: Keyring) -> Purpose:
    return "reminder" if keyring.status.code == READY else "setup"


async def current_challenge(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> Challenge:
    """The pending challenge, or a new one (setup while unconfirmed, otherwise a reminder)."""
    master, _ = keyring.require_master(allow_unconfirmed=True)
    await _guard(repo)
    try:
        challenge = Challenge.from_json(await repo.get_setting(S_KIT_CHALLENGE))
        if challenge is not None:
            await repo.rollback()
            return challenge
        challenge = Challenge.new(_purpose_for(keyring), master.key_id_hex)
        await repo.set_setting(S_KIT_CHALLENGE, challenge.to_json(), actor_id=actor_id)
        await repo.commit()
        return challenge
    except BaseException:
        await _rollback(repo)
        raise


def _configured_kit(keyring: Keyring, expected_mkid: str) -> str:
    """The kit text of the key the process runs with, read back from the file (or variable)."""
    environ = keyring.environ
    path = keyfile.configured_key_file(environ)
    if path is not None:
        kit = keyfile.read_kit_text(path)
    else:
        using_next = external_keys(environ).next_key_id == expected_mkid
        kit = _external_kit(environ, ENV_KEY_NEXT if using_next else ENV_KEY)
    try:
        mkid = MasterKey.from_kit(kit).key_id_hex
    except FormatError:
        raise KeyLifecycleError("master_key_damaged", "The configured key is damaged.") from None
    if mkid != expected_mkid:
        raise KeyLifecycleError(
            "master_key_changed", "The configured key changed; restart the server.", status=503
        )
    return kit


def _external_kit(environ: Mapping[str, str], variable: str) -> str:
    lines = [line.strip() for line in environ.get(variable, "").splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if len(lines) != 1:
        raise KeyLifecycleError("master_key_damaged", "The configured key is damaged.")
    return lines[0]


async def _record_failure(repo: KeyRepository, challenge: Challenge, actor_id: uuid.UUID | None):
    nxt = challenge.failed()
    await repo.set_setting(S_KIT_CHALLENGE, nxt.to_json(), actor_id=actor_id)
    await repo.audit(
        "keys.kit.confirm_failed",
        actor_id=actor_id,
        purpose=challenge.purpose,
        master_key_id=challenge.master_key_id,
        new_groups=nxt.groups != challenge.groups,
    )
    await repo.commit()
    return KeyLifecycleError(
        "kit_mismatch",
        "Those groups do not match the recovery kit. Check the kit and type the requested "
        "groups again." + (" New groups were chosen." if nxt.groups != challenge.groups else ""),
        status=400,
    )


async def confirm_kit(
    keyring: Keyring,
    repo: KeyRepository,
    answers: list[str],
    *,
    actor_id: uuid.UUID | None,
    store: ObjectStore | None = None,
) -> Challenge:
    """Check the typed groups against the current kit (setup or 6-monthly reminder).

    The first successful confirmation completes setup: library keys are created for every
    library that has none, and the keys are published to the bucket when one is available.
    Returns the challenge that was answered.
    """
    master, instance_id = keyring.require_master(allow_unconfirmed=True)
    first = keyring.status.code != READY
    await _guard(repo)
    try:
        challenge = Challenge.from_json(await repo.get_setting(S_KIT_CHALLENGE))
        if challenge is None or challenge.purpose == "rotation":
            raise KeyLifecycleError(
                "no_kit_challenge", "There is no kit check in progress; request one first."
            )
        if challenge.master_key_id != master.key_id_hex:
            raise KeyLifecycleError("no_kit_challenge", "The kit check is for another key.")
        kit = _configured_kit(keyring, master.key_id_hex)
        if not check_answers(kit, challenge.groups, answers):
            raise await _record_failure(repo, challenge, actor_id)
        now = utcnow()
        if await repo.get_setting(S_KIT_CONFIRMED_AT) is None:
            await repo.set_setting(S_KIT_CONFIRMED_AT, _iso(now), actor_id=actor_id)
        await repo.set_setting(S_KIT_CONFIRMED_KEY, master.key_id_hex, actor_id=actor_id)
        await repo.set_setting(S_KIT_REMINDED_AT, _iso(now), actor_id=actor_id)
        await repo.delete_setting(S_KIT_CHALLENGE)
        created = 0
        if first:
            created = await ensure_library_keys(keyring, repo)
        await repo.audit(
            "keys.kit.confirmed",
            actor_id=actor_id,
            purpose=challenge.purpose,
            master_key_id=master.key_id_hex,
            library_keys_created=created,
        )
        if first:
            await repo.notify_changed("kit_confirmed")  # setup is complete: status ``ready``
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    keyring.mark_confirmed()
    if store is not None:
        await try_publish(keyring, repo, store, master=master, instance_id=instance_id)
    return challenge


async def try_publish(
    keyring: Keyring,
    repo: KeyRepository,
    store: ObjectStore,
    *,
    master: MasterKey | None = None,
    instance_id: uuid.UUID | None = None,
) -> bool:
    """``publish_keys``, for callers whose own work is done: a failure is logged and shown in the
    key status, not raised. The worker tries again, and no upload is accepted before it worked."""
    try:
        report = await publish_keys(keyring, repo, store, master=master, instance_id=instance_id)
        return not report.problems
    except (StorageError, KeyLifecycleError):
        log.warning("could not publish key envelopes to the bucket", exc_info=True)
        return False


async def publish_keys(
    keyring: Keyring,
    repo: KeyRepository,
    store: ObjectStore,
    *,
    master: MasterKey | None = None,
    instance_id: uuid.UUID | None = None,
) -> PublishReport:
    """Make sure the bucket holds a readable copy of every key (``openphotos.keys.publish``).
    Commits. A failure is recorded for the key status, then raised."""
    if master is None or instance_id is None:
        master, instance_id = keyring.require_master(allow_unconfirmed=True)
    try:
        report = await publish_envelopes(master, instance_id, repo, store)
        rotation = await repo.get_setting(S_ROTATION)
        await repo.commit()
        committed = isinstance(rotation, dict) and rotation.get("state") == "committed"
        if committed and not report.problems and not is_external(keyring.environ):
            await finish_rotation(master, instance_id, repo, store)
        return report
    except (StorageError, KeyLifecycleError) as exc:
        await _rollback(repo)
        try:
            await record_failure(repo, failure_code(exc))
            await repo.commit()
        except Exception:  # the original error matters more
            await _rollback(repo)
            log.debug("could not record the failed key check", exc_info=True)
        raise


# --- library keys -------------------------------------------------------------------------


async def create_library_key(
    keyring: Keyring, repo: KeyRepository, library_id: uuid.UUID, *, actor_id: uuid.UUID | None
) -> Kek | None:
    """Create the first library key for ``library_id`` in the caller's transaction.

    Does nothing (returns ``None``) if the library already has a key. Does not commit: call it
    from the transaction that creates the library, so both commit together. Takes the key lock.
    """
    master, instance_id = await keyring.hold_master(repo, allow_unconfirmed=True)
    version = await repo.library_key_version(library_id)
    if version is None:
        raise KeyLifecycleError(
            "library_not_found", f"Library {library_id} does not exist.", status=404
        )
    if await repo.key_rows(KekKind.LIBRARY, owner_id=library_id):
        return None
    kek = Kek.generate(KekKind.LIBRARY, library_id, version)
    await repo.insert_key_row(
        KeyRow(
            KekKind.LIBRARY,
            library_id,
            version,
            master.key_id,
            wrap_kek(master, kek, instance_id=instance_id),
            KEY_ACTIVE,
            utcnow(),
        )
    )
    await repo.audit(
        "keys.library.created",
        actor_id=actor_id,
        target=library_id,
        version=version,
        master_key_id=master.key_id_hex,
    )
    keyring.remember(kek)
    return kek


async def ensure_library_keys(keyring: Keyring, repo: KeyRepository) -> int:
    """Create a key for every library without one (the owner's library exists before the kit
    is confirmed). In the caller's transaction."""
    created = 0
    for library_id in await repo.library_ids():
        if await create_library_key(keyring, repo, library_id, actor_id=None) is not None:
            created += 1
    return created


async def on_library_created(
    keyring: Keyring, repo: KeyRepository, library_id: uuid.UUID, *, actor_id: uuid.UUID | None
) -> None:
    """Hook for the account flows that create a library (setup, invite accept).

    Once setup is complete the library gets its key in the same transaction. Before that,
    nothing happens here: kit confirmation creates keys for every library (design 5.1 step 3:
    no library key exists until the kit is confirmed).
    """
    if keyring.status.code == READY:
        await create_library_key(keyring, repo, library_id, actor_id=actor_id)


async def rotate_library_key(
    keyring: Keyring,
    repo: KeyRepository,
    library_id: uuid.UUID,
    *,
    actor_id: uuid.UUID | None,
    store: ObjectStore | None = None,
) -> int:
    """Design 5.6 step 1: create LK v+1 as active and mark v retiring. Returns v+1.

    From the commit on, ``Keyring.library_kek(repo, library_id)`` returns v+1, so every new
    write uses it. Objects under v stay readable; re-encrypting them is the re-key job
    (``schedule_rekey``, a stub until OP-067).
    """
    try:
        master, instance_id = await keyring.hold_master(repo)
        if await repo.get_setting(S_ROTATION) is not None:
            raise KeyLifecycleError("rotation_in_progress", "Finish the master-key rotation first.")
        current = await repo.library_key_version(library_id)
        if current is None:
            raise KeyLifecycleError(
                "library_not_found", f"Library {library_id} does not exist.", status=404
            )
        rows = await repo.key_rows(KekKind.LIBRARY, owner_id=library_id)
        mine = [r for r in rows if r.master_key_id == master.key_id]
        if not any(r.version == current and r.state == KEY_ACTIVE for r in mine):
            raise KeyLifecycleError(
                "library_key_missing", f"Library {library_id} has no active key to rotate."
            )
        new_version = max([current, *(r.version for r in rows)]) + 1
        kek = Kek.generate(KekKind.LIBRARY, library_id, new_version)
        await repo.insert_key_row(
            KeyRow(
                KekKind.LIBRARY,
                library_id,
                new_version,
                master.key_id,
                wrap_kek(master, kek, instance_id=instance_id),
                KEY_ACTIVE,
                utcnow(),
            )
        )
        for row in mine:
            if row.state == KEY_ACTIVE:
                await repo.update_key_state(
                    KekKind.LIBRARY, library_id, row.version, master.key_id, state=KEY_RETIRING
                )
        await repo.set_library_key_version(library_id, new_version)
        await repo.audit(
            "keys.library.rotated",
            actor_id=actor_id,
            target=library_id,
            from_version=current,
            to_version=new_version,
            master_key_id=master.key_id_hex,
        )
        await repo.notify_changed("library_rotated")
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    keyring.remember(kek)
    if store is not None:
        await try_publish(keyring, repo, store)
    schedule_rekey(library_id, below_version=new_version)
    return new_version


def schedule_rekey(library_id: uuid.UUID, *, below_version: int) -> None:
    """Hook for the lazy re-encryption job (design 5.6 steps 2-4).

    TODO(OP-067): enqueue a low-priority ``rekey`` job that walks ``stored_objects WHERE
    library_id = L AND library_key_version < below_version`` in id order, decrypts and verifies
    each object, re-encrypts it under a new object id and DEK with the active key, swaps the
    rows in one transaction, deletes the old object after a 24-hour grace period, and marks a
    version ``retired`` (wrapped key nulled, envelope deleted) once nothing references it.
    There is no job runner yet (the worker is a stub), so this only logs.
    """
    log.info(
        "library key rotated; re-encryption of older objects is not implemented yet",
        extra={"library_id": str(library_id), "below_version": below_version},
    )


# --- master-key rotation (5.4) ------------------------------------------------------------


async def prepare_master_rotation(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> KitIssued:
    """Step 1: generate MK', write ``<keyfile>.next`` and return the new kit (once).

    Nothing else changes until ``commit_master_rotation`` succeeds with the new kit's groups.
    Preparing again abandons the previous preparation. In external key mode the new key is the one
    in ``OPENPHOTOS_MASTER_KEY_NEXT``; the owner already has its kit, so none is returned.
    """
    if is_external(keyring.environ):
        return await _prepare_external(keyring, repo, actor_id=actor_id)
    old, instance_id = keyring.require_master()
    path = keyfile.require_key_file(keyring.environ)
    nxt, prev = keyfile.next_path(path), keyfile.prev_path(path)
    await _guard(repo)
    created = False
    committing = False
    try:
        rotation = await repo.get_setting(S_ROTATION)
        if isinstance(rotation, dict) and rotation.get("state") == "committed":
            raise KeyLifecycleError(
                "rotation_in_progress",
                "A committed rotation is still being finished; restart the server.",
            )
        if prev.exists():
            raise KeyLifecycleError(
                "rotation_cleanup_pending",
                f"{prev} is left over from the last rotation. Confirm the current kit is stored "
                f"safely and delete it (POST /api/admin/keys/rotation/cleanup or `openphotos keys "
                f"cleanup`) before rotating again.",
            )
        if isinstance(rotation, dict) and rotation.get("state") == "prepared":
            if keyfile.key_id_of(nxt) == rotation.get("next_mkid"):
                keyfile.remove_key_file(nxt)
            await repo.audit(
                "keys.rotation.abandoned",
                actor_id=actor_id,
                next_master_key_id=rotation.get("next_mkid"),
            )
        if nxt.exists():
            raise KeyLifecycleError(
                "rotation_stale_file",
                f"{nxt} exists but no rotation is recorded. It is not used by this instance; "
                f"move it away after checking, then retry.",
            )
        new, kit = MasterKey.generate()
        keyfile.write_kit_file(nxt, kit, instance_id=str(instance_id), master_key_id=new.key_id_hex)
        created = True
        await repo.set_setting(
            S_ROTATION,
            {
                "state": "prepared",
                "prev_mkid": old.key_id_hex,
                "next_mkid": new.key_id_hex,
                "started_at": _iso(utcnow()),
            },
            actor_id=actor_id,
        )
        challenge = Challenge.new("rotation", new.key_id_hex)
        await repo.set_setting(S_KIT_CHALLENGE, challenge.to_json(), actor_id=actor_id)
        await repo.audit(
            "keys.rotation.prepared",
            actor_id=actor_id,
            master_key_id=old.key_id_hex,
            next_master_key_id=new.key_id_hex,
        )
        committing = True
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        if created and not committing:
            keyfile.remove_key_file(nxt)
        raise
    return KitIssued(kit, new.key_id_hex, instance_id, nxt, challenge)


async def _prepare_external(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> KitIssued:
    try:
        new = load_next_key(keyring.environ)
    except MasterKeyError as exc:
        raise KeyLifecycleError(exc.code, str(exc)) from None
    if new is None:
        raise KeyLifecycleError("master_key_external", keyfile.EXTERNAL_KEY_MESSAGE)
    try:
        old, instance_id = await keyring.hold_master(repo)
        rotation = await repo.get_setting(S_ROTATION)
        if isinstance(rotation, dict) and rotation.get("state") == "committed":
            raise KeyLifecycleError("rotation_in_progress", "Finish the last rotation first.")
        if new.key_id == old.key_id:
            raise KeyLifecycleError(
                "next_key_same",
                f"{ENV_KEY_NEXT} holds the key that is already in use ({old.key_id_hex}). Make a "
                f"new one with `openphotos keys init`.",
            )
        await repo.set_setting(
            S_ROTATION,
            {
                "state": "prepared",
                "prev_mkid": old.key_id_hex,
                "next_mkid": new.key_id_hex,
                "started_at": _iso(utcnow()),
            },
            actor_id=actor_id,
        )
        challenge = Challenge.new("rotation", new.key_id_hex)
        await repo.set_setting(S_KIT_CHALLENGE, challenge.to_json(), actor_id=actor_id)
        await repo.audit(
            "keys.rotation.prepared",
            actor_id=actor_id,
            master_key_id=old.key_id_hex,
            next_master_key_id=new.key_id_hex,
        )
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    return KitIssued(None, new.key_id_hex, instance_id, None, challenge, True)


def _next_kit(keyring: Keyring, next_mkid: object) -> tuple[MasterKey, str]:
    """The prepared key and its kit text, from ``<keyfile>.next`` or the second variable."""
    if is_external(keyring.environ):
        where = ENV_KEY_NEXT
        kit = _external_kit(keyring.environ, ENV_KEY_NEXT)
    else:
        path = keyfile.next_path(keyfile.require_key_file(keyring.environ))
        where = str(path)
        kit = keyfile.read_kit_text(path)
    try:
        new = MasterKey.from_kit(kit)
    except FormatError:
        raise KeyLifecycleError(
            "rotation_file_damaged", f"{where} is damaged; prepare the rotation again."
        ) from None
    if new.key_id_hex != next_mkid:
        raise KeyLifecycleError(
            "rotation_file_damaged",
            f"{where} does not hold the prepared key; prepare the rotation again.",
        )
    return new, kit


async def commit_master_rotation(
    keyring: Keyring,
    repo: KeyRepository,
    answers: list[str],
    *,
    actor_id: uuid.UUID | None,
    store: ObjectStore | None = None,
) -> str:
    """Steps 2-4, after the owner typed two groups of the new kit. Returns the new MKID.

    One transaction: every key row of the old MKID is inserted again wrapped under MK' (retired
    versions without a wrapped key), a copy of every live one is put in the bucket and read back,
    stored credentials are resealed, and ``crypto.master_key_id`` is set to MKID'. If the bucket
    does not answer, nothing changes. No photo is touched. Then this process uses the new key (with
    a key file, the files are swapped), and with a key file the old wraps are deleted; with an
    external key they stay until ``finish_master_rotation``.
    """
    external = is_external(keyring.environ)
    path = None if external else keyfile.require_key_file(keyring.environ)
    try:
        old, instance_id = await keyring.hold_master(repo)
        rotation = await repo.get_setting(S_ROTATION)
        if not isinstance(rotation, dict) or rotation.get("state") != "prepared":
            raise KeyLifecycleError(
                "rotation_not_prepared",
                "No new recovery kit is waiting to be confirmed. Compare the key ID in use with "
                "the one on the kit: only the kit with that ID works.",
            )
        challenge = Challenge.from_json(await repo.get_setting(S_KIT_CHALLENGE))
        next_mkid = rotation.get("next_mkid")
        if (
            challenge is None
            or challenge.purpose != "rotation"
            or challenge.master_key_id != next_mkid
        ):
            raise KeyLifecycleError("no_kit_challenge", "The rotation has no kit check.")
        new, kit = _next_kit(keyring, next_mkid)
        if not check_answers(kit, challenge.groups, answers):
            raise await _record_failure(repo, challenge, actor_id)
        if external:
            await check_worker_has(repo, new.key_id_hex)
        await require_bucket(repo, store)
        if store is not None:
            # The copies under the old key must be right before new ones are made: one that opens
            # to another key (``envelope_conflict``) may be needed, and only the old kit opens it.
            (await publish_envelopes(old, instance_id, repo, store)).require()
        counts = await _rewrap_all(repo, old, new, instance_id)
        if store is not None:
            await copy_keys(repo, store, new, instance_id)
            rows = await repo.key_rows(KekKind.SYSTEM) + await repo.key_rows(KekKind.LIBRARY)
            await copy_unknown(store, old, new, instance_id, rows)
        now = utcnow()
        await repo.set_setting(S_MASTER_KEY_ID, new.key_id_hex, actor_id=actor_id)
        await repo.set_setting(
            S_ROTATION,
            {**rotation, "state": "committed", "committed_at": _iso(now)},
            actor_id=actor_id,
        )
        await repo.set_setting(S_KIT_CONFIRMED_AT, _iso(now), actor_id=actor_id)
        await repo.set_setting(S_KIT_CONFIRMED_KEY, new.key_id_hex, actor_id=actor_id)
        await repo.set_setting(S_KIT_REMINDED_AT, _iso(now), actor_id=actor_id)
        await repo.delete_setting(S_KIT_CHALLENGE)
        await repo.audit(
            "keys.rotation.committed",
            actor_id=actor_id,
            previous_master_key_id=old.key_id_hex,
            master_key_id=new.key_id_hex,
            system_keys=counts["system_keys"],
            library_keys=counts["library_keys"],
            credentials=counts["credentials"],
        )
        await repo.notify_changed("rotation_committed")
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    # A crash from here on is finished by recover_rotation at the next start.
    if path is not None:
        try:
            keyfile.switch_to_next(path)
        except BaseException:
            keyring.invalidate()
            log.error(
                "the rotation committed but the key files were not switched; restart the server"
            )
            raise
    keyring.adopt(new, instance_id, confirmed=True)
    if not external:
        await finish_rotation(new, instance_id, repo, store)
    elif store is not None:  # ``meta/instance.json`` names the new key; the old copies stay
        await try_publish(keyring, repo, store, master=new, instance_id=instance_id)
    log.info(
        "master key rotated",
        extra={"previous_master_key_id": old.key_id_hex, "master_key_id": new.key_id_hex},
    )
    return new.key_id_hex


async def _rewrap_all(
    repo: KeyRepository, old: MasterKey, new: MasterKey, instance_id: uuid.UUID
) -> dict[str, int]:
    counts = {"system_keys": 0, "library_keys": 0, "credentials": 0}
    for kind in (KekKind.SYSTEM, KekKind.LIBRARY):
        existing = {
            (r.owner_id, r.version) for r in await repo.key_rows(kind, master_key_id=new.key_id)
        }
        for row in await repo.key_rows(kind, master_key_id=old.key_id):
            if (row.owner_id, row.version) in existing:
                continue
            owner = row.owner(instance_id)
            wrapped: bytes | None = None
            if row.state != KEY_RETIRED:
                if row.wrapped_key is None:
                    raise KeyLifecycleError(
                        "keystore_auth_failed", "A live key has no wrapped value.", status=503
                    )
                try:
                    kek = unwrap_kek(
                        old,
                        row.wrapped_key,
                        instance_id=instance_id,
                        kind=kind,
                        owner_id=owner,
                        version=row.version,
                    )
                except (AuthError, FormatError):
                    raise KeyLifecycleError(
                        "keystore_auth_failed",
                        f"A stored key (version {row.version}) fails authentication; the "
                        f"rotation was not committed.",
                        status=503,
                    ) from None
                wrapped = wrap_kek(new, kek, instance_id=instance_id)
            await repo.insert_key_row(
                KeyRow(
                    kind,
                    row.owner_id,
                    row.version,
                    new.key_id,
                    wrapped,
                    row.state,
                    row.created_at,
                    row.retired_at,
                )
            )
            counts["system_keys" if kind is KekKind.SYSTEM else "library_keys"] += 1
    for config_id, blob in await repo.sealed_credentials():
        if blob is None:
            continue
        name = storage_credentials_name(config_id)
        try:
            plaintext = open_secret(old, blob, instance_id=instance_id, name=name)
        except (AuthError, FormatError):
            raise KeyLifecycleError(
                "keystore_auth_failed",
                f"Stored credentials {config_id} fail authentication; the rotation was not "
                f"committed.",
                status=503,
            ) from None
        await repo.set_sealed_credentials(
            config_id, seal_secret(new, plaintext, instance_id=instance_id, name=name)
        )
        del plaintext
        counts["credentials"] += 1
    return counts


async def abandon_master_rotation(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> None:
    """Step 1 undone. With a key file, ``<keyfile>.next`` is deleted and the kit it showed is
    void. An external key stays where the owner put it, unused."""
    keyring.require_master()
    nxt = None
    if not is_external(keyring.environ):
        nxt = keyfile.next_path(keyfile.require_key_file(keyring.environ))
    await _guard(repo)
    try:
        rotation = await repo.get_setting(S_ROTATION)
        if not isinstance(rotation, dict) or rotation.get("state") != "prepared":
            raise KeyLifecycleError("no_rotation", "No master-key rotation is prepared.")
        await repo.delete_setting(S_ROTATION)
        challenge = Challenge.from_json(await repo.get_setting(S_KIT_CHALLENGE))
        if challenge is not None and challenge.purpose == "rotation":
            await repo.delete_setting(S_KIT_CHALLENGE)
        await repo.audit(
            "keys.rotation.abandoned",
            actor_id=actor_id,
            next_master_key_id=rotation.get("next_mkid"),
        )
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    if nxt is not None and keyfile.key_id_of(nxt) == rotation.get("next_mkid"):
        keyfile.remove_key_file(nxt)


async def finish_master_rotation(
    keyring: Keyring,
    repo: KeyRepository,
    *,
    actor_id: uuid.UUID | None,
    store: ObjectStore | None = None,
) -> None:
    """Step 5, asked for by the owner. The old recovery kit opens nothing in the bucket after this.

    With an external key it is refused until every process was started with the new key alone. With
    a key file the rotation finishes by itself; this is for one whose bucket did not answer."""
    try:
        master, instance_id = await keyring.hold_master(repo)
        rotation = await repo.get_setting(S_ROTATION)
        if not isinstance(rotation, dict) or rotation.get("state") != "committed":
            raise KeyLifecycleError("no_rotation", "No master-key rotation is waiting to finish.")
        if is_external(keyring.environ):
            await check_restarted(repo, keyring.environ, master)
        await drop_old_keys(repo, store, master, instance_id, actor_id=actor_id)
    except BaseException:
        await _rollback(repo)
        raise


async def cleanup_previous_key(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None
) -> bool:
    """Delete ``<keyfile>.prev`` once the owner has stored the new kit."""
    master, _ = keyring.require_master()
    path = keyfile.require_key_file(keyring.environ)
    prev = keyfile.prev_path(path)
    if not prev.exists():
        return False
    if keyfile.key_id_of(prev) == master.key_id_hex:
        raise KeyLifecycleError(
            "rotation_cleanup_refused", f"{prev} holds the current key; refusing to delete it."
        )
    await _guard(repo)
    try:
        if await repo.get_setting(S_ROTATION) is not None:
            raise KeyLifecycleError("rotation_in_progress", "A rotation is still in progress.")
        if not await is_kit_confirmed(repo, master.key_id_hex):
            raise KeyLifecycleError(
                "kit_not_confirmed", "Confirm the current recovery kit before deleting the old key."
            )
        await repo.audit(
            "keys.rotation.cleanup",
            actor_id=actor_id,
            previous_master_key_id=keyfile.key_id_of(prev),
        )
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise
    keyfile.remove_key_file(prev)
    return True


# --- other owner actions ------------------------------------------------------------------


async def acknowledge_disk_encryption(
    keyring: Keyring, repo: KeyRepository, *, actor_id: uuid.UUID | None, value: bool
) -> None:
    await _guard(repo)
    try:
        await repo.set_setting(
            S_DISK_ENCRYPTION_ACK, {"value": value, "at": _iso(utcnow())}, actor_id=actor_id
        )
        await repo.audit("keys.disk_encryption_ack", actor_id=actor_id, value=value)
        await repo.commit()
    except BaseException:
        await _rollback(repo)
        raise


@dataclass(frozen=True, slots=True)
class ExternalKeys:
    """External key mode: the key ids each process was started with. The worker reports only while
    a rotation is offered or under way (``None``: it has not)."""

    api: ProcessKeys
    worker: ProcessKeys | None


@dataclass(frozen=True, slots=True)
class KeyReport:
    """What Settings > Keys shows. Never key material."""

    status: str
    message: str
    master_key_id: str | None
    instance_id: uuid.UUID | None
    key_file: str | None
    #: ``"file"``, ``"environment"`` (external key mode) or ``None`` (not configured, or both).
    key_source: KeySource | None
    kit_confirmed_at: datetime | None
    kit_reminder_due: bool
    challenge: Challenge | None
    rotation: str | None
    external: ExternalKeys | None
    previous_key_file_present: bool
    disk_encryption_ack: bool
    #: Operator duty 1 (the key file on an encrypted disk) applies only to a key file. With an
    #: external key there is no key file and the platform holds the secret.
    disk_encryption_ack_required: bool
    backup_last_success_at: datetime | None
    backup_overdue: bool
    #: ``None`` until the keys are ready: there is nothing to back up yet.
    backup: BackupHealth | None
    #: Whether the bucket holds a copy of every key. ``None`` before key setup.
    bucket_keys: BucketKeys | None


_REPORTED = (
    *CONFIRMED_KIT,
    S_PROCESS + WORKER,
    S_KIT_REMINDED_AT,
    S_KIT_CHALLENGE,
    S_ROTATION,
    S_DISK_ENCRYPTION_ACK,
    S_BUCKET_KEYS,
    *BACKUP_SETTINGS,
)


async def report(
    keyring: Keyring,
    repo: KeyRepository,
    *,
    reminder_days: int,
    backup_warn_hours: int,
) -> KeyReport:
    status = keyring.status
    settings = await repo.get_settings(_REPORTED)  # one query: the database may be far away
    confirmed = parse_time(settings.get(S_KIT_CONFIRMED_AT))
    reminded = parse_time(settings.get(S_KIT_REMINDED_AT)) or confirmed
    challenge = Challenge.from_json(settings.get(S_KIT_CHALLENGE))
    rotation = settings.get(S_ROTATION)
    ack = settings.get(S_DISK_ENCRYPTION_ACK)
    backup = health_from(settings, warn_hours=backup_warn_hours)
    if status.code == READY and backup.last_success_at is not None:
        backup = replace(backup, photos_since=await repo.photos_since_backup())
    kit_ok = status.master_key_id is None or kit_confirmed(settings, status.master_key_id)
    external = None
    if is_external(keyring.environ):
        worker = process_from(WORKER, settings.get(S_PROCESS + WORKER))
        external = ExternalKeys(external_keys(keyring.environ), worker)
    copies = await bucket_keys(
        repo,
        status.instance_id,
        status.master_key_id,
        recorded=settings.get(S_BUCKET_KEYS),
        overdue_after=KEY_COPIES_OVERDUE.total_seconds(),
    )
    await repo.rollback()
    now = utcnow()
    path = keyfile.configured_key_file(keyring.environ)
    source = key_source(keyring.environ)
    last = backup.last_success_at
    late = last is None or now - last > timedelta(hours=backup_warn_hours)
    return KeyReport(
        status=status.code,
        message=status.message,
        master_key_id=status.master_key_id,
        instance_id=status.instance_id,
        key_file=str(path) if path else None,
        key_source=source,
        kit_confirmed_at=confirmed,
        kit_reminder_due=bool(
            status.code == READY
            and (reminded is None or now - reminded > timedelta(days=reminder_days) or not kit_ok)
        ),
        challenge=challenge,
        rotation=rotation.get("state") if isinstance(rotation, dict) else None,
        external=external,
        previous_key_file_present=bool(path and keyfile.prev_path(path).exists()),
        disk_encryption_ack=bool(isinstance(ack, dict) and ack.get("value")),
        disk_encryption_ack_required=source != "environment",
        backup_last_success_at=backup.last_success_at,
        backup_overdue=status.code == READY and late,
        backup=backup if status.code == READY else None,
        bucket_keys=copies,
    )


# --- restoring the key file from a kit ----------------------------------------------------


async def restore_key_file(
    keyring: Keyring, repo: KeyRepository, kit: str, *, actor_id: uuid.UUID | None = None
) -> str:
    """Write the key file from a typed kit (``openphotos keys restore-file``).

    The kit must parse (checksum) and, when the database records an instance, its MKID must be
    the instance's. Returns the MKID. The file is created, never overwritten.
    """
    path = keyfile.require_key_file(keyring.environ)
    try:
        canonical = kit_encode(kit_decode(kit))
    except FormatError as exc:
        raise KeyLifecycleError(
            "kit_invalid", f"That is not a valid kit ({exc}).", status=400
        ) from None
    master = MasterKey.from_kit(canonical)
    expected = await repo.get_setting(S_MASTER_KEY_ID)
    instance = await repo.get_setting(S_INSTANCE_ID)
    await repo.rollback()
    if expected is not None and expected != master.key_id_hex:
        raise KeyLifecycleError(
            "master_key_mismatch",
            f"This kit is for key {master.key_id_hex}, but this instance uses {expected}.",
        )
    keyfile.write_kit_file(
        path, canonical, instance_id=str(instance or "unknown"), master_key_id=master.key_id_hex
    )
    try:
        await repo.audit("keys.file_restored", actor_id=actor_id, master_key_id=master.key_id_hex)
        await repo.notify_changed("key_file_restored")
        await repo.commit()
    except Exception:
        await _rollback(repo)
        log.warning("could not write the audit row for the restored key file", exc_info=True)
    return master.key_id_hex
