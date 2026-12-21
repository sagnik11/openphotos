"""S3-compatible ``ObjectStore`` (AWS S3, SeaweedFS, MinIO, Cloudflare R2, Backblaze B2, ...).

Built on ``aiobotocore`` (the async botocore that ``aioboto3`` is itself a thin layer over). We
need the low-level client only: multipart control, per-part retries and bounded memory are done
here, so aioboto3's resource API and managed-transfer helpers would add dependencies and no value.

Design notes:

* botocore's own retries are switched off (one attempt); ``retry_async`` is the only retry layer,
  so a call is never retried multiplicatively. Streaming puts cannot be replayed, so they retry
  per multipart part.
* Every provider failure is translated by ``map_s3_error``. Messages carry the operation, HTTP
  status and S3 error code only: never the provider's message text, request URL or credentials.
* Credentials are ``SecretStr`` and are not kept on the store or in its repr.
"""

import contextlib
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import aiohttp
import anyio
from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    PartialCredentialsError,
)
from pydantic import SecretStr

from openphotos.storage._common import (
    CHUNK_SIZE,
    check_limit,
    check_part_number,
    check_size,
    iter_body,
    paginate,
)
from openphotos.storage.errors import (
    InvalidPart,
    InvalidRange,
    NotFound,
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

ChecksumMode = Literal["when_supported", "when_required"]

#: Cloudflare R2's S3 API host names: ``<account_id>.r2.cloudflarestorage.com`` and the
#: jurisdiction variants (``<account_id>.eu.r2.cloudflarestorage.com``, ``...fedramp.r2...``).
R2_HOST_SUFFIX = ".r2.cloudflarestorage.com"


def is_r2_endpoint(endpoint_url: str | None) -> bool:
    """Whether ``endpoint_url`` is a Cloudflare R2 S3 API endpoint (by host name)."""
    if not endpoint_url:
        return False
    host = (urlsplit(endpoint_url).hostname or "").rstrip(".").lower()
    return host.endswith(R2_HOST_SUFFIX)


def resolve_checksum_mode(endpoint_url: str | None, mode: ChecksumMode | None) -> ChecksumMode:
    """The checksum mode to use. An explicit ``mode`` always wins. Unset, R2 endpoints get
    ``when_required`` and everything else the SDK default ``when_supported``.

    Why R2: since botocore 1.36 the SDK adds CRC checksums (``x-amz-checksum-*`` and
    ``x-amz-sdk-checksum-algorithm`` headers) to uploads by default, and R2 has rejected them
    (``NotImplemented`` or ``InvalidRequest`` errors). ``when_required`` sends a checksum only
    where the S3 API demands one, as SDKs did before 1.36. Integrity does not depend on these
    checksums: originals and derivatives are AEAD-encrypted and authenticated when read back.
    """
    if mode is not None:
        return mode
    return "when_required" if is_r2_endpoint(endpoint_url) else "when_supported"


DEFAULT_PART_SIZE = 8 * 1024 * 1024
DELETE_BATCH = 1000  # S3 DeleteObjects limit
MAX_PRESIGN_TTL_S = 7 * 24 * 3600  # SigV4 limit

_THROTTLE_CODES = {
    "SlowDown",
    "Throttling",
    "ThrottlingException",
    "ThrottledException",
    "RequestLimitExceeded",
    "TooManyRequestsException",
    "TooManyRequests",
    "RequestThrottled",
    "BandwidthLimitExceeded",
}
_UNAVAILABLE_CODES = {
    "InternalError",
    "ServiceUnavailable",
    "RequestTimeout",
    "RequestTimeoutException",
    "ServerBusy",
    "OperationAborted",
}
_DENIED_CODES = {
    "AccessDenied",
    "AllAccessDisabled",
    "InvalidAccessKeyId",
    "SignatureDoesNotMatch",
    "ExpiredToken",
    "InvalidToken",
    "TokenRefreshRequired",
    "RequestTimeTooSkewed",
    "AccountProblem",
    "InvalidSecurity",
    "AuthorizationHeaderMalformed",
    "Forbidden",
    "Unauthorized",
}
_NOT_FOUND_CODES = {"NoSuchKey", "NoSuchUpload", "NotFound", "404"}
_PRECONDITION_CODES = {"PreconditionFailed", "ConditionalRequestConflict"}
_INVALID_PART_CODES = {"InvalidPart", "InvalidPartOrder", "EntityTooSmall"}
_RANGE_CODES = {"InvalidRange", "416", "RequestedRangeNotSatisfiable"}


def map_s3_error(exc: BaseException, operation: str) -> StorageError:
    """Translate a botocore / aiobotocore / network failure into a typed ``StorageError``."""
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = str(error.get("Code", ""))
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) or 0)
        text = f"S3 {operation} failed (HTTP {status}, {code or 'no error code'})"
        if code in _THROTTLE_CODES or status == 429:
            return Throttled(text)
        if code in _NOT_FOUND_CODES:
            return NotFound(text)
        if code == "NoSuchBucket":
            return StorageError(f"S3 {operation} failed: the bucket does not exist ({code})")
        if code in _PRECONDITION_CODES or status == 412:
            return PreconditionFailed(text)
        if code in _RANGE_CODES or status == 416:
            return InvalidRange(text)
        if code in _INVALID_PART_CODES:
            return InvalidPart(text)
        if code in _DENIED_CODES or status in (401, 403):
            return PermissionDenied(text)
        if code in _UNAVAILABLE_CODES or status >= 500:
            if code == "SlowDown":
                return Throttled(text)
            return StorageUnavailable(text)
        if status == 404:
            return NotFound(text)
        return StorageError(text)
    if isinstance(exc, NoCredentialsError | PartialCredentialsError):
        return PermissionDenied(f"S3 {operation} failed: no usable credentials are configured")
    if isinstance(exc, BotoCoreError | aiohttp.ClientError | TimeoutError | ConnectionError):
        return StorageUnavailable(f"S3 {operation} failed: {type(exc).__name__}")
    return StorageError(f"S3 {operation} failed: {type(exc).__name__}")


def _strip_etag(etag: str | None) -> str:
    return (etag or "").strip('"').removeprefix("W/").strip('"')


def _quote_etag(etag: str) -> str:
    return f'"{etag}"'


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class S3Config:
    """Connection settings. Secrets are ``SecretStr`` and masked in ``repr``."""

    bucket: str
    prefix: str = ""
    endpoint_url: str | None = None
    region: str | None = None
    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None
    path_style: bool = False
    #: "when_supported" is the AWS SDK default. "when_required" stops botocore (>= 1.36) adding CRC
    #: checksums to requests and validating them on responses, which some S3-compatible providers
    #: reject (Cloudflare R2, Backblaze B2, older MinIO). verify per provider, see server/README.md.
    #: ``None`` (unset) picks per endpoint (``resolve_checksum_mode``): ``when_required`` for R2,
    #: ``when_supported`` otherwise. After construction it always holds the resolved mode.
    checksum_mode: ChecksumMode | None = None
    part_size: int = DEFAULT_PART_SIZE
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 30.0
    max_connections: int = 32
    extra: dict[str, Any] = field(default_factory=dict[str, Any], repr=False)

    def __post_init__(self) -> None:
        if not self.bucket:
            raise ValueError("S3 bucket name is required")
        if self.part_size < MIN_PART_SIZE:
            raise ValueError(f"part_size must be at least {MIN_PART_SIZE} bytes")
        if (self.access_key_id is None) != (self.secret_access_key is None):
            raise ValueError("set both the access key id and the secret access key, or neither")
        if self.endpoint_url is not None:
            parts = urlsplit(self.endpoint_url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("endpoint_url must be an http(s) URL")
            if parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError("endpoint_url must not contain credentials or a query string")
        object.__setattr__(
            self, "checksum_mode", resolve_checksum_mode(self.endpoint_url, self.checksum_mode)
        )
        # The key prefix is stored normalised: "" or "a/b/" (validated like a key prefix).
        cleaned = self.prefix.strip("/")
        if cleaned:
            validate_key(cleaned)
            cleaned += "/"
        object.__setattr__(self, "prefix", cleaned)


class S3Store:
    """``ObjectStore`` on any S3-compatible bucket.

    Call ``aclose()`` (or use ``async with``) to release the HTTP connection pool.
    """

    def __init__(self, config: S3Config, *, retry_policy: RetryPolicy = DEFAULT_POLICY) -> None:
        self._config = config
        self._policy = retry_policy
        self._stack: AsyncExitStack | None = None
        self._client_obj: Any = None
        self._lock = anyio.Lock()

    def __repr__(self) -> str:
        c = self._config
        return (
            f"S3Store(bucket={c.bucket!r}, prefix={c.prefix!r}, endpoint_url={c.endpoint_url!r}, "
            f"region={c.region!r})"
        )

    async def __aenter__(self) -> "S3Store":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        async with self._lock:
            stack, self._stack, self._client_obj = self._stack, None, None
        if stack is not None:
            await stack.aclose()

    @property
    def config(self) -> S3Config:
        """The connection settings (the credentials in it are ``SecretStr``)."""
        return self._config

    async def raw_client(self) -> Any:
        """The underlying aiobotocore client, for bucket-level inspection only.

        Calls made on it bypass the retry layer and the error translation; the bucket checks in
        ``openphotos.storage.checks`` handle both themselves. Do not use it for object access.
        """
        return await self._client()

    # -- plumbing ----------------------------------------------------------------------------

    async def _client(self) -> Any:
        if self._client_obj is not None:
            return self._client_obj
        async with self._lock:
            if self._client_obj is None:
                c = self._config
                config = AioConfig(
                    signature_version="s3v4",
                    s3={"addressing_style": "path" if c.path_style else "auto"},
                    retries={"max_attempts": 1, "mode": "standard"},
                    connect_timeout=c.connect_timeout_s,
                    read_timeout=c.read_timeout_s,
                    max_pool_connections=c.max_connections,
                    request_checksum_calculation=c.checksum_mode,
                    response_checksum_validation=c.checksum_mode,
                )
                stack = AsyncExitStack()
                client = await stack.enter_async_context(
                    get_session().create_client(
                        "s3",
                        region_name=c.region,
                        endpoint_url=c.endpoint_url,
                        aws_access_key_id=(
                            c.access_key_id.get_secret_value() if c.access_key_id else None
                        ),
                        aws_secret_access_key=(
                            c.secret_access_key.get_secret_value() if c.secret_access_key else None
                        ),
                        config=config,
                    )
                )
                self._stack, self._client_obj = stack, client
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
            raise map_s3_error(exc, operation) from exc

    async def _retrying(self, operation: str, call: Callable[[Any], Awaitable[T]]) -> T:
        return await retry_async(lambda: self._once(operation, call), self._policy)

    def _info(
        self, key: str, head: dict[str, Any], *, etag: str | None = None, size: int | None = None
    ) -> ObjectInfo:
        content_type = head.get("ContentType")
        if content_type == "binary/octet-stream":  # S3's default for objects stored without one
            content_type = None
        return ObjectInfo(
            key=key,
            size=head["ContentLength"] if size is None else size,
            etag=etag if etag is not None else _strip_etag(head.get("ETag")),
            last_modified=_utc(head["LastModified"]),
            content_type=content_type,
        )

    async def _head_raw(self, full_key: str) -> dict[str, Any] | None:
        async def call(client: Any) -> dict[str, Any] | None:
            try:
                return await client.head_object(Bucket=self._config.bucket, Key=full_key)
            except ClientError as exc:
                if isinstance(map_s3_error(exc, "head"), NotFound):
                    return None
                raise

        return await self._retrying("head", call)

    async def _info_after_write(
        self, key: str, etag: str, size: int, content_type: str | None
    ) -> ObjectInfo:
        head = await self._head_raw(self._full(key))
        if head is None:  # deleted by someone else between our write and the lookup
            raise NotFound("S3 object vanished right after it was written")
        info = self._info(key, head, etag=etag, size=size)
        return ObjectInfo(info.key, info.size, info.etag, info.last_modified, content_type)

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
            if len(data) <= self._part_size_for(size):
                return await self._put_single(key, full, data, content_type, if_absent)
            return await self._put_multipart(
                key, full, iter_body(data), size, content_type, if_absent
            )
        return await self._put_multipart(key, full, iter_body(body), size, content_type, if_absent)

    def _part_size_for(self, size: int | None) -> int:
        part = self._config.part_size
        if size is not None:  # keep very large objects within 10,000 parts
            part = max(part, math.ceil(size / MAX_PARTS))
        return part

    async def _put_single(
        self, key: str, full: str, data: bytes, content_type: str | None, if_absent: bool
    ) -> ObjectInfo:
        async def call(client: Any) -> dict[str, Any]:
            args: dict[str, Any] = {
                "Bucket": self._config.bucket,
                "Key": full,
                "Body": data,
                "ContentLength": len(data),
            }
            if content_type:
                args["ContentType"] = content_type
            if if_absent:
                args["IfNoneMatch"] = "*"
            return await client.put_object(**args)

        response = await self._retrying("put", call)
        return await self._info_after_write(
            key, _strip_etag(response.get("ETag")), len(data), content_type
        )

    async def _put_multipart(
        self,
        key: str,
        full: str,
        chunks: AsyncIterator[bytes],
        size: int | None,
        content_type: str | None,
        if_absent: bool,
    ) -> ObjectInfo:
        """Buffer up to one part. Short streams become a single PUT; others go multipart."""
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
            return await self._complete(key, upload_id, refs, if_absent, total, content_type)
        except BaseException:
            if upload_id is not None:
                with anyio.CancelScope(shield=True):
                    await self._abort_quietly(key, upload_id)
            raise

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        full = self._full(key)
        args: dict[str, Any] = {"Bucket": self._config.bucket, "Key": full}
        if byte_range is not None:
            end = "" if byte_range.end is None else str(byte_range.end)
            args["Range"] = f"bytes={byte_range.start}-{end}"

        async def call(client: Any) -> dict[str, Any]:
            return await client.get_object(**args)

        response = await self._retrying("get", call)
        return self._stream(response["Body"])

    async def _stream(self, body: Any) -> AsyncIterator[bytes]:
        try:
            async with body:
                async for chunk in body.iter_chunks(CHUNK_SIZE):
                    if chunk:
                        yield chunk
        except StorageError:
            raise
        except Exception as exc:
            raise map_s3_error(exc, "get (stream)") from exc

    async def head(self, key: str) -> ObjectInfo | None:
        head = await self._head_raw(self._full(key))
        return None if head is None else self._info(key, head)

    async def exists(self, key: str) -> bool:
        return await self.head(key) is not None

    async def delete(self, keys: Sequence[str]) -> None:
        fulls = list(dict.fromkeys(self._full(k) for k in keys))  # validate all, dedupe
        for start in range(0, len(fulls), DELETE_BATCH):
            batch = fulls[start : start + DELETE_BATCH]

            async def call(client: Any, batch: list[str] = batch) -> None:
                response = await client.delete_objects(
                    Bucket=self._config.bucket,
                    Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
                )
                errors = response.get("Errors") or []
                if errors:
                    code = str(errors[0].get("Code", ""))
                    fake = ClientError({"Error": {"Code": code}}, "DeleteObjects")
                    raise map_s3_error(fake, "delete")

            await self._retrying("delete", call)

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        source, target = self._full(src), self._full(dst)

        async def call(client: Any) -> dict[str, Any]:
            return await client.copy_object(
                Bucket=self._config.bucket,
                Key=target,
                CopySource={"Bucket": self._config.bucket, "Key": source},
                MetadataDirective="COPY",
            )

        await self._retrying("copy", call)
        head = await self._head_raw(target)
        if head is None:
            raise NotFound("S3 copy destination vanished right after it was written")
        return self._info(dst, head)

    # -- listing -----------------------------------------------------------------------------

    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        validate_prefix(prefix)
        check_limit(page_size)
        return paginate(self.list_page, prefix, page_size)

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        validate_prefix(prefix)
        check_limit(limit)
        args: dict[str, Any] = {
            "Bucket": self._config.bucket,
            "Prefix": self._config.prefix + prefix,
            "MaxKeys": min(limit, 1000),
        }
        if cursor:
            args["ContinuationToken"] = cursor

        async def call(client: Any) -> dict[str, Any]:
            return await client.list_objects_v2(**args)

        response = await self._retrying("list", call)
        items: list[ObjectInfo] = []
        for entry in response.get("Contents") or []:
            key = self._strip(entry["Key"])
            try:
                validate_key(key)
            except StorageError:
                continue  # foreign object (console "folder" marker, odd name): not ours
            items.append(
                ObjectInfo(
                    key=key,
                    size=entry["Size"],
                    etag=_strip_etag(entry.get("ETag")),
                    last_modified=_utc(entry["LastModified"]),
                    content_type=None,
                )
            )
        token = response.get("NextContinuationToken") if response.get("IsTruncated") else None
        return Page(items, token or None)

    # -- multipart ---------------------------------------------------------------------------

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        full = self._full(key)

        async def call(client: Any) -> dict[str, Any]:
            args: dict[str, Any] = {"Bucket": self._config.bucket, "Key": full}
            if content_type:
                args["ContentType"] = content_type
            return await client.create_multipart_upload(**args)

        response = await self._retrying("create_multipart", call)
        return str(response["UploadId"])

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        full = self._full(key)
        check_part_number(part_number)
        data = bytes(body)

        async def call(client: Any) -> dict[str, Any]:
            return await client.upload_part(
                Bucket=self._config.bucket,
                Key=full,
                UploadId=upload_id,
                PartNumber=part_number,
                Body=data,
                ContentLength=len(data),
            )

        response = await self._retrying("upload_part", call)
        return PartRef(part_number, _strip_etag(response.get("ETag")))

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        return await self._complete(key, upload_id, parts, False, None, None)

    async def _complete(
        self,
        key: str,
        upload_id: str,
        parts: Sequence[PartRef],
        if_absent: bool,
        size: int | None,
        content_type: str | None,
    ) -> ObjectInfo:
        full = self._full(key)
        if not parts:
            raise InvalidPart("a multipart upload needs at least one part")
        previous = 0
        for ref in parts:
            check_part_number(ref.part_number)
            if ref.part_number <= previous:
                raise InvalidPart("parts must be listed in strictly ascending order")
            previous = ref.part_number
        attempts = 0

        async def call(client: Any) -> dict[str, Any] | None:
            nonlocal attempts
            attempts += 1
            args: dict[str, Any] = {
                "Bucket": self._config.bucket,
                "Key": full,
                "UploadId": upload_id,
                "MultipartUpload": {
                    "Parts": [
                        {"PartNumber": p.part_number, "ETag": _quote_etag(p.etag)} for p in parts
                    ]
                },
            }
            if if_absent:
                args["IfNoneMatch"] = "*"
            try:
                return await client.complete_multipart_upload(**args)
            except ClientError as exc:
                # After a retried attempt, "no such upload" can mean the first attempt succeeded.
                if attempts > 1 and isinstance(map_s3_error(exc, "complete"), NotFound):
                    return None
                raise

        response = await self._retrying("complete_multipart", call)
        if response is None:
            head = await self._head_raw(full)
            if head is None:
                raise NotFound("S3 multipart upload no longer exists")
            return self._info(key, head)
        head = await self._head_raw(full)
        if head is None:
            raise NotFound("S3 object vanished right after it was written")
        etag = _strip_etag(response.get("ETag"))
        info = self._info(key, head, etag=etag or None)
        return ObjectInfo(
            info.key,
            info.size,
            info.etag,
            info.last_modified,
            content_type if content_type is not None else info.content_type,
        )

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        full = self._full(key)
        await self._abort(full, upload_id)

    async def _abort(self, full: str, upload_id: str) -> None:
        async def call(client: Any) -> None:
            try:
                await client.abort_multipart_upload(
                    Bucket=self._config.bucket, Key=full, UploadId=upload_id
                )
            except ClientError as exc:
                mapped = map_s3_error(exc, "abort_multipart")
                # Unknown, finished or malformed upload ids: abort is idempotent.
                if isinstance(mapped, NotFound) or (
                    exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 400
                ):
                    return
                raise

        await self._retrying("abort_multipart", call)

    async def _abort_quietly(self, key: str, upload_id: str) -> None:
        # The original failure is the one to report; a bucket lifecycle rule cleans up leftovers.
        with contextlib.suppress(StorageError):
            await self._abort(self._full(key), upload_id)

    # -- presigned URLs ----------------------------------------------------------------------

    async def presign_get(self, key: str, ttl_s: int) -> str:
        return await self._presign("get_object", key, ttl_s, {})

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        extra = {"ContentType": content_type} if content_type else {}
        return await self._presign("put_object", key, ttl_s, extra)

    async def _presign(self, method: str, key: str, ttl_s: int, extra: dict[str, Any]) -> str:
        full = self._full(key)
        if not 1 <= ttl_s <= MAX_PRESIGN_TTL_S:
            raise ValueError(f"ttl_s must be between 1 and {MAX_PRESIGN_TTL_S}")
        client = await self._client()
        try:
            url = await client.generate_presigned_url(
                method,
                Params={"Bucket": self._config.bucket, "Key": full, **extra},
                ExpiresIn=ttl_s,
            )
        except Exception as exc:
            raise map_s3_error(exc, "presign") from exc
        return str(url)
