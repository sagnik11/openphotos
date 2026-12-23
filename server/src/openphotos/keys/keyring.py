"""The process's view of the keys: startup checks (fail closed) and the unwrapped-key cache.

Startup checks follow design 5.3. Both ``api`` and ``worker`` run them before touching the
bucket or any key-dependent table:

==========================================  ==============================  ===================
Condition                                   ``KeyStatus.code``               Behaviour
==========================================  ==============================  ===================
No instance in the DB, no key                ``setup_required``              setup mode
No instance in the DB, a key file            ``master_key_unregistered``     refuse
No instance in the DB, external key (env)    ``setup_required``              setup mode
Instance in the DB, no key / file missing    ``master_key_missing``          refuse
Both key variables set                       ``master_key_conflict``         refuse
Key file damaged or checksum fails           ``master_key_damaged``          refuse
Key file writable by group or others         ``master_key_permissions``      refuse
MKID differs from ``crypto.master_key_id``   ``master_key_mismatch``         refuse (repair)
MKID matches but the system key fails        ``keystore_auth_failed``        refuse
All good, kit never confirmed                ``kit_unconfirmed``             setup mode
All good                                     ``ready``                       normal
Database unreachable                         ``keystore_unavailable``        refuse, re-checked
==========================================  ==============================  ===================

A key is never generated here: an existing instance without its key stays refused until the
operator restores the key file. Unwrapping the system key is the canary (design 5.3).

External key mode (``OPENPHOTOS_MASTER_KEY`` set, no key file; Cloudflare, design
cloudflare-native.md section 4): the key was created before deploy with ``openphotos keys init``
and cannot be written by OpenPhotos. On an empty database that is first-run setup, and setup
registers the configured key instead of generating one. During a rotation the new key is in
``OPENPHOTOS_MASTER_KEY_NEXT``, and the process uses whichever of the two the database names
(``openphotos.keys.rotation``).

Before the checks, a master-key rotation with a key file that was interrupted after its commit is
finished (design 5.4, "crash recovery at startup"). One that waits for the owner to confirm the new
kit goes on waiting, also over a restart. One with an external key always waits for the owner.

Unwrapped KEKs are cached in memory for ``cache_ttl`` seconds (and at most ``cache_size`` of
them), so a key that is rotated, retired or wrapped differently is picked up from the database
again within that time. Nothing in this module logs key material.

Checks run beside the state in use (``Keyring.check``): requests keep the working key until a
check has a verdict, which then replaces the whole state in one step.
"""

import asyncio
import logging
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from openphotos.crypto.errors import AuthError, FormatError, MasterKeyError
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek
from openphotos.crypto.master import (
    ENV_KEY,
    ENV_KEY_FILE,
    MasterKey,
    is_external,
    load_master_key,
)
from openphotos.keys import keyfile
from openphotos.keys.copies import KeyCopies
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.repo import (
    KEY_ACTIVE,
    KEY_RETIRED,
    S_INSTANCE_ID,
    S_KIT_CHALLENGE,
    S_KIT_CONFIRMED_AT,
    S_MASTER_KEY_ID,
    S_ROTATION,
    KeyRepository,
)
from openphotos.keys.rotation import (
    API,
    WORKER,
    drop_old_keys,
    next_key_if,
    report_process,
)
from openphotos.storage.errors import StorageError
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.keys")

READY = "ready"
KIT_UNCONFIRMED = "kit_unconfirmed"
SETUP_REQUIRED = "setup_required"
UNCHECKED = "unchecked"
KEYSTORE_UNAVAILABLE = "keystore_unavailable"
MASTER_KEY_MISMATCH = "master_key_mismatch"
MASTER_KEY_UNREGISTERED = "master_key_unregistered"
KEYSTORE_AUTH_FAILED = "keystore_auth_failed"

#: States in which the API serves only /api/health (503) and the worker exits.
REFUSED = frozenset(
    {
        "master_key_missing",
        "master_key_damaged",
        "master_key_conflict",
        "master_key_permissions",
        MASTER_KEY_MISMATCH,
        MASTER_KEY_UNREGISTERED,
        KEYSTORE_AUTH_FAILED,
    }
)
#: States that are re-checked on the next request instead of being cached. While the database
#: is unreachable nothing key-dependent works (``require_master`` refuses), but routes that need
#: neither keys nor the database keep answering.
RECHECK = frozenset({UNCHECKED, KEYSTORE_UNAVAILABLE})
RECHECK_INTERVAL = 5.0  # seconds between checks while the database is unreachable
#: While nobody listens for ``openphotos_keys``, a check vouches for ``ready`` this many seconds.
VOUCHED_UNHEARD = 60.0

#: The settings a check reads, in one query.
_CHECKED = (S_ROTATION, S_INSTANCE_ID, S_MASTER_KEY_ID, S_KIT_CONFIRMED_AT)

#: ``KeyLifecycleError`` codes that say "the keys are not ready" rather than "this job's key is
#: bad": setup not finished, checks not run (or the database unreachable), the master key changed
#: under the process, or a refusal state. A job that fails with one of them is not at fault; the
#: worker puts it back without counting the attempt (``jobs.runner``).
KEY_STATE_CODES = frozenset(
    {"setup_incomplete", "keys_not_checked", "master_key_changed"}
    | (REFUSED - {KEYSTORE_AUTH_FAILED})
)


@dataclass(frozen=True, slots=True)
class KeyStatus:
    code: str
    message: str
    master_key_id: str | None = None  # MKID hex: public
    instance_id: uuid.UUID | None = None

    @property
    def refused(self) -> bool:
        return self.code in REFUSED

    @property
    def verified(self) -> bool:
        """The checks reached a verdict (not ``unchecked`` or ``keystore_unavailable``)."""
        return self.code not in RECHECK

    @property
    def usable(self) -> bool:
        """The master key is loaded and verified (``ready`` or ``kit_unconfirmed``)."""
        return self.code in (READY, KIT_UNCONFIRMED)


_UNREACHABLE = KeyStatus(
    KEYSTORE_UNAVAILABLE,
    "The database cannot be reached, so the keys cannot be checked.",
)


def _hex_to_bytes(value: object) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        return None
    return raw if len(raw) == 8 else None


def _uuid(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


class Keyring:
    """Holds the master key (as its subkeys), the instance id and cached unwrapped KEKs."""

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        *,
        name: str = API,
        cache_ttl: float = 600.0,
        cache_size: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._environ = environ
        self._name = name
        #: Only the API's first check may void a prepared rotation, and only if its key file is
        #: gone: another process may not see that file.
        self._void_prepared = name == API
        self._cache_ttl = cache_ttl
        self._cache_size = cache_size
        self._clock = clock
        self._cache: OrderedDict[tuple[KekKind, uuid.UUID, int, bytes], tuple[Kek, float]] = (
            OrderedDict()
        )
        self._master: MasterKey | None = None
        self._instance_id: uuid.UUID | None = None
        self._status = KeyStatus(UNCHECKED, "The key checks have not run yet.")
        self._check_lock = asyncio.Lock()
        self._last_check = float("-inf")
        #: Counts the changes this process made to the state (``adopt`` and so on), so that a check
        #: that began before one of them does not undo it.
        self._epoch = 0
        #: Counts the changes other processes announced, and how many the last check had seen.
        self._announced = 0
        self._announced_seen = 0
        #: Which library keys are confirmed in the bucket (uploads need that).
        self.copies = KeyCopies(clock=clock)

    def __repr__(self) -> str:
        return f"Keyring(status={self._status.code}, id={self._status.master_key_id})"

    __str__ = __repr__

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("Keyring cannot be pickled")

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    @property
    def status(self) -> KeyStatus:
        return self._status

    @property
    def instance_id(self) -> uuid.UUID | None:
        return self._instance_id

    # --- state transitions ---------------------------------------------------------------

    def _set(self, status: KeyStatus) -> KeyStatus:
        if status.code != self._status.code:
            level = logging.ERROR if status.refused else logging.INFO
            log.log(level, "key status: %s", status.message, extra={"key_status": status.code})
        self._status = status
        return status

    def adopt(self, master: MasterKey, instance_id: uuid.UUID, *, confirmed: bool) -> None:
        """Use ``master`` from now on (after setup or a rotation switch). Clears the cache."""
        self._epoch += 1
        self.forget_keys()
        self._master = master
        self._instance_id = instance_id
        code = READY if confirmed else KIT_UNCONFIRMED
        self._set(KeyStatus(code, _usable_message(code), master.key_id_hex, instance_id))

    def mark_confirmed(self) -> None:
        if self._master is not None and self._instance_id is not None:
            self._epoch += 1
            self._set(
                KeyStatus(READY, _usable_message(READY), self._master.key_id_hex, self._instance_id)
            )

    def invalidate(self) -> None:
        """Drop the key and force a full re-check on the next use: it was replaced."""
        self._epoch += 1
        self.forget_keys()
        self._master = None
        self._set(KeyStatus(UNCHECKED, "The keys changed; checking again."))

    def require_master(self, *, allow_unconfirmed: bool = False) -> tuple[MasterKey, uuid.UUID]:
        ok = (READY, KIT_UNCONFIRMED) if allow_unconfirmed else (READY,)
        if self._status.code not in ok or self._master is None or self._instance_id is None:
            raise _state_error(self._status)
        return self._master, self._instance_id

    async def hold_master(
        self, repo: KeyRepository, *, allow_unconfirmed: bool = False
    ) -> tuple[MasterKey, uuid.UUID]:
        """The master key for **wrapping** something in the open transaction. Takes the key lock and
        checks that the database still names this key: a process that missed a rotation must not
        store anything that only the old key opens."""
        await repo.lock()
        master, instance_id = self.require_master(allow_unconfirmed=allow_unconfirmed)
        if await repo.get_setting(S_MASTER_KEY_ID) != master.key_id_hex:
            self.invalidate()
            raise KeyLifecycleError(
                "master_key_changed",
                "The master key changed in another process; try again.",
                status=503,
            )
        return master, instance_id

    def announce(self) -> None:
        """The keys may have changed in some process (``NOTIFY openphotos_keys``): the state here
        no longer vouches for itself. The key stays in use until a check says otherwise."""
        self._announced += 1

    def vouched(self, *, listening: bool) -> bool:
        """Whether ``ready`` can be told from memory. Not after an announced change until a check
        has seen it; and without a listener for those, only soon after a check."""
        return (
            self._status.code == READY
            and self._announced == self._announced_seen
            and (listening or self._clock() - self._last_check < VOUCHED_UNHEARD)
        )

    # --- checks --------------------------------------------------------------------------

    def recheck_due(self) -> bool:
        """The checks ran at startup but could not reach the database, and a few seconds have
        passed since. (``unchecked`` means they never ran, as in tests without a lifespan; routes
        that need keys run them through ``ensure_checked``.)"""
        return (
            self._status.code == KEYSTORE_UNAVAILABLE
            and self._clock() - self._last_check >= RECHECK_INTERVAL
        )

    async def refresh(self, repo: KeyRepository, store: ObjectStore | None = None) -> KeyStatus:
        """``check``, as the worker calls it while its jobs use the keys."""
        return await self.check(repo, store)

    async def ensure_checked(self, repo: KeyRepository, store: ObjectStore | None = None) -> None:
        if self._status.code in RECHECK:
            await self.check(repo, store)

    async def check(self, repo: KeyRepository, store: ObjectStore | None = None) -> KeyStatus:
        """Run the startup checks (and rotation crash recovery) and return the new status.

        The checks take several round trips, and requests and jobs use the keys meanwhile. So
        they run on a scratch keyring, whose outcome replaces the state here in one step. If the
        database fails, there is no outcome: a key that works stays in use.
        """
        async with self._check_lock:
            while True:
                self._last_check = self._clock()
                epoch, announced = self._epoch, self._announced
                probe = Keyring(
                    self._environ,
                    name=self._name,
                    cache_ttl=self._cache_ttl,
                    cache_size=self._cache_size,
                    clock=self._clock,
                )
                probe._status = self._status  # so that only a change of status is logged
                try:
                    settings = await repo.get_settings(_CHECKED)
                    if isinstance(settings.get(S_ROTATION), dict):
                        void = self._void_prepared
                        await recover_rotation(repo, self.environ, store, void_prepared=void)
                        settings = await repo.get_settings(_CHECKED)
                    self._void_prepared = False
                    await probe._inspect(repo, settings)
                    # End the read transaction. The verdict stands, even if the database fails now.
                    await _safe_rollback(repo)
                except SQLAlchemyError as exc:
                    await _safe_rollback(repo)
                    log.warning("key checks could not read the database: %s", type(exc).__name__)
                    if self._status.usable:
                        return self._status
                    announced = self._announced_seen
                    probe._master = None
                    probe._set(_UNREACHABLE)
                if epoch == self._epoch:
                    self._announced_seen = announced
                    status = self._replace(probe)
                    if self._name == WORKER and status.instance_id is not None:
                        await self._report(repo)
                    return status
                # This process changed the keys meanwhile: what was read may be older than that.

    def database_unreachable(self) -> KeyStatus:
        """There was no connection to run ``check`` on. Notes that for ``recheck_due``, unless a
        check has reached a verdict meanwhile."""
        self._last_check = self._clock()
        if self._status.code in RECHECK:
            self._set(_UNREACHABLE)
        return self._status

    async def _report(self, repo: KeyRepository) -> None:
        """Which keys this process was started with, for a rotation. The keys work without it."""
        try:
            await report_process(repo, self.environ, self._name)
        except SQLAlchemyError as exc:
            await _safe_rollback(repo)
            log.warning("could not report the keys of this process: %s", type(exc).__name__)

    def _replace(self, probe: "Keyring") -> KeyStatus:
        """Take over the outcome of a check, with no ``await`` in between. Unwrapped keys stay
        cached while the master key stays the same."""
        same_key = (
            self._master is not None
            and probe._master is not None
            and self._master.key_id == probe._master.key_id
            and self._instance_id == probe._instance_id
        )
        if not same_key:
            self._cache = probe._cache
        self._master = probe._master
        self._instance_id = probe._instance_id
        self._status = probe._status
        return self._status

    async def _inspect(self, repo: KeyRepository, settings: Mapping[str, Any]) -> KeyStatus:
        """The checks proper. Runs on a new keyring only (``check``)."""
        raw_instance = settings.get(S_INSTANCE_ID)
        raw_mkid = settings.get(S_MASTER_KEY_ID)
        confirmed_at = settings.get(S_KIT_CONFIRMED_AT)

        if raw_instance is None and raw_mkid is None:
            return self._set(self._first_run_status())

        instance_id = _uuid(raw_instance)
        expected = _hex_to_bytes(raw_mkid)
        if instance_id is None or expected is None:
            return self._set(
                KeyStatus(
                    KEYSTORE_AUTH_FAILED,
                    "The key settings in the database are incomplete or damaged "
                    "(instance.id, crypto.master_key_id). Restore the database from a backup.",
                )
            )
        external = is_external(self.environ)
        try:
            master = load_master_key(self.environ)
        except MasterKeyError as exc:
            master = next_key_if(self.environ, expected)
            if master is None:
                fix = (
                    f"Set {ENV_KEY} to the recovery kit of that key."
                    if external
                    else "Restore the key file from your recovery kit (`openphotos keys "
                    "restore-file`)."
                )
                return self._set(
                    KeyStatus(
                        exc.code,
                        f"{exc} This instance uses key {expected.hex()}. {fix} Without it your "
                        f"photos cannot be read.",
                        expected.hex(),
                        instance_id,
                    )
                )
        if master.key_id != expected:
            found = master
            master = next_key_if(self.environ, expected)
            if master is None:
                return self._set(
                    KeyStatus(
                        MASTER_KEY_MISMATCH,
                        f"This key ({found.key_id_hex}) is not the key this instance uses "
                        f"({expected.hex()}). Did you restore the wrong kit? Use the recovery kit "
                        f"with key id {expected.hex()}. If you replaced that key since, this may "
                        f"be an older copy of the database: the owner can then repair it from the "
                        f"key copies in the bucket (on the web page, or `openphotos keys repair`).",
                        expected.hex(),
                        instance_id,
                    )
                )
        # The canary: every live system key of this MKID must unwrap, and exactly one is active.
        rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=master.key_id)
        live = [row for row in rows if row.state != KEY_RETIRED]
        active = [row for row in live if row.state == KEY_ACTIVE]
        failed = KeyStatus(
            KEYSTORE_AUTH_FAILED,
            "The key is right but the stored keys fail authentication: the database may be "
            "damaged or modified. Restore from backup.",
            expected.hex(),
            instance_id,
        )
        if len(active) != 1:
            return self._set(failed)
        unwrapped: list[Kek] = []
        for row in live:
            if row.wrapped_key is None:
                return self._set(failed)
            try:
                unwrapped.append(
                    unwrap_kek(
                        master,
                        row.wrapped_key,
                        instance_id=instance_id,
                        kind=KekKind.SYSTEM,
                        owner_id=instance_id,
                        version=row.version,
                    )
                )
            except (AuthError, FormatError):
                return self._set(failed)
        self._master = master
        self._instance_id = instance_id
        for kek in unwrapped:
            self.remember(kek)
        code = READY if confirmed_at else KIT_UNCONFIRMED
        return self._set(KeyStatus(code, _usable_message(code), master.key_id_hex, instance_id))

    def _first_run_status(self) -> KeyStatus:
        try:
            master = load_master_key(self.environ)
        except MasterKeyError as exc:
            if exc.code != "master_key_missing":
                return KeyStatus(exc.code, str(exc))
            if keyfile.configured_key_file(self.environ) is None:
                hint = (
                    f" Set {ENV_KEY_FILE} to where the key file should be written before "
                    f"running setup."
                )
            else:
                hint = ""
            return KeyStatus(
                SETUP_REQUIRED,
                "This instance has no master key yet. An owner must run key setup "
                "(POST /api/admin/keys/setup or `openphotos keys setup`), which writes the key "
                f"file and shows the recovery kit once.{hint}",
            )
        if is_external(self.environ):
            # External key mode: the key was made before deploy (`openphotos keys init`) and is
            # passed in as a secret. Setup registers it; the owner confirms the kit they saved.
            return KeyStatus(
                SETUP_REQUIRED,
                f"The master key is set externally ({ENV_KEY}, key id {master.key_id_hex}) and "
                f"not registered with this instance yet. An owner must run key setup, which "
                f"registers it and asks for two groups of the recovery kit printed by "
                f"`openphotos keys init`. If you are restoring an existing instance, run "
                f"`openphotos backup restore` first instead.",
                master.key_id_hex,
            )
        return KeyStatus(
            MASTER_KEY_UNREGISTERED,
            f"A master key file is configured ({ENV_KEY_FILE}) but this database has no "
            f"instance. If you are restoring, run `openphotos backup restore`. For a new "
            f"instance, remove the key configuration and run key setup. OpenPhotos does not "
            f"adopt a key it did not create.",
        )

    # --- unwrapped keys ------------------------------------------------------------------

    def forget_keys(self) -> None:
        self._cache.clear()

    def remember(self, kek: Kek) -> None:
        if self._master is None:
            return
        ident = (kek.kind, kek.owner_id, kek.version, self._master.key_id)
        self._cache[ident] = (kek, self._clock() + self._cache_ttl)
        self._cache.move_to_end(ident)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def _cached(self, ident: tuple[KekKind, uuid.UUID, int, bytes]) -> Kek | None:
        entry = self._cache.get(ident)
        if entry is None:
            return None
        kek, expires = entry
        if self._clock() >= expires:
            del self._cache[ident]
            return None
        self._cache.move_to_end(ident)
        return kek

    async def _unwrap_row(
        self, repo: KeyRepository, kind: KekKind, owner_id: uuid.UUID, version: int
    ) -> Kek:
        master, instance_id = self.require_master(allow_unconfirmed=kind is KekKind.SYSTEM)
        ident = (kind, owner_id, version, master.key_id)
        cached = self._cached(ident)
        if cached is not None:
            return cached
        rows = await repo.key_rows(
            kind,
            owner_id=owner_id if kind is KekKind.LIBRARY else None,
            master_key_id=master.key_id,
        )
        row = next((r for r in rows if r.version == version), None)
        if row is None:
            current = await repo.get_setting(S_MASTER_KEY_ID)
            if current != master.key_id_hex:
                self.invalidate()  # another process rotated the master key
                raise KeyLifecycleError(
                    "master_key_changed",
                    "The master key changed in another process; try again.",
                    status=503,
                )
            what = "system key" if kind is KekKind.SYSTEM else f"library {owner_id} key"
            raise KeyLifecycleError("key_missing", f"No {what} version {version} is stored.")
        if row.state == KEY_RETIRED or row.wrapped_key is None:
            raise KeyLifecycleError("key_retired", f"Key version {version} is retired.")
        try:
            kek = unwrap_kek(
                master,
                row.wrapped_key,
                instance_id=instance_id,
                kind=kind,
                owner_id=owner_id,
                version=version,
            )
        except (AuthError, FormatError):
            raise KeyLifecycleError(
                KEYSTORE_AUTH_FAILED,
                f"A stored key (version {version}) fails authentication: the database may be "
                f"damaged or modified.",
                status=503,
            ) from None
        self.remember(kek)
        return kek

    async def system_kek(self, repo: KeyRepository, version: int | None = None) -> Kek:
        """The system key (backups): the active version unless ``version`` is given."""
        master, instance_id = self.require_master(allow_unconfirmed=True)
        if version is None:
            rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=master.key_id)
            active = [r for r in rows if r.state == KEY_ACTIVE]
            if len(active) != 1:
                raise KeyLifecycleError(
                    KEYSTORE_AUTH_FAILED, "There is no single active system key.", status=503
                )
            version = active[0].version
        return await self._unwrap_row(repo, KekKind.SYSTEM, instance_id, version)

    async def library_kek(
        self, repo: KeyRepository, library_id: uuid.UUID, version: int | None = None
    ) -> Kek:
        """A library key. ``version=None`` means the active one (``libraries.key_version``),
        which is the one every new write must use."""
        self.require_master()
        if version is None:
            version = await repo.library_key_version(library_id)
            if version is None:
                raise KeyLifecycleError(
                    "library_not_found", f"Library {library_id} does not exist.", status=404
                )
        return await self._unwrap_row(repo, KekKind.LIBRARY, library_id, version)


def _usable_message(code: str) -> str:
    if code == READY:
        return "The master key is loaded and verified."
    return (
        "The master key is loaded, but the owner has not confirmed the recovery kit yet. "
        "Setup is not complete."
    )


def is_key_state_error(exc: KeyLifecycleError, status: KeyStatus) -> bool:
    """Whether ``exc`` means the keys are not ready (``KEY_STATE_CODES``), given the process's
    current ``status``. ``keystore_auth_failed`` counts only while the status says so too: raised
    for one stored key while the status is ``ready``, it is that key's problem, not the state's."""
    if exc.code in KEY_STATE_CODES:
        return True
    return exc.code == KEYSTORE_AUTH_FAILED and status.code == KEYSTORE_AUTH_FAILED


def _state_error(status: KeyStatus) -> KeyLifecycleError:
    if status.code == KIT_UNCONFIRMED:
        return KeyLifecycleError(
            "setup_incomplete", "Confirm the recovery kit to finish setup first."
        )
    if status.code == SETUP_REQUIRED:
        return KeyLifecycleError("setup_incomplete", status.message)
    if status.refused:
        return KeyLifecycleError(status.code, status.message, status=503)
    return KeyLifecycleError("keys_not_checked", "The key checks have not run yet.", status=503)


async def _safe_rollback(repo: KeyRepository) -> None:
    try:
        await repo.rollback()
    except SQLAlchemyError:
        log.debug("rollback after a database error failed", exc_info=True)


# --- rotation crash recovery (design 5.4) -------------------------------------------------


async def recover_rotation(
    repo: KeyRepository,
    environ: Mapping[str, str],
    store: ObjectStore | None,
    *,
    void_prepared: bool = True,
) -> None:
    """Finish a master-key rotation that a crash interrupted. No-op without one, and with an
    external key: there the owner changes the secrets and finishes it. A prepared one is kept, so
    that a kit the owner has just saved does not silently stop working."""
    rotation = await repo.get_setting(S_ROTATION)
    if not isinstance(rotation, dict) or is_external(environ):
        await repo.rollback()
        return
    path = keyfile.configured_key_file(environ)
    if path is None:
        await repo.rollback()
        log.error("a master-key rotation is pending but %s is not set", ENV_KEY_FILE)
        return
    await repo.lock()
    try:
        rotation = await repo.get_setting(S_ROTATION)
        if not isinstance(rotation, dict):
            await repo.rollback()
            return
        state = rotation.get("state")
        next_mkid = rotation.get("next_mkid")
        db_mkid = await repo.get_setting(S_MASTER_KEY_ID)
        nxt = keyfile.next_path(path)
        waiting = keyfile.key_id_of(nxt) == next_mkid and next_mkid != db_mkid
        if state == "prepared" and (waiting or not void_prepared):
            await repo.rollback()
            return
        if state == "prepared":
            # The new key is gone (as after a restore from a backup that was made meanwhile), so
            # nobody can confirm its kit. The database still has the old key.
            await repo.delete_setting(S_ROTATION)
            challenge = await repo.get_setting(S_KIT_CHALLENGE)
            if isinstance(challenge, dict) and challenge.get("purpose") == "rotation":
                await repo.delete_setting(S_KIT_CHALLENGE)
            await repo.audit("keys.rotation.voided", next_master_key_id=next_mkid)
            await repo.commit()
            log.warning(
                "the new key of a prepared master-key rotation is gone; the recovery kit it showed "
                "is void and the current key stays in use",
                extra={"next_master_key_id": next_mkid},
            )
            return
        if state != "committed" or next_mkid != db_mkid:
            await repo.rollback()
            log.error("the master-key rotation state in the database is not understood")
            return
        # Committed: make sure the file at ``path`` holds the new key (step 4) ...
        if keyfile.key_id_of(path) != db_mkid:
            if keyfile.key_id_of(nxt) == db_mkid:
                keyfile.switch_to_next(path)
                log.warning("finished switching the master key file after an interruption")
            else:
                await repo.rollback()
                return  # the mismatch check reports it
        # ... then delete what only the old key opens (step 5).
        master = keyfile.read_master_key(path)
        instance_id = _uuid(await repo.get_setting(S_INSTANCE_ID))
        if instance_id is None:
            await repo.rollback()
            return
        await finish_rotation(master, instance_id, repo, store)
    except BaseException:
        await _safe_rollback(repo)
        raise


async def finish_rotation(
    master: MasterKey, instance_id: uuid.UUID, repo: KeyRepository, store: ObjectStore | None
) -> bool:
    """Step 5 after a rotation with a key file (``drop_old_keys``), if it can be done now. When the
    bucket does not answer the rotation stays ``committed``, which works with both kits, and the
    next check of the key copies finishes it (``lifecycle.publish_keys``, every 15 minutes)."""
    try:
        await drop_old_keys(repo, store, master, instance_id)
        return True
    except (StorageError, KeyLifecycleError) as exc:
        await _safe_rollback(repo)
        log.warning("the master-key rotation is not finished yet and will be retried: %s", exc)
        return False
