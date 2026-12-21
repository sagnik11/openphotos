"""``/api/assets/{id}``: decrypting media delivery (OP-029).

Routes (the client contract and header rules are in server/README.md, "Media delivery"):

* ``GET|HEAD /api/assets/{id}/{variant}``: ``original``, ``thumb``, ``preview``, ``poster`` or
  ``video``, as decrypted bytes with Range, ETag and cache headers (``openphotos.media.delivery``).
  The variant-to-role mapping is ``openphotos.media.delivery.VARIANTS``.
* ``GET /api/assets/{id}``: the asset's basic facts and which variants exist, with their ETag,
  size and type. There is no list endpoint yet (OP-030); a grid asks for the files it needs.

Every route needs a signed-in user (``current_user_id``, shared with the upload routes: it also
makes sure the library exists) and finished key setup. An asset that does not exist, is not the
user's, or has no such variant answers 404 with the same body.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store, require_keys_ready
from openphotos.api.schemas import ApiModel
from openphotos.api.uploads import UserId
from openphotos.auth.deps import Db
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import access
from openphotos.media.delivery import VARIANTS, Target, deliver, etag_of
from openphotos.storage.protocol import ObjectStore

router = APIRouter(
    prefix="/assets",
    tags=["media"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 404, 409),
)


def _not_found() -> Exception:
    return api_error(404, "not_found", "No such file.")


def _asset_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise _not_found() from None


async def _store(request: Request) -> ObjectStore:
    store = await get_store(request)
    if store is None:
        raise api_error(
            503,
            "storage_unavailable",
            "No storage bucket is connected.",
            headers={"Retry-After": "30"},
        )
    return store


@router.api_route(
    "/{asset_id}/{variant}",
    methods=["GET", "HEAD"],
    response_class=Response,
    responses={
        200: {"description": "The decrypted file", "content": {"*/*": {}}},
        206: {"description": "Part of the file (Range)"},
        304: {"description": "Not modified (If-None-Match)"},
        412: {"description": "If-Match failed"},
        416: {"description": "Range outside the file; Content-Range: bytes */size"},
    },
)
async def get_media(
    request: Request,
    asset_id: str,
    variant: str,
    user_id: UserId,
    db: Db,
    download: Annotated[bool, Query(description="Send as an attachment (1 or true)")] = False,
    v: Annotated[
        str | None,
        Query(
            max_length=128,
            description="The variant's `version` from the asset detail. A derivative at its "
            "current version is cached as immutable.",
        ),
    ] = None,
) -> Response:
    spec = VARIANTS.get(variant)
    if spec is None:
        raise _not_found()
    asset = await access.readable_asset(db, user_id, _asset_id(asset_id))
    if asset is None:
        raise _not_found()
    stored = (await access.stored_objects_of(db, asset)).get(spec.role)
    if stored is None:
        raise _not_found()  # not made yet (or not for this kind of file)
    target = Target(
        asset_id=asset.id,
        library_id=asset.library_id,
        object_id=stored.id,
        key=stored.key,
        role=stored.role,
        header=bytes(stored.crypto_header),
        plaintext_bytes=stored.plaintext_bytes,
        key_version=stored.library_key_version,
        variant=spec,
        mime=asset.mime,
        file_name=asset.file_name,
    )
    try:
        kek = await request.app.state.keyring.library_kek(
            SqlKeyRepository(db), target.library_id, target.key_version
        )
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    # Release the connection before streaming: a video can take minutes.
    await db.rollback()
    estore = EncryptedStore(await _store(request))
    return await deliver(request, target, estore, kek, download=download, requested_version=v)


class VariantOut(ApiModel):
    etag: str
    size: int
    mime: str
    version: str


class AssetOut(ApiModel):
    id: uuid.UUID
    file_name: str
    mime: str
    kind: str
    is_raw: bool
    bytes: int
    width: int | None
    height: int | None
    duration_ms: int | None
    preview_status: str | None
    preview_error: str | None
    variants: dict[str, VariantOut]


@router.get("/{asset_id}", response_model=AssetOut)
async def asset_detail(asset_id: str, user_id: UserId, db: Db) -> AssetOut:
    asset = await access.readable_asset(db, user_id, _asset_id(asset_id))
    if asset is None:
        raise _not_found()
    stored = await access.stored_objects_of(db, asset)
    variants = {
        spec.name: VariantOut(
            etag=etag_of(row.id, row.library_key_version),
            size=row.plaintext_bytes,
            mime=spec.mime or asset.mime,
            version=etag_of(row.id, row.library_key_version).strip('"'),
        )
        for spec in VARIANTS.values()
        if (row := stored.get(spec.role)) is not None
    }
    return _asset_out(asset, variants)


def _asset_out(asset: Asset, variants: dict[str, VariantOut]) -> AssetOut:
    return AssetOut(
        id=asset.id,
        file_name=asset.file_name,
        mime=asset.mime,
        kind=asset.kind,
        is_raw=asset.is_raw,
        bytes=asset.bytes,
        width=asset.width,
        height=asset.height,
        duration_ms=asset.duration_ms,
        preview_status=asset.preview_status,
        preview_error=asset.preview_error,
        variants=variants,
    )
