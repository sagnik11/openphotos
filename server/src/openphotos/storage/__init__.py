"""Object storage: the ``ObjectStore`` interface and its adapters."""

from openphotos.storage.errors import (
    InvalidKey,
    InvalidPart,
    InvalidRange,
    NotFound,
    NotSupported,
    PermissionDenied,
    PreconditionFailed,
    SizeMismatch,
    StorageError,
    StorageUnavailable,
    Throttled,
)
from openphotos.storage.factory import (
    ProviderNotImplementedError,
    StorageConfigError,
    StorageNotConfigured,
    create_store,
)
from openphotos.storage.file import FileStore
from openphotos.storage.gcs import GCSConfig, GCSStore
from openphotos.storage.keys import validate_key, validate_prefix
from openphotos.storage.memory import MemoryStore
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.retry import RetryPolicy, retry_async
from openphotos.storage.s3 import S3Config, S3Store
from openphotos.storage.types import ByteRange, ObjectInfo, Page, PartRef

__all__ = [
    "ByteRange",
    "FileStore",
    "GCSConfig",
    "GCSStore",
    "InvalidKey",
    "InvalidPart",
    "InvalidRange",
    "MemoryStore",
    "NotFound",
    "NotSupported",
    "ObjectInfo",
    "ObjectStore",
    "Page",
    "PartRef",
    "PermissionDenied",
    "PreconditionFailed",
    "ProviderNotImplementedError",
    "RetryPolicy",
    "S3Config",
    "S3Store",
    "SizeMismatch",
    "StorageConfigError",
    "StorageError",
    "StorageNotConfigured",
    "StorageUnavailable",
    "Throttled",
    "create_store",
    "retry_async",
    "validate_key",
    "validate_prefix",
]
