"""``/api/admin/keys``: key setup, recovery-kit confirmation and rotation (OP-019). Owner only.

Every route depends on ``require_owner`` (``require_role("owner")``) and uses nothing of the
principal but ``user.id``, so it does not depend on how sessions are implemented.

The kit string appears in exactly two responses, ``POST /setup`` and ``POST /rotation``, each
sent with ``Cache-Control: no-store``. No route returns it again (design 5.2).

External key mode (``OPENPHOTOS_MASTER_KEY``, e.g. a Cloudflare Worker secret; design
cloudflare-native.md section 4): ``POST /setup`` registers the configured key and returns no kit
(``kit`` is null, ``external`` true), since the owner already holds it from ``openphotos keys
init``; ``POST /confirm`` then checks two groups of that kit as usual. ``POST /rotation`` uses the
key in ``OPENPHOTOS_MASTER_KEY_NEXT`` (409 ``master_key_external`` without one) and returns no kit
either, and the owner ends the rotation with ``POST /rotation/finish``.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db, Principal, reads_only, require_role
from openphotos.backups.health import BackupState
from openphotos.crypto.master import key_source
from openphotos.keys import keyfile, lifecycle
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import READY, Keyring
from openphotos.keys.kit import Challenge
from openphotos.keys.publish import BucketKeysState
from openphotos.keys.repo import KeyRepository
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.errors import StorageError
from openphotos.storage.factory import StorageNotConfigured
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.saved import CredentialsUnreadable

log = logging.getLogger("openphotos.api")

router = APIRouter(prefix="/admin/keys", tags=["keys"])

require_owner = require_role("owner")
Owner = Annotated[Principal, Depends(require_owner)]


async def get_actor_id(owner: Owner) -> uuid.UUID:
    """The owner's id, read once before the handler runs.

    Key operations commit or roll back the request session, which expires ORM objects such as
    ``owner.user``; reading the id afterwards would trigger a lazy load outside the async context.
    """
    return owner.user.id


ActorId = Annotated[uuid.UUID, Depends(get_actor_id)]

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def get_keyring(request: Request) -> Keyring:
    return request.app.state.keyring


async def get_key_repo(db: Db) -> AsyncIterator[KeyRepository]:
    yield SqlKeyRepository(db)


async def get_repo_apart(request: Request) -> AsyncIterator[KeyRepository]:
    """In a session of its own, for a route marked ``reads_only``: a check may have to finish a
    rotation, in a transaction. It takes a connection only when it is used."""
    async with request.app.state.sessionmaker() as db:
        yield SqlKeyRepository(db)


async def get_store(request: Request, db: Db) -> ObjectStore | None:
    """The bucket, if one is available. Key envelopes are published to it when it is.

    ``app.state.store`` is an override (tests); otherwise it is the app's ``StoreProvider``: the
    connection saved through ``/api/admin/storage``, else the ``OPENPHOTOS_STORAGE_*`` settings.
    """
    try:
        return await _open_store(request, db)
    except _NO_STORE_ERRORS as exc:
        log.warning("no object store: %s", type(exc).__name__)
        return None


_NO_STORE_ERRORS = (StorageError, KeyLifecycleError, CredentialsUnreadable)

StorageState = Literal["connected", "not_connected", "unreadable"]


async def _open_store(request: Request, db: AsyncSession) -> ObjectStore:
    state = request.app.state
    if getattr(state, "store", None) is not None:
        return state.store
    return await state.storage.get(db)


async def require_store(request: Request, db: Db) -> ObjectStore:
    """The bucket, or a 503 whose code says why there is none: ``storage_not_configured`` (the
    owner has not connected one), ``credentials_unreadable`` (one is saved, but this server's
    master key does not open its credentials) or ``storage_unavailable`` (anything else)."""
    try:
        return await _open_store(request, db)
    except StorageNotConfigured:
        code, message = "storage_not_configured", "No storage bucket is connected."
    except (KeyLifecycleError, CredentialsUnreadable) as exc:
        log.warning("the bucket credentials cannot be opened: %s", type(exc).__name__)
        code, message = "credentials_unreadable", "The saved bucket credentials cannot be opened."
    except StorageError as exc:
        log.warning("the bucket connection cannot be opened: %s", type(exc).__name__)
        code, message = "storage_unavailable", "The bucket connection cannot be opened."
    raise api_error(503, code, message, headers={"Retry-After": "30"})


async def storage_state(request: Request, db: AsyncSession) -> StorageState:
    """Whether uploads have a bucket to go to, so the client can say so before anyone tries.
    Opens the saved connection only; it does not ask the bucket."""
    try:
        await _open_store(request, db)
    except StorageNotConfigured:
        return "not_connected"
    except _NO_STORE_ERRORS as exc:
        log.warning("the bucket connection cannot be opened: %s", type(exc).__name__)
        return "unreadable"
    return "connected"


KeyringDep = Annotated[Keyring, Depends(get_keyring)]
Repo = Annotated[KeyRepository, Depends(get_key_repo)]
RepoApart = Annotated[KeyRepository, Depends(get_repo_apart)]
Store = Annotated[ObjectStore | None, Depends(get_store)]


async def require_keys_ready(keyring: KeyringDep) -> Keyring:
    """For routes that read or write encrypted data (uploads, media, backups): until the kit is
    confirmed they answer 409 ``setup_incomplete`` (design 5.1 step 3)."""
    if keyring.status.code != READY:
        raise api_error(
            409,
            "setup_incomplete",
            "Finish setup first: the owner must set up the keys and confirm the recovery kit.",
        )
    return keyring


KeysReady = Annotated[Keyring, Depends(require_keys_ready)]

Group = Annotated[str, StringConstraints(min_length=1, max_length=16)]


class ChallengeOut(ApiModel):
    purpose: Literal["setup", "rotation", "reminder"]
    groups: list[int] = Field(description="1-based numbers of the kit groups to type, in order")

    @classmethod
    def of(cls, challenge: Challenge) -> "ChallengeOut":
        return cls(purpose=challenge.purpose, groups=list(challenge.groups))


class KitOut(ApiModel):
    """A new recovery kit. Shown once; the client renders the printable page from it.

    In external key mode ``kit`` and ``key_file`` are null and ``external`` is true: the key was
    made outside OpenPhotos and the owner confirms the kit they saved then."""

    kit: str | None
    master_key_id: str
    instance_id: uuid.UUID
    key_file: str | None
    external: bool = False
    challenge: ChallengeOut
    warning: str


class BucketKeysOut(ApiModel):
    """Whether the bucket holds a copy of every key: without one, photos under that key cannot be
    read if the database is lost. The worker checks every 15 minutes and repairs what it can."""

    state: BucketKeysState = Field(
        description="ok; missing (some keys have no confirmed copy); error (the last check could "
        "not finish); overdue (no check for two hours: is the worker running?); unchecked (no "
        "bucket yet)"
    )
    missing: int = Field(description="Keys in use without a confirmed copy")
    checked_at: datetime | None = Field(description="The last check that finished")
    problem: str | None = Field(description="Error code of what went wrong, if known")


class BackupHealthOut(ApiModel):
    """The encrypted database backups in the bucket: daily, and after larger changes."""

    state: BackupState = Field(
        description="ok; failing (the last try failed; the worker tries again every hour); overdue "
        "(no good backup for OPENPHOTOS_BACKUP_WARN_HOURS: is the worker running?); none (no "
        "backup yet)"
    )
    last_success_at: datetime | None
    problem: str | None = Field(description="Error code of the last failure")
    detail: str | None = Field(description="What the server or the backup tool said about it")
    failed_at: datetime | None
    photos_since: int | None = Field(
        description="Photos and videos of everyone, not in the trash, added since the last good "
        "backup; null: there is none yet"
    )


class ProcessKeysOut(ApiModel):
    """The key ids a process was started with. A changed secret reaches it only by a restart."""

    key_id: str | None = Field(description="OPENPHOTOS_MASTER_KEY; null if it cannot be read")
    next_key_id: str | None = Field(description="OPENPHOTOS_MASTER_KEY_NEXT, if it is set")
    next_problem: str | None = Field(description="Why OPENPHOTOS_MASTER_KEY_NEXT cannot be read")
    seen_at: datetime | None = Field(description="When it started; null for the answering process")


class ExternalKeysOut(ApiModel):
    api: ProcessKeysOut
    worker: ProcessKeysOut | None = Field(
        description="Null until it reports, which it does only when a rotation is offered"
    )


class KeyStatusOut(ApiModel):
    status: str
    message: str
    master_key_id: str | None
    instance_id: uuid.UUID | None
    key_file: str | None
    key_source: Literal["file", "environment"] | None = Field(
        description='"environment": external key mode (OPENPHOTOS_MASTER_KEY); no key file'
    )
    kit_confirmed_at: datetime | None
    kit_reminder_due: bool
    challenge: ChallengeOut | None
    rotation: str | None
    external_keys: ExternalKeysOut | None = Field(
        description="Null unless keySource is environment"
    )
    previous_key_file_present: bool
    disk_encryption_ack: bool
    disk_encryption_ack_required: bool
    backup_last_success_at: datetime | None
    backup_overdue: bool
    backup: BackupHealthOut | None = Field(description="Null until the keys are ready")
    bucket_keys: BucketKeysOut | None = Field(description="Null before key setup")


class KeyStateOut(ApiModel):
    """The part of ``KeyStatusOut`` that the start of the app needs."""

    status: str
    master_key_id: str | None
    key_file: str | None
    key_source: Literal["file", "environment"] | None


class ConfirmRequest(RequestModel):
    groups: list[Group] = Field(min_length=2, max_length=2)


class LibraryKeyOut(ApiModel):
    library_id: uuid.UUID
    version: int


class AckRequest(RequestModel):
    disk_encryption: bool


def _fail(exc: KeyLifecycleError) -> Exception:
    return api_error(exc.status, exc.code, exc.message)


def _bucket_failed(exc: StorageError) -> Exception:
    log.warning("the bucket did not answer during a key rotation: %s", type(exc).__name__)
    return api_error(503, "storage_unavailable", "The bucket did not answer. Try again.")


def _kit_out(issued: lifecycle.KitIssued) -> KitOut:
    from openphotos.keys.keyfile import KIT_WARNING

    return KitOut(
        kit=issued.shown_kit,
        master_key_id=issued.master_key_id,
        instance_id=issued.instance_id,
        key_file=str(issued.key_file) if issued.key_file is not None else None,
        external=issued.external,
        challenge=ChallengeOut.of(issued.challenge),
        warning=KIT_WARNING,
    )


async def _status(keyring: Keyring, repo: KeyRepository, settings: AppSettings) -> KeyStatusOut:
    report = await lifecycle.report(
        keyring,
        repo,
        reminder_days=settings.kit_reminder_days,
        backup_warn_hours=settings.backup_warn_hours,
    )
    return KeyStatusOut(
        status=report.status,
        message=report.message,
        master_key_id=report.master_key_id,
        instance_id=report.instance_id,
        key_file=report.key_file,
        key_source=report.key_source,
        kit_confirmed_at=report.kit_confirmed_at,
        kit_reminder_due=report.kit_reminder_due,
        challenge=ChallengeOut.of(report.challenge) if report.challenge else None,
        rotation=report.rotation,
        external_keys=ExternalKeysOut.model_validate(report.external, from_attributes=True)
        if report.external
        else None,
        previous_key_file_present=report.previous_key_file_present,
        disk_encryption_ack=report.disk_encryption_ack,
        disk_encryption_ack_required=report.disk_encryption_ack_required,
        backup_last_success_at=report.backup_last_success_at,
        backup_overdue=report.backup_overdue,
        backup=BackupHealthOut.model_validate(report.backup, from_attributes=True)
        if report.backup
        else None,
        bucket_keys=BucketKeysOut.model_validate(report.bucket_keys, from_attributes=True)
        if report.bucket_keys
        else None,
    )


@router.get("", responses=error_responses(401, 403))
async def key_status(
    owner: Owner, keyring: KeyringDep, repo: Repo, settings: AppSettings
) -> KeyStatusOut:
    """Key state for Settings > Keys and the setup wizard. Never contains key material."""
    await keyring.check(repo)
    return await _status(keyring, repo, settings)


@router.get("/state", responses=error_responses(401, 403))
@reads_only
async def key_state(
    owner: Owner, keyring: KeyringDep, repo: RepoApart, request: Request, db: Db
) -> KeyStateOut:
    """Whether the keys are ready, for the start of the app: it waits for this before it shows the
    library, so ``ready`` is told from memory. Any other status is checked first, because another
    process may have finished the setup, and so is one that a key change was announced for."""
    if not keyring.vouched(listening=request.app.state.events.listening.is_set()):
        await db.commit()  # gives its connection back before the check asks for one
        await keyring.check(repo)
    status = keyring.status
    path = keyfile.configured_key_file(keyring.environ)
    return KeyStateOut(
        status=status.code,
        master_key_id=status.master_key_id,
        key_file=str(path) if path else None,
        key_source=key_source(keyring.environ),
    )


@router.post("/setup", status_code=201, responses=error_responses(401, 403, 409))
async def setup_keys(
    actor_id: ActorId, keyring: KeyringDep, repo: Repo, response: Response
) -> KitOut:
    """First run: generate the master key, write the key file and return the recovery kit.

    The kit is in this response and nowhere else. Setup stays incomplete until
    ``POST /confirm`` receives the two groups named in ``challenge``. In external key mode the
    configured key is registered instead and ``kit`` is null (``external`` true).
    """
    response.headers.update(NO_STORE)
    await keyring.check(repo)
    if keyring.status.code != "setup_required":
        raise api_error(
            409, "keys_already_set_up", "This instance already has a master key; rotate it instead."
        )
    try:
        issued = await lifecycle.setup_keys(keyring, repo, actor_id=actor_id)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return _kit_out(issued)


@router.post("/challenge", responses=error_responses(401, 403, 409))
async def kit_challenge(actor_id: ActorId, keyring: KeyringDep, repo: Repo) -> ChallengeOut:
    """The groups to type: for setup, or for the 6-monthly "do you still have your kit" check."""
    try:
        await keyring.ensure_checked(repo)
        challenge = await lifecycle.current_challenge(keyring, repo, actor_id=actor_id)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return ChallengeOut.of(challenge)


@router.post("/confirm", responses=error_responses(400, 401, 403, 409))
async def confirm_kit(
    body: ConfirmRequest,
    actor_id: ActorId,
    keyring: KeyringDep,
    repo: Repo,
    store: Store,
    settings: AppSettings,
) -> KeyStatusOut:
    """Check the two typed groups. The first success completes setup (library keys are created)."""
    try:
        await keyring.ensure_checked(repo)
        await lifecycle.confirm_kit(
            keyring, repo, list(body.groups), actor_id=actor_id, store=store
        )
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return await _status(keyring, repo, settings)


@router.post("/rotation", status_code=201, responses=error_responses(401, 403, 409))
async def prepare_rotation(
    actor_id: ActorId, keyring: KeyringDep, repo: Repo, response: Response
) -> KitOut:
    """Start a master-key rotation: a new kit is generated and returned once. Nothing changes
    until ``POST /rotation/confirm`` receives two groups of the new kit. With an external key the
    new key is the one in ``OPENPHOTOS_MASTER_KEY_NEXT`` and ``kit`` is null."""
    response.headers.update(NO_STORE)
    try:
        await keyring.ensure_checked(repo)
        issued = await lifecycle.prepare_master_rotation(keyring, repo, actor_id=actor_id)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return _kit_out(issued)


@router.post("/rotation/confirm", responses=error_responses(400, 401, 403, 409, 503))
async def commit_rotation(
    body: ConfirmRequest,
    actor_id: ActorId,
    keyring: KeyringDep,
    repo: Repo,
    store: Store,
    settings: AppSettings,
) -> KeyStatusOut:
    """Confirm the new kit and commit: every key is rewrapped, copied to the bucket and read back,
    then made current in one transaction. If the bucket does not answer, nothing changes (503). No
    photo object is rewritten."""
    try:
        await keyring.ensure_checked(repo)
        await lifecycle.commit_master_rotation(
            keyring, repo, list(body.groups), actor_id=actor_id, store=store
        )
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    except StorageError as exc:
        raise _bucket_failed(exc) from None
    return await _status(keyring, repo, settings)


@router.delete("/rotation", status_code=204, responses=error_responses(401, 403, 409))
async def abandon_rotation(actor_id: ActorId, keyring: KeyringDep, repo: Repo) -> None:
    """Abandon a prepared rotation; the new kit it showed is void."""
    try:
        await keyring.ensure_checked(repo)
        await lifecycle.abandon_master_rotation(keyring, repo, actor_id=actor_id)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None


@router.post("/rotation/finish", responses=error_responses(401, 403, 409, 503))
async def finish_rotation(
    actor_id: ActorId, keyring: KeyringDep, repo: Repo, store: Store, settings: AppSettings
) -> KeyStatusOut:
    """End a rotation: delete everything that only the old kit opens. With an external key it is
    refused until every process was started with the new key alone."""
    try:
        await keyring.ensure_checked(repo)
        await lifecycle.finish_master_rotation(keyring, repo, actor_id=actor_id, store=store)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    except StorageError as exc:
        raise _bucket_failed(exc) from None
    return await _status(keyring, repo, settings)


@router.post("/rotation/cleanup", responses=error_responses(401, 403, 409))
async def cleanup_rotation(
    actor_id: ActorId, keyring: KeyringDep, repo: Repo, settings: AppSettings
) -> KeyStatusOut:
    """Delete the previous key file (``<keyfile>.prev``) once the new kit is stored safely."""
    try:
        await keyring.ensure_checked(repo)
        await lifecycle.cleanup_previous_key(keyring, repo, actor_id=actor_id)
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return await _status(keyring, repo, settings)


@router.post("/libraries/{library_id}/rotate", responses=error_responses(401, 403, 404, 409))
async def rotate_library_key(
    library_id: uuid.UUID, actor_id: ActorId, keyring: KeyringDep, repo: Repo, store: Store
) -> LibraryKeyOut:
    """Create a new library key version; new writes use it, older objects stay readable."""
    try:
        await keyring.ensure_checked(repo)
        version = await lifecycle.rotate_library_key(
            keyring, repo, library_id, actor_id=actor_id, store=store
        )
    except KeyLifecycleError as exc:
        raise _fail(exc) from None
    return LibraryKeyOut(library_id=library_id, version=version)


@router.put("/acknowledgements", responses=error_responses(401, 403))
async def acknowledge(
    body: AckRequest, actor_id: ActorId, keyring: KeyringDep, repo: Repo, settings: AppSettings
) -> KeyStatusOut:
    """Record that the owner confirmed the host uses disk encryption (operator duty 1)."""
    await lifecycle.acknowledge_disk_encryption(
        keyring, repo, actor_id=actor_id, value=body.disk_encryption
    )
    return await _status(keyring, repo, settings)
