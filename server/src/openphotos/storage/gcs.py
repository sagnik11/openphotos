"""Google Cloud Storage ``ObjectStore``.

Built on ``gcloud-aio-storage`` (async, aiohttp, MIT): no thread pool, and the HTTP stack is the
one ``aiobotocore`` already brings. It only talks to the JSON API, which is also what the
``fake-gcs-server`` emulator implements.

Multipart uploads are emulated with *compose*, because GCS has no S3-style multipart in the JSON
API (the XML API has one, but it is not emulated and is a second protocol with its own auth and
quirks):

* ``create_multipart`` writes a small marker object ``<prefix>!mpu/<id>/meta`` holding the content
  type. The upload id embeds a hash of the target key, so an id cannot be used for another key.
* ``upload_part`` writes ``<prefix>!mpu/<id>/p<number>``. Parts can arrive in any order and
  concurrently; re-uploading a number overwrites the object. The part's ETag is the hex MD5 of its
  bytes; ``complete_multipart`` compares it with the MD5 that GCS computed for the stored object.
* ``complete_multipart`` composes the parts into the target, 32 at a time (the compose limit),
  through intermediate composites when there are more than 32 parts, then deletes the temporary
  objects. The target only appears when the last compose succeeds, so readers never see a partial
  object. A composite object may have an unlimited number of components (GCS quotas page).
* The temp area name contains ``!``, which ``validate_key`` rejects, so it cannot collide with a
  user key and ``list`` skips it. Abandoned uploads leave objects behind: add a lifecycle rule that
  deletes objects older than 8 days under ``!mpu/`` (longer than an upload session lives; see
  server/README.md).

Other design notes mirror ``S3Store``: ``retry_async`` is the only retry layer, error messages
carry the operation, HTTP status and GCS error reason only (never the provider's text, URL or
credentials), and credentials are never kept in a repr. ETags are the object generation, which
changes on every content write.
"""

import base64
import builtins
import contextlib
import io
import json
import math
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import aiohttp
import anyio
from gcloud.aio.storage import Blob, Bucket, Storage
from pydantic import SecretStr

from openphotos.storage._common import (
    CHUNK_SIZE,
    check_limit,
    check_part_number,
    check_parts,
    check_size,
    iter_body,
    md5,
    paginate,
)
from openphotos.storage.errors import (
    InvalidRange,
    NotFound,
    NotSupported,
    PermissionDenied,
    PreconditionFailed,
    StorageError,
    StorageUnavailable,
    Throttled,
)
from openphotos.storage.keys import validate_key, validate_prefix
from openphotos.storage.retry import DEFAULT_POLICY, RetryPolicy, retry_async
from openphotos.storage.types import (
    MAX_PARTS,
    MIN_PART_SIZE,
    Body,
    ByteRange,
    ObjectInfo,
    Page,
    PartRef,
)

T = TypeVar("T")

DEFAULT_PART_SIZE = 8 * 1024 * 1024
SINGLE_PUT_MAX = 32 * 1024 * 1024  # larger known-size bodies go through compose
COMPOSE_LIMIT = 32  # source objects per compose request
DELETE_CONCURRENCY = 16
MAX_PRESIGN_TTL_S = 7 * 24 * 3600  # V4 limit
GCS_ROOT = "https://storage.googleapis.com"
# Stored when the caller gives no content type (GCS would otherwise assign application/octet-stream,
# which a caller may also ask for): reads back as None.
NO_CONTENT_TYPE = "binary/octet-stream"
MPU_DIR = "!mpu/"  # "!" is not a valid key character, so no user key can sit here

_UPLOAD_ID = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{16}")
_REASON = re.compile(r'"reason"\s*:\s*"([A-Za-z]{1,40})"')
_THROTTLE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "slowDown"}
_DENIED_REASONS = {"forbidden", "required", "authError", "invalid_grant", "accessNotConfigured"}


def _gcs_reason(exc: aiohttp.ClientResponseError) -> str:
    match = _REASON.search(exc.message or "")
    return match.group(1) if match else ""


def map_gcs_error(exc: BaseException, operation: str) -> StorageError:
    """Translate a gcloud-aio / aiohttp / network failure into a typed ``StorageError``."""
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, aiohttp.ClientResponseError):
        status = exc.status
        reason = _gcs_reason(exc)
        text = f"GCS {operation} failed (HTTP {status}, {reason or 'no error reason'})"
        if status == 429 or reason in _THROTTLE_REASONS:
            return Throttled(text)
        if status == 404:
            if "bucket" in (exc.message or "").lower() and "not exist" in (exc.message or ""):
                return StorageError(f"GCS {operation} failed: the bucket does not exist")
            return NotFound(text)
        if status == 412:
            return PreconditionFailed(text)
        if status == 416:
            return InvalidRange(text)
        if status in (401, 403) or reason in _DENIED_REASONS:
            return PermissionDenied(text)
        if status in (408, 500, 502, 503, 504) or status >= 500:
            return StorageUnavailable(text)
        return StorageError(text)
    if isinstance(exc, FileNotFoundError | PermissionError):
        return PermissionDenied(f"GCS {operation} failed: credentials could not be loaded")
    if isinstance(exc, aiohttp.ClientError | TimeoutError | ConnectionError):
        return StorageUnavailable(f"GCS {operation} failed: {type(exc).__name__}")
    return StorageError(f"GCS {operation} failed: {type(exc).__name__}")


def _utc(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _md5_hex(resource: dict[str, Any], default: str = "") -> str:
    value = resource.get("md5Hash")
    return base64.b64decode(value).hex() if value else default


def _check_credentials_json(text: str) -> None:
    try:
        data = json.loads(text)
    except ValueError:  # the message would quote the document; say nothing about it
        raise ValueError("service account credentials are not valid JSON") from None
    if not isinstance(data, dict) or "type" not in data:
        raise ValueError("service account credentials must be a JSON object with a 'type' field")


@dataclass(frozen=True, slots=True)
class GCSConfig:
    """Connection settings. The inline credentials are a ``SecretStr`` and masked in ``repr``.

    Credentials, in order: ``credentials_json`` (the service-account key document), then
    ``credentials_file`` (a path to it), then Application Default Credentials
    (``GOOGLE_APPLICATION_CREDENTIALS``, ``gcloud auth application-default login``, or the metadata
    server on GCP). ``endpoint_url`` points at an emulator such as fake-gcs-server and turns
    authentication off.
    """

    bucket: str
    prefix: str = ""
    endpoint_url: str | None = None
    credentials_json: SecretStr | None = None
    credentials_file: Path | None = None
    part_size: int = DEFAULT_PART_SIZE
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 30.0

    def __post_init__(self) -> None:
        if not self.bucket:
            raise ValueError("GCS bucket name is required")
        if self.part_size < MIN_PART_SIZE:
            raise ValueError(f"part_size must be at least {MIN_PART_SIZE} bytes")
        if self.credentials_json is not None and self.credentials_file is not None:
            raise ValueError("set the credentials as inline JSON or as a file, not both")
        if self.credentials_json is not None:
            _check_credentials_json(self.credentials_json.get_secret_value())
        if self.endpoint_url is not None:
            parts = urlsplit(self.endpoint_url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("endpoint_url must be an http(s) URL")
            if parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError("endpoint_url must not contain credentials or a query string")
        cleaned = self.prefix.strip("/")
        if cleaned:
            validate_key(cleaned)
            cleaned += "/"
        object.__setattr__(self, "prefix", cleaned)


class GCSStore:
    """``ObjectStore`` on a Google Cloud Storage bucket.

    Call ``aclose()`` (or use ``async with``) to release the HTTP connection pool.
    """

    def __init__(self, config: GCSConfig, *, retry_policy: RetryPolicy = DEFAULT_POLICY) -> None:
        self._config = config
        self._policy = retry_policy
        self._client_obj: Storage | None = None
        self._lock = anyio.Lock()
        self._mpu = config.prefix + MPU_DIR
        self._timeout = aiohttp.ClientTimeout(
            total=None, connect=config.connect_timeout_s, sock_read=config.read_timeout_s
        )

    def __repr__(self) -> str:
        c = self._config
        return (
            f"GCSStore(bucket={c.bucket!r}, prefix={c.prefix!r}, endpoint_url={c.endpoint_url!r})"
        )

    async def __aenter__(self) -> "GCSStore":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        async with self._lock:
            client, self._client_obj = self._client_obj, None
        if client is not None:
            await client.close()

    @property
    def config(self) -> GCSConfig:
        """The connection settings (the inline credentials in it are a ``SecretStr``)."""
        return self._config

    async def bucket_api_get(self, suffix: str = "") -> tuple[dict[str, Any], str | None]:
        """GET ``/storage/v1/b/<bucket><suffix>`` and return ``(json, Date header)``.

        For bucket-level inspection only (metadata, IAM policy). One attempt, no retries; provider
        failures are translated (``PermissionDenied`` for 401/403, and so on).
        """
        client = await self._client()
        url = f"{client._api_root_read}/{self._config.bucket}{suffix}"
        try:
            headers = await client._headers()
            resp = await client.session.get(url, headers=headers, timeout=self._timeout)
            data: dict[str, Any] = await resp.json(content_type=None)
            return data, resp.headers.get("Date")
        except StorageError:
            raise
        except Exception as exc:
            raise map_gcs_error(exc, "bucket inspection") from exc

    # -- plumbing ----------------------------------------------------------------------------

    def _credentials_text(self) -> str | None:
        c = self._config
        if c.credentials_json is not None:
            return c.credentials_json.get_secret_value()
        if c.credentials_file is not None:
            text = c.credentials_file.read_text(encoding="utf-8")
            _check_credentials_json(text)
            return text
        return None

    async def _client(self) -> Any:
        if self._client_obj is not None:
            return self._client_obj
        async with self._lock:
            if self._client_obj is None:
                c = self._config
                try:
                    text = self._credentials_text()
                    # api_root is always passed: otherwise the library reads STORAGE_EMULATOR_HOST
                    # and silently switches authentication off.
                    self._client_obj = Storage(
                        service_file=io.StringIO(text) if text else None,
                        api_root=c.endpoint_url.rstrip("/") if c.endpoint_url else GCS_ROOT,
                        api_is_dev=c.endpoint_url is not None,
                    )
                except ValueError:
                    raise PermissionDenied(
                        "GCS credentials could not be loaded: invalid credentials document"
                    ) from None
                except OSError as exc:
                    raise map_gcs_error(exc, "connect") from None
        return self._client_obj

    def _full(self, key: str) -> str:
        return self._config.prefix + validate_key(key)

    def _strip(self, full_key: str) -> str:
        return full_key.removeprefix(self._config.prefix)

    async def _once(self, operation: str, call: Callable[[Any], Awaitable[T]]) -> T:
        """One attempt, with provider errors translated."""
        client = await self._client()
        try:
            return await call(client)
        except StorageError:
            raise
        except Exception as exc:
            raise map_gcs_error(exc, operation) from exc

    async def _retrying(self, operation: str, call: Callable[[Any], Awaitable[T]]) -> T:
        return await retry_async(lambda: self._once(operation, call), self._policy)

    def _info(self, key: str, resource: dict[str, Any]) -> ObjectInfo:
        content_type = resource.get("contentType")
        if content_type == NO_CONTENT_TYPE:
            content_type = None
        return ObjectInfo(
            key=key,
            size=int(resource["size"]),
            etag=str(resource["generation"]),
            last_modified=_utc(resource["updated"]),
            content_type=content_type,
        )

    async def _metadata(self, full: str) -> dict[str, Any] | None:
        bucket = self._config.bucket

        async def call(client: Any) -> dict[str, Any] | None:
            try:
                return await client.download_metadata(bucket, full, timeout=self._timeout)
            except aiohttp.ClientResponseError as exc:
                if isinstance(map_gcs_error(exc, "head"), NotFound):
                    return None
                raise

        return await self._retrying("head", call)

    async def _insert(
        self,
        full: str,
        data: bytes,
        content_type: str | None,
        if_absent: bool = False,
        operation: str = "put",
    ) -> dict[str, Any]:
        async def call(client: Any) -> dict[str, Any]:
            return await client.upload(
                self._config.bucket,
                full,
                data,
                content_type=content_type or NO_CONTENT_TYPE,
                parameters={"ifGenerationMatch": "0"} if if_absent else {},
                force_resumable_upload=False,
                timeout=self._timeout,
            )

        return await self._retrying(operation, call)

    # -- put and get -------------------------------------------------------------------------

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        full = self._full(key)
        if isinstance(body, bytes | bytearray | memoryview):
            data = bytes(body)
            check_size(size, len(data))
            if len(data) <= SINGLE_PUT_MAX:
                return await self._put_single(key, full, data, content_type, if_absent)
            return await self._put_stream(key, iter_body(data), size, content_type, if_absent)
        return await self._put_stream(key, iter_body(body), size, content_type, if_absent)

    async def _put_single(
        self, key: str, full: str, data: bytes, content_type: str | None, if_absent: bool
    ) -> ObjectInfo:
        resource = await self._insert(full, data, content_type, if_absent)
        return self._info(key, resource)

    def _part_size_for(self, size: int | None) -> int:
        part = self._config.part_size
        if size is not None:  # keep very large objects within 10,000 parts
            part = max(part, math.ceil(size / MAX_PARTS))
        return part

    async def _put_stream(
        self,
        key: str,
        chunks: AsyncIterator[bytes],
        size: int | None,
        content_type: str | None,
        if_absent: bool,
    ) -> ObjectInfo:
        """Buffer up to one part. Short streams become a single insert; others use compose."""
        full = self._full(key)
        part_size = self._part_size_for(size)
        buffer = bytearray()
        total = 0
        upload_id: str | None = None
        refs: list[PartRef] = []

        async def flush(final: bool) -> None:
            nonlocal upload_id, buffer
            while len(buffer) >= part_size or (final and buffer):
                data, buffer = bytes(buffer[:part_size]), buffer[part_size:]
                if upload_id is None:
                    upload_id = await self.create_multipart(key, content_type=content_type)
                refs.append(await self.upload_part(key, upload_id, len(refs) + 1, data))

        try:
            async for chunk in chunks:
                total += len(chunk)
                if size is not None and total > size:
                    check_size(size, total)  # raises SizeMismatch before storing anything
                buffer += chunk
                if len(buffer) >= part_size:
                    await flush(final=False)
            check_size(size, total)
            if upload_id is None:
                return await self._put_single(key, full, bytes(buffer), content_type, if_absent)
            await flush(final=True)
            return await self._complete(key, upload_id, refs, if_absent)
        except BaseException:
            if upload_id is not None:
                with anyio.CancelScope(shield=True):
                    await self._abort_quietly(key, upload_id)
            raise

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        full = self._full(key)
        headers: dict[str, str] = {}
        if byte_range is not None:
            end = "" if byte_range.end is None else str(byte_range.end)
            headers["Range"] = f"bytes={byte_range.start}-{end}"

        async def call(client: Any) -> Any:
            return await client.download_stream(
                self._config.bucket, full, headers=dict(headers), timeout=self._timeout
            )

        response = await self._retrying("get", call)
        return self._stream(response)

    async def _stream(self, response: Any) -> AsyncIterator[bytes]:
        try:
            async with response:
                while chunk := await response.read(CHUNK_SIZE):
                    yield chunk
        except StorageError:
            raise
        except Exception as exc:
            raise map_gcs_error(exc, "get (stream)") from exc

    async def head(self, key: str) -> ObjectInfo | None:
        resource = await self._metadata(self._full(key))
        return None if resource is None else self._info(key, resource)

    async def exists(self, key: str) -> bool:
        return await self.head(key) is not None

    async def delete(self, keys: Sequence[str]) -> None:
        fulls = list(dict.fromkeys(self._full(k) for k in keys))  # validate all, dedupe
        await self._delete_names(fulls)

    async def _delete_names(self, names: Sequence[str]) -> None:
        """Delete full object names; missing ones are ignored. The JSON API has no batch delete."""

        async def delete_one(name: str) -> None:
            async def call(client: Any) -> None:
                try:
                    await client.delete(self._config.bucket, name, timeout=self._timeout)
                except aiohttp.ClientResponseError as exc:
                    if not isinstance(map_gcs_error(exc, "delete"), NotFound):
                        raise

            await self._retrying("delete", call)

        await self._gather([lambda n=n: delete_one(n) for n in names])

    @staticmethod
    async def _gather(jobs: Sequence[Callable[[], Awaitable[None]]]) -> None:
        """Run jobs with bounded concurrency; raise the first storage error after all finish."""
        errors: list[StorageError] = []
        limiter = anyio.Semaphore(DELETE_CONCURRENCY)

        async def run(job: Callable[[], Awaitable[None]]) -> None:
            async with limiter:
                try:
                    await job()
                except StorageError as exc:
                    errors.append(exc)

        async with anyio.create_task_group() as tg:
            for job in jobs:
                tg.start_soon(run, job)
        if errors:
            raise errors[0]

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        source, target = self._full(src), self._full(dst)

        async def call(client: Any) -> dict[str, Any]:
            return await client.copy(
                self._config.bucket,
                source,
                self._config.bucket,
                new_name=target,
                timeout=self._timeout,
            )

        data = await self._retrying("copy", call)
        resource = data.get("resource")
        if not isinstance(resource, dict):
            raise StorageError("GCS copy failed: unexpected response")
        return self._info(dst, resource)

    # -- listing -----------------------------------------------------------------------------

    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        validate_prefix(prefix)
        check_limit(page_size)
        return paginate(self.list_page, prefix, page_size)

    async def _list_raw(self, params: dict[str, str]) -> dict[str, Any]:
        async def call(client: Any) -> dict[str, Any]:
            return await client.list_objects(
                self._config.bucket, params=dict(params), timeout=self._timeout
            )

        return await self._retrying("list", call)

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        """The cursor is the last key of the previous page; GCS page tokens are not exposed.

        Fetching ``limit + 1`` entries tells us whether more exist, so a page that ends exactly
        at the last object has no cursor.
        """
        validate_prefix(prefix)
        check_limit(limit)
        start = self._config.prefix + prefix
        after = self._config.prefix + cursor if cursor else None
        items: list[ObjectInfo] = []
        token: str | None = None
        while len(items) <= limit:
            params = {
                "prefix": start,
                "maxResults": str(min(limit + 2, 1000)),
                "fields": "items(name,size,generation,updated,contentType),nextPageToken",
            }
            if after is not None:
                params["startOffset"] = after  # inclusive, so the cursor itself is skipped below
            if token:
                params["pageToken"] = token
            data = await self._list_raw(params)
            for entry in data.get("items") or []:
                name = entry["name"]
                if after is not None and name <= after:
                    continue
                key = self._strip(name)
                try:
                    validate_key(key)
                except StorageError:
                    continue  # temp multipart area, console "folder" marker, odd name: not ours
                items.append(self._info(key, entry))
            token = data.get("nextPageToken")
            if not token:
                break
        if len(items) > limit:
            items = items[:limit]
            return Page(items, items[-1].key)
        return Page(items, None)

    # -- multipart (compose-based) -----------------------------------------------------------

    def _upload_tag(self, full: str) -> str:
        return sha256(full.encode()).hexdigest()[:16]

    def _upload_dir(self, upload_id: str) -> str:
        return f"{self._mpu}{upload_id}/"

    def _valid_upload(self, full: str, upload_id: str) -> bool:
        """True when the id has the shape we issue and was issued for this key."""
        return bool(
            _UPLOAD_ID.fullmatch(upload_id) and upload_id.endswith("." + self._upload_tag(full))
        )

    async def _marker(self, full: str, upload_id: str) -> dict[str, Any]:
        """The upload's marker content; ``NotFound`` for an unknown, finished or foreign upload."""
        if not self._valid_upload(full, upload_id):
            raise NotFound("GCS multipart upload does not exist")
        name = self._upload_dir(upload_id) + "meta"

        async def call(client: Any) -> bytes:
            return await client.download(self._config.bucket, name, timeout=self._timeout)

        try:
            raw = await self._retrying("multipart marker", call)
        except NotFound:
            raise NotFound("GCS multipart upload does not exist") from None
        try:
            marker = json.loads(raw)
        except ValueError:
            raise NotFound("GCS multipart upload does not exist") from None
        return marker if isinstance(marker, dict) else {}

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        full = self._full(key)
        upload_id = f"{uuid.uuid4().hex}.{self._upload_tag(full)}"
        marker = json.dumps({"content_type": content_type}).encode()
        await self._insert(
            self._upload_dir(upload_id) + "meta",
            marker,
            "application/json",
            operation="create_multipart",
        )
        return upload_id

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        full = self._full(key)
        check_part_number(part_number)
        await self._marker(full, upload_id)
        data = bytes(body)
        digest = md5()
        digest.update(data)
        await self._insert(
            f"{self._upload_dir(upload_id)}p{part_number:05d}",
            data,
            None,
            operation="upload_part",
        )
        return PartRef(part_number, digest.hexdigest())

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        return await self._complete(key, upload_id, parts, False)

    async def _list_upload(self, upload_id: str) -> "builtins.list[dict[str, Any]]":
        """Every temporary object of one upload."""
        found: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            params = {
                "prefix": self._upload_dir(upload_id),
                "maxResults": "1000",
                "fields": "items(name,md5Hash),nextPageToken",
            }
            if token:
                params["pageToken"] = token
            data = await self._list_raw(params)
            found.extend(data.get("items") or [])
            token = data.get("nextPageToken")
            if not token:
                return found

    async def _complete(
        self, key: str, upload_id: str, parts: Sequence[PartRef], if_absent: bool
    ) -> ObjectInfo:
        full = self._full(key)
        marker = await self._marker(full, upload_id)
        directory = self._upload_dir(upload_id)
        stored: dict[int, tuple[str, str]] = {}
        for entry in await self._list_upload(upload_id):
            leaf = entry["name"].removeprefix(directory)
            if re.fullmatch(r"p\d{5}", leaf):
                stored[int(leaf[1:])] = (entry["name"], _md5_hex(entry))
        check_parts(parts, {n: etag for n, (_, etag) in stored.items()})
        content_type = marker.get("content_type")
        if not isinstance(content_type, str):
            content_type = None

        names = [stored[p.part_number][0] for p in parts]
        level = 0
        while len(names) > COMPOSE_LIMIT:  # fold 32 at a time until one compose is enough
            names = [
                await self._compose(
                    f"{directory}c{level}-{i // COMPOSE_LIMIT:05d}",
                    names[i : i + COMPOSE_LIMIT],
                    None,
                    False,
                )
                for i in range(0, len(names), COMPOSE_LIMIT)
            ]
            level += 1
        final = await self._compose_resource(full, names, content_type, if_absent)
        with anyio.CancelScope(shield=True):
            await self._abort_quietly(key, upload_id)
        return self._info(key, final)

    async def _compose(
        self, name: str, sources: Sequence[str], content_type: str | None, if_absent: bool
    ) -> str:
        await self._compose_resource(name, sources, content_type, if_absent)
        return name

    async def _compose_resource(
        self, name: str, sources: Sequence[str], content_type: str | None, if_absent: bool
    ) -> dict[str, Any]:
        async def call(client: Any) -> dict[str, Any]:
            return await client.compose(
                self._config.bucket,
                name,
                sources,
                content_type=content_type or NO_CONTENT_TYPE,
                params={"ifGenerationMatch": "0"} if if_absent else {},
                timeout=self._timeout,
            )

        return await self._retrying("compose", call)

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        full = self._full(key)
        if not self._valid_upload(full, upload_id):
            return  # malformed or foreign ids: nothing of ours to remove
        await self._abort(upload_id)

    async def _abort(self, upload_id: str) -> None:
        names = [entry["name"] for entry in await self._list_upload(upload_id)]
        marker = self._upload_dir(upload_id) + "meta"
        # The marker goes last so that a failed clean-up can be retried.
        await self._delete_names([n for n in names if n != marker])
        await self._delete_names([marker])

    async def _abort_quietly(self, key: str, upload_id: str) -> None:
        # The original failure is the one to report; a lifecycle rule cleans up leftovers.
        with contextlib.suppress(StorageError):
            await self._abort(upload_id)

    # -- presigned URLs ----------------------------------------------------------------------

    async def presign_get(self, key: str, ttl_s: int) -> str:
        return await self._presign("GET", key, ttl_s, None)

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        # The signed header value is lower-cased by the library, so sign the lower-cased type;
        # the uploader must send exactly that Content-Type.
        return await self._presign(
            "PUT", key, ttl_s, content_type.lower() if content_type else None
        )

    async def _presign(self, method: str, key: str, ttl_s: int, content_type: str | None) -> str:
        full = self._full(key)
        if not 1 <= ttl_s <= MAX_PRESIGN_TTL_S:
            raise ValueError(f"ttl_s must be between 1 and {MAX_PRESIGN_TTL_S}")
        if self._config.endpoint_url is not None:
            raise NotSupported("GCS presigned URLs are not available on an emulator endpoint")
        client = await self._client()
        data = client.token.service_data
        if not (data.get("client_email") and data.get("private_key")):
            raise NotSupported(
                "GCS presigned URLs need a service-account key; "
                "these credentials cannot sign locally"
            )
        blob = Blob(Bucket(client, self._config.bucket), full, {"size": 0})
        headers = {"Content-Type": content_type} if content_type else None
        try:
            return await blob.get_signed_url(ttl_s, headers=headers, http_method=method)
        except Exception as exc:
            raise map_gcs_error(exc, "presign") from None
