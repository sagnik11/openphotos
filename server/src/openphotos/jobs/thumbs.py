"""The ``thumb`` stage: thumbnail, preview, placeholder and perceptual hash of a photo.

Reads the decrypted original into memory (never to disk: nothing unencrypted is written; the size
is capped by ``decode_max_original_bytes``, 256 MiB by default), hands it to the sandboxed decoder
child (``openphotos.media.sandbox``: separate process, deadline, memory limit, no network) and
writes what comes back:

* two encrypted derived objects, ``thumb256`` (256 px WebP) and ``preview2048`` (2048 px WebP),
  each under a fresh data key with its own ``stored_objects`` row; metadata is stripped, so there
  is no EXIF or GPS in a derivative;
* on ``assets``: ``width`` and ``height`` after orientation, ``thumbhash`` (placeholder),
  ``phash`` (64-bit dHash, signed bigint), ``dominant_color``, ``preview_status`` and
  ``preview_error``.

Re-running replaces the derivatives: the new objects are written first, the database switches to
them in one commit, and only then are the old objects deleted from the bucket, so a crash leaves
either the old set or the new one, plus at worst an unreferenced object. The handler version
(``DERIVE_VERSION``) changes with the sizes, quality or hashes; ``rerun_stale(stage="thumb")``
re-queues everything made under an older one.

Failures never leave an asset without a reason. ``preview_status`` is ``failed`` with
``preview_error`` one of ``corrupt``, ``pixel_limit``, ``too_large``, ``timeout``, ``memory``,
``crashed`` or ``unsupported`` (the job then fails permanently so it is visible in the dead-letter
list; ``retry_dead`` re-runs it after limits are raised). RAW files get
``preview_status = 'unsupported'`` and succeed (OP-027). Videos are left alone: the ``video`` stage
(``jobs/video.py``, OP-028) makes their poster, thumbnails and proxy.
"""

import uuid

from sqlalchemy import delete, select

from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.stages import STAGE_THUMB
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media.derive import DERIVE_VERSION, to_signed64
from openphotos.media.sandbox import SandboxError, SandboxLimits, decode

PREVIEW_STATUS_READY = "ready"
PREVIEW_STATUS_FAILED = "failed"
PREVIEW_STATUS_UNSUPPORTED = "unsupported"


def derived_key(object_id: uuid.UUID) -> str:
    """``d/<2 hex>/<object id>``: derived files, apart from originals (``o/``), per 03 section 4."""
    return f"d/{object_id.hex[-2:]}/{object_id}"


async def _read_original(
    ctx: JobContext, encrypted: EncryptedStore, asset: Asset, original: StoredObject
) -> bytes:
    cap = ctx.settings.decode_max_original_bytes
    kek = await ctx.keyring.library_kek(
        SqlKeyRepository(ctx.session), asset.library_id, original.library_key_version
    )
    expect = Expect.for_kek(
        kek,
        role=Role.from_label(original.role),
        object_id=uuid.UUID(original.key.rsplit("/", 1)[-1]),
    )
    stream = await encrypted.get(
        original.key,
        kek=kek,
        expect=expect,
        header=original.crypto_header,
        plaintext_bytes=original.plaintext_bytes,
    )
    data = bytearray()
    async for chunk in stream:
        data += chunk
        if len(data) > cap:
            raise SandboxError("too_large", f"the original is over the {cap} byte limit")
    return bytes(data)


async def _fail(ctx: JobContext, asset: Asset, code: str, message: str) -> None:
    """Record why there is no preview, commit that, then fail the job for good."""
    has_thumb = await ctx.session.scalar(
        select(StoredObject.id)
        .where(StoredObject.asset_id == asset.id, StoredObject.role == "thumb256")
        .limit(1)
    )
    if has_thumb is None:  # a rerun that fails keeps the derivatives it already has
        asset.preview_status = PREVIEW_STATUS_FAILED
        asset.preview_error = code
    await ctx.session.commit()
    ctx.log.warning("thumbnail failed", extra={"code": code, "detail": message[:200]})
    raise PermanentError(f"{code}: {message}"[:500])


async def _mark_unsupported(ctx: JobContext, asset: Asset, reason: str) -> None:
    asset.preview_status = PREVIEW_STATUS_UNSUPPORTED
    asset.preview_error = reason
    await ctx.session.flush()
    ctx.log.info("no thumbnail for this kind of file yet", extra={"reason": reason})


@register(STAGE_THUMB, version=DERIVE_VERSION, concurrency=2, timeout=300)
async def thumb(ctx: JobContext) -> None:
    if ctx.job.asset_id is None:
        raise PermanentError("thumb job has no asset")
    session = ctx.session
    asset = (
        await session.execute(select(Asset).where(Asset.id == ctx.job.asset_id).with_for_update())
    ).scalar_one_or_none()
    if asset is None:
        raise PermanentError("asset no longer exists")
    payload = ctx.job.payload
    # Videos are the ``video`` stage's (OP-028): poster, thumbnails and proxy come from there.
    # TODO(OP-027): RAW (embedded JPEG, LibRaw).
    if asset.kind == "video" or payload.get("kind") == "video":
        ctx.log.info("video: thumbnails come from the video stage")
        return
    if asset.is_raw or payload.get("raw"):
        return await _mark_unsupported(ctx, asset, "raw")

    original = (
        await session.execute(
            select(StoredObject)
            .where(StoredObject.asset_id == asset.id, StoredObject.role == "original")
            .order_by(StoredObject.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if original is None:
        raise PermanentError("asset has no stored original")

    settings = ctx.settings
    store = EncryptedStore(await ctx.object_store())
    want_preview = settings.previews == "eager" or bool(payload.get("preview"))
    try:
        if original.plaintext_bytes > settings.decode_max_original_bytes:
            raise SandboxError(
                "too_large", f"the original is over the {settings.decode_max_original_bytes} limit"
            )
        data = await _read_original(ctx, store, asset, original)
        limits = SandboxLimits(
            timeout=settings.decode_timeout_seconds,
            memory_bytes=settings.decode_memory_mb * 1024 * 1024,
            max_pixels=settings.decode_max_pixels,
        )
        result = await decode(data, limits, want_preview=want_preview)
    except SandboxError as exc:
        if exc.code == "unavailable":  # libvips is missing here: retry after a fix, do not mark
            raise RuntimeError(f"image decoder unavailable: {exc.message}") from None
        if exc.stderr:
            ctx.log.warning("decoder stderr", extra={"stderr": exc.stderr})
        return await _fail(ctx, asset, exc.code, exc.message)
    derived = result.derived
    if result.network == "none":
        ctx.log.debug("decoder ran without a network namespace")
    del data

    kek = await ctx.keyring.library_kek(SqlKeyRepository(session), asset.library_id)
    new_rows: list[StoredObject] = []
    roles = [(Role.THUMB256, derived.thumb)]
    if derived.preview is not None:
        roles.append((Role.PREVIEW2048, derived.preview))
    try:
        for role, body in roles:
            object_id = uuid7()
            key = derived_key(object_id)
            stored = await store.put(
                key, body, kek=kek, role=role, object_id=object_id, size=len(body)
            )
            new_rows.append(
                StoredObject(
                    id=object_id,
                    library_id=asset.library_id,
                    asset_id=asset.id,
                    role=role.label,
                    key=key,
                    bytes=stored.ciphertext_bytes,
                    crypto_header=stored.header,
                    plaintext_bytes=stored.plaintext_bytes,
                    library_key_version=kek.version,
                )
            )
        old = (
            (
                await session.execute(
                    select(StoredObject).where(
                        StoredObject.asset_id == asset.id,
                        StoredObject.role.in_([r.label for r, _ in roles]),
                    )
                )
            )
            .scalars()
            .all()
        )
        old_keys = [o.key for o in old]
        if old:
            await session.execute(
                delete(StoredObject).where(StoredObject.id.in_([o.id for o in old]))
            )
        session.add_all(new_rows)
        asset.width, asset.height = derived.width, derived.height
        asset.thumbhash = derived.thumbhash
        asset.phash = to_signed64(derived.phash)
        asset.dominant_color = derived.color
        asset.preview_status = PREVIEW_STATUS_READY
        asset.preview_error = None
        await session.commit()  # the database now points at the new set
    except BaseException:
        await session.rollback()
        await _delete_quietly(ctx, store, [r.key for r in new_rows])
        raise
    await _delete_quietly(ctx, store, old_keys)  # after the switch; a failure leaves an orphan
    ctx.log.info(
        "thumbnails made",
        extra={
            "format": derived.format,
            "width": derived.width,
            "height": derived.height,
            "preview": derived.preview is not None,
            "replaced": len(old_keys),
        },
    )


async def _delete_quietly(ctx: JobContext, store: EncryptedStore, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await store.store.delete(keys)
    except Exception:
        ctx.log.warning("could not delete replaced derivatives", extra={"keys": len(keys)})
