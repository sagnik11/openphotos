"""Bucket copies of the wrapped keys (``keys/``) and the instance marker (``meta/instance.json``).

Design 2.2: every wrapped KEK is also stored in the bucket, so the instance can be restored from
the bucket and the kit alone::

    keys/lib/<library_id>/v<version>.<MKID hex>.json
    keys/sys/v<version>.<MKID hex>.json
    {"format": 1, "kind": "library", "instance_id": "…", "owner_id": "…", "version": 1,
     "master_key_id": "3c63b88bbee5fdbc", "wrapped": "<base64 of the 69 bytes>"}

The JSON fields are not trusted: unwrapping binds instance, kind, owner and version into the
AAD, so an envelope that lies about them fails to open. ``meta/instance.json`` holds the
instance id, format version, creation date and MKID; nothing personal.
"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from openphotos.crypto.keks import WRAPPED_KEK_LEN, KekKind
from openphotos.keys.errors import KeyLifecycleError
from openphotos.storage.errors import NotFound, PreconditionFailed
from openphotos.storage.protocol import ObjectStore

KEYS_PREFIX = "keys/"
META_KEY = "meta/instance.json"
ENVELOPE_FORMAT = 1
_MAX_JSON = 16 * 1024
_KIND_NAMES = {KekKind.LIBRARY: "library", KekKind.SYSTEM: "system"}


@dataclass(frozen=True, slots=True)
class Envelope:
    kind: KekKind
    instance_id: uuid.UUID
    owner_id: uuid.UUID
    version: int
    master_key_id: str
    wrapped: bytes = field(repr=False)

    @property
    def key(self) -> str:
        return envelope_key(self.kind, self.owner_id, self.version, self.master_key_id)

    def to_bytes(self) -> bytes:
        body = {
            "format": ENVELOPE_FORMAT,
            "kind": _KIND_NAMES[self.kind],
            "instance_id": str(self.instance_id),
            "owner_id": str(self.owner_id),
            "version": self.version,
            "master_key_id": self.master_key_id,
            "wrapped": base64.b64encode(self.wrapped).decode("ascii"),
        }
        return json.dumps(body, sort_keys=True).encode()

    @classmethod
    def parse(cls, data: bytes, *, where: str) -> "Envelope":
        try:
            if len(data) > _MAX_JSON:
                raise ValueError("too large")
            body = json.loads(data)
            if body["format"] != ENVELOPE_FORMAT:
                raise ValueError("format")
            kind = {v: k for k, v in _KIND_NAMES.items()}[body["kind"]]
            wrapped = base64.b64decode(body["wrapped"], validate=True)
            if len(wrapped) != WRAPPED_KEK_LEN:
                raise ValueError("length")
            version = int(body["version"])
            mkid = str(body["master_key_id"])
            bytes.fromhex(mkid)
            return cls(
                kind,
                uuid.UUID(body["instance_id"]),
                uuid.UUID(body["owner_id"]),
                version,
                mkid,
                wrapped,
            )
        except (ValueError, KeyError, TypeError, binascii.Error):
            raise KeyLifecycleError(
                "envelope_damaged", f"The key envelope {where} in the bucket is not valid."
            ) from None


def envelope_key(kind: KekKind, owner_id: uuid.UUID, version: int, master_key_id: str) -> str:
    if kind is KekKind.LIBRARY:
        return f"keys/lib/{owner_id}/v{version}.{master_key_id}.json"
    return f"keys/sys/v{version}.{master_key_id}.json"


async def read_object(store: ObjectStore, key: str, limit: int = _MAX_JSON) -> bytes | None:
    try:
        source = await store.get(key)
    except NotFound:
        return None
    parts: list[bytes] = []
    total = 0
    async for piece in source:
        total += len(piece)
        if total > limit:
            raise KeyLifecycleError("envelope_damaged", f"{key} in the bucket is too large.")
        parts.append(piece)
    return b"".join(parts)


async def put_envelope(store: ObjectStore, envelope: Envelope) -> bool:
    """Write ``envelope`` once. Returns ``False`` if an identical one was already there.

    A different envelope at the same key means the bucket and the database disagree about a
    wrapped key; that is refused rather than overwritten.
    """
    data = envelope.to_bytes()
    try:
        await store.put(
            envelope.key, data, size=len(data), content_type="application/json", if_absent=True
        )
        return True
    except PreconditionFailed:
        existing = await read_object(store, envelope.key)
        if existing is not None:
            other = Envelope.parse(existing, where=envelope.key)
            if other == envelope:
                return False
        raise KeyLifecycleError(
            "envelope_conflict",
            f"The bucket already holds a different key envelope at {envelope.key}. The bucket and "
            f"the database disagree; refusing to overwrite it.",
        ) from None


async def read_envelope(
    store: ObjectStore, kind: KekKind, owner_id: uuid.UUID, version: int, master_key_id: str
) -> Envelope | None:
    key = envelope_key(kind, owner_id, version, master_key_id)
    data = await read_object(store, key)
    return None if data is None else Envelope.parse(data, where=key)


async def envelope_keys(store: ObjectStore) -> list[str]:
    return [info.key async for info in store.list(KEYS_PREFIX)]


def envelope_mkid(key: str) -> str | None:
    """The MKID part of an envelope key name (``v<n>.<mkid>.json``), if it has that shape."""
    name = key.rsplit("/", 1)[-1]
    parts = name.split(".")
    if len(parts) != 3 or parts[2] != "json" or not parts[0].startswith("v"):
        return None
    return parts[1]


@dataclass(frozen=True, slots=True)
class InstanceMarker:
    instance_id: uuid.UUID
    master_key_id: str
    created_at: str | None = None

    def to_bytes(self) -> bytes:
        body: dict[str, Any] = {
            "format": ENVELOPE_FORMAT,
            "instance_id": str(self.instance_id),
            "master_key_id": self.master_key_id,
            "created_at": self.created_at,
        }
        return json.dumps(body, sort_keys=True).encode()


async def read_marker(store: ObjectStore) -> InstanceMarker | None:
    data = await read_object(store, META_KEY)
    if data is None:
        return None
    try:
        body = json.loads(data)
        return InstanceMarker(
            uuid.UUID(body["instance_id"]), str(body["master_key_id"]), body.get("created_at")
        )
    except (ValueError, KeyError, TypeError):
        raise KeyLifecycleError(
            "bucket_marker_damaged", f"{META_KEY} in the bucket is not valid."
        ) from None


async def write_marker(store: ObjectStore, marker: InstanceMarker) -> None:
    """Create or update the marker. Refuses a bucket that belongs to another instance."""
    existing = await read_marker(store)
    if existing is not None and existing.instance_id != marker.instance_id:
        raise KeyLifecycleError(
            "bucket_instance_mismatch",
            f"The bucket belongs to instance {existing.instance_id}, not {marker.instance_id}. "
            f"Refusing to use it.",
        )
    if existing == marker:
        return
    if existing is not None and existing.created_at and not marker.created_at:
        marker = InstanceMarker(marker.instance_id, marker.master_key_id, existing.created_at)
    data = marker.to_bytes()
    await store.put(META_KEY, data, size=len(data), content_type="application/json")
