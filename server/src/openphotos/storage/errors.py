"""Typed storage errors.

Adapters translate every provider failure into one of these, so nothing above the storage layer
imports boto3 or google-cloud-storage exception types. ``retryable`` tells the retry helper
(``openphotos.storage.retry``) whether repeating the call can help.

Error messages must never contain credentials or full request signatures.
"""


class StorageError(Exception):
    """Base class for every storage failure."""

    retryable: bool = False


class NotFound(StorageError):  # noqa: N818 - public name from the architecture doc
    """The object, or the multipart upload, does not exist."""


class PreconditionFailed(StorageError):  # noqa: N818
    """A conditional write failed, for example ``put(..., if_absent=True)`` on an existing key."""


class PermissionDenied(StorageError):  # noqa: N818
    """Credentials are missing, expired or lack the permission for this operation."""


class StorageUnavailable(StorageError):  # noqa: N818
    """Transient failure: timeouts, connection resets, 5xx. Safe to retry with backoff."""

    retryable = True


class Throttled(StorageUnavailable):
    """The provider asked us to slow down (S3 503 SlowDown, GCS 429). Retry with backoff."""


class NotSupported(StorageError):  # noqa: N818
    """The adapter does not implement this operation (for example presigned URLs)."""


class InvalidKey(StorageError, ValueError):
    """The key or prefix breaks the naming rules in ``openphotos.storage.keys``."""


class InvalidRange(StorageError):
    """The byte range cannot be satisfied (start is at or past the end of the object)."""


class InvalidPart(StorageError):
    """A multipart part number, ETag or ordering is wrong, or a part is missing."""


class SizeMismatch(StorageError):
    """The body length differs from the ``size`` the caller declared."""
