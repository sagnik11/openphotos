"""The bucket copies of the wrapped keys (design 2.2 and rotation step 4).

Without them the bucket and the recovery kit cannot be read once the database is lost: library
keys are random, and Postgres is the only other place that holds them. So they are not written and
forgotten; ``publish_envelopes`` reads every copy back and says which keys are confirmed:

* a missing copy is written, a damaged one (it does not open with the master key) is replaced;
* a copy that opens to a *different* key is never overwritten (``envelope_conflict``): objects may
  have been encrypted with it;
* a copy is deleted only when the database proves it is not needed: the key is retired, or the
  copy was made under an older master key, the current one is confirmed, the owner has confirmed
  the current key's recovery kit, and no master-key rotation needs the copy
  (``openphotos.keys.rotation``). A copy of a key the database does not know (it was restored to an
  earlier time, say) may be the last one. It stays.

The outcome is kept in the setting ``crypto.bucket_keys``, which the key status is made from.
Key names and versions only, never key material.
"""

import asyncio
import contextlib
import hmac
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek, wrap_kek
from openphotos.crypto.master import MasterKey
from openphotos.keys import envelopes as env
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.repo import (
    KEY_RETIRED,
    S_BUCKET_KEYS,
    S_CREATED_AT,
    S_KIT_CONFIRMED_AT,
    S_KIT_CONFIRMED_KEY,
    S_MASTER_KEY_ID,
    S_ROTATION,
    KeyRepository,
    KeyRow,
    parse_time,
    utcnow,
)
from openphotos.storage.errors import PreconditionFailed, StorageError, StorageUnavailable
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.keys")

#: Deadline for the bucket work of one publish, because the key lock is held meanwhile (a new
#: member's first request waits for it): a base, plus time for each key.
PUBLISH_SECONDS = 30.0
PUBLISH_SECONDS_PER_KEY = 0.25
AT_ONCE = 8

Outcome = Literal["ok", "written", "repaired"]


@dataclass(frozen=True, slots=True)
class PublishReport:
    """Envelope names (``keys/...json``): what is confirmed in the bucket, what this run wrote or
    replaced, what is wrong (name -> error code), and copies the database knows nothing about."""

    confirmed: tuple[str, ...]
    written: tuple[str, ...] = ()
    repaired: tuple[str, ...] = ()
    problems: dict[str, str] = field(default_factory=dict)
    unknown: tuple[str, ...] = ()

    def require(self, *names: str) -> None:
        """Raise unless these keys are confirmed (no names: unless there is no problem)."""
        for name in names or tuple(self.problems):
            if name not in self.confirmed:
                raise _problem(self.problems.get(name, "envelope_missing"), name)


_PROBLEMS = {
    "envelope_conflict": (
        "The bucket already holds a different key at {name}. The bucket and the database disagree, "
        "so OpenPhotos does not overwrite it: photos may need either one. Rotate that library's "
        "key to go on, and keep both the bucket and a copy of the database."
    ),
    "keystore_auth_failed": (
        "The stored key for {name} fails authentication: the database may be damaged. Restore it "
        "from a backup."
    ),
    "envelope_missing": "The key {name} is not in the bucket.",
}


def _problem(code: str, name: str) -> KeyLifecycleError:
    return KeyLifecycleError(code, _PROBLEMS[code].format(name=name), status=503)


def _envelope(row: KeyRow, instance_id: uuid.UUID, mkid: str) -> env.Envelope:
    if row.wrapped_key is None:
        raise ValueError("a retired key has no envelope")
    return env.Envelope(
        row.kind, instance_id, row.owner(instance_id), row.version, mkid, row.wrapped_key
    )


def _open(master: MasterKey, envelope: env.Envelope) -> Kek | None:
    try:
        return unwrap_kek(
            master,
            envelope.wrapped,
            instance_id=envelope.instance_id,
            kind=envelope.kind,
            owner_id=envelope.owner_id,
            version=envelope.version,
        )
    except (AuthError, FormatError, ValueError):
        return None


async def _compare(
    store: ObjectStore, master: MasterKey, wanted: env.Envelope, kek: Kek
) -> Literal["ok", "missing", "damaged", "conflict"]:
    """What the bucket holds for ``wanted``, whose key is ``kek``. A copy wrapped at another time
    (another nonce) is as good, as long as it opens to the same key."""
    try:
        data = await env.read_object(store, wanted.key)
        if data is None:
            return "missing"
        found = env.Envelope.parse(data, where=wanted.key)
    except KeyLifecycleError:
        return "damaged"
    if (found.key, found.instance_id) != (wanted.key, wanted.instance_id):
        return "damaged"
    other = _open(master, found)
    if other is None:
        return "damaged"
    return "ok" if hmac.compare_digest(other.key, kek.key) else "conflict"


async def _confirm(store: ObjectStore, master: MasterKey, wanted: env.Envelope) -> Outcome:
    """Make sure the bucket has this key, by reading it back."""
    kek = _open(master, wanted)
    if kek is None:  # never replace a copy in the bucket with one that does not open
        raise _problem("keystore_auth_failed", wanted.key)
    outcome: Outcome = "ok"
    state = await _compare(store, master, wanted, kek)
    if state in ("missing", "damaged"):
        outcome = "written" if state == "missing" else "repaired"
        data = wanted.to_bytes()
        # PreconditionFailed: someone else just wrote it. The read-back below decides.
        with contextlib.suppress(PreconditionFailed):
            await store.put(
                wanted.key,
                data,
                size=len(data),
                content_type="application/json",
                if_absent=state == "missing",
            )
        state = await _compare(store, master, wanted, kek)
    if state == "conflict":
        raise _problem("envelope_conflict", wanted.key)
    if state != "ok":
        raise StorageUnavailable(f"{wanted.key} could not be read back from the bucket")
    return outcome


async def _confirm_marker(
    store: ObjectStore, master: MasterKey, marker: env.InstanceMarker, rows: Sequence[KeyRow]
) -> None:
    """Write ``meta/instance.json`` if it is missing or old. Refuses another instance's bucket. A
    damaged marker is replaced only if a key in the bucket proves that the bucket is ours."""
    try:
        await env.write_marker(store, marker)
    except KeyLifecycleError as exc:
        if exc.code != "bucket_marker_damaged":
            raise
        for row in rows:
            wanted = _envelope(row, marker.instance_id, marker.master_key_id)
            kek = _open(master, wanted)
            if kek is not None and await _compare(store, master, wanted, kek) == "ok":
                break
        else:
            raise
        log.warning("replacing the damaged %s in the bucket", env.META_KEY)
        await env.put_marker(store, marker)


async def publish_envelopes(
    master: MasterKey,
    instance_id: uuid.UUID,
    repo: KeyRepository,
    store: ObjectStore,
    *,
    library_id: uuid.UUID | None = None,
    seconds: float = PUBLISH_SECONDS,
) -> PublishReport:
    """Make the bucket match the database for the current master key, and confirm that it does.

    Covers ``meta/instance.json`` and every key that is not retired; with ``library_id`` only that
    library's keys, and nothing is deleted. Idempotent. Takes the key lock and records the outcome
    in the caller's transaction, which the caller commits: two processes cannot interleave, and a
    process that missed a master-key rotation is refused.

    Raises ``StorageError`` when the bucket cannot be read or written (``StorageUnavailable`` past
    the deadline) and ``KeyLifecycleError`` when it belongs to another instance. Trouble with a
    single key does not stop the others; it is in ``PublishReport.problems``.
    """
    await repo.lock()
    current = await repo.get_setting(S_MASTER_KEY_ID)
    if current is not None and current != master.key_id_hex:
        raise KeyLifecycleError(
            "master_key_changed",
            "The master key changed in another process; try again.",
            status=503,
        )
    created_at = await repo.get_setting(S_CREATED_AT)
    marker = env.InstanceMarker(
        instance_id, master.key_id_hex, created_at if isinstance(created_at, str) else None
    )
    rows = await repo.key_rows(KekKind.LIBRARY, owner_id=library_id, master_key_id=master.key_id)
    if library_id is None:
        rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=master.key_id) + rows
    live = [r for r in rows if r.state != KEY_RETIRED and r.wrapped_key is not None]
    try:
        async with asyncio.timeout(seconds + PUBLISH_SECONDS_PER_KEY * len(live)):
            await _confirm_marker(store, master, marker, live)
            report = await _confirm_all(store, master, instance_id, live)
            if library_id is None:
                keep = await _still_needed(repo, master.key_id_hex)
                unknown = await _delete_stale(store, instance_id, master, rows, report, keep)
                report = replace(report, unknown=unknown)
    except TimeoutError:
        raise StorageUnavailable("the bucket did not answer in time") from None
    await _record(repo, report, full=library_id is None)
    if report.written or report.repaired:
        log.info(
            "stored key copies in the bucket",
            extra={"written": len(report.written), "repaired": len(report.repaired)},
        )
    for name, code in report.problems.items():
        log.error("key copy in the bucket: %s", code, extra={"envelope": name})
    return report


async def confirm_copies(
    store: ObjectStore, master: MasterKey, instance_id: uuid.UUID, rows: Sequence[KeyRow]
) -> PublishReport:
    """Put a copy of every live key among ``rows`` (all wrapped under ``master``) in the bucket and
    read it back. Neither ``meta/instance.json`` nor any other copy is touched."""
    live = [r for r in rows if r.state != KEY_RETIRED and r.wrapped_key is not None]
    try:
        async with asyncio.timeout(PUBLISH_SECONDS + PUBLISH_SECONDS_PER_KEY * len(live)):
            return await _confirm_all(store, master, instance_id, live)
    except TimeoutError:
        raise StorageUnavailable("the bucket did not answer in time") from None


async def _read_copy(
    store: ObjectStore, master: MasterKey, instance_id: uuid.UUID, name: str
) -> tuple[env.Envelope, Kek] | None:
    """The copy called ``name`` and its key, if ``master`` opens it and it is what it is called."""
    try:
        data = await env.read_object(store, name)
        found = env.Envelope.parse(data, where=name) if data is not None else None
    except KeyLifecycleError:
        return None
    if found is None or (found.key, found.instance_id) != (name, instance_id):
        return None
    kek = _open(master, found)
    return (found, kek) if kek is not None else None


async def copy_unknown(
    store: ObjectStore,
    old: MasterKey,
    new: MasterKey,
    instance_id: uuid.UUID,
    rows: Sequence[KeyRow],
) -> int:
    """For a rotation from ``old`` to ``new``: copies under ``new`` of the keys that only the bucket
    has (``rows``: all of the database's), read back. After an older copy of the database was put
    back, those are the keys of people who joined since. Photos in the bucket need them, and a
    backup that knows these people cannot be restored without them. Once the rotation is finished,
    nobody has ``old`` any more. A copy that ``old`` does not open is of no use and is left out."""
    known = {
        env.envelope_key(r.kind, r.owner(instance_id), r.version, old.key_id_hex) for r in rows
    }
    unknown: list[str] = []
    copied = 0
    try:
        async with asyncio.timeout(PUBLISH_SECONDS) as limit:
            for name in await env.envelope_keys(store):
                if env.envelope_mkid(name) == old.key_id_hex and name not in known:
                    unknown.append(name)
            limit.reschedule(
                asyncio.get_running_loop().time()
                + PUBLISH_SECONDS
                + PUBLISH_SECONDS_PER_KEY * len(unknown)
            )
            for name in unknown:
                found = await _read_copy(store, old, instance_id, name)
                if found is None:
                    log.warning(
                        "a key copy the database does not know does not open; left as it is"
                    )
                    continue
                envelope, kek = found
                wrapped = wrap_kek(new, kek, instance_id=instance_id)
                await _confirm(
                    store, new, replace(envelope, master_key_id=new.key_id_hex, wrapped=wrapped)
                )
                copied += 1
    except TimeoutError:
        raise StorageUnavailable("the bucket did not answer in time") from None
    return copied


async def is_kit_confirmed(repo: KeyRepository, master_key_id: str) -> bool:
    """Whether the kit the owner last confirmed is the kit of this key. An instance from before
    the key id was noted confirmed the key it had then, and only a confirmed kit replaces that."""
    return kit_confirmed(await repo.get_settings(CONFIRMED_KIT), master_key_id)


#: What ``kit_confirmed`` reads.
CONFIRMED_KIT = (S_KIT_CONFIRMED_KEY, S_KIT_CONFIRMED_AT)


def kit_confirmed(settings: Mapping[str, Any], master_key_id: str) -> bool:
    """``is_kit_confirmed`` from settings that were read already."""
    key_id = settings.get(S_KIT_CONFIRMED_KEY)
    if key_id is None:
        return settings.get(S_KIT_CONFIRMED_AT) is not None
    return key_id == master_key_id


async def _still_needed(repo: KeyRepository, mkid: str) -> frozenset[str] | None:
    """Master keys whose copies must stay although another key is current: both keys of a rotation
    that is not finished. ``None``: all of them, because the current kit is not confirmed."""
    if not await is_kit_confirmed(repo, mkid):
        return None
    rotation = await repo.get_setting(S_ROTATION)
    if not isinstance(rotation, dict):
        return frozenset()
    return frozenset(str(rotation.get(k)) for k in ("prev_mkid", "next_mkid"))


async def _confirm_all(
    store: ObjectStore, master: MasterKey, instance_id: uuid.UUID, live: Sequence[KeyRow]
) -> PublishReport:
    slots = asyncio.Semaphore(AT_ONCE)
    wanted = [_envelope(row, instance_id, master.key_id_hex) for row in live]

    async def one(envelope: env.Envelope) -> Outcome:
        async with slots:
            return await _confirm(store, master, envelope)

    outcomes = await asyncio.gather(*(one(e) for e in wanted), return_exceptions=True)
    done: dict[Outcome, list[str]] = {"ok": [], "written": [], "repaired": []}
    problems: dict[str, str] = {}
    for envelope, outcome in zip(wanted, outcomes, strict=True):
        if isinstance(outcome, KeyLifecycleError):
            problems[envelope.key] = outcome.code
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            done[outcome].append(envelope.key)
    return PublishReport(
        confirmed=tuple(done["ok"] + done["written"] + done["repaired"]),
        written=tuple(done["written"]),
        repaired=tuple(done["repaired"]),
        problems=problems,
    )


async def _delete_stale(
    store: ObjectStore,
    instance_id: uuid.UUID,
    master: MasterKey,
    rows: Sequence[KeyRow],
    report: PublishReport,
    keep: frozenset[str] | None,
) -> tuple[str, ...]:
    """Delete the copies the database proves are not needed; returns the ones it does not know.
    ``keep`` (``_still_needed``): older master keys whose copies stay, ``None`` for all. Of a key it
    does not know, a copy under an older master key goes only if there is one that ``master``
    opens (``copy_unknown``)."""
    mkid = master.key_id_hex
    known = {
        env.envelope_key(row.kind, row.owner(instance_id), row.version, mkid): row for row in rows
    }
    stale: list[str] = []
    unknown: list[str] = []
    names = await env.envelope_keys(store)
    for name in names:
        name_mkid = env.envelope_mkid(name)
        if name_mkid is None:
            continue  # not a name this code writes: left for the operator
        now = f"{name.rsplit('.', 2)[0]}.{mkid}.json"  # the same key under the current master key
        row = known.get(now)
        replaced = name_mkid != mkid and keep is not None and name_mkid not in keep
        if row is None:
            if (
                replaced
                and now in names
                and await _read_copy(store, master, instance_id, now) is not None
            ):
                stale.append(name)
            else:
                unknown.append(name)
        elif row.state == KEY_RETIRED or (replaced and now in report.confirmed):
            stale.append(name)
    if stale:
        await store.delete(stale)
        log.info("deleted stale key envelopes", extra={"count": len(stale)})
    if unknown:
        log.warning(
            "the bucket holds keys this database does not know; they are kept",
            extra={"count": len(unknown)},
        )
    return tuple(unknown)


# --- the record behind the key status -----------------------------------------------------


async def _record(repo: KeyRepository, report: PublishReport, *, full: bool) -> None:
    confirmed, problems = set(report.confirmed), dict(report.problems)
    if full:
        value: dict[str, Any] = {"checked_at": utcnow().isoformat()}
    else:  # one library: the rest of the record stands
        old = await repo.get_setting(S_BUCKET_KEYS)
        value = dict(old) if isinstance(old, dict) else {}
        kept = {n: c for n, c in value.get("problems", {}).items() if n not in confirmed}
        confirmed |= set(value.get("confirmed", ())) - set(problems)
        problems = kept | problems
    await repo.set_setting(
        S_BUCKET_KEYS, value | {"confirmed": sorted(confirmed), "problems": problems}
    )


async def record_failure(repo: KeyRepository, code: str) -> None:
    """Note that a check of every key could not finish. In the caller's transaction."""
    await repo.lock()
    old = await repo.get_setting(S_BUCKET_KEYS)
    value = dict(old) if isinstance(old, dict) else {}
    await repo.set_setting(S_BUCKET_KEYS, value | {"error": code, "error_at": utcnow().isoformat()})


def failure_code(exc: StorageError | KeyLifecycleError) -> str:
    return exc.code if isinstance(exc, KeyLifecycleError) else "storage_unavailable"


BucketKeysState = Literal["ok", "missing", "error", "overdue", "unchecked"]


@dataclass(frozen=True, slots=True)
class BucketKeys:
    """Whether the bucket holds a copy of every key, as of the last check (key status)."""

    state: BucketKeysState
    #: Keys in use whose copy is not confirmed. Photos under them need the database.
    missing: int
    #: The last check of every key that finished.
    checked_at: datetime | None
    #: Why, if known: ``storage_unavailable``, ``envelope_conflict`` and the like.
    problem: str | None = None


async def bucket_keys(
    repo: KeyRepository,
    instance_id: uuid.UUID | None,
    mkid: str | None,
    *,
    recorded: object,
    overdue_after: float,
) -> BucketKeys | None:
    """The state in the setting ``S_BUCKET_KEYS`` (``recorded``), compared with the keys the
    database has now. ``None`` before setup."""
    if instance_id is None or mkid is None:
        return None
    rows = await repo.key_rows(KekKind.SYSTEM, master_key_id=bytes.fromhex(mkid))
    rows += await repo.key_rows(KekKind.LIBRARY, master_key_id=bytes.fromhex(mkid))
    record: dict[str, Any] = recorded if isinstance(recorded, dict) else {}
    live = {
        env.envelope_key(row.kind, row.owner(instance_id), row.version, mkid)
        for row in rows
        if row.state != KEY_RETIRED
    }
    missing = live - set(record.get("confirmed", ()))
    checked_at = parse_time(record.get("checked_at"))
    problem = next((c for n, c in record.get("problems", {}).items() if n in missing), None)
    if error := record.get("error"):
        return BucketKeys("error", len(missing), checked_at, problem or str(error))
    if checked_at is None:
        return BucketKeys("unchecked", len(missing), None, problem)
    if missing:
        return BucketKeys("missing", len(missing), checked_at, problem)
    if (utcnow() - checked_at).total_seconds() > overdue_after:
        return BucketKeys("overdue", 0, checked_at)
    return BucketKeys("ok", 0, checked_at)
